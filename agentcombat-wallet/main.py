"""Agent Combat wallet: sign in with a social account, get one wallet for every chain.

The seed is stored encrypted. Reading a key needs a login AND a one-time grant,
which is only given for the right PIN or a passkey.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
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
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

load_dotenv()

import keys
import starknet_deploy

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
PASSKEY_SECONDS = 120           # how recent a passkey sign-in must be

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()  # empty = no Telegram login
ADMIN_KEY = os.getenv("ADMIN_KEY", "").strip()                    # empty = no admin endpoint

# chain_id -> which key to export. The EVM key is the same on every EVM chain.
EVM_CHAINS = (8453, 84532, 1, 10, 56, 100, 137, 250, 968, 1135, 42161, 42220, 43114, 1313161554, 1313161555)
EXPORTS = {900: keys.solana_key, 901: keys.stellar_key, 902: keys.starknet_key,
           **dict.fromkeys(EVM_CHAINS, keys.evm_key)}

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
    for task in list(_tasks):
        task.cancel()
    await http.aclose()
    await db.close()


app = FastAPI(title="Agent Combat Wallet", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(
    CORSMiddleware, allow_origins=CORS_ORIGINS, allow_credentials=False,
    allow_methods=["GET", "POST", "DELETE"], allow_headers=["Authorization", "Content-Type"])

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


async def step_up(claims: dict, wallet: asyncpg.Record, grant: str | None, *, needs_pin: bool = False) -> None:
    """Extra proof for changing logins: a PIN/passkey grant, or a login from the last minutes."""
    if grant:
        return await use_grant(grant, "sign", wallet["address"])
    if needs_pin and wallet["pin_hash"]:
        raise HTTPException(403, "Enter your PIN to do this")
    require_fresh_login(claims)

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


# Which of these work is decided in Supabase: only what is switched on there can sign in.
SupabaseProvider = Literal[
    "google", "github", "discord", "twitter", "facebook", "apple", "azure", "bitbucket", "gitlab",
    "figma", "kakao", "keycloak", "linkedin", "notion", "slack", "spotify", "twitch", "workos", "zoom",
    "email", "passkey"]
ALIASES = {"x": "twitter", "linkedin_oidc": "linkedin", "slack_oidc": "slack"}
Phone = Field(pattern=r"^\+[1-9][0-9]{7,14}$")


class Login(BaseModel):
    provider: SupabaseProvider | Literal["telegram"]
    supabase_token: str | None = Field(None, max_length=8192)
    credential: str | None = Field(None, max_length=4096)   # Telegram login widget data, as JSON


class LinkLogin(Login):
    signing_grant: str | None = None


class Unlink(BaseModel):
    provider: str = Field(max_length=20)
    signing_grant: str | None = None


class SendCode(BaseModel):
    phone_number: str = Phone


class PhoneLogin(SendCode):
    code: str = Field(pattern=r"^[0-9]{4,10}$")


class LinkPhone(PhoneLogin):
    signing_grant: str | None = None


async def supabase(method: str, path: str, token: str | None = None, body: dict | None = None) -> httpx.Response:
    headers = {"apikey": SUPABASE_ANON_KEY, **({"Authorization": f"Bearer {token}"} if token else {})}
    try:
        res = await http.request(method, f"{SUPABASE_URL}/auth/v1/{path}", headers=headers, json=body)
    except httpx.HTTPError:
        raise HTTPException(503, "Sign-in is not reachable right now. Try again.")
    if res.status_code >= 500:
        raise HTTPException(503, "Sign-in is not reachable right now. Try again.")
    return res


def require_passkey(token: str) -> None:
    """Call after Supabase accepted the token. Only a passkey used just now counts."""
    methods = jwt.decode(token, options={"verify_signature": False}).get("amr") or []
    used = max((int(m.get("timestamp") or 0) for m in methods
                if isinstance(m, dict) and m.get("method") == "passkey"), default=0)
    if not used:
        raise HTTPException(403, "Sign in with your passkey to do this")
    if time.time() - used > PASSKEY_SECONDS:
        raise HTTPException(401, "Use your passkey again")


async def supabase_uid(provider: str, token: str | None) -> str:
    """Supabase itself confirms the token, so only our own project's logins pass.
    The provider in the request is only a claim, so it is checked too."""
    if not token:
        raise HTTPException(400, "supabase_token is required")
    res = await supabase("GET", "user", token)
    if res.status_code != 200:
        raise HTTPException(401, "Sign-in was not accepted. Please try again.")
    user = res.json()
    if not user.get("id") or user.get("is_anonymous"):
        raise HTTPException(403, "This account cannot open a wallet")
    has = {ALIASES.get(i.get("provider"), i.get("provider")) for i in user.get("identities") or []}
    if provider == "passkey":
        require_passkey(token)
    elif provider == "email":
        if not (user.get("email") and user.get("email_confirmed_at")):
            raise HTTPException(403, "Confirm your email address first")
    elif provider not in has:
        raise HTTPException(403, f"This account has no {provider} login")
    return user["id"]


async def telegram_uid(credential: str | None) -> str:
    """Checks Telegram's signature, made with our bot token. Each one works once."""
    if not TELEGRAM_BOT_TOKEN:
        raise HTTPException(503, "Telegram login is not set up")
    try:
        data = json.loads(credential or "")
        given = str(data.pop("hash"))
        uid, signed_at = str(int(data["id"])), int(data["auth_date"])
    except (ValueError, KeyError, TypeError, AttributeError):
        raise HTTPException(400, "Telegram sign-in data is not valid")
    text = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    key = hashlib.sha256(TELEGRAM_BOT_TOKEN.encode()).digest()
    if not hmac.compare_digest(hmac.new(key, text.encode(), hashlib.sha256).hexdigest().encode(), given.encode()):
        raise HTTPException(401, "Telegram sign-in was not accepted")
    if abs(time.time() - signed_at) > 600:
        raise HTTPException(401, "Telegram sign-in expired. Try again.")
    if not await db.fetchval(
            "insert into wallet.used_grants (jti, expires_at) values ($1, to_timestamp($2)) "
            "on conflict do nothing returning jti", f"telegram:{given}", float(signed_at + 600)):
        raise HTTPException(401, "Telegram sign-in was already used. Try again.")
    return uid


