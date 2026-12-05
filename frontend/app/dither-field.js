// Server component on purpose: the canvas and an inline script ship in the HTML, so the field is drawn during
// parsing, BEFORE first paint. A client effect paints one frame late and the page flashes bare paper on refresh.
// boot is stringified into that script, so it MUST stay self-contained — no imports, no outer references.
function boot(canvas) {
  // CSS pixels per dither cell. The canvas renders at viewport / CELL and is upscaled with
  // image-rendering: pixelated, so the Bayer pattern stays crisp and the shader stays cheap.
  const CELL = 3;
  const vert = "attribute vec2 p; void main() { gl_Position = vec4(p, 0., 1.); }";
  // Three tones of a warmed --muted (pulled toward --orange) over --paper; alpha carries the tone so the page shows through.
  const frag = `
precision highp float;
uniform vec2 u_res;
uniform float u_time;

float hash(vec2 p) { return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453); }
float noise(vec2 p) {
  vec2 i = floor(p), f = fract(p);
  f = f * f * (3. - 2. * f);
  return mix(mix(hash(i), hash(i + vec2(1, 0)), f.x), mix(hash(i + vec2(0, 1)), hash(i + vec2(1, 1)), f.x), f.y);
}
float fbm(vec2 p) {
  float v = 0., a = .5;
  for (int i = 0; i < 4; i++) { v += a * noise(p); p *= 2.03; a *= .5; }
  return v;
}
float bayer2(vec2 a) { a = floor(a); return fract(a.x / 2. + a.y * a.y * .75); }
float bayer4(vec2 a) { return bayer2(.5 * a) * .25 + bayer2(a); }
float bayer8(vec2 a) { return bayer4(.5 * a) * .25 + bayer2(a); }

void main() {
  vec2 uv = (gl_FragCoord.xy - .5 * u_res) / u_res.y;
  float t = u_time * .018;
  vec2 q = uv * 1.6;
  // Domain-warped noise: large slow swells rather than the busy ripples of the stock effect.
  float f = fbm(q + vec2(t, -t * .6) + .35 * fbm(q * 1.4 - t));
  f = smoothstep(.22, .78, f);
  float tone = floor(f * 2. + bayer8(gl_FragCoord.xy) - .5 + .5) / 2.;
  gl_FragColor = vec4(vec3(.72, .40, .26), tone * .36);
}`;

  const gl = canvas.getContext("webgl", { premultipliedAlpha: false, antialias: false, depth: false });
  if (!gl) return;
  const program = gl.createProgram();
  for (const [type, src] of [[gl.VERTEX_SHADER, vert], [gl.FRAGMENT_SHADER, frag]]) {
    const shader = gl.createShader(type);
    gl.shaderSource(shader, src);
    gl.compileShader(shader);
    gl.attachShader(program, shader);
    gl.deleteShader(shader);
  }
  gl.linkProgram(program);
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) {
    gl.deleteProgram(program);
    return;
  }
  gl.useProgram(program);
  const buffer = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
  const position = gl.getAttribLocation(program, "p");
  gl.enableVertexAttribArray(position);
  gl.vertexAttribPointer(position, 2, gl.FLOAT, false, 0, 0);
  const uRes = gl.getUniformLocation(program, "u_res");
  const uTime = gl.getUniformLocation(program, "u_time");

  const motion = window.matchMedia("(prefers-reduced-motion: reduce)");
  let frame;
  const draw = (now) => {
    gl.uniform1f(uTime, now / 1000);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
    if (!canvas.hasAttribute("data-live")) canvas.setAttribute("data-live", "");
    // Reduced motion gets a single still frame; a hidden tab stops the loop until it returns.
    if (!motion.matches && !document.hidden) frame = requestAnimationFrame(draw);
  };
  const start = () => {
    cancelAnimationFrame(frame);
    if (!document.hidden && !gl.isContextLost()) frame = requestAnimationFrame(draw);
  };
  const resize = () => {
    canvas.width = Math.ceil(window.innerWidth / CELL);
    canvas.height = Math.ceil(window.innerHeight / CELL);
    gl.viewport(0, 0, canvas.width, canvas.height);
    gl.uniform2f(uRes, canvas.width, canvas.height);
    draw(performance.now()); // synchronous first frame: this is the whole point of the inline boot
    start();
  };
  const useStill = () => {
    cancelAnimationFrame(frame);
    canvas.removeAttribute("data-live");
  };
  resize();
  canvas.addEventListener("webglcontextlost", useStill);
  window.addEventListener("resize", resize);
  document.addEventListener("visibilitychange", start);
  motion.addEventListener("change", start);
  return () => {
    useStill();
    canvas.removeEventListener("webglcontextlost", useStill);
    window.removeEventListener("resize", resize);
    document.removeEventListener("visibilitychange", start);
    motion.removeEventListener("change", start);
    gl.deleteBuffer(buffer);
    gl.deleteProgram(program);
  };
}

export default function DitherField() {
  return (
    <>
      {/* suppressHydrationWarning on BOTH: the boot script has already sized the canvas, and the client bundle
          stringifies boot differently; only the server copy of the script ever runs. */}
      <canvas id="dither-field" className="dither-field" aria-hidden="true" suppressHydrationWarning />
      <script suppressHydrationWarning dangerouslySetInnerHTML={{ __html: `(${boot})(document.getElementById("dither-field"))` }} />
    </>
  );
}
