"""Build train / dev / test / backtest sets against the stored Supabase profiles.

    uv run python -m embedding.stored_profiles  # cache researchers -> data/raw/supa_researchers.jsonl
    uv run python -m embedding.build            # [--freeze-test] once, at the first full-DB build
    uv run python -m embedding.check_splits     # must pass before training

Outputs (data/sets/):
  train.jsonl                 anchor, positive, negative_1..4 + metadata
  dev.jsonl, test.jsonl       query + gold match_author_id + match_text + corpus file
  backtest.jsonl              2025+ events (user side cut at the end of 2024)
  corpus_stored.jsonl         every cached Supabase researcher, rendered with render_stored()
  test_verified_candidates.jsonl  8 shuffled candidates per query, label=null (for labelers)
  test_verified_key.jsonl     which candidate is which (keep away from labelers)
  manifest.json

Researcher side (v4): the profile stored in Supabase today, rendered by
stored_profiles.render_stored() exactly as production embeds it. It is a
snapshot, so the as-of year check does not apply to it (the user chose this);
ID / URL / length checks still do. Training-only filters: a match's evidence
papers and any paper co-authored with the anchor are dropped from its profile.
Researcher texts in training rows also get random field dropout (role, group,
institution). Corpus texts and eval match texts are never dropped out.

User side: as-of user views from the crawl history plus LLM rewrites, as before.
Synthetic users (data/synth_queries.jsonl, train-bucket researchers only) are
added to train, capped so real events stay >= MIN_REAL_SHARE of train.

Splits: person-hash (splits.person_split), Supabase crawl only (SOURCES). Every
dev/test person is held out of train rows and the negative pool.

Training-time note: the trainer must select only
[anchor, positive, negative_1..negative_4]; every other column would be
treated as an extra input by sentence-transformers.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import shutil
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer

from . import splits as S
from .converters import to_user_view
from .events import extract, v5_relax
from .fields import UNKNOWN, field_of
from .history import History, load, norm_title
from .leakage import approx_tokens, mentions_match, text_problems
from .stored_profiles import _names, _num, _txt, load_cache, render_stored
from .views import UserEmbedView, render_query

OUT = Path("data/sets")
REWRITES = Path("data/user_rewrites.jsonl")
SYNTH = Path("data/synth_queries.jsonl")
# Fixed test snapshot for reporting across rounds (made once with --freeze-test,
# at the first full-DB build): test rows with their texts as built, plus the
# corpus file they rank against. Never rebuilt or overwritten.
FROZEN_TEST = Path("data/sets_frozen_test")
STORED_CORPUS = "corpus_stored.jsonl"
# Only Supabase researchers are indexed, searched and evaluated.
SOURCES = {"supa"}
N_NEG = 4
MINE_RANKS = (10, 100)
TFIDF_MIN_DF = 2
VERIFIED_PER_GOAL = 40
SCHEMA_VERSION = "4"
# Default floor: real events must be at least this share of train; synthetic
# rows are capped. Override with --min-real-share; the value used is recorded
# in the manifest and enforced by check_splits.
MIN_REAL_SHARE = 0.25
# Stored profiles are today's snapshot: pass this as as_of so only the ID / URL /
# length checks apply to researcher texts.
NO_YEAR_CHECK = 10_000
# Stored profiles run longer than queries (paper titles last); the model's
# max_seq_length is 384. Queries keep leakage.MAX_TOKENS (300).
MAX_RESEARCHER_TOKENS = 400
# Training-only: drop the user's Institution line from anchors with this
# probability (Waterloo shortcut). Own seeded rng per event.
USER_INST_DROP_P = 0.5


def drop_user_institution(query: str, event_id: str, p: float = USER_INST_DROP_P) -> str:
    if random.Random(f"user-inst:{event_id}").random() >= p:
        return query
    return "\n".join(line for line in query.split("\n") if not line.startswith("Institution:"))


def random_stored_drop(rng: random.Random) -> frozenset[str]:
    """Researcher-side field dropout for training texts (same rates as views.random_drop)."""
    out = {f for f in ("role_inferred", "group") if rng.random() < 0.3}
    if rng.random() < 0.5:
        out |= {"institution", "past_institutions"}
    return frozenset(out)


def researcher_problems(text: str) -> list[str]:
    """ID / URL checks, and a length limit of MAX_RESEARCHER_TOKENS (no as-of year check)."""
    probs = [p for p in text_problems(text, NO_YEAR_CHECK) if p != "too long"]
    if approx_tokens(text) > MAX_RESEARCHER_TOKENS:
        probs.append("too long")
    return probs


def _pid(x) -> str:
    """W123 from either 'W123' or 'https://openalex.org/W123'."""
    return str(x or "").rstrip("/").rsplit("/", 1)[-1]


def _leads_group(r: dict) -> bool:
    role = _txt(r.get("role_inferred")).lower()
    st = r.get("students")
    st = len(st) if isinstance(st, list) else st
    h = int(_num(r.get("h_index")).replace(",", "") or 0)
    return (any(k in role for k in ("professor", "principal", "pi", "lead", "head", "director", "senior"))
            or (isinstance(st, (int, float)) and not isinstance(st, bool) and st > 0) or st is True or h >= 15)


def _stage(r: dict) -> str:
    h = int(_num(r.get("h_index")).replace(",", "") or 0)
    return "senior" if h >= 30 else "mid-career" if h >= 12 else "early-career"


def stored_field(row: dict, h: History | None = None) -> str:
    rt = row.get("research_topics") or []
    if rt and isinstance(rt[0], dict) and _txt(rt[0].get("field")):
        return _txt(rt[0]["field"])
    if h is not None and h.indexed(row["author_id"]):
        return field_of(h, row["author_id"], NO_YEAR_CHECK)
    return UNKNOWN


def match_drop_ids(row: dict, event: dict, h: History) -> tuple[frozenset[str], bool]:
    """Raw paper_id values to drop from the match's stored recent_papers: the event's
    evidence papers and anything co-authored with the anchor. Second value is False
    if such a paper is listed without a paper_id (it can't be dropped -> drop the row)."""
    evidence = {_pid(x) for x in event.get("evidence") or ()}
    bad_titles = {norm_title(h.paper_by_id[p].title) for p in evidence if p in h.paper_by_id}
    drop, ok = set(), True
    for p in row.get("recent_papers") or []:
        if not isinstance(p, dict):
            continue
        pid = _pid(p.get("paper_id"))
        paper = h.paper_by_id.get(pid)
        joint = pid in evidence or (paper is not None and event["anchor_id"] in paper.author_ids)
        if not joint and _txt(p.get("title")) and norm_title(_txt(p["title"])) in bad_titles:
            joint = True
        if joint:
            if p.get("paper_id"):
                drop.add(p["paper_id"])
            else:
                ok = False
    return frozenset(drop), ok


class StoredPool:
    """Every cached Supabase researcher, rendered once with render_stored()."""

    def __init__(self, cache: dict[str, dict], h: History | None = None, min_df: int | None = None):
        self.ids = sorted(cache)
        self.texts = [render_stored(cache[a]) for a in self.ids]
        self.pos = {a: i for i, a in enumerate(self.ids)}
        self.field = {a: stored_field(cache[a], h) for a in self.ids}
        self.topics = {a: _names(cache[a].get("research_topics") or cache[a].get("topics"), 6) for a in self.ids}
        self.stage = {a: _stage(cache[a]) for a in self.ids}
        self.leads = {a: _leads_group(cache[a]) for a in self.ids}
        self.vec = TfidfVectorizer(sublinear_tf=True, min_df=min_df or TFIDF_MIN_DF, ngram_range=(1, 2), max_features=200_000)
        self.X = self.vec.fit_transform(self.texts)
        self.by_topic: dict[str, list[str]] = defaultdict(list)
        for a, t in self.topics.items():
            if t:
                self.by_topic[t[0]].append(a)

    def text(self, aid: str) -> str:
        return self.texts[self.pos[aid]]

    def ranked(self, query: str, k: int) -> list[str]:
        s = (self.X @ self.vec.transform([query]).T).toarray().ravel()
        top = np.argpartition(-s, min(k, len(s) - 1))[:k]
        return [self.ids[i] for i in top[np.argsort(-s[top])]]


def _partners(events: list[dict]) -> dict[str, set[str]]:
    p: dict[str, set[str]] = defaultdict(set)
    for e in events:
        p[e["anchor_id"]].add(e["match_author_id"])
        p[e["match_author_id"]].add(e["anchor_id"])
    return p


def _negatives(goal: str, match: str, user_text: str, pool: StoredPool, banned: set[str],
               rng: random.Random) -> list[tuple[str, str]]:
    """[(author_id, neg_kind)] * N_NEG, or [] if the pool can't supply them."""
    ok = lambda a: a not in banned and a != match  # noqa: E731
    picked: list[tuple[str, str]] = []
    lo, hi = MINE_RANKS
    mined = [a for a in pool.ranked(user_text, hi)[lo:] if ok(a)]
    rng.shuffle(mined)
    mt = pool.topics.get(match) or []
    same_topic = [a for a in pool.by_topic.get(mt[0], ()) if ok(a)] if mt else []
    if goal in ("supervisor", "job"):
        # wrong seniority: same area, but doesn't lead a group
        senior_wrong = [a for a in same_topic if not pool.leads[a]]
    else:
        senior_wrong = [a for a in same_topic if pool.stage[a] != pool.stage.get(match)]
    adjacent = [a for t in mt[1:] for a in pool.by_topic.get(t, ()) if ok(a) and pool.topics[a][0] != mt[0]]

    def take(cands: list[str], kind: str, n: int) -> None:
        have = {x for x, _ in picked}
        cands = list(dict.fromkeys(c for c in cands if c not in have))
        for a in rng.sample(cands, min(n, len(cands))):
            picked.append((a, kind))

    take(mined, "mined", 2)
    take(senior_wrong, "rule_seniority", 1)
    take(adjacent, "rule_adjacent", 1)
    take(mined, "mined", N_NEG - len(picked))  # top up if a rule pool was empty
    return picked if len(picked) == N_NEG else []


def load_rewrites(path: Path = REWRITES) -> dict[str, str]:
    """event_id -> LLM-rewritten user text, re-rendered from the stored view so
    the text always matches the current render_query(). Later rows win."""
    out: dict[str, str] = {}
    if not path.exists():
        return out
    with path.open(encoding="utf-8") as f:
        for line in f:
            try:
                r = json.loads(line)
                out[r["event_id"]] = render_query(UserEmbedView.model_validate(r["view"]))
            except (json.JSONDecodeError, KeyError, ValueError):
                continue  # partial last line or a row from an older schema
    return out


def load_synth(path: Path = SYNTH) -> list[dict]:
    if not path.exists():
        return []
    out: dict[str, dict] = {}
    with path.open(encoding="utf-8") as f:
        for line in f:
            try:
                r = json.loads(line)
                out[r["synth_id"]] = r
            except (json.JSONDecodeError, KeyError):
                continue
    return [out[k] for k in sorted(out)]


def cap_synth(rows: list[dict], n_real: int, min_real_share: float = MIN_REAL_SHARE) -> list[dict]:
    """Keep at most n_real * (1 - share) / share synthetic rows, chosen by a fixed hash."""
    cap = int(n_real * (1 - min_real_share) / min_real_share)
    if len(rows) <= cap:
        return rows
    key = lambda r: hashlib.sha1(f"synth-cap:{r['event_id']}".encode()).hexdigest()  # noqa: E731
    keep = {r["event_id"] for r in sorted(rows, key=key)[:cap]}
    return [r for r in rows if r["event_id"] in keep]


def build(min_real_share: float = MIN_REAL_SHARE, relaxed: bool = False) -> dict:
    if not 0 < min_real_share <= 1:
        raise ValueError(f"min_real_share must be in (0, 1], got {min_real_share}")
    cache = load_cache()
    print(f"{len(cache)} stored researcher profiles")
    h = load(sources=SOURCES)
    rewrites = load_rewrites(REWRITES)
    print(f"{len(rewrites)} LLM user rewrites loaded")
    events = extract(h, v5_relax(cache)) if relaxed else extract(h)
    split_stats: dict = {}
    split = S.assign_by_person(events, stats=split_stats)
    # Every dev/test person is held out of train rows and the negative pool.
    held_out = {a for a in set(h.by_author) | set(cache) if S.person_split(a) != "train"}
    partners = _partners(events)

    # Backtest: user side cut at the end of EVAL_MAX_YEAR.
    for e in split["backtest"]:
        e["as_of_year"] = S.EVAL_MAX_YEAR + 1
        e["as_of"] = f"{e['as_of_year']}-01-01"

    pool = StoredPool(cache, h)
    corpus_problems = Counter(p.split(":")[0] for t in pool.texts for p in researcher_problems(t))

    OUT.mkdir(parents=True, exist_ok=True)
    drops: Counter[str] = Counter()
    counts: Counter[tuple[str, str, str]] = Counter()
    field_counts: Counter[tuple[str, str]] = Counter()
    neg_kinds: Counter[str] = Counter()
    user_source: Counter[str] = Counter()
    same_inst: dict[str, list[int]] = defaultdict(lambda: [0, 0])

    def _inst_hit(key: str, user_inst, aid: str) -> None:
        r_inst = _txt(cache[aid].get("institution"))
        if user_inst is not None and r_inst:
            same_inst[key][0] += user_inst.name.lower() == r_inst.lower()
            same_inst[key][1] += 1

    kept: dict[str, list[dict]] = defaultdict(list)

    for name, rows in split.items():
        for e in rows:
            y, m = e["as_of_year"], e["match_author_id"]
            if m not in cache:
                drops[f"{name}:match_not_stored"] += 1
                continue
            uv = to_user_view(h, e)
            if uv is None:
                drops[f"{name}:no_view"] += 1
                continue
            drop_ids, removable = match_drop_ids(cache[m], e, h)
            if not removable:
                drops[f"{name}:joint_paper_without_id"] += 1
                continue
            match_titles = [a.paper.title for a in h.all(m)] + [
                _txt(p.get("title")) for p in cache[m].get("recent_papers") or [] if isinstance(p, dict)]
            q, src = render_query(uv), "template"
            if (rw := rewrites.get(e["event_id"])) is not None:
                if text_problems(rw, y) or mentions_match(rw, match_titles):
                    user_source["llm_rejected"] += 1
                else:
                    q, src = rw, "llm"
            match_text = render_stored(cache[m], drop_paper_ids=drop_ids)
            probs = text_problems(q, y) + researcher_problems(match_text)
            if mentions_match(q, match_titles):
                probs.append("user mentions match")
            if probs:
                drops[f"{name}:{probs[0].split(':')[0]}"] += 1
                continue
            row = {k: e[k] for k in ("event_id", "goal_type", "anchor_id", "match_author_id", "event_year", "as_of",
                                     "as_of_year", "evidence", "source", "domain")}
            row["split"] = name
            row["field"] = pool.field[m]
            row["user_source"] = src
            if name in ("dev", "test"):
                held = [r for r, a in (("anchor", e["anchor_id"]), ("match", m)) if S.person_split(a) == name]
                row["held_out_side"] = "both" if len(held) == 2 else held[0]

            if name == "train":
                rng = random.Random(e["event_id"])
                banned = held_out | partners[e["anchor_id"]] | {e["anchor_id"], m}
                negs = _negatives(e["goal_type"], m, q, pool, banned, rng)
                if not negs:
                    drops["train:no_negatives"] += 1
                    continue
                neg_texts = [render_stored(cache[a], drop_fields=random_stored_drop(rng)) for a, _ in negs]
                if any(researcher_problems(t) for t in neg_texts):
                    drops["train:negative_problem"] += 1
                    continue
                out = {"anchor": drop_user_institution(q, e["event_id"]),
                       "positive": render_stored(cache[m], drop_paper_ids=drop_ids, drop_fields=random_stored_drop(rng))}
                for i, t in enumerate(neg_texts, 1):
                    out[f"negative_{i}"] = t
                out |= row | {"negative_ids": [a for a, _ in negs], "neg_kinds": [k for _, k in negs]}
                neg_kinds.update(k for _, k in negs)
                _inst_hit("train/user~match", uv.institution, m)
                for a, _ in negs:
                    _inst_hit("train/user~negative", uv.institution, a)
            else:
                out = {"query": q, "match_text": match_text} | row | {"corpus": STORED_CORPUS}
                _inst_hit(f"{name}/user~match", uv.institution, m)
            user_source[f"{name}:{src}"] += 1
            kept[name].append(out)
            counts[(name, e["domain"], e["goal_type"])] += 1
            field_counts[(name, row["field"])] += 1

    # Synthetic users -> train only, for train-bucket researchers.
    synth_rows = []
    for s in load_synth(SYNTH):
        rid = s.get("researcher_id")
        if rid not in cache or S.person_split(rid) != "train":
            drops["synthetic:not_train_researcher"] += 1
            continue
        if text_problems(s["text"], NO_YEAR_CHECK):
            drops["synthetic:text_problem"] += 1
            continue
        rng = random.Random(s["synth_id"])
        negs = _negatives(s["goal_type"], rid, s["text"], pool, held_out | {rid}, rng)
        if not negs:
            drops["synthetic:no_negatives"] += 1
            continue
        out = {"anchor": s["text"], "positive": render_stored(cache[rid], drop_fields=random_stored_drop(rng))}
        for i, (a, _) in enumerate(negs, 1):
            out[f"negative_{i}"] = render_stored(cache[a], drop_fields=random_stored_drop(rng))
        if any(researcher_problems(out[k]) for k in out if k != "anchor"):
            drops["synthetic:researcher_problem"] += 1
            continue
        out |= {"event_id": s["synth_id"], "goal_type": s["goal_type"], "anchor_id": s["synth_id"],
                "match_author_id": rid, "event_year": None, "as_of": None, "as_of_year": None, "evidence": [],
                "source": "synthetic", "domain": "supa", "split": "train", "field": pool.field[rid],
                "user_source": "synthetic", "negative_ids": [a for a, _ in negs], "neg_kinds": [k for _, k in negs]}
        synth_rows.append(out)
    n_synth_available = len(synth_rows)
    synth_rows = cap_synth(synth_rows, len(kept["train"]), min_real_share)
    for r in synth_rows:
        neg_kinds.update(r["neg_kinds"])
        counts[("train", "synthetic", r["goal_type"])] += 1
        field_counts[("train", r["field"])] += 1
    user_source["train:synthetic"] = len(synth_rows)
    kept["train"] += synth_rows

    for name in ("train", "dev", "test", "backtest"):
        _write(OUT / f"{name}.jsonl", kept[name])
    _write(OUT / STORED_CORPUS, [{"author_id": a, "text": t, "domain": "supa", "field": pool.field[a],
                                  "stage": pool.stage[a], "leads_group": pool.leads[a]}
                                 for a, t in zip(pool.ids, pool.texts)])
    for old in OUT.glob("corpus_[0-9]*.jsonl"):  # per-year pools from older builds
        old.unlink()

    _verified_candidates(kept["test"], pool)

    n_real = sum(1 for r in kept["train"] if r["user_source"] != "synthetic")
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "split_mode": "person-hash (v3)",
        "researcher_text": "stored Supabase profile (render_stored), today's snapshot; no as-of year check",
        "sources": sorted(SOURCES),
        "eval_max_year": S.EVAL_MAX_YEAR,
        "data_window": [h.data_start, h.data_end],
        "papers_after_dedupe": len(h.papers),
        "stored_profiles": len(cache),
        "events_extracted": Counter(e["goal_type"] for e in events),
        "counts": {f"{s}/{d}/{g}": n for (s, d, g), n in sorted(counts.items())},
        "min_real_share": min_real_share,
        "relaxed_events": relaxed,
        "train_mix": {"real": n_real, "synthetic": len(synth_rows), "synthetic_available": n_synth_available,
                      "real_share": round(n_real / max(1, len(kept["train"])), 3)},
        "dropped": dict(sorted(drops.items())),
        "neg_kinds": dict(neg_kinds),
        "held_out_people": len(held_out),
        "corpus_sizes": {STORED_CORPUS: len(pool.ids)},
        "corpus_text_problems": dict(corpus_problems),
        "user_source": dict(sorted(user_source.items())),
        "split_stats": split_stats,
        "field_counts": {f"{s}/{f}": n for (s, f), n in sorted(field_counts.items())},
        "same_institution_rate": {k: round(h_ / n, 3) for k, (h_, n) in sorted(same_inst.items()) if n},
        "same_institution_n": {k: n for k, (_, n) in sorted(same_inst.items())},
        "negatives": "TF-IDF ranks 10-100 + rule_seniority + rule_adjacent, from the stored pool",
    }
    (OUT / "manifest.json").write_text(json.dumps(manifest, indent=2, default=str))
    return manifest


