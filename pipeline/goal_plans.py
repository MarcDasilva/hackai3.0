"""Goal-driven signal search for one prospect: the fetches, the read, and the action item.

Design: docs/superpowers/specs/2026-12-05-goal-signals-design.md. The goal (profiles.goal_type: job,
supervisor, collaboration) picks a FIXED list of fetches; no model chooses queries. Everything network runs
first and together (lab pages, job-board and social searches, NIH, NSF, arXiv), the structured sources become
rows in Python, and ONE model call reads the page text that passed the keyword filter. Rows come out through
prospect.row() so they are ordinary `signals`; the new kinds are in frontend/app/prospects/signal-rules.json.

    cd pipeline && .venv/bin/python goal_plans.py job "Jenny Yang" "New York Medical College" https://example.edu/lab
"""
import datetime as dt
import json
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, Field

from graph import UA, _call, read_page
from pydantic import BaseModel as _BM

FETCH_TIMEOUT = 6
PAGE_CHARS = 3500          # per page handed to the reader
READ_CHARS = 9000          # per person, pages plus snippets
_pool = ThreadPoolExecutor(max_workers=24)

# --- the search lanes -------------------------------------------------------------------------------------------
# Engines x origins. Each lane is gated to one query per second: a burst gets an address blocked (DuckDuckGo answered
# its anomaly page for an hour on 2026-12-06). Origins: this machine, and the desktop through an SSH SOCKS tunnel
# (DESK_GRID's host). NOTE: both share one public address tonight (same NAT), so the tunnel adds lanes per engine but
# not a second address; it earns its keep when the desktop is on another network.
import base64
import json
import os
import subprocess
import socket
from pathlib import Path

SOCKS_PORT = int(os.environ.get("SEARCH_SOCKS_PORT", "41237"))
_tunnel: list = []


