"""LLM rewrite of the user side: template facts -> realistic user profile.

The trusted facts come from converters.to_user_view (already leak-stripped:
only work dated before as_of, nothing co-authored with the match). The LLM
only rewrites wording: a goal in the user's own words, topic phrasing, and
one-line summaries for their work. Stage, has_papers, institution and goal
type are copied from the facts, never from the LLM.

Every output is validated (schema, leakage checks, match-title check) and
cached by event_id in data/user_rewrites.jsonl, so reruns only fill gaps.

  set OPENROUTER_API_KEY (env or .env), then:
  uv run python -m embedding.rewrite_users --limit 20          # look at a sample first
  uv run python -m embedding.rewrite_users                     # all events
"""

from __future__ import annotations

import argparse
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import httpx
from pydantic import BaseModel, Field, ValidationError

from .converters import to_user_view
from .history import load
from .leakage import mentions_match, text_problems
from .views import UserEmbedView, WorkRef, render_query

EVENTS = Path("data/events.jsonl")
OUT = Path("data/user_rewrites.jsonl")
SETS = Path("data/sets")
URL = "https://openrouter.ai/api/v1/chat/completions"
DEFAULT_MODEL = "deepseek/deepseek-v4.1-flash-1017"

SYSTEM = """You write the profile a real person would type into a research-matching app.
You get structured facts about them and their goal. Return JSON only.

Rules:
- goal_text: 1-2 sentences in first person, max 200 characters. Vary wording; don't start
  every goal the same way. For "supervisor" they want a PhD supervisor or lab;
  "collaboration" a collaborator; "job" a postdoc or research position.
- topics: 2-4 short research interests, rephrased the way a person says them
  (not taxonomy labels). Only use what the facts support.
- work: one entry per work item given, keeping its title exactly, with a summary of at
  most 110 characters that only restates what the title says. Add no results, methods,
  numbers or claims the title doesn't state.
- If no work is given and they are a student: write exactly 1 course or thesis project
  at the level of the given topic (title max 80 characters, summary max 110). Stay
  broad: don't invent specific sub-problems the facts don't mention. Never invent
  publications. Keep goal_text and topics equally broad.
- Never include names of people, years, dates, URLs, emails, or identifiers.
- Never mention who they want to work with by name."""

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["goal_text", "topics", "work"],
    "properties": {
        "goal_text": {"type": "string"},
        "topics": {"type": "array", "items": {"type": "string"}},
        "work": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["title", "summary"],
                "properties": {"title": {"type": "string"}, "summary": {"type": "string"}},
            },
        },
    },
}


class LLMOut(BaseModel):
    goal_text: str = Field(min_length=10, max_length=300)
    topics: list[str] = Field(min_length=1, max_length=5)
    work: list[WorkRef] = Field(default_factory=list, max_length=3)


def _cut(s: str, n: int) -> str:
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[:n].rsplit(" ", 1)[0].rstrip(",;:-") + "…"


def _clip(raw: dict) -> dict:
    """Shorten over-long fields instead of throwing the answer away."""
    return {
        "goal_text": _cut(raw["goal_text"], 240),
        "topics": [_cut(t, 60) for t in raw["topics"] if str(t).strip()][:4],
        "work": [{"title": _cut(w["title"], 199), "summary": _cut(w["summary"], 130)}
                 for w in raw.get("work", [])][:3],
    }


def _key() -> str:
    key = os.environ.get("OPENROUTER_API_KEY")
    if not key and Path(".env").exists():
        for line in Path(".env").read_text().splitlines():
            if line.startswith("OPENROUTER_API_KEY="):
                key = line.split("=", 1)[1].strip().strip('"')
    if not key:
        raise SystemExit("OPENROUTER_API_KEY not set (environment or .env)")
    return key


def _facts(v: UserEmbedView) -> dict:
    return {
        "goal_type": v.goal_type,
        "stage": v.stage,
        "has_papers": v.has_papers,
        "topics": v.topics,
        "work": [w.title for w in v.work],
        "institution": v.institution.name if v.institution else None,
    }


