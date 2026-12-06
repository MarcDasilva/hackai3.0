"""The queue loop: take a researcher, save everything about them, queue their colleagues, repeat.

    python crawl.py                 # start, or resume from data/state/
    python crawl.py --windows       # also open one console window per worker (Windows)
    python crawl.py --refresh       # expand researchers again even if done
    python crawl.py --retry-failed  # give researchers that hit max_attempts another go

Stop with Ctrl-C, or by creating data/state/STOP (for a crawl started on another machine). Both
finish the researchers in progress; running crawl.py again resumes.
"""
import argparse, asyncio, collections, datetime, heapq, json, os, re, signal, subprocess, time

import httpx

from openalex import DATA, Client, Halt, load_config, short

DEPT = re.compile(r"\b((?:Department|Dept\.?|School|Faculty|Institute|Division|Centre|Center|Laboratory)"
                  r" (?:of|for) [^,;()]+)", re.I)
STATE_FILES = ("enqueued.jsonl", "done.txt", "failed.jsonl", "edges.jsonl", "aliases.jsonl")
STOP = []  # appended to by Ctrl-C


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def read_lines(path):
    """Complete lines only — a killed crawl can leave a half-written last line."""
    if not path.exists():
        return []
    text = path.read_text(encoding="utf-8")
    return [l for l in text[:text.rfind("\n") + 1].split("\n") if l.strip()]


def read_jsonl(path):
    out = []
    for l in read_lines(path):
        try:
            out.append(json.loads(l))
        except json.JSONDecodeError:
            pass
    return out


def write_atomic(path, text):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def author_id(authorship):
    return short((authorship.get("author") or {}).get("id"))


def inst_ids(authorship):
    return {short(i["id"]) for i in authorship.get("institutions") or [] if i.get("id")}


class State:
    def __init__(self, root, cfg, refresh=False, retry_failed=False):
        self.root, self.cfg = root, cfg
        for d in ("authors", "works", "colleagues", "state", "logs"):
            (root / d).mkdir(parents=True, exist_ok=True)
        paths = {n: root / "state" / n for n in STATE_FILES}
        for p in paths.values():
            # A kill mid-append leaves no trailing newline — the NEXT line would be glued onto the
            # fragment and both lost. Terminate the fragment before appending anything.
            if p.exists() and p.stat().st_size and not p.read_bytes().endswith(b"\n"):
                with open(p, "a", encoding="utf-8") as f:
                    f.write("\n")
        self.enqueued = {}
        for e in read_jsonl(paths["enqueued.jsonl"]):
            old = self.enqueued.get(e["author_id"])
            if old is None or e["depth"] < old["depth"]:  # a re-queue at a shallower depth wins
                self.enqueued[e["author_id"]] = e
        self.done = set(read_lines(paths["done.txt"]))
        failed = [] if retry_failed else read_jsonl(paths["failed.jsonl"])
        self.attempts = collections.Counter(f["author_id"] for f in failed)
        self.edges = {self.edge_key(e): e.get("joint_papers") for e in read_jsonl(paths["edges.jsonl"])}
        self.aliases = {(a["main"], a["alias"]) for a in read_jsonl(paths["aliases.jsonl"])}
        # ONLY ORCID matches stop a second ID being queued; name matches are recorded as candidates.
        self.alias_ids = {a["alias"] for a in read_jsonl(paths["aliases.jsonl"]) if a.get("reason") == "orcid"}
        self.handles = {n: open(p, "a", encoding="utf-8") for n, p in paths.items()}
        self.heap, self.seq, self.active = [], 0, 0
        for e in self.enqueued.values():
            if (refresh or e["author_id"] not in self.done) and self.attempts[e["author_id"]] < cfg["max_attempts"]:
                self.push(e)

    def append(self, name, obj):
        f = self.handles[name]
        f.write((obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)) + "\n")
        f.flush()

    def push(self, e):
        """Depth first, then co-authors before department-only colleagues, then most joint papers."""
        self.seq += 1
        heapq.heappush(self.heap, (e["depth"], e.get("via_type") == "same_department",
                                   -(e.get("joint_papers") or 0), self.seq, e["author_id"]))

    def pop(self):
        while self.heap:
            depth, *_, aid = heapq.heappop(self.heap)
            # A shallower re-queue leaves the OLD entry in the heap — skip it, or the researcher
            # is expanded twice.
            if self.enqueued[aid]["depth"] == depth:
                return aid
        return None

    def enqueue(self, aid, depth, seed_id, via_author=None, via_type="seed", joint_papers=0):
        # A new seed, or a shorter path, re-queues someone still waiting at a deeper level — without
        # this a seed first met as a depth-2 co-author stays buried behind the whole depth-2 queue.
        old = self.enqueued.get(aid)
        if old and (old["depth"] <= depth or aid in self.done):
            return False
        e = dict(author_id=aid, depth=depth, seed_id=seed_id, via_author=via_author, via_type=via_type,
                 joint_papers=joint_papers)
        self.append("enqueued.jsonl", e)  # on disk BEFORE the queue — a crash must not lose it
        self.enqueued[aid] = e
        self.push(e)
        return True

    @staticmethod
    def edge_key(e):
        return (*sorted((e["a"], e["b"])), e["type"])

    def edge(self, **line):
        """A repeat of (a, b, type) is written ONLY when the joint-paper count changed."""
        k = self.edge_key(line)
        if self.edges.get(k, -1) != line["joint_papers"]:
            self.edges[k] = line["joint_papers"]
            self.append("edges.jsonl", line)

    def alias(self, ids, reason):
        ids = sorted(ids, key=lambda i: int(i[1:]))  # the lower ID is the main one
        for other in ids[1:]:
            if (ids[0], other) not in self.aliases:
                self.aliases.add((ids[0], other))
                self.append("aliases.jsonl", dict(main=ids[0], alias=other, reason=reason))
            if reason == "orcid":
                self.alias_ids.add(other)

    def close(self):
        for f in self.handles.values():
            f.close()


