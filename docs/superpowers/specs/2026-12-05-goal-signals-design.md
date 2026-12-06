# Goal-driven signal search: design

What the prospecting stage looks for, per goal, for the ten people on
`/matches`, and how it finds it in under a minute. Extends
`docs/superpowers/specs/2026-12-05-prospecting-design.md`; the tables, the
verdict and `/prospects` stay as built. This document adds the search.

Marc's direction, 2026-12-05 (late): "For those matches, I need a more in
depth search based on what our goal was. For Job, we need hiring signal and
for others etc. Build a spec for how to find this information fast based on
the goal we say."

## The problem with today's signals

`prospect.py` has three sources: the graph (papers already loaded), OpenAlex
(new works, citations, affiliation moves), and ONE homepage read per person
that `graph.py` did at research time. That read is two DuckDuckGo results
for "name institution", 4k characters each, through the desktop 4B model,
asked generic questions (openings, talk, grant, leave). It answers "who are
they" well and "are they hiring" badly:

- A hiring note lives on a `/join`, `/positions` or `/opportunities` page,
  on the department's jobs board, on a funder's award list, or in a social
  post. The person's front page rarely says it. In the 10:43 pm run, 30
  profiles were read and 0 `opening` rows came out.
- The questions are the same for every goal. A collaborator does not need
  lab capacity; a job seeker does not need a shared venue.
- One read per person, at research time, is stale by the time the user is on
  `/matches` thinking about who to write to.

## Intent

Given the user's goal (`profiles.goal_type`: `job`, `supervisor`,
`collaboration`; `feedback` counts as `collaboration`) and the ten matches,
run a short, parallel, goal-specific search per person that answers ONE
question for that goal, with dated evidence the user can open:

| goal | the question | the signals that answer it |
|---|---|---|
| `job` | Are they hiring a postdoc or research staff now, or about to? | a posted position, new funding, a departure, a new group, a lab page that says "we are hiring" |
| `supervisor` | Are they taking a student for the next intake? | a "prospective students" note, an opening, new funding, a graduated student, intake deadline, lab size trend |
| `collaboration` | Is there a live thread to pull on right now? | a preprint in the user's corner this quarter, a talk or workshop coming up, a citation of the user, released code or data, a call for papers they organise |

Every signal is a `signals` row of an existing or new kind, so the verdict,
the cards and the automations work unchanged. New kinds get weights in
`signal-rules.json`.

## Goals, non-goals

Goals

- A job seeker's `/prospects` and the `When` pane on `/matches` show hiring
  evidence for every match that has any, each with a date and a link.
- The search for ten people finishes in under 60 s wall clock and under
  $0.50, on the same machines the research run uses (desktop 4B for reading,
  Sonnet for the hard cases, free APIs for the structured sources).
- It runs by itself at the end of the pipeline, after `connect.py`, and again
  from `prospect.py --stale`.
- The user can trigger a fresh look at one person from the card.

Non-goals

- Scraping LinkedIn, X or Bluesky. No API without login; the HTML endpoints
  block. The nearest substitute is a web search restricted to those domains,
  which returns the post text in the snippet often enough to be a signal.
- Crawling whole university job boards. We ask search engines and the
  person's own site, not the board's listing pages.
- Changing the verdict maths. Weights for the new kinds are hand set like the
  rest; the backtest milestone from the parent design still applies.

## Sources, by cost and speed

Measured or known. "Free" means no key and no daily budget we have hit.

