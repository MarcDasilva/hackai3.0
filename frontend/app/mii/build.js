import * as T from "three";
import { INK, PERSONALITIES, SAMPLES, CATALOG, catalogFigures } from "./personalities.js";

// Restroom-sign figure: sphere head, slab torso, two dot eyes, ink features. No beard: rejected in review. Head radius is 1.
// A FINISH decides materials, palette treatment, light rig and ground; geometry stays the same so
// the set keeps one silhouette language whatever finish ships.
const PI = Math.PI;
const PAPER = "#ece9df", ORANGE = "#dc552b";

/** Finish knobs. body/ink: material recipe. palette: how person.color is used. rig: light setup. */
export const FINISHES = [
  { id: "felt", name: "Felt", note: "Fabric sheen, fully matte, softest light", body: { physical: true, roughness: 1, sheen: 1, sheenRoughness: 0.85 }, ink: { physical: true, roughness: 1, sheen: 0.6, sheenRoughness: 0.9 }, rig: "soft", env: 0.5, shadow: true },
  { id: "clay", name: "Studio clay", note: "Matte clay, three-point studio light, soft contact shadow", body: { roughness: 0.95 }, ink: { roughness: 0.9 }, rig: "studio", env: 0.45, shadow: true },
  { id: "vinyl", name: "Vinyl toy", note: "Glossy clearcoat like a designer toy, strong environment reflections", body: { physical: true, roughness: 0.4, clearcoat: 1, clearcoatRoughness: 0.12 }, ink: { physical: true, roughness: 0.35, clearcoat: 1, clearcoatRoughness: 0.1 }, rig: "studio", env: 1.1, shadow: true },
  { id: "plastic", name: "Soft plastic", note: "Satin plastic, light clearcoat, rim light for separation", body: { physical: true, roughness: 0.6, clearcoat: 0.35, clearcoatRoughness: 0.5 }, ink: { physical: true, roughness: 0.55, clearcoat: 0.35, clearcoatRoughness: 0.5 }, rig: "rim", env: 0.8, shadow: true },
  { id: "ceramic", name: "Glazed ceramic", note: "Off-white glazed body, the personality colour moves to the features", palette: "ceramic", body: { physical: true, roughness: 0.28, clearcoat: 0.9, clearcoatRoughness: 0.2 }, ink: { physical: true, roughness: 0.4, clearcoat: 0.6, clearcoatRoughness: 0.3 }, rig: "studio", env: 1.0, shadow: true },
  { id: "editorial", name: "Editorial", note: "Paper-toned body, ink features, personality colour as a disc behind", palette: "paper", body: { roughness: 0.9 }, ink: { roughness: 0.85 }, rig: "studio", env: 0.5, shadow: true, disc: true },
  { id: "pastel", name: "Pastel two-tone", note: "Lightened palette, head one step lighter than torso", palette: "pastel", body: { roughness: 0.75 }, ink: { roughness: 0.8 }, rig: "soft", env: 0.9, shadow: true },
  { id: "brand", name: "Single brand colour", note: "Every figure in the site orange; only the features differ", palette: "brand", body: { roughness: 0.9 }, ink: { roughness: 0.85 }, rig: "studio", env: 0.5, shadow: true },
  { id: "pedestal", name: "Pedestal", note: "Glossy figure standing on a darker disc, coin-like", body: { physical: true, roughness: 0.45, clearcoat: 0.6, clearcoatRoughness: 0.25 }, ink: { physical: true, roughness: 0.4, clearcoat: 0.6, clearcoatRoughness: 0.25 }, rig: "studio", env: 0.9, shadow: true, pedestal: true },
  { id: "dark", name: "Dark mode", note: "Dark background, glossy body, strong rim light", background: "#1b1d1a", body: { physical: true, roughness: 0.4, clearcoat: 0.8, clearcoatRoughness: 0.2 }, ink: { roughness: 0.6 }, rig: "rim", env: 1.0, shadow: true },
];

