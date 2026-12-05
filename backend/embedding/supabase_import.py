"""Import the crawler's papers from Supabase into data/raw/ as a new scope.

Writes data/raw/supa_<year>.jsonl in the same slim format as openalex_pull.py,
so embedding.history / embedding.build pick it up with no other changes
(history dedupes works that also appear in the OpenAlex scopes).

Needs authorships (author order + institutions); papers uploaded with
--slim have none and are skipped, with a count printed.

  uv run python -m embedding.supabase_import            # reads SUPABASE_* from .env
"""

from __future__ import annotations

import json
import time
from collections import Counter, defaultdict
from pathlib import Path

import httpx

RAW = Path("data/raw")
PAGE = 1000  # Supabase's default max rows per request


def _env() -> dict[str, str]:
    env = {}
    for line in Path(".env").read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def _short(x: str | None) -> str:
    return (x or "").rsplit("/", 1)[-1]


def _topic_name(t) -> str | None:
    if isinstance(t, dict):
        return t.get("display_name") or t.get("name")
    return t if isinstance(t, str) else None


def _authors(authorships) -> list[dict]:
    out = []
    for a in authorships or []:
        author = a.get("author") or {}
        aid = _short(author.get("id") or a.get("author_id") or a.get("id"))
        if not aid:
            continue
        insts = a.get("institutions") or []
        inst = insts[0] if insts else None
        out.append({
            "id": aid,
            "pos": a.get("author_position") or a.get("position"),
            "inst": [{"name": inst.get("display_name") or inst.get("name"),
                      "country": inst.get("country_code") or inst.get("country")}] if inst else [],
        })
    return out


def _authors_from_ids(author_ids, year, inst_by_year) -> list[dict]:
    """Slim uploads have no authorships. author_ids is in author order (checked
    against OpenAlex), so position comes from the index. Institution comes from
    the researcher's dated affiliations for that paper's year (no snapshot)."""
    ids = [a for a in (author_ids or []) if a]
    n = len(ids)
    out = []
    for i, aid in enumerate(ids):
        pos = "first" if i == 0 else ("last" if i == n - 1 and n > 1 else "middle")
        inst = inst_by_year.get(aid, {}).get(year)
        out.append({"id": aid, "pos": pos, "inst": [inst] if inst else []})
    return out


def to_slim(p: dict, inst_by_year: dict | None = None) -> dict | None:
    authors = _authors(p.get("authorships"))
    if not authors and p.get("author_ids") and p.get("year"):
        authors = _authors_from_ids(p["author_ids"], p["year"], inst_by_year or {})
    if not authors or not p.get("title") or not p.get("year"):
        return None
    venue = p.get("venue")
    if isinstance(venue, dict):
        venue = venue.get("display_name")
    primary = _topic_name(p.get("primary_topic"))
    topics = [n for n in map(_topic_name, p.get("topics") or []) if n][:3] or ([primary] if primary else [])
    return {
        "id": _short(p["paper_id"]),
        "title": p["title"],
        "year": p["year"],
        "type": p.get("type"),
        "venue": venue,
        "primary_topic": primary,
        "topics": topics,
        "authors": authors,
    }


def _get_json(c: httpx.Client, url: str, params: dict) -> list:
    for attempt in range(5):
        try:
            r = c.get(url, params=params)
            if r.status_code >= 500 or r.status_code == 429:
                raise httpx.HTTPStatusError("retryable", request=r.request, response=r)
            r.raise_for_status()
            return r.json()
        except (httpx.TimeoutException, httpx.HTTPStatusError, httpx.TransportError):
            if attempt == 4:
                raise
            time.sleep(2 ** attempt)
    return []


def _load_inst_by_year(c: httpx.Client, url: str) -> dict[str, dict[int, dict]]:
    """author_id -> {year: {"name", "country"}} from researchers.affiliations.
    OpenAlex affiliation years are per-year facts, so this is dated, not a snapshot.
    If an author lists several institutions in one year, the first listed wins."""
    out: dict[str, dict[int, dict]] = {}
    start = 0
    while True:
        r = c.get(f"{url}/rest/v1/researchers", params={"select": "author_id,affiliations", "order": "author_id"},
                  headers={"Range": f"{start}-{start + PAGE - 1}"})
        r.raise_for_status()
        rows = r.json()
        for x in rows:
            years: dict[int, dict] = {}
            for aff in x.get("affiliations") or []:
                inst = aff.get("institution") or {}
                if not inst.get("display_name"):
                    continue
                rec = {"name": inst["display_name"], "country": inst.get("country_code")}
                for y in aff.get("years") or []:
                    years.setdefault(int(y), rec)
            if years:
                out[x["author_id"]] = years
        if len(rows) < PAGE:
            break
        start += PAGE
    return out