| source | reach | cost | latency | key |
|---|---|---|---|---|
| Person's own site: `/join`, `/positions`, `/opportunities`, `/openings`, `/people`, `/prospective-students`, `/news` | openings, lab size, "we are hiring", student notes | free | 0.3 to 2 s per page | none |
| DuckDuckGo HTML search (`web_search` in `graph.py`) | anything with a snippet; `site:` filters work | free, blocks on bursts above ~1 req/s per address | 1 to 3 s | none |
| OpenAlex (`oa` in `graph.py`) | new works, citations, affiliation moves, funders on works (`grants` field) | 10 credits per request; about 5,500 left today | 0.3 to 0.8 s | yes, pooled |
| NIH RePORTER API, `POST https://api.reporter.nih.gov/v2/projects/search` | US grants by PI name and org, with start dates and amounts | free | 1 to 2 s | none |
| NSF Awards API, `https://api.nsf.gov/services/v1/awards.json?pdPIName=` | US NSF awards by PI name | free | 1 to 2 s | none |
| arXiv API, `http://export.arxiv.org/api/query?search_query=au:` | preprints by name, with dates and abstracts | free, 1 req / 3 s politeness | 1 to 2 s | none |
| GitHub API, `GET /users/{login}/events/public`, `GET /search/repositories?q=user:` | released code, activity in the last 90 days | 60 req/h unauthenticated, 5,000 with a token | 0.5 s | optional |
| Google Scholar, ResearchGate, LinkedIn pages | blocked or login walled | skip | | |

Canadian funders (NSERC, CIHR) publish award lists as pages, not APIs; the
web search covers them with `site:` filters. UKRI's Gateway to Research has
an API (`gtr.ukri.org/gtr/api/projects?q=`) and is worth adding for UK
matches when there is time; not in the first cut.

## What runs, per goal

The search for one person is a plan of at most six fetches and one model
call, chosen by goal. Fetches are independent and run together; the model
call reads what came back. Each row below is one fetch.

### `job`

| fetch | how | produces |
|---|---|---|
| Lab site hiring pages | from the homepage found at research time (`candidates.profile.homepage`), try `/join`, `/positions`, `/opportunities`, `/openings`, `/jobs`; keep the first two that return 200 and mention postdoc, position, hiring, opening or apply | `opening` with the quoted note; `opening_date` when the page states it |
| Jobs board search | DuckDuckGo: `"<name>" postdoc OR "research associate" OR "research scientist" (site:jobs.ac.uk OR site:euraxess.ec.europa.eu OR site:higheredjobs.com OR site:nature.com/naturecareers OR site:academicjobsonline.org OR site:<institution domain>)` | `opening` from a result whose snippet names the person or their lab |
| Social hiring post | DuckDuckGo: `"<name>" (hiring OR "we are recruiting" OR "postdoc position") (site:linkedin.com OR site:bsky.app OR site:x.com)`, snippets only | `opening`, `inferred = true` when the snippet is the only evidence |
| New funding | NIH RePORTER by PI last name and organisation, fiscal year this and last; NSF by PI name; OpenAlex works in the last 12 months with `grants` set, funder names and award ids | `grant` with funder, start date, title; a start within 6 months is the strongest hiring sign there is |
| Departure | already computed: `student_left` from the graph function | kept, weight unchanged |
| New group | already computed: `promoted_to_pi`, `moved` | kept |

### `supervisor`

| fetch | how | produces |
|---|---|---|
| Prospective students page | homepage plus `/prospective-students`, `/students`, `/join`, `/apply`, `/faq`; keep pages mentioning "prospective", "PhD", "graduate", "apply" | `student_note`: quoted guidance (how to apply, "I am not taking students in 2027", "email with your CV"); weight +3 when it invites, -4 when it declines |
| Intake deadline | department graduate admissions page found by search: `<institution> <department> graduate admissions deadline` | `deadline` with the date; weight +2 inside 60 days of it, 0 otherwise; render-time like `season` |
| Lab size trend | the lab page's people list (count now) against `group_size` stored at research time and first-author counts from the graph | `lab_full` or `lab_room`: a group that shrank by two or more in a year has room |
| New funding | as for `job`; a multi-year grant that started this year funds students | `grant` |
| Graduated student | search: `"<name>" PhD thesis <year> OR dissertation <year> site:<institution domain>`; or `student_left` from the graph | `student_left` kept; the thesis page gives it a date and a source |
| Teaching and leave | from the existing read: `sabbatical` | kept |

### `collaboration`

