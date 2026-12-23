"""How many fights does an agent need before it fights like its owner?

Invents players with different habits, lets agents learn from them, and checks
how close each agent's fighting is to its own player's. These players are
simulated: real people are less regular, so treat the result as a guide.

Run: python tests/measure_mind.py
"""
import os
import random
import sys
import time
from concurrent.futures import ProcessPoolExecutor

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

import numpy as np

from app.combat.abilities import ABILITIES
from app.combat.bot_ai import BotController
from app.combat.engine import CombatMatch
from app.combat.mind import Lesson, MindController, Senses, do, style_of, train
from app.engine.agent_engine import FighterState, Personality

SIZES = (1, 3, 5, 10, 20, 40)


class Player:
    """Someone with habits: when they swing, how they answer a strike, and how
    long they sit on a super."""

    def __init__(self, seed):
        r = random.Random(seed)
        self.gap = r.uniform(350, 1800)         # ms between their own swings
        self.heavy = r.uniform(0.05, 0.7)
        self.answer = r.uniform(0.1, 0.95)      # how often they answer a strike
        self.jumpy = r.choice([0.0, 0.05, 0.4])
        self.react = r.uniform(180, 420)
        self.lead = r.uniform(60, 350)          # block this long before impact
        self.breath = r.choice([15, 30, 55])    # stops swinging below this stamina
        self.hoard = r.choice([200, 1500, 5000])
        self.skill = r.uniform(0.002, 0.08)

    def play(self, m, who, rng):
        s = Senses(m, who)
        mem = {"next": rng.expovariate(1 / self.gap), "plan": None, "seen": None, "full": None}

        def update():
            s.look()
            now, me, op = m.t, m.f[who], m.f[1 - who]
            m.close_in(who)
            if op.phase == "windup":
                if mem["seen"] != s.windup_from:
                    mem["seen"] = s.windup_from
                    mem["plan"] = None
                    if rng.random() < self.answer:
                        mem["plan"] = max(now + rng.gauss(self.react, 40),
                                          op.phase_ends_at - rng.gauss(self.lead, 35))
                if mem["plan"] is not None and now >= mem["plan"]:
                    mem["plan"] = None
                    do(m, who, "jump" if rng.random() < self.jumpy else "defend")
                    return
            if me.super_ready:
                mem["full"] = mem["full"] or now + rng.gauss(self.hoard, self.hoard / 5)
                if now >= mem["full"]:
                    do(m, who, "super")
                    if not me.super_ready:
                        mem["full"] = None
                    return
            if s.legal()[5] and rng.random() < self.skill:
                return do(m, who, "skill")
            if now >= mem["next"] and me.phase == "idle" and me.stamina > self.breath:
                do(m, who, "heavy" if rng.random() < self.heavy else "light")
                mem["next"] = now + 300 + rng.expovariate(1 / self.gap)
        return update


def agent(pers, power=70):
    return FighterState(token_id=1, name="A", personality=Personality(pers), attack=power,
                        defense=power, speed=power, intelligence=power, level=1, tier=1)


def fight(control, rng, pers=0, learn=False):
    """control(match, who, rng) -> update(). Against a random house fighter."""
    kit = lambda: {"ability": rng.choice(list(ABILITIES))}
    m = CombatMatch(agent(pers), agent(rng.randrange(3), rng.randint(50, 85)),
                    seed=rng.randrange(1 << 30), mods_a=kit(), mods_b=kit())
    me, foe = control(m, 0, rng), BotController(m, 1, seed=rng.randrange(1 << 30))
    lesson = Lesson(m, 0)
    waits = lesson.super_waits
    while not m.over:
        m.tick(50)
        lesson.step()
        me()
        foe.update()
    return lesson if learn else style_of(m, 0, waits)


def habits(styles):
    """The things a friend would recognise you by, on comparable scales."""
    t = {k: sum(s[k] for s in styles) for k in styles[0]}
    swings = max(1, t["light"] + t["heavy"])
    return np.array([
        swings / t["ms"] * 1000 / 0.35,                        # pace
        t["heavy"] / swings / 0.2,                             # kicks or punches
        t["answered"] / max(1, t["faced"]) / 0.25,             # how often they answer
        t["lead_ms"] / max(1, t["answered"]) / 80,             # how early
        t["jump"] / max(1, t["jump"] + t["defend"]) / 0.15,    # jump or block
        t["super_wait_ms"] / max(1, t["super_waits"]) / 1500,  # sitting on a super
    ])


def one(seed):
    p, rng = Player(seed), random.Random(seed + 1000)
    pers = seed % 3
    real = habits([fight(p.play, rng, pers) for _ in range(20)])
    again = habits([fight(p.play, rng, pers) for _ in range(20)])
    rules = habits([fight(lambda m, w, r: BotController(m, w, seed=r.randrange(1 << 30)).update,
                          rng, pers) for _ in range(20)])
    lessons = [fight(p.play, rng, pers, learn=True) for _ in range(max(SIZES))]
    packed = [l.pack() for l in lessons]
    out, secs = {}, 0
    for n in SIZES:
        t0 = time.time()
        mind = train(packed[:n])
        secs = time.time() - t0
        for blend in (False, True):
            mind.fights = n if blend else 10_000
            out[n, blend] = habits([
                fight(lambda m, w, r: MindController(m, w, mind, r.randrange(1 << 30)).update,
                      rng, pers) for _ in range(20)])
    return real, again, rules, out, secs, sum(map(len, packed)) / len(packed), \
        sum(l.actions for l in lessons) / len(lessons)


def main(people=16):
    with ProcessPoolExecutor() as pool:
        got = list(pool.map(one, range(people)))
    real = np.array([g[0] for g in got])
    off = lambda a: np.abs(a - real).mean(1)

    def named(a):   # how often the agent is closest to its OWN player
        d = np.abs(a[:, None] - real[None]).mean(2)
        return (d.argmin(1) == np.arange(people)).mean()

    print(f"{people} players, {got[0][5]:.0f} bytes and {np.mean([g[6] for g in got]):.0f} moves "
          f"a fight, training on {SIZES[-1]} fights took {np.mean([g[4] for g in got]):.2f}s")
    print("difference from the real player (lower is closer), and how often it is "
          "recognisably them and not one of the others")
    for name, a in (("the player again", np.array([g[1] for g in got])),
                    ("house rules", np.array([g[2] for g in got]))):
        print(f"  {name:24} {off(a).mean():.2f}   {named(a):4.0%}")
    for blend in (False, True):
        for n in SIZES:
            a = np.array([g[3][n, blend] for g in got])
            tag = "blended with rules" if blend else "learned only"
            print(f"  {n:3} fights, {tag:18}{off(a).mean():.2f}   {named(a):4.0%}"
                  f"   by habit {np.round(np.abs(a - real).mean(0), 2)}")


if __name__ == "__main__":
    main()
