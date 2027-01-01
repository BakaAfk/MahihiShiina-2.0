"""Bộ máy chiến đấu cốt lõi (1000-gauge, công thức sát thương, Binh Khí Kỹ, Thần Thông, Boss & Hook Unique/Set)."""

from __future__ import annotations

import random
from typing import Any

from pve.abyss import affix_value, enemy_dot_damage
from pve.combat.ai import choose_ai_action
from pve.combat.builders import build_abyss_wave_combatant
from pve.combat.model import BattleState, Combatant, DotEffect, PuppetState
from pve.constants import ALL_REGISTERED_EFFECT_CODES
from pve.data import get_game_data

# Bảng đăng ký toàn bộ handler cho Set 4 món & Pháp Bảo Cam/Đỏ có tên (kiểm tra bởi unit test SPEC §12.6)
REGISTERED_EFFECT_HANDLERS: dict[str, str] = {
    "set_thu_linh_4": "on_turn_start: hồi 3% Sinh Lực tối đa",
    "set_thach_khoi_4": "on_hit_taken: 20% tạo khiên 8% SL (CD 3)",
    "set_doc_giao_4": "on_hit_dealt(crit): gây 1 tầng Độc 10% Công × 3 lượt",
    "set_viem_ma_4": "on_skill_used + modify_damage_out: kỹ năng gây Bỏng, +15% dmg lên mục tiêu Bỏng",
    "set_han_long_4": "on_battle_start + on_hit_dealt: khiên 15% SL đầu trận, 15% gây Làm Chậm",
    "unique_truy_phong_hai": "on_battle_start: +1000 thanh hành động lượt đầu",
    "unique_kinh_cuc_quan": "on_hit_taken: phản 15% sát thương nhận",
    "unique_thach_tam_dao_bao": "on_lethal: hồi sinh với 1 Sinh Lực (chung trần 1 hồi sinh/trận)",
    "unique_liep_sat_quan": "modify_damage_out: +20% sát thương khi địch < 30% SL",
    "unique_hon_don_hoa_gioi": "on_turn_start: mỗi 4 lượt chắc chắn chí mạng đòn kế",
    "unique_suong_hoa_dao_bao": "on_battle_start + modify_damage_in: 2 lượt đầu giảm 50% sát thương nhận",
    "unique_lang_ba_bang_hai": "on_cc_applied: giảm 1 lượt khống chế và +15 Tốc trong trận",
    "unique_huyet_nguyet_ngoc_boi": "on_hit_dealt(crit): nhân đôi Hấp Huyết trên đòn chí mạng",
    "unique_tu_bao_gioi_chi": "passive_stats: +25% SC PvE, +10% Cơ Duyên, -10% Công",
    "unique_am_da_song_kiem": "on_hit_dealt(crit): mỗi chí mạng -1 lượt hồi Binh Khí Kỹ & Thần Thông",
    "unique_loi_am_song_chuy": "on_skill_used(chan_dia_chuy): luôn Choáng nếu địch đang có khiên",
    "unique_huyet_ma_dao": "modify_atk_and_ls: SL < 50% nhận +25% Công và +10% Hấp Huyết",
    "unique_xuan_thu_gioi_xich": "modify_damage_out: +10% sát thương mỗi hiệu ứng xấu trên địch",
    "unique_ba_vuong_thuong": "on_basic_attack: >= 3 tầng Quyền Ý/Sát Khí đánh thêm 40% Công",
    "unique_phan_thien_phu_hap": "on_burn_applied: Bỏng cộng dồn 3 tầng, mỗi tầng +10% sát thương Bỏng",
    "unique_xao_thu_khoi_ti": "on_puppet_spawn: Khôi Lỗi +30% Công và kế thừa Phá Giáp",
    "unique_thien_co_no": "on_skill_used(lien_no): mũi thứ 5 luôn chí mạng và +50% Phá Giáp",
    "unique_khai_thien_dao": "after_player_action: mỗi 5 lượt tự chém 400% Công xuyên 100% Thủ",
    "unique_hu_vo_song_kiem": "on_basic_attack: đòn thường đánh thêm nhát thứ 2 gây 50% Công",
    "unique_tinh_ha_phu_but": "on_weapon_skill: Binh Khí Kỹ -1 hồi chiêu & cộng 15% SL hiện tại của địch (trần 3× Công)",
    "unique_thanh_nhan_gioi_xich": "modify_def + after_player_action: mỗi debuff -4% Thủ địch (tối đa 5), mỗi 5 lượt Câm Lặng",
    "unique_tran_quoc_than_thuan": "on_shield_break: khiên vỡ gây sát thương bằng 100% lượng khiên hấp thụ",
    "unique_van_co_khoi_ti": "on_battle_start + on_puppet_break: thêm 1 Khôi Lỗi, vỡ nổ 150% Công",
    "unique_thoi_khong_gioi_chi": "on_low_hp: +30 Tốc, SL < 30% nhận ngay +1000 thanh hành động (1 lần/trận)",
    "unique_niet_ban_ngoc_boi": "on_lethal: hồi sinh với 40% Sinh Lực (chung trần 1 hồi sinh/trận)",
}

assert set(REGISTERED_EFFECT_HANDLERS.keys()) == ALL_REGISTERED_EFFECT_CODES


def _engraving_pct(unit: Combatant, code: str, default_pct: float) -> float:
    """Lấy giá trị Linh Văn dạng thập phân (12.0 -> 0.12; hỗ trợ cả 0.12 trực tiếp)."""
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
    """Đếm số loại hiệu ứng xấu đang tồn tại trên mục tiêu."""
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
    if unit.spd_down_turns > 0:
        spd -= float(unit.spd_down_flat)
        if unit.spd_down_pct > 0:
            spd *= max(0.2, 1.0 - unit.spd_down_pct)
    return max(20.0, spd)


def _heal_unit(
    unit: Combatant,
    raw_amount: float,
    *,
    is_player: bool = False,
    abyss_affixes: list[str] | tuple[str, ...] | None = None,
) -> int:
    """Hồi Sinh Lực có xét cấm hồi máu, Bỏng (-50%) và Thiên Kiếp Huyết Khô."""
    if raw_amount <= 0 or unit.cur_hp <= 0 or unit.no_heal_turns > 0:
        return 0
    amt = float(raw_amount) * (1 + unit.mechanic_data.get("healing_pct", 0) / 100)
    if _is_burning(unit):
        amt *= 0.5
    if is_player and abyss_affixes and "huyet_kho" in abyss_affixes:
        amt *= 1 - affix_value("huyet_kho", "reduction") / 100
    healed = max(0, round(amt))
    if healed <= 0:
        return 0
    before = unit.cur_hp
    unit.cur_hp = min(unit.max_hp, unit.cur_hp + healed)
    return unit.cur_hp - before


def _debuff_turns_from_player(player: Combatant, base_turns: int) -> int:
    bonus = 1 if player.school_id == "nho_gia" else 0
    return max(1, int(base_turns) + bonus)


def _apply_burn_to_enemy(
    player: Combatant,
    enemy: Combatant,
    atk_pct: float,
    base_turns: int,
    *,
    abyss_affixes: list[str] | tuple[str, ...] | None = None,
) -> bool:
    turns = _debuff_turns_from_player(player, base_turns)
    base_dmg = max(1, round(_effective_player_atk(player) * atk_pct))
    existing_burns = [d for d in enemy.dots if d.kind == "burn"]

    if "unique_phan_thien_phu_hap" in player.effect_codes:
        # Phần Thiên Phù Hạp: Bỏng cộng dồn tối đa 3 tầng, mỗi tầng +10% sát thương
        max_st = 3
        cur_stacks = min(max_st, len(existing_burns) + 1)
        amp = 1.0 + 0.10 * cur_stacks
        scaled_dmg = max(1, round(base_dmg * amp))
        if len(existing_burns) >= max_st:
            existing_burns[0].turns = turns
            existing_burns[0].damage = scaled_dmg
        else:
            enemy.dots.append(DotEffect(kind="burn", damage=scaled_dmg, turns=turns))
        for b in enemy.dots:
            if b.kind == "burn":
                b.damage = max(b.damage, scaled_dmg)
    else:
        if existing_burns:
            existing_burns[0].damage = max(existing_burns[0].damage, base_dmg)
            existing_burns[0].turns = max(existing_burns[0].turns, turns)
        else:
            enemy.dots.append(DotEffect(kind="burn", damage=base_dmg, turns=turns))
    return True


def _apply_poison_to_unit(
    target: Combatant,
    damage: int,
    turns: int,
    *,
    max_stacks: int = 3,
    is_enemy: bool = False,
    abyss_affixes: list[str] | tuple[str, ...] | None = None,
) -> bool:
    if target.mechanic_code == "tam_dau":
        mcfg = target.mechanic_data.get("cfg") or {}
        if mcfg.get("poison_immune", True):
            return False
    poisons = [d for d in target.dots if d.kind == "poison"]
    if len(poisons) >= max_stacks:
        oldest = min(poisons, key=lambda x: x.turns)
        oldest.turns = max(oldest.turns, turns)
        oldest.damage = max(oldest.damage, max(1, damage))
    else:
        target.dots.append(DotEffect(kind="poison", damage=max(1, damage), turns=turns))
    return True


def _try_apply_cc_to_enemy(
    enemy: Combatant, chance: float, rng: random.Random, *, freeze: bool = False
) -> bool:
    if enemy.cc_immune_turns > 0 or chance <= 0:
        return False
    eff_chance = chance * (1.0 - min(0.95, enemy.ten))
    if rng.random() < eff_chance:
        if freeze:
            enemy.frozen = True
        else:
            enemy.stunned = True
        if enemy.is_boss:
            imm = int(get_game_data().bosses_cfg.get("boss_cc_immunity_actions", 2))
            enemy.cc_immune_turns = imm + 1
        return True
    return False


