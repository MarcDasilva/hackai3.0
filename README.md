<p align="center">
  <img src="assets/thumbnail.webp" alt="Prospect" width="530" />
</p>

<p align="center">
  <a href="https://getprospect.vercel.app">Live demo</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#evaluation">Evaluation</a> ·
  <a href="https://github.com/MarcDasilva/hackai3.0/blob/main/docs/benchmarks/embedding-vs-llm-judge-report.pdf">Benchmark report (PDF)</a> ·
  <a href="#getting-started">Getting started</a>
</p>

The best opportunities in research rarely come from a cold email. They come from an introduction: someone who already knows you vouching for you to someone who knows the person you want to reach. Prospect makes that network visible and usable.

Prospect reads your CV and goals and ranks the ten researchers, out of more than 20,000, who best fit where you want to go. It maps a route of up to six introductions to each one, through the people you already know, built from papers written together, shared departments, courses and photos. Then it writes a warm introduction for every person on the route and tells you when the moment is right to reach out.

## Overview

Prospect was built for HackAI 3.0, whose prompt was: *build a tool that lets you reach people through those you already know. Pick who you want to reach, see who can introduce you, and get things to talk about to reach your end goal.*

| The prompt asks | What Prospect does |
| --- | --- |
| Pick who you want to reach | A fine-tuned embedding model ranks the ten best-fitting researchers for your CV and goal. Web search adds people the graph does not have yet. |
| See who can introduce you | A bidirectional search over a graph of 20,000+ researchers finds the most likely chain of introductions, up to six hops, plus alternatives. Every hop carries its evidence: the joint paper, the department, the course or the photo. |
| Get things to talk about | Hover any person on the route to see a warm introduction written in your voice, grounded only in what that pair really shares. A backtested forecast and live signals tell you when to send it. |

## Features

- **Ten matches, ranked for you.** Upload a CV, papers and photos and answer a few questions; the research run streams in and returns your ten best fits as animated figures.
- **Introduction routes.** For each match, a 3D map draws the most likely route and up to two alternatives. Click a step to see the evidence behind it.
- **Warm introductions on hover.** Hover a person on the route to read the opening of an email to them, in your voice: it goes through the person who introduces you, names what those two work on together, and asks for the next introduction.
- **When to approach.** A verdict from live signals (openings, talks, new papers) and a forecast of the next twelve months, with the drivers behind it.
- **Watch and automate.** One sentence of dropdowns arms a watch, for example "when their odds pass 3× typical, draft my note to the first hop". When it fires, the draft is ready to copy.
- **Meet in person.** Talks, conference editions and your own events in the same city, with one-click calendar entries.
- **Photos become links.** A group photo of you with someone on a route becomes a real introduction hop, and the route search runs again.
- **The atlas, open to everyone.** Visitors can pick any two researchers and see the path between them, browse the graph and its leaderboards, and read researcher and paper pages.
- **Prospects board.** Track everyone you are approaching from watching to meeting, with their signals, verdict and places to meet.

## Architecture

<p align="center">
  <img src="assets/prospect-architecture.png" alt="Prospect architecture: a local crawler fills the map; each user's run searches, matches, routes and returns ten researchers with warm intros" width="900" />
</p>

Rectangles are workers and models, cylinders are data stores, and diamonds are the hand-offs between them. Everything meets in one Supabase table that holds 20,000+ researchers, 1,300,000+ papers, 2,700,000+ connections and 3,161 institutions.

- **Crawler (local machine).** A local web-scraping agent finds researchers, photos, labs and co-authors. Each research profile is embedded with `researcher-matcher-bge-base-v5`, our fine-tuned model on Modal, and saved to the map.
- **Search workers.** When a user uploads a profile, CV, photo, known connections and GitHub, ten local web-scraping agents find about 40 new researchers tailored to the user's goals and interests, embed them, and save them to the map.
- **Match worker.** The user's embedding is compared by cosine similarity with every stored researcher's embedding to find the ten that best fit the user's goal.
- **Faces.** InsightFace on Modal parses the user's photos, embeds the faces, and finds researchers the user already knows.
- **Route worker.** A bidirectional search over the map joins the user's known connections to each of the top ten researchers.
- **Forecast.** A custom logistic regression over 13 features predicts how likely each target researcher is to fulfil the user's goal.
- **Result.** The top ten researchers, each with a route and a warm introduction for every person on it. A prospecting cron then monitors recent publications, conferences and news for the researchers the user watches, to time the outreach.

The Mermaid source of an earlier version of this diagram is in [`docs/architecture/`](docs/architecture/README.md).

## How It Works

