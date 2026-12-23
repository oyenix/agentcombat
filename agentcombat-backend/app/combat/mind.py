"""An agent's mind: a small neural network that learns to fight like its owner.

Behaviour cloning. After every tick of a fight the owner plays, `Senses` turns
what they can see into numbers and `Lesson` notes what they did next, including
"nothing yet". `train` fits a network that gives the chance of each action in
a situation, and `MindController` plays by rolling those chances every tick.

Nothing here reads the database or the network; see app/learning.py for that.
"""

from __future__ import annotations

import random
import time
import zlib

import numpy as np

from .bot_ai import BotController
from .engine import TUNING, CombatMatch

ACTIONS = ("wait", "light", "heavy", "defend", "jump", "skill", "super")

#: Bump when the inputs below change meaning. Older lessons are then ignored.
VERSION = 1

#: Fights before an agent plays only what it learned. Until then it fills in
#: with the house rules for its personality. Measured in tests/measure_mind.py.
FULL_AT = 5
#: Newest fights it learns from; older habits fade out.
KEEP = 40
#: Fewer moves than this in a fight teaches nothing but standing still.
MIN_ACTIONS = 5

HIDDEN = 24
_KINDS = ("light", "heavy", "skill", "super")
_STEPS_MS = (75, 150, 225, 300, 450, 650)      # time left until a strike lands
_SEEN_MS = (100, 200, 300, 450)                # time since it began
_SINCE_MS = (250, 500, 900, 1500, 2500)        # time since each last struck


class Senses:
    """What one fighter can see. Call look() once after every tick."""

    def __init__(self, match: CombatMatch, who: int):
        self.m, self.who = match, who
        self.read = 0                      # how much of the fight log is seen
        self.last = [-9e9, -9e9]           # each one's last strike: me, them
        self.last_kind = ""                # my last action
        self.hurt = -9e9
        self.windup_from = -1.0
        self.done: list[str] = []          # my actions since the last look

    def _catch_up(self) -> None:
        self.done = []
        for e in self.m.log[self.read:]:
            k, mine = e["kind"], e.get("who") == self.who
            act = {"windup": e.get("attack"), "super_start": "super"}.get(
                k, k if k in ("defend", "jump", "skill") else None)
            if act:
                if mine:
                    self.done.append(act)
                    self.last_kind = act
                if act not in ("defend", "jump"):
                    self.last[0 if mine else 1] = e["t"]
                    if not mine:
                        self.windup_from = e["t"]
            elif k == "hit" and not mine:
                self.hurt = e["t"]
        self.read = len(self.m.log)

    def look(self) -> np.ndarray:
        self._catch_up()
        m, now = self.m, self.m.t
        me, op = m.f[self.who], m.f[1 - self.who]
        coming = op.phase == "windup"
        left = op.phase_ends_at - now if coming else 0.0
        seen = now - self.windup_from if coming else 0.0
        x = [1.0]
        x += [coming and op.attack_kind == k for k in _KINDS]
        x += [coming and left <= s for s in _STEPS_MS]
        x += [coming and seen >= s for s in _SEEN_MS]
        x += [now - self.last[0] >= s for s in _SINCE_MS]
        x += [now - self.last[1] >= s for s in _SINCE_MS]
        x += [self.last_kind == k for k in ("light", "heavy", "defend")]
        x += [
            op.phase == "cooldown", now < op.staggered_until, op.is_exhausted(now),
            op.block_opened_at >= 0, m.airborne(1 - self.who),
            me.phase == "idle", now - self.hurt < 400,
            me.stamina / 100, me.stamina < 30, me.stamina > 70,
            me.hp / me.max_hp, op.hp / op.max_hp,
            me.super_ready, me.super_meter / 100,
            bool(me.ability) and now >= me.skill_ready_at,
            m.in_reach(self.who, "light"), m.in_reach(self.who, "light", lunge=True),
            min(1.0, m.gap / 800),
        ]
        return np.array(x, dtype=np.float32)

    def legal(self) -> list[bool]:
        """Which of ACTIONS the engine would accept right now."""
        m, now = self.m, self.m.t
        f = m.f[self.who]
        awake = now >= f.staggered_until and not f.is_exhausted(now) and f.jump_started < 0
        idle = awake and f.phase == "idle"
        a = f.ability
        return [
            True, idle, idle,
            awake and now >= f.block_cooldown_until,
            awake and now >= f.jump_ready_at and f.phase != "windup" and f.block_opened_at < 0,
            bool(a) and awake and now >= f.skill_ready_at
            and (idle or (a.kind != "strike" and f.phase != "windup")),
            idle and f.super_ready,
        ]


