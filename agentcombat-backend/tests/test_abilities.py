"""Signature abilities, and who may fight as whom. Run: python tests/test_abilities.py"""

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
_dir = tempfile.TemporaryDirectory()
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_dir.name}/t.db"
os.environ["RPC_URL"] = "http://127.0.0.1:1"

from app.combat import abilities as ab
from app.combat.engine import CombatMatch
from app.engine.agent_engine import FighterState, Personality
from app.market.catalog import CATALOG


def st(i):
    return FighterState(token_id=i, name="x", personality=Personality(0), attack=70,
                        defense=70, speed=70, intelligence=0, level=1, tier=1)


def match(a="", b="", gap=300, t=4000):
    m = CombatMatch(st(1), st(2), seed=3, mods_a={"ability": a}, mods_b={"ability": b})
    m.t = t
    m.f[0].x, m.f[1].x = 500 - gap / 2, 500 + gap / 2
    return m


def run(m, ms):
    for _ in range(int(ms / 50)):
        m.tick(50)


def kinds(m, who):
    return [e["kind"] for e in m.log if e.get("who") == who]


def test_every_fighter_has_its_own():
    assert set(ab.ABILITIES) == {i.id for i in CATALOG if i.kind == "skin"}
    assert len(set(ab.ABILITIES.values())) == 12


def test_cooldown_and_no_ability():
    m = match("av_titan", t=1000)
    assert not m.input_skill(0), "nobody opens with a skill"
    m.t = 4000
    assert m.input_skill(0) and not m.input_skill(0)
    m.t += ab.ABILITIES["av_titan"].cooldown_ms
    assert m.input_skill(0)
    assert not match().input_skill(0)


def test_strikes():
    m = match("av_voltex", gap=700); m.input_skill(0); run(m, 350)
    assert "hit" in kinds(m, 0) and m.gap < 400, "Blitz closes the distance"
    m = match("av_orion", gap=760); m.input_skill(0); run(m, 700)
    assert "hit" in kinds(m, 0), "Rail Shot reaches"
    m = match("av_toxin"); m.input_skill(0); run(m, 500); hp = m.f[1].hp; run(m, 4200)
    assert 10 <= hp - m.f[1].hp <= 15 and not m.f[1].fx, "poison burns, then stops"
    m = match("av_frostblade"); m.input_skill(0); run(m, 450)
    assert m.f[1].windup_ms("light") > 1.4 * match().f[1].windup_ms("light")
    m = match("av_nexus"); m.f[1].super_meter = 50; m.input_skill(0); run(m, 450)
    assert m.f[1].stamina < 80 and m.f[0].super_meter > 20
    m = match("av_vixen"); m.input_skill(0); run(m, 450)
    x = m.f[1].x; m.input_move(1, -1); run(m, 200)
    assert m.f[1].x > x, "hexed: walking left goes right"
    m.input_attack(1, "light"); run(m, 700)
    assert "whiff" in kinds(m, 1) and "hex" not in m.f[1].fx
    m = match("av_zenith"); m.input_jump(1); run(m, 100); m.input_skill(0); run(m, 450)
    assert "hit" in kinds(m, 0) and m.gap > 480, "Nova can't be jumped and throws back"


def test_strikes_can_be_answered():
    for f, a in ab.ABILITIES.items():
        if a.kind != "strike":
            continue
        m = match(f); m.input_skill(0); run(m, a.windup_ms - 100); m.input_defend(1); run(m, 150)
        assert "parry" in kinds(m, 1) and not m.f[1].fx, f"{f} can be parried"


def test_self_skills():
    def swing(fighter):
        m = match(fighter); m.input_skill(0) if fighter else None
        m.input_attack(1, "light"); run(m, 450)
        return m
    plain = swing(""); lost = plain.f[0].max_hp - plain.f[0].hp
    assert lost > 0
    m = swing("av_titan")
    assert m.f[0].max_hp - m.f[0].hp < lost * 0.6 and m.f[0].x >= 350, "armoured, not pushed"
    m = swing("av_kensei")
    assert "parry" in kinds(m, 0) and m.f[1].hp < m.f[1].max_hp and m.f[0].hp == m.f[0].max_hp
    m = swing("av_nyx")
    assert m.f[0].hp == m.f[0].max_hp and "whiff" in kinds(m, 1)
    run(m, 600); m.input_attack(0, "light"); run(m, 700)
    assert any(e["kind"] == "hit" and e["crit"] for e in m.log if e["who"] == 0)
    m = match("av_rageon"); m.f[0].hp = 60; m.input_skill(0); m.input_attack(0, "light"); run(m, 700)
    assert m.f[0].hp > 60, "Berserk heals from hits"
    m = match("av_seraph"); m.f[0].hp = 60; m.f[0].fx["poison"] = 9e9; m.input_skill(0); run(m, 3200)
    assert "poison" not in m.f[0].fx and 70 <= m.f[0].hp <= 78


