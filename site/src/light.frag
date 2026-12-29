#version 300 es
precision highp float;
uniform float time;
uniform float aspect;
in vec2 uv;
out vec4 color;

const vec3 gold = vec3(1., .855, .094);
const vec3 amber = vec3(.87, .55, .012);

// Each fold has a narrow lit edge and a longer, softly shaded side.
float fold(float d, float soft, float sharp) {
  float v = d / mix(soft, sharp, smoothstep(-.012, .012, d));
  return exp(-v * v);
}

void main() {
  float t = time * .32;
  float mobile = 1. - smoothstep(1., 1.16, aspect);
  vec2 p = uv;
  p.x += .048 * sin(5.2 * uv.y + t) + .036 * cos(3.1 * uv.y - t * .83);
  p.y += .065 * sin(5.4 * p.x + t * 1.28) + .038 * sin(8. * p.x - t);

  // A flowing S-curve passes behind the app window.
  float turn = smoothstep(.21, 1.05, p.x + .05 * sin(.91 * t));
  float wave = p.y + .07 - 1.16 * turn + mobile * .49 * turn;
  float twist = .09 * cos(6. * p.x + t * 1.24 + 1.6 * p.y);
  float top = wave + twist - .061;
  float sheen = fold(top, .182, .024) * .54 + fold(top - .009, .032, .007) * .22;
  sheen += fold(wave - .085 + .48 * twist, .13, .015) * .27;
  sheen += fold(wave + .085 - twist, .055, .23) * .34;
  sheen += fold(wave + .063 - twist, .011, .035) * .16;
  float light = .12 + .87 * smoothstep(.03, .86, uv.x);
  float haze = .22 * fold(wave, .47, .29);

  float low = p.y - .04 - .14 * sin(3.5 * p.x + t * .79) + .12 * p.x;
  float glint = fold(low, .11, .023) * .22 + fold(low + twist, .19, .06) * .12;
  float lift = fold(p.y - .96 - .34 * p.x, .14, .2) * .08;
  vec3 tint = mix(amber, gold, .68 + .28 * sin(t + 4. * p.x));
  float textShade = smoothstep(.38, .69, uv.x) + smoothstep(.26, .48, abs(uv.y - .53));
  float phoneShade = 1. - smoothstep(.28, .46, uv.y);
  float visibility = mix(.13 + .87 * min(textShade, 1.), .09 + .91 * phoneShade, mobile);
  float crest = fold(p.y - .91 - .13 * sin(4. * p.x - t), .19, .053);
  vec3 glow = (sheen * light * tint + haze * amber + glint * gold + lift * gold) * visibility;
  glow += tint * crest * (.08 + .19 * mobile) * smoothstep(.16, .95, uv.x);
  glow /= max(1., glow.r * 1.07);
  // One level of static dithering smooths low-light gradients.
  float grain = fract(52.982 * fract(dot(gl_FragCoord.xy, vec2(.06711, .00584)))) - .5;
  color = vec4(vec3(.047, .047, .05) + glow + grain / 255., 1.);
}
