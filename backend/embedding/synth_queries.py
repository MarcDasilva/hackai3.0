"""Synthetic users per stored researcher: (user query -> that researcher) pairs.

Every Supabase researcher in the TRAIN person-bucket gets 1-3 mock users who
would be a good fit for them (collaboration always; supervisor and job only
for researchers who look like they lead a group). Researchers themselves are
real; only the users are generated. Held-out (dev/test) researchers get none,
so evaluation stays on real events and on researchers the model never saw.

Leak control: the LLM sees the researcher's topics/field/role, NOT their paper
titles; outputs that reuse paper-title wording or contain years/IDs/URLs are
rejected. Cached by (researcher, goal) in data/synth_queries.jsonl.

  uv run python -m embedding.synth_queries --limit 30        # sample first
  uv run python -m embedding.synth_queries --max-usd 5       # all train researchers
"""

from __future__ import annotations

import argparse
import hashlib
import json
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import httpx
from pydantic import BaseModel, Field, ValidationError

from .leakage import mentions_match, text_problems
from .rewrite_users import DEFAULT_MODEL, URL, _cut, _key
from .splits import person_split
from .stored_profiles import _names, _num, _txt, load_cache
from .views import UserEmbedView, WorkRef, render_query

OUT = Path("data/synth_queries.jsonl")
COST_PER_CALL = 0.0005  # USD, conservative

SYSTEM = """You invent a realistic person who would use a research-matching app and for whom
the given researcher is an excellent match. Return JSON only.

Rules:
- goal_text: 1-2 first-person sentences, max 200 characters, matching the goal type:
  "supervisor" = wants a PhD/MSc supervisor or lab; "collaboration" = wants a
  collaborator; "job" = wants a postdoc or research position. Vary the wording.
- topics: 2-4 research interests in the user's own words. They should overlap the
  researcher's area but must NOT copy its topic labels verbatim; include at least one
  adjacent or more specific interest, as real users do.
- work: the user's own projects (0 for a student with no papers is allowed; otherwise
  1-2). Invent plausible titles (max 90 chars) and one-line summaries (max 110 chars)
  that fit the user's stage. They must be the user's work, not the researcher's.
- Never include names of people or institutions, years, URLs, emails or identifiers.
- Never mention the researcher."""

SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["goal_text", "topics", "work"],
    "properties": {
        "goal_text": {"type": "string"},
        "topics": {"type": "array", "items": {"type": "string"}},
        "work": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["title", "summary"],
            "properties": {"title": {"type": "string"}, "summary": {"type": "string"}}}},
    },
}


class LLMOut(BaseModel):
    goal_text: str = Field(min_length=10, max_length=300)
    topics: list[str] = Field(min_length=1, max_length=5)
    work: list[WorkRef] = Field(default_factory=list, max_length=3)


def _leads_group(r: dict) -> bool:
    role = _txt(r.get("role_inferred")).lower()
    st = r.get("students")
    st = len(st) if isinstance(st, list) else st
    h = int(_num(r.get("h_index")).replace(",", "") or 0)
    return (any(k in role for k in ("professor", "principal", "pi", "lead", "head", "director", "senior"))
            or (isinstance(st, (int, float)) and not isinstance(st, bool) and st > 0) or st is True or h >= 15)


def _stage(r: dict) -> str:
    h = int(_num(r.get("h_index")).replace(",", "") or 0)
    return "senior" if h >= 30 else "mid-career" if h >= 12 else "early-career"


def plan(researchers: dict[str, dict]) -> list[dict]:
    """(researcher, goal, user stage) jobs for train-bucket researchers."""
    jobs = []
    for aid, r in sorted(researchers.items()):
        if person_split(aid) != "train" or not _names(r.get("research_topics") or r.get("topics"), 1):
            continue
        jobs.append({"researcher_id": aid, "goal_type": "collaboration", "stage": _stage(r)})
        if _leads_group(r):
            jobs.append({"researcher_id": aid, "goal_type": "supervisor", "stage": "student"})
            jobs.append({"researcher_id": aid, "goal_type": "job", "stage": "early-career"})
    for j in jobs:
        j["synth_id"] = "syn-" + hashlib.sha1(f"{j['researcher_id']}|{j['goal_type']}".encode()).hexdigest()[:12]
    return jobs


def _facts(r: dict, job: dict) -> dict:
    rt = r.get("research_topics") or []
    field = ""
    if rt and isinstance(rt[0], dict):
        field = " / ".join(x for x in (_txt(rt[0].get("subfield")), _txt(rt[0].get("field"))) if x)
    return {
        "goal_type": job["goal_type"],
        "user_stage": job["stage"],
        "user_has_papers": job["stage"] != "student",
        "researcher": {"role": _txt(r.get("role_inferred")) or None,
                       "topics": _names(rt or r.get("topics"), 6), "field": field or None},
    }


def generate_one(client: httpx.Client, model: str, r: dict, job: dict) -> tuple[dict | None, str]:
    body = {
        "model": model,
        "messages": [{"role": "system", "content": SYSTEM},
                     {"role": "user", "content": json.dumps(_facts(r, job))}],
        "response_format": {"type": "json_schema",
                            "json_schema": {"name": "synthetic_user", "strict": True, "schema": SCHEMA}},
        "provider": {"require_parameters": True},
        "temperature": 1.0,
        "max_tokens": 1200,
    }
    raw = None
    for _ in range(2):
        try:
            resp = client.post(URL, json=body)
            resp.raise_for_status()
            raw = json.loads(resp.json()["choices"][0]["message"]["content"])
            row, status = finalize(r, job, raw, model)
            if row:
                return row, status
        except (json.JSONDecodeError, KeyError, TypeError, httpx.HTTPError):
            continue
    return None, "bad_output"


