"""Quản lý tiến độ khu/tầng Trấn Yêu Tháp (5 khu × 10 tầng, mở tầng qua Săn Yêu & Yêu Vương)."""

from __future__ import annotations

from typing import Any

from pve.data import get_game_data
from pve.progression import floor_to_zone


def is_boss_floor(floor: int) -> bool:
    """Tầng 5, 10, 15, ..., 50 là tầng Tiểu Yêu Vương hoặc Yêu Vương."""
    return int(floor) in get_game_data().bosses_by_floor


def get_boss_for_floor(floor: int) -> dict[str, Any] | None:
    return get_game_data().bosses_by_floor.get(int(floor))


def get_zone_info(zone_id: int) -> dict[str, Any]:
    return get_game_data().zones[int(zone_id)]


def get_floor_info(floor: int) -> dict[str, Any]:
    gd = get_game_data()
    f = max(1, min(int(gd.zones_cfg["max_floor"]), int(floor)))
    z = floor_to_zone(f)
    zone = gd.zones[z]
    boss = gd.bosses_by_floor.get(f)
    return {
        "floor": f,
        "zone_id": z,
        "zone_name": zone["name"],
        "zone_emoji": zone["emoji"],
        "monster_level": f,
        "is_boss_floor": boss is not None,
        "boss": boss,
    }


def can_access_floor(target_floor: int, current_max_floor: int) -> bool:
    gd = get_game_data()
    max_f = int(gd.zones_cfg["max_floor"])
    tf = int(target_floor)
    return 1 <= tf <= min(max_f, max(1, int(current_max_floor)))


def compute_tower_progress_after_hunt(
    hunted_floor: int,
    wins_added: int,
    current_tower_floor: int,
    current_floor_wins: int,
    cleared_boss_floors: set[int] | list[int],
) -> tuple[int, int, bool]:
    """Cập nhật `(new_tower_floor, new_floor_wins, unlocked_next)` sau khi thắng Săn Yêu.

    - Tầng thường (không phải tầng 5/10): thắng đủ 3 lần Săn Yêu ở tầng cao nhất sẽ mở tầng kế tiếp.
    - Tầng boss (5, 10, ...): vẫn cho phép Săn Yêu quái thường ở tầng đó, nhưng muốn mở tầng kế tiếp
      bắt buộc phải đánh bại boss qua `/pve khieuchien` (SPEC §6.5).
    """
    gd = get_game_data()
    max_f = int(gd.zones_cfg["max_floor"])
    need_wins = int(gd.zones_cfg["hunt_wins_to_unlock_next"])
    cur_f = max(1, min(max_f, int(current_tower_floor)))
    cur_w = max(0, int(current_floor_wins))
    cleared = {int(x) for x in cleared_boss_floors}

    if int(hunted_floor) != cur_f or wins_added <= 0:
        return cur_f, cur_w, False

    new_w = cur_w + int(wins_added)
    if is_boss_floor(cur_f) and cur_f not in cleared:
        return cur_f, new_w, False

    if new_w >= need_wins and cur_f < max_f:
        return cur_f + 1, 0, True
    return cur_f, new_w, False


def compute_tower_progress_after_boss(
    boss_floor: int,
    current_tower_floor: int,
    current_floor_wins: int,
    cleared_boss_floors: set[int] | list[int],
) -> tuple[int, int, list[int], bool, bool]:
    """Cập nhật `(new_tower_floor, new_floor_wins, new_cleared_list, is_first_clear, unlocked_next)` sau khi hạ boss."""
    gd = get_game_data()
    max_f = int(gd.zones_cfg["max_floor"])
    bf = int(boss_floor)
    cleared = {int(x) for x in cleared_boss_floors}
    first_clear = bf not in cleared
    cleared.add(bf)

    cur_f = max(1, min(max_f, int(current_tower_floor)))
    cur_w = max(0, int(current_floor_wins))
    unlocked = False
    if bf == cur_f and cur_f < max_f:
        cur_f += 1
        cur_w = 0
        unlocked = True

    return cur_f, cur_w, sorted(cleared), first_clear, unlocked
