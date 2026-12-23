"""Agent Combat wallet: sign in with Google, get one wallet for Base and Starknet.

The seed is stored encrypted. Reading a key needs a login AND a one-time grant,
which is only given for the right PIN.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

import asyncpg
import httpx
import jwt
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

import keys

load_dotenv()

# ----------------------------------------------------------------- config


def _secret(name: str) -> str:
    value = os.getenv(name, "").strip()
    if len(value) < 32:
        raise RuntimeError(f"{name} must be set to at least 32 random characters")
    return value


VAULT = keys.Vault(_secret("WALLET_ENC_KEY"))
JWT_SECRET = _secret("JWT_SECRET")
PIN_PEPPER = _secret("PIN_PEPPER")
if len({os.environ[k].strip() for k in ("WALLET_ENC_KEY", "JWT_SECRET", "PIN_PEPPER")}) < 3:
    raise RuntimeError("WALLET_ENC_KEY, JWT_SECRET and PIN_PEPPER must all be different")

# The game's DATABASE_URL style (postgresql+asyncpg://) works here too
DATABASE_URL = os.environ["DATABASE_URL"].strip().replace("+asyncpg", "", 1)
SUPABASE_URL = os.environ["SUPABASE_URL"].strip().rstrip("/")
SUPABASE_ANON_KEY = os.environ["SUPABASE_ANON_KEY"].strip()
CORS_ORIGINS = [o.strip().rstrip("/") for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()]

SESSION_HOURS = int(os.getenv("SESSION_HOURS", "24"))
FRESH_LOGIN_SECONDS = 600       # a first PIN needs a login this recent
SIGNING_GRANT_SECONDS = 120
RESET_GRANT_SECONDS = 600
RESET_HOLD_SECONDS = int(os.getenv("RESET_HOLD_SECONDS", "86400"))  # no key export after a PIN reset
PIN_TRIES, PIN_LOCK_SECONDS = 5, 300
ANSWER_TRIES, ANSWER_LOCK_SECONDS = 5, 900
MIN_QUESTIONS = 3

KEY_STARKNET = 902
KEY_EVM = {8453, 84532}

# -------------------------------------------------------------------- app
db: asyncpg.Pool
http: httpx.AsyncClient


@asynccontextmanager
async def lifespan(_: FastAPI):
    global db, http
    local = re.search(r"@(localhost|127\.0\.0\.1)[:/]", DATABASE_URL)
    # statement_cache_size=0: Supabase's transaction pooler can't keep prepared statements
    db = await asyncpg.create_pool(
        DATABASE_URL, min_size=1, max_size=5, statement_cache_size=0,
        ssl=None if local else "require")
    await db.execute((Path(__file__).parent / "schema.sql").read_text())
    http = httpx.AsyncClient(timeout=15)
    yield
    await http.aclose()
    await db.close()


app = FastAPI(title="Agent Combat Wallet", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(
    CORSMiddleware, allow_origins=CORS_ORIGINS, allow_credentials=False,
    allow_methods=["GET", "POST"], allow_headers=["Authorization", "Content-Type"])

# ----------------------------------------------------------------- tokens


def make_token(address: str, purpose: str, seconds: int) -> str:
    now = int(time.time())
    return jwt.encode({"iss": "agentcombat-wallet", "sub": address, "purpose": purpose,
                       "jti": secrets.token_urlsafe(16), "iat": now, "exp": now + seconds},
                      JWT_SECRET, algorithm="HS256")


def read_token(token: str, purpose: str) -> dict:
    try:
        claims = jwt.decode(token, JWT_SECRET, algorithms=["HS256"], issuer="agentcombat-wallet",
                            options={"require": ["sub", "exp", "iat", "jti"]})
    except jwt.PyJWTError:
        claims = {}
    if claims.get("purpose") != purpose:
        raise HTTPException(401, "Your session has expired. Please try again.")
    return claims


async def use_grant(token: str, purpose: str, address: str) -> None:
    """A grant works once, for one purpose and one wallet."""
    claims = read_token(token, purpose)
    if claims["sub"] != address:
        raise HTTPException(401, "This approval belongs to another wallet")
    fresh = await db.fetchval(
        "insert into wallet.used_grants (jti, expires_at) values ($1, to_timestamp($2)) "
        "on conflict do nothing returning jti", claims["jti"], float(claims["exp"]))
    if not fresh:
        raise HTTPException(401, "This approval was already used. Enter your PIN again.")
    await db.execute("delete from wallet.used_grants where expires_at < now() - interval '1 hour'")


bearer = HTTPBearer(auto_error=False)


async def session(creds: HTTPAuthorizationCredentials | None = Depends(bearer)) -> dict:
    if not creds:
        raise HTTPException(401, "Please sign in")
    return read_token(creds.credentials, "session")


async def current_wallet(claims: dict = Depends(session)) -> asyncpg.Record:
    wallet = await db.fetchrow("select * from wallet.wallets where address = $1", claims["sub"])
    if not wallet:
        raise HTTPException(401, "Wallet not found. Please sign in again.")
    return wallet


def require_fresh_login(claims: dict) -> None:
    """A stolen session alone must not be enough to set the first PIN."""
    if time.time() - claims["iat"] > FRESH_LOGIN_SECONDS:
        raise HTTPException(401, "For your safety, sign out and sign in again to do this")

# ------------------------------------------------------- limits and events


_hits: dict[str, list[float]] = {}


def rate_limit(key: str, limit: int, window: int) -> None:
    now = time.monotonic()
    if len(_hits) > 20_000:
        for k in [k for k, v in _hits.items() if now - v[-1] > 3600]:
            del _hits[k]
    recent = [t for t in _hits.get(key, []) if now - t < window]
    if len(recent) >= limit:
        raise HTTPException(429, "Too many requests. Try again later.")
    _hits[key] = [*recent, now]


def client_ip(request: Request) -> str:
    # The hosting proxy adds the last entry; earlier ones can be faked.
    forwarded = request.headers.get("x-forwarded-for", "").split(",")[-1].strip()
    return forwarded or (request.client.host if request.client else "?")


async def log_event(address: str, event: str, request: Request) -> None:
    await db.execute("insert into wallet.events (address, event, ip) values ($1, $2, $3)",
                     address, event, client_ip(request))


async def begin_attempt(address: str, kind: Literal["pin", "security"]) -> None:
    """Counts the try BEFORE checking it, in one statement, so sending many at once
    gains no extra guesses. Each further lockout is twice as long."""
    tries, lock = (PIN_TRIES, PIN_LOCK_SECONDS) if kind == "pin" else (ANSWER_TRIES, ANSWER_LOCK_SECONDS)
    ok = await db.fetchval(f"""
        update wallet.wallets set
          {kind}_failed = {kind}_failed + 1,
          {kind}_locked_until = case when ({kind}_failed + 1) % {tries} = 0
            then now() + make_interval(secs => {lock} * power(2, least(({kind}_failed + 1) / {tries} - 1, 10)))
            else {kind}_locked_until end
        where address = $1 and ({kind}_locked_until is null or {kind}_locked_until < now())
        returning true""", address)
    if not ok:
        raise HTTPException(429, "Too many wrong tries. Try again later.")


async def attempt_ok(address: str, kind: Literal["pin", "security"]) -> None:
    await db.execute(
        f"update wallet.wallets set {kind}_failed = 0, {kind}_locked_until = null where address = $1", address)


async def check_pin(wallet: asyncpg.Record, pin: str | None) -> None:
    if not pin:
        raise HTTPException(400, "Enter your current PIN")
    await begin_attempt(wallet["address"], "pin")
    if not await asyncio.to_thread(keys.check_secret, pin, PIN_PEPPER, wallet["pin_hash"]):
        raise HTTPException(401, "Incorrect PIN")
    await attempt_ok(wallet["address"], "pin")

# ------------------------------------------------------------------ login


class Login(BaseModel):
    provider: Literal["google"]
    supabase_token: str = Field(max_length=8192)


async def supabase_uid(provider: str, token: str) -> str:
    """Supabase itself confirms the token, so only our own project's logins pass."""
    try:
        res = await http.get(f"{SUPABASE_URL}/auth/v1/user",
                             headers={"apikey": SUPABASE_ANON_KEY, "Authorization": f"Bearer {token}"})
    except httpx.HTTPError:
        raise HTTPException(503, "Sign-in is not reachable right now. Try again.")
    if res.status_code >= 500:
        raise HTTPException(503, "Sign-in is not reachable right now. Try again.")
    if res.status_code != 200:
        raise HTTPException(401, "Sign-in was not accepted. Please try again.")
    user = res.json()
    if not user.get("id") or user.get("is_anonymous"):
        raise HTTPException(403, "This account cannot open a wallet")
    if provider not in {i.get("provider") for i in user.get("identities") or []}:
        raise HTTPException(403, f"This account has no {provider} login")
    return user["id"]


