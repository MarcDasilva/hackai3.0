"""Runs prospect.py with Supabase, OpenAlex and the LLM swapped for fakes. Catches: an unrouted candidate
becoming a prospect, a re-run resetting a user's status, a talk past or more than 90 days out counted as a
reason, a page date that is not a date written as one, an opening row lost on refresh, a preprint weighted as
a paper, and a same-institution history reported as a move."""
import datetime as dt

import prospect

TODAY = dt.date(2026, 12, 5)
prospect.today = lambda: TODAY
db = {"approach_rules": {("u1", "P1"): {}, ("u1", "P3"): {}}, "prospects": {("u1", "P1"): {"user_id": "u1", "author_id": "P1", "label": "Old", "status": "approached", "note": "sent", "checked_at": "2026-12-05T10:00:00+00:00"}},
      "signals": {("u1", "P1", "opening", "2026-10-01"): {"kind": "opening", "key": "2026-10-01", "weight": 4, "happened_on": "2026-10-01", "title": "Open position posted"},
                  ("u1", "P1", "same_venue", "JASA"): {"kind": "same_venue", "key": "JASA", "weight": 1, "happened_on": "2026-01-01", "title": "venue"}}}
log = []


def fake_sb_get(table, **params):
    if table == "profiles":
        return [{"user_id": "u1", "author_id": "ME", "city": "Toronto", "goal_type": "supervisor"}]
    if table == "candidates":
        return [{"author_id": "P1", "name": "Anna Levin", "path": [{"step": 0}], "path_p": 0.3, "run_at": "2026-12-05T12:00:00+00:00",
                 "profile": {"institution": "Waterloo", "openings": "We are recruiting two PhD students", "opening_date": "2026-11-14",
                             "upcoming_talk": "Keynote", "talk_date": "2026-12-10", "talk_venue": "NeurIPS", "talk_city": "Toronto",
                             "grant": "NSERC Discovery", "grant_date": "fall 2026", "status": "active",
                             "past_institutions": [{"institution": "Toronto", "start_year": 2018, "end_year": 2024}, {"institution": "Waterloo", "start_year": 2025}]},
                 "source_urls": ["https://openalex.org/P1", "https://levin.lab"]},
                {"author_id": "P2", "name": "No Route", "path": None, "path_p": None, "profile": {}},
                {"author_id": "P3", "name": "Gone", "path": [{"step": 0}], "path_p": 0.1, "run_at": "2026-12-05T12:00:00+00:00",
                 "profile": {"institution": "MIT", "upcoming_talk": "Old talk", "talk_date": "2026-11-01", "status": "retired",
                             "past_institutions": [{"institution": "MIT", "start_year": 2026}, {"institution": "MIT", "start_year": 2010, "end_year": 2025}]},
                 "source_urls": []}]
    if table == "prospects":
        return [dict(v) for v in db["prospects"].values()]
    if table == "papers":
        return [{"paper_id": "W1"}]
    if table == "user_links":   # P1 was matched in a group photo the user uploaded
        return [{"strength": 0.81, "updated_at": "2026-12-03T10:00:00+00:00", "upload_id": "up1"}] if params["author_id"] == "P1" else []
    raise AssertionError(table)


def fake_rpc(fn, **args):
    assert fn == "prospect_graph_signals" and args["me"] == "u1"
    return [{"kind": "new_paper", "key": "W9", "happened_on": "2026-11-20", "title": "New preprint: Cochlear waves", "detail": None, "source_url": "x", "inferred": False},
            {"kind": "student_left", "key": "S1", "happened_on": "2025-07-01", "title": "S1's last paper", "detail": "d", "source_url": "x", "inferred": True}]


def fake_post(table, rows, merge=False):
    log.append(("post", table, rows, merge))
    for r in rows:
        key = (r["user_id"], r["author_id"]) if table == "prospects" else (r["user_id"], r["author_id"], r["kind"], r["key"])
        defaults = {"status": "watching", "checked_at": None} if table == "prospects" else {}   # column defaults
        db[table][key] = {**defaults, **db[table].get(key, {}), **r}


