# Prospecting: design

What happens after the pipeline has connected a user to their people of
interest: every routed candidate becomes a prospect, and Prospect tells the user
when to approach each one and where they could meet in person, with the
evidence for each claim. Built as the last stage of the Python pipeline in
`pipeline/`, on the tables in Supabase project `prospect`, read by the Next.js
frontend in `frontend/`.

Build spec reference: component 10 ("Prospect list and signals") and the
"Prospect list" and "Signals feed" screens in `Researcher warm-path dashboard:
build spec`. Upstream: `docs/superpowers/specs/2026-12-05-atlas-user-flow-design.md`.

Deadline: Sunday Dec 6, 2026, 5:00 pm ET. Milestones are ordered so the demo
works after the first two.

## Intent

The pipeline today runs `graph.py` (find and rank candidates, read their
homepages) and then `connect.py` (join each candidate to the map and route a
path). The path answers "through whom". Prospecting answers "when" and
"where". A researcher is approachable at particular moments: a student just
left, they moved institutions, they posted an opening, they published in the
user's corner, they are giving a talk nearby. Those moments pass. A third
stage, `prospect.py`, runs after `connect.py`, turns each routed candidate into
a prospect, computes the signals that are live for them, and writes both. The
frontend shows the verdict and lets the user track status and say where they
will be.

Marc's direction, 2026-12-05: prospecting runs at the end of the pipeline,
after users are connected to their people of interest.

The goal decides which signals count. `graph.py`'s `plan` step already has the
LLM classify the user's goal into `supervisor` (a lab or graduate place), `job`
(postdoc or research post), `collaboration` or `feedback`, and their career
stage, but keeps both only in graph state. This design stores them on
`profiles` so the verdict can read them. `feedback` counts as `collaboration`
for weights.

## Goals, non-goals, anti-goals

Goals

- After a pipeline run, `/prospects` is already populated: every candidate
  with a path is a prospect with a verdict (approach now, soon, wait, hold),
  its top reasons, the path probability and a status the user can change.
- Every reason is a dated signal with a source the user can open.
- From the path page or a profile, one click adds any other researcher as a
  prospect. Graph signals appear immediately; web signals arrive on the next
  run.
- The user can record an event they are attending; the list shows which
  prospects are plausibly there.
- Re-running the stage refreshes stale prospects without touching the user's
  statuses or notes.

Non-goals

- Drafting or sending messages. The spec's drafting component is separate work.
- Crawling conference programmes or department seminar listings at scale. Only
  what the existing homepage read returns for the person.
- A learned or backtested score. Weights are hand-set starting values; the
  events module backtest is the optional last milestone.
- Notifications or a hosted scheduler. Refresh is a command, run by whoever
  runs `connect.py` today.
- Migrating existing `saved` rows.

Anti-goals

- Stating a signal as fact when it is inferred. Student departures, lab
  fullness and institution moves are inferred from authorship and are labelled
  so, the way the profile page labels them today.
- A verdict with no visible reasons. If no signal fired, the verdict is "wait"
  and says so.
- The browser writing web-derived signals. ONLY the pipeline, with the service
  key, writes `signals` rows of web kinds; the browser writes graph-kind rows
  for prospects it adds by hand and nothing else.
- A re-run that resets a prospect the user has marked approached or closed.

## Constraints

- Pipeline: Python, LangGraph, `httpx`, Claude Sonnet through OpenRouter with
  the Exa web plugin (`llm_enrich` in `graph.py`), OpenAlex with the rotating
  `OPENALEX_API_KEYS` list, Supabase through PostgREST with the service key.
  Credentials for local runs are in `.context/*.env`.
- `connect.py` finishes with `candidates` rows carrying `author_id`,
  `nearest`, `connector`, `path` (find_path rows) and `path_p`. A candidate
  without a path is still written; the design decides below whether it becomes
  a prospect.
