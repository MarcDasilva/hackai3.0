import * as T from "three";
import { TessellateModifier } from "three/addons/modifiers/TessellateModifier.js";
import { SPEC, SKIN, HAIR_COLOR, EYE_COLOR, CLOTH } from "./params.js";

// Flat shapes are split into small triangles BEFORE being bent onto the head; a long flat triangle
// is a chord that dips below the curved surface and the head shows through its middle.
const tessellate = new TessellateModifier(0.06, 6);

// Mii recipe: ONE smooth egg head, face parts are FLAT shapes conformed to its surface (only the
// nose is 3D), glossy blocky hair, and a tiny oval body. Head radius is the unit for everything.
const PI = Math.PI;

/** Visual directions. Same params, different look; the editor and the style sheet iterate these. */
export const STYLES = [
  // All soft matte, no outlines. Knobs: head [x,y,z] scale, headSize (body shrinks), faceScale (eyes,
  // brows, mouth), faceY (features up/down), noseScale, chin (egg taper), hairInflate, hairline, body.
  { id: "mii", name: "Mii proportions", note: "Wider flatter head, bigger lower features, bop bag", head: [1.12, 0.95, 0.9], faceScale: 1.25, faceY: -0.05, noseScale: 0.8, chin: 0.6, hairInflate: 1.05, body: "bag" },
  { id: "bighead", name: "Big head", note: "Head 1.3x the body, round head, short bag", head: [1.05, 1, 0.95], headSize: 1.3, faceScale: 1.2, chin: 0.5, hairInflate: 1.06, body: "short" },
  { id: "pebble", name: "Pebble", note: "Everything rounder: sphere head, no chin, puffy hair, round body", head: [1.08, 1.02, 1.0], faceScale: 1.15, noseScale: 0.75, chin: 0, hairInflate: 1.14, hairline: 0.04, body: "round" },
  { id: "slim", name: "Tall and slim", note: "Taller egg head, sleek hair, slim pin body", head: [0.96, 1.1, 0.92], faceScale: 1.05, chin: 1, hairInflate: 0.98, gloss: 0.15, body: "pin" },
  { id: "squat", name: "Wide and squat", note: "Wide head, big spaced features, short wide bag", head: [1.2, 0.9, 0.9], headSize: 1.1, faceScale: 1.3, faceY: -0.03, chin: 0.4, hairInflate: 1.04, body: "short" },
  { id: "plush", name: "Soft toy", note: "Flattest light, dot nose, inflated plush hair, round body", head: [1.06, 1, 0.96], faceScale: 1.15, noseScale: 0.55, chin: 0.3, hairInflate: 1.18, hairline: 0.06, soft: true, body: "round" },
  { id: "chibi", name: "Chibi", note: "Head 1.5x, features large and low, tiny bag", head: [1.1, 1, 0.92], headSize: 1.5, faceScale: 1.35, faceY: -0.1, noseScale: 0.7, chin: 0.5, hairInflate: 1.08, body: "short" },
  { id: "pindoll", name: "Pin doll", note: "Helmet hair sitting low, slender pin body", head: [1, 1.05, 0.95], faceScale: 1.1, chin: 0.8, hairInflate: 1.1, hairline: -0.06, body: "pin" },
  { id: "flatface", name: "Flat face", note: "Front of head flattened, biggest features, flat nose", head: [1.1, 1, 0.8], faceScale: 1.3, faceY: -0.04, noseScale: 0.6, chin: 0.6, hairInflate: 1.05, body: "bag" },
  { id: "bean", name: "Bean", note: "Smaller head on a big bean body, soft hair", head: [1, 1, 0.95], headSize: 0.85, faceScale: 1.2, chin: 0.4, hairInflate: 1.08, soft: true, body: "round" },
];
let STYLE = STYLES[0];
const toonRamps = new Map();
const toonRamp = (n) => { if (!toonRamps.has(n)) { const d = new Uint8Array(n * 4); for (let i = 0; i < n; i++) { const v = 110 + (145 * i) / (n - 1); d.set([v, v, v, 255], i * 4); } const t = new T.DataTexture(d, n, 1); t.minFilter = t.magFilter = T.NearestFilter; t.needsUpdate = true; toonRamps.set(n, t); } return toonRamps.get(n); };
const mat = (c, extra = {}) => {
  const { roughness, ...rest } = extra;
  if (STYLE.shade === "flat") return new T.MeshBasicMaterial({ color: c, ...rest });
  if (STYLE.shade === "toon") return new T.MeshToonMaterial({ color: c, gradientMap: toonRamp(STYLE.steps || 3), ...rest });
  const r = roughness ?? 0.9;
  return new T.MeshStandardMaterial({ color: c, roughness: STYLE.gloss ? Math.min(r, 1 - STYLE.gloss) : r, metalness: 0, flatShading: STYLE.shade === "faceted", ...rest });
};
// Identical geometries are shared so the glTF exporter writes each buffer ONCE.
const cache = new Map();
const geo = (Cls, ...a) => { const k = Cls.name + a.join(); if (!cache.has(k)) cache.set(k, new Cls(...a)); return cache.get(k); };
const mesh = (g, m, s = [1, 1, 1], pos = [0, 0, 0], rot = [0, 0, 0]) => { const o = new T.Mesh(g, m); o.scale.set(...s); o.position.set(...pos); o.rotation.set(...rot); return o; };
const sphere = (m, s, pos, rot) => mesh(geo(T.SphereGeometry, 1, STYLE.seg || 36, Math.round((STYLE.seg || 36) * 0.66)), m, s, pos, rot);
const capsule = (m, r, len, pos, rot, s) => mesh(geo(T.CapsuleGeometry, r, len, 6, 16), m, s, pos, rot);
const torus = (m, r, tube, len, pos, rot, s) => mesh(geo(T.TorusGeometry, r, tube, 8, 28, len), m, s, pos, rot);
// Egg: a (partial) unit sphere whose x/z shrink toward the chin by `taper`. The head AND every
// shell that hugs it (hair, beard, headwear) use this — a plain sphere would poke through where
// the egg is wider than 1. Cached per argument list.
const egg = (taper, ...a) => geo(class EggGeometry extends T.SphereGeometry {
  constructor(t, ...sa) { super(...sa); const p = this.attributes.position; for (let i = 0; i < p.count; i++) { const k = 1 + t * p.getY(i); p.setX(i, p.getX(i) * k); p.setZ(i, p.getZ(i) * k); } this.computeVertexNormals(); const n = this.attributes.normal; for (let i = 0; i < n.count; i++) if (n.getX(i) ** 2 + n.getY(i) ** 2 + n.getZ(i) ** 2 < 0.5) n.setXYZ(i, 0, Math.sign(p.getY(i)) || 1, 0); } // poles degenerate under computeVertexNormals
}, taper, ...a);

