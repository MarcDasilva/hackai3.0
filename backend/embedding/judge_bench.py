"""Benchmark: the matcher embedding model against Claude as an LLM judge, on the same 10-candidate sets.

    uv run python -m embedding.judge_bench sets                       # build the 10-candidate sets (test + backtest)
    uv run python -m embedding.judge_bench embed                      # rank them with the embedding model
    uv run python -m embedding.judge_bench judge --model sonnet       # rank them with Claude (haiku|sonnet|opus)
    uv run python -m embedding.judge_bench repeat --model sonnet      # second judge pass, new order (self-agreement)
    uv run python -m embedding.judge_bench adjudicate --model sonnet --referee opus
                                                                      # Opus referees Sonnet's top pick vs the embedding's
    uv run python -m embedding.judge_bench report                     # accuracy + cost + latency -> report.md / .json

Task. Each query is a held-out user (test split: people never seen in training; backtest: 2025+ events). The
gold is the researcher they really went on to work with. The 10 candidates are the gold plus 9 distractors
that come from neither ranker, so neither is advantaged:
  5 lexical hard negatives (TF-IDF top 20 for the query), 1 same field at a different career stage, 4 random.
Gold uses the row's match_text (evidence / co-authored papers removed), as in modal_app.retrieval_eval.

Accuracy is the headline: hit@1, hit@3, MRR, mean rank of the gold, with bootstrap 95% CIs and a paired
win/tie/loss against the embedding. Cost (USD, as billed by OpenRouter) and latency (wall clock per query) are
recorded per call. Everything is written under data/results/judge_bench/; data/sets is only read.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import hashlib
import json
import os
import random
import re
import statistics
import threading
import time
from pathlib import Path

import numpy as np

DATA = Path("data/sets")
OUT = Path("data/results/judge_bench")
SPLITS = ("test", "backtest")
N_CAND = 10
EMBED_MODEL = "helperfci/researcher-matcher-bge-base-v5"   # = embed_service MODEL_PATH (base-v5llm-synsup-e8)
MODELS = {"haiku": "anthropic/claude-haiku-5.5", "sonnet": "anthropic/claude-sonnet-5.5",
          "opus": "anthropic/claude-opus-5.5"}
URL = "https://openrouter.ai/api/v1/chat/completions"
T4_USD_PER_S = 0.59 / 3600   # Modal T4 list price, used only to price the production embedding path


def _read(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as f:
        return [json.loads(l) for l in f if l.strip()]


def _write(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def _field(text: str, label: str) -> str:
    for line in text.splitlines():
        if line.startswith(label + ":"):
            return line[len(label) + 1:].strip()
    return ""


# ---------------------------------------------------------------- sets
def build_sets() -> None:
    from sklearn.feature_extraction.text import TfidfVectorizer

    corpus = _read(DATA / "corpus_stored.jsonl")
    ids = [d["author_id"] for d in corpus]
    text = {d["author_id"]: d["text"] for d in corpus}
    field = {d["author_id"]: d.get("field") for d in corpus}
    stage = {d["author_id"]: d.get("stage") for d in corpus}
    vec = TfidfVectorizer(sublinear_tf=True, min_df=2, ngram_range=(1, 2), max_features=200_000)
    X = vec.fit_transform([text[a] for a in ids])
    by_field: dict[str, list[str]] = {}
    for a in ids:
        by_field.setdefault(field[a], []).append(a)

    for split in SPLITS:
        rows, n_skip = [], 0
        for r in _read(DATA / f"{split}.jsonl"):
            rng = random.Random(f"judge_bench:{r['event_id']}")
            gold, ban = r["match_author_id"], {r["anchor_id"], r["match_author_id"]}
            s = (X @ vec.transform([r["query"]]).T).toarray().ravel()
            top = [ids[i] for i in np.argsort(-s)[:25] if ids[i] not in ban]
            cands = [(gold, "gold")] + [(a, "tfidf_hard") for a in top[:5]]
            have = {a for a, _ in cands} | ban
            same = [a for a in by_field.get(field.get(gold) or r.get("field"), [])
                    if a not in have and stage[a] != stage.get(gold)]
            cands += [(a, "same_field_other_stage") for a in rng.sample(same, min(1, len(same)))]
            have |= {a for a, _ in cands}
            while len(cands) < N_CAND:
                a = rng.choice(ids)
                if a not in have:
                    cands.append((a, "random"))
                    have.add(a)
            if len(cands) != N_CAND:
                n_skip += 1
                continue
            rng.shuffle(cands)
            rows.append({
                "event_id": r["event_id"], "split": split, "goal_type": r["goal_type"], "field": r.get("field"),
                "query": r["query"],
                "candidates": [{"cid": f"c{i}", "author_id": a, "kind": k,
                                "text": r["match_text"] if a == gold else text[a]}
                               for i, (a, k) in enumerate(cands, 1)],
                "gold": next(f"c{i}" for i, (a, _) in enumerate(cands, 1) if a == gold),
            })
        _write(OUT / f"sets_{split}.jsonl", rows)
        print(f"{split}: {len(rows)} sets of {N_CAND} candidates ({n_skip} skipped)")


def _sets() -> list[dict]:
    return [r for s in SPLITS for r in _read(OUT / f"sets_{s}.jsonl")]


# ---------------------------------------------------------------- embedding
def run_embed(modal_sample: int) -> None:
    from sentence_transformers import SentenceTransformer

    sets = _sets()
    t0 = time.perf_counter()
    model = SentenceTransformer(EMBED_MODEL, device="cpu")
    load_s = time.perf_counter() - t0
    prompts = getattr(model, "prompts", {}) or {}
    qkw = {"prompt_name": "query"} if "query" in prompts else {}
    enc = lambda xs, **kw: model.encode(xs, batch_size=32, normalize_embeddings=True,  # noqa: E731
                                        convert_to_numpy=True, show_progress_bar=False, **kw)
    enc(["warm up"])
    out = []
    for r in sets:
        # per query, everything from scratch: the query AND all 10 candidate profiles encoded now
        t = time.perf_counter()
        q = enc([r["query"]], **qkw)[0]
        t_q = time.perf_counter() - t
        D = enc([c["text"] for c in r["candidates"]])
        s = D @ q
        total = time.perf_counter() - t
        out.append({"event_id": r["event_id"], "scores": {c["cid"]: float(x) for c, x in zip(r["candidates"], s)},
                    "latency_s": total, "latency_query_only_s": t_q, "cost_usd": 0.0})
    _write(OUT / "runs_embed.jsonl", out)
    meta = {"model": EMBED_MODEL, "device": "cpu (this machine)", "load_s": round(load_s, 2), "n": len(out)}

    # production path: Modal T4 (embedding/remote.py). Only the query is embedded per request there; the
    # researchers' vectors are precomputed in Supabase.
    if modal_sample:
        try:
            from . import remote
            remote.embed(["warm up"])
            lat = []
            for r in sets[:modal_sample]:
                t = time.perf_counter()
                remote.embed([r["query"]])
                lat.append(time.perf_counter() - t)
            meta["modal_query_latency_s"] = {"n": len(lat), "p50": statistics.median(lat),
                                             "p95": float(np.percentile(lat, 95))}
        except Exception as ex:  # no Modal login here: say so in the report instead of guessing
            meta["modal_error"] = f"{type(ex).__name__}: {str(ex)[:200]}"
    (OUT / "embed_meta.json").write_text(json.dumps(meta, indent=2))
    print(json.dumps(meta, indent=2))


# ---------------------------------------------------------------- LLM judge
SYSTEM = """You are an expert academic matchmaker. A user describes what they are looking for \
(a collaborator, a PhD/postdoc supervisor, or a job/group to join), with their career stage, topics and work. \
You get 10 candidate researcher profiles. Score how good a match each candidate is FOR THIS USER'S GOAL, \
0-100, considering research-topic fit, methods, career-stage fit for the goal (a supervisor or employer must \
be able to take people on), and anything else in the profiles that makes the match likely to work.
Score every candidate exactly once, by its id. Use the full range; avoid ties at the top."""

SCHEMA = {"type": "object", "additionalProperties": False, "required": ["scores"],
          "properties": {"scores": {"type": "array", "items": {
              "type": "object", "additionalProperties": False, "required": ["id", "score"],
              "properties": {"id": {"type": "string"}, "score": {"type": "integer"}}}}}}


def _key() -> str:
    key = os.environ.get("OPENROUTER_API_KEY")
    if not key and Path(".env").exists():
        for line in Path(".env").read_text(encoding="utf-8").splitlines():
            if line.startswith("OPENROUTER_API_KEY="):
                key = line.split("=", 1)[1].strip().strip('"')
    if not key:
        raise SystemExit("OPENROUTER_API_KEY not set (environment or backend/.env)")
    return key


def _prompt(r: dict, order_seed: str) -> tuple[str, dict[str, str]]:
    """Candidates relabelled C1..C10 in a fresh order, so the label carries no information."""
    cands = list(r["candidates"])
    random.Random(order_seed).shuffle(cands)
    label = {f"C{i}": c["cid"] for i, c in enumerate(cands, 1)}
    body = "\n\n".join(f"### Candidate C{i}\n{c['text']}" for i, c in enumerate(cands, 1))
    return f"## The user\n{r['query']}\n\n## Candidates\n\n{body}\n\nScore all 10 candidates (C1..C10).", label


def _call(client, model: str, effort: str, user: str) -> dict:
    import httpx

    body = {"model": model, "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}],
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": "scores", "strict": True, "schema": SCHEMA}},
            "provider": {"require_parameters": True}, "reasoning": {"effort": effort},
            "max_tokens": 16000, "usage": {"include": True}}
    last = None
    for attempt in range(6):
        t = time.perf_counter()
        try:
            r = client.post(URL, json=body)
        except httpx.HTTPError as ex:
            last = f"{type(ex).__name__}: {ex}"
            time.sleep(2 ** attempt)
            continue
        dt = time.perf_counter() - t
        if r.status_code == 429 or r.status_code >= 500:
            last = f"{r.status_code} {r.text[:200]}"
            time.sleep(2 ** attempt)
            continue
        r.raise_for_status()
        j = r.json()
        content = j["choices"][0]["message"]["content"] or ""
        m = re.search(r"\{.*\}", content, re.S)
        return {"parsed": json.loads(m.group(0)) if m else None, "latency_s": dt, "usage": j.get("usage") or {},
                "finish": j["choices"][0].get("finish_reason")}
    raise RuntimeError(f"OpenRouter kept failing: {last}")


def run_judge(name: str, effort: str, workers: int, max_spend: float, tag: str, limit: int | None) -> None:
    import httpx

    model = MODELS[name]
    path = OUT / f"runs_{name}{tag}.jsonl"
    done = {r["event_id"] for r in _read(path)} if path.exists() else set()
    spent = sum(r["cost_usd"] for r in _read(path)) if path.exists() else 0.0
    todo = [r for r in _sets() if r["event_id"] not in done][: limit or None]
    print(f"{model} effort={effort}: {len(done)} cached, {len(todo)} to do, ${spent:.3f} spent so far")
    lock = threading.Lock()
    headers = {"Authorization": f"Bearer {_key()}", "Content-Type": "application/json"}

    def one(r: dict) -> dict:
        user, label = _prompt(r, f"{tag or 'first'}:{r['event_id']}")
        with httpx.Client(timeout=600, headers=headers) as client:
            res = _call(client, model, effort, user)
        scores = {}
        for s in (res["parsed"] or {}).get("scores", []):
            cid = label.get(str(s.get("id", "")).strip().upper())
            if cid and cid not in scores:
                scores[cid] = float(s["score"])
        u = res["usage"]
        return {"event_id": r["event_id"], "model": model, "effort": effort, "scores": scores,
                "complete": len(scores) == N_CAND, "latency_s": res["latency_s"], "finish": res["finish"],
                "cost_usd": float(u.get("cost") or 0.0), "prompt_tokens": u.get("prompt_tokens"),
                "completion_tokens": u.get("completion_tokens"),
                "reasoning_tokens": (u.get("completion_tokens_details") or {}).get("reasoning_tokens")}

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f, cf.ThreadPoolExecutor(workers) as ex:
        futs = {ex.submit(one, r): r for r in todo}
        for i, fut in enumerate(cf.as_completed(futs), 1):
            try:
                row = fut.result()
            except Exception as e:
                print(f"  {futs[fut]['event_id']} FAILED {type(e).__name__}: {str(e)[:200]}")
                continue
            with lock:
                f.write(json.dumps(row) + "\n")
                f.flush()
                spent += row["cost_usd"]
            if i % 25 == 0:
                print(f"  {i}/{len(todo)}  ${spent:.3f}")
            if spent > max_spend:
                print(f"spend cap ${max_spend} reached; stopping (rerun to resume)")
                for x in futs:
                    x.cancel()
                break
    print(f"done: ${spent:.3f}")


# ---------------------------------------------------------------- Opus adjudicates: Sonnet's pick vs the embedding's
ADJ_SYSTEM = """You are a senior academic who judges researcher matches. A user describes what they are looking \
for (a collaborator, a PhD/postdoc supervisor, or a job/group to join), with their career stage, topics and work. \
Two candidate researchers, A and B, were proposed by two different matching systems. Decide which one is the \
better match FOR THIS USER'S GOAL: research-topic and methods fit, career-stage fit for the goal (a supervisor or \
employer must be able to take people on), and how likely the match is to work out. Answer "equal" only when you \
genuinely cannot separate them. Give a one-sentence reason."""

