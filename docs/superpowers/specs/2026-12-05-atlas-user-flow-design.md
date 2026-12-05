# Atlas user flow: design

What a logged-in Prospect user does, end to end: claim who they are, see their
corner of the research graph, open any researcher, and find the most probable
path to someone they want to reach. Built on the crawl already loaded into
Supabase and the frontend already in `frontend/`.

## Intent

The crawler spec (`docs/specs/openalex-crawler-p1.md`) deliberately stops at raw
files plus weighted links with a per-pair probability. The frontend is the thing
P1 defers: path search over that graph, for a person who wants an introduction to
a researcher. Everything after login serves that one job.

Deadline: Sunday Dec 6, 2026, 5:00 pm ET. Milestones are ordered so the demo
works after the first three.

## Open questions for Marc

Two things only you can settle. The document assumes the first option of each
until you say otherwise.

1. **Where does the demo run?** Assumed: a Vercel deployment of `frontend/`,
   with the two `NEXT_PUBLIC_*` variables set in the project and the deployment
   URL added to Supabase's redirect allowlist. If it is `npm run dev` on a
   laptop instead, M1 loses its deploy step and nothing else changes.
2. **Sign-up without email confirmation?** The project currently has "Confirm
   email" on, and Supabase's built-in mailer sends about two emails an hour, so
   accounts created during the demo would mostly never activate. Assumed: you
   turn "Confirm email" off in the dashboard (Authentication, Sign In /
   Providers, Email) before M1 is tested. Then sign-up returns a session and
   goes straight to `/welcome`. If you would rather keep confirmation, set the
   Site URL to the deployment and pre-create the demo accounts; the spec's
   acceptance for M1 then applies to log-in only.

## Goals, non-goals, anti-goals

Goals

- A new user is inside the graph within one screen of logging in.
- Any researcher in the atlas has a readable profile page built from the card
  fields the crawler already computes.
- From any profile, one click shows the path from the user to that person, hop
  by hop, with the papers that prove each hop and a probability for the whole
  route.
- Returning users see what they saved last time.

Non-goals

- No messaging, email drafting or outreach tracking.
- No photo-to-figure classification. The prompt in `personalities.js` stays
  unused; the user picks a figure by hand.
- No server-side rendering of user data. Everything user-specific is fetched in
  the browser with the anon key under row-level security.
- No search for people who were never expanded by the crawler (the ~264k names
  that only appear as the far end of an edge). They still appear as graph
  neighbours, open as a stub profile, and can be path endpoints.
- No notifications, talk calendar or openings feed. The signals already in the
  card carry that.

Anti-goals

- Showing an inferred value as if it were a fact. Role, students and group size
  are guesses from co-authorship and are labelled as such wherever they appear.
- A path with no evidence. Every hop shows at least one joint paper, or the
  shared department it was found through. Edges that were only inferred from
  co-authorship (all `same_lab` edges today) never form a hop on their own.
- Guessing anything about a person from their name or face. Figure choice is the
  user's own; researcher figures are assigned by hash, not by trait.

## Constraints

- Stack is fixed by what exists: Next.js 16 app router, React 19, plain
  JavaScript (no TypeScript), `@supabase/supabase-js` browser client, three.js,
  Chillax and Synonym typefaces, the dither field and glass dock. Follow
  `.agents/skills/frontend-motion-design/SKILL.md` for any new page.
- Data in Supabase project `prospect` as of 2026-12-05:

  | Table | Rows | Notes |
  |---|---|---|
  | `researchers` | 2,666 | depth 0: 8, depth 1: 1,417, depth 2: 1,241. One `as_of` date (2026-12-05) |
  | `papers` | 345,048 | `author_ids text[]` with a GIN index; `authorships jsonb` |
  | `researcher_edges` | 551,006 | coauthor 469,081, same_department 46,228, same_lab 35,697 |

  Column `a` of an edge is always an expanded researcher. Column `b` may be
  unexpanded; the edge carries `b_name` and `b_institution` for it. The graph
  has 267,022 distinct people. From the seed Nima Maftoon, 258 people are one
  hop away and 9,299 two hops away over coauthor and department edges. The
  median expanded researcher has 86 edges, the 90th percentile 446, the
  largest 26,137.