def _try_apply_cc_to_player(
    player: Combatant, chance: float, rng: random.Random, *, freeze: bool = False
) -> bool:
    if player.cc_immune_turns > 0 or chance <= 0:
        return False
    eff_chance = chance * (1.0 - min(0.95, player.ten))
    if rng.random() >= eff_chance:
        return False

    if "unique_lang_ba_bang_hai" in player.effect_codes:
        # Lăng Ba Băng Hài: bị khống chế giảm 1 lượt (hóa giải Choáng/Đóng Băng 1 lượt) + tăng 15 Tốc
        player.spd_bonus_battle += 15
        return False

    if freeze:
        player.frozen = True
    else:
        player.stunned = True
    return True


def _try_apply_slow_to_unit(
    target: Combatant,
    flat_spd: int,
    turns: int,
    rng: random.Random,
    *,
    chance: float = 1.0,
) -> bool:
    if target.cc_immune_turns > 0:
        return False
    eff_chance = chance * (1.0 - min(0.95, target.ten))
    if rng.random() < eff_chance:
        target.spd_down_flat = max(target.spd_down_flat, int(flat_spd))
        target.spd_down_turns = max(target.spd_down_turns, int(turns))
        return True
    return False


def _effective_player_atk(player: Combatant) -> float:
    stack_bonus = 0.0
    if player.school_id in ("vo_phu", "binh_gia"):
        stack_bonus = player.stacks * 0.03
    atk_up = player.atk_up_val if player.atk_up_turns > 0 else 0.0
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
    is_enemy: bool = False,
    abyss_affixes: list[str] | tuple[str, ...] | None = None,
) -> float:
    d = float(unit.def_)
    if unit.school_id == "vo_phu" and unit.cur_hp < unit.max_hp * 0.30:
        d *= 1.30
    if unit.school_id == "binh_gia" and unit.giap_hoan_turns > 0:
        d *= 1.20

    if is_enemy and abyss_affixes and "thiet_giap" in abyss_affixes:
        d *= 1 + affix_value("thiet_giap", "def_pct") / 100

    # Cơ chế Thủ riêng của Boss
    if unit.mechanic_code == "vo_giap":
        mcfg = unit.mechanic_data.get("cfg") or {}
        if unit.cur_hp < unit.max_hp * float(mcfg.get("hp_threshold", 0.40)):
            d *= float(mcfg.get("def_mult", 0.50))
    elif unit.mechanic_code == "da_dung_nham":
        lava_stacks = int(unit.mechanic_data.get("lava_stacks", 0))
        mcfg = unit.mechanic_data.get("cfg") or {}
        d *= 1.0 + lava_stacks * float(mcfg.get("def_per_crit_pct", 0.05))

    def_down = unit.def_down_val if unit.def_down_turns > 0 else 0.0
    if opponent and "unique_thanh_nhan_gioi_xich" in opponent.effect_codes:
        debuffs = min(5, _count_debuffs(unit))
        per_debuff = _mythic_param(
            opponent, "thanh_nhan_gioi_xich", "def_down_per_debuff", 0.04, 0.008
        )
        def_down += per_debuff * debuffs

    d *= max(0.0, 1.0 - min(0.90, def_down))
    return max(0.0, d)


def calc_hit_damage(
    attacker: Combatant,
    defender: Combatant,
    mult: float,
    rng: random.Random | None = None,
    *,
    extra_pen: float = 0.0,
    dragon: bool = False,
    force_crit: bool = False,
    allow_crit: bool = True,
    use_variance: bool = True,
    is_skill: bool = False,
    is_basic: bool = False,
    raid_effect: str | None = None,
    raid_params: dict[str, Any] | None = None,
    abyss_affixes: list[str] | tuple[str, ...] | None = None,
    attacker_is_enemy: bool | None = None,
    defender_is_enemy: bool | None = None,
) -> tuple[int, bool]:
    """Công thức sát thương chuẩn theo SPEC §6.1 & GDD §5.1 (trả về `(damage, is_crit)`).

    Hỗ trợ `use_variance=False, allow_crit=False` để kiểm thử tính tay chính xác (SPEC §12.2).
    """
    r = rng or random.Random(0)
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
        eff_atk = _effective_player_atk(attacker)
    else:
        atk_up = attacker.atk_up_val if attacker.atk_up_turns > 0 else 0.0
        atk_down = attacker.atk_down_val if attacker.atk_down_turns > 0 else 0.0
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
        is_enemy=def_enemy,
        abyss_affixes=abyss_affixes,
    )
    eff_def = raw_def * (1.0 - total_pen)
    mitigation = eff_def / (eff_def + 100.0 + 10.0 * max(1, int(attacker.level)))

    # Forced and disabled critical hits must not advance the RNG.
    is_crit = bool(
        dragon or force_crit or (allow_crit and r.uniform(0.0, 100.0) < eff_crit)
    )

    crit_mult = (
        ((float(attacker.cdmg) + (2 * eff_crit if dragon else 0)) / 100.0)
        if is_crit
        else 1.0
    )
    variance = r.uniform(0.95, 1.05) if use_variance else 1.0
    boss_mult = (1.0 + float(attacker.boss_dmg)) if defender.is_boss else 1.0

    # Hộ Thể tổng hợp của mục tiêu (+ Linh Văn Bất Khuất khi < 40% SL)
    dr_total = float(defender.dr)
    if defender.dr_buff_turns > 0:
        dr_total = min(0.85, 1.0 - (1.0 - dr_total) * (1.0 - defender.dr_buff_val))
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

    # Khuếch đại sát thương từ trạng thái, Set, Unique, Linh Văn & Boss phase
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

    # Điều chỉnh theo Phase Hung Thú
    if raid_effect == "basic_attack_halved" and is_basic and not attacker.is_boss:
        dmg *= float((raid_params or {}).get("basic_dmg_mult", 0.50))
    elif raid_effect == "short_burst_6_turns" and not attacker.is_boss:
        dmg *= float((raid_params or {}).get("player_dmg_mult", 1.30))

    return max(1, round(dmg)), is_crit


def _check_player_low_hp_and_lethal(state: BattleState) -> bool:
    """Kiểm tra Thời Không Giới Chỉ (<30% SL) và Hồi Sinh (tối đa 1 lần/trận).

    Trả về `True` nếu người chơi thực sự gục ngã, `False` nếu còn sống hoặc được hồi sinh.
    """
    p = state.player
    if p.cur_hp <= 0:
        if not p.revive_used:
            # Ưu tiên Niết Bàn Ngọc Bội (40%+8%*r SL) trước Thạch Tâm Đạo Bào (1 SL)
            if "unique_niet_ban_ngoc_boi" in p.effect_codes:
                p.revive_used = True
                revive_pct = _mythic_param(
                    p, "niet_ban_ngoc_boi", "revive_hp_pct", 0.40, 0.08
                )
                p.cur_hp = max(1, round(p.max_hp * revive_pct))
                state.add_log(
                    f"Dây Chuyền Niết Bàn kích hoạt! Hồi sinh với {p.cur_hp} Sinh Lực."
                )
                return False
            if "unique_thach_tam_dao_bao" in p.effect_codes:
                p.revive_used = True
                p.cur_hp = 1
                state.add_log("Áo Thạch Tâm kích hoạt! Giữ lại 1 Sinh Lực cuối cùng.")
                return False
        if p.companion_revive():
            state.add_log("Ma trận điều hành vĩnh cửu hồi sinh với 1 Sinh Lực.")
            return False
        p.cur_hp = 0
        state.status = "lost"
        return True

    if (
        not p.time_ring_used
        and "unique_thoi_khong_gioi_chi" in p.effect_codes
        and p.cur_hp < p.max_hp * 0.30
    ):
        p.time_ring_used = True
        p.gauge += 1000
        state.add_log("Nhẫn Thời Không bẻ cong thời gian: nhận ngay 1 lượt thêm!")
    return False


def _handle_enemy_defeated(state: BattleState) -> bool:
    """Xử lý khi địch hiện tại về 0 SL: chuyển sang đợt kế của Tâm Ma Vực hoặc kết thúc thắng.

    Trả về `True` nếu đã chuyển sang đợt tiếp theo (trận tiếp tục), `False` nếu trận đã kết thúc.
    """
    if state.mode == "raid" or state.status != "active":
        return False
    if state.mode == "abyss" and state.wave_queue:
        old_name = state.enemy.name
        next_cfg = state.wave_queue.pop(0)
        next_enemy = build_abyss_wave_combatant(next_cfg, state.abyss_affixes)
        state.enemy = next_enemy
        state.wave_index += 1
        respite_pct = float(get_game_data().abyss.get("between_wave_heal_pct", 0.10))
        healed = _heal_unit(
            state.player,
            state.player.max_hp * respite_pct,
            is_player=True,
            abyss_affixes=state.abyss_affixes,
        )
        # Bản Mệnh luôn ở vị trí đầu. Khôi Lỗi tạm thời hết hạn cũng có temp_turns = 0.
        if state.player.school_id == "mac_gia" and state.player.puppets:
            puppet = state.player.puppets[0]
            repair_pct = get_game_data().abyss["between_wave_puppet_repair_pct"]
            repaired = min(
                puppet.max_hp - puppet.cur_hp, round(puppet.max_hp * repair_pct)
            )
            if repaired > 0:
                puppet.cur_hp += repaired
                state.add_log(
                    f"Nghỉ giữa đợt, sửa Bản Mệnh Khôi Lỗi hồi {repaired} SL."
                )
        _update_boss_charging_flag(state)
        shield_note = f", khiên {next_enemy.shield}" if next_enemy.shield > 0 else ""
        state.add_log(
            f"Hạ gục {old_name}! Chuyển sang Đợt {state.wave_index}/{state.total_waves}: "
            f"{next_enemy.name} ({next_enemy.max_hp} SL{shield_note}) — nghỉ hồi {healed} SL."
        )
        return True
    state.status = "won"
    return False


