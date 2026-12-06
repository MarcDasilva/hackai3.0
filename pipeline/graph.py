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
import contextvars
import datetime as dt
import itertools
import json
import math
import os
import re
import socket
import subprocess
import sys
import threading
import time
from collections import Counter, defaultdict
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from html.parser import HTMLParser
from typing import TypedDict

# --- first light -------------------------------------------------------------------------------
# With --events, the ten agents are announced HERE, before the heavy imports below (about 5 s) and the
# plan step (longer): the page's panels and the desktop grid's consoles come up as the run starts rather
# than all at once when the briefs land, which looked staged. The grid connection opened here is reused
# by __main__; plan() re-sends `agents` with the real briefs (desk_grid.py re-briefs, never reopens).
AGENT_COUNT = 10
_GRID = None          # subprocess.Popen (ssh -W) or socket, or None
_GRID_SEND = None     # callable(bytes)


def _grid_connect():
    """DESK_GRID=host:port mirrors events to the desktop's grid of consoles (desk_grid.py); ssh://host:port
    rides SSH so the desktop's firewall never opens the port. A dead grid must not stop the run."""
    global _GRID, _GRID_SEND
    target = os.environ.get("DESK_GRID", "")
    try:
        if target.startswith("ssh://"):
            host, port = target[6:].rsplit(":", 1)
            proc = subprocess.Popen(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "-W", f"127.0.0.1:{port}", host],
                                    stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            _GRID, _GRID_SEND = proc, (lambda b: (proc.stdin.write(b), proc.stdin.flush()))
        elif target:
            host, port = target.rsplit(":", 1)
            sock = socket.create_connection((host, int(port)), timeout=3)
            _GRID, _GRID_SEND = sock, sock.sendall
    except OSError as ex:
        print("desk grid unreachable:", ex, file=sys.stderr)
        _GRID = _GRID_SEND = None


def _out(obj) -> None:
    """One event line to stdout (the Node route) and, when connected, the desktop grid."""
    line = json.dumps(obj, default=str)
    print(line, flush=True)
    if _GRID_SEND is not None:
        try:
            _GRID_SEND((line + "\n").encode())
        except (OSError, ValueError):
            pass


if __name__ == "__main__" and "--events" in sys.argv:
    _grid_connect()
    _out({"type": "agents", "agents": [{"agent": i, "label": f"Agent {i + 1} · warming up", "query": ""} for i in range(AGENT_COUNT)]})
    for _i in range(AGENT_COUNT):
        _out({"type": "tool", "agent": _i, "name": "boot", "input": "loading the models", "ms": 0})

import httpx
from langchain_core.runnables import RunnableLambda

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "backend"))
from embedding import remote as remote_embed  # noqa: E402
from embedding.match_user import merge_topics  # noqa: E402
from embedding.stored_profiles import render_stored  # noqa: E402
from embedding.views import Institution, UserEmbedView, WorkRef, render_query  # noqa: E402
from langchain_openai import ChatOpenAI
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field

MODEL = "anthropic/claude-sonnet-5.5"
# LLM=local (default) runs every model call on Marc's desktop through LM Studio's OpenAI-compatible server,
# the same qwen 4B the crawler's laptop_agents.py uses; web pages are fetched by this process and handed to
# it as text. LLM=openrouter restores Sonnet plus OpenRouter's Exa plugin. The desktop's address changes
# when it rejoins the Wi-Fi: see LMSTUDIO_URL.
LLM = os.environ.get("LLM", "local")
# The MAIN agent (the plan and the final consolidation) runs on Sonnet when an OpenRouter key is present:
# twenty-odd calls a run, and the words the user reads. The ten children stay on the local 4B.
MAIN = "openrouter" if os.environ.get("OPENROUTER_API_KEY") and os.environ.get("MAIN_LLM", "openrouter") == "openrouter" else "local"
LOCAL_URL = os.environ.get("LMSTUDIO_URL", "http://192.168.150.183:41234/v1")
LOCAL_MODEL = os.environ.get("LMSTUDIO_MODEL", "qwen/qwen3.5-4b")
UA = {"User-Agent": "Mozilla/5.0 (Macintosh) prospect-research/1.0"}
EMBED_MODEL = "helperfci/researcher-matcher-bge-base-v5"
# The same model on Modal (backend/embedding/embed_service.py), called with the Modal SDK through
# embedding/remote.py: needs a Modal login in the deploying workspace (`cd backend && uv run modal token new`).
# EMBED_URL, if set, points at a self-hosted server instead (embed_server.py, POST {"texts"} -> {"vectors"}).
# EMBED=local loads the model in this process.
EMBED_URL = os.environ.get("EMBED_URL") or None
TARGET = int(os.environ.get("CANDIDATES", "30"))   # Marc: thirty finalists, not twenty
# Over-collect so the rank does real work; OpenAlex candidates are free, so collect generously.
COLLECT = TARGET * 4
# Ten researcher agents, one query each: the UI shows them as five figures either side of the user's.
QUERIES = AGENT_COUNT
PER_AGENT = 8             # authors each agent looks up and judges; it sends at most HANDFUL of them
HANDFUL = 6
# An agent ALWAYS sends its best few, fit or not: a 10:43 pm run judged 160 authors against FIT_MIN and sent
# 4 in total, so the main agent ranked 4. The floor is for the page's yes/no; the ranking decides the top 30.
FLOOR_SEND = 4
# Fit is judged by the matcher model's cosine, not by the 4B: eighty 4B judgments queue on one GPU for
# ninety seconds, the embedding scores a hundred texts in under a second. Real fits score ~0.45, noise ~0.2.
FIT_MIN = float(os.environ.get("FIT_MIN", "0.45"))   # live: real fits 0.5-0.83, fracture-mechanics noise 0.39-0.41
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

class Query(BaseModel):
    label: str = Field(description="Two or three words naming this agent's corner of the field, e.g. 'Implant electrodes'")
    query: str = Field(description="Short keyword search over paper titles and abstracts, 3-6 words, no boolean operators")


class Queries(BaseModel):
    queries: list[Query] = Field(description="One per agent, each aimed at a different corner of the field")
    institutions: list[str] = Field([], description="Institutions the user named wanting to reach, if any")
    # The two UserEmbedView fields a form cannot fill; the matcher model was trained with them present.
    goal_type: str = Field("collaboration", description="'supervisor' (wants an advisor), 'collaboration' or 'job' (a postdoc or research position)")
    stage: str = Field("student", description="'student', 'early-career', 'mid-career', 'senior' or 'industry'")


class Judgment(BaseModel):
    fit: bool = Field(description="True if this researcher is someone the user would plausibly want an introduction to")
    why: str = Field(description="One line, under twenty words, on why they fit or do not")


