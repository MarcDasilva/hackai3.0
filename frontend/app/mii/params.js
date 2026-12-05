/**
 * The whole Mii is this flat record. SPEC is the single source of truth: the editor
 * draws one control per row, build.js reads the same keys, and toJsonSchema() turns
 * it into the structured-output schema a vision model fills from a photo — add a
 * feature here and every layer picks it up. Continuous values are ALWAYS 0..1.
 */

// Monk Skin Tone scale, 10 steps — broader than Fitzpatrick at the dark end.
export const SKIN = ["#f6ede4", "#f3e7db", "#f7ead0", "#eadaba", "#d7bd96", "#a07e56", "#825c43", "#604134", "#3a312a", "#292420"];
export const HAIR_COLOR = ["#1b1a1d", "#3b2a1e", "#5c4030", "#7a3b22", "#a7462a", "#c48a4e", "#d9b57a", "#ecd7a6", "#a9a7a3", "#e8e6e1"];
export const EYE_COLOR = ["#2d1b12", "#5a3a24", "#7a6a3a", "#4f7a4a", "#4a7ab0", "#7d8794"];
export const CLOTH = ["#dc552b", "#242922", "#2f4f6f", "#6b8f71", "#c9a227", "#8a4b7a", "#fdfdf9", "#7a5c3a", "#b23a48", "#4a6fa5"];

export const SPEC = [
  // [key, kind, options | null, group]
  ["skin", "palette", SKIN, "Face"],
  ["faceShape", "pick", ["round", "oval", "long", "square", "heart", "wide"], "Face"],
  ["faceWidth", "range", null, "Face"],
  ["faceLength", "range", null, "Face"],
  ["earSize", "range", null, "Face"],

  ["hair", "pick", ["bald", "buzz", "crop", "side part", "bob", "long", "afro", "coils", "locs", "braids", "bun", "ponytail", "spiky"], "Hair"],
  ["hairColor", "palette", HAIR_COLOR, "Hair"],
  ["hairVolume", "range", null, "Hair"],
  ["headwear", "pick", ["none", "hijab", "turban", "kippah", "beanie", "cap"], "Hair"],
  ["headwearColor", "palette", CLOTH, "Hair"],

  ["eyeShape", "pick", ["oval", "almond", "narrow", "sleepy", "upturned", "downturned"], "Eyes"],
  ["eyeColor", "palette", EYE_COLOR, "Eyes"],
  ["eyeSize", "range", null, "Eyes"],
  ["eyeSpacing", "range", null, "Eyes"],
  ["eyeY", "range", null, "Eyes"],
  ["eyeTilt", "range", null, "Eyes"],
  ["browShape", "pick", ["straight", "arched", "thick", "thin"], "Eyes"],
  ["browY", "range", null, "Eyes"],
  ["browTilt", "range", null, "Eyes"],
  ["glasses", "pick", ["none", "round", "square"], "Eyes"],

  ["noseShape", "pick", ["button", "narrow", "wide", "aquiline", "flat"], "Nose"],
  ["noseSize", "range", null, "Nose"],
  ["noseWidth", "range", null, "Nose"],
  ["noseY", "range", null, "Nose"],

  ["mouthShape", "pick", ["line", "smile", "grin", "open", "pout", "frown"], "Mouth"],
  ["lipFullness", "range", null, "Mouth"],
  ["mouthWidth", "range", null, "Mouth"],
  ["mouthY", "range", null, "Mouth"],
  ["facialHair", "pick", ["none", "stubble", "mustache", "goatee", "beard"], "Mouth"],

  ["shirt", "palette", CLOTH, "Body"],
];

export const DEFAULTS = Object.fromEntries(SPEC.map(([k, kind]) => [k, kind === "range" ? 0.5 : 0]));

export const toJsonSchema = () => ({
  type: "object",
  additionalProperties: false,
  required: SPEC.map(([k]) => k),
  properties: Object.fromEntries(SPEC.map(([k, kind, opts]) => [k,
    kind === "range" ? { type: "number", minimum: 0, maximum: 1 }
    : kind === "pick" ? { type: "integer", description: opts.map((o, i) => `${i}=${o}`).join(", ") }
    : { type: "integer", minimum: 0, maximum: opts.length - 1 }])),
});

