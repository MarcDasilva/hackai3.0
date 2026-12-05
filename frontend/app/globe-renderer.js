// The atlas is projected onto the near and far hemispheres in one draw call.
const vertex = `
attribute vec2 point;
varying vec2 sphere;
void main() { sphere = point; gl_Position = vec4(point, 0., 1.); }`;

// globe(s, lod) shades one point of the disc. Both fragment shaders share it: the plain one calls it per pixel,
// the ASCII one per character cell with a mip bias so the atlas sample averages the whole cell.
const globeCode = (pulseDots) => `
precision highp float;
uniform sampler2D atlas;
uniform vec3 east, north, center, pulseOrigin, pulseColor, rimColor;
uniform float wave, pixel, rimWidth;
varying vec2 sphere;
const float pi = 3.14159265;
vec2 uv(vec3 p) {
  return vec2(.5 + atan(p.y, p.x)/(2.*pi), .25 - asin(clamp(p.z,-1.,1.))/(2.*pi));
}
vec4 globe(vec2 s, float lod) {
  float radius = length(s);
  if (radius > 1.) return vec4(0.);
  float z = sqrt(max(0., 1.-dot(s,s)));
  vec3 plane = s.x*east + s.y*north;
  vec3 surface = plane + z*center;
  vec2 frontUV = uv(surface);
  vec4 front = texture2D(atlas, frontUV, lod);
  vec4 back = texture2D(atlas, uv(plane-z*center)+vec2(0.,.5), lod);
  float alpha = front.a + (1.-front.a)*back.a;
  vec3 color = front.rgb*front.a + back.rgb*back.a*(1.-front.a);
  float angle = acos(clamp(dot(surface,pulseOrigin),-1.,1.));
  float intensity = max(0., 1.-abs(angle-wave)/.065);
  ${pulseDots ? "vec2 cell = fract(frontUV * vec2(340.,680.))-.5; float dotAlpha = intensity * .65 * (1.-smoothstep(.12,.32,length(cell)));" : "float dotAlpha = intensity * .8;"}
  color = mix(color, pulseColor, dotAlpha);
  alpha = mix(alpha, 1., dotAlpha);
  float rim = smoothstep(1.-(1.+rimWidth)*pixel, 1.-pixel, radius);
  color = mix(color, rimColor, rim);
  alpha = mix(alpha, 1., rim);
  return vec4(color/max(alpha,.0001), alpha*(1.-smoothstep(1.-pixel,1.,radius)));
}`;

const fragment = globeCode(true) + `
void main() {
  if (length(sphere) > 1.) discard;
  gl_FragColor = globe(sphere, 0.);
}`;

// ASCII look. Each character cell samples the globe once at its centre: alpha is land coverage, an orange hue is a
// route or pulse. A lambert term shades the disc so the terminator reads through the glyph ramp like classic ASCII art.
const RAMP = " .:-=+*#%@";
const asciiFragment = globeCode(false) + `
uniform sampler2D glyphs;
uniform vec2 grid;
uniform vec3 ink, accent;
void main() {
  vec2 uv = sphere * .5 + .5;
  vec2 cell = floor(uv * grid);
  vec2 p = ((cell + .5) / grid) * 2. - 1.;
  float r = length(p);
  if (r > 1.) discard;
  vec4 c = globe(p, 2.3); // bias ≈ log2(atlas texels per cell) so the sample averages the cell
  float light = clamp(dot(vec3(p, sqrt(1. - r * r)), normalize(vec3(-.45, .55, .7))), 0., 1.);
  bool orange = c.a > .2 && c.r > c.g + .18;
  float cover = c.a * (1. - dot(c.rgb, vec3(.3, .59, .11)));
  // Floor at the first visible glyph so the dark limb still closes the disc.
  float density = orange ? .9 : mix(.12 + .14 * light, .42 + .55 * light, cover);
  float index = floor(clamp(density, 0., .999) * ${RAMP.length}.);
  vec2 glyph = vec2((index + fract(uv.x * grid.x)) / ${RAMP.length}., 1. - fract(uv.y * grid.y));
  gl_FragColor = vec4(orange ? accent : ink, texture2D(glyphs, glyph).a);
}`;

