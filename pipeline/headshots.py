"""Researcher headshots for the face gallery, scraped by the link-making run (connect.py).

For a candidate the pipeline has just linked, read the pages graph.py already found (homepage, then
source_urls), pick the images that look like a portrait, embed them with the face model on Modal and
keep every image with exactly ONE clear face as a researcher_faces row. The user's group photos are
then matched against these rows (backend/faces/web.py), and a match becomes a user -> researcher link
whose strength is the match's cosine similarity.

The model is the deployed Modal app `prospect-faces` (backend/faces/modal_faces.py). Reaching it needs a
Modal login in the workspace that deployed it:
    cd backend && uv run modal token new            # pick that workspace, not a personal one
    uv run modal profile list; uv run modal profile activate <workspace>
Without it this step prints one hint and skips; the rest of the run is untouched.
"""
import hashlib
import re
import sys
import time
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlparse

import httpx
from pydantic import BaseModel, Field

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from faces import core  # noqa: E402  thresholds and the one-clear-face rule live with the model

from graph import _sb  # noqa: E402

MODEL_APP, MODEL_CLASS = "prospect-faces", "Faces"
BUCKET = "face-images"   # private; researchers/<author_id>/<sha>.<ext> here, users/<uid>/self.<ext> from faces/web.py
PAGES = 3          # pages read per researcher: homepage first, then source_urls
IMAGES = 4         # images tried per researcher, best guess first; the FIRST the model accepts is kept
MAX_IMAGE_BYTES = 5 * 1024 * 1024
PORTRAIT_WORDS = ("photo", "portrait", "headshot", "profile", "avatar", "faculty", "people", "staff", "bio", "person", "pic")
SMALL_PAGE = 5     # a page with this few images is tried whole (a personal page with one unnamed pic); busier pages ONLY images named after the person
SKIP_WORDS = ("logo", "icon", "banner", "sprite", "badge", "arrow", "button", "flag", ".svg", ".gif", "data:")