def desktop_proxy() -> str | None:
    """socks5 URL through the desktop, starting `ssh -N -D` once per process; None when there is no desktop."""
    host = (os.environ.get("DESK_GRID") or "").removeprefix("ssh://").split(":")[0]
    if not host:
        return None
    url = f"socks5://127.0.0.1:{SOCKS_PORT}"
    with socket.socket() as sk:
        sk.settimeout(0.3)
        if sk.connect_ex(("127.0.0.1", SOCKS_PORT)) == 0:
            return url
    if not _tunnel:
        try:
            _tunnel.append(subprocess.Popen(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "-o", "ExitOnForwardFailure=yes", "-N", "-D", f"127.0.0.1:{SOCKS_PORT}", host],
                                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        except Exception:
            return None
    for _ in range(20):
        time.sleep(0.25)
        with socket.socket() as sk:
            sk.settimeout(0.3)
            if sk.connect_ex(("127.0.0.1", SOCKS_PORT)) == 0:
                return url
    return None


def _clean(x: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", x or "")).replace("&amp;", "&").replace("&#39;", "'").replace("&quot;", '"').strip()


def parse_ddg(html: str) -> list[dict] | None:
    if "anomaly" in html[:3000] or 'class="result__a"' not in html:
        return None if "anomaly" in html else []
    out = []
    for block in re.findall(r'<div class="result results_links.*?(?=<div class="result results_links|$)', html, flags=re.S):
        m = re.search(r'class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>', block, flags=re.S)
        if not m:
            continue
        url = httpx.URL("https:" + m.group(1) if m.group(1).startswith("//") else m.group(1))
        url = url.params.get("uddg") or str(url)
        snip = re.search(r'class="result__snippet"[^>]*>(.*?)</a>', block, flags=re.S)
        out.append({"url": url, "title": _clean(m.group(2)), "snippet": _clean(snip.group(1)) if snip else ""})
    return out


def parse_bing(html: str) -> list[dict] | None:
    if 'class="b_algo"' not in html:
        return None if ("captcha" in html.lower() and len(html) < 20000) else []
    out = []
    for block in re.findall(r'<li class="b_algo".*?</li>', html, flags=re.S):
        m = re.search(r'<h2[^>]*><a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', block, flags=re.S)
        if not m:
            continue
        href = m.group(1).replace("&amp;", "&")
        u = re.search(r"[?&]u=a1([^&]+)", href)   # bing.com/ck/a redirect: the real URL is base64url after "a1"
        if u:
            try:
                href = base64.urlsafe_b64decode(u.group(1) + "=" * (-len(u.group(1)) % 4)).decode("utf-8", "ignore")
            except Exception:
                pass
        snip = re.search(r"<p[^>]*>(.*?)</p>", block, flags=re.S)
        out.append({"url": href, "title": _clean(m.group(2)), "snippet": _clean(snip.group(1)) if snip else ""})
    return out


def parse_brave(html: str) -> list[dict] | None:
    if 'class="snippet ' not in html:
        return None if "Please verify" in html and "snippet" not in html else []
    out = []
    for block in re.findall(r'<div class="snippet svelte-[a-z0-9]+".*?(?=<div class="snippet svelte-[a-z0-9]+"|$)', html, flags=re.S):
        cite = re.search(r"<cite[^>]*>(.*?)</cite>", block, flags=re.S)
        title = re.search(r'class="title[^"]*"[^>]*title="([^"]*)"', block)
        desc = re.search(r'class="generic-snippet[^"]*">(.*?)</div>\s*</div>', block, flags=re.S)
        if not cite or not title:
            continue
        # Brave links are opaque redirects; the display URL "x.com › nathankallus" rebuilds the page URL, and the
        # snippet often starts with the page's date ("December 6, 2010 -"), which is a date signal nothing else gives.
        parts = [p.strip() for p in _clean(cite.group(1)).replace("https://", "").replace("http://", "").split("›")]
        url = "https://" + "/".join(p for p in parts if p)
        text = _clean(desc.group(1)) if desc else ""
        d = re.match(r"([A-Z][a-z]+ \d{1,2}, \d{4}) -\s*", text)
        date = None
        if d:
            try:
                date = dt.datetime.strptime(d.group(1), "%B %d, %Y").date().isoformat()
            except ValueError:
                date = None
            text = text[d.end():]
        out.append({"url": url, "title": _clean(title.group(1)), "snippet": text, "date": date})
    return out


ENGINES = {
    "ddg": ("https://html.duckduckgo.com/html/", lambda q: {"q": q}, parse_ddg),
    "bing": ("https://www.bing.com/search", lambda q: {"q": q, "setlang": "en"}, parse_bing),
    "brave": ("https://search.brave.com/search", lambda q: {"q": q, "source": "web"}, parse_brave),
}
BROWSER = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
           "Accept-Language": "en-US,en;q=0.9"}


class Lane:
    def __init__(self, engine: str, origin: str, proxy: str | None):
        self.engine, self.origin, self.proxy = engine, origin, proxy
        self.next_free, self.dead, self.lock = 0.0, False, threading.Lock()
        self.client = httpx.Client(proxy=proxy, headers=BROWSER, timeout=15, follow_redirects=True)

    def claim(self) -> float:
        """Reserve the next one-second slot; returns how long to wait for it."""
        with self.lock:
            now = time.monotonic()
            at = max(now, self.next_free)
            self.next_free = at + 1.0
            return at - now

    def run(self, q: str) -> list[dict] | None:
        url, params, parse = ENGINES[self.engine]
        if self.engine == "ddg":
            q = q.replace('"', "")   # DuckDuckGo's HTML endpoint returns nothing for quoted hyphenated names; Bing and Brave want the quotes
        try:
            html = self.client.get(url, params=params(q)).text
        except Exception:
            return None
        return parse(html)


class Browser:
    """search_browser.cjs: one headless Chrome with several tabs, spoken to over stdin/stdout JSON lines."""
    def __init__(self):
        root = Path(__file__).resolve().parent
        env = {**os.environ, "NODE_PATH": str(root.parent / ".context" / "browser-test" / "node_modules")}
        self.proc = subprocess.Popen(["node", str(root / "search_browser.cjs")], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, env=env)
        self.lock, self.waiting, self.n = threading.Lock(), {}, 0
        first = json.loads(self.proc.stdout.readline() or "{}")
        self.pages = int(first.get("pages") or 1)
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self):
        for line in self.proc.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            ev = self.waiting.get(msg.get("id"))
            if ev:
                ev[1] = msg
                ev[0].set()

    def ask(self, engine: str, q: str, timeout: float = 30) -> list[dict] | None:
        with self.lock:
            self.n += 1
            i = self.n
            ev = [threading.Event(), None]
            self.waiting[i] = ev
            self.proc.stdin.write(json.dumps({"id": i, "engine": engine, "q": q}) + "\n"); self.proc.stdin.flush()
        ev[0].wait(timeout)
        msg = self.waiting.pop(i, [None, None])[1] or {}
        if msg.get("blocked"):
            return None
        out = []
        for r in msg.get("results") or []:
            d = r.get("date")
            if d:
                try:
                    d = dt.datetime.strptime(d, "%B %d, %Y").date().isoformat()
                except ValueError:
                    d = None
            out.append({"url": r.get("url") or "", "title": r.get("title") or "", "snippet": r.get("snippet") or "", "date": d})
        return out


