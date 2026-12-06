"""Network integration: brings the web finds that made the user's top ten into the map, as researchers.

    cd pipeline && SUPABASE_URL=... SUPABASE_SERVICE_KEY=... .venv/bin/python connect.py <user_id>

1. pick: the SAME merged ranking /matches shows (backend embedding/matches.py rank_matches: the map's
   nearest researchers and graph.py's web finds, scored by the matcher model in one space). Only the web
   finds inside the top MATCHES go on; map researchers are already in the graph.
2. match: each one's nearest map researchers (nearest_researchers over researchers.embedding).
3. connect, crawler-style, per web find:
   - its OpenAlex works give coauthors, and its most frequent recent affiliation gives a department, whose
     colleagues come from the same OpenAlex query the crawler uses. Any of them on the map is a direct link
     (coauthor or same_department edge).
   - none: a bidirectional search between the web find and its nearest researcher. Each side grows level by
     level (alternating), every person expanding their FANOUT coauthors and department colleagues that embed
     closest to the other side, each with their own OpenAlex search (the target's first level is read from
     the graph). It stops when the sides meet, or the web find's side touches the map near a target (the
     nearest researchers or the user's start): MAX_DEPTH levels per side, OA_BUDGET calls as a safety stop.
     Routing from the user is find_path's, bidirectional over path_edges, capped at 6 hops.
     Nothing found: a soft `similar` hop to the nearest researcher (when near enough), so a route still exists.
   - the web find gets its own `researchers` row with its vector, so it is matchable for every user from now
     on. It is marked by discovered_for / discovered_at, columns the crawler's loader never sends, and has no
     depth and no fetched_at: "depth is null" means discovered, not yet crawled. When the crawler reaches the
     person, its upsert wins (a richer row) and the marker survives; fetched_at > embedded_at then tells the
     backfill to re-embed. Rows the crawler already holds are never overwritten here.
   Hops are written by link_edges, then find_path routes from the user (or the researcher they know).

The model is called through the Modal SDK (backend embedding/remote.py), the same login as the faces.
The same run fills the face gallery: for each linked candidate, headshots.py scrapes the pages graph.py
found and embeds them with the face model on Modal (login: `cd backend && uv run modal token new` in the
workspace that deployed `prospect-faces`). A user's group photo matched against them is a `photo` hop.
"""
import datetime as dt
import json
import math
import os
import sys
import time
from collections import Counter
from typing import TypedDict

import httpx
from langchain_core.runnables import RunnableLambda
from langgraph.graph import END, START, StateGraph

import headshots
from graph import EMBED_MODEL, EMBED_URL, sb_get, _sb  # also puts backend/ on sys.path
from embedding import remote as remote_embed  # noqa: E402  the matcher model on Modal (SDK, no public URL)
from embedding.matches import rank_matches  # noqa: E402  the ranking /matches shows
from embedding.stored_profiles import render_stored  # noqa: E402  the format researchers.embedding was built from

OA = "https://api.openalex.org"
MATCHES = int(os.environ.get("MATCHES", "10"))   # the ten /matches shows, two rows of five
NEAREST = 5   # on-map researchers kept per candidate; all of them are meeting targets
FANOUT = 5    # people each person expands, closest to the other side first: 5, 25, 125 per side
MAX_DEPTH = 3   # levels per side; find_path's 6-hop cap bounds the whole route
PREVIEW = 30    # neighbours per person scored by the model (their most joint work first)
PARALLEL = 5    # OpenAlex lookups in flight per level
OA_BUDGET = 1200  # OpenAlex calls per web find, a safety stop (a person costs 2: works, department search)
HITS = 10     # on-map neighbours linked per person; find_path picks among them
WORKS = 200   # one OpenAlex page, newest first
SIMILAR_FLOOR = 0.3   # below this the soft hop is not offered: the nearest person is not really near
DEPT_YEARS = 3        # the crawler's window for "current department"
COLLEAGUES = 200      # the crawler's max_department_colleagues
DEPT_WORDS = ("department", "dept.", "school", "faculty", "institute", "centre", "center", "division",
              "laboratory", "program", "unit")