// 2D shapes for the flat face parts.
const ellipse = (w, h, cx = 0, cy = 0) => { const s = new T.Shape(); s.absellipse(cx, cy, w, h, 0, PI * 2, false, 0); return s; };
const halfEllipse = (w, h, lower = true, cy = 0) => { const s = new T.Shape(); s.absellipse(0, cy, w, h, lower ? PI : 0, lower ? PI * 2 : PI, false, 0); s.closePath(); return s; };
const rect = (w, h, cx = 0, cy = 0) => { const s = new T.Shape(); s.moveTo(cx - w, cy - h); s.lineTo(cx + w, cy - h); s.lineTo(cx + w, cy + h); s.lineTo(cx - w, cy + h); s.closePath(); return s; };
// Polyline shapes: Shape.absarc sequences triangulate badly (gaps in thick arcs), plain points don't.
const poly = (pts) => { const s = new T.Shape(); s.moveTo(...pts[0]); for (const q of pts.slice(1)) s.lineTo(...q); s.closePath(); return s; };
const arcPts = (r, a0, a1, dx = 0, n = 14) => Array.from({ length: n + 1 }, (_, i) => { const a = a0 + (a1 - a0) * i / n; return [Math.cos(a) * r + dx, Math.sin(a) * r]; });
const stadium = (w, h) => poly([...arcPts(h, -PI / 2, PI / 2, w - h), ...arcPts(h, PI / 2, PI * 1.5, h - w)]);
const band = (r, thick, a0, a1) => poly([...arcPts(r + thick / 2, a0, a1), ...arcPts(r - thick / 2, a1, a0)]);

