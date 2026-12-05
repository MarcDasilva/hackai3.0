"""Publish a trained model from the Modal volume straight to the Hugging Face Hub.

Separate app from modal_app.py so training never depends on the HF secret.
One-time setup:  uv run python -m modal secret create huggingface HF_TOKEN=hf_...
  uv run python -m modal run embedding/modal_publish.py --run base-v5llm-synsup-e5 --repo helperfci/<name>
"""

from __future__ import annotations

import json
from pathlib import Path

import modal

VOL = modal.Volume.from_name("hackai-embedding")
ROOT = Path("/vol")
app = modal.App("hackai-embedding-publish",
                image=modal.Image.debian_slim(python_version="3.12").uv_pip_install("huggingface_hub"))



MODEL_CARD = """---
library_name: sentence-transformers
base_model: {base}
pipeline_tag: sentence-similarity
tags: [sentence-transformers, feature-extraction, researcher-matching]
---

# Researcher matcher ({run})

Bi-encoder mapping a user profile + goal (collaboration / supervisor / job) and a stored
researcher profile into one space; best matches are nearest neighbours. Fine-tuned from `{base}`.

```python
from sentence_transformers import SentenceTransformer
model = SentenceTransformer("{repo}")
u = model.encode([user_text], normalize_embeddings=True)
d = model.encode(researcher_texts, normalize_embeddings=True)
scores = u @ d.T
```

Inputs must be rendered with the project's `embedding/stored_profiles.py::render_stored`
(researchers) and `embedding/views.py::render_query` (users).

## Frozen test (380 real events, 4,823 researchers): recall@15 / recall@100

{table}

Training: {train_rows} rows ({train_file}), {epochs} epochs, lr {lr}, CachedMNRL with hard negatives.
Caveat: stored role / h-index are current values, so historical test scores are somewhat optimistic.
"""


@app.function(volumes={"/vol": VOL}, secrets=[modal.Secret.from_name("huggingface")], timeout=60 * 60)
def push_hf(run: str, repo: str, private: bool = True) -> str:
    """Upload /vol/models/<run>/final to the Hub with a clean model card. The card
    sentence-transformers writes embeds training samples (real researcher profiles),
    so it is always replaced, never uploaded."""
    import os
    import shutil
    import tempfile
    from huggingface_hub import HfApi

    VOL.reload()
    src = ROOT / "models" / run / "final"
    res = json.loads((ROOT / "results" / f"{run}.json").read_text())
    test = res["after"]["test"]
    table = "\n".join(["| goal (n) | recall@15 | recall@100 |", "|---|---|---|"] + [
        f"| {g} ({test[g]['full']['n']}) | {test[g]['full']['recall@15']:.2f} | {test[g]['full']['recall@100']:.2f} |"
        for g in ("collaboration", "supervisor", "job") if g in test])
    tmp = Path(tempfile.mkdtemp()) / "final"
    shutil.copytree(src, tmp)
    (tmp / "README.md").write_text(MODEL_CARD.format(
        base=res["base"], run=run, repo=repo, table=table, train_rows=res["train_rows"],
        train_file=res.get("train_file", "train.jsonl"), epochs=res["epochs"], lr=res["lr"]))
    api = HfApi(token=os.environ["HF_TOKEN"])
    api.create_repo(repo, private=private, exist_ok=True)
    api.upload_folder(folder_path=str(tmp), repo_id=repo, commit_message=f"{run}")
    return f"https://huggingface.co/{repo}"


@app.local_entrypoint()
def main(run: str, repo: str, public: bool = False):
    print(push_hf.remote(run, repo, not public))


