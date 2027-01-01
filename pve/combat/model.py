"""Mô hình trạng thái chiến đấu tuần tự hóa được (`to_dict` / `from_dict`) để lưu session vào SQLite."""

from __future__ import annotations

import copy
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class DotEffect:
    kind: str  # "poison" | "burn"
    damage: int
    turns: int
    source_user_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> DotEffect:
        return cls(
            kind=str(raw["kind"]),
            damage=int(raw["damage"]),
            turns=int(raw["turns"]),
            source_user_id=raw.get("source_user_id"),
        )


@dataclass
class PuppetState:
    name: str
    max_hp: int
    cur_hp: int
    atk_factor: float
    share: float
    fort_turns: int = 0
    fort_share: float = 0.60
    temp_turns: int = (
        0  # 0 = vĩnh viễn (Mặc Gia / Thiên Cơ), >0 = tạm thời (Khôi Lỗi Ti)
    )
    inherit_pen: bool = False
    explode_mult: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> PuppetState:
        return cls(
            name=str(raw.get("name", "Khôi Lỗi")),
            max_hp=int(raw["max_hp"]),
            cur_hp=int(raw["cur_hp"]),
            atk_factor=float(raw["atk_factor"]),
            share=float(raw["share"]),
            fort_turns=int(raw.get("fort_turns", 0)),
            fort_share=float(raw.get("fort_share", 0.60)),
            temp_turns=int(raw.get("temp_turns", 0)),
            inherit_pen=bool(raw.get("inherit_pen", False)),
            explode_mult=float(raw.get("explode_mult", 0.0)),
        )


@dataclass
class Combatant:
    name: str
    level: int
    max_hp: int
    cur_hp: int
    atk: int
    def_: int
    spd: int
    crit: float = 5.0
    cdmg: float = 150.0
    pen: float = 0.0
    ls: float = 0.0
    boss_dmg: float = 0.0
    dr: float = 0.0
    ten: float = 0.0
    regen: float = 0.0
    skill_dmg_pct: float = 0.0
    double_basic_mult: float = 0.0

    # Cấu hình nhân vật
    is_boss: bool = False
    school_id: str | None = None
    weapon_id: str | None = None
    offhand_id: str | None = None
    two_handed: bool = False
    effect_codes: list[str] = field(default_factory=list)
    engraving_codes: list[str] = field(default_factory=list)
    engraving_vals: dict[str, float] = field(default_factory=dict)
    refine_map: dict[str, int] = field(default_factory=dict)

    # Trạng thái động trong trận
    gauge: int = 0
    shield: int = 0
    shield_absorbed: int = 0
    weapon_cd: int = 0
    offhand_cd: int = 0
    sig_cd: int = 0
    talismans: dict[str, int] = field(
        default_factory=lambda: {"loi": 1, "kim": 1, "cam": 1}
    )
    talisman_cd: int = 0
    potions_left: int = 0
    big_potion_used: bool = False
    guarding: bool = False
    first_attack: bool = True
    stacks: int = 0  # Quyền Ý (Võ Phu) hoặc Sát Khí (Binh Gia)
    sword_boost_turns: int = 0
    giap_hoan_turns: int = 0

    # Hiệu ứng buff / debuff theo lượt
    atk_up_val: float = 0.0
    atk_up_turns: int = 0
    atk_down_val: float = 0.0
    atk_down_turns: int = 0
    def_down_val: float = 0.0
    def_down_turns: int = 0
    spd_down_flat: int = 0
    spd_down_pct: float = 0.0
    spd_down_turns: int = 0
    spd_bonus_battle: int = 0
    dr_buff_val: float = 0.0
    dr_buff_turns: int = 0
    reflect_val: float = 0.0
    reflect_turns: int = 0
    no_heal_turns: int = 0
    stunned: bool = False
    frozen: bool = False
    cc_immune_turns: int = 0
    silenced_turns: int = 0
    dots: list[DotEffect] = field(default_factory=list)
    puppets: list[PuppetState] = field(default_factory=list)

    # Cờ hiệu ứng Unique / Set
    revive_used: bool = False
    time_ring_used: bool = False
    guaranteed_crit_next: bool = False
    opening_dr_turns: int = 0
    set_thach_khoi_cd: int = 0

    # Trạng thái riêng của quái / boss / raid
    actions_taken: int = 0
    ailment_type: str | None = None
    ailment_chance: float = 0.0
    mechanic_code: str | None = None
    mechanic_data: dict[str, Any] = field(default_factory=dict)

    def shield_amount(self, base: int) -> int:
        return round(base * 1.2) if "pve_buff_shield" in self.effect_codes else base

    def companion_crit(self) -> None:
        if "indescribable_distance" in self.effect_codes:
            stacks = self.mechanic_data.get("distance_stacks", 0)
            if stacks < 12:
                self.mechanic_data["distance_stacks"] = stacks + 1
                self.crit = min(75.0, self.crit + 1.5)
                self.cdmg += 3

    def companion_revive(self) -> bool:
        if (
            self.cur_hp <= 0
            and "perpetual_matrix" in self.effect_codes
            and not self.mechanic_data.get("matrix_used")
        ):
            self.mechanic_data["matrix_used"] = True
            self.cur_hp = 1
            return True
        return False

    def dragon_opener(self, skill: str) -> bool:
        if "final_dragon_apocalypse" not in self.effect_codes:
            return False
        used = self.mechanic_data.setdefault("dragon_skills", [])
        if skill in used:
            return False
        used.append(skill)
        return True

    def below_hp_fraction(self, threshold: float) -> bool:
        """Bỏ phần SL đệm của Hung Thú khi xét ngưỡng kích hoạt trang bị."""
        offset = self.mechanic_data.get("raid_hp_offset", 0)
        maximum = self.mechanic_data.get("raid_max_hp", self.max_hp)
        return self.cur_hp - offset < maximum * threshold

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["dots"] = [x.to_dict() for x in self.dots]
        d["puppets"] = [p.to_dict() for p in self.puppets]
        return d

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Combatant:
        copied = dict(raw)
        dots = [DotEffect.from_dict(x) for x in (copied.pop("dots", None) or [])]
        puppets = [
            PuppetState.from_dict(p) for p in (copied.pop("puppets", None) or [])
        ]
        engraving_codes = [str(x) for x in (copied.pop("engraving_codes", None) or [])]
        engraving_vals = {
            str(k): float(v)
            for k, v in (copied.pop("engraving_vals", None) or {}).items()
        }
        refine_map = {
            str(k): int(v) for k, v in (copied.pop("refine_map", None) or {}).items()
        }
        obj = cls(
            **copied,
            engraving_codes=engraving_codes,
            engraving_vals=engraving_vals,
            refine_map=refine_map,
        )
        obj.dots = dots
        obj.puppets = puppets
        return obj


