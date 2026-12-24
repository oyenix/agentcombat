'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import { cn } from '@/lib/utils';
import {
  combatWsUrl, pvpWsUrl, replayWsUrl, loadSettings, saveSettings, sfx, haptic,
  type CombatSettings, type Effect, type OpponentInfo, type RewardInfo, type ServerMsg,
  type StakeInfo, type StateMsg,
} from '@/lib/combat-client';
import { onchain } from '@/lib/actions';
import { useNetwork } from '@/lib/network';
import { FightControls, LayoutEditor, Stepper } from '@/components/game/fight-controls';
import { LearnedBar, TeachToggle, styleLines } from '@/components/game/agent-mind';
import { StakePanel } from '@/components/game/stake-panel';
import { NetworkSwitcher } from '@/components/game/network-switcher';
import { fmtAmount, useUsd } from '@/lib/price';
import { formatEther, parseEther } from 'viem';
import { toast } from 'sonner';
import { PERSONALITY_NAMES, type Agent, type MindInfo, type Rival } from '@/lib/types';
import { useTeaching } from '@/lib/teach';
import { AVATARS, DEFAULT_FIGHTER, TRAINING_OPPONENT } from '@/lib/avatars';
import { api } from '@/lib/api';
import { useWallet } from '@/lib/wallet';
import { Button } from '@/components/ui/button';
import { Switch } from '@/components/ui/switch';
import Link from 'next/link';
import { Settings, X, Swords, Star, ChevronUp, ChevronLeft, Coins, Loader2, Flame, ArrowRight, Brain, Check, Dumbbell, Eye, Move } from 'lucide-react';
import { useLandscapeGameMode } from '@/lib/game-mode';
import { FighterStage, type Act, type FighterStageHandle } from '@/components/game/fighter-stage';
import { PixelFx, type PixelFxHandle } from '@/components/game/pixel-fx';
import { LESSONS, TutorialCoach, type Highlight, type TutorialState } from '@/components/game/tutorial';
import type { FighterSnap } from '@/lib/combat-client';
import { useRouter } from 'next/navigation';

/** Who's on the other side in solo: the house, your own agent, or someone else's. */
type Versus = 'house' | 'own' | 'player';
/** Fights you only watch: your agent against the house, or a league match. */
type Watch = 'house' | { league: number; match: number };

interface FloatingNum { id: number; slot: 0 | 1; text: string; cls: string }

/** Mirrors TUNING["super_windup_ms"] in backend/app/combat/engine.py. */
const SUPER_WINDUP_MS = 900;

/**
 * Centre of `el` in `root`'s LOCAL coordinate space.
 *
 * Deliberately walks offsetParent instead of using getBoundingClientRect:
 * on iOS the whole arena is CSS-rotated 90deg, and client rects are
 * reported in the rotated *screen* frame. Offsets are pure layout values,
 * unaffected by any ancestor transform, so particles land on the sprite
 * in both the rotated and native-landscape cases.
 */
function localCentre(el: HTMLElement | null, root: HTMLElement | null) {
  if (!el || !root) return null;
  let x = 0;
  let y = 0;
  let node: HTMLElement | null = el;
  while (node && node !== root) {
    x += node.offsetLeft;
    y += node.offsetTop;
    node = node.offsetParent as HTMLElement | null;
  }
  if (!node) return null; // el isn't inside root — don't guess
  return { x: x + el.offsetWidth / 2, y: y + el.offsetHeight / 2 };
}

const WIN_REASON_TEXT: Record<string, [string, string]> = {
  ko:       ['KNOCKOUT', 'One fighter hit 0 HP — a KO ends the fight instantly, whatever the score.'],
  score:    ['ON POINTS', 'Time ran out — higher score (damage + defends + parries) takes it.'],
  hp:       ['ON HEALTH', 'Scores were level at the bell — more HP remaining takes it.'],
  tiebreak: ['TIEBREAK', 'Dead even at the bell — decided on speed.'],
};

/** Card art for the VS screen. No skin (or a retired one) = unpainted frame. */
function FighterCard({ skin, flip }: { skin?: string; flip?: boolean }) {
  const def = skin ? AVATARS[skin] : undefined;
  return (
    // eslint-disable-next-line @next/next/no-img-element
    <img src={(def ?? AVATARS[DEFAULT_FIGHTER]).src} alt="" draggable={false}
      className={cn('h-full w-full object-cover', !def && 'grayscale', flip && 'scale-x-[-1]')} />
  );
}

/** Which agent goes in, and as whom. */
function YouCard({ agent, fighter, onNext }: { agent: Agent; fighter: string; onNext?: () => void }) {
  return (
    <div className="flex items-center gap-2.5 rounded-lg border border-primary/40 bg-primary/5 p-2 text-left">
      <span className="h-10 w-10 shrink-0 overflow-hidden rounded"><FighterCard skin={fighter} /></span>
      <span className="min-w-0 flex-1 text-xs">
        <b className="block truncate font-display text-primary">YOU · {agent.name} · L{agent.level}</b>
        <span className="text-muted-foreground">
          {fighter ? `Fighting as ${AVATARS[fighter].name}` : (
            <>Your minted agent.{' '}
              <Link href="/market" className="text-primary underline">Redeem or buy a fighter</Link>{' '}
              for a skill and its own super.</>
          )}
        </span>
      </span>
      {onNext && (
        <button className="shrink-0 text-[11px] text-primary underline" onClick={onNext}>Next agent</button>
      )}
    </div>
  );
}

/** Shown under the bars while they last. 'ambush' is Nyx's stored critical. */
const EFFECTS: Record<Effect, [string, string]> = {
  armor: ['ARMOR', '#ffa62b'], riposte: ['RIPOSTE', '#2f8dff'], poison: ['POISON', '#a3f01c'],
  rage: ['RAGE', '#ff3b2e'], shadow: ['HIDDEN', '#9cf01e'], ambush: ['CRIT READY', '#9cf01e'],
  slow: ['FROZEN', '#7cc8ff'], hex: ['HEXED', '#c05cff'], heal: ['HEALING', '#ffd24a'],
};

/** Pick a fighter. `ids` are the ones on offer, `locked` those that can't be picked now. */
function FighterPicker({ label, ids, value, onChange, locked }: {
  label: string; ids: string[]; value: string; onChange: (id: string) => void; locked?: Set<string>;
}) {
  const def = AVATARS[value];
  return (
    <div>
      <div className="mb-1.5 font-display text-[10px] tracking-widest text-muted-foreground">
        {label}
      </div>
      <div className="grid grid-cols-6 gap-1.5">
        {ids.map((id) => (
          <button key={id} onClick={() => onChange(id)} aria-label={AVATARS[id].name}
            aria-pressed={id === value} disabled={locked?.has(id)}
            className={cn('aspect-square overflow-hidden rounded-lg border-2 disabled:opacity-20',
              id === value ? 'border-primary' : 'border-border opacity-70 hover:opacity-100')}>
            <FighterCard skin={id} />
          </button>
        ))}
      </div>
      {def && ids.includes(value) && (
        <p className="mt-2 text-xs text-muted-foreground">
          <b className="font-display" style={{ color: def.color }}>{def.name} · {def.ability.name}</b>
          <br />{def.ability.desc}
          <br /><b className="font-display text-warning">SUPER · {def.super.name}</b>
          <br />{def.super.desc}
        </p>
      )}
    </div>
  );
}

/**
 * The arena. `tutorial` runs the exact same fight — same server, same
 * engine, same controls — with a weak bot and a coaching overlay driven
 * by the live event stream. Sharing this component is deliberate: a
 * tutorial built on a mock would teach controls that don't exist.
 */
