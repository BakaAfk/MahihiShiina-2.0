"""ORV Hidden Story System persistence and progress tracking mixin for EconomyDB."""

from __future__ import annotations

import random
import sqlite3
import time
from datetime import timedelta
from typing import Any

import config
from utils.economy_mixins.common import (
    _EPOCH_UTC,
    VN_TZ,
    _EconomyMixinBase,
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


class StoriesMixin(_EconomyMixinBase):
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
        return (
            (_EPOCH_UTC + timedelta(seconds=int(now)))
            .astimezone(VN_TZ)
            .strftime("%Y-%m-%d")
        )

    def _get_unlocked_story_tiers_locked(
        self, conn: sqlite3.Connection, gid: str, uid: str
    ) -> dict[str, int]:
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
        mods = compute_story_modifiers(tiers, cfg or self._story_cfg())
        if tiers:
            boost = self._path_effects_locked(conn, gid, uid).get("oldest_dream", 0)
            for key in ("work_reward_pct", "world_shock_pct"):
                mods[key] = mods[key] * (100 + boost) / 100
        return mods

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
            raw_bonus = round(net_profit * pct / 100.0)
            capped_bonus = min(raw_bonus, cap)
            if capped_bonus <= 0:
                return empty

            p_row = self._ensure_story_progress_row_locked(conn, gid, uid, now)
            daily_used = int(p_row["daily_casino_bonus_used"])
            daily_remaining = max(0, daily_cap - daily_used)
            bonus = min(capped_bonus, daily_remaining)
            daily_cap_hit = (bonus < capped_bonus) or (
                daily_cap > 0 and daily_used + bonus >= daily_cap
            )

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
                    meta={
                        "wager": wager,
                        "net_profit": net_profit,
                        "pct": pct,
                        "cap": cap,
                    },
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
                    if save < capped_save or (
                        daily_cap > 0 and daily_used + save >= daily_cap
                    ):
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
                            meta={
                                "loss": loss,
                                "save_pct": save_pct,
                                "save_cap": save_cap,
                            },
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
                    if cb < capped_cb or (
                        daily_cap > 0 and daily_used + cb >= daily_cap
                    ):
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
                            meta={
                                "rem_loss": rem_loss,
                                "cb_pct": cb_pct,
                                "cb_cap": cb_cap,
                            },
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
        if (
            gtype != "mines"
            and gtype != "blackjack"
            and gtype not in LIE_EATER_ELIGIBLE_GAMES
        ):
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
                u = self._try_unlock_story_locked(
                    conn, gid, uid, "sages_eye", cand_tier, story_cfg, now
                )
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
                bj_is_push = (
                    not won and payout == wager and not bool(det.get("surrendered"))
                )
            if bj_is_push:
                new_streak = cur_streak
            elif bool(det.get("player_natural_bj")) and won and wager >= min_bet_bj:
                new_streak = cur_streak + 1
                best_streak = max(best_streak, new_streak)
            else:
                new_streak = 0
            if new_streak != cur_streak or best_streak != int(
                p_row["best_bj_nbj_streak"]
            ):
                conn.execute(
                    """
                    UPDATE user_story_progress
                    SET bj_nbj_streak = ?, best_bj_nbj_streak = ?, updated_at = ?
                    WHERE guild_id = ? AND user_id = ?
                    """,
                    (new_streak, best_streak, now, gid, uid),
                )
            if new_streak > 0:
                cand_tier = resolve_story_tier(
                    "absolute_strength", new_streak, story_cfg
                )
                u = self._try_unlock_story_locked(
                    conn, gid, uid, "absolute_strength", cand_tier, story_cfg, now
                )
                if u is not None:
                    unlocks.append(u)

        # 3. Lie Eater (rolling window of eligible PvE games)
        if gtype in LIE_EATER_ELIGIBLE_GAMES:
            min_bet_le = self._story_cfg_int(story_cfg, "min_bet_lie_eater")
            is_push = bool(det.get("is_push")) or (not won and payout == wager)
            if wager >= min_bet_le and not is_push:
                p_row = self._ensure_story_progress_row_locked(conn, gid, uid, now)
                window_size = max(
                    1, self._story_cfg_int(story_cfg, "lie_eater_window_size")
                )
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
                    u = self._try_unlock_story_locked(
                        conn, gid, uid, "lie_eater", cand_tier, story_cfg, now
                    )
                    if u is not None:
                        unlocks.append(u)

        return unlocks

    def get_story_modifiers(
        self, guild_id: int | str, user_id: int | str
    ) -> dict[str, Any]:
        """Return aggregated ORV Story modifiers for a user (computed dynamically from STORY_CONFIG)."""
        gid, uid = str(guild_id), str(user_id)
        with self._lock, self._connect(write=False) as conn:
            return self._get_story_modifiers_locked(conn, gid, uid)

    def get_user_story_profile(
        self, guild_id: int | str, user_id: int | str
    ) -> dict[str, Any]:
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

        modifiers = compute_story_modifiers(tiers_map, story_cfg)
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
            daily_casino_bonus_used = (
                int(p_row["daily_casino_bonus_used"]) if same_day else 0
            )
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
        current_wr = (
            round((wins_in_window * 100.0) / float(games_in_window), 2)
            if games_in_window > 0
            else 0.0
        )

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

    def get_story_leaderboard(
        self, guild_id: int | str, limit: int = 15
    ) -> list[dict[str, Any]]:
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

    def _migrate_v2_user_stories_to_v1_locked(
        self, conn: sqlite3.Connection, us_cols: set[str]
    ) -> None:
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
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_stories_guild_user ON user_stories (guild_id, user_id)"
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