class BrowserLane(Lane):
    def __init__(self, engine: str, browser: Browser):
        self.engine, self.origin, self.proxy = engine, "chrome", None
        self.next_free, self.dead, self.lock, self.browser = 0.0, False, threading.Lock(), browser

    def run(self, q: str) -> list[dict] | None:
        return self.browser.ask(self.engine, q)


class ModalLane(Lane):
    """The fetch runs in a Modal container (backend/search/modal_search.py): a different egress address per container,
    so the laptop's blocked or decoyed address does not matter. Several lanes per engine: Modal spreads concurrent
    requests over containers, and each lane keeps its own one-per-second gate."""
    def __init__(self, engine: str, url: str, k: int):
        self.engine, self.origin, self.proxy = engine, f"modal{k}", None
        self.next_free, self.dead, self.lock, self.url = 0.0, False, threading.Lock(), url
        self.client = httpx.Client(timeout=40)

    def run(self, q: str) -> list[dict] | None:
        parse = ENGINES[self.engine][2]
        if self.engine == "ddg":
            q = q.replace('"', "")
        try:
            d = self.client.get(self.url, params={"engine": self.engine, "q": q}).json()
        except Exception:
            return None
        if d.get("status") != 200:
            return None if d.get("status") in (429, 403, 202, 0) else []
        return parse(d.get("html") or "")


_lanes: list[Lane] = []
_lanes_lock = threading.Lock()
_browser: list = []


def lanes() -> list[Lane]:
    """Browser lanes first (one per engine, the tabs run them in parallel), HTTP lanes behind them. The desktop
    through SSH adds HTTP lanes only: it has no Chrome, and tonight it shares this machine's public address anyway."""
    with _lanes_lock:
        if not _lanes:
            # Modal first: on 2026-12-06 Bing through Modal was the ONLY engine answering the real query; DuckDuckGo and
            # Brave block datacenter addresses, so only Bing runs there.
            modal_url = os.environ.get("SEARCH_MODAL_URL")
            if modal_url:
                for k in range(int(os.environ.get("SEARCH_MODAL_LANES", "0"))):   # opt in: Bing served datacenter addresses decoys on 2026-12-06
                    _lanes.append(ModalLane("bing", modal_url, k))
            if os.environ.get("SEARCH_BROWSER", "1") != "0":
                try:
                    _browser.append(Browser())
                    for e in ENGINES:
                        _lanes.append(BrowserLane(e, _browser[0]))
                except Exception as ex:
                    print("search browser unavailable:", ex, file=sys.stderr)
            proxy = desktop_proxy()
            for e in ENGINES:
                _lanes.append(Lane(e, "local", None))
                if proxy:
                    _lanes.append(Lane(e, "desktop", proxy))
        return _lanes


def web(q: str, n: int = 5) -> list[dict]:
    """One query on the lane that is free soonest; a lane that answers a block page is retired for the run and the
    query moves on. Results carry url, title, snippet and, from Brave, a date."""
    tried = set()
    while True:
        live = [l for l in lanes() if not l.dead and (l.engine, l.origin) not in tried]
        if not live:
            return []
        lane = min(live, key=lambda l: l.next_free)
        wait = lane.claim()
        if wait > 0:
            time.sleep(wait)
        res = lane.run(q)
        if res is None:
            if not lane.dead:
                lane.dead = True
                print(f"search lane retired: {lane.engine}/{lane.origin}", file=sys.stderr)
            tried.add((lane.engine, lane.origin))
            continue
        return res[:n]


def ddg(q: str, n: int = 5) -> list[dict]:
    """Kept for callers and tests: any lane, not only DuckDuckGo."""
    return web(q, n)


def _get(url: str, timeout: float = FETCH_TIMEOUT) -> str | None:
    try:
        return read_page(url)[:PAGE_CHARS]
    except Exception:
        return None


