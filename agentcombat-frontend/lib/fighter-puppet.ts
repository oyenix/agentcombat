/**
 * Draws one fighter: art cut into parts, hung on a skeleton, posed per frame.
 *
 * Angles are canvas angles (0 = right, 90° = down) for a fighter facing
 * right. Everything is in the art's own pixels; the caller scales and flips.
 */
import rigData from './fighter-rigs.json';
import { AVATARS, DEFAULT_FIGHTER } from './avatars';

type V = [number, number];
interface Part { r: number[]; o: number[]; a: number[]; b: number[] }
type Rig = Record<string, Part>;
const RIGS = rigData as unknown as Record<string, Rig>;

type LimbName = 'near_arm' | 'far_arm' | 'near_leg' | 'far_leg';

/** Where a limb should point. Angles in degrees; w = 0 leaves the artwork's
 *  own pose, 1 is fully posed. `ext` pushes the fist or foot out on a piston. */
export interface Limb { up: number; lo: number; end?: number; w: number; ext?: number }

export interface Pose {
  lean: number;       // torso tilt, degrees; + is forwards
  head: number;       // extra head tilt
  dx: number;         // body shift
  dy: number;
  limbs: Record<LimbName, Limb>;
}

export interface Fighter {
  id: string;
  rig: Rig;
  atlas: CanvasImageSource;
  color: string;
  /** art pixel that sits on the fighter's spot on the floor */
  root: V;
  height: number;
  /** Orion never puts the rifle down */
  rifle: boolean;
}

const RAD = Math.PI / 180;
const ang = (p: Part) => Math.atan2(p.b[1] - p.a[1], p.b[0] - p.a[0]);
const len = (p: Part) => Math.hypot(p.b[0] - p.a[0], p.b[1] - p.a[1]);
export const lerp = (a: number, b: number, t: number) => a + (b - a) * t;
const turn = (from: number, to: number, w: number) => {
  let d = (to - from) % (Math.PI * 2);
  if (d > Math.PI) d -= Math.PI * 2;
  if (d < -Math.PI) d += Math.PI * 2;
  return from + d * w;
};

const cache = new Map<string, Promise<Fighter>>();

/** `skin` may be empty or no longer exist: both get the unpainted frame. */
export function loadFighter(skin?: string): Promise<Fighter> {
  const known = !!skin && !!RIGS[skin];
  const id = known ? skin! : DEFAULT_FIGHTER;
  const key = known ? id : 'plain';
  let p = cache.get(key);
  if (!p) {
    p = new Promise<Fighter>((resolve, reject) => {
      const img = new Image();
      img.onload = () => {
        const rig = RIGS[id];
        const feet = [rig.near_leg_end, rig.far_leg_end];
        const floor = Math.max(...feet.map((f) => f.o[1] + f.r[3]));
        resolve({
          id, rig,
          atlas: known ? img : unpainted(img),
          color: known ? AVATARS[id].color : '#cbd5e1',
          root: [(feet[0].a[0] + feet[1].a[0]) / 2, floor],
          height: floor - rig.head.o[1],
          rifle: id === 'av_orion',
        });
      };
      img.onerror = () => { cache.delete(key); reject(new Error(`Could not load ${id}`)); };
      img.src = `/fighters/${id}.webp`;
    });
    cache.set(key, p);
  }
  return p;
}

function unpainted(img: HTMLImageElement): HTMLCanvasElement {
  const c = document.createElement('canvas');
  c.width = img.width; c.height = img.height;
  const g = c.getContext('2d')!;
  g.drawImage(img, 0, 0);
  const d = g.getImageData(0, 0, c.width, c.height);
  for (let i = 0; i < d.data.length; i += 4) {
    const v = d.data[i] * 0.35 + d.data[i + 1] * 0.45 + d.data[i + 2] * 0.35;
    d.data[i] = v * 0.95; d.data[i + 1] = v; d.data[i + 2] = Math.min(255, v * 1.08);
  }
  g.putImageData(d, 0, 0);
  return c;
}

interface Bone { part: string; at: V; rot: number }

/** Telescoping rod between a wrist (or ankle) and an extended fist (foot). */
function piston(g: CanvasRenderingContext2D, from: V, to: V, width: number, color: string) {
  const d = Math.hypot(to[0] - from[0], to[1] - from[1]);
  if (d < 4) return;
  g.save();
  g.translate(from[0], from[1]);
  g.rotate(Math.atan2(to[1] - from[1], to[0] - from[0]));
  const n = Math.max(2, Math.round(d / 34));
  for (let i = 0; i < n; i++) {
    const w = width * (1 - (i / n) * 0.35), x = (d / n) * i;
    g.fillStyle = '#0b0e14'; g.fillRect(x - 2, -w / 2 - 2, d / n + 5, w + 4);
    g.fillStyle = '#3b4454'; g.fillRect(x, -w / 2, d / n, w);
    g.fillStyle = '#8b97ab'; g.fillRect(x, -w / 2 + w * 0.14, d / n, w * 0.16);
    g.fillStyle = color; g.fillRect(x + d / n - 6, -w / 2, 5, w);
  }
  g.restore();
}

