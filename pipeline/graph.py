"""Research pipeline: find researchers who fit a user, build `researchers`-shaped profiles for
them, rank, read the finalists' homepages, write the top N to Supabase `candidates`.

    cd pipeline && uv pip install -p .venv/bin/python -r requirements.txt
    OPENROUTER_API_KEY=... OPENALEX_API_KEY=... SUPABASE_URL=... SUPABASE_SERVICE_KEY=... .venv/bin/python graph.py <user_id>
    OPENROUTER_API_KEY=... .venv/bin/python graph.py fake.json      # a profile from a file, nothing written

Input is the user's `profiles` row (display_name, onboarding {field, reach, goal}) plus their
`researchers` row and recent paper titles when they are in the atlas.

Discovery and profile building come from OpenAlex, the same source the `researchers` table was built
from: works search by the user's field, authors aggregated across the hits, author records for the
card. No LLM touches that part, so it costs nothing and never invents a person. The LLM (Claude through
OpenRouter) does two things: turns the user's text into search queries, and reads the FINALISTS' web
pages for what OpenAlex lacks (title, openings, talks, group size). A run stops spending at BUDGET_USD
(default 3); a run costs about $0.25 and about 50 OpenAlex requests. Set EMBED_URL to Jeremy's embedding endpoint
(POST {"texts": [...]} -> {"vectors": [[...]]}); without it a TF-IDF stand-in does the ranking.
connect.py then joins the written candidates to the graph and routes to them.
"""
import datetime as dt
import json
import math
import os
import re
import sys
import threading
import time
from collections import Counter, defaultdict
from typing import TypedDict

import httpx
from langchain_core.runnables import RunnableLambda
from langchain_openai import ChatOpenAI
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field

MODEL = "anthropic/claude-sonnet-5.5"
TARGET = int(os.environ.get("CANDIDATES", "20"))
# Over-collect so the rank does real work; OpenAlex candidates are free, so collect generously.
COLLECT = TARGET * 4
QUERIES = 6
SINCE = dt.date.today().year - 5          # works older than this do not count toward discovery
BUDGET_USD = float(os.environ.get("BUDGET_USD", "3"))
OA = "https://api.openalex.org"
# The Exa engine does ONE search and prepends the results, so a call costs a known amount
# (about a cent at 3 results); the native engine loops and the cost is open-ended.
WEB = {"plugins": [{"id": "web", "engine": "exa", "max_results": 4}]}
WORK_FIELDS = ("id,doi,display_name,publication_year,publication_date,cited_by_count,authorships,"
               "primary_topic,primary_location,abstract_inverted_index")
AUTHOR_FIELDS = ("id,display_name,orcid,works_count,cited_by_count,summary_stats,last_known_institutions,"
                 "affiliations,topics,counts_by_year,display_name_alternatives")


# --- schemas -----------------------------------------------------------------------------------

class Queries(BaseModel):
    queries: list[str] = Field(description="Short keyword searches over paper titles and abstracts, each aimed at a different corner of the field")
    institutions: list[str] = Field([], description="Institutions the user named wanting to reach, if any")


class Paper(BaseModel):
    title: str
    year: int | None = None
    venue: str | None = None
    url: str | None = None


class Stint(BaseModel):
    institution: str
    start_year: int | None = None
    end_year: int | None = None


class Enrichment(BaseModel):
    """What a homepage says and OpenAlex cannot. The crawler's signal vocabulary is kept so the UI
    renders both the same way: students yes/no/unknown, openings text/'unknown', talk text/'none'."""
    role: str | None = Field(None, description="Current title ONLY, under eight words, e.g. 'Associate Professor'; no sources or history")
    department: str | None = Field(None, description="Department or lab name only")
    homepage: str | None = None
    students: str = Field("unknown", description="'yes', 'no' or 'unknown'")
    group_size: int | None = Field(None, description="People listed on a lab page, if one was read")
    openings: str = Field("unknown", description="Quoted text of an open-position note, else 'unknown'")
    upcoming_talk: str = Field("none", description="Title, venue and date of an announced talk, else 'none'")
    status: str = Field("unknown", description="'active' (research post), 'left_academia' (industry, licensing, clinical-only), 'retired', 'deceased' or 'unknown'")
    source_urls: list[str] = []


