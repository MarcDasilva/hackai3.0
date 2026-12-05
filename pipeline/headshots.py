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
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlparse

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from faces import core  # noqa: E402  thresholds and the one-clear-face rule live with the model

from graph import _sb  # noqa: E402

MODEL_APP, MODEL_CLASS = "prospect-faces", "Faces"
PAGES = 3          # pages read per researcher: homepage first, then source_urls
IMAGES = 4         # images downloaded per researcher; the model rejects the ones that are not a portrait
MAX_IMAGE_BYTES = 5 * 1024 * 1024
PORTRAIT_WORDS = ("photo", "portrait", "headshot", "profile", "avatar", "faculty", "people", "staff", "bio", "person")
SKIP_WORDS = ("logo", "icon", "banner", "sprite", "badge", "arrow", "button", "flag", ".svg", ".gif", "data:")

_http = httpx.Client(timeout=15, follow_redirects=True, headers={"User-Agent": "prospect-faces/0.1"})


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
    """Likely portrait URLs, best first, at most IMAGES. ponytail: a word heuristic; the model decides."""
    p = _Images()
    p.feed(html)
    surname = name.split()[-1].lower() if name else ""
    scored = []
    for src, hints in p.imgs:
        if any(w in hints for w in SKIP_WORDS):
            continue
        score = (3 if surname and surname in hints else 0) + (2 if any(w in hints for w in PORTRAIT_WORDS) else 0)
        if score:
            scored.append((-score, src))
    out, seen = [], set()
    for src in p.meta + [s for _, s in sorted(scored)]:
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


def store(rows: list[dict]) -> None:
    _sb().post("/researcher_faces", json=rows, params={"on_conflict": "author_id,image_sha256,model"},
               headers={"Prefer": "return=minimal,resolution=merge-duplicates"}).raise_for_status()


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
            if len(rows) >= IMAGES:
                break
            try:
                data = fetch(url)
            except Exception:
                continue
            if len(data) > MAX_IMAGE_BYTES or core.image_mime(data) is None:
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
            rows.append({"author_id": author_id, "embedding": core.to_pgvector(face["embedding"]), "image_url": url,
                         "page_url": page, "image_sha256": hashlib.sha256(data).hexdigest(),
                         "det_score": face["det_score"], "face_px": core.face_px(face), "model": core.MODEL})
        if rows:
            break   # the first page with a portrait is the person's own; later pages are mostly other people
    if rows:
        store(rows)
    return len(rows)