- `probability`, `supervisor_id` and `evidence_paper_ids` are set on coauthor
  edges only, and only on 315k of the 469k coauthor edges. The 154k without a
  probability are almost all links to unexpanded people (1,385 have an expanded
  `b`). Every `same_lab` edge has `source = inferred`. Every `same_department`
  edge has `source = openalex_affiliation_search` and a `department` name.
- The current load was made with `upload_supabase.py --slim`: every row in
  `papers` has `authorships = []`, `topics = []` and `abstract = null`. Present
  and usable: `title`, `year`, `publication_date`, `venue` (338k rows),
  `primary_topic` (340k rows), `doi`, `cited_by_count`, `author_ids`. Query
  `author_ids` with the contains operator (`cs.{id}` in PostgREST,
  `@>` in SQL) so the GIN index is used; `= any(author_ids)` scans the table
  and takes seconds. The most prolific researcher has 6,031 papers, above
  PostgREST's 1,000-row cap, so paper lists page with `Range` headers.
- Statement timeouts: 3 s for the `anon` role, 8 s for `authenticated`. Path
  search is only ever called by a logged-in user.
- No `auth.users` exist yet. Email sign-up requires confirmation before a session
  exists (see `login-form.js`).
- Supabase free tier. Avoid anything that scans `papers` without the GIN index.
- Secrets stay in `frontend/.env.local` (public URL and anon key only). The
  service key never reaches the frontend.

## Approaches considered

### Where path search runs

1. **Postgres function, called over PostgREST.** One `find_path` function does a
   hop-limited shortest-path search in the database and returns the chain. One
   round trip, no new infrastructure, works from any client.
2. **Client-side search.** Fetch a researcher's edges, expand hop by hop from the
   browser. Simple to write but a three-hop search from a hub is hundreds of
   requests and seconds of latency, and the whole algorithm lives in the UI.
3. **Next.js route handler with the graph in memory.** Fast once warm, but
   551k edges have to be loaded per cold start on Vercel, and it needs the
   service key on the server.

Picked: 1. It is the only option that is both one request and safe to deploy
with the keys we have.

### How the atlas is drawn

1. **Radial SVG layout, hand-rolled.** The user in the centre, first-hop
   neighbours on a ring, second hop on an outer ring, positioned by angle and
   drawn with plain SVG and CSS transforms. No dependency. Caps naturally at
   about sixty nodes.
2. **`force-graph` on canvas**, as the crawler's live page does. Handles
   thousands of nodes but adds a dependency, fights the page scroll, and makes
   the figure thumbnails harder to place.
3. **three.js 3D graph.** Fits the brand but is the most work and the hardest to
   make legible.

Picked: 1. The atlas page shows one person's neighbourhood, not the whole
graph, so sixty nodes is enough and the orbit motif matches the brand globe.

### How pages know who is logged in

1. **Client-side only.** A `useSession` hook wraps `supabase.auth`; pages that
   need a user redirect to `/login` when there is none. Data is fetched in the
   browser.
2. **`@supabase/ssr` plus middleware.** Server-rendered user pages and a real
   redirect before paint. Adds a dependency and a cookie bridge.

Picked: 1, as the existing comment in `supabase.js` already intends. Switch to
2 only if a server route is needed later.

## The flow

```
/login ──success──> /atlas ──no profile row──> /welcome ──save──> /atlas
                      │
                      ├─ search ──> /r/[authorId] ──"Find my path"──> /r/[authorId]/path
                      │                 │
                      │                 └─ paper ──> /p/[paperId]
                      └─ saved list ──> /r/[authorId] or /r/[authorId]/path
```

The public landing page at `/` is unchanged except for the dock.

### Dock (every page)

Logged out: `Features · GitHub · Log in` as today. Logged in: `Atlas · Figures ·
<figure thumbnail> · Log out`. The thumbnail is the user's figure PNG from
`/miis/<id>.png` at 28px and links to `/welcome` for editing. Log out calls
`supabase.auth.signOut()` and goes to `/`.

### `/welcome`: claim yourself (first login only)

One card in the same `login-card` style. Fields, top to bottom:

1. **Your name.** Text input, prefilled from the email's local part.
2. **Are you in the atlas?** A search box ("Search your name") that queries
   `researchers` by `name ilike %term%`, limit 8, showing name and institution.
   Picking a row sets `author_id` and reveals nothing more.
