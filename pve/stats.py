"""Tính toán chỉ số nhân vật từ Cấp, Lưu Phái, 7 ô Pháp Bảo, Set Bonus, Unique và Chiến Lực."""

from __future__ import annotations

import functools
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pve.constants import SCHOOL_IDS, SET_SLOT_IDS, SLOT_IDS, STAT_CAPS
from pve.data import get_game_data
from pve.items import compute_item_main_stats, is_two_handed_weapon


@functools.lru_cache(maxsize=1)
def _load_endgame_forge_fallback() -> dict[str, Any]:
    path = (
        Path(__file__).resolve().parent.parent
        / "game_data"
        / "pve"
        / "endgame_forge.json"
    )
    if not path.is_file():
        return {}
    with path.open("r", encoding="utf-8") as fp:
        loaded = json.load(fp)
    return loaded if isinstance(loaded, dict) else {}


def _get_endgame_forge_cfg() -> dict[str, Any]:
    gd = get_game_data()
    cfg = getattr(gd, "endgame_forge", None)
    if isinstance(cfg, dict) and cfg:
        return cfg
    return _load_endgame_forge_fallback()


@dataclass
class CharacterStats:
    level: int
    school_id: str | None
    hp: int
    atk: int
    def_: int
    spd: int
    crit: float
    cdmg: float
    pen: float = 0.0
    ls: float = 0.0
    boss_dmg: float = 0.0
    dr: float = 0.0
    ten: float = 0.0
    regen: float = 0.0
    mf: float = 0.0
    reward_pct: float = 0.0
    sc_bonus_pct: float = 0.0
    skill_dmg_pct: float = 0.0
    double_basic_mult: float = 0.0
    weapon_id: str | None = None
    offhand_id: str | None = None
    two_handed: bool = False
    set_counts: dict[str, int] = field(default_factory=dict)
    effect_codes: list[str] = field(default_factory=list)
    unique_ids: list[str] = field(default_factory=list)
    combat_power: int = 0
    healing_pct: float = 0
    engraving_codes: list[str] = field(default_factory=list)
    engraving_vals: dict[str, float] = field(default_factory=dict)
    refine_map: dict[str, int] = field(default_factory=dict)


def compute_combat_power(
    *,
    hp: int,
    atk: int,
    def_: int,
    spd: int,
    crit: float,
    cdmg: float,
) -> int:
    """Chiến Lực theo SPEC §3:
    `ATK * (1 + CRIT/100 * (CDMG/100 - 1)) * 2 + HP * 0.2 + DEF * 1.5 + (SPD - 100) * 5`
    """
    eff_atk = atk * (1.0 + (crit / 100.0) * ((cdmg / 100.0) - 1.0)) * 2.0
    raw = eff_atk + hp * 0.2 + def_ * 1.5 + (spd - 100) * 5.0
    return max(1, round(raw))


