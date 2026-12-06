# Embedding / target finder: handoff

Status as of 2026-12-05. Owner of this component: embeddings and target finder
(user + goal → ideal researchers). Graph bridging is a separate component.

## TL;DR

- **Model in use:** `helperfci/researcher-matcher-bge-base-v5` on Hugging Face
  (bge-base fine-tuned 8 epochs). How to use it: [huggingface.md](huggingface.md).
- **Quality (frozen test, 380 real events vs 4,823 stored researchers):**
  collaboration recall@15 0.50 / recall@100 0.80, supervisor 0.58 / 0.81, job 0.44 / 0.65.
  Untuned bge-base: 0.27 / 0.67, 0.36 / 0.72, 0.26 / 0.53.
- **Larger models tried on the same data, not better:** bge-large (5 epochs) and
  Qwen3-Embedding-4B (LoRA) tie bge-base at ~0.80 collaboration recall@100; bge-base is 3-36x
  smaller, so it stays. Gains now need more/better labels, not a bigger model.
- **Next work:** embed all stored profiles into Supabase (pgvector), query endpoint
  (goal filter → top 100), LLM rerank to 15 with reasons.

## How matching works

Bi-encoder. Researcher text = `render_stored(row)` of the Supabase `researchers` row
(`backend/embedding/stored_profiles.py`), identical for training, evaluation and production.
User text = `render_query(UserEmbedView)` (`backend/embedding/views.py`). Goals: `collaboration`,
`supervisor`, `job` (feedback was dropped). Names, IDs, URLs, emails and other people's names are
never put in the text.

## What improved the model (and what didn't)

| change | effect on frozen test (collab r@15 / r@100) |
|---|---|
| untuned bge-base | 0.27 / 0.67 |
| v4: 881 real events + 7.7k synthetic users | 0.29 / 0.69 (no real gain) |
| larger untuned models (bge-large, Qwen3 0.6B/4B, arctic-l) | ~0.68 r@100: size alone didn't help |
| **v5: 3,653 real events** (relaxed extraction) + LLM-written user text | 0.36 / 0.75 |
| v5 without the easy synthetic collaboration/job users, 3 epochs | 0.44 / 0.78 |
| same, 5 epochs | 0.48 / 0.80 |
| same, 8 epochs (**published**) | 0.50 / 0.80 |
| bge-large 5 epochs / Qwen3-4B LoRA, same data | 0.48 / 0.80 |

Findings:
- **Real events are what teach the model.** Synthetic users written from a researcher's topic
  list were trivially easy (untuned model already ranked the target at median 2–4 of 4,823 vs 47
  for real events). Only synthetic *supervisor* users resembled real ones; those are kept.
- **Synthetic users lacked an institution line and were shorter** than real users;
  `modal_app.py::diagnose` measures per-row difficulty if you change the generator.
- More epochs helped up to ~8, then flattened.
- The model relies much less on "same institution" than the older one (no-institution
  collaboration r@100 0.76 vs 0.61).

## Data (local, not in git: `backend/data/` is ignored)

- `data/raw/supa_researchers.jsonl`: cached Supabase researchers (4,823), `stored_profiles.fetch()`.
- `data/raw/supa_*.jsonl`: papers from Supabase, `supabase_import`.
- `data/sets_v5/`: current training build (`embedding.build --relaxed --out data/sets_v5`).
- `data/sets_frozen_test/`: the frozen test; compare every model on it. Never rebuild it.
- `data/user_rewrites.jsonl`, `data/synth_queries.jsonl`: LLM user texts / synthetic users
  (generated with OpenRouter and Claude Haiku subagents).
- Modal volume `hackai-embedding`: `/vol/data/sets/*` (uploaded sets + train variants),
  `/vol/models/<run>/final`, `/vol/results/<run>.json`.

## Serving the model (private, Modal SDK only)

