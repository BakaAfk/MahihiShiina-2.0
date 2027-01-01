"""Logic Hung Thú Giáng Thế (World Boss theo server): xoay vòng, tính HP co giãn, phase và chia thưởng."""

from __future__ import annotations

import functools
import math
import random
import statistics
from dataclasses import dataclass
from typing import Any

from pve.combat.builders import build_raid_battle
from pve.combat.engine import run_auto_battle
from pve.data import get_game_data
from pve.progression import sc_hunt_base
from pve.stats import build_expected_player_stats


@dataclass(frozen=True)
class RaidParticipantReward:
    user_id: str
    rank: int
    damage: int
    share_pct: float
    eligible: bool
    ineligible_reason: str | None
    chests: list[str]
    cong_hien: int
    is_last_hit: bool
    granted_title_id: str | None


def pick_raid_boss_for_weekday(weekday: int, rng: random.Random) -> tuple[str, float]:
    """Chọn Hung Thú theo thứ trong tuần (0=Thứ 2 .. 6=Chủ Nhật, giờ VN).

    Trả về `(boss_id, reward_mult)`. Chủ Nhật chọn ngẫu nhiên 1 trong 3 và thưởng ×1.5.
    """
    gd = get_game_data()
    rcfg = gd.raids_cfg
    rot = rcfg["weekday_rotation"]
    w_key = str(int(weekday) % 7)
    if w_key in rot:
        return str(rot[w_key]), 1.0
    boss_id = rng.choice(list(gd.raid_bosses.keys()))
    return boss_id, float(rcfg.get("sunday_reward_mult", 1.5))


def compute_median_raid_level(active_levels: list[int]) -> int:
    """Trung vị Cấp của nhân vật PvE hoạt động 7 ngày gần nhất có Cấp >= 10 (tối thiểu 10)."""
    min_lv = int(get_game_data().raids_cfg["min_level"])
    eligible = [int(lv) for lv in active_levels if int(lv) >= min_lv]
    if not eligible:
        return min_lv
    return max(min_lv, min(50, round(float(statistics.median(eligible)))))


@functools.lru_cache(maxsize=64)
def expected_raid_single_ticket_damage(level: int) -> int:
    """Mô phỏng 1 lượt đánh Hung Thú tiêu chuẩn với trang bị kỳ vọng ở Cấp `level` (seed cố định, có cache)."""
    lv = max(10, min(50, int(level)))
    rng = random.Random(202600 + lv)
    sample_builds = [
        ("kiem_tu", "truong_kiem", "duong_kiem_ho_lo"),
        ("vo_phu", "quyen_sao", "duong_kiem_ho_lo"),
        ("binh_gia", "truong_thuong", None),
        ("mac_gia", "co_quan_no", "khoi_loi_ti"),
    ]
    total = 0
    for sch, wid, oid in sample_builds:
        p_stats = build_expected_player_stats(lv, sch, wid, oid)
        b_state = build_raid_battle(p_stats, "bac_minh_con", lv, 10_000_000, 10_000_000)
        run_auto_battle(b_state, rng)
        total += max(1, b_state.total_damage_dealt)
    return max(100, round(total / len(sample_builds)))


def compute_initial_raid_hp(
    active_count: int, raid_level: int, guild_hp_mult: float = 1.0
) -> int:
    """Sinh Lực khởi đầu = `max(1, N_active) * expected_damage(L) * 3 * 0.6 * hp_mult` (SPEC §8)."""
    gd = get_game_data()
    rcfg = gd.raids_cfg
    bounds = rcfg["hp_mult_bounds"]
    clamped_mult = max(float(bounds[0]), min(float(bounds[1]), float(guild_hp_mult)))
    n_act = max(1, int(active_count))
    exp_dmg = expected_raid_single_ticket_damage(raid_level)
    factor = float(rcfg["hp_expected_tickets_factor"])  # 3 * 0.6 = 1.8
    return max(500, round(n_act * exp_dmg * factor * clamped_mult))


def compute_next_guild_hp_mult(
    current_mult: float,
    *,
    killed: bool,
    elapsed_hours: float = 22.0,
) -> float:
    """Cập nhật hệ số co giãn HP cho ngày hôm sau: hạ < 8h ×1.2, 8–22h ×1.05, thất bại ×0.85, kẹp [0.5, 3.0]."""
    rcfg = get_game_data().raids_cfg
    bounds = rcfg["hp_mult_bounds"]
    cur = float(current_mult) if current_mult > 0 else 1.0
    if not killed:
        nxt = cur * float(rcfg["hp_mult_on_fail"])
    elif float(elapsed_hours) < float(rcfg["hp_mult_fast_kill_hours"]):
        nxt = cur * float(rcfg["hp_mult_on_fast_kill"])
    else:
        nxt = cur * float(rcfg["hp_mult_on_normal_kill"])
    return round(max(float(bounds[0]), min(float(bounds[1]), nxt)), 4)


def get_raid_phase_info(boss_id: str, current_hp: int, max_hp: int) -> dict[str, Any]:
    """Xác định Phase hiện tại của Hung Thú dựa trên % Sinh Lực còn lại."""
    bcfg = get_game_data().raid_bosses[boss_id]
    ratio = max(0.0, min(1.0, float(current_hp) / max(1.0, float(max_hp))))
    for ph in bcfg["phases"]:
        if ratio >= float(ph["hp_min_pct"]):
            return dict(ph)
    return dict(bcfg["phases"][-1])