@dataclass
class BattleState:
    mode: str  # "hunt" | "boss" | "raid" | "abyss"
    player: Combatant
    enemy: Combatant
    player_turn: int = 0
    max_player_turns: int = 30
    enrage_turn: int = 20
    boss_charging: bool = False
    status: str = "active"  # "active" | "won" | "lost" | "fled"
    total_damage_dealt: int = 0
    logs: list[str] = field(default_factory=list)
    last_turn_logs: list[str] = field(default_factory=list)
    raid_effect: str | None = None
    raid_params: dict[str, Any] = field(default_factory=dict)
    abyss_floor: int = 0
    abyss_affixes: list[str] = field(default_factory=list)
    wave_index: int = 1
    total_waves: int = 1
    wave_queue: list[dict[str, Any]] = field(default_factory=list)

    def add_log(self, text: str) -> None:
        self.logs.append(text)
        self.last_turn_logs.append(text)
        if len(self.logs) > 80:
            self.logs = self.logs[-80:]

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "player": self.player.to_dict(),
            "enemy": self.enemy.to_dict(),
            "player_turn": self.player_turn,
            "max_player_turns": self.max_player_turns,
            "enrage_turn": self.enrage_turn,
            "boss_charging": self.boss_charging,
            "status": self.status,
            "total_damage_dealt": self.total_damage_dealt,
            "logs": list(self.logs[-30:]),
            "last_turn_logs": list(self.last_turn_logs),
            "raid_effect": self.raid_effect,
            "raid_params": dict(self.raid_params),
            "abyss_floor": int(self.abyss_floor),
            "abyss_affixes": list(self.abyss_affixes),
            "wave_index": int(self.wave_index),
            "total_waves": int(self.total_waves),
            "wave_queue": copy.deepcopy(self.wave_queue),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> BattleState:
        return cls(
            mode=str(raw["mode"]),
            player=Combatant.from_dict(raw["player"]),
            enemy=Combatant.from_dict(raw["enemy"]),
            player_turn=int(raw.get("player_turn", 0)),
            max_player_turns=int(raw.get("max_player_turns", 30)),
            enrage_turn=int(raw.get("enrage_turn", 20)),
            boss_charging=bool(raw.get("boss_charging", False)),
            status=str(raw.get("status", "active")),
            total_damage_dealt=int(raw.get("total_damage_dealt", 0)),
            logs=list(raw.get("logs") or []),
            last_turn_logs=list(raw.get("last_turn_logs") or []),
            raid_effect=raw.get("raid_effect"),
            raid_params=dict(raw.get("raid_params") or {}),
            abyss_floor=int(raw.get("abyss_floor", 0)),
            abyss_affixes=[str(x) for x in (raw.get("abyss_affixes") or [])],
            wave_index=int(raw.get("wave_index", 1)),
            total_waves=int(raw.get("total_waves", 1)),
            wave_queue=copy.deepcopy(list(raw.get("wave_queue") or [])),
        )
