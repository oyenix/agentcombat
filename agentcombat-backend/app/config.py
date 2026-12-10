from functools import lru_cache

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # Database — Supabase Postgres in prod, sqlite for local dev
    database_url: str = "sqlite+aiosqlite:///./agent_arena.db"

    # Base Sepolia
    rpc_url: str = "https://sepolia.base.org"
    chain_id: int = 84532
    agent_nft_address: str = ""
    battle_arena_address: str = ""
    tournament_address: str = ""
    league_address: str = ""
    solo_arena_address: str = ""
    shop_address: str = ""
    bot_owner_address: str = "0x9F2B0118CedB3d24748448D6D091a31F163c121e"  # wallet that owns house bot agents

    # Backend game-signer key (NEVER the deployer key)
    game_server_private_key: str = ""

    # fails and there is no cached value yet. Live price wins otherwise.
    # the whole game uses — keep it current.

    # from when the game ran on testnet and the pair only existed on
    # mainnet; both now point at mainnet, but the split is left in place so

    # Listener
    poll_interval_seconds: float = 2.0

    # Log-scan bounds. Public RPCs may reject any eth_getLogs spanning more
    # than 5000 blocks ("block range greater than 5000 max"), so every scan
    # is walked in chunks. deploy_block is where AgentNFT was deployed —
    # nothing this game cares about exists before it, and starting from 0
    # would mean thousands of useless round-trips. Override via
    # DEPLOY_BLOCK / LOG_CHUNK_BLOCKS when redeploying the contracts.
    deploy_block: int = 0  # set DEPLOY_BLOCK to your Base Sepolia AgentNFT block
    log_chunk_blocks: int = 5000

    cors_origins: str = "https://www.agentcombat.xyz"

    class Config:
        env_file = ".env"
        # never crash the whole backend because the env has extra keys
        # (deployer address, marketplace address, etc.)
        extra = "ignore"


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
    return s