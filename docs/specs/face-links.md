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
| Model on Modal (`faces/modal_faces.py`) | Working; tested on the photos below |
| Supabase schema (`faces/supabase_faces.sql`) | Applied and verified |
| HTTP endpoints (`faces/web.py`) | Written; deploy after creating the Modal secret |
| Researcher gallery | Empty; the scraper does not collect headshots yet |
| Path search | Does not read `user_links` yet |
| Dashboard upload screen | Not built; test with local images |
| Match threshold | 0.45, provisional (see Test results) |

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

- A group-photo face is searched only if it is at least **40 px** across with detection score
  **0.6** or more. Smaller faces carry too little detail to identify and are marked skipped.
- The uploader's face is the **single** closest face to their reference, if its similarity is at
  least **0.40**. Only one face is removed, so a lookalike in the photo is still searched.
  Their own `author_id` (from `profiles`) is also excluded from results.
- A face matches only its **top** researcher, and only when the score is at least
  **0.45** (`FACE_MATCH_THRESHOLD`) and beats the runner-up by **0.08** (`FACE_MATCH_MARGIN`).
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
| `web.py` | Modal app `prospect-faces-web`: `POST /self` and `POST /photos` |
| `supa.py` | Minimal Supabase client (PostgREST, Storage, Auth) over httpx |
| `supabase_faces.sql` | Tables, functions, row-level security and the `group-photos` bucket |
| `backend/tests/test_faces.py` | Tests for `core.py` |

## Data model (`supabase_faces.sql`)

| Table | Holds | Who can read |
|---|---|---|
| `researcher_faces` | One embedding per accepted headshot, with source URL and quality | Service role only |
| `face_opt_outs` | Researchers excluded from matching, checked on every search | Service role only |
| `user_faces` | The user's reference embedding | Service role only |
| `photo_uploads` | Each uploaded photo (stored in the private `group-photos` bucket) | Owner |
| `photo_faces` | Every detected face: box, status (`self`, `matched`, `unmatched`), match | Owner |
| `user_links` | User to researcher links; `source = 'photo'` for this feature | Owner (may delete) |

Functions (service role only): `match_researcher_faces(q, model_name, k, exclude)` returns the
nearest researchers, best headshot per researcher, skipping opt-outs; `save_photo_matches` writes
the face rows and upserts the links in one transaction, keeping the stronger link on a repeat.

Group-photo embeddings are not stored: once matching is done only the boxes and results remain.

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
```

`compare` and `pipeline_test` save to `data/faces/out*/`: an annotated photo with numbered boxes,
each face's loose crop and aligned 112x112 crop, and (for `pipeline_test`) `results.json` with the
full score table and the decision for every face.

### Deploying the endpoints

1. Create the Modal secret `prospect-faces` with `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY`;
   optionally `FACE_ALLOWED_ORIGINS` and the `FACE_*` thresholds.
2. `uv run modal deploy -m faces.modal_faces`, then `uv run modal deploy -m faces.web`.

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
whichever is higher of the request and actual use; apps scaled to zero cost nothing. Both apps
have hard caps:

| App | CPU (request, limit) | Memory (request, limit) | Max containers | Idle before shutdown |
|---|---|---|---|---|
| `prospect-faces` (model) | 4, 4 cores | 4, 6 GiB | 2 | 120 s |
| `prospect-faces-web` | 0.125, 1 core | 256, 512 MiB | 1 (8 requests at once) | 120 s |

Worst case, with every container held busy at its limits nonstop: about $0.47 per hour for the
model and $0.05 per hour for the web app, so about $0.52 per hour or $15.70 per 30 hours. Real use
costs far less: one burst of uploads keeps a model container up for its work plus 120 s of idle
time, about $0.01, so a hundred separate uploads is about $1. The Starter plan includes $30 of
credits a month.

## Test results

Run with `compare` and `pipeline_test` on photos in `backend/data/faces/` (not committed).

| Group photo | Faces found | Face size | Result |
|---|---|---|---|
| Two people, 956x592 | 2 | 145-181 px | Reference matched at 0.718; the other face scored 0.076 |
| Seven people outdoors, 480x787 (compressed) | 7 | 13-15 px | All skipped as too small; best score 0.426, below threshold |
| Twelve people, 1440x1080 | 12 | 56-73 px | One match at 0.776 (runner-up 0.059); other 11 unmatched |

Across these runs same-person pairs scored 0.72-0.78 and every different-person pair scored at
most 0.31, so 0.45 sits in the gap. That is 2 same-person pairs against a small gallery, enough to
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
