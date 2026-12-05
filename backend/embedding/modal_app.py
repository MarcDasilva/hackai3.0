"""Modal jobs: baseline evaluation and fine-tuning of the embedding model.

  uv run modal run embedding/modal_app.py::upload          # push data/sets to the volume
  uv run modal run embedding/modal_app.py::baselines       # untuned models on dev + test
  uv run modal run embedding/modal_app.py::train_run --base BAAI/bge-base-en-v1.5 --epochs 1 [--max-rows 200]

Data comes from embedding.build (data/sets/). Metrics: per goal, recall@15 /
recall@50 / MRR of the true match, ranked against the full corpus file named
in each row (every researcher with 2+ papers before that year).
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import modal

APP_NAME = "hackai-embedding"
VOL = modal.Volume.from_name("hackai-embedding", create_if_missing=True)
ROOT = Path("/vol")
DATA = ROOT / "data/sets"
LOCAL_DATA = Path("data/sets")   # built by: uv run python -m embedding.build

image = modal.Image.debian_slim(python_version="3.12").uv_pip_install(
    "sentence-transformers>=5",
    "datasets",
    "accelerate",
    "numpy",
    "peft",
)

app = modal.App(APP_NAME, image=image)

BASELINE_MODELS = [
    "BAAI/bge-base-en-v1.5",
    "Snowflake/snowflake-arctic-embed-m-v1.5",
    "Qwen/Qwen3-Embedding-0.6B",
]
TRAIN_COLS = ["anchor", "positive", "negative_1", "negative_2", "negative_3", "negative_4"]


# ---------------------------------------------------------------- shared


def _read_jsonl(p: Path) -> list[dict]:
    with p.open(encoding="utf-8") as f:
        return [json.loads(line) for line in f]


def _encode(model, texts, query: bool):
    kw = {"batch_size": 32, "normalize_embeddings": True, "convert_to_numpy": True, "show_progress_bar": False}
    prompts = getattr(model, "prompts", {}) or {}
    if query and "query" in prompts:
        kw["prompt_name"] = "query"
    return model.encode(texts, **kw)


STAGES = ["early-career", "mid-career", "senior"]


def _field(text: str, label: str) -> str:
    for line in text.splitlines():
        if line.startswith(label + ":"):
            return line[len(label) + 1:].strip()
    return ""


def _researcher_stage(text: str) -> str:
    return _field(text, "Stage").split(",")[0].strip()


def passes_filter(goal: str, query: str, doc: str) -> bool:
    """Product-style pre-filter by goal, from fields the app has as structured data.
    supervisor/job: the target must be mid-career or senior, or supervise students.
    collaboration: the target's stage is within one step of the user's (no filter for students)."""
    stage = _researcher_stage(doc)
    if goal in ("supervisor", "job"):
        return stage in ("mid-career", "senior") or "supervises students" in _field(doc, "Signals")
    user = _field(query, "Stage").split(",")[0].strip()
    if user in STAGES and stage in STAGES:
        return abs(STAGES.index(user) - STAGES.index(stage)) <= 1
    return True


def _summ(rk) -> dict:
    import numpy as np

    rk = np.array(rk, dtype=float)  # inf = filtered out (counts as a miss)
    return {
        "n": int(len(rk)),
        **{f"recall@{k}": round(float((rk <= k).mean()), 4) for k in (15, 50, 100)},
        "mrr": round(float((1.0 / rk).mean()), 4),
        "median_rank": float(np.median(rk)),
    }


def _strip_inst(text: str) -> str:
    return "\n".join(l for l in text.splitlines() if not l.startswith("Institution:"))


def retrieval_eval(model, split: str, strip_inst: bool = False) -> dict:
    """Rank the true match among every researcher in the row's corpus file.
    Reports two modes per goal:
      full     - search the whole pool (~9k researchers)
      filtered - search only researchers passing passes_filter(); a true match
                 removed by the filter counts as a miss (rank = inf)."""
    import numpy as np
    from collections import defaultdict

    rows = _read_jsonl(DATA / f"{split}.jsonl")
    rows_by_corpus = defaultdict(list)
    for r in rows:
        rows_by_corpus[r["corpus"]].append(r)

    full, filt, indom, byfield, byside = (defaultdict(list) for _ in range(5))
    kept, pool = defaultdict(list), defaultdict(list)
    sizes = []
    for corpus_file, qs in sorted(rows_by_corpus.items()):
        docs = _read_jsonl(DATA / corpus_file)
        sizes.append(len(docs))
        idx = {d["author_id"]: i for i, d in enumerate(docs)}
        tx = _strip_inst if strip_inst else (lambda t: t)
        D = _encode(model, [tx(d["text"]) for d in docs], query=False)
        Q = _encode(model, [tx(q["query"]) for q in qs], query=True)
        S = Q @ D.T
        # Gold is scored with the row's match_text (training-filtered: evidence / co-authored
        # papers removed), not the full corpus profile, so the answer can't leak via the pool.
        if all("match_text" in q for q in qs):
            M = _encode(model, [tx(q["match_text"]) for q in qs], query=False)
            gold = (Q * M).sum(axis=1)
        else:
            gold = None
        doc_domain = np.array([d.get("domain") for d in docs]) if all("domain" in d for d in docs) else None
        # per-pool precompute of the filter fields (same logic as passes_filter)
        # filter fields: structured corpus columns when present (stored profiles), else parsed text
        def _stage_of(d):
            x = d.get("stage") or _researcher_stage(d["text"])
            return STAGES.index(x) if x in STAGES else -9
        st = np.array([_stage_of(d) for d in docs])
        senior_or_sup = np.array([
            bool(d["leads_group"]) if "leads_group" in d else (
                _researcher_stage(d["text"]) in ("mid-career", "senior")
                or "supervises students" in _field(d["text"], "Signals")) for d in docs])
        for qi, q in enumerate(qs):
            g = q["goal_type"]
            s = S[qi].copy()
            if q["anchor_id"] in idx:          # never retrieve the user themself
                s[idx[q["anchor_id"]]] = -np.inf
            ti = idx[q["match_author_id"]]
            if gold is not None:
                s[ti] = gold[qi]
            full[g].append(int((s > s[ti]).sum()) + 1)
            if q.get("field"):
                byfield[(g, q["field"])].append(full[g][-1])
            if q.get("held_out_side"):
                byside[(g, q["held_out_side"])].append(full[g][-1])
            if doc_domain is not None and q.get("domain"):
                # same test, same-domain pool: other-domain researchers can't inflate recall
                dm = doc_domain == q["domain"]
                indom[(g, q["domain"])].append(int(((s > s[ti]) & dm).sum()) + 1)

            if g in ("supervisor", "job"):
                mask = senior_or_sup
            else:
                u = _field(q["query"], "Stage").split(",")[0].strip()
                mask = (np.abs(st - STAGES.index(u)) <= 1) | (st == -9) if u in STAGES else np.ones(len(docs), bool)
            pool[g].append(int(mask.sum()))
            kept[g].append(bool(mask[ti]))
            if mask[ti]:
                filt[g].append(int(((s > s[ti]) & mask).sum()) + 1)
            else:
                filt[g].append(float("inf"))

    out = {}
    for g in sorted(full):
        out[g] = {
            "full": _summ(full[g]),
            "filtered": {**_summ(filt[g]),
                         "pool_avg": int(np.mean(pool[g])),
                         "match_kept_by_filter": round(float(np.mean(kept[g])), 4)},
        }
        # flat aliases so older summaries keep working
        out[g].update({k: out[g]["full"][k] for k in ("n", "recall@15", "recall@50", "mrr", "median_rank")})
    for (g, dom), rk in sorted(indom.items()):
        out.setdefault("_in_domain", {}).setdefault(dom, {})[g] = _summ(rk)
    for (g, fld), rk in sorted(byfield.items()):
        if len(rk) >= 15:
            out.setdefault("_by_field", {}).setdefault(fld, {})[g] = _summ(rk)
    for (g, side), rk in sorted(byside.items()):
        out.setdefault("_by_side", {}).setdefault(side, {})[g] = _summ(rk)
    out["_corpus_size_avg"] = int(np.mean(sizes))
    return out


# Task instruction for instruction-tuned embedders (Qwen3-Embedding): replaces their
# generic web-search prompt. Saved with fine-tuned models, so eval and production match.
QUERY_INSTRUCT = ("Instruct: Given a person's research profile and what they are looking for, "
                  "retrieve the researcher who would be their best match\nQuery: ")


def _load(name: str, half: bool = False):
    import torch
    from sentence_transformers import SentenceTransformer

    kw = {"model_kwargs": {"torch_dtype": torch.bfloat16}} if half else {}
    m = SentenceTransformer(name, trust_remote_code=True, **kw)
    m.max_seq_length = 384  # stored Supabase profiles: median ~317, p99 ~386 tokens (papers last)
    if "qwen3" in name.lower() and "embedding" in name.lower():
        m.prompts = {**(m.prompts or {}), "query": QUERY_INSTRUCT}
    return m


# ---------------------------------------------------------------- functions


@app.function(gpu="L40S", volumes={"/vol": VOL}, timeout=2 * 60 * 60)
def evaluate(model_name: str, splits: tuple[str, ...] = ("dev", "test")) -> dict:
    VOL.reload()
    t = time.time()
    model = _load(model_name, half=True)
    res = {"model": model_name, **{s: retrieval_eval(model, s) for s in splits}}
    res["no_institution"] = {s: retrieval_eval(model, s, strip_inst=True).get("_in_domain") for s in splits}
    res["seconds"] = round(time.time() - t)
    return res


@app.function(gpu="A100-80GB", volumes={"/vol": VOL}, timeout=6 * 60 * 60)
def train(base: str, epochs: float = 1.0, batch_size: int = 64, lr: float = 2e-5,
          max_rows: int = 0, run_name: str = "", lora_r: int = 0, mini_batch: int = 16,
          train_file: str = "train.jsonl") -> dict:
    from datasets import Dataset
    from sentence_transformers import SentenceTransformerTrainer, SentenceTransformerTrainingArguments

    try:  # sentence-transformers >= 5.x layout
        from sentence_transformers.sentence_transformer.losses import CachedMultipleNegativesRankingLoss
        from sentence_transformers.sentence_transformer.training_args import BatchSamplers
    except ImportError:
        from sentence_transformers.losses import CachedMultipleNegativesRankingLoss
        from sentence_transformers.training_args import BatchSamplers

    VOL.reload()
    run_name = run_name or f"{base.split('/')[-1]}-e{epochs}-{int(time.time())}"
    out_dir = ROOT / "models" / run_name

    train_rows = _read_jsonl(DATA / train_file)
    if max_rows:
        train_rows = train_rows[:max_rows]
    dev_rows = _read_jsonl(DATA / "dev.jsonl")
    # only the text columns: any extra column would be treated as another input
    train_ds = Dataset.from_dict({c: [r[c] for r in train_rows] for c in TRAIN_COLS})
    # dev rows have no negatives: (anchor, positive) pairs give an in-batch eval loss
    dev_ds = Dataset.from_dict({"anchor": [r["query"] for r in dev_rows],
                                "positive": [r["match_text"] for r in dev_rows]})

    model = _load(base)
    before = {"dev": retrieval_eval(model, "dev")}
    if lora_r:  # large models: train a LoRA adapter instead of all weights
        from peft import LoraConfig, TaskType
        model.add_adapter(LoraConfig(task_type=TaskType.FEATURE_EXTRACTION, inference_mode=False,
                                     r=lora_r, lora_alpha=2 * lora_r, lora_dropout=0.05))
    # instruction-tuned models: the query prompt goes on the user side only, as at eval time
    prompts = {"anchor": model.prompts["query"]} if (model.prompts or {}).get("query") else None

    # cached variant: same in-batch objective, processed in mini-batches to fit GPU memory
    loss = CachedMultipleNegativesRankingLoss(model, mini_batch_size=mini_batch)
    args = SentenceTransformerTrainingArguments(
        output_dir=str(out_dir / "ckpt"),
        num_train_epochs=epochs,
        per_device_train_batch_size=batch_size,
        per_device_eval_batch_size=batch_size,
        learning_rate=lr,
        warmup_ratio=0.1,
        bf16=True,
        batch_sampler=BatchSamplers.NO_DUPLICATES,
        prompts=prompts,
        eval_strategy="steps",
        eval_steps=0.25,
        save_strategy="no",
        logging_steps=10,
        report_to="none",
        run_name=run_name,
    )
    trainer = SentenceTransformerTrainer(
        model=model, args=args, train_dataset=train_ds, eval_dataset=dev_ds, loss=loss,
    )
    t = time.time()
    trainer.train()
    train_seconds = round(time.time() - t)

    final = out_dir / "final"
    model.save_pretrained(str(final))
    after = {s: retrieval_eval(model, s) for s in ("dev", "test")}
    # diagnostic only (not used for promotion): Institution line removed from query AND corpus
    no_inst = {s: retrieval_eval(model, s, strip_inst=True).get("_in_domain") for s in ("dev", "test")}
    res = {
        "run": run_name, "base": base, "train_rows": len(train_rows), "epochs": epochs, "lora_r": lora_r, "train_file": train_file,
        "batch_size": batch_size, "lr": lr, "train_seconds": train_seconds,
        "loss_log": [h for h in trainer.state.log_history if "loss" in h or "eval_loss" in h],
        "before": before, "after": after, "no_institution": no_inst, "model_path": str(final),
    }
    (ROOT / "results").mkdir(parents=True, exist_ok=True)
    (ROOT / "results" / f"{run_name}.json").write_text(json.dumps(res, indent=2))
    VOL.commit()
    return res


# ---------------------------------------------------------------- entrypoints


@app.local_entrypoint()
def upload():
    # labelling files (test_verified_*) stay local: the key must not sit next to training data
    with VOL.batch_upload(force=True) as batch:
        for p in sorted(LOCAL_DATA.glob("*.json*")) + sorted(Path("data/train_variants").glob("*.jsonl")):
            if p.name.startswith("test_verified"):
                continue
            batch.put_file(str(p), f"/data/sets/{p.name}")
            print("uploaded", p.name)


def _print(res: dict):
    print(json.dumps({k: v for k, v in res.items() if k != "loss_log"}, indent=2))


@app.local_entrypoint()
def baselines(models: str = ",".join(BASELINE_MODELS)):
    Path("data/results").mkdir(parents=True, exist_ok=True)
    for res in evaluate.map(models.split(","), return_exceptions=True):
        if isinstance(res, Exception):
            print("FAILED:", repr(res))
            continue
        _print(res)
        name = res["model"].replace("/", "__")
        Path(f"data/results/baseline_{name}.json").write_text(json.dumps(res, indent=2))


@app.local_entrypoint()
def train_run(base: str = "BAAI/bge-base-en-v1.5", epochs: float = 1.0, batch_size: int = 64,
              lr: float = 2e-5, max_rows: int = 0, run_name: str = "", lora_r: int = 0, mini_batch: int = 16,
              train_file: str = "train.jsonl"):
    res = train.remote(base, epochs, batch_size, lr, max_rows, run_name, lora_r, mini_batch, train_file)
    _print(res)
    Path("data/results").mkdir(parents=True, exist_ok=True)
    Path(f"data/results/{res['run']}.json").write_text(json.dumps(res, indent=2))


# ---------------------------------------------------------------- try the model on one user


@app.function(gpu="L4", volumes={"/vol": VOL}, timeout=30 * 60)
def match(user_texts: list[str], model_path: str = "/vol/models/base-v5llm-synsup-e8/final",
          k: int = 25, leads_group_only: bool = False, exclude: list[str] | None = None) -> list[list[dict]]:
    """Rank every stored researcher (corpus_stored.jsonl, render_stored texts) for each user text.
    Researcher vectors are cached on the volume per model, so repeat calls only embed the users."""
    import numpy as np

    VOL.reload()
    docs = _read_jsonl(DATA / "corpus_stored.jsonl")
    model = _load(model_path)
    cache = ROOT / "cache" / (model_path.strip("/").replace("/", "__") + f"__{len(docs)}.npy")
    if cache.exists():
        D = np.load(cache)
    else:
        D = _encode(model, [d["text"] for d in docs], query=False)
        cache.parent.mkdir(parents=True, exist_ok=True)
        np.save(cache, D)
        VOL.commit()
    Q = _encode(model, user_texts, query=True)
    skip = set(exclude or [])
    out = []
    for s in Q @ D.T:
        order = np.argsort(-s)
        hits = []
        for i in order:
            d = docs[i]
            if d["author_id"] in skip or (leads_group_only and not d.get("leads_group")):
                continue
            hits.append({"author_id": d["author_id"], "score": round(float(s[i]), 4),
                         "stage": d.get("stage"), "leads_group": d.get("leads_group"), "field": d.get("field")})
            if len(hits) >= k:
                break
        out.append(hits)
    return out


# ---------------------------------------------------------------- synthetic-data diagnosis


@app.function(gpu="L40S", volumes={"/vol": VOL}, timeout=60 * 60)
def diagnose(model_name: str) -> dict:
    """How hard is each training row for a given model? Rank of the positive among all
    stored profiles (+ the row's own negatives), split by real vs synthetic and goal.
    Rows the model already gets at rank 1 teach it almost nothing."""
    import numpy as np
    from collections import defaultdict

    VOL.reload()
    model = _load(model_name, half=True)
    rows = _read_jsonl(DATA / "train.jsonl")
    docs = _read_jsonl(DATA / "corpus_stored.jsonl")
    idx = {d["author_id"]: i for i, d in enumerate(docs)}
    D = _encode(model, [d["text"] for d in docs], query=False)
    Q = _encode(model, [r["anchor"] for r in rows], query=True)
    P = _encode(model, [r["positive"] for r in rows], query=False)
    N = _encode(model, [r[f"negative_{k}"] for r in rows for k in range(1, 5)], query=False).reshape(len(rows), 4, -1)
    S = Q @ D.T
    out = defaultdict(lambda: defaultdict(list))
    for i, r in enumerate(rows):
        s = S[i].copy()
        for aid in (r["anchor_id"], r["match_author_id"]):
            if aid in idx:
                s[idx[aid]] = -np.inf
        pos = float(Q[i] @ P[i])
        negs = N[i] @ Q[i]
        key = f"{'synthetic' if r['source'] == 'synthetic' else 'real'}/{r['goal_type']}"
        out[key]["rank"].append(int((s > pos).sum()) + 1)
        out[key]["margin_hardneg"].append(pos - float(negs.max()))
        out[key]["neg_beats_pos"].append(float((negs > pos).mean()))
        out[key]["q_tokens"].append(len(model.tokenizer(r["anchor"])["input_ids"]))
    res = {}
    for key, m in sorted(out.items()):
        rk = np.array(m["rank"])
        res[key] = {"n": len(rk), "median_rank": float(np.median(rk)), "r@1": round(float((rk <= 1).mean()), 3),
                    "r@15": round(float((rk <= 15).mean()), 3), "r@100": round(float((rk <= 100).mean()), 3),
                    "margin_hardneg": round(float(np.mean(m["margin_hardneg"])), 4),
                    "neg_beats_pos": round(float(np.mean(m["neg_beats_pos"])), 3),
                    "query_tokens": int(np.median(m["q_tokens"]))}
    return {"model": model_name, "by_source_goal": res}


@app.local_entrypoint()
def diagnose_run(models: str = "BAAI/bge-base-en-v1.5"):
    Path("data/results").mkdir(parents=True, exist_ok=True)
    for res in diagnose.map(models.split(","), return_exceptions=True):
        if isinstance(res, Exception):
            print("FAILED:", repr(res))
            continue
        _print(res)
        Path(f"data/results/diagnose_{res['model'].replace('/', '__')}.json").write_text(json.dumps(res, indent=2))