def test_every_super_is_different():
    assert set(ab.SUPERS) == set(ab.ABILITIES) and len(set(ab.SUPERS.values())) == 12

    def fire(f, gap=300, before=None, guard=None):
        m = match(f, gap=gap); m.f[0].super_meter = 100
        if before:
            before(m)
        assert m.input_super(0)
        run(m, 900 - (guard or 0))
        if guard:
            m.input_defend(1); run(m, guard)
        run(m, 50)
        return m
    lost = lambda m: m.f[1].max_hp - m.f[1].hp
    for f in ab.SUPERS:
        assert "super_hit" in kinds(fire(f, gap=700), 0), f
        assert "super_parried" in kinds(fire(f, guard=100), 1), f"{f}'s super can be parried"
        assert 0 < lost(fire(f, guard=300)) < 45 and not fire(f, guard=300).f[1].fx, f
    assert fire("av_voltex").f[1].staggered_until > 5500
    m = fire("av_titan"); assert "armor" in m.f[0].fx and m.gap > 520
    weak = lambda m: setattr(m.f[1], "hp", 60)
    assert 60 - fire("av_kensei", before=weak).f[1].hp > lost(fire("av_kensei"))
    assert "poison" in fire("av_toxin").f[1].fx
    hurt = lambda m: setattr(m.f[0], "hp", 50)
    assert fire("av_rageon", before=hurt).f[0].hp > 50 < fire("av_seraph", before=hurt).f[0].hp
    assert lost(fire("av_orion", guard=300)) > lost(fire("av_zenith", guard=300))
    m = fire("av_nyx"); assert "ambush" in m.f[0].fx
    assert m.f[0].skill_ready_at <= m.t
    m = fire("av_frostblade"); assert m.f[1].staggered_until > m.t + 1000 and "slow" in m.f[1].fx
    m = fire("av_nexus", gap=600); assert m.gap < 400 and m.f[1].stamina < 60
    assert "hex" in fire("av_vixen").f[1].fx
    assert lost(fire("av_zenith")) == max(lost(fire(f)) for f in ab.SUPERS)
    m = fire("av_zenith", before=lambda m: setattr(m.f[1], "hp", 5))
    assert [e["by"] for e in m.log if e["kind"] == "ko"] == ["super"]


