"""Runs the real service against a real, EMPTY Postgres:
    TEST_DATABASE_URL=postgresql://postgres@localhost:5433/postgres python tests/test_wallet.py
Google/Supabase is replaced by a stub; everything else is real."""
import asyncio, hashlib, hmac, json, os, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
url = os.environ["TEST_DATABASE_URL"]
assert "localhost" in url or "127.0.0.1" in url, "tests only run on a local database"
os.environ.update(DATABASE_URL=url, WALLET_ENC_KEY="e" * 40, JWT_SECRET="j" * 40, PIN_PEPPER="p" * 40,
                  SUPABASE_URL="https://auth.test", SUPABASE_ANON_KEY="anon",
                  CORS_ORIGINS="https://agentcombat.xyz", SESSION_HOURS="24", RESET_HOLD_SECONDS="86400",
                  TELEGRAM_BOT_TOKEN="bot", ADMIN_KEY="admin", STARKNET_RPC_URL="http://localhost:1",
                  STARKNET_FUNDER_ADDRESS="0x1", STARKNET_FUNDER_PRIVATE_KEY="0x2")
import httpx
import main


TOKENS = {}


def account(uid, *providers, passkey_age=None, **extra):
    amr = [] if passkey_age is None else [{"method": "passkey", "timestamp": int(time.time()) - passkey_age}]
    token = main.jwt.encode({"sub": uid, "amr": amr, "n": len(TOKENS)}, "s" * 32, algorithm="HS256")
    TOKENS[token] = {"id": uid, "identities": [{"provider": p} for p in providers], **extra}
    return token


def telegram(uid, age=0, bot="bot"):
    data = {"id": uid, "first_name": "T", "auth_date": int(time.time()) - age}
    text = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    data["hash"] = hmac.new(hashlib.sha256(bot.encode()).digest(), text.encode(), hashlib.sha256).hexdigest()
    return json.dumps(data)


def fake_supabase(req: httpx.Request) -> httpx.Response:
    assert req.headers["apikey"] == "anon"
    if req.url.path.endswith("/otp"):
        return httpx.Response(200, json={})
    if req.url.path.endswith("/verify"):
        body = json.loads(req.content)
        return httpx.Response(200, json={"user": {"id": "phone" + body["phone"]}}) if body["token"] == "123456" \
            else httpx.Response(403, json={"msg": "expired"})
    token = req.headers["authorization"].removeprefix("Bearer ")
    if token in TOKENS:
        return httpx.Response(200, json=TOKENS[token])
    assert req.url == "https://auth.test/auth/v1/user" and req.headers["apikey"] == "anon"
    if token == "bad":
        return httpx.Response(401, json={"msg": "invalid"})
    if token == "down":
        return httpx.Response(502)
    provider = "email" if token.startswith("email") else "google"
    return httpx.Response(200, json={"id": token, "is_anonymous": token == "anon", "identities": [{"provider": provider}]})


async def run():
    async with main.lifespan(main.app):
        async with main.lifespan(main.app):  # a second start on existing tables is fine
            pass
        async with main.lifespan(main.app):
            main.http = httpx.AsyncClient(transport=httpx.MockTransport(fake_supabase))
            await main.db.execute("truncate wallet.logins, wallet.used_grants, wallet.events, wallet.wallets")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://t") as c:
                await checks(c)
                await more_logins(c)
                await starknet_setup(c)


