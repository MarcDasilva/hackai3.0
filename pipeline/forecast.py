"""Apply forecast_model.json (fit by backtest.py) to ONE live researcher: the same features, computed from their papers of
the last few years, give the probability of each outcome in the next twelve months, with the drivers that moved it.

The features MUST be the ones backtest.py measured, defined the same way, or the lift it reports does not apply:
backtest.py's main() cross-checks `target_features` here against its panel for a sample of targets.

Papers come from the atlas (`papers` rows where author_ids contains the person) when it has them, else from OpenAlex
works with authorships; both are reduced to {year, first, last, authors, topic, last_inst}. "Prior papers" of a new
first author (student vs established) are the atlas count before that year, else OpenAlex counts_by_year.
"""
import datetime as dt
import json
import math
from collections import defaultdict
from pathlib import Path

MODEL_PATH = Path(__file__).with_name("forecast_model.json")
ESTABLISHED, STUDENT_MAX_PRIOR = 10, 2
LABEL = {"intake": "take on a new student", "hire": "bring in an established researcher (a postdoc or staff hire)",
         "collab": "start a new collaboration with an established researcher"}
GOAL_OUTCOME = {"supervisor": "intake", "job": "hire", "collaboration": "collab"}
DRIVER_TEXT = {
    "new_first_y": "new first authors this year", "departures_y": "first authors who left last year", "group": "active group size",
    "growth": "output growth", "papers_y": "papers this year", "last_share": "share as last author", "career_age": "career age",
    "new_topic": "a new topic this year", "moved": "moved institution", "intake_y": "students taken on this year",
    "hire_y": "established people brought in this year", "collab_y": "new established collaborators this year", "log_papers_total": "total output",
}


def load_model() -> dict | None:
    return json.loads(MODEL_PATH.read_text()) if MODEL_PATH.exists() else None


def target_features(target: str, papers: list[dict], y: int, prior, career_start: int | None = None, total_papers: int | None = None) -> dict:
    """Features at the end of year y from papers <= y. `prior(author, before_year)` counts an author's papers before a year.
    Mirrors backtest.build_panel row by row; keep the two in step. Live callers pass career_start and total_papers from the
    author record (the panel saw every paper since 2010; a live pull sees four years), both bounded to 2010 like the panel."""
    joint = defaultdict(lambda: {"first": None, "last": None, "n": 0, "as_first": 0})
    topics, inst, papers_by, last_by = defaultdict(set), {}, defaultdict(int), defaultdict(int)
    new_first, new_collab, first_year = defaultdict(list), defaultdict(int), None
    for p in sorted((p for p in papers if p["year"] <= y), key=lambda p: p["year"]):
        yy = p["year"]
        first_year = yy if first_year is None else min(first_year, yy)
        papers_by[yy] += 1
        if p.get("last") != target:
            continue
        last_by[yy] += 1
        if p.get("topic"):
            topics[yy].add(p["topic"])
        if p.get("last_inst"):
            inst[yy] = p["last_inst"]
        for a in p["authors"]:
            if a == target:
                continue
            j = joint[a]
            if j["first"] is None:
                j["first"] = yy
                if a == p.get("first"):
                    new_first[yy].append((a, prior(a, yy)))
                elif prior(a, yy) >= ESTABLISHED:
                    new_collab[yy] += 1
            j["last"] = yy
            j["n"] += 1
            if a == p.get("first"):
                j["as_first"] += 1
    total = total_papers if total_papers is not None else sum(papers_by.values())
    if career_start is not None:
        first_year = max(2010, career_start)
    py, pp = papers_by.get(y, 0), papers_by.get(y - 1, 0)
    nf = new_first.get(y, [])
    seen_before = set().union(*(topics[yy] for yy in topics if yy < y)) if topics else set()
    return {
        "papers_y": py, "growth": (py - pp) / max(pp, 1), "last_share": last_by.get(y, 0) / max(py, 1),
        "career_age": y - (first_year if first_year is not None else y), "new_first_y": len(nf),
        "departures_y": sum(1 for a, j in joint.items() if j["as_first"] >= 2 and j["last"] == y - 1),
        "group": sum(1 for a, j in joint.items() if j["n"] >= 2 and j["last"] >= y - 1),
        "new_topic": int(bool(topics.get(y, set()) - seen_before)),
        "moved": int(bool(inst.get(y)) and any(v != inst[y] for yy, v in inst.items() if y - 3 <= yy < y)),
        "intake_y": sum(1 for a, k in nf if k <= STUDENT_MAX_PRIOR), "hire_y": sum(1 for a, k in nf if k > STUDENT_MAX_PRIOR),
        "collab_y": new_collab.get(y, 0), "log_papers_total": math.log1p(total),
    }


