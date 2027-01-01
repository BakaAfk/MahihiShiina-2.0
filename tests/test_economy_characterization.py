"""Offline characterization tests for Economy activity rewards and parsing helpers."""

from __future__ import annotations

import tempfile
import threading
import unittest
import warnings
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import disnake

from cogs.Economy.economy import _parse_amount, parse_due_duration_seconds
from events.economy_activity import EconomyActivityEngine
from utils.audit_logger import emit_log
from utils.economy_db import (
    EconomyDB,
    EconomyError,
    InsufficientFundsError,
    ShopError,
    compute_effective_bank_cap,
    compute_effective_cooldown,
)
from utils.log_db import LogDB
from utils.ui import (
    error_embed,
    info_embed,
    make_embed,
    send_error,
    success_embed,
    warning_embed,
)


class EconomyHelperTests(unittest.TestCase):
    def test_parse_amount_keywords_formatting_and_validation(self):
        self.assertEqual(_parse_amount("all", 1250), 1250)
        self.assertEqual(_parse_amount("HẾT", 1250), 1250)
        self.assertEqual(_parse_amount("half", 1251), 625)
        self.assertEqual(_parse_amount("nửa", 100), 50)
        self.assertEqual(_parse_amount("1,500", 5000), 1500)
        self.assertEqual(_parse_amount("2.000", 5000), 2000)

        for bad in ("0", "-10", "abc", ""):
            with self.subTest(bad=bad), self.assertRaises(EconomyError):
                _parse_amount(bad, 1000)

    def test_parse_due_duration_seconds_units_and_bounds(self):
        self.assertEqual(parse_due_duration_seconds("120"), 7200)
        self.assertEqual(parse_due_duration_seconds("30m"), 1800)
        self.assertEqual(parse_due_duration_seconds("2h"), 7200)
        self.assertEqual(parse_due_duration_seconds("1d"), 86400)
        self.assertEqual(parse_due_duration_seconds("1h30m"), 5400)
        self.assertEqual(parse_due_duration_seconds("2g15p"), 8100)
        self.assertEqual(parse_due_duration_seconds("2 giờ 15 phút"), 8100)
        self.assertEqual(parse_due_duration_seconds("1 ngày"), 86400)
        self.assertEqual(parse_due_duration_seconds("30 phút"), 1800)
        self.assertEqual(parse_due_duration_seconds("2 gio 10 phut"), 7800)

        for bad in ("", "0s", "59s", "8d", "2x", "abc"):
            with self.subTest(bad=bad), self.assertRaises(EconomyError):
                parse_due_duration_seconds(bad)

    def test_bank_cap_and_cooldown_math_boundaries(self):
        self.assertEqual(
            compute_effective_bank_cap(10_000, max_bank_balance=5000, max_bank_pct=0),
            5000,
        )
        self.assertEqual(
            compute_effective_bank_cap(
                100, max_bank_balance=0, max_bank_pct=20, safe_floor=500
            ),
            500,
        )
        self.assertEqual(
            compute_effective_bank_cap(
                10_000, max_bank_balance=5000, max_bank_pct=30, safe_floor=500
            ),
            3000,
        )
        self.assertEqual(
            compute_effective_bank_cap(0, max_bank_balance=0, max_bank_pct=0), 0
        )

        # Flat Story reduction applies before Khí Vận %, clamped at min_sec
        self.assertEqual(
            compute_effective_cooldown(1800, 20, flat_reduce_sec=300, min_sec=60),
            1200,
        )
        self.assertEqual(
            compute_effective_cooldown(300, 95, flat_reduce_sec=0, min_sec=60), 60
        )
        self.assertEqual(
            compute_effective_cooldown(1800, 0, flat_reduce_sec=1790, min_sec=120), 120
        )


