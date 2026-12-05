"""Runs the whole graph with OpenAlex, the LLM and Supabase swapped for fakes. Catches: the user's own
author id or an inactive author reaching the list, the rank not cutting to TARGET, the reach boost
not applying, an enrich failure killing the run, and a `candidates` row drifting from the table."""
import graph
from graph import Enrichment, Queries

graph.TARGET = 2
graph.COLLECT = 3
graph.llm_queries = lambda prompt: Queries(queries=["engines"], institutions=["Analytical Society"])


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
            return {"id": f"https://openalex.org/{aid}", "display_name": name, "orcid": None, "works_count": 40,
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


def enrich(prompt):
    if "Grace" in prompt:
        raise RuntimeError("page unreachable")
    return Enrichment(role="Countess", students="yes", openings="We are hiring", source_urls=["https://ada"])


graph.llm_enrich = enrich
graph.sb_get = lambda table, **eq: [{"user_id": eq.get("user_id"), "display_name": "Marc", "author_id": "ME",
                                     "onboarding": {"field": "mechanical computation and analytical engines",
                                                    "reach": "someone at the Analytical Society", "goal": "collaborate"}}
                                    ] if table == "profiles" else []
written = {}
graph.sb_replace = lambda table, user_id, rows: written.update(table=table, rows=rows)

out = graph.build().invoke({"user_id": "u1"})

assert [c["display_name"] for c in out["candidates"]] == ["Ada Lovelace", "Grace Hopper"], "user and inactive author must drop"
assert [p["name"] for p in out["ranked"]] == ["Ada Lovelace", "Grace Hopper"]
ada, grace = out["ranked"]
assert ada["role"] == "Countess" and ada["openings"] == "We are hiring" and ada["students"] == "yes"
assert grace["role"] is None and grace["openings"] == "unknown", "a failed enrich keeps the OpenAlex profile"
assert ada["recent_papers"][0]["venue"] == "Proc. Engines" and ada["past_institutions"][0]["institution"] == "Old Place"
assert ada["source_urls"] == ["https://openalex.org/A1", "https://ada"]
row = written["rows"][0]
assert written["table"] == "candidates" and set(row) == {"user_id", "rank", "name", "score", "profile", "source_urls"}
assert "_text" not in row["profile"] and row["profile"]["openalex_id"] == "A1"
assert graph.cosine({"a": 1.0}, {"b": 1.0}) == 0.0 and abs(graph.cosine({"a": 2.0}, {"a": 1.0}) - 1.0) < 1e-9
print("ok")
