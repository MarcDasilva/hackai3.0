"use client";

import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "next/navigation";
import * as T from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { GLTFExporter } from "three/addons/exporters/GLTFExporter.js";
import { RoomEnvironment } from "three/addons/environments/RoomEnvironment.js";
import Brand from "../brand";
import { buildFigure, PERSONALITIES, SAMPLES, FINISHES, FLOOR, CATALOG, catalogFigures } from "./build";

const EVERYONE = [...PERSONALITIES, ...SAMPLES];
const HAIRS = ["bald", ...CATALOG["hair-f"], ...CATALOG["hair-m"]], ACCS = ["none", ...CATALOG.accessories];
const HAIR_SET = new Set(HAIRS), ACC_SET = new Set(ACCS);
// A figure is its base personality with ONE hair and ONE accessory swapped in; everything else (colour, beard) stays.
const withParts = (p, hair, acc) => ({ ...p, features: [...p.features.filter(f => !HAIR_SET.has(f) && !ACC_SET.has(f) && f !== "hair"), ...(hair === "bald" ? [] : [hair]), ...(acc === "none" ? [] : [acc])] });
const partOf = (p, list, fallback) => list.find(n => p.features.includes(n)) || fallback;

// One light rig per finish. Key light direction is the SAME in every rig so the set reads as one.
const rigs = {
  studio: [["hemi", 0.4], ["key", 1.9], ["fill", 0.6], ["rim", 1.0]],
  soft: [["hemi", 1.3], ["key", 0.9], ["fill", 0.35]],
  rim: [["hemi", 0.4], ["key", 1.6], ["fill", 0.5], ["rim", 2.6]],
};
const lightAt = { key: [3, 6, 4], fill: [-4, 2, 3], rim: [-2.5, 4, -4.5] };

