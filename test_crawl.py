"""Acceptance checks against a fake OpenAlex. Run: python test_crawl.py"""
import asyncio, collections, datetime, json, tempfile
from pathlib import Path

import httpx

import crawl
from openalex import Client, Halt

Y = datetime.date.today().year
URL = "https://openalex.org/"


def authorship(aid, dept=False):
    a = {"author": {"id": URL + aid, "display_name": aid.lower(), "orcid": None},
         "institutions": [{"id": URL + "I1", "display_name": "Uni X"}], "raw_affiliation_strings": []}
    if dept:
        a["raw_affiliation_strings"] = ["Department of Physics, Uni X"]
    return a


def work(wid, authors, dept_for=()):
    return {"id": URL + wid, "publication_year": Y, "publication_date": f"{Y}-01-01",
            "authorships": [authorship(a, a in dept_for) for a in authors]}


BIG = [f"A9{i:02d}" for i in range(59)]
WORKS = [work("W1", ["A1", "A2", "A3"], dept_for=["A1"]), work("W2", ["A1", "A2"], dept_for=["A1"]),
         work("W3", ["A1"] + BIG), work("W4", ["A2", "A4"])]
DEPT_WORKS = [work("W5", ["A5"], dept_for=["A5"])]
CFG = dict(max_depth=1, min_year=1900, max_authors_per_paper=50, allowed_fields=[], concurrency=4,
           requests_per_second=10000, max_attempts=3)


def make_client(calls):
    def handler(req):
        calls.append(req.url.path + "?" + req.url.params.get("filter", ""))
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "0"}, json={"error": "requests_per_second"})
        if req.url.path.startswith("/authors/"):
            aid = req.url.path.rsplit("/", 1)[-1]
            return httpx.Response(200, json={"id": URL + aid, "display_name": aid.lower()})
        flt = req.url.params["filter"]
        if "raw_affiliation" in flt:
            results = DEPT_WORKS
        else:
            aid = flt.split("authorships.author.id:")[1].split(",")[0]
            results = [w for w in WORKS if any(a["author"]["id"] == URL + aid for a in w["authorships"])]
        return httpx.Response(200, json={"results": results, "meta": {"next_cursor": None}})
    c = Client(CFG, httpx.MockTransport(handler))
    c.backoff = 0
    return c


def go(root, calls):
    return asyncio.run(crawl.run(CFG, root=root, seeds=["A1"], client=make_client(calls), echo=lambda *_: None))