ADJ_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["winner", "reason"],
              "properties": {"winner": {"type": "string", "enum": ["A", "B", "equal"]},
                             "reason": {"type": "string"}}}


def _adj_call(client, model: str, effort: str, user: str) -> dict:
    body = {"model": model, "messages": [{"role": "system", "content": ADJ_SYSTEM}, {"role": "user", "content": user}],
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": "verdict", "strict": True, "schema": ADJ_SCHEMA}},
            "provider": {"require_parameters": True}, "reasoning": {"effort": effort},
            "max_tokens": 16000, "usage": {"include": True}}
    last = None
    for attempt in range(6):
        t = time.perf_counter()
        r = client.post(URL, json=body)
        dt = time.perf_counter() - t
        if r.status_code == 429 or r.status_code >= 500:
            last = f"{r.status_code} {r.text[:200]}"
            time.sleep(2 ** attempt)
            continue
        r.raise_for_status()
        j = r.json()
        m = re.search(r"\{.*\}", j["choices"][0]["message"]["content"] or "", re.S)
        return {"verdict": json.loads(m.group(0)) if m else {}, "latency_s": dt,
                "cost_usd": float((j.get("usage") or {}).get("cost") or 0.0)}
    raise RuntimeError(f"OpenRouter kept failing: {last}")


