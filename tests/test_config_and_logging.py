"""Automated tests for typed config.py, LogDB, and strict privacy guards in AuditLogger."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from pathlib import Path
import tempfile
import time
import types
import unittest
from unittest.mock import AsyncMock, patch

import config
from cogs.Economy.cooldowns import CooldownCommands
from cogs.Economy.cultivation import CultivationCommands
from cogs.Economy.economy import EconomyCommands
from cogs.Economy.pathway import PathwayCommands
from cogs.Economy.shop import ShopCommands
from cogs.Utils.server_config import ServerConfig
from utils.audit_logger import emit_log
from utils.economy_db import EconomyDB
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

    def test_economy_channel_access_rules_and_thread_inheritance(self):
        ch_a = types.SimpleNamespace(id=1001, parent_id=None)
        ch_b = types.SimpleNamespace(id=1002, parent_id=None)
        ch_c = types.SimpleNamespace(id=1003, parent_id=None)
        thread_in_a = types.SimpleNamespace(id=1099, parent_id=1001)

        # 1. Default: empty allowlist & blocklist -> all channels allowed
        self.assertEqual(config.get_nested("ECONOMY_CONFIG.allowed_channel_ids"), [])
        self.assertEqual(config.get_nested("ECONOMY_CONFIG.blocked_channel_ids"), [])
        self.assertIsNone(config.check_economy_channel_access(ch_a))
        self.assertIsNone(config.check_economy_channel_access(thread_in_a))

        # 2. Blocklist only: blocked channel (and threads inside it) rejected; other channels allowed
        config.update_config_patch({"ECONOMY_CONFIG.blocked_channel_ids": [1001]})
        self.assertIsNotNone(config.check_economy_channel_access(ch_a))
        self.assertIsNotNone(config.check_economy_channel_access(thread_in_a))
        self.assertIsNone(config.check_economy_channel_access(ch_b))

        # 3. Allowlist only: only listed channels (and threads inside them) allowed
        config.update_config_patch(
            {
                "ECONOMY_CONFIG.allowed_channel_ids": [1001, 1002],
                "ECONOMY_CONFIG.blocked_channel_ids": [],
            }
        )
        self.assertIsNone(config.check_economy_channel_access(ch_a))
        self.assertIsNone(config.check_economy_channel_access(thread_in_a))
        err_c = config.check_economy_channel_access(ch_c)
        self.assertIsNotNone(err_c)
        self.assertIn("<#1001>", err_c)
        self.assertIn("<#1002>", err_c)

        # 4. Conflict / precedence: blocklist always wins over allowlist and never hints blocked channels
        config.update_config_patch(
            {
                "ECONOMY_CONFIG.allowed_channel_ids": [1001, 1002],
                "ECONOMY_CONFIG.blocked_channel_ids": [1001],
            }
        )
        err_a = config.check_economy_channel_access(ch_a)
        self.assertIsNotNone(err_a)
        self.assertNotIn("<#1001>", err_a)
        self.assertIn("<#1002>", err_a)
        self.assertIsNone(config.check_economy_channel_access(ch_b))

    def test_server_config_economy_channel_command_and_cog_guards(self):
        eco_db = EconomyDB(Path(self._tmpdir.name) / "economy.db")
        srv_cog = ServerConfig(bot=types.SimpleNamespace())

        eco_cog = EconomyCommands.__new__(EconomyCommands)
        eco_cog.bot = types.SimpleNamespace(get_cog=lambda _n: None)
        eco_cog.db = eco_db
        eco_cog._active_steal_sessions = set()

        shop_cog = ShopCommands.__new__(ShopCommands)
        shop_cog.bot = types.SimpleNamespace(get_cog=lambda _n: None)
        shop_cog.db = eco_db

        cd_cog = CooldownCommands.__new__(CooldownCommands)
        cd_cog.bot = types.SimpleNamespace(get_cog=lambda _n: None)
        cd_cog.db = eco_db

        cult_cog = CultivationCommands.__new__(CultivationCommands)
        cult_cog.bot = types.SimpleNamespace(get_cog=lambda _n: None)
        cult_cog.db = eco_db

        pw_cog = PathwayCommands.__new__(PathwayCommands)
        pw_cog.bot = types.SimpleNamespace(get_cog=lambda _n: None)
        pw_cog.db = eco_db

        ch_allow = types.SimpleNamespace(id=5001, mention="<#5001>", type=None, parent_id=None)
        ch_other = types.SimpleNamespace(id=5002, mention="<#5002>", type=None, parent_id=None)

        def _make_inter(channel_obj):
            sent: list[dict] = []
            inter = types.SimpleNamespace(
                guild=types.SimpleNamespace(id=777, name="TestGuild", icon=None, get_channel=lambda _cid: None),
                channel=channel_obj,
                author=types.SimpleNamespace(
                    id=42,
                    bot=False,
                    display_name="AdminUser",
                    display_avatar=types.SimpleNamespace(url="https://example.com/a.png"),
                ),
                response=types.SimpleNamespace(
                    is_done=lambda: False,
                    send_message=AsyncMock(side_effect=lambda **kw: sent.append(kw)),
                ),
            )
            return inter, sent

        async def _run():
            with patch.object(srv_cog, "_log_config_change", new=AsyncMock()):
                # Add ch_allow to allowlist
                inter1, sent1 = _make_inter(ch_other)
                await srv_cog._run_economy_channel(inter1, mode="allow", action="add", channel=ch_allow)
                self.assertEqual(config.get_nested("ECONOMY_CONFIG.allowed_channel_ids"), [5001])
                self.assertTrue(sent1[0]["ephemeral"])

                # Economy cogs reject ch_other (ephemeral error) and allow ch_allow
                for cog in (eco_cog, shop_cog, cd_cog, cult_cog, pw_cog):
                    bad_inter, bad_sent = _make_inter(ch_other)
                    self.assertFalse(await cog._ensure_enabled(bad_inter))
                    self.assertTrue(bad_sent[0]["ephemeral"])
                    self.assertIn("<#5001>", bad_sent[0]["embed"].description)

                    ok_inter, ok_sent = _make_inter(ch_allow)
                    self.assertTrue(await cog._ensure_enabled(ok_inter))
                    self.assertEqual(len(ok_sent), 0)

                # Shop admin mode (check_channel=False) remains usable in staff channel ch_other
                staff_inter, _ = _make_inter(ch_other)
                self.assertTrue(await shop_cog._ensure_enabled(staff_inter, check_channel=False))

                # Adding ch_allow to blocklist automatically removes it from allowlist
                inter2, _ = _make_inter(ch_other)
                await srv_cog._run_economy_channel(inter2, mode="block", action="add", channel=ch_allow)
                self.assertEqual(config.get_nested("ECONOMY_CONFIG.allowed_channel_ids"), [])
                self.assertEqual(config.get_nested("ECONOMY_CONFIG.blocked_channel_ids"), [5001])

                # Now ch_allow is blocked while ch_other is allowed (since allowlist became empty = all channels)
                chk_blocked, _ = _make_inter(ch_allow)
                self.assertFalse(await eco_cog._ensure_enabled(chk_blocked))
                chk_other, _ = _make_inter(ch_other)
                self.assertTrue(await eco_cog._ensure_enabled(chk_other))

                # Clear blocklist -> back to default (all channels allowed)
                inter3, _ = _make_inter(ch_other)
                await srv_cog._run_economy_channel(inter3, mode="block", action="clear")
                self.assertEqual(config.get_nested("ECONOMY_CONFIG.blocked_channel_ids"), [])
                chk_restored, _ = _make_inter(ch_allow)
                self.assertTrue(await eco_cog._ensure_enabled(chk_restored))

        asyncio.run(_run())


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
