"use client";

import { useEffect, useRef } from "react";
import * as T from "three";
import { RoomEnvironment } from "three/addons/environments/RoomEnvironment.js";
import { buildFigure, FINISHES, FLOOR } from "../../../mii/build";
import { resolveFigure } from "../../../mii/personalities";
import { figureFor } from "../../../figure";

const FELT = FINISHES.find(f => f.id === "felt");
const INK = "#242922", MUTED = "#596157", LINE = "#d2d6cc", ORANGE = "#dc552b", GROUND = "#f4f0e8";
const FIG = 0.16;            // figure scale: a 5.2-unit figure stands about 0.83 units tall on the map
const GROW = 1.6, SHRINK = 0.84; // hovered figure vs the rest

/** Rolling ground, deterministic so the same route always draws the same hills. */
const height = (x, z) => 0.2 * Math.sin(x * 0.8 + 1.3) * Math.cos(z * 1.1 - 0.4) + 0.12 * Math.sin(x * 1.9 - z * 1.6 + 2) + 0.06 * Math.cos(x * 3.1 + z * 2.7);

/** Node positions: left to right, zig-zagging across the rail so the route reads as a track over ground, not a ruler. */
function layout(n) {
  const w = Math.min(10, 2.7 * (n - 1));
  return Array.from({ length: n }, (_, i) => {
    const x = n === 1 ? 0 : -w / 2 + (w * i) / (n - 1);
    const z = (i % 2 ? 1 : -1) * (0.55 + 0.45 * Math.abs(Math.sin(i * 2.3 + 0.7))) * (n === 1 ? 0 : 1);
    return new T.Vector3(x, height(x, z), z);
  });
}

/**
 * The route as a map: a felt ground, the hops as a jagged track laid over it, a dot per person with their
 * figure standing on it. Hovering (or focusing the name) grows that figure and shrinks the rest; clicking a
 * figure opens the profile. Names and hop labels are HTML, pinned to projected points every frame, so they
 * stay selectable and the evidence card under a hop is reachable by keyboard. Under 640px the page draws the
 * stacked timeline instead (path.js), so this never has to fit a phone.
 */