def run_adjudicate(judge: str, referee: str, effort: str, workers: int, max_spend: float) -> None:
    """For every query where the embedding and the judge put different researchers first, the referee compares
    the two picks blind, once in each order (A/B swapped). A side wins only if it wins both orders; a split
    verdict or "equal" is a tie. Same top pick = agreement, no call."""
    import httpx

    sets = {r["event_id"]: r for r in _sets()}
    emb = {r["event_id"]: r for r in _read(OUT / "runs_embed.jsonl")}
    jud = {r["event_id"]: r for r in _read(OUT / f"runs_{judge}.jsonl")}
    path = OUT / f"adjudicate_{judge}_by_{referee}.jsonl"
    done = {r["event_id"] for r in _read(path)} if path.exists() else set()
    spent = sum(r["cost_usd"] for r in _read(path)) if path.exists() else 0.0
    top = lambda sc: max(sc, key=sc.get)  # noqa: E731
    todo = [e for e in sets if e in emb and e in jud and jud[e]["complete"] and e not in done]
    headers = {"Authorization": f"Bearer {_key()}", "Content-Type": "application/json"}
    print(f"referee {MODELS[referee]}: {len(done)} cached, {len(todo)} to do, ${spent:.3f} spent so far")

    def one(e: str) -> dict:
        r = sets[e]
        text = {c["cid"]: c["text"] for c in r["candidates"]}
        pe, pj = top(emb[e]["scores"]), top(jud[e]["scores"])
        row = {"event_id": e, "embed_pick": pe, "judge_pick": pj, "gold": r["gold"], "cost_usd": 0.0, "latency_s": 0.0}
        if pe == pj:
            return {**row, "outcome": "same_pick"}
        votes, reasons = [], []
        with httpx.Client(timeout=600, headers=headers) as client:
            for a, b in ((pe, pj), (pj, pe)):
                user = (f"## The user\n{r['query']}\n\n## Candidate A\n{text[a]}\n\n## Candidate B\n{text[b]}\n\n"
                        "Which is the better match for this user: A, B, or equal?")
                res = _adj_call(client, MODELS[referee], effort, user)
                w = res["verdict"].get("winner")
                votes.append({"A": a, "B": b}.get(w, "equal"))
                reasons.append(res["verdict"].get("reason"))
                row["cost_usd"] += res["cost_usd"]
                row["latency_s"] += res["latency_s"]
        if votes[0] == votes[1] == pe:
            out = "embed"
        elif votes[0] == votes[1] == pj:
            out = "judge"
        else:
            out = "tie"
        return {**row, "outcome": out, "votes": votes, "reasons": reasons}

    with path.open("a", encoding="utf-8") as f, cf.ThreadPoolExecutor(workers) as ex:
        futs = {ex.submit(one, e): e for e in todo}
        for i, fut in enumerate(cf.as_completed(futs), 1):
            try:
                row = fut.result()
            except Exception as err:
                print(f"  {futs[fut]} FAILED {type(err).__name__}: {str(err)[:200]}")
                continue
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            f.flush()
            spent += row["cost_usd"]
            if i % 50 == 0:
                print(f"  {i}/{len(todo)}  ${spent:.3f}")
            if spent > max_spend:
                print(f"spend cap ${max_spend} reached; stopping (rerun to resume)")
                for x in futs:
                    x.cancel()
                break
    print(f"done: ${spent:.3f}")


