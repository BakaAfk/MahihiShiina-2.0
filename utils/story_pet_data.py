"""Static definitions & math for Companion Pets (/pet).

Pure Python module (zero `disnake` dependencies) used by `EconomyDB`,
economy/cultivation/pathway hooks, and automated unit tests.
"""

from __future__ import annotations

from dataclasses import dataclass
import random
from typing import Any


def _cfg_val(cfg: dict[str, Any] | None, key: str, default: Any) -> Any:
    if not cfg:
        return default
    raw = cfg.get(key)
    return default if raw is None else raw


# ==============================================================================
# COMPANION PET SYSTEM (HỆ THỐNG LINH THÚ ĐỒNG HÀNH — 20 LOÀI = 5 BẬC x 4 HỆ)
# ==============================================================================

PET_TIER_META: dict[str, dict[str, Any]] = {
    "common": {"name": "Phổ Thông", "tag": "[Phổ Thông]", "order": 1, "default_rate": 58.9, "dupe_essence": 5, "upg_mult": 1.0, "color": 0x94A3B8},
    "rare": {"name": "Hiếm", "tag": "[Hiếm]", "order": 2, "default_rate": 30.0, "dupe_essence": 12, "upg_mult": 1.4, "color": 0x38BDF8},
    "epic": {"name": "Sử Thi", "tag": "[Sử Thi]", "order": 3, "default_rate": 10.0, "dupe_essence": 30, "upg_mult": 2.0, "color": 0xA855F7},
    "legendary": {"name": "Huyền Thoại", "tag": "[Huyền Thoại]", "order": 4, "default_rate": 1.0, "dupe_essence": 100, "upg_mult": 3.2, "color": 0xF59E0B},
    "mythic": {"name": "Thần Thoại", "tag": "[Thần Thoại]", "order": 5, "default_rate": 0.1, "dupe_essence": 350, "upg_mult": 5.0, "color": 0xEF4444},
}

PET_ARCHETYPE_LABELS: dict[str, str] = {
    "work": "Hệ Phụ Việc (Lương /work & /daily)",
    "protector": "Hệ Hộ Pháp (Giữ Khiên & Thưởng /daily)",
    "guard": "Hệ Hộ Gia (Ngân hàng & Giảm mất /rob)",
    "mystic": "Hệ Linh Cảm (Tu Vi & Tiêu hóa Ma Dược)",
}

# Star bonus table: Lv.10 (+45%) + 5★ (+55%) = exact 2.00x base stats!
PET_STAR_BONUS: dict[int, float] = {
    1: 0.00,
    2: 0.12,
    3: 0.25,
    4: 0.39,
    5: 0.55,
}

# Passive EXP needed to reach next level automatically via /work & /daily
PET_EXP_PER_LEVEL: dict[int, int] = {
    1: 20,
    2: 30,
    3: 45,
    4: 65,
    5: 90,
    6: 120,
    7: 155,
    8: 195,
    9: 240,
}


@dataclass(frozen=True)
class PetDef:
    id: str
    name: str
    tier: str       # "common" | "rare" | "epic" | "legendary" | "mythic"
    archetype: str  # "work" | "protector" | "guard" | "mystic"
    base_val: float
    sec_val: int    # Secondary effect (% daily bonus for protector, rob defense for guard, extra digestion chance for mystic)
    lore: str


