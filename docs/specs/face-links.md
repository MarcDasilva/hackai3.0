# Face links: matching group-photo faces to researchers

## What it does

A signed-in user uploads a group photo. The pipeline finds every face in it, drops the user's own
face, and compares each remaining face with researcher headshots stored in Supabase. A face that
matches a researcher clearly enough becomes a direct link from the user to that researcher in
`user_links`, with the photo and face box kept as evidence. No text is read from the image.

This replaces the build spec's "facial recognition is out of scope" line for this feature.

## Status (Dec 5, 2026)

| Part | State |
|---|---|
| Model on Modal (`faces/modal_faces.py`) | Deployed as `prospect-faces` |
| Supabase schema (`faces/supabase_faces.sql`) | Applied and verified |
| HTTP endpoints (`faces/web.py`) | Local FastAPI app; tested end to end (see Test results) |
| Researcher gallery | Filled by `connect.py` (`pipeline/headshots.py`): the pages graph.py found for each linked candidate are scraped for a portrait and embedded. Ten researchers as of Dec 5, 2026 (see Test results) |
| Path search | A match is also a `photo` edge (`link_edges`, p = the match similarity) when the user has an author id, so `find_path` routes through it |
| Dashboard upload screen | Not built; test with local images |
| Match threshold | 0.5 (see Test results) |

## How it works

```
group photo ─► detect faces ─► align each to 112x112 ─► 512-d embedding per face
                                                              │
user's reference face (user_faces) ─► drop the closest face ──┤
                                                              ▼
                     per face: nearest researchers in researcher_faces (pgvector)
                                                              │
                     threshold + margin + one face per researcher
                                                              ▼
                     photo_faces (every face) + user_links (matches only)
```

1. **Detection.** insightface `buffalo_l` (SCRFD detector) at det_size 1024, so faces at the back
   of a group photo are found. Each face gets a box, 5 landmarks and a detection score.
2. **Alignment.** The 5 landmarks are mapped to fixed positions and the face is cropped to
   112x112. This aligned crop is what the recognition model sees.
3. **Embedding.** ArcFace turns the aligned crop into a 512-number vector of length 1.
4. **Comparison.** Cosine similarity between two vectors: about 0 for strangers, high for the
   same person.

Every embedding, user or researcher, must come from the same model. Each row stores `model` and
searches filter on it; changing the model means re-embedding the gallery.

### Matching rules (`faces/core.py`)

- A group-photo face is searched only if it is at least **40 px** across (`FACE_MIN_PX`) with
  detection score **0.6** or more. Smaller faces carry too little detail to identify and are marked
  skipped. Faces of 30-35 px can still identify a person (see Test results); start the API with
  `FACE_MIN_PX=30` to search them.
- The uploader's face is the **single** closest face to their reference, if its similarity is at
  least **0.40**. Only one face is removed, so a lookalike in the photo is still searched.
  Their own `author_id` (from `profiles`) is also excluded from results.
- A face matches only its **top** researcher, and only when the score is at least
  **0.5** (`FACE_MATCH_THRESHOLD`) and beats the runner-up by **0.08** (`FACE_MATCH_MARGIN`).
  A face is never given its second choice.
- If two faces claim the same researcher, the higher score keeps it; the other stays unmatched.
- Uploads must be PNG or JPEG, checked from the file's first bytes (415 otherwise), and at most
  15 MB. A group photo is refused (409) until the user has stored their own face with `POST /self`.
- Gallery headshots need exactly one face of at least **80 px** with detection score 0.7 or more.
  Photos with two clear faces are rejected because we cannot tell who the page is about.

Thresholds are read from environment variables, so a calibrated value is set on the deployment
rather than in code.

### Close headshots

The detector resizes every input to 1024 px, which makes a face that fills a headshot about 600 px
wide, beyond what it detects. When a first pass finds no face, the image is placed on a blank
canvas 2x and then 3x its size (padding right and bottom, so coordinates do not change) and
detection runs again. Group photos find their faces on the first pass and skip this.

## Files

All code lives in `backend/faces/`.

| File | Purpose |
|---|---|
| `core.py` | Matching rules and thresholds; no model or network, unit-tested |
| `modal_faces.py` | Modal app `prospect-faces`: the `Faces` model class and the commands below |
| `web.py` | Local FastAPI app: `POST /self`, `POST /photos`, `GET /health`; calls the model on Modal |
| `supa.py` | Minimal Supabase client (PostgREST, Storage, Auth) over httpx |
| `supabase_faces.sql` | Tables, functions, row-level security and the `group-photos` bucket |
| `backend/tests/test_faces.py` | Tests for `core.py` |

## Data model (`supabase_faces.sql`)

| Table | Holds | Who can read |
|---|---|---|
| `researcher_faces` | One embedding per accepted headshot, with source URL, quality and our copy in `face-images` | Service role only |
| `face_opt_outs` | Researchers excluded from matching, checked on every search | Service role only |
| `user_faces` | The user's reference embedding and their reference photo in `face-images` | Service role only |
| `photo_uploads` | Each uploaded photo (stored in the private `group-photos` bucket) | Owner |
| `photo_faces` | Every detected face: box, status (`self`, `matched`, `unmatched`), match | Owner |
| `user_links` | User to researcher links; `source = 'photo'` for this feature | Owner (may delete) |

