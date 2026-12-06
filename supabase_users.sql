-- Prospect users, saved items and path search. Applied after supabase_schema.sql; safe to re-apply.
-- Design: docs/superpowers/specs/2026-12-05-atlas-user-flow-design.md ("Data model additions", "Path search").
--
-- find_path reads path_edges, NEVER researcher_edges. path_edges is a derived copy and goes stale
-- on every load: after each upload_supabase.py run, call `select refresh_path_edges();` with the
-- service key (about 75 s; give it its own statement_timeout), then, once that has committed,
-- `vacuum analyze path_edges;` outside a transaction. Without the refresh, paths silently ignore
-- the new edges; without the vacuum, searches fall back to heap reads until autovacuum catches up.

create table if not exists profiles (
  user_id          uuid primary key references auth.users on delete cascade,
  display_name     text not null,
  author_id        text references researchers,   -- set when the user is in the atlas
  anchor_author_id text references researchers,   -- set when they are not; paths start here
  figure           text not null default 'newcomer',
  created_at       timestamptz not null default now(),
  check (author_id is not null or anchor_author_id is not null)
);
-- /welcome no longer asks whether the user is in the atlas or who they work with: a profile may hold NEITHER id
-- until the candidate step matches an author by chance, so the original check has to go. Run once on existing DBs.
alter table profiles drop constraint if exists profiles_check;
alter table profiles add column if not exists email text;
-- Self-reported at /welcome: where they work, their stage, where they are, and interests in their own words.
alter table profiles add column if not exists institution text, add column if not exists department text,
  add column if not exists career_stage text, add column if not exists city text, add column if not exists interests text;

-- Runs: one row per pass through the product per user, versioned by name (marc-da-silva-v2). The frontend's
-- app/runs.js owns the checkpoint vocabulary; `state` is whatever the checkpoints merged in. Safe to re-apply.
create table if not exists runs (
  id         uuid primary key default gen_random_uuid(),
  user_id    uuid not null references auth.users on delete cascade,
  version    int  not null,
  label      text not null,
  checkpoint text not null default 'welcome',
  route      text not null default '/welcome',
  state      jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  resumed_at timestamptz not null default now(),   -- the run with the latest resumed_at is the current one
  unique (user_id, version)
);
alter table runs enable row level security;
drop policy if exists "own runs" on runs;
create policy "own runs" on runs for all using (auth.uid() = user_id) with check (auth.uid() = user_id);
-- Answers from the /welcome figure's three questions ({field, reach, goal}); written as the user types, read nowhere yet.
alter table profiles add column if not exists onboarding jsonb;
-- The candidate profile built at /welcome from uploads, links and OpenAlex (see frontend/app/api/candidate/route.js).
alter table profiles add column if not exists candidate jsonb;

create table if not exists saved (
  user_id    uuid not null references auth.users on delete cascade,
  kind       text not null check (kind in ('researcher', 'path')),
  author_id  text not null,   -- the researcher, or the target of the path; may be unexpanded
  label      text not null,   -- name shown in the saved list, so unexpanded people need no lookup
  created_at timestamptz not null default now(),
  primary key (user_id, kind, author_id)
);

/**
 * Output of pipeline/graph.py: the ranked researchers found on the web for one user, each a
 * `researchers`-shaped object in `profile` (same column names, unknowns null, signal vocabulary
 * students yes/no/unknown, openings text/'unknown', upcoming_talk text/'none'). A run REPLACES the
 * user's rows, so rank is dense from 1. These people are NOT in `researchers` yet; the later
 * network-integration step reads from here.
 */
create table if not exists candidates (
  user_id     uuid not null references auth.users on delete cascade,
  rank        int  not null,
  name        text not null,
  score       numeric,          -- cosine against the user's text under the embedding in use
  profile     jsonb not null,
  source_urls text[] not null default '{}',
  run_at      timestamptz not null default now(),
  primary key (user_id, rank)
);

alter table profiles enable row level security;
alter table saved enable row level security;
alter table candidates enable row level security;
drop policy if exists "own profile" on profiles;
drop policy if exists "own saved" on saved;
drop policy if exists "own candidates" on candidates;
create policy "own profile" on profiles for all using (auth.uid() = user_id) with check (auth.uid() = user_id);
create policy "own saved"   on saved    for all using (auth.uid() = user_id) with check (auth.uid() = user_id);
-- Read-only for the user; ONLY the pipeline's service key writes.
create policy "own candidates" on candidates for select using (auth.uid() = user_id);

-- Edge lookups from either end; the primary key already covers a.
create index if not exists researcher_edges_b_prob_idx on researcher_edges (b, probability desc);
create index if not exists researcher_edges_a_prob_idx on researcher_edges (a, probability desc);

/**
 * Probability that one hop is a real working link. The ONE definition shared by find_path and the
 * UI — change it here and both agree. same_lab returns null because path search never uses it.
 */
