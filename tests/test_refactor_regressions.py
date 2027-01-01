"""Regression tests verifying behavior preservation across refactored helpers, cogs, and events."""

from __future__ import annotations

import asyncio
import tempfile
import time
import types
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import AsyncMock, patch

import disnake

import config
from cogs.Economy.cultivation import (
    CaiMenhSlotSelectView,
    CultivationCommands,
    InnateInitView,
    TayTuyChooseView,
    _format_destiny_modifiers,
)
from cogs.Economy.economy import EconomyCommands
from cogs.Economy.pathway import PathwayCommands
from cogs.Economy.shop import ShopCommands
from cogs.Moderation.modmail import ModmailCommands
from cogs.Utils.help import _collect_categories
from events.economy_activity import EconomyActivityEngine
from events.karuta_filter import KarutaFilter
from events.message_filter import MessageFilter
from events.on_user_update import MemberUpdate
from utils.data_files import (
    load_json_file,
    load_truong_counts,
    save_json_file,
    save_truong_counts,
)
from utils.destiny_data import compute_modifiers
from utils.economy_db import EconomyDB, EconomyError
from utils.pathway_data import (
    DIGESTION_TRIGGER_CHANCE,
    MATERIAL_DROP_CHANCE,
    MATERIAL_PITY_WORKS,
)
from utils.ui import disable_all_buttons, resolve_user_display_name


def _make_member(
    user_id: int, display_name: str, *, guild=None, roles=None
) -> types.SimpleNamespace:
    return types.SimpleNamespace(
        id=user_id,
        bot=False,
        display_name=display_name,
        mention=f"<@{user_id}>",
        display_avatar=types.SimpleNamespace(url=f"https://example.com/{user_id}.png"),
        guild=guild,
        roles=list(roles or []),
    )


class TestDataFilesAndUiHelpers(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmpdir.name)

    def tearDown(self):
        self._tmpdir.cleanup()

    def test_json_and_truong_counter_helpers_preserve_edge_cases(self):
        missing_json = self.tmp / "missing.json"
        self.assertEqual(load_json_file(missing_json, []), [])
        self.assertEqual(load_json_file(missing_json, {}), {})

        # Save & reload UTF-8 Vietnamese payload
        json_path = self.tmp / "nested" / "records.json"
        payload = [{"category": "fastest_grab", "note": "Kỷ lục tiếng Việt"}]
        save_json_file(json_path, payload)
        self.assertEqual(load_json_file(json_path, []), payload)
        # Mismatched expected root type falls back safely to default
        self.assertEqual(load_json_file(json_path, {}), {})

        # Corrupt JSON falls back safely to default
        corrupt_path = self.tmp / "corrupt.json"
        corrupt_path.write_text("{not-valid-json", encoding="utf-8")
        self.assertEqual(load_json_file(corrupt_path, {"ok": True}), {"ok": True})

        # Truong counter ignores malformed lines and round-trips valid counts
        counter_path = self.tmp / "counts" / "chuitruong.txt"
        counter_path.parent.mkdir(parents=True, exist_ok=True)
        counter_path.write_text(
            "111 5\nbad_line\n222 not_an_int\n333 12\n", encoding="utf-8"
        )
        loaded = load_truong_counts(counter_path)
        self.assertEqual(loaded, {"111": 5, "333": 12})

        loaded["111"] += 1
        save_truong_counts(counter_path, loaded)
        self.assertEqual(load_truong_counts(counter_path), {"111": 6, "333": 12})

    def test_message_filter_increments_temp_counter_only(self):
        counter_file = self.tmp / "chuitruong.txt"
        with patch("config.TRUONG_COUNTER_FILE", str(counter_file)):
            cog = MessageFilter(bot=types.SimpleNamespace())

        msg = types.SimpleNamespace(
            author=types.SimpleNamespace(id=555, bot=False),
            content="Em rất yêu trường mình!",
        )

        async def _run():
            with (
                patch("config.is_feature_enabled", return_value=True),
                patch("config.TRUONG_WORDS", ["yêu trường"]),
            ):
                await cog.on_message(msg)
                await cog.on_message(msg)

        asyncio.run(_run())
        self.assertEqual(load_truong_counts(counter_file), {"555": 2})

    def test_disable_all_buttons_and_resolve_user_display_name(self):
        b1 = types.SimpleNamespace(disabled=False)
        b2 = types.SimpleNamespace(disabled=False)
        dummy_view = types.SimpleNamespace(children=[b1, b2])
        disable_all_buttons(dummy_view)
        self.assertTrue(b1.disabled)
        self.assertTrue(b2.disabled)

        cached_member = _make_member(10, "CachedGuildMember")
        fetched_user = _make_member(20, "FetchedApiUser")
        guild = types.SimpleNamespace(
            get_member=lambda uid: cached_member if uid == 10 else None
        )

        async def _fake_fetch_user(uid: int):
            if uid == 20:
                return fetched_user
            raise disnake.NotFound.__new__(disnake.NotFound)

        bot = types.SimpleNamespace(
            get_user=lambda _uid: None,
            fetch_user=AsyncMock(side_effect=_fake_fetch_user),
        )

        async def _run():
            self.assertEqual(
                await resolve_user_display_name(bot, guild, "10", fallback="FB"),
                "CachedGuildMember",
            )
            self.assertEqual(
                await resolve_user_display_name(bot, guild, "20", fallback="FB"),
                "FetchedApiUser",
            )
            self.assertEqual(
                await resolve_user_display_name(bot, guild, "99", fallback="<@99>"),
                "<@99>",
            )
            self.assertEqual(
                await resolve_user_display_name(
                    bot, guild, "not_int", fallback="Invalid"
                ),
                "Invalid",
            )

        asyncio.run(_run())


