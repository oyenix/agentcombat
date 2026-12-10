import asyncio
import time

import httpx

URL = "https://api.coinbase.com/v2/prices/ETH-USD/spot"
_cache: tuple[float, float] | None = None


def fetch_eth_usd() -> float:
    global _cache
    if _cache and time.time() - _cache[1] < 60:
        return _cache[0]
    res = httpx.get(URL, timeout=10)
    res.raise_for_status()
    price = float(res.json()["data"]["amount"])
    _cache = (price, time.time())
    return price


async def get_eth_price() -> float:
    return await asyncio.to_thread(fetch_eth_usd)
