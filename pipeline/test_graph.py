"""Runs the whole graph with OpenAlex, the LLM and Supabase swapped for fakes. Catches: the user's own
author id or an inactive author reaching the list, the rank not cutting to TARGET, the reach boost
not applying, an enrich failure killing the run, and a `candidates` row drifting from the table."""
import os
os.environ["EMBED"] = "tfidf"          # the matcher model is 400 MB; the wiring, not the model, is under test
os.environ["FIT_MIN"] = "0"
os.environ["SOURCE"] = "openalex"      # the fakes are OpenAlex-shaped; no source probe over the network            # TF-IDF scores are tiny; every candidate fits here
import graph
from graph import Enrichment, Queries

graph.TARGET = 2
graph.COLLECT = 3
graph.QUERIES = 2
graph.llm_queries = lambda prompt: Queries(queries=[graph.Query(label="Engines", query="engines"), graph.Query(label="Looms", query="looms")],
                                           institutions=["Analytical Society"], goal_type="supervisor", stage="student")


def oa(path, **params):
    if path == "/works" and "search" in params:
        return {"results": [
            {"id": "W1", "cited_by_count": 10, "authorships": [
                {"author": {"id": "https://openalex.org/A1", "display_name": "Ada Lovelace"}, "author_position": "first"},
                {"author": {"id": "https://openalex.org/ME", "display_name": "The User"}, "author_position": "last"}]},
            {"id": "W2", "cited_by_count": 0, "authorships": [
                {"author": {"id": "https://openalex.org/A2", "display_name": "Grace Hopper"}, "author_position": "first"},
                {"author": {"id": "https://openalex.org/A3", "display_name": "Gone Person"}, "author_position": "last"},
                {"author": {"id": None}, "author_position": "middle"}]},
        ]}
    if path == "/authors":
        def author(aid, name, inst, recent):
            return {"id": f"https://openalex.org/{aid}", "display_name": name, "orcid": f"https://orcid.org/0000-{aid}", "works_count": 40,
                    "cited_by_count": 500, "summary_stats": {"h_index": 9, "i10_index": 8},
                    "last_known_institutions": [{"id": "https://openalex.org/I1", "display_name": inst}],
                    "affiliations": [{"institution": {"display_name": "Old Place"}, "years": [2010, 2012]}],
                    "topics": [{"display_name": "mechanical computation"}], "display_name_alternatives": [],
                    "counts_by_year": [{"year": 2026 if recent else 2015, "works_count": 3}]}
        return {"results": [author("A1", "Ada Lovelace", "Analytical Society", True),
                            author("A2", "Grace Hopper", "Navy", True),
                            author("A3", "Gone Person", "Navy", False)]}
    if path == "/works":   # one author's recent works
        return {"results": [{"id": "https://openalex.org/W9", "display_name": "On analytical engines", "publication_year": 2025,
                             "primary_location": {"source": {"display_name": "Proc. Engines"}},
                             "authorships": [{"author": {"id": "https://openalex.org/A1"}, "author_position": "first"}, {"author": {"id": "x"}}],
                             "abstract_inverted_index": {"engines": [0], "compute": [1]}}]}
    raise AssertionError(path)


graph.oa = oa


# ORCID answers for Ada, fails for Grace: a failed read must keep the OpenAlex profile, never kill the run.
def orcid_record(orcid):
    if orcid == "0000-A2":
        raise RuntimeError("orcid unreachable")
    return {"role": "Countess", "department": "Analytical Engines", "homepage": "https://ada", "status": "active"}


graph.orcid_record = orcid_record
graph.llm_refine = lambda prompt: graph.Query(label="Engines", query="difference engines")
graph.llm_pitch = lambda prompt: graph.Pitches(items=[graph.Pitch(openalex_id=i, who="w", why="y", way_in="shared venue") for i in __import__("re").findall(r"openalex_id: (\S+)", prompt)])
graph.sb_get = lambda table, **eq: [{"user_id": eq.get("user_id"), "display_name": "Marc", "author_id": "ME",
                                     "onboarding": {"field": "mechanical computation and analytical engines",
                                                    "reach": "someone at the Analytical Society", "goal": "collaborate"}}
                                    ] if table == "profiles" else []