def main():
    root = Path(tempfile.mkdtemp())
    state = root / "state"

    # A 429 on the very first request must be retried, not counted against the researcher.
    calls = []
    stats = go(root, calls)
    done = (state / "done.txt").read_text().split()
    assert sorted(done) == ["A1", "A2", "A3", "A5"], done
    assert stats["failed"] == 0 and (state / "failed.jsonl").read_text() == ""
    for aid in done:  # every co-author within the author limit has BOTH files
        assert (root / "authors" / f"{aid}.json").exists() and (root / "colleagues" / f"{aid}.json").exists()
        for line in (root / "works" / f"{aid}.jsonl").read_text().splitlines():
            json.loads(line)
    enq = [json.loads(l) for l in (state / "enqueued.jsonl").read_text().splitlines()]
    # The 60-author paper adds NO queue entries; A4 is beyond max_depth.
    assert sorted(e["author_id"] for e in enq) == ["A1", "A2", "A3", "A5"], enq
    edges = [json.loads(l) for l in (state / "edges.jsonl").read_text().splitlines()]
    assert sum(e.get("large_paper", False) for e in edges) == len(BIG)
    assert {e["type"] for e in edges} == {"coauthor", "same_lab", "same_department"}
    keys = collections.Counter((*sorted((e["a"], e["b"])), e["type"], e["joint_papers"]) for e in edges)
    assert max(keys.values()) == 1, "same link written twice with an unchanged count"
    # No researcher expanded twice in one run.
    fetched = collections.Counter(c for c in calls[1:] if c.startswith("/authors/"))
    assert max(fetched.values()) == 1 or fetched["/authors/A1?"] == 2, fetched  # A1's first try was the 429

    # A finished crawl fetches NOTHING when run again.
    calls = []
    assert go(root, calls)["requests"] == 0 and not calls

    # Killed after the files were written but before done.txt: the researcher is redone, nobody is lost
    # and nobody is queued twice.
    (state / "done.txt").write_text("A1\nA3\nA5\nA2"[:-2])  # A2 missing, and no trailing newline
    calls = []
    stats = go(root, calls)
    assert stats["expanded"] == 1 and any(c.startswith("/authors/A2") for c in calls), calls
    assert sorted((state / "done.txt").read_text().split()) == ["A1", "A2", "A3", "A5"]
    assert len((state / "enqueued.jsonl").read_text().splitlines()) == 4
    # A spent key hands over to the next one; ten workers hitting it at once must drop it only ONCE.
    def spent_then_ok(req):
        if req.headers["Authorization"] == "Bearer k1":
            return httpx.Response(429, headers={"X-RateLimit-Remaining-USD": "0"}, json={"reason": "daily_budget"})
        return httpx.Response(200, json={"key": req.headers["Authorization"]})
    c = Client(dict(CFG, openalex_api_key="k1, k2, k3"), httpx.MockTransport(spent_then_ok))

    async def burst():
        return await asyncio.gather(*(c.get("/authors/A1") for _ in range(10)))
    assert all(r == {"key": "Bearer k2"} for r in asyncio.run(burst())) and c.keys == ["k2", "k3"], c.keys
    # Pooled keys: budget left on paper but an hours-long Retry-After must HALT, not sleep until midnight.
    pooled = Client(dict(CFG, openalex_api_key="k1"), httpx.MockTransport(lambda req: httpx.Response(
        429, headers={"X-RateLimit-Remaining-USD": "0.4", "Retry-After": "34000"}, json={})))
    try:
        asyncio.run(pooled.get("/works"))
        raise AssertionError("no Halt")
    except Halt:
        pass
    # Growth caps: ONE new researcher per expansion — without the cap the queue grows ~190x per step.
    root3 = Path(tempfile.mkdtemp())
    asyncio.run(crawl.run(dict(CFG, max_new_per_researcher=1, max_coauthor_edges=1, max_department_colleagues=0),
                          root=root3, seeds=["A1"], client=make_client([]), echo=lambda *_: None))
    assert [json.loads(l)["author_id"] for l in (root3 / "state" / "enqueued.jsonl").read_text().splitlines()] == ["A1", "A2"]
    capped = [json.loads(l) for l in (root3 / "state" / "edges.jsonl").read_text().splitlines()]
    assert sum(e["a"] == "A1" and e["type"] == "coauthor" for e in capped) == 1, capped
    # A revoked key in the list is dropped, not fatal — one 401 used to halt every worker.
    def revoked_then_ok(req):
        return httpx.Response(401 if req.headers["Authorization"] == "Bearer bad" else 200, json={"ok": True})
    rc = Client(dict(CFG, openalex_api_key="bad,good"), httpx.MockTransport(revoked_then_ok))
    assert asyncio.run(rc.get("/authors/A1")) == {"ok": True} and rc.keys == ["good"]
    # max_researchers stops the crawl early.
    root4 = Path(tempfile.mkdtemp())
    asyncio.run(crawl.run(dict(CFG, concurrency=1, max_researchers=2), root=root4, seeds=["A1"],
                          client=make_client([]), echo=lambda *_: None))
    assert len((root4 / "state" / "done.txt").read_text().split()) == 2
    # A new seed already waiting at depth 2 must move to depth 0 and be expanded ONCE — left alone it
    # sits behind the whole depth-2 queue.
    root2 = Path(tempfile.mkdtemp())
    (root2 / "state").mkdir()
    (root2 / "state" / "enqueued.jsonl").write_text(json.dumps(dict(author_id="A2", depth=2, seed_id="A9")) + "\n")
    calls = []
    asyncio.run(crawl.run(CFG, root=root2, seeds=["A2"], client=make_client(calls), echo=lambda *_: None))
    assert "A2" in (root2 / "state" / "done.txt").read_text().split()
    assert sum(c.startswith("/authors/A2") for c in calls[1:]) == 1, calls
    print("all crawl checks passed")


if __name__ == "__main__":
    main()