3. **If not:** a second search box, "Who do you work with most?", same query,
   required. This becomes `anchor_author_id`. Helper text: "Pick your supervisor
   or the professor you publish with. Paths start from them."
4. **Pick your figure.** The ten PNGs from `public/miis/` in a grid, one
   selected. Default `newcomer`.
5. **Continue** writes the `profiles` row and goes to `/atlas`.

Rules

- The page redirects to `/atlas` if a `profiles` row already exists, unless
  opened with `?edit=1`, in which case it loads the row for editing.
- Either `author_id` or `anchor_author_id` must be set. The button is disabled
  until one is.
- Text sketch:

```
┌────────────────────────────────────────┐
│ Welcome to Prospect                    │
│ Tell the atlas who you are.            │
│                                        │
│ Your name   [ Marc Da Silva        ]   │
│                                        │
│ Are you in the atlas?                  │
│ [ Search your name              🔍 ]   │
│   ○ Marc Da Silva · Waterloo           │
│                                        │
│ Who do you work with most?             │
│ [ Nima Maftoon · Waterloo        ✕ ]   │
│                                        │
│ Pick your figure                       │
│ (●)(○)(○)(○)(○)(○)(○)(○)(○)(○)          │
│                                        │
│                      [ Continue → ]    │
└────────────────────────────────────────┘
```

### `/atlas`: your atlas

Three regions, stacked on narrow screens.

1. **Search** at the top: "Who do you want to reach?" Same `researchers`
   `ilike` query, results as a dropdown of name and institution. Enter or click
   goes to `/r/[authorId]`.
2. **The orbit** in the middle: the user's figure in the centre, labelled with
   their name. First ring: the top 12 neighbours of the user's source node by
   `probability desc`, coauthor edges only. Second ring: for each of the first
   six ring-one nodes, their top 4 neighbours not already placed, up to 24.
   Each node is a figure PNG at 40px (ring one) or 28px (ring two) with the name
   under it; edges are thin lines whose opacity scales with probability. Hover
   lifts the node and shows institution and joint papers. Click goes to
   `/r/[authorId]`. Unexpanded neighbours (no `researchers` row) are drawn with
   a dashed outline and open the stub profile described below.
3. **Saved** below: two short lists, "People" and "Paths", newest first, from the
   `saved` table. Empty state: "Open a researcher and save them to see them
   here."

The source node is `profiles.author_id` when set, else
`profiles.anchor_author_id`. When the user is anchored, the centre shows the
user's figure with the anchor as a highlighted ring-one node and the label
"via <anchor name>".

Motion: one signature moment, the rings easing out from the centre on first
paint (transform and opacity only, 400 ms, staggered by ring). Honour
`prefers-reduced-motion`.

### `/r/[authorId]`: researcher profile

One query to `researchers` by primary key. Layout, top to bottom:

- **Masthead**: figure PNG, name, current institution, department if present,
  and the role line: `role` when known, else `role_inferred` prefixed with
  "Likely" and marked `inferred`. Buttons: **Find my path** (to
  `/r/[id]/path`) and **Save** (toggles a `saved` row of kind `researcher`).
- **Career line**: "First paper {first_paper_year} · {papers} papers
  ({papers_last_2y} in the last 2 years) · about {coauthors_per_paper}
  co-authors per paper". Past institutions with year ranges from
  `past_institutions`.
