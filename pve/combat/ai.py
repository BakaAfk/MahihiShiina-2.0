"""AI chiến thuật tự động cho Khiêu Chiến Yêu Vương, Săn Yêu và Hung Thú.

Hỗ trợ đầy đủ:
- Dự đoán chính xác số hành động của địch theo thanh tốc độ 1000 điểm trước lượt kế tiếp
  (không lãng phí Thủ Thế ở lượt Boss chưa ra đòn).
- Dứt điểm ngay khi đủ sát thương hạ gục chắc chắn (tiết kiệm Hồi Huyết Đan & Đại Hoàn Đan).
- Tự động quản lý sinh tồn & dùng vật phẩm (Hồi Huyết Đan miễn phí + Đại Hoàn Đan từ túi `/shop`
  khi `allow_big_potion=True`), ưu tiên hóa giải Bỏng/Cấm hồi máu trước khi uống đan.
- Khắc chế cơ chế từng Yêu Vương (Thụ Yêu, Địa Tinh, Cổ Thạch, Vạn Độc, Tam Đầu, Dung Nham,
  Viêm Ma, Băng Hồn Phản Đòn, Hàn Băng Tam Biến).
- Tối ưu xoay chiêu theo 6 Lưu Phái, 16 Chủ Khí, 8 Phụ Khí, Set 4 món & Pháp Bảo Unique.
"""

from __future__ import annotations

import math
from typing import Any

from pve.abyss import affix_value, enemy_dot_damage
from pve.combat.model import BattleState, Combatant
from pve.data import get_game_data


def _engraving_pct(unit: Combatant, code: str, default_pct: float) -> float:
    if not unit.engraving_codes and not unit.engraving_vals:
        return 0.0
    if code not in unit.engraving_codes and code not in unit.engraving_vals:
        return 0.0
    raw = float(unit.engraving_vals.get(code, default_pct))
    if raw <= 0.0:
        return 0.0
    return raw if raw < 1.0 else (raw / 100.0)


def _refine_level(unit: Combatant, unique_id: str) -> int:
    val = unit.refine_map.get(unique_id)
    if val is None:
        val = unit.refine_map.get(f"unique_{unique_id}", 0)
    return max(0, min(4, int(val)))


def _mythic_param(
    unit: Combatant,
    unique_id: str,
    param_key: str,
    default_base: float,
    default_per_level: float,
) -> float:
    r = _refine_level(unit, unique_id)
    ef = get_game_data().endgame_forge
    ucfg = ((ef.get("mythic_refine") or {}).get("uniques") or {}).get(unique_id) or {}
    base = float((ucfg.get("base") or {}).get(param_key, default_base))
    per_lv = float((ucfg.get("per_level") or {}).get(param_key, default_per_level))
    return base + per_lv * r


def _infer_is_enemy(unit: Combatant) -> bool:
    return bool(
        unit.is_boss
        or (
            unit.school_id is None
            and not unit.effect_codes
            and not unit.engraving_codes
        )
    )


def _is_burning(unit: Combatant) -> bool:
    return any(d.kind == "burn" and d.turns > 0 for d in unit.dots)


def _count_debuffs(unit: Combatant) -> int:
    cnt = 0
    if unit.atk_down_turns > 0:
        cnt += 1
    if unit.def_down_turns > 0:
        cnt += 1
    if unit.spd_down_turns > 0:
        cnt += 1
    if unit.no_heal_turns > 0:
        cnt += 1
    if unit.stunned or unit.frozen:
        cnt += 1
    if unit.silenced_turns > 0:
        cnt += 1
    if any(d.kind == "poison" and d.turns > 0 for d in unit.dots):
        cnt += 1
    if any(d.kind == "burn" and d.turns > 0 for d in unit.dots):
        cnt += 1
    return cnt


def _effective_spd(
    unit: Combatant,
    *,
    extra_spd_down_flat: int = 0,
    extra_spd_down_pct: float = 0.0,
    is_enemy: bool = False,
    abyss_affixes: list[str] | tuple[str, ...] | None = None,
) -> float:
    spd = float(unit.spd + unit.spd_bonus_battle)
    if is_enemy and abyss_affixes and "tat_phong" in abyss_affixes:
        spd += affix_value("tat_phong", "speed")
    if unit.mechanic_code == "han_bang_3_phase":
        mcfg = unit.mechanic_data.get("cfg") or {}
        if unit.cur_hp < unit.max_hp * float(mcfg.get("p3_hp_threshold", 0.25)):
            spd += float(mcfg.get("p3_spd_bonus", 20))

    flat_down = unit.spd_down_flat if unit.spd_down_turns > 0 else 0
    pct_down = unit.spd_down_pct if unit.spd_down_turns > 0 else 0.0
    flat_down = max(flat_down, extra_spd_down_flat)
    pct_down = max(pct_down, extra_spd_down_pct)
    if flat_down > 0:
        spd -= float(flat_down)
    if pct_down > 0:
        spd *= max(0.2, 1.0 - pct_down)
    return max(20.0, spd)


def _effective_player_atk(
    player: Combatant, *, extra_atk_up: float = 0.0, extra_stacks: int = 0
) -> float:
    stack_bonus = 0.0
    if player.school_id in ("vo_phu", "binh_gia"):
        stack_bonus = min(5, player.stacks + extra_stacks) * 0.03
    atk_up = max(player.atk_up_val if player.atk_up_turns > 0 else 0.0, extra_atk_up)
    blood_bonus = 0.0
    if (
        "unique_huyet_ma_dao" in player.effect_codes
        and player.cur_hp < player.max_hp * 0.50
    ):
        blood_bonus = 0.25
    atk_down = player.atk_down_val if player.atk_down_turns > 0 else 0.0
    return max(
        1.0,
        float(player.atk)
        * (1.0 + atk_up + stack_bonus + blood_bonus)
        * (1.0 - atk_down),
    )


def _effective_unit_def(
    unit: Combatant,
    opponent: Combatant | None = None,
    *,
    extra_def_down: float = 0.0,
    extra_def_mult: float = 1.0,
    extra_debuffs: int = 0,
    is_enemy: bool = False,
    abyss_affixes: list[str] | tuple[str, ...] | None = None,
) -> float:
    d = float(unit.def_)
    if unit.school_id == "vo_phu" and unit.cur_hp < unit.max_hp * 0.30:
        d *= 1.30
    if unit.school_id == "binh_gia" and unit.giap_hoan_turns > 0:
        d *= 1.20
    d *= extra_def_mult
    if is_enemy and abyss_affixes and "thiet_giap" in abyss_affixes:
        d *= 1 + affix_value("thiet_giap", "def_pct") / 100

    if unit.mechanic_code == "vo_giap":
        mcfg = unit.mechanic_data.get("cfg") or {}
        if unit.cur_hp < unit.max_hp * float(mcfg.get("hp_threshold", 0.40)):
            d *= float(mcfg.get("def_mult", 0.50))
    elif unit.mechanic_code == "da_dung_nham":
        lava_stacks = int(unit.mechanic_data.get("lava_stacks", 0))
        mcfg = unit.mechanic_data.get("cfg") or {}
        d *= 1.0 + lava_stacks * float(mcfg.get("def_per_crit_pct", 0.05))

    def_down = max(
        unit.def_down_val if unit.def_down_turns > 0 else 0.0, extra_def_down
    )
    if opponent and "unique_thanh_nhan_gioi_xich" in opponent.effect_codes:
        debuffs = min(5, _count_debuffs(unit) + extra_debuffs)
        per_debuff = _mythic_param(
            opponent, "thanh_nhan_gioi_xich", "def_down_per_debuff", 0.04, 0.008
        )
        def_down += per_debuff * debuffs

    d *= max(0.0, 1.0 - min(0.90, def_down))
    return max(0.0, d)


def _estimate_hit_damage(
    attacker: Combatant,
    defender: Combatant,
    mult: float,
    *,
    extra_pen: float = 0.0,
    force_crit: bool = False,
    allow_crit: bool = True,
    conservative_min: bool = False,
    is_skill: bool = False,
    is_basic: bool = False,
    raid_effect: str | None = None,
    raid_params: dict[str, Any] | None = None,
    abyss_affixes: list[str] | tuple[str, ...] | None = None,
    attacker_is_enemy: bool | None = None,
    defender_is_enemy: bool | None = None,
    extra_atk_up: float = 0.0,
    enemy_extra_atk_down: float = 0.0,
    defender_extra_def_down: float = 0.0,
    defender_extra_def_mult: float = 1.0,
    defender_extra_dr: float = 0.0,
) -> float:
    att_enemy = (
        _infer_is_enemy(attacker)
        if attacker_is_enemy is None
        else bool(attacker_is_enemy)
    )
    def_enemy = (
        _infer_is_enemy(defender)
        if defender_is_enemy is None
        else bool(defender_is_enemy)
    )

    if attacker.school_id is not None or (
        not attacker.is_boss and attacker.effect_codes
    ):
        eff_atk = _effective_player_atk(attacker, extra_atk_up=extra_atk_up)
    else:
        atk_up = attacker.atk_up_val if attacker.atk_up_turns > 0 else 0.0
        atk_down = max(
            attacker.atk_down_val if attacker.atk_down_turns > 0 else 0.0,
            enemy_extra_atk_down,
        )
        eff_atk = max(1.0, float(attacker.atk) * (1.0 + atk_up) * (1.0 - atk_down))

    eff_crit = float(attacker.crit)
    if (
        att_enemy
        and abyss_affixes
        and "cuong_bao" in abyss_affixes
        and not attacker.mechanic_data.get("cuong_bao_applied")
    ):
        eff_atk *= 1 + affix_value("cuong_bao", "atk_pct") / 100
        eff_crit = min(100.0, eff_crit + affix_value("cuong_bao", "crit"))

    total_pen = max(0.0, min(1.0, float(attacker.pen) + float(extra_pen)))
    raw_def = _effective_unit_def(
        defender,
        opponent=attacker,
        extra_def_down=defender_extra_def_down,
        extra_def_mult=defender_extra_def_mult,
        is_enemy=def_enemy,
        abyss_affixes=abyss_affixes,
    )
    eff_def = raw_def * (1.0 - total_pen)
    mitigation = eff_def / (eff_def + 100.0 + 10.0 * max(1, int(attacker.level)))

    if conservative_min:
        crit_mult = (float(attacker.cdmg) / 100.0) if force_crit else 1.0
        variance = 0.95
    else:
        if force_crit:
            crit_mult = float(attacker.cdmg) / 100.0
        elif allow_crit:
            c_prob = max(0.0, min(1.0, eff_crit / 100.0))
            crit_mult = 1.0 + c_prob * (float(attacker.cdmg) / 100.0 - 1.0)
        else:
            crit_mult = 1.0
        variance = 1.0

    boss_mult = (1.0 + float(attacker.boss_dmg)) if defender.is_boss else 1.0

    dr_total = float(defender.dr)
    eff_dr_buff = max(
        defender.dr_buff_val if defender.dr_buff_turns > 0 else 0.0, defender_extra_dr
    )
    if eff_dr_buff > 0:
        dr_total = min(0.85, 1.0 - (1.0 - dr_total) * (1.0 - eff_dr_buff))
    if defender.opening_dr_turns > 0:
        dr_total = min(0.85, 1.0 - (1.0 - dr_total) * 0.50)
    if defender.engraving_codes or defender.engraving_vals:
        bat_khuat = _engraving_pct(defender, "lv_bat_khuat", 14.0)
        if bat_khuat > 0 and defender.cur_hp < defender.max_hp * 0.40:
            dr_total = min(0.85, 1.0 - (1.0 - dr_total) * (1.0 - min(0.75, bat_khuat)))

    dmg = (
        eff_atk
        * float(mult)
        * (1.0 - mitigation)
        * crit_mult
        * variance
        * boss_mult
        * (1.0 - dr_total)
    )

    if is_skill and attacker.skill_dmg_pct > 0:
        dmg *= 1.0 + attacker.skill_dmg_pct

    amp = 0.0
    if defender.frozen:
        amp += 0.20
    if defender.mechanic_code == "han_bang_3_phase":
        mcfg = defender.mechanic_data.get("cfg") or {}
        if defender.cur_hp < defender.max_hp * float(mcfg.get("p3_hp_threshold", 0.25)):
            amp += float(mcfg.get("p3_dmg_taken_amp", 0.20))
    if "set_viem_ma_4" in attacker.effect_codes and _is_burning(defender):
        amp += 0.15
    if "unique_liep_sat_quan" in attacker.effect_codes and defender.below_hp_fraction(
        0.30
    ):
        amp += 0.20
    if "unique_xuan_thu_gioi_xich" in attacker.effect_codes:
        amp += 0.10 * _count_debuffs(defender)
    if attacker.engraving_codes or attacker.engraving_vals:
        cuong_cong = _engraving_pct(attacker, "lv_cuong_cong", 11.0)
        if cuong_cong > 0 and attacker.cur_hp > attacker.max_hp * 0.70:
            amp += cuong_cong
        pha_khien = _engraving_pct(attacker, "lv_pha_khien", 27.5)
        if pha_khien > 0 and defender.shield > 0:
            amp += pha_khien
        truy_menh = _engraving_pct(attacker, "lv_truy_menh", 14.0)
        if truy_menh > 0 and defender.below_hp_fraction(0.35):
            amp += truy_menh
    if amp > 0:
        dmg *= 1.0 + amp

    if raid_effect == "basic_attack_halved" and is_basic and not attacker.is_boss:
        dmg *= float((raid_params or {}).get("basic_dmg_mult", 0.50))
    elif raid_effect == "short_burst_6_turns" and not attacker.is_boss:
        dmg *= float((raid_params or {}).get("player_dmg_mult", 1.30))

    return float(max(1, math.floor(dmg) if conservative_min else round(dmg)))