INPUTS = 1 + len(_KINDS) + len(_STEPS_MS) + len(_SEEN_MS) + 2 * len(_SINCE_MS) + 3 + 18


class Lesson:
    """One fight, as the owner played it. Call step() after every tick."""

    def __init__(self, match: CombatMatch, who: int):
        self.senses = Senses(match, who)
        self.rows: list[bytes] = []
        self.actions = 0
        self.waits = 0
        self.before: tuple[np.ndarray, list[bool]] | None = None
        self.super_since: float | None = None
        self.super_waits: list[float] = []
        self.closed: dict | None = None

    def step(self) -> None:
        """Note what the owner did since the last call."""
        if self.closed is not None:
            return
        s, m = self.senses, self.senses.m
        x = s.look()
        if self.before is not None:
            bx, legal = self.before
            # An action taken since the last look answers what was seen then.
            act = next((ACTIONS.index(a) for a in s.done if legal[ACTIONS.index(a)]), 0)
            if act:
                self.actions += 1
                self._keep(bx, legal, act, 1)
            elif any(legal[1:]) and not s.done:
                # Most ticks nothing happens. Timing matters while a strike is on
                # its way; the rest of the time one in four says enough.
                if bx[1:5].any():
                    self._keep(bx, legal, 0, 1)
                else:
                    self.waits += 1
                    if self.waits % 4 == 0:
                        self._keep(bx, legal, 0, 4)
        self.before = x, s.legal()

        f = m.f[s.who]
        if "super" in s.done and self.super_since is not None:
            self.super_waits.append(m.t - self.super_since)
        if not f.super_ready:
            self.super_since = None
        elif self.super_since is None:
            self.super_since = m.t

    def _keep(self, x: np.ndarray, legal: list[bool], act: int, weight: int) -> None:
        mask = sum(1 << i for i, ok in enumerate(legal) if ok)
        self.rows.append(bytes((act, mask, weight))
                         + np.rint(np.clip(x, 0, 1) * 255).astype(np.uint8).tobytes())

    @property
    def worth_it(self) -> bool:
        return self.actions >= MIN_ACTIONS

    def pack(self) -> bytes:
        return zlib.compress(b"".join(self.rows), 9)

    def close(self) -> None:
        """The owner left: whatever happens next isn't theirs."""
        self.closed = self.style()

    def style(self) -> dict:
        """Plain counts, so fights can simply be added up."""
        return self.closed or style_of(self.senses.m, self.senses.who, self.super_waits)


def style_of(m: CombatMatch, who: int, super_waits: list[float] | None = None) -> dict:
    out = dict.fromkeys(("ms", "light", "heavy", "skill", "super", "defend", "jump",
                         "faced", "answered", "lead_ms", "parry",
                         "super_wait_ms", "super_waits"), 0)
    out["ms"] = round(m.t)
    lands = 0.0          # when the strike now coming at them is due
    open_ = False
    other = m.f[1 - who]
    for e in m.log:
        k, mine = e["kind"], e.get("who") == who
        if k == "windup" or k == "super_start":
            kind = e.get("attack", "super")
            if mine:
                out[kind] += 1
            else:
                out["faced"] += 1
                open_ = True
                lands = e["t"] + other.windup_ms(kind)
        elif mine and k in ("defend", "jump", "skill"):
            out[k] += 1
            if k != "skill" and open_ and e["t"] <= lands:
                out["answered"] += 1
                out["lead_ms"] += round(lands - e["t"])
                open_ = False
        elif mine and k == "parry":
            out["parry"] += 1
    out["super_wait_ms"] = round(sum(super_waits or []))
    out["super_waits"] = len(super_waits or [])
    return out


# ------------------------------------------------------------------ network

class Mind:
    """inputs -> HIDDEN tanh units -> one score per action."""

    def __init__(self, w1: np.ndarray, w2: np.ndarray, fights: int = 0):
        self.w1, self.w2, self.fights = w1, w2, fights

    @property
    def trust(self) -> float:
        """How much of the fight it plays from what it learned, 0 to 1."""
        return min(1.0, self.fights / FULL_AT)

    def chances(self, x: np.ndarray, legal: list[bool]) -> np.ndarray:
        h = np.tanh(x @ self.w1)
        z = np.append(h, 1.0) @ self.w2
        z = np.where(legal, z, -1e9)
        p = np.exp(z - z.max())
        return p / p.sum()

    def pack(self) -> bytes:
        return np.concatenate([self.w1.ravel(), self.w2.ravel()]).astype("<f4").tobytes()

    @classmethod
    def unpack(cls, raw: bytes, fights: int) -> "Mind | None":
        v = np.frombuffer(raw, "<f4")
        cut = INPUTS * HIDDEN
        if len(v) != cut + (HIDDEN + 1) * len(ACTIONS):
            return None
        return cls(v[:cut].reshape(INPUTS, HIDDEN).astype(np.float32),
                   v[cut:].reshape(HIDDEN + 1, len(ACTIONS)).astype(np.float32), fights)


