"""Network integration: builds the connector from each web-found candidate, who is off the map, to the map.

    cd pipeline && EMBED_URL=... SUPABASE_URL=... SUPABASE_SERVICE_KEY=... .venv/bin/python connect.py <user_id>

The embedding is the map-wide search. Jeremy fills `researchers.embedding` with his model (see
supabase_users.sql, network integration), so "where does this candidate belong" is one nearest_researchers
query; this script embeds ONLY the candidate text, through the SAME model at EMBED_URL (POST {"texts"} ->
{"vectors"}). The graph is then walked locally: one OpenAlex call for the candidate's coauthors, one `meet`
query for which of them are the nearest researchers or one map hop from them. If none, one level of off-map
coauthors is scored by the same embedding and expanded. If still none, a soft `similar` hop to the nearest
researcher, so the user is always told whom to ask. Hops are written by link_edges, then find_path routes.

The same run fills the face gallery: for each linked candidate, headshots.py scrapes the pages graph.py
found and embeds them with the face model on Modal (login: `cd backend && uv run modal token new` in the
workspace that deployed `prospect-faces`). A user's group photo matched against them is a `photo` hop.
"""
import json
import math
import os
import sys
import time
from typing import TypedDict

import httpx
from langchain_core.runnables import RunnableLambda
from langgraph.graph import END, START, StateGraph

import headshots
from graph import EMBED_MODEL, EMBED_URL, sb_get, _sb  # also puts backend/ on sys.path
from embedding.stored_profiles import render_stored  # noqa: E402  the format researchers.embedding was built from

OA = "https://api.openalex.org"
MATCHES = int(os.environ.get("MATCHES", "10"))   # candidates routed per run: the ten /matches shows, two rows of five
NEAREST = 5   # on-map researchers kept per candidate; all of them are meeting targets
FANOUT = 5    # off-map coauthors expanded when nothing meets directly, closest to the target first
HITS = 10     # on-map coauthors linked per candidate; find_path picks among them
WORKS = 200   # one OpenAlex page, newest first
SIMILAR_FLOOR = 0.3   # below this the soft hop is not offered: the nearest person is not really near


class State(TypedDict, total=False):
    user_id: str
    source: str
    candidates: list[dict]
    matched: list[dict]
    connected: list[dict]
    routed: list[dict]


# --- external seams (swapped by the test) ------------------------------------------------------

def oa_get(path: str, **params) -> dict:
    params["mailto"] = os.environ.get("OPENALEX_MAILTO", "marcdasilva234@gmail.com")
    # OpenAlex meters a daily credit allowance per key (a search costs 10, the free pool 1000). A 429
    # with a long retry-after means the key is spent for the day, so rotate to the next key in
    # OPENALEX_API_KEYS (comma-separated) before backing off; a short one is a burst, so wait it out.
    keys = [k for k in os.environ.get("OPENALEX_API_KEYS", os.environ.get("OPENALEX_API_KEY", "")).split(",") if k]
    for wait in (2, 5, 15, 40, 0):
        if keys:
            params["api_key"] = keys[0]
        r = httpx.get(OA + path, params=params, timeout=60)
        if r.status_code != 429 or not wait:
            break
        if int(r.headers.get("retry-after", "0")) > 120 and len(keys) > 1:
            keys.pop(0)
            continue
        time.sleep(wait)
    r.raise_for_status()
    return r.json()


def rpc(fn: str, _timeout: float = 60, **args):
    r = _sb().post(f"/rpc/{fn}", json=args, timeout=_timeout)
    r.raise_for_status()
    return r.json()


def sb_patch(table: str, row: dict, **eq) -> None:
    _sb().patch(f"/{table}", params={k: f"eq.{v}" for k, v in eq.items()}, json=row,
                headers={"Prefer": "return=minimal"}).raise_for_status()


_local = None


def embed_dense(texts: list[str]) -> list[list[float]]:
    """Jeremy's model, served at EMBED_URL; the vectors are compared against his column, so NOTHING of a different
    model may stand in. When the endpoint is down, the SAME model (graph.EMBED_MODEL) is loaded here instead:
    identical weights, identical vectors, about a minute of start-up."""
    global _local
    if not texts:
        return []
    url = os.environ.get("EMBED_URL") or EMBED_URL
    try:
        return httpx.post(url, json={"texts": texts}, timeout=300).raise_for_status().json()["vectors"]
    except (httpx.HTTPError, OSError) as ex:
        print(f"embed endpoint unavailable ({ex}); loading {EMBED_MODEL} locally", file=sys.stderr)
        if _local is None:
            from sentence_transformers import SentenceTransformer
            _local = SentenceTransformer(EMBED_MODEL)
        return [v.tolist() for v in _local.encode(texts, normalize_embeddings=True)]