export default function Gallery() {
  const query = useSearchParams();
  const shot = query.get("shot") === "1"; // screenshot mode: canvas only, fixed pose
  const [person, setPerson] = useState(EVERYONE.find(p => p.id === query.get("who")) || PERSONALITIES[0]);
  const [hair, setHair] = useState(() => partOf(person, HAIRS, person.features.includes("hair") ? "hair" : "bald"));
  const [acc, setAcc] = useState(() => partOf(person, ACCS, "none"));
  const pick = (p) => { setPerson(p); setHair(partOf(p, HAIRS, p.features.includes("hair") ? "hair" : "bald")); setAcc(partOf(p, ACCS, "none")); };
  const figure = withParts(person, hair, acc);
  const step = (list, cur, d) => list[(list.indexOf(cur) + d + list.length) % list.length];
  const [finishIx, setFinishIx] = useState(Math.max(0, FINISHES.findIndex(f => f.id === query.get("finish"))));
  const canvas = useRef(null), scene = useRef(null), view = useRef(null);

  useEffect(() => {
    const el = canvas.current;
    const renderer = new T.WebGLRenderer({ canvas: el, antialias: true, alpha: true, preserveDrawingBuffer: shot });
    renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
    renderer.toneMapping = T.ACESFilmicToneMapping; renderer.toneMappingExposure = 0.82;
    renderer.shadowMap.enabled = true; renderer.shadowMap.type = T.VSMShadowMap;
    const sc = new T.Scene(); scene.current = sc;
    sc.environment = new T.PMREMGenerator(renderer).fromScene(new RoomEnvironment(), 0.04).texture;
    const cam = new T.PerspectiveCamera(28, 1, 0.1, 50); cam.position.set(0, 0.2, 13.5);
    const controls = new OrbitControls(cam, el);
    controls.enablePan = false; controls.enableZoom = false;
    controls.autoRotate = !shot && !matchMedia("(prefers-reduced-motion: reduce)").matches;
    controls.autoRotateSpeed = 1.2;
    const fit = () => { const w = el.clientWidth, h = el.clientHeight; renderer.setSize(w, h, false); cam.aspect = w / h; cam.updateProjectionMatrix(); if (shot && view.current) renderer.render(sc, view.current.cam); }; // resizing clears the buffer; shot mode has no loop to repaint
    const ro = new ResizeObserver(fit); ro.observe(el); fit();
    view.current = { renderer, cam };
    // Screenshot mode renders ONE frame per change; a loop starves the headless screenshot on a loaded machine.
    if (!shot) renderer.setAnimationLoop(() => { controls.update(); renderer.render(sc, cam); });
    return () => { ro.disconnect(); renderer.setAnimationLoop(null); controls.dispose(); renderer.dispose(); };
  }, [shot]);

  const sheet = query.get("sheet"); // "samples" | "all": grid of figures in one scene for contact sheets
  useEffect(() => {
    const sc = scene.current; if (!sc) return;
    const finish = FINISHES[finishIx], stage = new T.Group();
    sc.background = finish.background ? new T.Color(finish.background) : null;
    sc.environmentIntensity = finish.env;
    for (const [kind, intensity] of rigs[finish.rig]) {
      if (kind === "hemi") { stage.add(new T.HemisphereLight("#ffffff", "#c9cfc4", intensity)); continue; }
      const l = new T.DirectionalLight(kind === "rim" ? "#eef3ff" : "#fff6ea", intensity); l.position.set(...lightAt[kind]);
      if (kind === "key" && finish.shadow) { l.castShadow = true; l.shadow.mapSize.set(2048, 2048); l.shadow.radius = 8; l.shadow.blurSamples = 16; l.shadow.bias = -0.0005; Object.assign(l.shadow.camera, { left: -6, right: 6, top: 6, bottom: -6, near: 1, far: 30 }); l.shadow.camera.updateProjectionMatrix(); }
      stage.add(l);
    }
    const angle = (+query.get("angle") || 0) * Math.PI / 180;
    const people = sheet === "samples" ? SAMPLES : sheet === "all" ? EVERYONE : sheet in CATALOG ? catalogFigures(sheet) : [figure];
    const cols = sheet ? (+query.get("cols") || 10) : 1, dx = 4.6, dy = 7.6, rows = Math.ceil(people.length / cols);
    people.forEach((p, i) => { const fig = buildFigure(p, finish); fig.rotation.y = angle; fig.position.x += ((i % cols) - (cols - 1) / 2) * dx; fig.position.y += ((rows - 1) / 2 - Math.floor(i / cols)) * dy; stage.add(fig); });
    const { renderer, cam } = view.current;
    if (sheet) { const w = cols * dx, h = rows * dy; const o = new T.OrthographicCamera(-w / 2, w / 2, h / 2, -h / 2, 0.1, 100); o.position.set(0, 9, 30); o.lookAt(0, 0, 0); view.current.cam = o; renderer.setSize(Math.round(w * 44), Math.round(h * 44), true); } // slight elevation: a ground plane seen edge-on shows no shadow
    if (finish.shadow) for (const fig of stage.children.filter(o => o.isGroup)) { const ground = new T.Mesh(new T.PlaneGeometry(sheet ? dx : 40, sheet ? 4 : 40), new T.ShadowMaterial({ opacity: finish.background ? 0.5 : 0.22 })); ground.rotation.x = -Math.PI / 2; ground.position.set(fig.position.x, fig.position.y + FLOOR - (finish.pedestal ? 0.28 : 0), 0); ground.receiveShadow = true; stage.add(ground); }
    if (sheet && finish.shadow) { const key = stage.children.find(l => l.isDirectionalLight && l.castShadow); if (key) { key.position.multiplyScalar(5); Object.assign(key.shadow.camera, { left: -32, right: 32, top: 26, bottom: -26, near: 1, far: 90 }); key.shadow.camera.updateProjectionMatrix(); key.shadow.mapSize.set(2048, 2048); } } // bounds changed → projection must be rebuilt or shadows vanish
    sc.add(stage);
    if (shot) { renderer.render(sc, view.current.cam); renderer.render(sc, view.current.cam); }
    return () => { sc.remove(stage); stage.traverse(o => o.material?.dispose?.()); };
  }, [person, hair, acc, finishIx, query, sheet]);

  const download = () => new GLTFExporter().parse(buildFigure(figure, FINISHES[finishIx]), buf => {
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([buf], { type: "model/gltf-binary" }));
    a.download = `${person.id}.glb`; a.click(); URL.revokeObjectURL(a.href);
  }, console.error, { binary: true });

  if (shot) return <canvas ref={canvas} className="mii-shot" aria-label="Figure" />;

  return (
    <main className="shell mii">
      <header className="mii-head">
        <Brand />
        <nav aria-label="Main navigation"><a href="/atlas">Atlas</a><a href="/mii" aria-current="page">Figures</a></nav>
      </header>
      <section className="mii-stage">
        <div className="mii-view">
          <canvas ref={canvas} aria-label="3D figure preview, drag to rotate" tabIndex={0} />
          <div className="mii-cycle">
            {[["Hair", HAIRS, hair, setHair], ["Accessory", ACCS, acc, setAcc]].map(([label, list, cur, set]) => (
              <div key={label} role="group" aria-label={label}>
                <button type="button" aria-label={`Previous ${label.toLowerCase()}`} onClick={() => set(step(list, cur, -1))}>‹</button>
                <span><b>{label}</b> {cur}</span>
                <button type="button" aria-label={`Next ${label.toLowerCase()}`} onClick={() => set(step(list, cur, 1))}>›</button>
              </div>
            ))}
          </div>
          <div className="mii-actions"><button type="button" onClick={download}>Download .glb</button></div>
        </div>
        <aside className="mii-panel" aria-label="Figures">
          <h1>{person.name}</h1>
          <p className="mii-note">{figure.features.join(", ")}</p>
          <label className="mii-style"><span>Finish</span>
            <select value={finishIx} onChange={e => setFinishIx(+e.target.value)}>{FINISHES.map((f, i) => <option key={f.id} value={i}>{i + 1}. {f.name}</option>)}</select>
          </label>
          <div className="mii-presets" role="list" aria-label="Personalities">
            {EVERYONE.map(p => (
              <button key={p.id} role="listitem" type="button" aria-pressed={person.id === p.id} onClick={() => pick(p)}>
                <img src={`/miis/${p.id}.png`} alt="" width="56" height="56" /><span>{p.name.replace("The ", "")}</span>
              </button>
            ))}
          </div>
        </aside>
      </section>
    </main>
  );
}
