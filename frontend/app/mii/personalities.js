/**
 * Ten fixed figures. Every person in the atlas gets ONE of these, so the set has to span the
 * room: pick by the strongest visible trait, not by resemblance. `features` are drawn in ink on
 * a body of `color`; see build.js for what each feature name draws.
 */
export const INK = "#242922";
export const PERSONALITIES = [
  { id: "professor", name: "The Professor", color: "#5b7a9a", features: ["round-glasses", "side-tufts"] },
  { id: "scholar", name: "The Scholar", color: "#8a5a7c", features: ["bob"] },
  { id: "explorer", name: "The Explorer", color: "#6f8f6b", features: ["short-curls", "sunglasses"] },
  { id: "thinker", name: "The Thinker", color: "#b8744f", features: ["hair", "beard"] },
  { id: "maker", name: "The Maker", color: "#c9a227", features: ["swept-back", "headphones"] },
  { id: "guide", name: "The Guide", color: "#4f8a8b", features: ["scarf"] },
  { id: "analyst", name: "The Analyst", color: "#3d5a80", features: ["taper", "square-glasses"] },
  { id: "connector", name: "The Connector", color: "#c26d7a", features: ["ponytail"] },
  { id: "newcomer", name: "The Newcomer", color: "#7f9a4f", features: ["curls"] },
  { id: "veteran", name: "The Veteran", color: "#a8553a", features: ["grey-hair", "moustache"] },
];

// Twenty extra characters for comparing finishes. Deterministic combinations, no two alike.
const COLORS = ["#5b7a9a", "#8a5a7c", "#6f8f6b", "#b8744f", "#c9a227", "#4f8a8b", "#3d5a80", "#c26d7a", "#7f9a4f", "#a8553a", "#6b6f9a", "#9a7f5b", "#5b9a8a", "#9a5b5b", "#7a8a5b", "#5b6f8a", "#b89a4f", "#8a6f9a", "#6f9a9a", "#9a6f4f"];
const HEADS = [["hair"], ["bob"], ["ponytail"], ["curls"], ["swept-back"], ["taper"], ["side-tufts"], ["hair", "bow-tie"], ["scarf"], ["grey-hair"], ["long"], ["taper", "tie"], ["braids"], ["wavy-bob"], [], ["grey-hair", "space-buns"], ["side-swept"], ["short-curls"], ["bangs-long"], ["short-curls", "necklace"]];
const EXTRAS = [[], ["round-glasses"], ["square-glasses"], ["beard"], ["moustache"], ["headphones"], ["round-glasses", "beard"], ["square-glasses", "moustache"], ["headphones", "round-glasses"], []];
export const SAMPLES = HEADS.map((head, i) => ({ id: `sample-${String(i + 1).padStart(2, "0")}`, name: `Sample ${i + 1}`, color: COLORS[i], features: [...head, ...EXTRAS[(i * 7) % EXTRAS.length]] }));

/**
 * Catalog of parts. Any part goes on any figure; the two hair lists are only grouped by the
 * look they are usually read as. Sheets at /mii?sheet=accessories|hair-f|hair-m show one each.
 */
export const CATALOG = {
  accessories: ["round-glasses", "square-glasses", "sunglasses", "headphones", "bow-tie", "necklace", "scarf", "tie", "earrings", "monocle"],
  "hair-f": ["bob", "long", "bangs-long", "side-swept", "wavy-bob", "space-buns", "ponytail", "braids", "curls", "curly-bob"],
  "hair-m": ["hair", "taper", "swept-back", "short-swept", "short-curls", "medium", "side-tufts", "receding", "fringe", "curtains"],
};
// Accessories are shown on the hairstyles they most need to coexist with.
const PAIR = ["bangs-long", "bob", "curls", "wavy-bob", "hair", "long", "long", "taper", "bob", "side-tufts"];
export const catalogFigures = (kind) => CATALOG[kind].map((part, i) => ({ id: `${kind}-${part}`, name: part, color: COLORS[(i * 3) % COLORS.length], features: kind === "accessories" ? [PAIR[i], part] : [part] }));

/** Photo → personality is a classification. Ask for one id; the model sees this list. */
export const PHOTO_PROMPT = `Choose the ONE figure that best matches the person's most visible trait and reply with its id only.
${PERSONALITIES.map(p => `${p.id}: ${p.features.join(" + ")}`).join("\n")}
Judge hair, glasses, facial hair and head coverings only. Never infer identity or ethnicity.`;
