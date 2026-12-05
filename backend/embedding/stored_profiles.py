"""Researcher text = the profile stored in Supabase, rendered one fixed way.

The SAME render_stored() is used to embed the researchers table in production
and for every researcher text in training/eval, so the model is trained on
exactly the format it will search over.

"Stored exactly, filtered where necessary":
  - always left out: names and anything naming other people (lab_members,
    students' names, department_colleagues, display_name*), IDs, URLs,
    seed/crawl bookkeeping (depth, seed_id), raw per-year counts.
  - training-only filter: drop_paper_ids removes papers that would give the
    answer away (the event's evidence papers and anything co-authored with
    the user). Production passes nothing.
  - empty / "unknown" values are omitted, never written out.

  uv run python -m embedding.stored_profiles           # cache table -> data/raw/supa_researchers.jsonl
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import httpx

from .supabase_import import PAGE, _env

CACHE = Path("data/raw/supa_researchers.jsonl")
NEVER = {
    "author_id", "display_name", "display_name_alternatives", "lab_members", "department_colleagues",
    "seed_id", "depth", "counts_by_year", "raw_affiliation", "orcid", "email", "embedding",
    "name", "institution_id", "as_of", "fetched_at", "updated_at", "affiliations",
}
MAX_TOPICS, MAX_PAPERS, MAX_VENUES = 6, 4, 3


def _txt(v) -> str:
    if v is None:
        return ""
    if isinstance(v, dict):
        v = v.get("display_name") or v.get("name") or v.get("title") or ""
    s = " ".join(str(v).split())
    return "" if s.lower() in {"", "unknown", "none", "null", "n/a"} else s


def _names(v, n: int) -> list[str]:
    out = []
    for x in v or []:
        s = _txt(x)
        if s and s not in out:
            out.append(s)
    return out[:n]


def _num(v) -> str:
    try:
        return f"{int(v):,}"
    except (TypeError, ValueError):
        return ""


def _yes(v) -> bool | None:
    s = _txt(v).lower()
    if isinstance(v, bool):
        return v
    if s in {"yes", "true", "1"}:
        return True
    if s in {"no", "false", "0"}:
        return False
    return None


def render_stored(row: dict, drop_paper_ids: frozenset[str] = frozenset(),
                  drop_fields: frozenset[str] = frozenset()) -> str:
    """Stored Supabase researcher row -> embedding text. Missing fields are skipped.

    Order matters: the model reads at most ~320 tokens, so the most informative
    fields come first and paper titles (the longest part) come last."""
    skip = NEVER | set(drop_fields)
    lines = ["Researcher profile"]

    def add(label: str, value: str, field: str):
        if field not in skip and value:
            lines.append(f"{label}: {value}")

    add("Role", _txt(row.get("role")) or _txt(row.get("role_inferred")), "role")
    inst = _txt(row.get("institution"))
    dept = "" if "department" in skip else _txt(row.get("department"))
    add("Institution", ", ".join(x for x in (dept, inst) if x), "institution")

    rt = row.get("research_topics") or []
    if rt and isinstance(rt[0], dict):
        fld = [_txt(rt[0].get("subfield")), _txt(rt[0].get("field"))]
        add("Field", " / ".join(f for f in fld if f), "research_topics")
    topics = _names(rt, MAX_TOPICS)
    for t in _names(row.get("topics"), MAX_TOPICS):
        if t not in topics:
            topics.append(t)
    add("Topics", ", ".join(topics[:MAX_TOPICS]), "research_topics")

    car = []
    if _num(row.get("first_paper_year")):
        car.append(f"publishing since {row['first_paper_year']}")
    n = _num(row.get("papers")) or _num(row.get("works_count"))
    if n:
        recent = _num(row.get("papers_last_2y"))
        car.append(f"{n} papers" + (f" ({recent} in the last 2 years)" if recent else ""))
    if _num(row.get("cited_by_count")):
        car.append(f"{_num(row['cited_by_count'])} citations")
    if _num(row.get("h_index")):
        car.append(f"h-index {_num(row['h_index'])}")
    if _num(row.get("coauthors_per_paper")):
        car.append(f"about {_num(row['coauthors_per_paper'])} co-authors per paper")
    add("Career", ", ".join(car), "output")

    grp = []
    st = row.get("students")
    st_yes = _yes(st)
    if isinstance(st, list) and st:
        grp.append(f"supervises {len(st)} students")
    elif isinstance(st, int) and not isinstance(st, bool) and st > 0:
        grp.append(f"supervises {st} students")
    elif st_yes is True:
        grp.append("supervises students")
    if _num(row.get("group_size")):
        grp.append(f"group of about {_num(row['group_size'])}")
    op = row.get("openings")
    if _yes(op) is True:
        grp.append("has openings")
    elif _yes(op) is None and _txt(op):
        grp.append(f"openings: {_txt(op)[:120]}")
    add("Group", " · ".join(grp), "group")
    add("Upcoming talk", _txt(row.get("upcoming_talk"))[:160], "upcoming_talk")
    add("Venues", ", ".join(_names(row.get("venues"), MAX_VENUES)), "venues")
    add("Past institutions", "; ".join(_names(row.get("past_institutions"), 3)), "past_institutions")

    papers = []
    for p in row.get("recent_papers") or []:
        if not isinstance(p, dict) or p.get("paper_id") in drop_paper_ids or not _txt(p.get("title")):
            continue
        venue = _txt(p.get("venue"))
        venue = "" if "http" in venue.lower() else venue
        meta = ", ".join(x for x in (str(p.get("year") or ""), venue) if x)
        papers.append(f'"{_txt(p["title"])[:150]}"' + (f" ({meta})" if meta else ""))
    add("Recent papers", "; ".join(papers[:MAX_PAPERS]), "recent_papers")
    return "\n".join(lines)


def load_cache(path: Path = CACHE) -> dict[str, dict]:
    with path.open(encoding="utf-8") as f:
        return {r["author_id"]: r for r in map(json.loads, f)}


def fetch(path: Path = CACHE) -> int:
    """Cache every researcher row (all columns) locally, keyset-paged."""
    env = _env()
    url, key = env["SUPABASE_URL"].rstrip("/"), env["SUPABASE_SERVICE_ROLE_KEY"]
    rows, last = [], ""
    with httpx.Client(timeout=300, headers={"apikey": key, "Authorization": f"Bearer {key}"}) as c:
        while True:
            params = {"select": "*", "order": "author_id", "limit": PAGE}
            if last:
                params["author_id"] = f"gt.{last}"
            for attempt in range(5):
                r = c.get(f"{url}/rest/v1/researchers", params=params)
                if r.status_code < 500 and r.status_code != 429:
                    break
                time.sleep(2 ** attempt)
            r.raise_for_status()
            page = r.json()
            rows += page
            if len(page) < PAGE:
                break
            last = page[-1]["author_id"]
    tmp = path.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(x) + "\n" for x in rows), encoding="utf-8")
    tmp.replace(path)
    return len(rows)


if __name__ == "__main__":
    n = fetch()
    rows = list(load_cache().values())
    print(f"cached {n} researchers -> {CACHE}")
    lens = sorted(len(render_stored(r)) for r in rows)
    print("profile chars: median", lens[len(lens) // 2], "p95", lens[int(len(lens) * 0.95)])
