"use client";
import { useState } from "react";
import GradientASCII from "./gradient-ascii/GradientASCII";

// Light orange ramps over --paper. Every variant fades to bare cream by the lower third via the CSS mask
// in globals.css, so the footer and feature copy always sit on the same cream as before.
const PALE = ["#fff4ec", "#fbdcc6", "#f3b48c", "#e58551"];
const WARM = ["#fff0e4", "#f9cfae", "#f0a06a", "#dc552b"];
const BASE = { lightMode: true, grain: 0, glow: 0, clickEffect: "none", flicker: 0.05, speed: 0.6, scrambleRadius: 0.06,
  fontFamily: "ui-monospace, Menlo, Consolas, monospace" };
export const VARIANTS = [
  { name: "horizon, light",      shape: "horizon", colors: PALE, characters: " .:-=+*#", cellSize: 18, density: 0.55, glyphOpacity: 0.6, gradientOpacity: 0.35 },
  { name: "horizon, sparse",     shape: "horizon", colors: PALE, characters: " ·:+x",    cellSize: 24, density: 0.4,  glyphOpacity: 0.55, gradientOpacity: 0.25 },
  { name: "horizon, fine",       shape: "horizon", colors: PALE, characters: " .:-=+",   cellSize: 13, density: 0.7,  glyphOpacity: 0.45, gradientOpacity: 0.3 },
  { name: "horizon, dots",       shape: "horizon", colors: WARM, characters: " ·•",      cellSize: 26, density: 0.45, glyphOpacity: 0.6, gradientOpacity: 0.3 },
  { name: "horizon, soft swell", shape: "horizon", colors: PALE, characters: " .:-=+*#", cellSize: 20, density: 0.5,  glyphOpacity: 0.5, gradientOpacity: 0.4, softness: 1, flow: 1.2, scale: 1.6 },
  { name: "horizon, warm",       shape: "horizon", colors: WARM, characters: " =+xX0S8#@", cellSize: 16, density: 0.45, glyphOpacity: 0.65, gradientOpacity: 0.5 },
  { name: "horizon, wash",       shape: "horizon", colors: PALE, characters: " .:-=+*#", cellSize: 18, density: 0.5,  glyphOpacity: 0.25, gradientOpacity: 0.6 },
  { name: "pinch band",          shape: "pinch",   colors: PALE, characters: " .:-=+*#", cellSize: 18, density: 0.55, glyphOpacity: 0.6, gradientOpacity: 0.35, scale: 1.3 },
  { name: "eclipse",             shape: "eclipse", colors: WARM, characters: " .:-=+*#", cellSize: 18, density: 0.6,  glyphOpacity: 0.6, gradientOpacity: 0.35, softness: 0.8 },
  { name: "horizon, no mouse",   shape: "horizon", colors: PALE, characters: " .:-=+*#", cellSize: 18, density: 0.55, glyphOpacity: 0.6, gradientOpacity: 0.35, mouseInteraction: false, variation: 2 },
];

export default function AsciiField() {
  // ponytail: ?bg=N previews a variant; the DOM is the same for every variant so reading location at render is hydration-safe.
  const [i] = useState(() => (typeof window === "undefined" ? 0 : Number(new URLSearchParams(location.search).get("bg")) || 0));
  const { name, ...props } = VARIANTS[i] ?? VARIANTS[0];
  return <GradientASCII className="ascii-field" {...BASE} {...props} />;
}
