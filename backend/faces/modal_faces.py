"""Face links on Modal: detect + embed faces with insightface, match group-photo faces to researchers.

Run from backend/:
  uv run modal run -m faces.modal_faces::smoke                         # model loads, sample photo
  uv run modal run -m faces.modal_faces::gallery --manifest photos.jsonl   # embed researcher headshots
  uv run modal run -m faces.modal_faces::calibrate --images a.jpg,b.jpg    # same person, 2+ photos
  uv run modal run -m faces.modal_faces::compare --ref a.jpg --group g.jpg   # one face vs a group photo
  uv run modal run -m faces.modal_faces::pipeline_test --group g.jpg --refs a.jpg,b.jpg   # dry run
  uv run modal deploy -m faces.modal_faces                             # the model, used by faces.web

compare and pipeline_test write nothing to Supabase and never change a threshold; they save the
crops, aligned faces and scores under data/faces/ (gitignored). See docs/specs/face-links.md.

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
PAD_FACTORS = (2, 3)     # canvas sizes tried when a first pass finds no face (close headshots)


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
#
# Hard caps bound the bill: (request, limit) for CPU and memory, at most 2 containers at once, and
# 120 s of idle time before a container shuts down. Worst case is in docs/specs/face-links.md.
@app.cls(cpu=(4.0, 4.0), memory=(4096, 6144), max_containers=2, scaledown_window=120, timeout=300)
class Faces:
    @modal.enter()
    def load(self):
        from insightface.app import FaceAnalysis

        from faces import core

        self.fa = FaceAnalysis(name=core.MODEL, root=MODEL_ROOT, allowed_modules=["detection", "recognition"],
                               providers=["CPUExecutionProvider"])
        # 1024 rather than the default 640: faces at the back of a group photo are small.
        self.fa.prepare(ctx_id=-1, det_size=(1024, 1024))

    def _detect(self, data: bytes):
        """(image used, faces, scale from original to that image, original (w, h)).

        FaceAnalysis resizes every input to det_size (1024), so a close headshot becomes a ~600 px
        face, past the detector's largest anchors, and nothing is found. When that happens, retry
        with the photo on a larger blank canvas: the face becomes a smaller share of what the
        detector sees. Padding goes right and bottom only, so coordinates are unchanged. Group
        photos find their faces on the first pass and never pay for the retry."""
        import numpy as np

        img, scale, wh = _decode(data)
        faces = self.fa.get(img)
        for k in PAD_FACTORS:
            if faces:
                break
            h, w = img.shape[:2]
            side = int(max(h, w) * k)
            canvas = np.zeros((side, side, 3), dtype=img.dtype)
            canvas[:h, :w] = img
            faces = self.fa.get(canvas)
            if faces:
                img = canvas   # crops and alignment read from the padded image; same coordinates
        return img, faces, scale, wh

    @staticmethod
    def _faces(faces, scale: float) -> list[dict]:
        out = []
        for f in faces:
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
        _, faces, scale, (w, h) = self._detect(data)
        return {"width": w, "height": h, "faces": self._faces(faces, scale)}

    @modal.method()
    def compare(self, ref_data: bytes, group_data: bytes) -> dict:
        """Debug view of one comparison: the reference's largest face against every face in the
        group photo. Returns the scores plus, per face, the loose crop (what the box covers) and
        the aligned 112x112 crop (what the recognition model actually embeds), and the group photo
        with numbered boxes."""
        import cv2
        from insightface.utils.face_align import norm_crop

        from faces import core

        def png(a) -> bytes:
            return cv2.imencode(".png", a)[1].tobytes()

        def detect(data):
            img, faces, scale, _ = self._detect(data)
            return img, faces, scale

        def views(img, f):
            x1, y1, x2, y2 = (int(v) for v in f.bbox)
            h, w = img.shape[:2]
            return {"crop_png": png(img[max(y1, 0):min(y2, h), max(x1, 0):min(x2, w)]),
                    "aligned_png": png(norm_crop(img, f.kps, image_size=112))}

        rimg, rfaces, _ = detect(ref_data)
        if not rfaces:
            return {"error": "no face in the reference image"}
        ref = max(rfaces, key=lambda f: (f.bbox[2] - f.bbox[0]) * (f.bbox[3] - f.bbox[1]))
        gimg, gfaces, gscale = detect(group_data)

        out, board = [], gimg.copy()
        for i, f in enumerate(gfaces):
            sim = core.cosine(ref.normed_embedding, f.normed_embedding)
            x1, y1, x2, y2 = (int(v) for v in f.bbox)
            colour = (0, 170, 0) if sim >= core.MATCH_THRESHOLD else (0, 0, 220)
            cv2.rectangle(board, (x1, y1), (x2, y2), colour, 2)
            cv2.putText(board, f"#{i} {sim:.3f}", (x1, max(y1 - 8, 14)), cv2.FONT_HERSHEY_SIMPLEX, 0.6, colour, 2)
            out.append({"face_index": i, "bbox": [round(v / gscale) for v in (x1, y1, x2, y2)],
                        "det_score": round(float(f.det_score), 4), "face_px": int(min(x2 - x1, y2 - y1)),
                        "sim": round(sim, 4), **views(gimg, f)})
        return {"threshold": core.MATCH_THRESHOLD, "reference": views(rimg, ref),
                "reference_det_score": round(float(ref.det_score), 4), "faces": out,
                "annotated_png": png(board)}

    @modal.method()
    def pipeline_test(self, group_data: bytes, refs: dict[str, bytes], min_px: int | None = None) -> dict:
        """Dry run of POST /photos with local reference photos standing in for researcher_faces.
        Same rules as production (core.usable, core.assign at the CURRENT thresholds); nothing is
        written and no threshold is changed. Returns per-face crops, the full score matrix and the
        decision for every face, plus an annotated group photo. `min_px` overrides the minimum face
        size for this dry run only (testing small faces); production keeps core.MIN_FACE_PX."""
        import cv2
        from insightface.utils.face_align import norm_crop

        from faces import core

        def png(a) -> bytes:
            return cv2.imencode(".png", a)[1].tobytes()

        def crop(img, f):
            x1, y1, x2, y2 = (int(v) for v in f.bbox)
            h, w = img.shape[:2]
            c = img[max(y1, 0):min(y2, h), max(x1, 0):min(x2, w)]
            k = max(1, 112 // max(1, min(c.shape[:2])))      # enlarge tiny faces so they can be seen
            return cv2.resize(c, None, fx=k, fy=k, interpolation=cv2.INTER_NEAREST) if k > 1 else c

        gallery, ref_out = {}, {}
        for name, data in refs.items():
            img, fs, _, _ = self._detect(data)
            if not fs:
                ref_out[name] = {"faces_found": 0}
                continue
            f = max(fs, key=lambda f: (f.bbox[2] - f.bbox[0]) * (f.bbox[3] - f.bbox[1]))
            gallery[name] = f.normed_embedding
            ref_out[name] = {"faces_found": len(fs), "det_score": round(float(f.det_score), 4),
                             "face_px": int(min(f.bbox[2] - f.bbox[0], f.bbox[3] - f.bbox[1])),
                             "aligned_png": png(norm_crop(img, f.kps, image_size=112))}

        gimg, gfaces, gscale, _ = self._detect(group_data)
        faces, candidates = [], {}
        for i, f in enumerate(gfaces):
            d = {"bbox": [float(v) for v in f.bbox], "det_score": float(f.det_score),
                 "embedding": f.normed_embedding}
            sims = {n: round(core.cosine(f.normed_embedding, e), 4) for n, e in gallery.items()}
            usable = core.usable(d, core.MIN_FACE_PX if min_px is None else min_px)
            if usable:
                candidates[i] = list(sims.items())
            faces.append({"face_index": i, "bbox": [round(v / gscale) for v in d["bbox"]],
                          "face_px": core.face_px(d), "det_score": round(d["det_score"], 4),
                          "usable": usable, "sims": sims,
                          "crop_png": png(crop(gimg, f)), "aligned_png": png(norm_crop(gimg, f.kps, image_size=112))})
        matches = core.assign(candidates)

        board = gimg.copy()
        for fc, f in zip(faces, gfaces):
            m = matches.get(fc["face_index"])
            fc["match"] = m[0] if m else None
            fc["status"] = "matched" if m else ("unmatched" if fc["usable"] else "skipped (too small/unclear)")
            colour = (0, 170, 0) if m else ((0, 0, 220) if fc["usable"] else (0, 160, 255))
            x1, y1, x2, y2 = (int(v) for v in f.bbox)
            cv2.rectangle(board, (x1, y1), (x2, y2), colour, 2)
            cv2.putText(board, f"#{fc['face_index']}", (x1, max(y1 - 6, 12)), cv2.FONT_HERSHEY_SIMPLEX, 0.5, colour, 2)
        return {"threshold": core.MATCH_THRESHOLD, "margin": core.MATCH_MARGIN, "min_face_px": core.MIN_FACE_PX if min_px is None else min_px,
                "group_size": [int(gimg.shape[1] / gscale), int(gimg.shape[0] / gscale)],
                "refs": ref_out, "faces": faces, "annotated_png": png(board)}

    @modal.method()
    def sample_faces(self) -> list[dict]:
        """Faces from insightface's bundled group photo: different people, used as impostors."""
        from insightface.data import get_image

        return self._faces(self.fa.get(get_image("t1")), 1.0)


