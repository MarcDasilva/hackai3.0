"""Top researchers for a user: the map (every `researchers` row, pgvector) plus the people the web
pipeline (pipeline/graph.py) found for them (`candidates`), scored by ONE model in ONE space.

  1. One call to EMBED_URL embeds the user (render_query) and that user's web-found candidates
     (render_stored of their profile). Candidates are re-embedded every time: 20 short texts, and
     their score always matches the goal asked for now, not the one of the run that found them.
  2. nearest_researchers gives the closest `pool` researchers on the map.
  3. Both lists are merged on the raw cosine (no boosts), de-duplicated by OpenAlex id, filtered by
     goal (supervisor / job keep people who lead a group) and cut to k.

No LLM: the fine-tuned model does the ranking. Used by the API (faces/web.py, POST /matches) and
from the command line, read-only:

  uv run python -m embedding.matches --user-id <uuid> [--goal supervisor] [--k 15]
"""

from __future__ import annotations

import json

import httpx

from .match_user import to_view
from .stored_profiles import _names, _txt, render_stored
from .views import render_query

EMBED_URL = "https://jeremy-siu1234567890--hackai-embed-embedder-embed.us-east.modal.run"
GOALS = ("collaboration", "supervisor", "job")
LEAD_WORDS = ("professor", "principal", "lead", "head", "director", "chair", "group leader", "investigator")
FIELDS = "author_id,name,institution,role,role_inferred,h_index,students,topics,research_topics,openings,upcoming_talk"


def leads_group(r: dict) -> bool:
    """A supervisor or employer: a PI-like title, students, or an h-index that implies a group.
    Works for both `researchers` rows and graph.py profiles (students 'yes'/'no'/'unknown')."""
    role = f"{_txt(r.get('role'))} {_txt(r.get('role_inferred'))}".lower()
    st = r.get("students")
    has_students = st is True or (isinstance(st, str) and st.lower() == "yes") or \
        (isinstance(st, (int, float)) and not isinstance(st, bool) and st > 0) or (isinstance(st, list) and len(st) > 0)
    try:
        h = int(r.get("h_index") or 0)
    except (TypeError, ValueError):
        h = 0
    return any(w in role for w in LEAD_WORDS) or has_students or h >= 15


def embed(texts: list[str], url: str = EMBED_URL) -> list[list[float]]:
    r = httpx.post(url, json={"texts": texts}, timeout=120)
    r.raise_for_status()
    return r.json()["vectors"]


def _card(r: dict, source: str, sim: float) -> dict:
    return {"source": source, "author_id": r.get("author_id") or r.get("openalex_id"), "name": r.get("name"),
            "institution": r.get("institution"), "role": _txt(r.get("role")) or _txt(r.get("role_inferred")) or None,
            "topics": _names(r.get("research_topics") or r.get("topics"), 3), "similarity": round(sim, 4),
            "leads_group": leads_group(r), "openings": r.get("openings"), "upcoming_talk": r.get("upcoming_talk")}


def find_matches(sb, user_id: str, goal: str | None = None, k: int = 15, pool: int = 100,
                 embed_url: str = EMBED_URL) -> dict:
    """`sb` is a faces.supa.Supa (service role). Returns {user_text, goal, matches: [...]}."""
    prof = sb.select("profiles", {"select": "*", "user_id": f"eq.{user_id}"})
    if not prof:
        raise LookupError("no profile for this user")
    profile = prof[0]
    view = to_view(profile, goal if goal in GOALS else None)
    goal = view.goal_type if view.goal_type in GOALS else "collaboration"
    user_text = render_query(view.model_copy(update={"goal_type": goal}))

    cands = sb.select("candidates", {"select": "rank,author_id,profile,path,path_p,connector", "user_id": f"eq.{user_id}",
                                     "order": "rank.asc"})
    vecs = embed([user_text] + [render_stored(c["profile"]) for c in cands], embed_url)
    q, cand_vecs = vecs[0], vecs[1:]

    me = {x for x in (profile.get("author_id"), (profile.get("candidate") or {}).get("author_id")) if x}
    near = sb.rpc("nearest_researchers", {"q": json.dumps(q), "k": pool, "exclude": sorted(me)}) or []
    rows = {}
    if near:
        ids = ",".join(n["author_id"] for n in near)
        rows = {r["author_id"]: r for r in sb.select("researchers", {"select": FIELDS, "author_id": f"in.({ids})"})}
    out = [_card(rows.get(n["author_id"], n), "network", float(n["similarity"])) for n in near]

    # De-duplicate on the OpenAlex id (graph.py's profile, else the id connect.py resolved onto the row),
    # and on the name too: older candidate rows carry neither id.
    norm = lambda s: " ".join(str(s or "").lower().replace("‐", "-").split())
    seen = {c["author_id"] for c in out} | me
    seen_names = {norm(c["name"]) for c in out if c.get("name")}
    for c, v in zip(cands, cand_vecs):
        p = c["profile"]
        aid = p.get("openalex_id") or c.get("author_id")
        if (aid and aid in seen) or norm(p.get("name")) in seen_names:
            continue
        seen.add(aid)
        seen_names.add(norm(p.get("name")))
        card = _card({**p, "author_id": aid}, "new", sum(a * b for a, b in zip(q, v)))   # normalized: dot = cosine
        card.update(homepage=p.get("homepage"), web_rank=c["rank"], path=c.get("path"), path_p=c.get("path_p"))
        out.append(card)

    if goal in ("supervisor", "job"):
        out = [c for c in out if c["leads_group"]]
    out.sort(key=lambda c: -c["similarity"])
    out = out[:k]

    # Routes for the top ROUTED, from the user's own author id, else the researcher they said they know.
    source = profile.get("author_id") or profile.get("anchor_author_id")
    anchor = None if profile.get("author_id") else source
    _attach_routes(sb, source, anchor, out[:ROUTED])
    return {"goal": goal, "user_text": user_text, "pool": {"network": len(near), "new": len(cands)},
            "source": source, "anchored": bool(anchor), "matches": out}


