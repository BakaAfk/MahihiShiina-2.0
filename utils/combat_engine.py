"""Pure Python simultaneous turn-based (We-Go) combat engine for Beyonder Boss Raids.

Zero `disnake` dependencies: deterministic given an explicit `random.Random` instance,
JSON-serializable (< 1 KB per active raid) for SQLite WAL crash recovery, and directly
usable for Monte Carlo balance verification.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import random
from typing import Any

from utils.boss_data import (
    BOSS_DEFS,
    INTERMEDIATE_BONUS_BY_SEQ,
    SEALS_CLIMAX_BY_PARTY,
    SEALS_NORMAL_BY_PARTY,
    SEQUENCE_BASE_STATS,
    SPLASH_RATIO_BY_PARTY,
    TOUGHNESS_BY_PARTY,
    BossDef,
    clamp_sync_seq_for_boss,
    has_passive,
)

ACTION_ATTACK = "atk"
ACTION_DEFEND = "def"
ACTION_DODGE = "dodge"
VALID_ACTIONS = (ACTION_ATTACK, ACTION_DEFEND, ACTION_DODGE)


def compute_mitigation(target_def: float, k_s: float, pen: float = 0.0) -> float:
    """Hyperbolic DEF mitigation normalized by Sequence constant K_S."""
    clamped_pen = max(0.0, min(0.95, float(pen)))
    eff_def = max(0.0, float(target_def) * (1.0 - clamped_pen))
    if eff_def <= 0.0 or k_s <= 0.0:
        return 0.0
    return eff_def / (eff_def + float(k_s))


def compute_dodge_chance(
    player_dodge: float,
    boss_acc: float,
    consecutive_dodges: int,
    *,
    fatigue_step: float = 0.25,
    bonus_pct: float = 0.0,
    max_cap: float = 0.85,
) -> float:
    raw = (
        0.55
        + (float(player_dodge) - float(boss_acc)) * 0.005
        + float(bonus_pct)
        - float(fatigue_step) * max(0, int(consecutive_dodges))
    )
    return max(0.10, min(float(max_cap), raw))


@dataclass
class BossIntent:
    key: str  # "normal" | "pierce" | "sweep" | "charge" | "cataclysm" | "haunt_thorns" | "pierce_lock"
    tag: str  # Bracket label shown on Embed, e.g. "[PHÁ GIÁP]"
    name: str
    description: str
    mult: float = 1.20
    acc_delta: int = 0
    hits: int = 1
    pen: float = 0.0
    seals_max: int = 0
    seals_left: int = 0
    target_uid: int | None = None
    strips_buff: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "tag": self.tag,
            "name": self.name,
            "description": self.description,
            "mult": self.mult,
            "acc_delta": self.acc_delta,
            "hits": self.hits,
            "pen": self.pen,
            "seals_max": self.seals_max,
            "seals_left": self.seals_left,
            "target_uid": self.target_uid,
            "strips_buff": self.strips_buff,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "BossIntent":
        return cls(
            key=str(data["key"]),
            tag=str(data["tag"]),
            name=str(data["name"]),
            description=str(data.get("description", "")),
            mult=float(data.get("mult", 1.2)),
            acc_delta=int(data.get("acc_delta", 0)),
            hits=int(data.get("hits", 1)),
            pen=float(data.get("pen", 0.0)),
            seals_max=int(data.get("seals_max", 0)),
            seals_left=int(data.get("seals_left", 0)),
            target_uid=int(data["target_uid"]) if data.get("target_uid") is not None else None,
            strips_buff=bool(data.get("strips_buff", False)),
        )


@dataclass
class CombatPlayer:
    user_id: int
    name: str
    pathway_id: str
    true_seq: int  # Real sequence owned by player (controls unlocked passives & loot cap)
    seq_name: str
    max_hp: int
    hp: int
    atk: int
    defense: int
    dodge: int
    passive_bonus_pct: int = 0
    tru_luc: int = 0  # 0..2
    consecutive_dodges: int = 0
    shield: int = 0
    stunned: bool = False
    afk_streak: int = 0
    coma: bool = False
    # Pathway-specific state counters
    figurines: int = 0          # fool_7 (max 2)
    first_miss_used: bool = False
    ngu_hoa_used: bool = False  # fool_0
    door_marks: int = 0         # door_7
    stolen_def: int = 0         # error_9
    stolen_def_rounds: int = 0
    guaranteed_crit: bool = False  # error_7
    sun_halo: int = 0           # sun_3 accumulated heal/shield
    sun_revive_used: bool = False  # sun_0
    dice_stacks: int = 0        # phong_phap_9 (0..3)
    deferred_dmg_q: list[int] = field(default_factory=list)  # thong_tri_vn_7
    curfew_cd: int = 0          # thong_tri_vn_3
    shared_charge_pct: int = 0  # thong_tri_vn_0
    crumbs: int = 0             # com_chuot_9 (0..4)
    fake_death_used: bool = False  # com_chuot_3
    soul_trauma_rounds: int = 0    # Anti-immortality 3-round lockout
    # Contribution telemetry
    dmg_dealt: int = 0
    support_done: int = 0
    toughness_broken: int = 0

    @property
    def alive(self) -> bool:
        return self.hp > 0 and not self.coma

    def has_p(self, milestone_seq: int) -> bool:
        return has_passive(self.pathway_id, self.true_seq, milestone_seq)

    def to_dict(self) -> dict[str, Any]:
        return {
            "uid": self.user_id,
            "name": self.name,
            "pw": self.pathway_id,
            "seq": self.true_seq,
            "sname": self.seq_name,
            "mhp": self.max_hp,
            "hp": self.hp,
            "atk": self.atk,
            "def": self.defense,
            "dod": self.dodge,
            "pb": self.passive_bonus_pct,
            "tl": self.tru_luc,
            "cdod": self.consecutive_dodges,
            "shd": self.shield,
            "stn": self.stunned,
            "afk": self.afk_streak,
            "coma": self.coma,
            "fig": self.figurines,
            "fmu": self.first_miss_used,
            "nhu": self.ngu_hoa_used,
            "dm": self.door_marks,
            "sdef": self.stolen_def,
            "sdefr": self.stolen_def_rounds,
            "gcrit": self.guaranteed_crit,
            "halo": self.sun_halo,
            "srev": self.sun_revive_used,
            "dice": self.dice_stacks,
            "defq": list(self.deferred_dmg_q),
            "curf": self.curfew_cd,
            "shc": self.shared_charge_pct,
            "crm": self.crumbs,
            "fdu": self.fake_death_used,
            "str": self.soul_trauma_rounds,
            "dd": self.dmg_dealt,
            "sd": self.support_done,
            "tb": self.toughness_broken,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "CombatPlayer":
        return cls(
            user_id=int(d["uid"]),
            name=str(d["name"]),
            pathway_id=str(d["pw"]),
            true_seq=int(d["seq"]),
            seq_name=str(d.get("sname", "")),
            max_hp=int(d["mhp"]),
            hp=int(d["hp"]),
            atk=int(d["atk"]),
            defense=int(d["def"]),
            dodge=int(d["dod"]),
            passive_bonus_pct=int(d.get("pb", 0)),
            tru_luc=int(d.get("tl", 0)),
            consecutive_dodges=int(d.get("cdod", 0)),
            shield=int(d.get("shd", 0)),
            stunned=bool(d.get("stn", False)),
            afk_streak=int(d.get("afk", 0)),
            coma=bool(d.get("coma", False)),
            figurines=int(d.get("fig", 0)),
            first_miss_used=bool(d.get("fmu", False)),
            ngu_hoa_used=bool(d.get("nhu", False)),
            door_marks=int(d.get("dm", 0)),
            stolen_def=int(d.get("sdef", 0)),
            stolen_def_rounds=int(d.get("sdefr", 0)),
            guaranteed_crit=bool(d.get("gcrit", False)),
            sun_halo=int(d.get("halo", 0)),
            sun_revive_used=bool(d.get("srev", False)),
            dice_stacks=int(d.get("dice", 0)),
            deferred_dmg_q=[int(x) for x in d.get("defq", [])],
            curfew_cd=int(d.get("curf", 0)),
            shared_charge_pct=int(d.get("shc", 0)),
            crumbs=int(d.get("crm", 0)),
            fake_death_used=bool(d.get("fdu", False)),
            soul_trauma_rounds=int(d.get("str", 0)),
            dmg_dealt=int(d.get("dd", 0)),
            support_done=int(d.get("sd", 0)),
            toughness_broken=int(d.get("tb", 0)),
        )


@dataclass
class RaidCombatState:
    boss_id: str
    sync_seq: int
    k_s: int
    max_rounds: int
    enrage_start_round: int
    boss_name: str
    boss_max_hp: int
    boss_hp: int
    boss_atk: int
    boss_def: int
    boss_acc: int
    max_toughness: int
    toughness: int
    intent: BossIntent
    players: list[CombatPlayer]
    round_no: int = 1
    phase: int = 1
    status: str = "active"  # "active" | "won" | "lost"
    vulnerable_rounds: int = 0
    temperance_lock: int = 0  # Prevents chain-stunlocking on wakeup round
    phase_gate_triggered: bool = False
    boss_enrage_bonus_pct: int = 0
    boss_def_zero_rounds: int = 0
    boss_curfew_debuff: bool = False
    decree: str | None = None  # None | "no_force" | "no_hide" (Boss 3 Phase 2)
    spirit_threads: int = 0    # fool_5 (0..3)
    poison_stacks: int = 0     # com_chuot_7 (0..4 or 6)
    poison_rounds: int = 0
    poison_source_atk: int = 0
    team_atk_buff_pct: int = 0
    team_atk_buff_rounds: int = 0
    next_round_sun_atk_pct: int = 0
    error_time_ext_used: int = 0
    pattern_cursor: int = 0
    phase2_charge_done: bool = False
    phase3_charge_done: bool = False
    last_round_logs: list[str] = field(default_factory=list)

    def active_players(self) -> list[CombatPlayer]:
        return [p for p in self.players if p.alive]

    def has_short_afk_timer(self) -> bool:
        return any(p.alive and p.afk_streak >= 2 for p in self.players)

    def contribution_percentages(self) -> dict[int, float]:
        scores: dict[int, float] = {}
        scale = max(0.5, self.k_s / 100.0)
        for p in self.players:
            raw = float(p.dmg_dealt) + 1.2 * float(p.support_done) + 35.0 * scale * float(p.toughness_broken)
            scores[p.user_id] = max(0.0, raw)
        total = sum(scores.values())
        if total <= 0.0:
            even = 100.0 / max(1, len(self.players))
            return {p.user_id: round(even, 1) for p in self.players}
        return {uid: round(val * 100.0 / total, 1) for uid, val in scores.items()}

    def to_dict(self) -> dict[str, Any]:
        return {
            "bid": self.boss_id,
            "sseq": self.sync_seq,
            "ks": self.k_s,
            "mr": self.max_rounds,
            "esr": self.enrage_start_round,
            "bname": self.boss_name,
            "bmhp": self.boss_max_hp,
            "bhp": self.boss_hp,
            "batk": self.boss_atk,
            "bdef": self.boss_def,
            "bacc": self.boss_acc,
            "mtgh": self.max_toughness,
            "tgh": self.toughness,
            "intent": self.intent.to_dict(),
            "players": [p.to_dict() for p in self.players],
            "rnd": self.round_no,
            "ph": self.phase,
            "st": self.status,
            "vuln": self.vulnerable_rounds,
            "tlock": self.temperance_lock,
            "pgt": self.phase_gate_triggered,
            "benr": self.boss_enrage_bonus_pct,
            "bdfz": self.boss_def_zero_rounds,
            "bcurf": self.boss_curfew_debuff,
            "dec": self.decree,
            "sthr": self.spirit_threads,
            "pstk": self.poison_stacks,
            "prnd": self.poison_rounds,
            "patk": self.poison_source_atk,
            "tatk": self.team_atk_buff_pct,
            "tatkr": self.team_atk_buff_rounds,
            "nsun": self.next_round_sun_atk_pct,
            "etex": self.error_time_ext_used,
            "pcur": self.pattern_cursor,
            "p2c": self.phase2_charge_done,
            "p3c": self.phase3_charge_done,
            "logs": list(self.last_round_logs[-4:]),
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "RaidCombatState":
        return cls(
            boss_id=str(d["bid"]),
            sync_seq=int(d["sseq"]),
            k_s=int(d["ks"]),
            max_rounds=int(d.get("mr", 18)),
            enrage_start_round=int(d.get("esr", 16)),
            boss_name=str(d["bname"]),
            boss_max_hp=int(d["bmhp"]),
            boss_hp=int(d["bhp"]),
            boss_atk=int(d["batk"]),
            boss_def=int(d["bdef"]),
            boss_acc=int(d["bacc"]),
            max_toughness=int(d["mtgh"]),
            toughness=int(d["tgh"]),
            intent=BossIntent.from_dict(d["intent"]),
            players=[CombatPlayer.from_dict(x) for x in d["players"]],
            round_no=int(d.get("rnd", 1)),
            phase=int(d.get("ph", 1)),
            status=str(d.get("st", "active")),
            vulnerable_rounds=int(d.get("vuln", 0)),
            temperance_lock=int(d.get("tlock", 0)),
            phase_gate_triggered=bool(d.get("pgt", False)),
            boss_enrage_bonus_pct=int(d.get("benr", 0)),
            boss_def_zero_rounds=int(d.get("bdfz", 0)),
            boss_curfew_debuff=bool(d.get("bcurf", False)),
            decree=d.get("dec"),
            spirit_threads=int(d.get("sthr", 0)),
            poison_stacks=int(d.get("pstk", 0)),
            poison_rounds=int(d.get("prnd", 0)),
            poison_source_atk=int(d.get("patk", 0)),
            team_atk_buff_pct=int(d.get("tatk", 0)),
            team_atk_buff_rounds=int(d.get("tatkr", 0)),
            next_round_sun_atk_pct=int(d.get("nsun", 0)),
            error_time_ext_used=int(d.get("etex", 0)),
            pattern_cursor=int(d.get("pcur", 0)),
            phase2_charge_done=bool(d.get("p2c", False)),
            phase3_charge_done=bool(d.get("p3c", False)),
            last_round_logs=[str(x) for x in d.get("logs", [])],
        )


def build_boss_intent(state: RaidCombatState) -> BossIntent:
    """Select the Boss's next telegraphed action according to Boss ID, HP phase, and cursor."""
    party_n = max(1, min(3, len(state.players)))
    hp_pct = (state.boss_hp * 100.0) / max(1, state.boss_max_hp)
    bid = state.boss_id

    if bid == "nightwatcher":
        if hp_pct < 45.0 and not state.phase2_charge_done:
            state.phase = 2
            state.phase2_charge_done = True
            seals = SEALS_NORMAL_BY_PARTY[party_n]
            return BossIntent(
                key="charge",
                tag="[TỤ LỰC]",
                name="Bài Thơ Ác Mộng",
                description=f"Boss ngưng đánh để gồng đại chiêu (Ấn Nghi Thức: {seals}). Cả đội hãy dồn [Tấn Công] phá Ấn!",
                mult=0.0,
                seals_max=seals,
                seals_left=seals,
            )
        if hp_pct < 45.0:
            state.phase = 2
        idx = state.pattern_cursor % 3
        state.pattern_cursor += 1
        if idx == 0:
            return BossIntent(
                key="normal",
                tag="[ĐÒN THƯỜNG]",
                name="Chém Ngang Lưỡi Hái",
                description="Đòn chém chuẩn 1.20x ATK vào mục tiêu tiền tuyến.",
                mult=1.20,
            )
        if idx == 1:
            return BossIntent(
                key="pierce",
                tag="[PHÁ GIÁP]",
                name="Bổ Dọc Đoạt Mệnh",
                description="Đòn đơn cực nặng 2.20x ATK xuyên 55% DEF & xuyên Thủ, nhưng chậm (-40 Chính xác).",
                mult=2.20,
                acc_delta=-40,
                pen=0.55,
            )
        return BossIntent(
            key="sweep",
            tag="[QUÉT RỘNG]",
            name="Xiềng Xích Bóng Tối",
            description="Quét 3 hit x 0.52x ATK toàn đội (+55 Chính xác), 35% gây Choáng người không Phòng Thủ.",
            mult=0.52,
            acc_delta=55,
            hits=3,
        )

    if bid == "mirror_parasite":
        if hp_pct < 50.0:
            state.phase = 2
            if not state.phase2_charge_done and state.pattern_cursor % 4 == 0:
                state.phase2_charge_done = True
                seals = SEALS_NORMAL_BY_PARTY[party_n]
                return BossIntent(
                    key="charge",
                    tag="[TỤ LỰC]",
                    name="Cộng Hưởng Vạn Kính",
                    description=f"Tụ mảnh kính gồng đại chiêu (Ấn Nghi Thức: {seals}). Hãy dồn [Tấn Công] cắt chiêu!",
                    mult=0.0,
                    seals_max=seals,
                    seals_left=seals,
                )
            idx = state.pattern_cursor % 3
            state.pattern_cursor += 1
            if idx in (0, 2):
                living = state.active_players()
                weakest = min(living, key=lambda p: p.hp / max(1, p.max_hp)) if living else None
                acc_mod = -50 if len(living) <= 1 else -40
                t_name = weakest.name if weakest else "mục tiêu yếu nhất"
                return BossIntent(
                    key="pierce_lock",
                    tag="[PHÁ GIÁP]",
                    name=f"Ký Sinh Tử Huyệt -> {t_name}",
                    description=f"Chỉ mặt {t_name} (2.20x ATK, xuyên 55% DEF, {acc_mod} Chính xác). Người bị chỉ mặt hãy [Né Tránh]!",
                    mult=2.20,
                    acc_delta=acc_mod,
                    pen=0.55,
                    target_uid=weakest.user_id if weakest else None,
                )
            return BossIntent(
                key="sweep",
                tag="[QUÉT RỘNG]",
                name="Mưa Kính Vỡ",
                description="Bắn 3 đợt mảnh gương (3 x 0.52x ATK, +55 Chính xác, 35% Choáng nếu không Phòng Thủ).",
                mult=0.52,
                acc_delta=55,
                hits=3,
            )

        idx = state.pattern_cursor % 3
        state.pattern_cursor += 1
        if idx == 1:
            return BossIntent(
                key="haunt_thorns",
                tag="[ÁM ẢNH]",
                name="Gương Gai Phản Xạ",
                description="Bắn kính nhẹ 0.70x ATK toàn đội; ai bấm [Tấn Công] bị phản ngược 60% sát thương vừa gây ra!",
                mult=0.70,
            )
        if idx == 2:
            return BossIntent(
                key="pierce",
                tag="[PHÁ GIÁP]",
                name="Mảnh Kính Xuyên Tâm",
                description="Đâm trực diện 2.20x ATK xuyên 55% DEF (-40 Chính xác).",
                mult=2.20,
                acc_delta=-40,
                pen=0.55,
            )
        return BossIntent(
            key="normal",
            tag="[ĐÒN THƯỜNG]",
            name="Bàn Tay Trong Gương",
            description="Vồ 1.20x ATK từ mặt gương tối.",
            mult=1.20,
        )

    # Default / Boss 3: void_arbiter
    if hp_pct <= 35.0:
        state.phase = 3
        state.decree = None
        if not state.phase3_charge_done:
            state.phase3_charge_done = True
            seals = SEALS_CLIMAX_BY_PARTY[party_n]
            return BossIntent(
                key="charge",
                tag="[TỤ LỰC]",
                name="Xử Quyết Hư Không",
                description=f"Bản án tối hậu (Ấn Nghi Thức: {seals}). Phá vỡ Ấn làm Boss sập giáp DEF = 0 trong 2 vòng!",
                mult=0.0,
                seals_max=seals,
                seals_left=seals,
            )
    elif hp_pct <= 65.0:
        state.phase = 2
        if (state.round_no % 2) == 0 or state.decree is None:
            state.decree = "no_force" if state.decree != "no_force" else "no_hide"

    idx = state.pattern_cursor % 3
    state.pattern_cursor += 1
    if idx == 0:
        return BossIntent(
            key="pierce",
            tag="[PHÁ GIÁP]",
            name="Búa Phán Quyết",
            description="Giáng búa 2.20x ATK xuyên 55% DEF (-40 Chính xác).",
            mult=2.20,
            acc_delta=-40,
            pen=0.55,
        )
    if idx == 1:
        return BossIntent(
            key="sweep",
            tag="[QUÉT RỘNG]",
            name="Sương Mù Trục Xuất",
            description="Quét 3 x 0.52x ATK toàn đội (+55 Chính xác), gây Choáng và tước 1 tầng Trữ Lực của người không Phòng Thủ.",
            mult=0.52,
            acc_delta=55,
            hits=3,
            strips_buff=True,
        )
    return BossIntent(
        key="normal",
        tag="[ĐÒN THƯỜNG]",
        name="Xích Luật Trói Buộc",
        description="Quật xích đồng 1.25x ATK.",
        mult=1.25,
    )


