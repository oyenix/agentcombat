'use client';

import { useEffect, useRef, useState } from 'react';
import { ChevronDown, ChevronLeft, ChevronRight, ChevronUp, Flame, Minus, Plus, Shield, Sparkles, Swords } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { DEFAULT_LAYOUT, type ControlId, type ControlLayout } from '@/lib/combat-client';
import { cn } from '@/lib/utils';
import type { Highlight } from './tutorial';

interface Box { w: number; h: number }

const EDGE = 8;
const MIN_SIZE = 56;
const MAX_SIZE = 190;

/** Where a control sits, in px. Always fully on the stage, whatever its size. */
function place(c: ControlLayout[ControlId], stage: Box): React.CSSProperties {
  const fit = (at: number, length: number) =>
    Math.max(c.size / 2 + EDGE, Math.min(length - c.size / 2 - EDGE, at * length)) - c.size / 2;
  return { left: fit(c.x, stage.w), top: fit(c.y, stage.h), width: c.size, height: c.size };
}

/** A screen-space offset in the stage's own axes (phones held upright see it rotated 90°). */
const toStage = (dx: number, dy: number, rotated: boolean) => (rotated ? { x: dy, y: -dx } : { x: dx, y: dy });

const LIT = 'outline outline-4 outline-offset-4 outline-warning';
const ROUND = 'absolute z-20 flex touch-none select-none items-center justify-center rounded-full border-[3px] backdrop-blur-sm';
const KEYS = 'hidden text-[9px] opacity-70 [@media(hover:hover)_and_(pointer:fine)]:block';

function AttackFace({ superReady, hold }: { superReady: boolean; hold?: boolean }) {
  return (
    <span className="pointer-events-none flex flex-col items-center gap-0.5">
      {hold && <span className="absolute -top-6 font-pixel pixel-text text-[8px] text-warning">HOLD</span>}
      {superReady ? <Flame className="h-8 w-8 animate-px-blink" /> : <Swords className="h-7 w-7" />}
      <span className="font-pixel pixel-text text-[8px]">{superReady ? 'SUPER' : 'ATK'}</span>
      <span className={KEYS}>{superReady ? 'I' : 'J K'}</span>
    </span>
  );
}

function DefendFace() {
  return (
    <span className="pointer-events-none flex flex-col items-center gap-0.5">
      <Shield className="h-6 w-6" />
      <span className="font-pixel pixel-text text-[8px]">DEF</span>
      <span className={KEYS}>L</span>
    </span>
  );
}

/** The ring's four directions. `skillWait`: null = no skill, 0 = ready, else seconds left. */
function StickFace({ skillWait, highlight }: { skillWait: number | null; highlight?: Highlight }) {
  const on = (h: Highlight) => (highlight === h ? 'text-warning animate-px-blink' : 'opacity-70');
  return (
    <span className="pointer-events-none absolute inset-0">
      <ChevronLeft className={cn('absolute left-1 top-1/2 h-5 w-5 -translate-y-1/2', on('move'))} />
      <ChevronRight className={cn('absolute right-1 top-1/2 h-5 w-5 -translate-y-1/2', on('move'))} />
      <span className={cn('absolute left-1/2 top-0.5 flex -translate-x-1/2 flex-col items-center', on('jump'))}>
        <ChevronUp className="h-4 w-4" />
        <span className="-mt-1 font-pixel pixel-text text-[6px]">JUMP</span>
      </span>
      {skillWait !== null && (
        <span className={cn('absolute bottom-0.5 left-1/2 flex -translate-x-1/2 flex-col items-center',
          skillWait > 0 ? 'opacity-50' : 'text-warning', on('skill'))}>
          {skillWait > 0
            ? <span className="font-pixel pixel-text text-[9px]">{skillWait}</span>
            : <span className="flex items-center font-pixel pixel-text text-[6px]"><Sparkles className="h-3 w-3" />SKILL</span>}
          <ChevronDown className="-mt-0.5 h-4 w-4" />
        </span>
      )}
    </span>
  );
}