async def expand(st, client, aid, log):
    cfg, e = st.cfg, st.enqueued[aid]
    depth, year = e["depth"], datetime.date.today().year
    author = await client.author(aid)
    author.update(depth=depth, seed_id=e["seed_id"], fetched_at=now())
    write_atomic(st.root / "authors" / f"{aid}.json", json.dumps(author, ensure_ascii=False))
    name = author.get("display_name")
    log(f"expanding {aid} {name} (depth {depth})")
    if short(author.get("id")) != aid:  # OpenAlex merged this ID into another
        st.alias([aid, short(author["id"])], "openalex_merge")

    works, tmp = [], st.root / "works" / f"{aid}.jsonl.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        async for w in client.works(aid, cfg["min_year"], cfg.get("max_works_pages")):
            f.write(json.dumps(w, ensure_ascii=False) + "\n")
            w.pop("abstract_inverted_index", None)  # saved above; not needed in memory
            works.append(w)
    os.replace(tmp, st.root / "works" / f"{aid}.jsonl")
    log(f"  {len(works)} works saved")

    allowed = {short(str(x)) for x in cfg.get("allowed_fields") or []}
    co, my_affils, my_insts, inst_names = {}, collections.Counter(), collections.Counter(), {}
    for w in works:
        auths = w.get("authorships") or []
        y = w.get("publication_year") or 0
        small, recent = len(auths) <= cfg["max_authors_per_paper"], y >= year - 3
        me = next((a for a in auths if author_id(a) == aid), {})
        mine = inst_ids(me)
        if recent:
            my_affils.update(me.get("raw_affiliation_strings") or [])
            for i in me.get("institutions") or []:
                my_insts[short(i["id"])] += 1
                inst_names[short(i["id"])] = i.get("display_name")
        topic = w.get("primary_topic") or {}
        in_field = not allowed or bool(allowed & {short((topic.get(k) or {}).get("id")) for k in ("field", "subfield")})
        for a in auths:
            b = author_id(a)
            if not b or b == aid:
                continue
            c = co.setdefault(b, dict(name=None, orcid=None, joint=0, small=0, last=0, inst=None, inst_id=None,
                                      lab=0, field=False))
            c["name"] = a["author"].get("display_name") or c["name"]
            c["orcid"] = a["author"].get("orcid") or c["orcid"]
            c["joint"] += 1
            if small:
                c["small"] += 1
                c["field"] |= in_field
            if y >= c["last"]:
                c["last"] = y
                for i in (a.get("institutions") or [])[:1]:
                    c["inst"], c["inst_id"] = i.get("display_name"), short(i.get("id"))
            if small and recent and mine & inst_ids(a):
                c["lab"] += 1

    by_orcid, by_name = collections.defaultdict(list), collections.defaultdict(list)
    for b, c in co.items():
        if c["orcid"]:
            by_orcid[c["orcid"]].append(b)
        if c["name"] and c["inst_id"]:
            by_name[(c["name"].lower(), c["inst_id"])].append(b)
    for reason, groups in (("orcid", by_orcid), ("name+institution+coauthor", by_name)):
        for ids in groups.values():
            if len(ids) > 1:
                st.alias(ids, reason)

    # The three caps below keep papers, links and the queue growing in step with the number of
    # researchers expanded — uncapped, each researcher added ~450 links and ~190 queue entries.
    top = sorted(co.items(), key=lambda kv: (-kv[1]["small"], -kv[1]["joint"]))
    for b, c in top[:cfg.get("max_coauthor_edges")]:
        line = dict(a=aid, b=b, a_name=name, b_name=c["name"], b_institution=c["inst"],
                    joint_papers=c["small"] or c["joint"], last_joint_year=c["last"],
                    depth_b=st.enqueued.get(b, {}).get("depth", depth + 1), type="coauthor", source="openalex")
        if not c["small"]:
            line["large_paper"] = True  # seen ONLY on papers above max_authors_per_paper: recorded, never queued
        st.edge(**line)

    raw = my_affils.most_common(1)[0][0] if my_affils else None
    inst = my_insts.most_common(1)[0][0] if my_insts else None
    m = DEPT.search(raw or "")
    dept, dept_cols = None, []
    # A pipe, quote, bang or colon in the name would change the meaning of the filter.
    if m and inst and not re.search(r'[|"!:]', m.group(1)) and cfg.get("max_department_colleagues", 200):
        dept = m.group(1).strip()
        counts, names = collections.Counter(), {}
        try:
            async for w in client.department_works(inst, dept, f"{year - 3}-01-01",
                                                   cfg.get("max_department_pages", 2)):
                for a in w.get("authorships") or []:
                    b = author_id(a)
                    if (b and b != aid and inst in inst_ids(a)
                            and any(dept.lower() in s.lower() for s in a.get("raw_affiliation_strings") or [])):
                        counts[b] += 1
                        names[b] = a["author"].get("display_name")
        except httpx.HTTPStatusError as ex:  # colleagues are best effort; the researcher is still saved
            log(f"  department search failed: {ex.response.status_code}")
        dept_cols = counts.most_common(cfg.get("max_department_colleagues", 200))
        for b, n in dept_cols:
            st.edge(a=aid, b=b, a_name=name, b_name=names[b], b_institution=inst_names.get(inst),
                    joint_papers=co.get(b, {}).get("small", 0), department=dept, department_papers=n,
                    depth_b=st.enqueued.get(b, {}).get("depth", depth + 1), type="same_department",
                    source="openalex_affiliation_search")
        log(f"  {dept}: {len(dept_cols)} colleagues")

    lab = [(b, c) for b, c in top if c["lab"] >= 2][:cfg.get("max_coauthor_edges")]
    for b, c in lab:
        st.edge(a=aid, b=b, a_name=name, b_name=c["name"], b_institution=c["inst"], joint_papers=c["small"],
                shared_institution_papers=c["lab"], depth_b=st.enqueued.get(b, {}).get("depth", depth + 1),
                type="same_lab", source="inferred")

    # ponytail: lab members are inferred only. Scraping the lab's own people page (ORCID website or a
    # web search, then name -> ID resolution) is not built; "unresolved" is where its leftovers go.
    write_atomic(st.root / "colleagues" / f"{aid}.json", json.dumps(dict(
        author_id=aid, department=dept, raw_affiliation=raw,
        institution={"id": inst, "name": inst_names.get(inst)} if inst else None,
        department_colleagues=[dict(id=b, name=names[b], papers=n, source="openalex_affiliation_search")
                               for b, n in dept_cols],
        lab_members=[dict(id=b, name=c["name"], shared_papers=c["lab"], source="inferred") for b, c in lab],
        unresolved=[]), ensure_ascii=False))

    queued = 0
    if depth < cfg["max_depth"]:
        for b, c in top:
            if queued == cfg.get("max_new_per_researcher"):
                break
            if c["small"] and c["field"] and b not in st.alias_ids:
                queued += st.enqueue(b, depth + 1, e["seed_id"], aid, "same_lab" if c["lab"] >= 2 else "coauthor",
                                     c["small"])
        for b, _ in dept_cols:
            queued += st.enqueue(b, depth + 1, e["seed_id"], aid, "same_department")
    st.append("done.txt", aid)  # written LAST — everything above is redone if we die before this line
    st.done.add(aid)
    log(f"  done: {len(co)} co-authors, {len(lab)} lab, {queued} newly queued")
    return name


