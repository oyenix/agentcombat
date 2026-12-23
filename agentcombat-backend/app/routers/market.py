"""Achievement room + market.

Flow:
- GET  /market/achievements/{wallet}  -> earned/claimable/claimed + points
- POST /market/claim                  -> claim satisfied achievements (points)
- GET  /market/catalog                -> the item catalog + on-chain prices
- POST /market/redeem                 -> spend points on an item
- POST /market/equip                  -> equip a skin/power on an agent you own
- POST /market/apply-boost            -> consume a boost item -> on-chain stats

Token purchases (ETH on Base, STRK on Starknet) happen on the Shop contract; the listener grants them into
the same inventory. All owner checks are wallet-signature-authenticated
(see chain/auth.py: sign "agent-arena:market:{action}").
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import get_db
from ..chain.auth import verify_signature
from ..chain.token_price import get_token_price
from ..config import get_settings
from ..market.catalog import (
    ACHIEVEMENT_BY_ID,
    ACHIEVEMENTS,
    AVATAR_TIERS,
    CATALOG,
    ITEM_BY_ID,
    POINTS_PER_USD,
    avatar_power_rating,
    evaluate,
    evaluate_progress,
    token_price_wei,
    usd_price,
)
from ..models import AgentCache, AgentLoadout, InventoryItem, PlayerProgress

router = APIRouter(prefix="/market", tags=["market"])
log = logging.getLogger("arena.market")


async def _verify(wallet: str, signature: str, action: str) -> None:
    await verify_signature(wallet, signature, f"agent-arena:market:{action}")


def _sellable(item) -> bool:
    """The Starknet AgentNFT has no boost function, so a serum bought there
    could never be applied. Don't offer them on that network."""
    return not (item.kind == "boost" and get_settings().is_starknet)


async def _progress(db: AsyncSession, wallet: str) -> PlayerProgress:
    wallet = wallet.lower()
    p = await db.get(PlayerProgress, wallet)
    if p is None:
        p = PlayerProgress(wallet=wallet, points=0, claimed=[])
        db.add(p)
        await db.flush()
    return p


# ---------------------------------------------------------- achievements

@router.get("/achievements/{wallet}")
async def achievements(wallet: str, db: AsyncSession = Depends(get_db)):
    progress = await evaluate_progress(db, wallet)
    p = await _progress(db, wallet)
    await db.commit()
    return {
        "points": p.points,
        "achievements": [
            {
                "id": a.id,
                "name": a.name,
                "desc": a.desc,
                "points": a.points,
                "earned": progress.get(a.id, 0) >= a.target,
                "claimed": a.id in p.claimed,
                # progress payload for the bar
                "current": min(progress.get(a.id, 0), a.target),
                "target": a.target,
                "floor": a.floor,
                "unit": a.unit,
            }
            for a in ACHIEVEMENTS
        ],
    }


class ClaimBody(BaseModel):
    wallet: str
    signature: str  # over "agent-arena:market:claim"


@router.post("/claim")
async def claim(body: ClaimBody, db: AsyncSession = Depends(get_db)):
    await _verify(body.wallet, body.signature, "claim")
    earned = await evaluate(db, body.wallet)
    p = await _progress(db, body.wallet)
    new = [a for a in earned if a not in p.claimed]
    gained = sum(ACHIEVEMENT_BY_ID[a].points for a in new)
    p.claimed = [*p.claimed, *new]
    p.points += gained
    await db.commit()
    return {"claimed": new, "points_gained": gained, "points": p.points}


# ---------------------------------------------------------------- market