/** Round thumb stick: sideways walks, a push up jumps, a pull down uses the skill. */
function Stick({ style, className, rotated, onWalk, onJump, onSkill, children }: {
  style: React.CSSProperties; className?: string; rotated: boolean;
  onWalk: (dir: -1 | 1, down: boolean) => void; onJump: () => void; onSkill: () => void;
  children: React.ReactNode;
}) {
  const [knob, setKnob] = useState({ x: 0, y: 0 });
  const centre = useRef<{ x: number; y: number; r: number } | null>(null);
  const pointer = useRef<number | null>(null);
  const dir = useRef<-1 | 0 | 1>(0);
  /** up/down fire once per push, then wait for the stick to come back */
  const flicked = useRef(false);
  const walk = useRef(onWalk);
  walk.current = onWalk;

  const setDir = (next: -1 | 0 | 1) => {
    const was = dir.current;
    if (next === was) return;
    dir.current = next;
    if (next) walk.current(next, true); // new one first, so turning never sends a stop
    if (was) walk.current(was, false);
  };
  // the fight can end with the thumb still down
  useEffect(() => () => { if (dir.current) walk.current(dir.current, false); }, []);

  const move = (e: React.PointerEvent) => {
    const c = centre.current;
    if (!c || e.pointerId !== pointer.current) return;
    const d = toStage(e.clientX - c.x, e.clientY - c.y, rotated);
    const x = d.x / c.r;
    const y = d.y / c.r;
    const len = Math.max(1, Math.hypot(x, y));
    setKnob({ x: x / len, y: y / len });

    // a wider zone to start walking than to keep walking, so it doesn't stutter
    const need = dir.current ? 0.2 : 0.32;
    const steep = Math.abs(y) > Math.abs(x) * 2.2;
    setDir(Math.abs(x) < need || steep ? 0 : x > 0 ? 1 : -1);

    if (Math.abs(y) < 0.35) flicked.current = false;
    else if (!flicked.current && y < -0.55 && -y > Math.abs(x) * 0.6) { flicked.current = true; onJump(); }
    // stricter than a jump: a thumb drifts down while walking
    else if (!flicked.current && y > 0.65 && y > Math.abs(x) * 1.5) { flicked.current = true; onSkill(); }
  };
  const end = (e: React.PointerEvent) => {
    if (e.pointerId !== pointer.current) return;
    pointer.current = centre.current = null;
    flicked.current = false;
    setKnob({ x: 0, y: 0 });
    setDir(0);
  };

  return (
    <div role="group" aria-label="Move" style={style} className={className}
      onContextMenu={(e) => e.preventDefault()}
      onPointerDown={(e) => {
        e.preventDefault();
        if (pointer.current !== null) return;
        pointer.current = e.pointerId;
        e.currentTarget.setPointerCapture?.(e.pointerId);
        // a circle's centre is the same point however the page is rotated
        const b = e.currentTarget.getBoundingClientRect();
        centre.current = { x: b.left + b.width / 2, y: b.top + b.height / 2, r: b.width / 2 };
        move(e);
      }}
      onPointerMove={move} onPointerUp={end} onPointerCancel={end} onLostPointerCapture={end}>
      {children}
      <span className="pointer-events-none absolute left-1/2 top-1/2 h-[42%] w-[42%] rounded-full border-2 border-primary bg-primary/50 shadow-[0_0_16px_hsl(var(--primary)/0.6)]"
        style={{ transform: `translate(calc(-50% + ${knob.x * 68}%), calc(-50% + ${knob.y * 68}%))` }} />
    </div>
  );
}