def _verified_candidates(test_rows: list[dict], pool: StoredPool) -> None:
    """8 shuffled candidates per query for human grading; the key is written separately."""
    by_goal: dict[str, list[dict]] = defaultdict(list)
    for r in test_rows:
        by_goal[r["goal_type"]].append(r)
    cand_rows, key_rows = [], []
    for goal, rows in sorted(by_goal.items()):
        rng = random.Random(f"verified:{goal}")
        for r in rng.sample(rows, min(VERIFIED_PER_GOAL, len(rows))):
            ban = {r["anchor_id"], r["match_author_id"]}
            cands = [(r["match_author_id"], "history_match")]
            top = [a for a in pool.ranked(r["query"], 20) if a not in ban]
            cands += [(a, "base_top20") for a in top[:3]]
            neg = _negatives(goal, r["match_author_id"], r["query"], pool, ban | {a for a, _ in cands}, rng)
            cands += [(a, k) for a, k in neg if k.startswith("rule")][:2]
            rest = [a for a in rng.sample(pool.ids, min(50, len(pool.ids))) if a not in {c for c, _ in cands} | ban]
            cands += [(a, "random") for a in rest[: 8 - len(cands)]]
            rng.shuffle(cands)
            text = lambda a: r["match_text"] if a == r["match_author_id"] else pool.text(a)  # noqa: E731
            cand_rows.append({
                "event_id": r["event_id"], "goal_type": goal, "query": r["query"],
                "candidates": [{"cand_id": f"c{i}", "text": text(a), "label": None, "reason_code": None}
                               for i, (a, _) in enumerate(cands, 1)],
            })
            key_rows.append({"event_id": r["event_id"],
                             "key": {f"c{i}": {"author_id": a, "kind": k} for i, (a, k) in enumerate(cands, 1)}})
    _write(OUT / "test_verified_candidates.jsonl", cand_rows)
    _write(OUT / "test_verified_key.jsonl", key_rows)


