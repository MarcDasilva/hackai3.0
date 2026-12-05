# OpenAlex researcher crawler: P1 spec

## Objective

Build and run a queue-based crawler that starts from seed researchers, expands each one fully from OpenAlex, saves the raw author and paper records as files on disk, and bundles them for export. The files are reorganised into tables afterwards.

## Deliverables

1. A public Git repository with the crawler, schema, and a README with run instructions.
2. A running crawl that can be stopped and resumed without losing or duplicating work.
3. An export archive of the raw files with a manifest.
4. A status command that reports queued, done and failed counts and works saved.

## Non-goals for P1

- No crawling of CVs, theses or seminar pages. Lab and department people pages are fetched only to list a researcher's colleagues.
- No embeddings, LLM summaries or department parsing. Store the abstracts and raw affiliation text so these can be added later.
- No Google Scholar or LinkedIn scraping.
- No facial recognition or image processing of any kind.
- No path search, front end, database or normalised tables.

Constraint: this is a hackathon build with a submission deadline of Sunday Dec 6, 2026 at 5:00 pm ET. Prefer the simplest implementation that meets the acceptance checks.

## Stack and layout

Python 3.11 and files on disk; no database in P1.

| Part | Choice |
|---|---|
| Language | Python 3.11 |
| HTTP | httpx with retries and backoff |
| Concurrency | One process using asyncio, with a few researchers expanded at once |
| Storage | JSON and JSON Lines files under `data/` |

### Repository layout

```
crawl.py          # the queue loop
openalex.py       # API client
status.py         # prints progress
viz_server.py     # serves the live graph page
viz/index.html    # the live graph page
build_profiles.py # post-pass: raw files -> profile cards for an as-of date
build_edges.py    # post-pass: raw files -> links for an as-of date
export.py         # bundles data/ with a manifest
config.yaml
seeds.txt         # one OpenAlex author ID per line
data/             # created at run time
README.md
```

### config.yaml

```yaml
max_depth: 3
min_year: 2015
max_authors_per_paper: 50 # papers above this add no queue entries
allowed_fields: []        # OpenAlex field or subfield IDs; empty means no filter
concurrency: 4
requests_per_second: 5
max_attempts: 3
openalex_email: ""        # sent as the mailto parameter
openalex_api_key: ""      # from the environment if set
```

## Storage: raw files

The crawler saves raw API responses and a small amount of crawl state; nothing is normalised. Tables are built from these files later.

```
data/
  authors/A5012345678.json     # raw author record, plus {depth, seed_id, fetched_at}
  works/A5012345678.jsonl      # every work by that author, one raw work per line
  colleagues/A5012345678.json  # department, institution, department colleagues, lab members, with sources
  state/
    enqueued.jsonl             # append-only: {author_id, depth, seed_id, via_author, via_type, joint_papers}
    done.txt                   # append-only: one author ID per line, written last
    failed.jsonl               # append-only: {author_id, error, attempts, time}
    edges.jsonl                # append-only: one line per link found (coauthor, same_department, same_lab)
    aliases.jsonl              # append-only: pairs of author IDs that are the same person
```

- A researcher is done only when both of their files exist and their ID is in `done.txt`.
- Write files atomically: write to a temporary name in the same folder, then rename.
- Duplicates are expected. A paper appears in the works file of each of its authors. Deduplication happens when tables are built.
- Keep the raw responses whole. Use `select=` to drop only fields that are certainly unused.

## Researcher profile card

Each expanded researcher gets a derived profile, built from their raw files for a given as-of date and saved as both JSON and the text card below.

### Text card

```
[author_id] as of YYYY-MM-DD
Name: <omitted in backtest mode>
Career: first paper YYYY, N papers (M in last 2 yrs), ~K co-authors/paper
Institution: current; past (with years)
Role: <title or unknown>
Topics: t1, t2, t3
Venues: v1, v2
Recent papers: "title" (year, venue) x3-5
Signals: students yes/no/unknown · openings <date or unknown> · group size N/unknown · upcoming talk <date or none>
```

