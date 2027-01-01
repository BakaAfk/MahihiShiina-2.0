"""Offline checks for Discord listeners and their persisted data."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from cogs.Moderation.clear import Clear
from events.activity_tracker import extract_domains
from events.auto_reply import AutoReplyListener
from utils.auto_reply import matches_channel_scope, serialize_auto_reply_rule_web
from utils.modmail_db import ModmailDB


class ListenerDataTests(unittest.TestCase):
    def test_domain_aliases_and_limit_apply_before_deduplication(self):
        content = (
            "https://www.YouTube.com/video?id=1 https://youtu.be/a "
            "https://cdn.discordapp.com/files https://example.org/abc "
            "https://twitter.com/user https://sixth.example/"
        )
        self.assertEqual(
            extract_domains(content), ["youtube.com", "example.org", "x.com"]
        )

    def test_web_serialization_preserves_snowflakes_and_original_rule(self):
        snowflake = 1234567890123456789
        rule = {"channel_ids": [snowflake, 0], "user_ids": None, "name": "Chào"}
        self.assertEqual(
            serialize_auto_reply_rule_web(rule),
            {
                "channel_ids": [str(snowflake)],
                "user_ids": [],
                "role_ids": [],
                "name": "Chào",
            },
        )
        self.assertEqual(rule["channel_ids"], [snowflake, 0])
        self.assertNotIn("role_ids", rule)

    def test_thread_matches_direct_or_parent_channel(self):
        for parent, expected in ((None, False), (0, False), (7, True), (8, False)):
            result = matches_channel_scope(
                channel_id=3, parent_channel_id=parent, rule={"channel_ids": ["7"]}
            )
            self.assertIs(result, expected)

    def test_ticket_filter_order_and_closed_ticket_visibility(self):
        with tempfile.TemporaryDirectory() as directory:
            db = ModmailDB(Path(directory) / "tickets.db")
            first = db.create_ticket(0, 7, 10)
            second = db.create_ticket(1, 8, 11)
            self.assertEqual(db.list_open_tickets(), [second, first])
            self.assertEqual(db.list_open_tickets(0), [first])
            db.close_ticket(first["id"], "staff", "done")
            self.assertEqual(db.list_open_tickets(), [second])
            self.assertIsNone(db.get_ticket_by_thread(10))
            self.assertEqual(
                db.get_ticket_by_thread(10, open_only=False),
                db.get_ticket_by_id(first["id"]),
            )


class ClearCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_member_filter_counts_only_matching_messages_per_request(self):
        bot = Mock()
        cog = Clear(bot)
        member = Mock(mention="<@1>")
        other = Mock()
        messages = [
            Mock(author=user) for user in (other, member, other, member, member)
        ]
        inter = Mock(guild=None, edit_original_message=AsyncMock())
        inter.response.defer = AsyncMock()

        async def purge(*, limit, check):
            self.assertEqual(limit, 1000)
            return [message for message in messages if check(message)]

        inter.channel.purge = AsyncMock(side_effect=purge)
        with patch("cogs.Moderation.clear.success_embed"):
            for amount in (2, 1):
                await cog._run_clear(inter, amount, member)
                bot.dispatch.assert_called_with(
                    "clear_messages", inter, [messages[1], messages[3]][:amount]
                )

    async def test_unfiltered_clear_uses_requested_limit(self):
        inter = Mock(guild=None, edit_original_message=AsyncMock())
        inter.response.defer = AsyncMock()
        inter.channel.purge = AsyncMock(return_value=[])
        with patch("cogs.Moderation.clear.success_embed"):
            await Clear(Mock())._run_clear(inter, 3, None)
        inter.channel.purge.assert_awaited_once_with(limit=3)


class AutoReplyTests(unittest.IsolatedAsyncioTestCase):
    async def test_join_and_reaction_handlers_ignore_message_rules(self):
        bot = Mock(user=None)
        guild = bot.get_guild.return_value
        channel = guild.get_channel_or_thread.return_value
        channel.id, channel.parent_id, channel.send = 4, None, AsyncMock()
        guild.system_channel = channel
        member = Mock(bot=False, guild=guild, id=3, roles=[])
        listener = AutoReplyListener(bot)
        rules = [
            {"id": "message", "response": "wrong event"},
            {"id": "join", "action_type": "member_join", "response": "welcome"},
            {"id": "voice", "action_type": "voice_join", "response": "voice"},
            {
                "id": "reaction",
                "action_type": "reaction",
                "trigger": "ok",
                "response": "yes",
            },
        ]
        with (
            patch("events.auto_reply.config.is_feature_enabled", return_value=True),
            patch.object(
                listener, "_get_auto_reply_cfg", return_value={"rules": rules}
            ),
        ):
            await listener.on_member_join(member)
            await listener.on_voice_state_update(
                member, Mock(channel=None), Mock(channel=channel)
            )
            await listener.on_raw_reaction_add(
                Mock(guild_id=1, channel_id=4, member=member, emoji="ok")
            )
        self.assertEqual(
            [call.args[0] for call in channel.send.await_args_list],
            ["welcome", "voice", "yes"],
        )

    async def test_first_matching_rule_and_channel_cooldown(self):
        listener = AutoReplyListener(Mock())
        message = Mock(content="chào", reply=AsyncMock())
        message.author = Mock(id=3, bot=False, roles=[])
        message.channel = Mock(id=4, parent_id=5)
        rule = {"id": "one", "trigger": "chào", "response": "first"}
        rules = [
            None,
            dict(rule, enabled=False, response="disabled"),
            dict(rule, action_type="reaction", response="wrong event"),
            rule,
            dict(rule, id="two", response="second"),
        ]
        with (
            patch("events.auto_reply.config.is_feature_enabled", return_value=True),
            patch.object(
                listener, "_get_auto_reply_cfg", return_value={"rules": rules}
            ),
        ):
            await listener.on_message(message)
            await listener.on_message(message)
            message.channel.id = 6
            await listener.on_message(message)
        self.assertEqual(
            [call.args[0] for call in message.reply.await_args_list],
            ["first", "second", "first"],
        )

    def test_cooldown_expiry_and_explicit_zero(self):
        listener = AutoReplyListener(Mock())
        check = listener._check_and_mark_cooldown
        rule = {"id": "one"}
        self.assertTrue(check(rule, 1, 5, 10))
        self.assertFalse(check(rule, 1, 5, 14.99))
        self.assertTrue(check(dict(rule, cooldown_sec=0), 1, 5, 14.99))
        self.assertTrue(check(rule, 1, 5, 15))
