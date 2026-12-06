"use client";

import { useEffect, useRef } from "react";
import * as T from "three";
import { RoomEnvironment } from "three/addons/environments/RoomEnvironment.js";
import { buildFigure, FINISHES, FLOOR, EYE } from "../mii/build";
import { PERSONALITIES, resolveFigure } from "../mii/personalities";
import { POSES } from "../avatar-stage";

const FELT = FINISHES.find(f => f.id === "felt");
const ORDER_MS = 130, POP_S = 0.45;
// Expressions a head may wear on its own between events. Never surprised (Marc, 2026-12-06).
const IDLE_MOODS = ["idle", "thinking", "listening", "happy", "idle", "idle"];
const SPRUNG = { yaw: [36, 11], pitch: [36, 11], roll: [36, 11] };
const spring = (s, to, dt, [k, d]) => { s.v += ((to - s.x) * k - s.v * d) * dt; s.x += s.v * dt; return s.x; };
const ease = (a, b, dt) => a + (b - a) * (1 - Math.exp(-dt * 7));
const bump = (x, w) => x < w ? Math.sin(x / w * Math.PI) : 0;
const onHead = (x, y) => [x, y, Math.sqrt(Math.max(0, 1 - x * x - y * y))];
const EYES = { eyeW: [1, 1], eyeH: [1, 1], eyeTilt: 0, eyeY: 0, eyeGap: 1, lookX: 0, lookY: 0, follow: 1 };

/**
 * The ten agents' heads, LIVE, in ONE WebGL context: a fixed transparent canvas over the page, and each head drawn
 * into a scissor rectangle that tracks its anchor (<span class="agent-face-wrap">) every frame. Ten AvatarStages
 * would be ten contexts; this is one. Heads pop in one by one in `order`, then hold still: no bob, no hop, no squash —
 * only the head turns, the eyes dart and blink, and the face carries the agent's mood (never surprised). Between
 * events a head wears a passing expression of its own, so nothing on the stage is ever frozen.
 *   agents: [{ agent }]   moods: agent -> mood from research.js   anchors: ref of agent -> element   orderOf(agent)
 */