RESEARCHER_COLS = {"name", "orcid", "first_paper_year", "papers", "papers_last_2y", "institution_id", "institution",
                   "past_institutions", "role", "role_inferred", "topics", "venues", "recent_papers", "students",
                   "group_size", "openings", "upcoming_talk", "works_count", "cited_by_count", "h_index", "i10_index",
                   "display_name_alternatives", "department", "raw_affiliation"}


class State(TypedDict, total=False):
    user_id: str
    source: str
    candidates: list[dict]
    matched: list[dict]
    connected: list[dict]
    routed: list[dict]


# --- external seams (swapped by the test) ------------------------------------------------------

_budget = [OA_BUDGET]   # OpenAlex calls left for the current web find's off-map search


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
    if r.is_error:   # not raise_for_status: its message carries the full URL, api_key included, into the logs
        raise httpx.HTTPStatusError(f"OpenAlex {r.status_code} on {path}", request=r.request, response=r)
    return r.json()


def oa(path: str, **params) -> dict:
    _budget[0] -= 1
    return oa_get(path, **params)


def rpc(fn: str, _timeout: float = 60, **args):
    r = _sb().post(f"/rpc/{fn}", json=args, timeout=_timeout)
    r.raise_for_status()
    return r.json()


def sb_patch(table: str, row: dict, **eq) -> None:
    _sb().patch(f"/{table}", params={k: f"eq.{v}" for k, v in eq.items()}, json=row,
                headers={"Prefer": "return=minimal"}).raise_for_status()


def sb_insert(table: str, row: dict) -> None:
    """Insert, never overwrite: a row someone else wrote (the crawler) wins."""
    _sb().post(f"/{table}", params={"on_conflict": "author_id"}, json=row,
               headers={"Prefer": "resolution=ignore-duplicates,return=minimal"}).raise_for_status()


def stored(author_id: str) -> bool:
    return bool(_sb().get("/researchers", params={"select": "author_id", "author_id": f"eq.{author_id}"}).raise_for_status().json())


_local = None


def embed_dense(texts: list[str]) -> list[list[float]]:
    """Jeremy's model on Modal; the vectors are compared against his column, so NOTHING of a different model may
    stand in. When Modal is unreachable, the SAME model (graph.EMBED_MODEL) is loaded here instead: identical
    weights, identical vectors, about a minute of start-up."""
    global _local
    if not texts:
        return []
    try:
        return remote_embed.embed(texts, EMBED_URL)
    except Exception as ex:
        print(f"embed service unavailable ({type(ex).__name__}: {ex}); loading {EMBED_MODEL} locally", file=sys.stderr)
        if _local is None:
            from sentence_transformers import SentenceTransformer
            _local = SentenceTransformer(EMBED_MODEL)
        return [v.tolist() for v in _local.encode(texts, normalize_embeddings=True)]


class _SB:
    """The two calls rank_matches makes, over this script's service-role client."""
    def select(self, table: str, params: dict) -> list[dict]:
        return _sb().get(f"/{table}", params=params).raise_for_status().json()

    def rpc(self, fn: str, args: dict):
        return rpc(fn, **args)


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
    """OpenAlex author id for a profile: its own id, its ORCID, else a name search confirmed by the institution.
    No confirmation, no id: a common name's top hit is often someone else (a namesake physician, say), and a
    wrong id brings in the wrong person's papers, row and links. Only a lone hit for a profile with no
    institution to check is taken as is."""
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
    return _id(hits[0]["id"]) if len(hits) == 1 and not words else None


def works_of(author_id: str) -> list[dict]:
    return oa("/works", filter=f"authorships.author.id:{author_id}", per_page=WORKS, sort="publication_year:desc",
              select="id,publication_year,authorships")["results"]


