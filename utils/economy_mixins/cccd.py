"""CCCD pawn, P2P loans, alias quiz, and wage garnishing mixin for EconomyDB."""

from __future__ import annotations

import random
import secrets
import sqlite3
import time
from typing import Any

import config
from utils.economy_mixins.common import (
    CooldownError,
    EconomyError,
    InsufficientFundsError,
    _EconomyMixinBase,
)


class CccdMixin(_EconomyMixinBase):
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
        if (
            loan is None
            or int(loan["debt_remaining"]) <= 0
            or now < int(loan["due_ts"])
        ):
            return {
                "garnished": 0,
                "debt_remaining": int(loan["debt_remaining"]) if loan else 0,
                "balance_after": current_balance,
            }

        debt = int(loan["debt_remaining"])
        take = min(max(0, int(incoming_amount)), max(0, int(current_balance)), debt)
        if take <= 0:
            return {
                "garnished": 0,
                "debt_remaining": debt,
                "balance_after": current_balance,
            }

        new_bal = current_balance - take
        new_debt = debt - take
        conn.execute(
            "UPDATE wallets SET balance = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
            (new_bal, now, gid, uid),
        )
        if new_debt <= 0:
            conn.execute(
                "DELETE FROM cccd_loans WHERE guild_id = ? AND owner_id = ?", (gid, uid)
            )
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
            meta={
                "debt_remaining": new_debt,
                "redeem_total": int(loan["redeem_total"]),
                "loan_kind": loan_kind,
            },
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
            self._apply_cccd_garnish_locked(
                conn, gid, lender_id, take, new_l_bal, now, _depth=_depth + 1
            )

        return {"garnished": take, "debt_remaining": new_debt, "balance_after": new_bal}

    def get_cccd_loan(
        self,
        guild_id: int | str,
        owner_id: int | str,
        *,
        now_override: int | None = None,
    ) -> dict[str, Any] | None:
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
        redeem_total = max(amt, round(amt * (1.0 + pct / 100.0)))
        now = int(now_override) if now_override is not None else int(time.time())
        due_ts = now + max(60, int(due_seconds))

        with self._lock, self._connect(write=True) as conn:
            existing = conn.execute(
                "SELECT 1 FROM cccd_loans WHERE guild_id = ? AND owner_id = ?",
                (gid, did),
            ).fetchone()
            if existing is not None:
                raise EconomyError(
                    "CCCD của bạn hiện đang bị thế chấp/cầm cố rồi, hãy `/id redeem` trước."
                )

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
                meta={
                    "interest_pct": pct,
                    "redeem_total": redeem_total,
                    "due_ts": due_ts,
                },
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
                meta={
                    "interest_pct": pct,
                    "redeem_total": redeem_total,
                    "due_ts": due_ts,
                },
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

    def _theft_terms_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        tid: str,
        oid: str,
        now: int,
        rate_pct: int,
        cooldown: int,
    ) -> tuple[int, int, bool, bool]:
        if not config.is_feature_enabled("cultivation", True):
            return rate_pct, cooldown, False, False
        thief = self._compute_modifiers_locked(conn, gid, tid, now)
        if thief.get("peaceful"):
            raise EconomyError("Công dân mẫu mực không thể trộm CCCD.")
        if thief.get("outlaw"):
            rate_pct += 3
            cooldown = max(60, round(cooldown * 0.8))
        target = self._compute_modifiers_locked(conn, gid, oid, now)
        blind = bool(thief.get("blind_alias"))
        return (
            rate_pct + (5 if blind else 0),
            cooldown,
            bool(target.get("throne")),
            blind,
        )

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
        protected: bool = False,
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
        payout = round(net_worth * rate_pct * (70 if protected else 100) / 10000)
        if payout < min_payout:
            raise EconomyError(
                f"Tài sản của người này quá thấp ({rate_pct}% chỉ được `{payout:,}` — cần tối thiểu `{min_payout:,}` để cắm CCCD)."
            )
        redeem_total = (
            payout
            if protected
            else max(payout + 1, round(payout * (redeem_pct / 100.0)))
        )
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
        garnish = self._apply_cccd_garnish_locked(
            conn, gid, bid, payout, new_b_bal, now
        )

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
            raise EconomyError(
                "Biệt danh CCCD phải gồm từ **1 đến 2 từ** (ví dụ: `nhã nhã`)."
            )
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
                if (
                    row is not None
                    and row["cccd_alias"]
                    and str(row["cccd_alias"]).strip()
                ):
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
            rate_pct, cd, protected, blind = self._theft_terms_locked(
                conn, gid, tid, oid, now, rate_pct, cd
            )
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
            net_worth = (
                (int(o_row["balance"]) + int(o_row["bank"])) if o_row is not None else 0
            )
            payout = round(net_worth * rate_pct * (70 if protected else 100) / 10000)
            if payout < min_payout:
                raise EconomyError(
                    f"Tài sản của mục tiêu quá thấp ({rate_pct}% chỉ được `{payout:,}` — cần tối thiểu `{min_payout:,}`)."
                )
        return {"net_worth": net_worth, "est_payout": payout, "blind": blind}

    def attempt_steal_cccd(
        self,
        guild_id: int | str,
        thief_id: int | str,
        owner_id: int | str,
        *,
        guessed_correctly: bool | None = True,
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
            rate_pct, cd, protected, blind = self._theft_terms_locked(
                conn, gid, tid, oid, now, rate_pct, cd
            )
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
            payout = round(net_worth * rate_pct * (70 if protected else 100) / 10000)
            if payout < min_payout:
                raise EconomyError(
                    f"Tài sản của mục tiêu quá thấp ({rate_pct}% chỉ được `{payout:,}` — cần tối thiểu `{min_payout:,}`)."
                )

            if guessed_correctly is None and not blind:
                raise EconomyError("Khí Vận đã thay đổi, hãy thử lại.")
            if blind:
                guessed_correctly = r.random() < 0.55
            stolen_at = 0 if self._refund_action_locked(conn, gid, tid) else now
            conn.execute(
                "UPDATE wallets SET last_tromcccd_ts = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (stolen_at, now, gid, tid),
            )

            # Wrong alias guess -> immediate fail, does NOT consume target's cccd_shield
            if not guessed_correctly:
                return {
                    "success": False,
                    "wrong_alias": True,
                    "blocked_by_shield": False,
                    "shield_broken": False,
                    "next_steal_ts": now + cd if stolen_at else now,
                }

            # Check target's Bảo Vệ CCCD shield (default 70% block, 30% pierced)
            shield_broken = False
            shield_item = self._consume_inventory_by_effect_locked(
                conn, gid, oid, "cccd_shield"
            )
            if shield_item is not None:
                if r.random() < float(shield_block_chance):
                    shield_kept = False
                    return {
                        "success": False,
                        "wrong_alias": False,
                        "blocked_by_shield": True,
                        "shield_kept": shield_kept,
                        "shield_broken": False,
                        "next_steal_ts": now + cd if stolen_at else now,
                    }
                shield_broken = True

            if r.random() >= float(success_chance):
                return {
                    "success": False,
                    "wrong_alias": False,
                    "blocked_by_shield": False,
                    "shield_broken": shield_broken,
                    "next_steal_ts": now + cd if stolen_at else now,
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
                protected=protected,
                now=now,
            )
            return {
                "success": True,
                "wrong_alias": False,
                "blocked_by_shield": False,
                "shield_broken": shield_broken,
                "next_steal_ts": now + cd if stolen_at else now,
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
            conn.execute(
                "DELETE FROM cccd_loans WHERE guild_id = ? AND owner_id = ?", (gid, oid)
            )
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
                meta={
                    "from_wallet": from_wallet,
                    "from_bank": from_bank,
                    "loan_kind": loan_kind,
                },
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
                self._apply_cccd_garnish_locked(
                    conn, gid, lender_id, debt, new_l_bal, now
                )
            return {
                "paid": debt,
                "from_wallet": from_wallet,
                "from_bank": from_bank,
                "balance": new_bal,
                "bank": new_bank,
                "lender_id": lender_id,
                "loan_kind": loan_kind,
            }
