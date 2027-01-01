"""Động cơ chiến đấu Tổ Đội Co-op 2–4 người (4v1 trên thanh 1000 điểm) cho Bí Cảnh Tổ Đội ("Cấm Địa Liên Đấu")."""

from __future__ import annotations

import functools
import json
import random
from dataclasses import asdict, dataclass, field
from typing import Any

from pve.combat.builders import build_player_combatant
from pve.combat.engine import calc_hit_damage
from pve.combat.model import Combatant, DotEffect, PuppetState
from pve.constants import RARITY_IDS, SCHOOL_IDS, STAT_CAPS
from pve.data import DATA_DIR, get_game_data
from pve.loot import generate_dropped_item
from pve.stats import CharacterStats

# =============================================================================
# CẤU HÌNH & KIỂM TRA ĐIỀU KIỆN BÍ CẢNH TỔ ĐỘI
# =============================================================================


@functools.lru_cache(maxsize=1)
def _load_coop_json_fallback() -> dict[str, Any]:
    path = DATA_DIR / "coop.json"
    with path.open("r", encoding="utf-8") as fp:
        loaded = json.load(fp)
    if not isinstance(loaded, dict):
        raise ValueError(f"coop.json phải là JSON object: {path}")
    return loaded


def get_coop_config() -> dict[str, Any]:
    """Đọc cấu hình Bí Cảnh Tổ Đội từ `GameData.coop` (fallback trực tiếp `game_data/pve/coop.json`)."""
    gd = get_game_data()
    cfg = getattr(gd, "coop", None)
    if isinstance(cfg, dict) and cfg.get("dungeons"):
        return cfg
    return _load_coop_json_fallback()


def list_coop_dungeons() -> list[dict[str, Any]]:
    """Trả về danh sách 3 Bí Cảnh Tổ Đội theo thứ tự độ khó tăng dần."""
    cfg = get_coop_config()
    dungeons = list((cfg.get("dungeons") or {}).values())
    dungeons.sort(key=lambda d: (int(d.get("order", 99)), str(d.get("id", ""))))
    return dungeons


def list_all_dungeons() -> list[dict[str, Any]]:
    return list_coop_dungeons() + [
        get_coop_dungeon(t["id"]) for t in get_coop_config().get("resource_trials", [])
    ]


def get_coop_dungeon(dungeon_id: str) -> dict[str, Any]:
    """Lấy cấu hình 1 Bí Cảnh theo mã ID."""
    cfg = get_coop_config()
    for trial in cfg.get("resource_trials", []):
        if trial["id"] == dungeon_id:
            template = cfg["dungeons"]["cuu_u_ma_vuc"]
            boss = {
                **template["boss"],
                **{k: trial[k] for k in ("hp", "atk", "def", "level")},
            }
            return {
                **template,
                "id": dungeon_id,
                "name": "Ải tài nguyên " + trial["tier"],
                "min_level": trial["level"],
                "recommended_text": f"Lv {trial['level']}+",
                "difficulty_label": "Độ khó " + trial["tier"],
                "recommended_cp": round(trial["level"] * 35),
                "boss": boss,
                "rewards": {
                    k: trial[k] for k in ("linh_tran", "huyen_thiet", "linh_van_thach")
                },
            }
    d = (cfg.get("dungeons") or {}).get(str(dungeon_id))
    if not d:
        raise ValueError(f"Bí Cảnh Tổ Đội không tồn tại: {dungeon_id}")
    return d


def is_member_coop_eligible(
    level: int,
    school_id: str | None,
    cleared_floors: list[int] | set[int] | tuple[int, ...],
    dungeon_id: str | None = None,
) -> tuple[bool, str | None]:
    """Kiểm tra điều kiện tham gia Bí Cảnh Tổ Đội (đã chọn Lưu Phái và Cấp >= 40 HOẶC hạ Yêu Vương Tầng >= 40)."""
    cfg = get_coop_config()
    if not school_id or str(school_id) not in SCHOOL_IDS:
        return (
            False,
            "Bạn chưa nhập môn Lưu Phái (dùng `/pve nhanvat` để chọn Lưu Phái trước).",
        )

    if dungeon_id:
        required = get_coop_dungeon(dungeon_id).get("min_level")
        if required:
            return (
                (True, None)
                if level >= required
                else (False, f"Ải này yêu cầu Cấp {required}+.")
            )
    min_lv = int(cfg.get("unlock_min_level", 40))
    min_floor = int(cfg.get("unlock_cleared_floor", 40))
    max_cleared = max((int(f) for f in (cleared_floors or [])), default=0)

    if int(level) >= min_lv or max_cleared >= min_floor:
        return True, None
    return (
        False,
        f"Cần đạt **Cấp {min_lv}+** hoặc đã hạ Yêu Vương **Tầng {min_floor}+** để tham gia Bí Cảnh Tổ Đội.",
    )


def classify_member_role(
    school_id: str | None,
    offhand_id: str | None = None,
    two_handed: bool = False,
) -> tuple[str, str]:
    """Phân loại vai trò tổ đội dựa trên Lưu Phái và Vũ Khí Phụ."""
    eff_off = None if two_handed else offhand_id
    if school_id in ("binh_gia", "mac_gia") or eff_off == "ho_thuan":
        return "tank", "Đỡ Đòn"
    if school_id == "nho_gia" or eff_off in ("nhu_y", "nhiep_hon_linh"):
        return "support", "Hỗ Trợ"
    return "dps", "Sát Thương"


# =============================================================================
# MÔ HÌNH KẾT QUẢ CHIẾN ĐẤU TỔ ĐỘI
# =============================================================================


@dataclass
class CoopBattleResult:
    won: bool
    dungeon_id: str
    dungeon_name: str
    boss_name: str
    turns_elapsed: int
    boss_hp_left: int
    boss_max_hp: int
    phases_reached: int
    phases_log: list[dict[str, Any]] = field(default_factory=list)
    highlights: list[str] = field(default_factory=list)
    full_log: list[str] = field(default_factory=list)
    member_stats: list[dict[str, Any]] = field(default_factory=list)
    mvp_user_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class _PartyMember:
    user_id: str
    name: str
    unit: Combatant
    role_code: str
    role_label: str
    turns_taken: int = 0
    damage_dealt: int = 0
    damage_taken: int = 0
    damage_mitigated: int = 0
    healing_done: int = 0
    cleanses_done: int = 0

    @property
    def alive(self) -> bool:
        return self.unit.cur_hp > 0


# =============================================================================
# HELPER CHIẾN ĐẤU NỘI BỘ (ĐỒNG BỘ VỚI ENGINE SOLO & HỖ TRỢ LINH VĂN / TINH LUYỆN)
# =============================================================================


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


def _refine_lvl(unit: Combatant, unique_id: str) -> int:
    rmap = getattr(unit, "refine_map", None) or {}
    return max(0, min(4, int(rmap.get(unique_id, 0) or 0)))


def _engraving_val(unit: Combatant, code: str) -> float:
    codes = getattr(unit, "engraving_codes", None) or []
    if code not in codes:
        return 0.0
    vals = getattr(unit, "engraving_vals", None) or {}
    return float(vals.get(code, 0.0) or 0.0)


def _effective_spd(unit: Combatant) -> float:
    spd = float(unit.spd + unit.spd_bonus_battle)
    if unit.spd_down_turns > 0:
        spd -= float(unit.spd_down_flat)
        if unit.spd_down_pct > 0:
            spd *= max(0.2, 1.0 - unit.spd_down_pct)
    return max(20.0, spd)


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


def _debuff_turns_from(player: Combatant, base_turns: int) -> int:
    bonus = 1 if player.school_id == "nho_gia" else 0
    return max(1, int(base_turns) + bonus)


def _heal_unit(unit: Combatant, raw_amount: float) -> int:
    if raw_amount <= 0 or unit.cur_hp <= 0 or unit.no_heal_turns > 0:
        return 0
    amt = float(raw_amount) * (1 + unit.mechanic_data.get("healing_pct", 0) / 100)
    if _is_burning(unit):
        amt *= 0.5
    healed = max(0, round(amt))
    if healed <= 0:
        return 0
    before = unit.cur_hp
    unit.cur_hp = min(unit.max_hp, unit.cur_hp + healed)
    return unit.cur_hp - before


def _apply_burn_to_boss(
    member: _PartyMember, boss: Combatant, atk_pct: float, base_turns: int
) -> None:
    player = member.unit
    turns = _debuff_turns_from(player, base_turns)
    base_dmg = max(1, round(_effective_player_atk(player) * atk_pct))
    existing = [d for d in boss.dots if d.kind == "burn"]
    if "unique_phan_thien_phu_hap" in player.effect_codes:
        max_st = 3
        cur_stacks = min(max_st, len(existing) + 1)
        scaled = max(1, round(base_dmg * (1.0 + 0.10 * cur_stacks)))
        if len(existing) >= max_st:
            existing[0].turns = turns
            existing[0].damage = scaled
            existing[0].source_user_id = member.user_id
        else:
            boss.dots.append(
                DotEffect(
                    kind="burn",
                    damage=scaled,
                    turns=turns,
                    source_user_id=member.user_id,
                )
            )
        for b in boss.dots:
            if b.kind == "burn":
                b.damage = max(b.damage, scaled)
    else:
        if existing:
            if base_dmg >= existing[0].damage:
                existing[0].damage = base_dmg
                existing[0].source_user_id = member.user_id
            existing[0].turns = max(existing[0].turns, turns)
        else:
            boss.dots.append(
                DotEffect(
                    kind="burn",
                    damage=base_dmg,
                    turns=turns,
                    source_user_id=member.user_id,
                )
            )


def _apply_poison_to_unit(
    target: Combatant,
    damage: int,
    turns: int,
    *,
    source_user_id: str,
    max_stacks: int = 3,
) -> None:
    poisons = [d for d in target.dots if d.kind == "poison"]
    if len(poisons) >= max_stacks:
        oldest = min(poisons, key=lambda x: x.turns)
        oldest.turns = max(oldest.turns, turns)
        if max(1, damage) >= oldest.damage:
            oldest.damage = max(1, damage)
            oldest.source_user_id = source_user_id
    else:
        target.dots.append(
            DotEffect(
                kind="poison",
                damage=max(1, damage),
                turns=turns,
                source_user_id=source_user_id,
            )
        )


def _try_apply_slow(
    target: Combatant,
    flat_spd: int,
    turns: int,
    rng: random.Random,
    *,
    chance: float = 1.0,
) -> bool:
    if target.cc_immune_turns > 0 or chance <= 0:
        return False
    eff = chance * (1.0 - min(0.95, target.ten))
    if rng.random() < eff:
        target.spd_down_flat = max(target.spd_down_flat, int(flat_spd))
        target.spd_down_turns = max(target.spd_down_turns, int(turns))
        return True
    return False


def _try_apply_cc_to_boss(boss: Combatant, chance: float, rng: random.Random) -> bool:
    if boss.cc_immune_turns > 0 or chance <= 0:
        return False
    eff = chance * (1.0 - min(0.95, boss.ten))
    if rng.random() < eff:
        boss.stunned = True
        imm = int(get_game_data().bosses_cfg.get("boss_cc_immunity_actions", 2))
        boss.cc_immune_turns = imm + 1
        return True
    return False


