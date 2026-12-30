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

    def test_pr12_p1_chung_mat_zero_cost_no_stamina_farming_on_boss_and_abyss(self):
        from utils.pve_db import PveDB
        pve_db = PveDB(self.db)
        uid = 301
        now = int(time.time())
        pve_db.choose_initial_school(self.gid, uid, "kiem_tu")
        # Unlock floor 50 + cleared 50 so both Boss and Abyss can be entered; set Chung Mat DS 0 (25% refund)
        with self.db._lock, self.db._connect(write=True) as conn:
            self.db._ensure_pathway_row(conn, str(self.gid), str(uid), now)
            conn.execute(
                "UPDATE user_pathways SET pathway_id = 'chung_mat', sequence_num = 0 WHERE guild_id = ? AND user_id = ?",
                (str(self.gid), str(uid)),
            )
            conn.execute(
                "UPDATE pve_characters SET stamina = 100, stamina_ts = ?, tower_floor = 50, cleared_json = '[5,10,15,20,25,30,35,40,45,50]' WHERE guild_id = ? AND user_id = ?",
                (now, str(self.gid), str(uid)),
            )

        # Find a seed that triggers Chung Mat (< 25%) on Boss entry -> actual_cost must be 0, retreat refunds 0
        boss_seed = next(s for s in range(1, 200) if random.Random(s).random() < 0.25)
        b_sess = pve_db.start_or_resume_boss_session(self.gid, uid, floor=5, seed=boss_seed)
        self.assertEqual(b_sess["stamina_cost"], 0)
        if b_sess["status"] == "active":
            retreat = pve_db.step_boss_session(self.gid, uid, b_sess["id"], b_sess["turn"], action="flee")
            self.assertEqual(retreat["settlement"]["stamina_refunded"], 0)
        prof_after_boss = pve_db.get_character_state(self.gid, uid)
        self.assertEqual(prof_after_boss["stamina"], 100)

        # Same check for Abyss entry -> actual_cost = 0, retreat refunds 0 (never > 100)
        a_sess = pve_db.start_or_resume_abyss_session(self.gid, uid, floor=51, seed=boss_seed, now_ts=now)
        self.assertEqual(a_sess["stamina_cost"], 0)
        if a_sess["status"] == "active":
            a_retreat = pve_db.step_abyss_session(self.gid, uid, a_sess["id"], a_sess["turn"], action="flee")
            self.assertEqual(a_retreat["settlement"]["stamina_refunded"], 0)
        prof_after_abyss = pve_db.get_character_state(self.gid, uid)
        self.assertEqual(prof_after_abyss["stamina"], 100)

    def test_pr12_p1_error_pathway_applies_gacha_rates_in_roll_pets(self):
        from unittest.mock import patch
        uid = 302
        now = int(time.time())
        self.db.credit(self.gid, uid, 50000, tx_type="test", source="test")
        with self.db._lock, self.db._connect(write=True) as conn:
            self.db._ensure_pathway_row(conn, str(self.gid), str(uid), now)
            conn.execute(
                "UPDATE user_pathways SET pathway_id = 'error', sequence_num = 0 WHERE guild_id = ? AND user_id = ?",
                (str(self.gid), str(uid)),
            )

        captured_cfgs: list[dict] = []

        def _spy_roll(*, cfg=None, **kwargs):
            captured_cfgs.append(dict(cfg or {}))
            return "mythic"

        with patch("utils.economy_db.roll_single_pet_tier", side_effect=_spy_roll):
            self.db.roll_pets(self.gid, uid, count=1)

        self.assertEqual(len(captured_cfgs), 1)
        eff = captured_cfgs[0]
        self.assertAlmostEqual(eff["rate_epic"], 15.0, places=3)
        self.assertAlmostEqual(eff["rate_legendary"], 3.0, places=3)
        self.assertAlmostEqual(eff["rate_mythic"], 0.5, places=3)
        total = eff["rate_common"] + eff["rate_rare"] + eff["rate_epic"] + eff["rate_legendary"] + eff["rate_mythic"]
        self.assertAlmostEqual(total, 100.0, places=3)

    def test_pr12_p1_com_chuot_scales_all_pve_materials(self):
        from pve.items import generate_item
        from pve.forge import dismantle_yield
        from utils.pve_db import PveDB
        pve_db = PveDB(self.db)
        uid = 303
        now = int(time.time())
        pve_db.choose_initial_school(self.gid, uid, "kiem_tu")
        with self.db._lock, self.db._connect(write=True) as conn:
            self.db._ensure_pathway_row(conn, str(self.gid), str(uid), now)
            conn.execute(
                "UPDATE user_pathways SET pathway_id = 'com_chuot', sequence_num = 0 WHERE guild_id = ? AND user_id = ?",
                (str(self.gid), str(uid)),
            )
            self.assertEqual(pve_db._scale_pve_mat_locked(conn, str(self.gid), str(uid), 10), 15)
            # Auto-dismantle: per-item dust in dismantled list MUST match scaled total_dust & DB delta
            conn.execute(
                "UPDATE pve_characters SET settings_json = ? WHERE guild_id = ? AND user_id = ?",
                ('{"auto_dismantle": "pham"}', str(self.gid), str(uid)),
            )
            char_row = pve_db._ensure_character_locked(conn, str(self.gid), str(uid), now)
            before_lt = int(char_row["linh_tran"])
            it1 = generate_item(ilv=10, rarity="pham", rng=random.Random(1), now_ts=now)
            it2 = generate_item(ilv=10, rarity="pham", rng=random.Random(2), now_ts=now)
            base_d1, _ = dismantle_yield(it1, refund_stones=False)
            base_d2, _ = dismantle_yield(it2, refund_stones=False)
            _, dism, auto_dust = pve_db._store_or_autodismantle_items_locked(
                conn, str(self.gid), str(uid), char_row, [it1, it2], now
            )
            self.assertEqual(sum(d for _, d, _ in dism), auto_dust)
            self.assertEqual(auto_dust, int(round(base_d1 * 1.5)) + int(round(base_d2 * 1.5)))
            after_lt = int(
                conn.execute(
                    "SELECT linh_tran FROM pve_characters WHERE guild_id = ? AND user_id = ?",
                    (str(self.gid), str(uid)),
                ).fetchone()["linh_tran"]
            )
            self.assertEqual(after_lt - before_lt, auto_dust)

        # Manual dismantle: scales dust (+50%), does NOT scale refunded enhancement stones
        it3 = generate_item(ilv=10, rarity="luc", rng=random.Random(3), now_ts=now)
        it3["enhance_level"] = 5
        raw_d3, raw_s3 = dismantle_yield(it3)
        with self.db._lock, self.db._connect(write=True) as conn:
            pve_db._insert_item_locked(conn, str(self.gid), str(uid), it3, now)
        man_res = pve_db.dismantle_items(self.gid, uid, item_id_or_prefix=it3["id"])
        self.assertEqual(man_res["dust_gained"], int(round(raw_d3 * 1.5)))
        self.assertEqual(man_res["stones_refunded"], raw_s3)

        # Cache invalidation on pathway switch (P3)
        self.db.save_innate_destinies(
            self.gid,
            uid,
            [
                (0, "co_than_chi_khi", "red", False),
                (1, "tu_bao_bon", "red", False),
                (2, "thien_do_anh_tai", "red", False),
            ],
        )
        # Prime cache while on com_chuot (story_amp = 0 -> tai_loc_qua_lon = +20%)
        mods_before = self.db.get_destiny_modifiers(self.gid, uid)
        self.db.seed_default_shop_items(self.gid)
        self.db.grant_inventory_by_effect(self.gid, uid, "pathway_switch", 1)
        with self.db._lock, self.db._connect(write=True) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO user_pathway_progress (guild_id, user_id, pathway_id, sequence_num, digestion, materials, updated_at) VALUES (?, ?, 'oldest_dream', 0, 0, 0, ?)",
                (str(self.gid), str(uid), now),
            )
        self.db.switch_pathway_with_item(self.gid, uid, "oldest_dream")
        # Immediately after switch (within 20s TTL), _mod_cache MUST be invalidated and reflect +35% Story amp
        mods_after = self.db.get_destiny_modifiers(self.gid, uid)
        self.assertGreater(mods_after["daily_reward_pct"], mods_before["daily_reward_pct"])

    def test_pr12_p1_oldest_dream_amplifies_all_story_modifiers(self):
        uid = 304
        now = int(time.time())
        with self.db._lock, self.db._connect(write=True) as conn:
            self.db._ensure_pathway_row(conn, str(self.gid), str(uid), now)
            conn.execute(
                "UPDATE user_pathways SET pathway_id = 'oldest_dream', sequence_num = 0 WHERE guild_id = ? AND user_id = ?",
                (str(self.gid), str(uid)),
            )
            for sid, tier in (
                ("sages_eye", 4),
                ("absolute_strength", 4),
                ("lie_eater", 4),
                ("industrial_revolution", 4),
                ("mystic_punch", 4),
                ("tai_loc_qua_lon", 2),
                ("diet_the_chan_dong", 5),
            ):
                conn.execute(
                    "INSERT OR REPLACE INTO user_stories (guild_id, user_id, story_id, tier, unlocked_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (str(self.gid), str(uid), sid, tier, now, now),
                )

        mods_amp = self.db.get_story_modifiers(self.gid, uid)
        # Base without oldest_dream
        from utils.story_data import compute_story_modifiers
        base_mods = compute_story_modifiers(mods_amp["tiers"], self.db._story_cfg(), story_amp_pct=0.0)
        self.assertGreater(mods_amp["pve_win_profit_pct"], base_mods["pve_win_profit_pct"])
        self.assertGreater(mods_amp["pve_cashback_pct"], base_mods["pve_cashback_pct"])
        self.assertGreater(mods_amp["pve_save_chance_pct"], base_mods["pve_save_chance_pct"])
        self.assertGreater(mods_amp["work_cd_reduce_sec"], base_mods["work_cd_reduce_sec"])
        self.assertGreater(mods_amp["work_reward_pct"], base_mods["work_reward_pct"])
        self.assertGreater(mods_amp["tier3_work_pct"], base_mods["tier3_work_pct"])
        self.assertGreater(mods_amp["innate_amp_pct"], base_mods["innate_amp_pct"])

    def test_pr12_p2_id_steal_timeout_applies_buffs_and_iron_shoe_stack(self):
        import asyncio
        import types
        from cogs.Economy.economy import StealIdAliasQuizView

        thief_id, target_id = 305, 306
        now = int(time.time())
        self.db.credit(self.gid, target_id, 10000, tx_type="test", source="test")
        self.db.save_innate_destinies(
            self.gid,
            thief_id,
            [
                (0, "chi_mot_con_duong", "red", False),
                (1, "vu_cong_thiet_hai", "purple", False),
                (2, "binh_tam", "green", False),
            ],
        )
        cog = types.SimpleNamespace(db=self.db, _active_steal_sessions={(self.gid, thief_id)})
        thief = types.SimpleNamespace(id=thief_id, mention=f"<@{thief_id}>")
        from unittest.mock import AsyncMock
        target = types.SimpleNamespace(
            id=target_id,
            mention=f"<@{target_id}>",
            guild=types.SimpleNamespace(name="Test"),
            send=AsyncMock(),
        )

        async def _run():
            view = StealIdAliasQuizView(
                cog,
                self.gid,
                thief,
                target,
                target_alias="abc",
                choices=["abc", "def", "ghi"],
                cccd_cfg={"steal_cooldown_sec": 7200, "pawn_pct": 10, "min_payout": 10},
            )
            await view.on_timeout()

        asyncio.run(_run())
        self.assertEqual(self.db.get_iron_shoe_stacks(self.gid, thief_id), 1)


if __name__ == "__main__":
    unittest.main()
