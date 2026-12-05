"""Continuous retraining loop: as the crawler streams researchers and papers into
Supabase, rebuild the data and retrain; keep whichever model is best on dev.

  uv run python -m embedding.continuous                    # defaults below
  uv run python -m embedding.continuous --once             # one iteration now, then exit

Each iteration (when Supabase grew enough and the upload has paused):
  1. supabase_import             -> data/raw/supa_*
  2. build + check_splits        -> data/sets
  3. rewrite_users (new events, capped by --max-rewrites and the spend cap)
  4. build + check_splits again  (picks up the rewrites)
  5. upload to Modal; train candidates (in parallel) + re-evaluate the champion
     on the SAME new dev set
  6. promote the best candidate if it beats the champion by --margin

Selection uses dev only (test is reported, never used to choose).
Score = mean recall@100 over (domain, goal) groups with n >= 20, same-domain pool.

State: data/results/champion.json (current best model on the Modal volume),
       data/results/loop_log.jsonl (one line per iteration), data/.loop.lock.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import httpx

from .supabase_import import _env

RESULTS = Path("data/results")
CHAMPION = RESULTS / "champion.json"
LOG = RESULTS / "loop_log.jsonl"
STATE = RESULTS / "loop_state.json"
LOCK = Path("data/.loop.lock")
REWRITES = Path("data/user_rewrites.jsonl")
COST_PER_REWRITE = 0.0005  # USD, conservative (measured ~0.0003)
INITIAL_CHAMPION = "/vol/models/bge-llm-e2/final"
MODAL_APP = "embedding/modal_app.py"


def log(**kw) -> None:
    kw["ts"] = datetime.now().isoformat(timespec="seconds")
    RESULTS.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(kw) + "\n")
    print(json.dumps(kw), flush=True)


def load_json(p: Path, default):
    return json.loads(p.read_text()) if p.exists() else default


def save_json(p: Path, obj) -> None:
    p.write_text(json.dumps(obj, indent=2))


# ---------------------------------------------------------------- supabase


def counts() -> dict[str, int]:
    env = _env()
    url, key = env["SUPABASE_URL"].rstrip("/"), env["SUPABASE_SERVICE_ROLE_KEY"]
    h = {"apikey": key, "Authorization": f"Bearer {key}", "Prefer": "count=exact", "Range": "0-0"}
    out = {}
    with httpx.Client(timeout=120) as c:
        for t in ("researchers", "papers"):
            r = c.get(f"{url}/rest/v1/{t}", headers=h, params={"select": "*" if t == "researchers" else "paper_id"})
            r.raise_for_status()
            out[t] = int(r.headers["content-range"].split("/")[-1])
    return out


# ---------------------------------------------------------------- steps


def run(cmd: list[str], name: str, timeout: int = 6 * 3600) -> str:
    t = time.time()
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timeout, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    out = (p.stdout or "") + (p.stderr or "")
    (RESULTS / "loop_logs").mkdir(parents=True, exist_ok=True)
    (RESULTS / "loop_logs" / f"{name}.log").write_text(out, encoding="utf-8")
    if p.returncode != 0:
        raise RuntimeError(f"{name} failed ({p.returncode}) after {time.time() - t:.0f}s: {out[-800:]}")
    return out


PY = [sys.executable]


def build(tag: str) -> dict:
    run(PY + ["-m", "embedding.build"], f"{tag}-build")
    run(PY + ["-m", "embedding.check_splits"], f"{tag}-check")
    m = load_json(Path("data/sets/manifest.json"), {})
    return {k: m.get(k) for k in ("counts", "user_source", "same_institution_rate") if k in m}


def rewrite(tag: str, cap: int) -> int:
    if cap <= 0:
        return 0
    before = sum(1 for _ in REWRITES.open(encoding="utf-8")) if REWRITES.exists() else 0
    run(PY + ["-m", "embedding.rewrite_users", "--limit", str(cap), "--workers", "8"], f"{tag}-rewrite")
    after = sum(1 for _ in REWRITES.open(encoding="utf-8")) if REWRITES.exists() else 0
    return after - before


def pending_rewrites() -> int:
    used = set()
    for s in ("train", "dev", "test", "backtest"):
        p = Path("data/sets") / f"{s}.jsonl"
        if p.exists():
            used |= {json.loads(l)["event_id"] for l in p.open(encoding="utf-8")}
    done = {json.loads(l)["event_id"] for l in REWRITES.open(encoding="utf-8")} if REWRITES.exists() else set()
    return len(used - done)


def modal(args: list[str], name: str) -> subprocess.Popen:
    (RESULTS / "loop_logs").mkdir(parents=True, exist_ok=True)
    f = (RESULTS / "loop_logs" / f"{name}.log").open("w", encoding="utf-8")
    return subprocess.Popen(PY + ["-m", "modal", "run", "--detach", f"{MODAL_APP}::{args[0]}", *args[1:]],
                            stdout=f, stderr=subprocess.STDOUT,
                            env={**os.environ, "PYTHONIOENCODING": "utf-8"})


def score(split_res: dict) -> tuple[float, dict]:
    """Mean recall@100 over (domain, goal) groups with n >= 20 (same-domain pools).
    Falls back to per-goal full-pool numbers when domains are absent."""
    groups = {}
    for dom, goals in (split_res.get("_in_domain") or {}).items():
        for g, m in goals.items():
            if m["n"] >= 20:
                groups[f"{dom}/{g}"] = m["recall@100"]
    if not groups:
        for g, m in split_res.items():
            if isinstance(m, dict) and "full" in m and m["full"]["n"] >= 20:
                groups[g] = m["full"]["recall@100"]
    return (round(sum(groups.values()) / len(groups), 4) if groups else 0.0), groups


# ---------------------------------------------------------------- iteration


def iteration(it: int, args, state: dict) -> None:
    tag = f"it{it:03d}"
    t0 = time.time()
    c = counts()
    run(PY + ["-m", "embedding.supabase_import"], f"{tag}-import", timeout=3 * 3600)
    b1 = build(f"{tag}-a")

    budget_left = args.max_spend - state.get("spend", 0.0)
    cap = min(args.max_rewrites, int(budget_left / COST_PER_REWRITE), pending_rewrites())
    added = rewrite(tag, cap)
    state["spend"] = round(state.get("spend", 0.0) + added * COST_PER_REWRITE, 3)
    b2 = build(f"{tag}-b") if added else b1

    run(PY + ["-m", "modal", "run", f"{MODAL_APP}::upload"], f"{tag}-upload", timeout=3600)

    champ = load_json(CHAMPION, {"model_path": INITIAL_CHAMPION})
    procs = {}
    for ep in args.epochs:
        rn = f"loop-{tag}-e{ep}"
        procs[rn] = modal(["train_run", "--epochs", str(ep), "--run-name", rn], f"{tag}-train-e{ep}")
    procs["champion"] = modal(["baselines", "--models", champ["model_path"]], f"{tag}-champ-eval")
    for p in procs.values():
        p.wait()

    champ_res = load_json(RESULTS / f"baseline_{champ['model_path'].replace('/', '__')}.json", None)
    if not champ_res:
        raise RuntimeError("champion re-evaluation produced no result")
    champ_score, champ_groups = score(champ_res["dev"])
    cands = []
    for rn, p in procs.items():
        if rn == "champion":
            continue
        r = load_json(RESULTS / f"{rn}.json", None)
        if p.returncode != 0 or not r:
            log(iter=it, event="candidate_failed", run=rn, returncode=p.returncode)
            continue
        s, groups = score(r["after"]["dev"])
        ts, _ = score(r["after"]["test"])
        cands.append({"run": rn, "model_path": r["model_path"], "dev": s, "test": ts,
                      "groups": groups, "train_rows": r["train_rows"], "epochs": r["epochs"]})
    best = max(cands, key=lambda x: x["dev"], default=None)
    champ_test, _ = score(champ_res["test"])
    promoted = bool(best and best["dev"] >= champ_score + args.margin)
    if promoted:
        save_json(CHAMPION, {"model_path": best["model_path"], "run": best["run"], "dev": best["dev"],
                             "test": best["test"], "groups": best["groups"], "iteration": it,
                             "promoted_at": datetime.now().isoformat(timespec="seconds")})
        state["no_gain"] = 0
    else:
        state["no_gain"] = state.get("no_gain", 0) + 1

    state["last_counts"] = c
    log(iter=it, event="iteration", supabase=c, rewrites_added=added, spend_total=state["spend"],
        build=b2, champion_before={"model": champ["model_path"], "dev": champ_score, "test": champ_test,
                                   "groups": champ_groups},
        candidates=cands, promoted=promoted, champion_now=load_json(CHAMPION, champ).get("model_path"),
        minutes=round((time.time() - t0) / 60, 1))


def grew_enough(c: dict, last: dict | None, args) -> bool:
    if not last:
        return True
    dr = c["researchers"] - last["researchers"]
    dp = c["papers"] - last["papers"]
    return (dr >= args.min_new_researchers or dr >= args.min_growth * max(1, last["researchers"])
            or dp >= args.min_growth * max(1, last["papers"]))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--poll-minutes", type=float, default=10)
    ap.add_argument("--min-new-researchers", type=int, default=300)
    ap.add_argument("--min-growth", type=float, default=0.10, help="fractional growth of papers or researchers")
    ap.add_argument("--epochs", type=float, nargs="+", default=[1.0, 2.0], help="one candidate per value")
    ap.add_argument("--margin", type=float, default=0.005, help="dev score gain needed to promote")
    ap.add_argument("--max-rewrites", type=int, default=6000, help="LLM rewrites per iteration")
    ap.add_argument("--max-spend", type=float, default=15.0, help="total OpenRouter USD for this loop")
    ap.add_argument("--max-iterations", type=int, default=20)
    ap.add_argument("--hours", type=float, default=34, help="stop after this many hours")
    ap.add_argument("--once", action="store_true")
    args = ap.parse_args()

    if LOCK.exists():
        sys.exit(f"{LOCK} exists (another loop running?). Delete it if not.")
    LOCK.write_text(str(os.getpid()))
    deadline = datetime.now() + timedelta(hours=args.hours)
    state = load_json(STATE, {"spend": 0.0, "iterations": 0})
    log(event="start", args=vars(args), state=state)
    prev = None
    try:
        while datetime.now() < deadline and state["iterations"] < args.max_iterations:
            try:
                c = counts()
            except Exception as e:
                log(event="poll_error", error=repr(e)[:300])
                time.sleep(args.poll_minutes * 60)
                continue
            # only start when the upload has paused (same counts on two polls) and grew enough
            stable = prev == c and c["papers"] > 0
            if (args.once or stable) and grew_enough(c, state.get("last_counts"), args):
                it = state["iterations"] + 1
                try:
                    iteration(it, args, state)
                except Exception as e:
                    log(iter=it, event="iteration_failed", error=str(e)[:1500])
                    state["last_counts"] = c  # don't hot-loop on a broken input; wait for more data
                state["iterations"] = it
                save_json(STATE, state)
                if args.once:
                    break
            first = prev is None
            prev = c
            time.sleep(120 if first else args.poll_minutes * 60)
    finally:
        LOCK.unlink(missing_ok=True)
        log(event="stop", state=state, champion=load_json(CHAMPION, {"model_path": INITIAL_CHAMPION}))


if __name__ == "__main__":
    main()
