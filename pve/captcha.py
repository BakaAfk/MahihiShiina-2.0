"""Tâm Ma Khảo Nghiệm (chống macro / auto): phát hiện bất thường, sinh câu hỏi binh khí và tính thời gian Tẩu Hỏa Nhập Ma."""

from __future__ import annotations

from dataclasses import dataclass
import random
import statistics

from pve.data import get_game_data


@dataclass(frozen=True)
class CaptchaChallenge:
    prompt: str
    correct_id: str
    correct_label: str
    options: list[tuple[str, str]]  # [(weapon_id, label), ...]


def should_trigger_captcha(
    action_timestamps: list[float],
    now_ts: float,
    rng: random.Random,
    *,
    is_hunt: bool = False,
    actions_per_hour_limit: int = 60,
    random_one_in: int = 150,
    min_interval_samples: int = 20,
    interval_stdev_threshold: float = 0.30,
) -> tuple[bool, str | None]:
    """Kiểm tra 3 điều kiện kích hoạt Tâm Ma Khảo Nghiệm theo SPEC §9:

    1. Số hành động PvE trong 1 giờ qua > `actions_per_hour_limit`
    2. 20 khoảng cách thời gian liên tiếp có độ lệch chuẩn < `0.3s` (nghi vấn macro định thời)
    3. Ngẫu nhiên `1 / random_one_in` khi Săn Yêu (`random_one_in == 0` -> tắt ngẫu nhiên)
    """
    one_hour_ago = float(now_ts) - 3600.0
    recent = [float(t) for t in action_timestamps if float(t) >= one_hour_ago]
    if len(recent) > max(10, int(actions_per_hour_limit)):
        return True, "rate_limit_hour"

    if len(action_timestamps) >= min_interval_samples + 1:
        tail = [float(t) for t in action_timestamps[-(min_interval_samples + 1) :]]
        intervals = [max(0.0, tail[i + 1] - tail[i]) for i in range(len(tail) - 1)]
        # Chỉ xét khi chuỗi lệnh xảy ra liên tục (mỗi khoảng < 30 giây)
        if all(iv < 30.0 for iv in intervals):
            stdev = statistics.pstdev(intervals)
            if stdev < float(interval_stdev_threshold):
                return True, "low_jitter_macro"

    if is_hunt and int(random_one_in) > 0:
        if rng.randint(1, int(random_one_in)) == 1:
            return True, "random_hunt_check"

    return False, None


def create_captcha_challenge(rng: random.Random) -> CaptchaChallenge:
    """Sinh câu hỏi nhận diện 1 trong 5 loại binh khí thuộc 5 nhóm khác nhau (chống khớp chuỗi trực tiếp)."""
    gd = get_game_data()
    # Nhóm theo Lưu Phái của Chủ Khí và nhóm Phụ Khí để 5 lựa chọn luôn đến từ 5 nhóm phân biệt
    grouped: dict[str, list[tuple[str, str, str, str]]] = {}
    for wid, w in gd.weapons.items():
        fam = str(w["family"])
        fam_name = str(gd.schools[fam]["name"])
        sk_name = str(w["skill"]["name"])
        grouped.setdefault(f"weapon:{fam}", []).append(
            (wid, str(w["name"]), f"Vũ Khí Chính — {fam_name}", sk_name)
        )
    for oid, o in gd.offhands.items():
        sk_name = str(o["skill"]["name"])
        grouped.setdefault("offhand", []).append(
            (oid, str(o["name"]), "Vũ Khí Phụ", sk_name)
        )

    chosen_groups = rng.sample(list(grouped.keys()), 5)
    picked = [rng.choice(grouped[g]) for g in chosen_groups]
    target = rng.choice(picked)
    rng.shuffle(picked)

    return CaptchaChallenge(
        prompt=(
            f"Tâm ma hiện hình giữa tầng tháp! Trong vòng 60 giây, hãy chọn đúng binh khí thuộc nhóm "
            f"**{target[2]}** *(kỹ năng: {target[3]})* để tránh Tẩu Hỏa Nhập Ma:"
        ),
        correct_id=target[0],
        correct_label=target[1],
        options=[(item[0], item[1]) for item in picked],
    )


def compute_jail_penalty(
    prev_strikes: int,
    prev_strike_ts: int,
    now_ts: int,
) -> tuple[int, int, bool]:
    """Tính án phạt Tẩu Hỏa Nhập Ma khi sai 3 lần hoặc hết giờ (SPEC §9):

    - Lần 1 (hoặc đã quá 24h từ lần trước): khóa 15 phút (900s)
    - Tái phạm lần 2 trong 24h: khóa 1 giờ (3600s)
    - Tái phạm lần 3+ trong 24h: khóa 24 giờ (86400s) + cờ báo log admin
    Trả về `(duration_seconds, new_strikes, alert_admin)`.
    """
    now = int(now_ts)
    if prev_strike_ts > 0 and (now - int(prev_strike_ts)) <= 86400:
        strikes = max(0, int(prev_strikes)) + 1
    else:
        strikes = 1

    if strikes == 1:
        return 15 * 60, strikes, False
    if strikes == 2:
        return 60 * 60, strikes, False
    return 24 * 3600, strikes, True