def fake_patch(table, row, **eq):
    log.append(("patch", table, row, eq))
    key = (eq["user_id"], eq["author_id"])
    db[table][key].update(row)


def fake_delete(table, **params):
    log.append(("delete", table, params))
    aid = params["author_id"].split(".", 1)[1]
    for k in [k for k in db["signals"] if k[1] == aid and k[2] not in prospect.KEEP_KINDS]:
        del db["signals"][k]


def fake_oa(path, **params):
    f = params.get("filter", "")
    if path == "/works" and "cites:" in f:
        return {"results": [{"id": "https://openalex.org/W77", "display_name": "Cites me", "publication_date": "2026-06-01", "doi": None}]}
    if path == "/works" and "authorships.author.id:ME" in f:
        return {"results": [{"id": "https://openalex.org/WME1"}]}
    if path == "/works":
        return {"results": [{"id": "https://openalex.org/W1", "display_name": "Known", "publication_date": "2026-11-01", "primary_location": {"source": {"display_name": "JASA"}}},
                            {"id": "https://openalex.org/W2", "display_name": "Fresh preprint", "publication_date": "2026-12-01", "primary_location": None, "doi": None}]}
    if path.startswith("/authors/"):
        return {"affiliations": []}
    raise AssertionError(path)


rules = [{"user_id": "u1", "author_id": "P1", "trigger": "approach_now", "draft": True, "created_at": "2026-12-01T00:00:00+00:00"},
         {"user_id": "u1", "author_id": "P3", "trigger": "opening", "draft": False, "created_at": "2026-12-01T00:00:00+00:00"}]


class _Resp:
    def __init__(self, data): self.data = data
    def raise_for_status(self): pass
    def json(self): return self.data


class _Sb:
    def get(self, path, params=None): return _Resp(rules if path == "/approach_rules" else [])


prospect._sb = lambda: _Sb()
prospect._call = lambda prompt, schema, **kw: schema(subject="Intro to Anna Levin", body="Hi Marc, could you introduce me?")
_real_sb_get = fake_sb_get


def fake_sb_get2(table, **params):
    if table == "signals":   # the rows written so far for that prospect
        return [v for k, v in db["signals"].items() if k[1] == params["author_id"]]
    return _real_sb_get(table, **params)


fake_sb_get = fake_sb_get2
prospect.sb_get, prospect.rpc, prospect.db_post, prospect.db_patch, prospect.db_delete, prospect.oa = fake_sb_get, fake_rpc, fake_post, fake_patch, fake_delete, fake_oa
prospect.llm_enrich = lambda prompt: (_ for _ in ()).throw(AssertionError("fresh candidates must not be read twice"))

