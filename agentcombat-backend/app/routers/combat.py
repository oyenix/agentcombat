"""Combat WebSocket endpoints — this IS solo mode.

Every fight needs an agent the wallet owns: without one the server refuses.

Free play: connect to
  /ws/combat/practice?wallet=0x..&agent_id=1&opponent=av_titan
    &bot_personality=2&difficulty=60
and fight a bot immediately. The match IS recorded: the wallet earns
achievement points every fight, and the agent's wins/losses/XP move.

Staked play: call SoloArena.play(agentId, botId) with a stake attached, then
connect with &game_id=<gameId>&wallet=&agent_id=. The result of THIS live
fight is what the server submits on-chain (submitResult) — win and the
contract pays 1.8x. Abandoned staked games are swept by the listener so
stakes never lock. The on-chain botId is only an escrow reference; the
opponent you actually fight is the tap AI with your own agent's stats. The
difficulty and style parameters only count in free play.

Rewards (wallet connected):
  win:  50 pts + score/10   loss: score/20   (see _award)
Fighters: &fighter=av_.. is one the wallet has bought or redeemed; without one
the agent fights plain in solo, and PvP and leagues are closed. Solo also takes who to fight
(&opponent=av_..). The `matched` message says who the opponent is.
Messages client -> server: {"type":"attack","heavy":bool} | {"type":"defend"}
  | {"type":"super"} | {"type":"move","dir":-1|0|1} | {"type":"jump"} | {"type":"skill"}
Messages server -> client: countdown / fight / state / result
The result message carries win_reason (ko|score|hp|tiebreak) and, when a
wallet was attached, a `reward` object.
"""

from __future__ import annotations

import asyncio
import logging
import random
import uuid
from dataclasses import dataclass, replace

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy import select

from ..config import get_settings
from ..database import SessionLocal
from ..engine.agent_engine import FighterState as ChainStats, Personality
from ..market.catalog import ITEM_BY_ID, avatar_mods, merge_mods
from ..league_play import STEP_MS, replay, still_true
from ..models import (AgentCache, AgentLoadout, CombatMatchRecord, Fixture,
                      InventoryItem, PlayerProgress, SoloGame)
from ..combat.abilities import ABILITIES
from ..combat.rooms import Room, manager
from ..combat.matchmaker import Seat, matchmaker, set_on_finish
from ..combat.coach import Coach
from ..combat.mind import Mind, MindController
from ..learning import learn, load_mind, may_teach, mind_row

log = logging.getLogger("arena.combat")

router = APIRouter(tags=["combat"])

WIN_BONUS = 50
LOSS_DIVISOR = 20
WIN_DIVISOR = 10
XP_WIN = 40
XP_LOSS = 10
XP_PER_LEVEL = 100


#: Staked games that have had their fight. One stake buys one fight: without
#: this a player could open the same game in several tabs, stall the losing
#: ones and let a win settle first. In memory like the rooms themselves, so a
#: restart that kills a fight also lets the player fight it again.
_fought: set[int] = set()

#: who the player trains as; the skill lesson needs a skill
TRAINING_FIGHTER = "av_voltex"


def _mods(fighter: str, perk: str = "") -> dict:
    """What a fighter brings to a match: its stats, its ability, and the
    agent's equipped perk on top."""
    item = ITEM_BY_ID.get(perk) if perk else None
    mods = merge_mods(avatar_mods(fighter), item.power if item else None)
    if fighter in ABILITIES:
        mods["ability"] = fighter
    return mods


async def owned_fighters(wallet: str) -> set[str]:
    async with SessionLocal() as db:
        rows = await db.execute(
            select(InventoryItem.item_id).where(InventoryItem.wallet == wallet.lower()))
        return {i for i in rows.scalars() if i in ABILITIES}


async def _fighter_for(wallet: str, wanted: str, equipped: str) -> str:
    """Who a player's agent fights as: the fighter asked for or the equipped
    one, if this wallet has bought or redeemed it. "" is the plain minted
    agent, which everyone starts with."""
    owned = await owned_fighters(wallet)
    return next((f for f in (wanted, equipped) if f in owned), "")


@dataclass
class Corner:
    """An agent ready to fight on its own: everything its owner gives it."""

    agent_id: int
    owner: str
    stats: ChainStats
    fighter: str
    mods: dict
    mind: Mind | None


def fights_as(equipped: str, owned: set[str]) -> str:
    """The fighter an agent uses by itself: equipped, or its owner's strongest."""
    if equipped in owned:
        return equipped
    return max(owned, key=lambda f: ITEM_BY_ID[f].point_price, default="")


