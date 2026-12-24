'use client';

import { forwardRef, useEffect, useImperativeHandle, useRef } from 'react';
import type { FighterSnap, StateMsg } from '@/lib/combat-client';
import {
  drawFighter, lerp, loadFighter, type Drawn, type Fighter, type Limb, type Pose,
} from '@/lib/fighter-puppet';
import { castsSuper, superArt } from '@/components/game/super-art';

/**
 * The fight itself, on one canvas.
 *
 * The server decides everything (positions, timing, who got hit). This turns
 * its 20 snapshots a second into 60fps motion: positions are smoothed, and
 * strikes run off the server's own wind-up clock, so a fist is fully
 * stretched at the moment the hit is judged. What you see is what you can
 * block.
 *
 * Your own fighter doesn't wait for the server: a tap starts the move at once
 * (see `press` and `act`). When the server's answer arrives the move keeps
 * going, now timed to the server's hit. If the server refused it, the fighter
 * eases back. Nothing about who gets hit is ever decided here.
 */

/** Moves that can start before the server answers. */
export type Act = 'light' | 'heavy' | 'super' | 'defend' | 'jump' | 'skill';

export interface FighterStageHandle {
  /** the attack button went down; whether it's a punch or a kick isn't known yet */
  press(): void;
  /** a move was sent. True if your fighter has started it. */
  act(kind: Act): boolean;
  state(s: StateMsg): void;
  reset(): void;
}

const ARENA = 1000;          // world width; mirrors TUNING in combat/engine.py
const JUMP_MS = 620;
const BODY = 300;            // a fighter is this many world units tall

const clamp = (v: number, a = 0, b = 1) => Math.min(b, Math.max(a, v));
const RIFLE = 330;           // art pixels from Orion's hand to the muzzle
const ease = (t: number) => t * t * (3 - 2 * t);

type Move = 'jab' | 'cross' | 'kick' | 'super' | 'dash' | 'cast' | 'summon';

interface Actor {
  x: number;
  shown: boolean;
  walk: number;              // stride phase, advanced by distance covered
  stride: number;            // 0..1, how much of the walk cycle to show
  move: Move;
  count: number;             // strikes thrown, to alternate hands
  windEnds: number;          // server time the current strike lands
  windLen: number;
  skillAt: number;           // server time the signature move was used
  struckAt: number;          // server time the last strike landed
  hurtAt: number; hurtPower: number;
  guardAt: number; parryAt: number;
  guard: number;             // 0..1 smoothed
  dead: number;              // local time of the KO
  drawn: Drawn | null;
}

/** What your fighter is doing ahead of the server. Times are match time, except
 *  `sent`, which is local. `sent` 0 = the button is still down. */
interface Ahead {
  strike: { kind: 'light' | 'heavy' | 'super'; from: number; pressed: number; sent: number } | null;
  guard: number;             // local time a block was sent, 0 = none
  jump: { from: number; sent: number; real: number } | null;
  skill: number;             // local time a skill was sent
  /** a refused strike eases out from here */
  undo: { q: number; at: number } | null;
  q: number;                 // last frame's strike curve
  /** tap to answer, measured from real answers */
  delay: number;
  /** wind-up lengths, as last seen from the server */
  len: Record<'light' | 'heavy' | 'super', number>;
}
const ahead = (): Ahead => ({
  strike: null, guard: 0, jump: null, skill: 0, undo: null, q: 0, delay: 120,
  len: { light: 375, heavy: 600, super: 900 },
});
const HOLD_MS = 350;         // held this long, an attack is a kick (combat.tsx)

const actor = (x: number): Actor => ({
  x, shown: false, walk: 0, stride: 0, move: 'jab', count: 0, windEnds: -1, windLen: 1,
  skillAt: -9999, struckAt: -9999, hurtAt: -9999, hurtPower: 0, guardAt: -9999, parryAt: -9999,
  guard: 0, dead: 0, drawn: null,
});

const mix = (a: Limb, b: Limb, t: number): Limb => ({
  up: lerp(a.up, b.up, t), lo: lerp(a.lo, b.lo, t), w: lerp(a.w, b.w, t),
  ext: lerp(a.ext ?? 0, b.ext ?? 0, t),
  end: a.end === undefined && b.end === undefined ? undefined
    : lerp(a.end ?? a.lo, b.end ?? b.lo, t),
});

interface Props {
  skins: [string | undefined, string | undefined];
  /** kept over each fighter's head, for damage numbers and effects */
  anchors: React.MutableRefObject<(HTMLDivElement | null)[]>;
}

