"""Extract (user, match, goal, date) events from dated history.

Rules (see plan, Phase 2):
- supervisor:    a student's first papers share the same senior last author.
- collaboration: first joint paper between two established researchers of
                 similar stage, small author list, no earlier joint work.
- job:           affiliation change, then a first joint paper with a senior
                 last author at the new place within 2 years.

These are the only three goals the embedding model supports.

Relaxed extraction (Relax, all off by default; build --relaxed turns on V5):
- both_directions: a collaboration pair gives two events (A looks for B, B for A).
- stored_matches:  a collaboration match may be any stored Supabase researcher,
                   even one without a crawl history (their seniority then
                   can't be dated, so the prior-paper and career-gap checks
                   apply only to matches that have a history).
- min_prior:       prior papers each side needs (default 3).
- max_career_gap:  max years between career starts (default 5; None = off).
- job_every_move:  every qualifying institution move, not only the first.
Never relaxed: as_of cutoff, first joint paper per pair, MAX_AUTHORS, the
50-author pair cutoff, and every supervisor / job definition rule.

as_of_year: every fact in both texts must come from papers with
year < as_of_year. Supervisor events use event_year - 1 (preprints and
informal contact come first); the others use the event year (job: the move
year).

Usage:  uv run python -m embedding.events
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from .history import MAX_PAIR_AUTHORS, History, load

MAX_AUTHORS = 10
# Events before this year are not extracted: the crawl reaches back decades,
# and old events add many tiny per-year pools with little value.
MIN_EVENT_YEAR = 2000


@dataclass(frozen=True)
class Relax:
    both_directions: bool = False
    stored_matches: frozenset[str] = frozenset()
    min_prior: int = 3
    max_career_gap: int | None = 5
    job_every_move: bool = False


STRICT = Relax()


def v5_relax(stored_ids) -> Relax:
    """The package chosen for v5 (see module doc)."""
    return Relax(both_directions=True, stored_matches=frozenset(stored_ids), min_prior=2,
                 max_career_gap=10, job_every_move=True)


def event_id(goal: str, anchor: str, match: str) -> str:
    return hashlib.sha1(f"{goal}|{anchor}|{match}".encode()).hexdigest()[:12]


def _ev(goal, anchor, match, event_year, as_of_year, evidence, domain="ml") -> dict:
    return {
        "event_id": event_id(goal, anchor, match),
        "goal_type": goal,
        "anchor_id": anchor,
        "match_author_id": match,
        "event_year": event_year,
        "as_of_year": as_of_year,
        "as_of": f"{as_of_year}-01-01",
        "evidence": evidence,
        "source": "history",
        "domain": domain,
    }


def _senior(h: History, aid: str, year: int, min_papers: int = 5, min_last: int = 2, min_years: int = 3) -> bool:
    e = h.before(aid, year)
    return (
        len(e) >= min_papers
        and sum(a.pos == "last" for a in e) >= min_last
        and year - e[0].paper.year >= min_years
    )


def supervisor_events(h: History) -> list[dict]:
    out = []
    for s, entries in h.by_author.items():
        # Earlier papers may be hidden unless we hold the full history or the
        # career starts after the scope window opened (+1 year).
        if not h.full_history(s) and entries[0].paper.year <= h.window_start + 1:
            continue
        first = entries[:3]
        lead = first[0].paper.last_author
        if not lead or lead == s:
            continue
        joint = [a for a in first if a.paper.last_author == lead and a.pos != "last"
                 and len(a.paper.author_ids) <= MAX_AUTHORS]
        if len(joint) < 2:
            continue
        ey = joint[0].paper.year
        if sum(a.paper.year < ey for a in entries) > 1:  # student had 0-1 papers before
            continue
        as_of = ey - 1
        if not _senior(h, lead, as_of):
            continue
        out.append(_ev("supervisor", s, lead, ey, as_of, [a.paper.id for a in joint]))
    return out


def collaboration_events(h: History, r: Relax = STRICT) -> list[dict]:
    if (r.both_directions, r.stored_matches, r.min_prior, r.max_career_gap) != (False, frozenset(), 3, 5):
        return _collaboration_relaxed(h, r)
    out, seen = [], set()
    for p in h.papers:
        n = len(p.author_ids)
        if n < 2 or n > MAX_AUTHORS:
            continue
        ids = sorted(a for a in set(p.author_ids) if h.indexed(a))
        for i, a in enumerate(ids):
            for b in ids[i + 1 :]:
                if (a, b) in seen or h.pair_first[(a, b)] != p.year:
                    continue
                ea, eb = h.before(a, p.year), h.before(b, p.year)
                if len(ea) < 3 or len(eb) < 3:
                    continue
                if abs(ea[0].paper.year - eb[0].paper.year) > 5:
                    continue
                seen.add((a, b))
                # One direction per pair, chosen by hash so it is stable.
                flip = int(hashlib.sha1(f"{a}|{b}".encode()).hexdigest(), 16) % 2
                anchor, match = (b, a) if flip else (a, b)
                out.append(_ev("collaboration", anchor, match, p.year, p.year, [p.id]))
    return out


def _collaboration_relaxed(h: History, r: Relax) -> list[dict]:
    indexed = set(h.by_author)
    scope = indexed | set(r.stored_matches)
    # first joint year per pair over everyone in scope (same 50-author cutoff as History)
    first: dict[tuple[str, str], int] = {}
    for p in h.papers:
        if len(set(p.author_ids)) > MAX_PAIR_AUTHORS:
            continue
        ids = sorted({a for a in p.author_ids if a in scope})
        for i, a in enumerate(ids):
            for b in ids[i + 1 :]:
                if (a, b) not in first or p.year < first[(a, b)]:
                    first[(a, b)] = p.year

    def ok(anchor: str, match: str, year: int) -> bool:
        if anchor not in indexed:
            return False  # the user side needs a dated history
        ea = h.before(anchor, year)
        if len(ea) < r.min_prior:
            return False
        if match in indexed:
            em = h.before(match, year)
            if len(em) < r.min_prior:
                return False
            if r.max_career_gap is not None and abs(ea[0].paper.year - em[0].paper.year) > r.max_career_gap:
                return False
        elif match not in r.stored_matches:
            return False
        return True

    out, seen = [], set()
    for p in h.papers:
        n = len(p.author_ids)
        if n < 2 or n > MAX_AUTHORS:
            continue
        ids = sorted(a for a in set(p.author_ids) if a in scope)
        for i, a in enumerate(ids):
            for b in ids[i + 1 :]:
                if (a, b) in seen or first.get((a, b)) != p.year:
                    continue
                dirs = [(x, y) for x, y in ((a, b), (b, a)) if ok(x, y, p.year)]
                if not dirs:
                    continue
                seen.add((a, b))
                if not r.both_directions:
                    flip = int(hashlib.sha1(f"{a}|{b}".encode()).hexdigest(), 16) % 2
                    pref = (b, a) if flip else (a, b)
                    dirs = [pref] if pref in dirs else dirs[:1]
                for anchor, match in dirs:
                    out.append(_ev("collaboration", anchor, match, p.year, p.year, [p.id]))
    return out


def job_events(h: History, every_move: bool = False) -> list[dict]:
    out = []
    for aid, entries in h.by_author.items():
        insts = [(a.paper.year, a.inst[0]) for a in entries if a.inst]
        for i, (y_new, inst_new) in enumerate(insts):
            prev = [n for y, n in insts[:i] if y < y_new]
            if len(prev) < 2 or inst_new in prev:
                continue
            old = Counter(prev).most_common(1)[0][0]
            if prev[-1] != old or Counter(prev)[old] < 2:
                continue
            # first joint paper within 2 years with a senior last author at the new place
            hit = None
            for a in entries:
                p = a.paper
                if not (y_new <= p.year <= y_new + 2) or not p.last_author or p.last_author == aid:
                    continue
                m = p.last_author
                if len(p.author_ids) > MAX_AUTHORS or h.joint_first_year(aid, m) != p.year:
                    continue
                m_inst = next((x.inst[0] for x in h.all(m) if x.paper.id == p.id and x.inst), None)
                if m_inst != inst_new:
                    continue
                if not any(x.inst and x.inst[0] == inst_new for x in h.before(m, y_new)):
                    continue  # match must already have been at the new place
                if not _senior(h, m, y_new):
                    continue
                hit = (m, p)
                break
            if hit:
                m, p = hit
                out.append(_ev("job", aid, m, p.year, y_new, [p.id]))
            if not every_move:
                break  # only the first move per person
    return out


def extract(h: History, relax: Relax = STRICT) -> list[dict]:
    events = supervisor_events(h) + collaboration_events(h, relax) + job_events(h, relax.job_every_move)
    events = [e for e in events if e["event_year"] >= MIN_EVENT_YEAR]
    for e in events:
        e["domain"] = h.paper_by_id[e["evidence"][0]].domain
    # One event per (anchor, match, goal), earliest kept.
    best: dict[str, dict] = {}
    for e in sorted(events, key=lambda e: e["event_year"]):
        best.setdefault(e["event_id"], e)
    return sorted(best.values(), key=lambda e: (e["goal_type"], e["event_year"], e["event_id"]))


def main() -> None:
    h = load()
    events = extract(h)
    out = Path("data/events.jsonl")
    with out.open("w", encoding="utf-8") as f:
        for e in events:
            f.write(json.dumps(e) + "\n")
    c = Counter((e["goal_type"], e["event_year"]) for e in events)
    print(f"{len(events)} events -> {out}")
    for g in ("supervisor", "collaboration", "job"):
        print(g, {y: c[(g, y)] for y in range(h.data_start, h.data_end + 1) if c[(g, y)]})


if __name__ == "__main__":
    main()