class State(TypedDict, total=False):
    user_id: str
    user: dict
    user_text: str
    queries: list[str]
    institutions: list[str]
    candidates: list[dict]
    profiles: list[dict]
    ranked: list[dict]


# --- external seams (swapped by the test) ------------------------------------------------------

spent = 0.0
_spent_lock = threading.Lock()


class BudgetExceeded(RuntimeError):
    pass


def _llm(web: bool):
    body = {"usage": {"include": True}, **(WEB if web else {})}   # usage.include makes OpenRouter return cost
    return ChatOpenAI(model=MODEL, base_url="https://openrouter.ai/api/v1", api_key=os.environ["OPENROUTER_API_KEY"],
                      max_tokens=8000, timeout=300, extra_body=body)


def _call(messages, schema, web: bool = False):
    """Every model call goes through here so the budget is checked BEFORE and charged AFTER."""
    global spent
    if spent >= BUDGET_USD:
        raise BudgetExceeded(f"${spent:.2f} spent, budget ${BUDGET_USD:.2f}")
    out = _llm(web).with_structured_output(schema, method="json_schema", include_raw=True).invoke(messages)
    with _spent_lock:
        spent += out["raw"].response_metadata.get("token_usage", {}).get("cost") or 0.0
    return out["parsed"]


def llm_queries(prompt: str) -> Queries:
    return _call(prompt, Queries)


def llm_enrich(prompt: str) -> Enrichment:
    return _call(prompt, Enrichment, web=True)


# Without a key OpenAlex shares a budget of about 100 requests a day across the whole IP; a run
# needs about 90. The key goes in a HEADER, never the query string, so it stays out of error text.
_oa = httpx.Client(base_url=OA, timeout=60,
                   params={"mailto": os.environ["OPENALEX_MAILTO"]} if os.environ.get("OPENALEX_MAILTO") else None,
                   headers={"Authorization": f"Bearer {os.environ['OPENALEX_API_KEY']}"} if os.environ.get("OPENALEX_API_KEY") else None)


def oa(path: str, **params) -> dict:
    """Unkeyed OpenAlex allows 10 requests a second and answers bursts with 429; back off and retry."""
    for attempt in range(4):
        r = _oa.get(path, params={k.replace("_", "-"): v for k, v in params.items()})
        if r.status_code != 429:
            r.raise_for_status()
            return r.json()
        time.sleep(1.5 * 2 ** attempt)
    r.raise_for_status()


def _sb() -> httpx.Client:
    return httpx.Client(
        base_url=os.environ["SUPABASE_URL"] + "/rest/v1", timeout=60,
        headers={"apikey": os.environ["SUPABASE_SERVICE_KEY"],
                 "Authorization": f"Bearer {os.environ['SUPABASE_SERVICE_KEY']}"})


def sb_get(table: str, **params) -> list[dict]:
    """Bare values are equality filters (connect.py relies on that); PostgREST operators and the
    select/order/limit keywords pass through."""
    def fmt(k, v):
        return v if k in ("select", "order", "limit") or re.match(r"^(eq|neq|cs|in|gte|lte|like|ilike)\.", str(v)) else f"eq.{v}"
    r = _sb().get(f"/{table}", params={k: fmt(k, v) for k, v in params.items()})
    r.raise_for_status()
    return r.json()


def sb_replace(table: str, user_id: str, rows: list[dict]) -> None:
    with _sb() as http:
        http.delete(f"/{table}", params={"user_id": f"eq.{user_id}"}).raise_for_status()
        http.post(f"/{table}", json=rows, headers={"Prefer": "return=minimal"}).raise_for_status()


def embed(texts: list[str]) -> list[dict]:
    """Sparse vectors as {key: weight}. Jeremy's endpoint when EMBED_URL is set, else TF-IDF.
    ponytail: TF-IDF stand-in ranks on shared vocabulary only, no semantics; drop it once EMBED_URL exists."""
    if url := os.environ.get("EMBED_URL"):
        vecs = httpx.post(url, json={"texts": texts}, timeout=120).raise_for_status().json()["vectors"]
        return [dict(enumerate(v)) for v in vecs]
    toks = [re.findall(r"[a-z][a-z0-9-]{2,}", t.lower()) for t in texts]
    df = Counter(w for t in toks for w in set(t))
    n = len(texts)
    return [{w: c / len(t) * (math.log((1 + n) / (1 + df[w])) + 1) for w, c in Counter(t).items()}
            for t in toks]


