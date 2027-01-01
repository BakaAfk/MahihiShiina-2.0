"""Offline characterization tests for Discord cogs, listeners, Voice/TTS, and Modmail."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import disnake

from cogs.AFK.afks import AFK
from cogs.Moderation.ban import BanCommands
from cogs.Moderation.clear import Clear
from cogs.Moderation.kick import KickCommands
from cogs.Moderation.mute import MuteCommands
from cogs.Voicechat.tts import TTSs
from cogs.Voicechat.voicechat import VoicechatCommands
from events.message_filter import MessageFilter
from events.message_hex import MessageHex
from events.on_voice_state_update import VoiceBotOut
from utils.modmail_db import ModmailDB


class TTSAndVoiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_tts_worker_plays_sequentially_cleans_temp_files_and_cancels_cleanly(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            f1 = Path(directory) / "tts_1.mp3"
            f2 = Path(directory) / "tts_2.mp3"
            f3 = Path(directory) / "tts_3.mp3"
            for f in (f1, f2, f3):
                f.write_bytes(b"fake-mp3")

            bot = Mock()
            cog = TTSs(bot)

            vc = Mock(spec=disnake.VoiceClient)
            vc.is_connected.return_value = True
            channel = Mock(id=101, mention="<#101>")
            vc.channel = channel
            guild = Mock(id=999, voice_client=vc)

            second_started = asyncio.Event()
            second_after: list[object] = []

            def fake_play(_source, *, after=None):
                if len(second_after) == 0:
                    # First track completes immediately via after callback.
                    second_after.append(after)
                    assert callable(after)
                    after(None)
                else:
                    # Second track stalls until cancelled.
                    second_after.append(after)
                    second_started.set()

            vc.play.side_effect = fake_play

            queue = cog._get_queue(guild.id)
            await queue.put((channel, str(f1)))
            await queue.put((channel, str(f2)))
            await queue.put((channel, str(f3)))

            with (
                patch("cogs.Voicechat.tts.FFmpegPCMAudio", return_value=Mock()),
                patch(
                    "cogs.Voicechat.tts._resolve_ffmpeg_executable",
                    return_value="ffmpeg",
                ),
            ):
                cog._ensure_worker(guild)
                await asyncio.wait_for(second_started.wait(), timeout=2.0)
                # First file must already have been removed after finishing.
                self.assertFalse(f1.exists())

                cog.cog_unload()
                await asyncio.gather(*cog.workers.values(), return_exceptions=True)

            # Both in-flight (f2) and queued leftover (f3) temp files must be cleaned up.
            self.assertFalse(f2.exists())
            self.assertFalse(f3.exists())
            self.assertTrue(queue.empty())

    def test_generate_tts_file_removes_temp_file_on_error(self):
        cog = TTSs(Mock())
        created_paths: list[str] = []

        class FailingTTS:
            def __init__(self, *, text: str, lang: str):
                self.text = text
                self.lang = lang

            def save(self, path: str) -> None:
                created_paths.append(path)
                raise RuntimeError("tts failure")

        with (
            patch("cogs.Voicechat.tts.gTTS", FailingTTS),
            self.assertRaises(RuntimeError),
        ):
            cog._generate_tts_file("xin chào", "vi")

        self.assertEqual(len(created_paths), 1)
        self.assertFalse(Path(created_paths[0]).exists())

    async def test_voice_join_error_fallbacks_and_safe_disconnect(self):
        cog = VoicechatCommands()

        # Guild is None -> error response.
        inter_dm = Mock(guild=None)
        with patch(
            "cogs.Voicechat.voicechat.send_error", new_callable=AsyncMock
        ) as err_mock:
            await cog._run_voicejoin(inter_dm, None)
            err_mock.assert_awaited_once()

        # Author not in voice and no channel specified -> error response.
        inter_no_vc = Mock(guild=Mock(), author=Mock(voice=None))
        with patch(
            "cogs.Voicechat.voicechat.send_error", new_callable=AsyncMock
        ) as err_mock:
            await cog._run_voicejoin(inter_no_vc, None)
            err_mock.assert_awaited_once()

        # Already connected in the target channel -> info embed, no reconnect.
        vc = Mock(spec=disnake.VoiceClient)
        vc.is_connected.return_value = True
        vc.channel = Mock(id=55)
        target_ch = Mock(id=55, mention="<#55>", connect=AsyncMock())
        guild = Mock(voice_client=vc, me=None)
        inter_same = Mock(
            guild=guild,
            author=Mock(voice=None),
            edit_original_message=AsyncMock(),
        )
        inter_same.response.defer = AsyncMock()
        with patch("cogs.Voicechat.voicechat.info_embed", return_value=Mock()):
            await cog._run_voicejoin(inter_same, target_ch)
        target_ch.connect.assert_not_awaited()
        inter_same.edit_original_message.assert_awaited_once()

        # TimeoutError during connect triggers cleanup disconnect and error embed.
        vc2 = Mock(spec=disnake.VoiceClient)
        vc2.is_connected.return_value = False
        vc2.disconnect = AsyncMock()
        guild2 = Mock(
            voice_client=vc2,
            me=Mock(voice=Mock(channel=Mock())),
            change_voice_state=AsyncMock(),
        )
        slow_ch = Mock(
            id=77, mention="<#77>", connect=AsyncMock(side_effect=TimeoutError)
        )
        inter_timeout = Mock(
            guild=guild2,
            author=Mock(voice=None),
            edit_original_message=AsyncMock(),
        )
        inter_timeout.response.defer = AsyncMock()
        with (
            patch("cogs.Voicechat.voicechat.asyncio.sleep", new_callable=AsyncMock),
            patch("cogs.Voicechat.voicechat.make_embed", return_value=Mock()),
        ):
            await cog._run_voicejoin(inter_timeout, slow_ch)
        self.assertGreaterEqual(vc2.disconnect.await_count, 2)
        self.assertGreaterEqual(guild2.change_voice_state.await_count, 2)

    async def test_voice_bot_out_drains_tts_queue_and_disconnects_empty_channel(self):
        with tempfile.TemporaryDirectory() as directory:
            leftover = Path(directory) / "queued.mp3"
            leftover.write_bytes(b"audio")

            tts_cog = Mock()
            q: asyncio.Queue[tuple[object, str]] = asyncio.Queue()
            await q.put((Mock(), str(leftover)))
            tts_cog.queues = {42: q}

            bot = Mock()
            bot.get_cog.return_value = tts_cog

            vc = Mock(spec=disnake.VoiceClient)
            vc.is_playing.return_value = True
            vc.is_paused.return_value = False
            vc.disconnect = AsyncMock()

            empty_channel = Mock(spec=disnake.VoiceChannel)
            empty_channel.id = 88
            empty_channel.members = [Mock(bot=True)]
            vc.channel = empty_channel

            guild = Mock(id=42, voice_client=vc, me=None)
            guild.get_channel.return_value = empty_channel

            with patch("disnake.ext.tasks.Loop.start"):
                listener = VoiceBotOut(bot)
            await listener._check_and_leave(guild, delay=0.0)

            self.assertFalse(leftover.exists())
            self.assertTrue(q.empty())
            vc.stop.assert_called_once()
            vc.disconnect.assert_awaited_once_with(force=True)


class MessageFilterHexAndPermissionTests(unittest.IsolatedAsyncioTestCase):
    async def test_message_filter_respects_feature_flag_bots_and_persists_counts(self):
        with tempfile.TemporaryDirectory() as directory:
            counter_file = Path(directory) / "counter.txt"
            with (
                patch(
                    "events.message_filter.config.TRUONG_COUNTER_FILE",
                    str(counter_file),
                    create=True,
                ),
                patch(
                    "events.message_filter.config.TRUONG_WORDS",
                    ["badword"],
                    create=True,
                ),
                patch(
                    "events.message_filter.config.is_feature_enabled", return_value=True
                ),
            ):
                cog = MessageFilter(Mock())
                # Bot messages ignored
                await cog.on_message(
                    Mock(author=Mock(bot=True, id=1), content="badword")
                )
                self.assertEqual(cog.load_counter(), {})

                # Matching human message increments count
                await cog.on_message(
                    Mock(author=Mock(bot=False, id=55), content="Say BADWORD!")
                )
                await cog.on_message(
                    Mock(author=Mock(bot=False, id=55), content="clean text")
                )
                self.assertEqual(cog.load_counter(), {"55": 1})

            with patch(
                "events.message_filter.config.is_feature_enabled", return_value=False
            ):
                await cog.on_message(
                    Mock(author=Mock(bot=False, id=55), content="badword")
                )
                self.assertEqual(cog.load_counter(), {"55": 1})

    async def test_message_hex_decodes_valid_hex_and_ignores_invalid(self):
        hex_ch = Mock(spec=disnake.TextChannel)
        hex_ch.send = AsyncMock()
        bot = Mock()
        bot.get_channel.return_value = hex_ch
        cog = MessageHex(bot)

        with (
            patch("events.message_hex.config.is_feature_enabled", return_value=True),
            patch("events.message_hex.config.HEX_CHANNEL_ID", 777, create=True),
        ):
            msg_ok = Mock(
                author=Mock(bot=False), channel=Mock(id=777), content="68656c6c6f"
            )
            await cog.on_message(msg_ok)
            hex_ch.send.assert_awaited_once_with("hello")

            msg_bad = Mock(
                author=Mock(bot=False), channel=Mock(id=777), content="not-hex"
            )
            await cog.on_message(msg_bad)
            self.assertEqual(hex_ch.send.await_count, 1)

    async def test_permission_and_guild_guards_reject_unauthorized_or_dm_calls(self):
        # AFK remove other user without Manage Messages / Administrator
        with patch("cogs.AFK.afks.load_json_file", return_value={}):
            afk_cog = AFK(Mock())
            inter = Mock(
                author=Mock(
                    id=1,
                    guild_permissions=Mock(manage_messages=False, administrator=False),
                )
            )
            target = Mock(id=2)
            with patch("cogs.AFK.afks.send_error", new_callable=AsyncMock) as err_mock:
                await afk_cog._run_removeafk(inter, target)
                err_mock.assert_awaited_once()

        # Clear on channel without purge() returns error without raising
        clear_cog = Clear(Mock())
        inter_no_purge = Mock(channel=object(), response=Mock(defer=AsyncMock()))
        with patch(
            "cogs.Moderation.clear.send_error", new_callable=AsyncMock
        ) as err_mock:
            await clear_cog._run_clear(inter_no_purge, 5, None)
            err_mock.assert_awaited_once()
            inter_no_purge.response.defer.assert_not_awaited()

        # Ban / Kick / Mute reject DM context (guild=None)
        for cog_cls, fn_name, args in (
            (BanCommands, "_run_banlist", ()),
            (KickCommands, "kick", (Mock(),)),
            (MuteCommands, "unmute", (Mock(),)),
        ):
            with patch("disnake.ext.tasks.Loop.start"):
                cog = cog_cls(Mock())
            inter_dm = Mock(guild=None)
            mod_name = cog_cls.__module__
            with patch(f"{mod_name}.send_error", new_callable=AsyncMock) as err_mock:
                method = getattr(cog, fn_name)
                if hasattr(method, "callback"):
                    await method.callback(cog, inter_dm, *args)
                else:
                    await method(inter_dm, *args)
                err_mock.assert_awaited_once()


class ModmailLifecycleTests(unittest.TestCase):
    def test_ticket_messages_anonymous_snippets_blocks_and_transcript(self):
        with tempfile.TemporaryDirectory() as directory:
            db = ModmailDB(Path(directory) / "modmail.db")
            ticket = db.create_ticket(100, 200, 300)
            tid = int(ticket["id"])
            self.assertEqual(ticket["status"], "open")
            self.assertEqual(ticket["anonymous"], 0)

            self.assertTrue(db.toggle_anonymous(tid))
            self.assertFalse(db.toggle_anonymous(tid))

            db.log_message(tid, "user", 200, "Alice", "Cần hỗ trợ")
            db.log_message(tid, "staff", 999, "Mod", "Ghi chú nội bộ", is_note=True)
            db.log_message(
                tid,
                "staff",
                999,
                "Mod",
                "Đã tiếp nhận",
                attachments=["https://a.test/1.png"],
            )

            transcript = db.build_transcript(tid)
            self.assertIn("Cần hỗ trợ", transcript)
            self.assertIn("[NOTE]", transcript)
            self.assertIn("Ghi chú nội bộ", transcript)
            self.assertIn("https://a.test/1.png", transcript)

            # Snippets CRUD
            db.save_snippet("Hi", "Xin chào bạn!", "Mod")
            snip = db.get_snippet("hi")
            self.assertIsNotNone(snip)
            assert snip is not None
            self.assertEqual(snip["content"], "Xin chào bạn!")
            self.assertEqual(len(db.list_snippets()), 1)
            self.assertTrue(db.delete_snippet("HI"))
            self.assertIsNone(db.get_snippet("hi"))

            # Block / unblock user
            self.assertIsNone(db.is_blocked(200))
            db.block_user(200, "spam", "Mod")
            blk = db.is_blocked(200)
            self.assertIsNotNone(blk)
            assert blk is not None
            self.assertEqual(blk["reason"], "spam")
            self.assertTrue(db.unblock_user(200))
            self.assertIsNone(db.is_blocked(200))

            # Close ticket and verify open vs closed lookup
            db.close_ticket(tid, "Mod", "Đã xong")
            closed = db.get_ticket_by_id(tid)
            self.assertIsNotNone(closed)
            assert closed is not None
            self.assertEqual(closed["status"], "closed")
            self.assertEqual(closed["close_reason"], "Đã xong")
            self.assertEqual(db.list_open_tickets(100), [])