ROUTED = 5


def _route(sb, source: str, target: str, anchored: bool) -> dict | None:
    """find_path from source to target as {p, hops, steps}. With an anchor, step 0 is "You" and the
    anchor is reached by a `known` hop the user vouched for (p 1): the user is not on the graph."""
    # Interactive settings: fewest hops, no extra round. look_further 1 (connect.py's background setting)
    # took 2-10 s per target on this instance; this is ~0.1-0.6 s warm and prefers the shorter ask.
    rows = sorted(sb.rpc("find_path", {"source": source, "target": target, "max_hops": 5, "look_further": 0}) or [],
                  key=lambda r: r["step"])
    if not rows:
        return None
    steps = [{k: r.get(k) for k in ("author_id", "name", "institution", "via_type", "probability",
                                      "joint_papers", "last_joint_year", "evidence_paper_ids")} for r in rows]
    for s in steps:
        s["probability"] = float(s["probability"]) if s["probability"] is not None else None
    if anchored:
        steps = [{"author_id": None, "name": "You", "via_type": None, "probability": None},
                 {**steps[0], "via_type": "known", "probability": 1.0}, *steps[1:]]
    p = 1.0
    for s in steps[1:]:
        p *= s["probability"] if s["probability"] is not None else 1.0
    return {"p": round(p, 6), "hops": len(steps) - 1, "steps": steps}


def _attach_routes(sb, source: str | None, anchor: str | None, top: list[dict]) -> None:
    """Fills `route` on each card in place. A web find that connect.py already routed keeps that path;
    the rest are searched one at a time: parallel calls only queue on this small instance (25 s for five
    against 1.3 s in sequence)."""
    if not source:
        for c in top:
            c["route"], c["route_status"] = None, "no_start"   # neither an author id nor a known researcher
        return
    todo = []
    for c in top:
        if c["author_id"] == source:
            c["route"], c["route_status"] = None, "is_anchor"
        elif c.get("path") and not anchor:
            c["route"], c["route_status"] = {"p": c.get("path_p"), "hops": len(c["path"]) - 1, "steps": c["path"]}, "ok"
        elif c["author_id"]:
            todo.append(c)
        else:
            c["route"], c["route_status"] = None, "no_author_id"
    for c in todo:
        try:
            c["route"] = _route(sb, source, c["author_id"], bool(anchor))
            c["route_status"] = "ok" if c["route"] else "no_route"
        except Exception as e:  # a slow or failed search never fails the whole list
            c["route"], c["route_status"] = None, f"error: {type(e).__name__}"


def main() -> None:
    import argparse
    import os

    from faces.supa import Supa, env_from_dotenv

    ap = argparse.ArgumentParser()
    ap.add_argument("--user-id", required=True)
    ap.add_argument("--goal", choices=GOALS)
    ap.add_argument("--k", type=int, default=15)
    a = ap.parse_args()
    env = {**env_from_dotenv(".env"), **os.environ}
    res = find_matches(Supa(env["SUPABASE_URL"], env["SUPABASE_SERVICE_ROLE_KEY"]), a.user_id, a.goal, a.k,
                       embed_url=env.get("EMBED_URL", EMBED_URL))
    print(f"goal={res['goal']}  pool={res['pool']}\n{res['user_text']}\n")
    for i, m in enumerate(res["matches"], 1):
        print(f"{i:2}. {m['similarity']:.3f}  [{m['source']:7}] {m['name']} | {m['institution'] or '?'} | "
              f"{m['role'] or '?'} | {', '.join(m['topics'])}")
        if "route_status" in m:
            r = m["route"]
            print(f"      route: {' -> '.join(s['name'] or s['author_id'] for s in r['steps'])}  (p={r['p']:.3f}, {r['hops']} hops)"
                  if r else f"      route: {m['route_status']}")


if __name__ == "__main__":
    main()
