"""Try the embedding model on a real app user: Supabase profile -> condensed user text -> matches.

Reads the user's row in `profiles` (the candidate profile built at /welcome from CV, links and
OpenAlex, plus the onboarding answers), condenses it into the exact user format the model was
trained on (views.render_query), and ranks all stored researchers with the model on Modal.
Read-only on Supabase.

  uv run python -m embedding.match_user                         # latest profile, goal guessed from the answers
  uv run python -m embedding.match_user --goal supervisor --stage student
  uv run python -m embedding.match_user --user-id <uuid> --all-goals --k 15
"""

from __future__ import annotations

import argparse
import re

import httpx

from .stored_profiles import _names, _txt, load_cache
from .supabase_import import _env
from .views import Institution, UserEmbedView, WorkRef, render_query

GOALS = ("collaboration", "supervisor", "job")
STAGE_MAP = {
    "undergraduate": "student", "master": "student", "phd": "student", "student": "student",
    "postdoc": "early-career", "research scientist": "early-career", "assistant professor": "early-career",
    "associate professor": "mid-career", "professor": "senior", "industry": "industry", "independent": "industry",
}


def fetch_profile(user_id: str | None) -> dict:
    env = _env()
    url, key = env["SUPABASE_URL"].rstrip("/"), env["SUPABASE_SERVICE_ROLE_KEY"]
    params = {"select": "*", "order": "created_at.desc", "limit": "1"}
    if user_id:
        params["user_id"] = f"eq.{user_id}"
    r = httpx.get(f"{url}/rest/v1/profiles", params=params,
                  headers={"apikey": key, "Authorization": f"Bearer {key}"}, timeout=60)
    r.raise_for_status()
    rows = r.json()
    if not rows:
        raise SystemExit("no profile found")
    return rows[0]


def guess_goal(text: str) -> str:
    t = text.lower()
    if re.search(r"\b(phd|ph\.d|doctoral|master'?s|msc|supervis|advisor|grad(uate)? school|join a lab)\b", t):
        return "supervisor"
    if re.search(r"\b(postdoc|position|job|hire|hiring|faculty|employ|career move|work (at|for|in) a lab)\b", t):
        return "job"
    return "collaboration"


def guess_stage(profile: dict, cand: dict) -> str:
    s = (_txt(profile.get("career_stage")) or _txt((profile.get("work") or {}).get("career_stage"))).lower()
    for k, v in STAGE_MAP.items():
        if k in s:
            return v
    n = len(cand.get("works") or [])
    total = cand.get("works_count") or n
    return "student" if total == 0 else "early-career" if total < 15 else "mid-career" if total < 60 else "senior"


def merge_topics(typed: str, profile_topics: list[str], n: int = 5) -> list[str]:
    """Up to n topics, the interests the user TYPED first (their own words, what they want next), then the
    profile's topics (OpenAlex / read from the CV: what they did, e.g. a past internship's field) to fill.
    Shared with pipeline/graph.py so /matches and the research run embed the same user text."""
    out: list[str] = []
    for t in [*re.split(r"[,;\n]", typed or ""), *(profile_topics or [])]:
        t = t.strip()[:60]
        if t and t.lower() not in {o.lower() for o in out}:
            out.append(t)
    return out[:n]


def to_view(profile: dict, goal: str | None = None, stage: str | None = None) -> UserEmbedView:
    cand = profile.get("candidate") or {}
    answers = profile.get("onboarding") or {}
    # Same goal text as pipeline/graph.py user_query_text: the goal answer plus who they want to reach.
    goal_text = (" ".join(x for x in (_txt(answers.get("goal")), _txt(answers.get("reach"))) if x)
                 or _txt(cand.get("summary")) or "Looking for researchers who fit my interests.")
    typed = _txt(profile.get("interests")) or _txt((profile.get("work") or {}).get("interests"))
    topics = merge_topics(typed, _names(cand.get("topics"), 5))
    works = [w for w in cand.get("works") or [] if _txt(w.get("title"))][:3]
    inst = (_txt((cand.get("institutions") or {}).get("current")) or _txt(profile.get("institution"))
            or _txt((profile.get("work") or {}).get("institution")))
    return UserEmbedView(
        goal_type=goal or answers.get("goal_type") or guess_goal(goal_text),
        goal_text=goal_text[:300],
        stage=stage or guess_stage(profile, cand),
        has_papers=bool(works),
        topics=topics,
        work=[WorkRef(title=_txt(w["title"])[:200]) for w in works],
        institution=Institution(name=inst) if inst else None,
    )


def describe(r: dict) -> str:
    role = _txt(r.get("role")) or _txt(r.get("role_inferred"))
    rt = r.get("research_topics") or []
    field = _txt(rt[0].get("subfield")) if rt and isinstance(rt[0], dict) else ""
    topics = ", ".join(_names(rt or r.get("topics"), 3))
    name = _txt(r.get("display_name")) or _txt(r.get("name")) or r.get("author_id")
    inst = _txt(r.get("institution"))
    return f"{name} | {inst or '?'} | {role or '?'} | {field or '?'} | {topics}"


def main() -> None:
    from .modal_app import app, match

    ap = argparse.ArgumentParser()
    ap.add_argument("--user-id")
    ap.add_argument("--goal", choices=GOALS)
    ap.add_argument("--stage", choices=["student", "early-career", "mid-career", "senior", "industry"])
    ap.add_argument("--all-goals", action="store_true", help="rank once per goal")
    ap.add_argument("--k", type=int, default=15)
    ap.add_argument("--model", default="/vol/models/base-v5llm-synsup-e8/final",
                    help="same weights as helperfci/researcher-matcher-bge-base-v5")
    args = ap.parse_args()

    profile = fetch_profile(args.user_id)
    cand = profile.get("candidate") or {}
    if not cand:
        raise SystemExit("this profile has no candidate yet: finish /welcome first")
    goals = GOALS if args.all_goals else (args.goal,)
    views = [to_view(profile, g, args.stage) for g in goals]
    texts = [render_query(v) for v in views]
    exclude = [x for x in (profile.get("author_id"), cand.get("author_id")) if x]

    cache = load_cache()
    with app.run():
        all_hits = [match.remote([t], args.model, args.k, v.goal_type in ("supervisor", "job"), exclude)[0]
                    for v, t in zip(views, texts)]
    for v, text, hits in zip(views, texts, all_hits):
        print("=" * 100)
        print(f"CONDENSED USER PROFILE (goal={v.goal_type}, stage={v.stage}) -- exactly what the model embeds:\n")
        print(text)
        print(f"\nTOP {args.k} RESEARCHERS" + (" (filtered to group leaders)" if v.goal_type != "collaboration" else ""))
        for i, h in enumerate(hits, 1):
            r = cache.get(h["author_id"], {"author_id": h["author_id"]})
            print(f"{i:2}. {h['score']:.3f}  {describe(r)}")


if __name__ == "__main__":
    main()
