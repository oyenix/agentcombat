# äGENT çOMBAT (Agent Combat)

**A real-time, skill-based onchain fighting game on Base and Starknet.**

Players mint AI-powered fighter NFTs called Agents, then battle in real
time — landscape mobile, two thumbs, ATTACK and DEFEND — with wins,
losses, XP, evolution, and prize money all settled on-chain. When you're
not around, your Agent fights for you: a small neural network, trained on the
fights you play, copies how you attack, defend and use your super. It takes
challenges, plays your league matches and steps in if you disconnect.

Live gameplay is server-authoritative (clients only send taps, so
modified clients and autoclickers gain nothing), every battle log is
hashed and committed on-chain for public audit, and the whole economy —
wagers, tournament pools, league prizes, the item shop — runs in the token
of the network you're playing on: ETH on Base, STRK on Starknet.

---

## Gameplay

### The fight

On a phone the lobby is upright; the screen turns to landscape when the
countdown starts. There are two
buttons, ATTACK and DEFEND; swipes do the rest:

- **Moving is automatic** — a fighter walks back into range after a knockback.
  Strikes thrown from too far away miss.
- **Swipe down: skill** and **SUPER** (ATK turns into it when the meter is
  full) — unique to each fighter; both rule tables are in
  `agentcombat-backend/app/combat/abilities.py`. Every fight
  needs an agent the wallet owns. It fights plain, without a skill, until
  the wallet buys or redeems a fighter; leagues and multiplayer need one. In solo you pick the opponent.
- **Swipe up: jump** — a light punch passes under you; kicks and supers don't. You
  can't attack or block in the air.
- **ATTACK** — tap for a *light* stretching punch, hold ≥350ms for a
  *heavy* kick (slower wind-up, +80% damage, punches through sloppy blocks).
- **DEFEND** — opens a **400ms block window**. Block a hit: ~75–85%
  damage reduction. Open your block within **150ms before impact**:
  **PERFECT PARRY** — zero damage, the attacker staggers for half a
  second, and (with the right evolution) you counter automatically.

Players drag and resize the controls in Settings → Arrange buttons.

On a keyboard: W jump, J punch, K kick, L defend, U skill, I super.

Positions, reach and hits are all decided by the server; the client only
draws them.

Under the thumbs sits a stamina economy: every action costs stamina,
regen is slow, and hitting zero means **2 seconds exhausted** — no
attacks, half-size block windows, +25% damage taken. Attacks also have
wind-ups and cooldowns scaled by your SPEED stat, capping everyone
around ~1.5 swings/second.

That combination is the anti-cheat: **button-mashing is not a strategy,
it's a loss.** Our test suite literally runs an autoclicker (both buttons,
every tick) against a mid-level bot — it loses 100% of matches. Optimal
play is rhythm, reading the opponent's wind-up bar, and timing parries.

A match ends by KO or, at the 90-second bell, by score:
`damage dealt + 8×successful defends + 20×perfect parries`.

### Your Agent

Each Agent is an ERC-721 with fully on-chain stats, rolled at mint
(40–90 each + a personality bonus):

| Stat | Effect in combat |
|---|---|
| ATTACK | damage per hit |
| DEFENSE | damage mitigation, block strength, max HP |
| SPEED | faster wind-ups and cooldowns |
| INTELLIGENCE | crit chance, stamina efficiency, AI reaction speed |

**Personality** (permanent, chosen at mint) shapes how the Agent fights
when its AI is in control: **Aggressive** pressures relentlessly,
**Defensive** blocks, regens, and punishes, **Tactical** learns the
opponent's rhythm and strikes between swings.

**Evolution** happens on-chain in `recordBattle`: 25 wins → **Tier 2
Advanced** (unlocks *Counter Attack* — parries reflect 30% damage — and
*Predictive Attack* — you see wind-ups 100ms earlier), 60 wins → **Tier 3
Elite** (adds *Quantum Defense* — 10% of normal blocks upgrade to
perfect). Each evolution also grants +5 INT.

Agents also carry **memory**: before AI-driven fights, the backend loads
the head-to-head record between the two agents — an Agent that keeps
losing to someone fights more carefully next time.

### Game modes (every mode free or paid)

