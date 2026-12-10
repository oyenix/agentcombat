"""Solo arena on Starknet: index SoloPlayed and settle results."""
import asyncio
import os

from sqlalchemy import select
from starknet_py.hash.selector import get_selector_from_name as selector
from starknet_py.net.account.account import Account
from starknet_py.net.client_models import Call
from starknet_py.net.full_node_client import FullNodeClient
from starknet_py.net.models import StarknetChainId
from starknet_py.net.signer.stark_curve_signer import KeyPair

from ..database import SessionLocal
from ..models import SoloGame

SOLO = int(os.getenv("STARKNET_SOLO_ARENA", "0x02fed8d9b047c40a07eb074ee61430bb150972d31562318892c249578b3c1e2e"), 16)
MASK = (1 << 128) - 1


def u256(v: int) -> list[int]:
    return [v & MASK, v >> 128]


async def index_played(ev: dict) -> None:
    k = [int(x, 16) for x in ev["keys"]]
    d = [int(x, 16) for x in ev["data"]]
    gid = k[1] + (k[2] << 128)
    async with SessionLocal() as db:
        if await db.get(SoloGame, gid):
            return
        db.add(SoloGame(game_id=gid, agent_id=k[3] + (k[4] << 128), bot_id=k[5] + (k[6] << 128),
                        player=f"0x{d[0]:064x}", stake_wei=str(d[1] + (d[2] << 128)), status="pending"))
        await db.commit()


async def submit_result(game_id: int, won: bool, moves_hash: int) -> str:
    client = FullNodeClient(node_url=os.environ["STARKNET_RPC_URL"])
    game = await client.call_contract(Call(SOLO, selector("get_game"), u256(game_id)))
    if game[8] != 1:  # not Pending: already resolved or reclaimed
        raise RuntimeError(f"game {game_id} is not pending (status {game[8]})")
    account = Account(
        client=client, address=os.environ["STARKNET_SERVER_ADDRESS"],
        key_pair=KeyPair.from_private_key(int(os.environ["STARKNET_SERVER_PRIVATE_KEY"], 16)),
        chain=StarknetChainId.SEPOLIA)
    call = Call(SOLO, selector("submit_result"), [*u256(game_id), int(won), *u256(moves_hash)])
    tx = await account.execute_v3(calls=call, auto_estimate=True)
    await client.wait_for_tx(tx.transaction_hash)
    return f"0x{tx.transaction_hash:064x}"


async def retry_unsettled() -> None:
    async with SessionLocal() as db:
        rows = (await db.execute(select(SoloGame).where(SoloGame.status == "unsettled"))).scalars().all()
        todo = [(g.game_id, g.player_won, g.moves_hash) for g in rows]
    for gid, won, h in todo:
        try:
            tx = await submit_result(gid, won, int(h, 16))
        except Exception as e:
            print(f"solo {gid} settlement failed: {e}")
            continue
        async with SessionLocal() as db:
            g = await db.get(SoloGame, gid)
            g.status, g.tx_hash = "resolved", tx
            await db.commit()