const cache = new Map();
const geo = (Cls, ...a) => { const k = Cls.name + a.join(); if (!cache.has(k)) cache.set(k, new Cls(...a)); return cache.get(k); };
const material = (color, { physical, ...r }) => physical ? new T.MeshPhysicalMaterial({ color, metalness: 0, sheenColor: new T.Color(color).lerp(new T.Color("#ffffff"), 0.4), ...r }) : new T.MeshStandardMaterial({ color, metalness: 0, ...r });
const mesh = (g, m, s = [1, 1, 1], pos = [0, 0, 0], rot = [0, 0, 0]) => { const o = new T.Mesh(g, m); o.scale.set(...s); o.position.set(...pos); o.rotation.set(...rot); return o; };
const sphere = (m, s, pos, rot) => mesh(geo(T.SphereGeometry, 1, 48, 32), m, s, pos, rot);
const capsule = (m, r, len, pos, rot) => mesh(geo(T.CapsuleGeometry, r, len, 8, 24), m, [1, 1, 1], pos, rot);
const torus = (m, r, tube, arc, pos, rot, seg = 40) => mesh(geo(T.TorusGeometry, r, tube, 12, seg, arc), m, [1, 1, 1], pos, rot);
const shell = (m, r, phi0, phiLen, th0, thLen, s, pos, rot) => mesh(geo(T.SphereGeometry, r, 48, 28, phi0, phiLen, th0, thLen), m, s, pos, rot);
// Torso profile, bottom → top (LatheGeometry winds outward for that order only).
const TORSO = [[0.001, -4.2], [0.9, -4.2], [1.02, -4.05], [1.14, -3.2], [1.3, -2.2], [1.36, -1.75], [1.22, -1.4], [0.8, -1.26], [0.001, -1.22]];
const torsoGeo = () => geo(class TorsoGeometry extends T.LatheGeometry { constructor() { super(new T.SplineCurve(TORSO.map(([x, y]) => new T.Vector2(x, y))).getPoints(72), 64); } });
// Torso front z at height y (profile x × the 0.6 depth scale); torso accessories sit just off it.
const torsoZ = (y) => { for (let i = 1; i < TORSO.length; i++) { const [x0, y0] = TORSO[i - 1], [x1, y1] = TORSO[i]; if (y <= y1) return 0.6 * (x0 + (x1 - x0) * (y - y0) / (y1 - y0)); } return 0.6 * TORSO.at(-1)[0]; };
const onHead = (x, y, out = 0) => [x, y, Math.sqrt(Math.max(0, 1 - x * x - y * y)) + out];
/**
 * Hair as ONE smooth surface: a height field over an ellipsoid. Coverage is 1 inside the
 * hairline and falls off through a quarter-round lip, so every edge is rounded, never cut.
 * yFront/ySide/yBack: where the hairline sits on the base; top: optional upper hairline
 * (balding); phi: angular range (curtains); sweep: asymmetric fringe; dip: middle part;
 * bump: soft curl texture; flare: thicker toward the ends; pomp: volume at the front top.
 */
