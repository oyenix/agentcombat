'use client';

import { useCallback, useEffect, useState } from 'react';
import { requestSignIn, useWallet } from '@/lib/wallet';
import { api, apiUrl } from '@/lib/api';
import { onchain } from '@/lib/actions';
import { useNetwork } from '@/lib/network';
import { fmtAmount, usdToWei, useTokenUsd, useUsd } from '@/lib/price';
import { AVATARS } from '@/lib/avatars';
import type { Agent } from '@/lib/types';
import { Button } from '@/components/ui/button';
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from '@/components/ui/select';
import { cn } from '@/lib/utils';
import { ShoppingBag, Star, Zap, FlaskConical, Shirt, Loader2, Check } from 'lucide-react';
import { toast } from 'sonner';
import { formatEther } from 'viem';

interface Item {
  id: string; kind: 'skin' | 'boost' | 'power'; name: string; desc: string;
  point_price: number; usd_price: number; token_price_wei: string;
  boost: number[] | null; power: Record<string, number> | null;
  /** avatars only: combat modifiers, rarity tier, and a 0-100 summary */
  combat: Record<string, number> | null;
  tier: string | null;
  rating: number | null;
}

const TIER_STYLE: Record<string, string> = {
  Common: 'border-muted-foreground/40 text-muted-foreground',
  Uncommon: 'border-success/50 text-success',
  Rare: 'border-primary/60 text-primary',
  Epic: 'border-accent/60 text-accent',
  Legendary: 'border-warning/70 text-warning',
};

/**
 * Turn a raw modifier into something a buyer can act on. `power_mult:
 * 1.048` means nothing; "+4.8% hit power" is the whole reason to pay
 * more for this avatar, so it has to be legible at a glance.
 */
function describeMods(combat: Record<string, number>): string[] {
  const pct = (v: number) => `${v >= 0 ? '+' : ''}${(v * 100).toFixed(1)}%`;
  const out: string[] = [];
  const m = combat;
  if (m.power_mult) out.push(`${pct(m.power_mult - 1)} hit power`);
  // lower damage taken is BETTER, so flip the sign for the reader
  if (m.damage_taken_mult) out.push(`${pct(1 - m.damage_taken_mult)} defence`);
  if (m.windup_mult) out.push(`${pct(1 - m.windup_mult)} attack speed`);
  if (m.crit_bonus) out.push(`${pct(m.crit_bonus)} crit chance`);
  if (m.block_bonus) out.push(`${pct(m.block_bonus)} block`);
  if (m.parry_bonus_ms) out.push(`+${m.parry_bonus_ms}ms parry window`);
  if (m.regen_mult) out.push(`${pct(m.regen_mult - 1)} stamina regen`);
  if (m.super_gain_mult) out.push(`${pct(m.super_gain_mult - 1)} super charge`);
  if (m.hp_bonus) out.push(`+${m.hp_bonus} max HP`);
  return out;
}

const fmtTokens = (wei: bigint) => fmtAmount(Number(formatEther(wei)));
interface InvRow { id: number; item_id: string; source: string; consumed: boolean }

const KIND_ICON = { skin: Shirt, boost: FlaskConical, power: Zap } as const;