# ---------------------------------------------------------------- local commands


@app.local_entrypoint()
def smoke():
    """Model loads and finds the faces in insightface's sample group photo."""
    faces = Faces().sample_faces.remote()
    print(f"{len(faces)} faces; embedding dims: {[len(f['embedding']) for f in faces if f['embedding']]}")
    for i, f in enumerate(faces):
        print(i, f["bbox"], f["det_score"])


@app.local_entrypoint()
def compare(ref: str, group: str, out: str = "data/faces/out"):
    """Score a reference photo against every face in a group photo and save what was compared:
    out/annotated.png, out/reference_{crop,aligned}.png, out/face{i}_{crop,aligned}.png."""
    res = Faces().compare.remote(Path(ref).read_bytes(), Path(group).read_bytes())
    if "error" in res:
        raise SystemExit(res["error"])
    d = Path(out)
    d.mkdir(parents=True, exist_ok=True)
    (d / "annotated.png").write_bytes(res["annotated_png"])
    (d / "reference_crop.png").write_bytes(res["reference"]["crop_png"])
    (d / "reference_aligned.png").write_bytes(res["reference"]["aligned_png"])
    print(f"reference: det {res['reference_det_score']}   provisional threshold {res['threshold']}")
    for f in res["faces"]:
        (d / f"face{f['face_index']}_crop.png").write_bytes(f["crop_png"])
        (d / f"face{f['face_index']}_aligned.png").write_bytes(f["aligned_png"])
        print(f"face #{f['face_index']}: sim {f['sim']:+.4f}  det {f['det_score']}  {f['face_px']} px  bbox {f['bbox']}")
    print(f"images written to {d.resolve()}")


