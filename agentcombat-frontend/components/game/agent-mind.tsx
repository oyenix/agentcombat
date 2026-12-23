'use client';

import { useCallback, useEffect, useState } from 'react';
import Link from 'next/link';
import { Brain, Loader2, Swords } from 'lucide-react';
import { toast } from 'sonner';
import { api } from '@/lib/api';
import { useTeaching } from '@/lib/teach';
import { useWallet } from '@/lib/wallet';
import type { Agent, MindInfo } from '@/lib/types';
import { cn } from '@/lib/utils';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Switch } from '@/components/ui/switch';

const pct = (n: number) => `${Math.round(n * 100)}%`;
const secs = (ms: number) => `${(ms / 1000).toFixed(1)}s`;

/** What someone would notice about how this agent fights. */
export function styleLines(m: MindInfo): [string, string][] {
  const s = m.style;
  if (!s) return [];
  const out: [string, string][] = [
    ['Pace', `${s.attacks_per_10s.toFixed(1)} attacks every 10 seconds`],
  ];
  if (s.kick_share !== null) {
    out.push(['Favourite', s.kick_share >= 0.6 ? `kicks (${pct(s.kick_share)})`
      : s.kick_share <= 0.4 ? `punches (${pct(1 - s.kick_share)})` : 'an even mix of punches and kicks']);
  }
  if (s.answers !== null) {
    out.push(['Defence', `answers ${pct(s.answers)} of attacks`
      + (s.jump_share !== null && s.jump_share >= 0.3 ? ', often by jumping' : '')]);
  }
  if (s.lead_ms !== null) {
    out.push(['Timing', s.lead_ms <= 160 ? 'waits for the last moment, looking for a parry'
      : `reacts ${secs(s.lead_ms)} before the hit lands`]);
  }
  if (s.super_wait_ms !== null) {
    out.push(['Super', s.super_wait_ms < 1000 ? 'fires it as soon as it is ready'
      : `holds it for about ${secs(s.super_wait_ms)}`]);
  }
  return out;
}

/** How far along an agent is. Full means it no longer uses the house rules. */
export function LearnedBar({ fights, fullAt }: { fights: number; fullAt: number }) {
  const share = Math.min(1, fights / fullAt);
  return (
    <div>
      <div className="flex items-baseline justify-between gap-2 text-xs">
        <span className="font-semibold">
          {share >= 1 ? 'Fights on its own' : `${fights} of ${fullAt} fights to fight on its own`}
        </span>
        <span className="tabular-nums text-muted-foreground">
          {fights} fight{fights === 1 ? '' : 's'} learned from
        </span>
      </div>
      <div className="mt-1.5 h-2 overflow-hidden rounded-full bg-muted">
        <div className="h-full bg-primary" style={{ width: pct(share) }} />
      </div>
    </div>
  );
}

/** One line that turns learning on, or says it's on. */
export function TeachToggle({ name, className }: { name: string; className?: string }) {
  const { proof, busy, start, stop } = useTeaching();
  const turnOn = () => start()
    .then(() => toast.success(`${name} now learns from your fights on this device`))
    .catch((e) => toast.error(e?.shortMessage ?? e?.message ?? 'Could not turn learning on'));
  return (
    <div className={cn('flex items-center gap-2.5 rounded-lg border p-2.5 text-left text-xs',
      proof ? 'border-success/40 bg-success/5' : 'border-primary/50 bg-primary/10', className)}>
      <Brain className={cn('h-4 w-4 shrink-0', proof ? 'text-success' : 'text-primary')} />
      <span className="min-w-0 flex-1">
        {proof
          ? <><b>{name}</b> learns from every fight you play.</>
          : <><b>Teach {name} to fight like you.</b> Sign once; it&apos;s free.</>}
      </span>
      {proof
        ? <button onClick={stop} className="shrink-0 text-muted-foreground underline">Turn off</button>
        : <Button size="sm" className="h-8 shrink-0" onClick={turnOn} disabled={busy}>
            {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : 'Turn on'}
          </Button>}
    </div>
  );
}

