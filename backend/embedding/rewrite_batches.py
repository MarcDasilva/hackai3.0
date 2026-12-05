"""Hand user-text rewrites to an external LLM fleet, and take them back.

export: every row of a built set whose user text is still the template
(user_source == "template") is written as a rewrite job, split over N batch
files. Each job holds only what rewrite_users would send the LLM ("facts"),
so nothing about the match reaches the writer.

finalize: reads the writers' answers, applies exactly rewrite_users'
post-processing (clip, schema, keep given work titles, one invented project
only for paper-less students, copy stage/has_papers/institution/goal from the
facts, leakage + match-title checks against history AND stored profile) and
appends accepted rows to data/user_rewrites.jsonl. Rebuild afterwards: build
picks rewrites up by event_id.

  uv run python -m embedding.rewrite_batches export --sets data/sets_v5 --n 30
  uv run python -m embedding.rewrite_batches finalize --sets data/sets_v5 --answers data/rewrite_answers --model claude-haiku-subagent

Answer format (one JSON object per line, any number of files in --answers):
  {"event_id": "...", "goal_text": "...", "topics": ["...", ...],
   "work": [{"title": "<given title, verbatim>", "summary": "..."}]}
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from pydantic import ValidationError

from .converters import to_user_view
from .history import load
from .leakage import mentions_match, text_problems
from .rewrite_users import OUT as REWRITES
from .rewrite_users import SYSTEM, LLMOut, _clip, _facts
from .stored_profiles import _txt, load_cache
from .views import UserEmbedView, render_query

BATCHES = Path("data/rewrite_batches")
SPLITS = ("train", "dev", "test", "backtest")
EVENT_KEYS = ("event_id", "goal_type", "anchor_id", "match_author_id", "event_year", "as_of", "as_of_year", "evidence")


def _rows(sets: Path) -> list[dict]:
    out = []
    for s in SPLITS:
        p = sets / f"{s}.jsonl"
        if p.exists():
            out += [json.loads(l) for l in p.open(encoding="utf-8")]
    return out


def export(sets: Path, n: int = 30, out_dir: Path = BATCHES) -> Counter:
    h = load(sources={"supa"})
    done = {json.loads(l)["event_id"] for l in REWRITES.open(encoding="utf-8")} if REWRITES.exists() else set()
    jobs, counts = [], Counter()
    for r in _rows(sets):
        if r.get("user_source") != "template" or r["event_id"] in done:
            continue
        v = to_user_view(h, {k: r[k] for k in EVENT_KEYS})
        if v is None:
            continue
        jobs.append({"event_id": r["event_id"], "split": r["split"], "goal_type": r["goal_type"],
                     "facts": _facts(v)})
        counts[f"{r['split']}/{r['goal_type']}"] += 1
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("batch_*.jsonl"):
        old.unlink()
    for i in range(n):
        part = jobs[i::n]
        if part:
            with (out_dir / f"batch_{i:02d}.jsonl").open("w", encoding="utf-8") as f:
                f.writelines(json.dumps(j, ensure_ascii=False) + "\n" for j in part)
    (out_dir / "PROMPT.md").write_text(
        "# Rewrite jobs\n\nEach line of batch_XX.jsonl is one job: {event_id, split, goal_type, facts}.\n"
        "Give the LLM the system prompt below and `facts` as the user message. Return one JSON\n"
        "line per job: {\"event_id\", \"goal_text\", \"topics\", \"work\": [{\"title\", \"summary\"}]}.\n"
        "Work titles must be copied verbatim from facts.work (paper-less students may have one\n"
        "invented course/thesis project instead).\n\n## System prompt\n\n" + SYSTEM + "\n",
        encoding="utf-8")
    return counts


def finalize(sets: Path, answers: Path, model: str) -> Counter:
    h = load(sources={"supa"})
    cache = load_cache()
    events = {r["event_id"]: r for r in _rows(sets)}
    done = {json.loads(l)["event_id"] for l in REWRITES.open(encoding="utf-8")} if REWRITES.exists() else set()
    stats: Counter[str] = Counter()
    files = [answers] if answers.is_file() else sorted(answers.glob("*.jsonl"))
    with REWRITES.open("a", encoding="utf-8") as f:
        for path in files:
            for line in path.open(encoding="utf-8"):
                try:
                    raw = json.loads(line)
                    e = events[raw["event_id"]]
                except (json.JSONDecodeError, KeyError):
                    stats["unknown_or_bad_line"] += 1
                    continue
                if e["event_id"] in done:
                    stats["already_done"] += 1
                    continue
                base = to_user_view(h, {k: e[k] for k in EVENT_KEYS})
                if base is None:
                    stats["no_view"] += 1
                    continue
                try:
                    out = LLMOut.model_validate(_clip(raw))
                except (ValidationError, KeyError, TypeError):
                    stats["bad_output"] += 1
                    continue
                given = {w.title for w in base.work}
                if base.has_papers:
                    work = [w for w in out.work if w.title in given]
                else:
                    work = out.work[:1] if base.stage == "student" else []
                view = UserEmbedView(goal_type=base.goal_type, goal_text=out.goal_text, stage=base.stage,
                                     has_papers=base.has_papers, topics=out.topics, work=work[:3],
                                     institution=base.institution)
                text = render_query(view)
                m = e["match_author_id"]
                titles = [a.paper.title for a in h.all(m)] + [
                    _txt(p.get("title")) for p in (cache.get(m, {}).get("recent_papers") or []) if isinstance(p, dict)]
                if text_problems(text, e["as_of_year"]) or mentions_match(text, titles):
                    stats["leak"] += 1
                    continue
                f.write(json.dumps({"event_id": e["event_id"], "model": model, "view": view.model_dump(),
                                    "text": text}) + "\n")
                done.add(e["event_id"])
                stats["ok"] += 1
    return stats


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    ex = sub.add_parser("export")
    ex.add_argument("--sets", type=Path, required=True)
    ex.add_argument("--n", type=int, default=30)
    ex.add_argument("--out", type=Path, default=BATCHES)
    fi = sub.add_parser("finalize")
    fi.add_argument("--sets", type=Path, required=True)
    fi.add_argument("--answers", type=Path, required=True)
    fi.add_argument("--model", default="claude-haiku-subagent")
    a = ap.parse_args()
    if a.cmd == "export":
        c = export(a.sets, a.n, a.out)
        print(f"{sum(c.values())} jobs -> {a.out}", dict(sorted(c.items())))
    else:
        print(dict(finalize(a.sets, a.answers, a.model)))


if __name__ == "__main__":
    main()
