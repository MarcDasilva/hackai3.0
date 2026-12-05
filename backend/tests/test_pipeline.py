"""Tests for the split rules, leakage checks and as_of handling on a tiny synthetic history."""

import json
from collections import Counter

from embedding import splits as S
from embedding.converters import to_researcher_view, to_user_view
from embedding.events import collaboration_events, supervisor_events
from embedding.history import load
from embedding.leakage import mentions_match, text_problems
from embedding.views import render_query, render_researcher


def _w(wid, year, authors, title=None, topic="Graph Learning"):
    return {
        "id": wid, "title": title or f"Paper n{wid[1:]} about graphs and molecules", "year": year,
        "type": "article", "venue": "Venue", "primary_topic": topic, "topics": [topic, "Other Topic"],
        "authors": [{"id": a, "pos": p, "inst": [{"name": inst, "country": "US"}]} for a, p, inst in authors],
    }


def _history(tmp_path, works):
    d = tmp_path / "raw"
    d.mkdir()
    (d / "x.jsonl").write_text("\n".join(json.dumps(w) for w in works), encoding="utf-8")
    return load(d)


def _prof_works():
    # Senior PI "P" publishes from 2014 (window start) as last author.
    ws = [_w(f"W1{y}{i}", y, [(f"X{y}{i}", "first", "MIT"), ("P", "last", "MIT")]) for y in range(2014, 2019) for i in range(2)]
    # Student "S" first appears 2020 with two papers under P.
    ws += [_w("W900", 2020, [("S", "first", "MIT"), ("P", "last", "MIT")], title="Student first paper on molecules graphs"),
           _w("W901", 2021, [("S", "first", "MIT"), ("P", "last", "MIT")])]
    return ws


def test_supervisor_event_and_as_of(tmp_path):
    h = _history(tmp_path, _prof_works())
    ev = [e for e in supervisor_events(h) if e["anchor_id"] == "S"]
    assert len(ev) == 1 and ev[0]["match_author_id"] == "P"
    assert ev[0]["event_year"] == 2020 and ev[0]["as_of_year"] == 2019

    e = ev[0] | {"goal_type": "supervisor"}
    uv = to_user_view(h, e)
    q = render_query(uv)
    assert "Student first paper" not in q  # joint work with the match is never shown
    assert uv.has_papers is False
    rv = to_researcher_view(h, "P", e["as_of_year"])
    assert all(p.year < 2019 for p in rv.recent_papers)
    assert not text_problems(render_researcher(rv), e["as_of_year"])


def test_collaboration_requires_no_earlier_joint_work(tmp_path):
    ws = [_w(f"WA{i}", 2015 + i, [("A", "first", "MIT")]) for i in range(3)]
    ws += [_w(f"WB{i}", 2015 + i, [("B", "first", "CMU")]) for i in range(3)]
    ws += [_w("WJ1", 2019, [("A", "first", "MIT"), ("B", "last", "CMU")]),
           _w("WJ2", 2020, [("A", "first", "MIT"), ("B", "last", "CMU")])]
    ev = collaboration_events(_history(tmp_path, ws))
    assert len(ev) == 1 and ev[0]["event_year"] == 2019


def _e(goal, a, m, y):
    return {"event_id": f"{goal}{a}{m}", "goal_type": goal, "anchor_id": a, "match_author_id": m, "event_year": y}


def test_person_rule_keeps_test_people_out_of_train_and_dev():
    events = [_e("collaboration", f"a{i}", f"m{i}", 2024) for i in range(20)]
    events += [_e("collaboration", f"a{i}", "zz", 2020) for i in range(20)]  # train rows touching eval people
    events += [_e("collaboration", "fresh1", "fresh2", 2021)]
    sp, held = S.assign(events, per_goal=5)
    test_p = {p for e in sp["test"] for p in (e["anchor_id"], e["match_author_id"])}
    dev_p = {p for e in sp["dev"] for p in (e["anchor_id"], e["match_author_id"])}
    train_p = {p for e in sp["train"] for p in (e["anchor_id"], e["match_author_id"])}
    assert not test_p & train_p and not dev_p & train_p and not test_p & dev_p
    assert any(e["anchor_id"] == "fresh1" for e in sp["train"])
    assert len(sp["test"]) == 5 and len(sp["dev"]) == 5