async def phone_uid(phone: str, code: str) -> str:
    rate_limit(f"code:{phone}", 6, 900)
    res = await supabase("POST", "verify", body={"phone": phone, "token": code, "type": "sms"})
    uid = (res.json().get("user") or {}).get("id") if res.status_code == 200 else None
    if not uid:
        raise HTTPException(401, "Wrong or expired code")
    return uid


async def prove(body: Login) -> str:
    if body.provider == "telegram":
        return await telegram_uid(body.credential)
    return await supabase_uid(body.provider, body.supabase_token)


# One Supabase account can have several logins (Google, email...). They share its uid,
# and so one wallet. Telegram ids are a separate kind of number.
FIND = ("select w.* from wallet.logins l join wallet.wallets w using (address) "
        "where l.uid = $2 and (l.provider = $1 or ($1 <> 'telegram' and l.provider <> 'telegram')) "
        "order by l.provider = $1 desc limit 1")
ADD_LOGIN = "insert into wallet.logins (provider, uid, address) values ($1, $2, $3) on conflict do nothing"


def _new_wallet() -> tuple[str, ...]:
    seed = keys.new_seed()
    address = keys.evm_key(seed)[0].lower()
    return (address, keys.starknet_key(seed)[0], keys.solana_key(seed)[0], keys.stellar_key(seed)[0],
            VAULT.seal(seed, address))


