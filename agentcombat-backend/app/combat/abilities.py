"""Signature abilities — one per fighter, used by pulling the stick down.

Two shapes:
  strike  has a wind-up like any attack, so it can be blocked, parried and
          (when `jumpable`) jumped. Its effect only lands on a clean hit.
  self    takes hold the moment it's pressed.

An effect is a named entry in `Combatant.fx` with the match time it ends.
What each one does lives in engine.py, next to the rule it changes.
Display names and descriptions are in frontend/lib/avatars.ts.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Ability:
    kind: str                    # strike | self
    cooldown_ms: float
    cost: float = 12.0           # stamina
    effect: str = ""             # on the victim (strike) or the user (self)
    effect_ms: float = 0.0
    # --- strikes only ---
    windup_ms: float = 0.0
    base: float = 0.0            # damage before stats
    reach: float = 0.0
    knock: float = 30.0
    jumpable: bool = True
    dash: bool = False           # closes the whole distance first
    guard_break: bool = False    # a block only stops as much as it does a heavy


ABILITIES: dict[str, Ability] = {
    # Blitz: crosses the arena and hits before most people react
    "av_voltex": Ability("strike", 9_000, windup_ms=300, base=14, reach=340, dash=True),
    # Fortress: half damage, and nothing pushes him back
    "av_titan": Ability("self", 11_000, effect="armor", effect_ms=3_000),
    # Riposte: the next strike to reach him is parried and answered
    "av_kensei": Ability("self", 15_000, effect="riposte", effect_ms=600),
    # Acid Bomb: burns over time and halves stamina recovery
    "av_toxin": Ability("strike", 10_000, windup_ms=450, base=5, reach=560,
                        effect="poison", effect_ms=4_000),
    # Berserk: hits harder and heals from it, but takes more
    "av_rageon": Ability("self", 13_000, effect="rage", effect_ms=4_000),
    # Rail Shot: hits from anywhere, with a long tell
    "av_orion": Ability("strike", 9_000, windup_ms=620, base=20, reach=1_000, knock=70),
    # Vanish: nothing can touch her, and her next strike is a sure critical
    "av_nyx": Ability("self", 11_000, effect="shadow", effect_ms=900),
    # Deep Freeze: slows feet and fists
    "av_frostblade": Ability("strike", 10_000, windup_ms=380, base=17, reach=560,
                             effect="slow", effect_ms=3_000),
    # Power Drain: steals stamina and super charge
    "av_nexus": Ability("strike", 10_000, windup_ms=430, base=9, reach=540),
    # Hex: flips left and right, and the next strike misses
    "av_vixen": Ability("strike", 11_000, windup_ms=420, base=11, reach=540,
                        effect="hex", effect_ms=2_600),
    # Nova: blasts the opponent across the arena, straight through a guard
    "av_zenith": Ability("strike", 11_000, windup_ms=420, base=15, reach=430,
                         knock=300, jumpable=False, guard_break=True),
    # Grace: heals over time and clears whatever is on her
    "av_seraph": Ability("self", 15_000, effect="heal", effect_ms=3_000),
}

#: nobody opens with a skill; the first few seconds are for reading each other
FIRST_READY_MS = 3_000

ARMOR_DAMAGE = 0.4
RIPOSTE_COUNTER = 0.25
POISON_PER_SEC = 3.5
POISON_REGEN = 0.5
RAGE_POWER = 1.30
RAGE_TAKEN = 1.12
RAGE_LIFESTEAL = 0.25
SLOW_SPEED = 0.45
SLOW_WINDUP = 1.5
DRAIN_STAMINA = 24.0
DRAIN_SUPER = 20.0
HEAL_SHARE = 0.09            # of max HP, over the whole effect
AMBUSH_MS = 3_000            # how long the sure critical waits for a strike


# ---------------------------------------------------------------- supers

@dataclass(frozen=True)
class Super:
    """What a full meter buys. Every super keeps the same long tell and can be
    blocked or parried; the extras below only land on a clean hit."""

    base: float                  # damage before stats (a plain super is 46)
    charge: bool = True          # runs in; False = cast from where they stand
    knock: float = 170.0
    stun_ms: float = 0.0
    fx: tuple[tuple[str, float], ...] = ()        # on the victim
    self_fx: tuple[tuple[str, float], ...] = ()   # on the user
    lifesteal: float = 0.0       # share of the damage dealt
    heal: float = 0.0            # share of own max HP
    drain: float = 0.0           # stamina taken
    execute: float = 0.0         # extra damage at 0 HP left, scaling from none
    block_mult: float = 1.0      # how well a guard works against it


SUPERS: dict[str, Super] = {
    # Thunder God: a storm of bolts that leaves them stunned
    "av_voltex": Super(42, stun_ms=900),
    # Earthbreaker: throws them across the arena; he comes out armoured
    "av_titan": Super(45, knock=380, self_fx=(("armor", 2_500),)),
    # Thousand Cuts: the weaker they are, the deeper it cuts
    "av_kensei": Super(37, execute=0.45),
    # Plague: a long, heavy poison
    "av_toxin": Super(38, charge=False, fx=(("poison", 7_000),)),
    # Inferno: heals him for part of what it burns
    "av_rageon": Super(43, lifesteal=0.35),
    # Orbital Strike: a beam from the sky that a guard only half stops
    "av_orion": Super(42, charge=False, block_mult=0.7),
    # Death Mark: her next strike is a sure critical and Vanish is ready again
    "av_nyx": Super(43, self_fx=(("ambush", 5_000),)),
    # Absolute Zero: frozen solid, then slow
    "av_frostblade": Super(47, charge=False, knock=0, stun_ms=1_300, fx=(("slow", 4_500),)),
    # Singularity: drags them in and empties their tank
    "av_nexus": Super(40, charge=False, knock=-260, drain=50),
    # Nightmare: hexed, and it feeds on their stamina
    "av_vixen": Super(41, charge=False, fx=(("hex", 5_000),), drain=25),
    # Supernova: the biggest single hit in the game
    "av_zenith": Super(52, knock=260),
    # Judgement: a pillar of light that heals her
    "av_seraph": Super(36, charge=False, heal=0.10),
}
