"""The matcher model on Modal, called through the Modal SDK (no public URL).

The model is deployed by embedding/embed_service.py as app "hackai-embed", class "Embedder". Calling it
needs a Modal login in the workspace that deployed it (`cd backend && uv run modal token new`), the same
as the face model.

embed(texts) -> [[768 floats], ...], L2-normalized, so cosine = dot product.
embed(texts, url) instead POSTs {"texts"} to a self-hosted server such as pipeline/embed_server.py.
"""

from __future__ import annotations

APP_NAME = "hackai-embed"
CLASS_NAME = "Embedder"

_embedder = None


def embed(texts: list[str], url: str | None = None, timeout: float = 300) -> list[list[float]]:
    global _embedder
    texts = [str(t) for t in texts]
    if not texts:
        return []
    if url:
        import httpx

        r = httpx.post(url, json={"texts": texts}, timeout=timeout)
        r.raise_for_status()
        return r.json()["vectors"]
    if _embedder is None:
        import modal

        _embedder = modal.Cls.from_name(APP_NAME, CLASS_NAME)()
    return _embedder.embed_texts.remote(texts)