# --- text --------------------------------------------------------------------------------------

def candidate_text(p: dict) -> str:
    """A candidate profile (researchers-shaped, from graph.py) in the SAME text the map's vectors were built
    from: render_stored, no names or IDs. Any other format lands in a different part of the vector space."""
    return render_stored(p)


def dot(a: list[float], b: list[float]) -> float:
    return math.sumprod(a, b) / (math.hypot(*a) * math.hypot(*b) or 1.0)


# --- OpenAlex side -----------------------------------------------------------------------------

def _id(url: str | None) -> str | None:
    return url.rsplit("/", 1)[-1] if url else None


def resolve(profile: dict) -> str | None:
    """OpenAlex author id for a profile. ponytail: a name with no institution match takes the top hit;
    add a topic check if that misroutes."""
    if profile.get("openalex_id"):
        return profile["openalex_id"]
    if profile.get("orcid"):
        try:
            return _id(oa_get(f"/authors/orcid:{_id(profile['orcid'])}", select="id")["id"])
        except httpx.HTTPStatusError:
            pass
    hits = oa_get("/authors", search=profile["name"], per_page=5,
                  select="id,display_name,last_known_institutions,affiliations")["results"]
    if not hits:
        return None
    words = {w for w in (profile.get("institution") or "").lower().replace(",", " ").split() if len(w) > 3}
    for h in hits:
        names = [i["display_name"].lower() for i in h.get("last_known_institutions") or []] + \
                [a["institution"]["display_name"].lower() for a in h.get("affiliations") or []]
        if words and any(words & set(n.replace(",", " ").split()) for n in names):
            return _id(h["id"])
    return _id(hits[0]["id"])


def coauthors(author_id: str) -> dict[str, dict]:
    """Coauthors on the author's newest WORKS, with what the edge needs."""
    works = oa_get("/works", filter=f"authorships.author.id:{author_id}", per_page=WORKS,
                   sort="publication_year:desc", select="id,publication_year,authorships")["results"]
    co: dict[str, dict] = {}
    for w in works:
        for au in w["authorships"]:
            cid = _id(au["author"].get("id"))
            if not cid or cid == author_id:
                continue
            c = co.setdefault(cid, {"author_id": cid, "name": au["author"].get("display_name"),
                                    "institution": (au.get("institutions") or [{}])[0].get("display_name"),
                                    "joint_papers": 0, "last_joint_year": w.get("publication_year"), "evidence_paper_ids": []})
            c["joint_papers"] += 1
            if len(c["evidence_paper_ids"]) < 5:
                c["evidence_paper_ids"].append(_id(w["id"]))
    return co


def author_texts(ids: list[str]) -> dict[str, str]:
    """Who, where, what for off-map people, from their OpenAlex author records, 50 per call."""
    out = {}
    for i in range(0, len(ids), 50):
        for a in oa_get("/authors", filter="ids.openalex:" + "|".join(ids[i:i + 50]), per_page=50,
                        select="id,display_name,topics,last_known_institutions")["results"]:
            inst = (a.get("last_known_institutions") or [{}])[0].get("display_name")
            out[_id(a["id"])] = render_stored({"institution": inst,
                                               "topics": [t["display_name"] for t in (a.get("topics") or [])[:6]]})
    return out


def edge(near: dict, far: dict, stats: dict | None = None, type: str = "coauthor") -> dict:
    """One connector hop with the end nearer the map as `a` (see link_edges)."""
    stats = stats or {}
    return {"a": near["author_id"], "a_name": near["name"], "b": far["author_id"], "b_name": far["name"],
            "b_institution": far.get("institution"), "joint_papers": stats.get("joint_papers"),
            "last_joint_year": stats.get("last_joint_year"), "evidence_paper_ids": stats.get("evidence_paper_ids"), "type": type}


def person(x: dict, via: str) -> dict:
    return {"author_id": x["author_id"], "name": x["name"], "institution": x.get("institution"), "via": via}