def cosine(a: dict, b: dict) -> float:
    dot = sum(v * b.get(k, 0.0) for k, v in a.items())
    na, nb = math.sqrt(sum(v * v for v in a.values())), math.sqrt(sum(v * v for v in b.values()))
    return dot / (na * nb) if na and nb else 0.0


# --- OpenAlex helpers --------------------------------------------------------------------------

def short(x):
    return x.rsplit("/", 1)[-1] if x else None


def venue(w):
    return ((w.get("primary_location") or {}).get("source") or {}).get("display_name")


def abstract(w) -> str:
    inv = w.get("abstract_inverted_index") or {}
    return " ".join(t for _, t in sorted((p, t) for t, ps in inv.items() for p in ps))


# --- nodes -------------------------------------------------------------------------------------

def load_user(state: State) -> State:
    if state.get("user"):
        user = state["user"]          # a fake profile from a file; the run prints and writes nothing
    else:
        rows = sb_get("profiles", user_id=state["user_id"])
        if not rows:
            raise SystemExit(f"no profiles row for {state['user_id']}")
        user = rows[0]
    me, titles = {}, []
    if aid := user.get("author_id"):
        me = (sb_get("researchers", author_id=aid) or [{}])[0]
        titles = [p["title"] for p in sb_get("papers", author_ids=f"cs.{{{aid}}}", select="title,year",
                                             order="year.desc", limit="10") if p.get("title")]
    ob = user.get("onboarding") or {}
    lines = [f"Name: {user['display_name']}",
             f"Research: {ob.get('field', '')}",
             f"Wants an introduction to: {ob.get('reach', '')}",
             f"Goal: {ob.get('goal', '')}"]
    if me:
        lines += [f"Institution: {me.get('institution')}", f"Topics: {', '.join(me.get('topics') or [])}"]
    if titles:
        lines += ["Own recent papers: " + " | ".join(titles)]
    return {"user": user, "user_text": "\n".join(lines)}


def plan(state: State) -> State:
    q = llm_queries(
        f"An academic wants introductions to researchers.\n\n{state['user_text']}\n\n"
        f"Write {QUERIES} keyword searches for OpenAlex works search (it matches titles and abstracts, so "
        f"use the vocabulary papers use, 3-6 words each, no boolean operators). Together they should cover "
        f"the user's own subfield, its adjacent methods, and the kind of work the person they want to reach "
        f"does. Also list any institutions they named wanting to reach.")
    return {"queries": q.queries[:QUERIES], "institutions": q.institutions}


def search(state: State) -> State:
    """Authors aggregated over the works each query returns. First or last authors of a hit count
    double: they are the people to be introduced to, middle authors on a 30-name paper are not."""
    score, name, hits = Counter(), {}, defaultdict(int)
    for q in state["queries"]:
        works = oa("/works", search=q, filter=f"publication_year:>{SINCE - 1},type:article", per_page=100,
                   select="id,cited_by_count,authorships")["results"]
        for w in works:
            for a in w.get("authorships") or []:
                aid = short((a.get("author") or {}).get("id"))
                if not aid:
                    continue
                score[aid] += ((2 if a.get("author_position") in ("first", "last") else 1)
                               * (1 + math.log1p(w.get("cited_by_count") or 0) / 5))
                hits[aid] += 1
                name[aid] = a["author"].get("display_name")
    me = state["user"].get("author_id")
    ids = [aid for aid, _ in score.most_common() if aid != me and hits[aid] >= 2][:COLLECT * 2]
    if len(ids) < COLLECT:
        ids = [aid for aid, _ in score.most_common() if aid != me][:COLLECT * 2]
    authors = []
    for i in range(0, len(ids), 50):
        authors += oa("/authors", filter="ids.openalex:" + "|".join(ids[i:i + 50]), per_page=50,
                      select=AUTHOR_FIELDS)["results"]
    # Active and established: a paper in the last two years and at least ten overall. This is also
    # what drops the people old lab pages still list.
    year = dt.date.today().year
    recent = lambda a: sum(c["works_count"] for c in a.get("counts_by_year") or [] if c["year"] >= year - 1)
    keep = [a for a in authors if recent(a) > 0 and (a.get("works_count") or 0) >= 10]
    keep.sort(key=lambda a: -score[short(a["id"])])
    return {"candidates": [{**a, "discovery_score": round(score[short(a["id"])], 2)} for a in keep[:COLLECT]]}


