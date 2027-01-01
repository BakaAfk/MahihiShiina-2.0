"""Logic lõi của Tâm Ma Vực (Tầng 51 → ∞, Thiên Kiếp tuần, đa đợt chiến đấu, mùa & thưởng)."""

from __future__ import annotations

import hashlib
import random
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from pve.constants import ABYSS_AFFIX_IDS, RARITY_IDS, RARITY_INDEX, STAT_CAPS
from pve.data import get_game_data
from pve.loot import generate_dropped_item
from pve.progression import sc_hunt_base, tuvi_hunt_base

VN_TZ = timezone(timedelta(hours=7))

# Thứ tự xoay vòng 10 Yêu Vương tầng 5..50 cho các tầng Boss Tâm Ma Vực (55, 60, 65, ...)
ABYSS_BOSS_FLOOR_ROTATION: tuple[int, ...] = (5, 10, 15, 20, 25, 30, 35, 40, 45, 50)

# Chuẩn hóa hình mẫu chỉ số từng Boss gốc khi mang vào Tâm Ma Vực
_BOSS_ARCHETYPE_PROFILES: dict[int, dict[str, float]] = {
    5: {"hp": 0.92, "atk": 1.00, "def": 0.85, "spd": 1.05},  # Phong Lang Vương (nhanh)
    10: {
        "hp": 1.06,
        "atk": 0.94,
        "def": 1.00,
        "spd": 0.88,
    },  # Thụ Yêu Ngàn Năm (hồi máu)
    15: {"hp": 0.95, "atk": 1.02, "def": 0.92, "spd": 1.00},  # Địa Tinh Đầu Lĩnh (bom)
    20: {
        "hp": 0.96,
        "atk": 1.02,
        "def": 1.45,
        "spd": 0.82,
    },  # Cổ Thạch Khôi Lỗi (giáp dày)
    25: {
        "hp": 1.00,
        "atk": 0.96,
        "def": 0.98,
        "spd": 1.08,
    },  # Vạn Độc Chu Hậu (độc + chậm)
    30: {
        "hp": 1.08,
        "atk": 0.98,
        "def": 1.00,
        "spd": 0.94,
    },  # Tam Đầu Độc Giao (mọc đầu)
    35: {
        "hp": 1.00,
        "atk": 1.04,
        "def": 1.02,
        "spd": 1.03,
    },  # Dung Nham Tích Vương (bỏng + giáp)
    40: {
        "hp": 1.04,
        "atk": 1.02,
        "def": 1.02,
        "spd": 1.00,
    },  # Viêm Ma Vương (viêm thuẫn)
    45: {
        "hp": 0.96,
        "atk": 1.08,
        "def": 1.08,
        "spd": 0.98,
    },  # Băng Hồn Kiếm Khách (phản đòn)
    50: {
        "hp": 1.10,
        "atk": 1.05,
        "def": 1.08,
        "spd": 1.02,
    },  # Hàn Băng Long Vương (3 phase)
}


def get_abyss_season_id(now_ts: float | None = None) -> str:
    """Trả về mã mùa Tâm Ma Vực dạng `YYYY-MM` theo múi giờ Việt Nam (UTC+7)."""
    ts = int(now_ts if now_ts is not None else time.time())
    return datetime.fromtimestamp(ts, tz=VN_TZ).strftime("%Y-%m")


def get_abyss_iso_week(now_ts: float | None = None) -> str:
    """Trả về mã tuần ISO dạng `YYYY-Www` theo múi giờ Việt Nam (UTC+7)."""
    ts = int(now_ts if now_ts is not None else time.time())
    iso = datetime.fromtimestamp(ts, tz=VN_TZ).isocalendar()
    return f"{iso[0]}-W{iso[1]:02d}"


def is_abyss_unlocked(
    cleared_boss_floors: set[int] | list[int] | tuple[int, ...],
) -> bool:
    """Tâm Ma Vực mở khóa sau khi hạ gục Yêu Vương Tầng 50 (`50 in cleared_boss_floors`)."""
    req = int(get_game_data().abyss.get("unlock_cleared_floor", 50))
    return req in {int(x) for x in cleared_boss_floors}


