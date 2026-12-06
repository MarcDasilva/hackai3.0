-- Researcher atlas: one row per expanded researcher (profile card + OpenAlex author record),
-- every paper they wrote, and the weighted links between them. Loaded by upload_supabase.py.
create table if not exists researchers (
  author_id text primary key,
  name text,
  orcid text,
  as_of date,
  -- profile card (recomputed from dated works by build_profiles.py)
  first_paper_year int,
  papers int,
  papers_last_2y int,
  coauthors_per_paper numeric,
  institution_id text,
  institution text,
  past_institutions jsonb default '[]',
  role text,
  role_inferred text,
  topics text[] default '{}',
  venues text[] default '{}',
  recent_papers jsonb default '[]',
  students text,
  group_size int,
  openings text,
  upcoming_talk text,
  -- OpenAlex author record: today's totals, NOT as-of (see build_profiles.py docstring)
  works_count int,
  cited_by_count int,
  h_index int,
  i10_index int,
  display_name_alternatives text[] default '{}',
  affiliations jsonb default '[]',
  research_topics jsonb default '[]',
  counts_by_year jsonb default '[]',
  -- colleagues file
  department text,
  raw_affiliation text,
  department_colleagues jsonb default '[]',
  lab_members jsonb default '[]',
  -- crawl bookkeeping
  depth int,
  seed_id text,
  fetched_at timestamptz,
  updated_at timestamptz not null default now()
);
create index if not exists researchers_institution_idx on researchers (institution_id);
create index if not exists researchers_name_idx on researchers (lower(name));

create table if not exists papers (
  paper_id text primary key,
  doi text,
  title text,
  year int,
  publication_date date,
  type text,
  cited_by_count int,
  venue text,
  primary_topic text,
  topics jsonb default '[]',
  author_ids text[] not null default '{}',
  authorships jsonb default '[]',
  abstract text
);
create index if not exists papers_author_ids_idx on papers using gin (author_ids);
create index if not exists papers_year_idx on papers (year);

create table if not exists researcher_edges (
  a text not null,
  b text not null,
  type text not null,              -- coauthor | same_department | same_lab
  a_name text,
  b_name text,
  b_institution text,
  joint_papers int,
  last_joint_year int,
  department text,
  department_papers int,
  shared_institution_papers int,
  large_paper boolean,
  depth_b int,
  source text,
  -- from build_edges.py when data/edges.csv exists
  weight numeric,
  probability numeric,
  first_joint_year int,
  supervised_count int,
  supervisor_id text,
  evidence_paper_ids text[] default '{}',
  primary key (a, b, type)
);
create index if not exists researcher_edges_b_idx on researcher_edges (b);

-- Anyone may read the atlas; only the service key (used by the uploader) may write.
alter table researchers enable row level security;
alter table papers enable row level security;
alter table researcher_edges enable row level security;
drop policy if exists "public read" on researchers;
drop policy if exists "public read" on papers;
drop policy if exists "public read" on researcher_edges;
create policy "public read" on researchers for select using (true);
create policy "public read" on papers for select using (true);
create policy "public read" on researcher_edges for select using (true);