def _try_apply_cc_to_member(
    member: _PartyMember, chance: float, rng: random.Random, *, freeze: bool = False
) -> bool:
    p = member.unit
    if p.cc_immune_turns > 0 or chance <= 0:
        return False
    eff = chance * (1.0 - min(0.95, p.ten))
    if rng.random() >= eff:
        return False
    if "unique_lang_ba_bang_hai" in p.effect_codes:
        p.spd_bonus_battle += 15
        return False
    if freeze:
        p.frozen = True
    else:
        p.stunned = True
    return True


def _aggro_weight(member: _PartyMember) -> float:
    """Tính trọng số khiêu khích: Binh Gia / Mặc Gia / Hộ Thuẫn / Giáp Hoàn hút đòn cho tuyến sau."""
    p = member.unit
    w = 10.0
    if p.school_id == "binh_gia":
        w += 25.0
        if p.giap_hoan_turns > 0:
            w += 25.0
    elif p.school_id == "mac_gia":
        w += 20.0
        if any(pup.cur_hp > 0 and pup.fort_turns > 0 for pup in p.puppets):
            w += 20.0
    elif p.school_id == "vo_phu":
        w += 4.0
    elif p.school_id in ("kiem_tu", "phu_luc"):
        w -= 3.0
    elif p.school_id == "nho_gia":
        w -= 2.0

    if not p.two_handed and p.offhand_id == "ho_thuan":
        w += 18.0
        if p.shield > 0:
            w += 12.0
    if p.guarding:
        w += 15.0
    return max(2.0, w)


def _has_active_tank_taunt(alive: list[_PartyMember]) -> bool:
    for m in alive:
        p = m.unit
        if p.school_id in ("binh_gia", "mac_gia"):
            return True
        if not p.two_handed and p.offhand_id == "ho_thuan":
            return True
        if p.giap_hoan_turns > 0 or p.guarding:
            return True
    return False


def _pick_weighted_target(
    alive: list[_PartyMember], rng: random.Random
) -> _PartyMember:
    weights = [_aggro_weight(m) for m in alive]
    total = sum(weights)
    pick = rng.uniform(0.0, total)
    acc = 0.0
    for m, w in zip(alive, weights):
        acc += w
        if pick <= acc:
            return m
    return alive[-1]


def _pick_cleave_targets(
    alive: list[_PartyMember], count: int, rng: random.Random
) -> list[_PartyMember]:
    if len(alive) <= count:
        return list(alive)
    primary = _pick_weighted_target(alive, rng)
    others = [m for m in alive if m.user_id != primary.user_id]
    chosen = [primary]
    while len(chosen) < count and others:
        nxt = _pick_weighted_target(others, rng)
        chosen.append(nxt)
        others = [m for m in others if m.user_id != nxt.user_id]
    return chosen


def _has_debuffs_to_cleanse(unit: Combatant) -> bool:
    return bool(
        unit.frozen
        or unit.stunned
        or unit.dots
        or unit.atk_down_turns > 0
        or unit.def_down_turns > 0
        or unit.spd_down_turns > 0
        or unit.no_heal_turns > 0
    )


def _cleanse_unit(unit: Combatant) -> tuple[bool, bool]:
    """Giải toàn bộ hiệu ứng xấu trên 1 đồng đội. Trả về `(cleaned_any, broke_cc)`."""
    had_cc = bool(unit.frozen or unit.stunned)
    had_any = _has_debuffs_to_cleanse(unit)
    unit.dots.clear()
    unit.atk_down_turns = 0
    unit.def_down_turns = 0
    unit.spd_down_turns = 0
    unit.spd_down_flat = 0
    unit.spd_down_pct = 0.0
    unit.no_heal_turns = 0
    unit.stunned = False
    unit.frozen = False
    return had_any, had_cc


def _grant_party_barrier(
    caster: _PartyMember,
    alive: list[_PartyMember],
    self_shield_amount: int,
    share_ratio: float = 0.50,
) -> int:
    """Cấp khiên nhóm (50% giá trị khiên của người thi triển) cho toàn bộ đồng đội còn sống."""
    ally_sh = max(1, round(self_shield_amount * share_ratio))
    total_granted = 0
    for ally in alive:
        if ally.user_id == caster.user_id:
            continue
        before = ally.unit.shield
        ally.unit.shield = max(ally.unit.shield, ally.unit.shield_amount(ally_sh))
        added = max(0, ally.unit.shield - before)
        total_granted += added
    caster.damage_mitigated += total_granted
    return ally_sh


# =============================================================================
# BỘ MÁY MÔ PHỎNG CHIẾN ĐẤU 4v1
# =============================================================================