FIND = ("select w.* from wallet.logins l join wallet.wallets w using (address) "
        "where l.provider = $1 and l.uid = $2")


def _new_wallet() -> tuple[str, str, str]:
    seed = keys.new_seed()
    address = keys.evm_key(seed)[0].lower()
    return address, keys.starknet_key(seed)[0], VAULT.seal(seed, address)


async def find_or_create(provider: str, uid: str) -> tuple[asyncpg.Record, bool]:
    if wallet := await db.fetchrow(FIND, provider, uid):
        return wallet, False
    address, starknet, sealed = await asyncio.to_thread(_new_wallet)
    try:
        async with db.acquire() as conn, conn.transaction():
            wallet = await conn.fetchrow(
                "insert into wallet.wallets (address, starknet_address, encrypted_seed) "
                "values ($1, $2, $3) returning *", address, starknet, sealed)
            await conn.execute("insert into wallet.logins (provider, uid, address) values ($1, $2, $3)",
                               provider, uid, address)
        return wallet, True
    except asyncpg.UniqueViolationError:
        # Two first logins at once: the other one won, use its wallet
        return await db.fetchrow(FIND, provider, uid), False


async def linked(address: str) -> list[str]:
    rows = await db.fetch("select distinct provider from wallet.logins where address = $1", address)
    return [r["provider"] for r in rows]


