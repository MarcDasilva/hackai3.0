"""Post-pass: raw files -> one profile card per expanded researcher, for an as-of date.

    python build_profiles.py                                  # today, names included
    python build_profiles.py --as-of 2024-12-31 --backtest    # no leakage, names left out

Writes data/profiles/<as_of>/<author_id>.json and data/profiles/<as_of>/profiles.txt.

Everything is recomputed from DATED works. The author record's summary fields (works_count,
cited_by_count, h_index, last_known_institutions, topics) and citation counts describe today and
are NEVER read here — using them in a backtest leaks the future.
"""
import argparse, collections, datetime, json, statistics

from crawl import author_id, inst_ids, read_lines
from openalex import DATA, short


def works_until(path, as_of):
    """An author's works dated on or before as_of (ISO date), one per work ID."""
    seen = {}
    if not path.exists():
        return []
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                w = json.loads(line)
            except json.JSONDecodeError:
                continue
            # A work with only a year is dated Dec 31 — it can be wrongly left out, never leak in.
            date = w.get("publication_date") or f"{w.get('publication_year') or 9999}-12-31"
            if date <= as_of:
                w["_date"] = date
                seen[w["id"]] = w
    return list(seen.values())


def venue(w):
    return ((w.get("primary_location") or {}).get("source") or {}).get("display_name")


def profile(aid, works, as_of, name, first_years):
    year = int(as_of[:4])
    since = lambda n: f"{year - n}{as_of[4:]}"  # ISO date n years earlier; compared as text
    me = {w["id"]: next((a for a in w.get("authorships") or [] if author_id(a) == aid), {}) for w in works}
    last2 = [w for w in works if w["_date"] > since(2)]
    last5 = [w for w in works if w["_date"] > since(5)]
    years = [w["publication_year"] for w in works if w.get("publication_year")]

    inst_name, span, recent_inst = {}, {}, collections.Counter()
    for w in works:
        for i in me[w["id"]].get("institutions") or []:
            iid, y = short(i["id"]), w.get("publication_year")
            inst_name[iid] = i.get("display_name")
            if y:
                span[iid] = (min(y, span.get(iid, (y, y))[0]), max(y, span.get(iid, (y, y))[1]))
            if w["_date"] > since(2):
                recent_inst[iid] += 1
    current = recent_inst.most_common(1)[0][0] if recent_inst else None

    multi = [w for w in last5 if len(w.get("authorships") or []) > 1]
    pos = collections.Counter(me[w["id"]].get("author_position") for w in multi)
    career = year - min(years) if years else 0
    guess = "unknown"
    if multi and career >= 8 and pos["last"] / len(multi) >= 0.4:
        guess = "likely principal investigator"
    elif multi and career <= 6 and pos["first"] / len(multi) >= 0.4:
        guess = "likely student or postdoc"

    # Students: last author on 2+ recent papers whose first author began publishing within the
    # previous five years. A first author we have not expanded has no known start year.
    hits = unknown = 0
    shared = collections.Counter()
    for w in last2:
        auths = w.get("authorships") or []
        mine = inst_ids(me[w["id"]])
        for a in auths:
            if author_id(a) != aid and mine & inst_ids(a):
                shared[author_id(a)] += 1
        if len(auths) > 1 and me[w["id"]].get("author_position") == "last":
            started = first_years.get(author_id(auths[0]))
            if started is None:
                unknown += 1
            elif started >= (w.get("publication_year") or year) - 5:
                hits += 1
    students = "yes" if hits >= 2 else "unknown" if unknown else "no"
    med = statistics.median(len(w.get("authorships") or [1]) - 1 for w in last5) if last5 else None
    top = lambda values, n: [v for v, _ in collections.Counter(v for v in values if v).most_common(n)]
    recent = sorted(works, key=lambda w: w["_date"], reverse=True)[:5]
    return {
        "author_id": aid, "as_of": as_of, "name": name,
        "career": {"first_paper_year": min(years) if years else None, "papers": len(works),
                   "papers_last_2y": len(last2), "coauthors_per_paper": med},
        "institution": {
            "current": {"id": current, "name": inst_name[current]} if current else None,
            "past": sorted(({"id": i, "name": inst_name[i], "from": a, "to": b}
                            for i, (a, b) in span.items() if i != current), key=lambda p: -p["to"])},
        "role": {"value": "unknown", "inferred": guess},
        "topics": top(((w.get("primary_topic") or {}).get("display_name") for w in last5), 3),
        "venues": top((venue(w) for w in last5), 2),
        "recent_papers": [{"paper_id": short(w["id"]), "title": w.get("display_name"),
                           "year": w.get("publication_year"), "venue": venue(w)} for w in recent],
        "signals": {"students": {"value": students, "source": "inferred"}, "openings": {"value": "unknown"},
                    "group_size": {"value": sum(1 for n in shared.values() if n >= 2), "source": "inferred"},
                    "upcoming_talk": {"value": "none"}},
    }