- `graph.py`'s `enrich` step already reads each finalist's homepage once and
  drops anyone retired, deceased or out of academia before `write`. Web
  signals for a fresh run come from that read, extended; no second read.
- Frontend: JavaScript, Next.js 16 app router, `@supabase/supabase-js`
  browser client. Follow `.agents/skills/frontend-motion-design/SKILL.md`;
  Chillax and Synonym typefaces.
- Supabase statement timeout is 8 s for `authenticated`, which the browser
  path of the graph function must respect against the largest researcher
  (6,031 papers, 26,137 edges). Query `papers.author_ids` with the contains
  operator so the GIN index is used. `papers.authorships` is empty in the
  current slim load, so nothing may depend on per-paper affiliations.
- A prospect may be an unexpanded person: no `researchers` row, only the
  `candidates.profile` built from OpenAlex and the homepage read. Graph
  signals then rest on `papers` rows that mention them and on the profile.

## Approaches

Three were considered.

1. **Compute on visit from the browser.** A Next.js route reads homepages
   with the Anthropic web search tool when the user opens `/prospects`, and a
   Vercel cron refreshes nightly. Demos live, but it duplicates the homepage
   read `graph.py` already does, needs the Anthropic and OpenAlex keys on
   Vercel, and puts a second LLM reader beside the pipeline's. Dropped once
   Marc said prospecting belongs at the end of the pipeline.
2. **A third pipeline stage.** `prospect.py` runs after `connect.py`, seeds
   prospects from the routed candidates, computes graph signals through one
   SQL function, takes web signals from the extended homepage read, polls
   OpenAlex for new works, and writes everything with the service key. The
   frontend reads, tracks status and attending events, and calls the same SQL
   function for prospects added by hand. Chosen: one reader, one writer, the
   keys already in place, and `/prospects` is full the moment the run ends.
3. **Backtested verdict first.** Approach 2 plus measured weights from
   `backend/embedding/events.py`. A half day on its own, covering three goal
   types. Kept as the optional last milestone.

Marc chose the pipeline-tail shape on 2026-12-05.

## Data model additions

Appended to `supabase_users.sql`. Row-level security on the three user tables
with the same `auth.uid() = user_id` policy as `saved`; the pipeline bypasses
it with the service key.

```sql
alter table profiles add column if not exists goal_type text;   -- supervisor | job | collaboration | feedback
alter table profiles add column if not exists stage     text;   -- student | early-career | mid-career | senior | industry

create table if not exists prospects (
  user_id     uuid not null references auth.users on delete cascade,
  author_id   text not null,              -- OpenAlex id; may be unexpanded
  label       text not null,              -- name, so unexpanded people need no lookup
  institution text,
  origin      text not null check (origin in ('pipeline', 'user')),
  path_p      numeric,                    -- from candidates.path_p; null for user-added
  status      text not null default 'watching'
              check (status in ('watching','approached','replied','meeting','closed')),
  note        text,
  added_at    timestamptz not null default now(),
  checked_at  timestamptz,                -- last time web and OpenAlex signals were refreshed
  primary key (user_id, author_id)
);

create table if not exists signals (
  user_id      uuid not null references auth.users on delete cascade,
  author_id    text not null,
  kind         text not null,             -- vocabulary below
  key          text not null,             -- dedupe within kind: paper id, year, url, or 'current'
  happened_on  date,                      -- null when the page gives no date
  title        text not null,             -- one line, shown on the card
  detail       text,                      -- quoted text or the inferred rule, shown when opened
  source_url   text,
  inferred     boolean not null default false,
  weight       numeric not null,          -- signed; the verdict sums these with decay
  created_at   timestamptz not null default now(),
  primary key (user_id, author_id, kind, key)
);

create table if not exists attending (
  id         bigint generated always as identity primary key,
  user_id    uuid not null references auth.users on delete cascade,
  title      text not null,               -- "NeurIPS 2026", "Waterloo CS seminar"
  starts_on  date not null,
  ends_on    date,
  city       text,
  venue_hint text                         -- short name matched against paper venues, e.g. "NeurIPS"
);
```