def touch(node: dict, co: dict, targets: list[str]) -> list[dict]:
    """On-map coauthors of `node`, best first: those in the targets' neighbourhood (meet), then any other."""
    ids = list(co)
    if not ids:
        return []
    met = rpc("meet", coauthors=ids, targets=targets)
    order = [m["node"] for m in met if m["node"] in co]
    rest = sorted(set(rpc("graph_members", ids=ids)) - set(order), key=lambda c: -co[c]["joint_papers"])
    return [edge(co[h], node, co[h]) for h in dict.fromkeys(order + rest)][:HITS]


def search(cand: dict, nearest: list[dict], target_vec: list[float] | None) -> tuple[list[dict], list[dict]]:
    """Connector people (candidate first) and the edges to write. Level 0: the candidate's own coauthors
    on the map. Level 1: the FANOUT off-map coauthors embedding closest to the target, their coauthors on
    the map. Fallback: a soft `similar` hop to the nearest researcher when they are near enough."""
    targets = [n["author_id"] for n in nearest]
    co = coauthors(cand["author_id"])
    if hits := touch(cand, co, targets):
        return [person(cand, "coauthor"), person(co[hits[0]["a"]], "map")], hits
    if co and target_vec is not None:
        texts = author_texts(list(co))
        ids = [c for c in co if c in texts]
        vecs = embed_dense([texts[c] for c in ids])
        for x in sorted(ids, key=lambda c: -dot(vecs[ids.index(c)], target_vec))[:FANOUT]:
            cox = coauthors(x)
            cox.pop(cand["author_id"], None)
            if hits := touch(co[x], cox, targets):
                return ([person(cand, "coauthor"), person(co[x], "coauthor"), person({"author_id": hits[0]["a"], "name": hits[0]["a_name"]}, "map")],
                        hits + [edge(co[x], cand, co[x])])
    if nearest and nearest[0]["similarity"] >= SIMILAR_FLOOR:
        return [person(cand, "similar"), person(nearest[0], "map")], [edge(nearest[0], cand, type="similar")]
    return [], []


# --- nodes -------------------------------------------------------------------------------------

def load(state: State) -> State:
    rows = sb_get("profiles", user_id=state["user_id"])
    if not rows:
        raise SystemExit(f"no profiles row for {state['user_id']}")
    source = rows[0].get("author_id") or rows[0]["anchor_author_id"]
    # graph.py ranks TARGET finalists for the welcome page; only the best MATCHES are routed and shown on /matches,
    # which bounds the OpenAlex and find_path cost per run. prospect.py seeds prospects from the routed ones.
    ranked = sorted(sb_get("candidates", user_id=state["user_id"]), key=lambda c: c["rank"])
    return {"source": source, "candidates": ranked[:MATCHES]}


def match(state: State) -> State:
    """Nearest on-map researchers per candidate: ONE query each over the whole map."""
    vecs = embed_dense([candidate_text(c["profile"]) for c in state["candidates"]])
    out = []
    for c, v in zip(state["candidates"], vecs):
        # The user is never a target: a route to yourself is no introduction.
        near = rpc("nearest_researchers", q=json.dumps(v), k=NEAREST, exclude=[state["source"]])
        out.append({**c, "nearest": [{**n, "similarity": round(n["similarity"], 4)} for n in near]})
    return {"matched": out}


def connect_one(cand: dict) -> dict:
    profile = cand["profile"]
    author_id = resolve(profile)
    out = {**cand, "author_id": author_id, "connector": None}
    if not author_id:
        return out
    if rpc("graph_members", ids=[author_id]):
        return {**out, "connector": []}       # already on the map: nothing to build
    target_vec = None
    if cand["nearest"]:
        row = sb_get("researchers", author_id=cand["nearest"][0]["author_id"])
        target_vec = json.loads(row[0]["embedding"]) if row and row[0].get("embedding") else None
    people, edges = search({"author_id": author_id, "name": profile["name"], "institution": profile.get("institution")},
                           cand["nearest"], target_vec)
    if not edges:
        return out
    rpc("link_edges", edges=edges)
    return {**out, "connector": people}


def connect(state: State) -> State:
    results = RunnableLambda(connect_one).batch(state["matched"], config={"max_concurrency": 1}, return_exceptions=True)
    out = []
    for c, r in zip(state["matched"], results):
        if isinstance(r, Exception):
            print(f"connect failed for {c['name']}:", r, file=sys.stderr)
            r = {**c, "author_id": None, "connector": None}
        out.append(r)
    return {"connected": out}