| fetch | how | produces |
|---|---|---|
| Preprints this quarter | arXiv by author name, last 120 days; OpenAlex works last 90 days (already) | `new_preprint` with abstract excerpt; `new_topic` when the abstract matches the user's topics |
| Cites you | already computed: `cites_you` | kept, weight 3 |
| Talks and workshops | search: `"<name>" (keynote OR invited talk OR workshop OR seminar) 2026`; homepage `/news`, `/talks` | `talk` with date, venue, city; `organising` when they are on a programme committee or run a workshop |
| Code and data | GitHub search for the person's login (from homepage links) and repos pushed in 90 days; Zenodo and Hugging Face by name via search | `released` with the repo or dataset, date, stars |
| Call for papers | search: `"<name>" "call for papers" OR "special issue" 2026` | `organising` |
| Shared venue | already computed: `same_venue` | kept |

### New signal kinds

Added to `signal-rules.json` and `KIND_LABEL` on the prospects page.

| kind | goals | weight | decays | inferred |
|---|---|---|---|---|
| `student_note` | supervisor | +3 inviting, -4 declining | no | no |
| `deadline` | supervisor | +2 inside 60 days | render time | no |
| `lab_room` | supervisor, job | +2 | yes | yes |
| `released` | collaboration | +2 | yes | no |
| `organising` | collaboration | +2 | no | no |

`opening` and `grant` keep their weights but gain `job`-specific detail:
`detail` carries the funder, amount band and start date for a grant, the
role and closing date for an opening.

## How it is fast

The research run showed the shape that works: fetch everything first, in
parallel, then let the models read from a queue. Same here, per person.

1. **Plan is a table, not a model call.** The goal picks the fetch list
   above. No LLM decides what to search; that saved 4 to 5 s per person in
   `graph.py` when the plan moved to a fixed query set.
2. **All fetches for all ten people start at once.** Ten people times at
   most six fetches is sixty HTTP calls, through the existing
   `_fetch_pool` widened to 20 workers. DuckDuckGo gets at most one request
   per second per address, so the search queries go through a rate gate of
   one in flight per second; the structured APIs and the lab pages have no
   such limit and finish in the first 3 s. Expected: lab pages and APIs done
   by 3 s, searches done by 25 s (about 25 queries at one per second).
3. **Structured sources need no model.** NIH, NSF, arXiv, GitHub and
   OpenAlex come back as JSON. A grant row, a preprint row, a release row are
   built in Python. Only page text needs reading.
4. **One model call per person, on the pages that mattered.** The pages and
   snippets that passed the keyword filter (postdoc, hiring, prospective,
   apply, deadline, talk, workshop; at most 8k characters total) go to ONE
   extraction call with a goal-specific Pydantic schema. The desktop 4B reads
   one person at a time (about 3 s each); Sonnet reads six in parallel when
   the 4B queue is longer than three, exactly as `_claim_and_read` does today.
   Ten reads finish within 10 s of the last fetch.
5. **Skip what cannot change.** A person whose `checked_at` is under 20 h old
   and whose goal plan already ran keeps their rows; only the user pressing
   "Look again" forces it. Structured sources are refreshed anyway because
   they are free and fast.
6. **Budget guard.** The run's `BudgetExceeded` cap from `graph.py` applies.
   Sonnet reads are the only spend: ten extraction calls on 8k characters
   each is about $0.15. If the cap trips, the 4B finishes the queue alone.

Timeline for ten people, expected: structured signals written by 5 s,
page-based signals by 35 s, done by 40 s. Worst case with DuckDuckGo
throttling: searches degrade to snippets already received, and the run still
ends by 60 s because every fetch has a 6 s timeout and the queue drains.

## Where it plugs in

`prospect.py` gains a `deep_signals(goal, prospect, cand) -> list[dict]`
source beside `web_signals` and `openalex_signals`, called from `refresh`
when `fresh or stale or force`. The plan tables above are a dict keyed by
goal in a new `pipeline/goal_plans.py`, with one function per fetch kind so
`test_prospect.py` can fake each. Extraction schemas:

```python
class HiringRead(BaseModel):      # job
    opening: str | None          # quoted note, else None
    opening_role: str | None     # postdoc | research scientist | research associate | engineer
    opening_date: str | None     # ISO, only if written
    closing_date: str | None
    hiring_phrase: str | None    # "we are hiring" style line from a lab page, quoted
    source_url: str | None

class StudentRead(BaseModel):     # supervisor
    note: str | None             # quoted guidance for prospective students
    taking: str                  # yes | no | unknown
    how_to_apply: str | None
    deadline: str | None         # ISO
    people_listed: int | None
    source_url: str | None

class ThreadRead(BaseModel):      # collaboration
    talk: str | None; talk_date: str | None; talk_venue: str | None; talk_city: str | None
    organising: str | None       # workshop, special issue, committee, quoted
    source_url: str | None
```