def create_raid_state(
    boss_id: str,
    participants: list[dict[str, Any]],
    *,
    host_seq: int | None = None,
    max_rounds: int = 18,
    enrage_start_round: int = 16,
    hp_scale_2p: float = 2.05,
    hp_scale_3p: float = 3.35,
    atk_scale_2p: float = 1.12,
    atk_scale_3p: float = 1.22,
) -> RaidCombatState:
    """Initialize a new 1-3 player Boss Raid state with Spiritual Level Sync."""
    boss: BossDef = BOSS_DEFS.get(boss_id) or BOSS_DEFS["nightwatcher"]
    party_n = max(1, min(3, len(participants)))
    anchor_seq = int(host_seq) if host_seq is not None else int(participants[0]["sequence_num"])
    sync_seq = clamp_sync_seq_for_boss(boss, anchor_seq)
    base = SEQUENCE_BASE_STATS[sync_seq]

    hp_scale = 1.0 if party_n == 1 else (float(hp_scale_2p) if party_n == 2 else float(hp_scale_3p))
    atk_scale = 1.0 if party_n == 1 else (float(atk_scale_2p) if party_n == 2 else float(atk_scale_3p))

    boss_max_hp = max(100, int(round(base["boss_hp"] * boss.hp_mult * hp_scale)))
    boss_atk = max(10, int(round(base["boss_atk"] * boss.atk_mult * atk_scale)))
    boss_def = max(5, int(round(base["boss_def"] * boss.def_mult)))
    toughness = TOUGHNESS_BY_PARTY[party_n]

    combat_players: list[CombatPlayer] = []
    for p in participants[:3]:
        true_seq = int(p["sequence_num"])
        pw_id = str(p["pathway_id"])
        p_bonus = INTERMEDIATE_BONUS_BY_SEQ.get(true_seq, 0)
        cp = CombatPlayer(
            user_id=int(p["user_id"]),
            name=str(p["name"]),
            pathway_id=pw_id,
            true_seq=true_seq,
            seq_name=str(p.get("seq_name", f"DS {true_seq}")),
            max_hp=base["hp"],
            hp=base["hp"],
            atk=base["atk"],
            defense=base["def"],
            dodge=base["dodge"],
            passive_bonus_pct=p_bonus,
            figurines=1 if has_passive(pw_id, true_seq, 7) else 0,
        )
        combat_players.append(cp)

    dummy_intent = BossIntent(key="normal", tag="[ĐÒN THƯỜNG]", name="Khởi tạo", description="")
    state = RaidCombatState(
        boss_id=boss.id,
        sync_seq=sync_seq,
        k_s=base["k_s"],
        max_rounds=max(10, int(max_rounds)),
        enrage_start_round=max(6, int(enrage_start_round)),
        boss_name=boss.name,
        boss_max_hp=boss_max_hp,
        boss_hp=boss_max_hp,
        boss_atk=boss_atk,
        boss_def=boss_def,
        boss_acc=base["boss_acc"],
        max_toughness=toughness,
        toughness=toughness,
        intent=dummy_intent,
        players=combat_players,
    )
    state.intent = build_boss_intent(state)
    return state