def _write(path: Path, rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def freeze_test(src: Path = OUT, dst: Path = FROZEN_TEST) -> dict:
    """Copy test.jsonl and the corpus files it uses into `dst`. Refuses to overwrite."""
    if dst.exists():
        raise SystemExit(f"{dst} already exists; a frozen test set is never overwritten")
    rows = [json.loads(l) for l in (src / "test.jsonl").open(encoding="utf-8")]
    corpora = sorted({r["corpus"] for r in rows})
    tmp = dst.with_name(dst.name + ".tmp")
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True)
    shutil.copy2(src / "test.jsonl", tmp / "test.jsonl")
    for c in corpora:
        shutil.copy2(src / c, tmp / c)
    man = json.loads((src / "manifest.json").read_text())
    info = {
        "frozen_from_manifest": {k: man.get(k) for k in ("schema_version", "split_mode", "sources", "split_stats",
                                                         "papers_after_dedupe", "stored_profiles", "corpus_sizes")},
        "rows": len(rows),
        "corpora": corpora,
        "note": "Fixed texts and corpora. Evaluate test.jsonl here against these corpus files only.",
    }
    (tmp / "frozen.json").write_text(json.dumps(info, indent=2, default=str))
    tmp.rename(dst)  # appears complete or not at all
    return info


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--freeze-test", action="store_true",
                    help=f"after building, copy test + its corpora to {FROZEN_TEST} (once)")
    ap.add_argument("--min-real-share", type=float, default=MIN_REAL_SHARE,
                    help=f"floor on the real-event share of train; caps synthetic rows (default {MIN_REAL_SHARE})")
    ap.add_argument("--relaxed", action="store_true",
                    help="v5 event rules: both directions, history-less stored matches, >=2 prior papers, "
                         "career gap <=10, every job move (see events.Relax)")
    ap.add_argument("--out", type=Path, default=OUT, help=f"output directory (default {OUT})")
    args = ap.parse_args()
    OUT = args.out
    if args.freeze_test and OUT != Path("data/sets"):
        raise SystemExit("--freeze-test only with the default output directory")
    m = build(min_real_share=args.min_real_share, relaxed=args.relaxed)
    if args.freeze_test:
        print("frozen test:", json.dumps(freeze_test(), default=str))
    print(json.dumps({k: m[k] for k in ("counts", "min_real_share", "train_mix", "dropped", "neg_kinds", "user_source", "split_stats",
                                         "corpus_text_problems", "same_institution_rate", "corpus_sizes")},
                     indent=2, default=str))