def _predict_enemy_actions(
    state: BattleState,
    *,
    enemy_gauge_pull: int = 0,
    enemy_spd_down_flat: int = 0,
    enemy_spd_down_pct: float = 0.0,
    enemy_stunned: bool = False,
    clear_player_slow: bool = False,
) -> tuple[int, int]:
    """Mô phỏng thanh hành động 1000 điểm để biết địch sẽ hành động bao nhiêu lần trước lượt kế của ta.

    Trả về `(active_hits, total_enemy_turns)` với `active_hits` loại trừ lượt bị Choáng/Đóng Băng.
    """
    p = state.player
    b = state.enemy
    p_spd = (
        max(20.0, float(p.spd + p.spd_bonus_battle))
        if clear_player_slow
        else _effective_spd(p, is_enemy=False, abyss_affixes=state.abyss_affixes)
    )
    b_spd = _effective_spd(
        b,
        extra_spd_down_flat=enemy_spd_down_flat,
        extra_spd_down_pct=enemy_spd_down_pct,
        is_enemy=True,
        abyss_affixes=state.abyss_affixes,
    )
    p_g = int(p.gauge)
    b_g = max(0, int(b.gauge) - int(enemy_gauge_pull))
    p_step = max(1, round(p_spd))
    b_step = max(1, round(b_spd))

    cc_pending = bool(b.stunned or b.frozen or enemy_stunned)
    active_hits = 0
    total_turns = 0

    for _ in range(60):
        if p_g < 1000 and b_g < 1000:
            p_g += p_step
            b_g += b_step
            continue
        if p_g >= b_g and p_g >= 1000:
            break
        if b_g >= 1000:
            b_g -= 1000
            total_turns += 1
            if cc_pending:
                cc_pending = False
            else:
                active_hits += 1
    return active_hits, total_turns


def _passive_followup_damage(
    state: BattleState,
    *,
    conservative_min: bool = False,
    ki_boosted: bool = False,
    revived_mac_puppet: bool = False,
    spawned_temp_puppet: bool = False,
    boosted_puppet_atk: float = 0.0,
) -> float:
    """Sát thương tự động cuối lượt (Phi kiếm Ôn Dưỡng, Khôi Lỗi, Khai Thiên Đao) — không bị phản đòn."""
    gd = get_game_data()
    p = state.player
    b = state.enemy
    total = 0.0

    if p.school_id == "kiem_tu":
        sw_mult = 0.30 if (p.sword_boost_turns > 0 or ki_boosted) else 0.12
        total += _estimate_hit_damage(
            p,
            b,
            sw_mult,
            conservative_min=conservative_min,
            raid_effect=state.raid_effect,
            raid_params=state.raid_params,
            abyss_affixes=state.abyss_affixes,
            attacker_is_enemy=False,
            defender_is_enemy=True,
        )

    alive_puppets = [pup for pup in p.puppets if pup.cur_hp > 0]
    khoi_mult = 1.0 + _engraving_pct(p, "lv_khoi_linh", 22.5)
    has_van_co = "unique_van_co_khoi_ti" in p.effect_codes
    van_co_atk = (
        _mythic_param(p, "van_co_khoi_ti", "puppet_atk_bonus", 0.0, 0.05)
        if has_van_co
        else 0.0
    )

    if revived_mac_puppet and not alive_puppets:
        has_xao_thu = "unique_xao_thu_khoi_ti" in p.effect_codes
        atk_f = (0.55 + (0.30 if has_xao_thu else 0.0) + van_co_atk) * khoi_mult
        pup_pen = 0.0 if has_xao_thu else -p.pen
        total += _estimate_hit_damage(
            p,
            b,
            atk_f,
            extra_pen=pup_pen,
            allow_crit=False,
            conservative_min=conservative_min,
            raid_effect=state.raid_effect,
            raid_params=state.raid_params,
            abyss_affixes=state.abyss_affixes,
            attacker_is_enemy=False,
            defender_is_enemy=True,
        )
    else:
        for pup in alive_puppets:
            pup_pen = 0.0 if pup.inherit_pen else -p.pen
            total += _estimate_hit_damage(
                p,
                b,
                pup.atk_factor + boosted_puppet_atk,
                extra_pen=pup_pen,
                allow_crit=False,
                conservative_min=conservative_min,
                raid_effect=state.raid_effect,
                raid_params=state.raid_params,
                abyss_affixes=state.abyss_affixes,
                attacker_is_enemy=False,
                defender_is_enemy=True,
            )
        if spawned_temp_puppet and not alive_puppets:
            ocfg = gd.offhands["khoi_loi_ti"]["skill"]
            has_xao_thu = "unique_xao_thu_khoi_ti" in p.effect_codes
            extra_atk = (
                float(gd.uniques["xao_thu_khoi_ti"]["puppet_atk_bonus"])
                if has_xao_thu
                else 0.0
            ) + van_co_atk
            pup_pen = 0.0 if has_xao_thu else -p.pen
            total += _estimate_hit_damage(
                p,
                b,
                (float(ocfg["puppet_atk_pct"]) + extra_atk) * khoi_mult,
                extra_pen=pup_pen,
                allow_crit=False,
                conservative_min=conservative_min,
                raid_effect=state.raid_effect,
                raid_params=state.raid_params,
                abyss_affixes=state.abyss_affixes,
                attacker_is_enemy=False,
                defender_is_enemy=True,
            )

    if (
        "unique_khai_thien_dao" in p.effect_codes
        and state.player_turn > 0
        and state.player_turn % 5 == 0
    ):
        kt_mult = _mythic_param(p, "khai_thien_dao", "strike_mult", 4.00, 0.25)
        total += _estimate_hit_damage(
            p,
            b,
            kt_mult,
            extra_pen=1.0,
            is_skill=True,
            conservative_min=conservative_min,
            raid_effect=state.raid_effect,
            raid_params=state.raid_params,
            abyss_affixes=state.abyss_affixes,
            attacker_is_enemy=False,
            defender_is_enemy=True,
        )

    return total


