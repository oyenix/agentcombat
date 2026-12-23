"""Seeds, keys and hashes. No network and no database in here."""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from eth_account import Account
from starknet_py.hash.address import compute_address
from starknet_py.hash.utils import private_to_stark_key

Account.enable_unaudited_hdwallet_features()

EVM_PATH = "m/44'/60'/0'/0/0"
STARKNET_PATH = "m/44'/9004'/0'/0/0"
# Argent account v0.4.0. Must match ARGENT_CLASS in the website's lib/starknet-embedded.ts.
# Changing it changes every player's Starknet address.
ARGENT_CLASS = 0x036078334509B514626504EDC9FB252328D1A240E4E948BEF8D0C08DFF45927F
STARK_ORDER = 0x0800000000000010FFFFFFFFFFFFFFFFB781126DCAE7B2321E66A241ADC64D2F


# ------------------------------------------------------------- derivation
def new_seed() -> str:
    return Account.create_with_mnemonic(num_words=24)[1]


def evm_key(seed: str) -> tuple[str, str]:
    """(checksummed address, private key)"""
    acct = Account.from_mnemonic(seed, account_path=EVM_PATH)
    return acct.address, "0x" + bytes(acct.key).hex()


def starknet_key(seed: str) -> tuple[str, str]:
    """(address, private key). The account is deployed by the game on first use."""
    raw = bytes(Account.from_mnemonic(seed, account_path=STARKNET_PATH).key)
    limit = 2**256 - (2**256 % STARK_ORDER)  # same as starknet.js grindKey
    i = 0
    while True:
        n = int.from_bytes(hashlib.sha256(raw + i.to_bytes(1, "big")).digest(), "big")
        if n < limit:
            break
        i += 1
    priv = n % STARK_ORDER
    pub = private_to_stark_key(priv)
    address = compute_address(
        salt=pub, class_hash=ARGENT_CLASS, constructor_calldata=[0, pub, 1], deployer_address=0)
    return f"0x{address:064x}", f"0x{priv:064x}"


# ------------------------------------------------------------- encryption
class Vault:
    """Each wallet's seed has its own key, and only opens for its own address."""

    def __init__(self, master: str):
        self._master = master.encode()

    def _key(self, address: str) -> bytes:
        return HKDF(algorithm=hashes.SHA256(), length=32, salt=None,
                    info=b"agentcombat-wallet-v1:" + address.encode()).derive(self._master)

    def seal(self, seed: str, address: str) -> str:
        nonce = secrets.token_bytes(12)
        return base64.b64encode(
            nonce + AESGCM(self._key(address)).encrypt(nonce, seed.encode(), address.encode())).decode()

    def open(self, blob: str, address: str) -> str:
        raw = base64.b64decode(blob)
        return AESGCM(self._key(address)).decrypt(raw[:12], raw[12:], address.encode()).decode()


# ------------------------------------------------------- PINs and answers
def hash_secret(value: str, pepper: str, salt: bytes | None = None) -> str:
    """Peppered, so a leaked database alone can't be used to guess 6-digit PINs."""
    salt = salt or secrets.token_bytes(16)
    peppered = hmac.new(pepper.encode(), value.encode(), hashlib.sha256).digest()
    digest = hashlib.pbkdf2_hmac("sha256", peppered, salt, 200_000)
    return f"{base64.b64encode(salt).decode()}:{base64.b64encode(digest).decode()}"


def check_secret(value: str, pepper: str, stored: str) -> bool:
    salt = base64.b64decode(stored.split(":", 1)[0])
    return hmac.compare_digest(hash_secret(value, pepper, salt), stored)
