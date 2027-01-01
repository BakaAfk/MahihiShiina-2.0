from __future__ import annotations

import json
import math
import os
import threading
from copy import deepcopy
from pathlib import Path
from typing import TYPE_CHECKING, Any

from utils.auto_reply import (
    MAX_AUTO_REPLY_RULES,
    normalize_auto_reply_rules,
    serialize_auto_reply_rules_web,
)

if TYPE_CHECKING:
    LOG_CHANNEL_ID: int
    DM_DUMP_CHANNEL_ID: int
    HEX_CHANNEL_ID: int
    POKETWO_CHANNEL_ID: int
    MUTED_ROLE_ID: int
    POKETWO_PING_ROLE_ID: int
    GUILD_ID: int
    ADMIN_ROLE_IDS: list[int]
    MEMBER_COUNTER_CHANNEL_IDS: dict[str, int]
    TRUONG_WORDS: list[str]
    TRUONG_COUNTER_FILE: str
    SERVER_RECORD_FILE: str
    USER_RECORD_FILE: str
    ACTIVITY_DB_FILE: str
    BACKFILL_PAGE_DELAY: float
    MODMAIL_DB_FILE: str
    ECONOMY_DB_FILE: str
    LOGS_DB_FILE: str
    DASHBOARD_ENABLED: bool
    DASHBOARD_HOST: str
    DASHBOARD_PORT: int
    DASHBOARD_PUBLIC_URL: str
    FEATURE_FLAGS: dict[str, bool]
    AUTO_REPLY_CONFIG: dict[str, Any]
    STORY_CONFIG: dict[str, Any]
    PET_CONFIG: dict[str, Any]
    ECONOMY_CONFIG: dict[str, Any]
    CCCD_CONFIG: dict[str, Any]
    PATHWAY_CONFIG: dict[str, Any]
    PVE_CONFIG: dict[str, Any]
    LOGGING_CONFIG: dict[str, Any]
    CASINO_CONFIG: dict[str, Any]


CONFIG_FILE = Path(__file__).resolve().parent / "server_config.json"
_BASE_DIR = Path(__file__).resolve().parent
_CONFIG_LOCK = threading.RLock()

