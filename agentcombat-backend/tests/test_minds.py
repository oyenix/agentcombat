"""Agents that learn from their owners. Run: python tests/test_minds.py"""
import asyncio
import json
import os
import random
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
_tmp = tempfile.mkdtemp()
os.environ.update(DATABASE_URL=f"sqlite+aiosqlite:///{_tmp}/t.db", DATABASE_SCHEMA="",
                  NETWORK="base", GAME_SERVER_PRIVATE_KEY="", STARKNET_SERVER_PRIVATE_KEY="")

import numpy as np

from app.combat import mind as mind_mod
from app.combat.bot_ai import BotController
from app.combat.engine import TUNING, CombatMatch
from app.combat.mind import ACTIONS, INPUTS, Lesson, Mind, MindController, Senses, train
from app.league_play import fight, replay, still_true
from app.routers.combat import Corner
from measure_mind import Player, agent, fight as played


def taught(seed=1, n=6):
    p, rng = Player(seed), random.Random(seed)
    return [played(p.play, rng, learn=True) for _ in range(n)]


def test_senses_and_legal_moves_match_the_engine():
    """Whatever legal() says, the engine must agree, or lessons are mislabelled."""
    rng = random.Random(3)
    for seed in range(6):
        m = CombatMatch(agent(0), agent(1), seed=seed, mods_a={"ability": "av_titan"},
                        mods_b={"ability": "av_nyx"})
        s, foe = Senses(m, 0), BotController(m, 1, seed=seed)
        while not m.over:
            m.tick(50)
            x = s.look()
            assert x.shape == (INPUTS,) and x.min() >= 0 and x.max() <= 1
            i = rng.randrange(1, 7)
            ok, n = s.legal()[i], len(m.log)
            mind_mod.do(m, 0, ACTIONS[i])
            went = any(e["kind"] in ("windup", "defend", "jump", "skill", "super_start")
                       for e in m.log[n:])
            assert went == ok, (ACTIONS[i], ok)
            foe.update()


def test_training_learns_and_survives_storage():
    lessons = [l.pack() for l in taught()]
    mind = train(lessons)
    again = Mind.unpack(mind.pack(), mind.fights)
    assert again.fights == 6 and again.trust == 1
    x, legal = np.ones(INPUTS, np.float32) / 2, [True, True, False, True, False, False, False]
    p = again.chances(x, legal)
    assert abs(p.sum() - 1) < 1e-5 and p[2] == p[4] == 0
    assert np.allclose(p, mind.chances(x, legal))
    assert Mind.unpack(b"\0" * 8, 1) is None and train([]) is None


def test_agent_takes_after_its_owner():
    """A kicker's agent kicks more than a puncher's."""
    share = []
    for heavy in (0.05, 0.85):
        p, rng = Player(4), random.Random(9)
        p.heavy, p.gap = heavy, 500
        mind = train([played(p.play, rng, learn=True).pack() for _ in range(8)])
        got = [played(lambda m, w, r: MindController(m, w, mind, r.randrange(9999)).update, rng)
               for _ in range(8)]
        share.append(sum(s["heavy"] for s in got) / sum(s["heavy"] + s["light"] for s in got))
    assert share[1] > share[0] + 0.35, share


def test_lesson_stops_when_the_owner_leaves():
    m = CombatMatch(agent(0), agent(1), seed=1)
    lesson, bots = Lesson(m, 0), [BotController(m, i, seed=i) for i in (0, 1)]
    for i in range(400):
        if m.over:
            break
        m.tick(50)
        lesson.step()
        if i == 60:
            lesson.close()
            rows, style = len(lesson.rows), dict(lesson.style())
        for b in bots:
            b.update()
    assert len(lesson.rows) == rows and lesson.style() == style and style["ms"] <= 3100


