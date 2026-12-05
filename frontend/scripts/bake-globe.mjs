// Run from frontend with node scripts/bake-globe.mjs after changing geography or map styling.
import { readFile } from "node:fs/promises";
import { createRequire } from "node:module";
import sharp from "sharp";
import { feature, mesh } from "topojson-client";
import { geoEquirectangular, geoGraticule, geoOrthographic, geoPath } from "d3-geo";
import { hubs, routes } from "../app/globe-geography.js";

const require = createRequire(import.meta.url);
const world = JSON.parse(await readFile(require.resolve("world-atlas/countries-110m.json"), "utf8"));
const land = feature(world, world.objects.land);
const borders = mesh(world, world.objects.countries, (a, b) => a !== b);
const grid = geoGraticule().step([20, 20])();
function map(projection, stroke) {
  const path = geoPath(projection).digits(2);
  return `<g stroke-width="${stroke}" fill="none">
    <path d="${path(land)}" fill="#b3c0b7" fill-opacity=".26" stroke="#75827a"/>
    <path d="${path(grid)}" stroke="#69766c" stroke-opacity=".25"/>
    <path d="${path(borders)}" stroke="#949e96"/>
    <g stroke="#e35a2c" stroke-width="${stroke * 1.5}" stroke-dasharray="${stroke * 3} ${stroke * 4}">${routes.map((r) => `<path d="${path(r)}"/>`).join("")}</g>
  </g>`;
}
const size = 2048;
const flat = geoEquirectangular()
  .scale(size / (2 * Math.PI))
  .translate([size / 2, size / 4]);
const svg = (size, body) =>
  Buffer.from(`<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}">${body}</svg>`);
// One texture upload. The upper half contains the front map, the lower half just the far coastline.
await sharp(
  svg(
    size,
    map(flat, 0.95) +
      `<path transform="translate(0 ${size / 2})" d="${geoPath(flat)(land)}" fill="none" stroke="#404d43" stroke-opacity=".16" stroke-width=".85"/>`,
  ),
)
  .webp({ lossless: true })
  .toFile("public/globe-atlas.webp");
const front = geoOrthographic().rotate([21, -18]).scale(478).translate([480, 480]);
const cities = geoPath(front).pointRadius(2.8);
await sharp(
  svg(
    960,
    map(front, 1) +
      Object.values(hubs)
        .map((coordinates) => `<path fill="#e35a2c" d="${cities({ type: "Point", coordinates }) || ""}"/>`)
        .join("") +
      '<circle cx="480" cy="480" r="478" fill="none" stroke="#879389"/>',
  ),
)
  .webp({ quality: 92 })
  .toFile("public/globe-poster.webp");
