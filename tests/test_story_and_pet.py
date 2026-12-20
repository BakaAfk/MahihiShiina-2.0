"""Comprehensive automated tests for ORV Story v2 (/story) & Companion Pet (/pet) systems."""

from __future__ import annotations

import asyncio
from contextlib import closing
from pathlib import Path
import random
import sqlite3
import tempfile
import types
import unittest
from unittest.mock import AsyncMock, patch

import config
from cogs.Casino.casino_pve import _insurance_note
from cogs.Economy.pet import PetCommands, PetRollAgainView
from cogs.Economy.story import StoryCommands
from cogs.Utils.server_config import ServerConfig
from utils.economy_db import EconomyDB, EconomyError
from utils.pathway_data import JOB_ORDER
from utils.story_pet_data import (
    GRADE_GIANT,
    GRADE_HISTORICAL,
    GRADE_LEGENDARY,
    GRADE_MYTH,
    PET_DEFS,
    STORY_DEFS,
    STORY_ORDER,
    compute_pet_effects,
    compute_pet_multiplier,
    roll_single_pet_tier,
)


def _fake_inter(guild_id: int = 1001, user_id: int = 42, *, is_admin: bool = True):
    author = types.SimpleNamespace(
        id=user_id,
        bot=False,
        display_name=f"User{user_id}",
        mention=f"<@{user_id}>",
        display_avatar=types.SimpleNamespace(url="https://example.com/a.png"),
        guild_permissions=types.SimpleNamespace(manage_guild=is_admin, administrator=is_admin),
    )
    guild = types.SimpleNamespace(id=guild_id, name="TestServer")
    channel = types.SimpleNamespace(id=999, parent_id=None)
    inter = types.SimpleNamespace(
        guild=guild,
        channel=channel,
        author=author,
        message=types.SimpleNamespace(edit=AsyncMock()),
        response=types.SimpleNamespace(
            send_message=AsyncMock(),
            edit_message=AsyncMock(),
            defer=AsyncMock(),
            is_done=lambda: False,
        ),
        followup=types.SimpleNamespace(send=AsyncMock()),
        edit_original_response=AsyncMock(),
        original_message=AsyncMock(return_value=types.SimpleNamespace(edit=AsyncMock())),
    )
    return inter


class _ZeroRng:
    def random(self):
        return 0.0

    def randint(self, a, b):
        return a

    def choice(self, seq):
        return seq[0]


class _LowRng:
    def random(self):
        return 0.05

    def randint(self, a, b):
        return a

    def choice(self, seq):
        return seq[0]


class _FixedRng:
    def __init__(self, val: float):
        self._val = val

    def random(self):
        return self._val

    def randint(self, a, b):
        return a

    def choice(self, seq):
        return seq[0]


