# Using the researcher matcher from Hugging Face

The fine-tuned embedding model is published at
**`helperfci/researcher-matcher-bge-base-v5`** (private unless the owner makes it public).

It maps a **user** (profile + goal) and a **researcher** (stored Supabase profile) into the
same 768-d space. The best matches for a user are the researchers whose vectors are closest.

## Access

- Public repo: nothing to do.
- Private repo: the owner adds you to the Hugging Face organization that holds it. Then log in
  once on your machine with your own token (Settings → Access Tokens, "read" is enough):
  ```
  uv run --with huggingface_hub hf auth login
  ```
  Never share or commit a token.

## Install and load

```
uv add sentence-transformers      # or: pip install sentence-transformers
```

```python
from sentence_transformers import SentenceTransformer

model = SentenceTransformer("helperfci/researcher-matcher-bge-base-v5")  # ~440 MB, cached after first load
print(model.max_seq_length)  # 384
```

Runs on CPU (tens of ms per user query); a GPU is only needed to embed many profiles quickly.

## Render the texts the way the model was trained

The model only works well on the exact text formats it was trained on. Always build texts with
the project's renderers in `backend/embedding/`:

```python
from embedding.stored_profiles import render_stored          # researcher row -> text
from embedding.views import UserEmbedView, WorkRef, render_query  # user -> text

researcher_text = render_stored(supabase_researcher_row)      # a row of the `researchers` table, as-is

user = UserEmbedView(
    goal_type="collaboration",                   # "collaboration" | "supervisor" | "job"
    goal_text="I want to find a collaborator for wearable sensors that detect early sepsis.",
    stage="early-career",                        # "student" | "early-career" | "mid-career" | "senior" | "industry"
    has_papers=True,
    topics=["wearable biosensors", "sepsis prediction"],
    work=[WorkRef(title="A flexible sweat sensor for lactate", summary="Builds a skin patch that tracks lactate.")],
    institution=None,                            # optional: views.Institution(name=..., country=...)
)
user_text = render_query(user)
```

## Search

```python
import numpy as np

doc_vecs = model.encode([render_stored(r) for r in researchers], normalize_embeddings=True, batch_size=64)
q = model.encode([user_text], normalize_embeddings=True)
scores = (q @ doc_vecs.T)[0]                 # cosine similarity, higher = better
top100 = np.argsort(-scores)[:100]
```

Embed the 4,823 researcher profiles once (a few minutes on CPU) and store the vectors
(e.g. a pgvector column, 768 dims, cosine distance). Re-embed a researcher only when their
row changes. Use `normalize_embeddings=True` on both sides.

Recommended product pipeline:
1. Pre-filter by goal: for `supervisor` and `job`, keep researchers who lead a group
   (role is PI/professor, supervises students, or h-index ≥ 15).
2. Take the top 100 by cosine similarity.
3. Rerank those 100 with an LLM and show the top 15 with a one-line reason each.

## What to expect

Frozen test: 380 real events, each ranked against all 4,823 stored researchers.

| goal (n) | recall@15 | recall@100 |
|---|---|---|
| collaboration (310) | 0.50 | 0.80 |
| supervisor (36) | 0.58 | 0.81 |
| job (34) | 0.44 | 0.65 |

Untuned `BAAI/bge-base-en-v1.5`: 0.27 / 0.67, 0.36 / 0.72, 0.26 / 0.53.
Supervisor and job test sets are small (about ±12–17 points at 95%).

## Publishing a new version (maintainers)

Models live on the Modal volume `hackai-embedding` at `/vol/models/<run>/final`.
One-time: store a write token as a Modal secret:
```
uv run python -m modal secret create huggingface HF_TOKEN=hf_...
```
Then, from `backend/`:
```
uv run python -m modal run embedding/modal_publish.py --run <run-name> --repo helperfci/researcher-matcher-bge-base-v5
```
It uploads straight from Modal and always replaces the auto-generated model card, because
sentence-transformers' default card embeds training samples (real researcher profiles).
Never upload a `final/` folder with its original README.md.