class Pitch(BaseModel):
    openalex_id: str
    who: str = Field(description="One line: who they are and what they work on")
    why: str = Field(description="One or two lines: why they fit this user's goal, drawing on the finder's reason and the profile")
    way_in: str = Field(description="One line: the warmest route to an introduction (shared venue, topic, opening, talk, a mutual)")


class Pitches(BaseModel):
    items: list[Pitch]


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
    queries: list[dict]        # [{label, query}], one per agent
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


def _call(messages, schema, web: bool = False, main: bool = False):
    """Every model call goes through here so the budget is checked BEFORE and charged AFTER.
    `main` marks the consolidator's calls, which may run on Sonnet while the children stay local."""
    global spent
    if (MAIN if main else LLM) == "local":
        return _call_local(messages, schema)
    if spent >= BUDGET_USD:
        raise BudgetExceeded(f"${spent:.2f} spent, budget ${BUDGET_USD:.2f}")
    out = _llm(web).with_structured_output(schema, method="json_schema", include_raw=True).invoke(messages)
    with _spent_lock:
        spent += out["raw"].response_metadata.get("token_usage", {}).get("cost") or 0.0
    return out["parsed"]


def _call_local(messages, schema):
    """LM Studio with a JSON schema. With response_format this model writes its JSON into
    reasoning_content and leaves content EMPTY (see laptop_agents.py), so read either; one retry."""
    if isinstance(messages, str):
        messages = [("human", messages)]
    body = {"model": LOCAL_MODEL, "temperature": 0.2, "max_tokens": 2500,
            "response_format": {"type": "json_schema", "json_schema": {"name": schema.__name__, "schema": schema.model_json_schema()}},
            "messages": [{"role": "user" if r in ("human", "user") else r, "content": c} for r, c in messages]}
    last = None
    for _ in range(2):
        r = httpx.post(LOCAL_URL + "/chat/completions", json=body, timeout=300)
        r.raise_for_status()
        m = r.json()["choices"][0]["message"]
        text = (m.get("content") or m.get("reasoning_content") or "").strip()
        text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
        try:
            return schema.model_validate_json(text)
        except Exception as e:   # malformed JSON from a small model: ask once more
            last = e
    raise last


def llm_queries(prompt: str) -> Queries:
    return _call(prompt, Queries, main=True)


def llm_judge(prompt: str) -> Judgment:
    return _call(prompt, Judgment)


def llm_refine(prompt: str) -> Query:
    return _call(prompt, Query)


def llm_pitch(prompt: str) -> Pitches:
    return _call(prompt, Pitches, main=True)


def web_search(q: str, n: int = 3) -> list[str]:
    """Top result URLs from DuckDuckGo's HTML endpoint: no key, no budget. ponytail: a regex over the
    results page; switch to a search API if DuckDuckGo starts blocking the Mac's address."""
    try:
        html = httpx.get("https://html.duckduckgo.com/html/", params={"q": q}, headers=UA, timeout=15, follow_redirects=True).text
    except Exception:
        return []
    out = []
    for href in re.findall(r'<a[^>]+class="result__a"[^>]+href="([^"]+)"', html):
        url = httpx.URL("https:" + href if href.startswith("//") else href)
        url = url.params.get("uddg") or str(url)
        if url and url not in out and not re.search(r"openalex\.org|scholar\.google|semanticscholar|researchgate\.net", url):
            out.append(url)
        if len(out) >= n:
            break
    return out


class _Text(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "nav", "footer"}

    def __init__(self):
        super().__init__()
        self.parts, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1

    def handle_data(self, data):
        if not self.skip and data.strip():
            self.parts.append(data.strip())


def read_page(url: str, limit: int = 4000) -> str:
    """The visible text of one page, capped so two pages fit the 4B model's window."""
    r = httpx.get(url, headers=UA, timeout=6, follow_redirects=True)
    if "html" not in r.headers.get("content-type", ""):
        return ""
    t = _Text()
    t.feed(r.text[:400_000])
    return re.sub(r"\s+", " ", " ".join(t.parts))[:limit]


def fetch_pages(person: dict, n: int = 2) -> list[str]:
    """Search and fetch a person's pages: the network half of a read, done AHEAD of the model so the
    4B's queue never waits on a slow site. Each page is a '[url]\\ntext' block."""
    pages = []
    for url in web_search(f"{person['name']} {person.get('institution') or ''}".strip(), n=n):
        t0 = time.monotonic()
        try:
            text = read_page(url)
        except Exception:
            continue
        emit(type="tool", agent=person.get("_agent"), name="web.read", input=url, chars=len(text), ms=int((time.monotonic() - t0) * 1000))
        if text:
            pages.append(f"[{url}]\n{text}")
    return pages


def llm_enrich(prompt: str, person: dict | None = None, pages: list[str] | None = None, remote: bool = False) -> Enrichment:
    """The pages (prefetched, or fetched here) go to a model as text: the desktop 4B, or Sonnet when
    `remote` (the main agent lending a hand so the reads never queue). LLM=openrouter without pages
    uses the Exa plugin server-side."""
    if LLM != "local" and not remote:
        return _call(prompt, Enrichment, web=True)
    if pages is None:
        pages = fetch_pages(person) if person else []
    pages_text = "\n\n".join(pages) or "No page could be read."
    out = _call([("system", "You extract facts about ONE researcher from web page text. Fill the JSON from the pages only. "
                            "role = their job title exactly as the page states it (for example 'Associate Professor of Otolaryngology'); "
                            "department = department or lab name; homepage = the URL of the page that is theirs; students = 'yes' if "
                            "the pages mention students, a lab or trainees they supervise, else 'unknown'; openings = the quoted "
                            "open-position text or 'unknown'; status = 'active' when they hold a research post. Lowercase the "
                            "yes/no/unknown words. Leave anything not stated at its default."),
                 ("human", f"{prompt}\n\nPAGES:\n{pages_text}")], Enrichment, main=remote)
    out.students = out.students.lower() if out.students else "unknown"
    out.status = out.status.lower() if out.status else "unknown"
    out.source_urls = [u for u in (out.source_urls or []) if u.startswith("http")] or [p.split("]")[0][1:] for p in pages]
    return out


# Without a key OpenAlex shares a budget of about 100 requests a day across the whole IP, and free keys
# "used by one client" share ONE daily budget too. OPENALEX_API_KEYS is a comma list; a 429 with a long
# retry-after means the key is spent for the day, so move to the next one (same contract as connect.py);
# a short one is a burst, so wait it out. The key goes in a HEADER, never the query string.
_oa = httpx.Client(base_url=OA, timeout=60,
                   params={"mailto": os.environ["OPENALEX_MAILTO"]} if os.environ.get("OPENALEX_MAILTO") else None)