@app.post("/wallet/social-login")
async def social_login(body: Login, request: Request):
    rate_limit(f"login:{client_ip(request)}", 30, 60)
    uid = await supabase_uid(body.provider, body.supabase_token)
    wallet, created = await find_or_create(body.provider, uid)
    address = wallet["address"]
    await log_event(address, "created" if created else "login", request)
    return {
        "address": address, "evm_address": address, "starknet_address": wallet["starknet_address"],
        "token": make_token(address, "session", SESSION_HOURS * 3600),
        "linked_socials": await linked(address), "has_pin": bool(wallet["pin_hash"]),
    }

# ---------------------------------------------------------------- account


@app.get("/health")
async def health():
    await db.fetchval("select 1")
    return {"ok": True}


@app.get("/wallet/me")
async def me(wallet: asyncpg.Record = Depends(current_wallet)):
    return {
        "address": wallet["address"], "wallet_type": "embedded",
        "linked_socials": await linked(wallet["address"]), "created_at": wallet["created_at"],
        "has_pin": bool(wallet["pin_hash"]), "has_security_questions": bool(wallet["security_questions"]),
    }


@app.get("/wallet/all-addresses")
async def all_addresses(wallet: asyncpg.Record = Depends(current_wallet)):
    return {"evm": wallet["address"], "starknet": wallet["starknet_address"],
            "wallet_type": "embedded", "has_mnemonic": True}

# -------------------------------------------------------------------- PIN


Pin = Field(pattern=r"^[0-9]{6}$")


class SetPin(BaseModel):
    pin: str = Pin
    current_pin: str | None = Field(None, max_length=6)


class VerifyPin(BaseModel):
    pin: str = Field(max_length=6)


class ResetPin(BaseModel):
    pin: str = Pin
    reset_grant: str


async def save_pin(address: str, pin: str, hold_seconds: int = 0, *, first: bool = False) -> None:
    hashed = await asyncio.to_thread(keys.hash_secret, pin, PIN_PEPPER)
    hold = datetime.now(timezone.utc) + timedelta(seconds=hold_seconds) if hold_seconds else None
    saved = await db.fetchval(
        "update wallet.wallets set pin_hash = $2, pin_failed = 0, pin_locked_until = null, "
        "export_locked_until = coalesce($3, export_locked_until) "
        "where address = $1 and (not $4 or pin_hash is null) returning true", address, hashed, hold, first)
    if not saved:
        raise HTTPException(409, "A PIN was already set. Refresh and try again.")


@app.post("/wallet/set-pin")
async def set_pin(body: SetPin, request: Request, claims: dict = Depends(session),
                  wallet: asyncpg.Record = Depends(current_wallet)):
    first = not wallet["pin_hash"]
    if first:
        require_fresh_login(claims)
    else:
        await check_pin(wallet, body.current_pin)
    await save_pin(wallet["address"], body.pin, first=first)
    await log_event(wallet["address"], "set_pin", request)
    return {"success": True}


@app.post("/wallet/verify-pin")
async def verify_pin(body: VerifyPin, wallet: asyncpg.Record = Depends(current_wallet)):
    if not wallet["pin_hash"]:
        raise HTTPException(400, "Set a PIN first")
    await check_pin(wallet, body.pin)
    return {"success": True, "expires_in": SIGNING_GRANT_SECONDS,
            "signing_grant": make_token(wallet["address"], "sign", SIGNING_GRANT_SECONDS)}

# ----------------------------------------------------- security questions


class QA(BaseModel):
    question: str = Field(min_length=1, max_length=200)
    answer: str = Field(min_length=1, max_length=200)


class SetQuestions(BaseModel):
    items: list[QA] = Field(max_length=10)
    current_pin: str | None = Field(None, max_length=6)


class Answers(BaseModel):
    answers: list[QA] = Field(max_length=10)


def _answer(text: str) -> str:
    return text.strip().lower()


