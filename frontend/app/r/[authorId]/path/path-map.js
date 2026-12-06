"use client";

import { useEffect, useMemo, useRef, useState } from "react";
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
const first = name => String(name || "").split(" ")[0];

/**
 * Every found path on one map. The source and target sit at the two ends; each path's people run between
 * them in their own lane, zig-zagging a little, and a person shared by two paths is drawn once, where the
 * first path put them. The selected path is ink and full colour, the rest grey. Figures hover above an
 * invisible rolling surface (their shadows land on it), grow on hover or focus, and open the profile on
 * click. Names and hop labels are HTML pinned to projected points every frame. Paths are added as the
 * search finds them: nothing already on the map re-enters when an alternative lands.
 */
export default function PathMap({ views: given, sel, profile, anchored, short, Evidence, anchorWord = "via", spacious = false, onSelect, selfTag = true, talks = null }) {
  // A user outside the atlas is still the FIRST person on every route: the pages pass atlas-only views that start at
  // the anchor, and the map puts the user in front, joined to the anchor by a hop of its own — "known" when they
  // named that person in "who do you know" (anchorWord "you know"), else the embedding's stand-in. Indices are
  // unchanged, so onSelect(i) still means the caller's views[i].
  const views = useMemo(() => !anchored ? given : given.map(v => ({ ...v,
    nodes: [{ id: "me", name: profile.display_name, expanded: true }, { ...v.nodes[0], expanded: true }, ...v.nodes.slice(1)],
    hops: [{ type: anchorWord === "you know" ? "known" : "anchor", probability: 1 }, ...v.hops] })), [given, anchored, anchorWord, profile.display_name]);
  const anchorId = anchored && views.length ? views[0].nodes[1].id : null;
  const canvas = useRef(null), wrap = useRef(null);
  const nameEls = useRef(new Map()), hopEls = useRef(new Map());
  const world = useRef(null);
  const hot = useRef(null), hotTrack = useRef(null);
  // talks: author id -> talking point (false while it is written). One card follows the hovered figure.
  const talkEl = useRef(null);
  const [hotId, setHotId] = useState(null);
  const selectRef = useRef(onSelect); selectRef.current = onSelect;
  const [pinned, setPinned] = useState(null);   // a hop whose evidence stays open after a click, so its links can be reached
  const setHot = (id, track = null) => {
    hot.current = id; hotTrack.current = track; setHotId(id);
    const w = world.current;
    if (canvas.current && !(w && w.drag)) canvas.current.style.cursor = id != null || track != null ? "pointer" : "grab";
  };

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
    const w = { sc, cam, figs: new Map(), tracks: new Map(), pts: new Map(), picks: [], viewIndex: new Map(), span: 8, t0: performance.now() / 1000,
      ink: new T.MeshStandardMaterial({ color: INK, roughness: 0.8 }), grey: new T.MeshStandardMaterial({ color: GREY, roughness: 0.9 }),
      bead: new T.SphereGeometry(1, 10, 8), pickMat: new T.MeshBasicMaterial({ transparent: true, opacity: 0, depthWrite: false }),
      // The camera the cursor drives: drag turns and tilts, wheel zooms, shift-drag or a second button pans. Until the
      // first touch the map sways by itself; after it the user has the camera and the sway stops.
      orbit: { az: 0, el: 0.8, zoom: 1, pan: new T.Vector3(0, 0, 0), user: false }, drag: null };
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
      if (hit) return setHot(hit.object.userData.node);
      const tr = ray.intersectObjects(w.picks, false)[0];   // a track: the fat invisible tube around each hop
      setHot(null, tr ? tr.object.userData.key : null);
    };
    const leave = () => setHot(null);
    const o = w.orbit;
    const down = e => {
      if (e.button !== 0 && e.button !== 1 && e.button !== 2) return;
      w.drag = { x: e.clientX, y: e.clientY, moved: false, pan: e.button !== 0 || e.shiftKey };
      el.setPointerCapture?.(e.pointerId);
    };
    const move = e => {
      if (!w.drag) return pick(e);
      const dx = e.clientX - w.drag.x, dy = e.clientY - w.drag.y;
      if (!w.drag.moved && Math.hypot(dx, dy) < 4) return;
      w.drag.moved = true; o.user = true; el.style.cursor = "grabbing";
      if (w.drag.pan) {
        // Pan in the camera's own right and up, scaled to the distance so one pixel is one pixel at any zoom.
        const d = (cam.userData.dist || 12) * o.zoom, k = d / el.clientHeight * 1.6;
        const right = new T.Vector3().setFromMatrixColumn(cam.matrixWorld, 0), up = new T.Vector3().setFromMatrixColumn(cam.matrixWorld, 1);
        o.pan.addScaledVector(right, -dx * k).addScaledVector(up, dy * k);
      } else {
        o.az -= dx * 0.005;
        o.el = Math.min(1.5, Math.max(0.22, o.el + dy * 0.004));
      }
      w.drag.x = e.clientX; w.drag.y = e.clientY;
    };
    const up = e => {
      const d = w.drag; w.drag = null; el.style.cursor = "grab";
      if (!d) return;
      if (d.moved) return;
      // A click, not a drag. A figure on the drawn route opens the profile; one on an alternative selects that
      // route, as does the route's own line. Anything else unpins an open evidence card.
      pick(e);
      const chosenKey = w.chosenKey;
      if (hot.current != null) {
        const onChosen = w.tracks.get(chosenKey)?.ids.has(hot.current);
        const alt = [...w.tracks.values()].find(t => t !== w.tracks.get(chosenKey) && t.ids.has(hot.current));
        if (!onChosen && alt && selectRef.current) return selectRef.current(w.viewIndex.get(alt.key));
        return window.location.assign(`/r/${encodeURIComponent(hot.current)}`);
      }
      if (hotTrack.current != null && hotTrack.current !== chosenKey && selectRef.current) return selectRef.current(w.viewIndex.get(hotTrack.current));
      setPinned(null);
    };
    const wheel = e => { e.preventDefault(); o.user = true; o.zoom = Math.min(3, Math.max(0.45, o.zoom * Math.exp(e.deltaY * 0.0012))); };
    const menu = e => e.preventDefault();
    el.style.cursor = "grab"; el.style.touchAction = "none";
    el.addEventListener("pointerdown", down); el.addEventListener("pointermove", move); el.addEventListener("pointerup", up);
    el.addEventListener("pointerleave", leave); el.addEventListener("wheel", wheel, { passive: false }); el.addEventListener("contextmenu", menu);

    const tmp = new T.Vector3();
    const place = (node, p, dy) => {
      if (!node) return;
      tmp.copy(p).project(cam);
      node.style.left = `${((tmp.x + 1) / 2) * 100}%`; node.style.top = `${((1 - tmp.y) / 2) * 100}%`;
      node.style.transform = `translate(-50%, ${dy}px)`;
    };
    // Labels NEVER sit on each other or on a figure, and never leave the frame. Each frame, after projection, the
    // labels are placed one at a time in priority order (chosen route's names, its hop labels, then the alternatives')
    // into the first free spot from a short list per label: a name goes below its figure, else ABOVE its head, else
    // stepped further down or up; a hop label sits above its line, else below, else further out. A spot is free when
    // it is inside the map box and touches nothing already placed. When nothing is free (a dense cluster), the spot
    // with the least overlap wins. Last frame's spot is tried first so labels do not flicker between two spots.
    const area = (a, b) => Math.max(0, Math.min(a.right, b.right) - Math.max(a.left, b.left)) * Math.max(0, Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top));
    const shifted = (r, dx, dy) => DOMRectReadOnly.fromRect({ x: r.x + dx, y: r.y + dy, width: r.width, height: r.height });
    const declutter = () => {
      const boxR = box.getBoundingClientRect(), chosenKey = w.chosenKey;
      const placed = [];
      // Figures are obstacles: the box from a figure's feet to its head on screen. Names remember their figure's
      // head height so "above the head" is a real spot.
      const headPx = (w.headPx = new Map()), figRects = (w.figRects = new Map());
      for (const [id, f] of w.figs) {
        const foot = tmp.set(f.p.x, f.p.y + HOVER, f.p.z).project(cam), fx = ((foot.x + 1) / 2) * boxR.width + boxR.left, fy = ((1 - foot.y) / 2) * boxR.height + boxR.top;
        const head = tmp.set(f.p.x, f.p.y + HOVER + 5.2 * Math.max(0.01, f.s), f.p.z).project(cam), hy = ((1 - head.y) / 2) * boxR.height + boxR.top;
        const half = Math.max(10, (fy - hy) * 0.32);
        const fr = DOMRectReadOnly.fromRect({ x: fx - half, y: hy, width: half * 2, height: Math.max(1, fy - hy) });
        placed.push(fr); figRects.set(id, fr);
        headPx.set(id, fy - hy);
      }
      const items = [];
      for (const [id, el] of nameEls.current) {
        const alt = el.classList.contains("map-alt"), r = el.getBoundingClientRect(), up = -(headPx.get(id) || 60) - r.height - 10;
        // base 8 is where place() put it; spots are offsets from there. Horizontal nudges only as a last resort.
        // Spots, nearest first: below, above the head, then stepped further out, then sideways, then sideways AND out.
        const spots = [[0, 8], [0, up], [0, 20], [0, 32], [0, up - 14], [0, 46], [0, up - 28], [0, 62], [0, up - 44], [-40, 8], [40, 8], [-40, up], [40, up], [0, 80], [0, up - 62], [0, 100], [0, up - 82]];
        for (const dx of [-70, 70, -100, 100]) for (const dy of [8, up, 40, up - 32, 80, up - 72]) spots.push([dx, dy]);
        items.push({ el, r, base: 8, pri: alt ? 2 : 0, spots });
      }
      for (const [k, el] of hopEls.current) {
        const alt = !k.startsWith(chosenKey + "#"), r = el.getBoundingClientRect();
        const spots = [[0, -40], [0, 14], [0, -58], [0, 30], [0, -76], [0, 48], [-36, -40], [36, -40], [0, -94], [0, 66], [-36, 14], [36, 14], [-70, -40], [70, -40], [-70, 14], [70, 14], [0, -112], [0, 84]];
        items.push({ el, r, base: -40, pri: alt ? 3 : 1, spots });
      }
      items.sort((a, b) => a.pri - b.pri || a.r.left - b.r.left);
      for (const it of items) {
        const last = it.el.__spot;
        const order = last ? [last, ...it.spots.filter(s => s[0] !== last[0] || s[1] !== last[1])] : it.spots;
        let best = null, bestCost = Infinity;
        for (const [dx, dy] of order) {
          const r = shifted(it.r, dx, dy - it.base);
          if (r.top < boxR.top + 2 || r.bottom > boxR.bottom - 2 || r.left < boxR.left || r.right > boxR.right) continue;
          let cost = 0;
          for (const o of placed) { cost += area(r, o); if (cost >= bestCost) break; }
          if (cost < bestCost) { best = [dx, dy, r]; bestCost = cost; }
          if (cost === 0) break;
        }
        if (!best) { const [dx, dy] = order[0]; best = [dx, dy, shifted(it.r, dx, dy - it.base)]; }
        const [dx, dy, r] = best;
        it.el.__spot = [dx, dy];
        placed.push(r);
        it.el.style.transform = `translate(calc(-50% + ${dx}px), ${dy}px)`;
      }
      // Far out, the alternatives' hop labels are clutter: the lines still show the routes.
      box.toggleAttribute("data-far", o.zoom > 1.6);
    };
    // The talking-point card never covers a figure: it tries below the hovered person (under their name), above their
    // head, then to their right and left, and takes the first spot inside the map that touches no figure (padded) and
    // not their own name. If every spot touches something, the least overlap wins. Last frame's spot is tried first,
    // so the card does not jump between two spots while the figure bobs.
    const PAD = 10;
    const placeTalk = h => {
      const card = talkEl.current, nameEl = h != null && nameEls.current.get(h), F = h != null && w.figRects?.get(h);
      if (!card || !nameEl || !F || !card.childElementCount) return;
      const br = box.getBoundingClientRect(), N = nameEl.getBoundingClientRect(), cw = card.offsetWidth, ch = card.offsetHeight;
      const top = Math.min(F.top, N.top), bottom = Math.max(F.bottom, N.bottom), cx = F.left + F.width / 2, cy = F.top + F.height / 2;
      const spots = {
        below: [cx - cw / 2, bottom + 8], above: [cx - cw / 2, top - ch - 8],
        right: [Math.max(F.right, N.right) + 12, cy - ch / 2], left: [Math.min(F.left, N.left) - cw - 12, cy - ch / 2],
      };
      const order = card.__spot ? [card.__spot, ...Object.keys(spots).filter(k => k !== card.__spot)] : Object.keys(spots);
      const avoid = [...w.figRects.values()].map(r => DOMRectReadOnly.fromRect({ x: r.x - PAD, y: r.y - PAD, width: r.width + PAD * 2, height: r.height + PAD * 2 })).concat(N);
      let best = null, bestCost = Infinity;
      for (const k of order) {
        // Clamp into the map; a clamp that drags the card back over a figure shows up as overlap below.
        const x = Math.min(Math.max(spots[k][0], br.left + 4), br.right - cw - 4), y = Math.min(Math.max(spots[k][1], br.top + 4), br.bottom - ch - 4);
        const r = DOMRectReadOnly.fromRect({ x, y, width: cw, height: ch });
        const cost = avoid.reduce((sum, o) => sum + area(r, o), 0);
        if (cost < bestCost) { best = { k, x, y }; bestCost = cost; }
        if (cost === 0) break;
      }
      card.__spot = best.k;
      card.style.transform = `translate(${best.x - br.left}px, ${best.y - br.top}px)`;
    };
    let last = performance.now();
    renderer.setAnimationLoop(() => {
      const now = performance.now(), dt = Math.min((now - last) / 1000, 0.05), t = now / 1000; last = now;
      // Camera: the orbit the cursor set, or a slow drift with a touch of pointer parallax before anyone touched it.
      const d = (cam.userData.dist || 12) * o.zoom, sway = still || o.user ? 0 : 1;
      const ax = o.az + (Math.sin(t * 0.13) * 0.06 + aim.x * 0.05) * sway, ay = (aim.y * 0.03) * sway;
      cam.position.set(o.pan.x + Math.sin(ax) * d, o.pan.y + d * (o.el + ay), o.pan.z + Math.cos(ax) * d * 0.83);
      cam.lookAt(o.pan.x, o.pan.y + 0.1, o.pan.z + 0.2);
      const h = hot.current;
      let i = 0;
      for (const [id, f] of w.figs) {
        // Entrance: each figure springs up in turn from when it was added. Then: the hovered one grows, the rest step back.
        const age = t - f.born, target = age < 0 ? 0 : (h == null ? 1 : h === id ? GROW : SHRINK) * (w.fig || FIG);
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
      declutter();
      placeTalk(h);
      renderer.render(sc, cam);
    });
    return () => {
      ro.disconnect(); el.removeEventListener("pointerdown", down); el.removeEventListener("pointermove", move); el.removeEventListener("pointerup", up);
      el.removeEventListener("pointerleave", leave); el.removeEventListener("wheel", wheel); el.removeEventListener("contextmenu", menu);
      renderer.setAnimationLoop(null); sc.traverse(o => { o.geometry?.dispose?.(); o.material?.dispose?.(); }); renderer.dispose(); world.current = null;
    };
  }, []);

  // Sync the scene to the paths: place new people and tracks, then colour by selection.
  useEffect(() => {
    const w = world.current; if (!w || !views.length) return;
    const longest = Math.max(...views.map(v => v.nodes.length));
    // spacious (the expanded modal): more room between people, wider lanes, larger figures.
    const width = Math.min(spacious ? 20 : 11, (spacious ? 4.8 : 3) * (longest - 1));
    const lanes = spacious ? [0, 6.2, -6.2] : LANES;
    w.viewIndex = new Map(views.map((v, i) => [pathKey(v), i]));
    w.fig = FIG * (spacious ? 1.25 : 1);
    const source = views[0].nodes[0], target = views[0].nodes.at(-1);
    const put = (id, x, z) => { if (!w.pts.has(id)) w.pts.set(id, new T.Vector3(x, height(x, z), z)); return w.pts.get(id); };
    put(source.id, -width / 2, 0); put(target.id, width / 2, 0);
    views.forEach(view => {
      const key = pathKey(view);
      if (w.tracks.has(key)) return;
      const lane = lanes[w.tracks.size % lanes.length];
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
        // An invisible tube around the hop is what the cursor hits: beads are too small to click.
        const len = a.distanceTo(b), tube = new T.Mesh(new T.CylinderGeometry(0.28, 0.28, len, 8, 1, true), w.pickMat);
        tube.position.copy(a).lerp(b, 0.5); tube.position.y += 0.1; tube.quaternion.setFromUnitVectors(new T.Vector3(0, 1, 0), b.clone().sub(a).normalize());
        tube.userData.key = key; w.sc.add(tube); w.picks.push(tube);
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
    w.chosenKey = chosen?.key;
    for (const tr of w.tracks.values()) tr.beads.forEach(b => { b.material = tr === chosen ? w.ink : w.grey; });
    for (const [id, f] of w.figs) f.mats.forEach(({ o, full, grey }) => { o.material = chosen?.ids.has(id) ? full : grey; });
  }, [views, sel, profile.figure, spacious]);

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
          onClick={e => { if (!onChosen.has(node.id) && onSelect) { e.preventDefault(); const i = views.findIndex(v => v.nodes.some(n => n.id === node.id)); if (i >= 0) onSelect(i); } }}
          onMouseEnter={() => setHot(node.id)} onMouseLeave={() => setHot(null)} onFocus={() => setHot(node.id)} onBlur={() => setHot(null)}>
          <b>{node.id === source ? profile.display_name : node.name}</b>
          {node.id === source && selfTag && <span className="chain-you">you</span>}
          <small>{node.id === anchorId ? [anchorWord, node.institution].filter(Boolean).join(" · ") : node.institution || (node.id !== source && !node.expanded ? "not yet expanded" : "")}</small>
        </a>
      ))}
      {talks && hotId != null && talks[hotId] !== undefined && onChosen.has(hotId) && (
        <div ref={talkEl} className="map-talk" role="tooltip">
          <p className="map-talk-kicker">{`Your note to ${first(seen.get(hotId)?.name)}`}</p>
          {talks[hotId] === false ? <p className="map-talk-wait">Reading how these people connect…</p> : <p>{talks[hotId]}</p>}
        </div>
      )}
      {views.map(view => view.hops.map((hop, i) => {
        // The user→anchor hop is the SAME segment on every route: one label, on the chosen route, not one per path.
        if (anchored && i === 0 && pathKey(view) !== chosenKey) return null;
        const k = `${pathKey(view)}#${i}`;
        return (
          <div key={k} ref={e => { if (e) hopEls.current.set(k, e); else hopEls.current.delete(k); }}
            className={pathKey(view) === chosenKey ? "map-hop" : "map-hop map-alt"} data-type={hop.type} data-pinned={pinned === k ? "" : undefined}
            onClick={() => { if (pathKey(view) !== chosenKey && onSelect) return onSelect(views.indexOf(view)); setPinned(p => (p === k ? null : k)); }}>
            <p className="chain-label">{short(hop)}</p>
            <Evidence hop={hop} />
          </div>
        );
      }))}
    </div>
  );
}
