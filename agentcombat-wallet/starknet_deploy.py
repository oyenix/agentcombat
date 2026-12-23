"""Sets up players' Starknet accounts for free (optional).

On Starknet an account must be deployed once before it can act. Without this the
player pays from their own STRK on first use. With a funder account configured,
this sends the exact fee and deploys the account for them.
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
from starknet_py.net.signer.stark_curve_signer import StarkCurveSigner

import keys

NETWORK = os.getenv("STARKNET_NETWORK", "sepolia").strip().lower()
if NETWORK not in ("mainnet", "sepolia"):
    raise RuntimeError("STARKNET_NETWORK must be mainnet or sepolia")
CHAIN = StarknetChainId.MAINNET if NETWORK == "mainnet" else StarknetChainId.SEPOLIA
RPC_URL = os.getenv("STARKNET_RPC_URL", "").strip()
FUNDER_ADDRESS = os.getenv("STARKNET_FUNDER_ADDRESS", "").strip()
FUNDER_KEY = os.getenv("STARKNET_FUNDER_PRIVATE_KEY", "").strip()
AUTO = os.getenv("STARKNET_AUTO_DEPLOY", "false").strip().lower() == "true"
DAILY_CAP = int(os.getenv("STARKNET_MAX_DEPLOYS_PER_DAY", "200"))
# The most a wallet is ever sent, and the most its deployment may cost
BUDGET = int(float(os.getenv("STARKNET_DEPLOY_BUDGET_STRK", "0.100738")) * 10**6) * 10**12
STRK = 0x04718F5A0FC34CC1AF16A1CDEE98FFB20C31F5CD61D6AB07201858F4287C938D

configured = bool(RPC_URL and FUNDER_ADDRESS and FUNDER_KEY)
_funder_lock = asyncio.Lock()   # one funder transaction at a time (one nonce)


class ArgentSigner(StarkCurveSigner):
    """Argent v0.4 wants [1 signer, type 0 = Starknet key, pubkey, r, s]."""

    def sign_transaction(self, transaction):
        r, s = super().sign_transaction(transaction)
        return [1, 0, self.public_key, r, s]


def account(client: FullNodeClient, private_key: str) -> tuple[Account, dict]:
    """The player's account, and what its deployment needs."""
    pair = KeyPair.from_private_key(int(private_key, 16))
    address = keys.starknet_address(pair.public_key)
    acct = Account(address=address, client=client, chain=CHAIN, signer=ArgentSigner(address, pair, CHAIN))
    return acct, dict(class_hash=keys.ARGENT_CLASS, contract_address_salt=pair.public_key,
                      constructor_calldata=[0, pair.public_key, 1])


def max_fee(b: ResourceBoundsMapping) -> int:
    return sum(x.max_amount * x.max_price_per_unit for x in (b.l1_gas, b.l2_gas, b.l1_data_gas))


async def fee_bounds(acct: Account, deploy: dict) -> ResourceBoundsMapping:
    """The estimate plus a safety margin, but never above the budget."""
    zero = ResourceBounds(0, 0)
    probe = await acct.sign_deploy_account_v3(
        **deploy, resource_bounds=ResourceBoundsMapping(l1_gas=zero, l2_gas=zero, l1_data_gas=zero))
    estimate = await acct.estimate_fee(probe)
    cost = estimate.calculate_overall_fee()
    for amount, price in ((1.1, 1.2), (1.05, 1.1), (1.0, 1.05), (1.0, 1.0)):
        bounds = estimate.to_resource_bounds(amount_multiplier=amount, unit_price_multiplier=price)
        if max_fee(bounds) <= BUDGET:
            return bounds
    raise RuntimeError(f"deployment costs {cost / 1e18:.4f} STRK, above STARKNET_DEPLOY_BUDGET_STRK")


async def _claim(db, address: str) -> bool:
    """Only one worker may handle a wallet. One stuck for 15 minutes can be taken over.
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
            "(starknet_status in ('pending', 'funded') and starknet_updated_at < now() - interval '15 minutes')) "
            "returning true", address))


async def _status(db, address: str, status: str, tx: int | None = None, error: str | None = None) -> None:
    await db.execute(
        "update wallet.wallets set starknet_status = $2, starknet_tx = coalesce($3, starknet_tx), "
        "starknet_error = $4, starknet_updated_at = now() where address = $1",
        address, status, hex(tx) if tx else None, error)


async def _fund(client: FullNodeClient, to: int, amount: int) -> int:
    funder = Account(address=FUNDER_ADDRESS, client=client, chain=CHAIN,
                     key_pair=KeyPair.from_private_key(int(FUNDER_KEY, 16)))
    async with _funder_lock:
        if await funder.get_balance(STRK) < amount:
            raise RuntimeError("the funder account is out of STRK")
        sent = await funder.execute_v3(
            Call(to_addr=STRK, selector=get_selector_from_name("transfer"),
                 calldata=[to, amount & (2**128 - 1), amount >> 128]), auto_estimate=True)
        await client.wait_for_tx(sent.transaction_hash)
    return sent.transaction_hash


async def deploy(db, address: str, private_key: str) -> None:
    """Safe to call again at any time: does nothing if it is done or in progress."""
    if not await _claim(db, address):
        return
    try:
        client = FullNodeClient(node_url=RPC_URL)
        acct, args = account(client, private_key)
        try:
            await client.get_class_hash_at(acct.address)
            return await _status(db, address, "deployed")   # the player already did it
        except ClientError as e:
            if "contract not found" not in str(e).lower():
                raise
        bounds = await fee_bounds(acct, args)
        missing = max_fee(bounds) - await acct.get_balance(STRK)
        if missing > 0:
            await _status(db, address, "funded", await _fund(client, acct.address, missing))
        tx = await acct.sign_deploy_account_v3(**args, resource_bounds=bounds)
        sent = await client.deploy_account(tx)
        await client.wait_for_tx(sent.transaction_hash)
        await _status(db, address, "deployed", sent.transaction_hash)
    except Exception as e:
        print(f"[starknet] deployment failed for {address}: {e}")
        await _status(db, address, "failed", error=str(e)[:500])
