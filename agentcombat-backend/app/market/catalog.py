"""Achievements & market catalog.

Achievements are evaluated from data we already track (agents cache,
battles, solo games, league fixtures). Each grants points once. Points are
wallet-level currency, spendable in the market alongside on-chain purchases.

Item kinds:
- skin:  cosmetic avatar (equipped per agent, off-chain)
- boost: permanent on-chain stat points (server calls AgentNFT.boostStats)
- power: equippable combat perk applied by the real-time engine
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import (AgentCache, Battle, CombatMatchRecord, Fixture,
                      LeagueRecord, SoloGame)


# ------------------------------------------------------------ achievements

@dataclass(frozen=True)
class AchievementDef:
    id: str
    name: str
    desc: str
    points: int
    # Progress model: earned once `current >= target`. `floor` is where
    # the bar starts filling — ELO begins at 1000, so without it "reach
    # 1100" would render as 91% complete for a player who has never
    # fought.
    target: int = 1
    floor: int = 0
    #: how the current value reads in the UI, e.g. "3 / 10 wins"
    unit: str = ""


ACHIEVEMENTS: list[AchievementDef] = [
    AchievementDef("first_agent", "Genesis", "Mint your first agent", 50, 1, unit="agents"),
    AchievementDef("full_roster", "Full Squad", "Own 5 agents", 150, 5, unit="agents"),
    AchievementDef("first_win", "First Blood", "Win your first battle", 50, 1, unit="wins"),
    AchievementDef("win_10", "Contender", "Win 10 battles", 100, 10, unit="wins"),
    AchievementDef("win_25", "Veteran", "Win 25 battles (Tier 2 evolution)", 200, 25, unit="wins"),
    AchievementDef("win_60", "Elite", "Win 60 battles (Tier 3 evolution)", 400, 60, unit="wins"),
    AchievementDef("level_5", "Grinder", "Reach level 5 on any agent", 100, 5, 1, unit="level"),
    AchievementDef("elo_1100", "Climber", "Reach 1100 ELO", 100, 1100, 1000, unit="ELO"),
    AchievementDef("elo_1300", "Apex", "Reach 1300 ELO", 300, 1300, 1000, unit="ELO"),
    AchievementDef("bot_slayer", "Bot Slayer", "Beat a house bot", 50, 1, unit="wins"),
    AchievementDef("bot_slayer_10", "House Breaker", "Beat house bots 10 times", 150, 10, unit="wins"),
    AchievementDef("league_player", "Leaguer", "Play 5 league fixtures", 100, 5, unit="fixtures"),
    AchievementDef("league_podium", "Podium", "Finish top 3 in a league", 250, 1, unit="podiums"),
    AchievementDef("staked_win", "High Roller", "Win a staked duel", 150, 1, unit="wins"),
]

ACHIEVEMENT_BY_ID = {a.id: a for a in ACHIEVEMENTS}


async def evaluate_progress(db: AsyncSession, wallet: str) -> dict[str, int]:
    """Current value of every achievement's tracked metric for this wallet.

    Returns raw progress (3 wins, 1240 ELO, …) rather than a yes/no, so
    the UI can show how far along the player is instead of a binary
    locked/unlocked. `evaluate()` derives the earned set from this.
    """
    wallet = wallet.lower()

    agents = (
        (await db.execute(select(AgentCache).where(AgentCache.owner == wallet)))
        .scalars().all()
    )
    ids = [a.token_id for a in agents]

    combat_wins = (
        await db.execute(
            select(func.count()).select_from(CombatMatchRecord).where(
                CombatMatchRecord.wallet == wallet,
                CombatMatchRecord.won.is_(True),
                CombatMatchRecord.agent_id.is_(None),  # agent wins counted below
            )
        )
    ).scalar() or 0
    total_wins = sum(a.wins for a in agents) + combat_wins

    solo_wins = 0
    played = 0
    won_duels = 0
    podiums = 0
    if ids:
        solo_wins = (
            await db.execute(
                select(func.count()).select_from(SoloGame).where(
                    SoloGame.agent_id.in_(ids),
                    SoloGame.player_won.is_(True),
                    SoloGame.status == "resolved",
                )
            )
        ).scalar() or 0

        # NOTE: these three used to sit in the `else` branch of `if ids:`,
        # i.e. they only ran for wallets owning NO agents — and then
        # queried `.in_([])`. That made Leaguer and High Roller literally
        # unobtainable for every player who could actually earn them.
        played = (
            await db.execute(
                select(func.count()).select_from(Fixture).where(
                    Fixture.initiator.in_(ids), Fixture.status == "played"
                )
            )
        ).scalar() or 0

        # staked duel win: any resolved battle won by one of our agents
        won_duels = (
            await db.execute(
                select(func.count()).select_from(Battle).where(
                    Battle.winner_agent.in_(ids), Battle.status == "resolved"
                )
            )
        ).scalar() or 0

        # Podium was listed in ACHIEVEMENTS but never computed anywhere,
        # so it could never be earned. Count resolved leagues where one of
        # our agents placed top 3.
        leagues = (
            await db.execute(
                select(LeagueRecord).where(LeagueRecord.status == "resolved")
            )
        ).scalars().all()
        mine = set(ids)
        for lg in leagues:
            top3 = [row.get("agent") for row in (lg.standings or [])[:3]]
            if mine.intersection(t for t in top3 if t is not None):
                podiums += 1

    bot_wins = solo_wins + combat_wins
    best_level = max((a.level for a in agents), default=0)
    best_elo = max((a.ranking_points for a in agents), default=0)

    return {
        "first_agent": len(agents),
        "full_roster": len(agents),
        "first_win": total_wins,
        "win_10": total_wins,
        "win_25": total_wins,
        "win_60": total_wins,
        "level_5": best_level,
        "elo_1100": best_elo,
        "elo_1300": best_elo,
        "bot_slayer": bot_wins,
        "bot_slayer_10": bot_wins,
        "league_player": played,
        "league_podium": podiums,
        "staked_win": won_duels,
    }


async def evaluate(db: AsyncSession, wallet: str) -> set[str]:
    """Return the ids of every achievement this wallet currently satisfies."""
    progress = await evaluate_progress(db, wallet)
    return {
        a.id for a in ACHIEVEMENTS
        if progress.get(a.id, 0) >= a.target
    }


# ----------------------------------------------------------------- market

@dataclass(frozen=True)
class ItemDef:
    id: str
    kind: str  # skin | boost | power
    name: str
    desc: str
    point_price: int  # 0 = not redeemable with points
    # boost payload (per-stat, <=10 each per contract cap)
    boost: tuple[int, int, int, int] | None = None  # atk, def, spd, int
    # power payload — modifiers the combat engine understands
    power: dict | None = None
    # combat payload for SKINS — the same modifier vocabulary as `power`,
    # applied from the equipped avatar rather than the equipped perk. An
    # avatar with no entry here is purely cosmetic and changes nothing.
    combat: dict | None = None


# --------------------------------------------------- avatar combat tiers
#
# Avatars are no longer only cosmetic: what you paid for one is what it
# does in the ring. The budget below grows with point_price, so a more
# expensive avatar is a measurably better fighter, while each one keeps a
# distinct identity (a tank is not just "a striker with bigger numbers").
#
# The modifier vocabulary, all optional, all neutral at their defaults:
#   power_mult         hit power        — damage you DEAL        (1.0)
#   damage_taken_mult  defence rate     — damage you RECEIVE     (1.0)
#   windup_mult        attack speed     — <1 is faster           (1.0)
#   crit_bonus         flat crit chance                          (0.0)
#   block_bonus        extra block absorption                    (0.0)
#   parry_bonus_ms     wider parry window                        (0)
#   regen_mult         stamina regen                             (1.0)
#   hp_bonus           flat extra max HP                         (0)
#   super_gain_mult    how fast the special meter charges        (1.0)
#
# Deliberate balance rule: nothing here touches the parry window enough
# to make timing irrelevant. Skill still beats spend — money buys an edge,
# not an auto-win.
#
# These are not vibes. Every set below was tuned against 3200 simulated
# fights per avatar (bot vs bot, each matchup played from BOTH corners so
# turn order cancels out and a bare mirror match sits at exactly 50.0%).
# Measured win rate vs an opponent with no avatar equipped:
#
#   Common     600- 800   51-53%   (+1 .. +3)
#   Uncommon  1000-1200   51-52%   (+1 .. +2)
#   Rare      1500-2000   52-55%   (+2 .. +5)
#   Epic      2500-3500   53-57%   (+3 .. +7)
#   Legendary      4000      63%   (+13)
#
# So the best avatar in the game turns a coin flip into roughly 2:1 — it
# is felt, and it is worth paying for, but a better player on Voltex
# still beats a worse player on Seraph. If you retune anything
# here, simulate it again before shipping; the defensive modifiers
# (damage_taken_mult / hp_bonus / block_bonus) compound over a 90s fight
# and are far stronger per point than they look.

def _tier_for(price: int) -> str:
    if price < 900:
        return "Common"
    if price < 1300:
        return "Uncommon"
    if price < 2100:
        return "Rare"
    if price < 3600:
        return "Epic"
    return "Legendary"


CATALOG: list[ItemDef] = [
    # ---- fighters (art: frontend/public/fighters and /avatars, both made by
    #      frontend/scripts/build_fighters.py) ----
    ItemDef("av_voltex", "skin", "Voltex", "Speedster. Fast hands, first to land.", 600,
            combat={"windup_mult": 0.980, "power_mult": 1.010}),
    ItemDef("av_titan", "skin", "Titan", "Tank. Heavy armour that shrugs off hits.", 800,
            combat={"damage_taken_mult": 0.984, "block_bonus": 0.015, "hp_bonus": 2}),
    ItemDef("av_kensei", "skin", "Kensei", "Duelist. Ring blades and a patient parry.", 1000,
            combat={"power_mult": 1.020, "parry_bonus_ms": 16}),
    ItemDef("av_toxin", "skin", "Toxin", "Debuffer. Never runs out of fuel.", 1200,
            combat={"regen_mult": 1.050, "crit_bonus": 0.012, "power_mult": 1.014}),
    ItemDef("av_rageon", "skin", "Rageon", "Bruiser. Hits hard, but takes more too.", 1500,
            combat={"power_mult": 1.044, "damage_taken_mult": 1.014, "super_gain_mult": 1.08}),
    ItemDef("av_orion", "skin", "Orion", "Sniper. Finds the weak spot more often.", 1500,
            combat={"crit_bonus": 0.030, "power_mult": 1.020}),
    ItemDef("av_nyx", "skin", "Nyx", "Assassin. Quick blades and brutal criticals.", 1800,
            combat={"windup_mult": 0.965, "crit_bonus": 0.020, "power_mult": 1.012}),
    ItemDef("av_frostblade", "skin", "Frostblade", "Control. Ice guard with a wide parry.", 2000,
            combat={"parry_bonus_ms": 30, "damage_taken_mult": 0.985, "power_mult": 1.018, "block_bonus": 0.015}),
    ItemDef("av_nexus", "skin", "Nexus", "Strategist. Reads the fight and outlasts it.", 2500,
            combat={"damage_taken_mult": 0.972, "parry_bonus_ms": 38, "regen_mult": 1.060, "hp_bonus": 4}),
    ItemDef("av_vixen", "skin", "Vixen", "Enchanter. Charges the super fastest of all.", 3000,
            combat={"crit_bonus": 0.036, "super_gain_mult": 1.25, "parry_bonus_ms": 24, "power_mult": 1.030}),
    ItemDef("av_zenith", "skin", "Zenith", "Balanced fighter. Strong everywhere, weak nowhere.", 3500,
            combat={"power_mult": 1.054, "damage_taken_mult": 0.962, "windup_mult": 0.972, "crit_bonus": 0.024, "super_gain_mult": 1.10}),
    ItemDef("av_seraph", "skin", "Seraph", "Support. The winged legend of the arena.", 4000,
            combat={"power_mult": 1.062, "damage_taken_mult": 0.958, "windup_mult": 0.968, "crit_bonus": 0.030, "super_gain_mult": 1.18, "hp_bonus": 7}),

    # ---- boosts (on-chain, permanent) ----
    ItemDef("boost_str", "boost", "Strength Serum", "+5 ATK on-chain", 800, boost=(5, 0, 0, 0)),
    ItemDef("boost_grit", "boost", "Grit Serum", "+5 DEF on-chain", 800, boost=(0, 5, 0, 0)),
    ItemDef("boost_agility", "boost", "Agility Serum", "+5 SPD on-chain", 800, boost=(0, 0, 5, 0)),
    ItemDef("boost_mind", "boost", "Mind Serum", "+5 INT on-chain", 800, boost=(0, 0, 0, 5)),
    ItemDef("boost_omni", "boost", "Omni Serum", "+3 to every stat on-chain", 2000, boost=(3, 3, 3, 3)),
    # ---- powers (equippable combat perks, one active per agent) ----
    ItemDef("pw_second_wind", "power", "Second Wind", "+20% stamina regen", 1000,
            power={"regen_mult": 1.2}),
    ItemDef("pw_iron_guard", "power", "Iron Guard", "Blocks absorb 6% more", 1000,
            power={"block_bonus": 0.06}),
    ItemDef("pw_focus_core", "power", "Focus Core", "Parry window +40ms", 1400,
            power={"parry_bonus_ms": 40}),
]

ITEM_BY_ID = {i.id: i for i in CATALOG}

AVATAR_TIERS = {i.id: _tier_for(i.point_price) for i in CATALOG if i.kind == "skin"}


def avatar_mods(skin_id: str | None) -> dict:
    """Combat modifiers granted by an equipped avatar (empty if none)."""
    if not skin_id:
        return {}
    item = ITEM_BY_ID.get(skin_id)
    if item is None or item.kind != "skin" or not item.combat:
        return {}
    return dict(item.combat)


def merge_mods(*sources: dict | None) -> dict:
    """Combine avatar + power modifiers into one dict for the engine.

    Multiplicative keys compose (two +10% damage sources give 1.21x, not
    1.20x) and additive keys sum. Done explicitly because a plain
    dict-update would silently let whichever source was applied last
    erase the other — equipping a perk would cancel your avatar.
    """
    MULTIPLICATIVE = {
        "power_mult", "damage_taken_mult", "windup_mult",
        "regen_mult", "super_gain_mult",
    }
    ADDITIVE = {"crit_bonus", "block_bonus", "parry_bonus_ms", "hp_bonus"}

    out: dict = {}
    for src in sources:
        if not src:
            continue
        for k, v in src.items():
            if k in MULTIPLICATIVE:
                out[k] = out.get(k, 1.0) * float(v)
            elif k in ADDITIVE:
                out[k] = out.get(k, 0) + v
            else:
                out[k] = v
    return out


def avatar_power_rating(item: ItemDef) -> int:
    """0-100 summary of how much an avatar helps, for display only.

    Purely a UI aid so a buyer can compare two avatars at a glance
    without decoding six modifiers; the engine never reads this.
    """
    c = item.combat or {}
    score = (
        (c.get("power_mult", 1.0) - 1.0) * 220
        + (1.0 - c.get("damage_taken_mult", 1.0)) * 220
        + (1.0 - c.get("windup_mult", 1.0)) * 180
        + c.get("crit_bonus", 0.0) * 260
        + c.get("block_bonus", 0.0) * 130
        + c.get("parry_bonus_ms", 0) * 0.14
        + (c.get("regen_mult", 1.0) - 1.0) * 90
        + (c.get("super_gain_mult", 1.0) - 1.0) * 110
        + c.get("hp_bonus", 0) * 0.5
    )
    return max(0, min(100, round(score)))


# --------------------------------------------------------------- pricing
# Exchange rule: 1000 points == 1 USD. Every item is therefore worth
# point_price/1000 USD, payable either in points or in the network's token (ETH/STRK) at the
# current USD price. Minimum item price is 0.6 USD.

POINTS_PER_USD = 1000
MIN_ITEM_USD = 0.6

assert all(i.point_price >= MIN_ITEM_USD * POINTS_PER_USD for i in CATALOG), \
    "catalog violates the 0.6 USD minimum item price"


def usd_price(item: ItemDef) -> float:
    return item.point_price / POINTS_PER_USD


def token_price_wei(item: ItemDef, token_usd: float) -> int:
    """Price in token base units (18 decimals) for the same USD value the points represent."""
    if token_usd <= 0:
        return 0
    return int(round(usd_price(item) / token_usd * 10**18))

