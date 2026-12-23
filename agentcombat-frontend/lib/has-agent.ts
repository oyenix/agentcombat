'use client';

import { useEffect, useState } from 'react';
import { api } from './api';

/** Pages where you fight, or enter something you fight in. Replays (/battle) stay open. */
const FIGHT_PAGES = ['/arena', '/combat', '/pvp', '/training', '/leagues', '/tournaments'];

export const isFightPage = (path: string) =>
  FIGHT_PAGES.some((p) => path === p || path.startsWith(`${p}/`));

export type AgentCheck = 'checking' | 'yes' | 'none' | 'failed';

/** Does this wallet own an agent? Asked only where it matters; the server checks again. */
export function useHasAgent(address: string, path: string) {
  const [result, setResult] = useState<{ address: string; check: AgentCheck }>(
    { address: '', check: 'checking' });
  const [attempt, setAttempt] = useState(0);
  const check = result.address === address ? result.check : 'checking';
  const ask = !!address && isFightPage(path) && check !== 'yes';

  useEffect(() => {
    if (!ask) return;
    let live = true;
    setResult({ address, check: 'checking' });
    (async () => {
      let agents = await api.agents(address);
      // the server misses mints made while it was asleep, so look on-chain too
      if (!agents.length && (await api.syncAgents(address)).found > 0) {
        agents = await api.agents(address);
      }
      return agents.length ? 'yes' as const : 'none' as const;
    })()
      .catch(() => 'failed' as const)
      .then((c) => { if (live) setResult({ address, check: c }); });
    return () => { live = false; };
    // `ask` turning false on success must not restart this
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [address, path, attempt]);

  return { check, retry: () => setAttempt((n) => n + 1) };
}
