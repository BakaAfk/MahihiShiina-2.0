"""ACID SQLite Economy & Casino Ledger store (data/economy.db).

All mutating operations execute inside `BEGIN IMMEDIATE` transactions under a lock
so concurrent Discord commands, buttons, or web admin requests can never double-spend
or leave negative balances.

Domain persistence methods are organized into cohesive mixins under
`utils/economy_mixins/` and composed on `EconomyDB` sharing one `_lock` and
one WAL SQLite transaction boundary.
"""

from __future__ import annotations

import json
import random
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import config
from utils.economy_mixins import (
    CasinoMixin,
    CccdMixin,
    CultivationMixin,
    PathwayMixin,
    PetsMixin,
    ShopMixin,
    StoriesMixin,
)
from utils.economy_mixins.common import (
    DEFAULT_SHOP_CATALOG,
    LEGACY_DEFAULT_SHOP_DESCRIPTIONS,
    REMINDER_COLUMNS,
    SPECIAL_MUTE_DURATION_SEC,
    SPECIAL_MUTE_TARGET_ID,
    VN_TZ,
    CooldownError,
    EconomyError,
    InsufficientFundsError,
    ShopError,
    command_cooldown_seconds,
    compute_effective_bank_cap,
    compute_effective_cooldown,
    currency_name,
    currency_symbol,
    fmt_coins,
)
from utils.story_data import resolve_story_tier

# Retain stdlib module reference for callers/tests patching `utils.economy_db.secrets.*`.
_SECRETS_MODULE = secrets

__all__ = [
    "DEFAULT_SHOP_CATALOG",
    "LEGACY_DEFAULT_SHOP_DESCRIPTIONS",
    "REMINDER_COLUMNS",
    "SPECIAL_MUTE_DURATION_SEC",
    "SPECIAL_MUTE_TARGET_ID",
    "VN_TZ",
    "CooldownError",
    "EconomyDB",
    "EconomyError",
    "InsufficientFundsError",
    "ShopError",
    "command_cooldown_seconds",
    "compute_effective_bank_cap",
    "compute_effective_cooldown",
    "currency_name",
    "currency_symbol",
    "fmt_coins",
    "get_economy_db",
]