class TestKhivanAndKvPreservation(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db = EconomyDB(Path(self._tmpdir.name) / "economy.db")
        self.gid = 8888

    def tearDown(self):
        self._tmpdir.cleanup()

    def test_khivan_and_kv_aggregate_active_layers_of_viewed_member(self):
        viewer_id = 101
        target_id = 202

        # Viewer has Tụ Bảo Bồn (+50% bank cap) — must NOT leak when viewing target_member
        self.db.save_innate_destinies(
            self.gid,
            viewer_id,
            [(0, "tu_bao_bon", "red", False)],
            decrement_free=False,
            pity_action="none",
        )

        # Target member:
        # 1) Tiên Thiên: co_than_chi_khi (+20% activity, +15% work_cd), phuc_loc_song_toan (+20% daily, +15% work),
        #    thien_co_than_toan (+5% pve_cashback, cap 1500, +10% shop_discount)
        self.db.save_innate_destinies(
            self.gid,
            target_id,
            [
                (0, "co_than_chi_khi", "red", False),
                (1, "phuc_loc_song_toan", "orange", False),
                (2, "thien_co_than_toan", "orange", False),
            ],
            decrement_free=False,
            pity_action="none",
        )
        # 2) Nghịch Thiên: advance to Luyện Khí (3,000 EXP, 1,000 fee) with than_hanh_bach_bien (+18% work_cd, +15% rob_cd)
        self.db.add_cultivation_exp(self.gid, target_id, 3000)
        self.db.credit(self.gid, target_id, 2000)
        self.db.perform_breakthrough(self.gid, target_id, "than_hanh_bach_bien")

        # 3) Hậu Thiên / Kỳ Ngộ:
        #    - Active: tai_than_chieu_co (+30% activity -> capped at +45%, +30% work -> total +45%)
        #    - Expired: dao_tam_bat_on (-15% work, +30% exp) -> forced expired in temp DB so it must be ignored
        self.db.add_acquired_destiny(self.gid, target_id, "tai_than_chieu_co")
        self.db.add_acquired_destiny(self.gid, target_id, "dao_tam_bat_on")
        past_ts = int(time.time()) - 120
        with self.db._lock, self.db._connect(write=True) as conn:
            conn.execute(
                "UPDATE user_destinies SET expires_at = ? WHERE guild_id = ? AND user_id = ? AND destiny_code = ?",
                (past_ts, str(self.gid), str(target_id), "dao_tam_bat_on"),
            )
        self.db._invalidate_mod_cache(str(self.gid), str(target_id))

        guild = types.SimpleNamespace(id=self.gid, name="TestCultivationGuild")
        viewer = _make_member(viewer_id, "ViewerDaoHuu", guild=guild)
        target = _make_member(target_id, "TargetTienTu", guild=guild)
        channel = types.SimpleNamespace(id=9001, parent_id=None)

        with patch("cogs.Economy.cultivation.get_economy_db", return_value=self.db):
            cog = CultivationCommands(bot=types.SimpleNamespace())

        def _make_inter():
            sent: list[dict] = []
            inter = types.SimpleNamespace(
                guild=guild,
                channel=channel,
                author=viewer,
                response=types.SimpleNamespace(
                    is_done=lambda: False,
                    send_message=AsyncMock(side_effect=lambda **kw: sent.append(kw)),
                ),
            )
            return inter, sent

        async def _run():
            with (
                patch("config.is_feature_enabled", return_value=True),
                patch("config.check_economy_channel_access", return_value=None),
            ):
                inter_khivan, sent_khivan = _make_inter()
                await cog.khivan.callback(cog, inter_khivan, member=target)

                inter_kv, sent_kv = _make_inter()
                await cog.kv.callback(cog, inter_kv, member=target)

            self.assertEqual(len(sent_khivan), 1)
            self.assertEqual(len(sent_kv), 1)
            emb_khivan = sent_khivan[0]["embed"]
            emb_kv = sent_kv[0]["embed"]

            # Exact target member and field order preserved across /khivan and /kv
            self.assertEqual(emb_khivan.title, "Khí Vận & Tu Luyện — TargetTienTu")
            self.assertEqual(emb_kv.title, "Khí Vận & Tu Luyện — TargetTienTu")
            expected_field_names = [
                "1. Tiên Thiên Khí Vận (3 Slot)",
                "2. Nghịch Thiên Cải Mệnh (1/1)",
                "3. Hậu Thiên Khí Vận / Kỳ Ngộ (1/2)",
                "4. Tổng chỉ số Khí Vận / Nghịch Thiên / Kỳ Ngộ",
            ]
            self.assertEqual([f.name for f in emb_khivan.fields], expected_field_names)
            self.assertEqual(
                [(f.name, f.value) for f in emb_kv.fields],
                [(f.name, f.value) for f in emb_khivan.fields],
            )

            # Field 3 lists active Kỳ Ngộ and excludes expired Kỳ Ngộ
            self.assertIn("Tài Thần Chiếu Cố", emb_khivan.fields[2].value)
            self.assertNotIn("Đạo Tâm Bất Ổn", emb_khivan.fields[2].value)

            # Field 4 reflects combined Tiên Thiên (+10% from great_fortune Story for 3 orange innates)
            # + Nghịch Thiên + active Kỳ Ngộ (with Hard Caps), excluding expired Kỳ Ngộ and viewer's own modifiers
            totals_txt = emb_khivan.fields[3].value
            self.assertIn("+45% coin Chat/Voice/Reaction", totals_txt)
            self.assertIn("+45% thưởng /work", totals_txt)
            self.assertIn("+22% thưởng /daily", totals_txt)
            self.assertIn("+34% giảm hồi chiêu /work", totals_txt)
            self.assertIn("+15% giảm hồi chiêu /rob", totals_txt)
            self.assertIn("+11% giảm giá Shop", totals_txt)
            self.assertNotIn("trần Ngân hàng", totals_txt)
            self.assertNotIn("% Tu Vi nhận được", totals_txt)

        asyncio.run(_run())


class TestKarutaEventsAndModmailHelpers(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmpdir.name)

    def tearDown(self):
        self._tmpdir.cleanup()

    def test_karuta_record_upsert_min_max_and_persistence(self):
        srv_file = self.tmp / "server_record.json"
        usr_file = self.tmp / "user_record.json"
        with (
            patch("config.SERVER_RECORD_FILE", str(srv_file)),
            patch("config.USER_RECORD_FILE", str(usr_file)),
        ):
            cog = KarutaFilter(bot=types.SimpleNamespace())

        sent_texts: list[str] = []
        channel = types.SimpleNamespace(
            send=AsyncMock(side_effect=lambda txt: sent_texts.append(txt))
        )
        msg1 = types.SimpleNamespace(
            jump_url="https://discord.com/channels/1/2/10", channel=channel
        )
        msg2 = types.SimpleNamespace(
            jump_url="https://discord.com/channels/1/2/20", channel=channel
        )

        async def _run():
            # Initial grab: 1.25s sets both fastest_grab and slowest_grab
            await cog.kci_record(
                msg1,
                [
                    "Card Details",
                    "`abc123`",
                    "Grabbed by <@77777777777777777>",
                    "Taken in 1.25 seconds",
                ],
            )
            # Faster grab: 0.48s updates fastest_grab ("min") but NOT slowest_grab ("max")
            await cog.kci_record(
                msg2,
                [
                    "Card Details",
                    "`xyz789`",
                    "Grabbed by <@88888888888888888>",
                    "Taken in 0.48 seconds",
                ],
            )

        asyncio.run(_run())

        srv_records = {r["category"]: r for r in load_json_file(srv_file, [])}
        self.assertEqual(srv_records["fastest_grab"]["value"], 0.48)
        self.assertEqual(srv_records["fastest_grab"]["userid"], 88888888888888888)
        self.assertEqual(srv_records["fastest_grab"]["cardcode"], "xyz789")
        self.assertEqual(srv_records["slowest_grab"]["value"], 1.25)
        self.assertEqual(srv_records["slowest_grab"]["userid"], 77777777777777777)

        usr_records = {u["userid"]: u["record"] for u in load_json_file(usr_file, [])}
        self.assertIn(77777777777777777, usr_records)
        self.assertNotIn("userid", usr_records[77777777777777777][0])
        self.assertGreaterEqual(len(sent_texts), 4)

    def test_member_update_role_diff_and_modmail_thread_validation(self):
        def _role(rid: int, name: str, *, default: bool = False):
            return types.SimpleNamespace(
                id=rid,
                name=name,
                mention=f"<@&{rid}>",
                is_default=lambda: default,
            )

        r_default = _role(1, "@everyone", default=True)
        r_vip = _role(2, "VIP")
        r_muted = _role(3, "Muted")
        guild = types.SimpleNamespace(id=5050)
        avatar = types.SimpleNamespace(url="https://example.com/u.png")

        before = types.SimpleNamespace(
            id=909,
            display_name="MemberA",
            mention="<@909>",
            nick="Nick",
            display_avatar=avatar,
            guild=guild,
            roles=[r_default, r_muted],
            current_timeout=None,
        )
        after = types.SimpleNamespace(
            id=909,
            display_name="MemberA",
            mention="<@909>",
            nick="Nick",
            display_avatar=avatar,
            guild=guild,
            roles=[r_default, r_vip],
            current_timeout=None,
        )

        member_cog = MemberUpdate(bot=types.SimpleNamespace())
        fake_modmail_db = types.SimpleNamespace(
            get_ticket_by_thread=lambda *_a, **_kw: None
        )
        with patch(
            "cogs.Moderation.modmail.get_modmail_db", return_value=fake_modmail_db
        ):
            modmail_cog = ModmailCommands(
                bot=types.SimpleNamespace(get_cog=lambda _name: None)
            )

        async def _run():
            logged_calls: list[dict] = []
            with (
                patch("config.is_log_exempt_user", return_value=False),
                patch(
                    "events.on_user_update.emit_log",
                    new=AsyncMock(
                        side_effect=lambda *_a, **kw: logged_calls.append(kw)
                    ),
                ),
            ):
                await member_cog.on_member_update(before, after)

            self.assertEqual(len(logged_calls), 2)
            add_call, rem_call = logged_calls[0], logged_calls[1]
            self.assertEqual(add_call["action"], "member_role_add")
            self.assertEqual(
                add_call["details"], {"added_roles": ["VIP"], "role_ids": ["2"]}
            )
            self.assertEqual(add_call["discord_embed"].fields[0].name, "Role đã thêm")

            self.assertEqual(rem_call["action"], "member_role_remove")
            self.assertEqual(
                rem_call["details"], {"removed_roles": ["Muted"], "role_ids": ["3"]}
            )
            self.assertEqual(rem_call["discord_embed"].fields[0].name, "Role đã gỡ")

            # Modmail thread guard preserves exact Vietnamese error messages for close vs reply
            sent_errors: list[dict] = []
            non_thread_inter = types.SimpleNamespace(
                author=_make_member(1, "StaffUser"),
                channel=types.SimpleNamespace(id=123),  # Not a disnake.Thread
                response=types.SimpleNamespace(
                    is_done=lambda: False,
                    send_message=AsyncMock(
                        side_effect=lambda **kw: sent_errors.append(kw)
                    ),
                ),
            )
            with patch("cogs.Moderation.modmail.is_modmail_staff", return_value=True):
                await modmail_cog._run_close(non_thread_inter, "Done")
                await modmail_cog._run_reply(non_thread_inter, "Hello", None, None)

            self.assertEqual(len(sent_errors), 2)
            self.assertIn(
                "ngay bên trong một thread Modmail", sent_errors[0]["embed"].description
            )
            self.assertIn(
                "bên trong một thread Modmail", sent_errors[1]["embed"].description
            )

        asyncio.run(_run())

    def test_economy_activity_reward_formula_preservation(self):
        temp_db = EconomyDB(self.tmp / "activity_eco.db")
        gid, uid = 3030, 404
        # Cổ Thần Chi Khí (+20% activity_coin_pct) + Tụ Linh Trận (+25% voice_group_bonus_pct)
        temp_db.save_innate_destinies(
            gid,
            uid,
            [(0, "co_than_chi_khi", "red", False)],
            decrement_free=False,
            pity_action="none",
        )
        temp_db.add_cultivation_exp(gid, uid, 3000)
        temp_db.credit(gid, uid, 2000)
        temp_db.perform_breakthrough(gid, uid, "tu_linh_tran")

        async def _run():
            bot = types.SimpleNamespace(wait_until_ready=AsyncMock(), guilds=[])
            with patch("events.economy_activity.get_economy_db", return_value=temp_db):
                cog = EconomyActivityEngine(bot)
            try:
                # Chat / solo voice: 10 * (1 + 0.20) = 12, extra_exp_pct = 0
                coin_solo, exp_solo = cog._compute_activity_reward(
                    gid, uid, 10, cult_on=True, is_group3=False
                )
                self.assertEqual((coin_solo, exp_solo), (12, 0))

                # Group >=3 voice: 10 * (1 + (20 + 25)/100) = round(14.5) = 14, extra_exp_pct = 25
                coin_grp, exp_grp = cog._compute_activity_reward(
                    gid, uid, 10, cult_on=True, is_group3=True
                )
                self.assertEqual((coin_grp, exp_grp), (14, 25))

                # With x2 activity_boost buff active: multiplied by 2 after rounding
                temp_db.set_timed_buff(gid, uid, "activity_boost", 3600)
                coin_boosted, _ = cog._compute_activity_reward(
                    gid, uid, 10, cult_on=True, is_group3=False
                )
                self.assertEqual(coin_boosted, 24)
            finally:
                cog.cog_unload()

        asyncio.run(_run())


class TestSixBugFixes(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmpdir.name)
        self.db = EconomyDB(self.tmp / "economy_fixes.db")
        self.gid = 9191
        self._orig_cfg_file = config.CONFIG_FILE
        self._orig_runtime = deepcopy(config.RUNTIME_SETTINGS)
        config.CONFIG_FILE = self.tmp / "server_config.json"
        config.reset_setting()

    def tearDown(self):
        config.CONFIG_FILE = self._orig_cfg_file
        config.RUNTIME_SETTINGS.clear()
        config.RUNTIME_SETTINGS.update(self._orig_runtime)
        config._sync_globals()
        self._tmpdir.cleanup()

    def _make_inter(self, author, guild):
        sent: list[dict] = []
        edited: list[dict] = []
        inter = types.SimpleNamespace(
            guild=guild,
            channel=types.SimpleNamespace(id=5001, parent_id=None),
            author=author,
            response=types.SimpleNamespace(
                is_done=lambda: False,
                send_message=AsyncMock(side_effect=lambda **kw: sent.append(kw)),
                edit_message=AsyncMock(side_effect=lambda **kw: edited.append(kw)),
            ),
            followup=types.SimpleNamespace(
                send=AsyncMock(side_effect=lambda **kw: sent.append(kw)),
            ),
        )
        return inter, sent, edited

    def test_pathway_config_and_id_config_slash_updates_and_invariants(self):
        guild = types.SimpleNamespace(id=self.gid, name="ConfigGuild")
        admin = _make_member(1, "AdminUser", guild=guild)
        with patch("cogs.Economy.pathway.get_economy_db", return_value=self.db):
            pw_cog = PathwayCommands(bot=types.SimpleNamespace())
        with patch("cogs.Economy.economy.get_economy_db", return_value=self.db):
            eco_cog = EconomyCommands(bot=types.SimpleNamespace())

        async def _run():
            inter1, sent1, _ = self._make_inter(admin, guild)
            await pw_cog.pathway_config.callback(
                pw_cog, inter1, setting="potion_pity_works", value="75"
            )
            self.assertEqual(config.get_nested("PATHWAY_CONFIG.potion_pity_works"), 75)
            self.assertEqual(sent1[0]["embed"].title, "Đã cập nhật cấu hình Pathway")

            inter2, sent2, _ = self._make_inter(admin, guild)
            await eco_cog.id_config.callback(
                eco_cog, inter2, setting="steal_success_chance", value="0.35"
            )
            self.assertEqual(
                config.get_nested("CCCD_CONFIG.steal_success_chance"), 0.35
            )
            self.assertEqual(sent2[0]["embed"].title, "Đã cập nhật cấu hình CCCD")

            # Cross-field invariant: digestion_gain_min > digestion_gain_max (default max is 30)
            inter3, sent3, _ = self._make_inter(admin, guild)
            await pw_cog.pathway_config.callback(
                pw_cog, inter3, setting="digestion_gain_min", value="50"
            )
            self.assertEqual(config.get_nested("PATHWAY_CONFIG.digestion_gain_min"), 20)
            self.assertTrue(sent3[0]["ephemeral"])
            self.assertIn("digestion_gain_min", sent3[0]["embed"].description)

            # Cross-field invariant: min_due_seconds > max_due_seconds
            config.update_config_patch({"CCCD_CONFIG.max_due_seconds": 3600})
            inter4, sent4, _ = self._make_inter(admin, guild)
            await eco_cog.id_config.callback(
                eco_cog, inter4, setting="min_due_seconds", value="7200"
            )
            self.assertEqual(config.get_nested("CCCD_CONFIG.min_due_seconds"), 60)
            self.assertTrue(sent4[0]["ephemeral"])
            self.assertIn("min_due_seconds", sent4[0]["embed"].description)

        asyncio.run(_run())

    def test_pve_cashback_cap_respects_destiny_cap_and_shop_combo(self):
        # Case A: Only Hồng Phúc Tề Thiên (15%, cap 1,500) -> 15% of 20,000 = 3,000 -> capped at 1,500
        uid_a = 6101
        self.db.add_acquired_destiny(self.gid, uid_a, "hong_phuc_te_thien")
        self.db.credit(self.gid, uid_a, 30000)
        res_a = self.db.play_instant_pve(
            self.gid, uid_a, "coinflip", bet=20000, payout=0, won=False
        )
        self.assertEqual(res_a["insurance_refund"], 1500)

        # Case B: Only Đổ Thần Tái Thế (8%, cap 2,500) -> 8% of 40,000 = 3,200 -> capped at 2,500
        uid_b = 6102
        self.db.save_innate_destinies(
            self.gid,
            uid_b,
            [(0, "do_than_tai_the", "red", False)],
            decrement_free=False,
            pity_action="none",
        )
        self.db.credit(self.gid, uid_b, 50000)
        res_b = self.db.play_instant_pve(
            self.gid, uid_b, "coinflip", bet=40000, payout=0, won=False
        )
        self.assertEqual(res_b["insurance_refund"], 2500)

        # Case C: Shop casino_insurance_24h (25%, cap 5,000) + Hồng Phúc Tề Thiên (15%, cap 1,500)
        uid_c = 6103
        self.db.add_acquired_destiny(self.gid, uid_c, "hong_phuc_te_thien")
        self.db.set_timed_buff(self.gid, uid_c, "casino_insurance_24h", 86400)
        self.db.credit(self.gid, uid_c, 60000)
        # Loss 12,000 -> Shop 3,000 + Destiny min(1,500, 1,800) = 4,500
        res_c1 = self.db.play_instant_pve(
            self.gid, uid_c, "coinflip", bet=12000, payout=0, won=False
        )
        self.assertEqual(res_c1["insurance_refund"], 4500)
        # Loss 25,000 -> Shop 5,000 + Destiny 1,500, combined capped at 5,000
        res_c2 = self.db.play_instant_pve(
            self.gid, uid_c, "coinflip", bet=25000, payout=0, won=False
        )
        self.assertEqual(res_c2["insurance_refund"], 5000)

    def test_cai_menh_slot_select_view_renders_six_slots_across_two_rows(self):
        bt_list = [
            {
                "slot_idx": idx,
                "code": "tu_linh_tran",
                "name": f"Nghịch Thiên #{idx + 1}",
            }
            for idx in range(6)
        ]

        async def _run():
            view = CaiMenhSlotSelectView(
                cog=types.SimpleNamespace(),
                guild_id=self.gid,
                user=_make_member(55, "HoaThanTuSi"),
                bt_list=bt_list,
            )
            self.assertEqual(len(view.children), 6)
            self.assertTrue(any("Đổi Slot #6:" in btn.label for btn in view.children))
            self.assertEqual([btn.row for btn in view.children], [0, 0, 0, 1, 1, 1])
            view.stop()

        asyncio.run(_run())

    def test_rob_vulnerability_label_and_help_pathway_bucket(self):
        mods = compute_modifiers(["lo_tai_dao_hoa"])
        formatted = _format_destiny_modifiers(mods)
        self.assertIn("+10% tỉ lệ bị cướp (/rob)", formatted)
        self.assertNotIn("tăng tiền cướp được", formatted)

        with patch("cogs.Economy.pathway.get_economy_db", return_value=self.db):
            pw_cog = PathwayCommands(bot=types.SimpleNamespace())
        fake_bot = types.SimpleNamespace(cogs={"PathwayCommands": pw_cog})
        categories = _collect_categories(fake_bot)
        self.assertIn("Economy & Shop", categories)
        self.assertNotIn("Tiện ích", categories)
        self.assertIn(
            "pathway", [cmd.qualified_name for cmd in categories["Economy & Shop"]]
        )

    def test_first_time_khivan_draft_preserves_rerolls_and_blocks_reopen_exploit(self):
        guild = types.SimpleNamespace(id=self.gid, name="DraftGuild")
        newbie = _make_member(707, "NewbieDaoHuu", guild=guild)
        with patch("cogs.Economy.cultivation.get_economy_db", return_value=self.db):
            cog = CultivationCommands(bot=types.SimpleNamespace())

        async def _run():
            # 1) First /khivan creates a draft without activating modifiers or marking initialized
            inter1, sent1, _ = self._make_inter(newbie, guild)
            await cog.khivan.callback(cog, inter1, member=None)
            self.assertEqual(len(sent1), 1)
            view1: InnateInitView = sent1[0]["view"]
            self.assertIsInstance(view1, InnateInitView)
            self.assertEqual(view1.rolls_left, 3)
            first_codes = [d.code for d in view1.candidates]

            prof_draft = self.db.get_cultivation_profile(self.gid, newbie.id)
            self.assertFalse(prof_draft["has_initialized_innate"])
            self.assertEqual(prof_draft["innate"], [])
            self.assertEqual(
                [d["code"] for d in prof_draft["innate_draft"]], first_codes
            )
            # Draft destinies must NOT grant any active modifiers before confirmation
            active_mods = self.db.get_destiny_modifiers(self.gid, newbie.id)
            self.assertTrue(all(v in (0, False) for v in active_mods.values()))

            # 2) Reopening /khivan after view timeout restores the exact same draft & 3 free rerolls
            inter2, sent2, _ = self._make_inter(newbie, guild)
            await cog.khivan.callback(cog, inter2, member=None)
            view2: InnateInitView = sent2[0]["view"]
            self.assertEqual([d.code for d in view2.candidates], first_codes)
            self.assertEqual(view2.rolls_left, 3)

            # 3) Clicking Reroll decrements free_rerolls_left by 1 and keeps profile unconfirmed
            reroll_child = next(
                b for b in view2.children if b.label and b.label.startswith("Roll lại")
            )
            btn_inter_reroll, _, edited_reroll = self._make_inter(newbie, guild)
            await reroll_child.callback(btn_inter_reroll)
            self.assertEqual(view2.rolls_left, 2)
            self.assertEqual(len(edited_reroll), 1)
            self.assertFalse(
                self.db.get_cultivation_profile(self.gid, newbie.id)[
                    "has_initialized_innate"
                ]
            )
            self.assertEqual(
                self.db.get_cultivation_profile(self.gid, newbie.id)[
                    "free_rerolls_left"
                ],
                2,
            )

            # 4) Clicking Confirm promotes draft to active innate destinies and clears draft
            chosen_codes = [d.code for d in view2.candidates]
            confirm_child = next(
                b for b in view2.children if b.label == "Chốt bộ Khí Vận này"
            )
            btn_inter_confirm, _, edited_confirm = self._make_inter(newbie, guild)
            await confirm_child.callback(btn_inter_confirm)
            self.assertEqual(len(edited_confirm), 1)

            prof_done = self.db.get_cultivation_profile(self.gid, newbie.id)
            self.assertTrue(prof_done["has_initialized_innate"])
            self.assertEqual([d["code"] for d in prof_done["innate"]], chosen_codes)
            self.assertEqual(prof_done["innate_draft"], [])
            self.assertEqual(prof_done["free_rerolls_left"], 0)

            view1.stop()
            view2.stop()

        asyncio.run(_run())

    def test_tay_tuy_dan_keep_old_or_accept_new_and_resume_pending(self):
        guild = types.SimpleNamespace(id=self.gid, name="TayTuyGuild")
        user = _make_member(808, "TuSiTayTuy", guild=guild)

        # Seed initial 3 innate destinies & grant 2 Tẩy Tủy Đan + 1 Định Mệnh Thạch
        old_entries = [
            (0, "co_than_chi_khi", "red", False),
            (1, "tu_bao_bon", "red", False),
            (2, "ban_tay_vang", "purple", False),
        ]
        self.db.save_innate_destinies(
            self.gid, user.id, old_entries, decrement_free=False, pity_action="none"
        )
        self.db.seed_default_shop_items(self.gid)
        self.db.grant_inventory_by_effect(self.gid, user.id, "tay_tuy_dan", 2)
        self.db.grant_inventory_by_effect(self.gid, user.id, "dinh_menh_thach", 1)

        bad_entries = [
            (0, "cham_chi", "green", False),
            (1, "khoe_manh", "green", False),
            (2, "nhanh_nhen", "green", False),
        ]
        good_entries = [
            (0, "do_than_tai_the", "red", False),
            (1, "quy_coc_noi_mon", "orange", False),
            (2, "linh_khi_tu_the", "purple", False),
        ]

        # 1) Roll a bad set -> consumes 1 pill, increments pity 0 -> 1, keeps old set active while pending
        r1 = self.db.begin_tay_tuy_reroll(self.gid, user.id, rolled_entries=bad_entries)
        self.assertFalse(r1["resumed"])
        self.assertEqual(r1["pity_after"], 1)
        self.assertEqual(
            self.db.count_inventory_by_effect(self.gid, user.id, "tay_tuy_dan"), 1
        )
        prof_pending = self.db.get_cultivation_profile(self.gid, user.id)
        self.assertEqual(
            [d["code"] for d in prof_pending["innate"]], [e[1] for e in old_entries]
        )
        self.assertEqual(
            [d["code"] for d in prof_pending["innate_reroll"]],
            [e[1] for e in bad_entries],
        )
        # Active modifiers must still come from OLD innate destinies, NOT pending roll
        self.assertEqual(
            self.db.get_destiny_modifiers(self.gid, user.id)["work_cd_reduce_pct"], 25
        )

        # 2) Re-calling begin_tay_tuy_reroll resumes pending choice without consuming 2nd pill or changing pity
        r1_resume = self.db.begin_tay_tuy_reroll(self.gid, user.id)
        self.assertTrue(r1_resume["resumed"])
        self.assertEqual(r1_resume["pity_after"], 1)
        self.assertEqual(
            self.db.count_inventory_by_effect(self.gid, user.id, "tay_tuy_dan"), 1
        )
        self.assertEqual(
            [d["code"] for d in r1_resume["new_innate"]], [e[1] for e in bad_entries]
        )

        # 3) Test ShopCommands /use interaction: Dinh Menh Thach blocked while pending; Keep Old preserves old set
        fake_bot = types.SimpleNamespace(
            get_cog=lambda _name: None, wait_until_ready=AsyncMock()
        )

        async def _run():
            with patch("cogs.Economy.shop.get_economy_db", return_value=self.db):
                shop_cog = ShopCommands(bot=fake_bot)
            try:
                inter_lock, sent_lock, _ = self._make_inter(user, guild)
                await shop_cog.use_item.callback(
                    shop_cog,
                    inter_lock,
                    item="dinh_menh_thach",
                    member=None,
                    nickname="",
                )
                self.assertIn("chưa quyết định", sent_lock[0]["embed"].description)

                inter_resume, sent_resume, _ = self._make_inter(user, guild)
                inter_resume.original_message = AsyncMock(
                    return_value=types.SimpleNamespace(edit=AsyncMock())
                )
                await shop_cog.use_item.callback(
                    shop_cog, inter_resume, item="tay_tuy_dan", member=None, nickname=""
                )
                view1: TayTuyChooseView = sent_resume[0]["view"]
                self.assertIsInstance(view1, TayTuyChooseView)
                self.assertTrue(view1.resumed)

                keep_btn = next(b for b in view1.children if b.label == "Giữ bộ cũ")
                inter_keep, _, edited_keep = self._make_inter(user, guild)
                await keep_btn.callback(inter_keep)
                self.assertEqual(len(edited_keep), 1)
                self.assertIn("Đã Giữ Bộ Cũ", edited_keep[0]["embed"].title)

                prof_kept = self.db.get_cultivation_profile(self.gid, user.id)
                self.assertEqual(
                    [d["code"] for d in prof_kept["innate"]],
                    [e[1] for e in old_entries],
                )
                self.assertEqual(prof_kept["innate_reroll"], [])
                self.assertEqual(prof_kept["pity_counter"], 1)
                self.assertEqual(
                    self.db.count_inventory_by_effect(self.gid, user.id, "tay_tuy_dan"),
                    1,
                )

                # 4) Roll 2nd pill with Orange/Red -> pity resets to 0; click "Lấy bộ mới" updates active set & modifiers
                r2 = self.db.begin_tay_tuy_reroll(
                    self.gid, user.id, rolled_entries=good_entries
                )
                self.assertFalse(r2["resumed"])
                self.assertEqual(r2["pity_after"], 0)
                self.assertEqual(
                    self.db.count_inventory_by_effect(self.gid, user.id, "tay_tuy_dan"),
                    0,
                )

                view2 = TayTuyChooseView(
                    shop_cog,
                    self.gid,
                    user,
                    r2["old_innate"],
                    r2["new_innate"],
                    pity_after=r2["pity_after"],
                    guarantee=r2["guarantee"],
                )
                accept_btn = next(b for b in view2.children if b.label == "Lấy bộ mới")
                inter_acc, _, edited_acc = self._make_inter(user, guild)
                await accept_btn.callback(inter_acc)
                self.assertEqual(len(edited_acc), 1)
                self.assertIn("Đã Nhận Bộ Mới", edited_acc[0]["embed"].title)

                prof_new = self.db.get_cultivation_profile(self.gid, user.id)
                self.assertEqual(
                    [d["code"] for d in prof_new["innate"]],
                    [e[1] for e in good_entries],
                )
                self.assertEqual(prof_new["innate_reroll"], [])
                self.assertEqual(
                    self.db.get_destiny_modifiers(self.gid, user.id)[
                        "pve_cashback_pct"
                    ],
                    8,
                )
                self.assertEqual(
                    self.db.get_destiny_modifiers(self.gid, user.id)[
                        "work_cd_reduce_pct"
                    ],
                    0,
                )

                # Resolving again fails cleanly
                with self.assertRaises(EconomyError):
                    self.db.resolve_tay_tuy_reroll(self.gid, user.id, keep_new=True)

                view1.stop()
                view2.stop()
            finally:
                shop_cog.cog_unload()

        asyncio.run(_run())

    def test_pathway_digestion_and_characteristic_rates_reduced_3x(self):
        self.assertEqual(DIGESTION_TRIGGER_CHANCE, 0.08)
        self.assertEqual(MATERIAL_DROP_CHANCE, 0.035)
        self.assertEqual(MATERIAL_PITY_WORKS, 38)
        self.assertEqual(
            config.DEFAULT_SETTINGS["PATHWAY_CONFIG"]["digestion_chance"], 0.08
        )
        self.assertEqual(
            config.DEFAULT_SETTINGS["PATHWAY_CONFIG"]["material_drop_chance"], 0.035
        )
        self.assertEqual(
            config.DEFAULT_SETTINGS["PATHWAY_CONFIG"]["material_pity_works"], 38
        )

        # Awaken Error pathway ("Mảnh Thời Chi Trùng") and verify mid-roll (0.30) does NOT trigger digestion/material
        # until material pity triggers on the 38th work
        uid = 909
        with self.db._lock, self.db._connect(write=True) as conn:
            self.db._ensure_pathway_row(conn, str(self.gid), str(uid), int(time.time()))
            conn.execute(
                "UPDATE user_pathways SET pathway_id = 'error', sequence_num = 9, digestion = 0, materials = 0, material_pity = 0 WHERE guild_id = ? AND user_id = ?",
                (str(self.gid), str(uid)),
            )

        class MidRng:
            def random(self):
                return 0.30  # Misses 0.08 digestion & 0.035 material

            def randint(self, a, b):
                return a

            def choice(self, seq):
                return seq[0]

            def choices(self, population, weights=None, k=1):
                return [population[0]] * k

        mid_rng = MidRng()
        for step in range(1, 38):
            tick = self.db.process_work_pathway_tick(self.gid, uid, rng=mid_rng)
            self.assertEqual(tick["digestion_added"], 0)
            self.assertFalse(tick["dropped_material"])
            self.assertEqual(tick["profile"]["material_pity"], step)

        # 38th work must trigger material pity drop
        pity_tick = self.db.process_work_pathway_tick(self.gid, uid, rng=mid_rng)
        self.assertEqual(pity_tick["digestion_added"], 0)
        self.assertTrue(pity_tick["dropped_material"])
        self.assertEqual(pity_tick["profile"]["materials"], 1)
        self.assertEqual(pity_tick["profile"]["material_pity"], 0)


if __name__ == "__main__":
    unittest.main()
