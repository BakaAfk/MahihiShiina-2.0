"""Cultivation realms, Khí Vận destinies, and Kỳ Ngộ mixin for EconomyDB."""

from __future__ import annotations

import secrets
import sqlite3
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
from utils.economy_mixins.common import (
    EconomyError,
    InsufficientFundsError,
    _EconomyMixinBase,
    command_cooldown_seconds,
)


class CultivationMixin(_EconomyMixinBase):
    def _invalidate_mod_cache(self, gid: str, uid: str) -> None:
        self._mod_cache.pop((gid, uid), None)

    def _ensure_cultivation_row(
        self, conn: sqlite3.Connection, gid: str, uid: str, now: int
    ) -> sqlite3.Row:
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

    def _get_active_destiny_codes_locked(
        self, conn: sqlite3.Connection, gid: str, uid: str, now: int
    ) -> list[str]:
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

    def _compute_modifiers_locked(
        self, conn: sqlite3.Connection, gid: str, uid: str, now: int
    ) -> dict[str, Any]:
        codes = self._get_active_destiny_codes_locked(conn, gid, uid, now)
        fortune = 0.0
        if config.is_feature_enabled("stories", True):
            tier = self._get_unlocked_story_tiers_locked(conn, gid, uid).get(
                "great_fortune", 0
            )
            if tier:
                fortune = (
                    tier
                    * 0.10
                    * (
                        1
                        + self._path_effects_locked(conn, gid, uid).get(
                            "oldest_dream", 0
                        )
                        / 100
                    )
                )
        mods = compute_modifiers(codes, innate_boost=fortune)
        extra = self._get_pet_bonuses_locked(conn, gid, uid).get(
            "work_cd_reduce_pct", 0
        )
        if mods.get("work_dancer") or mods.get("overload_work"):
            state = conn.execute(
                "SELECT * FROM work_cooldowns WHERE guild_id=? AND user_id=?",
                (gid, uid),
            ).fetchone()
            if state:
                if mods.get("work_dancer") and state["day"] == self._today_vn(now):
                    extra += state["stacks"]
                mods["doubled"] = bool(state["doubled"] and mods.get("overload_work"))
        if mods.get("slow_work"):
            mods["work_reward_pct"] += extra * 1.2
        else:
            mods["work_cd_reduce_pct"] += extra
        return mods

    def _advance_work_cd_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        now: int,
        mods: dict[str, Any],
        stories: dict[str, Any] | None,
    ) -> int:
        if mods.get("work_dancer") or mods.get("overload_work"):
            doubled = int(
                bool(mods.get("overload_work")) and secrets.randbelow(100) < 20
            )
            conn.execute(
                """INSERT INTO work_cooldowns VALUES(?,?,?,?,?) ON CONFLICT(guild_id,user_id) DO UPDATE SET
                stacks=CASE WHEN day=excluded.day AND excluded.stacks=1 THEN min(35,stacks+1) ELSE excluded.stacks END,
                day=excluded.day,doubled=excluded.doubled""",
                (
                    gid,
                    uid,
                    self._today_vn(now),
                    int(bool(mods.get("work_dancer"))),
                    doubled,
                ),
            )
            self._invalidate_mod_cache(gid, uid)
            mods = self._compute_modifiers_locked(conn, gid, uid, now)
        return command_cooldown_seconds("work", mods, stories)

    def start_work_group(self, guild_id: int | str, user_id: int | str) -> list[str]:
        gid, uid, now = str(guild_id), str(user_id), int(time.time())
        midnight = (now + 25200) // 86400 * 86400 - 25200
        with self._lock, self._connect(write=True) as conn:
            if self._work_group_locked(conn, gid, uid, now):
                return []
            users = [
                r[0]
                for r in conn.execute(
                    """SELECT w.user_id FROM wallets w
                WHERE w.guild_id=? AND w.user_id<>? AND w.updated_at>=?
                AND (w.last_work_ts>=? OR w.last_daily_date=? OR EXISTS(
                    SELECT 1 FROM user_cultivation c WHERE c.guild_id=w.guild_id AND c.user_id=w.user_id AND c.last_exp_ts>=?))
                AND NOT EXISTS(SELECT 1 FROM work_groups g WHERE g.guild_id=w.guild_id AND g.user_id=w.user_id AND g.expires_at>?)
                ORDER BY random() LIMIT 2""",
                    (gid, uid, midnight, midnight, self._today_vn(now), midnight, now),
                )
            ]
            if len(users) != 2:
                return []
            token = secrets.token_hex(12)
            for member in [uid, *users]:
                conn.execute(
                    "INSERT OR REPLACE INTO work_groups VALUES(?,?,?,?)",
                    (gid, member, token, now + 21600),
                )
                conn.execute(
                    "DELETE FROM user_destinies WHERE guild_id=? AND user_id=? AND destiny_code='co_phuc_cung_huong'",
                    (gid, member),
                )
                conn.execute(
                    "INSERT INTO user_destinies(guild_id,user_id,layer,destiny_code,rarity,expires_at,created_at) VALUES(?,?,'acquired','co_phuc_cung_huong','gray',?,?)",
                    (gid, member, now + 21600, now),
                )
                self._invalidate_mod_cache(gid, member)
            return users

    def _work_group_locked(
        self, conn: sqlite3.Connection, gid: str, uid: str, now: int
    ) -> list[str]:
        group = conn.execute(
            "SELECT group_id FROM work_groups WHERE guild_id=? AND user_id=? AND expires_at>?",
            (gid, uid, now),
        ).fetchone()
        if not group:
            return []
        members = [
            r[0]
            for r in conn.execute(
                """SELECT g.user_id FROM work_groups g WHERE g.guild_id=? AND g.group_id=? AND g.expires_at>?
            AND EXISTS(SELECT 1 FROM user_destinies d WHERE d.guild_id=g.guild_id AND d.user_id=g.user_id AND d.destiny_code='co_phuc_cung_huong' AND d.expires_at>?)""",
                (gid, group[0], now, now),
            )
        ]
        if len(members) <= 1:
            for member in members:
                conn.execute(
                    "DELETE FROM user_destinies WHERE guild_id=? AND user_id=? AND destiny_code='co_phuc_cung_huong'",
                    (gid, member),
                )
                self._invalidate_mod_cache(gid, member)
            conn.execute(
                "DELETE FROM work_groups WHERE guild_id=? AND group_id=?",
                (gid, group[0]),
            )
            return []
        return [member for member in members if member != uid] if uid in members else []

    def _share_work_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        now: int,
        members: list[str],
        total: int,
    ) -> int:
        share, extra = divmod(total, len(members) + 1)
        if share:
            for member in members:
                wallet = self._ensure_wallet_row(conn, gid, member, now)
                balance = int(wallet["balance"]) + share
                conn.execute(
                    "UPDATE wallets SET balance=?,updated_at=? WHERE guild_id=? AND user_id=?",
                    (balance, now, gid, member),
                )
                self._insert_tx(
                    conn,
                    gid=gid,
                    uid=member,
                    delta=share,
                    balance_after=balance,
                    tx_type="work_share",
                    source="work",
                    meta={"worker": uid},
                    now=now,
                )
                self._apply_cccd_garnish_locked(conn, gid, member, share, balance, now)
        return share + extra

    def _work_amount_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        now: int,
        base: int,
        balance: int,
        path_pet_pct: float,
    ) -> int:
        mods = (
            self._compute_modifiers_locked(conn, gid, uid, now)
            if config.is_feature_enabled("cultivation", True)
            else {}
        )
        stories = (
            self._get_story_modifiers_locked(conn, gid, uid)
            if config.is_feature_enabled("stories", True)
            else {}
        )
        main = base * (1 + (mods.get("work_reward_pct", 0) + path_pet_pct) / 100)
        main *= 1 + stories.get("world_shock_pct", 0) / 100
        flat = min(200, balance * 0.005) if mods.get("work_surplus") else 0
        total = (main + flat) * (1 + stories.get("work_reward_pct", 0) / 100)
        return max(1, round(total * (0.01 if mods.get("outlaw") else 1)))

    def get_destiny_modifiers(
        self, guild_id: int | str, user_id: int | str
    ) -> dict[str, Any]:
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

    def get_cultivation_profile(
        self, guild_id: int | str, user_id: int | str
    ) -> dict[str, Any]:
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

            modifiers = self._compute_modifiers_locked(conn, gid, uid, now)

        innate: list[dict[str, Any]] = []
        innate_draft: list[dict[str, Any]] = []
        innate_reroll: list[dict[str, Any]] = []
        breakthrough: list[dict[str, Any]] = []
        acquired: list[dict[str, Any]] = []

        for r in d_rows:
            entry = self._format_destiny_row(r)
            if r["layer"] == "innate":
                innate.append(entry)
            elif r["layer"] == "innate_draft":
                innate_draft.append(entry)
            elif r["layer"] == "innate_reroll":
                innate_reroll.append(entry)
            elif r["layer"] == "breakthrough":
                breakthrough.append(entry)
            elif r["layer"] == "acquired":
                acquired.append(entry)

        realm_idx = int(c_row["realm_idx"])
        realm = get_realm_info(realm_idx)
        next_realm = get_next_realm_info(realm_idx)
        return {
            "realm_idx": realm_idx,
            "realm": realm,
            "sub_realm": int(c_row["sub_realm"]),
            "realm_stones": int(c_row["realm_stones"]),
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
            "modifiers": modifiers,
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
        global_mult = float(
            config.get_nested("CULTIVATION_CONFIG.exp_multiplier", 1.0) or 1.0
        )
        with self._lock, self._connect(write=True) as conn:
            c_row = self._ensure_cultivation_row(conn, gid, uid, now)
            mods = self._compute_modifiers_locked(conn, gid, uid, now)
            pet_bonuses = self._get_pet_bonuses_locked(conn, gid, uid)
            total_pct = (
                int(mods.get("exp_pct", 0))
                + max(0, int(extra_pct))
                + self._path_effects_locked(conn, gid, uid).get("fool", 0)
                + int(pet_bonuses["exp_pct"])
            )
            added = max(1, round(base * global_mult * (1.0 + total_pct / 100.0)))
            new_exp = int(c_row["exp"]) + added
            conn.execute(
                "UPDATE user_cultivation SET exp = ?, last_exp_ts = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (new_exp, now, now, gid, uid),
            )
            return {
                "added_exp": added,
                "exp": new_exp,
                "realm_idx": int(c_row["realm_idx"]),
            }

    def _innate_story_locked(
        self, conn: sqlite3.Connection, gid: str, uid: str, now: int
    ) -> None:
        if config.is_feature_enabled("stories", True):
            rarities = [
                r[0]
                for r in conn.execute(
                    "SELECT rarity FROM user_destinies WHERE guild_id=? AND user_id=? AND layer='innate'",
                    (gid, uid),
                )
            ]
            if sum(r in ("orange", "red") for r in rarities) >= 3:
                self._try_unlock_story_locked(
                    conn,
                    gid,
                    uid,
                    "great_fortune",
                    2 if rarities.count("red") >= 3 else 1,
                    self._story_cfg(),
                    now,
                )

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
            self._innate_story_locked(conn, gid, uid, now)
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
            self._innate_story_locked(conn, gid, uid, now)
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
                    "hit_high": any(
                        r["rarity"] in ("orange", "red") for r in pending_rows
                    ),
                    "pity_before": cur_pity,
                    "pity_after": cur_pity,
                    "old_innate": [self._format_destiny_row(r) for r in old_rows],
                    "new_innate": [self._format_destiny_row(r) for r in pending_rows],
                }

            consumed = self._consume_inventory_by_effect_locked(
                conn, gid, uid, "tay_tuy_dan"
            )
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
                entries = [
                    (idx, d.code, d.rarity, False) for idx, d in enumerate(new_3)
                ]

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
            if expected_codes is not None and [
                r["destiny_code"] for r in pending_rows
            ] != list(expected_codes):
                raise EconomyError(
                    "Lựa chọn Tẩy Tủy này đã hết hiệu lực hoặc đã được thay thế."
                )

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
                        (
                            gid,
                            uid,
                            int(r["slot_idx"]),
                            r["destiny_code"],
                            r["rarity"],
                            now,
                        ),
                    )
                self._innate_story_locked(conn, gid, uid, now)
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

    def advance_sub_realm(self, guild_id: int | str, user_id: int | str) -> int:
        gid, uid, now = str(guild_id), str(user_id), int(time.time())
        with self._lock, self._connect(write=True) as conn:
            row = self._ensure_cultivation_row(conn, gid, uid, now)
            if row["sub_realm"] >= 2:
                raise EconomyError("Bạn đã đạt Hậu kỳ.")
            if not row["realm_stones"]:
                raise EconomyError("Cần một Đá Phá Cảnh từ chiến thắng Khiêu Chiến.")
            conn.execute(
                "UPDATE user_cultivation SET sub_realm=sub_realm+1,realm_stones=realm_stones-1,updated_at=? WHERE guild_id=? AND user_id=?",
                (now, gid, uid),
            )
            return int(row["sub_realm"]) + 1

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
                raise EconomyError(
                    f"Chưa đủ Tu Vi để độ kiếp **{next_r['name']}** ({cur_exp:,}/{req_exp:,})."
                )

            fee = int(next_r["fee"])
            w_row = self._ensure_wallet_row(conn, gid, uid, now)
            bal = int(w_row["balance"])
            if bal < fee:
                raise InsufficientFundsError(
                    bal, fee, f"Không đủ coin trả phí độ kiếp ({bal:,}/{fee:,})."
                )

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
                "UPDATE user_cultivation SET realm_idx = ?, sub_realm=0, updated_at = ? WHERE guild_id = ? AND user_id = ?",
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
        self._invalidate_mod_cache(gid, uid)
        return {
            "code": d_def.code,
            "name": d_def.name,
            "rarity": d_def.rarity,
            "expires_at": exp_ts,
        }

    def clear_gray_acquired_destinies(
        self, guild_id: int | str, user_id: int | str
    ) -> int:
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
            if removed:
                self._work_group_locked(conn, gid, uid, now)
                conn.execute(
                    "DELETE FROM work_groups WHERE guild_id=? AND user_id=?", (gid, uid)
                )
        if removed > 0:
            self._invalidate_mod_cache(gid, uid)
        return removed

    def can_trigger_ky_ngo(
        self, guild_id: int | str, user_id: int | str, cooldown_sec: int
    ) -> bool:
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

    def get_cultivation_leaderboard(
        self, guild_id: int | str, limit: int = 15
    ) -> list[dict[str, Any]]:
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

    def get_all_cultivation_summaries(
        self, guild_id: int | str
    ) -> dict[str, dict[str, Any]]:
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