def get_abyss_stamina_cost() -> int:
    """Chi phí Linh Lực mỗi lần khiêu chiến Tâm Ma Vực."""
    return int(get_game_data().abyss.get("stamina_cost", 15))


def affix_value(affix_id: str, field: str) -> float:
    return get_game_data().abyss["affixes"][affix_id][field]


def enemy_dot_damage(raw: int, affixes: list[str]) -> int:
    """Băng Tâm chỉ giảm tổng sát thương mỗi lượt, giữ nguyên các cộng dồn."""
    if raw > 0 and "bang_tam" in affixes:
        return max(1, round(raw * (1 - affix_value("bang_tam", "reduction") / 100)))
    return raw


def get_abyss_affix_info(affix_id: str) -> dict[str, Any] | None:
    """Lấy thông tin cấu hình của 1 Thiên Kiếp theo mã."""
    raw = (get_game_data().abyss.get("affixes") or {}).get(str(affix_id))
    return dict(raw) if isinstance(raw, dict) else None


def get_weekly_abyss_affixes(iso_week: str, floor: int = 51) -> list[dict[str, Any]]:
    """Chọn Thiên Kiếp tuần xác định bằng SHA-256 của `abyss_week:{iso_week}`.

    - Tầng 51..69 (độ sâu < 20): 2 Thiên Kiếp.
    - Tầng 70 trở lên (độ sâu >= 20): 3 Thiên Kiếp (giữ nguyên 2 Thiên Kiếp đầu và thêm Thiên Kiếp thứ 3).
    """
    gd = get_game_data()
    acfg = gd.abyss
    affix_map: dict[str, dict[str, Any]] = acfg.get("affixes") or {}
    ordered_ids = [aid for aid in ABYSS_AFFIX_IDS if aid in affix_map]
    if not ordered_ids:
        return []

    deep_floor = int(acfg.get("deep_affix_min_floor", 70))
    count_base = int(acfg.get("affix_count_base", 2))
    count_deep = int(acfg.get("affix_count_deep", 3))
    count = count_deep if int(floor) >= deep_floor else count_base
    pick_pool_n = min(len(ordered_ids), max(count_base, count_deep))

    digest = hashlib.sha256(f"abyss_week:{iso_week}".encode()).digest()
    rng = random.Random(int.from_bytes(digest[:8], "big"))
    picked_ids = rng.sample(ordered_ids, pick_pool_n)[:count]
    return [dict(affix_map[aid]) for aid in picked_ids]


def is_abyss_boss_floor(floor: int) -> bool:
    """Tầng bội số của 5 (55, 60, 65, ...) là tầng Thủ Lĩnh Tâm Ma 3 đợt."""
    f = int(floor)
    interval = int(get_game_data().abyss.get("boss_floor_interval", 5))
    return f >= 51 and (f % max(1, interval) == 0)