def _apply_damage_to_enemy(
    state: BattleState,
    dmg: int,
    *,
    is_crit: bool = False,
    is_basic: bool = False,
    allow_lifesteal: bool = True,
    allow_reflect: bool = True,
    rng: random.Random | None = None,
) -> int:
    """Trừ khiên/Sinh Lực của kẻ địch, xử lý Hấp Huyết, Phản Đòn, Da Dung Nham và kíp nổ."""
    r = rng or random.Random(0)
    p = state.player
    b = state.enemy
    actual = max(0, int(dmg))
    if actual <= 0:
        return 0

    # Hấp thụ qua khiên của boss (ví dụ Viêm Thuẫn của Viêm Ma Vương)
    rem = actual
    if b.shield > 0:
        absorbed = min(b.shield, rem)
        b.shield -= absorbed
        rem -= absorbed
        if (
            b.shield <= 0
            and b.mechanic_code == "viem_thuan"
            and b.mechanic_data.get("shield_active")
        ):
            b.mechanic_data["shield_active"] = False
            state.add_log(f"Viêm Thuẫn của {b.name} đã bị đánh vỡ!")

    b.cur_hp = max(0, b.cur_hp - rem)
    if is_crit:
        p.companion_crit()
    if (
        state.mode != "raid"
        and rem > 0
        and "divine_skull_indulgence" in p.effect_codes
        and 0 < b.cur_hp < b.max_hp * 0.05
    ):
        actual += b.cur_hp
        b.cur_hp = 0
    state.total_damage_dealt += actual

    # Địa Tinh Đầu Lĩnh cài Thuốc Nổ Hẹn Giờ 1 lần khi xuống dưới ngưỡng SL
    if b.mechanic_code == "thuoc_no_hen_gio" and b.cur_hp > 0:
        mcfg = b.mechanic_data.get("cfg") or {}
        if not b.mechanic_data.get("bomb_armed_once"):
            if b.cur_hp <= b.max_hp * float(mcfg.get("arm_hp_threshold", 0.65)):
                b.mechanic_data["bomb_armed_once"] = True
                b.mechanic_data["bomb_timer"] = int(mcfg.get("timer_actions", 4))
                b.mechanic_data["bomb_dmg_acc"] = 0
                state.add_log(f"{b.name} kích hoạt Thuốc Nổ Hẹn Giờ!")
        elif b.mechanic_data.get("bomb_timer", 0) > 0:
            b.mechanic_data["bomb_dmg_acc"] = (
                int(b.mechanic_data.get("bomb_dmg_acc", 0)) + actual
            )
            need = b.max_hp * float(mcfg.get("disarm_boss_hp_pct", 0.15))
            if b.mechanic_data["bomb_dmg_acc"] >= need:
                b.mechanic_data["bomb_timer"] = 0
                b.mechanic_data["bomb_dmg_acc"] = 0
                state.add_log(f"Đã phá hủy kíp Thuốc Nổ của {b.name}!")

    # Tam Đầu Độc Giao mọc thêm đầu ở ngưỡng 2/3 và 1/3 SL (nếu không bị Bỏng)
    if b.mechanic_code == "tam_dau" and b.cur_hp > 0:
        mcfg = b.mechanic_data.get("cfg") or {}
        thresholds: list[float] = mcfg.get("thresholds") or [0.6667, 0.3333]
        passed = set(b.mechanic_data.get("passed_thresholds") or [])
        extra_heads = int(b.mechanic_data.get("extra_heads", 0))
        hp_ratio = b.cur_hp / max(1, b.max_hp)
        for idx, th in enumerate(thresholds):
            if idx not in passed and hp_ratio <= float(th):
                passed.add(idx)
                if not _is_burning(b):
                    extra_heads += 1
                    state.add_log(
                        f"{b.name} mọc thêm đầu độc (hiện có {1 + extra_heads} đầu)!"
                    )
                else:
                    state.add_log(f"Ngọn lửa Bỏng ngăn {b.name} mọc thêm đầu mới!")
        b.mechanic_data["passed_thresholds"] = list(passed)
        b.mechanic_data["extra_heads"] = extra_heads

    # Viêm Ma Vương kích hoạt Viêm Thuẫn khi xuống dưới 50% SL (1 lần/trận, hoãn nếu Câm Lặng)
    if (
        b.mechanic_code == "viem_thuan"
        and b.cur_hp > 0
        and not b.mechanic_data.get("shield_triggered")
        and b.silenced_turns <= 0
    ):
        mcfg = b.mechanic_data.get("cfg") or {}
        if b.cur_hp <= b.max_hp * float(mcfg.get("hp_threshold", 0.50)):
            b.mechanic_data["shield_triggered"] = True
            b.mechanic_data["shield_active"] = True
            b.mechanic_data["shield_timer"] = int(mcfg.get("timer_actions", 3))
            b.shield = max(
                b.shield, round(b.max_hp * float(mcfg.get("shield_hp_pct", 0.15)))
            )
            state.add_log(
                f"{b.name} dựng Viêm Thuẫn ({b.shield})! Phá trong 3 lượt kẻo phát nổ!"
            )

    # Hấp Huyết của người chơi
    if allow_lifesteal:
        eff_ls = p.ls
        if "unique_huyet_ma_dao" in p.effect_codes and p.cur_hp < p.max_hp * 0.50:
            eff_ls += 0.10
        if is_crit and "unique_huyet_nguyet_ngoc_boi" in p.effect_codes:
            eff_ls *= 2.0
        if eff_ls > 0:
            _heal_unit(
                p, actual * eff_ls, is_player=True, abyss_affixes=state.abyss_affixes
            )

    # Hook chí mạng của Lưu Phái, Boss, Set/Unique và Linh Văn
    if is_crit:
        if p.school_id == "kiem_tu":
            _heal_unit(
                p, p.max_hp * 0.03, is_player=True, abyss_affixes=state.abyss_affixes
            )
        if "unique_am_da_song_kiem" in p.effect_codes:
            p.weapon_cd = max(0, p.weapon_cd - 1)
            p.sig_cd = max(0, p.sig_cd - 1)
            p.talisman_cd = max(0, p.talisman_cd - 1)
        if "set_doc_giao_4" in p.effect_codes:
            p_dmg = max(1, round(_effective_player_atk(p) * 0.10))
            _apply_poison_to_unit(
                b,
                p_dmg,
                _debuff_turns_from_player(p, 3),
                max_stacks=3,
                is_enemy=True,
                abyss_affixes=state.abyss_affixes,
            )
        cam_lieu = _engraving_pct(p, "lv_cam_lieu", 35.0)
        if cam_lieu > 0 and b.cur_hp > 0 and r.random() < min(1.0, cam_lieu):
            b.no_heal_turns = max(b.no_heal_turns, 1)
        if b.mechanic_code == "da_dung_nham":
            mcfg = b.mechanic_data.get("cfg") or {}
            max_st = int(mcfg.get("max_stacks", 5))
            b.mechanic_data["lava_stacks"] = min(
                max_st, int(b.mechanic_data.get("lava_stacks", 0)) + 1
            )

    if "set_han_long_4" in p.effect_codes:
        _try_apply_slow_to_unit(b, 20, _debuff_turns_from_player(p, 2), r, chance=0.15)

    # Phản sát thương của Boss (Băng Phách Giáp / Cổ Thạch Cự Thần phase 2) & Thiên Kiếp Phản Chấn
    if allow_reflect and p.cur_hp > 0:
        ref_rate = 0.0
        if b.reflect_turns > 0 and b.reflect_val > 0:
            ref_rate += b.reflect_val
        if is_basic and "phan_chan" in state.abyss_affixes:
            ref_rate += affix_value("phan_chan", "reflect_pct") / 100
        if ref_rate > 0:
            ref_dmg = max(1, round(actual * ref_rate))
            _apply_damage_to_player(state, ref_dmg, allow_reflect=False, rng=r)

    if state.status == "active" and b.cur_hp <= 0 and state.mode != "raid":
        _handle_enemy_defeated(state)
    return actual