| Step | What happens | Where |
| --- | --- | --- |
| 1. Profile | Claude reads the CV, papers and links into a profile shaped like a researcher card; OpenAlex fills in real works and topics | `frontend/app/api/candidate` |
| 2. Find | Nearest researchers by vector search, plus web search for people the graph lacks | `pipeline/graph.py` |
| 3. Rank | The fine-tuned matcher scores every candidate against the user; the top ten are kept | `backend/embedding/` |
| 4. Connect | Web finds join the graph; `find_path` searches from both ends for the most likely chain, up to six hops | `pipeline/connect.py`, `database/supabase_users.sql` |
| 5. Faces | A face in the user's photo that matches a researcher's portrait becomes a direct link | `backend/faces/`, `pipeline/headshots.py` |
| 6. When | Goal-specific signals and a backtested forecast give a verdict per match | `pipeline/prospect.py`, `pipeline/forecast.py` |
| 7. Act | Warm introductions per person on the route, and a first message grounded in the route's shared threads | `frontend/app/api/talking-points`, `pipeline/prospect.py` |

## Evaluation

We measured three things: how well the matcher finds the right researcher, whether it beats asking an LLM to judge the candidates, and how well the forecast predicts who will take on a student, hire or start a collaboration. The matcher comparison is written up in full in the [benchmark report (PDF)](https://github.com/MarcDasilva/hackai3.0/blob/main/docs/benchmarks/embedding-vs-llm-judge-report.pdf).

### Matching model

The matcher is BAAI's bge-base fine-tuned on 3,653 real collaboration, supervision and hiring events, with LLM-written user descriptions. It was tested on a frozen set of 380 real events (310 collaboration, 36 supervisor, 34 job); for each event the model ranks 4,823 researchers and we check where the real person lands.

| Model | Size | Collab recall@15 | Collab recall@100 | Collab MRR | Collab median rank | Supervisor recall@15 / @100 | Job recall@15 / @100 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| bge-base, untuned (starting point) | 110M | 0.27 | 0.67 | 0.086 | 44.5 | 0.36 / 0.72 | 0.26 / 0.53 |
| bge-large, untuned | 335M | 0.31 | 0.69 | 0.098 | 36.5 | 0.33 / 0.72 | 0.26 / 0.47 |
| arctic-embed-l v2, untuned | 568M | 0.28 | 0.69 | 0.098 | 35.0 | 0.31 / 0.78 | 0.24 / 0.53 |
| Qwen3-Embedding-0.6B, untuned | 0.6B | 0.27 | 0.68 | 0.098 | 38.5 | 0.39 / 0.81 | 0.29 / 0.56 |
| Qwen3-Embedding-4B, untuned | 4B | 0.30 | 0.68 | 0.087 | 36.0 | 0.44 / 0.78 | 0.26 / 0.56 |
| Qwen3-0.6B, fine-tuned | 0.6B | 0.36 | 0.75 | 0.146 | 26.0 | 0.56 / 0.86 | 0.38 / 0.56 |
| bge-large, fine-tuned | 335M | 0.48 | 0.80 | 0.157 | 19.0 | 0.58 / 0.86 | 0.35 / 0.74 |
| Qwen3-4B, LoRA fine-tuned | 4B | 0.48 | 0.80 | 0.186 | 17.5 | 0.61 / 0.86 | 0.41 / 0.65 |
| **v5: bge-base, fine-tuned (ours)** | **110M** | **0.50** | **0.80** | **0.188** | **15.0** | 0.58 / 0.81 | **0.44** / 0.65 |

- Fine-tuning nearly doubles collaboration recall@15 (0.27 to 0.50) and moves the real person's median position from 44.5th to 15th of 4,823.
- Larger untuned models gain almost nothing. Larger fine-tuned models tie v5 while being 3 to 36 times bigger, so the published model is the small one.
- The supervisor and job sets are small (about ±12 to 17 points at 95%). Details: [`docs/embedding/HANDOFF.md`](docs/embedding/HANDOFF.md).

### Matcher vs an LLM judge

On 520 held-out queries with ten candidates each ([raw tables](docs/benchmarks/embedding-vs-llm-judge.md)):

| System | hit@1 | MRR | Cost per 1,000 queries | Latency (p50) |
| --- | --- | --- | --- | --- |
| Matcher (bge-base v5) | **0.263** | **0.491** | ≈ $0.03 of GPU time | 192 ms on a Modal T4 |
| Claude Sonnet 5.5 as judge | 0.102 | 0.332 | $12.93 | 1.5 s |
| Random | 0.100 | 0.293 | – | – |

Searching the whole map with an LLM judge would cost $6.23 and 12.8 minutes per query; the matcher does it in one vector search.

### Forecast backtest

The "when to approach" forecast is a logistic model per goal, fit on 1.1M atlas papers with features observable at the end of a year (output, growth, last-author share, recent hiring, departures, topic change, moves). Trained on 2015 to 2023 and tested on 2024 across 17,825 researchers:

| Outcome (goal) | Base rate | AUC | Top decile rate | Bottom decile rate |
| --- | --- | --- | --- | --- |
| Takes on a new student (supervisor) | 30.3% | 0.743 | 75.0% | 10.8% |
| Brings in an established researcher (job) | 8.7% | 0.716 | 25.3% | 2.0% |
| Starts a new collaboration (collaboration) | 22.9% | 0.696 | 54.9% | 8.5% |

### Introduction drafts

The local Qwen 3.5 4B and Claude Sonnet were compared on the same draft prompt for real routes ([`pipeline/compare_drafts.py`](pipeline/compare_drafts.py)). Speed was similar (3.9 to 4.8 s against 2.8 to 4.0 s), but the 4B mixed up papers and invented facts, so drafts and introductions run on Sonnet. A warm-introduction call costs about $0.004 for a two-step route and $0.009 for a six-step route.

## Tech Stack

| Layer | Technology |
| --- | --- |
| Frontend | Next.js, React, Three.js (3D figures and route maps), deployed on Vercel |
| Data | Supabase Postgres with pgvector, row level security, Google sign-in |
| Matching | `researcher-matcher-bge-base-v5` (ours, sentence-transformers), served privately on a Modal T4 GPU |
| Faces | InsightFace `buffalo_l` on Modal |
| Language models | Claude Sonnet 5.5 through OpenRouter (CV reading, planning, homepage reading, drafts and introductions); Qwen 3.5 4B on LM Studio for high-volume helper agents; Claude Haiku for synthetic training data |
| Orchestration | LangGraph / LangChain |
| Sources | OpenAlex, Exa web search, Wikidata, ORCID-listed lab sites, GitHub |

## Security and Privacy

- **Sign-in and ownership.** Users sign in with Google or email through Supabase. Row level security limits every user table (profiles, runs, prospects, watches, saved items) to its owner; candidates and signals are read-only to the user.
- **Public data stays read-only.** Researchers, papers and links are public to read; only the service key, used by the pipeline and the uploader, can write them. Write and refresh functions are revoked from the anonymous and authenticated roles.
- **Faces are treated as biometric data.** Face tables are service-role only, with an opt-out table. Original portraits live in a private bucket; only pixelated copies are public. Users can read and delete their own photo links.
- **Secrets stay on the server.** API keys live in server-only environment files, never in the browser. CORS is limited to the deployed origin.
- **Private model.** The matcher lives in a private Hugging Face repository and is reached only through the Modal SDK, with no public endpoint.
- **Bounded queries.** Database calls from the browser time out after 30 seconds.

## Scalability

- **Scale to zero.** The embedder runs on a Modal T4 that batches 64 texts at a time and shuts down after two idle minutes; the face service is capped at two containers.
- **The map is precomputed.** Every researcher's vector is stored, so matching is one query embedding plus one pgvector search, not a model call per candidate.
- **Search runs in the database.** `find_path` is a bidirectional search in SQL, capped at six hops.
- **Resumable jobs.** The vector backfill and the crawler resume where they stopped, write in small batches and back off when the database is busy.
- **Cost caps.** A research run stops spending at `BUDGET_USD` (default $3; a typical run costs about $0.25). Web finds have an OpenAlex call budget, the crawler shares one rate limiter, and each user has one research run at a time.
- **Caching.** One profile read per page load, introductions cached per route, conference events cached for everyone, and estimated counts for the atlas totals.

## Responsible Design

- **Nothing is invented.** Drafts and introductions may cite only the shared threads found in the data. They never claim a meeting, a relationship or that someone "suggested you write".
- **Inferences are labelled.** A course link or a same-problem link is worded as likely, never as fact.
- **You stay in control.** Prospect drafts; you send. Calendar entries open Google Calendar's own form, and no account is linked.
- **Neutral language.** Introductions refer to people by name, never by gendered pronouns.

## Getting Started

### Prerequisites

- Node.js 20+ and Python 3.11+, with [uv](https://docs.astral.sh/uv/) for the backend
- A Supabase project (apply `database/supabase_schema.sql`, then `database/supabase_users.sql`)
- An OpenRouter key, an OpenAlex key and a Modal account

### Environment variables

Each part reads its keys from its own environment file, which is never committed.

| File | Variables |
| --- | --- |
| `frontend/.env.local` | `NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_ANON_KEY`, `OPENROUTER_API_KEY`, optional `NEXT_PUBLIC_API_ORIGIN` and `CORS_ORIGIN` |
| `pipeline` environment | `SUPABASE_URL`, `SUPABASE_SERVICE_KEY`, `OPENROUTER_API_KEY`, `OPENALEX_API_KEYS` |
| `backend/.env` | `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`, plus a Modal login (`uv run modal token new`) |

### Running locally

```bash
# Frontend
cd frontend && npm install && npm run dev

# Pipeline: one research run, then routes and prospecting for a user
cd pipeline && python -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python graph.py <user_id>          # or graph.py fake.json: a profile from a file, nothing written
.venv/bin/python connect.py <user_id>
.venv/bin/python prospect.py <user_id>

# Embeddings: deploy the private model, then embed any researcher without a vector (resumable)
cd backend
uv run python -m modal deploy embedding/embed_service.py
uv run python -m embedding.embed_service backfill        # --stale also redoes re-fetched rows
```

The research API route runs the Python pipeline, so it needs the pipeline's virtual environment on the machine serving it. The deployed site reaches it through a tunnel (`frontend/scripts/tunnel.sh`).

### Testing

```bash
cd pipeline && python test_connect.py && python test_prospect.py && python test_graph.py && python test_headshots.py
cd backend && uv run python -m pytest -q tests
cd crawler && python test_crawl.py && python test_scrape.py
```

## Repository Structure

| Path | Contents |
| --- | --- |
| `frontend/` | Next.js app: landing, onboarding (`/welcome`), matches (`/matches`), atlas (`/atlas`), graph (`/graph`), prospects (`/prospects`), researcher, path and paper pages, and the API routes |
| `pipeline/` | Research run (`graph.py`), routing (`connect.py`), prospecting and drafts (`prospect.py`), forecast and backtest, in-person events (`irl.py`), headshots, and tests |
| `backend/embedding/` | Matcher training data, training, publishing, the Modal embedder and the vector backfill |
| `backend/faces/` | Face detection and matching on Modal, and face links |
| `crawler/` | The OpenAlex crawler, profile and edge builders, the Supabase uploader and the live graph viewer |
| `database/` | Schema, row level security and SQL functions (`find_path`, `hop_probability`, `nearest_researchers`, `link_edges`, `set_embeddings`) |
| `docs/` | Architecture, benchmarks, the embedding handoff and design specs |

## Researcher Crawler

The map is built by a resumable crawler in `crawler/` that starts from seed researchers and expands each one from OpenAlex: their record, every paper, co-authors, department colleagues and likely lab members. Run every command from inside `crawler/` (`pip install -r requirements.txt` first). Crawl data goes to `crawler/data/`, or to the folder `CRAWL_DATA` points at.

| Command | Does |
| --- | --- |
| `python crawl.py` | Starts or resumes the crawl (`--windows` adds one console per worker on Windows) |
| `python status.py` | Done, queued and failed counts, counts by depth, works saved, rate |
| `python viz_server.py` | Live graph at <http://localhost:8000> |
| `python build_profiles.py --as-of YYYY-MM-DD [--backtest]` | A profile card per expanded researcher, with no data after the given date |
| `python build_edges.py [--as-of YYYY-MM-DD]` | Weighted links in `data/edges.csv` |
| `python upload_supabase.py [--as-of YYYY-MM-DD]` | Upserts researchers, papers and edges into Supabase; `--slim` fits a free-tier project |
| `python export.py` | Writes `export-<timestamp>.tar.gz` with a `manifest.json` |

Set `OPENALEX_API_KEY` in the environment or `openalex_api_key` in `config.yaml`, and put one OpenAlex author ID per line in `seeds.txt` (`python openalex.py resolve "Name" "University"` finds IDs). Without a key, OpenAlex allows $0.10 a day and stops paging after an author's first 100 papers; a free key gives $1 a day, enough for a few thousand researchers. Ctrl-C, or an empty `data/state/STOP` file, stops the crawl cleanly; run it again to resume.

## Roadmap

- **Save introductions.** Store warm introductions in Supabase per route, so a reload does not pay for them again.
- **Host the research API.** The research route runs on a local machine behind a tunnel; move it to hosted workers.
- **Protect the introductions endpoint.** Require a signed-in user before it calls the model.
- **Grow the evaluation sets.** The supervisor and job test sets are small; more real events would narrow their error bars.
- **Notes for the first hop.** Anchored routes start at someone you already know; draft that first ask too.
