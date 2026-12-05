"use client";

import { useEffect, useRef, useState } from "react";
import * as THREE from "three";

export const EMOTIONS = ["idle", "listening", "thinking", "happy", "surprised", "sad"];

// The brand globe in 3D: a flat sphere and three rings that precess around it.
// Emotion lives in the rings. Each array holds one value per ring; the render
// loop eases every number toward its target so a pose morphs instead of cutting.
//   r: ring radius (1 hugs the sphere, larger floats off it)   tilt: 0 flat .. π/2 upright
//   speed: precession rate, sign is direction                 y: ring height on the body
// Rings NEVER cut into the sphere: the frame loop pushes r out to clear the body, so a pose may ask for less.
// Eyes are two flattened ellipsoids on the front of the sphere. eyeW / eyeH are
// per eye [left, right]; eyeTilt is written for the LEFT eye (+ inner corner up) and mirrored.
const base = {
  r: [1.16, 1.16, 1.16], tilt: [.3, 1.25, .75], speed: [.5, -.35, .7], y: [0, 0, 0],
  wobble: 0, squash: 1, scale: 1, headTilt: 0, headNod: 0, bob: 1, shake: 0, bright: 1,
  eyeW: [1, 1], eyeH: [1, 1], eyeTilt: 0, eyeGap: 1, eyeY: 0, lookX: 0, lookY: 0,
};
const poses = {
  idle: {},
  listening: { eyeH: [1.15, 1.15], lookY: .1, r: [1.16, 1.16, 1.26], tilt: [.15, 1.35, 1], speed: [.3, -.25, 1.1], headTilt: .12, bob: 1.3 },
  thinking: { eyeH: [.85, .5], lookX: .35, lookY: .3, eyeTilt: .1, r: [1.16, 1.16, 1], tilt: [.9, 1.3, .45], speed: [.15, .2, -.9], y: [0, 0, 1], wobble: .2, headTilt: -.15, headNod: -.05 },
  happy: { eyeW: [1.1, 1.1], eyeH: [.45, .45], eyeY: .06, r: [1.22, 1.22, 1.22], speed: [1.6, -1.4, 2], wobble: .1, squash: 1.05, scale: 1.04, bob: 2, bright: 1.3 },
  surprised: { eyeW: [1.3, 1.3], eyeH: [1.5, 1.5], eyeGap: 1.1, r: [1.55, 1.5, 1.6], speed: [.05, -.05, .05], squash: .96, scale: 1.08, headNod: -.1, bob: 0 },
  sad: { eyeH: [.8, .8], eyeTilt: .35, eyeY: -.04, lookY: -.15, r: [1.1, 1, .85], tilt: [.05, .1, .15], speed: [.15, -.1, .12], y: [-.35, -.5, -.65], squash: .9, headNod: .2, bob: .4 },
};

const ORANGE = new THREE.Color("#dc552b");
const TUBE = .075;
const EYE_BULGE = .07; // capsule radius .14 × z scale .35 + the .02 lift off the surface
// Ring moves are ordered by rate, not by keyframes: a ring rises, flattens and grows FAST but sinks, steepens
// and shrinks SLOW, so a ring floating off the body is high before it is small and big before it comes back.
// Every pose keeps each ring's plane cutting the body's clearance sphere — see the clamp in the frame loop.
const RATE = {
  r: (a, b) => b > a ? 6 : 2.5,
  y: (a, b) => Math.abs(b) > Math.abs(a) ? 6 : 2.5,
  tilt: (a, b) => b < a ? 6 : 2.5,
};
const step = (k, a, b, t) => a + (b - a) * (1 - Math.exp(-(RATE[k]?.(a, b) ?? 7) * t));
const ease = (k, cur, to, t) => Array.isArray(cur) ? cur.map((c, i) => step(k, c, to[i], t)) : step(k, cur, to, t);

