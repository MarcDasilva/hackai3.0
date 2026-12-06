"""Serves the live graph page. It ONLY reads the state files, so it starts and stops independently
of the crawler.

    python viz_server.py                  # http://localhost:8000, this machine only
    python viz_server.py --host 0.0.0.0   # reachable from other machines on the network
"""
import argparse, collections, json, os, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from openalex import DATA, load_config

STATE = DATA / "state"
PAGE = Path(__file__).parent / "viz" / "index.html"
# A reload of a big graph catches up over several quick polls instead of one huge response.
CHUNK = 2_000_000
EDGE_KEYS = ("a", "b", "a_name", "b_name", "b_institution", "joint_papers", "depth_b")


def size(path):
    return os.path.getsize(path) if os.path.exists(path) else 0


def read_from(path, offset, limit=None):
    """Complete lines appended after byte `offset`, and the offset just past them."""
    if not os.path.exists(path):
        return [], offset
    with open(path, "rb") as f:
        f.seek(offset)
        buf = f.read(limit) if limit else f.read()
    end = buf.rfind(b"\n") + 1  # a line still being written is left for the next poll
    return buf[:end].decode("utf-8", "replace").splitlines(), offset + end


class Summary:
    """Whole-crawl counts, kept up to date by reading only what was appended since the last poll."""

    def __init__(self):
        self.lock = threading.Lock()
        self.max_attempts = load_config()["max_attempts"]
        self.reset()

    def reset(self):
        self.off = collections.Counter()
        self.discovered = self.edges = 0
        self.ids = set()  # a researcher re-queued at a shallower depth has TWO lines but counts once
        self.seeds, self.done, self.attempts = [], set(), collections.Counter()
        self.samples = collections.deque()

    def update(self):
        with self.lock:
            if any(size(STATE / n) < self.off[n] for n in list(self.off)):
                self.reset()  # the data folder was cleared and a new crawl started
            for name in ("enqueued.jsonl", "done.txt", "failed.jsonl", "edges.jsonl"):
                lines, self.off[name] = read_from(STATE / name, self.off[name])
                if name == "done.txt":
                    self.done.update(l.strip() for l in lines if l.strip())
                elif name == "edges.jsonl":
                    self.edges += len(lines)
                else:
                    for l in lines:
                        try:
                            e = json.loads(l)
                        except json.JSONDecodeError:
                            continue
                        if name == "failed.jsonl":
                            self.attempts[e["author_id"]] += 1
                        else:
                            self.discovered += e["author_id"] not in self.ids
                            self.ids.add(e["author_id"])
                            if e["depth"] == 0 and e["author_id"] not in self.seeds:
                                self.seeds.append(e["author_id"])
            failed = [a for a, n in self.attempts.items() if n >= self.max_attempts and a not in self.done]
            now = time.time()
            self.samples.append((now, len(self.done)))
            while now - self.samples[0][0] > 60:
                self.samples.popleft()
            (t0, d0), minutes = self.samples[0], max(now - self.samples[0][0], 1) / 60
            return dict(seeds=self.seeds, failed=failed, counts=dict(
                discovered=self.discovered, expanded=len(self.done), failed=len(failed),
                queued=self.discovered - len(self.done) - len(failed), edges=self.edges,
                per_minute=round((len(self.done) - d0) / minutes, 1) if len(self.samples) > 1 else 0))


SUMMARY = None


def updates(edges_offset, done_offset):
    edges_path, done_path = STATE / "edges.jsonl", STATE / "done.txt"
    if edges_offset > size(edges_path) or done_offset > size(done_path):
        return {"reset": True}  # the page holds a graph that no longer exists on disk
    lines, new_edges_offset = read_from(edges_path, edges_offset, CHUNK)
    edges = []
    for l in lines:
        try:
            e = json.loads(l)
        except json.JSONDecodeError:
            continue
        # ponytail: the graph draws co-author links only; department and lab links stay in the files.
        if e.get("type") == "coauthor" and not e.get("large_paper"):
            edges.append([e.get(k) for k in EDGE_KEYS])
    done, new_done_offset = read_from(done_path, done_offset, CHUNK)
    return dict(SUMMARY.update(), edge_keys=EDGE_KEYS, edges=edges, done=[d.strip() for d in done if d.strip()],
                edges_offset=new_edges_offset, done_offset=new_done_offset,
                more=new_edges_offset < size(edges_path) or new_done_offset < size(done_path))


def workers():
    """The tail of each worker log, keyed by worker number, for the wall page."""
    out = {}
    for p in (DATA / "logs").glob("worker-*.log"):
        with open(p, "rb") as f:
            f.seek(max(0, p.stat().st_size - 600))
            out[p.stem.split("-")[1]] = f.read().decode("utf-8", "replace").splitlines()[-4:]
    return out


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        url = urlparse(self.path)
        try:
            if url.path == "/":
                body, ctype = PAGE.read_bytes(), "text/html; charset=utf-8"
            elif url.path == "/monitor":
                body, ctype = PAGE.with_name("monitor.html").read_bytes(), "text/html; charset=utf-8"
            elif url.path == "/wall":
                body, ctype = PAGE.with_name("wall.html").read_bytes(), "text/html; charset=utf-8"
            elif url.path == "/workers":
                body, ctype = json.dumps(workers()).encode(), "application/json"
            elif url.path == "/counts":
                # Seconds since a researcher last finished — tells "waiting on OpenAlex" from "stopped".
                done = STATE / "done.txt"
                idle = round(time.time() - os.path.getmtime(done)) if os.path.exists(done) else None
                body, ctype = json.dumps(dict(SUMMARY.update()["counts"], idle_seconds=idle)).encode(), "application/json"
            elif url.path == "/updates":
                q = parse_qs(url.query)
                body = json.dumps(updates(max(0, int(q.get("edges_offset", ["0"])[0])),
                                          max(0, int(q.get("done_offset", ["0"])[0])))).encode()
                ctype = "application/json"
            else:
                return self.send_error(404)
        except ValueError:
            return self.send_error(400)
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


def main():
    global SUMMARY
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    args = ap.parse_args()
    SUMMARY = Summary()
    print(f"Live graph at http://localhost:{args.port}  (Ctrl-C stops the server, not the crawl)")
    ThreadingHTTPServer((args.host, args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