const hairShell = (m, o) => {
  const { S = [1.02, 1.0, 1.02], c = [0, 0.02, -0.02], yFront = 0.48, ySide = -0.05, yBack = -0.55, top = null, phi = [0, PI * 2], thick = 0.07, sweep = 0, dip = 0, bump = 0, flare = 0, pomp = 0, open = 0.55 } = o;
  const [sx, sy, sz] = S, NP = 128, NT = 96, W = 0.12, W2 = 0.1;
  const th = (y) => Math.acos(Math.max(-1, Math.min(1, (y - c[1]) / sy)));
  const tF = th(yFront), tS = th(ySide), tB = th(yBack), tTop = top == null ? -1 : th(top);
  const lip = (d) => d >= W ? 1 : d <= 0 ? -1 : Math.sqrt(1 - (1 - d / W) ** 2);
  const pos = new Float32Array((NP + 1) * (NT + 1) * 3), idx = [];
  for (let i = 0; i <= NP; i++) for (let j = 0; j <= NT; j++) {
    const ph = phi[0] + (i / NP) * (phi[1] - phi[0]), t = (j / NT) * PI;
    const cph = Math.cos(ph), sph = Math.sin(ph), front = Math.max(0, cph);
    // Hairline: front value inside the face opening (|phi| < open), side value beside the face, back value behind.
    const aph = Math.abs(ph > PI ? ph - 2 * PI : ph), sm = (e0, e1, x) => { const u = Math.min(1, Math.max(0, (x - e0) / (e1 - e0))); return u * u * (3 - 2 * u); };
    let hl = tF + (tS - tF) * sm(open, open + 0.55, aph) + (tB - tS) * sm(PI * 0.6, PI, aph) + sweep * sph * front;
    hl -= dip * Math.exp(-(((ph > PI ? ph - 2 * PI : ph) / 0.3) ** 2));
    let k = Math.min(lip(hl - t), top == null ? 1 : lip(t - tTop));
    if (phi[1] - phi[0] < PI * 2) k = Math.min(k, lip((ph - phi[0]) * 0.9), lip((phi[1] - ph) * 0.9));
    let r;
    // Past the lip the surface dives into the head over W2 so the hairline is a smooth curve, not stairs.
    if (k < 0) { const d = Math.max(t - hl, top == null ? -Infinity : tTop - t); r = d >= W2 ? 0.5 : 1.005 - 0.505 * (1 - Math.cos((d / W2) * PI)) / 2; /* inner surface sits deep inside head and neck, never visible through the face opening */ } else {
      let tk = thick * (1 + flare * Math.max(0, 1 - Math.max(0, hl - t) / 0.5));
      tk += pomp * front * Math.exp(-(((t - 0.25 * PI) / 0.3) ** 2));
      tk += bump * (0.5 + 0.5 * Math.sin(ph * 7) * Math.sin(t * 9 + ph));
      r = 1.005 + tk * k;
    }
    const n = (i * (NT + 1) + j) * 3, st = Math.sin(t);
    pos[n] = c[0] + sx * r * st * sph; pos[n + 1] = c[1] + sy * r * Math.cos(t); pos[n + 2] = c[2] + sz * r * st * cph;
    if (i < NP && j < NT) { const a0 = i * (NT + 1) + j, b0 = a0 + NT + 1; idx.push(a0, a0 + 1, b0, a0 + 1, b0 + 1, b0); }
  }
  const g = new T.BufferGeometry(); g.setAttribute("position", new T.BufferAttribute(pos, 3)); g.setIndex(idx); g.computeVertexNormals();
  return new T.Mesh(g, m);
};
// Hairstyles: each is one or two shells. Crown = sphere base; curtains = tall base, back and sides only.
const CROWN = { yFront: 0.48, ySide: -0.05, yBack: -0.55 };
// Long styles are ONE helmet: an ellipsoid a little larger than the head, extended downward, so
// the bob/long mass and the fringe are the same surface — no separate curtain pieces.
const helmet = (len, extra = {}) => ({ S: [1.1, len, 1.1], c: [0, 1.1 - len, -0.05], yFront: 0.48, ySide: 0.6 - len, yBack: 0.45 - len, thick: 0.03, open: 0.8, ...extra });
export const HAIR = {
  "crop": [CROWN],
  "bob": [helmet(1.14)],
  "long": [helmet(1.42)],
  "bangs-long": [helmet(1.42, { yFront: 0.3 })],
  "wavy-bob": [helmet(1.16, { bump: 0.025 })],
  "curly-bob": [helmet(1.16, { S: [1.13, 1.16, 1.13], bump: 0.04, open: 0.85 })],
  "side-swept": [{ yFront: 0.34, ySide: -0.3, yBack: -0.6, sweep: 0.42, thick: 0.08 }],
  "taper": [{ yFront: 0.5, ySide: 0.15, yBack: -0.3, thick: 0.06 }],
  "swept-back": [{ yFront: 0.56, ySide: -0.05, yBack: -0.55, pomp: 0.16 }],
  "short-swept": [{ yFront: 0.36, ySide: -0.05, yBack: -0.55, sweep: 0.3 }],
  "short-curls": [{ ...CROWN, bump: 0.05, thick: 0.08 }],
  "medium": [{ yFront: 0.45, ySide: -0.45, yBack: -0.8, thick: 0.1 }],
  "receding": [{ yFront: 0.78, ySide: 0.0, yBack: -0.5 }],
  "fringe": [{ yFront: 0.27, ySide: -0.1, yBack: -0.55, thick: 0.08 }],
  "curtains": [{ yFront: 0.22, ySide: -0.2, yBack: -0.6, dip: 0.32, thick: 0.08 }],
};
/** Eye half-extents [x, y, z] in head units; the stage scales from these when blinking. */
export const EYE = [0.15, 0.235, 0.05];
export const EYE_N = 2.6; // superellipse exponent chosen in review: a broader top and bottom than an ellipse, same width and height
/** Unit superellipsoid: superellipse (exponent n) in XY, round in Z. Drop-in for the eye's sphere. */
const superEye = (n) => geo(class SuperEyeGeometry extends T.BufferGeometry {
  constructor(n) {
    super(); const NU = 64, NV = 24, pos = [], idx = [], sp = (c) => Math.sign(c) * Math.abs(c) ** (2 / n);
    for (let i = 0; i <= NU; i++) for (let j = 0; j <= NV; j++) {
      const u = (i / NU) * PI * 2, v = -PI / 2 + (j / NV) * PI, cv = Math.cos(v);
      pos.push(sp(Math.cos(u)) * cv, sp(Math.sin(u)) * cv, Math.sin(v));
      if (i < NU && j < NV) { const a0 = i * (NV + 1) + j, b0 = a0 + NV + 1; idx.push(a0, b0, a0 + 1, a0 + 1, b0, b0 + 1); }
    }
    this.setAttribute("position", new T.Float32BufferAttribute(pos, 3)); this.setIndex(idx); this.computeVertexNormals();
  }
}, n);
export const EYE_LIFT = 0.03;
export const FLOOR = -4.2; // world y of the torso base before g.position.y is applied