async def corner(agent_id: int) -> Corner | None:
    """The agent with its equipped fighter, or its owner's strongest one."""
    async with SessionLocal() as db:
        cached = await db.get(AgentCache, agent_id)
        loadout = await db.get(AgentLoadout, agent_id)
    if cached is None:
        return None
    owner = cached.owner.lower()
    owned = await owned_fighters(owner)
    fighter = fights_as((loadout and loadout.skin) or "", owned)
    return Corner(agent_id, owner, await _from_cache(agent_id), fighter,
                  _mods(fighter, (loadout and loadout.power) or ""), await load_mind(agent_id))


def _house_fighter(mine: str, staked: bool, wanted: str = "") -> str:
    """The opponent the player asked for, or anyone. With money on it the
    house only sends someone at least as strong as the player's fighter, so
    nobody can stake against a pushover."""
    pool = list(ABILITIES)
    if staked and mine in ABILITIES:
        pool = [f for f in pool
                if ITEM_BY_ID[f].point_price >= ITEM_BY_ID[mine].point_price]
    return wanted if wanted in pool else random.choice(pool)


def _house_match(me: ChainStats) -> ChainStats:
    """The opponent when money is on the fight: the player's own agent, stat
    for stat. Nothing here comes from the client, so nobody can stake against
    a pushover."""
    return replace(me, token_id=2, name="The House",
                   personality=random.choice(list(Personality)))


def _synthetic(name: str, personality: int, power: int, token_id: int) -> ChainStats:
    """A test fighter for practice mode. power 40..90 sets all stats."""
    p = max(40, min(90, power))
    return ChainStats(
        token_id=token_id,
        name=name,
        personality=Personality(personality % 3),
        attack=p, defense=p, speed=p, intelligence=p,
        level=1,
        tier=1,
    )


async def _from_cache(agent_id: int) -> ChainStats | None:
    async with SessionLocal() as db:
        a = await db.get(AgentCache, agent_id)
        if a is None:
            return None
        return ChainStats(
            token_id=a.token_id,
            name=a.name,
            personality=Personality(a.personality),
            attack=a.attack, defense=a.defense,
            speed=a.speed, intelligence=a.intelligence,
            level=a.level,
            tier=1,
        )


async def _submit_solo(game_id: int, won: bool, m_hash: bytes) -> str:
    """Send the result to this network's SoloArena. Both paths wait for the
    receipt and raise on revert, so returning means the payout happened."""
    if get_settings().is_starknet:
        from ..chain.starknet_game import submit_solo

        return await submit_solo(game_id, won, m_hash)

    def _send() -> str:
        from ..chain.client import get_contracts, get_w3
        from ..chain.listener import _send_tx

        w3 = get_w3()
        solo = get_contracts(w3)[4]
        if solo is None:
            raise RuntimeError("SOLO_ARENA_ADDRESS not configured")
        return _send_tx(w3, solo.functions.submitResult(game_id, won, m_hash))

    return await asyncio.to_thread(_send)