export function FightControls({
  layout, opacity, stage, rotated, superReady, skillWait, highlight,
  onWalk, onJump, onSkill, onAttackDown, onAttackUp, onSuper, onDefend,
}: {
  layout: ControlLayout; opacity: number; stage: Box; rotated: boolean;
  superReady: boolean; skillWait: number | null; highlight: Highlight;
  onWalk: (dir: -1 | 1, down: boolean) => void; onJump: () => void; onSkill: () => void;
  onAttackDown: () => void; onAttackUp: () => void; onSuper: () => void; onDefend: () => void;
}) {
  const attackLit = highlight === 'atk' || highlight === 'atk-hold' || highlight === 'super';
  const stickLit = highlight === 'move' || highlight === 'jump' || highlight === 'skill';
  const release = (e: React.PointerEvent) => { e.preventDefault(); onAttackUp(); };
  const press = (e: React.PointerEvent<HTMLButtonElement>) => {
    e.preventDefault();
    // keep the release even if the thumb slides off the button
    e.currentTarget.setPointerCapture?.(e.pointerId);
  };
  return (
    <>
      <Stick rotated={rotated} onWalk={onWalk} onJump={onJump} onSkill={onSkill}
        style={{ ...place(layout.move, stage), opacity }}
        className={cn(ROUND, 'border-primary/70 bg-card/40 text-primary', stickLit && LIT)}>
        <StickFace skillWait={skillWait} highlight={highlight} />
      </Stick>
      <button aria-label="Defend" onContextMenu={(e) => e.preventDefault()}
        onPointerDown={(e) => { press(e); onDefend(); }}
        style={{ ...place(layout.def, stage), opacity }}
        className={cn(ROUND, 'border-primary bg-card/40 text-primary active:scale-95 active:bg-primary/30', highlight === 'def' && LIT)}>
        <DefendFace />
      </button>
      <button aria-label={superReady ? 'Super' : 'Attack'} onContextMenu={(e) => e.preventDefault()}
        onPointerDown={(e) => { press(e); if (superReady) onSuper(); else onAttackDown(); }}
        onPointerUp={release} onPointerCancel={release}
        style={{ ...place(layout.atk, stage), opacity: superReady ? 1 : opacity }}
        className={cn(ROUND, 'active:scale-95', superReady
          ? 'border-warning bg-warning/35 text-warning shadow-[0_0_30px_hsl(var(--warning)/0.7)] active:bg-warning/60'
          : 'border-accent bg-card/40 text-accent active:bg-accent/30', attackLit && LIT)}>
        <AttackFace superReady={superReady} hold={highlight === 'atk-hold'} />
      </button>
    </>
  );
}

/** A - / + setting. Sliders read the thumb along the wrong axis while the page is rotated. */
export function Stepper({ label, value, min, max, step, unit = '', onChange }: {
  label: string; value: number; min: number; max: number; step: number; unit?: string;
  onChange: (v: number) => void;
}) {
  const set = (v: number) => onChange(Math.max(min, Math.min(max, v)));
  const btn = 'flex h-9 w-9 items-center justify-center rounded-lg border border-border bg-secondary/50 active:bg-secondary disabled:opacity-40';
  return (
    <div className="space-y-1.5">
      <span>{label}</span>
      <div className="flex items-center justify-between gap-2">
        <button aria-label={`${label}: less`} className={btn} disabled={value <= min} onClick={() => set(value - step)}>
          <Minus className="h-4 w-4" />
        </button>
        <span className="font-display tabular-nums">{value}{unit}</span>
        <button aria-label={`${label}: more`} className={btn} disabled={value >= max} onClick={() => set(value + step)}>
          <Plus className="h-4 w-4" />
        </button>
      </div>
    </div>
  );
}

const NAMES: Record<ControlId, string> = { move: 'Move stick', atk: 'Attack', def: 'Defend' };

