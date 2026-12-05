"use client";

import { useEffect, useLayoutEffect, useRef } from "react";
import { useCurrentFrame, useVideoConfig } from "remotion";
import { geoInterpolate } from "d3-geo";
import { hubs, routes } from "./globe-geography";
import { createGlobeRenderer } from "./globe-renderer";
import { globeLook } from "./globe-styles";

const rad = Math.PI / 180;
function unit([lon, lat]) {
  return [
    Math.cos(lat * rad) * Math.cos(lon * rad),
    Math.cos(lat * rad) * Math.sin(lon * rad),
    Math.sin(lat * rad),
  ];
}
const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const cities = Object.entries(hubs).map(([name, coordinates]) => ({ name, point: unit(coordinates) }));
const signals = routes.map((route) => geoInterpolate(...route.coordinates));
const pulses = ["Princeton", "London", "Tokyo", "Nairobi", "Berkeley"].map((name) => unit(hubs[name]));

const landmarks = cities.map(({ name }) => (
  <g key={name}>
    <circle r="3.6" opacity=".14" />
    <circle r="1.8" />
  </g>
));
const movingSignals = signals.map((_, i) => <circle key={i} r="1.25" />);
// ASCII look: cities and signals are glyphs too, so nothing round survives on the globe.
const glyph = (text, size) => <text fontFamily="ui-monospace, Menlo, monospace" fontSize={size} fontWeight="700" textAnchor="middle" dominantBaseline="central">{text}</text>;
const asciiLandmarks = cities.map(({ name }) => (
  <g key={name}>
    {glyph("@", 9)}
  </g>
));
const asciiSignals = signals.map((_, i) => <g key={i}>{glyph("*", 7)}</g>);

/**
 * `pins` ([{ id, lon, lat, active }]) replaces the demo cities with data points, and `focus` ({ lon, lat }) turns
 * the globe to put that point front and centre (eased, ~1 s). Both live in refs read per frame, so changing them
 * never rebuilds the WebGL renderer; the pins' SVG is keyed by id so React keeps the nodes stable.
 */