def _adj_summary(rows: list[dict]) -> dict:
    from collections import Counter

    c = Counter(r["outcome"] for r in rows)
    diff = [r for r in rows if r["outcome"] != "same_pick"]
    decided = c["embed"] + c["judge"]
    n = len(diff)
    # bootstrap CI on the embedding's share of decided head-to-heads
    rng = np.random.default_rng(0)
    arr = np.array([1 if r["outcome"] == "embed" else 0 for r in diff if r["outcome"] in ("embed", "judge")])
    ci = (None, None)
    if len(arr):
        bs = [arr[rng.integers(0, len(arr), len(arr))].mean() for _ in range(2000)]
        ci = (float(np.percentile(bs, 2.5)), float(np.percentile(bs, 97.5)))
    gold = lambda who: sum(r[f"{who}_pick"] == r["gold"] for r in diff)  # noqa: E731
    return {"n_queries": len(rows), "same_pick": c["same_pick"], "different_pick": n,
            "embed_wins": c["embed"], "judge_wins": c["judge"], "ties": c["tie"],
            "embed_share_of_decided": (c["embed"] / decided) if decided else None, "embed_share_ci95": ci,
            "gold_when_different": {"embed": gold("embed"), "judge": gold("judge")},
            "referee_agrees_with_gold": {"n": sum(1 for r in diff if r["gold"] in (r["embed_pick"], r["judge_pick"])
                                                  and r["outcome"] in ("embed", "judge")),
                                         "agree": sum(1 for r in diff if r["outcome"] in ("embed", "judge")
                                                      and r[f"{r['outcome']}_pick"] == r["gold"])},
            "cost_usd": float(sum(r["cost_usd"] for r in rows)),
            "latency_s_p50": statistics.median([r["latency_s"] for r in diff]) if diff else None}


