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
import sys
import time
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlparse

import httpx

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

_http = httpx.Client(timeout=15, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0 (compatible; prospect-faces/0.1)"})   # Wikipedia 403s bare tool agents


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


def harvest(author_id: str, name: str, pages: list[str]) -> int:
    """Scrape, embed and store headshots for one researcher; returns rows stored. Never raises for a
    bad page or image. A model failure (no Modal login, app not found) disables the step for the run."""
    global _model_down
    if _model_down:
        return 0
    pages = [u for u in dict.fromkeys(p for p in pages if p) if "openalex.org" not in u and not u.lower().endswith(".pdf")][:PAGES]
    rows = []
    for page in pages:
        try:
            html = fetch(page).decode("utf-8", "replace")
        except Exception as e:
            print(f"headshots: {name}: page failed {page} ({type(e).__name__})", file=sys.stderr)
            continue
        for url in image_urls(html, page, name):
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
                return 0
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
            rows.append({"author_id": author_id, "embedding": core.to_pgvector(face["embedding"]), "image_url": url,
                         "page_url": page, "image_sha256": sha, "storage_path": path,
                         "det_score": face["det_score"], "face_px": core.face_px(face), "model": core.MODEL})
            break   # one accepted portrait per page: the next single-face image is usually a student or coauthor
        if rows:
            break   # the first page with a portrait is the person's own; later pages are mostly other people
    if rows:
        store(rows)
    return len(rows)
