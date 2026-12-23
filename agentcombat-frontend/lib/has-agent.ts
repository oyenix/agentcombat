'use client';

import { useEffect, useState } from 'react';
import { api } from './api';
import { AVATARS } from './avatars';

// Replays (/battle) stay open to everyone.
/** Need a minted agent. */
const SOLO_PAGES = ['/combat', '/training'];
/** Against other people: need a bought or redeemed fighter as well. */
const VERSUS_PAGES = ['/arena', '/pvp', '/leagues', '/tournaments'];

const under = (pages: string[], path: string) =>
  pages.some((p) => path === p || path.startsWith(`${p}/`));

export const isFightPage = (path: string) => under([...SOLO_PAGES, ...VERSUS_PAGES], path);

export type AgentCheck = 'checking' | 'yes' | 'no-agent' | 'no-fighter' | 'failed';

/** May this wallet use this page? Asked only on fight pages; the server checks again. */
export function useHasAgent(address: string, path: string) {
  // what we know about `address`; it only ever gains, so a yes is never re-asked
  const [known, setKnown] = useState({ address: '', agent: false, fighter: false });
  const [state, setState] = useState<'checking' | 'done' | 'failed'>('checking');
  const [attempt, setAttempt] = useState(0);
  const versus = under(VERSUS_PAGES, path);
  const mine = known.address === address;
  const ok = mine && known.agent && (!versus || known.fighter);
  const ask = !!address && isFightPage(path) && !ok;

  useEffect(() => {
    if (!ask) return;
    let live = true;
    setState('checking');
    (async () => {
      let agents = await api.agents(address);
      // the server misses mints made while it was asleep, so look on-chain too
      if (!agents.length && (await api.syncAgents(address)).found > 0) {
        agents = await api.agents(address);
      }
      const items = versus ? (await api.inventory(address)).items : [];
      if (!live) return;
      setKnown({ address, agent: agents.length > 0, fighter: items.some((i) => i.item_id in AVATARS) });
      setState('done');
    })().catch(() => { if (live) setState('failed'); });
    return () => { live = false; };
    // `ask` turning false on success must not restart this
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [address, path, attempt]);

  const check: AgentCheck = ok ? 'yes'
    : state === 'failed' ? 'failed'
      : state === 'checking' || !mine ? 'checking'
        : known.agent ? 'no-fighter' : 'no-agent';
  return { check, retry: () => setAttempt((n) => n + 1) };
}