PET_DEFS: dict[str, PetDef] = {
    # --- COMMON (58.9%) ---
    "chuot_quan_net": PetDef("chuot_quan_net", "Chuột Xám Gầm Máy 14", "common", "work", 4.0, 0, "Chuyên nhặt tiền lẻ rơi dưới gầm bàn phím quán Dũng Gầy."),
    "qua_den_hem_nho": PetDef("qua_den_hem_nho", "Quạ Đen Đèn Dầu", "common", "protector", 6.0, 6, "Đậu trên vai cảnh báo sớm giúp bảo toàn Khiên và nhặt quà điểm danh."),
    "cho_co_giu_ngo": PetDef("cho_co_giu_ngo", "Chó Cỏ Trông Ngõ", "common", "guard", 6.0, 4, "Sủa vang mỗi khi có bóng kẻ trộm lảng vảng gần két sắt."),
    "buom_suong_trang": PetDef("buom_suong_trang", "Bướm Đêm Sương Trắng", "common", "mystic", 5.0, 5, "Phấn cánh lấp lánh giúp tâm trí tĩnh lặng khi tu luyện."),
    # --- RARE (30.0%) ---
    "meo_muop_thu_ngan": PetDef("meo_muop_thu_ngan", "Mèo Mướp Quầy Thu Ngân", "rare", "work", 8.0, 0, "Vẫy chân gọi khách chốt đơn đều đặn cho chủ nhân."),
    "soi_xam_hoi_nuoc": PetDef("soi_xam_hoi_nuoc", "Chó Săn Phố Hơi Nước", "rare", "protector", 10.0, 10, "Linh thú tuần đêm hộ giá Khiên bảo vệ và tiếp sức mỗi ngày."),
    "rua_dong_co": PetDef("rua_dong_co", "Rùa Đồng Khắc Chữ", "rare", "guard", 10.0, 7, "Mai đồng nặng trịch đè chặt nắp rương tài sản."),
    "hac_giay_linh_cam": PetDef("hac_giay_linh_cam", "Hạc Giấy Linh Cảm", "rare", "mystic", 9.0, 8, "Gấp từ trang nhật ký cổ dẫn lối linh tính tiêu hóa Ma Dược."),
    # --- EPIC / TÍM (10.0%) ---
    "tinh_linh_dong_xu": PetDef("tinh_linh_dong_xu", "Tinh Linh Đồng Xu Bạc", "epic", "work", 13.0, 0, "Mỗi bước chân đều ngân lên tiếng leng keng của vận may tài chính."),
    "linh_kenh_gac_dem": PetDef("linh_kenh_gac_dem", "Linh Khuyển Gác Đêm", "epic", "protector", 15.0, 15, "Trấn thủ quanh chủ nhân, giữ nguyên Khiên bảo vệ và ban lộc điểm danh."),
    "tuong_da_ho_phap": PetDef("tuong_da_ho_phap", "Thạch Sư Khế Ước", "epic", "guard", 14.0, 10, "Tượng sư tử đá sống dậy trấn giữ két ngân hàng của gia chủ."),
    "ho_diep_mong_canh": PetDef("ho_diep_mong_canh", "Hồ Điệp Mộng Cảnh", "epic", "mystic", 14.0, 12, "Đôi cánh dệt từ mộng cảnh giúp hấp thu Tu Vi và Ma Dược êm ái."),
    # --- LEGENDARY / CAM (1.0%) ---
    "dokkaebi_tui_vang": PetDef("dokkaebi_tui_vang", "Tiểu Dokkaebi Thương Nhân", "legendary", "work", 20.0, 0, "Quản lý Kênh Tinh Lưu thu nhỏ chuyên chiết khấu hoa hồng hậu hĩnh."),
    "hoa_tien_thu_orv": PetDef("hoa_tien_thu_orv", "Hoa Tiên Thú Shin Yoosung", "legendary", "protector", 20.0, 22, "Linh thú huyền thoại kết màn chắn bảo toàn Khiên và nâng thưởng mỗi ngày."),
    "khe_uoc_anh_tho_nu": PetDef("khe_uoc_anh_tho_nu", "Hắc Báo Bảo Kê Phố Ngầm", "legendary", "guard", 18.0, 13, "Ngay cả đạo chích lão luyện cũng phải chùn tay trước đôi mắt vàng rực."),
    "con_roi_suong_xam": PetDef("con_roi_suong_xam", "Linh Thể Trên Sương Xám", "legendary", "mystic", 19.0, 16, "Sinh vật từ cung điện cổ trên biển sương mù dẫn dắt linh hồn thăng hoa."),
    # --- MYTHIC / ĐỎ (0.1%) ---
    "bihyeong_tinh_luu": PetDef("bihyeong_tinh_luu", "Đại Dokkaebi Bihyeong", "mythic", "work", 28.0, 0, "Trực tiếp mở luồng tài trợ Kênh Tinh Lưu đổ cơn mưa Coin về ví bạn."),
    "hac_long_vuc_tham": PetDef("hac_long_vuc_tham", "Ấu Long Hắc Hỏa Vực Thẳm", "mythic", "protector", 26.0, 30, "Vảy rồng hắc hỏa hộ giá Khiên khó vỡ và nhân mạnh bổng lộc /daily!"),
    "than_thu_tran_kho": PetDef("than_thu_tran_kho", "Cự Thú Nuốt Chửng Hư Không", "mythic", "guard", 22.0, 16, "Giấu trọn kho bạc của bạn vào chiều không gian thứ tư bất khả xâm phạm."),
    "thien_su_thoi_gian": PetDef("thien_su_thoi_gian", "Quạ Một Mắt Kính Độc Nhãn", "mythic", "mystic", 24.0, 20, "Đeo chiếc kính một mắt pha lê ăn cắp thời gian giúp Tu Vi & Tiêu Hóa bứt tốc."),
}

PET_ORDER: tuple[str, ...] = tuple(PET_DEFS.keys())

PETS_BY_TIER: dict[str, tuple[str, ...]] = {
    tier: tuple(pid for pid, p in PET_DEFS.items() if p.tier == tier)
    for tier in PET_TIER_META
}