DEFAULT_SETTINGS: dict[str, Any] = {
    "LOG_CHANNEL_ID": 872721744861995008,
    "DM_DUMP_CHANNEL_ID": 874521453268193301,
    "HEX_CHANNEL_ID": 881881931736842250,
    "POKETWO_CHANNEL_ID": 872718633539883028,
    "MUTED_ROLE_ID": 882254188183191633,
    "POKETWO_PING_ROLE_ID": 1508191540529467402,
    "GUILD_ID": 872692134845759508,
    "ADMIN_ROLE_IDS": [],
    "MEMBER_COUNTER_CHANNEL_IDS": {
        "online": 1367502522482294794,
        "offline": 1367502599384731668,
        "idle": 1367502406060871771,
        "dnd": 1367503242958737478,
    },
    "TRUONG_WORDS": [
        "truong loz",
        "truong lon",
        "em yeu truong em",
        "tron luong",
        "trường loz",
        "trường lon",
        "em yêu trường em",
        "trốn lường",
        "truờng lồn",
        "truờng lớn",
        "chồn lường",
        "dm truong",
        "đm truong",
        "đm trường",
        "dm trường",
        "l truong",
        "l trường",
        "truong l",
        "trường l",
    ],
    "TRUONG_COUNTER_FILE": str(
        _BASE_DIR / "cogs" / "Some fun tracking cmd" / "chuitruong.txt"
    ),
    "SERVER_RECORD_FILE": str(_BASE_DIR / "KarutaRecord" / "server.json"),
    "USER_RECORD_FILE": str(_BASE_DIR / "KarutaRecord" / "user.json"),
    "ACTIVITY_DB_FILE": str(_BASE_DIR / "data" / "dashboard_stats.db"),
    "BACKFILL_PAGE_DELAY": 1.25,
    "MODMAIL_DB_FILE": str(_BASE_DIR / "data" / "modmail.db"),
    "ECONOMY_DB_FILE": str(_BASE_DIR / "data" / "economy.db"),
    "LOGS_DB_FILE": str(_BASE_DIR / "data" / "logs.db"),
    "DASHBOARD_ENABLED": True,
    "DASHBOARD_HOST": "0.0.0.0",
    "DASHBOARD_PORT": 14640,
    "DASHBOARD_PUBLIC_URL": "http://78.154.103.37:14640",
    "FEATURE_FLAGS": {
        "economy": True,
        "casino_pve": True,
        "casino_pvp": True,
        "logging_db": True,
        "logging_discord": True,
        "member_counter": True,
        "poketwo_ping": True,
        "hex_decode": True,
        "karuta_filter": True,
        "truong_filter": True,
        "wispbyte_reminder": True,
        "cultivation": True,
        "pve_tower": True,
        "stories": True,
        "pets": True,
        "auto_reply": True,
    },
    "AUTO_REPLY_CONFIG": {
        "default_cooldown_sec": 5,
        "ignored_channel_ids": [],
        "rules": [],
    },
    "STORY_CONFIG": {
        "min_bet_mines": 100,
        "min_bet_bj": 100,
        "min_bet_lie_eater": 100,
        "mines_k_t1": 2,
        "mines_k_t2": 4,
        "mines_k_t3": 6,
        "mines_k_t4": 8,
        "work_daily_t1": 18,
        "work_daily_t2": 25,
        "work_daily_t3": 32,
        "work_daily_t4": 40,
        "bj_nbj_streak_t2": 2,
        "bj_nbj_streak_t4": 3,
        "work_high_roll_threshold": 159,
        "work_high_roll_streak_t1": 3,
        "work_high_roll_streak_t2": 4,
        "work_high_roll_streak_t3": 5,
        "work_high_roll_streak_t4": 6,
        "lie_eater_window_size": 100,
        "lie_eater_wr_t1": 52,
        "lie_eater_wr_t2": 56,
        "lie_eater_wr_t3": 61,
        "lie_eater_wr_t4": 67,
        "pve_win_pct_t1": 5,
        "pve_win_pct_t2": 12,
        "pve_win_pct_t3": 22,
        "pve_win_pct_t4": 35,
        "pve_win_cap_t1": 1000,
        "pve_win_cap_t2": 2500,
        "pve_win_cap_t3": 5000,
        "pve_win_cap_t4": 10000,
        "work_bonus_pct_t1": 10,
        "work_bonus_pct_t2": 20,
        "work_bonus_pct_t3": 35,
        "work_bonus_pct_t4": 55,
        "bj_cashback_pct_t2": 8,
        "bj_cashback_pct_t4": 18,
        "bj_cashback_cap_t2": 2000,
        "bj_cashback_cap_t4": 4500,
        "work_cd_flat_min_t1": 2,
        "work_cd_flat_min_t2": 4,
        "work_cd_flat_min_t3": 6,
        "work_cd_flat_min_t4": 8,
        "work_cd_min_sec": 600,
        "lie_eater_save_pct_t1": 6,
        "lie_eater_save_pct_t2": 12,
        "lie_eater_save_pct_t3": 18,
        "lie_eater_save_pct_t4": 25,
        "lie_eater_save_cap_t1": 2000,
        "lie_eater_save_cap_t2": 3500,
        "lie_eater_save_cap_t3": 5500,
        "lie_eater_save_cap_t4": 10000,
        "daily_casino_cap_t1": 15000,
        "daily_casino_cap_t2": 30000,
        "daily_casino_cap_t3": 60000,
        "daily_casino_cap_t4": 100000,
    },
    "PET_CONFIG": {
        "roll_1_cost": 1500,
        "roll_10_cost": 13500,
        "rate_common": 58.9,
        "rate_rare": 30.0,
        "rate_epic": 10.0,
        "rate_legendary": 1.0,
        "rate_mythic": 0.1,
        "pity_epic": 15,
        "pity_legendary": 80,
        "pity_mythic": 400,
        "upgrade_essence_base": 10,
        "upgrade_coin_base": 800,
        "exp_daily": 12,
        "exp_work": 8,
        "effect_scale_pct": 100,
    },
    "CULTIVATION_CONFIG": {
        "exp_multiplier": 1.0,
        "chat_event_chance": 0.5,
        "work_event_chance": 4.0,
        "daily_event_chance": 6.0,
        "hunt_event_chance": 1.0,
        "event_cooldown_sec": 21600,
    },
    "PVE_CONFIG": {
        "coin_multiplier": 1.0,
        "exp_multiplier": 1.0,
        "stamina_max": 120,
        "stamina_regen_sec": 180,
        "hunt_cost": 5,
        "boss_cost": 20,
        "loss_stamina_refund_pct": 50,
        "hoi_linh_dan_stamina_gain": 50,
        "hoi_linh_dan_shop_daily_limit": 1,
        "forge_cost_multiplier": 1.0,
        "raid_reward_multiplier": 1.0,
        "raid_channel_id": 0,
        "raid_spawn_hour": 12,
        "raid_duration_hours": 22,
        "raid_tickets": 3,
        "raid_min_account_age_days": 14,
        "hunt_raid_spawn_chance": 0.5,
        "captcha_actions_per_hour": 60,
        "captcha_random_one_in": 150,
        "allowed_channel_ids": [],
    },
    "PATHWAY_CONFIG": {
        "lotm_drop_chance": 0.03,
        "special_drop_chance": 0.02,
        "affinity_drop_bonus": 0.004,
        "beyonder_lotm_drop_chance": 0.01,
        "beyonder_special_drop_chance": 0.006,
        "beyonder_affinity_bonus": 0.002,
        "potion_pity_works": 200,
        "digestion_chance": 0.044,
        "digestion_gain_min": 20,
        "digestion_gain_max": 30,
        "material_drop_chance": 0.024,
        "material_pity_works": 40,
        "lose_control_digestion_penalty": 20,
    },
    "CCCD_CONFIG": {
        "pawn_pct": 10,
        "redeem_pct": 120,
        "due_seconds": 7200,
        "steal_success_chance": 0.30,
        "steal_cooldown_sec": 7200,
        "min_payout": 10,
        "max_interest_pct": 200,
        "min_due_seconds": 60,
        "max_due_seconds": 604800,
        "cccd_shield_block_chance": 0.70,
        "alias_cooldown_sec": 7200,
    },
    "ECONOMY_CONFIG": {
        "currency_name": "Shiina Coin",
        "currency_symbol": "SC",
        "msg_reward_min": 8,
        "msg_reward_max": 15,
        "msg_cooldown_sec": 60,
        "msg_min_chars": 5,
        "voice_reward_per_min": 5,
        "voice_min_humans": 2,
        "voice_stream_multiplier": 1.5,
        "reaction_reward": 2,
        "reaction_cooldown_sec": 30,
        "daily_base": 250,
        "daily_streak_bonus": 50,
        "daily_streak_cap": 700,
        "work_min": 80,
        "work_max": 180,
        "work_cooldown_sec": 1800,
        "rob_enabled": True,
        "rob_success_chance": 40,
        "rob_min_target_wallet": 100,
        "rob_steal_min_pct": 15,
        "rob_steal_max_pct": 35,
        "rob_fine_pct": 25,
        "rob_cooldown_sec": 7200,
        "rob_shield_block_chance": 0.70,
        "bank_max_balance": 0,
        "bank_max_pct": 65,
        "bank_min_safe_floor": 500,
        "bank_withdraw_fee_pct": 2,
        "bank_withdraw_cooldown_sec": 900,
        "transfer_tax_pct": 0,
        "allowed_channel_ids": [],
        "blocked_channel_ids": [],
        "ignored_channel_ids": [],
        "ignored_role_ids": [],
    },
    "CASINO_CONFIG": {
        "min_bet": 10,
        "max_bet": 50000,
        "pvp_max_bet": 250000,
        "pvp_house_rake_pct": 0,
        "blackjack_natural_payout": 1.5,
        "big_win_log_threshold": 5000,
        "taixiu_round_seconds": 60,
        "allowed_channel_ids": [],
        "games": {
            "blackjack": True,
            "slots": True,
            "taixiu": True,
            "coinflip": True,
            "dice": True,
            "mines": True,
            "tok": True,
            "duel": True,
            "russian_roulette": True,
        },
    },
    "LOGGING_CONFIG": {
        "discord_enabled": True,
        "db_enabled": True,
        "retention_days": 90,
        "mod_log_channel_id": 0,
        "economy_log_channel_id": 0,
        "categories": {
            "message": True,
            "member": True,
            "moderation": True,
            "voice": True,
            "server": True,
            "economy": True,
            "config": True,
            "system": True,
        },
        "ignored_channel_ids": [],
        "ignored_role_ids": [],
    },
}

# Fixed / env-driven privacy & ownership IDs that are intentionally NOT editable via /config or Web Dashboard.
OWNER_ID = int(os.getenv("BOT_OWNER_ID", "1067718540221743134"))


def _parse_env_id_set(env_name: str) -> set[int]:
    raw = os.getenv(env_name, "") or ""
    out: set[int] = set()
    for part in raw.split(","):
        token = part.strip()
        if token.isdigit():
            out.add(int(token))
    return out


LOG_EXEMPT_CHANNEL_IDS: set[int] = _parse_env_id_set("LOG_EXEMPT_CHANNEL_IDS")
LOG_EXEMPT_USER_IDS: set[int] = _parse_env_id_set("LOG_EXEMPT_USER_IDS")


def is_log_exempt_channel(channel_id: int | str | None) -> bool:
    if channel_id is None:
        return False
    try:
        cid = int(channel_id)
    except (TypeError, ValueError):
        return False
    return cid in LOG_EXEMPT_CHANNEL_IDS or cid in _parse_env_id_set(
        "LOG_EXEMPT_CHANNEL_IDS"
    )


def is_log_exempt_user(user_id: int | str | None) -> bool:
    if user_id is None:
        return False
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        return False
    return uid in LOG_EXEMPT_USER_IDS or uid in _parse_env_id_set("LOG_EXEMPT_USER_IDS")