async def checks(c):
    async def call(method, path, want, token=None, **body):
        r = await c.request(method, path, json=body or None,
                            headers={"Authorization": f"Bearer {token}"} if token else {})
        assert r.status_code == want, f"{path}: {r.status_code} {r.text}"
        return r.json()

    async def login(uid, want=200):
        main._hits.clear()
        return await call("POST", "/wallet/social-login", want, provider="google", supabase_token=uid)

    async def grant(token, pin="123456"):
        return (await call("POST", "/wallet/verify-pin", 200, token, pin=pin))["signing_grant"]

    # login
    for bad, code in (("bad", 401), ("down", 503), ("anon", 403), ("email-user", 403)):
        await login(bad, code)
    await call("POST", "/wallet/social-login", 422, provider="myspace", supabase_token="a")
    many = await asyncio.gather(*(login("alice") for _ in range(8)))
    assert len({m["address"] for m in many}) == 1, "one account, one wallet"
    assert await main.db.fetchval("select count(*) from wallet.wallets") == 1
    alice, bob = many[0], await login("bob")
    assert alice["address"] != bob["address"] and alice["starknet_address"] != bob["starknet_address"]
    a, b = alice["token"], bob["token"]
    assert (await call("GET", "/wallet/me", 200, a))["has_pin"] is False
    assert (await call("GET", "/wallet/all-addresses", 200, a))["starknet"] == alice["starknet_address"]

    # sessions
    await call("GET", "/wallet/me", 401)
    await call("GET", "/wallet/me", 401, a[:-3] + "abc")
    await call("GET", "/wallet/me", 401, main.make_token(alice["address"], "sign", 60))
    await call("GET", "/wallet/me", 401, main.make_token(alice["address"], "session", -5))
    forged = main.jwt.encode({"sub": alice["address"], "purpose": "session"}, None, algorithm="none")
    await call("GET", "/wallet/me", 401, forged)

    # first PIN needs a recent login
    now = time.time
    main.time.time = lambda: now() - 3600
    old = main.make_token(alice["address"], "session", 7200)
    main.time.time = now
    await call("POST", "/wallet/set-pin", 401, old, pin="123456")
    await call("POST", "/wallet/verify-pin", 400, a, pin="123456")
    await call("POST", "/wallet/set-pin", 422, a, pin="12345")
    raced = await asyncio.gather(*(c.post("/wallet/set-pin", json={"pin": p}, headers={"Authorization": f"Bearer {a}"})
                                   for p in ("123456", "123456", "123456")))
    assert sorted({r.status_code for r in raced})[0] == 200
    await call("POST", "/wallet/set-pin", 400, a, pin="111111")
    await call("POST", "/wallet/set-pin", 401, a, pin="111111", current_pin="000000")

    # keys: one-time, right wallet only, right address
    g = await grant(a)
    await call("POST", "/wallet/export-privatekey", 401, b, chain_id=8453, signing_grant=g)
    await call("POST", "/wallet/export-privatekey", 400, a, chain_id=7, signing_grant=g)
    both = await asyncio.gather(*(c.post("/wallet/export-privatekey", json={"chain_id": 8453, "signing_grant": g},
                                         headers={"Authorization": f"Bearer {a}"}) for _ in range(5)))
    assert sorted(r.status_code for r in both) == [200, 401, 401, 401, 401], "a grant works once"
    evm = next(r for r in both if r.status_code == 200)
    assert evm.json()["address"].lower() == alice["address"] and evm.headers["cache-control"] == "no-store"
    stark = await call("POST", "/wallet/export-privatekey", 200, a, chain_id=902, signing_grant=await grant(a))
    assert stark["address"] == alice["starknet_address"]
    seed = await call("POST", "/wallet/export-seed", 200, a, signing_grant=await grant(a))
    assert len(seed["mnemonic"].split()) == 24
    await call("POST", "/wallet/export-seed", 401, a, signing_grant=a)

    # a seed copied onto another wallet does not open
    sealed = await main.db.fetchval("select encrypted_seed from wallet.wallets where address=$1", alice["address"])
    assert seed["mnemonic"].split()[0] not in sealed
    await call("POST", "/wallet/set-pin", 200, b, pin="222222")
    await main.db.execute("update wallet.wallets set encrypted_seed=$1 where address=$2", sealed, bob["address"])
    await call("POST", "/wallet/export-seed", 409, b, signing_grant=await grant(b, "222222"))

    # PIN lockout: 20 at once still gives only 5 guesses, then the right PIN waits too
    tries = await asyncio.gather(*(c.post("/wallet/verify-pin", json={"pin": f"{i:06}"},
                                          headers={"Authorization": f"Bearer {b}"}) for i in range(20)))
    codes = [r.status_code for r in tries]
    assert codes.count(401) == 5 and codes.count(429) == 15, codes
    await call("POST", "/wallet/verify-pin", 429, b, pin="222222")
    lock = "select extract(epoch from pin_locked_until - now()) from wallet.wallets where address=$1"
    assert 290 < await main.db.fetchval(lock, bob["address"]) <= 300
    await main.db.execute("update wallet.wallets set pin_locked_until = now() - interval '1s' where address=$1", bob["address"])
    for _ in range(5):
        await call("POST", "/wallet/verify-pin", 401, b, pin="999999")
    assert 590 < await main.db.fetchval(lock, bob["address"]) <= 600, "second lockout is longer"

    # security questions and PIN reset
    qa = [{"question": f"Q{i}", "answer": f"Ans {i}"} for i in range(3)]
    await call("POST", "/wallet/security-questions/set", 400, a, items=qa)            # needs the PIN
    await call("POST", "/wallet/security-questions/set", 400, a, items=qa[:2], current_pin="123456")
    await call("POST", "/wallet/security-questions/set", 200, a, items=qa, current_pin="123456")
    assert (await call("GET", "/wallet/security-questions", 200, a))["questions"] == ["Q0", "Q1", "Q2"]
    await call("POST", "/wallet/security-questions/verify", 400, a, answers=[qa[0]] * 3)
    await call("POST", "/wallet/security-questions/verify", 401, a, answers=[*qa[:2], {"question": "Q2", "answer": "no"}])
    qa[0]["answer"] = " ANS 0 "
    r = (await call("POST", "/wallet/security-questions/verify", 200, a, answers=qa))["reset_grant"]
    await call("POST", "/wallet/export-seed", 401, a, signing_grant=r)                # a reset is not a key grant
    await call("POST", "/wallet/reset-pin", 401, b, pin="654321", reset_grant=r)
    await call("POST", "/wallet/reset-pin", 200, a, pin="654321", reset_grant=r)
    await call("POST", "/wallet/reset-pin", 401, a, pin="777777", reset_grant=r)
    await call("POST", "/wallet/verify-pin", 401, a, pin="123456")
    await call("POST", "/wallet/export-seed", 423, a, signing_grant=await grant(a, "654321"))

    # only the game's site, and Supabase's public roles see nothing
    pre = {"Access-Control-Request-Method": "POST"}
    ok = await c.options("/wallet/me", headers={"Origin": "https://agentcombat.xyz", **pre})
    no = await c.options("/wallet/me", headers={"Origin": "https://evil.example", **pre})
    assert "access-control-allow-origin" in ok.headers and "access-control-allow-origin" not in no.headers
    await main.db.execute("do $$ begin create role anon; exception when duplicate_object then null; end $$")
    async with main.db.acquire() as conn:
        await conn.execute("set role anon")
        try:
            await conn.fetch("select * from wallet.wallets")
            raise AssertionError("anon could read wallets")
        except main.asyncpg.InsufficientPrivilegeError:
            pass
        await conn.execute("reset role")
    await call("GET", "/health", 200)


