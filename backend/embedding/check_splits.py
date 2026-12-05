"""Fail loudly if the built sets break a split or leakage rule.

    uv run python -m embedding.check_splits
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

from .build import MIN_REAL_SHARE, N_NEG, NO_YEAR_CHECK, researcher_problems
from .leakage import text_problems
from .splits import EVAL_MAX_YEAR, person_split
from .views import GoalType

SETS = Path("data/sets")
MIN_EVAL_PER_GOAL = 30  # below this, per-goal recall is too noisy to report alone


def _read(name: str) -> list[dict]:
    p = SETS / f"{name}.jsonl"
    return [json.loads(l) for l in p.open(encoding="utf-8")] if p.exists() else []


def check(sets: Path = SETS) -> tuple[list[str], list[str]]:
    global SETS
    SETS = sets
    errors, warnings = [], []
    train, dev, test, back = (_read(n) for n in ("train", "dev", "test", "backtest"))
    synth = [r for r in train if r.get("user_source") == "synthetic"]
    real_train = [r for r in train if r.get("user_source") != "synthetic"]

    # Person rule (v3): dev/test people (by hash) never appear in train in any
    # role, including negatives. Each dev/test row has at least one person of
    # its own split and none of the other held-out split.
    # synthetic anchors are invented users (anchor_id = synth_id), not people
    train_p = {p for r in real_train for p in (r["anchor_id"], r["match_author_id"], *r["negative_ids"])}
    train_p |= {p for r in synth for p in (r["match_author_id"], *r["negative_ids"])}
    if x := {p for p in train_p if person_split(p) != "train"}:
        errors.append(f"{len(x)} dev/test people appear in train (incl. negatives), e.g. {sorted(x)[:3]}")
    for name, other, rows in (("dev", "test", dev), ("test", "dev", test)):
        for r in rows:
            parts = {person_split(r["anchor_id"]), person_split(r["match_author_id"])}
            if name not in parts or other in parts:
                errors.append(f"{name} {r['event_id']}: people splits {sorted(parts)}")
            if r.get("held_out_side") not in ("anchor", "match", "both"):
                errors.append(f"{name} {r['event_id']}: missing held_out_side")

    for name, rows, lo, hi in (("train", real_train, None, EVAL_MAX_YEAR), ("dev", dev, None, EVAL_MAX_YEAR),
                               ("test", test, None, EVAL_MAX_YEAR), ("backtest", back, EVAL_MAX_YEAR + 1, None)):
        bad = [r for r in rows if (lo and r["event_year"] < lo) or (hi and r["event_year"] > hi)]
        if bad:
            errors.append(f"{name}: {len(bad)} rows outside years {lo}-{hi}")

    ids = Counter(r["event_id"] for rows in (train, dev, test, back) for r in rows)
    if dup := [i for i, c in ids.items() if c > 1]:
        errors.append(f"{len(dup)} event_ids in more than one split")

    for name, rows in (("train", train), ("dev", dev), ("test", test), ("backtest", back)):
        if bad := sum(r.get("domain") not in ("ml", "supa") for r in rows):
            errors.append(f"{name}: {bad} rows without domain ml/supa")
        if bad := sum(not r.get("field") for r in rows):
            errors.append(f"{name}: {bad} rows without field")
        allowed = ("llm", "template", "synthetic") if name == "train" else ("llm", "template")
        if bad := sum(r.get("user_source") not in allowed for r in rows):
            errors.append(f"{name}: {bad} rows with user_source not in {allowed}")

    text_cols = ["anchor", "positive"] + [f"negative_{i}" for i in range(1, N_NEG + 1)]
    for r in train:
        missing = [c for c in text_cols if not r.get(c)]
        if missing:
            errors.append(f"train {r['event_id']}: missing {missing}")
        for c in text_cols:
            # researcher texts are stored snapshots and synthetic users have no as_of:
            # both get the ID / URL / length checks only
            if not r.get(c):
                continue
            if c == "anchor":
                p = text_problems(r[c], r.get("as_of_year") or NO_YEAR_CHECK)
            else:
                p = researcher_problems(r[c])
            if p:
                errors.append(f"train {r['event_id']} {c}: {p}")
    # floor actually used by the build (manifest), default for older builds
    man = SETS / "manifest.json"
    floor = json.loads(man.read_text()).get("min_real_share", MIN_REAL_SHARE) if man.exists() else MIN_REAL_SHARE
    # cap_synth rounds the cap down, so the real share is >= floor up to float error
    if train and len(real_train) / len(train) < floor - 1e-9:
        errors.append(f"real events are only {len(real_train) / len(train):.1%} of train (min {floor:.0%})")
    for name, rows in (("dev", dev), ("test", test), ("backtest", back)):
        for r in rows:
            for c, p in (("query", text_problems(r["query"], r["as_of_year"])),
                         ("match_text", researcher_problems(r["match_text"]))):
                if p:
                    errors.append(f"{name} {r['event_id']} {c}: {p}")
            if not (SETS / r["corpus"]).exists():
                errors.append(f"{name} {r['event_id']}: missing {r['corpus']}")

    # gold match must be retrievable from its corpus
    corpora: dict[str, set[str]] = {}
    for name, rows in (("dev", dev), ("test", test), ("backtest", back)):
        for r in rows:
            if r["corpus"] not in corpora:  # read each corpus file once
                corpora[r["corpus"]] = {json.loads(l)["author_id"] for l in (SETS / r["corpus"]).open(encoding="utf-8")}
            c = corpora[r["corpus"]]
            if r["match_author_id"] not in c:
                errors.append(f"{name} {r['event_id']}: match not in {r['corpus']}")

    for c in corpora:
        if any("domain" not in (x := json.loads(l)) or not x.get("field") for l in (SETS / c).open(encoding="utf-8")):
            errors.append(f"{c}: rows without domain/field")
        if c == "corpus_stored.jsonl" and any(
                json.loads(l).get("stage") not in ("early-career", "mid-career", "senior")
                or not isinstance(json.loads(l).get("leads_group"), bool) for l in (SETS / c).open(encoding="utf-8")):
            errors.append(f"{c}: rows without stage/leads_group")
    for name, rows in (("dev", dev), ("test", test)):
        for (d, g), n in Counter((r.get("domain", "ml"), r["goal_type"]) for r in rows).items():
            if n < MIN_EVAL_PER_GOAL:
                warnings.append(f"{name}/{d}/{g}: only {n} rows; report it pooled, not as its own number")
    goals = set(GoalType.__args__)
    for name, rows in (("train", train), ("dev", dev), ("test", test), ("backtest", back)):
        if bad := Counter(r["goal_type"] for r in rows if r["goal_type"] not in goals):
            errors.append(f"{name}: goal_type outside {sorted(goals)}: {dict(bad)}")
        if name in ("train", "dev", "test") and rows and (miss := goals - {r["goal_type"] for r in rows}):
            warnings.append(f"{name}: no rows for goal(s) {sorted(miss)}")
    return errors, warnings


FROZEN_TEST = Path("data/sets_frozen_test")


def check_frozen(frozen: Path = FROZEN_TEST, sets: Path = SETS) -> list[str]:
    """The frozen test set's held-out people must still be held out of train."""
    if not (frozen / "test.jsonl").exists():
        return []
    errors = []
    rows = [json.loads(l) for l in (frozen / "test.jsonl").open(encoding="utf-8")]
    held = set()
    for r in rows:
        for side, a in (("anchor", r["anchor_id"]), ("match", r["match_author_id"])):
            if r.get("held_out_side") in (side, "both"):
                held.add(a)
                if person_split(a) != "test":
                    errors.append(f"frozen test {r['event_id']}: {side} {a} no longer hashes to test "
                                  "(salt or TEST_PCT changed?)")
    p = sets / "train.jsonl"
    if p.exists():
        train_p = set()
        for line in p.open(encoding="utf-8"):
            r = json.loads(line)
            train_p.update((r["anchor_id"], r["match_author_id"], *r["negative_ids"]))
        if x := held & train_p:
            errors.append(f"{len(x)} frozen-test held-out people appear in train, e.g. {sorted(x)[:3]}")
    for c in {r["corpus"] for r in rows}:
        if not (frozen / c).exists():
            errors.append(f"frozen test: missing {c}")
    return errors


def main() -> None:
    errors, warnings = check()
    errors += check_frozen()
    for w in warnings:
        print("WARN ", w)
    for e in errors[:50]:
        print("ERROR", e)
    print(f"{len(errors)} errors, {len(warnings)} warnings")
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
