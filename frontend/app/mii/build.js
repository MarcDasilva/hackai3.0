import * as T from "three";
import { INK, PERSONALITIES, SAMPLES } from "./personalities.js";

// Restroom-sign figure: sphere head, slab torso, two dot eyes, ink features. Head radius is 1.
// A FINISH decides materials, palette treatment, light rig and ground; geometry stays the same so
// the set keeps one silhouette language whatever finish ships.
const PI = Math.PI;
const PAPER = "#ece9df", ORANGE = "#dc552b";

/** Finish knobs. body/ink: material recipe. palette: how person.color is used. rig: light setup. */
export const FINISHES = [
  { id: "clay", name: "Studio clay", note: "Matte clay, three-point studio light, soft contact shadow", body: { roughness: 0.95 }, ink: { roughness: 0.9 }, rig: "studio", env: 0.45, shadow: true },
  { id: "vinyl", name: "Vinyl toy", note: "Glossy clearcoat like a designer toy, strong environment reflections", body: { physical: true, roughness: 0.4, clearcoat: 1, clearcoatRoughness: 0.12 }, ink: { physical: true, roughness: 0.35, clearcoat: 1, clearcoatRoughness: 0.1 }, rig: "studio", env: 1.1, shadow: true },
  { id: "plastic", name: "Soft plastic", note: "Satin plastic, light clearcoat, rim light for separation", body: { physical: true, roughness: 0.6, clearcoat: 0.35, clearcoatRoughness: 0.5 }, ink: { physical: true, roughness: 0.55, clearcoat: 0.35, clearcoatRoughness: 0.5 }, rig: "rim", env: 0.8, shadow: true },
  { id: "ceramic", name: "Glazed ceramic", note: "Off-white glazed body, the personality colour moves to the features", palette: "ceramic", body: { physical: true, roughness: 0.28, clearcoat: 0.9, clearcoatRoughness: 0.2 }, ink: { physical: true, roughness: 0.4, clearcoat: 0.6, clearcoatRoughness: 0.3 }, rig: "studio", env: 1.0, shadow: true },
  { id: "felt", name: "Felt", note: "Fabric sheen, fully matte, softest light", body: { physical: true, roughness: 1, sheen: 1, sheenRoughness: 0.85 }, ink: { physical: true, roughness: 1, sheen: 0.6, sheenRoughness: 0.9 }, rig: "soft", env: 0.5, shadow: true },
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
const onHead = (x, y, out = 0) => [x, y, Math.sqrt(Math.max(0, 1 - x * x - y * y)) + out];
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
  for (const side of [-1, 1]) add(sphere(ink, [0.12, 0.17, 0.06], onHead(side * 0.33, 0.05)));

  const F = new Set(person.features), hair = F.has("grey-hair") ? grey : ink;
  if (F.has("hair") || F.has("grey-hair")) add(sphere(hair, [1.05, 1.0, 1.03], [0, 0.3, -0.2]));
  if (F.has("side-tufts")) for (const side of [-1, 1]) add(sphere(ink, [0.26, 0.24, 0.42], [side * 0.92, 0.25, -0.15]));
  if (F.has("bun")) add(sphere(ink, [0.36, 0.33, 0.36], [0, 1.05, -0.4]));
  if (F.has("quiff")) add(sphere(ink, [0.5, 0.48, 0.52], [0.12, 1.02, 0.3], [-0.5, 0, -0.2]));
  if (F.has("flat-top")) add(sphere(ink, [0.98, 0.34, 0.86], [0, 1.02, -0.12]));
  if (F.has("ponytail")) { add(sphere(ink, [0.26, 0.26, 0.26], [0, 0.55, -0.95])); add(capsule(ink, 0.16, 1.0, [0, -0.25, -1.05], [0.12, 0, 0])); }
  if (F.has("curls")) add(sphere(ink, [1.32, 1.3, 1.3], [0, 0.12, -0.5]));
  if (F.has("beard")) add(sphere(ink, [0.82, 0.46, 0.56], [0, -0.68, 0.52]));
  if (F.has("moustache")) add(capsule(grey, 0.075, 0.5, [0, -0.3, 0.97], [0, 0, PI / 2])); // flat bar: an arc reads as a mouth on a noseless face
  if (F.has("round-glasses") || F.has("square-glasses")) {
    const square = F.has("square-glasses");
    for (const side of [-1, 1]) add(square ? torus(ink, 0.3, 0.03, PI * 2, onHead(side * 0.33, 0.05, 0.1), [0, side * 0.3, PI / 4], 4) : torus(ink, 0.27, 0.03, PI * 2, onHead(side * 0.33, 0.05, 0.1), [0, side * 0.3, 0]));
    add(mesh(geo(T.BoxGeometry, 1, 1, 1), ink, [0.14, 0.03, 0.03], onHead(0, 0.08, 0.1)));
  }
  if (F.has("cap")) { add(shell(ink, 1.07, 0, PI * 2, 0, PI * 0.5, [1, 1, 1], [0, 0.06, 0], [-PI * 0.12, 0, 0])); add(sphere(ink, [0.72, 0.07, 0.5], [0, 0.56, 1.05], [0.12, 0, 0])); }
  if (F.has("headphones")) { add(torus(ink, 1.12, 0.06, PI, [0, 0.05, 0], [0, 0, 0])); for (const side of [-1, 1]) add(mesh(geo(T.CylinderGeometry, 0.24, 0.24, 0.14, 32), ink, [1, 1, 1], [side * 1.08, 0.0, 0], [0, 0, PI / 2])); }
  if (F.has("bob")) { add(sphere(ink, [1.06, 1.0, 1.04], [0, 0.3, -0.2])); for (const side of [-1, 1]) add(sphere(ink, [0.3, 0.75, 0.55], [side * 0.9, -0.35, -0.1])); }
  if (F.has("bangs")) add(sphere(ink, [0.85, 0.3, 0.4], [0, 0.56, 0.72]));
  if (F.has("side-part")) add(sphere(ink, [0.7, 0.3, 0.42], [0.25, 0.5, 0.7], [0, 0, -0.3]));
  if (F.has("braids")) for (const side of [-1, 1]) for (let i = 0; i < 3; i++) add(sphere(ink, [0.16, 0.19, 0.16], [side * 0.9, -0.3 - i * 0.34, -0.1]));
  if (F.has("curls-short")) add(sphere(ink, [1.14, 1.1, 1.12], [0, 0.3, -0.22]));
  if (F.has("beanie")) { add(shell(ink, 1.1, 0, PI * 2, 0, PI * 0.52, [1, 1, 1], [0, 0.1, 0], [-PI * 0.14, 0, 0])); add(torus(ink, 1.05, 0.12, PI * 2, [0, 0.36, 0], [PI / 2 + 0.25, 0, 0])); add(sphere(ink, [0.22, 0.22, 0.22], [0, 1.28, -0.2])); }
  if (F.has("scarf")) { add(shell(ink, 1.1, 0, PI * 2, 0, PI * 0.3, [1, 1, 1])); add(shell(ink, 1.1, PI * 0.76, PI * 1.48, PI * 0.3, PI * 0.7, [1, 1, 1])); add(sphere(ink, [1.05, 0.55, 0.75], [0, -1.35, 0])); }

  if (finish.pedestal) add(mesh(geo(T.CylinderGeometry, 1.9, 1.9, 0.28, 64), material("#" + c.clone().lerp(new T.Color("#000000"), 0.35).getHexString(), finish.body), [1, 1, 1], [0, FLOOR - 0.14, 0]));
  if (finish.disc) add(mesh(geo(T.CylinderGeometry, 2.6, 2.6, 0.08, 64), material(person.color, { roughness: 0.95 }), [1, 1, 1], [0, -1.6, -1.6], [PI / 2, 0, 0]));
  g.traverse(o => { if (o.isMesh) { o.castShadow = true; o.receiveShadow = true; } });
  g.position.y = 1.5;
  return g;
}

export { PERSONALITIES, SAMPLES };
