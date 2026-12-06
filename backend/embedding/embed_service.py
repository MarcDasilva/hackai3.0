"""The researcher-matcher model on Modal, private: callable only through the Modal SDK, plus the Supabase backfill.

  uv run python -m modal deploy embedding/embed_service.py            # app "hackai-embed", class "Embedder"
  uv run python -m embedding.embed_service backfill [--stale]         # rows with no vector (--stale: and re-fetched ones)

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


# What render_stored reads (stored_profiles.NEVER is left out, so the big jsonb columns never travel).
RENDER_COLS = ("author_id,first_paper_year,papers,papers_last_2y,coauthors_per_paper,institution,past_institutions,"
               "role,role_inferred,topics,venues,recent_papers,students,group_size,openings,upcoming_talk,works_count,"
               "cited_by_count,h_index,i10_index,research_topics,department,coauthors")


def backfill(page: int = 500, batch: int = 50, stale: bool = False) -> None:
    """Embed the researchers rows that have no vector, read from the LIVE table (rows the crawler loaded since
    the last run), and write them with set_embeddings, which stamps embedded_at. --stale also redoes rows
    the crawler re-fetched after their vector was made (fetched_at > embedded_at). Pages by author_id, so it
    resumes by just running again. One page at a time, small write batches with backoff: the instance is small
    and a loader may be writing too."""
    import time

    import httpx

    from .remote import embed
    from .stored_profiles import render_stored
    from .supabase_import import _env

    env = _env()
    url, key = env["SUPABASE_URL"].rstrip("/"), env["SUPABASE_SERVICE_ROLE_KEY"]
    gone = "or=(embedding.is.null,embedded_at.is.null,fetched_at.gt.embedded_at)" if stale else "embedding=is.null"

    def retry(fn):
        for attempt in range(6):
            try:
                return fn()
            except httpx.HTTPError as e:
                if attempt == 5:
                    raise SystemExit(f"stopped: {e}; run again to resume")
                time.sleep(10 * 2 ** attempt)

    done, last = 0, ""
    with httpx.Client(timeout=180, headers={"apikey": key, "Authorization": f"Bearer {key}"}) as c:
        while True:
            q = f"{url}/rest/v1/researchers?select={RENDER_COLS}&{gone}&author_id=gt.{last}&order=author_id&limit={page}"
            rows = retry(lambda: c.get(q).raise_for_status().json())
            if not rows:
                break
            vecs = embed([render_stored(r) for r in rows])
            pairs = [{"author_id": r["author_id"], "v": v} for r, v in zip(rows, vecs)]
            for k in range(0, len(pairs), batch):
                done += int(retry(lambda: c.post(f"{url}/rest/v1/rpc/set_embeddings",
                                                 json={"rows": pairs[k:k + batch]}).raise_for_status().json()))
            last = rows[-1]["author_id"]
            print(f"  {done} written (through {last})", flush=True)
    print(f"done: {done} rows embedded")


if __name__ == "__main__":
    if sys.argv[1:2] == ["backfill"]:
        backfill(stale="--stale" in sys.argv)
    else:
        print(__doc__)
