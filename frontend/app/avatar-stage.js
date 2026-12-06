"use client";

import { useEffect, useRef } from "react";
import * as T from "three";
import { RoomEnvironment } from "three/addons/environments/RoomEnvironment.js";
import GlassSurface from "./glass/GlassSurface";
import { buildFigure, FINISHES, FLOOR, EYE } from "./mii/build";
import { resolveFigure } from "./mii/personalities";

const FELT = FINISHES.find(f => f.id === "felt");
const FADE = 0.45; // seconds for a figure to fade out, and again for the next to fade in
export const STATES = ["idle", "listening", "thinking", "happy", "surprised", "sad"];

// The SAME state vocabulary as the orb in avatar/avatars.js, spoken through a different body. A pose
// is a set of targets; the loop eases every number toward them so a change of state morphs instead of
// cutting. `act(age)` adds a gesture on top, driven by seconds since the state was entered, so each
// state has an entrance (a hop, a recoil) and a rhythm (a nod, a sigh) and not just a held shape.
//   yaw/pitch/roll: head, radians (pitch + looks down)   lean/bow: whole body about the FEET (bow + forward)
//   hop: lift off the floor   squash: tall > 1 > wide    follow: how much the head tracks the cursor
//   eyeW/eyeH per eye [left, right]; eyeTilt is the LEFT eye's inner corner up, mirrored on the right
const BASE = {
  yaw: 0, pitch: 0, roll: 0, lean: 0, bow: 0, hop: 0, squash: 1, scale: 1, bob: 1, shake: 0, follow: 1,
  eyeW: [1, 1], eyeH: [1, 1], eyeTilt: 0, eyeY: 0, eyeGap: 1, lookX: 0, lookY: 0,
};
const bump = (x, w) => x < w ? Math.sin(x / w * Math.PI) : 0; // one half-sine, w seconds long
export const POSES = {
  idle: {},
  listening: {
    roll: .14, bow: .07, eyeH: [1.15, 1.15], lookY: .1, bob: 1.3,
    act: age => ({ pitch: Math.max(0, Math.sin(age * 2.4)) ** 3 * .1 }), // nods: sharp down, slow back up
  },
  thinking: {
    yaw: .3, pitch: -.22, roll: -.14, eyeH: [.85, .5], eyeTilt: .1, lookX: .35, lookY: .3, follow: .15, bob: .6,
    act: age => ({ yaw: Math.sin(age * .7) * .1, roll: Math.sin(age * .5) * .04 }),
  },
  happy: {
    eyeW: [1.3, 1.3], eyeH: [.3, .3], eyeY: .07, squash: 1.03, bob: 2, follow: .7,
    act: age => { const e = Math.exp(-age * .8); return { hop: Math.abs(Math.sin(age * 6)) * .5 * e, roll: Math.sin(age * 6) * .1 * e, squash: Math.cos(age * 12) * .05 * e }; },
  },
  surprised: {
    eyeW: [1.3, 1.3], eyeH: [1.5, 1.5], eyeGap: 1.1, pitch: -.12, scale: 1.04, squash: 1.05, bob: 0, follow: .4,
    act: age => ({ bow: -bump(age, .5) * .2, hop: bump(age, .35) * .4, shake: Math.exp(-age * 4) }),
  },
  sad: {
    pitch: .34, roll: .08, bow: .1, eyeH: [.75, .75], eyeTilt: .3, eyeY: -.04, lookY: -.25, squash: .96, bob: .4, follow: .1,
    act: age => { const s = age % 5; return { squash: bump(s, 1.2) * .03, pitch: -bump(s, 1.2) * .06 }; }, // a sigh every five seconds: swell, lift, slump
  },
  // Entrances: gesture-only poses whose targets are BASE, so after the act decays the figure is simply idle.
  bounce: { act: age => { const e = Math.exp(-age * 1.1); return { hop: Math.abs(Math.sin(age * 7)) * .7 * e, squash: Math.cos(age * 14) * .08 * e }; } }, // act values are DELTAS on the pose
  stretch: { act: age => { const e = Math.exp(-age * 1.4); return { squash: .2 * e * Math.cos(age * 3), hop: bump(age, .6) * .25, eyeH: [1 + .3 * e, 1 + .3 * e] }; } },
  tilt: { act: age => { const e = Math.exp(-age * 1.2); return { roll: Math.sin(age * 4 + 1) * .35 * e, eyeTilt: .15 * e }; } },
  glance: { act: age => { const e = Math.exp(-age * .9); return { yaw: Math.sin(age * 3) * .28 * e, lookX: Math.sin(age * 3) * .6 * e, follow: 1 - e }; } },
  shimmy: { act: age => { const e = Math.exp(-age * 1.3); return { lean: Math.sin(age * 12) * .12 * e, roll: -Math.sin(age * 12) * .05 * e }; } },
  nod: { act: age => ({ pitch: (bump(age, .45) + bump(age - .5, .45) + bump(age - 1, .45)) * .22, eyeH: [1 - bump(age - .2, .3) * .6, 1 - bump(age - .2, .3) * .6] }) },
  peek: { act: age => { const e = Math.exp(-age * 1.6); return { hop: -.9 * e, squash: .15 * e, pitch: -.25 * e, eyeH: [1 + .4 * e, 1 + .4 * e] }; } },
};
/** One entrance per figure, chosen from its id so the same figure always arrives the same way. */
export const ENTRANCES = ["happy", "surprised", "bounce", "stretch", "tilt", "glance", "shimmy", "nod", "peek"]; // no duck: the squash-and-bow was rejected
export const entranceFor = id => { let h = 0; for (const ch of String(id)) h = (h * 31 + ch.charCodeAt(0)) >>> 0; return ENTRANCES[h % ENTRANCES.length]; };