# A real browser's headers: ScienceDirect, Academia.edu and most university directories answer 403 to anything else.
_http = httpx.Client(timeout=20, follow_redirects=True, headers={
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9"})
READER = "https://r.jina.ai/"   # renders a page server-side and returns markdown with image links; the fallback when a site blocks us


class _Images(HTMLParser):
    """og:image / twitter:image first, then every <img> with its attribute text for scoring."""

    def __init__(self):
        super().__init__()
        self.meta: list[str] = []
        self.imgs: list[tuple[str, str]] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "meta" and (a.get("property") or a.get("name")) in ("og:image", "twitter:image") and a.get("content"):
            self.meta.append(a["content"])
        elif tag == "img" and (a.get("src") or a.get("data-src")):
            hints = " ".join(str(v) for k, v in a.items() if k in ("src", "data-src", "alt", "class", "id", "title"))
            # A declared size under 80 px cannot pass the gallery bar (core.GALLERY_MIN_FACE_PX).
            if any(str(a.get(d) or "").isdigit() and int(a[d]) < 80 for d in ("width", "height")):
                return
            self.imgs.append((a.get("src") or a["data-src"], hints.lower()))


def image_urls(html: str, base: str, name: str) -> list[str]:
    """Likely portrait URLs, best first, at most IMAGES: og:image, then images named after the person, then
    on a page with few images the rest. ponytail: a word heuristic, the model decides; its ceiling is a team
    page where a colleague's single-face photo is named like a portrait — stricter is a second-photo check."""
    p = _Images()
    p.feed(html)
    names = [w for w in name.lower().replace("-", " ").split() if len(w) > 2]
    named, other = [], []
    for src, hints in p.imgs:
        if any(w in hints for w in SKIP_WORDS):
            continue
        if any(n in hints for n in names):
            named.append(src)
        else:
            other.append((0 if any(w in hints for w in PORTRAIT_WORDS) else 1, src))
    cands = p.meta + named + ([s for _, s in sorted(other)] if len(p.imgs) <= SMALL_PAGE else [])
    out, seen = [], set()
    for src in cands:
        url = urljoin(base, src)
        if url not in seen and urlparse(url).scheme in ("http", "https"):
            seen.add(url)
            out.append(url)
    return out[:IMAGES]


# --- external seams (swapped by the test) ------------------------------------------------------

def fetch(url: str) -> bytes:
    r = _http.get(url)
    r.raise_for_status()
    return r.content


def fetch_page(url: str) -> str:
    """The page's HTML, or, when the site refuses us, the reader proxy's markdown of it (image links survive)."""
    try:
        return fetch(url).decode("utf-8", "replace")
    except httpx.HTTPStatusError as e:
        if e.response.status_code not in (401, 403, 406, 429, 503):
            raise
        md = fetch(READER + url).decode("utf-8", "replace")
        # Markdown images become <img> tags so image_urls() reads both shapes the same way.
        return re.sub(r"!\[([^\]]*)\]\((\S+?)\)", lambda m: f'<img src="{m.group(2)}" alt="{m.group(1)}">', md)


class Portraits(BaseModel):
    """Direct image URLs of a named person, found on the web."""
    urls: list[str] = Field(default_factory=list, description="Up to four direct URLs of JPEG or PNG photos showing ONLY this person's face; empty if unsure")


def search_portraits(name: str, institution: str | None) -> list[str]:
    """The research stage's web plugin, asked for headshots: for people with no page we can read (connector
    hops from OpenAlex) and for pages that gave nothing. One model call, about a cent."""
    try:
        from graph import _call
        out = _call(f"Find direct image URLs (ending in .jpg, .jpeg or .png where possible) of a portrait or headshot of the "
                    f"researcher {name}, {institution or 'institution unknown'}: their university profile page, lab page, personal "
                    f"site, Google Scholar or Wikipedia photo. Only photos of this one person. Return an empty list if you cannot "
                    f"find one you are confident about.", Portraits, web=True)
        return [u for u in out.urls if urlparse(u).scheme in ("http", "https")][:IMAGES]
    except Exception as e:
        print(f"headshots: {name}: portrait search failed ({type(e).__name__}: {e})", file=sys.stderr)
        return []


_model = None


def embed(data: bytes) -> dict:
    """Faces.embed on Modal: {"width", "height", "faces": [{"bbox", "det_score", "embedding"}]}."""
    global _model
    if _model is None:
        import modal
        _model = modal.Cls.from_name(MODEL_APP, MODEL_CLASS)()
    return _model.embed.remote(data)


def _retry(call, tries: int = 3):
    """Supabase answers 503 for a few seconds under a bulk load; one row lost there is a researcher never matched."""
    for i in range(tries):
        try:
            return call()
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(2 * (i + 1))


def store(rows: list[dict]) -> None:
    _retry(lambda: _store(rows))


def _store(rows: list[dict]) -> None:
    r = _sb().post("/researcher_faces", json=rows, params={"on_conflict": "author_id,image_sha256,model"},
                   headers={"Prefer": "return=minimal,resolution=merge-duplicates"})
    if r.status_code >= 400:
        raise RuntimeError(f"researcher_faces insert {r.status_code}: {r.text[:300]}")


def upload(path: str, data: bytes, mime: str) -> None:
    """Our own copy of the headshot in the private face-images bucket: the source URL rots, the row stays."""
    _retry(lambda: _upload(path, data, mime))


def _upload(path: str, data: bytes, mime: str) -> None:
    import os
    r = _http.post(f"{os.environ['SUPABASE_URL']}/storage/v1/object/{BUCKET}/{path}", content=data,
                   headers={"apikey": os.environ["SUPABASE_SERVICE_KEY"], "Authorization": f"Bearer {os.environ['SUPABASE_SERVICE_KEY']}",
                            "Content-Type": mime, "x-upsert": "true"})
    r.raise_for_status()


# -----------------------------------------------------------------------------------------------

_model_down = False


def have_faces(author_ids: list[str]) -> set[str]:
    """Who already has a gallery row: a run never pays to scrape them again."""
    if not author_ids:
        return set()
    r = _sb().get("/researcher_faces", params={"select": "author_id", "author_id": f"in.({','.join(author_ids)})", "model": f"eq.{core.MODEL}"})
    r.raise_for_status()
    return {x["author_id"] for x in r.json()}


def _try_images(author_id: str, name: str, institution: str | None, urls: list[str], page: str | None) -> dict | None:
    """The FIRST image the model accepts as one clear face, as a researcher_faces row; None if none did."""
    global _model_down
    for url in urls:
        try:
            data = fetch(url)
        except Exception:
            continue
        mime = core.image_mime(data)
        if len(data) > MAX_IMAGE_BYTES or mime is None:
            continue
        try:
            res = embed(data)
        except Exception as e:
            _model_down = True
            print(f"headshots: face model unreachable ({type(e).__name__}: {e}); skipping for this run. "
                  f"From backend/: uv run modal token new, and pick the workspace that deployed {MODEL_APP}.", file=sys.stderr)
            return None
        face = core.pick_gallery_face(res["faces"])
        if face is None:
            continue
        sha = hashlib.sha256(data).hexdigest()
        path = f"researchers/{author_id}/{sha}.{mime.split('/')[1]}"
        try:
            upload(path, data, mime)
        except Exception as e:
            print(f"headshots: {name}: copy not stored ({type(e).__name__})", file=sys.stderr)
            path = None
        return {"author_id": author_id, "name": name, "institution": institution, "embedding": core.to_pgvector(face["embedding"]),
                "image_url": url, "page_url": page, "image_sha256": sha, "storage_path": path,
                "det_score": face["det_score"], "face_px": core.face_px(face), "model": core.MODEL}
    return None


def harvest(author_id: str, name: str, pages: list[str], institution: str | None = None) -> int:
    """Scrape, embed and store ONE headshot for a researcher; returns rows stored (0 or 1). Pages first (the
    homepage, then the sources the research run read), the reader proxy when a site blocks us, and a web search
    for a portrait when the pages gave nothing or there were none (connector hops only have a name). Never
    raises for a bad page or image. A model failure (no Modal login, app not found) disables the step for the run."""
    if _model_down:
        return 0
    pages = [u for u in dict.fromkeys(p for p in pages if p) if "openalex.org" not in u and not u.lower().endswith(".pdf")][:PAGES]
    row = None
    for page in pages:
        try:
            html = fetch_page(page)
        except Exception as e:
            print(f"headshots: {name}: page failed {page} ({type(e).__name__})", file=sys.stderr)
            continue
        row = _try_images(author_id, name, institution, image_urls(html, page, name), page)
        if row or _model_down:
            break   # the first page with a portrait is the person's own; later pages are mostly other people
    if row is None and not _model_down:
        row = _try_images(author_id, name, institution, search_portraits(name, institution), None)
    if row:
        store([row])
    return 1 if row else 0


def harvest_user(user_id: str, limit: int = 12) -> dict:
    """Backfill for one user's routed candidates and connector hops without a whole connect.py run:
    .venv/bin/python headshots.py <user_id>. Skips anyone already in the gallery."""
    r = _sb().get("/candidates", params={"user_id": f"eq.{user_id}", "select": "name,author_id,profile,source_urls,connector,path", "order": "rank"})
    r.raise_for_status()
    people = []
    for c in r.json():
        if not c.get("author_id"):
            continue
        p = c.get("profile") or {}
        people.append((c["author_id"], c["name"], p.get("institution"), [p.get("homepage"), *(c.get("source_urls") or [])]))
        for h in c.get("connector") or []:
            if h.get("author_id") and h["author_id"] != c["author_id"]:
                people.append((h["author_id"], h.get("name") or h["author_id"], h.get("institution"), []))
    seen, todo = set(), []
    for x in people:
        if x[0] not in seen:
            seen.add(x[0]); todo.append(x)
    done = have_faces([x[0] for x in todo])
    todo = [x for x in todo if x[0] not in done][:limit]
    stored = 0
    for aid, name, inst, pages in todo:
        n = harvest(aid, name, pages, inst)
        stored += n
        print(f"headshots: {name}: {'stored' if n else 'none found'}", file=sys.stderr)
    return {"tried": len(todo), "already": len(done), "stored": stored}


if __name__ == "__main__":
    import json
    print(json.dumps(harvest_user(sys.argv[1])))
