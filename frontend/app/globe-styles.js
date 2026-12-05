// The globe's look. scripts/bake-globe.mjs turns the map fields into public/globe-atlas.webp; the renderer reads
// ascii, ink, rim, rimWidth and pulse at draw time. Solid ink land so a cell's alpha IS its coverage; the faint
// grid gives the ocean its sparse dots. Colours are the page palette: ink #242922, orange #dc552b.
export const globeLook = {
  ascii: true, land: "#242922", coast: "#242922", grid: "#242922", gridOpacity: .3,
  routes: "solid", routeColor: "#dc552b", rim: "#242922", rimWidth: 1, pulse: "#dc552b",
};