export default function GlobeScene({ tour, onReady, atlas: atlasSrc = "/globe-atlas.webp", look = globeLook, pins = null, focus = null, onPin }) {
  const frame = useCurrentFrame();
  const { fps, durationInFrames } = useVideoConfig();
  const canvas = useRef(null);
  const marks = useRef(null);
  const renderer = useRef(null);
  const draw = useRef(null);
  const camera = useRef({ lon: -21, lat: 18, x: 0, y: 0, aimX: 0, aimY: 0, drag: null });
  const clock = useRef(0);
  const data = useRef({ pins, focus, settled: true });
  data.current.pins = pins;
  useEffect(() => {
    // A new focus: remember where the camera must end up; the render loop eases toward it and keeps itself
    // redrawing until it arrives, even while the Remotion clock is paused.
    data.current.focus = focus; data.current.settled = !focus;
    tour.current.redraw?.();
  }, [focus, tour]);

  useLayoutEffect(() => {
    clock.current = frame;
    draw.current?.();
  }, [frame]);

  useEffect(() => {
    const surface = canvas.current;
    const nodes = Array.from(marks.current.children);
    const view = camera.current;
    const motion = matchMedia("(prefers-reduced-motion: no-preference)");
    const atlas = new Image();
    let disposed = false,
      queued = 0,
      lastFrame = -1;
    let skipOpening = !motion.matches;

    function render() {
      const gpu = renderer.current;
      if (!gpu || document.hidden) return;
      const tick = clock.current,
        seconds = tick / fps;
      if (tick !== lastFrame && !view.drag) {
        view.x += (view.aimX - view.x) * 0.18;
        view.y += (view.aimY - view.y) * 0.18;
      }
      lastFrame = tick;
      if (seconds >= 5) skipOpening = true;
      const opening = skipOpening ? 0 : 360 * (1 - (1 - Math.min(seconds / 5, 1)) ** 3);
      const spin = opening + (360 * tick) / durationInFrames + tour.current.degrees;
      const target = data.current.focus;
      if (target && !view.drag) {
        // Ease view.lon/lat so that the final centre is the target: the camera centre is (view.lon + spin, view.lat).
        const wantLon = target.lon - spin, wantLat = Math.max(-80, Math.min(80, target.lat));
        let dLon = ((wantLon - view.lon + 540) % 360) - 180; // shortest way round
        const dLat = wantLat - view.lat;
        view.lon += dLon * 0.12; view.lat += dLat * 0.12; view.aimX = view.aimY = 0; view.x *= 0.8; view.y *= 0.8;
        data.current.settled = Math.abs(dLon) < 0.05 && Math.abs(dLat) < 0.05;
        if (!data.current.settled && !tour.current.playing) requestAnimationFrame(render);
      }
      const lon = (view.lon + view.x + spin) * rad;
      const lat = Math.max(-89, Math.min(89, view.lat + view.y + tour.current.tilt)) * rad;
      const cosLon = Math.cos(lon),
        sinLon = Math.sin(lon);
      const cosLat = Math.cos(lat),
        sinLat = Math.sin(lat);
      const east = [-sinLon, cosLon, 0];
      const north = [-cosLon * sinLat, -sinLon * sinLat, cosLat];
      const center = [cosLat * cosLon, cosLat * sinLon, sinLat];
      const cycle = seconds / 6 + 0.38;
      const wave = ((cycle % 1) * 40 - 4) * 0.95 * rad;
      gpu.draw(east, north, center, pulses[Math.floor(cycle) % pulses.length], wave);

      function place(node, point) {
        const visible = dot(point, center) > 0;
        node.style.visibility = visible ? "visible" : "hidden";
        if (visible) {
          const x = 240 + 239 * dot(point, east),
            y = 240 - 239 * dot(point, north);
          node.setAttribute("transform", `translate(${x} ${y})`);
        }
      }
      if (data.current.pins) {
        for (const node of marks.current.querySelectorAll("[data-pin]")) place(node, unit([+node.dataset.lon, +node.dataset.lat]));
      } else {
        cities.forEach((city, i) => place(nodes[i], city.point));
        signals.forEach((interpolate, i) => {
          const position = (seconds / 8 + i / signals.length) % 1;
          place(nodes[cities.length + i], unit(interpolate(position)));
        });
      }
    }
    function invalidate() {
      if (!queued && !tour.current.playing && !document.hidden)
        queued = requestAnimationFrame(() => {
          queued = 0;
          render();
        });
    }
    function available(ready) {
      const element = surface.parentElement;
      element.toggleAttribute("data-ready", ready);
      element.tabIndex = ready ? 0 : -1;
      element.setAttribute(
        "aria-label",
        ready
          ? "Research globe. Drag or use arrow keys to rotate. Press Space to pause or resume rotation."
          : "World map of research connections",
      );
      onReady(ready);
    }
    function initialize() {
      if (disposed || !atlas.naturalWidth) return;
      renderer.current = createGlobeRenderer(surface, atlas, look);
      render();
      available(Boolean(renderer.current));
    }
    function lost(event) {
      event.preventDefault();
      renderer.current = null;
      available(false);
    }
    function follow(event) {
      if (!motion.matches || event.pointerType === "touch" || event.buttons || view.drag) return;
      view.aimX = ((2 * event.clientX) / innerWidth - 1) * 19;
      view.aimY = (1 - (2 * event.clientY) / innerHeight) * 10;
    }
    function reset() {
      view.aimX = view.aimY = 0;
      if (!motion.matches) {
        view.x = view.y = 0;
        skipOpening = true;
        invalidate();
      }
    }
    // Playing frames use the Remotion clock. A paused camera redraws only on interaction.
    draw.current = render;
    tour.current.redraw = invalidate;
    atlas.onload = initialize;
    atlas.src = atlasSrc;
    surface.addEventListener("webglcontextlost", lost);
    surface.addEventListener("webglcontextrestored", initialize);
    window.addEventListener("pointermove", follow, { passive: true });
    window.addEventListener("blur", reset);
    document.documentElement.addEventListener("pointerleave", reset);
    motion.addEventListener("change", reset);
    return () => {
      disposed = true;
      cancelAnimationFrame(queued);
      draw.current = tour.current.redraw = null;
      surface.removeEventListener("webglcontextlost", lost);
      surface.removeEventListener("webglcontextrestored", initialize);
      window.removeEventListener("pointermove", follow);
      window.removeEventListener("blur", reset);
      document.documentElement.removeEventListener("pointerleave", reset);
      motion.removeEventListener("change", reset);
      renderer.current?.dispose();
      renderer.current = null;
    };
  }, [fps, durationInFrames, tour, onReady, atlasSrc, look]);

  function rotate(dx, dy) {
    const view = camera.current;
    view.lon += dx;
    view.lat = Math.max(-80, Math.min(80, view.lat + dy));
    tour.current.redraw?.();
  }
  return (
    <div
      className="research-globe"
      tabIndex={-1}
      role="img"
      aria-label="World map of research connections"
      onPointerDown={(e) => {
        if (!e.isPrimary || e.button !== 0) return;
        e.currentTarget.setPointerCapture(e.pointerId);
        camera.current.drag = {
          x: e.clientX,
          y: e.clientY,
          scale: 150 / e.currentTarget.getBoundingClientRect().width,
        };
      }}
      onPointerMove={(e) => {
        const drag = camera.current.drag;
        if (!drag || !e.currentTarget.hasPointerCapture(e.pointerId)) return;
        rotate((drag.x - e.clientX) * drag.scale, (e.clientY - drag.y) * drag.scale);
        drag.x = e.clientX;
        drag.y = e.clientY;
      }}
      onLostPointerCapture={() => {
        camera.current.drag = null;
      }}
      onKeyDown={(e) => {
        const delta = { ArrowLeft: [-8, 0], ArrowRight: [8, 0], ArrowUp: [0, 8], ArrowDown: [0, -8] }[e.key];
        if (delta) {
          e.preventDefault();
          rotate(...delta);
        }
      }}
    >
      <canvas ref={canvas} width="1408" height="1408" aria-hidden="true" />
      <svg ref={marks} viewBox="0 0 480 480" fill="#e35a2c" aria-hidden="true">
        {pins ? pins.map(pin => (
          // Pins are the ONLY interactive thing in the overlay; the svg itself keeps pointer-events: none.
          <g key={pin.id} data-pin="" data-lon={pin.lon} data-lat={pin.lat} className={pin.active ? "globe-pin globe-pin--active" : "globe-pin"}
            style={{ pointerEvents: onPin ? "auto" : "none", cursor: onPin ? "pointer" : "default" }} onClick={onPin ? () => onPin(pin.id) : undefined}>
            {pin.active && <circle r="9" fill="none" stroke="#dc552b" strokeWidth="1.5" opacity=".7" />}
            {glyph(pin.active ? "@" : "·", pin.active ? 12 : 10)}
          </g>
        )) : (<>
          {look?.ascii ? asciiLandmarks : landmarks}
          {look?.ascii ? asciiSignals : movingSignals}
        </>)}
      </svg>
    </div>
  );
}