def _apply_damage_to_player(
    state: BattleState,
    raw_dmg: int,
    *,
    allow_reflect: bool = True,
    bypass_guard: bool = False,
    rng: random.Random | None = None,
) -> int:
    """Trừ sát thương vào người chơi qua Thủ Thế -> Khôi Lỗi gánh -> Khiên -> Sinh Lực + Phản đòn."""
    r = rng or random.Random(0)
    p = state.player
    b = state.enemy
    dmg = float(max(0, int(raw_dmg)))
    if dmg <= 0:
        return 0

    if p.guarding and not bypass_guard:
        dmg *= 0.50

    # Khôi Lỗi gánh sát thương thay chủ
    alive_puppets = [pup for pup in p.puppets if pup.cur_hp > 0]
    if alive_puppets:
        lead_pup = alive_puppets[0]
        share_pct = lead_pup.fort_share if lead_pup.fort_turns > 0 else lead_pup.share
        shared = round(dmg * share_pct)
        if shared > 0:
            lead_pup.cur_hp -= shared
            dmg = max(0.0, dmg - shared)
            if lead_pup.cur_hp <= 0:
                lead_pup.cur_hp = 0
                state.add_log(f"{lead_pup.name} đã vỡ khi hộ chủ!")
                if lead_pup.explode_mult > 0 and b.cur_hp > 0:
                    exp_dmg, _ = calc_hit_damage(
                        p,
                        b,
                        lead_pup.explode_mult,
                        r,
                        allow_crit=False,
                        abyss_affixes=state.abyss_affixes,
                        attacker_is_enemy=False,
                        defender_is_enemy=True,
                    )
                    _apply_damage_to_enemy(
                        state,
                        exp_dmg,
                        allow_lifesteal=False,
                        allow_reflect=False,
                        rng=r,
                    )
                    state.add_log(f"{lead_pup.name} tự hủy gây {exp_dmg} sát thương!")

    rem = round(dmg)
    # Hấp thụ bằng Khiên và kiểm tra Trấn Quốc Thần Thuẫn (+ Tinh Luyện)
    had_shield_before = p.shield > 0
    if p.shield > 0 and rem > 0:
        absorbed = min(p.shield, rem)
        p.shield -= absorbed
        p.shield_absorbed += absorbed
        rem -= absorbed
        if had_shield_before and p.shield <= 0:
            burst = p.shield_absorbed
            p.shield_absorbed = 0
            if (
                "unique_tran_quoc_than_thuan" in p.effect_codes
                and burst > 0
                and b.cur_hp > 0
            ):
                burst_mult = _mythic_param(
                    p, "tran_quoc_than_thuan", "burst_mult", 1.00, 0.12
                )
                burst_dmg = max(1, round(burst * burst_mult))
                _apply_damage_to_enemy(
                    state, burst_dmg, allow_lifesteal=False, allow_reflect=False, rng=r
                )
                state.add_log(
                    f"Trấn Quốc Thần Thuẫn phát nổ gây {burst_dmg} sát thương!"
                )

    # Phản sát thương từ Bát Quái Kính, Giáp Hoàn Binh Gia, Kinh Cức Quan & Linh Văn Phản Thủ
    # Phản đòn chỉ nhắm vào kẻ vừa đánh, kể cả khi vụ nổ đã chuyển đợt.
    if allow_reflect and b.cur_hp > 0:
        ref_pct = 0.0
        if p.reflect_turns > 0:
            ref_pct += p.reflect_val
        if p.school_id == "binh_gia" and p.giap_hoan_turns > 0 and p.shield > 0:
            ref_pct += 0.20
        if "unique_kinh_cuc_quan" in p.effect_codes:
            ref_pct += 0.15
        if p.guarding:
            phan_thu = _engraving_pct(p, "lv_phan_thu", 35.0)
            if phan_thu > 0:
                ref_pct += phan_thu
        if ref_pct > 0:
            ref_dmg = max(1, round(raw_dmg * ref_pct))
            _apply_damage_to_enemy(
                state, ref_dmg, allow_lifesteal=False, allow_reflect=False, rng=r
            )

    # Bị đánh tích Sát Khí (Binh Gia) & Thạch Khôi Set 4 món
    if allow_reflect:
        if p.school_id == "binh_gia":
            p.stacks = min(5, p.stacks + 1)
        if (
            "set_thach_khoi_4" in p.effect_codes
            and p.set_thach_khoi_cd <= 0
            and r.random() < 0.20
        ):
            sh = max(1, round(p.max_hp * 0.08))
            p.shield = max(p.shield, p.shield_amount(sh))
            p.set_thach_khoi_cd = 3

    p.cur_hp -= rem
    _check_player_low_hp_and_lethal(state)
    return rem


def _update_boss_charging_flag(state: BattleState) -> None:
    b = state.enemy
    if not b.is_boss:
        state.boss_charging = False
        return
    if b.silenced_turns > 0:
        state.boss_charging = False
        return
    charge_every = int(get_game_data().bosses_cfg["charge_every_actions"])
    state.boss_charging = (b.actions_taken + 1) % charge_every == 0


def _start_player_turn(state: BattleState, rng: random.Random) -> None:
    """Xử lý đầu lượt người chơi: Hồi máu -> Độc/Bỏng -> Giảm thời gian hiệu ứng & hồi chiêu."""
    p = state.player

    # 1. Hồi máu đầu lượt (Hồi Nguyên + Nho Gia + Set Thụ Linh + Linh Văn Hồi mỗi 3 lượt)
    regen_pct = p.regen
    if p.school_id == "nho_gia":
        regen_pct += 0.02
    if "set_thu_linh_4" in p.effect_codes:
        regen_pct += 0.03
    linh_van_hoi = _engraving_pct(p, "lv_linh_van_hoi", 6.0)
    if linh_van_hoi > 0 and state.player_turn > 0 and state.player_turn % 3 == 0:
        regen_pct += linh_van_hoi
    if regen_pct > 0:
        _heal_unit(
            p, p.max_hp * regen_pct, is_player=True, abyss_affixes=state.abyss_affixes
        )

    # 2. Độc / Bỏng trên người chơi
    if p.dots:
        next_dots: list[DotEffect] = []
        for d in p.dots:
            p.cur_hp -= d.damage
            d.turns -= 1
            if d.turns > 0:
                next_dots.append(d)
        p.dots = next_dots
        if _check_player_low_hp_and_lethal(state):
            return

    # 3. Giảm thời gian hiệu ứng & hồi chiêu
    for attr in (
        "atk_up_turns",
        "atk_down_turns",
        "def_down_turns",
        "spd_down_turns",
        "dr_buff_turns",
        "reflect_turns",
        "no_heal_turns",
        "cc_immune_turns",
        "silenced_turns",
        "sword_boost_turns",
        "giap_hoan_turns",
        "opening_dr_turns",
        "set_thach_khoi_cd",
    ):
        val = int(getattr(p, attr))
        if val > 0:
            setattr(p, attr, val - 1)
    if p.spd_down_turns <= 0:
        p.spd_down_flat = 0
        p.spd_down_pct = 0.0

    p.weapon_cd = max(0, p.weapon_cd - 1)
    p.offhand_cd = max(0, p.offhand_cd - 1)
    p.sig_cd = max(0, p.sig_cd - 1)
    p.talisman_cd = max(0, p.talisman_cd - 1)
    p.guarding = False

    # Phù Lục Sư: mỗi lượt thứ 4 tự vẽ lại 1 lá phù đã dùng
    if p.school_id == "phu_luc" and state.player_turn % 4 == 0:
        for t_key in ("loi", "kim", "cam"):
            if p.talismans.get(t_key, 0) == 0:
                p.talismans[t_key] = 1
                state.add_log(f"Phù Đạo tự vẽ lại 1 lá {t_key.upper()}!")
                break

    # Hỗn Độn Hỏa Giới: mỗi 4 lượt đòn kế tiếp chắc chắn chí mạng
    if "unique_hon_don_hoa_gioi" in p.effect_codes and state.player_turn % 4 == 0:
        p.guaranteed_crit_next = True

    _update_boss_charging_flag(state)