export function MarketView() {
  const { address, connected, signMessage } = useWallet();
  const { symbol } = useNetwork();
  const [tab, setTab] = useState<'skin' | 'boost' | 'power'>('skin');
  const [catalog, setCatalog] = useState<Item[]>([]);
  const [inv, setInv] = useState<InvRow[]>([]);
  const [points, setPoints] = useState(0);
  const [myAgents, setMyAgents] = useState<Agent[]>([]);
  const [targetAgent, setTargetAgent] = useState('');
  const [busy, setBusy] = useState<string | null>(null);
  // 1,000 points = $1 of the network's token
  const tokenUsd = useTokenUsd();
  const usd = useUsd();
  /** What the Shop contract charges for each item. 0 = no token price set. */
  const [shopPrices, setShopPrices] = useState<Record<string, bigint>>({});

  /** The Shop's own price. Until it's been read, the live rate stands in. */
  const itemWei = useCallback((item: Item): bigint => {
    if (shopPrices[item.id] !== undefined) return shopPrices[item.id];
    if (tokenUsd !== null) return usdToWei(item.point_price / 1000, tokenUsd);
    return BigInt(item.token_price_wei ?? '0');
  }, [shopPrices, tokenUsd]);

  useEffect(() => {
    let live = true;
    catalog.forEach((item) => {
      onchain().shopPrice(item.id)
        .then((price) => { if (live) setShopPrices((cur) => ({ ...cur, [item.id]: price })); })
        .catch(() => {});     // buying reads it again and says what's wrong
    });
    return () => { live = false; };
    // the catalog is refetched often; its items don't change
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [catalog.length]);

  const refresh = useCallback(async () => {
    // `cache: 'no-store'` is load-bearing, not decoration. Without it the
    // browser happily replays the response it already has for these GETs,
    // so the refetch fired right after a redeem/equip returns the
    // PRE-purchase inventory and the card never changes — which is
    // exactly what made a manual page reload look mandatory.
    const cat = await fetch(`${apiUrl()}/market/catalog`, { cache: 'no-store' }).then((r) => r.json());
    setCatalog(Array.isArray(cat) ? cat : cat.items);
    if (!address) return [] as InvRow[];
    const i = await fetch(`${apiUrl()}/market/inventory/${address}`, { cache: 'no-store' })
      .then((r) => r.json());
    setInv(i.items);
    setPoints(i.points);
    setMyAgents(await api.agents(address));
    // Returned so callers can test the FRESH data directly — reading the
    // `inv` state right after setInv would still see the old array.
    return (i.items ?? []) as InvRow[];
  }, [address]);

  useEffect(() => { refresh().catch(() => {}); }, [refresh]);

  /**
   * Poll until the on-chain grant shows up. An on-chain purchase is only
   * credited once the chain listener sees the ItemPurchased event, which
   * depends on block time + its poll interval — a single fixed-delay
   * refetch loses that race often enough that the item silently never
   * appears until the player reloads the page by hand.
   */
  const refreshUntil = useCallback(
    async (done: (items: InvRow[]) => boolean, tries = 12, gapMs = 2500) => {
      for (let i = 0; i < tries; i++) {
        await new Promise((r) => setTimeout(r, gapMs));
        try {
          if (done(await refresh())) return true;
        } catch { /* keep polling */ }
      }
      return false;
    },
    [refresh],
  );

  const owned = (itemId: string) => inv.some((r) => r.item_id === itemId && !r.consumed);
  const unusedBoost = (itemId: string) => inv.find((r) => r.item_id === itemId && !r.consumed);

  /** Agents currently wearing/using this item — drives the EQUIPPED badge. */
  const equippedOn = useCallback(
    (item: Item) =>
      myAgents.filter((a) =>
        item.kind === 'skin' ? a.skin === item.id
          : item.kind === 'power' ? a.power === item.id
            : false),
    [myAgents],
  );
  const isOnTarget = (item: Item) =>
    !!targetAgent && equippedOn(item).some((a) => a.token_id === Number(targetAgent));

  async function redeem(item: Item) {
    setBusy(`redeem-${item.id}`);
    try {
      const signature = await signMessage(`agent-arena:market:redeem:${item.id}`);
      const r = await fetch(`${apiUrl()}/market/redeem`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ wallet: address, item_id: item.id, signature }),
      });
      if (!r.ok) throw new Error((await r.json()).detail);
      // Flip the card to OWNED immediately — the server already accepted
      // it, so waiting on a round-trip just makes the app feel dead.
      setInv((cur) => [
        ...cur,
        { id: -Date.now(), item_id: item.id, source: 'points', consumed: false },
      ]);
      setPoints((p) => Math.max(0, p - item.point_price));
      toast.success(`${item.name} redeemed!`);
      await refresh();   // reconcile with the truth
    } catch (e: any) {
      toast.error(e?.message ?? 'Redeem failed');
      await refresh().catch(() => {});   // roll the optimistic row back
    } finally { setBusy(null); }
  }

  async function buyWithTokens(item: Item) {
    setBusy(`buy-${item.id}`);
    try {
      // The Shop contract's own price is what gets charged.
      const price = await onchain().shopPrice(item.id);
      setShopPrices((cur) => ({ ...cur, [item.id]: price }));
      if (price === BigInt(0)) {
        throw new Error(`Not on sale for ${symbol} yet — redeem with points instead`);
      }
      await onchain().purchase(address, item.id, price);
      toast.success(`${item.name} purchased — crediting from the chain…`);
      // The grant lands when the listener indexes ItemPurchased, so keep
      // checking rather than guessing a single delay.
      setBusy(`granting-${item.id}`);
      const granted = await refreshUntil(
        (items) => items.some((r) => r.item_id === item.id && !r.consumed),
      );
      if (granted) toast.success(`${item.name} is yours — equip it on an agent`);
      else toast.message(`${item.name} is still being credited`, {
        description: 'The purchase went through; it will appear here shortly.',
      });
    } catch (e: any) {
      toast.error(e?.shortMessage ?? e?.message ?? 'Purchase failed');
    } finally { setBusy(null); }
  }

  async function equip(item: Item) {
    if (!targetAgent) return toast.error('Pick an agent first');
    setBusy(`equip-${item.id}`);
    try {
      const signature = await signMessage(`agent-arena:market:equip:${targetAgent}:${item.id}`);
      const r = await fetch(`${apiUrl()}/market/equip`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ wallet: address, token_id: Number(targetAgent), item_id: item.id, signature }),
      });
      if (!r.ok) throw new Error((await r.json()).detail);
      const res = await r.json();
      // One copy = one agent, so the server may have taken this item off
      // another agent. Mirror that locally: clear it everywhere, then set
      // it on the target, so the EQUIPPED badge moves instantly and no
      // stale badge is left behind on the agent it came from.
      const slot = item.kind === 'skin' ? 'skin' : 'power';
      setMyAgents((cur) => cur.map((a) => ({
        ...a,
        [slot]: a.token_id === Number(targetAgent)
          ? item.id
          : a[slot] === item.id ? '' : a[slot],
      })));
      const movedFrom: number[] = res?.moved_from ?? [];
      if (movedFrom.length) {
        toast.success(`${item.name} moved to agent #${targetAgent}`, {
          description: `Taken off ${movedFrom.map((t) => `#${t}`).join(', ')} — one copy can only be worn by one agent.`,
        });
      } else {
        toast.success(`${item.name} equipped on agent #${targetAgent}`);
      }
      await refresh();
    } catch (e: any) {
      toast.error(e?.message ?? 'Equip failed');
      await refresh().catch(() => {});
    } finally { setBusy(null); }
  }

  async function applyBoost(item: Item) {
    if (!targetAgent) return toast.error('Pick an agent first');
    const row = unusedBoost(item.id);
    if (!row) return;
    setBusy(`apply-${item.id}`);
    try {
      const signature = await signMessage(`agent-arena:market:boost:${row.id}:${targetAgent}`);
      const r = await fetch(`${apiUrl()}/market/apply-boost`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ wallet: address, token_id: Number(targetAgent), inventory_id: row.id, signature }),
      });
      if (!r.ok) throw new Error((await r.json()).detail);
      // consumed boosts disappear from the inventory — reflect that now
      setInv((cur) => cur.map((x) => (x.id === row.id ? { ...x, consumed: true } : x)));
      toast.success(`${item.name} applied on-chain to agent #${targetAgent}!`);
      await refresh();
    } catch (e: any) {
      toast.error(e?.message ?? 'Boost failed');
      await refresh().catch(() => {});
    } finally { setBusy(null); }
  }

  if (!connected) {
    return (
      <div className="flex flex-col items-center gap-4 py-24">
        <ShoppingBag className="h-10 w-10 text-muted-foreground" />
        <p className="text-muted-foreground">Connect your wallet to browse the market.</p>
        <Button onClick={requestSignIn} className="font-display tracking-wider">CONNECT WALLET</Button>
      </div>
    );
  }

  return (
    <div className="mx-auto max-w-5xl space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="font-display text-2xl font-bold tracking-wide text-steel sm:text-3xl">MARKET</h1>
          <div className="split-line mt-2 w-32" />
          <p className="mt-2 text-sm text-muted-foreground">
            Pay with points or {symbol} — 1,000 pts = $1 of {symbol}, about the same value either way.{' '}
            {catalog.some((i) => i.kind === 'boost') && 'Boosts write stats on-chain. '}
            Skins and powers equip per agent.
          </p>
          {tokenUsd !== null && (
            <p className="mt-1 text-xs text-muted-foreground">
              Live rate: 1 {symbol} ≈ ${fmtAmount(tokenUsd)} · 1,000 pts ≈ {fmtAmount(1 / tokenUsd)} {symbol}
            </p>
          )}
        </div>
        {/* wraps and goes full-width on a phone instead of overflowing */}
        <div className="flex w-full flex-wrap items-center gap-3 sm:w-auto sm:gap-4">
          <div className="split-ring rounded-lg px-3 py-1.5 font-display text-lg font-bold text-warning sm:text-xl">
            <Star className="mb-0.5 mr-1 inline h-4 w-4" />{points.toLocaleString()} pts
          </div>
          <Select value={targetAgent} onValueChange={setTargetAgent}>
            <SelectTrigger className={cn('w-full min-w-0 flex-1 bg-background/60 sm:w-44 sm:flex-none', !targetAgent && myAgents.length > 0 && 'animate-pulse-glow border-warning/60')}>
              <SelectValue placeholder="Target agent" />
            </SelectTrigger>
            <SelectContent>
              {myAgents.map((a) => (
                <SelectItem key={a.token_id} value={String(a.token_id)}>{a.name} (#{a.token_id})</SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      </div>

      <div className="flex gap-2">
        {/* Boosts aren't sold on Starknet, so only offer tabs with items */}
        {(['skin', 'boost', 'power'] as const).filter(
          (k) => k === 'skin' || catalog.some((i) => i.kind === k),
        ).map((k) => {
          const Icon = KIND_ICON[k];
          return (
            <button key={k} onClick={() => setTab(k)}
              className={cn('flex items-center gap-1.5 rounded-lg border px-4 py-2 font-display text-sm uppercase tracking-wider',
                tab === k ? 'border-primary bg-primary/10 text-primary' : 'border-border text-muted-foreground hover:text-foreground')}>
              <Icon className="h-4 w-4" /> {k === 'skin' ? 'Fighters' : k === 'boost' ? 'Boosts' : 'Powers'}
            </button>
          );
        })}
      </div>

      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
        {catalog.filter((i) => i.kind === tab).map((item) => {
          const has = owned(item.id);
          const boostRow = item.kind === 'boost' ? unusedBoost(item.id) : undefined;
          const equipped = equippedOn(item);
          const onTarget = isOnTarget(item);
          return (
            <div key={item.id} className={cn('rounded-xl border bg-card/50 p-4 transition-colors',
              equipped.length > 0 ? 'border-success/50' : has ? 'border-primary/40' : 'border-border')}>
              {item.kind === 'skin' && AVATARS[item.id] && (
                <div className="relative mb-3 overflow-hidden rounded-lg border border-border/60 bg-black">
                  {/* eslint-disable-next-line @next/next/no-img-element */}
                  <img src={AVATARS[item.id].src} alt={item.name} className="aspect-square w-full object-cover" draggable={false} />
                  <span className="absolute bottom-2 left-2 rounded bg-black/70 px-2 py-0.5 font-display text-[10px] font-bold uppercase tracking-widest"
                    style={{ color: AVATARS[item.id].color }}>
                    {AVATARS[item.id].role}
                  </span>
                </div>
              )}
              <div className="flex items-start gap-3">
                {!(item.kind === 'skin' && AVATARS[item.id]) && (
                  <div className="flex h-16 w-16 items-center justify-center rounded-xl border border-border bg-background/40 text-2xl">
                    {item.kind === 'boost' ? '🧪' : '⚡'}
                  </div>
                )}
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-1.5 font-display font-bold">
                    {item.name}
                    {item.tier && (
                      <span className={cn(
                        'rounded-full border px-1.5 py-0.5 text-[10px] font-bold uppercase tracking-wider',
                        TIER_STYLE[item.tier] ?? 'border-border text-muted-foreground',
                      )}>
                        {item.tier}
                      </span>
                    )}
                    {has && (
                      <span className="flex items-center gap-0.5 rounded-full bg-primary/15 px-1.5 py-0.5 text-[10px] font-bold text-primary">
                        <Check className="h-3 w-3" /> OWNED
                      </span>
                    )}
                    {equipped.length > 0 && (
                      <span className="flex items-center gap-0.5 rounded-full bg-success/15 px-1.5 py-0.5 text-[10px] font-bold text-success">
                        <Check className="h-3 w-3" />
                        EQUIPPED · {equipped.map((a) => `#${a.token_id}`).join(' ')}
                      </span>
                    )}
                    {item.kind !== 'boost' && has && equipped.length > 0 && !onTarget && targetAgent && (
                      <span className="rounded-full border border-warning/50 px-1.5 py-0.5 text-[10px] font-bold text-warning">
                        MOVES ON EQUIP
                      </span>
                    )}
                  </div>
                  <p className="mt-0.5 text-xs text-muted-foreground">{item.desc}</p>
                  <p className="mt-1 text-xs font-semibold">
                    <span className="text-warning">{item.point_price.toLocaleString()} pts</span>
                    {itemWei(item) > BigInt(0) && (
                      <>
                        <span className="mx-1 text-muted-foreground">·</span>
                        <span className="text-primary">{fmtTokens(itemWei(item))} {symbol}</span>
                        <span className="ml-1 text-muted-foreground">{usd(Number(formatEther(itemWei(item))))}</span>
                      </>
                    )}
                  </p>
                </div>
              </div>

              {item.kind === 'skin' && AVATARS[item.id] && (
                <p className="mt-3 text-xs text-muted-foreground">
                  <b className="font-display" style={{ color: AVATARS[item.id].color }}>
                    {AVATARS[item.id].ability.name}
                  </b>{' '}
                  · {AVATARS[item.id].ability.desc}
                  <br />
                  <b className="font-display text-warning">SUPER: {AVATARS[item.id].super.name}</b>{' '}
                  · {AVATARS[item.id].super.desc}
                </p>
              )}

              {/* What the money actually buys in the ring. */}
              {item.kind === 'skin' && item.combat && Object.keys(item.combat).length > 0 && (
                <div className="mt-3 rounded-lg border border-border/60 bg-background/40 p-2.5">
                  <div className="flex items-center justify-between">
                    <span className="font-display text-[10px] tracking-widest text-muted-foreground">
                      COMBAT BONUS
                    </span>
                    {item.rating != null && (
                      <span className="font-display text-[10px] font-bold text-warning">
                        PWR {item.rating}
                      </span>
                    )}
                  </div>
                  {item.rating != null && (
                    <div className="mt-1 h-1.5 overflow-hidden rounded bg-secondary">
                      <div className="h-full bg-gradient-to-r from-primary to-warning"
                        style={{ width: `${item.rating}%` }} />
                    </div>
                  )}
                  <ul className="mt-2 space-y-0.5">
                    {describeMods(item.combat).map((line) => (
                      <li key={line} className={cn(
                        'text-[11px]',
                        line.includes('-') ? 'text-destructive' : 'text-success',
                      )}>
                        {line}
                      </li>
                    ))}
                  </ul>
                </div>
              )}

              {/* Button has `whitespace-nowrap`, and a flex item defaults to
                  min-width:auto — so a long label ("Pick an agent first",
                  "Apply on-chain", a long token price) refuses to shrink and
                  punches out of the card. min-w-0 lets them shrink and
                  truncate instead. */}
              <div className="mt-3 flex flex-wrap gap-2">
                {!has && (
                  <>
                    <Button size="sm" disabled={!!busy || points < item.point_price} onClick={() => redeem(item)} className="min-w-0 flex-1">
                      {busy === `redeem-${item.id}` ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : 'Redeem'}
                    </Button>
                    <Button size="sm" variant="outline" disabled={!!busy || shopPrices[item.id] === BigInt(0)} onClick={() => buyWithTokens(item)} className="min-w-0 flex-1">
                      {busy === `buy-${item.id}`
                        ? <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        : <span className="truncate">{shopPrices[item.id] === BigInt(0) ? 'Points only' : `${fmtTokens(itemWei(item))} ${symbol}`}</span>}
                    </Button>
                  </>
                )}
                {has && item.kind !== 'boost' && (
                  <Button size="sm" variant="outline"
                    disabled={!!busy || !targetAgent || onTarget}
                    onClick={() => equip(item)} className="min-w-0 flex-1"
                    title={!targetAgent ? 'Pick a target agent above first' : undefined}>
                    {busy === `equip-${item.id}`
                      ? <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      : onTarget ? <><Check className="mr-1 h-3.5 w-3.5 shrink-0" /> Equipped</>
                        : <span className="truncate">
                            {targetAgent ? `Equip on #${targetAgent}` : 'Pick an agent first'}
                          </span>}
                  </Button>
                )}
                {boostRow && (
                  <Button size="sm" disabled={!!busy} onClick={() => applyBoost(item)} className="min-w-0 flex-1">
                    {busy === `apply-${item.id}`
                      ? <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      : <span className="truncate">Apply on-chain</span>}
                  </Button>
                )}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}