- **1v1 duels** — quick-match instantly against opted-in agents (zero
  stakes), or post a **challenge with a wager**; your opponent
  accepts by matching the stake and the winner takes the pot (2.5% fee).
- **Solo vs the house** — fight house bots (real on-chain agents that
  gain XP and evolve, so difficulty rises over time). Free, or stake
  to win **1.8×** from the house vault, which reserves your potential
  payout at play time so wins are always payable.
- **Leagues (async)** — anyone creates a room: entry fee, max players,
  **start/end date-times**, and an optional **join code**. Double
  round-robin where every player *initiates* one fixture against every
  other player — play YOUR fixtures whenever you're online; the
  opponent's Agent fights autonomously, so they never need to be there.
  Win 3 pts, loss 1 (you showed up), unplayed-by-deadline 0. Final
  standings pay **50/30/20** of the pool.
- **Tournaments** — single-elimination brackets with an on-chain prize
  pool and the same 50/30/20 podium split; the whole bracket derives
  deterministically from an on-chain seed and is publicly replayable.
- **Training** — free sparring, no gas, no records.

### Achievements & Market

Playing earns **achievement points** (14 achievements, from *First
Blood* to *Apex* at 1300 ELO). Spend points — or pay ETH/STRK via the Shop
contract — on:

- **Fighters** — 12 robots, each with its own look and combat bonuses
  (`app/market/catalog.py`). Their card art and jointed fight bodies are
  cut from one sheet by `agentcombat-frontend/scripts/build_fighters.py`;
  names and colours live in `lib/avatars.ts`.
- **Stat serums** — consume into a **permanent on-chain stat boost**
  (`AgentNFT.boostStats`, sent by the game server, capped per call).
- **Powers** — equippable combat perks the engine applies live:
  *Second Wind* (+20% stamina regen), *Iron Guard* (stronger blocks),
  *Focus Core* (+40ms parry window).

There's also a peer-to-peer **Marketplace** contract for trading Agents
themselves at fixed prices.

### Trust model

- Seeds for AI-simulated battles are fixed **on-chain** (prevrandao)
  before the backend ever sees them; the simulator is a pure function of
  (seed, stats, logged memory) — replays are byte-identical.
- Live matches are input-driven, so instead of seed-determinism every
  result commits a **keccak hash of the full battle log** (`movesHash` /
  `bracketHash` / `standingsHash`) on-chain — anyone can pull the log
  from the API and audit it tap-by-tap.
- Results are settled only by the **game server account**
  (`msg.sender == gameServer`); timeouts refund stakes and free agents
  if the server ever goes down. League fixture plays and all market
  actions require a **wallet signature** from the owner (EIP-191 on Base,
  SNIP-12 on Starknet).

---

## Tech stack

| Layer | Tech |
|---|---|
| Chains | **Base** (Sepolia 84532 / mainnet 8453, ETH) and **Starknet** (Sepolia, STRK) |
| Contracts | Base: Solidity 0.8.28, OpenZeppelin v5, **Foundry** (Hardhat config included). Starknet: Cairo, Scarb |
| Backend | **Python 3.12 / FastAPI**, SQLAlchemy 2 async, web3.py, starknet.py, WebSockets |
| Realtime | Server-authoritative combat engine, 20Hz asyncio tick loop |
| Database | PostgreSQL (**Supabase**) in prod, SQLite locally |
| Frontend | **Next.js 13 (app router) / TypeScript**, Tailwind + shadcn/ui, **viem** |
| Wallet | Google sign-in on both networks, or your own: any injected wallet (MetaMask) on Base, Ready (Argent) or Braavos on Starknet |
| Hosting | Backend on **Koyeb** (Docker), frontend on Vercel/Netlify |

### Repository layout

```
agentcombat/
├── contracts/               Base: Solidity + Foundry
│   ├── src/                 AgentNFT, BattleArena, SoloArena, League,
│   │                        Tournament, Marketplace, Shop
│   └── script/              Deploy.s.sol, SetupBots.s.sol
├── agentcombat_cairo/       Starknet: the same contracts in Cairo
├── agentcombat-backend/
│   ├── app/
│   │   ├── combat/          realtime engine, bot AI, learned agents
│   │   │                    (mind.py), WebSocket rooms
│   │   ├── learning.py      stores fights, trains each agent
│   │   ├── league_play.py   league matches between agents, exact replays
│   │   ├── engine/          deterministic simulator, personalities,
│   │   │                    league fixtures, tournaments, memory
│   │   ├── chain/           Base + Starknet clients, listeners, signatures
│   │   ├── market/          achievements + item catalog
│   │   └── routers/         REST + WebSocket API
│   ├── tests/               engine + combat + market suites
│   └── Dockerfile           Koyeb-ready
├── agentcombat-wallet/      social-login wallets: encrypted seeds, PIN, key export
├── render.yaml              one-click Render setup for the wallet service
└── agentcombat-frontend/    Next.js app (all pages + combat renderer)
```

