"""Automated tests for Companion Pets (/pet) and Story v1 coexistence & migration."""

from __future__ import annotations

import asyncio
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import types
import unittest
from unittest.mock import AsyncMock, patch

import config
from cogs.Economy.pet import PET_CONFIG_EDIT_CHOICES, PetCommands, PetRollAgainView
from cogs.Utils.server_config import ServerConfig
from utils.economy_db import EconomyDB
from utils.story_data import STORY_DEFS, STORY_ORDER
from utils.story_pet_data import (
    PET_DEFS,
    compute_pet_effects,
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
    return types.SimpleNamespace(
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


class _ZeroRng:
    def random(self):
        return 0.0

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


class TestCompanionPetsAndStoryV1Migration(unittest.TestCase):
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
    # Reverse migration: Story v2 user_stories(grade) -> Story v1 user_stories(tier)
    # ------------------------------------------------------------------
    def test_v2_user_stories_reverse_migration_to_v1_and_idempotency(self):
        v2_path = Path(self._tmpdir.name) / "story_v2_snapshot.db"
        with closing(sqlite3.connect(v2_path)) as conn:
            conn.execute(
                """
                CREATE TABLE user_stories (
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    story_id TEXT NOT NULL,
                    grade INTEGER NOT NULL DEFAULT 1,
                    unlocked_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    PRIMARY KEY (guild_id, user_id, story_id)
                )
                """
            )
            conn.executemany(
                "INSERT INTO user_stories VALUES (?, ?, ?, ?, ?, ?)",
                [
                    ("1001", "888", "sage_eye", 4, 100, 100),
                    ("1001", "888", "supreme_skill", 3, 110, 110),  # clamps to tier 4 for (2, 4)
                    ("1001", "888", "lie_eater", 2, 120, 120),
                    ("1001", "888", "rebel_scenario", 2, 130, 130),
                    ("1001", "888", "dao_heart", 1, 140, 140),
                    ("1001", "888", "abyss_dancer", 3, 150, 150),  # v2-only, dropped cleanly
                    ("1001", "888", "beast_sovereign", 2, 160, 160),  # v2-only, dropped cleanly
                ],
            )
            conn.commit()

        migrated_db = EconomyDB(v2_path)
        with closing(sqlite3.connect(v2_path)) as conn:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(user_stories)").fetchall()}
        self.assertIn("tier", cols)
        self.assertNotIn("grade", cols)

        prof = migrated_db.get_user_story_profile(1001, 888)
        self.assertEqual(
            set(prof["unlocked"].keys()),
            {"sages_eye", "industrial_revolution", "absolute_strength", "mystic_punch", "lie_eater"},
        )
        self.assertEqual(prof["unlocked"]["sages_eye"]["tier"], 4)
        self.assertEqual(prof["unlocked"]["absolute_strength"]["tier"], 4)
        self.assertEqual(prof["unlocked"]["lie_eater"]["tier"], 2)
        self.assertEqual(prof["unlocked"]["industrial_revolution"]["tier"], 2)
        self.assertEqual(prof["unlocked"]["mystic_punch"]["tier"], 1)

        # Post-migration Story v1 unlock must work cleanly
        migrated_db.credit(1001, 999, 10_000)
        m = migrated_db.place_pve_bet(1001, 999, "mines", 500)
        res = migrated_db.settle_pve_match(
            1001,
            999,
            m["match_id"],
            "mines",
            total_wagered=500,
            payout=2000,
            won=True,
            details={"bombs": 8, "revealed": 8, "cleared_all": True},
        )
        self.assertEqual([u["story_id"] for u in res["story_unlocks"]], ["sages_eye"])
        self.assertEqual(res["story_unlocks"][0]["new_tier"], 4)

        # Re-opening DB is idempotent
        migrated_db_2 = EconomyDB(v2_path)
        prof2 = migrated_db_2.get_user_story_profile(1001, 888)
        self.assertEqual(len(prof2["unlocked"]), 5)

    def test_settle_pve_match_double_settle_no_deadlock(self):
        self.db.credit(self.gid, self.uid, 10_000)
        placed = self.db.place_pve_bet(self.gid, self.uid, "blackjack", 1000)
        first = self.db.settle_pve_match(
            self.gid,
            self.uid,
            placed["match_id"],
            "blackjack",
            total_wagered=1000,
            payout=2000,
            won=True,
            details={"player_natural_bj": False, "is_push": False},
        )
        self.assertEqual(first["balance"], 11_000)
        second = self.db.settle_pve_match(
            self.gid,
            self.uid,
            placed["match_id"],
            "blackjack",
            total_wagered=1000,
            payout=2000,
            won=True,
        )
        self.assertEqual(second["balance"], 11_000)
        self.assertEqual(second["story_win_bonus"], 0)
        self.assertEqual(second["story_unlocks"], [])

    # ------------------------------------------------------------------
    # /pet bag pagination & Discord 1,024-char field limit with 20/20 pets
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
                    len(field.value),
                    1024,
                    f"Page {idx} field '{field.name}' exceeded 1024 chars ({len(field.value)})",
                )
                total_len += len(field.name) + len(field.value)
                for pdef in PET_DEFS.values():
                    if pdef.name in field.value:
                        seen_names.add(pdef.name)
            self.assertLessEqual(total_len, 6000)
        self.assertEqual(len(seen_names), 20)

    # ------------------------------------------------------------------
    # Live Companion Pet archetypes + Story v1 coexistence
    # ------------------------------------------------------------------
    def test_all_four_pet_archetypes_live_mechanics_with_story_v1(self):
        self.assertEqual(len(STORY_ORDER), 9)
        self.assertEqual(set(STORY_DEFS.keys()), set(STORY_ORDER))
        self.assertTrue(all(p.archetype != "boss" for p in PET_DEFS.values()))
        self.assertEqual(sum(1 for p in PET_DEFS.values() if p.archetype == "protector"), 5)

        # Protector Mythic pet: shield_keep_chance & daily_pct
        fx_prot = compute_pet_effects("hac_long_vuc_tham", 10, 5)
        self.assertAlmostEqual(fx_prot["shield_keep_chance"], 0.52)
        self.assertEqual(fx_prot["daily_pct"], 60)

        with self.db._lock, self.db._connect(write=True) as conn:
            self.db._ensure_pet_profile_row(conn, str(self.gid), str(self.uid), 1000)
            for pid in ("hac_long_vuc_tham", "than_thu_tran_kho", "thien_su_thoi_gian"):
                conn.execute(
                    "INSERT INTO user_pets (guild_id, user_id, pet_id, level, exp, stars, obtained_at, updated_at) VALUES (?, ?, ?, 10, 0, 5, 1000, 1000)",
                    (str(self.gid), str(self.uid), pid),
                )

        # 1. Protector Pet boosts /daily reward (+60%) & keeps Rob Shield intact
        self.db.equip_pet(self.gid, self.uid, "hac_long_vuc_tham")
        daily_res = self.db.claim_daily(
            self.gid, self.uid, base=250, streak_bonus=50, streak_cap=700, today_override="2026-12-10"
        )
        self.assertEqual(daily_res["reward"], 400)  # 250 * 1.60

        robber_id = 8888
        self.db.credit(self.gid, robber_id, 5000)
        self.db.credit(self.gid, self.uid, 5000)
        self.db.seed_default_shop_items(self.gid)
        self.db.grant_inventory_by_effect(self.gid, self.uid, "rob_shield", 1)
        rob_res = self.db.execute_rob(
            self.gid,
            robber_id,
            self.uid,
            success=True,
            steal_pct=20,
            fine_pct=25,
            min_target_wallet=100,
            cooldown_sec=60,
            shield_block_chance=1.0,
            rng=_ZeroRng(),
        )
        self.assertTrue(rob_res["shield_triggered"])
        self.assertTrue(rob_res["shield_kept"])
        self.assertEqual(rob_res["shield_remaining"], 1)

        # 2. Guard Pet boosts bank_cap_pct and reduces rob loss
        self.db.equip_pet(self.gid, self.uid, "than_thu_tran_kho")
        bonuses = self.db.get_pet_bonuses(self.gid, self.uid)
        self.assertGreater(bonuses["bank_cap_pct"], 0)
        self.assertGreater(bonuses["rob_loss_reduce_pct"], 0)

        # 3. Mystic Pet boosts cultivation EXP and triggers extra digestion on /work tick
        self.db.equip_pet(self.gid, self.uid, "thien_su_thoi_gian")
        exp_res = self.db.add_cultivation_exp(self.gid, self.uid, 100)
        self.assertGreater(exp_res["added_exp"], 100)

        self.db.set_mundane_job(self.gid, self.uid, "dunggay")
        with self.db._lock, self.db._connect(write=True) as conn:
            conn.execute(
                "UPDATE user_pathways SET pathway_id = 'fool', sequence_num = 9, digestion = 10 WHERE guild_id = ? AND user_id = ?",
                (str(self.gid), str(self.uid)),
            )
        tick = self.db.process_work_pathway_tick(
            self.gid,
            self.uid,
            digestion_chance=0.0,
            rng=_ZeroRng(),
        )
        self.assertEqual(tick["pet_extra_digestion"], 2)
        self.assertEqual(tick["digestion_added"], 2)

    # ------------------------------------------------------------------
    # Config invariants, zero-rate roll, 0 coin upgrade, read-only queries
    # ------------------------------------------------------------------
    def test_pet_config_invariants_zero_rate_and_readonly_queries(self):
        fresh_uid = 99999
        self.db.get_user_story_profile(self.gid, fresh_uid)
        self.db.get_pet_bag(self.gid, fresh_uid)
        with self.db._lock, self.db._connect(write=False) as conn:
            cnt_pp = conn.execute(
                "SELECT COUNT(*) FROM user_pet_profile WHERE guild_id = ? AND user_id = ?",
                (str(self.gid), str(fresh_uid)),
            ).fetchone()[0]
        self.assertEqual(cnt_pp, 0)

        # set_nested rollback on cross-field invariant error
        with self.assertRaises(ValueError):
            config.set_nested("PET_CONFIG.pity_epic", "120")
        self.assertEqual(config.get_nested("PET_CONFIG.pity_epic"), 15)

        # Sum of 5 pet rates must equal 100.0%
        with self.assertRaises(ValueError):
            config.set_nested("PET_CONFIG.rate_mythic", "5.0")
        self.assertAlmostEqual(config.get_nested("PET_CONFIG.rate_mythic"), 0.1)

        # Reject NaN/Inf floats
        for bad_val in ("nan", "NaN", "inf", "-inf", float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                config.validate_setting_value("PET_CONFIG.rate_mythic", bad_val)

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

        # Upgrade coin base = 0 charges 0 SC AND preserves passive EXP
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
        self.assertEqual(upg["pet"]["exp"], 15)

    # ------------------------------------------------------------------
    # PetRollAgainView guards, /pet config rebalance & audit logs, /config parent
    # ------------------------------------------------------------------
    def test_pet_roll_view_guard_timeout_and_config_audit_logs(self):
        self.db.credit(self.gid, self.uid, 100_000)
        bot = types.SimpleNamespace(user=None, get_cog=lambda _: None)

        self.assertIn("AUTO_REPLY_CONFIG", config.DEFAULT_SETTINGS)
        self.assertIn("STORY_CONFIG", config.DEFAULT_SETTINGS)
        self.assertIn("PET_CONFIG", config.DEFAULT_SETTINGS)
        self.assertIn("mines_k_t1", config.DEFAULT_SETTINGS["STORY_CONFIG"])
        self.assertNotIn("rate_common", PET_CONFIG_EDIT_CHOICES)

        with (
            patch("cogs.Economy.pet.get_economy_db", return_value=self.db),
            patch("cogs.Economy.pet.emit_log", new_callable=AsyncMock) as pet_log_mock,
        ):
            pet_cog = PetCommands(bot)

            # /pet config rate_mythic auto-rebalances rate_common to preserve 100% sum & emits audit logs
            inter_pc = _fake_inter(self.gid, self.uid, is_admin=True)
            asyncio.run(pet_cog.pet_config.callback(pet_cog, inter_pc, setting="rate_mythic", value="0.5"))
            self.assertAlmostEqual(config.get_nested("PET_CONFIG.rate_mythic"), 0.5)
            self.assertAlmostEqual(config.get_nested("PET_CONFIG.rate_common"), 58.5)
            self.assertGreaterEqual(pet_log_mock.call_count, 2)

            # Reject negative & NaN rates and reject direct rate_common edit
            inter_neg = _fake_inter(self.gid, self.uid, is_admin=True)
            asyncio.run(pet_cog.pet_config.callback(pet_cog, inter_neg, setting="rate_mythic", value="-5"))
            self.assertAlmostEqual(config.get_nested("PET_CONFIG.rate_mythic"), 0.5)

            inter_nan = _fake_inter(self.gid, self.uid, is_admin=True)
            asyncio.run(pet_cog.pet_config.callback(pet_cog, inter_nan, setting="rate_mythic", value="nan"))
            self.assertAlmostEqual(config.get_nested("PET_CONFIG.rate_mythic"), 0.5)

            inter_common = _fake_inter(self.gid, self.uid, is_admin=True)
            asyncio.run(pet_cog.pet_config.callback(pet_cog, inter_common, setting="rate_common", value="50"))
            self.assertAlmostEqual(config.get_nested("PET_CONFIG.rate_common"), 58.5)

            # Exact 4-decimal rate rebalance
            inter_prec = _fake_inter(self.gid, self.uid, is_admin=True)
            asyncio.run(pet_cog.pet_config.callback(pet_cog, inter_prec, setting="rate_mythic", value="0.125"))
            total = sum(
                float(config.get_nested(f"PET_CONFIG.rate_{t}"))
                for t in ("common", "rare", "epic", "legendary", "mythic")
            )
            self.assertAlmostEqual(total, 100.0, places=4)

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

            # Roll x10 works end-to-end without Story v2 coupling
            roll_res = self.db.roll_pets(self.gid, self.uid, 10, rng=_FixedRng(0.5))
            self.assertEqual(roll_res["count"], 10)
            self.assertEqual(len(roll_res["results"]), 10)
            self.assertGreaterEqual(roll_res["species_owned"], 1)


if __name__ == "__main__":
    unittest.main()