export interface Drawn { fist: V; foot: V; chest: V; head: V; hands: Record<string, V> }

/**
 * Draw with the origin at the fighter's spot on the floor. Feet are planted:
 * whatever the legs do, the lowest one touches the ground unless airborne.
 */
export function drawFighter(
  g: CanvasRenderingContext2D, f: Fighter, pose: Pose, airborne: boolean,
): Drawn {
  const { rig } = f;
  const torso = rig.torso;
  const hip = torso.a as V;
  const tr = pose.lean * RAD;
  const spin = (p: number[], c: V, r: number, to: V): V => {
    const x = p[0] - c[0], y = p[1] - c[1];
    return [to[0] + x * Math.cos(r) - y * Math.sin(r), to[1] + x * Math.sin(r) + y * Math.cos(r)];
  };
  const hipAt: V = [hip[0] + pose.dx, hip[1] + pose.dy];

  const bones: Record<string, Bone> = {};
  const rods: Partial<Record<LimbName, [V, V, number]>> = {};
  const tips = {} as Record<LimbName, V>;
  for (const name of Object.keys(pose.limbs) as LimbName[]) {
    const l = pose.limbs[name];
    const arm = name.endsWith('arm');
    const [u, m, e] = ['up', 'lo', 'end'].map((k) => rig[`${name}_${k}`]);
    // arms hang off the leaning torso; legs off the hips
    const rest = arm ? tr : 0;
    const aU = turn(ang(u) + rest, l.up * RAD, l.w);
    const aM = turn(ang(m) + rest, l.lo * RAD, l.w);
    const aE = turn(ang(e) + (aM - ang(m)), (l.end ?? l.lo) * RAD, l.end === undefined ? 0 : l.w);
    const p0 = arm ? spin(u.a, hip, tr, hipAt)
      : [u.a[0] + pose.dx, u.a[1] + pose.dy] as V;
    const p1: V = [p0[0] + Math.cos(aU) * len(u), p0[1] + Math.sin(aU) * len(u)];
    const p2: V = [p1[0] + Math.cos(aM) * len(m), p1[1] + Math.sin(aM) * len(m)];
    const ext = l.ext ?? 0;
    const p3: V = [p2[0] + Math.cos(aM) * ext, p2[1] + Math.sin(aM) * ext];
    bones[`${name}_up`] = { part: `${name}_up`, at: p0, rot: aU - ang(u) };
    bones[`${name}_lo`] = { part: `${name}_lo`, at: p1, rot: aM - ang(m) };
    bones[`${name}_end`] = { part: `${name}_end`, at: p3, rot: aE - ang(e) };
    if (ext > 4) rods[name] = [p2, p3, arm ? 26 : 34];
    tips[name] = [p3[0] + Math.cos(aE) * len(e), p3[1] + Math.sin(aE) * len(e)];
  }

  // plant the feet
  const sole = (n: LimbName) => {
    const p = rig[`${n}_end`], b = bones[`${n}_end`];
    return Math.max(...[[0, 1], [1, 1]].map(([cx, cy]) =>
      spin([p.o[0] + p.r[2] * cx, p.o[1] + p.r[3] * cy], p.a as V, b.rot, b.at)[1]));
  };
  const drop = airborne ? 0 : f.root[1] - Math.max(sole('near_leg'), sole('far_leg'));

  g.save();
  g.translate(-f.root[0], -f.root[1] + drop);
  const draw = (b: Bone) => {
    const p = rig[b.part];
    if (!p) return;
    g.save();
    g.translate(b.at[0], b.at[1]);
    g.rotate(b.rot);
    g.drawImage(f.atlas, p.r[0], p.r[1], p.r[2], p.r[3],
      p.o[0] - p.a[0], p.o[1] - p.a[1], p.r[2], p.r[3]);
    g.restore();
  };
  const limb = (n: LimbName) => {
    draw(bones[`${n}_up`]);
    const rod = rods[n];
    if (rod) piston(g, rod[0], rod[1], rod[2], f.color);
    draw(bones[`${n}_lo`]);
    draw(bones[`${n}_end`]);
  };
  const onTorso = (part: string, extra = 0): Bone => ({
    part, at: spin(rig[part]?.a ?? hip, hip, tr, hipAt), rot: tr + extra * RAD,
  });

  if (rig.back) draw(onTorso('back', -pose.lean * 0.35));
  limb('far_arm');
  limb('far_leg');
  limb('near_leg');
  draw(onTorso('torso'));
  draw(onTorso('head', pose.head));
  limb('near_arm');
  draw(onTorso('pad'));
  g.restore();

  const out = (p: V): V => [p[0] - f.root[0], p[1] - f.root[1] + drop];
  const chest = spin([torso.b[0], torso.b[1] + 90], hip, tr, hipAt);
  const hands = Object.fromEntries(Object.entries(tips).map(([k, v]) => [k, out(v)]));
  return {
    hands, fist: hands.near_arm, foot: hands.near_leg, chest: out(chest),
    head: out(spin(rig.head.b, hip, tr, hipAt)),
  };
}
