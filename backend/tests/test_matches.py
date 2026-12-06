"""find_matches merges the map and the web-found candidates on one score, without calling Supabase or Modal."""
from embedding import matches


class FakeSB:
    def __init__(self, profile, cands, near, rows):
        self.p, self.c, self.n, self.r = profile, cands, near, rows
        self.excl = [profile["author_id"]] if profile.get("author_id") else []

    def select(self, table, params):
        return {"profiles": [self.p], "candidates": self.c, "researchers": self.r}[table]

    def rpc(self, fn, args):
        if fn == "find_path":   # source -> M -> target, the second hop at p 0.5
            return [{"step": 0, "author_id": args["source"], "name": "Src", "via_type": None, "probability": None},
                    {"step": 2, "author_id": args["target"], "name": "T", "via_type": "coauthor", "probability": "0.5"},
                    {"step": 1, "author_id": "M", "name": "Mid", "via_type": "coauthor", "probability": "1"}]
        assert fn == "nearest_researchers" and args["exclude"] == self.excl
        return self.n


PROFILE = {"user_id": "u", "author_id": "ME", "onboarding": {"goal": "find an advisor", "goal_type": "supervisor"},
           "candidate": {"topics": ["hearing"], "works": [], "works_count": 0}}
NEAR = [{"author_id": "A1", "name": "On map PI", "institution": "U1", "similarity": 0.70},
        {"author_id": "A2", "name": "On map student", "institution": "U2", "similarity": 0.65}]
ROWS = [{"author_id": "A1", "name": "On map PI", "role_inferred": "likely principal investigator", "h_index": 20},
        {"author_id": "A2", "name": "On map student", "role_inferred": "likely student or postdoc", "h_index": 3}]
CANDS = [{"rank": 1, "profile": {"openalex_id": "W1", "name": "Web PI", "role": "Professor", "topics": ["hearing"]}},
         {"rank": 2, "profile": {"openalex_id": "A1", "name": "duplicate of A1", "role": "Professor"}}]


def fake_embed(texts, url=None):
    assert texts[0].startswith("Goal: supervisor") and len(texts) == 3   # user + both candidate profiles
    return [[1.0, 0.0], [0.8, 0.6], [0.0, 1.0]]                       # W1 -> 0.8, the duplicate -> 0.0


def test_merge_dedupe_and_goal_filter(monkeypatch):
    monkeypatch.setattr(matches, "embed", fake_embed)
    res = matches.find_matches(FakeSB(PROFILE, CANDS, NEAR, ROWS), "u")
    assert res["goal"] == "supervisor"                                 # the explicit onboarding.goal_type
    assert [(m["author_id"], m["source"]) for m in res["matches"]] == [("W1", "new"), ("A1", "network")]
    assert res["matches"][0]["similarity"] == 0.8                      # raw cosine, comparable with the map's


def test_collaboration_keeps_everyone(monkeypatch):
    monkeypatch.setattr(matches, "embed", lambda t, url=None: [[1.0, 0.0], [0.8, 0.6], [0.0, 1.0]])
    res = matches.find_matches(FakeSB(PROFILE, CANDS, NEAR, ROWS), "u", goal="collaboration")
    assert [m["author_id"] for m in res["matches"]] == ["W1", "A1", "A2"]


def test_leads_group_reads_both_shapes():
    assert matches.leads_group({"students": "yes"}) and matches.leads_group({"role_inferred": "likely principal investigator"})
    assert not matches.leads_group({"students": "unknown", "role_inferred": "likely student or postdoc", "h_index": 4})


def test_typed_interests_come_before_profile_topics():
    from embedding.match_user import merge_topics
    cv = ["Machine Learning in Healthcare", "Weather and Climate Forecasting with Deep Learning", "Hydrogels"]
    assert merge_topics("Medicine, health; machine learning in healthcare", cv) == \
        ["Medicine", "health", "machine learning in healthcare", "Weather and Climate Forecasting with Deep Learning", "Hydrogels"]
    assert merge_topics("", cv) == cv                                    # no typed interests: the profile's alone
    assert len(merge_topics("a, b, c, d, e, f", cv)) == 5


def test_routes_from_own_author_id(monkeypatch):
    monkeypatch.setattr(matches, "embed", lambda t, url=None: [[1.0, 0.0], [0.8, 0.6], [0.0, 1.0]])
    res = matches.find_matches(FakeSB(PROFILE, CANDS, NEAR, ROWS), "u", goal="collaboration")
    r = res["matches"][0]["route"]
    assert res["source"] == "ME" and not res["anchored"]
    assert [s["name"] for s in r["steps"]] == ["Src", "Mid", "T"] and r["hops"] == 2 and r["p"] == 0.5


def test_anchored_user_gets_a_known_first_hop(monkeypatch):
    monkeypatch.setattr(matches, "embed", lambda t, url=None: [[1.0, 0.0], [0.8, 0.6], [0.0, 1.0]])
    prof = {**PROFILE, "author_id": None, "anchor_author_id": "TUNG"}
    res = matches.find_matches(FakeSB(prof, CANDS, NEAR, ROWS), "u", goal="collaboration")
    r = res["matches"][0]["route"]
    assert res["source"] == "TUNG" and res["anchored"]
    assert [s["name"] for s in r["steps"]] == ["You", "Src", "Mid", "T"] and r["steps"][1]["via_type"] == "known"
    assert r["hops"] == 3 and r["p"] == 0.5


def test_no_start_node_means_no_routes(monkeypatch):
    monkeypatch.setattr(matches, "embed", lambda t, url=None: [[1.0, 0.0], [0.8, 0.6], [0.0, 1.0]])
    prof = {**PROFILE, "author_id": None}
    res = matches.find_matches(FakeSB(prof, CANDS, NEAR, ROWS), "u", goal="collaboration")
    assert all(m["route_status"] == "no_start" for m in res["matches"])


class NoPathSB(FakeSB):
    def rpc(self, fn, args):
        return [] if fn == "find_path" else super().rpc(fn, args)


def test_stored_six_hop_path_stands_in_when_the_live_search_is_empty(monkeypatch):
    monkeypatch.setattr(matches, "embed", lambda t, url=None: [[1.0, 0.0], [0.8, 0.6], [0.0, 1.0]])
    stored = [{"step": 1, "author_id": "W1", "name": "Web PI", "via_type": "coauthor", "probability": "0.4"},
              {"step": 0, "author_id": "ME", "name": "Me", "via_type": None, "probability": None}]
    cands = [{**CANDS[0], "path": stored, "path_p": 0.4}, CANDS[1]]
    res = matches.find_matches(NoPathSB(PROFILE, cands, NEAR, ROWS), "u", goal="collaboration")
    web, a1 = res["matches"][0], res["matches"][1]
    assert web["route_status"] == "ok" and [s["name"] for s in web["route"]["steps"]] == ["Me", "Web PI"]
    assert web["route"]["p"] == 0.4 and a1["route_status"] == "no_route"
    # A path stored from another start (an old anchor) is never shown as this user's route.
    stale = [{**CANDS[0], "path": [{**stored[1], "author_id": "OLD"}, stored[0]], "path_p": 0.4}, CANDS[1]]
    res = matches.find_matches(NoPathSB(PROFILE, stale, NEAR, ROWS), "u", goal="collaboration")
    assert res["matches"][0]["route_status"] == "no_route"
