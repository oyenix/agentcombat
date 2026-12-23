'use client';

import { useRef, useState } from 'react';
import { ChevronDown, ChevronUp, Flame, Minus, Plus, Shield, Swords } from 'lucide-react';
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

const SWIPE_PX = 36;

/** The whole arena, under the buttons: swipe up to jump, down for the skill. */
function SwipeArea({ rotated, onJump, onSkill }: { rotated: boolean; onJump: () => void; onSkill: () => void }) {
  const from = useRef(new Map<number, { x: number; y: number }>());
  const end = (e: React.PointerEvent) => { from.current.delete(e.pointerId); };
  return (
    <div data-swipe className="absolute inset-0 z-[19] touch-none" onContextMenu={(e) => e.preventDefault()}
      onPointerDown={(e) => {
        e.currentTarget.setPointerCapture?.(e.pointerId);
        from.current.set(e.pointerId, { x: e.clientX, y: e.clientY });
      }}
      onPointerMove={(e) => {
        const s = from.current.get(e.pointerId);
        if (!s) return;
        const d = toStage(e.clientX - s.x, e.clientY - s.y, rotated);
        if (Math.abs(d.y) < SWIPE_PX || Math.abs(d.y) < Math.abs(d.x)) return;
        end(e); // one move per swipe
        if (d.y < 0) onJump(); else onSkill();
      }}
      onPointerUp={end} onPointerCancel={end} />
  );
}

/** Reminds players of the swipes, and shows when the skill is back. Not a button. */
function SwipeHints({ skillWait, highlight }: { skillWait: number | null; highlight: Highlight }) {
  const chip = (on: boolean) => cn(
    'flex items-center gap-1 rounded-full border border-border bg-background/60 px-2.5 py-1 font-pixel pixel-text text-[8px]',
    on && 'border-warning text-warning');
  return (
    <div className="pointer-events-none absolute inset-x-0 bottom-2 z-20 flex justify-center gap-2 text-muted-foreground">
      <span className={cn(chip(highlight === 'jump'), highlight === 'jump' && 'animate-px-blink')}>
        <ChevronUp className="h-3 w-3" />JUMP
      </span>
      {skillWait !== null && (
        <span className={cn(chip(skillWait === 0), highlight === 'skill' && 'animate-px-blink')}>
          <ChevronDown className="h-3 w-3" />SKILL{skillWait > 0 && ` ${skillWait}`}
        </span>
      )}
    </div>
  );
}

export function FightControls({
  layout, opacity, stage, rotated, superReady, skillWait, highlight,
  onJump, onSkill, onAttackDown, onAttackUp, onSuper, onDefend,
}: {
  layout: ControlLayout; opacity: number; stage: Box; rotated: boolean;
  superReady: boolean; highlight: Highlight;
  /** seconds until the skill is back; null = no skill */
  skillWait: number | null;
  onJump: () => void; onSkill: () => void;
  onAttackDown: () => void; onAttackUp: () => void; onSuper: () => void; onDefend: () => void;
}) {
  const attackLit = highlight === 'atk' || highlight === 'atk-hold' || highlight === 'super';
  const release = (e: React.PointerEvent) => { e.preventDefault(); onAttackUp(); };
  const press = (e: React.PointerEvent<HTMLButtonElement>) => {
    e.preventDefault();
    // keep the release even if the thumb slides off the button
    e.currentTarget.setPointerCapture?.(e.pointerId);
  };
  return (
    <>
      <SwipeArea rotated={rotated} onJump={onJump} onSkill={onSkill} />
      <SwipeHints skillWait={skillWait} highlight={highlight} />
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

const NAMES: Record<ControlId, string> = { atk: 'Attack', def: 'Defend' };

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
      {(['def', 'atk'] as const).map((id) => {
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
            {id === 'atk' ? <AttackFace superReady={false} /> : <DefendFace />}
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
  atk: { ...l.atk, x: 1 - l.atk.x }, def: { ...l.def, x: 1 - l.def.x },
});
