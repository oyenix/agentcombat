/**
 * The picture for each fighter's SUPER, drawn over the fight.
 *
 * `left` is milliseconds until the server judges the hit: positive while it
 * builds, negative afterwards. The build-up never hides the wind-up, because
 * the other player has to be able to see it and answer.
 */

export interface Scene {
  x: number; foe: number; floor: number;    // screen px
  unit: number; W: number; H: number; face: number; time: number;
}

/** These stand and call it down. The rest charge in. Mirrors SUPERS in
 *  backend/app/combat/abilities.py. */
const CASTERS = new Set(['av_toxin', 'av_orion', 'av_frostblade', 'av_nexus', 'av_vixen', 'av_seraph']);
export const castsSuper = (id?: string) => !!id && CASTERS.has(id);

const LASTS = 760;
const TAU = Math.PI * 2;
/** steady pseudo-random 0..1, so shapes don't flicker between frames */
const rnd = (n: number) => { const s = Math.sin(n * 127.1) * 43758.5; return s - Math.floor(s); };

export function superArt(
  g: CanvasRenderingContext2D, id: string, color: string, left: number, windup: number,
  weak: boolean, s: Scene,
) {
  if (left < -LASTS || left > windup) return;
  const u = s.unit, fx = s.foe, fy = s.floor - 165 * u;      // the target's chest
  const p = left > 0 ? 1 - left / windup : 1;                 // building
  const a = left > 0 ? 0 : -left / LASTS;                     // aftermath
  const hit = left <= 0;
  const fade = 1 - a;
  g.save();
  g.globalCompositeOperation = 'lighter';
  g.lineJoin = 'round';
  g.shadowColor = color; g.shadowBlur = 22;
  if (weak) g.globalAlpha = 0.45;
  const base = g.globalAlpha;
  const alpha = (v: number) => { g.globalAlpha = Math.max(0, Math.min(1, v)) * base; };
  const line = (pts: [number, number][], w: number, c: string) => {
    g.strokeStyle = c; g.lineWidth = Math.max(0.1, w);
    g.beginPath(); pts.forEach(([x, y]) => g.lineTo(x, y)); g.stroke();
  };
  const ring = (x: number, y: number, r: number, w: number, c = color, flat = 1) => {
    if (r <= 0) return;
    g.strokeStyle = c; g.lineWidth = Math.max(0.1, w);
    g.beginPath(); g.ellipse(x, y, r, r * flat, 0, 0, TAU); g.stroke();
  };
  const glow = (x: number, y: number, r: number, c: string) => {
    if (r <= 0) return;
    const grd = g.createRadialGradient(x, y, 0, x, y, r);
    grd.addColorStop(0, c); grd.addColorStop(1, 'transparent');
    g.fillStyle = grd; g.fillRect(x - r, y - r, r * 2, r * 2);
  };
  const column = (x: number, w: number, c: string, top = 0) => {
    const grd = g.createLinearGradient(x - w, 0, x + w, 0);
    grd.addColorStop(0, 'transparent'); grd.addColorStop(0.5, c); grd.addColorStop(1, 'transparent');
    g.fillStyle = grd; g.fillRect(x - w, top, w * 2, s.floor - top);
  };
  // everyone gathers light while they charge
  if (!hit) {
    alpha(p * 0.8);
    for (let n = 0; n < 16; n++) {
      const t = (s.time / 520 + rnd(n)) % 1, w = rnd(n + 50) * TAU, r = (1 - t) * 210 * u;
      g.fillStyle = color;
      g.fillRect(s.x + Math.cos(w) * r, fy + Math.sin(w) * r, 5 * u + 2, 5 * u + 2);
    }
  }

  switch (id) {
    case 'av_voltex': {            // bolts out of the sky
      const beat = Math.floor(s.time / 55), n = hit ? 5 : p > 0.35 ? 1 : 0;
      for (let b = 0; b < n; b++) {
        const x0 = (hit ? fx : s.x) + (rnd(beat + b * 9) - 0.5) * 340 * u;
        const end = hit ? fx + (rnd(b + beat) - 0.5) * 90 * u : s.x;
        const pts: [number, number][] = [];
        for (let k = 0; k <= 9; k++) {
          pts.push([x0 + (end - x0) * (k / 9) + (k && k < 9 ? (rnd(beat * 3 + k + b * 20) - 0.5) * 95 * u : 0), s.floor * (k / 9)]);
        }
        alpha(fade); line(pts, 13 * u, color); line(pts, 4 * u, '#fff');
      }
      if (hit) { alpha(fade * 0.8); glow(fx, fy, 260 * u, color); }
      break;
    }
    case 'av_titan': {             // the floor breaks open
      if (!hit) break;
      alpha(fade);
      for (const k of [1, 0.6]) ring(fx, s.floor, a * 620 * u * k, 20 * u * fade, color, 0.2);
      g.globalCompositeOperation = 'source-over';
      for (let n = 0; n < 15; n++) {
        const side = rnd(n) - 0.5, x = fx + side * 520 * u * (0.4 + a), up = Math.sin(Math.min(1, a * 1.25) * Math.PI);
        const y = s.floor - up * (90 + rnd(n + 9) * 300) * u, r = (16 + rnd(n + 3) * 34) * u;
        g.fillStyle = n % 3 ? '#4a3a2c' : color;
        g.beginPath();
        for (let k = 0; k < 5; k++) g.lineTo(x + Math.cos(k / 5 * TAU + a * 5 + n) * r, y + Math.sin(k / 5 * TAU + a * 5 + n) * r * 0.8);
        g.fill();
      }
      break;
    }
    case 'av_kensei':              // a cut every few frames
      if (!hit) break;
      for (let n = 0; n < 13; n++) {
        const t = a * 1.5 - n * 0.06;
        if (t < 0 || t > 0.5) continue;
        const w = (n % 2 ? 0.6 : 2.4) + (rnd(n) - 0.5), r = 330 * u;
        const cx = fx + (rnd(n + 4) - 0.5) * 110 * u, cy = fy + (rnd(n + 8) - 0.5) * 190 * u;
        const pts: [number, number][] = [[cx - Math.cos(w) * r, cy - Math.sin(w) * r], [cx + Math.cos(w) * r, cy + Math.sin(w) * r]];
        alpha(1 - t * 2); line(pts, 15 * u * (1 - t * 2), color); line(pts, 5 * u * (1 - t * 2), '#fff');
      }
      break;
    case 'av_toxin': {             // a cloud that boils up around them
      const k = hit ? 1 : Math.max(0, p - 0.45) / 0.55;
      for (let n = 0; n < 22; n++) {
        const w = rnd(n) * TAU + s.time / 900, r = (40 + rnd(n + 7) * 170) * u * (0.5 + k * 0.5 + a * 0.5);
        const x = fx + Math.cos(w) * r, y = s.floor - (30 + rnd(n + 3) * 330 * k) * u - a * 80 * u;
        alpha(k * fade * 0.5); glow(x, y, (50 + rnd(n + 5) * 70) * u, n % 3 ? color : '#3f7d0a');
        if (n % 2) { alpha(k * fade); ring(x, y, (7 + rnd(n) * 13) * u, 3 * u, '#dfff8a'); }
      }
      break;
    }
    case 'av_rageon': {            // a pillar of fire
      if (!hit) { alpha(p * 0.7); glow(s.x, s.floor - 60 * u, 190 * u * p, '#ff5a1e'); break; }
      const h = Math.min(1, a * 5) * s.floor;
      alpha(fade); column(fx, 170 * u, '#ff3b12', s.floor - h); column(fx, 80 * u, '#ffc14a', s.floor - h);
      for (let n = 0; n < 34; n++) {
        const t = (s.time / 480 + rnd(n)) % 1;
        g.fillStyle = n % 3 ? '#ff7a2e' : '#ffe08a';
        const r = (1 - t) * 26 * u;
        g.fillRect(fx + (rnd(n + 6) - 0.5) * 260 * u + Math.sin(t * 9 + n) * 16 * u, s.floor - t * h, r, r);
      }
      break;
    }
    case 'av_orion': {             // lock on, then fire from orbit
      if (!hit) {
        const r = (70 + (1 - p) * 190) * u, w = s.time / 500;
        alpha(0.4 + p * 0.6); ring(fx, fy, r, 4 * u);
        for (let n = 0; n < 4; n++) {
          const c = Math.cos(w + n * TAU / 4), d = Math.sin(w + n * TAU / 4);
          line([[fx + c * r * 0.75, fy + d * r * 0.75], [fx + c * r * 1.3, fy + d * r * 1.3]], 6 * u, color);
        }
        line([[fx, 0], [fx, s.floor]], 2, color);
        break;
      }
      alpha(fade); column(fx, 190 * u * (1 - a * 0.7), color); column(fx, 75 * u * (1 - a * 0.7), '#fff');
      ring(fx, s.floor, (90 + a * 420) * u, 15 * u * fade, color, 0.2);
      break;
    }
    case 'av_nyx': {               // one enormous scythe
      if (!hit) break;
      const t = Math.min(1, a * 2.6), from = s.face > 0 ? -2.5 : -0.64, sweep = s.face * 3.4 * t;
      alpha(fade);
      for (const [r, w, c] of [[270, 60, color], [286, 20, '#eaffd0']] as [number, number, string][]) {
        g.strokeStyle = c; g.lineWidth = w * u * fade;
        g.beginPath(); g.arc(fx - s.face * 40 * u, fy, r * u, from, from + sweep, s.face < 0); g.stroke();
      }
      // the mark it leaves
      const m = Math.max(0, a - 0.25) / 0.75;
      if (m > 0) { alpha(Math.sin(m * Math.PI)); line([[fx - 60 * u, fy - 60 * u], [fx + 60 * u, fy + 60 * u]], 11 * u, '#fff'); line([[fx + 60 * u, fy - 60 * u], [fx - 60 * u, fy + 60 * u]], 11 * u, '#fff'); }
      break;
    }
    case 'av_frostblade': {        // crystal closes around them
      const k = hit ? 1 : Math.max(0, p - 0.6) / 0.4;
      if (!k) break;
      g.globalCompositeOperation = 'source-over';
      for (let n = 0; n < 11; n++) {
        const x = fx + (n - 5) * 34 * u, h = (150 + rnd(n) * 220 - Math.abs(n - 5) * 16) * u * k, w = 27 * u;
        const tilt = (n - 5) * 9 * u, burst = a > 0.6 ? (a - 0.6) * 2.5 : 0;
        const by = s.floor + burst * 40 * u, bx = x + (n - 5) * burst * 70 * u;
        const ice = g.createLinearGradient(0, by - h, 0, by);
        ice.addColorStop(0, 'rgba(240,252,255,0.95)'); ice.addColorStop(1, 'rgba(70,150,230,0.35)');
        alpha((1 - burst) * (hit ? 0.8 : 0.45)); g.fillStyle = ice;
        g.beginPath(); g.moveTo(bx - w, by); g.lineTo(bx - w * 0.7 + tilt, by - h * 0.8); g.lineTo(bx + tilt, by - h); g.lineTo(bx + w * 0.8 + tilt, by - h * 0.75); g.lineTo(bx + w, by); g.fill();
      }
      break;
    }
    case 'av_nexus': {             // a hole in the arena
      const r = (hit ? 1 - a * a : p * p) * 125 * u, cx = fx - s.face * 60 * u;
      for (let n = 0; n < 46; n++) {
        const t = (s.time / 700 + rnd(n)) % 1, w = rnd(n + 2) * TAU + t * 5, q = r * (3.4 - t * 2.4);
        alpha(t); g.fillStyle = n % 4 ? color : '#f0d9ff';
        g.fillRect(cx + Math.cos(w) * q, fy + Math.sin(w) * q * 0.62, 9 * u, 9 * u);
      }
      alpha(1); ring(cx, fy, r * 1.35, 16 * u, color, 0.45); ring(cx, fy, r * 1.08, 7 * u, '#fff');
      g.globalCompositeOperation = 'source-over'; g.fillStyle = '#000';
      g.beginPath(); g.arc(cx, fy, Math.max(0, r), 0, TAU); g.fill();
      break;
    }
    case 'av_vixen': {             // eyes in the dark, all looking at you
      const k = hit ? fade : p;
      for (let n = 0; n < 7; n++) {
        const w = n / 7 * TAU + s.time / 1500, r = (hit ? 190 - a * 130 : 190) * u;
        const x = fx + Math.cos(w) * r * 1.15, y = fy + Math.sin(w) * r * 0.85, open = 24 * u * Math.min(1, k * 1.6);
        alpha(k);
        g.fillStyle = color; g.beginPath(); g.moveTo(x - 46 * u, y); g.quadraticCurveTo(x, y - open * 2, x + 46 * u, y); g.quadraticCurveTo(x, y + open * 2, x - 46 * u, y); g.fill();
        g.globalCompositeOperation = 'source-over'; g.fillStyle = '#12001c';
        g.beginPath(); g.ellipse(x + (fx - x) * 0.05, y, 6 * u, open * 0.9, 0, 0, TAU); g.fill();
        g.globalCompositeOperation = 'lighter';
      }
      if (hit) {
        alpha(fade); g.strokeStyle = '#ff7af5'; g.lineWidth = 9 * u; g.beginPath();
        for (let n = 0; n < 60; n++) { const w = n * 0.32 - s.time / 110, r = n * 3.4 * u; g.lineTo(fx + Math.cos(w) * r, fy + Math.sin(w) * r); }
        g.stroke();
      }
      break;
    }
    case 'av_zenith': {            // a star, then no star
      if (!hit) { alpha(p); glow(s.x, fy - 120 * u, (40 + p * 130) * u, color); glow(s.x, fy - 120 * u, 60 * p * u, '#fff'); break; }
      alpha(fade); glow(fx, fy, (200 + a * 620) * u, color); glow(fx, fy, (130 + a * 260) * u * fade, '#fff');
      for (let n = 0; n < 18; n++) {
        const w = n / 18 * TAU + 0.1, r0 = (60 + a * 260) * u, r1 = r0 + (90 + rnd(n) * 260) * u * fade;
        line([[fx + Math.cos(w) * r0, fy + Math.sin(w) * r0], [fx + Math.cos(w) * r1, fy + Math.sin(w) * r1]], 9 * u * fade, '#fff3c4');
      }
      ring(fx, fy, a * 560 * u, 26 * u * fade);
      break;
    }
    case 'av_seraph': {            // light through a halo
      const k = hit ? 1 : p;
      alpha(k * fade); ring(fx, 70 * u + s.H * 0.12, 150 * u * k, 11 * u, color, 0.24); ring(fx, 70 * u + s.H * 0.12, 105 * u * k, 5 * u, '#fff', 0.24);
      if (!hit) { alpha(p * 0.35); column(fx, 70 * u, color); break; }
      column(fx, 200 * u, color); column(fx, 95 * u, '#fffbe6');
      for (let n = 0; n < 16; n++) {    // feathers
        const t = (a * 0.9 + rnd(n)) % 1, x = fx + (rnd(n + 2) - 0.5) * 420 * u + Math.sin(t * 7 + n) * 26 * u;
        g.fillStyle = '#fff6d0'; g.beginPath(); g.ellipse(x, t * s.floor, 5 * u, 19 * u, Math.sin(t * 7 + n) * 0.8, 0, TAU); g.fill();
      }
      break;
    }
    default:                       // someone without a super of their own
      if (hit) { alpha(fade); ring(fx, fy, a * 300 * u, 16 * u * fade); }
  }
  g.restore();
}