def test_who_may_fight_as_whom():
    import asyncio

    from fastapi.testclient import TestClient

    from app.database import Base, SessionLocal, engine
    from app.main import app
    from app.models import AgentCache, AgentLoadout, InventoryItem, SoloGame
    from app.routers.combat import _house_fighter, ITEM_BY_ID

    async def setup():
        async with engine.begin() as c:
            await c.run_sync(Base.metadata.create_all)
        async with SessionLocal() as db:
            db.add(InventoryItem(wallet="0xa", item_id="av_nyx", source="points"))
            db.add(InventoryItem(wallet="0xb", item_id="av_titan", source="points"))
            for i, v, lvl in ((7, 83, 4), (8, 90, 9)):
                db.add(AgentCache(token_id=i, owner="0xa", name=f"A{i}", attack=v, defense=v,
                                  speed=v, intelligence=v, level=lvl))
            for gid in (1, 2):
                db.add(SoloGame(game_id=gid, agent_id=7, bot_id=1, player="0xa", stake_wei="5"))
            db.add(AgentCache(token_id=9, owner="0xb", name="A9", attack=70, defense=70,
                              speed=70, intelligence=70, level=1))
            db.add(AgentLoadout(token_id=8, skin="av_nyx"))
            db.add(AgentCache(token_id=10, owner="0xd", name="A10", attack=70, defense=70,
                              speed=70, intelligence=70, level=1))
            await db.commit()
        await engine.dispose()
    asyncio.run(setup())

    # every request in one event loop, without starting the chain listener
    c = TestClient(app)
    import anyio.from_thread
    with anyio.from_thread.start_blocking_portal() as portal:
        c.portal = portal
        for url in ("wallet=0xa&fighter=av_nyx", "wallet=0xa&agent_id=9&fighter=av_nyx",
                    "wallet=0xc&fighter=av_nyx"):
            with c.websocket_connect(f"/ws/combat/pvp?{url}") as ws:
                assert ws.receive_json()["kind"] == "error", url
        with c.websocket_connect("/ws/combat/pvp?wallet=0xa&agent_id=7&fighter=av_nyx&room=z") as a:
            assert a.receive_json()["kind"] == "queued"
            with c.websocket_connect("/ws/combat/pvp?wallet=0xb&agent_id=9&fighter=av_titan&room=z") as b:
                assert b.receive_json()["kind"] == "queued"
                assert a.receive_json()["opponent"]["skin"] == "av_titan"
                assert b.receive_json()["opponent"]["skin"] == "av_nyx"
        # an agent but no fighter: no multiplayer, no leagues, and solo as the plain agent
        with c.websocket_connect("/ws/combat/pvp?wallet=0xd&agent_id=10&fighter=av_nyx") as ws:
            assert "need a fighter" in ws.receive_json()["message"]
        import time
        from unittest.mock import AsyncMock, patch
        with patch("app.routers.leagues.verify_signature", AsyncMock()):
            async def league():
                from app.models import Fixture, LeagueRecord
                now = int(time.time())
                async with SessionLocal() as db:
                    db.add(LeagueRecord(league_id=1, seed="1", start_time=now - 9, end_time=now + 999,
                                        entrants=[9, 10], status="active"))
                    await db.flush()
                    db.add(Fixture(league_id=1, idx=0, initiator=10, opponent=9))
                    db.add(Fixture(league_id=1, idx=1, initiator=9, opponent=10))
                    await db.commit()
            portal.call(league)
            play = lambda i, w: c.post(f"/leagues/1/fixtures/{i}/play", json={"wallet": w, "signature": "0x"})
            assert play(0, "0xd").status_code == 403
            assert play(1, "0xb").status_code == 200
        with c.websocket_connect("/ws/combat/practice?wallet=0xd&agent_id=10&fighter=av_nyx") as ws:
            m = ws.receive_json()
            while m["kind"] != "state":
                m = ws.receive_json()
            assert m["fighters"][0]["skill_ready_at"] is None
        # no agent, or someone else's: no solo and no training
        for bad in ("", "wallet=0xa", "wallet=0xc&agent_id=7", "wallet=0xa&agent_id=9",
                    "agent_id=7", "wallet=0xa&agent_id=x", "wallet=0xc&tutorial=1"):
            with c.websocket_connect(f"/ws/combat/practice?{bad}") as ws:
                assert "Mint an agent" in ws.receive_json()["message"], bad
        with c.websocket_connect("/ws/combat/practice?wallet=0xa&agent_id=7&tutorial=1") as ws:
            assert ws.receive_json()["kind"] != "error"
        # solo: you choose the opponent; a fighter you don't own falls back to the equipped one
        with c.websocket_connect("/ws/combat/practice?wallet=0xa&agent_id=8&fighter=av_seraph&opponent=av_titan") as ws:
            assert ws.receive_json()["opponent"]["skin"] == "av_titan"
            m = ws.receive_json()
            while m["kind"] != "state":
                m = ws.receive_json()
            assert m["fighters"][0]["skill_cd"] == ab.ABILITIES["av_nyx"].cooldown_ms

        # staked: every way to ask for a weak opponent is ignored
        from app.combat.rooms import manager
        easy = "wallet=0xa&agent_id=8&difficulty=40&bot_personality=1&bot_id=8&power=95"
        with c.websocket_connect(f"/ws/combat/practice?{easy}&game_id=1&fighter=av_zenith") as ws:
            ws.receive_json()
            room = next(r for r in manager.rooms.values() if r.solo_game_id == 1)
            me, bot = (f.stats for f in room.match.f)
            assert (me.token_id, me.level, room.agent_id) == (7, 4, 7)
            for k in ("attack", "defense", "speed", "intelligence", "level", "tier"):
                assert getattr(bot, k) == getattr(me, k), k
            with c.websocket_connect("/ws/combat/practice?wallet=0xa&game_id=1") as again:
                assert again.receive_json()["kind"] == "error", "second tab"
        with c.websocket_connect("/ws/combat/practice?wallet=0xa&game_id=1") as again:
            assert again.receive_json()["kind"] == "error", "leaving doesn't buy a retry"
        assert room.match and any(b.who == 0 for b in room.bots), "the AI took over"
        assert sum(r.solo_game_id == 1 for r in manager.rooms.values()) == 1
        # someone else's wallet, or training, must not use up the stake
        for bad in ("wallet=0xc&game_id=2", "wallet=0xa&agent_id=7&game_id=2&tutorial=1"):
            with c.websocket_connect(f"/ws/combat/practice?{bad}") as ws:
                ws.receive_json()

        # both tabs at the same instant: exactly one gets the fight
        from concurrent.futures import ThreadPoolExecutor

        def tab(_):
            with c.websocket_connect("/ws/combat/practice?wallet=0xa&game_id=2") as ws:
                return ws.receive_json()["kind"]
        with ThreadPoolExecutor(5) as pool:
            assert sorted(pool.map(tab, range(5))) == ["error"] * 4 + ["matched"]
        with c.websocket_connect("/ws/combat/practice?wallet=0xa&agent_id=7&difficulty=40") as ws:
            ws.receive_json()
            assert any(r.match.f[1].stats.attack == 40 for r in manager.rooms.values()), "free play still chooses"

    for _ in range(40):  # with money on it, never someone weaker
        assert ITEM_BY_ID[_house_fighter("av_zenith", True)].point_price >= ITEM_BY_ID["av_zenith"].point_price
    cheap = min(ab.ABILITIES, key=lambda f: ITEM_BY_ID[f].point_price)
    assert _house_fighter("av_zenith", False, cheap) == cheap
    assert _house_fighter("av_zenith", True, cheap) != cheap
    assert _house_fighter("", True, "nobody") in ab.ABILITIES


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("PASS", n[5:].replace("_", " "), flush=True)
    print("\nAll ability tests passed.")
    os._exit(0)