def aggregate_character_stats(
    level: int,
    school_id: str | None,
    equipped_items: list[dict[str, Any]] | dict[str, dict[str, Any]],
    *,
    training_bonus: dict[str, int] | None = None,
    companion_bonus: dict[str, float] | None = None,
) -> CharacterStats:
    """Gộp toàn bộ chỉ số gốc, trang bị, đặc tính binh khí, Lưu Phái, Set và Unique."""
    gd = get_game_data()
    lv = max(1, min(50, int(level)))
    sch = school_id if (school_id in SCHOOL_IDS) else None

    if isinstance(equipped_items, dict):
        by_slot = {k: v for k, v in equipped_items.items() if v is not None}
    else:
        by_slot = {str(it["slot"]): it for it in equipped_items if it is not None}

    weapon_item = by_slot.get("weapon")
    weapon_id = str(weapon_item["base_type"]) if weapon_item else None
    two_handed = is_two_handed_weapon(weapon_id)
    if two_handed and "offhand" in by_slot:
        # Vũ khí Song Thủ vô hiệu hóa ô Phụ Khí
        by_slot = {k: v for k, v in by_slot.items() if k != "offhand"}

    offhand_item = by_slot.get("offhand")
    offhand_id = str(offhand_item["base_type"]) if offhand_item else None

    # 1. Chỉ số gốc theo Cấp (SPEC §3)
    flat_hp = 100.0 + 20.0 * (lv - 1)
    flat_atk = 10.0 + 2.0 * (lv - 1)
    flat_def = 5.0 + 1.0 * (lv - 1)
    flat_spd = 100.0
    crit = 5.0
    cdmg = 150.0

    pct_hp = 0.0
    pct_atk = 0.0
    pct_def = 0.0

    pen = 0.0
    ls = 0.0
    boss_dmg = 0.0
    dr = 0.0
    ten = 0.0
    regen = 0.0
    mf = 0.0
    reward_pct = 0.0
    sc_bonus_pct = 0.0
    skill_dmg_pct = 0.0
    double_basic_mult = 0.0

    def _add_mod(stat_key: str, val: float) -> None:
        nonlocal flat_hp, flat_atk, flat_def, flat_spd, crit, cdmg
        nonlocal pct_hp, pct_atk, pct_def, pen, ls, boss_dmg, dr, ten, regen, mf
        nonlocal reward_pct, sc_bonus_pct, skill_dmg_pct, double_basic_mult
        if stat_key == "hp":
            flat_hp += val
        elif stat_key == "atk":
            flat_atk += val
        elif stat_key == "def":
            flat_def += val
        elif stat_key == "spd":
            flat_spd += val
        elif stat_key == "crit":
            crit += val
        elif stat_key == "cdmg":
            cdmg += val
        elif stat_key == "hp_pct":
            pct_hp += val
        elif stat_key == "atk_pct":
            pct_atk += val
        elif stat_key == "def_pct":
            pct_def += val
        elif stat_key == "pen":
            pen += val
        elif stat_key == "ls":
            ls += val
        elif stat_key == "boss_dmg":
            boss_dmg += val
        elif stat_key == "dr":
            dr += val
        elif stat_key == "ten":
            ten += val
        elif stat_key == "regen":
            regen += val
        elif stat_key == "mf":
            mf += val
        elif stat_key == "reward_pct":
            reward_pct += val
        elif stat_key == "sc_bonus_pct":
            sc_bonus_pct += val
        elif stat_key == "skill_dmg_pct":
            skill_dmg_pct += val
        elif stat_key == "double_basic_mult":
            double_basic_mult += val

    for key, value in (companion_bonus or {}).items():
        _add_mod(key, value)
    for key, value in (training_bonus or {}).items():
        _add_mod(key, value)

    # 2. Chỉ số cộng nhẹ của Lưu Phái
    if sch:
        for sk, sv in (gd.schools[sch].get("stats") or {}).items():
            _add_mod(sk, float(sv))

    # 3. Đặc tính ẩn của Chủ Khí
    if weapon_id and weapon_id in gd.weapons:
        for tk, tv in (gd.weapons[weapon_id].get("traits") or {}).items():
            _add_mod(tk, float(tv))

    # 4. Chỉ số chính, Affix, Set, Unique, Tinh Luyện Đỏ và Linh Văn trên từng món trang bị
    set_counts: dict[str, int] = {}
    effect_codes: list[str] = []
    unique_ids: list[str] = []
    engraving_codes: list[str] = []
    engraving_vals: dict[str, float] = {}
    refine_map: dict[str, int] = {}

    ef_cfg = _get_endgame_forge_cfg()
    ef_engravings = ef_cfg.get("engravings") or {}
    ef_mythic_cfg = ef_cfg.get("mythic_refine") or {}
    max_refine = int(ef_mythic_cfg.get("max_refine", 4))
    thoi_khong_per_lv_spd = float(
        ((ef_mythic_cfg.get("uniques") or {}).get("thoi_khong_gioi_chi") or {})
        .get("per_level", {})
        .get("extra_spd", 3.0)
    )

    for item in by_slot.values():
        mains = compute_item_main_stats(item, school_id=sch, apply_weapon_bonuses=True)
        for mk, mv in mains.items():
            _add_mod(mk, float(mv))

        for aff in item.get("affixes") or []:
            _add_mod(str(aff["id"]), float(aff["val"]))

        sid = item.get("set_id")
        if sid and sid in gd.sets:
            set_counts[sid] = set_counts.get(sid, 0) + 1

        uid = item.get("unique_id")
        if uid and uid in gd.uniques:
            unique_ids.append(uid)
            ucfg = gd.uniques[uid]
            for uk, uv in (ucfg.get("stats") or {}).items():
                _add_mod(uk, float(uv))
            ecode = ucfg.get("effect_code")
            if ecode and ecode not in effect_codes:
                effect_codes.append(str(ecode))
            if str(item.get("rarity")) == "do":
                ref_lv = max(0, min(max_refine, int(item.get("refine_level", 0) or 0)))
                refine_map[str(uid)] = max(refine_map.get(str(uid), 0), ref_lv)
                if uid == "thoi_khong_gioi_chi" and ref_lv > 0:
                    _add_mod("spd", thoi_khong_per_lv_spd * ref_lv)

        eng = item.get("engraving")
        if isinstance(eng, dict) and eng.get("id"):
            eid = str(eng["id"])
            eng_cfg = ef_engravings.get(eid)
            if eng_cfg is not None:
                eval_num = float(eng.get("val", 0.0) or 0.0)
                if eid not in engraving_codes:
                    engraving_codes.append(eid)
                engraving_vals[eid] = round(engraving_vals.get(eid, 0.0) + eval_num, 4)
                stat_key = eng_cfg.get("stat_key")
                if stat_key:
                    _add_mod(str(stat_key), eval_num)

    # 5. Kích hoạt hiệu ứng Set 2 món / 4 món
    for sid, cnt in set_counts.items():
        scfg = gd.sets[sid]
        if cnt >= 2:
            for bk, bv in (scfg["bonus_2"].get("stats") or {}).items():
                _add_mod(bk, float(bv))
        if cnt >= 4:
            for bk, bv in (scfg["bonus_4"].get("stats") or {}).items():
                _add_mod(bk, float(bv))
            ecode = scfg["bonus_4"].get("effect_code")
            if ecode and ecode not in effect_codes:
                effect_codes.append(str(ecode))

    # 6. Nhân % tổng và áp trần chỉ số
    final_hp = max(1, round(flat_hp * (1.0 + pct_hp / 100.0)))
    final_atk = max(1, round(flat_atk * (1.0 + pct_atk / 100.0)))
    final_def = max(0, round(flat_def * (1.0 + pct_def / 100.0)))
    final_spd = max(20, round(flat_spd))

    final_crit = max(0.0, min(STAT_CAPS["crit"], round(crit, 2)))
    final_cdmg = max(100.0, round(cdmg, 2))
    final_pen = max(0.0, min(STAT_CAPS["pen"], round(pen, 2)))
    final_ls = max(0.0, min(STAT_CAPS["ls"], round(ls, 2)))
    final_boss_dmg = max(0.0, round(boss_dmg, 2))
    final_dr = max(0.0, min(STAT_CAPS["dr"], round(dr, 2)))
    final_ten = max(0.0, min(STAT_CAPS["ten"], round(ten, 2)))
    final_regen = max(0.0, min(STAT_CAPS["regen"], round(regen, 2)))
    final_mf = max(0.0, min(STAT_CAPS["mf"], round(mf, 2)))

    cp = compute_combat_power(
        hp=final_hp,
        atk=final_atk,
        def_=final_def,
        spd=final_spd,
        crit=final_crit,
        cdmg=final_cdmg,
    )

    return CharacterStats(
        level=lv,
        school_id=sch,
        hp=final_hp,
        atk=final_atk,
        def_=final_def,
        spd=final_spd,
        crit=final_crit,
        cdmg=final_cdmg,
        pen=final_pen,
        ls=final_ls,
        boss_dmg=final_boss_dmg,
        dr=final_dr,
        ten=final_ten,
        regen=final_regen,
        mf=final_mf,
        reward_pct=round(reward_pct, 2),
        sc_bonus_pct=round(sc_bonus_pct, 2),
        skill_dmg_pct=round(skill_dmg_pct, 2),
        double_basic_mult=round(double_basic_mult, 3),
        weapon_id=weapon_id,
        offhand_id=None if two_handed else offhand_id,
        two_handed=two_handed,
        set_counts=set_counts,
        effect_codes=effect_codes,
        unique_ids=unique_ids,
        combat_power=cp,
        engraving_codes=engraving_codes,
        engraving_vals=engraving_vals,
        refine_map=refine_map,
    )


