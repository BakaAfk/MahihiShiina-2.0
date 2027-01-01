"""Shared constants, errors, pure helpers, and typing base for EconomyDB mixins."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

import config

VN_TZ = timezone(timedelta(hours=7))
_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=UTC)

REMINDER_COLUMNS = {
    "work": "last_work_ts",
    "rob": "last_rob_ts",
    "id steal": "last_tromcccd_ts",
}


def compute_effective_bank_cap(
    net_worth: int,
    *,
    max_bank_balance: int = 0,
    max_bank_pct: int = 0,
    safe_floor: int = 500,
) -> int:
    """Compute effective bank deposit cap combining absolute ceiling, % of net worth, and newbie safe floor."""
    abs_cap = max(0, int(max_bank_balance or 0))
    pct = max(0, min(100, int(max_bank_pct or 0)))
    floor = max(0, int(safe_floor or 0))
    nw = max(0, int(net_worth or 0))
    pct_cap = max(floor, round(nw * pct / 100.0)) if pct > 0 else 0
    if abs_cap > 0 and pct_cap > 0:
        return min(abs_cap, pct_cap)
    return abs_cap or pct_cap


def compute_effective_cooldown(
    base_sec: int,
    reduce_pct: int = 0,
    *,
    flat_reduce_sec: int = 0,
    min_sec: int = 60,
) -> int:
    """Compute effective command cooldown: apply flat Story reduction first, then Khí Vận %, clamped at min_sec."""
    floor = max(1, int(min_sec))
    base = max(floor, int(base_sec or floor))
    flat = max(0, int(flat_reduce_sec or 0))
    after_flat = max(0, base - flat)
    red = max(0, min(90, int(reduce_pct or 0)))
    if red <= 0:
        return max(floor, after_flat)
    return max(floor, round(after_flat * (1.0 - red / 100.0)))


def command_cooldown_seconds(
    command: str,
    mods: dict[str, Any],
    story_mods: dict[str, Any] | None = None,
) -> int:
    if command == "id steal":
        base = int(config.get_nested("CCCD_CONFIG.steal_cooldown_sec", 7200))
        return max(60, round(base * 0.8) if mods.get("outlaw") else base)
    default = 1800 if command == "work" else 7200
    base = int(config.get_nested(f"ECONOMY_CONFIG.{command}_cooldown_sec", default))
    flat_sec = 0
    min_sec = 60
    if command == "work" and story_mods:
        flat_sec = max(0, int(story_mods.get("work_cd_reduce_sec", 0) or 0))
        if flat_sec > 0:
            default_floor = int(
                config.DEFAULT_SETTINGS["STORY_CONFIG"]["work_cd_min_sec"]
            )
            cfg_min = int(
                config.get_nested("STORY_CONFIG.work_cd_min_sec", default_floor)
                or default_floor
            )
            min_sec = min(max(60, base), max(60, cfg_min))
    if command == "work" and mods.get("slow_work"):
        base *= 2
    if command == "work" and mods.get("work_dancer"):
        min_sec = max(min_sec, 600)
    seconds = compute_effective_cooldown(
        base,
        int(mods.get(f"{command}_cd_reduce_pct", 0)),
        flat_reduce_sec=flat_sec,
        min_sec=min_sec,
    )
    return seconds * 2 if command == "work" and mods.get("doubled") else seconds


def _cfg_int(cfg: dict[str, Any] | None, key: str, default: int) -> int:
    if not cfg:
        return int(default)
    raw = cfg.get(key)
    return int(default) if raw is None else int(raw)


def _cfg_float(cfg: dict[str, Any] | None, key: str, default: float) -> float:
    if not cfg:
        return float(default)
    raw = cfg.get(key)
    return float(default) if raw is None else float(raw)


class EconomyError(Exception):
    """Base economy error."""


class InsufficientFundsError(EconomyError):
    """Raised when a wallet/bank lacks sufficient balance."""

    def __init__(self, balance: int, required: int, message: str | None = None):
        self.balance = balance
        self.required = required
        super().__init__(
            message or f"Không đủ số dư (hiện có {balance:,}, cần {required:,})."
        )


class CooldownError(EconomyError):
    """Raised when an economy action is still on cooldown."""

    def __init__(self, remaining_seconds: int, message: str | None = None):
        self.remaining_seconds = max(1, int(remaining_seconds))
        super().__init__(message or f"Vui lòng chờ {self.remaining_seconds} giây.")


class ShopError(EconomyError):
    """Raised for shop validation errors (out of stock, max owned, invalid item)."""


def currency_symbol() -> str:
    return str(config.get_nested("ECONOMY_CONFIG.currency_symbol", "SC") or "SC")


def currency_name() -> str:
    return str(
        config.get_nested("ECONOMY_CONFIG.currency_name", "Shiina Coin")
        or "Shiina Coin"
    )


def fmt_coins(amount: int) -> str:
    return f"{int(amount):,} {currency_symbol()}"


SPECIAL_MUTE_TARGET_ID = "1060201579631878204"
SPECIAL_MUTE_DURATION_SEC = 1800

BATTLE_BUFFS = {
    "pve_buff_spd": "Tốc +10%",
    "pve_buff_atk": "Công +10%",
    "pve_buff_def": "Thủ +10%",
    "pve_buff_shield": "Hiệu quả khiên +20%",
}

DEFAULT_SHOP_CATALOG: list[dict[str, Any]] = [
    *[
        {
            "effect_code": code,
            "name": "Bùa " + label,
            "description": "Dùng /use trước trận PvE tiếp theo, trừ Tâm Ma Vực. Mỗi trận một bùa.",
            "price": 1000,
            "item_type": "powerup",
            "max_per_user": 99,
            "effect_meta": {},
        }
        for code, label in BATTLE_BUFFS.items()
    ],
    {
        "effect_code": "pet_food_small",
        "name": "Thức Ăn Linh Thú Nhỏ",
        "description": "Dùng /pet manage để nhận 100 EXP. Tối đa 5 món/ngày.",
        "price": 400,
        "item_type": "powerup",
        "max_per_user": 99999,
        "effect_meta": {},
    },
    {
        "effect_code": "pet_food_large",
        "name": "Linh Quả Tụ Hồn Lớn",
        "description": "Dùng /pet manage để nhận 500 EXP. Tối đa 2 món/ngày.",
        "price": 1800,
        "item_type": "powerup",
        "max_per_user": 99999,
        "effect_meta": {},
    },
    {
        "effect_code": "custom_role",
        "name": "Role Màu Tùy Chỉnh",
        "description": "Tự tạo hoặc đổi tên & mã màu Hex cho Role riêng của bạn (dùng bằng /use).",
        "price": 15000,
        "item_type": "powerup",
        "max_per_user": 1,
        "effect_meta": {},
    },
    {
        "effect_code": "dashboard_badge",
        "name": "Huy hiệu Web Dashboard",
        "description": "Gắn nhãn/danh hiệu màu riêng cạnh tên bạn trên Public Dashboard / (dùng bằng /use).",
        "price": 8000,
        "item_type": "powerup",
        "max_per_user": 1,
        "effect_meta": {},
    },
    {
        "effect_code": "rob_shield",
        "name": "Khiên Chống Cướp",
        "description": "TỰ ĐỘNG kích hoạt khi có người /rob bạn: có tỉ lệ chặn cướp và phản phạt 1.5x (tỉ lệ chặn theo cấu hình server).",
        "price": 500,
        "item_type": "powerup",
        "max_per_user": 3,
        "effect_meta": {},
    },
    {
        "effect_code": "streak_freeze",
        "name": "Đóng Băng Streak Daily",
        "description": "TỰ ĐỘNG kích hoạt nếu bạn lỡ quên /daily 1 ngày, bảo toàn nguyên chuỗi streak.",
        "price": 700,
        "item_type": "powerup",
        "max_per_user": 3,
        "effect_meta": {},
    },
    {
        "effect_code": "activity_boost_2h",
        "name": "Bùa x2 Coin Activity (2 giờ)",
        "description": "Nhân đôi (2x) lượng coin nhận từ Chat, Voice và Reaction trong 2 giờ (/use).",
        "price": 450,
        "item_type": "powerup",
        "max_per_user": 5,
        "effect_meta": {"duration_sec": 7200},
    },
    {
        "effect_code": "activity_boost_24h",
        "name": "Bùa x2 Coin Activity (24 giờ)",
        "description": "Nhân đôi (2x) lượng coin nhận từ Chat, Voice và Reaction trong 24 giờ (/use).",
        "price": 1500,
        "item_type": "powerup",
        "max_per_user": 3,
        "effect_meta": {"duration_sec": 86400},
    },
    {
        "effect_code": "casino_insurance",
        "name": "Bảo Hiểm Casino 1 Ván",
        "description": "TỰ ĐỘNG hoàn 35% tiền cược (tối đa 5,000) cho ván Casino PvE thua kế tiếp.",
        "price": 1000,
        "item_type": "powerup",
        "max_per_user": 5,
        "effect_meta": {"refund_pct": 35, "cap": 5000},
    },
    {
        "effect_code": "casino_insurance_24h",
        "name": "Bảo Hiểm Casino 24 Giờ",
        "description": "Kích hoạt bằng /use: tự động hoàn 25% tiền cược (tối đa 5,000/ván) mọi ván PvE thua trong 24h.",
        "price": 4000,
        "item_type": "powerup",
        "max_per_user": 3,
        "effect_meta": {"duration_sec": 86400, "refund_pct": 25, "cap": 5000},
    },
    {
        "effect_code": "rob_charm",
        "name": "Bùa Đạo Chích (+20% /rob)",
        "description": "TỰ ĐỘNG tăng +20% tỉ lệ thành công cho lượt /rob kế tiếp của bạn.",
        "price": 400,
        "item_type": "powerup",
        "max_per_user": 5,
        "effect_meta": {"bonus_pct": 20},
    },
    {
        "effect_code": "work_reset",
        "name": "Cà Phê Tăng Ca (Reset /work)",
        "description": "Xóa ngay thời gian chờ /work để làm thêm ca tức thì (tối đa 3 lần/ngày, dùng /use).",
        "price": 250,
        "item_type": "powerup",
        "max_per_user": 5,
        "effect_meta": {"max_per_day": 3},
    },
    {
        "effect_code": "nick_prank",
        "name": "Vé Đổi Biệt Danh (12 giờ)",
        "description": "Đổi nickname của 1 thành viên bất kỳ trong 12 giờ, hết giờ bot tự trả tên cũ (/use).",
        "price": 3000,
        "item_type": "powerup",
        "max_per_user": 3,
        "effect_meta": {"duration_sec": 43200, "immunity_sec": 86400},
    },
    {
        "effect_code": "mystery_box",
        "name": "Hộp Quà Bí Ẩn (Gacha)",
        "description": "Mở nhận ngẫu nhiên 800–5,500 coin hoặc 1 Power-up hiếm (dùng /use).",
        "price": 2500,
        "item_type": "powerup",
        "max_per_user": 10,
        "effect_meta": {},
    },
    {
        "effect_code": "mute_special_30m",
        "name": "Gô bồ ban",
        "description": f"Dùng /use để Mute đặc biệt <@{SPECIAL_MUTE_TARGET_ID}> trong 30 phút (tự gỡ sau 30p).",
        "price": 20000,
        "item_type": "powerup",
        "max_per_user": 5,
        "effect_meta": {
            "target_user_id": SPECIAL_MUTE_TARGET_ID,
            "duration_sec": SPECIAL_MUTE_DURATION_SEC,
        },
    },
    {
        "effect_code": "tay_tuy_dan",
        "name": "Tẩy Tủy Đan",
        "description": "Dùng /use để roll 3 Tiên Thiên Khí Vận mới và chọn lấy bộ mới hoặc giữ lại bộ cũ (có bảo hiểm Cam/Đỏ sau 10 lần).",
        "price": 2500,
        "item_type": "powerup",
        "max_per_user": 10,
        "effect_meta": {},
    },
    {
        "effect_code": "dinh_menh_thach",
        "name": "Định Mệnh Thạch",
        "description": "Dùng /use để khóa 1–2 Tiên Thiên Khí Vận hiện tại rồi roll lại các slot còn lại.",
        "price": 4500,
        "item_type": "powerup",
        "max_per_user": 10,
        "effect_meta": {},
    },
    {
        "effect_code": "cai_menh_phu",
        "name": "Cải Mệnh Phù",
        "description": "Dùng /use để đổi lại 1 dòng Nghịch Thiên Cải Mệnh đã chọn khi đột phá Cảnh Giới.",
        "price": 8000,
        "item_type": "powerup",
        "max_per_user": 5,
        "effect_meta": {},
    },
    {
        "effect_code": "tinh_tam_dan",
        "name": "Tịnh Tâm Đan",
        "description": "Dùng /use để hóa giải ngay toàn bộ Hậu Thiên Khí Vận bậc Xám (Nghịch Cảnh).",
        "price": 300,
        "item_type": "powerup",
        "max_per_user": 10,
        "effect_meta": {},
    },
    {
        "effect_code": "pathway_switch",
        "name": "Thuốc Chuyển Đổi Con Đường",
        "description": "Dùng khi đã thức tỉnh để chuyển sang một Con Đường mới ở DS9. Quay lại đường cũ qua /pathway switch.",
        "price": 15000,
        "item_type": "powerup",
        "max_per_user": 5,
        "effect_meta": {},
    },
    {
        "effect_code": "cccd_shield",
        "name": "Bảo Vệ CCCD",
        "description": "TỰ ĐỘNG kích hoạt khi có người /id steal đúng biệt danh: có tỉ lệ chặn đứng (tỉ lệ chặn theo cấu hình server).",
        "price": 1500,
        "item_type": "powerup",
        "max_per_user": 5,
        "effect_meta": {},
    },
    {
        "effect_code": "pve_dai_hoan_dan",
        "name": "Đại Hoàn Đan",
        "description": "Dùng trong trận /pve khieuchien để hồi ngay 50% Sinh Lực tối đa (tối đa 1 viên/trận; AI Tự động được phép tự dùng khi cần).",
        "price": 120,
        "item_type": "powerup",
        "max_per_user": 10,
        "effect_meta": {"heal_pct": 50},
    },
    {
        "effect_code": "pve_thien_cong_phu",
        "name": "Thiên Công Phù",
        "description": "Chọn khi /phapbao kho để cộng thêm +5% tỉ lệ thành công tuyệt đối cho 1 lần đập.",
        "price": 900,
        "item_type": "powerup",
        "max_per_user": 10,
        "effect_meta": {"bonus_pct": 5},
    },
    {
        "effect_code": "pve_hoi_linh_dan",
        "name": "Hồi Linh Đan",
        "description": "Dùng /use để hồi ngay Linh Lực đi Trấn Yêu Tháp (lượng hồi và giới hạn ngày theo cấu hình PvE).",
        "price": 1500,
        "item_type": "powerup",
        "max_per_user": 3,
        "effect_meta": {"stamina_gain": 50, "max_per_day": 1},
    },
    {
        "effect_code": "pve_chuyen_tu_dan",
        "name": "Chuyển Tu Đan",
        "description": "Dùng /use để chuyển đổi sang Lưu Phái khác trong Trấn Yêu Tháp (giữ nguyên Cấp và Pháp Bảo).",
        "price": 5000,
        "item_type": "powerup",
        "max_per_user": 3,
        "effect_meta": {},
    },
]

LEGACY_DEFAULT_SHOP_DESCRIPTIONS: dict[str, tuple[str, ...]] = {
    "rob_shield": (
        "TỰ ĐỘNG kích hoạt khi có người /rob bạn: chặn cướp và phản phạt 1.5x cho bạn.",
        "TỰ ĐỘNG kích hoạt khi có người /rob bạn: có 70% chặn cướp và phản phạt 1.5x (30% vỡ khiên).",
    ),
    "cccd_shield": (
        "TỰ ĐỘNG chặn 1 lần bị người khác /tromcccd đem cắm nhà cái.",
        "TỰ ĐỘNG chặn 1 lần bị người khác /steal_id đem cắm nhà cái.",
        "TỰ ĐỘNG kích hoạt khi có người /id steal đúng biệt danh: 70% chặn đứng (30% vỡ khiên).",
    ),
    "tay_tuy_dan": (
        "Dùng /use để roll lại toàn bộ 3 Tiên Thiên Khí Vận mới (có bảo hiểm Cam/Đỏ sau 10 lần).",
    ),
    "pve_dai_hoan_dan": (
        "Dùng trong trận /khieuchien để hồi ngay 50% Sinh Lực tối đa (tối đa 1 viên/trận).",
        "Dùng trong trận /pve khieuchien để hồi ngay 50% Sinh Lực tối đa (tối đa 1 viên/trận).",
    ),
    "pve_hoi_linh_dan": (
        "Dùng /use để hồi ngay +50 Linh Lực đi Trấn Yêu Tháp (tối đa 1 lần/ngày từ cửa hàng).",
    ),
}


class _EconomyMixinBase:
    """Static typing contract shared by EconomyDB domain mixins."""

    if TYPE_CHECKING:
        _lock: threading.Lock
        _mod_cache: dict[tuple[str, str], tuple[float, dict[str, Any]]]

        def __getattr__(self, name: str) -> Any: ...