def shortlist(state: State) -> State:
    """Coarse cut on the author record alone (name, institution, OpenAlex topics) before the per-author
    works call, which is the expensive part of the OpenAlex budget: 80 candidates cost 80 requests,
    40 cost 40. The crawler on the desktop shares this budget, so every request here is one it loses."""
    text = lambda a: " ".join([a["display_name"], (a.get("last_known_institutions") or [{}])[0].get("display_name") or "",
                               ". ".join(t["display_name"] for t in (a.get("topics") or [])[:10])])
    vecs = embed(["\n".join(state["user_text"].splitlines()[1:])] + [text(a) for a in state["candidates"]])
    scored = sorted(zip((cosine(vecs[0], v) for v in vecs[1:]), state["candidates"]), key=lambda s: -s[0])
    return {"candidates": [a for _, a in scored[:TARGET * 2]]}


def build_profiles(state: State) -> State:
    """A `researchers`-shaped dict per author straight from OpenAlex, with the crawler's role guess rule."""
    year = dt.date.today().year

    def one(a: dict) -> dict:
        aid = short(a["id"])
        works = oa("/works", filter=f"author.id:{aid},publication_year:>{SINCE - 1}", sort="publication_date:desc",
                   per_page=25, select=WORK_FIELDS)["results"]
        mine = [next((x for x in w.get("authorships") or [] if short((x.get("author") or {}).get("id")) == aid), {})
                for w in works]
        multi = [(w, m) for w, m in zip(works, mine) if len(w.get("authorships") or []) > 1]
        pos = Counter(m.get("author_position") for _, m in multi)
        years = ([c["year"] for c in a.get("counts_by_year") or [] if c["works_count"]]
                 + [y for f in a.get("affiliations") or [] for y in f.get("years") or []])
        first_year = min(years) if years else None
        career = year - first_year if first_year else 0
        guess = None
        if multi and career >= 8 and pos["last"] / len(multi) >= 0.4:
            guess = "likely principal investigator"
        elif multi and career <= 6 and pos["first"] / len(multi) >= 0.4:
            guess = "likely student or postdoc"
        inst = (a.get("last_known_institutions") or [{}])[0]
        past = [Stint(institution=f["institution"]["display_name"], start_year=min(f["years"]),
                      end_year=max(f["years"])).model_dump()
                for f in a.get("affiliations") or []
                if f.get("years") and f["institution"].get("display_name") != inst.get("display_name")]
        topics = [t["display_name"] for t in (a.get("topics") or [])[:5]]
        titles = [w.get("display_name") for w in works[:5] if w.get("display_name")]
        text = " ".join([a["display_name"], inst.get("display_name") or "", ". ".join(topics), ". ".join(titles),
                         " ".join(abstract(w) for w in works[:3])])
        return {
            "name": a["display_name"], "orcid": short(a.get("orcid")), "openalex_id": aid,
            "institution": inst.get("display_name"), "institution_id": short(inst.get("id")),
            "department": None, "raw_affiliation": None, "role": None, "role_inferred": guess,
            "first_paper_year": first_year, "papers": a.get("works_count"),
            "papers_last_2y": sum(c["works_count"] for c in a.get("counts_by_year") or [] if c["year"] >= year - 1),
            "works_count": a.get("works_count"), "cited_by_count": a.get("cited_by_count"),
            "h_index": (a.get("summary_stats") or {}).get("h_index"),
            "i10_index": (a.get("summary_stats") or {}).get("i10_index"),
            "topics": topics,
            "venues": [v for v, _ in Counter(venue(w) for w in works if venue(w)).most_common(3)],
            "recent_papers": [Paper(title=w["display_name"], year=w.get("publication_year"), venue=venue(w),
                                    url=w.get("doi") or w["id"]).model_dump()
                              for w in works[:5] if w.get("display_name")],
            "past_institutions": past, "display_name_alternatives": a.get("display_name_alternatives") or [],
            "students": "unknown", "group_size": None, "openings": "unknown", "upcoming_talk": "none",
            "status": "unknown", "homepage": None, "source_urls": [f"https://openalex.org/{aid}"],
            "summary": f"{a['display_name']} ({inst.get('display_name') or 'unknown institution'}). "
                       f"Topics: {'; '.join(topics)}. Recent: {' | '.join(titles[:3])}",
            "discovery_score": a["discovery_score"], "_text": text,
        }

    results = RunnableLambda(one).batch(state["candidates"], config={"max_concurrency": 2}, return_exceptions=True)
    for r in results:
        if isinstance(r, Exception):
            print("profile failed:", r, file=sys.stderr)
    return {"profiles": [r for r in results if not isinstance(r, Exception)]}


