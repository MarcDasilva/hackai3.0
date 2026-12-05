"""Face links on Modal: detect + embed faces with insightface, match group-photo faces to researchers.

Run from backend/:
  uv run modal run -m faces.modal_faces::smoke                         # model loads, sample photo
  uv run modal run -m faces.modal_faces::gallery --manifest photos.jsonl   # embed researcher headshots
  uv run modal run -m faces.modal_faces::calibrate --images a.jpg,b.jpg    # same person, 2+ photos
  uv run modal deploy -m faces.modal_faces                             # the model, used by faces.web

The HTTP endpoints (POST /self, /photos) are a separate app in web.py, deployed after this one.
gallery and calibrate read Supabase credentials from the local .env.

Manifest lines for gallery (one headshot per line; image_path for local files):
  {"author_id": "A5047885923", "image_url": "https://.../photo.jpg", "page_url": "https://.../people/x"}
"""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path

import modal

APP_NAME = "prospect-faces"
MODEL_ROOT = "/models/insightface"
MAX_EDGE = 3000          # long edge the detector sees; bigger photos are downscaled, boxes mapped back


def _download_models():
    from insightface.app import FaceAnalysis

    from faces import core

    FaceAnalysis(name=core.MODEL, root=MODEL_ROOT, allowed_modules=["detection", "recognition"],
                 providers=["CPUExecutionProvider"]).prepare(ctx_id=-1)


image = (
    modal.Image.debian_slim(python_version="3.12")
    .apt_install("build-essential", "libgl1", "libglib2.0-0")
    .uv_pip_install("insightface", "onnxruntime", "opencv-python-headless", "numpy", "pillow",
                    "httpx", "fastapi[standard]")
    .add_local_python_source("faces", copy=True)
    .run_function(_download_models)   # bake the weights into the image: no download on cold start
)

app = modal.App(APP_NAME, image=image)


def _decode(data: bytes):
    """BGR array the detector sees, the scale applied, and the original (width, height).
    EXIF orientation is applied first, so phone photos are upright and boxes match what users see."""
    import numpy as np
    from PIL import Image, ImageOps

    im = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    w, h = im.size
    scale = min(1.0, MAX_EDGE / max(w, h))
    if scale < 1.0:
        im = im.resize((round(w * scale), round(h * scale)), Image.LANCZOS)
    return np.asarray(im)[:, :, ::-1].copy(), scale, (w, h)


# CPU: a group photo is a second or two at det_size 1024, and it avoids CUDA/cuDNN version pinning
# for onnxruntime-gpu. Switch to gpu="T4" + onnxruntime-gpu only if latency becomes a problem.
@app.cls(cpu=4, memory=4096, scaledown_window=300, timeout=300)
class Faces:
    @modal.enter()
    def load(self):
        from insightface.app import FaceAnalysis

        from faces import core

        self.fa = FaceAnalysis(name=core.MODEL, root=MODEL_ROOT, allowed_modules=["detection", "recognition"],
                               providers=["CPUExecutionProvider"])
        # 1024 rather than the default 640: faces at the back of a group photo are small.
        self.fa.prepare(ctx_id=-1, det_size=(1024, 1024))

    def _faces(self, img, scale: float) -> list[dict]:
        out = []
        for f in self.fa.get(img):
            emb = getattr(f, "normed_embedding", None)
            out.append({
                "bbox": [round(float(v) / scale) for v in f.bbox],
                "det_score": round(float(f.det_score), 4),
                "embedding": emb.astype(float).tolist() if emb is not None else None,
            })
        return out

    @modal.method()
    def embed(self, data: bytes) -> dict:
        """Every face in the photo. Order is the detector's; callers fix face_index once and store it."""
        img, scale, (w, h) = _decode(data)
        return {"width": w, "height": h, "faces": self._faces(img, scale)}

    @modal.method()
    def sample_faces(self) -> list[dict]:
        """Faces from insightface's bundled group photo: different people, used as impostors."""
        from insightface.data import get_image

        return self._faces(get_image("t1"), 1.0)


# ---------------------------------------------------------------- local commands


@app.local_entrypoint()
def smoke():
    """Model loads and finds the faces in insightface's sample group photo."""
    faces = Faces().sample_faces.remote()
    print(f"{len(faces)} faces; embedding dims: {[len(f['embedding']) for f in faces if f['embedding']]}")
    for i, f in enumerate(faces):
        print(i, f["bbox"], f["det_score"])