def _apply_damage_to_boss(state: RaidCombatState, raw_dmg: int, *, bypass_gate: bool = False) -> int:
    dmg = max(1, int(raw_dmg))
    boss_def_obj = BOSS_DEFS.get(state.boss_id)
    gate_pct = boss_def_obj.phase_gate_pct if boss_def_obj else 0
    if gate_pct > 0 and not state.phase_gate_triggered and not bypass_gate:
        gate_hp = int(round(state.boss_max_hp * gate_pct / 100.0))
        if state.boss_hp > gate_hp and (state.boss_hp - dmg) < gate_hp:
            before_gate = state.boss_hp - gate_hp
            overflow = dmg - before_gate
            dmg = before_gate + max(1, int(overflow * 0.25))
            state.phase_gate_triggered = True
    actual = min(state.boss_hp, dmg)
    state.boss_hp = max(0, state.boss_hp - actual)
    return actual


def _heal_player(player: CombatPlayer, amount: int) -> int:
    if not player.alive or amount <= 0:
        return 0
    gain = min(player.max_hp - player.hp, int(amount))
    player.hp += gain
    return gain


def _apply_hit_to_player(
    state: RaidCombatState,
    target: CombatPlayer,
    raw_dmg: int,
    *,
    is_single_target: bool = False,
    is_cataclysm: bool = False,
    logs: list[str],
) -> int:
    if not target.alive or raw_dmg <= 0:
        return 0
    dmg = int(raw_dmg)

    # Fool Seq 0: Ngu Hóa (once per match before Cataclysm or lethal blow)
    fool_god = next((p for p in state.active_players() if p.has_p(0) and p.pathway_id == "fool" and not p.ngu_hoa_used), None)
    if fool_god is not None and (is_cataclysm or dmg >= target.hp + target.shield):
        fool_god.ngu_hoa_used = True
        reduced = int(round(dmg * 0.30))
        fool_god.support_done += max(0, dmg - reduced)
        dmg = max(1, reduced)
        if state.temperance_lock == 0:
            state.toughness = max(0, state.toughness - 4)
            fool_god.toughness_broken += 4
        logs.append(f"{fool_god.name} kích hoạt [Ngu Hóa] hạ sát thương và dội 4 Định Lực!")

    # Thống Trị VN Seq 7: Biên Bản Tạm Giữ (defer 40% of single-target hit > 25% Max HP over 2 rounds)
    if is_single_target and target.has_p(7) and target.pathway_id == "thong_tri_vn" and dmg > int(target.max_hp * 0.25):
        deferred = int(round(dmg * 0.40))
        half = max(1, deferred // 2)
        target.deferred_dmg_q.extend([half, max(1, deferred - half)])
        target.support_done += deferred
        dmg = max(1, dmg - deferred)

    # Absorb with Shield first
    if target.shield > 0:
        absorbed = min(target.shield, dmg)
        target.shield -= absorbed
        dmg -= absorbed
        if dmg <= 0:
            return 0

    if dmg >= target.hp:
        # Death-prevention passives (blocked if soul_trauma_rounds > 0)
        if target.soul_trauma_rounds == 0:
            if target.pathway_id == "com_chuot" and target.has_p(3) and not target.fake_death_used:
                target.fake_death_used = True
                target.soul_trauma_rounds = 3
                saved = dmg - (target.hp - 1)
                target.hp = 1
                target.crumbs = 4
                target.support_done += max(1, saved)
                logs.append(f"{target.name} kích hoạt [Truyền Nước Cầm Hơi] giữ lại 1 HP!")
                return max(0, saved)
            sun_god = next(
                (p for p in state.active_players() if p.pathway_id == "sun" and p.has_p(0) and not p.sun_revive_used),
                None,
            )
            if sun_god is not None:
                sun_god.sun_revive_used = True
                target.soul_trauma_rounds = 3
                keep_hp = max(1, int(round(target.max_hp * 0.15)))
                keep_shd = max(1, int(round(target.max_hp * 0.10)))
                target.hp = keep_hp
                target.shield += keep_shd
                sun_god.support_done += keep_hp + keep_shd
                logs.append(f"{sun_god.name} dùng [Chân Dương Vĩnh Hằng] cứu {target.name}!")
                return dmg

    taken = min(target.hp, dmg)
    target.hp = max(0, target.hp - taken)
    return taken


def resolve_round(
    state: RaidCombatState,
    submitted_actions: dict[int, str],
    *,
    rng: random.Random | None = None,
) -> dict[str, Any]:
    """Resolve one simultaneous We-Go round across all 4 Priority Brackets."""
    r = rng or random
    if state.status != "active":
        return {"status": state.status, "logs": state.last_round_logs}

    logs: list[str] = []
    round_num = state.round_no

    # Start-of-round buff rollover
    if state.next_round_sun_atk_pct > 0:
        state.team_atk_buff_pct = max(state.team_atk_buff_pct, state.next_round_sun_atk_pct)
        state.team_atk_buff_rounds = max(state.team_atk_buff_rounds, 1)
        state.next_round_sun_atk_pct = 0

    astral_gate_open = any(
        p.alive and p.pathway_id == "door" and p.has_p(0) for p in state.players
    ) and (round_num % 4 == 0)
    if astral_gate_open:
        for p in state.active_players():
            p.consecutive_dodges = 0
        logs.append("[Vạn Môn Chi Chủ] mở Cổng Tinh Giới: xóa Mỏi Né & +25% Xuyên giáp!")

    # Determine each living player's stance & AFK status
    stances: dict[int, str] = {}
    is_auto_def: dict[int, bool] = {}
    was_stunned: dict[int, bool] = {}

    for p in state.players:
        p.shield = 0  # Shields last 1 round
        if not p.alive:
            continue
        raw_act = submitted_actions.get(p.user_id)
        if raw_act in VALID_ACTIONS:
            p.afk_streak = 0
            stances[p.user_id] = raw_act
            is_auto_def[p.user_id] = False
        else:
            p.afk_streak += 1
            if p.afk_streak >= 3:
                p.coma = True
                logs.append(f"{p.name} AFK 3 vòng -> rơi vào Hôn Mê Linh Thể (Boss giảm 15% DMG).")
                continue
            stances[p.user_id] = "def"
            is_auto_def[p.user_id] = True
            logs.append(f"{p.name} quá hạn chọn -> Phản xạ tự vệ (AFK {p.afk_streak}/3).")

        if p.stunned and stances.get(p.user_id) != "def":
            was_stunned[p.user_id] = True
            p.stunned = False
        else:
            was_stunned[p.user_id] = False
            if stances.get(p.user_id) == "def":
                p.stunned = False

    living = state.active_players()
    if not living:
        state.status = "lost"
        state.last_round_logs = logs or ["Toàn đội đã ngã xuống hoặc rơi vào Hôn Mê Linh Thể."]
        return {"status": state.status, "logs": state.last_round_logs}

    # Team coordination check (Thống Trị VN Seq 5)
    chosen_set = {stances[p.user_id] for p in living if p.user_id in stances}
    has_tt5 = any(p.pathway_id == "thong_tri_vn" and p.has_p(5) for p in living)
    coord_bonus_pct = 0
    if has_tt5:
        if len(living) == 1:
            coord_bonus_pct = 12
        elif len(chosen_set) >= 3 or (state.vulnerable_rounds > 0 and chosen_set == {"atk"}):
            coord_bonus_pct = 18

    # ==================================================================
    # BRACKET +2: Defense, Cover (Che Chắn), Team Shields & Healing
    # ==================================================================
    defenders: list[CombatPlayer] = []
    sun_aura_count = 0
    for p in living:
        if stances.get(p.user_id) != "def":
            continue
        p.consecutive_dodges = 0
        if is_auto_def.get(p.user_id):
            continue
        defenders.append(p)

        # Deferred damage forgiveness (Thống Trị VN Seq 7)
        if p.pathway_id == "thong_tri_vn" and p.has_p(7) and p.deferred_dmg_q:
            forgiven = p.deferred_dmg_q.pop()
            p.support_done += forgiven

        # Self heal on Def (4% default; 8% + 5% party for Sun Seq <= 7 with Unique Aura)
        if p.pathway_id == "sun":
            aura_mult = 1.0 if sun_aura_count == 0 else 0.30
            sun_aura_count += 1
            if p.has_p(7):
                self_h = _heal_player(p, int(round(p.max_hp * 0.08 * aura_mult)))
                p.support_done += self_h
                p.sun_halo += self_h
                for ally in living:
                    if ally.user_id != p.user_id:
                        ah = _heal_player(ally, int(round(ally.max_hp * 0.05 * aura_mult)))
                        p.support_done += ah
                        p.sun_halo += ah
            else:
                self_h = _heal_player(p, int(round(p.max_hp * 0.04)))
                p.support_done += self_h
            if p.has_p(9):
                state.next_round_sun_atk_pct = max(state.next_round_sun_atk_pct, int(round(12 * aura_mult)))
            if p.has_p(5):
                for ally in living:
                    sh = int(round(ally.max_hp * 0.10 * aura_mult))
                    ally.shield += sh
                    ally.stunned = False
                    was_stunned[ally.user_id] = False
                    p.support_done += sh
                    p.sun_halo += sh
        else:
            self_h = _heal_player(p, int(round(p.max_hp * 0.04)))
            p.support_done += self_h

        # Fool Seq 3: Historical Projection attacks while defending at 2 Trữ Lực
        if p.pathway_id == "fool" and p.has_p(3) and p.tru_luc >= 2 and state.boss_hp > 0:
            mit = compute_mitigation(0 if state.boss_def_zero_rounds > 0 else state.boss_def, state.k_s)
            proj_dmg = max(1, int(p.atk * 0.75 * (1.0 - mit)))
            dealt = _apply_damage_to_boss(state, proj_dmg)
            p.dmg_dealt += dealt
            logs.append(f"{p.name} gọi [Hình Chiếu Lịch Sử] đánh {dealt} DMG khi Phòng Thủ!")

        # Gain Trữ Lực (+2 if Boss 3 no_hide decree is active)
        gain_tl = 2 if state.decree == "no_hide" else 1
        p.tru_luc = min(2, p.tru_luc + gain_tl)

        # Error Seq 5: Steal intent buff on haunt/strips_buff
        if p.pathway_id == "error" and p.has_p(5) and (state.intent.key == "haunt_thorns" or state.intent.strips_buff):
            state.team_atk_buff_pct = max(state.team_atk_buff_pct, 15)
            state.team_atk_buff_rounds = max(state.team_atk_buff_rounds, 2)

        # Thống Trị VN Seq 3: Curfew every 3 rounds
        if p.pathway_id == "thong_tri_vn" and p.has_p(3) and p.curfew_cd == 0:
            state.boss_curfew_debuff = True
            p.curfew_cd = 3
        if p.pathway_id == "thong_tri_vn" and p.has_p(0):
            for ally in living:
                if ally.user_id != p.user_id:
                    ally.shared_charge_pct = 13

        if p.pathway_id == "com_chuot" and p.has_p(9):
            p.crumbs = min(4, p.crumbs + 1)

    # ==================================================================
    # BRACKET +1: Evasion Prep
    # ==================================================================
    for p in living:
        if stances.get(p.user_id) == "dodge":
            if was_stunned.get(p.user_id):
                logs.append(f"{p.name} đang bị Choáng nên hụt nhịp Né!")
            elif p.pathway_id == "com_chuot" and p.has_p(9):
                p.crumbs = min(4, p.crumbs + 1)

    # ==================================================================
    # BRACKET 0: Player Attacks -> Toughness/Seal Break -> Boss Action
    # ==================================================================
    attackers = [
        p for p in living
        if stances.get(p.user_id) == "atk" and not was_stunned.get(p.user_id)
    ]
    for p in living:
        if stances.get(p.user_id) == "atk" and was_stunned.get(p.user_id):
            p.consecutive_dodges = 0
            logs.append(f"{p.name} bị Choáng mất lượt Tấn Công!")

    attackers.sort(
        key=lambda p: (
            0 if (p.pathway_id == "phong_phap" and p.has_p(7)) else 1,
            p.true_seq,
            -p.dodge,
        )
    )

    boss_broken_this_round = False
    lightning_followups_left = 2

    def _damage_toughness_and_seals(actor: CombatPlayer, t_pts: int, seal_pts: int = 0) -> None:
        nonlocal boss_broken_this_round, lightning_followups_left
        if state.boss_hp <= 0 or boss_broken_this_round:
            return
        broke_now = False
        if state.intent.key == "charge" and state.intent.seals_left > 0 and seal_pts > 0:
            used_s = min(state.intent.seals_left, seal_pts)
            state.intent.seals_left -= used_s
            actor.toughness_broken += used_s * 2
            if state.intent.seals_left <= 0:
                broke_now = True
        if t_pts > 0 and state.temperance_lock == 0 and state.toughness > 0:
            used_t = min(state.toughness, t_pts)
            state.toughness -= used_t
            actor.toughness_broken += used_t
            if state.toughness <= 0:
                broke_now = True

        if broke_now:
            boss_broken_this_round = True
            was_climax_charge = state.boss_id == "void_arbiter" and state.phase == 3 and state.intent.key == "charge"
            was_charge = state.intent.key == "charge"
            ext = 0
            for ep in living:
                if ep.pathway_id == "error" and ep.has_p(0) and state.error_time_ext_used < 2:
                    state.error_time_ext_used += 1
                    ext = 1
                    break
            state.vulnerable_rounds = 2 + ext  # Current round + next round (+1 if Error Seq 0)
            state.temperance_lock = 2          # Refills end of round & immune on wakeup round
            if was_climax_charge:
                state.boss_def_zero_rounds = 2
            logs.append(f"PHÁ ĐỊNH LỰC! {state.boss_name} bị ngắt chiêu và rơi vào Suy Yếu (+40% DMG)!")

            for ally in living:
                if ally.pathway_id == "fool" and ally.has_p(7):
                    ally.figurines = min(2, ally.figurines + 1)
                if ally.pathway_id == "error" and ally.has_p(7):
                    ally.guaranteed_crit = True
                if ally.pathway_id == "thong_tri_vn" and ally.has_p(0) and was_charge:
                    for m in living:
                        ally.support_done += _heal_player(m, int(round(m.max_hp * 0.12)))
                        m.tru_luc = min(2, m.tru_luc + 1)
                if ally.pathway_id == "com_chuot" and ally.has_p(0) and state.poison_stacks > 0 and state.boss_hp > 0:
                    mit_p = compute_mitigation(0 if state.boss_def_zero_rounds > 0 else state.boss_def, state.k_s, pen=0.50)
                    burst = max(1, int(state.poison_source_atk * 0.18 * state.poison_stacks * 2 * (1.0 - mit_p)))
                    dealt_b = _apply_damage_to_boss(state, burst)
                    ally.dmg_dealt += dealt_b
                    logs.append(f"{ally.name} kích nổ [Cơm Chuột Lão Tổ] rút {dealt_b} DMG độc!")
                if ally.pathway_id == "phong_phap" and ally.has_p(0) and lightning_followups_left > 0 and state.boss_hp > 0:
                    lightning_followups_left -= 1
                    mit_l = compute_mitigation(0 if state.boss_def_zero_rounds > 0 else state.boss_def, state.k_s)
                    ldmg = max(1, int(ally.atk * 0.35 * (1.0 - mit_l)))
                    dealt_l = _apply_damage_to_boss(state, ldmg)
                    ally.dmg_dealt += dealt_l

    has_sun_god = any(p.pathway_id == "sun" and p.has_p(0) for p in living)

    for p in attackers:
        if state.boss_hp <= 0:
            break
        p.consecutive_dodges = 0

        # Effective ATK with buffs & low-HP berserk (Cơm Chuột Seq 5)
        atk_pct = state.team_atk_buff_pct + p.passive_bonus_pct + coord_bonus_pct
        if p.pathway_id == "com_chuot" and p.has_p(5):
            missing_tens = min(7, max(0, int(((p.max_hp - p.hp) * 10) // max(1, p.max_hp))))
            atk_pct += missing_tens * 4
        eff_atk = p.atk * (1.0 + atk_pct / 100.0)

        # Amplification M_amp (hard-capped at 2.50x)
        amp = 1.0
        charge_lvl = p.tru_luc
        had_charge = charge_lvl > 0
        if charge_lvl == 1:
            amp += 0.65
        elif charge_lvl >= 2:
            amp += 1.10
        p.tru_luc = 0
        if p.shared_charge_pct > 0:
            amp += p.shared_charge_pct / 100.0
            p.shared_charge_pct = 0
        if state.vulnerable_rounds > 0:
            amp += 0.40
        if state.spirit_threads > 0:
            amp += 0.08 * state.spirit_threads
        if has_sun_god:
            amp += 0.15
        if p.pathway_id == "com_chuot" and p.crumbs > 0:
            eat = p.crumbs
            p.crumbs = 0
            _heal_player(p, int(round(p.max_hp * 0.03 * eat)))
            amp += 0.12 * eat
        if state.decree == "no_force":
            amp *= 0.60
        amp = min(2.50, max(0.30, amp))

        # Crit calculation
        crit_chance = 0.15 + p.dodge * 0.0015 + (0.06 * p.dice_stacks if p.pathway_id == "phong_phap" else 0.0)
        is_crit = p.guaranteed_crit or (r.random() < min(0.95, crit_chance))
        p.guaranteed_crit = False
        crit_mult = (1.75 if (p.pathway_id == "phong_phap" and p.has_p(3)) else 1.50) if is_crit else 1.0

        pen = 0.25 if astral_gate_open else 0.0
        eff_boss_def = 0 if state.boss_def_zero_rounds > 0 else max(0, state.boss_def - p.stolen_def)
        mit = compute_mitigation(eff_boss_def, state.k_s, pen=pen)

        main_dmg = max(1, int(eff_atk * crit_mult * (1.0 - mit) * amp))
        total_hit = _apply_damage_to_boss(state, main_dmg)
        t_break = 4 if had_charge else 2
        seal_break = 2 + min(2, charge_lvl)

        # Offensive pathway passives
        if p.pathway_id == "phong_phap" and p.has_p(9):
            if p.has_p(5) and p.dice_stacks >= 3 and state.boss_hp > 0:
                p.dice_stacks = 0
                mit_b = compute_mitigation(eff_boss_def, state.k_s, pen=max(pen, 0.40))
                bolt = _apply_damage_to_boss(state, max(1, int(eff_atk * 0.55 * (1.0 - mit_b) * amp)))
                total_hit += bolt
                t_break += 1
            else:
                p.dice_stacks = min(3, p.dice_stacks + 1)
            if is_crit and p.has_p(3) and state.boss_hp > 0:
                arc = _apply_damage_to_boss(state, max(1, int(eff_atk * 0.20)))
                total_hit += arc

        if p.pathway_id == "door" and p.has_p(7) and p.door_marks > 0 and state.boss_hp > 0:
            p.door_marks = 0
            extra = _apply_damage_to_boss(state, max(1, int(eff_atk * 0.45 * (1.0 - mit))))
            total_hit += extra

        if p.pathway_id == "sun" and p.has_p(3) and p.sun_halo > 0 and state.boss_hp > 0:
            true_bonus = min(int(round(p.atk * 0.55)), max(1, p.sun_halo // 2))
            p.sun_halo = 0
            total_hit += _apply_damage_to_boss(state, true_bonus)
            t_break += 1

        if p.pathway_id == "error" and is_crit:
            if p.has_p(9):
                steal = int(round(state.boss_def * 0.06))
                p.stolen_def = min(int(round(state.boss_def * 0.18)), p.stolen_def + steal)
                p.stolen_def_rounds = 2
            if p.has_p(3):
                leech = min(int(round(p.max_hp * 0.12)), int(round(total_hit * 0.20)))
                rem = leech - _heal_player(p, leech)
                if rem > 0:
                    low_ally = min(living, key=lambda a: a.hp / max(1, a.max_hp))
                    p.support_done += _heal_player(low_ally, rem)

        if p.pathway_id == "com_chuot" and p.has_p(7):
            cap_p = 6 if p.has_p(0) else 4
            state.poison_stacks = min(cap_p, state.poison_stacks + 1)
            state.poison_rounds = 2
            state.poison_source_atk = max(state.poison_source_atk, int(eff_atk))

        if is_crit:
            for ally in living:
                if ally.user_id != p.user_id and ally.pathway_id == "door" and ally.has_p(7):
                    ally.door_marks = min(2, ally.door_marks + 1)

        p.dmg_dealt += total_hit
        crit_tag = " (Chí mạng!)" if is_crit else ""
        logs.append(f"{p.name} [Tấn Công]{crit_tag} gây {total_hit} DMG.")

        # Mirror Parasite Thorns reflection if attacking into [ÁM ẢNH: GƯƠNG GAI]
        if state.intent.key == "haunt_thorns" and not boss_broken_this_round and state.boss_hp > 0:
            thorns = max(1, int(round(total_hit * 0.60)))
            _apply_hit_to_player(state, p, thorns, logs=logs)
            logs.append(f"[Gương Gai] dội ngược {thorns} DMG vào {p.name}!")

        _damage_toughness_and_seals(p, t_break, seal_break)

    if state.boss_hp <= 0:
        state.status = "won"
        logs.append(f"{state.boss_name} đã bị thanh tẩy hoàn toàn!")
        state.last_round_logs = logs
        return {"status": state.status, "logs": logs}

    # Boss Action (if not broken this round)
    dodged_players: list[CombatPlayer] = []
    was_pierce_intent = state.intent.key in ("pierce", "pierce_lock")

    if not boss_broken_this_round:
        intent = state.intent
        if intent.key == "charge":
            logs.append(f"{state.boss_name} hoàn tất [TỤ LỰC] (còn {intent.seals_left} Ấn) — đại chiêu sắp giáng xuống!")
        else:
            coma_count = sum(1 for p in state.players if p.coma)
            coma_mult = max(0.70, 1.0 - 0.15 * coma_count)
            thread_red = 0.05 * state.spirit_threads
            curfew_mult = 0.80 if state.boss_curfew_debuff else 1.0
            state.boss_curfew_debuff = False
            eff_boss_atk = (
                state.boss_atk
                * (1.0 + state.boss_enrage_bonus_pct / 100.0)
                * (1.0 - thread_red)
                * curfew_mult
                * coma_mult
            )
            eff_boss_acc = state.boss_acc + intent.acc_delta

            def _resolve_incoming_on_target(target: CombatPlayer, mult: float, *, single: bool, hits: int = 1) -> None:
                if not target.alive:
                    return
                stance = stances.get(target.user_id, "def")
                p_def = target.defense + target.stolen_def + (int(target.defense * 0.12) if (len(living) == 1 and has_tt5) else 0)
                mit = compute_mitigation(p_def, state.k_s, pen=intent.pen)

                # Active Dodge check
                if stance == "dodge" and not was_stunned.get(target.user_id) and intent.key != "cataclysm":
                    fatigue = 0.0 if astral_gate_open else (0.12 if (target.pathway_id == "door" and target.has_p(9)) else 0.25)
                    bonus_d = 0.08 if (was_pierce_intent and target.pathway_id == "fool" and target.has_p(9)) else 0.0
                    if target.pathway_id == "com_chuot" and target.has_p(5):
                        missing_tens = min(7, max(0, int(((target.max_hp - target.hp) * 10) // max(1, target.max_hp))))
                        bonus_d += (missing_tens * 3) / 100.0
                    cap_d = 0.20 if state.decree == "no_hide" else 0.85
                    p_dod = compute_dodge_chance(
                        target.dodge,
                        eff_boss_acc,
                        target.consecutive_dodges,
                        fatigue_step=fatigue,
                        bonus_pct=bonus_d,
                        max_cap=cap_d,
                    )
                    target.consecutive_dodges += 1
                    dodged_all = all(r.random() < p_dod for _ in range(max(1, hits)))
                    if not dodged_all and target.pathway_id == "fool" and target.figurines > 0:
                        target.figurines -= 1
                        dodged_all = True
                        logs.append(f"{target.name} đốt [Hình Nhân Giấy] hóa giải đòn đánh!")
                    if dodged_all:
                        dodged_players.append(target)
                        for ep in living:
                            if ep.pathway_id == "error" and ep.has_p(7):
                                ep.guaranteed_crit = True
                        return
                    # Failed dodge penalty (1.15x, or 0.75x on Fool Seq 9's first miss)
                    if target.pathway_id == "fool" and target.has_p(9) and not target.first_miss_used:
                        target.first_miss_used = True
                        m_stance = 0.75
                    else:
                        m_stance = 1.15
                elif stance == "def":
                    if is_auto_def.get(target.user_id):
                        m_stance = 0.70
                    elif was_pierce_intent:
                        m_stance = 0.72
                    elif intent.key == "cataclysm":
                        m_stance = 0.65
                    else:
                        m_stance = 0.40
                else:
                    # Attack stance: check passive Glancing (<= 15%)
                    glance_p = min(0.15, target.dodge * 0.003)
                    m_stance = 0.75 if (r.random() < glance_p) else 1.0

                total_raw = 0
                for _ in range(max(1, hits)):
                    hit_dmg = max(1, int(eff_boss_atk * mult * m_stance * (1.0 - mit)))
                    total_raw += hit_dmg
                    if intent.key == "sweep" and stance != "def" and m_stance > 0.75:
                        if r.random() < 0.35:
                            target.stunned = True

                if intent.strips_buff and stance != "def" and target.tru_luc > 0:
                    target.tru_luc = max(0, target.tru_luc - 1)
                if intent.key == "cataclysm" and target.tru_luc > 0:
                    target.tru_luc = max(0, target.tru_luc - 1)

                # Co-op Cover (Che Chắn) from a defending teammate on single-target hits
                cover_guard = next((d for d in defenders if d.user_id != target.user_id and d.alive), None)
                if single and cover_guard is not None:
                    ratio = 0.35 if (cover_guard.pathway_id == "thong_tri_vn" and cover_guard.has_p(9)) else 0.25
                    redirected = int(round(total_raw * ratio))
                    total_raw = max(1, total_raw - redirected)
                    guard_taken = int(round(redirected * 0.80)) if (cover_guard.pathway_id == "thong_tri_vn" and cover_guard.has_p(9)) else redirected
                    _apply_hit_to_player(state, cover_guard, guard_taken, logs=logs)
                    cover_guard.support_done += redirected

                _apply_hit_to_player(
                    state,
                    target,
                    total_raw,
                    is_single_target=single,
                    is_cataclysm=(intent.key == "cataclysm"),
                    logs=logs,
                )

            currently_alive = state.active_players()
            if intent.key in ("sweep", "cataclysm", "haunt_thorns"):
                for t in list(currently_alive):
                    _resolve_incoming_on_target(t, intent.mult, single=False, hits=intent.hits)
                if intent.key == "cataclysm":
                    state.boss_enrage_bonus_pct += 15
                    for ally in state.active_players():
                        if ally.pathway_id == "thong_tri_vn" and ally.has_p(0):
                            for m in state.active_players():
                                ally.support_done += _heal_player(m, int(round(m.max_hp * 0.12)))
                                m.tru_luc = min(2, m.tru_luc + 1)
                            break
                logs.append(f"{state.boss_name} tung {intent.tag} {intent.name}!")
            else:
                # Single-target + Party Splash (Dư Chấn)
                primary = None
                if intent.target_uid is not None:
                    primary = next((p for p in currently_alive if p.user_id == intent.target_uid), None)
                if primary is None and currently_alive:
                    # Prefer defending tank if any, otherwise random living target
                    primary = defenders[0] if (defenders and defenders[0].alive and r.random() < 0.55) else r.choice(currently_alive)
                if primary is not None:
                    _resolve_incoming_on_target(primary, intent.mult, single=True, hits=1)
                    others = [p for p in state.active_players() if p.user_id != primary.user_id]
                    splash_ratio = SPLASH_RATIO_BY_PARTY.get(min(3, len(currently_alive)), 0.0)
                    if others and splash_ratio > 0:
                        splash_target = r.choice(others)
                        _resolve_incoming_on_target(splash_target, intent.mult * splash_ratio, single=False, hits=1)
                    logs.append(f"{state.boss_name} tung {intent.tag} {intent.name} nhắm vào {primary.name}!")

    # ==================================================================
    # BRACKET -1: Riposte (Phản Kích Sơ Hở), DoT & Next Round Setup
    # ==================================================================
    for p in dodged_players:
        if not p.alive or state.boss_hp <= 0:
            continue
        mit = compute_mitigation(0 if state.boss_def_zero_rounds > 0 else state.boss_def, state.k_s)
        rip_mult = 1.25 if was_pierce_intent else 0.80
        if state.decree == "no_force":
            rip_mult *= 2.0
        if p.pathway_id == "door" and p.has_p(3):
            rip_dmg = max(1, int(p.atk * 0.60 * (2.0 if state.decree == "no_force" else 1.0) * (1.0 - mit))) * 2
            t_pts = 3
        else:
            rip_dmg = max(1, int(p.atk * rip_mult * (1.0 - mit)))
            t_pts = 2

        dealt = _apply_damage_to_boss(state, rip_dmg)
        p.dmg_dealt += dealt
        logs.append(f"{p.name} [Né Tránh] thành công -> Phản kích {dealt} DMG!")

        if p.pathway_id == "fool" and p.has_p(5):
            state.spirit_threads = min(3, state.spirit_threads + 1)
        if p.pathway_id == "door" and p.has_p(5):
            low_ally = min(state.active_players(), key=lambda a: a.hp / max(1, a.max_hp))
            sh = int(round(low_ally.max_hp * 0.12))
            low_ally.shield += sh
            p.support_done += sh
        if p.pathway_id == "phong_phap" and p.has_p(7):
            p.tru_luc = min(2, p.tru_luc + 1)
        if p.pathway_id == "com_chuot" and p.has_p(7):
            cap_p = 6 if p.has_p(0) else 4
            state.poison_stacks = min(cap_p, state.poison_stacks + 1)
            state.poison_rounds = 2
            state.poison_source_atk = max(state.poison_source_atk, p.atk)
        for ally in state.active_players():
            if ally.user_id != p.user_id and ally.pathway_id == "door" and ally.has_p(7):
                ally.door_marks = min(2, ally.door_marks + 1)
            if ally.pathway_id == "phong_phap" and ally.has_p(0) and lightning_followups_left > 0 and state.boss_hp > 0:
                lightning_followups_left -= 1
                ld = _apply_damage_to_boss(state, max(1, int(ally.atk * 0.35 * (1.0 - mit))))
                ally.dmg_dealt += ld

        _damage_toughness_and_seals(p, t_pts, 1)

    # End-of-round Poison tick on Boss
    if state.boss_hp > 0 and state.poison_stacks > 0 and state.poison_rounds > 0:
        mit_p = compute_mitigation(0 if state.boss_def_zero_rounds > 0 else state.boss_def, state.k_s, pen=0.50)
        pdmg = max(1, int(state.poison_source_atk * 0.18 * state.poison_stacks * (1.0 - mit_p)))
        dealt_p = _apply_damage_to_boss(state, pdmg)
        rat_owner = next((p for p in state.players if p.pathway_id == "com_chuot"), None)
        if rat_owner:
            rat_owner.dmg_dealt += dealt_p
        state.poison_rounds -= 1
        if state.poison_rounds <= 0:
            state.poison_stacks = 0

    if state.boss_hp <= 0:
        state.status = "won"
        logs.append(f"{state.boss_name} đã bị hạ gục!")
        state.last_round_logs = logs
        return {"status": state.status, "logs": logs}

    # End-of-round player maintenance & deferred damage installment
    for p in state.players:
        if p.alive and p.deferred_dmg_q:
            tick_d = p.deferred_dmg_q.pop(0)
            _apply_hit_to_player(state, p, tick_d, logs=logs)
        if p.stolen_def_rounds > 0:
            p.stolen_def_rounds -= 1
            if p.stolen_def_rounds <= 0:
                p.stolen_def = 0
        if p.curfew_cd > 0:
            p.curfew_cd -= 1
        if p.soul_trauma_rounds > 0:
            p.soul_trauma_rounds -= 1
        if len(state.players) == 1 and p.alive and p.pathway_id == "door" and p.has_p(7) and (round_num % 2 == 0):
            p.door_marks = min(2, p.door_marks + 1)

    if not state.active_players():
        state.status = "lost"
        logs.append("Toàn bộ tổ đội đã gục ngã.")
        state.last_round_logs = logs
        return {"status": state.status, "logs": logs}

    # Decrement Boss round timers
    if state.vulnerable_rounds > 0:
        state.vulnerable_rounds -= 1
    if state.temperance_lock > 0:
        if state.toughness <= 0:
            state.toughness = state.max_toughness
        state.temperance_lock -= 1
    if state.boss_def_zero_rounds > 0:
        state.boss_def_zero_rounds -= 1
    if state.team_atk_buff_rounds > 0:
        state.team_atk_buff_rounds -= 1
        if state.team_atk_buff_rounds <= 0:
            state.team_atk_buff_pct = 0

    # Advance round & check Hard Round Cap (18 rounds)
    state.round_no += 1
    if state.round_no > state.max_rounds:
        state.status = "lost"
        logs.append(f"Quá giới hạn {state.max_rounds} vòng — Không gian linh tính sụp đổ, tổ đội bị trục xuất!")
        state.last_round_logs = logs
        return {"status": state.status, "logs": logs}

    if state.round_no >= state.enrage_start_round:
        state.boss_enrage_bonus_pct += 25
        logs.append(f"Không gian sụp đổ (Vòng {state.round_no}): Boss tăng +25% ATK!")

    # Queue next Boss Intent (if previous charge wasn't broken, unleash Cataclysm!)
    if not boss_broken_this_round and state.intent.key == "charge" and state.intent.seals_left > 0:
        cat_mult = 2.40 if state.boss_id == "nightwatcher" else 2.50
        state.intent = BossIntent(
            key="cataclysm",
            tag="[THẢM HỌA]",
            name="Đại Chiêu Bùng Nổ",
            description=f"Không kịp phá Ấn! Boss xả đại chiêu {cat_mult:.2f}x ATK xuyên 50% DEF toàn đội!",
            mult=cat_mult,
            pen=0.50,
        )
    else:
        state.intent = build_boss_intent(state)

    state.last_round_logs = logs
    return {"status": state.status, "logs": logs}
