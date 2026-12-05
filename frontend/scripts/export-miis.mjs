// Writes every preset in app/mii/params.js to public/miis/<id>.glb. Run: node scripts/export-miis.mjs
import { writeFile } from "node:fs/promises";
import { GLTFExporter } from "three/addons/exporters/GLTFExporter.js";
import { buildMii } from "../app/mii/build.js";
import { PRESETS, DEFAULTS, SPEC, toJsonSchema } from "../app/mii/params.js";

// ponytail: GLTFExporter wants the browser FileReader; this is the three methods it calls.
globalThis.FileReader ??= class {
  readAsArrayBuffer(b) { b.arrayBuffer().then(r => { this.result = r; this.onloadend?.(); }); }
  readAsDataURL(b) { b.arrayBuffer().then(r => { this.result = `data:${b.type};base64,${Buffer.from(r).toString("base64")}`; this.onloadend?.(); }); }
};

const glb = (group) => new Promise((ok, err) => new GLTFExporter().parse(group, ok, err, { binary: true }));

// Self-check: every preset is complete, in range, and every option index renders without throwing.
for (const { id, params } of PRESETS) {
  for (const [k, kind, opts] of SPEC) {
    if (!(k in params)) throw new Error(`${id}: missing ${k}`);
    if (kind === "range" ? params[k] < 0 || params[k] > 1 : params[k] >= opts.length) throw new Error(`${id}: ${k}=${params[k]} out of range`);
  }
}
for (const [k, kind, opts] of SPEC) if (kind === "pick") for (let i = 0; i < opts.length; i++) buildMii({ ...DEFAULTS, [k]: i });
console.assert(Object.keys(toJsonSchema().properties).length === SPEC.length, "schema drifted from SPEC");

for (const { id, params } of PRESETS) {
  const buf = await glb(buildMii(params));
  await writeFile(`public/miis/${id}.glb`, Buffer.from(buf));
  console.log(id, (buf.byteLength / 1024).toFixed(0) + " KB");
}
await writeFile("public/miis/presets.json", JSON.stringify(PRESETS, null, 1));