Policies: `prospects` and `attending` full access to the owner. `signals`
select for the owner; insert for the owner ONLY where `kind` is a graph kind
(a check in the policy against the list below), so the browser cannot forge an
opening. `prospects` replaces the `kind = 'path'` use of `saved`; `saved`
keeps working for `kind = 'researcher'`.

## Pipeline stage: `pipeline/prospect.py`

```
cd pipeline && OPENROUTER_API_KEY=... OPENALEX_API_KEYS=k1,k2 SUPABASE_URL=... SUPABASE_SERVICE_KEY=... .venv/bin/python prospect.py <user_id>
.venv/bin/python prospect.py --stale          # every user's prospects with checked_at older than 20 h
```

`connect.py`'s `__main__` calls `prospect.run(user_id)` after its summary line,
so a pipeline run ends with prospects written. Steps, as LangGraph nodes like
the other two files:

1. **load**: the user's `profiles` row (goal_type, stage, author_id, city,
   candidate venues and topics) and `candidates` for the user, plus existing
   `prospects` rows.
2. **seed**: upsert a `prospects` row with `origin = 'pipeline'` for every
   candidate with a non-null `path`. Candidates without a route are not
   prospects: the user cannot reach them yet, and the list would fill with
   dead cards. Upsert touches `label`, `institution`, `path_p` only, never
   `status`, `note` or `added_at`. User-added prospects for the same user are
   kept and refreshed too.
3. **graph**: for each prospect, `select * from prospect_graph_signals(target,
   user_id)` through `/rpc`, upsert the rows.
4. **web**: for a prospect whose `candidates.profile` came from this run
   (`candidates.run_at` newer than `prospects.checked_at`), map the extended
   enrichment fields in the profile to signal rows. Otherwise, when
   `checked_at` is older than 20 h, call `llm_enrich` with the same prompt as
   `graph.py`'s `enrich` and map its result. `max_concurrency` 4 as in
   `enrich`; the run's spend cap in `graph.py` applies.