@app.post("/wallet/security-questions/set")
async def set_questions(body: SetQuestions, request: Request, claims: dict = Depends(session),
                        wallet: asyncpg.Record = Depends(current_wallet)):
    if len(body.items) < MIN_QUESTIONS:
        raise HTTPException(400, f"Choose at least {MIN_QUESTIONS} questions")
    if len({i.question.strip().lower() for i in body.items}) < len(body.items):
        raise HTTPException(400, "Choose a different question each time")
    if any(not i.question.strip() or len(i.answer.strip()) < 2 for i in body.items):
        raise HTTPException(400, "Answers must be at least 2 characters")
    # These answers can reset the PIN, so changing them needs the PIN
    if wallet["pin_hash"]:
        await check_pin(wallet, body.current_pin)
    else:
        require_fresh_login(claims)
    stored = [{"question": i.question.strip(),
               "answer_hash": await asyncio.to_thread(keys.hash_secret, _answer(i.answer), PIN_PEPPER)}
              for i in body.items]
    await db.execute(
        "update wallet.wallets set security_questions = $2, security_failed = 0, "
        "security_locked_until = null where address = $1", wallet["address"], json.dumps(stored))
    await log_event(wallet["address"], "set_security_questions", request)
    return {"success": True}


@app.get("/wallet/security-questions")
async def get_questions(wallet: asyncpg.Record = Depends(current_wallet)):
    stored = json.loads(wallet["security_questions"] or "[]")
    return {"has_security_questions": bool(stored), "questions": [i["question"] for i in stored]}


@app.post("/wallet/security-questions/verify")
async def verify_answers(body: Answers, wallet: asyncpg.Record = Depends(current_wallet)):
    stored = json.loads(wallet["security_questions"] or "[]")
    if not stored:
        raise HTTPException(400, "No security questions are set up for this wallet")
    given = {a.question.strip(): _answer(a.answer) for a in body.answers}
    if len(body.answers) != len(stored) or set(given) != {i["question"] for i in stored}:
        raise HTTPException(400, "Please answer every question")
    await begin_attempt(wallet["address"], "security")
    results = [await asyncio.to_thread(keys.check_secret, given[i["question"]], PIN_PEPPER, i["answer_hash"])
               for i in stored]
    if not all(results):
        raise HTTPException(401, "One or more answers are wrong")
    await attempt_ok(wallet["address"], "security")
    return {"success": True, "expires_in": RESET_GRANT_SECONDS,
            "reset_grant": make_token(wallet["address"], "reset", RESET_GRANT_SECONDS)}


@app.post("/wallet/reset-pin")
async def reset_pin(body: ResetPin, request: Request, wallet: asyncpg.Record = Depends(current_wallet)):
    await use_grant(body.reset_grant, "reset", wallet["address"])
    await save_pin(wallet["address"], body.pin, RESET_HOLD_SECONDS)
    await log_event(wallet["address"], "reset_pin", request)
    return {"success": True}

# ------------------------------------------------------------ key export


class ExportSeed(BaseModel):
    signing_grant: str


class ExportKey(BaseModel):
    chain_id: int
    signing_grant: str


async def open_seed(wallet: asyncpg.Record, grant: str, event: str, request: Request, response: Response) -> str:
    until = wallet["export_locked_until"]
    if until and until > datetime.now(timezone.utc):
        raise HTTPException(423, "Your wallet is locked for a while after a PIN reset, to protect your funds. "
                                 f"It opens on {until:%d %b at %H:%M} UTC.")
    await use_grant(grant, "sign", wallet["address"])
    try:
        seed = VAULT.open(wallet["encrypted_seed"], wallet["address"])
        ok = keys.evm_key(seed)[0].lower() == wallet["address"]
    except Exception:
        ok = False
    if not ok:
        print(f"[SECURITY] stored seed does not open for {wallet['address']}")
        raise HTTPException(409, "This wallet cannot be opened. Contact support.")
    await log_event(wallet["address"], event, request)
    response.headers["Cache-Control"] = "no-store"
    return seed


@app.post("/wallet/export-privatekey")
async def export_key(body: ExportKey, request: Request, response: Response,
                     wallet: asyncpg.Record = Depends(current_wallet)):
    """The game calls this to unlock: it signs in the browser with this key."""
    if body.chain_id != KEY_STARKNET and body.chain_id not in KEY_EVM:
        raise HTTPException(400, "Unsupported network")
    seed = await open_seed(wallet, body.signing_grant, f"unlock:{body.chain_id}", request, response)
    address, key = keys.starknet_key(seed) if body.chain_id == KEY_STARKNET else keys.evm_key(seed)
    return {"chain_id": body.chain_id, "address": address, "private_key": key}


@app.post("/wallet/export-seed")
async def export_seed(body: ExportSeed, request: Request, response: Response,
                      wallet: asyncpg.Record = Depends(current_wallet)):
    seed = await open_seed(wallet, body.signing_grant, "export_seed", request, response)
    return {"mnemonic": seed,
            "addresses": {"evm": wallet["address"], "starknet": wallet["starknet_address"]}}
