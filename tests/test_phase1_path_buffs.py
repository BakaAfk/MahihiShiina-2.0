"""Unit tests for Phase 1 Update: 9 Pathways, per-pathway progress, 3-tier Work, new Destinies, Kỳ Ngộ & Stories."""

from __future__ import annotations

import os
import random
import tempfile
import time
import unittest

import config
from utils.destiny_data import compute_modifiers, compute_work_payout
from utils.economy_db import CooldownError, EconomyDB, command_cooldown_seconds
from utils.pathway_data import (
    PATHWAY_ORDER,
    PATHWAYS,
    aggregate_pathway_effects,
    get_pathway_effects,
    get_sequence_info,
)


class Phase1PathBuffsTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmpdir.name, "test_phase1.db")
        self.db = EconomyDB(self.db_path)
        self.gid = 99001

    def tearDown(self):
        self._tmpdir.cleanup()

    def test_nine_pathways_and_specialized_effects(self):
        self.assertEqual(len(PATHWAY_ORDER), 9)
        for pid in ("fool", "door", "error", "sun", "phong_phap", "thong_tri_vn", "com_chuot", "chung_mat", "oldest_dream"):
            self.assertIn(pid, PATHWAYS)

        self.assertEqual(get_pathway_effects("fool", 0)["exp_bonus_pct"], 100)
        self.assertEqual(get_pathway_effects("door", 0)["pet_exp_bonus_pct"], 100)
        self.assertAlmostEqual(get_pathway_effects("error", 0)["pet_gacha_mythic_add_pct"], 0.40)
        self.assertEqual(get_pathway_effects("sun", 0)["work_bonus_pct"], 200)
        self.assertEqual(get_pathway_effects("com_chuot", 0)["pve_material_bonus_pct"], 50)
        self.assertEqual(get_pathway_effects("chung_mat", 0)["cd_stamina_refund_pct"], 25)
        self.assertEqual(get_pathway_effects("oldest_dream", 0)["story_amp_pct"], 35)
        # Non-work pathways do not grant work_bonus_pct
        self.assertEqual(get_sequence_info("fool", 0)["work_bonus_pct"], 0)
        self.assertEqual(get_sequence_info("sun", 0)["work_bonus_pct"], 200)

    def test_per_pathway_progress_saved_and_restored_on_switch(self):
        uid = 101
        self.db.seed_default_shop_items(self.gid)
        self.db.credit(self.gid, uid, 50000, tx_type="test", source="test")
        # Give user fool + door potions in stash and 2 pathway_switch items
        self.db.grant_inventory_by_effect(self.gid, uid, "pathway_switch", 2)
        with self.db._lock, self.db._connect(write=True) as conn:
            self.db._ensure_pathway_row(conn, str(self.gid), str(uid), int(time.time()))
            conn.execute(
                "UPDATE user_pathways SET stash_json = ? WHERE guild_id = ? AND user_id = ?",
                ('["fool", "door"]', str(self.gid), str(uid)),
            )

        # Awaken fool at Seq 9, advance to Seq 8 (100% digestion, 1 material)
        self.db.drink_stashed_potion(self.gid, uid, "fool")
        with self.db._lock, self.db._connect(write=True) as conn:
            conn.execute(
                "UPDATE user_pathways SET digestion = 100, materials = 2 WHERE guild_id = ? AND user_id = ?",
                (str(self.gid), str(uid)),
            )
        adv = self.db.advance_pathway(self.gid, uid, rng=random.Random(1))
        self.assertTrue(adv["success"])
        self.assertEqual(adv["new_seq"], 8)

        # Switch to door -> starts fresh at Seq 9
        sw1 = self.db.switch_pathway_with_item(self.gid, uid, "door")
        self.assertEqual(sw1["sequence_num"], 9)
        self.assertFalse(sw1["restored"])

        # Switch back to fool -> restores Seq 8 without needing another fool potion
        sw2 = self.db.switch_pathway_with_item(self.gid, uid, "fool")
        self.assertEqual(sw2["sequence_num"], 8)
        self.assertTrue(sw2["restored"])
        self.assertFalse(sw2["consumed_potion"])

    def test_seq0_unlocks_thoi_khong_and_all_seq0_unlocks_chan_vuong(self):
        uid = 102
        now = int(time.time())
        with self.db._lock, self.db._connect(write=True) as conn:
            self.db._ensure_pathway_row(conn, str(self.gid), str(uid), now)
            # Pre-populate 8 pathways at Seq 0
            for pid in PATHWAY_ORDER[:-1]:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO user_pathway_progress
                        (guild_id, user_id, pathway_id, sequence_num, digestion, materials, updated_at)
                    VALUES (?, ?, ?, 0, 0, 0, ?)
                    """,
                    (str(self.gid), str(uid), pid, now),
                )
            last_pid = PATHWAY_ORDER[-1]
            conn.execute(
                """
                UPDATE user_pathways
                SET pathway_id = ?, sequence_num = 1, digestion = 100, materials = 3
                WHERE guild_id = ? AND user_id = ?
                """,
                (last_pid, str(self.gid), str(uid)),
            )

        # Force roll < 15% with a seeded RNG that passes
        rng = random.Random()
        rng.random = lambda: 0.01  # type: ignore[method-assign]
        res = self.db.advance_pathway(self.gid, uid, rng=rng)
        self.assertTrue(res["success"])
        self.assertEqual(res["new_seq"], 0)
        unlocked_ids = {u["story_id"] for u in res["story_unlocks"]}
        self.assertIn("thoi_khong_cua_than", unlocked_ids)
        self.assertIn("chan_vuong_van_loi", unlocked_ids)

        # Verify free switch (no pathway_switch item owned) & Seq 3 all-pathways bonus
        sw = self.db.switch_pathway_with_item(self.gid, uid, "fool")
        self.assertTrue(sw["free_switch"])
        eff = self.db.get_effective_pathway_effects(self.gid, uid)
        self.assertEqual(eff["exp_bonus_pct"], 100.0)  # Active fool at Seq 0
        self.assertEqual(eff["work_bonus_pct"], 125.0)  # Sun Seq 3
        self.assertEqual(eff["cd_stamina_refund_pct"], 15.0)  # Chung Mat Seq 3

    def test_work_3tier_formula_and_destinies(self):
        mods = compute_modifiers(["cham_ma_chac", "qua_tai_dong_co", "gia_tri_thang_du"])
        # Chậm Mà Chắc converts 20% (Quá Tải) + 10% (Vũ Công) = 30% -> +36% work, plus +80% = +116% tier 1
        out = compute_work_payout(
            100,
            destiny_mods=mods,
            pathway_work_pct=200,  # Sun DS0
            story_work_pct=50,
            tier_unknown_work_pct=50,
            story_amp_pct=20,
            iron_shoe_stack_pct=10,
            wallet_cash=100000,  # 0.5% = 500 -> capped at 200 * (1 + 0.60) = 320
        )
        self.assertAlmostEqual(out["cd_convert_bonus"], 36.0)
        self.assertEqual(out["surplus_bonus"], 320)
        self.assertGreater(out["total"], 1000)

        # Chậm Mà Chắc doubles work cooldown
        cd = command_cooldown_seconds("work", mods)
        base_cd = int(config.get_nested("ECONOMY_CONFIG.work_cooldown_sec", 1800))
        self.assertEqual(cd, base_cd * 2)

        # Chỉ Một Con Đường cripples /work by 99%
        crippled_mods = compute_modifiers(["chi_mot_con_duong"])
        out_c = compute_work_payout(200, destiny_mods=crippled_mods, pathway_work_pct=100)
        self.assertEqual(out_c["total"], 4)

    def test_tai_loc_qua_lon_and_diet_the_unlock(self):
        uid = 103
        # 3 red innates -> unlocks tai_loc_qua_lon tier 2 (+20% innate amp)
        self.db.save_innate_destinies(
            self.gid,
            uid,
            [
                (0, "co_than_chi_khi", "red", False),
                (1, "tu_bao_bon", "red", False),
                (2, "thien_do_anh_tai", "red", False),
            ],
        )
        s_mods = self.db.get_story_modifiers(self.gid, uid)
        self.assertEqual(s_mods["innate_amp_pct"], 20)

        # High work payout > 800 unlocks diet_the_chan_dong (tier 5)
        w_res = self.db.claim_work(self.gid, uid, reward=950, cooldown_sec=60, raw_reward=180)
        unlock_ids = {u["story_id"] for u in w_res["story_unlocks"]}
        self.assertIn("diet_the_chan_dong", unlock_ids)
        self.assertEqual(self.db.get_story_modifiers(self.gid, uid)["tier3_work_pct"], 50)

    def test_ky_quan_thu_8_interest_and_excess_refund(self):
        uid = 104
        self.db.save_innate_destinies(
            self.gid,
            uid,
            [(0, "ky_quan_thu_8", "red", False), (1, "binh_tam", "green", False), (2, "khoe_manh", "green", False)],
        )
        self.db.credit(self.gid, uid, 500000, tx_type="test", source="test")
        # Deposit 350k -> cap 300k, 50k auto-refunded to cash
        dep = self.db.bank_move(self.gid, uid, 350000, direction="deposit")
        self.assertEqual(dep["bank"], 300000)
        self.assertEqual(dep["excess_refunded"], 50000)
        self.assertEqual(dep["balance"], 200000)

        # Advance 24h -> earns 5% of 300k = 15,000 (at cap)
        future_ts = int(time.time()) + 86405
        interest = self.db.settle_bank_interest(self.gid, uid, now_override=future_ts)
        self.assertEqual(interest, 15000)

    def test_wandering_merchant_first_purchase_discount(self):
        uid = 105
        self.db.seed_default_shop_items(self.gid)
        items = self.db.list_shop_items(self.gid)
        shield = next(i for i in items if i["effect_code"] == "rob_shield")
        raw_price = int(shield["price"])
        self.db.credit(self.gid, uid, raw_price * 5, tx_type="test", source="test")
        self.db.add_acquired_destiny(self.gid, uid, "thuong_nhan_lang_thang")

        # 1st buy -> 50% off
        p1 = self.db.buy_shop_item(self.gid, uid, shield["id"], quantity=1, wandering_merchant_active=True)
        self.assertEqual(p1["total_price"], raw_price // 2)
        # 2nd buy of same item -> normal price
        p2 = self.db.buy_shop_item(self.gid, uid, shield["id"], quantity=1, wandering_merchant_active=True)
        self.assertEqual(p2["total_price"], raw_price)

    def test_rob_anti_collusion_and_overload_and_shared_blessing(self):
        robber, victim, partner2 = 201, 202, 203
        self.db.credit(self.gid, robber, 5000, tx_type="test", source="test")
        self.db.credit(self.gid, victim, 5000, tx_type="test", source="test")
        self.db.credit(self.gid, partner2, 5000, tx_type="test", source="test")

        # First rob: victim gets 30% refund from Ngai Vàng Trời Cao
        r1 = self.db.execute_rob(
            self.gid,
            robber,
            victim,
            success=True,
            steal_pct=20,
            fine_pct=20,
            min_target_wallet=100,
            cooldown_sec=60,
            rob_payout_pct=20,
            target_refund_pct=30,
            refund_cd=True,
        )
        self.assertGreater(r1["target_refund"], 0)
        # Immediate repeat rob on same pair -> anti-collusion blocks refund (0)
        r2 = self.db.execute_rob(
            self.gid,
            robber,
            victim,
            success=True,
            steal_pct=20,
            fine_pct=20,
            min_target_wallet=100,
            cooldown_sec=60,
            rob_payout_pct=20,
            target_refund_pct=30,
            refund_cd=True,
        )
        self.assertEqual(r2["target_refund"], 0)

        # Shared blessing splits /work among 3 active players
        sb = self.db.add_acquired_destiny(self.gid, robber, "co_phuc_cung_huong")
        self.assertEqual(len(sb["shared_partners"]), 2)
        partners = self.db.get_shared_blessing_partners(self.gid, robber)
        w = self.db.claim_work(self.gid, robber, reward=300, cooldown_sec=60, shared_partner_ids=partners)
        self.assertEqual(w["reward"], 100)
        self.assertEqual(len(w["shared_payouts"]), 2)

        # Overload triggers 3h cooldown
        self.db.claim_work(self.gid, victim, reward=100, cooldown_sec=60, overload_triggered=True)
        with self.assertRaises(CooldownError) as ctx:
            self.db.claim_work(self.gid, victim, reward=100, cooldown_sec=60)
        self.assertGreater(ctx.exception.remaining_seconds, 10000)


if __name__ == "__main__":
    unittest.main()
