"""Wallet-signature checks for off-chain actions, on either network.

Base: EIP-191 personal_sign over the plain message.
Starknet: SNIP-12 typed data wrapping the same message. Accounts are
contracts, so the account itself decides whether the signature is valid.
The typed data must stay identical to the frontend's lib/starknet.ts.
"""

from eth_account import Account
from eth_account.messages import encode_defunct
from fastapi import HTTPException

from ..config import get_settings

_VALID = int.from_bytes(b"VALID", "big")


def action_typed_data(message: str) -> dict:
    return {
        "types": {
            "StarknetDomain": [
                {"name": "name", "type": "shortstring"},
                {"name": "version", "type": "shortstring"},
                {"name": "chainId", "type": "shortstring"},
                {"name": "revision", "type": "shortstring"},
            ],
            "Action": [{"name": "message", "type": "string"}],
        },
        "primaryType": "Action",
        "domain": {
            "name": "AgentCombat", "version": "1",
            "chainId": "SN_SEPOLIA", "revision": "1",
        },
        "message": {"message": message},
    }


async def _starknet_valid(wallet: str, signature: str, message: str) -> bool:
    from starknet_py.net.client_errors import ClientError
    from starknet_py.utils.typed_data import TypedData

    from .starknet_client import call

    try:
        account = int(wallet, 16)
        sig = [int(x, 0) for x in signature.split(",")]
        digest = TypedData.from_dict(action_typed_data(message)).message_hash(account)
    except ValueError:
        return False
    try:
        out = await call(account, "is_valid_signature", [digest, len(sig), *sig])
    except ClientError as e:
        # -32xxx codes and transport errors are the node's problem, not a
        # verdict; contract-level reverts mean "not a valid signature".
        if str(e.code) in ("20", "40", "41"):
            return False
        raise HTTPException(502, "Could not reach Starknet to check the signature")
    return bool(out) and out[0] == _VALID


async def verify_signature(wallet: str, signature: str, message: str) -> None:
    if get_settings().is_starknet:
        if not await _starknet_valid(wallet, signature, message):
            raise HTTPException(403, "Signature does not match wallet")
        return
    try:
        recovered = Account.recover_message(
            encode_defunct(text=message), signature=signature
        )
    except Exception:
        raise HTTPException(401, "Bad signature")
    if recovered.lower() != wallet.lower():
        raise HTTPException(403, "Signature does not match wallet")