async def run(cfg, root=DATA, seeds=(), refresh=False, retry_failed=False, client=None, echo=print):
    st = State(root, cfg, refresh, retry_failed)
    for s in seeds:
        st.enqueue(s, 0, s)
    client = client or Client(cfg)
    stopfile = root / "state" / "STOP"
    stopfile.unlink(missing_ok=True)
    stats = dict(expanded=0, failed=0, halted=None)

    cap = cfg.get("max_researchers")

    async def worker(n):
        with open(root / "logs" / f"worker-{n}.log", "a", encoding="utf-8") as lf:
            def log(msg):
                lf.write(f"{time.strftime('%H:%M:%S')} {msg}\n")
                lf.flush()
            while not (STOP or stats["halted"] or stopfile.exists()):
                if cap and len(st.done) >= cap:  # workers mid-researcher still finish, so it lands a few over
                    log(f"  stopping: reached max_researchers ({cap})")
                    break
                aid = st.pop()
                if aid is None:
                    if st.active == 0:  # nobody can add to the queue any more
                        break
                    await asyncio.sleep(0.2)
                    continue
                if aid in st.done and not refresh:
                    continue
                st.active += 1
                try:
                    name = await expand(st, client, aid, log)
                    stats["expanded"] += 1
                    echo(f"[{len(st.done)} done, {len(st.heap)} queued] worker {n}: {aid} {name}")
                except Halt as ex:
                    stats["halted"] = str(ex)
                    log(f"  stopping: {ex}")
                except Exception as ex:
                    st.attempts[aid] += 1
                    st.append("failed.jsonl", dict(author_id=aid, error=f"{type(ex).__name__}: {ex}"[:500],
                                                   attempts=st.attempts[aid], time=now()))
                    log(f"  FAILED (attempt {st.attempts[aid]}): {type(ex).__name__}: {ex}"[:300])
                    if st.attempts[aid] < cfg["max_attempts"]:
                        st.push(st.enqueued[aid])
                    else:
                        stats["failed"] += 1
                finally:
                    st.active -= 1
            log("worker stopped")

    await asyncio.gather(*(worker(i + 1) for i in range(cfg["concurrency"])))
    stats.update(queued=len(st.heap), requests=client.requests)
    await client.http.aclose()
    st.close()
    return stats