- **Topics and venues**: `topics` and `venues` as plain chips.
- **Signals**: four cells, students / openings / group size / upcoming talk.
  Values `unknown` and `none` render as a dash. Each cell that came from an
  inferred source carries a small `inferred` tag with a title attribute
  explaining the rule (from the crawler spec's field table).
- **Recent papers**: `recent_papers` (3 to 5), each a link to `/p/[paperId]`.
  Below it a "Show all papers" button that loads from `papers` where
  `author_ids @> {id}` ordered by year desc, 25 at a time.
- **Collaborators**: top 10 coauthor edges by probability, each row: figure,
  name, institution, joint papers, last joint year, and "supervised" when
  `supervisor_id` is set. Every row links to `/r/[id]`; unexpanded people get
  the stub profile.
- **Stub profile** (no `researchers` row): read one edge where `b = id` for
  `b_name` and `b_institution`. Render the masthead with those, the line "Not
  yet expanded by the crawler. Paths to them still work.", the **Find my path**
  and **Save** buttons, and the collaborators list built from the edges where
  `b = id` (these are the expanded people who link to them). Nothing else.
  If no edge exists either, show "Nobody by that id in the atlas."
- **Figure**: deterministic. `PERSONALITIES[hash(author_id) % 10]` where `hash`
  is a simple string hash (sum of char codes is enough). The same function is
  used everywhere a researcher is drawn so a person always has the same figure.

### `/r/[authorId]/path`: the path

Calls `find_path(source, target)` up to three times (see Path search below),
excluding the intermediate nodes of each found path from the next call, and
shows the results as tabs: "Most likely", "Alternative 1", "Alternative 2".
Fewer tabs when fewer paths exist.

Each path renders as a vertical chain:

```
 (you) Marc Da Silva
   │  co-authored 3 papers, last in 2025 · 0.74
   │  "Title of the latest joint paper" (2025) · 2 more
 (●) Nima Maftoon · Waterloo · supervisor
   │  same lab (lab page) · 0.50
 (●) Jane Doe · Waterloo
   │  co-authored 1 paper, 2021 · 0.19
 (●) Target Person · MIT

 Overall chance: 7%          [ Save this path ]
```

Rules

- Hop label by edge type: coauthor shows joint paper count and last year;
  `same_department` shows "same department: {department}". No other type can
  appear (see Path search).
- Evidence: coauthor hops list up to 5 `evidence_paper_ids` resolved against
  `papers` in one `in` query for the whole path. Coauthor edges without
  `evidence_paper_ids` (the ones with no probability) fall back to the most
  recent paper whose `author_ids` contains both ids. Department hops show the
  department name as their evidence.
- Paths whose endpoint is an unexpanded person render their name and
  institution from the edge, same as the stub profile.
- Overall chance is the product of hop probabilities, shown as a whole-number
  percent. Under 1% shows "under 1%".
- When no path exists within 4 hops: "No route found within four steps. Try
  someone closer to your field." and a link back.
- When the source and target are the same person: "That's you."
- Save stores kind `path` with the target's id and name. Re-opening recomputes;
  paths are not stored.

### `/p/[paperId]`: paper

One query to `papers`, then one to `researchers` with `author_id in (...)` for
the ids in `author_ids`. Title, year, venue, primary topic, DOI link, citation
count, and the author list in `author_ids` order. Expanded authors show name,
institution and figure and link to their profile; the rest show as their
OpenAlex id linking to the stub profile. The slim load has no `authorships` or
`abstract`, so there are no per-author institutions or abstract text until a
full upload replaces it; the page reads those columns if present and hides the
sections if not. This is the page the landing copy calls "map the co-authors".

### `/login`

On success push to `/atlas` instead of `/`. With email confirmation off (see
Open questions), `signUp` returns a session too, so both modes push to
`/atlas` and the "check your email" message goes away.

## Data model additions

New file `supabase_users.sql` at the repo root beside `supabase_schema.sql`,
applied once through the Supabase SQL editor or `psql`.

```sql
create table if not exists profiles (
  user_id          uuid primary key references auth.users on delete cascade,
  display_name     text not null,
  author_id        text references researchers,   -- set when the user is in the atlas
  anchor_author_id text references researchers,   -- set when they are not; paths start here
  figure           text not null default 'newcomer',
  created_at       timestamptz not null default now(),
  check (author_id is not null or anchor_author_id is not null)
);

create table if not exists saved (
  user_id    uuid not null references auth.users on delete cascade,
  kind       text not null check (kind in ('researcher', 'path')),
  author_id  text not null,   -- the researcher, or the target of the path; may be unexpanded
  label      text not null,   -- name shown in the saved list, so unexpanded people need no lookup
  created_at timestamptz not null default now(),
  primary key (user_id, kind, author_id)
);

alter table profiles enable row level security;
alter table saved enable row level security;
create policy "own profile" on profiles for all using (auth.uid() = user_id) with check (auth.uid() = user_id);
create policy "own saved"   on saved    for all using (auth.uid() = user_id) with check (auth.uid() = user_id);

-- Edge lookups from either end; the primary key already covers a.
create index if not exists researcher_edges_b_prob_idx on researcher_edges (b, probability desc);
create index if not exists researcher_edges_a_prob_idx on researcher_edges (a, probability desc);
```

`figure` must be one of the ten ids in `personalities.js`. The frontend
enforces it; the database does not need to.

## Path search

`find_path` is a plpgsql function in `supabase_users.sql`, callable by anyone
(the graph is public) through `supabase.rpc('find_path', {...})`.

Signature:

```sql
find_path(source text, target text, max_hops int default 4, exclude text[] default '{}')
returns table (
  step int, author_id text, name text, institution text,
  via_type text, joint_papers int, last_joint_year int, supervisor_id text,
  source text, probability numeric, evidence_paper_ids text[]
)
```

Row `step 0` is the source with the `via_*` columns null; row `step n` is the
node reached at hop n together with the edge that reached it.

Which edges take part:

- `coauthor` edges, always.
- `same_department` edges, only for a pair that has no coauthor edge. The
  department name is the hop's evidence.
- `same_lab` edges, never. Every one of them is inferred from co-authorship, so
  the coauthor edge between the same pair already carries the real evidence,
  and a fixed lab probability would outrank it without adding information.
  Revisit when the crawler has lab pages as sources.

Hop probability, defined once in a SQL helper so the UI and the search agree:

| Edge type | Probability |
|---|---|
| `coauthor` with `probability` | `probability` |
| `coauthor` without | `0.05 + 0.85 * (1 - exp(-0.14 * joint_papers))`, the crawler spec's formula with a weight of 0.2 per joint paper (six authors, no decay). One paper gives 0.16, three give 0.34 |
| `same_department` | 0.15 |

Algorithm: layered relaxation, which is Bellman-Ford capped at `max_hops`
rounds, stopping at the first round that reaches the target. This returns the
path with the fewest hops, and among paths of that length the one with the
highest product of probabilities. Cost is `-ln(p)` so the product becomes a sum.

```
best := {source: cost 0, prev null, hops 0}
for hop in 1..max_hops:
  frontier := nodes in best with hops = hop - 1
  for each edge touching a frontier node f, reaching node n not in exclude:
    candidate cost := best[f].cost - ln(hop_probability(edge))
    if n not in best or candidate < best[n].cost:
      best[n] := {candidate, prev f, edge, hops hop}
  if target in best: stop
walk prev from target back to source and return the rows in order
```

Implementation notes for the builder

- Use a temp table for `best` with a primary key on node, and
  `insert ... on conflict do update ... where excluded.cost < best.cost`.
- Join edges from both ends with two indexed `union all` branches, never
  `on (e.a = f.node or e.b = f.node)`, which defeats the indexes.
- Only `a`-side nodes have outgoing edges, so only the 2,666 expanded
  researchers ever expand; leaves are reached but never expanded. The real cost
  is hubs: one researcher has 26,137 edges, and two hops from a seed already
  reach 9,299 people.
- Fan-out cap, built in from the start: when expanding a frontier node, take
  only its top `fanout` edges by hop probability (default 200, a function
  argument) using a lateral subquery on the `(a, probability desc)` and
  `(b, probability desc)` indexes. This bounds a round at `frontier × 200` rows
  regardless of hubs. The target is always allowed through even when it is
  outside the top 200, so a direct edge is never missed.
- Acceptance: the call returns in under 2 seconds for any pair of depth-0 seeds
  and under 4 seconds for any pair in the table, well inside the 8 s timeout
  for logged-in users. If it does not, lower `fanout` first, then skip edges
  with `hop_probability < 0.1` on rounds before the last. Both knobs are
  documented in the function.
- `exclude` lets the UI ask for alternatives: pass the intermediate nodes of the
  paths already shown.

Known ceiling, to be written as a comment in the function: a node improved in
round n is not re-expanded in round n, so a strictly better path through a
node first reached one round earlier can be missed. Fewest-hops-first makes this
rare and the demo does not need exact optimality.

## Shared frontend pieces

- `app/use-session.js`: `useSession()` returns `{ session, profile, loading }`,
  subscribing to `supabase.auth.onAuthStateChange` and loading the `profiles`
  row once per session. Pages that need a user call it and redirect to `/login`
  (no session) or `/welcome` (no profile) in an effect.
- `app/atlas-data.js`: the handful of query helpers, one function per query
  named in this document (`searchResearchers`, `getResearcher`, `getNeighbours`,
  `getPapersFor`, `getPaper`, `findPath`, `toggleSaved`, `listSaved`). No
  caching layer; React state is enough.
- `app/figure.js`: `figureFor(authorId)` and a `<Figure id size />` component
  that renders the PNG with `alt=""` and `aria-hidden`.
- All new pages are client components under `"use client"`, wrapped in
  `<Suspense>` where `useSearchParams` is used, following `mii/page.js`.
- Styles go in `globals.css` using the existing tokens (`--paper`, `--ink`,
  `--muted`, `--line`, `--orange`, `--display`, `--body`). Orange stays the only
  accent and is used for the selected figure, the current path tab and the
  "Find my path" button.

## Milestones

Each milestone is shippable on its own; stop after M3 if time runs out.

| # | Delivers | Acceptance |
|---|---|---|
| M1 | `supabase_users.sql` applied; "Confirm email" off; `useSession`; `/welcome`; dock state; login redirects to `/atlas`; Vercel deployment with env vars and redirect allowlist | On the deployment, a brand-new account lands on `/welcome`, saves a profile, reloads and lands on `/atlas` (an empty page is fine) |
| M2 | `/r/[authorId]` including the stub mode, `/p/[paperId]`, search on `/atlas`, Save | Searching "Maftoon" opens a profile with career line, signals labelled inferred, recent papers and collaborators; a collaborator with no profile opens the stub; a paper page lists its authors with names for expanded ones |
| M3 | `find_path`, `/r/[authorId]/path`, saved paths | From a profile anchored on Nima Maftoon, the path to any depth-2 researcher renders with evidence papers and an overall percentage in under 4 seconds; two alternatives appear when they exist; no `same_lab` hop ever appears |
| M4 | The orbit on `/atlas` | Up to 36 nodes with figures and weighted edges, entry animation, reduced-motion fallback, usable at 390px wide |
| M5 | Rewind slider on the profile | An as-of date recomputes papers, papers in last 2 years, topics (from `primary_topic`), venues and recent papers client-side from `papers`, paging in 1,000s, using the same rules as `build_profiles.py`; institutions, role and signals stay fixed and say "as of today" |

## Testing

- One SQL smoke check appended to `supabase_users.sql` as a comment: the
  `find_path` call between two depth-0 seeds and the expected hop count.
- One browser check per milestone, run by hand against `npm run dev` and
  recorded in the PR body. Playwright is already in `.context/browser-test` for
  screenshots; no test suite is added.
- No unit tests for the UI. The path function is the only logic worth a check
  and it gets the SQL smoke check above.

## Left to the builder

- Exact copy, spacing and type scale, within the tokens above and the motion
  skill.
- Dropdown behaviour for the search boxes (debounce interval, keyboard
  navigation), as long as results are reachable by keyboard.
- Pagination style for "Show all papers".
- Whether the orbit uses SVG lines or CSS-positioned divs; either is fine.
- The string hash for figures, as long as it is stable and spreads the ten
  figures roughly evenly.

## Calls made in this document

- Anchor is required when the user is not in the atlas, instead of a virtual
  "same institution" edge. One real person is a more honest starting point and
  needs no new edge type.
- Department hops are a constant 0.15 and lab edges are left out of path search
  entirely, because today every lab edge is inferred from the same papers as a
  coauthor edge. Tune in one place.
- Coauthor edges with no stored probability get one from joint paper count
  alone, using the spec's curve with an assumed weight per paper. This keeps
  links to unexpanded people reachable without pretending to know the author
  counts.
- Unexpanded people get a stub profile rather than being dead ends, because the
  person a user wants to reach is often outside the crawl's three hops.
- Saved rows carry the display name so the saved list never has to resolve an
  unexpanded person.
- Paths are recomputed on open, not stored. The graph changes with every crawl
  upload and a stale stored path would contradict the live profile.
- Researcher figures come from a hash of the id, never from any trait.
- Saved items are a flat table keyed by kind and researcher id. Folders, notes
  and ordering wait for a request.
- Client-side session handling only, consistent with the existing client.
