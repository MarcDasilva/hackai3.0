"""Matching rules for the face pipeline. No model and no network, so it is unit-tested locally.

A face is a dict from Faces.embed:
  {"bbox": [x1, y1, x2, y2], "det_score": float, "embedding": [512 floats] | None}
Embeddings are L2-normalised (insightface `normed_embedding`), so cosine similarity is a dot product.
"""

from __future__ import annotations

import os

import numpy as np

MODEL = "buffalo_l"

# Override per deploy with env vars rather than editing, so a calibrated number lives with the deployment.
# 0.5 (2026-12-06, lowered from Marc's 0.7): same-person pairs have scored 0.59-0.93, including Papernot's
# older photo (0.59) and a 35 px conference-photo face (0.67), while strangers have scored at most 0.31.
MATCH_THRESHOLD = float(os.environ.get("FACE_MATCH_THRESHOLD", "0.5"))
MATCH_MARGIN = float(os.environ.get("FACE_MATCH_MARGIN", "0.08"))
SELF_THRESHOLD = float(os.environ.get("FACE_SELF_THRESHOLD", "0.40"))

# Faces in a group photo: smaller or less certain than this are not worth searching.
MIN_FACE_PX = int(os.environ.get("FACE_MIN_PX", "40"))
MIN_DET_SCORE = 0.6
# Gallery headshots are held to a higher bar: a bad reference poisons every later search.
GALLERY_MIN_FACE_PX = 80
GALLERY_MIN_DET_SCORE = 0.7


def face_px(face: dict) -> int:
    x1, y1, x2, y2 = face["bbox"]
    return int(min(x2 - x1, y2 - y1))


def usable(face: dict, min_px: int = MIN_FACE_PX, min_det: float = MIN_DET_SCORE) -> bool:
    return face.get("embedding") is not None and face_px(face) >= min_px and face["det_score"] >= min_det


PNG_MAGIC = bytes([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A])
JPEG_MAGIC = bytes([0xFF, 0xD8, 0xFF])


def image_mime(data: bytes) -> str | None:
    """'image/png' or 'image/jpeg' from the file's magic bytes, else None. Only these two are
    accepted; the extension and the browser's content type are not trusted."""
    if data[:8] == PNG_MAGIC:
        return "image/png"
    if data[:3] == JPEG_MAGIC:
        return "image/jpeg"
    return None


def to_pgvector(v) -> str:
    return "[" + ",".join(f"{float(x):.6f}" for x in v) + "]"


def from_pgvector(s: str | list) -> np.ndarray:
    if isinstance(s, str):
        s = [float(x) for x in s.strip("[]").split(",")]
    return np.asarray(s, dtype=np.float32)


def cosine(a, b) -> float:
    a = np.asarray(a, dtype=np.float32)
    b = np.asarray(b, dtype=np.float32)
    return float(a @ b / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-12))


def find_self(faces: list[dict], ref) -> int | None:
    """Index of the uploader's own face: the single closest face to their reference, if close
    enough. Only one face is dropped, so a sibling or lookalike in the photo is still searched."""
    if ref is None:
        return None
    best, best_sim = None, -1.0
    for i, f in enumerate(faces):
        if f.get("embedding") is None:
            continue
        s = cosine(f["embedding"], ref)
        if s > best_sim:
            best, best_sim = i, s
    return best if best_sim >= SELF_THRESHOLD else None


def assign(
    candidates: dict[int, list[tuple[str, float]]],
    threshold: float | None = None,
    margin: float | None = None,
) -> dict[int, tuple[str, float]]:
    """Accepted matches, face_index -> (author_id, sim).

    candidates: face_index -> [(author_id, sim)], at most one entry per author.
    A face is accepted only for its TOP researcher, when that score clears `threshold` and beats
    the runner-up by `margin`. A face is never given its second choice: a runner-up is by
    definition a weaker identification. When two faces claim the same researcher, the higher
    similarity keeps it and the other face stays unmatched.
    """
    threshold = MATCH_THRESHOLD if threshold is None else threshold
    margin = MATCH_MARGIN if margin is None else margin
    claims: dict[str, tuple[int, float]] = {}
    for fi, cands in candidates.items():
        ranked = sorted(cands, key=lambda c: -c[1])
        if not ranked or ranked[0][1] < threshold:
            continue
        runner_up = ranked[1][1] if len(ranked) > 1 else -1.0
        if ranked[0][1] - runner_up < margin:
            continue
        aid, sim = ranked[0]
        if aid not in claims or sim > claims[aid][1]:
            claims[aid] = (fi, sim)
    return {fi: (aid, sim) for aid, (fi, sim) in claims.items()}


def pick_gallery_face(faces: list[dict]) -> dict | None:
    """The one face a headshot is of, or None. Exactly one face must pass the gallery bar; tiny
    background faces fall below it and do not count, but two good faces mean we cannot tell who
    the page is about, so the photo is rejected."""
    good = [f for f in faces if usable(f, GALLERY_MIN_FACE_PX, GALLERY_MIN_DET_SCORE)]
    return good[0] if len(good) == 1 else None


def largest_face(faces: list[dict]) -> dict | None:
    good = [f for f in faces if f.get("embedding") is not None]
    return max(good, key=face_px) if good else None


def suggest_threshold(genuine: list[float], impostor: list[float]) -> dict:
    """Threshold summary for calibrate. With few genuine pairs this is a sanity check, not a
    measurement: it shows where the pair sits against every different-person score we have."""
    g = np.asarray(genuine, dtype=np.float64)
    imp = np.asarray(impostor, dtype=np.float64)
    out = {
        "genuine_min": float(g.min()) if g.size else None,
        "genuine_mean": float(g.mean()) if g.size else None,
        "impostor_n": int(imp.size),
        "impostor_max": float(imp.max()) if imp.size else None,
        "impostor_p99": float(np.percentile(imp, 99)) if imp.size else None,
    }
    if g.size and imp.size:
        out["separated"] = bool(g.min() > imp.max())
        # Midway between the worst impostor and the weakest genuine pair, never below the
        # impostor p99 + a small guard: a gallery grows, and so does its top impostor score.
        mid = (g.min() + imp.max()) / 2
        out["suggested_threshold"] = round(float(max(mid, np.percentile(imp, 99) + 0.05)), 3)
    return out
