"""Cross-check our supervisor events against the crawler's supervisor edges.

Report only: the edges are never used for training. Their rule (first+last
author, same institution, 2+ papers, last author's career starts 5+ years
earlier) has no "student had 0-1 earlier papers" condition, so expect it to
find more pairs than ours.

Input (written by the Supabase import), one JSON object per line:
  data/raw/supa_supervisor_edges.jsonl
  {"student_id": "A...", "supervisor_id": "A...", "first_joint_year": 2019}

  uv run python -m embedding.crosscheck_supervisors
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from .events import supervisor_events
from .history import load

EDGES = Path("data/raw/supa_supervisor_edges.jsonl")
OUT = Path("data/results/supervisor_crosscheck.json")


def crosscheck(h, edges: list[dict]) -> dict:
    ours = {(e["anchor_id"], e["match_author_id"]): e for e in supervisor_events(h)}
    theirs = {(r["student_id"], r["supervisor_id"]): r for r in edges}
    # Only compare pairs where both people are in our history at all.
    known = lambda k: k[0] in h.by_author and k[1] in h.by_author  # noqa: E731
    theirs_k = {k: v for k, v in theirs.items() if known(k)}
    # ...and, for recall, where our rule could apply (student's history is complete).
    theirs_full = {k: v for k, v in theirs_k.items() if h.full_history(k[0])}
    ours_supa = {k: v for k, v in ours.items() if h.paper_by_id[v["evidence"][0]].domain == "supa"}

    both = ours.keys() & theirs_k.keys()
    year_diff = Counter(ours[k]["event_year"] - theirs_k[k]["first_joint_year"] for k in both)
    # Our pairs they don't have: is the "supervisor" the same person in reverse?
    reversed_ = sum((m, s) in theirs_k for s, m in ours.keys() - theirs_k.keys())
    return {
        "our_events": len(ours),
        "our_events_supa_domain": len(ours_supa),
        "their_edges": len(theirs),
        "their_edges_both_people_known": len(theirs_k),
        "their_edges_student_full_history": len(theirs_full),
        "agree": len(both),
        "precision_vs_theirs_supa": round(len(both & ours_supa.keys()) / len(ours_supa), 3) if ours_supa else None,
        "recall_of_theirs_full_history": round(len(both & theirs_full.keys()) / len(theirs_full), 3) if theirs_full else None,
        "ours_only": len(ours.keys() - theirs_k.keys()),
        "ours_only_reversed_in_theirs": reversed_,
        "event_year_minus_their_first_joint_year": dict(sorted(year_diff.items())),
    }


def main() -> None:
    if not EDGES.exists():
        raise SystemExit(f"{EDGES} not found: export supervisor edges first")
    edges = [json.loads(l) for l in EDGES.open(encoding="utf-8")]
    report = crosscheck(load(), edges)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