def card(p):
    c, inst, s = p["career"], p["institution"], p["signals"]
    past = "; ".join(f"{i['name']} ({i['from']}-{i['to']})" for i in inst["past"]) or "none"
    papers = "; ".join(f'"{r["title"]}" ({r["year"]}, {r["venue"] or "venue unknown"})' for r in p["recent_papers"])
    return "\n".join([
        f"[{p['author_id']}] as of {p['as_of']}",
        f"Name: {p['name'] or '<omitted>'}",
        f"Career: first paper {c['first_paper_year']}, {c['papers']} papers ({c['papers_last_2y']} in last 2 yrs), "
        f"~{c['coauthors_per_paper']} co-authors/paper",
        f"Institution: {(inst['current'] or {}).get('name') or 'unknown'}; past: {past}",
        f"Role: {p['role']['value']} (inferred: {p['role']['inferred']})",
        f"Topics: {', '.join(p['topics'])}",
        f"Venues: {', '.join(p['venues'])}",
        f"Recent papers: {papers}",
        f"Signals: students {s['students']['value']} · openings {s['openings']['value']} · "
        f"group size {s['group_size']['value']} · upcoming talk {s['upcoming_talk']['value']}"])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--as-of", default=datetime.date.today().isoformat())
    ap.add_argument("--backtest", action="store_true")
    ap.add_argument("--missing-only", action="store_true", help="keep the cards already in the folder and build "
                    "only the missing ones (a full rebuild of 14,000 took an hour)")
    args = ap.parse_args()
    datetime.date.fromisoformat(args.as_of)  # reject a malformed date before it is compared as text
    done = list(dict.fromkeys(read_lines(DATA / "state" / "done.txt")))
    out = DATA / "profiles" / args.as_of
    out.mkdir(parents=True, exist_ok=True)

    # ponytail: every works file is read twice (start years, then cards). Cache if it gets slow.
    have = {}
    if args.missing_only:
        for aid in done:
            f = out / f"{aid}.json"
            if f.exists():
                have[aid] = json.loads(f.read_text(encoding="utf-8"))
    # A kept card already holds its researcher's first year — no need to read their works file again.
    first_years = {a: p["career"]["first_paper_year"] for a, p in have.items()
                   if (p.get("career") or {}).get("first_paper_year")}
    for aid in done:
        if aid in have:
            continue
        ys = [w["publication_year"] for w in works_until(DATA / "works" / f"{aid}.jsonl", args.as_of)
              if w.get("publication_year")]
        if ys:
            first_years[aid] = min(ys)
    cards = []
    for aid in done:
        if aid in have:
            cards.append(card(have[aid]))
            continue
        works = works_until(DATA / "works" / f"{aid}.jsonl", args.as_of)
        if not works:  # nothing published by the as-of date
            continue
        name = None
        if not args.backtest:
            name = json.loads((DATA / "authors" / f"{aid}.json").read_text(encoding="utf-8")).get("display_name")
        p = profile(aid, works, args.as_of, name, first_years)
        (out / f"{aid}.json").write_text(json.dumps(p, ensure_ascii=False, indent=1), encoding="utf-8")
        cards.append(card(p))
    (out / "profiles.txt").write_text("\n\n".join(cards) + "\n", encoding="utf-8")
    print(f"{len(cards)} profiles written to {out}")


if __name__ == "__main__":
    main()