_keys = [k for k in os.environ.get("OPENALEX_API_KEYS", os.environ.get("OPENALEX_API_KEY", "")).split(",") if k]


def timed(fn, *a, **kw):
    """(result, milliseconds) — the trace shows how long each tool call took, as the reference UI does."""
    t = time.monotonic()
    return fn(*a, **kw), int((time.monotonic() - t) * 1000)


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


# --- Semantic Scholar: the fallback source when OpenAlex's pooled free budget is spent ---------------
# SOURCE=openalex|s2 forces one; the default probes OpenAlex once per run and switches on a budget 429.
# S2 unauthenticated is a shared pool at roughly one request a second, so calls go through one limiter.
S2 = "https://api.semanticscholar.org/graph/v1"
_source = os.environ.get("SOURCE", "auto")
_s2_lock = threading.Lock()
_s2_next = 0.0


def s2(path: str, method: str = "GET", json_body=None, **params) -> dict:
    global _s2_next
    for attempt in range(6):
        with _s2_lock:
            wait = _s2_next - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            _s2_next = time.monotonic() + 1.1
        r = httpx.request(method, S2 + path, params=params or None, json=json_body, timeout=60,
                          headers={"x-api-key": os.environ["S2_API_KEY"]} if os.environ.get("S2_API_KEY") else None)
        if r.status_code != 429:
            r.raise_for_status()
            return r.json()
        time.sleep(2 + 2 * attempt)
    r.raise_for_status()


def pick_source() -> str:
    """One cheap OpenAlex request decides the run's source: a 429 whose retry-after is longer than a
    burst means the day's budget is gone, and every agent would fail the same way."""
    global _source
    if _source in ("openalex", "s2"):
        return _source
    try:
        r = _oa.get("/works", params={"per-page": 1}, headers={"Authorization": f"Bearer {_keys[0]}"} if _keys else {})
        # The atlas (Supabase: 345k papers, 2,666 profiled researchers, a full-text index on titles) is the
        # fallback: instant and unmetered. Semantic Scholar's unauthenticated pool throttled every call.
        _source = "atlas" if r.status_code == 429 and float(r.headers.get("retry-after") or 0) > 120 else "openalex"
    except httpx.HTTPError:
        _source = "atlas"
    return _source


ATLAS_FIELDS = ("author_id,name,institution,topics,venues,works_count,papers,cited_by_count,h_index,i10_index,counts_by_year,"
                "affiliations,recent_papers,role,role_inferred,orcid,department")


def atlas_author(r: dict) -> dict:
    """A `researchers` row in the shape the OpenAlex code expects downstream, papers included (the card's
    recent five), so no further lookup is needed. Links go to the atlas's own profile page."""
    return {
        "id": f"https://openalex.org/{r['author_id']}", "display_name": r.get("name"), "orcid": r.get("orcid"),
        "works_count": r.get("works_count") or r.get("papers"), "cited_by_count": r.get("cited_by_count"),
        "summary_stats": {"h_index": r.get("h_index"), "i10_index": r.get("i10_index")},
        "last_known_institutions": [{"id": None, "display_name": r.get("institution")}] if r.get("institution") else [],
        "affiliations": r.get("affiliations") or [], "display_name_alternatives": [],
        "topics": [{"display_name": t} for t in (r.get("topics") or [])[:5]],
        "counts_by_year": r.get("counts_by_year") or [],
        "papers": [{"id": f"https://openalex.org/{w.get('paper_id')}", "display_name": w.get("title"), "publication_year": w.get("year"), "doi": None,
                    "cited_by_count": None, "primary_location": {"source": {"display_name": w.get("venue")}}, "authorships": []}
                   for w in (r.get("recent_papers") or []) if isinstance(w, dict)],
        "role_hint": r.get("role") or r.get("role_inferred"), "department_hint": r.get("department"),
        "profile_url": f"/r/{r['author_id']}",
    }


def s2_author(a: dict) -> dict:
    """A Semantic Scholar author record in the shape the OpenAlex code expects downstream. Topics are the
    S2 field categories of their papers (coarse); the papers themselves come along, so no per-author
    works call is needed later. Years stand in for counts_by_year."""
    papers = sorted((p for p in a.get("papers") or [] if p.get("year")), key=lambda p: -p["year"])
    cats = Counter(c["category"] for p in papers[:40] for c in (p.get("s2FieldsOfStudy") or []))
    years = Counter(p["year"] for p in papers)
    inst = (a.get("affiliations") or [None])[0]
    return {
        "id": f"https://www.semanticscholar.org/author/{a['authorId']}", "display_name": a.get("name"),
        "orcid": (a.get("externalIds") or {}).get("ORCID"), "works_count": a.get("paperCount"), "cited_by_count": a.get("citationCount"),
        "summary_stats": {"h_index": a.get("hIndex")},
        "last_known_institutions": [{"id": None, "display_name": inst}] if inst else [],
        "affiliations": [], "display_name_alternatives": [],
        "topics": [{"display_name": c} for c, _ in cats.most_common(5)],
        "counts_by_year": [{"year": y, "works_count": n} for y, n in years.items()],
        "papers": [{"id": f"https://www.semanticscholar.org/paper/{p['paperId']}", "display_name": p.get("title"), "publication_year": p.get("year"),
                    "doi": None, "cited_by_count": p.get("citationCount"),
                    "primary_location": {"source": {"display_name": p.get("venue") or None}}, "authorships": []} for p in papers[:25]],
        "profile_url": f"https://www.semanticscholar.org/author/{a['authorId']}",
    }


S2_AUTHOR_FIELDS = "authorId,name,affiliations,paperCount,citationCount,hIndex,externalIds,papers.title,papers.year,papers.venue,papers.citationCount,papers.s2FieldsOfStudy"


def _sb() -> httpx.Client:
    return httpx.Client(
        base_url=os.environ["SUPABASE_URL"] + "/rest/v1", timeout=60,
        headers={"apikey": os.environ["SUPABASE_SERVICE_KEY"],
                 "Authorization": f"Bearer {os.environ['SUPABASE_SERVICE_KEY']}"})


def sb_get(table: str, **params) -> list[dict]:
    """Bare values are equality filters (connect.py relies on that); PostgREST operators and the
    select/order/limit keywords pass through."""
    def fmt(k, v):
        return v if k in ("select", "order", "limit", "offset") or re.match(r"^(eq|neq|gt|gte|lt|lte|like|ilike|in|cs|cd|is|not|fts|plfts|wfts)[.(]", str(v)) else f"eq.{v}"
    r = _sb().get(f"/{table}", params={k: fmt(k, v) for k, v in params.items()})
    r.raise_for_status()
    return r.json()