/** Prompt for the photo → params step. Model returns one object matching toJsonSchema(). */
export const PHOTO_PROMPT = `Describe this person's face as a stylized avatar. Return ONLY the JSON object.
Ranges are 0..1 relative to a typical adult face (0.5 = average). Skin uses the 10-step Monk scale (0 lightest).
Pick the closest hair texture and headwear; never guess ethnicity, only visible features.`;

const p = (over) => ({ ...DEFAULTS, ...over });
export const PRESETS = [
  { id: "amara", name: "Amara", params: p({ skin: 8, faceShape: 1, hair: 6, hairColor: 0, hairVolume: 0.8, eyeShape: 1, eyeColor: 0, noseShape: 2, noseWidth: 0.7, mouthShape: 1, lipFullness: 0.75, shirt: 4 }) },
  { id: "kenji", name: "Kenji", params: p({ skin: 3, faceShape: 3, hair: 12, hairColor: 0, eyeShape: 2, eyeColor: 0, eyeTilt: 0.6, browShape: 0, noseShape: 4, noseSize: 0.45, mouthShape: 0, mouthWidth: 0.45, shirt: 2 }) },
  { id: "priya", name: "Priya", params: p({ skin: 5, faceShape: 1, hair: 9, hairColor: 0, hairVolume: 0.7, eyeShape: 1, eyeColor: 0, eyeSize: 0.65, browShape: 2, browY: 0.45, noseShape: 1, mouthShape: 1, lipFullness: 0.6, shirt: 5 }) },
  { id: "liam", name: "Liam", params: p({ skin: 1, faceShape: 2, hair: 2, hairColor: 4, eyeShape: 0, eyeColor: 4, browShape: 3, noseShape: 3, noseSize: 0.65, mouthShape: 0, facialHair: 1, shirt: 3 }) },
  { id: "fatima", name: "Fatima", params: p({ skin: 4, faceShape: 0, hair: 5, hairColor: 1, headwear: 1, headwearColor: 2, eyeShape: 1, eyeColor: 1, eyeSize: 0.6, browShape: 1, noseShape: 1, noseSize: 0.5, mouthShape: 1, lipFullness: 0.55, shirt: 6 }) },
  { id: "mateo", name: "Mateo", params: p({ skin: 5, faceShape: 3, hair: 10, hairColor: 1, eyeShape: 4, eyeColor: 1, browShape: 2, noseShape: 3, mouthShape: 1, mouthWidth: 0.65, facialHair: 4, shirt: 0 }) },
  { id: "mei", name: "Mei", params: p({ skin: 2, faceShape: 4, hair: 4, hairColor: 0, eyeShape: 2, eyeColor: 0, eyeSpacing: 0.6, browShape: 3, browY: 0.6, noseShape: 4, noseWidth: 0.4, mouthShape: 4, lipFullness: 0.5, glasses: 1, shirt: 9 }) },
  { id: "harpreet", name: "Harpreet", params: p({ skin: 6, faceShape: 2, hair: 0, headwear: 2, headwearColor: 0, eyeShape: 3, eyeColor: 0, browShape: 2, noseShape: 3, noseSize: 0.7, mouthShape: 0, facialHair: 4, hairColor: 0, shirt: 1 }) },
  { id: "tane", name: "Tāne", params: p({ skin: 6, faceShape: 5, faceWidth: 0.7, hair: 7, hairColor: 0, hairVolume: 0.5, eyeShape: 5, eyeColor: 1, browShape: 2, browTilt: 0.4, noseShape: 2, noseWidth: 0.85, mouthShape: 2, lipFullness: 0.7, facialHair: 3, shirt: 7 }) },
  { id: "sofia", name: "Sofia", params: p({ skin: 0, faceShape: 1, hair: 11, hairColor: 6, hairVolume: 0.6, eyeShape: 0, eyeColor: 3, eyeSize: 0.6, browShape: 1, noseShape: 0, noseSize: 0.4, mouthShape: 1, lipFullness: 0.6, glasses: 2, earSize: 0.4, shirt: 8 }) },
];
