"""Mô hình trạng thái chiến đấu tuần tự hóa được (`to_dict` / `from_dict`) để lưu session vào SQLite."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class DotEffect:
    kind: str  # "poison" | "burn"
    damage: int
    turns: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "DotEffect":
        return cls(
            kind=str(raw["kind"]),
            damage=int(raw["damage"]),
            turns=int(raw["turns"]),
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
    temp_turns: int = 0  # 0 = vĩnh viễn (Mặc Gia / Thiên Cơ), >0 = tạm thời (Khôi Lỗi Ti)
    inherit_pen: bool = False
    explode_mult: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "PuppetState":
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

    # Trạng thái động trong trận
    gauge: int = 0
    shield: int = 0
    shield_absorbed: int = 0
    weapon_cd: int = 0
    offhand_cd: int = 0
    sig_cd: int = 0
    talismans: dict[str, int] = field(default_factory=lambda: {"loi": 1, "kim": 1, "cam": 1})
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

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["dots"] = [x.to_dict() for x in self.dots]
        d["puppets"] = [p.to_dict() for p in self.puppets]
        return d

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Combatant":
        copied = dict(raw)
        dots = [DotEffect.from_dict(x) for x in (copied.pop("dots", None) or [])]
        puppets = [PuppetState.from_dict(p) for p in (copied.pop("puppets", None) or [])]
        obj = cls(**copied)
        obj.dots = dots
        obj.puppets = puppets
        return obj


@dataclass
class BattleState:
    mode: str  # "hunt" | "boss" | "raid"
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
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "BattleState":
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
        )