def main() -> None:
    env = _env()
    url, key = env["SUPABASE_URL"].rstrip("/"), env["SUPABASE_SERVICE_ROLE_KEY"]
    headers = {"apikey": key, "Authorization": f"Bearer {key}"}
    sel = "paper_id,title,year,type,venue,primary_topic,topics,author_ids,authorships"
    by_year: dict[int, list[dict]] = defaultdict(list)
    stats: Counter[str] = Counter()
    with httpx.Client(timeout=300, headers=headers) as c:
        inst_by_year = _load_inst_by_year(c, url)
        stats["researchers_with_dated_affiliations"] = len(inst_by_year)
        last = ""
        while True:
            # keyset paging: deep OFFSETs over 345k rows time out
            params = {"select": sel, "order": "paper_id", "limit": PAGE}
            if last:
                params["paper_id"] = f"gt.{last}"
            rows = _get_json(c, f"{url}/rest/v1/papers", params)
            if rows:
                last = rows[-1]["paper_id"]
            if stats["kept"] and stats["kept"] % 50_000 < PAGE:
                print("papers kept so far:", stats["kept"], flush=True)
            for p in rows:
                s = to_slim(p, inst_by_year)
                if s is None:
                    stats["skipped_no_authorships_or_title"] += 1
                    continue
                by_year[s["year"]].append(s)
                stats["kept"] += 1
            if len(rows) < PAGE:
                break
        # expanded = researchers whose works were (nearly) all pulled: full history, not censored
        per_author = Counter(a["id"] for rows in by_year.values() for s in rows for a in s["authors"])
        expanded, start = [], 0
        while True:
            r = c.get(f"{url}/rest/v1/researchers", params={"select": "author_id,works_count", "order": "author_id"},
                      headers={"Range": f"{start}-{start + PAGE - 1}"})
            r.raise_for_status()
            rows = r.json()
            for x in rows:
                wc = x.get("works_count") or 0
                if wc and per_author.get(x["author_id"], 0) >= 0.8 * wc:
                    expanded.append(x["author_id"])
            if len(rows) < PAGE:
                break
            start += PAGE
        # inferred supervision links, for crosscheck_supervisors.py only (not training labels)
        sup_edges, seen, start = [], set(), 0
        while True:
            r = c.get(f"{url}/rest/v1/researcher_edges",
                      params={"select": "a,b,supervisor_id,first_joint_year", "supervisor_id": "not.is.null",
                              "order": "a,b"},
                      headers={"Range": f"{start}-{start + PAGE - 1}"})
            r.raise_for_status()
            rows = r.json()
            for e in rows:
                sup = e["supervisor_id"]
                if sup not in (e["a"], e["b"]):
                    continue
                student = e["b"] if e["a"] == sup else e["a"]
                if student != sup and (student, sup) not in seen:
                    seen.add((student, sup))
                    sup_edges.append({"student_id": student, "supervisor_id": sup,
                                      "first_joint_year": e.get("first_joint_year")})
            if len(rows) < PAGE:
                break
            start += PAGE
    RAW.mkdir(parents=True, exist_ok=True)
    (RAW / "supa_expanded.txt").write_text("\n".join(sorted(expanded)) + "\n")
    with (RAW / "supa_supervisor_edges.jsonl").open("w", encoding="utf-8") as f:
        for e in sup_edges:
            f.write(json.dumps(e) + "\n")
    stats["supervisor_edges"] = len(sup_edges)
    stats["expanded_authors"] = len(expanded)
    for old in RAW.glob("supa_[0-9]*.jsonl"):
        old.unlink()
    for y, rows in sorted(by_year.items()):
        with (RAW / f"supa_{y}.jsonl").open("w", encoding="utf-8") as f:
            for s in rows:
                f.write(json.dumps(s) + "\n")
    print(dict(stats), "years:", f"{min(by_year)}-{max(by_year)}" if by_year else "none")


if __name__ == "__main__":
    main()


def refresh_from_cache() -> dict:
    """Re-derive per-paper institutions and the expanded list from the cached
    researchers table (data/raw/supa_researchers.jsonl) without re-downloading
    papers. Use when the papers table is unchanged but researchers were added."""
    from .stored_profiles import load_cache

    cache = load_cache()
    inst_by_year: dict[str, dict[int, dict]] = {}
    for aid, x in cache.items():
        years: dict[int, dict] = {}
        for aff in x.get("affiliations") or []:
            inst = aff.get("institution") or {}
            if not inst.get("display_name"):
                continue
            rec = {"name": inst["display_name"], "country": inst.get("country_code")}
            for y in aff.get("years") or []:
                years.setdefault(int(y), rec)
        if years:
            inst_by_year[aid] = years
    per_author: Counter[str] = Counter()
    for f in sorted(RAW.glob("supa_[0-9]*.jsonl")):
        rows = [json.loads(l) for l in f.open(encoding="utf-8")]
        for s in rows:
            for a in s["authors"]:
                per_author[a["id"]] += 1
                if not a.get("inst"):
                    inst = inst_by_year.get(a["id"], {}).get(s["year"])
                    if inst:
                        a["inst"] = [inst]
        tmp = f.with_suffix(".tmp")
        tmp.write_text("".join(json.dumps(s) + "\n" for s in rows), encoding="utf-8")
        tmp.replace(f)
    expanded = sorted(a for a, x in cache.items()
                      if (x.get("works_count") or 0) and per_author.get(a, 0) >= 0.8 * x["works_count"])
    (RAW / "supa_expanded.txt").write_text("\n".join(expanded) + "\n")
    return {"researchers": len(cache), "with_affiliations": len(inst_by_year),
            "with_any_paper": sum(1 for a in cache if per_author.get(a)), "expanded": len(expanded)}