out = prospect.run("u1")
assert out["prospects"] == 3, out                                        # P2 has no route yet but is among the selected ten: still a prospect (Marc, 2026-12-06)
p1, p3 = db["prospects"][("u1", "P1")], db["prospects"][("u1", "P3")]
assert p1["status"] == "approached" and p1["note"] == "sent" and p1["label"] == "Anna Levin" and p1["path_p"] == 0.3
assert p3["origin"] == "pipeline" and p3["status"] == "watching"
sig = {(k[1], k[2], k[3]): v for k, v in db["signals"].items()}
# P1: graph rows, the opening with its date, the talk near the user, the grant with NO date (text is not a date), a cite, the move, the fresh preprint.
assert sig[("P1", "new_paper", "W9")]["weight"] == prospect.W["new_preprint"]
assert sig[("P1", "opening", "2026-11-14")]["happened_on"] == "2026-11-14" and sig[("P1", "opening", "2026-11-14")]["source_url"] == "https://levin.lab"
assert sig[("P1", "talk", "2026-12-10")]["weight"] == prospect.W["talk"] + prospect.W["talk_near_you"]
assert sig[("P1", "grant", "current")]["happened_on"] is None
assert sig[("P1", "cites_you", "W77")]["weight"] == prospect.W["cites_you"]
assert sig[("P1", "moved", "2025")]["title"] == "Moved from Toronto to Waterloo in 2025" and sig[("P1", "moved", "2025")]["inferred"]
assert ("P1", "new_paper", "W2") in sig and ("P1", "new_paper", "W1") not in sig   # W1 is already in papers
assert sig[("P1", "photo", "up1")]["weight"] == prospect.W["photo"] and sig[("P1", "photo", "up1")]["happened_on"] == "2026-12-03"   # the photo match is a reason
assert ("P1", "opening", "2026-10-01") in sig                                      # earlier opening survives the refresh
assert ("P1", "same_venue", "JASA") not in sig                                     # recomputed kinds do not
# P3: a past talk is no reason; retired is a hold row; same institution twice is not a move.
assert ("P3", "talk", "2026-11-01") not in sig and sig[("P3", "status", "current")]["title"] == "Retired"
assert not any(k[1] == "P3" and k[2] == "moved" for k in sig)
assert all(r["checked_at"] for r in db["prospects"].values())
# P1 (supervisor goal): opening 4 + talk 4 + cites 3 + ... is well past the approach-now threshold -> the rule fires with a draft.
assert out["fired"] == 1, out
assert db["approach_rules"][("u1", "P1")]["fired_reason"] == "The verdict is approach now." and db["approach_rules"][("u1", "P1")]["draft_subject"] == "Intro to Anna Levin"
assert "fired_at" not in db["approach_rules"][("u1", "P3")]          # retired, no opening: nothing fires
# The Python verdict agrees with verdict-check.mjs: status holds, capacity kinds ignored for collaboration, December is open for supervisors.
sig = lambda kind, w, on=None: {"kind": kind, "key": kind, "weight": w, "happened_on": on, "title": kind}
assert prospect.verdict([sig("opening", 4, "2026-11-14"), sig("moved", 2, "2025-01-01"), sig("new_paper", 2, "2026-11-20")], "supervisor", TODAY)[0] == "now"
assert prospect.verdict([sig("opening", 4, "2026-11-14"), sig("moved", 2, "2025-01-01"), sig("new_paper", 2, "2026-11-20")], "collaboration", TODAY)[0] == "wait"
assert prospect.verdict([sig("opening", 4), sig("status", 0)], "supervisor", TODAY)[0] == "hold"
assert prospect.season_rows("supervisor", TODAY)[0]["key"] == "open" and prospect.season_rows("collaboration", TODAY) == []
assert prospect.iso("Nov 2026") is None and prospect.iso("2026-11") == "2026-11-01" and prospect.iso("2026-02-30") is None
# The forecast MUST survive OpenAlex being out of credit, which it is most afternoons: live_papers keeps the few
# atlas rows it already read, because returning nothing drops the forecast line off the card (prospect.forecast_for).
atlas_rows = [{"paper_id": f"W{i}", "year": 2025, "primary_topic": "t", "author_ids": ["P9", "C1"], "venue": "v",
               "authorships": [{"author": {"id": "https://openalex.org/C1"}, "author_position": "first"},
                               {"author": {"id": "https://openalex.org/P9"}, "author_position": "last",
                                "institutions": [{"id": "https://openalex.org/I1"}]}]} for i in range(6)]
prospect.sb_get = lambda table, **p: atlas_rows if table == "papers" else []
prospect.oa = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("429 Too Many Requests"))
assert len(prospect.live_papers("P9", 2022)) == 6, "atlas rows dropped when OpenAlex refuses"
prospect.oa = lambda *a, **k: {"results": []}     # answered, but nothing in the window: still fall back
assert len(prospect.live_papers("P9", 2022)) == 6, "atlas rows dropped on an empty OpenAlex answer"
# ... and a forecast built on that thin record MUST NOT replace one built on the full OpenAlex record: the numbers
# would halve for a day and re-arm the monitor at the wrong level.
assert prospect.forecast_for("collaboration", "P9")["n_papers"] == 6
keep = {"p": 0.71, "n_papers": 180}
assert prospect.pick_forecast({"p": 0.11, "n_papers": 6}, keep) is keep
assert prospect.pick_forecast({"p": 0.11, "n_papers": 200}, keep)["n_papers"] == 200
assert prospect.pick_forecast(None, keep) is None            # no forecast at all stays no forecast

print("ok")
