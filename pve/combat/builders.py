"""Khởi tạo Combatant & BattleState cho người chơi, Yêu Thú, Yêu Vương, Hung Thú và Tâm Ma Vực."""

from __future__ import annotations

import copy
import random
from typing import Any

from pve.abyss import affix_value, compute_abyss_wave_configs, is_abyss_boss_floor
from pve.combat.model import BattleState, Combatant, DotEffect, PuppetState
from pve.constants import ABYSS_AFFIX_IDS
from pve.data import get_game_data
from pve.progression import floor_to_zone
from pve.stats import CharacterStats


def _engraving_pct(unit: Combatant, code: str, default_pct: float) -> float:
    if code not in unit.engraving_codes and code not in unit.engraving_vals:
        return 0.0
    raw = float(unit.engraving_vals.get(code, default_pct))
    if raw <= 0.0:
        return 0.0
    return raw if raw < 1.0 else (raw / 100.0)


def _engraving_flat(unit: Combatant, code: str, default_val: float) -> float:
    if code not in unit.engraving_codes and code not in unit.engraving_vals:
        return 0.0
    return max(0.0, float(unit.engraving_vals.get(code, default_val)))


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


def build_player_combatant(
    stats: CharacterStats,
    *,
    name: str = "Tu Sĩ",
    potions: int = 0,
) -> Combatant:
    """Tạo Combatant người chơi từ `CharacterStats` đã gộp trang bị và hiệu ứng đầu trận."""
    gd = get_game_data()
    p = Combatant(
        name=name,
        level=stats.level,
        max_hp=stats.hp,
        cur_hp=stats.hp,
        atk=stats.atk,
        def_=stats.def_,
        spd=stats.spd,
        crit=stats.crit,
        cdmg=stats.cdmg,
        pen=stats.pen / 100.0,
        ls=stats.ls / 100.0,
        boss_dmg=stats.boss_dmg / 100.0,
        dr=stats.dr / 100.0,
        ten=stats.ten / 100.0,
        regen=stats.regen / 100.0,
        skill_dmg_pct=stats.skill_dmg_pct / 100.0,
        double_basic_mult=stats.double_basic_mult,
        is_boss=False,
        school_id=stats.school_id,
        weapon_id=stats.weapon_id,
        offhand_id=None if stats.two_handed else stats.offhand_id,
        two_handed=stats.two_handed,
        effect_codes=list(stats.effect_codes),
        engraving_codes=list(getattr(stats, "engraving_codes", None) or []),
        engraving_vals={
            str(k): float(v)
            for k, v in (getattr(stats, "engraving_vals", None) or {}).items()
        },
        refine_map={
            str(k): int(v)
            for k, v in (getattr(stats, "refine_map", None) or {}).items()
        },
        potions_left=max(0, int(potions)),
    )

    if stats.healing_pct:
        p.mechanic_data["healing_pct"] = stats.healing_pct

    # Khởi tạo Khôi Lỗi Mặc Gia (Khôi Lỗi Hộ Chủ)
    has_xao_thu = "unique_xao_thu_khoi_ti" in p.effect_codes
    has_van_co = "unique_van_co_khoi_ti" in p.effect_codes
    xao_thu_atk = (
        float(gd.uniques["xao_thu_khoi_ti"]["puppet_atk_bonus"]) if has_xao_thu else 0.0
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
    khoi_linh_mult = 1.0 + _engraving_pct(p, "lv_khoi_linh", 22.5)

    if p.school_id == "mac_gia":
        pcfg = gd.schools["mac_gia"]["passive"]
        pup_hp = max(1, round(p.max_hp * float(pcfg["puppet_hp_pct"]) * khoi_linh_mult))
        p.puppets.append(
            PuppetState(
                name="Bản Mệnh Khôi Lỗi",
                max_hp=pup_hp,
                cur_hp=pup_hp,
                atk_factor=(float(pcfg["puppet_atk_pct"]) + extra_atk) * khoi_linh_mult,
                share=float(pcfg["puppet_share"]),
                inherit_pen=has_xao_thu,
                explode_mult=explode_mult,
            )
        )

    # Vạn Cơ Khôi Ti (Đỏ): đầu trận có thêm 1 Khôi Lỗi Thiên Cơ
    if has_van_co:
        ocfg = gd.offhands["khoi_loi_ti"]["skill"]
        pup_hp = max(1, round(p.max_hp * float(ocfg["puppet_hp_pct"]) * khoi_linh_mult))
        p.puppets.append(
            PuppetState(
                name="Thiên Cơ Khôi Lỗi",
                max_hp=pup_hp,
                cur_hp=pup_hp,
                atk_factor=(float(ocfg["puppet_atk_pct"]) + extra_atk) * khoi_linh_mult,
                share=float(ocfg["puppet_share"]),
                temp_turns=0,
                inherit_pen=has_xao_thu,
                explode_mult=explode_mult,
            )
        )

    # Hook đầu trận của Set, Unique & Linh Văn
    if "set_han_long_4" in p.effect_codes:
        sh_pct = float(gd.sets["han_long"]["bonus_4"]["start_shield_hp_pct"])
        p.shield = max(p.shield, p.shield_amount(round(p.max_hp * sh_pct)))

    khai_thuan_pct = _engraving_pct(p, "lv_khai_thuan", 11.5)
    if khai_thuan_pct > 0:
        p.shield += p.shield_amount(max(1, round(p.max_hp * khai_thuan_pct)))

    if "unique_truy_phong_hai" in p.effect_codes:
        p.gauge += 1000

    toc_hanh = _engraving_flat(p, "lv_toc_hanh", 200.0)
    if toc_hanh > 0:
        p.gauge += round(toc_hanh)

    if "unique_suong_hoa_dao_bao" in p.effect_codes:
        p.opening_dr_turns = int(gd.uniques["suong_hoa_dao_bao"]["turns"])

    return p


def build_monster_combatant(
    floor: int,
    rng: random.Random,
    *,
    archetype_id: str | None = None,
    force_elite: bool | None = None,
) -> tuple[Combatant, bool, str]:
    """Sinh Yêu Thú ở tầng `floor` (1..50). Trả về `(monster, is_elite, archetype_id)`."""
    gd = get_game_data()
    lv = max(1, min(50, int(floor)))
    zone_id = floor_to_zone(lv)
    mcfg = gd.monsters_cfg
    f = mcfg["base_formula"]

    base_hp = (
        float(f["hp"]["quad"]) * lv * lv
        + float(f["hp"]["lin"]) * lv
        + float(f["hp"]["const"])
    )
    base_atk = (
        float(f["atk"]["quad"]) * lv * lv
        + float(f["atk"]["lin"]) * lv
        + float(f["atk"]["const"])
    )
    base_def = (
        float(f["def"]["quad"]) * lv * lv
        + float(f["def"]["lin"]) * lv
        + float(f["def"]["const"])
    )

    arch_keys = list(mcfg["archetypes"].keys())
    arch_key: str = (
        archetype_id
        if archetype_id is not None and archetype_id in mcfg["archetypes"]
        else str(rng.choice(arch_keys))
    )
    arch = mcfg["archetypes"][arch_key]

    elite_cfg = mcfg["elite"]
    is_elite = (
        force_elite
        if force_elite is not None
        else (rng.random() < float(elite_cfg["spawn_chance"]))
    )

    hp_mult = float(arch["hp_mult"]) * (
        float(elite_cfg["hp_mult"]) if is_elite else 1.0
    )
    atk_mult = float(arch["atk_mult"]) * (
        float(elite_cfg["atk_mult"]) if is_elite else 1.0
    )
    def_mult = float(arch["def_mult"]) * (
        float(elite_cfg["def_mult"]) if is_elite else 1.0
    )

    raw_name = str(mcfg["names_by_zone"][str(zone_id)][arch_key])
    name = f"{raw_name} [Tinh Anh]" if is_elite else raw_name

    ailment_chance = float(arch.get("ailment_chance", 0.0))
    ailment_type = (
        str(gd.zones[zone_id]["special_ailment"]) if ailment_chance > 0 else None
    )

    hp_val = max(1, round(base_hp * hp_mult))
    enemy = Combatant(
        name=name,
        level=lv,
        max_hp=hp_val,
        cur_hp=hp_val,
        atk=max(1, round(base_atk * atk_mult)),
        def_=max(0, round(base_def * def_mult)),
        spd=int(arch["spd"]),
        crit=float(f["crit"]),
        cdmg=float(f["cdmg"]),
        is_boss=False,
        ailment_type=ailment_type,
        ailment_chance=ailment_chance,
    )
    return enemy, is_elite, arch_key


def build_monster_battle(
    player_stats: CharacterStats,
    floor: int,
    rng: random.Random,
    *,
    player_name: str = "Tu Sĩ",
    archetype_id: str | None = None,
    force_elite: bool | None = None,
) -> tuple[BattleState, bool]:
    """Khởi tạo trận Săn Yêu tự động (không dùng Hồi Huyết Đan)."""
    player = build_player_combatant(player_stats, name=player_name, potions=0)
    monster, is_elite, _ = build_monster_combatant(
        floor,
        rng,
        archetype_id=archetype_id,
        force_elite=force_elite,
    )
    state = BattleState(
        mode="hunt",
        player=player,
        enemy=monster,
        max_player_turns=50,
        enrage_turn=999,
    )
    return state, is_elite


def build_boss_battle(
    player_stats: CharacterStats,
    floor: int,
    *,
    player_name: str = "Tu Sĩ",
    enable_mechanics: bool = True,
) -> BattleState:
    """Khởi tạo trận Khiêu Chiến Yêu Vương / Tiểu Yêu Vương theo lượt (3 Hồi Huyết Đan miễn phí)."""
    gd = get_game_data()
    bcfg = gd.bosses_by_floor[int(floor)]
    player = build_player_combatant(player_stats, name=player_name, potions=3)

    mech = bcfg.get("mechanic") or {}
    m_code = str(mech.get("code")) if (enable_mechanics and mech.get("code")) else None
    m_data: dict[str, Any] = {"cfg": dict(mech)} if m_code else {}
    if bcfg.get("enrage_atk_mult"):
        m_data["enrage_atk_mult"] = float(bcfg["enrage_atk_mult"])

    hp_val = int(bcfg["hp"])
    boss = Combatant(
        name=str(bcfg["name"]),
        level=int(bcfg["level"]),
        max_hp=hp_val,
        cur_hp=hp_val,
        atk=int(bcfg["atk"]),
        def_=int(bcfg["def"]),
        spd=int(bcfg["spd"]),
        crit=float(bcfg.get("crit", 5)),
        cdmg=float(bcfg.get("cdmg", 150)),
        is_boss=True,
        mechanic_code=m_code,
        mechanic_data=m_data,
    )

    charge_every = int(gd.bosses_cfg["charge_every_actions"])
    enrage_turn = int(bcfg.get("enrage_turn", gd.bosses_cfg["default_enrage_turn"]))
    max_turns = int(gd.bosses_cfg["max_player_turns"])

    return BattleState(
        mode="boss",
        player=player,
        enemy=boss,
        max_player_turns=max_turns,
        enrage_turn=enrage_turn,
        boss_charging=((boss.actions_taken + 1) % charge_every == 0),
    )


def build_raid_battle(
    player_stats: CharacterStats,
    boss_id: str,
    raid_level: int,
    current_hp: int,
    max_hp: int,
    *,
    player_name: str = "Tu Sĩ",
) -> BattleState:
    """Khởi tạo 1 lượt tấn công Hung Thú Giáng Thế (tự động 10 lượt hoặc 6 lượt ở phase Diệt Thế)."""
    gd = get_game_data()
    rcfg = gd.raids_cfg
    bcfg = gd.raid_bosses[boss_id]
    sf = rcfg["stat_formula"]
    lv = max(10, int(raid_level))

    base_atk = float(sf["atk_mult"]) * (
        float(sf["atk_quad"]) * lv * lv
        + float(sf["atk_lin"]) * lv
        + float(sf["atk_const"])
    )
    base_def = float(sf["def_mult"]) * (
        float(sf["def_lin"]) * lv + float(sf["def_const"])
    )

    hp_ratio = max(0.0, min(1.0, float(current_hp) / max(1.0, float(max_hp))))
    active_phase = bcfg["phases"][-1]
    for ph in bcfg["phases"]:
        if hp_ratio >= float(ph["hp_min_pct"]):
            active_phase = ph
            break

    effect = str(active_phase["effect"])
    atk_mult = float(active_phase.get("boss_atk_mult", 1.0))
    def_mult = float(active_phase.get("boss_def_mult", 1.0))

    player = build_player_combatant(player_stats, name=player_name, potions=0)
    if effect == "player_crit_halved":
        player.crit = round(player.crit * 0.5, 2)
    elif effect == "permanent_burn":
        burn_dmg = max(
            1, round(base_atk * float(active_phase.get("burn_atk_pct", 0.10)))
        )
        player.dots.append(DotEffect(kind="burn", damage=burn_dmg, turns=99))

    # Để Hung Thú không chết giả trong mô phỏng khi máu thật còn rất lớn hoặc rất nhỏ,
    # ta cho Combatant cur_hp lớn và ghi nhận sát thương thực tế trong PveDB bằng min(dmg, hp_trước)
    sim_hp = max(max(1, int(current_hp)), 10_000_000)
    boss = Combatant(
        name=str(bcfg["name"]),
        level=lv,
        max_hp=max(int(max_hp), sim_hp),
        cur_hp=sim_hp,
        atk=max(1, round(base_atk * atk_mult)),
        def_=max(0, round(base_def * def_mult)),
        spd=int(sf["spd"]),
        crit=float(sf["crit"]),
        cdmg=float(sf["cdmg"]),
        is_boss=True,
        mechanic_data={
            "raid_hp_offset": sim_hp - int(current_hp),
            "raid_max_hp": int(max_hp),
        },
    )
    if effect == "boss_reflect_10":
        boss.reflect_val = float(active_phase.get("boss_reflect_pct", 0.10))
        boss.reflect_turns = 99

    max_turns = int(active_phase.get("max_turns", rcfg["default_player_turns"]))
    charge_every = int(gd.bosses_cfg["charge_every_actions"])

    return BattleState(
        mode="raid",
        player=player,
        enemy=boss,
        max_player_turns=max_turns,
        enrage_turn=999,
        boss_charging=((boss.actions_taken + 1) % charge_every == 0),
        raid_effect=effect,
        raid_params=dict(active_phase),
    )


def build_abyss_wave_combatant(
    wave_cfg: dict[str, Any],
    weekly_affix_ids: list[str] | tuple[str, ...] = (),
) -> Combatant:
    """Dựng `Combatant` kẻ địch cho 1 đợt trong Tâm Ma Vực, áp dụng `cuong_bao` và `hu_vo_giap`."""
    affixes = {str(a) for a in weekly_affix_ids}
    hp_val = max(1, int(wave_cfg["max_hp"]))
    atk_val = max(1, int(wave_cfg["atk"]))
    def_val = max(0, int(wave_cfg.get("def_", wave_cfg.get("def", 0))))
    spd_val = max(20, int(wave_cfg["spd"]))
    crit_val = float(wave_cfg.get("crit", 6.0))
    cdmg_val = float(wave_cfg.get("cdmg", 150.0))

    m_data = copy.deepcopy(wave_cfg.get("mechanic_data") or {})
    if "cuong_bao" in affixes and not m_data.get("cuong_bao_applied"):
        atk_val = max(
            1, round(atk_val * (1 + affix_value("cuong_bao", "atk_pct") / 100))
        )
        crit_val = min(100.0, round(crit_val + affix_value("cuong_bao", "crit"), 2))
        m_data["cuong_bao_applied"] = True

    enemy = Combatant(
        name=str(wave_cfg["name"]),
        level=max(1, int(wave_cfg.get("level", 51))),
        max_hp=hp_val,
        cur_hp=hp_val,
        atk=atk_val,
        def_=def_val,
        spd=spd_val,
        crit=crit_val,
        cdmg=cdmg_val,
        is_boss=bool(wave_cfg.get("is_boss", False)),
        gauge=0,
        ailment_type=wave_cfg.get("ailment_type"),
        ailment_chance=float(wave_cfg.get("ailment_chance", 0.0)),
        mechanic_code=wave_cfg.get("mechanic_code"),
        mechanic_data=m_data,
    )

    if "hu_vo_giap" in affixes:
        enemy.shield = max(
            enemy.shield,
            max(1, round(enemy.max_hp * affix_value("hu_vo_giap", "shield_pct") / 100)),
        )

    return enemy


def build_abyss_battle(
    player_stats: CharacterStats,
    floor: int,
    weekly_affix_ids: list[str] | tuple[str, ...],
    rng: random.Random,
    *,
    player_name: str = "Tu Sĩ",
) -> BattleState:
    """Khởi tạo trận Tâm Ma Vực đa đợt (2 đợt tầng thường, 3 đợt tầng Boss 55/60/..., 3 Hồi Huyết Đan)."""
    gd = get_game_data()
    acfg = gd.abyss
    f = int(floor)
    waves = compute_abyss_wave_configs(f, rng)

    valid_affixes: list[str] = []
    for aid in weekly_affix_ids:
        s = str(aid)
        if s in ABYSS_AFFIX_IDS and s not in valid_affixes:
            valid_affixes.append(s)

    potions = int(acfg.get("potions_per_run", 3))
    player = build_player_combatant(player_stats, name=player_name, potions=potions)
    first_enemy = build_abyss_wave_combatant(waves[0], valid_affixes)
    remaining_waves = [copy.deepcopy(w) for w in waves[1:]]

    boss_floor = is_abyss_boss_floor(f)
    max_turns = int(
        acfg.get("boss_max_player_turns", 50)
        if boss_floor
        else acfg.get("normal_max_player_turns", 40)
    )
    enrage_turn = int(
        acfg.get("boss_enrage_turn", 35)
        if boss_floor
        else acfg.get("normal_enrage_turn", 28)
    )
    charge_every = int(gd.bosses_cfg["charge_every_actions"])
    boss_charging = bool(
        first_enemy.is_boss and ((first_enemy.actions_taken + 1) % charge_every == 0)
    )

    return BattleState(
        mode="abyss",
        player=player,
        enemy=first_enemy,
        max_player_turns=max_turns,
        enrage_turn=enrage_turn,
        boss_charging=boss_charging,
        abyss_floor=f,
        abyss_affixes=valid_affixes,
        wave_index=1,
        total_waves=len(waves),
        wave_queue=remaining_waves,
    )