async def find_or_create(provider: str, uid: str) -> tuple[asyncpg.Record, bool]:
    if wallet := await db.fetchrow(FIND, provider, uid):
        await db.execute(ADD_LOGIN, provider, uid, wallet["address"])
        return wallet, False
    fresh = await asyncio.to_thread(_new_wallet)
    async with db.acquire() as conn, conn.transaction():
        # Two first logins at once must end up with the same wallet
        await conn.execute("select pg_advisory_xact_lock(hashtextextended($1, 0))", uid)
        wallet = await conn.fetchrow(FIND, provider, uid)
        created = wallet is None
        if created:
            wallet = await conn.fetchrow(
                "insert into wallet.wallets (address, starknet_address, solana_address, stellar_address, "
                "encrypted_seed) values ($1, $2, $3, $4, $5) returning *", *fresh)
        await conn.execute(ADD_LOGIN, provider, uid, wallet["address"])
    return wallet, created


async def linked(address: str) -> list[str]:
    rows = await db.fetch(
        "select distinct provider from wallet.logins where address = $1 order by 1", address)
    return [r["provider"] for r in rows]


async def open_session(provider: str, uid: str, request: Request) -> dict:
    wallet, created = await find_or_create(provider, uid)
    address = wallet["address"]
    await log_event(address, "created" if created else f"login:{provider}", request)
    return {
        "address": address, "evm_address": address, "starknet_address": wallet["starknet_address"],
        "solana_address": wallet["solana_address"], "stellar_address": wallet["stellar_address"],
        "token": make_token(address, "session", SESSION_HOURS * 3600),
        "linked_socials": await linked(address), "has_pin": bool(wallet["pin_hash"]),
    }


@app.post("/wallet/social-login")
async def social_login(body: Login, request: Request):
    rate_limit(f"login:{client_ip(request)}", 30, 60)
    return await open_session(body.provider, await prove(body), request)


@app.post("/auth/phone/send-otp")
async def phone_send(body: SendCode, request: Request):
    rate_limit(f"sms-ip:{client_ip(request)}", 5, 3600)
    rate_limit(f"sms:{body.phone_number}", 3, 3600)
    res = await supabase("POST", "otp", body={"phone": body.phone_number, "channel": "sms"})
    if res.status_code not in (200, 204):
        raise HTTPException(400, "Could not send a code to this number")
    return {"success": True}


@app.post("/auth/phone/verify-otp")
async def phone_login(body: PhoneLogin, request: Request):
    rate_limit(f"code-ip:{client_ip(request)}", 20, 3600)
    return await open_session("phone", await phone_uid(body.phone_number, body.code), request)

# --------------------------------------------------------- linked logins


async def link(wallet: asyncpg.Record, provider: str, uid: str, request: Request) -> dict:
    address = wallet["address"]
    async with db.acquire() as conn, conn.transaction():
        await conn.execute("select pg_advisory_xact_lock(hashtextextended($1, 0))", uid)
        owner = await conn.fetchrow(FIND, provider, uid)
        if owner and owner["address"] != address:
            raise HTTPException(409, f"This {provider} account already has its own wallet")
        await conn.execute(ADD_LOGIN, provider, uid, address)
    await log_event(address, f"link:{provider}", request)
    return {"success": True, "linked_socials": await linked(address)}


@app.post("/wallet/link-social")
async def link_social(body: LinkLogin, request: Request, claims: dict = Depends(session),
                      wallet: asyncpg.Record = Depends(current_wallet)):
    # A passkey can unlock the keys, so adding one needs the PIN when there is one
    await step_up(claims, wallet, body.signing_grant, needs_pin=body.provider == "passkey")
    return await link(wallet, body.provider, await prove(body), request)


@app.post("/wallet/link-phone")
async def link_phone(body: LinkPhone, request: Request, claims: dict = Depends(session),
                     wallet: asyncpg.Record = Depends(current_wallet)):
    await step_up(claims, wallet, body.signing_grant)
    return await link(wallet, "phone", await phone_uid(body.phone_number, body.code), request)