def coauthors(author_id: str, works: list[dict]) -> dict[str, dict]:
    """Coauthors on the author's newest WORKS, with what the edge needs."""
    co: dict[str, dict] = {}
    for w in works:
        for au in w["authorships"]:
            cid = _id(au["author"].get("id"))
            if not cid or cid == author_id:
                continue
            c = co.setdefault(cid, {"author_id": cid, "name": au["author"].get("display_name"), "type": "coauthor",
                                    "institution": (au.get("institutions") or [{}])[0].get("display_name"),
                                    "joint_papers": 0, "last_joint_year": w.get("publication_year"), "evidence_paper_ids": []})
            c["joint_papers"] += 1
            if len(c["evidence_paper_ids"]) < 5:
                c["evidence_paper_ids"].append(_id(w["id"]))
    return co


def affiliation(author_id: str, works: list[dict]) -> dict:
    """The crawler's rule: the most frequent raw affiliation text of the last DEPT_YEARS years; the department
    is its first part that names one ("Department of X, University of Y, ..." -> "Department of X")."""
    since = dt.date.today().year - DEPT_YEARS
    seen: Counter = Counter()
    inst = {}
    for w in works:
        if (w.get("publication_year") or 0) < since:
            continue
        for au in w["authorships"]:
            if _id(au["author"].get("id")) != author_id:
                continue
            for s in au.get("raw_affiliation_strings") or []:
                seen[s] += 1
                inst.setdefault(s, _id((au.get("institutions") or [{}])[0].get("id")))
    for raw, _ in seen.most_common():
        dept = next((part.strip() for part in raw.split(",") if any(k in part.lower() for k in DEPT_WORDS)), None)
        if dept:
            return {"raw_affiliation": raw, "department": dept, "institution_id": inst.get(raw)}
    raw = seen.most_common(1)[0][0] if seen else None
    return {"raw_affiliation": raw, "department": None, "institution_id": inst.get(raw)}


def colleagues(author_id: str, aff: dict) -> dict[str, dict]:
    """Department colleagues, as the crawler finds them: the institution's recent works whose affiliation text
    names the department, keeping authors whose OWN authorship names it AND lists the same institution (the
    works filter alone lets a coauthor's "Department of Computer Science" at another school through). Most
    papers first."""
    if not aff.get("department") or not aff.get("institution_id"):
        return {}
    dept = aff["department"]
    since = f"{dt.date.today().year - DEPT_YEARS}-01-01"
    works = oa("/works", filter=f'authorships.institutions.id:{aff["institution_id"]},'
                                f'raw_affiliation_strings.search:"{dept.replace(chr(34), "")}",from_publication_date:{since}',
               per_page=200, select="id,authorships")["results"]
    out: dict[str, dict] = {}
    for w in works:
        for au in w["authorships"]:
            cid = _id(au["author"].get("id"))
            if not cid or cid == author_id or not any(dept.lower() in s.lower() for s in au.get("raw_affiliation_strings") or []):
                continue
            if aff["institution_id"] not in {_id(i.get("id")) for i in au.get("institutions") or []}:
                continue
            c = out.setdefault(cid, {"author_id": cid, "name": au["author"].get("display_name"), "type": "same_department",
                                     "institution": (au.get("institutions") or [{}])[0].get("display_name"), "papers": 0,
                                     "department": dept})
            c["papers"] += 1
    return dict(sorted(out.items(), key=lambda kv: -kv[1]["papers"])[:COLLEAGUES])


def neighbours(author_id: str) -> tuple[dict[str, dict], dict]:
    """Coauthors and department colleagues; a coauthor link wins over a shared department. Plus the affiliation."""
    works = works_of(author_id)
    aff = affiliation(author_id, works)
    col = colleagues(author_id, aff)
    # The crawler's researchers.department_colleagues shape, for the row add_researcher writes.
    aff["department_colleagues"] = [{"id": c["author_id"], "name": c["name"], "papers": c["papers"],
                                     "source": "openalex_affiliation_search"} for c in col.values()] or None
    return {**col, **coauthors(author_id, works)}, aff


