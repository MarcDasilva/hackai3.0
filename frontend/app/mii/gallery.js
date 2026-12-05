"use client";

import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "next/navigation";
import * as T from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { GLTFExporter } from "three/addons/exporters/GLTFExporter.js";
import { RoomEnvironment } from "three/addons/environments/RoomEnvironment.js";
import Brand from "../brand";
import { buildFigure, PERSONALITIES, SAMPLES, FINISHES, FLOOR } from "./build";

const EVERYONE = [...PERSONALITIES, ...SAMPLES];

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
  const [finishIx, setFinishIx] = useState(Math.max(0, FINISHES.findIndex(f => f.id === query.get("finish"))));
  const canvas = useRef(null), scene = useRef(null);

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
    const fit = () => { const w = el.clientWidth, h = el.clientHeight; renderer.setSize(w, h, false); cam.aspect = w / h; cam.updateProjectionMatrix(); };
    const ro = new ResizeObserver(fit); ro.observe(el); fit();
    renderer.setAnimationLoop(() => { controls.update(); renderer.render(sc, cam); });
    return () => { ro.disconnect(); renderer.setAnimationLoop(null); controls.dispose(); renderer.dispose(); };
  }, [shot]);

  useEffect(() => {
    const sc = scene.current; if (!sc) return;
    const finish = FINISHES[finishIx], stage = new T.Group();
    sc.background = finish.background ? new T.Color(finish.background) : null;
    sc.environmentIntensity = finish.env;
    for (const [kind, intensity] of rigs[finish.rig]) {
      if (kind === "hemi") { stage.add(new T.HemisphereLight("#ffffff", "#c9cfc4", intensity)); continue; }
      const l = new T.DirectionalLight(kind === "rim" ? "#eef3ff" : "#fff6ea", intensity); l.position.set(...lightAt[kind]);
      if (kind === "key" && finish.shadow) { l.castShadow = true; l.shadow.mapSize.set(2048, 2048); l.shadow.radius = 8; l.shadow.blurSamples = 16; l.shadow.bias = -0.0005; Object.assign(l.shadow.camera, { left: -6, right: 6, top: 6, bottom: -6, near: 1, far: 30 }); }
      stage.add(l);
    }
    const fig = buildFigure(person, finish); fig.rotation.y = (+query.get("angle") || 0) * Math.PI / 180; stage.add(fig);
    if (finish.shadow) { const ground = new T.Mesh(new T.PlaneGeometry(40, 40), new T.ShadowMaterial({ opacity: finish.background ? 0.5 : 0.22 })); ground.rotation.x = -Math.PI / 2; ground.position.y = FLOOR + fig.position.y - (finish.pedestal ? 0.28 : 0); ground.receiveShadow = true; stage.add(ground); }
    sc.add(stage);
    return () => { sc.remove(stage); stage.traverse(o => o.material?.dispose?.()); };
  }, [person, finishIx, query]);

  const download = () => new GLTFExporter().parse(buildFigure(person, FINISHES[finishIx]), buf => {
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
          <div className="mii-actions"><button type="button" onClick={download}>Download .glb</button></div>
        </div>
        <aside className="mii-panel" aria-label="Figures">
          <h1>{person.name}</h1>
          <p className="mii-note">{person.features.join(", ")}</p>
          <label className="mii-style"><span>Finish</span>
            <select value={finishIx} onChange={e => setFinishIx(+e.target.value)}>{FINISHES.map((f, i) => <option key={f.id} value={i}>{i + 1}. {f.name}</option>)}</select>
          </label>
          <div className="mii-presets" role="list" aria-label="Personalities">
            {EVERYONE.map(p => (
              <button key={p.id} role="listitem" type="button" aria-pressed={person.id === p.id} onClick={() => setPerson(p)}>
                <img src={`/miis/${p.id}.png`} alt="" width="56" height="56" /><span>{p.name.replace("The ", "")}</span>
              </button>
            ))}
          </div>
        </aside>
      </section>
    </main>
  );
}