def sb_upsert(table: str, rows: list[dict]) -> None:
    """Merge on (user_id, rank), touching ONLY the columns given: connect.py's author_id, path and nearest, and
    prospect.py's rows, written in the meantime, must survive graph.py's final write."""
    if rows:
        _sb().post(f"/{table}", json=rows, params={"on_conflict": "user_id,rank"},
                   headers={"Prefer": "return=minimal,resolution=merge-duplicates"}).raise_for_status()


def sb_replace(table: str, user_id: str, rows: list[dict]) -> None:
    """Delete then upsert: a second run for the same user landing in the same second (StrictMode spawned two
    pipelines once) must overwrite, not 409 on the (user_id, rank) key."""
    with _sb() as http:
        http.delete(f"/{table}", params={"user_id": f"eq.{user_id}"}).raise_for_status()
        http.post(f"/{table}", json=rows, params={"on_conflict": "user_id,rank"},
                  headers={"Prefer": "return=minimal,resolution=merge-duplicates"}).raise_for_status()


_model = None


def embed(texts: list[str]) -> list[dict]:
    """Vectors as {key: weight} so cosine() serves both backends. The matcher model by default (first
    call loads it, about 50 s, then ~100 texts/s on the Mac GPU); EMBED=tfidf for offline or tests."""
    global _model
    if os.environ.get("EMBED", "model") != "tfidf":
        # Both sides kept: the warm server first unless EMBED=local, and a dead server falls back to loading the model here.
        if os.environ.get("EMBED") != "local" and _model is None:
            try:
                vecs = remote_embed.embed(texts, EMBED_URL)
                return [dict(enumerate(v)) for v in vecs]
            except Exception as ex:   # no Modal login, or the server is down: pay the load once, here
                print("embed server unreachable, loading the model locally:", ex, file=sys.stderr)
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


# --- homepage reads, started the moment an agent sends someone -------------------------------
# Pages are fetched ten at a time. Two kinds of reader pull from ONE send-ordered list: the desktop
# model, one at a time (LM Studio interleaves anything more), and Sonnet, up to six in parallel, so
# nobody queues behind the desktop. Whoever claims a person reads them; the result waits in a Future
# that enrich() collects in rank order. People the ranking drops are removed before anyone claims them.
_fetch_pool = ThreadPoolExecutor(max_workers=10)
_local_pool = ThreadPoolExecutor(max_workers=1)
_remote_pool = ThreadPoolExecutor(max_workers=6)
_todo: deque = deque()
_todo_lock = threading.Lock()
_reads: dict[str, Future] = {}


def enrich_prompt(p: dict) -> str:
    return (f"Find the current homepage or lab page of {p['name']}, {p.get('institution') or ''} "
            f"(works on: {'; '.join((p.get('topics') or [])[:3])}). Report their stated title, department, whether they "
            f"supervise students, how many people a lab page lists, any open-position note quoted verbatim with "
            f"its date, any announced upcoming talk with its date, venue and city, any grant or award named in "
            f"the last year with its date, any leave or sabbatical note with dates, the city they are in, and "
            f"whether they are active, retired or deceased. Only what the pages state; no date unless written.")


def enqueue_read(person: dict) -> None:
    """Called by an agent as it sends someone: fetch their pages now, and offer them to both readers."""
    # A fresh context copy per thread: one Context object cannot be entered by two threads at once.
    person["_pages"] = _fetch_pool.submit(contextvars.copy_context().run, fetch_pages, person)
    _reads[person["openalex_id"]] = Future()
    with _todo_lock:
        _todo.append(person)
    _local_pool.submit(contextvars.copy_context().run, _claim_and_read, "local")
    if MAIN == "openrouter":
        _remote_pool.submit(contextvars.copy_context().run, _claim_and_read, "sonnet")


def _claim_and_read(via: str) -> None:
    with _todo_lock:
        person = _todo.popleft() if _todo else None
    if person is None:
        return
    fut = _reads[person["openalex_id"]]
    t0 = time.monotonic()
    try:
        pages = person["_pages"].result()
        e = llm_enrich(enrich_prompt(person), person=person, pages=pages, remote=(via == "sonnet"))
        upd = {k: v for k, v in e.model_dump().items() if v not in (None, [], "unknown", "none")}
        upd["source_urls"] = person.get("source_urls", []) + e.source_urls
        emit(type="enriched", agent=person.get("_agent"), via=via, openalex_id=person["openalex_id"], name=person["name"],
             role=upd.get("role"), openings=upd.get("openings"), upcoming_talk=upd.get("upcoming_talk"), talk_date=upd.get("talk_date"),
             status=upd.get("status"), homepage=upd.get("homepage"), ms=int((time.monotonic() - t0) * 1000))
        fut.set_result(upd)
    except Exception as ex:
        print("read failed:", person["name"], via, ex, file=sys.stderr)
        fut.set_result({})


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
    work = user.get("work") or {}
    # The run starts the moment the question is answered, often before the uploads have been read: the
    # form's own words (interests, department) stand in for the candidate profile then.
    field = (ob.get("field") or " ".join(x for x in (cand.get("summary"), cand.get("field"), cand.get("subfield")) if x)
             or " ".join(x for x in (work.get("interests"), work.get("department")) if x))
    if not me and (work.get("institution") or work.get("interests")):
        me = {"institution": work.get("institution"), "topics": [t.strip() for t in (work.get("interests") or "").split(",") if t.strip()][:5]}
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
    if pick_source() == "s2":
        emit(type="tool", name="source", input="Semantic Scholar (OpenAlex's daily budget is spent)", ms=0)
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
    """Up to five topics: the interests the user typed at /welcome first, then the profile's (OpenAlex / CV).
    The same rule as /matches (backend/embedding/match_user.merge_topics)."""
    u = state["user"]
    typed = (u.get("work") or {}).get("interests") or u.get("interests") or ""
    return merge_topics(typed, [t for t in ((state.get("me") or {}).get("topics") or []) if t])


GOALS = ("collaboration", "supervisor", "job")   # the matcher model was trained on exactly these three


def explicit_goal(user: dict) -> str | None:
    """The goal the user picked in the UI: onboarding.goal_type. It beats the model's classification of free
    text. NOT the top-level profiles.goal_type: store_goal() writes the classification there."""
    g = (user.get("onboarding") or {}).get("goal_type")
    return g if g in GOALS else None


