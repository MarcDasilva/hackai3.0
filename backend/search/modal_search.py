"""Search fetches from Modal: every container has its own egress address, so the goal search is not rate limited
or decoyed the way this laptop's address is (DuckDuckGo anomaly page, Bing first-word-only results, Google captcha
on 2026-12-06). The endpoint fetches ONE search results page with browser headers and returns the HTML; the parsing
stays in pipeline/goal_plans.py so one parser serves the local and the Modal lanes.

  cd backend && uv run modal deploy -m search.modal_search
  curl "$URL?engine=ddg&q=Nathan+Kallus+postdoc"          # {"status": 200, "html": "..."}

Containers scale with concurrent requests (each one a different address); a container serves a few requests at a
time, each engine at most one per second per container, which is the same gate the local lanes keep.
"""
import time

import modal

app = modal.App("prospect-search", image=modal.Image.debian_slim(python_version="3.12").pip_install("httpx[http2]", "fastapi[standard]"))

# A real browser on a clean address: plain HTTP gets decoy pages from Bing everywhere, and this laptop's address is
# flagged by every engine, but headless Chromium in a Modal container is a person on a new address as far as they can tell.
browser_image = (modal.Image.debian_slim(python_version="3.12").pip_install("playwright==1.49.1", "fastapi[standard]")
                 .run_commands("playwright install --with-deps chromium"))
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
BING_JS = """() => [...document.querySelectorAll('li.b_algo')].slice(0, 8).map(e => ({
    url: e.querySelector('h2 a')?.href, title: e.querySelector('h2')?.innerText || '',
    snippet: (e.querySelector('.b_caption p') || e.querySelector('p'))?.innerText || '' }))"""
DDG_JS = """() => [...document.querySelectorAll('div.result')].slice(0, 8).map(e => ({
    url: e.querySelector('a.result__a')?.href, title: e.querySelector('a.result__a')?.innerText || '',
    snippet: e.querySelector('.result__snippet')?.innerText || '' }))"""
BRAVE_JS = """() => [...document.querySelectorAll('[data-type="web"]')].slice(0, 8).map(e => { const a = e.querySelector('a[href^="http"]');
    return { url: a?.href, title: e.querySelector('.title')?.innerText || '', snippet: e.querySelector('.generic-snippet, .snippet-description')?.innerText || '' } })"""
PAGES = {"bing": ("https://www.bing.com/search?q={q}&setlang=en", BING_JS, "li.b_algo"),
         "ddg": ("https://html.duckduckgo.com/html/?q={q}", DDG_JS, "div.result"),
         "brave": ("https://search.brave.com/search?q={q}&source=web", BRAVE_JS, "[data-type=web]")}


def _decode_bing(u: str) -> str:
    import base64
    from urllib.parse import parse_qs, urlparse
    try:
        a = parse_qs(urlparse(u).query).get("u", [""])[0]
        if a.startswith("a1"):
            return base64.urlsafe_b64decode(a[2:] + "=" * (-len(a) % 4)).decode("utf-8", "ignore")
    except Exception:
        pass
    return u


@app.cls(image=browser_image, max_containers=10, scaledown_window=300)
@modal.concurrent(max_inputs=3)
class Browser:
    """Async Playwright: the sync API deadlocks inside the ASGI event loop that serves the endpoint (the first
    deployment hung for 150 s per request). The browser is launched once per container, on first use."""
    browser = None

    async def _ctx(self):
        if self.browser is None:
            from playwright.async_api import async_playwright
            self.pw = await async_playwright().start()
            self.browser = await self.pw.chromium.launch(headless=True, args=["--disable-blink-features=AutomationControlled"])
        return await self.browser.new_context(locale="en-US", user_agent=UA)

    @modal.exit()
    async def stop(self):
        if self.browser is not None:
            await self.browser.close()
            await self.pw.stop()

    @modal.fastapi_endpoint(method="GET")
    async def browse(self, engine: str = "bing", q: str = "") -> dict:
        from urllib.parse import quote
        if engine not in PAGES or not q:
            return {"status": 400, "results": []}
        url, js, sel = PAGES[engine]
        ctx = await self._ctx()
        page = await ctx.new_page()
        try:
            await page.goto(url.format(q=quote(q.replace('"', "") if engine == "ddg" else q)), wait_until="domcontentloaded", timeout=20000)
            try:
                await page.wait_for_selector(sel, timeout=4000)
            except Exception:
                pass
            html = await page.content()
            if "anomaly" in html[:5000] or "unusual traffic" in html or "Too Many Requests" in html:
                return {"status": 429, "results": []}
            rows = await page.evaluate(js)
            if engine == "bing":
                rows = [{**r, "url": _decode_bing(r.get("url") or "")} for r in rows]
            return {"status": 200, "results": [r for r in rows if r.get("url")]}
        except Exception as ex:
            return {"status": 0, "results": [], "error": str(ex)[:200]}
        finally:
            await page.close()
            await ctx.close()


ENGINES = {
    "ddg": ("https://html.duckduckgo.com/html/", lambda q: {"q": q}),
    "ddg_lite": ("https://lite.duckduckgo.com/lite/", lambda q: {"q": q}),
    "bing": ("https://www.bing.com/search", lambda q: {"q": q, "setlang": "en"}),
    "bing_rss": ("https://www.bing.com/search", lambda q: {"q": q, "format": "rss"}),
    "brave": ("https://search.brave.com/search", lambda q: {"q": q, "source": "web"}),
}
BROWSER = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
           "Accept-Language": "en-US,en;q=0.9", "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"}
_last: dict[str, float] = {}


@app.function(max_containers=20, scaledown_window=120)
@modal.concurrent(max_inputs=4)
@modal.fastapi_endpoint(method="GET")
def search(engine: str = "ddg", q: str = "") -> dict:
    import httpx
    if engine not in ENGINES or not q:
        return {"status": 400, "html": ""}
    # One request per second per engine from this container: the gate the engines tolerate.
    wait = 1.0 - (time.monotonic() - _last.get(engine, 0.0))
    if wait > 0:
        time.sleep(wait)
    _last[engine] = time.monotonic()
    url, params = ENGINES[engine]
    try:
        with httpx.Client(headers=BROWSER, timeout=15, follow_redirects=True) as c:
            r = c.get(url, params=params(q))
        return {"status": r.status_code, "html": r.text[:400_000]}
    except Exception as ex:
        return {"status": 0, "html": "", "error": str(ex)[:200]}