# Keys that are read-only filesystem/infrastructure paths (never editable from web/commands)
NON_EDITABLE_KEYS = {
    "TRUONG_COUNTER_FILE",
    "SERVER_RECORD_FILE",
    "USER_RECORD_FILE",
    "ACTIVITY_DB_FILE",
    "MODMAIL_DB_FILE",
    "ECONOMY_DB_FILE",
    "LOGS_DB_FILE",
    "DASHBOARD_HOST",
    "DASHBOARD_PORT",
}

# Validation schema for numeric/string/boolean settings (dotted path -> rules)
CONFIG_VALIDATION_RULES: dict[str, dict[str, Any]] = {
    "LOG_CHANNEL_ID": {"type": "id"},
    "DM_DUMP_CHANNEL_ID": {"type": "id"},
    "HEX_CHANNEL_ID": {"type": "id"},
    "POKETWO_CHANNEL_ID": {"type": "id"},
    "MUTED_ROLE_ID": {"type": "id"},
    "POKETWO_PING_ROLE_ID": {"type": "id"},
    "GUILD_ID": {"type": "id"},
    "ADMIN_ROLE_IDS": {"type": "id_list"},
    "MEMBER_COUNTER_CHANNEL_IDS.online": {"type": "id"},
    "MEMBER_COUNTER_CHANNEL_IDS.offline": {"type": "id"},
    "MEMBER_COUNTER_CHANNEL_IDS.idle": {"type": "id"},
    "MEMBER_COUNTER_CHANNEL_IDS.dnd": {"type": "id"},
    "BACKFILL_PAGE_DELAY": {"type": "float", "min": 0.5, "max": 10.0},
    "DASHBOARD_ENABLED": {"type": "bool"},
    "DASHBOARD_PUBLIC_URL": {"type": "str", "min_len": 0, "max_len": 256},
    "TRUONG_WORDS": {"type": "str_list", "max_items": 200, "max_item_len": 80},
    # Feature flags
    "FEATURE_FLAGS.economy": {"type": "bool"},
    "FEATURE_FLAGS.casino_pve": {"type": "bool"},
    "FEATURE_FLAGS.casino_pvp": {"type": "bool"},
    "FEATURE_FLAGS.logging_db": {"type": "bool"},
    "FEATURE_FLAGS.logging_discord": {"type": "bool"},
    "FEATURE_FLAGS.member_counter": {"type": "bool"},
    "FEATURE_FLAGS.poketwo_ping": {"type": "bool"},
    "FEATURE_FLAGS.hex_decode": {"type": "bool"},
    "FEATURE_FLAGS.karuta_filter": {"type": "bool"},
    "FEATURE_FLAGS.truong_filter": {"type": "bool"},
    "FEATURE_FLAGS.wispbyte_reminder": {"type": "bool"},
    "FEATURE_FLAGS.cultivation": {"type": "bool"},
    "FEATURE_FLAGS.pve_tower": {"type": "bool"},
    "FEATURE_FLAGS.stories": {"type": "bool"},
    "FEATURE_FLAGS.pets": {"type": "bool"},
    "FEATURE_FLAGS.auto_reply": {"type": "bool"},
    # Auto-Reply / Trigger Rules
    "AUTO_REPLY_CONFIG.default_cooldown_sec": {"type": "int", "min": 0, "max": 86400},
    "AUTO_REPLY_CONFIG.ignored_channel_ids": {"type": "id_list"},
    "AUTO_REPLY_CONFIG.rules": {
        "type": "auto_reply_rules",
        "max_items": MAX_AUTO_REPLY_RULES,
    },
    # ORV Story System (v1)
    "STORY_CONFIG.min_bet_mines": {"type": "int", "min": 1, "max": 100000},
    "STORY_CONFIG.min_bet_bj": {"type": "int", "min": 1, "max": 100000},
    "STORY_CONFIG.min_bet_lie_eater": {"type": "int", "min": 1, "max": 100000},
    "STORY_CONFIG.mines_k_t1": {"type": "int", "min": 1, "max": 8},
    "STORY_CONFIG.mines_k_t2": {"type": "int", "min": 1, "max": 8},
    "STORY_CONFIG.mines_k_t3": {"type": "int", "min": 1, "max": 8},
    "STORY_CONFIG.mines_k_t4": {"type": "int", "min": 1, "max": 8},
    "STORY_CONFIG.work_daily_t1": {"type": "int", "min": 1, "max": 200},
    "STORY_CONFIG.work_daily_t2": {"type": "int", "min": 1, "max": 200},
    "STORY_CONFIG.work_daily_t3": {"type": "int", "min": 1, "max": 200},
    "STORY_CONFIG.work_daily_t4": {"type": "int", "min": 1, "max": 200},
    "STORY_CONFIG.bj_nbj_streak_t2": {"type": "int", "min": 1, "max": 10},
    "STORY_CONFIG.bj_nbj_streak_t4": {"type": "int", "min": 1, "max": 10},
    "STORY_CONFIG.work_high_roll_threshold": {"type": "int", "min": 1, "max": 100000},
    "STORY_CONFIG.work_high_roll_streak_t1": {"type": "int", "min": 1, "max": 20},
    "STORY_CONFIG.work_high_roll_streak_t2": {"type": "int", "min": 1, "max": 20},
    "STORY_CONFIG.work_high_roll_streak_t3": {"type": "int", "min": 1, "max": 20},
    "STORY_CONFIG.work_high_roll_streak_t4": {"type": "int", "min": 1, "max": 20},
    "STORY_CONFIG.lie_eater_window_size": {"type": "int", "min": 20, "max": 500},
    "STORY_CONFIG.lie_eater_wr_t1": {"type": "int", "min": 40, "max": 95},
    "STORY_CONFIG.lie_eater_wr_t2": {"type": "int", "min": 40, "max": 95},
    "STORY_CONFIG.lie_eater_wr_t3": {"type": "int", "min": 40, "max": 95},
    "STORY_CONFIG.lie_eater_wr_t4": {"type": "int", "min": 40, "max": 95},
    "STORY_CONFIG.pve_win_pct_t1": {"type": "int", "min": 0, "max": 200},
    "STORY_CONFIG.pve_win_pct_t2": {"type": "int", "min": 0, "max": 200},
    "STORY_CONFIG.pve_win_pct_t3": {"type": "int", "min": 0, "max": 200},
    "STORY_CONFIG.pve_win_pct_t4": {"type": "int", "min": 0, "max": 200},
    "STORY_CONFIG.pve_win_cap_t1": {"type": "int", "min": 0, "max": 1000000},
    "STORY_CONFIG.pve_win_cap_t2": {"type": "int", "min": 0, "max": 1000000},
    "STORY_CONFIG.pve_win_cap_t3": {"type": "int", "min": 0, "max": 1000000},
    "STORY_CONFIG.pve_win_cap_t4": {"type": "int", "min": 0, "max": 1000000},
    "STORY_CONFIG.work_bonus_pct_t1": {"type": "int", "min": 0, "max": 200},
    "STORY_CONFIG.work_bonus_pct_t2": {"type": "int", "min": 0, "max": 200},
    "STORY_CONFIG.work_bonus_pct_t3": {"type": "int", "min": 0, "max": 200},
    "STORY_CONFIG.work_bonus_pct_t4": {"type": "int", "min": 0, "max": 200},
    "STORY_CONFIG.bj_cashback_pct_t2": {"type": "int", "min": 0, "max": 100},
    "STORY_CONFIG.bj_cashback_pct_t4": {"type": "int", "min": 0, "max": 100},
    "STORY_CONFIG.bj_cashback_cap_t2": {"type": "int", "min": 0, "max": 1000000},
    "STORY_CONFIG.bj_cashback_cap_t4": {"type": "int", "min": 0, "max": 1000000},
    "STORY_CONFIG.work_cd_flat_min_t1": {"type": "int", "min": 0, "max": 60},
    "STORY_CONFIG.work_cd_flat_min_t2": {"type": "int", "min": 0, "max": 60},
    "STORY_CONFIG.work_cd_flat_min_t3": {"type": "int", "min": 0, "max": 60},
    "STORY_CONFIG.work_cd_flat_min_t4": {"type": "int", "min": 0, "max": 60},
    "STORY_CONFIG.work_cd_min_sec": {"type": "int", "min": 60, "max": 3600},
    "STORY_CONFIG.lie_eater_save_pct_t1": {"type": "int", "min": 0, "max": 100},
    "STORY_CONFIG.lie_eater_save_pct_t2": {"type": "int", "min": 0, "max": 100},
    "STORY_CONFIG.lie_eater_save_pct_t3": {"type": "int", "min": 0, "max": 100},
    "STORY_CONFIG.lie_eater_save_pct_t4": {"type": "int", "min": 0, "max": 100},
    "STORY_CONFIG.lie_eater_save_cap_t1": {"type": "int", "min": 0, "max": 1000000},
    "STORY_CONFIG.lie_eater_save_cap_t2": {"type": "int", "min": 0, "max": 1000000},
    "STORY_CONFIG.lie_eater_save_cap_t3": {"type": "int", "min": 0, "max": 1000000},
    "STORY_CONFIG.lie_eater_save_cap_t4": {"type": "int", "min": 0, "max": 1000000},
    "STORY_CONFIG.daily_casino_cap_t1": {"type": "int", "min": 0, "max": 10000000},
    "STORY_CONFIG.daily_casino_cap_t2": {"type": "int", "min": 0, "max": 10000000},
    "STORY_CONFIG.daily_casino_cap_t3": {"type": "int", "min": 0, "max": 10000000},
    "STORY_CONFIG.daily_casino_cap_t4": {"type": "int", "min": 0, "max": 10000000},
    # Companion Pets
    "PET_CONFIG.roll_1_cost": {"type": "int", "min": 50, "max": 1000000},
    "PET_CONFIG.roll_10_cost": {"type": "int", "min": 500, "max": 10000000},
    "PET_CONFIG.rate_common": {"type": "float", "min": 0.0, "max": 100.0},
    "PET_CONFIG.rate_rare": {"type": "float", "min": 0.0, "max": 100.0},
    "PET_CONFIG.rate_epic": {"type": "float", "min": 0.0, "max": 100.0},
    "PET_CONFIG.rate_legendary": {"type": "float", "min": 0.0, "max": 100.0},
    "PET_CONFIG.rate_mythic": {"type": "float", "min": 0.0, "max": 100.0},
    "PET_CONFIG.pity_epic": {"type": "int", "min": 2, "max": 200},
    "PET_CONFIG.pity_legendary": {"type": "int", "min": 5, "max": 1000},
    "PET_CONFIG.pity_mythic": {"type": "int", "min": 10, "max": 5000},
    "PET_CONFIG.upgrade_essence_base": {"type": "int", "min": 1, "max": 10000},
    "PET_CONFIG.upgrade_coin_base": {"type": "int", "min": 0, "max": 1000000},
    "PET_CONFIG.exp_daily": {"type": "int", "min": 0, "max": 200},
    "PET_CONFIG.exp_work": {"type": "int", "min": 0, "max": 200},
    "PET_CONFIG.effect_scale_pct": {"type": "int", "min": 50, "max": 200},
    # Cultivation & Khi Van
    "CULTIVATION_CONFIG.exp_multiplier": {"type": "float", "min": 0.2, "max": 5.0},
    "CULTIVATION_CONFIG.chat_event_chance": {"type": "float", "min": 0.0, "max": 25.0},
    "CULTIVATION_CONFIG.work_event_chance": {"type": "float", "min": 0.0, "max": 50.0},
    "CULTIVATION_CONFIG.daily_event_chance": {"type": "float", "min": 0.0, "max": 50.0},
    "CULTIVATION_CONFIG.hunt_event_chance": {"type": "float", "min": 0.0, "max": 25.0},
    "CULTIVATION_CONFIG.event_cooldown_sec": {"type": "int", "min": 600, "max": 172800},
    # PvE Trấn Yêu Tháp
    "PVE_CONFIG.coin_multiplier": {"type": "float", "min": 0.1, "max": 5.0},
    "PVE_CONFIG.exp_multiplier": {"type": "float", "min": 0.1, "max": 5.0},
    "PVE_CONFIG.stamina_max": {"type": "int", "min": 20, "max": 1000},
    "PVE_CONFIG.stamina_regen_sec": {"type": "int", "min": 30, "max": 3600},
    "PVE_CONFIG.hunt_cost": {"type": "int", "min": 1, "max": 100},
    "PVE_CONFIG.boss_cost": {"type": "int", "min": 1, "max": 200},
    "PVE_CONFIG.loss_stamina_refund_pct": {"type": "int", "min": 0, "max": 100},
    "PVE_CONFIG.hoi_linh_dan_stamina_gain": {"type": "int", "min": 10, "max": 500},
    "PVE_CONFIG.hoi_linh_dan_shop_daily_limit": {"type": "int", "min": 0, "max": 20},
    "PVE_CONFIG.forge_cost_multiplier": {"type": "float", "min": 0.2, "max": 5.0},
    "PVE_CONFIG.raid_reward_multiplier": {"type": "float", "min": 0.1, "max": 5.0},
    "PVE_CONFIG.raid_channel_id": {"type": "id"},
    "PVE_CONFIG.raid_spawn_hour": {"type": "int", "min": 0, "max": 23},
    "PVE_CONFIG.raid_duration_hours": {"type": "int", "min": 1, "max": 23},
    "PVE_CONFIG.raid_tickets": {"type": "int", "min": 1, "max": 10},
    "PVE_CONFIG.raid_min_account_age_days": {"type": "int", "min": 0, "max": 365},
    "PVE_CONFIG.hunt_raid_spawn_chance": {"type": "float", "min": 0.0, "max": 100.0},
    "PVE_CONFIG.captcha_actions_per_hour": {"type": "int", "min": 10, "max": 1000},
    "PVE_CONFIG.captcha_random_one_in": {"type": "int", "min": 0, "max": 10000},
    "PVE_CONFIG.allowed_channel_ids": {"type": "id_list"},
    # Pathway & CCCD
    "PATHWAY_CONFIG.lotm_drop_chance": {"type": "float", "min": 0.0, "max": 1.0},
    "PATHWAY_CONFIG.special_drop_chance": {"type": "float", "min": 0.0, "max": 1.0},
    "PATHWAY_CONFIG.affinity_drop_bonus": {"type": "float", "min": 0.0, "max": 0.5},
    "PATHWAY_CONFIG.beyonder_lotm_drop_chance": {
        "type": "float",
        "min": 0.0,
        "max": 1.0,
    },
    "PATHWAY_CONFIG.beyonder_special_drop_chance": {
        "type": "float",
        "min": 0.0,
        "max": 1.0,
    },
    "PATHWAY_CONFIG.beyonder_affinity_bonus": {"type": "float", "min": 0.0, "max": 0.5},
    "PATHWAY_CONFIG.potion_pity_works": {"type": "int", "min": 1, "max": 500},
    "PATHWAY_CONFIG.digestion_chance": {"type": "float", "min": 0.05, "max": 1.0},
    "PATHWAY_CONFIG.digestion_gain_min": {"type": "int", "min": 1, "max": 100},
    "PATHWAY_CONFIG.digestion_gain_max": {"type": "int", "min": 1, "max": 100},
    "PATHWAY_CONFIG.material_drop_chance": {"type": "float", "min": 0.05, "max": 1.0},
    "PATHWAY_CONFIG.material_pity_works": {"type": "int", "min": 1, "max": 50},
    "PATHWAY_CONFIG.lose_control_digestion_penalty": {
        "type": "int",
        "min": 0,
        "max": 100,
    },
    "CCCD_CONFIG.pawn_pct": {"type": "int", "min": 1, "max": 50},
    "CCCD_CONFIG.redeem_pct": {"type": "int", "min": 100, "max": 300},
    "CCCD_CONFIG.due_seconds": {"type": "int", "min": 60, "max": 86400},
    "CCCD_CONFIG.steal_success_chance": {"type": "float", "min": 0.05, "max": 0.95},
    "CCCD_CONFIG.steal_cooldown_sec": {"type": "int", "min": 60, "max": 86400},
    "CCCD_CONFIG.min_payout": {"type": "int", "min": 1, "max": 10000},
    "CCCD_CONFIG.max_interest_pct": {"type": "int", "min": 0, "max": 1000},
    "CCCD_CONFIG.min_due_seconds": {"type": "int", "min": 60, "max": 86400},
    "CCCD_CONFIG.max_due_seconds": {"type": "int", "min": 300, "max": 2592000},
    "CCCD_CONFIG.cccd_shield_block_chance": {"type": "float", "min": 0.05, "max": 1.0},
    "CCCD_CONFIG.alias_cooldown_sec": {"type": "int", "min": 60, "max": 86400},
    # Economy
    "ECONOMY_CONFIG.currency_name": {"type": "str", "min_len": 1, "max_len": 32},
    "ECONOMY_CONFIG.currency_symbol": {"type": "str", "min_len": 1, "max_len": 8},
    "ECONOMY_CONFIG.msg_reward_min": {"type": "int", "min": 0, "max": 10000},
    "ECONOMY_CONFIG.msg_reward_max": {"type": "int", "min": 0, "max": 10000},
    "ECONOMY_CONFIG.msg_cooldown_sec": {"type": "int", "min": 5, "max": 3600},
    "ECONOMY_CONFIG.msg_min_chars": {"type": "int", "min": 0, "max": 500},
    "ECONOMY_CONFIG.voice_reward_per_min": {"type": "int", "min": 0, "max": 5000},
    "ECONOMY_CONFIG.voice_min_humans": {"type": "int", "min": 1, "max": 50},
    "ECONOMY_CONFIG.voice_stream_multiplier": {"type": "float", "min": 1.0, "max": 5.0},
    "ECONOMY_CONFIG.reaction_reward": {"type": "int", "min": 0, "max": 1000},
    "ECONOMY_CONFIG.reaction_cooldown_sec": {"type": "int", "min": 5, "max": 3600},
    "ECONOMY_CONFIG.daily_base": {"type": "int", "min": 0, "max": 1000000},
    "ECONOMY_CONFIG.daily_streak_bonus": {"type": "int", "min": 0, "max": 100000},
    "ECONOMY_CONFIG.daily_streak_cap": {"type": "int", "min": 0, "max": 5000000},
    "ECONOMY_CONFIG.work_min": {"type": "int", "min": 0, "max": 100000},
    "ECONOMY_CONFIG.work_max": {"type": "int", "min": 0, "max": 100000},
    "ECONOMY_CONFIG.work_cooldown_sec": {"type": "int", "min": 60, "max": 86400},
    "ECONOMY_CONFIG.rob_enabled": {"type": "bool"},
    "ECONOMY_CONFIG.rob_success_chance": {"type": "int", "min": 5, "max": 95},
    "ECONOMY_CONFIG.rob_min_target_wallet": {"type": "int", "min": 1, "max": 1000000},
    "ECONOMY_CONFIG.rob_steal_min_pct": {"type": "int", "min": 1, "max": 80},
    "ECONOMY_CONFIG.rob_steal_max_pct": {"type": "int", "min": 1, "max": 90},
    "ECONOMY_CONFIG.rob_fine_pct": {"type": "int", "min": 1, "max": 80},
    "ECONOMY_CONFIG.rob_cooldown_sec": {"type": "int", "min": 60, "max": 172800},
    "ECONOMY_CONFIG.rob_shield_block_chance": {
        "type": "float",
        "min": 0.05,
        "max": 1.0,
    },
    "ECONOMY_CONFIG.bank_max_balance": {"type": "int", "min": 0, "max": 1000000000},
    "ECONOMY_CONFIG.bank_max_pct": {"type": "int", "min": 0, "max": 100},
    "ECONOMY_CONFIG.bank_min_safe_floor": {"type": "int", "min": 0, "max": 100000},
    "ECONOMY_CONFIG.bank_withdraw_fee_pct": {"type": "int", "min": 0, "max": 25},
    "ECONOMY_CONFIG.bank_withdraw_cooldown_sec": {
        "type": "int",
        "min": 0,
        "max": 86400,
    },
    "ECONOMY_CONFIG.transfer_tax_pct": {"type": "int", "min": 0, "max": 30},
    "ECONOMY_CONFIG.allowed_channel_ids": {"type": "id_list"},
    "ECONOMY_CONFIG.blocked_channel_ids": {"type": "id_list"},
    "ECONOMY_CONFIG.ignored_channel_ids": {"type": "id_list"},
    "ECONOMY_CONFIG.ignored_role_ids": {"type": "id_list"},
    # Casino
    "CASINO_CONFIG.min_bet": {"type": "int", "min": 1, "max": 1000000},
    "CASINO_CONFIG.max_bet": {"type": "int", "min": 1, "max": 100000000},
    "CASINO_CONFIG.pvp_max_bet": {"type": "int", "min": 1, "max": 500000000},
    "CASINO_CONFIG.pvp_house_rake_pct": {"type": "int", "min": 0, "max": 15},
    "CASINO_CONFIG.blackjack_natural_payout": {"type": "float", "min": 1.0, "max": 3.0},
    "CASINO_CONFIG.big_win_log_threshold": {"type": "int", "min": 0, "max": 100000000},
    "CASINO_CONFIG.taixiu_round_seconds": {"type": "int", "min": 30, "max": 180},
    "CASINO_CONFIG.allowed_channel_ids": {"type": "id_list"},
    "CASINO_CONFIG.games.blackjack": {"type": "bool"},
    "CASINO_CONFIG.games.slots": {"type": "bool"},
    "CASINO_CONFIG.games.taixiu": {"type": "bool"},
    "CASINO_CONFIG.games.coinflip": {"type": "bool"},
    "CASINO_CONFIG.games.dice": {"type": "bool"},
    "CASINO_CONFIG.games.mines": {"type": "bool"},
    "CASINO_CONFIG.games.tok": {"type": "bool"},
    "CASINO_CONFIG.games.duel": {"type": "bool"},
    "CASINO_CONFIG.games.russian_roulette": {"type": "bool"},
    # Logging
    "LOGGING_CONFIG.discord_enabled": {"type": "bool"},
    "LOGGING_CONFIG.db_enabled": {"type": "bool"},
    "LOGGING_CONFIG.retention_days": {"type": "int", "min": 7, "max": 3650},
    "LOGGING_CONFIG.mod_log_channel_id": {"type": "id"},
    "LOGGING_CONFIG.economy_log_channel_id": {"type": "id"},
    "LOGGING_CONFIG.categories.message": {"type": "bool"},
    "LOGGING_CONFIG.categories.member": {"type": "bool"},
    "LOGGING_CONFIG.categories.moderation": {"type": "bool"},
    "LOGGING_CONFIG.categories.voice": {"type": "bool"},
    "LOGGING_CONFIG.categories.server": {"type": "bool"},
    "LOGGING_CONFIG.categories.economy": {"type": "bool"},
    "LOGGING_CONFIG.categories.config": {"type": "bool"},
    "LOGGING_CONFIG.categories.system": {"type": "bool"},
    "LOGGING_CONFIG.ignored_channel_ids": {"type": "id_list"},
    "LOGGING_CONFIG.ignored_role_ids": {"type": "id_list"},
}

