"""Research pipeline: find researchers who fit a user, build `researchers`-shaped profiles for
them, rank, read the finalists' homepages, write the top N to Supabase `candidates`.

    cd pipeline && uv pip install -p .venv/bin/python -r requirements.txt
    OPENROUTER_API_KEY=... OPENALEX_API_KEYS=k1,k2 SUPABASE_URL=... SUPABASE_SERVICE_KEY=... .venv/bin/python graph.py <user_id>
    OPENROUTER_API_KEY=... .venv/bin/python graph.py fake.json      # a profile from a file, nothing written
    .venv/bin/python graph.py --events user.json                     # one JSON event per line, for the UI

The JSON file form is what frontend/app/api/research/route.js sends: {user_id, display_name, question,
candidate, work}. `candidate` is the profile /api/candidate built from the uploads (summary, field, topics,
works, institutions) and `question` is the one answer the figure asks for; with a user_id the run writes.

Input is the user's `profiles` row (display_name, onboarding {field, reach, goal}) plus their
`researchers` row and recent paper titles when they are in the atlas.

Discovery and profile building come from OpenAlex, the same source the `researchers` table was built
from: works search by the user's field, authors aggregated across the hits, author records for the
card. No LLM touches that part, so it costs nothing and never invents a person. The LLM (Claude through
OpenRouter) does two things: turns the user's text into search queries, and reads the FINALISTS' web
pages for what OpenAlex lacks (title, openings, talks, group size). A run stops spending at BUDGET_USD
(default 3); a run costs about $0.25 and about 50 OpenAlex requests. Ranking uses the matcher model
helperfci/researcher-matcher-bge-base-v5 over texts rendered by backend/embedding (render_query for the
user, render_stored for each candidate), the SAME renderers it was trained on. EMBED=tfidf swaps in a
word-overlap stand-in for offline runs.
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

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "backend"))
from embedding.stored_profiles import render_stored  # noqa: E402
from embedding.views import Institution, UserEmbedView, WorkRef, render_query  # noqa: E402
from langchain_openai import ChatOpenAI
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field

MODEL = "anthropic/claude-sonnet-5.5"
EMBED_MODEL = "helperfci/researcher-matcher-bge-base-v5"
# The matcher served on Modal (POST {"texts"} -> {"vectors"}, 768-d normalized); scales to zero when idle.
EMBED_URL = os.environ.get("EMBED_URL") or "https://jeremy-siu1234567890--hackai-embed-embedder-embed.us-east.modal.run"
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
               "primary_topic,primary_location")
AUTHOR_FIELDS = ("id,display_name,orcid,works_count,cited_by_count,summary_stats,last_known_institutions,"
                 "affiliations,topics,counts_by_year,display_name_alternatives")


# --- schemas -----------------------------------------------------------------------------------

class Queries(BaseModel):
    queries: list[str] = Field(description="Short keyword searches over paper titles and abstracts, each aimed at a different corner of the field")
    institutions: list[str] = Field([], description="Institutions the user named wanting to reach, if any")
    # The two UserEmbedView fields a form cannot fill; the matcher model was trained with them present.
    goal_type: str = Field("collaboration", description="'supervisor' (wants an advisor), 'collaboration' or 'job' (a postdoc or research position)")
    stage: str = Field("student", description="'student', 'early-career', 'mid-career', 'senior' or 'industry'")


class Paper(BaseModel):
    title: str
    year: int | None = None
    venue: str | None = None
    url: str | None = None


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
    # Dated fields for prospect.py's signals: a page's claim with its date, so the feed can say WHEN. Each
    # stays None unless the page states it; prospect.py never invents a date.
    opening_date: str | None = Field(None, description="ISO date on the open-position note, if the page gives one")
    talk_date: str | None = Field(None, description="ISO date of the announced talk, if given")
    talk_venue: str | None = Field(None, description="Venue or event name of the announced talk")
    talk_city: str | None = Field(None, description="City of the announced talk, if given")
    grant: str | None = Field(None, description="A new grant or award named in the last 12 months, quoted, with its date in the text")
    grant_date: str | None = Field(None, description="ISO date of that grant or award, if given")
    sabbatical: str | None = Field(None, description="Quoted note that they are on leave or visiting elsewhere, with dates")
    sabbatical_until: str | None = Field(None, description="ISO date the leave ends, if given")
    location: str | None = Field(None, description="City the page places them in")
    source_urls: list[str] = []


class State(TypedDict, total=False):
    user_id: str
    user: dict
    user_text: str
    me: dict
    titles: list[str]
    goal_type: str
    stage: str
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


# Without a key OpenAlex shares a budget of about 100 requests a day across the whole IP, and free keys
# "used by one client" share ONE daily budget too. OPENALEX_API_KEYS is a comma list; a 429 with a long
# retry-after means the key is spent for the day, so move to the next one (same contract as connect.py);
# a short one is a burst, so wait it out. The key goes in a HEADER, never the query string.
_oa = httpx.Client(base_url=OA, timeout=60,
                   params={"mailto": os.environ["OPENALEX_MAILTO"]} if os.environ.get("OPENALEX_MAILTO") else None)
_keys = [k for k in os.environ.get("OPENALEX_API_KEYS", os.environ.get("OPENALEX_API_KEY", "")).split(",") if k]


def oa(path: str, **params) -> dict:
    for attempt in range(6):
        headers = {"Authorization": f"Bearer {_keys[0]}"} if _keys else {}
        r = _oa.get(path, params={k.replace("_", "-"): v for k, v in params.items()}, headers=headers)
        if r.status_code != 429:
            r.raise_for_status()
            return r.json()
        wait = float(r.headers.get("retry-after") or 2)
        if wait > 120:
            if len(_keys) > 1:
                print(f"openalex key spent for the day; {len(_keys) - 1} left", file=sys.stderr)
                _keys.pop(0)
                continue
            break               # the last key is spent for hours: fail now, not after six sleeps
        time.sleep(min(wait, 1.5 * 2 ** attempt))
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


_model = None


def embed(texts: list[str]) -> list[dict]:
    """Vectors as {key: weight} so cosine() serves both backends. By default the deployed matcher at
    EMBED_URL (backend/embedding/embed_service.py, same weights as researchers.embedding); EMBED=local
    loads the model here instead (first call about 50 s); EMBED=tfidf for offline or tests."""
    global _model
    mode = os.environ.get("EMBED", "url")
    if mode not in ("local", "tfidf"):
        vecs = httpx.post(EMBED_URL, json={"texts": texts}, timeout=300).raise_for_status().json()["vectors"]
        return [dict(enumerate(v)) for v in vecs]
    if mode == "local":
        if _model is None:
            from sentence_transformers import SentenceTransformer
            _model = SentenceTransformer(EMBED_MODEL)
        return [dict(enumerate(v.tolist())) for v in _model.encode(texts, normalize_embeddings=True)]
    toks = [re.findall(r"[a-z][a-z0-9-]{2,}", t.lower()) for t in texts]
    df = Counter(w for t in toks for w in set(t))
    n = len(texts)
    return [{w: c / len(t) * (math.log((1 + n) / (1 + df[w])) + 1) for w, c in Counter(t).items()}
            for t in toks]


def cosine(a: dict, b: dict) -> float:
    dot = sum(v * b.get(k, 0.0) for k, v in a.items())
    na, nb = math.sqrt(sum(v * v for v in a.values())), math.sqrt(sum(v * v for v in b.values()))
    return dot / (na * nb) if na and nb else 0.0


def emit(**event) -> None:
    """One UI event (printed as a JSON line by --events). A no-op when nobody is streaming."""
    try:
        get_stream_writer()(event)
    except Exception:
        pass


STAGES = {"undergraduate": "student", "master": "student", "phd": "student", "postdoc": "early-career",
          "assistant": "early-career", "scientist": "early-career", "associate": "mid-career",
          "professor": "senior", "industry": "industry", "independent": "industry"}


# --- OpenAlex helpers --------------------------------------------------------------------------

def short(x):
    return x.rsplit("/", 1)[-1] if x else None


def venue(w):
    return ((w.get("primary_location") or {}).get("source") or {}).get("display_name")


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
    cand = user.get("candidate") or {}          # the profile built from the uploads, when the UI sends it
    if cand:
        me = {"institution": (cand.get("institutions") or {}).get("current") or (user.get("work") or {}).get("institution"),
              "topics": cand.get("topics") or []}
        titles = [w["title"] for w in cand.get("works") or [] if w.get("title")]
        if aid := cand.get("author_id"):
            user = {**user, "author_id": aid}
    elif aid := user.get("author_id"):
        me = (sb_get("researchers", author_id=aid) or [{}])[0]
        titles = [p["title"] for p in sb_get("papers", author_ids=f"cs.{{{aid}}}", select="title,year",
                                             order="year.desc", limit="10") if p.get("title")]
    ob = dict(user.get("onboarding") or {})
    if user.get("question"):
        ob["goal"] = user["question"]           # the one question replaces the three-answer script
    field = ob.get("field") or " ".join(x for x in (cand.get("summary"), cand.get("field"), cand.get("subfield")) if x)
    lines = [f"Name: {user['display_name']}",
             f"Research: {field}",
             f"Wants an introduction to: {ob.get('reach', '')}",
             f"Goal: {ob.get('goal', '')}"]
    if me:
        lines += [f"Institution: {me.get('institution')}", f"Topics: {', '.join(me.get('topics') or [])}"]
    if titles:
        lines += ["Own recent papers: " + " | ".join(titles[:10])]
    career = ((user.get("work") or {}).get("career_stage") or "").lower()
    stage = next((v for k, v in STAGES.items() if k in career), None)
    emit(type="user", text="\n".join(lines[1:]), stage=stage)
    return {"user": {**user, "onboarding": ob}, "user_text": "\n".join(lines), "me": me, "titles": titles,
            **({"stage": stage} if stage else {})}


def user_query_text(state: State) -> str:
    """The user rendered the way the matcher model saw users in training (backend/embedding/views.py)."""
    ob = state["user"].get("onboarding") or {}
    goal = " ".join(x for x in (ob.get("goal"), ob.get("reach")) if x)[:300] or (ob.get("field") or "")[:300]
    me = state.get("me") or {}
    return render_query(UserEmbedView(
        goal_type=state.get("goal_type") or "collaboration", goal_text=goal, stage=state.get("stage") or "student",
        has_papers=bool(state.get("titles")), topics=user_topics(state),
        work=[WorkRef(title=t[:200]) for t in (state.get("titles") or [])[:3]],
        institution=Institution(name=me["institution"]) if me.get("institution") else None))


def user_topics(state: State) -> list[str]:
    """Up to five topics: the profile's (OpenAlex / CV) first, then the interests the user typed at /welcome."""
    out = [t for t in ((state.get("me") or {}).get("topics") or []) if t][:5]
    u = state["user"]
    typed = (u.get("work") or {}).get("interests") or u.get("interests") or ""
    for t in re.split(r"[,;\n]", typed):
        if t.strip() and len(out) < 5 and t.strip() not in out:
            out.append(t.strip()[:60])
    return out


