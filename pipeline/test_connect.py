"""Runs connect.py with OpenAlex, the embedding model and Supabase swapped for fakes. Catches: a meet hit losing to an unrelated on-map coauthor, the
off-map level expanding the off-topic coauthor instead of the one near the target, connector edges that
put an off-map node on the `a` side only (find_path could not name it), a soft hop offered below the
similarity floor or when a real link exists, an on-map candidate getting edges written, and a wrong path_p.
Also: only web finds in the merged top ten are processed, a department colleague on the map is a
same_department link, and every processed web find not yet stored gets a researchers row and a vector."""
import connect

calls = []
VEC = {"hearing": [1.0, 0.0], "battery": [0.0, 1.0], "mixed": [0.7, 0.7], "ears": [0.6, 0.8]}
ON_MAP = {"ME", "M1", "M2", "M3", "M5", "M6"}
# C: coauthors X1 (hearing, off map) and X2 (battery, off map); X1 coauthors M1 (a target).
# D: coauthors M3 (on map, not a target) and M2 (one hop from target M1 in path_edges).
# E: coauthor only Z, who is off the map and leads nowhere -> soft hop to nearest.
# F: no coauthors and nearest similarity below the floor -> nothing.
WORKS = {"C": [("X1", "Hearing Off", "Boston"), ("X2", "Battery Off", "Halifax")], "X1": [("M1", "Map Ear", "MIT"), ("C", "Cand", "MEE")],
         "D": [("M3", "Map Other", None), ("M2", "Map Near", None)], "E": [("Z", "Nobody", None)], "Z": [], "F": [], "G": [("Z", "Nobody", None)],
         # H: nothing near the map on its side. Its target M6 links to M5 in the graph; M5 coauthors Y3 (off map),
         # who coauthors Y2, the person H's side reaches at its second level: the sides meet at Y2 - Y3.
         "H": [("Y1", "Ear Mid", "U")], "Y1": [("Y2", "Ear Far", "U")], "Y2": [],
         "M5": [("Y3", "Ear Bridge", "U")], "Y3": [("Y2", "Ear Far", "U")]}
DB_NB = {"M6": {"M5": {"author_id": "M5", "type": "coauthor", "joint_papers": 3, "name": "Map Bridge", "institution": "U"}}}
# G: no coauthor on the map, but its affiliation names a department whose colleague M3 is on the map.
DEPT = {"G": ("Department of Ears, Uni of Sound, Town", "I1")}
TEXT_VEC = {"Hearing Off": "hearing", "Battery Off": "battery", "Nobody": "battery", "Ear Mid": "ears", "Ear Far": "ears",
            "Ear Bridge": "ears", "Map Bridge": "ears"}
NEIGHBOURS = {("M2", "M1"): 0.5}   # path_edges: M2 - M1


def fake_oa(path, **params):
    calls.append(("oa", path, params.get("filter") or params.get("search")))
    if path == "/works" and params["filter"].startswith("authorships.institutions.id:"):
        assert params["filter"].startswith("authorships.institutions.id:I1,") and '"Department of Ears"' in params["filter"], params
        return {"results": [{"id": "https://openalex.org/WD", "authorships": [
            {"author": {"id": "https://openalex.org/M3", "display_name": "Map Other"}, "institutions": [{"id": "https://openalex.org/I1"}],
             "raw_affiliation_strings": ["Department of Ears, Uni of Sound"]},
            # Same department NAME at another school (a coauthor on this Uni of Sound paper): not a colleague.
            {"author": {"id": "https://openalex.org/M2", "display_name": "Map Near"}, "institutions": [{"id": "https://openalex.org/I2"}],
             "raw_affiliation_strings": ["Department of Ears, Other College"]},
            {"author": {"id": "https://openalex.org/Q9", "display_name": "Elsewhere"}, "institutions": [],
             "raw_affiliation_strings": ["School of Eyes, Uni of Sound"]}]}]}
    if path == "/works":
        aid = params["filter"].split(":")[1]
        raw, inst = DEPT.get(aid, (None, None))
        return {"results": [{"id": f"https://openalex.org/W{aid}{c}", "publication_year": 2026, "authorships": [
            {"author": {"id": f"https://openalex.org/{aid}", "display_name": aid},
             "institutions": [{"id": f"https://openalex.org/{inst}"}] if inst else [], "raw_affiliation_strings": [raw] if raw else []},
            {"author": {"id": f"https://openalex.org/{c}", "display_name": n}, "institutions": [{"display_name": i}] if i else []}]}
            for c, n, i in WORKS[aid]]}
    if path == "/authors" and "ids.openalex" in params["filter"]:
        names = {"X1": "Hearing Off", "X2": "Battery Off", "Z": "Nobody", "Y1": "Ear Mid", "Y2": "Ear Far", "Y3": "Ear Bridge", "M5": "Map Bridge"}
        # Texts carry no names (render_stored), so each off-map author's topic is what the fake embedder reads.
        return {"results": [{"id": f"https://openalex.org/{i}", "display_name": names[i],
                             "topics": [{"display_name": TEXT_VEC[names[i]]}], "last_known_institutions": []}
                            for i in params["filter"].split(":")[1].split("|")]}
    raise AssertionError(path)