@app.delete("/wallet/unlink-social")
async def unlink_social(body: Unlink, request: Request, claims: dict = Depends(session),
                        wallet: asyncpg.Record = Depends(current_wallet)):
    address = wallet["address"]
    await step_up(claims, wallet, body.signing_grant)
    async with db.acquire() as conn, conn.transaction():
        # Locked, so two removals at once can't leave a wallet with no way in
        await conn.execute("select 1 from wallet.wallets where address = $1 for update", address)
        have = {r["provider"] for r in await conn.fetch(
            "select provider from wallet.logins where address = $1", address)}
        if body.provider not in have:
            raise HTTPException(400, f"{body.provider} is not linked to this wallet")
        if len(have) == 1:
            raise HTTPException(400, "You can't remove your only way to sign in")
        await conn.execute("delete from wallet.logins where address = $1 and provider = $2", address, body.provider)
    await log_event(address, f"unlink:{body.provider}", request)
    return {"success": True, "linked_socials": await linked(address)}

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


@app.get("/wallet/addresses")
@app.get("/wallet/all-addresses")
async def all_addresses(wallet: asyncpg.Record = Depends(current_wallet)):
    return {"evm": wallet["address"], "starknet": wallet["starknet_address"],
            "solana": wallet["solana_address"], "stellar": wallet["stellar_address"],
            "wallet_type": "embedded", "has_mnemonic": True}

# -------------------------------------------------------------------- PIN


Pin = Field(pattern=r"^[0-9]{6}$")


class SetPin(BaseModel):
    pin: str = Pin
    current_pin: str | None = Field(None, max_length=6)


class VerifyPin(BaseModel):
    pin: str = Field(max_length=6)


class PasskeyGrant(BaseModel):
    supabase_token: str = Field(max_length=8192)


class ClearPin(BaseModel):
    reset_grant: str


class ResetPin(BaseModel):
    pin: str = Pin
    reset_grant: str


def signing_grant(wallet: asyncpg.Record) -> dict:
    return {"success": True, "expires_in": SIGNING_GRANT_SECONDS,
            "signing_grant": make_token(wallet["address"], "sign", SIGNING_GRANT_SECONDS)}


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
    return signing_grant(wallet)


@app.post("/wallet/passkey-signing-grant")
async def passkey_grant(body: PasskeyGrant, wallet: asyncpg.Record = Depends(current_wallet)):
    """Instead of the PIN: a passkey linked to this wallet, used in the last two minutes."""
    uid = await supabase_uid("passkey", body.supabase_token)
    if not await db.fetchval("select true from wallet.logins where provider = 'passkey' and uid = $1 and address = $2",
                             uid, wallet["address"]):
        raise HTTPException(403, "This passkey is not linked to your wallet")
    return signing_grant(wallet)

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


@app.post("/wallet/reset-pin-clear")
async def clear_pin(body: ClearPin, request: Request, wallet: asyncpg.Record = Depends(current_wallet)):
    """Removes the PIN and the questions, to start over. Keys stay locked for a while."""
    await use_grant(body.reset_grant, "reset", wallet["address"])
    await db.execute(
        "update wallet.wallets set pin_hash = null, pin_failed = 0, pin_locked_until = null, "
        "security_questions = null, security_failed = 0, security_locked_until = null, "
        "export_locked_until = now() + make_interval(secs => $2) where address = $1",
        wallet["address"], float(RESET_HOLD_SECONDS))
    await log_event(wallet["address"], "clear_pin", request)
    return {"success": True}

# ------------------------------------------------------------ key export


class ExportSeed(BaseModel):
    signing_grant: str


class ExportKey(BaseModel):
    chain_id: int
    signing_grant: str


def read_seed(wallet: asyncpg.Record) -> str:
    """The only way a seed is opened. Refuses one that is not this wallet's own."""
    try:
        seed = VAULT.open(wallet["encrypted_seed"], wallet["address"])
        ok = keys.evm_key(seed)[0].lower() == wallet["address"]
    except Exception:
        ok = False
    if not ok:
        print(f"[SECURITY] stored seed does not open for {wallet['address']}")
        raise HTTPException(409, "This wallet cannot be opened. Contact support.")
    return seed