def test_time_rule_and_backtest():
    events = [_e("collaboration", "a", "b", 2025), _e("collaboration", "c", "d", 2023)]
    sp, _ = S.assign(events)
    assert [e["event_year"] for e in sp["backtest"]] == [2025]
    assert all(e["event_year"] <= S.TRAIN_MAX_YEAR for e in sp["train"])


def test_hub_events_not_eligible_for_eval():
    events = [_e("collaboration", f"x{i}", "hub", 2020) for i in range(10)]
    events += [_e("collaboration", "y", "hub", 2024), _e("collaboration", "p", "q", 2024), _e("collaboration", "r", "s", 2024)]
    sp, _ = S.assign(events, max_hub_cost=6)
    assert all("hub" not in (e["anchor_id"], e["match_author_id"]) for e in sp["test"] + sp["dev"])
    assert sum(e["match_author_id"] == "hub" for e in sp["train"]) == 10


def test_leakage_checks():
    assert text_problems('"Paper" (2023, X)', 2023)
    assert not text_problems('"Paper" (2022, X)', 2023)
    assert text_problems("see https://example.com", 2030)
    assert text_problems("author A5012345678", 2030)
    assert text_problems("word " * 400, 2030)
    assert mentions_match('Work: "A Long Title About Graph Neural Nets"', ["A long title about graph neural nets"])


# ---------------------------------------------------------------- supa merge

def _write_raw(tmp_path, files: dict[str, list[dict]], expanded=()):
    d = tmp_path / "raw2"
    d.mkdir()
    for name, ws in files.items():
        (d / name).write_text("\n".join(json.dumps(w) for w in ws), encoding="utf-8")
    if expanded:
        (d / "supa_expanded.txt").write_text("\n".join(expanded))
    return load(d)


def test_censoring_is_per_source_and_domains(tmp_path):
    old = _w("W1", 1995, [("E", "first", "UW"), ("N", "last", "UW")], topic="Biomed")
    scoped = _w("W2", 2014, [("G", "first", "MIT")])
    both = _w("W3", 2016, [("G", "first", "MIT"), ("E", "last", "UW")])
    h = _write_raw(tmp_path, {"supa_1995.jsonl": [old], "gnn_2014.jsonl": [scoped],
                              "gnn_2016.jsonl": [both], "supa_2016.jsonl": [both]}, expanded=["E"])
    assert h.window_start == 2014 and h.data_start == 1995
    assert not h.censored("E")          # expanded: full history
    assert not h.indexed("N")           # crawl co-author, not expanded: no history kept
    assert h.censored("G")              # first visible paper at the scope window start
    assert h.paper_by_id["W1"].domain == "supa"
    assert h.paper_by_id["W3"].domain == "ml"  # in an OpenAlex scope as well
    assert h.paper_by_id["W3"].sources == frozenset({"gnn", "supa"})


def test_pinned_events_stay_and_new_domain_gets_eval():
    ml = [_e("collaboration", f"a{i}", f"m{i}", 2024) | {"domain": "ml"} for i in range(10)]
    supa = [_e("collaboration", f"s{i}", f"t{i}", 2024) | {"domain": "supa"} for i in range(10)]
    pinned = {ml[0]["event_id"]: "test", ml[1]["event_id"]: "dev", "gone": "test"}
    stats = {}
    sp, _ = S.assign(ml + supa, pinned=pinned, stats=stats)
    ml_eval = [e for e in sp["test"] + sp["dev"] if e["domain"] == "ml"]
    assert {e["event_id"] for e in ml_eval} == {ml[0]["event_id"], ml[1]["event_id"]}  # no new ml eval
    assert sum(e["domain"] == "supa" for e in sp["test"]) == 5
    assert stats["pinned_missing"]["no_longer_extracted"] == ["gone"]