def finalize(r: dict, job: dict, raw: dict, model: str) -> tuple[dict | None, str]:
    """Validate one generated user (from any generator) and render it. Same checks for all."""
    try:
        out = LLMOut.model_validate({
            "goal_text": _cut(raw["goal_text"], 240),
            "topics": [_cut(t, 60) for t in raw["topics"] if str(t).strip()][:4],
            "work": [{"title": _cut(w["title"], 120), "summary": _cut(w["summary"], 130)}
                     for w in raw.get("work", [])][:2],
        })
    except (ValidationError, KeyError, TypeError):
        return None, "bad_output"
    has_papers = job["stage"] != "student"
    view = UserEmbedView(goal_type=job["goal_type"], goal_text=out.goal_text, stage=job["stage"],
                         has_papers=has_papers, topics=out.topics,
                         work=out.work[: (2 if has_papers else 1)], institution=None)
    text = render_query(view)
    probs = text_problems(text, 2100)  # no "as of" for synthetic users: only IDs/URLs/length checks
    titles = [_txt(p.get("title")) for p in r.get("recent_papers") or [] if isinstance(p, dict)]
    if mentions_match(text, [t for t in titles if t]):
        probs.append("copies researcher paper")
    if probs:
        return None, "leak"
    return {**job, "model": model, "view": view.model_dump(), "text": text}, "ok"


BATCHES = Path("data/synth_batches")


def export_batches(n_batches: int) -> int:
    """Write the remaining jobs as agent-readable batch files (facts only, no paper titles)."""
    researchers = load_cache()
    done = {json.loads(l)["synth_id"] for l in OUT.open(encoding="utf-8")} if OUT.exists() else set()
    todo = [j for j in plan(researchers) if j["synth_id"] not in done]
    (BATCHES / "out").mkdir(parents=True, exist_ok=True)
    for b in range(n_batches):
        part = todo[b::n_batches]
        with (BATCHES / f"batch_{b:02d}.jsonl").open("w", encoding="utf-8") as f:
            for j in part:
                f.write(json.dumps({"synth_id": j["synth_id"], **_facts(researchers[j["researcher_id"]], j)}) + "\n")
    return len(todo)


def merge_agent_outputs(model: str = "claude-haiku-subagent") -> dict:
    """Validate agent outputs (data/synth_batches/out/*.jsonl) and append good ones to OUT."""
    researchers = load_cache()
    jobs = {j["synth_id"]: j for j in plan(researchers)}
    done = {json.loads(l)["synth_id"] for l in OUT.open(encoding="utf-8")} if OUT.exists() else set()
    stats: dict[str, int] = {}
    with OUT.open("a", encoding="utf-8") as f:
        for path in sorted((BATCHES / "out").glob("*.jsonl")):
            for line in path.open(encoding="utf-8"):
                line = line.strip()
                if not line:
                    continue
                try:
                    raw = json.loads(line)
                    job = jobs[raw["synth_id"]]
                except (json.JSONDecodeError, KeyError, TypeError):
                    stats["unparseable"] = stats.get("unparseable", 0) + 1
                    continue
                if job["synth_id"] in done:
                    stats["duplicate"] = stats.get("duplicate", 0) + 1
                    continue
                row, status = finalize(researchers[job["researcher_id"]], job, raw, model)
                stats[status] = stats.get(status, 0) + 1
                if row:
                    f.write(json.dumps(row) + "\n")
                    done.add(job["synth_id"])
    stats["missing"] = sum(1 for sid in jobs if sid not in done)
    return stats


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--limit", type=int, default=0, help="only this many new jobs (sample)")
    ap.add_argument("--max-usd", type=float, default=5.0)
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()

    researchers = load_cache()
    jobs = plan(researchers)
    done = {json.loads(l)["synth_id"] for l in OUT.open(encoding="utf-8")} if OUT.exists() else set()
    todo = [j for j in jobs if j["synth_id"] not in done]
    cap = int(args.max_usd / COST_PER_CALL)
    if args.limit:
        cap = min(cap, args.limit)
    todo = todo[:cap]
    print(f"researchers={len(researchers)} jobs={len(jobs)} cached={len(done)} to_do={len(todo)} "
          f"est_max=${len(todo) * 2 * COST_PER_CALL:.2f}")
    lock, stats = threading.Lock(), {}
    headers = {"Authorization": f"Bearer {_key()}", "X-Title": "hackai-embedding"}
    with httpx.Client(timeout=90, headers=headers) as client, OUT.open("a", encoding="utf-8") as f:
        with ThreadPoolExecutor(args.workers) as pool:
            futs = [pool.submit(generate_one, client, args.model, researchers[j["researcher_id"]], j) for j in todo]
            for i, fut in enumerate(as_completed(futs), 1):
                try:
                    row, status = fut.result()
                except Exception as e:  # keep going on network errors
                    row, status = None, f"error:{type(e).__name__}"
                with lock:
                    stats[status] = stats.get(status, 0) + 1
                    if row:
                        f.write(json.dumps(row) + "\n")
                        f.flush()
                if i % 200 == 0:
                    print(i, stats, flush=True)
    print("done", stats)


if __name__ == "__main__":
    main()
