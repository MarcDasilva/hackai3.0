// The atlas is projected onto the near and far hemispheres in one draw call.
const vertex = `
attribute vec2 point;
varying vec2 sphere;
void main() { sphere = point; gl_Position = vec4(point, 0., 1.); }`;
const fragment = `
precision highp float;
uniform sampler2D atlas;
uniform vec3 east, north, center, pulseOrigin;
uniform float wave, pixel;
varying vec2 sphere;
const float pi = 3.14159265;
vec2 uv(vec3 p) {
  return vec2(.5 + atan(p.y, p.x)/(2.*pi), .25 - asin(clamp(p.z,-1.,1.))/(2.*pi));
}
void main() {
  float radius = length(sphere);
  if (radius > 1.) discard;
  float z = sqrt(max(0., 1.-dot(sphere,sphere)));
  vec3 plane = sphere.x*east + sphere.y*north;
  vec3 surface = plane + z*center;
  vec2 frontUV = uv(surface);
  vec4 front = texture2D(atlas, frontUV);
  vec4 back = texture2D(atlas, uv(plane-z*center)+vec2(0.,.5));
  float alpha = front.a + (1.-front.a)*back.a;
  vec3 color = front.rgb*front.a + back.rgb*back.a*(1.-front.a);
  float angle = acos(clamp(dot(surface,pulseOrigin),-1.,1.));
  float intensity = max(0., 1.-abs(angle-wave)/.065);
  vec2 cell = fract(frontUV * vec2(340.,680.))-.5;
  float dotAlpha = intensity * .65 * (1.-smoothstep(.12,.32,length(cell)));
  color = mix(color, vec3(.89,.35,.17), dotAlpha);
  alpha = mix(alpha, 1., dotAlpha);
  float rim = smoothstep(1.-2.1*pixel, 1.-pixel, radius);
  color = mix(color, vec3(.53,.58,.54), rim);
  alpha = mix(alpha, 1., rim);
  gl_FragColor = vec4(color/max(alpha,.0001), alpha*(1.-smoothstep(1.-pixel,1.,radius)));
}`;

export function createGlobeRenderer(canvas, image) {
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
    [gl.FRAGMENT_SHADER, fragment],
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
  const uniforms = Object.fromEntries(
    ["east", "north", "center", "pulseOrigin", "wave", "pixel"].map((name) => [
      name,
      gl.getUniformLocation(program, name),
    ]),
  );
  gl.viewport(0, 0, canvas.width, canvas.height);
  gl.uniform1f(uniforms.pixel, 2 / canvas.width);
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
      gl.deleteBuffer(buffer);
      gl.deleteProgram(program);
    },
  };
}