def _estimate_player_action_offense(
    state: BattleState,
    action: str,
    talisman: str | None = None,
    *,
    conservative_min: bool = False,
) -> tuple[float, float, int]:
    """Trả về `(direct_dmg, total_dmg_with_followups, hit_count)` cho một hành động."""
    gd = get_game_data()
    p = state.player
    b = state.enemy

    force_first_crit = (
        p.first_attack and p.school_id == "kiem_tu"
    ) or p.guaranteed_crit_next
    direct = 0.0
    hits_n = 0
    ki_boosted = False
    revived_mac = False
    spawned_pup = False
    boost_pup = 0.0

    if action == "basic":
        direct += _estimate_hit_damage(
            p,
            b,
            1.0,
            force_crit=force_first_crit,
            is_basic=True,
            conservative_min=conservative_min,
            raid_effect=state.raid_effect,
            raid_params=state.raid_params,
            abyss_affixes=state.abyss_affixes,
            attacker_is_enemy=False,
            defender_is_enemy=True,
        )
        hits_n = 1
        if p.double_basic_mult > 0:
            direct += _estimate_hit_damage(
                p,
                b,
                p.double_basic_mult,
                is_basic=True,
                conservative_min=conservative_min,
                raid_effect=state.raid_effect,
                raid_params=state.raid_params,
                abyss_affixes=state.abyss_affixes,
                attacker_is_enemy=False,
                defender_is_enemy=True,
            )
            hits_n += 1
        if "unique_hu_vo_song_kiem" in p.effect_codes:
            second_mult = _mythic_param(
                p, "hu_vo_song_kiem", "second_hit_mult", 0.50, 0.06
            )
            direct += _estimate_hit_damage(
                p,
                b,
                second_mult,
                is_basic=True,
                conservative_min=conservative_min,
                raid_effect=state.raid_effect,
                raid_params=state.raid_params,
                abyss_affixes=state.abyss_affixes,
                attacker_is_enemy=False,
                defender_is_enemy=True,
            )
            hits_n += 1
        if "unique_ba_vuong_thuong" in p.effect_codes and p.stacks >= 3:
            direct += _estimate_hit_damage(
                p,
                b,
                0.40,
                is_basic=True,
                conservative_min=conservative_min,
                raid_effect=state.raid_effect,
                raid_params=state.raid_params,
                abyss_affixes=state.abyss_affixes,
                attacker_is_enemy=False,
                defender_is_enemy=True,
            )
            hits_n += 1

    elif action == "weapon_skill" and p.weapon_id is not None:
        s_cfg = gd.weapons[p.weapon_id]["skill"]
        hits = [float(x) for x in s_cfg["hits"]]
        pen = float(s_cfg.get("pen", 0.0))
        fifth_shot = ("unique_thien_co_no" in p.effect_codes) and (
            p.weapon_id == "co_quan_no"
        )
        for idx, mult in enumerate(hits):
            fc = (idx == 0 and force_first_crit) or (idx == 4 and fifth_shot)
            h_pen = max(pen, 0.50) if (idx == 4 and fifth_shot) else pen
            direct += _estimate_hit_damage(
                p,
                b,
                mult,
                extra_pen=h_pen,
                force_crit=fc,
                is_skill=True,
                conservative_min=conservative_min,
                raid_effect=state.raid_effect,
                raid_params=state.raid_params,
                abyss_affixes=state.abyss_affixes,
                attacker_is_enemy=False,
                defender_is_enemy=True,
            )
        hits_n = len(hits)
        if "unique_tinh_ha_phu_but" in p.effect_codes:
            cur_hp_pct = _mythic_param(p, "tinh_ha_phu_but", "cur_hp_pct", 0.15, 0.015)
            max_atk_cap = _mythic_param(p, "tinh_ha_phu_but", "max_atk_cap", 3.00, 0.30)
            rem_hp = max(0.0, float(b.cur_hp) - max(0.0, direct - b.shield))
            bonus_raw = rem_hp * cur_hp_pct
            if b.is_boss:
                bonus_raw = min(bonus_raw, _effective_player_atk(p) * max_atk_cap)
            if bonus_raw > 0:
                direct += max(
                    1.0,
                    float(
                        math.floor(bonus_raw) if conservative_min else round(bonus_raw)
                    ),
                )

    elif action == "signature":
        if p.school_id == "kiem_tu":
            direct = _estimate_hit_damage(
                p,
                b,
                2.20,
                extra_pen=0.30,
                force_crit=force_first_crit or p.first_attack,
                is_skill=True,
                conservative_min=conservative_min,
                raid_effect=state.raid_effect,
                raid_params=state.raid_params,
                abyss_affixes=state.abyss_affixes,
                attacker_is_enemy=False,
                defender_is_enemy=True,
            )
            hits_n = 1
            ki_boosted = True
        elif p.school_id == "vo_phu":
            hits = [0.70, 0.90, 1.10] + ([1.30] if p.stacks >= 4 else [])
            for idx, mult in enumerate(hits):
                direct += _estimate_hit_damage(
                    p,
                    b,
                    mult,
                    force_crit=(idx == 0 and force_first_crit),
                    is_skill=True,
                    conservative_min=conservative_min,
                    raid_effect=state.raid_effect,
                    raid_params=state.raid_params,
                    abyss_affixes=state.abyss_affixes,
                    attacker_is_enemy=False,
                    defender_is_enemy=True,
                )
            hits_n = len(hits)
        elif p.school_id == "phu_luc":
            if talisman == "loi":
                direct = _estimate_hit_damage(
                    p,
                    b,
                    2.40,
                    extra_pen=0.25,
                    force_crit=force_first_crit,
                    is_skill=True,
                    conservative_min=conservative_min,
                    raid_effect=state.raid_effect,
                    raid_params=state.raid_params,
                    abyss_affixes=state.abyss_affixes,
                    attacker_is_enemy=False,
                    defender_is_enemy=True,
                )
                hits_n = 1
            elif talisman == "cam":
                direct = _estimate_hit_damage(
                    p,
                    b,
                    1.00,
                    force_crit=force_first_crit,
                    is_skill=True,
                    conservative_min=conservative_min,
                    raid_effect=state.raid_effect,
                    raid_params=state.raid_params,
                    abyss_affixes=state.abyss_affixes,
                    attacker_is_enemy=False,
                    defender_is_enemy=True,
                )
                hits_n = 1
        elif p.school_id == "nho_gia":
            direct = _estimate_hit_damage(
                p,
                b,
                2.00,
                force_crit=force_first_crit,
                is_skill=True,
                conservative_min=conservative_min,
                raid_effect=state.raid_effect,
                raid_params=state.raid_params,
                abyss_affixes=state.abyss_affixes,
                attacker_is_enemy=False,
                defender_is_enemy=True,
            )
            hits_n = 1
        elif p.school_id == "mac_gia":
            revived_mac = True

    elif action == "offhand_skill" and p.offhand_id is not None:
        s_cfg = gd.offhands[p.offhand_id]["skill"]
        stype = str(s_cfg["type"])
        if stype in ("dmg", "stun", "debuff"):
            hits = [float(x) for x in s_cfg["hits"]]
            for idx, mult in enumerate(hits):
                direct += _estimate_hit_damage(
                    p,
                    b,
                    mult,
                    force_crit=(idx == 0 and force_first_crit),
                    is_skill=True,
                    conservative_min=conservative_min,
                    raid_effect=state.raid_effect,
                    raid_params=state.raid_params,
                    abyss_affixes=state.abyss_affixes,
                    attacker_is_enemy=False,
                    defender_is_enemy=True,
                )
            hits_n = len(hits)
        elif stype == "puppet":
            alive = [pup for pup in p.puppets if pup.cur_hp > 0]
            if alive:
                boost_pup = float(s_cfg.get("boost_existing_atk_pct", 0.15))
            else:
                spawned_pup = True

    followup = _passive_followup_damage(
        state,
        conservative_min=conservative_min,
        ki_boosted=ki_boosted,
        revived_mac_puppet=revived_mac,
        spawned_temp_puppet=spawned_pup,
        boosted_puppet_atk=boost_pup,
    )
    return direct, direct + followup, hits_n


