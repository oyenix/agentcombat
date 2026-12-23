"""Set Shop prices for the whole catalog at the live token price.

    python -m app.setprice --dry-run
    python -m app.setprice

Prices the shop of the network in NETWORK: ETH on Base, STRK on Starknet.
Must be signed by the Shop owner:
    Base      OWNER_PRIVATE_KEY
    Starknet  STARKNET_OWNER_ADDRESS + STARKNET_OWNER_PRIVATE_KEY
Shop prices are fixed amounts, so re-run this when the token price moves.
"""

import argparse
import asyncio
import sys

from pydantic_settings import BaseSettings

from .chain.token_price import get_token_price
from .config import get_settings
from .market.catalog import CATALOG, token_price_wei, usd_price


class OwnerKeys(BaseSettings):
    owner_private_key: str = ""
    starknet_owner_address: str = ""
    starknet_owner_private_key: str = ""

    model_config = {"env_file": ".env", "extra": "ignore"}


def _felt(text: str) -> int:
    return int.from_bytes(text.encode(), "big")


def set_base(prices: dict[str, int]) -> None:
    from eth_account import Account

    from .chain.client import get_w3

    s, key = get_settings(), OwnerKeys().owner_private_key
    w3 = get_w3()
    if w3.eth.chain_id != s.chain_id:
        sys.exit(f"RPC_URL is chain {w3.eth.chain_id}, CHAIN_ID is {s.chain_id}")
    acct = Account.from_key(key)
    shop = w3.eth.contract(address=w3.to_checksum_address(s.shop_address), abi=[
        {"name": "setPrice", "type": "function", "stateMutability": "nonpayable",
         "inputs": [{"name": "itemId", "type": "string"},
                    {"name": "price", "type": "uint128"}], "outputs": []}])
    nonce = w3.eth.get_transaction_count(acct.address)
    for item_id, price in prices.items():
        tx = shop.functions.setPrice(item_id, price).build_transaction(
            {"from": acct.address, "nonce": nonce, "chainId": s.chain_id})
        h = w3.eth.send_raw_transaction(acct.sign_transaction(tx).raw_transaction)
        if w3.eth.wait_for_transaction_receipt(h)["status"] != 1:
            sys.exit(f"{item_id}: setPrice reverted ({h.to_0x_hex()})")
        nonce += 1
        print(f"  {item_id} set")


async def set_starknet(prices: dict[str, int]) -> None:
    from starknet_py.net.account.account import Account
    from starknet_py.net.client_models import Call
    from starknet_py.net.models import StarknetChainId
    from starknet_py.net.signer.stark_curve_signer import KeyPair

    from .chain.starknet_client import client, selector, u256

    keys, shop = OwnerKeys(), int(get_settings().starknet_shop, 16)
    account = Account(
        client=client(), address=keys.starknet_owner_address,
        key_pair=KeyPair.from_private_key(int(keys.starknet_owner_private_key, 16)),
        chain=StarknetChainId.SEPOLIA)
    # Starknet accounts batch natively: one transaction for the whole catalog
    tx = await account.execute_v3(auto_estimate=True, calls=[
        Call(shop, selector("set_price"), [_felt(i), *u256(p)])
        for i, p in prices.items()])
    await client().wait_for_tx(tx.transaction_hash)
    print(f"  {len(prices)} prices set in 0x{tx.transaction_hash:064x}")


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    s = get_settings()
    usd = await get_token_price()
    if usd <= 0:
        sys.exit(f"No {s.token_symbol} price available — try again later.")
    items = [i for i in CATALOG if not (s.is_starknet and i.kind == "boost")]
    prices = {i.id: token_price_wei(i, usd) for i in items}

    print(f"{s.network}: 1 {s.token_symbol} = ${usd}")
    for i in items:
        print(f"  {i.id:<16} ${usd_price(i):.2f}  {prices[i.id] / 1e18:.8f} {s.token_symbol}")
    if args.dry_run:
        return
    if s.is_starknet:
        await set_starknet(prices)
    else:
        await asyncio.to_thread(set_base, prices)


if __name__ == "__main__":
    asyncio.run(main())
