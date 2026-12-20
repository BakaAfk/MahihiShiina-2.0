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
    POTION_PITY_WORKS,
    SEQUENCE_RULES,
    SPECIAL_GROUP_DROP_CHANCE,
    compute_breakthrough_chance,
    get_job_def,
    get_pathway_def,
    get_sequence_info,
    roll_pathway_potion_drop,
)
from utils.story_pet_data import (
    GRADE_GIANT,
    GRADE_HISTORICAL,
    GRADE_LEGENDARY,
    GRADE_MYTH,
    PET_DEFS,
    PET_EXP_PER_LEVEL,
    PET_ORDER,
    PET_TIER_META,
    PETS_BY_TIER,
    SPECIAL_BRIBE_SCENARIO,
    STORY_DEFS,
    STORY_GRADE_META,
    STORY_ORDER,
    WORK_SUB_SCENARIOS,
    compute_pet_effects,
    compute_pet_multiplier,
    compute_pet_upgrade_cost,
    format_story_grade_effect,
    get_pet_def,
    get_story_def,
    roll_single_pet_tier,
)

VN_TZ = timezone(timedelta(hours=7))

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


def compute_effective_cooldown(base_sec: int, reduce_pct: int = 0, *, min_sec: int = 60) -> int:
    """Compute effective command cooldown after applying Khí Vận / Nghịch Thiên reduction %."""
    floor = max(1, int(min_sec))
    base = max(floor, int(base_sec or floor))
    red = max(0, min(90, int(reduce_pct or 0)))
    if red <= 0:
        return base
    return max(floor, int(round(base * (1.0 - red / 100.0))))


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


def effective_command_cd_reduce_pct(command: str, mods: dict[str, Any], *, story_cd_pct: int = 0) -> int:
    red = int(mods.get(f"{command}_cd_reduce_pct", 0))
    if command == "work" and int(story_cd_pct) > 0:
        story_cfg = config.get_setting("STORY_CONFIG", {}) or {}
        cap = max(0, min(75, _cfg_int(story_cfg, "work_cd_cap_pct", 45)))
        red = max(red, min(cap, red + int(story_cd_pct)))
    return red


