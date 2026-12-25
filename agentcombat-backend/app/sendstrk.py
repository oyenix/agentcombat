"""Send test STRK from the owner account to another Starknet address.

    python -m app.sendstrk 0xRECIPIENT 1000 --dry-run
    python -m app.sendstrk 0xRECIPIENT 1000

Signs with STARKNET_OWNER_ADDRESS + STARKNET_OWNER_PRIVATE_KEY from .env.
Starknet Sepolia only; asks before it sends.
"""

import argparse
import asyncio
import sys
from decimal import Decimal, InvalidOperation

from starknet_py.net.account.account import Account
from starknet_py.net.client_errors import ClientError
from starknet_py.net.client_models import Call
from starknet_py.net.models import StarknetChainId
from starknet_py.net.signer.stark_curve_signer import KeyPair

from .chain.starknet_client import call, client, hex_addr, join_u256, selector, u256
from .config import get_settings
from .setprice import OwnerKeys

# left behind to pay network fees: this account also sends fight results
KEEP = 100 * 10**18


async def balance(who: str) -> int:
    return join_u256(await call(get_settings().starknet_token, "balance_of", [int(who, 16)]), 0)


def strk(wei: int) -> str:
    return f"{Decimal(wei) / 10**18:,.4f} STRK"


async def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("to")
    p.add_argument("amount", help="in STRK")
    p.add_argument("--dry-run", action="store_true", help="check everything, send nothing")
    args = p.parse_args()

    try:
        to = hex_addr(args.to)
        amount = int(Decimal(args.amount) * 10**18)
    except (ValueError, InvalidOperation):
        sys.exit("Usage: python -m app.sendstrk 0xRECIPIENT AMOUNT")
    if amount <= 0:
        sys.exit("The amount must be more than 0.")
    keys = OwnerKeys()
    if not keys.starknet_owner_address:
        sys.exit("STARKNET_OWNER_ADDRESS is not set in .env")
    sender = hex_addr(keys.starknet_owner_address)
    if int(await client().get_chain_id(), 16) != StarknetChainId.SEPOLIA:
        sys.exit("STARKNET_RPC_URL is not Starknet Sepolia. Nothing sent.")
    if to == sender:
        sys.exit("That is the sending account itself. Nothing sent.")
    # A Google wallet's address is fixed before its account is on chain, which
    # happens on the player's first action. STRK sent there early is safe, but
    # nothing on chain can catch a wrong address, so the sender has to.
    try:
        await client().get_class_hash_at(to)
        is_new = False
    except ClientError as e:
        if "contract not found" not in str(e).lower():
            sys.exit(f"Could not check that address: {e}. Nothing sent.")
        is_new = True

    have = await balance(sender)
    print("Network  Starknet Sepolia (test)")
    print(f"From     {sender}  has {strk(have)}")
    print(f"To       {to}  has {strk(await balance(to))}")
    print(f"Amount   {strk(amount)}")
    if have - amount < KEEP:
        sys.exit(f"That would leave less than {strk(KEEP)} for network fees. Nothing sent.")
    if is_new:
        print("\nNo account is on chain at that address yet. That is normal for a new")
        print("Google wallet. If the address is wrong, the STRK is lost: compare it")
        print("with the Starknet address on the game's Wallet page.\n")
    if args.dry_run:
        print("Dry run: nothing sent.")
        return
    if not keys.starknet_owner_private_key:
        sys.exit("STARKNET_OWNER_PRIVATE_KEY is not set in .env")
    if is_new and input("Last 6 characters of the address on the Wallet page: ").strip().lower() != to[-6:]:
        sys.exit("That does not match. Nothing sent.")
    if input("Type yes to send: ").strip().lower() != "yes":
        sys.exit("Nothing sent.")

    account = Account(
        client=client(), address=sender,
        key_pair=KeyPair.from_private_key(int(keys.starknet_owner_private_key, 16)),
        chain=StarknetChainId.SEPOLIA)
    tx = await account.execute_v3(auto_estimate=True, calls=Call(
        int(get_settings().starknet_token, 16), selector("transfer"),
        [int(to, 16), *u256(amount)]))
    # printed first, so a slow confirmation is never mistaken for a failed send
    print(f"Sent: https://sepolia.voyager.online/tx/0x{tx.transaction_hash:064x}")
    print("Waiting for confirmation. Don't run this again; check the link instead.")
    await client().wait_for_tx(tx.transaction_hash)
    print(f"Done. {to} now has {strk(await balance(to))}")


if __name__ == "__main__":
    asyncio.run(main())
