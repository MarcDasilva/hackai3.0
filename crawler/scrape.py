"""Web stage: opens the personal and lab sites each crawled researcher lists on ORCID, follows its people links, and has
the local model read what OpenAlex does not hold (title, lab, lab members, whether they recruit).

Run on the desktop, next to LM Studio:
    python scrape.py --limit 200          # the first 200 expanded researchers not yet scraped
    python scrape.py --workers 12
    python scrape.py --directory https://cs.uwaterloo.ca/about/people/group/41   # one department listing

Writes data/state/pages.jsonl (one line per researcher), data/state/web_edges.jsonl (lab members
matched to a known co-author) and data/state/directory.jsonl. Worker logs share data/logs with the
crawler, so the wall page shows them.
"""
import argparse, asyncio, json, re, sys, time, unicodedata, urllib.parse, urllib.robotparser
from html.parser import HTMLParser

import httpx

from crawl import read_jsonl, read_lines
from openalex import DATA

# The scraper says what it is on every university request, and obeys robots.txt (allowed() below).
UA = {"User-Agent": "ProspectResearchBot/0.1 (student research project; obeys robots.txt)"}
LM_URL, LM_MODEL = "http://127.0.0.1:41234/v1", "qwen/qwen3.5-4b"
SKIP_HOSTS = re.compile(r"wikipedia|linkedin|researchgate|scholar\.google|semanticscholar|openalex|orcid\.org|"
                        r"facebook|twitter|x\.com|youtube|instagram|academia\.edu|ratemyprofessors|amazon|loop\.frontiersin|"
                        r"sciprofiles|scopus|webofscience|ieee\.org|acm\.org|springer|elsevier|sciencedirect|nature\.com|wiley|mdpi|arxiv|pubmed|ncbi")
ACADEMIC = re.compile(r"\.edu(\.[a-z]{2})?$|\.ac\.[a-z]{2}$|\.edu$|(^|\.)u[a-z]+\.ca$|univ|\.cas\.cn$|iit[a-z]*\.ac\.in$")
PEOPLE_LINK = re.compile(r"\b(people|members?|team|group|lab|personnel|alumni)\b", re.I)   # NOT "students": that matches admissions pages
PAGE_CHARS = 3500   # per page, so three pages fit the 4B model's window

SCHEMA = {"type": "object", "required": ["is_their_page", "title", "lab_name", "members", "recruiting"], "properties": {
    "is_their_page": {"type": "boolean"},
    "title": {"type": "string"}, "department": {"type": "string"}, "lab_name": {"type": "string"},
    "research_summary": {"type": "string"},
    "members": {"type": "array", "items": {"type": "object", "required": ["name", "role"], "properties": {
        "name": {"type": "string"}, "role": {"type": "string"}}}},
    "recruiting": {"type": "string", "enum": ["yes", "no", "unknown"]},
    "recruiting_evidence": {"type": "string", "description": "the exact sentence copied from the page"}}}
PEOPLE_SCHEMA = {"type": "object", "required": ["people"], "properties": {"people": {"type": "array", "items": {
    "type": "object", "required": ["name", "role"], "properties": {"name": {"type": "string"}, "role": {"type": "string"}}}}}}


class Page(HTMLParser):
    """Visible text plus every link with its anchor text."""
    SKIP = {"script", "style", "noscript", "svg"}

    def __init__(self):
        super().__init__()
        self.parts, self.links, self.skip, self.href = [], [], 0, None

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif tag == "a":
            self.href = [dict(attrs).get("href") or "", ""]

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        elif tag == "a" and self.href:
            self.links.append(tuple(self.href)); self.href = None

    def handle_data(self, data):
        if not self.skip and data.strip():
            self.parts.append(data.strip())
            if self.href:
                self.href[1] += data.strip() + " "


def norm(name):
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z ]", " ", s).split()


