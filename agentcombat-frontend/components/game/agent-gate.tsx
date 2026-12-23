'use client';

import Link from 'next/link';
import { Loader2, Plus, RefreshCw, ShoppingBag, Wallet } from 'lucide-react';
import { requestSignIn } from '@/lib/wallet';
import type { AgentCheck } from '@/lib/has-agent';
import { Button } from '@/components/ui/button';

/** Shown in place of a fight page until the player owns an agent. */
export function AgentGate({ connected, check, network, onRetry }: {
  connected: boolean; check: AgentCheck; network: string; onRetry: () => void;
}) {
  if (connected && check === 'checking') {
    return (
      <div className="flex flex-col items-center gap-3 py-24 text-center text-sm text-muted-foreground">
        <Loader2 className="h-6 w-6 animate-spin text-primary" />
        Looking for your agents…
      </div>
    );
  }
  const [title, text] = !connected
    ? ['CONNECT TO FIGHT', 'Sign in or connect your wallet, then mint an agent to fight with.']
    : check === 'no-agent'
      ? ['MINT YOUR AGENT FIRST', `You need your own agent on ${network} before you can fight, train or enter a league.`]
      : check === 'no-fighter'
        ? ['GET A FIGHTER FIRST', 'Leagues and multiplayer are for players with a fighter. Redeem one with points or buy one in the market.']
        : ['COULDN’T CHECK YOUR AGENTS', 'The game server didn’t answer. It can take a minute to wake up.'];
  return (
    <div className="mx-auto flex max-w-sm flex-col items-center gap-4 py-20 text-center">
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img src="/logo.png" alt="" className="h-16 w-16" draggable={false} />
      <h1 className="font-display text-xl font-bold tracking-wide text-steel">{title}</h1>
      <p className="text-sm text-muted-foreground">{text}</p>
      {!connected ? (
        <Button size="lg" onClick={requestSignIn} className="font-display tracking-widest">
          <Wallet className="mr-2 h-4 w-4" /> CONNECT
        </Button>
      ) : check === 'no-fighter' ? (
        <>
          <Button asChild size="lg" className="font-display tracking-widest">
            <Link href="/market"><ShoppingBag className="mr-2 h-4 w-4" /> GET A FIGHTER</Link>
          </Button>
          <Link href="/combat" className="text-xs text-primary underline-offset-2 hover:underline">
            Earn points in solo with your minted agent
          </Link>
          <button onClick={onRetry} className="text-xs text-muted-foreground underline-offset-2 hover:underline">
            Just got one? Check again
          </button>
        </>
      ) : check === 'no-agent' ? (
        <>
          <Button asChild size="lg" className="font-display tracking-widest">
            <Link href="/create"><Plus className="mr-2 h-4 w-4" /> MINT AGENT</Link>
          </Button>
          <button onClick={onRetry} className="text-xs text-primary underline-offset-2 hover:underline">
            Just minted? Check again
          </button>
        </>
      ) : (
        <Button size="lg" variant="outline" onClick={onRetry} className="font-display tracking-widest">
          <RefreshCw className="mr-2 h-4 w-4" /> TRY AGAIN
        </Button>
      )}
    </div>
  );
}