Rows come out through the existing `row()` helper, so `title`, `detail`,
`source_url`, `happened_on`, `inferred` and `weight` are set once.

Trigger: `connect.py` already calls `prospect.run(user_id)` at the end, and
the research route now spawns `connect.py` after `graph.py`; nothing new to
wire. `prospect.run` reads `profiles.goal_type`, which `graph.py` stores
before `write`. The `--stale` command refreshes every user's prospects once
their `checked_at` passes 20 h.

## What the user sees

- **`/matches`, `When` pane.** The verdict word stays. Under it, the goal's
  headline signal when there is one: "Hiring: postdoc in computational
  neuroscience, posted Nov 20, closes Jan 15" with the link; "Taking students
  for 2027: 'email me with your CV and a paragraph on what you want to
  do'"; "Preprint on Nov 28 in your corner: <title>". Below, the other two
  reasons as today. A "Look again" link re-runs `deep_signals` for that one
  person through a Next route that spawns `prospect.py <user> --only
  <author_id> --force`; the pane polls `signals` the way `/matches` now polls
  for paths.
- **`/prospects`.** Cards gain the headline line in the same place. The
  group header for `job` reads "Hiring now" instead of "Approach now" when
  every reason in the card is a hiring kind; otherwise unchanged.
- **Automations.** The `opening` trigger already exists. `grant` becomes a
  trigger too for `job` and `supervisor`: "when new funding is announced".

## Decisions made here

- Plan by table, not by model. The goal has three values; a model picking
  queries buys nothing and costs seconds.
- Snippet-only evidence from social domains is written with `inferred =
  true` and the snippet quoted in `detail`. Marked, not dropped: a
  "we're hiring a postdoc" post is the best job signal that exists and is
  often only there.
- No new tables. Everything is a `signals` row; new kinds are added to the
  rules file.
- Search engine is DuckDuckGo HTML, as in research. If it blocks the Mac's
  address during the demo, the fallback is to run the searches from the
  desktop through the same SSH tunnel the grid uses; the plan does not change.
- Twenty hours stale window stays. "Look again" is the override.
- Free structured APIs (NIH, NSF, arXiv, GitHub) are called without keys.
  NIH and NSF cover US matches only; Canadian and European funding comes
  through search. Said plainly on the signal: `detail` names the funder.

## Milestones

| | builds | done when |
|---|---|---|
| G1 | `goal_plans.py` with the `job` plan; `deep_signals`; `HiringRead`; rate gate on `web_search`; new kinds in rules and labels | For the test user with `goal_type = job`, at least three of ten matches have an `opening` or `grant` row with a date and a link, the run for ten ends under 60 s, spend under $0.50 |
| G2 | `supervisor` and `collaboration` plans and schemas; arXiv and GitHub fetches | Switching the test user's goal changes which rows appear; a supervisor run yields a `student_note` from a lab that has one |
| G3 | Headline line on `/matches` and `/prospects`; "Look again" route and polling; `grant` trigger | A press of "Look again" refreshes one card within 30 s without touching the others |

Cut order if behind: G3's "Look again" (the `--stale` command covers it),
then G2's GitHub fetch.

## Left to the builder

- Keyword filter lists per goal and the 8k character budget split between
  pages and snippets.
- The institution domain: take it from the homepage URL when there is one,
  else from OpenAlex's institution record (`homepage_url` on
  `/institutions/<id>`), one request, cached per institution.
- NIH organisation names rarely match OpenAlex display names; query by PI
  last name and first initial and filter by organisation city.
- How `/matches` chooses the headline: highest weight among the goal's kinds,
  newest on ties, the same ordering the verdict uses for reasons.
- Tests: fake each fetch in `test_prospect.py` with one page per kind (a
  hiring page, a declining student note, a workshop announcement) and assert
  the rows, the weights and that an unrelated goal produces none of them.

