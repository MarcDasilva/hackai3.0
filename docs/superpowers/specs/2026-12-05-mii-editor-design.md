# Figures: design

Ten fixed pictogram figures for Prospect, one assigned to each researcher. Restroom-sign
simplicity: a sphere head, a slab torso, two dot eyes, and one or two defining features in ink.

## Intent

Give every researcher in the atlas a friendly, consistent marker that reads at thumbnail size
and can be assigned from a single photo without an artist.

## Goals and non-goals

- Goals: instantly readable at 56 px; a small fixed set that still spans a room; exportable as
  standard glTF.
- Non-goals: likeness, per-person customisation, bodies below the torso, animation.
- Anti-goal: anything that guesses ethnicity. Assignment looks at hair, glasses, facial hair and
  head coverings only.

## Approaches considered

1. **Parametric Mii-style editor** (built first, then dropped). Thirty sliders and picks, flat
   face decals, hair lumps, bop-bag body. Expressive but every output read as generic 3D rather
   than a designed icon, and per-person tuning was the wrong unit of work.
2. **Ten fixed pictogram figures (chosen).** One colour per figure, ink features, no face beyond
   two dots. Assignment is a classification, not a reconstruction. Trade-off: two people can share
   a figure; that is acceptable for a map marker.

## How it works

- `frontend/app/mii/personalities.js` lists the ten figures (id, name, colour, feature names), the
  parts catalog (ten accessories, two hair sets of ten), and `PHOTO_PROMPT` for the photo step.
- `frontend/app/mii/build.js` builds a figure: sphere head, lathe torso scaled to a slab, two ink
  ovals pressed onto the head, then one block per feature name. Hair is ONE smooth surface per
  style: a height field over an ellipsoid whose coverage ends in a rounded lip, so hairlines,
  fringes and cut ends are continuous curves. Long styles are a single helmet ellipsoid extended
  downward. Accessories read the hair radius so hats, bands and headphones sit on the hair; hats
  clip hair to below the brim and the scarf hides it.
- `FINISHES` in the same file holds material, palette and light-rig recipes. Felt is the default
  and the shipped one; the others remain selectable in the gallery for comparison.
- `frontend/scripts/export-miis.mjs` writes `frontend/public/miis/<id>.glb` for the ten
  personalities and `personalities.json`. Run with `npm run miis`.
- `frontend/app/mii/gallery.js` is the page at `/mii`: one live figure, thumbnails, finish
  select, two arrow controls that cycle the figure's hair and accessory through the catalog,
  download as glb. `?who=<id>&shot=1` renders only the canvas; `?sheet=<kind>&cols=<n>`
  lays out a whole set in one scene for contact sheets.

## Photo to figure

Not wired. One vision-model call with `PHOTO_PROMPT` returns an id. Needs an API key and a
server route, both to be authorised.
