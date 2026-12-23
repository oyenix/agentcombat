"""Starknet versions of the on-chain game actions: agents, solo stakes,
duels, leagues and tournaments. Game rules and DB writes are shared with
Base (see listener.py)."""

import logging

from sqlalchemy import select

from ..config import get_settings
from ..database import SessionLocal
from ..engine.agent_engine import FighterState, Personality
from ..engine.memory import head_to_head
from ..engine.simulator import simulate
from ..engine.tournament import bracket_hash, run_tournament
from ..models import AgentCache, SoloGame, TournamentRecord
from .listener import apply_result, save_battle, save_tournament
from .signer import moves_hash
from .starknet_client import call, events, hex_addr, invoke, join_u256, u256

log = logging.getLogger("arena.starknet")

# SoloArena.SoloStatus
PENDING, RESOLVED, RECLAIMED = 1, 2, 3


# ---------------------------------------------------------------- agents

def decode_minted(ev) -> dict:
    data = ev.data
    words = data[0]
    raw = b"".join(w.to_bytes(31, "big") for w in data[1 : 1 + words])
    raw += data[1 + words].to_bytes(data[2 + words], "big")
    personality, attack, defense, speed, intelligence = data[3 + words : 8 + words]
    return dict(
        token_id=join_u256(ev.keys, 1), owner=hex_addr(ev.keys[3]),
        name=raw.decode("utf-8", "replace")[:32], personality=personality,
        attack=attack, defense=defense, speed=speed, intelligence=intelligence,
    )


async def minted_agents(start: int, end: int, owner: str | None = None) -> list[dict]:
    more = ([], [], [int(owner, 16)]) if owner else ()
    found = await events(get_settings().starknet_agent_nft, ["AgentMinted"], start, end, *more)
    return [decode_minted(e) for e in found]


async def fighter(token_id: int) -> FighterState:
    async with SessionLocal() as db:
        cached = await db.get(AgentCache, token_id)
    a = await call(get_settings().starknet_agent_nft, "agents", u256(token_id))
    return FighterState(
        token_id=token_id, name=cached.name if cached else f"Agent #{token_id}",
        attack=a[0], defense=a[1], speed=a[2], intelligence=a[3], level=a[4],
        personality=Personality(a[9]), tier=a[10],
    )


# ----------------------------------------------------------- solo stakes

async def solo_status(game_id: int) -> tuple[int, bool]:
    g = await call(get_settings().starknet_solo_arena, "get_game", u256(game_id))
    return g[8], bool(g[9])


async def submit_solo(game_id: int, won: bool, m_hash: bytes) -> str:
    return await invoke(
        get_settings().starknet_solo_arena, "submit_result",
        [*u256(game_id), int(won), *u256(int.from_bytes(m_hash, "big"))],
    )


async def index_solo(ev) -> None:
    game_id = join_u256(ev.keys, 1)
    async with SessionLocal() as db:
        if await db.get(SoloGame, game_id):
            return
        db.add(SoloGame(
            game_id=game_id, agent_id=join_u256(ev.keys, 3),
            bot_id=join_u256(ev.keys, 5), player=hex_addr(ev.data[0]),
            stake_wei=str(join_u256(ev.data, 1)), status="pending",
        ))
        await db.commit()


async def settle_open_solo() -> None:
    """Match open games to the chain, and pay out any fight whose result
    never made it on-chain."""
    async with SessionLocal() as db:
        rows = (await db.execute(
            select(SoloGame).where(SoloGame.status.in_(("pending", "unsettled")))
        )).scalars().all()
        todo = [(g.game_id, g.status, g.player_won, g.moves_hash) for g in rows]

    for game_id, status, won, m_hash in todo:
        tx = ""
        try:
            onchain, onchain_won = await solo_status(game_id)
            if onchain == PENDING:
                if status != "unsettled":
                    continue  # the fight hasn't finished yet
                tx = await submit_solo(game_id, won, bytes.fromhex(m_hash.removeprefix("0x")))
                new = "resolved"
            elif onchain == RESOLVED:
                new, won = "resolved", onchain_won
            elif onchain == RECLAIMED:
                new = "reclaimed"
            else:
                continue
        except Exception as e:
            log.error("solo %s: settlement check failed, will retry (%s)", game_id, e)
            continue
        async with SessionLocal() as db:
            g = await db.get(SoloGame, game_id)
            g.status, g.player_won, g.tx_hash = new, won, tx or g.tx_hash
            await db.commit()


# ----------------------------------------------------------------- duels

async def resolve_battle(battle_id: int) -> None:
    arena = get_settings().starknet_battle_arena
    b = await call(arena, "get_battle", u256(battle_id))
    if b[11] != 2:  # only Pending battles need a result
        return
    a_id, b_id, seed = join_u256(b, 0), join_u256(b, 2), join_u256(b, 8)
    first, second = await fighter(a_id), await fighter(b_id)
    async with SessionLocal() as db:
        first.memory_vs_opponent = await head_to_head(db, a_id, b_id)
    second.memory_vs_opponent = first.memory_vs_opponent[::-1]

    result = simulate(first, second, seed)
    m_hash, winner = moves_hash(result), result["winner"]
    tx = await invoke(arena, "submit_result", [
        *u256(battle_id), *u256(winner), *u256(int.from_bytes(m_hash, "big"))])
    await save_battle(battle_id, a_id, b_id, seed, result, m_hash, tx)
    await apply_result(winner, b_id if winner == a_id else a_id)


# ------------------------------------------------- leagues + tournaments

async def _entrants(contract: str, event_id: int) -> list[int]:
    out = await call(contract, "get_entrants", u256(event_id))
    return [join_u256(out, i) for i in range(1, len(out), 2)]


async def league_room(league_id: int) -> tuple[int, int, list[int]]:
    """(start_time, end_time, entrants)"""
    league = get_settings().starknet_league
    r = await call(league, "rooms", u256(league_id))
    return r[4], r[5], await _entrants(league, league_id)


async def submit_standings(league_id: int, top3: list[int], s_hash: bytes) -> str:
    return await invoke(get_settings().starknet_league, "submit_standings", [
        *u256(league_id), *(f for a in top3 for f in u256(a)),
        *u256(int.from_bytes(s_hash, "big"))])


async def resolve_tournament(tid: int) -> None:
    contract = get_settings().starknet_tournament
    t = await call(contract, "tournaments", u256(tid))
    if t[7] != 2:  # only Started tournaments need a podium
        return
    async with SessionLocal() as db:
        existing = await db.get(TournamentRecord, tid)
        if existing and existing.status == "resolved":
            return
    seed, ids = join_u256(t, 5), await _entrants(contract, tid)
    record = run_tournament(seed, {i: await fighter(i) for i in ids})
    b_hash, podium = bracket_hash(record), record["podium"]
    tx = await invoke(contract, "submit_podium", [
        *u256(tid), *(f for k in ("first", "second", "third") for f in u256(podium[k])),
        *u256(int.from_bytes(b_hash, "big"))])
    await save_tournament(tid, seed, ids, record, b_hash, tx)
