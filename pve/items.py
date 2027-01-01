"""Sinh Pháp Bảo, tính chỉ số chính, đặt tên tự động theo khu/hậu tố và tuần tự hóa dữ liệu."""

from __future__ import annotations

import copy
import random
import uuid
from typing import Any

from pve.constants import SET_SLOT_IDS, SLOT_IDS, TWO_HANDED_WEAPON_IDS
from pve.data import get_game_data
from pve.progression import floor_to_zone


def is_two_handed_weapon(base_type: str | None) -> bool:
    """Kiểm tra Chủ Khí có phải vũ khí Song Thủ hay không."""
    if not base_type:
        return False
    w = get_game_data().weapons.get(base_type)
    if w is not None:
        return bool(w.get("two_handed", False))
    return base_type in TWO_HANDED_WEAPON_IDS


def roll_affix_value(affix_id: str, rarity: str, rng: random.Random) -> int | float:
    """Roll giá trị ngẫu nhiên cho 1 dòng affix theo khoảng của phẩm màu."""
    gd = get_game_data()
    acfg = gd.affixes[affix_id]
    bounds = acfg["ranges"].get(rarity)
    if not bounds:
        raise ValueError(
            f"Phẩm '{rarity}' không có khoảng giá trị cho affix '{affix_id}'"
        )
    lo, hi = bounds[0], bounds[1]
    if acfg.get("is_float"):
        return round(rng.uniform(float(lo), float(hi)), 2)
    return rng.randint(int(lo), int(hi))


def weighted_pick_affix(pool_ids: list[str], rng: random.Random) -> str:
    """Chọn ngẫu nhiên 1 affix theo trọng số (10 / 6 / 3)."""
    gd = get_game_data()
    weights = [float(gd.affixes[aid]["weight"]) for aid in pool_ids]
    total = sum(weights)
    pick = rng.uniform(0.0, total)
    acc = 0.0
    for aid, w in zip(pool_ids, weights):
        acc += w
        if pick <= acc:
            return aid
    return pool_ids[-1]


def slot_affix_pool(slot: str) -> list[str]:
    """Danh sách các affix hợp lệ cho vị trí trang bị `slot`."""
    gd = get_game_data()
    return [aid for aid, acfg in gd.affixes.items() if slot in acfg["slots"]]


def compute_item_main_stats(
    item: dict[str, Any],
    *,
    school_id: str | None = None,
    apply_weapon_bonuses: bool = False,
) -> dict[str, float]:
    """Tính chỉ số chính thực tế của Pháp Bảo theo SPEC §4.1.

    Công thức:
        giá_trị = base * rarity.mult * (0.9 + 0.2 * quality) * (1 + 0.04 * enhance)
    Nếu `apply_weapon_bonuses=True` và là Chủ Khí:
        - Song Thủ: nhân thêm 1.12
        - Trùng họ Lưu Phái (`school_id`): nhân thêm 1.08
    """
    gd = get_game_data()
    slot = str(item["slot"])
    rarity = str(item["rarity"])
    ilv = max(1, int(item["ilv"]))
    quality = max(0.0, min(1.0, float(item.get("quality", 0.5))))
    enhance = max(0, int(item.get("enhance", 0)))
    base_type = str(item.get("base_type") or slot)

    slot_cfg = gd.slots[slot]
    r_mult = float(gd.rarities[rarity]["mult"])
    q_mult = 0.9 + 0.2 * quality
    enh_pct = float(gd.enhance["stat_bonus_per_level"])
    e_mult = 1.0 + enh_pct * enhance

    out: dict[str, float] = {}
    for stat_key, fcfg in slot_cfg["main_stats"].items():
        base_val = float(fcfg["base"]) + float(fcfg["per_ilv"]) * ilv
        if fcfg.get("use_weapon_mult") and slot == "weapon":
            w_cfg = gd.weapons.get(base_type)
            w_mult = float(w_cfg["mult"]) if w_cfg else 1.0
            base_val *= w_mult
            if apply_weapon_bonuses and w_cfg:
                if w_cfg.get("two_handed"):
                    base_val *= 1.0 + float(gd.weapons_cfg["two_handed_atk_bonus"])
                if school_id and w_cfg.get("family") == school_id:
                    base_val *= 1.0 + float(gd.weapons_cfg["school_affinity_atk_bonus"])
        out[stat_key] = base_val * r_mult * q_mult * e_mult
    return out