class _CoopBattleRunner:
    """Điều phối 1 trận Bí Cảnh Tổ Đội 2–4 người chống 1 Boss 3-Phase trên thanh 1000 điểm."""

    def __init__(
        self, dungeon_id: str, party_members: list[dict[str, Any]], rng: random.Random
    ):
        self.cfg = get_coop_config()
        self.dungeon = get_coop_dungeon(dungeon_id)
        self.rng = rng
        self.gd = get_game_data()

        min_sz = int(self.cfg.get("min_party_size", 2))
        max_sz = int(self.cfg.get("max_party_size", 4))
        if not (min_sz <= len(party_members) <= max_sz):
            raise ValueError(f"Tổ đội Bí Cảnh cần từ {min_sz} đến {max_sz} thành viên.")

        self.party: list[_PartyMember] = []
        seen_ids: set[str] = set()
        for entry in party_members:
            uid = str(entry["user_id"])
            if uid in seen_ids:
                raise ValueError(f"Thành viên trùng lặp trong tổ đội: {uid}")
            seen_ids.add(uid)
            stats: CharacterStats = entry["stats"]
            name = str(entry.get("name") or f"Tu Sĩ {uid[:6]}")
            unit = build_player_combatant(stats, name=name, potions=2)
            # Đảm bảo copy engraving/refine nếu CharacterStats đã có nhưng build_player_combatant bản cũ chưa copy
            if not getattr(unit, "engraving_codes", None) and getattr(
                stats, "engraving_codes", None
            ):
                unit.engraving_codes = list(stats.engraving_codes)
                unit.engraving_vals = dict(getattr(stats, "engraving_vals", {}) or {})
                # Kích hoạt hiệu ứng Linh Văn đầu trận nếu chưa áp dụng
                if "lv_khai_thuan" in unit.engraving_codes:
                    sh_v = float(unit.engraving_vals.get("lv_khai_thuan", 0.0)) / 100.0
                    if sh_v > 0:
                        unit.shield = max(
                            unit.shield, unit.shield_amount(round(unit.max_hp * sh_v))
                        )
                if "lv_toc_hanh" in unit.engraving_codes:
                    g_v = round(float(unit.engraving_vals.get("lv_toc_hanh", 0.0)))
                    if g_v > 0:
                        unit.gauge += g_v
                if "lv_khoi_linh" in unit.engraving_codes and unit.puppets:
                    kl = float(unit.engraving_vals.get("lv_khoi_linh", 0.0)) / 100.0
                    if kl > 0:
                        for pup in unit.puppets:
                            pup.max_hp = max(1, round(pup.max_hp * (1.0 + kl)))
                            pup.cur_hp = pup.max_hp
                            pup.atk_factor = round(pup.atk_factor * (1.0 + kl), 4)
            if not getattr(unit, "refine_map", None) and getattr(
                stats, "refine_map", None
            ):
                unit.refine_map = dict(stats.refine_map)

            rc, rl = classify_member_role(
                stats.school_id, stats.offhand_id, stats.two_handed
            )
            self.party.append(
                _PartyMember(
                    user_id=uid, name=name, unit=unit, role_code=rc, role_label=rl
                )
            )

        # Khởi tạo Boss co giãn HP & ATK nhẹ theo quy mô tổ đội (HP: 2 -> x0.75, 3 -> x1.00, 4 -> x1.25)
        bcfg = self.dungeon["boss"]
        hp_mult_map = self.cfg.get("party_size_hp_mult") or {
            "2": 0.75,
            "3": 1.0,
            "4": 1.25,
        }
        atk_mult_map = self.cfg.get("party_size_atk_mult") or {
            "2": 0.84,
            "3": 1.0,
            "4": 1.08,
        }
        self.party_hp_mult = float(hp_mult_map.get(str(len(self.party)), 1.0))
        self.party_atk_mult = float(atk_mult_map.get(str(len(self.party)), 1.0))
        boss_hp = max(1, round(int(bcfg["hp"]) * self.party_hp_mult))
        self.boss_base_def = int(bcfg["def"])
        self.boss_base_atk = max(1, round(int(bcfg["atk"]) * self.party_atk_mult))
        self.boss_base_spd = int(bcfg["spd"])
        self.mech_code = str(bcfg["mechanic_code"])
        self.phases_cfg: list[dict[str, Any]] = list(bcfg["phases"])

        init_def = self.boss_base_def
        if self.mech_code == "hon_don_co_than":
            init_def = round(
                self.boss_base_def * float(self.phases_cfg[0].get("def_mult", 2.20))
            )

        self.boss = Combatant(
            name=str(bcfg["name"]),
            level=int(bcfg["level"]),
            max_hp=boss_hp,
            cur_hp=boss_hp,
            atk=self.boss_base_atk,
            def_=init_def,
            spd=self.boss_base_spd,
            crit=float(bcfg.get("crit", 8)),
            cdmg=float(bcfg.get("cdmg", 155)),
            is_boss=True,
            mechanic_code=self.mech_code,
            mechanic_data={},
        )

        self.max_rounds = int(self.cfg.get("max_rounds", 25))
        self.enrage_round = int(self.cfg.get("enrage_round", 18))
        self.enrage_atk_mult = float(self.cfg.get("enrage_atk_mult", 1.40))

        self.current_phase = 1
        self.phases_reached = 1
        self.boss_dmg_taken_amp = 0.0
        self.party_dmg_amp = 0.0
        self.doom_timer: int | None = None
        self.shield_active = False
        self.shield_timer = 0

        self.round_no = 0
        self.status = "active"  # active | won | lost
        self.highlights: list[str] = []
        self.full_log: list[str] = []
        self.phases_log: list[dict[str, Any]] = [
            {
                "phase": 1,
                "name": str(self.phases_cfg[0]["name"]),
                "start_round": 1,
                "end_round": 1,
                "boss_hp_end": boss_hp,
                "events": [],
            }
        ]
        self._log_event(
            f"[Phase 1 — {self.phases_cfg[0]['name']}] Tổ đội {len(self.party)} người tiến vào **{self.dungeon['name']}** đối đầu **{self.boss.name}** ({boss_hp:,} SL)!",
            highlight=True,
        )

    def _alive(self) -> list[_PartyMember]:
        return [m for m in self.party if m.alive]

    def _log_event(self, text: str, *, highlight: bool = False) -> None:
        if len(self.full_log) < 160:
            self.full_log.append(text)
        if highlight:
            self.highlights.append(text)
            if self.phases_log:
                self.phases_log[-1]["events"].append(text)

    def _check_phase_transitions(self) -> None:
        if self.boss.cur_hp <= 0 or self.status != "active":
            return
        hp_ratio = self.boss.cur_hp / max(1, self.boss.max_hp)

        # Kiểm tra chuyển sang Phase 2
        if self.current_phase < 2 and len(self.phases_cfg) >= 2:
            p2 = self.phases_cfg[1]
            if hp_ratio <= float(p2["hp_threshold"]):
                self._enter_phase(2, p2)

        # Kiểm tra chuyển sang Phase 3 (có thể nhảy thẳng nếu burst quá mạnh)
        if self.current_phase < 3 and len(self.phases_cfg) >= 3:
            p3 = self.phases_cfg[2]
            if hp_ratio <= float(p3["hp_threshold"]):
                self._enter_phase(3, p3)

    def _enter_phase(self, phase_num: int, pcfg: dict[str, Any]) -> None:
        if self.phases_log:
            self.phases_log[-1]["end_round"] = max(1, self.round_no)
            self.phases_log[-1]["boss_hp_end"] = self.boss.cur_hp
        self.current_phase = phase_num
        self.phases_reached = max(self.phases_reached, phase_num)
        self.phases_log.append(
            {
                "phase": phase_num,
                "name": str(pcfg["name"]),
                "start_round": max(1, self.round_no),
                "end_round": max(1, self.round_no),
                "boss_hp_end": self.boss.cur_hp,
                "events": [],
            }
        )

        if self.mech_code == "cuu_u_ma_chu":
            if phase_num == 2:
                sh_val = max(
                    1, round(self.boss.max_hp * float(pcfg.get("shield_hp_pct", 0.18)))
                )
                self.boss.shield = max(self.boss.shield, sh_val)
                self.shield_active = True
                self.shield_timer = int(pcfg.get("shield_timer_actions", 3))
                self._log_event(
                    f"[Phase 2 — {pcfg['name']}] {self.boss.name} dựng **Ma Thuẫn ({sh_val:,})**! Cả tổ đội cần phá trong {self.shield_timer} vòng!",
                    highlight=True,
                )
            elif phase_num == 3:
                spd_b = int(pcfg.get("spd_bonus", 10))
                atk_pct = round(float(pcfg.get("atk_bonus_pct", 0.25)) * 100)
                self.boss.spd_bonus_battle += spd_b
                self._log_event(
                    f"[Phase 3 — {pcfg['name']}] {self.boss.name} nổi điên (+{atk_pct}% Công, +{spd_b} Tốc) và kích hoạt **Hút Hồn** toàn đội!",
                    highlight=True,
                )

        elif self.mech_code == "thai_co_kiem_linh":
            if phase_num == 2:
                self._log_event(
                    f"[Phase 2 — {pcfg['name']}] Kiếm khí đóng băng phủ kín mộ cổ — {self.boss.name} chuẩn bị tung **Đóng Băng** mục tiêu!",
                    highlight=True,
                )
            elif phase_num == 3:
                self.boss_dmg_taken_amp = float(pcfg.get("dmg_taken_amp", 0.25))
                self._log_event(
                    f"[Phase 3 — {pcfg['name']}] {self.boss.name} giải phóng **Vạn Kiếm Quy Tông** (AoE toàn đội, nhưng chịu thêm +25% sát thương)!",
                    highlight=True,
                )

        elif self.mech_code == "hon_don_co_than":
            if phase_num == 2:
                self.boss.def_ = self.boss_base_def
                self.boss.reflect_val = float(pcfg.get("reflect_pct", 0.15))
                self.boss.reflect_turns = 99
                self._log_event(
                    f"[Phase 2 — {pcfg['name']}] Hỗn Độn Thần Giáp nứt vỡ (Thủ về bình thường), nhưng {self.boss.name} bật **Phản 15% sát thương** & **Hỗn Độn Viêm** toàn đội!",
                    highlight=True,
                )
            elif phase_num == 3:
                self.boss.def_ = self.boss_base_def
                self.boss.reflect_val = 0.0
                self.boss.reflect_turns = 0
                self.doom_timer = int(pcfg.get("doom_actions", 6))
                self.party_dmg_amp = float(pcfg.get("party_dmg_amp", 0.20))
                self._log_event(
                    f"[Phase 3 — {pcfg['name']}] {self.boss.name} mở **Thiên Đạo Diệt Thế ({self.doom_timer} vòng tốc chiến)**! Toàn đội +20% sát thương!",
                    highlight=True,
                )

    def _check_member_low_hp_and_lethal(self, member: _PartyMember) -> bool:
        p = member.unit
        if p.cur_hp <= 0:
            if not p.revive_used:
                if "unique_niet_ban_ngoc_boi" in p.effect_codes:
                    p.revive_used = True
                    r = _refine_lvl(p, "niet_ban_ngoc_boi")
                    pct = 0.40 + 0.08 * r
                    p.cur_hp = max(1, round(p.max_hp * pct))
                    self._log_event(
                        f"**{member.name}** kích hoạt Dây Chuyền Niết Bàn, hồi sinh với {p.cur_hp:,} SL!",
                        highlight=True,
                    )
                    return False
                if "unique_thach_tam_dao_bao" in p.effect_codes:
                    p.revive_used = True
                    p.cur_hp = 1
                    self._log_event(
                        f"**{member.name}** kích hoạt Áo Thạch Tâm, giữ lại 1 SL!",
                        highlight=True,
                    )
                    return False
            if p.companion_revive():
                self._log_event(
                    f"{member.name} hồi sinh với 1 Sinh Lực.", highlight=True
                )
                return False
            p.cur_hp = 0
            self._log_event(
                f"**{member.name}** đã gục ngã trong chiến trận!", highlight=True
            )
            if not self._alive():
                self.status = "lost"
            return True

        if (
            not p.time_ring_used
            and "unique_thoi_khong_gioi_chi" in p.effect_codes
            and p.cur_hp < p.max_hp * 0.30
        ):
            p.time_ring_used = True
            p.gauge += 1000
            self._log_event(
                f"**{member.name}** kích hoạt Nhẫn Thời Không, nhận ngay lượt hành động thêm!"
            )
        return False

    def _apply_damage_to_member(
        self,
        member: _PartyMember,
        raw_dmg: int,
        *,
        allow_reflect: bool = True,
        bypass_guard: bool = False,
    ) -> int:
        p = member.unit
        dmg = float(max(0, int(raw_dmg)))
        if dmg <= 0 or not member.alive:
            return 0

        mitigated = 0
        if p.guarding and not bypass_guard:
            saved = round(dmg * 0.50)
            dmg = max(0.0, dmg - saved)
            mitigated += saved

        # Lưu ý: Linh Văn Bất Khuất (`lv_bat_khuat`) đã được áp dụng trong `calc_hit_damage`

        # Khôi Lỗi gánh sát thương thay chủ
        alive_puppets = [pup for pup in p.puppets if pup.cur_hp > 0]
        if alive_puppets:
            lead = alive_puppets[0]
            share_pct = lead.fort_share if lead.fort_turns > 0 else lead.share
            shared = min(lead.cur_hp, round(dmg * share_pct))
            if shared > 0:
                lead.cur_hp -= shared
                dmg = max(0.0, dmg - shared)
                mitigated += shared
                if lead.cur_hp <= 0:
                    lead.cur_hp = 0
                    self._log_event(f"{lead.name} của {member.name} đã vỡ khi hộ chủ!")
                    if lead.explode_mult > 0 and self.boss.cur_hp > 0:
                        exp_dmg, _ = self._calc_member_hit(
                            member, lead.explode_mult, allow_crit=False
                        )
                        self._apply_damage_to_boss(
                            member, exp_dmg, allow_lifesteal=False, allow_reflect=False
                        )

        rem = round(dmg)
        had_shield = p.shield > 0
        if p.shield > 0 and rem > 0:
            absorbed = min(p.shield, rem)
            p.shield -= absorbed
            p.shield_absorbed += absorbed
            rem -= absorbed
            mitigated += absorbed
            if had_shield and p.shield <= 0:
                burst_base = p.shield_absorbed
                p.shield_absorbed = 0
                if (
                    "unique_tran_quoc_than_thuan" in p.effect_codes
                    and burst_base > 0
                    and self.boss.cur_hp > 0
                ):
                    r = _refine_lvl(p, "tran_quoc_than_thuan")
                    burst = max(1, round(burst_base * (1.0 + 0.12 * r)))
                    self._apply_damage_to_boss(
                        member, burst, allow_lifesteal=False, allow_reflect=False
                    )
                    self._log_event(
                        f"Trấn Quốc Thần Thuẫn của {member.name} phát nổ gây {burst:,} sát thương!"
                    )

        if allow_reflect and self.boss.cur_hp > 0:
            ref_pct = 0.0
            if p.reflect_turns > 0:
                ref_pct += p.reflect_val
            if p.school_id == "binh_gia" and p.giap_hoan_turns > 0 and p.shield > 0:
                ref_pct += 0.20
            if "unique_kinh_cuc_quan" in p.effect_codes:
                ref_pct += 0.15
            if p.guarding:
                pt = _engraving_val(p, "lv_phan_thu")
                if pt > 0:
                    ref_pct += pt / 100.0
            if ref_pct > 0:
                ref_dmg = max(1, round(raw_dmg * ref_pct))
                self._apply_damage_to_boss(
                    member, ref_dmg, allow_lifesteal=False, allow_reflect=False
                )

        if allow_reflect:
            if p.school_id == "binh_gia":
                p.stacks = min(5, p.stacks + 1)
            if (
                "set_thach_khoi_4" in p.effect_codes
                and p.set_thach_khoi_cd <= 0
                and self.rng.random() < 0.20
            ):
                sh = max(1, round(p.max_hp * 0.08))
                p.shield = max(p.shield, p.shield_amount(sh))
                p.set_thach_khoi_cd = 3

        member.damage_mitigated += mitigated
        actual_hp_loss = min(p.cur_hp, rem)
        p.cur_hp -= rem
        member.damage_taken += max(0, actual_hp_loss)
        self._check_member_low_hp_and_lethal(member)
        return max(0, rem)

    def _calc_member_hit(
        self,
        member: _PartyMember,
        mult: float,
        *,
        extra_pen: float = 0.0,
        force_crit: bool = False,
        dragon: bool = False,
        allow_crit: bool = True,
        is_skill: bool = False,
        is_basic: bool = False,
    ) -> tuple[int, bool]:
        dmg, is_c = calc_hit_damage(
            member.unit,
            self.boss,
            mult,
            self.rng,
            extra_pen=extra_pen,
            force_crit=force_crit,
            dragon=dragon,
            allow_crit=allow_crit,
            is_skill=is_skill,
            is_basic=is_basic,
        )
        # Áp dụng khuếch đại sát thương của Phase Co-op (Vạn Kiếm Quy Tông +25%, Diệt Thế +20%)
        amp = self.boss_dmg_taken_amp + self.party_dmg_amp
        if amp > 0:
            dmg = max(1, round(dmg * (1.0 + amp)))
        return dmg, is_c

    def _absorb_boss_shield(self, damage: int, source: str) -> int:
        """Áp dụng cùng cơ chế phá Ma Thuẫn cho đòn trực tiếp và sát thương theo lượt."""
        b = self.boss
        absorbed = min(b.shield, damage)
        b.shield -= absorbed
        if absorbed and b.shield == 0 and self.shield_active:
            self.shield_active = False
            self.shield_timer = 0
            p2 = self.phases_cfg[1]
            b.stunned = True
            b.def_down_val = max(b.def_down_val, float(p2.get("break_def_down", 0.15)))
            b.def_down_turns = max(
                b.def_down_turns, int(p2.get("break_def_down_turns", 2))
            )
            self._log_event(
                f"**{source}** phá tan **Ma Thuẫn**! {b.name} bị Choáng 1 vòng & −15% Thủ!",
                highlight=True,
            )
        return damage - absorbed

    def _apply_damage_to_boss(
        self,
        member: _PartyMember,
        dmg: int,
        *,
        is_crit: bool = False,
        allow_lifesteal: bool = True,
        allow_reflect: bool = True,
    ) -> int:
        p = member.unit
        b = self.boss
        actual = max(0, int(dmg))
        if actual <= 0 or b.cur_hp <= 0:
            return 0

        rem = self._absorb_boss_shield(actual, member.name)
        b.cur_hp = max(0, b.cur_hp - rem)
        if is_crit:
            p.companion_crit()
        if (
            rem > 0
            and "divine_skull_indulgence" in p.effect_codes
            and 0 < b.cur_hp < b.max_hp * 0.05
        ):
            actual += b.cur_hp
            b.cur_hp = 0
        member.damage_dealt += actual

        # Hấp Huyết của thành viên
        if allow_lifesteal and member.alive:
            eff_ls = p.ls
            if "unique_huyet_ma_dao" in p.effect_codes and p.cur_hp < p.max_hp * 0.50:
                eff_ls += 0.10
            if is_crit and "unique_huyet_nguyet_ngoc_boi" in p.effect_codes:
                eff_ls *= 2.0
            if eff_ls > 0:
                healed = _heal_unit(p, actual * eff_ls)
                member.healing_done += healed

        # Hook chí mạng
        if is_crit:
            if p.school_id == "kiem_tu" and member.alive:
                healed = _heal_unit(p, p.max_hp * 0.03)
                member.healing_done += healed
            if "unique_am_da_song_kiem" in p.effect_codes:
                p.weapon_cd = max(0, p.weapon_cd - 1)
                p.sig_cd = max(0, p.sig_cd - 1)
                p.talisman_cd = max(0, p.talisman_cd - 1)
            if "set_doc_giao_4" in p.effect_codes:
                p_dmg = max(1, round(_effective_player_atk(p) * 0.10))
                _apply_poison_to_unit(
                    b, p_dmg, _debuff_turns_from(p, 3), source_user_id=member.user_id
                )
            cl = _engraving_val(p, "lv_cam_lieu")
            if cl > 0 and self.rng.random() < (cl / 100.0):
                b.no_heal_turns = max(b.no_heal_turns, 1)

        if "set_han_long_4" in p.effect_codes:
            _try_apply_slow(b, 20, _debuff_turns_from(p, 2), self.rng, chance=0.15)

        # Phản sát thương của Hỗn Độn Cổ Thần Phase 2
        if allow_reflect and b.reflect_turns > 0 and b.reflect_val > 0 and member.alive:
            ref_dmg = max(1, round(actual * b.reflect_val))
            self._apply_damage_to_member(
                member, ref_dmg, allow_reflect=False, bypass_guard=True
            )

        if b.cur_hp <= 0:
            self.status = "won"
            self._log_event(
                f"**{member.name}** tung đòn kết liễu hạ gục **{b.name}**! Tổ đội đại thắng!",
                highlight=True,
            )
        else:
            self._check_phase_transitions()
        return actual

    def _start_member_turn(self, member: _PartyMember) -> bool:
        """Đầu lượt của 1 thành viên. Trả về False nếu thành viên gục ngã hoặc bị khống chế."""
        p = member.unit
        member.turns_taken += 1

        # 1. Hồi máu đầu lượt (Hồi Nguyên + Nho Gia + Set Thụ Linh + Linh Văn Hồi)
        regen_pct = p.regen
        if p.school_id == "nho_gia":
            regen_pct += 0.02
        if "set_thu_linh_4" in p.effect_codes:
            regen_pct += 0.03
        lvh = _engraving_val(p, "lv_linh_van_hoi")
        if lvh > 0 and member.turns_taken % 3 == 0:
            regen_pct += lvh / 100.0
        if regen_pct > 0:
            healed = _heal_unit(p, p.max_hp * regen_pct)
            member.healing_done += healed

        # 2. Độc / Bỏng trên thành viên
        if p.dots:
            next_dots: list[DotEffect] = []
            dot_sum = 0
            for d in p.dots:
                dot_sum += d.damage
                d.turns -= 1
                if d.turns > 0:
                    next_dots.append(d)
            p.dots = next_dots
            if dot_sum > 0:
                actual_loss = min(p.cur_hp, dot_sum)
                p.cur_hp -= dot_sum
                member.damage_taken += max(0, actual_loss)
                if self._check_member_low_hp_and_lethal(member):
                    return False

        # 3. Giảm thời gian buff/debuff & hồi chiêu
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

        if p.school_id == "phu_luc" and member.turns_taken % 4 == 0:
            for t_key in ("loi", "kim", "cam"):
                if p.talismans.get(t_key, 0) == 0:
                    p.talismans[t_key] = 1
                    break

        if "unique_hon_don_hoa_gioi" in p.effect_codes and member.turns_taken % 4 == 0:
            p.guaranteed_crit_next = True

        if p.stunned or p.frozen:
            cc_label = "Đóng Băng" if p.frozen else "Choáng"
            p.stunned = False
            p.frozen = False
            self._log_event(f"{member.name} bị {cc_label}, mất 1 lượt hành động!")
            return False

        return True

    def _choose_member_action(self, member: _PartyMember) -> tuple[str, str | None]:
        """AI chiến thuật phối hợp tổ đội cho từng thành viên."""
        p = member.unit
        b = self.boss
        alive = self._alive()

        off_cfg = (
            self.gd.offhands.get(p.offhand_id)
            if (p.offhand_id and not p.two_handed)
            else None
        )
        off_type = str(off_cfg["skill"]["type"]) if off_cfg else None
        off_ready = off_cfg is not None and p.offhand_cd == 0
        w_ready = bool(
            p.weapon_id and p.weapon_id in self.gd.weapons and p.weapon_cd == 0
        )

        hp_ratio = p.cur_hp / max(1, p.max_hp)
        any_frozen = any(a.unit.frozen or a.unit.stunned for a in alive)
        burning_count = sum(1 for a in alive if _is_burning(a.unit))
        debuffed_count = sum(1 for a in alive if _has_debuffs_to_cleanse(a.unit))
        lowest_ally = min(alive, key=lambda a: a.unit.cur_hp / max(1, a.unit.max_hp))
        lowest_ratio = lowest_ally.unit.cur_hp / max(1, lowest_ally.unit.max_hp)
        urgent_dps = self.shield_active or (self.doom_timer is not None)

        # 1. Như Ý: ưu tiên tuyệt đối giải Đóng Băng cho đồng đội hoặc tẩy Bỏng toàn đội
        if (
            off_ready
            and off_type == "cleanse"
            and (
                any_frozen
                or burning_count >= 2
                or (debuffed_count >= 2)
                or (hp_ratio < 0.65 and _has_debuffs_to_cleanse(p))
            )
        ):
            return "offhand_skill", None

        # 2. Hồi Huyết Đan cứu nguy bản thân
        if p.potions_left > 0 and p.no_heal_turns == 0 and hp_ratio < 0.42:
            return "potion", None

        # 3. Dưỡng Kiếm Hồ Lô: hồi bản thân + đồng đội thấp máu nhất
        if (
            off_ready
            and off_type == "heal"
            and (hp_ratio < 0.70 or lowest_ratio < 0.58)
            and (p.no_heal_turns == 0 or lowest_ally.unit.no_heal_turns == 0)
        ):
            return "offhand_skill", None

        # 4. Khiên nhóm & Đỡ đòn (Binh Gia Giáp Hoàn, Hộ Thuẫn, Phù Lục Kim Giáp Phù)
        if (
            p.school_id == "binh_gia"
            and p.sig_cd == 0
            and p.giap_hoan_turns == 0
            and (
                self.current_phase >= 2
                or hp_ratio < 0.85
                or lowest_ratio < 0.72
                or member.turns_taken == 1
            )
        ):
            return "signature", None

        if (
            off_ready
            and off_type == "shield"
            and p.shield <= 0
            and (self.current_phase >= 2 or lowest_ratio < 0.75 or hp_ratio < 0.75)
        ):
            return "offhand_skill", None

        # 5. Nho Gia: giữ -25% Thủ cho cả tổ đội mọi lúc!
        if (
            p.school_id == "nho_gia"
            and p.sig_cd == 0
            and (
                b.def_down_turns <= 1
                or urgent_dps
                or self.mech_code == "hon_don_co_than"
            )
        ):
            return "signature", None

        # 6. Phù Lục Sư: chọn lá phù theo bối cảnh tổ đội
        if p.school_id == "phu_luc" and p.talisman_cd == 0:
            if (
                self.mech_code == "cuu_u_ma_chu"
                and self.current_phase == 3
                and p.talismans.get("cam", 0) > 0
                and b.no_heal_turns == 0
            ):
                return "signature", "cam"
            low_allies = sum(
                1 for a in alive if (a.unit.cur_hp / max(1, a.unit.max_hp)) < 0.68
            )
            if (
                p.talismans.get("kim", 0) > 0
                and (low_allies >= 2 or hp_ratio < 0.55)
                and not urgent_dps
            ):
                return "signature", "kim"
            if p.talismans.get("loi", 0) > 0:
                return "signature", "loi"
            if p.talismans.get("cam", 0) > 0:
                return "signature", "cam"
            if p.talismans.get("kim", 0) > 0 and p.shield <= 0:
                return "signature", "kim"

        # 7. Mặc Gia: giữ Bản Mệnh Khôi Lỗi hóa lũy gánh đòn
        if p.school_id == "mac_gia" and p.sig_cd == 0:
            lead_dead = (not p.puppets) or p.puppets[0].cur_hp <= 0
            lead_low = bool(
                p.puppets and p.puppets[0].cur_hp < p.puppets[0].max_hp * 0.55
            )
            if (
                lead_dead
                or lead_low
                or (
                    self.current_phase >= 2
                    and (not p.puppets or p.puppets[0].fort_turns == 0)
                )
            ):
                return "signature", None

        # 8. Nhiếp Hồn Linh: giảm Công & Tốc Boss cho toàn đội
        if off_ready and off_type == "debuff" and (b.atk_down_turns <= 1 or urgent_dps):
            return "offhand_skill", None

        # 9. Nếu Boss đang phản 15% sát thương mà máu bản thân quá thấp -> Thủ Thế tránh tự sát
        if (
            b.reflect_turns > 0
            and b.reflect_val > 0
            and hp_ratio < 0.22
            and p.shield <= 0
            and not urgent_dps
        ):
            return "guard", None

        # 10. Kỹ năng dồn sát thương: Kiếm Lai!, Thần Nhân Lôi Cổ Thức, Binh Khí Kỹ, Phụ Khí công
        if p.school_id == "kiem_tu" and p.sig_cd == 0:
            return "signature", None
        if (
            p.school_id == "vo_phu"
            and p.sig_cd == 0
            and (p.stacks >= 3 or urgent_dps or member.turns_taken >= 4)
        ):
            return "signature", None
        if w_ready:
            return "weapon_skill", None
        if off_ready and off_type in ("dmg", "stun", "puppet"):
            return "offhand_skill", None
        if (
            off_ready
            and off_type == "reflect"
            and (member.role_code == "tank" or hp_ratio < 0.70)
        ):
            return "offhand_skill", None
        if p.school_id == "vo_phu" and p.sig_cd == 0:
            return "signature", None

        return "basic", None

    def _execute_member_turn(self, member: _PartyMember) -> None:
        if not self._start_member_turn(member):
            return
        if self.status != "active":
            return

        p = member.unit
        b = self.boss
        alive = self._alive()
        action, talisman = self._choose_member_action(member)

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
            crits = 0
            for idx, mult in enumerate(hits):
                if self.status != "active" or not member.alive:
                    break
                fc = (idx == 0 and force_first_crit) or (idx == 4 and fifth_true_shot)
                h_pen = max(pen, 0.50) if (idx == 4 and fifth_true_shot) else pen
                dmg, is_c = self._calc_member_hit(
                    member,
                    mult,
                    extra_pen=h_pen,
                    force_crit=fc,
                    dragon=p.dragon_opener(action),
                    is_skill=True,
                )
                self._apply_damage_to_boss(member, dmg, is_crit=is_c)
                total_dmg += dmg
                if is_c:
                    crits += 1
            if "set_viem_ma_4" in p.effect_codes and self.status == "active" and hits:
                _apply_burn_to_boss(member, b, 0.12, 2)
            return total_dmg, crits

        acted_offensively = False

        if action == "potion":
            p.potions_left = max(0, p.potions_left - 1)
            healed = _heal_unit(p, p.max_hp * 0.30)
            member.healing_done += healed
            self._log_event(f"{member.name} dùng Hồi Huyết Đan hồi {healed:,} SL.")

        elif action == "guard":
            p.guarding = True
            healed = _heal_unit(p, p.max_hp * 0.05)
            member.healing_done += healed
            self._log_event(
                f"{member.name} vào Thủ Thế (−50% sát thương, hút khiêu khích)."
            )

        elif action == "weapon_skill" and p.weapon_id is not None:
            w_cfg = self.gd.weapons[p.weapon_id]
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
            if "unique_tinh_ha_phu_but" in p.effect_codes and self.status == "active":
                r = _refine_lvl(p, "tinh_ha_phu_but")
                cur_pct = 0.15 + 0.015 * r
                cap_mult = 3.00 + 0.30 * r
                bonus_raw = min(b.cur_hp * cur_pct, _effective_player_atk(p) * cap_mult)
                bonus_dmg = max(1, round(bonus_raw))
                self._apply_damage_to_boss(member, bonus_dmg, is_crit=False)
                dmg += bonus_dmg

            if s_cfg.get("heal_dmg_pct") and member.alive:
                member.healing_done += _heal_unit(p, dmg * float(s_cfg["heal_dmg_pct"]))
            if s_cfg.get("heal_hp_pct") and member.alive:
                member.healing_done += _heal_unit(
                    p, p.max_hp * float(s_cfg["heal_hp_pct"])
                )
            if s_cfg.get("atk_down"):
                b.atk_down_val = max(b.atk_down_val, float(s_cfg["atk_down"]))
                b.atk_down_turns = max(
                    b.atk_down_turns,
                    _debuff_turns_from(p, int(s_cfg.get("atk_down_turns", 2))),
                )
            if s_cfg.get("spd_down"):
                _try_apply_slow(
                    b,
                    int(s_cfg["spd_down"]),
                    _debuff_turns_from(p, int(s_cfg.get("spd_down_turns", 2))),
                    self.rng,
                )
            if s_cfg.get("cleanse_one"):
                if p.dots:
                    p.dots.pop(0)
                elif p.spd_down_turns > 0:
                    p.spd_down_turns = 0
                    p.spd_down_flat = 0
                elif p.atk_down_turns > 0:
                    p.atk_down_turns = 0
            if s_cfg.get("stun"):
                st_ch = (
                    1.0
                    if ("unique_loi_am_song_chuy" in p.effect_codes and b.shield > 0)
                    else float(s_cfg["stun"])
                )
                _try_apply_cc_to_boss(b, st_ch, self.rng)
            if s_cfg.get("gauge_pull"):
                b.gauge = max(0, b.gauge - int(s_cfg["gauge_pull"]))

            cd_val = (
                int(s_cfg["cd"])
                - (1 if p.two_handed else 0)
                - (1 if "unique_tinh_ha_phu_but" in p.effect_codes else 0)
            )
            p.weapon_cd = max(1, cd_val)
            acted_offensively = True
            self._log_event(
                f"{member.name} tung {s_cfg['name']} → {dmg:,}{' (Bạo Kích!)' if crits else ''}"
            )

        elif action == "offhand_skill" and p.offhand_id is not None:
            o_cfg = self.gd.offhands[p.offhand_id]
            s_cfg = o_cfg["skill"]
            stype = str(s_cfg["type"])

            if stype == "shield":
                sh = max(1, round(p.max_hp * float(s_cfg["shield_hp_pct"])))
                p.shield = max(p.shield, p.shield_amount(sh))
                ally_sh = _grant_party_barrier(member, alive, sh, 0.50)
                self._log_event(
                    f"{member.name} dùng **{s_cfg['name']}** → khiên {sh:,} cho bản thân & lá chắn nhóm {ally_sh:,} cho đồng đội!"
                )
            elif stype == "heal":
                base_heal = p.max_hp * float(s_cfg["heal_hp_pct"])
                self_healed = _heal_unit(p, base_heal)
                member.healing_done += self_healed
                p.atk_up_val = max(p.atk_up_val, float(s_cfg.get("atk_up", 0.15)))
                p.atk_up_turns = max(p.atk_up_turns, int(s_cfg.get("atk_up_turns", 2)))
                others = [a for a in alive if a.user_id != member.user_id]
                ally_note = ""
                if others:
                    lowest = min(
                        others, key=lambda a: a.unit.cur_hp / max(1, a.unit.max_hp)
                    )
                    ally_healed = _heal_unit(lowest.unit, base_heal * 0.50)
                    member.healing_done += ally_healed
                    ally_note = f" & chia rượu hồi {ally_healed:,} SL cho {lowest.name}"
                self._log_event(
                    f"{member.name} dùng **{s_cfg['name']}** → hồi {self_healed:,} SL{ally_note}!"
                )
            elif stype == "reflect":
                p.reflect_val = max(p.reflect_val, float(s_cfg["reflect_pct"]))
                p.reflect_turns = max(p.reflect_turns, int(s_cfg["reflect_turns"]))
                self._log_event(
                    f"{member.name} bật {s_cfg['name']} (phản 50% sát thương 2 lượt)."
                )
            elif stype == "cleanse":
                cc_imm = int(s_cfg.get("cc_immune_turns", 2))
                freed_names: list[str] = []
                cleansed_cnt = 0
                for ally in alive:
                    cleaned, broke_cc = _cleanse_unit(ally.unit)
                    ally.unit.cc_immune_turns = max(ally.unit.cc_immune_turns, cc_imm)
                    if cleaned:
                        cleansed_cnt += 1
                    if broke_cc:
                        freed_names.append(ally.name)
                member.cleanses_done += max(1, cleansed_cnt)
                member.healing_done += round(p.max_hp * 0.08 * max(1, cleansed_cnt))
                if freed_names:
                    self._log_event(
                        f"**{member.name}** vung **Như Ý Hộ Thân** giải Đóng Băng cho {', '.join(freed_names)} & ban miễn khống chế toàn đội!",
                        highlight=True,
                    )
                else:
                    self._log_event(
                        f"{member.name} dùng **Như Ý Hộ Thân** tịnh hóa hiệu ứng xấu & miễn khống chế 2 lượt cho toàn tổ đội!"
                    )
            elif stype == "dmg":
                fc = _consume_force_crit(False)
                dmg, _ = _run_skill_hits(
                    [float(x) for x in s_cfg["hits"]], force_first_crit=fc
                )
                _apply_burn_to_boss(
                    member,
                    b,
                    float(s_cfg.get("burn_atk_pct", 0.15)),
                    int(s_cfg.get("burn_turns", 2)),
                )
                acted_offensively = True
                self._log_event(f"{member.name} dùng {s_cfg['name']} → {dmg:,} + Bỏng.")
            elif stype == "stun":
                fc = _consume_force_crit(False)
                dmg, _ = _run_skill_hits(
                    [float(x) for x in s_cfg["hits"]], force_first_crit=fc
                )
                st = _try_apply_cc_to_boss(b, float(s_cfg.get("stun", 0.40)), self.rng)
                acted_offensively = True
                self._log_event(
                    f"{member.name} dùng {s_cfg['name']} → {dmg:,}{' (Choáng!)' if st else ''}"
                )
            elif stype == "debuff":
                fc = _consume_force_crit(False)
                dmg, _ = _run_skill_hits(
                    [float(x) for x in s_cfg["hits"]], force_first_crit=fc
                )
                turns = _debuff_turns_from(p, int(s_cfg.get("turns", 2)))
                b.atk_down_val = max(b.atk_down_val, float(s_cfg.get("atk_down", 0.20)))
                b.atk_down_turns = max(b.atk_down_turns, turns)
                _try_apply_slow(b, int(s_cfg.get("spd_down", 15)), turns, self.rng)
                acted_offensively = True
                self._log_event(
                    f"{member.name} rung **{s_cfg['name']}** → {dmg:,} (giảm 20% Công & 15 Tốc Boss cho cả đội!)."
                )
            elif stype == "puppet":
                alive_pups = [pup for pup in p.puppets if pup.cur_hp > 0]
                if alive_pups:
                    boost = float(s_cfg.get("boost_existing_atk_pct", 0.15))
                    for pup in alive_pups:
                        pup.atk_factor += boost
                    self._log_event(f"{member.name} cường hóa Khôi Lỗi (+15% Công).")
                else:
                    has_xao = "unique_xao_thu_khoi_ti" in p.effect_codes
                    has_vc = "unique_van_co_khoi_ti" in p.effect_codes
                    vc_r = _refine_lvl(p, "van_co_khoi_ti") if has_vc else 0
                    extra_atk = (
                        float(self.gd.uniques["xao_thu_khoi_ti"]["puppet_atk_bonus"])
                        if has_xao
                        else 0.0
                    ) + (0.05 * vc_r if has_vc else 0.0)
                    exp_mult = (
                        float(self.gd.uniques["van_co_khoi_ti"]["explode_mult"])
                        + 0.25 * vc_r
                        if has_vc
                        else 0.0
                    )
                    kl = _engraving_val(p, "lv_khoi_linh") / 100.0
                    pup_hp = max(
                        1, round(p.max_hp * float(s_cfg["puppet_hp_pct"]) * (1.0 + kl))
                    )
                    p.puppets.append(
                        PuppetState(
                            name="Khôi Lỗi Phụ",
                            max_hp=pup_hp,
                            cur_hp=pup_hp,
                            atk_factor=(float(s_cfg["puppet_atk_pct"]) + extra_atk)
                            * (1.0 + kl),
                            share=float(s_cfg["puppet_share"]),
                            temp_turns=int(s_cfg.get("puppet_turns", 3)),
                            inherit_pen=has_xao,
                            explode_mult=exp_mult,
                        )
                    )
                    self._log_event(f"{member.name} dựng Khôi Lỗi Phụ ({pup_hp:,} SL).")

            p.offhand_cd = int(s_cfg["cd"])

        elif action == "signature" and p.school_id is not None:
            sch_cfg = self.gd.schools[p.school_id]
            sig = sch_cfg["signature"]
            if p.school_id == "kiem_tu":
                fc = _consume_force_crit(p.first_attack)
                dmg, crits = _run_skill_hits([2.20], pen=0.30, force_first_crit=fc)
                p.sword_boost_turns = 2
                p.sig_cd = int(sig["cd"])
                acted_offensively = True
                self._log_event(
                    f'**{member.name}** xuất khiếu **"Kiếm Lai!"** → {dmg:,}{" (Bạo Kích!)" if crits else ""}',
                    highlight=(dmg >= round(self.boss.max_hp * 0.06)),
                )
            elif p.school_id == "vo_phu":
                hits = [0.70, 0.90, 1.10] + ([1.30] if p.stacks >= 4 else [])
                fc = _consume_force_crit(False)
                dmg, crits = _run_skill_hits(hits, force_first_crit=fc)
                p.sig_cd = int(sig["cd"])
                acted_offensively = True
                self._log_event(
                    f"**{member.name}** tung **Thần Nhân Lôi Cổ Thức ({len(hits)} quyền)** → {dmg:,}{' (Bạo Kích!)' if crits else ''}",
                    highlight=(
                        len(hits) == 4 and dmg >= round(self.boss.max_hp * 0.06)
                    ),
                )
            elif p.school_id == "phu_luc":
                t_choice = talisman or "loi"
                p.talismans[t_choice] = 0
                p.talisman_cd = 2
                if t_choice == "loi":
                    fc = _consume_force_crit(False)
                    dmg, crits = _run_skill_hits([2.40], pen=0.25, force_first_crit=fc)
                    acted_offensively = True
                    self._log_event(
                        f"{member.name} tế **Lôi Phù** → {dmg:,}{' (Bạo Kích!)' if crits else ''}"
                    )
                elif t_choice == "kim":
                    sh = max(1, round(p.max_hp * 0.25))
                    p.shield = max(p.shield, p.shield_amount(sh))
                    p.dr_buff_val = max(p.dr_buff_val, 0.20)
                    p.dr_buff_turns = max(p.dr_buff_turns, 3)
                    ally_sh = _grant_party_barrier(member, alive, sh, 0.50)
                    self._log_event(
                        f"**{member.name}** dán **Kim Giáp Phù** → khiên {sh:,} & lá chắn nhóm {ally_sh:,} cho toàn tổ đội!"
                    )
                elif t_choice == "cam":
                    fc = _consume_force_crit(False)
                    dmg, _ = _run_skill_hits([1.00], force_first_crit=fc)
                    b.spd_down_pct = max(b.spd_down_pct, 0.20)
                    b.spd_down_turns = max(b.spd_down_turns, 3)
                    b.no_heal_turns = max(b.no_heal_turns, 3)
                    acted_offensively = True
                    self._log_event(
                        f"**{member.name}** dán **Sơn Thủy Cấm Chế Phù** → {dmg:,} (giảm 20% Tốc & Cấm Hồi Máu Boss 3 vòng!)",
                        highlight=(
                            self.mech_code == "cuu_u_ma_chu" and self.current_phase == 3
                        ),
                    )
            elif p.school_id == "nho_gia":
                fc = _consume_force_crit(False)
                dmg, _ = _run_skill_hits([2.00], force_first_crit=fc)
                b.def_down_val = max(b.def_down_val, 0.25)
                b.def_down_turns = max(b.def_down_turns, _debuff_turns_from(p, 3))
                p.sig_cd = int(sig["cd"])
                acted_offensively = True
                is_hi = (
                    self.mech_code == "hon_don_co_than"
                    and self.current_phase == 1
                    and member.turns_taken <= 2
                )
                self._log_event(
                    f"**{member.name}** viết chữ 'Phá' (**Ngôn Xuất Pháp Tùy**) → {dmg:,} (−25% Thủ Boss cho cả tổ đội!)",
                    highlight=is_hi,
                )
            elif p.school_id == "binh_gia":
                sh = max(1, round(p.max_hp * 0.30))
                p.shield = max(p.shield, p.shield_amount(sh))
                p.giap_hoan_turns = 3
                p.sig_cd = int(sig["cd"])
                ally_sh = _grant_party_barrier(member, alive, sh, 0.50)
                self._log_event(
                    f"**{member.name}** bật **Giáp Hoàn Hóa Khải** → khiên {sh:,}, khiêu khích tuyến đầu & chia khiên nhóm {ally_sh:,}!",
                    highlight=(member.turns_taken == 1),
                )
            elif p.school_id == "mac_gia":
                if not p.puppets:
                    has_xao = "unique_xao_thu_khoi_ti" in p.effect_codes
                    pup_hp = max(1, round(p.max_hp * 0.40))
                    p.puppets.append(
                        PuppetState(
                            name="Bản Mệnh Khôi Lỗi",
                            max_hp=pup_hp,
                            cur_hp=round(pup_hp * 0.50),
                            atk_factor=0.55 + (0.30 if has_xao else 0.0),
                            share=0.30,
                            fort_turns=2,
                            inherit_pen=has_xao,
                        )
                    )
                else:
                    lead = p.puppets[0]
                    if lead.cur_hp <= 0:
                        lead.cur_hp = max(1, round(lead.max_hp * 0.50))
                    lead.fort_turns = 2
                p.sig_cd = int(sig["cd"])
                self._log_event(
                    f"{member.name} thi triển **Mặc Thủ** — Khôi Lỗi hóa lũy gánh 60% sát thương & giữ tuyến đầu!"
                )

        else:
            # Đánh thường
            fc = _consume_force_crit(False)
            dmg, is_c = self._calc_member_hit(member, 1.0, force_crit=fc, is_basic=True)
            self._apply_damage_to_boss(member, dmg, is_crit=is_c)
            total_b = dmg

            if p.double_basic_mult > 0 and self.status == "active" and member.alive:
                d2, c2 = self._calc_member_hit(
                    member, p.double_basic_mult, is_basic=True
                )
                self._apply_damage_to_boss(member, d2, is_crit=c2)
                total_b += d2
            if (
                "unique_hu_vo_song_kiem" in p.effect_codes
                and self.status == "active"
                and member.alive
            ):
                r = _refine_lvl(p, "hu_vo_song_kiem")
                d_hu, c_hu = self._calc_member_hit(
                    member, 0.50 + 0.06 * r, is_basic=True
                )
                self._apply_damage_to_boss(member, d_hu, is_crit=c_hu)
                total_b += d_hu
            if (
                "unique_ba_vuong_thuong" in p.effect_codes
                and p.stacks >= 3
                and self.status == "active"
                and member.alive
            ):
                d_bv, c_bv = self._calc_member_hit(member, 0.40, is_basic=True)
                self._apply_damage_to_boss(member, d_bv, is_crit=c_bv)
                total_b += d_bv
            if p.school_id == "vo_phu":
                p.stacks = min(5, p.stacks + 1)
            acted_offensively = True
            self._log_event(
                f"{member.name} đánh thường → {total_b:,}{' (Bạo Kích!)' if is_c else ''}"
            )

        if acted_offensively:
            p.first_attack = False

        # Đòn nối tự động cuối lượt: Phi kiếm Ôn Dưỡng, Khôi Lỗi, Khai Thiên Đao, Thánh Nhân Giới Xích
        if p.school_id == "kiem_tu" and self.status == "active" and member.alive:
            sw_mult = 0.30 if p.sword_boost_turns > 0 else 0.12
            sw_dmg, sw_c = self._calc_member_hit(member, sw_mult)
            self._apply_damage_to_boss(
                member, sw_dmg, is_crit=sw_c, allow_reflect=False
            )

        if p.puppets and self.status == "active" and member.alive:
            for pup in list(p.puppets):
                if pup.cur_hp <= 0 or self.status != "active":
                    continue
                pup_pen = 0.0 if pup.inherit_pen else -p.pen
                pup_dmg, _ = self._calc_member_hit(
                    member, pup.atk_factor, extra_pen=pup_pen, allow_crit=False
                )
                self._apply_damage_to_boss(
                    member,
                    pup_dmg,
                    is_crit=False,
                    allow_lifesteal=False,
                    allow_reflect=False,
                )
                if pup.fort_turns > 0:
                    pup.fort_turns -= 1
                if pup.temp_turns > 0:
                    pup.temp_turns -= 1
                    if pup.temp_turns <= 0:
                        pup.cur_hp = 0

        if (
            "unique_khai_thien_dao" in p.effect_codes
            and member.turns_taken % 5 == 0
            and self.status == "active"
            and member.alive
        ):
            r = _refine_lvl(p, "khai_thien_dao")
            kt_dmg, kt_c = self._calc_member_hit(
                member, 4.00 + 0.25 * r, extra_pen=1.0, is_skill=True
            )
            self._apply_damage_to_boss(
                member, kt_dmg, is_crit=kt_c, allow_reflect=False
            )
            self._log_event(
                f"**{member.name}** giáng **Khai Thiên Nhất Kích** → {kt_dmg:,}!",
                highlight=True,
            )

        if (
            "unique_thanh_nhan_gioi_xich" in p.effect_codes
            and member.turns_taken % 5 == 0
            and self.status == "active"
        ):
            b.silenced_turns = max(b.silenced_turns, 1)
            self._log_event(
                f"{member.name} dùng Thánh Ngôn phong ấn {b.name} (Câm Lặng 1 vòng)!"
            )

    def _execute_boss_turn(self) -> None:
        b = self.boss
        self.round_no += 1
        if self.round_no > self.max_rounds:
            self.status = "lost"
            self._log_event(
                f"Hết giới hạn {self.max_rounds} vòng — tổ đội rút lui!", highlight=True
            )
            return

        # 1. Độc / Bỏng trên Boss
        if b.dots:
            next_dots: list[DotEffect] = []
            dot_total = 0
            sources = {m.user_id: m for m in self.party}
            for d in b.dots:
                dot_total += d.damage
                if d.source_user_id in sources:
                    sources[d.source_user_id].damage_dealt += d.damage
                d.turns -= 1
                if d.turns > 0:
                    next_dots.append(d)
            b.dots = next_dots
            if dot_total > 0:
                rem_dot = self._absorb_boss_shield(dot_total, "Độc/Bỏng")
                b.cur_hp = max(0, b.cur_hp - rem_dot)
                if b.cur_hp <= 0:
                    self.status = "won"
                    self._log_event(
                        f"**{b.name}** gục ngã bởi Độc/Bỏng ({dot_total:,})!",
                        highlight=True,
                    )
                    return
                self._check_phase_transitions()

        # 2. Giảm thời gian hiệu ứng trên Boss
        was_silenced = b.silenced_turns > 0
        for attr in (
            "atk_up_turns",
            "atk_down_turns",
            "def_down_turns",
            "spd_down_turns",
            "dr_buff_turns",
            "reflect_turns",
            "cc_immune_turns",
            "silenced_turns",
        ):
            val = int(getattr(b, attr))
            if val > 0:
                setattr(b, attr, val - 1)
        if b.spd_down_turns <= 0:
            b.spd_down_flat = 0
            b.spd_down_pct = 0.0

        # Cấm Liệu phải còn hiệu lực khi Boss dùng Hút Hồn ở lượt cuối.
        self._perform_boss_action(was_silenced)
        b.no_heal_turns = max(0, b.no_heal_turns - 1)

    def _perform_boss_action(self, was_silenced: bool) -> None:
        b = self.boss
        if not was_silenced:
            b.actions_taken += 1
        act_no = b.actions_taken

        if b.stunned or b.frozen:
            b.stunned = False
            b.frozen = False
            self._log_event(
                f"Vòng {self.round_no}: {b.name} bị khống chế, bỏ lỡ hành động!"
            )
            return

        alive = self._alive()
        if not alive:
            self.status = "lost"
            return

        enrage_mult = (
            self.enrage_atk_mult if self.round_no >= self.enrage_round else 1.0
        )
        if self.round_no == self.enrage_round:
            self._log_event(
                f"Vòng {self.round_no}: **{b.name}** bước vào trạng thái Cuồng Nộ (+40% Công)!",
                highlight=True,
            )

        # 3. Thực thi cơ chế riêng theo từng Bí Cảnh & Phase
        if self.mech_code == "cuu_u_ma_chu":
            self._boss_turn_cuu_u(act_no, enrage_mult, was_silenced)
        elif self.mech_code == "thai_co_kiem_linh":
            self._boss_turn_kiem_linh(act_no, enrage_mult, was_silenced)
        elif self.mech_code == "hon_don_co_than":
            self._boss_turn_hon_don(act_no, enrage_mult, was_silenced)
        else:
            target = _pick_weighted_target(alive, self.rng)
            raw_hit, _ = calc_hit_damage(b, target.unit, enrage_mult, self.rng)
            dealt = self._apply_damage_to_member(target, raw_hit)
            self._log_event(
                f"Vòng {self.round_no}: {b.name} tấn công {target.name} → {dealt:,}"
            )

    def _boss_turn_cuu_u(
        self, act_no: int, enrage_mult: float, was_silenced: bool
    ) -> None:
        b = self.boss
        p1, p2, p3 = self.phases_cfg[0], self.phases_cfg[1], self.phases_cfg[2]
        alive = self._alive()

        # Kiểm tra đếm ngược Ma Thuẫn ở Phase 2
        if self.shield_active and not was_silenced:
            self.shield_timer -= 1
            if self.shield_timer <= 0 and b.shield > 0:
                b.shield = 0
                self.shield_active = False
                pct = float(p2.get("explode_member_hp_pct", 0.32))
                hits_txt: list[str] = []
                for m in list(self._alive()):
                    exp_raw = max(1, round(m.unit.max_hp * pct))
                    dealt = self._apply_damage_to_member(
                        m, exp_raw, allow_reflect=False
                    )
                    hits_txt.append(f"{m.name} −{dealt:,}")
                self._log_event(
                    f"Vòng {self.round_no}: **Ma Thuẫn phát nổ (Cửu U Ma Bộc)!** ({', '.join(hits_txt)})",
                    highlight=True,
                )
                if self.status != "active":
                    return

        alive = self._alive()
        if not alive:
            self.status = "lost"
            return

        if self.current_phase == 3:
            atk_m = (1.0 + float(p3.get("atk_bonus_pct", 0.25))) * enrage_mult
            aoe_m = float(p3.get("aoe_mult", 0.55)) * atk_m
            total_dealt = 0
            parts: list[str] = []
            for m in list(alive):
                raw_h, _ = calc_hit_damage(b, m.unit, aoe_m, self.rng)
                dealt = self._apply_damage_to_member(m, raw_h)
                total_dealt += dealt
                parts.append(f"{m.name} −{dealt:,}")
            drain_pct = float(p3.get("drain_heal_pct", 0.35))
            healed = _heal_unit(b, total_dealt * drain_pct)
            heal_note = (
                f" → Boss Hút Hồn hồi {healed:,} SL"
                if healed > 0
                else " *(Hút Hồn bị chặn!)*"
            )
            self._log_event(
                f"Vòng {self.round_no}: {b.name} tung **Hút Hồn AoE** ({', '.join(parts)}){heal_note}"
            )
            return

        # Phase 1 & 2: Quét ngang 2 mục tiêu mỗi 2 hành động, còn lại đánh đơn + Suy Nhược
        cleave_every = int(p1.get("cleave_every_actions", 2))
        if (not was_silenced) and act_no % cleave_every == 0 and len(alive) >= 2:
            targets = _pick_cleave_targets(
                alive, int(p1.get("cleave_targets", 2)), self.rng
            )
            c_mult = float(p1.get("cleave_mult", 0.72)) * enrage_mult
            parts = []
            for t in targets:
                raw_h, _ = calc_hit_damage(b, t.unit, c_mult, self.rng)
                dealt = self._apply_damage_to_member(t, raw_h)
                parts.append(f"{t.name} −{dealt:,}")
            self._log_event(
                f"Vòng {self.round_no}: {b.name} quét **Ma Trảo Hoành Tảo** → {', '.join(parts)}"
            )
        else:
            target = _pick_weighted_target(alive, self.rng)
            raw_h, is_c = calc_hit_damage(b, target.unit, enrage_mult, self.rng)
            dealt = self._apply_damage_to_member(target, raw_h)
            weak_note = ""
            if target.alive and self.rng.random() < float(
                p1.get("weaken_chance", 0.25)
            ):
                target.unit.atk_down_val = max(
                    target.unit.atk_down_val, float(p1.get("weaken_atk_down", 0.10))
                )
                target.unit.atk_down_turns = max(
                    target.unit.atk_down_turns, int(p1.get("weaken_turns", 2))
                )
                weak_note = " + Suy Nhược"
            self._log_event(
                f"Vòng {self.round_no}: {b.name} đánh {target.name} → {dealt:,}{' (Bạo!)' if is_c else ''}{weak_note}"
            )

    def _boss_turn_kiem_linh(
        self, act_no: int, enrage_mult: float, was_silenced: bool
    ) -> None:
        b = self.boss
        p1, p2, p3 = self.phases_cfg[0], self.phases_cfg[1], self.phases_cfg[2]
        alive = self._alive()

        # Phase 3: Vạn Kiếm Quy Tông AoE toàn đội
        if self.current_phase == 3:
            aoe_m = (
                float(p3.get("aoe_mult", 0.65))
                * (1.0 + float(p3.get("atk_bonus_pct", 0.20)))
                * enrage_mult
            )
            parts: list[str] = []
            for m in list(alive):
                raw_h, _ = calc_hit_damage(b, m.unit, aoe_m, self.rng)
                dealt = self._apply_damage_to_member(m, raw_h)
                parts.append(f"{m.name} −{dealt:,}")
            self._log_event(
                f"Vòng {self.round_no}: {b.name} tung **Vạn Kiếm Quy Tông** → {', '.join(parts)}"
            )
            return

        # Phase 1 & 2: Kiếm Khí Xuyên Phá (Tank khiêu khích chặn lại; không có Tank thì ngắm người máu thấp nhất!)
        has_tank = _has_active_tank_taunt(alive)
        if has_tank:
            target = max(alive, key=_aggro_weight)
            mult = float(p1.get("taunted_mult", 1.00)) * enrage_mult
            pen = float(p1.get("taunted_extra_pen", 0.10))
            hit_tag = " *(Tank chặn kiếm khí)*"
        else:
            target = min(
                alive,
                key=lambda m: (m.unit.cur_hp / max(1, m.unit.max_hp), m.unit.cur_hp),
            )
            mult = float(p1.get("snipe_mult", 1.15)) * enrage_mult
            pen = float(p1.get("snipe_extra_pen", 0.25))
            hit_tag = " **[Kiếm Khí Xuyên Phá mục tiêu yếu máu!]**"

        raw_h, is_c = calc_hit_damage(b, target.unit, mult, self.rng, extra_pen=pen)
        dealt = self._apply_damage_to_member(target, raw_h)
        self._log_event(
            f"Vòng {self.round_no}: {b.name} chém {target.name} → {dealt:,}{' (Bạo!)' if is_c else ''}{hit_tag}"
        )
        if self.status != "active":
            return

        # Phase 2: Đóng Băng 1 thành viên ngẫu nhiên mỗi 3 hành động
        if self.current_phase == 2 and not was_silenced:
            freeze_every = int(p2.get("freeze_every_actions", 3))
            if act_no % freeze_every == 0:
                cands = [m for m in self._alive() if not m.unit.frozen]
                if cands:
                    victim = self.rng.choice(cands)
                    if _try_apply_cc_to_member(
                        victim,
                        float(p2.get("freeze_chance", 0.85)),
                        self.rng,
                        freeze=True,
                    ):
                        self._log_event(
                            f"Vòng {self.round_no}: {b.name} phóng **Băng Kiếm Ấn** Đóng Băng **{victim.name}**!",
                            highlight=True,
                        )
                    else:
                        self._log_event(
                            f"Vòng {self.round_no}: {victim.name} kháng thành công Băng Kiếm Ấn!"
                        )

    def _boss_turn_hon_don(
        self, act_no: int, enrage_mult: float, was_silenced: bool
    ) -> None:
        b = self.boss
        p1, p2, p3 = self.phases_cfg[0], self.phases_cfg[1], self.phases_cfg[2]
        alive = self._alive()

        # Phase 3: Diệt Thế 6 vòng tốc chiến
        if self.current_phase == 3:
            if self.doom_timer is not None:
                self.doom_timer -= 1
                if self.doom_timer <= 0:
                    for m in list(alive):
                        m.damage_taken += m.unit.cur_hp
                        m.unit.cur_hp = 0
                    self.status = "lost"
                    self._log_event(
                        f"Vòng {self.round_no}: **Thiên Đạo Diệt Thế giáng lâm!** Tổ đội không kịp kết liễu trong 6 vòng và toàn diệt!",
                        highlight=True,
                    )
                    return

            aoe_m = float(p3.get("aoe_mult", 0.62)) * enrage_mult
            parts: list[str] = []
            for m in list(alive):
                raw_h, _ = calc_hit_damage(b, m.unit, aoe_m, self.rng)
                dealt = self._apply_damage_to_member(m, raw_h)
                parts.append(f"{m.name} −{dealt:,}")
            rem_txt = (
                f" *(còn {self.doom_timer} vòng trước Diệt Thế!)*"
                if self.doom_timer is not None
                else ""
            )
            self._log_event(
                f"Vòng {self.round_no}: {b.name} giáng **Thiên Phạt AoE** → {', '.join(parts)}{rem_txt}"
            )
            return

        # Phase 2: Phản 15% (đã bật liên tục) + Bỏng toàn đội mỗi 2 hành động
        if self.current_phase == 2:
            burn_every = int(p2.get("burn_every_actions", 2))
            if (not was_silenced) and act_no % burn_every == 0:
                aoe_m = float(p2.get("aoe_mult", 0.52)) * enrage_mult
                burn_dmg = max(1, round(b.atk * float(p2.get("burn_atk_pct", 0.12))))
                burn_t = int(p2.get("burn_turns", 2))
                parts = []
                for m in list(alive):
                    raw_h, _ = calc_hit_damage(b, m.unit, aoe_m, self.rng)
                    dealt = self._apply_damage_to_member(m, raw_h)
                    if m.alive and m.unit.cc_immune_turns <= 0:
                        m.unit.dots.append(
                            DotEffect(kind="burn", damage=burn_dmg, turns=burn_t)
                        )
                    parts.append(f"{m.name} −{dealt:,}")
                self._log_event(
                    f"Vòng {self.round_no}: {b.name} phun **Hỗn Độn Viêm** toàn đội (+Bỏng {burn_dmg:,}/lượt) → {', '.join(parts)}"
                )
            else:
                target = _pick_weighted_target(alive, self.rng)
                raw_h, is_c = calc_hit_damage(b, target.unit, enrage_mult, self.rng)
                dealt = self._apply_damage_to_member(target, raw_h)
                self._log_event(
                    f"Vòng {self.round_no}: {b.name} giáng chưởng vào {target.name} → {dealt:,}{' (Bạo!)' if is_c else ''}"
                )
            return

        # Phase 1: Thủ cực dày x2.2 + quét 2 mục tiêu mỗi 3 hành động
        cleave_every = int(p1.get("cleave_every_actions", 3))
        if (not was_silenced) and act_no % cleave_every == 0 and len(alive) >= 2:
            targets = _pick_cleave_targets(
                alive, int(p1.get("cleave_targets", 2)), self.rng
            )
            c_mult = float(p1.get("cleave_mult", 0.78)) * enrage_mult
            parts = []
            for t in targets:
                raw_h, _ = calc_hit_damage(b, t.unit, c_mult, self.rng)
                dealt = self._apply_damage_to_member(t, raw_h)
                parts.append(f"{t.name} −{dealt:,}")
            self._log_event(
                f"Vòng {self.round_no}: {b.name} quét **Thần Giáp Chấn** → {', '.join(parts)}"
            )
        else:
            target = _pick_weighted_target(alive, self.rng)
            raw_h, is_c = calc_hit_damage(b, target.unit, enrage_mult, self.rng)
            dealt = self._apply_damage_to_member(target, raw_h)
            self._log_event(
                f"Vòng {self.round_no}: {b.name} đánh {target.name} → {dealt:,}{' (Bạo!)' if is_c else ''}"
            )

    def run(self) -> CoopBattleResult:
        """Chạy vòng lặp thanh hành động 1000 điểm cho tới khi thắng hoặc thua."""
        safety_ticks = 0
        while self.status == "active" and safety_ticks < 2000:
            safety_ticks += 1
            alive = self._alive()
            if not alive:
                self.status = "lost"
                break

            ready_members = [m for m in alive if m.unit.gauge >= 1000]
            boss_ready = self.boss.gauge >= 1000

            if not ready_members and not boss_ready:
                for m in alive:
                    m.unit.gauge += max(1, round(_effective_spd(m.unit)))
                self.boss.gauge += max(1, round(_effective_spd(self.boss)))
                continue

            # Chọn chủ thể có thanh hành động cao nhất (ưu tiên tổ đội khi hòa)
            best_member = (
                max(ready_members, key=lambda m: m.unit.gauge)
                if ready_members
                else None
            )
            if best_member is not None and (
                not boss_ready or best_member.unit.gauge >= self.boss.gauge
            ):
                best_member.unit.gauge -= 1000
                self._execute_member_turn(best_member)
            elif boss_ready:
                self.boss.gauge -= 1000
                self._execute_boss_turn()

        if self.status == "active":
            self.status = "lost"

        if self.phases_log:
            self.phases_log[-1]["end_round"] = max(1, self.round_no)
            self.phases_log[-1]["boss_hp_end"] = self.boss.cur_hp

        # Tính điểm đóng góp tổng hợp để chọn MVP công bằng cho cả DPS, Tank và Hỗ Trợ
        member_stats: list[dict[str, Any]] = []
        best_mvp_key = (-1.0, -1, 0)
        mvp_uid = self.party[0].user_id

        for idx, m in enumerate(self.party):
            base_score = (
                float(m.damage_dealt)
                + 0.85 * float(m.damage_mitigated)
                + 1.10 * float(m.healing_done)
                + 0.25 * float(m.damage_taken)
            )
            score = round(base_score * (1.08 if m.alive else 1.0), 1)
            key = (score, m.damage_dealt, -idx)
            if key > best_mvp_key:
                best_mvp_key = key
                mvp_uid = m.user_id

            member_stats.append(
                {
                    "user_id": m.user_id,
                    "name": m.name,
                    "school_id": m.unit.school_id,
                    "role_code": m.role_code,
                    "role_label": m.role_label,
                    "damage_dealt": int(m.damage_dealt),
                    "damage_taken": int(m.damage_taken),
                    "damage_mitigated": int(m.damage_mitigated),
                    "healing_done": int(m.healing_done),
                    "alive": bool(m.alive),
                    "hp_left": max(0, int(m.unit.cur_hp)),
                    "max_hp": int(m.unit.max_hp),
                    "mvp_score": score,
                }
            )

        return CoopBattleResult(
            won=(self.status == "won"),
            dungeon_id=str(self.dungeon["id"]),
            dungeon_name=str(self.dungeon["name"]),
            boss_name=str(self.boss.name),
            turns_elapsed=max(1, self.round_no),
            boss_hp_left=max(0, int(self.boss.cur_hp)),
            boss_max_hp=int(self.boss.max_hp),
            phases_reached=self.phases_reached,
            phases_log=self.phases_log,
            highlights=self.highlights[:14],
            full_log=self.full_log,
            member_stats=member_stats,
            mvp_user_id=mvp_uid,
        )


