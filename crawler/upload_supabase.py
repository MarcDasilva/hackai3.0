"""Post-pass: raw files + profile cards -> the Supabase tables in supabase_schema.sql.

    SUPABASE_URL=https://<ref>.supabase.co SUPABASE_SERVICE_KEY=<service_role key> python upload_supabase.py
    SUPABASE_DB_URL=postgresql://postgres.<ref>:<db password>@<pooler host>:5432/postgres python upload_supabase.py
        # direct Postgres instead of the REST API: no gateway in the way, several times faster
    python upload_supabase.py --as-of 2025-12-31      # profiles from data/profiles/2025-12-31/
    python upload_supabase.py --skip-papers            # researchers and edges only
    python upload_supabase.py --slim                   # fits the free tier's 500 MB: see --help

Safe to rerun: every row is upserted on its primary key. Run build_profiles.py (and build_edges.py
for link weights) first; a researcher with no profile card still gets a row from their author record.
Needs the SERVICE key — the tables are read-only for everyone else (see supabase_schema.sql).
Rows the API keeps rejecting are listed in data/upload_skipped.txt and the load carries on.
"""
import argparse, csv, itertools, json, os, sys, time

import httpx

from crawl import author_id, read_jsonl, read_lines
from openalex import DATA, short

# Figshare figures and supplements arrive as type "dataset"; the rest are not research papers.
SKIP_TYPES = {"dataset", "paratext", "erratum", "editorial", "letter", "retraction", "peer-review"}
PG_BATCH = 2000  # the bulk path over a direct database connection
BATCH = 100  # researcher rows carry big jsonb columns; 500 of them hit the statement timeout


def latest_profiles():
    dirs = sorted(p.name for p in (DATA / "profiles").glob("*") if p.is_dir()) if (DATA / "profiles").exists() else []
    return dirs[-1] if dirs else None


