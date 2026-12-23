"""League rooms: live standings and async fixture play.

Playing a fixture requires a wallet signature from the initiator agent's
owner wallet over the message "agent-arena:play:{league_id}:{fixture_idx}"
— so only the real owner can play their fixtures, without needing any
session system.
"""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..chain.auth import verify_signature
from ..database import get_db
from ..engine.league import compute_standings
from ..league_play import play_fixture
from ..models import AgentCache, Fixture, LeagueRecord
from .combat import NEEDS_FIGHTER, corner, owned_fighters

router = APIRouter(prefix="/leagues", tags=["leagues"])


class PlayFixtureBody(BaseModel):
    wallet: str
    signature: str  # over "agent-arena:play:{league_id}:{idx}"


async def _fixtures_of(db: AsyncSession, league_id: int) -> list[Fixture]:
    return (
        (await db.execute(select(Fixture).where(Fixture.league_id == league_id)))
        .scalars()
        .all()
    )


def _fixture_dicts(fixtures: list[Fixture]) -> list[dict]:
    return [
        {
            "index": f.idx,
            "initiator": f.initiator,
            "opponent": f.opponent,
            "status": f.status,
            "winner": f.winner,
            "hp_diff": f.hp_diff,
            "watchable": (f.log or {}).get("mode") == "agents",
        }
        for f in fixtures
    ]


@router.get("")
async def list_leagues(
    limit: int = Query(20, le=100), db: AsyncSession = Depends(get_db)
):
    q = (
        select(LeagueRecord)
        .order_by(LeagueRecord.league_id.desc())
        .limit(limit)
    )
    rows = (await db.execute(q)).scalars().all()
    return [
        {
            "league_id": r.league_id,
            "status": r.status,
            "start_time": r.start_time,
            "end_time": r.end_time,
            "entrants": r.entrants,
        }
        for r in rows
    ]


@router.get("/{league_id}")
async def get_league(league_id: int, db: AsyncSession = Depends(get_db)):
    """Room + fixtures + LIVE standings (recomputed on every read while
    active; frozen copy stored at resolution)."""
    r = await db.get(LeagueRecord, league_id)
    if r is None:
        raise HTTPException(404, "League not found")
    fixtures = await _fixtures_of(db, league_id)
    live = compute_standings(r.entrants, _fixture_dicts(fixtures))
    return {
        "league_id": r.league_id,
        "status": r.status,
        "start_time": r.start_time,
        "end_time": r.end_time,
        "entrants": r.entrants,
        "fixtures": _fixture_dicts(fixtures),
        "standings": r.standings if r.status == "resolved" else live,
        "standings_hash": r.standings_hash,
        "tx_hash": r.tx_hash,
    }


@router.get("/{league_id}/fixtures/{agent_id}")
async def my_fixtures(
    league_id: int, agent_id: int, db: AsyncSession = Depends(get_db)
):
    """The fixtures this agent initiates — its 'home games' to play."""
    fixtures = await _fixtures_of(db, league_id)
    mine = [f for f in fixtures if f.initiator == agent_id]
    if not mine:
        raise HTTPException(404, "No fixtures for this agent in this league")
    return _fixture_dicts(mine)


@router.post("/{league_id}/fixtures/{idx}/play")
async def play_fixture_endpoint(
    league_id: int,
    idx: int,
    body: PlayFixtureBody,
    db: AsyncSession = Depends(get_db),
):
    """Play one of your fixtures. Async by design: the opponent's agent
    fights autonomously — its owner doesn't need to be online."""
    r = await db.get(LeagueRecord, league_id)
    if r is None or r.status != "active":
        raise HTTPException(400, "League is not active")
    now = int(datetime.now(timezone.utc).timestamp())
    if not (r.start_time <= now < r.end_time):
        raise HTTPException(400, "Outside the league window")

    fixture = (
        await db.execute(
            select(Fixture).where(
                Fixture.league_id == league_id, Fixture.idx == idx
            )
        )
    ).scalar_one_or_none()
    if fixture is None:
        raise HTTPException(404, "Fixture not found")
    if fixture.status != "pending":
        raise HTTPException(400, f"Fixture already {fixture.status}")

    # ---- auth: initiator agent's owner must sign the play request ----
    initiator_agent = await db.get(AgentCache, fixture.initiator)
    opponent_agent = await db.get(AgentCache, fixture.opponent)
    if initiator_agent is None or opponent_agent is None:
        raise HTTPException(404, "Agent not found")

    if body.wallet.lower() != initiator_agent.owner.lower():
        raise HTTPException(403, "Signer does not own the initiating agent")
    await verify_signature(
        body.wallet, body.signature, f"agent-arena:play:{league_id}:{idx}"
    )

    if not await owned_fighters(body.wallet):
        raise HTTPException(403, NEEDS_FIGHTER)

    # ---- both agents fight from what they learned; see league_play.py ----
    battle_log = await play_fixture(league_id, idx, corner)
    if battle_log is None:
        raise HTTPException(409, "This match has just been played")

    db.expire(fixture)  # it was stored in another session
    fixtures = await _fixtures_of(db, league_id)
    return {
        "fixture": idx,
        "battle": battle_log,
        "standings": compute_standings(r.entrants, _fixture_dicts(fixtures)),
    }