def is_openalex(i: str | None) -> bool:
    """Graph nodes that are not OpenAlex authors (hackathon judges, 'judge-<slug>') cannot be expanded there."""
    return bool(i) and i[0] == "A" and i[1:].isdigit()


def author_info(ids: list[str]) -> dict[str, dict]:
    """Who, where, what for people found on OpenAlex: name, institution and the render_stored text, 50 per call."""
    out = {}
    ids = [i for i in ids if is_openalex(i)]
    for i in range(0, len(ids), 50):
        for a in oa("/authors", filter="ids.openalex:" + "|".join(ids[i:i + 50]), per_page=50,
                    select="id,display_name,topics,last_known_institutions")["results"]:
            inst = (a.get("last_known_institutions") or [{}])[0].get("display_name")
            out[_id(a["id"])] = {"name": a.get("display_name"), "institution": inst,
                                 "text": render_stored({"institution": inst,
                                                        "topics": [t["display_name"] for t in (a.get("topics") or [])[:6]]})}
    return out


def db_neighbours(author_id: str) -> dict[str, dict]:
    """A map researcher's links as the graph already holds them (no OpenAlex): the target side's first level."""
    rows = _sb().get("/path_edges", params={"select": "a,b,type,p,joint_papers,last_joint_year,b_name,b_institution",
                                            "or": f"(a.eq.{author_id},b.eq.{author_id})", "order": "p.desc",
                                            "limit": str(PREVIEW * 4)}).raise_for_status().json()
    out = {}
    for r in rows:
        other = r["b"] if r["a"] == author_id else r["a"]
        out.setdefault(other, {"author_id": other, "type": r["type"], "joint_papers": r.get("joint_papers"),
                               "last_joint_year": r.get("last_joint_year"),
                               "name": r.get("b_name") if r["b"] == other else None,
                               "institution": r.get("b_institution") if r["b"] == other else None})
    return out


def edge(near: dict, far: dict, stats: dict | None = None, type: str | None = None) -> dict:
    """One connector hop with the end nearer the map as `a` (see link_edges)."""
    stats = stats or {}
    return {"a": near["author_id"], "a_name": near["name"], "b": far["author_id"], "b_name": far["name"],
            "b_institution": far.get("institution"), "joint_papers": stats.get("joint_papers"),
            "last_joint_year": stats.get("last_joint_year"), "evidence_paper_ids": stats.get("evidence_paper_ids"),
            "department": stats.get("department"), "type": type or stats.get("type") or "coauthor"}


def person(x: dict, via: str) -> dict:
    return {"author_id": x["author_id"], "name": x["name"], "institution": x.get("institution"), "via": via}


def touch(node: dict, nb: dict, targets: list[str]) -> list[dict]:
    """On-map neighbours of `node`, best first: those in the targets' neighbourhood (meet), then any other."""
    ids = list(nb)
    if not ids:
        return []
    met = rpc("meet", coauthors=ids, targets=targets)
    order = [m["node"] for m in met if m["node"] in nb]
    rest = sorted(set(rpc("graph_members", ids=ids)) - set(order),
                  key=lambda c: (nb[c]["type"] != "coauthor", -(nb[c].get("joint_papers") or nb[c].get("papers") or 0)))
    return [edge(nb[h], node, nb[h]) for h in dict.fromkeys(order + rest)][:HITS]


