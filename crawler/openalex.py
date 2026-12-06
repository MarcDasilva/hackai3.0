"""OpenAlex API client: one shared rate limiter, retries with backoff, cursor paging.

    python openalex.py resolve "Name" "University"    # print candidate author IDs for seeds.txt
"""
import asyncio, os, random, sys, time
from pathlib import Path

import httpx, yaml

BASE = "https://api.openalex.org"
DATA = Path(os.environ.get("CRAWL_DATA", "data"))
# publication_date is not in the spec's list — the as-of filter in the post-pass needs it.
WORK_FIELDS = ("id,doi,display_name,publication_year,publication_date,type,cited_by_count,authorships,"
               "primary_topic,topics,abstract_inverted_index,primary_location")


class Halt(Exception):
    """The WHOLE crawl must stop (daily budget spent, key missing or rejected). Treating it as one
    researcher's failure burns max_attempts on everyone in the queue — crawl.py stops instead."""


def load_config(path="config.yaml"):
    with open(path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    cfg["openalex_api_key"] = os.environ.get("OPENALEX_API_KEY") or cfg.get("openalex_api_key") or ""
    return cfg


def short(x):
    """'https://openalex.org/A123' -> 'A123'."""
    return x.rsplit("/", 1)[-1] if x else None


class Client:
    def __init__(self, cfg, transport=None):
        self.mailto = cfg.get("openalex_email") or ""
        # Several keys, comma-separated: when one key's daily budget is spent the next takes over.
        self.keys = [k.strip() for k in (cfg.get("openalex_api_key") or "").split(",") if k.strip()]
        key = self.keys[0] if self.keys else ""
        # The key goes in a HEADER, never the query string — httpx puts the full URL in every
        # error message, and those are written to failed.jsonl and the worker logs.
        self.http = httpx.AsyncClient(base_url=BASE, timeout=30, transport=transport,
                                      headers={"Authorization": f"Bearer {key}"} if key else {})
        self.interval = 1 / (cfg.get("requests_per_second") or 5)
        self.next_slot = 0.0
        self.lock = asyncio.Lock()
        self.backoff = 1.0  # tests set 0
        self.requests = 0
        self.noted = 0.0  # when the last "pacing" notice was printed

    async def _slot(self):
        """ONE limiter for all workers — each caller reserves the next free send time."""
        async with self.lock:
            now = time.monotonic()
            wait = self.next_slot - now
            self.next_slot = max(now, self.next_slot) + self.interval
        if wait > 0:
            await asyncio.sleep(wait)

    async def get(self, path, **params):
        if self.mailto:
            params["mailto"] = self.mailto
        attempt = limited = 0
        while True:
            await self._slot()
            self.requests += 1
            retry_after = None
            used = self.keys[0] if self.keys else None
            try:
                r = await self.http.get(path, params=params)
            except httpx.TransportError:
                if attempt == 5:  # first try + 5 retries
                    raise
                attempt += 1
            else:
                if r.status_code in (401, 403) and used != (self.keys[0] if self.keys else None):
                    continue  # another worker already dropped this rejected key
                if r.status_code in (401, 403) and len(self.keys) > 1:
                    # ONE revoked key in the list must not end the crawl while the others still work.
                    self.keys.pop(0)
                    self.http.headers["Authorization"] = f"Bearer {self.keys[0]}"
                    print(f"OpenAlex rejected one key ({r.status_code}); {len(self.keys)} key(s) left, carrying on.")
                    continue
                if r.status_code in (401, 403):
                    raise Halt(f"OpenAlex refused the request ({r.status_code}): {r.text[:300]}")
                if r.status_code != 429 and r.status_code < 500:
                    r.raise_for_status()
                    return r.json()
                retry_after = r.headers.get("Retry-After")
                if r.status_code == 429:
                    # The remaining-budget HEADER decides, never the wording of the body. A new key is
                    # paced ($0.10 per 5 minutes) with a 429 that also talks about the daily budget —
                    # reading the text stopped the whole crawl with 80% of the day's budget unspent.
                    left = r.headers.get("X-RateLimit-Remaining-USD")
                    try:
                        spent = float(left) < 0.001  # less than one affiliation search
                    except (TypeError, ValueError):
                        spent = "daily_budget" in r.text
                    # Free keys used by ONE client share a budget: the header still shows money on this
                    # key while OpenAlex says to come back in hours. Waiting that out hung the crawl.
                    if retry_after and retry_after.isdigit() and int(retry_after) > 600:
                        spent = True
                    if spent and used != (self.keys[0] if self.keys else None):
                        continue  # another worker already moved on to the next key
                    if spent and len(self.keys) > 1:
                        # Many workers see the SAME key run dry at once — only the first may drop it,
                        # or one empty key would discard every key after it.
                        self.keys.pop(0)
                        self.http.headers["Authorization"] = f"Bearer {self.keys[0]}"
                        print(f"Daily budget spent on one key; {len(self.keys)} key(s) left, carrying on.")
                        continue
                    if spent:
                        raise Halt("OpenAlex daily budget is spent; it resets at midnight UTC. "
                                   "Run crawl.py again then to resume.")
                    # Pacing is not a failure: wait it out without using up the retries.
                    limited += 1
                    delay = float(retry_after) if retry_after and retry_after.isdigit() else min(60, 2 ** limited)
                    if delay >= 5 and time.monotonic() - self.noted > 30:
                        self.noted = time.monotonic()
                        print(f"OpenAlex is pacing requests, waiting {delay:.0f}s: {r.text[:160]}")
                    await asyncio.sleep(self.backoff * (delay + random.random()))
                    continue
                if attempt == 5:
                    r.raise_for_status()
                attempt += 1
            delay = float(retry_after) if retry_after and retry_after.isdigit() else min(60, 2 ** attempt)
            await asyncio.sleep(self.backoff * (delay + random.random()))

    async def author(self, author_id):
        return await self.get(f"/authors/{author_id}")

    async def pages(self, max_pages=None, **params):
        cursor, n = "*", 0
        while cursor and (max_pages is None or n < max_pages):
            d = await self.get("/works", per_page=100, cursor=cursor, **params)
            for w in d["results"]:
                yield w
            cursor = d["meta"].get("next_cursor") if d["results"] else None
            n += 1

    def works(self, author_id, min_year, max_pages=None):
        # Newest first — with a page cap the papers kept are the RECENT ones, which profiles and the
        # lab inference depend on.
        return self.pages(max_pages, select=WORK_FIELDS, sort="publication_date:desc",
                          filter=f"authorships.author.id:{author_id},from_publication_date:{min_year}-01-01")

    def department_works(self, institution_id, department, since, max_pages):
        return self.pages(max_pages, select="id,publication_year,authorships",
                          filter=f"authorships.institutions.id:{institution_id},"
                                 f'raw_affiliation_strings.search:"{department}",from_publication_date:{since}')


async def resolve(name, university):
    c = Client(load_config())
    inst = (await c.get("/institutions", search=university, per_page=1))["results"]
    params = {"search": name, "per_page": 10}
    if inst:
        params["filter"] = f"last_known_institutions.id:{short(inst[0]['id'])}"
    for a in (await c.get("/authors", **params))["results"]:
        where = ", ".join(i["display_name"] for i in a.get("last_known_institutions") or [])
        print(f"{short(a['id'])}\t{a['display_name']}\t{a.get('works_count')} works\t{where}")
    await c.http.aclose()


if __name__ == "__main__":
    if len(sys.argv) != 4 or sys.argv[1] != "resolve":
        sys.exit(__doc__)
    asyncio.run(resolve(sys.argv[2], sys.argv[3]))