def in_researchers(ids: list[str]) -> set[str]:
    """The ids that already have a `researchers` row. A run without Supabase (a fake profile from a
    file) checks nothing."""
    if not ids or not os.environ.get("SUPABASE_URL"):
        return set()
    out = set()
    for i in range(0, len(ids), 100):
        out |= {r["author_id"] for r in sb_get("researchers", select="author_id",
                                                 author_id=f"in.({','.join(ids[i:i + 100])})")}
    return out


def plan(state: State) -> State:
    q = llm_queries(
        f"An academic wants introductions to researchers.\n\n{state['user_text']}\n\n"
        f"Write {QUERIES} keyword searches for OpenAlex works search (it matches titles and abstracts, so "
        f"use the vocabulary papers use, 3-6 words each, no boolean operators). Together they should cover "
        f"the user's own subfield, its adjacent methods, and the kind of work the person they want to reach "
        f"does. Also list any institutions they named wanting to reach, and classify their goal type and career stage.")
    # The embed view takes a closed vocabulary; a small model answers "networking" or "early career".
    # The UI's explicit choice wins; otherwise the model's guess, within the three goals the matcher knows
    # ("feedback" was dropped from it: UserEmbedView would reject it).
    goal = explicit_goal(state["user"]) or next((g for g in GOALS if g in q.goal_type.lower()), "collaboration")
    guess = q.stage.lower().replace(" ", "-")
    guess = next((st for st in ("student", "early-career", "mid-career", "senior", "industry") if st in guess or guess in st), "student")
    stage = state.get("stage") or guess      # the form's career stage beats the model's guess
    q.goal_type = goal
    queries = [x.model_dump() for x in q.queries[:QUERIES]]
    emit(type="queries", queries=[x["query"] for x in queries], institutions=q.institutions, goal_type=q.goal_type, stage=stage)
    emit(type="agents", agents=[{"agent": i, "label": x["label"], "query": x["query"]} for i, x in enumerate(queries)])
    return {"queries": queries, "institutions": q.institutions, "goal_type": q.goal_type, "stage": stage}