def same_person(a, b):
    """Same last name, and first names equal or one is the other's initial. ponytail: no nickname or
    name-order handling (Chinese names written family-first will miss); add a matcher if that matters."""
    a, b = norm(a), norm(b)
    return bool(a and b and a[-1] == b[-1] and (a[0] == b[0] or (min(len(a[0]), len(b[0])) == 1 and a[0][0] == b[0][0])))


def pick_urls(urls, institution, n=2):
    """Academic hosts first, the researcher's own institution before those; aggregators never."""
    words = [w for w in norm(institution or "") if len(w) > 3 and w not in ("university", "institute", "college", "school")]
    def score(u):
        host = urllib.parse.urlparse(u).netloc.lower()
        return (any(w in host for w in words), bool(ACADEMIC.search(host)))
    ok = [u for u in urls if not SKIP_HOSTS.search(urllib.parse.urlparse(u).netloc.lower())]
    return sorted(ok, key=score, reverse=True)[:n]


def people_links(base, links, n=2):
    """Same-site links whose text or path says 'people'/'lab'/'group': the second hop."""
    host, out = urllib.parse.urlparse(base).netloc, []
    for href, text in links:
        url = urllib.parse.urljoin(base, href).split("#")[0]
        if urllib.parse.urlparse(url).netloc == host and url != base and url not in out \
                and PEOPLE_LINK.search(text + " " + urllib.parse.urlparse(url).path.replace("-", " ").replace("/", " ")):
            out.append(url)
    return out[:n]


class Web:
    def __init__(self):
        self.http = httpx.AsyncClient(headers=UA, timeout=12, follow_redirects=True)
        self.robots, self.host_free = {}, {}
        self.llm_gate = asyncio.Semaphore(4)

    async def wait(self, table, key, gap):
        """ONE request per `gap` seconds per key — a burst gets the desktop's address blocked."""
        now = time.monotonic()
        at = max(now, table.get(key, 0.0))
        table[key] = at + gap
        await asyncio.sleep(at - now)

    async def allowed(self, url):
        p = urllib.parse.urlparse(url)
        if p.netloc not in self.robots:
            rp = urllib.robotparser.RobotFileParser()
            try:
                r = await self.http.get(f"{p.scheme}://{p.netloc}/robots.txt")
                rp.parse(r.text.splitlines() if r.status_code == 200 else [])
            except Exception:
                rp.parse([])
            self.robots[p.netloc] = rp
        return self.robots[p.netloc].can_fetch(UA["User-Agent"], url)

    async def get(self, url):
        """(text, links) of an HTML page, or None when robots.txt forbids it or it is not HTML."""
        if not await self.allowed(url):
            return None
        await self.wait(self.host_free, urllib.parse.urlparse(url).netloc, 1.0)
        r = await self.http.get(url)
        if r.status_code != 200 or "html" not in r.headers.get("content-type", ""):
            return None
        p = Page(); p.feed(r.text[:500_000])
        return re.sub(r"\s+", " ", " ".join(p.parts)), p.links

    async def orcid_urls(self, orcid):
        """The websites a researcher lists on their own public ORCID record. Search engines are NOT used:
        DuckDuckGo refuses an honest bot and Bing answers it with unrelated results."""
        if not orcid:
            return []
        await self.wait(self.host_free, "pub.orcid.org", 0.1)
        r = await self.http.get(f"https://pub.orcid.org/v3.0/{orcid.rsplit('/', 1)[-1]}/person", headers={"Accept": "application/json"})
        if r.status_code != 200:
            return []
        return [u["url"]["value"] for u in (r.json().get("researcher-urls") or {}).get("researcher-url") or [] if (u.get("url") or {}).get("value", "").startswith("http")]

    async def ask(self, prompt, schema):
        body = {"model": LM_MODEL, "temperature": 0.1, "max_tokens": 1500, "messages": [{"role": "user", "content": prompt}],
                "response_format": {"type": "json_schema", "json_schema": {"name": "out", "schema": schema}}}
        async with self.llm_gate:
            r = await self.http.post(LM_URL + "/chat/completions", json=body, timeout=300)
        r.raise_for_status()
        m = r.json()["choices"][0]["message"]
        # With response_format this model sometimes leaves content EMPTY and writes into reasoning_content.
        return json.loads(re.sub(r"^```(?:json)?|```$", "", (m.get("content") or m.get("reasoning_content") or "").strip(), flags=re.M))