def _estimate_incoming_hp_loss(
    state: BattleState,
    enemy_hits: int,
    *,
    guarding: bool = False,
    extra_shield: int = 0,
    extra_dr: float = 0.0,
    extra_def_mult: float = 1.0,
    puppet_fort: bool = False,
    revive_mac_puppet: bool = False,
    spawn_temp_puppet: bool = False,
    enemy_extra_atk_down: float = 0.0,
    clear_player_dots: bool = False,
    boss_shield_broken: bool = False,
    boss_bomb_disarmed: bool = False,
    safety_mult: float = 1.0,
) -> tuple[float, bool, float]:
    """Ước tính lượng Sinh Lực mất đi trước lượt kế tiếp của người chơi.

    Trả về `(peak_hp_loss, has_charge_hit, raw_unmitigated_hit_dmg)`:
    - `peak_hp_loss`: đỉnh tổn thất SL (tính cả trường hợp chết trước khi hồi máu đầu lượt sau, hoặc chết vì Độc/Bỏng).
    - `has_charge_hit`: liệu có đòn Tụ Lực thực sự giáng xuống trong cửa sổ này không.
    - `raw_unmitigated_hit_dmg`: tổng sát thương thô từ đòn đánh trực tiếp của địch (trước Thủ Thế/Khôi Lỗi/Khiên).
    """
    gd = get_game_data()
    p = state.player
    b = state.enemy
    charge_every = int(gd.bosses_cfg["charge_every_actions"])

    # Thánh Nhân Giới Xích gây Câm Lặng 1 lượt ở cuối mỗi lượt thứ 5 của người chơi
    silenced_turns = b.silenced_turns
    if (
        "unique_thanh_nhan_gioi_xich" in p.effect_codes
        and state.player_turn > 0
        and state.player_turn % 5 == 0
    ):
        silenced_turns = max(silenced_turns, 1)

    sim_shield = max(p.shield, int(extra_shield))
    alive_pups = [pup for pup in p.puppets if pup.cur_hp > 0]
    pup_hp = 0
    pup_share = 0.0
    if alive_pups:
        lead = alive_pups[0]
        pup_hp = int(lead.cur_hp)
        pup_share = (
            float(lead.fort_share)
            if (puppet_fort or lead.fort_turns > 0)
            else float(lead.share)
        )
    elif revive_mac_puppet:
        khoi_mult = 1.0 + _engraving_pct(p, "lv_khoi_linh", 22.5)
        pup_max = max(1, round(p.max_hp * 0.40 * khoi_mult))
        pup_hp = max(1, round(pup_max * 0.50))
        pup_share = 0.60
    elif spawn_temp_puppet:
        ocfg = gd.offhands["khoi_loi_ti"]["skill"]
        khoi_mult = 1.0 + _engraving_pct(p, "lv_khoi_linh", 22.5)
        pup_hp = max(1, round(p.max_hp * float(ocfg["puppet_hp_pct"]) * khoi_mult))
        pup_share = float(ocfg["puppet_share"])

    def _absorb(raw: float, *, can_guard: bool = True) -> float:
        nonlocal pup_hp, sim_shield
        d = max(0.0, raw)
        if guarding and can_guard:
            d *= 0.50
        if pup_hp > 0 and pup_share > 0:
            shared = min(float(pup_hp), round(d * pup_share))
            pup_hp -= int(shared)
            d = max(0.0, d - shared)
        if sim_shield > 0 and d > 0:
            ab = min(float(sim_shield), d)
            sim_shield -= int(ab)
            d = max(0.0, d - ab)
        return d

    enemy_hp_sim = float(b.cur_hp)
    enemy_dot_per_turn = enemy_dot_damage(
        sum(d.damage for d in b.dots if d.turns > 0), state.abyss_affixes
    )
    hp_loss_enemy = 0.0
    raw_direct_total = 0.0
    has_charge = False
    sim_act_no = int(b.actions_taken)
    sim_bomb_timer = (
        int(b.mechanic_data.get("bomb_timer", 0)) if not boss_bomb_disarmed else 0
    )
    sim_shield_timer = (
        int(b.mechanic_data.get("shield_timer", 0))
        if (
            b.mechanic_code == "viem_thuan"
            and b.mechanic_data.get("shield_active")
            and b.shield > 0
            and not boss_shield_broken
        )
        else 0
    )

    for _ in range(max(0, int(enemy_hits))):
        # Độc/Bỏng trên boss chạy TRƯỚC khi boss ra đòn; nếu boss chết vì DoT thì không đánh nữa
        if enemy_dot_per_turn > 0 and state.mode != "raid":
            enemy_hp_sim -= enemy_dot_per_turn
            if enemy_hp_sim <= 0:
                break

        was_sil = silenced_turns > 0
        if silenced_turns > 0:
            silenced_turns -= 1
        if not was_sil:
            sim_act_no += 1

        if b.mechanic_code == "thuoc_no_hen_gio" and not was_sil and sim_bomb_timer > 0:
            sim_bomb_timer -= 1
            if sim_bomb_timer == 0:
                mcfg = b.mechanic_data.get("cfg") or {}
                exp_d = max(
                    1.0,
                    round(p.max_hp * float(mcfg.get("explode_player_hp_pct", 0.30))),
                )
                hp_loss_enemy += _absorb(exp_d, can_guard=True)

        if b.mechanic_code == "viem_thuan" and not was_sil and sim_shield_timer > 0:
            sim_shield_timer -= 1
            if sim_shield_timer == 0:
                mcfg = b.mechanic_data.get("cfg") or {}
                exp_d = max(
                    1.0,
                    round(p.max_hp * float(mcfg.get("explode_player_hp_pct", 0.60))),
                )
                hp_loss_enemy += _absorb(exp_d, can_guard=True)

        is_charge = (
            b.is_boss
            and (not was_sil)
            and (sim_act_no > 0)
            and (sim_act_no % charge_every == 0)
        )
        if is_charge:
            has_charge = True
        mult = float(gd.bosses_cfg["charge_mult"]) if is_charge else 1.0
        if state.player_turn >= state.enrage_turn:
            if state.player_turn >= int(gd.bosses_cfg["default_enrage_turn"]):
                mult *= float(gd.bosses_cfg["enrage_atk_mult"])
            else:
                mult *= float(
                    b.mechanic_data.get(
                        "enrage_atk_mult", gd.bosses_cfg["enrage_atk_mult"]
                    )
                )

        if b.mechanic_code == "lang_hong":
            mcfg = b.mechanic_data.get("cfg") or {}
            stacks = int(b.mechanic_data.get("howl_stacks", 0))
            if sim_act_no > 0 and sim_act_no % int(mcfg.get("every_actions", 3)) == 0:
                stacks = min(int(mcfg.get("max_stacks", 3)), stacks + 1)
            mult *= 1.0 + stacks * float(mcfg.get("atk_bonus_pct", 0.10))
        elif b.mechanic_code == "vo_giap":
            mcfg = b.mechanic_data.get("cfg") or {}
            if b.cur_hp < b.max_hp * float(mcfg.get("hp_threshold", 0.40)):
                mult *= 1.0 + float(mcfg.get("atk_bonus_pct", 0.30))
        elif b.mechanic_code == "han_bang_3_phase":
            mcfg = b.mechanic_data.get("cfg") or {}
            if b.cur_hp < b.max_hp * float(mcfg.get("p3_hp_threshold", 0.25)):
                mult *= 1.0 + float(mcfg.get("p3_atk_bonus_pct", 0.40))

        raw_hit = _estimate_hit_damage(
            b,
            p,
            mult,
            abyss_affixes=state.abyss_affixes,
            attacker_is_enemy=True,
            defender_is_enemy=False,
            enemy_extra_atk_down=enemy_extra_atk_down,
            defender_extra_def_mult=extra_def_mult,
            defender_extra_dr=extra_dr,
        )
        raw_hit *= safety_mult
        raw_direct_total += raw_hit
        hp_loss_enemy += _absorb(raw_hit, can_guard=True)

        if b.mechanic_code == "tam_dau":
            extra_heads = int(b.mechanic_data.get("extra_heads", 0))
            if extra_heads > 0:
                mcfg = b.mechanic_data.get("cfg") or {}
                h_mult = float(mcfg.get("extra_head_mult", 0.30))
                sub_raw = (
                    _estimate_hit_damage(
                        b,
                        p,
                        h_mult,
                        abyss_affixes=state.abyss_affixes,
                        attacker_is_enemy=True,
                        defender_is_enemy=False,
                        enemy_extra_atk_down=enemy_extra_atk_down,
                        defender_extra_def_mult=extra_def_mult,
                        defender_extra_dr=extra_dr,
                    )
                    * safety_mult
                )
                for _h in range(extra_heads):
                    raw_direct_total += sub_raw
                    hp_loss_enemy += _absorb(sub_raw, can_guard=True)

    # Thiên Kiếp Lôi Kiếp cuối lượt 3, 6, 9, ...
    if (
        "loi_kiep" in state.abyss_affixes
        and state.player_turn > 0
        and state.player_turn % 3 == 0
    ):
        hp_loss_enemy += _absorb(
            max(1.0, round(p.max_hp * affix_value("loi_kiep", "hp_pct") / 100)),
            can_guard=True,
        )

    # Đầu lượt kế của ta: hồi máu -> Độc/Bỏng (chạy theo thứ tự đó)
    next_dots = (
        0.0
        if clear_player_dots
        else float(sum(d.damage for d in p.dots if d.turns > 0))
    )
    regen_pct = (
        p.regen
        + (0.02 if p.school_id == "nho_gia" else 0.0)
        + (0.03 if "set_thu_linh_4" in p.effect_codes else 0.0)
    )
    lv_hoi = _engraving_pct(p, "lv_linh_van_hoi", 6.0)
    if lv_hoi > 0 and ((state.player_turn + 1) % 3 == 0):
        regen_pct += lv_hoi
    next_heal_mult = 1.0 if clear_player_dots else (0.5 if _is_burning(p) else 1.0)
    if "huyet_kho" in state.abyss_affixes:
        next_heal_mult *= 1 - affix_value("huyet_kho", "reduction") / 100
    next_regen = (
        0.0
        if (p.no_heal_turns > 1 or regen_pct <= 0)
        else (p.max_hp * regen_pct * next_heal_mult)
    )

    loss_after_dots = max(0.0, hp_loss_enemy - next_regen + next_dots)
    peak_loss = max(hp_loss_enemy, loss_after_dots)
    return peak_loss, has_charge, raw_direct_total


def _estimate_reflect_self_loss(
    state: BattleState,
    direct_dmg: float,
    *,
    is_basic: bool = False,
) -> float:
    """Sát thương phản đòn tự chịu vào Sinh Lực khi đánh vào địch đang bật Phản Đòn hoặc Thiên Kiếp Phản Chấn."""
    p = state.player
    b = state.enemy
    ref_rate = 0.0
    if b.reflect_turns > 0 and b.reflect_val > 0:
        ref_rate += b.reflect_val
    if is_basic and "phan_chan" in state.abyss_affixes:
        ref_rate += affix_value("phan_chan", "reflect_pct") / 100
    if ref_rate <= 0 or direct_dmg <= 0:
        return 0.0
    ref_raw = max(1.0, round(direct_dmg * ref_rate))
    alive_pups = [pup for pup in p.puppets if pup.cur_hp > 0]
    if alive_pups:
        lead = alive_pups[0]
        share = lead.fort_share if lead.fort_turns > 0 else lead.share
        shared = min(float(lead.cur_hp), round(ref_raw * share))
        ref_raw = max(0.0, ref_raw - shared)
    if p.shield > 0:
        ref_raw = max(0.0, ref_raw - p.shield)
    return ref_raw


def _next_boss_action_can_cc(state: BattleState) -> bool:
    """Kiểm tra đòn kế tiếp của Boss có khả năng gây Choáng/Đóng Băng không."""
    b = state.enemy
    if b.silenced_turns > 0:
        return False
    next_act = b.actions_taken + 1
    mcfg = b.mechanic_data.get("cfg") or {}
    if b.mechanic_code == "hut_linh_moc":
        return b.cur_hp < b.max_hp * float(mcfg.get("root_hp_threshold", 0.50)) and (
            next_act % int(mcfg.get("root_every_actions", 4)) == 0
        )
    if b.mechanic_code == "han_bang_3_phase":
        return b.cur_hp < b.max_hp * float(mcfg.get("p2_hp_threshold", 0.60)) and (
            next_act % int(mcfg.get("p2_freeze_every_actions", 5)) == 0
        )
    return False


def _tam_dau_approaching_threshold(state: BattleState, approx_hit_dmg: float) -> bool:
    b = state.enemy
    if b.mechanic_code != "tam_dau" or _is_burning(b):
        return False
    mcfg = b.mechanic_data.get("cfg") or {}
    thresholds = [float(x) for x in (mcfg.get("thresholds") or [0.6667, 0.3333])]
    passed = set(b.mechanic_data.get("passed_thresholds") or [])
    cur_ratio = b.cur_hp / max(1, b.max_hp)
    after_ratio = max(0.0, b.cur_hp - approx_hit_dmg) / max(1, b.max_hp)
    for idx, th in enumerate(thresholds):
        if idx not in passed and cur_ratio > th and (after_ratio <= th + 0.08):
            return True
    return False


