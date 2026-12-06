"""Prints crawl progress from the state files. Safe to run while the crawl is going."""
import collections, time

from crawl import read_jsonl, read_lines
from openalex import DATA, load_config


def main():
    state = DATA / "state"
    enq = {e["author_id"]: e for e in read_jsonl(state / "enqueued.jsonl")}
    done = set(read_lines(state / "done.txt"))
    attempts = collections.Counter(f["author_id"] for f in read_jsonl(state / "failed.jsonl"))
    failed = {a for a, n in attempts.items() if n >= load_config()["max_attempts"]} - done
    print(f"done {len(done)}   queued {len(enq) - len(done) - len(failed)}   failed {len(failed)}")
    by_depth = collections.defaultdict(collections.Counter)
    for aid, e in enq.items():
        by_depth[e["depth"]]["done" if aid in done else "failed" if aid in failed else "queued"] += 1
    for d in sorted(by_depth):
        c = by_depth[d]
        print(f"  depth {d}: done {c['done']}, queued {c['queued']}, failed {c['failed']}")
    works = 0
    for aid in done:
        p = DATA / "works" / f"{aid}.jsonl"
        if p.exists():
            with open(p, "rb") as f:
                works += sum(1 for _ in f)
    print(f"works saved {works} (a paper counts once per author it was saved under)")
    # ponytail: rate from author-file timestamps over the last 10 minutes; done.txt holds no times.
    recent = sum(1 for p in (DATA / "authors").glob("*.json") if time.time() - p.stat().st_mtime < 600)
    print(f"researchers per minute {recent / 10:.1f} (last 10 minutes)")


if __name__ == "__main__":
    main()
