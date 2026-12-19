"""Khởi tạo Combatant & BattleState cho người chơi, Yêu Thú, Yêu Vương và Hung Thú."""

from __future__ import annotations

import random
from typing import Any

from pve.combat.model import BattleState, Combatant, DotEffect, PuppetState
from pve.data import get_game_data
from pve.progression import floor_to_zone
from pve.stats import CharacterStats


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
        potions_left=max(0, int(potions)),
    )

    # Khởi tạo Khôi Lỗi Mặc Gia (Khôi Lỗi Hộ Chủ)
    has_xao_thu = "unique_xao_thu_khoi_ti" in p.effect_codes
    has_van_co = "unique_van_co_khoi_ti" in p.effect_codes
    extra_atk = float(gd.uniques["xao_thu_khoi_ti"]["puppet_atk_bonus"]) if has_xao_thu else 0.0
    explode_mult = float(gd.uniques["van_co_khoi_ti"]["explode_mult"]) if has_van_co else 0.0

    if p.school_id == "mac_gia":
        pcfg = gd.schools["mac_gia"]["passive"]
        pup_hp = max(1, round(p.max_hp * float(pcfg["puppet_hp_pct"])))
        p.puppets.append(
            PuppetState(
                name="Bản Mệnh Khôi Lỗi",
                max_hp=pup_hp,
                cur_hp=pup_hp,
                atk_factor=float(pcfg["puppet_atk_pct"]) + extra_atk,
                share=float(pcfg["puppet_share"]),
                inherit_pen=has_xao_thu,
                explode_mult=explode_mult,
            )
        )

    # Vạn Cơ Khôi Ti (Đỏ): đầu trận có thêm 1 Khôi Lỗi Thiên Cơ
    if has_van_co:
        ocfg = gd.offhands["khoi_loi_ti"]["skill"]
        pup_hp = max(1, round(p.max_hp * float(ocfg["puppet_hp_pct"])))
        p.puppets.append(
            PuppetState(
                name="Thiên Cơ Khôi Lỗi",
                max_hp=pup_hp,
                cur_hp=pup_hp,
                atk_factor=float(ocfg["puppet_atk_pct"]) + extra_atk,
                share=float(ocfg["puppet_share"]),
                temp_turns=0,
                inherit_pen=has_xao_thu,
                explode_mult=explode_mult,
            )
        )

    # Hook đầu trận của Set & Unique
    if "set_han_long_4" in p.effect_codes:
        sh_pct = float(gd.sets["han_long"]["bonus_4"]["start_shield_hp_pct"])
        p.shield = max(p.shield, round(p.max_hp * sh_pct))

    if "unique_truy_phong_hai" in p.effect_codes:
        p.gauge += 1000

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

    base_hp = float(f["hp"]["quad"]) * lv * lv + float(f["hp"]["lin"]) * lv + float(f["hp"]["const"])
    base_atk = float(f["atk"]["quad"]) * lv * lv + float(f["atk"]["lin"]) * lv + float(f["atk"]["const"])
    base_def = float(f["def"]["quad"]) * lv * lv + float(f["def"]["lin"]) * lv + float(f["def"]["const"])

    arch_keys = list(mcfg["archetypes"].keys())
    arch_key = archetype_id if archetype_id in mcfg["archetypes"] else rng.choice(arch_keys)
    arch = mcfg["archetypes"][arch_key]

    elite_cfg = mcfg["elite"]
    is_elite = force_elite if force_elite is not None else (rng.random() < float(elite_cfg["spawn_chance"]))

    hp_mult = float(arch["hp_mult"]) * (float(elite_cfg["hp_mult"]) if is_elite else 1.0)
    atk_mult = float(arch["atk_mult"]) * (float(elite_cfg["atk_mult"]) if is_elite else 1.0)
    def_mult = float(arch["def_mult"]) * (float(elite_cfg["def_mult"]) if is_elite else 1.0)

    raw_name = str(mcfg["names_by_zone"][str(zone_id)][arch_key])
    name = f"{raw_name} [Tinh Anh]" if is_elite else raw_name

    ailment_chance = float(arch.get("ailment_chance", 0.0))
    ailment_type = str(gd.zones[zone_id]["special_ailment"]) if ailment_chance > 0 else None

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
        float(sf["atk_quad"]) * lv * lv + float(sf["atk_lin"]) * lv + float(sf["atk_const"])
    )
    base_def = float(sf["def_mult"]) * (float(sf["def_lin"]) * lv + float(sf["def_const"]))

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
        burn_dmg = max(1, round(base_atk * float(active_phase.get("burn_atk_pct", 0.10))))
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
