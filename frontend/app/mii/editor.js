"use client";

import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "next/navigation";
import * as T from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { GLTFExporter } from "three/addons/exporters/GLTFExporter.js";
import Brand from "../brand";
import { buildMii, STYLES } from "./build";
import { SPEC, PRESETS, DEFAULTS } from "./params";

const GROUPS = [...new Set(SPEC.map(s => s[3]))];

export default function Editor() {
  const query = useSearchParams();
  const shot = query.get("shot") === "1"; // screenshot mode: canvas only, fixed pose
  const initial = PRESETS.find(p => p.id === query.get("preset")) || PRESETS[0];
  const [params, setParams] = useState(initial.params);
  const [presetId, setPresetId] = useState(initial.id);
  const [group, setGroup] = useState("Face");
  const [styleIx, setStyleIx] = useState(Math.max(0, STYLES.findIndex(st => st.id === query.get("style"))));
  const canvas = useRef(null), scene = useRef(null);

  useEffect(() => {
    const el = canvas.current;
    const renderer = new T.WebGLRenderer({ canvas: el, antialias: true, alpha: true, preserveDrawingBuffer: shot });
    renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
    const sc = new T.Scene(); scene.current = sc;
    const lights = new T.Group(); lights.name = "lights"; sc.add(lights);
    const cam = new T.PerspectiveCamera(28, 1, 0.1, 50); cam.position.set(0, 0.3, 11.2);
    const controls = new OrbitControls(cam, el);
    controls.enablePan = false; controls.enableZoom = false; controls.target.set(0, 0, 0);
    controls.autoRotate = !shot && !matchMedia("(prefers-reduced-motion: reduce)").matches;
    controls.autoRotateSpeed = 1.2;
    const fit = () => { const w = el.clientWidth, h = el.clientHeight; renderer.setSize(w, h, false); cam.aspect = w / h; cam.updateProjectionMatrix(); };
    const ro = new ResizeObserver(fit); ro.observe(el); fit();
    renderer.setAnimationLoop(() => { controls.update(); renderer.render(sc, cam); });
    return () => { ro.disconnect(); renderer.setAnimationLoop(null); controls.dispose(); renderer.dispose(); };
  }, [shot]);

  // Rebuild whenever params or style change; cheap enough (~60 meshes) that we don't diff.
  useEffect(() => {
    const sc = scene.current; if (!sc) return;
    const style = STYLES[styleIx], lights = sc.getObjectByName("lights"); lights.clear();
    if (style.shade === "toon") { lights.add(new T.AmbientLight("#ffffff", 1.1)); const sun = new T.DirectionalLight("#ffffff", 2.4); sun.position.set(-2, 4, 5); lights.add(sun); }
    else { lights.add(new T.HemisphereLight("#ffffff", "#d8dcd2", style.soft ? 3 : 2.4)); const sun = new T.DirectionalLight("#fff6ea", style.gloss ? 2 : style.soft ? 0.6 : 1.2); sun.position.set(2, 4, 3); lights.add(sun); }
    const head = buildMii(params, style); head.name = "mii"; sc.add(head);
    return () => { sc.remove(head); head.traverse(o => o.material?.dispose?.()); };
  }, [params, styleIx]);

  const set = (k, v) => { setParams(p => ({ ...p, [k]: v })); setPresetId(null); };
  const download = () => new GLTFExporter().parse(buildMii(params, STYLES[styleIx]), buf => {
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([buf], { type: "model/gltf-binary" }));
    a.download = `${presetId || "mii"}.glb`; a.click(); URL.revokeObjectURL(a.href);
  }, console.error, { binary: true });

  if (shot) return <canvas ref={canvas} className="mii-shot" aria-label="Avatar" />;

  return (
    <main className="shell mii">
      <header className="mii-head">
        <Brand />
        <nav aria-label="Main navigation"><a href="/">Atlas</a><a href="/mii" aria-current="page">Mii</a></nav>
      </header>
      <section className="mii-stage">
        <div className="mii-view">
          <canvas ref={canvas} aria-label="3D avatar preview, drag to rotate" tabIndex={0} />
          <div className="mii-actions">
            <button type="button" onClick={download}>Download .glb</button>
            <button type="button" onClick={() => navigator.clipboard.writeText(JSON.stringify(params))}>Copy JSON</button>
            <button type="button" onClick={() => { setParams(DEFAULTS); setPresetId(null); }}>Reset</button>
          </div>
        </div>
        <aside className="mii-panel" aria-label="Avatar options">
          <h1>Mii editor</h1>
          <label className="mii-style"><span>Style</span>
            <select value={styleIx} onChange={e => setStyleIx(+e.target.value)}>{STYLES.map((st, i) => <option key={st.id} value={i}>{i + 1}. {st.name}</option>)}</select>
          </label>
          <div className="mii-presets" role="list" aria-label="Presets">
            {PRESETS.map(p => (
              <button key={p.id} role="listitem" type="button" aria-pressed={presetId === p.id}
                onClick={() => { setParams(p.params); setPresetId(p.id); }}>
                <img src={`/miis/${p.id}.png`} alt="" width="56" height="56" /><span>{p.name}</span>
              </button>
            ))}
          </div>
          <div className="mii-tabs" role="tablist">
            {GROUPS.map(g => <button key={g} role="tab" type="button" aria-selected={group === g} onClick={() => setGroup(g)}>{g}</button>)}
          </div>
          <div className="mii-controls" role="tabpanel">
            {SPEC.filter(s => s[3] === group).map(([k, kind, opts]) => (
              <label key={k} className={`mii-${kind}`}>
                <span>{k.replace(/([A-Z])/g, " $1").toLowerCase()}</span>
                {kind === "range" && <input type="range" min="0" max="1" step="0.01" value={params[k]} onChange={e => set(k, +e.target.value)} />}
                {kind === "pick" && <select value={params[k]} onChange={e => set(k, +e.target.value)}>{opts.map((o, i) => <option key={o} value={i}>{o}</option>)}</select>}
                {kind === "palette" && <span className="mii-swatches">{opts.map((c, i) => (
                  <button key={c} type="button" style={{ background: c }} aria-label={`${k} ${i + 1}`} aria-pressed={params[k] === i} onClick={() => set(k, i)} />
                ))}</span>}
              </label>
            ))}
          </div>
        </aside>
      </section>
    </main>
  );
}