def rank(state: State) -> State:
    # Drop the user's own name line: with TF-IDF a candidate who shares a surname outranks the field.
    texts = ["\n".join(state["user_text"].splitlines()[1:])] + [p["_text"] for p in state["profiles"]]
    vecs = embed(texts)
    wanted = [i.lower() for i in state.get("institutions") or []]
    scored = []
    for v, p in zip(vecs[1:], state["profiles"]):
        s = cosine(vecs[0], v)
        if any(i in (p.get("institution") or "").lower() for i in wanted):
            s *= 1.25           # the "reach" answer is a boost, never the seed of the search
        scored.append((s, p))
    scored.sort(key=lambda s: -s[0])
    return {"ranked": [{**p, "score": round(s, 4)} for s, p in scored[:TARGET]]}


def enrich(state: State) -> State:
    """The only web reading, and only for the finalists: what a homepage says that OpenAlex cannot."""
    def one(p: dict) -> dict:
        try:
            e = llm_enrich(
                f"Find the current homepage or lab page of {p['name']}, {p.get('institution') or ''} "
                f"(works on: {'; '.join(p['topics'][:3])}). Report their stated title, department, whether they "
                f"supervise students, how many people a lab page lists, any open-position note quoted verbatim, "
                f"any announced upcoming talk, and whether they are active, retired or deceased. Only what the "
                f"pages state.")
        except Exception as ex:
            print("enrich failed:", p["name"], ex, file=sys.stderr)
            return p
        upd = {k: v for k, v in e.model_dump().items() if v not in (None, [], "unknown", "none")}
        upd["source_urls"] = p["source_urls"] + e.source_urls
        return {**p, **upd}

    ranked = RunnableLambda(one).batch(state["ranked"], config={"max_concurrency": 4})
    return {"ranked": [p for p in ranked if p.get("status") not in ("retired", "deceased", "left_academia")]}


def write(state: State) -> State:
    rows = [{"user_id": state.get("user_id"), "rank": i + 1, "name": p["name"], "score": p["score"],
             "profile": {k: v for k, v in p.items() if k not in ("score", "source_urls", "_text")},
             "source_urls": p["source_urls"]}
            for i, p in enumerate(state["ranked"])]
    if not state.get("user_id"):
        json.dump(rows, open("ranked.json", "w"), indent=1)   # fake run: keep the profiles on disk
        return {}
    sb_replace("candidates", state["user_id"], rows)
    return {}


def build():
    g = StateGraph(State)
    steps = [("load_user", load_user), ("plan", plan), ("search", search), ("shortlist", shortlist),
             ("build_profiles", build_profiles), ("rank", rank), ("enrich", enrich), ("write", write)]
    for name, fn in steps:
        g.add_node(name, fn)
    g.add_edge(START, steps[0][0])
    for (a, _), (b, _) in zip(steps, steps[1:]):
        g.add_edge(a, b)
    g.add_edge(steps[-1][0], END)
    return g.compile()


if __name__ == "__main__":
    arg = sys.argv[1]
    start = {"user": json.load(open(arg))} if arg.endswith(".json") else {"user_id": arg}
    final = build().invoke(start)
    print("queries:", *final["queries"], sep="\n  ")
    for p in final["ranked"]:
        print(f"{p['score']:.3f}  {p['name']}  —  {p.get('institution') or '?'}  —  "
              f"{p.get('role') or p.get('role_inferred') or ''}")
    print(json.dumps({"candidates": len(final["candidates"]), "profiled": len(final["profiles"]),
                      "written": len(final["ranked"]), "spent_usd": round(spent, 3)}))
