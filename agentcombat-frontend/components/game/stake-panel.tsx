'use client';

import { Coins, Lock, Trophy } from 'lucide-react';
import { fmtAmount, useUsd } from '@/lib/price';
import { cn } from '@/lib/utils';

const QUICK: Record<string, number[]> = { ETH: [0.001, 0.005, 0.01, 0.05], STRK: [1, 5, 10, 50] };

/** Round down, so MAX never asks for more than the pool can cover. */
const floor4 = (n: number) => Math.floor(n * 1e4) / 1e4;

/** The money part of a solo fight: pick a stake, see the prize. */
export function StakePanel({ symbol, value, onChange, max, open, compact }: {
  symbol: string;
  value: string;
  onChange: (v: string) => void;
  /** most the prize pool can cover; null while it's being checked */
  max: number | null;
  open: boolean;
  compact: boolean;
}) {
  const stake = Number(value) || 0;
  const usd = useUsd();
  const cap = floor4(max ?? 0);
  const amounts = (QUICK[symbol] ?? QUICK.ETH).filter((n) => n < cap);
  const chip = (on: boolean) => cn(
    'h-9 rounded-lg border-2 px-3 font-display text-xs font-bold tabular-nums transition-colors',
    on ? 'border-warning bg-warning text-background' : 'border-warning/40 text-warning hover:bg-warning/20');

  return (
    <section aria-label="Stake on this fight"
      className={cn('relative mt-3 overflow-hidden rounded-2xl border-2 border-warning bg-gradient-to-br from-warning/30 via-warning/10 to-accent/25 text-left shadow-[0_0_36px_hsl(var(--warning)/0.35)]',
        compact ? 'p-3' : 'p-4 sm:p-5')}>
      <Trophy aria-hidden className="pointer-events-none absolute -right-5 -top-5 h-32 w-32 rotate-12 text-warning opacity-20" />

      <div className="relative flex flex-wrap items-end justify-between gap-x-6 gap-y-2">
        <div>
          <h2 className="flex items-center gap-1.5 font-display text-xs font-bold tracking-[0.2em] text-warning">
            <Coins className="h-4 w-4" /> STAKE &amp; WIN
          </h2>
          <p className={cn('mt-1 font-display font-black leading-none text-foreground',
            compact ? 'text-2xl' : 'text-3xl sm:text-4xl')}>
            {stake > 0
              ? <>WIN <span className="text-warning">{fmtAmount(stake * 1.8)} {symbol}</span></>
              : <>WIN <span className="text-warning">1.8×</span> YOUR STAKE</>}
          </p>
          {open && stake > 0 && usd(stake) && (
            <p className="mt-1.5 text-xs tabular-nums text-foreground">
              Stake {usd(stake)} · win {usd(stake * 1.8)}
            </p>
          )}
        </div>
        {open && (
          <label className="flex items-center gap-2 rounded-xl border-2 border-warning/60 bg-background/80 px-3 py-1.5 focus-within:border-warning">
            <span className="text-[11px] text-muted-foreground">Your stake</span>
            <input
              id="stake"
              value={value}
              onChange={(e) => onChange(e.target.value.replace(/[^0-9.]/g, ''))}
              placeholder="0"
              inputMode="decimal"
              className="w-20 bg-transparent text-right font-display text-xl font-bold tabular-nums text-warning outline-none"
            />
            <span className="font-display text-xs font-bold">{symbol}</span>
          </label>
        )}
      </div>

      {open ? (
        <>
          <div className="relative mt-3 flex flex-wrap gap-2">
            <button onClick={() => onChange('')} aria-pressed={stake === 0} className={chip(stake === 0)}>FREE</button>
            {amounts.map((n) => (
              <button key={n} onClick={() => onChange(String(n))} aria-pressed={stake === n} className={chip(stake === n)}>
                {n}
              </button>
            ))}
            {cap > 0 && (
              <button onClick={() => onChange(String(cap))} aria-pressed={stake === cap} className={chip(stake === cap)}>
                MAX {cap}
              </button>
            )}
          </div>
          <p className="relative mt-2 text-xs text-muted-foreground">
            {stake > 0
              ? <>Beat the house and {fmtAmount(stake * 1.8)} {symbol} goes to your wallet. Lose and your stake is gone.</>
              : 'Playing free. Pick an amount to play for real.'}
          </p>
        </>
      ) : (
        <p className="relative mt-2 flex items-center gap-1.5 text-xs text-foreground">
          <Lock className="h-3.5 w-3.5 shrink-0 text-warning" />
          {max === null ? 'Checking the prize pool…' : 'Staking is closed right now. You can still play free.'}
        </p>
      )}
    </section>
  );
}
