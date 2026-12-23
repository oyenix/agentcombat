"""Base/Starknet integration: signatures, event decoding, purchase credits.

Offline — no RPC needed.
"""

import asyncio
import os
import sys
import tempfile
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
_dir = tempfile.mkdtemp()
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_dir}/t.db"
os.environ["NETWORK"] = "base"

from eth_account import Account
from eth_account.messages import encode_defunct
from fastapi import HTTPException
from sqlalchemy import func, select
from starknet_py.hash.selector import get_selector_from_name as selector
from starknet_py.utils.typed_data import TypedData

from app.chain import auth, starknet_client
from app.chain.listener import grant_purchase
from app.chain.starknet_game import decode_minted
from app.config import get_settings
from app.database import SessionLocal, engine, init_db
from app.models import InventoryItem

WALLET = "0x" + "66".zfill(64)


async def status_of(coro) -> int:
    try:
        await coro
        return 200
    except HTTPException as e:
        return e.status_code


async def test_base_signature():
    acct, msg = Account.create(), "agent-arena:market:claim"
    sig = acct.sign_message(encode_defunct(text=msg)).signature.to_0x_hex()
    assert await status_of(auth.verify_signature(acct.address, sig, msg)) == 200
    assert await status_of(auth.verify_signature(acct.address, sig, msg + "x")) == 403
    assert await status_of(auth.verify_signature(acct.address, "0x00", msg)) == 401
    print("PASS base signature")


async def test_starknet_signature():
    # Reference hash computed with starknet.js — the wallet signs this value.
    msg = "agent-arena:market:equip:123456:av_ranger_gold"
    account = 0x066F362B55A15E3C0B552070D57430C7E7A8672EE2CD086FB7FCEE4EAAA3DE50
    digest = 0x6D6BBE46F9AD3EFA71A745DC8642383637D76CB4F99EA902B4A636879C9BC56
    assert TypedData.from_dict(auth.action_typed_data(msg)).message_hash(account) == digest

    calls = []

    async def fake_call(contract, fn, data):
        calls.append((contract, fn, data))
        return [auth._VALID if data[0] == digest else 0]

    real, starknet_client.call = starknet_client.call, fake_call
    get_settings().network = "starknet"
    try:
        assert await status_of(auth.verify_signature(hex(account), "0x1,0x2", msg)) == 200
        assert calls[-1] == (account, "is_valid_signature", [digest, 2, 1, 2])
        assert await status_of(auth.verify_signature(hex(account), "0x1,0x2", "other")) == 403
        assert await status_of(auth.verify_signature(hex(account), "junk", msg)) == 403
    finally:
        starknet_client.call = real
        get_settings().network = "base"
    print("PASS starknet signature")


def test_decode_minted():
    ev = SimpleNamespace(
        keys=[selector("AgentMinted"), 7, 0, 0x66],
        data=[0, int.from_bytes(b"Cyber Blob", "big"), 10, 2, 41, 52, 63, 84],
    )
    a = decode_minted(ev)
    assert (a["token_id"], a["owner"], a["name"]) == (7, WALLET, "Cyber Blob")
    assert (a["personality"], a["attack"], a["intelligence"]) == (2, 41, 84)
    # 31 bytes or more spills into a full word
    ev.data = [1, int.from_bytes(b"A" * 31, "big"), int.from_bytes(b"B", "big"), 1, 0, 1, 2, 3, 4]
    assert decode_minted(ev)["name"] == "A" * 31 + "B"
    print("PASS mint event decoding")


async def test_purchase_credited_once():
    async def count(item):
        async with SessionLocal() as db:
            return (await db.execute(select(func.count()).select_from(InventoryItem).where(
                InventoryItem.item_id == item))).scalar()

    for _ in range(2):  # same event seen twice, e.g. after a restart
        await grant_purchase(WALLET, "boost_str", "0xaa:0")
    assert await count("boost_str") == 1
    await grant_purchase(WALLET, "boost_str", "0xbb:0")  # boosts stack
    assert await count("boost_str") == 2
    await grant_purchase(WALLET, "av_voltex", "0xcc:0")
    await grant_purchase(WALLET, "av_voltex", "0xdd:0")  # skins don't
    assert await count("av_voltex") == 1
    print("PASS purchases credited once")


def test_both_chains_one_server():
    from fastapi.testclient import TestClient
    from app import main as base
    import app_starknet.combat.rooms as sn_rooms
    import app_starknet.config as sn_config
    import app_starknet.database as sn_db
    from app.combat import rooms

    assert get_settings().network == "base" == os.environ["NETWORK"]
    assert sn_config.get_settings().network == "starknet"
    assert sn_config.get_settings().database_schema == "game_starknet"
    assert sn_db.engine.url != engine.url
    assert sn_rooms.manager is not rooms.manager

    origin = {"Origin": "http://localhost:3000"}
    c = TestClient(base.app)  # no lifespan: stays offline
    assert c.get("/health").json()["network"] == "base"
    r = c.get("/starknet/health", headers=origin)
    assert r.json()["network"] == "starknet"
    assert len(r.headers.get_list("access-control-allow-origin")) == 1
    with c.websocket_connect("/starknet/ws/combat/pvp?wallet=0xa") as ws:
        assert ws.receive_json()["kind"] == "error"
    print("PASS both chains from one server")


async def main():
    await init_db()
    await test_base_signature()
    await test_starknet_signature()
    test_decode_minted()
    await test_purchase_credited_once()
    await engine.dispose()
    await asyncio.to_thread(test_both_chains_one_server)
    print("\nAll network tests passed.")


if __name__ == "__main__":
    asyncio.run(main())