# ---------------------------------------------------------------- report
def _rank(scores: dict[str, float], gold: str) -> float:
    """Rank of the gold, ties averaged (a tie with k others counts as the middle of the tie)."""
    if gold not in scores:
        return float(N_CAND)  # unscored gold = worst rank
    g = scores[gold]
    above = sum(v > g for v in scores.values())
    tied = sum(v == g for k, v in scores.items() if k != gold)
    return 1 + above + tied / 2


def _metrics(ranks: list[float]) -> dict:
    rk = np.array(ranks)
    return {"n": len(rk), "hit@1": float(np.mean(rk == 1)), "hit@3": float(np.mean(rk <= 3)),
            "mrr": float(np.mean(1 / rk)), "mean_rank": float(np.mean(rk))}


def _ci(ranks: list[float], key: str, B: int = 2000) -> tuple[float, float]:
    rng = np.random.default_rng(0)
    rk = np.array(ranks)
    vals = []
    for _ in range(B):
        s = rk[rng.integers(0, len(rk), len(rk))]
        vals.append({"hit@1": np.mean(s == 1), "mrr": np.mean(1 / s)}[key])
    return float(np.percentile(vals, 2.5)), float(np.percentile(vals, 97.5))


def report() -> None:
    sets = {r["event_id"]: r for r in _sets()}
    n_corpus = sum(1 for _ in (DATA / "corpus_stored.jsonl").open(encoding="utf-8"))
    runs = {}
    for p in sorted(OUT.glob("runs_*.jsonl")):
        runs[p.stem[5:]] = {r["event_id"]: r for r in _read(p)}
    if "embed" not in runs:
        raise SystemExit("run `embed` first")
    emeta = json.loads((OUT / "embed_meta.json").read_text())
    systems = [s for s in ["embed", "haiku", "sonnet", "opus"] if s in runs]
    # compare on the queries every system has answered, so the numbers are paired
    common = sorted(set(sets).intersection(*(runs[s].keys() for s in systems)))
    res: dict = {"n_queries": len(common), "candidates_per_query": N_CAND, "corpus_size": n_corpus, "systems": {}}
    erank = {e: _rank(runs["embed"][e]["scores"], sets[e]["gold"]) for e in common}
    for s in systems:
        rk = {e: _rank(runs[s][e]["scores"], sets[e]["gold"]) for e in common}
        lat = [runs[s][e]["latency_s"] for e in common]
        cost = [runs[s][e]["cost_usd"] for e in common]
        m = _metrics(list(rk.values()))
        m["hit@1_ci95"] = _ci(list(rk.values()), "hit@1")
        m["mrr_ci95"] = _ci(list(rk.values()), "mrr")
        for split in SPLITS:
            m[f"by_split/{split}"] = _metrics([rk[e] for e in common if sets[e]["split"] == split])
        for g in sorted({sets[e]["goal_type"] for e in common}):
            m[f"by_goal/{g}"] = _metrics([rk[e] for e in common if sets[e]["goal_type"] == g])
        m["latency_s"] = {"p50": statistics.median(lat), "p95": float(np.percentile(lat, 95)), "mean": float(np.mean(lat))}
        m["cost_usd"] = {"per_query": float(np.mean(cost)), "per_1k_queries": float(np.mean(cost)) * 1000,
                         "total": float(np.sum(cost))}
        if s != "embed":
            w = sum(rk[e] < erank[e] for e in common)
            l = sum(rk[e] > erank[e] for e in common)
            m["vs_embed"] = {"judge_better": w, "tie": len(common) - w - l, "embed_better": l}
            m["incomplete_outputs"] = sum(not runs[s][e]["complete"] for e in common)
            m["tokens_per_query"] = {k: float(np.mean([runs[s][e].get(k) or 0 for e in common]))
                                     for k in ("prompt_tokens", "completion_tokens", "reasoning_tokens")}
            # what the judge would cost to search the whole map, the job the embedding does in production
            calls = n_corpus / N_CAND
            m["full_map_per_query"] = {"calls": calls, "cost_usd": float(np.mean(cost)) * calls,
                                       "latency_s_serial": float(np.mean(lat)) * calls}
            rep = runs.get(f"{s}_repeat")
            if rep:
                both = [e for e in common if e in rep and rep[e]["complete"] and runs[s][e]["complete"]]
                top = lambda sc: max(sc, key=sc.get)  # noqa: E731
                m["self_agreement_top1"] = {"n": len(both),
                                            "rate": float(np.mean([top(runs[s][e]["scores"]) == top(rep[e]["scores"])
                                                                   for e in both])) if both else None}
        res["systems"][s] = m
    res["embed_meta"] = emeta
    res["adjudication"] = {}
    for p in sorted(OUT.glob("adjudicate_*.jsonl")):
        rows = [r for r in _read(p) if r["event_id"] in set(common)]
        res["adjudication"][p.stem[len("adjudicate_"):]] = _adj_summary(rows)
    (OUT / "report.json").write_text(json.dumps(res, indent=2), encoding="utf-8")
    (OUT / "report.md").write_text(_md(res), encoding="utf-8")
    print(_md(res))