def train(lessons: list[bytes], steps: int = 700, seed: int = 0) -> Mind | None:
    """Fit a mind to these fights, oldest first."""
    parts = [np.frombuffer(zlib.decompress(b), np.uint8).reshape(-1, 3 + INPUTS)
             for b in lessons]
    parts = [p for p in parts if len(p)]
    if not parts:
        return None
    # recent fights count more: a habit you dropped should fade
    age = np.concatenate([np.full(len(p), 0.97 ** (len(parts) - 1 - i), np.float32)
                          for i, p in enumerate(parts)])
    data = np.concatenate(parts)
    y = data[:, 0].astype(int)
    legal = (data[:, 1:2] >> np.arange(len(ACTIONS))) & 1 == 1
    pick = data[:, 2] * age
    pick = np.cumsum(pick / pick.sum())
    X = data[:, 3:].astype(np.float32) / 255

    rng = np.random.default_rng(seed)
    w = [rng.normal(0, 0.3, (INPUTS, HIDDEN)).astype(np.float32),
         np.zeros((HIDDEN + 1, len(ACTIONS)), np.float32)]
    m1, m2 = [np.zeros_like(a) for a in w], [np.zeros_like(a) for a in w]
    batch, decay = 256, 0.02 / max(1, len(parts))
    for step in range(1, steps + 1):
        i = np.minimum(np.searchsorted(pick, rng.random(batch)), len(y) - 1)
        x = X[i]
        h = np.tanh(x @ w[0])
        h1 = np.concatenate([h, np.ones((batch, 1), np.float32)], 1)
        z = np.where(legal[i], h1 @ w[1], -1e9)
        p = np.exp(z - z.max(1, keepdims=True))
        p /= p.sum(1, keepdims=True)
        p[np.arange(batch), y[i]] -= 1
        p /= batch
        back = (p @ w[1][:-1].T) * (1 - h * h)
        lr = 0.012 * (1 - 0.9 * step / steps)
        for j, g in enumerate((x.T @ back, h1.T @ p)):
            g = g + decay * w[j]
            m1[j] = 0.9 * m1[j] + 0.1 * g
            m2[j] = 0.999 * m2[j] + 0.001 * g * g
            w[j] -= (lr * (m1[j] / (1 - 0.9 ** step))
                     / (np.sqrt(m2[j] / (1 - 0.999 ** step)) + 1e-8)).astype(np.float32)
        if step % 10 == 0:
            time.sleep(0.0005)     # live fights share this process
    return Mind(w[0], w[1], len(parts))


# --------------------------------------------------------------- controller

class MindController:
    """Plays a fighter from its mind. Same interface as BotController, which
    it hands over to for the share of the fight it hasn't learned yet."""

    def __init__(self, match: CombatMatch, who: int, mind: Mind, seed: int | None = None):
        self.m, self.who, self.mind = match, who, mind
        self.rng = random.Random(seed)
        self.senses = Senses(match, who)
        self.rules = BotController(match, who, seed=seed)
        self.own = True
        self.switch_at = 0.0

    def update(self) -> None:
        m = self.m
        if m.over:
            return
        x = self.senses.look()
        if m.t >= self.switch_at:
            self.switch_at = m.t + self.rng.uniform(1500, 3000)
            self.own = self.rng.random() < self.mind.trust
        if not self.own:
            self.rules.update()
            return
        self.rules._observe()          # keep its read of the opponent current
        m.close_in(self.who)           # walks in by itself, as for a player
        p = self.mind.chances(x, self.senses.legal())
        roll, act = self.rng.random(), 0
        for act, share in enumerate(p):
            roll -= share
            if roll < 0:
                break
        else:
            act = 0
        do(m, self.who, ACTIONS[act])


def do(m: CombatMatch, who: int, act: str) -> None:
    if act in ("light", "heavy"):
        m.input_attack(who, act)
    elif act != "wait":
        getattr(m, f"input_{act}")(who)