`embedding/embed_service.py` deploys app `hackai-embed`, class `Embedder` (T4, scales to zero after
120 s). It has no public URL: callers use `embedding/remote.py`, which calls
`modal.Cls.from_name("hackai-embed", "Embedder")().embed_texts.remote(texts)` and gets back 768-d
normalized vectors. Those callers are `embedding/matches.py` (API `POST /matches`), `pipeline/graph.py`
`embed()` and `pipeline/connect.py` `embed_dense()`.

Any machine that runs the API or the pipeline needs a Modal login in the deploying workspace, as the
face model does: `cd backend && uv run modal token new`. Setting `EMBED_URL` makes the callers use a
self-hosted server instead (`pipeline/embed_server.py`). In `graph.py`, `EMBED=local` loads the model
in-process and `EMBED=tfidf` runs offline.

## Commands (from `backend/`)

Windows Git Bash: prefix Modal calls with `PYTHONIOENCODING=utf-8 MSYS_NO_PATHCONV=1`
(otherwise `/vol/...` args get rewritten and Modal's output crashes on cp1252).

```
uv run python -m embedding.build --relaxed --out data/sets_v5      # build (no --freeze-test)
uv run python -m embedding.check_splits                             # sanity checks
uv run pytest -q                                                    # 30 tests
uv run python -m modal run embedding/modal_app.py::upload           # data/sets + data/train_variants -> volume
uv run python -m modal run --detach embedding/modal_app.py::train_run \
    --base BAAI/bge-base-en-v1.5 --epochs 5 --train-file train_v5_llm_synsup.jsonl --run-name <run>
uv run python -m modal run embedding/modal_app.py::baselines --models "<hf id or /vol/models/<run>/final>,..."
uv run python -m modal run embedding/modal_app.py::diagnose_run --models "<model>"
uv run python -m modal run embedding/modal_publish.py --run <run> --repo <user>/<repo>
```

`train_run` options: `--lora-r 32 --mini-batch 8 --lr 1e-4` for Qwen3-Embedding-4B;
`--lr 1e-5` for bge-large / Qwen3-0.6B. Results land in `data/results/<run>.json`
(dev + test per goal, by field, by held-out side, and without the institution line).

## Changes in this handoff

- `events.py` / `build.py`: relaxed event extraction behind `--relaxed` (both directions,
  history-less stored matches, ≥2 prior papers, career gap ≤10, every job move); strict
  default unchanged. `--min-real-share` flag. Supervisor edges from `researcher_edges`
  were spot-checked (~40% precision) and are **not** used.
- `check_splits.py`: reads the real-share floor from the manifest; errors on unknown goals.
- `rewrite_batches.py`: export/validate LLM user rewrites produced outside OpenRouter.
- `modal_app.py`: large-model loading (bf16, Qwen3 task instruction), LoRA training,
  `--train-file`, per-held-out-side metrics, `diagnose`.
- `modal_publish.py`: Modal → Hugging Face publishing with a clean model card.
- `views.py` / `converters.py`: feedback goal removed.

## Trying it on a real app user

`uv run python -m embedding.match_user --all-goals` reads the newest `profiles` row (candidate
profile from /welcome + onboarding answers), prints the condensed user text the model embeds, and
the top researchers per goal (Modal, same weights as the HF model). Found while testing:
- onboarding "goal" answers describe the app, not a research goal, so they barely steer ranking;
  `--goal` / `--stage` override the guesses.
- `profiles.interests / career_stage / institution` are in database/supabase_users.sql but not in the live
  table, so those /welcome fields are not saved yet.
- `researchers.embedding` is declared vector(1536); this model outputs 768 dims.

## Known caveats

- Stored role / h-index / career stats are today's values, also on historical events, so
  test scores are somewhat optimistic.
- Supervisor and job test sets are small (36 / 34): about ±12–17 points at 95%. Only
  collaboration (310) separates models finely.
- Labels are co-authorship and job-move events, a proxy for "ideal match"; good matches the
  person never worked with count as misses.
- Never upload a model folder with sentence-transformers' auto-generated README.md:
  it contains real training profiles. `modal_publish.py` replaces it.
