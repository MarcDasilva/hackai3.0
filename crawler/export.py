"""Bundles the raw files into export-<timestamp>.tar.gz with a manifest.json.

Safe while the crawl is running: done.txt is read ONCE up front and only those researchers are
included — anyone finished after that waits for the next export, so the manifest always matches
the archive.
"""
import io, json, subprocess, tarfile, time

from crawl import read_lines
from openalex import DATA, load_config


def add_bytes(tar, name, data):
    info = tarfile.TarInfo(name)
    info.size, info.mtime = len(data), time.time()
    tar.addfile(info, io.BytesIO(data))


def main():
    state = DATA / "state"
    done = list(dict.fromkeys(read_lines(state / "done.txt")))
    out = f"export-{time.strftime('%Y%m%d-%H%M%S')}.tar.gz"
    counts = dict(author_files=0, works_files=0, colleagues_files=0, done_ids=len(done))
    times = []
    with tarfile.open(out, "w:gz") as tar:
        for aid in done:
            for kind, ext, key in (("authors", ".json", "author_files"), ("works", ".jsonl", "works_files"),
                                   ("colleagues", ".json", "colleagues_files")):
                p = DATA / kind / f"{aid}{ext}"
                if p.exists():
                    tar.add(p, f"data/{kind}/{p.name}")
                    counts[key] += 1
            a = DATA / "authors" / f"{aid}.json"
            if a.exists():
                times.append(json.loads(a.read_text(encoding="utf-8")).get("fetched_at") or "")
        for name in ("enqueued.jsonl", "failed.jsonl", "edges.jsonl", "aliases.jsonl"):
            if (state / name).exists():
                data = (state / name).read_bytes()
                add_bytes(tar, f"data/state/{name}", data[:data.rfind(b"\n") + 1])  # drop a line mid-write
        add_bytes(tar, "data/state/done.txt", ("\n".join(done) + "\n").encode() if done else b"")
        cfg = dict(load_config(), openalex_api_key="", openalex_email="")  # an export gets passed around
        with open("seeds.txt", encoding="utf-8") as f:
            seeds = [l.split("#")[0].strip() for l in f if l.split("#")[0].strip()]
        git = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        times = sorted(t for t in times if t)
        manifest = dict(config=cfg, seeds=seeds, counts=counts, crawl_start=times[0] if times else None,
                        crawl_end=times[-1] if times else None, git_commit=git or None,
                        exported_at=time.strftime("%Y-%m-%dT%H:%M:%S%z"))
        add_bytes(tar, "manifest.json", json.dumps(manifest, indent=1).encode())
    print(f"{out}: {counts}")


if __name__ == "__main__":
    main()
