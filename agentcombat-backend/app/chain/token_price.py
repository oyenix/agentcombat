"""USD spot price of the network's token: ETH on Base, STRK on Starknet."""

import asyncio
import logging
import time

import httpx

from ..config import get_settings

log = logging.getLogger("arena.price")

CACHE_TTL_S = 60.0
_price = 0.0
_checked_at: float | None = None


def _fetch(symbol: str) -> float:
    res = httpx.get(
        f"https://api.coinbase.com/v2/prices/{symbol}-USD/spot", timeout=10
    )
    res.raise_for_status()
    price = float(res.json()["data"]["amount"])
    if price <= 0:
        raise ValueError(f"bad {symbol} price: {price}")
    return price


async def get_token_price() -> float:
    """Cached for a minute. On failure returns the last known price, or 0
    when there is none — callers treat 0 as "no token price right now"."""
    global _price, _checked_at
    if _checked_at is None or time.monotonic() - _checked_at >= CACHE_TTL_S:
        _checked_at = time.monotonic()
        try:
            _price = await asyncio.to_thread(_fetch, get_settings().token_symbol)
        except Exception:
            log.exception("token price lookup failed; using last known price")
    return _price
