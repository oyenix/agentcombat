"""Runs the real service against a real, EMPTY Postgres:
    TEST_DATABASE_URL=postgresql://postgres@localhost:5433/postgres python tests/test_wallet.py
Google/Supabase is replaced by a stub; everything else is real."""
import asyncio, os, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
url = os.environ["TEST_DATABASE_URL"]
assert "localhost" in url or "127.0.0.1" in url, "tests only run on a local database"
os.environ.update(DATABASE_URL=url, WALLET_ENC_KEY="e" * 40, JWT_SECRET="j" * 40, PIN_PEPPER="p" * 40,
                  SUPABASE_URL="https://auth.test", SUPABASE_ANON_KEY="anon",
                  CORS_ORIGINS="https://agentcombat.xyz", SESSION_HOURS="24", RESET_HOLD_SECONDS="86400")
import httpx
import main


def fake_supabase(req: httpx.Request) -> httpx.Response:
    token = req.headers["authorization"].removeprefix("Bearer ")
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
    await call("POST", "/wallet/social-login", 422, provider="twitter", supabase_token="a")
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
    await call("POST", "/wallet/export-privatekey", 400, a, chain_id=1, signing_grant=g)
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


asyncio.run(run())
print("all wallet checks passed")
