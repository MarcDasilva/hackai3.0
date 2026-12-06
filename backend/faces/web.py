"""The local backend API: face links (calling the face model on Modal) and POST /matches (embedding/matches.py).

Only the model is deployed (uv run modal deploy -m faces.modal_faces). Run this from backend/:
  uv run uvicorn faces.web:create_app --factory --port 8001 --reload

Reads SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY from the environment or backend/.env; optional
FACE_ALLOWED_ORIGINS (comma-separated, default http://localhost:3000) and the FACE_MATCH_THRESHOLD /
FACE_MATCH_MARGIN / FACE_SELF_THRESHOLD overrides read by core.py. Calling the model needs a Modal
login in the workspace that deployed it (`uv run modal token new`).

Both endpoints take a multipart `file` and the browser's Supabase session as
`Authorization: Bearer <access_token>`:
  POST /self    the user's own photo, exactly one face -> user_faces
  POST /photos  a group photo -> photo_uploads, photo_faces, user_links; returns every face box
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timezone

import modal
from fastapi import FastAPI, File, Header, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware

from faces import core
from faces.modal_faces import APP_NAME as MODEL_APP
from faces.supa import Supa, env_from_dotenv

MAX_UPLOAD_BYTES = 15 * 1024 * 1024


def create_app() -> FastAPI:
    env = {**env_from_dotenv(".env"), **os.environ}
    faces_model = modal.Cls.from_name(MODEL_APP, "Faces")()
    sb = Supa(env["SUPABASE_URL"], env["SUPABASE_SERVICE_ROLE_KEY"])
    # Handlers are plain `def`: FastAPI runs them in a thread pool, so the blocking Supabase and
    # Modal calls inside them never stall the event loop.
    origins = env.get("FACE_ALLOWED_ORIGINS", "http://localhost:3000").split(",")
    api = FastAPI(title="prospect-api")
    api.add_middleware(CORSMiddleware, allow_origins=origins, allow_methods=["GET", "POST"],
                       allow_headers=["Authorization", "Content-Type"])

    def _user(authorization: str | None) -> str:
        token = (authorization or "").removeprefix("Bearer ").strip()
        uid = sb.user_id(token) if token else None
        if not uid:
            raise HTTPException(401, "sign in first")
        return uid

    def _read(file: UploadFile) -> tuple[bytes, str]:
        data = file.file.read(MAX_UPLOAD_BYTES + 1)
        if not data:
            raise HTTPException(400, "empty file")
        if len(data) > MAX_UPLOAD_BYTES:
            raise HTTPException(413, "photo is over 15 MB")
        mime = core.image_mime(data)
        if mime is None:
            raise HTTPException(415, "only PNG and JPEG photos are accepted")
        return data, mime

    def _embed(data: bytes) -> dict:
        try:
            return faces_model.embed.remote(data)
        except Exception as e:  # most often PIL could not read the file
            raise HTTPException(400, f"could not read that image: {type(e).__name__}") from e

    @api.post("/matches")
    def matches(body: dict | None = None, authorization: str | None = Header(None)):
        """The signed-in user's top researchers: the map plus their web-found candidates, ranked by the
        matcher model (embedding/matches.py). Body (optional): {"goal": "collaboration|supervisor|job", "k": 15}."""
        from embedding.matches import EMBED_URL, find_matches

        uid = _user(authorization)
        body = body or {}
        try:
            return find_matches(sb, uid, body.get("goal"), min(int(body.get("k") or 15), 50),
                                embed_url=env.get("EMBED_URL", EMBED_URL))
        except LookupError as e:
            raise HTTPException(404, str(e)) from e

    @api.get("/health")
    def health():
        return {"ok": True, "model": core.MODEL, "threshold": core.MATCH_THRESHOLD}

    @api.post("/self")
    def enroll_self(file: UploadFile = File(...), authorization: str | None = Header(None)):
        """The user's own reference face, used to drop them from their group photos."""
        uid = _user(authorization)
        data, mime = _read(file)
        faces = [f for f in _embed(data)["faces"] if core.usable(f)]
        if len(faces) != 1:
            raise HTTPException(422, f"need a photo with exactly one face, found {len(faces)}")
        # The photo itself is kept beside the embedding so a later match can be checked against it.
        path = f"users/{uid}/self.{mime.split('/')[1]}"
        sb.upload("face-images", path, data, mime)
        sb.insert("user_faces", {"user_id": uid, "embedding": core.to_pgvector(faces[0]["embedding"]), "storage_path": path,
                                 "model": core.MODEL, "updated_at": datetime.now(timezone.utc).isoformat()}, upsert_on="user_id")
        return {"ok": True}

    @api.post("/photos")
    def group_photo(file: UploadFile = File(...), authorization: str | None = Header(None)):
        uid = _user(authorization)
        # The uploader's own face is required first: without it they could be matched as a stranger.
        ref_rows = sb.select("user_faces", {"select": "embedding", "user_id": f"eq.{uid}", "model": f"eq.{core.MODEL}"})
        if not ref_rows:
            raise HTTPException(409, "add your own photo with POST /self before uploading a group photo")
        ref = core.from_pgvector(ref_rows[0]["embedding"])
        data, mime = _read(file)
        res = _embed(data)
        faces = res["faces"]

        # 1. Drop the uploader: their closest face, and their own researcher id if they have one.
        self_idx = core.find_self(faces, ref)
        prof = sb.select("profiles", {"select": "author_id,display_name", "user_id": f"eq.{uid}"})
        my_id = prof[0]["author_id"] if prof and prof[0].get("author_id") else None
        exclude = [my_id] if my_id else []

        # 2. Search each remaining usable face against the researcher headshots.
        candidates: dict[int, list[tuple[str, float]]] = {}
        for i, f in enumerate(faces):
            if i == self_idx or not core.usable(f):
                continue
            hits = sb.rpc("match_researcher_faces", {"q": core.to_pgvector(f["embedding"]),
                                                      "model_name": core.MODEL, "k": 5, "exclude": exclude})
            candidates[i] = [(h["author_id"], float(h["sim"])) for h in hits]
        matches = core.assign(candidates)

        # 3. Keep the photo as evidence and store one row per face; embeddings are discarded.
        upload_id = str(uuid.uuid4())
        path = f"{uid}/{upload_id}"
        sb.upload("group-photos", path, data, mime)
        sb.insert("photo_uploads", {"id": upload_id, "user_id": uid, "storage_path": path,
                                    "width": res["width"], "height": res["height"]})
        rows = []
        for i, f in enumerate(faces):
            aid, sim = matches.get(i, (None, None))
            status = "self" if i == self_idx else ("matched" if aid else "unmatched")
            rows.append({"face_index": i, "bbox": f["bbox"], "det_score": f["det_score"],
                         "status": status, "author_id": aid, "sim": round(sim, 4) if sim else None})
        sb.rpc("save_photo_matches", {"p_user": uid, "p_upload": upload_id, "p_faces": rows})
        # 4. A match is also a path hop when the user has an author id: the researcher (on the map, a) to
        # the user (b), p = the match similarity (hop_probability 'photo'). Anchor-only users get the
        # user_links row above and no edge, because find_path starts at an author id.
        if my_id and matches:
            sb.rpc("link_edges", {"edges": [
                {"a": aid, "b": my_id, "b_name": prof[0].get("display_name"), "type": "photo", "probability": round(sim, 4)}
                for aid, sim in matches.values()]})

        names = {}
        if matches:
            ids = ",".join(sorted({a for a, _ in matches.values()}))
            # Off-map people (the pipeline's candidates) have no researchers row: their name lives on the face row.
            names = {r["author_id"]: r for r in sb.select("researcher_faces", {"select": "author_id,name,institution",
                                                                                "author_id": f"in.({ids})"}) if r.get("name")}
            names.update({r["author_id"]: r for r in sb.select("researchers", {"select": "author_id,name,institution",
                                                                                "author_id": f"in.({ids})"})})
        for r in rows:
            if r["author_id"]:
                r["name"] = names.get(r["author_id"], {}).get("name")
                r["institution"] = names.get(r["author_id"], {}).get("institution")
        return {"upload_id": upload_id, "width": res["width"], "height": res["height"],
                "self_removed": self_idx is not None, "faces": rows}

    return api