def get_item_base_name(slot: str, base_type: str, ilv: int) -> str:
    """Lấy tên gốc theo khu vực & chất liệu cho Pháp Bảo thường."""
    gd = get_game_data()
    zone_key = str(floor_to_zone(ilv))
    if slot == "weapon":
        w_cfg = gd.weapons[base_type]
        style = w_cfg.get("material_style", "martial")
        mat = gd.weapons_cfg["zone_materials"][zone_key][style]
        return f"{mat} {w_cfg['name']}"
    if slot == "offhand":
        o_cfg = gd.offhands[base_type]
        style = o_cfg.get("material_style", "martial")
        mat = gd.weapons_cfg["zone_materials"][zone_key][style]
        return f"{mat} {o_cfg['name']}"
    return str(gd.items_base["zone_armor_names"][zone_key][slot])


def get_best_affix_suffix(affixes: list[dict[str, Any]], rarity: str) -> str:
    """Chọn hậu tố của dòng affix có tỉ lệ `val / trần_phẩm` cao nhất (GDD §4.3)."""
    if not affixes:
        return ""
    gd = get_game_data()
    best_ratio = -1.0
    best_suffix = ""
    for entry in affixes:
        aid = entry.get("id")
        acfg = gd.affixes.get(aid)
        if not acfg:
            continue
        ranges = acfg.get("ranges") or {}
        bounds = ranges.get(rarity) or ranges.get("cam") or ranges.get("tim")
        max_val = float(bounds[1]) if bounds and len(bounds) >= 2 else 1.0
        ratio = float(entry.get("val", 0)) / max(0.0001, max_val)
        if ratio > best_ratio:
            best_ratio = ratio
            best_suffix = str(acfg.get("suffix", ""))
    return best_suffix


def get_item_display_name(item: dict[str, Any]) -> str:
    """Tạo tên hiển thị đầy đủ cho Pháp Bảo (bao gồm tên riêng Unique / Set / hậu tố)."""
    gd = get_game_data()
    uid = item.get("unique_id")
    if uid and uid in gd.uniques:
        return str(gd.uniques[uid]["name"])

    sid = item.get("set_id")
    slot = str(item["slot"])
    if sid and sid in gd.sets:
        piece_name = gd.sets[sid]["piece_names"].get(slot)
        if piece_name:
            return str(piece_name)

    base_name = get_item_base_name(
        slot, str(item.get("base_type") or slot), int(item["ilv"])
    )
    affixes = item.get("affixes") or []
    suffix = get_best_affix_suffix(affixes, str(item["rarity"]))
    return f"{base_name} {suffix}".strip()


def format_item_label(item: dict[str, Any], *, include_short_id: bool = False) -> str:
    """Chuỗi hiển thị chuẩn: `🟪 **[Tím] Tên Pháp Bảo +6**` (kèm huy hiệu Tinh Luyện / Linh Văn nếu có)."""
    gd = get_game_data()
    rcfg = gd.rarities[str(item["rarity"])]
    name = get_item_display_name(item)
    enh = int(item.get("enhance", 0) or 0)
    enh_txt = f" +{enh}" if enh > 0 else ""
    ref = max(0, int(item.get("refine_level", 0) or 0))
    ref_txt = f" [R{ref + 1}]" if ref > 0 else ""
    eng = item.get("engraving")
    eng_txt = " [Văn]" if (isinstance(eng, dict) and eng.get("id")) else ""
    lock_txt = " [Khóa]" if item.get("locked") else ""
    sid_txt = (
        f" (`{str(item['id'])[:6]}`)" if include_short_id and item.get("id") else ""
    )
    return f"{rcfg['emoji']} **[{rcfg['name']}] {name}{enh_txt}{ref_txt}**{eng_txt}{lock_txt}{sid_txt}"


def choose_weapon_base_type(rng: random.Random, school_id: str | None = None) -> str:
    """Chọn loại Chủ Khí khi rơi: 35% thuộc họ Lưu Phái người nhận, 65% đều các loại còn lại."""
    gd = get_game_data()
    all_ids = list(gd.weapons.keys())
    if not school_id or school_id not in gd.schools:
        return rng.choice(all_ids)

    same_family = [wid for wid, w in gd.weapons.items() if w.get("family") == school_id]
    other_family = [
        wid for wid, w in gd.weapons.items() if w.get("family") != school_id
    ]
    fam_chance = float(gd.weapons_cfg.get("school_family_drop_chance", 0.35))
    if same_family and (not other_family or rng.random() < fam_chance):
        return rng.choice(same_family)
    return rng.choice(other_family if other_family else all_ids)