def predict(model: dict, feats: dict, outcome: str) -> dict:
    """Probability for the next year, the base rate it compares to, and the three features that moved it most."""
    m = model["outcomes"][outcome]
    z = m["intercept"]
    contrib = {}
    for k, c in m["coef"].items():
        v = float(feats.get(k, 0.0))
        contrib[k] = c * v
        z += c * v
    p = 1 / (1 + math.exp(-z))
    # The rate for groups this size (quartile of total output on the test year): the fairer "typical" for a prolific group.
    sb = m.get("size_bands") or {}
    size_base = None
    if sb.get("cuts"):
        k = sum(1 for c in sb["cuts"] if float(feats.get("log_papers_total", 0)) > c)
        size_base = sb["rates"][min(k, len(sb["rates"]) - 1)]
    # Each driver's share: its contribution against the population-mean contribution is not stored, so rank by |contribution|
    # among features whose value is non-zero. ponytail: good enough to name what moved the number; SHAP later if asked.
    drivers = [{"feature": k, "value": round(float(feats.get(k, 0)), 2), "effect": round(contrib[k], 3), "text": DRIVER_TEXT.get(k, k)}
               for k in sorted(contrib, key=lambda k: -abs(contrib[k])) if feats.get(k)][:3]
    # Every term, for the "how this is calculated" card: value, weight, contribution to the log-odds, in words.
    terms = [{"feature": k, "text": DRIVER_TEXT.get(k, k), "value": round(float(feats.get(k, 0)), 3), "weight": round(c, 3), "effect": round(contrib[k], 3)}
             for k, c in sorted(m["coef"].items(), key=lambda kv: -abs(contrib[kv[0]]))]
    return {"outcome": outcome, "label": LABEL[outcome], "p": round(p, 3), "base_rate": round(m["base_rate"], 3),
            "lift": round(p / max(m["base_rate"], 1e-9), 2), "auc": round(m["auc"], 3), "horizon_months": 12, "drivers": drivers,
            "terms": terms, "intercept": round(m["intercept"], 3), "logit": round(z, 3),
            "size_base": round(size_base, 3) if size_base is not None else None, "size_lift": round(p / size_base, 2) if size_base else None,
            "size_quartile": (sum(1 for c in (sb.get("cuts") or []) if float(feats.get("log_papers_total", 0)) > c) + 1) if sb.get("cuts") else None,
            "model": {"kind": "logistic regression", "train_years": model.get("train_years"), "test_year": model.get("test_year"),
                      "n_train": m.get("n_train"), "n_test": m.get("n_test"), "top_decile": round((m.get("deciles") or [{}])[0].get("rate", 0), 3)},
            "as_of": dt.date.today().isoformat()}


def forecast_for(goal: str, target: str, papers: list[dict], prior, year: int | None = None, career_start: int | None = None, total_papers: int | None = None) -> dict | None:
    model = load_model()
    if not model or not papers:
        return None
    y = year or dt.date.today().year
    feats = target_features(target, papers, y, prior, career_start, total_papers)
    outcome = GOAL_OUTCOME.get(goal, "collab")
    out = predict(model, feats, outcome)
    out["features"] = {k: round(float(v), 3) for k, v in feats.items()}
    out["others"] = {o: predict(model, feats, o)["p"] for o in model["outcomes"] if o != outcome}
    return out