export function buildFigure(person, finish = FINISHES[0]) {
  const c = new T.Color(person.color), lighter = (k) => "#" + c.clone().lerp(new T.Color("#ffffff"), k).getHexString();
  const bodyHex = finish.palette === "ceramic" ? "#f3efe6" : finish.palette === "paper" ? PAPER : finish.palette === "brand" ? ORANGE : finish.palette === "pastel" ? lighter(0.18) : person.color;
  const inkHex = finish.palette === "ceramic" ? person.color : INK;
  const body = material(bodyHex, finish.body), head = finish.palette === "pastel" ? material(lighter(0.34), finish.body) : body;
  const ink = material(inkHex, finish.ink), grey = material(finish.palette === "ceramic" ? lighter(0.3) : "#9a9a94", finish.ink);
  const g = new T.Group(), add = (o) => { g.add(o); return o; };
  add(sphere(head, [1, 1, 1]));
  add(mesh(torsoGeo(), body, [1, 1, 0.6]));
  // Eyes: one plain tall oval each (width : height ≈ 2 : 3). `eyePart` records the rest offset so the
  // animated stage can move and blink it; see avatar-stage.js.
  // Unlit: a lit squashed sphere shades like a pebble and stops reading as a flat oval.
  const eyeInk = new T.MeshBasicMaterial({ color: inkHex });
  for (const side of [-1, 1]) {
    // Lifted off the surface by EYE_LIFT so the full outline clears the head's curve at every tilt.
    const eye = add(mesh(superEye(EYE_N), eyeInk, EYE, onHead(side * 0.33, 0.05, EYE_LIFT)));
    eye.userData.eye = true; eye.userData.eyePart = { side, dx: 0, dy: 0, out: EYE_LIFT, sx: EYE[0], sy: EYE[1], rz: 0 };
  }

  const F = new Set(person.features), hair = F.has("grey-hair") ? grey : ink;
  // Hair: every named style is a smooth shell (see HAIR). Add-ons below ride on a crop crown.
  const HELMETS = ["bob", "long", "bangs-long", "wavy-bob", "curly-bob"], helmetOn = HELMETS.some(k => F.has(k));
  const shells = Object.keys(HAIR).filter(k => F.has(k)).flatMap(k => HAIR[k]);
  if (["hair", "grey-hair", "ponytail", "braids", "space-buns"].some(k => F.has(k))) shells.push(CROWN);
  // Scarf covers the hair entirely; anything else poking out reads wrong.
  if (!F.has("scarf")) for (const o of shells) add(hairShell(hair, o));
  const hairR = helmetOn ? 1.12 : shells.length ? 1.04 : 1.0; // where accessories meet the outer surface
  if (F.has("side-tufts")) for (const side of [-1, 1]) add(sphere(ink, [0.26, 0.24, 0.42], [side * 0.92, 0.25, -0.15]));
  if (F.has("space-buns")) for (const side of [-1, 1]) add(sphere(ink, [0.32, 0.32, 0.32], [side * 0.82, 0.95, -0.2]));
  if (F.has("ponytail")) { add(sphere(ink, [0.26, 0.26, 0.26], [0, 0.55, -0.95])); add(capsule(ink, 0.16, 1.0, [0, -0.25, -1.05], [0.12, 0, 0])); }
  if (F.has("braids")) for (const side of [-1, 1]) for (let i = 0; i < 3; i++) add(sphere(ink, [0.16, 0.19, 0.16], [side * 0.9, -0.3 - i * 0.34, -0.1]));
  if (F.has("curls")) add(sphere(ink, [1.32, 1.3, 1.3], [0, 0.12, -0.5]));
  if (F.has("moustache")) add(capsule(grey, 0.075, 0.5, [0, -0.3, 0.97], [0, 0, PI / 2])); // flat bar: an arc reads as a mouth on a noseless face
  if (F.has("round-glasses") || F.has("square-glasses")) {
    const square = F.has("square-glasses");
    for (const side of [-1, 1]) add(square ? torus(ink, 0.36, 0.034, PI * 2, onHead(side * 0.33, 0.05, 0.1), [0, side * 0.3, PI / 4], 4) : torus(ink, 0.32, 0.034, PI * 2, onHead(side * 0.33, 0.05, 0.1), [0, side * 0.3, 0]));
    add(mesh(geo(T.BoxGeometry, 1, 1, 1), ink, [0.1, 0.034, 0.03], onHead(0, 0.08, 0.1)));
  }
  if (F.has("headphones")) { const k = helmetOn ? 1.08 : 1; add(torus(ink, 1.12 * k, 0.06, PI, [0, 0.05, 0], [0, 0, 0])); for (const side of [-1, 1]) add(mesh(geo(T.CylinderGeometry, 0.24, 0.24, 0.14, 32), ink, [1, 1, 1], [side * 1.08 * k, 0.0, 0], [0, 0, PI / 2])); }
  // Accessories.
  if (F.has("sunglasses")) { for (const side of [-1, 1]) add(sphere(ink, [0.34, 0.26, 0.05], onHead(side * 0.34, 0.05, 0.08), [0, side * 0.3, 0])); add(mesh(geo(T.BoxGeometry, 1, 1, 1), ink, [0.1, 0.04, 0.03], onHead(0, 0.08, 0.1))); }
  if (F.has("earrings")) for (const side of [-1, 1]) add(torus(ink, 0.15, 0.035, PI * 2, [side * (helmetOn ? 0.98 : 1.0), -0.42, helmetOn ? 0.5 : 0.05], [0, PI / 2, 0])); // in front of the hair when hair covers the ears
  // Torso accessories sit on the slab front and are tagged so an animated stage keeps them on the
  // body when it re-parents the head (see avatar-stage.js) — otherwise they swing with the head.
  const onTorso = (o) => { o.userData.torso = true; return o; };
  const addT = (o) => onTorso(add(o));
  if (F.has("bow-tie")) { const z = torsoZ(-1.5); for (const side of [-1, 1]) addT(sphere(ink, [0.2, 0.13, 0.07], [side * 0.19, -1.5, z + 0.05], [0, 0, side * 0.25])); addT(sphere(ink, [0.07, 0.07, 0.07], [0, -1.5, z + 0.08])); }
  if (F.has("necklace")) { // beads, each on the torso surface at its own height: a flat arc sinks into the curve
    for (let i = 0; i <= 14; i++) { const t = i / 14, x = Math.cos(PI * t) * 0.5, y = -1.3 - Math.sin(PI * t) * 0.42; addT(sphere(ink, [0.035, 0.035, 0.035], [x, y, torsoZ(y) * Math.sqrt(Math.max(0.2, 1 - (x / 1.3) ** 2)) + 0.045])); }
    addT(sphere(ink, [0.09, 0.11, 0.05], [0, -1.84, torsoZ(-1.84) + 0.06]));
  }
  if (F.has("tie")) { const tilt = -Math.atan((torsoZ(-2.7) - torsoZ(-1.6)) / 1.1); addT(sphere(ink, [0.11, 0.09, 0.06], [0, -1.46, torsoZ(-1.46) + 0.05])); addT(sphere(ink, [0.15, 0.6, 0.05], [0, -2.15, torsoZ(-2.15) + 0.06], [tilt, 0, 0])); }
  if (F.has("monocle")) { add(torus(ink, 0.34, 0.038, PI * 2, onHead(0.33, 0.05, 0.1), [0, 0.3, 0])); add(capsule(ink, 0.016, 0.5, [0.58, -0.42, 0.88], [0.1, 0, -0.3])); }
  if (F.has("scarf")) { add(shell(ink, 1.1, 0, PI * 2, 0, PI * 0.3, [1, 1, 1])); add(shell(ink, 1.1, PI * 0.76, PI * 1.48, PI * 0.3, PI * 0.7, [1, 1, 1])); onTorso(add(sphere(ink, [1.05, 0.55, 0.75], [0, -1.35, 0]))); }

  if (finish.pedestal) add(mesh(geo(T.CylinderGeometry, 1.9, 1.9, 0.28, 64), material("#" + c.clone().lerp(new T.Color("#000000"), 0.35).getHexString(), finish.body), [1, 1, 1], [0, FLOOR - 0.14, 0]));
  if (finish.disc) add(mesh(geo(T.CylinderGeometry, 2.6, 2.6, 0.08, 64), material(person.color, { roughness: 0.95 }), [1, 1, 1], [0, -1.6, -1.6], [PI / 2, 0, 0]));
  g.traverse(o => { if (o.isMesh) { o.castShadow = true; o.receiveShadow = true; } });
  g.position.y = 1.5;
  return g;
}

export { PERSONALITIES, SAMPLES, CATALOG, catalogFigures };