### Where each field comes from

| Field | Derived from | Available in P1 |
|---|---|---|
| author_id, as-of date | Run parameter | Yes |
| Name | Author record `display_name`; left out in backtest mode | Yes |
| First paper year | Earliest publication year in the works file | Yes |
| Papers, papers in last 2 years | Count of works dated on or before the as-of date; count in the two years before it | Yes |
| Co-authors per paper | Median of (author count - 1) over works in the five years before the as-of date | Yes |
| Current institution | Most frequent institution on the researcher's own authorships in the two years before the as-of date | Yes |
| Past institutions with years | First and last year each institution appears on their authorships | Yes |
| Role | Lab or department page | No: unknown, with an inferred guess stored separately |
| Topics | Top three primary topics over works in the five years before the as-of date | Yes |
| Venues | Top two venues over the same works | Yes |
| Recent papers | Three to five most recent works on or before the as-of date: title, year, venue | Yes |
| Students | Lab page | Inferred only: yes when they are last author on two or more recent papers whose first author began publishing within the previous five years |
| Openings | Lab page | No: unknown |
| Group size | Lab page | Inferred only: distinct co-authors sharing their institution on two or more papers in the last two years |
| Upcoming talk | Seminar and conference pages | No: none |

Fields marked inferred are stored with `"source": "inferred"` so they can be replaced when lab pages are crawled.

### Backtest mode (no leakage)

- Use only works with a publication date on or before the as-of date.
- Do not read summary fields from the author record (`works_count`, `cited_by_count`, `h_index`, `last_known_institutions`, `topics`); they describe today. Recompute everything from the dated works.
- Do not use citation counts; they include citations made after the as-of date.
- Omit the name.
- Scraped signals may be used only when taken from a page snapshot dated on or before the as-of date; otherwise unknown.

Crawler requirement: set `min_year` to 1900 so each works file holds the full publication history. First paper year and paper counts are wrong otherwise.

### JSON file (`data/profiles/<as_of>/<author_id>.json`)

```json
{
  "author_id": "A5012345678",
  "as_of": "2024-12-31",
  "name": null,
  "career": {"first_paper_year": 2011, "papers": 84, "papers_last_2y": 13, "coauthors_per_paper": 5},
  "institution": {"current": {"id": "I151746483", "name": "University of Waterloo"},
                  "past": [{"id": "I185261750", "name": "University of Toronto", "from": 2011, "to": 2016}]},
  "role": {"value": "unknown", "inferred": "likely principal investigator"},
  "topics": ["t1", "t2", "t3"],
  "venues": ["v1", "v2"],
  "recent_papers": [{"paper_id": "W...", "title": "...", "year": 2024, "venue": "..."}],
  "signals": {
    "students": {"value": "yes", "source": "inferred"},
    "openings": {"value": "unknown"},
    "group_size": {"value": 7, "source": "inferred"},
    "upcoming_talk": {"value": "none"}
  }
}
```

Command: `python build_profiles.py --as-of 2024-12-31 [--backtest]` writes the JSON files and a `profiles.txt` with every text card. Without `--as-of` it uses today's date and includes names.

Links between researchers are built by `build_edges.py` from the same works files and take the same `--as-of` option, so a backtest graph contains only papers published by that date. Each link stores both author IDs, joint papers, first and last joint year, co-author weight, supervised count, probability, and up to five evidence paper IDs.

## Queue and crawl loop

The crawler takes one researcher from the queue, saves everything about them, queues their co-authors, and repeats until the queue is empty.

### Queue

- An in-memory priority queue ordered by depth, then by most joint papers with the researcher who led to them.
- Every enqueue is appended to `state/enqueued.jsonl` first.
- On start-up, rebuild the queue from `enqueued.jsonl` minus the IDs in `done.txt`, then add any seeds from `seeds.txt` not already present, at depth 0.
- Keep a set of every ID ever enqueued, so nobody is queued twice.

