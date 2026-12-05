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
create or replace function hop_probability(type text, probability numeric, joint_papers int)
returns numeric
language sql immutable parallel safe
as $$
  select case
    when type = 'coauthor' and probability is not null then probability
    -- Crawler formula at 0.2 per joint paper (six authors, no decay): one paper 0.16, three 0.34.
    when type = 'coauthor' then 0.05 + 0.85 * (1 - exp(-0.14 * coalesce(joint_papers, 1)))
    when type = 'same_department' then 0.15
  end
$$;

/**
 * The ONLY edges find_path may walk, with hop_probability precomputed into p: every coauthor edge,
 * same_department edges ONLY for pairs with no coauthor edge either way, NEVER same_lab. It exists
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
  select e.a, e.b, e.type, hop_probability(e.type, e.probability, e.joint_papers), e.joint_papers,
         e.last_joint_year, e.supervisor_id, e.source, e.evidence_paper_ids, e.b_name, e.b_institution
  from researcher_edges e
  where e.type = 'coauthor'
     or (e.type = 'same_department'
         and not exists (select 1 from researcher_edges c where c.a = e.a and c.b = e.b and c.type = 'coauthor')
         and not exists (select 1 from researcher_edges c where c.a = e.b and c.b = e.a and c.type = 'coauthor'));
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
 * Fewest-hops path from `source` to `target`, and among paths of that length the one with the
 * highest product of hop_probability. Row step 0 is the source with the via_* columns null; row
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
  source text, target text, max_hops int default 4, exclude text[] default '{}', fanout int default 1000
)
returns setof find_path_step
language plpgsql volatile security invoker
set search_path = public, pg_temp
as $$
declare
  early_floor constant numeric := 0;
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
         order by e.p desc
         limit case when is_last or (sd = 1 and f.hops = 0) then null else fanout end)
        union all
        -- b-side: walk the edge backwards. Separate branch so (b, p desc) is used.
        (select e.a, e.a, e.b, e.type, e.p
         from path_edges e
         where e.b = f.node and (is_last or e.p >= early_floor) and e.a <> all(blocked)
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
    order by f.hops + b.hops, f.cost + b.cost
    limit 1;
    exit when meet is not null;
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
    -- Only an a-side node can be the `a` end, and every a is an expanded researcher with a row.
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
  -- An unexpanded source has no researchers row and no edge on its own row; borrow any edge.
  left join lateral (
    select x.b_name, x.b_institution from path_edges x
    where x.b = s.node and r.author_id is null and s.e_a is null
    limit 1
  ) leaf on true
  order by s.step;
end;
$$;

grant execute on function hop_probability(text, numeric, int) to anon, authenticated;
grant execute on function find_path(text, text, int, text[], int) to anon, authenticated;

-- Populate on first apply; re-applying rebuilds it, which is cheap (~470k rows).
select refresh_path_edges();

-- Smoke check, two depth-0 seeds (observed 2026-12-05 against project prospect, fanout 200):
--   select step, author_id, name, via_type, probability
--   from find_path('A5047885923', 'A5059912982');   -- Nima Maftoon -> Stewart D. McLachlin
-- Expect 3 hops (4 rows, steps 0-3): Maftoon -> Hossein Mohammadi (0.8928) -> Louis M. Ferreira
-- (0.1865) -> McLachlin (0.1045), all coauthor, 0.07-0.3 s warm. No row may have via_type 'same_lab'.
