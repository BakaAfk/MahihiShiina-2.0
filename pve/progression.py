"""Tính toán Cấp từ Tu Vi, trần cấp theo Cảnh Giới, Linh Lực hồi theo thời gian và công thức thưởng cơ bản."""

from __future__ import annotations

from dataclasses import dataclass

from pve.data import get_game_data


@dataclass(frozen=True)
class LevelProgress:
    level: int
    uncapped_level: int
    realm_cap: int
    is_realm_capped: bool
    current_exp: int
    level_floor_exp: int
    next_level_exp: int
    progress_pct: float


def exp_to_next(level: int) -> int:
    """Tu Vi cần để lên từ Cấp `level` -> `level + 1`: `10*L^2 + 80*L`."""
    gd = get_game_data()
    f = gd.economy["formulas"]["exp_to_next"]
    lv = max(1, int(level))
    return int(f["quad"]) * lv * lv + int(f["lin"]) * lv


def total_exp_for_level(target_level: int) -> int:
    """Tổng Tu Vi tích lũy tối thiểu để đạt `target_level` (Cấp 1 = 0)."""
    lv = max(1, int(target_level))
    total = 0
    for step in range(1, lv):
        total += exp_to_next(step)
    return total


def realm_level_cap(realm_idx: int) -> int:
    """Trả về trần Cấp chiến đấu tương ứng với Cảnh Giới `realm_idx` (0..7)."""
    caps: list[int] = get_game_data().economy["realm_level_caps"]
    idx = max(0, min(len(caps) - 1, int(realm_idx)))
    return int(caps[idx])


def compute_level_progress(total_exp: int, realm_idx: int = 7) -> LevelProgress:
    """Tính Cấp hiện tại từ tổng Tu Vi có áp dụng trần Cảnh Giới (tối đa Cấp 50)."""
    gd = get_game_data()
    max_lv = int(gd.economy["max_level"])
    exp_val = max(0, int(total_exp))

    uncapped = 1
    acc = 0
    while uncapped < max_lv:
        need = exp_to_next(uncapped)
        if exp_val < acc + need:
            break
        acc += need
        uncapped += 1

    cap = min(max_lv, realm_level_cap(realm_idx))
    eff_lv = min(uncapped, cap)
    is_capped = uncapped > cap or (
        eff_lv == cap and cap < max_lv and exp_val >= total_exp_for_level(cap + 1)
    )

    floor_exp = total_exp_for_level(eff_lv)
    if eff_lv >= max_lv:
        return LevelProgress(
            level=max_lv,
            uncapped_level=uncapped,
            realm_cap=cap,
            is_realm_capped=False,
            current_exp=exp_val,
            level_floor_exp=floor_exp,
            next_level_exp=floor_exp,
            progress_pct=100.0,
        )

    need_cur = exp_to_next(eff_lv)
    gained_in_lv = max(0, exp_val - floor_exp)
    pct = min(100.0, (gained_in_lv / need_cur) * 100.0) if need_cur > 0 else 100.0
    if eff_lv == cap and exp_val >= floor_exp + need_cur:
        is_capped = True
        pct = 100.0

    return LevelProgress(
        level=eff_lv,
        uncapped_level=uncapped,
        realm_cap=cap,
        is_realm_capped=is_capped,
        current_exp=exp_val,
        level_floor_exp=floor_exp,
        next_level_exp=floor_exp + need_cur,
        progress_pct=round(pct, 1),
    )


def compute_level_from_exp(total_exp: int, realm_idx: int = 7) -> int:
    """Hàm rút gọn trả về Cấp hiệu lực của nhân vật."""
    return compute_level_progress(total_exp, realm_idx).level


def compute_stamina(
    saved_stamina: int,
    saved_ts: int,
    now_ts: int,
    *,
    stamina_max: int = 120,
    regen_sec: int = 180,
) -> tuple[int, int, int]:
    """Tính lười (lazy evaluation) Linh Lực hồi theo thời gian.

    Trả về `(current_stamina, new_stamina_ts, seconds_until_full)`.
    - Nếu `saved_stamina >= stamina_max` (ví dụ vừa ăn Hồi Linh Đan vượt trần),
      giữ nguyên số dư và đặt mốc `new_stamina_ts = now_ts`.
    - Ngược lại cộng `elapsed // regen_sec` điểm (không vượt `stamina_max`),
      và chỉ tiến `stamina_ts` đúng số chu kỳ đã cộng để không mất phần giây lẻ.
    """
    max_s = max(1, int(stamina_max))
    step = max(1, int(regen_sec))
    cur = max(0, int(saved_stamina))
    now = int(now_ts)
    ts = int(saved_ts) if saved_ts > 0 else now

    if cur >= max_s:
        return cur, now, 0

    elapsed = max(0, now - ts)
    recovered = elapsed // step
    if recovered > 0:
        cur = min(max_s, cur + recovered)
        ts = now if cur >= max_s else ts + recovered * step

    if cur >= max_s:
        return cur, now, 0

    rem_in_tick = step - max(0, now - ts)
    missing_after_tick = max(0, max_s - cur - 1)
    sec_to_full = max(0, rem_in_tick + missing_after_tick * step)
    return cur, ts, sec_to_full


def sc_hunt_base(level: int) -> float:
    """Giá trị thực chưa làm tròn `22 + 2.0*L` (dùng trong thưởng PvE & chi phí Lò Rèn)."""
    f = get_game_data().economy["formulas"]["sc_hunt"]
    lv = max(1, int(level))
    return float(f["const"]) + float(f["per_lv"]) * lv


def tuvi_hunt_base(level: int) -> float:
    """Giá trị thực chưa làm tròn `8 + 3.2*L`."""
    f = get_game_data().economy["formulas"]["tuvi_hunt"]
    lv = max(1, int(level))
    return float(f["const"]) + float(f["per_lv"]) * lv


def floor_to_zone(floor: int) -> int:
    """Chuyển tầng (1..50) sang khu vực (1..5)."""
    f = max(1, min(50, int(floor)))
    return ((f - 1) // 10) + 1