def _execute_enemy_turn(state: BattleState, rng: random.Random) -> None:
    """Thực thi 1 hành động của Yêu Thú / Yêu Vương / Hung Thú / Tâm Ma."""
    gd = get_game_data()
    p = state.player
    b = state.enemy
    wave_start = state.wave_index

    # 1. Hồi máu đầu lượt boss (Thụ Yêu Ngàn Năm: Hút Linh Mộc)
    if (
        b.mechanic_code == "hut_linh_moc"
        and b.silenced_turns <= 0
        and not _is_burning(b)
    ):
        mcfg = b.mechanic_data.get("cfg") or {}
        healed = _heal_unit(b, b.max_hp * float(mcfg.get("regen_hp_pct", 0.03)))
        if healed > 0:
            state.add_log(f"{b.name} Hút Linh Mộc hồi {healed} Sinh Lực.")

    # 2. Độc / Bỏng trên kẻ địch
    if b.dots:
        next_dots: list[DotEffect] = []
        dot_total = 0
        for d in b.dots:
            dot_total += d.damage
            d.turns -= 1
            if d.turns > 0:
                next_dots.append(d)
        dot_total = enemy_dot_damage(dot_total, state.abyss_affixes)
        b.dots = next_dots
        if dot_total > 0:
            b.cur_hp = max(0, b.cur_hp - dot_total)
            state.total_damage_dealt += dot_total
            if b.cur_hp <= 0 and state.mode != "raid":
                state.add_log(
                    f"{b.name} gục ngã bởi sát thương Độc/Bỏng ({dot_total})!"
                )
                _handle_enemy_defeated(state)
                return

    # 3. Giảm thời gian hiệu ứng trên kẻ địch
    was_silenced = b.silenced_turns > 0
    for attr in (
        "atk_up_turns",
        "atk_down_turns",
        "def_down_turns",
        "spd_down_turns",
        "dr_buff_turns",
        "reflect_turns",
        "no_heal_turns",
        "cc_immune_turns",
        "silenced_turns",
    ):
        val = int(getattr(b, attr))
        if val > 0:
            setattr(b, attr, val - 1)
    if b.spd_down_turns <= 0:
        b.spd_down_flat = 0
        b.spd_down_pct = 0.0

    # Nếu Câm Lặng làm hoãn Tụ Lực thì không tăng nhịp đếm Tụ Lực ở lượt bị khóa
    if not was_silenced:
        b.actions_taken += 1
    act_no = b.actions_taken

    if b.stunned or b.frozen:
        b.stunned = False
        b.frozen = False
        state.add_log(f"{b.name} bị khống chế, lỡ 1 hành động!")
        _update_boss_charging_flag(state)
        return

    # 4. Kiểm tra các cơ chế hẹn giờ của Boss trước khi đánh
    if b.mechanic_code == "thuoc_no_hen_gio" and not was_silenced:
        mcfg = b.mechanic_data.get("cfg") or {}
        timer = int(b.mechanic_data.get("bomb_timer", 0))
        if timer > 0:
            timer -= 1
            b.mechanic_data["bomb_timer"] = timer
            if timer == 0:
                exp_dmg = max(
                    1, round(p.max_hp * float(mcfg.get("explode_player_hp_pct", 0.30)))
                )
                dealt = _apply_damage_to_player(
                    state, exp_dmg, allow_reflect=False, rng=rng
                )
                state.add_log(f"Thuốc Nổ Hẹn Giờ phát nổ gây {dealt} sát thương!")
                if state.status != "active" or state.wave_index != wave_start:
                    return

    if (
        b.mechanic_code == "viem_thuan"
        and b.mechanic_data.get("shield_active")
        and not was_silenced
    ):
        mcfg = b.mechanic_data.get("cfg") or {}
        stimer = int(b.mechanic_data.get("shield_timer", 1)) - 1
        b.mechanic_data["shield_timer"] = stimer
        if stimer <= 0 and b.shield > 0:
            b.shield = 0
            b.mechanic_data["shield_active"] = False
            exp_dmg = max(
                1, round(p.max_hp * float(mcfg.get("explode_player_hp_pct", 0.60)))
            )
            dealt = _apply_damage_to_player(
                state, exp_dmg, allow_reflect=False, rng=rng
            )
            state.add_log(f"Viêm Thuẫn phát nổ hủy diệt gây {dealt} sát thương!")
            if state.status != "active" or state.wave_index != wave_start:
                return

    # 5. Tính hệ số đòn đánh (Tụ Lực + Cuồng Nộ + Cơ chế tăng Công)
    charge_every = int(gd.bosses_cfg["charge_every_actions"])
    is_charge_hit = (
        b.is_boss
        and (not was_silenced)
        and (act_no > 0)
        and (act_no % charge_every == 0)
    )
    mult = float(gd.bosses_cfg["charge_mult"]) if is_charge_hit else 1.0
    if state.player_turn >= state.enrage_turn:
        if state.player_turn >= int(gd.bosses_cfg["default_enrage_turn"]):
            mult *= float(gd.bosses_cfg["enrage_atk_mult"])
        else:
            mult *= float(
                b.mechanic_data.get("enrage_atk_mult", gd.bosses_cfg["enrage_atk_mult"])
            )

    if b.mechanic_code == "lang_hong":
        mcfg = b.mechanic_data.get("cfg") or {}
        if act_no > 0 and act_no % int(mcfg.get("every_actions", 3)) == 0:
            max_st = int(mcfg.get("max_stacks", 3))
            b.mechanic_data["howl_stacks"] = min(
                max_st, int(b.mechanic_data.get("howl_stacks", 0)) + 1
            )
        mult *= 1.0 + int(b.mechanic_data.get("howl_stacks", 0)) * float(
            mcfg.get("atk_bonus_pct", 0.10)
        )
    elif b.mechanic_code == "vo_giap":
        mcfg = b.mechanic_data.get("cfg") or {}
        if b.cur_hp < b.max_hp * float(mcfg.get("hp_threshold", 0.40)):
            mult *= 1.0 + float(mcfg.get("atk_bonus_pct", 0.30))
    elif b.mechanic_code == "han_bang_3_phase":
        mcfg = b.mechanic_data.get("cfg") or {}
        if b.cur_hp < b.max_hp * float(mcfg.get("p3_hp_threshold", 0.25)):
            mult *= 1.0 + float(mcfg.get("p3_atk_bonus_pct", 0.40))

    raw_hit, is_crit = calc_hit_damage(
        b,
        p,
        mult,
        rng,
        abyss_affixes=state.abyss_affixes,
        attacker_is_enemy=True,
        defender_is_enemy=False,
    )
    dealt = _apply_damage_to_player(state, raw_hit, allow_reflect=True, rng=rng)
    tag = " [Tụ Lực!]" if is_charge_hit else (" (Chí mạng!)" if is_crit else "")
    state.add_log(f"Lượt {max(1, state.player_turn)}: {b.name} tấn công{tag} → {dealt}")
    if state.status != "active" or state.wave_index != wave_start:
        return

    # Tam Đầu Độc Giao: đầu phụ cắn bồi thêm
    if b.mechanic_code == "tam_dau":
        extra_heads = int(b.mechanic_data.get("extra_heads", 0))
        mcfg = b.mechanic_data.get("cfg") or {}
        h_mult = float(mcfg.get("extra_head_mult", 0.30))
        for h_idx in range(extra_heads):
            sub_raw, _ = calc_hit_damage(
                b,
                p,
                h_mult,
                rng,
                abyss_affixes=state.abyss_affixes,
                attacker_is_enemy=True,
                defender_is_enemy=False,
            )
            sub_dealt = _apply_damage_to_player(
                state, sub_raw, allow_reflect=False, rng=rng
            )
            state.add_log(f"Đầu phụ #{h_idx + 2} của {b.name} cắn → {sub_dealt}")
            if state.status != "active" or state.wave_index != wave_start:
                return

    # 6. Hiệu ứng kèm theo của Yêu Thú Dị Năng & Cơ chế riêng Yêu Vương
    if b.ailment_type and b.ailment_chance > 0 and rng.random() < b.ailment_chance:
        if b.ailment_type == "poison":
            _apply_poison_to_unit(p, max(1, round(b.atk * 0.12)), 2, max_stacks=3)
        elif b.ailment_type == "burn":
            p.dots.append(
                DotEffect(kind="burn", damage=max(1, round(b.atk * 0.12)), turns=2)
            )
        elif b.ailment_type == "slow":
            _try_apply_slow_to_unit(p, 15, 2, rng)

    if b.mechanic_code == "hut_linh_moc":
        mcfg = b.mechanic_data.get("cfg") or {}
        if (
            b.cur_hp < b.max_hp * float(mcfg.get("root_hp_threshold", 0.50))
            and act_no % int(mcfg.get("root_every_actions", 4)) == 0
            and _try_apply_cc_to_player(p, float(mcfg.get("root_chance", 0.35)), rng)
        ):
            state.add_log(f"{b.name} tung Rễ Trói làm bạn bị Choáng!")
    elif b.mechanic_code == "van_doc_to_troi":
        mcfg = b.mechanic_data.get("cfg") or {}
        if rng.random() < float(mcfg.get("poison_chance", 0.35)):
            p_dmg = max(
                1, round(p.max_hp * float(mcfg.get("poison_player_hp_pct", 0.025)))
            )
            _apply_poison_to_unit(
                p, p_dmg, int(mcfg.get("poison_turns", 2)), max_stacks=3
            )
        if act_no % int(
            mcfg.get("web_every_actions", 5)
        ) == 0 and _try_apply_slow_to_unit(
            p, int(mcfg.get("web_spd_down", 30)), int(mcfg.get("web_turns", 2)), rng
        ):
            state.add_log(f"{b.name} phun Tơ Trói làm giảm Tốc!")
    elif b.mechanic_code == "da_dung_nham":
        mcfg = b.mechanic_data.get("cfg") or {}
        if rng.random() < float(mcfg.get("burn_chance", 0.30)):
            b_dmg = max(1, round(b.atk * float(mcfg.get("burn_atk_pct", 0.08))))
            p.dots.append(
                DotEffect(
                    kind="burn", damage=b_dmg, turns=int(mcfg.get("burn_turns", 2))
                )
            )
    elif b.mechanic_code == "bang_phach_giap" and not was_silenced:
        mcfg = b.mechanic_data.get("cfg") or {}
        if act_no % int(mcfg.get("every_actions", 5)) == 0:
            b.reflect_val = float(mcfg.get("reflect_pct", 0.30))
            b.reflect_turns = int(mcfg.get("duration_actions", 2))
            state.add_log(f"{b.name} bật Băng Phách Giáp (phản 30% sát thương)!")
    elif b.mechanic_code == "han_bang_3_phase":
        mcfg = b.mechanic_data.get("cfg") or {}
        if is_charge_hit:
            _try_apply_slow_to_unit(
                p,
                int(mcfg.get("p1_charge_slow_spd", 20)),
                int(mcfg.get("p1_charge_slow_turns", 2)),
                rng,
            )
        if (
            b.cur_hp < b.max_hp * float(mcfg.get("p2_hp_threshold", 0.60))
            and act_no % int(mcfg.get("p2_freeze_every_actions", 5)) == 0
            and _try_apply_cc_to_player(
                p, float(mcfg.get("p2_freeze_chance", 0.35)), rng, freeze=True
            )
        ):
            state.add_log(f"{b.name} thổi Hàn Băng Tức làm bạn bị Đóng Băng!")

    _update_boss_charging_flag(state)


def advance_until_player_turn(state: BattleState, rng: random.Random) -> BattleState:
    """Chạy thanh hành động và lượt của địch cho tới khi đến lượt người chơi bấm nút (hoặc kết thúc trận)."""
    p = state.player

    while state.status == "active":
        b = state.enemy
        if p.gauge < 1000 and b.gauge < 1000:
            p.gauge += round(
                _effective_spd(p, is_enemy=False, abyss_affixes=state.abyss_affixes)
            )
            b.gauge += round(
                _effective_spd(b, is_enemy=True, abyss_affixes=state.abyss_affixes)
            )
            continue

        if p.gauge >= b.gauge and p.gauge >= 1000:
            p.gauge -= 1000
            state.player_turn += 1
            if state.player_turn > state.max_player_turns:
                if state.mode == "raid":
                    state.status = "won"
                else:
                    state.status = "lost"
                    state.add_log(
                        f"Hết giới hạn {state.max_player_turns} lượt — Khiêu Chiến thất bại!"
                    )
                return state

            _start_player_turn(state, rng)
            if state.status != "active":
                return state

            if p.stunned or p.frozen:
                p.stunned = False
                p.frozen = False
                state.add_log(
                    f"Lượt {state.player_turn}: Bạn bị khống chế, mất 1 lượt!"
                )
                continue

            return state

        if b.gauge >= 1000:
            b.gauge -= 1000
            _execute_enemy_turn(state, rng)
            if state.status != "active":
                return state

    return state


