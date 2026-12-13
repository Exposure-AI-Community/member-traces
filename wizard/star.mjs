// The Exposure star as it stands in the hero of academy.exposureai.org: halftone dots printed on a
// slab in space that turns slowly. This is that page's fragment shader (NeuralLogo.tsx) run once per
// character cell instead of once per pixel: a ray through each dot, eight layers through the slab's
// thickness, a lit face and lit walls, and the academy icon's gradient painted across it.

const COLS = 26, ROWS = 13;          // character cells (a cell is twice as tall as wide), 2 by 4 dots each
const G = 64;                        // side of the field the "shader" reads
const CAM = 3.4, LAYERS = 8, THICK = 0.30;
const LIGHT = [-0.45, -0.70, 0.55];
const G_BLUE = [0.031, 0.216, 0.847], G_VIOLET = [0.416, 0.184, 0.816], G_PINK = [0.769, 0.216, 0.604], G_CORAL = [0.918, 0.373, 0.333];
const STAR = 'M38.804 36.493c.936 1.25-1.061 3.247-2.311 2.311-13.57-10.147-20.37-10.147-33.94 0-1.25.936-3.247-1.061-2.312-2.311 10.148-13.57 10.148-20.37 0-33.94-.935-1.25 1.062-3.247 2.312-2.311 13.57 10.147 20.37 10.147 33.94 0 1.25-.936 3.247 1.061 2.311 2.311-10.147 13.57-10.147 20.37 0 33.94Z';

const mix = (a, b, t) => a + (b - a) * t;
const mix3 = (a, b, t) => [mix(a[0], b[0], t), mix(a[1], b[1], t), mix(a[2], b[2], t)];
const clamp = (x, lo = 0, hi = 1) => Math.min(hi, Math.max(lo, x));
const smooth = (e0, e1, x) => { const t = clamp((x - e0) / (e1 - e0)); return t * t * (3 - 2 * t); };
const dot3 = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];

/** The logo path (an M and relative cubic curves) as a polygon in the 40 by 40 box. */
function outline() {
  const nums = STAR.match(/-?\d*\.?\d+/g).map(Number);
  let x = nums[0], y = nums[1];
  const pts = [[x, y]];
  for (let i = 2; i + 5 < nums.length; i += 6) {
    const [x1, y1, x2, y2, x3, y3] = [x + nums[i], y + nums[i + 1], x + nums[i + 2], y + nums[i + 3], x + nums[i + 4], y + nums[i + 5]];
    for (let s = 1; s <= 12; s++) {
      const t = s / 12, u = 1 - t;
      pts.push([u * u * u * x + 3 * u * u * t * x1 + 3 * u * t * t * x2 + t * t * t * x3, u * u * u * y + 3 * u * u * t * y1 + 3 * u * t * t * y2 + t * t * t * y3]);
    }
    x = x3; y = y3;
  }
  return pts;
}

/** r: ink, softened like the page's brush; gx, gy: which way it rises. The star fills 4/5 of the square. */
function field() {
  const poly = outline(), ink = new Float32Array(G * G);
  const inside = (px, py) => {
    let c = false;
    for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
      const [xi, yi] = poly[i], [xj, yj] = poly[j];
      if ((yi > py) !== (yj > py) && px < ((xj - xi) * (py - yi)) / (yj - yi) + xi) c = !c;
    }
    return c;
  };
  for (let y = 0; y < G; y++) for (let x = 0; x < G; x++) {
    let n = 0;
    for (let sy = 0; sy < 3; sy++) for (let sx = 0; sx < 3; sx++) {
      const u = ((x + (sx + 0.5) / 3) / G - 0.5) / 0.8 + 0.5, v = ((y + (sy + 0.5) / 3) / G - 0.5) / 0.8 + 0.5;
      if (u >= 0 && u <= 1 && v >= 0 && v <= 1 && inside(u * 39.046, v * 39.046)) n++;
    }
    ink[y * G + x] = n / 9;
  }
  const blur = (src) => {                           // box blur, twice each way
    const tmp = new Float32Array(G * G), out = new Float32Array(G * G);
    for (let pass = 0; pass < 2; pass++) {
      const from = pass ? out : src;
      for (let y = 0; y < G; y++) for (let x = 0; x < G; x++) { let a = 0, n = 0; for (let k = -1; k <= 1; k++) { const xx = x + k; if (xx >= 0 && xx < G) { a += from[y * G + xx]; n++; } } tmp[y * G + x] = a / n; }
      for (let y = 0; y < G; y++) for (let x = 0; x < G; x++) { let a = 0, n = 0; for (let k = -1; k <= 1; k++) { const yy = y + k; if (yy >= 0 && yy < G) { a += tmp[yy * G + x]; n++; } } out[y * G + x] = a / n; }
    }
    return out;
  };
  const r = blur(ink), gx = new Float32Array(G * G), gy = new Float32Array(G * G);
  for (let y = 1; y < G - 1; y++) for (let x = 1; x < G - 1; x++) {
    gx[y * G + x] = (r[y * G + x + 1] - r[y * G + x - 1]) * 4; gy[y * G + x] = (r[(y + 1) * G + x] - r[(y - 1) * G + x]) * 4;
  }
  return { r, gx, gy };
}

