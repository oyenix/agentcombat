import re
from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # Database — Supabase Postgres in prod, sqlite for local dev
    database_url: str = "sqlite+aiosqlite:///./agent_arena.db"
    # Postgres schema for this instance's tables, e.g. "game_base". Set it when the
    # database is shared: it keeps the tables apart from others, and out of "public",
    # which Supabase serves to anyone with the public key. Empty = "public".
    database_schema: str = ""

    # Which chain THIS instance serves: "base" or "starknet". Agent, battle
    # and game ids restart at 1 on every chain, so each network runs its own
    # API instance against its own DATABASE_URL.
    network: Literal["base", "starknet"] = "base"

    # Base (84532 = Base Sepolia, 8453 = Base mainnet)
    rpc_url: str = "https://sepolia.base.org"
    chain_id: int = 84532
    agent_nft_address: str = ""
    battle_arena_address: str = ""
    tournament_address: str = ""
    league_address: str = ""
    solo_arena_address: str = ""
    shop_address: str = ""

    # Starknet Sepolia. Defaults are the deployed contracts.
    starknet_rpc_url: str = "https://starknet-sepolia-rpc.publicnode.com"
    starknet_agent_nft: str = "0x014019c349cfe4fc1684faa7bd0e244fd0f5bb02f6295f9f7eef6de92035ae3b"
    starknet_battle_arena: str = "0x0345a2834588186c5c211ba414833dab5e9fd926b0f08b8ba287c38d302f862c"
    starknet_solo_arena: str = "0x02fed8d9b047c40a07eb074ee61430bb150972d31562318892c249578b3c1e2e"
    starknet_league: str = "0x05ea5d7638f68ae0e97bf7ae793c23f6d969d13f54f061e517f0912f3520353c"
    starknet_tournament: str = "0x00361379d4db98b5ecc6d9d119066000dd6eb692ca31638ed5ba21a759a66943"
    starknet_shop: str = "0x01e74300d47234d101e81c24da5cb5c80c5db3d9d18cf0a38d76d16fddacb396"
    starknet_token: str = "0x04718f5a0fc34cc1af16a1cdee98ffb20c31f5cd61d6ab07201858f4287c938d"  # STRK
    starknet_deploy_block: int = 19450549  # AgentNFT deploy; history is scanned from here at boot
    starknet_server_address: str = ""
    starknet_server_private_key: str = ""

    bot_owner_address: str = "0x9F2B0118CedB3d24748448D6D091a31F163c121e"  # wallet that owns house bot agents

    # Backend game-signer key (NEVER the deployer key)
    game_server_private_key: str = ""

    # Listener
    poll_interval_seconds: float = 2.0

    # Largest eth_getLogs span the RPC accepts. The public Base RPC allows
    # 200 blocks; raise this when using a dedicated provider.
    log_chunk_blocks: int = 200

    cors_origins: str = "https://www.agentcombat.xyz"

    class Config:
        env_file = ".env"
        # never crash the whole backend because the env has extra keys
        # (deployer address, marketplace address, etc.)
        extra = "ignore"

    @property
    def is_starknet(self) -> bool:
        return self.network == "starknet"

    @property
    def token_symbol(self) -> str:
        """What players stake and pay with on this network."""
        return "STRK" if self.is_starknet else "ETH"


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    # Forgive common paste mistakes in DATABASE_URL: stray "DATABASE_URL="
    # prefix, wrapping quotes, whitespace, and a missing +asyncpg driver.
    url = s.database_url.strip().strip('"').strip("'")
    if url.upper().startswith("DATABASE_URL="):
        url = url.split("=", 1)[1].strip()
    if url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+asyncpg://", 1)
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql+asyncpg://", 1)
    # asyncpg rejects sslmode=; Supabase pooler is SSL regardless
    url = url.replace("?sslmode=require", "").replace("&sslmode=require", "")
    s.database_url = url
    s.database_schema = s.database_schema.strip()
    if not re.fullmatch(r"([a-z][a-z0-9_]{0,40})?", s.database_schema):
        raise RuntimeError("DATABASE_SCHEMA may only use a-z, 0-9 and _")
    return s