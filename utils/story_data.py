"""Pure data definitions and modifier math for the ORV Story System (/story).

Pure Python module with no bot/UI framework imports and no hardcoded threshold/buff
constants: all numeric tuning values are dynamically resolved from `config.STORY_CONFIG`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import config


STORY_TIERS: dict[int, dict[str, Any]] = {
    1: {
        "tier": 1,
        "code": "historical",
        "label": "Lịch Sử",
        "tag": "[Lịch Sử]",
        "color": 0x3B82F6,
        "score": 1,
    },
    2: {
        "tier": 2,
        "code": "legendary",
        "label": "Huyền Thoại",
        "tag": "[Huyền Thoại]",
        "color": 0xA855F7,
        "score": 3,
    },
    3: {
        "tier": 3,
        "code": "semi_myth",
        "label": "Bán Thần Thoại",
        "tag": "[Bán Thần Thoại]",
        "color": 0xF97316,
        "score": 6,
    },
    4: {
        "tier": 4,
        "code": "myth",
        "label": "Thần Thoại",
        "tag": "[Thần Thoại]",
        "color": 0xEF4444,
        "score": 10,
    },
}

STORY_ORDER: tuple[str, ...] = (
    "sages_eye",
    "industrial_revolution",
    "absolute_strength",
    "mystic_punch",
    "lie_eater",
)

LIE_EATER_ELIGIBLE_GAMES: frozenset[str] = frozenset(
    {
        "coinflip",
        "dice",
        "taixiu_pve",
        "blackjack",
    }
)


@dataclass(frozen=True)
class StoryDef:
    id: str
    name: str
    available_tiers: tuple[int, ...]
    category: str
    hidden_hint: str
    lore: str
    effect_summary: str


STORY_DEFS: dict[str, StoryDef] = {
    "sages_eye": StoryDef(
        id="sages_eye",
        name="Con Ngươi Của Hiền Giả",
        available_tiers=(1, 2, 3, 4),
        category="casino",
        hidden_hint="Dõi mắt xuyên qua bãi mìn tử thần, mở trọn mọi ô an toàn mà không sai một bước.",
        lore="Ánh nhìn thấu suốt mọi cạm bẫy ẩn giấu trên bàn cờ sinh tử.",
        effect_summary="Tăng thêm lợi nhuận ròng khi thắng Casino PvE (có trần mỗi ván và trần ngày).",
    ),
    "industrial_revolution": StoryDef(
        id="industrial_revolution",
        name="Cách Mạng Công Nghiệp",
        available_tiers=(1, 2, 3, 4),
        category="work",
        hidden_hint="Gồng mình lao động không ngừng nghỉ suốt một ngày dài trong guồng quay công xưởng.",
        lore="Ý chí kiến tạo bền bỉ biến sức lao động thành nguồn lực vô tận.",
        effect_summary="Nhân thêm phần thưởng độc lập mỗi lần hoàn thành /work.",
    ),
    "absolute_strength": StoryDef(
        id="absolute_strength",
        name="Thực Lực Tối Thượng",
        available_tiers=(2, 4),
        category="casino",
        hidden_hint="Áp đảo nhà cái bằng những ván bài hoàn mỹ ngay từ lượt chia đầu tiên liên tiếp.",
        lore="Sức mạnh tuyệt đối nghiền nát vận rủi trên chiếu bạc.",
        effect_summary="Hoàn trả vĩnh viễn một phần tiền thua Casino PvE (có trần mỗi ván và trần ngày).",
    ),
    "mystic_punch": StoryDef(
        id="mystic_punch",
        name="Cú Đấm Thần Bí",
        available_tiers=(1, 2, 3, 4),
        category="work",
        hidden_hint="Liên tiếp tung ra những ca làm việc đạt thu nhập đỉnh cao không đứt quãng.",
        lore="Nhịp điệu xuất quyền chuẩn xác giúp rút ngắn thời gian hồi phục giữa các ca làm.",
        effect_summary="Giảm thẳng thời gian hồi lệnh /work (tính trước Khí Vận, có sàn hồi lệnh tối thiểu).",
    ),
    "lie_eater": StoryDef(
        id="lie_eater",
        name="Lie Eater",
        available_tiers=(1, 2, 3, 4),
        category="casino",
        hidden_hint="Duy trì tỉ lệ thắng áp đảo xuyên suốt một chuỗi dài các ván bài đối đầu nhà cái.",
        lore="Kẻ nuốt chửng dối trá bẻ cong cả kết cục thua cuộc trên bàn cược.",
        effect_summary="Có xác suất vô hiệu hóa khoản lỗ khi thua Casino PvE (có trần mỗi ván và trần ngày).",
    ),
}

_THRESHOLD_KEY_PREFIX: dict[str, str] = {
    "sages_eye": "mines_k",
    "industrial_revolution": "work_daily",
    "absolute_strength": "bj_nbj_streak",
    "mystic_punch": "work_high_roll_streak",
    "lie_eater": "lie_eater_wr",
}


def _cfg_int(cfg: dict[str, Any] | None, key: str) -> int:
    """Resolve a STORY_CONFIG integer dynamically without hardcoded Story constants."""
    if cfg and key in cfg and cfg[key] is not None:
        return int(cfg[key])
    runtime_cfg = config.get_setting("STORY_CONFIG", None)
    if isinstance(runtime_cfg, dict) and key in runtime_cfg and runtime_cfg[key] is not None:
        return int(runtime_cfg[key])
    return int(config.DEFAULT_SETTINGS["STORY_CONFIG"][key])


def get_story_def(story_id: str) -> StoryDef | None:
    return STORY_DEFS.get(str(story_id))


def get_tier_info(tier: int) -> dict[str, Any] | None:
    info = STORY_TIERS.get(int(tier))
    return dict(info) if info is not None else None


def resolve_story_tier(story_id: str, value: int | float, cfg: dict[str, Any] | None = None) -> int:
    """Resolve the highest unlocked Story tier (0 if none met) for a metric value."""
    sid = str(story_id)
    sdef = STORY_DEFS.get(sid)
    prefix = _THRESHOLD_KEY_PREFIX.get(sid)
    if sdef is None or prefix is None:
        return 0
    num_val = float(value)
    for tier in sorted(sdef.available_tiers, reverse=True):
        threshold = float(_cfg_int(cfg, f"{prefix}_t{tier}"))
        if sid == "lie_eater":
            if num_val + 1e-9 >= threshold:
                return tier
        else:
            if num_val >= threshold:
                return tier
    return 0


def format_story_effect(story_id: str, tier: int, cfg: dict[str, Any] | None = None) -> str:
    """Format the human-readable active buff description for an unlocked Story tier."""
    sid = str(story_id)
    t = int(tier)
    sdef = STORY_DEFS.get(sid)
    if sdef is None or t not in sdef.available_tiers:
        return ""

    if sid == "sages_eye":
        pct = _cfg_int(cfg, f"pve_win_pct_t{t}")
        cap = _cfg_int(cfg, f"pve_win_cap_t{t}")
        return f"+{pct}% lợi nhuận ròng khi thắng Casino PvE (tối đa {cap:,}/ván)"
    if sid == "industrial_revolution":
        pct = _cfg_int(cfg, f"work_bonus_pct_t{t}")
        return f"+{pct}% thưởng /work (nhân độc lập)"
    if sid == "absolute_strength":
        pct = _cfg_int(cfg, f"bj_cashback_pct_t{t}")
        cap = _cfg_int(cfg, f"bj_cashback_cap_t{t}")
        return f"Hoàn {pct}% tiền thua Casino PvE (tối đa {cap:,}/ván)"
    if sid == "mystic_punch":
        mins = _cfg_int(cfg, f"work_cd_flat_min_t{t}")
        min_sec = _cfg_int(cfg, "work_cd_min_sec")
        floor_txt = f"{min_sec // 60} phút" if min_sec % 60 == 0 else f"{min_sec} giây"
        return f"Giảm {mins} phút hồi lệnh /work (tính trước Khí Vận, sàn {floor_txt})"
    if sid == "lie_eater":
        pct = _cfg_int(cfg, f"lie_eater_save_pct_t{t}")
        cap = _cfg_int(cfg, f"lie_eater_save_cap_t{t}")
        return f"{pct}% tỉ lệ vô hiệu hóa khoản lỗ khi thua Casino PvE (tối đa {cap:,}/ván)"
    return ""


def compute_story_modifiers(
    unlocked_tiers: dict[str, int],
    cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute aggregated Story modifiers from a user's unlocked {story_id: tier} map.

    Higher tiers strictly replace lower tiers within the same Story (never additive).
    """
    clean_tiers: dict[str, int] = {}
    if unlocked_tiers:
        for sid in STORY_ORDER:
            raw_t = unlocked_tiers.get(sid)
            if raw_t is None:
                continue
            t = int(raw_t)
            if t in STORY_DEFS[sid].available_tiers:
                clean_tiers[sid] = t

    unlocked_count = len(clean_tiers)
    highest_tier = max(clean_tiers.values(), default=0)
    highest_tier_label = str(STORY_TIERS[highest_tier]["label"]) if highest_tier in STORY_TIERS else ""
    total_score = sum(int(STORY_TIERS[t]["score"]) for t in clean_tiers.values())

    sages_t = clean_tiers.get("sages_eye", 0)
    pve_win_profit_pct = _cfg_int(cfg, f"pve_win_pct_t{sages_t}") if sages_t else 0
    pve_win_cap = _cfg_int(cfg, f"pve_win_cap_t{sages_t}") if sages_t else 0

    ind_t = clean_tiers.get("industrial_revolution", 0)
    work_reward_pct = _cfg_int(cfg, f"work_bonus_pct_t{ind_t}") if ind_t else 0

    abs_t = clean_tiers.get("absolute_strength", 0)
    pve_cashback_pct = _cfg_int(cfg, f"bj_cashback_pct_t{abs_t}") if abs_t else 0
    pve_cashback_cap = _cfg_int(cfg, f"bj_cashback_cap_t{abs_t}") if abs_t else 0

    punch_t = clean_tiers.get("mystic_punch", 0)
    work_cd_reduce_min = _cfg_int(cfg, f"work_cd_flat_min_t{punch_t}") if punch_t else 0
    work_cd_reduce_sec = work_cd_reduce_min * 60

    lie_t = clean_tiers.get("lie_eater", 0)
    pve_save_chance_pct = _cfg_int(cfg, f"lie_eater_save_pct_t{lie_t}") if lie_t else 0
    pve_save_cap = _cfg_int(cfg, f"lie_eater_save_cap_t{lie_t}") if lie_t else 0

    daily_casino_bonus_cap = _cfg_int(cfg, f"daily_casino_cap_t{highest_tier}") if highest_tier else 0

    return {
        "pve_win_profit_pct": pve_win_profit_pct,
        "pve_win_cap": pve_win_cap,
        "pve_cashback_pct": pve_cashback_pct,
        "pve_cashback_cap": pve_cashback_cap,
        "pve_save_chance_pct": pve_save_chance_pct,
        "pve_save_cap": pve_save_cap,
        "work_reward_pct": work_reward_pct,
        "work_cd_reduce_sec": work_cd_reduce_sec,
        "work_cd_reduce_min": work_cd_reduce_min,
        "daily_casino_bonus_cap": daily_casino_bonus_cap,
        "highest_tier": highest_tier,
        "highest_tier_label": highest_tier_label,
        "total_score": total_score,
        "unlocked_count": unlocked_count,
        "tiers": clean_tiers,
    }