def search(state: State) -> State:
    """Ten agents, one query each, in parallel. Each searches works, scores the authors it saw (first or
    last authors count double: they are the people to be introduced to), looks up its top PER_AGENT and
    JUDGES each one against the user's goal on the local model, sending at most HANDFUL that fit, at most
    two from one institution, each with its one-line reason. A search that yields fewer than two fits is
    rewritten once. The merge keeps everyone sent; the embedding ranks them."""
    me = state["user"].get("author_id")
    year = dt.date.today().year
    recent = lambda a: sum(c["works_count"] for c in a.get("counts_by_year") or [] if c["year"] >= year - 1)
    claimed, lock = set(), threading.Lock()
    total = Counter()
    found: dict[str, dict] = {}
    reasons: dict[str, list[str]] = defaultdict(list)
    goal = "\n".join(state["user_text"].splitlines()[1:4])

    def lookup(i, query):
        local, hits = Counter(), defaultdict(int)
        if _source == "atlas":
            # Strict first (every word), then any-of-the-words when the corpus is thin for the phrase: the
            # atlas holds 49 cochlear-implant papers but 2,700 on reinforcement learning.
            rows, ms = timed(sb_get, "papers", select="paper_id,year,cited_by_count,author_ids", title=f"plfts(english).{query}",
                             year=f"gte.{SINCE - 2}", order="cited_by_count.desc.nullslast", limit="100")
            if len(rows) < 20:
                # Any TWO of the words, still sorted by citations. Any single word ("learning|model") matches a
                # hundred thousand rows: unsortable in time, and unsorted it returned an arbitrary off-topic
                # hundred that the judge then rejected wholesale.
                words = [w for w in re.findall(r"[A-Za-z][A-Za-z-]{2,}", query) if w.lower() not in ("and", "the", "for", "with")]
                pairs = "|".join(f"({x}&{y})" for x, y in itertools.combinations(words, 2)) if len(words) > 1 else "&".join(words)
                more, ms2 = timed(sb_get, "papers", select="paper_id,year,cited_by_count,author_ids", title=f"fts(english).{pairs}",
                                  year=f"gte.{SINCE - 2}", order="cited_by_count.desc.nullslast", limit="100") if pairs else ([], 0)
                seen = {w["paper_id"] for w in rows}
                rows += [w for w in more if w["paper_id"] not in seen]
                ms += ms2
            for w in rows:
                auths = w.get("author_ids") or []
                for n, aid in enumerate(auths):
                    if aid and aid != me:
                        local[aid] += ((2 if n in (0, len(auths) - 1) else 1) * (1 + math.log1p(w.get("cited_by_count") or 0) / 5))
                        hits[aid] += 1
            emit(type="tool", agent=i, name="atlas.papers.search", input=query, works=len(rows), new_authors=len(local), ms=ms)
            # Many authors are only names on an edge; the profiled ones are the candidates, so look wider.
            ids = [aid for aid, _ in local.most_common()][:PER_AGENT * 4]
            got, ms = timed(sb_get, "researchers", select=ATLAS_FIELDS, author_id=f"in.({','.join(ids)})") if ids else ([], 0)
            authors = sorted((atlas_author(r) for r in got), key=lambda a: -local[short(a["id"])])[:PER_AGENT]
            keep = [a for a in authors if recent(a) > 0 and (a.get("works_count") or 0) >= 10]
            emit(type="tool", agent=i, name="atlas.researchers", input=f"{len(ids)} ids", active=len(keep), dropped=len(authors) - len(keep), ms=ms)
            return keep, local, len(rows)
        if _source == "s2":
            got, ms = timed(s2, "/paper/search", query=query, year=f"{SINCE}-", fields="paperId,citationCount,authors", limit=100)
            works = got.get("data") or []
            for w in works:
                auths = w.get("authors") or []
                for n, a in enumerate(auths):
                    aid = a.get("authorId")
                    if aid and aid != me:
                        local[aid] += ((2 if n in (0, len(auths) - 1) else 1) * (1 + math.log1p(w.get("citationCount") or 0) / 5))
                        hits[aid] += 1
            emit(type="tool", agent=i, name="s2.paper.search", input=query, works=len(works), new_authors=len(local), ms=ms)
            ids = [aid for aid, _ in local.most_common() if hits[aid] >= 2][:PER_AGENT] or [aid for aid, _ in local.most_common()][:PER_AGENT]
            got, ms = timed(s2, "/author/batch", method="POST", json_body={"ids": ids}, fields=S2_AUTHOR_FIELDS) if ids else ([], 0)
            authors = [s2_author(a) for a in got if a]
            keep = [a for a in authors if recent(a) > 0 and (a.get("works_count") or 0) >= 10]
            emit(type="tool", agent=i, name="s2.authors", input=f"{len(ids)} ids", active=len(keep), dropped=len(authors) - len(keep), ms=ms)
            return sorted(keep, key=lambda a: -local[short(a["id"])]), local, len(works)
        works, ms = timed(oa, "/works", search=query, filter=f"publication_year:>{SINCE - 1},type:article",
                          per_page=100, select="id,cited_by_count,authorships")
        for w in works["results"]:
            for a in w.get("authorships") or []:
                aid = short((a.get("author") or {}).get("id"))
                if aid and aid != me:
                    local[aid] += ((2 if a.get("author_position") in ("first", "last") else 1)
                                   * (1 + math.log1p(w.get("cited_by_count") or 0) / 5))
                    hits[aid] += 1
        emit(type="tool", agent=i, name="openalex.works.search", input=query, works=len(works["results"]),
             new_authors=len(local), ms=ms)
        ids = [aid for aid, _ in local.most_common() if hits[aid] >= 2][:PER_AGENT] or [aid for aid, _ in local.most_common()][:PER_AGENT]
        authors, ms = timed(oa, "/authors", filter="ids.openalex:" + "|".join(ids), per_page=50, select=AUTHOR_FIELDS) if ids else ({"results": []}, 0)
        # Active and established: a paper in the last two years and at least ten overall. This is also
        # what drops the people old lab pages still list.
        keep = [a for a in authors["results"] if recent(a) > 0 and (a.get("works_count") or 0) >= 10]
        # Only people NOT already in `researchers`: /matches ranks those from the map's own vectors, so
        # finding them here lists them twice and spends a judge call on someone known.
        known = in_researchers([short(a["id"]) for a in keep])
        keep = [a for a in keep if short(a["id"]) not in known]
        emit(type="tool", agent=i, name="openalex.authors", input=f"{len(ids)} ids", active=len(keep),
             dropped=len(authors["results"]) - len(keep), already_known=len(known), ms=ms)
        return sorted(keep, key=lambda a: -local[short(a["id"])]), local, len(works["results"])

    query_vec = embed([user_query_text(state)])[0]
    user_topics = {t.lower() for t in (state.get("me") or {}).get("topics") or []}

    def judge(i, authors):
        """Every candidate at once: cosine between the user's query text and the author's record as the
        matcher model saw researchers in training. The reason names the overlap, so the line still reads."""
        texts = [render_stored({"institution": (a.get("last_known_institutions") or [{}])[0].get("display_name"),
                                "topics": [t["display_name"] for t in (a.get("topics") or [])[:6]],
                                "works_count": a.get("works_count"), "cited_by_count": a.get("cited_by_count"),
                                "h_index": (a.get("summary_stats") or {}).get("h_index")}) for a in authors]
        t0 = time.monotonic()
        vecs = embed(texts) if texts else []
        ms = int((time.monotonic() - t0) * 1000)
        out = []
        scores = [cosine(query_vec, v) for v in vecs]
        # "Fits" is relative to the search: the best FLOOR_SEND of a batch fit even under FIT_MIN, or a topic the
        # matcher scores low (neuroscience + RL sat at 0.2-0.45) shows ten panels saying "no" to everyone.
        floor = sorted(scores, reverse=True)[:FLOOR_SEND]
        for a, score in zip(authors, scores):
            topics = [t["display_name"] for t in (a.get("topics") or [])[:5]]
            shared = [t for t in topics if t.lower() in user_topics] or topics[:2]
            fit = score >= FIT_MIN or score in floor
            why = f"fit {score:.2f} · {', '.join(shared[:2])}" if shared else f"fit {score:.2f}"
            emit(type="tool", agent=i, name="judge", input=a["display_name"], fit=fit, why=why, ms=ms)
            out.append((a, Judgment(fit=fit, why=why), score))
        return out

    def agent(job):
        i, q = job
        sent, good, by_inst, query, keep, n_works = 0, 0, Counter(), q["query"], [], 0
        for attempt in range(2):
            keep, local, n_works = lookup(i, query)
            judged = sorted(judge(i, keep), key=lambda t: -t[2])   # best fit first, so the handful is the top of the batch
            for a, j, score in judged:
                if sent >= HANDFUL:
                    break
                aid = short(a["id"])
                inst = (a.get("last_known_institutions") or [{}])[0].get("display_name")
                if by_inst[inst] >= 2 or not j.fit:
                    continue
                with lock:
                    total[aid] += local[aid] * (1 + score)
                    first = aid not in claimed
                    claimed.add(aid)
                    found.setdefault(aid, a)
                    reasons[aid].append(f"{q['label']}: {j.why}")
                if first:
                    sent += 1
                    good += score >= FIT_MIN   # the rewrite keys on the absolute floor, not the relative one
                    by_inst[inst] += 1
                    url = a.get("profile_url") or f"https://openalex.org/{aid}"
                    emit(type="finding", agent=i, why=j.why, person={"name": a["display_name"], "openalex_id": aid, "institution": inst, "url": url})
                    enqueue_read({"name": a["display_name"], "openalex_id": aid, "institution": inst, "_agent": i,
                                  "topics": [t["display_name"] for t in (a.get("topics") or [])[:3]], "source_urls": [url]})
            if good >= 2 or attempt:
                break
            # Too little fit: rewrite the query once, on the child's own model, and search again.
            try:
                nq = llm_refine(f"The user:\n{goal}\n\nAn agent searched OpenAlex for \"{query}\" (corner: {q['label']}) and the authors it found "
                                f"did not fit. Write ONE better keyword search (3-6 words, paper vocabulary, no boolean) for the same corner, and keep the label.")
                query = nq.query
                emit(type="tool", agent=i, name="refine", input=query, ms=0)
            except Exception as ex:
                print("refine failed:", ex, file=sys.stderr)
                break
        emit(type="agent_done", agent=i, sent=sent, summary=f"{sent} sent after judging {min(len(keep), PER_AGENT)} of {n_works} papers' authors")
        return sent

    # All ten at once: both sides of the screen work from the first second (OpenAlex allows ten a second).
    results = RunnableLambda(agent).batch(list(enumerate(state["queries"])), config={"max_concurrency": QUERIES}, return_exceptions=True)
    # A failed agent must say so on screen (its panel goes sad), and a run where every search failed must
    # read as a failure, not as "0 researchers found" followed by "saved".
    for i, r in enumerate(results):
        if isinstance(r, Exception):
            print("agent failed:", i, r, file=sys.stderr)
            emit(type="agent_done", agent=i, sent=0, summary=f"failed: {str(r)[:90]}")
    if not found:
        why = next((str(r) for r in results if isinstance(r, Exception)), "no researcher fit")
        emit(type="error", text=("OpenAlex refused every search (daily budget spent; it resets at midnight UTC)." if "429" in why else f"Every agent came back empty: {why[:120]}"))
    keep = sorted(found.values(), key=lambda a: -total[short(a["id"])])[:COLLECT]
    emit(type="candidates", people=[{"name": a["display_name"], "openalex_id": short(a["id"]),
                                     "institution": (a.get("last_known_institutions") or [{}])[0].get("display_name"),
                                     "works": a.get("works_count"), "topics": [t["display_name"] for t in (a.get("topics") or [])[:3]],
                                     "why": reasons[short(a["id"])], "url": a.get("profile_url") or f"https://openalex.org/{short(a['id'])}"}
                                    for a in keep])
    return {"candidates": [{**a, "discovery_score": round(total[short(a["id"])], 2), "why": reasons[short(a["id"])]} for a in keep]}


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

    def one(job) -> dict:
        k, a = job
        aid = short(a["id"])
        if "papers" in a:                                   # Semantic Scholar: the author record brought its papers
            works, ms = [w for w in a["papers"] if (w.get("publication_year") or 0) >= SINCE], 0
        else:
            got, ms = timed(oa, "/works", filter=f"author.id:{aid},publication_year:>{SINCE - 1}", sort="publication_date:desc",
                            per_page=25, select=WORK_FIELDS)
            works = got["results"]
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
        guess = a.get("role_hint") or guess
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
            "department": a.get("department_hint"), "raw_affiliation": None, "role": None, "role_inferred": guess,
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
            "status": "unknown", "homepage": None, "source_urls": [a.get("profile_url") or f"https://openalex.org/{aid}"],
            "url": a.get("profile_url") or f"https://openalex.org/{aid}",
            "summary": f"{a['display_name']} ({inst.get('display_name') or 'unknown institution'}). "
                       f"Topics: {'; '.join(topics)}. Recent: {' | '.join(titles[:3])}",
            "discovery_score": a["discovery_score"], "why": a.get("why") or [],
        }
        emit(type="tool", agent=k % QUERIES, name="openalex.works.author", input=a["display_name"], papers=len(works), role=guess, ms=ms)
        return {**prof, "_text": render_stored(prof)}

    results = RunnableLambda(one).batch(list(enumerate(state["candidates"])), config={"max_concurrency": 10}, return_exceptions=True)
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
    ranked = [{**p, "score": round(s, 4), "_rank": i + 1} for i, (s, p) in enumerate(scored[:TARGET])]
    # The ten are selected HERE. The rows go to `candidates` now, so the research route can start connect.py and
    # prospect.py on the `ranked` event, in parallel with the homepage reads and pitches that follow. write() later
    # merges the enriched profiles over these rows by rank without touching what those two wrote.
    if state.get("user_id"):
        try:
            sb_replace("candidates", state["user_id"], candidate_rows(state["user_id"], ranked))
            store_goal(state["user_id"], state.get("goal_type") or "collaboration", state.get("stage") or "student")
            anchor(state["user_id"], state)
        except Exception as ex:
            print("early write failed:", ex, file=sys.stderr)
    emit(type="ranked", people=[{"name": p["name"], "openalex_id": p["openalex_id"], "institution": p.get("institution"),
                                 "score": p["score"], "role": p.get("role_inferred"), "topics": p["topics"][:3], "url": p.get("url")} for p in ranked])
    return {"ranked": ranked}