def open_windows(n):
    if os.name != "nt":
        return print(f"--windows is Windows-only; here run: tail -f {DATA}/logs/worker-N.log")
    for i in range(1, n + 1):
        log = DATA / "logs" / f"worker-{i}.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.touch()
        cmd = (f"$host.UI.RawUI.WindowTitle='crawler {i}'; mode con cols=90 lines=16; "
               f"Get-Content -Wait -Tail 30 -Encoding UTF8 '{log.resolve()}'")
        subprocess.Popen(["powershell", "-NoProfile", "-NoExit", "-Command", cmd],
                         creationflags=subprocess.CREATE_NEW_CONSOLE)


def on_sigint(*_):
    STOP.append(1)
    if len(STOP) > 1:
        raise KeyboardInterrupt
    print("\nFinishing the researchers in progress (Ctrl-C again to quit now)...")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--retry-failed", action="store_true")
    ap.add_argument("--windows", action="store_true")
    args = ap.parse_args()
    cfg = load_config()
    with open("seeds.txt", encoding="utf-8") as f:
        seeds = [short(l.split("#")[0].strip()) for l in f if l.split("#")[0].strip()]
    signal.signal(signal.SIGINT, on_sigint)
    if args.windows:
        open_windows(cfg["concurrency"])
    stats = asyncio.run(run(cfg, seeds=seeds, refresh=args.refresh, retry_failed=args.retry_failed))
    print(f"\nExpanded {stats['expanded']}, failed {stats['failed']}, still queued {stats['queued']}, "
          f"{stats['requests']} requests.")
    if stats["halted"]:
        print("STOPPED:", stats["halted"])
    elif stats["queued"]:
        print("Stopped early; run crawl.py again to resume.")


if __name__ == "__main__":
    main()