written = {}
graph.sb_replace = lambda table, user_id, rows: written.update(table=table, rows=rows)
graph.sb_upsert = lambda table, rows: written.update(table=table, rows=rows)   # write() merges over rank()'s rows
graph.store_goal = lambda *a: None

events = []
for mode, chunk in graph.build().stream({"user_id": "u1"}, stream_mode=["updates", "custom"]):
    events.append(chunk if mode == "custom" else {"type": "node", "name": next(iter(chunk))})
out = graph.build().invoke({"user_id": "u1"})
types = [e["type"] for e in events]
for t_ in ("user", "queries", "agents", "tool", "finding", "agent_done", "candidates", "embed", "shortlist", "ranked", "enriched", "done"):
    assert t_ in types, f"UI never sees a {t_} event: {types}"
assert [e["name"] for e in events if e["type"] == "node"] == ["load_user", "plan", "search", "shortlist", "build_profiles", "rank", "enrich", "write"]
assert next(e for e in events if e["type"] == "candidates")["people"][0]["name"] == "Ada Lovelace"
finds = [e for e in events if e["type"] == "finding"]
assert len(finds) == 2 and len({f["person"]["openalex_id"] for f in finds}) == 2, "both agents saw the same people; each person is sent ONCE"
assert all(f["why"] for f in finds) and "pitched" in types, "every find carries its reason; the consolidator pitched"
assert all("ms" in e for e in events if e["type"] == "tool") and all(e.get("agent") in (0, 1) for e in events if e["type"] in ("tool", "finding", "enriched"))

q = graph.user_query_text(out)
assert q.startswith('Goal: supervisor — "collaborate someone at the Analytical Society"\nStage: student, no papers'), q
assert "Marc" not in q and "Marc" not in out["profiles"][0]["_text"], "names never reach the embedding text"
assert out["profiles"][0]["_text"].startswith("Researcher profile\nInstitution: Analytical Society\nTopics: mechanical computation"), out["profiles"][0]["_text"]
assert "Old Place" in out["profiles"][0]["_text"] and "Proc. Engines" in out["profiles"][0]["_text"]

assert [c["display_name"] for c in out["candidates"]] == ["Ada Lovelace", "Grace Hopper"], "user and inactive author must drop"
assert [p["name"] for p in out["ranked"]] == ["Ada Lovelace", "Grace Hopper"]
ada, grace = out["ranked"]
assert ada["pitch"]["way_in"] == "shared venue" and ada["why"], "the consolidator's pitch and the finder's reason reach the row"
assert ada["role"] == "Countess" and ada["department"] == "Analytical Engines" and ada["homepage"] == "https://ada"
assert "https://orcid.org/0000-A1" in ada["source_urls"], "the ORCID record is cited as the source of the role"
assert grace["role"] is None and grace["openings"] == "unknown", "a failed enrich keeps the OpenAlex profile"
assert ada["recent_papers"][0]["venue"] == "Proc. Engines" and ada["past_institutions"][0]["name"] == "Old Place"
assert ada["source_urls"] == ["https://openalex.org/A1", "https://orcid.org/0000-A1"]
row = written["rows"][0]
assert written["table"] == "candidates" and set(row) == {"user_id", "rank", "name", "score", "profile", "source_urls"}
assert "_text" not in row["profile"] and row["profile"]["openalex_id"] == "A1"
assert graph.cosine({"a": 1.0}, {"b": 1.0}) == 0.0 and abs(graph.cosine({"a": 2.0}, {"a": 1.0}) - 1.0) < 1e-9
print("ok")
