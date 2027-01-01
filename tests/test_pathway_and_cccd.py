"""Automated tests for Mundane Jobs, Secret Beyonder Pathways, and CCCD Pawn/Steal + Anh Thơ Nụ Garnishment."""

from __future__ import annotations

import asyncio
import random
import tempfile
import threading
import time
import types
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import AsyncMock, patch

import config
from cogs.Economy.economy import (
    EconomyCommands,
    StealIdAliasQuizView,
    parse_due_duration_seconds,
)
from cogs.Economy.shop import ShopCommands
from utils.economy_db import CooldownError, EconomyDB, EconomyError
from utils.pathway_data import (
    JOBS,
    LOTM_PATHWAY_IDS,
    PATHWAYS,
    POTION_PITY_WORKS,
    SPECIAL_PATHWAY_IDS,
    compute_breakthrough_chance,
    compute_pathway_drop_weights,
    path_bonus,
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
        self.assertEqual(PATHWAYS["chung_mat"].name, "Con Đường Chung Mạt")
        self.assertEqual(PATHWAYS["chung_mat"].sequence_name(9), "Hạt giống sinh mệnh")
        self.assertEqual(PATHWAYS["chung_mat"].sequence_name(0), "Chung mạt quân vương")

        self.assertEqual(PATHWAYS["oldest_dream"].name, "Con Đường ■■ (Oldest Dream)")
        self.assertEqual(PATHWAYS["oldest_dream"].sequence_name(9), "Hóa thân")
        self.assertEqual(
            PATHWAYS["oldest_dream"].sequence_name(6), "Vua của thế giới không ngai"
        )
        self.assertEqual(PATHWAYS["oldest_dream"].sequence_name(0), "Oldest Dream")

        self.assertEqual(PATHWAYS["com_chuot"].name, "con đường thừa kế cơm chuột")
        self.assertEqual(PATHWAYS["com_chuot"].sequence_name(9), "vào net lần đầu")
        self.assertEqual(PATHWAYS["com_chuot"].sequence_name(0), "com chuot lao to")

    def test_drop_weights_and_beyonder_reduction(self):
        # Mortal with cò đất: 3.6% LOTM + 2.4% Special + 0.5% affinity (chung_mat) = 6.5%
        w_codat = compute_pathway_drop_weights("codat", is_beyonder=False)
        self.assertAlmostEqual(sum(w_codat.values()), 0.065, places=6)
        self.assertAlmostEqual(w_codat["chung_mat"], (0.024 / 3) + 0.005, places=6)
        self.assertAlmostEqual(w_codat["oldest_dream"], 0.024 / 3, places=6)
        self.assertAlmostEqual(w_codat["fool"], 0.036 / 4, places=6)

        # Beyonder who already drank chung_mat: reduced rate and excludes current pathway
        w_bey = compute_pathway_drop_weights(
            "codat", is_beyonder=True, current_pathway_id="chung_mat"
        )
        self.assertNotIn("chung_mat", w_bey)
        self.assertLess(sum(w_bey.values()), 0.10)

    def test_pity_guarantee_still_allows_off_banner(self):
        # Guaranteed drop always returns a PathwayDef, and across 100 rolls includes off-banner pathways
        rng = random.Random(42)
        picks = {
            roll_pathway_potion_drop(
                "codat", is_beyonder=False, guaranteed=True, rng=rng
            ).id
            for _ in range(100)
        }
        self.assertIn("chung_mat", picks)
        self.assertGreater(len(picks), 1)

    def test_decreasing_breakthrough_caps_and_increasing_work_bonus(self):
        self.assertEqual(compute_breakthrough_chance(8, 100), 100.0)
        self.assertEqual(compute_breakthrough_chance(7, 100), 85.0)
        self.assertEqual(compute_breakthrough_chance(7, 50), 42.5)
        self.assertEqual(compute_breakthrough_chance(0, 100), 15.0)
        # Higher sequence (smaller number) always gives strictly higher /work bonus
        for seq in range(9, 0, -1):
            self.assertGreater(
                path_bonus("sun", seq - 1),
                path_bonus("sun", seq),
            )


class TestPathwayAndCccdDB(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db = EconomyDB(Path(self._tmpdir.name) / "economy.db")
        self.gid = 2026

    def tearDown(self):
        self._tmpdir.cleanup()

    def test_100_work_pity_and_awaken_advance_switch(self):
        uid = 101
        self.db.set_mundane_job(self.gid, uid, "codat")

        # Force non-drop RNG (always 0.99) until 100th work triggers pity
        class HighRng(random.Random):
            def random(self):
                return 0.99

        hrng = HighRng()
        for step in range(1, POTION_PITY_WORKS):
            res = self.db.process_work_pathway_tick(self.gid, uid, rng=hrng)
            self.assertIsNone(res["dropped_potion_id"])
            self.assertEqual(res["profile"]["potion_pity"], step)

        # 100th work must trigger guaranteed drop + first_discovery = True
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
            self.db.process_work_pathway_tick(
                self.gid,
                uid,
                digestion_chance=1.0,
                material_chance=1.0,
                rng=random.Random(1),
            )
        adv = self.db.advance_pathway(self.gid, uid, rng=random.Random(1))
        self.assertTrue(adv["success"])
        self.assertEqual(adv["new_seq"], 8)

        # Seed default shop items and buy pathway_switch
        self.db.seed_default_shop_items(self.gid)
        items = self.db.list_shop_items(self.gid)
        switch_item = next(it for it in items if it["effect_code"] == "pathway_switch")
        self.assertEqual(switch_item["price"], 15000)
        self.db.credit(self.gid, uid, 18000)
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
        self.assertEqual(sw["sequence_num"], 9)
        self.assertEqual(sw["profile"]["materials"], 0)
        back = self.db.switch_pathway_with_item(self.gid, uid, dropped_id)
        self.assertEqual(back["sequence_num"], 8)
        for field in ("materials", "digestion", "material_pity"):
            self.assertEqual(back["profile"][field], tick2["profile"][field])
        self.assertEqual(self.db.get_wallet(self.gid, uid)["balance"], 0)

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
        work_res = self.db.claim_work(
            self.gid, owner, reward=debt_total, cooldown_sec=60
        )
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
        self.assertEqual(
            self.db.count_inventory_by_effect(self.gid, victim, "cccd_shield"), 1
        )

        # Correct alias guess + RNG 0.50 (< 0.70) -> blocked by Bảo Vệ CCCD shield
        res1 = self.db.attempt_steal_cccd(
            self.gid,
            thief,
            victim,
            guessed_correctly=True,
            shield_block_chance=0.70,
            rng=FixedRng([0.50]),
            now_override=10000,
        )
        self.assertTrue(res1["blocked_by_shield"])
        self.assertFalse(res1["success"])
        self.assertEqual(
            self.db.count_inventory_by_effect(self.gid, victim, "cccd_shield"), 0
        )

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
        r1 = self.db.set_cccd_alias(
            self.gid, 501, "nhã nhã", cooldown_sec=7200, now_override=1000
        )
        self.assertEqual(r1["alias"], "nhã nhã")
        with self.assertRaises(CooldownError):
            self.db.set_cccd_alias(
                self.gid, 501, "nhã mới", cooldown_sec=7200, now_override=2000
            )
        with self.assertRaises(EconomyError):
            self.db.set_cccd_alias(
                self.gid, 502, "một hai ba", cooldown_sec=7200, now_override=1000
            )

        self.db.set_cccd_alias(
            self.gid, 502, "dũng gầy", cooldown_sec=7200, now_override=1000
        )
        self.db.set_cccd_alias(
            self.gid, 503, "cò đất", cooldown_sec=7200, now_override=1000
        )

        quiz = self.db.get_cccd_alias_quiz(self.gid, 501, rng=random.Random(7))
        self.assertEqual(quiz["target_alias"], "nhã nhã")
        self.assertEqual(len(quiz["choices"]), 3)
        self.assertEqual(len(set(quiz["choices"])), 3)
        self.assertIn("nhã nhã", quiz["choices"])

        # User who has NOT set a custom alias must NOT leak their Discord display_name!
        unset_info = self.db.get_cccd_alias(self.gid, 599)
        self.assertFalse(unset_info["is_custom"])
        unset_quiz = self.db.get_cccd_alias_quiz(
            self.gid, 599, fallback_name="Nguyen Van A", rng=random.Random(9)
        )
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
        self.assertEqual(
            self.db.count_inventory_by_effect(self.gid, victim, "rob_shield"), 0
        )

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
            self.assertEqual(
                config.get_nested("CCCD_CONFIG.steal_success_chance"), 0.45
            )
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
        self.assertEqual(
            self.db.get_cccd_loan(self.gid, debtor)["debt_remaining"], 1500
        )

        # Debtor redeems remaining 1,500 -> lender receives the rest (total 10,500 = +500 interest profit!)
        redeem = self.db.redeem_cccd(self.gid, debtor)
        self.assertEqual(redeem["paid"], 1500)
        self.assertEqual(self.db.get_wallet(self.gid, debtor)["balance"], 500)
        self.assertEqual(self.db.get_wallet(self.gid, lender)["balance"], 10500)
        self.assertIsNone(self.db.get_cccd_loan(self.gid, debtor))

    def test_random_persisted_default_alias_shared_between_alias_and_quiz(self):
        # Two different DBs with the exact same (guild_id, user_id) must store whatever random alias
        # was picked once on first access, rather than deterministically hashing public IDs.
        db2 = EconomyDB(Path(self._tmpdir.name) / "economy_second.db")
        uid = 777

        with patch(
            "utils.economy_db.secrets.choice", side_effect=["hột vịt", "sương mù"]
        ):
            quiz1 = self.db.get_cccd_alias_quiz(
                self.gid, uid, fallback_name="Public Name", rng=random.Random(1)
            )
            info2 = db2.get_cccd_alias(self.gid, uid)

        self.assertEqual(quiz1["target_alias"], "hột vịt")
        self.assertEqual(info2["alias"], "sương mù")
        self.assertNotEqual(quiz1["target_alias"], info2["alias"])

        # Subsequent /id alias and /id steal reads on the first DB must return the persisted "hột vịt"
        info1 = self.db.get_cccd_alias(self.gid, uid)
        self.assertEqual(info1["alias"], "hột vịt")
        self.assertFalse(info1["is_custom"])
        quiz1_again = self.db.get_cccd_alias_quiz(self.gid, uid, rng=random.Random(2))
        self.assertEqual(quiz1_again["target_alias"], "hột vịt")

        # Auto-persisting a default alias must NOT put the user on cooldown for their first custom /id alias
        custom = self.db.set_cccd_alias(
            self.gid, uid, "nhã nhã", cooldown_sec=7200, now_override=5000
        )
        self.assertEqual(custom["alias"], "nhã nhã")
        self.assertTrue(self.db.get_cccd_alias(self.gid, uid)["is_custom"])

    def test_id_steal_concurrent_session_guard_and_send_failure_cleanup(self):
        thief_id, victim_id, poor_id = 801, 802, 803
        self.db.credit(self.gid, victim_id, 5000)

        bot = types.SimpleNamespace(get_cog=lambda _name: None)
        with patch("cogs.Economy.economy.get_economy_db", return_value=self.db):
            cog = EconomyCommands(bot)

        def _make_user(uid: int, name: str):
            return types.SimpleNamespace(
                id=uid,
                bot=False,
                mention=f"<@{uid}>",
                display_name=name,
                display_avatar=types.SimpleNamespace(url="https://example.com/a.png"),
            )

        thief = _make_user(thief_id, "ThiefUser")
        victim = _make_user(victim_id, "VictimUser")
        victim.guild = types.SimpleNamespace(id=self.gid, name="TestGuild")
        victim.send = AsyncMock()
        poor_target = _make_user(poor_id, "PoorUser")

        def _make_inter(send_side_effect):
            return types.SimpleNamespace(
                guild=types.SimpleNamespace(id=self.gid, name="TestGuild"),
                author=thief,
                response=types.SimpleNamespace(
                    is_done=lambda: False,
                    send_message=AsyncMock(side_effect=send_side_effect),
                ),
                original_message=AsyncMock(return_value=None),
            )

        async def _run_cases():
            # Case 1: Init failure (target too poor) must release session reservation
            err_payloads: list[dict] = []
            inter_poor = _make_inter(lambda **kw: err_payloads.append(kw))
            await cog._run_id_steal(inter_poor, poor_target)
            self.assertNotIn((self.gid, thief_id), cog._active_steal_sessions)
            self.assertEqual(len(err_payloads), 1)

            # Case 2: Discord rejecting send_message must NOT leave user permanently stuck
            def _raise_discord_error(**_kw):
                raise RuntimeError("Discord HTTP 500")

            inter_fail = _make_inter(_raise_discord_error)
            with self.assertRaises(RuntimeError):
                await cog._run_id_steal(inter_fail, victim)
            self.assertNotIn((self.gid, thief_id), cog._active_steal_sessions)

            # Case 3: Two concurrent /id steal calls from the same user -> only ONE opens a quiz
            orig_check = self.db.check_steal_cccd_ready

            def _slow_check(*args, **kwargs):
                time.sleep(0.05)
                return orig_check(*args, **kwargs)

            sent_1: list[dict] = []
            sent_2: list[dict] = []
            inter_1 = _make_inter(lambda **kw: sent_1.append(kw))
            inter_2 = _make_inter(lambda **kw: sent_2.append(kw))

            with patch.object(
                self.db, "check_steal_cccd_ready", side_effect=_slow_check
            ):
                await asyncio.gather(
                    cog._run_id_steal(inter_1, victim),
                    cog._run_id_steal(inter_2, victim),
                )

            all_sent = sent_1 + sent_2
            self.assertEqual(len(all_sent), 2)
            quiz_msgs = [
                m for m in all_sent if isinstance(m.get("view"), StealIdAliasQuizView)
            ]
            reject_msgs = [m for m in all_sent if "view" not in m]
            self.assertEqual(len(quiz_msgs), 1)
            self.assertEqual(len(reject_msgs), 1)
            self.assertIn("chưa hoàn thành", reject_msgs[0]["embed"].description)
            self.assertIn((self.gid, thief_id), cog._active_steal_sessions)

            # Case 4: Session must stay locked while answer grading (attempt_steal_cccd) is still in-flight
            # in the worker thread, preventing a second /id steal from reading DB before cooldown is written!
            quiz_view = quiz_msgs[0]["view"]
            orig_attempt = self.db.attempt_steal_cccd
            grading_started = threading.Event()
            allow_finish = threading.Event()

            def _blocked_attempt(*args, **kwargs):
                grading_started.set()
                allow_finish.wait(timeout=2.0)
                return orig_attempt(*args, **kwargs)

            wrong_btn = next(
                b
                for b in quiz_view.children
                if b.label.strip().lower() != quiz_view.target_alias.strip().lower()
            )
            edited_msgs: list[dict] = []
            btn_inter = types.SimpleNamespace(
                author=thief,
                response=types.SimpleNamespace(
                    edit_message=AsyncMock(
                        side_effect=lambda **kw: edited_msgs.append(kw)
                    ),
                ),
            )

            with patch.object(
                self.db, "attempt_steal_cccd", side_effect=_blocked_attempt
            ):
                grade_task = asyncio.create_task(wrong_btn.callback(btn_inter))
                while not grading_started.is_set():
                    await asyncio.sleep(0.005)

                # While DB write is still paused in worker thread, second /id steal must hit session guard!
                during_grade_sent: list[dict] = []
                inter_during = _make_inter(lambda **kw: during_grade_sent.append(kw))
                await cog._run_id_steal(inter_during, victim)
                self.assertEqual(len(during_grade_sent), 1)
                self.assertNotIn("view", during_grade_sent[0])
                self.assertIn(
                    "chưa hoàn thành", during_grade_sent[0]["embed"].description
                )

                allow_finish.set()
                await grade_task

            # Once grading completes, session is released and DB cooldown blocks the next call
            self.assertNotIn((self.gid, thief_id), cog._active_steal_sessions)
            self.assertEqual(len(edited_msgs), 1)
            victim.send.assert_awaited_once()
            self.assertIn(
                "/id steal", victim.send.await_args.kwargs["embed"].description
            )

            after_grade_sent: list[dict] = []
            inter_after = _make_inter(lambda **kw: after_grade_sent.append(kw))
            await cog._run_id_steal(inter_after, victim)
            self.assertEqual(len(after_grade_sent), 1)
            self.assertNotIn("view", after_grade_sent[0])
            self.assertIn(
                "Đang hồi chiêu /id steal", after_grade_sent[0]["embed"].title
            )

            # Case 5: on_timeout branch must also hold session until attempt_steal_cccd finishes
            thief2 = _make_user(804, "TimeoutThief")

            def _make_inter_t2(send_side_effect):
                return types.SimpleNamespace(
                    guild=types.SimpleNamespace(id=self.gid, name="TestGuild"),
                    author=thief2,
                    response=types.SimpleNamespace(
                        is_done=lambda: False,
                        send_message=AsyncMock(side_effect=send_side_effect),
                    ),
                    original_message=AsyncMock(return_value=None),
                )

            t2_open: list[dict] = []
            await cog._run_id_steal(
                _make_inter_t2(lambda **kw: t2_open.append(kw)), victim
            )
            t2_view = t2_open[0]["view"]
            t2_view.stop()

            timeout_started = threading.Event()
            allow_timeout_finish = threading.Event()

            def _blocked_timeout_attempt(*args, **kwargs):
                timeout_started.set()
                allow_timeout_finish.wait(timeout=2.0)
                return orig_attempt(*args, **kwargs)

            with patch.object(
                self.db, "attempt_steal_cccd", side_effect=_blocked_timeout_attempt
            ):
                timeout_task = asyncio.create_task(t2_view.on_timeout())
                while not timeout_started.is_set():
                    await asyncio.sleep(0.005)

                t2_during: list[dict] = []
                await cog._run_id_steal(
                    _make_inter_t2(lambda **kw: t2_during.append(kw)), victim
                )
                self.assertEqual(len(t2_during), 1)
                self.assertNotIn("view", t2_during[0])
                self.assertIn("chưa hoàn thành", t2_during[0]["embed"].description)

                allow_timeout_finish.set()
                await timeout_task

            self.assertNotIn((self.gid, thief2.id), cog._active_steal_sessions)
            self.assertEqual(victim.send.await_count, 2)

            # The victim needs the exact redemption deadline and amount from the committed loan.
            winner = _make_user(805, "Winner")
            winner_inter = _make_inter(None)
            winner_inter.author = winner
            await cog._run_id_steal(winner_inter, victim)
            view = winner_inter.response.send_message.await_args.kwargs["view"]
            correct = next(
                button for button in view.children if button.label == view.target_alias
            )
            btn_inter.author = winner
            with patch("utils.economy_db.random.random", return_value=0.0):
                await correct.callback(btn_inter)
            loan = self.db.get_cccd_loan(self.gid, victim.id)
            dm = victim.send.await_args.kwargs["embed"].description
            self.assertEqual(victim.send.await_count, 3)
            self.assertIn("/id redeem", dm)
            self.assertIn(f"{loan['debt_remaining']:,}", dm)
            self.assertIn(f"<t:{loan['due_ts']}:F>", dm)

        asyncio.run(_run_cases())

    def test_legacy_shield_descriptions_migrated_and_shop_view_pathway_switch_tag(self):
        gid_default = 9101
        gid_custom = 9102
        self.db.seed_default_shop_items(gid_default)
        self.db.seed_default_shop_items(gid_custom)

        # Simulate pre-existing legacy default descriptions on gid_default, and admin-edited description on gid_custom
        items_def = {
            it["effect_code"]: it for it in self.db.list_shop_items(gid_default)
        }
        self.db.update_shop_item(
            gid_default,
            items_def["rob_shield"]["id"],
            description="TỰ ĐỘNG kích hoạt khi có người /rob bạn: chặn cướp và phản phạt 1.5x cho bạn.",
        )
        self.db.update_shop_item(
            gid_default,
            items_def["cccd_shield"]["id"],
            description="TỰ ĐỘNG chặn 1 lần bị người khác /steal_id đem cắm nhà cái.",
        )

        items_cus = {
            it["effect_code"]: it for it in self.db.list_shop_items(gid_custom)
        }
        self.db.update_shop_item(
            gid_custom,
            items_cus["rob_shield"]["id"],
            description="Khiên VIP đã được Admin chỉnh sửa riêng.",
        )

        # Calling seed_default_shop_items (or reopening EconomyDB) must migrate untouched legacy defaults
        # while keeping admin-edited descriptions intact!
        self.assertEqual(self.db.seed_default_shop_items(gid_default), 0)
        self.assertEqual(self.db.seed_default_shop_items(gid_custom), 0)

        after_def = {
            it["effect_code"]: it for it in self.db.list_shop_items(gid_default)
        }
        self.assertNotIn("chặn 1 lần", after_def["cccd_shield"]["description"])
        self.assertNotIn("/steal_id", after_def["cccd_shield"]["description"])
        self.assertIn(
            "tỉ lệ chặn theo cấu hình server", after_def["rob_shield"]["description"]
        )
        self.assertIn(
            "tỉ lệ chặn theo cấu hình server", after_def["cccd_shield"]["description"]
        )

        after_cus = {
            it["effect_code"]: it for it in self.db.list_shop_items(gid_custom)
        }
        self.assertEqual(
            after_cus["rob_shield"]["description"],
            "Khiên VIP đã được Admin chỉnh sửa riêng.",
        )

        # Verify /shop view tags pathway_switch with "/pathway switch" instead of "/use"
        shop_cog = ShopCommands.__new__(ShopCommands)
        shop_cog.bot = types.SimpleNamespace(get_cog=lambda _name: None)
        shop_cog.db = self.db

        sent_shop: list[dict] = []

        async def _run_shop():
            inter = types.SimpleNamespace(
                guild=types.SimpleNamespace(id=gid_default, name="ShopGuild"),
                author=types.SimpleNamespace(
                    id=1,
                    display_name="Buyer",
                    display_avatar=types.SimpleNamespace(
                        url="https://example.com/a.png"
                    ),
                ),
                response=types.SimpleNamespace(
                    is_done=lambda: False,
                    send_message=AsyncMock(
                        side_effect=lambda **kw: sent_shop.append(kw)
                    ),
                ),
            )
            await shop_cog._run_shop_view(inter)
            self.assertEqual(len(sent_shop), 1)
            paginator = sent_shop[0].get("view")
            all_fields = [f for emb in paginator.embeds for f in emb.fields]
            if paginator is not None:
                paginator.stop()

            sw_field = next(
                f for f in all_fields if "Thuốc Chuyển Đổi Con Đường" in f.name
            )
            self.assertIn("`Dùng bằng /pathway switch`", sw_field.value)
            self.assertNotIn("`Dùng bằng /use`", sw_field.value)

            cccd_field = next(f for f in all_fields if "Bảo Vệ CCCD" in f.name)
            self.assertIn("`Tự động kích hoạt`", cccd_field.value)

        asyncio.run(_run_shop())


if __name__ == "__main__":
    unittest.main()