def get_pet_def(pet_id: str | None) -> PetDef | None:
    if not pet_id:
        return None
    return PET_DEFS.get(str(pet_id).strip().lower())


def compute_pet_multiplier(
    level: int,
    stars: int,
    *,
    story_boost_pct: int = 0,
    effect_scale_pct: int = 100,
) -> float:
    """At Lv.1 & 1★ -> 1.00x; at Lv.10 (+45%) & 5★ (+55%) -> exact 2.00x (before story_boost_pct)."""
    lv = max(1, min(10, int(level)))
    st = max(1, min(5, int(stars)))
    raw_mult = 1.0 + 0.05 * (lv - 1) + PET_STAR_BONUS[st]
    if story_boost_pct > 0:
        raw_mult *= 1.0 + max(0, int(story_boost_pct)) / 100.0
    scale = max(0.5, min(2.0, float(effect_scale_pct) / 100.0))
    return round(raw_mult * scale, 4)


def compute_pet_effects(
    pet_id: str | None,
    level: int = 1,
    stars: int = 1,
    *,
    story_boost_pct: int = 0,
    effect_scale_pct: int = 100,
) -> dict[str, Any]:
    pdef = get_pet_def(pet_id)
    out = {
        "work_pct": 0,
        "daily_pct": 0,
        "shield_keep_chance": 0.0,
        "bank_cap_pct": 0,
        "rob_loss_reduce_pct": 0,
        "exp_pct": 0,
        "extra_digestion_chance": 0.0,
    }
    if pdef is None:
        return out

    mult = compute_pet_multiplier(
        level,
        stars,
        story_boost_pct=story_boost_pct,
        effect_scale_pct=effect_scale_pct,
    )
    primary = pdef.base_val * mult
    if pdef.archetype == "work":
        out["work_pct"] = int(round(primary))
        out["daily_pct"] = int(round(primary * 0.75))
    elif pdef.archetype == "protector":
        out["shield_keep_chance"] = round(min(0.65, primary / 100.0), 3)
        out["daily_pct"] = int(round(pdef.sec_val * mult))
    elif pdef.archetype == "guard":
        out["bank_cap_pct"] = int(round(primary))
        out["rob_loss_reduce_pct"] = min(30, int(round(pdef.sec_val * mult)))
    elif pdef.archetype == "mystic":
        out["exp_pct"] = int(round(primary))
        out["extra_digestion_chance"] = round(min(0.45, (pdef.sec_val * mult) / 100.0), 3)
    return out


def compute_pet_upgrade_cost(tier: str, current_level: int, *, essence_base: int = 10, coin_base: int = 800) -> tuple[int, int]:
    """Return (essence_cost, coin_cost) to upgrade from `current_level` -> `current_level + 1`."""
    t_mult = float(PET_TIER_META.get(tier, PET_TIER_META["common"])["upg_mult"])
    lv = max(1, min(9, int(current_level)))
    ess = max(1, int(round(essence_base * t_mult * (0.7 + 0.3 * lv))))
    coins = max(0, int(round(coin_base * t_mult * lv)))
    return ess, coins


def roll_single_pet_tier(
    *,
    pity_epic: int,
    pity_legendary: int,
    pity_mythic: int,
    cfg: dict[str, Any],
    min_rare: bool = False,
    rng: random.Random | None = None,
) -> str:
    r = rng or random
    cap_m = max(1, int(_cfg_val(cfg, "pity_mythic", 400)))
    cap_l = max(1, int(_cfg_val(cfg, "pity_legendary", 80)))
    cap_e = max(1, int(_cfg_val(cfg, "pity_epic", 15)))

    if pity_mythic + 1 >= cap_m:
        return "mythic"
    if pity_legendary + 1 >= cap_l:
        return "legendary"
    if pity_epic + 1 >= cap_e:
        tiers = ("mythic", "legendary", "epic")
    elif min_rare:
        tiers = ("mythic", "legendary", "epic", "rare")
    else:
        tiers = ("mythic", "legendary", "epic", "rare", "common")

    weights = {
        "common": max(0.0, float(_cfg_val(cfg, "rate_common", 58.9))),
        "rare": max(0.0, float(_cfg_val(cfg, "rate_rare", 30.0))),
        "epic": max(0.0, float(_cfg_val(cfg, "rate_epic", 10.0))),
        "legendary": max(0.0, float(_cfg_val(cfg, "rate_legendary", 1.0))),
        "mythic": max(0.0, float(_cfg_val(cfg, "rate_mythic", 0.1))),
    }
    pool = [(t, weights[t]) for t in tiers if weights[t] > 0.0]
    total_w = sum(w for _, w in pool)
    if total_w <= 0.0:
        return tiers[-1]

    pick = r.random() * total_w
    acc = 0.0
    for t, w in pool:
        acc += w
        if pick < acc:
            return t
    return pool[-1][0]