def _call(client: httpx.Client, model: str, facts: dict) -> dict:
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": json.dumps(facts)},
        ],
        "response_format": {"type": "json_schema",
                            "json_schema": {"name": "user_profile", "strict": True, "schema": SCHEMA}},
        "provider": {"require_parameters": True},
        "temperature": 0.9,
        "max_tokens": 1500,
    }
    for attempt in range(5):
        r = client.post(URL, json=body)
        if r.status_code == 429 or r.status_code >= 500:
            time.sleep(2 ** attempt)
            continue
        r.raise_for_status()
        return json.loads(r.json()["choices"][0]["message"]["content"])
    raise RuntimeError(f"OpenRouter kept failing: {r.status_code} {r.text[:200]}")


def rewrite_one(client, model, h, event) -> tuple[dict | None, str]:
    base = to_user_view(h, event)
    if base is None:
        return None, "no_view"
    out, err = None, ""
    for _ in range(2):  # one retry: failures are usually a truncated or over-long answer
        try:
            out = LLMOut.model_validate(_clip(_call(client, model, _facts(base))))
            break
        except (ValidationError, json.JSONDecodeError, KeyError, TypeError) as e:
            err = type(e).__name__
    if out is None:
        return None, f"bad_output:{err}"
    # keep given work titles exact; allow invented projects only for paper-less students
    given = {w.title for w in base.work}
    if base.has_papers:
        work = [w for w in out.work if w.title in given]
    else:  # paper-less student: at most one broad, invented course/thesis project
        work = out.work[:1] if base.stage == "student" else []
    view = UserEmbedView(
        goal_type=base.goal_type, goal_text=out.goal_text, stage=base.stage,
        has_papers=base.has_papers, topics=out.topics, work=work[:3], institution=base.institution,
    )
    text = render_query(view)
    probs = text_problems(text, event["as_of_year"])
    match_titles = [a.paper.title for a in h.all(event["match_author_id"])]
    if mentions_match(text, match_titles):
        probs.append("mentions match")
    if probs:
        return None, "leak:" + ",".join(probs)
    return {"event_id": event["event_id"], "model": model, "view": view.model_dump(), "text": text}, "ok"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--limit", type=int, default=0, help="only this many new events (for a sample)")
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()

    events = [json.loads(l) for l in EVENTS.open(encoding="utf-8")]
    # only events that made it into a split (saves cost on events no set uses)
    used = {json.loads(l)["event_id"]
            for s in ("train", "dev", "test", "backtest")
            for l in (SETS / f"{s}.jsonl").open(encoding="utf-8")}
    events = [e for e in events if e["event_id"] in used]
    done = set()
    if OUT.exists():
        done = {json.loads(l)["event_id"] for l in OUT.open(encoding="utf-8")}
    todo = [e for e in events if e["event_id"] not in done]
    if args.limit:  # balanced sample across goal types
        goals = sorted({e["goal_type"] for e in todo})
        per = max(1, args.limit // len(goals))
        todo = [e for g in goals for e in [x for x in todo if x["goal_type"] == g][:per]]
    print(f"events={len(events)} cached={len(done)} to_do={len(todo)} model={args.model}")
    h = load()

    lock, stats = threading.Lock(), {}
    headers = {"Authorization": f"Bearer {_key()}", "X-Title": "hackai-embedding"}
    with httpx.Client(timeout=90, headers=headers) as client, OUT.open("a", encoding="utf-8") as f:
        with ThreadPoolExecutor(args.workers) as pool:
            futs = [pool.submit(rewrite_one, client, args.model, h, e) for e in todo]
            for i, fut in enumerate(as_completed(futs), 1):
                try:
                    row, status = fut.result()
                except Exception as e:  # network or HTTP errors: count, keep going
                    row, status = None, f"error:{type(e).__name__}"
                with lock:
                    stats[status.split(":")[0]] = stats.get(status.split(":")[0], 0) + 1
                    if row:
                        f.write(json.dumps(row) + "\n")
                        f.flush()
                if i % 100 == 0:
                    print(i, stats)
    print("done", stats)


if __name__ == "__main__":
    main()
