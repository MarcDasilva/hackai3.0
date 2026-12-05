# Face links in the link-making pipeline: design

Short design (small change). Upstream: `docs/specs/face-links.md`, `pipeline/connect.py`.

## Intent

`connect.py` is the agent that makes links: it joins each candidate to the map and writes the hops.
The face model (`prospect-faces` on Modal) can also make links, but its gallery of researcher
headshots is empty because nothing scrapes them. Marc's direction, 2026-12-05: whenever links are
made, that agent has access to the face model, scrapes images as well, and develops links from the
model's match accuracy.

## Goals

- Every `connect.py` run fills `researcher_faces` for the candidates it links, from the pages the
  pipeline already found (the homepage and `source_urls` from `graph.py`'s enrich step).
- A face match is a path hop: a photo link becomes a `photo` edge whose probability is the match's
  cosine similarity, so `find_path` can route through it and the path page shows it.
- Whoever runs the pipeline reaches the model the same way the API does: a Modal login in the
  workspace that deployed `prospect-faces`.

## Non-goals

- Headshots for connector people found only through OpenAlex (no page to scrape).
- A users-without-author_id story: a profile with only `anchor_author_id` gets `user_links` rows but
  no path edge, because paths start at an author id.
- Recalibrating the match threshold by measurement. Marc set 0.7 from the ten-researcher run; the gallery this fills is what a fuller
  recalibration needs.

## Approaches

1. **Scrape in `graph.py` enrich.** The LLM already reads the homepage; ask it for the photo URL
   too. Dropped: it would spend LLM tokens on a URL a parser finds for free, and the enrich step
   runs before the candidate has an `author_id` to key the gallery row.
2. **A `headshots` node in `connect.py`.** After `route`, for each candidate with an `author_id`
   and a page, fetch the page with httpx, pick likely portrait images with the stdlib HTML parser,
   embed them through the deployed model, keep the ones with exactly one clear face
   (`faces.core.pick_gallery_face`), upsert `researcher_faces`. Chosen: one place makes links, the
   thresholds stay in `faces/core.py`, and a Modal outage or missing login skips the step without
   failing the run.
3. **A separate gallery job over all 5.7k researchers.** Dropped for now: it needs a page per
   researcher that the data does not hold; the pipeline only has pages for candidates.

## Decisions

- `hop_probability('photo', probability, ...)` returns the stored probability (the match's
  similarity), 0.5 if absent. `link_edges` accepts `probability` and writes it to both edge tables.
- `POST /photos` writes the `photo` edges when the uploader has `profiles.author_id`, with the
  researcher as `a` (on the map) and the user as `b`.
- Image choice is a heuristic (og:image, then `<img>` whose src/alt/class names the surname or a
  portrait word; logos, icons, SVG and GIF skipped), capped at four images over three pages. The
  model is the real filter.
- Pipeline dependencies gain `modal` and `numpy`; `faces.core` is imported from `backend/`.
