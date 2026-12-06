"""Backtest: which signals, observable about a researcher at the end of year Y, predict what they do in Y+1?

Outcomes, one per goal, read off the atlas papers (the same 1.1M papers the map is built from):
  intake   (supervisor)   a NEW first author on their papers in Y+1 who had fewer than 3 papers before: a student joined
  hire     (job)          a NEW first author in Y+1 who already had 3+ papers, none with them: an established person joined
  collab   (collaboration) a first joint paper in Y+1 with an established author (10+ prior papers) who is not first author

Features at Y use ONLY papers dated <= Y (no leakage): output volume and growth, last-author share (PI-ness), career age,
new first authors in Y (recent hiring), departures (first authors with 2+ joint papers whose last was Y-1), active group
size, topic change, institution move, intake and hire in Y itself (habit). A logistic regression per outcome, trained on
years <= TRAIN_END and tested on the next year, gives lift by decile and a calibration table; both go to
forecast_model.json, which prospect.py applies to live prospects (features from the same paper fields, pulled fresh).

    cd pipeline && .venv/bin/python backtest.py /tmp/atlas_papers.csv            # fit, report, write forecast_model.json
Input: the CSV `\\copy` in docs/superpowers/specs/2026-12-06-forecast-design.md (paper_id, year, topic, first_author,
last_author, first_inst, last_inst, authors).
"""
import csv
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

TRAIN_END = 2024          # features at <= 2024 predict 2025; 2026 is the live year (incomplete)
MIN_PAPERS = 8            # a target has at least this many papers by Y
ESTABLISHED = 10          # prior papers that make a collaborator "established"
STUDENT_MAX_PRIOR = 2     # a new first author with <= this many prior papers is a student
FEATURES = ["papers_y", "growth", "last_share", "career_age", "new_first_y", "departures_y", "group", "new_topic",
            "moved", "intake_y", "hire_y", "collab_y", "log_papers_total"]
OUTCOMES = ("intake", "hire", "collab")


def short(u: str | None) -> str | None:
    return u.rsplit("/", 1)[-1] if u else None


def load(path: str):
    """Papers grouped by year, plus every author's per-year paper counts (for 'prior papers' at any cutoff)."""
    by_year: dict[int, list[dict]] = defaultdict(list)
    counts: dict[str, dict[int, int]] = defaultdict(lambda: defaultdict(int))
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            y = int(r["year"])
            authors = r["authors"].split()
            p = {"id": r["paper_id"], "year": y, "topic": r["topic"], "first": short(r["first_author"]), "last": short(r["last_author"]),
                 "first_inst": short(r["first_inst"]), "last_inst": short(r["last_inst"]), "authors": authors}
            by_year[y].append(p)
            for a in authors:
                counts[a][y] += 1
    return by_year, counts


def prior(counts, a: str, before_year: int) -> int:
    return sum(n for y, n in counts.get(a, {}).items() if y < before_year)


def build_panel(by_year, counts, years):
    """One row per (target, Y): features from papers <= Y, outcomes from Y+1. Targets are last authors with MIN_PAPERS."""
    # Per target: joint-paper history with every coauthor (first year, last year, count, as-first-author count), topics by year,
    # institution by year, papers by year, last-author papers by year. Built incrementally year by year, so a row at Y sees <= Y.
    joint: dict[str, dict[str, dict]] = defaultdict(lambda: defaultdict(lambda: {"first": None, "last": None, "n": 0, "as_first": 0}))
    topics: dict[str, dict[int, set]] = defaultdict(lambda: defaultdict(set))
    inst: dict[str, dict[int, str]] = defaultdict(dict)
    papers_by: dict[str, dict[int, int]] = defaultdict(lambda: defaultdict(int))
    last_by: dict[str, dict[int, int]] = defaultdict(lambda: defaultdict(int))
    first_year: dict[str, int] = {}
    # Per (target, year): the new first authors and new established collaborators that appeared (outcomes for the year before).
    new_first: dict[str, dict[int, list[tuple[str, int]]]] = defaultdict(lambda: defaultdict(list))   # (author, prior papers)
    new_collab: dict[str, dict[int, int]] = defaultdict(lambda: defaultdict(int))

    def ingest(y):
        for p in by_year.get(y, []):
            t = p["last"]
            if not t:
                continue
            first_year.setdefault(t, y)
            papers_by[t][y] += 1
            last_by[t][y] += 1
            if p["topic"]:
                topics[t][y].add(p["topic"])
            if p["last_inst"]:
                inst[t][y] = p["last_inst"]
            for a in p["authors"]:
                if a == t:
                    continue
                j = joint[t][a]
                if j["first"] is None:
                    j["first"] = y
                    if a == p["first"]:
                        new_first[t][y].append((a, prior(counts, a, y)))
                    elif prior(counts, a, y) >= ESTABLISHED:
                        new_collab[t][y] += 1
                j["last"] = y
                j["n"] += 1
                if a == p["first"]:
                    j["as_first"] += 1
        # Papers where the target is NOT last author still count toward volume and career age.
        for p in by_year.get(y, []):
            for a in p["authors"]:
                if a != p["last"]:
                    first_year.setdefault(a, y)
                    papers_by[a][y] += 1

    rows, keys = [], []
    for y in sorted(by_year):
        if y > max(years) + 1:
            break
        ingest(y)
        if y not in years:
            continue
        for t in list(last_by):
            total = sum(papers_by[t].values())
            if total < MIN_PAPERS or last_by[t].get(y, 0) + last_by[t].get(y - 1, 0) == 0:
                continue
            py, pp = papers_by[t].get(y, 0), papers_by[t].get(y - 1, 0)
            nf = new_first[t].get(y, [])
            departures = sum(1 for a, j in joint[t].items() if j["as_first"] >= 2 and j["last"] == y - 1)
            group = sum(1 for a, j in joint[t].items() if j["n"] >= 2 and j["last"] >= y - 1)
            seen_before = set().union(*(topics[t][yy] for yy in topics[t] if yy < y)) if topics[t] else set()
            moved = int(bool(inst[t].get(y)) and any(v != inst[t][y] for yy, v in inst[t].items() if y - 3 <= yy < y))
            rows.append([py, (py - pp) / max(pp, 1), last_by[t].get(y, 0) / max(py, 1), y - first_year.get(t, y),
                         len(nf), departures, group, int(bool(topics[t].get(y, set()) - seen_before)), moved,
                         sum(1 for a, k in nf if k <= STUDENT_MAX_PRIOR), sum(1 for a, k in nf if k > STUDENT_MAX_PRIOR),
                         new_collab[t].get(y, 0), math.log1p(total)])
            keys.append((t, y))
    # Outcomes: what appeared in Y+1 (ingested already because we loop to max(years)+1).
    out = {}
    for t, y in keys:
        nf = new_first[t].get(y + 1, [])
        out[(t, y)] = {"intake": int(any(k <= STUDENT_MAX_PRIOR for a, k in nf)), "hire": int(any(k > STUDENT_MAX_PRIOR for a, k in nf)),
                       "collab": int(new_collab[t].get(y + 1, 0) > 0)}
    return np.array(rows, dtype=float), keys, out