def chain(seq: list[dict], links: list[dict]) -> tuple[list[dict], list[dict]]:
    """People and edges for a chain that runs from the candidate (first) to the map (last). links[i] holds the
    stats of the tie between seq[i] and seq[i + 1]; the later node is always `a`, so every off-map node is a `b`."""
    edges = [edge(seq[i + 1], seq[i], links[i]) for i in range(len(links))]
    people = [person(seq[i], edges[i]["type"]) for i in range(len(edges))] + [person(seq[-1], "map")]
    return people, edges


def _lineage(tree: dict, x: str) -> tuple[list[dict], list[dict]]:
    """Nodes from x back to its side's root, and the stats of each tie on the way."""
    nodes, links = [], []
    while x is not None:
        nodes.append(tree[x]["node"])
        if tree[x]["parent"] is not None:
            links.append(tree[x]["stats"])
        x = tree[x]["parent"]
    return nodes, links


def grow(tree: dict, frontier: list[str], toward: list[float], other: dict) -> list[str]:
    """One level of one side: each frontier person's FANOUT neighbours closest to the OTHER side (by the model)
    join the tree and get their own neighbours from OpenAlex. Returns the new frontier."""
    picks: dict[str, tuple[str, dict]] = {}
    for x in frontier:
        nb = tree[x]["nb"] or {}
        fresh = [n for n in nb if n not in tree and n not in picks and is_openalex(n)]
        fresh = sorted(fresh, key=lambda n: -(nb[n].get("joint_papers") or nb[n].get("papers") or 0))[:PREVIEW]
        for n in fresh:
            picks[n] = (x, nb[n])
    if not picks or _budget[0] <= 0:
        return []
    info = author_info(list(picks))
    ids = [n for n in picks if n in info]
    vecs = dict(zip(ids, embed_dense([info[n]["text"] for n in ids])))
    chosen = []
    for x in frontier:
        mine = [n for n in ids if picks[n][0] == x]
        chosen += sorted(mine, key=lambda n: -dot(vecs[n], toward))[:FANOUT]
    chosen = [n for n in chosen if _budget[0] >= 2]   # each person costs a works call and a department search
    for n, (nb_n, _) in zip(chosen, RunnableLambda(neighbours).batch(chosen, config={"max_concurrency": PARALLEL})):
        par, st = picks[n]
        node = {"author_id": n, "name": info[n]["name"] or st.get("name"), "institution": info[n]["institution"] or st.get("institution")}
        tree[n] = {"node": node, "parent": par, "stats": st, "nb": nb_n}
    return chosen


def bisearch(cand: dict, nb: dict, target: dict, cand_vec: list[float], target_vec: list[float],
             targets: list[str]) -> tuple[list[dict], list[dict]]:
    """Bidirectional search between the candidate (off the map) and its nearest researcher (on it). The
    candidate side grows from OpenAlex from the start; the target side's first level is its links in the graph,
    and from there every person it reaches gets their own OpenAlex search too. Levels alternate. They meet
    when a person on one side has the other side's person as a coauthor or department colleague; the candidate
    side also stops when it touches the map near a target (meet). Returns the chain or ([], [])."""
    A = {cand["author_id"]: {"node": cand, "parent": None, "stats": None, "nb": nb}}
    B = {target["author_id"]: {"node": target, "parent": None, "stats": None, "nb": db_neighbours(target["author_id"])}}
    front_a, front_b = [cand["author_id"]], [target["author_id"]]
    for _ in range(MAX_DEPTH):
        front_a = grow(A, front_a, target_vec, B)
        for x in front_a:
            nbx = {k: v for k, v in A[x]["nb"].items() if k not in A}
            if hits := touch(A[x]["node"], nbx, targets):
                seq, links = _lineage(A, x)
                p, e = chain(seq[::-1] + [{"author_id": hits[0]["a"], "name": hits[0]["a_name"]}], links[::-1] + [nbx[hits[0]["a"]]])
                return p, hits + e[:-1]
            if met := next((n for n in nbx if n in B), None):
                return _join(A, x, B, met, nbx[met])
        front_b = grow(B, front_b, cand_vec, A)
        for y in front_b:
            if met := next((n for n in B[y]["nb"] if n in A), None):
                return _join(A, met, B, y, B[y]["nb"][met])
        if not front_a and not front_b:
            break
    return [], []


