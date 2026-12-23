# Agent Arena — Starknet contracts

Cairo ports of the seven Solidity contracts (Scarb 2.9.2, OpenZeppelin Cairo 1.0.0).
Deployed on Starknet Sepolia; the addresses are in both
`.env.example` files. `./deploy.sh` deploys a fresh set.

| Solidity        | Cairo module            |
|-----------------|-------------------------|
| AgentNFT        | src/agent_nft.cairo     |
| Marketplace     | src/marketplace.cairo   |
| Shop            | src/shop.cairo          |
| BattleArena     | src/battle_arena.cairo  |
| SoloArena       | src/solo_arena.cairo    |
| League          | src/league.cairo        |
| Tournament      | src/tournament.cairo    |
| (shared helpers)| src/utils.cairo         |

## Key differences from the EVM version
- **No native currency.** Starknet has no `msg.value`; stakes and prices are in STRK, an ERC20.
  Every payable function now takes the amount as an argument and pulls it with
  `transfer_from`, so users must `approve` the contract first.
  Constructors take its address as `bot_token`.
- **Owner is a constructor arg** (`owner`), since deploying via the UDC makes the UDC the caller.
- **Constructor order:** AgentNFT(base_uri, owner); Marketplace(nft, bot_token, owner);
  Shop(bot_token, owner); BattleArena/League/Tournament/SoloArena(nft, bot_token, game_server, owner).
- **Strings -> felt252:** Shop `item_id` and League join `code` are short strings (<=31 chars).
  League `code_hash` = `poseidon_hash_span([code])` (starknet.js: `hash.computePoseidonHashOnElements([code])`).
- **bytes32 -> u256** for `moves_hash` / `bracket_hash` / `standings_hash`.
- **uint128 prices/stakes -> u256** (ERC20 native width).
- **Randomness:** no `prevrandao`. `utils::derive_seed` mixes block number/timestamp,
  sequencer address, tx hash and ids with Poseidon. Weaker than EVM prevrandao —
  use a VRF (e.g. Pragma) or commit-reveal before real wagers go live.
- **Marketplace** uses `transfer_from` (no `safeTransferFrom` callback), so no reentrancy via the receiver hook.
- **AgentNFT** keeps `agent_count` in the ERC721 `before_update` hook (replaces the `_update` override).
- **SoloArena** is now an OZ Ownable + ReentrancyGuard contract; ETH `receive()` becomes `fund_house(amount)`.
  Reserved-balance solvency logic is unchanged. Direct ERC20 transfers also add to the bankroll.
- **Arena authorization:** after deploying, call `AgentNFT.set_arena(<arena>, true)` for BattleArena (and any other recorder).
- Event indexing: Cairo `#[key]` replaces `indexed`; u256 keys take two felts.
