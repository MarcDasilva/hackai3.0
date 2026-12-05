"use client";

import { Player } from "@remotion/player";
import { useEffect, useMemo, useRef, useState } from "react";

import GlobeScene from "./globe-scene";

const fps = 30;
const clamp = value => Math.min(1, Math.max(0, value));

export default function Globe({ children }) {
  const [player, setPlayer] = useState(null);
  const figure = useRef(null);
  const stops = useRef(null);
  const camera = useRef({ degrees: 0, tilt: 0, redraw: null, playing: false });
  const [graphicsReady, setGraphicsReady] = useState(false);
  const inputProps = useMemo(() => ({ tour: camera, onReady: setGraphicsReady }), []);
  const [spinning, setSpinning] = useState(null);

  useEffect(() => {
    const preference = window.matchMedia("(prefers-reduced-motion: reduce)");
    const sync = () => setSpinning(!preference.matches);
    sync();
    preference.addEventListener("change", sync);
    return () => preference.removeEventListener("change", sync);
  }, []);

  // The intro (title and globe fading in) starts the moment the globe can draw; the timer is the fallback for a
  // WebGL failure so the page never stays blank. Styles for [data-intro] live in globals.css.
  useEffect(() => {
    if (!graphicsReady) {
      const timer = setTimeout(() => document.documentElement.setAttribute("data-intro", ""), 3000);
      return () => clearTimeout(timer);
    }
    document.documentElement.setAttribute("data-intro", "");
  }, [graphicsReady]);

  useEffect(() => {
    if (!player) return;
    const orb = figure.current.querySelector(".globe-frame");
    const bounds = orb.getBoundingClientRect();
    let visible = bounds.bottom > 0 && bounds.top < window.innerHeight;
    const update = () => {
      camera.current.playing = Boolean(graphicsReady && spinning && visible && !document.hidden);
      if (camera.current.playing) player.play();
      else {
        player.pause();
        if (visible && !document.hidden && graphicsReady) camera.current.redraw?.();
      }
    };
    update();
    const observer = new IntersectionObserver(([entry]) => {
      visible = entry.isIntersecting;
      update();
    });
    observer.observe(orb);
    document.addEventListener("visibilitychange", update);
    return () => {
      observer.disconnect();
      document.removeEventListener("visibilitychange", update);
    };
  }, [player, spinning, graphicsReady]);

  useEffect(() => {
    const stage = figure.current;
    const chapters = Array.from(stops.current.children);
    const motion = window.matchMedia("(prefers-reduced-motion: no-preference)");
    const stacked = window.matchMedia("(max-width: 960px) and (orientation: portrait)");
    const frame = stage.querySelector(".globe-frame");
    const copies = chapters.map(chapter => chapter.querySelector(".feature-copy"));
    let geometry;
    let request = 0;
    let scrollY = window.scrollY;

    let progress = 0;
    let target = 0;
    let lastTime = 0;

    function readProgress() {
      let value = 0, previous = 0;
      for (const center of geometry.centers) {
        value += clamp((scrollY - previous) / Math.max(1, center - previous));
        previous = center;
      }
      return value;
    }

    function paint() {
      const { bounds, height, diameter, shift, lift, columns, centers, tourScale } = geometry;
      const leg = Math.min(Math.floor(progress), centers.length - 1);
      const ease = (1 - Math.cos(Math.PI * (progress - leg))) / 2;
      const side = leg === 0 ? ease : (leg % 2 ? 1 : -1) * (1 - 2 * ease);
      const settled = leg === 0 ? ease : 1;
      const middle = bounds.left + bounds.width / 2;
      // ONE shrink on the way to the first stop, then the size holds for every stop after it. lift centres a
      // FULL-size globe in the viewport, so the shrunken one needs half the lost diameter added to sit centred.
      const scale = 1 - (1 - tourScale) * settled;
      const radius = diameter / 2 * scale;
      const top = (lift + diameter / 2 * (1 - scale)) * settled;
      const stageY = Math.min(Math.max(scrollY, bounds.top), bounds.bottom - height);
      const y = stageY + top + radius;
      let x = middle + shift * side;
      if (!stacked.matches) {
        // Move around the copy using the actual circular rim and a 16px gutter.
        const clearance = radius + 16;
        for (const [index, box] of columns.entries()) {
          const dy = Math.max(0, box.top - y, y - box.bottom);
          if (dy >= clearance) continue;
          const dx = Math.sqrt(clearance ** 2 - dy ** 2);
          x = index % 2 === 0 ? Math.max(x, box.right + dx) : Math.min(x, box.left - dx);
        }
      }
      frame.style.transform = `translate3d(${x - middle}px,${top}px,0) scale(${scale})`; // origin is top centre, set in layout()
      camera.current.degrees = 100 * settled + 155 * progress;
      camera.current.tilt = 16 * clamp(scrollY / height);
      if (!camera.current.playing && scrollY + height >= bounds.top && scrollY < bounds.bottom) camera.current.redraw?.();
    }

    function advance(now) {
      const blend = 1 - Math.exp(-Math.max(0, now - lastTime) / 60);
      progress += (target - progress) * blend;
      if (Math.abs(target - progress) < .0005) progress = target;
      lastTime = now;
      paint();
      request = progress === target ? 0 : requestAnimationFrame(advance);
    }

    function scroll() {
      if (!motion.matches) return;
      scrollY = window.scrollY;
      target = readProgress();
      // Keep the camera near its reading column even on a fast fling or an anchor jump.
      progress = Math.max(target - .04, Math.min(target + .04, progress));
      paint();
      if (!request && target !== progress) {
        lastTime = performance.now();
        request = requestAnimationFrame(advance);
      }
    }

    function layout() {
      cancelAnimationFrame(request);
      request = 0;
      scrollY = window.scrollY;
      frame.style.removeProperty("transform");
      frame.style.transformOrigin = "50% 0"; // scale about the top so the globe keeps its top edge while shrinking
      if (!motion.matches) {
        camera.current.degrees = camera.current.tilt = 0;
        camera.current.redraw?.();
        return;
      }
      // Resolve the responsive CSS endpoint only on layout changes.
      stage.style.setProperty("--tour-side", 1);
      stage.style.setProperty("--tour-settled", 1);
      const end = new DOMMatrixReadOnly(getComputedStyle(frame).transform);
      const rect = stage.parentElement.getBoundingClientRect();
      const height = stage.offsetHeight;
      geometry = {
        bounds: { left: rect.left, width: rect.width, top: rect.top + scrollY, bottom: rect.bottom + scrollY },
        height, diameter: frame.offsetWidth, shift: end.m41, lift: end.m42,
        tourScale: Number(getComputedStyle(stage).getPropertyValue("--tour-scale")) || 1,
        centers: chapters.map(chapter => {
          const box = chapter.getBoundingClientRect();
          return box.top + scrollY + (box.height - height) / 2;
        }),
        columns: copies.map(copy => {
          const box = copy.getBoundingClientRect();
          return { left: box.left, right: box.right, top: box.top + scrollY, bottom: box.bottom + scrollY };
        }),
      };
      progress = target = readProgress();
      paint();
    }
    const observer = new ResizeObserver(layout);
    observer.observe(stops.current);
    copies.forEach(copy => observer.observe(copy));
    observer.observe(stage.parentElement.previousElementSibling);
    layout();
    window.addEventListener("scroll", scroll, { passive: true });
    window.addEventListener("resize", layout);
    motion.addEventListener("change", layout);
    return () => {
      cancelAnimationFrame(request);
      observer.disconnect();
      window.removeEventListener("scroll", scroll);
      window.removeEventListener("resize", layout);
      motion.removeEventListener("change", layout);
    };
  }, []);

  return (
    <div className="feature-tour">
      <div className="globe-stage" ref={figure}>
        <div className="globe-frame" onKeyDown={event => {
          if (event.code === "Space") {
            event.preventDefault();
            setSpinning(value => !value);
          }
        }}>
          <svg className="globe-outline" viewBox="0 0 100 100" aria-hidden="true" fill="none" stroke="#9ca89c" strokeWidth=".18">
            <circle cx="50" cy="50" r="49.8" />
            <ellipse cx="50" cy="50" rx="24" ry="49.8" />
            <ellipse cx="50" cy="50" rx="49.8" ry="15" />
          </svg>
          <img className="globe-poster" src="/globe-poster.webp" width="960" height="960"
            fetchPriority="high" alt="" />
          {spinning !== null && <Player ref={setPlayer} component={GlobeScene} inputProps={inputProps}
            initiallyMuted compositionWidth={1440} compositionHeight={1440}
            durationInFrames={240 * fps} fps={fps} loop controls={false} spaceKeyToPlayOrPause={false}
            clickToPlay={false} numberOfSharedAudioTags={0} style={{ width: "100%" }} />}
        </div>
      </div>
      <div ref={stops} className="tour-stops" onFocus={event => {
        if (!window.matchMedia("(max-width: 960px) and (orientation: portrait) and (prefers-reduced-motion: no-preference)").matches) return;
        const globe = figure.current.querySelector(".globe-frame").getBoundingClientRect();
        const offset = event.target.getBoundingClientRect().top - globe.bottom - 16;
        if (offset < 0) window.scrollBy({ top: offset, behavior: "instant" });
      }}>{children}</div>
    </div>
  );
}
