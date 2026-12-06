"use client";

import { useEffect, useRef } from "react";
import * as T from "three";
import { RoomEnvironment } from "three/addons/environments/RoomEnvironment.js";
import { buildFigure, FINISHES, FLOOR } from "../../../mii/build";
import { resolveFigure } from "../../../mii/personalities";
import { figureFor } from "../../../figure";

const FELT = FINISHES.find(f => f.id === "felt");
const INK = "#242922", GREY = "#b4b8ae", ORANGE = "#dc552b";
const FIG = 0.16;                 // figure scale: a 5.2-unit figure stands about 0.83 units tall on the map
const GROW = 1.6, SHRINK = 0.84;  // hovered figure vs the rest
const HOVER = 0.32;               // how high the figures float above the surface
const LANES = [0, 3.2, -3.2];     // z offset per path, in order of arrival: the first found runs down the middle

/** Rolling ground, deterministic so the same route always draws the same hills. Invisible: it only catches shadows. */
const height = (x, z) => 0.2 * Math.sin(x * 0.8 + 1.3) * Math.cos(z * 1.1 - 0.4) + 0.12 * Math.sin(x * 1.9 - z * 1.6 + 2) + 0.06 * Math.cos(x * 3.1 + z * 2.7);
const pathKey = view => view.nodes.map(n => n.id).join(">");

/**
 * Every found path on one map. The source and target sit at the two ends; each path's people run between
 * them in their own lane, zig-zagging a little, and a person shared by two paths is drawn once, where the
 * first path put them. The selected path is ink and full colour, the rest grey. Figures hover above an
 * invisible rolling surface (their shadows land on it), grow on hover or focus, and open the profile on
 * click. Names and hop labels are HTML pinned to projected points every frame. Paths are added as the
 * search finds them: nothing already on the map re-enters when an alternative lands.
 */
