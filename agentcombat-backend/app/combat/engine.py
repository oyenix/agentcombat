"""Agent Combat — authoritative real-time engine.

The server owns every rule: wind-ups, cooldowns, block windows, parries,
stamina, abilities. Clients only send taps; they cannot lie about state.
The full timestamped input/event trace is kept for movesHash.

All tunables sit in TUNING — the dial panel for making the fight feel
right.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Literal

from ..engine.agent_engine import FighterState as ChainStats  # on-chain stats
from . import abilities as ab

TUNING = {
    "match_duration_ms": 90_000,
    # attack timing (ms), scaled by speed
    "windup_base": 550,
    "windup_per_speed": 2.5,
    "heavy_windup_mult": 1.6,
    "cooldown_base": 500,
    "cooldown_per_speed": 2,
    # defense
    "block_window_ms": 400,
    "block_cooldown_ms": 300,
    "parry_window_ms": 150,
    "block_spam_shrink": 0.25,
    "block_spam_memory_ms": 1500,
    "stagger_ms": 500,
    # damage
    "light_base": 12,
    "heavy_base": 22,
    "crit_base": 0.05,
    "crit_per_int": 0.0015,
    "crit_mult": 1.5,
    "block_reduction": 0.75,
    "block_reduction_per_def": 0.001,
    "heavy_vs_block_reduction": 0.40,
    # stamina
    "stamina_max": 100.0,
    "light_cost": 12.0,
    "heavy_cost": 22.0,
    "defend_cost": 6.0,
    "regen_per_sec": 9.0,
    "second_wind_regen": 14.0,
    "second_wind_at": 30.0,
    "int_cost_discount": 0.001,
    "exhaust_ms": 2000,
    "exhaust_ms_per_int": 8,
    "exhaust_dmg_taken_mult": 1.25,
    "exhaust_block_window_mult": 0.5,
    # scoring
    "defend_score": 8,
    "parry_score": 20,
    "super_score": 35,
    # ---- SUPER (the Mortal-Kombat-style meter move) -------------------
    # The meter is earned, not given: mostly by landing hits, partly by
    # eating them, so a losing player still builds a comeback option.
    "super_max": 100.0,
    "super_gain_per_dmg_dealt": 1.25,
    "super_gain_per_dmg_taken": 0.55,
    "super_gain_on_parry": 12.0,
    "super_gain_on_block": 3.0,
    # Long, obvious wind-up. A super MUST be reactable — an unblockable
    # instant nuke would just be a coin flip on who charged first.
    "super_windup_ms": 900,
    "super_cooldown_ms": 900,
    "super_base": 46,
    "super_crit_mult": 1.35,
    # Blocking a super still hurts a lot (it beats a normal block), but
    # it is the difference between surviving and not.
    "super_block_reduction": 0.55,
    # Parrying one is the highest-skill play in the game and fully
    # negates it, with a long punish window.
    "super_parry_stagger_ms": 1100,
    "super_parry_counter_mult": 0.45,
    "super_stamina_cost": 15.0,
    # ---- MOVEMENT ------------------------------------------------------
    # One axis, 0..arena_w. Slot 0 always stands left of slot 1. The
    # opening gap is inside a light's reach + lunge. Players don't steer:
    # close_in() walks them back into range after a knockback.
    "arena_w": 1000.0,
    "start_gap": 380.0,
    "min_gap": 230.0,
    "close_in_from": 380.0,     # further apart than this: start walking in
    "close_in_to": 310.0,       # near enough: a punch lands from here
    "walk_speed": 260.0,        # units/s towards the opponent
    "back_speed": 190.0,        # slower, so running away isn't a strategy
    "reach_light": 320.0,
    "reach_heavy": 350.0,
    "lunge": 110.0,             # how far an attack carries you forward
    "knockback_light": 34.0,
    "knockback_heavy": 80.0,
    "knockback_super": 170.0,
    # Jumping clears a punch (light). A heavy is a kick that catches you
    # in the air, and a super can't be jumped at all.
    "jump_ms": 620.0,
    "jump_clear_from": 90.0,
    "jump_clear_to": 530.0,
    "jump_cooldown_ms": 380.0,
    "jump_cost": 10.0,
}

AttackKind = Literal["light", "heavy", "super", "skill"]


@dataclass
class Combatant:
    """In-match state, initialized from on-chain stats."""

    stats: ChainStats
    mods: dict = field(default_factory=dict)  # equipped power modifiers
    max_hp: int = 0
    hp: int = 0
    stamina: float = TUNING["stamina_max"]
    exhausted_until: float = -1.0
    staggered_until: float = -1.0

    phase: Literal["idle", "windup", "cooldown"] = "idle"
    phase_ends_at: float = 0.0
    attack_kind: AttackKind = "light"

    block_opened_at: float = -1.0
    block_window_until: float = -1.0
    block_cooldown_until: float = -1.0
    recent_block_presses: list[float] = field(default_factory=list)

    damage_dealt: int = 0
    hits_landed: int = 0
    attacks_thrown: int = 0
    defends: int = 0
    parries: int = 0

    # --- movement (world coordinates; see TUNING) ---
    x: float = 0.0
    move_dir: int = 0              # held direction: -1 left, 0, 1 right
    logged_dir: int = 0
    jump_started: float = -1.0     # -1 = on the ground
    jump_dir: int = 0
    jump_ready_at: float = 0.0

    # --- signature ability (see abilities.py); mods["ability"] names it ---
    ability: ab.Ability | None = None
    special: ab.Super | None = None
    skill_ready_at: float = ab.FIRST_READY_MS
    fx: dict[str, float] = field(default_factory=dict)  # effect -> ends at
    fx_carry: float = 0.0          # fractions of HP owed by poison / heal

    # --- super meter ---
    super_meter: float = 0.0
    supers_landed: int = 0

    def __post_init__(self) -> None:
        s = self.stats
        # `hp_bonus` is the avatar's contribution — a heavier suit of
        # armour is literally more health to chew through.
        self.max_hp = (
            100 + s.level * 10 + s.defense // 2 + int(self.mods.get("hp_bonus", 0))
        )
        self.hp = self.max_hp
        self.ability = ab.ABILITIES.get(self.mods.get("ability", ""))
        self.special = ab.SUPERS.get(self.mods.get("ability", ""))

    # -- avatar-driven modifiers (default to "no effect") --
    @property
    def power_mult(self) -> float:
        """Hit power: multiplies damage this fighter deals."""
        rage = ab.RAGE_POWER if "rage" in self.fx else 1.0
        return float(self.mods.get("power_mult", 1.0)) * rage

    @property
    def damage_taken_mult(self) -> float:
        """Defence rate: multiplies damage this fighter receives."""
        m = float(self.mods.get("damage_taken_mult", 1.0))
        if "rage" in self.fx:
            m *= ab.RAGE_TAKEN
        return m * ab.ARMOR_DAMAGE if "armor" in self.fx else m

    @property
    def windup_mult(self) -> float:
        """Attack speed: <1 winds up faster, >1 slower."""
        slow = ab.SLOW_WINDUP if "slow" in self.fx else 1.0
        return float(self.mods.get("windup_mult", 1.0)) * slow

    @property
    def crit_bonus(self) -> float:
        return float(self.mods.get("crit_bonus", 0.0))

    @property
    def super_gain_mult(self) -> float:
        return float(self.mods.get("super_gain_mult", 1.0))

    @property
    def super_ready(self) -> bool:
        return self.super_meter >= TUNING["super_max"]

    def add_super(self, amount: float) -> None:
        self.super_meter = min(TUNING["super_max"], self.super_meter + amount)

    # -- abilities from evolution tier --
    @property
    def has_counter(self) -> bool:
        return self.stats.tier >= 2

    @property
    def has_predictive(self) -> bool:
        return self.stats.tier >= 2

    @property
    def has_quantum(self) -> bool:
        return self.stats.tier >= 3

    def windup_ms(self, kind: AttackKind) -> float:
        if kind == "super":
            # deliberately NOT scaled by avatar speed — every super gets
            # the same reactable telegraph, or fast avatars would own an
            # unanswerable move
            return TUNING["super_windup_ms"]
        if kind == "skill":
            return self.ability.windup_ms
        base = TUNING["windup_base"] - self.stats.speed * TUNING["windup_per_speed"]
        if kind == "heavy":
            base *= TUNING["heavy_windup_mult"]
        return max(90.0, base * self.windup_mult)

    def cooldown_ms(self) -> float:
        base = TUNING["cooldown_base"] - self.stats.speed * TUNING["cooldown_per_speed"]
        return max(80.0, base * self.windup_mult)

    def is_exhausted(self, now: float) -> bool:
        return now < self.exhausted_until

    def snapshot(self) -> dict:
        return {
            "hp": self.hp,
            "max_hp": self.max_hp,
            "stamina": round(self.stamina, 1),
            "phase": self.phase,
            "phase_ends_at": round(self.phase_ends_at),
            "attack_kind": self.attack_kind,
            "blocking": self.block_opened_at >= 0,
            "exhausted_until": round(self.exhausted_until),
            "staggered_until": round(self.staggered_until),
            "x": round(self.x),
            "move": self.move_dir,
            "jump_started": round(self.jump_started),
            # so the client only starts a block or a jump that will be accepted
            "block_ready_at": round(self.block_cooldown_until),
            "jump_ready_at": round(self.jump_ready_at),
            "super_meter": round(self.super_meter, 1),
            "super_ready": self.super_ready,
            "skill_ready_at": round(self.skill_ready_at) if self.ability else None,
            "skill_cd": self.ability.cooldown_ms if self.ability else 0,
            "fx": {k: round(v) for k, v in self.fx.items()},
            "score": {
                "damage": self.damage_dealt,
                "hits": self.hits_landed,
                "attacks": self.attacks_thrown,
                "defends": self.defends,
                "parries": self.parries,
                "supers": self.supers_landed,
            },
        }


class CombatMatch:
    """One fight. tick() is the only mutator besides the two inputs."""

    def __init__(
        self,
        a: ChainStats,
        b: ChainStats,
        seed: int | None = None,
        mods_a: dict | None = None,
        mods_b: dict | None = None,
    ):
        self.f: list[Combatant] = [
            Combatant(a, mods_a or {}),
            Combatant(b, mods_b or {}),
        ]
        mid, gap = TUNING["arena_w"] / 2, TUNING["start_gap"] / 2
        self.f[0].x, self.f[1].x = mid - gap, mid + gap
        self.t: float = 0.0
        self.over: bool = False
        self.winner: int | None = None
        self.win_reason: str = ""  # ko | score | hp | tiebreak
        self.rng = random.Random(seed)
        self.events: list[dict] = []  # not broadcast yet; the room clears it
        self.log: list[dict] = []  # full trace -> movesHash
        # Training only: when True the room loop stops advancing time, so
        # the coach can freeze a teachable moment. Inputs still register —
        # they're stamped at the frozen timestamp, which is exactly how a
        # guided parry is made reliable (see combat/coach.py).
        self.paused: bool = False

    # ------------------------------------------------------------- inputs

    def input_attack(self, who: int, kind: AttackKind) -> None:
        """Server-validated: taps during windup/cooldown/stagger do nothing."""
        if self.over:
            return
        f, now = self.f[who], self.t
        if f.phase != "idle" or now < f.staggered_until or f.is_exhausted(now):
            return
        if f.jump_started >= 0:
            return
        cost = TUNING["heavy_cost"] if kind == "heavy" else TUNING["light_cost"]
        if not self._spend(f, cost, now, who):
            return
        f.phase = "windup"
        f.attack_kind = kind
        f.phase_ends_at = now + f.windup_ms(kind)
        f.attacks_thrown += 1
        self._push({"t": round(now), "kind": "windup", "who": who, "attack": kind})

    def input_super(self, who: int) -> bool:
        """Spend a full meter on the special. Returns True if it launched.

        Server-authoritative like every other input: a client that asks
        for a super without a full bar simply gets ignored.
        """
        if self.over:
            return False
        f, now = self.f[who], self.t
        if not f.super_ready:
            return False
        if f.phase != "idle" or now < f.staggered_until or f.is_exhausted(now):
            return False
        if f.jump_started >= 0:
            return False
        # A super costs stamina too, so it can't be fired while gassed out
        if not self._spend(f, TUNING["super_stamina_cost"], now, who):
            return False

        f.super_meter = 0.0
        f.phase = "windup"
        f.attack_kind = "super"
        f.phase_ends_at = now + f.windup_ms("super")
        f.attacks_thrown += 1
        self._push({
            "t": round(now), "kind": "super_start", "who": who,
            "windup_ms": round(f.windup_ms("super")),
            "fighter": f.mods.get("ability", ""),
        })
        return True

    def input_skill(self, who: int) -> bool:
        """Use this fighter's signature ability. True if it went off."""
        f, now = self.f[who], self.t
        a = f.ability
        if self.over or a is None or now < f.skill_ready_at:
            return False
        if (f.phase == "windup" or now < f.staggered_until or f.jump_started >= 0
                or f.is_exhausted(now)):
            return False
        if a.kind == "strike" and f.phase != "idle":
            return False
        if not self._spend(f, a.cost, now, who):
            return False
        f.skill_ready_at = now + a.cooldown_ms
        self._push({"t": round(now), "kind": "skill", "who": who,
                    "fighter": f.mods["ability"]})
        if a.kind == "strike":
            f.phase, f.attack_kind = "windup", "skill"
            f.phase_ends_at = now + a.windup_ms
            f.attacks_thrown += 1
            return True
        if a.effect == "heal":
            for bad in ("poison", "slow", "hex"):
                f.fx.pop(bad, None)
        if a.effect == "shadow":
            f.fx["ambush"] = now + ab.AMBUSH_MS
        f.fx[a.effect] = now + a.effect_ms
        return True

    def input_defend(self, who: int) -> None:
        if self.over:
            return
        f, now = self.f[who], self.t
        if now < f.block_cooldown_until or now < f.staggered_until:
            return
        if f.jump_started >= 0:
            return
        if not self._spend(f, TUNING["defend_cost"], now, who):
            return
        f.recent_block_presses = [
            t for t in f.recent_block_presses
            if now - t < TUNING["block_spam_memory_ms"]
        ]
        shrink = min(0.75, len(f.recent_block_presses) * TUNING["block_spam_shrink"])
        f.recent_block_presses.append(now)
        win = TUNING["block_window_ms"] * (1 - shrink)
        if f.is_exhausted(now):
            win *= TUNING["exhaust_block_window_mult"]
        f.block_opened_at = now
        f.block_window_until = now + win
        f.block_cooldown_until = now + win + TUNING["block_cooldown_ms"]
        self._push({"t": round(now), "kind": "defend", "who": who})

    def input_move(self, who: int, direction: int) -> None:
        """Hold a direction (world space). Applied on the next tick."""
        if not self.over and direction in (-1, 0, 1):
            self.f[who].move_dir = direction

    def close_in(self, who: int) -> None:
        """Walk a player's fighter into range. Called every server tick."""
        if self.gap > TUNING["close_in_from"]:
            self.input_move(who, 1 if who == 0 else -1)
        elif self.gap <= TUNING["close_in_to"]:
            self.input_move(who, 0)

    def input_jump(self, who: int) -> None:
        if self.over:
            return
        f, now = self.f[who], self.t
        if (f.jump_started >= 0 or now < f.jump_ready_at or f.phase == "windup"
                or f.block_opened_at >= 0 or now < f.staggered_until):
            return
        if not self._spend(f, TUNING["jump_cost"], now, who):
            return
        f.jump_started, f.jump_dir = now, f.move_dir
        self._push({"t": round(now), "kind": "jump", "who": who})

    # ---------------------------------------------------------- movement

    @property
    def gap(self) -> float:
        return self.f[1].x - self.f[0].x

    def airborne(self, who: int) -> bool:
        """High enough off the ground for a punch to pass underneath."""
        f = self.f[who]
        return f.jump_started >= 0 and (
            TUNING["jump_clear_from"] <= self.t - f.jump_started <= TUNING["jump_clear_to"]
        )

    def in_reach(self, who: int, kind: AttackKind, lunge: bool = False) -> bool:
        if kind == "super":
            return True
        if kind == "skill":
            a = self.f[who].ability
            return a.dash or self.gap <= a.reach
        return self.gap <= TUNING[f"reach_{kind}"] + (TUNING["lunge"] if lunge else 0)

    def _place(self) -> None:
        """Keep both inside the arena and never closer than min_gap."""
        a, b, w, near = self.f[0], self.f[1], TUNING["arena_w"], TUNING["min_gap"]
        if (overlap := near - (b.x - a.x)) > 0:
            a.x -= overlap / 2
            b.x += overlap / 2
        a.x = min(max(a.x, near / 2), w - near * 1.5)
        b.x = max(min(b.x, w - near / 2), a.x + near)
        a.x = min(a.x, b.x - near)

    def _move(self, dt_ms: float) -> None:
        now = self.t
        for who, f in enumerate(self.f):
            if f.move_dir != f.logged_dir:  # at most one entry per tick
                f.logged_dir = f.move_dir
                self._push({"t": round(now), "kind": "move", "who": who, "dir": f.move_dir})
            forward = 1 if who == 0 else -1
            if f.jump_started >= 0 and now - f.jump_started >= TUNING["jump_ms"]:
                f.jump_started = -1.0
                f.jump_ready_at = now + TUNING["jump_cooldown_ms"]
            if f.phase == "windup":
                # Every strike steps in; a super charges the whole distance.
                dash = f.attack_kind == "super" or (
                    f.attack_kind == "skill" and f.ability.dash)
                if (f.attack_kind == "skill" and not dash) or (
                        f.attack_kind == "super" and f.special and not f.special.charge):
                    continue  # thrown from where they stand
                stop = TUNING["min_gap"] if dash \
                    else TUNING[f"reach_{f.attack_kind}"] * 0.8
                dist = TUNING["arena_w"] if dash else TUNING["lunge"]
                step = dist * dt_ms / f.windup_ms(f.attack_kind)
                f.x += forward * max(0.0, min(step, self.gap - stop))
                continue
            d = f.jump_dir if f.jump_started >= 0 else f.move_dir
            if not d or now < f.staggered_until or f.block_opened_at >= 0:
                continue
            if "hex" in f.fx and f.jump_started < 0:
                d = -d
            v = TUNING["walk_speed"] if d == forward else TUNING["back_speed"]
            v *= 0.85 + f.stats.speed / 400   # fast agents have better feet
            if f.jump_started < 0 and (f.is_exhausted(now) or f.phase == "cooldown"):
                v *= 0.5
            if "slow" in f.fx:
                v *= ab.SLOW_SPEED
            f.x += d * v * dt_ms / 1000
        self._place()

    def _knock(self, victim: int, dist: float) -> None:
        """Push a fighter back; against the wall, the attacker recoils."""
        if "armor" in self.f[victim].fx:
            return
        away = -1 if victim == 0 else 1
        v, a, half = self.f[victim], self.f[1 - victim], TUNING["min_gap"] / 2
        room = v.x - half if victim == 0 else TUNING["arena_w"] - half - v.x
        moved = min(dist, max(0.0, room))
        v.x += away * moved
        a.x -= away * (dist - moved) * 0.6
        self._place()

    # --------------------------------------------------------------- tick

    def tick(self, dt_ms: float) -> None:
        if self.over:
            return
        self.t += dt_ms
        now = self.t

        self._move(dt_ms)
        self._effects(dt_ms)
        if self.over:
            return

        for f in self.f:
            regen = (
                TUNING["second_wind_regen"]
                if f.stamina < TUNING["second_wind_at"]
                else TUNING["regen_per_sec"]
            ) * f.mods.get("regen_mult", 1.0) * (ab.POISON_REGEN if "poison" in f.fx else 1)
            if not f.is_exhausted(now):
                f.stamina = min(
                    TUNING["stamina_max"], f.stamina + regen * dt_ms / 1000
                )
            elif f.exhausted_until <= now:
                f.stamina = max(f.stamina, 20.0)
            if f.block_opened_at >= 0 and now > f.block_window_until:
                f.block_opened_at = -1.0

        for idx in (0, 1):
            if self.over:
                break  # a KO this tick ends the fight; no post-death swings
            f = self.f[idx]
            if f.phase == "windup" and now >= f.phase_ends_at:
                if now < f.staggered_until:
                    f.phase = "cooldown"  # parried mid-swing: fizzle
                    f.phase_ends_at = now + f.cooldown_ms()
                else:
                    self._resolve_hit(idx)
            elif f.phase == "cooldown" and now >= f.phase_ends_at:
                f.phase = "idle"

        if not self.over and now >= TUNING["match_duration_ms"]:
            self.over = True
            sa, sb = self.score(0), self.score(1)
            if sa != sb:
                self.winner = 0 if sa > sb else 1
                self.win_reason = "score"
            elif self.f[0].hp != self.f[1].hp:
                self.winner = 0 if self.f[0].hp > self.f[1].hp else 1
                self.win_reason = "hp"
            else:
                self.winner = 0 if self.f[0].stats.speed >= self.f[1].stats.speed else 1
                self.win_reason = "tiebreak"
            self._push({"t": round(now), "kind": "time", "winner": self.winner})

    # ------------------------------------------------------------ internal

    def _effects(self, dt_ms: float) -> None:
        """Poison and healing over time, then drop whatever has run out."""
        for who, f in enumerate(self.f):
            owed = 0.0
            if "poison" in f.fx:
                owed -= ab.POISON_PER_SEC * dt_ms / 1000
            if "heal" in f.fx:
                owed += f.max_hp * ab.HEAL_SHARE * dt_ms / f.ability.effect_ms
            f.fx_carry += owed
            whole = int(f.fx_carry)
            if whole:
                f.fx_carry -= whole
                before = f.hp
                f.hp = max(0, min(f.max_hp, f.hp + whole))
                if whole < 0:
                    self.f[1 - who].damage_dealt += before - f.hp
            f.fx = {k: end for k, end in f.fx.items() if end > self.t}
        self._check_ko()

    def _check_ko(self, by: str = "") -> None:
        for idx in (0, 1):
            if self.f[idx].hp <= 0 and not self.over:
                self.over = True
                self.winner = 1 - idx
                self.win_reason = "ko"
                self._push({"t": round(self.t), "kind": "ko", "who": idx, "by": by})

    def _spend(self, f: Combatant, raw: float, now: float, who: int) -> bool:
        if f.is_exhausted(now):
            return False
        f.stamina -= raw * (1 - f.stats.intelligence * TUNING["int_cost_discount"])
        if f.stamina <= 0:
            f.stamina = 0
            f.exhausted_until = (
                now + TUNING["exhaust_ms"]
                - f.stats.intelligence * TUNING["exhaust_ms_per_int"]
            )
            self._push({"t": round(now), "kind": "exhausted", "who": who})
        return True

    def _resolve_hit(self, attacker_idx: int) -> None:
        atk = self.f[attacker_idx]
        d_idx = 1 - attacker_idx
        dfd = self.f[d_idx]
        now, kind = self.t, atk.attack_kind
        is_super = kind == "super"
        skill = atk.ability if kind == "skill" else None
        special = atk.special if is_super else None

        jumped = self.airborne(d_idx) and (
            kind == "light" or bool(skill and skill.jumpable))
        # Vanished, or swinging while hexed: it goes straight through.
        dodged = jumped or "shadow" in dfd.fx
        if atk.fx.pop("hex", None):
            dodged = True
        if dodged or not self.in_reach(attacker_idx, kind):
            self._push({"t": round(now), "kind": "whiff", "who": attacker_idx,
                        "attack": kind, "jumped": dodged})
            atk.phase = "cooldown"
            atk.phase_ends_at = now + atk.cooldown_ms()
            return

        base = (
            (special.base if special else TUNING["super_base"]) if is_super
            else skill.base if skill
            else TUNING["heavy_base"] if kind == "heavy"
            else TUNING["light_base"]
        )
        dmg = base * (1 + atk.stats.attack / 200)
        dmg *= 1 - dfd.stats.defense / (dfd.stats.defense + 150)
        # --- avatar modifiers: the attacker's hit power vs the
        # defender's defence rate. Both default to 1.0, so an agent with
        # no skin equipped fights exactly as it always did.
        dmg *= atk.power_mult
        dmg *= dfd.damage_taken_mult
        crit = self.rng.random() < (
            TUNING["crit_base"]
            + atk.stats.intelligence * TUNING["crit_per_int"]
            + atk.crit_bonus
        )
        if atk.fx.pop("ambush", None):
            crit = True
            atk.fx.pop("shadow", None)
        if crit:
            dmg *= TUNING["super_crit_mult"] if is_super else TUNING["crit_mult"]
        if special:
            dmg *= 1 + special.execute * (1 - dfd.hp / dfd.max_hp)
        if dfd.is_exhausted(now):
            dmg *= TUNING["exhaust_dmg_taken_mult"]

        block_open = now <= dfd.block_window_until and dfd.block_opened_at >= 0
        opened_ago = now - dfd.block_opened_at
        parry_window = TUNING["parry_window_ms"] + dfd.mods.get("parry_bonus_ms", 0)
        is_parry = block_open and opened_ago <= parry_window
        if block_open and not is_parry and dfd.has_quantum and self.rng.random() < 0.10:
            is_parry = True
        riposte = dfd.fx.pop("riposte", None) is not None
        is_parry = is_parry or riposte

        if is_parry:
            # Parrying a super is the single biggest swing in the game:
            # the whole move is negated and the punish window is long.
            atk.staggered_until = now + (
                TUNING["super_parry_stagger_ms"] if is_super else TUNING["stagger_ms"]
            )
            dfd.parries += 1
            dfd.defends += 1
            dfd.add_super(TUNING["super_gain_on_parry"] * dfd.super_gain_mult)
            counter = 0
            if dfd.has_counter or is_super or riposte:
                mult = (ab.RIPOSTE_COUNTER if riposte
                        else TUNING["super_parry_counter_mult"] if is_super else 0.3)
                counter = max(1, round(dmg * mult))
                atk.hp = max(0, atk.hp - counter)
                dfd.damage_dealt += counter
            self._push({
                "t": round(now), "kind": "super_parried" if is_super else "parry",
                "who": d_idx, "counter": counter, "attacker_hp": atk.hp,
            })
        elif block_open:
            if is_super:
                # A super punches through a guard harder than a heavy —
                # blocking survives it, it doesn't shrug it off.
                reduction = min(
                    0.75,
                    TUNING["super_block_reduction"]
                    + dfd.mods.get("block_bonus", 0.0),
                ) * (special.block_mult if special else 1)
            elif kind == "heavy" or (skill and skill.guard_break):
                reduction = TUNING["heavy_vs_block_reduction"]
            else:
                reduction = min(
                    0.9,
                    TUNING["block_reduction"]
                    + dfd.stats.defense * TUNING["block_reduction_per_def"]
                    + dfd.mods.get("block_bonus", 0.0),
                )
            taken = max(1, round(dmg * (1 - reduction)))
            dfd.hp = max(0, dfd.hp - taken)
            atk.damage_dealt += taken
            dfd.defends += 1
            atk.add_super(taken * TUNING["super_gain_per_dmg_dealt"] * atk.super_gain_mult)
            dfd.add_super(
                (taken * TUNING["super_gain_per_dmg_taken"]
                 + TUNING["super_gain_on_block"]) * dfd.super_gain_mult
            )
            self._push({
                "t": round(now), "kind": "super_blocked" if is_super else "blocked",
                "who": d_idx, "dmg": taken, "target_hp": dfd.hp,
            })
        else:
            taken = max(1, round(dmg))
            dfd.hp = max(0, dfd.hp - taken)
            atk.damage_dealt += taken
            atk.hits_landed += 1
            if is_super:
                atk.supers_landed += 1
            # Landing hits is the main way the meter fills; eating them
            # fills it slower, so a player being beaten down still earns
            # a comeback button instead of just losing faster.
            atk.add_super(taken * TUNING["super_gain_per_dmg_dealt"] * atk.super_gain_mult)
            dfd.add_super(taken * TUNING["super_gain_per_dmg_taken"] * dfd.super_gain_mult)
            self._push({
                "t": round(now), "kind": "super_hit" if is_super else "hit",
                "who": attacker_idx, "attack": kind, "dmg": taken,
                "crit": crit, "target_hp": dfd.hp,
            })
            if special:
                self._super_power(special, atk, dfd, taken)
            if skill and skill.effect:
                dfd.fx[skill.effect] = now + skill.effect_ms
            if skill is ab.ABILITIES["av_nexus"]:
                took = min(ab.DRAIN_STAMINA, max(0.0, dfd.stamina - 5))
                dfd.stamina -= took
                atk.stamina = min(TUNING["stamina_max"], atk.stamina + took)
                charge = min(ab.DRAIN_SUPER, dfd.super_meter)
                dfd.super_meter -= charge
                atk.add_super(charge)
        if not is_parry and "rage" in atk.fx:
            atk.hp = min(atk.max_hp, atk.hp + round(taken * ab.RAGE_LIFESTEAL))
        if not is_parry:
            push = skill.knock if skill else special.knock if special else TUNING[f"knockback_{kind}"]
            if push < 0:  # dragged in, not thrown
                if not block_open:
                    dfd.x += max(0.0, min(-push, self.gap - TUNING["min_gap"])) * (
                        -1 if d_idx == 1 else 1)
            else:
                self._knock(d_idx, push * 0.5 if block_open else push)

        atk.phase = "cooldown"
        atk.phase_ends_at = now + (
            TUNING["super_cooldown_ms"] if is_super else atk.cooldown_ms()
        )

        self._check_ko(kind)

    def _super_power(self, sp: ab.Super, atk: Combatant, dfd: Combatant, dealt: int) -> None:
        """Whatever this fighter's super does beyond the damage."""
        now = self.t
        if sp.stun_ms:
            dfd.staggered_until = max(dfd.staggered_until, now + sp.stun_ms)
        for name, ms in sp.fx:
            dfd.fx[name] = now + ms
        for name, ms in sp.self_fx:
            atk.fx[name] = now + ms
        if "ambush" in atk.fx:
            atk.skill_ready_at = now
        if sp.heal or sp.lifesteal:
            atk.hp = min(atk.max_hp, atk.hp + round(
                sp.heal * atk.max_hp + sp.lifesteal * dealt))
        if sp.drain:
            took = min(sp.drain, max(0.0, dfd.stamina - 5))
            dfd.stamina -= took
            atk.stamina = min(TUNING["stamina_max"], atk.stamina + took)

    def _push(self, e: dict) -> None:
        self.events.append(e)
        self.log.append(e)

    # -------------------------------------------------------------- views

    def score(self, who: int) -> int:
        f = self.f[who]
        return round(
            f.damage_dealt
            + f.defends * TUNING["defend_score"]
            + f.parries * TUNING["parry_score"]
            + f.supers_landed * TUNING["super_score"]
        )

    def snapshot(self) -> dict:
        return {
            "t": round(self.t),
            "over": self.over,
            "winner": self.winner,
            "fighters": [f.snapshot() for f in self.f],
            "events": self.events,
        }

    def result_log(self) -> dict:
        """Full auditable trace — hash this into movesHash."""
        return {
            "mode": "realtime",
            "duration_ms": round(self.t),
            "winner": self.winner,
            "win_reason": self.win_reason,
            "fighters": [
                {
                    "token_id": f.stats.token_id,
                    "name": f.stats.name,
                    "final_hp": f.hp,
                    "max_hp": f.max_hp,
                    "score": self.score(i),
                    "hits": f.hits_landed,
                    "defends": f.defends,
                    "parries": f.parries,
                    "supers": f.supers_landed,
                    # the avatar's contribution is part of the auditable
                    # record — a replay must explain why numbers differed
                    "mods": f.mods or {},
                }
                for i, f in enumerate(self.f)
            ],
            "trace": self.log,
        }