def test_crosscheck_counts(monkeypatch):
    from embedding.crosscheck_supervisors import crosscheck

    class H:  # minimal stand-in for History
        by_author = {"S": [], "P": [], "X": []}
        paper_by_id = {}
        def full_history(self, a): return a == "S"
    import embedding.crosscheck_supervisors as C
    monkeypatch.setattr(C, "supervisor_events", lambda h: [])
    r = crosscheck(H(), [{"student_id": "S", "supervisor_id": "P", "first_joint_year": 2019},
                         {"student_id": "Q", "supervisor_id": "P", "first_joint_year": 2019}])
    assert r["their_edges_both_people_known"] == 1 and r["agree"] == 0
    assert r["recall_of_theirs_full_history"] == 0.0


def test_non_expanded_crawl_coauthors_are_not_indexed(tmp_path):
    w = _w("W1", 2010, [("E", "first", "UW"), ("N", "last", "UW")])
    h = _write_raw(tmp_path, {"supa_2010.jsonl": [w]}, expanded=["E"])
    assert h.indexed("E") and not h.indexed("N")
    assert h.joint_first_year("E", "N") is None
    assert h.paper_by_id["W1"].author_ids == ("E", "N")  # still listed on the paper


def test_empty_topic_list_falls_back_to_primary_topic(tmp_path):
    w = _w("W1", 2010, [("E", "first", "UW")]) | {"topics": [], "primary_topic": "Biomed"}
    h = _write_raw(tmp_path, {"supa_2010.jsonl": [w]}, expanded=["E"])
    assert h.paper_by_id["W1"].topics == ("Biomed",)


def test_people_of_vanished_pinned_events_stay_held_out():
    events = [_e("collaboration", "x", "y", 2020) | {"domain": "ml"},   # train event of vanished test people
              _e("collaboration", "p", "q", 2024) | {"domain": "ml"}]
    pinned = {"gone": "test", events[1]["event_id"]: "dev"}
    sp, held = S.assign(events, pinned=pinned, pinned_people={"test": {"x", "y"}, "dev": {"p", "q"}})
    assert not sp["train"] and {"x", "y", "p", "q"} <= held


def test_split_membership_is_stable_when_data_grows():
    base = [_e("collaboration", f"s{i}", f"t{i}", 2024) | {"domain": "supa"} for i in range(40)]
    sp1, _ = S.assign(base)
    frozen = {e["event_id"]: s for s in ("dev", "test") for e in sp1[s]}
    people = {s: {p for e in sp1[s] for p in (e["anchor_id"], e["match_author_id"])} for s in ("dev", "test")}
    grown = base + [_e("collaboration", f"n{i}", f"o{i}", 2024) | {"domain": "supa"} for i in range(60)]
    sp2, _ = S.assign(grown, pinned=frozen, pinned_people=people)
    for s in ("dev", "test"):
        assert {e["event_id"] for e in sp2[s]} == {i for i, x in frozen.items() if x == s}


def test_user_institution_dropout_is_deterministic_and_balanced():
    from embedding.build import drop_user_institution
    q = 'Goal: collaboration — "x"\nStage: senior\nInstitution: University of Waterloo, CA'
    outs = [drop_user_institution(q, f"e{i}") for i in range(2000)]
    dropped = sum("Institution:" not in o for o in outs)
    assert 900 < dropped < 1100
    assert outs == [drop_user_institution(q, f"e{i}") for i in range(2000)]
    assert all(o.startswith("Goal:") and "Stage: senior" in o for o in outs)


# ---------------------------------------------------------------- v3: supa-only person split

def test_person_split_is_fixed_and_roughly_15_15_70():
    ids = [f"A{i}" for i in range(20000)]
    c = Counter(S.person_split(a) for a in ids)
    assert 0.13 < c["test"] / 20000 < 0.17 and 0.13 < c["dev"] / 20000 < 0.17
    assert [S.person_split(a) for a in ids[:100]] == [S.person_split(a) for a in ids[:100]]