def generate_item(
    ilv: int,
    rarity: str,
    rng: random.Random,
    *,
    slot: str | None = None,
    base_type: str | None = None,
    school_id: str | None = None,
    set_id: str | None = None,
    unique_id: str | None = None,
    item_id: str | None = None,
    now_ts: int = 0,
) -> dict[str, Any]:
    """Sinh mới 1 Pháp Bảo hoàn chỉnh theo đúng quy tắc SPEC §4."""
    gd = get_game_data()
    eff_ilv = max(1, min(50, int(ilv)))
    eff_rarity = str(rarity)

    if unique_id:
        ucfg = gd.uniques[unique_id]
        eff_rarity = str(ucfg["rarity"])
        eff_slot = str(ucfg["slot"])
        eff_base_type = str(ucfg["base_type"])
        set_id = None
    elif set_id:
        # Validate the set before slot selection consumes any random draws.
        eff_rarity = gd.sets[set_id].get("rarity", "tim")
        if slot in SET_SLOT_IDS:
            eff_slot = str(slot)
        else:
            eff_slot = rng.choice(list(SET_SLOT_IDS))
        eff_base_type = eff_slot
    else:
        eff_slot = str(slot) if slot in SLOT_IDS else rng.choice(list(SLOT_IDS))
        if eff_slot == "weapon":
            eff_base_type = (
                str(base_type)
                if (base_type and base_type in gd.weapons)
                else choose_weapon_base_type(rng, school_id)
            )
        elif eff_slot == "offhand":
            eff_base_type = (
                str(base_type)
                if (base_type and base_type in gd.offhands)
                else rng.choice(list(gd.offhands.keys()))
            )
        else:
            eff_base_type = eff_slot

    quality = round(rng.random(), 4)
    if quality >= 1.0:
        quality = 0.9999

    affixes: list[dict[str, Any]] = []
    rcfg = gd.rarities[eff_rarity]

    if set_id:
        # Hai dòng cố định của bộ và một dòng theo ô trang bị.
        fixed_ids = list(gd.sets[set_id]["fixed_affixes"])
        for aid in fixed_ids:
            affixes.append(
                {
                    "id": aid,
                    "val": roll_affix_value(aid, eff_rarity, rng),
                    "fixed": True,
                }
            )
        remaining_pool = [
            aid for aid in slot_affix_pool(eff_slot) if aid not in fixed_ids
        ]
        if remaining_pool:
            rnd_aid = weighted_pick_affix(remaining_pool, rng)
            affixes.append(
                {
                    "id": rnd_aid,
                    "val": roll_affix_value(rnd_aid, eff_rarity, rng),
                    "fixed": False,
                }
            )
    else:
        if unique_id and eff_rarity == "cam":
            target_count = int(rcfg.get("named_affix_count", 3))
        else:
            target_count = int(rcfg["affix_count"])

        pool = list(slot_affix_pool(eff_slot))
        for _ in range(min(target_count, len(pool))):
            picked = weighted_pick_affix(pool, rng)
            pool.remove(picked)
            affixes.append(
                {
                    "id": picked,
                    "val": roll_affix_value(picked, eff_rarity, rng),
                    "fixed": False,
                }
            )

    return {
        "id": item_id or uuid.uuid4().hex,
        "slot": eff_slot,
        "base_type": eff_base_type,
        "rarity": eff_rarity,
        "ilv": eff_ilv,
        "quality": quality,
        "enhance": 0,
        "pity_level": 0,
        "pity_bonus": 0.0,
        "stones_spent": 0,
        "sc_spent": 0,
        "affixes": affixes,
        "unique_id": unique_id,
        "set_id": set_id,
        "locked": False,
        "equipped": False,
        "reroll_count": 0,
        "engraving": None,
        "refine_level": 0,
        "created_at": int(now_ts),
    }


def clone_item(item: dict[str, Any]) -> dict[str, Any]:
    """Sao chép sâu dict Pháp Bảo để tránh sửa đổi ngoài ý muốn."""
    return copy.deepcopy(item)
