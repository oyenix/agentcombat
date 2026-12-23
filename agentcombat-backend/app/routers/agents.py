import asyncio
import logging
import time

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..chain.auth import verify_signature
from ..combat.abilities import ABILITIES
from ..combat.mind import VERSION
from ..config import get_settings
from ..database import get_db
from ..engine.agent_engine import FighterState, Personality
from ..engine.simulator import simulate
from ..learning import describe, mind_row
from ..models import AgentCache, AgentLoadout, AgentMind, InventoryItem
from ..schemas import AgentOut
from .combat import fights_as

log = logging.getLogger(__name__)
router = APIRouter(prefix="/agents", tags=["agents"])


def _to_fighter(a: AgentCache) -> FighterState:
    return FighterState(
        token_id=a.token_id,
        name=a.name,
        personality=Personality(a.personality),
        attack=a.attack,
        defense=a.defense,
        speed=a.speed,
        intelligence=a.intelligence,
        level=a.level,
    )


async def _with_skins(db: AsyncSession, agents: list[AgentCache]) -> list[dict]:
    """Attach the equipped loadout (avatar + perk) to each agent."""
    ids = [a.token_id for a in agents]
    loadouts: dict[int, AgentLoadout] = {}
    if ids:
        rows = (
            await db.execute(
                select(AgentLoadout).where(AgentLoadout.token_id.in_(ids))
            )
        ).scalars().all()
        loadouts = {r.token_id: r for r in rows}
    return [
        {**{c.name: getattr(a, c.name) for c in AgentCache.__table__.columns},
         "skin": getattr(loadouts.get(a.token_id), "skin", "") or "",
         "power": getattr(loadouts.get(a.token_id), "power", "") or ""}
        for a in agents
    ]


@router.get("", response_model=list[AgentOut])
async def list_agents(
    owner: str | None = None,
    limit: int = Query(50, le=200),
    db: AsyncSession = Depends(get_db),
):
    q = select(AgentCache).limit(limit)
    if owner:
        q = q.where(func.lower(AgentCache.owner) == owner.lower())
    agents = (await db.execute(q)).scalars().all()
    return await _with_skins(db, agents)


@router.get("/rivals")
async def rivals(wallet: str = "", db: AsyncSession = Depends(get_db)):
    """Other players' trained agents, which can be challenged at any time.
    Their owners need a fighter, as for all multiplayer."""
    rows = (await db.execute(
        select(AgentCache, AgentMind).join(AgentMind, AgentMind.agent_id == AgentCache.token_id)
        .where(AgentMind.weights.is_not(None), AgentMind.version == VERSION,
               func.lower(AgentCache.owner) != wallet.lower(),
               func.lower(AgentCache.owner).in_(
                   select(InventoryItem.wallet).where(InventoryItem.item_id.in_(list(ABILITIES)))))
        .order_by(AgentMind.updated_at.desc()).limit(60))).all()
    skins = {a["token_id"]: a["skin"] for a in await _with_skins(db, [a for a, _ in rows])}
    owned: dict[str, set[str]] = {}
    for w, item in (await db.execute(
            select(InventoryItem.wallet, InventoryItem.item_id)
            .where(InventoryItem.wallet.in_({a.owner.lower() for a, _ in rows}),
                   InventoryItem.item_id.in_(list(ABILITIES))))).all():
        owned.setdefault(w, set()).add(item)
    return [{"token_id": a.token_id, "name": a.name, "level": a.level,
             "skin": fights_as(skins[a.token_id], owned.get(a.owner.lower(), set())), "fights": m.fights, "held": m.held, "fell": m.fell}
            for a, m in rows]


@router.get("/{token_id}/mind")
async def get_mind(token_id: int, db: AsyncSession = Depends(get_db)):
    """What this agent has learned from its owner."""
    return describe(await db.get(AgentMind, token_id))


class LeaguePlayBody(BaseModel):
    wallet: str
    on: bool
    at: int  # unix seconds; part of the signed message, so it can't be reused
    signature: str


@router.post("/{token_id}/mind/league")
async def set_league_play(token_id: int, body: LeaguePlayBody,
                          db: AsyncSession = Depends(get_db)):
    """Let the agent play league matches its owner hasn't, or stop it."""
    agent = await db.get(AgentCache, token_id)
    if agent is None or agent.owner.lower() != body.wallet.lower():
        raise HTTPException(403, "Not your agent")
    if abs(time.time() - body.at) > 600:
        raise HTTPException(400, "This request has expired. Try again.")
    await verify_signature(body.wallet, body.signature,
                           f"agent-arena:league-play:{token_id}:{int(body.on)}:{body.at}")
    row = await mind_row(db, token_id)
    row.plays_league = body.on
    await db.commit()
    return describe(row)