def site_pages(homepage: str | None, suffixes: tuple[str, ...], words: tuple[str, ...]) -> list[dict]:
    """The person's own site under a few conventional paths; keep the ones that mention the goal's words."""
    if not homepage:
        return []
    base = homepage.rstrip("/")
    root = f"{urlparse(base).scheme}://{urlparse(base).netloc}"
    urls = [base] + [f"{base}/{s}" for s in suffixes] + ([f"{root}/{s}" for s in suffixes] if root != base else [])
    texts = list(_pool.map(_get, urls[:10]))
    out = []
    for u, t in zip(urls, texts):
        if t and any(w in t.lower() for w in words):
            out.append({"url": u, "text": t})
    return out[:3]


def domain_of(homepage: str | None) -> str | None:
    if not homepage:
        return None
    host = urlparse(homepage).netloc.lower()
    parts = host.split(".")
    # people.cs.uwaterloo.ca -> uwaterloo.ca ; www.ox.ac.uk -> ox.ac.uk
    return ".".join(parts[-3:]) if len(parts) > 2 and parts[-2] in ("ac", "edu", "co", "org", "gov") else ".".join(parts[-2:])


def date_hint(url: str | None, *texts: str | None) -> str | None:
    """A date for evidence whose text carries none. An x.com status id is a snowflake: its creation time is in
    the high bits. Otherwise the latest year written in the text (YYYY-01-01). A 2019 'we are recruiting a
    postdoc' tweet read as current was the first false signal this search produced."""
    m = re.search(r"(?:x|twitter)\.com/[^/]+/status/(\d{15,20})", url or "")
    if m:
        ms = (int(m.group(1)) >> 22) + 1288834974657
        return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).date().isoformat()
    m = re.search(r"linkedin\.com/.*?activity[-:](\d{19})", url or "")   # LinkedIn activity ids: unix ms in the top 41 bits (id >> 22)
    if m:
        return dt.datetime.fromtimestamp((int(m.group(1)) >> 22) / 1000, dt.timezone.utc).date().isoformat()
    # Years in the future are deadlines, not posting dates: a note "posted 2026, closes Jan 2027" happened in 2026.
    years = [int(y) for t in texts if t for y in re.findall(r"\b(20[12]\d)\b", t) if int(y) <= dt.date.today().year]
    return f"{max(years)}-01-01" if years else None


def evidence_key(url: str | None) -> str | None:
    """ONE key per post: LinkedIn serves the same post as /posts/..-activity-<id>-.. and /feed/update/urn:li:activity:<id>,
    and x.com as x.com or twitter.com; the row key is the post id so the two shapes do not become two openings."""
    m = re.search(r"linkedin\.com/.*?activity[-:](\d{19})", url or "") or re.search(r"(?:x|twitter)\.com/[^/]+/status/(\d{15,20})", url or "")
    return m.group(1) if m else url


STALE_DAYS = 540   # evidence older than this is not a reason to act now


# --- structured sources: no model needed ------------------------------------------------------------

STOP = {"university", "of", "the", "and", "institute", "college", "school", "medical", "center", "centre", "hospital", "for", "at", "de"}


def same_org(a: str | None, b: str | None) -> bool:
    """'New York Medical College' vs 'NEW YORK MEDICAL COLLEGE' or 'Cornell Tech' vs 'Cornell University': any
    distinctive word shared. Common names (Jenny Yang) make an unfiltered funder hit worthless."""
    wa = {w for w in re.findall(r"[a-z]{3,}", (a or "").lower()) if w not in STOP}
    wb = {w for w in re.findall(r"[a-z]{3,}", (b or "").lower()) if w not in STOP}
    return bool(wa & wb)


def nih_grants(last: str, first: str, since_year: int) -> list[dict]:
    try:
        r = httpx.post("https://api.reporter.nih.gov/v2/projects/search", timeout=FETCH_TIMEOUT + 4, json={
            "criteria": {"pi_names": [{"last_name": last, "first_name": first}], "fiscal_years": list(range(since_year, since_year + 3))},
            "include_fields": ["ProjectTitle", "ProjectStartDate", "ProjectEndDate", "AwardAmount", "Organization", "ProjectNum", "AgencyIcAdmin"],
            "limit": 5, "sort_field": "project_start_date", "sort_order": "desc"})
        rows = r.json().get("results") or []
    except Exception:
        return []
    out = []
    for g in rows:
        start = (g.get("project_start_date") or "")[:10]
        out.append({"funder": f"NIH {((g.get('agency_ic_admin') or {}).get('abbreviation') or '').strip()}".strip(), "title": g.get("project_title"),
                    "start": start, "end": (g.get("project_end_date") or "")[:10], "amount": g.get("award_amount"),
                    "org": (g.get("organization") or {}).get("org_name"), "url": f"https://reporter.nih.gov/project-details/{g.get('project_num')}"})
    return out