### Expanding one researcher

1. Check the lists first. If the researcher's ID is in `done.txt`, skip them unless the run was started with `--refresh`.
2. Fetch the author record and write `authors/{id}.json`.
3. Fetch all of the author's works, page by page, and write them to `works/{id}.jsonl`.
4. Co-authors on every paper. Go through all works and collect every co-author, counting joint papers. Append one `coauthor` line per co-author to `state/edges.jsonl`. Co-authors who appear only on papers above `max_authors_per_paper` are recorded with `large_paper: true` and are not queued.
5. Department colleagues. Take the researcher's department and institution from their most frequent raw affiliation text in the last three years. Query OpenAlex for works from that institution whose affiliation text matches the department, over the last three years, and collect authors whose own affiliation on those works matches. Keep up to `max_department_colleagues` (default 200), most papers first. Append a `same_department` line for each.
6. Lab members.
   - Inferred: co-authors who share the researcher's institution on two or more papers in the last three years. Append `same_lab` lines with `source: inferred`.
   - From the lab's own page, best effort: find the lab or group people page (the website on their ORCID record, or one web search for name plus institution plus lab), fetch it, extract names and roles, and resolve each to an author ID. Append `same_lab` lines with the page URL as the source. If no page is found or it fails, carry on.
7. Write `colleagues/{id}.json` with the department, institution, department colleagues and lab members found.
8. Enqueue each co-author, department colleague and lab member at depth + 1, subject to the depth limit, the field filter and the duplicate checks below. Department-only colleagues get a lower priority than co-authors.
9. Append the author ID to `done.txt`.

Field filter: when `allowed_fields` is set, queue a co-author only if at least one joint paper has a primary topic in an allowed field.

### Duplicate checks

- Before enqueueing: look the ID up in the set of every ID ever enqueued. If present, do not add it again; only record the new link.
- Before expanding: look the ID up in the done set and check whether its author and works files exist. If done, skip. If files exist but the ID is not in `done.txt`, redo it and overwrite.
- Before adding a person found by name (from a lab or department page): resolve them to an OpenAlex author ID first, matching on ORCID, then on name plus institution. Never create a second entry for someone already in the lists. If no confident match exists, store the name in the colleagues file as unresolved and do not queue it.
- Split author profiles: OpenAlex sometimes has two IDs for one person. When two IDs share an ORCID, or share a name, an institution and co-authors, record the pair in `state/aliases.jsonl` and treat the lower ID as the main one.
- Before writing a link: keep a set of (a, b, type) already written. For a repeat, write a new line only if the joint-paper count has changed.

### Failure handling

- On an exception, append to `failed.jsonl` and re-queue the researcher until `max_attempts` is reached.
- A researcher interrupted mid-expansion is not in `done.txt`, so the next start expands them again and overwrites their files.

Stopping: the crawl ends when the queue is empty. Ctrl-C finishes the researchers in progress and exits; running `crawl.py` again resumes.

## Live graph view

A local web page shows the researcher graph as it grows: nodes appear as researchers are discovered, change colour when they are expanded, and edges appear as co-author links are found.

### What the crawler adds

- When a researcher is expanded, append one line per co-author (from papers within the author limit) to `data/state/edges.jsonl`: `{a, b, a_name, b_name, b_institution, joint_papers, last_joint_year, depth_b, type, source}`.
- Nothing else changes in the crawl loop. Node status comes from the existing `enqueued.jsonl`, `done.txt` and `failed.jsonl`.

### Server (`viz_server.py`)

- A small local server (FastAPI or the standard library) on port 8000.
- `GET /` serves `viz/index.html`.
- `GET /updates?edges_offset=N&done_offset=M` returns only what was appended to `edges.jsonl` and `done.txt` since those byte offsets, plus the new offsets and the current counts.
- It only reads the state files, so it can start and stop independently of the crawler.

### Page (`viz/index.html`)

