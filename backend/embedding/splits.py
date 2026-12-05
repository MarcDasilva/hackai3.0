"""Split assignment: by time first, then by person.

- train:    event_year <= TRAIN_MAX_YEAR
- dev/test: TRAIN_MAX_YEAR < event_year <= EVAL_MAX_YEAR. Per (domain, goal),
            eligible events are ordered by a salted hash of the match; the first
            EVAL_PER_GOAL go to test, the next EVAL_PER_GOAL to dev, the rest are
            unused. Capping the held-out set keeps the person rule from emptying
            train in a dense co-author graph. Events involving hubs
            (MAX_HUB_COST) are not eligible, so test slightly under-represents the
            most prolific PIs.
- pinned:   dev/test event_ids from frozen builds (sets_v1, sets_v2, ...) keep
            their split, and their domains get no new eval events, so numbers
            stay comparable as data grows. The people in the pinned files stay
            held out even if their event disappears from a later extraction
            (fuller histories can remove an event), so they never leak into
            train. Pinned events that no longer exist are reported.
- backtest: event_year > EVAL_MAX_YEAR (never used in training or tuning)

Person rule: everyone in test (either role) is removed from dev and train;
everyone in dev is removed from train. The same people are also kept out of
the training negative pool (see build.py).
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path

TRAIN_MAX_YEAR = 2023
EVAL_MAX_YEAR = 2024
EVAL_PER_GOAL = 200
# An eval event is only eligible if its two people together appear in at most
# this many training-period events. Holding out a hub (a PI with dozens of
# events) would delete all of their training rows.
MAX_HUB_COST = 6
SALT = "split-v1"


def bucket(author_id: str, salt: str = SALT) -> int:
    return int(hashlib.sha1(f"{salt}:{author_id}".encode()).hexdigest(), 16)


def _people(rows: list[dict]) -> set[str]:
    return {p for e in rows for p in (e["anchor_id"], e["match_author_id"])}


def _clear_of(e: dict, people: set[str]) -> bool:
    return e["anchor_id"] not in people and e["match_author_id"] not in people


def load_pinned(sets_dirs: Path | list[Path]) -> tuple[dict[str, str], dict[str, set[str]]]:
    """From frozen builds: event_id -> 'dev'|'test', and split -> people in it."""
    ids: dict[str, str] = {}
    people: dict[str, set[str]] = {"dev": set(), "test": set()}
    for d in [sets_dirs] if isinstance(sets_dirs, Path) else sets_dirs:
        for s in ("dev", "test"):
            p = d / f"{s}.jsonl"
            if not p.exists():
                continue
            for line in p.open(encoding="utf-8"):
                r = json.loads(line)
                if ids.setdefault(r["event_id"], s) != s:
                    raise ValueError(f"{r['event_id']} pinned to both dev and test")
                people[s].update((r["anchor_id"], r["match_author_id"]))
    if people["dev"] & people["test"]:
        raise ValueError(f"{len(people['dev'] & people['test'])} people pinned to both dev and test")
    return ids, people


def assign(events: list[dict], train_max: int = TRAIN_MAX_YEAR, eval_max: int = EVAL_MAX_YEAR,
           per_goal: int = EVAL_PER_GOAL, salt: str = SALT, max_hub_cost: int = MAX_HUB_COST,
           pinned: dict[str, str] | None = None, stats: dict | None = None,
           pinned_people: dict[str, set[str]] | None = None,
           ) -> tuple[dict[str, list[dict]], set[str]]:
    pinned = pinned or {}
    pp = pinned_people or {"dev": set(), "test": set()}
    st = stats if stats is not None else {}
    splits: dict[str, list[dict]] = {"train": [], "dev": [], "test": [], "backtest": []}
    dom = lambda e: e.get("domain", "ml")  # noqa: E731

    eval_rows: list[dict] = []
    for e in events:
        y = e["event_year"]
        if y > eval_max:
            splits["backtest"].append({**e, "split": "backtest"})
        elif y > train_max:
            eval_rows.append(e)

    # 1. pinned events keep their split
    by_id = {e["event_id"]: e for e in eval_rows}
    for eid, s in sorted(pinned.items()):
        if eid in by_id:
            splits[s].append({**by_id[eid], "split": s})
    found = {e["event_id"] for e in splits["dev"] + splits["test"]}
    all_ids = {e["event_id"] for e in events}
    st["pinned_kept"] = dict(Counter(pinned[i] for i in found))
    st["pinned_missing"] = {
        "no_longer_extracted": sorted(i for i in pinned if i not in all_ids),
        "moved_out_of_eval_years": sorted(i for i in pinned if i in all_ids and i not in by_id),
    }
    frozen = {dom(e) for e in splits["dev"] + splits["test"]}

    # 2. new eval events for unpinned domains
    deg: dict[str, int] = defaultdict(int)
    for e in events:
        if e["event_year"] <= train_max:
            deg[e["anchor_id"]] += 1
            deg[e["match_author_id"]] += 1

    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for e in eval_rows:
        if dom(e) not in frozen and e["event_id"] not in pinned:
            groups[(dom(e), e["goal_type"])].append(e)
    hub_excluded: Counter[str] = Counter()
    for key in sorted(groups):
        rows = []
        for e in groups[key]:
            if deg[e["anchor_id"]] + deg[e["match_author_id"]] <= max_hub_cost:
                rows.append(e)
            else:
                hub_excluded[f"{key[0]}/{key[1]}"] += 1
        rows.sort(key=lambda e: (bucket(e["match_author_id"], salt), e["event_id"]))
        # new test events must not touch anyone already in dev (incl. pinned dev people)
        rows = [e for e in rows if _clear_of(e, _people(splits["dev"]) | pp["dev"])]
        n_test = min(per_goal, len(rows) // 2)  # small groups: split what exists evenly
        splits["test"] += [{**e, "split": "test"} for e in rows[:n_test]]
        test_people = _people(splits["test"]) | pp["test"]
        dev = [e for e in rows[n_test:] if _clear_of(e, test_people)][:per_goal]
        splits["dev"] += [{**e, "split": "dev"} for e in dev]
    st["eval_hub_excluded"] = dict(hub_excluded)

    # 3. person rule across everything
    test_people = _people(splits["test"]) | pp["test"]
    before = len(splits["dev"])
    splits["dev"] = [e for e in splits["dev"] if _clear_of(e, test_people)]
    st["dev_removed_touching_test"] = before - len(splits["dev"])

    held_out = test_people | _people(splits["dev"]) | pp["dev"]
    cand = [e for e in events if e["event_year"] <= train_max]
    splits["train"] = [{**e, "split": "train"} for e in cand if _clear_of(e, held_out)]
    st["train_candidates"] = dict(Counter(dom(e) for e in cand))
    st["train_removed_by_person_rule"] = dict(Counter(dom(e) for e in cand if not _clear_of(e, held_out)))
    return splits, held_out


# ---------------------------------------------------------------- person split (v3)
# Each person is assigned to test / dev / train by a fixed salted hash of their
# author ID alone, so assignments never change as the data grows. Events up to
# EVAL_MAX_YEAR are split by their people; later events are the backtest.

PERSON_SALT = "person-v3"
TEST_PCT = 15
DEV_PCT = 15


def person_split(author_id: str, salt: str = PERSON_SALT) -> str:
    b = int(hashlib.sha1(f"{salt}:{author_id}".encode()).hexdigest(), 16) % 100
    return "test" if b < TEST_PCT else "dev" if b < TEST_PCT + DEV_PCT else "train"


def event_split(e: dict, salt: str = PERSON_SALT) -> str | None:
    """test / dev / train for one event, or None if its people straddle dev and test."""
    parts = {person_split(e["anchor_id"], salt), person_split(e["match_author_id"], salt)}
    if parts == {"train"}:
        return "train"
    if "test" in parts and "dev" in parts:
        return None
    return "test" if "test" in parts else "dev"


def assign_by_person(events: list[dict], eval_max: int = EVAL_MAX_YEAR, salt: str = PERSON_SALT,
                     stats: dict | None = None) -> dict[str, list[dict]]:
    splits: dict[str, list[dict]] = {"train": [], "dev": [], "test": [], "backtest": []}
    dropped: Counter[str] = Counter()
    for e in events:
        if e["event_year"] > eval_max:
            splits["backtest"].append({**e, "split": "backtest"})
            continue
        s = event_split(e, salt)
        if s is None:
            dropped[e["goal_type"]] += 1
        else:
            splits[s].append({**e, "split": s})
    if stats is not None:
        stats["dropped_dev_test_straddle"] = dict(dropped)
        stats["person_split"] = {"salt": salt, "test_pct": TEST_PCT, "dev_pct": DEV_PCT}
    return splits
