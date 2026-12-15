"""Automated tests for Mundane Jobs, Secret Beyonder Pathways, and CCCD Pawn/Steal + Anh Thơ Nụ Garnishment."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import random
import tempfile
import unittest

import config
from cogs.Economy.economy import parse_due_duration_seconds
from utils.economy_db import CooldownError, EconomyDB, EconomyError, InsufficientFundsError
from utils.pathway_data import (
    JOBS,
    LOTM_PATHWAY_IDS,
    PATHWAYS,
    POTION_PITY_WORKS,
    SEQUENCE_RULES,
    SPECIAL_PATHWAY_IDS,
    compute_breakthrough_chance,
    compute_pathway_drop_weights,
    roll_pathway_potion_drop,
)


class TestPathwayDataAndMath(unittest.TestCase):
    def test_exact_custom_jobs_and_pathway_names(self):
        self.assertEqual(len(JOBS), 7)
        self.assertEqual(len(PATHWAYS), 7)
        self.assertEqual(len(LOTM_PATHWAY_IDS), 4)
        self.assertEqual(len(SPECIAL_PATHWAY_IDS), 3)

        # Verify exact user-specified job names
        job_names = {j.name for j in JOBS.values()}
        self.assertEqual(
            job_names,
            {
                "sì cam mơ",
                "congan",
                "cò đất",
                "it sinh năm 96",
                "nhân viên trọng loan",
                "cac chau an nhieu lam",
                "quan net dũng gầy",
            },
        )

        # Verify exact user-specified custom pathway strings (untouched spelling/diacritics)
        self.assertEqual(PATHWAYS["phong_phap"].name, "con đường hậu duệ phong pháp")
        self.assertEqual(PATHWAYS["phong_phap"].sequence_name(9), "gieo 3 con xúc xắc")
        self.assertEqual(PATHWAYS["phong_phap"].sequence_name(0), "vin vượng")

        self.assertEqual(PATHWAYS["thong_tri_vn"].name, "con duong thong tri viet nam")
        self.assertEqual(PATHWAYS["thong_tri_vn"].sequence_name(9), "minh huy")
        self.assertEqual(PATHWAYS["thong_tri_vn"].sequence_name(6), "congandanhdan")
        self.assertEqual(PATHWAYS["thong_tri_vn"].sequence_name(0), "to lam")

        self.assertEqual(PATHWAYS["com_chuot"].name, "con đường thừa kế cơm chuột")
        self.assertEqual(PATHWAYS["com_chuot"].sequence_name(9), "vào net lần đầu")
        self.assertEqual(PATHWAYS["com_chuot"].sequence_name(0), "com chuot lao to")

    def test_drop_weights_and_beyonder_reduction(self):
        # Mortal with cò đất: 15% LOTM + 10% Special + 2% affinity (phong_phap) = 27%
        w_codat = compute_pathway_drop_weights("codat", is_beyonder=False)
        self.assertAlmostEqual(sum(w_codat.values()), 0.27, places=6)
        self.assertAlmostEqual(w_codat["phong_phap"], (0.10 / 3) + 0.02, places=6)
        self.assertAlmostEqual(w_codat["thong_tri_vn"], 0.10 / 3, places=6)
        self.assertAlmostEqual(w_codat["fool"], 0.15 / 4, places=6)

        # Beyonder who already drank phong_phap: reduced rate and excludes current pathway
        w_bey = compute_pathway_drop_weights("codat", is_beyonder=True, current_pathway_id="phong_phap")
        self.assertNotIn("phong_phap", w_bey)
        self.assertLess(sum(w_bey.values()), 0.10)

    def test_pity_guarantee_still_allows_off_banner(self):
        # Guaranteed drop always returns a PathwayDef, and across 100 rolls includes off-banner pathways
        rng = random.Random(42)
        picks = {
            roll_pathway_potion_drop("codat", is_beyonder=False, guaranteed=True, rng=rng).id
            for _ in range(100)
        }
        self.assertIn("phong_phap", picks)
        self.assertGreater(len(picks), 1)

    def test_decreasing_breakthrough_caps_and_increasing_work_bonus(self):
        self.assertEqual(compute_breakthrough_chance(8, 100), 100.0)
        self.assertEqual(compute_breakthrough_chance(7, 100), 85.0)
        self.assertEqual(compute_breakthrough_chance(7, 50), 42.5)
        self.assertEqual(compute_breakthrough_chance(0, 100), 15.0)
        # Higher sequence (smaller number) always gives strictly higher /work bonus
        for seq in range(9, 0, -1):
            self.assertGreater(
                SEQUENCE_RULES[seq - 1]["work_bonus_pct"],
                SEQUENCE_RULES[seq]["work_bonus_pct"],
            )


class TestPathwayAndCccdDB(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db = EconomyDB(Path(self._tmpdir.name) / "economy.db")
        self.gid = 2026

    def tearDown(self):
        self._tmpdir.cleanup()

    def test_80_work_pity_and_awaken_advance_switch(self):
        uid = 101
        self.db.set_mundane_job(self.gid, uid, "codat")

        # Force non-drop RNG (always 0.99) until 80th work triggers pity
        class HighRng(random.Random):
            def random(self):
                return 0.99

        hrng = HighRng()
        for step in range(1, POTION_PITY_WORKS):
            res = self.db.process_work_pathway_tick(self.gid, uid, rng=hrng)
            self.assertIsNone(res["dropped_potion_id"])
            self.assertEqual(res["profile"]["potion_pity"], step)

        # 80th work must trigger guaranteed drop + first_discovery = True
        pity_res = self.db.process_work_pathway_tick(self.gid, uid, rng=hrng)
        self.assertIsNotNone(pity_res["dropped_potion_id"])
        self.assertTrue(pity_res["first_discovery"])
        self.assertTrue(pity_res["hit_pity"])
        self.assertEqual(pity_res["profile"]["potion_pity"], 0)
        dropped_id = pity_res["dropped_potion_id"]

        # Drink stashed potion -> becomes Seq 9 Phi Phàm Nhân
        awk = self.db.drink_stashed_potion(self.gid, uid, dropped_id)
        self.assertEqual(awk["profile"]["sequence_num"], 9)
        self.assertTrue(awk["profile"]["seq_info"]["is_beyonder"])

        # Advance Seq 9 -> Seq 8 after full digestion + material
        for _ in range(8):
            self.db.process_work_pathway_tick(self.gid, uid, digestion_chance=1.0, material_chance=1.0, rng=random.Random(1))
        adv = self.db.advance_pathway(self.gid, uid, rng=random.Random(1))
        self.assertTrue(adv["success"])
        self.assertEqual(adv["new_seq"], 8)

        # Drop another pathway into stash & buy pathway_switch (5,000) to switch while keeping Seq 8
        other_pid = "thong_tri_vn" if dropped_id != "thong_tri_vn" else "com_chuot"
        # Seed default shop items and buy pathway_switch
        self.db.seed_default_shop_items(self.gid)
        items = self.db.list_shop_items(self.gid)
        switch_item = next(it for it in items if it["effect_code"] == "pathway_switch")
        self.assertEqual(switch_item["price"], 5000)
        self.db.credit(self.gid, uid, 6000)
        self.db.buy_shop_item(self.gid, uid, switch_item["id"])

        # Put another pathway potion into stash via direct pity tick with low RNG
        class PickOtherRng(random.Random):
            def random(self):
                return 0.0

        tick2 = self.db.process_work_pathway_tick(self.gid, uid, rng=PickOtherRng())
        stashed_other = tick2["dropped_potion_id"]
        self.assertIsNotNone(stashed_other)
        self.assertNotEqual(stashed_other, dropped_id)

        sw = self.db.switch_pathway_with_item(self.gid, uid, stashed_other)
        self.assertEqual(sw["new_pathway_id"], stashed_other)
        # Must KEEP current Sequence 8!
        self.assertEqual(sw["sequence_num"], 8)

    def test_cccd_pawn_redeem_and_anh_tho_nu_garnishment(self):
        borrower, owner = 201, 202
        # Owner has 6,000 in wallet + 4,000 in bank = 10,000 net worth
        self.db.credit(self.gid, owner, 10000)
        self.db.bank_move(self.gid, owner, 4000, direction="deposit")

        # Pawn CCCD at t=1000 -> borrower gets 10% = 1,000; owner owes 120% = 1,200 due at t=8200
        pawn = self.db.pawn_cccd(self.gid, borrower, owner, now_override=1000)
        self.assertEqual(pawn["borrowed_amount"], 1000)
        self.assertEqual(pawn["redeem_total"], 1200)
        self.assertEqual(self.db.get_wallet(self.gid, borrower)["balance"], 1000)

        # Cannot pawn twice while active
        with self.assertRaises(EconomyError):
            self.db.pawn_cccd(self.gid, borrower, owner, now_override=1100)

        # Redeem cleanly before due time
        redeem = self.db.redeem_cccd(self.gid, owner)
        self.assertEqual(redeem["paid"], 1200)
        self.assertIsNone(self.db.get_cccd_loan(self.gid, owner))

        # Now pawn again with past due_ts so Anh Thơ Nụ is immediately overdue!
        self.db.pawn_cccd(self.gid, borrower, owner, due_seconds=60, now_override=1000)
        # Current real time >> 1060 -> overdue! Every incoming credit must be garnished!
        loan_before = self.db.get_cccd_loan(self.gid, owner)
        self.assertTrue(loan_before["is_overdue"])
        debt_total = loan_before["debt_remaining"]
        bal_before = self.db.get_wallet(self.gid, owner)["balance"]

        # Credit 300 -> Anh Thơ Nụ seizes all 300 immediately!
        w_after = self.db.credit(self.gid, owner, 300)
        self.assertEqual(w_after["balance"], bal_before)
        loan_mid = self.db.get_cccd_loan(self.gid, owner)
        self.assertEqual(loan_mid["debt_remaining"], debt_total - 300)

        # Claim work for more than remaining debt -> clears debt & keeps surplus
        work_res = self.db.claim_work(self.gid, owner, reward=debt_total, cooldown_sec=60)
        self.assertEqual(work_res["garnished"], debt_total - 300)
        self.assertEqual(work_res["debt_remaining"], 0)
        self.assertIsNone(self.db.get_cccd_loan(self.gid, owner))

    def test_tromcccd_shield_and_cooldown(self):
        thief, victim = 301, 302
        self.db.credit(self.gid, victim, 5000)
        self.db.seed_default_shop_items(self.gid)
        items = self.db.list_shop_items(self.gid)
        shield_item = next(it for it in items if it["effect_code"] == "cccd_shield")
        self.assertEqual(shield_item["price"], 1500)
        self.db.buy_shop_item(self.gid, victim, shield_item["id"])

        class FixedRng(random.Random):
            def __init__(self, seq):
                super().__init__(0)
                self._it = iter(seq)

            def random(self):
                return next(self._it)

        # Wrong alias guess fails immediately and does NOT consume target's cccd_shield
        wrong_res = self.db.attempt_steal_cccd(
            self.gid, thief, victim, guessed_correctly=False, now_override=1000
        )
        self.assertFalse(wrong_res["success"])
        self.assertTrue(wrong_res["wrong_alias"])
        self.assertEqual(self.db.count_inventory_by_effect(self.gid, victim, "cccd_shield"), 1)

        # Correct alias guess + RNG 0.50 (< 0.70) -> blocked by Bảo Vệ CCCD shield
        res1 = self.db.attempt_steal_cccd(
            self.gid, thief, victim, guessed_correctly=True, shield_block_chance=0.70, rng=FixedRng([0.50]), now_override=10000
        )
        self.assertTrue(res1["blocked_by_shield"])
        self.assertFalse(res1["success"])
        self.assertEqual(self.db.count_inventory_by_effect(self.gid, victim, "cccd_shield"), 0)

        # Immediate second attempt hits cooldown
        with self.assertRaises(CooldownError):
            self.db.attempt_steal_cccd(self.gid, thief, victim, now_override=10100)

        # Buy another shield -> RNG 0.85 (>= 0.70) pierces shield, then RNG 0.10 (< 0.30) succeeds!
        self.db.credit(self.gid, victim, 2000)
        self.db.buy_shop_item(self.gid, victim, shield_item["id"])
        res2 = self.db.attempt_steal_cccd(
            self.gid,
            thief,
            victim,
            guessed_correctly=True,
            shield_block_chance=0.70,
            rng=FixedRng([0.85, 0.10]),
            now_override=20000,
        )
        self.assertTrue(res2["success"])
        self.assertFalse(res2["blocked_by_shield"])
        self.assertTrue(res2["shield_broken"])
        self.assertIsNotNone(self.db.get_cccd_loan(self.gid, victim))

    def test_cccd_alias_and_3_choice_quiz_and_rob_shield_70_pct(self):
        # 1-2 word alias validation + 2h cooldown
        r1 = self.db.set_cccd_alias(self.gid, 501, "nhã nhã", cooldown_sec=7200, now_override=1000)
        self.assertEqual(r1["alias"], "nhã nhã")
        with self.assertRaises(CooldownError):
            self.db.set_cccd_alias(self.gid, 501, "nhã mới", cooldown_sec=7200, now_override=2000)
        with self.assertRaises(EconomyError):
            self.db.set_cccd_alias(self.gid, 502, "một hai ba", cooldown_sec=7200, now_override=1000)

        self.db.set_cccd_alias(self.gid, 502, "dũng gầy", cooldown_sec=7200, now_override=1000)
        self.db.set_cccd_alias(self.gid, 503, "cò đất", cooldown_sec=7200, now_override=1000)

        quiz = self.db.get_cccd_alias_quiz(self.gid, 501, rng=random.Random(7))
        self.assertEqual(quiz["target_alias"], "nhã nhã")
        self.assertEqual(len(quiz["choices"]), 3)
        self.assertEqual(len(set(quiz["choices"])), 3)
        self.assertIn("nhã nhã", quiz["choices"])

        # User who has NOT set a custom alias must NOT leak their Discord display_name!
        unset_info = self.db.get_cccd_alias(self.gid, 599)
        self.assertFalse(unset_info["is_custom"])
        unset_quiz = self.db.get_cccd_alias_quiz(self.gid, 599, fallback_name="Nguyen Van A", rng=random.Random(9))
        self.assertEqual(unset_quiz["target_alias"], unset_info["alias"])
        self.assertNotIn("Nguyen Van", unset_quiz["choices"])
        self.assertEqual(len(set(unset_quiz["choices"])), 3)

        # Rob Shield 70% block vs 30% pierced
        robber, victim = 601, 602
        self.db.credit(self.gid, robber, 2000)
        self.db.credit(self.gid, victim, 2000)
        self.db.seed_default_shop_items(self.gid)
        self.db.grant_inventory_by_effect(self.gid, victim, "rob_shield", 1)

        class PierceRng(random.Random):
            def random(self):
                return 0.85

        rob_res = self.db.execute_rob(
            self.gid,
            robber,
            victim,
            success=True,
            steal_pct=20,
            fine_pct=25,
            min_target_wallet=100,
            cooldown_sec=60,
            shield_block_chance=0.70,
            rng=PierceRng(),
        )
        self.assertTrue(rob_res["success"])
        self.assertFalse(rob_res["shield_triggered"])
        self.assertTrue(rob_res["shield_broken"])
        self.assertEqual(self.db.count_inventory_by_effect(self.gid, victim, "rob_shield"), 0)

    def test_pathway_and_cccd_runtime_config_patch(self):
        orig_cfg_file = config.CONFIG_FILE
        orig_runtime = deepcopy(config.RUNTIME_SETTINGS)
        try:
            config.CONFIG_FILE = Path(self._tmpdir.name) / "server_config.json"
            config.reset_setting()
            changes = config.update_config_patch(
                {
                    "PATHWAY_CONFIG.lotm_drop_chance": 0.25,
                    "PATHWAY_CONFIG.digestion_chance": 0.80,
                    "PATHWAY_CONFIG.potion_pity_works": 50,
                    "CCCD_CONFIG.steal_success_chance": 0.45,
                    "CCCD_CONFIG.steal_cooldown_sec": 3600,
                    "CCCD_CONFIG.cccd_shield_block_chance": 0.65,
                    "CCCD_CONFIG.alias_cooldown_sec": 3600,
                    "ECONOMY_CONFIG.rob_shield_block_chance": 0.65,
                }
            )
            self.assertEqual(len(changes), 8)
            self.assertEqual(config.get_nested("PATHWAY_CONFIG.digestion_chance"), 0.80)
            self.assertEqual(config.get_nested("CCCD_CONFIG.steal_success_chance"), 0.45)
            self.assertEqual(config.get_nested("CCCD_CONFIG.steal_cooldown_sec"), 3600)
        finally:
            config.CONFIG_FILE = orig_cfg_file
            config.RUNTIME_SETTINGS.clear()
            config.RUNTIME_SETTINGS.update(orig_runtime)
            config._sync_globals()

    def test_p2p_borrow_id_lender_terms_repayment_and_garnish_forwarding(self):
        # Verify due-duration parser supports '2h', '30m', '1d', and plain minutes '120'
        self.assertEqual(parse_due_duration_seconds("30m"), 1800)
        self.assertEqual(parse_due_duration_seconds("2h"), 7200)
        self.assertEqual(parse_due_duration_seconds("120"), 7200)
        self.assertEqual(parse_due_duration_seconds("1d"), 86400)

        debtor, lender = 401, 402
        self.db.credit(self.gid, lender, 10000)

        # Debtor mortgages their CCCD to borrow 2,000 from lender at 25% interest (redeem = 2,500)
        loan = self.db.create_p2p_cccd_loan(
            self.gid,
            debtor,
            lender,
            amount=2000,
            interest_pct=25,
            due_seconds=3600,
            now_override=1000,
        )
        self.assertEqual(loan["borrowed_amount"], 2000)
        self.assertEqual(loan["redeem_total"], 2500)
        self.assertEqual(self.db.get_wallet(self.gid, lender)["balance"], 8000)
        self.assertEqual(self.db.get_wallet(self.gid, debtor)["balance"], 2000)

        # Since real time >> 1000 + 3600, loan is overdue -> Anh Thơ Nụ garnishes debtor's income
        # and forwards seized coins straight back to the lender!
        self.db.credit(self.gid, debtor, 1000)
        self.assertEqual(self.db.get_wallet(self.gid, debtor)["balance"], 2000)
        self.assertEqual(self.db.get_wallet(self.gid, lender)["balance"], 9000)
        self.assertEqual(self.db.get_cccd_loan(self.gid, debtor)["debt_remaining"], 1500)

        # Debtor redeems remaining 1,500 -> lender receives the rest (total 10,500 = +500 interest profit!)
        redeem = self.db.redeem_cccd(self.gid, debtor)
        self.assertEqual(redeem["paid"], 1500)
        self.assertEqual(self.db.get_wallet(self.gid, debtor)["balance"], 500)
        self.assertEqual(self.db.get_wallet(self.gid, lender)["balance"], 10500)
        self.assertIsNone(self.db.get_cccd_loan(self.gid, debtor))


if __name__ == "__main__":
    unittest.main()