def choose_ai_action(
    state: BattleState,
    *,
    allow_big_potion: bool = False,
) -> tuple[str, str | None]:
    """Chọn hành động tối ưu cho lượt hiện tại của người chơi.

    Tham số:
    - `allow_big_potion`: cho phép AI tự động dùng **Đại Hoàn Đan** (`"big_potion"`) trong
      Khiêu Chiến Yêu Vương khi người chơi có vật phẩm trong túi `/shop` và tình huống thực sự cần.
    """
    gd = get_game_data()
    p = state.player
    b = state.enemy

    off_cfg = (
        gd.offhands.get(p.offhand_id) if (p.offhand_id and not p.two_handed) else None
    )
    off_type = str(off_cfg["skill"]["type"]) if off_cfg else None
    w_cfg = (
        gd.weapons.get(p.weapon_id)
        if (p.weapon_id and p.weapon_id in gd.weapons)
        else None
    )
    w_skill = w_cfg["skill"] if w_cfg else None

    weapon_ready = w_cfg is not None and p.weapon_cd == 0
    offhand_ready = off_cfg is not None and p.offhand_cd == 0

    can_heal = p.no_heal_turns == 0
    is_burning = _is_burning(p)
    heal_mult = 0.5 if is_burning else 1.0
    if "huyet_kho" in state.abyss_affixes:
        heal_mult *= 1 - affix_value("huyet_kho", "reduction") / 100
    heal_potion = round(p.max_hp * 0.30 * heal_mult) if can_heal else 0
    heal_big = round(p.max_hp * 0.50 * heal_mult) if can_heal else 0
    heal_guard = round(p.max_hp * 0.05 * heal_mult) if can_heal else 0

    can_potion = p.potions_left > 0 and can_heal
    can_big_potion = (
        state.mode in ("boss", "abyss")
        and allow_big_potion
        and (not p.big_potion_used)
        and can_heal
    )

    hp_ratio = p.cur_hp / max(1, p.max_hp)
    missing_hp = max(0, p.max_hp - p.cur_hp)
    enemy_eff_hp = float(b.cur_hp + b.shield)

    # Danh sách hành động tấn công khả dụng để kiểm tra dứt điểm và tính sát thương
    offensive_candidates: list[tuple[str, str | None]] = [("basic", None)]
    if weapon_ready:
        offensive_candidates.append(("weapon_skill", None))
    if p.school_id in ("kiem_tu", "vo_phu", "nho_gia") and p.sig_cd == 0:
        offensive_candidates.append(("signature", None))
    elif p.school_id == "phu_luc" and p.talisman_cd == 0:
        if p.talismans.get("loi", 0) > 0:
            offensive_candidates.append(("signature", "loi"))
        if p.talismans.get("cam", 0) > 0:
            offensive_candidates.append(("signature", "cam"))
    if offhand_ready and off_type in ("dmg", "stun", "debuff"):
        offensive_candidates.append(("offhand_skill", None))

    # Cache ước lượng sát thương trong cùng 1 lượt để giảm tính toán lặp lại
    offense_cache: dict[tuple[str, str | None, bool], tuple[float, float, int]] = {}

    def _offense(
        act: str, param: str | None = None, *, conservative_min: bool = False
    ) -> tuple[float, float, int]:
        key = (act, param, conservative_min)
        val = offense_cache.get(key)
        if val is None:
            val = _estimate_player_action_offense(
                state, act, param, conservative_min=conservative_min
            )
            offense_cache[key] = val
        return val

    # =========================================================================
    # (0) DỨT ĐIỂM CHẮC CHẮN — Không bao giờ thủ thế hay uống đan khi 1 đòn hạ gục boss!
    # =========================================================================
    if state.mode != "raid":
        lethal_options: list[tuple[int, float, str, str | None]] = []
        for act, param in offensive_candidates:
            min_dir, min_tot, hits_n = _offense(act, param, conservative_min=True)
            if min_tot >= enemy_eff_hp:
                # Kiểm tra an toàn phản đòn: nếu đánh nhiều hit mà hit đầu bị phản chết thì không an toàn
                ref_loss = _estimate_reflect_self_loss(
                    state, min_dir, is_basic=(act == "basic")
                )
                if hits_n > 1 and ref_loss >= p.cur_hp:
                    continue
                if min_dir < enemy_eff_hp and ref_loss >= p.cur_hp:
                    continue
                # Ưu tiên đánh thường hoặc kỹ năng không tốn tài nguyên lớn, ít tự hại nhất
                prio = (
                    0
                    if act == "basic"
                    else (
                        1
                        if act == "offhand_skill"
                        else (2 if act == "weapon_skill" else 3)
                    )
                )
                lethal_options.append((prio, ref_loss, act, param))
        if lethal_options:
            lethal_options.sort(key=lambda x: (x[1] >= p.cur_hp, x[0], x[1]))
            _, _, best_act, best_param = lethal_options[0]
            return best_act, best_param

    # =========================================================================
    # Dự đoán chính xác lượt hành động sắp tới của địch & mức đe dọa thực tế
    # =========================================================================
    enemy_hits, _ = _predict_enemy_actions(state)
    exp_loss_base, has_charge_now, raw_direct_base = _estimate_incoming_hp_loss(
        state, enemy_hits, safety_mult=1.0
    )
    worst_loss_base, _, _ = _estimate_incoming_hp_loss(
        state, enemy_hits, safety_mult=1.10 if has_charge_now else 1.07
    )

    # Trạng thái DPS khẩn cấp (Viêm Thuẫn / Thuốc Nổ Hẹn Giờ / Cuồng Nộ sắp hết lượt)
    viem_shield_up = (
        b.mechanic_code == "viem_thuan"
        and bool(b.mechanic_data.get("shield_active"))
        and b.shield > 0
    )
    bomb_armed = (
        b.mechanic_code == "thuoc_no_hen_gio"
        and int(b.mechanic_data.get("bomb_timer", 0)) > 0
    )
    dps_race = (
        viem_shield_up
        or bomb_armed
        or (
            state.mode in ("boss", "abyss")
            and state.player_turn >= state.max_player_turns - 4
        )
    )

    # Kiểm tra Lôi Âm Song Chùy: 100% Choáng khi địch có khiên (chưa miễn CC)
    guaranteed_stun_weapon = (
        weapon_ready
        and p.weapon_id == "song_chuy"
        and "unique_loi_am_song_chuy" in p.effect_codes
        and b.shield > 0
        and b.cc_immune_turns == 0
    )
    # Kiểm tra Thiết Phi Trảo có đẩy lùi hẳn lượt đánh của địch sang sau lượt kế của ta không
    gauge_pull_delays_boss = False
    if weapon_ready and w_skill and w_skill.get("gauge_pull") and enemy_hits >= 1:
        hits_after_pull, _ = _predict_enemy_actions(
            state, enemy_gauge_pull=int(w_skill["gauge_pull"])
        )
        gauge_pull_delays_boss = hits_after_pull < enemy_hits

    # =========================================================================
    # (1) TỊNH HÓA (Như Ý) TRƯỚC KHI HỒI MÁU hoặc KHI BỊ HIỆU ỨNG XẤU / SẮP BỊ KHỐNG CHẾ
    # =========================================================================
    if offhand_ready and off_type == "cleanse":
        loss_if_cleanse, _, _ = _estimate_incoming_hp_loss(
            state, enemy_hits, clear_player_dots=True, safety_mult=1.07
        )
        safe_to_cleanse = (p.cur_hp - loss_if_cleanse) > 0
        has_bad_debuff = bool(
            p.dots
            or p.spd_down_turns > 0
            or p.atk_down_turns > 0
            or p.def_down_turns > 0
            or p.no_heal_turns > 0
        )
        # Bị Bỏng (giảm 50% hồi máu) hoặc Cấm hồi máu mà sắp cần hồi -> giải ngay trước khi uống đan!
        if (
            safe_to_cleanse
            and (is_burning or p.no_heal_turns > 0)
            and (hp_ratio < 0.65 or p.no_heal_turns > 0)
        ):
            return "offhand_skill", None
        # Bị hiệu ứng xấu nặng (nhiều tầng độc, giảm Tốc/Công/Thủ) hoặc sắp ăn đòn khống chế của Boss;
        # tránh lãng phí Như Ý đúng lúc Boss Tụ Lực gây sát thương chí mạng
        if (
            safe_to_cleanse
            and (
                has_bad_debuff
                or (
                    enemy_hits >= 1
                    and p.cc_immune_turns == 0
                    and _next_boss_action_can_cc(state)
                )
            )
            and not (has_charge_now and loss_if_cleanse >= p.cur_hp * 0.85)
        ):
            return "offhand_skill", None

    # =========================================================================
    # (2) PHÒNG THỦ & HỒI PHỤC SINH TỒN (Hồi Huyết Đan + Đại Hoàn Đan + Kỹ năng phòng thủ)
    # =========================================================================
    def _eval_survival_candidates() -> list[dict[str, Any]]:
        """Đánh giá mọi phương án giúp sống sót / giảm tổn thất cho lượt hiện tại."""
        cands: list[dict[str, Any]] = []

        def _push(
            act: str,
            param: str | None,
            hp_after_worst: float,
            hp_after_exp: float,
            *,
            kind: str,
            bonus: float = 0.0,
        ) -> None:
            cands.append(
                {
                    "act": act,
                    "param": param,
                    "hp_worst": hp_after_worst,
                    "hp_exp": hp_after_exp,
                    "kind": kind,
                    "bonus": bonus,
                }
            )

        # 2.1. Ngắt đòn / đẩy lùi đòn Boss bằng Binh Khí Kỹ (vừa an toàn vừa gây sát thương!)
        if guaranteed_stun_weapon and enemy_hits >= 1:
            hits_st, _ = _predict_enemy_actions(state, enemy_stunned=True)
            wl, _, _ = _estimate_incoming_hp_loss(state, hits_st, safety_mult=1.08)
            el, _, _ = _estimate_incoming_hp_loss(state, hits_st, safety_mult=1.0)
            w_dir, _, _ = _offense("weapon_skill", None)
            ref_l = _estimate_reflect_self_loss(state, w_dir)
            _push(
                "weapon_skill",
                None,
                p.cur_hp - wl - ref_l,
                p.cur_hp - el - ref_l,
                kind="free_offense",
                bonus=300.0,
            )

        if gauge_pull_delays_boss and w_skill:
            hits_pl, _ = _predict_enemy_actions(
                state, enemy_gauge_pull=int(w_skill["gauge_pull"])
            )
            wl, _, _ = _estimate_incoming_hp_loss(state, hits_pl, safety_mult=1.08)
            el, _, _ = _estimate_incoming_hp_loss(state, hits_pl, safety_mult=1.0)
            w_dir, _, _ = _offense("weapon_skill", None)
            ref_l = _estimate_reflect_self_loss(state, w_dir)
            _push(
                "weapon_skill",
                None,
                p.cur_hp - wl - ref_l,
                p.cur_hp - el - ref_l,
                kind="free_offense",
                bonus=260.0,
            )

        # 2.2. Binh Khí Kỹ vừa đánh vừa hồi máu / giảm Công địch (Đại Đao, Cổ Cầm, Trường Côn, Giới Xích)
        if (
            weapon_ready
            and w_skill
            and (
                w_skill.get("heal_dmg_pct")
                or w_skill.get("heal_hp_pct")
                or w_skill.get("atk_down")
            )
        ):
            w_dir, _, _ = _offense("weapon_skill", None)
            ref_l = _estimate_reflect_self_loss(state, w_dir)
            heal_w = 0.0
            if can_heal:
                if w_skill.get("heal_dmg_pct"):
                    heal_w += w_dir * float(w_skill["heal_dmg_pct"]) * heal_mult
                if w_skill.get("heal_hp_pct"):
                    heal_w += p.max_hp * float(w_skill["heal_hp_pct"]) * heal_mult
            atk_dn = float(w_skill.get("atk_down", 0.0))
            wl, _, _ = _estimate_incoming_hp_loss(
                state, enemy_hits, enemy_extra_atk_down=atk_dn, safety_mult=1.08
            )
            el, _, _ = _estimate_incoming_hp_loss(
                state, enemy_hits, enemy_extra_atk_down=atk_dn, safety_mult=1.0
            )
            hp_post_heal = min(float(p.max_hp), p.cur_hp + heal_w - ref_l)
            _push(
                "weapon_skill",
                None,
                hp_post_heal - wl,
                hp_post_heal - el,
                kind="free_offense",
                bonus=180.0,
            )

        # 2.3. Kỹ năng phòng thủ miễn phí (Thần Thông / Phụ Khí)
        if p.school_id == "binh_gia" and p.sig_cd == 0:
            sh = max(1, round(p.max_hp * 0.30))
            wl, _, _ = _estimate_incoming_hp_loss(
                state,
                enemy_hits,
                extra_shield=sh,
                extra_def_mult=1.20,
                safety_mult=1.08,
            )
            el, _, _ = _estimate_incoming_hp_loss(
                state, enemy_hits, extra_shield=sh, extra_def_mult=1.20, safety_mult=1.0
            )
            _push(
                "signature",
                None,
                p.cur_hp - wl,
                p.cur_hp - el,
                kind="free_def",
                bonus=140.0,
            )

        if (
            p.school_id == "phu_luc"
            and p.talisman_cd == 0
            and p.talismans.get("kim", 0) > 0
        ):
            sh = max(1, round(p.max_hp * 0.25))
            wl, _, _ = _estimate_incoming_hp_loss(
                state, enemy_hits, extra_shield=sh, extra_dr=0.20, safety_mult=1.08
            )
            el, _, _ = _estimate_incoming_hp_loss(
                state, enemy_hits, extra_shield=sh, extra_dr=0.20, safety_mult=1.0
            )
            _push(
                "signature",
                "kim",
                p.cur_hp - wl,
                p.cur_hp - el,
                kind="free_def",
                bonus=135.0,
            )

        if p.school_id == "mac_gia" and p.sig_cd == 0:
            has_alive_pup = any(pup.cur_hp > 0 for pup in p.puppets)
            wl, _, _ = _estimate_incoming_hp_loss(
                state,
                enemy_hits,
                puppet_fort=True,
                revive_mac_puppet=not has_alive_pup,
                safety_mult=1.08,
            )
            el, _, _ = _estimate_incoming_hp_loss(
                state,
                enemy_hits,
                puppet_fort=True,
                revive_mac_puppet=not has_alive_pup,
                safety_mult=1.0,
            )
            _push(
                "signature",
                None,
                p.cur_hp - wl,
                p.cur_hp - el,
                kind="free_def",
                bonus=135.0,
            )

        if offhand_ready and off_cfg:
            os_cfg = off_cfg["skill"]
            if off_type == "shield":
                sh = max(1, round(p.max_hp * float(os_cfg["shield_hp_pct"])))
                wl, _, _ = _estimate_incoming_hp_loss(
                    state, enemy_hits, extra_shield=sh, safety_mult=1.08
                )
                el, _, _ = _estimate_incoming_hp_loss(
                    state, enemy_hits, extra_shield=sh, safety_mult=1.0
                )
                sh_bonus = (
                    145.0 if "unique_tran_quoc_than_thuan" in p.effect_codes else 125.0
                )
                _push(
                    "offhand_skill",
                    None,
                    p.cur_hp - wl,
                    p.cur_hp - el,
                    kind="free_def",
                    bonus=sh_bonus,
                )
            elif off_type == "heal" and can_heal:
                h_amt = round(p.max_hp * float(os_cfg["heal_hp_pct"]) * heal_mult)
                hp_post = min(float(p.max_hp), p.cur_hp + h_amt)
                _push(
                    "offhand_skill",
                    None,
                    hp_post - worst_loss_base,
                    hp_post - exp_loss_base,
                    kind="free_def",
                    bonus=115.0,
                )
            elif off_type == "reflect" and has_charge_now:
                # Bát Quái Kính phản 50% đòn Tụ Lực — chỉ đáng dùng nếu ta sống sót an toàn!
                _push(
                    "offhand_skill",
                    None,
                    p.cur_hp - worst_loss_base,
                    p.cur_hp - exp_loss_base,
                    kind="free_reflect",
                    bonus=110.0,
                )
            elif off_type == "debuff":
                o_dir, _, _ = _offense("offhand_skill", None)
                ref_l = _estimate_reflect_self_loss(state, o_dir)
                wl, _, _ = _estimate_incoming_hp_loss(
                    state,
                    enemy_hits,
                    enemy_extra_atk_down=float(os_cfg.get("atk_down", 0.20)),
                    safety_mult=1.08,
                )
                el, _, _ = _estimate_incoming_hp_loss(
                    state,
                    enemy_hits,
                    enemy_extra_atk_down=float(os_cfg.get("atk_down", 0.20)),
                    safety_mult=1.0,
                )
                _push(
                    "offhand_skill",
                    None,
                    p.cur_hp - wl - ref_l,
                    p.cur_hp - el - ref_l,
                    kind="free_offense",
                    bonus=100.0,
                )

        # 2.4. Thủ Thế (−50% sát thương nhận + hồi 5% SL) — chỉ có ý nghĩa khi địch thực sự đánh
        # Tránh vòng lặp Thủ Thế chết chậm: nếu không phải lượt Tụ Lực, hết đan, không có chiêu hồi/khiên
        # sắp hồi lượt sau và không có sát thương bị động/DoT đáng kể để kết liễu địch thì đánh liều tốt hơn thủ mãi!
        if enemy_hits >= 1:
            wl_g, _, _ = _estimate_incoming_hp_loss(
                state, enemy_hits, guarding=True, safety_mult=1.08
            )
            el_g, _, _ = _estimate_incoming_hp_loss(
                state, enemy_hits, guarding=True, safety_mult=1.0
            )
            hp_g = min(float(p.max_hp), p.cur_hp + heal_guard)
            guard_net_positive = (hp_g - el_g) >= p.cur_hp
            has_passive_chip = (
                p.school_id == "kiem_tu"
                or any(pup.cur_hp > 0 for pup in p.puppets)
                or bool(b.dots)
                or ("lv_phan_thu" in p.engraving_codes)
                or (
                    "unique_khai_thien_dao" in p.effect_codes
                    and ((state.player_turn + 1) % 5 == 0)
                )
            )
            recovery_coming_next = (
                can_potion
                or can_big_potion
                or (
                    w_skill is not None
                    and p.weapon_cd == 1
                    and bool(w_skill.get("heal_dmg_pct") or w_skill.get("heal_hp_pct"))
                )
                or (
                    off_cfg is not None
                    and p.offhand_cd == 1
                    and off_type in ("shield", "heal")
                )
                or (p.school_id in ("binh_gia", "mac_gia") and p.sig_cd == 1)
                or (
                    p.school_id == "phu_luc"
                    and p.talisman_cd == 1
                    and p.talismans.get("kim", 0) > 0
                )
            )
            allow_guard_survival = (
                has_charge_now
                or guard_net_positive
                or has_passive_chip
                or recovery_coming_next
            )
            if allow_guard_survival:
                _push(
                    "guard",
                    None,
                    hp_g - wl_g,
                    hp_g - el_g,
                    kind="guard",
                    bonus=90.0 if has_charge_now else 40.0,
                )

        # 2.5. Hồi Huyết Đan miễn phí (+30% SL)
        if can_potion:
            hp_p = min(float(p.max_hp), p.cur_hp + heal_potion)
            _push(
                "potion",
                None,
                hp_p - worst_loss_base,
                hp_p - exp_loss_base,
                kind="potion",
                bonus=70.0,
            )

        # 2.6. Đại Hoàn Đan từ túi /shop (+50% SL, tối đa 1 viên/trận)
        if can_big_potion:
            hp_b = min(float(p.max_hp), p.cur_hp + heal_big)
            _push(
                "big_potion",
                None,
                hp_b - worst_loss_base,
                hp_b - exp_loss_base,
                kind="big_potion",
                bonus=50.0,
            )

        return cands

    # --- 2A. NGUY KỊCH TỨC THÌ: Nếu không phòng thủ / hồi máu có nguy cơ gục ngã ngay lượt này ---
    lethal_danger = worst_loss_base >= p.cur_hp
    if lethal_danger:
        cands = _eval_survival_candidates()
        surviving = [c for c in cands if c["hp_worst"] > 0]

        if surviving:
            # Ưu tiên kỹ năng tấn công/khống chế miễn phí nếu giúp sống khỏe (> 12% SL)
            safe_offense = [
                c
                for c in surviving
                if c["kind"] == "free_offense" and c["hp_worst"] >= p.max_hp * 0.12
            ]
            if safe_offense:
                best = max(safe_offense, key=lambda c: (c["bonus"], c["hp_exp"]))
                return best["act"], best["param"]

            # Tiếp theo: kỹ năng phòng thủ miễn phí (Khiên / Giáp Hoàn / Kim Giáp / Mặc Thủ / Hồ Lô) nếu sống ổn
            safe_free_def = [
                c
                for c in surviving
                if c["kind"] == "free_def" and c["hp_worst"] >= p.max_hp * 0.10
            ]
            if safe_free_def:
                best = max(
                    safe_free_def,
                    key=lambda c: (c["hp_exp"] + c["bonus"] * 0.5, c["hp_worst"]),
                )
                return best["act"], best["param"]

            # So sánh Thủ Thế vs Hồi Huyết Đan miễn phí vs Đại Hoàn Đan
            guard_c = next((c for c in surviving if c["kind"] == "guard"), None)
            pot_c = next((c for c in surviving if c["kind"] == "potion"), None)
            big_c = next((c for c in surviving if c["kind"] == "big_potion"), None)

            # Trên lượt Tụ Lực: nếu Thủ Thế sống an toàn (>= 10% SL) -> luôn Thủ Thế để giảm nửa đòn 200% & giữ đan cho lượt thường!
            if guard_c and has_charge_now and guard_c["hp_worst"] >= p.max_hp * 0.10:
                return "guard", None

            # Nếu Hồi Huyết Đan miễn phí giúp sống an toàn -> luôn ưu tiên đan miễn phí trước để giữ Đại Hoàn Đan!
            if pot_c is not None:
                if pot_c["hp_worst"] >= p.max_hp * 0.06 or big_c is None:
                    return "potion", None
                # Đan thường sát ngưỡng chết (<6% SL) trong khi Đại Hoàn Đan kéo hẳn lên an toàn (>=25% SL)
                if big_c["hp_worst"] >= p.max_hp * 0.25:
                    return "big_potion", None
                return "potion", None

            # Nếu không còn Hồi Huyết Đan (hoặc đan thường không đủ sống):
            if big_c is not None:
                return "big_potion", None
            if guard_c is not None:
                return "guard", None

            # Chọn phương án sống sót còn máu cao nhất (kể cả free_def/free_offense sát nút)
            best = max(surviving, key=lambda c: (c["hp_worst"], c["bonus"]))
            return best["act"], best["param"]

        # Không có phương án nào chắc chắn sống qua safety_mult: thử phương án sống theo sát thương kỳ vọng
        exp_surviving = [c for c in cands if c["hp_exp"] > 0]
        if exp_surviving:
            non_big = [c for c in exp_surviving if c["kind"] != "big_potion"]
            big_c = next((c for c in exp_surviving if c["kind"] == "big_potion"), None)
            if non_big:
                best_nb = max(non_big, key=lambda c: c["hp_exp"])
                if (
                    big_c is None
                    or best_nb["hp_exp"] >= big_c["hp_exp"] - p.max_hp * 0.08
                ):
                    return best_nb["act"], best_nb["param"]
            if big_c is not None:
                return "big_potion", None

        # Trường hợp bị Boss vượt cấp đánh 1 hit chết chắc kể cả uống Đại Hoàn Đan -> KHÔNG đốt oan Đại Hoàn Đan!
        # Nếu Thủ Thế/Khiên/Đan thường còn cơ hội sống sát nút (trong biên -10% SL) thì thử; không thì xả sát thương!
        non_big_all = [c for c in cands if c["kind"] != "big_potion"]
        if non_big_all:
            best_try = max(non_big_all, key=lambda c: c["hp_exp"])
            if best_try["hp_exp"] > -p.max_hp * 0.10:
                return best_try["act"], best_try["param"]

    # --- 2B. ĐỠ ĐÒN TỤ LỰC THỰC SỰ (chỉ khi Boss thực sự đánh Tụ Lực trước lượt sau của ta!) ---
    if has_charge_now and enemy_hits >= 1:
        # Ưu tiên tuyệt đối: ngắt / đẩy lùi đòn Tụ Lực nếu có thể!
        if guaranteed_stun_weapon:
            return "weapon_skill", None
        if gauge_pull_delays_boss:
            return "weapon_skill", None

        # Nếu Khiên + Khôi Lỗi hiện tại đã gánh gần hết đòn Tụ Lực (<12% SL), không cần phòng thủ phí lượt
        if exp_loss_base >= p.max_hp * 0.12:
            # Bát Quái Kính phản 50% đòn Tụ Lực: cực mạnh NẾU sống sót thoải mái (>18% SL sau đòn)!
            if (
                offhand_ready
                and off_type == "reflect"
                and (p.cur_hp - worst_loss_base) >= p.max_hp * 0.18
            ):
                return "offhand_skill", None
            # Kỹ năng tạo khiên / hóa lũy (Binh Gia, Phù Lục Kim Giáp, Hộ Thuẫn, Mặc Thủ)
            if p.school_id == "binh_gia" and p.sig_cd == 0:
                return "signature", None
            if (
                p.school_id == "phu_luc"
                and p.talisman_cd == 0
                and p.talismans.get("kim", 0) > 0
            ):
                return "signature", "kim"
            if offhand_ready and off_type == "shield":
                return "offhand_skill", None
            if p.school_id == "mac_gia" and p.sig_cd == 0:
                return "signature", None

            # So sánh Túy Ẩm (18% SL + 15% Công) vs Thủ Thế (−50% sát thương + 5% SL)
            wl_g, _, _ = _estimate_incoming_hp_loss(
                state, enemy_hits, guarding=True, safety_mult=1.08
            )
            el_g, _, _ = _estimate_incoming_hp_loss(
                state, enemy_hits, guarding=True, safety_mult=1.0
            )
            hp_after_guard_exp = min(float(p.max_hp), p.cur_hp + heal_guard) - el_g
            hp_after_guard_worst = min(float(p.max_hp), p.cur_hp + heal_guard) - wl_g

            if offhand_ready and off_type == "heal" and can_heal:
                h_tuy = round(
                    p.max_hp * float(off_cfg["skill"]["heal_hp_pct"]) * heal_mult
                )
                hp_after_tuy = min(float(p.max_hp), p.cur_hp + h_tuy) - exp_loss_base
                if (p.cur_hp + h_tuy - worst_loss_base) >= p.max_hp * 0.30 and (
                    hp_after_tuy >= hp_after_guard_exp - p.max_hp * 0.06
                ):
                    return "offhand_skill", None

            # Nếu Thủ Thế tiết kiệm được nhiều sát thương (>14% SL) và an toàn -> Thủ Thế;
            # nhưng nếu đang cần phá Viêm Thuẫn / Thuốc Nổ gấp mà vẫn chịu nổi đòn Tụ Lực (>35% SL) -> ưu tiên đánh
            guard_saved = exp_loss_base - el_g + min(missing_hp, heal_guard)
            if (
                p.shield <= 0
                and guard_saved >= p.max_hp * 0.14
                and hp_after_guard_worst > 0
                and not (dps_race and (p.cur_hp - worst_loss_base) >= p.max_hp * 0.35)
            ):
                return "guard", None

    # --- 2C. HỒI MÁU CHỦ ĐỘNG TRÁNH RƠI VÀO NGƯỠNG CHẾT (Hồi Huyết Đan & Đại Hoàn Đan) ---
    # Chừa Huyết Ma Đao (<50% SL nhận +25% Công & +10% Hấp Huyết): chỉ uống khi thực sự thấp hơn
    has_blood_blade = "unique_huyet_ma_dao" in p.effect_codes
    hp_after_exp = p.cur_hp - exp_loss_base
    potion_hp_trigger = 0.34 if has_blood_blade else 0.38
    big_hp_trigger = 0.28 if has_blood_blade else 0.32

    # Nếu địch đánh trước lượt sau (hoặc DoT sắp đẩy ta xuống thấp) và máu đang thấp
    need_sustain_check = (enemy_hits >= 1) or (hp_ratio < 0.28)
    if need_sustain_check and can_heal and not has_charge_now:
        # Ưu tiên Hồi Huyết Đan miễn phí trước để tiết kiệm Đại Hoàn Đan từ /shop
        if (
            can_potion
            and (
                hp_ratio < potion_hp_trigger
                or (enemy_hits >= 1 and hp_after_exp < p.max_hp * 0.20)
            )
            and (missing_hp >= heal_potion * 0.75 or hp_after_exp < p.max_hp * 0.18)
        ):
            return "potion", None

        # Khi đã hết Hồi Huyết Đan miễn phí và có Đại Hoàn Đan (được phép tự động dùng đồ!)
        if (
            (not can_potion)
            and can_big_potion
            and (
                hp_ratio < big_hp_trigger
                or (enemy_hits >= 1 and hp_after_exp < p.max_hp * 0.18)
            )
        ):
            # Không đốt Đại Hoàn Đan nếu có thể dứt điểm boss trong 2 lượt tới mà vẫn sống an toàn
            _, basic_tot, _ = _offense("basic", None)
            max_turn_tot = max(
                (_offense(a, pr)[1] for a, pr in offensive_candidates),
                default=basic_tot,
            )
            safe_two_turn_kill = (
                state.mode != "raid"
                and (p.cur_hp - worst_loss_base) >= p.max_hp * 0.10
                and enemy_eff_hp <= (max_turn_tot + basic_tot) * 0.95
            )
            worth_heal = (missing_hp >= heal_big * 0.65) or (
                hp_after_exp < p.max_hp * 0.16
            )
            survives_with_big = (
                min(float(p.max_hp), p.cur_hp + heal_big) - exp_loss_base
            ) > 0
            if (not safe_two_turn_kill) and worth_heal and survives_with_big:
                return "big_potion", None

    # =========================================================================
    # (3) KHẮC CHẾ PHẢN ĐÒN MẠNH CỦA BOSS (VD: Băng Phách Giáp phản 30%)
    # =========================================================================
    heavy_boss_reflect = (
        state.mode != "raid"
        and b.reflect_turns > 0
        and b.reflect_turns <= 5
        and b.reflect_val >= 0.25
    )
    if heavy_boss_reflect and not dps_race:
        # Tận dụng lượt địch bật phản đòn để dựng khiên / hồi máu / gọi & cường hóa khôi lỗi (không bị phản!)
        if (
            p.school_id == "mac_gia"
            and p.sig_cd == 0
            and (not p.puppets or p.puppets[0].cur_hp <= 0)
        ):
            return "signature", None
        if offhand_ready and off_type == "puppet":
            return "offhand_skill", None
        if offhand_ready and off_type == "heal" and can_heal and hp_ratio < 0.85:
            return "offhand_skill", None
        if p.school_id == "binh_gia" and p.sig_cd == 0 and p.shield <= 0:
            return "signature", None
        if (
            p.school_id == "phu_luc"
            and p.talisman_cd == 0
            and p.talismans.get("kim", 0) > 0
            and p.shield <= 0
        ):
            return "signature", "kim"
        if offhand_ready and off_type == "shield" and p.shield <= 0:
            return "offhand_skill", None
        if can_potion and hp_ratio < 0.68 and missing_hp >= heal_potion * 0.75:
            return "potion", None
        # Nếu HP dưới 70%, đánh thường (hoặc Thủ Thế nếu máu thấp & địch sắp đánh) để giữ chiêu lớn chờ hết phản đòn
        if hp_ratio < 0.72:
            if enemy_hits >= 1 and hp_ratio < 0.48:
                return "guard", None
            return "basic", None

    # =========================================================================
    # (4) KHỞI TẠO & HỖ TRỢ ĐẶC THÙ (Khôi Lỗi Mặc Gia, Túy Ẩm, Khiên chủ động)
    # =========================================================================
    # 4.1. Mặc Gia: Khôi Lỗi đã vỡ -> lập tức dựng lại bằng Mặc Thủ để khôi phục 55%+ Công mỗi lượt & gánh 60%!
    if (
        p.school_id == "mac_gia"
        and p.sig_cd == 0
        and ((not p.puppets) or p.puppets[0].cur_hp <= 0)
    ):
        return "signature", None

    # 4.2. Khôi Lỗi Ti: gọi sớm đầu trận hoặc cường hóa Khôi Lỗi vĩnh viễn khi nó còn đủ máu sống qua lượt
    if offhand_ready and off_type == "puppet" and not dps_race:
        alive_pups = [pup for pup in p.puppets if pup.cur_hp > 0]
        turns_left = max(0, state.max_player_turns - state.player_turn)
        if not alive_pups and turns_left >= 2:
            return "offhand_skill", None
        if alive_pups and turns_left >= 4:
            lead = alive_pups[0]
            est_pup_dmg = raw_direct_base * (
                lead.fort_share if lead.fort_turns > 0 else lead.share
            )
            # Chỉ cường hóa nếu Khôi Lỗi là loại vĩnh viễn (temp_turns == 0) và không sắp vỡ ngay lượt này
            if lead.temp_turns == 0 and lead.cur_hp > est_pup_dmg * 1.15:
                return "offhand_skill", None

    # 4.3. Dưỡng Kiếm Hồ Lô (Túy Ẩm: +18% SL & +15% Công 2 lượt) — dùng ngay trước chuỗi burst khi đã mất máu!
    if (
        offhand_ready
        and off_type == "heal"
        and can_heal
        and p.atk_up_turns == 0
        and not dps_race
    ):
        burst_ready = (
            weapon_ready
            or (p.school_id in ("kiem_tu", "vo_phu", "nho_gia") and p.sig_cd == 0)
            or (
                p.school_id == "phu_luc"
                and p.talisman_cd == 0
                and p.talismans.get("loi", 0) > 0
            )
        )
        if (hp_ratio <= 0.78 and burst_ready) or (hp_ratio <= 0.58):
            return "offhand_skill", None

    # 4.4. Khiên chủ động khi không phải lượt Tụ Lực (Binh Gia / Trấn Quốc Thần Thuẫn / Phù Lục Kim Giáp)
    if enemy_hits >= 1 and p.shield <= 0 and not dps_race:
        charge_every = int(gd.bosses_cfg["charge_every_actions"])
        acts_to_charge = (
            charge_every - ((b.actions_taken + 1) % charge_every)
        ) % charge_every
        # Trấn Quốc Thần Thuẫn: khiên vỡ phát nổ 100% -> cực lợi khi dùng chủ động!
        if "unique_tran_quoc_than_thuan" in p.effect_codes:
            if offhand_ready and off_type == "shield":
                return "offhand_skill", None
            if p.school_id == "binh_gia" and p.sig_cd == 0:
                return "signature", None
        # Binh Gia: bật Giáp Hoàn Hóa Khải sớm nếu đang Cuồng Nộ hoặc máu < 62% và còn xa lượt Tụ Lực (hoặc trận Săn Yêu)
        if (
            p.school_id == "binh_gia"
            and p.sig_cd == 0
            and (
                (not b.is_boss)
                or (state.player_turn >= state.enrage_turn)
                or (hp_ratio < 0.62 and acts_to_charge != 1)
            )
        ):
            return "signature", None
        # Phù Lục Sư: Kim Giáp Phù (+25% Khiên +20% DR 3 lượt) hữu ích khi máu < 55% và chưa có DR
        if (
            p.school_id == "phu_luc"
            and p.talisman_cd == 0
            and p.talismans.get("kim", 0) > 0
            and p.dr_buff_turns == 0
            and hp_ratio < 0.55
        ):
            return "signature", "kim"

    # =========================================================================
    # (5) KHẮC CHẾ CƠ CHẾ BOSS CHỦ ĐỘNG (Bỏng / Cấm Hồi Máu / Phá Khiên / Gỡ Bom)
    # =========================================================================
    # 5.1. Lôi Âm Song Chùy: chắc chắn Choáng nếu địch có khiên
    if guaranteed_stun_weapon:
        return "weapon_skill", None

    # 5.2. Tam Đầu Độc Giao: gây Bỏng TRƯỚC khi đẩy máu qua mốc 2/3 hoặc 1/3 để ngăn mọc đầu phụ!
    bang_tam_active = "bang_tam" in state.abyss_affixes
    if b.mechanic_code == "tam_dau" and not _is_burning(b):
        # Ước lượng sát thương kỹ năng mạnh nhất để biết liệu sắp chạm ngưỡng hay chưa
        max_est = max(
            (_offense(a, pr)[1] for a, pr in offensive_candidates),
            default=0.0,
        )
        if (
            _tam_dau_approaching_threshold(state, max_est)
            and offhand_ready
            and off_type == "dmg"
        ):
            return "offhand_skill", None

    # 5.3. Thụ Yêu Ngàn Năm: giữ Bỏng hoặc Cấm hồi máu để triệt tiêu Hút Linh Mộc
    if (
        b.mechanic_code == "hut_linh_moc"
        and (not _is_burning(b))
        and b.no_heal_turns == 0
    ):
        if offhand_ready and off_type == "dmg":
            return "offhand_skill", None
        if (
            p.school_id == "phu_luc"
            and p.talisman_cd == 0
            and p.talismans.get("cam", 0) > 0
        ):
            return "signature", "cam"

    # =========================================================================
    # (6) CHẤM ĐIỂM XOAY CHIÊU TẤN CÔNG TỐI ƯU
    # =========================================================================
    # Võ Phu: ở đúng 3 tầng Quyền Ý, ưu tiên đánh thường 1 lượt lên 4 tầng để Thần Nhân Lôi Cổ Thức nổ đủ 4 quyền (4.00x thay vì 2.70x)!
    if (
        p.school_id == "vo_phu"
        and p.sig_cd == 0
        and p.stacks == 3
        and not dps_race
        and state.raid_effect != "basic_attack_halved"
        and state.player_turn < state.max_player_turns - 2
    ):
        # Đảm bảo đánh thường không tự sát vào phản đòn
        b_dir, _, _ = _offense("basic", None)
        if _estimate_reflect_self_loss(state, b_dir, is_basic=True) < p.cur_hp:
            return "basic", None

    # Chọn ứng viên tấn công có tổng giá trị (sát thương kỳ vọng + hiệu ứng chiến thuật) cao nhất
    best_choice: tuple[float, str, str | None] | None = None
    force_first_crit = (
        p.first_attack and p.school_id == "kiem_tu"
    ) or p.guaranteed_crit_next
    eff_atk = _effective_player_atk(p)
    basic_ref_dmg = max(1.0, _offense("basic", None)[0])
    debuff_amp_build = (
        "unique_xuan_thu_gioi_xich" in p.effect_codes
        or "unique_thanh_nhan_gioi_xich" in p.effect_codes
    )

    for act, param in offensive_candidates:
        exp_dir, exp_tot, hits_n = _offense(act, param, conservative_min=False)
        ref_loss = _estimate_reflect_self_loss(
            state, exp_dir, is_basic=(act == "basic")
        )
        # Tuyệt đối không tự sát vào phản đòn nếu đòn này chưa hạ gục địch
        if ref_loss >= p.cur_hp and (state.mode == "raid" or exp_tot < enemy_eff_hp):
            continue

        score = exp_tot - ref_loss * 1.4

        # Phạt nhẹ nếu phí guaranteed crit vào đòn nhiều hit nhỏ khi có đòn đơn lớn hơn
        if force_first_crit and hits_n >= 3:
            score -= basic_ref_dmg * 0.25

        if act == "signature":
            if p.school_id == "kiem_tu":
                # 2 lượt Ôn Dưỡng tăng từ 12% -> 30% Công (+0.36x)
                score += basic_ref_dmg * 0.35
            elif p.school_id == "nho_gia":
                # −25% Thủ địch trong 3 (+1) lượt -> cực lợi khi xả trước Binh Khí Kỹ!
                if b.def_down_turns == 0:
                    score += basic_ref_dmg * (0.55 if debuff_amp_build else 0.40)
            elif p.school_id == "vo_phu":
                if p.stacks >= 4:
                    score += basic_ref_dmg * 0.25
            elif p.school_id == "phu_luc":
                if param == "loi":
                    # Lôi Phù là lá phù đầu tiên được Phù Đạo tự vẽ lại mỗi 4 lượt -> ưu tiên xả sớm!
                    score += basic_ref_dmg * 0.35
                elif param == "cam":
                    # Sơn Thủy Cấm Chế Phù giảm 20% Tốc & cấm hồi 3 lượt
                    if b.spd_down_turns == 0:
                        score += basic_ref_dmg * (0.45 if b.is_boss else 0.20)
                        if debuff_amp_build:
                            score += basic_ref_dmg * 0.25
                    else:
                        score -= basic_ref_dmg * 0.15

        elif act == "weapon_skill" and w_skill is not None:
            if w_skill.get("heal_dmg_pct") and can_heal and missing_hp > 0:
                healed = min(
                    float(missing_hp),
                    exp_dir * float(w_skill["heal_dmg_pct"]) * heal_mult,
                )
                score += healed * 0.65
            if w_skill.get("heal_hp_pct") and can_heal and missing_hp > 0:
                healed = min(
                    float(missing_hp),
                    p.max_hp * float(w_skill["heal_hp_pct"]) * heal_mult,
                )
                score += healed * 0.65
            if w_skill.get("atk_down") and b.atk_down_turns == 0:
                score += basic_ref_dmg * (0.35 if debuff_amp_build else 0.22)
            if (
                w_skill.get("spd_down")
                and b.spd_down_turns == 0
                and b.cc_immune_turns == 0
            ):
                score += basic_ref_dmg * (0.30 if debuff_amp_build else 0.18)
            if w_skill.get("cleanse_one") and (
                p.dots or p.spd_down_turns > 0 or p.atk_down_turns > 0
            ):
                score += basic_ref_dmg * 0.30
            if w_skill.get("stun") and b.cc_immune_turns == 0:
                score += (
                    basic_ref_dmg
                    * float(w_skill["stun"])
                    * (1.2 if has_charge_now else 0.7)
                )
            if w_skill.get("gauge_pull"):
                pull = min(int(w_skill["gauge_pull"]), b.gauge)
                score += basic_ref_dmg * (
                    0.35 if gauge_pull_delays_boss else 0.15 * (pull / 200.0)
                )
            if "unique_am_da_song_kiem" in p.effect_codes and hits_n >= 3:
                # Mỗi chí mạng -1 lượt hồi Binh Khí Kỹ & Thần Thông
                score += basic_ref_dmg * 0.30

        elif act == "offhand_skill" and off_cfg is not None:
            os_cfg = off_cfg["skill"]
            if off_type == "dmg":
                # Bỏng 15% Công × 2–3 lượt (+ Phần Thiên Phù Hạp / Set Viêm Ma)
                burn_turns = int(os_cfg.get("burn_turns", 2)) + (
                    1 if p.school_id == "nho_gia" else 0
                )
                burn_val = (
                    eff_atk * float(os_cfg.get("burn_atk_pct", 0.15)) * burn_turns
                )
                if "unique_phan_thien_phu_hap" in p.effect_codes:
                    burn_val *= 1.35
                if bang_tam_active:
                    burn_val *= 1 - affix_value("bang_tam", "reduction") / 100
                if "set_viem_ma_4" in p.effect_codes and not _is_burning(b):
                    burn_val += basic_ref_dmg * 0.35
                if debuff_amp_build and not _is_burning(b):
                    burn_val += basic_ref_dmg * 0.30
                score += burn_val
            elif off_type == "stun":
                if b.cc_immune_turns == 0:
                    score += (
                        basic_ref_dmg
                        * float(os_cfg.get("stun", 0.40))
                        * (1.1 if has_charge_now else 0.65)
                    )
            elif off_type == "debuff":
                if b.atk_down_turns == 0:
                    score += basic_ref_dmg * (0.45 if debuff_amp_build else 0.25)
                if b.spd_down_turns == 0 and b.cc_immune_turns == 0:
                    score += basic_ref_dmg * (0.35 if debuff_amp_build else 0.20)

        elif act == "basic" and p.school_id == "vo_phu" and p.stacks < 5:
            # Võ Phu đánh thường tích Quyền Ý (+3% Công/tầng và mở quyền thứ 4 ở mốc 4 tầng)
            score += basic_ref_dmg * (0.18 if p.stacks < 4 else 0.08)

        if best_choice is None or score > best_choice[0]:
            best_choice = (score, act, param)

    if best_choice is not None:
        return best_choice[1], best_choice[2]
    return "basic", None
