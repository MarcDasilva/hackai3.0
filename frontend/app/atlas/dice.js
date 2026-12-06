"use client";

import { useEffect, useRef } from "react";
import * as T from "three";
import { RoomEnvironment } from "three/addons/environments/RoomEnvironment.js";
import { RoundedBoxGeometry } from "three/addons/geometries/RoundedBoxGeometry.js";

/**
 * A felt die that tumbles slowly between the two figures on /atlas. `rolling` spins it fast (a search is
 * running); otherwise it drifts. Pips are ink discs on the six faces, laid out as a real die (opposite faces
 * sum to seven). Same renderer settings as the figure stage so the three sit in one light.
 */
/**
 * `settled` (the route is in): the die stops dead, squares up to a face, and throws confetti: ~90 felt squares in
 * the page palette burst from the die, fall under gravity and fade. Confetti is a simple instanced loop here so
 * it stays in the same light and shadow as the die; no library.
 */
export default function Dice({ rolling = false, settled = false }) {
  const canvas = useRef(null), state = useRef({ rolling, settled, burstAt: -1 });
  state.current.rolling = rolling;
  if (settled && !state.current.settled) state.current.burstAt = performance.now() / 1000; // burst ONCE, on the rising edge
  state.current.settled = settled;
  useEffect(() => {
    const el = canvas.current;
    const renderer = new T.WebGLRenderer({ canvas: el, antialias: true, alpha: true });
    renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
    renderer.toneMapping = T.ACESFilmicToneMapping; renderer.toneMappingExposure = 0.82;
    renderer.shadowMap.enabled = true; renderer.shadowMap.type = T.VSMShadowMap;
    const sc = new T.Scene();
    sc.environment = new T.PMREMGenerator(renderer).fromScene(new RoomEnvironment(), 0.04).texture;
    sc.environmentIntensity = 0.9; // glass wants more to reflect
    sc.add(new T.HemisphereLight("#ffffff", "#c9cfc4", 1.3));
    const key = new T.DirectionalLight("#fff6ea", 0.9); key.position.set(3, 6, 4); key.castShadow = true;
    key.shadow.mapSize.set(1024, 1024); key.shadow.radius = 8; key.shadow.blurSamples = 16; key.shadow.bias = -0.0005;
    Object.assign(key.shadow.camera, { left: -4, right: 4, top: 4, bottom: -4, near: 1, far: 30 }); key.shadow.camera.updateProjectionMatrix();
    sc.add(key, new T.DirectionalLight("#fff6ea", 0.35).translateX(-4).translateY(2).translateZ(3));
    const ground = new T.Mesh(new T.PlaneGeometry(20, 20), new T.ShadowMaterial({ opacity: 0.14 })); // a glass die throws a light shadow
    ground.rotation.x = -Math.PI / 2; ground.position.y = -1.9; ground.receiveShadow = true; sc.add(ground);

    const die = new T.Group();
    // Glass: alpha-blended clearcoat (transmission needs an opaque backdrop to refract, and this canvas is clear),
    // drawn after the pips so the dots on the far faces show through the near ones. Pips are dark discs.
    const body = new T.Mesh(new RoundedBoxGeometry(2, 2, 2, 6, 0.32), new T.MeshPhysicalMaterial({ color: "#ffffff", transparent: true, opacity: 0.28, roughness: 0.05, metalness: 0,
      clearcoat: 1, clearcoatRoughness: 0.03, envMapIntensity: 1.8, side: T.DoubleSide, depthWrite: false }));
    body.castShadow = true; body.renderOrder = 2; die.add(body);
    const pip = new T.MeshStandardMaterial({ color: "#242922", roughness: 0.6 });
    const disc = new T.CylinderGeometry(0.17, 0.17, 0.04, 24);
    const o = 0.52; // pip spread on a face
    const faces = { 1: [[0, 0]], 2: [[-o, o], [o, -o]], 3: [[-o, o], [0, 0], [o, -o]], 4: [[-o, o], [o, o], [-o, -o], [o, -o]], 5: [[-o, o], [o, o], [0, 0], [-o, -o], [o, -o]], 6: [[-o, o], [o, o], [-o, 0], [o, 0], [-o, -o], [o, -o]] };
    // face normal and the rotation that lays a Y-up disc flat on it: 1 top, 6 bottom, 2 front, 5 back, 3 right, 4 left
    const place = [[1, [0, 1, 0], [0, 0, 0]], [6, [0, -1, 0], [Math.PI, 0, 0]], [2, [0, 0, 1], [Math.PI / 2, 0, 0]], [5, [0, 0, -1], [-Math.PI / 2, 0, 0]], [3, [1, 0, 0], [0, 0, -Math.PI / 2]], [4, [-1, 0, 0], [0, 0, Math.PI / 2]]];
    for (const [n, [nx, ny, nz], rot] of place) {
      for (const [u, v] of faces[n]) {
        const m = new T.Mesh(disc, pip); m.rotation.set(...rot); m.renderOrder = 1;
        // u,v are the face's local axes: pick two axes perpendicular to the normal
        const ax = nx ? [0, 0, 1] : [1, 0, 0], ay = ny ? [0, 0, 1] : [0, 1, 0];
        m.position.set(nx * 0.98 + ax[0] * u + ay[0] * v, ny * 0.98 + ax[1] * u + ay[1] * v, nz * 0.98 + ax[2] * u + ay[2] * v); // just inside the glass
        die.add(m);
      }
    }
    sc.add(die);
    const cam = new T.PerspectiveCamera(28, 1, 0.1, 50); cam.position.set(0, 1.2, 9); cam.lookAt(0, 0, 0);
    const fit = () => { const w = el.clientWidth, h = el.clientHeight; renderer.setSize(w, h, false); cam.aspect = w / h; cam.updateProjectionMatrix(); };
    const ro = new ResizeObserver(fit); ro.observe(el); fit();
    const still = matchMedia("(prefers-reduced-motion: reduce)").matches;
    // Confetti: one mesh per square, pooled and hidden until a burst.
    const N = 90, PALETTE = ["#dc552b", "#f0a06a", "#242922", "#5b7a9a", "#7f9a4f", "#c9a227", "#c26d7a"];
    const bits = Array.from({ length: N }, (_, i) => {
      const m = new T.Mesh(new T.PlaneGeometry(0.16, 0.11), new T.MeshStandardMaterial({ color: PALETTE[i % PALETTE.length], roughness: 0.9, side: T.DoubleSide, transparent: true }));
      m.visible = false; m.castShadow = true; sc.add(m);
      return { m, v: new T.Vector3(), w: new T.Vector3(), born: -1 };
    });
    let burstDone = -1;
    const burst = now => {
      for (const b of bits) {
        const a = Math.random() * Math.PI * 2, up = 3 + Math.random() * 3.5, out = 1 + Math.random() * 2.2;
        b.m.position.copy(die.position); b.m.visible = true; b.m.material.opacity = 1; b.born = now;
        b.v.set(Math.cos(a) * out, up, Math.sin(a) * out * 0.6);
        b.w.set(Math.random() * 8 - 4, Math.random() * 8 - 4, Math.random() * 8 - 4);
        b.m.rotation.set(Math.random() * 3, Math.random() * 3, Math.random() * 3);
      }
    };
    let last = performance.now(), speed = 0.25;
    renderer.setAnimationLoop(() => {
      const now = performance.now(), dt = Math.min((now - last) / 1000, 0.05), t = now / 1000; last = now;
      // Eases between a lazy drift and a roll; the roll also lifts and drops the die a little.
      const st = state.current;
      if (st.settled) {
        // Stop: snap the spin off and ease each axis to the nearest quarter turn so a face squares up to the camera.
        speed = 0;
        const q = Math.PI / 2, k = 1 - Math.exp(-dt * 10);
        for (const ax of ["x", "y", "z"]) { const cur = die.rotation[ax], goal = Math.round(cur / q) * q; die.rotation[ax] = cur + (goal - cur) * k; }
        die.position.y += (0 - die.position.y) * k;
        if (st.burstAt > 0 && burstDone !== st.burstAt && !still) { burstDone = st.burstAt; burst(t); }
      } else {
        const want = still ? 0 : st.rolling ? 5 : 0.25;
        speed += (want - speed) * (1 - Math.exp(-dt * 3));
        die.rotation.x += dt * speed * 0.9; die.rotation.y += dt * speed; die.rotation.z += dt * speed * 0.35;
        die.position.y = (still ? 0 : Math.sin(t * 1.6) * 0.08) + (speed > 1 ? Math.abs(Math.sin(t * 7)) * 0.25 * Math.min(1, (speed - 1) / 4) : 0);
      }
      // Confetti flight: gravity, a little drag, tumble, and a fade over the last part of a 2.6 s life.
      for (const b of bits) {
        if (!b.m.visible) continue;
        const age = t - b.born;
        if (age > 2.6) { b.m.visible = false; continue; }
        b.v.y -= 9.8 * dt; b.v.multiplyScalar(1 - 0.9 * dt);
        b.m.position.addScaledVector(b.v, dt);
        b.m.rotation.x += b.w.x * dt; b.m.rotation.y += b.w.y * dt; b.m.rotation.z += b.w.z * dt;
        b.m.material.opacity = age < 1.8 ? 1 : 1 - (age - 1.8) / 0.8;
      }
      renderer.render(sc, cam);
    });
    return () => { ro.disconnect(); renderer.setAnimationLoop(null); for (const b of bits) { b.m.geometry.dispose(); b.m.material.dispose(); } renderer.dispose(); };
  }, []);
  return <canvas ref={canvas} className="dice-stage" aria-hidden="true" />;
}