def route_one(source: str, cand: dict) -> dict:
    if cand["connector"] is None:
        return {**cand, "path": None, "path_p": None}
    # Up to two connector hops beyond the map, and one extra round so a longer, stronger chain can win.
    try:
        # 180 s: under a running load one search can take a minute; the search itself is capped server-side.
        rows = sorted(rpc("find_path", _timeout=180, source=source, target=cand["author_id"], max_hops=6, look_further=1), key=lambda r: r["step"])
    except Exception as ex:   # a slow database (a load running) costs this ONE route, not the run: faces and prospects still follow
        print(f"route failed for {cand['name']}: {type(ex).__name__}: {ex}", file=sys.stderr)
        return {**cand, "path": None, "path_p": None}
    if not rows:
        return {**cand, "path": None, "path_p": None}
    p = math.prod(float(r["probability"]) for r in rows if r["step"] > 0)
    return {**cand, "path": rows, "path_p": round(p, 6)}


def route(state: State) -> State:
    # Sequential: each find_path is database time; parallel calls just queue.
    return {"routed": [route_one(state["source"], c) for c in state["connected"]]}


FACES_PER_RUN = 20   # candidates plus connector hops scraped per run; the rest wait for the next run or `headshots.py <user>`


def faces(state: State) -> State:
    """Headshots for every candidate with an author id AND for the connector hops that link them to the map:
    the face gallery grows with the links, so a group photo later can match either end of a new link.
    People already in the gallery are skipped. Sequential like route: the model has two containers."""
    people = []
    for c in state["routed"]:
        p = c["profile"]
        if c["author_id"]:
            people.append((c["author_id"], p["name"], p.get("institution"), [p.get("homepage"), *(c.get("source_urls") or [])]))
        for h in c.get("connector") or []:
            if h.get("author_id") and h["author_id"] != c["author_id"]:
                people.append((h["author_id"], h.get("name") or h["author_id"], h.get("institution"), []))   # no page: a web search finds the portrait
    seen, todo = set(), []
    for x in people:
        if x[0] not in seen:
            seen.add(x[0]); todo.append(x)
    try:
        done = headshots.have_faces([x[0] for x in todo])
    except Exception as e:
        print("headshots: gallery check failed:", e, file=sys.stderr)
        done = set()
    for aid, name, inst, pages in [x for x in todo if x[0] not in done][:FACES_PER_RUN]:
        try:
            n = headshots.harvest(aid, name, pages, inst)
        except Exception as e:  # ponytail: a bad page never fails the run; the gallery is best effort
            print(f"headshots failed for {name}:", e, file=sys.stderr)
            n = 0
        print(f"headshots: {name}: {'stored' if n else 'none found'}", file=sys.stderr)
    return {}


def write(state: State) -> State:
    for c in state["routed"]:
        sb_patch("candidates", {k: c[k] for k in ("author_id", "nearest", "connector", "path", "path_p")},
                 user_id=state["user_id"], rank=c["rank"])
    return {}


def build():
    g = StateGraph(State)
    # write BEFORE faces: /matches polls for the stored paths, and the headshot scrape is minutes of Modal time.
    steps = [("load", load), ("match", match), ("connect", connect), ("route", route), ("write", write), ("faces", faces)]
    for name, fn in steps:
        g.add_node(name, fn)
    g.add_edge(START, steps[0][0])
    for (a, _), (b, _) in zip(steps, steps[1:]):
        g.add_edge(a, b)
    g.add_edge(steps[-1][0], END)
    return g.compile()


if __name__ == "__main__":
    final = build().invoke({"user_id": sys.argv[1]})
    for c in final["routed"]:
        near = f"{c['nearest'][0]['name']} {c['nearest'][0]['similarity']:.2f}" if c["nearest"] else "-"
        conn = " > ".join(f"{p['name'] or p['author_id']}" + (" ~" if p["via"] == "similar" else "") for p in c["connector"]) \
            if c["connector"] else ("on the map" if c["connector"] == [] else "none")
        hops = " > ".join(r["name"] or r["author_id"] for r in c["path"]) if c["path"] else "no route"
        print(f"{c['rank']:>2} {c['name']:<26} {c['author_id'] or '?':<12} nearest: {near}\n"
              f"    connector: {conn}\n    p={c['path_p'] or 0:.3f}  {hops}")
    print(json.dumps({"candidates": len(final["candidates"]),
                      "connected": sum(1 for c in final["routed"] if c["connector"] is not None),
                      "routed": sum(1 for c in final["routed"] if c["path"])}))
    # The pipeline ends with prospects: every routed candidate gets a verdict (prospect.py).
    import prospect
    prospect.run(sys.argv[1])
