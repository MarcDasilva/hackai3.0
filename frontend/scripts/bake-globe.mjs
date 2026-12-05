// Run from frontend with node scripts/bake-globe.mjs after changing geography or the look in app/globe-styles.js.
import { readFile } from "node:fs/promises";
import { createRequire } from "node:module";
import sharp from "sharp";
import { feature, mesh } from "topojson-client";
import { geoEquirectangular, geoGraticule, geoOrthographic, geoPath } from "d3-geo";
import { hubs, routes } from "../app/globe-geography.js";
import { globeLook } from "../app/globe-styles.js";

const require = createRequire(import.meta.url);
const world = JSON.parse(await readFile(require.resolve("world-atlas/countries-110m.json"), "utf8"));
const land = feature(world, world.objects.land);
const borders = mesh(world, world.objects.countries, (a, b) => a !== b);
const size = 2048;

// Fill patterns live in the atlas, so their cell size is in atlas pixels (about 1.5 screen px on the home globe).
const patterns = {
  dots: (c) => `<pattern id="p" width="7" height="7" patternUnits="userSpaceOnUse"><circle cx="3.5" cy="3.5" r="1.5" fill="${c}"/></pattern>`,
  stipple: (c) => `<pattern id="p" width="9" height="9" patternUnits="userSpaceOnUse"><circle cx="4.5" cy="4.5" r="1.1" fill="${c}"/></pattern>`,
  hatch: (c) => `<pattern id="p" width="8" height="8" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><path d="M0 4h8" stroke="${c}" stroke-width="1"/></pattern>`,
};
// A great circle tilted 35° like the logo's meridian ellipse, as an equirectangular path.
function tiltedCircle(projection) {
  const coordinates = Array.from({ length: 361 }, (_, i) => [i - 180, Math.atan(Math.tan(35 * Math.PI / 180) * Math.sin((i - 180) * Math.PI / 180)) * 180 / Math.PI]);
  return geoPath(projection)({ type: "LineString", coordinates });
}

function map(projection, stroke, s, { width, height }) {
  const path = geoPath(projection).digits(2);
  const grid = geoGraticule().step([s.gridStep ?? 20, s.gridStep ?? 20])();
  const routeColor = s.routeColor ?? "#e35a2c";
  const dash = s.routes === "dashed" ? ` stroke-dasharray="${stroke * 3} ${stroke * 4}"` : "";
  return `<defs>${s.pattern ? patterns[s.pattern](s.patternColor) : ""}</defs>
  <g stroke-width="${stroke}" fill="none">
    ${s.ocean ? `<rect width="${width}" height="${height}" fill="${s.ocean}"/>` : ""}
    <path d="${path(land)}" fill="${s.pattern ? "url(#p)" : s.land ?? "none"}" fill-opacity="${s.landOpacity ?? 1}"
      ${s.coast ? `stroke="${s.coast}" stroke-width="${stroke * (s.coastWidth ?? 1)}"` : ""}/>
    ${s.grid ? `<path d="${path(grid)}" stroke="${s.grid}" stroke-opacity="${s.gridOpacity ?? .25}"/>` : ""}
    ${s.borders ? `<path d="${path(borders)}" stroke="${s.borders}" stroke-width="${stroke * (s.borderWidth ?? 1)}"/>` : ""}
    ${s.logo ? `<g stroke="#dc552b" stroke-width="${stroke * 3.2}" stroke-linecap="round">
      <path d="${path({ type: "LineString", coordinates: Array.from({ length: 361 }, (_, i) => [i - 180, 0]) })}"/>
      <path d="${tiltedCircle(projection)}"/></g>` : ""}
    ${s.routes && s.routes !== "none" ? `<g stroke="${routeColor}" stroke-width="${stroke * 1.5}"${dash}>${routes.map((r) => `<path d="${path(r)}"/>`).join("")}</g>` : ""}
  </g>`;
}
const svg = (size, body) => Buffer.from(`<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}">${body}</svg>`);
const flat = geoEquirectangular().scale(size / (2 * Math.PI)).translate([size / 2, size / 4]);

// One texture upload. The upper half is the front map, the lower half just the far coastline — unless the sea is
// opaque, in which case the far side is never visible and stays empty.
async function bakeAtlas(s, file) {
  const far = s.ocean ? "" : `<path transform="translate(0 ${size / 2})" d="${geoPath(flat)(land)}" fill="none" stroke="#404d43" stroke-opacity=".16" stroke-width=".85"/>`;
  await sharp(svg(size, map(flat, .95, s, { width: size, height: size / 2 }) + far)).webp({ lossless: true }).toFile(file);
}

  const s = globeLook;
  await bakeAtlas(s, "public/globe-atlas.webp");
  const front = geoOrthographic().rotate([21, -18]).scale(478).translate([480, 480]);
  const cities = geoPath(front).pointRadius(2.8);
  await sharp(svg(960, map(front, 1, s, { width: 960, height: 960 }) +
    Object.values(hubs).map((coordinates) => `<path fill="#e35a2c" d="${cities({ type: "Point", coordinates }) || ""}"/>`).join("") +
    '<circle cx="480" cy="480" r="478" fill="none" stroke="#879389"/>')).webp({ quality: 92 }).toFile("public/globe-poster.webp");
