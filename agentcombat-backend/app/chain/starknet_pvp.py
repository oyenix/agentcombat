"""Resolve Starknet PvP battles and submit the winner."""
import os
from datetime import datetime, timezone

from starknet_py.net.account.account import Account
from starknet_py.net.client_models import Call
from starknet_py.net.full_node_client import FullNodeClient
from starknet_py.net.models import StarknetChainId
from starknet_py.net.signer.stark_curve_signer import KeyPair

from ..database import SessionLocal
from ..engine.agent_engine import FighterState, Personality
from ..engine.memory import head_to_head
from ..engine.simulator import simulate
from ..models import AgentCache, Battle
from .listener import _apply_result
from .signer import moves_hash
from .starknet_solo import selector, u256

ARENA = int(os.getenv("STARKNET_BATTLE_ARENA", "0x0345a2834588186c5c211ba414833dab5e9fd926b0f08b8ba287c38d302f862c"), 16)


async def _fighter(token_id: int) -> FighterState:
    async with SessionLocal() as db:
        name = (await db.get(AgentCache, token_id)).name
    client = FullNodeClient(node_url=os.environ["STARKNET_RPC_URL"])
    nft = int(os.getenv("STARKNET_AGENT_NFT", "0x014019c349cfe4fc1684faa7bd0e244fd0f5bb02f6295f9f7eef6de92035ae3b"), 16)
    a = await client.call_contract(Call(nft, selector("agents"), u256(token_id)))
    return FighterState(token_id=token_id, name=name, attack=a[0], defense=a[1], speed=a[2],
                        intelligence=a[3], level=a[4], personality=Personality(a[9]), tier=a[10])


async def resolve(battle_id: int) -> None:
    client = FullNodeClient(node_url=os.environ["STARKNET_RPC_URL"])
    b = await client.call_contract(Call(ARENA, selector("get_battle"), u256(battle_id)))
    if b[11] != 2:  # only Pending battles need a result
        return
    a_id, b_id, seed = b[0] + (b[1] << 128), b[2] + (b[3] << 128), b[8] + (b[9] << 128)
    first, second = await _fighter(a_id), await _fighter(b_id)
    async with SessionLocal() as db:
        first.memory_vs_opponent = await head_to_head(db, a_id, b_id)
    second.memory_vs_opponent = (first.memory_vs_opponent[1], first.memory_vs_opponent[0])
    result = simulate(first, second, seed)
    h, winner = moves_hash(result), result["winner"]
    account = Account(
        client=client, address=os.environ["STARKNET_SERVER_ADDRESS"],
        key_pair=KeyPair.from_private_key(int(os.environ["STARKNET_SERVER_PRIVATE_KEY"], 16)),
        chain=StarknetChainId.SEPOLIA)
    call = Call(ARENA, selector("submit_result"),
                [*u256(battle_id), *u256(winner), *u256(int.from_bytes(h, "big"))])
    tx = await account.execute_v3(calls=call, auto_estimate=True)
    await client.wait_for_tx(tx.transaction_hash)
    async with SessionLocal() as db:
        row = await db.get(Battle, battle_id) or Battle(battle_id=battle_id, agent_a=a_id, agent_b=b_id)
        row.seed, row.status, row.winner_agent, row.moves = str(seed), "resolved", winner, result
        row.moves_hash, row.tx_hash = h.hex(), f"0x{tx.transaction_hash:064x}"
        row.resolved_at = datetime.now(timezone.utc)
        db.add(row)
        await db.commit()
    await _apply_result(result, winner, b_id if winner == a_id else a_id)
