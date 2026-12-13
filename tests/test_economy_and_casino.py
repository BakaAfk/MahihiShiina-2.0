"""Automated tests for ACID EconomyDB concurrency, shop, escrow, and Casino math."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest

from cogs.Casino.game_logic import (
    Card,
    apply_house_rake,
    evaluate_slots,
    evaluate_taixiu,
    hand_value,
    highcard_winner,
    is_natural_blackjack,
    mines_multiplier,
    rps_winner,
)
from utils.economy_db import CooldownError, EconomyDB, InsufficientFundsError, ShopError


class TestEconomyDB(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db = EconomyDB(Path(self._tmpdir.name) / "economy.db")
        self.gid = 1001

    def tearDown(self):
        self._tmpdir.cleanup()

    def test_fresh_start_and_atomic_credit_debit(self):
        w = self.db.get_wallet(self.gid, 42)
        self.assertEqual(w["balance"], 0)
        self.assertEqual(w["net_worth"], 0)

        self.db.credit(self.gid, 42, 500, is_activity=True)
        w = self.db.debit(self.gid, 42, 200)
        self.assertEqual(w["balance"], 300)
        self.assertEqual(w["total_earned_activity"], 500)

        with self.assertRaises(InsufficientFundsError):
            self.db.debit(self.gid, 42, 301)

    def test_concurrent_debits_never_double_spend(self):
        self.db.credit(self.gid, 99, 1000)

        def _try_spend(_):
            try:
                self.db.debit(self.gid, 99, 300)
                return True
            except InsufficientFundsError:
                return False

        with ThreadPoolExecutor(max_workers=10) as pool:
            results = list(pool.map(_try_spend, range(10)))

        # Exactly 3 debits of 300 can succeed out of 1000; remaining balance must be 100
        self.assertEqual(sum(1 for r in results if r), 3)
        self.assertEqual(self.db.get_wallet(self.gid, 99)["balance"], 100)

    def test_transfer_bank_daily_work_rob(self):
        self.db.credit(self.gid, 1, 1000)
        tx = self.db.transfer(self.gid, 1, 2, 500, tax_pct=10)
        self.assertEqual(tx["tax"], 50)
        self.assertEqual(tx["received"], 450)
        self.assertEqual(self.db.get_wallet(self.gid, 1)["balance"], 500)
        self.assertEqual(self.db.get_wallet(self.gid, 2)["balance"], 450)

        # Bank deposit & withdraw
        w = self.db.bank_move(self.gid, 1, 300, direction="deposit")
        self.assertEqual(w["balance"], 200)
        self.assertEqual(w["bank"], 300)
        w = self.db.bank_move(self.gid, 1, 100, direction="withdraw")
        self.assertEqual(w["balance"], 300)
        self.assertEqual(w["bank"], 200)

        # Daily streak progression + same-day cooldown + reset after gap
        d1 = self.db.claim_daily(self.gid, 10, base=250, streak_bonus=50, streak_cap=700, today_override="2026-12-10")
        self.assertEqual(d1["streak"], 1)
        self.assertEqual(d1["reward"], 250)
        with self.assertRaises(CooldownError):
            self.db.claim_daily(self.gid, 10, base=250, streak_bonus=50, streak_cap=700, today_override="2026-12-10")
        d2 = self.db.claim_daily(self.gid, 10, base=250, streak_bonus=50, streak_cap=700, today_override="2026-12-11")
        self.assertEqual(d2["streak"], 2)
        self.assertEqual(d2["reward"], 300)
        d_gap = self.db.claim_daily(self.gid, 10, base=250, streak_bonus=50, streak_cap=700, today_override="2026-12-15")
        self.assertEqual(d_gap["streak"], 1)

        # Rob success and cooldown
        rob_res = self.db.execute_rob(
            self.gid, 1, 2, success=True, steal_pct=20, fine_pct=25, min_target_wallet=100, cooldown_sec=3600
        )
        self.assertTrue(rob_res["success"])
        self.assertEqual(rob_res["amount"], 90)
        with self.assertRaises(CooldownError):
            self.db.execute_rob(
                self.gid, 1, 2, success=False, steal_pct=20, fine_pct=25, min_target_wallet=100, cooldown_sec=3600
            )

    def test_pvp_escrow_settle_and_idempotent_refund(self):
        self.db.credit(self.gid, 1, 1000)
        self.db.credit(self.gid, 2, 1000)

        # Lock & settle
        m1 = self.db.escrow_lock(self.gid, "tok", 400, [1, 2])
        self.assertEqual(self.db.get_wallet(self.gid, 1)["balance"], 600)
        self.assertEqual(self.db.get_wallet(self.gid, 2)["balance"], 600)

        self.assertTrue(self.db.escrow_settle(self.gid, m1, "tok", payouts={1: 760}, winner_ids=[1], house_rake=40))
        # Second settle or refund must be no-op
        self.assertFalse(self.db.escrow_refund(self.gid, m1, "tok"))
        self.assertEqual(self.db.get_wallet(self.gid, 1)["balance"], 1360)
        self.assertEqual(self.db.get_wallet(self.gid, 2)["balance"], 600)

        # Lock & refund (e.g. /forceend)
        m2 = self.db.escrow_lock(self.gid, "tok", 200, [1, 2])
        self.assertTrue(self.db.escrow_refund(self.gid, m2, "tok", reason="forceend"))
        self.assertFalse(self.db.escrow_refund(self.gid, m2, "tok", reason="duplicate"))
        self.assertEqual(self.db.get_wallet(self.gid, 1)["balance"], 1360)
        self.assertEqual(self.db.get_wallet(self.gid, 2)["balance"], 600)

    def test_shop_buy_limits_and_rollback(self):
        self.db.credit(self.gid, 5, 2000)
        item = self.db.create_shop_item(
            self.gid, name="VIP Role", price=800, item_type="role", role_id=777, stock=1, max_per_user=1
        )
        buy = self.db.buy_shop_item(self.gid, 5, item["id"])
        self.assertEqual(buy["balance_after"], 1200)
        self.assertEqual(len(self.db.get_user_inventory(self.gid, 5)), 1)

        # Out of stock now
        with self.assertRaises(ShopError):
            self.db.buy_shop_item(self.gid, 5, item["id"])

        # Rollback (e.g. role permission error) restores balance and stock
        self.db.refund_shop_purchase(self.gid, 5, item["id"], 800)
        self.assertEqual(self.db.get_wallet(self.gid, 5)["balance"], 2000)
        self.assertEqual(len(self.db.get_user_inventory(self.gid, 5)), 0)


class TestCasinoGameLogic(unittest.TestCase):
    def test_blackjack_aces(self):
        self.assertEqual(hand_value([Card("A", "♠"), Card("K", "♥")]), 21)
        self.assertTrue(is_natural_blackjack([Card("A", "♠"), Card("K", "♥")]))
        self.assertEqual(hand_value([Card("A", "♠"), Card("A", "♥"), Card("9", "♦")]), 21)
        self.assertEqual(hand_value([Card("A", "♠"), Card("9", "♥"), Card("5", "♣")]), 15)

    def test_slots_evaluation(self):
        seven = ("777", "[7]", 4, 25.0)
        cherry = ("CHERRY", "[CH]", 30, 2.5)
        grape = ("GRAPE", "[GR]", 20, 4.0)
        payout, mult, _ = evaluate_slots((seven, seven, seven), 100)
        self.assertEqual(payout, 2500)
        self.assertEqual(mult, 25.0)

        p2, _, _ = evaluate_slots((seven, seven, cherry), 100)
        self.assertEqual(p2, 250)

        p0, _, _ = evaluate_slots((seven, cherry, grape), 100)
        self.assertEqual(p0, 0)

    def test_taixiu_rules(self):
        p_tai, w_tai, _ = evaluate_taixiu((5, 4, 3), "tai", 100)
        self.assertTrue(w_tai)
        self.assertEqual(p_tai, 200)

        # Triple loses on Tai/Xiu, wins x25 on Triple
        p_lose, w_lose, _ = evaluate_taixiu((4, 4, 4), "tai", 100)
        self.assertFalse(w_lose)
        self.assertEqual(p_lose, 0)
        p_trip, w_trip, _ = evaluate_taixiu((4, 4, 4), "triple", 100)
        self.assertTrue(w_trip)
        self.assertEqual(p_trip, 2500)

    def test_mines_multiplier_monotonically_increases(self):
        m1 = mines_multiplier(1, 3)
        m2 = mines_multiplier(2, 3)
        m5 = mines_multiplier(5, 3)
        self.assertGreater(m1, 1.0)
        self.assertGreater(m2, m1)
        self.assertGreater(m5, m2)

    def test_pvp_helpers(self):
        self.assertEqual(apply_house_rake(1000, 5), (950, 50))
        self.assertEqual(rps_winner("rock", "scissors"), 1)
        self.assertEqual(rps_winner("rock", "paper"), 2)
        self.assertEqual(rps_winner("paper", "paper"), 0)
        self.assertEqual(highcard_winner(Card("A", "♠"), Card("A", "♥")), 1)
        self.assertEqual(highcard_winner(Card("10", "♦"), Card("J", "♣")), 2)


if __name__ == "__main__":
    unittest.main()