def run_coop_dungeon_battle(
    dungeon_id: str,
    party_members: list[dict[str, Any]],
    rng: random.Random,
) -> CoopBattleResult:
    """Chạy trận Bí Cảnh Tổ Đội 2–4 người chống Boss 3-Phase và trả về `CoopBattleResult`."""
    runner = _CoopBattleRunner(dungeon_id, party_members, rng)
    return runner.run()


# =============================================================================
# TÍNH PHẦN THƯỞNG BÍ CẢNH CHO TỪNG THÀNH VIÊN
# =============================================================================


def _roll_coop_item_rarity(
    raw_weights: dict[str, float],
    rng: random.Random,
    *,
    mf_pct: float = 0.0,
    cam_pity: int = 0,
) -> tuple[str, int, bool]:
    gd = get_game_data()
    threshold = int(gd.drop_tables["cam_pity_threshold"])
    cur_pity = max(0, int(cam_pity))

    if cur_pity >= threshold:
        return "cam", 0, True

    eff_mf = max(0.0, min(STAT_CAPS["mf"], float(mf_pct))) / 100.0
    weights: list[tuple[str, float]] = []
    for rid in RARITY_IDS:
        w = float(raw_weights.get(rid, 0.0))
        if w <= 0.0:
            continue
        if rid in ("cam", "do") and eff_mf > 0.0:
            w *= 1.0 + eff_mf
        weights.append((rid, w))

    if not weights:
        return "tim", cur_pity + 1, False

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