def _join(A: dict, x: str, B: dict, y: str, stats: dict) -> tuple[list[dict], list[dict]]:
    """The chain candidate .. x (side A), then y .. the first map person on side B (its root or a first-level
    link, both already in the graph), with `stats` for the x - y tie."""
    a_nodes, a_links = _lineage(A, x)
    b_nodes, b_links = _lineage(B, y)
    cut = max(0, len(b_nodes) - 2)   # the last two of B's lineage (first level, root) are on the map: stop at the first
    b_nodes, b_links = b_nodes[:cut + 1], b_links[:cut]
    return chain(a_nodes[::-1] + b_nodes, a_links[::-1] + [stats] + b_links)


def search(cand: dict, nearest: list[dict], target_vec: list[float] | None, cand_vec: list[float] | None = None,
           source: str | None = None) -> tuple[list[dict], list[dict], dict]:
    """Connector people (candidate first), the edges to write, and the candidate's affiliation. Direct: its own
    coauthors or department colleagues on the map. Else the bidirectional search toward its nearest researcher;
    nothing found: a soft `similar` hop to that researcher (when near enough). Never both: a soft hop (p 0.10)
    would beat most real chains in find_path and hide the actual introduction."""
    _budget[0] = OA_BUDGET
    targets = [n["author_id"] for n in nearest] + ([source] if source else [])
    nb, aff = neighbours(cand["author_id"])
    if hits := touch(cand, nb, targets):
        return [person(cand, hits[0]["type"]), person(nb[hits[0]["a"]], "map")], hits, aff
    if nb and nearest and target_vec is not None and cand_vec is not None:
        people, edges = bisearch(cand, nb, nearest[0], cand_vec, target_vec, targets)
        if edges:
            return people, edges, aff
    if nearest and nearest[0]["similarity"] >= SIMILAR_FLOOR:
        return [person(cand, "similar"), person(nearest[0], "map")], [edge(nearest[0], cand, type="similar")], aff
    return [], [], aff


# --- nodes -------------------------------------------------------------------------------------

def load(state: State) -> State:
    rows = sb_get("profiles", user_id=state["user_id"])
    if not rows:
        raise SystemExit(f"no profiles row for {state['user_id']}")
    source = rows[0].get("author_id") or rows[0].get("anchor_author_id")
    # Only the web finds that made the merged top ten: the ones the user will see on /matches.
    top = rank_matches(_SB(), state["user_id"], k=MATCHES, embed_url=EMBED_URL)["matches"]
    keep = {m["web_rank"] for m in top if m["source"] == "new"}
    print(f"top {len(top)}: {len(top) - len(keep)} from the map, {len(keep)} web finds", file=sys.stderr)
    # The ten /matches shows are candidates ranks 1..MATCHES (matches.js TOP, prospect.selected): every one of them is
    # joined and routed, plus any web find the merged list ranks. On 2026-12-06 the merged rule alone routed 1 of 10 and
    # the page showed nine people with no path (Marc).
    ranked = sorted((c for c in sb_get("candidates", user_id=state["user_id"]) if c["rank"] in keep or c["rank"] <= MATCHES), key=lambda c: c["rank"])
    return {"source": source, "candidates": ranked}


def match(state: State) -> State:
    """Nearest on-map researchers per candidate: ONE query each over the whole map."""
    vecs = embed_dense([candidate_text(c["profile"]) for c in state["candidates"]])
    out = []
    for c, v in zip(state["candidates"], vecs):
        # The user is never a target: a route to yourself is no introduction.
        near = rpc("nearest_researchers", q=json.dumps(v), k=NEAREST, exclude=[x for x in [state.get("source")] if x])
        out.append({**c, "vec": v, "nearest": [{**n, "similarity": round(n["similarity"], 4)} for n in near]})
    return {"matched": out}


