"""Bot tap AI — the personality engine, real-time edition.

The same three personalities that drive turn-based simulation now decide
WHEN to tap. Bots perceive the opponent's wind-up only after a human-like
reaction delay (scaled by intelligence and the Predictive Attack
ability), so parries are earned, not scripted.

Used for: solo house bots, offline league opponents, and disconnect
takeover in live matches.
"""

from __future__ import annotations

import random

from .engine import TUNING, CombatMatch

# reaction delay ms by personality (before INT reduction)
BASE_REACTION = {0: 300, 1: 220, 2: 250}  # aggressive / defensive / tactical
DECISION_CADENCE_MS = 120  # how often the bot thinks
PASSIVE_AFTER_MS = 2200  # opponent hasn't swung for this long: go to them


class BotController:
    def __init__(self, match: CombatMatch, who: int, seed: int | None = None):
        self.m = match
        self.who = who
        self.rng = random.Random(seed)
        self.next_think = 0.0
        self.seen_windup_at: float | None = None
        self.react_at: float | None = None
        self.opp_intervals: list[float] = []  # tactical: rhythm reading
        self.last_opp_attack: float | None = None

    # ----------------------------------------------------------- perception

    def _reaction_ms(self) -> float:
        me = self.m.f[self.who]
        base = BASE_REACTION[me.stats.personality.value]
        base -= me.stats.intelligence * 0.6
        if me.has_predictive:
            base -= 100  # telegraphs read earlier
        return max(80.0, base + self.rng.uniform(-30, 30))

    def _observe(self) -> None:
        opp = self.m.f[1 - self.who]
        now = self.m.t
        if opp.phase == "windup":
            if self.seen_windup_at is None:
                self.seen_windup_at = now
                self.react_at = now + self._reaction_ms()
                if self.last_opp_attack is not None:
                    self.opp_intervals.append(now - self.last_opp_attack)
                    self.opp_intervals = self.opp_intervals[-6:]
                self.last_opp_attack = now
        else:
            self.seen_windup_at = None
            self.react_at = None

    # ------------------------------------------------------------- thinking

    def update(self) -> None:
        """Call every server tick."""
        m, now = self.m, self.m.t
        if m.over:
            return
        self._observe()
        me = m.f[self.who]
        opp = m.f[1 - self.who]

        # Reactive defense: if we've registered the wind-up and the hit is
        # coming, try to time the block near impact (that's how parries
        # happen naturally).
        if (
            self.react_at is not None
            and now >= self.react_at
            and opp.phase == "windup"
        ):
            time_to_impact = opp.phase_ends_at - now
            p = me.stats.personality.value
            defend_chance = {0: 0.35, 1: 0.8, 2: 0.65}[p]
            # An incoming SUPER is the one thing every personality
            # respects — its long telegraph is exactly the window the
            # defender is meant to use, so bots take it seriously
            # instead of eating 46 base damage to the face.
            # Enough that ignoring a super is never correct, low enough
            # that landing one still feels earned — at +0.45 the bot
            # blocked essentially every super and the meter became
            # decorative.
            if opp.attack_kind == "super":
                defend_chance = min(0.85, defend_chance + 0.22)
            # tactical waits to block close to impact for the parry
            patience = 1.4 if p == 2 else 2.2
            if me.has_predictive:
                # Seeing it sooner must mean better timing, not guarding so
                # early that the parry window has gone by impact.
                patience = {1: 1.3, 2: 1.25}.get(p, 1.7)
            trigger = time_to_impact <= TUNING["parry_window_ms"] * patience
            # Now and then hop over a punch instead of blocking it.
            if (opp.attack_kind == "light" and 150 <= time_to_impact <= 260
                    and self.rng.random() < 0.12):
                m.input_jump(self.who)
                self.react_at = None
                return
            # A defensive skill is an answer too, if there's one ready.
            if (me.ability and me.ability.effect in ("armor", "riposte", "shadow")
                    and time_to_impact <= 320 and self.rng.random() < 0.6
                    and m.input_skill(self.who)):
                self.react_at = None
                return
            if trigger and self.rng.random() < defend_chance:
                m.input_defend(self.who)
                self.react_at = None
                return

        if now < self.next_think:
            return
        self.next_think = now + DECISION_CADENCE_MS + self.rng.uniform(0, 60)

        if me.phase != "idle" or me.is_exhausted(now) or now < me.staggered_until:
            return

        p = me.stats.personality.value
        stam = me.stamina

        # ---- footwork: close in until a strike would land, back off to
        # breathe when low on stamina, otherwise hold ground.
        forward = 1 if self.who == 0 else -1
        close_enough = {0: 295, 1: 330, 2: 315}[p]
        if m.gap > close_enough + 60:
            m.input_move(self.who, forward)
        elif stam < 28 and m.gap < 410 and p != 0:
            m.input_move(self.who, -forward)
        elif m.gap <= close_enough:
            m.input_move(self.who, 0)
        if (not m.in_reach(self.who, "light", lunge=True) and not me.super_ready
                and not (me.ability and now >= me.skill_ready_at)):
            return

        # ---- signature skill
        a = me.ability
        if a and now >= me.skill_ready_at and stam > a.cost + 15:
            use = {
                "strike": m.in_reach(self.who, "skill") and self.rng.random() < 0.35,
                "self": (a.effect == "rage" and m.gap < 420)
                        or (a.effect == "heal" and me.hp < me.max_hp * 0.8),
            }[a.kind]
            if use and m.input_skill(self.who):
                return

        # ---- super: fire it when the meter is full and the moment is
        # right. Personality decides how patient the bot is: the
        # aggressive one throws it the second it lights up, the tactical
        # one saves it for a window the player can't answer.
        if me.super_ready:
            opp_helpless = (
                now < opp.staggered_until
                or opp.is_exhausted(now)
                or opp.phase == "cooldown"
            )
            fire = {
                0: opp_helpless or self.rng.random() < 0.45,
                1: opp_helpless or opp.hp <= opp.max_hp * 0.3,
                2: opp_helpless,
            }[p]
            if fire and m.input_super(self.who):
                return

        if not m.in_reach(self.who, "light", lunge=True):
            return

        if p == 0:  # aggressive: pressure, punish stagger, heavy often
            if now < opp.staggered_until or opp.is_exhausted(now):
                m.input_attack(self.who, "heavy")
            elif stam > 28 and self.rng.random() < 0.55:
                kind = "heavy" if self.rng.random() < 0.3 else "light"
                m.input_attack(self.who, kind)

        elif p != 0 and now - (self.last_opp_attack or 0) > PASSIVE_AFTER_MS:
            # Counter-punchers need something to counter. Without this, a
            # player who did nothing got a 0-0 draw and won the tiebreak.
            if stam > 45 and self.rng.random() < 0.35:
                kind = "heavy" if self.rng.random() < 0.3 else "light"
                m.input_attack(self.who, kind)

        elif p == 1:  # defensive: conserve, punish after defends
            just_defended = any(
                e.get("kind") in ("blocked", "parry") and e.get("who") == self.who
                for e in m.log[-4:]
            )
            if now < opp.staggered_until:
                m.input_attack(self.who, "heavy")
            elif just_defended and stam > 35:
                m.input_attack(self.who, "light")
            elif stam > 60 and opp.phase == "cooldown" and self.rng.random() < 0.5:
                m.input_attack(self.who, "light")

        else:  # tactical: read rhythm, strike between opponent swings
            if now < opp.staggered_until or opp.is_exhausted(now):
                m.input_attack(self.who, "heavy")
                return
            avg = (
                sum(self.opp_intervals) / len(self.opp_intervals)
                if len(self.opp_intervals) >= 2
                else None
            )
            in_gap = opp.phase == "cooldown" or (
                avg is not None
                and self.last_opp_attack is not None
                and (now - self.last_opp_attack) < avg * 0.55
            )
            if in_gap and stam > 30 and self.rng.random() < 0.6:
                kind = "heavy" if stam > 55 and self.rng.random() < 0.35 else "light"
                m.input_attack(self.who, kind)