def fake_embed(texts):
    calls.append(("embed", len(texts)))
    def vec(t):
        for k, v in VEC.items():
            if k in t.lower():
                return v
        return VEC[TEXT_VEC[t.split(".")[0]]]
    return [vec(t) for t in texts]


def fake_rpc(fn, **args):
    calls.append((fn, args))
    if fn == "nearest_researchers":
        q = __import__("json").loads(args["q"])
        if q == VEC["ears"]:
            return [{"author_id": "M6", "name": "Map Six", "institution": "U", "similarity": 0.5}]
        return [{"author_id": "M1", "name": "Map Ear", "institution": "MIT", "similarity": 0.9}] if q[0] > q[1] else \
               [{"author_id": "M2", "name": "Map Near", "institution": None, "similarity": 0.2}]
    if fn == "graph_members":
        return sorted(ON_MAP & set(args["ids"]))
    if fn == "meet":
        out = [{"node": c, "target": c, "hops": 0, "p": 1} for c in args["coauthors"] if c in args["targets"]]
        out += [{"node": c, "target": t, "hops": 1, "p": p} for (c, t), p in NEIGHBOURS.items() if c in args["coauthors"] and t in args["targets"]]
        return out
    if fn == "link_edges":
        return len(args["edges"])
    if fn == "set_embeddings":
        return len(args["rows"])
    if fn == "find_path":
        assert args["source"] == "ME" and args["look_further"] == 1
        return [{"step": 1, "author_id": "M1", "name": "Map Ear", "probability": "0.5"},
                {"step": 0, "author_id": "ME", "name": "Me", "probability": None},
                {"step": 2, "author_id": args["target"], "name": "T", "probability": "0.4"}]
    raise AssertionError(fn)


written = []
inserted = []
STORED = {"M1", "M2", "M3"}   # researchers rows already (the crawler's)
connect.FANOUT = 1
connect.PARALLEL = 1
connect.MATCHES = 5    # ranks 1-5 are "the page's ten" here; 7 and 8 enter through the merged list, 6 through neither
connect.is_openalex = lambda i: not i.startswith("judge-")   # the fakes' ids are short
connect.db_neighbours = lambda aid: {k: dict(v) for k, v in DB_NB.get(aid, {}).items()}
connect.stored = lambda aid: aid in STORED
connect.sb_insert = lambda table, row: inserted.append((table, row))
# The merged top ten: web finds 1-5 and 7 made it among map researchers; web find 6 did not.
connect.rank_matches = lambda sb, uid, k, embed_url=None: {"matches": [
    {"source": "network", "author_id": "M9"}, *({"source": "new", "web_rank": r} for r in (1, 2, 3, 4, 5, 7, 8))]}