export default function PathMap({ view, profile, anchored, short, Evidence }) {
  const { nodes, hops } = view;
  const canvas = useRef(null), wrap = useRef(null);
  const nameEls = useRef([]), hopEls = useRef([]);
  const hot = useRef(null);      // index of the hovered/focused person
  const setHot = i => { hot.current = i; if (canvas.current) canvas.current.style.cursor = i == null ? "" : "pointer"; };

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

    // Ground: a low-poly slab with its grid showing faintly, the map's own paper.
    const geo = new T.PlaneGeometry(30, 16, 90, 48); geo.rotateX(-Math.PI / 2);
    const pos = geo.attributes.position;
    for (let i = 0; i < pos.count; i++) pos.setY(i, height(pos.getX(i), pos.getZ(i)));
    geo.computeVertexNormals();
    const ground = new T.Mesh(geo, new T.MeshStandardMaterial({ color: GROUND, roughness: 1, flatShading: true }));
    ground.receiveShadow = true; sc.add(ground);
    const grid = new T.Mesh(geo, new T.MeshBasicMaterial({ color: LINE, wireframe: true, transparent: true, opacity: 0.35 }));
    grid.position.y = 0.004; sc.add(grid);

    const pts = layout(nodes.length);
    const ink = new T.MeshStandardMaterial({ color: INK, roughness: 0.8 }), faint = new T.MeshStandardMaterial({ color: MUTED, roughness: 0.8 });
    // Track: each hop is a straight run sampled onto the ground so it climbs and dips with it.
    hops.forEach((hop, i) => {
      const a = pts[i], b = pts[i + 1], path = new T.CurvePath();
      let prev = a.clone(); prev.y += 0.045;
      for (let k = 1; k <= 28; k++) {
        const p = a.clone().lerp(b, k / 28); p.y = height(p.x, p.z) + 0.045;
        path.add(new T.LineCurve3(prev, p)); prev = p;
      }
      const weak = hop.type !== "coauthor" && hop.type !== "photo";
      const tube = new T.Mesh(new T.TubeGeometry(path, 56, weak ? 0.022 : 0.034, 8, false), weak ? faint : ink);
      tube.castShadow = true; sc.add(tube);
    });
    // Dots and figures. Every mesh of a figure carries its index so one raycast finds the person.
    const figs = pts.map((p, i) => {
      const dot = new T.Mesh(new T.CylinderGeometry(0.27, 0.27, 0.05, 40), ink);
      dot.position.set(p.x, p.y + 0.025, p.z); dot.receiveShadow = true; sc.add(dot);
      if (i === nodes.length - 1) {
        const ring = new T.Mesh(new T.TorusGeometry(0.38, 0.018, 8, 48), new T.MeshBasicMaterial({ color: ORANGE }));
        ring.rotation.x = Math.PI / 2; ring.position.set(p.x, p.y + 0.03, p.z); sc.add(ring);
      }
      const person = resolveFigure(i === 0 ? profile.figure : figureFor(nodes[i].id));
      const g = buildFigure(person, FELT); g.position.y = -FLOOR;
      g.traverse(o => { if (o.isMesh) o.userData.node = i; });
      const pivot = new T.Group(); pivot.position.set(p.x, p.y + 0.05, p.z); pivot.scale.setScalar(0); pivot.add(g); sc.add(pivot);
      return { pivot, g, s: 0, v: 0 };
    });

    const cam = new T.PerspectiveCamera(30, 1, 0.1, 80);
    const span = Math.max(6, (pts.at(-1).x - pts[0].x) + 3);
    const fit = () => {
      const w = box.clientWidth, h = box.clientHeight; renderer.setSize(w, h, false); cam.aspect = w / h; cam.updateProjectionMatrix();
      // Fit the route's span to the frame width. The route sits below the look-at point and the camera sways,
      // so the geometric distance gets 1.15 of headroom: first and last dot land about a tenth in from the edges.
      cam.userData.dist = ((span / 2) / (Math.tan((cam.fov * Math.PI) / 360) * cam.aspect)) * 1.15;
    };
    const ro = new ResizeObserver(fit); ro.observe(box); fit();

    const still = matchMedia("(prefers-reduced-motion: reduce)").matches;
    const ray = new T.Raycaster(), ndc = new T.Vector2(), aim = { x: 0, y: 0 };
    const pick = e => {
      const r = el.getBoundingClientRect();
      ndc.set(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
      aim.x = ndc.x; aim.y = ndc.y;
      ray.setFromCamera(ndc, cam);
      const hit = ray.intersectObjects(figs.map(f => f.g), true)[0];
      setHot(hit ? hit.object.userData.node : null);
    };
    const leave = () => setHot(null);
    const click = () => { if (hot.current != null) window.location.assign(`/r/${encodeURIComponent(nodes[hot.current].id)}`); };
    el.addEventListener("pointermove", pick); el.addEventListener("pointerleave", leave); el.addEventListener("click", click);

    const born = performance.now() / 1000, tmp = new T.Vector3();
    const place = (node, p, dx, dy) => {
      if (!node) return;
      tmp.copy(p).project(cam);
      node.style.left = `${((tmp.x + 1) / 2) * 100}%`; node.style.top = `${((1 - tmp.y) / 2) * 100}%`;
      node.style.transform = `translate(calc(-50% + ${dx}px), ${dy}px)`;
    };
    let last = performance.now();
    renderer.setAnimationLoop(() => {
      const now = performance.now(), dt = Math.min((now - last) / 1000, 0.05), t = now / 1000; last = now;
      // Camera: front and above, a slow drift plus a touch of pointer parallax; both off under reduced motion.
      const d = cam.userData.dist || 12, sway = still ? 0 : 1;
      // About 46 degrees above the ground, so the track reads as a map and the figures still show their faces.
      const ax = (Math.sin(t * 0.13) * 0.06 + aim.x * 0.05) * sway, ay = (aim.y * 0.03) * sway;
      cam.position.set(Math.sin(ax) * d, d * (0.72 + ay), Math.cos(ax) * d * 0.7);
      cam.lookAt(0, 0, 0.6);
      figs.forEach((f, i) => {
        // Entrance: each figure springs up in turn. Then: the hovered one grows, the rest step back.
        const age = t - born - i * 0.12, h = hot.current;
        const target = age < 0 ? 0 : (h == null ? 1 : h === i ? GROW : SHRINK) * FIG;
        if (still) f.s = target;
        else { f.v += ((target - f.s) * 140 - f.v * 13) * dt; f.s += f.v * dt; }
        f.pivot.scale.setScalar(Math.max(0, f.s));
        f.g.position.y = -FLOOR + (still ? 0 : Math.sin(t * 1.4 + i) * 0.12);
        f.g.rotation.y = still ? 0 : Math.sin(t * 0.5 + i * 1.7) * 0.12;
        place(nameEls.current[i], tmp.set(pts[i].x, pts[i].y, pts[i].z + 0.5), 0, 6);
        nameEls.current[i]?.classList.toggle("is-hot", h === i);
      });
      hops.forEach((_, i) => {
        const m = pts[i].clone().lerp(pts[i + 1], 0.5); m.y = height(m.x, m.z);
        place(hopEls.current[i], m, 0, -44);
      });
      renderer.render(sc, cam);
    });
    return () => {
      ro.disconnect(); el.removeEventListener("pointermove", pick); el.removeEventListener("pointerleave", leave); el.removeEventListener("click", click);
      renderer.setAnimationLoop(null); sc.traverse(o => { o.geometry?.dispose?.(); o.material?.dispose?.(); }); renderer.dispose();
    };
  }, [nodes, hops, profile.figure]);

  const last = nodes.length - 1;
  return (
    <div ref={wrap} className="map-wrap">
      <canvas ref={canvas} className="map-stage" aria-label="The route drawn as a map; the names below it are the same route as text" />
      {nodes.map((node, i) => (
        <a key={node.id} ref={e => { nameEls.current[i] = e; }} href={`/r/${encodeURIComponent(node.id)}`}
          className={["map-name", i === 0 && "map-start", i === last && "map-end", !node.expanded && i > 0 && "map-stub"].filter(Boolean).join(" ")}
          onMouseEnter={() => setHot(i)} onMouseLeave={() => setHot(null)} onFocus={() => setHot(i)} onBlur={() => setHot(null)}>
          <b>{i === 0 ? profile.display_name : node.name}</b>
          {i === 0 && <span className="chain-you">you</span>}
          <small>{i === 0 && anchored ? `via ${node.name}` : node.institution || (i > 0 && !node.expanded ? "not yet expanded" : "")}</small>
        </a>
      ))}
      {hops.map((hop, i) => (
        <div key={i} ref={e => { hopEls.current[i] = e; }} className="map-hop" data-type={hop.type}>
          <p className="chain-label">{short(hop)} <span className="chain-prob">{hop.probability.toFixed(2)}</span></p>
          <Evidence hop={hop} />
        </div>
      ))}
    </div>
  );
}
