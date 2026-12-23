import { getNetwork } from './network';
import type {
  Agent,
  Battle,
  BattleLog,
  Bot,
  LeagueInfo,
  MatchmakingEntry,
  MindInfo,
  Rival,
  SoloGame,
  StandingsRow,
  TournamentInfo,
} from './types';

/** The API instance for the player's current network. */
export const apiUrl = () => getNetwork().api;

async function get<T>(path: string): Promise<T> {
  const res = await fetch(`${apiUrl()}${path}`, { cache: 'no-store' });
  if (!res.ok) throw new Error(`${res.status}: ${await res.text()}`);
  return res.json();
}

async function post<T>(path: string, body: unknown): Promise<T> {
  const res = await fetch(`${apiUrl()}${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(`${res.status}: ${await res.text()}`);
  return res.json();
}

export const api = {
  upsertUser: (wallet: string, username = '') =>
    post('/users', { wallet, username }),

  agents: (owner?: string) =>
    get<Agent[]>(`/agents${owner ? `?owner=${owner.toLowerCase()}` : ''}`),
  /** Backfill this wallet's mints straight from the chain (recovers
   *  agents the listener missed while the backend was down). */
  syncAgents: (owner: string) =>
    post<{ found: number; added: number }>('/agents/sync', { owner }),
  inventory: (wallet: string) =>
    get<{ points: number; items: { id: number; item_id: string; source: string; consumed: boolean }[] }>(
      `/market/inventory/${wallet}`,
    ),
  marketCatalog: () =>
    get<{
      points_per_usd: number;
      token_symbol: string;
      token_usd_price: number;
      items: {
        id: string; kind: 'skin' | 'boost' | 'power'; name: string; desc: string;
        point_price: number; usd_price: number; token_price_wei: string;
        boost: number[] | null; power: Record<string, number> | null;
        combat: Record<string, number> | null;
        tier: string | null; rating: number | null;
      }[];
    }>('/market/catalog'),
  agent: (id: number) => get<Agent>(`/agents/${id}`),
  mind: (id: number) => get<MindInfo>(`/agents/${id}/mind`),
  rivals: (wallet: string) => get<Rival[]>(`/agents/rivals?wallet=${wallet.toLowerCase()}`),
  setLeaguePlay: (id: number, wallet: string, on: boolean, at: number, signature: string) =>
    post<MindInfo>(`/agents/${id}/mind/league`, { wallet, on, at, signature }),
  preview: (id: number, opponentId: number, seed: number) =>
    get<BattleLog>(`/agents/${id}/preview?opponent_id=${opponentId}&seed=${seed}`),

  matchmaking: (id: number) => get<MatchmakingEntry[]>(`/matchmaking/${id}`),

  battles: (agentId?: number) =>
    get<Battle[]>(`/battles${agentId != null ? `?agent_id=${agentId}` : ''}`),
  battle: (id: number) => get<Battle>(`/battles/${id}`),

  leaderboard: () => get<Agent[]>('/leaderboard'),

  bots: () => get<Bot[]>('/solo/bots'),
  soloGames: (agentId?: number) =>
    get<SoloGame[]>(`/solo/games${agentId != null ? `?agent_id=${agentId}` : ''}`),
  soloGame: (id: number) => get<SoloGame>(`/solo/games/${id}`),
  /** This wallet's stakes still escrowed on-chain past the contract's 1h
   *  window — reclaimable via SoloArena.reclaim(). Covers both fights
   *  that never got a result AND fights that were won but whose payout
   *  tx never landed, so a stuck win is always recoverable. */
  reclaimableSolo: async (player: string) => {
    const [pending, unsettled] = await Promise.all([
      get<SoloGame[]>(`/solo/games?player=${player.toLowerCase()}&status=pending&limit=50`),
      get<SoloGame[]>(`/solo/games?player=${player.toLowerCase()}&status=unsettled&limit=50`),
    ]);
    return [...pending, ...unsettled].filter((r: any) => r.reclaimable);
  },
  /** Every solo stake this wallet has placed, newest first — the data
   *  behind the /rewards page. */
  soloGamesFor: (player: string) =>
    get<SoloGame[]>(`/solo/games?player=${player.toLowerCase()}&limit=100`),
  /** Wins this wallet has earned but not been paid yet (settlement tx
   *  still being retried by the backend). */
  awaitingPayout: (player: string) =>
    get<SoloGame[]>(`/solo/games?player=${player.toLowerCase()}&status=unsettled&limit=50`)
      .then((rows) => rows.filter((r: any) => r.awaiting_payout)),
  /** Can the arena actually pay winners right now? */
  payoutHealth: () =>
    get<{
      ok: boolean; can_pay_gas: boolean; signer_authorized: boolean;
      house_funded: boolean; max_stake_wei: string; problems: string[];
    }>('/solo/health'),

  leagues: () => get<LeagueInfo[]>('/leagues'),
  league: (id: number) => get<LeagueInfo>(`/leagues/${id}`),
  myFixtures: (leagueId: number, agentId: number) =>
    get(`/leagues/${leagueId}/fixtures/${agentId}`),
  playFixture: (leagueId: number, idx: number, wallet: string, signature: string) =>
    post<{ fixture: number; battle: BattleLog; standings: StandingsRow[] }>(
      `/leagues/${leagueId}/fixtures/${idx}/play`,
      { wallet, signature },
    ),

  tournaments: () => get<TournamentInfo[]>('/tournaments'),
  tournament: (id: number) => get<TournamentInfo>(`/tournaments/${id}`),
};

/** Poll a battle until the listener resolves it (usually a few seconds). */
export async function waitForBattle(
  battleId: number,
  timeoutMs = 30_000,
): Promise<Battle> {
  const started = Date.now();
  while (Date.now() - started < timeoutMs) {
    try {
      const b = await api.battle(battleId);
      if (b.status === 'resolved') return b;
    } catch {
      /* not indexed yet */
    }
    await new Promise((r) => setTimeout(r, 1500));
  }
  throw new Error('Battle not resolved yet — check back shortly');
}

export async function waitForSolo(
  gameId: number,
  timeoutMs = 30_000,
): Promise<SoloGame> {
  const started = Date.now();
  while (Date.now() - started < timeoutMs) {
    try {
      const g = await api.soloGame(gameId);
      if (g.status === 'resolved') return g;
    } catch {
      /* not indexed yet */
    }
    await new Promise((r) => setTimeout(r, 1500));
  }
  throw new Error('Game not resolved yet — check back shortly');
}