connect.oa_get = fake_oa
connect.rpc = fake_rpc
connect.embed_dense = fake_embed
connect.sb_patch = lambda table, row, **eq: written.append((eq["rank"], row))
harvested = []
connect.headshots.harvest = lambda aid, name, pages, institution=None: harvested.append((aid, name, pages, institution)) or 1
connect.headshots.have_faces = lambda ids: set()   # an empty gallery: everyone is scraped
connect.sb_get = lambda table, **eq: (
    [{"user_id": "u1", "author_id": "ME", "anchor_author_id": None}] if table == "profiles" else
    [{"author_id": eq["author_id"], "embedding": "[1.0, 0.0]"}] if table == "researchers" else
    [{"user_id": "u1", "rank": 1, "name": "Cand", "profile": {"name": "Cand", "openalex_id": "C", "institution": "MEE", "topics": ["hearing"], "summary": "hearing", "homepage": "https://mee.edu/cand"}, "source_urls": ["https://openalex.org/C"]},
     {"user_id": "u1", "rank": 2, "name": "Direct", "profile": {"name": "Direct", "openalex_id": "D", "topics": ["hearing"], "summary": "hearing"}},
     {"user_id": "u1", "rank": 3, "name": "Soft", "profile": {"name": "Soft", "openalex_id": "E", "topics": ["hearing"], "summary": "hearing"}},
     {"user_id": "u1", "rank": 4, "name": "Far", "profile": {"name": "Far", "openalex_id": "F", "topics": ["battery"], "summary": "battery"}},
     {"user_id": "u1", "rank": 5, "name": "Map Ear", "profile": {"name": "Map Ear", "openalex_id": "M1", "topics": ["hearing"], "summary": "hearing"}},
     {"user_id": "u1", "rank": 6, "name": "Not Top", "profile": {"name": "Not Top", "openalex_id": "N", "topics": ["hearing"], "summary": "hearing"}},
     {"user_id": "u1", "rank": 7, "name": "Dept", "profile": {"name": "Dept", "openalex_id": "G", "institution": "Uni of Sound", "topics": ["hearing"],
                                                              "summary": "hearing", "role_inferred": "likely principal investigator", "homepage": None}},
     {"user_id": "u1", "rank": 8, "name": "Both Ways", "profile": {"name": "Both Ways", "openalex_id": "H", "topics": ["ears"], "summary": "ears"}}])

out = connect.build().invoke({"user_id": "u1"})
cand, direct, soft, far, onmap, dept, both = out["routed"]
links = {c[1]["edges"][-1]["b"]: c[1]["edges"] for c in calls if c[0] == "link_edges"}

# Only the candidate texts are embedded here; the map's vectors are Jeremy's.
assert [c[1] for c in calls if c[0] == "embed"][0] == 7   # rank 6 is outside the top ten: never touched
# C: level 0 finds nothing on the map; level 1 expands only X1 (hearing, FANOUT 1), which reaches target M1.
expanded = [c[2].split(":")[1] for c in calls if c[0] == "oa" and c[1] == "/works" and c[2].startswith("authorships.author.id")]
assert expanded == ["C", "X1", "D", "E", "Z", "F", "G", "H", "Y1", "M5", "Y2", "Y3"], expanded   # H: A1, B1, A2, B2   # E tries its one off-map coauthor Z before the soft hop
assert [p["author_id"] for p in cand["connector"]] == ["C", "X1", "M1"], cand["connector"]
assert [(e["a"], e["b"], e["type"]) for e in links["C"]] == [("M1", "X1", "coauthor"), ("X1", "C", "coauthor")], links["C"]
assert links["C"][1]["b_institution"] == "MEE" and links["C"][1]["evidence_paper_ids"] == ["WCX1"]
assert abs(cand["path_p"] - 0.2) < 1e-9 and cand["path"][0]["step"] == 0
# D: M2 (one hop from the target) ranks ahead of M3 (on the map but unrelated); both are linked.
assert [p["author_id"] for p in direct["connector"]] == ["D", "M2"] and [e["a"] for e in links["D"]] == ["M2", "M3"]
# E: nothing real within reach, nearest is near enough -> soft hop, marked as such.
assert [(p["author_id"], p["via"]) for p in soft["connector"]] == [("E", "similar"), ("M1", "map")], soft["connector"]
assert [(e["a"], e["b"], e["type"], e["joint_papers"]) for e in links["E"]] == [("M1", "E", "similar", None)]
# F: nearest similarity 0.2 is under the floor -> no connector, no route, nothing written to the graph.
assert far["connector"] is None and far["path"] is None and "F" not in links
# Already on the map: connector empty, no edges, still routed.
assert onmap["connector"] == [] and "M1" not in links and onmap["path"]
# G: its department colleague M3 is on the map -> one same_department hop, no soft hop, no off-map search.
assert [(p["author_id"], p["via"]) for p in dept["connector"]] == [("G", "same_department"), ("M3", "map")], dept["connector"]
assert [(e["a"], e["b"], e["type"], e["department"]) for e in links["G"]] == [
    ("M3", "G", "same_department", "Department of Ears")], links["G"]