def build_expected_player_stats(
    level: int,
    school_id: str,
    weapon_id: str,
    offhand_id: str | None = None,
    *,
    gear_level: int | None = None,
) -> CharacterStats:
    """Tạo hồ sơ chỉ số trang bị kỳ vọng ở Cấp `level` (khớp `sim_v22.mjs`).

    Dùng cho:
    - Tính `expected_damage(L)` để co giãn Sinh Lực Hung Thú theo server (SPEC §8).
    - Unit test kiểm chứng cân bằng winrate 12 build trước 10 Yêu Vương (SPEC §12.6).
    """
    gd = get_game_data()
    lv = max(1, min(50, int(level)))
    glv = max(1, min(50, int(gear_level if gear_level is not None else lv)))
    z = min(4, (glv - 1) // 10)

    r_profile = [1.05, 1.15, 1.30, 1.40, 1.55][z]
    e_profile = [2, 4, 6, 8, 10][z]
    atk_p = [0.0, 5.0, 10.0, 15.0, 20.0][z]
    hp_p = [0.0, 5.0, 10.0, 15.0, 20.0][z]
    crit_p = [0.0, 2.0, 4.0, 6.0, 8.0][z]
    cdmg_p = [0.0, 5.0, 10.0, 15.0, 20.0][z]

    w_cfg = gd.weapons[weapon_id]
    two = bool(w_cfg.get("two_handed", False))
    eff_offhand = None if two else offhand_id

    ilv = max(1, glv - 2)
    m = r_profile * (1.0 + 0.04 * e_profile)
    aff = (
        (1.0 + float(gd.weapons_cfg["school_affinity_atk_bonus"]))
        if w_cfg.get("family") == school_id
        else 1.0
    )
    two_mult = (1.0 + float(gd.weapons_cfg["two_handed_atk_bonus"])) if two else 1.0
    tilt = gd.schools[school_id].get("stats") or {}
    traits = w_cfg.get("traits") or {}

    g_atk = (5.0 + 1.5 * ilv) * m * float(w_cfg["mult"]) * aff * two_mult + (
        2.0 + 0.5 * ilv
    ) * m
    g_hp = (20.0 + 6.0 * ilv) * m + (10.0 + 3.0 * ilv) * m + (15.0 + 4.0 * ilv) * m
    off_def = 0.0 if (two or not eff_offhand) else (2.0 + 0.6 * ilv) * m
    g_def = (3.0 + 1.2 * ilv) * m + (1.0 + 0.4 * ilv) * m + off_def
    g_spd = (4.0 + 0.2 * ilv) * m

    hp = round(
        (100.0 + 20.0 * (lv - 1) + g_hp)
        * (1.0 + hp_p / 100.0)
        * (1.0 + float(tilt.get("hp_pct", 0)) / 100.0)
    )
    atk = round(
        (10.0 + 2.0 * (lv - 1) + g_atk)
        * (1.0 + atk_p / 100.0)
        * (1.0 + float(tilt.get("atk_pct", 0)) / 100.0)
    )
    def_ = round(
        (5.0 + 1.0 * (lv - 1) + g_def) * (1.0 + float(tilt.get("def_pct", 0)) / 100.0)
    )
    spd = round(100.0 + float(traits.get("spd", 0)) + g_spd)

    crit = min(
        STAT_CAPS["crit"],
        5.0
        + (2.0 + 0.06 * ilv) * m
        + crit_p
        + float(traits.get("crit", 0))
        + float(tilt.get("crit", 0)),
    )
    cdmg = (
        150.0
        + (5.0 + 0.3 * ilv) * m
        + cdmg_p
        + float(traits.get("cdmg", 0))
        + float(tilt.get("cdmg", 0))
    )
    pen = min(STAT_CAPS["pen"], float(traits.get("pen", 0)))
    ls = min(STAT_CAPS["ls"], float(traits.get("ls", 0)))
    skill_dmg_pct = float(traits.get("skill_dmg_pct", 0))
    double_basic_mult = float(traits.get("double_basic_mult", 0))

    cp = compute_combat_power(hp=hp, atk=atk, def_=def_, spd=spd, crit=crit, cdmg=cdmg)
    return CharacterStats(
        level=lv,
        school_id=school_id,
        hp=hp,
        atk=atk,
        def_=def_,
        spd=spd,
        crit=round(crit, 2),
        cdmg=round(cdmg, 2),
        pen=pen,
        ls=ls,
        skill_dmg_pct=skill_dmg_pct,
        double_basic_mult=double_basic_mult,
        weapon_id=weapon_id,
        offhand_id=eff_offhand,
        two_handed=two,
        combat_power=cp,
    )


AUTO_EQUIP_PRIORITIES: tuple[str, ...] = ("combat_power", "offense", "defense", "speed")


def _score_loadout_stats(stats: CharacterStats, priority: str) -> tuple[int, int, int]:
    """Chấm điểm chỉ số tổng theo tiêu chí ưu tiên của Tự Động Mặc."""
    if priority == "offense":
        eff_dmg = round(
            stats.atk * (1.0 + (stats.crit / 100.0) * (stats.cdmg / 100.0 - 1.0)) * 100
        )
        return (eff_dmg, stats.combat_power, stats.spd)
    if priority == "defense":
        ehp = round(stats.hp * 0.25 + stats.def_ * 3.0 + stats.dr * 15.0)
        return (ehp, stats.combat_power, stats.hp)
    if priority == "speed":
        return (stats.spd, stats.combat_power, stats.atk)
    return (stats.combat_power, stats.atk, stats.hp)


def _prune_slot_candidates(
    slot: str,
    pool: list[dict[str, Any]],
    level: int,
    school_id: str | None,
    priority: str,
    current_eq_id: str | None,
    *,
    limit: int = 8,
) -> list[dict[str, Any]]:
    """Lọc top ứng viên tốt nhất mỗi ô (luôn giữ món đang mặc và món mạnh nhất của mỗi Bộ Set)."""
    if len(pool) <= limit:
        return list(pool)

    scored: list[tuple[tuple[int, int, int], int, dict[str, Any]]] = []
    for it in pool:
        st = aggregate_character_stats(level, school_id, [it])
        is_eq = 1 if (current_eq_id and str(it["id"]) == current_eq_id) else 0
        scored.append((_score_loadout_stats(st, priority), is_eq, it))
    scored.sort(
        key=lambda x: (
            x[0],
            x[1],
            int(x[2].get("ilv", 0)),
            int(x[2].get("enhance", 0)),
        ),
        reverse=True,
    )

    chosen: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    def _add(it: dict[str, Any]) -> None:
        iid = str(it["id"])
        if iid not in seen_ids:
            seen_ids.add(iid)
            chosen.append(it)

    for _, _, it in scored[:limit]:
        _add(it)

    if current_eq_id:
        for it in pool:
            if str(it["id"]) == current_eq_id:
                _add(it)
                break

    if slot in SET_SLOT_IDS:
        best_by_set: dict[str, dict[str, Any]] = {}
        for _, _, it in scored:
            sid = it.get("set_id")
            if sid and sid not in best_by_set:
                best_by_set[str(sid)] = it
        for it in best_by_set.values():
            _add(it)

    return chosen


def _optimize_mode_loadout(
    pools: dict[str, list[dict[str, Any]]],
    active_slots: tuple[str, ...],
    level: int,
    school_id: str | None,
    priority: str,
    current_eq_ids: dict[str, str],
) -> tuple[dict[str, dict[str, Any]], CharacterStats]:
    """Tối ưu bộ trang bị bằng coordinate ascent + thử ghép Bộ Set 2/4 món."""

    def _eval(
        loadout: dict[str, dict[str, Any]],
    ) -> tuple[tuple[int, int, int], int, CharacterStats]:
        st = aggregate_character_stats(level, school_id, loadout)
        keep_cnt = sum(
            1 for sl, it in loadout.items() if current_eq_ids.get(sl) == str(it["id"])
        )
        return _score_loadout_stats(st, priority), keep_cnt, st

    def _coordinate_ascent(
        seed_loadout: dict[str, dict[str, Any]],
    ) -> tuple[dict[str, dict[str, Any]], CharacterStats]:
        cur = dict(seed_loadout)
        best_score, best_keep, best_st = _eval(cur)
        for _ in range(3):
            improved = False
            for sl in active_slots:
                cands = pools.get(sl) or []
                if not cands:
                    continue
                cur_item = cur.get(sl)
                best_item = cur_item
                for cand in cands:
                    if cur_item is not None and str(cand["id"]) == str(cur_item["id"]):
                        continue
                    trial = dict(cur)
                    trial[sl] = cand
                    sc, kp, st = _eval(trial)
                    if (sc, kp) > (best_score, best_keep):
                        best_score, best_keep, best_st = sc, kp, st
                        best_item = cand
                        improved = True
                if best_item is not None:
                    cur[sl] = best_item
            if not improved:
                break
        return cur, best_st

    initial: dict[str, dict[str, Any]] = {}
    for sl in active_slots:
        cands = pools.get(sl) or []
        if cands:
            initial[sl] = cands[0]

    best_loadout, best_stats = _coordinate_ascent(initial)
    best_score, best_keep, _ = _eval(best_loadout)

    # Thử ghép các Bộ Trang Phục (Set) có từ 2 mảnh trở lên để tận dụng cộng hưởng 2 món / 4 món
    set_pieces_by_id: dict[str, dict[str, dict[str, Any]]] = {}
    for sl in SET_SLOT_IDS:
        if sl not in active_slots:
            continue
        for it in pools.get(sl) or []:
            sid = it.get("set_id")
            if sid and sl not in set_pieces_by_id.setdefault(str(sid), {}):
                set_pieces_by_id[str(sid)][sl] = it

    for sid, slot_map in set_pieces_by_id.items():
        if len(slot_map) < 2:
            continue
        seeded = dict(best_loadout)
        for sl, piece in slot_map.items():
            seeded[sl] = piece
        cand_loadout, cand_stats = _coordinate_ascent(seeded)
        sc, kp, _ = _eval(cand_loadout)
        if (sc, kp) > (best_score, best_keep):
            best_loadout, best_stats = cand_loadout, cand_stats
            best_score, best_keep = sc, kp

    return best_loadout, best_stats


def select_best_equipment(
    level: int,
    school_id: str | None,
    all_items: list[dict[str, Any]],
    *,
    priority: str = "combat_power",
) -> tuple[dict[str, dict[str, Any]], CharacterStats]:
    """Chọn tổ hợp Pháp Bảo tối ưu nhất trong kho (so sánh cả 1 Tay + Vũ Khí Phụ lẫn Song Thủ & Set)."""
    eff_prio = priority if priority in AUTO_EQUIP_PRIORITIES else "combat_power"
    if not all_items:
        return {}, aggregate_character_stats(level, school_id, [])

    by_slot: dict[str, list[dict[str, Any]]] = {sl: [] for sl in SLOT_IDS}
    current_eq: dict[str, dict[str, Any]] = {}
    current_eq_ids: dict[str, str] = {}
    for it in all_items:
        sl = str(it["slot"])
        if sl in by_slot:
            by_slot[sl].append(it)
            if it.get("equipped"):
                current_eq[sl] = it
                current_eq_ids[sl] = str(it["id"])

    common_pools: dict[str, list[dict[str, Any]]] = {}
    for sl in ("helmet", "armor", "boots", "ring", "necklace"):
        common_pools[sl] = _prune_slot_candidates(
            sl, by_slot[sl], level, school_id, eff_prio, current_eq_ids.get(sl)
        )

    one_hand_weapons = [
        it for it in by_slot["weapon"] if not is_two_handed_weapon(it.get("base_type"))
    ]
    two_hand_weapons = [
        it for it in by_slot["weapon"] if is_two_handed_weapon(it.get("base_type"))
    ]
    offhands = _prune_slot_candidates(
        "offhand",
        by_slot["offhand"],
        level,
        school_id,
        eff_prio,
        current_eq_ids.get("offhand"),
    )

    candidates: list[tuple[dict[str, dict[str, Any]], CharacterStats]] = []

    # Phương án A: Vũ Khí Chính 1 tay (hoặc trống nếu chưa có) + Vũ Khí Phụ
    pools_1h = dict(common_pools)
    pools_1h["weapon"] = _prune_slot_candidates(
        "weapon",
        one_hand_weapons,
        level,
        school_id,
        eff_prio,
        current_eq_ids.get("weapon"),
        limit=6,
    )
    pools_1h["offhand"] = offhands
    if one_hand_weapons or offhands or not two_hand_weapons:
        candidates.append(
            _optimize_mode_loadout(
                pools_1h, SLOT_IDS, level, school_id, eff_prio, current_eq_ids
            )
        )

    # Phương án B: Vũ Khí Chính Song Thủ (khóa ô Vũ Khí Phụ)
    if two_hand_weapons:
        pools_2h = dict(common_pools)
        pools_2h["weapon"] = _prune_slot_candidates(
            "weapon",
            two_hand_weapons,
            level,
            school_id,
            eff_prio,
            current_eq_ids.get("weapon"),
            limit=6,
        )
        active_2h = ("weapon", "helmet", "armor", "boots", "ring", "necklace")
        candidates.append(
            _optimize_mode_loadout(
                pools_2h, active_2h, level, school_id, eff_prio, current_eq_ids
            )
        )

    best_loadout: dict[str, dict[str, Any]] = {}
    best_stats = aggregate_character_stats(level, school_id, [])
    best_key = (_score_loadout_stats(best_stats, eff_prio), -1)

    for loadout, st in candidates:
        keep_cnt = sum(
            1 for sl, it in loadout.items() if current_eq_ids.get(sl) == str(it["id"])
        )
        key = (_score_loadout_stats(st, eff_prio), keep_cnt)
        if key > best_key:
            best_key = key
            best_loadout = loadout
            best_stats = st

    # Không hạ điểm ưu tiên chỉ để lấp thêm ô trống.
    cur_stats = aggregate_character_stats(level, school_id, current_eq)
    cur_score = _score_loadout_stats(cur_stats, eff_prio)
    best_score = _score_loadout_stats(best_stats, eff_prio)
    if cur_score > best_score or (
        cur_score == best_score and len(current_eq) >= len(best_loadout)
    ):
        return current_eq, cur_stats

    return best_loadout, best_stats