def test_assign_by_person_rules_and_stability():
    ids = [f"P{i}" for i in range(400)]
    events = [_e("collaboration", ids[i], ids[i + 1], 2010 + i % 15) for i in range(0, 398, 2)]
    events.append(_e("collaboration", "Z1", "Z2", 2026))
    sp = S.assign_by_person(events)
    assert [e["event_year"] for e in sp["backtest"]] == [2026]
    for e in sp["train"]:
        assert S.person_split(e["anchor_id"]) == S.person_split(e["match_author_id"]) == "train"
    for name, other in (("dev", "test"), ("test", "dev")):
        for e in sp[name]:
            parts = {S.person_split(e["anchor_id"]), S.person_split(e["match_author_id"])}
            assert name in parts and other not in parts
    # adding data never moves an existing event to another split
    more = events + [_e("collaboration", f"Q{i}", f"R{i}", 2015) for i in range(300)]
    sp2 = S.assign_by_person(more)
    before = {e["event_id"]: s for s in sp for e in sp[s]}
    after = {e["event_id"]: s for s in sp2 for e in sp2[s]}
    assert all(after[i] == s for i, s in before.items())


def test_load_sources_filter_and_field_of(tmp_path):
    from embedding.fields import UNKNOWN, field_of

    supa = _w("W1", 2010, [("E", "first", "UW")], topic="Advanced Graph Neural Networks")
    other = _w("W2", 2010, [("G", "first", "MIT")])
    d = tmp_path / "raw3"
    d.mkdir()
    (d / "supa_2010.jsonl").write_text(json.dumps(supa), encoding="utf-8")
    (d / "gnn_2010.jsonl").write_text(json.dumps(other), encoding="utf-8")
    (d / "supa_expanded.txt").write_text("E")
    h = load(d, sources={"supa"})
    assert set(h.paper_by_id) == {"W1"} and h.indexed("E") and not h.indexed("G")
    assert field_of(h, "E", 2011) == "Computer Science"
    assert field_of(h, "E", 2010) == UNKNOWN  # nothing before as_of


def test_freeze_test_copies_once_and_check_frozen(tmp_path):
    from embedding.build import freeze_test
    from embedding.check_splits import check_frozen

    src = tmp_path / "sets"
    src.mkdir()
    a = next(f"A{i}" for i in range(1000) if S.person_split(f"A{i}") == "test")
    b = next(f"B{i}" for i in range(1000) if S.person_split(f"B{i}") == "train")
    row = {"event_id": "e1", "anchor_id": a, "match_author_id": b, "held_out_side": "anchor", "corpus": "corpus_2020.jsonl"}
    (src / "test.jsonl").write_text(json.dumps(row) + "\n")
    (src / "corpus_2020.jsonl").write_text(json.dumps({"author_id": b, "text": "x"}) + "\n")
    (src / "manifest.json").write_text("{}")
    dst = tmp_path / "frozen"
    info = freeze_test(src, dst)
    assert info["rows"] == 1 and (dst / "corpus_2020.jsonl").exists()
    import pytest
    with pytest.raises(SystemExit):
        freeze_test(src, dst)
    assert check_frozen(dst, src) == []
    (src / "train.jsonl").write_text(json.dumps({"anchor_id": a, "match_author_id": "Z", "negative_ids": []}) + "\n")
    assert any("appear in train" in e for e in check_frozen(dst, src))


# ---------------------------------------------------------------- v4: stored Supabase profiles

def _ids_in(split, prefix, n):
    out, i = [], 0
    while len(out) < n:
        if S.person_split(f"{prefix}{i}") == split:
            out.append(f"{prefix}{i}")
        i += 1
    return out


def _stored(aid, topic, field, papers=(), inst="Univ X", h=20):
    return {"author_id": aid, "display_name": "Secret Name", "institution": inst, "h_index": h,
            "role_inferred": "Professor", "research_topics": [{"display_name": topic, "subfield": "Sub", "field": field}],
            "recent_papers": [{"paper_id": pid, "title": t, "year": 2026, "venue": "Journal"} for pid, t in papers]}


