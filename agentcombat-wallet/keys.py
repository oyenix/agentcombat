"""Seeds, keys and hashes. No network and no database in here."""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import secrets

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from eth_account import Account
from starknet_py.hash.address import compute_address
from starknet_py.hash.utils import private_to_stark_key

Account.enable_unaudited_hdwallet_features()

EVM_PATH = "m/44'/60'/0'/0/0"
STARKNET_PATH = "m/44'/9004'/0'/0/0"
SOLANA_PATH = (44, 501, 0, 0)     # Phantom's path, every step hardened
STELLAR_PATH = (44, 148, 0)       # SEP-5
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


def starknet_address(pub: int) -> int:
    return compute_address(
        salt=pub, class_hash=ARGENT_CLASS, constructor_calldata=[0, pub, 1], deployer_address=0)


def starknet_key(seed: str) -> tuple[str, str]:
    """(address, private key). The account must be deployed once before use."""
    raw = bytes(Account.from_mnemonic(seed, account_path=STARKNET_PATH).key)
    limit = 2**256 - (2**256 % STARK_ORDER)  # same as starknet.js grindKey
    i = 0
    while True:
        n = int.from_bytes(hashlib.sha256(raw + i.to_bytes(1, "big")).digest(), "big")
        if n < limit:
            break
        i += 1
    priv = n % STARK_ORDER
    return f"0x{starknet_address(private_to_stark_key(priv)):064x}", f"0x{priv:064x}"


def _ed25519(seed: str, path: tuple[int, ...]) -> tuple[bytes, bytes]:
    """SLIP-0010: (private key, public key)"""
    node = hmac.new(b"ed25519 seed", hashlib.pbkdf2_hmac("sha512", seed.encode(), b"mnemonic", 2048),
                    hashlib.sha512).digest()
    for step in path:
        data = b"\0" + node[:32] + (step | 0x80000000).to_bytes(4, "big")
        node = hmac.new(node[32:], data, hashlib.sha512).digest()
    key = node[:32]
    return key, Ed25519PrivateKey.from_private_bytes(key).public_key().public_bytes_raw()


def _base58(raw: bytes) -> str:
    n, out = int.from_bytes(raw, "big"), ""
    while n:
        n, r = divmod(n, 58)
        out = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"[r] + out
    return "1" * (len(raw) - len(raw.lstrip(b"\0"))) + out


def solana_key(seed: str) -> tuple[str, str]:
    """(address, private key in the form Phantom imports)"""
    key, pub = _ed25519(seed, SOLANA_PATH)
    return _base58(pub), _base58(key + pub)


def stellar_key(seed: str) -> tuple[str, str]:
    """(G... address, S... secret)"""
    def strkey(version: int, raw: bytes) -> str:
        body = bytes([version << 3]) + raw
        return base64.b32encode(body + binascii.crc_hqx(body, 0).to_bytes(2, "little")).decode()
    key, pub = _ed25519(seed, STELLAR_PATH)
    return strkey(6, pub), strkey(18, key)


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