def plan(state: State) -> State:
    q = llm_queries(
        f"An academic wants introductions to researchers.\n\n{state['user_text']}\n\n"
        f"Write {QUERIES} keyword searches for OpenAlex works search (it matches titles and abstracts, so "
        f"use the vocabulary papers use, 3-6 words each, no boolean operators). Together they should cover "
        f"the user's own subfield, its adjacent methods, and the kind of work the person they want to reach "
        f"does. Also list any institutions they named wanting to reach, and classify their goal type and career stage.")
    stage = state.get("stage") or q.stage      # the form's career stage beats the model's guess
    goal_type = explicit_goal(state["user"]) or (q.goal_type if q.goal_type in GOALS else "collaboration")
    emit(type="queries", queries=q.queries[:QUERIES], institutions=q.institutions, goal_type=goal_type, stage=stage)
    return {"queries": q.queries[:QUERIES], "institutions": q.institutions, "goal_type": goal_type, "stage": stage}


GOALS = ("collaboration", "supervisor", "job")   # the matcher model was trained on exactly these three


def explicit_goal(user: dict) -> str | None:
    """The goal the user picked in the UI: onboarding.goal_type (the frontend writes it there, or sends it in
    the /api/research JSON's onboarding). It beats the model's classification of free text. NOT the top-level
    profiles.goal_type: store_goal() writes the classification there, so reading it back would freeze it."""
    g = (user.get("onboarding") or {}).get("goal_type")
    return g if g in GOALS else None


