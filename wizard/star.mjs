// The Exposure star (the mark in the logo: a square pinched in on all four sides), drawn in braille
// dots and turning about its upright axis, the way the slab turns in the hero of academy.exposureai.org.

const W = 12, H = 6;                 // character cells; each holds 2 x 4 dots
const SAG = 0.42;                    // how far the middle of a side is pulled in, of the half-side
const BLUE = [8, 55, 216], VIOLET = [106, 47, 208];    // the icon's gradient, left to right

const inside = (u, v) => Math.abs(u) <= 1 && Math.abs(v) <= 1
  && Math.abs(v) <= 1 - SAG * (1 - u * u) && Math.abs(u) <= 1 - SAG * (1 - v * v);

// braille dot bits by (column, row) inside one cell
const BIT = [[0x01, 0x08], [0x02, 0x10], [0x04, 0x20], [0x40, 0x80]];

/** The star turned by `theta` radians, as H lines of W characters (with colour when `color`). */
export function starLines(theta, color = true) {
  const c = Math.cos(theta), squash = Math.max(Math.abs(c), 0.06);
  const lines = [];
  for (let row = 0; row < H; row++) {
    let line = '';
    for (let col = 0; col < W; col++) {
      let bits = 0;
      for (let dy = 0; dy < 4; dy++) for (let dx = 0; dx < 2; dx++) {
        const x = ((col * 2 + dx + 0.5) / (W * 2)) * 2 - 1, y = ((row * 4 + dy + 0.5) / (H * 4)) * 2 - 1;
        if (inside(x / squash, y)) bits |= BIT[dy][dx];
      }
      const ch = bits ? String.fromCodePoint(0x2800 + bits) : ' ';
      if (!color || !bits) { line += ch; continue; }
      const t = (c < 0 ? W - 1 - col : col) / (W - 1);          // the gradient turns with the slab
      const rgb = BLUE.map((b, i) => Math.round(b + (VIOLET[i] - b) * t));
      line += `\x1b[38;2;${rgb.join(';')}m${ch}`;
    }
    lines.push(color ? line + '\x1b[0m' : line);
  }
  return lines;
}

/** A header whose star keeps turning while lines are printed under it. `write` is stdout.write. */
export function header(out, text, { animate }) {
  const side = (i) => (text[i] ? '   ' + text[i] : '');
  const draw = (theta) => starLines(theta, animate || !!out.isTTY).map((l, i) => ' ' + l + side(i));
  let below = 0, theta = 0, timer = null;
  out.write(draw(0).join('\n') + '\n');
  const tick = () => {
    if (below + H + 1 >= (out.rows || 24)) { if (timer) { clearInterval(timer); timer = null; } return; }   // the star scrolled away: leave it be
    theta += 0.16;
    const up = below + H;
    out.write(`\x1b[s\x1b[${up}A\r` + draw(theta).map((l) => l + '\x1b[K').join('\n') + '\x1b[u');
  };
  const stop = () => {
    if (!timer) return;
    clearInterval(timer); timer = null;
    theta = -0.16; tick();                                     // come to rest facing forward, never edge-on
  };
  return {
    line(s = '') { out.write(s + '\n'); below += String(s).split('\n').length; },
    spin() { if (animate && !timer) timer = setInterval(tick, 70); },
    stop,
    /** Turn for `ms` before going on. */
    async intro(ms) { if (!animate) return; this.spin(); await new Promise((r) => setTimeout(r, ms)); },
    height: H,
  };
}
