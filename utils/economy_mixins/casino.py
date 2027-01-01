"""Casino PvE, PvP Escrow, and Tài Xỉu 24/7 persistence mixin for EconomyDB."""

from __future__ import annotations

import json
import random
import sqlite3
import time
from datetime import datetime
from typing import Any

import config
from utils.economy_mixins.common import (
    VN_TZ,
    EconomyError,
    InsufficientFundsError,
    _EconomyMixinBase,
)


class CasinoMixin(_EconomyMixinBase):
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
            consumed = self._consume_inventory_by_effect_locked(
                conn, gid, uid, "casino_insurance"
            )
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
        shop_refund = (
            min(shop_cap, max(1, (loss * eff_shop_pct) // 100))
            if eff_shop_pct > 0
            else 0
        )
        dest_refund = (
            min(dest_cap, max(1, (loss * eff_dest_pct) // 100))
            if eff_dest_pct > 0
            else 0
        )
        combined_cap = max(
            shop_cap if eff_shop_pct > 0 else 0, dest_cap if eff_dest_pct > 0 else 0
        )
        pct_refund = (
            min(combined_cap, shop_refund + dest_refund) if combined_cap > 0 else 0
        )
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
            payout_effective = (
                pay + story_fx["story_loss_save"] + story_fx["story_cashback"]
            )
            if not won and not story_fx["skip_insurance"] and payout_effective < wager:
                ins_refund, ins_label = self._apply_pve_insurance_locked(
                    conn, gid, uid, wager, payout_effective, game_type, now
                )
            bach_chien = self._track_pve_bach_chien_locked(
                conn, gid, uid, won=won, net_loss=(pay < wager), now=now
            )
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
                (
                    new_bal,
                    amt,
                    pay,
                    net_loss,
                    net_profit,
                    1 if won else 0,
                    now,
                    gid,
                    uid,
                ),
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
            new_bal += (
                story_fx["story_win_bonus"]
                + story_fx["story_loss_save"]
                + story_fx["story_cashback"]
            )
            ins_refund, ins_label = (0, None)
            payout_effective = (
                pay + story_fx["story_loss_save"] + story_fx["story_cashback"]
            )
            if not won and not story_fx["skip_insurance"] and payout_effective < amt:
                ins_refund, ins_label = self._apply_pve_insurance_locked(
                    conn, gid, uid, amt, payout_effective, game_type, now
                )
                new_bal += ins_refund
            bach_chien = self._track_pve_bach_chien_locked(
                conn, gid, uid, won=won, net_loss=(pay < amt), now=now
            )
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
                    raise InsufficientFundsError(
                        bal,
                        amt,
                        f"Người chơi <@{uid}> không đủ tiền cược ({bal:,}/{amt:,}).",
                    )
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
                    (
                        new_bal,
                        pay,
                        net_loss,
                        net_profit,
                        1 if is_win else 0,
                        now,
                        gid,
                        uid,
                    ),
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
                (
                    json.dumps({"reason": reason}, ensure_ascii=False),
                    now,
                    int(match_id),
                ),
            )
            return True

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

    def get_taixiu_history(
        self, guild_id: int | str, limit: int = 100
    ) -> list[dict[str, Any]]:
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
                (
                    new_bal,
                    amt,
                    pay,
                    net_loss,
                    net_profit,
                    1 if won else 0,
                    now,
                    gid,
                    uid,
                ),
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
                new_bal += (
                    story_fx["story_win_bonus"]
                    + story_fx["story_loss_save"]
                    + story_fx["story_cashback"]
                )
                payout_effective = (
                    pay + story_fx["story_loss_save"] + story_fx["story_cashback"]
                )
                if (
                    not won
                    and not story_fx["skip_insurance"]
                    and payout_effective < amt
                ):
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
