"""Run with py -3.13 -m scripts.toir_floor50. Uses synthetic profiles, no DB."""

import random
from statistics import mean

from pve.combat.builders import build_boss_battle
from pve.combat.engine import run_auto_battle
from pve.data import get_game_data
from pve.items import generate_item
from pve.spirit import bonuses
from pve.stats import (
    CharacterStats,
    aggregate_character_stats,
    build_expected_player_stats,
)
from utils.story_pet_data import compute_pet_effects

SIM_V22_BUILDS: list[tuple[str, str, str | None]] = [
    ("kiem_tu", "truong_kiem", "duong_kiem_ho_lo"),
    ("kiem_tu", "trong_kiem", None),
    ("vo_phu", "quyen_sao", "duong_kiem_ho_lo"),
    ("vo_phu", "song_chuy", None),
    ("phu_luc", "phu_but", "phap_an"),
    ("phu_luc", "phat_tran", "ho_thuan"),
    ("nho_gia", "gioi_xich", "nhiep_hon_linh"),
    ("nho_gia", "co_cam", None),
    ("binh_gia", "truong_thuong", None),
    ("binh_gia", "dai_dao", "ho_thuan"),
    ("mac_gia", "co_quan_no", "khoi_loi_ti"),
    ("mac_gia", "thiet_phi_trao", "bat_quai_kinh"),
]


def floor50_profile(school: str, weapon: str, offhand: str | None) -> CharacterStats:
    """V22 gear and three level-40 companions for the TOIR arrival benchmark."""
    stats = build_expected_player_stats(50, school, weapon, offhand)
    for pid in ("warden", "yuumi", "ghidorah"):
        effects = compute_pet_effects(
            {"pet_id": pid, "level": 40, "ascension_stage": 1}
        )
        stats.hp += round(effects.get("hp", 0) * 1.2)
        stats.atk += round(effects.get("atk", 0) * 1.2)
        stats.def_ += round(effects.get("def", 0))
    return stats


def simulate(trials: int = 300, hp: int | None = None) -> None:
    all_turns = []
    for school, weapon, offhand in SIM_V22_BUILDS:
        stats = floor50_profile(school, weapon, offhand)
        turns = []
        for i in range(trials):
            state = build_boss_battle(stats, 50)
            if hp is not None:
                state.enemy.max_hp = state.enemy.cur_hp = hp
            run_auto_battle(state, random.Random(20270101 + i))
            if state.status == "won":
                turns.append(state.player_turn)
        print(
            f"| {school} | {weapon} | {offhand or '-'} | {len(turns) / trials:.1%} | {mean(turns) if turns else 0:.2f} |"
        )
        all_turns.extend(turns)
    print(
        f"| Total | | | {len(all_turns) / (trials * len(SIM_V22_BUILDS)):.1%} | {mean(all_turns) if all_turns else 0:.2f} |"
    )


def power_shares(school: str = "kiem_tu") -> tuple[float, float, float]:
    """Mean marginal CP of training, equipment and companions for 50 fixed loadouts."""
    training = bonuses(
        {"hp_lv": 50, "atk_lv": 50, "def_lv": 50, "spd_lv": 50, "daily_train_pts": 60}
    )
    pet = compute_pet_effects(
        {"pet_id": "perpetual_matrix", "level": 100, "ascension_stage": 4}, 65
    )
    party = {k: 3 * v for k, v in pet.items() if k in ("hp", "atk", "def", "spd")}
    base = aggregate_character_stats(
        50, school, [], training_bonus=training
    ).combat_power
    base_pct = []
    pet_pct = []
    for i in range(50):
        rng = random.Random(i)
        gear = [
            {**generate_item(50, "do", rng, slot=slot), "enhance": 15}
            for slot in get_game_data().slots
        ]
        before = aggregate_character_stats(
            50, school, gear, training_bonus=training
        ).combat_power
        after = aggregate_character_stats(
            50, school, gear, training_bonus=training, companion_bonus=party
        ).combat_power
        base_pct.append(100 * base / after)
        pet_pct.append(100 * (after - before) / after)
    return mean(base_pct), 100 - mean(base_pct) - mean(pet_pct), mean(pet_pct)


def power_report() -> None:
    """Use identical gear seeds and the same party across all schools."""
    for school in dict.fromkeys(row[0] for row in SIM_V22_BUILDS):
        base, gear, party = power_shares(school)
        print(f"| {school} | {base:.2f}% | {gear:.2f}% | {party:.2f}% |")


if __name__ == "__main__":
    simulate()