let F = null;
function sample(u, v) {                             // nearest texel; outside the square there is nothing
  const x = Math.floor((u * 0.5 + 0.5) * G), y = Math.floor((v * 0.5 + 0.5) * G);
  if (x < 0 || y < 0 || x >= G || y >= G) return [0, 0, 0];
  const i = y * G + x;
  return [F.r[i], F.gx[i], F.gy[i]];
}

// braille dot bits by (row, column) inside one cell, and a 4 by 4 ordered-dither matrix: the halftone
const BIT = [[0x01, 0x08], [0x02, 0x10], [0x04, 0x20], [0x40, 0x80]];
const BAYER = [[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]].map((r) => r.map((v) => (v + 0.5) / 16));

/** The slab at `time` seconds, as ROWS lines of COLS characters. Every cell holds 2 by 4 printed dots. */
export function starLines(time, color = true) {
  F ??= field();
  const yaw = (time / 12) * 2 * Math.PI, pitch = 0.20 * Math.sin(time * 0.31 + 1.0), roll = 0.07 * Math.sin(time * 0.17 + 2.0);
  const ca = Math.cos(yaw), sa = Math.sin(yaw), cb = Math.cos(pitch), sb = Math.sin(pitch), cc = Math.cos(roll), sc = Math.sin(roll);
  // R = Ry(yaw) Rx(pitch) Rz(roll): slab to world. Its transpose takes a world vector into the slab's frame.
  const R = [[ca * cc + sa * sb * sc, -ca * sc + sa * sb * cc, sa * cb], [cb * sc, cb * cc, -sb], [-sa * cc + ca * sb * sc, sa * sc + ca * sb * cc, ca * cb]];
  const toSlab = (v) => [R[0][0] * v[0] + R[1][0] * v[1] + R[2][0] * v[2], R[0][1] * v[0] + R[1][1] * v[1] + R[2][1] * v[2], R[0][2] * v[0] + R[1][2] * v[1] + R[2][2] * v[2]];
  const toWorld = (v) => [dot3(R[0], v), dot3(R[1], v), dot3(R[2], v)];
  const o = toSlab([0, 0, CAM]);
  const W = COLS * 2, H = ROWS * 4;

  /** [ink, along] for the dot at (x, y) of the W by H dot grid: the page's main(), minus the mouse. */
  const shade = (x, y) => {
    const px = (((x + 0.5) / W) * 2 - 1) * 1.18, py = (((y + 0.5) / H) * 2 - 1) * 1.18;
    const len = Math.hypot(px, py, CAM);
    const d = toSlab([px / len, py / len, -CAM / len]);
    if (Math.abs(d[2]) < 1e-4) return [0, 0.5];
    const near = d[2] < 0 ? 1 : -1;
    const faceLight = Math.max(0, dot3(toWorld([0, 0, near]), LIGHT));
    let ink = 0, see = 1;
    for (let k = 0; k < LAYERS && see > 0.01; k++) {
      const z = near * THICK * (0.5 - k / (LAYERS - 1)), t = (z - o[2]) / d[2];
      const u = o[0] + t * d[0], v = o[1] + t * d[1];
      const f = sample(u, v);
      const here = f[0] * smooth(1.0, 0.82, Math.max(Math.abs(u), Math.abs(v)));
      const a = smooth(0.40, 0.56, here);
      let wet;
      if (k === 0) wet = mix(0.62, 0.36, faceLight) + 0.30 * (1 - smooth(0.52, 0.92, here));
      else {
        const steep = Math.hypot(f[1], f[2]);
        const n = toWorld([-f[1] / (steep + 1e-4), -f[2] / (steep + 1e-4), 0]);
        wet = mix(0.60, mix(0.96, 0.24, Math.max(0, dot3(n, LIGHT))), smooth(0, 0.04, steep));
      }
      ink += see * a * wet;
      see *= 1 - a;
    }
    const mx = o[0] - (o[2] / d[2]) * d[0], my = o[1] - (o[2] / d[2]) * d[1];
    return [clamp(ink * 1.8), clamp(0.5 + 0.42 * mx + 0.26 * my)];
  };

  const lines = [];
  for (let row = 0; row < ROWS; row++) {
    let line = '';
    for (let col = 0; col < COLS; col++) {
      let bits = 0, inkSum = 0, alongSum = 0, n = 0;
      for (let dy = 0; dy < 4; dy++) for (let dx = 0; dx < 2; dx++) {
        const x = col * 2 + dx, y = row * 4 + dy;
        const [ink, along] = shade(x, y);
        if (ink <= 0.02) continue;
        const h = Math.sin(x * 127.1 + y * 311.7) * 43758.5453, twinkle = 0.92 + 0.16 * Math.sin(time * 1.7 + 6.2832 * (h - Math.floor(h)));
        if (ink * twinkle > BAYER[y % 4][x % 4] * 0.9) { bits |= BIT[dy][dx]; inkSum += ink; alongSum += along; n++; }
      }
      if (!bits) { line += ' '; continue; }
      const ch = String.fromCodePoint(0x2800 + bits);
      if (!color) { line += ch; continue; }
      const along = alongSum / n, dark = smooth(0.30, 0.95, inkSum / n);
      const hue = along < 0.38 ? mix3(G_BLUE, G_VIOLET, along / 0.38) : along < 0.72 ? mix3(G_VIOLET, G_PINK, (along - 0.38) / 0.34) : mix3(G_PINK, G_CORAL, (along - 0.72) / 0.28);
      const c = mix3(mix3(hue, [1, 0.97, 0.94], 0.26), hue.map((v) => v * 0.92), dark).map((v) => Math.round(clamp(v) * 255));
      line += `\x1b[38;2;${c.join(';')}m${ch}`;
    }
    lines.push(color ? line + '\x1b[0m' : line);
  }
  return lines;
}

