// Writes every personality to public/miis/<id>.glb. Run: npm run miis
import { writeFile } from "node:fs/promises";
import { GLTFExporter } from "three/addons/exporters/GLTFExporter.js";
import { buildFigure, PERSONALITIES, SAMPLES } from "../app/mii/build.js";

// ponytail: GLTFExporter wants the browser FileReader; this is the two methods it calls.
globalThis.FileReader ??= class {
  readAsArrayBuffer(b) { b.arrayBuffer().then(r => { this.result = r; this.onloadend?.(); }); }
  readAsDataURL(b) { b.arrayBuffer().then(r => { this.result = `data:${b.type};base64,${Buffer.from(r).toString("base64")}`; this.onloadend?.(); }); }
};
const glb = (group) => new Promise((ok, err) => new GLTFExporter().parse(group, ok, err, { binary: true }));

const ids = new Set(PERSONALITIES.map(p => p.id));
if (ids.size !== PERSONALITIES.length) throw new Error("duplicate personality id");
for (const p of PERSONALITIES) {
  const buf = await glb(buildFigure(p));
  await writeFile(`public/miis/${p.id}.glb`, Buffer.from(buf));
  console.log(p.id, (buf.byteLength / 1024).toFixed(0) + " KB");
}
await writeFile("public/miis/personalities.json", JSON.stringify([...PERSONALITIES, ...SAMPLES], null, 1));
