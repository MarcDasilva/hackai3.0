-- Face links: a user uploads a group photo, each face is matched against researcher headshots,
-- and matches become user -> researcher links. Applied after supabase_users.sql; safe to re-apply.
-- Code: this directory (backend/faces/): Modal service, gallery builder, calibration.
--
-- Every embedding here comes from ONE model (insightface buffalo_l, 512-d, L2-normalised). The
-- `model` column keeps rows from a different model out of every comparison; re-embed on a change.
--
-- Face embeddings are biometric data. Only the service role touches researcher_faces and
-- user_faces; users see their own uploads, face boxes and links, never a vector.

create extension if not exists vector;

-- Researcher headshots, one row per accepted photo (a researcher may have several).
create table if not exists researcher_faces (
  id           bigserial primary key,
  author_id    text not null references researchers on delete cascade,
  embedding    vector(512) not null,
  image_url    text not null,
  page_url     text,                 -- evidence: the profile page the headshot came from
  image_sha256 text not null,
  det_score    real,
  face_px      int,                  -- shorter side of the face box
  model        text not null,
  created_at   timestamptz not null default now(),
  unique (author_id, image_sha256, model)
);
-- Our copy of the headshot in the private face-images bucket (researchers/<author_id>/<sha>.<ext>); the
-- source URL rots. Null when the upload failed. Written by pipeline/headshots.py.
alter table researcher_faces add column if not exists storage_path text;
-- The pipeline's candidates are mostly OFF the map (no researchers row), and they are exactly whose faces we
-- want: the foreign key goes, and the row carries its own name and institution so a match can be labelled.
alter table researcher_faces drop constraint if exists researcher_faces_author_id_fkey;
alter table researcher_faces add column if not exists name text, add column if not exists institution text;
-- Public URL of the pixelated copy in bucket blurred-faces, the ONLY form of the headshot a browser may see. Written by pipeline/blur_faces.py.
alter table researcher_faces add column if not exists blurred_face text;
create index if not exists researcher_faces_embedding_idx
  on researcher_faces using hnsw (embedding vector_cosine_ops);

-- Researchers who asked not to be matched. Checked at query time, so an opt-out is immediate.
create table if not exists face_opt_outs (
  author_id  text primary key references researchers on delete cascade,
  created_at timestamptz not null default now()
);

-- The signed-in user's own reference face, used to drop them from their group photos.
create table if not exists user_faces (
  user_id    uuid primary key references auth.users on delete cascade,
  embedding  vector(512) not null,
  model      text not null,
  updated_at timestamptz not null default now()
);
-- Their reference photo itself, face-images/users/<uid>/self.<ext>, kept so the match can be checked later.
alter table user_faces add column if not exists storage_path text;

create table if not exists photo_uploads (
  id           uuid primary key default gen_random_uuid(),
  user_id      uuid not null references auth.users on delete cascade,
  storage_path text not null,        -- private bucket group-photos
  width        int,
  height       int,
  created_at   timestamptz not null default now()
);

-- One row per detected face. No embedding: it is discarded once matching is done.
create table if not exists photo_faces (
  upload_id  uuid not null references photo_uploads on delete cascade,
  face_index int  not null,          -- fixed when the upload is processed; the face's identity
  bbox       int[] not null,         -- [x1, y1, x2, y2] in original-image pixels
  det_score  real,
  status     text not null check (status in ('self', 'matched', 'unmatched')),
  author_id  text,                   -- set when status = 'matched'
  sim        real,                   -- cosine similarity of the accepted match
  primary key (upload_id, face_index)
);

-- Direct user -> researcher links. source = 'photo' here; LinkedIn, professor, etc. later.
create table if not exists user_links (
  user_id    uuid not null references auth.users on delete cascade,
  author_id  text not null,
  source     text not null,
  strength   real not null,
  upload_id  uuid references photo_uploads on delete set null,  -- evidence for photo links
  face_index int,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  primary key (user_id, author_id, source)
);

alter table researcher_faces enable row level security;
alter table face_opt_outs   enable row level security;
alter table user_faces      enable row level security;
alter table photo_uploads   enable row level security;
alter table photo_faces     enable row level security;
alter table user_links      enable row level security;
-- No policies on researcher_faces / face_opt_outs / user_faces: service role only.
drop policy if exists "own uploads" on photo_uploads;
drop policy if exists "own faces"   on photo_faces;
drop policy if exists "own links"   on user_links;
create policy "own uploads" on photo_uploads for select using (auth.uid() = user_id);
create policy "own faces"   on photo_faces   for select
  using (exists (select 1 from photo_uploads u where u.id = upload_id and u.user_id = auth.uid()));
create policy "own links"   on user_links    for select using (auth.uid() = user_id);
-- Users may delete a photo link they disagree with; inserts come only from the service.
drop policy if exists "delete own links" on user_links;
create policy "delete own links" on user_links for delete using (auth.uid() = user_id);

/**
 * Nearest researchers to one face, best photo per researcher. Searches k * 4 rows through the
 * HNSW index, then keeps each author's best, so a researcher with several headshots cannot crowd
 * out the runner-up the margin check needs. Opted-out researchers and `exclude` are dropped.
 */
create or replace function match_researcher_faces(
  q vector(512), model_name text, k int default 5, exclude text[] default '{}'
)
returns table (author_id text, sim float8)
language sql stable
set search_path = public
as $$
  select t.author_id, max(t.sim) as sim
  from (
    select f.author_id, 1 - (f.embedding <=> q) as sim
    from researcher_faces f
    where f.model = model_name
    order by f.embedding <=> q
    limit k * 4
  ) t
  where t.author_id <> all(coalesce(exclude, '{}'))
    and not exists (select 1 from face_opt_outs o where o.author_id = t.author_id)
  group by t.author_id
  order by sim desc
  limit k;
$$;

/**
 * Stores one processed upload: every face row, and a user_links row per match. A repeat photo
 * with the same researcher keeps the stronger link. One call, one transaction.
 * p_faces: [{face_index, bbox, det_score, status, author_id, sim}]
 */
create or replace function save_photo_matches(p_user uuid, p_upload uuid, p_faces jsonb)
returns void
language sql volatile
set search_path = public
as $$
  insert into photo_faces (upload_id, face_index, bbox, det_score, status, author_id, sim)
  select p_upload, (f->>'face_index')::int,
         array(select jsonb_array_elements_text(f->'bbox')::int),
         (f->>'det_score')::real, f->>'status', f->>'author_id', (f->>'sim')::real
  from jsonb_array_elements(p_faces) f;

  insert into user_links (user_id, author_id, source, strength, upload_id, face_index)
  select p_user, f->>'author_id', 'photo', (f->>'sim')::real, p_upload, (f->>'face_index')::int
  from jsonb_array_elements(p_faces) f
  where f->>'status' = 'matched'
  on conflict (user_id, author_id, source) do update
    set strength = excluded.strength, upload_id = excluded.upload_id,
        face_index = excluded.face_index, updated_at = now()
    where excluded.strength > user_links.strength;
$$;

revoke execute on function match_researcher_faces(vector, text, int, text[]) from public, anon, authenticated;
revoke execute on function save_photo_matches(uuid, uuid, jsonb) from public, anon, authenticated;

-- Private bucket for the uploaded group photos; the service writes, nobody reads publicly.
insert into storage.buckets (id, name, public)
values ('group-photos', 'group-photos', false), ('face-images', 'face-images', false)
on conflict (id) do nothing;