def load(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def abstract_text(inv):
    """OpenAlex ships abstracts as {word: [positions]}; put the words back in order."""
    if not inv:
        return None
    words = sorted((pos, w) for w, ps in inv.items() for pos in ps)
    return " ".join(w for _, w in words)


def researcher_row(aid, as_of):
    a = load(DATA / "authors" / f"{aid}.json")
    p = load(DATA / "profiles" / as_of / f"{aid}.json") if as_of else {}
    c = load(DATA / "colleagues" / f"{aid}.json")
    career, inst, role, sig = p.get("career", {}), p.get("institution", {}), p.get("role", {}), p.get("signals", {})
    current = inst.get("current") or {}
    stats = a.get("summary_stats") or {}
    return {
        "author_id": aid, "name": p.get("name") or a.get("display_name"), "orcid": a.get("orcid"),
        "as_of": p.get("as_of"),
        "first_paper_year": career.get("first_paper_year"), "papers": career.get("papers"),
        "papers_last_2y": career.get("papers_last_2y"), "coauthors_per_paper": career.get("coauthors_per_paper"),
        "institution_id": current.get("id"), "institution": current.get("name"),
        "past_institutions": inst.get("past") or [],
        "role": role.get("value"), "role_inferred": role.get("inferred"),
        "topics": p.get("topics") or [], "venues": p.get("venues") or [], "recent_papers": p.get("recent_papers") or [],
        "students": (sig.get("students") or {}).get("value"), "group_size": (sig.get("group_size") or {}).get("value"),
        "openings": (sig.get("openings") or {}).get("value"), "upcoming_talk": (sig.get("upcoming_talk") or {}).get("value"),
        "works_count": a.get("works_count"), "cited_by_count": a.get("cited_by_count"),
        "h_index": stats.get("h_index"), "i10_index": stats.get("i10_index"),
        "display_name_alternatives": a.get("display_name_alternatives") or [],
        "affiliations": a.get("affiliations") or [], "research_topics": a.get("topics") or [],
        "counts_by_year": a.get("counts_by_year") or [],
        "department": c.get("department"), "raw_affiliation": c.get("raw_affiliation"),
        "department_colleagues": c.get("department_colleagues") or [], "lab_members": c.get("lab_members") or [],
        "depth": a.get("depth"), "seed_id": a.get("seed_id"), "fetched_at": a.get("fetched_at"),
    }


def paper_rows(done, slim=False):
    seen = set()
    for aid in done:
        path = DATA / "works" / f"{aid}.jsonl"
        if not path.exists():
            continue
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    w = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if w["id"] in seen or w.get("type") in SKIP_TYPES:  # a paper sits in EACH author's file
                    continue
                seen.add(w["id"])
                auths = w.get("authorships") or []
                yield {
                    "paper_id": short(w["id"]), "doi": w.get("doi"), "title": w.get("display_name"),
                    "year": w.get("publication_year"), "publication_date": w.get("publication_date"),
                    "type": w.get("type"), "cited_by_count": w.get("cited_by_count"),
                    "venue": ((w.get("primary_location") or {}).get("source") or {}).get("display_name"),
                    "primary_topic": (w.get("primary_topic") or {}).get("display_name"),
                    "topics": [] if slim else w.get("topics") or [],
                    "author_ids": [i for i in (author_id(x) for x in auths) if i],
                    "authorships": [] if slim else auths,
                    "abstract": None if slim else abstract_text(w.get("abstract_inverted_index")),
                }


def edge_rows(done, slim=False):
    """Last line per (pair, type) wins — crawl.py appends a repeat whenever the count changes."""
    edges = {}
    for e in read_jsonl(DATA / "state" / "edges.jsonl"):
        # A shared affiliation string with no joint paper is not evidence of a working link.
        if e["type"] == "same_department" and not e.get("joint_papers"):
            continue
        # Slim keeps the graph between expanded researchers plus repeat collaborations outward.
        if slim and not (e["b"] in done or (e.get("joint_papers") or 0) >= 2):
            continue
        edges[(*sorted((e["a"], e["b"])), e["type"])] = e
    weights = {}
    if (DATA / "edges.csv").exists():
        with open(DATA / "edges.csv", newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                weights[tuple(sorted((r["author_a"], r["author_b"])))] = r
    for (a, b, kind), e in edges.items():
        w = weights.get((a, b), {}) if kind == "coauthor" else {}
        num = lambda k, cast=float: cast(w[k]) if w.get(k) not in (None, "") else None
        yield {
            "a": e["a"], "b": e["b"], "type": kind, "a_name": e.get("a_name"), "b_name": e.get("b_name"),
            "b_institution": e.get("b_institution"), "joint_papers": e.get("joint_papers"),
            "last_joint_year": e.get("last_joint_year"), "department": e.get("department"),
            "department_papers": e.get("department_papers"),
            "shared_institution_papers": e.get("shared_institution_papers"),
            "large_paper": e.get("large_paper"), "depth_b": e.get("depth_b"), "source": e.get("source"),
            "weight": num("weight"), "probability": num("probability"),
            "first_joint_year": num("first_joint_year", int), "supervised_count": num("supervised_count", int),
            "supervisor_id": w.get("supervisor_id") or None,
            "evidence_paper_ids": w["evidence_paper_ids"].split(";") if w.get("evidence_paper_ids") else [],
        }


def post(http, table, key, rows, attempt=0):
    """A timed-out or failed batch is halved and retried — one huge row must not sink the load."""
    try:
        r = http.post(f"/rest/v1/{table}", params={"on_conflict": key}, json=rows)
    except httpx.HTTPError as ex:
        r = None
        reason = f"{type(ex).__name__}: {ex}"
    if r is not None and r.status_code < 300:
        return
    reason = reason if r is None else f"{r.status_code} {r.text[:300]}"
    if len(rows) > 1:
        half = len(rows) // 2
        post(http, table, key, rows[:half], attempt)
        post(http, table, key, rows[half:], attempt)
        return
    if attempt < 5:
        time.sleep(2 ** attempt)
        return post(http, table, key, rows, attempt + 1)
    # One unloadable row (a 3,000-author collaboration paper, say) must not end a multi-hour load.
    rid = rows[0].get(key.split(",")[0])
    print(f"\n  {table}: SKIPPED {rid}: {reason}", flush=True)
    with open(DATA / "upload_skipped.txt", "a", encoding="utf-8") as f:
        f.write(f"{table}\t{rid}\t{reason[:200]}\n")


def pg_upsert(conn, table, key, rows):
    """INSERT ... ON CONFLICT DO UPDATE over libpq. jsonb columns are wrapped per the live schema,
    so a dict or list lands in jsonb and a list of strings lands in text[] without per-table code."""
    from psycopg.types.json import Jsonb
    with conn.cursor() as cur:
        cur.execute("select column_name, data_type from information_schema.columns where table_name = %s", (table,))
        types = dict(cur.fetchall())
    keys = [k.strip() for k in key.split(",")]
    sql = cols = None
    stage = f"_stage_{table}"
    sets_sql = lambda: ", ".join(f"{c} = excluded.{c}" for c in cols if c not in keys)
    def flush(batch):
        nonlocal sql, cols
        if not cols:
            cols = list(batch[0])
            sets = ", ".join(f"{c} = excluded.{c}" for c in cols if c not in keys)
            sql = (f"insert into {table} ({', '.join(cols)}) values ({', '.join('%s' for _ in cols)}) "
                   f"on conflict ({key}) do update set {sets}")
        params = [[Jsonb(r[c]) if types.get(c) == "jsonb" else r[c] for c in cols] for r in batch]
        # COPY into a staging table, then ONE insert-select — row-by-row inserts managed ~65 rows a
        # second over the pooler. Any failure falls back to run(), which isolates the bad row.
        try:
            with conn.cursor() as cur:
                cur.execute(f"create temp table if not exists {stage} (like {table} including defaults)")
                cur.execute(f"truncate {stage}")
                with cur.copy(f"copy {stage} ({', '.join(cols)}) from stdin") as cp:
                    for p in params:
                        cp.write_row(p)
                cur.execute(f"insert into {table} ({', '.join(cols)}) select {', '.join(cols)} from {stage} "
                            f"on conflict ({key}) do update set {sets_sql()}")
            conn.commit()
        except Exception as ex:
            conn.rollback()
            print(f"\n  {table}: bulk batch failed ({type(ex).__name__}: {str(ex)[:120]}), retrying row by row", flush=True)
            run(params, 0)

    def run(params, attempt):
        """Same shape as post(): a failed batch is halved; a single row is retried, then logged."""
        try:
            with conn.cursor() as cur:
                cur.executemany(sql, params)
            conn.commit()
            return
        except Exception as ex:  # timeout, lost connection, bad value — all handled the same way
            conn.rollback()
            reason = f"{type(ex).__name__}: {ex}"[:200]
        if len(params) > 1:
            half = len(params) // 2
            run(params[:half], attempt)
            run(params[half:], attempt)
        elif attempt < 5:
            time.sleep(2 ** attempt)
            run(params, attempt + 1)
        else:
            rid = params[0][cols.index(keys[0])]
            print(f"\n  {table}: SKIPPED {rid}: {reason}", flush=True)
            with open(DATA / "upload_skipped.txt", "a", encoding="utf-8") as f:
                f.write(f"{table}\t{rid}\t{reason}\n")
    return flush


def upsert(http, table, key, rows):
    n, batch = 0, []
    pg_flush = pg_upsert(http, table, key, rows) if not isinstance(http, httpx.Client) else None
    def flush():
        nonlocal n
        if batch:
            if pg_flush:
                pg_flush(batch)
            else:
                post(http, table, key, batch)
            n += len(batch)
            batch.clear()
            print(f"  {table}: {n}", end="\r", flush=True)
    for row in rows:
        batch.append(row)
        if len(batch) == (PG_BATCH if pg_flush else BATCH):
            flush()
    flush()
    print(f"  {table}: {n} rows upserted")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--as-of", default=latest_profiles(), help="profiles directory to read (default: newest)")
    ap.add_argument("--skip-papers", action="store_true")
    ap.add_argument("--tables", default="researchers,researcher_edges,papers", help="comma-separated subset")
    ap.add_argument("--refresh-papers", action="store_true", help="send papers already in the table again "
                    "(direct database connection only; by default they are skipped)")
    ap.add_argument("--skip-first", type=int, default=0, help="skip this many papers from the start instead of "
                    "asking the database which are loaded — the order is fixed, so a count from an earlier "
                    "run is enough, and a throttled database can take longer to list them than to load them")
    ap.add_argument("--slim", action="store_true", help="papers without authorships, topics and abstract; "
                    "edges only between expanded researchers or with 2+ joint papers (about 1/5 the size)")
    args = ap.parse_args()
    url, key, dsn = os.environ.get("SUPABASE_URL"), os.environ.get("SUPABASE_SERVICE_KEY"), os.environ.get("SUPABASE_DB_URL")
    if not dsn and not (url and key):
        sys.exit("Set SUPABASE_DB_URL, or SUPABASE_URL and SUPABASE_SERVICE_KEY (the service_role key, not the anon key).")
    done = list(dict.fromkeys(read_lines(DATA / "state" / "done.txt")))
    print(f"{len(done)} researchers, profiles as of {args.as_of or 'none built'}", flush=True)
    if dsn:
        import psycopg
        http = psycopg.connect(dsn)
        # The pooler drops startup options, so the role's default timeout applies unless set here.
        http.execute("set statement_timeout = 0")
        http.commit()
    else:
        http = httpx.Client(base_url=url, timeout=300, headers={
            "apikey": key, "Authorization": f"Bearer {key}",
            "Prefer": "resolution=merge-duplicates,return=minimal"})
    tables = set(args.tables.split(",")) - ({"papers"} if args.skip_papers else set())
    if "researchers" in tables:
        upsert(http, "researchers", "author_id", (researcher_row(aid, args.as_of) for aid in done))
    if "researcher_edges" in tables:
        rows = edge_rows(set(done), args.slim)
        if dsn:
            # Most links are unchanged between loads — re-sending all of them was the slowest step.
            cols = ("joint_papers", "last_joint_year", "weight", "probability", "supervised_count")
            have = {(a, b, t): v for a, b, t, *v in http.execute(
                f"select a, b, type, {', '.join(cols)} from researcher_edges")}
            http.commit()
            print(f"  researcher_edges: {len(have)} already loaded, sending only new or changed", flush=True)
            same = lambda x, y: x == y if x is None or y is None else abs(float(x) - float(y)) < 1e-6
            rows = (r for r in rows if (v := have.get((r["a"], r["b"], r["type"]))) is None
                    or not all(same(r[c], x) for c, x in zip(cols, v)))
        upsert(http, "researcher_edges", "a,b,type", rows)
    if "papers" in tables:
        rows = paper_rows(done, args.slim)
        if args.skip_first:
            rows = itertools.islice(rows, args.skip_first, None)
        elif dsn and not args.refresh_papers:
            # A paper does not change between loads, and re-sending the ones already there is most
            # of the upload time.
            have = {r[0] for r in http.execute("select paper_id from papers")}
            http.commit()
            print(f"  papers: {len(have)} already loaded, skipping those", flush=True)
            rows = (r for r in rows if r["paper_id"] not in have)
        upsert(http, "papers", "paper_id", rows)


if __name__ == "__main__":
    main()
