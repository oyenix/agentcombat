"""League matches between trained agents.

A fixture is a real fight on the live engine with both agents playing from
what they learned, whether or not their owners are there. It runs without a
clock, in steps of STEP_MS, and its log keeps the seed, both fighters and
every input. Feeding those to the engine again gives the same fight, so a
match can be watched later and checked by anyone.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Iterator
from dataclasses import asdict
from datetime import datetime, timezone

from sqlalchemy import select, update

from .combat.engine import CombatMatch
from .combat.bot_ai import BotController
from .combat.mind import MindController
from .database import SessionLocal
from .engine.agent_engine import FighterState, Personality
from .engine.league import fixture_seed
from .models import AgentMind, Fixture, LeagueRecord

log = logging.getLogger("arena.league")

STEP_MS = 50
INPUTS = ("attack", "defend", "jump", "skill", "super", "move")

#: An owner's unplayed matches are left to them until this much of the league
#: has gone by, so they can keep training or play when they like.
OWNER_SHARE = 0.75
CHECK_EVERY_S = 60


def _stats_out(s: FighterState) -> dict:
    d = asdict(s)
    d["personality"] = int(s.personality)
    return d


def _stats_in(d: dict) -> FighterState:
    return FighterState(**{**d, "personality": Personality(d["personality"]),
                           "memory_vs_opponent": tuple(d["memory_vs_opponent"])})


def fight(seed: int, a, b) -> dict:
    """Play a whole match between two Corners. Returns its log."""
    m = CombatMatch(a.stats, b.stats, seed=seed, mods_a=a.mods, mods_b=b.mods)
    inputs: list[list] = []
    step = 0

    def record(name: str) -> None:
        call = getattr(m, f"input_{name}")

        def wrapped(who, *args):
            if name != "move" or m.f[who].move_dir != args[0]:
                inputs.append([step, who, INPUTS.index(name), *args])
            return call(who, *args)
        setattr(m, f"input_{name}", wrapped)

    for name in INPUTS:
        record(name)
    pilots = [
        MindController(m, i, c.mind, seed=seed + i) if c.mind
        else BotController(m, i, seed=seed + i)
        for i, c in enumerate((a, b))
    ]
    while not m.over:
        m.tick(STEP_MS)
        for p in pilots:
            p.update()
        step += 1

    side = lambda c, f: {"token_id": c.agent_id, "name": c.stats.name,
                         "final_hp": f.hp, "max_hp": f.max_hp}
    return {
        "mode": "agents",
        "seed": str(seed),
        "winner": (a, b)[m.winner].agent_id,
        "win_reason": m.win_reason,
        "duration_ms": round(m.t),
        "agent_a": side(a, m.f[0]),
        "agent_b": side(b, m.f[1]),
        "corners": [{"stats": _stats_out(c.stats), "fighter": c.fighter, "mods": c.mods,
                     "learned_fights": c.mind.fights if c.mind else 0} for c in (a, b)],
        "inputs": inputs,
    }


def replay(record: dict) -> Iterator[CombatMatch]:
    """The same match again, yielding it after every step."""
    a, b = record["corners"]
    m = CombatMatch(_stats_in(a["stats"]), _stats_in(b["stats"]), seed=int(record["seed"]),
                    mods_a=a["mods"], mods_b=b["mods"])
    todo = iter(record["inputs"])
    nxt = next(todo, None)
    step = 0
    while not m.over:
        m.tick(STEP_MS)
        yield m
        while nxt is not None and nxt[0] == step:
            getattr(m, f"input_{INPUTS[nxt[2]]}")(nxt[1], *nxt[3:])
            nxt = next(todo, None)
        step += 1


def still_true(record: dict) -> bool:
    """Does today's engine still play this match to the recorded result? Not
    after the fight rules have been changed."""
    m = None
    for m in replay(record):
        pass
    ends = [record[k] for k in ("agent_a", "agent_b")]
    return m is not None and ends[m.winner]["token_id"] == record["winner"] \
        and [f.hp for f in m.f] == [e["final_hp"] for e in ends]


async def play_fixture(league_id: int, idx: int, corner: Callable) -> dict | None:
    """Play one pending fixture and store it. None if it can't be played, or
    someone else just did."""
    async with SessionLocal() as db:
        league = await db.get(LeagueRecord, league_id)
        f = (await db.execute(select(Fixture).where(
            Fixture.league_id == league_id, Fixture.idx == idx))).scalar_one_or_none()
    if league is None or f is None or f.status != "pending":
        return None
    a, b = await corner(f.initiator), await corner(f.opponent)
    if a is None or b is None:
        return None
    record = await asyncio.to_thread(
        fight, fixture_seed(int(league.seed), a.agent_id, b.agent_id), a, b)
    left = [record[k]["final_hp"] / record[k]["max_hp"] for k in ("agent_a", "agent_b")]
    async with SessionLocal() as db:
        done = await db.execute(
            update(Fixture).where(Fixture.id == f.id, Fixture.status == "pending").values(
                status="played", winner=record["winner"], hp_diff=left[0] - left[1],
                log=record, played_at=datetime.now(timezone.utc)))
        await db.commit()
    return record if done.rowcount else None


_checked = 0.0


async def play_for_owners() -> None:
    """Send trained agents to the matches their owners haven't played, for
    owners who allowed it. Called every listener tick, before leagues close."""
    global _checked
    now = time.time()
    async with SessionLocal() as db:
        active = (await db.execute(
            select(LeagueRecord).where(LeagueRecord.status == "active"))).scalars().all()
    due = [l for l in active
           if now >= l.start_time + OWNER_SHARE * (l.end_time - l.start_time)]
    closing = any(now >= l.end_time for l in due)
    if not due or (now - _checked < CHECK_EVERY_S and not closing):
        return
    _checked = now
    # imported here: the combat router imports far more than a listener needs
    from .routers.combat import corner

    async with SessionLocal() as db:
        todo = (await db.execute(
            select(Fixture.league_id, Fixture.idx, Fixture.initiator)
            .join(AgentMind, AgentMind.agent_id == Fixture.initiator)
            .where(Fixture.league_id.in_([l.league_id for l in due]),
                   Fixture.status == "pending", AgentMind.plays_league,
                   AgentMind.weights.is_not(None)))).all()
    for league_id, idx, agent_id in todo:
        try:
            me = await corner(agent_id)
            if me is None or me.mind is None or not me.fighter:
                continue  # leagues need a fighter, whoever is playing
            if await play_fixture(league_id, idx, corner):
                log.info("League %s: agent %s played match %s for its owner",
                         league_id, agent_id, idx)
        except Exception:
            log.exception("League %s match %s could not be played", league_id, idx)