## As built, 2026-12-06 (first real runs)

G1 and G2 are built in `pipeline/goal_plans.py` (plans, fetches, reader
schemas) and `pipeline/prospect.py` (`deep_signals`, `action_for`,
`arm_watch`); G3's headline is the `prospects.action` column, rendered by
`Action` on `/prospects` cards and the `When` pane on `/matches`. The
`--goal` and `--only` flags on `prospect.py` are the backtest controls.
`pipeline/audit_signals.py <user>` prints every signal with its evidence.

What the real runs taught, now in the code:

- **Dates decide whether evidence is a signal.** The first job run read a
  2019 tweet ("looking to recruit a postdoc") and a March 2021 LinkedIn post
  ("advertising for two postdocs") as current openings. Both carry their date
  in the URL: x.com status ids and LinkedIn activity ids are snowflakes
  (`date_hint`). Evidence older than 540 days is skipped, undated evidence is
  written as inferred. The August 2026 postdoc vacancy survived; the two old
  ones did not.
- **Paper counts are not approachability.** One prospect scored 35 from twenty
  Zenodo code deposits in a quarter. New works are now papers and preprints
  only, newest three, and the verdict caps each kind's total
  (`caps` in `signal-rules.json`: new_paper 4, moved 2).
- **The atlas's "inactive" lies about a web find.** A person just added to
  `researchers` has no papers loaded, so the graph function says "no paper in
  three years" beside thirteen OpenAlex works. Dropped whenever new works exist.
- **Common names need an organisation check.** NIH and NSF returned a
  different Jenny Yang; funder hits now require a word in common between the
  award's organisation and the person's institution.
- **DuckDuckGo answers short queries only.** Long OR and `site:` chains and
  quoted hyphenated names return nothing; `site:linkedin.com` returns
  nothing, yet LinkedIn posts come back for plain queries. Three plain
  queries per person, one per second.
- **arXiv's API did not answer** (15 s, no response) during the build;
  OpenAlex's 90-day works cover preprints, so arXiv is off until it does.
- **Timing.** Eight prospects: 55 s wall clock on a struggling Nano database,
  most of it PostgREST waits; the network plan itself is 2 to 3 s per person
  and the read 4 to 7 s on Sonnet. Spend per run under $0.10.

Still open: the `--stale` refresh has no scheduler, so "you hear within a day"
holds only while someone runs it; the Supabase Nano instance stalls under any
bulk load and took the pipeline down twice tonight.

## Search lanes, 2026-12-06 (second night)

Marc: "keep search engine, do the dual ssh, and use multiple browsers." Built
in `goal_plans.py` as lanes: engine by origin, each gated to one query per
second, the query goes to whichever lane is free soonest, and a lane that
answers a block page is retired for the run.

| lane | what it is | state tonight |
|---|---|---|
| Chrome, local | `search_browser.cjs`: one headless Chrome, four tabs, Bing, DuckDuckGo, Brave | Bing answers the first word only, DuckDuckGo its anomaly page, Brave rate-limits: this address is flagged by all of them after the evening's runs |
| HTTP, local | plain requests, same three engines | the same, plus Bing serves a decoy page to scripted clients |
| HTTP, desktop over SSH SOCKS | `ssh -N -D` through the grid host | works, but the desktop shares this machine's public address, so it adds nothing against address-based limits; worth keeping for when it is on another network |
| Modal, HTTP and headless Chromium | `backend/search/modal_search.py`, a new address per container | DuckDuckGo and Brave block datacenter addresses; Bing serves the decoy even to Chromium there; opt-in via `SEARCH_MODAL_LANES` |
| Exa through OpenRouter | the web plugin the research step used, one model call per person returning pages with the quoted sentence and date | the only lane returning real results tonight: about 6 s and $0.02 per person |

So the running order is: engine lanes first, Exa when they return fewer than
two hits about the person. On the job account's new ten that found Blake
Richards' postdoc post (Oct 30 2026), Rafał Bogacz's neuromorphic postdoc
(Oct 23 2026) and NIH funding starting March 2026 at Kolachalama's lab, in
34 s for the ten. The engines come back on their own when the address clears;
nothing needs changing for that.