def nsf_grants(name: str, since_year: int) -> list[dict]:
    try:
        r = httpx.get("https://api.nsf.gov/services/v1/awards.json", timeout=FETCH_TIMEOUT + 4,
                      params={"pdPIName": name, "dateStart": f"01/01/{since_year}", "printFields": "id,title,startDate,expDate,fundsObligatedAmt,awardeeName,piFirstName,piLastName"})
        rows = (r.json().get("response") or {}).get("award") or []
    except Exception:
        return []
    out = []
    for g in rows[:5]:
        sd = g.get("startDate") or ""   # mm/dd/yyyy
        start = f"{sd[6:10]}-{sd[0:2]}-{sd[3:5]}" if len(sd) == 10 else None
        out.append({"funder": "NSF", "title": g.get("title"), "start": start, "end": None, "amount": g.get("fundsObligatedAmt"),
                    "org": g.get("awardeeName"), "url": f"https://www.nsf.gov/awardsearch/showAward?AWD_ID={g.get('id')}"})
    return out


def arxiv_recent(name: str, days: int = 120) -> list[dict]:
    q = "au:" + "+AND+au:".join(re.findall(r"[A-Za-z][A-Za-z\-]+", name))
    try:
        xml = httpx.get(f"https://export.arxiv.org/api/query?search_query={q}&sortBy=submittedDate&sortOrder=descending&max_results=8",
                        timeout=FETCH_TIMEOUT + 4, follow_redirects=True).text
    except Exception:
        return []
    out, since = [], (dt.date.today() - dt.timedelta(days=days)).isoformat()
    for e in re.findall(r"<entry>(.*?)</entry>", xml, flags=re.S):
        pub = (re.search(r"<published>(.*?)</published>", e) or [None, ""])[1][:10]
        if pub < since:
            continue
        title = re.sub(r"\s+", " ", (re.search(r"<title>(.*?)</title>", e, flags=re.S) or [None, ""])[1]).strip()
        aid = (re.search(r"<id>(.*?)</id>", e) or [None, ""])[1].strip()
        summ = re.sub(r"\s+", " ", (re.search(r"<summary>(.*?)</summary>", e, flags=re.S) or [None, ""])[1]).strip()
        out.append({"title": title, "date": pub, "url": aid, "abstract": summ[:400]})
    return out


# --- what the reader returns, per goal -------------------------------------------------------------

class HiringRead(BaseModel):
    """Only what the pages or snippets STATE. Nothing invented, no date unless written."""
    opening: str | None = Field(None, description="Quoted open-position note (postdoc, research scientist, research associate, engineer), else null")
    opening_role: str | None = Field(None, description="postdoc | research scientist | research associate | engineer | phd | other")
    opening_date: str | None = Field(None, description="ISO date the note was posted, only if written")
    closing_date: str | None = Field(None, description="ISO application deadline, only if written")
    hiring_phrase: str | None = Field(None, description="A 'we are hiring' style line from a lab page, quoted, else null")
    source_url: str | None = Field(None, description="The URL the opening or phrase came from")


class StudentRead(BaseModel):
    note: str | None = Field(None, description="Quoted guidance for prospective students, else null")
    taking: str = Field("unknown", description="'yes' if they say they are taking students, 'no' if they say they are not, else 'unknown'")
    how_to_apply: str | None = Field(None, description="What they ask prospective students to send or do, in their words")
    deadline: str | None = Field(None, description="ISO application deadline named on the pages, only if written")
    people_listed: int | None = Field(None, description="People counted on a lab/people page, if one was read")
    source_url: str | None = None