// faceShape → [width, height, taper]
const FACE = [[1, 1, 0.04], [0.94, 1.08, 0.1], [0.9, 1.18, 0.12], [1.02, 1.02, -0.04], [1.02, 1.06, 0.2], [1.12, 0.96, 0.06]];
// eyeShape → [width, height, (unused), lid cover, tilt bias]
const EYES = [[0.8, 1.1, 0, 0, 0], [1.05, 0.85, 0, 0, 0.05], [1.15, 0.7, 0, 0.3, 0.06], [1, 0.95, 0, 0.5, 0], [1, 0.9, 0, 0, 0.25], [1, 0.9, 0, 0, -0.25]];
// noseShape → [width, height, depth, bridge]
const NOSE = [[1, 0.9, 1, 0], [0.7, 1.2, 1, 0.9], [1.5, 0.9, 1, 0], [0.8, 1.2, 1.2, 1.3], [1.2, 0.7, 0.6, 0]];

export function buildMii(params, style = STYLES[0]) {
  STYLE = style;
  const P = { ...params };
  for (const [k, kind, opts] of SPEC) if (kind !== "range") P[k] = Math.min(Math.max(P[k] | 0, 0), opts.length - 1);
  const skinHex = SKIN[P.skin], skin = mat(skinHex), hair = mat(HAIR_COLOR[P.hairColor], { roughness: 0.45, side: T.DoubleSide });
  const dark = P.skin > 7 ? "#0e0c0c" : "#1a1816"; // lines/brows read as black on every skin tone
  const lipHex = "#" + new T.Color(skinHex).lerp(new T.Color("#8c2f2f"), P.skin > 6 ? 0.45 : 0.6).getHexString();
  const [fw, fh, taper0] = FACE[P.faceShape], taper = taper0 * (style.chin ?? 1), F = style.faceScale || 1;
  const [hx, hy, hz] = style.head || [1, 1, 0.96];
  const sx = fw * (0.88 + P.faceWidth * 0.24) * hx, sy = fh * (0.92 + P.faceLength * 0.22) * hy, sz = hz;
  const g = new T.Group();
  const add = (o) => { g.add(o); return o; };
  // Partial egg shell: phi sweeps around Y (π/2 = face), theta down from the crown.
  const shell = (m, r, phi0, phiLen, th0, thLen, s, pos, rot) => mesh(egg(taper, r, 40, 24, phi0, phiLen, th0, thLen), m, s, pos, rot);
  const surf = (nx, ny) => { const y = ny, k = 1 + taper * y; return [nx * k * sx, y * sy, Math.sqrt(Math.max(0, 1 - nx * nx - ny * ny)) * k * sz]; };
  // Flat shape pressed onto the head: oriented along the surface normal, then every vertex is
  // pushed radially onto the egg so the part hugs the curve. `lift` layers overlapping parts.
  const decal = (shape, color, nx, ny, { tilt = 0, lift = 0.012, lit = false } = {}) => {
    const geoS = tessellate.modify(new T.ShapeGeometry(shape, 10).toNonIndexed()), [x, y, z] = surf(nx, ny);
    const n = new T.Vector3(x / (sx * sx), y / (sy * sy), z / (sz * sz)).normalize();
    const q = new T.Quaternion().setFromUnitVectors(new T.Vector3(0, 0, 1), n).multiply(new T.Quaternion().setFromAxisAngle(new T.Vector3(0, 0, 1), tilt));
    geoS.applyMatrix4(new T.Matrix4().compose(new T.Vector3(x, y, z), q, new T.Vector3(1, 1, 1)));
    const p = geoS.attributes.position, nrm = geoS.attributes.normal, v = new T.Vector3(), u = new T.Vector3();
    for (let i = 0; i < p.count; i++) {
      v.fromBufferAttribute(p, i); const k = 1 + taper * (v.y / sy);
      v.set(v.x / (sx * k), v.y / sy, v.z / (sz * k)).normalize();
      u.set(v.x / (sx * k), v.y / sy, v.z / (sz * k)).normalize(); nrm.setXYZ(i, u.x, u.y, u.z); // egg normal, not the flat shape's
      v.multiplyScalar(1 + lift); p.setXYZ(i, v.x * sx * k, v.y * sy, v.z * sz * k);
    }
    return add(new T.Mesh(geoS, lit ? mat(color, { side: T.DoubleSide }) : new T.MeshBasicMaterial({ color, side: T.DoubleSide })));
  };

  // Head and ears.
  add(mesh(egg(taper, 1, STYLE.seg ? STYLE.seg + 2 : 48, STYLE.seg ? STYLE.seg : 32), skin, [sx, sy, sz]));
  const ear = 0.17 + P.earSize * 0.12;
  for (const side of [-1, 1]) add(sphere(skin, [ear * 0.6, ear, ear * 0.45], [side * sx * 0.97, -0.02, -0.08]));

  // Body. `headSize` shrinks the body instead of growing the head so face params stay put.
  const shirt = mat(CLOTH[P.shirt]), k = 1 / (style.headSize || 1), by = -sy + 0.12;
  const lathe = (pts) => geo(class BagGeometry extends T.LatheGeometry { constructor(key) { super(new T.SplineCurve(JSON.parse(key).map(([x, y]) => new T.Vector2(x, y))).getPoints(48), STYLE.seg || 40); } }, JSON.stringify(pts));
  // Profile runs bottom → top: LatheGeometry winds faces outward for that order only.
  const BAG = [[0.001, -2.94], [0.4, -2.92], [0.82, -2.78], [0.98, -2.45], [0.86, -1.9], [0.66, -1.1], [0.5, -0.3], [0.4, 0.04], [0.001, 0.08]];
  const body = (o) => { o.scale.multiplyScalar(k); add(o); return o; };
  const ROUND = [[0.001, -2.5], [0.5, -2.47], [0.92, -2.2], [1.06, -1.6], [0.98, -0.9], [0.72, -0.35], [0.46, 0.0], [0.001, 0.08]];
  switch (style.body || "bag") {
    case "bag": body(mesh(lathe(BAG), shirt, [1, 1, 1], [0, by, 0])); break;
    case "short": body(mesh(lathe(BAG.map(([x, y]) => [x * 1.05, y * 0.72])), shirt, [1, 1, 1], [0, by, 0])); break;
    case "round": body(mesh(lathe(ROUND), shirt, [1, 1, 1], [0, by, 0])); break;
    case "pin": body(mesh(lathe(BAG.map(([x, y]) => [x * 0.8, y * 1.05])), shirt, [1, 1, 1], [0, by, 0])); break;
    case "cyl": body(mesh(geo(T.CapsuleGeometry, 0.66, 2.2, 8, 24), shirt, [1, 1, 1], [0, (by - 0.6) * k - 0.9 * (1 - k), 0])); break;
    case "egg": body(sphere(shirt, [0.92, 1.18, 0.78], [0, by - 1.0 * k, 0])); break;
    case "mii": { // shirt torso, mitten hands, grey legs — the original Mii body
      const pants = mat("#555a60"), cy = by - 0.7 * k, S = (v) => v * k;
      body(capsule(skin, 0.22, 0.3, [0, by - 0.1, 0]));
      body(sphere(shirt, [0.66, 0.8, 0.52], [0, cy, 0]));
      for (const side of [-1, 1]) {
        body(capsule(shirt, 0.1, 0.5, [side * S(0.66), cy + S(0.02), S(0.02)], [0, 0, side * 0.2]));
        body(sphere(shirt, [0.15, 0.15, 0.15], [side * S(0.74), cy - S(0.36), S(0.04)]));
        body(capsule(pants, 0.15, 0.3, [side * S(0.26), cy - S(0.95), 0]));
        body(sphere(mat("#3c4046"), [0.19, 0.11, 0.26], [side * S(0.26), cy - S(1.25), S(0.08)]));
      }
      break;
    }
  }

  // Eyes. Four designs; all flat.
  const [ew, eh, , lid, bias] = EYES[P.eyeShape];
  const es = (0.13 + P.eyeSize * 0.1) * F, tilt = (P.eyeTilt - 0.5) * 0.6 + bias;
  const ex = (0.27 + P.eyeSpacing * 0.2) * Math.sqrt(F), ey = -0.02 + (P.eyeY - 0.5) * 0.3 + (style.faceY || 0);
  const w = es * ew * 0.8, h = es * eh;
  const eyeHex = "#" + new T.Color(EYE_COLOR[P.eyeColor]).lerp(new T.Color("#0c0b0b"), 0.65).getHexString();
  const lens = (w2, h2) => { const q = new T.Shape(); q.moveTo(-w2, 0); q.quadraticCurveTo(0, h2 * 1.7, w2, 0); q.quadraticCurveTo(0, -h2 * 1.7, -w2, 0); return q; };
  for (const side of [-1, 1]) {
    const o = { tilt: -side * tilt };
    switch (style.eye || "oval") {
      case "wii": // tall oval with a slanted flat top, higher at the outer corner — the Wii default
        decal(ellipse(w * 0.95, h * 1.05), eyeHex, side * ex, ey, { ...o, lift: 0.012 });
        decal(rect(w * 1.4, h * 0.3, 0, h * 0.95), skinHex, side * ex, ey, { tilt: -side * tilt + side * 0.35, lift: 0.02, lit: true });
        break;
      case "ring":
        decal(ellipse(w * 1.2, h * 1.15), dark, side * ex, ey, { ...o, lift: 0.01 });
        decal(ellipse(w, h * 0.95), "#ffffff", side * ex, ey, { ...o, lift: 0.014 });
        decal(ellipse(w * 0.55, h * 0.55, 0, h * 0.05), eyeHex, side * ex, ey, { ...o, lift: 0.018 });
        break;
      case "lens": decal(lens(w * 1.35, h * 0.55), eyeHex, side * ex, ey, { ...o, lift: 0.012 }); break;
      case "dot": decal(ellipse(es * 0.42, es * 0.46), dark, side * ex, ey, { lift: 0.012 }); break;
      default: decal(ellipse(w, h), eyeHex, side * ex, ey, { ...o, lift: 0.012 });
    }
    if (lid && style.eye !== "wii" && style.eye !== "dot") decal(rect(w * 1.25, h * lid, 0, h * (1 - lid) + h * 0.02), skinHex, side * ex, ey, { ...o, lift: 0.024, lit: true });
  }
  // Brows: flat strokes in hair colour.
  const bw = w * 1.15, by2 = ey + h + 0.14 + (P.browY - 0.5) * 0.14, btilt = (P.browTilt - 0.5) * 0.7;
  const browHex = HAIR_COLOR[P.hairColor] === "#e8e6e1" ? "#b9b6b0" : HAIR_COLOR[P.hairColor];
  for (const side of [-1, 1]) {
    const o = { tilt: side * btilt, lift: 0.012 };
    if (P.browShape === 1) decal(band(bw * 0.9, 0.05, PI * 0.2, PI * 0.8), browHex, side * ex, by2 - bw * 0.55, o);
    else decal(stadium(bw, [0.028, 0, 0.045, 0.018][P.browShape]), browHex, side * ex, by2, o);
  }
  // Glasses: thin dark rings + bridge.
  if (P.glasses) {
    const frame = mat("#2a2622", { roughness: 0.4 }), gr = es * 1.35;
    for (const side of [-1, 1]) {
      const m = torus(frame, gr, 0.018, PI * 2, surf(side * ex, ey), [0, side * 0.3, P.glasses === 2 ? PI / 4 : 0]);
      if (P.glasses === 2) m.geometry = geo(T.TorusGeometry, gr * 1.05, 0.018, 8, 4);
      m.position.z += 0.12; add(m);
    }
    const [bx, byy, bz] = surf(0, ey + 0.02); add(mesh(geo(T.BoxGeometry, 1, 1, 1), frame, [ex * 0.5, 0.02, 0.03], [bx, byy, bz + 0.1]));
  }
  // Nose: the only 3D feature on the face.
  const [nw, nh, nd, bridge] = NOSE[P.noseShape], ns = (0.06 + P.noseSize * 0.08) * (style.noseScale || 1);
  const ny = ey - 0.22 + (P.noseY - 0.5) * 0.14, nwid = nw * (0.7 + P.noseWidth * 0.6);
  const [nx0, ny0, nz0] = surf(0, ny);
  add(sphere(skin, [ns * nwid, ns * nh, ns * nd], [nx0, ny0, nz0 + ns * 0.35]));
  if (bridge) add(capsule(skin, ns * 0.42 * nwid, ns * bridge, [nx0, ny0 + ns * bridge * 0.5, nz0 + ns * 0.1], [0.25, 0, 0]));
  // Mouth: flat shapes. Smiles/grins carry a white teeth band like the originals.
  const mw = (0.15 + P.mouthWidth * 0.14) * F, mt = 0.02 + P.lipFullness * 0.03, my = ny - 0.3 + (P.mouthY - 0.5) * 0.12;
  const mouthHex = "#6e2a2a", teeth = (w2, h2, y) => decal(halfEllipse(w2, h2 * 0.42, true, 0), "#ffffff", 0, y, { lift: 0.018 });
  switch (P.mouthShape) {
    case 0: decal(stadium(mw * 0.9, mt), mouthHex, 0, my); break;
    case 1: decal(halfEllipse(mw, mw * 0.7 * (0.6 + P.lipFullness)), mouthHex, 0, my + mw * 0.2); teeth(mw, mw * 0.7 * (0.6 + P.lipFullness), my + mw * 0.2); break;
    case 2: decal(halfEllipse(mw * 1.35, mw * 0.55), mouthHex, 0, my + mw * 0.15); teeth(mw * 1.35, mw * 0.55, my + mw * 0.15); break;
    case 3: decal(ellipse(mw * 0.55, mw * 0.7 * (0.6 + P.lipFullness)), mouthHex, 0, my); decal(rect(mw * 0.35, 0.03, 0, mw * 0.45), "#ffffff", 0, my, { lift: 0.018 }); break;
    case 4: decal(ellipse(mw * 0.75, mt * 0.9, 0, mt * 0.8), lipHex, 0, my); decal(ellipse(mw * 0.7, mt * 1.3, 0, -mt * 0.9), lipHex, 0, my); decal(stadium(mw * 0.65, 0.012), mouthHex, 0, my, { lift: 0.016 }); break;
    case 5: decal(halfEllipse(mw * 0.9, mw * 0.5, false), mouthHex, 0, my - mw * 0.2); decal(halfEllipse(mw * 0.8, mw * 0.4, false, -0.01), skinHex, 0, my - mw * 0.2, { lift: 0.016 }); break;
  }
  // Facial hair: flat moustache/goatee, 3D beard shell.
  const hairHex = HAIR_COLOR[P.hairColor];
  if (P.facialHair === 2 || P.facialHair === 4) decal(band(mw * 0.95, 0.06, PI * 1.1, PI * 1.9), hairHex, 0, my + mw * 0.75, { lift: 0.014, lit: true });
  if (P.facialHair === 3) decal(halfEllipse(mw * 0.8, mw * 0.6), hairHex, 0, my - mw * 0.6, { lift: 0.014, lit: true });
  if (P.facialHair === 4) add(sphere(hair, [sx * 0.78, 0.3, 0.5], [0, -sy * 0.74, 0.46 * sz]));
  if (P.facialHair === 1) add(shell(mat(hairHex, { transparent: true, opacity: 0.2 }), 1.015, PI * 0.2, PI * 0.6, PI * 0.7, PI * 0.26, [sx, sy, sz]));

  // Hair is built from rounded lumps that sink into the head, so the hairline is the smooth curve
  // where lump meets skin — no cut edges. Positions are in head units; lumps scale with the head.
  const vol = (1 + (P.hairVolume - 0.5) * 0.25) * (style.hairInflate || 1), hl = style.hairline || 0;
  const lump = (s3, pos, rot) => add(sphere(hair, [s3[0] * sx * vol, s3[1] * sy * vol, s3[2] * sz * vol], [pos[0] * sx, pos[1] * sy, pos[2] * sz], rot));
  const base = (r = 1) => lump([1.08 * r, 0.98 * r, 1.06 * r], [0, 0.3 + hl, -0.18]);
  const bangs = () => { lump([0.9, 0.3, 0.4], [0, 0.52, 0.68]); for (const side of [-1, 1]) lump([0.4, 0.32, 0.36], [side * 0.56, 0.42, 0.6]); };
  const sidePieces = (len, y) => { for (const side of [-1, 1]) lump([0.28, len, 0.5], [side * 0.92, y, -0.08]); };
  const cone = (r, hgt, pos, rot) => add(mesh(geo(T.SphereGeometry, 1, 20, 14), hair, [r * 1.1, hgt * 0.6, r * 1.1], pos, rot)); // rounded tufts, no points
  if (P.headwear !== 1 && P.headwear !== 2) switch (P.hair) {
    case 1: lump([1.03, 1.01, 1.02], [0, 0.08, -0.1]); break;
    case 2: base(); break;
    case 3: base(); lump([0.78, 0.3, 0.42], [0.22, 0.42, 0.7], [0, 0, -0.28]); lump([0.4, 0.28, 0.3], [-0.5, 0.28, 0.6]); break;
    case 4: base(); bangs(); sidePieces(0.95, -0.25); break;
    case 5: base(); bangs(); sidePieces(1.5, -0.75); lump([0.95, 1.4, 0.45], [0, -0.7, -0.75]); break;
    case 6: lump([1.25, 1.25, 1.25], [0, 0.1, -0.55]); break;
    case 7: { base(1.01); let seed = 7; const rnd = () => (seed = (seed * 48271) % 2147483647) / 2147483647; // deterministic so exports are stable
      for (let i = 0; i < 34; i++) { const th = PI * (0.04 + rnd() * 0.5), ph = rnd() * PI * 2; if (th > PI * 0.4 && Math.abs(ph - PI / 2) < PI * 0.34) continue;
        const v = new T.Vector3().setFromSphericalCoords(1, th, ph); add(sphere(hair, [0.14, 0.14, 0.14], [-v.z * sx * 1.09 * vol, (v.y * 0.99 + 0.3) * sy * vol, (v.x * 1.07 - 0.18) * sz * vol])); } break; } // bobbles sit ON the base lump
    case 8: base(); for (let i = 0; i < 14; i++) { const a = PI * 0.78 + (i / 13) * PI * 1.44; add(capsule(hair, 0.06, 0.9 + (i % 3) * 0.15, [Math.cos(a) * sx * 0.97, -0.5, Math.sin(a) * sz * 0.97])); } break;
    case 9: base(); for (const side of [-1, 1]) for (let i = 0; i < 4; i++) add(sphere(hair, [0.14, 0.17, 0.14], [side * sx * 0.86, -0.35 - i * 0.3, -0.12 + i * 0.03])); break;
    case 10: base(); lump([0.38, 0.34, 0.38], [0, 0.98, -0.42]); break;
    case 11: base(); add(capsule(hair, 0.15, 0.9, [0, -0.3, -sz * 0.98], [0.15, 0, 0])); break;
    case 12: base(); for (let i = 0; i < 7; i++) { const t = (i - 3) / 3, x = t * 0.66; cone(0.17, 0.5, [x * sx, (0.32 - t * t * 0.1) * sy, (0.86 - t * t * 0.25) * sz], [PI - 0.45, 0, -t * 0.55]); }
      for (let i = 0; i < 7; i++) { // crown tufts stand on the base lump's surface, pointing along its normal
        const a = PI * 0.15 + (i / 6) * PI * 1.7, d = new T.Vector3(Math.sin(0.7) * Math.cos(a), Math.cos(0.7), -Math.sin(0.7) * Math.sin(a));
        const c = cone(0.2, 0.6, [d.x * 1.08 * sx * vol, (0.3 + d.y * 0.98) * sy * vol, (-0.18 + d.z * 1.06) * sz * vol]); c.quaternion.setFromUnitVectors(new T.Vector3(0, 1, 0), d.normalize()); c.position.addScaledVector(d, 0.2); } break;
  }
  // Headwear.
  const R = (r = 1.045) => [sx * r * vol, sy * r * vol, sz * r * vol];
  const cloth = mat(CLOTH[P.headwearColor], { side: T.DoubleSide });
  const wrap = (r, phi0, phiLen, th0, thLen, s, pos, rot) => shell(cloth, r, phi0, phiLen, th0, thLen, s, pos, rot);
  const H = [sx * 1.1, sy * 1.1, sz * 1.1];
  switch (P.headwear) {
    case 1: add(wrap(1, 0, PI * 2, 0, PI * 0.3, H)); add(wrap(1, PI * 0.78, PI * 1.44, PI * 0.3, PI * 0.7, H));
      add(sphere(cloth, [0.78, 0.55, 0.66], [0, by - 0.25, -0.02])); break;
    case 2: add(wrap(1, 0, PI * 2, 0, PI * 0.52, [sx * 1.16, sy * 1.3, sz * 1.16], [0, 0.12, -0.03])); for (let i = 0; i < 3; i++) add(torus(cloth, 1.08 * sx, 0.1, PI * 2, [0, 0.5 - i * 0.15, 0], [PI / 2 + 0.18, 0, 0], [1, sz / sx, 1])); break;
    case 3: add(wrap(1.065, 0, PI * 2, 0, PI * 0.2, R(), [0, 0, 0], [PI * 0.12, 0, 0])); break;
    case 4: add(wrap(1.09, 0, PI * 2, 0, PI * 0.5, R(), [0, 0.08, 0], [-PI * 0.2, 0, 0])); add(torus(cloth, sx * 1.07, 0.1, PI * 2, [0, 0.3, 0], [PI / 2 + 0.3, 0, 0], [1, sz / sx, 1])); break;
    case 5: add(wrap(1.08, 0, PI * 2, 0, PI * 0.48, R(), [0, 0.03, 0], [-PI * 0.22, 0, 0])); add(mesh(geo(T.BoxGeometry, 1, 1, 1), cloth, [0.95, 0.04, 0.55], [0, 0.42, sz * 0.85], [0.08, 0, 0])); break;
  }
  // Ink outline: an inside-out copy of every lit mesh, slightly larger, in black. Faces are
  // flipped in the geometry (not BackSide) so the outline survives glTF export.
  if (style.outline) {
    const inkMat = new T.MeshBasicMaterial({ color: "#161412" }), flipped = new Map();
    const flip = (ge) => { if (!flipped.has(ge)) { const f = ge.index ? ge.toNonIndexed() : ge.clone(); const p = f.attributes.position; for (let i = 0; i < p.count; i += 3) { const x = p.getX(i + 1), y = p.getY(i + 1), z = p.getZ(i + 1); p.setXYZ(i + 1, p.getX(i + 2), p.getY(i + 2), p.getZ(i + 2)); p.setXYZ(i + 2, x, y, z); } f.deleteAttribute("normal"); flipped.set(ge, f); } return flipped.get(ge); };
    for (const m of [...g.children]) {
      if (!m.isMesh || m.material.isMeshBasicMaterial || m.material.transparent) continue;
      const hull = new T.Mesh(flip(m.geometry), inkMat);
      hull.position.copy(m.position); hull.quaternion.copy(m.quaternion);
      const d = style.outline; hull.scale.set(m.scale.x + d, m.scale.y + d, m.scale.z + d);
      if (m.geometry.type !== "SphereGeometry" && m.geometry.type !== "EggGeometry") hull.scale.copy(m.scale).multiplyScalar(1 + d * 1.5);
      g.add(hull);
    }
  }
  g.position.y = 1.4;
  return g;
}
