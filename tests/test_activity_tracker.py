"""Offline unit tests for ActivityTracker telemetry helpers and privacy invariants."""

from __future__ import annotations

import contextlib
import sqlite3
import tempfile
import unittest
from collections import OrderedDict
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock, patch

import disnake

from events.activity_tracker import (
    ActivityTracker,
    classify_message_content,
    extract_interactions,
    extract_message_emojis,
)
from utils.activity_db import ActivityDB


class ActivityTrackerHelpersTests(unittest.TestCase):
    def test_extract_message_emojis_deduplicates_and_caps_total(self):
        text = "<:pepe:111111111111111111> <a:dance:222222222222222222> <:pepe:111111111111111111> 🔥 🔥"
        emojis = {e["key"]: e for e in extract_message_emojis(text)}
        self.assertEqual(emojis["custom:111111111111111111"]["count"], 2)
        self.assertFalse(emojis["custom:111111111111111111"]["is_animated"])
        self.assertTrue(emojis["custom:222222222222222222"]["is_animated"])
        self.assertEqual(emojis["unicode:🔥"]["count"], 2)

        # Cap per message prevents abuse
        spam = " ".join(f"<:e{i}:{100000000000000000 + i}>" for i in range(50))
        capped = extract_message_emojis(spam)
        self.assertLessEqual(sum(e["count"] for e in capped), 25)

    def test_classify_message_content_counts_media_links_and_text_only(self):
        text_msg = Mock(
            flags=Mock(voice=False),
            attachments=[],
            stickers=[],
            content="xin chào mọi người",
            reference=None,
            mentions=[],
            reactions=[Mock(count=3)],
        )
        c_text = classify_message_content(text_msg)
        self.assertEqual(c_text["text_only"], 1)
        self.assertEqual(c_text["word_count"], 4)
        self.assertEqual(c_text["reactions_received"], 3)

        media_msg = Mock(
            flags=Mock(voice=False),
            attachments=[
                Mock(content_type="image/png", filename="a.png"),
                Mock(content_type="video/mp4", filename="b.mp4"),
                Mock(content_type="application/pdf", filename="c.pdf"),
            ],
            stickers=[Mock()],
            content="check https://example.com/secret/path",
            reference=Mock(),
            mentions=[Mock(), Mock()],
            reactions=[],
        )
        c_media = classify_message_content(media_msg)
        self.assertEqual(c_media["text_only"], 0)
        self.assertEqual(c_media["images"], 1)
        self.assertEqual(c_media["videos"], 1)
        self.assertEqual(c_media["files"], 1)
        self.assertEqual(c_media["stickers"], 1)
        self.assertEqual(c_media["links"], 1)
        self.assertEqual(c_media["replies"], 1)
        self.assertEqual(c_media["mentions"], 2)

    def test_extract_interactions_excludes_self_and_bots(self):
        author = Mock(id=10, bot=False)
        resolved_msg = Mock(spec=disnake.Message)
        resolved_msg.author = Mock(id=20, bot=False)
        msg = Mock(
            author=author,
            reference=Mock(resolved=resolved_msg, message_id=999),
            mentions=[
                Mock(id=10, bot=False),  # self -> ignored
                Mock(id=30, bot=True),  # bot -> ignored
                Mock(id=20, bot=False),  # overlaps reply target
                Mock(id=40, bot=False),
            ],
        )
        pairs = {uid: (rep, men) for uid, rep, men in extract_interactions(msg)}
        self.assertEqual(pairs, {20: (1, 1), 40: (0, 1)})

        # Unresolved reply falls back to recent_authors cache
        recent: OrderedDict[int, int] = OrderedDict([(777, 50)])
        msg_cached = Mock(
            author=author,
            reference=Mock(resolved=None, message_id=777),
            mentions=[],
        )
        self.assertEqual(extract_interactions(msg_cached, recent), [(50, 1, 0)])


class ActivityTrackerLiveEventTests(unittest.IsolatedAsyncioTestCase):
    async def test_live_message_and_voice_session_flush_preserve_privacy(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "activity.db"
            db = ActivityDB(db_path)

            with (
                patch("events.activity_tracker.get_activity_db", return_value=db),
                patch("disnake.ext.tasks.Loop.start"),
            ):
                tracker = ActivityTracker(Mock())

            secret_body = (
                "SUPER_SECRET_PRIVATE_TEXT_12345 https://youtu.be/secretVideoId"
            )
            text_ch = Mock(id=200)
            text_ch.name = "general"
            now_sf = disnake.utils.time_snowflake(datetime.now(UTC))
            old_msg = Mock(
                id=now_sf - (10_000 << 22),
                author=Mock(id=42, bot=False),
                guild=Mock(id=100),
                channel=text_ch,
                content="old message before live boundary",
                flags=Mock(voice=False),
                attachments=[],
                stickers=[],
                reference=None,
                mentions=[],
                reactions=[],
                created_at=datetime(2026, 5, 3, 11, 0, tzinfo=UTC),
            )
            await tracker.on_message(old_msg)

            msg = Mock(
                id=now_sf + (10_000 << 22),
                author=Mock(id=42, bot=False),
                guild=Mock(id=100),
                channel=text_ch,
                content=secret_body,
                flags=Mock(voice=False),
                attachments=[],
                stickers=[],
                reference=None,
                mentions=[],
                reactions=[],
                created_at=datetime(2026, 5, 3, 12, 0, tzinfo=UTC),
            )
            await tracker.on_message(msg)

            # Voice join -> leave eligible channel (AFK channel skipped)
            afk_ch = Mock(id=999)
            afk_ch.name = "AFK"
            voice_ch = Mock(id=300)
            voice_ch.name = "General Voice"
            guild = Mock(id=100, afk_channel=afk_ch)
            member = Mock(id=42, bot=False, guild=guild)
            clock = [1000.0]
            with patch(
                "events.activity_tracker.time.time", side_effect=lambda: clock[0]
            ):
                await tracker.on_voice_state_update(
                    member,
                    Mock(channel=None, self_stream=False),
                    Mock(channel=afk_ch, self_stream=False),
                )
                self.assertEqual(tracker.voice_sessions, {})

                await tracker.on_voice_state_update(
                    member,
                    Mock(channel=None, self_stream=False),
                    Mock(channel=voice_ch, self_stream=True),
                )
                self.assertIn((100, 42), tracker.voice_sessions)
                clock[0] = 1125.0
                await tracker.on_voice_state_update(
                    member,
                    Mock(channel=voice_ch, self_stream=True),
                    Mock(channel=None, self_stream=False),
                )

            stat = db.get_member_stat(100, 42)
            self.assertIsNotNone(stat)
            assert stat is not None
            self.assertEqual(stat["message_count"], 1)
            self.assertEqual(stat["voice_seconds"], 125)

            # Privacy guarantee: raw message text and URL path must NEVER appear in SQLite
            raw_db = db_path.read_bytes()
            self.assertNotIn(b"SUPER_SECRET_PRIVATE_TEXT_12345", raw_db)
            self.assertNotIn(b"secretVideoId", raw_db)
            # Only normalized hostname is stored
            with contextlib.closing(sqlite3.connect(db_path)) as conn:
                domains = [
                    r[0]
                    for r in conn.execute(
                        "SELECT domain FROM guild_domain_stats"
                    ).fetchall()
                ]
            self.assertIn("youtube.com", domains)
