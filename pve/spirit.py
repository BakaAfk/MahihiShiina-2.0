"""Permanent training and spirit body bonuses, expressed as flat base stats."""

from math import sqrt

ATTRIBUTES = ("hp", "atk", "def", "spd")
MAX_LEVEL = 50
MAX_TRAINING = 60


def upgrade_price(target: int) -> int:
    if not 1 <= target <= MAX_LEVEL:
        raise ValueError("Cấp Linh Thể không hợp lệ.")
    return max(1, round(0.5 * target**2.5))


def bonuses(body: dict[str, int]) -> dict[str, int]:
    # At level 50 the naked character has ~518 CP. A 10% base share
    # budgets ~207 CP for body and ~181 CP for daily training.
    training = sqrt(min(MAX_TRAINING, body.get("daily_train_pts", 0)) / MAX_TRAINING)
    body_max = {"hp": 260, "atk": 25, "def": 35, "spd": 10}
    daily_max = {"hp": 300, "atk": 30, "def": 40, "spd": 0}
    return {
        key: round(
            body_max[key] * sqrt(min(MAX_LEVEL, body.get(key + "_lv", 0)) / MAX_LEVEL)
        )
        + round(daily_max[key] * training)
        for key in ATTRIBUTES
    }
