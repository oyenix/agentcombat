"""Thin Starknet helpers: reads, game-server writes, event scans."""

import asyncio
from functools import lru_cache

from starknet_py.hash.selector import get_selector_from_name as selector
from starknet_py.net.account.account import Account
from starknet_py.net.client_models import Call
from starknet_py.net.full_node_client import FullNodeClient
from starknet_py.net.models import StarknetChainId
from starknet_py.net.signer.stark_curve_signer import KeyPair

from ..config import get_settings

MASK = (1 << 128) - 1

# One account, sequential nonces: writes from the listener and from live
# fights must not overlap.
_write_lock = asyncio.Lock()


def u256(v: int) -> list[int]:
    return [v & MASK, v >> 128]


def join_u256(felts: list[int], at: int) -> int:
    return felts[at] + (felts[at + 1] << 128)


def hex_addr(v: int | str) -> str:
    """Canonical lowercase, zero-padded address — the form stored in the DB."""
    return f"0x{int(v, 16) if isinstance(v, str) else v:064x}"


@lru_cache
def client() -> FullNodeClient:
    return FullNodeClient(node_url=get_settings().starknet_rpc_url)


@lru_cache
def _server_account() -> Account:
    s = get_settings()
    if not (s.starknet_server_address and s.starknet_server_private_key):
        raise RuntimeError("STARKNET_SERVER_ADDRESS / STARKNET_SERVER_PRIVATE_KEY not set")
    return Account(
        client=client(),
        address=s.starknet_server_address,
        key_pair=KeyPair.from_private_key(int(s.starknet_server_private_key, 16)),
        chain=StarknetChainId.SEPOLIA,
    )


async def call(contract: int | str, fn: str, calldata: list[int] | None = None) -> list[int]:
    to = int(contract, 16) if isinstance(contract, str) else contract
    return await client().call_contract(Call(to, selector(fn), calldata or []))


async def invoke(contract: str, fn: str, calldata: list[int]) -> str:
    """Send from the game server and wait; raises if the tx reverts."""
    async with _write_lock:
        tx = await _server_account().execute_v3(
            calls=Call(int(contract, 16), selector(fn), calldata), auto_estimate=True
        )
        await client().wait_for_tx(tx.transaction_hash)
    return f"0x{tx.transaction_hash:064x}"


async def events(contract: str, names: list[str], start: int, end: int, *more_keys) -> list:
    """All matching events in blocks [start, end], oldest first."""
    chunk = await client().get_events(
        address=contract,
        keys=[[selector(n) for n in names], *more_keys],
        from_block_number=start,
        to_block_number=end,
        follow_continuation_token=True,
        chunk_size=500,
    )
    return chunk.events