class EconomyDB(
    CasinoMixin,
    ShopMixin,
    CultivationMixin,
    CccdMixin,
    PathwayMixin,
    StoriesMixin,
    PetsMixin,
):
    def __init__(self, db_path: str | Path | None = None):
        self.db_path = Path(
            db_path or getattr(config, "ECONOMY_DB_FILE", "data/economy.db")
        )
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._mod_cache: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
        self._init_schema()
        self._init_companions()
        self._init_pathway_progress()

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

                CREATE TABLE IF NOT EXISTS food_purchases(
                    guild_id TEXT NOT NULL,user_id TEXT NOT NULL,food TEXT NOT NULL,day TEXT NOT NULL,
                    quantity INTEGER NOT NULL,PRIMARY KEY(guild_id,user_id,food)
                );
                CREATE TABLE IF NOT EXISTS work_cooldowns(
                    guild_id TEXT NOT NULL,user_id TEXT NOT NULL,day TEXT NOT NULL,
                    stacks INTEGER NOT NULL,doubled INTEGER NOT NULL,PRIMARY KEY(guild_id,user_id)
                );
                CREATE TABLE IF NOT EXISTS work_groups(
                    guild_id TEXT NOT NULL,user_id TEXT NOT NULL,group_id TEXT NOT NULL,
                    expires_at INTEGER NOT NULL,PRIMARY KEY(guild_id,user_id)
                );
                CREATE INDEX IF NOT EXISTS idx_work_groups ON work_groups(guild_id,group_id);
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

                """
            )
            # Safe schema migration for existing DBs
            us_cols = {
                r["name"]
                for r in conn.execute("PRAGMA table_info(user_stories)").fetchall()
            }
            if "tier" not in us_cols:
                self._migrate_v2_user_stories_to_v1_locked(conn, us_cols)
            w_cols = {
                r["name"] for r in conn.execute("PRAGMA table_info(wallets)").fetchall()
            }
            cultivation_columns = {
                r["name"] for r in conn.execute("PRAGMA table_info(user_cultivation)")
            }
            for column in ("sub_realm", "realm_stones"):
                if column not in cultivation_columns:
                    conn.execute(
                        f"ALTER TABLE user_cultivation ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0"
                    )
            if "last_deposit_ts" not in w_cols:
                conn.execute(
                    "ALTER TABLE wallets ADD COLUMN last_deposit_ts INTEGER NOT NULL DEFAULT 0"
                )
            if "last_bank_withdraw_ts" not in w_cols:
                conn.execute(
                    "ALTER TABLE wallets ADD COLUMN last_bank_withdraw_ts INTEGER NOT NULL DEFAULT 0"
                )
            if "last_tromcccd_ts" not in w_cols:
                conn.execute(
                    "ALTER TABLE wallets ADD COLUMN last_tromcccd_ts INTEGER NOT NULL DEFAULT 0"
                )
            if "cccd_alias" not in w_cols:
                conn.execute("ALTER TABLE wallets ADD COLUMN cccd_alias TEXT")
            if "last_alias_ts" not in w_cols:
                conn.execute(
                    "ALTER TABLE wallets ADD COLUMN last_alias_ts INTEGER NOT NULL DEFAULT 0"
                )
            cccd_cols = {
                r["name"]
                for r in conn.execute("PRAGMA table_info(cccd_loans)").fetchall()
            }
            if "lender_id" not in cccd_cols:
                conn.execute("ALTER TABLE cccd_loans ADD COLUMN lender_id TEXT")
            if "loan_kind" not in cccd_cols:
                conn.execute(
                    "ALTER TABLE cccd_loans ADD COLUMN loan_kind TEXT NOT NULL DEFAULT 'house'"
                )
            cols = {
                r["name"]
                for r in conn.execute("PRAGMA table_info(shop_items)").fetchall()
            }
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
    def _sync_legacy_default_shop_descriptions(
        conn: sqlite3.Connection, guild_id: str | None = None
    ) -> None:
        """Update untouched legacy default descriptions to current defaults while preserving admin edits."""
        current_defaults = {
            entry["effect_code"]: entry["description"] for entry in DEFAULT_SHOP_CATALOG
        }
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

    def _ensure_wallet_row(
        self, conn: sqlite3.Connection, gid: str, uid: str, now: int
    ) -> sqlite3.Row:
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
            (
                gid,
                uid,
                int(delta),
                int(balance_after),
                tx_type,
                source,
                counterparty_id,
                meta_str,
                now,
            ),
        )
        return int(cur.lastrowid or 0)

    @staticmethod
    def _row_to_wallet(
        row: sqlite3.Row | None, guild_id: str, user_id: str
    ) -> dict[str, Any]:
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
            "last_bank_withdraw_ts": int(row["last_bank_withdraw_ts"])
            if "last_bank_withdraw_ts" in keys
            else 0,
        }

    def get_reminders(self, guild_id: int, user_id: int) -> set[str]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT command FROM cooldown_reminders WHERE guild_id = ? AND user_id = ?",
                (str(guild_id), str(user_id)),
            )
            return {row["command"] for row in rows}

    def set_reminder(
        self, guild_id: int, user_id: int, command: str, enabled: bool
    ) -> None:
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
                f"SELECT {column} FROM wallets WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
            last = int(row[column]) if row else 0
            mods = {}
            story_mods = None
            if last and command != "id steal":
                if config.is_feature_enabled("cultivation", True):
                    mods = self._compute_modifiers_locked(conn, gid, uid, now)
                if command == "work" and config.is_feature_enabled("stories", True):
                    story_mods = self._get_story_modifiers_locked(conn, gid, uid)
            seen = (
                last
                if last + command_cooldown_seconds(command, mods, story_mods=story_mods)
                <= now
                else 0
            )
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
                    if (
                        last
                        + command_cooldown_seconds(command, mods, story_mods=story_mods)
                        <= now
                    ):
                        due.append((int(gid), int(uid), command, last))
        return due

    def claim_reminder(
        self, guild_id: int, user_id: int, command: str, last: int
    ) -> bool:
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
                    counterparty_id=str(counterparty_id)
                    if counterparty_id is not None
                    else None,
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
                    counterparty_id=str(counterparty_id)
                    if counterparty_id is not None
                    else None,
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
            garnish = self._apply_cccd_garnish_locked(
                conn, gid, tid, received, new_r_bal, now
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
            last_wd = (
                int(row["last_bank_withdraw_ts"])
                if "last_bank_withdraw_ts" in keys
                else 0
            )

            fee = 0
            received = amt
            eff_fee_pct = 0
            next_wd_ts = 0

            if direction == "deposit":
                if bal < amt:
                    raise InsufficientFundsError(
                        bal, amt, f"Ví không đủ tiền để gửi (hiện có {bal:,})."
                    )
                cap = compute_effective_bank_cap(
                    bal + bank,
                    max_bank_balance=max_bank,
                    max_bank_pct=max_bank_pct,
                    safe_floor=safe_floor,
                )
                if cap > 0:
                    remaining = max(0, cap - bank)
                    if remaining <= 0:
                        pct_hint = (
                            f" ({int(max_bank_pct)}% tổng tài sản)"
                            if int(max_bank_pct or 0) > 0
                            else ""
                        )
                        raise EconomyError(
                            f"Ngân hàng của bạn đã đạt mức tối đa ({cap:,}{pct_hint}). Không thể gửi thêm!"
                        )
                    if bank + amt > cap:
                        pct_hint = (
                            f" ({int(max_bank_pct)}% tổng tài sản)"
                            if int(max_bank_pct or 0) > 0
                            else ""
                        )
                        raise EconomyError(
                            f"Số tiền gửi vượt quá giới hạn Ngân hàng ({cap:,}{pct_hint}). Bạn chỉ có thể gửi thêm tối đa {remaining:,}."
                        )
                new_bal = bal - amt
                new_bank = bank + amt
                conn.execute(
                    "UPDATE wallets SET last_deposit_ts=? WHERE guild_id=? AND user_id=?",
                    (now, gid, uid),
                )
                new_wd_ts = last_wd
            elif direction == "withdraw":
                wd_cd = max(0, int(withdraw_cooldown_sec or 0))
                if wd_cd > 0 and last_wd > 0 and (now - last_wd) < wd_cd:
                    raise CooldownError(wd_cd - (now - last_wd))
                if bank < amt:
                    raise InsufficientFundsError(
                        bank, amt, f"Ngân hàng không đủ tiền để rút (hiện có {bank:,})."
                    )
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
                meta={
                    "bank_after": new_bank,
                    "gross": amt,
                    "fee": fee,
                    "fee_pct": eff_fee_pct,
                }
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
                tomorrow_vn = (now_vn + timedelta(days=1)).replace(
                    hour=0, minute=0, second=0, microsecond=0
                )
                rem = max(60, int((tomorrow_vn - now_vn).total_seconds()))
                raise CooldownError(
                    rem,
                    "Bạn đã nhận thưởng `/daily` hôm nay rồi! Hãy quay lại vào ngày mai.",
                )

            prev_streak = int(row["daily_streak"])
            freeze_used = False
            if last_date == yesterday_str:
                new_streak = prev_streak + 1
            elif last_date == two_days_ago_str and prev_streak > 0:
                if (
                    self._consume_inventory_by_effect_locked(
                        conn, gid, uid, "streak_freeze"
                    )
                    is not None
                ):
                    new_streak = prev_streak + 1
                    freeze_used = True
                else:
                    new_streak = 1
            else:
                new_streak = 1

            raw_reward = int(base) + (new_streak - 1) * int(streak_bonus)
            reward = (
                min(int(streak_cap), raw_reward) if int(streak_cap) > 0 else raw_reward
            )
            interest = 0
            if (
                config.is_feature_enabled("cultivation", True)
                and 0 < int(row["last_deposit_ts"]) <= now - 86400
                and self._compute_modifiers_locked(conn, gid, uid, now).get(
                    "bank_interest"
                )
            ):
                interest = min(5000, int(row["bank"]) // 50)
            reward = max(1, reward) + interest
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
                meta={
                    "streak": new_streak,
                    "date": today_str,
                    "freeze_used": freeze_used,
                    "interest": interest,
                },
                now=now,
            )
            garnish = self._apply_cccd_garnish_locked(
                conn, gid, uid, reward, new_bal, now
            )
            pet_lv = self._add_equipped_pet_exp_locked(
                conn, gid, uid, int(config.get_nested("PET_CONFIG.exp_daily", 15)), now
            )
            return {
                "reward": reward,
                "streak": new_streak,
                "interest": interest,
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
        path_pet_pct: float | None = None,
    ) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        cd = max(60, int(cooldown_sec))

        with self._lock, self._connect(write=True) as conn:
            row = self._ensure_wallet_row(conn, gid, uid, now)
            apply_cultivation = path_pet_pct is not None and config.is_feature_enabled(
                "cultivation", True
            )
            if apply_cultivation:
                mods = self._compute_modifiers_locked(conn, gid, uid, now)
                stories = (
                    self._get_story_modifiers_locked(conn, gid, uid)
                    if config.is_feature_enabled("stories", True)
                    else None
                )
                cd = command_cooldown_seconds("work", mods, stories)
            last_ts = int(row["last_work_ts"])
            if last_ts > 0 and (now - last_ts) < cd:
                raise CooldownError(cd - (now - last_ts))

            amt = max(1, int(reward))
            eff_raw = int(raw_reward) if raw_reward is not None else amt
            members = self._work_group_locked(conn, gid, uid, now)
            if path_pet_pct is not None:
                if members:
                    path_pet_pct += 30
                amt = self._work_amount_locked(
                    conn, gid, uid, now, eff_raw, int(row["balance"]), path_pet_pct
                )
            if members:
                amt = self._share_work_locked(conn, gid, uid, now, members, amt)
            if apply_cultivation:
                cd = self._advance_work_cd_locked(conn, gid, uid, now, mods, stories)
            worked_at = 0 if self._refund_action_locked(conn, gid, uid) else now
            new_bal = int(row["balance"]) + amt
            conn.execute(
                """
                UPDATE wallets
                SET balance = ?, total_earned_activity = total_earned_activity + ?,
                    last_work_ts = ?, updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (new_bal, amt, worked_at, now, gid, uid),
            )
            self._insert_tx(
                conn,
                gid=gid,
                uid=uid,
                delta=amt,
                balance_after=new_bal,
                tx_type="work",
                source="work",
                meta={"job": job_title, "raw_reward": eff_raw},
                now=now,
            )
            garnish = self._apply_cccd_garnish_locked(conn, gid, uid, amt, new_bal, now)

            story_unlocks: list[dict[str, Any]] = []
            daily_work_count = 0
            work_high_roll_streak = 0
            if config.is_feature_enabled("stories", True):
                story_cfg = self._story_cfg()
                p_row = self._ensure_story_progress_row_locked(conn, gid, uid, now)
                daily_work_count = int(p_row["daily_work_count"]) + 1
                hr_threshold = self._story_cfg_int(
                    story_cfg, "work_high_roll_threshold"
                )
                if eff_raw >= hr_threshold:
                    work_high_roll_streak = int(p_row["work_high_roll_streak"]) + 1
                else:
                    work_high_roll_streak = 0
                best_hr_streak = max(
                    int(p_row["best_work_high_roll_streak"]), work_high_roll_streak
                )
                conn.execute(
                    """
                    UPDATE user_story_progress
                    SET daily_work_count = ?, work_high_roll_streak = ?, best_work_high_roll_streak = ?, updated_at = ?
                    WHERE guild_id = ? AND user_id = ?
                    """,
                    (
                        daily_work_count,
                        work_high_roll_streak,
                        best_hr_streak,
                        now,
                        gid,
                        uid,
                    ),
                )
                ind_tier = resolve_story_tier(
                    "industrial_revolution", daily_work_count, story_cfg
                )
                u_ind = self._try_unlock_story_locked(
                    conn, gid, uid, "industrial_revolution", ind_tier, story_cfg, now
                )
                if u_ind is not None:
                    story_unlocks.append(u_ind)
                punch_tier = resolve_story_tier(
                    "mystic_punch", work_high_roll_streak, story_cfg
                )
                u_punch = self._try_unlock_story_locked(
                    conn, gid, uid, "mystic_punch", punch_tier, story_cfg, now
                )
                if amt >= 1700:
                    shock = self._try_unlock_story_locked(
                        conn, gid, uid, "world_shock", 5, story_cfg, now
                    )
                    if shock:
                        story_unlocks.append(shock)
                if u_punch is not None:
                    story_unlocks.append(u_punch)

            return {
                "reward": amt,
                "balance": garnish["balance_after"],
                "shared_with": members,
                "next_work_ts": now + cd if worked_at else now,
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
            if t_bal < int(min_target_wallet):
                raise EconomyError(
                    f"Mục tiêu chỉ có {t_bal:,} trong ví (cần tối thiểu {int(min_target_wallet):,}). "
                    "Tiền trong ngân hàng không thể bị cướp!"
                )

            robbed_at = 0 if self._refund_action_locked(conn, gid, rid) else now
            defense = 0
            counter = 100
            if config.is_feature_enabled("cultivation", True):
                attacker = self._compute_modifiers_locked(conn, gid, rid, now)
                if attacker.get("peaceful"):
                    raise EconomyError("Công dân mẫu mực không thể cướp.")
                if attacker.get("outlaw"):
                    steal_pct += 10
                defender = self._compute_modifiers_locked(conn, gid, tid, now)
                defense = int(defender["rob_defense_reduce_pct"])
                if defender.get("throne"):
                    defense += 30
                    counter = 130

            # Auto-trigger Rob Shield if target owns one (configurable block chance, default 70% in runtime)
            shield_broken = False
            shield_item = self._consume_inventory_by_effect_locked(
                conn, gid, tid, "rob_shield"
            )
            if shield_item is not None:
                if r.random() < float(shield_block_chance):
                    shield_kept = False
                    rem_qty = shield_item["remaining_qty"]
                    eff_fine_pct = min(90, max(1, round(int(fine_pct) * 1.5)))
                    fine = max(1, (r_bal * eff_fine_pct) // 100) if r_bal > 0 else 0
                    fine = min(round(fine * counter / 100), r_bal)
                    new_r_bal = r_bal - fine
                    new_t_bal = t_bal + fine
                    conn.execute(
                        "UPDATE wallets SET balance = ?, last_rob_ts = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                        (new_r_bal, robbed_at, now, gid, rid),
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
                    return {
                        "success": False,
                        "shield_triggered": True,
                        "shield_broken": False,
                        "shield_kept": shield_kept,
                        "shield_remaining": rem_qty,
                        "amount": fine,
                        "robber_balance": new_r_bal,
                        "target_balance": new_t_bal,
                        "next_rob_ts": now + cd if robbed_at else now,
                    }
                shield_broken = True

            if success:
                stolen = max(1, (t_bal * int(steal_pct)) // 100)
                defense = min(70, defense)
                stolen = max(1, round(stolen * (100 - defense) / 100))
                stolen = min(stolen, t_bal)
                new_r_bal = r_bal + stolen
                new_t_bal = t_bal - stolen
                conn.execute(
                    "UPDATE wallets SET balance = ?, last_rob_ts = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (new_r_bal, robbed_at, now, gid, rid),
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
                return {
                    "success": True,
                    "shield_triggered": False,
                    "shield_broken": shield_broken,
                    "amount": stolen,
                    "robber_balance": new_r_bal,
                    "target_balance": new_t_bal,
                    "next_rob_ts": now + cd if robbed_at else now,
                }
            else:
                fine = max(1, (r_bal * int(fine_pct)) // 100) if r_bal > 0 else 0
                fine = min(round(fine * counter / 100), r_bal)
                new_r_bal = r_bal - fine
                new_t_bal = t_bal + fine
                conn.execute(
                    "UPDATE wallets SET balance = ?, last_rob_ts = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (new_r_bal, robbed_at, now, gid, rid),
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
                        meta={"fine_pct": fine_pct},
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
                        meta={"fine_pct": fine_pct},
                        now=now,
                    )
                return {
                    "success": False,
                    "shield_triggered": False,
                    "shield_broken": shield_broken,
                    "amount": fine,
                    "robber_balance": new_r_bal,
                    "target_balance": new_t_bal,
                    "next_rob_ts": now + cd if robbed_at else now,
                }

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
            total = int(
                conn.execute(
                    f"SELECT COUNT(*) FROM transactions WHERE {where}", params
                ).fetchone()[0]
            )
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


_ECON_DB_INSTANCE: EconomyDB | None = None
_ECON_DB_LOCK = threading.Lock()


def get_economy_db() -> EconomyDB:
    global _ECON_DB_INSTANCE
    with _ECON_DB_LOCK:
        if _ECON_DB_INSTANCE is None:
            _ECON_DB_INSTANCE = EconomyDB()
        return _ECON_DB_INSTANCE