// Body moves ride a damped spring (k, d) so a new pose overshoots and settles — that overshoot is most of
// what reads as "alive". Eyes and modifiers ease exponentially: an eye that overshoots looks like a twitch.
// Head springs are soft and nearly critically damped (d ≈ 2√k) so the head drifts to a new target over
// roughly a second with a hint of overshoot; the body springs stay snappy for hops and squash.
const SPRUNG = { yaw: [36, 11], pitch: [36, 11], roll: [36, 11], lean: [120, 10], bow: [120, 10], hop: [220, 14], squash: [160, 12], scale: [160, 12] };
const spring = (s, to, dt, [k, d]) => { s.v += ((to - s.x) * k - s.v * d) * dt; s.x += s.v * dt; return s.x; };
const ease = (a, b, dt) => a + (b - a) * (1 - Math.exp(-dt * 7));
const onHead = (x, y) => [x, y, Math.sqrt(Math.max(0, 1 - x * x - y * y))];

/**
 * One felt figure that looks at the cursor, fidgets while idle and acts out `state` (one of STATES).
 * The head is every part of the figure except the torso, re-parented under one pivot at the head's
 * centre, so turning it keeps hair, glasses and eyes together. The whole figure hangs from a pivot at
 * its FEET so leaning, bowing, squashing and hopping never slide it off its shadow.
 */
/**
 * `far` dollies the camera back (the /welcome chat phase) so a speech bubble fits above the head.
 * `say` shows a speech bubble beside the head: the SAME GlassSurface as the welcome cards, pinned to
 * the projected anchor of two glass beads that rise from the head inside the scene.
 */
/** `ghost` renders the figure as a grey silhouette: a placeholder for a person not yet chosen (the /atlas pair). */
/** `fade`: a figure change fades the old one out, then the new one in (the /atlas pair). Off by default: the welcome
 *  selector swaps at once and keeps its turn-in entrance. */