class TestStoryAndPetSystem(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_cfg_file = config.CONFIG_FILE
        config.CONFIG_FILE = Path(self._tmpdir.name) / "server_config.json"
        config.reset_setting(None)
        self.db = EconomyDB(Path(self._tmpdir.name) / "economy.db")
        self.gid = 1001
        self.uid = 777

    def tearDown(self):
        config.reset_setting(None)
        config.CONFIG_FILE = self._orig_cfg_file
        self._tmpdir.cleanup()

    # ------------------------------------------------------------------
    # P0 #1: Real main DDL migration (tier NOT NULL without DEFAULT) + post-migration INSERT + idempotency
    # ------------------------------------------------------------------
    def test_real_main_user_stories_migration_insert_and_idempotency(self):
        legacy_path = Path(self._tmpdir.name) / "real_main_legacy.db"
        with closing(sqlite3.connect(legacy_path)) as conn:
            # Exact DDL from origin/main (tier INTEGER NOT NULL with NO DEFAULT!)
            conn.execute(
                """
                CREATE TABLE user_stories (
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
            conn.executemany(
                "INSERT INTO user_stories VALUES (?, ?, ?, ?, ?, ?)",
                [
                    ("1001", "888", "sages_eye", 4, 100, 100),
                    ("1001", "888", "absolute_strength", 2, 110, 110),
                    ("1001", "888", "lie_eater", 3, 120, 120),
                    ("1001", "888", "industrial_revolution", 2, 130, 130),
                    ("1001", "888", "mystic_punch", 1, 140, 140),
                ],
            )
            conn.commit()

        migrated_db = EconomyDB(legacy_path)
        # Verify 'tier' column is gone
        with closing(sqlite3.connect(legacy_path)) as conn:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(user_stories)").fetchall()}
        self.assertNotIn("tier", cols)
        self.assertIn("grade", cols)

        # Verify all 5 legacy stories preserved & mapped without losing user progress
        prof = migrated_db.get_story_profile(1001, 888)
        self.assertEqual(prof["owned_map"]["sage_eye"]["grade"], GRADE_GIANT)
        self.assertEqual(prof["owned_map"]["supreme_skill"]["grade"], GRADE_LEGENDARY)
        self.assertEqual(prof["owned_map"]["lie_eater"]["grade"], GRADE_MYTH)
        self.assertEqual(prof["owned_map"]["rebel_scenario"]["grade"], GRADE_LEGENDARY)
        self.assertEqual(prof["owned_map"]["dao_heart"]["grade"], GRADE_HISTORICAL)
        # Auto-equipped top 2 migrated stories so existing users don't lose active buffs
        self.assertEqual(prof["slot_1"], "sage_eye")
        self.assertEqual(prof["slot_2"], "lie_eater")

        # Crucial regression: INSERTing a brand-new story AFTER migration must NOT hit NOT NULL user_stories.tier!
        migrated_db.credit(1001, 888, 50_000)
        m = migrated_db.place_pve_bet(1001, 888, "mines", 1000)
        settle = migrated_db.settle_pve_match(
            1001, 888, m["match_id"], "mines", total_wagered=1000, payout=15000, won=True,
            details={"bombs": 8, "revealed": 8},
        )
        self.assertGreater(settle["balance"], 50_000)
        # Also unlock a brand-new story for a brand-new user in the migrated DB
        with migrated_db._lock, migrated_db._connect(write=True) as conn:
            new_u = migrated_db._unlock_or_upgrade_story_locked(conn, "1001", "999", "underworld_breaker", GRADE_HISTORICAL, 2000)
        self.assertIsNotNone(new_u)
        self.assertEqual(migrated_db.get_story_profile(1001, 999)["owned_map"]["underworld_breaker"]["grade"], GRADE_HISTORICAL)

        # Running migration a second time must be idempotent
        migrated_db_2 = EconomyDB(legacy_path)
        prof2 = migrated_db_2.get_story_profile(1001, 888)
        self.assertEqual(len(prof2["owned_stories"]), 5)
        self.assertEqual(prof2["slot_1"], "sage_eye")

    # ------------------------------------------------------------------
    # P0 #2: settle_pve_match double-settle must NOT deadlock
    # ------------------------------------------------------------------
    def test_settle_pve_match_double_settle_no_deadlock(self):
        self.db.credit(self.gid, self.uid, 10_000)
        placed = self.db.place_pve_bet(self.gid, self.uid, "blackjack", 1000)
        first = self.db.settle_pve_match(
            self.gid, self.uid, placed["match_id"], "blackjack",
            total_wagered=1000, payout=2000, won=True,
            details={"player_natural_bj": False, "is_push": False},
        )
        self.assertEqual(first["balance"], 11_000)
        # Second call on already-finished match must return immediately (no self._lock re-acquire deadlock)
        second = self.db.settle_pve_match(
            self.gid, self.uid, placed["match_id"], "blackjack",
            total_wagered=1000, payout=2000, won=True,
        )
        self.assertEqual(second["balance"], 11_000)
        self.assertEqual(second["story_bonus"], 0)
        self.assertEqual(second["story_refund"], 0)
        self.assertEqual(second["unlocked_stories"], [])

    # ------------------------------------------------------------------
    # P0 #3: Special bribe one-time lock (no infinite +5,000 SC farm) + CCCD garnish
    # ------------------------------------------------------------------
    def test_special_bribe_one_time_lock_and_cccd_garnish(self):
        self.db.credit(self.gid, self.uid, 1000)
        # Create an overdue CCCD loan on self.uid so Anh Thơ Nụ garnishes incoming coins
        with self.db._lock, self.db._connect(write=True) as conn:
            conn.execute(
                """
                INSERT INTO cccd_loans (
                    guild_id, owner_id, borrower_id, lender_id, loan_kind,
                    borrowed_amount, redeem_total, debt_remaining, due_ts, created_at, updated_at
                ) VALUES (?, ?, ?, NULL, 'house', 1000, 1200, 1200, 1, 1, 1)
                """,
                (str(self.gid), str(self.uid), str(self.uid)),
            )

        res1 = self.db.resolve_work_sub_scenario(
            self.gid, self.uid, "dunggay", rebelled=False, base_wage=120, is_special_bribe=True
        )
        self.assertEqual(res1["coin_delta"], 5000)
        self.assertEqual(res1["garnished"], 1200)
        self.assertEqual(res1["debt_remaining"], 0)
        self.assertEqual(res1["balance_after"], 4800)
        self.assertTrue(self.db.get_story_profile(self.gid, self.uid)["bribe_claimed"])

        # Attempting to claim or refuse the special bribe again must be rejected
        with self.assertRaises(EconomyError):
            self.db.resolve_work_sub_scenario(
                self.gid, self.uid, "dunggay", rebelled=False, base_wage=120, is_special_bribe=True
            )
        with self.assertRaises(EconomyError):
            self.db.resolve_work_sub_scenario(
                self.gid, self.uid, "dunggay", rebelled=True, base_wage=120, is_special_bribe=True
            )

    # ------------------------------------------------------------------
    # P0 #4: /pet bag pagination & Discord 1,024-char field limit with 20/20 pets
    # ------------------------------------------------------------------
    def test_pet_bag_20_species_respects_discord_embed_limits(self):
        with self.db._lock, self.db._connect(write=True) as conn:
            self.db._ensure_pet_profile_row(conn, str(self.gid), str(self.uid), 1000)
            for pid in PET_DEFS:
                conn.execute(
                    "INSERT INTO user_pets (guild_id, user_id, pet_id, level, exp, stars, obtained_at, updated_at) VALUES (?, ?, ?, 10, 0, 5, 1000, 1000)",
                    (str(self.gid), str(self.uid), pid),
                )
            conn.execute(
                "UPDATE user_pet_profile SET equipped_pet_id = 'hac_long_vuc_tham' WHERE guild_id = ? AND user_id = ?",
                (str(self.gid), str(self.uid)),
            )

        bag = self.db.get_pet_bag(self.gid, self.uid)
        self.assertEqual(bag["owned_count"], 20)
        user = _fake_inter(self.gid, self.uid).author
        embeds = PetCommands._build_bag_embeds(user, user, bag)
        self.assertEqual(len(embeds), 4)  # 6 + 6 + 6 + 2 = 20

        seen_names: set[str] = set()
        for idx, emb in enumerate(embeds, start=1):
            total_len = len(emb.title or "") + len(emb.description or "")
            self.assertLessEqual(len(emb.title or ""), 256)
            self.assertLessEqual(len(emb.description or ""), 4096)
            for field in emb.fields:
                self.assertLessEqual(len(field.name), 256)
                self.assertLessEqual(
                    len(field.value), 1024, f"Page {idx} field '{field.name}' exceeded 1024 chars ({len(field.value)})"
                )
                total_len += len(field.name) + len(field.value)
                for pdef in PET_DEFS.values():
                    if pdef.name in field.value:
                        seen_names.add(pdef.name)
            self.assertLessEqual(total_len, 6000)
        self.assertEqual(len(seen_names), 20)

    # ------------------------------------------------------------------
    # P0 #5: Zero dead boss stories/pets; Dao Heart & Protector Pets work live
    # ------------------------------------------------------------------
    def test_dao_heart_and_protector_pets_live_mechanics(self):
        self.assertIn("dao_heart", STORY_DEFS)
        self.assertNotIn("calamity_ender", STORY_DEFS)
        self.assertEqual(len(STORY_ORDER), 8)
        self.assertTrue(all(p.archetype != "boss" for p in PET_DEFS.values()))
        self.assertEqual(sum(1 for p in PET_DEFS.values() if p.archetype == "protector"), 5)

        # Unlock dao_heart Grade 1 via 7-day daily streak (with custom streak threshold = 2)
        config.update_config_patch({"STORY_CONFIG.dao_heart_streak_g1": "2"})
        d1 = self.db.claim_daily(self.gid, self.uid, base=250, streak_bonus=50, streak_cap=700, today_override="2026-12-10")
        self.assertIsNone(d1["unlocked_story"])
        d2 = self.db.claim_daily(self.gid, self.uid, base=250, streak_bonus=50, streak_cap=700, today_override="2026-12-11")
        self.assertIsNotNone(d2["unlocked_story"])
        self.assertEqual(d2["unlocked_story"]["story_id"], "dao_heart")
        self.assertEqual(d2["unlocked_story"]["grade"], GRADE_HISTORICAL)

        # Equipping dao_heart boosts /daily reward, cultivation exp, and /work cooldown
        bonuses = self.db.get_story_pet_bonuses(self.gid, self.uid)
        self.assertEqual(bonuses["story_daily_pct"], 10)
        self.assertEqual(bonuses["exp_pct"], 12)
        self.assertEqual(bonuses["work_cd_pct"], 3)

        # Protector Mythic pet boosts shield_keep_chance & daily_pct
        fx_prot = compute_pet_effects("hac_long_vuc_tham", 10, 5)
        self.assertAlmostEqual(fx_prot["shield_keep_chance"], 0.52)
        self.assertEqual(fx_prot["daily_pct"], 60)

    # ------------------------------------------------------------------
    # P0 #6 + P1 #7 + P1 #10 (rates == 100%, set_nested rollback, zero-rate roll, 0 coin upgrade)
    # ------------------------------------------------------------------
    def test_config_invariants_set_nested_rollback_zero_values_and_zero_rate_roll(self):
        # set_nested rollback on cross-field invariant error
        with self.assertRaises(ValueError):
            config.set_nested("PET_CONFIG.pity_epic", "120")
        self.assertEqual(config.get_nested("PET_CONFIG.pity_epic"), 15)

        # Sum of 5 pet rates must equal 100.0%
        with self.assertRaises(ValueError):
            config.set_nested("PET_CONFIG.rate_mythic", "5.0")
        self.assertAlmostEqual(config.get_nested("PET_CONFIG.rate_mythic"), 0.1)

        # Zero-rate tier MUST NEVER drop even when rng.random() == 0.0
        zero_mythic_cfg = {
            "rate_common": 59.0,
            "rate_rare": 30.0,
            "rate_epic": 10.0,
            "rate_legendary": 1.0,
            "rate_mythic": 0.0,
            "pity_epic": 15,
            "pity_legendary": 80,
            "pity_mythic": 400,
        }
        rolled = roll_single_pet_tier(
            pity_epic=0, pity_legendary=0, pity_mythic=0, cfg=zero_mythic_cfg, rng=_ZeroRng()
        )
        self.assertEqual(rolled, "legendary")

        # Upgrade coin base = 0 must truly charge 0 SC (no `0 or 800` bug) AND preserve passive EXP
        config.update_config_patch({"PET_CONFIG.upgrade_coin_base": "0"})
        with self.db._lock, self.db._connect(write=True) as conn:
            self.db._ensure_pet_profile_row(conn, str(self.gid), str(self.uid), 1000)
            conn.execute(
                "UPDATE user_pet_profile SET essence = 500 WHERE guild_id = ? AND user_id = ?",
                (str(self.gid), str(self.uid)),
            )
            conn.execute(
                "INSERT INTO user_pets (guild_id, user_id, pet_id, level, exp, stars, obtained_at, updated_at) VALUES (?, ?, 'chuot_quan_net', 1, 15, 1, 1000, 1000)",
                (str(self.gid), str(self.uid)),
            )
        upg = self.db.upgrade_pet_with_essence(self.gid, self.uid, "chuot_quan_net")
        self.assertEqual(upg["coin_spent"], 0)
        self.assertEqual(upg["new_level"], 2)
        self.assertEqual(upg["pet"]["exp"], 15)  # Passive EXP preserved!

    # ------------------------------------------------------------------
    # P1 #10 + P2 #11 + P2 #12: Mines k_eff, Blackjack Push, Lie Eater rolling window + Surrender,
    # Underworld /pay anti-exploit, multi-story list, read-only queries
    # ------------------------------------------------------------------
    def test_casino_math_push_rolling_window_anti_pay_and_readonly_queries(self):
        # P2 #12: Read-only get_story_profile & get_pet_bag must not write rows for new user
        fresh_uid = 99999
        self.db.get_story_profile(self.gid, fresh_uid)
        self.db.get_pet_bag(self.gid, fresh_uid)
        with self.db._lock, self.db._connect(write=False) as conn:
            cnt_sp = conn.execute(
                "SELECT COUNT(*) FROM user_story_profile WHERE guild_id = ? AND user_id = ?",
                (str(self.gid), str(fresh_uid)),
            ).fetchone()[0]
            cnt_pp = conn.execute(
                "SELECT COUNT(*) FROM user_pet_profile WHERE guild_id = ? AND user_id = ?",
                (str(self.gid), str(fresh_uid)),
            ).fetchone()[0]
        self.assertEqual(cnt_sp, 0)
        self.assertEqual(cnt_pp, 0)

        self.db.credit(self.gid, self.uid, 500_000)

        # Mines k_eff: 12 bombs (4 safe tiles) has k_eff=4 -> GRADE_LEGENDARY (NOT GRADE_GIANT!)
        m12 = self.db.place_pve_bet(self.gid, self.uid, "mines", 1000)
        res12 = self.db.settle_pve_match(
            self.gid, self.uid, m12["match_id"], "mines",
            total_wagered=1000, payout=10000, won=True,
            details={"bombs": 12, "revealed": 4},
        )
        self.assertEqual(res12["unlocked_story"]["story_id"], "sage_eye")
        self.assertEqual(res12["unlocked_story"]["grade"], GRADE_LEGENDARY)

        # Mines 8 bombs (8 safe tiles) has k_eff=8 -> GRADE_GIANT!
        m8 = self.db.place_pve_bet(self.gid, self.uid, "mines", 1000)
        res8 = self.db.settle_pve_match(
            self.gid, self.uid, m8["match_id"], "mines",
            total_wagered=1000, payout=20000, won=True,
            details={"bombs": 8, "revealed": 8},
        )
        self.assertEqual(res8["unlocked_story"]["grade"], GRADE_GIANT)

        # Blackjack Push preserves bj_nat_streak: Nat BJ -> Push -> Nat BJ unlocks supreme_skill Grade 2
        for is_push, won, nat, pay in (
            (False, True, True, 2500),
            (True, False, False, 1000),
            (False, True, True, 2500),
        ):
            mbj = self.db.place_pve_bet(self.gid, self.uid, "blackjack", 1000)
            r_bj = self.db.settle_pve_match(
                self.gid, self.uid, mbj["match_id"], "blackjack",
                total_wagered=1000, payout=pay, won=won,
                details={"natural_bj": nat, "player_natural_bj": nat, "is_push": is_push},
            )
        self.assertEqual(self.db.get_story_profile(self.gid, self.uid)["owned_map"]["supreme_skill"]["grade"], GRADE_LEGENDARY)

        # Lie Eater rolling window (set window=20):
        # 20 early losses (including Surrender!) -> 0% WR, then 12 wins + 8 losses -> 60% WR -> GRADE_MYTH!
        uid2 = 778
        self.db.credit(self.gid, uid2, 500_000)
        config.update_config_patch({"STORY_CONFIG.lie_eater_window_games": "20"})
        # Surrender counts as a qualifying loss
        m_sur = self.db.place_pve_bet(self.gid, uid2, "blackjack", 1000)
        self.db.settle_pve_match(
            self.gid, uid2, m_sur["match_id"], "blackjack",
            total_wagered=1000, payout=500, won=False,
            details={"surrendered": True, "is_push": False},
        )
        self.assertEqual(self.db.get_story_profile(self.gid, uid2)["casino_qual_total"], 1)

        for _ in range(19):
            self.db.play_instant_pve(self.gid, uid2, "coinflip", bet=1000, payout=0, won=False)
        self.assertNotIn("lie_eater", self.db.get_story_profile(self.gid, uid2)["owned_map"])

        # Now win 12 + lose 7 + win final 8-bomb Mines (total 20 in rolling window = 13/20 = 65% WR)
        # Final Mines win unlocks BOTH sage_eye AND lie_eater in the same match -> unlocked_stories has 2 items!
        for _ in range(11):
            self.db.play_instant_pve(self.gid, uid2, "coinflip", bet=1000, payout=2000, won=True)
        for _ in range(8):
            self.db.play_instant_pve(self.gid, uid2, "coinflip", bet=1000, payout=0, won=False)
        m_dual = self.db.place_pve_bet(self.gid, uid2, "mines", 1000)
        dual_res = self.db.settle_pve_match(
            self.gid, uid2, m_dual["match_id"], "mines",
            total_wagered=1000, payout=15000, won=True,
            details={"bombs": 8, "revealed": 8},
        )
        dual_ids = {u["story_id"] for u in dual_res["unlocked_stories"]}
        self.assertEqual(dual_ids, {"sage_eye", "lie_eater"})
        note = _insurance_note(dual_res)
        self.assertIn("Con Ngươi Của Hiền Giả", note)
        self.assertIn("Kẻ Nuốt Lời Nói Dối", note)

        # Underworld /pay anti-alt: dumping wallet via /pay blocks Grade 2 'Châu Chấu Đá Xe'
        dumper = 3001
        friend = 3002
        whale = 3003
        self.db.credit(self.gid, dumper, 20_000)
        self.db.credit(self.gid, whale, 50_000)
        self.db.transfer(self.gid, dumper, friend, 19_950)
        rob_dump = self.db.execute_rob(
            self.gid, dumper, whale,
            success=True, steal_pct=20, fine_pct=25, min_target_wallet=100, cooldown_sec=60, rng=_LowRng(),
        )
        self.assertTrue(rob_dump["success"])
        self.assertNotIn("underworld_breaker", self.db.get_story_profile(self.gid, dumper)["owned_map"])

    # ------------------------------------------------------------------
    # P1 #8 + P1 #9: PetRollAgainView double-click lock & timeout + Admin audit logs + rate rebalance
    # ------------------------------------------------------------------
    def test_pet_roll_view_guard_timeout_and_admin_config_audit_logs(self):
        self.db.credit(self.gid, self.uid, 100_000)
        bot = types.SimpleNamespace(user=None, get_cog=lambda _: None)

        with (
            patch("cogs.Economy.story.get_economy_db", return_value=self.db),
            patch("cogs.Economy.pet.get_economy_db", return_value=self.db),
            patch("cogs.Economy.story.emit_log", new_callable=AsyncMock) as story_log_mock,
            patch("cogs.Economy.pet.emit_log", new_callable=AsyncMock) as pet_log_mock,
        ):
            story_cog = StoryCommands(bot)
            pet_cog = PetCommands(bot)

            # /story config updates & emits audit log
            inter_sc = _fake_inter(self.gid, self.uid, is_admin=True)
            asyncio.run(story_cog.story_config.callback(story_cog, inter_sc, setting="bribe_reward_sc", value="2500"))
            self.assertEqual(config.get_nested("STORY_CONFIG.bribe_reward_sc"), 2500)
            self.assertEqual(story_log_mock.call_count, 1)

            # /pet config rate_mythic auto-rebalances rate_common to preserve exact 100% sum & emits audit logs
            inter_pc = _fake_inter(self.gid, self.uid, is_admin=True)
            asyncio.run(pet_cog.pet_config.callback(pet_cog, inter_pc, setting="rate_mythic", value="0.5"))
            self.assertAlmostEqual(config.get_nested("PET_CONFIG.rate_mythic"), 0.5)
            self.assertAlmostEqual(config.get_nested("PET_CONFIG.rate_common"), 58.5)
            self.assertGreaterEqual(pet_log_mock.call_count, 2)

            # PetRollAgainView double-click guard & on_timeout button disable
            async def _test_view_guards():
                view = PetRollAgainView(pet_cog, self.uid)
                view.message = types.SimpleNamespace(edit=AsyncMock())
                view._busy = True
                busy_inter = _fake_inter(self.gid, self.uid)
                await view._handle_roll(busy_inter, 1)
                self.assertTrue(busy_inter.response.send_message.called)
                self.assertFalse(busy_inter.response.defer.called)

                await view.on_timeout()
                self.assertTrue(all(btn.disabled for btn in view.children))
                self.assertTrue(view.message.edit.called)

            asyncio.run(_test_view_guards())

            # /config parent regression check
            srv_cog = ServerConfig(bot)
            inter_srv = _fake_inter(self.gid, self.uid, is_admin=True)
            asyncio.run(srv_cog.config_command.callback(srv_cog, inter_srv))
            self.assertFalse(inter_srv.response.send_message.called)

    # ------------------------------------------------------------------
    # Follow-up Review (P1 #1-#4 & P2 #5-#6):
    # Atomic migration rollback, 8-story dynamic scale, cooldown cap,
    # finite float validation + rate_common UX, and broke_pay_in anti-griefing
    # ------------------------------------------------------------------
    def test_followup_review_migration_tx_scale_cooldown_nan_and_pay_griefing(self):
        from cogs.Economy.pet import PET_CONFIG_EDIT_CHOICES
        from utils.economy_db import command_cooldown_seconds, effective_command_cd_reduce_pct
        from utils.story_pet_data import STORY_DEFS, STORY_ORDER, format_story_grade_effect

        # 1. P1 #1: Migration runs inside an actual SQLite transaction & rolls back cleanly on failure
        tx_db_path = Path(self._tmpdir.name) / "tx_rollback_legacy.db"
        conn = sqlite3.connect(tx_db_path)
        conn.executescript(
            """
            CREATE TABLE user_stories (
                guild_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                story_id TEXT NOT NULL,
                tier INTEGER NOT NULL,
                unlocked_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL,
                PRIMARY KEY (guild_id, user_id, story_id)
            );
            INSERT INTO user_stories VALUES ('1', '42', 'sages_eye', 2, 1000, 1000);
            """
        )
        conn.commit()
        conn.close()

        with patch.object(
            EconomyDB,
            "_ensure_story_profile_row",
            side_effect=RuntimeError("simulated mid-migration crash"),
        ):
            with self.assertRaises(RuntimeError):
                EconomyDB(tx_db_path)

        # Verify legacy user_stories table & row survived untouched after ROLLBACK
        verify_conn = sqlite3.connect(tx_db_path)
        cols_after = {r[1] for r in verify_conn.execute("PRAGMA table_info(user_stories)").fetchall()}
        rows_after = verify_conn.execute("SELECT story_id, tier FROM user_stories").fetchall()
        verify_conn.close()
        self.assertIn("tier", cols_after)
        self.assertEqual(rows_after, [("sages_eye", 2)])

        # Retrying without failure succeeds and migrates cleanly
        migrated_db = EconomyDB(tx_db_path)
        prof_mig = migrated_db.get_story_profile(1, 42)
        self.assertIn("sage_eye", prof_mig["owned_map"])
        self.assertEqual(prof_mig["owned_map"]["sage_eye"]["grade"], 2)

        # 2. P1 #2: STORY_CONFIG.effect_scale_pct dynamically scales descriptions for ALL 8 stories
        for sid in STORY_ORDER:
            sdef = STORY_DEFS[sid]
            max_g = sdef.max_grade
            desc_100 = format_story_grade_effect(sid, max_g, {"effect_scale_pct": 100})
            desc_150 = format_story_grade_effect(sid, max_g, {"effect_scale_pct": 150})
            self.assertNotEqual(desc_100, desc_150, f"Story {sid} did not scale dynamically at 150%")

        abyss_g2_100 = format_story_grade_effect("abyss_dancer", 2, {"effect_scale_pct": 100})
        abyss_g2_150 = format_story_grade_effect("abyss_dancer", 2, {"effect_scale_pct": 150})
        self.assertIn("+2% tỉ lệ /pathway advance", abyss_g2_100)
        self.assertIn("+3% tỉ lệ /pathway advance", abyss_g2_150)

        sup_g3_150 = format_story_grade_effect("supreme_skill", 3, {"effect_scale_pct": 150})
        self.assertIn("+0.15x Natural BJ", sup_g3_150)

        # 3. P1 #3: Consistent work_cd_cap_pct across /work and command_cooldown_seconds
        config.set_nested("ECONOMY_CONFIG.work_cooldown_sec", 1800)
        config.set_nested("STORY_CONFIG.work_cd_cap_pct", 0)
        mods_20 = {"work_cd_reduce_pct": 20}
        self.assertEqual(effective_command_cd_reduce_pct("work", mods_20, story_cd_pct=0), 20)
        self.assertEqual(command_cooldown_seconds("work", mods_20, story_cd_pct=0), 1440)

        config.set_nested("STORY_CONFIG.work_cd_cap_pct", 10)
        mods_15 = {"work_cd_reduce_pct": 15}
        # Equipping Story (-3%) must NEVER make cooldown worse than Khí Vận (-15%) alone
        self.assertEqual(effective_command_cd_reduce_pct("work", mods_15, story_cd_pct=3), 15)
        self.assertEqual(command_cooldown_seconds("work", mods_15, story_cd_pct=3), 1530)

        config.set_nested("STORY_CONFIG.work_cd_cap_pct", 45)
        self.assertEqual(effective_command_cd_reduce_pct("work", {"work_cd_reduce_pct": 35}, story_cd_pct=15), 45)

        # 4. P1 #4: Reject NaN/Inf floats and disallow single-key rate_common edit in /pet config
        for bad_val in ("nan", "NaN", "inf", "-inf", float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                config.validate_setting_value("PET_CONFIG.rate_mythic", bad_val)
            with self.assertRaises(ValueError):
                config.set_nested("STORY_CONFIG.lie_eater_min_mult", bad_val)

        self.assertNotIn("rate_common", PET_CONFIG_EDIT_CHOICES)
        bot = types.SimpleNamespace(user=None, get_cog=lambda _: None)
        with patch("cogs.Economy.pet.get_economy_db", return_value=self.db):
            pet_cog = PetCommands(bot)
            inter_nan = _fake_inter(self.gid, self.uid, is_admin=True)
            asyncio.run(pet_cog.pet_config.callback(pet_cog, inter_nan, setting="rate_mythic", value="nan"))
            self.assertTrue(inter_nan.response.send_message.called)
            self.assertAlmostEqual(config.get_nested("PET_CONFIG.rate_mythic"), 0.1)

            inter_common = _fake_inter(self.gid, self.uid, is_admin=True)
            asyncio.run(pet_cog.pet_config.callback(pet_cog, inter_common, setting="rate_common", value="50"))
            self.assertTrue(inter_common.response.send_message.called)
            self.assertAlmostEqual(config.get_nested("PET_CONFIG.rate_common"), 58.9)

        # 5. P2 #6: broke_pay_in prevents both /pay 1 SC griefing and /pay pumping exploit
        victim = 4001
        griefer = 4002
        alt = 4003
        self.db.credit(self.gid, griefer, 50_000)
        # Mark victim broke (< 100 SC -> broke_since_ts set)
        self.db.credit(self.gid, victim, 50)
        self.db.play_instant_pve(self.gid, victim, "coinflip", bet=50, payout=0, won=False)
        # Griefer sends 1 SC via /pay -> must NOT wipe victim's broke_since_ts
        self.db.transfer(self.gid, griefer, victim, 1, tax_pct=0)
        # Victim legitimately earns 15,000 SC -> net_worth 15,001 - broke_pay_in 1 = 15,000 >= 15,000 -> UNLOCKS!
        win_res = self.db.claim_work(self.gid, victim, reward=15_000, cooldown_sec=60, job_title="grinding")
        self.assertIsNotNone(win_res["unlocked_story"])
        self.assertEqual(win_res["unlocked_story"]["story_id"], "underworld_breaker")

        # Alt gets broke, then gets pumped 20,000 SC via /pay and works for 100 SC -> net - pay_in = 100 < 15,000 -> BLOCKED!
        self.db.credit(self.gid, alt, 50)
        self.db.play_instant_pve(self.gid, alt, "coinflip", bet=50, payout=0, won=False)
        self.db.transfer(self.gid, griefer, alt, 20_000, tax_pct=0)
        alt_res = self.db.claim_work(self.gid, alt, reward=100, cooldown_sec=60, job_title="tiny")
        self.assertIsNone(alt_res["unlocked_story"])
        self.assertNotIn("underworld_breaker", self.db.get_story_profile(self.gid, alt)["owned_map"])

    def test_merge_main_and_edge_case_hardening(self):
        from cogs.Economy.economy import WorkSubScenarioView
        from cogs.Economy.story import StoryCodexView

        # 1. Config coexistence after merging main (AUTO_REPLY_CONFIG + STORY_CONFIG + PET_CONFIG)
        self.assertIn("AUTO_REPLY_CONFIG", config.DEFAULT_SETTINGS)
        self.assertIn("auto_reply", config.DEFAULT_SETTINGS["FEATURE_FLAGS"])
        self.assertIn("pets", config.DEFAULT_SETTINGS["FEATURE_FLAGS"])
        self.assertIn("STORY_CONFIG", config.DEFAULT_SETTINGS)
        self.assertIn("PET_CONFIG", config.DEFAULT_SETTINGS)

        # 2. settle_taixiu_user_bet (PvE) tracks broke & comeback story (underworld_breaker Grade 1)
        tx_uid = 5001
        self.db.credit(self.gid, tx_uid, 50)
        self.db.debit(self.gid, tx_uid, 50)
        self.db.settle_taixiu_user_bet(
            self.gid, tx_uid, stake=50, payout=0, won=False, is_pve=True, source="taixiu_pve", round_no=1
        )
        tx_win = self.db.settle_taixiu_user_bet(
            self.gid, tx_uid, stake=500, payout=16_000, won=True, is_pve=True, source="taixiu_pve", round_no=2
        )
        self.assertIsNotNone(tx_win["unlocked_story"])
        self.assertEqual(tx_win["unlocked_story"]["story_id"], "underworld_breaker")

        # 3. resolve_work_sub_scenario safe/bribe comeback & fail broke tracking
        sc_uid = 5002
        self.db.credit(self.gid, sc_uid, 50)
        # Force rebel fail (rng >= 0.70) -> penalty drops balance < 100 -> marks broke
        self.db.resolve_work_sub_scenario(
            self.gid, sc_uid, "dunggay", rebelled=True, base_wage=100, rng=_FixedRng(0.95)
        )
        # Earn near 15k then safe tip pushes over 15k -> unlocks comeback
        self.db.credit(self.gid, sc_uid, 14_990)
        safe_res = self.db.resolve_work_sub_scenario(
            self.gid, sc_uid, "dunggay", rebelled=False, base_wage=200
        )
        self.assertIsNotNone(safe_res["unlocked_story"])
        self.assertEqual(safe_res["unlocked_story"]["story_id"], "underworld_breaker")

        # 4. WorkSubScenarioView double-click responds cleanly instead of silent interaction fail
        bot = types.SimpleNamespace(user=None, get_cog=lambda _: None)
        async def _check_views():
            author = _fake_inter(self.gid, 5003).author
            sc_view = WorkSubScenarioView(bot, self.db, self.gid, author, job_id="dunggay", base_wage=100)
            sc_view.resolved = True
            dup_inter = _fake_inter(self.gid, 5003)
            await sc_view._resolve(dup_inter, rebelled=False)
            self.assertTrue(dup_inter.response.send_message.called)
            self.assertTrue(dup_inter.response.send_message.call_args.kwargs.get("ephemeral"))

            # StoryCodexView disables select on timeout
            codex_view = StoryCodexView(5003)
            codex_view.message = types.SimpleNamespace(edit=AsyncMock())
            await codex_view.on_timeout()
            self.assertTrue(codex_view.select.disabled)
            self.assertTrue(codex_view.message.edit.called)

        asyncio.run(_check_views())

        # 5. /pet config exact 4-decimal rate rebalance & negative rate rejection
        with patch("cogs.Economy.pet.get_economy_db", return_value=self.db):
            pet_cog = PetCommands(bot)
            inter_neg = _fake_inter(self.gid, self.uid, is_admin=True)
            asyncio.run(pet_cog.pet_config.callback(pet_cog, inter_neg, setting="rate_mythic", value="-5"))
            self.assertAlmostEqual(config.get_nested("PET_CONFIG.rate_mythic"), 0.1)

            inter_prec = _fake_inter(self.gid, self.uid, is_admin=True)
            asyncio.run(pet_cog.pet_config.callback(pet_cog, inter_prec, setting="rate_mythic", value="0.125"))
            total = sum(
                float(config.get_nested(f"PET_CONFIG.rate_{t}"))
                for t in ("common", "rare", "epic", "legendary", "mythic")
            )
            self.assertAlmostEqual(total, 100.0, places=4)


if __name__ == "__main__":
    unittest.main()
