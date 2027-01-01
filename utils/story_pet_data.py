"""Fixed Companion species, rarity metadata, gacha rates, growth and resource costs."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

PET_DEFS: dict[str, dict[str, Any]] = json.loads(
    (Path(__file__).resolve().parents[1] / "game_data/companions.json").read_text(
        encoding="utf8"
    )
)
TIERS: tuple[str, ...] = ("common", "rare", "epic", "legendary", "mythic")
ESSENCE: tuple[int, ...] = (15, 25, 40, 70, 120)
SALVAGE: tuple[int, ...] = (5, 12, 30, 100, 350)

PET_TIER_META: dict[str, dict[str, Any]] = {
    "common": {
        "name": "Common",
        "tag": "[Common]",
        "color_name": "Common",
        "stars": "★",
        "order": 1,
        "default_rate": 58.9,
        "color": 0x22C55E,
        "rgb": (34, 197, 94),
        "glow_rgb": (74, 222, 128),
        "dark_rgb": (10, 36, 20),
    },
    "rare": {
        "name": "Rare",
        "tag": "[Rare]",
        "color_name": "Rare",
        "stars": "★★",
        "order": 2,
        "default_rate": 30.0,
        "color": 0x3B82F6,
        "rgb": (59, 130, 246),
        "glow_rgb": (96, 165, 250),
        "dark_rgb": (12, 24, 52),
    },
    "epic": {
        "name": "Epic",
        "tag": "[Epic]",
        "color_name": "Epic",
        "stars": "★★★",
        "order": 3,
        "default_rate": 10.0,
        "color": 0xA855F7,
        "rgb": (168, 85, 247),
        "glow_rgb": (192, 132, 252),
        "dark_rgb": (34, 14, 56),
    },
    "legendary": {
        "name": "Legendary",
        "tag": "[Legendary]",
        "color_name": "Legendary",
        "stars": "★★★★",
        "order": 4,
        "default_rate": 1.0,
        "color": 0xF59E0B,
        "rgb": (250, 204, 21),
        "glow_rgb": (253, 224, 71),
        "dark_rgb": (54, 36, 8),
    },
    "mythic": {
        "name": "Mythic",
        "tag": "[Mythic]",
        "color_name": "Mythic",
        "stars": "★★★★★",
        "order": 5,
        "default_rate": 0.1,
        "color": 0xEF4444,
        "rgb": (239, 68, 68),
        "glow_rgb": (252, 165, 165),
        "dark_rgb": (58, 12, 16),
    },
}

PET_IDS_BY_TIER: dict[str, tuple[str, ...]] = {
    tier: tuple(pid for pid, meta in PET_DEFS.items() if meta["tier"] == tier)
    for tier in TIERS
}
MYTHIC_PET_IDS: frozenset[str] = frozenset(PET_IDS_BY_TIER["mythic"])

PET_STAT_LABELS: dict[str, tuple[str, bool]] = {
    "work_cd_reduce_pct": ("Giảm CD /work", True),
    "pet_work_pct": ("Thưởng /work", True),
    "companion_exp_pct": ("EXP Companion", True),
    "exp_pct": ("Tu Vi", True),
    "linh_tran_pct": ("Linh Trần", True),
    "huyen_thiet_pct": ("Huyền Thiết", True),
    "linh_van_thach_pct": ("Linh Văn Thạch", True),
    "hp": ("HP", False),
    "hp_pct": ("HP", True),
    "atk": ("ATK", False),
    "atk_pct": ("ATK", True),
    "def": ("DEF", False),
    "def_pct": ("DEF", True),
    "spd": ("SPD", False),
    "crit": ("TLBK", True),
    "cdmg": ("STBK", True),
    "boss_dmg": ("ST Boss", True),
    "skill_dmg_pct": ("ST Kỹ Năng", True),
}

MYTHIC_UNIQUE_DESCRIPTIONS: dict[str, str] = {
    "indescribable_distance": (
        "Mỗi đòn chí mạng trong PvE tăng +1.5% TLBK và +3% STBK (tối đa 12 tầng)."
    ),
    "acid": (
        "Khi đang trang bị, mỗi lượt quay thứ 10 nhân ×5 tỉ lệ Legendary & Mythic "
        "(tôn trọng trần cứng 5% / 1%)."
    ),
    "final_dragon_apocalypse": (
        "Lần dùng đầu tiên của mỗi kỹ năng trong trận chắc chắn chí mạng và nhận thêm STBK = 2 × TLBK."
    ),
    "divine_skull_indulgence": (
        "Kết liễu ngay mục tiêu còn dưới 5% HP tối đa (không áp dụng lên Hung Thú)."
    ),
    "perpetual_matrix": (
        "Lần đầu tiên tử trận trong PvE sẽ hồi sinh ngay với 1 HP (tối đa 1 lần/trận)."
    ),
}


def format_stat_entry(key: str, value: float) -> str:
    label, is_pct = PET_STAT_LABELS.get(key, (key, False))
    if is_pct:
        val_txt = (
            f"{value:.1f}%" if abs(value - round(value)) >= 0.05 else f"{round(value)}%"
        )
        return f"{label} +{val_txt}"
    val_txt = (
        f"{value:.1f}" if abs(value - round(value)) >= 0.05 else f"{round(value):,}"
    )
    return f"{label} +{val_txt}"


def costs(tier: str, stage: int) -> tuple[int, int]:
    idx = TIERS.index(tier)
    return ESSENCE[idx] * (1, 2, 3, 5)[stage], (
        (0,) * 5,
        (0,) * 5,
        (1, 1, 2, 2, 3),
        (2, 2, 3, 4, 5),
    )[stage][idx]


def salvage_value(tier: str, ascension_stage: int = 0) -> int:
    """Compute Tinh Hoa Linh Thú gained when dismantling a companion instance."""
    idx = TIERS.index(tier)
    return SALVAGE[idx] + sum(costs(tier, i)[0] for i in range(ascension_stage)) // 2


def grow(level: int, exp: int, stage: int) -> tuple[int, int]:
    while level < (stage + 1) * 20:
        required = round(40 + 4.2 * level)
        if exp < required:
            break
        exp -= required
        level += 1
    return level, exp if level < 100 else 0


def compute_pet_effects(pet: dict[str, Any], bonus: float = 0) -> dict[str, float]:
    scale = (
        1 + (pet["level"] - 1) * 0.01 + pet["ascension_stage"] * 0.0025 + bonus / 100
    )
    return {k: v * scale for k, v in PET_DEFS[pet["pet_id"]]["stats"].items()}


def compute_roll_cost(
    count: int,
    *,
    unbroken_vow_tier: int = 0,
    oldest_dream_pct: float = 0.0,
    pet_cfg: dict[str, Any] | None = None,
) -> tuple[int, int, int]:
    """Return (final_cost, base_cost, total_discount) for a x1 or x10 companion roll."""
    cfg = pet_cfg or {}
    c1 = max(0, int(cfg.get("roll_1_cost", 1500)))
    c10 = max(0, int(cfg.get("roll_10_cost", 15000)))
    base_cost = c10 if count == 10 else c1 * count

    base_disc_per_roll = (
        500 if unbroken_vow_tier >= 4 else (150 if unbroken_vow_tier >= 2 else 0)
    )
    od_scale = 1.0 + max(0.0, float(oldest_dream_pct)) / 100.0
    disc_per_roll = (
        round(base_disc_per_roll * od_scale) if base_disc_per_roll > 0 else 0
    )
    total_discount = min(base_cost, disc_per_roll * count)
    return max(0, base_cost - total_discount), base_cost, total_discount


def compute_effective_roll_rates(
    *,
    pet_cfg: dict[str, Any] | None = None,
    error_pct: float = 0.0,
    rally_banner_active: bool = False,
    oldest_dream_pct: float = 0.0,
    acid_active: bool = False,
) -> dict[str, float]:
    """Compute effective gacha tier percentages honoring hard caps (Leg <= 5%, Mythic <= 1%).

    Extra probability added to Epic/Legendary/Mythic is deducted from Common first, then Rare.
    """
    cfg = pet_cfg or {}
    base_common = max(0.0, float(cfg.get("rate_common", 58.9)))
    base_rare = max(0.0, float(cfg.get("rate_rare", 30.0)))
    base_epic = max(0.0, float(cfg.get("rate_epic", 10.0)))
    base_leg = max(0.0, float(cfg.get("rate_legendary", 1.0)))
    base_mythic = max(0.0, float(cfg.get("rate_mythic", 0.1)))

    max_leg = max(0.0, float(cfg.get("max_legendary_rate", 5.0)))
    max_mythic = max(0.0, float(cfg.get("max_mythic_rate", 1.0)))
    acid_mult = max(1.0, float(cfg.get("acid_multiplier", 5.0))) if acid_active else 1.0

    err_mult = 1.0 + max(0.0, float(error_pct)) / 100.0
    od_scale = 1.0 + max(0.0, float(oldest_dream_pct)) / 100.0
    rally_mult = 1.0 + 0.5 * od_scale if rally_banner_active else 1.0

    eff_epic = min(100.0, base_epic * err_mult)
    eff_leg = min(max_leg, base_leg * err_mult * rally_mult * acid_mult)
    eff_mythic = min(max_mythic, base_mythic * err_mult * rally_mult * acid_mult)

    delta_high = (
        (eff_epic - base_epic) + (eff_leg - base_leg) + (eff_mythic - base_mythic)
    )
    eff_common = base_common
    eff_rare = base_rare
    if delta_high > 0:
        from_common = min(eff_common, delta_high)
        eff_common -= from_common
        rem = delta_high - from_common
        if rem > 0:
            eff_rare = max(0.0, eff_rare - rem)

    # Normalize safely to 100.0% while keeping capped tiers intact
    total = eff_common + eff_rare + eff_epic + eff_leg + eff_mythic
    if total <= 0:
        return {
            "common": 58.9,
            "rare": 30.0,
            "epic": 10.0,
            "legendary": 1.0,
            "mythic": 0.1,
        }
    if abs(total - 100.0) > 1e-6:
        overflow = total - 100.0
        if overflow > 0:
            take = min(eff_epic, overflow)
            eff_epic -= take
            overflow -= take
            if overflow > 0:
                eff_leg = max(0.0, eff_leg - overflow)
        else:
            eff_common += -overflow

    return {
        "common": round(eff_common, 4),
        "rare": round(eff_rare, 4),
        "epic": round(eff_epic, 4),
        "legendary": round(eff_leg, 4),
        "mythic": round(eff_mythic, 4),
    }