async def scrape_one(web, person, coauthors, log):
    """One researcher: their listed sites, fetch up to two pages, follow people links, extract, match members."""
    name, inst = person["name"], person["institution"]
    out = {"author_id": person["id"], "name": name, "institution": inst, "pages": [], "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    urls = pick_urls(await web.orcid_urls(person.get("orcid")), inst)
    log(f"  ORCID record: {len(urls)} own pages listed")
    last, texts, seen = norm(name)[-1:], [], set()
    for url in urls:
        try:
            got = await web.get(url)
        except httpx.HTTPError as ex:
            log(f"  GET failed {urllib.parse.urlparse(url).netloc}: {type(ex).__name__}"); continue
        if not got or not (last and last[0] in " ".join(norm(got[0]))):
            log(f"  skip {urllib.parse.urlparse(url).netloc} (blocked, not HTML, or not about them)"); continue
        log(f"  GET {url[:70]} ({len(got[0]):,} chars, {len(got[1])} links)")
        texts.append((url, got[0])); seen.add(url)
        for hop in people_links(url, got[1]):
            if hop in seen or len(texts) >= 3:
                continue
            seen.add(hop)
            try:
                sub = await web.get(hop)
            except httpx.HTTPError:
                continue
            if sub:
                log(f"  follow {urllib.parse.urlparse(hop).path[:60]} ({len(sub[0]):,} chars)")
                texts.append((hop, sub[0]))
        if len(texts) >= 3:
            break
    out["pages"] = [u for u, _ in texts]
    if not texts:
        return out, []
    prompt = (f"These web pages may be about the researcher {name} ({inst}). Report ONLY what the pages state. "
              "members = people in THEIR lab or group (students, postdocs, staff) with each role; empty if none are listed. "
              "recruiting = whether they say they are taking students or hiring. Empty string for anything not stated.\n\n"
              + "\n\n".join(f"[{u}]\n{t[:PAGE_CHARS]}" for u, t in texts))
    try:
        got = await web.ask(prompt, SCHEMA)
    except Exception as ex:
        log(f"  model failed: {type(ex).__name__}"); out["error"] = str(ex)[:200]
        return out, []
    if not got.get("is_their_page"):
        log("  model: not their page"); out["rejected"] = True
        return out, []
    out.update({k: got.get(k) for k in SCHEMA["properties"] if k != "is_their_page"})
    # A "yes" with no sentence from the page behind it is the model guessing — it would send students to a closed lab.
    quote = re.sub(r"\s+", " ", out.get("recruiting_evidence") or "").strip().lower()
    if out.get("recruiting") != "unknown" and not (len(quote) > 15 and any(quote[:60] in t.lower() for _, t in texts)):
        out["recruiting"], out["recruiting_evidence"] = "unknown", ""
    out["members"] = [m for m in out["members"] or [] if any(norm(m["name"])[-1:] and norm(m["name"])[-1] in t.lower() for _, t in texts)]
    edges = []
    for m in out["members"] or []:
        hit = next((bid for bname, bid in coauthors if same_person(m["name"], bname)), None)
        if hit and not same_person(m["name"], name):
            m["author_id"] = hit
            edges.append({"a": person["id"], "b": hit, "type": "lab_member_web", "role": m["role"], "source": out["pages"][0]})
    log(f"  model: {out.get('lab_name') or 'no lab named'}, {len(out['members'] or [])} members, {len(edges)} matched, recruiting {out.get('recruiting')}")
    return out, edges


def load_people(limit):
    done = {r["author_id"] for r in read_jsonl(DATA / "state" / "pages.jsonl")}
    people = []
    for aid in dict.fromkeys(read_lines(DATA / "state" / "done.txt")):
        if aid in done or len(people) >= limit:
            continue
        try:
            a = json.loads((DATA / "authors" / f"{aid}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        inst = (a.get("last_known_institutions") or [{}])[0].get("display_name") or ""
        people.append({"id": aid, "name": a.get("display_name") or "", "institution": inst, "orcid": a.get("orcid")})
    return people


def load_coauthors(ids):
    """{author: [(co-author name, id)]} — the names a scraped lab member can be matched against."""
    co = {a: [] for a in ids}
    for e in read_jsonl(DATA / "state" / "edges.jsonl"):
        if e.get("type") == "coauthor" and e.get("a") in co and e.get("b_name"):
            co[e["a"]].append((e["b_name"], e["b"]))
    return co


async def run(people, workers):
    web, queue = Web(), asyncio.Queue()
    for p in people:
        queue.put_nowait(p)
    co = load_coauthors({p["id"] for p in people})
    pages = open(DATA / "state" / "pages.jsonl", "a", encoding="utf-8")
    edges = open(DATA / "state" / "web_edges.jsonl", "a", encoding="utf-8")
    stats = {"done": 0, "found": 0, "members": 0, "matched": 0}

    async def worker(n):
        with open(DATA / "logs" / f"worker-{n}.log", "a", encoding="utf-8") as lf:
            def log(msg):
                lf.write(f"{time.strftime('%H:%M:%S')} {msg}\n"); lf.flush()
            while not queue.empty():
                p = queue.get_nowait()
                log(f"scraping {p['id']} {p['name']} ({p['institution'] or 'no institution'})")
                try:
                    rec, es = await scrape_one(web, p, co.get(p["id"], []), log)
                except Exception as ex:   # one bad site must not end the worker; the researcher is retried next run
                    log(f"  failed: {type(ex).__name__} {ex}"); continue
                pages.write(json.dumps(rec, ensure_ascii=False) + "\n"); pages.flush()
                for e in es:
                    edges.write(json.dumps(e, ensure_ascii=False) + "\n")
                edges.flush()
                stats["done"] += 1; stats["found"] += bool(rec.get("title") or rec.get("lab_name") or rec.get("members"))
                stats["members"] += len(rec.get("members") or []); stats["matched"] += len(es)
                if stats["done"] % 10 == 0:
                    print(f"{time.strftime('%H:%M:%S')} {stats}", flush=True)

    await asyncio.gather(*(worker(i + 1) for i in range(workers)))
    print("finished", stats, flush=True)


async def directory(url):
    """One department listing: every person on it and on the listing pages it links to."""
    web, rows = Web(), []
    first = await web.get(url)
    if not first:
        return print("could not read", url, "(robots.txt forbids it, or it is not HTML)")
    todo = [(url, first)]
    for hop in people_links(url, first[1], n=4):
        got = await web.get(hop)
        if got:
            todo.append((hop, got))
    with open(DATA / "state" / "directory.jsonl", "a", encoding="utf-8") as f:
        for u, (text, _) in todo:
            for i in range(0, min(len(text), 5 * PAGE_CHARS), PAGE_CHARS):   # ponytail: first 5 chunks of a page; raise for huge listings
                try:
                    got = await web.ask("List every person named on this university page with their role or title. Only names that appear.\n\n" + text[i:i + PAGE_CHARS], PEOPLE_SCHEMA)
                except Exception:
                    continue
                for p in got.get("people") or []:
                    if p["name"].lower() in text.lower():   # the model may NOT add people the page does not name
                        rows.append(p); f.write(json.dumps({**p, "source": u}, ensure_ascii=False) + "\n")
            print(f"{u}: {len(rows)} people so far", flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=100)
    ap.add_argument("--workers", type=int, default=10)
    ap.add_argument("--directory")
    a = ap.parse_args()
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")
    asyncio.run(directory(a.directory) if a.directory else run(load_people(a.limit), a.workers))