export default function AgentHeads({ agents, moods, anchors, orderOf }) {
  const canvas = useRef(null);
  const live = useRef({ moods });
  live.current.moods = moods;

  useEffect(() => {
    const el = canvas.current;
    const renderer = new T.WebGLRenderer({ canvas: el, antialias: true, alpha: true });
    renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
    renderer.toneMapping = T.ACESFilmicToneMapping; renderer.toneMappingExposure = 0.82;
    renderer.autoClear = false; renderer.setClearColor(0x000000, 0);
    const env = new T.PMREMGenerator(renderer).fromScene(new RoomEnvironment(), 0.04).texture;
    const cam = new T.PerspectiveCamera(26, 1, 0.1, 50); cam.position.set(0, 1.5, 5.6); cam.lookAt(0, 1.45, 0);
    const still = matchMedia("(prefers-reduced-motion: reduce)").matches;
    const t0 = performance.now() / 1000;

    const heads = agents.map(({ agent }) => {
      const sc = new T.Scene(); sc.environment = env; sc.environmentIntensity = FELT.env;
      sc.add(new T.HemisphereLight("#ffffff", "#c9cfc4", 1.3));
      const key = new T.DirectionalLight("#fff6ea", 0.9); key.position.set(3, 6, 4); sc.add(key);
      const who = PERSONALITIES[agent % PERSONALITIES.length];
      const group = buildFigure(resolveFigure(who.id), FELT);
      const torso = group.children[1];
      const head = new T.Group();
      for (const part of [...group.children]) if (part !== torso && !part.userData.torso) head.add(part);
      group.add(head);
      const pivot = new T.Group(); pivot.position.y = 1.5 + FLOOR; group.position.y = -FLOOR; pivot.add(group);
      pivot.scale.setScalar(still ? 1 : 0);
      sc.add(pivot);
      return {
        agent, sc, pivot, head, eyeParts: head.children.filter(o => o.userData.eyePart),
        bornAt: t0 + (still ? 0 : orderOf(agent) * ORDER_MS / 1000),
        sp: { yaw: { x: 0, v: 0 }, pitch: { x: 0, v: 0 }, roll: { x: 0, v: 0 } }, cur: structuredClone(EYES),
        mood: null, moodAt: t0, own: null, ownUntil: 0, nextOwn: t0 + 3 + Math.random() * 5,
        nextBlink: t0 + 1 + Math.random() * 3, blinkAt: -1, sacAt: t0 + Math.random(), sac: [0, 0],
        gaze: [0, 0], gazeTo: [0, 0], nextGaze: t0 + 1 + Math.random() * 2,
      };
    });

    const fit = () => { renderer.setSize(innerWidth, innerHeight, false); };
    fit(); addEventListener("resize", fit);
    let last = performance.now();
    renderer.setAnimationLoop(() => {
      const now = performance.now(), t = now / 1000, dt = Math.min((now - last) / 1000, 0.05); last = now;
      const W = innerWidth, H = innerHeight;
      renderer.setScissorTest(false); renderer.setViewport(0, 0, W, H); renderer.clear();
      renderer.setScissorTest(true);
      for (const h of heads) {
        const a = anchors.current[h.agent]; if (!a) continue;
        const r = a.getBoundingClientRect();
        if (r.width < 4 || r.bottom < 0 || r.top > H || r.right < 0 || r.left > W) continue;
        // Arrival: a spring-like overshoot from nothing, in the agent's turn; then the body is simply still.
        const age = t - h.bornAt;
        if (age < 0) continue;
        const p = Math.min(1, age / POP_S), pop = still ? 1 : 1 + 2.7 * (p - 1) ** 3 + 1.7 * (p - 1) ** 2;
        h.pivot.scale.setScalar(pop);
        // Mood: the agent's (from the run) unless a passing expression of the head's own is playing.
        const given = live.current.moods[h.agent] || "idle";
        if (!still && t > h.nextOwn && given === "idle") { h.own = IDLE_MOODS[Math.floor(Math.random() * IDLE_MOODS.length)]; h.ownUntil = t + 1.8 + Math.random() * 2.2; h.nextOwn = h.ownUntil + 3 + Math.random() * 6; }
        if (h.own && (t > h.ownUntil || given !== "idle")) h.own = null;
        const state = h.own || given;
        if (state !== h.mood) { h.mood = state; h.moodAt = t; }
        const pose = POSES[state] || POSES.idle, pAge = t - h.moodAt;
        const act = still ? {} : pose.act?.(pAge) ?? {};
        const want = k => { const b = pose[k] ?? EYES[k] ?? 0; return Array.isArray(b) ? b : b + (act[k] ?? 0); };
        for (const k in EYES) { const to = want(k); h.cur[k] = Array.isArray(to) ? to.map((v, i) => ease(h.cur[k][i], v, dt)) : ease(h.cur[k], to, dt); }
        // Gaze wanders on its own: a new fixation every second or two, eased so the head drifts and the eyes lead.
        if (!still && t > h.nextGaze) { h.gazeTo = [(Math.random() - 0.5) * 1.4, (Math.random() - 0.5) * 0.8]; h.nextGaze = t + 1 + Math.random() * 2.5; }
        h.gaze[0] = ease(h.gaze[0], h.gazeTo[0], dt * 0.5); h.gaze[1] = ease(h.gaze[1], h.gazeTo[1], dt * 0.5);
        const target = { yaw: want("yaw") + h.gaze[0] * 0.28 * h.cur.follow, pitch: want("pitch") - h.gaze[1] * 0.16 * h.cur.follow, roll: want("roll") };
        for (const k in SPRUNG) still ? (h.sp[k].x = target[k]) : spring(h.sp[k], target[k], dt, SPRUNG[k]);
        h.head.rotation.set(h.sp.pitch.x, h.sp.yaw.x, h.sp.roll.x);
        let blink = 0;
        if (!still) {
          if (t > h.nextBlink) { h.blinkAt = t; h.nextBlink = t + 2.5 + Math.random() * 3.5; }
          blink = bump(t - h.blinkAt, 0.16);
          if (t > h.sacAt) { h.sacAt = t + 0.7 + Math.random() * 1.8; h.sac = [(Math.random() - 0.5) * 0.3, (Math.random() - 0.5) * 0.2]; }
        }
        const c = h.cur;
        for (const part of h.eyeParts) {
          const { side, dx, dy, out, sx, sy, rz } = part.userData.eyePart, i = side > 0 ? 1 : 0;
          const x = side * 0.33 * c.eyeGap + dx + (c.lookX + h.sac[0] + h.gaze[0] * 0.7 * c.follow) * 0.09;
          const y = 0.05 + c.eyeY + dy * c.eyeH[i] + (c.lookY + h.sac[1] + h.gaze[1] * 0.55 * c.follow) * 0.09;
          const [px, py, pz] = onHead(x, y); part.position.set(px, py, pz + out);
          part.scale.set(sx * c.eyeW[i], sy * c.eyeH[i] * (1 - blink * 0.9), EYE[2]);
          part.rotation.z = rz - side * c.eyeTilt;
        }
        // Draw into the anchor's rectangle. GL y runs up from the bottom edge.
        const x = r.left, y = H - r.bottom, w = r.width, hh = r.height;
        renderer.setViewport(x, y, w, hh); renderer.setScissor(x, y, w, hh);
        cam.aspect = w / hh; cam.updateProjectionMatrix();
        renderer.render(h.sc, cam);
      }
    });
    return () => { renderer.setAnimationLoop(null); removeEventListener("resize", fit); for (const h of heads) h.sc.traverse(o => o.material?.dispose?.()); env.dispose(); renderer.dispose(); };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps -- the set of agents is fixed for the life of the stage

  return <canvas ref={canvas} className="agent-heads" aria-hidden="true" />;
}