def fit(X, y):
    from sklearn.linear_model import LogisticRegression
    from sklearn.preprocessing import StandardScaler
    sc = StandardScaler().fit(X)
    m = LogisticRegression(max_iter=2000, C=1.0).fit(sc.transform(X), y)
    return sc, m


def auc(y, p):
    from sklearn.metrics import roc_auc_score
    return float(roc_auc_score(y, p)) if 0 < y.sum() < len(y) else float("nan")


def deciles(y, p):
    order = np.argsort(-p)
    bins = np.array_split(order, 10)
    return [{"decile": i + 1, "rate": float(y[b].mean()), "n": int(len(b)), "p_mean": float(p[b].mean())} for i, b in enumerate(bins)]


def lift_table(X, y, names):
    """Per binary-ish signal: outcome rate when the signal is on versus off. The readable half of the result."""
    base = float(y.mean())
    out = {}
    for i, n in enumerate(names):
        col = X[:, i]
        on = col > (0 if n in ("new_first_y", "departures_y", "new_topic", "moved", "intake_y", "hire_y", "collab_y") else np.median(col))
        if on.sum() < 50 or (~on).sum() < 50:
            continue
        out[n] = {"on": float(y[on].mean()), "off": float(y[~on].mean()), "lift": float(y[on].mean() / max(base, 1e-9)), "n_on": int(on.sum())}
    return base, out


def main(path: str):
    by_year, counts = load(path)
    years = list(range(2015, TRAIN_END + 1))   # last feature year TRAIN_END, its outcome year TRAIN_END+1
    X, keys, out = build_panel(by_year, counts, years)
    yrs = np.array([k[1] for k in keys])
    train, test = yrs < TRAIN_END, yrs == TRAIN_END
    model = {"features": FEATURES, "train_years": [int(yrs[train].min()), int(yrs[train].max())], "test_year": TRAIN_END, "outcomes": {}}
    print(f"panel: {len(keys)} target-years, {len({k[0] for k in keys})} targets, train {train.sum()} test {test.sum()}")
    for o in OUTCOMES:
        y = np.array([out[k][o] for k in keys], dtype=float)
        sc, m = fit(X[train], y[train])
        p = m.predict_proba(sc.transform(X[test]))[:, 1]
        base, lifts = lift_table(X[test], y[test], FEATURES)
        a = auc(y[test], p)
        dec = deciles(y[test], p)
        coef = dict(zip(FEATURES, (m.coef_[0] / sc.scale_).round(5).tolist()))
        intercept = float(m.intercept_[0] - np.sum(m.coef_[0] * sc.mean_ / sc.scale_))
        print(f"\n== {o}: base rate {base:.3f} · AUC {a:.3f} · top decile {dec[0]['rate']:.3f} ({dec[0]['rate'] / max(base, 1e-9):.1f}x) · bottom {dec[-1]['rate']:.3f}")
        for n, l in sorted(lifts.items(), key=lambda kv: -kv[1]["lift"]):
            print(f"   {n:<16} on {l['on']:.3f}  off {l['off']:.3f}  lift {l['lift']:.2f}x  (n_on {l['n_on']})")
        print("   coef:", {k: round(v, 3) for k, v in sorted(coef.items(), key=lambda kv: -abs(kv[1]))[:6]})
        # Size bands: the outcome rate by quartile of total output on the test year. Size is most of the signal (size-only
        # AUC 0.71 against 0.72 for everything, hire), so the page also shows the rate for groups THIS size, not just the
        # overall base rate, or every prolific group reads as "high".
        col = X[test][:, FEATURES.index("log_papers_total")]
        cuts = np.quantile(col, [0.25, 0.5, 0.75]).tolist()
        band = np.digitize(col, cuts)
        rates = [float(y[test][band == k].mean()) if (band == k).any() else base for k in range(4)]
        model["outcomes"][o] = {"base_rate": base, "auc": a, "intercept": intercept, "coef": coef, "deciles": dec, "lift": lifts,
                                "n_train": int(train.sum()), "n_test": int(test.sum()), "size_bands": {"cuts": cuts, "rates": rates}}
    Path(__file__).with_name("forecast_model.json").write_text(json.dumps(model, indent=1))
    print("\nwrote forecast_model.json")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "/tmp/atlas_papers.csv")