async def more_logins(c):
    async def call(method, path, want, token=None, **body):
        main._hits.clear()
        r = await c.request(method, path, json=body or None,
                            headers={"Authorization": f"Bearer {token}"} if token else {})
        assert r.status_code == want, f"{path}: {r.status_code} {r.text}"
        return r.json()

    async def login(provider, want=200, **how):
        return await call("POST", "/wallet/social-login", want, provider=provider, **how)

    # one Supabase account = one wallet, whichever login is used, even both at once
    both = account("carol", "google", "x", email="c@x.y", email_confirmed_at="2026-01-01")
    carol, again = await asyncio.gather(login("google", supabase_token=both), login("twitter", supabase_token=both))
    assert carol["address"] == again["address"]
    assert (await login("email", supabase_token=both))["linked_socials"] == ["email", "google", "twitter"]
    await login("discord", 403, supabase_token=both)
    await login("email", 403, supabase_token=account("mail", "email", email="m@x.y", email_confirmed_at=None))
    await login("google", 400)
    t = carol["token"]

    # Solana + Stellar, all from one seed
    where = await call("GET", "/wallet/addresses", 200, t)
    await call("POST", "/wallet/set-pin", 200, t, pin="123456")

    async def grant():
        return (await call("POST", "/wallet/verify-pin", 200, t, pin="123456"))["signing_grant"]
    for chain, name in ((900, "solana"), (901, "stellar"), (902, "starknet"), (84532, "evm")):
        out = await call("POST", "/wallet/export-privatekey", 200, t, chain_id=chain, signing_grant=await grant())
        assert out["address"].lower() == where[name].lower() and out["private_key"]

    # Telegram: signed by our bot, recent, once
    tg = telegram(777)
    first = await login("telegram", credential=tg)
    assert first["address"] != carol["address"]
    await login("telegram", 401, credential=tg)
    await login("telegram", 401, credential=telegram(777, bot="other"))
    await login("telegram", 401, credential=telegram(777, age=700))
    for junk in ("", "[]", "{}", '{"hash":"x"}', '{"hash":"é","id":1,"auth_date":1}'):
        assert (await c.post("/wallet/social-login", json={"provider": "telegram", "credential": junk})).status_code in (400, 401)
    assert (await login("telegram", credential=telegram(777, age=5)))["address"] == first["address"]
    # a Supabase account can't pose as a Telegram id
    assert (await login("google", supabase_token=account("777", "google")))["address"] != first["address"]

    # phone
    await call("POST", "/auth/phone/send-otp", 422, phone_number="0801")
    await call("POST", "/auth/phone/send-otp", 200, phone_number="+2348012345678")
    await call("POST", "/auth/phone/verify-otp", 401, phone_number="+2348012345678", code="000000")
    await call("POST", "/auth/phone/verify-otp", 200, phone_number="+2348012345678", code="123456")
    main._hits.clear()
    codes = [(await c.post("/auth/phone/verify-otp", json={"phone_number": "+2348000000000", "code": "000000"})).status_code
             for _ in range(8)]
    assert codes == [401] * 6 + [429] * 2

    # linking needs a fresh login or a PIN grant, and can't take over someone's login
    old_time = time.time
    main.time.time = lambda: old_time() - 3600
    stale = main.make_token(carol["address"], "session", 7200)
    main.time.time = old_time
    git = account("carol-git", "github")
    await call("POST", "/wallet/link-social", 401, stale, provider="github", supabase_token=git)
    await call("POST", "/wallet/link-social", 200, stale, provider="github", supabase_token=git, signing_grant=await grant())
    assert (await login("github", supabase_token=git))["address"] == carol["address"]
    await call("POST", "/wallet/link-social", 409, t, provider="telegram", credential=telegram(777, age=9))
    await call("POST", "/wallet/link-phone", 409, t, phone_number="+2348012345678", code="123456")
    await call("POST", "/wallet/link-phone", 200, t, phone_number="+2348099999999", code="123456")
    await call("POST", "/wallet/link-social", 401, provider="github", supabase_token=git)

    # passkeys: PIN to add, then they work instead of the PIN, only when just used
    key = account("carol-key", "email", passkey_age=5)
    await call("POST", "/wallet/passkey-signing-grant", 403, t, supabase_token=key)
    await call("POST", "/wallet/link-social", 403, t, provider="passkey", supabase_token=key)
    await call("POST", "/wallet/link-social", 200, t, provider="passkey", supabase_token=key, signing_grant=await grant())
    g = (await call("POST", "/wallet/passkey-signing-grant", 200, t, supabase_token=key))["signing_grant"]
    await call("POST", "/wallet/export-seed", 200, t, signing_grant=g)
    await call("POST", "/wallet/passkey-signing-grant", 401, t, supabase_token=account("carol-key", "email", passkey_age=300))
    await call("POST", "/wallet/passkey-signing-grant", 403, t, supabase_token=account("carol-key", "google"))
    await call("POST", "/wallet/passkey-signing-grant", 403, first["token"], supabase_token=key)

    # unlinking never removes the last way in, even with requests at the same time
    await call("DELETE", "/wallet/unlink-social", 400, first["token"], provider="telegram")
    await call("DELETE", "/wallet/unlink-social", 400, t, provider="slack")
    left = await call("DELETE", "/wallet/unlink-social", 200, t, provider="github")
    assert "github" not in left["linked_socials"]
    main._hits.clear()
    await asyncio.gather(*(c.request("DELETE", "/wallet/unlink-social", json={"provider": p},
                                     headers={"Authorization": f"Bearer {t}"}) for p in left["linked_socials"]))
    assert len((await call("GET", "/wallet/me", 200, t))["linked_socials"]) == 1

    # clearing the PIN with the answers keeps the keys locked for a while
    qa = [{"question": f"Q{i}", "answer": f"Ans {i}"} for i in range(3)]
    await call("POST", "/wallet/security-questions/set", 200, t, items=qa, current_pin="123456")
    r = (await call("POST", "/wallet/security-questions/verify", 200, t, answers=qa))["reset_grant"]
    await call("POST", "/wallet/reset-pin-clear", 200, t, reset_grant=r)
    me = await call("GET", "/wallet/me", 200, t)
    assert not me["has_pin"] and not me["has_security_questions"]
    await call("POST", "/wallet/set-pin", 200, t, pin="123456")
    await call("POST", "/wallet/export-seed", 423, t, signing_grant=await grant())