@app.local_entrypoint()
def pipeline_test(group: str, refs: str, out: str = "data/faces/out_pipeline", min_px: int = -1):
    """Dry run of the group-photo matching against local reference photos (comma-separated).
    --min-px N searches faces down to N px for this run (default: production's minimum).
    Writes annotated.png, ref_<name>_aligned.png, face<i>_{crop,aligned}.png and results.json."""
    ref_paths = [Path(p.strip()) for p in refs.split(",") if p.strip()]
    res = Faces().pipeline_test.remote(Path(group).read_bytes(), {p.stem: p.read_bytes() for p in ref_paths},
                                          None if min_px < 0 else min_px)
    d = Path(out)
    d.mkdir(parents=True, exist_ok=True)
    (d / "annotated.png").write_bytes(res.pop("annotated_png"))
    for name, r in res["refs"].items():
        if "aligned_png" in r:
            (d / f"ref_{name}_aligned.png").write_bytes(r.pop("aligned_png"))
    for f in res["faces"]:
        (d / f"face{f['face_index']}_crop.png").write_bytes(f.pop("crop_png"))
        (d / f"face{f['face_index']}_aligned.png").write_bytes(f.pop("aligned_png"))
    (d / "results.json").write_text(json.dumps(res, indent=1))

    names = list(res["refs"])
    print(f"group {res['group_size'][0]}x{res['group_size'][1]}; threshold {res['threshold']}, "
          f"margin {res['margin']}, min face {res['min_face_px']} px" + (" (test override)" if min_px >= 0 else " (unchanged)"))
    for n, r in res["refs"].items():
        print(f"  ref {n}: {r.get('faces_found')} face(s) found" + (f", using {r['face_px']} px det {r['det_score']}" if r.get("face_px") else ""))
    print("\nface  px   det    " + "  ".join(f"{n[-12:]:>12s}" for n in names) + "   decision")
    for f in res["faces"]:
        row = "  ".join(f"{f['sims'].get(n, float('nan')):12.3f}" for n in names)
        print(f"#{f['face_index']:<3d} {f['face_px']:<4d} {f['det_score']:.2f}  {row}   {f['status']}"
              + (f" -> {f['match']}" if f["match"] else ""))
    print(f"\nimages and results.json written to {d.resolve()}")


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