/** Let the agent play the league matches its owner hasn't. */
export function LeaguePlaySwitch({ agentId, name, mind, onChange }: {
  agentId: number; name: string; mind: MindInfo; onChange: (m: MindInfo) => void;
}) {
  const { address, signMessage } = useWallet();
  const [busy, setBusy] = useState(false);
  async function set(on: boolean) {
    setBusy(true);
    try {
      const at = Math.floor(Date.now() / 1000);
      const signature = await signMessage(`agent-arena:league-play:${agentId}:${on ? 1 : 0}:${at}`);
      onChange(await api.setLeaguePlay(agentId, address, on, at, signature));
    } catch (e: any) {
      toast.error(e?.shortMessage ?? e?.message ?? 'Could not change this');
    } finally { setBusy(false); }
  }
  return (
    <label className="flex items-center gap-3 text-sm">
      <span className="min-w-0 flex-1">
        <b>Play league matches for me</b>
        <span className="block text-xs text-muted-foreground">
          {mind.trained
            ? `${name} plays any match you haven't, near the end of the league, so you don't forfeit it.`
            : `${name} has to learn from a fight first.`}
        </span>
      </span>
      <Switch checked={mind.plays_league} disabled={busy || (!mind.trained && !mind.plays_league)}
        onCheckedChange={set} />
    </label>
  );
}

export function AgentMindCard({ agent }: { agent: Agent }) {
  const { address } = useWallet();
  const [mind, setMind] = useState<MindInfo | null>(null);
  const [failed, setFailed] = useState(false);
  const load = useCallback(() => {
    setFailed(false);
    api.mind(agent.token_id).then(setMind).catch(() => setFailed(true));
  }, [agent.token_id]);
  useEffect(load, [load]);

  const mine = !!address && agent.owner.toLowerCase() === address.toLowerCase();
  const lines = mind ? styleLines(mind) : [];
  return (
    <Card className="border-border bg-card/60">
      <CardHeader>
        <CardTitle className="flex items-center gap-2 font-display text-lg">
          <Brain className="h-4 w-4 text-primary" /> What {agent.name} has learned
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-4">
        {failed && (
          <p className="text-sm text-warning">
            Couldn&apos;t load this. <button className="underline" onClick={load}>Try again</button>
          </p>
        )}
        {mind && (
          <>
            <LearnedBar fights={mind.fights} fullAt={mind.full_at} />
            {lines.length > 0 ? (
              <dl className="grid gap-x-6 gap-y-2 text-sm sm:grid-cols-2">
                {lines.map(([k, v]) => (
                  <div key={k} className="flex gap-2">
                    <dt className="w-20 shrink-0 text-muted-foreground">{k}</dt><dd>{v}</dd>
                  </div>
                ))}
              </dl>
            ) : (
              <p className="text-sm text-muted-foreground">
                {mine
                  ? 'Nothing yet. Turn learning on and play a fight: it copies when you attack, how you defend and when you use your super.'
                  : 'Its owner hasn’t taught it anything yet.'}
              </p>
            )}
            {mind.held + mind.fell > 0 && (
              <p className="text-sm">
                Challenged {mind.held + mind.fell} time{mind.held + mind.fell === 1 ? '' : 's'} by
                other players: <b className="text-success">{mind.held} won</b>,{' '}
                <b className="text-destructive">{mind.fell} lost</b>.
              </p>
            )}
            {mine && (
              <>
                <TeachToggle name={agent.name} />
                <LeaguePlaySwitch agentId={agent.token_id} name={agent.name} mind={mind} onChange={setMind} />
                <Button asChild>
                  {mind.trained
                    ? <Link href={`/combat?vs=own&agent=${agent.token_id}`}>
                        <Swords className="mr-2 h-4 w-4" /> Spar with it or watch it fight
                      </Link>
                    : <Link href={`/combat?agent=${agent.token_id}`}>Play a fight</Link>}
                </Button>
              </>
            )}
            {!mine && mind.trained && (
              <Button asChild>
                <Link href={`/combat?vs=player&rival=${agent.token_id}`}>
                  <Swords className="mr-2 h-4 w-4" /> Challenge {agent.name}
                </Link>
              </Button>
            )}
          </>
        )}
      </CardContent>
    </Card>
  );
}