class ThreadRead(BaseModel):
    talk: str | None = Field(None, description="Title or description of an upcoming talk, keynote, seminar or workshop appearance, else null")
    talk_date: str | None = Field(None, description="ISO date, only if written")
    talk_venue: str | None = None
    talk_city: str | None = None
    organising: str | None = Field(None, description="A workshop, special issue or programme committee they run or sit on, quoted, else null")
    organising_date: str | None = Field(None, description="ISO date of that event or deadline, only if written")
    source_url: str | None = None


SCHEMAS = {"job": HiringRead, "supervisor": StudentRead, "collaboration": ThreadRead}

SITE = {
    "job": (("join", "positions", "opportunities", "openings", "jobs", "vacancies"), ("postdoc", "position", "hiring", "opening", "vacanc", "apply", "recruit")),
    "supervisor": (("prospective-students", "prospective", "students", "join", "apply", "faq", "people", "team"), ("prospective", "phd", "graduate", "apply", "student", "msc", "master")),
    "collaboration": (("news", "talks", "events", "publications"), ("talk", "keynote", "workshop", "seminar", "invited", "preprint", "arxiv", "call for papers")),
}

YEAR = dt.date.today().year


def queries(goal: str, name: str, inst: str | None, domain: str | None) -> list[str]:
    """Two SHORT queries (the gate is one per second across the run): DuckDuckGo's HTML endpoint returns nothing for long OR/site: chains or quoted hyphenated
    names, and answers plain queries in under a second. site:linkedin.com returns nothing; x.com and bsky.app do."""
    n = f'"{name}"'   # quoted for Bing and Brave; the DuckDuckGo lane strips the quotes itself
    if goal == "job":
        return [f"{n} hiring postdoc", f"{n} site:x.com OR site:bsky.app hiring"]
    if goal == "supervisor":
        return [f"{n} prospective students", f"{n} site:x.com OR site:bsky.app PhD students"]
    return [f"{n} keynote OR talk {YEAR}", f"{n} workshop organizer {YEAR}"]


SNIPPET_WORDS = {
    "job": ("postdoc", "post-doc", "hiring", "recruit", "position", "vacanc", "fellow", "opening", "join"),
    "supervisor": ("prospective", "phd", "student", "recruit", "position", "apply", "deadline"),
    "collaboration": ("keynote", "talk", "workshop", "seminar", "special issue", "call for papers", "committee", "organiz", "organis"),
}


class Hit(_BM):
    url: str
    title: str = ""
    snippet: str = Field("", description="The exact sentence from the page, quoted")
    date: str | None = Field(None, description="ISO date the page states for it, else null")


class Hits(_BM):
    results: list[Hit]


EXA_ASK = {
    "job": "pages or posts from the last 18 months where {who} or their group announce an open postdoc, research scientist or research staff position, or say they are hiring",
    "supervisor": "pages where {who} say whether they are taking PhD or graduate students, how to apply, or announce a PhD position, from the last 18 months",
    "collaboration": "announcements of an upcoming talk, keynote, seminar or workshop by {who}, or a workshop, special issue or committee they organise, dated this year or next",
}


def exa_search(goal: str, name: str, inst: str | None) -> list[dict]:
    """The engine that is not address-bound: OpenRouter's Exa web plugin (graph.WEB), one model call returning the pages
    with the quoted sentence. About $0.02 and 6 s per person; used when the engine lanes come back empty, which on
    2026-12-06 was every time (this address flagged by all of them, datacenter addresses decoyed)."""
    who = f"{name} ({inst})" if inst else name
    try:
        r = _call(f"Find {EXA_ASK[goal].format(who=who)}. Return up to 5 results with the exact quoted sentence and the page's date when stated. "
                  f"Only pages that actually say this about this person; otherwise return an empty list.", Hits, web=True, main=True)   # main: the web plugin lives on OpenRouter, not the local 4B
    except Exception as ex:
        print(f"exa search failed for {name}: {ex}", file=sys.stderr)
        return []
    return [{"url": h.url, "title": h.title, "snippet": h.snippet, "date": h.date} for h in r.results if h.url]


