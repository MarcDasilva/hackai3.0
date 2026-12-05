"""EMBED_URL: the researcher-matcher model as a web endpoint, plus the Supabase backfill.

  uv run python -m modal deploy embedding/embed_service.py            # prints the endpoint URL
  uv run python -m embedding.embed_service backfill                   # researchers.embedding for every row

POST body (JSON), one of:
  {"texts": [...]}                         raw texts, embedded as-is (pipeline/graph.py, connect.py today)
  {"researchers": [<researchers row>...]}  rendered with stored_profiles.render_stored (the trained format)
  {"users": [<profiles row>...], "goal": "collaboration|supervisor|job", "stage": optional}
                                           rendered with match_user.to_view + views.render_query
Response: {"vectors": [[768 floats]...], "dim": 768, "model": ..., "texts": [...rendered, users/researchers only]}

Vectors are L2-normalized, so cosine = dot product. Scales to zero when idle.
"""

from __future__ import annotations

import sys

import modal

MODEL_PATH = "/vol/models/base-v5llm-synsup-e8/final"   # = helperfci/researcher-matcher-bge-base-v5
HF_REPO = "helperfci/researcher-matcher-bge-base-v5"
VOL = modal.Volume.from_name("hackai-embedding")

image = (modal.Image.debian_slim(python_version="3.12")
         .uv_pip_install("sentence-transformers>=5", "fastapi[standard]", "httpx", "pydantic")
         .add_local_python_source("embedding"))
app = modal.App("hackai-embed", image=image)


@app.cls(gpu="T4", volumes={"/vol": VOL}, scaledown_window=120, timeout=20 * 60)
class Embedder:
    @modal.enter()
    def load(self):
        from sentence_transformers import SentenceTransformer

        self.model = SentenceTransformer(MODEL_PATH)
        self.model.max_seq_length = 384

    def _vecs(self, texts: list[str]) -> list[list[float]]:
        v = self.model.encode(texts, batch_size=64, normalize_embeddings=True, convert_to_numpy=True)
        return [[round(float(x), 6) for x in row] for row in v]

    @modal.method()
    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        return self._vecs(texts)

    @modal.fastapi_endpoint(method="POST")
    def embed(self, body: dict) -> dict:
        from fastapi import HTTPException

        from embedding.match_user import to_view
        from embedding.stored_profiles import render_stored
        from embedding.views import render_query

        rendered = None
        if body.get("texts") is not None:
            texts = [str(t) for t in body["texts"]]
        elif body.get("researchers") is not None:
            texts = rendered = [render_stored(r) for r in body["researchers"]]
        elif body.get("users") is not None:
            goal = body.get("goal")
            if goal not in (None, "collaboration", "supervisor", "job"):
                raise HTTPException(422, "goal must be collaboration, supervisor or job")
            texts = rendered = [render_query(to_view(u, goal, body.get("stage"))) for u in body["users"]]
        else:
            raise HTTPException(422, 'send one of "texts", "researchers", "users"')
        if len(texts) > 2000:
            raise HTTPException(413, "at most 2000 items per request")
        out = {"vectors": self._vecs(texts) if texts else [], "dim": 768, "model": HF_REPO}
        if rendered is not None:
            out["texts"] = rendered
        return out


def backfill(cache_path: str = "data/raw/supa_researchers_live.jsonl", batch: int = 20, start: int = 0,
             vec_path: str = "data/raw/researcher_vectors_e8.jsonl") -> None:
    """Embed every cached researcher row and write it with set_embeddings (service role).
    Vectors are saved to vec_path first, so a failed write resumes with --start N without re-embedding;
    set_embeddings is idempotent, so overlapping a batch is harmless. Retries back off on a busy DB."""
    import json
    import time
    from pathlib import Path

    import httpx

    from .stored_profiles import load_cache, render_stored
    from .supabase_import import _env

    vp = Path(vec_path)
    if vp.exists():
        pairs = [json.loads(line) for line in vp.open(encoding="utf-8")]
    else:
        rows = list(load_cache(Path(cache_path)).values())
        with app.run():
            vecs = Embedder().embed_texts.remote([render_stored(r) for r in rows])
        pairs = [{"author_id": r["author_id"], "v": v} for r, v in zip(rows, vecs)]
        with vp.open("w", encoding="utf-8") as f:
            f.writelines(json.dumps(p) + "\n" for p in pairs)
    env = _env()
    url, key = env["SUPABASE_URL"].rstrip("/"), env["SUPABASE_SERVICE_ROLE_KEY"]
    done = 0
    with httpx.Client(timeout=180, headers={"apikey": key, "Authorization": f"Bearer {key}"}) as c:
        for i in range(start, len(pairs), batch):
            for attempt in range(6):
                try:
                    r = c.post(f"{url}/rest/v1/rpc/set_embeddings", json={"rows": pairs[i:i + batch]})
                    r.raise_for_status()
                    done += int(r.json())
                    break
                except httpx.HTTPError as e:
                    if attempt == 5:
                        raise SystemExit(f"stopped at --start {i}: {e}")
                    time.sleep(10 * 2 ** attempt)
            if (i // batch) % 25 == 0:
                print(f"  {i + batch}/{len(pairs)} written", flush=True)
    print(f"done: {done} rows updated (of {len(pairs)} vectors)")


if __name__ == "__main__":
    if sys.argv[1:2] == ["backfill"]:
        backfill(start=int(sys.argv[3]) if sys.argv[2:3] == ["--start"] else 0)
    else:
        print(__doc__)