@router.get("/{token_id}", response_model=AgentOut)
async def get_agent(token_id: int, db: AsyncSession = Depends(get_db)):
    agent = await db.get(AgentCache, token_id)
    if agent is None:
        raise HTTPException(404, "Agent not found")
    return (await _with_skins(db, [agent]))[0]


@router.get("/{token_id}/preview")
async def preview_battle(
    token_id: int,
    opponent_id: int,
    seed: int = 0,
    db: AsyncSession = Depends(get_db),
):
    """Off-chain sparring: simulate a battle without touching the chain.
    This is the doc's Battle Training — test matchups, awards nothing.
    """
    a = await db.get(AgentCache, token_id)
    b = await db.get(AgentCache, opponent_id)
    if a is None or b is None:
        raise HTTPException(404, "Agent not found")
    return simulate(_to_fighter(a), _to_fighter(b), seed)


MAX_SYNC = 200  # agents read per call; anything older is picked up next time


def _base_agents(cached: set[int], refresh: list[int]) -> list[dict]:
    """Agents missing from the cache, plus the caller's own.

    Reads by token id rather than from event logs: public Base RPCs cap a
    log query at a few hundred blocks, which makes scanning history from
    the deploy block impractical.
    """
    from ..chain.client import get_contracts, get_w3

    nft = get_contracts(get_w3())[0]
    last = nft.functions.nextTokenId().call() - 1
    missing = [i for i in range(last, 0, -1) if i not in cached]
    out = []
    for token_id in [*refresh, *missing][:MAX_SYNC]:
        (st, name) = nft.functions.getAgent(token_id).call()
        atk, dfs, spd, intel, level, _w, _l, _xp, _lb, pers, _t = st
        out.append(dict(token_id=token_id, name=name, personality=pers,
                        attack=atk, defense=dfs, speed=spd, intelligence=intel,
                        level=level,
                        owner=nft.functions.ownerOf(token_id).call().lower()))
    return out


async def _starknet_agents(owner: str) -> list[dict]:
    from ..chain import starknet_game as game
    from ..chain.starknet_client import client

    head = await client().get_block_number()
    out = []
    for rec in await game.minted_agents(
        get_settings().starknet_deploy_block, head, owner
    ):
        live = await game.fighter(rec["token_id"])
        out.append({**rec, "attack": live.attack, "defense": live.defense,
                    "speed": live.speed, "intelligence": live.intelligence,
                    "level": live.level})
    return out


class SyncBody(BaseModel):
    owner: str


@router.post("/sync")
async def sync_from_chain(body: SyncBody, db: AsyncSession = Depends(get_db)):
    """Mirror agents straight from the chain.

    The listener only sees blocks while it is running, so a mint made while
    the backend was down never reaches the cache. The dashboard calls this
    when it looks empty (and after every mint) to backfill.
    """
    s = get_settings()
    owner = body.owner.lower()
    try:
        if s.is_starknet:
            found = await _starknet_agents(owner)
        else:
            if not (s.rpc_url and s.agent_nft_address):
                raise HTTPException(503, "Chain not configured")
            rows = (await db.execute(
                select(AgentCache.token_id, AgentCache.owner)
            )).all()
            found = await asyncio.to_thread(
                _base_agents,
                {r.token_id for r in rows},
                [r.token_id for r in rows if r.owner == owner],
            )
    except HTTPException:
        raise
    except Exception as exc:
        log.exception("Agent sync failed for %s", owner)
        raise HTTPException(502, f"Chain scan failed: {exc}")

    added = 0
    for rec in found:
        existing = await db.get(AgentCache, rec["token_id"])
        if existing is None:
            db.add(AgentCache(**rec))
            added += 1
        else:
            # Overwrite the whole row from chain, not just the owner. The
            # scan above already read live stats from the node, and a row
            # left over from an older deployment holds a different agent's
            # name and stats under the same token_id — reassigning only the
            # owner would hand that stranger's agent to this wallet.
            for k, v in rec.items():
                setattr(existing, k, v)
    await db.commit()
    return {"found": sum(r["owner"] == owner for r in found), "added": added}