Functions (service role only): `match_researcher_faces(q, model_name, k, exclude)` returns the
nearest researchers, best headshot per researcher, skipping opt-outs; `save_photo_matches` writes
the face rows and upserts the links in one transaction, keeping the stronger link on a repeat.

Group-photo embeddings are not stored: once matching is done only the boxes and results remain. Every
image a face was taken from is kept in the private `face-images` bucket (`researchers/<author_id>/<sha>.<ext>`,
`users/<uid>/self.<ext>`), with the path on the row, so a match can be checked against the picture later.

`user_links` is separate from `researcher_edges` / `path_edges` on purpose: users are keyed by
`auth.users` id and often have no OpenAlex id, these links are private while `path_edges` is
public, and `path_edges` is rebuilt in bulk. Path search can later start from each researcher in
`user_links` and show the photo as the first hop. A link between two researchers seen in the same
photo would instead belong in `researcher_edges`.

## Running it

From `backend/`:

```bash
uv run modal run -m faces.modal_faces::smoke        # model loads; finds the 6 faces in the sample photo

# Researcher headshots -> researcher_faces (reads SUPABASE_* from .env)
# photos.jsonl lines: {"author_id": "...", "image_url": "..." | "image_path": "...", "page_url": "..."}
uv run modal run -m faces.modal_faces::gallery --manifest photos.jsonl

# Threshold check: 2+ photos of ONE person (largest face in each is used)
uv run modal run -m faces.modal_faces::calibrate --images a.jpg,b.jpg [--exclude-author A123]

# Debugging; nothing is written to Supabase and no threshold changes
uv run modal run -m faces.modal_faces::compare --ref me.jpg --group group.jpg
uv run modal run -m faces.modal_faces::pipeline_test --group group.jpg --refs a.jpg,b.jpg,c.jpg
uv run modal run -m faces.modal_faces::pipeline_test --group group.jpg --refs a.jpg --min-px 0   # search tiny faces too
```

`compare` and `pipeline_test` save to `data/faces/out*/`: an annotated photo with numbered boxes,
each face's loose crop and aligned 112x112 crop, and (for `pipeline_test`) `results.json` with the
full score table and the decision for every face.

### Deploying the model and running the API

Only the model runs on Modal; it holds no secrets and knows nothing about Supabase.

1. `uv run modal deploy -m faces.modal_faces` (once, and again after changing `modal_faces.py` or
   `core.py`).
2. `uv run uvicorn faces.web:create_app --factory --port 8001 --reload` runs the API locally. It reads
   `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY` from `backend/.env` (or the environment), plus the
   optional `FACE_ALLOWED_ORIGINS` (default `http://localhost:3000`) and `FACE_*` thresholds.
3. The API reaches the model through `modal.Cls.from_name("prospect-faces", "Faces")`, so whoever
   runs it needs a Modal login in the workspace that deployed it: accept the invite, then
   `uv run modal token new` and pick that workspace, not a personal one. With several profiles,
   `uv run modal profile list` and `uv run modal profile activate <workspace>`. Check with
   `uv run python -c "import modal; print(len(modal.Cls.from_name('prospect-faces','Faces')().sample_faces.remote()), 'faces')"`,
   which prints 6 faces; "app not found" means the wrong workspace. The same login serves
   `pipeline/connect.py`, whose `faces` step fills the gallery and skips with a hint without it.

Both endpoints take a multipart `file` and `Authorization: Bearer <Supabase access token>`.
`POST /self` stores the user's reference face (exactly one face required). `POST /photos` returns
`{upload_id, width, height, self_removed, faces: [{face_index, bbox, status, author_id, name,
institution, sim}]}`, or 409 if the user has no reference face yet.

| Status | Meaning |
|---|---|
| 401 | Missing or invalid Supabase session |
| 409 | `POST /photos` before `POST /self` |
| 413 | File over 15 MB |
| 415 | Not a PNG or JPEG |
| 422 | `POST /self` photo without exactly one clear face |

### Cost

Modal bills $0.0000131 per CPU core per second and $0.00000222 per GiB of memory per second, on
whichever is higher of the request and actual use; an app scaled to zero costs nothing. The model
has hard caps: CPU 4 cores (request and limit), memory 4 GiB request and 6 GiB limit, at most 2
containers, and 120 s of idle time before a container shuts down.

Worst case, with both containers held busy at their limits nonstop: about $0.47 per hour, or
$14.20 per 30 hours. The API runs locally and adds nothing to the Modal bill. Real use
costs far less: one burst of uploads keeps a model container up for its work plus 120 s of idle
time, about $0.01, so a hundred separate uploads is about $1. The Starter plan includes $30 of
credits a month.

## Test results

