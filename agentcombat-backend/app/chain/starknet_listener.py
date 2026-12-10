"""Mirrors Starknet AgentMinted events into this instance's database.

Run the API with NETWORK=starknet and its OWN DATABASE_URL.
"""
import asyncio
import logging
import os

import httpx
from eth_utils import keccak

from ..database import SessionLocal
from ..models import AgentCache
from . import starknet_pvp as pvp
from . import starknet_solo as solo

log = logging.getLogger(__name__)
NFT = os.getenv("STARKNET_AGENT_NFT", "0x014019c349cfe4fc1684faa7bd0e244fd0f5bb02f6295f9f7eef6de92035ae3b")
MINTED = hex(int.from_bytes(keccak(text="AgentMinted"), "big") & ((1 << 250) - 1))


def decode(event: dict) -> dict:
    keys = [int(k, 16) for k in event["keys"]]
    data = [int(d, 16) for d in event["data"]]
    n = data[0]
    raw = b"".join(w.to_bytes(31, "big") for w in data[1 : 1 + n])
    raw += data[1 + n].to_bytes(data[2 + n], "big")
    personality, attack, defense, speed, intelligence = data[3 + n : 8 + n]
    return dict(
        token_id=keys[1] + (keys[2] << 128),
        owner=f"0x{keys[3]:064x}",
        name=raw.decode("utf-8", "replace")[:32],
        personality=personality, attack=attack, defense=defense,
        speed=speed, intelligence=intelligence,
    )


async def run_starknet_listener() -> None:
    url = os.environ["STARKNET_RPC_URL"]
    start = int(os.getenv("STARKNET_DEPLOY_BLOCK", "0"))
    async with httpx.AsyncClient(timeout=30) as http:
        while True:
            try:
                token = None
                while True:
                    flt = {"from_block": {"block_number": start}, "to_block": "latest",
                           "address": NFT, "keys": [[MINTED]], "chunk_size": 100}
                    if token:
                        flt["continuation_token"] = token
                    res = await http.post(url, json={"jsonrpc": "2.0", "id": 1,
                                          "method": "starknet_getEvents", "params": {"filter": flt}})
                    page = res.json()["result"]
                    async with SessionLocal() as db:
                        for ev in page["events"]:
                            a = decode(ev)
                            if await db.get(AgentCache, a["token_id"]) is None:
                                db.add(AgentCache(**a))
                        await db.commit()
                    token = page.get("continuation_token")
                    if not token:
                        break
                res = await http.post(url, json={"jsonrpc": "2.0", "id": 2, "method": "starknet_getEvents",
                    "params": {"filter": {"from_block": {"block_number": start}, "to_block": "latest",
                               "address": hex(solo.SOLO), "keys": [[hex(solo.selector("SoloPlayed"))]],
                               "chunk_size": 1000}}})
                for ev in res.json()["result"]["events"]:
                    await solo.index_played(ev)
                await solo.retry_unsettled()
                names = [hex(solo.selector(n)) for n in ("ChallengeAccepted", "QuickMatchStarted")]
                res = await http.post(url, json={"jsonrpc": "2.0", "id": 3, "method": "starknet_getEvents",
                    "params": {"filter": {"from_block": {"block_number": start}, "to_block": "latest",
                               "address": hex(pvp.ARENA), "keys": [names], "chunk_size": 1000}}})
                for ev in res.json()["result"]["events"]:
                    try:
                        await pvp.resolve(int(ev["keys"][1], 16))
                    except Exception:
                        log.exception("battle resolve failed")
            except Exception:
                log.exception("Starknet sync failed; retrying")
            await asyncio.sleep(15)