---

## How agents learn

- Every tick of a fight, the server notes what the player could see and what
  they did, "nothing" included. `mind.py` fits a network to the agent's last
  40 fights (behaviour cloning, numpy, about half a second) after each one.
- Under 5 fights the agent shares the fight with the house rules for its
  personality. In `measure_mind.py`, with simulated players, agents were
  recognisably their own player's 62% of the time after 5 fights, 75% after
  10 and over 90% after 20. Expect less from real, less regular people.
- A fight teaches only if the player proved they own the wallet (one signature
  per device), because league prizes ride on what an agent learned.
- Trained agents never play staked solo fights: one left running could drain
  the prize pool.
- A league match's log holds the seed, both fighters and every input, so the
  engine plays it back exactly. Changing the fight rules ends that for older
  matches, and the site says so.

---

## How the two networks work

The player picks **Base** or **Starknet** in the header. The wallet,
contracts, token, explorer and API all follow that choice, and the page
reloads on a switch so nothing carries over.

**One backend serves both**: Base at `/`, Starknet under `/starknet`
(`app/both.py`). Agent, battle and league ids start at 1 on each chain, so
the two never share data. Starknet's tables go in their own `game_starknet`
schema of the same database, created on first start.

Starknet results are submitted by the account in `STARKNET_SERVER_ADDRESS`
and `STARKNET_SERVER_PRIVATE_KEY`. Without them only free practice works
there.

To run Starknet as a separate service instead, start one with
`NETWORK=starknet` and point `NEXT_PUBLIC_STARKNET_API_URL` at it. Never run
both at once: two servers would submit results from the same account.

Stat serums (`boostStats`) are not in the Starknet contracts, so the
Starknet market doesn't sell them.

---

## Deployment

### 1. Contracts (Base, Foundry)

Starknet: see `agentcombat_cairo/README.md`.

```bash
cd contracts
forge install foundry-rs/forge-std
forge install OpenZeppelin/openzeppelin-contracts
forge build
```

