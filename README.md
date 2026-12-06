# Researcher crawler

Starts from seed researchers, expands each one from [OpenAlex](https://openalex.org) (their record, every
paper, co-authors, department colleagues, likely lab members), and saves the raw responses as files under
`data/`. A live page shows the graph as it grows.

## Setup

Python 3.11 or newer.

```bash
pip install -r requirements.txt
```

1. Get a free OpenAlex API key at <https://openalex.org/settings/api> and set it as `OPENALEX_API_KEY`
   in the environment, or as `openalex_api_key` in `config.yaml`.
2. Put one OpenAlex author ID per line in `seeds.txt`. To find IDs:

   ```bash
   python openalex.py resolve "Name" "University"
   ```

### Why the key matters

Without a key, OpenAlex gives a $0.10 daily budget shared by everyone on your network and refuses to page
past an author's first 100 papers, which stops the crawl. A free key gives $1 a day. A page of papers
costs $0.0001 and a department search costs $0.001, so $1 covers a few thousand researchers. When the
budget runs out the crawl stops cleanly; run it again after midnight UTC to carry on.

## Commands

| Command | Does |
| --- | --- |
| `python crawl.py` | Starts or resumes the crawl |
| `python crawl.py --windows` | Same, plus one console window per worker (Windows) |
| `python status.py` | Done, queued and failed counts, counts by depth, works saved, rate |
| `python viz_server.py` | Live graph at <http://localhost:8000> |
| `python export.py` | Writes `export-<timestamp>.tar.gz` with a `manifest.json` |
| `python build_profiles.py --as-of YYYY-MM-DD [--backtest]` | A profile card per expanded researcher |
| `python build_edges.py [--as-of YYYY-MM-DD]` | Weighted links in `data/edges.csv` |
| `python upload_supabase.py [--as-of YYYY-MM-DD]` | Upserts researchers, papers and edges into Supabase (`supabase_schema.sql`); needs `SUPABASE_URL` and `SUPABASE_SERVICE_KEY`; `--slim` fits a free-tier project |
| `python test_crawl.py` | Acceptance checks against a fake OpenAlex |

On Windows, `start_windows.cmd` starts the graph server, the crawl and the worker windows, and opens the
page.

## Stopping and resuming

Ctrl-C finishes the researchers in progress and exits. Creating an empty file `data/state/STOP` does the
same, which is how to stop a crawl running on another machine. Run `crawl.py` again to resume: finished
researchers are skipped, and one that was interrupted is redone and its files overwritten.

`--retry-failed` gives researchers that hit `max_attempts` another go. `--refresh` expands everyone again.

## Files

```
data/
  authors/<id>.json      raw author record, plus depth, seed_id, fetched_at
  works/<id>.jsonl       every paper by that author, one raw record per line
  colleagues/<id>.json   department, institution, department colleagues, lab members
  logs/worker-N.log      what each worker is doing
  state/                 enqueued.jsonl, done.txt, failed.jsonl, edges.jsonl, aliases.jsonl
```

A researcher is done only when their ID is in `done.txt`, which is written last. A paper appears in the
works file of each of its authors; duplicates are removed when tables are built.

## Workers

The crawl is one process. `concurrency` in `config.yaml` sets how many researchers it expands at once, and
each of those workers writes its own log. `--windows` opens a window on each log. All workers share one
rate limit (`requests_per_second`) and one queue, which is what keeps a researcher from being expanded
twice.

## Viewing the graph from another machine

`viz_server.py` listens on this machine only. To watch from elsewhere without opening a port:

```bash
ssh -L 8000:localhost:8000 <crawl machine>    # then open http://localhost:8000
```

Or run `python viz_server.py --host 0.0.0.0` and allow port 8000 through the firewall.

## Not built

- Reading a lab's own people page. Lab members are inferred from shared institution on two or more recent
  papers and marked `"source": "inferred"`.
- The graph draws co-author links only. Department and lab links are in `edges.jsonl`.
- `min_year` is 1900, not the 2015 in the first draft of the config, because profiles need the full
  publication history.