-- The 3-argument version is replaced below; dropping it keeps calls unambiguous.
drop function if exists hop_probability(text, numeric, int);
create or replace function hop_probability(type text, probability numeric, joint_papers int, last_joint_year int default null)
returns numeric
language sql stable parallel safe
as $$
  select case
    -- Repeated recent work is a live working tie: the ask is a formality (Marc, 2026-12-05). Needs 2+ joint
    -- papers, the latest inside five years, on author lists of at most 50 (probability is null only for
    -- pairs met solely on >50-author papers, the crawler's large_paper edges).
    when type = 'coauthor' and joint_papers >= 2 and probability is not null
         and last_joint_year >= extract(year from current_date) - 5 then 1.0
    -- ONE recent joint paper: the crawler probability already shrinks with author-list size (1/(n-1)), so
    -- scale it rather than override it (live data: p10 / median / p90 of 0.19 / 0.28 / 0.47). A flat 1.0
    -- here let 4-hop chains of single big-paper ties beat a short real path.
    when type = 'coauthor' and probability is not null
         and last_joint_year >= extract(year from current_date) - 5 then least(0.9, 3 * probability)
    when type = 'coauthor' and probability is not null then probability
    -- Crawler formula at 0.2 per joint paper (six authors, no decay): one paper 0.16, three 0.34.
    when type = 'coauthor' then 0.05 + 0.85 * (1 - exp(-0.14 * coalesce(joint_papers, 1)))
    -- Same department, no joint paper: they see each other in the corridor, so the ask nearly always lands.
    when type = 'same_department' then 0.9
    -- A connector's soft hop: the candidate embeds next to this researcher but has no joint paper yet.
    when type = 'similar' then 0.10
    -- Seen together in the user's photo (faces/web.py): the stored probability IS the face match's cosine
    -- similarity, so a surer identification is a surer hop. 0.5 only for a row written without it.
    when type = 'photo' then coalesce(probability, 0.5)
    -- Likely took a required course from this professor (judges added by hand, 2026-12-05). The stored
    -- probability is the evidence: ~0.8 one confirmed instructor that term, 1/n for n sections, ~0.15 an
    -- adjacent year only. `source` holds the course, term and where it was found.
    when type = 'instructor' then coalesce(probability, 0.2)
  end
$$;

/**
 * The ONLY edges find_path may walk, with hop_probability precomputed into p: every coauthor edge,
 * same_department edges beside them (the search takes the better of the two), NEVER same_lab. It exists
 * so the search's working set (the two covering indexes, 55 MB against 189 MB for researcher_edges)
 * stays in the 224 MB of shared buffers; cold reads of researcher_edges pushed calls past the 8 s
 * `authenticated` timeout. Rebuilt by refresh_path_edges().
 */
create table if not exists path_edges (
  a                  text not null,
  b                  text not null,
  type               text not null,
  p                  numeric not null,
  joint_papers       int,
  last_joint_year    int,
  supervisor_id      text,
  source             text,
  evidence_paper_ids text[],
  b_name             text,
  b_institution      text
  -- Indexes are owned by refresh_path_edges(), which drops and rebuilds them around the load.
);

alter table path_edges enable row level security;
drop policy if exists "public read" on path_edges;
create policy "public read" on path_edges for select using (true);
revoke insert, update, delete, truncate on path_edges from anon, authenticated;

/** Rebuilds path_edges from researcher_edges. Service role ONLY — anon could otherwise empty it. */
create or replace function refresh_path_edges()
returns bigint
language plpgsql volatile security invoker
set search_path = public
as $$
declare
  n bigint;
begin
  -- Maintaining the indexes row by row ran past two minutes on this instance; building them after
  -- the load takes about 75 s in all and leaves them a quarter smaller.
  drop index if exists path_edges_a_p_idx;
  drop index if exists path_edges_b_p_idx;
  alter table path_edges drop constraint if exists path_edges_pkey;
  truncate path_edges;
  insert into path_edges (a, b, type, p, joint_papers, last_joint_year, supervisor_id, source,
                          evidence_paper_ids, b_name, b_institution)
  select e.a, e.b, e.type, hop_probability(e.type, e.probability, e.joint_papers, e.last_joint_year), e.joint_papers,
         e.last_joint_year, e.supervisor_id, e.source, e.evidence_paper_ids, e.b_name, e.b_institution
  from researcher_edges e
  -- A pair may carry BOTH a coauthor and a same_department row; find_path keeps the cheaper hop, so an
  -- old joint paper (p 0.2) never hides a shared corridor today (p 0.9).
  where e.type in ('coauthor', 'similar', 'same_department', 'instructor');
  get diagnostics n = row_count;
  alter table path_edges add primary key (a, b, type);
  -- INCLUDE makes the search index-only: the frontier never touches the heap once the visibility
  -- map is set, which is why a refresh must be followed by a vacuum.
  create index path_edges_a_p_idx on path_edges (a, p desc) include (b, type);
  create index path_edges_b_p_idx on path_edges (b, p desc) include (a, type);
  analyze path_edges;
  return n;
end;
$$;
revoke execute on function refresh_path_edges() from public, anon, authenticated;

-- find_path returns this row type rather than `returns table (...)`: PL/pgSQL refuses an OUT
-- column that shares a name with an argument, and the contract needs BOTH `source` the argument
-- and `source` the edge provenance column.
do $$
begin
  if not exists (select 1 from pg_type where typname = 'find_path_step' and typnamespace = 'public'::regnamespace) then
    create type public.find_path_step as (
      step int, author_id text, name text, institution text,
      via_type text, joint_papers int, last_joint_year int, supervisor_id text,
      source text, probability numeric, evidence_paper_ids text[]
    );
  end if;
end $$;

/**
 * Path from `source` to `target` with the lowest cost, cost being the summed -ln(hop_probability)
 * plus hop_penalty per hop; with look_further 0 only the first meeting layer is searched, which makes
 * it the fewest-hops path with the best product. Row step 0 is the source with the via_* columns null; row
 * step n is the node reached at hop n with the edge that reached it, and `probability` is that
 * edge's hop_probability (the same number the search used). No rows means no route within
 * max_hops. `exclude` drops nodes as intermediates so the UI can ask for alternatives.
 *
 * Edges come from path_edges: coauthor always; same_department ONLY for a pair with no coauthor
 * edge in either direction; same_lab NEVER (every one is inferred from the same papers as a
 * coauthor edge). The filter lives in refresh_path_edges(), not here.
 *
 * Layered relaxation run from BOTH ends: each round grows the side with the smaller frontier by one
 * layer, and the search stops at the first round where the two sides share a node. Each node is
 * frozen at the layer it is first reached and keeps its cheapest (-ln p summed) predecessor, so
 * every shared node sits on a fewest-hops path and the cheapest shared node gives the best one.
 * One-ended search at fanout 200 had to expand ~8,000 two-hop nodes for a three-hop seed pair
 * (1.5-3 s on this instance); meeting in the middle expands a few hundred.
 *
 * Knobs, in the order to reach for them if a call nears the 8 s `authenticated` timeout:
 *   1. `fanout` (argument, default 1000): a frontier node expands ONLY its top `fanout` edges by hop
 *      probability, so a round costs at most frontier x fanout rows however big the hubs are. The
 *      target's own layer is uncapped, so a direct edge into the target is never lost to the cap,
 *      and so is the last round, which keeps ONLY nodes the other side already holds.
 *   2. `early_floor` (constant below, default 0 = off): on rounds before the last, skip edges whose
 *      hop probability is below it. 0.1 is the documented setting.
 *
 * Known ceiling: before the last round, an edge outside a node's top `fanout` (other than one into
 * the target) is invisible, and the two sides cap different ends of the same edge, so the result
 * can be a longer or lower-probability path than the full graph holds, or none. The spec's
 * one-ended sketch also missed better paths through nodes improved but not re-expanded in the same
 * round; freezing nodes at first reach removes that case. The demo does not need exact optimality.
 */
create or replace function find_path(
  source text, target text, max_hops int default 4, exclude text[] default '{}', fanout int default 1000,
  look_further int default 0
)
returns setof find_path_step
language plpgsql volatile security invoker
set search_path = public, pg_temp
as $$
declare
  early_floor constant numeric := 0;
  -- Each extra ask costs this much on top of its -ln p: a hop at p = 0.7 is free of penalty in effect,
  -- so a four-hop chain of strong ties can beat a three-hop chain with one weak link. The path page
  -- still shows the plain product.
  hop_penalty constant float8 := 0.36;
  met int := 0;
  blocked text[];
  depth int[] := array[0, 0];   -- layers grown so far: [1] from the source, [2] from the target
  sd int;                        -- side grown this round: 0 = source, 1 = target
  is_last boolean;
  reached int;
  meet text;
  len int;
begin
  -- ONE scratch table per call; on commit drop clears it when the PostgREST request ends, and the
  -- drop covers a second call inside the same transaction.
  if to_regclass('pg_temp.fp_best') is not null then
    drop table pg_temp.fp_best;
  end if;
  create temp table fp_best (
    side   int  not null,
    node   text not null,
    cost   float8 not null,
    hops   int  not null,
    prev   text,            -- one layer closer to this side's endpoint
    e_a    text,            -- edge joining node and prev (path_edges primary key)
    e_b    text,
    e_type text,
    primary key (side, node)
  ) on commit drop;
  insert into fp_best values (0, source, 0, 0, null, null, null, null);
  insert into fp_best values (1, target, 0, 0, null, null, null, null);
  -- The endpoints are never "intermediates", so excluding them would make every search fail.
  -- A NULL in exclude would make every `<> all(blocked)` NULL and hide every edge.
  blocked := array(select x from unnest(exclude) x where x is not null except select source except select target);

  while source <> target and depth[1] + depth[2] < max_hops loop
    is_last := depth[1] + depth[2] + 1 = max_hops;
    -- The target's own layer goes first and uncapped: that is what lets the target through.
    if depth[2] = 0 then
      sd := 1;
    else
      select case when count(*) filter (where side = 1 and hops = depth[2])
                     < count(*) filter (where side = 0 and hops = depth[1]) then 1 else 0 end
      into sd from fp_best;
    end if;

    insert into fp_best (side, node, cost, hops, prev, e_a, e_b, e_type)
    select distinct on (x.node) sd, x.node, f.cost - ln(x.p::float8), f.hops + 1, f.node, x.e_a, x.e_b, x.e_type
    from fp_best f
    cross join lateral (
      select u.* from (
        -- a-side: read straight off (a, p desc), at most fanout index entries.
        (select e.b as node, e.a as e_a, e.b as e_b, e.type as e_type, e.p
         from path_edges e
         where e.a = f.node and (is_last or e.p >= early_floor) and e.b <> all(blocked)
           and (e.b not like 'judge-%' or e.b in (find_path.source, find_path.target))   -- a judge is an endpoint, never a go-between
         order by e.p desc
         limit case when is_last or (sd = 1 and f.hops = 0) then null else fanout end)
        union all
        -- b-side: walk the edge backwards. Separate branch so (b, p desc) is used.
        (select e.a, e.a, e.b, e.type, e.p
         from path_edges e
         where e.b = f.node and (is_last or e.p >= early_floor) and e.a <> all(blocked)
           and (e.a not like 'judge-%' or e.a in (find_path.source, find_path.target))
         order by e.p desc
         limit case when is_last or (sd = 1 and f.hops = 0) then null else fanout end)
      ) u
      order by u.p desc
      limit case when is_last or (sd = 1 and f.hops = 0) then null else fanout end
    ) x
    where f.side = sd and f.hops = depth[sd + 1]
      -- The last round only matters where it lands on the other side's set.
      and (not is_last or exists (select 1 from fp_best o where o.side = 1 - sd and o.node = x.node))
    order by x.node, f.cost - ln(x.p::float8)
    on conflict (side, node) do nothing;

    get diagnostics reached = row_count;
    depth[sd + 1] := depth[sd + 1] + 1;
    -- An empty layer means that side is exhausted: no longer path exists either.
    exit when reached = 0;
    select f.node, f.hops + b.hops into meet, len
    from fp_best f join fp_best b on b.side = 1 and b.node = f.node
    where f.side = 0
    order by f.cost + b.cost + hop_penalty * (f.hops + b.hops)
    limit 1;
    -- The first meeting layer holds the fewest-hop routes; `look_further` extra rounds let a longer
    -- route with a lower penalised cost show up. Nodes stay frozen at first reach, so this is still
    -- not exact; the pipeline (service role, 300 s) asks for 1, the UI (8 s) keeps 0.
    if meet is not null then
      met := met + 1;
      exit when met > look_further;
    end if;
    analyze fp_best;
  end loop;

  if source = target then
    meet := source;
    len := 0;
  end if;
  if meet is null then
    return;
  end if;
  return query
  with recursive fwd as (
    select b.node, b.prev, b.e_a, b.e_b, b.e_type, b.hops as step from fp_best b where b.side = 0 and b.node = meet
    union all
    select b.node, b.prev, b.e_a, b.e_b, b.e_type, b.hops from fp_best b join fwd w on b.side = 0 and b.node = w.prev
  ),
  bwd as (
    select b.node, b.prev, b.e_a, b.e_b, b.e_type, b.hops from fp_best b where b.side = 1 and b.node = meet
    union all
    select b.node, b.prev, b.e_a, b.e_b, b.e_type, b.hops from fp_best b join bwd w on b.side = 1 and b.node = w.prev
  ),
  -- On the target side each row stores the edge to its prev, so that edge is the one that REACHES
  -- prev when the path is read from source to target.
  steps as (
    select step, node, e_a, e_b, e_type from fwd
    union all
    select len - w.hops + 1, w.prev, w.e_a, w.e_b, w.e_type from bwd w where w.prev is not null
  )
  select
    s.step,
    s.node,
    -- Crawler edges always have an expanded researcher as `a`, but connect.py's chains (link_edges) can put an
    -- unexpanded person there too; any node without a row borrows its name off an edge that points at it.
    coalesce(r.name, case when e.b = s.node then e.b_name end, leaf.b_name),
    coalesce(r.institution, case when e.b = s.node then e.b_institution end, leaf.b_institution),
    e.type,
    e.joint_papers,
    e.last_joint_year,
    e.supervisor_id,
    e.source,
    e.p,
    e.evidence_paper_ids
  from steps s
  left join path_edges e on e.a = s.e_a and e.b = s.e_b and e.type = s.e_type
  left join researchers r on r.author_id = s.node
  -- An unexpanded node (the source, or a hop reached along an edge where it is the `a` end) has no researchers
  -- row and no name on its own edge; borrow any edge that points at it.
  left join lateral (
    select x.b_name, x.b_institution from path_edges x
    where x.b = s.node and r.author_id is null and (e.b is distinct from s.node)
    limit 1
  ) leaf on true
  order by s.step;
end;
$$;

grant execute on function hop_probability(text, numeric, int) to anon, authenticated;
grant execute on function find_path(text, text, int, text[], int, int) to anon, authenticated;
-- The UI runs the pipeline's depth (max_hops 6, look_further 1), which takes ~10 s cold for distant pairs;
-- Supabase's 8 s default for signed-in users cut those off. PostgREST picks up role settings on reload.
alter role authenticated set statement_timeout = '30s';
notify pgrst, 'reload config';


-- Network integration (pipeline/connect.py): the connector from a web-found candidate, who is off the
-- map, to the map. The embedding is the map-wide search: every researcher carries one (same model as the
-- candidate text), nearest_researchers finds where a candidate belongs in one query, meet checks for a
-- real coauthor link into that neighbourhood, link_edges writes the hops, find_path routes from the user.
-- On the candidate row: author_id (OpenAlex), nearest [{author_id, name, institution, similarity}],
-- connector (people from the candidate to the first on-map researcher), path (find_path rows), path_p.
create extension if not exists vector with schema extensions;
-- Filled by backend/embedding/embed_service.py (backfill) with the researcher matcher
-- (helperfci/researcher-matcher-bge-base-v5, 768 dims, normalized), one vector per researcher over
-- embedding.stored_profiles.render_stored(row): the stored profile WITHOUT names, IDs or URLs.
-- connect.py / graph.py embed the other side through EMBED_URL (same model): send researcher-shaped rows
-- as {"researchers": [...]} and users as {"users": [...]} so the server applies the trained formats.
-- The HNSW index is NOT optional: embeddings live in TOAST, and a brute-force scan over
-- 5.7k of them took 86 s cold on this instance against 85 ms indexed. set_embeddings() is the bulk loader.
alter table researchers add column if not exists embedding extensions.vector(768);
-- Migration from the 1536 placeholder (column was empty). Run once on existing DBs:
--   drop index if exists researchers_embedding_idx;
--   alter table researchers alter column embedding type extensions.vector(768) using null;
create index if not exists researchers_embedding_idx on researchers using hnsw (embedding extensions.vector_cosine_ops);
-- People connect.py brought into the map (a web find with no crawler row yet). The crawler's loader never sends
-- these, so its later upsert keeps the marker. discovered_for is the user whose run found them (text, no FK: a
-- deleted user must not take researchers with them). embedded_at is stamped by set_embeddings; fetched_at newer
-- than embedded_at tells the backfill the crawler has refreshed the row and the vector is stale.
alter table researchers add column if not exists discovered_for text;
alter table researchers add column if not exists discovered_at  timestamptz;
alter table researchers add column if not exists embedded_at    timestamptz;
alter table candidates add column if not exists author_id text;
alter table candidates add column if not exists nearest   jsonb;
alter table candidates add column if not exists connector jsonb;
alter table candidates add column if not exists path      jsonb;
alter table candidates add column if not exists path_p    numeric;

/** Bulk write of embeddings: [{author_id, v: [..]}], 50 rows per call keeps a request under a minute. Service role ONLY. */
create or replace function set_embeddings(rows jsonb)
returns int
language plpgsql volatile security invoker
set search_path = public, extensions
as $$
declare
  n int;
begin
  update researchers r set embedding = (e.v)::text::extensions.vector, embedded_at = now()
  from jsonb_to_recordset(rows) as e(author_id text, v jsonb)
  where r.author_id = e.author_id;
  get diagnostics n = row_count;
  return n;
end;
$$;
revoke execute on function set_embeddings(jsonb) from public, anon, authenticated;

-- Loads pgvector in this session so hnsw.ef_search below is a known parameter; without it a fresh
-- connection fails with "42501 permission denied to set parameter hnsw.ef_search".
select '[1]'::extensions.vector;
/** The k researchers whose embedding is closest to q (cosine), never anyone in `exclude`. */
create or replace function nearest_researchers(q extensions.vector(768), k int default 5, exclude text[] default '{}')
returns table (author_id text, name text, institution text, similarity float8)
language sql stable
set search_path = public, extensions
-- HNSW returns at most ef_search rows (default 40); /matches asks for 100 and filters by goal after.
set hnsw.ef_search = 200
as $$
  select r.author_id, r.name, r.institution, 1 - (r.embedding <=> q)
  from researchers r
  -- `hidden` is checked here as well as in RLS because the pipeline calls this as service role, which skips RLS.
  where r.embedding is not null and not r.hidden and r.author_id <> all(exclude)
  order by r.embedding <=> q
  limit k
$$;
grant execute on function nearest_researchers(extensions.vector, int, text[]) to anon, authenticated;

/** Which of `ids` are on the map: an expanded researcher or the far end of any path edge. */
create or replace function graph_members(ids text[])
returns setof text
language sql stable parallel safe
set search_path = public
as $$
  select author_id from researchers where author_id = any(ids)
  union
  select distinct b from path_edges where b = any(ids)
$$;
grant execute on function graph_members(text[]) to anon, authenticated;

/**
 * Where a candidate's coauthors touch the targets' neighbourhood: a coauthor who IS a target (hops 0,
 * p 1) or who shares a path edge with one (hops 1, that edge's p). Best first. ONE query replaces a
 * level of graph expansion: the targets' coauthors are already in path_edges.
 */
create or replace function meet(coauthors text[], targets text[])
returns table (node text, target text, hops int, p numeric)
language sql stable
set search_path = public
as $$
  select t, t, 0, 1::numeric from unnest(targets) t where t = any(coauthors)
  union all
  select case when e.a = any(coauthors) then e.a else e.b end,
         case when e.a = any(coauthors) then e.b else e.a end, 1, e.p
  from path_edges e
  where (e.a = any(coauthors) and e.b = any(targets))
     or (e.b = any(coauthors) and e.a = any(targets))
  order by 3, 4 desc
$$;
grant execute on function meet(text[], text[]) to anon, authenticated;

/**
 * Writes connector hops ([{a, a_name, b, b_name, b_institution, joint_papers, last_joint_year,
 * evidence_paper_ids, type, probability}], type coauthor, similar or photo, default coauthor) to BOTH
 * researcher_edges (so refresh_path_edges keeps them) and path_edges (so find_path sees them now).
 * `probability` is ONLY for photo edges (the face match similarity); coauthor hops leave it null so
 * hop_probability derives p from the papers. Callers put the end nearer the map as `a`: find_path reads
 * an unexpanded node's name off b_name, so every off-map node MUST be the b of some edge. Existing pairs
 * are left alone. Service role ONLY — this writes the graph.
 */
create or replace function link_edges(edges jsonb)
returns int
language plpgsql volatile security invoker
set search_path = public
as $$
declare
  n int;
begin
  create temp table le on commit drop as
  select e.a, e.a_name, e.b, e.b_name, e.b_institution, e.joint_papers, e.last_joint_year, e.probability,
         coalesce(e.evidence_paper_ids, '{}') as evidence_paper_ids, coalesce(e.type, 'coauthor') as type,
         e.department
  from jsonb_to_recordset(edges) as e(a text, a_name text, b text, b_name text, b_institution text,
                                      joint_papers int, last_joint_year int, evidence_paper_ids text[], type text,
                                      probability numeric, department text)
  where e.a <> e.b;
  -- department: the shared department's name on same_department hops, so the path page can name it.
  insert into researcher_edges (a, b, type, a_name, b_name, b_institution, joint_papers, last_joint_year, probability, source, evidence_paper_ids, department)
  select a, b, type, a_name, b_name, b_institution, joint_papers, last_joint_year, probability, 'connector', evidence_paper_ids, department from le
  on conflict do nothing;
  -- Same four arguments refresh_path_edges uses, so a hop's p does not change at the next rebuild.
  insert into path_edges (a, b, type, p, joint_papers, last_joint_year, source, evidence_paper_ids, b_name, b_institution)
  select a, b, type, hop_probability(type, probability, joint_papers, last_joint_year), joint_papers, last_joint_year, 'connector',
         evidence_paper_ids, b_name, b_institution from le
  on conflict do nothing;
  get diagnostics n = row_count;
  drop table le;
  return n;
end;
$$;
revoke execute on function link_edges(jsonb) from public, anon, authenticated;

-- Populate on first apply; re-applying rebuilds it, which is cheap (~470k rows).
select refresh_path_edges();

-- Smoke check, two depth-0 seeds (observed 2026-12-05 against project prospect, fanout 200):
--   select step, author_id, name, via_type, probability
--   from find_path('A5047885923', 'A5059912982');   -- Nima Maftoon -> Stewart D. McLachlin
-- Expect 3 hops (4 rows, steps 0-3): Maftoon -> Hossein Mohammadi (0.8928) -> Louis M. Ferreira
-- (0.1865) -> McLachlin (0.1045), all coauthor, 0.07-0.3 s warm. No row may have via_type 'same_lab'.

-- ============================================================================================
-- Prospecting (pipeline/prospect.py, frontend/app/prospects). Design:
-- docs/superpowers/specs/2026-12-05-prospecting-design.md. Runs after connect.py: every routed
-- candidate becomes a prospect; signals say when to approach. Safe to re-apply.
-- ============================================================================================

-- graph.py's plan step classifies the goal and stage; the verdict needs them, so write() stores them.
alter table profiles add column if not exists goal_type text;   -- supervisor | job | collaboration | feedback
alter table profiles add column if not exists stage     text;   -- student | early-career | mid-career | senior | industry

create table if not exists prospects (
  user_id     uuid not null references auth.users on delete cascade,
  author_id   text not null,              -- OpenAlex id; may be unexpanded
  label       text not null,              -- name, so unexpanded people need no lookup
  institution text,
  origin      text not null check (origin in ('pipeline', 'user')),
  path_p      numeric,                    -- candidates.path_p; null for user-added
  status      text not null default 'watching'
              check (status in ('watching', 'approached', 'replied', 'meeting', 'closed')),
  note        text,
  added_at    timestamptz not null default now(),
  checked_at  timestamptz,                -- last refresh of web and OpenAlex signals
  primary key (user_id, author_id)
);

create table if not exists signals (
  user_id      uuid not null references auth.users on delete cascade,
  author_id    text not null,
  kind         text not null,
  key          text not null,             -- dedupe within kind: paper id, author id, url, or 'current'
  happened_on  date,
  title        text not null,
  detail       text,
  source_url   text,
  inferred     boolean not null default false,
  weight       numeric not null,          -- signed; the verdict sums these with decay
  created_at   timestamptz not null default now(),
  primary key (user_id, author_id, kind, key)
);

create table if not exists attending (
  id         bigint generated always as identity primary key,
  user_id    uuid not null references auth.users on delete cascade,
  title      text not null,
  starts_on  date not null,
  ends_on    date,
  city       text,
  venue_hint text                         -- short name matched against venues, e.g. "NeurIPS"
);

alter table prospects enable row level security;
alter table signals   enable row level security;
alter table attending enable row level security;
drop policy if exists "own prospects" on prospects;
drop policy if exists "own attending" on attending;
drop policy if exists "read own signals" on signals;
drop policy if exists "write own graph signals" on signals;
create policy "own prospects" on prospects for all using (auth.uid() = user_id) with check (auth.uid() = user_id);
create policy "own attending" on attending for all using (auth.uid() = user_id) with check (auth.uid() = user_id);
create policy "read own signals" on signals for select using (auth.uid() = user_id);
-- The browser may write ONLY what prospect_graph_signals computes from public tables — an opening or a
-- talk is the pipeline's to assert, so a forged row of a web kind is refused here, not in the UI.
create policy "write own graph signals" on signals for all
  using (auth.uid() = user_id)
  with check (auth.uid() = user_id and kind in ('new_paper', 'new_topic', 'joint_with_your_side', 'student_left',
                                                'promoted_to_pi', 'same_venue', 'same_city', 'lab_full', 'inactive'));

/** A display name for an author id from what is already loaded, else the id itself — no OpenAlex call. */
create or replace function who(id text) returns text language sql stable security invoker set search_path = public as $$
  select coalesce((select name from researchers where author_id = id),
                  (select b_name from path_edges where b = id and b_name is not null limit 1), id)
$$;

/**
 * Graph signals for one prospect from tables already loaded, in the `signals` row shape minus weight
 * (weights live in frontend/app/prospects/signal-rules.json, attached by the caller). ONE 36-month
 * window of the target's papers is scanned once; every rule below reads that window, so cost is
 * bounded by recent output, not career length. author_ids is in authorship order, so [1] is the first
 * author and the last element the last author. Rules marked inferred are guesses from authorship,
 * never facts from a page. Callable by the browser (8 s cap) and the pipeline alike.
 */
create or replace function prospect_graph_signals(target text, me uuid)
returns table (kind text, key text, happened_on date, title text, detail text, source_url text, inferred boolean)
language sql stable security invoker
set search_path = public
as $$
with my as (
  select coalesce(p.author_id, p.anchor_author_id) as src, p.city,
         array(select lower(x) from jsonb_array_elements_text(coalesce(p.candidate->'topics', '[]'::jsonb)) x) as topics,
         array(select lower(x) from jsonb_array_elements_text(coalesce(p.candidate->'venues', '[]'::jsonb)) x) as venues
  from profiles p where p.user_id = me
),
mine as materialized (
  select paper_id, title, publication_date, venue, primary_topic, author_ids, doi,
         author_ids[1] = target as is_first, author_ids[array_length(author_ids, 1)] = target as is_last
  from papers
  where author_ids @> array[target] and publication_date >= current_date - interval '36 months'
  order by publication_date desc
  limit 3000
),
total as (select count(*) as n from papers where author_ids @> array[target]),
side as (
  select b as id from path_edges, my where a = my.src
  union select a from path_edges, my where b = my.src
),
inst as (
  select coalesce((select institution from researchers where author_id = target),
                  (select b_institution from path_edges where b = target and b_institution is not null limit 1)) as name
),
firsts as (  -- first authors other than the target, with their span of joint papers
  select author_ids[1] as id, count(*) as n, min(publication_date) as first_on, max(publication_date) as last_on
  from mine where not is_first and array_length(author_ids, 1) between 2 and 12
  group by author_ids[1]
)
-- new_paper: anything in the last 60 days; a missing venue reads as a preprint.
select 'new_paper', paper_id, publication_date,
       case when venue is null then 'New preprint: ' else 'New paper: ' end || coalesce(title, paper_id),
       venue, coalesce(doi, 'https://openalex.org/' || paper_id), false
from mine where publication_date >= current_date - interval '60 days'
union all
-- new_topic: a topic of their last three papers that none of their earlier papers in the window carried,
-- and that the user's own profile lists.
select 'new_topic', primary_topic, max(publication_date), 'Started publishing on ' || primary_topic,
       'A topic in their last three papers that none of their earlier papers in three years carried; it is in your profile too.',
       'https://openalex.org/' || max(paper_id), false
from (select * from mine order by publication_date desc limit 3) last3, my
where primary_topic is not null and lower(primary_topic) = any(my.topics)
  and not exists (select 1 from mine m2 where m2.primary_topic = last3.primary_topic
                  and m2.publication_date < current_date - interval '12 months')
group by primary_topic
union all
-- joint_with_your_side: a paper in the last 12 months with someone one hop from the user.
select 'joint_with_your_side', paper_id, publication_date,
       'Co-authored with ' || who(s.id) || ' from your side of the map',
       title, coalesce(doi, 'https://openalex.org/' || paper_id), false
from mine, lateral (select id from side where side.id = any(mine.author_ids) and side.id <> target limit 1) s
where publication_date >= current_date - interval '12 months'
union all
-- student_left: a frequent first author whose last joint paper is 12 to 30 months old.
select 'student_left', f.id, f.last_on,
       who(f.id) || '''s last paper with them was ' || to_char(f.last_on, 'Mon YYYY'),
       'Inferred from authorship: first author on ' || f.n || ' of their papers, none in the last year. A graduated student often means room in the lab.',
       'https://openalex.org/' || f.id, true
from firsts f
where f.n >= 2 and f.last_on between current_date - interval '30 months' and current_date - interval '12 months'
  -- a first author with a long record of their own is a peer, not a student who graduated
  and not exists (select 1 from researchers r where r.author_id = f.id and r.papers >= 40)
union all
-- promoted_to_pi: first papers as last author inside 24 months, after a real record, none before.
select 'promoted_to_pi', 'current', min(publication_date),
       'First papers as last author in ' || to_char(min(publication_date), 'Mon YYYY'),
       'Inferred from authorship: a new last-author run after ' || (select n from total) || ' papers suggests a new group.',
       'https://openalex.org/' || target, true
from mine, total
where is_last and publication_date >= current_date - interval '24 months' and total.n >= 5
  and not exists (select 1 from papers where author_ids @> array[target]
                  and author_ids[array_length(author_ids, 1)] = target
                  and publication_date < current_date - interval '24 months')
group by total.n having count(*) > 0
union all
-- same_venue: a venue they used in the last 12 months that is in the user's profile.
select 'same_venue', venue, max(publication_date), 'Publishes in ' || venue || ', as you do',
       null, coalesce(max(doi), 'https://openalex.org/' || max(paper_id)), false
from mine, my where venue is not null and lower(venue) = any(my.venues)
  and publication_date >= current_date - interval '12 months'
group by venue
union all
-- same_city: the user's city appears in the prospect's institution name.
select 'same_city', 'current', null, 'In ' || my.city || ', like you', inst.name, 'https://openalex.org/' || target, false
from my, inst where my.city is not null and inst.name ilike '%' || my.city || '%'
union all
-- lab_full: three or more first authors whose first joint paper is inside the last 12 months.
select 'lab_full', 'current', max(first_on), count(*) || ' new first authors in the last year',
       'Inferred from authorship: a lab that just took on several people has less room.',
       'https://openalex.org/' || target, true
from firsts where first_on >= current_date - interval '12 months'
having count(*) >= 3
union all
-- inactive: a record, but nothing in three years.
select 'inactive', 'current', null, 'No paper in three years', null, 'https://openalex.org/' || target, false
from total where total.n > 0 and not exists (select 1 from mine)
$$;

grant execute on function who(text) to anon, authenticated;
grant execute on function prospect_graph_signals(text, uuid) to anon, authenticated;

-- /graph: institution coordinates (from OpenAlex's institution geo, loaded once by .context/load-institutions.py)
-- and each researcher's count of distinct co-authors who are in the atlas, the leaderboard's number. Refill coauthors after an edge load:
--   update researchers r set coauthors = c.n from (select e.a, count(distinct e.b) n from researcher_edges e join researchers x on x.author_id = e.b where e.type='coauthor' group by e.a) c where c.a = r.author_id;
-- Counted ONLY co-authors who are researchers in the atlas themselves (the join), not every name on a paper.
create table if not exists institutions (
  id      text primary key,
  name    text not null,
  city    text,
  country text,
  lat     double precision not null,
  lng     double precision not null
);
alter table institutions enable row level security;
drop policy if exists "public read" on institutions;
create policy "public read" on institutions for select using (true);
alter table researchers add column if not exists coauthors int;
create index if not exists researchers_coauthors_idx on researchers (coauthors desc nulls last);
-- Name search is `name ilike '%term%'` (researcher-search.js); the trigram index keeps it off a sequential scan.
create extension if not exists pg_trgm;
create index if not exists researchers_name_trgm_idx on researchers using gin (name gin_trgm_ops);

/**
 * The numbers on /graph's stats strip, in ONE call. Big tables (papers, edges) read the planner's live-tuple
 * estimate so the call stays instant under load; the small ones are exact. SECURITY DEFINER so anon can count
 * profiles (members) without reading them.
 */
create or replace function atlas_stats()
returns json
language sql stable security definer
set search_path = public
as $$
  select json_build_object(
    'researchers', (select count(*) from researchers where not hidden),   -- security definer skips RLS
    'papers', (select reltuples::bigint from pg_class where relname = 'papers'),  -- planner estimate; refreshed by ANALYZE
    'connections', (select reltuples::bigint from pg_class where relname = 'researcher_edges'),  -- the atlas's links, NOT the path_edges search index
    'institutions', (select count(distinct institution_id) from researchers where institution_id is not null and not hidden),
    'pinned', (select count(*) from institutions),
    'members', (select count(*) from profiles),
    'paths_saved', (select count(*) from saved where kind = 'path')
  );
$$;
grant execute on function atlas_stats() to anon, authenticated;

/**
 * One automation per prospect, set under "When to approach" on /matches: what Prospect should wait for and
 * what to do then. prospect.py checks every unfired rule after each signal refresh (same verdict rules as the
 * page, frontend/app/prospects/signal-rules.json) and, when it fires, records why and drafts the user's first
 * message to the first hop of the stored route. The browser inserts and deletes rows; ONLY the pipeline sets
 * fired_at, fired_reason and draft_*.
 */
create table if not exists approach_rules (
  user_id      uuid not null references auth.users on delete cascade,
  author_id    text not null,
  trigger      text not null check (trigger in ('approach_now', 'opening', 'talk', 'new_paper', 'date')),
  on_date      date,                      -- trigger = 'date' only
  draft        boolean not null default true,
  created_at   timestamptz not null default now(),
  fired_at     timestamptz,
  fired_reason text,
  draft_subject text,
  draft_body   text,
  primary key (user_id, author_id)
);
alter table approach_rules enable row level security;
drop policy if exists "own rules" on approach_rules;
create policy "own rules" on approach_rules for all using (auth.uid() = user_id) with check (auth.uid() = user_id);

-- 2026-12-06: prospecting forecast and the who-do-you-know anchor (applied live through the pooler).
alter table prospects add column if not exists action   jsonb;   -- prospect.py action_for: what to do, where, when, what to watch
alter table prospects add column if not exists forecast jsonb;   -- forecast.py: p of the goal's outcome in 12 months, base rate, drivers
alter table approach_rules drop constraint if exists approach_rules_trigger_check;
alter table approach_rules add constraint approach_rules_trigger_check
  check (trigger in ('approach_now', 'opening', 'talk', 'new_paper', 'date', 'forecast'));
alter table approach_rules add column if not exists armed_p numeric;   -- the forecast p when a 'forecast' watch was armed
alter table profiles add column if not exists contacts text;           -- the "who do you know" text; graph.py resolves it to the anchor

-- 2026-12-06: in-person opportunities per prospect (irl.py) and the cache of each venue's next edition.
alter table prospects add column if not exists irl jsonb;   -- [{kind, title, when, until, where, url, note}] sorted by date
create table if not exists venue_events (
  venue      text primary key,            -- the venue name as papers carry it
  name       text,                        -- the next edition's name, e.g. "NeurIPS 2027"
  starts_on  date, ends_on date, city text, country text, url text,
  confirmed  boolean not null default false,   -- dates stated by the event's own page, not inferred from a pattern
  fetched_at timestamptz not null default now()
);
create table if not exists topic_meetings (   -- irl.py: the field's main annual meetings per research topic, looked up once
  topic text primary key, meetings jsonb not null default '[]', fetched_at timestamptz not null default now()
);
-- 2026-12-06: the watch sentence on /matches: {"odds": {"p": 0.18}|null, "travel": {"where": "anywhere"|"city"}|null,
-- "interest": {"kind": "corner"|"any"|"cites"}|null, "draft": bool, "hop": author_id|null}. `trigger` stays for older rules.
alter table approach_rules add column if not exists triggers jsonb;

-- 2026-12-06: researchers.hidden. Rows nobody on the map can reach by co-author hops (no co-author edge to
-- another researchers row, or a 2-person island). RLS hides them from every anon/authenticated read, so the
-- frontend needs no change; nearest_researchers and atlas_stats filter explicitly because they run outside
-- RLS. upload_supabase.py never writes `hidden`, so its upserts keep the flag. Islands come from an all-pairs
-- BFS over coauthor edges between researchers rows (pipeline not kept: 2 components of 2 on 2026-12-06).
alter table researchers add column if not exists hidden boolean not null default false;
drop policy if exists "public read" on researchers;
create policy "public read" on researchers for select using (not hidden);
update researchers r set hidden = true
where not hidden and (
  not exists (select 1 from researcher_edges e
              where e.type = 'coauthor'
                and ((e.a = r.author_id and exists (select 1 from researchers x where x.author_id = e.b))
                  or (e.b = r.author_id and exists (select 1 from researchers x where x.author_id = e.a))))
  or r.author_id in ('A5018644467', 'A5028520471', 'A5064455832', 'A5087855423'));

-- 2026-12-06: exact totals on /graph. count(*) over papers (4 s) and researcher_edges (6 s) can NEVER finish inside
-- the anon role's 3 s statement timeout, so pg_cron counts both every ten minutes into atlas_counts and atlas_stats
-- reads the stored number — the planner estimate stands in only until the first job has run. The strip's
-- "Institutions" count is distinct institution_id over visible researchers; institution_counts is the SAME set
-- as a list, so the cell and the list it opens agree (the institutions table holds only the ~580 with coordinates).
create table if not exists atlas_counts (
  name       text primary key,
  n          bigint not null,
  counted_at timestamptz not null default now()
);
create or replace function refresh_atlas_counts()
returns void
language sql security definer
set search_path = public
set statement_timeout = '280s'
as $$
  insert into atlas_counts (name, n, counted_at)
  values ('papers',      (select count(*) from papers),           now()),
         ('connections', (select count(*) from researcher_edges), now())
  on conflict (name) do update set n = excluded.n, counted_at = excluded.counted_at;
$$;
revoke execute on function refresh_atlas_counts() from public, anon, authenticated;
create extension if not exists pg_cron;
select cron.schedule('atlas-counts', '*/10 * * * *', $$select refresh_atlas_counts()$$);

create or replace function atlas_stats()
returns json
language sql stable security definer
set search_path = public
as $$
  select json_build_object(
    'researchers', (select count(*) from researchers where not hidden),   -- security definer skips RLS
    'papers', coalesce((select n from atlas_counts where name = 'papers'),
                       (select reltuples::bigint from pg_class where relname = 'papers')),
    'connections', coalesce((select n from atlas_counts where name = 'connections'),   -- researcher_edges, NOT path_edges
                            (select reltuples::bigint from pg_class where relname = 'researcher_edges')),
    'counted_at', (select min(counted_at) from atlas_counts),
    'institutions', (select count(distinct institution_id) from researchers where institution_id is not null and not hidden),
    'pinned', (select count(*) from institutions),
    'members', (select count(*) from profiles),
    'paths_saved', (select count(*) from saved where kind = 'path')
  );
$$;

create or replace view institution_counts with (security_invoker = true) as
  select r.institution_id as id, max(r.institution) as name, i.city, i.country, count(*)::int as researchers
  from researchers r left join institutions i on i.id = r.institution_id
  where r.institution_id is not null and not r.hidden
  group by r.institution_id, i.city, i.country;
grant select on institution_counts to anon, authenticated;

-- 2026-12-06: /atlas and /graph are open to visitors; the pair finder's find_path needs more than the anon default of 3 s.
alter role anon set statement_timeout = '30s';
