"""Post-pass: raw works files -> data/edges.csv, one weighted link per pair of researchers.

    python build_edges.py [--as-of YYYY-MM-DD]    # only papers published by that date

A pair is kept ONLY when at least one side has been expanded — an unexpanded pair's papers are
only partly on disk, so its counts would be too low.
"""
import argparse, collections, csv, datetime, math

from build_profiles import works_until
from crawl import author_id, inst_ids, read_lines
from openalex import DATA, load_config, short


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--as-of", default=datetime.date.today().isoformat())
    args = ap.parse_args()
    datetime.date.fromisoformat(args.as_of)
    cfg = load_config()
    max_authors, half_life, year = cfg["max_authors_per_paper"], cfg.get("recency_half_life_years", 5), int(args.as_of[:4])
    done = set(read_lines(DATA / "state" / "done.txt"))
    pairs, seen, first_year = {}, set(), {}

    for aid in done:
        works = works_until(DATA / "works" / f"{aid}.jsonl", args.as_of)
        ys = [w["publication_year"] for w in works if w.get("publication_year")]
        if ys:
            first_year[aid] = min(ys)
        for w in works:
            auths = w.get("authorships") or []
            y = w.get("publication_year")
            # A paper sits in the works file of EACH of its expanded authors — count it once.
            if w["id"] in seen or not y or not 2 <= len(auths) <= max_authors:
                continue
            seen.add(w["id"])
            insts = {author_id(a): inst_ids(a) for a in auths if author_id(a)}
            ids = list(insts)
            weight = 0.5 ** ((year - y) / half_life) / (len(auths) - 1)
            ends = {author_id(auths[0]), author_id(auths[-1])}
            for i, a in enumerate(ids):
                for b in ids[i + 1:]:
                    if a not in done and b not in done:
                        continue
                    p = pairs.setdefault((a, b) if a < b else (b, a),
                                         dict(joint=0, first=y, last=y, w=0.0, sup=collections.Counter(), ev=[]))
                    p["joint"] += 1
                    p["first"], p["last"] = min(p["first"], y), max(p["last"], y)
                    p["w"] += weight
                    p["ev"].append((w["_date"], short(w["id"])))
                    if {a, b} == ends and insts[a] & insts[b]:
                        p["sup"][author_id(auths[-1])] += 1  # keyed by the last-author side

    with open(DATA / "edges.csv", "w", newline="", encoding="utf-8") as f:
        out = csv.writer(f)
        out.writerow(["author_a", "author_b", "joint_papers", "first_joint_year", "last_joint_year", "weight",
                      "supervised_count", "supervisor_id", "probability", "evidence_paper_ids"])
        for (a, b), p in pairs.items():
            supervised = sum(p["sup"].values())
            supervisor = ""
            for cand, n in p["sup"].items():
                other = b if cand == a else a
                # Needs BOTH start years, so it is only set when both researchers are expanded.
                if n >= 2 and cand in first_year and other in first_year and first_year[cand] <= first_year[other] - 5:
                    supervisor = cand
            s = p["w"] + 2 * (supervised >= 2)
            prob = 0.05 + 0.85 * (1 - math.exp(-0.7 * s))
            evidence = [wid for _, wid in sorted(p["ev"], reverse=True)[:5]]
            out.writerow([a, b, p["joint"], p["first"], p["last"], round(p["w"], 4), supervised, supervisor,
                          round(prob, 4), ";".join(evidence)])
    print(f"{len(pairs)} links from {len(seen)} papers written to {DATA / 'edges.csv'}")


if __name__ == "__main__":
    main()
