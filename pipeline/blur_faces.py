"""Pixelated copy of every researcher headshot: researcher_faces.blurred_face holds its public URL.

The face box comes from the same Modal model that accepted the photo (prospect-faces, see headshots.py);
the box is grown by a quarter so hairline and jaw are covered, then that region is shrunk to a few
blocks and scaled back with NEAREST. Output goes to the PUBLIC bucket blurred-faces: a pixelated face
is what we are willing to show anyone, the original in face-images stays private.

    cd backend && uv run --with pillow python ../pipeline/blur_faces.py [--redo]
Needs SUPABASE_URL, SUPABASE_SERVICE_KEY and a Modal login in the workspace that deployed prospect-faces.
"""
import io
import os
import sys
from pathlib import Path

import httpx
from PIL import Image

SRC_BUCKET, BUCKET = "face-images", "blurred-faces"
BLOCKS = 10        # pixel blocks across the face box; lower is blurrier
GROW = 0.25        # face box padding as a fraction of its size

URL = os.environ["SUPABASE_URL"]
_http = httpx.Client(timeout=60, headers={"apikey": os.environ["SUPABASE_SERVICE_KEY"],
                                          "Authorization": f"Bearer {os.environ['SUPABASE_SERVICE_KEY']}"})


def pixelate(data: bytes, bbox: list[float]) -> bytes:
    im = Image.open(io.BytesIO(data)).convert("RGB")
    x1, y1, x2, y2 = bbox
    w, h = x2 - x1, y2 - y1
    x1, y1 = max(0, int(x1 - w * GROW)), max(0, int(y1 - h * GROW))
    x2, y2 = min(im.width, int(x2 + w * GROW)), min(im.height, int(y2 + h * GROW))
    face = im.crop((x1, y1, x2, y2))
    small = face.resize((BLOCKS, max(1, round(BLOCKS * face.height / face.width))), Image.BOX)
    im.paste(small.resize(face.size, Image.NEAREST), (x1, y1))
    out = io.BytesIO()
    im.save(out, format="PNG")
    return out.getvalue()


def largest_face(faces: list[dict]) -> dict | None:
    return max(faces, key=lambda f: (f["bbox"][2] - f["bbox"][0]) * (f["bbox"][3] - f["bbox"][1]), default=None)


def main(redo: bool = False) -> None:
    import modal
    model = modal.Cls.from_name("prospect-faces", "Faces")()
    r = _http.post(f"{URL}/storage/v1/bucket", json={"id": BUCKET, "name": BUCKET, "public": True})
    if r.status_code >= 400 and "already exists" not in r.text:
        r.raise_for_status()
    rows = _http.get(f"{URL}/rest/v1/researcher_faces", params={"select": "id,name,storage_path,blurred_face",
                                                                "storage_path": "not.is.null", "order": "id"}).json()
    for row in rows:
        if row["blurred_face"] and not redo:
            print(row["name"], row["blurred_face"]); continue
        src = _http.get(f"{URL}/storage/v1/object/{SRC_BUCKET}/{row['storage_path']}")
        src.raise_for_status()
        face = largest_face(model.embed.remote(src.content)["faces"])
        if face is None:
            print(row["name"], "no face found, skipped"); continue
        path = str(Path(row["storage_path"]).with_suffix(".png"))
        _http.post(f"{URL}/storage/v1/object/{BUCKET}/{path}", content=pixelate(src.content, face["bbox"]),
                   headers={"Content-Type": "image/png", "x-upsert": "true"}).raise_for_status()
        url = f"{URL}/storage/v1/object/public/{BUCKET}/{path}"
        _http.patch(f"{URL}/rest/v1/researcher_faces", params={"id": f"eq.{row['id']}"}, json={"blurred_face": url}).raise_for_status()
        print(row["name"], url)


if __name__ == "__main__":
    main(redo="--redo" in sys.argv)