def search(state: State) -> State:
    """Authors aggregated over the works each query returns. First or last authors of a hit count
    double: they are the people to be introduced to, middle authors on a 30-name paper are not."""
    score, name, hits = Counter(), {}, defaultdict(int)
    for q in state["queries"]:
        works = oa("/works", search=q, filter=f"publication_year:>{SINCE - 1},type:article", per_page=100,
                   select="id,cited_by_count,authorships")["results"]
        before = len(score)
        for w in works:
            for a in w.get("authorships") or []:
                aid = short((a.get("author") or {}).get("id"))
                if not aid:
                    continue
                score[aid] += ((2 if a.get("author_position") in ("first", "last") else 1)
                               * (1 + math.log1p(w.get("cited_by_count") or 0) / 5))
                hits[aid] += 1
                name[aid] = a["author"].get("display_name")
        emit(type="tool", name="openalex.works.search", input=q, works=len(works), new_authors=len(score) - before)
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
    # Only people NOT already in `researchers`: those are ranked from the map's own vectors by /matches,
    # so finding them again here would list them twice and spend the web budget on someone known.
    known = in_researchers([short(a["id"]) for a in keep])
    keep = [a for a in keep if short(a["id"]) not in known]
    keep.sort(key=lambda a: -score[short(a["id"])])
    keep = keep[:COLLECT]
    emit(type="tool", name="openalex.authors", input=f"{len(ids)} ids", active=len(keep), dropped=len(authors) - len(keep),
         already_known=len(known))
    emit(type="candidates", people=[{"name": a["display_name"], "openalex_id": short(a["id"]),
                                     "institution": (a.get("last_known_institutions") or [{}])[0].get("display_name"),
                                     "works": a.get("works_count"), "topics": [t["display_name"] for t in (a.get("topics") or [])[:3]]}
                                    for a in keep])
    return {"candidates": [{**a, "discovery_score": round(score[short(a["id"])], 2)} for a in keep]}


