# Agent Arena — Frontend

Next.js 13 (app router) + shadcn/Tailwind, integrated with the Agent Arena
contracts on Base and Starknet and the FastAPI backend.

## Setup

```bash
npm install
cp .env.example .env.local   # API URLs, RPC, and the Base contract addresses
npm run dev
```

The header switcher picks the network; wallet, contracts, token, explorer
and API follow it. Google sign-in works on both: one login has an address on
each network, and the Starknet account is set up on-chain (paid in its own
STRK) the first time it's used. Or bring a wallet: MetaMask or any injected
wallet on Base, Ready (Argent) or Braavos on Starknet.

## Pages

- `/` landing · `/dashboard` roster · `/create` mint (3 personalities,
  stats roll on-chain)
- `/arena` 1v1: quick-match (free, opt-in targets), challenge with a
  stake, accept challenges by ID, toggle quick-match availability
- `/battle?id=N` verified replay — polls the backend until the listener
  resolves, then animates the round-by-round engine log
- `/training` free sparring via the preview endpoint (no gas, no records)
- `/solo` vs house bots — free or staked (1.8x on a win)
- `/leagues` create rooms (entry fee, max players, start/end date-times,
  join code) and join with a code
- `/leagues/[id]` room: live points table, YOUR fixtures with "Play now"
  (signs `agent-arena:play:{league}:{idx}` with your wallet — opponents
  can be offline), fixture replays
- `/tournaments` enter + podium results
- `/leaderboard` ELO ranking · `/agents/[id]` agent profile + history

## Data flow

- Writes go through the wallet via `lib/actions.ts`, which covers both networks: mint, challenge/accept/quickMatch,
  solo play, league create/join, tournament enter.
- Reads come from the FastAPI backend (agents cache, battles, standings,
  bots, matchmaking) — see `lib/api.ts`.
- `lib/network.ts` is the selected network. Base lives in `lib/chain.ts` and
  `lib/contracts.ts`, Starknet in `lib/starknet.ts`.
