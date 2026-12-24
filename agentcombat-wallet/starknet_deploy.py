"""Sets up players' Starknet accounts for free (optional).

On Starknet an account must be deployed once before it can act. Without this the
player pays from their own STRK on first use. With a funder account configured,
the funder deploys it for them through Starknet's public deployer contract. The
player is never sent STRK, so nothing is left over in wallets that go unused.
"""
from __future__ import annotations

import asyncio
import os

from starknet_py.hash.selector import get_selector_from_name
from starknet_py.net.account.account import Account
from starknet_py.net.client_errors import ClientError
from starknet_py.net.client_models import Call, ResourceBounds, ResourceBoundsMapping
from starknet_py.net.full_node_client import FullNodeClient
from starknet_py.net.models import StarknetChainId
from starknet_py.net.signer.key_pair import KeyPair

import keys

NETWORK = os.getenv("STARKNET_NETWORK", "sepolia").strip().lower()
if NETWORK not in ("mainnet", "sepolia"):
    raise RuntimeError("STARKNET_NETWORK must be mainnet or sepolia")
CHAIN = StarknetChainId.MAINNET if NETWORK == "mainnet" else StarknetChainId.SEPOLIA
RPC_URL = os.getenv("STARKNET_RPC_URL", "").strip()
FUNDER_ADDRESS = os.getenv("STARKNET_FUNDER_ADDRESS", "").strip()
FUNDER_KEY = os.getenv("STARKNET_FUNDER_PRIVATE_KEY", "").strip()
DAILY_CAP = int(os.getenv("STARKNET_MAX_DEPLOYS_PER_DAY", "200"))
# The most one deployment may cost
BUDGET = int(float(os.getenv("STARKNET_DEPLOY_BUDGET_STRK", "0.100738")) * 10**6) * 10**12
STRK = 0x04718F5A0FC34CC1AF16A1CDEE98FFB20C31F5CD61D6AB07201858F4287C938D

# Universal Deployer Contract, at the same address on mainnet and Sepolia
DEPLOYER = 0x041A78E741E5AF2FEC34B695679BC6891742439F7AFB8484ECD7766661AD02BF

configured = bool(RPC_URL and FUNDER_ADDRESS and FUNDER_KEY)
_funder_lock = asyncio.Lock()   # one funder transaction at a time (one nonce)


def max_fee(b: ResourceBoundsMapping) -> int:
    return sum(x.max_amount * x.max_price_per_unit for x in (b.l1_gas, b.l2_gas, b.l1_data_gas))


async def fee_bounds(funder: Account, call: Call, nonce: int) -> ResourceBoundsMapping:
    """The estimate plus a safety margin, but never above the budget. Only the
    real fee is charged; the margin is a limit, not a payment."""
    zero = ResourceBounds(0, 0)
    probe = await funder.sign_invoke_v3(
        call, nonce=nonce, resource_bounds=ResourceBoundsMapping(l1_gas=zero, l2_gas=zero, l1_data_gas=zero))
    estimate = await funder.estimate_fee(probe)
    cost = estimate.calculate_overall_fee()
    for amount, price in ((1.1, 1.2), (1.05, 1.1), (1.0, 1.05), (1.0, 1.0)):
        bounds = estimate.to_resource_bounds(amount_multiplier=amount, unit_price_multiplier=price)
        if max_fee(bounds) <= BUDGET:
            return bounds
    raise RuntimeError(f"deployment costs {cost / 1e18:.4f} STRK, above STARKNET_DEPLOY_BUDGET_STRK")


async def claim(db, address: str) -> bool:
    """Only one worker may handle a wallet. One stuck for 5 minutes can be taken over.
    The lock makes the daily cap exact even when many players arrive at once."""
    async with db.acquire() as conn, conn.transaction():
        await conn.execute("select pg_advisory_xact_lock(hashtext('starknet-deploys'))")
        used = await conn.fetchval(
            "select count(*) from wallet.wallets where starknet_status in ('pending', 'funded', 'deployed') "
            "and starknet_updated_at >= date_trunc('day', now()) and address <> $1", address)
        if used >= DAILY_CAP:
            print("[starknet] daily deployment cap reached")
            return False
        return bool(await conn.fetchval(
            "update wallet.wallets set starknet_status = 'pending', starknet_error = null, starknet_updated_at = now() "
            "where address = $1 and (starknet_status is null or starknet_status = 'failed' or "
            "(starknet_status in ('pending', 'funded') and starknet_updated_at < now() - interval '5 minutes')) "
            "returning true", address))


async def _status(db, address: str, status: str, tx: int | None = None, error: str | None = None) -> None:
    await db.execute(
        "update wallet.wallets set starknet_status = $2, starknet_tx = coalesce($3, starknet_tx), "
        "starknet_error = $4, starknet_updated_at = now() where address = $1",
        address, status, hex(tx) if tx else None, error)


def deploy_call(pub: int) -> Call:
    """Creates the player's account. unique=0 leaves the caller out of the address, so
    it lands exactly where keys.starknet_address says, whoever pays."""
    return Call(to_addr=DEPLOYER, selector=get_selector_from_name("deployContract"),
                calldata=[keys.ARGENT_CLASS, pub, 0, 3, 0, pub, 1])


async def _exists(client: FullNodeClient, address: int) -> bool:
    try:
        await client.get_class_hash_at(address)
        return True
    except ClientError as e:
        if "contract not found" not in str(e).lower():
            raise
        return False


async def _send(client: FullNodeClient, pub: int) -> int:
    funder = Account(address=FUNDER_ADDRESS, client=client, chain=CHAIN,
                     key_pair=KeyPair.from_private_key(int(FUNDER_KEY, 16)))
    call = deploy_call(pub)
    async with _funder_lock:
        nonce = await funder.get_nonce()
        bounds = await fee_bounds(funder, call, nonce)
        if await funder.get_balance(STRK) < max_fee(bounds):
            raise RuntimeError("the funder account is out of STRK")
        sent = await funder.execute_v3(call, nonce=nonce, resource_bounds=bounds)
        await client.wait_for_tx(sent.transaction_hash)
    return sent.transaction_hash


async def deploy(db, address: str, pub: int) -> None:
    """Call after claim(). A wallet that failed can be claimed and tried again."""
    try:
        client, tx = FullNodeClient(node_url=RPC_URL), None
        if not await _exists(client, keys.starknet_address(pub)):   # else the player already did it
            tx = await _send(client, pub)
        await _status(db, address, "deployed", tx)
    except Exception as e:
        print(f"[starknet] deployment failed for {address}: {e}")
        await _status(db, address, "failed", error=str(e)[:500])
