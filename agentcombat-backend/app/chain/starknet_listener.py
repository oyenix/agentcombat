"""The Starknet game loop (NETWORK=starknet): mirrors on-chain events into
this instance's database and submits results.

Every boot re-scans from STARKNET_DEPLOY_BLOCK so nothing that happened
while the server was down is missed; every handler is idempotent.
"""

import asyncio
import logging

from ..config import get_settings
from ..database import SessionLocal
from ..models import AgentCache
from . import starknet_game as game
from .listener import finalize_ended_leagues, grant_purchase, save_league
from .starknet_client import call, client, events, hex_addr, join_u256

log = logging.getLogger("arena.starknet")


async def _check_server() -> None:
    s = get_settings()
    if not (s.starknet_server_address and s.starknet_server_private_key):
        log.critical("Starknet game-server account not set — no result can be submitted.")
        return
    server = int(s.starknet_server_address, 16)
    for name, addr in (("BattleArena", s.starknet_battle_arena), ("SoloArena", s.starknet_solo_arena),
                       ("League", s.starknet_league), ("Tournament", s.starknet_tournament)):
        if (await call(addr, "game_server"))[0] != server:
            log.critical("%s does not trust %s — its results will revert.", name, hex_addr(server))


async def _mirror_mints(start: int, end: int) -> None:
    async with SessionLocal() as db:
        for agent in await game.minted_agents(start, end):
            if await db.get(AgentCache, agent["token_id"]) is None:
                db.add(AgentCache(**agent))
        await db.commit()


async def _retry(kind: str, ids: set[int], resolve) -> None:
    """Resolve each id; the ones that fail stay queued for the next tick."""
    for i in sorted(ids):
        try:
            await resolve(i)
            ids.discard(i)
        except Exception:
            log.exception("%s %s failed, will retry", kind, i)


async def run_starknet_listener() -> None:
    s = get_settings()
    cursor = s.starknet_deploy_block
    battles: set[int] = set()
    tournaments: set[int] = set()
    checked = False

    while True:
        try:
            if not checked:
                await _check_server()
                checked = True
            head = await client().get_block_number()
            if head >= cursor:
                await _mirror_mints(cursor, head)
                for ev in await events(s.starknet_solo_arena, ["SoloPlayed"], cursor, head):
                    await game.index_solo(ev)
                for ev in await events(s.starknet_battle_arena,
                                       ["ChallengeAccepted", "QuickMatchStarted"], cursor, head):
                    battles.add(join_u256(ev.keys, 1))
                for ev in await events(s.starknet_tournament, ["TournamentStarted"], cursor, head):
                    tournaments.add(join_u256(ev.keys, 1))
                for ev in await events(s.starknet_league, ["LeagueActivated"], cursor, head):
                    league_id = join_u256(ev.keys, 1)
                    await save_league(league_id, join_u256(ev.data, 0),
                                      *await game.league_room(league_id))
                for ev in await events(s.starknet_shop, ["ItemPurchased"], cursor, head):
                    item_id = ev.data[0].to_bytes(31, "big").lstrip(b"\0").decode("ascii", "replace")
                    await grant_purchase(hex_addr(ev.keys[1]), item_id,
                                         f"0x{ev.transaction_hash:064x}:{ev.event_index}")
                cursor = head + 1

            await game.settle_open_solo()
            await _retry("battle", battles, game.resolve_battle)
            await _retry("tournament", tournaments, game.resolve_tournament)
            await finalize_ended_leagues(game.submit_standings)
        except Exception:
            log.exception("Starknet tick failed; retrying")
        await asyncio.sleep(max(s.poll_interval_seconds, 5))