# Every processed web find the crawler does not hold gets its own row (M1 is a crawler row: untouched).
rows = {r["author_id"]: r for t, r in inserted}
assert set(rows) == {"C", "D", "E", "F", "G", "H"} and all(t == "researchers" for t, _ in inserted), sorted(rows)
g = rows["G"]
assert g["discovered_for"] == "u1" and g["discovered_at"] and "fetched_at" not in g and "depth" not in g and "seed_id" not in g
assert g["department"] == "Department of Ears" and g["institution_id"] == "I1"
assert g["role_inferred"] == "likely principal investigator" and "homepage" not in g and "summary" not in g
assert g["department_colleagues"] == [{"id": "M3", "name": "Map Other", "papers": 1, "source": "openalex_affiliation_search"}]
vecs = [c[1]["rows"][0]["author_id"] for c in calls if c[0] == "set_embeddings"]
assert sorted(vecs) == ["C", "D", "E", "F", "G", "H"], vecs
# H: the two sides met off the map (Y2 on H's side, Y3 on M6's), so the chain runs to M5, the target's link in the graph.
assert [(p["author_id"], p["via"]) for p in both["connector"]] == [
    ("H", "coauthor"), ("Y1", "coauthor"), ("Y2", "coauthor"), ("Y3", "coauthor"), ("M5", "map")], both["connector"]
h_links = next(c[1]["edges"] for c in calls if c[0] == "link_edges" and any(e["b"] == "H" for e in c[1]["edges"]))
assert [(e["a"], e["b"]) for e in h_links] == [("Y1", "H"), ("Y2", "Y1"), ("Y3", "Y2"), ("M5", "Y3")], h_links
assert all(e["b_name"] for e in h_links)   # every off-map node is the b of an edge, with a name
assert sum(1 for c in calls if c[0] == "find_path") == 6
assert [r for r, _ in written] == [1, 2, 3, 4, 5, 7, 8] and set(written[0][1]) == {"author_id", "nearest", "connector", "path", "path_p"}
# Headshots only for a routed candidate with an author id AND a page; the homepage is read first.
# Every candidate with an author id is scraped from its pages, and the connector hops (no page: a web search) too.
assert ("C", "Cand", ["https://mee.edu/cand", "https://openalex.org/C"], "MEE") in harvested, harvested
assert any(h[0] == "X1" and h[2] == [] for h in harvested), harvested   # C's off-map connector hop
assert len({h[0] for h in harvested}) == len(harvested), harvested      # nobody twice
# resolve: a name search counts only when the institution confirms it; a namesake is never guessed.
hits = {"results": [{"id": "https://openalex.org/A1", "last_known_institutions": [{"display_name": "Mount Sinai Hospital"}], "affiliations": []},
                    {"id": "https://openalex.org/A2", "last_known_institutions": [{"display_name": "BC Cancer"}], "affiliations": []}]}
connect.oa_get = lambda path, **kw: hits
assert connect.resolve({"name": "Jane Smith", "institution": "University of Waterloo"}) is None
assert connect.resolve({"name": "Jane Smith", "institution": "BC Cancer Agency"}) == "A2"
assert connect.resolve({"name": "Jane Smith"}) is None          # two hits, nothing to check them against
hits = {"results": hits["results"][:1]}
assert connect.resolve({"name": "Jane Smith"}) == "A1"          # a lone hit with no institution to contradict it
print("ok")