def in_researchers(ids: list[str]) -> set[str]:
    """The ids that already have a `researchers` row. A run without Supabase (a fake profile from a
    file) checks nothing."""
    if not os.environ.get("SUPABASE_URL"):
        return set()
    out = set()
    for i in range(0, len(ids), 100):
        out |= {r["author_id"] for r in sb_get("researchers", select="author_id",
                                                 author_id=f"in.({','.join(ids[i:i + 100])})")}
    return out


def shortlist(state: State) -> State:
    """Coarse cut on the author record alone (name, institution, OpenAlex topics) before the per-author
    works call, which is the expensive part of the OpenAlex budget: 80 candidates cost 80 requests,
    40 cost 40. The crawler on the desktop shares this budget, so every request here is one it loses."""
    text = lambda a: render_stored({"institution": (a.get("last_known_institutions") or [{}])[0].get("display_name"),
                                    "topics": [t["display_name"] for t in (a.get("topics") or [])[:6]],
                                    "works_count": a.get("works_count"), "cited_by_count": a.get("cited_by_count"),
                                    "h_index": (a.get("summary_stats") or {}).get("h_index")})
    emit(type="embed", stage="shortlist", model=EMBED_MODEL, texts=len(state["candidates"]) + 1)
    vecs = embed([user_query_text(state)] + [text(a) for a in state["candidates"]])
    scored = sorted(zip((cosine(vecs[0], v) for v in vecs[1:]), state["candidates"]), key=lambda s: -s[0])
    kept = [a for _, a in scored[:TARGET * 2]]
    emit(type="shortlist", kept=[short(a["id"]) for a in kept])
    return {"candidates": kept}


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
        # `name` rather than `institution` so render_stored's _txt() picks the label up.
        past = [{"name": f["institution"]["display_name"], "start_year": min(f["years"]), "end_year": max(f["years"])}
                for f in a.get("affiliations") or []
                if f.get("years") and f["institution"].get("display_name") != inst.get("display_name")]
        topics = [t["display_name"] for t in (a.get("topics") or [])[:5]]
        titles = [w.get("display_name") for w in works[:5] if w.get("display_name")]
        prof = {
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
            "discovery_score": a["discovery_score"],
        }
        emit(type="tool", name="openalex.works.author", input=a["display_name"], papers=len(works), role=guess)
        return {**prof, "_text": render_stored(prof)}

    results = RunnableLambda(one).batch(state["candidates"], config={"max_concurrency": 2}, return_exceptions=True)
    for r in results:
        if isinstance(r, Exception):
            print("profile failed:", r, file=sys.stderr)
    return {"profiles": [r for r in results if not isinstance(r, Exception)]}