async def open_seed(wallet: asyncpg.Record, grant: str, event: str, request: Request, response: Response) -> str:
    until = wallet["export_locked_until"]
    if until and until > datetime.now(timezone.utc):
        raise HTTPException(423, "Your wallet is locked for a while after a PIN reset, to protect your funds. "
                                 f"It opens on {until:%d %b at %H:%M} UTC.")
    await use_grant(grant, "sign", wallet["address"])
    seed = read_seed(wallet)
    await log_event(wallet["address"], event, request)
    response.headers["Cache-Control"] = "no-store"
    return seed


@app.post("/wallet/export-privatekey")
async def export_key(body: ExportKey, request: Request, response: Response,
                     wallet: asyncpg.Record = Depends(current_wallet)):
    """The game calls this to unlock: it signs in the browser with this key."""
    if body.chain_id not in EXPORTS:
        raise HTTPException(400, "Unsupported network")
    seed = await open_seed(wallet, body.signing_grant, f"unlock:{body.chain_id}", request, response)
    address, key = EXPORTS[body.chain_id](seed)
    return {"chain_id": body.chain_id, "address": address, "private_key": key}


@app.post("/wallet/export-seed")
async def export_seed(body: ExportSeed, request: Request, response: Response,
                      wallet: asyncpg.Record = Depends(current_wallet)):
    seed = await open_seed(wallet, body.signing_grant, "export_seed", request, response)
    return {"mnemonic": seed,
            "addresses": {"evm": wallet["address"], "starknet": wallet["starknet_address"],
                          "solana": wallet["solana_address"], "stellar": wallet["stellar_address"]}}

# ------------------------------------------------- Starknet account setup


_tasks: set[asyncio.Task] = set()   # kept, or Python may drop a running task


def in_background(job) -> None:
    task = asyncio.create_task(job)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def deploy_wallet(wallet: asyncpg.Record) -> None:
    """The wallet must be claimed first."""
    try:
        pub = keys.private_to_stark_key(int(keys.starknet_key(read_seed(wallet))[1], 16))
        await starknet_deploy.deploy(db, wallet["address"], pub)
    except Exception as e:   # never let one wallet stop the rest
        print(f"[starknet] {wallet['address']}: {e!r}")


@app.get("/wallet/starknet-status")
async def starknet_status(wallet: asyncpg.Record = Depends(current_wallet)):
    return {"address": wallet["starknet_address"], "network": starknet_deploy.NETWORK,
            "status": wallet["starknet_status"] or "not_started", "tx": wallet["starknet_tx"]}


@app.post("/wallet/deploy-starknet")
async def deploy_starknet(wallet: asyncpg.Record = Depends(current_wallet)):
    """The website asks for this on a player's first Starknet action, not at login, so
    nothing is spent on players who never use Starknet. Runs in the background; ask
    /wallet/starknet-status for the result. "unavailable" = not today, the daily cap is used up."""
    if not starknet_deploy.configured:
        raise HTTPException(503, "Free Starknet setup is not switched on")
    rate_limit(f"starknet:{wallet['address']}", 5, 3600)
    if await starknet_deploy.claim(db, wallet["address"]):
        in_background(deploy_wallet(wallet))
        return {"status": "pending"}
    status = await db.fetchval("select starknet_status from wallet.wallets where address = $1", wallet["address"])
    return {"status": status if status in ("pending", "deployed") else "unavailable"}


@app.post("/admin/starknet-provision-all")
async def deploy_all(limit: int = 25, x_admin_key: str = Header("")):
    """Sets up existing wallets, one after another. Repeat until queued is 0."""
    if not ADMIN_KEY or not hmac.compare_digest(x_admin_key.encode(), ADMIN_KEY.encode()):
        raise HTTPException(403, "Forbidden")
    if not starknet_deploy.configured:
        raise HTTPException(503, "Free Starknet setup is not switched on")
    wallets = await db.fetch("select * from wallet.wallets where starknet_status is null or starknet_status = 'failed' "
                             "order by created_at limit $1", max(1, min(limit, 200)))

    async def run():
        for w in wallets:
            if await starknet_deploy.claim(db, w["address"]):
                await deploy_wallet(w)
    in_background(run())
    return {"queued": len(wallets)}