def execute_player_action(
    state: BattleState,
    action: str,
    rng: random.Random,
    *,
    talisman: str | None = None,
    auto_advance: bool = True,
) -> BattleState:
    """Thực thi hành động của người chơi trong lượt hiện tại rồi tiến tới lượt kế tiếp."""
    if state.status != "active":
        return state

    gd = get_game_data()
    p = state.player
    wave_start = state.wave_index
    state.last_turn_logs.clear()

    if action == "flee":
        state.status = "fled"
        state.add_log(
            f"Lượt {state.player_turn}: {p.name} chủ động rút lui khỏi trận đấu."
        )
        return state

    def _same_wave_active() -> bool:
        return state.status == "active" and state.wave_index == wave_start

    def _consume_force_crit(default_flag: bool = False) -> bool:
        fc = (
            default_flag
            or (p.first_attack and p.school_id == "kiem_tu")
            or p.guaranteed_crit_next
        )
        p.guaranteed_crit_next = False
        return fc

    def _run_skill_hits(
        hits: list[float],
        *,
        pen: float = 0.0,
        force_first_crit: bool = False,
        fifth_true_shot: bool = False,
    ) -> tuple[int, int]:
        total_dmg = 0
        crit_count = 0
        for idx, h_mult in enumerate(hits):
            if not _same_wave_active():
                break
            fc = (idx == 0 and force_first_crit) or (idx == 4 and fifth_true_shot)
            h_pen = max(pen, 0.50) if (idx == 4 and fifth_true_shot) else pen
            dmg, is_c = calc_hit_damage(
                p,
                state.enemy,
                h_mult,
                rng,
                extra_pen=h_pen,
                force_crit=fc,
                dragon=p.dragon_opener(action),
                is_skill=True,
                raid_effect=state.raid_effect,
                raid_params=state.raid_params,
                abyss_affixes=state.abyss_affixes,
                attacker_is_enemy=False,
                defender_is_enemy=True,
            )
            _apply_damage_to_enemy(state, dmg, is_crit=is_c, rng=rng)
            total_dmg += dmg
            if is_c:
                crit_count += 1
        if "set_viem_ma_4" in p.effect_codes and _same_wave_active() and hits:
            _apply_burn_to_enemy(
                p, state.enemy, 0.12, 2, abyss_affixes=state.abyss_affixes
            )
        return total_dmg, crit_count

    acted_offensively = False

    if action == "potion":
        if p.potions_left <= 0:
            raise ValueError("Bạn đã dùng hết Hồi Huyết Đan trong trận này.")
        p.potions_left -= 1
        healed = _heal_unit(
            p, p.max_hp * 0.30, is_player=True, abyss_affixes=state.abyss_affixes
        )
        state.add_log(
            f"Lượt {state.player_turn}: Dùng Hồi Huyết Đan → hồi {healed} Sinh Lực."
        )

    elif action == "big_potion":
        if p.big_potion_used:
            raise ValueError("Mỗi trận chỉ được dùng tối đa 1 viên Đại Hoàn Đan.")
        p.big_potion_used = True
        healed = _heal_unit(
            p, p.max_hp * 0.50, is_player=True, abyss_affixes=state.abyss_affixes
        )
        state.add_log(
            f"Lượt {state.player_turn}: Dùng Đại Hoàn Đan → hồi {healed} Sinh Lực."
        )

    elif action == "guard":
        p.guarding = True
        healed = _heal_unit(
            p, p.max_hp * 0.05, is_player=True, abyss_affixes=state.abyss_affixes
        )
        state.add_log(
            f"Lượt {state.player_turn}: Thủ Thế (−50% sát thương nhận, hồi {healed} Sinh Lực)."
        )

    elif action == "weapon_skill":
        if not p.weapon_id or p.weapon_id not in gd.weapons:
            raise ValueError("Bạn chưa trang bị Vũ Khí Chính.")
        if p.weapon_cd > 0:
            raise ValueError(f"Binh Khí Kỹ còn hồi {p.weapon_cd} lượt.")
        w_cfg = gd.weapons[p.weapon_id]
        s_cfg = w_cfg["skill"]
        fc = _consume_force_crit(False)
        fifth_shot = ("unique_thien_co_no" in p.effect_codes) and (
            p.weapon_id == "co_quan_no"
        )
        dmg, crits = _run_skill_hits(
            [float(x) for x in s_cfg["hits"]],
            pen=float(s_cfg.get("pen", 0.0)),
            force_first_crit=fc,
            fifth_true_shot=fifth_shot,
        )
        # Tinh Hà Phù Bút: cộng thêm (15% + 1.5%*r) SL hiện tại của địch (trần (3.0 + 0.3*r)× Công với boss)
        if "unique_tinh_ha_phu_but" in p.effect_codes and _same_wave_active():
            cur_hp_pct = _mythic_param(p, "tinh_ha_phu_but", "cur_hp_pct", 0.15, 0.015)
            max_atk_cap = _mythic_param(p, "tinh_ha_phu_but", "max_atk_cap", 3.00, 0.30)
            bonus_raw = state.enemy.cur_hp * cur_hp_pct
            if state.enemy.is_boss:
                bonus_raw = min(bonus_raw, _effective_player_atk(p) * max_atk_cap)
            bonus_dmg = max(1, round(bonus_raw))
            _apply_damage_to_enemy(state, bonus_dmg, is_crit=False, rng=rng)
            dmg += bonus_dmg

        if s_cfg.get("heal_dmg_pct"):
            _heal_unit(
                p,
                dmg * float(s_cfg["heal_dmg_pct"]),
                is_player=True,
                abyss_affixes=state.abyss_affixes,
            )
        if s_cfg.get("heal_hp_pct"):
            _heal_unit(
                p,
                p.max_hp * float(s_cfg["heal_hp_pct"]),
                is_player=True,
                abyss_affixes=state.abyss_affixes,
            )
        if _same_wave_active():
            b_cur = state.enemy
            if s_cfg.get("atk_down"):
                b_cur.atk_down_val = max(b_cur.atk_down_val, float(s_cfg["atk_down"]))
                b_cur.atk_down_turns = max(
                    b_cur.atk_down_turns,
                    _debuff_turns_from_player(p, int(s_cfg.get("atk_down_turns", 2))),
                )
            if s_cfg.get("spd_down"):
                _try_apply_slow_to_unit(
                    b_cur,
                    int(s_cfg["spd_down"]),
                    _debuff_turns_from_player(p, int(s_cfg.get("spd_down_turns", 2))),
                    rng,
                )
            if s_cfg.get("stun"):
                stun_chance = float(s_cfg["stun"])
                if "unique_loi_am_song_chuy" in p.effect_codes and b_cur.shield > 0:
                    stun_chance = 1.0
                _try_apply_cc_to_enemy(b_cur, stun_chance, rng)
            if s_cfg.get("gauge_pull"):
                b_cur.gauge = max(0, b_cur.gauge - int(s_cfg["gauge_pull"]))
        if s_cfg.get("cleanse_one"):
            if p.dots:
                p.dots.pop(0)
            elif p.spd_down_turns > 0:
                p.spd_down_turns = 0
                p.spd_down_flat = 0
            elif p.atk_down_turns > 0:
                p.atk_down_turns = 0

        cd_val = int(s_cfg["cd"]) - (1 if p.two_handed else 0)
        if "unique_tinh_ha_phu_but" in p.effect_codes:
            cd_val -= 1
        p.weapon_cd = max(1, cd_val)
        acted_offensively = True
        crit_txt = " (Bạo Kích!)" if crits > 0 else ""
        state.add_log(f"Lượt {state.player_turn}: {s_cfg['name']} → {dmg}{crit_txt}")

    elif action == "offhand_skill":
        if p.two_handed or not p.offhand_id or p.offhand_id not in gd.offhands:
            raise ValueError(
                "Bạn không có Vũ Khí Phụ khả dụng (hoặc đang cầm vũ khí Song Thủ)."
            )
        if p.offhand_cd > 0:
            raise ValueError(f"Phụ Khí Kỹ còn hồi {p.offhand_cd} lượt.")
        o_cfg = gd.offhands[p.offhand_id]
        s_cfg = o_cfg["skill"]
        stype = str(s_cfg["type"])

        if stype == "shield":
            sh = max(1, round(p.max_hp * float(s_cfg["shield_hp_pct"])))
            p.shield = max(p.shield, p.shield_amount(sh))
            state.add_log(
                f"Lượt {state.player_turn}: {s_cfg['name']} → tạo khiên {sh}."
            )
        elif stype == "heal":
            healed = _heal_unit(
                p,
                p.max_hp * float(s_cfg["heal_hp_pct"]),
                is_player=True,
                abyss_affixes=state.abyss_affixes,
            )
            p.atk_up_val = max(p.atk_up_val, float(s_cfg.get("atk_up", 0.15)))
            p.atk_up_turns = max(p.atk_up_turns, int(s_cfg.get("atk_up_turns", 2)))
            state.add_log(
                f"Lượt {state.player_turn}: {s_cfg['name']} → hồi {healed} SL, +15% Công."
            )
        elif stype == "reflect":
            p.reflect_val = max(p.reflect_val, float(s_cfg["reflect_pct"]))
            p.reflect_turns = max(p.reflect_turns, int(s_cfg["reflect_turns"]))
            state.add_log(
                f"Lượt {state.player_turn}: {s_cfg['name']} → phản 50% sát thương trong 2 lượt."
            )
        elif stype == "cleanse":
            p.dots.clear()
            p.atk_down_turns = 0
            p.def_down_turns = 0
            p.spd_down_turns = 0
            p.spd_down_flat = 0
            p.spd_down_pct = 0.0
            p.no_heal_turns = 0
            p.cc_immune_turns = max(
                p.cc_immune_turns, int(s_cfg.get("cc_immune_turns", 2))
            )
            state.add_log(
                f"Lượt {state.player_turn}: {s_cfg['name']} → tịnh hóa hiệu ứng xấu & miễn khống chế!"
            )
        elif stype == "dmg":
            fc = _consume_force_crit(False)
            dmg, _ = _run_skill_hits(
                [float(x) for x in s_cfg["hits"]], force_first_crit=fc
            )
            burned = False
            if _same_wave_active():
                burned = _apply_burn_to_enemy(
                    p,
                    state.enemy,
                    float(s_cfg.get("burn_atk_pct", 0.15)),
                    int(s_cfg.get("burn_turns", 2)),
                    abyss_affixes=state.abyss_affixes,
                )
            acted_offensively = True
            burn_txt = " + gây Bỏng." if burned else "."
            state.add_log(
                f"Lượt {state.player_turn}: {s_cfg['name']} → {dmg}{burn_txt}"
            )
        elif stype == "stun":
            fc = _consume_force_crit(False)
            dmg, _ = _run_skill_hits(
                [float(x) for x in s_cfg["hits"]], force_first_crit=fc
            )
            stunned = (
                _try_apply_cc_to_enemy(state.enemy, float(s_cfg.get("stun", 0.40)), rng)
                if _same_wave_active()
                else False
            )
            acted_offensively = True
            st_txt = " (Choáng!)" if stunned else ""
            state.add_log(f"Lượt {state.player_turn}: {s_cfg['name']} → {dmg}{st_txt}")
        elif stype == "debuff":
            fc = _consume_force_crit(False)
            dmg, _ = _run_skill_hits(
                [float(x) for x in s_cfg["hits"]], force_first_crit=fc
            )
            if _same_wave_active():
                b_cur = state.enemy
                turns = _debuff_turns_from_player(p, int(s_cfg.get("turns", 2)))
                b_cur.atk_down_val = max(
                    b_cur.atk_down_val, float(s_cfg.get("atk_down", 0.20))
                )
                b_cur.atk_down_turns = max(b_cur.atk_down_turns, turns)
                _try_apply_slow_to_unit(
                    b_cur, int(s_cfg.get("spd_down", 15)), turns, rng
                )
            acted_offensively = True
            state.add_log(
                f"Lượt {state.player_turn}: {s_cfg['name']} → {dmg} (giảm Công & Tốc địch)."
            )
        elif stype == "puppet":
            alive = [pup for pup in p.puppets if pup.cur_hp > 0]
            if alive:
                boost = float(s_cfg.get("boost_existing_atk_pct", 0.15))
                for pup in alive:
                    pup.atk_factor += boost
                state.add_log(
                    f"Lượt {state.player_turn}: {s_cfg['name']} → cường hóa Khôi Lỗi (+15% Công)."
                )
            else:
                has_xao_thu = "unique_xao_thu_khoi_ti" in p.effect_codes
                has_van_co = "unique_van_co_khoi_ti" in p.effect_codes
                xao_thu_atk = (
                    float(gd.uniques["xao_thu_khoi_ti"]["puppet_atk_bonus"])
                    if has_xao_thu
                    else 0.0
                )
                van_co_atk = (
                    _mythic_param(p, "van_co_khoi_ti", "puppet_atk_bonus", 0.0, 0.05)
                    if has_van_co
                    else 0.0
                )
                extra_atk = xao_thu_atk + van_co_atk
                explode_mult = (
                    _mythic_param(
                        p,
                        "van_co_khoi_ti",
                        "explode_mult",
                        float(gd.uniques["van_co_khoi_ti"]["explode_mult"]),
                        0.25,
                    )
                    if has_van_co
                    else 0.0
                )
                khoi_mult = 1.0 + _engraving_pct(p, "lv_khoi_linh", 22.5)
                pup_hp = max(
                    1, round(p.max_hp * float(s_cfg["puppet_hp_pct"]) * khoi_mult)
                )
                p.puppets.append(
                    PuppetState(
                        name="Khôi Lỗi Phụ",
                        max_hp=pup_hp,
                        cur_hp=pup_hp,
                        atk_factor=(float(s_cfg["puppet_atk_pct"]) + extra_atk)
                        * khoi_mult,
                        share=float(s_cfg["puppet_share"]),
                        temp_turns=int(s_cfg.get("puppet_turns", 3)),
                        inherit_pen=has_xao_thu,
                        explode_mult=explode_mult,
                    )
                )
                state.add_log(
                    f"Lượt {state.player_turn}: {s_cfg['name']} → dựng Khôi Lỗi Phụ ({pup_hp} SL)."
                )

        p.offhand_cd = int(s_cfg["cd"])

    elif action == "signature":
        if not p.school_id or p.school_id not in gd.schools:
            raise ValueError("Bạn chưa chọn Lưu Phái.")
        sch_cfg = gd.schools[p.school_id]
        sig = sch_cfg["signature"]

        if p.school_id == "kiem_tu":
            if p.sig_cd > 0:
                raise ValueError(f"Kiếm Lai! còn hồi {p.sig_cd} lượt.")
            fc = _consume_force_crit(p.first_attack)
            dmg, crits = _run_skill_hits([2.20], pen=0.30, force_first_crit=fc)
            p.sword_boost_turns = 2
            p.sig_cd = int(sig["cd"])
            acted_offensively = True
            state.add_log(
                f'Lượt {state.player_turn}: "Kiếm Lai!" → {dmg}{" (Bạo Kích!)" if crits else ""}'
            )

        elif p.school_id == "vo_phu":
            if p.sig_cd > 0:
                raise ValueError(f"Thần Nhân Lôi Cổ Thức còn hồi {p.sig_cd} lượt.")
            hits = [0.70, 0.90, 1.10]
            if p.stacks >= 4:
                hits.append(1.30)
            fc = _consume_force_crit(False)
            dmg, _ = _run_skill_hits(hits, force_first_crit=fc)
            p.sig_cd = int(sig["cd"])
            acted_offensively = True
            state.add_log(
                f"Lượt {state.player_turn}: Thần Nhân Lôi Cổ Thức ({len(hits)} quyền) → {dmg}"
            )

        elif p.school_id == "phu_luc":
            if p.talisman_cd > 0:
                raise ValueError(
                    f"Phù Lục Bảo Hạp cần chờ {p.talisman_cd} lượt giữa hai lá phù."
                )
            t_choice = talisman
            if not t_choice:
                for cand in ("loi", "cam", "kim"):
                    if p.talismans.get(cand, 0) > 0:
                        t_choice = cand
                        break
            if (
                t_choice not in ("loi", "kim", "cam")
                or p.talismans.get(t_choice, 0) <= 0
            ):
                raise ValueError("Lá phù này đã dùng hết, hãy chờ Phù Đạo vẽ lại.")
            p.talismans[t_choice] = 0
            p.talisman_cd = 2

            if t_choice == "loi":
                fc = _consume_force_crit(False)
                dmg, crits = _run_skill_hits([2.40], pen=0.25, force_first_crit=fc)
                acted_offensively = True
                state.add_log(
                    f"Lượt {state.player_turn}: Lôi Phù → {dmg}{' (Bạo Kích!)' if crits else ''}"
                )
            elif t_choice == "kim":
                sh = max(1, round(p.max_hp * 0.25))
                p.shield = max(p.shield, p.shield_amount(sh))
                p.dr_buff_val = max(p.dr_buff_val, 0.20)
                p.dr_buff_turns = max(p.dr_buff_turns, 3)
                state.add_log(
                    f"Lượt {state.player_turn}: Kim Giáp Phù → khiên {sh} & −20% sát thương nhận."
                )
            elif t_choice == "cam":
                fc = _consume_force_crit(False)
                dmg, _ = _run_skill_hits([1.00], force_first_crit=fc)
                if _same_wave_active():
                    b_cur = state.enemy
                    b_cur.spd_down_pct = max(b_cur.spd_down_pct, 0.20)
                    b_cur.spd_down_turns = max(b_cur.spd_down_turns, 3)
                    b_cur.no_heal_turns = max(b_cur.no_heal_turns, 3)
                acted_offensively = True
                state.add_log(
                    f"Lượt {state.player_turn}: Sơn Thủy Cấm Chế Phù → {dmg} (giảm Tốc & cấm hồi máu)."
                )

        elif p.school_id == "nho_gia":
            if p.sig_cd > 0:
                raise ValueError(f"Ngôn Xuất Pháp Tùy còn hồi {p.sig_cd} lượt.")
            fc = _consume_force_crit(False)
            dmg, _ = _run_skill_hits([2.00], force_first_crit=fc)
            if _same_wave_active():
                b_cur = state.enemy
                b_cur.def_down_val = max(b_cur.def_down_val, 0.25)
                b_cur.def_down_turns = max(b_cur.def_down_turns, 3)
            p.sig_cd = int(sig["cd"])
            acted_offensively = True
            state.add_log(
                f"Lượt {state.player_turn}: Ngôn Xuất Pháp Tùy ('Phá') → {dmg} (−25% Thủ địch)."
            )

        elif p.school_id == "binh_gia":
            if p.sig_cd > 0:
                raise ValueError(f"Giáp Hoàn Hóa Khải còn hồi {p.sig_cd} lượt.")
            sh = max(1, round(p.max_hp * 0.30))
            p.shield = max(p.shield, p.shield_amount(sh))
            p.giap_hoan_turns = 3
            p.sig_cd = int(sig["cd"])
            state.add_log(
                f"Lượt {state.player_turn}: Giáp Hoàn Hóa Khải → khiên {sh}, +20% Thủ & phản đòn."
            )

        elif p.school_id == "mac_gia":
            if p.sig_cd > 0:
                raise ValueError(f"Mặc Thủ còn hồi {p.sig_cd} lượt.")
            if not p.puppets:
                has_xao_thu = "unique_xao_thu_khoi_ti" in p.effect_codes
                has_van_co = "unique_van_co_khoi_ti" in p.effect_codes
                van_co_atk = (
                    _mythic_param(p, "van_co_khoi_ti", "puppet_atk_bonus", 0.0, 0.05)
                    if has_van_co
                    else 0.0
                )
                explode_mult = (
                    _mythic_param(
                        p,
                        "van_co_khoi_ti",
                        "explode_mult",
                        float(gd.uniques["van_co_khoi_ti"]["explode_mult"]),
                        0.25,
                    )
                    if has_van_co
                    else 0.0
                )
                khoi_mult = 1.0 + _engraving_pct(p, "lv_khoi_linh", 22.5)
                pup_hp = max(1, round(p.max_hp * 0.40 * khoi_mult))
                p.puppets.append(
                    PuppetState(
                        name="Bản Mệnh Khôi Lỗi",
                        max_hp=pup_hp,
                        cur_hp=round(pup_hp * 0.50),
                        atk_factor=(0.55 + (0.30 if has_xao_thu else 0.0) + van_co_atk)
                        * khoi_mult,
                        share=0.30,
                        fort_turns=2,
                        inherit_pen=has_xao_thu,
                        explode_mult=explode_mult,
                    )
                )
            else:
                lead = p.puppets[0]
                if lead.cur_hp <= 0:
                    lead.cur_hp = max(1, round(lead.max_hp * 0.50))
                lead.fort_turns = 2
            p.sig_cd = int(sig["cd"])
            state.add_log(
                f"Lượt {state.player_turn}: Mặc Thủ → Khôi Lỗi hóa lũy gánh 60% sát thương!"
            )

    elif action == "basic":
        fc = _consume_force_crit(False)
        dmg, is_c = calc_hit_damage(
            p,
            state.enemy,
            1.0,
            rng,
            force_crit=fc,
            is_basic=True,
            raid_effect=state.raid_effect,
            raid_params=state.raid_params,
            abyss_affixes=state.abyss_affixes,
            attacker_is_enemy=False,
            defender_is_enemy=True,
        )
        _apply_damage_to_enemy(state, dmg, is_crit=is_c, is_basic=True, rng=rng)
        total_basic = dmg

        # Quyền Sáo: đòn thường bồi thêm 15% Công
        if p.double_basic_mult > 0 and _same_wave_active():
            d2, c2 = calc_hit_damage(
                p,
                state.enemy,
                p.double_basic_mult,
                rng,
                is_basic=True,
                raid_effect=state.raid_effect,
                raid_params=state.raid_params,
                abyss_affixes=state.abyss_affixes,
                attacker_is_enemy=False,
                defender_is_enemy=True,
            )
            _apply_damage_to_enemy(state, d2, is_crit=c2, is_basic=True, rng=rng)
            total_basic += d2

        # Hư Vô Song Kiếm: đòn thường chém lần 2 gây (50% + 6%*r) Công
        if "unique_hu_vo_song_kiem" in p.effect_codes and _same_wave_active():
            second_mult = _mythic_param(
                p, "hu_vo_song_kiem", "second_hit_mult", 0.50, 0.06
            )
            d_hu, c_hu = calc_hit_damage(
                p,
                state.enemy,
                second_mult,
                rng,
                is_basic=True,
                raid_effect=state.raid_effect,
                raid_params=state.raid_params,
                abyss_affixes=state.abyss_affixes,
                attacker_is_enemy=False,
                defender_is_enemy=True,
            )
            _apply_damage_to_enemy(state, d_hu, is_crit=c_hu, is_basic=True, rng=rng)
            total_basic += d_hu

        # Bá Vương Thương: >= 3 tầng Quyền Ý / Sát Khí gây thêm 40% Công
        if (
            "unique_ba_vuong_thuong" in p.effect_codes
            and p.stacks >= 3
            and _same_wave_active()
        ):
            d_bv, c_bv = calc_hit_damage(
                p,
                state.enemy,
                0.40,
                rng,
                is_basic=True,
                raid_effect=state.raid_effect,
                raid_params=state.raid_params,
                abyss_affixes=state.abyss_affixes,
                attacker_is_enemy=False,
                defender_is_enemy=True,
            )
            _apply_damage_to_enemy(state, d_bv, is_crit=c_bv, is_basic=True, rng=rng)
            total_basic += d_bv

        if p.school_id == "vo_phu":
            p.stacks = min(5, p.stacks + 1)

        acted_offensively = True
        state.add_log(
            f"Lượt {state.player_turn}: Đánh thường → {total_basic}{' (Bạo Kích!)' if is_c else ''}"
        )

    else:
        raise ValueError(f"Hành động chiến đấu không hợp lệ: {action}")

    if acted_offensively:
        p.first_attack = False

    # Phi kiếm Ôn Dưỡng (Kiếm Tu) chém bồi sau mỗi lượt người chơi
    if p.school_id == "kiem_tu" and _same_wave_active():
        sw_mult = 0.30 if p.sword_boost_turns > 0 else 0.12
        sw_dmg, sw_crit = calc_hit_damage(
            p,
            state.enemy,
            sw_mult,
            rng,
            raid_effect=state.raid_effect,
            raid_params=state.raid_params,
            abyss_affixes=state.abyss_affixes,
            attacker_is_enemy=False,
            defender_is_enemy=True,
        )
        _apply_damage_to_enemy(
            state, sw_dmg, is_crit=sw_crit, allow_reflect=False, rng=rng
        )

    # Khôi Lỗi hành động ngay sau chủ
    if p.puppets and state.status == "active":
        for pup in list(p.puppets):
            if pup.cur_hp <= 0 or state.status != "active":
                continue
            if state.wave_index == wave_start:
                pup_pen = 0.0 if pup.inherit_pen else -p.pen
                pup_dmg, _ = calc_hit_damage(
                    p,
                    state.enemy,
                    pup.atk_factor,
                    rng,
                    extra_pen=pup_pen,
                    allow_crit=False,
                    raid_effect=state.raid_effect,
                    raid_params=state.raid_params,
                    abyss_affixes=state.abyss_affixes,
                    attacker_is_enemy=False,
                    defender_is_enemy=True,
                )
                _apply_damage_to_enemy(
                    state,
                    pup_dmg,
                    is_crit=False,
                    allow_lifesteal=False,
                    allow_reflect=False,
                    rng=rng,
                )
            if pup.fort_turns > 0:
                pup.fort_turns -= 1
            if pup.temp_turns > 0:
                pup.temp_turns -= 1
                if pup.temp_turns <= 0:
                    pup.cur_hp = 0

    # Khai Thiên Đao (Đỏ): cứ mỗi 5 lượt tự động chém (400% + 25%*r) Công xuyên 100% Thủ
    if (
        "unique_khai_thien_dao" in p.effect_codes
        and state.player_turn % 5 == 0
        and _same_wave_active()
    ):
        kt_mult = _mythic_param(p, "khai_thien_dao", "strike_mult", 4.00, 0.25)
        kt_dmg, kt_crit = calc_hit_damage(
            p,
            state.enemy,
            kt_mult,
            rng,
            extra_pen=1.0,
            is_skill=True,
            raid_effect=state.raid_effect,
            raid_params=state.raid_params,
            abyss_affixes=state.abyss_affixes,
            attacker_is_enemy=False,
            defender_is_enemy=True,
        )
        _apply_damage_to_enemy(
            state, kt_dmg, is_crit=kt_crit, allow_reflect=False, rng=rng
        )
        state.add_log(f"Khai Thiên Nhất Kích giáng xuống → {kt_dmg}!")

    # Thánh Nhân Giới Xích (Đỏ): cứ mỗi 5 lượt Câm Lặng địch 1 lượt
    if (
        "unique_thanh_nhan_gioi_xich" in p.effect_codes
        and state.player_turn % 5 == 0
        and _same_wave_active()
    ):
        state.enemy.silenced_turns = max(state.enemy.silenced_turns, 1)
        state.add_log(f"Thánh Ngôn phong ấn {state.enemy.name} (Câm Lặng 1 lượt)!")

    # Thiên Kiếp Lôi Kiếp: cuối mỗi 3 lượt người chơi, giáng Thiên Lôi theo SL tối đa (đi qua Thủ Thế/Khôi Lỗi/Khiên)
    if (
        "loi_kiep" in state.abyss_affixes
        and state.player_turn > 0
        and state.player_turn % 3 == 0
        and state.status == "active"
    ):
        thunder_raw = max(1, round(p.max_hp * affix_value("loi_kiep", "hp_pct") / 100))
        dealt_th = _apply_damage_to_player(
            state, thunder_raw, allow_reflect=False, rng=rng
        )
        state.add_log(f"Thiên Kiếp [Lôi Kiếp] giáng xuống → {dealt_th} sát thương!")

    if auto_advance and state.status == "active":
        advance_until_player_turn(state, rng)

    return state


def run_auto_battle(
    state: BattleState,
    rng: random.Random,
    *,
    allow_big_potion: bool = False,
) -> BattleState:
    """Chạy tự động toàn bộ trận đấu (hoặc từ lượt hiện tại đến khi kết thúc)."""
    if state.player_turn == 0 and state.status == "active":
        advance_until_player_turn(state, rng)
    while state.status == "active":
        act, param = choose_ai_action(state, allow_big_potion=allow_big_potion)
        execute_player_action(state, act, rng, talisman=param, auto_advance=True)
    return state