def raid_extra_ticket_price(tickets_bought_so_far: int, player_level: int) -> int:
    """Giá mua thêm vé Hung Thú (tối đa 2 vé mua thêm: `10x` rồi `25x` SC-săn)."""
    mults: list[float] = get_game_data().raids_cfg["extra_ticket_sc_mults"]
    idx = int(tickets_bought_so_far)
    if idx < 0 or idx >= len(mults):
        raise ValueError(f"Mỗi kỳ Hung Thú chỉ được mua thêm tối đa {len(mults)} vé.")
    return max(1, round(sc_hunt_base(player_level) * float(mults[idx])))


def compute_raid_settlement_rewards(
    participants: list[dict[str, Any]],
    *,
    killed: bool,
    killer_id: str | None = None,
    reward_mult: float = 1.0,
    min_account_age_days: int = 14,
) -> list[RaidParticipantReward]:
    """Tính bảng xếp hạng và phần thưởng tổng kết Hung Thú theo GDD §6.4 & SPEC §8.

    Mỗi phần tử trong `participants` có dạng:
    `{"user_id": str, "damage": int, "level": int, "realm_idx": int, "account_age_days": float | None}`
    """
    gd = get_game_data()
    rw_cfg = gd.raids_cfg["rewards"]
    min_realm = int(rw_cfg["min_realm_idx"])
    min_lv = int(rw_cfg["min_level"])
    min_for_thien_dao = int(rw_cfg["min_participants_for_thien_dao"])
    downgrade_map: dict[str, str | None] = rw_cfg["chest_downgrade_map"]

    active = [p for p in participants if int(p.get("damage", 0)) > 0]
    active.sort(key=lambda x: int(x["damage"]), reverse=True)

    def exclusion(entry: dict[str, Any]) -> str | None:
        lv = int(entry.get("level", 1))
        realm_idx = int(entry.get("realm_idx", 0))
        acc_age = entry.get("account_age_days")

        ineligible_reason: str | None = None
        if realm_idx < min_realm:
            ineligible_reason = "Chưa đạt Cảnh Giới Luyện Khí"
        elif lv < min_lv:
            ineligible_reason = f"Chưa đạt Cấp {min_lv}"
        elif acc_age is not None and float(acc_age) < float(min_account_age_days):
            ineligible_reason = (
                f"Tài khoản Discord chưa đủ {min_account_age_days} ngày tuổi"
            )

        return ineligible_reason

    classified = [(entry, exclusion(entry)) for entry in active]
    eligible = [entry for entry, reason in classified if reason is None]
    total_participants = len(eligible)
    total_damage = max(1, sum(int(x["damage"]) for x in eligible))
    results: list[RaidParticipantReward] = []
    rank = 0
    for entry, ineligible_reason in classified:
        uid = str(entry["user_id"])
        dmg = int(entry["damage"])
        if ineligible_reason is not None:
            results.append(
                RaidParticipantReward(
                    user_id=uid,
                    rank=0,
                    damage=dmg,
                    share_pct=0.0,
                    eligible=False,
                    ineligible_reason=ineligible_reason,
                    chests=[],
                    cong_hien=0,
                    is_last_hit=False,
                    granted_title_id=None,
                )
            )
            continue

        # Xác định bậc hạng theo rank cố định (1, 2-3) rồi đến % top (10%, 50%, còn lại)
        rank += 1
        share = dmg / total_damage
        pct_pos = rank / total_participants
        selected_tier = rw_cfg["tiers"][-1]
        for tier in rw_cfg["tiers"]:
            if "rank_max" in tier and rank <= int(tier["rank_max"]):
                selected_tier = tier
                break
            if "pct_max" in tier and rank > 3 and pct_pos <= float(tier["pct_max"]):
                selected_tier = tier
                break

        if selected_tier["id"] == "top1" and total_participants < min_for_thien_dao:
            chests = list(selected_tier.get("fallback_chests") or ["kim", "kim"])
        else:
            chests = list(selected_tier["chests"])

        base_ch = int(selected_tier["cong_hien"])
        share_ch = min(int(rw_cfg["max_share_cong_hien"]), math.floor(100.0 * share))
        cong_hien = base_ch + share_ch

        is_last = bool(killed and killer_id and str(killer_id) == uid)
        title_id: str | None = None

        if not killed:
            # Thất bại: mọi rương tụt 1 bậc, Cống Hiến ×0.5
            downgraded: list[str] = []
            for c in chests:
                mapped = downgrade_map.get(c)
                if mapped:
                    downgraded.append(mapped)
            chests = downgraded
            cong_hien = max(1, round(cong_hien * float(rw_cfg["fail_cong_hien_mult"])))
        elif is_last:
            lh = rw_cfg["last_hit"]
            chests.append(str(lh["extra_chest"]))
            title_id = str(lh["title_id"])

        cong_hien = max(1, round(cong_hien * float(reward_mult)))
        results.append(
            RaidParticipantReward(
                user_id=uid,
                rank=rank,
                damage=dmg,
                share_pct=round(share * 100.0, 2),
                eligible=True,
                ineligible_reason=None,
                chests=chests,
                cong_hien=cong_hien,
                is_last_hit=is_last,
                granted_title_id=title_id,
            )
        )

    return sorted(results, key=lambda reward: not reward.eligible)