def test_stored_build_end_to_end(tmp_path, monkeypatch):
    import embedding.build as B
    from embedding.check_splits import check
    from embedding.history import load as real_load

    (a, b), (c,), (d,) = _ids_in("train", "TR", 2), _ids_in("test", "TE", 1), _ids_in("train", "TX", 1)
    works, joint = [], {}
    for x, y, tag in ((a, b, "ab"), (c, d, "cd")):
        for who in (x, y):
            for k in range(3):
                works.append(_w(f"W{who}{k}", 2010 + k, [(who, "first", "Univ X")],
                                title=f"Protein folding dynamics study {who} number {k}"))
        joint[tag] = f"Joint discovery of enzyme kinetics in cells {tag}"
        works.append(_w(f"WJ{tag}", 2016, [(x, "first", "Univ X"), (y, "last", "Univ X")], title=joint[tag]))
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "supa_2010.jsonl").write_text("\n".join(json.dumps(w) for w in works), encoding="utf-8")
    (raw / "supa_expanded.txt").write_text("\n".join((a, b, c, d)))

    topics = ["Protein folding", "Enzyme kinetics", "Cell biology", "Graph learning"]
    cache = {}
    for who, tag in ((a, "ab"), (b, "ab"), (c, "cd"), (d, "cd")):
        # the stored profile lists the joint paper as a full OpenAlex URL id
        cache[who] = _stored(who, "Enzyme kinetics", "Biochemistry",
                             [(f"https://openalex.org/WJ{tag}", joint[tag]), ("W9", f"Other enzyme paper of {who}")])
    for i in range(60):
        cache[f"F{i}"] = _stored(f"F{i}", topics[i % 4], "Medicine", [(f"WF{i}", f"Enzyme cell protein study {i}")], h=5 + i)
    synth = [{"synth_id": "syn-1", "researcher_id": d, "goal_type": "collaboration",
              "text": 'Goal: collaboration — "I study enzyme kinetics and want a collaborator."'},
             {"synth_id": "syn-2", "researcher_id": c, "goal_type": "collaboration",
              "text": 'Goal: collaboration — "I study enzyme kinetics too."'}]
    (tmp_path / "synth.jsonl").write_text("\n".join(json.dumps(s) for s in synth), encoding="utf-8")

    out = tmp_path / "sets"
    monkeypatch.setattr(B, "OUT", out)
    monkeypatch.setattr(B, "REWRITES", tmp_path / "none.jsonl")
    monkeypatch.setattr(B, "SYNTH", tmp_path / "synth.jsonl")
    monkeypatch.setattr(B, "load_cache", lambda: cache)
    monkeypatch.setattr(B, "load", lambda sources: real_load(raw, sources=sources))
    monkeypatch.setattr(B, "TFIDF_MIN_DF", 1)
    m = B.build()

    rows = {n: [json.loads(l) for l in (out / f"{n}.jsonl").open(encoding="utf-8")] for n in ("train", "test")}
    real = [r for r in rows["train"] if r["user_source"] != "synthetic"]
    assert len(real) == 1 and {real[0]["anchor_id"], real[0]["match_author_id"]} == {a, b}
    assert joint["ab"] not in real[0]["positive"] and "Secret Name" not in real[0]["positive"]
    assert all(S.person_split(x) == "train" for x in real[0]["negative_ids"])
    (t,) = rows["test"]
    assert t["corpus"] == "corpus_stored.jsonl" and joint["cd"] not in t["match_text"]
    assert t["held_out_side"] in ("anchor", "match") and t["field"] == "Biochemistry"
    # synthetic: only the train-bucket researcher, train only
    syn = [r for r in rows["train"] if r["user_source"] == "synthetic"]
    assert [r["event_id"] for r in syn] == ["syn-1"], (m["dropped"], m["train_mix"])
    assert m["dropped"]["synthetic:not_train_researcher"] == 1
    corpus = [json.loads(l) for l in (out / "corpus_stored.jsonl").open(encoding="utf-8")]
    assert {r["author_id"] for r in corpus} == set(cache)
    by_id = {r["author_id"]: r for r in corpus}
    assert by_id["F0"]["stage"] == "early-career" and by_id["F40"]["stage"] == "senior"
    assert by_id["F0"]["leads_group"] is True  # role "Professor"
    errors, _ = check(out)
    assert errors == []
    assert m["min_real_share"] == B.MIN_REAL_SHARE
    # check_splits enforces the floor recorded in the manifest
    man = json.loads((out / "manifest.json").read_text())
    (out / "manifest.json").write_text(json.dumps(man | {"min_real_share": 0.9}))
    assert any("of train (min 90%)" in e for e in check(out)[0])
    (out / "manifest.json").write_text(json.dumps(man))