@app.local_entrypoint()
def gallery(manifest: str, dotenv: str = ".env"):
    """Embed researcher headshots into researcher_faces. Re-running skips nothing but is idempotent:
    rows are keyed by (author_id, image_sha256, model)."""
    import httpx

    from faces import core
    from faces.supa import Supa, env_from_dotenv

    env = env_from_dotenv(dotenv)
    sb = Supa(env["SUPABASE_URL"], env["SUPABASE_SERVICE_ROLE_KEY"])
    items = [json.loads(line) for line in Path(manifest).read_text(encoding="utf-8").splitlines() if line.strip()]

    blobs, kept = [], []
    with httpx.Client(timeout=30, follow_redirects=True, headers={"User-Agent": "prospect-faces/0.1"}) as http:
        for it in items:
            try:
                if it.get("image_path"):
                    data = Path(it["image_path"]).read_bytes()
                else:
                    r = http.get(it["image_url"])
                    r.raise_for_status()
                    data = r.content
            except Exception as e:
                print(f"skip {it.get('author_id')}: fetch failed ({type(e).__name__})")
                continue
            blobs.append(data)
            kept.append(it)

    rows, rejected = [], 0
    for it, data, res in zip(kept, blobs, Faces().embed.map(blobs, return_exceptions=True)):
        if isinstance(res, Exception):
            print(f"skip {it['author_id']}: unreadable image")
            rejected += 1
            continue
        face = core.pick_gallery_face(res["faces"])
        if face is None:
            print(f"skip {it['author_id']}: need exactly one clear face, saw {len(res['faces'])}")
            rejected += 1
            continue
        rows.append({
            "author_id": it["author_id"],
            "embedding": core.to_pgvector(face["embedding"]),
            "image_url": it.get("image_url") or it["image_path"],
            "page_url": it.get("page_url"),
            "image_sha256": hashlib.sha256(data).hexdigest(),
            "det_score": face["det_score"],
            "face_px": core.face_px(face),
            "model": core.MODEL,
        })
    for i in range(0, len(rows), 200):
        sb.insert("researcher_faces", rows[i:i + 200], upsert_on="author_id,image_sha256,model")
    print(f"stored {len(rows)}, rejected {rejected}, fetch failures {len(items) - len(kept)}")


@app.local_entrypoint()
def calibrate(images: str, exclude_author: str = "", dotenv: str = ".env", use_gallery: bool = True):
    """Where a same-person pair sits against different-person scores.

    images: comma-separated photos of ONE person (the largest face in each is used).
    Impostors: every face in insightface's sample group photo, plus every gallery headshot except
    `exclude_author` (pass the person's author_id if they are in the gallery).
    """
    from itertools import combinations

    from faces import core
    from faces.supa import Supa, env_from_dotenv

    paths = [p.strip() for p in images.split(",") if p.strip()]
    if len(paths) < 2:
        raise SystemExit("need at least two photos of the same person")
    embs = []
    for p, res in zip(paths, Faces().embed.map([Path(p).read_bytes() for p in paths])):
        face = core.largest_face(res["faces"])
        if face is None:
            raise SystemExit(f"no face found in {p}")
        print(f"{p}: {len(res['faces'])} face(s), using {face['bbox']} ({core.face_px(face)} px, det {face['det_score']})")
        embs.append(face["embedding"])

    genuine = [core.cosine(a, b) for a, b in combinations(embs, 2)]
    impostor_refs = [f["embedding"] for f in Faces().sample_faces.remote() if f["embedding"]]
    gallery_rows = []
    env = env_from_dotenv(dotenv)
    if use_gallery and env.get("SUPABASE_URL"):
        try:
            sb = Supa(env["SUPABASE_URL"], env["SUPABASE_SERVICE_ROLE_KEY"])
            gallery_rows = sb.select_all("researcher_faces", {"select": "author_id,embedding",
                                                              "model": f"eq.{core.MODEL}", "order": "id"})
        except Exception as e:
            print(f"gallery not read ({type(e).__name__}); using the sample photo only")
    gallery_rows = [r for r in gallery_rows if r["author_id"] != exclude_author]
    impostor_refs += [core.from_pgvector(r["embedding"]) for r in gallery_rows]
    impostor = [core.cosine(e, ref) for e in embs for ref in impostor_refs]

    summary = core.suggest_threshold(genuine, impostor)
    print("\ngenuine pairs:", [round(g, 4) for g in genuine])
    print(json.dumps(summary, indent=2))
    if gallery_rows:
        for p, e in zip(paths, embs):
            top = sorted(((core.cosine(e, core.from_pgvector(r["embedding"])), r["author_id"]) for r in gallery_rows),
                         reverse=True)[:3]
            print(f"closest gallery researchers to {p}: {[(a, round(s, 3)) for s, a in top]}")
    if summary.get("suggested_threshold") is not None:
        print(f"\nset on the deployment: FACE_MATCH_THRESHOLD={summary['suggested_threshold']}")
        if summary["impostor_n"] < 200:
            print("few impostor scores: add gallery headshots and re-run before trusting this number")