class EconomyActivityEngineTests(unittest.IsolatedAsyncioTestCase):
    async def test_chat_and_reaction_rewards_respect_cooldown_ignores_and_thread_parent(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            db = EconomyDB(Path(directory) / "eco.db")
            bot = Mock()
            bot.get_cog.return_value = None

            with (
                patch("events.economy_activity.get_economy_db", return_value=db),
                patch("disnake.ext.tasks.Loop.start"),
            ):
                cog = EconomyActivityEngine(bot)

            eco_cfg = {
                "msg_reward_min": 10,
                "msg_reward_max": 10,
                "msg_min_chars": 5,
                "msg_cooldown_sec": 60,
                "reaction_reward": 3,
                "reaction_cooldown_sec": 30,
                "ignored_channel_ids": [999],
                "ignored_role_ids": [888],
            }

            clock = [100.0]
            with (
                patch(
                    "events.economy_activity.config.is_feature_enabled",
                    side_effect=lambda name, default=True: name == "economy",
                ),
                patch(
                    "events.economy_activity.config.get_setting",
                    return_value=eco_cfg,
                ),
                patch(
                    "events.economy_activity.time.time", side_effect=lambda: clock[0]
                ),
            ):
                # Short message with no attachments is skipped
                short_msg = Mock(
                    author=Mock(bot=False, id=10),
                    guild=Mock(id=1),
                    channel=Mock(id=50),
                    content="hi",
                    attachments=[],
                )
                await cog.on_message(short_msg)
                self.assertEqual(db.get_wallet(1, 10)["balance"], 0)

                # Thread whose parent_id is ignored is skipped
                thread_ch = Mock(spec=disnake.Thread)
                thread_ch.parent_id = 999
                thread_ch.id = 51
                ignored_thread_msg = Mock(
                    author=Mock(bot=False, id=10),
                    guild=Mock(id=1),
                    channel=thread_ch,
                    content="hello world",
                    attachments=[],
                )
                await cog.on_message(ignored_thread_msg)
                self.assertEqual(db.get_wallet(1, 10)["balance"], 0)

                # Valid message at t=100 awards 10 coins; t=130 (<60s) skipped; t=160 awards +10
                valid_msg = Mock(
                    author=Mock(bot=False, id=10),
                    guild=Mock(id=1),
                    channel=Mock(id=50),
                    content="hello world",
                    attachments=[],
                )
                await cog.on_message(valid_msg)
                self.assertEqual(db.get_wallet(1, 10)["balance"], 10)
                clock[0] = 130.0
                await cog.on_message(valid_msg)
                self.assertEqual(db.get_wallet(1, 10)["balance"], 10)
                clock[0] = 160.0
                await cog.on_message(valid_msg)
                self.assertEqual(db.get_wallet(1, 10)["balance"], 20)

            # Reaction reward: DM (guild_id=None) skipped; valid guild awards 3; cooldown blocks repeat
            clock[0] = 200.0
            with (
                patch(
                    "events.economy_activity.config.is_feature_enabled",
                    side_effect=lambda name, default=True: name == "economy",
                ),
                patch(
                    "events.economy_activity.config.get_setting",
                    return_value=eco_cfg,
                ),
                patch(
                    "events.economy_activity.time.time", side_effect=lambda: clock[0]
                ),
            ):
                await cog.on_raw_reaction_add(
                    Mock(guild_id=None, channel_id=50, user_id=10, member=None)
                )
                self.assertEqual(db.get_wallet(1, 10)["balance"], 20)

                react_ok = Mock(
                    guild_id=1,
                    channel_id=50,
                    user_id=10,
                    member=Mock(bot=False, roles=[]),
                )
                await cog.on_raw_reaction_add(react_ok)
                self.assertEqual(db.get_wallet(1, 10)["balance"], 23)
                clock[0] = 210.0
                await cog.on_raw_reaction_add(react_ok)
                self.assertEqual(db.get_wallet(1, 10)["balance"], 23)
                clock[0] = 230.0
                await cog.on_raw_reaction_add(react_ok)
                self.assertEqual(db.get_wallet(1, 10)["balance"], 26)

            # Activity boost doubles base reward
            db.set_timed_buff(1, 10, "activity_boost", 3600)
            boosted, _ = cog._compute_activity_reward(1, 10, 10, cult_on=False)
            self.assertEqual(boosted, 20)

    def test_parse_id_set_handles_empty_and_mixed_inputs(self):
        self.assertEqual(EconomyActivityEngine._parse_id_set(None), set())
        self.assertEqual(EconomyActivityEngine._parse_id_set(["1", 2, 0, None]), {1, 2})


class EconomyConcurrencyAndSharedUITests(unittest.IsolatedAsyncioTestCase):
    def test_concurrent_buy_shop_item_never_oversells_stock_or_overdraws_wallet(self):
        with tempfile.TemporaryDirectory() as directory:
            db = EconomyDB(Path(directory) / "eco_shop_race.db")
            item = db.create_shop_item(
                1,
                name="Limited Relic",
                price=500,
                item_type="item",
                stock=3,
                max_per_user=1,
            )
            item_id = int(item["id"])
            for uid in range(1, 11):
                db.credit(1, uid, 1000, tx_type="seed")

            barrier = threading.Barrier(10)

            def _attempt(uid: int) -> bool:
                barrier.wait()
                try:
                    db.buy_shop_item(1, uid, item_id, quantity=1)
                    return True
                except (ShopError, InsufficientFundsError):
                    return False

            with ThreadPoolExecutor(max_workers=10) as pool:
                outcomes = list(pool.map(_attempt, range(1, 11)))

            self.assertEqual(sum(outcomes), 3)
            remaining = next(
                it for it in db.list_shop_items(1) if int(it["id"]) == item_id
            )
            self.assertEqual(remaining["stock"], 0)
            total_balance = sum(
                db.get_wallet(1, uid)["balance"] for uid in range(1, 11)
            )
            self.assertEqual(total_balance, 10 * 1000 - 3 * 500)

    def test_concurrent_create_p2p_cccd_loan_prevents_lender_double_spend_and_duplicate_loan(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            db = EconomyDB(Path(directory) / "eco_loan_race.db")
            lender_id = 99
            db.credit(1, lender_id, 1000, tx_type="seed")

            # 8 debtors race against a lender who can only fund 1 loan of 800
            barrier = threading.Barrier(8)

            def _borrow(debtor_id: int) -> bool:
                barrier.wait()
                try:
                    db.create_p2p_cccd_loan(
                        1,
                        debtor_id,
                        lender_id,
                        amount=800,
                        interest_pct=20,
                        due_seconds=3600,
                        min_payout=10,
                    )
                    return True
                except (InsufficientFundsError, EconomyError):
                    return False

            with ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(_borrow, range(1, 9)))

            self.assertEqual(sum(results), 1)
            self.assertEqual(db.get_wallet(1, lender_id)["balance"], 200)
            funded_debtors = [
                uid for uid in range(1, 9) if db.get_wallet(1, uid)["balance"] == 800
            ]
            self.assertEqual(len(funded_debtors), 1)

    async def test_shared_ui_and_audit_logger_emit_no_deprecation_warnings(self):
        with tempfile.TemporaryDirectory() as directory:
            log_db = LogDB(Path(directory) / "logs.db")
            inter = Mock()
            inter.response.is_done.return_value = False
            inter.response.send_message = AsyncMock()

            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always", DeprecationWarning)
                e1 = make_embed(title="Test", use_now=False)
                e2 = make_embed(title="Now", use_now=True)
                _ = success_embed("OK", "desc")
                _ = warning_embed("Warn", "desc", use_now=False)
                _ = info_embed("Info", "desc")
                _ = error_embed("Err", "desc", use_now=False)
                await send_error(inter, "msg")
                log_id = await emit_log(
                    None,
                    guild_id=1,
                    category="economy",
                    action="unit_test",
                    title="Audit check",
                    summary="No deprecation warnings",
                    send_to_discord=False,
                    db=log_db,
                )

            self.assertIsNone(e1.timestamp)
            self.assertIsNotNone(e2.timestamp)
            self.assertIsNotNone(log_id)
            inter.response.send_message.assert_awaited_once()
            self.assertEqual(
                [w for w in caught if issubclass(w.category, DeprecationWarning)],
                [],
            )