def roll_coop_member_rewards(
    dungeon_id: str,
    rng: random.Random,
    *,
    player_level: int,
    school_id: str | None = None,
    is_mvp: bool = False,
    mf_pct: float = 0.0,
    cam_pity: int = 0,
    now_ts: int = 0,
) -> dict[str, Any]:
    """Tính thưởng Bí Cảnh Tổ Đội cho 1 thành viên (tài nguyên, Linh Văn Thạch, Mảnh Thiên Đạo, Pháp Bảo, MVP & Danh hiệu)."""
    cfg = get_coop_config()
    dungeon = get_coop_dungeon(dungeon_id)
    rw = dungeon["rewards"]
    if dungeon.get("min_level"):
        return {
            **rw,
            "raw_sc": 0,
            "raw_tuvi": 0,
            "cong_hien": 0,
            "manh_thien_dao": 0,
            "items": [],
            "cam_pity_after": cam_pity,
            "pity_triggered": False,
            "title_id": None,
            "title_name": None,
        }
    mvp_cfg = cfg.get("mvp_bonus") or {"linh_van_thach": 1, "cong_hien": 10}

    ilv = max(1, min(50, int(player_level)))
    rarity, new_pity, pity_triggered = _roll_coop_item_rarity(
        rw.get("item_drop_weights") or {"tim": 80.0, "cam": 19.5, "do": 0.5},
        rng,
        mf_pct=mf_pct,
        cam_pity=cam_pity,
    )

    set_source = rng.choice(["viem_ma", "han_long"]) if rarity == "tim" else None
    unique_source = "boss_50" if rarity == "cam" else None
    item = generate_dropped_item(
        ilv,
        rarity,
        rng,
        school_id=school_id,
        set_source_id=set_source,
        unique_source_key=unique_source,
        now_ts=now_ts,
    )

    lvt = int(rw.get("linh_van_thach", 2)) + (
        int(mvp_cfg.get("linh_van_thach", 1)) if is_mvp else 0
    )
    ch = int(rw.get("cong_hien", 35)) + (
        int(mvp_cfg.get("cong_hien", 10)) if is_mvp else 0
    )
    shard_chance = float(rw.get("manh_thien_dao_chance", 0.0))
    shards = 1 if (shard_chance > 0.0 and rng.random() < shard_chance) else 0

    return {
        "raw_sc": int(rw.get("sc", 1800)),
        "raw_tuvi": int(rw.get("tu_vi", 900)),
        "huyen_thiet": int(rw.get("huyen_thiet", 6)),
        "linh_tran": int(rw.get("linh_tran", 40)),
        "cong_hien": ch,
        "linh_van_thach": lvt,
        "manh_thien_dao": shards,
        "items": [item],
        "cam_pity_after": new_pity,
        "pity_triggered": pity_triggered,
        "title_id": rw.get("title_id"),
        "title_name": rw.get("title_name"),
    }