@router.get("/catalog")
async def catalog():
    """Items priced in points, USD and this network's token.
    1000 points == 1 USD; token price = USD / live spot price. A token
    price of 0 means the feed is down and only points can be used."""
    token_usd = await get_token_price()
    return {
        "points_per_usd": POINTS_PER_USD,
        "token_symbol": get_settings().token_symbol,
        "token_usd_price": token_usd,
        "items": [
            {
                "id": i.id,
                "kind": i.kind,
                "name": i.name,
                "desc": i.desc,
                "point_price": i.point_price,
                "usd_price": round(usd_price(i), 2),
                "token_price_wei": str(token_price_wei(i, token_usd)),
                "boost": i.boost,
                "power": i.power,
                # avatars are fighters now, not just outfits — ship the
                # numbers so the shop can show what the money buys
                "combat": i.combat,
                "tier": AVATAR_TIERS.get(i.id),
                "rating": avatar_power_rating(i) if i.kind == "skin" else None,
            }
            for i in CATALOG if _sellable(i)
        ],
    }


@router.get("/inventory/{wallet}")
async def inventory(wallet: str, db: AsyncSession = Depends(get_db)):
    rows = (
        (await db.execute(
            select(InventoryItem).where(InventoryItem.wallet == wallet.lower())
        )).scalars().all()
    )
    # Read only: creating the row here made two first requests at once collide.
    p = await db.get(PlayerProgress, wallet.lower())
    return {
        "points": p.points if p else 0,
        "items": [
            {"id": r.id, "item_id": r.item_id, "source": r.source,
             "consumed": r.consumed}
            for r in rows
        ],
    }


class RedeemBody(BaseModel):
    wallet: str
    item_id: str
    signature: str  # over "agent-arena:market:redeem:{item_id}"


@router.post("/redeem")
async def redeem(body: RedeemBody, db: AsyncSession = Depends(get_db)):
    item = ITEM_BY_ID.get(body.item_id)
    if item is None or item.point_price <= 0 or not _sellable(item):
        raise HTTPException(404, "Item not redeemable")
    await _verify(body.wallet, body.signature, f"redeem:{body.item_id}")
    p = await _progress(db, body.wallet)
    if p.points < item.point_price:
        raise HTTPException(400, f"Need {item.point_price} points, have {p.points}")
    # skins/powers are one-per-wallet; boosts stack
    if item.kind != "boost":
        # in redeem(), replace the owned query block:
        owned = (
            await db.execute(
                select(InventoryItem).where(
                    InventoryItem.wallet == body.wallet.lower(),
                    InventoryItem.item_id == item.id,
                ).limit(1)
            )
        ).scalar_one_or_none()
        if owned:
            raise HTTPException(400, "Already owned")
    p.points -= item.point_price
    db.add(InventoryItem(wallet=body.wallet.lower(), item_id=item.id, source="points"))
    await db.commit()
    return {"ok": True, "points": p.points}


class EquipBody(BaseModel):
    wallet: str
    token_id: int
    item_id: str  # skin or power; empty string = unequip
    signature: str  # over "agent-arena:market:equip:{token_id}:{item_id}"
    # Which slot an empty item_id clears. Defaults to "skin" purely for
    # backwards compatibility with the original call shape — without this
    # there was no way to take a power OFF an agent at all.
    slot: str = "skin"


@router.post("/equip")
async def equip(body: EquipBody, db: AsyncSession = Depends(get_db)):
    await _verify(body.wallet, body.signature, f"equip:{body.token_id}:{body.item_id}")
    agent = await db.get(AgentCache, body.token_id)
    if agent is None or agent.owner.lower() != body.wallet.lower():
        raise HTTPException(403, "Not your agent")

    loadout = await db.get(AgentLoadout, body.token_id) or AgentLoadout(
        token_id=body.token_id
    )
    moved_from: list[int] = []
    if body.item_id == "":
        if body.slot not in ("skin", "power"):
            raise HTTPException(400, "slot must be 'skin' or 'power'")
        setattr(loadout, body.slot, "")
    else:
        item = ITEM_BY_ID.get(body.item_id)
        if item is None or item.kind not in ("skin", "power"):
            raise HTTPException(404, "Not equippable")
        owned = (
            await db.execute(
                select(InventoryItem).where(
                    InventoryItem.wallet == body.wallet.lower(),
                    InventoryItem.item_id == item.id,
                ).limit(1)
            )
        ).scalar_one_or_none()
        if not owned:
            raise HTTPException(400, "You don't own this item")

        # ONE COPY, ONE AGENT.
        #
        # Avatars grant real combat stats now, so letting a single
        # purchased skin sit on every agent in a roster would mean buying
        # one Legendary and buffing the whole stable — the item would be
        # priced for one fighter and used by five. Equipping moves the
        # item: any other agent of this wallet wearing it is stripped
        # first, and the response says which, so the UI can explain it.
        slot = "skin" if item.kind == "skin" else "power"
        moved_from = await _release_item(db, body.wallet, item.id, slot, body.token_id)

        setattr(loadout, slot, item.id)

    db.add(loadout)
    await db.commit()
    return {
        "ok": True,
        "skin": loadout.skin,
        "power": loadout.power,
        "moved_from": moved_from if body.item_id else [],
    }