def candidate_rows(user_id: str, people: list[dict]) -> list[dict]:
    return [{"user_id": user_id, "rank": p.get("_rank") or i + 1, "name": p["name"], "score": p["score"],
             "profile": {k: v for k, v in p.items() if k not in ("score", "source_urls", "_text", "_rank")},
             "source_urls": p.get("source_urls") or []}
            for i, p in enumerate(people)]


def enrich(state: State) -> State:
    """Collects the homepage reads the agents started at send time, in rank order, and asks the main
    agent for pitches five at a time as soon as those five are in. Nobody the ranking dropped gets read."""
    ranked_ids = {p["openalex_id"] for p in state["ranked"]}
    with _todo_lock:
        dropped = [p for p in _todo if p["openalex_id"] not in ranked_ids]
        for p in dropped:
            _todo.remove(p)
            _reads[p["openalex_id"]].set_result({})

    def one(p: dict) -> dict:
        fut = _reads.get(p["openalex_id"])
        if fut is None:          # a profile the agents never sent (nothing today; kept for safety)
            enqueue_read({**p, "_agent": 0})
            fut = _reads[p["openalex_id"]]
        return {**p, **fut.result()}

    ranked, futures = [], []
    with ThreadPoolExecutor(max_workers=6) as pool:
        for i in range(0, len(state["ranked"]), 5):
            batch = [one(p) for p in state["ranked"][i:i + 5]]
            batch = [p for p in batch if p.get("status") not in ("retired", "deceased", "left_academia")]
            ranked += batch
            futures.append(pool.submit(contextvars.copy_context().run, pitch_batch, state["user_text"], batch))
        pitches = {}
        for f in futures:
            pitches.update(f.result())
    return {"ranked": [{**p, "pitch": pitches.get(p["openalex_id"])} for p in ranked]}


def pitch_batch(user_text: str, batch: list[dict]) -> dict:
    """The main agent writes the words the user reads: for each researcher, who they are, why they fit
    (from the finder's reason, the profile and the homepage) and the warmest way in. A failed batch
    leaves those rows with the finder's reason alone."""
    if not batch:
        return {}
    cards = "\n\n".join(
        f"openalex_id: {p['openalex_id']}\nFinder's reason: {' | '.join(p.get('why') or []) or 'none'}\n"
        f"Homepage facts: role={p.get('role')}, openings={p.get('openings')}, talk={p.get('upcoming_talk')}, status={p.get('status')}\n{p['_text']}"
        for p in batch)
    try:
        res, ms = timed(llm_pitch, f"The user:\n{user_text}\n\nFor EACH researcher below write who, why and way_in, in plain words, "
                                   f"no flattery, no invented facts, each field under 35 words. Return one item per openalex_id.\n\n{cards}")
    except Exception as ex:
        print("pitch failed:", ex, file=sys.stderr)
        return {}
    out = {}
    for item in res.items:
        out[item.openalex_id] = item.model_dump()
        emit(type="pitched", **item.model_dump(), ms=ms)
    return out


def store_goal(user_id: str, goal_type: str, stage: str) -> None:
    """The verdict on /prospects weighs signals by goal; plan() classified it, so keep it (prospect.py and the page read it)."""
    _sb().patch("/profiles", params={"user_id": f"eq.{user_id}"}, headers={"Prefer": "return=minimal"},
                json={"goal_type": goal_type, "stage": stage}).raise_for_status()