def get_rotated_boss_floor(floor: int) -> int:
    """Trả về tầng Boss gốc (5..50) tương ứng cho tầng Boss Tâm Ma (55, 60, 65, ...)."""
    f = int(floor)
    idx = max(0, (f - 55) // 5) % len(ABYSS_BOSS_FLOOR_ROTATION)
    return ABYSS_BOSS_FLOOR_ROTATION[idx]


def _scale_boss_mechanic_for_abyss(mech: dict[str, Any], depth: int) -> dict[str, Any]:
    """Tăng cường nhẹ cơ chế Yêu Vương gốc cho tương xứng độ sâu Tâm Ma Vực."""
    if not mech:
        return {}
    out = dict(mech)
    code = str(out.get("code") or "")
    tier_bump = min(1.0, depth / 40.0)
    if code == "hut_linh_moc":
        out["regen_hp_pct"] = round(
            max(float(out.get("regen_hp_pct", 0.004)), 0.015 + 0.010 * tier_bump), 4
        )
        out["root_chance"] = round(
            min(
                0.45, max(float(out.get("root_chance", 0.15)), 0.25 + 0.10 * tier_bump)
            ),
            3,
        )
    elif code == "thuoc_no_hen_gio":
        out["explode_player_hp_pct"] = round(
            min(0.40, float(out.get("explode_player_hp_pct", 0.15)) + 0.10), 3
        )
    elif code == "tam_dau":
        out["extra_head_mult"] = round(
            max(float(out.get("extra_head_mult", 0.03)), 0.14 + 0.08 * tier_bump), 3
        )
    elif code == "viem_thuan":
        out["shield_hp_pct"] = round(
            max(float(out.get("shield_hp_pct", 0.04)), 0.10 + 0.04 * tier_bump), 3
        )
        out["explode_player_hp_pct"] = round(
            min(0.45, float(out.get("explode_player_hp_pct", 0.20)) + 0.12), 3
        )
    elif code == "han_bang_3_phase":
        out["p2_freeze_chance"] = round(
            min(0.40, float(out.get("p2_freeze_chance", 0.12)) + 0.12), 3
        )
        out["p3_atk_bonus_pct"] = round(
            max(float(out.get("p3_atk_bonus_pct", 0.08)), 0.18 + 0.08 * tier_bump), 3
        )
    return out


def _abyss_hp_scale(floor: int, scaling: dict[str, Any]) -> float:
    """Nội suy hệ số máu của tầng thường, tách riêng tầng boss vì có thêm một đợt."""
    if str(floor) in scaling["boss_hp_curve"]:
        return scaling["boss_hp_curve"][str(floor)]
    points = sorted((int(f), value) for f, value in scaling["hp_curve"].items())
    prev, start = points[0]
    for end, value in points[1:]:
        if floor <= end:
            return start + (value - start) * (floor - prev) / (end - prev)
        prev, start = end, value
    return start * scaling["post_100_hp_growth"] ** (floor - prev)


def compute_abyss_wave_configs(floor: int, rng: random.Random) -> list[dict[str, Any]]:
    """Sinh cấu hình danh sách đợt địch cho Tâm Ma Vực tầng `floor` (`>= 51`).

    - Tầng thường (không chia hết cho 5): 2 đợt (Tinh Anh Ma Vực -> Tiểu Thủ Lĩnh Ma Vực).
    - Tầng Boss mốc (55, 60, 65, ...): 3 đợt (Tinh Anh -> Tinh Anh -> Yêu Vương Tâm Ma xoay vòng 10 boss).
    """
    gd = get_game_data()
    f = int(floor)
    start_floor = int(gd.abyss.get("start_floor", 51))
    if f < start_floor:
        raise ValueError(f"Tầng Tâm Ma Vực phải từ {start_floor} trở lên (nhận {f}).")

    depth = f - 50
    sc = gd.abyss["scaling"]
    hp_scale = _abyss_hp_scale(f, sc)
    atk_scale = float(sc["atk_growth_per_depth"]) ** depth
    def_scale = float(sc["def_growth_per_depth"]) ** depth
    spd_bonus = min(
        int(sc.get("spd_bonus_cap", 55)),
        round(float(sc.get("spd_per_depth", 0.8)) * depth),
    )
    crit_bonus = float(sc.get("crit_per_depth", 0.25)) * depth
    crit_cap = float(sc.get("crit_cap", 35.0))

    archetypes: dict[str, dict[str, Any]] = gd.monsters_cfg["archetypes"]
    arch_keys = list(archetypes.keys())
    elite_names: dict[str, list[str]] = gd.abyss.get("elite_names") or {}
    ailment_pool = ("poison", "burn", "slow")

    def _make_elite_wave(wave_no: int) -> dict[str, Any]:
        eb = sc["elite_base"]
        arch_key = rng.choice(arch_keys)
        arch = archetypes[arch_key]
        name_pool = elite_names.get(arch_key) or ["Tâm Ma Tinh Anh"]
        raw_name = str(rng.choice(name_pool))
        ailment_chance = float(arch.get("ailment_chance", 0.0))
        ailment_type = str(rng.choice(ailment_pool)) if ailment_chance > 0 else None

        hp_val = max(1, round(float(eb["hp"]) * float(arch["hp_mult"]) * hp_scale))
        atk_val = max(1, round(float(eb["atk"]) * float(arch["atk_mult"]) * atk_scale))
        def_val = max(0, round(float(eb["def"]) * float(arch["def_mult"]) * def_scale))
        spd_val = max(40, int(arch["spd"]) + spd_bonus)
        crit_val = min(crit_cap, round(float(eb.get("crit", 6.0)) + crit_bonus, 2))
        return {
            "wave_no": wave_no,
            "role": "elite",
            "name": f"{raw_name} [Tầng {f}]",
            "level": f,
            "max_hp": hp_val,
            "atk": atk_val,
            "def_": def_val,
            "spd": spd_val,
            "crit": crit_val,
            "cdmg": float(eb.get("cdmg", 150.0)),
            "is_boss": False,
            "ailment_type": ailment_type,
            "ailment_chance": ailment_chance,
            "mechanic_code": None,
            "mechanic_data": {},
            "source_boss_id": None,
        }

    def _make_mini_boss_wave(wave_no: int) -> dict[str, Any]:
        mb = sc["mini_boss_base"]
        pool = gd.abyss.get("mini_boss_names") or ["Ma Vực Thống Lĩnh"]
        raw_name = str(rng.choice(pool))
        hp_val = max(1, round(float(mb["hp"]) * hp_scale))
        atk_val = max(1, round(float(mb["atk"]) * atk_scale))
        def_val = max(0, round(float(mb["def"]) * def_scale))
        spd_val = max(45, int(mb["spd"]) + spd_bonus)
        crit_val = min(crit_cap, round(float(mb.get("crit", 7.0)) + crit_bonus, 2))
        ailment_type = str(rng.choice(ailment_pool))
        return {
            "wave_no": wave_no,
            "role": "mini_boss",
            "name": f"{raw_name} [Ma Vực T{f}]",
            "level": f,
            "max_hp": hp_val,
            "atk": atk_val,
            "def_": def_val,
            "spd": spd_val,
            "crit": crit_val,
            "cdmg": float(mb.get("cdmg", 155.0)),
            "is_boss": True,
            "ailment_type": ailment_type,
            "ailment_chance": 0.20,
            "mechanic_code": None,
            "mechanic_data": {},
            "source_boss_id": None,
        }

    def _make_abyss_boss_wave(wave_no: int) -> dict[str, Any]:
        ab = sc["abyss_boss_base"]
        base_boss_floor = get_rotated_boss_floor(f)
        bcfg = gd.bosses_by_floor[base_boss_floor]
        prof = _BOSS_ARCHETYPE_PROFILES.get(
            base_boss_floor, {"hp": 1.0, "atk": 1.0, "def": 1.0, "spd": 1.0}
        )

        hp_val = max(1, round(float(ab["hp"]) * prof["hp"] * hp_scale))
        atk_val = max(1, round(float(ab["atk"]) * prof["atk"] * atk_scale))
        def_val = max(0, round(float(ab["def"]) * prof["def"] * def_scale))
        spd_val = max(50, round(float(ab["spd"]) * prof["spd"]) + spd_bonus)
        crit_val = min(crit_cap, round(float(ab.get("crit", 8.0)) + crit_bonus, 2))

        raw_mech = bcfg.get("mechanic") or {}
        scaled_mech = _scale_boss_mechanic_for_abyss(raw_mech, depth)
        m_code = str(scaled_mech.get("code")) if scaled_mech.get("code") else None
        m_data: dict[str, Any] = {"cfg": scaled_mech} if m_code else {}
        if bcfg.get("enrage_atk_mult"):
            m_data["enrage_atk_mult"] = float(bcfg["enrage_atk_mult"])

        return {
            "wave_no": wave_no,
            "role": "abyss_boss",
            "name": f"{bcfg['name']} [Tâm Ma T{f}]",
            "level": f,
            "max_hp": hp_val,
            "atk": atk_val,
            "def_": def_val,
            "spd": spd_val,
            "crit": crit_val,
            "cdmg": float(ab.get("cdmg", 160.0)),
            "is_boss": True,
            "ailment_type": None,
            "ailment_chance": 0.0,
            "mechanic_code": m_code,
            "mechanic_data": m_data,
            "source_boss_id": str(bcfg["id"]),
            "source_boss_floor": base_boss_floor,
        }

    if is_abyss_boss_floor(f):
        elites = [_make_elite_wave(1), _make_elite_wave(2)]
        for elite in elites:
            elite["max_hp"] = round(elite["max_hp"] * sc["boss_elite_hp_mult"])
            elite["atk"] = round(elite["atk"] * sc["boss_elite_atk_mult"])
        boss = _make_abyss_boss_wave(3)
        boss["max_hp"] = round(boss["max_hp"] * sc["boss_hp_mult"])
        return [*elites, boss]
    return [_make_elite_wave(1), _make_mini_boss_wave(2)]


def _roll_abyss_rarity(
    is_boss: bool,
    depth: int,
    rng: random.Random,
    *,
    mf_pct: float = 0.0,
    cam_pity: int = 0,
    min_rarity: str | None = None,
) -> tuple[str, int, bool]:
    """Roll phẩm màu từ bảng rơi Tâm Ma Vực (chỉ từ Lam → Đỏ) có tính Cơ Duyên và Bảo hiểm Cam 80."""
    gd = get_game_data()
    rw_cfg = gd.abyss["rewards"]
    threshold = int(gd.drop_tables["cam_pity_threshold"])
    cur_pity = max(0, int(cam_pity))

    if cur_pity >= threshold:
        return "cam", 0, True

    base_table = dict(
        rw_cfg["boss_drop_table"] if is_boss else rw_cfg["normal_drop_table"]
    )
    depth_tiers = max(0, depth // 5)
    cam_bonus = float(rw_cfg.get("cam_depth_bonus_per_5", 0.6)) * depth_tiers
    do_bonus = float(rw_cfg.get("do_depth_bonus_per_5", 0.2)) * depth_tiers
    base_table["cam"] = float(base_table.get("cam", 0.0)) + cam_bonus
    base_table["do"] = float(base_table.get("do", 0.0)) + do_bonus

    eff_mf = max(0.0, min(STAT_CAPS["mf"], float(mf_pct))) / 100.0
    mf_set = set(gd.drop_tables["mf_eligible_rarities"])
    min_idx = (
        RARITY_INDEX[min_rarity] if min_rarity in RARITY_INDEX else RARITY_INDEX["lam"]
    )

    weights: list[tuple[str, float]] = []
    for rid in RARITY_IDS:
        if RARITY_INDEX[rid] < min_idx:
            continue
        w = float(base_table.get(rid, 0.0))
        if w <= 0.0:
            continue
        if rid in mf_set and eff_mf > 0.0:
            w *= 1.0 + eff_mf
        weights.append((rid, w))

    if not weights:
        return "lam", cur_pity + 1, False

    total = sum(w for _, w in weights)
    pick = rng.uniform(0.0, total)
    chosen = weights[-1][0]
    acc = 0.0
    for rid, w in weights:
        acc += w
        if pick <= acc:
            chosen = rid
            break

    new_pity = 0 if chosen in ("cam", "do") else cur_pity + 1
    return chosen, new_pity, False


def roll_abyss_rewards(
    floor: int,
    rng: random.Random,
    *,
    first_season_clear: bool = False,
    school_id: str | None = None,
    mf_pct: float = 0.0,
    cam_pity: int = 0,
    now_ts: int = 0,
) -> dict[str, Any]:
    """Tính thưởng vượt 1 tầng Tâm Ma Vực (SC, Tu Vi, Huyền Thiết, Linh Văn Thạch, Mảnh Thiên Đạo, Pháp Bảo iLv 50)."""
    gd = get_game_data()
    f = int(floor)
    if f < int(gd.abyss.get("start_floor", 51)):
        raise ValueError(f"Tầng Tâm Ma Vực không hợp lệ: {f}")

    depth = f - 50
    is_boss = is_abyss_boss_floor(f)
    rw_cfg = gd.abyss["rewards"]

    sc_units = (
        float(rw_cfg["normal_sc_mult_base"])
        + float(rw_cfg["normal_sc_mult_per_depth"]) * depth
    )
    tuvi_units = (
        float(rw_cfg["normal_tuvi_mult_base"])
        + float(rw_cfg["normal_tuvi_mult_per_depth"]) * depth
    )
    if is_boss:
        boss_m = float(rw_cfg.get("boss_floor_reward_mult", 1.35))
        sc_units *= boss_m
        tuvi_units *= boss_m
    if first_season_clear:
        fc_m = float(rw_cfg.get("first_season_clear_mult", 1.50))
        sc_units *= fc_m
        tuvi_units *= fc_m

    raw_sc = max(1, round(sc_hunt_base(50) * sc_units))
    raw_tuvi = max(1, round(tuvi_hunt_base(50) * tuvi_units))
    huyen_thiet = (
        2 + (depth // 5) + (2 if is_boss else 0) + (2 if first_season_clear else 0)
    )
    linh_van_thach = (
        1 + (depth // 5) + (1 if is_boss else 0) + (1 if first_season_clear else 0)
    )

    manh_thien_dao = 0
    if is_boss:
        shard_chance = min(
            float(rw_cfg.get("boss_shard_chance_cap", 0.50)),
            float(rw_cfg.get("boss_shard_chance_base", 0.12))
            + float(rw_cfg.get("boss_shard_chance_per_depth", 0.01)) * depth,
        )
        if rng.random() < shard_chance:
            manh_thien_dao = 1
    elif depth >= int(
        rw_cfg.get("deep_normal_shard_min_depth", 15)
    ) and rng.random() < float(rw_cfg.get("deep_normal_shard_chance", 0.02)):
        manh_thien_dao = 1

    # Xác định nguồn Set/Unique nếu là tầng Boss Tâm Ma
    set_source_id: str | None = None
    unique_source_key: str | None = "boss_50"
    if is_boss:
        base_b_floor = get_rotated_boss_floor(f)
        bcfg = gd.bosses_by_floor[base_b_floor]
        set_source_id = bcfg.get("set_id")
        unique_source_key = bcfg.get("unique_source") or "boss_50"

    item_count = (2 if is_boss else 1) + (1 if first_season_clear else 0)
    items: list[dict[str, Any]] = []
    pity = int(cam_pity)
    any_pity = False

    for idx in range(item_count):
        min_r = (
            "tim"
            if (first_season_clear and is_boss and idx == item_count - 1)
            else "lam"
        )
        rarity, pity, trig = _roll_abyss_rarity(
            is_boss,
            depth,
            rng,
            mf_pct=mf_pct,
            cam_pity=pity,
            min_rarity=min_r,
        )
        any_pity = any_pity or trig
        items.append(
            generate_dropped_item(
                50,
                rarity,
                rng,
                school_id=school_id,
                set_source_id=set_source_id,
                unique_source_key=unique_source_key,
                now_ts=now_ts,
            )
        )

    return {
        "floor": f,
        "depth": depth,
        "is_boss_floor": is_boss,
        "first_season_clear": bool(first_season_clear),
        "sc": raw_sc,
        "raw_sc": raw_sc,
        "tu_vi": raw_tuvi,
        "raw_tuvi": raw_tuvi,
        "huyen_thiet": huyen_thiet,
        "linh_van_thach": linh_van_thach,
        "manh_thien_dao": manh_thien_dao,
        "items": items,
        "cam_pity_after": pity,
        "pity_triggered": any_pity,
    }


def get_abyss_milestones() -> list[dict[str, Any]]:
    """Trả về danh sách mốc thưởng theo mùa của Tâm Ma Vực (Tầng 55, 60, 65, 70, 75, 80, 90, 100)."""
    raw_list = get_game_data().abyss.get("milestones") or []
    out: list[dict[str, Any]] = []
    for m in raw_list:
        copied = dict(m)
        copied["rewards"] = dict(m.get("rewards") or {})
        out.append(copied)
    return out