Gallery and matching (Dec 5, 2026), `pipeline/headshots.py` against the deployed model and the real
project: 14 atlas researchers' faculty pages were given to the scraper; 10 produced a stored
headshot with our copy in `face-images` (Zemel, Urtasun, Papernot, Erdogdu, Duvenaud, Poupart,
Grossman, Precup, Salakhutdinov, Hinton), each visually confirmed to be the right person. Rejected
for the right reasons: Fidler's photo has a 46 px face (gallery bar 80 px); three pages were
unreachable or image-less. Then a DIFFERENT photo of four gallery members was matched against the
gallery: Papernot 0.594, Precup 0.764, Poupart 0.867, Zemel 0.925, every one linked to the right
person with the runner-up at most 0.13. Three people outside the gallery (Mitchell, Malik, Fidler)
scored at most 0.121 and got no link. On that evidence Marc set the threshold to 0.7: Papernot's
seven-year-older photo (0.594) no longer links, the other three do, and a stranger sits 0.58 below the bar.
On Dec 6 it was lowered to 0.5 so that Papernot's older photo and small faces in conference photos link
(`test_group_image_4`: a 35 px face matched its headshot at 0.673, every stranger at most 0.27).
Writes under a concurrent bulk load hit Supabase 503s and
lock timeouts, so the scraper retries three times.


End to end (Dec 5, 2026): the local API against the deployed model and the real Supabase project,
with a temporary user deleted afterwards. No session gave 401; a group photo before `/self` gave
409; a text file gave 415; a group photo sent to `/self` gave 422 (12 faces); the user's own photo
was stored (1.1 s). `test_group_image_3.jpg` then returned all 12 faces in 4.5 s with the
uploader's face marked `self` and the rest `unmatched` (the gallery is empty). One
`photo_uploads` row, 12 `photo_faces` rows and the stored photo were written, and the user's own
session could read its 12 face rows through row-level security.

Small faces, end to end (Dec 6, 2026): Alfred C. H. Yu's headshot (`A5043240366`, 411 px) was added
to `researcher_faces`, and a temporary user uploaded a 1134x2016 conference photo with seven 31-35 px
faces to an API started with `FACE_MIN_PX=30`. His face matched at 0.673 (runner-up 0.08), the other
six stayed unmatched, and one `user_links` row was written. The same photo also holds Levi Fleischer,
added by hand as researcher `levi-fleischer` (`seed_id` `manual`, not on OpenAlex) with his headshot
and a `photo` edge to Alfred Yu at p 0.9 (confirmed by the user; the faces scored 0.475 and 0.673). A
second photo matched his face to that headshot at 0.716, with no other researcher above 0.11.

Model runs:

Run with `compare` and `pipeline_test` on photos in `backend/data/faces/` (not committed).

| Group photo | Faces found | Face size | Result |
|---|---|---|---|
| Two people, 956x592 | 2 | 145-181 px | Reference matched at 0.718; the other face scored 0.076 |
| Seven people outdoors, 480x787 (compressed) | 7 | 13-15 px | All skipped as too small; best score 0.426, below threshold |
| Twelve people, 1440x1080 | 12 | 56-73 px | One match at 0.776 (runner-up 0.059); other 11 unmatched |

Across these runs same-person pairs scored 0.72-0.78 and every different-person pair scored at
most 0.31, so 0.45 sat in the gap (since raised to 0.7, then set to 0.5, above). That is 2 same-person pairs against a small gallery, enough to
show the model works but not to fix the threshold. Wrong matches grow with gallery size, so the
threshold must be rechecked once the gallery holds hundreds of researchers.

The low-resolution run is the main practical limit: faces under about 40 px cannot be identified,
and face enhancers (GFPGAN, CodeFormer) invent detail at that size rather than recover it. Use the
original photo, not a copy compressed by a chat or social app.

## Next steps

- **Evaluation set.** Lab group photos plus the same lab's people-page headshots, with many other
  labs' headshots as distractors and some photo members left out of the gallery. Label each face,
  split labs into calibration and test halves, and measure correct matches, wrong matches, misses
  and skips by face size and gallery size. Keep this offline; do not load test headshots into the
  production tables.
- **Gallery source.** Add `photo_url` to the lab-page scraper so headshots arrive with
  `author_id` and the page they came from. Candidates from `pipeline/graph.py` need a
  `researchers` row before their headshots can be stored.
- **Verification.** Photo matches are shown to the user to confirm before the link is used.
- **Path search.** Start searches from each researcher in `user_links`.
- **Dashboard.** Upload screen showing the boxes, names and scores from `POST /photos`.

## Privacy and licensing

- Face embeddings are biometric data. Researcher and user embeddings are readable only by the
  service role; users see their own photos, boxes and links, never a vector.
- Only faces in the researcher gallery can be named, and only above the threshold; unknown faces
  return nothing. `face_opt_outs` removes a researcher from matching immediately.
- Matching people from scraped photos falls under biometric laws such as Illinois BIPA and GDPR if
  this moves past a demo; consent and retention need a decision before then.
- insightface's library code is MIT, but its pretrained models, including `buffalo_l`, are for
  non-commercial research only. A commercial version needs a different model.
