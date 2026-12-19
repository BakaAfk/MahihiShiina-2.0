"""Automated tests for Admin `/say`, Auto-Reply engine/listener, and Admin Dashboard APIs."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase
import disnake

import config
from cogs.Moderation.say import SayCommands, is_say_admin, parse_reply_target
from dashboard.admin_auth import AdminAuthManager
from dashboard.admin_routes import register_admin_routes
from dashboard.server import security_headers_middleware
from events.auto_reply import AutoReplyListener
from utils.auto_reply import (
    match_message_trigger,
    match_reaction_trigger,
    matches_channel_scope,
    matches_member_scope,
    normalize_auto_reply_rule,
    render_response_template,
    serialize_auto_reply_rule_web,
)
from utils.economy_db import EconomyDB
from utils.log_db import LogDB


class TestAutoReplyHelpers(unittest.TestCase):
    def test_normalize_and_match_vietnamese_modes(self):
        rule = normalize_auto_reply_rule(
            {
                "name": "Nhắc implement",
                "action_type": "message",
                "match_mode": "contains",
                "trigger": "implement chưa b",
                "response": "implement con me m",
                "ignore_accents": True,
                "cooldown_sec": 3,
                "channel_ids": ["1508191540529467402"],
                "user_ids": ["1508191540529467999"],
            }
        )
        self.assertTrue(rule["id"].startswith("ar_"))
        self.assertEqual(rule["channel_ids"], [1508191540529467402])
        self.assertEqual(rule["user_ids"], [1508191540529467999])
        self.assertTrue(match_message_trigger("ê bạn ơi implement chưa b?", rule))
        self.assertTrue(match_message_trigger("IMPLEMENT CHUA B", rule))

        strict_accents = dict(rule, ignore_accents=False)
        self.assertFalse(match_message_trigger("implement chua b", strict_accents))
        self.assertTrue(match_message_trigger("implement chưa b", strict_accents))

        # Word mode does not match inside another word
        word_rule = normalize_auto_reply_rule(
            {"match_mode": "word", "trigger": "implement", "response": "ok"}
        )
        self.assertTrue(match_message_trigger("đã implement chưa?", word_rule))
        self.assertFalse(match_message_trigger("reimplement thôi", word_rule))

        # Exact, starts_with, ends_with, regex
        self.assertTrue(
            match_message_trigger(
                "  implement chưa b ",
                normalize_auto_reply_rule({"match_mode": "exact", "trigger": "implement chưa b", "response": "x"}),
            )
        )
        self.assertTrue(
            match_message_trigger(
                "implement chưa b ơi",
                normalize_auto_reply_rule({"match_mode": "starts_with", "trigger": "implement", "response": "x"}),
            )
        )
        self.assertTrue(
            match_message_trigger(
                "hỏi thật implement chưa b",
                normalize_auto_reply_rule({"match_mode": "ends_with", "trigger": "chưa b", "response": "x"}),
            )
        )
        self.assertTrue(
            match_message_trigger(
                "imp123 ok",
                normalize_auto_reply_rule({"match_mode": "regex", "trigger": r"imp\d+", "response": "x"}),
            )
        )

    def test_validation_rejects_bad_rules(self):
        with self.assertRaises(ValueError):
            normalize_auto_reply_rule({"action_type": "message", "trigger": "", "response": "hi"})
        with self.assertRaises(ValueError):
            normalize_auto_reply_rule({"action_type": "message", "trigger": "hi", "response": ""})
        with self.assertRaises(ValueError):
            normalize_auto_reply_rule({"match_mode": "regex", "trigger": "[unclosed", "response": "hi"})
        with self.assertRaises(ValueError):
            normalize_auto_reply_rule({"trigger": "hi", "response": "ok", "chance_pct": 150})
        with self.assertRaises(ValueError):
            normalize_auto_reply_rule({"action_type": "unknown", "trigger": "hi", "response": "ok"})

    def test_reaction_scope_and_template_rendering(self):
        r_any = normalize_auto_reply_rule({"action_type": "reaction", "trigger": "", "response": "nice {user}"})
        self.assertTrue(match_reaction_trigger("😂", "😂", r_any))

        r_named = normalize_auto_reply_rule({"action_type": "reaction", "trigger": "pepega", "response": "lol"})
        self.assertTrue(match_reaction_trigger("<:pepega:12345>", "pepega", r_named))
        self.assertFalse(match_reaction_trigger("🔥", "🔥", r_named))

        scoped = normalize_auto_reply_rule(
            {"trigger": "hi", "response": "yo", "channel_ids": [100], "user_ids": [200], "role_ids": [300]}
        )
        self.assertTrue(matches_channel_scope(channel_id=999, parent_channel_id=100, rule=scoped))
        self.assertFalse(matches_channel_scope(channel_id=999, parent_channel_id=101, rule=scoped))
        self.assertTrue(matches_member_scope(user_id=200, role_ids={300, 301}, rule=scoped))
        self.assertFalse(matches_member_scope(user_id=200, role_ids={301}, rule=scoped))

        rendered = render_response_template(
            "Chào {user} ({display_name}) tại {channel} {unknown_brace}",
            user_id=42,
            username="tester",
            display_name="Tester",
            channel_id=77,
        )
        self.assertEqual(rendered, "Chào <@42> (Tester) tại <#77> {unknown_brace}")

        web_rule = serialize_auto_reply_rule_web(
            normalize_auto_reply_rule(
                {"trigger": "a", "response": "b", "channel_ids": [1508191540529467402]}
            )
        )
        self.assertEqual(web_rule["channel_ids"], ["1508191540529467402"])


class TestSayAndAutoReplyCogs(unittest.TestCase):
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

    def test_parse_reply_target_and_admin_checks(self):
        self.assertEqual(parse_reply_target("123456789012345678"), (None, 123456789012345678))
        self.assertEqual(
            parse_reply_target("https://discord.com/channels/111/222/333"),
            (222, 333),
        )
        with self.assertRaises(ValueError):
            parse_reply_target("not-a-message-id")

        owner = SimpleNamespace(id=config.OWNER_ID, guild_permissions=SimpleNamespace(administrator=False), roles=[])
        admin = SimpleNamespace(id=999, guild_permissions=SimpleNamespace(administrator=True), roles=[])
        role_admin = SimpleNamespace(
            id=888,
            guild_permissions=SimpleNamespace(administrator=False),
            roles=[SimpleNamespace(id=555555)],
        )
        normal = SimpleNamespace(id=777, guild_permissions=SimpleNamespace(administrator=False), roles=[])

        config.set_nested("ADMIN_ROLE_IDS", [555555])
        self.assertTrue(is_say_admin(owner))
        self.assertTrue(is_say_admin(admin))
        self.assertTrue(is_say_admin(role_admin))
        self.assertFalse(is_say_admin(normal))

    def test_say_command_sends_silently_and_rejects_non_admin(self):
        bot = MagicMock()
        cog = SayCommands(bot)

        async def _run():
            # Non-admin rejected
            normal_inter = MagicMock()
            normal_inter.author = SimpleNamespace(
                id=777,
                display_name="Member",
                guild_permissions=SimpleNamespace(administrator=False),
                roles=[],
            )
            normal_inter.response = MagicMock()
            normal_inter.response.is_done.return_value = False
            normal_inter.response.send_message = AsyncMock()
            await cog._run_say(normal_inter, "hello", None, None, None, False)
            normal_inter.response.send_message.assert_awaited_once()

            # Admin succeeds with safe AllowedMentions and reply reference
            sent_msg = SimpleNamespace(id=987654321, jump_url="https://discord.com/channels/1/2/987654321")
            target_ch = MagicMock()
            target_ch.id = 2002
            target_ch.name = "general"
            target_ch.guild = SimpleNamespace(id=1001)
            target_ch.send = AsyncMock(return_value=sent_msg)

            admin_inter = MagicMock()
            admin_inter.author = SimpleNamespace(
                id=111,
                display_name="Admin",
                display_avatar=SimpleNamespace(url="https://cdn.discordapp.com/embed/avatars/0.png"),
                guild_permissions=SimpleNamespace(administrator=True),
                roles=[],
            )
            admin_inter.guild = SimpleNamespace(id=1001)
            admin_inter.channel = target_ch
            admin_inter.response = MagicMock()
            admin_inter.response.defer = AsyncMock()
            admin_inter.edit_original_message = AsyncMock()

            with patch("cogs.Moderation.say.emit_log", new=AsyncMock()) as mock_log:
                await cog._run_say(admin_inter, "Xin chào @everyone", target_ch, "555666777", None, False)

            admin_inter.response.defer.assert_awaited_once_with(ephemeral=True)
            target_ch.send.assert_awaited_once()
            _, kwargs = target_ch.send.call_args
            self.assertEqual(kwargs["content"], "Xin chào @everyone")
            self.assertFalse(kwargs["allowed_mentions"].everyone)
            self.assertFalse(kwargs["allowed_mentions"].roles)
            self.assertEqual(kwargs["reference"].message_id, 555666777)
            admin_inter.edit_original_message.assert_awaited_once()
            mock_log.assert_awaited_once()
            self.assertEqual(mock_log.call_args.kwargs["action"], "admin_say")

        asyncio.run(_run())

    def test_auto_reply_listener_message_cooldown_and_actions(self):
        bot = MagicMock()
        bot.user = SimpleNamespace(id=1)
        listener = AutoReplyListener(bot)

        config.set_nested(
            "AUTO_REPLY_CONFIG.rules",
            [
                {
                    "id": "impl_rule",
                    "name": "Nhắc implement",
                    "enabled": True,
                    "action_type": "message",
                    "match_mode": "contains",
                    "trigger": "implement chưa b",
                    "ignore_accents": True,
                    "response": "implement con me m",
                    "reply_mode": "reply",
                    "mention_author": True,
                    "cooldown_sec": 60,
                    "chance_pct": 100,
                },
                {
                    "id": "join_rule",
                    "enabled": True,
                    "action_type": "member_join",
                    "trigger": "",
                    "response": "Welcome {user}!",
                    "reply_mode": "send",
                    "cooldown_sec": 0,
                    "channel_ids": [3003],
                },
            ],
        )

        async def _run():
            msg = MagicMock()
            msg.author = SimpleNamespace(id=501, name="dev", display_name="Dev", bot=False, roles=[])
            msg.guild = SimpleNamespace(id=1001)
            msg.channel = SimpleNamespace(id=2002, name="chat", parent_id=None)
            msg.content = "ê implement chua b"
            msg.reply = AsyncMock()

            # 1st trigger fires
            await listener.on_message(msg)
            msg.reply.assert_awaited_once()
            args, kwargs = msg.reply.call_args
            self.assertEqual(args[0], "implement con me m")
            self.assertTrue(kwargs["mention_author"])
            self.assertFalse(kwargs["allowed_mentions"].everyone)

            # 2nd immediate message is suppressed by cooldown (60s)
            await listener.on_message(msg)
            self.assertEqual(msg.reply.await_count, 1)

            # Bot messages never trigger
            bot_msg = MagicMock()
            bot_msg.author = SimpleNamespace(id=1, name="Bot", display_name="Bot", bot=True, roles=[])
            bot_msg.guild = SimpleNamespace(id=1001)
            bot_msg.channel = SimpleNamespace(id=2099, name="other", parent_id=None)
            bot_msg.content = "implement chưa b"
            bot_msg.reply = AsyncMock()
            await listener.on_message(bot_msg)
            bot_msg.reply.assert_not_awaited()

            # Feature flag off stops auto-reply
            config.set_nested("FEATURE_FLAGS.auto_reply", False)
            msg2 = MagicMock()
            msg2.author = SimpleNamespace(id=502, name="dev2", display_name="Dev2", bot=False, roles=[])
            msg2.guild = SimpleNamespace(id=1001)
            msg2.channel = SimpleNamespace(id=2099, name="other", parent_id=None)
            msg2.content = "implement chưa b"
            msg2.reply = AsyncMock()
            await listener.on_message(msg2)
            msg2.reply.assert_not_awaited()

            # Re-enable and test member_join
            config.set_nested("FEATURE_FLAGS.auto_reply", True)
            welcome_ch = MagicMock()
            welcome_ch.id = 3003
            welcome_ch.name = "welcome"
            welcome_ch.parent_id = None
            welcome_ch.send = AsyncMock()
            guild = MagicMock()
            guild.id = 1001
            guild.system_channel = None
            guild.get_channel_or_thread.return_value = welcome_ch

            member = SimpleNamespace(id=999, name="newbie", display_name="Newbie", bot=False, roles=[], guild=guild)
            await listener.on_member_join(member)
            welcome_ch.send.assert_awaited_once()
            self.assertEqual(welcome_ch.send.call_args.args[0], "Welcome <@999>!")

        asyncio.run(_run())


class _DummyAvatar:
    url = "https://cdn.discordapp.com/embed/avatars/0.png"


class _DummyTextChannel:
    def __init__(self, cid: int, name: str):
        self.id = cid
        self.name = name
        self.category = None
        self.position = 0
        self.sent_payloads: list[dict] = []

    async def send(self, **kwargs):
        self.sent_payloads.append(kwargs)
        return SimpleNamespace(id=777888999, jump_url=f"https://discord.com/channels/1/{self.id}/777888999")


class _DummyMember:
    def __init__(self, uid: int, name: str, admin: bool = True):
        self.id = uid
        self.name = name
        self.display_name = name
        self.bot = False
        self.display_avatar = _DummyAvatar()
        self.guild_permissions = SimpleNamespace(administrator=admin)
        self.roles = []


class _DummyGuild:
    def __init__(self, gid: int, members: list[_DummyMember], text_channels: list[_DummyTextChannel]):
        self.id = gid
        self.name = "Test Guild"
        self.icon = None
        self.members = members
        self.text_channels = text_channels
        self.voice_channels = []
        self.roles = []

    def get_member(self, uid: int):
        return next((m for m in self.members if m.id == uid), None)

    def get_channel(self, cid: int):
        return next((c for c in self.text_channels if c.id == cid), None)

    def get_channel_or_thread(self, cid: int):
        return self.get_channel(cid)


class _DummyBot:
    def __init__(self, guild: _DummyGuild):
        self._guild = guild
        self.guilds = [guild]
        self.user = SimpleNamespace(id=1, name="Bot")

    def get_guild(self, gid: int):
        return self._guild

    def get_user(self, uid: int):
        return self._guild.get_member(uid)

    def get_channel(self, cid: int):
        return self._guild.get_channel(cid)


class TestAutoReplyAndSayWebAPI(AioHTTPTestCase):
    async def get_application(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_cfg_file = config.CONFIG_FILE
        self._orig_runtime = deepcopy(config.RUNTIME_SETTINGS)
        config.CONFIG_FILE = Path(self._tmpdir.name) / "server_config.json"
        config.reset_setting()

        self.admin_member = _DummyMember(111222333, "AdminTester", admin=True)
        self.text_ch = _DummyTextChannel(1508191540529467402, "general")
        self.guild = _DummyGuild(config.GUILD_ID, [self.admin_member], [self.text_ch])
        self.bot = _DummyBot(self.guild)

        self.log_db = LogDB(Path(self._tmpdir.name) / "logs.db")
        self.eco_db = EconomyDB(Path(self._tmpdir.name) / "economy.db")
        self.auth = AdminAuthManager(self.bot, log_db=self.log_db)

        app = web.Application(middlewares=[security_headers_middleware])
        register_admin_routes(app, self.bot, auth=self.auth, log_db=self.log_db, economy_db=self.eco_db)
        return app

    async def tearDownAsync(self):
        await super().tearDownAsync()
        config.CONFIG_FILE = self._orig_cfg_file
        config.RUNTIME_SETTINGS.clear()
        config.RUNTIME_SETTINGS.update(self._orig_runtime)
        config._sync_globals()
        self._tmpdir.cleanup()

    async def _login(self) -> str:
        ch = self.auth.issue_login_challenge(self.admin_member, is_owner=False)
        resp = await self.client.post("/api/admin/auth/otp", json={"code": ch["otp_code"]})
        self.assertEqual(resp.status, 200)
        return (await resp.json())["csrf_token"]

    async def test_auto_reply_crud_and_admin_say_endpoints(self):
        # Unauthenticated blocked
        self.assertEqual((await self.client.get("/api/admin/auto-replies")).status, 401)
        self.assertEqual((await self.client.post("/api/admin/say", json={})).status, 401)

        csrf = await self._login()

        # CSRF enforced on mutations
        no_csrf = await self.client.post(
            "/api/admin/auto-replies",
            json={"trigger": "implement chưa b", "response": "implement con me m"},
        )
        self.assertEqual(no_csrf.status, 403)

        # Create rule with 19-digit Snowflake ID
        snowflake_ch = str(self.text_ch.id)
        create_res = await self.client.post(
            "/api/admin/auto-replies",
            json={
                "name": "Nhắc implement",
                "action_type": "message",
                "match_mode": "contains",
                "trigger": "implement chưa b",
                "response": "implement con me m",
                "ignore_accents": True,
                "channel_ids": [snowflake_ch],
            },
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(create_res.status, 201)
        created = await create_res.json()
        rule = created["rule"]
        self.assertEqual(rule["trigger"], "implement chưa b")
        self.assertEqual(rule["response"], "implement con me m")
        self.assertEqual(rule["channel_ids"], [snowflake_ch])
        rule_id = rule["id"]

        # Verify persisted in config.py as exact int
        persisted = config.get_nested("AUTO_REPLY_CONFIG.rules")
        self.assertEqual(len(persisted), 1)
        self.assertEqual(persisted[0]["channel_ids"], [int(snowflake_ch)])

        # PATCH toggle & update response
        patch_res = await self.client.patch(
            f"/api/admin/auto-replies/{rule_id}",
            json={"enabled": False, "cooldown_sec": 12},
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(patch_res.status, 200)
        patched = (await patch_res.json())["rule"]
        self.assertFalse(patched["enabled"])
        self.assertEqual(patched["cooldown_sec"], 12)
        self.assertEqual(patched["response"], "implement con me m")

        # Invalid regex rejected with 400
        bad_regex = await self.client.post(
            "/api/admin/auto-replies",
            json={"match_mode": "regex", "trigger": "(broken", "response": "x"},
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(bad_regex.status, 400)

        # DELETE rule
        del_res = await self.client.delete(
            f"/api/admin/auto-replies/{rule_id}",
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(del_res.status, 200)
        self.assertEqual((await del_res.json())["rules"], [])

        # POST /api/admin/say sends to channel & logs audit entry
        say_res = await self.client.post(
            "/api/admin/say",
            json={
                "channel_id": snowflake_ch,
                "message": "Thông báo từ admin qua web",
                "reply_to": "999888777",
                "allow_mentions": False,
            },
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(say_res.status, 200)
        say_data = await say_res.json()
        self.assertEqual(say_data["channel_id"], snowflake_ch)
        self.assertEqual(len(self.text_ch.sent_payloads), 1)
        sent_payload = self.text_ch.sent_payloads[0]
        self.assertEqual(sent_payload["content"], "Thông báo từ admin qua web")
        self.assertFalse(sent_payload["allowed_mentions"].everyone)
        self.assertEqual(sent_payload["reference"].message_id, 999888777)

        # Verify audit logs captured both web auto-reply & web say
        logs_res = await self.client.get("/api/admin/logs")
        self.assertEqual(logs_res.status, 200)
        actions = [item["action"] for item in (await logs_res.json())["items"]]
        self.assertIn("auto_reply_create_web", actions)
        self.assertIn("auto_reply_update_web", actions)
        self.assertIn("auto_reply_delete_web", actions)
        self.assertIn("admin_say_web", actions)


if __name__ == "__main__":
    unittest.main()