export default function AvatarStage({ figure, state = "idle", turn = 0, far = false, say = null, ghost = false, fade = false }) {
  const canvas = useRef(null), scene = useRef(null), rig = useRef(null), label = useRef(null);
  const view = useRef({ far, say, popAt: -10 });
  useEffect(() => { if (view.current.say !== say) view.current.popAt = performance.now() / 1000; view.current.far = far; view.current.say = say; }, [far, say]);
  const born = useRef(false); // first build only: the figure pops in from nothing before the cards arrive
  const spin = useRef(0); // body yaw left over from a selector press: the new figure arrives turning, then settles
  const mood = useRef({ state, at: performance.now() / 1000 });
  useEffect(() => { if (mood.current.state !== state) mood.current = { state, at: performance.now() / 1000 }; }, [state]);

  useEffect(() => {
    const el = canvas.current;
    const renderer = new T.WebGLRenderer({ canvas: el, antialias: true, alpha: true });
    renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
    renderer.toneMapping = T.ACESFilmicToneMapping; renderer.toneMappingExposure = 0.82;
    renderer.shadowMap.enabled = true; renderer.shadowMap.type = T.VSMShadowMap;
    const sc = new T.Scene(); scene.current = sc;
    sc.environment = new T.PMREMGenerator(renderer).fromScene(new RoomEnvironment(), 0.04).texture;
    sc.environmentIntensity = FELT.env;
    // The "soft" rig from the figure gallery, so the welcome figure matches the thumbnails.
    sc.add(new T.HemisphereLight("#ffffff", "#c9cfc4", 1.3));
    const key = new T.DirectionalLight("#fff6ea", 0.9); key.position.set(3, 6, 4); key.castShadow = true;
    key.shadow.mapSize.set(2048, 2048); key.shadow.radius = 8; key.shadow.blurSamples = 16; key.shadow.bias = -0.0005;
    Object.assign(key.shadow.camera, { left: -6, right: 6, top: 6, bottom: -6, near: 1, far: 30 }); key.shadow.camera.updateProjectionMatrix();
    const fill = new T.DirectionalLight("#fff6ea", 0.35); fill.position.set(-4, 2, 3);
    sc.add(key, fill);
    const floorY = 1.5 + FLOOR;
    const ground = new T.Mesh(new T.PlaneGeometry(40, 40), new T.ShadowMaterial({ opacity: 0.22 }));
    ground.rotation.x = -Math.PI / 2; ground.position.y = floorY; ground.receiveShadow = true; sc.add(ground);
    const cam = new T.PerspectiveCamera(28, 1, 0.1, 50); cam.position.set(0, 0.2, 13.5); cam.lookAt(0, 0, 0);
    // Two glass beads lead from the head to the bubble; the bubble itself is HTML (below), anchored at
    // `bubble.position` projected to the canvas. The head's centre is world (0, 1.5, 0).
    const glass = new T.MeshPhysicalMaterial({ color: "#ffffff", transparent: true, opacity: 0.3, roughness: 0.06, metalness: 0,
      clearcoat: 1, clearcoatRoughness: 0.04, envMapIntensity: 1.6, side: T.DoubleSide, depthWrite: false });
    const bubble = new T.Group(); bubble.position.set(1.7, 4.1, 0.6); bubble.scale.setScalar(0);
    const bead = r => { const m = new T.Mesh(new T.SphereGeometry(r, 32, 24), glass); bubble.add(m); return m; };
    bead(0.2).position.set(-0.55, -1.3, 0.1); bead(0.12).position.set(-0.85, -1.65, 0.15);
    sc.add(bubble);
    // Ancestors that clip overflow (and the viewport) bound where the bubble may sit — see the clamp below.
    const clippers = [];
    const fit = () => {
      const w = el.clientWidth, h = el.clientHeight; renderer.setSize(w, h, false); cam.aspect = w / h; cam.updateProjectionMatrix();
      clippers.length = 0;
      for (let a = el.parentElement; a; a = a.parentElement) {
        const o = getComputedStyle(a);
        if (/hidden|clip|auto|scroll/.test(o.overflow + o.overflowX + o.overflowY)) clippers.push(a);
      }
    };
    const ro = new ResizeObserver(fit); ro.observe(el); fit();

    const still = matchMedia("(prefers-reduced-motion: reduce)").matches;
    const aim = { x: 0, y: 0, movedAt: -10 };
    const cur = structuredClone(BASE), sp = Object.fromEntries(Object.keys(SPRUNG).map(k => [k, { x: BASE[k], v: 0 }]));
    let nextBlink = 2, blinkAt = -1, sacAt = 1, sac = [0, 0], last = performance.now();
    const follow = e => {
      if (e.pointerType === "touch") return;
      const r = el.getBoundingClientRect();
      aim.x = Math.max(-1.3, Math.min(1.3, (e.clientX - (r.left + r.width / 2)) / (r.width / 2)));
      aim.y = Math.max(-1.3, Math.min(1.3, ((r.top + r.height / 2) - e.clientY) / (r.height / 2)));
      aim.movedAt = performance.now() / 1000;
    };
    window.addEventListener("pointermove", follow, { passive: true });

    renderer.setAnimationLoop(() => {
      const now = performance.now(), t = now / 1000, last0 = last, dt = Math.min((now - last) / 1000, 0.05); last = now;
      const f = rig.current, v = view.current;
      // Camera dolly for the chat phase; looking higher keeps the bubble inside the frame.
      // Slow dolly (time constant ~1.1 s): after Continue the figure is pleased, THEN backs away as the chat lands.
      const camY = v.far ? 1.1 : 0.2, camZ = v.far ? 17 : 13.5, kc = 1 - Math.exp(-dt * 0.9);
      cam.position.y += (camY - cam.position.y) * kc; cam.position.z += (camZ - cam.position.z) * kc; cam.lookAt(0, cam.position.y, 0);
      // Bubble pops with an overshoot when a line arrives and shrinks away when `say` clears.
      const p = Math.min(1, (t - v.popAt) / 0.5), back = 1 + 2.7 * (p - 1) ** 3 + 1.7 * (p - 1) ** 2;
      const grow = v.say ? (still ? 1 : back) : 0;
      bubble.scale.setScalar(v.say ? grow : bubble.scale.x * Math.exp(-dt * 10));
      bubble.position.y = 4.1 + (still ? 0 : Math.sin(t * 1.1 + 1) * 0.12);
      if (label.current) {
        // The box floats a little off the beads on its own slower sway, and tilts in perspective toward the
        // cursor (wandering gently when the cursor is idle) so it reads as a card hanging in the scene.
        const sway = still ? 0 : 1;
        const q = bubble.position.clone().add(new T.Vector3(0.55 + Math.sin(t * 0.45) * 0.08 * sway, 0.12 + Math.sin(t * 0.7 + 2) * 0.1 * sway, 0)).project(cam);
        const idle = still || t - aim.movedAt > 2.5;
        const ry = idle ? Math.sin(t * 0.5) * 0.12 * sway : aim.x * 0.3, rx = idle ? Math.sin(t * 0.8 + 1) * 0.07 * sway : aim.y * 0.18;
        // The projected anchor can land outside the stage (a dollied camera, a short viewport, a negative
        // margin on the stage). Clamp the box so it is NEVER cut off: inside the stage, inside every
        // ancestor that clips overflow, and inside the viewport. The beads may then point slightly off it.
        const box = el.getBoundingClientRect(), bw = label.current.offsetWidth, bh = label.current.offsetHeight;
        let minX = Math.max(box.left, 0), minY = Math.max(box.top, 0), maxX = Math.min(box.right, innerWidth), maxY = Math.min(box.bottom, innerHeight);
        for (const a of clippers) { const r = a.getBoundingClientRect(); minX = Math.max(minX, r.left); minY = Math.max(minY, r.top); maxX = Math.min(maxX, r.right); maxY = Math.min(maxY, r.bottom); }
        const x = Math.min(Math.max(box.left + ((q.x + 1) / 2) * box.width, minX + bw / 2), maxX - bw / 2);
        const y = Math.min(Math.max(box.top + ((1 - q.y) / 2) * box.height, minY + bh / 2), maxY - bh / 2);
        label.current.style.left = `${x - box.left}px`; label.current.style.top = `${y - box.top}px`;
        label.current.style.transform = `translate(-50%, -50%) perspective(900px) rotateY(${ry}rad) rotateX(${rx}rad)`;
      }
      if (f) {
        const pose = POSES[mood.current.state] || POSES.idle, age = t - mood.current.at;
        const act = still ? {} : pose.act?.(age) ?? {};
        const want = k => { const b = pose[k] ?? BASE[k]; return Array.isArray(b) ? b : b + (act[k] ?? 0); };
        // Cursor idle for a while: the figure glances around on its own instead of staring at the last spot.
        const wander = !still && t - aim.movedAt > 2.5;
        // After an arrow press the figure turns back to centre, holds a straight gaze briefly, then the
        // cursor-follow fades in. `gateAt` is set with the rig.
        const gate = still ? 1 : Math.min(1, Math.max(0, (t - f.gateAt) / 0.6));
        const gazeX = (wander ? Math.sin(t * 0.37) * 0.55 + Math.sin(t * 0.11) * 0.3 : aim.x) * gate;
        const gazeY = (wander ? Math.sin(t * 0.23) * 0.3 : aim.y) * gate;
        for (const k in BASE) {
          const to = want(k);
          if (k in SPRUNG) continue;
          cur[k] = still ? to : Array.isArray(to) ? to.map((v, i) => ease(cur[k][i], v, dt)) : ease(cur[k], to, dt);
        }
        const target = { ...Object.fromEntries(Object.keys(SPRUNG).map(k => [k, want(k)])) };
        target.yaw += gazeX * 0.28 * cur.follow; target.pitch += -gazeY * 0.16 * cur.follow; // modest range: ~16° yaw at the edge of the frame
        for (const k in SPRUNG) still ? (sp[k].x = target[k]) : spring(sp[k], target[k], dt, SPRUNG[k]);

        f.head.rotation.set(sp.pitch.x, sp.yaw.x, sp.roll.x);
        spin.current *= Math.exp(-(now - last0) / 1000 * 3); // settles in about a second; wall-clock so a slow frame rate cannot stretch it
        f.group.rotation.y = sp.yaw.x * 0.25 + spin.current;
        f.pivot.rotation.set(sp.bow.x, 0, sp.lean.x);
        born.current = true; // no arrival pop: the figure is simply there at rest
        const s = Math.max(sp.squash.x, 0.5), sc2 = sp.scale.x;
        f.pivot.scale.set(sc2 / Math.sqrt(s), sc2 * s, sc2 / Math.sqrt(s));
        f.pivot.position.y = floorY + sp.hop.x + (still ? 0 : Math.sin(t * 1.3) * 0.06 * cur.bob + Math.sin(t * 38) * 0.02 * cur.shake);
        let blink = 0;
        if (!still) {
          if (t > nextBlink) { blinkAt = t; nextBlink = t + 2.5 + Math.random() * 3.5; }
          blink = bump(t - blinkAt, 0.16);
          // Eyes lead the head: tiny darts between fixations, and a glance toward the cursor before the head turns.
          if (t > sacAt) { sacAt = t + 0.7 + Math.random() * 1.8; sac = [(Math.random() - 0.5) * 0.3, (Math.random() - 0.5) * 0.2]; }
        }
        // Every eye part (pupil, white, ring, highlight, lid) moves as one stack around the eye centre, so
        // multi-part designs blink and glance together. Lids (sy small, no out) scale with the blink too.
        f.eyeParts.forEach(part => {
          const { side, dx, dy, out, sx, sy, rz } = part.userData.eyePart, i = side > 0 ? 1 : 0;
          const x = side * 0.33 * cur.eyeGap + dx + (cur.lookX + sac[0] + gazeX * 0.7 * cur.follow) * 0.09;
          const y = 0.05 + cur.eyeY + dy * cur.eyeH[i] + (cur.lookY + sac[1] + gazeY * 0.55 * cur.follow) * 0.09;
          const [px, py, pz] = onHead(x, y); part.position.set(px, py, pz + out);
          part.scale.set(sx * cur.eyeW[i], sy * cur.eyeH[i] * (1 - blink * 0.9), EYE[2]);
          part.rotation.z = rz - side * cur.eyeTilt;
        });
      }
      if (f?.fadeIn) { const k = Math.min(1, Math.max(0, (t - f.bornAt) / FADE)); for (const m of f.mats) m.opacity = k; if (k >= 1) { for (const m of f.mats) m.transparent = false; f.fadeIn = false; } }
      leaving.current = leaving.current.filter(l => {
        const k = (t - l.leaveAt) / FADE;
        if (k < 1) { for (const m of l.mats) m.opacity = 1 - k; return true; }
        sc.remove(l.pivot); l.group.traverse(o => o.material?.dispose?.()); return false;
      });
      renderer.render(sc, cam);
    });
    return () => { ro.disconnect(); window.removeEventListener("pointermove", follow); renderer.setAnimationLoop(null); sc.traverse(o => o.material?.dispose?.()); leaving.current = []; renderer.dispose(); };
  }, []);

  // Figures leaving the stage: each fades out over FADE seconds, then is disposed (see the render loop).
  const leaving = useRef([]);
  useEffect(() => {
    const sc = scene.current; if (!sc) return;
    // A ghost is a bald, featureless grey figure: no hair shells or accessories, so it reads as "nobody yet".
    const person = ghost ? { ...resolveFigure(figure), features: [] } : resolveFigure(figure);
    const group = buildFigure(person, FELT);
    const torso = group.children[1]; // buildFigure adds the head sphere first, then the torso lathe
    const head = new T.Group();
    for (const part of [...group.children]) if (part !== torso && !part.userData.torso) head.add(part); // ties, necklaces, scarf drape stay on the body
    group.add(head);
    // eyeMeshes, not eyes: `eyes` is the prop (the chosen eye style) and a same-named const here is in its TDZ at line 207.
    const eyeMeshes = head.children.filter(o => o.userData.eye), eyeParts = head.children.filter(o => o.userData.eyePart);
    if (ghost) group.traverse(o => { if (o.isMesh && o.material) { const m = o.material.clone(); m.color.set("#b4b8ae"); if ("sheenColor" in m) m.sheenColor.set("#c9ccc4"); o.material = m; } });
    const pivot = new T.Group(); pivot.position.y = 1.5 + FLOOR; group.position.y = -FLOOR; pivot.add(group);
    spin.current = turn * 1.3;
    // A figure replacing another does so in the same scene: no second renderer, no second environment or shader
    // compile (each cost 50-150 ms and froze the page on every pick). The old one fades OUT fully first, then the
    // new one fades IN (Marc: a fade out then in, not a cross-fade). Materials go transparent for the fades and
    // back to opaque after, so depth sorting is only loose while they run.
    const still = matchMedia("(prefers-reduced-motion: reduce)").matches;
    const mats = []; group.traverse(o => { if (o.isMesh && o.material) mats.push(o.material); });
    const prev = rig.current, now = performance.now() / 1000;
    let bornAt = now;
    if (prev && fade && !still) {
      for (const m of prev.mats) m.transparent = true;
      leaving.current.push({ ...prev, leaveAt: now });
      for (const m of mats) { m.transparent = true; m.opacity = 0; }
      bornAt = now + FADE; // the new one starts fading in when the old one has gone
    } else if (prev) { sc.remove(prev.pivot); prev.group.traverse(o => o.material?.dispose?.()); }
    rig.current = { pivot, group, head, eyes: eyeMeshes, eyeParts, mats, bornAt, fadeIn: !!prev && fade && !still, gateAt: now + (turn ? 1.6 : 0) }; // ~1 s settle + a short hold
    sc.add(pivot);
  }, [figure, ghost]); // eslint-disable-line react-hooks/exhaustive-deps -- turn is read once, when the figure changes

  return (
    <div className="figure-wrap">
      <canvas ref={canvas} className="figure-stage" aria-label="Your figure, looking around" />
      {/* ONE GlassSurface for the whole chat (each instance owns a WebGL context; remounting per line lost the chat
          box's). key={say} on the text alone replays its pop. Props match GLASS in welcome.js. */}
      <div ref={label} className="figure-bubble" hidden={!say}>
        <GlassSurface width={260} height="auto" borderRadius={22} brightness={70} opacity={0.9} blur={9} displace={0.4} distortionScale={-110}>
          <p key={say} role="status" aria-live="polite">{say}</p>
        </GlassSurface>
      </div>
    </div>
  );
}