function glyphAtlas() {
  const w = 22, h = 36, canvas = document.createElement("canvas");
  canvas.width = w * RAMP.length; canvas.height = h;
  const ctx = canvas.getContext("2d");
  ctx.fillStyle = "#fff"; ctx.textAlign = "center"; ctx.textBaseline = "middle";
  ctx.font = `600 ${h * .78}px ui-monospace, Menlo, monospace`;
  for (let i = 0; i < RAMP.length; i++) ctx.fillText(RAMP[i], (i + .5) * w, h * .54);
  return canvas;
}

const rgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255);

// look: { rim, rimWidth, pulse, ascii, ink } from app/globe-styles.js; defaults reproduce the original globe.
export function createGlobeRenderer(canvas, image, look = {}) {
  const gl = canvas.getContext("webgl", {
    alpha: true,
    premultipliedAlpha: false,
    antialias: false,
    depth: false,
  });
  if (!gl || gl.isContextLost()) return null;
  const program = gl.createProgram();
  for (const [type, source] of [
    [gl.VERTEX_SHADER, vertex],
    [gl.FRAGMENT_SHADER, look.ascii ? asciiFragment : fragment],
  ]) {
    const shader = gl.createShader(type);
    gl.shaderSource(shader, source);
    gl.compileShader(shader);
    gl.attachShader(program, shader);
    gl.deleteShader(shader);
  }
  gl.linkProgram(program);
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) {
    gl.deleteProgram(program);
    return null;
  }
  gl.useProgram(program);
  const buffer = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
  const point = gl.getAttribLocation(program, "point");
  gl.enableVertexAttribArray(point);
  gl.vertexAttribPointer(point, 2, gl.FLOAT, false, 0, 0);
  const texture = gl.createTexture();
  gl.bindTexture(gl.TEXTURE_2D, texture);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, image);
  gl.generateMipmap(gl.TEXTURE_2D);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
  const uniform = (name) => gl.getUniformLocation(program, name);
  const uniforms = Object.fromEntries(["east", "north", "center", "pulseOrigin", "wave"].map((name) => [name, uniform(name)]));
  gl.viewport(0, 0, canvas.width, canvas.height);
  gl.uniform1f(uniform("rimWidth"), look.rimWidth ?? 1.1);
  gl.uniform3fv(uniform("rimColor"), rgb(look.rim ?? "#879389"));
  gl.uniform3fv(uniform("pulseColor"), rgb(look.pulse ?? "#e35a2c"));
  let glyphs = null;
  if (look.ascii) {
    // Glyph cells are taller than wide, so fewer rows than columns on the square canvas. Rim width is in cells.
    const cols = 176, rows = 102;
    gl.uniform1f(uniform("pixel"), 2 / cols);
    gl.uniform2f(uniform("grid"), cols, rows);
    gl.uniform3fv(uniform("ink"), rgb(look.ink ?? "#242922"));
    gl.uniform3fv(uniform("accent"), rgb(look.pulse ?? "#dc552b"));
    glyphs = gl.createTexture();
    gl.activeTexture(gl.TEXTURE1);
    gl.bindTexture(gl.TEXTURE_2D, glyphs);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, glyphAtlas());
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    gl.uniform1i(uniform("glyphs"), 1);
    gl.activeTexture(gl.TEXTURE0);
  } else {
    gl.uniform1f(uniform("pixel"), 2 / canvas.width);
  }
  return {
    draw(east, north, center, origin, wave) {
      gl.uniform3fv(uniforms.east, east);
      gl.uniform3fv(uniforms.north, north);
      gl.uniform3fv(uniforms.center, center);
      gl.uniform3fv(uniforms.pulseOrigin, origin);
      gl.uniform1f(uniforms.wave, wave);
      gl.drawArrays(gl.TRIANGLES, 0, 3);
    },
    dispose() {
      gl.deleteTexture(texture);
      if (glyphs) gl.deleteTexture(glyphs);
      gl.deleteBuffer(buffer);
      gl.deleteProgram(program);
    },
  };
}