def command_cooldown_seconds(command: str, mods: dict[str, Any], *, story_cd_pct: int = 0) -> int:
    if command == "id steal":
        return max(60, int(config.get_nested("CCCD_CONFIG.steal_cooldown_sec", 7200)))
    default = 1800 if command == "work" else 7200
    base = int(config.get_nested(f"ECONOMY_CONFIG.{command}_cooldown_sec", default))
    red = effective_command_cd_reduce_pct(command, mods, story_cd_pct=story_cd_pct)
    return compute_effective_cooldown(base, red)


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
        "description": "Dùng trong trận /pve khieuchien để hồi ngay 50% Sinh Lực tối đa (tối đa 1 viên/trận).",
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

                CREATE TABLE IF NOT EXISTS user_story_profile (
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    constellation_title TEXT,
                    slot_1 TEXT,
                    slot_2 TEXT,
                    slot_giant TEXT,
                    prob_date TEXT NOT NULL DEFAULT '',
                    prob_used INTEGER NOT NULL DEFAULT 0,
                    bj_nat_streak INTEGER NOT NULL DEFAULT 0,
                    bj_daily_saves INTEGER NOT NULL DEFAULT 0,
                    casino_qual_wins INTEGER NOT NULL DEFAULT 0,
                    casino_qual_total INTEGER NOT NULL DEFAULT 0,
                    casino_qual_window_json TEXT NOT NULL DEFAULT '[]',
                    rebel_jobs_json TEXT NOT NULL DEFAULT '[]',
                    refused_bribe INTEGER NOT NULL DEFAULT 0,
                    bribe_claimed INTEGER NOT NULL DEFAULT 0,
                    lost_control_last INTEGER NOT NULL DEFAULT 0,
                    broke_since_ts INTEGER NOT NULL DEFAULT 0,
                    broke_pay_in INTEGER NOT NULL DEFAULT 0,
                    last_pay_out_ts INTEGER NOT NULL DEFAULT 0,
                    last_pay_in_ts INTEGER NOT NULL DEFAULT 0,
                    rob_defenses_count INTEGER NOT NULL DEFAULT 0,
                    updated_at INTEGER NOT NULL,
                    PRIMARY KEY (guild_id, user_id)
                );

                CREATE TABLE IF NOT EXISTS user_stories (
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    story_id TEXT NOT NULL,
                    grade INTEGER NOT NULL DEFAULT 1,
                    unlocked_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    PRIMARY KEY (guild_id, user_id, story_id)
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
            w_cols = {r["name"] for r in conn.execute("PRAGMA table_info(wallets)").fetchall()}
            if "last_bank_withdraw_ts" not in w_cols:
                conn.execute("ALTER TABLE wallets ADD COLUMN last_bank_withdraw_ts INTEGER NOT NULL DEFAULT 0")
            if "last_tromcccd_ts" not in w_cols:
                conn.execute("ALTER TABLE wallets ADD COLUMN last_tromcccd_ts INTEGER NOT NULL DEFAULT 0")
            if "cccd_alias" not in w_cols:
                conn.execute("ALTER TABLE wallets ADD COLUMN cccd_alias TEXT")
            if "last_alias_ts" not in w_cols:
                conn.execute("ALTER TABLE wallets ADD COLUMN last_alias_ts INTEGER NOT NULL DEFAULT 0")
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
            # Safe column migrations for user_story_profile
            usp_cols = {r["name"] for r in conn.execute("PRAGMA table_info(user_story_profile)").fetchall()}
            if "casino_qual_window_json" not in usp_cols:
                conn.execute("ALTER TABLE user_story_profile ADD COLUMN casino_qual_window_json TEXT NOT NULL DEFAULT '[]'")
            if "bribe_claimed" not in usp_cols:
                conn.execute("ALTER TABLE user_story_profile ADD COLUMN bribe_claimed INTEGER NOT NULL DEFAULT 0")
            if "last_pay_out_ts" not in usp_cols:
                conn.execute("ALTER TABLE user_story_profile ADD COLUMN last_pay_out_ts INTEGER NOT NULL DEFAULT 0")
            if "last_pay_in_ts" not in usp_cols:
                conn.execute("ALTER TABLE user_story_profile ADD COLUMN last_pay_in_ts INTEGER NOT NULL DEFAULT 0")
            if "broke_pay_in" not in usp_cols:
                conn.execute("ALTER TABLE user_story_profile ADD COLUMN broke_pay_in INTEGER NOT NULL DEFAULT 0")

            # Safe table-rebuild migration from legacy PR #6 user_stories(tier NOT NULL) schema
            us_cols = {r["name"] for r in conn.execute("PRAGMA table_info(user_stories)").fetchall()}
            if "tier" in us_cols or "grade" not in us_cols:
                self._migrate_legacy_user_stories_locked(conn, us_cols)
            else:
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_stories_guild_user ON user_stories (guild_id, user_id)"
                )
            # Clean up any legacy 'calamity_ender' records if present from earlier dev snapshots
            conn.execute("UPDATE OR IGNORE user_stories SET story_id = 'dao_heart' WHERE story_id = 'calamity_ender'")
            conn.execute("DELETE FROM user_stories WHERE story_id = 'calamity_ender'")
            conn.execute(
                """
                UPDATE user_story_profile
                SET slot_1 = CASE WHEN slot_2 = 'dao_heart' OR slot_giant = 'dao_heart' THEN NULL ELSE 'dao_heart' END
                WHERE slot_1 = 'calamity_ender'
                """
            )
            conn.execute(
                """
                UPDATE user_story_profile
                SET slot_2 = CASE WHEN slot_1 = 'dao_heart' OR slot_giant = 'dao_heart' THEN NULL ELSE 'dao_heart' END
                WHERE slot_2 = 'calamity_ender'
                """
            )
            conn.execute(
                """
                UPDATE user_story_profile
                SET slot_giant = CASE WHEN slot_1 = 'dao_heart' OR slot_2 = 'dao_heart' THEN NULL ELSE 'dao_heart' END
                WHERE slot_giant = 'calamity_ender'
                """
            )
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
            story_cd = 0
            if last and command != "id steal" and config.is_feature_enabled("cultivation", True):
                mods = self._compute_modifiers_locked(conn, gid, uid, now)
            if last and command == "work" and config.is_feature_enabled("stories", True):
                story_cd = int(self._get_story_pet_bonuses_locked(conn, gid, uid, now)["work_cd_pct"])
            seen = last if last + command_cooldown_seconds(command, mods, story_cd_pct=story_cd) <= now else 0
            conn.execute(
                "INSERT OR IGNORE INTO cooldown_reminders (guild_id, user_id, command, notified_ts) VALUES (?, ?, ?, ?)",
                (gid, uid, command, seen),
            )

    def due_reminders(self) -> list[tuple[int, int, str, int]]:
        now = int(time.time())
        cultivation = config.is_feature_enabled("cultivation", True)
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
                    story_cd = 0
                    if cultivation and command != "id steal":
                        mods = self._compute_modifiers_locked(conn, gid, uid, now)
                    if command == "work" and config.is_feature_enabled("stories", True):
                        story_cd = int(self._get_story_pet_bonuses_locked(conn, gid, uid, now)["work_cd_pct"])
                    if last + command_cooldown_seconds(command, mods, story_cd_pct=story_cd) <= now:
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
            # Track ALL incoming/outgoing /pay transfers (even < 500 SC) for anti-exploit Story guards
            self._ensure_story_profile_row(conn, gid, fid, now)
            conn.execute(
                "UPDATE user_story_profile SET last_pay_out_ts = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (now, now, gid, fid),
            )
            r_sprof = self._ensure_story_profile_row(conn, gid, tid, now)
            r_broke_ts = int(r_sprof["broke_since_ts"] or 0)
            if r_broke_ts > 0 and (now - r_broke_ts) <= 86400:
                conn.execute(
                    """
                    UPDATE user_story_profile
                    SET broke_pay_in = broke_pay_in + ?, last_pay_in_ts = ?, updated_at = ?
                    WHERE guild_id = ? AND user_id = ?
                    """,
                    (received, now, now, gid, tid),
                )
            elif r_broke_ts > 0:
                conn.execute(
                    """
                    UPDATE user_story_profile
                    SET broke_since_ts = 0, broke_pay_in = 0, last_pay_in_ts = ?, updated_at = ?
                    WHERE guild_id = ? AND user_id = ?
                    """,
                    (now, now, gid, tid),
                )
            else:
                conn.execute(
                    "UPDATE user_story_profile SET last_pay_in_ts = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (now, now, gid, tid),
                )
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
                new_wd_ts = last_wd
            elif direction == "withdraw":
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
                else {"bank_after": new_bank},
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
        return compute_modifiers(codes)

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
            sp_bonuses = self._get_story_pet_bonuses_locked(conn, gid, uid, now)
            daily_bonus_pct = int(sp_bonuses["pet_daily_pct"]) + int(sp_bonuses["story_daily_pct"])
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
            unlocked_list: list[dict[str, Any]] = []
            comeback = self._check_comeback_story_locked(
                conn, gid, uid, garnish["balance_after"] + int(row["bank"]), now
            )
            if comeback:
                unlocked_list.append(comeback)
            dao_unl = self._check_dao_heart_story_locked(conn, gid, uid, now, daily_streak=new_streak)
            if dao_unl:
                unlocked_list.append(dao_unl)
            return {
                "reward": reward,
                "streak": new_streak,
                "balance": garnish["balance_after"],
                "date": today_str,
                "freeze_used": freeze_used,
                "garnished": garnish["garnished"],
                "debt_remaining": garnish["debt_remaining"],
                "pet_level_up": pet_lv,
                "unlocked_story": unlocked_list[0] if unlocked_list else None,
                "unlocked_stories": unlocked_list,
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
    ) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        cd = max(60, int(cooldown_sec))

        with self._lock, self._connect(write=True) as conn:
            row = self._ensure_wallet_row(conn, gid, uid, now)
            last_ts = int(row["last_work_ts"])
            if last_ts > 0 and (now - last_ts) < cd:
                raise CooldownError(cd - (now - last_ts))

            amt = max(1, int(reward))
            new_bal = int(row["balance"]) + amt
            conn.execute(
                """
                UPDATE wallets
                SET balance = ?, total_earned_activity = total_earned_activity + ?,
                    last_work_ts = ?, updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (new_bal, amt, now, now, gid, uid),
            )
            self._insert_tx(
                conn,
                gid=gid,
                uid=uid,
                delta=amt,
                balance_after=new_bal,
                tx_type="work",
                source="work",
                meta={"job": job_title},
                now=now,
            )
            garnish = self._apply_cccd_garnish_locked(conn, gid, uid, amt, new_bal, now)
            unlocked = self._check_comeback_story_locked(
                conn, gid, uid, garnish["balance_after"] + int(row["bank"]), now
            )
            unlocked_list = [unlocked] if unlocked else []
            return {
                "reward": amt,
                "balance": garnish["balance_after"],
                "next_work_ts": now + cd,
                "garnished": garnish["garnished"],
                "debt_remaining": garnish["debt_remaining"],
                "unlocked_story": unlocked,
                "unlocked_stories": unlocked_list,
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
        rng: random.Random | None = None,
    ) -> dict[str, Any]:
        r = rng or random
        gid = str(guild_id)
        rid, tid = str(robber_id), str(target_id)
        if rid == tid:
            raise EconomyError("Không thể tự cướp chính mình.")
        now = int(time.time())
        cd = max(60, int(cooldown_sec))

        with self._lock, self._connect(write=True) as conn:
            robber = self._ensure_wallet_row(conn, gid, rid, now)
            target = self._ensure_wallet_row(conn, gid, tid, now)

            last_rob = int(robber["last_rob_ts"])
            if last_rob > 0 and (now - last_rob) < cd:
                raise CooldownError(cd - (now - last_rob))

            t_bal = int(target["balance"])
            r_bal = int(robber["balance"])
            t_nw = t_bal + int(target["bank"])
            r_nw = r_bal + int(robber["bank"])
            if t_bal < int(min_target_wallet):
                raise EconomyError(
                    f"Mục tiêu chỉ có {t_bal:,} trong ví (cần tối thiểu {int(min_target_wallet):,}). "
                    "Tiền trong ngân hàng không thể bị cướp!"
                )
            self._mark_broke_if_needed_locked(conn, gid, rid, r_nw, now)
            r_bonuses = self._get_story_pet_bonuses_locked(conn, gid, rid, now)
            t_bonuses = self._get_story_pet_bonuses_locked(conn, gid, tid, now)

            # Auto-trigger Rob Shield if target owns one (configurable block chance, default 70% in runtime)
            shield_broken = False
            shield_item = self._consume_inventory_by_effect_locked(conn, gid, tid, "rob_shield")
            if shield_item is not None:
                if r.random() < float(shield_block_chance):
                    shield_kept = False
                    rem_qty = shield_item["remaining_qty"]
                    if t_bonuses["shield_keep_chance"] > 0 and r.random() < float(t_bonuses["shield_keep_chance"]):
                        self._restore_inventory_item_locked(conn, gid, tid, int(shield_item["item_id"]), now)
                        shield_kept = True
                        rem_qty += 1

                    reflect_mult = 1.5 * (1.0 + t_bonuses["rob_reflect_bonus_pct"] / 100.0) * (
                        1.0 - r_bonuses["rob_fine_reduce_pct"] / 100.0
                    )
                    eff_fine_pct = min(90, max(1, int(round(int(fine_pct) * reflect_mult))))
                    fine = max(1, (r_bal * eff_fine_pct) // 100) if r_bal > 0 else 0
                    fine = min(fine, r_bal)
                    new_r_bal = r_bal - fine
                    new_t_bal = t_bal + fine
                    conn.execute(
                        "UPDATE wallets SET balance = ?, last_rob_ts = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                        (new_r_bal, now, now, gid, rid),
                    )
                    conn.execute(
                        "UPDATE wallets SET balance = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                        (new_t_bal, now, gid, tid),
                    )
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
                            delta=fine,
                            balance_after=new_t_bal,
                            tx_type="rob_shield_reflect",
                            source="rob",
                            counterparty_id=rid,
                            meta={"fine_pct": eff_fine_pct},
                            now=now,
                        )
                    self._mark_broke_if_needed_locked(conn, gid, rid, new_r_bal + int(robber["bank"]), now)
                    target_unlocked = self._record_rob_defense_locked(conn, gid, tid, now)
                    return {
                        "success": False,
                        "shield_triggered": True,
                        "shield_broken": False,
                        "shield_kept": shield_kept,
                        "shield_remaining": rem_qty,
                        "amount": fine,
                        "robber_balance": new_r_bal,
                        "target_balance": new_t_bal,
                        "next_rob_ts": now + cd,
                        "target_unlocked_story": target_unlocked,
                        "target_unlocked_stories": [target_unlocked] if target_unlocked else [],
                    }
                shield_broken = True

            if success:
                stolen = max(1, (t_bal * int(steal_pct)) // 100)
                if t_bonuses["rob_loss_reduce_pct"] > 0:
                    stolen = max(1, int(round(stolen * (1.0 - t_bonuses["rob_loss_reduce_pct"] / 100.0))))
                stolen = min(stolen, t_bal)
                new_r_bal = r_bal + stolen
                new_t_bal = t_bal - stolen
                conn.execute(
                    "UPDATE wallets SET balance = ?, last_rob_ts = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (new_r_bal, now, now, gid, rid),
                )
                conn.execute(
                    "UPDATE wallets SET balance = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (new_t_bal, now, gid, tid),
                )
                self._insert_tx(
                    conn,
                    gid=gid,
                    uid=rid,
                    delta=stolen,
                    balance_after=new_r_bal,
                    tx_type="rob_win",
                    source="rob",
                    counterparty_id=tid,
                    meta={"steal_pct": steal_pct},
                    now=now,
                )
                self._insert_tx(
                    conn,
                    gid=gid,
                    uid=tid,
                    delta=-stolen,
                    balance_after=new_t_bal,
                    tx_type="rob_victim",
                    source="rob",
                    counterparty_id=rid,
                    meta={"steal_pct": steal_pct},
                    now=now,
                )
                self._mark_broke_if_needed_locked(conn, gid, tid, new_t_bal + int(target["bank"]), now)
                unlocked_list: list[dict[str, Any]] = []
                r_sprof = self._ensure_story_profile_row(conn, gid, rid, now)
                recently_dumped_pay = int(r_sprof["last_pay_out_ts"]) > 0 and (now - int(r_sprof["last_pay_out_ts"])) < 86400
                if t_nw >= 10 * max(100, r_nw) and not recently_dumped_pay:
                    u_david = self._unlock_or_upgrade_story_locked(
                        conn, gid, rid, "underworld_breaker", GRADE_LEGENDARY, now
                    )
                    if u_david:
                        unlocked_list.append(u_david)
                comeback = self._check_comeback_story_locked(
                    conn, gid, rid, new_r_bal + int(robber["bank"]), now
                )
                if comeback:
                    unlocked_list.append(comeback)
                return {
                    "success": True,
                    "shield_triggered": False,
                    "shield_broken": shield_broken,
                    "amount": stolen,
                    "robber_balance": new_r_bal,
                    "target_balance": new_t_bal,
                    "next_rob_ts": now + cd,
                    "unlocked_story": unlocked_list[0] if unlocked_list else None,
                    "unlocked_stories": unlocked_list,
                }
            else:
                fine_mult = (1.0 + t_bonuses["rob_reflect_bonus_pct"] / 100.0) * (
                    1.0 - r_bonuses["rob_fine_reduce_pct"] / 100.0
                )
                eff_fail_pct = min(90, max(1, int(round(int(fine_pct) * fine_mult))))
                fine = max(1, (r_bal * eff_fail_pct) // 100) if r_bal > 0 else 0
                fine = min(fine, r_bal)
                new_r_bal = r_bal - fine
                new_t_bal = t_bal + fine
                conn.execute(
                    "UPDATE wallets SET balance = ?, last_rob_ts = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (new_r_bal, now, now, gid, rid),
                )
                conn.execute(
                    "UPDATE wallets SET balance = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (new_t_bal, now, gid, tid),
                )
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
                        meta={"fine_pct": eff_fail_pct},
                        now=now,
                    )
                    self._insert_tx(
                        conn,
                        gid=gid,
                        uid=tid,
                        delta=fine,
                        balance_after=new_t_bal,
                        tx_type="rob_compensation",
                        source="rob",
                        counterparty_id=rid,
                        meta={"fine_pct": eff_fail_pct},
                        now=now,
                    )
                self._mark_broke_if_needed_locked(conn, gid, rid, new_r_bal + int(robber["bank"]), now)
                target_unlocked = self._record_rob_defense_locked(conn, gid, tid, now) if fine > 0 else None
                return {
                    "success": False,
                    "shield_triggered": False,
                    "shield_broken": shield_broken,
                    "amount": fine,
                    "robber_balance": new_r_bal,
                    "target_balance": new_t_bal,
                    "next_rob_ts": now + cd,
                    "target_unlocked_story": target_unlocked,
                    "target_unlocked_stories": [target_unlocked] if target_unlocked else [],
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
                existing_w = conn.execute(
                    "SELECT * FROM wallets WHERE guild_id = ? AND user_id = ?",
                    (gid, uid),
                ).fetchone()
                wallet_dict = self._row_to_wallet(existing_w, gid, uid)
                wallet_dict["insurance_refund"] = 0
                wallet_dict["insurance_label"] = None
                wallet_dict["bach_chien_bonus"] = False
                wallet_dict["story_bonus"] = 0
                wallet_dict["story_refund"] = 0
                wallet_dict["story_note"] = None
                wallet_dict["unlocked_story"] = None
                wallet_dict["unlocked_stories"] = []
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
            ins_refund, ins_label = (0, None)
            if not won and pay < wager:
                ins_refund, ins_label = self._apply_pve_insurance_locked(conn, gid, uid, wager, pay, game_type, now)
            bach_chien = self._track_pve_bach_chien_locked(conn, gid, uid, won=won, net_loss=(pay < wager), now=now)
            story_fx = self._apply_pve_story_effects_locked(
                conn,
                gid,
                uid,
                game_type,
                wager=wager,
                payout=pay,
                won=won,
                existing_refund=ins_refund,
                details=details,
                now=now,
            )
            updated = conn.execute(
                "SELECT * FROM wallets WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
            self._mark_broke_if_needed_locked(conn, gid, uid, int(updated["balance"]) + int(updated["bank"]), now)
            comeback = self._check_comeback_story_locked(
                conn, gid, uid, int(updated["balance"]) + int(updated["bank"]), now
            )
            unlocked_list = list(story_fx.get("unlocked_stories") or [])
            if comeback:
                unlocked_list.append(comeback)
            wallet_dict = self._row_to_wallet(updated, gid, uid)
            wallet_dict["insurance_refund"] = ins_refund
            wallet_dict["insurance_label"] = ins_label
            wallet_dict["bach_chien_bonus"] = bach_chien
            wallet_dict["story_bonus"] = story_fx["story_bonus"]
            wallet_dict["story_refund"] = story_fx["story_refund"]
            wallet_dict["story_note"] = story_fx["story_note"]
            wallet_dict["unlocked_story"] = unlocked_list[0] if unlocked_list else None
            wallet_dict["unlocked_stories"] = unlocked_list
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
            ins_refund, ins_label = (0, None)
            if not won and pay < amt:
                ins_refund, ins_label = self._apply_pve_insurance_locked(conn, gid, uid, amt, pay, game_type, now)
                new_bal += ins_refund
            bach_chien = self._track_pve_bach_chien_locked(conn, gid, uid, won=won, net_loss=(pay < amt), now=now)
            if bach_chien:
                new_bal += 500
            story_fx = self._apply_pve_story_effects_locked(
                conn,
                gid,
                uid,
                game_type,
                wager=amt,
                payout=pay,
                won=won,
                existing_refund=ins_refund,
                details=details,
                now=now,
            )
            new_bal += story_fx["story_bonus"] + story_fx["story_refund"]
            self._mark_broke_if_needed_locked(conn, gid, uid, new_bal + int(row["bank"]), now)
            comeback = self._check_comeback_story_locked(conn, gid, uid, new_bal + int(row["bank"]), now)
            unlocked_list = list(story_fx.get("unlocked_stories") or [])
            if comeback:
                unlocked_list.append(comeback)
            return {
                "match_id": match_id,
                "bet": amt,
                "payout": pay,
                "net": net,
                "balance": new_bal,
                "insurance_refund": ins_refund,
                "insurance_label": ins_label,
                "bach_chien_bonus": bach_chien,
                "story_bonus": story_fx["story_bonus"],
                "story_refund": story_fx["story_refund"],
                "story_note": story_fx["story_note"],
                "unlocked_story": unlocked_list[0] if unlocked_list else None,
                "unlocked_stories": unlocked_list,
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
        discount_pct: int = 0,
    ) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())

        with self._lock, self._connect(write=True) as conn:
            item = conn.execute(
                "SELECT * FROM shop_items WHERE guild_id = ? AND id = ? AND enabled = 1",
                (gid, int(item_id)),
            ).fetchone()
            if item is None:
                raise ShopError("Không tìm thấy vật phẩm này trong cửa hàng.")

            stock = int(item["stock"])
            if stock == 0:
                raise ShopError("Vật phẩm này đã hết hàng.")

            inv_row = conn.execute(
                "SELECT quantity FROM user_inventory WHERE guild_id = ? AND user_id = ? AND item_id = ?",
                (gid, uid, int(item_id)),
            ).fetchone()
            owned = int(inv_row["quantity"]) if inv_row else 0
            max_per = int(item["max_per_user"])
            if owned >= max_per:
                raise ShopError(f"Bạn đã sở hữu tối đa ({owned}/{max_per}) vật phẩm này.")

            raw_price = int(item["price"])
            eff_discount = 0 if item["effect_code"] == "mute_special_30m" else max(0, min(15, int(discount_pct or 0)))
            price = max(1, (raw_price * (100 - eff_discount)) // 100) if eff_discount > 0 else raw_price
            wallet = self._ensure_wallet_row(conn, gid, uid, now)
            bal = int(wallet["balance"])
            if bal < price:
                raise InsufficientFundsError(bal, price)

            new_bal = bal - price
            conn.execute(
                "UPDATE wallets SET balance = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (new_bal, now, gid, uid),
            )
            if stock > 0:
                conn.execute(
                    "UPDATE shop_items SET stock = stock - 1 WHERE id = ?",
                    (int(item_id),),
                )
            conn.execute(
                """
                INSERT INTO user_inventory (guild_id, user_id, item_id, quantity, acquired_at)
                VALUES (?, ?, ?, 1, ?)
                ON CONFLICT(guild_id, user_id, item_id)
                DO UPDATE SET quantity = quantity + 1, acquired_at = excluded.acquired_at
                """,
                (gid, uid, int(item_id), now),
            )
            self._insert_tx(
                conn,
                gid=gid,
                uid=uid,
                delta=-price,
                balance_after=new_bal,
                tx_type="shop_buy",
                source="shop",
                meta={"item_id": int(item_id), "item_name": item["name"], "discount_pct": eff_discount},
                now=now,
            )
            return {
                "item": {
                    "id": int(item["id"]),
                    "name": item["name"],
                    "description": item["description"],
                    "price": price,
                    "original_price": raw_price,
                    "item_type": item["item_type"],
                    "role_id": item["role_id"],
                    "effect_code": item["effect_code"],
                },
                "discount_applied": eff_discount,
                "balance_after": new_bal,
                "owned_after": owned + 1,
            }

    def refund_shop_purchase(self, guild_id: int | str, user_id: int | str, item_id: int, price: int) -> None:
        """Roll back a shop purchase if Discord role assignment fails."""
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self._lock, self._connect(write=True) as conn:
            wallet = self._ensure_wallet_row(conn, gid, uid, now)
            new_bal = int(wallet["balance"]) + int(price)
            conn.execute(
                "UPDATE wallets SET balance = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (new_bal, now, gid, uid),
            )
            conn.execute(
                "UPDATE shop_items SET stock = CASE WHEN stock >= 0 THEN stock + 1 ELSE stock END WHERE id = ?",
                (int(item_id),),
            )
            conn.execute(
                """
                UPDATE user_inventory SET quantity = MAX(0, quantity - 1)
                WHERE guild_id = ? AND user_id = ? AND item_id = ?
                """,
                (gid, uid, int(item_id)),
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
                meta={"item_id": int(item_id), "reason": "role_assign_failed"},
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
    ) -> dict[str, Any]:
        """Settle a single user's bet on the 24/7 Tài Xỉu table (updates casino stats & auto-applies PvE insurance)."""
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
            ins_refund, ins_label = (0, None)
            story_fx = {
                "story_bonus": 0,
                "story_refund": 0,
                "story_note": None,
                "unlocked_story": None,
                "unlocked_stories": [],
            }
            if is_pve:
                if not won and pay < amt:
                    ins_refund, ins_label = self._apply_pve_insurance_locked(conn, gid, uid, amt, pay, source, now)
                    new_bal += ins_refund
                story_fx = self._apply_pve_story_effects_locked(
                    conn,
                    gid,
                    uid,
                    source,
                    wager=amt,
                    payout=pay,
                    won=won,
                    existing_refund=ins_refund,
                    details={"round_no": int(round_no)},
                    now=now,
                )
                new_bal += story_fx["story_bonus"] + story_fx["story_refund"]
            unlocked_list = list(story_fx.get("unlocked_stories") or [])
            if is_pve:
                net_worth_after = new_bal + int(row["bank"])
                self._mark_broke_if_needed_locked(conn, gid, uid, net_worth_after, now)
                comeback = self._check_comeback_story_locked(conn, gid, uid, net_worth_after, now)
                if comeback:
                    unlocked_list.append(comeback)
            return {
                "balance": new_bal,
                "payout": pay,
                "insurance_refund": ins_refund,
                "insurance_label": ins_label,
                "story_bonus": story_fx["story_bonus"],
                "story_refund": story_fx["story_refund"],
                "story_note": story_fx["story_note"],
                "unlocked_story": unlocked_list[0] if unlocked_list else None,
                "unlocked_stories": unlocked_list,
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
            sp_bonuses = self._get_story_pet_bonuses_locked(conn, gid, uid, now)
            total_pct = int(mods.get("exp_pct", 0)) + max(0, int(extra_pct)) + int(sp_bonuses["exp_pct"])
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

            dao_unl = self._check_dao_heart_story_locked(
                conn, gid, uid, now, realm_idx=int(next_r["idx"])
            )

        self._invalidate_mod_cache(gid, uid)
        return {
            "realm": next_r,
            "fee": fee,
            "balance_after": new_bal,
            "destiny": d_def,
            "gained_slot": gained_slot,
            "bonus_cai_menh_phu": bonus_item,
            "unlocked_story": dao_unl,
            "unlocked_stories": [dao_unl] if dao_unl else [],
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
        self._invalidate_mod_cache(gid, uid)
        return {"code": d_def.code, "name": d_def.name, "rarity": d_def.rarity, "expires_at": exp_ts}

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
            self._mark_broke_if_needed_locked(conn, gid, did, 0, now, force=True)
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
        self._mark_broke_if_needed_locked(conn, gid, oid, 0, now, force=True)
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
        rng: random.Random | None = None,
        now_override: int | None = None,
    ) -> dict[str, Any]:
        r = rng or random
        gid, tid, oid = str(guild_id), str(thief_id), str(owner_id)
        if tid == oid:
            raise EconomyError("Không thể tự trộm CCCD của chính mình.")
        now = int(now_override) if now_override is not None else int(time.time())
        cd = max(60, int(cooldown_sec))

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
                (now, now, gid, tid),
            )

            # Wrong alias guess -> immediate fail, does NOT consume target's cccd_shield
            if not guessed_correctly:
                return {
                    "success": False,
                    "wrong_alias": True,
                    "blocked_by_shield": False,
                    "shield_broken": False,
                    "next_steal_ts": now + cd,
                }

            # Check target's Bảo Vệ CCCD shield (default 70% block, 30% pierced)
            thief_nw = int(thief_w["balance"]) + int(thief_w["bank"])
            o_bonuses = self._get_story_pet_bonuses_locked(conn, gid, oid, now)
            shield_broken = False
            shield_item = self._consume_inventory_by_effect_locked(conn, gid, oid, "cccd_shield")
            if shield_item is not None:
                if r.random() < float(shield_block_chance):
                    shield_kept = False
                    if o_bonuses["shield_keep_chance"] > 0 and r.random() < float(o_bonuses["shield_keep_chance"]):
                        self._restore_inventory_item_locked(conn, gid, oid, int(shield_item["item_id"]), now)
                        shield_kept = True
                    target_unlocked = self._record_rob_defense_locked(conn, gid, oid, now)
                    return {
                        "success": False,
                        "wrong_alias": False,
                        "blocked_by_shield": True,
                        "shield_kept": shield_kept,
                        "shield_broken": False,
                        "next_steal_ts": now + cd,
                        "target_unlocked_story": target_unlocked,
                        "target_unlocked_stories": [target_unlocked] if target_unlocked else [],
                    }
                shield_broken = True

            if r.random() >= float(success_chance):
                return {
                    "success": False,
                    "wrong_alias": False,
                    "blocked_by_shield": False,
                    "shield_broken": shield_broken,
                    "next_steal_ts": now + cd,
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
            unlocked_list: list[dict[str, Any]] = []
            t_sprof = self._ensure_story_profile_row(conn, gid, tid, now)
            recently_dumped_pay = int(t_sprof["last_pay_out_ts"]) > 0 and (now - int(t_sprof["last_pay_out_ts"])) < 86400
            if net_worth >= 10 * max(100, thief_nw) and not recently_dumped_pay:
                u_david = self._unlock_or_upgrade_story_locked(
                    conn, gid, tid, "underworld_breaker", GRADE_LEGENDARY, now
                )
                if u_david:
                    unlocked_list.append(u_david)
            comeback = self._check_comeback_story_locked(
                conn, gid, tid, pawn_res["borrower_balance"] + int(thief_w["bank"]), now
            )
            if comeback:
                unlocked_list.append(comeback)
            return {
                "success": True,
                "wrong_alias": False,
                "blocked_by_shield": False,
                "shield_broken": shield_broken,
                "next_steal_ts": now + cd,
                "unlocked_story": unlocked_list[0] if unlocked_list else None,
                "unlocked_stories": unlocked_list,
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
            unlocked = None
            if loan_kind == "house" or debt >= 1500:
                unlocked = self._unlock_or_upgrade_story_locked(
                    conn, gid, oid, "underworld_breaker", GRADE_HISTORICAL, now
                )
            conn.execute(
                "UPDATE user_story_profile SET broke_since_ts = 0, broke_pay_in = 0, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (now, gid, oid),
            )
            return {
                "paid": debt,
                "from_wallet": from_wallet,
                "from_bank": from_bank,
                "balance": new_bal,
                "bank": new_bank,
                "lender_id": lender_id,
                "loan_kind": loan_kind,
                "unlocked_story": unlocked,
                "unlocked_stories": [unlocked] if unlocked else [],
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
        extra_digestion_bonus: int = 0,
        rng: random.Random | None = None,
    ) -> dict[str, Any]:
        """Process secret potion drop (with pity), digestion roll, and characteristic drop after /work."""
        r = rng or random
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self._lock, self._connect(write=True) as conn:
            row = self._ensure_pathway_row(conn, gid, uid, now)
            sp_bonuses = self._get_story_pet_bonuses_locked(conn, gid, uid, now)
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
            if is_beyonder and seq is not None and seq > 0:
                if digestion < 100 and r.random() < float(digestion_chance):
                    d_lo = max(1, min(int(digestion_gain_min), int(digestion_gain_max)))
                    d_hi = max(d_lo, int(digestion_gain_max))
                    gain = r.randint(d_lo, d_hi) + int(sp_bonuses.get("digestion_gain_bonus", 0))
                    new_dig = min(100, digestion + gain)
                    digestion_added = new_dig - digestion
                    digestion = new_dig

                bonus_dig = max(0, int(extra_digestion_bonus))
                if sp_bonuses["pet_digestion_chance"] > 0 and r.random() < float(sp_bonuses["pet_digestion_chance"]):
                    pet_extra_dig = 2
                    bonus_dig += 2
                if bonus_dig > 0 and digestion < 100:
                    new_dig = min(100, digestion + bonus_dig)
                    digestion_added += new_dig - digestion
                    digestion = new_dig

                mat_pity += 1
                if mat_pity >= max(1, int(material_pity_max)) or r.random() < float(material_chance):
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
            updated = conn.execute(
                "SELECT * FROM user_pathways WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
        return {"pathway_id": pdef.id, "profile": self._format_pathway_row(updated)}

    def switch_pathway_with_item(
        self,
        guild_id: int | str,
        user_id: int | str,
        target_pathway_id: str,
    ) -> dict[str, Any]:
        """Consume 1 Thuốc Chuyển Đổi Con Đường + 1 stashed potion to switch Pathway while keeping current Sequence."""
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
            stash = self._parse_stash(row["stash_json"])
            if pdef.id not in stash:
                raise EconomyError("Trong kho của bạn chưa có Ma Dược của Con Đường này.")

            if self._consume_inventory_by_effect_locked(conn, gid, uid, "pathway_switch") is None:
                raise EconomyError(
                    "Bạn cần có **Thuốc Chuyển Đổi Con Đường** (mua trong `/shop` giá **5,000**) để đổi Con Đường!"
                )

            stash.remove(pdef.id)
            conn.execute(
                """
                UPDATE user_pathways
                SET pathway_id = ?, stash_json = ?, updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (pdef.id, json.dumps(stash, ensure_ascii=False), now, gid, uid),
            )
            updated = conn.execute(
                "SELECT * FROM user_pathways WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
        return {
            "old_pathway_id": cur_pid,
            "new_pathway_id": pdef.id,
            "sequence_num": int(updated["sequence_num"]),
            "profile": self._format_pathway_row(updated),
        }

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

            base_chance = compute_breakthrough_chance(next_seq, digestion)
            sp_bonuses = self._get_story_pet_bonuses_locked(conn, gid, uid, now)
            s_prof = self._ensure_story_profile_row(conn, gid, uid, now)
            was_lost_ctrl = int(s_prof["lost_control_last"]) == 1
            chance_pct = min(99.0, base_chance + float(sp_bonuses["advance_bonus_pct"])) if base_chance < 100.0 else 100.0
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
                    "UPDATE user_story_profile SET lost_control_last = 0, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (now, gid, uid),
                )
                unlocked = None
                if next_seq <= 4 and base_chance <= 35.0:
                    unlocked = self._unlock_or_upgrade_story_locked(
                        conn, gid, uid, "abyss_dancer", GRADE_MYTH, now
                    )
                elif base_chance <= 50.0:
                    unlocked = self._unlock_or_upgrade_story_locked(
                        conn, gid, uid, "abyss_dancer", GRADE_LEGENDARY, now
                    )
                elif digestion < 75 or was_lost_ctrl:
                    unlocked = self._unlock_or_upgrade_story_locked(
                        conn, gid, uid, "abyss_dancer", GRADE_HISTORICAL, now
                    )
                updated = conn.execute(
                    "SELECT * FROM user_pathways WHERE guild_id = ? AND user_id = ?",
                    (gid, uid),
                ).fetchone()
                return {
                    "success": True,
                    "lost_control": False,
                    "chance_pct": chance_pct,
                    "pathway_id": pid,
                    "old_seq": cur_seq,
                    "new_seq": next_seq,
                    "materials_spent": needed,
                    "effective_penalty": 0,
                    "unlocked_story": unlocked,
                    "unlocked_stories": [unlocked] if unlocked else [],
                    "profile": self._format_pathway_row(updated),
                }

            eff_penalty = max(0, max(0, int(lose_control_penalty)) - int(sp_bonuses["lose_ctrl_save"]))
            new_dig = max(0, digestion - eff_penalty)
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
                "UPDATE user_story_profile SET lost_control_last = 1, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (now, gid, uid),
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
                "effective_penalty": eff_penalty,
                "unlocked_story": None,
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

    # ------------------------------------------------------------------
    # ORV Story System (/story) & Companion Pet System (/pet)
    # ------------------------------------------------------------------
    @staticmethod
    def _today_vn_str(now_ts: int | float | None = None) -> str:
        ts = float(now_ts if now_ts is not None else time.time())
        return datetime.fromtimestamp(ts, tz=VN_TZ).strftime("%Y-%m-%d")

    @staticmethod
    def _parse_json_list(raw: str | None) -> list[str]:
        if not raw:
            return []
        try:
            data = json.loads(raw)
            if isinstance(data, list):
                return [str(x) for x in data]
        except Exception:
            pass
        return []

    def _ensure_story_profile_row(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        now: int,
    ) -> sqlite3.Row:
        today = self._today_vn_str(now)
        row = conn.execute(
            "SELECT * FROM user_story_profile WHERE guild_id = ? AND user_id = ?",
            (gid, uid),
        ).fetchone()
        if row is None:
            conn.execute(
                """
                INSERT INTO user_story_profile (guild_id, user_id, prob_date, prob_used, updated_at)
                VALUES (?, ?, ?, 0, ?)
                """,
                (gid, uid, today, now),
            )
        elif str(row["prob_date"] or "") != today:
            conn.execute(
                """
                UPDATE user_story_profile
                SET prob_date = ?, prob_used = 0, bj_daily_saves = 0, updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (today, now, gid, uid),
            )
        return conn.execute(
            "SELECT * FROM user_story_profile WHERE guild_id = ? AND user_id = ?",
            (gid, uid),
        ).fetchone()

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

    def _mark_broke_if_needed_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        net_worth: int,
        now: int,
        *,
        force: bool = False,
    ) -> None:
        if not config.is_feature_enabled("stories", True):
            return
        if not force and int(net_worth) >= 100:
            return
        prof = self._ensure_story_profile_row(conn, gid, uid, now)
        cur_ts = int(prof["broke_since_ts"])
        if cur_ts <= 0 or (now - cur_ts) > 86400 or force:
            conn.execute(
                "UPDATE user_story_profile SET broke_since_ts = ?, broke_pay_in = 0, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (now, now, gid, uid),
            )

    def _check_comeback_story_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        net_worth: int,
        now: int,
    ) -> dict[str, Any] | None:
        if not config.is_feature_enabled("stories", True) or int(net_worth) < 15000:
            return None
        row = conn.execute(
            "SELECT broke_since_ts, broke_pay_in FROM user_story_profile WHERE guild_id = ? AND user_id = ?",
            (gid, uid),
        ).fetchone()
        if row is None:
            return None
        broke_ts = int(row["broke_since_ts"])
        if broke_ts <= 0:
            return None
        if (now - broke_ts) > 86400:
            conn.execute(
                "UPDATE user_story_profile SET broke_since_ts = 0, broke_pay_in = 0, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (now, gid, uid),
            )
            return None
        pay_in = max(0, int(row["broke_pay_in"] or 0))
        if (int(net_worth) - pay_in) < 15000:
            return None
        conn.execute(
            "UPDATE user_story_profile SET broke_since_ts = 0, broke_pay_in = 0, updated_at = ? WHERE guild_id = ? AND user_id = ?",
            (now, gid, uid),
        )
        return self._unlock_or_upgrade_story_locked(conn, gid, uid, "underworld_breaker", GRADE_HISTORICAL, now)

    def _record_rob_defense_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        now: int,
    ) -> dict[str, Any] | None:
        if not config.is_feature_enabled("stories", True):
            return None
        prof = self._ensure_story_profile_row(conn, gid, uid, now)
        new_cnt = int(prof["rob_defenses_count"]) + 1
        conn.execute(
            "UPDATE user_story_profile SET rob_defenses_count = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
            (new_cnt, now, gid, uid),
        )
        if new_cnt >= 3:
            s_row = conn.execute(
                "SELECT grade FROM user_stories WHERE guild_id = ? AND user_id = ? AND story_id = 'underworld_breaker'",
                (gid, uid),
            ).fetchone()
            if s_row is not None and int(s_row["grade"]) >= GRADE_LEGENDARY:
                return self._unlock_or_upgrade_story_locked(conn, gid, uid, "underworld_breaker", GRADE_MYTH, now)
        return None

    def _migrate_legacy_user_stories_locked(self, conn: sqlite3.Connection, us_cols: set[str]) -> None:
        """Rebuild legacy PR #6 user_stories(tier NOT NULL) into clean v2 schema inside an atomic SQLite transaction."""
        now = int(time.time())
        legacy_map = {
            "sages_eye": "sage_eye",
            "absolute_strength": "supreme_skill",
            "lie_eater": "lie_eater",
            "industrial_revolution": "rebel_scenario",
            "mystic_punch": "dao_heart",
        }
        grade_expr = "COALESCE(grade, tier, 1)" if ("grade" in us_cols and "tier" in us_cols) else (
            "COALESCE(tier, 1)" if "tier" in us_cols else "COALESCE(grade, 1)"
        )
        started_tx = False
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
            started_tx = True
        try:
            rows = conn.execute(
                f"SELECT guild_id, user_id, story_id, {grade_expr} AS raw_grade, unlocked_at, updated_at FROM user_stories"
            ).fetchall()

            merged: dict[tuple[str, str, str], tuple[int, int, int]] = {}
            users_seen: set[tuple[str, str]] = set()
            for r in rows:
                gid = str(r["guild_id"])
                uid = str(r["user_id"])
                raw_sid = str(r["story_id"]).strip().lower()
                new_sid = legacy_map.get(raw_sid, raw_sid)
                sdef = get_story_def(new_sid)
                if sdef is None:
                    continue
                raw_g = int(r["raw_grade"] or 1)
                valid_grades = sorted(sdef.grades.keys())
                clamped_g = min(valid_grades, key=lambda g: abs(g - raw_g))
                unlocked_at = int(r["unlocked_at"] or now)
                updated_at = int(r["updated_at"] or now)
                key = (gid, uid, sdef.id)
                prev = merged.get(key)
                if prev is None or clamped_g > prev[0]:
                    merged[key] = (clamped_g, min(unlocked_at, prev[1]) if prev else unlocked_at, max(updated_at, prev[2]) if prev else updated_at)
                users_seen.add((gid, uid))

            conn.execute("DROP TABLE IF EXISTS user_stories_v2")
            conn.execute(
                """
                CREATE TABLE user_stories_v2 (
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    story_id TEXT NOT NULL,
                    grade INTEGER NOT NULL DEFAULT 1,
                    unlocked_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    PRIMARY KEY (guild_id, user_id, story_id)
                )
                """
            )
            for (gid, uid, sid), (grade, unlocked_at, updated_at) in merged.items():
                conn.execute(
                    """
                    INSERT INTO user_stories_v2 (guild_id, user_id, story_id, grade, unlocked_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (gid, uid, sid, grade, unlocked_at, updated_at),
                )
            conn.execute("DROP TABLE user_stories")
            conn.execute("ALTER TABLE user_stories_v2 RENAME TO user_stories")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_stories_guild_user ON user_stories (guild_id, user_id)")

            # Auto-provision user_story_profile and auto-equip up to 2 highest-grade migrated stories
            for gid, uid in users_seen:
                prof = self._ensure_story_profile_row(conn, gid, uid, now)
                if prof["slot_1"] or prof["slot_2"]:
                    continue
                owned = conn.execute(
                    """
                    SELECT story_id, grade
                    FROM user_stories
                    WHERE guild_id = ? AND user_id = ?
                    ORDER BY grade DESC, unlocked_at ASC
                    """,
                    (gid, uid),
                ).fetchall()
                s1 = str(owned[0]["story_id"]) if len(owned) >= 1 else None
                s2 = str(owned[1]["story_id"]) if len(owned) >= 2 else None
                sg = prof["slot_giant"]
                is_const, _, _ = self._is_constellation_locked(conn, gid, uid)
                if is_const and not sg:
                    for o in owned:
                        if int(o["grade"]) == GRADE_GIANT and str(o["story_id"]) not in (s1, s2):
                            sg = str(o["story_id"])
                            break
                conn.execute(
                    """
                    UPDATE user_story_profile
                    SET slot_1 = ?, slot_2 = ?, slot_giant = ?, updated_at = ?
                    WHERE guild_id = ? AND user_id = ?
                    """,
                    (s1, s2, sg, now, gid, uid),
                )
            if started_tx:
                conn.execute("COMMIT")
        except Exception:
            if started_tx and conn.in_transaction:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
            raise

    def _check_dao_heart_story_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        now: int,
        *,
        daily_streak: int | None = None,
        realm_idx: int | None = None,
    ) -> dict[str, Any] | None:
        if not config.is_feature_enabled("stories", True):
            return None
        story_cfg = config.get_setting("STORY_CONFIG", {}) or {}
        g1 = _cfg_int(story_cfg, "dao_heart_streak_g1", 7)
        g2 = _cfg_int(story_cfg, "dao_heart_streak_g2", 14)
        g3 = _cfg_int(story_cfg, "dao_heart_streak_g3", 30)
        g4 = _cfg_int(story_cfg, "dao_heart_streak_g4", 60)

        if daily_streak is None:
            w = conn.execute(
                "SELECT daily_streak FROM wallets WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
            daily_streak = int(w["daily_streak"]) if w is not None else 0
        if realm_idx is None:
            c = conn.execute(
                "SELECT realm_idx FROM user_cultivation WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
            realm_idx = int(c["realm_idx"]) if c is not None else 0

        target_grade = 0
        if daily_streak >= g4 and realm_idx >= 7:
            target_grade = GRADE_GIANT
        elif daily_streak >= g3 or realm_idx >= 6:
            target_grade = GRADE_MYTH
        elif daily_streak >= g2 or realm_idx >= 4:
            target_grade = GRADE_LEGENDARY
        elif daily_streak >= g1 or realm_idx >= 2:
            target_grade = GRADE_HISTORICAL

        if target_grade <= 0:
            return None
        return self._unlock_or_upgrade_story_locked(conn, gid, uid, "dao_heart", target_grade, now)

    def _is_constellation_locked(self, conn: sqlite3.Connection, gid: str, uid: str) -> tuple[bool, int, int]:
        story_cfg = config.get_setting("STORY_CONFIG", {}) or {}
        req = max(1, _cfg_int(story_cfg, "constellation_req_count", 5))
        cnt = int(
            conn.execute(
                "SELECT COUNT(*) FROM user_stories WHERE guild_id = ? AND user_id = ? AND grade >= ?",
                (gid, uid, GRADE_LEGENDARY),
            ).fetchone()[0]
        )
        return cnt >= req, cnt, req

    def _unlock_or_upgrade_story_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        story_id: str,
        grade: int,
        now: int,
    ) -> dict[str, Any] | None:
        if not config.is_feature_enabled("stories", True):
            return None
        sdef = get_story_def(story_id)
        if sdef is None or int(grade) not in sdef.grades:
            return None
        target_grade = int(grade)
        prof = self._ensure_story_profile_row(conn, gid, uid, now)
        existing = conn.execute(
            "SELECT grade FROM user_stories WHERE guild_id = ? AND user_id = ? AND story_id = ?",
            (gid, uid, sdef.id),
        ).fetchone()
        if existing is not None and int(existing["grade"]) >= target_grade:
            return None

        if existing is None:
            conn.execute(
                """
                INSERT INTO user_stories (guild_id, user_id, story_id, grade, unlocked_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (gid, uid, sdef.id, target_grade, now, now),
            )
        else:
            conn.execute(
                """
                UPDATE user_stories
                SET grade = ?, updated_at = ?
                WHERE guild_id = ? AND user_id = ? AND story_id = ?
                """,
                (target_grade, now, gid, uid, sdef.id),
            )

        # Auto-equip into an empty slot so newly unlocked stories work immediately
        s1, s2, sg = prof["slot_1"], prof["slot_2"], prof["slot_giant"]
        if sdef.id not in (s1, s2, sg):
            is_const, _, _ = self._is_constellation_locked(conn, gid, uid)
            if target_grade == GRADE_GIANT and is_const and not sg:
                conn.execute(
                    "UPDATE user_story_profile SET slot_giant = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (sdef.id, now, gid, uid),
                )
            elif not s1:
                conn.execute(
                    "UPDATE user_story_profile SET slot_1 = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (sdef.id, now, gid, uid),
                )
            elif not s2:
                conn.execute(
                    "UPDATE user_story_profile SET slot_2 = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (sdef.id, now, gid, uid),
                )

        g_meta = STORY_GRADE_META[target_grade]
        g_info = sdef.grades[target_grade]
        story_cfg = config.get_setting("STORY_CONFIG", {}) or {}
        return {
            "story_id": sdef.id,
            "story_name": sdef.name,
            "old_grade": int(existing["grade"]) if existing is not None else 0,
            "grade": target_grade,
            "grade_tag": g_meta["tag"],
            "grade_name": g_meta["name"],
            "grade_title": g_info["title"],
            "effect_desc": format_story_grade_effect(sdef.id, target_grade, story_cfg),
            "lore_quote": sdef.lore_quote,
            "is_upgrade": existing is not None,
        }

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
        lv = old_lv
        exp = int(pet_row["exp"]) + int(exp_gain)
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

    def _get_story_pet_bonuses_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        now: int,
    ) -> dict[str, Any]:
        story_cfg = config.get_setting("STORY_CONFIG", {}) or {}
        pet_cfg = config.get_setting("PET_CONFIG", {}) or {}
        prob_limit = max(10, _cfg_int(story_cfg, "daily_probability_limit", 100))
        const_req = max(1, _cfg_int(story_cfg, "constellation_req_count", 5))
        s_scale = max(0.5, min(2.0, _cfg_int(story_cfg, "effect_scale_pct", 100) / 100.0))
        p_scale = max(50, min(200, _cfg_int(pet_cfg, "effect_scale_pct", 100)))
        out: dict[str, Any] = {
            "work_mult": 1.0,
            "pet_work_pct": 0,
            "pet_daily_pct": 0,
            "story_daily_pct": 0,
            "work_cd_pct": 0,
            "bank_cap_pct": 0,
            "rob_loss_reduce_pct": 0,
            "rob_fine_reduce_pct": 0,
            "shield_keep_chance": 0.0,
            "rob_reflect_bonus_pct": 0,
            "exp_pct": 0,
            "pet_digestion_chance": 0.0,
            "digestion_gain_bonus": 0,
            "rebel_proc_chance": 0.0,
            "rebel_digestion": 0,
            "advance_bonus_pct": 0,
            "lose_ctrl_save": 0,
            "pet_boost_pct": 0,
            "equipped_pet": None,
            "equipped_stories": [],
            "constellation_title": None,
            "is_constellation": False,
            "legendary_plus_count": 0,
            "constellation_req": const_req,
            "prob_used": 0,
            "prob_limit": prob_limit,
            "prob_remaining": prob_limit,
        }

        if config.is_feature_enabled("stories", True):
            s_prof = conn.execute(
                "SELECT * FROM user_story_profile WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
            is_const, leg_cnt, req_cnt = self._is_constellation_locked(conn, gid, uid)
            out["is_constellation"] = is_const
            out["legendary_plus_count"] = leg_cnt
            out["constellation_req"] = req_cnt
            if s_prof is not None:
                today = self._today_vn_str(now)
                p_used = int(s_prof["prob_used"]) if str(s_prof["prob_date"] or "") == today else 0
                out["prob_used"] = p_used
                out["prob_remaining"] = max(0, prob_limit - p_used)
                if is_const and s_prof["constellation_title"]:
                    out["constellation_title"] = str(s_prof["constellation_title"])

                raw_slots = [("slot_1", s_prof["slot_1"]), ("slot_2", s_prof["slot_2"])]
                if is_const and s_prof["slot_giant"]:
                    raw_slots.append(("slot_giant", s_prof["slot_giant"]))

                seen_sids: set[str] = set()
                for slot_key, sid in raw_slots:
                    if not sid or sid in seen_sids:
                        continue
                    sdef = get_story_def(sid)
                    if sdef is None:
                        continue
                    u_row = conn.execute(
                        "SELECT grade FROM user_stories WHERE guild_id = ? AND user_id = ? AND story_id = ?",
                        (gid, uid, sdef.id),
                    ).fetchone()
                    if u_row is None:
                        continue
                    grade = int(u_row["grade"])
                    if slot_key == "slot_giant" and grade != GRADE_GIANT:
                        continue
                    g_data = sdef.grades.get(grade)
                    if not g_data:
                        continue
                    seen_sids.add(sdef.id)
                    out["equipped_stories"].append(
                        {
                            "slot": slot_key,
                            "story_id": sdef.id,
                            "name": sdef.name,
                            "grade": grade,
                            "grade_tag": STORY_GRADE_META[grade]["tag"],
                            "title": g_data["title"],
                            "effect_desc": format_story_grade_effect(sdef.id, grade, story_cfg),
                        }
                    )
                    if "work_mult" in g_data:
                        raw_bonus = float(g_data["work_mult"]) - 1.0
                        out["work_mult"] = round(out["work_mult"] * (1.0 + raw_bonus * s_scale), 4)
                    out["rebel_proc_chance"] = max(
                        out["rebel_proc_chance"],
                        min(0.60, float(g_data.get("rebel_proc_chance", 0.0)) * s_scale),
                    )
                    out["rebel_digestion"] = max(out["rebel_digestion"], int(round(int(g_data.get("rebel_digestion", 0)) * s_scale)))
                    out["work_cd_pct"] += int(round(int(g_data.get("work_cd_pct", 0)) * s_scale))
                    out["lose_ctrl_save"] += int(round(int(g_data.get("lose_ctrl_save", 0)) * s_scale))
                    out["digestion_gain_bonus"] += int(round(int(g_data.get("digestion_gain_bonus", 0)) * s_scale))
                    out["advance_bonus_pct"] += int(round(int(g_data.get("advance_bonus_pct", 0)) * s_scale))
                    out["bank_cap_pct"] += int(round(int(g_data.get("bank_cap_pct", 0)) * s_scale))
                    out["rob_fine_reduce_pct"] = min(60, out["rob_fine_reduce_pct"] + int(round(int(g_data.get("rob_fine_reduce_pct", 0)) * s_scale)))
                    out["shield_keep_chance"] = min(0.75, out["shield_keep_chance"] + float(g_data.get("shield_keep_chance", 0.0)) * s_scale)
                    out["rob_reflect_bonus_pct"] += int(round(int(g_data.get("rob_reflect_bonus_pct", 0)) * s_scale))
                    out["story_daily_pct"] += int(round(int(g_data.get("daily_reward_pct", 0)) * s_scale))
                    out["exp_pct"] += int(round(int(g_data.get("cult_exp_pct", 0)) * s_scale))
                    out["pet_boost_pct"] += int(round(int(g_data.get("pet_boost_pct", 0)) * s_scale))

        if config.is_feature_enabled("pets", True):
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
                        story_boost_pct=out["pet_boost_pct"],
                        effect_scale_pct=p_scale,
                    )
                    out["pet_work_pct"] = fx["work_pct"]
                    out["pet_daily_pct"] = fx["daily_pct"]
                    out["shield_keep_chance"] = round(min(0.75, out["shield_keep_chance"] + float(fx["shield_keep_chance"])), 3)
                    out["bank_cap_pct"] += fx["bank_cap_pct"]
                    out["rob_loss_reduce_pct"] = min(35, out["rob_loss_reduce_pct"] + fx["rob_loss_reduce_pct"])
                    out["exp_pct"] += fx["exp_pct"]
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

    def get_story_pet_bonuses(self, guild_id: int | str, user_id: int | str) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self._lock, self._connect(write=False) as conn:
            return self._get_story_pet_bonuses_locked(conn, gid, uid, now)

    def _apply_pve_story_effects_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        game_type: str,
        *,
        wager: int,
        payout: int,
        won: bool,
        existing_refund: int = 0,
        details: dict[str, Any] | None = None,
        now: int,
        rng: random.Random | None = None,
    ) -> dict[str, Any]:
        empty = {
            "story_bonus": 0,
            "story_refund": 0,
            "story_note": None,
            "unlocked_story": None,
            "unlocked_stories": [],
        }
        if not config.is_feature_enabled("stories", True) or int(wager) <= 0:
            return empty
        r = rng or random
        story_cfg = config.get_setting("STORY_CONFIG", {}) or {}
        min_bet = max(1, _cfg_int(story_cfg, "min_casino_bet", 500))
        prob_limit = max(10, _cfg_int(story_cfg, "daily_probability_limit", 100))
        win_window_size = max(20, _cfg_int(story_cfg, "lie_eater_window_games", 100))
        min_mult = max(1.1, _cfg_float(story_cfg, "lie_eater_min_mult", 1.9))
        sage_prob_cost = max(1, _cfg_int(story_cfg, "sage_eye_prob_cost", 10))
        lie_prob_cost = max(1, _cfg_int(story_cfg, "lie_eater_prob_cost", 20))
        sup_prob_cost = max(1, _cfg_int(story_cfg, "supreme_skill_prob_cost", 20))
        s_scale = max(0.5, min(2.0, _cfg_int(story_cfg, "effect_scale_pct", 100) / 100.0))

        s_row = self._ensure_story_profile_row(conn, gid, uid, now)
        det = details or {}
        unlocked_list: list[dict[str, Any]] = []
        is_push = bool(det.get("is_push")) or (
            (not won) and int(payout) == int(wager) and not bool(det.get("surrendered"))
        )

        if int(wager) >= min_bet:
            if game_type == "mines" and won:
                bombs = int(det.get("bombs", 0) or 0)
                revealed = int(det.get("revealed", 0) or 0)
                k_eff = min(bombs, 16 - bombs)
                if k_eff >= 2 and revealed >= (16 - bombs):
                    m_grade = (
                        GRADE_GIANT
                        if k_eff >= 8
                        else (GRADE_MYTH if k_eff >= 6 else (GRADE_LEGENDARY if k_eff >= 4 else GRADE_HISTORICAL))
                    )
                    u_sage = self._unlock_or_upgrade_story_locked(conn, gid, uid, "sage_eye", m_grade, now)
                    if u_sage:
                        unlocked_list.append(u_sage)

            if game_type == "blackjack" and not is_push:
                is_player_nat_bj = bool(det.get("player_natural_bj")) or (
                    bool(det.get("natural_bj")) and won
                )
                if won and is_player_nat_bj:
                    new_streak = int(s_row["bj_nat_streak"]) + 1
                else:
                    new_streak = 0
                conn.execute(
                    "UPDATE user_story_profile SET bj_nat_streak = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (new_streak, now, gid, uid),
                )
                u_sup = None
                if new_streak >= 3:
                    u_sup = self._unlock_or_upgrade_story_locked(conn, gid, uid, "supreme_skill", GRADE_MYTH, now)
                elif new_streak >= 2:
                    u_sup = self._unlock_or_upgrade_story_locked(conn, gid, uid, "supreme_skill", GRADE_LEGENDARY, now)
                if u_sup:
                    unlocked_list.append(u_sup)

            qual_win = bool(won and int(payout) >= int(round(int(wager) * min_mult)))
            # Surrender forfeits 50% of wager and counts as a qualifying loss to prevent WR inflation
            qual_loss = bool((not won) and (not is_push) and int(payout) < int(wager))
            if qual_win or qual_loss:
                try:
                    raw_win_list = json.loads(s_row["casino_qual_window_json"] or "[]")
                    window = [1 if int(x) else 0 for x in raw_win_list] if isinstance(raw_win_list, list) else []
                except Exception:
                    window = []
                window.append(1 if qual_win else 0)
                if len(window) > win_window_size:
                    window = window[-win_window_size:]
                q_wins = sum(window)
                q_tot = len(window)
                conn.execute(
                    """
                    UPDATE user_story_profile
                    SET casino_qual_wins = ?, casino_qual_total = ?, casino_qual_window_json = ?, updated_at = ?
                    WHERE guild_id = ? AND user_id = ?
                    """,
                    (q_wins, q_tot, json.dumps(window), now, gid, uid),
                )
                if q_tot >= win_window_size:
                    wr = (q_wins * 100.0) / q_tot
                    u_lie = None
                    if wr >= 58.0:
                        u_lie = self._unlock_or_upgrade_story_locked(conn, gid, uid, "lie_eater", GRADE_MYTH, now)
                    elif wr >= 54.0:
                        u_lie = self._unlock_or_upgrade_story_locked(conn, gid, uid, "lie_eater", GRADE_LEGENDARY, now)
                    elif wr >= 51.0:
                        u_lie = self._unlock_or_upgrade_story_locked(conn, gid, uid, "lie_eater", GRADE_HISTORICAL, now)
                    if u_lie:
                        unlocked_list.append(u_lie)

        s_row = self._ensure_story_profile_row(conn, gid, uid, now)
        bonuses = self._get_story_pet_bonuses_locked(conn, gid, uid, now)
        eq_map = {e["story_id"]: int(e["grade"]) for e in bonuses["equipped_stories"]}
        prob_used = int(s_row["prob_used"])
        bj_saves = int(s_row["bj_daily_saves"])
        story_bonus = 0
        story_refund = 0
        notes: list[str] = []

        if won and int(payout) > int(wager):
            if game_type == "blackjack" and (det.get("player_natural_bj") or det.get("natural_bj")) and eq_map.get("supreme_skill") == GRADE_MYTH:
                sup_g3 = STORY_DEFS["supreme_skill"].grades[GRADE_MYTH]
                nat_extra = max(1, int(round(int(wager) * float(sup_g3.get("nat_bj_bonus", 0.10)) * s_scale)))
                story_bonus += nat_extra
                notes.append(f"[Thực Lực Tối Thượng] thưởng thêm **+{fmt_coins(nat_extra)}** Natural BJ")

            if "sage_eye" in eq_map:
                g_cfg = STORY_DEFS["sage_eye"].grades[eq_map["sage_eye"]]
                cost = sage_prob_cost
                if prob_used + cost <= prob_limit:
                    net_profit = max(0, int(payout) - int(wager))
                    eff_pct = int(round(int(g_cfg["win_profit_pct"]) * s_scale))
                    eff_cap = max(1, int(round(int(g_cfg["win_cap"]) * s_scale)))
                    bonus = min(eff_cap, max(1, (net_profit * eff_pct) // 100))
                    if bonus > 0:
                        prob_used += cost
                        story_bonus += bonus
                        notes.append(
                            f"[Con Ngươi Của Hiền Giả] cộng **+{fmt_coins(bonus)}** *(Xác Suất `{prob_used}/{prob_limit}`)*"
                        )
        elif (not won) and (not is_push) and int(payout) < int(wager) and not det.get("surrendered"):
            rem_loss = max(0, (int(wager) - int(payout)) - max(0, int(existing_refund)))
            if game_type == "blackjack" and "supreme_skill" in eq_map and rem_loss > 0:
                g_cfg = STORY_DEFS["supreme_skill"].grades[eq_map["supreme_skill"]]
                cost = sup_prob_cost
                max_saves = int(g_cfg["daily_bj_saves"])
                if bj_saves < max_saves and prob_used + cost <= prob_limit:
                    eff_pct = min(100, int(round(int(g_cfg["bj_refund_pct"]) * s_scale)))
                    eff_cap = max(1, int(round(int(g_cfg["bj_refund_cap"]) * s_scale)))
                    ref = min(rem_loss, eff_cap, max(1, (rem_loss * eff_pct) // 100))
                    if ref > 0:
                        bj_saves += 1
                        prob_used += cost
                        story_refund += ref
                        rem_loss -= ref
                        notes.append(
                            f"[Thực Lực Tối Thượng] hoàn **+{fmt_coins(ref)}** *(`{bj_saves}/{max_saves}` lượt ngày • Xác Suất `{prob_used}/{prob_limit}`)*"
                        )

            if story_refund == 0 and "lie_eater" in eq_map and rem_loss > 0:
                g_cfg = STORY_DEFS["lie_eater"].grades[eq_map["lie_eater"]]
                cost = lie_prob_cost
                if prob_used + cost <= prob_limit and r.random() < float(g_cfg["proc_chance"]):
                    eff_pct = min(100, int(round(int(g_cfg["refund_pct"]) * s_scale)))
                    eff_cap = max(1, int(round(int(g_cfg["refund_cap"]) * s_scale)))
                    ref = min(rem_loss, eff_cap, max(1, (rem_loss * eff_pct) // 100))
                    if ref > 0:
                        prob_used += cost
                        story_refund += ref
                        notes.append(
                            f"[Kẻ Nuốt Lời Nói Dối] bóp méo thất bại, hoàn **+{fmt_coins(ref)}** *(Xác Suất `{prob_used}/{prob_limit}`)*"
                        )

        total_credit = story_bonus + story_refund
        if total_credit > 0:
            w_row = self._ensure_wallet_row(conn, gid, uid, now)
            new_bal = int(w_row["balance"]) + total_credit
            conn.execute(
                """
                UPDATE wallets
                SET balance = ?, total_won = total_won + ?, total_earned_games = total_earned_games + ?, updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (new_bal, total_credit, story_bonus, now, gid, uid),
            )
            self._insert_tx(
                conn,
                gid=gid,
                uid=uid,
                delta=total_credit,
                balance_after=new_bal,
                tx_type="story_casino_bonus" if story_bonus > 0 else "story_casino_refund",
                source=game_type,
                meta={"story_bonus": story_bonus, "story_refund": story_refund, "prob_used": prob_used},
                now=now,
            )
            conn.execute(
                """
                UPDATE user_story_profile
                SET prob_used = ?, bj_daily_saves = ?, updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (prob_used, bj_saves, now, gid, uid),
            )

        return {
            "story_bonus": story_bonus,
            "story_refund": story_refund,
            "story_note": " • ".join(notes) if notes else None,
            "unlocked_story": unlocked_list[0] if unlocked_list else None,
            "unlocked_stories": unlocked_list,
        }

    def get_story_profile(self, guild_id: int | str, user_id: int | str) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        story_cfg = config.get_setting("STORY_CONFIG", {}) or {}
        window_limit = max(20, _cfg_int(story_cfg, "lie_eater_window_games", 100))
        with self._lock, self._connect(write=False) as conn:
            prof = conn.execute(
                "SELECT * FROM user_story_profile WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
            rows = conn.execute(
                "SELECT story_id, grade, unlocked_at, updated_at FROM user_stories WHERE guild_id = ? AND user_id = ? ORDER BY grade DESC, unlocked_at ASC",
                (gid, uid),
            ).fetchall()
            bonuses = self._get_story_pet_bonuses_locked(conn, gid, uid, now)

        owned_map: dict[str, dict[str, Any]] = {}
        for r in rows:
            sid = str(r["story_id"])
            sdef = get_story_def(sid)
            if sdef is None:
                continue
            grade = int(r["grade"])
            g_data = sdef.grades.get(grade) or sdef.grades[min(sdef.grades.keys())]
            owned_map[sid] = {
                "story_id": sid,
                "name": sdef.name,
                "category": sdef.category,
                "grade": grade,
                "grade_tag": STORY_GRADE_META[grade]["tag"],
                "grade_name": STORY_GRADE_META[grade]["name"],
                "title": g_data["title"],
                "effect_desc": format_story_grade_effect(sid, grade, story_cfg),
                "lore_quote": sdef.lore_quote,
                "max_grade": sdef.max_grade,
                "unlocked_at": int(r["unlocked_at"]),
            }

        today = self._today_vn_str(now)
        rebel_jobs = (
            [x for x in self._parse_json_list(prof["rebel_jobs_json"]) if get_job_def(x) is not None]
            if prof is not None
            else []
        )
        q_tot = int(prof["casino_qual_total"]) if prof is not None else 0
        q_wins = int(prof["casino_qual_wins"]) if prof is not None else 0
        bj_daily_saves = (
            int(prof["bj_daily_saves"]) if (prof is not None and str(prof["prob_date"] or "") == today) else 0
        )
        return {
            "constellation_title": bonuses["constellation_title"],
            "is_constellation": bonuses["is_constellation"],
            "legendary_plus_count": bonuses["legendary_plus_count"],
            "constellation_req": bonuses["constellation_req"],
            "slot_1": prof["slot_1"] if prof is not None else None,
            "slot_2": prof["slot_2"] if prof is not None else None,
            "slot_giant": prof["slot_giant"] if prof is not None else None,
            "prob_used": bonuses["prob_used"],
            "prob_limit": bonuses["prob_limit"],
            "prob_remaining": bonuses["prob_remaining"],
            "bj_nat_streak": int(prof["bj_nat_streak"]) if prof is not None else 0,
            "bj_daily_saves": bj_daily_saves,
            "casino_qual_wins": q_wins,
            "casino_qual_total": q_tot,
            "casino_qual_window_limit": window_limit,
            "casino_qual_wr": round((q_wins * 100.0) / q_tot, 1) if q_tot > 0 else 0.0,
            "rebel_jobs": rebel_jobs,
            "refused_bribe": bool(prof["refused_bribe"]) if prof is not None else False,
            "bribe_claimed": bool(prof["bribe_claimed"]) if prof is not None else False,
            "rob_defenses_count": int(prof["rob_defenses_count"]) if prof is not None else 0,
            "owned_stories": [owned_map[sid] for sid in STORY_ORDER if sid in owned_map],
            "owned_map": owned_map,
            "equipped_stories": bonuses["equipped_stories"],
        }

    def equip_story(
        self,
        guild_id: int | str,
        user_id: int | str,
        slot_key: str,
        story_id: str | None,
    ) -> dict[str, Any]:
        if slot_key not in ("slot_1", "slot_2", "slot_giant"):
            raise EconomyError("Ô khắc ấn không hợp lệ (`slot_1`, `slot_2`, `slot_giant`).")
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        clean_sid = str(story_id).strip().lower() if story_id and str(story_id).strip().lower() not in ("none", "clear", "empty") else None

        with self._lock, self._connect(write=True) as conn:
            prof = self._ensure_story_profile_row(conn, gid, uid, now)
            is_const, leg_cnt, req_cnt = self._is_constellation_locked(conn, gid, uid)
            if slot_key == "slot_giant" and not is_const:
                raise EconomyError(
                    f"Ô **Câu Chuyện Khổng Lồ** chỉ mở khi bạn tốt nghiệp **Chòm Sao** "
                    f"(cần sở hữu **{req_cnt}** Câu Chuyện bậc Huyền Thoại trở lên — hiện có **{leg_cnt}/{req_cnt}**)."
                )

            if clean_sid is not None:
                sdef = get_story_def(clean_sid)
                if sdef is None:
                    raise EconomyError(f"Không tìm thấy Câu Chuyện `{clean_sid}`.")
                u_row = conn.execute(
                    "SELECT grade FROM user_stories WHERE guild_id = ? AND user_id = ? AND story_id = ?",
                    (gid, uid, sdef.id),
                ).fetchone()
                if u_row is None:
                    raise EconomyError(f"Bạn chưa khai sinh Câu Chuyện **{sdef.name}**.")
                if slot_key == "slot_giant" and int(u_row["grade"]) != GRADE_GIANT:
                    raise EconomyError(
                        f"Ô **Khổng Lồ** chỉ chứa được Câu Chuyện đạt bậc **[Khổng Lồ]** (hiện **{sdef.name}** đang ở {STORY_GRADE_META[int(u_row['grade'])]['tag']})."
                    )
                for other_col in ("slot_1", "slot_2", "slot_giant"):
                    if other_col != slot_key and prof[other_col] == sdef.id:
                        conn.execute(
                            f"UPDATE user_story_profile SET {other_col} = NULL WHERE guild_id = ? AND user_id = ?",
                            (gid, uid),
                        )

            conn.execute(
                f"UPDATE user_story_profile SET {slot_key} = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (clean_sid, now, gid, uid),
            )
        return self.get_story_profile(gid, uid)

    def set_constellation_title(
        self,
        guild_id: int | str,
        user_id: int | str,
        raw_title: str,
    ) -> dict[str, Any]:
        cleaned = " ".join(str(raw_title or "").strip().split())
        if len(cleaned) < 3 or len(cleaned) > 42:
            raise EconomyError("Chân Danh Chòm Sao phải dài từ **3 đến 42 ký tự**.")
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self._lock, self._connect(write=True) as conn:
            self._ensure_story_profile_row(conn, gid, uid, now)
            is_const, leg_cnt, req_cnt = self._is_constellation_locked(conn, gid, uid)
            if not is_const:
                raise EconomyError(
                    f"Bạn chưa tốt nghiệp thành **Chòm Sao** (cần **{req_cnt}** Câu Chuyện bậc Huyền Thoại trở lên — hiện có **{leg_cnt}/{req_cnt}**)."
                )
            conn.execute(
                "UPDATE user_story_profile SET constellation_title = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (cleaned, now, gid, uid),
            )
        return self.get_story_profile(gid, uid)

    def resolve_work_sub_scenario(
        self,
        guild_id: int | str,
        user_id: int | str,
        job_id: str | None,
        *,
        rebelled: bool,
        base_wage: int,
        is_special_bribe: bool = False,
        rng: random.Random | None = None,
    ) -> dict[str, Any]:
        """Resolve a 15-second ORV Sub-Scenario choice triggered during /work."""
        r = rng or random
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        wage = max(20, int(base_wage))
        eff_job = str(job_id) if (job_id and get_job_def(job_id) is not None) else "dunggay"

        with self._lock, self._connect(write=True) as conn:
            prof = self._ensure_story_profile_row(conn, gid, uid, now)
            w_row = self._ensure_wallet_row(conn, gid, uid, now)
            bal = int(w_row["balance"])
            rebel_jobs = [x for x in self._parse_json_list(prof["rebel_jobs_json"]) if get_job_def(x) is not None]
            unlocked: dict[str, Any] | None = None

            if is_special_bribe:
                if int(prof["bribe_claimed"]) == 1 or int(prof["refused_bribe"]) == 1:
                    raise EconomyError("Bạn đã đưa ra quyết định với Phong Bì Đặc Biệt rồi, không thể nhận thêm lần nữa.")
                story_cfg = config.get_setting("STORY_CONFIG", {}) or {}
                bribe_amt = max(0, _cfg_int(story_cfg, "bribe_reward_sc", int(SPECIAL_BRIBE_SCENARIO["bribe_amount"])))
                if not rebelled:
                    conn.execute(
                        "UPDATE user_story_profile SET bribe_claimed = 1, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                        (now, gid, uid),
                    )
                    new_bal = bal + bribe_amt
                    if bribe_amt > 0:
                        conn.execute(
                            "UPDATE wallets SET balance = ?, total_earned_activity = total_earned_activity + ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                            (new_bal, bribe_amt, now, gid, uid),
                        )
                        self._insert_tx(
                            conn,
                            gid=gid,
                            uid=uid,
                            delta=bribe_amt,
                            balance_after=new_bal,
                            tx_type="story_bribe_accept",
                            source="work_scenario",
                            meta={"special_bribe": True},
                            now=now,
                        )
                    garnish = self._apply_cccd_garnish_locked(conn, gid, uid, bribe_amt, new_bal, now)
                    comeback = self._check_comeback_story_locked(
                        conn, gid, uid, garnish["balance_after"] + int(w_row["bank"]), now
                    )
                    unlocked_list = [comeback] if comeback else []
                    return {
                        "rebelled": False,
                        "rebel_won": False,
                        "is_special_bribe": True,
                        "coin_delta": bribe_amt,
                        "balance_after": garnish["balance_after"],
                        "garnished": garnish["garnished"],
                        "debt_remaining": garnish["debt_remaining"],
                        "rebel_jobs_count": len(rebel_jobs),
                        "unlocked_story": unlocked_list[0] if unlocked_list else None,
                        "unlocked_stories": unlocked_list,
                    }

                conn.execute(
                    "UPDATE user_story_profile SET refused_bribe = 1, bribe_claimed = 1, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (now, gid, uid),
                )
                if len(rebel_jobs) >= 7:
                    unlocked = self._unlock_or_upgrade_story_locked(conn, gid, uid, "rebel_scenario", GRADE_GIANT, now)
                return {
                    "rebelled": True,
                    "rebel_won": True,
                    "is_special_bribe": True,
                    "coin_delta": 0,
                    "balance_after": bal,
                    "garnished": 0,
                    "debt_remaining": 0,
                    "rebel_jobs_count": len(rebel_jobs),
                    "unlocked_story": unlocked,
                    "unlocked_stories": [unlocked] if unlocked else [],
                }

            if not rebelled:
                safe_tip = max(15, int(round(wage * 0.25)))
                new_bal = bal + safe_tip
                conn.execute(
                    "UPDATE wallets SET balance = ?, total_earned_activity = total_earned_activity + ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (new_bal, safe_tip, now, gid, uid),
                )
                self._insert_tx(
                    conn,
                    gid=gid,
                    uid=uid,
                    delta=safe_tip,
                    balance_after=new_bal,
                    tx_type="story_scenario_safe",
                    source="work_scenario",
                    meta={"job_id": eff_job},
                    now=now,
                )
                garnish = self._apply_cccd_garnish_locked(conn, gid, uid, safe_tip, new_bal, now)
                comeback = self._check_comeback_story_locked(
                    conn, gid, uid, garnish["balance_after"] + int(w_row["bank"]), now
                )
                unlocked_list = [comeback] if comeback else []
                return {
                    "rebelled": False,
                    "rebel_won": False,
                    "is_special_bribe": False,
                    "coin_delta": safe_tip,
                    "balance_after": garnish["balance_after"],
                    "garnished": garnish["garnished"],
                    "debt_remaining": garnish["debt_remaining"],
                    "rebel_jobs_count": len(rebel_jobs),
                    "unlocked_story": unlocked_list[0] if unlocked_list else None,
                    "unlocked_stories": unlocked_list,
                }

            rebel_won = r.random() < 0.70
            if rebel_won:
                bonus = max(50, int(round(wage * 1.50)))
                new_bal = bal + bonus
                conn.execute(
                    "UPDATE wallets SET balance = ?, total_earned_activity = total_earned_activity + ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (new_bal, bonus, now, gid, uid),
                )
                self._insert_tx(
                    conn,
                    gid=gid,
                    uid=uid,
                    delta=bonus,
                    balance_after=new_bal,
                    tx_type="story_scenario_rebel_win",
                    source="work_scenario",
                    meta={"job_id": eff_job},
                    now=now,
                )
                garnish = self._apply_cccd_garnish_locked(conn, gid, uid, bonus, new_bal, now)
                if eff_job not in rebel_jobs:
                    rebel_jobs.append(eff_job)
                    conn.execute(
                        "UPDATE user_story_profile SET rebel_jobs_json = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                        (json.dumps(rebel_jobs), now, gid, uid),
                    )
                j_cnt = len(rebel_jobs)
                if j_cnt >= 7 and int(prof["refused_bribe"]) == 1:
                    unlocked = self._unlock_or_upgrade_story_locked(conn, gid, uid, "rebel_scenario", GRADE_GIANT, now)
                elif j_cnt >= 7:
                    unlocked = self._unlock_or_upgrade_story_locked(conn, gid, uid, "rebel_scenario", GRADE_MYTH, now)
                elif j_cnt >= 4:
                    unlocked = self._unlock_or_upgrade_story_locked(conn, gid, uid, "rebel_scenario", GRADE_LEGENDARY, now)
                else:
                    unlocked = self._unlock_or_upgrade_story_locked(conn, gid, uid, "rebel_scenario", GRADE_HISTORICAL, now)
                unlocked_list = [unlocked] if unlocked else []
                comeback = self._check_comeback_story_locked(
                    conn, gid, uid, garnish["balance_after"] + int(w_row["bank"]), now
                )
                if comeback:
                    unlocked_list.append(comeback)
                return {
                    "rebelled": True,
                    "rebel_won": True,
                    "is_special_bribe": False,
                    "coin_delta": bonus,
                    "balance_after": garnish["balance_after"],
                    "garnished": garnish["garnished"],
                    "debt_remaining": garnish["debt_remaining"],
                    "rebel_jobs_count": j_cnt,
                    "unlocked_story": unlocked_list[0] if unlocked_list else None,
                    "unlocked_stories": unlocked_list,
                }

            penalty = min(bal, max(10, wage // 2))
            new_bal = bal - penalty
            if penalty > 0:
                conn.execute(
                    "UPDATE wallets SET balance = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (new_bal, now, gid, uid),
                )
                self._insert_tx(
                    conn,
                    gid=gid,
                    uid=uid,
                    delta=-penalty,
                    balance_after=new_bal,
                    tx_type="story_scenario_rebel_fail",
                    source="work_scenario",
                    meta={"job_id": eff_job},
                    now=now,
                )
            self._mark_broke_if_needed_locked(conn, gid, uid, new_bal + int(w_row["bank"]), now)
            return {
                "rebelled": True,
                "rebel_won": False,
                "is_special_bribe": False,
                "coin_delta": -penalty,
                "balance_after": new_bal,
                "garnished": 0,
                "debt_remaining": 0,
                "rebel_jobs_count": len(rebel_jobs),
                "unlocked_story": None,
                "unlocked_stories": [],
            }

    # --- Companion Pet System (/pet) ---

    def get_pet_bag(self, guild_id: int | str, user_id: int | str) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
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
            bonuses = self._get_story_pet_bonuses_locked(conn, gid, uid, now)

        story_boost = int(bonuses["pet_boost_pct"])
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
                story_boost_pct=story_boost,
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
                        story_boost_pct=story_boost,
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
            "story_boost_pct": story_boost,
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

            for idx in range(int(count)):
                min_rare = (int(count) == 10 and idx == 9 and tier_counts["common"] == 9)
                tier = roll_single_pet_tier(
                    pity_epic=pity_e,
                    pity_legendary=pity_l,
                    pity_mythic=pity_m,
                    cfg=pet_cfg,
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

            unlocked_list: list[dict[str, Any]] = []
            species_owned = len(owned_stars)
            u_col = None
            if species_owned >= len(PET_DEFS):
                u_col = self._unlock_or_upgrade_story_locked(conn, gid, uid, "beast_sovereign", GRADE_GIANT, now)
            elif species_owned >= 10:
                u_col = self._unlock_or_upgrade_story_locked(conn, gid, uid, "beast_sovereign", GRADE_HISTORICAL, now)
            if u_col:
                unlocked_list.append(u_col)

            if int(count) == 10:
                c_ep = tier_counts["epic"]
                c_lg = tier_counts["legendary"]
                c_my = tier_counts["mythic"]
                u_roll = None
                if (c_lg >= 1 and c_my >= 1) or c_my >= 2:
                    u_roll = self._unlock_or_upgrade_story_locked(conn, gid, uid, "beast_sovereign", GRADE_GIANT, now)
                elif c_my >= 1 or c_lg >= 2:
                    u_roll = self._unlock_or_upgrade_story_locked(conn, gid, uid, "beast_sovereign", GRADE_MYTH, now)
                elif c_ep >= 3 or c_lg >= 1:
                    u_roll = self._unlock_or_upgrade_story_locked(conn, gid, uid, "beast_sovereign", GRADE_LEGENDARY, now)
                if u_roll:
                    unlocked_list.append(u_roll)

            self._mark_broke_if_needed_locked(conn, gid, uid, new_bal + int(w_row["bank"]), now)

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
            "unlocked_story": unlocked_list[0] if unlocked_list else None,
            "unlocked_stories": unlocked_list,
        }


_ECON_DB_INSTANCE: EconomyDB | None = None
_ECON_DB_LOCK = threading.Lock()


def get_economy_db() -> EconomyDB:
    global _ECON_DB_INSTANCE
    with _ECON_DB_LOCK:
        if _ECON_DB_INSTANCE is None:
            _ECON_DB_INSTANCE = EconomyDB()
        return _ECON_DB_INSTANCE
