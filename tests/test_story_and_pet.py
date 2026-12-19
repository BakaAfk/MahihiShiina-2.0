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
from cogs.Economy.pet import PetCommands
from cogs.Economy.story import StoryCommands
from cogs.Utils.server_config import ServerConfig
from utils.economy_db import EconomyDB
from utils.pathway_data import JOB_ORDER
from utils.story_pet_data import (
    GRADE_GIANT,
    GRADE_HISTORICAL,
    GRADE_LEGENDARY,
    GRADE_MYTH,
    PET_DEFS,
    compute_pet_effects,
    compute_pet_multiplier,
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
        response=types.SimpleNamespace(
            send_message=AsyncMock(),
            edit_message=AsyncMock(),
            is_done=lambda: False,
        ),
        followup=types.SimpleNamespace(send=AsyncMock()),
    )
    return inter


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

    def test_pet_rates_sum_100_and_lv10_5star_exact_2x(self):
        pet_cfg = config.get_setting("PET_CONFIG")
        self.assertAlmostEqual(pet_cfg["rate_common"], 58.9)
        self.assertAlmostEqual(pet_cfg["rate_rare"], 30.0)
        self.assertAlmostEqual(pet_cfg["rate_epic"], 10.0)
        self.assertAlmostEqual(pet_cfg["rate_legendary"], 1.0)
        self.assertAlmostEqual(pet_cfg["rate_mythic"], 0.1)
        total = (
            pet_cfg["rate_common"]
            + pet_cfg["rate_rare"]
            + pet_cfg["rate_epic"]
            + pet_cfg["rate_legendary"]
            + pet_cfg["rate_mythic"]
        )
        self.assertAlmostEqual(total, 100.0, places=3)
        self.assertEqual(len(PET_DEFS), 20)

        # Reject invalid pity ordering or all-zero rate sum
        with self.assertRaises(ValueError):
            config.update_config_patch({"PET_CONFIG.pity_epic": "120"})
        with self.assertRaises(ValueError):
            config.update_config_patch(
                {
                    "PET_CONFIG.rate_common": "0",
                    "PET_CONFIG.rate_rare": "0",
                    "PET_CONFIG.rate_epic": "0",
                    "PET_CONFIG.rate_legendary": "0",
                    "PET_CONFIG.rate_mythic": "0",
                }
            )

        # Lv.1 1★ = 1.00x; Lv.10 5★ = 2.00x
        self.assertAlmostEqual(compute_pet_multiplier(1, 1), 1.00)
        self.assertAlmostEqual(compute_pet_multiplier(10, 5), 2.00)
        fx_lv1 = compute_pet_effects("dokkaebi_tui_vang", 1, 1)
        fx_max = compute_pet_effects("dokkaebi_tui_vang", 10, 5)
        self.assertEqual(fx_lv1["work_pct"], 20)
        self.assertEqual(fx_max["work_pct"], 40)

    def test_legacy_pr6_user_stories_schema_migration(self):
        legacy_path = Path(self._tmpdir.name) / "legacy_pr6.db"
        with closing(sqlite3.connect(legacy_path)) as conn:
            conn.execute(
                """
                CREATE TABLE user_stories (
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    story_id TEXT NOT NULL,
                    tier INTEGER NOT NULL DEFAULT 1,
                    equipped INTEGER NOT NULL DEFAULT 1,
                    unlocked_at INTEGER NOT NULL DEFAULT 0,
                    updated_at INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (guild_id, user_id, story_id)
                )
                """
            )
            rows = [
                ("1001", "888", "sages_eye", 4, 1, 100, 100),
                ("1001", "888", "absolute_strength", 2, 1, 100, 100),
                ("1001", "888", "lie_eater", 3, 1, 100, 100),
                ("1001", "888", "industrial_revolution", 2, 1, 100, 100),
                ("1001", "888", "mystic_punch", 1, 1, 100, 100),
            ]
            conn.executemany(
                "INSERT INTO user_stories VALUES (?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
            conn.commit()

        migrated_db = EconomyDB(legacy_path)
        prof = migrated_db.get_story_profile(1001, 888)
        self.assertEqual(prof["owned_map"]["sage_eye"]["grade"], GRADE_GIANT)
        self.assertEqual(prof["owned_map"]["supreme_skill"]["grade"], GRADE_LEGENDARY)
        self.assertEqual(prof["owned_map"]["lie_eater"]["grade"], GRADE_MYTH)
        self.assertNotIn("industrial_revolution", prof["owned_map"])
        self.assertNotIn("mystic_punch", prof["owned_map"])

    def test_pet_gacha_pity_star_merge_essence_upgrade_and_beast_sovereign(self):
        self.db.credit(self.gid, self.uid, 1_000_000)
        rng = random.Random(12345)

        # Force pity_mythic = 399 -> next single roll MUST be mythic (0.1%)
        with self.db._lock, self.db._connect(write=True) as conn:
            self.db._ensure_pet_profile_row(conn, str(self.gid), str(self.uid), 1000)
            conn.execute(
                "UPDATE user_pet_profile SET pity_mythic = 399, pity_legendary = 79 WHERE guild_id = ? AND user_id = ?",
                (str(self.gid), str(self.uid)),
            )
        r_myth = self.db.roll_pets(self.gid, self.uid, 1, rng=rng)
        self.assertEqual(r_myth["results"][0]["tier"], "mythic")
        self.assertEqual(r_myth["pity_mythic"], 0)
        self.assertEqual(r_myth["pity_legendary"], 0)

        # Force pity_legendary = 79 -> next single roll MUST be legendary (1.0%)
        with self.db._lock, self.db._connect(write=True) as conn:
            conn.execute(
                "UPDATE user_pet_profile SET pity_legendary = 79 WHERE guild_id = ? AND user_id = ?",
                (str(self.gid), str(self.uid)),
            )
        r_leg = self.db.roll_pets(self.gid, self.uid, 1, rng=rng)
        self.assertEqual(r_leg["results"][0]["tier"], "legendary")
        self.assertEqual(r_leg["pity_legendary"], 0)

        # Force an x10 pull containing 1 Legendary (pull #1 at pity 80) + 1 Mythic (pull #2 at pity 400) -> unlocks Giant beast_sovereign!
        with self.db._lock, self.db._connect(write=True) as conn:
            conn.execute(
                "UPDATE user_pet_profile SET pity_legendary = 79, pity_mythic = 398 WHERE guild_id = ? AND user_id = ?",
                (str(self.gid), str(self.uid)),
            )
        r_10 = self.db.roll_pets(self.gid, self.uid, 10, rng=rng)
        self.assertIsNotNone(r_10["unlocked_story"])
        self.assertEqual(r_10["unlocked_story"]["story_id"], "beast_sovereign")
        self.assertEqual(r_10["unlocked_story"]["grade"], GRADE_GIANT)

        # Roll x10 repeatedly until a species hits 5★ and converts overflow duplicates into Essence
        for _ in range(25):
            self.db.roll_pets(self.gid, self.uid, 10, rng=rng)
        bag = self.db.get_pet_bag(self.gid, self.uid)
        self.assertGreater(bag["essence"], 0)
        self.assertTrue(any(p["stars"] == 5 for p in bag["pets"]))

        # Upgrade an owned Lv.1 pet with Essence + SC, equip it, and verify passive EXP on /daily (+12) & /work (+8) = 20
        target_pet = bag["pets"][0]["pet_id"]
        upg = self.db.upgrade_pet_with_essence(self.gid, self.uid, target_pet)
        self.assertEqual(upg["old_level"], 1)
        self.assertEqual(upg["new_level"], 2)
        self.assertGreater(upg["essence_spent"], 0)

        self.db.equip_pet(self.gid, self.uid, target_pet)
        daily_res = self.db.claim_daily(self.gid, self.uid, base=250, streak_bonus=50, streak_cap=700)
        self.assertGreater(daily_res["reward"], 0)
        self.db.process_work_pathway_tick(self.gid, self.uid, rng=rng)
        bag_after = self.db.get_pet_bag(self.gid, self.uid)
        eq_row = next(p for p in bag_after["pets"] if p["pet_id"] == target_pet)
        self.assertEqual(eq_row["exp"], 20)

    def test_group_a_dramatic_stories_rebel_abyss_and_underworld(self):
        class _LowRng:
            def random(self):
                return 0.05

            def randint(self, a, b):
                return a

            def choice(self, seq):
                return seq[0]

        low_rng = _LowRng()

        # 1. Kẻ Phản Kháng Kịch Bản: rebel across all 7 jobs + refuse 5,000 SC bribe -> Giant Story!
        for idx, jid in enumerate(JOB_ORDER, start=1):
            res = self.db.resolve_work_sub_scenario(
                self.gid, self.uid, jid, rebelled=True, base_wage=120, rng=low_rng
            )
            self.assertTrue(res["rebel_won"])
            self.assertEqual(res["rebel_jobs_count"], idx)

        prof = self.db.get_story_profile(self.gid, self.uid)
        self.assertEqual(prof["owned_map"]["rebel_scenario"]["grade"], GRADE_MYTH)

        bribe_res = self.db.resolve_work_sub_scenario(
            self.gid, self.uid, "dunggay", rebelled=True, base_wage=120, is_special_bribe=True, rng=low_rng
        )
        self.assertIsNotNone(bribe_res["unlocked_story"])
        self.assertEqual(bribe_res["unlocked_story"]["grade"], GRADE_GIANT)

        # 2. Kẻ Khiêu Vũ Trên Bờ Vực Điên Loạn: low-digestion (<75%) breakthrough
        with self.db._lock, self.db._connect(write=True) as conn:
            self.db._ensure_pathway_row(conn, str(self.gid), str(self.uid), 1000)
            conn.execute(
                "UPDATE user_pathways SET pathway_id = 'fool', sequence_num = 5, digestion = 40, materials = 5 WHERE guild_id = ? AND user_id = ?",
                (str(self.gid), str(self.uid)),
            )
        adv = self.db.advance_pathway(self.gid, self.uid, rng=low_rng)
        self.assertTrue(adv["success"])
        self.assertEqual(adv["new_seq"], 4)
        self.assertEqual(adv["unlocked_story"]["story_id"], "abyss_dancer")
        self.assertEqual(adv["unlocked_story"]["grade"], GRADE_MYTH)

        # 3. Kẻ Lật Kèo Đế Chế Ngầm: David vs Goliath 10x rob + 3 defenses
        poor_id = 2001
        whale_id = 2002
        self.db.credit(self.gid, poor_id, 50)
        self.db.credit(self.gid, whale_id, 50_000)

        rob_res = self.db.execute_rob(
            self.gid,
            poor_id,
            whale_id,
            success=True,
            steal_pct=30,
            fine_pct=25,
            min_target_wallet=100,
            cooldown_sec=60,
            rng=low_rng,
        )
        self.assertTrue(rob_res["success"])
        p_story = self.db.get_story_profile(self.gid, poor_id)
        self.assertEqual(p_story["owned_map"]["underworld_breaker"]["grade"], GRADE_LEGENDARY)

        for tid in (3001, 3002, 3003):
            self.db.credit(self.gid, tid, 1000)
            self.db.execute_rob(
                self.gid,
                tid,
                poor_id,
                success=False,
                steal_pct=20,
                fine_pct=25,
                min_target_wallet=100,
                cooldown_sec=60,
                rng=low_rng,
            )
        p_story_after = self.db.get_story_profile(self.gid, poor_id)
        self.assertEqual(p_story_after["owned_map"]["underworld_breaker"]["grade"], GRADE_MYTH)

    def test_casino_probability_cap_mines_anti_abuse_taixiu_and_constellation(self):
        self.db.credit(self.gid, self.uid, 200_000)

        # 1-SC bet (< min_casino_bet 500) on 8-bomb Mines clear MUST NOT unlock Giant sage_eye
        m_small = self.db.place_pve_bet(self.gid, self.uid, "mines", 10)
        res_small = self.db.settle_pve_match(
            self.gid,
            self.uid,
            m_small["match_id"],
            "mines",
            total_wagered=10,
            payout=500,
            won=True,
            details={"bombs": 8, "revealed": 8},
        )
        self.assertIsNone(res_small["unlocked_story"])

        # 1-tile Mines cashout (x1.10 < x1.90) at 600 SC MUST NOT count toward Lie Eater qualifying games
        m_1tile = self.db.place_pve_bet(self.gid, self.uid, "mines", 600)
        self.db.settle_pve_match(
            self.gid,
            self.uid,
            m_1tile["match_id"],
            "mines",
            total_wagered=600,
            payout=660,
            won=True,
            details={"bombs": 2, "revealed": 1},
        )
        self.assertEqual(self.db.get_story_profile(self.gid, self.uid)["casino_qual_total"], 0)

        # Legit 8-bomb Mines full clear (8 safe tiles, bet 1,000 >= 500) unlocks Giant sage_eye!
        m_big = self.db.place_pve_bet(self.gid, self.uid, "mines", 1000)
        res_big = self.db.settle_pve_match(
            self.gid,
            self.uid,
            m_big["match_id"],
            "mines",
            total_wagered=1000,
            payout=15000,
            won=True,
            details={"bombs": 8, "revealed": 8},
        )
        self.assertIsNotNone(res_big["unlocked_story"])
        self.assertEqual(res_big["unlocked_story"]["story_id"], "sage_eye")
        self.assertEqual(res_big["unlocked_story"]["grade"], GRADE_GIANT)

        # Live Tài Xỉu PvE settlement applies sage_eye win bonus, whereas PvP does NOT!
        tx_pve = self.db.settle_taixiu_user_bet(
            self.gid, self.uid, stake=1000, payout=2000, won=True, is_pve=True, source="taixiu_pve", round_no=1
        )
        self.assertGreater(tx_pve["story_bonus"], 0)
        tx_pvp = self.db.settle_taixiu_user_bet(
            self.gid, self.uid, stake=1000, payout=2000, won=True, is_pve=False, source="taixiu_pvp", round_no=2
        )
        self.assertEqual(tx_pvp["story_bonus"], 0)

        # Daily Probability cap = 100, sage_eye costs 10/win -> 2 wins already consumed 20,
        # 8 more wins consume up to 100, 11th win gets 0 story_bonus!
        bonuses_received = [res_big["story_bonus"], tx_pve["story_bonus"]]
        for _ in range(10):
            r = self.db.play_instant_pve(
                self.gid, self.uid, "coinflip", bet=1000, payout=2000, won=True
            )
            bonuses_received.append(r["story_bonus"])
        self.assertEqual(sum(1 for b in bonuses_received if b > 0), 10)
        self.assertEqual(bonuses_received[-1], 0)
        self.assertEqual(self.db.get_story_profile(self.gid, self.uid)["prob_remaining"], 0)

        # Unlock 4 more Legendary+ stories (total 5) -> Constellation graduation unlocks slot_giant & custom title!
        with self.db._lock, self.db._connect(write=True) as conn:
            for sid in ("rebel_scenario", "abyss_dancer", "underworld_breaker", "calamity_ender"):
                self.db._unlock_or_upgrade_story_locked(conn, str(self.gid), str(self.uid), sid, GRADE_LEGENDARY, 2000)

        prof = self.db.set_constellation_title(self.gid, self.uid, "Quỷ Vương Cứu Rỗi")
        self.assertTrue(prof["is_constellation"])
        self.assertEqual(prof["constellation_title"], "Quỷ Vương Cứu Rỗi")
        prof = self.db.equip_story(self.gid, self.uid, "slot_giant", "sage_eye")
        self.assertEqual(prof["slot_giant"], "sage_eye")

    def test_story_pet_and_config_slash_commands(self):
        self.db.credit(self.gid, self.uid, 50_000)
        bot = types.SimpleNamespace(user=None, get_cog=lambda _: None)
        with (
            patch("cogs.Economy.story.get_economy_db", return_value=self.db),
            patch("cogs.Economy.pet.get_economy_db", return_value=self.db),
        ):
            story_cog = StoryCommands(bot)
            pet_cog = PetCommands(bot)

            inter = _fake_inter(self.gid, self.uid)
            asyncio.run(pet_cog.pet_roll.callback(pet_cog, inter, count=10))
            self.assertTrue(inter.response.send_message.called)

            inter_bag = _fake_inter(self.gid, self.uid)
            asyncio.run(pet_cog.pet_bag.callback(pet_cog, inter_bag, member=None))
            self.assertTrue(inter_bag.response.send_message.called)

            inter_sp = _fake_inter(self.gid, self.uid)
            asyncio.run(story_cog.story_profile.callback(story_cog, inter_sp, member=None))
            self.assertTrue(inter_sp.response.send_message.called)

            inter_cfg = _fake_inter(self.gid, self.uid, is_admin=True)
            asyncio.run(
                story_cog.story_config.callback(
                    story_cog, inter_cfg, setting="daily_probability_limit", value="120"
                )
            )
            self.assertEqual(config.get_nested("STORY_CONFIG.daily_probability_limit"), 120)

            # Regression: /config parent group must not pre-respond before subcommands like /config economy
            srv_cog = ServerConfig(bot)
            inter_srv = _fake_inter(self.gid, self.uid, is_admin=True)
            asyncio.run(srv_cog.config_command.callback(srv_cog, inter_srv))
            self.assertFalse(inter_srv.response.send_message.called)
            asyncio.run(
                srv_cog.config_economy.callback(
                    srv_cog, inter_srv, setting="work_cooldown_sec", value="60"
                )
            )
            self.assertEqual(inter_srv.response.send_message.call_count, 1)
            self.assertEqual(config.get_nested("ECONOMY_CONFIG.work_cooldown_sec"), 60)


if __name__ == "__main__":
    unittest.main()