/** A header whose star keeps turning while lines are printed under it. */
export function header(out, text, { animate }) {
  const first = Math.floor((ROWS - text.length) / 2);
  const side = (i) => (text[i - first] ? '   ' + text[i - first] : '');
  const draw = (t) => starLines(t, animate || !!out.isTTY).map((l, i) => ' ' + l + side(i));
  const REST = 0.9;                                  // a three-quarter view: where it comes to rest
  let below = 0, time = REST, timer = null;
  out.write(draw(time).join('\n') + '\n');
  const paint = () => out.write(`\x1b[s\x1b[${below + ROWS}A\r` + draw(time).map((l) => l + '\x1b[K').join('\n') + '\x1b[u');
  const gone = () => below + ROWS + 1 >= (out.rows || 24);     // the star scrolled away: leave it be
  const halt = () => { if (timer) { clearInterval(timer); timer = null; } };
  return {
    line(s = '') { out.write(s + '\n'); below += String(s).split('\n').length; },
    spin() { if (animate && !timer) timer = setInterval(() => { if (gone()) return halt(); time += 0.09; paint(); }, 90); },
    stop() { if (!timer) return; halt(); if (!gone()) { time = REST; paint(); } },
    async intro(ms) { if (!animate) return; this.spin(); await new Promise((r) => setTimeout(r, ms)); },
    height: ROWS,
  };
}