async def _release_item(
    db: AsyncSession, wallet: str, item_id: str, slot: str, keep_token_id: int
) -> list[int]:
    """Unequip `item_id` from every OTHER agent this wallet owns.

    Returns the token ids it was taken off, so the caller can tell the
    player where their avatar went instead of it silently vanishing from
    another agent.
    """
    rows = (
        await db.execute(
            select(AgentLoadout, AgentCache)
            .join(AgentCache, AgentCache.token_id == AgentLoadout.token_id)
            .where(
                AgentCache.owner == wallet.lower(),
                AgentLoadout.token_id != keep_token_id,
                getattr(AgentLoadout, slot) == item_id,
            )
        )
    ).all()

    moved: list[int] = []
    for loadout, _agent in rows:
        setattr(loadout, slot, "")
        db.add(loadout)
        moved.append(loadout.token_id)
    return moved


@router.get("/loadout/{token_id}")
async def loadout(token_id: int, db: AsyncSession = Depends(get_db)):
    l = await db.get(AgentLoadout, token_id)
    return {"skin": l.skin if l else "", "power": l.power if l else ""}


class BoostBody(BaseModel):
    wallet: str
    token_id: int
    inventory_id: int
    signature: str  # over "agent-arena:market:boost:{inventory_id}:{token_id}"


@router.post("/apply-boost")
async def apply_boost(body: BoostBody, db: AsyncSession = Depends(get_db)):
    """Consume a boost item: server sends AgentNFT.boostStats on-chain."""
    await _verify(
        body.wallet, body.signature,
        f"boost:{body.inventory_id}:{body.token_id}",
    )
    if get_settings().is_starknet:
        raise HTTPException(400, "Stat boosts aren't available on Starknet")
    inv = await db.get(InventoryItem, body.inventory_id)
    if inv is None or inv.wallet != body.wallet.lower() or inv.consumed:
        raise HTTPException(404, "Boost not available")
    item = ITEM_BY_ID.get(inv.item_id)
    if item is None or item.kind != "boost" or item.boost is None:
        raise HTTPException(400, "Not a boost")
    agent = await db.get(AgentCache, body.token_id)
    if agent is None or agent.owner.lower() != body.wallet.lower():
        raise HTTPException(403, "Not your agent")

    # on-chain write from the game-server account
    from ..chain.boosts import send_boost

    # Use the serum up before sending, so two clicks can't apply it twice.
    # It is given back if the transaction fails.
    claimed = await db.execute(
        update(InventoryItem)
        .where(InventoryItem.id == inv.id, InventoryItem.consumed.is_(False))
        .values(consumed=True)
    )
    await db.commit()
    if claimed.rowcount != 1:
        raise HTTPException(404, "Boost not available")
    try:
        tx_hash = await send_boost(body.token_id, item.boost)
    except Exception as e:
        log.exception("boost %s on agent %s failed", item.id, body.token_id)
        inv.consumed = False
        await db.commit()
        raise HTTPException(502, "Boost failed on-chain — your item was not used") from e

    atk, dfs, spd, intel = item.boost
    agent.attack += atk
    agent.defense += dfs
    agent.speed += spd
    agent.intelligence += intel
    inv.tx_hash = tx_hash
    await db.commit()
    return {"ok": True, "tx_hash": tx_hash}