- One HTML file using a force-directed graph library loaded from a CDN (force-graph on canvas; switch to sigma.js with WebGL if the graph passes about 5,000 visible nodes).
- Polls `/updates` every 2 seconds and adds nodes and edges without resetting the layout.
- Node colour by status: seed, expanded, queued, failed.
- Node size by number of links; edge thickness by joint papers.
- Hover shows name, institution and depth. Click opens the researcher's OpenAlex page and highlights their neighbours.
- Counters in a corner: discovered, expanded, queued, failed, edges, researchers per minute.
- Controls: search by name, a maximum-depth slider, a minimum-joint-papers slider (default 2, to keep the picture readable), and pause or resume updates.

### Keeping it responsive

- Merge repeated edges between the same pair, keeping the highest joint-paper count.
- Show researchers who are only queued as small, faint nodes, or hide them with a toggle.
- Cap visible nodes at a configurable number and keep the best-connected ones.

### Acceptance checks

- [ ] With the crawler running, new nodes and edges appear on the page within a few seconds without a reload
- [ ] A queued node changes colour when its researcher is expanded
- [ ] Reloading the page rebuilds the full current graph
- [ ] The page stays usable with 3,000 nodes on screen
- [ ] Stopping the server does not affect the crawl

## OpenAlex client

All data comes from the OpenAlex REST API at https://api.openalex.org. Confirm endpoint names, field names, rate limits and any API-key requirement against the current documentation at docs.openalex.org before coding; the details below are from memory and may have changed.

### Calls needed

| Purpose | Request |
|---|---|
| One author | `GET /authors/{author_id}` |
| All works by an author | `GET /works?filter=authorships.author.id:{author_id},from_publication_date:{min_year}-01-01&per-page=200&cursor=*` |
| Resolve a name to an ID (seed helper) | `GET /authors?search={name}&filter=last_known_institutions.id:{institution_id}` |
| Department colleagues | `GET /works?filter=authorships.institutions.id:{institution_id},raw_affiliation_strings.search:{department},from_publication_date:{three years ago}` with cursor paging. Confirm the affiliation-search filter name in the current docs. |

Paging: use cursor paging. Start with `cursor=*`, then pass `meta.next_cursor` from each response until it is null.

Limit the payload: pass `select=` with only the fields used: `id, doi, display_name, publication_year, type, cited_by_count, authorships, primary_topic, topics, abstract_inverted_index, primary_location`.

### Fields to read from a work

- `authorships[].author.id`, `.author.display_name`, `.author.orcid`
- `authorships[].author_position`, `.is_corresponding`
- `authorships[].institutions[].id`, `.display_name`, `.country_code`, `.type`
- `authorships[].raw_affiliation_strings`
- `primary_topic` and `topics[]` with their subfield, field and domain
- `abstract_inverted_index` (a word-to-positions map; rebuild the text by sorting positions)
- `primary_location.source.display_name` for the venue

Fields to read from an author: `display_name`, `display_name_alternatives`, `orcid`, `works_count`, `cited_by_count`, `summary_stats.h_index`, `last_known_institutions`, `affiliations`, `topics`.

### Client rules

- Send the configured email as the `mailto` parameter and the API key if one is set.
- One shared rate limiter across all workers at `requests_per_second`.
- On HTTP 429 or 5xx, retry with exponential backoff and jitter, up to 5 times, honouring `Retry-After`.
- Strip the `https://openalex.org/` prefix from IDs before storing.
- Time out each request at 30 seconds.

## Link weights and researcher metrics

These formulas apply later, when the raw files are turned into tables. In P1 only the optional `build_edges.py` uses the co-author weight and probability; field names below are the intended table columns.

Co-author weight for a pair (a, b), summed over joint papers with at most `max_authors_per_paper` authors:

```
w_ab = sum over papers p of  1 / (n_p - 1) * 0.5 ^ ((Y - y_p) / H)
```

Here n is the paper's author count, y its year, Y the current year, and H the half-life from `recency_half_life_years`.

### Supervision (inferred)

