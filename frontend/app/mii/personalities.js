/**
 * Ten fixed figures. Every person in the atlas gets ONE of these, so the set has to span the
 * room: pick by the strongest visible trait, not by resemblance. `features` are drawn in ink on
 * a body of `color`; see build.js for what each feature name draws.
 */
export const INK = "#242922";
export const PERSONALITIES = [
  { id: "professor", name: "The Professor", color: "#5b7a9a", features: ["round-glasses", "side-tufts"] },
  { id: "scholar", name: "The Scholar", color: "#8a5a7c", features: ["hair", "bun"] },
  { id: "explorer", name: "The Explorer", color: "#6f8f6b", features: ["cap"] },
  { id: "thinker", name: "The Thinker", color: "#b8744f", features: ["hair", "beard"] },
  { id: "maker", name: "The Maker", color: "#c9a227", features: ["hair", "quiff", "headphones"] },
  { id: "guide", name: "The Guide", color: "#4f8a8b", features: ["scarf"] },
  { id: "analyst", name: "The Analyst", color: "#3d5a80", features: ["hair", "flat-top", "square-glasses"] },
  { id: "connector", name: "The Connector", color: "#c26d7a", features: ["hair", "ponytail"] },
  { id: "newcomer", name: "The Newcomer", color: "#7f9a4f", features: ["curls"] },
  { id: "veteran", name: "The Veteran", color: "#a8553a", features: ["grey-hair", "moustache"] },
];

// Twenty extra characters for comparing finishes. Deterministic combinations, no two alike.
const COLORS = ["#5b7a9a", "#8a5a7c", "#6f8f6b", "#b8744f", "#c9a227", "#4f8a8b", "#3d5a80", "#c26d7a", "#7f9a4f", "#a8553a", "#6b6f9a", "#9a7f5b", "#5b9a8a", "#9a5b5b", "#7a8a5b", "#5b6f8a", "#b89a4f", "#8a6f9a", "#6f9a9a", "#9a6f4f"];
const HEADS = [["hair"], ["hair", "bun"], ["hair", "ponytail"], ["curls"], ["hair", "quiff"], ["hair", "flat-top"], ["side-tufts"], ["cap"], ["scarf"], ["grey-hair"], ["bob"], ["beanie"], ["hair", "braids"], ["hair", "bob"], [], ["grey-hair", "bun"], ["hair", "side-part"], ["curls-short"], ["hair", "bangs"], ["beanie", "curls-short"]];
const EXTRAS = [[], ["round-glasses"], ["square-glasses"], ["beard"], ["moustache"], ["headphones"], ["round-glasses", "beard"], ["square-glasses", "moustache"], ["headphones", "round-glasses"], []];
export const SAMPLES = HEADS.map((head, i) => ({ id: `sample-${String(i + 1).padStart(2, "0")}`, name: `Sample ${i + 1}`, color: COLORS[i], features: [...head, ...EXTRAS[(i * 7) % EXTRAS.length]] }));

/** Photo → personality is a classification. Ask for one id; the model sees this list. */
export const PHOTO_PROMPT = `Choose the ONE figure that best matches the person's most visible trait and reply with its id only.
${PERSONALITIES.map(p => `${p.id}: ${p.features.join(" + ")}`).join("\n")}
Judge hair, glasses, facial hair and head coverings only. Never infer identity or ethnicity.`;