def add_researcher(author_id: str, profile: dict, aff: dict, user_id: str | None = None) -> None:
    """The web find's own researchers row, shaped like the crawler's, and its vector: matchable for everyone.
    No fetched_at (that is the crawler's OpenAlex fetch time, which drives re-embedding) and no depth."""
    row = {k: v for k, v in profile.items() if k in RESEARCHER_COLS}
    row.update({k: v for k, v in aff.items() if v}, author_id=author_id, discovered_for=user_id,
               discovered_at=dt.datetime.now(dt.timezone.utc).isoformat())
    sb_insert("researchers", row)
    rpc("set_embeddings", rows=[{"author_id": author_id, "v": embed_dense([render_stored(row)])[0]}])


def connect_one(cand: dict, source: str | None = None, user_id: str | None = None) -> dict:
    profile = cand["profile"]
    author_id = resolve(profile)
    out = {**cand, "author_id": author_id, "connector": None}
    if not author_id:
        return out
    new_row = not stored(author_id)
    if rpc("graph_members", ids=[author_id]):           # already linked (an unexpanded node, or a crawler row)
        if new_row:
            works = works_of(author_id)
            add_researcher(author_id, profile, affiliation(author_id, works), user_id)
        return {**out, "connector": []}
    target_vec = None
    if cand["nearest"]:
        row = sb_get("researchers", author_id=cand["nearest"][0]["author_id"])
        target_vec = json.loads(row[0]["embedding"]) if row and row[0].get("embedding") else None
    me = {"author_id": author_id, "name": profile["name"], "institution": profile.get("institution")}
    people, edges, aff = search(me, cand["nearest"], target_vec, cand.get("vec"), source)
    if new_row:   # before link_edges: the row makes it a graph member either way
        add_researcher(author_id, profile, aff, user_id)
    if not edges:
        return out
    rpc("link_edges", edges=edges)
    return {**out, "connector": people}


def connect(state: State) -> State:
    results = RunnableLambda(lambda c: connect_one(c, state.get("source"), state["user_id"])).batch(
        state["matched"], config={"max_concurrency": PARALLEL}, return_exceptions=True)
    out = []
    for c, r in zip(state["matched"], results):
        if isinstance(r, Exception):
            print(f"connect failed for {c['name']}:", r, file=sys.stderr)
            r = {**c, "author_id": None, "connector": None}
        out.append(r)
    return {"connected": out}


def route_one(source: str | None, cand: dict) -> dict:
    if cand["connector"] is None or not source:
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
    # In parallel: find_path answers in about a second on the upgraded database (it queued for a minute on Nano).
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=PARALLEL) as pool:
        return {"routed": list(pool.map(lambda c: route_one(state.get("source"), c), state["connected"]))}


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
    steps = [("load", load), ("match", match), ("connect", connect), ("route", route), ("write", write)]
    if os.environ.get("CONNECT_FACES", "1") != "0":   # CONNECT_FACES=0: the research route runs headshots.py separately afterwards
        steps.append(("faces", faces))
    for name, fn in steps:
        g.add_node(name, fn)
    g.add_edge(START, steps[0][0])
    for (a, _), (b, _) in zip(steps, steps[1:]):
        g.add_edge(a, b)
    g.add_edge(steps[-1][0], END)
    return g.compile()


if __name__ == "__main__":
    # Prospecting (scraped signals, forecast) does not depend on the routes: it runs alongside the join, then a cheap
    # second pass writes the introduction hop into each action once the paths exist.
    import threading
    import prospect
    side = threading.Thread(target=lambda: prospect.run(sys.argv[1]), daemon=True)
    side.start()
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
    side.join()
    prospect.run(sys.argv[1])   # graph-only pass: actions pick up the hop names from the paths just written
