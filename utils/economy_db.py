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
import sqlite3
import threading
import time
from typing import Any

import config

VN_TZ = timezone(timedelta(hours=7))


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


class EconomyDB:
    def __init__(self, db_path: str | Path | None = None):
        self.db_path = Path(db_path or getattr(config, "ECONOMY_DB_FILE", "data/economy.db"))
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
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
                """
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
            }
        bal = int(row["balance"])
        bank = int(row["bank"])
        played = int(row["games_played"])
        won_cnt = int(row["games_won"])
        total_won = int(row["total_won"])
        total_wagered = int(row["total_wagered"])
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
        }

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
            return {
                "amount": amt,
                "tax": tax,
                "received": received,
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

            if direction == "deposit":
                if bal < amt:
                    raise InsufficientFundsError(bal, amt, f"Ví không đủ tiền để gửi (hiện có {bal:,}).")
                new_bal = bal - amt
                new_bank = bank + amt
            elif direction == "withdraw":
                if bank < amt:
                    raise InsufficientFundsError(bank, amt, f"Ngân hàng không đủ tiền để rút (hiện có {bank:,}).")
                new_bal = bal + amt
                new_bank = bank - amt
            else:
                raise ValueError("direction phải là 'deposit' hoặc 'withdraw'.")

            conn.execute(
                "UPDATE wallets SET balance = ?, bank = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (new_bal, new_bank, now, gid, uid),
            )
            self._insert_tx(
                conn,
                gid=gid,
                uid=uid,
                delta=-amt if direction == "deposit" else amt,
                balance_after=new_bal,
                tx_type=f"bank_{direction}",
                source="bank",
                meta={"bank_after": new_bank},
                now=now,
            )
            updated = conn.execute(
                "SELECT * FROM wallets WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
            return self._row_to_wallet(updated, gid, uid)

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
        yesterday_str = (date.fromisoformat(today_str) - timedelta(days=1)).isoformat()

        with self._lock, self._connect(write=True) as conn:
            row = self._ensure_wallet_row(conn, gid, uid, now)
            last_date = row["last_daily_date"]
            if last_date == today_str:
                # Seconds until next midnight GMT+7
                tomorrow_vn = (now_vn + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
                rem = max(60, int((tomorrow_vn - now_vn).total_seconds()))
                raise CooldownError(rem, "Bạn đã nhận thưởng `/daily` hôm nay rồi! Hãy quay lại vào ngày mai.")

            prev_streak = int(row["daily_streak"])
            new_streak = (prev_streak + 1) if last_date == yesterday_str else 1
            raw_reward = int(base) + (new_streak - 1) * int(streak_bonus)
            reward = min(int(streak_cap), raw_reward) if int(streak_cap) > 0 else raw_reward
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
                meta={"streak": new_streak, "date": today_str},
                now=now,
            )
            return {
                "reward": reward,
                "streak": new_streak,
                "balance": new_bal,
                "date": today_str,
            }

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
            return {"reward": amt, "balance": new_bal, "next_work_ts": now + cd}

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
    ) -> dict[str, Any]:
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

            if success:
                stolen = max(1, (t_bal * int(steal_pct)) // 100)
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
                return {
                    "success": True,
                    "amount": stolen,
                    "robber_balance": new_r_bal,
                    "target_balance": new_t_bal,
                }
            else:
                fine = max(1, (r_bal * int(fine_pct)) // 100) if r_bal > 0 else 0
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
                    "amount": fine,
                    "robber_balance": new_r_bal,
                    "target_balance": new_t_bal,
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
                return self.get_wallet(gid, uid)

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
            updated = conn.execute(
                "SELECT * FROM wallets WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
            return self._row_to_wallet(updated, gid, uid)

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
            return {
                "match_id": match_id,
                "bet": amt,
                "payout": pay,
                "net": net,
                "balance": new_bal,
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
        return [
            {
                "id": int(r["id"]),
                "guild_id": r["guild_id"],
                "name": r["name"],
                "description": r["description"],
                "price": int(r["price"]),
                "item_type": r["item_type"],
                "role_id": r["role_id"],
                "stock": int(r["stock"]),
                "max_per_user": int(r["max_per_user"]),
                "enabled": bool(r["enabled"]),
                "created_at": int(r["created_at"]),
            }
            for r in rows
        ]

    def create_shop_item(
        self,
        guild_id: int | str,
        *,
        name: str,
        price: int,
        description: str = "",
        item_type: str = "custom",
        role_id: int | str | None = None,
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
        itype = "role" if item_type == "role" else "custom"
        rid = str(role_id) if (itype == "role" and role_id) else None
        if itype == "role" and not rid:
            raise ShopError("Vật phẩm loại Role bắt buộc phải có role_id.")
        stk = int(stock)
        if stk < -1:
            stk = -1
        mpu = max(1, int(max_per_user))
        now = int(time.time())

        with self._lock, self._connect(write=True) as conn:
            cur = conn.execute(
                """
                INSERT INTO shop_items (
                    guild_id, name, description, price, item_type, role_id, stock, max_per_user, enabled, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                """,
                (gid, clean_name, str(description or "").strip()[:300], p, itype, rid, stk, mpu, now),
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
            "stock": stk,
            "max_per_user": mpu,
            "enabled": True,
            "created_at": now,
        }

    def delete_shop_item(self, guild_id: int | str, item_id: int) -> bool:
        with self._lock, self._connect(write=True) as conn:
            cur = conn.execute(
                "DELETE FROM shop_items WHERE guild_id = ? AND id = ?",
                (str(guild_id), int(item_id)),
            )
            return int(cur.rowcount or 0) > 0

    def buy_shop_item(self, guild_id: int | str, user_id: int | str, item_id: int) -> dict[str, Any]:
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

            price = int(item["price"])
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
                meta={"item_id": int(item_id), "item_name": item["name"]},
                now=now,
            )
            return {
                "item": {
                    "id": int(item["id"]),
                    "name": item["name"],
                    "description": item["description"],
                    "price": price,
                    "item_type": item["item_type"],
                    "role_id": item["role_id"],
                },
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
                       si.name, si.description, si.price, si.item_type, si.role_id
                FROM user_inventory ui
                JOIN shop_items si ON si.id = ui.item_id
                WHERE ui.guild_id = ? AND ui.user_id = ? AND ui.quantity > 0
                ORDER BY ui.acquired_at DESC
                """,
                (gid, uid),
            ).fetchall()
        return [
            {
                "item_id": int(r["item_id"]),
                "name": r["name"],
                "description": r["description"],
                "price": int(r["price"]),
                "item_type": r["item_type"],
                "role_id": r["role_id"],
                "quantity": int(r["quantity"]),
                "acquired_at": int(r["acquired_at"]),
            }
            for r in rows
        ]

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


_ECON_DB_INSTANCE: EconomyDB | None = None
_ECON_DB_LOCK = threading.Lock()


def get_economy_db() -> EconomyDB:
    global _ECON_DB_INSTANCE
    with _ECON_DB_LOCK:
        if _ECON_DB_INSTANCE is None:
            _ECON_DB_INSTANCE = EconomyDB()
        return _ECON_DB_INSTANCE