def search(goal: str, name: str, inst: str | None, domain: str | None) -> list[dict]:
    """Search results whose title or snippet names the person AND a goal word. Snippet-only evidence stays
    marked as such downstream (inferred)."""
    last = name.split()[-1].lower()
    hits = []
    for res in _pool.map(ddg, queries(goal, name, inst, domain)):
        for r in res:
            text = f"{r['title']} {r['snippet']}".lower()
            if last not in text or not any(w in text for w in SNIPPET_WORDS[goal]):
                continue
            # Someone announcing they joined, were hired or graduated is news about a filled place, not an open one.
            if re.search(r"(joined|joining|to join|accepted (a|an|the) (position|offer)|started (my|a) (new )?(position|postdoc|phd)|defended|graduated)", text) \
                    and not re.search(r"(hiring|vacanc|recruit|apply|opening|open position|looking for)", text):
                continue
            hits.append(r)
    if len(hits) < 2:
        hits += exa_search(goal, name, inst)
    return hits[:6]


def plan(goal: str, person: dict) -> dict:
    """All fetches for one person, together. person: name, institution, homepage, topics."""
    name, inst, home = person["name"], person.get("institution"), person.get("homepage")
    suffixes, words = SITE[goal]
    domain = domain_of(home)
    jobs = {"pages": _pool.submit(site_pages, home, suffixes, words), "hits": _pool.submit(search, goal, name, inst, domain)}
    if goal in ("job", "supervisor"):
        parts = name.split()
        jobs["nih"] = _pool.submit(lambda: [g for g in nih_grants(parts[-1], parts[0], YEAR - 1) if same_org(g["org"], inst)])
        jobs["nsf"] = _pool.submit(lambda: [g for g in nsf_grants(name, YEAR - 1) if same_org(g["org"], inst)])
    # ponytail: arXiv's API was unreachable (15 s, no answer) on 2026-12-06; OpenAlex's 90-day works already carry
    # preprints (prospect.openalex_signals). Re-enable here when export.arxiv.org answers in under 3 s again.
    out = {}
    for k, f in jobs.items():
        try:
            out[k] = f.result(timeout=30)
        except Exception as ex:
            print(f"{k} failed for {name}: {ex}", file=sys.stderr)
            out[k] = []
    return out


def read(goal: str, person: dict, found: dict, remote: bool = True):
    """ONE model call on what passed the filters. Returns the goal's schema instance, or None when nothing to read."""
    pages, hits = found.get("pages") or [], found.get("hits") or []
    if not pages and not hits:
        return None
    body, used = [], 0
    for p in pages:
        t = f"[{p['url']}]\n{p['text']}"
        body.append(t); used += len(t)
        if used > READ_CHARS:
            break
    for h in hits:
        body.append(f"[search result: {h['url']}]\n{h['title']} — {h['snippet']}")
    ask = {"job": ("Is this person hiring a postdoc or research staff? An opening is ONLY a position this person or their group announces "
                   "as open to applicants now (vacancy, we are hiring, apply by). Someone joining the group, a past hire, or a whole "
                   "institution's recruiting banner is NOT an opening for this person. hiring_phrase is ONLY from their own lab or group page."),
           "supervisor": ("Is this person taking graduate students, and how does one apply? taking='yes' ONLY if they say they are recruiting or "
                          "welcome applications; 'no' ONLY if they say they are not taking students."),
           "collaboration": ("What upcoming talk, workshop or organising role does this person have? Only events in the future or undated; "
                             "a talk whose date is in the past is not upcoming.")}[goal]
    prompt = (f"Pages and search results about {person['name']} ({person.get('institution') or 'institution unknown'}).\n\n{ask} "
              f"Quote the exact words. Dates ISO and only if written. source_url is the bracketed URL the evidence came from.\n\n" + "\n\n".join(body)[:READ_CHARS + 2000])
    return _call(prompt, SCHEMAS[goal], main=remote)


if __name__ == "__main__":
    goal, name, inst, home = sys.argv[1], sys.argv[2], sys.argv[3], (sys.argv[4] if len(sys.argv) > 4 else None)
    t0 = time.monotonic()
    found = plan(goal, {"name": name, "institution": inst, "homepage": home})
    print(f"fetched in {time.monotonic() - t0:.1f}s:", {k: len(v) for k, v in found.items()})
    for k in ("nih", "nsf", "arxiv"):
        for g in found.get(k) or []:
            print(" ", k, g.get("start") or g.get("date"), (g.get("title") or "")[:80])
    for h in found.get("hits") or []:
        print("  hit", h["url"][:70], "|", h["snippet"][:90])
    r = read(goal, {"name": name, "institution": inst}, found)
    print(f"read in {time.monotonic() - t0:.1f}s:", r.model_dump() if r else None)