export default function Avatars() {
  const host = useRef(null);
  const emotion = useRef("idle");
  const [index, setIndex] = useState(0);
  const [locked, setLocked] = useState(null);
  const [from, setFrom] = useState(null); // ?from=pose&t=seconds freezes the morph at one instant (screenshots)
  const [still, setStill] = useState(false);

  useEffect(() => {
    const q = new URLSearchParams(location.search).get("emotion");
    if (poses[q]) { setLocked(q); setIndex(EMOTIONS.indexOf(q)); }
    const f = new URLSearchParams(location.search).get("from");
    if (poses[q] && poses[f]) setFrom({ pose: f, t: +new URLSearchParams(location.search).get("t") || 0 });
    setStill(matchMedia("(prefers-reduced-motion: reduce)").matches);
  }, []);

  useEffect(() => {
    emotion.current = EMOTIONS[index];
    if (locked || still) return;
    const id = setInterval(() => setIndex(i => (i + 1) % EMOTIONS.length), 2600);
    return () => clearInterval(id);
  }, [index, locked, still]);

  useEffect(() => {
    const el = host.current;
    const renderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: "high-performance" });
    renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
    el.appendChild(renderer.domElement);

    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(30, 1, .1, 50);
    camera.position.z = 8.5;

    // Flat materials on purpose: depth comes from the rings passing behind the sphere, not from shading.
    const body = new THREE.Group();
    const sphere = new THREE.Mesh(new THREE.SphereGeometry(1, 96, 64), new THREE.MeshBasicMaterial({ color: 0x8b8e95 }));
    body.add(sphere);
    const ringMaterial = new THREE.MeshBasicMaterial({ color: ORANGE });
    const rings = base.r.map((_, i) => {
      const pivot = new THREE.Group();
      const ring = new THREE.Mesh(new THREE.TorusGeometry(1, TUBE, 20, 160), ringMaterial);
      pivot.add(ring);
      body.add(pivot);
      return { pivot, ring, phase: i * 2.1 };
    });
    // Only the eyes are lit: a soft top light shades the capsule so it reads as a form, not a decal.
    scene.add(new THREE.AmbientLight(0xffffff, 1.9));
    const lamp = new THREE.DirectionalLight(0xffffff, 1.6); lamp.position.set(0, 3, 2.5);
    scene.add(lamp);
    const eyeShape = new THREE.CapsuleGeometry(.14, .17, 12, 32); // stadium ends: the corner radius is half the width
    const eyes = [-1, 1].map(() => {
      const eye = new THREE.Mesh(eyeShape, new THREE.MeshLambertMaterial({ color: 0xffffff }));
      sphere.add(eye); // child of the sphere so squash and scale carry the eyes along
      return eye;
    });
    scene.add(body);

    const cur = structuredClone(base);
    let blinkAt = 2 + Math.random() * 3, blinkT = -1, blink = 0, sacAt = 1, sac = [0, 0];
    const resize = () => {
      const { clientWidth: w, clientHeight: h } = el;
      renderer.setSize(w, h, false);
      camera.aspect = w / h;
      camera.updateProjectionMatrix();
    };
    resize();
    const ro = new ResizeObserver(resize);
    ro.observe(el);

    const start = performance.now();
    let last = start, raf;
    const frame = () => {
      raf = requestAnimationFrame(frame);
      const now = performance.now(), dt = Math.min((now - last) / 1000, .05), t = (now - start) / 1000;
      last = now;
      const target = { ...base, ...poses[emotion.current] };
      const snap = locked || still;
      // Exponential easing toward a fixed target has a closed form, so a frozen instant is exact.
      const origin = from && { ...base, ...poses[from.pose] };
      for (const k in base) cur[k] = origin ? ease(k, origin[k], target[k], from.t) : snap ? target[k] : ease(k, cur[k], target[k], dt);

      const idle = still ? 0 : 1;
      if (!snap) {
        if (t > blinkAt) { blinkAt = t + 2.2 + Math.random() * 3.5; blinkT = t; }
        const p = (t - blinkT) / .26;
        blink = p < 1 ? Math.sin(p * Math.PI) : 0;
        if (t > sacAt) { sacAt = t + .7 + Math.random() * 1.8; sac = [(Math.random() - .5) * .3, (Math.random() - .5) * .2]; }
      }
      eyes.forEach((eye, i) => {
        const side = i ? 1 : -1;
        const x = side * .36 * cur.eyeGap + (cur.lookX + sac[0]) * .06;
        const y = .1 + cur.eyeY + (cur.lookY + sac[1]) * .08;
        // Sit on the sphere surface at (x, y); the flat z scale keeps the eye a sticker, not a bulge.
        eye.position.set(x, y, Math.sqrt(Math.max(0, 1 - x * x - y * y)) + .02);
        eye.scale.set(cur.eyeW[i], cur.eyeH[i] * (1 - blink * .95), .35);
        eye.rotation.z = side * -cur.eyeTilt;
      });
      // Closest point of a ring (radius r, centre height y, normal tilted a from vertical) to the body centre is at
      // distance sqrt((r - |y|cos a)² + (y sin a)²). EYE_BULGE keeps a ring crossing the face in front of the eyes.
      const clearance = (1 + TUBE + EYE_BULGE) * Math.max(cur.squash, 1 / Math.sqrt(cur.squash)) + .01;
      rings.forEach(({ pivot, ring, phase }, i) => {
        rings[i].phase = phase + cur.speed[i] * dt * idle;
        pivot.rotation.y = rings[i].phase;
        pivot.position.y = cur.y[i];
        ring.rotation.x = Math.PI / 2 - cur.tilt[i] + Math.sin(t * 2.3 + i * 2) * cur.wobble * idle;
        const a = Math.PI / 2 - cur.tilt[i], y = Math.abs(cur.y[i]), r = cur.r[i];
        const d = y * Math.cos(a), gap = Math.sqrt(Math.max(0, clearance ** 2 - (y * Math.sin(a)) ** 2));
        // Hold the ring OUTSIDE the disc its plane cuts from the clearance sphere. This is smooth only while
        // gap > 0: gap opens from zero at square-root speed, so NO pose may float a ring entirely clear of the body
        // (y·sin a ≥ clearance) — that is why thinking's halo keeps near-sphere radius instead of shrinking.
        ring.scale.setScalar(gap > 0 ? Math.max(r, d + gap) : r);
      });
      ringMaterial.color.copy(ORANGE).multiplyScalar(cur.bright);
      sphere.scale.set(1 / Math.sqrt(cur.squash), cur.squash, 1 / Math.sqrt(cur.squash));
      body.position.y = Math.sin(t * 1.7) * .05 * cur.bob * idle + Math.sin(t * 38) * .015 * cur.shake * idle;
      body.rotation.z = cur.headTilt + Math.sin(t * .8) * .015 * idle;
      body.rotation.x = cur.headNod + Math.sin(t * 1.1) * .02 * idle;
      body.scale.setScalar(cur.scale + Math.sin(t * 3.4) * .006 * cur.bob * idle);
      renderer.render(scene, camera);
    };
    frame();
    return () => {
      cancelAnimationFrame(raf);
      ro.disconnect();
      renderer.dispose();
      el.removeChild(renderer.domElement);
    };
  }, [locked, still, from]);

  const next = () => setIndex(i => (i + 1) % EMOTIONS.length);

  return (
    <main className="avatar-stage">
      <div ref={host} onClick={next} role="button" tabIndex={0} aria-label="Next emotion"
        onKeyDown={e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); next(); } }} />
      <div className="avatar-captions" aria-live="polite">
        <h2>Globe</h2>
        <p><b>{EMOTIONS[index]}</b></p>
      </div>
    </main>
  );
}