- `supervised_count` = the number of joint papers where one of the pair is first author and the other is last author, with at least one shared institution on that paper.
- Set `supervisor_id` to the last-author side when `supervised_count >= 2` and that person's `first_paper_year` is at least 5 years earlier than the other's. Compute this in the table-building pass, when both researchers are expanded.

### Probability (starting values, to be tuned later)

```
s_ab = w_ab + 2 * [supervised]
p_ab = 0.05 + 0.85 * (1 - exp(-0.7 * s_ab))
```

Also store per link: `joint_papers`, `first_joint_year`, `last_joint_year`, and up to five `evidence_paper_ids`, most recent first.

### Researcher metrics (computed when a researcher is expanded)

| Field | How |
|---|---|
| `first_paper_year`, `last_paper_year` | Min and max year over their authorships. Because works are fetched from `min_year`, take `first_paper_year` from the author record's earliest year if available |
| `paper_count`, `citation_count`, `h_index` | From the author record |
| `coauthor_count` | Distinct co-authors on papers within the author limit |
| `coauthor_institution_count` | Distinct institutions among those co-authors |
| `top_topics` | Top 10 topics by count over their papers, with weights normalised to sum to 1 |
| `current_institution_id` | First entry of `last_known_institutions` |

## Commands, export and acceptance checks

### Commands

| Command | Does |
|---|---|
| `python openalex.py resolve "Name" "University"` | Prints matching OpenAlex author IDs for choosing seeds |
| `python crawl.py` | Starts or resumes the crawl from `seeds.txt` and `data/state/` |
| `python status.py` | Prints done, queued and failed counts, counts by depth, total works saved, and researchers per minute |
| `python build_edges.py` | Optional: reads `data/works/` and writes `data/edges.csv` using the formulas above |
| `python export.py` | Writes `export-<timestamp>.tar.gz` |
| `python viz_server.py` | Serves the live graph at http://localhost:8000 |
| `python build_profiles.py --as-of YYYY-MM-DD [--backtest]` | Writes a profile JSON per expanded researcher and `profiles.txt` with the text cards |

### Export

- A compressed archive of the whole `data/` folder.
- A `manifest.json` inside it: config used, seeds, counts of author files, works files and done IDs, crawl start and end times, git commit.
- Export must be safe to run while the crawl is still going; include only researchers listed in `done.txt`.

### Acceptance checks

- [ ] With one seed and `max_depth: 1`, the crawl finishes and every co-author of the seed within the author limit has an author file and a works file
- [ ] Running `crawl.py` again after it finishes fetches nothing
- [ ] Killing the process mid-run and restarting resumes with no researcher lost
- [ ] No researcher is expanded twice in one run
- [ ] A simulated HTTP 429 is retried with backoff and does not fail the researcher
- [ ] A 300-author paper adds no queue entries
- [ ] Counts in `manifest.json` match the files in the archive
- [ ] Every line of every works file parses as JSON

## Work split and inputs needed

Three workstreams; the crawler comes first and can start running as soon as it passes the one-seed check.

| Agent | Owns |
|---|---|
| A: crawler | `openalex.py`, `crawl.py`, `status.py`, `config.yaml`, the storage layout and resume logic |
| B: post-pass and export | `export.py`, `build_edges.py`, the acceptance checks; works against a small sample of files from A |
| C: live graph | `viz_server.py` and `viz/index.html`; works against a recorded sample of the state files until the crawler is running |

### Run plan once built

1. Run with one seed and `max_depth: 1` as a smoke test, and open a few of the files to check them.
2. Add the full seed list, set `max_depth: 3`, and start the crawl.
3. Run `export.py` every few hours so downstream work always has a recent snapshot.

### Inputs still needed from the team

- [ ] Seed researchers: names and institutions, or OpenAlex author IDs
- [ ] Fields to allow (two or three), as OpenAlex field or subfield IDs
- [ ] Email address for the `mailto` parameter, and an API key if the current terms require one