def _md(res: dict) -> str:
    S = res["systems"]
    name = {"embed": "Embedding (bge-base-v5)", "haiku": "Claude Haiku 5.5 judge", "sonnet": "Claude Sonnet 5.5 judge",
            "opus": "Claude Opus 5.5 judge"}
    L = [f"# Embedding vs LLM judge — {res['n_queries']} held-out queries, {res['candidates_per_query']} candidates each", "",
         "## Accuracy (main result)", "",
         "| System | hit@1 (95% CI) | hit@3 | MRR (95% CI) | mean rank | judge better / tie / embed better |",
         "|---|---|---|---|---|---|"]
    for s, m in S.items():
        vs = m.get("vs_embed")
        L.append(f"| {name[s]} | {m['hit@1']:.3f} ({m['hit@1_ci95'][0]:.3f}–{m['hit@1_ci95'][1]:.3f}) | {m['hit@3']:.3f} | "
                 f"{m['mrr']:.3f} ({m['mrr_ci95'][0]:.3f}–{m['mrr_ci95'][1]:.3f}) | {m['mean_rank']:.2f} | "
                 + (f"{vs['judge_better']} / {vs['tie']} / {vs['embed_better']}" if vs else "—") + " |")
    L += ["", "Random guessing: hit@1 0.100, MRR 0.293.", "", "### By split and goal (hit@1 / MRR)", "",
          "| System | " + " | ".join(k.split("/")[1] for k in S["embed"] if k.startswith("by_")) + " |",
          "|---|" + "---|" * sum(k.startswith("by_") for k in S["embed"])]
    for s, m in S.items():
        L.append(f"| {name[s]} | " + " | ".join(f"{m[k]['hit@1']:.2f} / {m[k]['mrr']:.2f} (n={m[k]['n']})"
                                                 for k in m if k.startswith("by_")) + " |")
    em = res["embed_meta"]
    L += ["", "## Cost and latency per query (10 candidates)", "",
          "| System | p50 latency | p95 latency | $ per query | $ per 1,000 queries |", "|---|---|---|---|---|"]
    for s, m in S.items():
        L.append(f"| {name[s]} | {m['latency_s']['p50']*1000:,.0f} ms | {m['latency_s']['p95']*1000:,.0f} ms | "
                 f"${m['cost_usd']['per_query']:.5f} | ${m['cost_usd']['per_1k_queries']:.2f} |")
    L += ["", f"Embedding latency is CPU on this machine, encoding the query and all 10 profiles from scratch; "
              f"marginal cost $0. Judge cost is what OpenRouter billed."]
    if "modal_query_latency_s" in em:
        q = em["modal_query_latency_s"]
        L.append(f"Production path (Modal T4, query only, researcher vectors precomputed): p50 {q['p50']*1000:,.0f} ms, "
                 f"p95 {q['p95']*1000:,.0f} ms, about ${q['p50']*T4_USD_PER_S:.6f} of GPU time per query.")
    elif "modal_error" in em:
        L.append(f"Production Modal latency not measured: {em['modal_error']}")
    L += ["", f"## Searching the whole map ({res['corpus_size']:,} researchers) per query", "",
          "| System | calls | $ per query | serial latency |", "|---|---|---|---|"]
    for s, m in S.items():
        if "full_map_per_query" in m:
            f = m["full_map_per_query"]
            L.append(f"| {name[s]} | {f['calls']:.0f} | ${f['cost_usd']:.2f} | {f['latency_s_serial']/60:,.1f} min |")
    L += ["| Embedding | 1 query embedding + one vector search | ≈$0 | milliseconds |", "", "## Judge details", ""]
    for s, m in S.items():
        if s == "embed":
            continue
        t = m["tokens_per_query"]
        sa = m.get("self_agreement_top1")
        L.append(f"- {name[s]}: {t['prompt_tokens']:,.0f} input / {t['completion_tokens']:,.0f} output tokens "
                 f"({t['reasoning_tokens']:,.0f} reasoning) per query; {m['incomplete_outputs']} incomplete outputs"
                 + (f"; same top pick on a re-run with a new candidate order: {sa['rate']:.1%} (n={sa['n']})" if sa and sa["n"] else "")
                 + ".")
    for k, a in res.get("adjudication", {}).items():
        j, ref = k.split("_by_")
        L += ["", f"## Head-to-head: {name['embed']} vs {name[j]}, refereed blind by Claude {ref.title()} 5.5", "",
              f"Each query's top pick from each system; when they differ, {ref.title()} sees both profiles as A/B, "
              "twice with the order swapped. A side wins only if it wins both orders.", "",
              f"- Same top pick: {a['same_pick']} of {a['n_queries']} queries",
              f"- Different picks: {a['different_pick']} → embedding wins {a['embed_wins']}, "
              f"{name[j].replace(' judge', '')} wins {a['judge_wins']}, ties {a['ties']}"]
        if a["embed_share_of_decided"] is not None:
            lo, hi = a["embed_share_ci95"]
            L.append(f"- Embedding's share of decided head-to-heads: {a['embed_share_of_decided']:.1%} (95% CI {lo:.1%}–{hi:.1%})")
        g = a["gold_when_different"]
        L.append(f"- Where they differ, the real match was the embedding's pick {g['embed']} times, "
                 f"{name[j].replace(' judge', '')}'s pick {g['judge']} times")
        r = a["referee_agrees_with_gold"]
        if r["n"]:
            L.append(f"- When one pick was the real match and the referee decided, it chose the real match "
                     f"{r['agree']}/{r['n']} times")
        if a["latency_s_p50"] is not None:
            L.append(f"- Referee cost ${a['cost_usd']:.2f} total; p50 {a['latency_s_p50']:.1f} s per disputed query (two calls)")
    return "\n".join(L) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["sets", "embed", "judge", "repeat", "adjudicate", "report"])
    ap.add_argument("--referee", choices=list(MODELS), default="opus")
    ap.add_argument("--model", choices=list(MODELS), default="sonnet")
    ap.add_argument("--effort", default="medium", help="reasoning effort sent to the judge")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--max-spend", type=float, default=15.0, help="USD cap for this run")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--modal-sample", type=int, default=30)
    a = ap.parse_args()
    if a.cmd == "sets":
        build_sets()
    elif a.cmd == "embed":
        run_embed(a.modal_sample)
    elif a.cmd == "judge":
        run_judge(a.model, a.effort, a.workers, a.max_spend, "", a.limit)
    elif a.cmd == "repeat":
        run_judge(a.model, a.effort, a.workers, a.max_spend, "_repeat", a.limit or 120)
    elif a.cmd == "adjudicate":
        run_adjudicate(a.model, a.referee, a.effort, a.workers, a.max_spend)
    else:
        report()


if __name__ == "__main__":
    main()
