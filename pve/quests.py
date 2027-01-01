"""Nhiệm Vụ Tông Môn hằng ngày: chọn 3 nhiệm vụ từ pool 6 mẫu, theo dõi tiến độ và tính thưởng."""

from __future__ import annotations

import hashlib
import random
from typing import Any

from pve.data import get_game_data
from pve.progression import sc_hunt_base, tuvi_hunt_base


def generate_daily_quests(
    guild_id: str | int, user_id: str | int, date_str: str
) -> list[dict[str, Any]]:
    """Chọn 3 Nhiệm Vụ Tông Môn xác định theo `(guild_id, user_id, date_str)` để idempotent."""
    gd = get_game_data()
    qcfg = gd.quests
    templates: list[dict[str, Any]] = qcfg["templates"]
    pick_cnt = min(len(templates), int(qcfg["daily_pick_count"]))

    seed_bytes = hashlib.sha256(
        f"pve_daily:{guild_id}:{user_id}:{date_str}".encode()
    ).digest()
    rng = random.Random(int.from_bytes(seed_bytes[:8], "big"))
    picked = rng.sample(templates, pick_cnt)
    return [
        {
            "id": str(t["id"]),
            "name": str(t["name"]),
            "description": str(t["description"]),
            "target": int(t["target"]),
            "progress": 0,
        }
        for t in picked
    ]


def advance_quest_progress(
    quests: list[dict[str, Any]], event_id: str, amount: int = 1
) -> tuple[list[dict[str, Any]], bool]:
    """Tăng tiến độ nhiệm vụ khớp `event_id`. Trả về `(updated_quests, changed)`."""
    if amount <= 0:
        return quests, False
    changed = False
    out: list[dict[str, Any]] = []
    for q in quests:
        copied = dict(q)
        if copied.get("id") == event_id:
            target = int(copied["target"])
            cur = int(copied.get("progress", 0))
            if cur < target:
                copied["progress"] = min(target, cur + int(amount))
                changed = True
        out.append(copied)
    return out, changed


def are_all_quests_completed(quests: list[dict[str, Any]]) -> bool:
    if not quests:
        return False
    return all(int(q.get("progress", 0)) >= int(q.get("target", 1)) for q in quests)


def compute_daily_quest_reward(player_level: int) -> dict[str, int]:
    """Phần thưởng hoàn thành 3/3 Nhiệm Vụ Tông Môn theo Cấp người chơi (SPEC §7)."""
    rw = get_game_data().quests["completion_reward"]
    lv = max(1, int(player_level))
    return {
        "raw_sc": round(sc_hunt_base(lv) * float(rw["sc_hunt_mult"])),
        "raw_tuvi": round(tuvi_hunt_base(lv) * float(rw["tuvi_hunt_mult"])),
        "huyen_thiet": int(rw["huyen_thiet"]),
        "hoi_linh_dan": int(rw["hoi_linh_dan"]),
    }
