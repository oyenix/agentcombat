"""Agents learning from their owners: storage, training, and who may teach.

The model itself is in combat/mind.py. A fight teaches an agent only if the
player proved they own its wallet, because league matches with prizes are
fought with what it learned: otherwise anyone could teach someone else's agent
to lose. They prove it by signing `teach_message` once per device.
"""

from __future__ import annotations

import asyncio
import logging
import time

from fastapi import HTTPException
from sqlalchemy import delete, select

from .chain.auth import verify_signature
from .combat.mind import FULL_AT, KEEP, VERSION, Lesson, Mind, train
from .database import SessionLocal
from .models import AgentLesson, AgentMind

log = logging.getLogger("arena.learning")

#: longest a teaching signature may last
TEACH_MAX_S = 31 * 24 * 3600

_training = asyncio.Lock()          # one agent at a time: fights share this CPU
_tasks: set[asyncio.Task] = set()   # asyncio keeps only weak references
_proven: set[tuple[str, str, int]] = set()


def teach_message(expires: int) -> str:
    return f"agent-arena:teach:{expires}"


async def may_teach(wallet: str, msg: dict) -> bool:
    """Is this {"signature", "expires"} the wallet's own, and still good?"""
    signature, expires = msg.get("signature"), msg.get("expires")
    if not (wallet and isinstance(signature, str) and type(expires) is int
            and time.time() < expires <= time.time() + TEACH_MAX_S):
        return False
    key = (wallet, signature, expires)
    if key in _proven:
        return True
    try:
        await verify_signature(wallet, signature, teach_message(expires))
    except HTTPException:
        return False
    except Exception:
        log.exception("Could not check a teaching signature")
        return False
    if len(_proven) > 5000:
        _proven.clear()
    _proven.add(key)
    return True


async def mind_row(db, agent_id: int) -> AgentMind:
    row = await db.get(AgentMind, agent_id)
    if row is None:
        row = AgentMind(agent_id=agent_id, version=VERSION, fights=0, learned=0, style={},
                        plays_league=False, held=0, fell=0)
        db.add(row)
    return row


async def load_mind(agent_id: int | None) -> Mind | None:
    if agent_id is None:
        return None
    async with SessionLocal() as db:
        row = await db.get(AgentMind, agent_id)
    if row is None or not row.weights or row.version != VERSION:
        return None
    return Mind.unpack(row.weights, row.learned)


async def learn(agent_id: int, lesson: Lesson) -> dict | None:
    """Keep this fight and retrain in the background. Returns what to tell the
    player, or None if there was too little in it to learn from."""
    if not lesson.worth_it:
        return None
    packed, style = lesson.pack(), lesson.style()
    async with SessionLocal() as db:
        row = await mind_row(db, agent_id)
        row.fights += 1
        db.add(AgentLesson(agent_id=agent_id, version=VERSION, samples=packed, style=style))
        await db.commit()
        fights = row.fights
    task = asyncio.create_task(retrain(agent_id))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return {"fights": fights, "full_at": FULL_AT}


async def retrain(agent_id: int) -> None:
    try:
        async with _training:
            async with SessionLocal() as db:
                rows = (await db.execute(
                    select(AgentLesson)
                    .where(AgentLesson.agent_id == agent_id, AgentLesson.version == VERSION)
                    .order_by(AgentLesson.id.desc()).limit(KEEP))).scalars().all()[::-1]
            if not rows:
                return
            mind = await asyncio.to_thread(train, [r.samples for r in rows])
            if mind is None:
                return
            async with SessionLocal() as db:
                row = await mind_row(db, agent_id)
                row.weights, row.version, row.learned = mind.pack(), VERSION, len(rows)
                row.style = {k: sum(r.style.get(k, 0) for r in rows) for k in rows[-1].style}
                await db.execute(delete(AgentLesson).where(
                    AgentLesson.agent_id == agent_id, AgentLesson.id < rows[0].id))
                await db.commit()
    except Exception:
        log.exception("Training agent %s failed; its next fight tries again", agent_id)


def describe(row: AgentMind | None) -> dict:
    """An agent's learning, for the site. Averages are null until there is
    something to average."""
    s = (row and row.style) or {}
    per = lambda a, b: s[a] / s[b] if s.get(b) else None
    swings = s.get("light", 0) + s.get("heavy", 0)
    guards = s.get("defend", 0) + s.get("jump", 0)
    return {
        "fights": row.fights if row else 0,
        "full_at": FULL_AT,
        "trained": bool(row and row.weights and row.version == VERSION),
        "plays_league": bool(row and row.plays_league),
        "held": row.held if row else 0,
        "fell": row.fell if row else 0,
        "style": None if not s else {
            "attacks_per_10s": swings / s["ms"] * 10_000 if s["ms"] else 0,
            "kick_share": s["heavy"] / swings if swings else None,
            "answers": per("answered", "faced"),
            "lead_ms": per("lead_ms", "answered"),
            "jump_share": s["jump"] / guards if guards else None,
            "parries": s["parry"],
            "super_wait_ms": per("super_wait_ms", "super_waits"),
        },
    }