async def _settle_stake(room: Room) -> dict:
    """Submit this live fight's outcome for the staked SoloArena game.

    Order matters here. The result is written to the DB as `unsettled`
    BEFORE the chain is touched, so that if the tx fails — or this
    process dies mid-submit — the outcome the player actually earned is
    already durable and the listener's retry loop can finish the job.
    Submitting first and recording afterwards loses the result on every
    failure path, which is how a real win turns into "wait an hour and
    reclaim your own stake".
    """
    m = room.match
    won = m.winner == 0
    async with SessionLocal() as db:
        g = await db.get(SoloGame, room.solo_game_id)
        if g is None or g.status != "pending":
            return {}
        stake_wei = g.stake_wei
    result_log = m.result_log()

    from ..chain.signer import moves_hash as _mh
    m_hash = _mh(result_log)
    payout = str(int(stake_wei) * 18 // 10) if won else "0"

    # 1. persist the earned outcome first — this is the retry's input
    async with SessionLocal() as db:
        g = await db.get(SoloGame, room.solo_game_id)
        g.status = "unsettled"
        g.player_won = won
        g.moves = result_log
        g.moves_hash = "0x" + m_hash.hex().removeprefix("0x")
        await db.commit()

    try:
        tx_hash = await _submit_solo(room.solo_game_id, won, m_hash)
    except Exception as e:
        log.exception(
            "STAKE SETTLEMENT FAILED for solo game %s (won=%s, stake=%s). "
            "Result is saved as 'unsettled'; the listener will keep retrying. "
            "Most common cause: the game-server account is out of gas.",
            room.solo_game_id, won, stake_wei,
        )
        return {"stake": {"won": won, "settled": False,
                          "error": str(e)[:200],
                          "stake_wei": stake_wei,
                          "payout_wei": payout}}

    # 2. only now is it genuinely resolved on-chain
    async with SessionLocal() as db:
        g = await db.get(SoloGame, room.solo_game_id)
        g.status = "resolved"
        g.tx_hash = tx_hash
        await db.commit()

    return {"stake": {"won": won, "settled": True, "tx_hash": tx_hash,
                      "stake_wei": stake_wei, "payout_wei": payout}}


async def _learn(room: Room) -> dict[str, dict]:
    """Teach each player's agent from the fight they just played, if they
    showed the agent is theirs. slot -> what to tell them."""
    out = {}
    for slot, check in room.taught.items():
        agent_id = room.agent_ids.get(slot)
        lesson = room.lessons.get(slot)
        if agent_id is None or lesson is None:
            continue
        try:
            if await check:
                out[str(slot)] = {"lesson": await learn(agent_id, lesson)}
        except Exception:  # the fight's own result must still go out
            log.exception("Agent %s could not learn from this fight", agent_id)
    return out


def _on_message(room: Room, slot: int, wallet: str, msg: dict) -> bool:
    """True if this was the client's proof that it may teach its agent."""
    if msg.get("type") != "teach":
        return False
    if slot in room.players() and slot not in room.taught:
        room.taught[slot] = asyncio.create_task(may_teach(wallet, msg))
    return True


async def _finish_solo(room: Room) -> dict:
    return {**await _award(room), **(await _learn(room)).get("0", {})}


async def _finish_spar(room: Room) -> dict:
    """Against your own agent: it learns, but nothing is won or lost."""
    return (await _learn(room)).get("0", {})


async def _finish_challenge(room: Room) -> dict:
    async with SessionLocal() as db:
        row = await mind_row(db, room.agent_ids[1])
        if room.match.winner == 1:
            row.held += 1
        else:
            row.fell += 1
        await db.commit()
    return await _finish_solo(room)


async def _finish_pvp(room: Room) -> dict:
    out = await _award_pvp(room)
    for slot, extra in (await _learn(room)).items():
        out.setdefault("by_slot", {}).setdefault(slot, {}).update(extra)
    return out


async def _award(room: Room) -> dict:
    """on_finish: record the match, grant rewards, settle any stake.
    Returns the payload merged into the result broadcast."""
    m = room.match
    extra: dict = {}
    if room.solo_game_id is not None:
        extra.update(await _settle_stake(room))
    if not room.wallet:
        return extra
    won = m.winner == 0
    my, opp = m.score(0), m.score(1)
    points = (WIN_BONUS + my // WIN_DIVISOR) if won else my // LOSS_DIVISOR

    async with SessionLocal() as db:
        prog = await db.get(PlayerProgress, room.wallet)
        if prog is None:
            prog = PlayerProgress(wallet=room.wallet, points=0, claimed=[])
            db.add(prog)
        prog.points += points

        leveled_up = False
        if room.agent_id is not None:
            agent = await db.get(AgentCache, room.agent_id)
            if agent is not None:
                if won:
                    agent.wins += 1
                else:
                    agent.losses += 1
                agent.experience += XP_WIN if won else XP_LOSS
                while agent.experience >= agent.level * XP_PER_LEVEL:
                    agent.experience -= agent.level * XP_PER_LEVEL
                    agent.level += 1
                    leveled_up = True

        db.add(CombatMatchRecord(
            wallet=room.wallet,
            agent_id=room.agent_id,
            won=won,
            win_reason=m.win_reason,
            my_score=my,
            opp_score=opp,
            points_awarded=points,
        ))
        await db.commit()
        total = prog.points

    extra["reward"] = {
        "points": points,
        "total_points": total,
        "won": won,
        "leveled_up": leveled_up,
    }
    return extra


def _agent_id(q) -> int | None:
    try:
        return int(q.get("agent_id") or "")
    except ValueError:
        return None


async def _load_player(wallet: str, agent_id: int | None):
    """(stats, equipped fighter, equipped perk) of an agent this wallet owns,
    or None.

    Ownership is checked here rather than trusted from the client: a
    forged agent_id would otherwise let anyone fight with someone else's
    maxed-out agent and its avatar bonuses.
    """
    if not wallet or agent_id is None:
        return None
    async with SessionLocal() as db:
        cached = await db.get(AgentCache, agent_id)
        if cached is None or cached.owner.lower() != wallet:
            return None
        loadout = await db.get(AgentLoadout, agent_id)
    stats = await _from_cache(agent_id)
    return stats, (loadout and loadout.skin) or "", (loadout and loadout.power) or ""


async def _refuse(ws: WebSocket, message: str) -> None:
    await ws.send_json({"kind": "error", "message": message})
    await ws.close()


NEEDS_AGENT = "Mint an agent first. You can only fight with an agent you own."
NEEDS_FIGHTER = "Leagues and multiplayer need a fighter. Redeem or buy one in the market first."


async def _award_pvp(room: Room) -> dict:
    """Record a live PvP result for BOTH players.

    Returns a `by_slot` payload so each player only ever sees their own
    points and level-ups on the result screen.
    """
    m = room.match
    out: dict[str, dict] = {}

    async with SessionLocal() as db:
        for slot in (0, 1):
            wallet = (room.wallets.get(slot) or "").lower()
            agent_id = room.agent_ids.get(slot)
            won = m.winner == slot
            my, opp = m.score(slot), m.score(1 - slot)
            points = (WIN_BONUS + my // WIN_DIVISOR) if won else my // LOSS_DIVISOR
            if not wallet:
                continue

            prog = await db.get(PlayerProgress, wallet)
            if prog is None:
                prog = PlayerProgress(wallet=wallet, points=0, claimed=[])
                db.add(prog)
            prog.points += points

            leveled_up = False
            if agent_id is not None:
                agent = await db.get(AgentCache, agent_id)
                if agent is not None:
                    if won:
                        agent.wins += 1
                    else:
                        agent.losses += 1
                    agent.experience += XP_WIN if won else XP_LOSS
                    while agent.experience >= agent.level * XP_PER_LEVEL:
                        agent.experience -= agent.level * XP_PER_LEVEL
                        agent.level += 1
                        leveled_up = True

            db.add(CombatMatchRecord(
                wallet=wallet, agent_id=agent_id, won=won,
                win_reason=m.win_reason, my_score=my, opp_score=opp,
                points_awarded=points,
            ))
            out[str(slot)] = {"reward": {
                "points": points, "total_points": prog.points,
                "won": won, "leveled_up": leveled_up,
            }}
        await db.commit()

    return {"by_slot": out} if out else {}


set_on_finish(_finish_pvp)


@router.websocket("/ws/combat/pvp")
async def pvp(ws: WebSocket):
    """Live player-vs-player. Two humans, one authoritative engine.

    Query: wallet, agent_id, and optionally room=<code> for a private
    match with a friend instead of the open queue.
    """
    await ws.accept()
    q = ws.query_params

    wallet = (q.get("wallet") or "").lower()
    if not wallet:
        await ws.send_json({"kind": "error", "message": "Connect your wallet to play PvP"})
        await ws.close()
        return

    agent_id = _agent_id(q)
    code = q.get("room") or ""

    player = await _load_player(wallet, agent_id)
    if player is None:
        await _refuse(ws, NEEDS_AGENT)
        return
    stats, equipped, perk = player
    fighter = await _fighter_for(wallet, q.get("fighter") or "", equipped)
    if not fighter:
        await _refuse(ws, NEEDS_FIGHTER)
        return
    seat = Seat(ws=ws, wallet=wallet, agent_id=agent_id, stats=stats,
                mods=_mods(fighter, perk), skin=fighter, name=stats.name)

    await ws.send_json({
        "kind": "queued",
        "private": bool(code),
        "code": code or None,
        "waiting": await matchmaker.waiting_count(),
    })

    try:
        paired = (await matchmaker.join_private(seat, code) if code
                  else await matchmaker.join_random(seat))
    except Exception:
        log.exception("PvP matchmaking failed")
        paired = None

    if paired is None:
        try:
            await ws.send_json({
                "kind": "no_match",
                "message": "No opponent found. Try again, or fight the house AI.",
            })
            await ws.close()
        except Exception:
            pass
        return

    room, slot = paired
    opponent = room.match.f[1 - slot].stats

    await ws.send_json({
        "kind": "matched",
        "you": slot,
        "opponent": {
            "name": opponent.name,
            "skin": room.skins.get(1 - slot, ""),
            "level": opponent.level,
        },
    })

    if (mind := await load_mind(agent_id)) is not None:
        room.minds[slot] = mind
    await manager.join(room, slot, ws)

    try:
        while True:
            msg = await ws.receive_json()
            if not _on_message(room, slot, wallet, msg):
                await manager.handle_input(room, slot, msg)
    except WebSocketDisconnect:
        await manager.leave(room, slot)
    except Exception:
        await manager.leave(room, slot)


@router.websocket("/ws/combat/replay")
async def watch_league_match(ws: WebSocket):
    """Show a league match again, exactly as the agents fought it."""
    await ws.accept()
    try:
        league_id, idx = (int(ws.query_params.get(k) or "") for k in ("league", "match"))
    except ValueError:
        return await _refuse(ws, "Match not found")
    async with SessionLocal() as db:
        f = (await db.execute(select(Fixture).where(
            Fixture.league_id == league_id, Fixture.idx == idx))).scalar_one_or_none()
    record = f.log if f is not None else {}
    if record.get("mode") != "agents":
        return await _refuse(ws, "Match not found")
    if not await asyncio.to_thread(still_true, record):
        return await _refuse(ws, "The fight rules have changed since this match, "
                                 "so it can't be shown again.")
    me, foe = record["corners"]
    try:
        await ws.send_json({"kind": "matched", "you": 0, "skin": me["fighter"],
                            "name": me["stats"]["name"], "opponent": {
                                "name": foe["stats"]["name"], "skin": foe["fighter"],
                                "level": foe["stats"]["level"]}})
        for n in (3, 2, 1):
            await ws.send_json({"kind": "countdown", "n": n})
            await asyncio.sleep(1)
        await ws.send_json({"kind": "fight"})
        due = asyncio.get_running_loop().time()
        for m in replay(record):
            # inputs land after a step, so their events go out with the next one
            await ws.send_json({"kind": "state", **m.snapshot()})
            m.events = []
            due += STEP_MS / 1000
            await asyncio.sleep(max(0, due - asyncio.get_running_loop().time()))
        await ws.send_json({"kind": "result", "winner": m.winner, "win_reason": m.win_reason,
                            "log": m.result_log()})
        await ws.close()
    except Exception:
        pass  # they stopped watching


@router.websocket("/ws/combat/practice")
async def practice(ws: WebSocket):
    await ws.accept()
    q = ws.query_params

    wallet = (q.get("wallet") or "").lower()
    agent_id = _agent_id(q)
    player = await _load_player(wallet, agent_id)

    # Staked solo: the game must be indexed, pending, and owned by this
    # wallet. The listener indexes SoloPlayed within ~2 blocks; retry
    # briefly to cover the race with the tx confirmation.
    training = q.get("tutorial") in ("1", "true", "yes")
    solo_game_id: int | None = None
    if player is None and (training or not q.get("game_id")):
        await _refuse(ws, NEEDS_AGENT)
        return
    # Fights with trained agents. Never with a stake on them: an agent that
    # plays by itself could be left to drain the prize pool.
    mode = q.get("mode") or ""
    if mode in ("spar", "watch", "challenge") and not training:
        if q.get("game_id"):
            await _refuse(ws, "Trained agents don't fight for stakes.")
            return
        await _agent_fight(ws, mode, wallet, agent_id, player)
        return
    if q.get("game_id") and not training:
        import asyncio as _aio

        gid = int(q["game_id"])
        for _ in range(12):
            async with SessionLocal() as db:
                g = await db.get(SoloGame, gid)
            if g is not None:
                break
            await _aio.sleep(1)
        if g is None or g.status != "pending":
            await ws.send_json({"kind": "error",
                                "message": "Staked game not found or already settled"})
            await ws.close()
            return
        if not wallet or g.player.lower() != wallet:
            await ws.send_json({"kind": "error",
                                "message": "This staked game belongs to another wallet"})
            await ws.close()
            return
        # no await between the check and the claim, or two tabs could both pass
        if gid in _fought:
            await ws.send_json({"kind": "error", "message":
                                "This stake already has its fight. If you left it, "
                                "the AI is finishing it for you."})
            await ws.close()
            return
        _fought.add(gid)
        solo_game_id = gid
        agent_id = g.agent_id  # the one that was staked, not one named later
        player = await _load_player(wallet, agent_id)

    if player is None:
        # Only a staked game gets here. The contract checked who owns the agent
        # when it took the money, so an agent we haven't indexed (or one sold
        # since) still gets its even fight. It just isn't credited.
        agent_id = None
        player = _synthetic("You", 0, 70, 1), "", ""
    me, equipped, perk = player
    fighter = await _fighter_for(wallet, q.get("fighter") or "", equipped)

    if solo_game_id is not None:
        bot = _house_match(me)
    else:
        bot = _synthetic(
            "Sparring Bot",
            int(q.get("bot_personality", 1)),
            int(q.get("difficulty", 60)),
            2,
        )

    if training:
        # Everyone learns on the same stats and kit: the lessons are timed for it.
        me = replace(_synthetic(me.name, 0, 72, 1), token_id=me.token_id)
        mods_a, mods_b = {"ability": TRAINING_FIGHTER}, {}
    else:
        staked = solo_game_id is not None
        house = _house_fighter(fighter, staked, q.get("opponent") or "")
        mods_a, mods_b = _mods(fighter, perk), _mods(house, perk if staked else "")
        try:
            await ws.send_json({"kind": "matched", "you": 0, "opponent": {
                "name": ITEM_BY_ID[house].name, "skin": house, "level": bot.level}})
        except Exception:
            # gone before the fight existed: the stake hasn't been used
            _fought.discard(solo_game_id)
            return

    room = manager.create(
        room_id=f"practice-{uuid.uuid4().hex[:8]}",
        a=me, b=bot, bot_slots=[1], mods_a=mods_a, mods_b=mods_b,
        on_finish=_finish_solo,
    )
    room.wallet = wallet
    room.agent_id = agent_id
    room.agent_ids = {0: agent_id}
    room.solo_game_id = solo_game_id
    # Training: attach the coach that freezes the fight at each teachable
    # moment. Nothing is recorded for a tutorial run.
    if training:
        room.coach = Coach()
        room.wallet = ""
        room.agent_id = None
    await _play(ws, room, wallet)


async def _agent_fight(ws: WebSocket, mode: str, wallet: str, agent_id: int, player) -> None:
    """spar: you against your own agent. watch: your agent against the house.
    challenge: you against someone else's agent, whether or not they're here."""
    q = ws.query_params
    me, equipped, perk = player
    mine = await corner(agent_id)
    fighter = await _fighter_for(wallet, q.get("fighter") or "", equipped) or mine.fighter
    mods = _mods(fighter, perk)

    if mode == "challenge":
        if not fighter:
            return await _refuse(ws, NEEDS_FIGHTER)
        try:
            foe = await corner(int(q.get("rival") or ""))
        except ValueError:
            foe = None
        if foe is None or foe.mind is None or not foe.fighter or foe.owner == wallet:
            return await _refuse(ws, "That agent can't be challenged right now.")
    else:
        foe = mine
        if mine.mind is None:
            return await _refuse(ws, "Your agent hasn't learned anything yet. "
                                     "Turn on learning and play a fight first.")

    if mode == "watch":
        level = int(q.get("difficulty", 60))
        house = _house_fighter(fighter, False, q.get("opponent") or "")
        b = _synthetic(ITEM_BY_ID[house].name, int(q.get("bot_personality", 1)), level, 2)
        mods_b, skin = _mods(house), house
    else:
        b, mods_b, skin = foe.stats, foe.mods, foe.fighter

    room = manager.create(
        room_id=f"{mode}-{uuid.uuid4().hex[:8]}", a=me, b=b, mods_a=mods, mods_b=mods_b,
        bot_slots=[1] if mode == "watch" else [],
        on_finish={"spar": _finish_spar, "challenge": _finish_challenge}.get(mode),
    )
    room.agent_ids = {0: agent_id, 1: foe.agent_id}
    if mode == "watch":
        room.mode = "watch"
        room.bots.append(MindController(room.match, 0, mine.mind))
    else:
        room.bots.append(MindController(room.match, 1, foe.mind))
    if mode == "challenge":  # points and XP, as for any free fight
        room.wallet, room.agent_id = wallet, agent_id
    try:
        await ws.send_json({"kind": "matched", "you": 0, "opponent": {
            "name": b.name, "skin": skin, "level": b.level}})
    except Exception:
        manager._cleanup(room)
        return
    await _play(ws, room, wallet)


async def _play(ws: WebSocket, room: Room, wallet: str) -> None:
    """Start a one-player room and pass on what the player does."""
    await manager.join(room, 0, ws)
    try:
        while True:
            msg = await ws.receive_json()
            if not _on_message(room, 0, wallet, msg):
                await manager.handle_input(room, 0, msg)
    except WebSocketDisconnect:
        await manager.leave(room, 0)
    except Exception:
        await manager.leave(room, 0)
