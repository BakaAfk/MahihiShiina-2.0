"""Automated tests for typed config.py, LogDB, and strict privacy guards in AuditLogger."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from pathlib import Path
import tempfile
import time
import unittest

import config
from utils.audit_logger import emit_log
from utils.log_db import LogDB


class TestConfigManager(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_cfg_file = config.CONFIG_FILE
        self._orig_runtime = deepcopy(config.RUNTIME_SETTINGS)
        config.CONFIG_FILE = Path(self._tmpdir.name) / "server_config.json"
        config.reset_setting()

    def tearDown(self):
        config.CONFIG_FILE = self._orig_cfg_file
        config.RUNTIME_SETTINGS.clear()
        config.RUNTIME_SETTINGS.update(self._orig_runtime)
        config._sync_globals()
        self._tmpdir.cleanup()

    def test_deep_merge_preserves_new_defaults(self):
        merged = config.deep_merge(
            {"ECONOMY_CONFIG": {"daily_base": 250, "work_min": 80}},
            {"ECONOMY_CONFIG": {"daily_base": 500}, "UNKNOWN_KEY": 999},
        )
        self.assertEqual(merged["ECONOMY_CONFIG"]["daily_base"], 500)
        self.assertEqual(merged["ECONOMY_CONFIG"]["work_min"], 80)
        self.assertNotIn("UNKNOWN_KEY", merged)

    def test_update_config_patch_and_persistence(self):
        changes = config.update_config_patch(
            {
                "ECONOMY_CONFIG.daily_base": 400,
                "ECONOMY_CONFIG.bank_max_balance": 50000,
                "ECONOMY_CONFIG.bank_max_pct": 70,
                "ECONOMY_CONFIG.bank_withdraw_fee_pct": 3,
                "ECONOMY_CONFIG.bank_withdraw_cooldown_sec": 600,
                "CULTIVATION_CONFIG.chat_event_chance": 1.2,
                "CASINO_CONFIG.pvp_house_rake_pct": 5,
                "FEATURE_FLAGS.poketwo_ping": False,
            }
        )
        self.assertEqual(len(changes), 8)
        self.assertEqual(config.get_nested("CULTIVATION_CONFIG.chat_event_chance"), 1.2)
        self.assertEqual(config.get_nested("ECONOMY_CONFIG.bank_max_pct"), 70)
        self.assertEqual(config.get_nested("ECONOMY_CONFIG.bank_withdraw_fee_pct"), 3)
        self.assertEqual(config.get_nested("ECONOMY_CONFIG.bank_withdraw_cooldown_sec"), 600)
        self.assertEqual(config.get_nested("ECONOMY_CONFIG.daily_base"), 400)
        self.assertEqual(config.get_nested("ECONOMY_CONFIG.bank_max_balance"), 50000)
        self.assertEqual(config.get_nested("CASINO_CONFIG.pvp_house_rake_pct"), 5)
        self.assertFalse(config.is_feature_enabled("poketwo_ping"))

        # Reload from disk and verify persistence
        reloaded = config.load_settings()
        self.assertEqual(reloaded["ECONOMY_CONFIG"]["daily_base"], 400)
        self.assertEqual(reloaded["ECONOMY_CONFIG"]["bank_max_balance"], 50000)

    def test_validation_rejects_invalid_and_cross_field_violations(self):
        with self.assertRaises(ValueError):
            config.update_config_patch({"ECONOMY_DB_FILE": "hack.db"})

        with self.assertRaises(ValueError):
            config.update_config_patch({"CASINO_CONFIG.min_bet": 10000, "CASINO_CONFIG.max_bet": 500})

        with self.assertRaises(ValueError):
            config.update_config_patch({"ECONOMY_CONFIG.msg_reward_min": 50, "ECONOMY_CONFIG.msg_reward_max": 10})

        with self.assertRaises(ValueError):
            config.update_config_patch({"ECONOMY_CONFIG.rob_steal_min_pct": 40, "ECONOMY_CONFIG.rob_steal_max_pct": 20})

        with self.assertRaises(ValueError):
            config.update_config_patch({"CASINO_CONFIG.pvp_house_rake_pct": 50})

        with self.assertRaises(ValueError):
            config.update_config_patch({"ECONOMY_CONFIG.bank_withdraw_fee_pct": 40})


class TestLoggingAndPrivacy(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db = LogDB(Path(self._tmpdir.name) / "logs.db")

    def tearDown(self):
        self._tmpdir.cleanup()

    def test_insert_query_filter_and_prune(self):
        gid = 123456
        now = int(time.time())
        self.db.insert_log(
            guild_id=gid,
            category="moderation",
            action="ban",
            level="warn",
            actor_id=1,
            actor_name="ModA",
            target_id=2,
            target_name="BadUser",
            title="Ban user",
            summary="Banned for spam",
            details={"reason": "spam"},
            created_at=now,
        )
        self.db.insert_log(
            guild_id=gid,
            category="economy",
            action="casino_big_win",
            level="info",
            actor_id=3,
            actor_name="LuckyPlayer",
            title="Jackpot",
            summary="Won 50000 SC",
            created_at=now - 100 * 86400,
        )

        res = self.db.query_logs(gid, category="moderation", search="spam")
        self.assertEqual(res["total"], 1)
        self.assertEqual(res["items"][0]["action"], "ban")

        stats = self.db.get_log_stats(gid, hours=24)
        self.assertEqual(stats["total_all"], 2)
        self.assertEqual(stats["total_window"], 1)
        self.assertEqual(stats["by_category"]["moderation"], 1)

        pruned = self.db.prune_old_logs(90)
        self.assertEqual(pruned, 1)
        self.assertEqual(self.db.query_logs(gid)["total"], 1)

    def test_privacy_exempt_channels_and_users(self):
        gid = 9999
        exempt_ch = 999000111
        exempt_uid = 999000222
        config.LOG_EXEMPT_CHANNEL_IDS.add(exempt_ch)
        config.LOG_EXEMPT_USER_IDS.add(exempt_uid)

        async def _run():
            # Exempt channel must NEVER be logged into logs.db
            ch_res = await emit_log(
                None,
                guild_id=gid,
                category="message",
                action="message_delete",
                actor_id=55555,
                channel_id=exempt_ch,
                title="Private channel",
                summary="Must never be stored",
                send_to_discord=False,
                db=self.db,
            )
            self.assertIsNone(ch_res)

            # Exempt user must be skipped when respect_ignore_user=True
            ignored_res = await emit_log(
                None,
                guild_id=gid,
                category="message",
                action="message_edit",
                actor_id=exempt_uid,
                channel_id=12345,
                title="Ignored user",
                summary="Should be skipped",
                send_to_discord=False,
                respect_ignore_user=True,
                db=self.db,
            )
            self.assertIsNone(ignored_res)

            # Normal event SHOULD be stored
            ok_res = await emit_log(
                None,
                guild_id=gid,
                category="message",
                action="message_delete",
                actor_id=77777,
                channel_id=12345,
                title="Normal delete",
                summary="Visible to admin",
                send_to_discord=False,
                db=self.db,
            )
            self.assertIsNotNone(ok_res)

        try:
            asyncio.run(_run())
        finally:
            config.LOG_EXEMPT_CHANNEL_IDS.discard(exempt_ch)
            config.LOG_EXEMPT_USER_IDS.discard(exempt_uid)
        all_logs = self.db.query_logs(gid)
        self.assertEqual(all_logs["total"], 1)
        self.assertEqual(all_logs["items"][0]["title"], "Normal delete")


if __name__ == "__main__":
    unittest.main()