def rank(state: State) -> State:
    emit(type="embed", stage="rank", model=EMBED_MODEL, texts=len(state["profiles"]) + 1)
    vecs = embed([user_query_text(state)] + [p["_text"] for p in state["profiles"]])
    wanted = [i.lower() for i in state.get("institutions") or []]
    scored = []
    for v, p in zip(vecs[1:], state["profiles"]):
        raw = cosine(vecs[0], v)
        s = raw * 1.25 if any(i in (p.get("institution") or "").lower() for i in wanted) else raw
        # the "reach" answer is a boost, never the seed of the search. `similarity` keeps the raw cosine:
        # /matches re-scores against the map, and only raw scores are comparable across the two.
        scored.append((s, {**p, "similarity": round(raw, 4)}))
    scored.sort(key=lambda s: -s[0])
    ranked = [{**p, "score": round(s, 4)} for s, p in scored[:TARGET]]
    emit(type="ranked", people=[{"name": p["name"], "openalex_id": p["openalex_id"], "institution": p.get("institution"),
                                 "score": p["score"], "role": p.get("role_inferred"), "topics": p["topics"][:3]} for p in ranked])
    return {"ranked": ranked}


def enrich(state: State) -> State:
    """The only web reading, and only for the finalists: what a homepage says that OpenAlex cannot."""
    def one(p: dict) -> dict:
        try:
            e = llm_enrich(
                f"Find the current homepage or lab page of {p['name']}, {p.get('institution') or ''} "
                f"(works on: {'; '.join(p['topics'][:3])}). Report their stated title, department, whether they "
                f"supervise students, how many people a lab page lists, any open-position note quoted verbatim with "
                f"its date, any announced upcoming talk with its date, venue and city, any grant or award named in "
                f"the last year with its date, any leave or sabbatical note with dates, the city they are in, and "
                f"whether they are active, retired or deceased. Only what the pages state; no date unless written.")
        except Exception as ex:
            print("enrich failed:", p["name"], ex, file=sys.stderr)
            return p
        upd = {k: v for k, v in e.model_dump().items() if v not in (None, [], "unknown", "none")}
        upd["source_urls"] = p["source_urls"] + e.source_urls
        emit(type="enriched", openalex_id=p["openalex_id"], name=p["name"], role=upd.get("role"), openings=upd.get("openings"),
             upcoming_talk=upd.get("upcoming_talk"), talk_date=upd.get("talk_date"), status=upd.get("status"), homepage=upd.get("homepage"))
        return {**p, **upd}

    ranked = RunnableLambda(one).batch(state["ranked"], config={"max_concurrency": 4})
    return {"ranked": [p for p in ranked if p.get("status") not in ("retired", "deceased", "left_academia")]}


def store_goal(user_id: str, goal_type: str, stage: str) -> None:
    """The verdict on /prospects weighs signals by goal; plan() classified it, so keep it (prospect.py and the page read it)."""
    _sb().patch("/profiles", params={"user_id": f"eq.{user_id}"}, headers={"Prefer": "return=minimal"},
                json={"goal_type": goal_type, "stage": stage}).raise_for_status()


def write(state: State) -> State:
    rows = [{"user_id": state.get("user_id"), "rank": i + 1, "name": p["name"], "score": p["score"],
             "profile": {k: v for k, v in p.items() if k not in ("score", "source_urls", "_text")},
             "source_urls": p["source_urls"]}
            for i, p in enumerate(state["ranked"])]
    if not state.get("user_id"):
        json.dump(rows, open("ranked.json", "w"), indent=1)   # fake run: keep the profiles on disk
    else:
        sb_replace("candidates", state["user_id"], rows)
        store_goal(state["user_id"], state.get("goal_type") or "collaboration", state.get("stage") or "student")
    emit(type="done", written=len(rows), spent_usd=round(spent, 3))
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
    events = "--events" in sys.argv
    arg = [a for a in sys.argv[1:] if a != "--events"][0]
    start = {"user_id": arg}
    if arg.endswith(".json"):
        user = json.load(open(arg))
        start = {"user": user, **({"user_id": user["user_id"]} if user.get("user_id") else {})}
    if events:
        # One JSON object per line: node boundaries from LangGraph, finer steps from emit(). The Node route
        # forwards each line to the page as a server-sent event.
        for mode, chunk in build().stream(start, stream_mode=["updates", "custom"]):
            if mode == "updates":
                for node in chunk:
                    print(json.dumps({"type": "node", "name": node}), flush=True)
            else:
                print(json.dumps(chunk, default=str), flush=True)
        sys.exit(0)
    final = build().invoke(start)
    print("queries:", *final["queries"], sep="\n  ")
    for p in final["ranked"]:
        print(f"{p['score']:.3f}  {p['name']}  —  {p.get('institution') or '?'}  —  "
              f"{p.get('role') or p.get('role_inferred') or ''}")
    print(json.dumps({"candidates": len(final["candidates"]), "profiled": len(final["profiles"]),
                      "written": len(final["ranked"]), "spent_usd": round(spent, 3)}))