def test_researcher_length_limit_is_400_queries_300():
    from embedding.build import researcher_problems

    t = "word " * 280  # ~364 approx tokens
    assert researcher_problems(t) == [] and "too long" in text_problems(t, 2100)
    assert "too long" in researcher_problems("word " * 330)


def test_cap_synth_keeps_real_share():
    from embedding.build import cap_synth

    rows = [{"event_id": f"s{i}"} for i in range(100)]
    assert len(cap_synth(rows, 10)) == 30
    assert cap_synth(rows, 10) == cap_synth(list(reversed(rows)), 10)[::-1] or \
        {r["event_id"] for r in cap_synth(rows, 10)} == {r["event_id"] for r in cap_synth(list(reversed(rows)), 10)}
    assert len(cap_synth(rows, 1000)) == 100
    assert len(cap_synth(rows, 10, 0.10)) == 90  # 10 real -> at most 90 synthetic
    assert set(r["event_id"] for r in cap_synth(rows, 10, 0.25)) <= set(r["event_id"] for r in cap_synth(rows, 10, 0.10))


# ---------------------------------------------------------------- v5: relaxed event rules

def test_relaxed_collaboration_rules(tmp_path):
    from embedding.events import STRICT, Relax, collaboration_events

    works = []
    for who, start in (("A", 2010), ("B", 2010), ("C", 2002)):
        works += [_w(f"W{who}{k}", start + k, [(who, "first", "U")]) for k in range(3)]
    works.append(_w("WAB", 2015, [("A", "first", "U"), ("B", "last", "U")]))
    works.append(_w("WAC", 2016, [("A", "first", "U"), ("C", "last", "U")]))  # career gap 8
    works.append(_w("WAN", 2017, [("A", "first", "U"), ("N", "last", "U")]))  # N: stored, no history
    h = _write_raw(tmp_path, {"supa_2010.jsonl": works}, expanded=("A", "B", "C"))
    assert not h.indexed("N")

    strict = {(e["anchor_id"], e["match_author_id"]) for e in collaboration_events(h, STRICT)}
    assert len(strict) == 1 and {x for p in strict for x in p} == {"A", "B"}  # gap 8 excluded, N excluded
    r = Relax(both_directions=True, stored_matches=frozenset({"N"}), min_prior=2, max_career_gap=10)
    got = {(e["anchor_id"], e["match_author_id"]) for e in collaboration_events(h, r)}
    # both directions for indexed pairs; history-less N only as a match (no history for the user side)
    assert got == {("A", "B"), ("B", "A"), ("A", "C"), ("C", "A"), ("A", "N")}
    tight = Relax(both_directions=True, stored_matches=frozenset({"N"}), min_prior=2, max_career_gap=5)
    assert ("A", "C") not in {(e["anchor_id"], e["match_author_id"]) for e in collaboration_events(h, tight)}


def test_job_every_move(tmp_path):
    from embedding.events import job_events

    w = []
    # boss P at U2 and Q at U3, both senior there before the moves
    for boss, inst in (("P", "U2"), ("Q", "U3")):
        w += [_w(f"W{boss}{k}", 2000 + k, [("x" + boss + str(k), "first", inst), (boss, "last", inst)]) for k in range(6)]
    w += [_w(f"WS{k}", 2008 + k, [("S", "first", "U1")]) for k in range(3)]
    w.append(_w("WSP", 2012, [("S", "first", "U2"), ("P", "last", "U2")]))
    w += [_w(f"WT{k}", 2013 + k, [("S", "first", "U2")]) for k in range(3)]
    w.append(_w("WSQ", 2016, [("S", "first", "U3"), ("Q", "last", "U3")]))
    h = _history(tmp_path, w)
    first = [(e["anchor_id"], e["match_author_id"]) for e in job_events(h) if e["anchor_id"] == "S"]
    every = [(e["anchor_id"], e["match_author_id"]) for e in job_events(h, every_move=True) if e["anchor_id"] == "S"]
    assert first == [("S", "P")] and every == [("S", "P"), ("S", "Q")]