# Backward-compatible alias for external callers referencing CONFIG_SCHEMA
CONFIG_SCHEMA = CONFIG_VALIDATION_RULES

RUNTIME_SETTINGS: dict[str, Any] = deepcopy(DEFAULT_SETTINGS)


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge override into a copy of base, preserving unknown-free schema."""
    result = deepcopy(base)
    for key, value in override.items():
        if key not in result:
            continue
        if isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = deepcopy(value)
    return result


def _coerce_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("1", "true", "yes", "on", "bat", "bật"):
            return True
        if low in ("0", "false", "no", "off", "tat", "tắt"):
            return False
    raise ValueError(f"Giá trị boolean không hợp lệ: {value!r}")


def _coerce_id(value: Any) -> int:
    if value in (None, "", 0, "0"):
        return 0
    try:
        iv = int(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise ValueError(f"ID không hợp lệ: {value!r}") from exc
    if iv < 0:
        raise ValueError("ID không được âm")
    return iv


def validate_setting_value(dotted_key: str, value: Any) -> Any:
    """Validate and coerce a setting value against CONFIG_VALIDATION_RULES."""
    top_key = dotted_key.split(".", 1)[0]
    if top_key in NON_EDITABLE_KEYS:
        raise ValueError(
            f"Thiết lập '{dotted_key}' không được phép chỉnh sửa từ runtime."
        )

    rule = CONFIG_VALIDATION_RULES.get(dotted_key)
    if rule is None:
        raise ValueError(f"Không tồn tại thiết lập '{dotted_key}'.")

    kind = rule["type"]
    if kind == "bool":
        return _coerce_bool(value)
    if kind == "id":
        return _coerce_id(value)
    if kind == "id_list":
        if isinstance(value, str):
            raw_items = [x.strip() for x in value.split(",") if x.strip()]
        elif isinstance(value, (list, tuple, set)):
            raw_items = list(value)
        else:
            raise ValueError(f"'{dotted_key}' phải là danh sách ID.")
        cleaned: list[int] = []
        seen: set[int] = set()
        for item in raw_items:
            iv = _coerce_id(item)
            if iv > 0 and iv not in seen:
                seen.add(iv)
                cleaned.append(iv)
        return cleaned
    if kind == "str_list":
        if isinstance(value, str):
            raw_items = [x.strip() for x in value.splitlines() if x.strip()]
        elif isinstance(value, (list, tuple)):
            raw_items = [str(x).strip() for x in value if str(x).strip()]
        else:
            raise ValueError(f"'{dotted_key}' phải là danh sách chuỗi.")
        max_items = rule.get("max_items", 200)
        max_item_len = rule.get("max_item_len", 100)
        if len(raw_items) > max_items:
            raise ValueError(f"'{dotted_key}' vượt quá giới hạn {max_items} phần tử.")
        cleaned_str: list[str] = []
        seen_s: set[str] = set()
        for s in raw_items:
            if len(s) > max_item_len:
                raise ValueError(
                    f"Phần tử '{s[:20]}...' vượt quá {max_item_len} ký tự."
                )
            low = s.lower()
            if low not in seen_s:
                seen_s.add(low)
                cleaned_str.append(s)
        return cleaned_str
    if kind == "int":
        if isinstance(value, bool):
            raise ValueError(f"'{dotted_key}' phải là số nguyên.")
        try:
            iv = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"'{dotted_key}' phải là số nguyên hợp lệ.") from exc
        if "min" in rule and iv < rule["min"]:
            raise ValueError(f"'{dotted_key}' phải >= {rule['min']}.")
        if "max" in rule and iv > rule["max"]:
            raise ValueError(f"'{dotted_key}' phải <= {rule['max']}.")
        return iv
    if kind == "float":
        if isinstance(value, bool):
            raise ValueError(f"'{dotted_key}' phải là số thực.")
        try:
            raw_fv = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"'{dotted_key}' phải là số hợp lệ.") from exc
        if not math.isfinite(raw_fv):
            raise ValueError(
                f"'{dotted_key}' phải là số hữu hạn hợp lệ (không được là NaN hoặc vô cực)."
            )
        fv = round(raw_fv, 4)
        if "min" in rule and fv < rule["min"]:
            raise ValueError(f"'{dotted_key}' phải >= {rule['min']}.")
        if "max" in rule and fv > rule["max"]:
            raise ValueError(f"'{dotted_key}' phải <= {rule['max']}.")
        return fv
    if kind == "str":
        sv = str(value if value is not None else "").strip()
        if "min_len" in rule and len(sv) < rule["min_len"]:
            raise ValueError(
                f"'{dotted_key}' phải dài ít nhất {rule['min_len']} ký tự."
            )
        if "max_len" in rule and len(sv) > rule["max_len"]:
            raise ValueError(f"'{dotted_key}' không vượt quá {rule['max_len']} ký tự.")
        return sv
    if kind == "auto_reply_rules":
        return normalize_auto_reply_rules(
            value, max_items=int(rule.get("max_items", MAX_AUTO_REPLY_RULES))
        )

    raise ValueError(f"Kiểu cấu hình chưa hỗ trợ: {kind}")


def _sync_globals() -> None:
    for key, value in RUNTIME_SETTINGS.items():
        globals()[key] = value


def load_settings() -> dict[str, Any]:
    global RUNTIME_SETTINGS
    with _CONFIG_LOCK:
        stored_settings: dict[str, Any] = {}
        if CONFIG_FILE.exists():
            try:
                with CONFIG_FILE.open("r", encoding="utf-8") as file:
                    loaded = json.load(file)
                    if isinstance(loaded, dict):
                        stored_settings = loaded
            except Exception:
                stored_settings = {}

        RUNTIME_SETTINGS = deep_merge(DEFAULT_SETTINGS, stored_settings)
        _sync_globals()
        return deepcopy(RUNTIME_SETTINGS)


def save_settings() -> None:
    with _CONFIG_LOCK:
        CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp_file = CONFIG_FILE.with_suffix(".json.tmp")
        with tmp_file.open("w", encoding="utf-8") as file:
            json.dump(
                RUNTIME_SETTINGS, file, indent=4, ensure_ascii=False, allow_nan=False
            )
        os.replace(tmp_file, CONFIG_FILE)


def get_setting(key: str, default: Any = None) -> Any:
    with _CONFIG_LOCK:
        return deepcopy(RUNTIME_SETTINGS.get(key, default))


def get_nested(dotted_key: str, default: Any = None) -> Any:
    with _CONFIG_LOCK:
        cur: Any = RUNTIME_SETTINGS
        for part in dotted_key.split("."):
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                return default
        return deepcopy(cur)


def is_feature_enabled(feature: str, default: bool = True) -> bool:
    val = get_nested(f"FEATURE_FLAGS.{feature}", default)
    return bool(val)


def check_economy_channel_access(channel: Any) -> str | None:
    """Validate whether Economy slash commands are allowed in `channel`.

    Rules:
    - `ECONOMY_CONFIG.blocked_channel_ids` always takes precedence (including threads under a blocked parent).
    - When `ECONOMY_CONFIG.allowed_channel_ids` is empty (default), all non-blocked channels are permitted.
    - When `ECONOMY_CONFIG.allowed_channel_ids` is non-empty, only listed channels (or threads under an allowed
      parent channel) are permitted.
    Returns `None` if allowed, or a Vietnamese error message string if rejected.
    """
    if channel is None:
        return None
    raw_cid = channel if isinstance(channel, int) else getattr(channel, "id", None)
    if not raw_cid:
        return None
    try:
        ch_id = int(raw_cid)
    except (TypeError, ValueError):
        return None

    raw_pid = None if isinstance(channel, int) else getattr(channel, "parent_id", None)
    try:
        parent_id = int(raw_pid) if raw_pid else 0
    except (TypeError, ValueError):
        parent_id = 0

    eco_cfg = get_setting("ECONOMY_CONFIG", {}) or {}
    allowed = [int(x) for x in (eco_cfg.get("allowed_channel_ids") or []) if x]
    blocked_set = {int(x) for x in (eco_cfg.get("blocked_channel_ids") or []) if x}
    effective_allowed = [cid for cid in allowed if cid not in blocked_set]

    def _fmt_allowed_list() -> str:
        mentions = ", ".join(f"<#{cid}>" for cid in effective_allowed[:5])
        extra = (
            f" (+{len(effective_allowed) - 5} kênh khác)"
            if len(effective_allowed) > 5
            else ""
        )
        return f"{mentions}{extra}"

    if ch_id in blocked_set or (parent_id and parent_id in blocked_set):
        hint = (
            f" Bạn có thể dùng lệnh tại: {_fmt_allowed_list()}."
            if effective_allowed
            else ""
        )
        return f"Kênh này không được phép sử dụng lệnh Economy.{hint}"

    if allowed:
        allowed_set = set(allowed)
        if ch_id not in allowed_set and (not parent_id or parent_id not in allowed_set):
            if effective_allowed:
                return f"Lệnh Economy chỉ được phép sử dụng tại các kênh: {_fmt_allowed_list()}."
            return "Hiện không có kênh nào được mở để sử dụng lệnh Economy."

    return None


def set_setting(key: str, value: Any) -> None:
    with _CONFIG_LOCK:
        RUNTIME_SETTINGS[key] = deepcopy(value)
        _sync_globals()
        save_settings()


def set_nested(
    dotted_key: str, value: Any, *, validate: bool = True
) -> tuple[Any, Any]:
    """Set a dotted config path, persist atomically, and return (old_value, new_value)."""
    with _CONFIG_LOCK:
        coerced = (
            validate_setting_value(dotted_key, value) if validate else deepcopy(value)
        )
        parts = dotted_key.split(".")
        cur: Any = RUNTIME_SETTINGS
        for part in parts[:-1]:
            if not isinstance(cur, dict) or part not in cur:
                raise ValueError(f"Không tìm thấy nhánh cấu hình '{dotted_key}'.")
            cur = cur[part]
        leaf = parts[-1]
        if not isinstance(cur, dict) or leaf not in cur:
            raise ValueError(f"Không tìm thấy khóa cấu hình '{dotted_key}'.")
        old_val = deepcopy(cur[leaf])
        cur[leaf] = coerced
        try:
            _validate_cross_field_invariants(RUNTIME_SETTINGS)
        except Exception:
            cur[leaf] = old_val
            raise
        _sync_globals()
        save_settings()
        return old_val, deepcopy(coerced)


def _flatten_patch(patch: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    """Flatten nested dict patches into dotted keys matching CONFIG_VALIDATION_RULES."""
    flat: dict[str, Any] = {}
    for key, val in patch.items():
        dotted = f"{prefix}.{key}" if prefix else key
        if dotted in CONFIG_VALIDATION_RULES:
            flat[dotted] = val
        elif isinstance(val, dict):
            flat.update(_flatten_patch(val, dotted))
        else:
            flat[dotted] = val
    return flat


def _validate_cross_field_invariants(settings: dict[str, Any]) -> None:
    eco = settings.get("ECONOMY_CONFIG", {})
    if eco.get("msg_reward_min", 0) > eco.get("msg_reward_max", 0):
        raise ValueError(
            "ECONOMY_CONFIG.msg_reward_min không được lớn hơn msg_reward_max."
        )
    if eco.get("work_min", 0) > eco.get("work_max", 0):
        raise ValueError("ECONOMY_CONFIG.work_min không được lớn hơn work_max.")
    if eco.get("rob_steal_min_pct", 0) > eco.get("rob_steal_max_pct", 0):
        raise ValueError(
            "ECONOMY_CONFIG.rob_steal_min_pct không được lớn hơn rob_steal_max_pct."
        )
    casino = settings.get("CASINO_CONFIG", {})
    if casino.get("min_bet", 1) > casino.get("max_bet", 1):
        raise ValueError("CASINO_CONFIG.min_bet không được lớn hơn max_bet.")
    if casino.get("min_bet", 1) > casino.get("pvp_max_bet", 1):
        raise ValueError("CASINO_CONFIG.min_bet không được lớn hơn pvp_max_bet.")
    pathway = settings.get("PATHWAY_CONFIG", {})
    if pathway.get("digestion_gain_min", 1) > pathway.get("digestion_gain_max", 1):
        raise ValueError(
            "PATHWAY_CONFIG.digestion_gain_min không được lớn hơn digestion_gain_max."
        )
    cccd = settings.get("CCCD_CONFIG", {})
    if cccd.get("min_due_seconds", 60) > cccd.get("max_due_seconds", 300):
        raise ValueError(
            "CCCD_CONFIG.min_due_seconds không được lớn hơn max_due_seconds."
        )
    story = settings.get("STORY_CONFIG", {})
    if story:
        story_defaults = DEFAULT_SETTINGS["STORY_CONFIG"]
        for prefix in (
            "mines_k",
            "work_daily",
            "work_high_roll_streak",
            "lie_eater_wr",
            "pve_win_pct",
            "pve_win_cap",
            "work_bonus_pct",
            "work_cd_flat_min",
            "lie_eater_save_pct",
            "lie_eater_save_cap",
            "daily_casino_cap",
        ):
            vals = [
                int(story.get(f"{prefix}_t{tier}", story_defaults[f"{prefix}_t{tier}"]))
                for tier in (1, 2, 3, 4)
            ]
            if not (vals[0] <= vals[1] <= vals[2] <= vals[3]):
                raise ValueError(
                    f"STORY_CONFIG.{prefix}_t1..t4 phải tăng dần hoặc bằng nhau (t1 <= t2 <= t3 <= t4)."
                )
        for prefix in ("bj_nbj_streak", "bj_cashback_pct", "bj_cashback_cap"):
            v2 = int(story.get(f"{prefix}_t2", story_defaults[f"{prefix}_t2"]))
            v4 = int(story.get(f"{prefix}_t4", story_defaults[f"{prefix}_t4"]))
            if v2 > v4:
                raise ValueError(
                    f"STORY_CONFIG.{prefix}_t2 không được lớn hơn {prefix}_t4."
                )
    pet = settings.get("PET_CONFIG", {})
    total_rate = (
        float(pet.get("rate_common", 58.9))
        + float(pet.get("rate_rare", 30.0))
        + float(pet.get("rate_epic", 10.0))
        + float(pet.get("rate_legendary", 1.0))
        + float(pet.get("rate_mythic", 0.1))
    )
    if not math.isfinite(total_rate) or abs(total_rate - 100.0) > 0.05:
        raise ValueError(
            f"Tổng 5 tỉ lệ rơi trong PET_CONFIG phải bằng đúng 100.0% (hiện tại: {total_rate:.2f}%)."
        )
    if int(pet.get("pity_epic", 15)) > int(pet.get("pity_legendary", 80)):
        raise ValueError("PET_CONFIG.pity_epic không được lớn hơn pity_legendary.")
    if int(pet.get("pity_legendary", 80)) > int(pet.get("pity_mythic", 400)):
        raise ValueError("PET_CONFIG.pity_legendary không được lớn hơn pity_mythic.")


def update_config_patch(patch: dict[str, Any]) -> list[dict[str, Any]]:
    """Validate and atomically apply a nested or dotted-key config patch.

    Returns a list of changes: [{"key": ..., "old": ..., "new": ...}].
    """
    if not isinstance(patch, dict):
        raise ValueError("Payload cấu hình phải là JSON object.")

    flat = _flatten_patch(patch)
    if not flat:
        return []

    with _CONFIG_LOCK:
        candidate = deepcopy(RUNTIME_SETTINGS)
        changes: list[dict[str, Any]] = []

        for dotted_key, raw_val in flat.items():
            coerced = validate_setting_value(dotted_key, raw_val)
            parts = dotted_key.split(".")
            cur: Any = candidate
            for part in parts[:-1]:
                if not isinstance(cur, dict) or part not in cur:
                    raise ValueError(f"Không tìm thấy nhánh cấu hình '{dotted_key}'.")
                cur = cur[part]
            leaf = parts[-1]
            old_val = deepcopy(cur[leaf])
            if old_val != coerced:
                cur[leaf] = coerced
                changes.append(
                    {"key": dotted_key, "old": old_val, "new": deepcopy(coerced)}
                )

        _validate_cross_field_invariants(candidate)

        if changes:
            RUNTIME_SETTINGS.clear()
            RUNTIME_SETTINGS.update(candidate)
            _sync_globals()
            save_settings()

        return changes


def get_editable_config() -> dict[str, Any]:
    """Return a deep copy of all runtime settings excluding read-only file paths."""
    with _CONFIG_LOCK:
        return {
            key: deepcopy(val)
            for key, val in RUNTIME_SETTINGS.items()
            if key not in NON_EDITABLE_KEYS
        }


def get_web_safe_config(source: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return editable config with 64-bit Snowflake IDs serialized as strings for lossless JS JSON."""
    data = (
        {
            key: deepcopy(val)
            for key, val in source.items()
            if key not in NON_EDITABLE_KEYS
        }
        if source is not None
        else get_editable_config()
    )
    for dotted_key, rule in CONFIG_VALIDATION_RULES.items():
        kind = rule.get("type")
        if kind not in ("id", "id_list", "auto_reply_rules"):
            continue
        parts = dotted_key.split(".")
        cur: Any = data
        for part in parts[:-1]:
            if not isinstance(cur, dict) or part not in cur:
                cur = None
                break
            cur = cur[part]
        if cur is None or not isinstance(cur, dict) or parts[-1] not in cur:
            continue
        leaf = parts[-1]
        val = cur[leaf]
        if kind == "id":
            cur[leaf] = str(val or 0)
        elif kind == "id_list":
            cur[leaf] = [str(x) for x in (val or []) if x]
        else:
            cur[leaf] = serialize_auto_reply_rules_web(val)
    return data