export default function PathMap({ views, sel, profile, anchored, short, Evidence, anchorWord = "via" }) {
  const canvas = useRef(null), wrap = useRef(null);
  const nameEls = useRef(new Map()), hopEls = useRef(new Map());
  const world = useRef(null);
  const hot = useRef(null);
  const setHot = id => { hot.current = id; if (canvas.current) canvas.current.style.cursor = id == null ? "" : "pointer"; };

  useEffect(() => {
    const el = canvas.current, box = wrap.current;
    const renderer = new T.WebGLRenderer({ canvas: el, antialias: true, alpha: true });
    renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
    renderer.toneMapping = T.ACESFilmicToneMapping; renderer.toneMappingExposure = 0.9;
    renderer.shadowMap.enabled = true; renderer.shadowMap.type = T.VSMShadowMap;
    const sc = new T.Scene();
    sc.environment = new T.PMREMGenerator(renderer).fromScene(new RoomEnvironment(), 0.04).texture;
    sc.environmentIntensity = FELT.env;
    sc.add(new T.HemisphereLight("#ffffff", "#d8d4c8", 1.2));
    const key = new T.DirectionalLight("#fff6ea", 1.0); key.position.set(4, 8, 5); key.castShadow = true;
    key.shadow.mapSize.set(2048, 2048); key.shadow.radius = 6; key.shadow.blurSamples = 12; key.shadow.bias = -0.0004;
    Object.assign(key.shadow.camera, { left: -16, right: 16, top: 10, bottom: -10, near: 1, far: 40 }); key.shadow.camera.updateProjectionMatrix();
    sc.add(key);
    // The page's paper is the map; this surface only catches shadows, which is what makes the figures hover ON it.
    const geo = new T.PlaneGeometry(34, 30, 68, 60); geo.rotateX(-Math.PI / 2);
    const pos = geo.attributes.position;
    for (let i = 0; i < pos.count; i++) pos.setY(i, height(pos.getX(i), pos.getZ(i)));
    geo.computeVertexNormals();
    const ground = new T.Mesh(geo, new T.ShadowMaterial({ opacity: 0.16 })); ground.receiveShadow = true; sc.add(ground);

    const cam = new T.PerspectiveCamera(30, 1, 0.1, 80);
    const w = { sc, cam, figs: new Map(), tracks: new Map(), pts: new Map(), span: 8, t0: performance.now() / 1000,
      ink: new T.MeshStandardMaterial({ color: INK, roughness: 0.8 }), grey: new T.MeshStandardMaterial({ color: GREY, roughness: 0.9 }),
      bead: new T.SphereGeometry(1, 10, 8) };
    world.current = w;
    const fit = () => {
      const bw = box.clientWidth, bh = box.clientHeight; renderer.setSize(bw, bh, false); cam.aspect = bw / bh; cam.updateProjectionMatrix();
      // Fit the route's span to the frame width, with headroom for the camera sway: the end figures land about a tenth in.
      cam.userData.dist = ((w.span / 2) / (Math.tan((cam.fov * Math.PI) / 360) * cam.aspect)) * 1.15;
    };
    w.fit = fit;
    const ro = new ResizeObserver(fit); ro.observe(box); fit();

    const still = matchMedia("(prefers-reduced-motion: reduce)").matches;
    const ray = new T.Raycaster(), ndc = new T.Vector2(), aim = { x: 0, y: 0 };
    const pick = e => {
      const r = el.getBoundingClientRect();
      ndc.set(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
      aim.x = ndc.x; aim.y = ndc.y;
      ray.setFromCamera(ndc, cam);
      const hit = ray.intersectObjects([...w.figs.values()].map(f => f.g), true)[0];
      setHot(hit ? hit.object.userData.node : null);
    };
    const leave = () => setHot(null);
    const click = () => { if (hot.current != null) window.location.assign(`/r/${encodeURIComponent(hot.current)}`); };
    el.addEventListener("pointermove", pick); el.addEventListener("pointerleave", leave); el.addEventListener("click", click);

    const tmp = new T.Vector3();
    const place = (node, p, dy) => {
      if (!node) return;
      tmp.copy(p).project(cam);
      node.style.left = `${((tmp.x + 1) / 2) * 100}%`; node.style.top = `${((1 - tmp.y) / 2) * 100}%`;
      node.style.transform = `translate(-50%, ${dy}px)`;
    };
    let last = performance.now();
    renderer.setAnimationLoop(() => {
      const now = performance.now(), dt = Math.min((now - last) / 1000, 0.05), t = now / 1000; last = now;
      // Camera: about 30 degrees above the ground, a slow drift plus a touch of pointer parallax; both off under reduced motion.
      const d = cam.userData.dist || 12, sway = still ? 0 : 1;
      const ax = (Math.sin(t * 0.13) * 0.06 + aim.x * 0.05) * sway, ay = (aim.y * 0.03) * sway;
      cam.position.set(Math.sin(ax) * d, d * (0.56 + ay), Math.cos(ax) * d * 0.83);
      cam.lookAt(0, 0.1, 0.2);
      const h = hot.current;
      let i = 0;
      for (const [id, f] of w.figs) {
        // Entrance: each figure springs up in turn from when it was added. Then: the hovered one grows, the rest step back.
        const age = t - f.born, target = age < 0 ? 0 : (h == null ? 1 : h === id ? GROW : SHRINK) * FIG;
        if (still) f.s = target;
        else { f.v += ((target - f.s) * 140 - f.v * 13) * dt; f.s += f.v * dt; }
        f.pivot.scale.setScalar(Math.max(0, f.s));
        f.pivot.position.y = f.p.y + HOVER + (still ? 0 : Math.sin(t * 1.3 + i * 1.1) * 0.06);
        f.g.rotation.y = still ? 0 : Math.sin(t * 0.5 + i * 1.7) * 0.12;
        const nameEl = nameEls.current.get(id);
        place(nameEl, tmp.set(f.p.x, f.p.y, f.p.z + 0.45), 8);
        nameEl?.classList.toggle("is-hot", h === id);
        i++;
      }
      for (const tr of w.tracks.values()) tr.mids.forEach((m, k) => place(hopEls.current.get(`${tr.key}#${k}`), m, -40));
      renderer.render(sc, cam);
    });
    return () => {
      ro.disconnect(); el.removeEventListener("pointermove", pick); el.removeEventListener("pointerleave", leave); el.removeEventListener("click", click);
      renderer.setAnimationLoop(null); sc.traverse(o => { o.geometry?.dispose?.(); o.material?.dispose?.(); }); renderer.dispose(); world.current = null;
    };
  }, []);

  // Sync the scene to the paths: place new people and tracks, then colour by selection.
  useEffect(() => {
    const w = world.current; if (!w || !views.length) return;
    const longest = Math.max(...views.map(v => v.nodes.length));
    const width = Math.min(11, 3 * (longest - 1));
    const source = views[0].nodes[0], target = views[0].nodes.at(-1);
    const put = (id, x, z) => { if (!w.pts.has(id)) w.pts.set(id, new T.Vector3(x, height(x, z), z)); return w.pts.get(id); };
    put(source.id, -width / 2, 0); put(target.id, width / 2, 0);
    views.forEach(view => {
      const key = pathKey(view);
      if (w.tracks.has(key)) return;
      const lane = LANES[w.tracks.size % LANES.length];
      const n = view.nodes.length;
      view.nodes.forEach((node, i) => {
        if (i === 0 || i === n - 1) return;
        const x = -width / 2 + (width * i) / (n - 1);
        const z = lane + (i % 2 ? 0.35 : -0.35) * (0.6 + 0.4 * Math.abs(Math.sin(i * 2.3 + 0.7)));
        put(node.id, x, z);
      });
      // Figures for anyone not yet on the map.
      view.nodes.forEach(node => {
        if (w.figs.has(node.id)) return;
        const p = w.pts.get(node.id);
        const person = resolveFigure(node.id === source.id ? profile.figure : figureFor(node.id));
        const g = buildFigure(person, FELT); g.position.y = -FLOOR;
        const mats = [];
        g.traverse(o => { if (o.isMesh) { o.userData.node = node.id; const grey = o.material.clone(); grey.color.lerp(new T.Color(GREY), 0.75); mats.push({ o, full: o.material, grey }); } });
        const pivot = new T.Group(); pivot.position.set(p.x, p.y + HOVER, p.z); pivot.scale.setScalar(0); pivot.add(g); w.sc.add(pivot);
        if (node.id === target.id) {
          const ring = new T.Mesh(new T.TorusGeometry(0.34, 0.016, 8, 48), new T.MeshBasicMaterial({ color: ORANGE }));
          ring.rotation.x = Math.PI / 2; ring.position.set(p.x, p.y + 0.02, p.z); w.sc.add(ring);
        }
        w.figs.set(node.id, { pivot, g, p, mats, s: 0, v: 0, born: performance.now() / 1000 + w.figs.size * 0.12 });
      });
      // The track: a dotted line, one bead every 0.2 units along each straight hop, each bead on the surface.
      const beads = [], mids = [], m4 = new T.Matrix4();
      view.hops.forEach((hop, i) => {
        const a = w.pts.get(view.nodes[i].id), b = w.pts.get(view.nodes[i + 1].id);
        const weak = hop.type !== "coauthor" && hop.type !== "photo";
        const count = Math.max(2, Math.round(a.distanceTo(b) / 0.2)), r = weak ? 0.028 : 0.04;
        const line = new T.InstancedMesh(w.bead, w.ink, count - 1);
        for (let k = 1; k < count; k++) {
          const q = a.clone().lerp(b, k / count); q.y = height(q.x, q.z) + r;
          line.setMatrixAt(k - 1, m4.makeScale(r, r, r).setPosition(q));
        }
        line.castShadow = true; w.sc.add(line); beads.push(line);
        // First and last hops carry their label nearer the middle person: at the two ends every lane converges.
        const at = i === 0 ? 0.64 : i === view.hops.length - 1 ? 0.36 : 0.5;
        const m = a.clone().lerp(b, at); m.y = height(m.x, m.z); mids.push(m);
      });
      w.tracks.set(key, { key, beads, mids, ids: new Set(view.nodes.map(n => n.id)) });
    });
    w.span = Math.max(6, width + 3); w.fit?.();
    wrap.current?.setAttribute("data-paths", String(w.tracks.size));
    // Colour: the selected path in ink and full colour, everyone and everything else grey.
    const chosen = w.tracks.get(pathKey(views[sel] || views[0]));
    for (const tr of w.tracks.values()) tr.beads.forEach(b => { b.material = tr === chosen ? w.ink : w.grey; });
    for (const [id, f] of w.figs) f.mats.forEach(({ o, full, grey }) => { o.material = chosen?.ids.has(id) ? full : grey; });
  }, [views, sel, profile.figure]);

  // Unique people in first-seen order, and every path's hops, for the HTML layer.
  const seen = new Map();
  views.forEach(v => v.nodes.forEach(n => { if (!seen.has(n.id)) seen.set(n.id, n); }));
  const people = [...seen.values()];
  const chosenKey = pathKey(views[sel] || views[0]);
  const onChosen = new Set((views[sel] || views[0]).nodes.map(n => n.id));
  const source = views[0].nodes[0].id, target = views[0].nodes.at(-1).id;
  return (
    <div ref={wrap} className="map-wrap">
      <canvas ref={canvas} className="map-stage" aria-label="The routes drawn as a map; the names below it are the same routes as text" />
      {people.map(node => (
        <a key={node.id} ref={e => { if (e) nameEls.current.set(node.id, e); else nameEls.current.delete(node.id); }} href={`/r/${encodeURIComponent(node.id)}`}
          className={["map-name", node.id === source && "map-start", node.id === target && "map-end", !onChosen.has(node.id) && "map-alt", !node.expanded && node.id !== source && "map-stub"].filter(Boolean).join(" ")}
          onMouseEnter={() => setHot(node.id)} onMouseLeave={() => setHot(null)} onFocus={() => setHot(node.id)} onBlur={() => setHot(null)}>
          <b>{node.id === source ? profile.display_name : node.name}</b>
          {node.id === source && <span className="chain-you">you</span>}
          <small>{node.id === source && anchored ? `${anchorWord} ${node.name}` : node.institution || (node.id !== source && !node.expanded ? "not yet expanded" : "")}</small>
        </a>
      ))}
      {views.map(view => view.hops.map((hop, i) => {
        const k = `${pathKey(view)}#${i}`;
        return (
          <div key={k} ref={e => { if (e) hopEls.current.set(k, e); else hopEls.current.delete(k); }}
            className={pathKey(view) === chosenKey ? "map-hop" : "map-hop map-alt"} data-type={hop.type}>
            <p className="chain-label">{short(hop)} <span className="chain-prob">{hop.probability.toFixed(2)}</span></p>
            <Evidence hop={hop} />
          </div>
        );
      }))}
    </div>
  );
}
