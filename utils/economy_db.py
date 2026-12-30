"""ACID SQLite Economy & Casino Ledger store (data/economy.db).

All mutating operations execute inside `BEGIN IMMEDIATE` transactions under a lock
so concurrent Discord commands, buttons, or web admin requests can never double-spend
or leave negative balances.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import random
import secrets
import sqlite3
import threading
import time
from typing import Any

import config
from utils.destiny_data import (
    ALL_DESTINIES,
    REALMS,
    compute_modifiers,
    get_next_realm_info,
    get_realm_info,
    roll_innate_destinies,
)
from utils.pathway_data import (
    AFFINITY_DROP_BONUS,
    BEYONDER_AFFINITY_BONUS,
    BEYONDER_LOTM_DROP_CHANCE,
    BEYONDER_SPECIAL_DROP_CHANCE,
    DIGESTION_GAIN_MAX,
    DIGESTION_GAIN_MIN,
    DIGESTION_TRIGGER_CHANCE,
    LOSE_CONTROL_DIGESTION_PENALTY,
    LOTM_GROUP_DROP_CHANCE,
    MATERIAL_DROP_CHANCE,
    MATERIAL_PITY_WORKS,
    PATHWAY_ORDER,
    POTION_PITY_WORKS,
    SEQUENCE_RULES,
    SPECIAL_GROUP_DROP_CHANCE,
    aggregate_pathway_effects,
    compute_breakthrough_chance,
    get_job_def,
    get_pathway_def,
    get_sequence_info,
    roll_pathway_potion_drop,
)
from utils.story_data import (
    LIE_EATER_ELIGIBLE_GAMES,
    STORY_TIERS,
    compute_story_modifiers,
    format_story_effect,
    get_story_def,
    get_tier_info,
    resolve_story_tier,
)
from utils.story_pet_data import (
    PET_DEFS,
    PET_EXP_PER_LEVEL,
    PET_TIER_META,
    PETS_BY_TIER,
    compute_pet_effects,
    compute_pet_multiplier,
    compute_pet_upgrade_cost,
    get_pet_def,
    roll_single_pet_tier,
)

VN_TZ = timezone(timedelta(hours=7))
_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=timezone.utc)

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
    pct_cap = max(floor, int(round(nw * pct / 100.0))) if pct > 0 else 0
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
    return max(floor, int(round(after_flat * (1.0 - red / 100.0))))


def command_cooldown_seconds(
    command: str,
    mods: dict[str, Any],
    story_mods: dict[str, Any] | None = None,
    *,
    iron_shoe_stacks: int = 0,
) -> int:
    stack_red = max(0, min(35, int(iron_shoe_stacks or 0))) if mods.get("has_iron_shoe_dancer") else 0
    if command == "id steal":
        base = max(60, int(config.get_nested("CCCD_CONFIG.steal_cooldown_sec", 7200)))
        red = min(70, max(0, int(mods.get("id_steal_cd_reduce_pct", 0))) + stack_red)
        return compute_effective_cooldown(base, red, min_sec=60)
    default = 1800 if command == "work" else 7200
    base = int(config.get_nested(f"ECONOMY_CONFIG.{command}_cooldown_sec", default))
    flat_sec = 0
    min_sec = 60
    if command == "work" and story_mods:
        flat_sec = max(0, int(story_mods.get("work_cd_reduce_sec", 0) or 0))
        if flat_sec > 0:
            default_floor = int(config.DEFAULT_SETTINGS["STORY_CONFIG"]["work_cd_min_sec"])
            cfg_min = int(config.get_nested("STORY_CONFIG.work_cd_min_sec", default_floor) or default_floor)
            min_sec = min(max(60, base), max(60, cfg_min))
    if command == "work" and mods.get("has_slow_and_steady"):
        # Chậm Mà Chắc: tiêu thụ toàn bộ % giảm CD để đổi sang +% work và tăng +100% cooldown work
        after_flat = max(min_sec, base - flat_sec)
        return max(min_sec, after_flat * 2)
    red = min(70, max(0, int(mods.get(f"{command}_cd_reduce_pct", 0))) + stack_red)
    return compute_effective_cooldown(
        base,
        red,
        flat_reduce_sec=flat_sec,
        min_sec=min_sec,
    )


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
        super().__init__(message or f"Không đủ số dư (hiện có {balance:,}, cần {required:,}).")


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
    return str(config.get_nested("ECONOMY_CONFIG.currency_name", "Shiina Coin") or "Shiina Coin")


def fmt_coins(amount: int) -> str:
    return f"{int(amount):,} {currency_symbol()}"


SPECIAL_MUTE_TARGET_ID = "1060201579631878204"
SPECIAL_MUTE_DURATION_SEC = 1800

DEFAULT_SHOP_CATALOG: list[dict[str, Any]] = [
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
        "effect_meta": {"target_user_id": SPECIAL_MUTE_TARGET_ID, "duration_sec": SPECIAL_MUTE_DURATION_SEC},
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
        "description": "Dùng khi đã thức tỉnh để chuyển sang một Con Đường khác trong kho (giữ nguyên cấp Danh Sách).",
        "price": 5000,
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
        "description": "Chọn khi /phapbao cuonghoa để cộng thêm +5% tỉ lệ thành công tuyệt đối cho 1 lần đập.",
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


class EconomyDB:
    def __init__(self, db_path: str | Path | None = None):
        self.db_path = Path(db_path or getattr(config, "ECONOMY_DB_FILE", "data/economy.db"))
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._mod_cache: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
        self._init_schema()

    @contextmanager
    def _connect(self, *, write: bool = False):
        conn = sqlite3.connect(self.db_path, timeout=15.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        try:
            if write:
                conn.execute("BEGIN IMMEDIATE")
            yield conn
            if write and conn.in_transaction:
                conn.execute("COMMIT")
        except Exception:
            if write and conn.in_transaction:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._lock, self._connect(write=False) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS wallets (
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    balance INTEGER NOT NULL DEFAULT 0,
                    bank INTEGER NOT NULL DEFAULT 0,
                    total_earned_activity INTEGER NOT NULL DEFAULT 0,
                    total_earned_games INTEGER NOT NULL DEFAULT 0,
                    total_wagered INTEGER NOT NULL DEFAULT 0,
                    total_won INTEGER NOT NULL DEFAULT 0,
                    total_lost INTEGER NOT NULL DEFAULT 0,
                    games_played INTEGER NOT NULL DEFAULT 0,
                    games_won INTEGER NOT NULL DEFAULT 0,
                    daily_streak INTEGER NOT NULL DEFAULT 0,
                    last_daily_date TEXT,
                    last_work_ts INTEGER NOT NULL DEFAULT 0,
                    last_rob_ts INTEGER NOT NULL DEFAULT 0,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    PRIMARY KEY (guild_id, user_id)
                );

                CREATE INDEX IF NOT EXISTS idx_wallets_guild_wealth
                    ON wallets (guild_id, (balance + bank) DESC);

                CREATE TABLE IF NOT EXISTS cooldown_reminders (
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    command TEXT NOT NULL,
                    notified_ts INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (guild_id, user_id, command)
                );

                CREATE TABLE IF NOT EXISTS transactions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    delta INTEGER NOT NULL,
                    balance_after INTEGER NOT NULL,
                    tx_type TEXT NOT NULL,
                    source TEXT NOT NULL,
                    counterparty_id TEXT,
                    meta_json TEXT,
                    created_at INTEGER NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_tx_guild_user_time
                    ON transactions (guild_id, user_id, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_tx_guild_time
                    ON transactions (guild_id, created_at DESC);

                CREATE TABLE IF NOT EXISTS shop_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    price INTEGER NOT NULL,
                    item_type TEXT NOT NULL DEFAULT 'custom',
                    role_id TEXT,
                    effect_code TEXT,
                    effect_meta TEXT,
                    stock INTEGER NOT NULL DEFAULT -1,
                    max_per_user INTEGER NOT NULL DEFAULT 1,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at INTEGER NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_shop_guild
                    ON shop_items (guild_id, enabled, price);

                CREATE TABLE IF NOT EXISTS user_inventory (
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    item_id INTEGER NOT NULL,
                    quantity INTEGER NOT NULL DEFAULT 0,
                    acquired_at INTEGER NOT NULL,
                    PRIMARY KEY (guild_id, user_id, item_id),
                    FOREIGN KEY (item_id) REFERENCES shop_items(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS user_buffs (
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    buff_type TEXT NOT NULL,
                    expires_at INTEGER NOT NULL DEFAULT 0,
                    charges INTEGER NOT NULL DEFAULT 0,
                    meta_json TEXT,
                    updated_at INTEGER NOT NULL,
                    PRIMARY KEY (guild_id, user_id, buff_type)
                );

                CREATE TABLE IF NOT EXISTS active_nick_pranks (
                    guild_id TEXT NOT NULL,
                    target_user_id TEXT NOT NULL,
                    actor_user_id TEXT NOT NULL,
                    original_nick TEXT,
                    prank_nick TEXT NOT NULL,
                    expires_at INTEGER NOT NULL,
                    PRIMARY KEY (guild_id, target_user_id)
                );

                CREATE TABLE IF NOT EXISTS taixiu_rounds (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id TEXT NOT NULL,
                    round_no INTEGER NOT NULL,
                    d1 INTEGER NOT NULL,
                    d2 INTEGER NOT NULL,
                    d3 INTEGER NOT NULL,
                    total INTEGER NOT NULL,
                    result_tx TEXT NOT NULL,
                    result_oe TEXT NOT NULL,
                    is_triple INTEGER NOT NULL DEFAULT 0,
                    pvp_tai_total INTEGER NOT NULL DEFAULT 0,
                    pvp_xiu_total INTEGER NOT NULL DEFAULT 0,
                    pve_total INTEGER NOT NULL DEFAULT 0,
                    created_at INTEGER NOT NULL
                );

                CREATE UNIQUE INDEX IF NOT EXISTS idx_tx_rounds_guild_no
                    ON taixiu_rounds (guild_id, round_no);

                CREATE TABLE IF NOT EXISTS casino_matches (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id TEXT NOT NULL,
                    game_type TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    stake INTEGER NOT NULL DEFAULT 0,
                    pot INTEGER NOT NULL DEFAULT 0,
                    participants_json TEXT NOT NULL DEFAULT '[]',
                    winner_ids_json TEXT NOT NULL DEFAULT '[]',
                    house_rake INTEGER NOT NULL DEFAULT 0,
                    details_json TEXT,
                    created_at INTEGER NOT NULL,
                    finished_at INTEGER
                );

                CREATE INDEX IF NOT EXISTS idx_matches_guild_time
                    ON casino_matches (guild_id, created_at DESC);

                CREATE TABLE IF NOT EXISTS user_cultivation (
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    realm_idx INTEGER NOT NULL DEFAULT 0,
                    exp INTEGER NOT NULL DEFAULT 0,
                    free_rerolls_left INTEGER NOT NULL DEFAULT 3,
                    pity_counter INTEGER NOT NULL DEFAULT 0,
                    last_exp_ts INTEGER NOT NULL DEFAULT 0,
                    last_event_ts INTEGER NOT NULL DEFAULT 0,
                    daily_reversal_date TEXT,
                    pve_win_streak INTEGER NOT NULL DEFAULT 0,
                    pve_streak_cd_ts INTEGER NOT NULL DEFAULT 0,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    PRIMARY KEY (guild_id, user_id)
                );

                CREATE TABLE IF NOT EXISTS user_destinies (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    layer TEXT NOT NULL,
                    slot_idx INTEGER NOT NULL DEFAULT 0,
                    destiny_code TEXT NOT NULL,
                    rarity TEXT NOT NULL,
                    locked INTEGER NOT NULL DEFAULT 0,
                    expires_at INTEGER NOT NULL DEFAULT 0,
                    created_at INTEGER NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_destinies_user_layer
                    ON user_destinies (guild_id, user_id, layer);

                CREATE TABLE IF NOT EXISTS user_pathways (
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    job_id TEXT,
                    pathway_id TEXT,
                    sequence_num INTEGER,
                    digestion INTEGER NOT NULL DEFAULT 0,
                    materials INTEGER NOT NULL DEFAULT 0,
                    stash_json TEXT NOT NULL DEFAULT '[]',
                    seen_intro INTEGER NOT NULL DEFAULT 0,
                    potion_pity INTEGER NOT NULL DEFAULT 0,
                    material_pity INTEGER NOT NULL DEFAULT 0,
                    works_completed INTEGER NOT NULL DEFAULT 0,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    PRIMARY KEY (guild_id, user_id)
                );

                CREATE TABLE IF NOT EXISTS user_pathway_progress (
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    pathway_id TEXT NOT NULL,
                    sequence_num INTEGER NOT NULL DEFAULT 9,
                    digestion INTEGER NOT NULL DEFAULT 0,
                    materials INTEGER NOT NULL DEFAULT 0,
                    updated_at INTEGER NOT NULL,
                    PRIMARY KEY (guild_id, user_id, pathway_id)
                );

                CREATE INDEX IF NOT EXISTS idx_pathways_guild_rank
                    ON user_pathways (guild_id, sequence_num ASC, digestion DESC);

                CREATE TABLE IF NOT EXISTS cccd_loans (
                    guild_id TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    borrower_id TEXT NOT NULL,
                    lender_id TEXT,
                    loan_kind TEXT NOT NULL DEFAULT 'house',
                    borrowed_amount INTEGER NOT NULL,
                    redeem_total INTEGER NOT NULL,
                    debt_remaining INTEGER NOT NULL,
                    due_ts INTEGER NOT NULL,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    PRIMARY KEY (guild_id, owner_id)
                );

                CREATE TABLE IF NOT EXISTS user_stories (
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    story_id TEXT NOT NULL,
                    tier INTEGER NOT NULL,
                    unlocked_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    PRIMARY KEY (guild_id, user_id, story_id)
                );

                CREATE INDEX IF NOT EXISTS idx_stories_guild_user
                    ON user_stories (guild_id, user_id);

                CREATE TABLE IF NOT EXISTS user_story_progress (
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    daily_date TEXT NOT NULL DEFAULT '',
                    daily_work_count INTEGER NOT NULL DEFAULT 0,
                    daily_casino_bonus_used INTEGER NOT NULL DEFAULT 0,
                    work_high_roll_streak INTEGER NOT NULL DEFAULT 0,
                    best_work_high_roll_streak INTEGER NOT NULL DEFAULT 0,
                    bj_nbj_streak INTEGER NOT NULL DEFAULT 0,
                    best_bj_nbj_streak INTEGER NOT NULL DEFAULT 0,
                    best_mines_k_eff INTEGER NOT NULL DEFAULT 0,
                    lie_eater_window TEXT NOT NULL DEFAULT '',
                    best_lie_eater_wr REAL NOT NULL DEFAULT 0.0,
                    updated_at INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (guild_id, user_id)
                );

                CREATE TABLE IF NOT EXISTS user_pet_profile (
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    equipped_pet_id TEXT,
                    essence INTEGER NOT NULL DEFAULT 0,
                    pity_epic INTEGER NOT NULL DEFAULT 0,
                    pity_legendary INTEGER NOT NULL DEFAULT 0,
                    pity_mythic INTEGER NOT NULL DEFAULT 0,
                    total_rolls INTEGER NOT NULL DEFAULT 0,
                    updated_at INTEGER NOT NULL,
                    PRIMARY KEY (guild_id, user_id)
                );

                CREATE TABLE IF NOT EXISTS user_pets (
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    pet_id TEXT NOT NULL,
                    level INTEGER NOT NULL DEFAULT 1,
                    exp INTEGER NOT NULL DEFAULT 0,
                    stars INTEGER NOT NULL DEFAULT 1,
                    obtained_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    PRIMARY KEY (guild_id, user_id, pet_id)
                );
                """
            )
            # Safe schema migration for existing DBs
            us_cols = {r["name"] for r in conn.execute("PRAGMA table_info(user_stories)").fetchall()}
            if "tier" not in us_cols:
                self._migrate_v2_user_stories_to_v1_locked(conn, us_cols)
            w_cols = {r["name"] for r in conn.execute("PRAGMA table_info(wallets)").fetchall()}
            if "last_bank_withdraw_ts" not in w_cols:
                conn.execute("ALTER TABLE wallets ADD COLUMN last_bank_withdraw_ts INTEGER NOT NULL DEFAULT 0")
            if "last_tromcccd_ts" not in w_cols:
                conn.execute("ALTER TABLE wallets ADD COLUMN last_tromcccd_ts INTEGER NOT NULL DEFAULT 0")
            if "cccd_alias" not in w_cols:
                conn.execute("ALTER TABLE wallets ADD COLUMN cccd_alias TEXT")
            if "last_alias_ts" not in w_cols:
                conn.execute("ALTER TABLE wallets ADD COLUMN last_alias_ts INTEGER NOT NULL DEFAULT 0")
            if "bank_interest_reset_ts" not in w_cols:
                conn.execute("ALTER TABLE wallets ADD COLUMN bank_interest_reset_ts INTEGER NOT NULL DEFAULT 0")
            if "iron_shoe_date" not in w_cols:
                conn.execute("ALTER TABLE wallets ADD COLUMN iron_shoe_date TEXT")
            if "iron_shoe_stacks" not in w_cols:
                conn.execute("ALTER TABLE wallets ADD COLUMN iron_shoe_stacks INTEGER NOT NULL DEFAULT 0")
            if "work_overload_until_ts" not in w_cols:
                conn.execute("ALTER TABLE wallets ADD COLUMN work_overload_until_ts INTEGER NOT NULL DEFAULT 0")
            # Đồng bộ tiến độ Con Đường hiện có sang bảng user_pathway_progress cho DB cũ
            conn.execute(
                """
                INSERT OR IGNORE INTO user_pathway_progress (
                    guild_id, user_id, pathway_id, sequence_num, digestion, materials, updated_at
                )
                SELECT guild_id, user_id, pathway_id, sequence_num, digestion, materials, updated_at
                FROM user_pathways
                WHERE pathway_id IS NOT NULL AND sequence_num IS NOT NULL
                """
            )
            cccd_cols = {r["name"] for r in conn.execute("PRAGMA table_info(cccd_loans)").fetchall()}
            if "lender_id" not in cccd_cols:
                conn.execute("ALTER TABLE cccd_loans ADD COLUMN lender_id TEXT")
            if "loan_kind" not in cccd_cols:
                conn.execute("ALTER TABLE cccd_loans ADD COLUMN loan_kind TEXT NOT NULL DEFAULT 'house'")
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(shop_items)").fetchall()}
            if "effect_code" not in cols:
                conn.execute("ALTER TABLE shop_items ADD COLUMN effect_code TEXT")
            if "effect_meta" not in cols:
                conn.execute("ALTER TABLE shop_items ADD COLUMN effect_meta TEXT")
            # One-time rename/price sync for previously seeded mute_special_30m item
            conn.execute(
                """
                UPDATE shop_items
                SET name = 'Gô bồ ban', price = 20000
                WHERE effect_code = 'mute_special_30m' AND name = 'Vé Câm Nín 30 Phút'
                """
            )
            self._sync_legacy_default_shop_descriptions(conn)

    @staticmethod
    def _sync_legacy_default_shop_descriptions(conn: sqlite3.Connection, guild_id: str | None = None) -> None:
        """Update untouched legacy default descriptions to current defaults while preserving admin edits."""
        current_defaults = {entry["effect_code"]: entry["description"] for entry in DEFAULT_SHOP_CATALOG}
        for code, legacy_descs in LEGACY_DEFAULT_SHOP_DESCRIPTIONS.items():
            new_desc = current_defaults.get(code)
            if not new_desc or not legacy_descs:
                continue
            placeholders = ", ".join("?" for _ in legacy_descs)
            if guild_id is not None:
                conn.execute(
                    f"UPDATE shop_items SET description = ? WHERE guild_id = ? AND effect_code = ? AND description IN ({placeholders})",
                    (new_desc, guild_id, code, *legacy_descs),
                )
            else:
                conn.execute(
                    f"UPDATE shop_items SET description = ? WHERE effect_code = ? AND description IN ({placeholders})",
                    (new_desc, code, *legacy_descs),
                )

    def _ensure_wallet_row(self, conn: sqlite3.Connection, gid: str, uid: str, now: int) -> sqlite3.Row:
        row = conn.execute(
            "SELECT * FROM wallets WHERE guild_id = ? AND user_id = ?",
            (gid, uid),
        ).fetchone()
        if row is None:
            conn.execute(
                """
                INSERT INTO wallets (guild_id, user_id, created_at, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (gid, uid, now, now),
            )
            row = conn.execute(
                "SELECT * FROM wallets WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
        return row

    def _insert_tx(
        self,
        conn: sqlite3.Connection,
        *,
        gid: str,
        uid: str,
        delta: int,
        balance_after: int,
        tx_type: str,
        source: str,
        counterparty_id: str | None = None,
        meta: dict[str, Any] | None = None,
        now: int,
    ) -> int:
        meta_str = json.dumps(meta, ensure_ascii=False, default=str) if meta else None
        cur = conn.execute(
            """
            INSERT INTO transactions (
                guild_id, user_id, delta, balance_after, tx_type, source,
                counterparty_id, meta_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (gid, uid, int(delta), int(balance_after), tx_type, source, counterparty_id, meta_str, now),
        )
        return int(cur.lastrowid or 0)

    @staticmethod
    def _row_to_wallet(row: sqlite3.Row | None, guild_id: str, user_id: str) -> dict[str, Any]:
        if row is None:
            return {
                "guild_id": guild_id,
                "user_id": user_id,
                "balance": 0,
                "bank": 0,
                "net_worth": 0,
                "total_earned_activity": 0,
                "total_earned_games": 0,
                "total_wagered": 0,
                "total_won": 0,
                "total_lost": 0,
                "casino_net": 0,
                "games_played": 0,
                "games_won": 0,
                "win_rate": 0.0,
                "daily_streak": 0,
                "last_daily_date": None,
                "last_work_ts": 0,
                "last_rob_ts": 0,
                "last_tromcccd_ts": 0,
                "last_alias_ts": 0,
                "last_bank_withdraw_ts": 0,
            }
        bal = int(row["balance"])
        bank = int(row["bank"])
        played = int(row["games_played"])
        won_cnt = int(row["games_won"])
        total_won = int(row["total_won"])
        total_wagered = int(row["total_wagered"])
        keys = row.keys()
        return {
            "guild_id": row["guild_id"],
            "user_id": row["user_id"],
            "balance": bal,
            "bank": bank,
            "net_worth": bal + bank,
            "total_earned_activity": int(row["total_earned_activity"]),
            "total_earned_games": int(row["total_earned_games"]),
            "total_wagered": total_wagered,
            "total_won": total_won,
            "total_lost": int(row["total_lost"]),
            "casino_net": total_won - total_wagered,
            "games_played": played,
            "games_won": won_cnt,
            "win_rate": round((won_cnt / played) * 100.0, 1) if played > 0 else 0.0,
            "daily_streak": int(row["daily_streak"]),
            "last_daily_date": row["last_daily_date"],
            "last_work_ts": int(row["last_work_ts"]),
            "last_rob_ts": int(row["last_rob_ts"]),
            "last_tromcccd_ts": int(row["last_tromcccd_ts"]),
            "last_alias_ts": int(row["last_alias_ts"]),
            "last_bank_withdraw_ts": int(row["last_bank_withdraw_ts"]) if "last_bank_withdraw_ts" in keys else 0,
        }

    # --- Cooldown reminders ---

    def get_reminders(self, guild_id: int, user_id: int) -> set[str]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT command FROM cooldown_reminders WHERE guild_id = ? AND user_id = ?",
                (str(guild_id), str(user_id)),
            )
            return {row["command"] for row in rows}

    def set_reminder(self, guild_id: int, user_id: int, command: str, enabled: bool) -> None:
        gid, uid = str(guild_id), str(user_id)
        column = REMINDER_COLUMNS[command]
        with self._lock, self._connect(write=True) as conn:
            if not enabled:
                conn.execute(
                    "DELETE FROM cooldown_reminders WHERE guild_id = ? AND user_id = ? AND command = ?",
                    (gid, uid, command),
                )
                return
            # Include an active cooldown, but never send a catch-up DM for an old action.
            now = int(time.time())
            row = conn.execute(
                f"SELECT {column} FROM wallets WHERE guild_id = ? AND user_id = ?", (gid, uid)
            ).fetchone()
            last = int(row[column]) if row else 0
            mods = {}
            story_mods = None
            if last and command != "id steal":
                if config.is_feature_enabled("cultivation", True):
                    mods = self._compute_modifiers_locked(conn, gid, uid, now)
                if command == "work" and config.is_feature_enabled("stories", True):
                    story_mods = self._get_story_modifiers_locked(conn, gid, uid)
            seen = last if last + command_cooldown_seconds(command, mods, story_mods=story_mods) <= now else 0
            conn.execute(
                "INSERT OR IGNORE INTO cooldown_reminders (guild_id, user_id, command, notified_ts) VALUES (?, ?, ?, ?)",
                (gid, uid, command, seen),
            )

    def due_reminders(self) -> list[tuple[int, int, str, int]]:
        now = int(time.time())
        cultivation = config.is_feature_enabled("cultivation", True)
        stories_enabled = config.is_feature_enabled("stories", True)
        rob_enabled = config.get_nested("ECONOMY_CONFIG.rob_enabled", True)
        due = []
        with self._lock, self._connect() as conn:
            for command, column in REMINDER_COLUMNS.items():
                if command == "rob" and not rob_enabled:
                    continue
                rows = conn.execute(
                    f"""
                    SELECT r.guild_id, r.user_id, w.{column} AS last_ts
                    FROM cooldown_reminders r JOIN wallets w USING (guild_id, user_id)
                    WHERE r.command = ? AND w.{column} > r.notified_ts AND w.{column} <= ?
                    """,
                    (command, now - 60),
                )
                for row in rows:
                    gid, uid, last = row["guild_id"], row["user_id"], row["last_ts"]
                    mods = {}
                    story_mods = None
                    if cultivation and command != "id steal":
                        mods = self._compute_modifiers_locked(conn, gid, uid, now)
                    if stories_enabled and command == "work":
                        story_mods = self._get_story_modifiers_locked(conn, gid, uid)
                    if last + command_cooldown_seconds(command, mods, story_mods=story_mods) <= now:
                        due.append((int(gid), int(uid), command, last))
        return due

    def claim_reminder(self, guild_id: int, user_id: int, command: str, last: int) -> bool:
        """Claim once, provided the player hasn't disabled, reset or reused the command."""
        column = REMINDER_COLUMNS[command]
        with self._lock, self._connect(write=True) as conn:
            result = conn.execute(
                f"""
                UPDATE cooldown_reminders SET notified_ts = ?
                WHERE guild_id = ? AND user_id = ? AND command = ? AND notified_ts < ?
                AND EXISTS (
                    SELECT 1 FROM wallets w WHERE w.guild_id = cooldown_reminders.guild_id
                    AND w.user_id = cooldown_reminders.user_id AND w.{column} = ?
                )
                """,
                (last, str(guild_id), str(user_id), command, last, last),
            )
            return result.rowcount == 1

    # --- Wallet Reads ---

    def get_wallet(self, guild_id: int | str, user_id: int | str) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        with self._lock, self._connect(write=False) as conn:
            row = conn.execute(
                "SELECT * FROM wallets WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
            return self._row_to_wallet(row, gid, uid)

    def get_user_rank(self, guild_id: int | str, user_id: int | str) -> int | None:
        gid, uid = str(guild_id), str(user_id)
        with self._lock, self._connect(write=False) as conn:
            row = conn.execute(
                "SELECT balance + bank AS nw FROM wallets WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
            if row is None:
                return None
            nw = int(row["nw"])
            higher = int(
                conn.execute(
                    "SELECT COUNT(*) FROM wallets WHERE guild_id = ? AND (balance + bank) > ?",
                    (gid, nw),
                ).fetchone()[0]
            )
            return higher + 1

    # --- Atomic Core Mutations ---

    def credit(
        self,
        guild_id: int | str,
        user_id: int | str,
        amount: int,
        *,
        tx_type: str = "reward",
        source: str = "system",
        is_activity: bool = False,
        counterparty_id: int | str | None = None,
        meta: dict[str, Any] | None = None,
        record_tx: bool = True,
    ) -> dict[str, Any]:
        amt = int(amount)
        if amt <= 0:
            raise ValueError("Số tiền cộng phải lớn hơn 0.")
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())

        with self._lock, self._connect(write=True) as conn:
            row = self._ensure_wallet_row(conn, gid, uid, now)
            new_bal = int(row["balance"]) + amt
            act_delta = amt if is_activity else 0
            conn.execute(
                """
                UPDATE wallets
                SET balance = ?, total_earned_activity = total_earned_activity + ?, updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (new_bal, act_delta, now, gid, uid),
            )
            if record_tx:
                self._insert_tx(
                    conn,
                    gid=gid,
                    uid=uid,
                    delta=amt,
                    balance_after=new_bal,
                    tx_type=tx_type,
                    source=source,
                    counterparty_id=str(counterparty_id) if counterparty_id is not None else None,
                    meta=meta,
                    now=now,
                )
            self._apply_cccd_garnish_locked(conn, gid, uid, amt, new_bal, now)
            updated = conn.execute(
                "SELECT * FROM wallets WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
            return self._row_to_wallet(updated, gid, uid)

    def debit(
        self,
        guild_id: int | str,
        user_id: int | str,
        amount: int,
        *,
        tx_type: str = "spend",
        source: str = "system",
        counterparty_id: int | str | None = None,
        meta: dict[str, Any] | None = None,
        allow_clamp: bool = False,
    ) -> dict[str, Any]:
        amt = int(amount)
        if amt <= 0:
            raise ValueError("Số tiền trừ phải lớn hơn 0.")
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())

        with self._lock, self._connect(write=True) as conn:
            row = self._ensure_wallet_row(conn, gid, uid, now)
            bal = int(row["balance"])
            if bal < amt:
                if allow_clamp:
                    amt = bal
                else:
                    raise InsufficientFundsError(bal, amt)
            new_bal = bal - amt
            conn.execute(
                "UPDATE wallets SET balance = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (new_bal, now, gid, uid),
            )
            if amt > 0:
                self._insert_tx(
                    conn,
                    gid=gid,
                    uid=uid,
                    delta=-amt,
                    balance_after=new_bal,
                    tx_type=tx_type,
                    source=source,
                    counterparty_id=str(counterparty_id) if counterparty_id is not None else None,
                    meta=meta,
                    now=now,
                )
            updated = conn.execute(
                "SELECT * FROM wallets WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
            return self._row_to_wallet(updated, gid, uid)

    def set_balance(
        self,
        guild_id: int | str,
        user_id: int | str,
        new_balance: int,
        *,
        source: str = "admin_set",
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        nb = max(0, int(new_balance))
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self._lock, self._connect(write=True) as conn:
            row = self._ensure_wallet_row(conn, gid, uid, now)
            old_bal = int(row["balance"])
            delta = nb - old_bal
            conn.execute(
                "UPDATE wallets SET balance = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (nb, now, gid, uid),
            )
            self._insert_tx(
                conn,
                gid=gid,
                uid=uid,
                delta=delta,
                balance_after=nb,
                tx_type="admin_adjust",
                source=source,
                meta={"old_balance": old_bal, "new_balance": nb, **(meta or {})},
                now=now,
            )
            updated = conn.execute(
                "SELECT * FROM wallets WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
            return self._row_to_wallet(updated, gid, uid)

    def reset_wallet(
        self,
        guild_id: int | str,
        user_id: int | str,
        *,
        source: str = "admin_reset",
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self._lock, self._connect(write=True) as conn:
            row = self._ensure_wallet_row(conn, gid, uid, now)
            old_total = int(row["balance"]) + int(row["bank"])
            conn.execute(
                """
                UPDATE wallets
                SET balance = 0, bank = 0, daily_streak = 0, last_daily_date = NULL,
                    last_work_ts = 0, last_rob_ts = 0, updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (now, gid, uid),
            )
            self._insert_tx(
                conn,
                gid=gid,
                uid=uid,
                delta=-old_total,
                balance_after=0,
                tx_type="admin_adjust",
                source=source,
                meta={"old_net_worth": old_total, **(meta or {})},
                now=now,
            )
            updated = conn.execute(
                "SELECT * FROM wallets WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
            return self._row_to_wallet(updated, gid, uid)

    def transfer(
        self,
        guild_id: int | str,
        from_user_id: int | str,
        to_user_id: int | str,
        amount: int,
        *,
        tax_pct: int = 0,
    ) -> dict[str, Any]:
        amt = int(amount)
        if amt <= 0:
            raise ValueError("Số tiền chuyển phải lớn hơn 0.")
        gid = str(guild_id)
        fid, tid = str(from_user_id), str(to_user_id)
        if fid == tid:
            raise EconomyError("Không thể chuyển tiền cho chính mình.")
        tax = (amt * max(0, min(30, int(tax_pct)))) // 100
        received = amt - tax
        if received <= 0:
            raise EconomyError("Số tiền sau thuế phải lớn hơn 0.")
        now = int(time.time())

        with self._lock, self._connect(write=True) as conn:
            sender = self._ensure_wallet_row(conn, gid, fid, now)
            receiver = self._ensure_wallet_row(conn, gid, tid, now)
            s_bal = int(sender["balance"])
            if s_bal < amt:
                raise InsufficientFundsError(s_bal, amt)

            new_s_bal = s_bal - amt
            new_r_bal = int(receiver["balance"]) + received
            conn.execute(
                "UPDATE wallets SET balance = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (new_s_bal, now, gid, fid),
            )
            conn.execute(
                "UPDATE wallets SET balance = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (new_r_bal, now, gid, tid),
            )
            self._insert_tx(
                conn,
                gid=gid,
                uid=fid,
                delta=-amt,
                balance_after=new_s_bal,
                tx_type="transfer_out",
                source="pay",
                counterparty_id=tid,
                meta={"gross": amt, "tax": tax, "received": received},
                now=now,
            )
            self._insert_tx(
                conn,
                gid=gid,
                uid=tid,
                delta=received,
                balance_after=new_r_bal,
                tx_type="transfer_in",
                source="pay",
                counterparty_id=fid,
                meta={"gross": amt, "tax": tax, "received": received},
                now=now,
            )
            garnish = self._apply_cccd_garnish_locked(conn, gid, tid, received, new_r_bal, now)
            return {
                "amount": amt,
                "tax": tax,
                "received": received,
                "receiver_garnished": garnish["garnished"],
                "receiver_debt_remaining": garnish["debt_remaining"],
                "sender_balance": new_s_bal,
                "receiver_balance": new_r_bal,
            }

    def bank_move(
        self,
        guild_id: int | str,
        user_id: int | str,
        amount: int,
        *,
        direction: str,
        max_bank: int = 0,
        max_bank_pct: int = 0,
        safe_floor: int = 500,
        withdraw_fee_pct: int = 0,
        withdraw_cooldown_sec: int = 0,
    ) -> dict[str, Any]:
        amt = int(amount)
        if amt <= 0:
            raise ValueError("Số tiền phải lớn hơn 0.")
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())

        with self._lock, self._connect(write=True) as conn:
            row = self._ensure_wallet_row(conn, gid, uid, now)
            bal = int(row["balance"])
            bank = int(row["bank"])
            keys = row.keys()
            last_wd = int(row["last_bank_withdraw_ts"]) if "last_bank_withdraw_ts" in keys else 0

            fee = 0
            received = amt
            eff_fee_pct = 0
            next_wd_ts = 0

            if direction == "deposit":
                # Kỳ Quan Thứ 8: chốt lãi đã tích lũy trước khi gửi, reset đồng hồ 24h và hoàn phần vượt cap gốc
                mods = self._compute_modifiers_locked(conn, gid, uid, now) if config.is_feature_enabled("cultivation", True) else {}
                interest_earned = 0
                if mods.get("has_bank_interest"):
                    interest_earned = self._settle_bank_interest_locked(conn, gid, uid, mods, now)
                    if interest_earned > 0:
                        refreshed = conn.execute(
                            "SELECT balance, bank FROM wallets WHERE guild_id = ? AND user_id = ?",
                            (gid, uid),
                        ).fetchone()
                        bal = int(refreshed["balance"])
                        bank = int(refreshed["bank"])

                if bal < amt:
                    raise InsufficientFundsError(bal, amt, f"Ví không đủ tiền để gửi (hiện có {bal:,}).")
                cap = compute_effective_bank_cap(
                    bal + bank,
                    max_bank_balance=max_bank,
                    max_bank_pct=max_bank_pct,
                    safe_floor=safe_floor,
                )
                if cap > 0:
                    remaining = max(0, cap - bank)
                    if remaining <= 0:
                        pct_hint = f" ({int(max_bank_pct)}% tổng tài sản)" if int(max_bank_pct or 0) > 0 else ""
                        raise EconomyError(f"Ngân hàng của bạn đã đạt mức tối đa ({cap:,}{pct_hint}). Không thể gửi thêm!")
                    if bank + amt > cap:
                        pct_hint = f" ({int(max_bank_pct)}% tổng tài sản)" if int(max_bank_pct or 0) > 0 else ""
                        raise EconomyError(
                            f"Số tiền gửi vượt quá giới hạn Ngân hàng ({cap:,}{pct_hint}). Bạn chỉ có thể gửi thêm tối đa {remaining:,}."
                        )
                new_bal = bal - amt
                new_bank = bank + amt
                excess_refunded = 0
                if mods.get("has_bank_interest"):
                    p_cap = int(mods.get("bank_interest_principal_cap", 300000) or 300000)
                    if p_cap > 0 and new_bank > p_cap:
                        excess_refunded = new_bank - p_cap
                        new_bank = p_cap
                        new_bal += excess_refunded
                new_wd_ts = last_wd
            elif direction == "withdraw":
                mods = self._compute_modifiers_locked(conn, gid, uid, now) if config.is_feature_enabled("cultivation", True) else {}
                interest_earned = 0
                excess_refunded = 0
                if mods.get("has_bank_interest"):
                    interest_earned = self._settle_bank_interest_locked(conn, gid, uid, mods, now)
                    if interest_earned > 0:
                        refreshed = conn.execute(
                            "SELECT balance, bank FROM wallets WHERE guild_id = ? AND user_id = ?",
                            (gid, uid),
                        ).fetchone()
                        bal = int(refreshed["balance"])
                        bank = int(refreshed["bank"])
                wd_cd = max(0, int(withdraw_cooldown_sec or 0))
                if wd_cd > 0 and last_wd > 0 and (now - last_wd) < wd_cd:
                    raise CooldownError(wd_cd - (now - last_wd))
                if bank < amt:
                    raise InsufficientFundsError(bank, amt, f"Ngân hàng không đủ tiền để rút (hiện có {bank:,}).")
                eff_fee_pct = max(0, min(25, int(withdraw_fee_pct or 0)))
                fee = (amt * eff_fee_pct) // 100
                if fee >= amt:
                    fee = amt - 1
                received = amt - fee
                new_bal = bal + received
                new_bank = bank - amt
                new_wd_ts = now
                next_wd_ts = (now + wd_cd) if wd_cd > 0 else 0
            else:
                raise ValueError("direction phải là 'deposit' hoặc 'withdraw'.")

            if direction == "deposit" and mods.get("has_bank_interest"):
                conn.execute(
                    "UPDATE wallets SET balance = ?, bank = ?, last_bank_withdraw_ts = ?, bank_interest_reset_ts = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (new_bal, new_bank, new_wd_ts, now, now, gid, uid),
                )
            else:
                conn.execute(
                    "UPDATE wallets SET balance = ?, bank = ?, last_bank_withdraw_ts = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (new_bal, new_bank, new_wd_ts, now, gid, uid),
                )
            self._insert_tx(
                conn,
                gid=gid,
                uid=uid,
                delta=-amt if direction == "deposit" else received,
                balance_after=new_bal,
                tx_type=f"bank_{direction}",
                source="bank",
                meta={"bank_after": new_bank, "gross": amt, "fee": fee, "fee_pct": eff_fee_pct}
                if direction == "withdraw"
                else {"bank_after": new_bank, "excess_refunded": excess_refunded},
                now=now,
            )
            updated = conn.execute(
                "SELECT * FROM wallets WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
            res = self._row_to_wallet(updated, gid, uid)
            res["fee"] = fee
            res["fee_pct"] = eff_fee_pct
            res["received"] = received
            res["next_withdraw_ts"] = next_wd_ts
            res["interest_earned"] = interest_earned
            res["excess_refunded"] = excess_refunded
            return res

    # --- Internal Locked Buff & Effect Helpers ---

    def _consume_inventory_by_effect_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        effect_code: str,
    ) -> dict[str, Any] | None:
        row = conn.execute(
            """
            SELECT ui.item_id, ui.quantity, si.name, si.effect_code, si.effect_meta
            FROM user_inventory ui
            JOIN shop_items si ON si.id = ui.item_id
            WHERE ui.guild_id = ? AND ui.user_id = ? AND ui.quantity > 0 AND si.effect_code = ?
            ORDER BY ui.item_id ASC
            LIMIT 1
            """,
            (gid, uid, effect_code),
        ).fetchone()
        if row is None:
            return None
        item_id = int(row["item_id"])
        qty = int(row["quantity"])
        if qty <= 1:
            conn.execute(
                "DELETE FROM user_inventory WHERE guild_id = ? AND user_id = ? AND item_id = ?",
                (gid, uid, item_id),
            )
        else:
            conn.execute(
                "UPDATE user_inventory SET quantity = quantity - 1 WHERE guild_id = ? AND user_id = ? AND item_id = ?",
                (gid, uid, item_id),
            )
        meta = {}
        if row["effect_meta"]:
            try:
                meta = json.loads(row["effect_meta"])
            except Exception:
                meta = {}
        return {
            "item_id": item_id,
            "name": row["name"],
            "effect_code": row["effect_code"],
            "effect_meta": meta,
            "remaining_qty": max(0, qty - 1),
        }

    def _restore_inventory_item_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        item_id: int,
        now: int,
    ) -> None:
        conn.execute(
            """
            INSERT INTO user_inventory (guild_id, user_id, item_id, quantity, acquired_at)
            VALUES (?, ?, ?, 1, ?)
            ON CONFLICT(guild_id, user_id, item_id)
            DO UPDATE SET quantity = quantity + 1, acquired_at = excluded.acquired_at
            """,
            (gid, uid, int(item_id), now),
        )

    def _invalidate_mod_cache(self, gid: str, uid: str) -> None:
        self._mod_cache.pop((gid, uid), None)

    def _ensure_cultivation_row(self, conn: sqlite3.Connection, gid: str, uid: str, now: int) -> sqlite3.Row:
        row = conn.execute(
            "SELECT * FROM user_cultivation WHERE guild_id = ? AND user_id = ?",
            (gid, uid),
        ).fetchone()
        if row is None:
            conn.execute(
                """
                INSERT INTO user_cultivation (guild_id, user_id, created_at, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (gid, uid, now, now),
            )
            row = conn.execute(
                "SELECT * FROM user_cultivation WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
        return row

    def _get_active_destiny_codes_locked(self, conn: sqlite3.Connection, gid: str, uid: str, now: int) -> list[str]:
        rows = conn.execute(
            """
            SELECT destiny_code, expires_at
            FROM user_destinies
            WHERE guild_id = ? AND user_id = ?
              AND layer IN ('innate', 'breakthrough', 'acquired')
              AND (expires_at = 0 OR expires_at > ?)
            ORDER BY layer ASC, slot_idx ASC, id ASC
            """,
            (gid, uid, now),
        ).fetchall()
        return [r["destiny_code"] for r in rows]

    def _compute_modifiers_locked(self, conn: sqlite3.Connection, gid: str, uid: str, now: int) -> dict[str, Any]:
        codes = self._get_active_destiny_codes_locked(conn, gid, uid, now)
        innate_amp_pct = 0
        if config.is_feature_enabled("stories", True):
            s_mods = self._get_story_modifiers_locked(conn, gid, uid)
            innate_amp_pct = int(s_mods.get("innate_amp_pct", 0) or 0)
        return compute_modifiers(codes, innate_amp_pct=innate_amp_pct)

    def _get_effective_pathway_effects_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
    ) -> dict[str, float]:
        row = conn.execute(
            "SELECT pathway_id, sequence_num FROM user_pathways WHERE guild_id = ? AND user_id = ?",
            (gid, uid),
        ).fetchone()
        pid = row["pathway_id"] if row is not None else None
        seq = int(row["sequence_num"]) if (row is not None and row["sequence_num"] is not None) else None
        has_all_seq3 = False
        if config.is_feature_enabled("stories", True):
            st = conn.execute(
                "SELECT tier FROM user_stories WHERE guild_id = ? AND user_id = ? AND story_id = 'chan_vuong_van_loi'",
                (gid, uid),
            ).fetchone()
            if st is not None and int(st["tier"]) >= 5:
                has_all_seq3 = True
        return aggregate_pathway_effects(pid, seq, has_all_paths_seq3=has_all_seq3)

    def get_effective_pathway_effects(self, guild_id: int | str, user_id: int | str) -> dict[str, float]:
        """Trả về tổng hiệu ứng Con Đường đang kích hoạt (gộp Chân Vương Của Vạn Lối nếu có)."""
        gid, uid = str(guild_id), str(user_id)
        with self._lock, self._connect(write=False) as conn:
            return self._get_effective_pathway_effects_locked(conn, gid, uid)

    def _get_iron_shoe_stacks_locked(self, conn: sqlite3.Connection, gid: str, uid: str, now: int) -> int:
        row = self._ensure_wallet_row(conn, gid, uid, now)
        today_vn = self._today_vn(now)
        if str(row["iron_shoe_date"] or "") != today_vn:
            return 0
        return max(0, min(35, int(row["iron_shoe_stacks"] or 0)))

    def get_iron_shoe_stacks(self, guild_id: int | str, user_id: int | str) -> int:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self._lock, self._connect(write=True) as conn:
            return self._get_iron_shoe_stacks_locked(conn, gid, uid, now)

    def _increment_iron_shoe_locked(self, conn: sqlite3.Connection, gid: str, uid: str, now: int, cap: int = 35) -> int:
        cur = self._get_iron_shoe_stacks_locked(conn, gid, uid, now)
        new_val = min(max(1, int(cap)), cur + 1)
        today_vn = self._today_vn(now)
        conn.execute(
            "UPDATE wallets SET iron_shoe_date = ?, iron_shoe_stacks = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
            (today_vn, new_val, now, gid, uid),
        )
        return new_val

    def _settle_bank_interest_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        mods: dict[str, Any],
        now: int,
    ) -> int:
        """Tính & cộng lãi ngân hàng 5%/24h (cap 15,000/24h, cap gốc 300,000) cho Kỳ Quan Thứ 8."""
        if not mods.get("has_bank_interest"):
            return 0
        row = self._ensure_wallet_row(conn, gid, uid, now)
        bank = int(row["bank"])
        reset_ts = int(row["bank_interest_reset_ts"] or 0)
        if bank <= 0:
            if reset_ts == 0:
                conn.execute(
                    "UPDATE wallets SET bank_interest_reset_ts = ? WHERE guild_id = ? AND user_id = ?",
                    (now, gid, uid),
                )
            return 0
        if reset_ts <= 0:
            conn.execute(
                "UPDATE wallets SET bank_interest_reset_ts = ? WHERE guild_id = ? AND user_id = ?",
                (now, gid, uid),
            )
            return 0
        elapsed = now - reset_ts
        cycles = elapsed // 86400
        if cycles <= 0:
            return 0
        pct = max(1, int(mods.get("bank_interest_pct", 5) or 5))
        cap_per_day = max(1, int(mods.get("bank_interest_cap", 15000) or 15000))
        principal_cap = max(1, int(mods.get("bank_interest_principal_cap", 300000) or 300000))
        total_interest = 0
        cur_bank = bank
        for _ in range(min(cycles, 30)):
            eff_principal = min(cur_bank, principal_cap)
            day_gain = min(cap_per_day, int(round(eff_principal * (pct / 100.0))))
            if day_gain <= 0:
                break
            total_interest += day_gain
            cur_bank += day_gain
        if total_interest > 0:
            new_reset_ts = reset_ts + cycles * 86400
            conn.execute(
                "UPDATE wallets SET bank = ?, bank_interest_reset_ts = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (cur_bank, new_reset_ts, now, gid, uid),
            )
            self._insert_tx(
                conn,
                gid=gid,
                uid=uid,
                delta=total_interest,
                balance_after=int(row["balance"]),
                tx_type="bank_interest",
                source="ky_quan_thu_8",
                meta={"cycles": cycles, "bank_after": cur_bank},
                now=now,
            )
        return total_interest

    def settle_bank_interest(self, guild_id: int | str, user_id: int | str, *, now_override: int | None = None) -> int:
        gid, uid = str(guild_id), str(user_id)
        now = int(now_override) if now_override is not None else int(time.time())
        with self._lock, self._connect(write=True) as conn:
            mods = self._compute_modifiers_locked(conn, gid, uid, now)
            return self._settle_bank_interest_locked(conn, gid, uid, mods, now)

    def _has_recent_rob_pair_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        robber_id: str,
        target_id: str,
        now: int,
        window_sec: int = 21600,
    ) -> bool:
        """Chống thông đồng in tiền giữa cặp A-B trong 6 giờ gần nhất."""
        cutoff = now - max(60, int(window_sec))
        row = conn.execute(
            """
            SELECT 1 FROM transactions
            WHERE guild_id = ? AND tx_type IN ('rob_win', 'id_steal_pawn')
              AND created_at >= ?
              AND ((user_id = ? AND counterparty_id = ?) OR (user_id = ? AND counterparty_id = ?))
            LIMIT 1
            """,
            (gid, cutoff, robber_id, target_id, target_id, robber_id),
        ).fetchone()
        return row is not None

    def _check_innate_story_unlock_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        now: int,
    ) -> list[dict[str, Any]]:
        """Kiểm tra điều kiện mở Câu Chuyện Tài Lộc Quá Lớn (3 Tiên Thiên Cam+ hoặc Đỏ)."""
        if not config.is_feature_enabled("stories", True):
            return []
        rows = conn.execute(
            "SELECT rarity FROM user_destinies WHERE guild_id = ? AND user_id = ? AND layer = 'innate'",
            (gid, uid),
        ).fetchall()
        if len(rows) < 3:
            return []
        rarities = [str(r["rarity"]) for r in rows]
        story_cfg = self._story_cfg()
        unlocks: list[dict[str, Any]] = []
        if all(r == "red" for r in rarities):
            u = self._try_unlock_story_locked(conn, gid, uid, "tai_loc_qua_lon", 2, story_cfg, now)
            if u is not None:
                unlocks.append(u)
        elif all(r in ("orange", "red") for r in rarities):
            u = self._try_unlock_story_locked(conn, gid, uid, "tai_loc_qua_lon", 1, story_cfg, now)
            if u is not None:
                unlocks.append(u)
        return unlocks

    def _track_pve_bach_chien_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        *,
        won: bool,
        net_loss: bool,
        now: int,
    ) -> bool:
        """Track PvE win streak; grants +500 coin & +200 Tu Vi on 3 wins for Bách Chiến Bất Bại (6h cd)."""
        if not config.is_feature_enabled("cultivation", True):
            return False
        mods = self._compute_modifiers_locked(conn, gid, uid, now)
        if not mods.get("has_bach_chien"):
            return False
        c_row = self._ensure_cultivation_row(conn, gid, uid, now)
        if not won:
            if net_loss and int(c_row["pve_win_streak"]) != 0:
                conn.execute(
                    "UPDATE user_cultivation SET pve_win_streak = 0, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (now, gid, uid),
                )
            return False

        streak = int(c_row["pve_win_streak"]) + 1
        cd_ts = int(c_row["pve_streak_cd_ts"])
        if streak >= 3 and (now - cd_ts) >= 21600:
            w_row = self._ensure_wallet_row(conn, gid, uid, now)
            new_bal = int(w_row["balance"]) + 500
            conn.execute(
                "UPDATE wallets SET balance = ?, total_earned_games = total_earned_games + 500, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (new_bal, now, gid, uid),
            )
            self._insert_tx(
                conn,
                gid=gid,
                uid=uid,
                delta=500,
                balance_after=new_bal,
                tx_type="destiny_bonus",
                source="bach_chien_bat_bai",
                meta={"exp": 200},
                now=now,
            )
            conn.execute(
                """
                UPDATE user_cultivation
                SET exp = exp + 200, pve_win_streak = 0, pve_streak_cd_ts = ?, updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (now, now, gid, uid),
            )
            return True

        conn.execute(
            "UPDATE user_cultivation SET pve_win_streak = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
            (streak, now, gid, uid),
        )
        return False

    def _apply_pve_insurance_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        wager: int,
        payout: int,
        game_type: str,
        now: int,
    ) -> tuple[int, str | None]:
        """Auto-apply Shop PvE Insurance + Destiny PvE cashback & daily Nghịch Thiên Chuyển Vận."""
        loss = max(0, int(wager) - int(payout))
        if loss <= 0 or wager <= 0:
            return 0, None

        labels: list[str] = []
        shop_pct = 0
        shop_cap = 5000
        dest_pct = 0
        dest_cap = 0

        buff = conn.execute(
            "SELECT expires_at, meta_json FROM user_buffs WHERE guild_id = ? AND user_id = ? AND buff_type = 'casino_insurance_24h'",
            (gid, uid),
        ).fetchone()
        if buff is not None and int(buff["expires_at"]) > now:
            shop_pct += 25
            labels.append("Bảo Hiểm 24h (25%)")
        else:
            consumed = self._consume_inventory_by_effect_locked(conn, gid, uid, "casino_insurance")
            if consumed is not None:
                meta = consumed.get("effect_meta") or {}
                pct = int(meta.get("refund_pct", 35))
                shop_cap = int(meta.get("cap", 5000))
                shop_pct += pct
                labels.append(f"Bảo Hiểm 1 ván ({pct}%)")

        reversal_refund = 0
        if config.is_feature_enabled("cultivation", True):
            mods = self._compute_modifiers_locked(conn, gid, uid, now)
            dest_pct = int(mods.get("pve_cashback_pct", 0))
            if dest_pct > 0:
                dest_cap = int(mods.get("pve_cashback_cap", 0)) or 3000
                labels.append(f"Khí Vận (+{dest_pct}%)")

            if mods.get("has_daily_reversal") and loss >= 1000:
                today_str = datetime.now(VN_TZ).strftime("%Y-%m-%d")
                c_row = self._ensure_cultivation_row(conn, gid, uid, now)
                if c_row["daily_reversal_date"] != today_str:
                    reversal_refund = min(3000, max(1, (loss * 50) // 100))
                    conn.execute(
                        "UPDATE user_cultivation SET daily_reversal_date = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                        (today_str, now, gid, uid),
                    )
                    labels.append("Nghịch Thiên Chuyển Vận (50%)")

        eff_shop_pct = min(45, shop_pct)
        eff_dest_pct = max(0, min(45 - eff_shop_pct, dest_pct))
        shop_refund = min(shop_cap, max(1, (loss * eff_shop_pct) // 100)) if eff_shop_pct > 0 else 0
        dest_refund = min(dest_cap, max(1, (loss * eff_dest_pct) // 100)) if eff_dest_pct > 0 else 0
        combined_cap = max(shop_cap if eff_shop_pct > 0 else 0, dest_cap if eff_dest_pct > 0 else 0)
        pct_refund = min(combined_cap, shop_refund + dest_refund) if combined_cap > 0 else 0
        refund = min(loss, pct_refund + reversal_refund)

        if refund <= 0:
            return 0, None

        label = " + ".join(labels) if labels else "Bảo Hiểm Casino"
        wallet = self._ensure_wallet_row(conn, gid, uid, now)
        new_bal = int(wallet["balance"]) + refund
        conn.execute(
            "UPDATE wallets SET balance = ?, total_won = total_won + ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
            (new_bal, refund, now, gid, uid),
        )
        self._insert_tx(
            conn,
            gid=gid,
            uid=uid,
            delta=refund,
            balance_after=new_bal,
            tx_type="casino_insurance",
            source=game_type,
            meta={"loss": loss, "refund": refund, "label": label},
            now=now,
        )
        return refund, label

    # --- Internal Locked ORV Story Helpers ---

    @staticmethod
    def _story_cfg() -> dict[str, Any]:
        raw = config.get_setting("STORY_CONFIG", None)
        if isinstance(raw, dict):
            return raw
        return dict(config.DEFAULT_SETTINGS["STORY_CONFIG"])

    @staticmethod
    def _story_cfg_int(cfg: dict[str, Any], key: str) -> int:
        if key in cfg and cfg[key] is not None:
            return int(cfg[key])
        return int(config.DEFAULT_SETTINGS["STORY_CONFIG"][key])

    @staticmethod
    def _today_vn(now: int) -> str:
        return (_EPOCH_UTC + timedelta(seconds=int(now))).astimezone(VN_TZ).strftime("%Y-%m-%d")

    def _get_unlocked_story_tiers_locked(self, conn: sqlite3.Connection, gid: str, uid: str) -> dict[str, int]:
        rows = conn.execute(
            "SELECT story_id, tier FROM user_stories WHERE guild_id = ? AND user_id = ?",
            (gid, uid),
        ).fetchall()
        return {str(r["story_id"]): int(r["tier"]) for r in rows}

    def _get_story_modifiers_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        cfg: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        tiers = self._get_unlocked_story_tiers_locked(conn, gid, uid)
        pw_effects = self._get_effective_pathway_effects_locked(conn, gid, uid)
        story_amp = float(pw_effects.get("story_amp_pct", 0.0))
        return compute_story_modifiers(tiers, cfg or self._story_cfg(), story_amp_pct=story_amp)

    def _ensure_story_progress_row_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        now: int,
    ) -> sqlite3.Row:
        today_vn = self._today_vn(now)
        row = conn.execute(
            "SELECT * FROM user_story_progress WHERE guild_id = ? AND user_id = ?",
            (gid, uid),
        ).fetchone()
        if row is None:
            conn.execute(
                """
                INSERT INTO user_story_progress (guild_id, user_id, daily_date, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (gid, uid, today_vn, now),
            )
            row = conn.execute(
                "SELECT * FROM user_story_progress WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
        elif str(row["daily_date"] or "") != today_vn:
            conn.execute(
                """
                UPDATE user_story_progress
                SET daily_date = ?, daily_work_count = 0, daily_casino_bonus_used = 0, updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (today_vn, now, gid, uid),
            )
            row = conn.execute(
                "SELECT * FROM user_story_progress WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
        return row

    def _try_unlock_story_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        story_id: str,
        candidate_tier: int,
        cfg: dict[str, Any],
        now: int,
    ) -> dict[str, Any] | None:
        tier = int(candidate_tier)
        if tier <= 0:
            return None
        sdef = get_story_def(story_id)
        t_info = get_tier_info(tier)
        if sdef is None or t_info is None or tier not in sdef.available_tiers:
            return None

        row = conn.execute(
            "SELECT tier FROM user_stories WHERE guild_id = ? AND user_id = ? AND story_id = ?",
            (gid, uid, story_id),
        ).fetchone()
        old_tier = int(row["tier"]) if row is not None else 0
        if tier <= old_tier:
            return None

        if row is None:
            conn.execute(
                """
                INSERT INTO user_stories (guild_id, user_id, story_id, tier, unlocked_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (gid, uid, story_id, tier, now, now),
            )
        else:
            conn.execute(
                """
                UPDATE user_stories
                SET tier = ?, updated_at = ?
                WHERE guild_id = ? AND user_id = ? AND story_id = ?
                """,
                (tier, now, gid, uid, story_id),
            )
        self._invalidate_mod_cache(gid, uid)

        return {
            "story_id": story_id,
            "story_name": sdef.name,
            "old_tier": old_tier,
            "new_tier": tier,
            "tier_label": t_info["label"],
            "tier_tag": t_info["tag"],
            "tier_color": t_info["color"],
            "effect_text": format_story_effect(story_id, tier, cfg),
            "is_upgrade": old_tier > 0,
        }

    def _apply_story_pve_effects_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        *,
        wager: int,
        payout: int,
        won: bool,
        game_type: str,
        surrendered: bool = False,
        now: int,
        rng: random.Random | None = None,
    ) -> dict[str, Any]:
        """Apply already-unlocked ORV Story PvE win/loss buffs under daily cap before tracking unlocks."""
        empty = {
            "story_win_bonus": 0,
            "story_loss_save": 0,
            "story_cashback": 0,
            "story_daily_cap_hit": False,
            "skip_insurance": False,
        }
        if not config.is_feature_enabled("stories", True) or wager <= 0:
            return empty

        story_cfg = self._story_cfg()
        story_mods = self._get_story_modifiers_locked(conn, gid, uid, story_cfg)
        if int(story_mods.get("unlocked_count", 0)) <= 0:
            return empty

        daily_cap = max(0, int(story_mods.get("daily_casino_bonus_cap", 0)))

        # Win: Con Nguoi Cua Hien Gia (net profit bonus)
        if won and payout > wager:
            pct = max(0, int(story_mods.get("pve_win_profit_pct", 0)))
            cap = max(0, int(story_mods.get("pve_win_cap", 0)))
            if pct <= 0 or cap <= 0:
                return empty
            net_profit = payout - wager
            raw_bonus = int(round(net_profit * pct / 100.0))
            capped_bonus = min(raw_bonus, cap)
            if capped_bonus <= 0:
                return empty

            p_row = self._ensure_story_progress_row_locked(conn, gid, uid, now)
            daily_used = int(p_row["daily_casino_bonus_used"])
            daily_remaining = max(0, daily_cap - daily_used)
            bonus = min(capped_bonus, daily_remaining)
            daily_cap_hit = (bonus < capped_bonus) or (daily_cap > 0 and daily_used + bonus >= daily_cap)

            if bonus > 0:
                wallet = self._ensure_wallet_row(conn, gid, uid, now)
                new_bal = int(wallet["balance"]) + bonus
                conn.execute(
                    """
                    UPDATE wallets
                    SET balance = ?, total_won = total_won + ?, total_earned_games = total_earned_games + ?, updated_at = ?
                    WHERE guild_id = ? AND user_id = ?
                    """,
                    (new_bal, bonus, bonus, now, gid, uid),
                )
                self._insert_tx(
                    conn,
                    gid=gid,
                    uid=uid,
                    delta=bonus,
                    balance_after=new_bal,
                    tx_type="story_win_bonus",
                    source=game_type,
                    meta={"wager": wager, "net_profit": net_profit, "pct": pct, "cap": cap},
                    now=now,
                )
                conn.execute(
                    """
                    UPDATE user_story_progress
                    SET daily_casino_bonus_used = ?, updated_at = ?
                    WHERE guild_id = ? AND user_id = ?
                    """,
                    (daily_used + bonus, now, gid, uid),
                )
            return {
                "story_win_bonus": bonus,
                "story_loss_save": 0,
                "story_cashback": 0,
                "story_daily_cap_hit": daily_cap_hit,
                "skip_insurance": False,
            }

        # Loss: Step 1 Lie Eater save -> Step 2 Thuc Luc Toi Thuong cashback
        if not won and payout < wager and not surrendered:
            save_pct = max(0, int(story_mods.get("pve_save_chance_pct", 0)))
            save_cap = max(0, int(story_mods.get("pve_save_cap", 0)))
            cb_pct = max(0, int(story_mods.get("pve_cashback_pct", 0)))
            cb_cap = max(0, int(story_mods.get("pve_cashback_cap", 0)))
            if (save_pct <= 0 or save_cap <= 0) and (cb_pct <= 0 or cb_cap <= 0):
                return empty

            loss = wager - payout
            p_row = self._ensure_story_progress_row_locked(conn, gid, uid, now)
            daily_used = int(p_row["daily_casino_bonus_used"])
            daily_remaining = max(0, daily_cap - daily_used)
            r = rng or random

            save = 0
            cb = 0
            daily_cap_hit = False
            skip_insurance = False

            # Step 1: Lie Eater probabilistic loss nullification
            if save_pct > 0 and save_cap > 0 and (r.random() * 100.0) < float(save_pct):
                capped_save = min(loss, save_cap)
                if capped_save > 0:
                    save = min(capped_save, daily_remaining)
                    if save < capped_save or (daily_cap > 0 and daily_used + save >= daily_cap):
                        daily_cap_hit = True
                    if save > 0:
                        wallet = self._ensure_wallet_row(conn, gid, uid, now)
                        new_bal = int(wallet["balance"]) + save
                        conn.execute(
                            "UPDATE wallets SET balance = ?, total_won = total_won + ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                            (new_bal, save, now, gid, uid),
                        )
                        self._insert_tx(
                            conn,
                            gid=gid,
                            uid=uid,
                            delta=save,
                            balance_after=new_bal,
                            tx_type="story_loss_save",
                            source=game_type,
                            meta={"loss": loss, "save_pct": save_pct, "save_cap": save_cap},
                            now=now,
                        )
                        daily_used += save
                        daily_remaining = max(0, daily_cap - daily_used)
                        conn.execute(
                            """
                            UPDATE user_story_progress
                            SET daily_casino_bonus_used = ?, updated_at = ?
                            WHERE guild_id = ? AND user_id = ?
                            """,
                            (daily_used, now, gid, uid),
                        )
                    if save >= loss:
                        skip_insurance = True
                        return {
                            "story_win_bonus": 0,
                            "story_loss_save": save,
                            "story_cashback": 0,
                            "story_daily_cap_hit": daily_cap_hit,
                            "skip_insurance": skip_insurance,
                        }

            # Step 2: Thuc Luc Toi Thuong cashback on remaining loss
            rem_loss = loss - save
            if rem_loss > 0 and cb_pct > 0 and cb_cap > 0:
                raw_cb = max(1, (rem_loss * cb_pct) // 100)
                capped_cb = min(rem_loss, raw_cb, cb_cap)
                if capped_cb > 0:
                    cb = min(capped_cb, daily_remaining)
                    if cb < capped_cb or (daily_cap > 0 and daily_used + cb >= daily_cap):
                        daily_cap_hit = True
                    if cb > 0:
                        wallet = self._ensure_wallet_row(conn, gid, uid, now)
                        new_bal = int(wallet["balance"]) + cb
                        conn.execute(
                            "UPDATE wallets SET balance = ?, total_won = total_won + ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                            (new_bal, cb, now, gid, uid),
                        )
                        self._insert_tx(
                            conn,
                            gid=gid,
                            uid=uid,
                            delta=cb,
                            balance_after=new_bal,
                            tx_type="story_cashback",
                            source=game_type,
                            meta={"rem_loss": rem_loss, "cb_pct": cb_pct, "cb_cap": cb_cap},
                            now=now,
                        )
                        daily_used += cb
                        conn.execute(
                            """
                            UPDATE user_story_progress
                            SET daily_casino_bonus_used = ?, updated_at = ?
                            WHERE guild_id = ? AND user_id = ?
                            """,
                            (daily_used, now, gid, uid),
                        )
                    if save + cb >= loss:
                        skip_insurance = True

            return {
                "story_win_bonus": 0,
                "story_loss_save": save,
                "story_cashback": cb,
                "story_daily_cap_hit": daily_cap_hit,
                "skip_insurance": skip_insurance,
            }

        return empty

    def _track_story_pve_progress_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        *,
        game_type: str,
        wager: int,
        payout: int,
        won: bool,
        details: dict[str, Any] | None = None,
        now: int,
    ) -> list[dict[str, Any]]:
        """Update Casino PvE Story progress and return any newly unlocked or upgraded Stories."""
        if not config.is_feature_enabled("stories", True):
            return []
        gtype = str(game_type or "").lower()
        if gtype != "mines" and gtype != "blackjack" and gtype not in LIE_EATER_ELIGIBLE_GAMES:
            return []

        story_cfg = self._story_cfg()
        det = details or {}
        unlocks: list[dict[str, Any]] = []

        # 1. Con Nguoi Cua Hien Gia (Mines clear all safe cells)
        if gtype == "mines":
            min_bet_mines = self._story_cfg_int(story_cfg, "min_bet_mines")
            cleared_all = bool(det.get("cleared_all"))
            bombs = int(det.get("bombs") or 0)
            if won and cleared_all and wager >= min_bet_mines and 1 <= bombs <= 15:
                k_eff = min(bombs, 16 - bombs)
                p_row = self._ensure_story_progress_row_locked(conn, gid, uid, now)
                best_k = max(int(p_row["best_mines_k_eff"]), k_eff)
                conn.execute(
                    "UPDATE user_story_progress SET best_mines_k_eff = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (best_k, now, gid, uid),
                )
                cand_tier = resolve_story_tier("sages_eye", k_eff, story_cfg)
                u = self._try_unlock_story_locked(conn, gid, uid, "sages_eye", cand_tier, story_cfg, now)
                if u is not None:
                    unlocks.append(u)
            return unlocks

        # 2. Thuc Luc Toi Thuong (Blackjack consecutive Natural Blackjack wins)
        if gtype == "blackjack":
            p_row = self._ensure_story_progress_row_locked(conn, gid, uid, now)
            cur_streak = int(p_row["bj_nbj_streak"])
            best_streak = int(p_row["best_bj_nbj_streak"])
            min_bet_bj = self._story_cfg_int(story_cfg, "min_bet_bj")
            if "is_push" in det:
                bj_is_push = bool(det.get("is_push"))
            else:
                bj_is_push = not won and payout == wager and not bool(det.get("surrendered"))
            if bj_is_push:
                new_streak = cur_streak
            elif bool(det.get("player_natural_bj")) and won and wager >= min_bet_bj:
                new_streak = cur_streak + 1
                best_streak = max(best_streak, new_streak)
            else:
                new_streak = 0
            if new_streak != cur_streak or best_streak != int(p_row["best_bj_nbj_streak"]):
                conn.execute(
                    """
                    UPDATE user_story_progress
                    SET bj_nbj_streak = ?, best_bj_nbj_streak = ?, updated_at = ?
                    WHERE guild_id = ? AND user_id = ?
                    """,
                    (new_streak, best_streak, now, gid, uid),
                )
            if new_streak > 0:
                cand_tier = resolve_story_tier("absolute_strength", new_streak, story_cfg)
                u = self._try_unlock_story_locked(conn, gid, uid, "absolute_strength", cand_tier, story_cfg, now)
                if u is not None:
                    unlocks.append(u)

        # 3. Lie Eater (rolling window of eligible PvE games)
        if gtype in LIE_EATER_ELIGIBLE_GAMES:
            min_bet_le = self._story_cfg_int(story_cfg, "min_bet_lie_eater")
            is_push = bool(det.get("is_push")) or (not won and payout == wager)
            if wager >= min_bet_le and not is_push:
                p_row = self._ensure_story_progress_row_locked(conn, gid, uid, now)
                window_size = max(1, self._story_cfg_int(story_cfg, "lie_eater_window_size"))
                cur_window = str(p_row["lie_eater_window"] or "")
                ch = "W" if won else "L"
                new_window = (cur_window + ch)[-window_size:]
                best_wr = float(p_row["best_lie_eater_wr"] or 0.0)
                cand_tier = 0
                if len(new_window) >= window_size:
                    wins = new_window.count("W")
                    wr_pct = (wins * 100.0) / float(window_size)
                    best_wr = max(best_wr, round(wr_pct, 2))
                    cand_tier = resolve_story_tier("lie_eater", wr_pct, story_cfg)
                conn.execute(
                    """
                    UPDATE user_story_progress
                    SET lie_eater_window = ?, best_lie_eater_wr = ?, updated_at = ?
                    WHERE guild_id = ? AND user_id = ?
                    """,
                    (new_window, best_wr, now, gid, uid),
                )
                if cand_tier > 0:
                    u = self._try_unlock_story_locked(conn, gid, uid, "lie_eater", cand_tier, story_cfg, now)
                    if u is not None:
                        unlocks.append(u)

        return unlocks

    # --- Daily / Work / Rob ---

    def claim_daily(
        self,
        guild_id: int | str,
        user_id: int | str,
        *,
        base: int,
        streak_bonus: int,
        streak_cap: int,
        today_override: str | None = None,
    ) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        now_vn = datetime.now(VN_TZ)
        today_str = today_override or now_vn.strftime("%Y-%m-%d")
        today_d = date.fromisoformat(today_str)
        yesterday_str = (today_d - timedelta(days=1)).isoformat()
        two_days_ago_str = (today_d - timedelta(days=2)).isoformat()

        with self._lock, self._connect(write=True) as conn:
            row = self._ensure_wallet_row(conn, gid, uid, now)
            last_date = row["last_daily_date"]
            if last_date == today_str:
                tomorrow_vn = (now_vn + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
                rem = max(60, int((tomorrow_vn - now_vn).total_seconds()))
                raise CooldownError(rem, "Bạn đã nhận thưởng `/daily` hôm nay rồi! Hãy quay lại vào ngày mai.")

            prev_streak = int(row["daily_streak"])
            freeze_used = False
            if last_date == yesterday_str:
                new_streak = prev_streak + 1
            elif last_date == two_days_ago_str and prev_streak > 0:
                if self._consume_inventory_by_effect_locked(conn, gid, uid, "streak_freeze") is not None:
                    new_streak = prev_streak + 1
                    freeze_used = True
                else:
                    new_streak = 1
            else:
                new_streak = 1

            raw_reward = int(base) + (new_streak - 1) * int(streak_bonus)
            reward = min(int(streak_cap), raw_reward) if int(streak_cap) > 0 else raw_reward
            pet_bonuses = self._get_pet_bonuses_locked(conn, gid, uid)
            daily_bonus_pct = int(pet_bonuses["pet_daily_pct"])
            if daily_bonus_pct > 0:
                reward = int(round(reward * (1.0 + daily_bonus_pct / 100.0)))
            reward = max(1, reward)
            new_bal = int(row["balance"]) + reward

            conn.execute(
                """
                UPDATE wallets
                SET balance = ?, total_earned_activity = total_earned_activity + ?,
                    daily_streak = ?, last_daily_date = ?, updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (new_bal, reward, new_streak, today_str, now, gid, uid),
            )
            self._insert_tx(
                conn,
                gid=gid,
                uid=uid,
                delta=reward,
                balance_after=new_bal,
                tx_type="daily",
                source="daily",
                meta={"streak": new_streak, "date": today_str, "freeze_used": freeze_used},
                now=now,
            )
            garnish = self._apply_cccd_garnish_locked(conn, gid, uid, reward, new_bal, now)
            pet_cfg = config.get_setting("PET_CONFIG", {}) or {}
            pet_lv = self._add_equipped_pet_exp_locked(conn, gid, uid, _cfg_int(pet_cfg, "exp_daily", 12), now)
            return {
                "reward": reward,
                "streak": new_streak,
                "balance": garnish["balance_after"],
                "date": today_str,
                "freeze_used": freeze_used,
                "garnished": garnish["garnished"],
                "debt_remaining": garnish["debt_remaining"],
                "pet_level_up": pet_lv,
            }

    def reset_work_cooldown(self, guild_id: int | str, user_id: int | str) -> None:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self._lock, self._connect(write=True) as conn:
            self._ensure_wallet_row(conn, gid, uid, now)
            conn.execute(
                "UPDATE wallets SET last_work_ts = 0, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (now, gid, uid),
            )

    def claim_work(
        self,
        guild_id: int | str,
        user_id: int | str,
        *,
        reward: int,
        cooldown_sec: int,
        job_title: str = "",
        raw_reward: int | None = None,
        overload_triggered: bool = False,
        refund_cd: bool = False,
        iron_shoe_increment: bool = False,
        shared_partner_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        cd = max(60, int(cooldown_sec))

        with self._lock, self._connect(write=True) as conn:
            row = self._ensure_wallet_row(conn, gid, uid, now)
            overload_until = int(row["work_overload_until_ts"] or 0)
            if overload_until > now:
                raise CooldownError(overload_until - now)
            last_ts = int(row["last_work_ts"])
            if last_ts > 0 and (now - last_ts) < cd:
                raise CooldownError(cd - (now - last_ts))

            amt = max(1, int(reward))
            eff_raw = int(raw_reward) if raw_reward is not None else amt

            # Có Phúc Cùng Hưởng: chia đều tiền /work cho cả 3 người (người làm + 2 đồng đội)
            partners = [str(p) for p in (shared_partner_ids or []) if str(p) != uid][:2]
            shared_payouts: list[dict[str, Any]] = []
            if partners:
                group_size = 1 + len(partners)
                share = max(1, amt // group_size)
                self_amt = amt - share * len(partners)
                for pid in partners:
                    p_row = self._ensure_wallet_row(conn, gid, pid, now)
                    p_new_bal = int(p_row["balance"]) + share
                    conn.execute(
                        "UPDATE wallets SET balance = ?, total_earned_activity = total_earned_activity + ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                        (p_new_bal, share, now, gid, pid),
                    )
                    self._insert_tx(
                        conn,
                        gid=gid,
                        uid=pid,
                        delta=share,
                        balance_after=p_new_bal,
                        tx_type="shared_blessing_work",
                        source="co_phuc_cung_huong",
                        counterparty_id=uid,
                        meta={"total_work": amt, "group_size": group_size},
                        now=now,
                    )
                    shared_payouts.append({"user_id": pid, "amount": share})
            else:
                self_amt = amt

            new_bal = int(row["balance"]) + self_amt
            next_last_work_ts = 0 if refund_cd else now
            next_overload_ts = 0 if refund_cd else ((now + 10800) if overload_triggered else 0)
            conn.execute(
                """
                UPDATE wallets
                SET balance = ?, total_earned_activity = total_earned_activity + ?,
                    last_work_ts = ?, work_overload_until_ts = ?, updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (new_bal, self_amt, next_last_work_ts, next_overload_ts, now, gid, uid),
            )
            if iron_shoe_increment:
                self._increment_iron_shoe_locked(conn, gid, uid, now, cap=35)
            self._insert_tx(
                conn,
                gid=gid,
                uid=uid,
                delta=self_amt,
                balance_after=new_bal,
                tx_type="work",
                source="work",
                meta={"job": job_title, "raw_reward": eff_raw, "gross_reward": amt},
                now=now,
            )
            garnish = self._apply_cccd_garnish_locked(conn, gid, uid, self_amt, new_bal, now)

            story_unlocks: list[dict[str, Any]] = []
            daily_work_count = 0
            work_high_roll_streak = 0
            if config.is_feature_enabled("stories", True):
                story_cfg = self._story_cfg()
                p_row = self._ensure_story_progress_row_locked(conn, gid, uid, now)
                daily_work_count = int(p_row["daily_work_count"]) + 1
                hr_threshold = self._story_cfg_int(story_cfg, "work_high_roll_threshold")
                if eff_raw >= hr_threshold:
                    work_high_roll_streak = int(p_row["work_high_roll_streak"]) + 1
                else:
                    work_high_roll_streak = 0
                best_hr_streak = max(int(p_row["best_work_high_roll_streak"]), work_high_roll_streak)
                conn.execute(
                    """
                    UPDATE user_story_progress
                    SET daily_work_count = ?, work_high_roll_streak = ?, best_work_high_roll_streak = ?, updated_at = ?
                    WHERE guild_id = ? AND user_id = ?
                    """,
                    (daily_work_count, work_high_roll_streak, best_hr_streak, now, gid, uid),
                )
                ind_tier = resolve_story_tier("industrial_revolution", daily_work_count, story_cfg)
                u_ind = self._try_unlock_story_locked(conn, gid, uid, "industrial_revolution", ind_tier, story_cfg, now)
                if u_ind is not None:
                    story_unlocks.append(u_ind)
                punch_tier = resolve_story_tier("mystic_punch", work_high_roll_streak, story_cfg)
                u_punch = self._try_unlock_story_locked(conn, gid, uid, "mystic_punch", punch_tier, story_cfg, now)
                if u_punch is not None:
                    story_unlocks.append(u_punch)
                # Câu chuyện Tier ??? Diệt Thế Chấn Động: kiếm được trên 800 trong 1 lần /work
                diet_the_threshold = int(story_cfg.get("diet_the_work_threshold", 800) or 800)
                if amt > diet_the_threshold:
                    u_dt = self._try_unlock_story_locked(conn, gid, uid, "diet_the_chan_dong", 5, story_cfg, now)
                    if u_dt is not None:
                        story_unlocks.append(u_dt)

            next_work_ts = now if refund_cd else (next_overload_ts if next_overload_ts > now else now + cd)
            return {
                "reward": self_amt,
                "gross_reward": amt,
                "shared_payouts": shared_payouts,
                "balance": garnish["balance_after"],
                "next_work_ts": next_work_ts,
                "cd_refunded": refund_cd,
                "overload_triggered": bool(overload_triggered and not refund_cd),
                "garnished": garnish["garnished"],
                "debt_remaining": garnish["debt_remaining"],
                "story_unlocks": story_unlocks,
                "daily_work_count": daily_work_count,
                "work_high_roll_streak": work_high_roll_streak,
            }

    def execute_rob(
        self,
        guild_id: int | str,
        robber_id: int | str,
        target_id: int | str,
        *,
        success: bool,
        steal_pct: int,
        fine_pct: int,
        min_target_wallet: int,
        cooldown_sec: int,
        shield_block_chance: float = 1.0,
        rob_payout_pct: int = 0,
        target_refund_pct: int = 0,
        target_counter_bonus_pct: int = 0,
        refund_cd: bool = False,
        iron_shoe_increment: bool = False,
        rng: random.Random | None = None,
    ) -> dict[str, Any]:
        r = rng or random
        gid = str(guild_id)
        rid, tid = str(robber_id), str(target_id)
        if rid == tid:
            raise EconomyError("Không thể tự cướp chính mình.")
        now = int(time.time())
        cd = max(60, int(cooldown_sec))
        next_rob_last_ts = 0 if refund_cd else now
        next_rob_ts_out = now if refund_cd else (now + cd)

        with self._lock, self._connect(write=True) as conn:
            robber = self._ensure_wallet_row(conn, gid, rid, now)
            target = self._ensure_wallet_row(conn, gid, tid, now)

            last_rob = int(robber["last_rob_ts"])
            if last_rob > 0 and (now - last_rob) < cd:
                raise CooldownError(cd - (now - last_rob))

            t_bal = int(target["balance"])
            r_bal = int(robber["balance"])
            if t_bal < int(min_target_wallet):
                raise EconomyError(
                    f"Mục tiêu chỉ có {t_bal:,} trong ví (cần tối thiểu {int(min_target_wallet):,}). "
                    "Tiền trong ngân hàng không thể bị cướp!"
                )

            t_pet = self._get_pet_bonuses_locked(conn, gid, tid)
            counter_mult = 1.0 + max(0, min(50, int(target_counter_bonus_pct or 0))) / 100.0

            # Auto-trigger Rob Shield if target owns one (configurable block chance, default 70% in runtime)
            shield_broken = False
            shield_item = self._consume_inventory_by_effect_locked(conn, gid, tid, "rob_shield")
            if shield_item is not None:
                if r.random() < float(shield_block_chance):
                    shield_kept = False
                    rem_qty = shield_item["remaining_qty"]
                    if t_pet["shield_keep_chance"] > 0 and r.random() < float(t_pet["shield_keep_chance"]):
                        self._restore_inventory_item_locked(conn, gid, tid, int(shield_item["item_id"]), now)
                        shield_kept = True
                        rem_qty += 1
                    eff_fine_pct = min(90, max(1, int(round(int(fine_pct) * 1.5))))
                    fine = max(1, (r_bal * eff_fine_pct) // 100) if r_bal > 0 else 0
                    fine = min(fine, r_bal)
                    target_gain = int(round(fine * counter_mult)) if fine > 0 else 0
                    new_r_bal = r_bal - fine
                    new_t_bal = t_bal + target_gain
                    conn.execute(
                        "UPDATE wallets SET balance = ?, last_rob_ts = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                        (new_r_bal, next_rob_last_ts, now, gid, rid),
                    )
                    conn.execute(
                        "UPDATE wallets SET balance = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                        (new_t_bal, now, gid, tid),
                    )
                    if iron_shoe_increment:
                        self._increment_iron_shoe_locked(conn, gid, rid, now, cap=35)
                    if fine > 0:
                        self._insert_tx(
                            conn,
                            gid=gid,
                            uid=rid,
                            delta=-fine,
                            balance_after=new_r_bal,
                            tx_type="rob_shield_penalty",
                            source="rob",
                            counterparty_id=tid,
                            meta={"fine_pct": eff_fine_pct},
                            now=now,
                        )
                        self._insert_tx(
                            conn,
                            gid=gid,
                            uid=tid,
                            delta=target_gain,
                            balance_after=new_t_bal,
                            tx_type="rob_shield_reflect",
                            source="rob",
                            counterparty_id=rid,
                            meta={"fine_pct": eff_fine_pct, "counter_bonus": target_gain - fine},
                            now=now,
                        )
                    return {
                        "success": False,
                        "shield_triggered": True,
                        "shield_broken": False,
                        "shield_kept": shield_kept,
                        "shield_remaining": rem_qty,
                        "amount": fine,
                        "target_gain": target_gain,
                        "robber_balance": new_r_bal,
                        "target_balance": new_t_bal,
                        "next_rob_ts": next_rob_ts_out,
                        "cd_refunded": refund_cd,
                    }
                shield_broken = True

            if success:
                stolen = max(1, (t_bal * int(steal_pct)) // 100)
                if t_pet["rob_loss_reduce_pct"] > 0:
                    stolen = max(1, int(round(stolen * (1.0 - t_pet["rob_loss_reduce_pct"] / 100.0))))
                stolen = min(stolen, t_bal)
                # Chỉ Một Con Đường: +20% tiền cướp được cho kẻ trộm
                payout_bonus = int(round(stolen * max(0, min(40, int(rob_payout_pct or 0))) / 100.0))
                robber_gain = stolen + payout_bonus
                # Ngai Vàng Trời Cao: hoàn 30% (cap 70%) cho nạn nhân, chặn thông đồng cùng cặp trong 6h
                refund_amt = 0
                eff_refund_pct = max(0, min(70, int(target_refund_pct or 0)))
                if eff_refund_pct > 0 and not self._has_recent_rob_pair_locked(conn, gid, rid, tid, now):
                    refund_amt = int(round(stolen * eff_refund_pct / 100.0))
                new_r_bal = r_bal + robber_gain
                new_t_bal = t_bal - stolen + refund_amt
                conn.execute(
                    "UPDATE wallets SET balance = ?, last_rob_ts = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (new_r_bal, next_rob_last_ts, now, gid, rid),
                )
                conn.execute(
                    "UPDATE wallets SET balance = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (new_t_bal, now, gid, tid),
                )
                if iron_shoe_increment:
                    self._increment_iron_shoe_locked(conn, gid, rid, now, cap=35)
                self._insert_tx(
                    conn,
                    gid=gid,
                    uid=rid,
                    delta=robber_gain,
                    balance_after=new_r_bal,
                    tx_type="rob_win",
                    source="rob",
                    counterparty_id=tid,
                    meta={"steal_pct": steal_pct, "payout_bonus": payout_bonus},
                    now=now,
                )
                self._insert_tx(
                    conn,
                    gid=gid,
                    uid=tid,
                    delta=-(stolen - refund_amt),
                    balance_after=new_t_bal,
                    tx_type="rob_victim",
                    source="rob",
                    counterparty_id=rid,
                    meta={"steal_pct": steal_pct, "refund_amt": refund_amt},
                    now=now,
                )
                return {
                    "success": True,
                    "shield_triggered": False,
                    "shield_broken": shield_broken,
                    "amount": robber_gain,
                    "stolen_from_target": stolen,
                    "target_refund": refund_amt,
                    "robber_balance": new_r_bal,
                    "target_balance": new_t_bal,
                    "next_rob_ts": next_rob_ts_out,
                    "cd_refunded": refund_cd,
                }
            else:
                fine = max(1, (r_bal * int(fine_pct)) // 100) if r_bal > 0 else 0
                fine = min(fine, r_bal)
                target_gain = int(round(fine * counter_mult)) if fine > 0 else 0
                new_r_bal = r_bal - fine
                new_t_bal = t_bal + target_gain
                conn.execute(
                    "UPDATE wallets SET balance = ?, last_rob_ts = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (new_r_bal, next_rob_last_ts, now, gid, rid),
                )
                conn.execute(
                    "UPDATE wallets SET balance = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (new_t_bal, now, gid, tid),
                )
                if iron_shoe_increment:
                    self._increment_iron_shoe_locked(conn, gid, rid, now, cap=35)
                if fine > 0:
                    self._insert_tx(
                        conn,
                        gid=gid,
                        uid=rid,
                        delta=-fine,
                        balance_after=new_r_bal,
                        tx_type="rob_fail_fine",
                        source="rob",
                        counterparty_id=tid,
                        meta={"fine_pct": fine_pct},
                        now=now,
                    )
                    self._insert_tx(
                        conn,
                        gid=gid,
                        uid=tid,
                        delta=target_gain,
                        balance_after=new_t_bal,
                        tx_type="rob_compensation",
                        source="rob",
                        counterparty_id=rid,
                        meta={"fine_pct": fine_pct, "counter_bonus": target_gain - fine},
                        now=now,
                    )
                return {
                    "success": False,
                    "shield_triggered": False,
                    "shield_broken": shield_broken,
                    "amount": fine,
                    "target_gain": target_gain,
                    "robber_balance": new_r_bal,
                    "target_balance": new_t_bal,
                    "next_rob_ts": next_rob_ts_out,
                    "cd_refunded": refund_cd,
                }

    # --- Casino PvE Helpers ---

    def place_pve_bet(
        self,
        guild_id: int | str,
        user_id: int | str,
        game_type: str,
        bet: int,
    ) -> dict[str, Any]:
        """Atomically deduct a PvE bet and open a casino_matches row."""
        amt = int(bet)
        if amt <= 0:
            raise ValueError("Tiền cược phải lớn hơn 0.")
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())

        with self._lock, self._connect(write=True) as conn:
            row = self._ensure_wallet_row(conn, gid, uid, now)
            bal = int(row["balance"])
            if bal < amt:
                raise InsufficientFundsError(bal, amt)

            new_bal = bal - amt
            conn.execute(
                """
                UPDATE wallets
                SET balance = ?, total_wagered = total_wagered + ?, updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (new_bal, amt, now, gid, uid),
            )
            cur = conn.execute(
                """
                INSERT INTO casino_matches (
                    guild_id, game_type, mode, status, stake, pot, participants_json, created_at
                ) VALUES (?, ?, 'pve', 'active', ?, ?, ?, ?)
                """,
                (gid, game_type, amt, amt, json.dumps([uid]), now),
            )
            match_id = int(cur.lastrowid or 0)
            self._insert_tx(
                conn,
                gid=gid,
                uid=uid,
                delta=-amt,
                balance_after=new_bal,
                tx_type="casino_bet",
                source=game_type,
                meta={"match_id": match_id},
                now=now,
            )
            return {"match_id": match_id, "balance": new_bal, "bet": amt}

    def add_pve_wager(
        self,
        guild_id: int | str,
        user_id: int | str,
        match_id: int,
        game_type: str,
        extra_bet: int,
    ) -> dict[str, Any]:
        """Atomically deduct an additional wager (e.g. Blackjack Double Down)."""
        amt = int(extra_bet)
        if amt <= 0:
            raise ValueError("Số tiền cược thêm phải lớn hơn 0.")
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())

        with self._lock, self._connect(write=True) as conn:
            row = self._ensure_wallet_row(conn, gid, uid, now)
            bal = int(row["balance"])
            if bal < amt:
                raise InsufficientFundsError(bal, amt)
            new_bal = bal - amt
            conn.execute(
                """
                UPDATE wallets
                SET balance = ?, total_wagered = total_wagered + ?, updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (new_bal, amt, now, gid, uid),
            )
            conn.execute(
                "UPDATE casino_matches SET stake = stake + ?, pot = pot + ? WHERE id = ?",
                (amt, amt, int(match_id)),
            )
            self._insert_tx(
                conn,
                gid=gid,
                uid=uid,
                delta=-amt,
                balance_after=new_bal,
                tx_type="casino_double",
                source=game_type,
                meta={"match_id": int(match_id)},
                now=now,
            )
            return {"balance": new_bal}

    def settle_pve_match(
        self,
        guild_id: int | str,
        user_id: int | str,
        match_id: int,
        game_type: str,
        *,
        total_wagered: int,
        payout: int,
        won: bool,
        details: dict[str, Any] | None = None,
        rng: random.Random | None = None,
    ) -> dict[str, Any]:
        """Finalize a PvE match and credit any payout atomically (idempotent against double-settle)."""
        gid, uid = str(guild_id), str(user_id)
        pay = max(0, int(payout))
        wager = max(0, int(total_wagered))
        now = int(time.time())

        with self._lock, self._connect(write=True) as conn:
            m_row = conn.execute(
                "SELECT status FROM casino_matches WHERE id = ? AND guild_id = ?",
                (int(match_id), gid),
            ).fetchone()
            if m_row is None or m_row["status"] != "active":
                cur_w = conn.execute(
                    "SELECT * FROM wallets WHERE guild_id = ? AND user_id = ?",
                    (gid, uid),
                ).fetchone()
                wallet_dict = self._row_to_wallet(cur_w, gid, uid)
                wallet_dict.update(
                    {
                        "payout": 0,
                        "insurance_refund": 0,
                        "insurance_label": None,
                        "bach_chien_bonus": False,
                        "story_win_bonus": 0,
                        "story_loss_save": 0,
                        "story_cashback": 0,
                        "story_daily_cap_hit": False,
                        "story_unlocks": [],
                    }
                )
                return wallet_dict

            row = self._ensure_wallet_row(conn, gid, uid, now)
            new_bal = int(row["balance"]) + pay
            net_profit = max(0, pay - wager)
            net_loss = max(0, wager - pay)

            conn.execute(
                """
                UPDATE wallets
                SET balance = ?,
                    total_won = total_won + ?,
                    total_lost = total_lost + ?,
                    total_earned_games = total_earned_games + ?,
                    games_played = games_played + 1,
                    games_won = games_won + ?,
                    updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (new_bal, pay, net_loss, net_profit, 1 if won else 0, now, gid, uid),
            )
            conn.execute(
                """
                UPDATE casino_matches
                SET status = 'finished',
                    winner_ids_json = ?,
                    details_json = ?,
                    finished_at = ?
                WHERE id = ?
                """,
                (
                    json.dumps([uid] if won else []),
                    json.dumps(details or {}, ensure_ascii=False, default=str),
                    now,
                    int(match_id),
                ),
            )
            if pay > 0:
                self._insert_tx(
                    conn,
                    gid=gid,
                    uid=uid,
                    delta=pay,
                    balance_after=new_bal,
                    tx_type="casino_payout",
                    source=game_type,
                    meta={"match_id": int(match_id), "wager": wager, "won": won},
                    now=now,
                )
            surrendered = bool((details or {}).get("surrendered"))
            story_fx = self._apply_story_pve_effects_locked(
                conn,
                gid,
                uid,
                wager=wager,
                payout=pay,
                won=won,
                game_type=game_type,
                surrendered=surrendered,
                now=now,
                rng=rng,
            )
            ins_refund, ins_label = (0, None)
            payout_effective = pay + story_fx["story_loss_save"] + story_fx["story_cashback"]
            if not won and not story_fx["skip_insurance"] and payout_effective < wager:
                ins_refund, ins_label = self._apply_pve_insurance_locked(
                    conn, gid, uid, wager, payout_effective, game_type, now
                )
            bach_chien = self._track_pve_bach_chien_locked(conn, gid, uid, won=won, net_loss=(pay < wager), now=now)
            story_unlocks = self._track_story_pve_progress_locked(
                conn,
                gid,
                uid,
                game_type=game_type,
                wager=wager,
                payout=pay,
                won=won,
                details=details,
                now=now,
            )
            updated = conn.execute(
                "SELECT * FROM wallets WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
            wallet_dict = self._row_to_wallet(updated, gid, uid)
            wallet_dict["payout"] = pay + story_fx["story_win_bonus"]
            wallet_dict["insurance_refund"] = ins_refund
            wallet_dict["insurance_label"] = ins_label
            wallet_dict["bach_chien_bonus"] = bach_chien
            wallet_dict["story_win_bonus"] = story_fx["story_win_bonus"]
            wallet_dict["story_loss_save"] = story_fx["story_loss_save"]
            wallet_dict["story_cashback"] = story_fx["story_cashback"]
            wallet_dict["story_daily_cap_hit"] = story_fx["story_daily_cap_hit"]
            wallet_dict["story_unlocks"] = story_unlocks
            return wallet_dict

    def play_instant_pve(
        self,
        guild_id: int | str,
        user_id: int | str,
        game_type: str,
        *,
        bet: int,
        payout: int,
        won: bool,
        details: dict[str, Any] | None = None,
        rng: random.Random | None = None,
    ) -> dict[str, Any]:
        """Single-transaction bet + settle for instant PvE games (Slots, Tài Xỉu, Coinflip, Dice)."""
        amt = int(bet)
        pay = max(0, int(payout))
        if amt <= 0:
            raise ValueError("Tiền cược phải lớn hơn 0.")
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())

        with self._lock, self._connect(write=True) as conn:
            row = self._ensure_wallet_row(conn, gid, uid, now)
            bal = int(row["balance"])
            if bal < amt:
                raise InsufficientFundsError(bal, amt)

            new_bal = bal - amt + pay
            net = pay - amt
            net_profit = max(0, net)
            net_loss = max(0, -net)

            conn.execute(
                """
                UPDATE wallets
                SET balance = ?,
                    total_wagered = total_wagered + ?,
                    total_won = total_won + ?,
                    total_lost = total_lost + ?,
                    total_earned_games = total_earned_games + ?,
                    games_played = games_played + 1,
                    games_won = games_won + ?,
                    updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (new_bal, amt, pay, net_loss, net_profit, 1 if won else 0, now, gid, uid),
            )
            cur = conn.execute(
                """
                INSERT INTO casino_matches (
                    guild_id, game_type, mode, status, stake, pot,
                    participants_json, winner_ids_json, details_json, created_at, finished_at
                ) VALUES (?, ?, 'pve', 'finished', ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    gid,
                    game_type,
                    amt,
                    amt,
                    json.dumps([uid]),
                    json.dumps([uid] if won else []),
                    json.dumps(details or {}, ensure_ascii=False, default=str),
                    now,
                    now,
                ),
            )
            match_id = int(cur.lastrowid or 0)
            self._insert_tx(
                conn,
                gid=gid,
                uid=uid,
                delta=net,
                balance_after=new_bal,
                tx_type="casino_win" if won else "casino_loss",
                source=game_type,
                meta={"match_id": match_id, "bet": amt, "payout": pay},
                now=now,
            )
            surrendered = bool((details or {}).get("surrendered"))
            story_fx = self._apply_story_pve_effects_locked(
                conn,
                gid,
                uid,
                wager=amt,
                payout=pay,
                won=won,
                game_type=game_type,
                surrendered=surrendered,
                now=now,
                rng=rng,
            )
            new_bal += story_fx["story_win_bonus"] + story_fx["story_loss_save"] + story_fx["story_cashback"]
            ins_refund, ins_label = (0, None)
            payout_effective = pay + story_fx["story_loss_save"] + story_fx["story_cashback"]
            if not won and not story_fx["skip_insurance"] and payout_effective < amt:
                ins_refund, ins_label = self._apply_pve_insurance_locked(
                    conn, gid, uid, amt, payout_effective, game_type, now
                )
                new_bal += ins_refund
            bach_chien = self._track_pve_bach_chien_locked(conn, gid, uid, won=won, net_loss=(pay < amt), now=now)
            if bach_chien:
                new_bal += 500
            story_unlocks = self._track_story_pve_progress_locked(
                conn,
                gid,
                uid,
                game_type=game_type,
                wager=amt,
                payout=pay,
                won=won,
                details=details,
                now=now,
            )
            total_payout = pay + story_fx["story_win_bonus"]
            return {
                "match_id": match_id,
                "bet": amt,
                "payout": total_payout,
                "net": total_payout - amt,
                "balance": new_bal,
                "insurance_refund": ins_refund,
                "insurance_label": ins_label,
                "bach_chien_bonus": bach_chien,
                "story_win_bonus": story_fx["story_win_bonus"],
                "story_loss_save": story_fx["story_loss_save"],
                "story_cashback": story_fx["story_cashback"],
                "story_daily_cap_hit": story_fx["story_daily_cap_hit"],
                "story_unlocks": story_unlocks,
            }

    # --- Casino PvP Escrow ---

    def escrow_lock(
        self,
        guild_id: int | str,
        game_type: str,
        stake: int,
        player_ids: list[int | str],
    ) -> int:
        """Atomically verify and lock `stake` from every player in `player_ids` and return match_id."""
        amt = int(stake)
        if amt <= 0:
            raise ValueError("Mức cược PvP phải lớn hơn 0.")
        gid = str(guild_id)
        uids = [str(p) for p in player_ids]
        if len(set(uids)) != len(uids):
            raise EconomyError("Danh sách người chơi bị trùng lặp.")
        now = int(time.time())

        with self._lock, self._connect(write=True) as conn:
            # Verify all players first before deducting anyone
            balances: dict[str, int] = {}
            for uid in uids:
                row = self._ensure_wallet_row(conn, gid, uid, now)
                bal = int(row["balance"])
                if bal < amt:
                    raise InsufficientFundsError(bal, amt, f"Người chơi <@{uid}> không đủ tiền cược ({bal:,}/{amt:,}).")
                balances[uid] = bal

            pot = amt * len(uids)
            cur = conn.execute(
                """
                INSERT INTO casino_matches (
                    guild_id, game_type, mode, status, stake, pot, participants_json, created_at
                ) VALUES (?, ?, 'pvp', 'active', ?, ?, ?, ?)
                """,
                (gid, game_type, amt, pot, json.dumps(uids), now),
            )
            match_id = int(cur.lastrowid or 0)

            for uid in uids:
                new_bal = balances[uid] - amt
                conn.execute(
                    """
                    UPDATE wallets
                    SET balance = ?, total_wagered = total_wagered + ?, updated_at = ?
                    WHERE guild_id = ? AND user_id = ?
                    """,
                    (new_bal, amt, now, gid, uid),
                )
                self._insert_tx(
                    conn,
                    gid=gid,
                    uid=uid,
                    delta=-amt,
                    balance_after=new_bal,
                    tx_type="pvp_escrow",
                    source=game_type,
                    meta={"match_id": match_id},
                    now=now,
                )
            return match_id

    def escrow_add_player(
        self,
        guild_id: int | str,
        match_id: int,
        game_type: str,
        user_id: int | str,
        stake: int,
    ) -> dict[str, Any]:
        """Join an open PvP lobby and lock `stake` into the shared pot."""
        amt = int(stake)
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())

        with self._lock, self._connect(write=True) as conn:
            m_row = conn.execute(
                "SELECT * FROM casino_matches WHERE id = ? AND guild_id = ? AND status = 'active'",
                (int(match_id), gid),
            ).fetchone()
            if m_row is None:
                raise EconomyError("Phòng chơi không còn hoạt động.")
            participants = json.loads(m_row["participants_json"] or "[]")
            if uid in participants:
                raise EconomyError("Bạn đã tham gia phòng này rồi.")

            row = self._ensure_wallet_row(conn, gid, uid, now)
            bal = int(row["balance"])
            if bal < amt:
                raise InsufficientFundsError(bal, amt)

            new_bal = bal - amt
            participants.append(uid)
            new_pot = int(m_row["pot"]) + amt

            conn.execute(
                """
                UPDATE wallets
                SET balance = ?, total_wagered = total_wagered + ?, updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (new_bal, amt, now, gid, uid),
            )
            conn.execute(
                "UPDATE casino_matches SET pot = ?, participants_json = ? WHERE id = ?",
                (new_pot, json.dumps(participants), int(match_id)),
            )
            self._insert_tx(
                conn,
                gid=gid,
                uid=uid,
                delta=-amt,
                balance_after=new_bal,
                tx_type="pvp_escrow",
                source=game_type,
                meta={"match_id": int(match_id)},
                now=now,
            )
            return {"balance": new_bal, "pot": new_pot, "participants": participants}

    def escrow_remove_player(
        self,
        guild_id: int | str,
        match_id: int,
        game_type: str,
        user_id: int | str,
        stake: int,
    ) -> dict[str, Any]:
        """Leave an open PvP lobby before start and refund `stake`."""
        amt = int(stake)
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())

        with self._lock, self._connect(write=True) as conn:
            m_row = conn.execute(
                "SELECT * FROM casino_matches WHERE id = ? AND guild_id = ? AND status = 'active'",
                (int(match_id), gid),
            ).fetchone()
            if m_row is None:
                raise EconomyError("Phòng chơi không còn hoạt động.")
            participants = json.loads(m_row["participants_json"] or "[]")
            if uid not in participants:
                raise EconomyError("Bạn không có trong phòng này.")

            participants.remove(uid)
            new_pot = max(0, int(m_row["pot"]) - amt)
            row = self._ensure_wallet_row(conn, gid, uid, now)
            new_bal = int(row["balance"]) + amt

            conn.execute(
                """
                UPDATE wallets
                SET balance = ?, total_wagered = MAX(0, total_wagered - ?), updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (new_bal, amt, now, gid, uid),
            )
            conn.execute(
                "UPDATE casino_matches SET pot = ?, participants_json = ? WHERE id = ?",
                (new_pot, json.dumps(participants), int(match_id)),
            )
            self._insert_tx(
                conn,
                gid=gid,
                uid=uid,
                delta=amt,
                balance_after=new_bal,
                tx_type="pvp_leave_refund",
                source=game_type,
                meta={"match_id": int(match_id)},
                now=now,
            )
            return {"balance": new_bal, "pot": new_pot, "participants": participants}

    def escrow_settle(
        self,
        guild_id: int | str,
        match_id: int,
        game_type: str,
        *,
        payouts: dict[int | str, int],
        stakes: dict[int | str, int] | None = None,
        winner_ids: list[int | str] | None = None,
        house_rake: int = 0,
        details: dict[str, Any] | None = None,
    ) -> bool:
        """Settle a PvP match atomically (idempotent: returns False if already settled/refunded)."""
        gid = str(guild_id)
        now = int(time.time())
        winner_set = {str(w) for w in (winner_ids or payouts.keys())}
        str_payouts = {str(k): max(0, int(v)) for k, v in payouts.items()}
        str_stakes = {str(k): max(0, int(v)) for k, v in (stakes or {}).items()}

        with self._lock, self._connect(write=True) as conn:
            m_row = conn.execute(
                "SELECT * FROM casino_matches WHERE id = ? AND guild_id = ?",
                (int(match_id), gid),
            ).fetchone()
            if m_row is None or m_row["status"] != "active":
                return False

            participants = json.loads(m_row["participants_json"] or "[]")
            default_stake = int(m_row["stake"])

            for uid in participants:
                row = self._ensure_wallet_row(conn, gid, uid, now)
                p_stake = str_stakes.get(uid, default_stake)
                pay = str_payouts.get(uid, 0)
                new_bal = int(row["balance"]) + pay
                is_win = uid in winner_set and pay > 0
                net_profit = max(0, pay - p_stake)
                net_loss = max(0, p_stake - pay)

                conn.execute(
                    """
                    UPDATE wallets
                    SET balance = ?,
                        total_won = total_won + ?,
                        total_lost = total_lost + ?,
                        total_earned_games = total_earned_games + ?,
                        games_played = games_played + 1,
                        games_won = games_won + ?,
                        updated_at = ?
                    WHERE guild_id = ? AND user_id = ?
                    """,
                    (new_bal, pay, net_loss, net_profit, 1 if is_win else 0, now, gid, uid),
                )
                if pay > 0:
                    self._insert_tx(
                        conn,
                        gid=gid,
                        uid=uid,
                        delta=pay,
                        balance_after=new_bal,
                        tx_type="pvp_win",
                        source=game_type,
                        meta={"match_id": int(match_id), "house_rake": int(house_rake)},
                        now=now,
                    )

            conn.execute(
                """
                UPDATE casino_matches
                SET status = 'finished',
                    winner_ids_json = ?,
                    house_rake = ?,
                    details_json = ?,
                    finished_at = ?
                WHERE id = ?
                """,
                (
                    json.dumps(sorted(winner_set)),
                    int(house_rake),
                    json.dumps(details or {}, ensure_ascii=False, default=str),
                    now,
                    int(match_id),
                ),
            )
            return True

    def escrow_refund(
        self,
        guild_id: int | str,
        match_id: int,
        game_type: str,
        *,
        stakes: dict[int | str, int] | None = None,
        reason: str = "cancelled",
    ) -> bool:
        """Refund all locked stakes for an active PvP match atomically (idempotent)."""
        gid = str(guild_id)
        now = int(time.time())
        str_stakes = {str(k): max(0, int(v)) for k, v in (stakes or {}).items()}

        with self._lock, self._connect(write=True) as conn:
            m_row = conn.execute(
                "SELECT * FROM casino_matches WHERE id = ? AND guild_id = ?",
                (int(match_id), gid),
            ).fetchone()
            if m_row is None or m_row["status"] != "active":
                return False

            participants = json.loads(m_row["participants_json"] or "[]")
            default_stake = int(m_row["stake"])

            for uid in participants:
                refund_amt = str_stakes.get(uid, default_stake)
                if refund_amt <= 0:
                    continue
                row = self._ensure_wallet_row(conn, gid, uid, now)
                new_bal = int(row["balance"]) + refund_amt
                conn.execute(
                    """
                    UPDATE wallets
                    SET balance = ?, total_wagered = MAX(0, total_wagered - ?), updated_at = ?
                    WHERE guild_id = ? AND user_id = ?
                    """,
                    (new_bal, refund_amt, now, gid, uid),
                )
                self._insert_tx(
                    conn,
                    gid=gid,
                    uid=uid,
                    delta=refund_amt,
                    balance_after=new_bal,
                    tx_type="pvp_refund",
                    source=game_type,
                    meta={"match_id": int(match_id), "reason": reason},
                    now=now,
                )

            conn.execute(
                """
                UPDATE casino_matches
                SET status = 'refunded', details_json = ?, finished_at = ?
                WHERE id = ?
                """,
                (json.dumps({"reason": reason}, ensure_ascii=False), now, int(match_id)),
            )
            return True

    # --- Shop & Inventory ---

    def list_shop_items(self, guild_id: int | str, *, include_disabled: bool = False) -> list[dict[str, Any]]:
        gid = str(guild_id)
        where = "guild_id = ?" if include_disabled else "guild_id = ? AND enabled = 1"
        with self._lock, self._connect(write=False) as conn:
            rows = conn.execute(
                f"SELECT * FROM shop_items WHERE {where} ORDER BY price ASC, id ASC",
                (gid,),
            ).fetchall()
        items: list[dict[str, Any]] = []
        for r in rows:
            meta = {}
            if r["effect_meta"]:
                try:
                    meta = json.loads(r["effect_meta"])
                except Exception:
                    meta = {}
            items.append(
                {
                    "id": int(r["id"]),
                    "guild_id": r["guild_id"],
                    "name": r["name"],
                    "description": r["description"],
                    "price": int(r["price"]),
                    "item_type": r["item_type"],
                    "role_id": r["role_id"],
                    "effect_code": r["effect_code"],
                    "effect_meta": meta,
                    "stock": int(r["stock"]),
                    "max_per_user": int(r["max_per_user"]),
                    "enabled": bool(r["enabled"]),
                    "created_at": int(r["created_at"]),
                }
            )
        return items

    def create_shop_item(
        self,
        guild_id: int | str,
        *,
        name: str,
        price: int,
        description: str = "",
        item_type: str = "custom",
        role_id: int | str | None = None,
        effect_code: str | None = None,
        effect_meta: dict[str, Any] | None = None,
        stock: int = -1,
        max_per_user: int = 1,
    ) -> dict[str, Any]:
        gid = str(guild_id)
        clean_name = str(name or "").strip()[:80]
        if not clean_name:
            raise ShopError("Tên vật phẩm không được để trống.")
        p = int(price)
        if p < 1:
            raise ShopError("Giá vật phẩm phải >= 1.")
        if item_type in ("role", "powerup", "custom"):
            itype = item_type
        else:
            itype = "custom"
        rid = str(role_id) if (itype == "role" and role_id) else None
        if itype == "role" and not rid:
            raise ShopError("Vật phẩm loại Role bắt buộc phải có role_id.")
        ecode = str(effect_code).strip()[:64] if effect_code else None
        emeta_str = json.dumps(effect_meta or {}, ensure_ascii=False) if effect_meta else None
        stk = int(stock)
        if stk < -1:
            stk = -1
        mpu = max(1, int(max_per_user))
        now = int(time.time())

        with self._lock, self._connect(write=True) as conn:
            cur = conn.execute(
                """
                INSERT INTO shop_items (
                    guild_id, name, description, price, item_type, role_id,
                    effect_code, effect_meta, stock, max_per_user, enabled, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                """,
                (gid, clean_name, str(description or "").strip()[:300], p, itype, rid, ecode, emeta_str, stk, mpu, now),
            )
            item_id = int(cur.lastrowid or 0)
        return {
            "id": item_id,
            "guild_id": gid,
            "name": clean_name,
            "description": str(description or "").strip()[:300],
            "price": p,
            "item_type": itype,
            "role_id": rid,
            "effect_code": ecode,
            "effect_meta": effect_meta or {},
            "stock": stk,
            "max_per_user": mpu,
            "enabled": True,
            "created_at": now,
        }

    def seed_default_shop_items(self, guild_id: int | str) -> int:
        """Idempotently populate DEFAULT_SHOP_CATALOG for a guild (returns number of new items added)."""
        gid = str(guild_id)
        now = int(time.time())
        added = 0
        with self._lock, self._connect(write=True) as conn:
            self._sync_legacy_default_shop_descriptions(conn, gid)
            existing_codes = {
                r["effect_code"]
                for r in conn.execute(
                    "SELECT effect_code FROM shop_items WHERE guild_id = ? AND effect_code IS NOT NULL",
                    (gid,),
                ).fetchall()
            }
            for entry in DEFAULT_SHOP_CATALOG:
                code = entry["effect_code"]
                if code in existing_codes:
                    continue
                conn.execute(
                    """
                    INSERT INTO shop_items (
                        guild_id, name, description, price, item_type, role_id,
                        effect_code, effect_meta, stock, max_per_user, enabled, created_at
                    ) VALUES (?, ?, ?, ?, ?, NULL, ?, ?, -1, ?, 1, ?)
                    """,
                    (
                        gid,
                        entry["name"],
                        entry["description"],
                        int(entry["price"]),
                        entry["item_type"],
                        code,
                        json.dumps(entry.get("effect_meta") or {}, ensure_ascii=False),
                        int(entry.get("max_per_user", 1)),
                        now,
                    ),
                )
                added += 1
        return added

    def update_shop_item(
        self,
        guild_id: int | str,
        item_id: int,
        *,
        name: str | None = None,
        description: str | None = None,
        price: int | None = None,
        stock: int | None = None,
        max_per_user: int | None = None,
        enabled: bool | None = None,
    ) -> dict[str, Any]:
        """Update editable fields of an existing shop item (returns old and updated item dicts)."""
        gid = str(guild_id)
        iid = int(item_id)
        with self._lock, self._connect(write=True) as conn:
            row = conn.execute(
                "SELECT * FROM shop_items WHERE guild_id = ? AND id = ?",
                (gid, iid),
            ).fetchone()
            if row is None:
                raise ShopError(f"Không tìm thấy vật phẩm ID #{iid} trong cửa hàng.")

            def _row_to_item(r: sqlite3.Row) -> dict[str, Any]:
                meta = {}
                if r["effect_meta"]:
                    try:
                        meta = json.loads(r["effect_meta"])
                    except Exception:
                        meta = {}
                return {
                    "id": int(r["id"]),
                    "guild_id": r["guild_id"],
                    "name": r["name"],
                    "description": r["description"],
                    "price": int(r["price"]),
                    "item_type": r["item_type"],
                    "role_id": r["role_id"],
                    "effect_code": r["effect_code"],
                    "effect_meta": meta,
                    "stock": int(r["stock"]),
                    "max_per_user": int(r["max_per_user"]),
                    "enabled": bool(r["enabled"]),
                    "created_at": int(r["created_at"]),
                }

            old_item = _row_to_item(row)
            new_name = old_item["name"]
            if name is not None:
                clean_name = str(name).strip()[:80]
                if not clean_name:
                    raise ShopError("Tên vật phẩm không được để trống.")
                new_name = clean_name

            new_desc = old_item["description"]
            if description is not None:
                new_desc = str(description).strip()[:300]

            new_price = old_item["price"]
            if price is not None:
                p = int(price)
                if p < 1:
                    raise ShopError("Giá vật phẩm phải >= 1.")
                new_price = p

            new_stock = old_item["stock"]
            if stock is not None:
                stk = int(stock)
                if stk < -1:
                    raise ShopError("Kho phải >= -1 (-1 là vô hạn).")
                new_stock = stk

            new_max = old_item["max_per_user"]
            if max_per_user is not None:
                mpu = int(max_per_user)
                if mpu < 1 or mpu > 99:
                    raise ShopError("Giới hạn sở hữu mỗi người phải từ 1 đến 99.")
                new_max = mpu

            new_enabled = 1 if old_item["enabled"] else 0
            if enabled is not None:
                new_enabled = 1 if bool(enabled) else 0

            conn.execute(
                """
                UPDATE shop_items
                SET name = ?, description = ?, price = ?, stock = ?, max_per_user = ?, enabled = ?
                WHERE guild_id = ? AND id = ?
                """,
                (new_name, new_desc, new_price, new_stock, new_max, new_enabled, gid, iid),
            )
            updated_row = conn.execute(
                "SELECT * FROM shop_items WHERE guild_id = ? AND id = ?",
                (gid, iid),
            ).fetchone()
            return {"old": old_item, "item": _row_to_item(updated_row)}

    def delete_shop_item(self, guild_id: int | str, item_id: int) -> bool:
        with self._lock, self._connect(write=True) as conn:
            cur = conn.execute(
                "DELETE FROM shop_items WHERE guild_id = ? AND id = ?",
                (str(guild_id), int(item_id)),
            )
            return int(cur.rowcount or 0) > 0

    def buy_shop_item(
        self,
        guild_id: int | str,
        user_id: int | str,
        item_id: int,
        *,
        quantity: int = 1,
        discount_pct: int = 0,
        wandering_merchant_active: bool = False,
    ) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        qty = int(quantity)
        if qty < 1:
            raise ShopError("Số lượng mua phải lớn hơn hoặc bằng 1.")
        if qty > 99:
            raise ShopError("Chỉ có thể mua tối đa **99** vật phẩm mỗi lần.")

        with self._lock, self._connect(write=True) as conn:
            item = conn.execute(
                "SELECT * FROM shop_items WHERE guild_id = ? AND id = ? AND enabled = 1",
                (gid, int(item_id)),
            ).fetchone()
            if item is None:
                raise ShopError("Không tìm thấy vật phẩm này trong cửa hàng.")

            if item["item_type"] == "role" and qty > 1:
                raise ShopError("Vật phẩm loại Role chỉ có thể mua số lượng **1** mỗi lần.")

            stock = int(item["stock"])
            if stock == 0:
                raise ShopError("Vật phẩm này đã hết hàng.")
            if stock > 0 and stock < qty:
                raise ShopError(f"Kho chỉ còn **{stock}** vật phẩm này (bạn muốn mua **{qty}**).")

            inv_row = conn.execute(
                "SELECT quantity FROM user_inventory WHERE guild_id = ? AND user_id = ? AND item_id = ?",
                (gid, uid, int(item_id)),
            ).fetchone()
            owned = int(inv_row["quantity"]) if inv_row else 0
            max_per = int(item["max_per_user"])
            if owned >= max_per:
                raise ShopError(f"Bạn đã sở hữu tối đa ({owned}/{max_per}) vật phẩm này.")
            if owned + qty > max_per:
                remain = max(0, max_per - owned)
                raise ShopError(
                    f"Bạn chỉ có thể mua thêm tối đa **{remain}** vật phẩm này (đang sở hữu {owned}/{max_per})."
                )

            raw_price = int(item["price"])
            eff_discount = 0 if item["effect_code"] == "mute_special_30m" else max(0, min(15, int(discount_pct or 0)))
            unit_price = max(1, (raw_price * (100 - eff_discount)) // 100) if eff_discount > 0 else raw_price

            # Kỳ Ngộ Thương Nhân Lang Thang: giảm 50% cho lần mua đầu tiên của mỗi vật phẩm trong 2h
            merchant_used_now = False
            merchant_used_ids: list[int] = []
            merchant_exp = 0
            if wandering_merchant_active and item["effect_code"] != "mute_special_30m":
                d_row = conn.execute(
                    """
                    SELECT expires_at FROM user_destinies
                    WHERE guild_id = ? AND user_id = ? AND layer = 'acquired'
                      AND destiny_code = 'thuong_nhan_lang_thang' AND expires_at > ?
                    ORDER BY expires_at DESC LIMIT 1
                    """,
                    (gid, uid, now),
                ).fetchone()
                if d_row is not None:
                    merchant_exp = int(d_row["expires_at"])
                    b_row = conn.execute(
                        "SELECT expires_at, meta_json FROM user_buffs WHERE guild_id = ? AND user_id = ? AND buff_type = 'wandering_merchant_used'",
                        (gid, uid),
                    ).fetchone()
                    if b_row is not None and int(b_row["expires_at"]) == merchant_exp:
                        try:
                            merchant_used_ids = [int(x) for x in json.loads(b_row["meta_json"] or "[]")]
                        except Exception:
                            merchant_used_ids = []
                    if int(item_id) not in merchant_used_ids:
                        merchant_used_now = True
                        merchant_used_ids.append(int(item_id))

            if merchant_used_now:
                first_unit_price = max(1, (raw_price * 50) // 100)
                total_price = first_unit_price + unit_price * (qty - 1)
                eff_discount = 50 if qty == 1 else eff_discount
            else:
                total_price = unit_price * qty
            original_total_price = raw_price * qty

            wallet = self._ensure_wallet_row(conn, gid, uid, now)
            bal = int(wallet["balance"])
            if bal < total_price:
                raise InsufficientFundsError(bal, total_price)

            new_bal = bal - total_price
            conn.execute(
                "UPDATE wallets SET balance = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (new_bal, now, gid, uid),
            )
            if merchant_used_now and merchant_exp > 0:
                conn.execute(
                    """
                    INSERT INTO user_buffs (guild_id, user_id, buff_type, expires_at, charges, meta_json, updated_at)
                    VALUES (?, ?, 'wandering_merchant_used', ?, 0, ?, ?)
                    ON CONFLICT(guild_id, user_id, buff_type)
                    DO UPDATE SET expires_at = excluded.expires_at, meta_json = excluded.meta_json, updated_at = excluded.updated_at
                    """,
                    (gid, uid, merchant_exp, json.dumps(merchant_used_ids), now),
                )
            if stock > 0:
                conn.execute(
                    "UPDATE shop_items SET stock = stock - ? WHERE id = ?",
                    (qty, int(item_id)),
                )
            conn.execute(
                """
                INSERT INTO user_inventory (guild_id, user_id, item_id, quantity, acquired_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(guild_id, user_id, item_id)
                DO UPDATE SET quantity = quantity + excluded.quantity, acquired_at = excluded.acquired_at
                """,
                (gid, uid, int(item_id), qty, now),
            )
            self._insert_tx(
                conn,
                gid=gid,
                uid=uid,
                delta=-total_price,
                balance_after=new_bal,
                tx_type="shop_buy",
                source="shop",
                meta={
                    "item_id": int(item_id),
                    "item_name": item["name"],
                    "quantity": qty,
                    "unit_price": unit_price,
                    "discount_pct": eff_discount,
                },
                now=now,
            )
            return {
                "item": {
                    "id": int(item["id"]),
                    "name": item["name"],
                    "description": item["description"],
                    "price": unit_price,
                    "original_price": raw_price,
                    "item_type": item["item_type"],
                    "role_id": item["role_id"],
                    "effect_code": item["effect_code"],
                },
                "quantity": qty,
                "unit_price": unit_price,
                "total_price": total_price,
                "original_unit_price": raw_price,
                "original_total_price": original_total_price,
                "discount_applied": eff_discount,
                "balance_after": new_bal,
                "owned_after": owned + qty,
            }

    def refund_shop_purchase(
        self,
        guild_id: int | str,
        user_id: int | str,
        item_id: int,
        price: int,
        quantity: int = 1,
    ) -> None:
        """Roll back a shop purchase if Discord role assignment fails."""
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        qty = max(1, int(quantity))
        with self._lock, self._connect(write=True) as conn:
            wallet = self._ensure_wallet_row(conn, gid, uid, now)
            new_bal = int(wallet["balance"]) + int(price)
            conn.execute(
                "UPDATE wallets SET balance = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (new_bal, now, gid, uid),
            )
            conn.execute(
                "UPDATE shop_items SET stock = CASE WHEN stock >= 0 THEN stock + ? ELSE stock END WHERE id = ?",
                (qty, int(item_id)),
            )
            conn.execute(
                """
                UPDATE user_inventory SET quantity = MAX(0, quantity - ?)
                WHERE guild_id = ? AND user_id = ? AND item_id = ?
                """,
                (qty, gid, uid, int(item_id)),
            )
            conn.execute(
                "DELETE FROM user_inventory WHERE guild_id = ? AND user_id = ? AND item_id = ? AND quantity <= 0",
                (gid, uid, int(item_id)),
            )
            self._insert_tx(
                conn,
                gid=gid,
                uid=uid,
                delta=int(price),
                balance_after=new_bal,
                tx_type="shop_refund",
                source="shop",
                meta={"item_id": int(item_id), "quantity": qty, "reason": "role_assign_failed"},
                now=now,
            )

    def get_user_inventory(self, guild_id: int | str, user_id: int | str) -> list[dict[str, Any]]:
        gid, uid = str(guild_id), str(user_id)
        with self._lock, self._connect(write=False) as conn:
            rows = conn.execute(
                """
                SELECT ui.item_id, ui.quantity, ui.acquired_at,
                       si.name, si.description, si.price, si.item_type, si.role_id,
                       si.effect_code, si.effect_meta
                FROM user_inventory ui
                JOIN shop_items si ON si.id = ui.item_id
                WHERE ui.guild_id = ? AND ui.user_id = ? AND ui.quantity > 0
                ORDER BY ui.acquired_at DESC
                """,
                (gid, uid),
            ).fetchall()
        results: list[dict[str, Any]] = []
        for r in rows:
            meta = {}
            if r["effect_meta"]:
                try:
                    meta = json.loads(r["effect_meta"])
                except Exception:
                    meta = {}
            results.append(
                {
                    "item_id": int(r["item_id"]),
                    "name": r["name"],
                    "description": r["description"],
                    "price": int(r["price"]),
                    "item_type": r["item_type"],
                    "role_id": r["role_id"],
                    "effect_code": r["effect_code"],
                    "effect_meta": meta,
                    "quantity": int(r["quantity"]),
                    "acquired_at": int(r["acquired_at"]),
                }
            )
        return results

    def consume_inventory_by_effect(
        self,
        guild_id: int | str,
        user_id: int | str,
        effect_code: str,
    ) -> dict[str, Any] | None:
        with self._lock, self._connect(write=True) as conn:
            return self._consume_inventory_by_effect_locked(conn, str(guild_id), str(user_id), effect_code)

    def grant_inventory_by_effect(
        self,
        guild_id: int | str,
        user_id: int | str,
        effect_code: str,
        qty: int = 1,
    ) -> bool:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self._lock, self._connect(write=True) as conn:
            item = conn.execute(
                "SELECT id FROM shop_items WHERE guild_id = ? AND effect_code = ? LIMIT 1",
                (gid, effect_code),
            ).fetchone()
            if item is None:
                return False
            conn.execute(
                """
                INSERT INTO user_inventory (guild_id, user_id, item_id, quantity, acquired_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(guild_id, user_id, item_id)
                DO UPDATE SET quantity = quantity + excluded.quantity, acquired_at = excluded.acquired_at
                """,
                (gid, uid, int(item["id"]), max(1, int(qty)), now),
            )
            return True

    def count_inventory_by_effect(self, guild_id: int | str, user_id: int | str, effect_code: str) -> int:
        gid, uid = str(guild_id), str(user_id)
        with self._lock, self._connect(write=False) as conn:
            row = conn.execute(
                """
                SELECT COALESCE(SUM(ui.quantity), 0) AS total
                FROM user_inventory ui
                JOIN shop_items si ON si.id = ui.item_id
                WHERE ui.guild_id = ? AND ui.user_id = ? AND si.effect_code = ?
                """,
                (gid, uid, effect_code),
            ).fetchone()
            return int(row["total"]) if row else 0

    def get_all_passive_item_counts(self, guild_id: int | str, user_id: int | str) -> dict[str, int]:
        gid, uid = str(guild_id), str(user_id)
        with self._lock, self._connect(write=False) as conn:
            rows = conn.execute(
                """
                SELECT si.effect_code, SUM(ui.quantity) AS qty
                FROM user_inventory ui
                JOIN shop_items si ON si.id = ui.item_id
                WHERE ui.guild_id = ? AND ui.user_id = ? AND ui.quantity > 0 AND si.effect_code IS NOT NULL
                GROUP BY si.effect_code
                """,
                (gid, uid),
            ).fetchall()
        return {r["effect_code"]: int(r["qty"]) for r in rows}

    # --- Buffs, Badges, Nick Pranks ---

    def set_timed_buff(
        self,
        guild_id: int | str,
        user_id: int | str,
        buff_type: str,
        duration_sec: int,
        *,
        meta: dict[str, Any] | None = None,
        stack: bool = True,
    ) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self._lock, self._connect(write=True) as conn:
            row = conn.execute(
                "SELECT expires_at, meta_json FROM user_buffs WHERE guild_id = ? AND user_id = ? AND buff_type = ?",
                (gid, uid, buff_type),
            ).fetchone()
            base_ts = max(now, int(row["expires_at"])) if (stack and row is not None) else now
            new_exp = base_ts + max(1, int(duration_sec))
            meta_str = json.dumps(meta or {}, ensure_ascii=False)
            conn.execute(
                """
                INSERT INTO user_buffs (guild_id, user_id, buff_type, expires_at, charges, meta_json, updated_at)
                VALUES (?, ?, ?, ?, 0, ?, ?)
                ON CONFLICT(guild_id, user_id, buff_type)
                DO UPDATE SET expires_at = excluded.expires_at, meta_json = excluded.meta_json, updated_at = excluded.updated_at
                """,
                (gid, uid, buff_type, new_exp, meta_str, now),
            )
        return {"buff_type": buff_type, "expires_at": new_exp, "meta": meta or {}}

    def set_persistent_buff(
        self,
        guild_id: int | str,
        user_id: int | str,
        buff_type: str,
        meta: dict[str, Any],
    ) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        meta_str = json.dumps(meta, ensure_ascii=False)
        with self._lock, self._connect(write=True) as conn:
            conn.execute(
                """
                INSERT INTO user_buffs (guild_id, user_id, buff_type, expires_at, charges, meta_json, updated_at)
                VALUES (?, ?, ?, 0, 0, ?, ?)
                ON CONFLICT(guild_id, user_id, buff_type)
                DO UPDATE SET meta_json = excluded.meta_json, updated_at = excluded.updated_at
                """,
                (gid, uid, buff_type, meta_str, now),
            )
        return {"buff_type": buff_type, "expires_at": 0, "meta": meta}

    def get_active_buff(self, guild_id: int | str, user_id: int | str, buff_type: str) -> dict[str, Any] | None:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self._lock, self._connect(write=False) as conn:
            row = conn.execute(
                "SELECT * FROM user_buffs WHERE guild_id = ? AND user_id = ? AND buff_type = ?",
                (gid, uid, buff_type),
            ).fetchone()
        if row is None:
            return None
        exp = int(row["expires_at"])
        if exp > 0 and exp <= now:
            return None
        meta = {}
        if row["meta_json"]:
            try:
                meta = json.loads(row["meta_json"])
            except Exception:
                meta = {}
        return {
            "buff_type": row["buff_type"],
            "expires_at": exp,
            "charges": int(row["charges"]),
            "meta": meta,
            "updated_at": int(row["updated_at"]),
        }

    def get_all_user_buffs(self, guild_id: int | str, user_id: int | str) -> dict[str, dict[str, Any]]:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self._lock, self._connect(write=False) as conn:
            rows = conn.execute(
                "SELECT * FROM user_buffs WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchall()
        out: dict[str, dict[str, Any]] = {}
        for r in rows:
            exp = int(r["expires_at"])
            if exp > 0 and exp <= now:
                continue
            meta = {}
            if r["meta_json"]:
                try:
                    meta = json.loads(r["meta_json"])
                except Exception:
                    meta = {}
            out[r["buff_type"]] = {
                "buff_type": r["buff_type"],
                "expires_at": exp,
                "charges": int(r["charges"]),
                "meta": meta,
            }
        return out

    def get_all_dashboard_badges(self, guild_id: int | str) -> dict[str, dict[str, str]]:
        gid = str(guild_id)
        with self._lock, self._connect(write=False) as conn:
            rows = conn.execute(
                "SELECT user_id, meta_json FROM user_buffs WHERE guild_id = ? AND buff_type = 'dashboard_badge'",
                (gid,),
            ).fetchall()
        badges: dict[str, dict[str, str]] = {}
        for r in rows:
            try:
                meta = json.loads(r["meta_json"] or "{}")
            except Exception:
                continue
            label = str(meta.get("label") or "").strip()
            if label:
                badges[r["user_id"]] = {
                    "label": label[:24],
                    "color": str(meta.get("color") or "#7aa7ce"),
                }
        return badges

    def save_nick_prank(
        self,
        guild_id: int | str,
        target_user_id: int | str,
        actor_user_id: int | str,
        original_nick: str | None,
        prank_nick: str,
        expires_at: int,
    ) -> None:
        with self._lock, self._connect(write=True) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO active_nick_pranks (
                    guild_id, target_user_id, actor_user_id, original_nick, prank_nick, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (str(guild_id), str(target_user_id), str(actor_user_id), original_nick, prank_nick, int(expires_at)),
            )

    def get_nick_prank(self, guild_id: int | str, target_user_id: int | str) -> dict[str, Any] | None:
        now = int(time.time())
        with self._lock, self._connect(write=False) as conn:
            row = conn.execute(
                "SELECT * FROM active_nick_pranks WHERE guild_id = ? AND target_user_id = ? AND expires_at > ?",
                (str(guild_id), str(target_user_id), now),
            ).fetchone()
        return dict(row) if row else None

    def get_expired_nick_pranks(self) -> list[dict[str, Any]]:
        now = int(time.time())
        with self._lock, self._connect(write=False) as conn:
            rows = conn.execute(
                "SELECT * FROM active_nick_pranks WHERE expires_at <= ?",
                (now,),
            ).fetchall()
        return [dict(r) for r in rows]

    def delete_nick_prank(self, guild_id: int | str, target_user_id: int | str) -> None:
        with self._lock, self._connect(write=True) as conn:
            conn.execute(
                "DELETE FROM active_nick_pranks WHERE guild_id = ? AND target_user_id = ?",
                (str(guild_id), str(target_user_id)),
            )

    # --- Tài Xỉu 24/7 Rounds & History ---

    def get_latest_taixiu_round_no(self, guild_id: int | str) -> int:
        with self._lock, self._connect(write=False) as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(round_no), 0) AS max_no FROM taixiu_rounds WHERE guild_id = ?",
                (str(guild_id),),
            ).fetchone()
            return int(row["max_no"]) if row else 0

    def record_taixiu_round(
        self,
        guild_id: int | str,
        round_no: int,
        d1: int,
        d2: int,
        d3: int,
        *,
        pvp_tai_total: int = 0,
        pvp_xiu_total: int = 0,
        pve_total: int = 0,
    ) -> dict[str, Any]:
        gid = str(guild_id)
        total = int(d1) + int(d2) + int(d3)
        is_triple = 1 if (d1 == d2 == d3) else 0
        if is_triple:
            result_tx = "triple"
            result_oe = "triple"
        else:
            result_tx = "tai" if total >= 11 else "xiu"
            result_oe = "chan" if (total % 2 == 0) else "le"
        now = int(time.time())

        with self._lock, self._connect(write=True) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO taixiu_rounds (
                    guild_id, round_no, d1, d2, d3, total, result_tx, result_oe, is_triple,
                    pvp_tai_total, pvp_xiu_total, pve_total, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    gid,
                    int(round_no),
                    int(d1),
                    int(d2),
                    int(d3),
                    total,
                    result_tx,
                    result_oe,
                    is_triple,
                    int(pvp_tai_total),
                    int(pvp_xiu_total),
                    int(pve_total),
                    now,
                ),
            )
        return {
            "round_no": int(round_no),
            "d1": int(d1),
            "d2": int(d2),
            "d3": int(d3),
            "total": total,
            "result_tx": result_tx,
            "result_oe": result_oe,
            "is_triple": bool(is_triple),
            "created_at": now,
        }

    def get_taixiu_history(self, guild_id: int | str, limit: int = 100) -> list[dict[str, Any]]:
        lim = max(1, min(200, int(limit)))
        with self._lock, self._connect(write=False) as conn:
            rows = conn.execute(
                "SELECT * FROM taixiu_rounds WHERE guild_id = ? ORDER BY round_no DESC LIMIT ?",
                (str(guild_id), lim),
            ).fetchall()
        return [
            {
                "round_no": int(r["round_no"]),
                "d1": int(r["d1"]),
                "d2": int(r["d2"]),
                "d3": int(r["d3"]),
                "total": int(r["total"]),
                "result_tx": r["result_tx"],
                "result_oe": r["result_oe"],
                "is_triple": bool(r["is_triple"]),
                "pvp_tai_total": int(r["pvp_tai_total"]),
                "pvp_xiu_total": int(r["pvp_xiu_total"]),
                "pve_total": int(r["pve_total"]),
                "created_at": int(r["created_at"]),
            }
            for r in rows
        ]

    def settle_taixiu_user_bet(
        self,
        guild_id: int | str,
        user_id: int | str,
        *,
        stake: int,
        payout: int,
        won: bool,
        is_pve: bool,
        source: str,
        round_no: int,
        rng: random.Random | None = None,
    ) -> dict[str, Any]:
        """Settle a single user's bet on the 24/7 Tài Xỉu table (updates casino stats & auto-applies PvE Story/insurance)."""
        gid, uid = str(guild_id), str(user_id)
        amt = max(0, int(stake))
        pay = max(0, int(payout))
        now = int(time.time())

        with self._lock, self._connect(write=True) as conn:
            row = self._ensure_wallet_row(conn, gid, uid, now)
            new_bal = int(row["balance"]) + pay
            net_profit = max(0, pay - amt)
            net_loss = max(0, amt - pay)

            conn.execute(
                """
                UPDATE wallets
                SET balance = ?,
                    total_wagered = total_wagered + ?,
                    total_won = total_won + ?,
                    total_lost = total_lost + ?,
                    total_earned_games = total_earned_games + ?,
                    games_played = games_played + 1,
                    games_won = games_won + ?,
                    updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (new_bal, amt, pay, net_loss, net_profit, 1 if won else 0, now, gid, uid),
            )
            if pay > 0:
                self._insert_tx(
                    conn,
                    gid=gid,
                    uid=uid,
                    delta=pay,
                    balance_after=new_bal,
                    tx_type="taixiu_win" if won else "taixiu_refund",
                    source=source,
                    meta={"round_no": int(round_no), "stake": amt, "payout": pay},
                    now=now,
                )
            story_fx = {
                "story_win_bonus": 0,
                "story_loss_save": 0,
                "story_cashback": 0,
                "story_daily_cap_hit": False,
                "skip_insurance": False,
            }
            story_unlocks: list[dict[str, Any]] = []
            ins_refund, ins_label = (0, None)
            if is_pve:
                story_fx = self._apply_story_pve_effects_locked(
                    conn,
                    gid,
                    uid,
                    wager=amt,
                    payout=pay,
                    won=won,
                    game_type="taixiu_pve",
                    surrendered=False,
                    now=now,
                    rng=rng,
                )
                new_bal += story_fx["story_win_bonus"] + story_fx["story_loss_save"] + story_fx["story_cashback"]
                payout_effective = pay + story_fx["story_loss_save"] + story_fx["story_cashback"]
                if not won and not story_fx["skip_insurance"] and payout_effective < amt:
                    ins_refund, ins_label = self._apply_pve_insurance_locked(
                        conn, gid, uid, amt, payout_effective, source, now
                    )
                    new_bal += ins_refund
                story_unlocks = self._track_story_pve_progress_locked(
                    conn,
                    gid,
                    uid,
                    game_type="taixiu_pve",
                    wager=amt,
                    payout=pay,
                    won=won,
                    details={"round_no": int(round_no), "source": source},
                    now=now,
                )
            return {
                "balance": new_bal,
                "payout": pay + story_fx["story_win_bonus"],
                "insurance_refund": ins_refund,
                "insurance_label": ins_label,
                "story_win_bonus": story_fx["story_win_bonus"],
                "story_loss_save": story_fx["story_loss_save"],
                "story_cashback": story_fx["story_cashback"],
                "story_daily_cap_hit": story_fx["story_daily_cap_hit"],
                "story_unlocks": story_unlocks,
            }

    # --- Queries, Leaderboards & Summaries ---

    def get_transactions(
        self,
        guild_id: int | str,
        *,
        user_id: int | str | None = None,
        page: int = 1,
        page_size: int = 15,
    ) -> dict[str, Any]:
        gid = str(guild_id)
        page = max(1, int(page))
        page_size = max(1, min(100, int(page_size)))
        offset = (page - 1) * page_size
        where = "guild_id = ?"
        params: list[Any] = [gid]
        if user_id is not None:
            where += " AND user_id = ?"
            params.append(str(user_id))

        with self._lock, self._connect(write=False) as conn:
            total = int(conn.execute(f"SELECT COUNT(*) FROM transactions WHERE {where}", params).fetchone()[0])
            rows = conn.execute(
                f"SELECT * FROM transactions WHERE {where} ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                [*params, page_size, offset],
            ).fetchall()

        items = []
        for r in rows:
            meta = None
            if r["meta_json"]:
                try:
                    meta = json.loads(r["meta_json"])
                except Exception:
                    meta = None
            items.append(
                {
                    "id": int(r["id"]),
                    "user_id": r["user_id"],
                    "delta": int(r["delta"]),
                    "balance_after": int(r["balance_after"]),
                    "tx_type": r["tx_type"],
                    "source": r["source"],
                    "counterparty_id": r["counterparty_id"],
                    "meta": meta,
                    "created_at": int(r["created_at"]),
                }
            )
        return {
            "items": items,
            "total": total,
            "page": page,
            "total_pages": max(1, (total + page_size - 1) // page_size),
        }

    def get_leaderboard(
        self,
        guild_id: int | str,
        *,
        sort_by: str = "net_worth",
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        gid = str(guild_id)
        limit = max(1, min(100, int(limit)))
        if sort_by == "casino_profit":
            order_sql = "(total_won - total_wagered) DESC, games_won DESC"
            extra_where = "AND games_played > 0"
        elif sort_by == "activity":
            order_sql = "total_earned_activity DESC"
            extra_where = "AND total_earned_activity > 0"
        else:
            order_sql = "(balance + bank) DESC, balance DESC"
            extra_where = "AND (balance + bank) > 0"

        with self._lock, self._connect(write=False) as conn:
            rows = conn.execute(
                f"SELECT * FROM wallets WHERE guild_id = ? {extra_where} ORDER BY {order_sql} LIMIT ?",
                (gid, limit),
            ).fetchall()
        return [self._row_to_wallet(r, gid, r["user_id"]) for r in rows]

    def get_economy_summary(self, guild_id: int | str) -> dict[str, Any]:
        gid = str(guild_id)
        cutoff_24h = int(time.time()) - 86400
        with self._lock, self._connect(write=False) as conn:
            agg = conn.execute(
                """
                SELECT
                    COUNT(*) AS wallet_count,
                    COALESCE(SUM(balance), 0) AS total_wallet,
                    COALESCE(SUM(bank), 0) AS total_bank,
                    COALESCE(SUM(total_earned_activity), 0) AS total_activity_earned,
                    COALESCE(SUM(total_wagered), 0) AS total_wagered,
                    COALESCE(SUM(games_played), 0) AS total_games
                FROM wallets WHERE guild_id = ?
                """,
                (gid,),
            ).fetchone()
            matches_24h = int(
                conn.execute(
                    "SELECT COUNT(*) FROM casino_matches WHERE guild_id = ? AND created_at >= ?",
                    (gid, cutoff_24h),
                ).fetchone()[0]
            )
            shop_count = int(
                conn.execute(
                    "SELECT COUNT(*) FROM shop_items WHERE guild_id = ? AND enabled = 1",
                    (gid,),
                ).fetchone()[0]
            )

        total_wallet = int(agg["total_wallet"])
        total_bank = int(agg["total_bank"])
        return {
            "currency_name": currency_name(),
            "currency_symbol": currency_symbol(),
            "wallet_count": int(agg["wallet_count"]),
            "total_wallet": total_wallet,
            "total_bank": total_bank,
            "total_supply": total_wallet + total_bank,
            "total_activity_earned": int(agg["total_activity_earned"]),
            "total_wagered": int(agg["total_wagered"]),
            "total_games": int(agg["total_games"]),
            "matches_24h": matches_24h,
            "shop_item_count": shop_count,
        }

    # --- Cultivation & Khí Vận (Quỷ Cốc Bát Hoang) ---

    def get_destiny_modifiers(self, guild_id: int | str, user_id: int | str) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        now_m = time.monotonic()
        cached = self._mod_cache.get((gid, uid))
        if cached and cached[0] > now_m:
            return cached[1]
        now = int(time.time())
        with self._lock, self._connect(write=False) as conn:
            mods = self._compute_modifiers_locked(conn, gid, uid, now)
        self._mod_cache[(gid, uid)] = (now_m + 20.0, mods)
        return mods

    @staticmethod
    def _format_destiny_row(r: sqlite3.Row) -> dict[str, Any]:
        d_def = ALL_DESTINIES.get(r["destiny_code"])
        return {
            "id": int(r["id"]),
            "layer": r["layer"],
            "slot_idx": int(r["slot_idx"]),
            "code": r["destiny_code"],
            "name": d_def.name if d_def else r["destiny_code"],
            "rarity": d_def.rarity if d_def else r["rarity"],
            "summary": d_def.summary if d_def else "",
            "locked": bool(r["locked"]),
            "expires_at": int(r["expires_at"]),
        }

    def get_cultivation_profile(self, guild_id: int | str, user_id: int | str) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self._lock, self._connect(write=True) as conn:
            c_row = self._ensure_cultivation_row(conn, gid, uid, now)
            d_rows = conn.execute(
                """
                SELECT * FROM user_destinies
                WHERE guild_id = ? AND user_id = ? AND (expires_at = 0 OR expires_at > ?)
                ORDER BY layer ASC, slot_idx ASC, id ASC
                """,
                (gid, uid, now),
            ).fetchall()

        innate: list[dict[str, Any]] = []
        innate_draft: list[dict[str, Any]] = []
        innate_reroll: list[dict[str, Any]] = []
        breakthrough: list[dict[str, Any]] = []
        acquired: list[dict[str, Any]] = []
        active_codes: list[str] = []

        for r in d_rows:
            entry = self._format_destiny_row(r)
            if r["layer"] == "innate":
                innate.append(entry)
                active_codes.append(entry["code"])
            elif r["layer"] == "innate_draft":
                innate_draft.append(entry)
            elif r["layer"] == "innate_reroll":
                innate_reroll.append(entry)
            elif r["layer"] == "breakthrough":
                breakthrough.append(entry)
                active_codes.append(entry["code"])
            elif r["layer"] == "acquired":
                acquired.append(entry)
                active_codes.append(entry["code"])

        realm_idx = int(c_row["realm_idx"])
        realm = get_realm_info(realm_idx)
        next_realm = get_next_realm_info(realm_idx)
        return {
            "realm_idx": realm_idx,
            "realm": realm,
            "next_realm": next_realm,
            "exp": int(c_row["exp"]),
            "free_rerolls_left": int(c_row["free_rerolls_left"]),
            "pity_counter": int(c_row["pity_counter"]),
            "last_event_ts": int(c_row["last_event_ts"]),
            "innate": innate,
            "innate_draft": innate_draft,
            "innate_reroll": innate_reroll,
            "breakthrough": breakthrough,
            "acquired": acquired,
            "has_initialized_innate": len(innate) > 0,
            "modifiers": compute_modifiers(active_codes),
        }

    def add_cultivation_exp(
        self,
        guild_id: int | str,
        user_id: int | str,
        base_exp: int,
        *,
        extra_pct: int = 0,
    ) -> dict[str, Any]:
        base = max(0, int(base_exp))
        if base <= 0:
            return {"added_exp": 0, "exp": 0, "realm_idx": 0}
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        global_mult = float(config.get_nested("CULTIVATION_CONFIG.exp_multiplier", 1.0) or 1.0)
        with self._lock, self._connect(write=True) as conn:
            c_row = self._ensure_cultivation_row(conn, gid, uid, now)
            mods = self._compute_modifiers_locked(conn, gid, uid, now)
            pet_bonuses = self._get_pet_bonuses_locked(conn, gid, uid)
            pw_effects = self._get_effective_pathway_effects_locked(conn, gid, uid)
            total_pct = (
                int(mods.get("exp_pct", 0))
                + max(0, int(extra_pct))
                + int(pet_bonuses["exp_pct"])
                + int(pw_effects.get("exp_bonus_pct", 0))
            )
            added = max(1, int(round(base * global_mult * (1.0 + total_pct / 100.0))))
            new_exp = int(c_row["exp"]) + added
            conn.execute(
                "UPDATE user_cultivation SET exp = ?, last_exp_ts = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (new_exp, now, now, gid, uid),
            )
            return {"added_exp": added, "exp": new_exp, "realm_idx": int(c_row["realm_idx"])}

    def save_innate_destinies(
        self,
        guild_id: int | str,
        user_id: int | str,
        entries: list[tuple[int, str, str, bool]],
        *,
        decrement_free: bool = False,
        pity_action: str = "none",
    ) -> None:
        """Save 3 innate destiny slots: entries = [(slot_idx, code, rarity, locked), ...]."""
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self._lock, self._connect(write=True) as conn:
            c_row = self._ensure_cultivation_row(conn, gid, uid, now)
            free_left = int(c_row["free_rerolls_left"])
            pity = int(c_row["pity_counter"])
            if decrement_free:
                free_left = max(0, free_left - 1)
            if pity_action == "reset":
                pity = 0
            elif pity_action == "increment":
                pity += 1

            conn.execute(
                "UPDATE user_cultivation SET free_rerolls_left = ?, pity_counter = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (free_left, pity, now, gid, uid),
            )
            conn.execute(
                "DELETE FROM user_destinies WHERE guild_id = ? AND user_id = ? AND layer IN ('innate', 'innate_draft', 'innate_reroll')",
                (gid, uid),
            )
            for slot_idx, code, rarity, locked in entries:
                conn.execute(
                    """
                    INSERT INTO user_destinies (
                        guild_id, user_id, layer, slot_idx, destiny_code, rarity, locked, expires_at, created_at
                    ) VALUES (?, ?, 'innate', ?, ?, ?, ?, 0, ?)
                    """,
                    (gid, uid, int(slot_idx), code, rarity, 1 if locked else 0, now),
                )
            self._check_innate_story_unlock_locked(conn, gid, uid, now)
        self._invalidate_mod_cache(gid, uid)

    def save_innate_draft(
        self,
        guild_id: int | str,
        user_id: int | str,
        entries: list[tuple[int, str, str, bool]],
        *,
        decrement_free: bool = False,
    ) -> int:
        """Persist unconfirmed first-time innate draft slots without activating modifiers."""
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self._lock, self._connect(write=True) as conn:
            already_confirmed = conn.execute(
                "SELECT 1 FROM user_destinies WHERE guild_id = ? AND user_id = ? AND layer = 'innate' LIMIT 1",
                (gid, uid),
            ).fetchone()
            if already_confirmed is not None:
                raise EconomyError("Bạn đã xác định Tiên Thiên Khí Vận rồi.")

            c_row = self._ensure_cultivation_row(conn, gid, uid, now)
            free_left = int(c_row["free_rerolls_left"])
            if decrement_free:
                if free_left <= 0:
                    raise EconomyError("Bạn đã hết lượt roll miễn phí.")
                free_left -= 1
                conn.execute(
                    "UPDATE user_cultivation SET free_rerolls_left = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (free_left, now, gid, uid),
                )

            conn.execute(
                "DELETE FROM user_destinies WHERE guild_id = ? AND user_id = ? AND layer = 'innate_draft'",
                (gid, uid),
            )
            for slot_idx, code, rarity, locked in entries:
                conn.execute(
                    """
                    INSERT INTO user_destinies (
                        guild_id, user_id, layer, slot_idx, destiny_code, rarity, locked, expires_at, created_at
                    ) VALUES (?, ?, 'innate_draft', ?, ?, ?, ?, 0, ?)
                    """,
                    (gid, uid, int(slot_idx), code, rarity, 1 if locked else 0, now),
                )
        return free_left

    def confirm_innate_draft(
        self,
        guild_id: int | str,
        user_id: int | str,
        entries: list[tuple[int, str, str, bool]],
    ) -> None:
        """Promote first-time innate draft slots to active `innate` layer and finalize initialization."""
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self._lock, self._connect(write=True) as conn:
            already_confirmed = conn.execute(
                "SELECT 1 FROM user_destinies WHERE guild_id = ? AND user_id = ? AND layer = 'innate' LIMIT 1",
                (gid, uid),
            ).fetchone()
            if already_confirmed is not None:
                raise EconomyError("Bạn đã xác định Tiên Thiên Khí Vận rồi.")

            self._ensure_cultivation_row(conn, gid, uid, now)
            conn.execute(
                "UPDATE user_cultivation SET free_rerolls_left = 0, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (now, gid, uid),
            )
            conn.execute(
                "DELETE FROM user_destinies WHERE guild_id = ? AND user_id = ? AND layer IN ('innate', 'innate_draft', 'innate_reroll')",
                (gid, uid),
            )
            for slot_idx, code, rarity, locked in entries:
                conn.execute(
                    """
                    INSERT INTO user_destinies (
                        guild_id, user_id, layer, slot_idx, destiny_code, rarity, locked, expires_at, created_at
                    ) VALUES (?, ?, 'innate', ?, ?, ?, ?, 0, ?)
                    """,
                    (gid, uid, int(slot_idx), code, rarity, 1 if locked else 0, now),
                )
            self._check_innate_story_unlock_locked(conn, gid, uid, now)
        self._invalidate_mod_cache(gid, uid)

    def begin_tay_tuy_reroll(
        self,
        guild_id: int | str,
        user_id: int | str,
        *,
        rolled_entries: list[tuple[int, str, str, bool]] | None = None,
    ) -> dict[str, Any]:
        """Atomically consume 1 Tẩy Tủy Đan, update pity, and store 3 pending innate choices.

        If a 3-slot `innate_reroll` draft is already pending (e.g. after timeout or restart),
        resume it without consuming another pill or changing pity.
        """
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self._lock, self._connect(write=True) as conn:
            c_row = self._ensure_cultivation_row(conn, gid, uid, now)
            old_rows = conn.execute(
                """
                SELECT * FROM user_destinies
                WHERE guild_id = ? AND user_id = ? AND layer = 'innate'
                ORDER BY slot_idx ASC, id ASC
                """,
                (gid, uid),
            ).fetchall()
            if not old_rows:
                raise EconomyError(
                    "Hãy dùng `/khivan` nhận 3 Tiên Thiên Khí Vận miễn phí lần đầu trước khi dùng Tẩy Tủy Đan!"
                )

            pending_rows = conn.execute(
                """
                SELECT * FROM user_destinies
                WHERE guild_id = ? AND user_id = ? AND layer = 'innate_reroll'
                ORDER BY slot_idx ASC, id ASC
                """,
                (gid, uid),
            ).fetchall()
            if len(pending_rows) == 3:
                cur_pity = int(c_row["pity_counter"])
                return {
                    "resumed": True,
                    "guarantee": False,
                    "hit_high": any(r["rarity"] in ("orange", "red") for r in pending_rows),
                    "pity_before": cur_pity,
                    "pity_after": cur_pity,
                    "old_innate": [self._format_destiny_row(r) for r in old_rows],
                    "new_innate": [self._format_destiny_row(r) for r in pending_rows],
                }

            consumed = self._consume_inventory_by_effect_locked(conn, gid, uid, "tay_tuy_dan")
            if consumed is None:
                raise EconomyError("Bạn chưa có Tẩy Tủy Đan.")

            pity_before = int(c_row["pity_counter"])
            guarantee = pity_before >= 10
            if rolled_entries is not None:
                entries = [
                    (int(slot_idx), str(code), str(rarity), bool(locked))
                    for slot_idx, code, rarity, locked in rolled_entries
                ]
            else:
                new_3 = roll_innate_destinies(3, guarantee_orange_plus=guarantee)
                entries = [(idx, d.code, d.rarity, False) for idx, d in enumerate(new_3)]

            hit_high = any(rarity in ("orange", "red") for _, _, rarity, _ in entries)
            pity_after = 0 if hit_high else pity_before + 1

            conn.execute(
                "UPDATE user_cultivation SET pity_counter = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (pity_after, now, gid, uid),
            )
            conn.execute(
                "DELETE FROM user_destinies WHERE guild_id = ? AND user_id = ? AND layer = 'innate_reroll'",
                (gid, uid),
            )
            for slot_idx, code, rarity, locked in entries:
                conn.execute(
                    """
                    INSERT INTO user_destinies (
                        guild_id, user_id, layer, slot_idx, destiny_code, rarity, locked, expires_at, created_at
                    ) VALUES (?, ?, 'innate_reroll', ?, ?, ?, ?, 0, ?)
                    """,
                    (gid, uid, int(slot_idx), code, rarity, 1 if locked else 0, now),
                )
            new_rows = conn.execute(
                """
                SELECT * FROM user_destinies
                WHERE guild_id = ? AND user_id = ? AND layer = 'innate_reroll'
                ORDER BY slot_idx ASC, id ASC
                """,
                (gid, uid),
            ).fetchall()
            return {
                "resumed": False,
                "guarantee": guarantee,
                "hit_high": hit_high,
                "pity_before": pity_before,
                "pity_after": pity_after,
                "old_innate": [self._format_destiny_row(r) for r in old_rows],
                "new_innate": [self._format_destiny_row(r) for r in new_rows],
            }

    def resolve_tay_tuy_reroll(
        self,
        guild_id: int | str,
        user_id: int | str,
        *,
        keep_new: bool,
        expected_codes: list[str] | None = None,
    ) -> dict[str, Any]:
        """Finalize a pending Tẩy Tủy Đan roll by either applying the new 3 slots or keeping the old 3."""
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self._lock, self._connect(write=True) as conn:
            c_row = self._ensure_cultivation_row(conn, gid, uid, now)
            pending_rows = conn.execute(
                """
                SELECT * FROM user_destinies
                WHERE guild_id = ? AND user_id = ? AND layer = 'innate_reroll'
                ORDER BY slot_idx ASC, id ASC
                """,
                (gid, uid),
            ).fetchall()
            if not pending_rows:
                raise EconomyError("Lựa chọn Tẩy Tủy này đã được xử lý trước đó.")
            if expected_codes is not None and [r["destiny_code"] for r in pending_rows] != list(expected_codes):
                raise EconomyError("Lựa chọn Tẩy Tủy này đã hết hiệu lực hoặc đã được thay thế.")

            if keep_new:
                conn.execute(
                    "DELETE FROM user_destinies WHERE guild_id = ? AND user_id = ? AND layer IN ('innate', 'innate_draft', 'innate_reroll')",
                    (gid, uid),
                )
                for r in pending_rows:
                    conn.execute(
                        """
                        INSERT INTO user_destinies (
                            guild_id, user_id, layer, slot_idx, destiny_code, rarity, locked, expires_at, created_at
                        ) VALUES (?, ?, 'innate', ?, ?, ?, 0, 0, ?)
                        """,
                        (gid, uid, int(r["slot_idx"]), r["destiny_code"], r["rarity"], now),
                    )
                final_rows = conn.execute(
                    """
                    SELECT * FROM user_destinies
                    WHERE guild_id = ? AND user_id = ? AND layer = 'innate'
                    ORDER BY slot_idx ASC, id ASC
                    """,
                    (gid, uid),
                ).fetchall()
                self._check_innate_story_unlock_locked(conn, gid, uid, now)
            else:
                conn.execute(
                    "DELETE FROM user_destinies WHERE guild_id = ? AND user_id = ? AND layer = 'innate_reroll'",
                    (gid, uid),
                )
                final_rows = conn.execute(
                    """
                    SELECT * FROM user_destinies
                    WHERE guild_id = ? AND user_id = ? AND layer = 'innate'
                    ORDER BY slot_idx ASC, id ASC
                    """,
                    (gid, uid),
                ).fetchall()
                self._check_innate_story_unlock_locked(conn, gid, uid, now)

            pity_after = int(c_row["pity_counter"])
            chosen = [self._format_destiny_row(r) for r in final_rows]

        if keep_new:
            self._invalidate_mod_cache(gid, uid)
        return {
            "kept_new": bool(keep_new),
            "innate": chosen,
            "pity_after": pity_after,
        }

    def perform_breakthrough(
        self,
        guild_id: int | str,
        user_id: int | str,
        chosen_code: str,
    ) -> dict[str, Any]:
        """Advance to next cultivation realm, debit breakthrough fee, and bind chosen Nghịch Thiên Cải Mệnh."""
        d_def = ALL_DESTINIES.get(chosen_code)
        if d_def is None or d_def.layer != "breakthrough":
            raise EconomyError("Nghịch Thiên Cải Mệnh được chọn không hợp lệ.")
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())

        with self._lock, self._connect(write=True) as conn:
            c_row = self._ensure_cultivation_row(conn, gid, uid, now)
            cur_idx = int(c_row["realm_idx"])
            next_r = get_next_realm_info(cur_idx)
            if next_r is None:
                raise EconomyError("Bạn đã đạt cảnh giới tối thượng **Đăng Tiên** rồi!")
            cur_exp = int(c_row["exp"])
            req_exp = int(next_r["exp"])
            if cur_exp < req_exp:
                raise EconomyError(f"Chưa đủ Tu Vi để độ kiếp **{next_r['name']}** ({cur_exp:,}/{req_exp:,}).")

            fee = int(next_r["fee"])
            w_row = self._ensure_wallet_row(conn, gid, uid, now)
            bal = int(w_row["balance"])
            if bal < fee:
                raise InsufficientFundsError(bal, fee, f"Không đủ coin trả phí độ kiếp ({bal:,}/{fee:,}).")

            new_bal = bal - fee
            conn.execute(
                "UPDATE wallets SET balance = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (new_bal, now, gid, uid),
            )
            self._insert_tx(
                conn,
                gid=gid,
                uid=uid,
                delta=-fee,
                balance_after=new_bal,
                tx_type="cultivation_breakthrough",
                source=next_r["name"],
                meta={"realm_idx": next_r["idx"], "destiny": chosen_code},
                now=now,
            )

            existing_bt = conn.execute(
                "SELECT COUNT(*) FROM user_destinies WHERE guild_id = ? AND user_id = ? AND layer = 'breakthrough'",
                (gid, uid),
            ).fetchone()[0]
            slot_idx = int(existing_bt)
            # Realm 7 (Đăng Tiên) shares bt_slots=6 with Hóa Thần -> grants bonus Cải Mệnh Phù instead of new slot
            gained_slot = int(next_r["bt_slots"]) > slot_idx
            if gained_slot:
                conn.execute(
                    """
                    INSERT INTO user_destinies (
                        guild_id, user_id, layer, slot_idx, destiny_code, rarity, locked, expires_at, created_at
                    ) VALUES (?, ?, 'breakthrough', ?, ?, ?, 0, 0, ?)
                    """,
                    (gid, uid, slot_idx, d_def.code, d_def.rarity, now),
                )

            conn.execute(
                "UPDATE user_cultivation SET realm_idx = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (int(next_r["idx"]), now, gid, uid),
            )

            bonus_item = False
            if int(next_r["idx"]) >= len(REALMS) - 1:
                # Grant 1 free Cải Mệnh Phù upon reaching Đăng Tiên
                item = conn.execute(
                    "SELECT id FROM shop_items WHERE guild_id = ? AND effect_code = 'cai_menh_phu' LIMIT 1",
                    (gid,),
                ).fetchone()
                if item is not None:
                    conn.execute(
                        """
                        INSERT INTO user_inventory (guild_id, user_id, item_id, quantity, acquired_at)
                        VALUES (?, ?, ?, 1, ?)
                        ON CONFLICT(guild_id, user_id, item_id)
                        DO UPDATE SET quantity = quantity + 1, acquired_at = excluded.acquired_at
                        """,
                        (gid, uid, int(item["id"]), now),
                    )
                    bonus_item = True

        self._invalidate_mod_cache(gid, uid)
        return {
            "realm": next_r,
            "fee": fee,
            "balance_after": new_bal,
            "destiny": d_def,
            "gained_slot": gained_slot,
            "bonus_cai_menh_phu": bonus_item,
        }

    def replace_breakthrough_destiny(
        self,
        guild_id: int | str,
        user_id: int | str,
        slot_idx: int,
        new_code: str,
    ) -> None:
        d_def = ALL_DESTINIES.get(new_code)
        if d_def is None or d_def.layer != "breakthrough":
            raise EconomyError("Nghịch Thiên Cải Mệnh mới không hợp lệ.")
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self._lock, self._connect(write=True) as conn:
            cur = conn.execute(
                """
                UPDATE user_destinies
                SET destiny_code = ?, rarity = ?, created_at = ?
                WHERE guild_id = ? AND user_id = ? AND layer = 'breakthrough' AND slot_idx = ?
                """,
                (d_def.code, d_def.rarity, now, gid, uid, int(slot_idx)),
            )
            if int(cur.rowcount or 0) == 0:
                raise EconomyError("Không tìm thấy slot Nghịch Thiên để thay thế.")
        self._invalidate_mod_cache(gid, uid)

    def add_acquired_destiny(
        self,
        guild_id: int | str,
        user_id: int | str,
        destiny_code: str,
    ) -> dict[str, Any]:
        d_def = ALL_DESTINIES.get(destiny_code)
        if d_def is None or d_def.layer != "acquired":
            raise EconomyError("Hậu Thiên Khí Vận không hợp lệ.")
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        exp_ts = now + max(60, int(d_def.duration_sec))
        with self._lock, self._connect(write=True) as conn:
            # Clean expired acquired destinies first
            conn.execute(
                "DELETE FROM user_destinies WHERE guild_id = ? AND user_id = ? AND layer = 'acquired' AND expires_at > 0 AND expires_at <= ?",
                (gid, uid, now),
            )
            # Refresh if same destiny already active
            conn.execute(
                "DELETE FROM user_destinies WHERE guild_id = ? AND user_id = ? AND layer = 'acquired' AND destiny_code = ?",
                (gid, uid, d_def.code),
            )
            active = conn.execute(
                "SELECT id FROM user_destinies WHERE guild_id = ? AND user_id = ? AND layer = 'acquired' ORDER BY created_at ASC, id ASC",
                (gid, uid),
            ).fetchall()
            while len(active) >= 2:
                oldest_id = int(active[0]["id"])
                conn.execute("DELETE FROM user_destinies WHERE id = ?", (oldest_id,))
                active = active[1:]

            conn.execute(
                """
                INSERT INTO user_destinies (
                    guild_id, user_id, layer, slot_idx, destiny_code, rarity, locked, expires_at, created_at
                ) VALUES (?, ?, 'acquired', 0, ?, ?, 0, ?, ?)
                """,
                (gid, uid, d_def.code, d_def.rarity, exp_ts, now),
            )
            shared_partners: list[str] = []
            if d_def.code == "co_phuc_cung_huong":
                # Chọn ngẫu nhiên tối đa 2 người chơi đã active trong 24h gần nhất để chia phúc cùng hưởng
                cutoff = now - 86400
                cand_rows = conn.execute(
                    """
                    SELECT user_id FROM wallets
                    WHERE guild_id = ? AND user_id != ? AND updated_at >= ?
                    ORDER BY RANDOM() LIMIT 2
                    """,
                    (gid, uid, cutoff),
                ).fetchall()
                shared_partners = [str(r["user_id"]) for r in cand_rows]
                group_ids = [uid, *shared_partners]
                for member_uid in group_ids:
                    if member_uid != uid:
                        conn.execute(
                            "DELETE FROM user_destinies WHERE guild_id = ? AND user_id = ? AND layer = 'acquired' AND destiny_code = 'co_phuc_cung_huong'",
                            (gid, member_uid),
                        )
                        conn.execute(
                            """
                            INSERT INTO user_destinies (
                                guild_id, user_id, layer, slot_idx, destiny_code, rarity, locked, expires_at, created_at
                            ) VALUES (?, ?, 'acquired', 0, 'co_phuc_cung_huong', ?, 0, ?, ?)
                            """,
                            (gid, member_uid, d_def.rarity, exp_ts, now),
                        )
                    conn.execute(
                        """
                        INSERT INTO user_buffs (guild_id, user_id, buff_type, expires_at, charges, meta_json, updated_at)
                        VALUES (?, ?, 'shared_blessing_group', ?, 0, ?, ?)
                        ON CONFLICT(guild_id, user_id, buff_type)
                        DO UPDATE SET expires_at = excluded.expires_at, meta_json = excluded.meta_json, updated_at = excluded.updated_at
                        """,
                        (gid, member_uid, exp_ts, json.dumps(group_ids), now),
                    )
                    self._invalidate_mod_cache(gid, member_uid)
        self._invalidate_mod_cache(gid, uid)
        return {
            "code": d_def.code,
            "name": d_def.name,
            "rarity": d_def.rarity,
            "expires_at": exp_ts,
            "shared_partners": shared_partners,
        }

    def get_shared_blessing_partners(self, guild_id: int | str, user_id: int | str) -> list[str]:
        """Trả về danh sách đồng đội đang chia tiền /work trong Kỳ Ngộ Có Phúc Cùng Hưởng (nếu còn hiệu lực)."""
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self._lock, self._connect(write=False) as conn:
            row = conn.execute(
                """
                SELECT expires_at, meta_json FROM user_buffs
                WHERE guild_id = ? AND user_id = ? AND buff_type = 'shared_blessing_group' AND expires_at > ?
                """,
                (gid, uid, now),
            ).fetchone()
            if row is None or not row["meta_json"]:
                return []
            try:
                members = [str(x) for x in json.loads(row["meta_json"])]
            except Exception:
                return []
            return [m for m in members if m != uid][:2]

    def clear_gray_acquired_destinies(self, guild_id: int | str, user_id: int | str) -> int:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self._lock, self._connect(write=True) as conn:
            cur = conn.execute(
                """
                DELETE FROM user_destinies
                WHERE guild_id = ? AND user_id = ? AND layer = 'acquired' AND rarity = 'gray'
                AND (expires_at = 0 OR expires_at > ?)
                """,
                (gid, uid, now),
            )
            removed = int(cur.rowcount or 0)
        if removed > 0:
            self._invalidate_mod_cache(gid, uid)
        return removed

    def can_trigger_ky_ngo(self, guild_id: int | str, user_id: int | str, cooldown_sec: int) -> bool:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self._lock, self._connect(write=False) as conn:
            row = conn.execute(
                "SELECT last_event_ts FROM user_cultivation WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
        if row is None:
            return True
        return (now - int(row["last_event_ts"])) >= max(60, int(cooldown_sec))

    def mark_ky_ngo_triggered(self, guild_id: int | str, user_id: int | str) -> None:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self._lock, self._connect(write=True) as conn:
            self._ensure_cultivation_row(conn, gid, uid, now)
            conn.execute(
                "UPDATE user_cultivation SET last_event_ts = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (now, now, gid, uid),
            )

    def get_cultivation_leaderboard(self, guild_id: int | str, limit: int = 15) -> list[dict[str, Any]]:
        gid = str(guild_id)
        lim = max(1, min(50, int(limit)))
        with self._lock, self._connect(write=False) as conn:
            rows = conn.execute(
                """
                SELECT user_id, realm_idx, exp
                FROM user_cultivation
                WHERE guild_id = ? AND (exp > 0 OR realm_idx > 0)
                ORDER BY realm_idx DESC, exp DESC
                LIMIT ?
                """,
                (gid, lim),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            info = get_realm_info(int(r["realm_idx"]))
            out.append(
                {
                    "user_id": r["user_id"],
                    "realm_idx": int(r["realm_idx"]),
                    "realm": info,
                    "exp": int(r["exp"]),
                }
            )
        return out

    def get_all_cultivation_summaries(self, guild_id: int | str) -> dict[str, dict[str, Any]]:
        gid = str(guild_id)
        with self._lock, self._connect(write=False) as conn:
            c_rows = conn.execute(
                "SELECT user_id, realm_idx, exp FROM user_cultivation WHERE guild_id = ?",
                (gid,),
            ).fetchall()
            d_rows = conn.execute(
                """
                SELECT user_id, slot_idx, destiny_code, rarity
                FROM user_destinies
                WHERE guild_id = ? AND layer = 'innate'
                ORDER BY slot_idx ASC
                """,
                (gid,),
            ).fetchall()

        innate_map: dict[str, list[dict[str, str]]] = {}
        for r in d_rows:
            d_def = ALL_DESTINIES.get(r["destiny_code"])
            innate_map.setdefault(r["user_id"], []).append(
                {
                    "code": r["destiny_code"],
                    "name": d_def.name if d_def else r["destiny_code"],
                    "rarity": d_def.rarity if d_def else r["rarity"],
                    "summary": d_def.summary if d_def else "",
                }
            )

        out: dict[str, dict[str, Any]] = {}
        for r in c_rows:
            uid = r["user_id"]
            info = get_realm_info(int(r["realm_idx"]))
            out[uid] = {
                "realm_idx": int(r["realm_idx"]),
                "realm_name": info["name"],
                "realm_badge": info["badge"],
                "realm_color": info["color"],
                "exp": int(r["exp"]),
                "innate": innate_map.get(uid, []),
            }
        # Include users who initialized innate destinies without gaining exp yet
        for uid, lst in innate_map.items():
            if uid not in out:
                info = get_realm_info(0)
                out[uid] = {
                    "realm_idx": 0,
                    "realm_name": info["name"],
                    "realm_badge": info["badge"],
                    "realm_color": info["color"],
                    "exp": 0,
                    "innate": lst,
                }
        return out

    # ------------------------------------------------------------------
    # CCCD P2P Loan / Steal & "Anh Thơ Nụ" Automatic Debt Garnishment
    # ------------------------------------------------------------------
    def _apply_cccd_garnish_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        incoming_amount: int,
        current_balance: int,
        now: int,
        *,
        _depth: int = 0,
    ) -> dict[str, Any]:
        """If user has an overdue CCCD loan, Anh Thơ Nụ automatically seizes incoming coins
        (and forwards seized coins to the P2P lender if loan_kind == 'p2p')."""
        loan = conn.execute(
            "SELECT * FROM cccd_loans WHERE guild_id = ? AND owner_id = ?",
            (gid, uid),
        ).fetchone()
        if loan is None or int(loan["debt_remaining"]) <= 0 or now < int(loan["due_ts"]):
            return {"garnished": 0, "debt_remaining": int(loan["debt_remaining"]) if loan else 0, "balance_after": current_balance}

        debt = int(loan["debt_remaining"])
        take = min(max(0, int(incoming_amount)), max(0, int(current_balance)), debt)
        if take <= 0:
            return {"garnished": 0, "debt_remaining": debt, "balance_after": current_balance}

        new_bal = current_balance - take
        new_debt = debt - take
        conn.execute(
            "UPDATE wallets SET balance = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
            (new_bal, now, gid, uid),
        )
        if new_debt <= 0:
            conn.execute("DELETE FROM cccd_loans WHERE guild_id = ? AND owner_id = ?", (gid, uid))
        else:
            conn.execute(
                "UPDATE cccd_loans SET debt_remaining = ?, updated_at = ? WHERE guild_id = ? AND owner_id = ?",
                (new_debt, now, gid, uid),
            )

        lender_id = loan["lender_id"]
        loan_kind = loan["loan_kind"] or "house"
        self._insert_tx(
            conn,
            gid=gid,
            uid=uid,
            delta=-take,
            balance_after=new_bal,
            tx_type="cccd_garnish",
            source="anh_tho_nu",
            counterparty_id=lender_id or loan["borrower_id"],
            meta={"debt_remaining": new_debt, "redeem_total": int(loan["redeem_total"]), "loan_kind": loan_kind},
            now=now,
        )

        # Forward collected debt to the P2P lender if applicable
        if loan_kind == "p2p" and lender_id and lender_id != uid and _depth < 3:
            lender_w = self._ensure_wallet_row(conn, gid, lender_id, now)
            new_l_bal = int(lender_w["balance"]) + take
            conn.execute(
                "UPDATE wallets SET balance = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (new_l_bal, now, gid, lender_id),
            )
            self._insert_tx(
                conn,
                gid=gid,
                uid=lender_id,
                delta=take,
                balance_after=new_l_bal,
                tx_type="cccd_garnish_payout",
                source="anh_tho_nu",
                counterparty_id=uid,
                meta={"debt_remaining": new_debt},
                now=now,
            )
            self._apply_cccd_garnish_locked(conn, gid, lender_id, take, new_l_bal, now, _depth=_depth + 1)

        return {"garnished": take, "debt_remaining": new_debt, "balance_after": new_bal}

    def get_cccd_loan(self, guild_id: int | str, owner_id: int | str, *, now_override: int | None = None) -> dict[str, Any] | None:
        gid, uid = str(guild_id), str(owner_id)
        now = int(now_override) if now_override is not None else int(time.time())
        with self._lock, self._connect(write=False) as conn:
            row = conn.execute(
                "SELECT * FROM cccd_loans WHERE guild_id = ? AND owner_id = ?",
                (gid, uid),
            ).fetchone()
        if row is None or int(row["debt_remaining"]) <= 0:
            return None
        due_ts = int(row["due_ts"])
        return {
            "owner_id": row["owner_id"],
            "borrower_id": row["borrower_id"],
            "lender_id": row["lender_id"],
            "loan_kind": row["loan_kind"] or "house",
            "borrowed_amount": int(row["borrowed_amount"]),
            "redeem_total": int(row["redeem_total"]),
            "debt_remaining": int(row["debt_remaining"]),
            "due_ts": due_ts,
            "is_overdue": now >= due_ts,
            "remaining_sec": max(0, due_ts - now),
            "created_at": int(row["created_at"]),
        }

    def create_p2p_cccd_loan(
        self,
        guild_id: int | str,
        debtor_id: int | str,
        lender_id: int | str,
        *,
        amount: int,
        interest_pct: int,
        due_seconds: int,
        min_payout: int = 10,
        now_override: int | None = None,
    ) -> dict[str, Any]:
        """Debtor mortgages their own CCCD to borrow `amount` from `lender_id` at `interest_pct` for `due_seconds`."""
        gid, did, lid = str(guild_id), str(debtor_id), str(lender_id)
        if did == lid:
            raise EconomyError("Không thể tự thế chấp CCCD vay tiền của chính mình.")
        amt = int(amount)
        if amt < max(1, int(min_payout)):
            raise EconomyError(f"Số tiền vay tối thiểu là `{min_payout:,}`.")
        pct = max(0, int(interest_pct))
        redeem_total = max(amt, int(round(amt * (1.0 + pct / 100.0))))
        now = int(now_override) if now_override is not None else int(time.time())
        due_ts = now + max(60, int(due_seconds))

        with self._lock, self._connect(write=True) as conn:
            existing = conn.execute(
                "SELECT 1 FROM cccd_loans WHERE guild_id = ? AND owner_id = ?",
                (gid, did),
            ).fetchone()
            if existing is not None:
                raise EconomyError("CCCD của bạn hiện đang bị thế chấp/cầm cố rồi, hãy `/id redeem` trước.")

            lender_w = self._ensure_wallet_row(conn, gid, lid, now)
            l_bal = int(lender_w["balance"])
            if l_bal < amt:
                raise InsufficientFundsError(l_bal, amt)

            debtor_w = self._ensure_wallet_row(conn, gid, did, now)
            new_l_bal = l_bal - amt
            new_d_bal = int(debtor_w["balance"]) + amt

            conn.execute(
                "UPDATE wallets SET balance = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (new_l_bal, now, gid, lid),
            )
            conn.execute(
                "UPDATE wallets SET balance = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (new_d_bal, now, gid, did),
            )
            self._insert_tx(
                conn,
                gid=gid,
                uid=lid,
                delta=-amt,
                balance_after=new_l_bal,
                tx_type="cccd_lend",
                source="id_borrow",
                counterparty_id=did,
                meta={"interest_pct": pct, "redeem_total": redeem_total, "due_ts": due_ts},
                now=now,
            )
            self._insert_tx(
                conn,
                gid=gid,
                uid=did,
                delta=amt,
                balance_after=new_d_bal,
                tx_type="cccd_borrow",
                source="id_borrow",
                counterparty_id=lid,
                meta={"interest_pct": pct, "redeem_total": redeem_total, "due_ts": due_ts},
                now=now,
            )
            conn.execute(
                """
                INSERT INTO cccd_loans
                    (guild_id, owner_id, borrower_id, lender_id, loan_kind, borrowed_amount, redeem_total, debt_remaining, due_ts, created_at, updated_at)
                VALUES (?, ?, ?, ?, 'p2p', ?, ?, ?, ?, ?, ?)
                """,
                (gid, did, did, lid, amt, redeem_total, redeem_total, due_ts, now, now),
            )
            return {
                "borrowed_amount": amt,
                "interest_pct": pct,
                "redeem_total": redeem_total,
                "due_ts": due_ts,
                "debtor_balance": new_d_bal,
                "lender_balance": new_l_bal,
            }

    def _execute_pawn_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        bid: str,
        oid: str,
        *,
        rate_pct: int,
        redeem_pct: int,
        due_seconds: int,
        min_payout: int,
        source: str,
        now: int,
    ) -> dict[str, Any]:
        if bid == oid:
            raise EconomyError("Không thể tự mượn hoặc tự trộm CCCD của chính mình.")
        existing = conn.execute(
            "SELECT 1 FROM cccd_loans WHERE guild_id = ? AND owner_id = ?",
            (gid, oid),
        ).fetchone()
        if existing is not None:
            raise EconomyError("CCCD của người này hiện đang bị cắm ở nhà cái rồi!")

        owner_w = self._ensure_wallet_row(conn, gid, oid, now)
        net_worth = int(owner_w["balance"]) + int(owner_w["bank"])
        payout = int(round(net_worth * (rate_pct / 100.0)))
        if payout < min_payout:
            raise EconomyError(
                f"Tài sản của người này quá thấp (10% chỉ được `{payout:,}` — cần tối thiểu `{min_payout:,}` để cắm CCCD)."
            )
        redeem_total = max(payout + 1, int(round(payout * (redeem_pct / 100.0))))
        due_ts = now + max(60, int(due_seconds))

        borrower_w = self._ensure_wallet_row(conn, gid, bid, now)
        new_b_bal = int(borrower_w["balance"]) + payout
        conn.execute(
            "UPDATE wallets SET balance = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
            (new_b_bal, now, gid, bid),
        )
        self._insert_tx(
            conn,
            gid=gid,
            uid=bid,
            delta=payout,
            balance_after=new_b_bal,
            tx_type="cccd_pawn",
            source=source,
            counterparty_id=oid,
            meta={"owner_net_worth": net_worth, "redeem_total": redeem_total},
            now=now,
        )
        garnish = self._apply_cccd_garnish_locked(conn, gid, bid, payout, new_b_bal, now)

        conn.execute(
            """
            INSERT INTO cccd_loans
                (guild_id, owner_id, borrower_id, lender_id, loan_kind, borrowed_amount, redeem_total, debt_remaining, due_ts, created_at, updated_at)
            VALUES (?, ?, ?, NULL, 'house', ?, ?, ?, ?, ?, ?)
            """,
            (gid, oid, bid, payout, redeem_total, redeem_total, due_ts, now, now),
        )
        return {
            "borrowed_amount": payout,
            "redeem_total": redeem_total,
            "due_ts": due_ts,
            "owner_net_worth": net_worth,
            "borrower_balance": garnish["balance_after"],
            "borrower_garnished": garnish["garnished"],
        }

    def pawn_cccd(
        self,
        guild_id: int | str,
        borrower_id: int | str,
        owner_id: int | str,
        *,
        rate_pct: int = 10,
        redeem_pct: int = 120,
        due_seconds: int = 7200,
        min_payout: int = 10,
        now_override: int | None = None,
    ) -> dict[str, Any]:
        gid, bid, oid = str(guild_id), str(borrower_id), str(owner_id)
        now = int(now_override) if now_override is not None else int(time.time())
        with self._lock, self._connect(write=True) as conn:
            return self._execute_pawn_locked(
                conn,
                gid,
                bid,
                oid,
                rate_pct=rate_pct,
                redeem_pct=redeem_pct,
                due_seconds=due_seconds,
                min_payout=min_payout,
                source="id_borrow",
                now=now,
            )

    def set_cccd_alias(
        self,
        guild_id: int | str,
        user_id: int | str,
        raw_alias: str,
        *,
        cooldown_sec: int = 7200,
        now_override: int | None = None,
    ) -> dict[str, Any]:
        """Set a 1-to-2 word CCCD alias (cooldown default 2h)."""
        cleaned = " ".join(str(raw_alias or "").strip().split())
        words = cleaned.split(" ") if cleaned else []
        if not words or len(words) > 2:
            raise EconomyError("Biệt danh CCCD phải gồm từ **1 đến 2 từ** (ví dụ: `nhã nhã`).")
        if len(cleaned) > 24:
            raise EconomyError("Biệt danh CCCD tối đa **24 ký tự**.")

        gid, uid = str(guild_id), str(user_id)
        now = int(now_override) if now_override is not None else int(time.time())
        cd = max(60, int(cooldown_sec))

        with self._lock, self._connect(write=True) as conn:
            row = self._ensure_wallet_row(conn, gid, uid, now)
            last_ts = int(row["last_alias_ts"] or 0)
            if last_ts > 0 and (now - last_ts) < cd:
                raise CooldownError(cd - (now - last_ts))
            conn.execute(
                "UPDATE wallets SET cccd_alias = ?, last_alias_ts = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (cleaned, now, now, gid, uid),
            )
        return {"alias": cleaned, "next_alias_ts": now + cd}

    _SECRET_ALIAS_POOL: tuple[str, ...] = (
        "cơm chuột",
        "trọng loan",
        "dũng gầy",
        "cò đất",
        "anh nụ",
        "minh huy",
        "tùng ốm",
        "bánh mì",
        "trà đá",
        "mì tôm",
        "xúc xắc",
        "bát phở",
        "cà phê",
        "hột vịt",
        "sương mù",
        "nhà dệt",
        "đa cấp",
        "tiền ảo",
        "quỷ bí",
        "thằng hề",
        "cánh cửa",
        "kẻ trộm",
        "học đồ",
        "thái dương",
    )

    def _ensure_cccd_alias_sync(self, gid: str, uid: str) -> tuple[str, bool, int]:
        """Return (alias, is_custom, last_alias_ts), randomly choosing and persisting a default alias once if unset."""
        with self._lock:
            with self._connect(write=False) as conn:
                row = conn.execute(
                    "SELECT cccd_alias, last_alias_ts FROM wallets WHERE guild_id = ? AND user_id = ?",
                    (gid, uid),
                ).fetchone()
                if row is not None and row["cccd_alias"] and str(row["cccd_alias"]).strip():
                    last_ts = int(row["last_alias_ts"] or 0)
                    return str(row["cccd_alias"]).strip(), last_ts > 0, last_ts

            now = int(time.time())
            with self._connect(write=True) as conn:
                w_row = self._ensure_wallet_row(conn, gid, uid, now)
                if w_row["cccd_alias"] and str(w_row["cccd_alias"]).strip():
                    last_ts = int(w_row["last_alias_ts"] or 0)
                    return str(w_row["cccd_alias"]).strip(), last_ts > 0, last_ts
                chosen = secrets.choice(self._SECRET_ALIAS_POOL)
                conn.execute(
                    "UPDATE wallets SET cccd_alias = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (chosen, now, gid, uid),
                )
                last_ts = int(w_row["last_alias_ts"] or 0)
                return chosen, last_ts > 0, last_ts

    def get_cccd_alias(self, guild_id: int | str, user_id: int | str) -> dict[str, Any]:
        """Return the user's persisted CCCD alias (generating & storing a random one once if unset)."""
        gid, uid = str(guild_id), str(user_id)
        alias, is_custom, last_ts = self._ensure_cccd_alias_sync(gid, uid)
        return {
            "alias": alias,
            "is_custom": is_custom,
            "last_alias_ts": last_ts,
        }

    def get_cccd_alias_quiz(
        self,
        guild_id: int | str,
        target_id: int | str,
        *,
        fallback_name: str = "",
        rng: random.Random | None = None,
    ) -> dict[str, Any]:
        """Build a 3-choice alias quiz for /id steal reading the same persisted alias as /id alias."""
        del fallback_name  # Never leak Discord display_name as the quiz answer
        r = rng or random
        gid, tid = str(guild_id), str(target_id)
        target_alias, _, _ = self._ensure_cccd_alias_sync(gid, tid)

        with self._lock, self._connect(write=False) as conn:
            other_rows = conn.execute(
                """
                SELECT DISTINCT cccd_alias
                FROM wallets
                WHERE guild_id = ? AND user_id != ? AND cccd_alias IS NOT NULL AND TRIM(cccd_alias) != ''
                """,
                (gid, tid),
            ).fetchall()

        decoy_pool = [
            str(row["cccd_alias"]).strip()
            for row in other_rows
            if str(row["cccd_alias"]).strip().lower() != target_alias.lower()
        ]
        r.shuffle(decoy_pool)
        decoys = decoy_pool[:2]

        # Fill remaining decoys from the same secret alias pool so all 3 choices look indistinguishable
        fallback_decoys = list(self._SECRET_ALIAS_POOL)
        r.shuffle(fallback_decoys)
        existing_lower = {target_alias.lower(), *(d.lower() for d in decoys)}
        for cand in fallback_decoys:
            if len(decoys) >= 2:
                break
            if cand.lower() not in existing_lower:
                decoys.append(cand)
                existing_lower.add(cand.lower())

        choices = [target_alias, *decoys[:2]]
        r.shuffle(choices)
        return {"target_alias": target_alias, "choices": choices}

    def check_steal_cccd_ready(
        self,
        guild_id: int | str,
        thief_id: int | str,
        owner_id: int | str,
        *,
        cooldown_sec: int = 7200,
        rate_pct: int = 10,
        min_payout: int = 10,
        now_override: int | None = None,
    ) -> dict[str, Any]:
        """Validate thief cooldown and target eligibility before showing the 3-choice alias quiz."""
        gid, tid, oid = str(guild_id), str(thief_id), str(owner_id)
        if tid == oid:
            raise EconomyError("Không thể tự trộm CCCD của chính mình.")
        now = int(now_override) if now_override is not None else int(time.time())
        cd = max(60, int(cooldown_sec))
        with self._lock, self._connect(write=False) as conn:
            t_row = conn.execute(
                "SELECT last_tromcccd_ts FROM wallets WHERE guild_id = ? AND user_id = ?",
                (gid, tid),
            ).fetchone()
            last_ts = int(t_row["last_tromcccd_ts"]) if t_row is not None else 0
            if last_ts > 0 and (now - last_ts) < cd:
                raise CooldownError(cd - (now - last_ts))
            existing = conn.execute(
                "SELECT 1 FROM cccd_loans WHERE guild_id = ? AND owner_id = ?",
                (gid, oid),
            ).fetchone()
            if existing is not None:
                raise EconomyError("CCCD của người này hiện đang bị cắm ở nhà cái rồi.")
            o_row = conn.execute(
                "SELECT balance, bank FROM wallets WHERE guild_id = ? AND user_id = ?",
                (gid, oid),
            ).fetchone()
            net_worth = (int(o_row["balance"]) + int(o_row["bank"])) if o_row is not None else 0
            payout = int(round(net_worth * (rate_pct / 100.0)))
            if payout < min_payout:
                raise EconomyError(
                    f"Tài sản của mục tiêu quá thấp ({rate_pct}% chỉ được `{payout:,}` — cần tối thiểu `{min_payout:,}`)."
                )
        return {"net_worth": net_worth, "est_payout": payout}

    def attempt_steal_cccd(
        self,
        guild_id: int | str,
        thief_id: int | str,
        owner_id: int | str,
        *,
        guessed_correctly: bool = True,
        success_chance: float = 0.30,
        shield_block_chance: float = 0.70,
        cooldown_sec: int = 7200,
        rate_pct: int = 10,
        redeem_pct: int = 120,
        due_seconds: int = 7200,
        min_payout: int = 10,
        payout_bonus_pct: int = 0,
        target_refund_pct: int = 0,
        refund_cd: bool = False,
        iron_shoe_increment: bool = False,
        rng: random.Random | None = None,
        now_override: int | None = None,
    ) -> dict[str, Any]:
        r = rng or random
        gid, tid, oid = str(guild_id), str(thief_id), str(owner_id)
        if tid == oid:
            raise EconomyError("Không thể tự trộm CCCD của chính mình.")
        now = int(now_override) if now_override is not None else int(time.time())
        cd = max(60, int(cooldown_sec))
        next_steal_last_ts = 0 if refund_cd else now
        next_steal_ts_out = now if refund_cd else (now + cd)

        with self._lock, self._connect(write=True) as conn:
            thief_w = self._ensure_wallet_row(conn, gid, tid, now)
            last_ts = int(thief_w["last_tromcccd_ts"])
            if last_ts > 0 and (now - last_ts) < cd:
                raise CooldownError(cd - (now - last_ts))

            # Validate target before consuming cooldown
            existing = conn.execute(
                "SELECT 1 FROM cccd_loans WHERE guild_id = ? AND owner_id = ?",
                (gid, oid),
            ).fetchone()
            if existing is not None:
                raise EconomyError("CCCD của người này hiện đang bị cắm ở nhà cái rồi!")

            owner_w = self._ensure_wallet_row(conn, gid, oid, now)
            net_worth = int(owner_w["balance"]) + int(owner_w["bank"])
            payout = int(round(net_worth * (rate_pct / 100.0)))
            if payout < min_payout:
                raise EconomyError(
                    f"Tài sản của mục tiêu quá thấp ({rate_pct}% chỉ được `{payout:,}` — cần tối thiểu `{min_payout:,}`)."
                )

            conn.execute(
                "UPDATE wallets SET last_tromcccd_ts = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (next_steal_last_ts, now, gid, tid),
            )
            if iron_shoe_increment:
                self._increment_iron_shoe_locked(conn, gid, tid, now, cap=35)

            # Wrong alias guess -> immediate fail, does NOT consume target's cccd_shield
            if not guessed_correctly:
                return {
                    "success": False,
                    "wrong_alias": True,
                    "blocked_by_shield": False,
                    "shield_broken": False,
                    "next_steal_ts": next_steal_ts_out,
                    "cd_refunded": refund_cd,
                }

            # Check target's Bảo Vệ CCCD shield (default 70% block, 30% pierced)
            o_pet = self._get_pet_bonuses_locked(conn, gid, oid)
            shield_broken = False
            shield_item = self._consume_inventory_by_effect_locked(conn, gid, oid, "cccd_shield")
            if shield_item is not None:
                if r.random() < float(shield_block_chance):
                    shield_kept = False
                    if o_pet["shield_keep_chance"] > 0 and r.random() < float(o_pet["shield_keep_chance"]):
                        self._restore_inventory_item_locked(conn, gid, oid, int(shield_item["item_id"]), now)
                        shield_kept = True
                    return {
                        "success": False,
                        "wrong_alias": False,
                        "blocked_by_shield": True,
                        "shield_kept": shield_kept,
                        "shield_broken": False,
                        "next_steal_ts": next_steal_ts_out,
                        "cd_refunded": refund_cd,
                    }
                shield_broken = True

            if r.random() >= float(success_chance):
                return {
                    "success": False,
                    "wrong_alias": False,
                    "blocked_by_shield": False,
                    "shield_broken": shield_broken,
                    "next_steal_ts": next_steal_ts_out,
                    "cd_refunded": refund_cd,
                }

            pawn_res = self._execute_pawn_locked(
                conn,
                gid,
                tid,
                oid,
                rate_pct=rate_pct,
                redeem_pct=redeem_pct,
                due_seconds=due_seconds,
                min_payout=min_payout,
                source="id_steal",
                now=now,
            )
            # Chỉ Một Con Đường: +20% tiền trộm CCCD
            extra_bonus = int(round(int(pawn_res["borrowed_amount"]) * max(0, min(40, int(payout_bonus_pct or 0))) / 100.0))
            if extra_bonus > 0:
                tw_after = self._ensure_wallet_row(conn, gid, tid, now)
                new_tw_bal = int(tw_after["balance"]) + extra_bonus
                conn.execute(
                    "UPDATE wallets SET balance = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (new_tw_bal, now, gid, tid),
                )
                self._insert_tx(
                    conn,
                    gid=gid,
                    uid=tid,
                    delta=extra_bonus,
                    balance_after=new_tw_bal,
                    tx_type="id_steal_bonus",
                    source="chi_mot_con_duong",
                    counterparty_id=oid,
                    meta={"bonus_pct": payout_bonus_pct},
                    now=now,
                )
                pawn_res["borrowed_amount"] = int(pawn_res["borrowed_amount"]) + extra_bonus

            # Ngai Vàng Trời Cao: hoàn 30% (cap 70%) cho nạn nhân bị id steal (chặn thông đồng 6h)
            target_refund = 0
            eff_ref_pct = max(0, min(70, int(target_refund_pct or 0)))
            if eff_ref_pct > 0 and not self._has_recent_rob_pair_locked(conn, gid, tid, oid, now):
                target_refund = int(round(int(pawn_res["borrowed_amount"]) * eff_ref_pct / 100.0))
                if target_refund > 0:
                    ow_after = self._ensure_wallet_row(conn, gid, oid, now)
                    new_ow_bal = int(ow_after["balance"]) + target_refund
                    conn.execute(
                        "UPDATE wallets SET balance = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                        (new_ow_bal, now, gid, oid),
                    )
                    self._insert_tx(
                        conn,
                        gid=gid,
                        uid=oid,
                        delta=target_refund,
                        balance_after=new_ow_bal,
                        tx_type="id_steal_refund",
                        source="ngai_vang_troi_cao",
                        counterparty_id=tid,
                        meta={"refund_pct": eff_ref_pct},
                        now=now,
                    )

            return {
                "success": True,
                "wrong_alias": False,
                "blocked_by_shield": False,
                "shield_broken": shield_broken,
                "next_steal_ts": next_steal_ts_out,
                "cd_refunded": refund_cd,
                "target_refund": target_refund,
                **pawn_res,
            }

    def redeem_cccd(self, guild_id: int | str, owner_id: int | str) -> dict[str, Any]:
        gid, oid = str(guild_id), str(owner_id)
        now = int(time.time())
        with self._lock, self._connect(write=True) as conn:
            loan = conn.execute(
                "SELECT * FROM cccd_loans WHERE guild_id = ? AND owner_id = ?",
                (gid, oid),
            ).fetchone()
            if loan is None or int(loan["debt_remaining"]) <= 0:
                raise EconomyError("CCCD của bạn hiện không bị cầm cố.")

            debt = int(loan["debt_remaining"])
            w = self._ensure_wallet_row(conn, gid, oid, now)
            bal = int(w["balance"])
            bank = int(w["bank"])
            if bal + bank < debt:
                raise InsufficientFundsError(bal + bank, debt)

            from_wallet = min(bal, debt)
            from_bank = debt - from_wallet
            new_bal = bal - from_wallet
            new_bank = bank - from_bank

            conn.execute(
                "UPDATE wallets SET balance = ?, bank = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (new_bal, new_bank, now, gid, oid),
            )
            conn.execute("DELETE FROM cccd_loans WHERE guild_id = ? AND owner_id = ?", (gid, oid))
            lender_id = loan["lender_id"]
            loan_kind = loan["loan_kind"] or "house"
            self._insert_tx(
                conn,
                gid=gid,
                uid=oid,
                delta=-debt,
                balance_after=new_bal,
                tx_type="cccd_redeem",
                source="id_redeem",
                counterparty_id=lender_id or loan["borrower_id"],
                meta={"from_wallet": from_wallet, "from_bank": from_bank, "loan_kind": loan_kind},
                now=now,
            )
            if loan_kind == "p2p" and lender_id and lender_id != oid:
                lender_w = self._ensure_wallet_row(conn, gid, lender_id, now)
                new_l_bal = int(lender_w["balance"]) + debt
                conn.execute(
                    "UPDATE wallets SET balance = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (new_l_bal, now, gid, lender_id),
                )
                self._insert_tx(
                    conn,
                    gid=gid,
                    uid=lender_id,
                    delta=debt,
                    balance_after=new_l_bal,
                    tx_type="cccd_repaid",
                    source="id_redeem",
                    counterparty_id=oid,
                    meta={"paid": debt},
                    now=now,
                )
                self._apply_cccd_garnish_locked(conn, gid, lender_id, debt, new_l_bal, now)
            return {
                "paid": debt,
                "from_wallet": from_wallet,
                "from_bank": from_bank,
                "balance": new_bal,
                "bank": new_bank,
                "lender_id": lender_id,
                "loan_kind": loan_kind,
            }

    # ------------------------------------------------------------------
    # Mundane Jobs & Secret Beyonder Pathway (Quỷ Bí Chi Chủ) system
    # ------------------------------------------------------------------
    def _ensure_pathway_row(self, conn: sqlite3.Connection, gid: str, uid: str, now: int) -> sqlite3.Row:
        row = conn.execute(
            "SELECT * FROM user_pathways WHERE guild_id = ? AND user_id = ?",
            (gid, uid),
        ).fetchone()
        if row is None:
            conn.execute(
                """
                INSERT INTO user_pathways (guild_id, user_id, created_at, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (gid, uid, now, now),
            )
            row = conn.execute(
                "SELECT * FROM user_pathways WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
        return row

    @staticmethod
    def _parse_stash(raw: str | None) -> list[str]:
        if not raw:
            return []
        try:
            data = json.loads(raw)
            if isinstance(data, list):
                return [str(x) for x in data if get_pathway_def(str(x)) is not None]
        except Exception:
            pass
        return []

    @classmethod
    def _format_pathway_row(cls, row: sqlite3.Row | None) -> dict[str, Any]:
        if row is None:
            return {
                "job_id": None,
                "pathway_id": None,
                "sequence_num": None,
                "digestion": 0,
                "materials": 0,
                "stash": [],
                "seen_intro": False,
                "potion_pity": 0,
                "material_pity": 0,
                "works_completed": 0,
                "seq_info": get_sequence_info(None, None),
            }
        pid = row["pathway_id"]
        seq = int(row["sequence_num"]) if row["sequence_num"] is not None else None
        return {
            "job_id": row["job_id"],
            "pathway_id": pid,
            "sequence_num": seq,
            "digestion": int(row["digestion"]),
            "materials": int(row["materials"]),
            "stash": cls._parse_stash(row["stash_json"]),
            "seen_intro": bool(row["seen_intro"]),
            "potion_pity": int(row["potion_pity"]),
            "material_pity": int(row["material_pity"]),
            "works_completed": int(row["works_completed"]),
            "seq_info": get_sequence_info(pid, seq),
        }

    def get_pathway_profile(self, guild_id: int | str, user_id: int | str) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        with self._lock, self._connect(write=False) as conn:
            row = conn.execute(
                "SELECT * FROM user_pathways WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
        return self._format_pathway_row(row)

    def set_mundane_job(self, guild_id: int | str, user_id: int | str, job_id: str) -> dict[str, Any]:
        jdef = get_job_def(job_id)
        if jdef is None:
            raise EconomyError(f"Nghề nghiệp không hợp lệ: `{job_id}`.")
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self._lock, self._connect(write=True) as conn:
            self._ensure_pathway_row(conn, gid, uid, now)
            conn.execute(
                "UPDATE user_pathways SET job_id = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (jdef.id, now, gid, uid),
            )
            row = conn.execute(
                "SELECT * FROM user_pathways WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
        return self._format_pathway_row(row)

    def process_work_pathway_tick(
        self,
        guild_id: int | str,
        user_id: int | str,
        *,
        lotm_drop_chance: float = LOTM_GROUP_DROP_CHANCE,
        special_drop_chance: float = SPECIAL_GROUP_DROP_CHANCE,
        affinity_drop_bonus: float = AFFINITY_DROP_BONUS,
        beyonder_lotm_drop_chance: float = BEYONDER_LOTM_DROP_CHANCE,
        beyonder_special_drop_chance: float = BEYONDER_SPECIAL_DROP_CHANCE,
        beyonder_affinity_bonus: float = BEYONDER_AFFINITY_BONUS,
        potion_pity_max: int = POTION_PITY_WORKS,
        digestion_chance: float = DIGESTION_TRIGGER_CHANCE,
        digestion_gain_min: int = DIGESTION_GAIN_MIN,
        digestion_gain_max: int = DIGESTION_GAIN_MAX,
        material_chance: float = MATERIAL_DROP_CHANCE,
        material_pity_max: int = MATERIAL_PITY_WORKS,
        rng: random.Random | None = None,
    ) -> dict[str, Any]:
        """Process secret potion drop (with pity), digestion roll, and characteristic drop after /work."""
        r = rng or random
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self._lock, self._connect(write=True) as conn:
            row = self._ensure_pathway_row(conn, gid, uid, now)
            pet_bonuses = self._get_pet_bonuses_locked(conn, gid, uid)
            pet_cfg = config.get_setting("PET_CONFIG", {}) or {}
            pet_lv = self._add_equipped_pet_exp_locked(conn, gid, uid, _cfg_int(pet_cfg, "exp_work", 8), now)
            job_id = row["job_id"]
            pathway_id = row["pathway_id"]
            seq = int(row["sequence_num"]) if row["sequence_num"] is not None else None
            digestion = int(row["digestion"])
            materials = int(row["materials"])
            stash = self._parse_stash(row["stash_json"])
            seen_intro = int(row["seen_intro"])
            potion_pity = int(row["potion_pity"]) + 1
            mat_pity = int(row["material_pity"])
            works = int(row["works_completed"]) + 1

            is_beyonder = pathway_id is not None and seq is not None
            guaranteed_potion = potion_pity >= max(1, int(potion_pity_max))
            dropped_pdef = roll_pathway_potion_drop(
                job_id,
                is_beyonder=is_beyonder,
                current_pathway_id=pathway_id,
                guaranteed=guaranteed_potion,
                lotm_drop_chance=lotm_drop_chance,
                special_drop_chance=special_drop_chance,
                affinity_drop_bonus=affinity_drop_bonus,
                beyonder_lotm_drop_chance=beyonder_lotm_drop_chance,
                beyonder_special_drop_chance=beyonder_special_drop_chance,
                beyonder_affinity_bonus=beyonder_affinity_bonus,
                rng=r,
            )

            dropped_potion_id: str | None = None
            first_discovery = False
            if dropped_pdef is not None:
                dropped_potion_id = dropped_pdef.id
                stash.append(dropped_pdef.id)
                potion_pity = 0
                if not seen_intro:
                    first_discovery = True
                    seen_intro = 1

            digestion_added = 0
            pet_extra_dig = 0
            dropped_material = False
            # Xác Nhập Ma (+5% rơi nguyên liệu đột phá) & Thời Không Của Thần (x2 tỉ lệ tiêu hóa và rơi nguyên liệu)
            mods = self._compute_modifiers_locked(conn, gid, uid, now) if config.is_feature_enabled("cultivation", True) else {}
            story_mods = self._get_story_modifiers_locked(conn, gid, uid) if config.is_feature_enabled("stories", True) else {}
            pw_drop_mult = float(story_mods.get("pathway_drop_mult", 1.0) or 1.0)
            eff_dig_chance = min(1.0, float(digestion_chance) * pw_drop_mult)
            mat_bonus = max(0.0, float(mods.get("pathway_material_bonus_pct", 0) or 0) / 100.0)
            eff_mat_chance = min(1.0, (float(material_chance) + mat_bonus) * pw_drop_mult)
            if is_beyonder and seq is not None and seq > 0:
                if digestion < 100 and r.random() < eff_dig_chance:
                    d_lo = max(1, min(int(digestion_gain_min), int(digestion_gain_max)))
                    d_hi = max(d_lo, int(digestion_gain_max))
                    gain = r.randint(d_lo, d_hi)
                    new_dig = min(100, digestion + gain)
                    digestion_added = new_dig - digestion
                    digestion = new_dig

                if pet_bonuses["pet_digestion_chance"] > 0 and r.random() < float(pet_bonuses["pet_digestion_chance"]):
                    pet_extra_dig = 2
                    if digestion < 100:
                        new_dig = min(100, digestion + 2)
                        digestion_added += new_dig - digestion
                        digestion = new_dig

                mat_pity += 1
                if mat_pity >= max(1, int(material_pity_max)) or r.random() < eff_mat_chance:
                    materials += 1
                    dropped_material = True
                    mat_pity = 0

            conn.execute(
                """
                UPDATE user_pathways
                SET digestion = ?, materials = ?, stash_json = ?, seen_intro = ?,
                    potion_pity = ?, material_pity = ?, works_completed = ?, updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (
                    digestion,
                    materials,
                    json.dumps(stash, ensure_ascii=False),
                    seen_intro,
                    potion_pity,
                    mat_pity,
                    works,
                    now,
                    gid,
                    uid,
                ),
            )
            if is_beyonder and pathway_id is not None and seq is not None:
                conn.execute(
                    """
                    INSERT INTO user_pathway_progress (
                        guild_id, user_id, pathway_id, sequence_num, digestion, materials, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(guild_id, user_id, pathway_id)
                    DO UPDATE SET sequence_num = excluded.sequence_num,
                                  digestion = excluded.digestion,
                                  materials = excluded.materials,
                                  updated_at = excluded.updated_at
                    """,
                    (gid, uid, pathway_id, seq, digestion, materials, now),
                )
            updated = conn.execute(
                "SELECT * FROM user_pathways WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()

        return {
            "profile": self._format_pathway_row(updated),
            "dropped_potion_id": dropped_potion_id,
            "first_discovery": first_discovery,
            "hit_pity": guaranteed_potion and dropped_potion_id is not None,
            "digestion_added": digestion_added,
            "pet_extra_digestion": pet_extra_dig,
            "pet_level_up": pet_lv,
            "dropped_material": dropped_material,
        }

    def drink_stashed_potion(
        self,
        guild_id: int | str,
        user_id: int | str,
        pathway_id: str,
    ) -> dict[str, Any]:
        """Drink a stashed potion while mortal to awaken as a Sequence 9 Phi Phàm Nhân."""
        pdef = get_pathway_def(pathway_id)
        if pdef is None:
            raise EconomyError("Ma Dược không hợp lệ.")
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self._lock, self._connect(write=True) as conn:
            row = self._ensure_pathway_row(conn, gid, uid, now)
            if row["pathway_id"] is not None:
                raise EconomyError(
                    "Bạn đã là Phi Phàm Nhân rồi! Để đổi sang Con Đường khác, hãy mua **Thuốc Chuyển Đổi Con Đường (5,000)** ở `/shop` và dùng `/pathway switch`."
                )
            stash = self._parse_stash(row["stash_json"])
            if pdef.id not in stash:
                raise EconomyError("Trong kho của bạn không có Ma Dược của Con Đường này.")
            stash.remove(pdef.id)
            conn.execute(
                """
                UPDATE user_pathways
                SET pathway_id = ?, sequence_num = 9, digestion = 0, materials = 0,
                    stash_json = ?, updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (pdef.id, json.dumps(stash, ensure_ascii=False), now, gid, uid),
            )
            conn.execute(
                """
                INSERT INTO user_pathway_progress (
                    guild_id, user_id, pathway_id, sequence_num, digestion, materials, updated_at
                ) VALUES (?, ?, ?, 9, 0, 0, ?)
                ON CONFLICT(guild_id, user_id, pathway_id)
                DO UPDATE SET sequence_num = excluded.sequence_num,
                              digestion = excluded.digestion,
                              materials = excluded.materials,
                              updated_at = excluded.updated_at
                """,
                (gid, uid, pdef.id, now),
            )
            updated = conn.execute(
                "SELECT * FROM user_pathways WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
        self._invalidate_mod_cache(gid, uid)
        return {"pathway_id": pdef.id, "profile": self._format_pathway_row(updated)}

    def switch_pathway_with_item(
        self,
        guild_id: int | str,
        user_id: int | str,
        target_pathway_id: str,
    ) -> dict[str, Any]:
        """Chuyển Con Đường: lưu cấp Danh Sách của Con Đường cũ và khôi phục cấp đã lưu của Con Đường mới (hoặc DS 9)."""
        pdef = get_pathway_def(target_pathway_id)
        if pdef is None:
            raise EconomyError("Con Đường mục tiêu không hợp lệ.")
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self._lock, self._connect(write=True) as conn:
            row = self._ensure_pathway_row(conn, gid, uid, now)
            cur_pid = row["pathway_id"]
            if cur_pid is None or row["sequence_num"] is None:
                raise EconomyError("Bạn chưa uống Ma Dược nào — hãy dùng `/pathway awaken` để thức tỉnh miễn phí trước!")
            if cur_pid == pdef.id:
                raise EconomyError("Bạn đang ở chính Con Đường này rồi.")

            # Kiểm tra đã từng mở Con Đường mục tiêu trước đây chưa
            saved_target = conn.execute(
                "SELECT sequence_num, digestion, materials FROM user_pathway_progress WHERE guild_id = ? AND user_id = ? AND pathway_id = ?",
                (gid, uid, pdef.id),
            ).fetchone()

            stash = self._parse_stash(row["stash_json"])
            consumed_potion = False
            if saved_target is None:
                if pdef.id not in stash:
                    raise EconomyError("Trong kho của bạn chưa có Ma Dược của Con Đường này.")
                stash.remove(pdef.id)
                consumed_potion = True

            # Chân Vương Của Vạn Lối: chuyển đổi Con Đường hoàn toàn miễn phí
            story_mods = self._get_story_modifiers_locked(conn, gid, uid) if config.is_feature_enabled("stories", True) else {}
            free_switch = bool(story_mods.get("free_pathway_switch", False))
            if not free_switch:
                if self._consume_inventory_by_effect_locked(conn, gid, uid, "pathway_switch") is None:
                    raise EconomyError(
                        "Bạn cần có **Thuốc Chuyển Đổi Con Đường** (mua trong `/shop` giá **5,000**) để đổi Con Đường!"
                    )

            # Lưu lại tiến độ của Con Đường hiện tại
            conn.execute(
                """
                INSERT INTO user_pathway_progress (
                    guild_id, user_id, pathway_id, sequence_num, digestion, materials, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(guild_id, user_id, pathway_id)
                DO UPDATE SET sequence_num = excluded.sequence_num,
                              digestion = excluded.digestion,
                              materials = excluded.materials,
                              updated_at = excluded.updated_at
                """,
                (gid, uid, cur_pid, int(row["sequence_num"]), int(row["digestion"]), int(row["materials"]), now),
            )

            # Khôi phục tiến độ của Con Đường đích (nếu chưa từng cày thì bắt đầu từ Danh Sách 9)
            if saved_target is not None:
                new_seq = int(saved_target["sequence_num"])
                new_dig = int(saved_target["digestion"])
                new_mat = int(saved_target["materials"])
            else:
                new_seq = 9
                new_dig = 0
                new_mat = 0
                conn.execute(
                    """
                    INSERT INTO user_pathway_progress (
                        guild_id, user_id, pathway_id, sequence_num, digestion, materials, updated_at
                    ) VALUES (?, ?, ?, 9, 0, 0, ?)
                    ON CONFLICT(guild_id, user_id, pathway_id) DO NOTHING
                    """,
                    (gid, uid, pdef.id, now),
                )

            conn.execute(
                """
                UPDATE user_pathways
                SET pathway_id = ?, sequence_num = ?, digestion = ?, materials = ?, stash_json = ?, updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (pdef.id, new_seq, new_dig, new_mat, json.dumps(stash, ensure_ascii=False), now, gid, uid),
            )
            updated = conn.execute(
                "SELECT * FROM user_pathways WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
        self._invalidate_mod_cache(gid, uid)
        return {
            "old_pathway_id": cur_pid,
            "new_pathway_id": pdef.id,
            "sequence_num": int(updated["sequence_num"]),
            "restored": saved_target is not None,
            "free_switch": free_switch,
            "consumed_potion": consumed_potion,
            "profile": self._format_pathway_row(updated),
        }

    def get_saved_pathway_progress(self, guild_id: int | str, user_id: int | str) -> dict[str, int]:
        """Trả về map {pathway_id: sequence_num} của tất cả Con Đường người chơi đã từng mở."""
        gid, uid = str(guild_id), str(user_id)
        with self._lock, self._connect(write=False) as conn:
            rows = conn.execute(
                "SELECT pathway_id, sequence_num FROM user_pathway_progress WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchall()
        return {str(r["pathway_id"]): int(r["sequence_num"]) for r in rows}

    def advance_pathway(
        self,
        guild_id: int | str,
        user_id: int | str,
        *,
        lose_control_penalty: int = LOSE_CONTROL_DIGESTION_PENALTY,
        rng: random.Random | None = None,
    ) -> dict[str, Any]:
        """Attempt breakthrough from current Sequence to Sequence - 1 with decreasing max caps."""
        r = rng or random
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self._lock, self._connect(write=True) as conn:
            row = self._ensure_pathway_row(conn, gid, uid, now)
            pid = row["pathway_id"]
            if not pid or row["sequence_num"] is None:
                raise EconomyError("Bạn chưa trở thành Phi Phàm Nhân. Hãy uống Ma Dược bằng `/pathway awaken` trước!")
            cur_seq = int(row["sequence_num"])
            if cur_seq <= 0:
                raise EconomyError("Bạn đã đạt **Danh Sách 0 — Chân Thần**, đỉnh cao tối thượng của Con Đường này!")

            next_seq = cur_seq - 1
            needed = SEQUENCE_RULES[next_seq]["materials_needed"]
            materials = int(row["materials"])
            digestion = int(row["digestion"])
            if materials < needed:
                raise EconomyError(
                    f"Cần **{needed}** Đặc Tính Phi Phàm để đột phá Danh Sách {next_seq} (bạn mới có **{materials}**)."
                )

            chance_pct = compute_breakthrough_chance(next_seq, digestion)
            success = (r.random() * 100.0) < chance_pct
            if success:
                conn.execute(
                    """
                    UPDATE user_pathways
                    SET sequence_num = ?, digestion = 0, materials = ?, material_pity = 0, updated_at = ?
                    WHERE guild_id = ? AND user_id = ?
                    """,
                    (next_seq, materials - needed, now, gid, uid),
                )
                conn.execute(
                    """
                    INSERT INTO user_pathway_progress (
                        guild_id, user_id, pathway_id, sequence_num, digestion, materials, updated_at
                    ) VALUES (?, ?, ?, ?, 0, ?, ?)
                    ON CONFLICT(guild_id, user_id, pathway_id)
                    DO UPDATE SET sequence_num = excluded.sequence_num,
                                  digestion = 0,
                                  materials = excluded.materials,
                                  updated_at = excluded.updated_at
                    """,
                    (gid, uid, pid, next_seq, materials - needed, now),
                )
                story_unlocks: list[dict[str, Any]] = []
                if next_seq == 0 and config.is_feature_enabled("stories", True):
                    story_cfg = self._story_cfg()
                    u_tk = self._try_unlock_story_locked(conn, gid, uid, "thoi_khong_cua_than", 2, story_cfg, now)
                    if u_tk is not None:
                        story_unlocks.append(u_tk)
                    # Kiểm tra Chân Vương Của Vạn Lối: đạt Danh Sách 0 của TẤT CẢ con đường
                    seq0_rows = conn.execute(
                        "SELECT pathway_id FROM user_pathway_progress WHERE guild_id = ? AND user_id = ? AND sequence_num = 0",
                        (gid, uid),
                    ).fetchall()
                    seq0_ids = {str(r["pathway_id"]) for r in seq0_rows}
                    if all(req_pid in seq0_ids for req_pid in PATHWAY_ORDER):
                        u_cv = self._try_unlock_story_locked(conn, gid, uid, "chan_vuong_van_loi", 5, story_cfg, now)
                        if u_cv is not None:
                            story_unlocks.append(u_cv)
                updated = conn.execute(
                    "SELECT * FROM user_pathways WHERE guild_id = ? AND user_id = ?",
                    (gid, uid),
                ).fetchone()
                self._invalidate_mod_cache(gid, uid)
                return {
                    "success": True,
                    "lost_control": False,
                    "chance_pct": chance_pct,
                    "pathway_id": pid,
                    "old_seq": cur_seq,
                    "new_seq": next_seq,
                    "materials_spent": needed,
                    "story_unlocks": story_unlocks,
                    "profile": self._format_pathway_row(updated),
                }

            new_dig = max(0, digestion - max(0, int(lose_control_penalty)))
            new_mat = max(0, materials - 1)
            conn.execute(
                """
                UPDATE user_pathways
                SET digestion = ?, materials = ?, updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (new_dig, new_mat, now, gid, uid),
            )
            conn.execute(
                """
                INSERT INTO user_pathway_progress (
                    guild_id, user_id, pathway_id, sequence_num, digestion, materials, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(guild_id, user_id, pathway_id)
                DO UPDATE SET sequence_num = excluded.sequence_num,
                              digestion = excluded.digestion,
                              materials = excluded.materials,
                              updated_at = excluded.updated_at
                """,
                (gid, uid, pid, cur_seq, new_dig, new_mat, now),
            )
            updated = conn.execute(
                "SELECT * FROM user_pathways WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
            return {
                "success": False,
                "lost_control": True,
                "chance_pct": chance_pct,
                "pathway_id": pid,
                "old_seq": cur_seq,
                "new_seq": cur_seq,
                "materials_spent": 1,
                "profile": self._format_pathway_row(updated),
            }

    def get_pathway_leaderboard(self, guild_id: int | str, limit: int = 10) -> list[dict[str, Any]]:
        gid = str(guild_id)
        lim = max(1, min(25, int(limit)))
        with self._lock, self._connect(write=False) as conn:
            rows = conn.execute(
                """
                SELECT user_id, job_id, pathway_id, sequence_num, digestion, materials, works_completed
                FROM user_pathways
                WHERE guild_id = ? AND pathway_id IS NOT NULL AND sequence_num IS NOT NULL
                ORDER BY sequence_num ASC, digestion DESC, works_completed DESC
                LIMIT ?
                """,
                (gid, lim),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            seq = int(r["sequence_num"])
            out.append(
                {
                    "user_id": r["user_id"],
                    "job_id": r["job_id"],
                    "pathway_id": r["pathway_id"],
                    "sequence_num": seq,
                    "digestion": int(r["digestion"]),
                    "materials": int(r["materials"]),
                    "works_completed": int(r["works_completed"]),
                    "seq_info": get_sequence_info(r["pathway_id"], seq),
                }
            )
        return out

    # --- ORV Story System Public Queries ---

    def get_story_modifiers(self, guild_id: int | str, user_id: int | str) -> dict[str, Any]:
        """Return aggregated ORV Story modifiers for a user (computed dynamically from STORY_CONFIG)."""
        gid, uid = str(guild_id), str(user_id)
        with self._lock, self._connect(write=False) as conn:
            return self._get_story_modifiers_locked(conn, gid, uid)

    def get_user_story_profile(self, guild_id: int | str, user_id: int | str) -> dict[str, Any]:
        """Return unlocked Stories, active modifiers, daily usage/cap, and progress stats for a user."""
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        today_vn = self._today_vn(now)
        story_cfg = self._story_cfg()
        window_size = max(1, self._story_cfg_int(story_cfg, "lie_eater_window_size"))

        with self._lock, self._connect(write=False) as conn:
            s_rows = conn.execute(
                "SELECT story_id, tier, unlocked_at, updated_at FROM user_stories WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchall()
            p_row = conn.execute(
                "SELECT * FROM user_story_progress WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
            pw_effects = self._get_effective_pathway_effects_locked(conn, gid, uid)

        tiers_map: dict[str, int] = {}
        unlocked: dict[str, dict[str, Any]] = {}
        for r in s_rows:
            sid = str(r["story_id"])
            tier = int(r["tier"])
            sdef = get_story_def(sid)
            t_info = get_tier_info(tier)
            if sdef is None or t_info is None or tier not in sdef.available_tiers:
                continue
            tiers_map[sid] = tier
            unlocked[sid] = {
                "story_id": sid,
                "story_name": sdef.name,
                "tier": tier,
                "tier_label": t_info["label"],
                "tier_tag": t_info["tag"],
                "tier_color": t_info["color"],
                "effect_text": format_story_effect(sid, tier, story_cfg),
                "unlocked_at": int(r["unlocked_at"]),
                "updated_at": int(r["updated_at"]),
            }

        modifiers = compute_story_modifiers(
            tiers_map,
            story_cfg,
            story_amp_pct=float(pw_effects.get("story_amp_pct", 0.0)),
        )
        daily_cap = max(0, int(modifiers.get("daily_casino_bonus_cap", 0)))

        if p_row is None:
            daily_work_count = 0
            daily_casino_bonus_used = 0
            work_high_roll_streak = 0
            best_work_high_roll_streak = 0
            bj_nbj_streak = 0
            best_bj_nbj_streak = 0
            best_mines_k_eff = 0
            raw_window = ""
            best_lie_eater_wr = 0.0
        else:
            same_day = str(p_row["daily_date"] or "") == today_vn
            daily_work_count = int(p_row["daily_work_count"]) if same_day else 0
            daily_casino_bonus_used = int(p_row["daily_casino_bonus_used"]) if same_day else 0
            work_high_roll_streak = int(p_row["work_high_roll_streak"])
            best_work_high_roll_streak = int(p_row["best_work_high_roll_streak"])
            bj_nbj_streak = int(p_row["bj_nbj_streak"])
            best_bj_nbj_streak = int(p_row["best_bj_nbj_streak"])
            best_mines_k_eff = int(p_row["best_mines_k_eff"])
            raw_window = str(p_row["lie_eater_window"] or "")
            best_lie_eater_wr = float(p_row["best_lie_eater_wr"] or 0.0)

        eff_window = raw_window[-window_size:] if raw_window else ""
        games_in_window = len(eff_window)
        wins_in_window = eff_window.count("W")
        current_wr = round((wins_in_window * 100.0) / float(games_in_window), 2) if games_in_window > 0 else 0.0

        return {
            "unlocked": unlocked,
            "modifiers": modifiers,
            "daily_date": today_vn,
            "daily_work_count": daily_work_count,
            "daily_casino_bonus_used": daily_casino_bonus_used,
            "daily_casino_bonus_remaining": max(0, daily_cap - daily_casino_bonus_used),
            "work_high_roll_streak": work_high_roll_streak,
            "best_work_high_roll_streak": best_work_high_roll_streak,
            "bj_nbj_streak": bj_nbj_streak,
            "best_bj_nbj_streak": best_bj_nbj_streak,
            "best_mines_k_eff": best_mines_k_eff,
            "lie_eater_games_in_window": games_in_window,
            "lie_eater_window_size": window_size,
            "lie_eater_current_wr": current_wr,
            "best_lie_eater_wr": best_lie_eater_wr,
        }

    def get_story_leaderboard(self, guild_id: int | str, limit: int = 15) -> list[dict[str, Any]]:
        """Return server Story leaderboard ranked by total_score, unlocked_count, and highest_tier."""
        gid = str(guild_id)
        lim = max(1, min(50, int(limit)))
        with self._lock, self._connect(write=False) as conn:
            rows = conn.execute(
                """
                SELECT user_id, story_id, tier, updated_at
                FROM user_stories
                WHERE guild_id = ?
                """,
                (gid,),
            ).fetchall()

        per_user: dict[str, dict[str, Any]] = {}
        for r in rows:
            sid = str(r["story_id"])
            tier = int(r["tier"])
            sdef = get_story_def(sid)
            t_info = STORY_TIERS.get(tier)
            if sdef is None or t_info is None or tier not in sdef.available_tiers:
                continue
            uid = str(r["user_id"])
            entry = per_user.setdefault(
                uid,
                {
                    "user_id": uid,
                    "unlocked_count": 0,
                    "total_score": 0,
                    "highest_tier": 0,
                    "highest_tier_label": "",
                    "_last_updated": 0,
                },
            )
            entry["unlocked_count"] += 1
            entry["total_score"] += int(t_info["score"])
            if tier > entry["highest_tier"]:
                entry["highest_tier"] = tier
                entry["highest_tier_label"] = str(t_info["label"])
            entry["_last_updated"] = max(entry["_last_updated"], int(r["updated_at"]))

        ranked = sorted(
            per_user.values(),
            key=lambda item: (
                -item["total_score"],
                -item["unlocked_count"],
                -item["highest_tier"],
                item["_last_updated"],
                item["user_id"],
            ),
        )[:lim]
        return [
            {
                "user_id": item["user_id"],
                "unlocked_count": item["unlocked_count"],
                "total_score": item["total_score"],
                "highest_tier": item["highest_tier"],
                "highest_tier_label": item["highest_tier_label"],
            }
            for item in ranked
        ]

    def _migrate_v2_user_stories_to_v1_locked(self, conn: sqlite3.Connection, us_cols: set[str]) -> None:
        """Safely rebuild a Story v2 user_stories(grade) table back to Story v1 user_stories(tier)."""
        now = int(time.time())
        v2_to_v1 = {
            "sage_eye": "sages_eye",
            "supreme_skill": "absolute_strength",
            "lie_eater": "lie_eater",
            "rebel_scenario": "industrial_revolution",
            "dao_heart": "mystic_punch",
        }
        grade_expr = "COALESCE(grade, 1)" if "grade" in us_cols else "1"
        started_tx = False
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
            started_tx = True
        try:
            rows = conn.execute(
                f"SELECT guild_id, user_id, story_id, {grade_expr} AS raw_tier, unlocked_at, updated_at FROM user_stories"
            ).fetchall()
            merged: dict[tuple[str, str, str], tuple[int, int, int]] = {}
            for r in rows:
                gid = str(r["guild_id"])
                uid = str(r["user_id"])
                raw_sid = str(r["story_id"]).strip().lower()
                v1_sid = v2_to_v1.get(raw_sid, raw_sid)
                sdef = get_story_def(v1_sid)
                if sdef is None:
                    continue
                raw_t = int(r["raw_tier"] or 1)
                valid_tiers = sorted(sdef.available_tiers)
                clamped_t = min(valid_tiers, key=lambda t: (abs(t - raw_t), -t))
                unlocked_at = int(r["unlocked_at"] or now)
                updated_at = int(r["updated_at"] or now)
                key = (gid, uid, sdef.id)
                prev = merged.get(key)
                if prev is None or clamped_t > prev[0]:
                    merged[key] = (
                        clamped_t,
                        min(unlocked_at, prev[1]) if prev else unlocked_at,
                        max(updated_at, prev[2]) if prev else updated_at,
                    )

            conn.execute("DROP TABLE IF EXISTS user_stories_v1_mig")
            conn.execute(
                """
                CREATE TABLE user_stories_v1_mig (
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    story_id TEXT NOT NULL,
                    tier INTEGER NOT NULL,
                    unlocked_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    PRIMARY KEY (guild_id, user_id, story_id)
                )
                """
            )
            for (gid, uid, sid), (tier, unlocked_at, updated_at) in merged.items():
                conn.execute(
                    """
                    INSERT INTO user_stories_v1_mig (guild_id, user_id, story_id, tier, unlocked_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (gid, uid, sid, tier, unlocked_at, updated_at),
                )
            conn.execute("DROP TABLE user_stories")
            conn.execute("ALTER TABLE user_stories_v1_mig RENAME TO user_stories")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_stories_guild_user ON user_stories (guild_id, user_id)")
            if started_tx:
                conn.execute("COMMIT")
        except Exception:
            if started_tx and conn.in_transaction:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
            raise

    # ------------------------------------------------------------------
    # Companion Pet System (/pet)
    # ------------------------------------------------------------------

    def _ensure_pet_profile_row(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        now: int,
    ) -> sqlite3.Row:
        row = conn.execute(
            "SELECT * FROM user_pet_profile WHERE guild_id = ? AND user_id = ?",
            (gid, uid),
        ).fetchone()
        if row is None:
            conn.execute(
                """
                INSERT INTO user_pet_profile (guild_id, user_id, updated_at)
                VALUES (?, ?, ?)
                """,
                (gid, uid, now),
            )
            row = conn.execute(
                "SELECT * FROM user_pet_profile WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
        return row

    def _add_equipped_pet_exp_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        exp_gain: int,
        now: int,
    ) -> dict[str, Any] | None:
        if not config.is_feature_enabled("pets", True) or int(exp_gain) <= 0:
            return None
        p_prof = conn.execute(
            "SELECT equipped_pet_id FROM user_pet_profile WHERE guild_id = ? AND user_id = ?",
            (gid, uid),
        ).fetchone()
        if p_prof is None or not p_prof["equipped_pet_id"]:
            return None
        pid = str(p_prof["equipped_pet_id"])
        pet_row = conn.execute(
            "SELECT level, exp, stars FROM user_pets WHERE guild_id = ? AND user_id = ? AND pet_id = ?",
            (gid, uid, pid),
        ).fetchone()
        if pet_row is None:
            return None
        old_lv = int(pet_row["level"])
        if old_lv >= 10:
            return None
        pw_effects = self._get_effective_pathway_effects_locked(conn, gid, uid)
        pet_exp_pct = max(0.0, float(pw_effects.get("pet_exp_bonus_pct", 0.0)))
        eff_gain = max(1, int(round(int(exp_gain) * (1.0 + pet_exp_pct / 100.0))))
        lv = old_lv
        exp = int(pet_row["exp"]) + eff_gain
        while lv < 10 and exp >= PET_EXP_PER_LEVEL.get(lv, 9999):
            exp -= PET_EXP_PER_LEVEL[lv]
            lv += 1
        if lv >= 10:
            exp = 0
        conn.execute(
            "UPDATE user_pets SET level = ?, exp = ?, updated_at = ? WHERE guild_id = ? AND user_id = ? AND pet_id = ?",
            (lv, exp, now, gid, uid, pid),
        )
        if lv > old_lv:
            pdef = get_pet_def(pid)
            return {
                "pet_id": pid,
                "pet_name": pdef.name if pdef else pid,
                "old_level": old_lv,
                "new_level": lv,
                "stars": int(pet_row["stars"]),
            }
        return None

    def _get_pet_bonuses_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
    ) -> dict[str, Any]:
        pet_cfg = config.get_setting("PET_CONFIG", {}) or {}
        p_scale = max(50, min(200, _cfg_int(pet_cfg, "effect_scale_pct", 100)))
        out: dict[str, Any] = {
            "pet_work_pct": 0,
            "pet_daily_pct": 0,
            "shield_keep_chance": 0.0,
            "bank_cap_pct": 0,
            "rob_loss_reduce_pct": 0,
            "exp_pct": 0,
            "pet_digestion_chance": 0.0,
            "equipped_pet": None,
        }
        if not config.is_feature_enabled("pets", True):
            return out

        p_prof = conn.execute(
            "SELECT equipped_pet_id FROM user_pet_profile WHERE guild_id = ? AND user_id = ?",
            (gid, uid),
        ).fetchone()
        if p_prof is not None and p_prof["equipped_pet_id"]:
            pid = str(p_prof["equipped_pet_id"])
            pdef = get_pet_def(pid)
            p_row = conn.execute(
                "SELECT level, exp, stars FROM user_pets WHERE guild_id = ? AND user_id = ? AND pet_id = ?",
                (gid, uid, pid),
            ).fetchone()
            if pdef is not None and p_row is not None:
                lv = int(p_row["level"])
                stars = int(p_row["stars"])
                fx = compute_pet_effects(
                    pid,
                    lv,
                    stars,
                    effect_scale_pct=p_scale,
                )
                out["pet_work_pct"] = fx["work_pct"]
                out["pet_daily_pct"] = fx["daily_pct"]
                out["shield_keep_chance"] = round(min(0.75, float(fx["shield_keep_chance"])), 3)
                out["bank_cap_pct"] = fx["bank_cap_pct"]
                out["rob_loss_reduce_pct"] = min(35, fx["rob_loss_reduce_pct"])
                out["exp_pct"] = fx["exp_pct"]
                out["pet_digestion_chance"] = fx["extra_digestion_chance"]
                out["equipped_pet"] = {
                    "pet_id": pid,
                    "name": pdef.name,
                    "tier": pdef.tier,
                    "tier_tag": PET_TIER_META[pdef.tier]["tag"],
                    "archetype": pdef.archetype,
                    "level": lv,
                    "exp": int(p_row["exp"]),
                    "stars": stars,
                    "effects": fx,
                }
        return out

    def get_pet_bonuses(self, guild_id: int | str, user_id: int | str) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        with self._lock, self._connect(write=False) as conn:
            return self._get_pet_bonuses_locked(conn, gid, uid)

    def get_pet_bag(self, guild_id: int | str, user_id: int | str) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        pet_cfg = config.get_setting("PET_CONFIG", {}) or {}
        p_scale = max(50, min(200, _cfg_int(pet_cfg, "effect_scale_pct", 100)))
        with self._lock, self._connect(write=False) as conn:
            p_prof = conn.execute(
                "SELECT * FROM user_pet_profile WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
            rows = conn.execute(
                "SELECT pet_id, level, exp, stars, obtained_at FROM user_pets WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchall()
            bonuses = self._get_pet_bonuses_locked(conn, gid, uid)

        equipped_id = str(p_prof["equipped_pet_id"]) if (p_prof is not None and p_prof["equipped_pet_id"]) else None
        pets: list[dict[str, Any]] = []
        for r in rows:
            pid = str(r["pet_id"])
            pdef = get_pet_def(pid)
            if pdef is None:
                continue
            lv = int(r["level"])
            stars = int(r["stars"])
            t_meta = PET_TIER_META[pdef.tier]
            fx = compute_pet_effects(
                pid,
                lv,
                stars,
                effect_scale_pct=p_scale,
            )
            pets.append(
                {
                    "pet_id": pid,
                    "name": pdef.name,
                    "tier": pdef.tier,
                    "tier_name": t_meta["name"],
                    "tier_tag": t_meta["tag"],
                    "tier_order": t_meta["order"],
                    "archetype": pdef.archetype,
                    "level": lv,
                    "exp": int(r["exp"]),
                    "next_exp": PET_EXP_PER_LEVEL.get(lv, 0),
                    "stars": stars,
                    "multiplier": compute_pet_multiplier(
                        lv,
                        stars,
                        effect_scale_pct=p_scale,
                    ),
                    "effects": fx,
                    "lore": pdef.lore,
                    "equipped": pid == equipped_id,
                }
            )
        pets.sort(key=lambda x: (-int(x["equipped"]), -x["tier_order"], -x["stars"], -x["level"], x["pet_id"]))
        return {
            "equipped_pet_id": equipped_id,
            "equipped_pet": bonuses["equipped_pet"],
            "essence": int(p_prof["essence"]) if p_prof is not None else 0,
            "pity_epic": int(p_prof["pity_epic"]) if p_prof is not None else 0,
            "pity_legendary": int(p_prof["pity_legendary"]) if p_prof is not None else 0,
            "pity_mythic": int(p_prof["pity_mythic"]) if p_prof is not None else 0,
            "total_rolls": int(p_prof["total_rolls"]) if p_prof is not None else 0,
            "story_boost_pct": 0,
            "owned_count": len(pets),
            "total_species": len(PET_DEFS),
            "pets": pets,
        }

    def equip_pet(self, guild_id: int | str, user_id: int | str, pet_id: str | None) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        clean_pid = str(pet_id).strip().lower() if pet_id and str(pet_id).strip().lower() not in ("none", "clear", "empty") else None

        with self._lock, self._connect(write=True) as conn:
            self._ensure_pet_profile_row(conn, gid, uid, now)
            if clean_pid is not None:
                pdef = get_pet_def(clean_pid)
                if pdef is None:
                    raise EconomyError(f"Không tìm thấy loài Linh Thú `{clean_pid}`.")
                owned = conn.execute(
                    "SELECT 1 FROM user_pets WHERE guild_id = ? AND user_id = ? AND pet_id = ?",
                    (gid, uid, pdef.id),
                ).fetchone()
                if owned is None:
                    raise EconomyError(f"Bạn chưa sở hữu Linh Thú **{pdef.name}**.")
            conn.execute(
                "UPDATE user_pet_profile SET equipped_pet_id = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (clean_pid, now, gid, uid),
            )
        return self.get_pet_bag(gid, uid)

    def upgrade_pet_with_essence(self, guild_id: int | str, user_id: int | str, pet_id: str) -> dict[str, Any]:
        pdef = get_pet_def(pet_id)
        if pdef is None:
            raise EconomyError(f"Không tìm thấy Linh Thú `{pet_id}`.")
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        pet_cfg = config.get_setting("PET_CONFIG", {}) or {}
        ess_base = max(1, _cfg_int(pet_cfg, "upgrade_essence_base", 10))
        coin_base = max(0, _cfg_int(pet_cfg, "upgrade_coin_base", 800))

        with self._lock, self._connect(write=True) as conn:
            p_prof = self._ensure_pet_profile_row(conn, gid, uid, now)
            p_row = conn.execute(
                "SELECT level, exp, stars FROM user_pets WHERE guild_id = ? AND user_id = ? AND pet_id = ?",
                (gid, uid, pdef.id),
            ).fetchone()
            if p_row is None:
                raise EconomyError(f"Bạn chưa sở hữu **{pdef.name}**.")
            cur_lv = int(p_row["level"])
            if cur_lv >= 10:
                raise EconomyError(f"**{pdef.name}** đã đạt cấp độ tối đa (**Lv.10**).")

            ess_cost, coin_cost = compute_pet_upgrade_cost(
                pdef.tier, cur_lv, essence_base=ess_base, coin_base=coin_base
            )
            cur_ess = int(p_prof["essence"])
            if cur_ess < ess_cost:
                raise EconomyError(
                    f"Không đủ **Tinh Hoa Linh Thú** để nâng cấp (cần **{ess_cost:,}**, hiện có **{cur_ess:,}**)."
                )
            w_row = self._ensure_wallet_row(conn, gid, uid, now)
            bal = int(w_row["balance"])
            if bal < coin_cost:
                raise InsufficientFundsError(bal, coin_cost, f"Không đủ coin nâng cấp Linh Thú ({bal:,}/{coin_cost:,}).")

            new_bal = bal - coin_cost
            new_ess = cur_ess - ess_cost
            new_lv = cur_lv + 1
            kept_exp = 0 if new_lv >= 10 else min(int(p_row["exp"]), max(0, PET_EXP_PER_LEVEL.get(new_lv, 9999) - 1))
            if coin_cost > 0:
                conn.execute(
                    "UPDATE wallets SET balance = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (new_bal, now, gid, uid),
                )
                self._insert_tx(
                    conn,
                    gid=gid,
                    uid=uid,
                    delta=-coin_cost,
                    balance_after=new_bal,
                    tx_type="pet_upgrade",
                    source=pdef.id,
                    meta={"new_level": new_lv, "essence_spent": ess_cost},
                    now=now,
                )
            conn.execute(
                "UPDATE user_pet_profile SET essence = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (new_ess, now, gid, uid),
            )
            conn.execute(
                "UPDATE user_pets SET level = ?, exp = ?, updated_at = ? WHERE guild_id = ? AND user_id = ? AND pet_id = ?",
                (new_lv, kept_exp, now, gid, uid, pdef.id),
            )

        bag = self.get_pet_bag(gid, uid)
        upgraded = next((x for x in bag["pets"] if x["pet_id"] == pdef.id), None)
        return {
            "pet": upgraded,
            "old_level": cur_lv,
            "new_level": new_lv,
            "essence_spent": ess_cost,
            "coin_spent": coin_cost,
            "essence_after": new_ess,
            "balance_after": new_bal,
        }

    def roll_pets(
        self,
        guild_id: int | str,
        user_id: int | str,
        count: int = 1,
        *,
        rng: random.Random | None = None,
    ) -> dict[str, Any]:
        if int(count) not in (1, 10):
            raise EconomyError("Chỉ hỗ trợ quay `1` hoặc `10` Khế Ước mỗi lần.")
        r = rng or random
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        pet_cfg = dict(config.get_setting("PET_CONFIG", {}) or {})
        cost = int(pet_cfg.get("roll_10_cost", 13500)) if int(count) == 10 else int(pet_cfg.get("roll_1_cost", 1500))
        cost = max(0, cost)

        with self._lock, self._connect(write=True) as conn:
            w_row = self._ensure_wallet_row(conn, gid, uid, now)
            bal = int(w_row["balance"])
            if bal < cost:
                raise InsufficientFundsError(bal, cost, f"Không đủ tiền mặt để mở Khế Ước Linh Thú ({bal:,}/{cost:,}).")

            p_prof = self._ensure_pet_profile_row(conn, gid, uid, now)
            pity_e = int(p_prof["pity_epic"])
            pity_l = int(p_prof["pity_legendary"])
            pity_m = int(p_prof["pity_mythic"])
            total_rolls = int(p_prof["total_rolls"])
            essence = int(p_prof["essence"])
            equipped_id = str(p_prof["equipped_pet_id"]) if p_prof["equipped_pet_id"] else None

            owned_rows = conn.execute(
                "SELECT pet_id, level, stars FROM user_pets WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchall()
            owned_stars = {str(x["pet_id"]): int(x["stars"]) for x in owned_rows}

            new_bal = bal - cost
            if cost > 0:
                conn.execute(
                    "UPDATE wallets SET balance = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (new_bal, now, gid, uid),
                )

            results: list[dict[str, Any]] = []
            tier_counts = {"common": 0, "rare": 0, "epic": 0, "legendary": 0, "mythic": 0}
            total_essence_gained = 0

            # Con Đường Sai Lầm (Error): cộng thêm tỉ lệ Epic, Legendary, Mythic (trừ vào Common để tổng = 100%)
            eff_pet_cfg = dict(pet_cfg)
            pw_effects = self._get_effective_pathway_effects_locked(conn, gid, uid)
            add_epic = max(0.0, float(pw_effects.get("pet_gacha_epic_add_pct", 0.0)))
            add_leg = max(0.0, float(pw_effects.get("pet_gacha_leg_add_pct", 0.0)))
            add_mythic = max(0.0, float(pw_effects.get("pet_gacha_mythic_add_pct", 0.0)))
            total_added = add_epic + add_leg + add_mythic
            if total_added > 0.0:
                base_common = float(eff_pet_cfg.get("rate_common", 58.9))
                base_rare = float(eff_pet_cfg.get("rate_rare", 30.0))
                base_epic = float(eff_pet_cfg.get("rate_epic", 10.0))
                base_leg = float(eff_pet_cfg.get("rate_legendary", 1.0))
                base_mythic = float(eff_pet_cfg.get("rate_mythic", 0.1))
                deduct_common = min(base_common, total_added)
                rem_deduct = max(0.0, total_added - deduct_common)
                deduct_rare = min(base_rare, rem_deduct)
                eff_pet_cfg["rate_common"] = round(max(0.0, base_common - deduct_common), 4)
                eff_pet_cfg["rate_rare"] = round(max(0.0, base_rare - deduct_rare), 4)
                eff_pet_cfg["rate_epic"] = round(base_epic + add_epic, 4)
                eff_pet_cfg["rate_legendary"] = round(base_leg + add_leg, 4)
                eff_pet_cfg["rate_mythic"] = round(base_mythic + add_mythic, 4)

            for idx in range(int(count)):
                min_rare = (int(count) == 10 and idx == 9 and tier_counts["common"] == 9)
                tier = roll_single_pet_tier(
                    pity_epic=pity_e,
                    pity_legendary=pity_l,
                    pity_mythic=pity_m,
                    cfg=eff_pet_cfg,
                    min_rare=min_rare,
                    rng=r,
                )
                tier_counts[tier] = tier_counts.get(tier, 0) + 1
                total_rolls += 1

                if tier == "mythic":
                    pity_m = 0
                    pity_l = 0
                    pity_e = 0
                elif tier == "legendary":
                    pity_m += 1
                    pity_l = 0
                    pity_e = 0
                elif tier == "epic":
                    pity_m += 1
                    pity_l += 1
                    pity_e = 0
                else:
                    pity_m += 1
                    pity_l += 1
                    pity_e += 1

                pid = r.choice(PETS_BY_TIER[tier])
                pdef = PET_DEFS[pid]
                t_meta = PET_TIER_META[tier]

                if pid not in owned_stars:
                    owned_stars[pid] = 1
                    conn.execute(
                        """
                        INSERT INTO user_pets (guild_id, user_id, pet_id, level, exp, stars, obtained_at, updated_at)
                        VALUES (?, ?, ?, 1, 0, 1, ?, ?)
                        """,
                        (gid, uid, pid, now, now),
                    )
                    if not equipped_id:
                        equipped_id = pid
                    results.append(
                        {
                            "pet_id": pid,
                            "name": pdef.name,
                            "tier": tier,
                            "tier_tag": t_meta["tag"],
                            "archetype": pdef.archetype,
                            "status": "new",
                            "stars_after": 1,
                            "essence_gained": 0,
                        }
                    )
                elif owned_stars[pid] < 5:
                    new_st = owned_stars[pid] + 1
                    owned_stars[pid] = new_st
                    conn.execute(
                        "UPDATE user_pets SET stars = ?, updated_at = ? WHERE guild_id = ? AND user_id = ? AND pet_id = ?",
                        (new_st, now, gid, uid, pid),
                    )
                    results.append(
                        {
                            "pet_id": pid,
                            "name": pdef.name,
                            "tier": tier,
                            "tier_tag": t_meta["tag"],
                            "archetype": pdef.archetype,
                            "status": "star_up",
                            "stars_after": new_st,
                            "essence_gained": 0,
                        }
                    )
                else:
                    dupe_ess = int(t_meta["dupe_essence"])
                    essence += dupe_ess
                    total_essence_gained += dupe_ess
                    results.append(
                        {
                            "pet_id": pid,
                            "name": pdef.name,
                            "tier": tier,
                            "tier_tag": t_meta["tag"],
                            "archetype": pdef.archetype,
                            "status": "max_dupe",
                            "stars_after": 5,
                            "essence_gained": dupe_ess,
                        }
                    )

            conn.execute(
                """
                UPDATE user_pet_profile
                SET equipped_pet_id = ?, essence = ?, pity_epic = ?, pity_legendary = ?, pity_mythic = ?,
                    total_rolls = ?, updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (equipped_id, essence, pity_e, pity_l, pity_m, total_rolls, now, gid, uid),
            )
            if cost > 0:
                self._insert_tx(
                    conn,
                    gid=gid,
                    uid=uid,
                    delta=-cost,
                    balance_after=new_bal,
                    tx_type="pet_gacha",
                    source=f"pet_roll_{count}",
                    meta={"count": int(count), "tiers": tier_counts, "essence_gained": total_essence_gained},
                    now=now,
                )

            species_owned = len(owned_stars)

        return {
            "count": int(count),
            "cost": cost,
            "balance_after": new_bal,
            "essence_gained": total_essence_gained,
            "essence_after": essence,
            "pity_epic": pity_e,
            "pity_legendary": pity_l,
            "pity_mythic": pity_m,
            "total_rolls": total_rolls,
            "equipped_pet_id": equipped_id,
            "species_owned": species_owned,
            "results": results,
        }


_ECON_DB_INSTANCE: EconomyDB | None = None
_ECON_DB_LOCK = threading.Lock()


def get_economy_db() -> EconomyDB:
    global _ECON_DB_INSTANCE
    with _ECON_DB_LOCK:
        if _ECON_DB_INSTANCE is None:
            _ECON_DB_INSTANCE = EconomyDB()
        return _ECON_DB_INSTANCE