async def starknet_setup(c):
    """The network is replaced by a stub that runs the funder's calls; the rest is real."""
    sd = main.starknet_deploy
    from starknet_py.net.client_errors import ClientError
    from starknet_py.net.client_models import ResourceBounds, ResourceBoundsMapping
    chain, sent = {"deployed": set(), "balance": 10**18, "fail": False}, []

    class Client:
        def __init__(self, node_url): pass
        async def get_class_hash_at(self, a):
            if a not in chain["deployed"]:
                raise ClientError("Contract not found")
        async def wait_for_tx(self, h): pass

    class Funder:
        def __init__(self, **_): pass
        async def get_nonce(self): return len(sent)
        async def get_balance(self, _): return chain["balance"]
        async def execute_v3(self, call, nonce, resource_bounds):
            await asyncio.sleep(0.01)
            if chain["fail"]:
                raise RuntimeError("node is down")
            assert nonce == len(sent), "two transactions used one nonce"
            assert call.to_addr == sd.DEPLOYER   # never a transfer to the player
            class_hash, salt, unique, size, *args = call.calldata
            assert unique == 0 and size == len(args) == 3
            sent.append(sd.keys.compute_address(
                salt=salt, class_hash=class_hash, constructor_calldata=args, deployer_address=0))
            chain["deployed"].add(sent[-1])
            return type("R", (), {"transaction_hash": 0xD})

    async def bounds(*_):
        return ResourceBoundsMapping(l1_gas=ResourceBounds(100, 5), l2_gas=ResourceBounds(0, 0),
                                     l1_data_gas=ResourceBounds(0, 0))
    sd.FullNodeClient, sd.Account, sd.fee_bounds = Client, Funder, bounds

    async def login(uid):
        main._hits.clear()
        r = (await c.post("/wallet/social-login", json={"provider": "google", "supabase_token": uid})).json()
        return r["starknet_address"], {"Authorization": f"Bearer {r['token']}"}

    async def settle():
        await asyncio.gather(*main._tasks)

    async def start(h):
        r = await c.post("/wallet/deploy-starknet", headers=h)
        assert r.status_code == 200, r.text
        return r.json()["status"]

    async def status(h):
        return (await c.get("/wallet/starknet-status", headers=h)).json()["status"]

    # signing in costs nothing; asking many times deploys once, at the player's own address
    addr, h = await login("dave")
    await settle()
    assert await status(h) == "not_started" and not sent
    assert [await start(h) for _ in range(4)] == ["pending"] * 4
    await settle()
    assert await status(h) == "deployed" and sent == [int(addr, 16)]
    assert await start(h) == "deployed" and len(sent) == 1

    # a failure can be tried again
    addr, h = await login("erin")
    chain["fail"] = True
    await start(h); await settle()
    assert await status(h) == "failed" and len(sent) == 1
    chain["fail"] = False
    await start(h); await settle()
    assert await status(h) == "deployed" and sent[1:] == [int(addr, 16)]

    # an empty funder sends nothing, and an account the player deployed is only recorded
    addr, h = await login("fay")
    chain["balance"] = 499
    await start(h); await settle()
    assert await status(h) == "failed" and len(sent) == 2
    chain["balance"] = 10**18
    chain["deployed"].add(int(addr, 16))
    await start(h); await settle()
    assert await status(h) == "deployed" and len(sent) == 2

    # the daily cap holds when players arrive together, also through the admin endpoint
    sd.DAILY_CAP = 5
    assert (await c.post("/admin/starknet-provision-all")).status_code == 403
    assert (await c.post("/admin/starknet-provision-all", headers={"x-admin-key": "é".encode()})).status_code == 403
    players = [(await login(f"p{i}"))[1] for i in range(5)]
    assert sorted(await asyncio.gather(*map(start, players))) == ["pending"] * 2 + ["unavailable"] * 3
    assert (await c.post("/admin/starknet-provision-all", headers={"x-admin-key": "admin"})).json()["queued"] > 0
    await settle()
    assert len(sent) == 4, sent


asyncio.run(run())
print("all wallet checks passed")