def reset_setting(key: str | None = None) -> list[dict[str, Any]]:
    """Reset the entire config or a single top-level/dotted key back to DEFAULT_SETTINGS."""
    global RUNTIME_SETTINGS
    with _CONFIG_LOCK:
        changes: list[dict[str, Any]] = []
        if key is None:
            old_snapshot = get_editable_config()
            RUNTIME_SETTINGS = deepcopy(DEFAULT_SETTINGS)
            new_snapshot = get_editable_config()
            for k in new_snapshot:
                if old_snapshot.get(k) != new_snapshot[k]:
                    changes.append(
                        {"key": k, "old": old_snapshot.get(k), "new": new_snapshot[k]}
                    )
        else:
            parts = key.split(".")
            if parts[0] in NON_EDITABLE_KEYS:
                raise ValueError(f"Không thể reset khóa hệ thống '{key}'.")
            default_cur: Any = DEFAULT_SETTINGS
            runtime_cur: Any = RUNTIME_SETTINGS
            for part in parts[:-1]:
                if part not in default_cur or not isinstance(default_cur[part], dict):
                    raise ValueError(f"Không tồn tại cấu hình '{key}'.")
                default_cur = default_cur[part]
                runtime_cur = runtime_cur[part]
            leaf = parts[-1]
            if leaf not in default_cur:
                raise ValueError(f"Không tồn tại cấu hình '{key}'.")
            old_val = deepcopy(runtime_cur[leaf])
            new_val = deepcopy(default_cur[leaf])
            if old_val != new_val:
                runtime_cur[leaf] = new_val
                changes.append({"key": key, "old": old_val, "new": new_val})

        _sync_globals()
        save_settings()
        return changes


load_settings()
