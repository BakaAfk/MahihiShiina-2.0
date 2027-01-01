"""Automated tests for ACID EconomyDB concurrency, shop, escrow, and Casino math."""

from __future__ import annotations

import asyncio
import tempfile
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import disnake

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
from cogs.Casino.taixiu_live import analyze_taixiu_cau
from cogs.Economy.cooldowns import CooldownCommands
from cogs.Economy.economy import EconomyCommands
from cogs.Economy.shop import ShopCommands
from utils.destiny_data import REALMS, compute_modifiers, roll_innate_destinies
from utils.economy_db import (
    CooldownError,
    EconomyDB,
    EconomyError,
    InsufficientFundsError,
    ShopError,
    compute_effective_bank_cap,
    compute_effective_cooldown,
)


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
        d1 = self.db.claim_daily(
            self.gid,
            10,
            base=250,
            streak_bonus=50,
            streak_cap=700,
            today_override="2026-12-10",
        )
        self.assertEqual(d1["streak"], 1)
        self.assertEqual(d1["reward"], 250)
        with self.assertRaises(CooldownError):
            self.db.claim_daily(
                self.gid,
                10,
                base=250,
                streak_bonus=50,
                streak_cap=700,
                today_override="2026-12-10",
            )
        d2 = self.db.claim_daily(
            self.gid,
            10,
            base=250,
            streak_bonus=50,
            streak_cap=700,
            today_override="2026-12-11",
        )
        self.assertEqual(d2["streak"], 2)
        self.assertEqual(d2["reward"], 300)
        d_gap = self.db.claim_daily(
            self.gid,
            10,
            base=250,
            streak_bonus=50,
            streak_cap=700,
            today_override="2026-12-15",
        )
        self.assertEqual(d_gap["streak"], 1)

        # Rob success and cooldown
        rob_res = self.db.execute_rob(
            self.gid,
            1,
            2,
            success=True,
            steal_pct=20,
            fine_pct=25,
            min_target_wallet=100,
            cooldown_sec=3600,
        )
        self.assertTrue(rob_res["success"])
        self.assertEqual(rob_res["amount"], 90)
        with self.assertRaises(CooldownError):
            self.db.execute_rob(
                self.gid,
                1,
                2,
                success=False,
                steal_pct=20,
                fine_pct=25,
                min_target_wallet=100,
                cooldown_sec=3600,
            )

    def test_pvp_escrow_settle_and_idempotent_refund(self):
        self.db.credit(self.gid, 1, 1000)
        self.db.credit(self.gid, 2, 1000)

        # Lock & settle
        m1 = self.db.escrow_lock(self.gid, "tok", 400, [1, 2])
        self.assertEqual(self.db.get_wallet(self.gid, 1)["balance"], 600)
        self.assertEqual(self.db.get_wallet(self.gid, 2)["balance"], 600)

        self.assertTrue(
            self.db.escrow_settle(
                self.gid, m1, "tok", payouts={1: 760}, winner_ids=[1], house_rake=40
            )
        )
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
            self.gid,
            name="VIP Role",
            price=800,
            item_type="role",
            role_id=777,
            stock=1,
            max_per_user=1,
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

    def test_seed_default_shop_items_custom_adjustments(self):
        added = self.db.seed_default_shop_items(self.gid)
        self.assertEqual(added, 29)
        # Idempotent on second call
        self.assertEqual(self.db.seed_default_shop_items(self.gid), 0)

        items = self.db.list_shop_items(self.gid, include_disabled=True)
        codes = {it["effect_code"]: it for it in items}
        self.assertNotIn("megaphone", codes)
        self.assertIn("pet_food_small", codes)
        self.assertIn("pet_food_large", codes)
        self.assertIn("pve_buff_spd", codes)
        self.assertIn("pve_buff_atk", codes)
        self.assertIn("pve_buff_def", codes)
        self.assertIn("pve_buff_shield", codes)
        self.assertIn("rob_shield", codes)
        self.assertIn("pathway_switch", codes)
        self.assertIn("cccd_shield", codes)
        self.assertIn("pve_dai_hoan_dan", codes)
        self.assertIn("pve_thien_cong_phu", codes)
        self.assertIn("pve_hoi_linh_dan", codes)
        self.assertIn("pve_chuyen_tu_dan", codes)
        self.assertIn("casino_insurance", codes)
        self.assertIn("casino_insurance_24h", codes)
        self.assertIn("mute_special_30m", codes)
        self.assertIn("tay_tuy_dan", codes)
        self.assertIn("dinh_menh_thach", codes)
        self.assertIn("cai_menh_phu", codes)
        self.assertIn("tinh_tam_dan", codes)
        self.assertEqual(codes["mute_special_30m"]["name"], "Gô bồ ban")
        self.assertEqual(codes["mute_special_30m"]["price"], 20000)
        self.assertEqual(
            codes["mute_special_30m"]["effect_meta"]["target_user_id"],
            "1060201579631878204",
        )
        self.assertEqual(codes["mute_special_30m"]["effect_meta"]["duration_sec"], 1800)
        # Rebalanced pricing sanity checks
        self.assertEqual(codes["rob_shield"]["price"], 500)
        self.assertEqual(codes["rob_charm"]["price"], 400)
        self.assertEqual(codes["work_reset"]["price"], 250)

    def test_update_shop_item_price_name_and_validation(self):
        self.db.seed_default_shop_items(self.gid)
        items = self.db.list_shop_items(self.gid, include_disabled=True)
        target = next(it for it in items if it["effect_code"] == "rob_shield")

        res = self.db.update_shop_item(
            self.gid,
            target["id"],
            price=650,
            name="Khiên Bạc Chống Cướp",
            stock=10,
            max_per_user=4,
            description="Mô tả mới",
        )
        self.assertEqual(res["old"]["price"], 500)
        self.assertEqual(res["item"]["price"], 650)
        self.assertEqual(res["item"]["name"], "Khiên Bạc Chống Cướp")
        self.assertEqual(res["item"]["stock"], 10)
        self.assertEqual(res["item"]["max_per_user"], 4)
        self.assertEqual(res["item"]["description"], "Mô tả mới")

        with self.assertRaises(ShopError):
            self.db.update_shop_item(self.gid, target["id"], price=0)
        with self.assertRaises(ShopError):
            self.db.update_shop_item(self.gid, 999999, price=100)

    def test_rob_shield_auto_triggers_and_reflects_fine(self):
        self.db.seed_default_shop_items(self.gid)
        self.db.credit(self.gid, 10, 2000)  # robber
        self.db.credit(self.gid, 20, 1000)  # target
        self.assertTrue(
            self.db.grant_inventory_by_effect(self.gid, 20, "rob_shield", 1)
        )

        res = self.db.execute_rob(
            self.gid,
            10,
            20,
            success=True,  # even if RNG rolled success, shield blocks it!
            steal_pct=20,
            fine_pct=20,
            min_target_wallet=200,
            cooldown_sec=3600,
        )
        self.assertFalse(res["success"])
        self.assertTrue(res["shield_triggered"])
        self.assertEqual(res["shield_remaining"], 0)
        # eff_fine_pct = 20 * 1.5 = 30% of robber's 2000 = 600
        self.assertEqual(res["amount"], 600)
        self.assertEqual(self.db.get_wallet(self.gid, 10)["balance"], 1400)
        self.assertEqual(self.db.get_wallet(self.gid, 20)["balance"], 1600)
        self.assertEqual(
            self.db.count_inventory_by_effect(self.gid, 20, "rob_shield"), 0
        )

    def test_streak_freeze_auto_preserves_daily_streak(self):
        self.db.seed_default_shop_items(self.gid)
        self.assertTrue(
            self.db.grant_inventory_by_effect(self.gid, 30, "streak_freeze", 1)
        )

        d1 = self.db.claim_daily(
            self.gid,
            30,
            base=100,
            streak_bonus=20,
            streak_cap=500,
            today_override="2026-12-01",
        )
        self.assertEqual(d1["streak"], 1)
        self.assertFalse(d1["freeze_used"])

        # Skip 2026-12-02, claim on 2026-12-03 -> streak freeze saves streak!
        d2 = self.db.claim_daily(
            self.gid,
            30,
            base=100,
            streak_bonus=20,
            streak_cap=500,
            today_override="2026-12-03",
        )
        self.assertEqual(d2["streak"], 2)
        self.assertTrue(d2["freeze_used"])
        self.assertEqual(
            self.db.count_inventory_by_effect(self.gid, 30, "streak_freeze"), 0
        )

    def test_pve_insurance_single_and_24h(self):
        self.db.seed_default_shop_items(self.gid)
        self.db.credit(self.gid, 40, 5000)

        # Single-use insurance (35% cashback)
        self.assertTrue(
            self.db.grant_inventory_by_effect(self.gid, 40, "casino_insurance", 1)
        )
        loss1 = self.db.play_instant_pve(
            self.gid, 40, "coinflip", bet=1000, payout=0, won=False
        )
        self.assertEqual(loss1["insurance_refund"], 350)
        self.assertEqual(self.db.get_wallet(self.gid, 40)["balance"], 4350)
        self.assertEqual(
            self.db.count_inventory_by_effect(self.gid, 40, "casino_insurance"), 0
        )

        # 24h insurance buff (25% cashback repeatedly without consuming buff)
        self.db.set_timed_buff(self.gid, 40, "casino_insurance_24h", 86400, stack=True)
        loss2 = self.db.play_instant_pve(
            self.gid, 40, "dice", bet=1000, payout=0, won=False
        )
        loss3 = self.db.play_instant_pve(
            self.gid, 40, "slots", bet=800, payout=0, won=False
        )
        self.assertEqual(loss2["insurance_refund"], 250)
        self.assertEqual(loss3["insurance_refund"], 200)
        # 4350 - 1000 + 250 - 800 + 200 = 3000
        self.assertEqual(self.db.get_wallet(self.gid, 40)["balance"], 3000)
        self.assertIsNotNone(
            self.db.get_active_buff(self.gid, 40, "casino_insurance_24h")
        )

    def test_buffs_and_dashboard_badges(self):
        self.db.set_timed_buff(self.gid, 50, "activity_boost", 3600)
        self.db.set_persistent_buff(
            self.gid, 50, "dashboard_badge", meta={"label": "VIP", "color": "#f59e0b"}
        )
        buffs = self.db.get_all_user_buffs(self.gid, 50)
        self.assertIn("activity_boost", buffs)
        badges = self.db.get_all_dashboard_badges(self.gid)
        self.assertEqual(badges["50"]["label"], "VIP")
        self.assertEqual(badges["50"]["color"], "#f59e0b")

    def test_taixiu_rounds_history_and_soi_cau(self):
        # 4 consecutive Tai rounds (oldest -> newest)
        for idx in range(1, 5):
            self.db.record_taixiu_round(
                self.gid,
                idx,
                4,
                4,
                5,
                pvp_tai_total=500,
                pvp_xiu_total=300,
                pve_total=200,
            )
        hist = self.db.get_taixiu_history(self.gid, limit=20)
        self.assertEqual(len(hist), 4)
        self.assertEqual(hist[0]["round_no"], 4)

        cau = analyze_taixiu_cau(hist)
        self.assertEqual(cau["total_rounds"], 4)
        self.assertEqual(cau["stats_20"]["tai"], 4)
        self.assertIn("cầu bệt", cau["pattern"].lower())
        self.assertIn("4 tay", cau["pattern"])

    def test_bank_deposit_cap_enforcement(self):
        self.db.credit(self.gid, 60, 2500)
        w1 = self.db.bank_move(self.gid, 60, 700, direction="deposit", max_bank=1000)
        self.assertEqual(w1["balance"], 1800)
        self.assertEqual(w1["bank"], 700)

        # Exceeds max_bank (700 + 400 > 1000)
        with self.assertRaises(EconomyError):
            self.db.bank_move(self.gid, 60, 400, direction="deposit", max_bank=1000)

        # Fill exact remaining 300
        w2 = self.db.bank_move(self.gid, 60, 300, direction="deposit", max_bank=1000)
        self.assertEqual(w2["bank"], 1000)
        self.assertEqual(w2["balance"], 1500)

        # Already full
        with self.assertRaises(EconomyError):
            self.db.bank_move(self.gid, 60, 1, direction="deposit", max_bank=1000)

        # Withdraw still works normally
        w3 = self.db.bank_move(self.gid, 60, 400, direction="withdraw", max_bank=1000)
        self.assertEqual(w3["bank"], 600)
        self.assertEqual(w3["balance"], 1900)

    def test_cultivation_realms_pity_hard_caps_and_breakthrough(self):
        # Verify x2 Tu Vi & x2 Breakthrough fee thresholds
        self.assertEqual(REALMS[1]["exp"], 3000)
        self.assertEqual(REALMS[1]["fee"], 1000)
        self.assertEqual(REALMS[7]["exp"], 440000)
        self.assertEqual(REALMS[7]["fee"], 70000)

        # Pity roll guarantees at least 1 orange or red
        guaranteed = roll_innate_destinies(3, guarantee_orange_plus=True)
        self.assertEqual(len(guaranteed), 3)
        self.assertIn(guaranteed[0].rarity, ("orange", "red"))

        # Hard cap verification even when stacking strong destinies
        mods = compute_modifiers(
            [
                "co_than_chi_khi",  # +20% activity, -15% work_cd
                "quy_coc_noi_mon",  # +15% activity
                "linh_khi_tu_the",  # +12% activity (total 47% -> capped 45%)
                "tai_than_chieu_co",  # +30% activity
                "tu_bao_bon",  # +50% bank_cap
                "kim_chung_trao",  # +25% bank_cap
                "linh_thach_ho_the",  # +30% bank_cap (total 105% -> capped 100%)
            ]
        )
        self.assertEqual(mods["activity_coin_pct"], 45)
        self.assertEqual(mods["bank_cap_pct"], 100)

        # Save innate & advance to Luyện Khí (3,000 EXP, 1,000 coin fee)
        self.db.seed_default_shop_items(self.gid)
        self.db.save_innate_destinies(
            self.gid,
            70,
            [
                (0, "co_than_chi_khi", "red", False),
                (1, "tu_bao_bon", "red", False),
                (2, "cham_chi", "green", False),
            ],
            decrement_free=True,
            pity_action="reset",
        )
        # Try breakthrough before enough EXP -> fails
        with self.assertRaises(EconomyError):
            self.db.perform_breakthrough(self.gid, 70, "nghich_thien_chuyen_van")

        self.db.add_cultivation_exp(self.gid, 70, 3000)
        self.db.credit(self.gid, 70, 5000)
        bt = self.db.perform_breakthrough(self.gid, 70, "nghich_thien_chuyen_van")
        self.assertEqual(bt["realm"]["name"], "Luyện Khí")
        self.assertEqual(bt["balance_after"], 4000)
        self.assertTrue(bt["gained_slot"])

        # Acquired destiny limit max 2 + Tinh Tam Dan clearing gray debuffs
        self.db.add_acquired_destiny(self.gid, 70, "dao_tam_bat_on")
        self.db.add_acquired_destiny(self.gid, 70, "tai_than_chieu_co")
        self.db.add_acquired_destiny(self.gid, 70, "lo_tai_dao_hoa")
        prof = self.db.get_cultivation_profile(self.gid, 70)
        self.assertEqual(len(prof["acquired"]), 2)
        cleared = self.db.clear_gray_acquired_destinies(self.gid, 70)
        self.assertGreaterEqual(cleared, 1)

        # Nghịch Thiên Chuyển Vận daily PvE reversal (50% of >=1,000 loss once/day)
        loss_rev = self.db.play_instant_pve(
            self.gid, 70, "coinflip", bet=2000, payout=0, won=False
        )
        self.assertEqual(loss_rev["insurance_refund"], 1000)
        # Second large loss on the same day should NOT trigger reversal again
        loss_rev2 = self.db.play_instant_pve(
            self.gid, 70, "coinflip", bet=1500, payout=0, won=False
        )
        self.assertEqual(loss_rev2["insurance_refund"], 0)

        # Shop discount (10% via Thiên Cơ Thần Toán, except mute_special_30m)
        items = {it["effect_code"]: it for it in self.db.list_shop_items(self.gid)}
        disc_buy = self.db.buy_shop_item(
            self.gid, 70, items["rob_shield"]["id"], discount_pct=10
        )
        self.assertEqual(disc_buy["item"]["price"], 450)
        self.db.credit(self.gid, 70, 25000)
        special_buy = self.db.buy_shop_item(
            self.gid, 70, items["mute_special_30m"]["id"], discount_pct=10
        )
        self.assertEqual(special_buy["item"]["price"], 20000)

    def test_bank_pct_cap_safe_floor_withdraw_fee_and_cooldown(self):
        # Safe floor protects newbies (400 net_worth * 65% = 260, but safe_floor=500 -> cap=500)
        self.assertEqual(
            compute_effective_bank_cap(
                400, max_bank_balance=0, max_bank_pct=65, safe_floor=500
            ),
            500,
        )
        # Combined abs_cap and pct_cap takes minimum
        self.assertEqual(
            compute_effective_bank_cap(
                10000, max_bank_balance=8000, max_bank_pct=65, safe_floor=500
            ),
            6500,
        )
        self.assertEqual(
            compute_effective_bank_cap(
                10000, max_bank_balance=5000, max_bank_pct=65, safe_floor=500
            ),
            5000,
        )

        # Khí Vận bank_pct_bonus + bank_fee_reduce_pct caps
        mods = compute_modifiers(
            ["tu_bao_bon", "kim_chung_trao", "ngan_kho_chuyen_gia"]
        )
        self.assertEqual(mods["bank_pct_bonus"], 20)
        self.assertEqual(mods["bank_fee_reduce_pct"], 100)

        # Deposit capped at 65% of 2,000 = 1,300
        self.db.credit(self.gid, 80, 2000)
        with self.assertRaises(EconomyError):
            self.db.bank_move(
                self.gid, 80, 1400, direction="deposit", max_bank_pct=65, safe_floor=500
            )
        dep = self.db.bank_move(
            self.gid, 80, 1300, direction="deposit", max_bank_pct=65, safe_floor=500
        )
        self.assertEqual(dep["bank"], 1300)
        self.assertEqual(dep["balance"], 700)

        # Withdraw applies 2% fee and enforces cooldown
        wd = self.db.bank_move(
            self.gid,
            80,
            1000,
            direction="withdraw",
            withdraw_fee_pct=2,
            withdraw_cooldown_sec=900,
        )
        self.assertEqual(wd["fee"], 20)
        self.assertEqual(wd["received"], 980)
        self.assertEqual(wd["bank"], 300)
        self.assertEqual(wd["balance"], 1680)
        self.assertGreater(wd["next_withdraw_ts"], 0)

        with self.assertRaises(CooldownError):
            self.db.bank_move(
                self.gid,
                80,
                100,
                direction="withdraw",
                withdraw_fee_pct=2,
                withdraw_cooldown_sec=900,
            )

    def test_reminders_follow_current_wallet_and_survive_restart(self):
        gid, uid = self.gid, 206
        with patch("utils.economy_db.time.time", return_value=10000):
            self.db.claim_work(gid, uid, reward=100, cooldown_sec=1800)
            self.db.credit(gid, 207, 5000)
            self.db.attempt_steal_cccd(gid, uid, 207, guessed_correctly=False)
            self.assertEqual(self.db.get_reminders(gid, uid), set())
            self.db.set_reminder(gid, uid, "work", True)
            self.db.set_reminder(gid, uid, "id steal", True)
            self.assertEqual(self.db.get_reminders(gid + 1, uid), set())
            self.assertEqual(self.db.get_reminders(gid, 207), set())

        db = EconomyDB(self.db.db_path)
        self.assertEqual(db.get_reminders(gid, uid), {"work", "id steal"})
        with patch("utils.economy_db.time.time", return_value=11800):
            pending = db.due_reminders()
            self.assertEqual(pending, [(gid, uid, "work", 10000)])
            db.reset_work_cooldown(gid, uid)
            self.assertFalse(db.claim_reminder(*pending[0]))
            db.claim_work(gid, uid, reward=100, cooldown_sec=1800)
            self.assertEqual(db.due_reminders(), [])

        with patch("utils.economy_db.time.time", return_value=17200):
            due = {item[2]: item for item in db.due_reminders()}
            self.assertEqual(set(due), {"work", "id steal"})
            db.set_reminder(gid, uid, "work", False)
            self.assertFalse(db.claim_reminder(*due["work"]))
            self.assertTrue(db.claim_reminder(*due["id steal"]))
            self.assertFalse(self.db.claim_reminder(*due["id steal"]))
            db.set_reminder(gid, uid, "work", True)
            self.assertEqual(db.due_reminders(), [])

    def test_reminder_command_and_delivery(self):
        member = types.SimpleNamespace(id=65, send=AsyncMock())
        guild = types.SimpleNamespace(
            id=self.gid, name="Guild", unavailable=False, get_member=lambda uid: member
        )
        bot = types.SimpleNamespace(is_ready=lambda: True, get_guild=lambda gid: guild)
        inter = types.SimpleNamespace(
            author=member,
            guild=guild,
            response=types.SimpleNamespace(send_message=AsyncMock()),
        )
        with patch("cogs.Economy.cooldowns.get_economy_db", return_value=self.db):
            cog = CooldownCommands(bot)

        async def run():
            await cog.reminder.callback(cog, inter, "work", True)
            self.assertTrue(inter.response.send_message.await_args.kwargs["ephemeral"])
            with patch("utils.economy_db.time.time", return_value=10000):
                self.db.claim_work(self.gid, member.id, reward=100, cooldown_sec=1800)
                await cog.reminder_loop()
                member.send.assert_not_awaited()
            with patch("utils.economy_db.time.time", return_value=11800):
                await cog.reminder_loop()
                await cog.reminder_loop()
                member.send.assert_awaited_once()
                self.assertIn("/work", member.send.await_args.kwargs["embed"].title)
                self.assertIn(
                    guild.name, member.send.await_args.kwargs["embed"].description
                )
            # A player blocking DMs should not break future dispatch or retry every tick.
            member.send.side_effect = disnake.Forbidden(
                types.SimpleNamespace(status=403, reason="Forbidden"), "DMs off"
            )
            with patch("utils.economy_db.time.time", return_value=12000):
                self.db.claim_work(self.gid, member.id, reward=100, cooldown_sec=1800)
            with patch("utils.economy_db.time.time", return_value=13800):
                await cog.reminder_loop()
                await cog.reminder_loop()
            self.assertEqual(member.send.await_count, 2)
            await cog.reminder.callback(cog, inter, "work", False)
            self.assertEqual(self.db.get_reminders(self.gid, member.id), set())

        asyncio.run(run())

    def test_rob_dm_and_inventory(self):
        guild = types.SimpleNamespace(id=self.gid, name="TestGuild")
        avatar = types.SimpleNamespace(url="https://example.com/avatar.png")
        thief = types.SimpleNamespace(
            id=11, display_name="T", mention="<@11>", display_avatar=avatar
        )
        victim = types.SimpleNamespace(
            id=12,
            bot=False,
            display_name="V",
            mention="<@12>",
            display_avatar=avatar,
            send=AsyncMock(),
        )
        inter = types.SimpleNamespace(
            guild=guild,
            author=thief,
            channel=None,
            response=types.SimpleNamespace(send_message=AsyncMock()),
        )
        self.db.credit(self.gid, victim.id, 5000)
        self.db.seed_default_shop_items(self.gid)
        with patch("cogs.Economy.economy.get_economy_db", return_value=self.db):
            cog = EconomyCommands(None)
        with (
            patch("cogs.Economy.economy.emit_log", new_callable=AsyncMock),
            patch("cogs.Economy.economy.random.randint", side_effect=[1, 20]),
        ):
            asyncio.run(cog.rob.callback(cog, inter, victim))
        victim.send.assert_awaited_once()
        dm = victim.send.await_args.kwargs["embed"].description
        self.assertIn(thief.mention, dm)
        self.assertIn("1,000", dm)
        self.assertIn("4,000", dm)

        self.db.grant_inventory_by_effect(self.gid, victim.id, "cccd_shield", 2)
        shop = ShopCommands.__new__(ShopCommands)
        shop.db = self.db
        asyncio.run(shop._run_inventory(inter, victim))
        stock = inter.response.send_message.await_args.kwargs["embed"].fields[0].value
        self.assertIn("Bảo Vệ CCCD", stock)
        self.assertIn("x2", stock)
        self.assertIn("70%", stock)

    def test_destiny_cooldown_reduction_and_cooldowns_display(self):
        # Đạo Chích Chi Tổ (-20% /rob CD) + Thần Hành Bách Biến (-18% /work CD, -15% /rob CD)
        mods = compute_modifiers(["dao_chich_chi_to", "than_hanh_bach_bien"])
        self.assertEqual(mods["rob_cd_reduce_pct"], 35)
        self.assertEqual(mods["work_cd_reduce_pct"], 18)

        self.assertEqual(compute_effective_cooldown(7200, 35), 4680)
        self.assertEqual(compute_effective_cooldown(7200, 20), 5760)
        self.assertEqual(compute_effective_cooldown(1800, 18), 1476)
        self.assertEqual(compute_effective_cooldown(60, 35), 60)

        # Persist innate + breakthrough destinies and verify DB modifiers
        uid = 90
        self.db.save_innate_destinies(
            self.gid,
            uid,
            [
                (0, "dao_chich_chi_to", "orange", False),
                (1, "cham_chi", "green", False),
                (2, "binh_tam", "green", False),
            ],
            decrement_free=False,
            pity_action="none",
        )
        self.db.add_cultivation_exp(self.gid, uid, 3000)
        self.db.credit(self.gid, uid, 3000)
        self.db.perform_breakthrough(self.gid, uid, "than_hanh_bach_bien")

        db_mods = self.db.get_destiny_modifiers(self.gid, uid)
        self.assertEqual(db_mods["rob_cd_reduce_pct"], 35)
        self.assertEqual(db_mods["work_cd_reduce_pct"], 18)
        prof = self.db.get_cultivation_profile(self.gid, uid)
        self.assertEqual(prof["modifiers"]["rob_cd_reduce_pct"], 35)
        self.assertEqual(prof["modifiers"]["work_cd_reduce_pct"], 18)

        # Execute /rob with effective 4680s cooldown and verify next_rob_ts & CooldownError
        target_id = 91
        self.db.credit(self.gid, target_id, 1000)
        eff_rob_cd = compute_effective_cooldown(7200, db_mods["rob_cd_reduce_pct"])
        rob_res = self.db.execute_rob(
            self.gid,
            uid,
            target_id,
            success=True,
            steal_pct=20,
            fine_pct=25,
            min_target_wallet=100,
            cooldown_sec=eff_rob_cd,
        )
        w = self.db.get_wallet(self.gid, uid)
        self.assertEqual(rob_res["next_rob_ts"], w["last_rob_ts"] + 4680)

        with self.assertRaises(CooldownError) as ctx:
            self.db.execute_rob(
                self.gid,
                uid,
                target_id,
                success=True,
                steal_pct=20,
                fine_pct=25,
                min_target_wallet=100,
                cooldown_sec=eff_rob_cd,
            )
        self.assertLessEqual(ctx.exception.remaining_seconds, 4680)

        # Verify /cooldowns embed displays reduced rob timestamp and Khí Vận -35% (not 7200s / 2 hours)
        bot = types.SimpleNamespace(get_cog=lambda _name: None)
        with patch("cogs.Economy.cooldowns.get_economy_db", return_value=self.db):
            cog = CooldownCommands(bot)

        member = types.SimpleNamespace(
            id=uid,
            bot=False,
            display_name="DaoChichTester",
            display_avatar=types.SimpleNamespace(url="https://example.com/avatar.png"),
        )
        sent_payloads: list[dict] = []

        async def _send_message(**kwargs):
            sent_payloads.append(kwargs)

        inter = types.SimpleNamespace(
            guild=types.SimpleNamespace(id=self.gid),
            author=member,
            response=types.SimpleNamespace(
                send_message=AsyncMock(side_effect=_send_message)
            ),
        )
        asyncio.run(cog._run_cooldowns(inter, None))

        self.assertEqual(len(sent_payloads), 1)
        embed = sent_payloads[0]["embed"]
        cd_field = next(
            f for f in embed.fields if f.name == "Thời gian hồi lệnh Economy"
        )
        self.assertIn(f"<t:{w['last_rob_ts'] + 4680}:R>", cd_field.value)
        self.assertNotIn(f"<t:{w['last_rob_ts'] + 7200}:R>", cd_field.value)
        self.assertIn("Khí Vận -35%", cd_field.value)
        self.assertIn("Khí Vận -18%", cd_field.value)
        self.assertIn("/id steal", cd_field.value)
        self.assertIn("/id alias", cd_field.value)
        self.assertNotIn("Chat Coin", cd_field.value)
        self.assertFalse(any("dự trữ" in field.name for field in embed.fields))
        self.db.set_reminder(self.gid, uid, "rob", True)
        with patch("utils.economy_db.time.time", return_value=w["last_rob_ts"] + 4679):
            self.assertEqual(self.db.due_reminders(), [])
        with patch("utils.economy_db.time.time", return_value=w["last_rob_ts"] + 4680):
            self.assertEqual(
                self.db.due_reminders(), [(self.gid, uid, "rob", w["last_rob_ts"])]
            )

    def test_shop_bulk_buy_discount_limits_role_guard_and_refund(self):
        """Mua số lượng lớn trong /shop buy: tính tổng giá giảm giá, kiểm tra stock/max_per_user, chặn Role >1 & hoàn tiền."""
        from cogs.Economy.shop import ShopCommands

        uid = 909
        self.db.credit(self.gid, uid, 50_000)
        potion = self.db.create_shop_item(
            self.gid,
            name="Đại Hoàn Đan Test",
            price=1000,
            item_type="powerup",
            effect_code="pve_dai_hoan_dan",
            stock=6,
            max_per_user=8,
        )
        vip_role = self.db.create_shop_item(
            self.gid,
            name="VIP Role Bulk Guard",
            price=500,
            item_type="role",
            role_id=888,
            stock=5,
            max_per_user=5,
        )

        # Role item tuyệt đối không cho mua số lượng > 1
        with self.assertRaises(ShopError):
            self.db.buy_shop_item(self.gid, uid, vip_role["id"], quantity=2)

        # Vượt stock (muốn mua 7 khi kho chỉ còn 6) -> lỗi sạch, không trừ tiền
        with self.assertRaises(ShopError):
            self.db.buy_shop_item(self.gid, uid, potion["id"], quantity=7)
        self.assertEqual(self.db.get_wallet(self.gid, uid)["balance"], 50_000)

        # Mua số lượng lớn x4 có giảm giá Khí Vận 10% -> đơn giá 900, tổng 3,600, kho còn 2
        buy = self.db.buy_shop_item(
            self.gid, uid, potion["id"], quantity=4, discount_pct=10
        )
        self.assertEqual(buy["quantity"], 4)
        self.assertEqual(buy["unit_price"], 900)
        self.assertEqual(buy["total_price"], 3600)
        self.assertEqual(buy["original_total_price"], 4000)
        self.assertEqual(buy["owned_after"], 4)
        self.assertEqual(buy["balance_after"], 46_400)
        item_after = next(
            it for it in self.db.list_shop_items(self.gid) if it["id"] == potion["id"]
        )
        self.assertEqual(item_after["stock"], 2)

        # Kiểm tra /shop buy slash command với quantity=2 và discount note không bị ghi đè bởi extra_note
        inter = MagicMock()
        inter.guild = MagicMock(id=self.gid)
        inter.author = MagicMock(id=uid, display_name="BulkBuyer")
        inter.channel = MagicMock(id=1234)
        inter.response = MagicMock()
        inter.response.send_message = AsyncMock()

        async def _run_cmd():
            fake_bot = MagicMock()
            fake_bot.wait_until_ready = AsyncMock()
            cog = ShopCommands(fake_bot)
            cog.db = self.db
            try:
                with (
                    patch.object(
                        cog,
                        "_ensure_enabled",
                        new_callable=AsyncMock,
                        return_value=True,
                    ),
                    patch.object(
                        self.db,
                        "get_destiny_modifiers",
                        return_value={"shop_discount_pct": 10},
                    ),
                    patch("cogs.Economy.shop.emit_log", new_callable=AsyncMock),
                ):
                    await cog.shop_buy.callback(
                        cog, inter, item_id=potion["id"], quantity=2
                    )
            finally:
                cog.restore_expired_nicks.cancel()

        asyncio.run(_run_cmd())
        embed = inter.response.send_message.await_args.kwargs["embed"]
        self.assertIn("2× Đại Hoàn Đan Test", embed.description or "")
        self.assertIn("Khí Vận giảm **10%**", embed.description or "")
        self.assertIn("/pve khieuchien", embed.description or "")
        self.assertEqual(
            self.db.count_inventory_by_effect(self.gid, uid, "pve_dai_hoan_dan"), 6
        )

        # Kiểm tra giới hạn max_per_user (tăng stock lên 10, đang có 6/8 -> mua 3 phải bị chặn)
        self.db.update_shop_item(self.gid, potion["id"], stock=10)
        with self.assertRaises(ShopError):
            self.db.buy_shop_item(self.gid, uid, potion["id"], quantity=3)

        # Hoàn tiền bulk quantity=4 trả lại đủ tiền, kho và trừ đúng 4 khỏi inventory
        bal_before_ref = self.db.get_wallet(self.gid, uid)["balance"]
        self.db.refund_shop_purchase(self.gid, uid, potion["id"], 3600, quantity=4)
        self.assertEqual(
            self.db.get_wallet(self.gid, uid)["balance"], bal_before_ref + 3600
        )
        self.assertEqual(
            self.db.count_inventory_by_effect(self.gid, uid, "pve_dai_hoan_dan"), 2
        )
        item_ref = next(
            it for it in self.db.list_shop_items(self.gid) if it["id"] == potion["id"]
        )
        self.assertEqual(item_ref["stock"], 14)


class TestCasinoGameLogic(unittest.TestCase):
    def test_blackjack_aces(self):
        self.assertEqual(hand_value([Card("A", "♠"), Card("K", "♥")]), 21)
        self.assertTrue(is_natural_blackjack([Card("A", "♠"), Card("K", "♥")]))
        self.assertEqual(
            hand_value([Card("A", "♠"), Card("A", "♥"), Card("9", "♦")]), 21
        )
        self.assertEqual(
            hand_value([Card("A", "♠"), Card("9", "♥"), Card("5", "♣")]), 15
        )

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
