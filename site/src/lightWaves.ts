import shader from './light.frag?raw';

// A single full-screen triangle. The soft gradients need no depth or antialiasing.
export function lightWaves(canvas: HTMLCanvasElement, reduce: MediaQueryList) {
  const gl = canvas.getContext('webgl2', {
    alpha: false, antialias: false, depth: false, powerPreference: 'low-power',
  });
  if (!gl) return;

  function programFor(context: WebGL2RenderingContext) {
    const program = context.createProgram();
    if (!program) return;
    const vertex = `#version 300 es
      out vec2 uv;
      void main() {
        uv = vec2((gl_VertexID << 1) & 2, gl_VertexID & 2);
        gl_Position = vec4(uv * 2.0 - 1.0, 0.0, 1.0);
      }`;
    for (const [type, source] of [[context.VERTEX_SHADER, vertex], [context.FRAGMENT_SHADER, shader]] as const) {
      const stage = context.createShader(type);
      if (!stage) return;
      context.shaderSource(stage, source);
      context.compileShader(stage);
      context.attachShader(program, stage);
      context.deleteShader(stage);
    }
    context.linkProgram(program);
    if (context.getProgramParameter(program, context.LINK_STATUS)) return program;
    console.warn('Forest Farm shader:', context.getProgramInfoLog(program));
    context.deleteProgram(program);
  }

  let time: WebGLUniformLocation | null;
  let aspect: WebGLUniformLocation | null;
  let frame = 0;
  let elapsed = 0;
  let last = 0;
  const render = (now: number) => {
    if (last) elapsed += Math.min(now - last, 64) / 1000;
    last = now;
    gl.uniform1f(time, elapsed);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
    if (!reduce.matches) frame = requestAnimationFrame(render);
  };
  const sync = () => {
    cancelAnimationFrame(frame);
    last = 0;
    if (document.hidden || gl.isContextLost()) return;
    const { clientWidth: w, clientHeight: h } = canvas;
    if (!w || !h) return;
    const scale = Math.min(1, Math.sqrt(680000 / (w * h)));
    canvas.width = Math.round(w * scale);
    canvas.height = Math.round(h * scale);
    gl.viewport(0, 0, canvas.width, canvas.height);
    gl.uniform1f(aspect, w / h);
    frame = requestAnimationFrame(render);
  };
  const start = () => {
    const program = programFor(gl);
    if (!program) return false;
    gl.useProgram(program);
    time = gl.getUniformLocation(program, 'time');
    aspect = gl.getUniformLocation(program, 'aspect');
    sync();
    return true;
  };
  if (!start()) return;
  new ResizeObserver(sync).observe(canvas);
  reduce.addEventListener('change', sync);
  document.addEventListener('visibilitychange', sync);
  canvas.addEventListener('webglcontextlost', (event) => {
    event.preventDefault();
    cancelAnimationFrame(frame);
  });
  canvas.addEventListener('webglcontextrestored', start);
}
