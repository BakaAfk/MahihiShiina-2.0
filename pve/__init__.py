"""Pure PvE game logic package for Trấn Yêu Tháp.

Gói này hoàn toàn tách biệt khỏi Discord (`disnake`) và cơ sở dữ liệu (`sqlite3`),
chỉ sử dụng thư viện chuẩn Python và nhận `random.Random` tường minh để dễ dàng
kiểm thử đơn vị (unit test) và phát lại trận đấu (deterministic replay).
"""

from pve.constants import (
    RARITY_IDS,
    SLOT_IDS,
    SCHOOL_IDS,
    STAT_CAPS,
    TWO_HANDED_WEAPON_IDS,
)
from pve.data import GameData, get_game_data

__all__ = [
    "GameData",
    "RARITY_IDS",
    "SCHOOL_IDS",
    "SLOT_IDS",
    "STAT_CAPS",
    "TWO_HANDED_WEAPON_IDS",
    "get_game_data",
]