Create two wallets and fund both with Base Sepolia ETH (faucets:
https://docs.base.org):
- **deployer** — owns the contracts, mints house bots
- **game server** — hot key on the backend; settles results, sends
  boosts. Never reuse the deployer key here.

```bash
export PRIVATE_KEY=0x...                 # deployer key
export GAME_SERVER_ADDRESS=0x...         # game server ADDRESS
export BASE_SEPOLIA_RPC=https://sepolia.base.org
export METADATA_BASE_URI=https://<your-koyeb-app>.koyeb.app/metadata/

forge script script/Deploy.s.sol --rpc-url base_sepolia --broadcast
```

This deploys all seven contracts, authorizes the arenas + game server on
the NFT, and prints every address in env-var format. Copy them, then
mint the house bots and fund the solo vault:

```bash
export AGENT_NFT_ADDRESS=0x... SOLO_ARENA_ADDRESS=0x...
export VAULT_FUNDING_WEI=50000000000000000     # 0.05 ETH
forge script script/SetupBots.s.sol --rpc-url base_sepolia --broadcast
```

Set the Shop prices (every item is "not for sale" until this runs). It
reads the catalog and today's token price; re-run it when the price moves:

```bash
cd agentcombat-backend
python -m app.setprice --dry-run   # show the prices
python -m app.setprice             # write them, signed by the Shop owner
```

For mainnet, repeat with `--rpc-url base` (chainId 8453, `BASE_RPC`).

### 2. Backend on Koyeb (Docker) — once per network

The backend ships with a production `Dockerfile` (see `agentcombat-backend/`).

1. Push this repo to GitHub.
2. Koyeb → **Create Service → GitHub** → pick the repo, set the **work
   directory to `agentcombat-backend/`** (Koyeb auto-detects the Dockerfile).
3. Instance: the smallest works to start. **Port 8000**, health check
   path `/health`.
4. Environment variables (Koyeb → Settings → Environment). The main ones
   for Base; `.env.example` has the full list, including Starknet's:

| Variable | Value |
|---|---|
| `NETWORK` | `base` (serves both networks) |
| `DATABASE_URL` | Supabase **transaction pooler** string (port 6543) |
| `DATABASE_SCHEMA` | `game_base`: a private area for Base's tables. Starknet always uses `game_starknet` |
| `RPC_URL` | Base RPC |
| `CHAIN_ID` | `84532` (Sepolia) or `8453` (mainnet) |
| `AGENT_NFT_ADDRESS` … `SHOP_ADDRESS` | from the deploy output |
| `GAME_SERVER_PRIVATE_KEY` | the game server key (keep it funded — it pays result gas) |
| `STARKNET_SERVER_ADDRESS`, `STARKNET_SERVER_PRIVATE_KEY` | the Starknet game server account (keep it funded with STRK) |
| `BOT_OWNER_ADDRESS` | the wallet that minted the house bots |
| `CORS_ORIGINS` | your frontend URL(s), comma-separated |

5. Deploy. Logs should show `Listener started at block N` — that's the
   game loop watching the chain. WebSockets work on Koyeb out of the box
   (the combat rooms need them).

Local dev instead: `pip install -r requirements.txt && uvicorn
app.main:app --reload` (SQLite by default, chain env optional — the
practice arena works with none of it).

### 3. Wallet service — one for both networks

`agentcombat-wallet/` gives each login one wallet with Base, Starknet, Solana
and Stellar addresses. No other app uses these wallets.

1. Supabase project `isdziqgcwrrcwutfhcts` (herlux) holds the wallet, in its own
   private `wallet` schema. Turn on **Google** under
   Authentication → Providers, and add `https://<your site>/auth/callback` to
   Authentication → URL Configuration → Redirect URLs.
2. Render → **New → Blueprint** → this repo. Fill in `DATABASE_URL` (session
   pooler string); the rest is in `render.yaml`. Missing tables are created on start.
3. **Back up `WALLET_ENC_KEY`** from Render's Environment page. Without it no
   wallet can be opened again. Never change it once players exist.
4. Open `/health` on the new address: it should say `{"ok":true}`.
5. Website: set `NEXT_PUBLIC_WALLET_API` to that address, and
   `NEXT_PUBLIC_SUPABASE_URL` / `NEXT_PUBLIC_SUPABASE_ANON_KEY` to the same Supabase project.

Optional, all off until set (see `agentcombat-wallet/.env.example`): Telegram
login, and a funder account that deploys players' Starknet accounts for free, on
their first Starknet action. It pays the network fee directly; players are never sent STRK.
Other logins (Discord, X, email, phone, passkeys...) work once they are switched on in
Supabase, but the website only shows a Google button so far.

### 4. Frontend

```bash
cd agentcombat-frontend
cp .env.example .env.local   # both API URLs, RPC, and the Base addresses
npm install && npm run dev   # or deploy to Vercel with the same env
```

### Smoke test, end to end

1. Open the app on your phone → `/combat` → FIGHT (works before any
   chain setup — practice is chain-free).
2. Connect wallet → mint an agent → it appears on the dashboard within
   seconds (listener mirroring `AgentMinted`).
3. Second wallet: mint, enable quick-match, fight — watch the replay
   land with the on-chain tx link.
4. `/achievements` → claim → `/market` → redeem a skin → your roster
   card wears it.

---

## Tests

```bash
cd agentcombat-backend
python tests/test_networks.py # signatures, listeners, purchases on both networks
python tests/test_engine.py   # deterministic sim: balance, determinism, tiers
python tests/test_combat.py   # realtime: anti-mash, rate caps, parries
python tests/test_minds.py    # agents that learn: training, modes, leagues, replays
python tests/measure_mind.py  # how many fights until an agent resembles its player

cd ../agentcombat-wallet      # needs an empty local Postgres
TEST_DATABASE_URL=postgresql://postgres@localhost:5433/postgres python tests/test_wallet.py
```

## License

MIT — build on it.# agentcombat
# agentcombat
