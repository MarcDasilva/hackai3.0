"""The researcher-matcher model on Modal, private: callable only through the Modal SDK, plus the Supabase backfill.

  uv run python -m modal deploy embedding/embed_service.py            # app "hackai-embed", class "Embedder"
  uv run python -m embedding.embed_service backfill                   # researchers.embedding for every row

Callers use embedding/remote.py: modal.Cls.from_name("hackai-embed", "Embedder")().embed_texts.remote(texts)
-> [[768 floats]...]. That needs a Modal login in the deploying workspace (`uv run modal token new`).
There is no web endpoint: users and researchers are rendered by the caller (views.render_query,
stored_profiles.render_stored) before embedding.

Vectors are L2-normalized, so cosine = dot product. Scales to zero when idle.
"""

from __future__ import annotations

import sys

import modal

MODEL_PATH = "/vol/models/base-v5llm-synsup-e8/final"   # = helperfci/researcher-matcher-bge-base-v5
HF_REPO = "helperfci/researcher-matcher-bge-base-v5"
VOL = modal.Volume.from_name("hackai-embedding")

image = (modal.Image.debian_slim(python_version="3.12")
         .uv_pip_install("sentence-transformers>=5", "httpx", "pydantic")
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