def test_league_match_replays_exactly():
    mind = train([l.pack() for l in taught()])
    a = Corner(5, "0xa", agent(0), "av_titan", {"ability": "av_titan", "power_mult": 1.1}, mind)
    b = Corner(6, "0xb", agent(2), "av_nyx", {"ability": "av_nyx"}, None)
    for seed in (1, 2**255 + 7):
        log = fight(seed, a, b)
        assert log["winner"] in (5, 6) and log == fight(seed, a, b)
        stored = json.loads(json.dumps(log))
        assert still_true(stored)
        *_, m = replay(stored)
        assert round(m.t) == log["duration_ms"]
        stored["inputs"] = stored["inputs"][: len(stored["inputs"]) // 3]
        assert not still_true(stored), "a doctored log is caught"


def test_over_the_wire():
    import anyio.from_thread
    from eth_account import Account
    from eth_account.messages import encode_defunct
    from fastapi.testclient import TestClient
    from sqlalchemy import select

    from app.chain.listener import finalize_ended_leagues
    from app.combat import rooms
    from app.database import SessionLocal, init_db
    from app.learning import teach_message
    from app.main import app
    from app.models import (AgentCache, AgentLesson, AgentLoadout, AgentMind, CombatMatchRecord,
                            Fixture, InventoryItem, LeagueRecord, PlayerProgress)

    me, other = Account.create(), Account.create()
    A, B = me.address.lower(), other.address.lower()
    sign = lambda who, text: "0x" + who.sign_message(encode_defunct(text=text)).signature.hex().removeprefix("0x")
    soon = int(time.time()) + 3600
    proof = lambda who, until=soon: {"type": "teach", "expires": until,
                                     "signature": sign(who, teach_message(until))}
    was = rooms.COUNTDOWN_MS, TUNING["match_duration_ms"], mind_mod.MIN_ACTIONS
    rooms.COUNTDOWN_MS, TUNING["match_duration_ms"], mind_mod.MIN_ACTIONS = 60, 1500, 1

    async def setup():
        await init_db()
        async with SessionLocal() as db:
            for t, o in ((1, A), (2, B), (3, A)):
                db.add(AgentCache(token_id=t, owner=o, name=f"A{t}", attack=70, defense=70,
                                  speed=70, intelligence=70, level=1))
            db.add(InventoryItem(wallet=A, item_id="av_nyx"))
            db.add(InventoryItem(wallet=B, item_id="av_titan"))
            await db.commit()

    async def rows(model):
        async with SessionLocal() as db:
            return (await db.execute(select(model))).scalars().all()

    def one_fight(c, url, first=None, swing=True):
        with c.websocket_connect(f"/ws/combat/{url}") as ws:
            if first:
                ws.send_json(first)
            while True:
                msg = ws.receive_json()
                if msg["kind"] == "state" and swing:
                    ws.send_json({"type": "attack"})
                if msg["kind"] in ("result", "error"):
                    return msg

    def trained(portal, agent_id, lessons):
        for _ in range(100):
            row = next((r for r in portal.call(rows, AgentMind) if r.agent_id == agent_id), None)
            if row and row.learned >= lessons:
                return row
            time.sleep(0.05)
        raise AssertionError("never trained")

    c = TestClient(app)
    try:
        with anyio.from_thread.start_blocking_portal() as portal:
            c.portal = portal
            portal.call(setup)
            solo = f"practice?wallet={A}&agent_id=1&opponent=av_titan"

            # nothing to spar with yet
            assert "hasn't learned" in one_fight(c, solo + "&mode=spar")["message"]
            # no proof, someone else's, or one that has run out or lasts too long: no lesson
            for bad in (None, proof(other), proof(me, int(time.time()) - 5),
                        proof(me, soon + 90 * 86400), {"type": "teach"},
                        {"type": "teach", "signature": 5, "expires": "x"}):
                r = one_fight(c, solo, bad)
                assert "lesson" not in r and "reward" in r, bad
            assert not portal.call(rows, AgentLesson)

            r = one_fight(c, solo, proof(me))
            assert r["lesson"]["fights"] == 1 and "reward" in r
            trained(portal, 1, 1)
            got = c.get("/agents/1/mind").json()
            assert got["trained"] and got["style"]["attacks_per_10s"] > 0

            # sparring teaches but pays nothing; watching does neither
            fights, points = len(portal.call(rows, CombatMatchRecord)), \
                portal.call(rows, PlayerProgress)[0].points
            r = one_fight(c, solo + "&mode=spar", proof(me))
            assert r["lesson"]["fights"] == 2 and "reward" not in r
            r = one_fight(c, solo + "&mode=watch", proof(me))
            assert "lesson" not in r and "reward" not in r
            assert len(portal.call(rows, CombatMatchRecord)) == fights
            assert portal.call(rows, PlayerProgress)[0].points == points
            trained(portal, 1, 2)

            # never with a stake
            for mode in ("spar", "watch", "challenge"):
                r = one_fight(c, solo + f"&mode={mode}&rival=1&game_id=1")
                assert "stakes" in r["message"]

            # challenges: only trained agents, and not your own
            assert [(r["token_id"], r["skin"]) for r in
                    c.get(f"/agents/rivals?wallet={B}").json()] == [(1, "av_nyx")]
            assert c.get(f"/agents/rivals?wallet={A}").json() == []
            theirs = f"practice?wallet={B}&agent_id=2&mode=challenge"
            assert one_fight(c, theirs + "&rival=2")["kind"] == "error"
            assert one_fight(c, theirs + "&rival=")["kind"] == "error"
            assert one_fight(c, f"practice?wallet={A}&agent_id=1&mode=challenge&rival=2")["kind"] == "error"
            r = one_fight(c, theirs + "&rival=1", proof(other))
            assert "reward" in r and r["lesson"]["fights"] == 1
            m = c.get("/agents/1/mind").json()
            assert m["held"] + m["fell"] == 1 and (m["held"] == 1) == (r["winner"] == 1)
            trained(portal, 2, 1)

            # leaving a multiplayer fight: your own agent finishes it
            room_url = lambda w, t: f"/ws/combat/pvp?wallet={w}&agent_id={t}&room=x" \
                f"&fighter={'av_nyx' if t == 1 else 'av_titan'}"
            with c.websocket_connect(room_url(B, 2)) as b:
                assert b.receive_json()["kind"] == "queued"
                with c.websocket_connect(room_url(A, 1)) as a:
                    while a.receive_json()["kind"] != "state":
                        pass
                    room = next(r for r in rooms.manager.rooms.values() if r.mode == "pvp")
                while (msg := b.receive_json())["kind"] != "result":
                    pass
                assert isinstance(room.bots[0], MindController) and "reward" in msg

            # league: the owner plays one, their agent plays the other near the end
            now = int(time.time())

            async def league(i, start, end):
                async with SessionLocal() as db:
                    db.add(LeagueRecord(league_id=i, seed="77", start_time=start, end_time=end,
                                        entrants=[1, 2, 3], status="active"))
                    await db.flush()
                    for n, (x, y) in enumerate(((1, 2), (1, 3), (2, 1), (3, 1))):
                        db.add(Fixture(league_id=i, idx=n, initiator=x, opponent=y))
                    await db.commit()
            portal.call(league, 1, now - 10, now + 9999)
            body = {"wallet": A, "signature": sign(me, "agent-arena:play:1:0")}
            out = c.post("/leagues/1/fixtures/0/play", json=body)
            assert out.status_code == 200, out.text
            assert out.json()["battle"]["mode"] == "agents"
            assert c.post("/leagues/1/fixtures/0/play", json=body).status_code == 400
            shown = c.get("/leagues/1").json()["fixtures"]
            assert [f["watchable"] for f in shown] == [True, False, False, False]
            r = one_fight(c, "replay?league=1&match=0", swing=False)
            assert (r["winner"] == 0) == (out.json()["battle"]["winner"] == 1)
            assert one_fight(c, "replay?league=1&match=1")["kind"] == "error"

            at = int(time.time())
            allow = lambda who, wallet, on=True, t=at: c.post("/agents/1/mind/league", json={
                "wallet": wallet, "on": on, "at": t,
                "signature": sign(who, f"agent-arena:league-play:1:1:{t}")}).status_code
            assert allow(other, B) == 403 and allow(other, A) == 403
            assert allow(me, A, t=at - 9999) == 400 and allow(me, A, on=False) == 403
            assert allow(me, A) == 200 and c.get("/agents/1/mind").json()["plays_league"]

            sent = []

            async def submit(league_id, top3, h):
                sent.append(league_id)
                return "0x1"

            state = lambda i: [f.status for f in portal.call(rows, Fixture) if f.league_id == i]
            portal.call(finalize_ended_leagues, submit)
            assert state(1) == ["played", "pending", "pending", "pending"], "too early"
            portal.call(league, 2, now - 90, now + 10)   # nearly over
            portal.call(league, 3, now - 90, now - 1)    # already over
            portal.call(finalize_ended_leagues, submit)
            # agent 2's owner never allowed it and agent 3 has learned nothing
            assert state(2) == ["played", "played", "pending", "pending"]
            assert state(3) == ["played", "played", "forfeit", "forfeit"] and sent == [3]
    finally:
        rooms.COUNTDOWN_MS, TUNING["match_duration_ms"], mind_mod.MIN_ACTIONS = was


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            t = time.time()
            fn()
            print(f"  ok  {name} ({time.time() - t:.1f}s)")
