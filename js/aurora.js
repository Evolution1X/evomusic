'use strict';

(() => {
  const canvas = document.createElement('canvas');
  canvas.className = 'aurora-background';
  canvas.setAttribute('aria-hidden', 'true');
  document.body.prepend(canvas);

  const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const gl = canvas.getContext('webgl2', {
    alpha: true,
    premultipliedAlpha: true,
    antialias: false,
    depth: false,
    stencil: false
  });

  if (!gl) {
    canvas.classList.add('aurora-fallback');
    let ctx = canvas.getContext('2d');
    if (!ctx) return;
    let raf = 0;
    let start = performance.now();
    const resize = () => {
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = Math.max(1, Math.round(innerWidth * dpr));
      canvas.height = Math.max(1, Math.round(innerHeight * dpr));
    };
    const draw = now => {
      const w = canvas.width;
      const h = canvas.height;
      ctx.clearRect(0, 0, w, h);
      const t = reduceMotion ? 0 : (now - start) * 0.00012;
      const colors = ['rgba(82,39,255,.62)', 'rgba(124,255,103,.38)', 'rgba(82,39,255,.52)', 'rgba(0,180,255,.26)'];
      colors.forEach((color, i) => {
        const x = w * (0.18 + i * 0.22 + Math.sin(t * (1 + i * 0.18) + i) * 0.09);
        const y = h * (0.18 + i * 0.08 + Math.cos(t * (0.8 + i * 0.12) + i) * 0.05);
        const radius = Math.max(w, h) * (0.35 + i * 0.04);
        const gradient = ctx.createRadialGradient(x, y, 0, x, y, radius);
        gradient.addColorStop(0, color);
        gradient.addColorStop(1, 'rgba(0,0,0,0)');
        ctx.fillStyle = gradient;
        ctx.fillRect(0, 0, w, h);
      });
      if (!reduceMotion) raf = requestAnimationFrame(draw);
    };
    resize();
    window.addEventListener('resize', resize);
    draw(start);
    return;
  }

  const vertexSource = `#version 300 es
    in vec2 position;
    void main() {
      gl_Position = vec4(position, 0.0, 1.0);
    }`;

  const fragmentSource = `#version 300 es
    precision highp float;
    uniform vec2 resolution;
    uniform float time;
    uniform vec2 pointer;
    out vec4 outColor;

    float hash(vec2 p) {
      p = fract(p * vec2(123.34, 456.21));
      p += dot(p, p + 45.32);
      return fract(p.x * p.y);
    }

    float noise(vec2 p) {
      vec2 i = floor(p);
      vec2 f = fract(p);
      f = f * f * (3.0 - 2.0 * f);
      float a = hash(i);
      float b = hash(i + vec2(1.0, 0.0));
      float c = hash(i + vec2(0.0, 1.0));
      float d = hash(i + vec2(1.0, 1.0));
      return mix(mix(a, b, f.x), mix(c, d, f.x), f.y);
    }

    float smootherstep(float edge0, float edge1, float x) {
      float t = clamp((x - edge0) / (edge1 - edge0), 0.0, 1.0);
      return t * t * t * (t * (t * 6.0 - 15.0) + 10.0);
    }

    void main() {
      vec2 uv = gl_FragCoord.xy / resolution.xy;
      vec2 p = (gl_FragCoord.xy - 0.5 * resolution.xy) / resolution.y;
      float t = time * 0.10;

      float n1 = noise(p * 1.15 + vec2(t * 0.12, t * 0.04));
      float n2 = noise(p * 2.2 - vec2(t * 0.08, t * 0.11));
      float wave = sin(p.x * 2.0 + n1 * 2.4 - t * 0.25)
                 + sin(p.x * 4.1 - n2 * 1.8 + t * 0.18) * 0.38;

      float topEdge = 0.72 + wave * 0.13;
      float distanceFromEdge = topEdge - uv.y;
      float curtain = smootherstep(-0.24, 0.22, distanceFromEdge);
      curtain *= 1.0 - smootherstep(0.30, 1.05, distanceFromEdge);

      vec2 mouse = pointer * vec2(resolution.x / resolution.y, 1.0);
      float reach = exp(-pow((p.x - mouse.x) / 0.38, 2.0))
                  * exp(-pow((p.y - mouse.y) / 0.55, 2.0));

      vec3 violet = vec3(82.0, 39.0, 255.0) / 255.0;
      vec3 green = vec3(124.0, 255.0, 103.0) / 255.0;
      vec3 blue = vec3(0.0, 180.0, 255.0) / 255.0;
      vec3 color = mix(violet, blue, smootherstep(0.0, 0.8, uv.x));
      color = mix(color, green, smootherstep(0.15, 0.9, uv.x) * smootherstep(0.9, 0.15, uv.x));
      color += violet * reach * 0.16;

      float lobe = 0.72 + 0.28 * sin(p.x * 1.7 - t + n2 * 2.0);
      float alpha = curtain * lobe;
      alpha *= 0.72;

      vec2 grainPos = gl_FragCoord.xy;
      float dither = (hash(grainPos) - 0.5) / 255.0;
      outColor = vec4(color * alpha + dither, alpha + dither);
    }`;

  const compile = (type, source) => {
    const shader = gl.createShader(type);
    gl.shaderSource(shader, source);
    gl.compileShader(shader);
    return gl.getShaderParameter(shader, gl.COMPILE_STATUS) ? shader : null;
  };

  const vertex = compile(gl.VERTEX_SHADER, vertexSource);
  const fragment = compile(gl.FRAGMENT_SHADER, fragmentSource);
  if (!vertex || !fragment) return;

  const program = gl.createProgram();
  gl.attachShader(program, vertex);
  gl.attachShader(program, fragment);
  gl.bindAttribLocation(program, 0, 'position');
  gl.linkProgram(program);
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) return;

  const buffer = gl.createBuffer();
  const vao = gl.createVertexArray();
  gl.bindVertexArray(vao);
  gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
  gl.enableVertexAttribArray(0);
  gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);

  const uniforms = {
    resolution: gl.getUniformLocation(program, 'resolution'),
    time: gl.getUniformLocation(program, 'time'),
    pointer: gl.getUniformLocation(program, 'pointer')
  };
  let pointerX = 0;
  let pointerY = 0;
  let raf = 0;
  let start = performance.now();

  const resize = () => {
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.max(1, Math.round(innerWidth * dpr));
    canvas.height = Math.max(1, Math.round(innerHeight * dpr));
  };

  const render = now => {
    gl.viewport(0, 0, canvas.width, canvas.height);
    gl.useProgram(program);
    gl.bindVertexArray(vao);
    gl.uniform2f(uniforms.resolution, canvas.width, canvas.height);
    gl.uniform1f(uniforms.time, reduceMotion ? 0 : (now - start) / 1000);
    gl.uniform2f(uniforms.pointer, pointerX, pointerY);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
    if (!reduceMotion) raf = requestAnimationFrame(render);
  };

  window.addEventListener('resize', resize);
  window.addEventListener('pointermove', event => {
    pointerX = (event.clientX / innerWidth - 0.5) * 2;
    pointerY = 1 - event.clientY / innerHeight;
  }, { passive: true });

  resize();
  render(start);
})();