def resolve_known(text: str | None, institution: str | None) -> list[dict]:
    """The "who do you know" entries ("T Willett (took his course)") matched to atlas researchers: same surname, the
    first name or initial agreeing when given, the user's own institution first, then the larger record. One query
    per name. Nothing is invented: a name with no atlas match is simply not a link."""
    out = []
    inst_words = {w for w in re.findall(r"[a-z]{4,}", (institution or "").lower()) if w not in ("university", "institute", "college", "school")}
    for entry in re.split(r"[\n,;]+", text or ""):
        m = re.match(r"^\s*(.*?)\s*(?:\((.*?)\))?\s*$", entry)
        if not m or not m.group(1).strip():
            continue
        name, relation = m.group(1).strip(), (m.group(2) or "").strip()
        parts = [t for t in re.findall(r"[A-Za-z][A-Za-z'\-]*", name) if t.lower() not in ("dr", "prof", "professor")]
        if not parts:
            continue
        surname, first = parts[-1], parts[0] if len(parts) > 1 else ""
        try:
            rows = sb_get("researchers", select="author_id,name,institution,papers", name=f"ilike.*{surname}*", limit="25")
        except Exception:
            rows = []
        hits = []
        for r in rows:
            toks = re.findall(r"[A-Za-z][A-Za-z'\-]*", r.get("name") or "")
            if not toks or toks[-1].lower() != surname.lower():
                continue
            if first and toks[0][0].lower() != first[0].lower():
                continue
            if len(first) > 1 and toks[0].lower() not in (first.lower(), first[0].lower()) and not toks[0].lower().startswith(first.lower()):
                continue
            same = bool(inst_words and inst_words & set(re.findall(r"[a-z]{4,}", (r.get("institution") or "").lower())))
            hits.append((same, r.get("papers") or 0, r))
        if hits:
            hits.sort(key=lambda h: (not h[0], -h[1]))
            best = hits[0][2]
            out.append({"author_id": best["author_id"], "name": best["name"], "institution": best.get("institution"), "relation": relation, "typed": name, "same_institution": hits[0][0]})
    return out


def anchor(user_id: str, state: State) -> None:
    """Where paths START for a user who is not in the atlas: connect.py, /matches and /graph read
    coalesce(author_id, anchor_author_id). FIRST the people the user says they know (profiles.contacts, the
    "who do you know" box), resolved against the atlas and remembered as user_links rows (source 'known'); the
    first of them at the user's institution, else the first found, is the anchor. Only when none resolves does the
    nearest on-map researcher by the matcher model stand in, set ONCE so later runs do not move everyone's paths."""
    if state["user"].get("author_id"):
        return
    me = state.get("me") or {}
    known = resolve_known(state["user"].get("contacts"), me.get("institution"))
    if known:
        _sb().post("/user_links", json=[{"user_id": user_id, "author_id": k["author_id"], "source": "known", "strength": 1.0} for k in known],
                   headers={"Prefer": "return=minimal,resolution=merge-duplicates"}).raise_for_status()
        pick = next((k for k in known if k["same_institution"]), known[0])
        _sb().patch("/profiles", params={"user_id": f"eq.{user_id}"}, headers={"Prefer": "return=minimal"},
                    json={"anchor_author_id": pick["author_id"]}).raise_for_status()
        emit(type="tool", name="anchor", input=f"{pick['name']} · {pick.get('institution') or ''} · you know them" + (f" ({pick['relation']})" if pick.get("relation") else ""), ms=0)
        return
    row = (sb_get("profiles", user_id=user_id, select="anchor_author_id") or [{}])[0]
    if row.get("anchor_author_id"):
        return
    vec = embed([user_query_text(state)])[0]
    near = _sb().post("/rpc/nearest_researchers", json={"q": json.dumps([float(x) for x in vec]), "k": 50, "exclude": []}).json() or []
    # Someone down the hall beats someone closer in topic: an introduction has to start where the user can walk.
    inst = ((state.get("me") or {}).get("institution") or "").lower()
    words = [w for w in re.findall(r"[a-z]{4,}", inst) if w not in ("university", "institute", "college", "school", "hospital")]
    local = [n for n in near if words and all(w in (n.get("institution") or "").lower() for w in words)]
    pick = (local or near)[:1]
    if pick and pick[0].get("author_id"):
        _sb().patch("/profiles", params={"user_id": f"eq.{user_id}"}, headers={"Prefer": "return=minimal"},
                    json={"anchor_author_id": pick[0]["author_id"]}).raise_for_status()
        emit(type="tool", name="anchor", input=f"{pick[0].get('name')} · {pick[0].get('institution')}", ms=0)


def write(state: State) -> State:
    rows = candidate_rows(state.get("user_id"), state["ranked"])
    if not state.get("user_id"):
        json.dump(rows, open("ranked.json", "w"), indent=1)   # fake run: keep the profiles on disk
    else:
        # Merge over the rows rank() wrote (same ranks: enrich keeps _rank), and delete the ranks enrich dropped
        # (retired, deceased, left academia) so they do not linger as candidates.
        sb_upsert("candidates", rows)
        kept = {r["rank"] for r in rows}
        gone = [str(r) for r in range(1, TARGET + 1) if r not in kept]
        if gone:
            _sb().delete("/candidates", params={"user_id": f"eq.{state['user_id']}", "rank": f"in.({','.join(gone)})"}).raise_for_status()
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
        # forwards each line to the page as a server-sent event, and DESK_GRID=host:port mirrors them to the
        # desktop's grid of consoles (desk_grid.py). The grid is a mirror: a dead socket must not stop the run.
        # ssh://host:port rides the existing SSH access (ssh -W forwards stdin to the port on the desktop's
        # loopback), so the desktop's firewall never has to open the port; host:port is a plain TCP connect.
        out = _out   # stdout plus the desktop grid, connected at import time (see "first light" above)

        for mode, chunk in build().stream(start, stream_mode=["updates", "custom"]):
            if mode == "updates":
                for node in chunk:
                    out({"type": "node", "name": node})
            else:
                out(chunk)
        if _GRID is not None:
            try:
                _GRID.stdin.close() if isinstance(_GRID, subprocess.Popen) else _GRID.close()
            except OSError:
                pass
        sys.exit(0)
    final = build().invoke(start)
    print("queries:", *final["queries"], sep="\n  ")
    for p in final["ranked"]:
        print(f"{p['score']:.3f}  {p['name']}  —  {p.get('institution') or '?'}  —  "
              f"{p.get('role') or p.get('role_inferred') or ''}")
    print(json.dumps({"candidates": len(final["candidates"]), "profiled": len(final["profiles"]),
                      "written": len(final["ranked"]), "spent_usd": round(spent, 3)}))