export function CombatView({ tutorial = false, pvp = false }: {
  tutorial?: boolean; pvp?: boolean;
} = {}) {
  const { address, connected } = useWallet();
  const { symbol } = useNetwork();
  const usd = useUsd();
  const [settings, setSettings] = useState<CombatSettings>(loadSettings);
  const [showSettings, setShowSettings] = useState(false);
  /** the screen where players arrange their fight buttons */
  const [editing, setEditing] = useState(false);
  const [phase, setPhase] = useState<'setup' | 'connecting' | 'queue' | 'countdown' | 'fight' | 'result'>('setup');
  // --- PvP ---
  const [opponent, setOpponent] = useState<OpponentInfo | null>(null);
  const [queueInfo, setQueueInfo] = useState<{ waiting: number; code: string | null } | null>(null);
  const [roomCode, setRoomCode] = useState('');
  const [oppLeft, setOppLeft] = useState(false);
  const [countdown, setCountdown] = useState(3);
  const [state, setState] = useState<StateMsg | null>(null);
  const [result, setResult] = useState<{ winner: number; win_reason?: string; log: any; reward?: RewardInfo; stake?: StakeInfo; lesson?: { fights: number; full_at: number } | null } | null>(null);
  const [floats, setFloats] = useState<FloatingNum[]>([]);
  const [shake, setShake] = useState(false);
  /** the super on screen: its name card, or the knockout it just scored */
  const [cine, setCine] = useState<{ slot: 0 | 1; fighter: string; finish: boolean; id: number } | null>(null);
  const cineTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const lastSuper = useRef<[string, string]>(['', '']);
  const [flash, setFlash] = useState<0 | 1 | null>(null);
  const [botPersonality, setBotPersonality] = useState(1);
  const [difficulty, setDifficulty] = useState(55);
  const [myAgents, setMyAgents] = useState<Agent[]>([]);
  const [agentId, setAgentId] = useState<number | null>(null);
  /** picked by hand; until then it's whoever the agent has equipped */
  const [picked, setPicked] = useState<string | null>(null);
  /** solo: who the player wants to face */
  const [foe, setFoe] = useState(Object.keys(AVATARS)[0]);
  /** fighter -> shop price, which is how the server ranks strength */
  const [prices, setPrices] = useState<Record<string, number>>({});
  /** fighters this wallet has bought; null while loading */
  const [owned, setOwned] = useState<string[] | null>(null);
  const [ownedFailed, setOwnedFailed] = useState(false);
  // --- agents that learned from their owners ---
  const { proof } = useTeaching();
  const [versus, setVersus] = useState<Versus>('house');
  const [mind, setMind] = useState<MindInfo | null>(null);
  const [rivals, setRivals] = useState<Rival[] | null>(null);
  const [rivalId, setRivalId] = useState<number | null>(null);
  /** set while the fight on screen is one you watch, not one you play */
  const [watching, setWatching] = useState<Watch | null>(null);
  /** who you're watching on the left */
  const [seat, setSeat] = useState<{ name: string; skin: string } | null>(null);
  /** a league match someone linked here to be shown */
  const [replayOf, setReplayOf] = useState<{ league: number; match: number } | null>(null);
  const [stake, setStake] = useState('');           // in tokens; '' = free play
  const [escrowBotId, setEscrowBotId] = useState<number>(0);
  const [staking, setStaking] = useState(false);
  const [stuckGames, setStuckGames] = useState<{ game_id: number; stake_wei: string }[]>([]);
  const [payout, setPayout] = useState<{ ok: boolean; problems: string[]; max_stake_wei: string } | null>(null);
  const [settleState, setSettleState] = useState<'idle' | 'retrying' | 'paid'>('idle');

  // ---- tutorial (server-driven: the backend owns the clock, so only it
  // can freeze the fight at a teachable moment) ----
  const [tut, setTut] = useState<TutorialState>({
    index: 0, total: LESSONS.length, done: false, id: null, title: null, text: null, highlight: null,
  });
  const [frozen, setFrozen] = useState(false);

  /**
   * Measured from the stage itself, not a media query. In the iOS
   * fallback the page is CSS-rotated, so the viewport still reports
   * portrait while the player is looking at a landscape stage.
   */
  const [stageBox, setStageBox] = useState({ w: 0, h: 0 });
  const shortStage = stageBox.h > 0 && stageBox.h < 520;

  const { rotated, containerStyle, activate } = useLandscapeGameMode(
    editing || !['setup', 'result'].includes(phase),
    editing || phase === 'countdown' || phase === 'fight',
  );
  const wsRef = useRef<WebSocket | null>(null);
  const holdStart = useRef<number>(0);
  /** when your own jump last made its sound, on the tap */
  const jumpHeard = useRef(0);
  const floatId = useRef(0);
  const vol = settings.sfx ? settings.masterVolume : 0;

  // ---- pixelverse fx plumbing
  const stageRef = useRef<HTMLDivElement>(null);
  /** zero-size markers the fighter canvas keeps on each fighter's chest */
  const spriteRefs = useRef<(HTMLDivElement | null)[]>([null, null]);
  const fxRef = useRef<PixelFxHandle>(null);
  const fightRef = useRef<FighterStageHandle>(null);

  /** Spray particles at fighter `slot`'s sprite. */
  const burstAt = useCallback(
    (slot: 0 | 1, kind: Parameters<PixelFxHandle['burst']>[0], power = 1) => {
      const p = localCentre(spriteRefs.current[slot], stageRef.current);
      if (p) fxRef.current?.burst(kind, p.x, p.y, power);
    },
    [],
  );

  /**
   * Impact flash via the Web Animations API rather than a CSS class: hits
   * can land faster than an animation completes, and re-adding a class that
   * is already present does NOT restart it. The fighters' own recoil is
   * drawn by FighterStage.
   */
  const punchImpact = useCallback((heavy: boolean) => {
    if (typeof window === 'undefined') return;
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    // brightness-only flash on the stage — never transform, that would
    // fight the 90deg rotation the arena sits under on iOS
    stageRef.current?.animate(
      [
        { filter: 'brightness(1)' },
        { filter: `brightness(${heavy ? 2.6 : 1.9}) saturate(0.25)` },
        { filter: 'brightness(1)' },
      ],
      { duration: heavy ? 130 : 90, easing: 'steps(2, end)' },
    );
  }, []);

  // fight as one of your minted agents => wins/XP/points are recorded
  useEffect(() => {
    if (!connected || !address) { setMyAgents([]); setAgentId(null); return; }
    let live = true;
    api.agents(address)
      .then((a) => { if (!live) return; setMyAgents(a);
        // keep the one a link asked for, if it's theirs
        if (a.length) setAgentId((id) => (a.some((x) => x.token_id === id) ? id : a[0].token_id)); })
      .catch(() => {});
    api.bots().then((b) => { if (live && b.length) setEscrowBotId(b[0].token_id); }).catch(() => {});
    api.reclaimableSolo(address).then((rows) => { if (live) setStuckGames(rows); }).catch(() => {});
    api.marketCatalog().then((c) => {
      if (live) setPrices(Object.fromEntries(c.items.map((i) => [i.id, i.point_price])));
    }).catch(() => {});
    // can the arena actually pay a winner right now? checked before the
    // player is allowed to risk anything, not after they've won
    api.payoutHealth().then((h) => { if (live) setPayout(h); }).catch(() => {});
    return () => { live = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [connected, address]);

  // Links from the agent page and the league room say what to open.
  useEffect(() => {
    if (tutorial || pvp) return;
    const q = new URLSearchParams(window.location.search);
    const id = (k: string) => (/^\d+$/.test(q.get(k) ?? '') ? Number(q.get(k)) : null);
    const vs = q.get('vs');
    if (vs === 'own' || vs === 'player') setVersus(vs);
    if (id('agent') !== null) setAgentId(id('agent'));
    setRivalId(id('rival'));
    const league = id('league'), match = id('match');
    if (league !== null && match !== null) setReplayOf({ league, match });
  }, [tutorial, pvp]);

  // What the chosen agent has learned so far; again after each fight.
  const inLobby = phase === 'setup';
  useEffect(() => {
    if (tutorial || !inLobby || agentId === null) return;
    let live = true;
    api.mind(agentId).then((m) => { if (live) setMind(m); }).catch(() => { if (live) setMind(null); });
    return () => { live = false; };
  }, [tutorial, inLobby, agentId]);
  useEffect(() => {
    if (versus !== 'player' || !inLobby || !address) return;
    let live = true;
    api.rivals(address).then((r) => {
      if (!live) return;
      setRivals(r);
      setRivalId((id) => (r.some((x) => x.token_id === id) ? id : r[0]?.token_id ?? null));
    }).catch(() => { if (live) setRivals([]); });
    return () => { live = false; };
  }, [versus, inLobby, address]);

  // Fighters this wallet has bought or redeemed. The server checks too.
  const loadOwned = useCallback(() => {
    setOwned(null);
    setOwnedFailed(false);
    if (tutorial || !address) return;
    api.inventory(address)
      .then((r) => {
        const have = new Set(r.items.map((i) => i.item_id));
        setOwned(Object.keys(AVATARS).filter((id) => have.has(id)));
      })
      .catch(() => setOwnedFailed(true));
  }, [tutorial, address]);
  useEffect(loadOwned, [loadOwned]);

  // A stake that didn't settle live is retried by the backend. Poll until
  // it lands so the player sees the payout arrive instead of being left
  // staring at "settling on-chain…" forever.
  useEffect(() => {
    const s = result?.stake;
    if (phase !== 'result' || !s || s.settled || !s.won) { setSettleState('idle'); return; }
    setSettleState('retrying');
    let live = true;
    const id = setInterval(async () => {
      try {
        const rows = await api.awaitingPayout(address ?? '');
        if (!live) return;
        if (rows.length === 0) {   // no longer awaiting => it went through
          setSettleState('paid');
          toast.success(`Payout confirmed on-chain — ${symbol} is in your wallet`);
          clearInterval(id);
        }
      } catch { /* keep trying */ }
    }, 5000);
    return () => { live = false; clearInterval(id); };
  }, [phase, result?.stake, address, symbol]);

  const chosen = myAgents.find((a) => a.token_id === agentId);
  const equipped = chosen?.skin && AVATARS[chosen.skin] ? chosen.skin : '';
  // Until you own a fighter your minted agent fights plain. After that it's the
  // one you pick (multiplayer), have equipped, or else your strongest.
  const strongest = [...owned ?? []].sort((a, b) => (prices[b] ?? 0) - (prices[a] ?? 0))[0];
  const fighter = [pvp && picked, equipped].find((id) => id && owned?.includes(id)) || strongest || '';
  const wantsStake = stake.trim() !== '' && Number(stake) > 0;
  // Money only ever goes on a fight you play yourself against the house.
  const vs: Versus = wantsStake ? 'house' : versus;
  const rival = rivals?.find((r) => r.token_id === rivalId);
  // With a stake on it the house won't send anyone weaker than your fighter.
  const locked = new Set(wantsStake && fighter
    ? Object.keys(AVATARS).filter((id) => (prices[id] ?? 0) < (prices[fighter] ?? 0)) : []);
  const target = locked.has(foe) ? fighter : foe;
  const mySkin = tutorial ? DEFAULT_FIGHTER : seat ? seat.skin : fighter;
  // sparring puts the same agent on both sides
  const sparring = vs === 'own' && !watching && !pvp && !tutorial;
  const myName = sparring ? 'YOU' : seat?.name ?? chosen?.name ?? 'YOU';
  const oppName = opponent?.name ?? 'BOT';
  const oppSkin = tutorial ? TRAINING_OPPONENT : opponent?.skin;

  const update = (patch: Partial<CombatSettings>) =>
    setSettings((s) => { const next = { ...s, ...patch }; saveSettings(next); return next; });

  const addFloat = useCallback((slot: 0 | 1, text: string, cls: string) => {
    const id = ++floatId.current;
    setFloats((f) => [...f, { id, slot, text, cls }]);
    setTimeout(() => setFloats((f) => f.filter((x) => x.id !== id)), 900);
  }, []);

  const handleEvents = useCallback((events: any[], me?: FighterSnap) => {
    for (const e of events) {
      // On hits `who` is the attacker, so the one who REACTS is the other.
      // On blocks and parries `who` is the defender; on a KO, who fell.
      const self = e.who as 0 | 1;
      const victim = (e.who === 0 ? 1 : 0) as 0 | 1;
      switch (e.kind) {
        case 'hit': {
          const heavy = e.attack === 'heavy';
          (heavy ? sfx.heavy : e.crit ? sfx.crit : sfx.hit)(vol);
          if (settings.damageNumbers)
            addFloat(victim, `-${e.dmg}${e.crit ? '!' : ''}`, e.crit ? 'text-warning text-xl' : 'text-destructive text-base');
          burstAt(victim, e.crit ? 'crit' : 'hit', heavy ? 1.6 : 1);
          punchImpact(heavy || !!e.crit);
          if (settings.screenShake) { setShake(true); setTimeout(() => setShake(false), 180); }
          setFlash(victim); setTimeout(() => setFlash(null), 140);
          if (e.who === 1 && settings.haptics) haptic(heavy ? 60 : 30);
          break;
        }
        case 'blocked':
          sfx.block(vol);
          if (settings.damageNumbers) addFloat(self, `BLOCK -${e.dmg}`, 'text-primary text-[10px]');
          burstAt(self, 'block', 1);
          break;
        case 'parry':
          sfx.parry(vol);
          // `who` on a parry is the defender who pulled it off
          addFloat(e.who as 0 | 1, 'PARRY!', 'text-success text-xl');
          burstAt(e.who as 0 | 1, 'parry', 1.2);
          if (e.who === 0 && settings.haptics) haptic([20, 40, 20]);
          break;
        case 'whiff':
          sfx.whiff(vol);
          if (e.jumped) addFloat(victim, 'DODGED!', 'text-success text-base');
          else addFloat(self, 'MISS', 'text-muted-foreground text-[10px]');
          break;
        case 'skill': {
          const def = AVATARS[e.fighter];
          sfx.skill(vol);
          addFloat(self, `${(def?.ability.name ?? 'Skill').toUpperCase()}!`, self === 0 ? 'text-primary text-base' : 'text-accent text-base');
          burstAt(self, 'spawn', 1);
          if (settings.haptics) haptic([15, 20, 30]);
          break;
        }
        case 'jump':
          if (self === 1 || Date.now() - jumpHeard.current > 800) sfx.jump(vol);
          break;
        case 'windup':
          if (e.who === 1) sfx.windup(vol);
          break;
        case 'exhausted':
          sfx.exhausted(vol);
          addFloat(e.who as 0 | 1, 'EXHAUSTED', 'text-accent text-[10px]');
          break;

        // ---- special / super ----
        case 'super_start':
          sfx.windup(vol);
          lastSuper.current[self] = e.fighter ?? '';
          if (AVATARS[e.fighter]) {
            setCine({ slot: self, fighter: e.fighter, finish: false, id: ++floatId.current });
            if (cineTimer.current) clearTimeout(cineTimer.current);
            cineTimer.current = setTimeout(() => setCine(null), 1150);
          } else addFloat(self, 'SUPER!', 'text-warning text-xl');
          burstAt(e.who as 0 | 1, 'spawn', 1.4);
          if (settings.haptics) haptic([30, 30, 30]);
          break;
        case 'super_hit':
          sfx.ko(vol);
          if (settings.damageNumbers) addFloat(victim, `-${e.dmg}!!`, 'text-warning text-2xl');
          burstAt(victim, 'ko', 1);
          punchImpact(true);
          if (settings.screenShake) { setShake(true); setTimeout(() => setShake(false), 320); }
          setFlash(victim); setTimeout(() => setFlash(null), 240);
          if (settings.haptics) haptic([70, 40, 90]);
          break;
        case 'super_blocked':
          sfx.block(vol);
          if (settings.damageNumbers) addFloat(self, `GUARD -${e.dmg}`, 'text-primary text-base');
          burstAt(self, 'block', 2);
          punchImpact(true);
          if (settings.screenShake) { setShake(true); setTimeout(() => setShake(false), 200); }
          break;
        case 'super_parried':
          sfx.parry(vol);
          addFloat(e.who as 0 | 1, 'PERFECT!', 'text-success text-2xl');
          burstAt(e.who as 0 | 1, 'parry', 2);
          if (settings.haptics) haptic([20, 30, 20, 30, 60]);
          break;
        case 'ko':
          sfx.ko(vol);
          burstAt(self, 'ko', 1);
          punchImpact(true);
          // `who` fell; the other one's super did it
          if (e.by === 'super' && AVATARS[lastSuper.current[victim]]) {
            if (cineTimer.current) clearTimeout(cineTimer.current);
            setCine({ slot: victim, fighter: lastSuper.current[victim], finish: true, id: ++floatId.current });
          }
          if (settings.haptics) haptic([80, 60, 120]);
          break;
      }
    }
  }, [vol, settings, addFloat, burstAt, punchImpact]);

  // Let the last blow and the fall play out before the result card covers
  // them. The server closes the socket meanwhile, so onclose checks this.
  const resultTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const cancelResult = useCallback(() => {
    if (resultTimer.current) clearTimeout(resultTimer.current);
    resultTimer.current = null;
  }, []);
  const finish = useCallback((msg: Extract<ServerMsg, { kind: 'result' }>) => {
    cancelResult();
    setResult(msg);
    // a super knockout gets time for its finish
    const last = msg.log?.trace?.at?.(-1);
    resultTimer.current = setTimeout(() => {
      resultTimer.current = null;
      setPhase('result');
    }, last?.kind === 'ko' && last.by === 'super' ? 3200 : 1700);
  }, [cancelResult]);

  /** Enter the live PvP queue (or a private room, if a code is given). */
  const connectPvp = useCallback((code?: string) => {
    if (!address) return toast.error('Connect your wallet to play PvP');
    activate();
    setPhase('connecting');
    setWatching(null);
    setSeat(null);
    setResult(null);
    setState(null);
    setOpponent(null);
    setOppLeft(false);
    fxRef.current?.clear();
    fightRef.current?.reset();
    cancelResult();

    const params: Record<string, string | number> = { wallet: address };
    if (agentId !== null) params.agent_id = agentId;
    params.fighter = fighter;
    if (code) params.room = code;

    const ws = new WebSocket(pvpWsUrl(params));
    wsRef.current = ws;
    ws.onmessage = (ev) => {
      const msg: ServerMsg = JSON.parse(ev.data);
      if (msg.kind === 'countdown') { setPhase('countdown'); setCountdown(msg.n); sfx.count(vol); }
      else if (msg.kind === 'fight') {
        setPhase('fight');
        sfx.fight(vol);
        requestAnimationFrame(() => { burstAt(0, 'spawn'); burstAt(1, 'spawn'); });
      }
      else if (msg.kind === 'state') {
        setState(msg);
        fightRef.current?.state(msg);
        if (msg.events.length) handleEvents(msg.events, msg.fighters[0]);
      }
      else if (msg.kind === 'result') finish(msg);
      else if (msg.kind === 'queued') { setPhase('queue'); setQueueInfo({ waiting: msg.waiting, code: msg.code }); }
      else if (msg.kind === 'matched') {
        setOpponent(msg.opponent);
        setOppLeft(false);
        toast.success(`Matched against ${msg.opponent.name}`);
        if (proof) ws.send(JSON.stringify(proof));
      }
      else if (msg.kind === 'no_match') {
        toast.message('No opponent found', { description: msg.message });
        setPhase('setup');
      }
      else if (msg.kind === 'opponent_left') { setOppLeft(true); toast.warning(msg.message); }
      else if (msg.kind === 'error') { toast.error(msg.message); setPhase('setup'); }
    };
    ws.onerror = () => setPhase('setup');
    ws.onclose = () => {
      if (resultTimer.current) return;
      setPhase((p) => (p === 'result' ? p : 'setup'));
    };
  }, [address, agentId, fighter, vol, handleEvents, activate, burstAt, finish, cancelResult, proof]);

  const leaveQueue = useCallback(() => {
    wsRef.current?.close();
    setPhase('setup');
    setQueueInfo(null);
  }, []);

  const connect = useCallback((gameId?: number, watch?: Watch) => {
    activate();
    setPhase('connecting');
    setWatching(watch ?? null);
    setSeat(watch ? { name: chosen?.name ?? '', skin: fighter } : null);
    setResult(null);
    setState(null);
    setOpponent(null);
    fxRef.current?.clear();
    fightRef.current?.reset();
    cancelResult();
    const params: Record<string, string | number> = { wallet: address };
    if (agentId !== null) params.agent_id = agentId;
    // Training: the server sets up the lesson and records nothing.
    if (tutorial) Object.assign(params, { bot_personality: 0, difficulty: 40, tutorial: 1 });
    else Object.assign(params, { fighter, opponent: target, bot_personality: botPersonality, difficulty });
    if (watch === 'house') params.mode = 'watch';
    else if (!tutorial && gameId === undefined && vs === 'own') params.mode = 'spar';
    else if (!tutorial && gameId === undefined && vs === 'player') {
      Object.assign(params, { mode: 'challenge', rival: rivalId ?? '' });
    }
    if (gameId !== undefined) params.game_id = gameId; // staked: this fight settles it
    const ws = new WebSocket(watch && watch !== 'house'
      ? replayWsUrl(watch.league, watch.match) : combatWsUrl(params));
    wsRef.current = ws;
    if (proof && !tutorial && !watch) ws.onopen = () => ws.send(JSON.stringify(proof));
    ws.onmessage = (ev) => {
      const msg: ServerMsg = JSON.parse(ev.data);
      if (msg.kind === 'countdown') { setPhase('countdown'); setCountdown(msg.n); sfx.count(vol); }
      else if (msg.kind === 'fight') {
        setPhase('fight');
        sfx.fight(vol);
        // sprites materialise into the arena on the bell
        requestAnimationFrame(() => { burstAt(0, 'spawn'); burstAt(1, 'spawn'); });
      }
      else if (msg.kind === 'state') {
        setState(msg);
        fightRef.current?.state(msg);
        if (msg.events.length) handleEvents(msg.events, msg.fighters[0]);
        // the server freezes the fight for coaching prompts
        if (tutorial) setFrozen(Boolean(msg.paused));
      }
      else if (msg.kind === 'error') { toast.error(msg.message); setPhase('setup'); }
      else if (msg.kind === 'result') finish(msg);
      // who the house is sending out
      else if (msg.kind === 'matched') {
        setOpponent(msg.opponent);
        if (msg.name !== undefined) setSeat({ name: msg.name, skin: msg.skin ?? '' });
      }
      else if ((msg as any).kind === 'coach') {
        const c = msg as any;
        setTut({ index: c.index, total: c.total, done: c.done, id: c.id,
                 title: c.title, text: c.text, highlight: c.highlight });
      }
    };
    ws.onerror = () => setPhase('setup');
    ws.onclose = () => { if (!resultTimer.current) setPhase((p) => (p === 'result' ? p : p === 'fight' || p === 'countdown' || p === 'connecting' ? 'setup' : p)); };
  }, [botPersonality, difficulty, vol, handleEvents, activate, address, agentId, fighter, target, burstAt, tutorial, finish, cancelResult, chosen?.name, vs, rivalId, proof]);

  useEffect(() => { if (phase !== 'fight') setCine(null); }, [phase]);
  useEffect(() => () => { if (cineTimer.current) clearTimeout(cineTimer.current); }, []);
  useEffect(() => () => { cancelResult(); wsRef.current?.close(); }, [cancelResult]);

  useEffect(() => {
    const el = stageRef.current;
    if (!el) return;
    const measure = () => setStageBox({ w: el.clientWidth, h: el.clientHeight });
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  // Confetti-equivalent for a win: a fountain of pixels from the bottom
  // corners of the stage as the result card slams in.
  useEffect(() => {
    if (phase !== 'result' || result?.winner !== 0) return;
    const stage = stageRef.current;
    if (!stage) return;
    const { clientWidth: w, clientHeight: h } = stage;
    let n = 0;
    const id = setInterval(() => {
      fxRef.current?.burst('crit', w * (n % 2 === 0 ? 0.18 : 0.82), h * 0.95, 1.2);
      if (++n >= 6) clearInterval(id);
    }, 130);
    return () => clearInterval(id);
  }, [phase, result?.winner]);

  /** Stake tokens on this fight via SoloArena, then fight for it live. */
  const fightStaked = useCallback(async () => {
    if (!address || agentId === null) return;
    let value: bigint;
    try { value = parseEther(stake); } catch { return toast.error('Invalid stake amount'); }
    if (value <= BigInt(0)) return toast.error('Stake must be above 0');
    setStaking(true);
    try {
      const played = await onchain().playSolo(address, agentId, escrowBotId, value);
      if (played === null) throw new Error('Stake confirmed but game id not found in receipt');
      const gameId = Number(played);
      // wait for the backend to index the game before entering the arena
      for (let i = 0; i < 12; i++) {
        try { await api.soloGame(gameId); break; }
        catch { await new Promise((r) => setTimeout(r, 1000)); }
      }
      toast.success(`${stake} ${symbol} staked — win this fight to take 1.8×`);
      connect(gameId);
    } catch (e: any) {
      toast.error(e?.shortMessage ?? e?.message ?? 'Staking failed');
    } finally { setStaking(false); }
  }, [address, agentId, stake, escrowBotId, connect, symbol]);

  const startFight = () => {
    if (wantsStake && payout && !payout.ok) {
      return toast.error(
        payout.problems[0] ?? 'Staking is offline right now — you can still play for free',
      );
    }
    if (wantsStake) {
      // reject a stake the house provably can't cover, rather than
      // letting play() revert StakeTooLarge after a wallet prompt
      const max = payout ? Number(formatEther(BigInt(payout.max_stake_wei))) : Infinity;
      if (Number(stake) > max) {
        return toast.error(`Max stake right now is ${fmtAmount(max)} ${symbol} (prize pool limit)`);
      }
      return fightStaked();
    }
    connect();
  };

  // ------------------------------------------------------------- inputs
  const send = useCallback((msg: object) => {
    const ws = wsRef.current;
    if (ws?.readyState === WebSocket.OPEN) ws.send(JSON.stringify(msg));
  }, []);
  const buzz = (p: number | number[]) => { if (settings.haptics) haptic(p); };
  // Each tap moves your fighter at once; the server's answer follows.
  const act = (kind: Act) => fightRef.current?.act(kind) ?? false;
  const attack = (heavy: boolean) => {
    send({ type: 'attack', heavy });
    if (act(heavy ? 'heavy' : 'light')) sfx.whiff(vol * 0.4);
  };
  const attackDown = () => { holdStart.current = Date.now(); fightRef.current?.press(); };
  const attackUp = () => {
    if (!holdStart.current) return;
    const heavy = Date.now() - holdStart.current >= 350;
    holdStart.current = 0;
    attack(heavy);
    buzz(10);
  };
  const defend = () => { send({ type: 'defend' }); act('defend'); buzz(10); };
  // server re-checks the meter; this is just the request
  const unleashSuper = () => { send({ type: 'super' }); act('super'); buzz([15, 25, 40]); };
  const skill = () => { send({ type: 'skill' }); act('skill'); buzz([10, 15, 20]); };
  const jump = () => { send({ type: 'jump' }); if (act('jump')) { sfx.jump(vol); jumpHeard.current = Date.now(); } buzz(8); };

  // Keyboard. Handlers live in a ref so the listeners bind once per fight.
  const keys = useRef<Record<string, () => void>>({});
  keys.current = {
    KeyW: jump, ArrowUp: jump, Space: jump,
    KeyJ: () => attack(false),
    KeyK: () => attack(true),
    KeyL: defend, KeyS: defend, ArrowDown: defend,
    KeyI: unleashSuper,
    KeyU: skill,
  };
  useEffect(() => {
    if (phase !== 'fight' || watching) return;
    const down = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      const act = keys.current[e.code];
      if (!act) return;
      e.preventDefault();
      if (!e.repeat) act();
    };
    window.addEventListener('keydown', down);
    return () => window.removeEventListener('keydown', down);
  }, [phase, watching]);

  const router = useRouter();
  const me = state?.fighters[0];
  const bot = state?.fighters[1];
  // which control the current lesson wants the player to press
  const highlight: Highlight =
    tutorial && !tut.done && phase === 'fight' ? tut.highlight : null;
  const now = state?.t ?? 0;
  const reason = result?.win_reason ? WIN_REASON_TEXT[result.win_reason] : undefined;
  const iWon = result?.winner === 0;

  // ------------------------------------------------------------- render
  return (
    // Outer shell owns ONLY position + the iOS 90deg rotation. Nothing
    // here may animate `transform`, or it would cancel that rotation.
    <div className="z-50 select-none overflow-hidden"
      style={{ ...containerStyle, touchAction: 'none' }}>
      {/* Inner stage owns the look and every screen-level effect. */}
      <div
        ref={stageRef}
        className={cn(
          'crt relative h-full w-full overflow-hidden bg-stage',
          shake && 'animate-[pxshake_0.18s_steps(3,end)]',
        )}
      >
        <style>{`@keyframes pxshake{25%{transform:translate(-6px,2px)}50%{transform:translate(5px,-3px)}75%{transform:translate(-3px,1px)}}`}</style>

      {/* ---------------- pixel arena backdrop, back to front ---------- */}
      {/* deep parallax starfield */}
      <div className="px-stars pointer-events-none absolute inset-0 opacity-50" />
      {/* scrolling perspective floor */}
      <div className="px-floor pointer-events-none absolute inset-x-0 bottom-0 h-[38%] opacity-45" />
      {/* horizon glow + the old hex texture, dimmed to sit under the pixels */}
      <div className="pointer-events-none absolute inset-x-0 bottom-0 h-1/3 bg-hexes opacity-20" />
      <div className="pointer-events-none absolute inset-x-[8%] bottom-[26%] split-line opacity-60" />
      {/* limited-palette dither veil over the whole scene */}
      <div className="px-dither pointer-events-none absolute inset-0 opacity-60" />
      {/* rolling CRT band */}
      <div className="crt-roll" />

      {/* particle layer — above the stage, below the HUD and controls */}
      <div className="pointer-events-none absolute inset-0 z-[15]">
        <PixelFx ref={fxRef} />
      </div>

      {/* HUD: life + stamina, blue vs orange */}
      {state && (
        <div className="absolute inset-x-0 top-0 z-20 flex items-start gap-3 p-3">
          {[{ f: me!, right: false }, { f: bot!, right: true }].map(({ f, right }, i) => {
            const pct = (f.hp / f.max_hp) * 100;
            const critical = pct <= 25;
            return (
              <div key={i} className={cn('flex-1 space-y-1.5', right && 'text-right')}>
                <div className={cn('flex items-baseline gap-2 font-pixel pixel-text text-[8px] sm:text-[10px]', right && 'flex-row-reverse')}>
                  <span className={i === 0 ? 'text-primary' : 'text-accent'}>
                    {(i === 0 ? myName : oppName).toUpperCase().slice(0, 10)}
                  </span>
                  <span className={cn('tabular-nums', critical ? 'animate-px-blink text-destructive' : 'text-muted-foreground')}>
                    {f.hp}/{f.max_hp}
                  </span>
                </div>
                {/* health: hard-edged, segmented, steps between values */}
                <div
                  className={cn('pixel-bar h-3 overflow-hidden bg-black/70', right && 'scale-x-[-1]')}
                  style={{ ['--px-edge' as any]: 'hsl(var(--border))', boxShadow: 'inset 0 0 0 2px hsl(var(--border))' }}
                >
                  <div
                    className={cn(
                      'pixel-bar-fill h-full',
                      critical ? 'bg-destructive' : i === 0 ? 'bg-primary' : 'bg-accent',
                    )}
                    style={{ width: `${pct}%` }}
                  />
                </div>
                {/* stamina: thinner, same treatment */}
                <div className={cn('pixel-bar h-1.5 overflow-hidden bg-black/60', right && 'scale-x-[-1]')}>
                  <div
                    className={cn('pixel-bar-fill h-full', now < f.exhausted_until ? 'bg-destructive' : 'bg-warning/90')}
                    style={{ width: `${f.stamina}%` }}
                  />
                </div>
                {/* SUPER meter — flashes when the special is available */}
                <div className={cn('pixel-bar h-2 overflow-hidden bg-black/70', right && 'scale-x-[-1]')}
                  style={f.super_ready ? { boxShadow: 'inset 0 0 0 2px hsl(var(--warning))' } : undefined}>
                  <div
                    className={cn(
                      'pixel-bar-fill h-full',
                      f.super_ready
                        ? 'animate-px-blink bg-warning'
                        : 'bg-gradient-to-r from-primary/70 to-warning/80',
                    )}
                    style={{ width: `${f.super_meter}%` }}
                  />
                </div>
                <div className={cn('flex h-4 gap-1', right && 'flex-row-reverse')}>
                  {(Object.keys(f.fx) as Effect[]).map((k) => EFFECTS[k] && (
                    <span key={k} className="bg-black/70 px-1 font-pixel text-[7px] leading-4"
                      style={{ color: EFFECTS[k][1] }}>
                      {EFFECTS[k][0]}
                    </span>
                  ))}
                </div>
              </div>
            );
          })}
        </div>
      )}
      {phase === 'fight' && state && (() => {
        const secs = Math.max(0, Math.ceil((90000 - now) / 1000));
        return (
          <div className={cn(
            'absolute left-1/2 top-2 z-20 -translate-x-1/2 font-pixel pixel-text text-sm tabular-nums',
            secs <= 10 ? 'animate-px-blink text-destructive' : 'text-foreground',
          )}>
            {String(secs).padStart(2, '0')}
          </div>
        );
      })()}

      {/* fighters: drawn on one canvas, which also moves the two markers
          that damage numbers, shockwaves and the wind-up bar hang from */}
      <div className={cn('pointer-events-none absolute inset-0 z-10', (!state || phase === 'setup') && 'hidden')}>
        <FighterStage ref={fightRef} skins={[mySkin, oppSkin]} anchors={spriteRefs} />
        {state && ([0, 1] as const).map((slot) => {
          const f = state.fighters[slot];
          const winding = f.phase === 'windup';
          // Must match the real wind-up length per attack kind, or the
          // telegraph lies: a super winds up for 900ms, so measuring it
          // against 500 leaves the bar empty for the first 400ms —
          // exactly the window the defender needs to see it coming.
          const windMs = f.attack_kind === 'super' ? SUPER_WINDUP_MS
            : f.attack_kind === 'skill' ? 420 : 500;
          const windPct = winding ? Math.min(1, Math.max(0, 1 - (f.phase_ends_at - now) / windMs)) : 0;
          const top = -stageBox.h * 0.17;   // from the chest to just over the head
          return (
            <div key={slot} ref={(el) => { spriteRefs.current[slot] = el; }} className="absolute h-0 w-0">
              {floats.filter((x) => x.slot === slot).map((x) => (
                <span key={x.id} className="absolute left-0 w-0" style={{ top: top / 2 }}>
                  <span className={cn('absolute left-0 whitespace-nowrap animate-px-float-up font-pixel pixel-text', x.cls)}>
                    {x.text}
                  </span>
                </span>
              ))}
              {flash === slot && (
                <span className={cn(
                  'absolute -left-12 -top-12 h-24 w-24 animate-px-shock border-solid',
                  slot === 0 ? 'border-primary' : 'border-accent',
                )} />
              )}
              {winding && (
                <div className="absolute -left-12 w-24" style={{ top }}>
                  <div className="pixel-bar h-1.5 overflow-hidden bg-black/70">
                    <div
                      className={cn('pixel-bar-fill h-full',
                        f.attack_kind === 'super' ? 'animate-px-blink bg-warning'
                          : f.attack_kind === 'heavy' ? 'bg-warning'
                            : f.attack_kind === 'skill' ? 'bg-accent' : 'bg-foreground/80')}
                      style={{ width: `${windPct * 100}%` }}
                    />
                  </div>
                  {f.attack_kind === 'super' && (
                    <span className="mt-1 block animate-px-blink text-center font-pixel pixel-text text-[8px] text-warning">
                      SUPER
                    </span>
                  )}
                </div>
              )}
            </div>
          );
        })}
      </div>

      {/* a super's name card: slides in on its owner's side */}
      {cine && !cine.finish && (() => {
        const def = AVATARS[cine.fighter], right = cine.slot === 1;
        return (
          <div key={cine.id} className={cn(
            'pointer-events-none absolute top-[23%] z-20 flex h-16 w-[44%] items-center gap-3 overflow-hidden bg-black/80 sm:h-20',
            right ? 'right-0 flex-row-reverse animate-slide-in-r text-right' : 'left-0 animate-slide-in-l')}
            style={{ borderTop: `3px solid ${def.color}`, borderBottom: `3px solid ${def.color}` }}>
            <span className="h-full w-16 shrink-0 sm:w-20"><FighterCard skin={cine.fighter} flip={right} /></span>
            <span className="min-w-0">
              <span className="block font-display text-[10px] tracking-widest text-muted-foreground">
                {def.name.toUpperCase()}
              </span>
              <span className="block font-pixel pixel-text text-xs leading-relaxed sm:text-base" style={{ color: def.color }}>
                {def.super.name.toUpperCase()}
              </span>
            </span>
          </div>
        );
      })()}
      {cine?.finish && (() => {
        const def = AVATARS[cine.fighter];
        return (
          <div key={cine.id} className="pointer-events-none absolute inset-x-0 top-[16%] z-20 flex flex-col items-center gap-3 text-center">
            <span className="animate-px-slam font-pixel pixel-text text-2xl sm:text-5xl" style={{ color: def.color }}>
              {def.super.name.toUpperCase()}
            </span>
            <span className="font-pixel pixel-text text-xs tracking-widest text-foreground sm:text-lg">
              {def.name.toUpperCase()} FINISHES IT
            </span>
          </div>
        );
      })()}

      {/* countdown: split VS screen */}
      {phase === 'countdown' && (
        <div className="absolute inset-0 z-30 bg-vs-split">
          <div className="px-dither pointer-events-none absolute inset-0 opacity-70" />
          <div className="absolute inset-0 flex items-center justify-around px-[10%]">
            <div className="pixel-frame animate-slide-in-l h-44 w-44 overflow-hidden bg-primary/15 p-1.5 sm:h-64 sm:w-64"
              style={{ ['--px-edge' as any]: 'hsl(var(--primary))' }}>
              <FighterCard skin={mySkin} />
            </div>
            <div className="pixel-frame animate-slide-in-r h-44 w-44 overflow-hidden bg-accent/15 p-1.5 sm:h-64 sm:w-64"
              style={{ ['--px-edge' as any]: 'hsl(var(--accent))' }}>
              <FighterCard skin={oppSkin} flip />
            </div>
          </div>
          {(pvp || watching || vs !== 'house') && opponent && (
            <div className="absolute inset-x-0 top-6 flex items-center justify-around px-[10%] font-pixel pixel-text text-[10px]">
              <span className="text-primary">{myName.toUpperCase().slice(0, 12)}</span>
              <span className="text-accent">{opponent.name.toUpperCase().slice(0, 12)}</span>
            </div>
          )}
          <div className="absolute inset-0 flex flex-col items-center justify-center">
            <span key={countdown} className="animate-px-slam font-pixel pixel-text text-6xl text-foreground sm:text-7xl">
              {countdown}
            </span>
            <span className="mt-4 font-pixel pixel-text animate-px-blink text-[10px] tracking-widest text-warning">
              GET READY
            </span>
          </div>
        </div>
      )}

      {/* setup: pick your fighter, then FIGHT */}
      {phase === 'setup' && (
        // Landscape on a phone leaves ~330px of height. The old layout was
        // one tall centred column with `justify-center` — which not only
        // overflowed, it made the top of the content UNREACHABLE, because a
        // centred flex child that overflows its scroll container clips
        // above the scroll origin. Hence: scroll on the outer box, `my-auto`
        // on the inner one (centres when it fits, scrolls cleanly when it
        // doesn't), and a two-column split once the stage is short.
        <div className="absolute inset-0 z-30 overflow-y-auto overscroll-contain bg-background/92 backdrop-blur-sm">
          <div className="flex min-h-full flex-col items-center px-4 py-4">
            {/* no site header on this screen, so the lobby carries the way out */}
            <div className="mb-3 flex w-full items-center gap-2 pr-14">
              <Link href="/dashboard" className="flex h-9 items-center gap-1 rounded-lg border border-border px-2.5 text-xs font-semibold text-muted-foreground hover:text-foreground">
                <ChevronLeft className="h-4 w-4" /> Menu
              </Link>
              <NetworkSwitcher />
            </div>
            <div className={cn('my-auto w-full text-center', shortStage ? 'max-w-4xl' : 'max-w-md')}>

              <h1 className={cn('font-pixel pixel-text leading-relaxed',
                shortStage ? 'text-base' : 'text-xl sm:text-3xl')}>
                {pvp ? (
                  <>
                    <span className="text-primary text-glow">VERSUS</span>{' '}
                    <span className="text-accent text-glow-accent">LIVE</span>
                  </>
                ) : tutorial ? (
                  <span className="text-primary text-glow">TRAINING</span>
                ) : (
                  <>
                    <span className="text-primary text-glow">äGENT</span>{' '}
                    <span className="text-accent text-glow-accent">çOMBAT</span>
                  </>
                )}
              </h1>
              <div className="split-line mx-auto mt-2 w-40" />

              {pvp ? (
                // ------------------------------------------- live PvP
                <>
                  <p className={cn('mx-auto mt-3 max-w-lg text-muted-foreground',
                    shortStage ? 'text-xs' : 'text-sm')}>
                    Real-time against another player — same engine, same controls, no AI.
                    Your fighter against theirs. The winner takes more points and XP.
                  </p>

                  {connected && myAgents.length > 0 && (
                    <div className="mx-auto mt-4 max-w-md text-left">
                      <div className="mb-1.5 font-display text-[10px] tracking-widest text-muted-foreground">
                        FIGHT AS
                      </div>
                      <div className="flex flex-wrap gap-1.5">
                        {myAgents.map((a) => (
                          <button key={a.token_id} onClick={() => setAgentId(a.token_id)}
                            className={cn('flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-xs',
                              agentId === a.token_id ? 'border-primary bg-primary/10 text-primary' : 'border-border text-muted-foreground')}>
                            {a.skin && AVATARS[a.skin] && (
                              // eslint-disable-next-line @next/next/no-img-element
                              <img src={AVATARS[a.skin].src} alt="" className="h-4 w-4 rounded" draggable={false} />
                            )}
                            {a.name}
                          </button>
                        ))}
                      </div>
                    </div>
                  )}
                  {connected && (
                    <div className="mx-auto mt-4 max-w-md text-left">
                      {owned && owned.length > 0 ? (
                        <FighterPicker label="YOUR FIGHTER" ids={owned} value={fighter} onChange={setPicked} />
                      ) : ownedFailed ? (
                        <p className="text-xs text-warning">
                          Couldn&apos;t load your fighters.{' '}
                          <button onClick={loadOwned} className="underline">Try again</button>
                        </p>
                      ) : owned ? (
                        <p className="rounded-lg border border-warning/50 bg-warning/10 p-3 text-xs">
                          Multiplayer needs a fighter you&apos;ve redeemed or bought.{' '}
                          <Link href="/market" className="text-primary underline">Get one</Link>.
                        </p>
                      ) : (
                        <p className="text-xs text-muted-foreground">Loading your fighters…</p>
                      )}
                    </div>
                  )}
                  {chosen && <TeachToggle name={chosen.name} className="mx-auto mt-4 max-w-md" />}
                  {!connected && (
                    <p className="mt-3 text-xs text-warning">
                      Connect your wallet to play against other people.
                    </p>
                  )}

                  <div className="mx-auto mt-5 flex max-w-md flex-col gap-3">
                    <Button size={shortStage ? 'default' : 'lg'} disabled={!chosen || !fighter}
                      onClick={() => connectPvp()}
                      className="animate-pulse-glow font-display tracking-widest">
                      <Swords className="mr-2 h-5 w-5" /> FIND OPPONENT
                    </Button>

                    <div className="flex items-center gap-2">
                      <input
                        value={roomCode}
                        onChange={(e) => setRoomCode(e.target.value.replace(/[^a-zA-Z0-9-]/g, ''))}
                        placeholder="room code"
                        maxLength={24}
                        className="min-w-0 flex-1 rounded-lg border border-border bg-input px-2.5 py-2 text-sm outline-none focus:border-primary"
                      />
                      <Button variant="outline" disabled={!chosen || !fighter || !roomCode.trim()}
                        onClick={() => connectPvp(roomCode.trim().toLowerCase())}
                        className="shrink-0 font-display">
                        PLAY A FRIEND
                      </Button>
                    </div>
                    <p className="text-[11px] text-muted-foreground">
                      Both of you enter the same code to fight each other directly.
                    </p>
                  </div>
                </>
              ) : tutorial ? (
                // ---------------------------------------------- training
                <>
                  <p className={cn('mx-auto mt-3 max-w-lg text-muted-foreground',
                    shortStage ? 'text-xs' : 'text-sm')}>
                    A real fight against a weak sparring bot. You&apos;ll be told exactly
                    which button to press and when — each step only completes once you
                    actually pull the move off. Nothing here affects your record.
                  </p>

                  <div className={cn('mx-auto mt-4 grid gap-2 text-left',
                    shortStage ? 'max-w-3xl grid-cols-2 sm:grid-cols-3' : 'max-w-md grid-cols-1')}>
                    {LESSONS.map((l, i) => {
                      const Icon = l.icon;
                      const passed = i < tut.index || tut.done;
                      return (
                        <div key={l.id}
                          className={cn('flex items-center gap-2 rounded-lg border px-2.5 py-1.5',
                            passed ? 'border-success/50 bg-success/10 text-success'
                              : 'border-border text-muted-foreground')}>
                          {passed ? <Check className="h-3.5 w-3.5 shrink-0" />
                            : <Icon className="h-3.5 w-3.5 shrink-0" />}
                          <span className="truncate text-xs font-semibold">{l.title}</span>
                        </div>
                      );
                    })}
                  </div>

                  <div className="mt-5 flex flex-wrap items-center justify-center gap-3">
                    <Button size={shortStage ? 'default' : 'lg'} disabled={!chosen} onClick={() => { setTut({ index: 0, total: LESSONS.length, done: false, id: null, title: null, text: null, highlight: null }); connect(); }}
                      className="animate-pulse-glow font-display tracking-widest">
                      <Dumbbell className="mr-2 h-5 w-5" />
                      {tut.index > 0 || tut.done ? 'TRAIN AGAIN' : 'START TRAINING'}
                    </Button>
                    <Button variant="outline" size={shortStage ? 'default' : 'lg'}
                      onClick={() => router.push('/combat')} className="font-display">
                      SKIP TO COMBAT
                    </Button>
                  </div>
                </>
              ) : replayOf ? (
                // ------------------------------------------ a league match
                <>
                  <p className="mt-4 text-sm text-muted-foreground">
                    League #{replayOf.league}, match {replayOf.match + 1}. You&apos;ll see it
                    exactly as the two agents fought it.
                  </p>
                  <div className="mt-5 flex flex-wrap justify-center gap-3">
                    <Button size="lg" className="font-display tracking-widest"
                      onClick={() => connect(undefined, replayOf)}>
                      <Eye className="mr-2 h-5 w-5" /> WATCH THE MATCH
                    </Button>
                    <Button size="lg" variant="outline" className="font-display" asChild>
                      <Link href={`/leagues/${replayOf.league}`}>BACK TO THE LEAGUE</Link>
                    </Button>
                  </div>
                </>
              ) : (
                // ------------------------------------------------ ranked
                <>
                  <StakePanel symbol={symbol} value={stake} onChange={setStake}
                    max={payout ? Number(formatEther(BigInt(payout.max_stake_wei))) : null}
                    open={!!payout?.ok} compact={shortStage} />

                  <p className={cn('mx-auto mt-3 max-w-lg text-muted-foreground',
                    shortStage ? 'text-xs' : 'text-sm')}>
                    Tap to punch, hold to kick, swipe up to jump over punches. Defend right
                    before impact for a{' '}
                    <span className="text-success">PARRY</span>. Landing hits charges your{' '}
                    <span className="text-warning">SUPER</span>.
                  </p>
                  {!shortStage && (
                    <p className="mx-auto mt-2 max-w-md text-xs text-muted-foreground">
                      Choose who to fight. Your own agent goes in for you.
                    </p>
                  )}
                  <Link href="/training"
                    className="mt-2 inline-flex items-center gap-1 text-xs text-primary underline-offset-2 hover:underline">
                    New here? Learn the controls <ArrowRight className="h-3 w-3" />
                  </Link>

                  {/* two columns once the stage is short, one when tall */}
                  <div className={cn('mt-4 grid gap-4 text-left',
                    shortStage ? 'grid-cols-2' : 'grid-cols-1')}>

                    {/* ---- column A: who you fight ---- */}
                    <div className="space-y-3">
                      <div className="grid grid-cols-3 gap-1.5" role="group" aria-label="Who to fight">
                        {([['house', 'The house'], ['own', 'My agent'], ['player', 'Other agents']] as const).map(([id, label]) => (
                          <button key={id} onClick={() => setVersus(id)} aria-pressed={vs === id}
                            disabled={wantsStake && id !== 'house'}
                            className={cn('h-10 rounded-lg border text-xs font-semibold disabled:opacity-40',
                              vs === id ? 'border-accent bg-accent/10 text-accent' : 'border-border text-muted-foreground')}>
                            {label}
                          </button>
                        ))}
                      </div>
                      {wantsStake && versus !== 'house' && (
                        <p className="text-[11px] text-muted-foreground">
                          Stakes are only for fights against the house.
                        </p>
                      )}
                      {vs === 'own' && chosen && (
                        <div className="space-y-3 rounded-lg border border-border p-3 text-xs">
                          {mind?.trained ? (
                            <>
                              <p>Fight <b>{chosen.name}</b> as it has learned from you, or let it take on the house.</p>
                              <LearnedBar fights={mind.fights} fullAt={mind.full_at} />
                              <ul className="space-y-1 text-muted-foreground">
                                {styleLines(mind).map(([k, v]) => <li key={k}><b>{k}:</b> {v}</li>)}
                              </ul>
                            </>
                          ) : (
                            <p>
                              {chosen.name} hasn&apos;t learned anything yet. Turn learning on, then play a
                              fight against the house.
                            </p>
                          )}
                        </div>
                      )}
                      {vs === 'player' && (
                        <div className="space-y-1.5">
                          {rivals === null && <p className="text-xs text-muted-foreground">Looking for trained agents…</p>}
                          {rivals?.length === 0 && (
                            <p className="rounded-lg border border-border p-3 text-xs text-muted-foreground">
                              No other player has a trained agent yet. Once they do, you can fight it here,
                              even when they&apos;re offline.
                            </p>
                          )}
                          {owned && !fighter && (
                            <p className="rounded-lg border border-warning/50 bg-warning/10 p-3 text-xs">
                              Challenging other players needs a fighter you&apos;ve redeemed or bought.{' '}
                              <Link href="/market" className="text-primary underline">Get one</Link>.
                            </p>
                          )}
                          <div className="max-h-64 space-y-1.5 overflow-y-auto">
                            {rivals?.map((r) => (
                              <button key={r.token_id} onClick={() => setRivalId(r.token_id)}
                                aria-pressed={r.token_id === rivalId}
                                className={cn('flex w-full items-center gap-2.5 rounded-lg border p-2 text-left text-xs',
                                  r.token_id === rivalId ? 'border-accent bg-accent/10' : 'border-border')}>
                                <span className="h-9 w-9 shrink-0 overflow-hidden rounded"><FighterCard skin={r.skin} /></span>
                                <span className="min-w-0 flex-1">
                                  <b className="block truncate font-display">{r.name} · L{r.level}</b>
                                  <span className="text-muted-foreground">
                                    Learned from {r.fights} fight{r.fights === 1 ? '' : 's'}
                                    {r.held + r.fell > 0 && ` · won ${r.held} of ${r.held + r.fell} challenges`}
                                  </span>
                                </span>
                              </button>
                            ))}
                          </div>
                        </div>
                      )}
                      {vs === 'house' && <FighterPicker label="CHOOSE YOUR OPPONENT" ids={Object.keys(AVATARS)}
                        value={target} onChange={setFoe} locked={locked} />}
                      {locked.size > 0 && (
                        <p className="text-[11px] text-muted-foreground">
                          With a stake you can only face fighters at least as strong as yours.
                        </p>
                      )}

                      {stuckGames.length > 0 && (
                        <Link href="/rewards"
                          className="flex items-center justify-between gap-2 rounded-lg border border-warning/50 bg-warning/10 px-3 py-2">
                          <span className="text-[11px] font-semibold text-warning">
                            {stuckGames.length} stake{stuckGames.length > 1 ? 's' : ''} to recover
                          </span>
                          <ArrowRight className="h-3.5 w-3.5 shrink-0 text-warning" />
                        </Link>
                      )}
                    </div>

                    {/* ---- column B: your agent, the matchup, the wager ---- */}
                    <div className="space-y-3">
                      {chosen && (
                        <YouCard agent={chosen} fighter={fighter} onNext={myAgents.length > 1
                          ? () => setAgentId(
                            myAgents[(myAgents.indexOf(chosen) + 1) % myAgents.length].token_id)
                          : undefined} />
                      )}
                      {chosen && <TeachToggle name={chosen.name} />}
                      {vs !== 'house' ? null : wantsStake ? (
                        <p className="rounded-lg border border-warning/50 bg-warning/10 p-2.5 text-xs">
                          <b className="text-warning">Even match.</b> With a stake on the fight, the
                          house copies your agent&apos;s level and stats and picks its own style.
                          Difficulty only applies to free fights.
                        </p>
                      ) : (
                        <>
                      <div>
                        <div className="mb-1.5 font-display text-[10px] tracking-widest text-muted-foreground">
                          OPPONENT STYLE
                        </div>
                        <div className="flex flex-wrap gap-1.5">
                          {[0, 1, 2].map((p) => (
                            <button key={p} onClick={() => setBotPersonality(p)}
                              className={cn('rounded-lg border px-2.5 py-1 text-xs',
                                botPersonality === p ? 'border-accent bg-accent/10 text-accent' : 'border-border text-muted-foreground')}>
                              {PERSONALITY_NAMES[p as 0 | 1 | 2]}
                            </button>
                          ))}
                        </div>
                      </div>

                      <div className="text-xs">
                        <Stepper label="Difficulty" value={difficulty} min={40} max={90} step={5} onChange={setDifficulty} />
                      </div>
                        </>
                      )}

                    </div>
                  </div>

                  {/* Never let someone stake into an arena that can't pay them. */}
                  {connected && payout && !payout.ok && (
                    <div className="mt-3 rounded-lg border border-destructive/50 bg-destructive/10 p-2.5 text-left">
                      <p className="font-display text-[11px] font-bold text-destructive">
                        STAKING IS OFFLINE — free play only
                      </p>
                      <ul className="mt-1 list-inside list-disc text-[11px] text-muted-foreground">
                        {payout.problems.map((p) => <li key={p}>{p}</li>)}
                      </ul>
                    </div>
                  )}

                  <div className="mt-4 flex flex-wrap items-center justify-center gap-3">
                    <Button size={shortStage ? 'default' : 'lg'} onClick={startFight}
                      disabled={staking || !chosen || (!owned && !ownedFailed)
                        || (vs === 'own' && !mind?.trained) || (vs === 'player' && (!rival || !fighter))}
                      className="animate-pulse-glow font-display tracking-widest">
                      {staking
                        ? <><Loader2 className="mr-2 h-5 w-5 animate-spin" /> STAKING…</>
                        : <><Swords className="mr-2 h-5 w-5" /> {wantsStake ? `FIGHT FOR ${fmtAmount(Number(stake) * 1.8)} ${symbol}` : vs === 'own' ? 'SPAR' : vs === 'player' ? 'CHALLENGE' : 'FIGHT FREE'}</>}
                    </Button>
                    {vs === 'own' && mind?.trained && (
                      <Button variant="outline" size={shortStage ? 'default' : 'lg'} className="font-display"
                        onClick={() => connect(undefined, 'house')}>
                        <Eye className="mr-2 h-4 w-4" /> WATCH IT FIGHT
                      </Button>
                    )}
                    <Button variant="outline" size={shortStage ? 'default' : 'lg'}
                      onClick={() => setShowSettings(true)} className="font-display">
                      <Settings className="mr-2 h-4 w-4" /> SETTINGS
                    </Button>
                  </div>
                </>
              )}
            </div>
          </div>
        </div>
      )}

      {phase === 'connecting' && (
        <div className="absolute inset-0 z-30 flex items-center justify-center text-muted-foreground">Entering the arena…</div>
      )}

      {/* waiting for a live opponent */}
      {phase === 'queue' && (
        <div className="absolute inset-0 z-30 flex flex-col items-center justify-center gap-4 bg-background/95 p-6 text-center">
          <Loader2 className="h-8 w-8 animate-spin text-primary" />
          <h2 className="font-pixel pixel-text text-sm text-primary">
            {queueInfo?.code ? 'WAITING FOR YOUR FRIEND' : 'FINDING AN OPPONENT'}
          </h2>
          {queueInfo?.code ? (
            <p className="max-w-sm text-xs text-muted-foreground">
              Share this room code — whoever joins with it fights you:
              <span className="mt-2 block font-display text-lg tracking-[0.3em] text-warning">
                {queueInfo.code.toUpperCase()}
              </span>
            </p>
          ) : (
            <p className="max-w-sm text-xs text-muted-foreground">
              {queueInfo && queueInfo.waiting > 0
                ? `${queueInfo.waiting} other player${queueInfo.waiting > 1 ? 's' : ''} searching.`
                : 'You are first in the queue.'}{' '}
              You&apos;ll be matched with the next player who joins. This times out after
              90 seconds.
            </p>
          )}
          <Button variant="outline" onClick={leaveQueue} className="font-display tracking-widest">
            CANCEL
          </Button>
        </div>
      )}

      {/* opponent rage-quit: their agent is on AI now */}
      {oppLeft && (phase === 'fight' || phase === 'countdown') && (
        <div className="pointer-events-none absolute inset-x-0 top-24 z-30 flex justify-center">
          <span className="rounded-lg border border-warning/60 bg-background/90 px-3 py-1.5 font-display text-[10px] tracking-widest text-warning">
            OPPONENT LEFT — THEIR AGENT TOOK OVER
          </span>
        </div>
      )}

      {/* result: outcome + WHY + what you earned */}
      {phase === 'result' && result && (
        <div className="absolute inset-0 z-30 flex flex-col items-center justify-center gap-4 bg-background/95 p-6 text-center">
          <div className="px-dither pointer-events-none absolute inset-0 opacity-50" />
          <h2 className={cn('animate-px-slam font-pixel pixel-text text-2xl leading-relaxed sm:text-4xl',
            iWon ? 'text-primary text-glow' : 'text-accent text-glow-accent')}>
            {watching ? `${(iWon ? myName : oppName).toUpperCase().slice(0, 12)} WINS` : iWon ? 'VICTORY' : 'DEFEATED'}
          </h2>
          {reason && (
            <div className="max-w-sm">
              <div className="font-pixel pixel-text text-[10px] text-warning">{reason[0]}</div>
              <p className="mt-2 text-xs text-muted-foreground">{reason[1]}</p>
            </div>
          )}
          {result.log?.fighters && (
            <div className="grid grid-cols-2 gap-x-10 gap-y-1 text-sm">
              {result.log.fighters.map((f: any, i: number) => (
                <div key={i} className="space-y-0.5">
                  <div className={cn('font-display font-bold', i === 0 ? 'text-primary' : 'text-accent')}>
                    {i === 0 ? (watching ? myName.toUpperCase().slice(0, 12) : 'YOU') : oppName.toUpperCase().slice(0, 12)} · {f.score} pts
                  </div>
                  <div className="text-muted-foreground">
                    {f.hits} hits · {f.defends} defends · {f.parries} parries
                    {f.supers > 0 && <> · <span className="text-warning">{f.supers} super</span></>}
                  </div>
                </div>
              ))}
            </div>
          )}
          {result.reward && (
            <div className="split-ring flex items-center gap-4 rounded-xl px-5 py-2.5 text-sm">
              <span className="flex items-center gap-1.5 font-display font-bold text-warning">
                <Star className="h-4 w-4" /> +{result.reward.points} pts
              </span>
              <span className="text-muted-foreground">balance {result.reward.total_points}</span>
              {result.reward.leveled_up && (
                <span className="flex items-center gap-1 font-display font-bold text-success">
                  <ChevronUp className="h-4 w-4" /> LEVEL UP
                </span>
              )}
            </div>
          )}
          {result.stake && (() => {
            const st = result.stake;
            const amount = fmtAmount(Number(formatEther(BigInt(st.payout_wei))));
            const staked = fmtAmount(Number(formatEther(BigInt(st.stake_wei))));
            // A win is only "paid" once the chain says so. Claiming
            // otherwise is what made this feel broken: VICTORY on screen,
            // nothing in the wallet, and no hint anything went wrong.
            const worth = usd(Number(formatEther(BigInt(st.won ? st.payout_wei : st.stake_wei))));
            const paid = st.won && (st.settled || settleState === 'paid');
            const stuck = st.won && !st.settled && settleState !== 'paid';
            return (
              <div className={cn('max-w-md rounded-xl border px-5 py-3 text-sm',
                paid ? 'border-success/50 bg-success/10 text-success'
                  : stuck ? 'border-warning/50 bg-warning/10 text-warning'
                    : 'border-destructive/50 bg-destructive/10 text-destructive')}>
                <div className="font-display font-bold">
                  {paid && `+${amount} ${symbol} paid out (1.8× stake)`}
                  {stuck && (
                    <span className="flex items-center justify-center gap-2">
                      <Loader2 className="h-4 w-4 animate-spin" />
                      Payout of {amount} {symbol} is still confirming
                    </span>
                  )}
                  {!st.won && `Stake lost (${staked} ${symbol})`}
                </div>
                {worth && <p className="mt-0.5 text-center text-xs tabular-nums text-foreground">{worth}</p>}
                {stuck && (
                  <p className="mt-1.5 font-body text-xs font-normal text-muted-foreground">
                    You won — the payout transaction hasn&apos;t landed yet and is being
                    retried automatically. Your {staked} {symbol} stake is still safely in
                    escrow; if this never completes you can reclaim it from the setup
                    screen after 1 hour.
                  </p>
                )}
              </div>
            );
          })()}
          {result.lesson && (
            <p className="flex items-center gap-2 text-sm">
              <Brain className="h-4 w-4 text-primary" />
              {chosen?.name} learned from this fight{' '}
              {result.lesson.fights < result.lesson.full_at
                ? `(${result.lesson.fights} of ${result.lesson.full_at})` : `(${result.lesson.fights} so far)`}
            </p>
          )}
          {result.lesson === null && (
            <p className="text-xs text-muted-foreground">
              Too little happened in this fight for {chosen?.name} to learn from.
            </p>
          )}
          {sparring && (
            <p className="text-xs text-muted-foreground">Sparring is practice: no points, and it doesn&apos;t count on your record.</p>
          )}
          {!result.reward && !watching && !sparring && (
            <p className="text-xs text-muted-foreground">Connect your wallet before fighting to earn points and record wins.</p>
          )}
          {pvp ? (
            <>
              <Button size="lg" onClick={() => connectPvp()} className="font-display tracking-widest">
                FIND ANOTHER OPPONENT
              </Button>
              <Button variant="ghost" onClick={() => setPhase('setup')}>Back to lobby</Button>
            </>
          ) : tutorial ? (
            <>
              {/* Lesson progress survives the bell — a KO mid-curriculum
                  shouldn't cost the player everything they've learned. */}
              <Button size="lg" onClick={() => connect()} className="font-display tracking-widest">
                {tut.done ? 'FIGHT AGAIN' : 'CONTINUE TRAINING'}
              </Button>
              <Button variant="ghost" onClick={() => router.push('/combat')}>
                Go to ranked combat
              </Button>
            </>
          ) : watching ? (
            <>
              <Button size="lg" onClick={() => connect(undefined, watching)} className="font-display tracking-widest">
                WATCH {watching === 'house' ? 'ANOTHER FIGHT' : 'AGAIN'}
              </Button>
              <Button variant="ghost" onClick={() => (watching === 'house'
                ? setPhase('setup') : router.push(`/leagues/${watching.league}`))}>
                {watching === 'house' ? 'Back to lobby' : 'Back to the league'}
              </Button>
            </>
          ) : (
            <>
              <Button size="lg" onClick={() => connect()} className="font-display tracking-widest">
                REMATCH{result.stake ? ' · FREE' : ''}
              </Button>
              <Button variant="ghost" onClick={() => setPhase('setup')}>Change opponent</Button>
            </>
          )}
        </div>
      )}

      {/* controls: a thumb for each button; swipes jump and use the skill */}
      {watching && (phase === 'fight' || phase === 'countdown') && (
        <div className="absolute inset-x-0 bottom-4 z-40 flex justify-center">
          <Button variant="outline" size="sm" className="bg-background/80 font-display"
            onClick={() => { wsRef.current?.close(); setPhase('setup'); }}>
            <Eye className="mr-2 h-4 w-4" /> STOP WATCHING
          </Button>
        </div>
      )}
      {phase === 'fight' && !state?.over && !watching && (
        <FightControls
          layout={settings.layout} opacity={settings.buttonOpacity} stage={stageBox} rotated={rotated}
          // a lesson that asks for a normal attack must be able to get one
          superReady={!!me?.super_ready && highlight !== 'atk' && highlight !== 'atk-hold'} highlight={highlight}
          skillWait={me && me.skill_ready_at !== null
            ? Math.max(0, Math.ceil((me.skill_ready_at - now) / 1000)) : null}
          onJump={jump} onSkill={skill}
          onAttackDown={attackDown} onAttackUp={attackUp} onSuper={unleashSuper} onDefend={defend}
        />
      )}
      {editing && (
        <LayoutEditor
          layout={settings.layout} opacity={settings.buttonOpacity} stage={stageBox} rotated={rotated}
          onClose={() => setEditing(false)}
          onSave={(layout, buttonOpacity) => {
            update({ layout, buttonOpacity });
            setEditing(false);
            toast.success('Buttons saved');
          }}
        />
      )}

      {/* coaching overlay — only during training, only while fighting */}
      {tutorial && (phase === 'fight' || tut.done) && (
        <TutorialCoach
          state={tut}
          paused={frozen}
          onFinish={() => { wsRef.current?.close(); router.push('/combat'); }}
        />
      )}

      {/* Settings gear — hidden during the fight itself. It sat over the
          arena at all times, which both cluttered the screen and put a
          tappable control right where a thumb reaches during combat.
          Reachable from the lobby and the result screen instead. */}
      {phase !== 'fight' && phase !== 'countdown' && (
        <button onClick={() => setShowSettings(true)}
          className="absolute right-3 top-16 z-40 rounded-full border border-border bg-card/70 p-2 text-muted-foreground hover:text-foreground">
          <Settings className="h-4 w-4" />
        </button>
      )}
      {showSettings && (
        <div className="absolute inset-y-0 right-0 z-50 w-80 space-y-5 overflow-y-auto border-l border-border bg-card/95 p-5 backdrop-blur">
          <div className="flex items-center justify-between">
            <h3 className="font-display text-lg font-bold text-steel">SETTINGS</h3>
            <button aria-label="Close settings" onClick={() => setShowSettings(false)}><X className="h-5 w-5" /></button>
          </div>
          <Button className="w-full font-display" onClick={() => { setShowSettings(false); activate(); setEditing(true); }}>
            <Move className="mr-2 h-4 w-4" /> ARRANGE BUTTONS
          </Button>
          {[
            ['Sound effects', settings.sfx, (v: boolean) => update({ sfx: v })],
            ['Haptics', settings.haptics, (v: boolean) => update({ haptics: v })],
            ['Screen shake', settings.screenShake, (v: boolean) => update({ screenShake: v })],
            ['Damage numbers', settings.damageNumbers, (v: boolean) => update({ damageNumbers: v })],
          ].map(([label, val, fn]: any) => (
            <div key={label} className="flex items-center justify-between text-sm">
              <span>{label}</span><Switch checked={val} onCheckedChange={fn} />
            </div>
          ))}
          <div className="text-sm">
            <Stepper label="Volume" value={Math.round(settings.masterVolume * 100)} min={0} max={100} step={10} unit="%"
              onChange={(v) => update({ masterVolume: v / 100 })} />
          </div>
        </div>
      )}
      </div>
    </div>
  );
}