export const FighterStage = forwardRef<FighterStageHandle, Props>(
  function FighterStage({ skins, anchors }, ref) {
    const canvasRef = useRef<HTMLCanvasElement>(null);
    const fighters = useRef<(Fighter | null)[]>([null, null]);
    const actors = useRef<Actor[]>([actor(310), actor(690)]);
    const cam = useRef({ k: 0, x: 500 });   // 0 = whole arena, 1 = pushed in on a super
    const mine = useRef<Ahead>(ahead());
    const snap = useRef<{ s: StateMsg; at: number; paused: boolean } | null>(null);

    useEffect(() => {
      let live = true;
      skins.forEach((skin, i) => {
        loadFighter(skin).then((f) => { if (live) fighters.current[i] = f; }).catch(() => {});
      });
      return () => { live = false; };
      // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [skins[0], skins[1]]);

    /** Match time right now, carried on from the last snapshot. */
    const clockNow = () => {
      const c = snap.current;
      return !c ? 0 : c.paused ? c.s.t : c.s.t + Math.min(150, performance.now() - c.at);
    };
    const moveOf = (i: number, kind: string, count: number): Move =>
      kind === 'super' ? (castsSuper(fighters.current[i]?.id) ? 'summon' : 'super')
        : kind === 'skill' ? (fighters.current[i]?.id === 'av_voltex' ? 'dash' : 'cast')
        : kind === 'heavy' ? 'kick' : count % 2 ? 'jab' : 'cross';
    /** Could the server accept this, by the time it gets there? */
    const can = (kind: Act | 'press') => {
      const c = snap.current, m = mine.current;
      if (!c || c.s.over) return false;
      const f = c.s.fighters[0], now = clockNow(), there = now + m.delay / 2;
      if (there < f.staggered_until || there < f.exhausted_until || f.jump_started >= 0 || m.jump) return false;
      const idle = f.phase === 'idle' || (f.phase === 'cooldown' && f.phase_ends_at <= there);
      const striking = !idle || !!m.strike?.sent;
      if (kind === 'defend') return there >= (f.block_ready_at ?? 0) && !f.blocking && !m.guard;
      if (kind === 'jump') {
        return there >= (f.jump_ready_at ?? 0) && !f.blocking && !m.guard && f.phase !== 'windup' && !m.strike?.sent;
      }
      if (kind === 'skill') {
        return f.skill_ready_at !== null && there >= f.skill_ready_at && f.phase !== 'windup' && !m.strike?.sent;
      }
      return !striking && (kind !== 'super' || f.super_ready);
    };
    const start = (kind: 'light' | 'heavy' | 'super', sent: number) => {
      const a = actors.current[0], m = mine.current, now = clockNow();
      a.count++;
      a.move = moveOf(0, kind, a.count);
      m.undo = null;
      m.strike = { kind, from: now, pressed: performance.now(), sent };
      a.windEnds = now + m.delay + m.len[kind];
      a.windLen = a.windEnds - now;
    };

    useImperativeHandle(ref, () => ({
      press() {
        if (can('press')) start('light', 0);
      },
      act(kind) {
        const m = mine.current, a = actors.current[0], local = performance.now();
        const held = m.strike && !m.strike.sent ? m.strike : null;
        const ok = can(kind);
        if (kind === 'light' || kind === 'heavy' || kind === 'super') {
          if (!ok) { if (held) { m.undo = { q: m.q, at: local }; m.strike = null; a.windEnds = -1; } return false; }
          if (!held) { start(kind, local); return true; }
          held.sent = local;
          if (held.kind !== kind) { held.kind = kind; a.move = moveOf(0, kind, a.count); }
          a.windEnds = clockNow() + m.delay + m.len[kind];
          a.windLen = a.windEnds - held.from;
          return true;
        }
        if (!ok) return false;
        if (kind === 'defend') m.guard = local;
        else if (kind === 'jump') m.jump = { from: clockNow(), sent: local, real: -1 };
        else { m.skill = local; a.skillAt = clockNow(); }
        return true;
      },
      reset() {
        // the connection's delay and the wind-up lengths are still worth knowing
        mine.current = { ...ahead(), delay: mine.current.delay, len: mine.current.len };
        actors.current = [actor(310), actor(690)];
        cam.current = { k: 0, x: 500 };
        snap.current = null;
      },
      state(s) {
        const paused = Boolean(s.paused);
        snap.current = { s, at: performance.now(), paused };
        const m = mine.current, local = performance.now();
        const answered = (sent: number) => {
          m.delay += (Math.min(400, local - sent) - m.delay) * 0.4;
        };
        /** when the strike under way began on screen, if that was before the server's own start */
        let began = Infinity;
        const own = s.fighters[0];
        if (m.strike?.sent && own.phase === 'windup' && own.phase_ends_at > s.t) {
          if (own.attack_kind === m.strike.kind) {
            answered(m.strike.sent);
            began = m.strike.from;
            actors.current[0].windEnds = own.phase_ends_at;
            actors.current[0].windLen = Math.max(120, own.phase_ends_at - began);
          }
          m.strike = null;
        }
        if (m.guard && own.blocking) { answered(m.guard); m.guard = 0; }
        if (m.jump) {
          if (own.jump_started >= 0) m.jump.real = own.jump_started;
          else if (m.jump.real >= 0) m.jump = null;      // landed
        }
        s.fighters.forEach((f, i) => {
          const a = actors.current[i];
          if (f.phase === 'windup' && f.phase_ends_at !== a.windEnds) {
            a.windEnds = f.phase_ends_at;
            a.windLen = Math.max(120, f.phase_ends_at - s.t);
            a.count++;
            a.move = moveOf(i, f.attack_kind, a.count);
          }
        });
        for (const e of s.events) {
          const who = actors.current[e.who], other = actors.current[1 - e.who];
          if (!who) continue;
          switch (e.kind) {
            case 'skill':
              if (e.who === 0 && m.skill && local - m.skill < 600) m.skill = 0;   // already glowing
              else who.skillAt = e.t;
              if (snap.current!.s.fighters[e.who].phase === 'windup') who.windLen = Math.max(120, who.windEnds - e.t);
              break;
            case 'windup': case 'super_start':
              if (e.who === 0) {
                const kind = e.kind === 'super_start' ? 'super' : e.attack as 'light' | 'heavy';
                if (who.windEnds > e.t) m.len[kind] = who.windEnds - e.t;
              }
              who.windLen = Math.max(120, who.windEnds - (e.who === 0 ? Math.min(e.t, began) : e.t));
              break;
            case 'hit': case 'super_hit':
              who.struckAt = e.t; other.hurtAt = e.t;
              other.hurtPower = e.kind === 'super_hit' ? 1.7 : e.attack === 'heavy' ? 1.25 : e.crit ? 1 : 0.7;
              break;
            case 'blocked': case 'super_blocked':   // who = defender
              other.struckAt = e.t; who.guardAt = e.t;
              break;
            case 'parry': case 'super_parried':
              other.struckAt = e.t; who.parryAt = e.t;
              other.hurtAt = e.t; other.hurtPower = 0.9;
              break;
            case 'whiff':
              who.struckAt = e.t;
              break;
            case 'ko':                              // who = the one who fell
              who.dead = performance.now();
              break;
          }
        }
      },
    }));

    useEffect(() => {
      const canvas = canvasRef.current;
      const g = canvas?.getContext('2d');
      if (!canvas || !g) return;
      const layer = document.createElement('canvas');   // one fighter, for tinting
      const lg = layer.getContext('2d')!;
      const still = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
      let raf = 0, last = performance.now();

      const frame = (time: number) => {
        raf = requestAnimationFrame(frame);
        const dt = Math.min(50, time - last);
        last = time;
        // clientWidth, not client rects: the arena is rotated on some phones
        const W = canvas.clientWidth, H = canvas.clientHeight;
        const dpr = Math.min(2, window.devicePixelRatio || 1);
        if (canvas.width !== Math.round(W * dpr) || canvas.height !== Math.round(H * dpr)) {
          canvas.width = layer.width = Math.round(W * dpr);
          canvas.height = layer.height = Math.round(H * dpr);
        }
        g.setTransform(1, 0, 0, 1, 0, 0);
        g.clearRect(0, 0, canvas.width, canvas.height);
        const cur = snap.current;
        if (!cur || !W || !H) return;
        const now = cur.paused || cur.s.over ? cur.s.t
          : cur.s.t + Math.min(150, time - cur.at);
        // after the bell, animations keep running on the local clock
        const clock = cur.s.over ? cur.s.t + (time - cur.at) : now;

        // a super takes over the camera: in on whoever is winding up, then
        // across to whoever it lands on
        const [A, B] = actors.current;

        // your fighter, a step ahead of the server
        const m = mine.current, own = cur.s.fighters[0];
        const waited = m.delay * 2 + 250;                // no answer by then = refused
        if (cur.s.over) { m.strike = null; m.guard = 0; m.jump = null; }
        if (m.strike) {
          const st = m.strike;
          const stopped = now < own.staggered_until || (st.sent > 0 && time - st.sent > waited);
          if (stopped) { m.undo = { q: m.q, at: time }; m.strike = null; A.windEnds = -1; } else if (!st.sent) {
            // button still down: stay cocked, and turn into a kick when it would be one
            if (st.kind === 'light' && time - st.pressed >= HOLD_MS) { st.kind = 'heavy'; A.move = 'kick'; }
            A.windEnds = now + m.delay + m.len[st.kind];
            A.windLen = A.windEnds - st.from;
          } else A.windEnds = Math.max(A.windEnds, now + 130);   // never strike before the server says so
        }
        if (m.guard && time - m.guard > waited) m.guard = 0;
        if (m.jump && m.jump.real < 0 && time - m.jump.sent > waited) m.jump = null;
        const seen: FighterSnap[] = [
          m.strike ? { ...own, phase: 'windup', attack_kind: m.strike.kind } : own, cur.s.fighters[1]];

        const caster = cur.s.fighters.findIndex((f, i) => {
          const m = actors.current[i];
          return (f.phase === 'windup' && f.attack_kind === 'super')
            || ((m.move === 'super' || m.move === 'summon') && clock >= m.struckAt && clock - m.struckAt < (cur.s.over ? 2600 : 520));
        });
        const zoomed = caster >= 0;
        if (zoomed) {
          const landed = clock >= actors.current[caster].struckAt && cur.s.fighters[caster].phase !== 'windup';
          const look = landed ? actors.current[1 - caster].x : (A.x + B.x) / 2 * 0.5 + actors.current[caster].x * 0.5;
          cam.current.x += (look - cam.current.x) * Math.min(1, dt / 160);
        } else cam.current.x += ((A.x + B.x) / 2 - cam.current.x) * Math.min(1, dt / 120);
        cam.current.k += ((zoomed ? 1 : 0) - cam.current.k) * Math.min(1, dt / 170);
        const push = still ? 0 : cam.current.k;
        const unit = (H * (0.57 + push * 0.11)) / BODY;
        seen.forEach((f, i) => {
          const a = actors.current[i];
          const target = f.x ?? (i ? 690 : 310);
          if (!a.shown) { a.x = target; a.shown = true; }
          const before = a.x;
          a.x += (target - a.x) * (1 - Math.exp(-dt / 55));
          const moved = (a.x - before) * (i ? -1 : 1);
          a.walk += moved / 34;
          a.stride += ((Math.abs(moved) > dt * 0.03 ? 1 : 0) - a.stride) * Math.min(1, dt / 90);
          a.guard += ((f.blocking || clock - a.guardAt < 180 || (i === 0 && m.guard) ? 1 : 0) - a.guard) * Math.min(1, dt / 38);
        });

        // follow the fight when the arena is wider than the screen
        const half = W / unit / 2;
        const wide = half * 2 >= ARENA ? ARENA / 2 : clamp((A.x + B.x) / 2, half, ARENA - half);
        // never so far that either fighter leaves the screen
        const slack = Math.max(0, half - Math.abs(A.x - B.x) / 2 - 150);
        const mid = lerp(wide, clamp(cam.current.x, (A.x + B.x) / 2 - slack, (A.x + B.x) / 2 + slack), push);
        const floor = H * (0.8 + push * 0.05);
        if (cam.current.k > 0.01) {
          g.fillStyle = `rgba(2,3,8,${cam.current.k * 0.72})`;
          g.fillRect(0, 0, canvas.width, canvas.height);
        }
        const sx = (x: number) => W / 2 + (x - mid) * unit;

        // the one attacking is drawn on top
        const front = seen[1].phase === 'windup'
          || (B.struckAt > A.struckAt && seen[0].phase !== 'windup') ? 1 : 0;
        for (const i of [1 - front, front]) {
          const a = actors.current[i], f = seen[i], body = fighters.current[i];
          if (!body) continue;
          const k = (unit * BODY) / body.height;
          const foe = actors.current[1 - i];
          const reach = Math.abs(foe.x - a.x) * unit / k;
          // a jump that began on the tap lasts until the server's own lands
          const j = i === 0 ? m.jump : null;
          const air = j ? clamp((clock - j.from) / (JUMP_MS + (j.real >= 0 ? j.real - j.from : m.delay)))
            : f.jump_started >= 0 ? clamp((clock - f.jump_started) / JUMP_MS) : 0;
          const up = 4 * air * (1 - air);
          const y = floor - up * BODY * 0.27 * unit;
          const won = cur.s.over && cur.s.winner === i;
          const fall = a.dead ? clamp((time - a.dead) / 620) : 0;
          let q = strikeCurve(a, f, clock);
          if (i === 0) {
            if (m.undo && f.phase !== 'windup') {
              const t = (time - m.undo.at) / 140;
              if (t < 1) q = m.undo.q * (1 - ease(clamp(t))); else m.undo = null;
            }
            m.q = q;
          }
          const pose = poseFor(a, f, body, clock, time, reach, up, won, fall, q);

          // ground shadow
          g.setTransform(dpr, 0, 0, dpr, 0, 0);
          g.fillStyle = `rgba(0,0,0,${0.5 - up * 0.25})`;
          g.beginPath();
          g.ellipse(sx(a.x), floor + 3, unit * (70 - up * 22) * (1 + fall * 0.8), unit * 11, 0, 0, 7);
          g.fill();

          const face = i ? -1 : 1;
          // someone knocked out against the edge still lands on screen
          const headX = sx(a.x) - face * BODY * 0.78 * unit;
          const nudge = Math.max(0, i ? headX - (W - 10) : 10 - headX) * face * fall;
          const place = (c: CanvasRenderingContext2D, dx = 0) => {
            c.setTransform(dpr, 0, 0, dpr, 0, 0);
            c.translate(sx(a.x) + dx + nudge, y);
            c.scale(k * face, k);
            if (fall > 0) {
              // topple backwards, bounce once, stay down
              const t = fall < 0.7 ? ease(fall / 0.7) : 1 - Math.sin((fall - 0.7) / 0.3 * Math.PI) * 0.07;
              c.translate(body.height * 0.3 * t, -78 * t);
              c.rotate(-Math.PI / 2 * 0.97 * t);
            }
          };

          lg.setTransform(1, 0, 0, 1, 0, 0);
          lg.clearRect(0, 0, layer.width, layer.height);
          place(lg);
          a.drawn = drawFighter(lg, body, pose, up > 0 || fall > 0);

          // tints: white when struck, dull when out of breath
          const hurt = clamp(1 - (clock - a.hurtAt) / 130) * (a.hurtPower > 0 ? 1 : 0);
          const parry = clamp(1 - (clock - a.parryAt) / 260);
          const tired = now < f.exhausted_until && !cur.s.over;
          lg.setTransform(1, 0, 0, 1, 0, 0);
          lg.globalCompositeOperation = 'source-atop';
          if (tired) { lg.fillStyle = 'rgba(12,14,22,0.45)'; lg.fillRect(0, 0, layer.width, layer.height); }
          if (parry > 0) { lg.fillStyle = `rgba(90,255,170,${parry * 0.6})`; lg.fillRect(0, 0, layer.width, layer.height); }
          const tint = cur.s.over ? undefined
            : f.fx.slow ? 'rgba(120,200,255,0.42)' : f.fx.rage ? 'rgba(255,40,20,0.3)'
            : f.fx.poison ? `rgba(140,240,20,${0.22 + Math.sin(time / 120) * 0.1})`
            : f.fx.hex ? 'rgba(190,80,255,0.3)' : f.fx.armor ? 'rgba(255,180,60,0.25)' : undefined;
          if (tint) { lg.fillStyle = tint; lg.fillRect(0, 0, layer.width, layer.height); }
          if (hurt > 0) { lg.fillStyle = `rgba(255,255,255,${hurt * 0.8})`; lg.fillRect(0, 0, layer.width, layer.height); }
          lg.globalCompositeOperation = 'source-over';

          const charging = f.phase === 'windup' && f.attack_kind === 'super';
          g.setTransform(1, 0, 0, 1, 0, 0);
          const dashing = a.move === 'dash' && (f.phase === 'windup' || clock - a.struckAt < 160);
          if (charging && a.move !== 'summon' || dashing || clock - a.struckAt < 160 && a.move === 'super') {
            // speed ghosts behind a charging super
            for (const n of [3, 2, 1]) {
              g.globalAlpha = 0.13 * (4 - n);
              g.drawImage(layer, -face * n * 24 * unit * dpr, 0);
            }
            g.globalAlpha = 1;
          }
          // a coloured rim keeps the dark armour readable on a dark stage
          g.shadowColor = body.color;
          g.shadowBlur = (charging ? 34 + Math.sin(time / 40) * 10 : 9) * dpr;
          // you can still make out where Nyx is; she just can't be touched
          if (f.fx.shadow) g.globalAlpha = 0.28;
          g.drawImage(layer, 0, 0);
          g.globalAlpha = 1;
          g.shadowBlur = 0;

          place(g);
          aura(g, a, f, body, clock, time);
          if (a.move !== 'cast' && a.move !== 'summon') strikeFx(g, a, body, clock);
          if (a.guard > 0.05) shield(g, a, body, clock, parry);

          const el = anchors.current[i];
          if (el) {
            el.style.left = `${sx(a.x) + face * a.drawn.chest[0] * k}px`;
            el.style.top = `${y + a.drawn.chest[1] * k}px`;
          }
        }

        // anything thrown flies over both fighters
        g.setTransform(dpr, 0, 0, dpr, 0, 0);
        seen.forEach((f, i) => {
          const a = actors.current[i], foe = actors.current[1 - i], body = fighters.current[i];
          if (!body) return;
          if (a.move === 'super' || a.move === 'summon') {
            const left = f.phase === 'windup' ? a.windEnds - clock : a.struckAt - clock;
            // a guard or a parry takes the sting out of the picture too
            const weak = foe.guardAt === a.struckAt || foe.parryAt === a.struckAt;
            superArt(g, body.id, body.color, left, a.windLen, weak,
              { x: sx(a.x), foe: sx(foe.x), floor, unit, W, H, face: i ? -1 : 1, time });
            return;
          }
          if (a.move !== 'cast') return;
          const y = floor - BODY * 0.56 * unit, face = i ? -1 : 1;
          const gun = body.rifle ? 150 : 75;
          projectile(g, body, f.phase === 'windup' ? a.windEnds - clock : a.struckAt - clock,
            [sx(a.x + face * gun), y], [sx(foe.x), y], unit, time);
        });
      };
      raf = requestAnimationFrame(frame);
      return () => cancelAnimationFrame(raf);
    }, [anchors]);

    return <canvas ref={canvasRef} className="pointer-events-none absolute inset-0 h-full w-full" />;
  },
);

// ------------------------------------------------------------------ poses

/** 0 at rest, negative while cocking back, 1 at full stretch. */
function strikeCurve(a: Actor, f: FighterSnap, clock: number): number {
  if (f.phase === 'windup') {
    const p = clamp(1 - (a.windEnds - clock) / a.windLen);
    const snap = 1 - Math.min(0.4, 130 / a.windLen);   // the last ~130ms is the strike
    return p < snap ? -ease(p / snap) : lerp(-1, 1, Math.pow((p - snap) / (1 - snap), 1.6));
  }
  const since = clock - a.struckAt;
  if (since < 0 || since > 380) return 0;
  return since < 110 ? 1 : 1 - ease((since - 110) / 270);
}

function poseFor(
  a: Actor, f: FighterSnap, body: Fighter, clock: number, time: number,
  reach: number, up: number, won: boolean, fall: number, q: number,
): Pose {
  const breath = Math.sin(time / (clock < f.exhausted_until ? 150 : 430) + (a.x > 500 ? 1.7 : 0));
  // guard-up stance; Orion keeps both hands on the rifle
  const near: Limb = body.rifle ? { up: 0, lo: 0, w: 0 } : { up: 68 + breath * 3, lo: -38 + breath * 4, w: 1 };
  const far: Limb = body.rifle ? { up: 0, lo: 0, w: 0 } : { up: 52 - breath * 3, lo: -52 + breath * 4, w: 1 };
  const pose: Pose = {
    lean: 3 + breath * 1.2, head: -2 - breath, dx: 0, dy: 0,
    limbs: {
      near_arm: near, far_arm: far,
      near_leg: { up: 112 + breath, lo: 106 - breath, end: 100, w: 0.55 },
      far_leg: { up: 66 - breath, lo: 92 + breath, end: 62, w: 0.55 },
    },
  };
  const L = pose.limbs;

  // ---- footwork
  const s = a.stride;
  if (s > 0.02 && !up) {
    const c = Math.sin(a.walk), d = Math.cos(a.walk);
    L.near_leg = mix(L.near_leg, { up: 92 - c * 32, lo: 104 - c * 22 + Math.max(0, d) * 34, end: 70, w: 0.95 }, s);
    L.far_leg = mix(L.far_leg, { up: 90 + c * 32, lo: 102 + c * 22 + Math.max(0, -d) * 34, end: 60, w: 0.95 }, s);
    pose.lean += 5 * s;
    if (!body.rifle) { near.up += c * 9 * s; far.up -= c * 9 * s; }
  }

  // ---- jump: tuck, then reach for the floor
  if (up > 0) {
    const tuck = Math.min(1, up * 1.6);
    L.near_leg = mix(L.near_leg, { up: 48, lo: 138, end: 90, w: 1 }, tuck);
    L.far_leg = mix(L.far_leg, { up: 22, lo: 112, end: 60, w: 1 }, tuck);
    pose.lean += 9 * tuck;
  }

  // ---- strikes
  if (q !== 0) {
    const back = Math.max(0, -q), out = Math.max(0, q);
    // stretch until the glove is on the other fighter's chest
    const stretch = (limb: 'near_arm' | 'far_arm' | 'near_leg', extra = 0) => {
      const part = (n: string) => body.rig[`${limb}_${n}`];
      const own = ['up', 'lo', 'end'].reduce((n, p) =>
        n + Math.hypot(part(p).b[0] - part(p).a[0], part(p).b[1] - part(p).a[1]), 0);
      const from = part('up').a[0] - body.root[0];
      // the rifle's own length does most of the reaching
      const gun = body.rifle && limb === 'near_arm' ? RIFLE : 0;
      return clamp(reach - 70 + extra - from - own - 26 - gun, gun ? 10 : 46, 330);
    };
    if (a.move === 'jab' && !body.rifle) {
      L.far_arm = back ? mix(far, { up: 118, lo: -20, w: 1 }, back)
        : mix(far, { up: 2, lo: -3, w: 1, ext: stretch('far_arm') }, out);
      pose.lean += out * 12 - back * 7;
      pose.dx += out * 26 - back * 10;
    } else if (a.move === 'summon') {
      // arms thrown to the sky through the whole call, then brought down
      const shake = back * Math.sin(time / 20) * 4;
      if (!body.rifle) {
        L.near_arm = back ? mix(near, { up: -72 + shake, lo: -84, w: 1 }, back) : mix(near, { up: 8, lo: 4, w: 1 }, out);
        L.far_arm = back ? mix(far, { up: -104 - shake, lo: -92, w: 1 }, back) : mix(far, { up: 18, lo: 8, w: 1 }, out);
      }
      pose.lean += out * 18 - back * 9; pose.head -= back * 16;
      L.near_leg = mix(L.near_leg, { up: 122, lo: 116, end: 98, w: 1 }, Math.abs(q));
      L.far_leg = mix(L.far_leg, { up: 52, lo: 92, end: 60, w: 1 }, Math.abs(q));
    } else if (a.move === 'cast') {
      // thrown, not punched: the arm only goes as far as an arm goes
      if (!body.rifle) {
        L.near_arm = back ? mix(near, { up: 158, lo: 40, w: 1 }, back) : mix(near, { up: -4, lo: -4, w: 1 }, out);
        L.far_arm = mix(far, { up: 30, lo: -20, w: 1 }, out);
      }
      pose.lean += out * (body.rifle ? -8 : 15) - back * 9;
      pose.dx += out * (body.rifle ? -22 : 24) - back * 12;
    } else if (a.move === 'jab' || a.move === 'cross' || a.move === 'dash') {
      const cocked: Limb = { up: 152, lo: body.rifle ? 0 : 24, w: 1 };
      L.near_arm = back ? mix(near, cocked, back * (body.rifle ? 0.5 : 1))
        : mix(near, { up: 3, lo: -2, end: body.rifle ? -14 : -2, w: 1, ext: stretch('near_arm') }, out);
      pose.lean += out * 17 - back * 10;
      pose.dx += out * 34 - back * 14;
    } else if (a.move === 'kick') {
      // chamber the knee, then snap the leg out
      L.near_leg = back ? mix(L.near_leg, { up: 18, lo: 128, end: 60, w: 1 }, back)
        : mix(L.near_leg, { up: -6, lo: -9, end: -58, w: 1, ext: stretch('near_leg') }, out);
      L.far_leg = mix(L.far_leg, { up: 88, lo: 98, end: 60, w: 1 }, Math.max(back, out));
      pose.lean += -out * 24 - back * 8;
      pose.dx += out * 20;
      if (!body.rifle) L.near_arm = mix(near, { up: 128, lo: 78, w: 1 }, Math.max(back, out));
    } else {
      // super: both fists drawn back through the whole wind-up, then released
      const shakeIt = back * Math.sin(time / 18) * 3;
      const fire: Limb = { up: -2, lo: -2, w: 1, ext: stretch('near_arm', 40) };
      L.near_arm = back ? mix(near, { up: 160 + shakeIt, lo: 34, w: body.rifle ? 0.4 : 1 }, back) : mix(near, fire, out);
      if (!body.rifle) {
        L.far_arm = back ? mix(far, { up: 140 + shakeIt, lo: 20, w: 1 }, back)
          : mix(far, { up: 6, lo: 4, w: 1, ext: stretch('far_arm', 40) }, out);
      }
      pose.lean += out * 24 - back * 14;
      pose.dx += out * 50 - back * 18;
      L.near_leg = mix(L.near_leg, { up: 124, lo: 122, end: 96, w: 1 }, Math.abs(q));
      L.far_leg = mix(L.far_leg, { up: 44, lo: 92, end: 60, w: 1 }, Math.abs(q));
    }
  }

  // ---- guard: forearms up in front of the face
  if (a.guard > 0.01) {
    if (!body.rifle) {
      L.near_arm = mix(L.near_arm, { up: 24, lo: -82, w: 1 }, a.guard);
      L.far_arm = mix(L.far_arm, { up: 14, lo: -86, w: 1 }, a.guard);
    }
    pose.lean -= 6 * a.guard;
    pose.dy += 12 * a.guard;
  }

  // ---- taking a hit: snap back, then recover
  const since = clock - a.hurtAt;
  if (since >= 0 && since < 420) {
    const h = a.hurtPower * (since < 60 ? since / 60 : 1 - ease((since - 60) / 360));
    pose.lean -= 26 * h; pose.head -= 20 * h; pose.dx -= 30 * h;
    if (!body.rifle) {
      L.near_arm = mix(L.near_arm, { up: 60, lo: 12, w: 1 }, Math.min(1, h));
      L.far_arm = mix(L.far_arm, { up: 28, lo: -8, w: 1 }, Math.min(1, h));
    }
  }

  // ---- dizzy after being parried, or gasping
  if (clock < f.staggered_until) {
    pose.lean += Math.sin(time / 90) * 9 - 6; pose.head += Math.sin(time / 70) * 12;
    if (!body.rifle) { L.near_arm = mix(L.near_arm, { up: 96, lo: 74, w: 1 }, 0.8); L.far_arm = mix(L.far_arm, { up: 84, lo: 62, w: 1 }, 0.8); }
  } else if (clock < f.exhausted_until) {
    pose.lean += 14; pose.head += 14 + breath * 4; pose.dy += 6 + breath * 3;
    if (!body.rifle) { L.near_arm = mix(L.near_arm, { up: 84, lo: 66, w: 1 }, 0.9); L.far_arm = mix(L.far_arm, { up: 72, lo: 60, w: 1 }, 0.9); }
  }

  if (fall > 0) {
    L.near_arm = mix(L.near_arm, { up: 118, lo: 96, w: body.rifle ? 0.3 : 1 }, fall);
    L.far_arm = mix(L.far_arm, { up: 20, lo: -10, w: body.rifle ? 0 : 1 }, fall);
    L.near_leg = mix(L.near_leg, { up: 100, lo: 128, end: 100, w: 1 }, fall);
    pose.lean *= 1 - fall;
  } else if (won) {
    const cheer = ease(clamp((clock - a.struckAt - 300) / 350));
    if (!body.rifle) L.near_arm = mix(L.near_arm, { up: -62, lo: -84 + breath * 6, w: 1 }, cheer);
    pose.head -= 7 * cheer;
    pose.lean -= 5 * cheer;
  }
  return pose;
}

// ---------------------------------------------------------------- effects

/** A streak behind the fist or foot, and a flash where it lands. */
function strikeFx(g: CanvasRenderingContext2D, a: Actor, body: Fighter, clock: number) {
  const since = clock - a.struckAt;
  if (!a.drawn || since < 0 || since > 170) return;
  const t = since / 170;
  const limb = a.move === 'kick' ? 'near_leg' : a.move === 'jab' && !body.rifle ? 'far_arm' : 'near_arm';
  let [x, y] = a.drawn.hands[limb];
  if (body.rifle && limb === 'near_arm') x += RIFLE;
  const big = a.move === 'super' ? 2.1 : a.move === 'kick' ? 1.35 : 1;
  g.save();
  g.globalCompositeOperation = 'lighter';
  g.globalAlpha = 1 - t;
  const streak = g.createLinearGradient(x - 230 * big, y, x, y);
  streak.addColorStop(0, 'transparent');
  streak.addColorStop(1, body.color);
  g.fillStyle = streak;
  g.beginPath();
  g.moveTo(x, y - 26 * big); g.lineTo(x - 230 * big, y); g.lineTo(x, y + 26 * big);
  g.fill();
  g.translate(x, y);
  g.rotate(a.count);
  g.fillStyle = '#fff';
  g.beginPath();
  for (let n = 0; n < 16; n++) {
    const r = (n % 2 ? 16 : 62 + (n % 3) * 16) * big * (0.5 + t * 0.7);
    g.lineTo(Math.cos((n / 16) * Math.PI * 2) * r, Math.sin((n / 16) * Math.PI * 2) * r);
  }
  g.fill();
  g.restore();
}

/** What a skill looks like on the fighter it's working on. */
function aura(
  g: CanvasRenderingContext2D, a: Actor, f: FighterSnap, body: Fighter, clock: number, time: number,
) {
  if (!a.drawn) return;
  const [x, y] = a.drawn.chest;
  g.save();
  g.globalCompositeOperation = 'lighter';
  const ring = (r: number, width: number, alpha: number, color: string, sides = 0) => {
    g.globalAlpha = alpha; g.strokeStyle = color; g.lineWidth = width;
    g.beginPath();
    if (sides) for (let n = 0; n <= sides; n++) g.lineTo(x + Math.cos(n / sides * 6.283) * r, y + 40 + Math.sin(n / sides * 6.283) * r);
    else g.arc(x, y + 40, r, 0, 7);
    g.stroke();
  };
  // sparks drifting up (healing, rage) or down (poison, frost)
  const motes = (color: string, up: boolean, size: number) => {
    g.fillStyle = color;
    for (let n = 0; n < 12; n++) {
      const t = (time / 900 + n * 0.37) % 1;
      g.globalAlpha = Math.sin(t * Math.PI) * 0.9;
      const px = x + Math.sin(n * 2.4) * 130, py = y + 170 + (up ? -1 : 1) * (t - 0.5) * 420;
      g.fillRect(px - size / 2, py - size / 2, size, size);
    }
  };
  const since = clock - a.skillAt;
  if (since >= 0 && since < 420) ring(60 + since * 0.5, 12 * (1 - since / 420), 1 - since / 420, body.color);
  if (f.fx.armor) { ring(215, 10, 0.75 + Math.sin(time / 90) * 0.2, '#ffa62b', 6); ring(190, 4, 0.5, '#ffd9a0', 6); }
  if (f.fx.riposte) {
    g.globalAlpha = 0.9; g.strokeStyle = '#bfe0ff'; g.lineWidth = 9;
    g.beginPath(); g.moveTo(x + 40, y - 150); g.lineTo(x + 150, y + 190); g.stroke();
    ring(200, 5, 0.6, body.color);
  }
  if (f.fx.heal) { motes('#ffd24a', true, 15); ring(200, 6, 0.4 + Math.sin(time / 160) * 0.2, '#ffd24a'); }
  if (f.fx.rage) motes('#ff5a2e', true, 17);
  if (f.fx.poison) motes('#a3f01c', false, 14);
  if (f.fx.slow) motes('#cfeaff', false, 13);
  if (f.fx.hex) {
    g.strokeStyle = '#c05cff'; g.lineWidth = 8;
    const [hx, hy] = a.drawn.head;
    for (let n = 0; n < 3; n++) {
      g.globalAlpha = 0.9;
      const w = time / 260 + n * 2.09;
      g.beginPath(); g.arc(hx + Math.cos(w) * 95, hy - 40 + Math.sin(w) * 26, 13, 0, 7); g.stroke();
    }
  }
  g.restore();
}

/**
 * A thrown skill, `left` ms before it lands. It arrives exactly when the
 * server judges the hit, so the flight is the moment to block or jump.
 */
function projectile(
  g: CanvasRenderingContext2D, body: Fighter, left: number,
  from: [number, number], to: [number, number], unit: number, time: number,
) {
  const FLIGHT = 230;
  if (left > FLIGHT || left < -320) return;
  const after = clamp(-left / 320), t = clamp(1 - left / FLIGHT);
  const x = lerp(from[0], to[0], t);
  const y = lerp(from[1], to[1], t) - (body.id === 'av_toxin' ? Math.sin(t * Math.PI) * 60 * unit : 0);
  const dir = Math.sign(to[0] - from[0]) || 1;
  g.save();
  g.globalCompositeOperation = 'lighter';
  g.strokeStyle = g.fillStyle = body.color;
  g.shadowColor = body.color; g.shadowBlur = 18;
  const dot = (px: number, py: number, r: number) => { g.beginPath(); g.arc(px, py, Math.max(0, r) * unit, 0, 7); g.fill(); };

  if (body.id === 'av_orion') {
    if (left > 0) dot(from[0], from[1], 16 * t);
    else for (const [w, c] of [[26, body.color], [9, '#fff']] as [number, string][]) {
      g.globalAlpha = 1 - after; g.strokeStyle = c; g.lineWidth = w * unit * (1 - after * 0.7);
      g.beginPath(); g.moveTo(from[0], from[1]); g.lineTo(to[0], to[1]); g.stroke();
    }
  } else if (body.id === 'av_zenith') {
    const r = left > 0 ? 30 + t * 60 : 90 + after * 420;
    g.globalAlpha = left > 0 ? t : 1 - after;
    for (const [n, w] of [[1, 20], [0.82, 7]]) {
      g.lineWidth = w * unit;
      g.beginPath(); g.ellipse(from[0], from[1], r * n * unit, r * n * unit * 0.72, 0, 0, 7); g.stroke();
    }
  } else if (left > 0) {
    if (body.id === 'av_frostblade') {
      for (let n = -1; n < 2; n++) {
        const py = y + n * 26 * unit, px = x - Math.abs(n) * dir * 26 * unit;
        g.beginPath(); g.moveTo(px + dir * 34 * unit, py); g.lineTo(px - dir * 26 * unit, py - 9 * unit);
        g.lineTo(px - dir * 26 * unit, py + 9 * unit); g.fill();
      }
    } else if (body.id === 'av_nexus') {
      // a tether reaching out
      g.lineWidth = 7 * unit; g.beginPath(); g.moveTo(from[0], from[1]);
      for (let n = 1; n <= 12; n++) g.lineTo(lerp(from[0], x, n / 12), from[1] + Math.sin(n * 2 + time / 30) * 13 * unit);
      g.stroke();
    } else {
      dot(x, y, 24);
      for (let n = 0; n < 3; n++) dot(x + Math.cos(time / 45 + n * 2.1) * 32 * unit, y + Math.sin(time / 45 + n * 2.1) * 32 * unit, 8);
      g.fillStyle = '#fff'; dot(x, y, 10);
    }
  } else if (body.id === 'av_nexus') {
    // and what it took, flowing back
    for (let n = 0; n < 9; n++) {
      const p = clamp(after * 1.5 - n * 0.055);
      if (p > 0 && p < 1) dot(lerp(to[0], from[0], p), to[1] + Math.sin(n * 1.9 + p * 6) * 22 * unit, 11);
    }
  } else {
    g.globalAlpha = 1 - after;
    for (let n = 0; n < 11; n++) dot(to[0] + Math.cos(n * 0.57) * after * 130 * unit, to[1] + Math.sin(n * 0.57) * after * 130 * unit, 14 * (1 - after));
  }
  g.restore();
}

function shield(
  g: CanvasRenderingContext2D, a: Actor, body: Fighter, clock: number, parry: number,
) {
  if (!a.drawn) return;
  const hit = clamp(1 - (clock - a.guardAt) / 200);
  const [x, y] = a.drawn.chest;
  g.save();
  g.globalCompositeOperation = 'lighter';
  g.globalAlpha = a.guard * (0.55 + hit * 0.45);
  g.strokeStyle = parry > 0 ? '#5affaa' : body.color;
  for (const [r, w] of [[176, 9], [190, 3]]) {
    g.lineWidth = w + hit * 12;
    g.beginPath();
    g.arc(x - 20, y + 20, r, -1.05, 1.05);
    g.stroke();
  }
  g.restore();
}