/** Drag the controls anywhere, resize each one, then save. */
export function LayoutEditor({ layout, opacity, stage, rotated, onSave, onClose }: {
  layout: ControlLayout; opacity: number; stage: Box; rotated: boolean;
  onSave: (layout: ControlLayout, opacity: number) => void; onClose: () => void;
}) {
  const [draft, setDraft] = useState(layout);
  const [see, setSee] = useState(opacity);
  const [picked, setPicked] = useState<ControlId>('atk');
  const drag = useRef<{ id: ControlId; pointer: number; px: number; py: number; x: number; y: number } | null>(null);
  const patch = (id: ControlId, p: Partial<ControlLayout[ControlId]>) =>
    setDraft((d) => ({ ...d, [id]: { ...d[id], ...p } }));

  const onMove = (e: React.PointerEvent) => {
    const g = drag.current;
    if (!g || g.pointer !== e.pointerId) return;
    const d = toStage(e.clientX - g.px, e.clientY - g.py, rotated);
    const half = draft[g.id].size / 2 + EDGE;
    const at = (v: number, length: number) => Math.max(half, Math.min(length - half, v)) / length;
    patch(g.id, { x: at(g.x + d.x, stage.w), y: at(g.y + d.y, stage.h) });
  };
  const drop = (e: React.PointerEvent) => { if (drag.current?.pointer === e.pointerId) drag.current = null; };

  return (
    <div className="absolute inset-0 z-[55] touch-none bg-background">
      <div className="px-floor pointer-events-none absolute inset-x-0 bottom-0 h-[38%] opacity-30" />
      {(['move', 'def', 'atk'] as const).map((id) => {
        const spot = place(draft[id], stage);
        return (
          <div key={id} role="button" tabIndex={0} aria-label={`${NAMES[id]}: drag to move`}
            aria-pressed={picked === id}
            onFocus={() => setPicked(id)}
            onPointerDown={(e) => {
              e.preventDefault();
              e.currentTarget.setPointerCapture?.(e.pointerId);
              setPicked(id);
              const half = draft[id].size / 2;
              drag.current = {
                id, pointer: e.pointerId, px: e.clientX, py: e.clientY,
                x: (spot.left as number) + half, y: (spot.top as number) + half,
              };
            }}
            onPointerMove={onMove} onPointerUp={drop} onPointerCancel={drop}
            style={{ ...spot, opacity: see }}
            className={cn(ROUND, 'cursor-grab bg-card/40 active:cursor-grabbing',
              id === 'atk' ? 'border-accent text-accent' : 'border-primary text-primary', picked === id && LIT)}>
            {id === 'atk' ? <AttackFace superReady={false} /> : id === 'def' ? <DefendFace /> : (
              <>
                <StickFace skillWait={0} />
                <span className="pointer-events-none h-[42%] w-[42%] rounded-full border-2 border-primary bg-primary/50" />
              </>
            )}
          </div>
        );
      })}

      <div className="absolute left-1/2 top-3 z-30 w-[min(92%,26rem)] -translate-x-1/2 space-y-2.5 rounded-xl border border-border bg-card/95 p-3">
        <p className="text-center text-xs text-muted-foreground">Drag any button. Tap one to resize it.</p>
        <div className="grid grid-cols-2 gap-4 text-xs">
          <Stepper label={`${NAMES[picked]} size`} value={draft[picked].size} min={MIN_SIZE} max={MAX_SIZE} step={8}
            onChange={(size) => patch(picked, { size })} />
          <Stepper label="Visibility" value={Math.round(see * 100)} min={30} max={100} step={10} unit="%"
            onChange={(v) => setSee(v / 100)} />
        </div>
        <div className="flex flex-wrap justify-center gap-2">
          <Button size="sm" variant="ghost" onClick={onClose}>Cancel</Button>
          <Button size="sm" variant="outline" onClick={() => setDraft(DEFAULT_LAYOUT)}>Reset</Button>
          <Button size="sm" variant="outline" onClick={() => setDraft(mirror(draft))}>Swap sides</Button>
          <Button size="sm" onClick={() => onSave(draft, see)}>Save</Button>
        </div>
      </div>
    </div>
  );
}

const mirror = (l: ControlLayout): ControlLayout => ({
  move: { ...l.move, x: 1 - l.move.x }, atk: { ...l.atk, x: 1 - l.atk.x }, def: { ...l.def, x: 1 - l.def.x },
});