5. **openalex**: one keyed request per prospect for works in the last 90 days
   (`from_publication_date`), producing `new_paper` rows for works not in
   `papers`; when the user has an `author_id`, filter those works by
   `cites:<user work ids>` for `cites_you` (one request per prospect, the
   user's work ids fetched once). Institution history for `moved` comes from
   the author record's `affiliations`, already fetched by `graph.py` into
   `past_institutions` for candidates; for user-added prospects the stage
   fetches the author record once.
6. **write**: upsert all rows into `signals`, set `checked_at = now()`, print
   one JSON summary line like the other two stages.

Rows for a (prospect, kind, key) that no longer fire are deleted on refresh,
except rows whose kind is `opening`, `talk` or `status`, which keep their
`happened_on` and age out through decay; a page that stops mentioning an
opening does not mean it was filled.

### Extending the homepage read

`Enrichment` in `graph.py` gains fields, each optional, each with the page URL
it came from where the LLM can give one:

| field | what |
|---|---|
| `opening_date` | the date on the opening note, ISO, if stated |
| `talk_date`, `talk_venue`, `talk_city` | split out of `upcoming_talk` so a date and a place exist |
| `grant` | a new grant or award named in the last 12 months, quoted, with date |
| `sabbatical` | on leave or visiting elsewhere, with dates |
| `location` | the city the page places them in |

`enrich`'s prompt asks for these in the same sentence that asks for openings
and talks. The `enriched` event and the `candidates.profile` shape gain the
same keys, so the welcome page's reading phase can show "talk on Dec 10" if it
wants to. Nothing else in `graph.py` changes.

## Signal vocabulary

Each row is one `kind`. Weight is the starting value; the goal column says
which goal types the weight applies to (others get 0 for that kind). Age
decay: a weight is multiplied by `0.5 ^ (months since happened_on / 6)`,
except `opening`, `talk`, `season` and the stop kinds, which do not decay.

Graph kinds, computed by `prospect_graph_signals(target text, me uuid)` in
`supabase_users.sql`, callable by the browser and the pipeline alike:

| kind | fires when | goals | weight | inferred |
|---|---|---|---|---|
| `new_paper` | a paper dated in the last 60 days | all | 2, 3 if no venue (preprint) | no |
| `new_topic` | a `primary_topic` in their last three papers that never appeared before and matches a topic in the user's candidate profile | all | 2 | no |
| `joint_with_your_side` | a paper in the last 12 months co-authored with someone one hop from the user in `path_edges` | all | 3 | no |
| `student_left` | a first author on two or more of their papers whose last joint paper is 12 to 30 months old, with no newer joint paper | supervisor, job | 2 | yes |
| `promoted_to_pi` | first papers as last author within the last 24 months after five or more earlier papers | supervisor, job | 2 | yes |
| `same_venue` | a venue in their last 12 months of papers that is also in the user's candidate venues | all | 1 | no |
| `same_city` | `profiles.city` appears in their institution name | all | 1 | no |
| `lab_full` | three or more new first authors in the last 12 months | supervisor, job | -2 | yes |
| `inactive` | no paper in 36 months | all | -3 | no |

Pipeline-only kinds:

| kind | source | goals | weight |
|---|---|---|---|
| `moved` | newest `past_institutions` entry started within 18 months and differs from the one before | supervisor, job | 2, inferred |
| `cites_you` | OpenAlex `cites` filter, last 12 months | all | 3 |
| `opening` | extended read: opening text, `opening_date` | supervisor, job | 4 |
| `grant` | extended read | supervisor, job | 2 |
| `talk` | extended read: `talk_date` in the next 90 days | all | 2, plus 2 when `talk_city` matches the user's city |
| `status` | extended read: left academia, retired, deceased | all | hold |
| `sabbatical` | extended read, while its dates run | all | -1 |

Computed in the browser on render, never stored:

| kind | fires when | goals | weight |
|---|---|---|---|
| `season` | today is inside the application window for the goal | supervisor: +1 Sep to Jan, -2 Feb to May; job: +1 Jan to Apr |
| `attending_match` | an `attending` row overlaps a `talk` by date and city, or its `venue_hint` matches a `same_venue` or `talk` venue | all | 3 |

The season table assumes North American cycles and that the user wants to
start in the next academic cycle. Marc's call for the weekend; a start-date
field at onboarding is the upgrade.

## Verdict

Computed in the browser from the prospect's `signals` rows plus the two
render-time kinds, never stored:

- Sum of decayed weights for kinds that apply to the user's `goal_type`
  (`feedback` and null count as `collaboration`).
- Any `status` signal forces **hold**, shown with the quoted reason.
- Sum ≥ 6: **approach now**. 3 to 5: **approach soon**. 0 to 2: **wait**.
  Below 0: **hold**.
- Reasons: the three highest absolute decayed weights, newest first on ties.
  Negative reasons are shown too, so a "wait" explains itself.
- No signals: "wait" and "Nothing has changed since the run on <date>".

Weights, thresholds and the goal mapping live in ONE place,
`frontend/app/prospects/signal-rules.js`, and `prospect.py` imports the same
numbers from `pipeline/signal_rules.json`, which the JS file reads too.
`// ponytail:` hand-set weights; M5 is where they become measured.

## Screens

Two additions and two changed buttons. Layout follows the atlas page: one
column, bands with a heading, the dock on top.

**`/prospects`** (new; dock link "Prospects" next to Atlas)

```
Prospects                                   Attending: NeurIPS 2026, Dec 8–13 (+ add)
Last run: today 14:02 · 14 prospects

APPROACH NOW
┌─ Anna Levin · University of Waterloo · watching ▾ ──────────────────┐
│ Posted an opening on Nov 14: "We are recruiting two PhD students…" ↗│
│ Moved from Toronto to Waterloo in 2025 (inferred from affiliations) │
│ Talk at NeurIPS, Dec 10, Vancouver — you are attending               │
│ Path: you → R. Shah → A. Levin (34%)                                 │
└─────────────────────────────────────────────────────────────────────┘

APPROACH SOON
┌─ …
WAIT
┌─ …
HOLD
┌─ J. Park · on leave until Aug 2026 ↗
```

- Grouped by verdict, approach now first; within a group newest signal first.
- Status is a select on the card. `closed` cards collapse to one line at the
  bottom.
- The path line links to `/r/[id]/path`; the name to `/r/[id]` when the person
  is expanded, else to their OpenAlex record.
- Opening a card shows every signal with date, inferred label and source.
- The Attending line opens a small inline form: title, start date, end date,
  city, venue hint. Rows are listed with a remove control.
- Empty state before any run: "Your prospects appear when your research run
  finishes." with a link to `/welcome`. After a run with no routes: "No one
  reachable yet. Open a researcher and choose Add to prospects."

**Path page and profile page.** "Save this path" becomes "Add to prospects":
inserts a `prospects` row with `origin = 'user'`, calls
`prospect_graph_signals` and inserts the graph rows, then reads "In your
prospects" and links to `/prospects`. The profile page keeps its "Save"
bookmark and gets the same button beside it.

**Atlas page.** The "Saved paths" list reads `prospects` instead of `saved
where kind = 'path'`, titled "Prospects", each row with its verdict word; the
"People" list stays on `saved`.

## Milestones

| | Builds | Done when |
|---|---|---|
| M1 | Schema and policies; `prospect_graph_signals`; `prospect.py` seed + graph + write, chained from `connect.py`; `graph.py` stores `goal_type` and `stage`; `/prospects` with cards, verdict, status, season | After `connect.py <user>` on the test user, `/prospects` shows every routed candidate with a verdict and graph reasons; the function runs under 8 s on the most prolific researcher |
| M2 | Extended `Enrichment` and prompt; `prospect.py` web + openalex nodes; `--stale` | The test user's run yields at least one `opening`, `talk` or `grant` row and a `new_paper` for a prospect with a recent preprint; a second run does not reset statuses |
| M3 | `attending` table and form; `attending_match`; "Add to prospects" on path and profile pages; atlas list switched | An event with city and dates marks a prospect whose talk overlaps it; a hand-added prospect shows graph reasons at once |
| M4 (optional) | Backtest: for each `events.py` event, which signal kinds were live for the match in the as-of year versus a random non-match; lift per kind | A lift table in `docs/` and `signal_rules.json` updated where lift contradicts a starting weight |

Cut order if behind: M4, then the attending half of M3.

## Calls made in this document

- Candidates without a path are not seeded as prospects.
- Web-kind signals are written by the pipeline only; the browser may write
  graph kinds for hand-added prospects.
- `opening`, `talk` and `status` rows survive a refresh that no longer sees
  them; everything else is recomputed.
- `moved` reads institution history, not papers, because the slim load has no
  per-paper affiliations. `group_shrank` from the earlier draft is dropped for
  the same reason.
- Goal type comes from the pipeline's existing LLM classification, stored on
  `profiles`; the browser falls back to `collaboration` when null.
- Season windows assume North American cycles and a start in the next cycle.
- Scheduling is a `--stale` flag, not a hosted cron.

## Left to the builder

- Exact SQL for each graph signal and how the function stays under the
  timeout (collect the prospect's papers once, then each signal over that set).
- The `signal_rules.json` shape and how the JS file loads it.
- Field wording in the extended `Enrichment` prompt.
- Card styling within the motion design skill; the verdict colours.
- Test seeds from the test user's existing candidates: one with a known opening
  page, one with a recent preprint, one on leave.
