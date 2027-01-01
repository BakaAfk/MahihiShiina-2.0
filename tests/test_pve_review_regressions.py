from __future__ import annotations

import asyncio
import json
import random
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import disnake

import config
from pve.captcha import create_captcha_challenge
from pve.data import get_game_data
from pve.items import generate_item
from utils.destiny_data import get_realm_info
from utils.economy_db import EconomyDB
from utils.pve_db import PveDB, PveError
from utils.pve_guide import build_pve_guide_embed
from utils.pve_ui import (
    TamMaCaptchaView,
    build_character_profile_embed,
    format_item_detail_embed,
    parse_realm_color,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


class _AdminHtmlInspector(HTMLParser):
    """Phân tích dashboard/static/admin/index.html để kiểm tra ràng buộc PVE_CONFIG & CULTIVATION_CONFIG."""

    def __init__(self):
        super().__init__()
        self.cfg_paths: set[str] = set()
        self.element_ids: set[str] = set()
        self.reset_options: set[str] = set()
        self._in_reset_select = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]):
        attr_map = dict(attrs)
        if attr_map.get("id"):
            self.element_ids.add(str(attr_map["id"]))
        if attr_map.get("data-path"):
            self.cfg_paths.add(str(attr_map["data-path"]))
        if tag == "select" and attr_map.get("id") == "resetSectionSelect":
            self._in_reset_select = True
        elif tag == "option" and self._in_reset_select and attr_map.get("value"):
            self.reset_options.add(str(attr_map["value"]))

    def handle_endtag(self, tag: str):
        if tag == "select" and self._in_reset_select:
            self._in_reset_select = False


def _make_fake_member(user_id: int = 1001, display_name: str = "TuSiTest") -> MagicMock:
    m = MagicMock()
    m.id = user_id
    m.display_name = display_name
    m.bot = False
    m.display_avatar = MagicMock()
    m.display_avatar.url = "https://cdn.discordapp.com/embed/avatars/0.png"
    m.mention = f"<@{user_id}>"
    return m


def _make_strict_disnake_interaction(
    guild_id: int = 999, user_id: int = 1001
) -> MagicMock:
    """Mock interaction mô phỏng hành vi disnake 2.12.0: ném AttributeError nếu truyền view=None vào send_message/followup.send."""
    inter = MagicMock()
    inter.guild = MagicMock()
    inter.guild.id = guild_id
    inter.guild.name = "Test Guild"
    inter.channel = MagicMock()
    inter.channel.id = 555
    inter.author = _make_fake_member(user_id)

    sent_payloads: list[dict] = []
    done_flag = {"done": False}

    async def _strict_send(*args, **kwargs):
        if "view" in kwargs and kwargs["view"] is None:
            raise AttributeError("'NoneType' object has no attribute 'to_components'")
        done_flag["done"] = True
        sent_payloads.append(kwargs)
        msg = MagicMock()
        msg.id = 8888
        msg.channel = inter.channel
        msg.edit = AsyncMock()
        return msg

    inter.response = MagicMock()
    inter.response.is_done = MagicMock(side_effect=lambda: done_flag["done"])
    inter.response.send_message = AsyncMock(side_effect=_strict_send)
    inter.response.edit_message = AsyncMock()
    inter.response.defer = AsyncMock(
        side_effect=lambda **kw: done_flag.update({"done": True})
    )
    inter.followup = MagicMock()
    inter.followup.send = AsyncMock(side_effect=_strict_send)
    inter.original_response = AsyncMock(
        return_value=MagicMock(id=8888, channel=inter.channel, edit=AsyncMock())
    )
    inter._sent_payloads = sent_payloads
    return inter


class TestPveReviewRegressions(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "test_pve_reg.db"
        self.eco_db = EconomyDB(self.db_path)
        self.pve_db = PveDB(self.eco_db)
        self.gid = 999
        self.uid = 1001
        with config._CONFIG_LOCK:
            self._orig_cfg = deepcopy(config.RUNTIME_SETTINGS)

    def tearDown(self):
        with config._CONFIG_LOCK:
            config.RUNTIME_SETTINGS = self._orig_cfg
            config._sync_globals()
        self._tmp.cleanup()

    def _set_cfg_in_mem(self, dotted: str, value) -> None:
        parts = dotted.split(".")
        with config._CONFIG_LOCK:
            cur = config.RUNTIME_SETTINGS
            for p in parts[:-1]:
                cur = cur[p]
            cur[parts[-1]] = value
            config._sync_globals()

    # --- Blocker 1: get_realm_info schema ('badge' + hex '#9CA3AF', no 'emoji') ---

    def test_blocker1_real_realm_schema_profile_and_leaderboard_embeds(self):
        realm = get_realm_info(0)
        self.assertNotIn("emoji", realm)
        self.assertIn("badge", realm)
        self.assertIsInstance(realm["color"], str)
        self.assertTrue(realm["color"].startswith("#"))
        self.assertEqual(parse_realm_color("#9CA3AF"), 0x9CA3AF)

        char_state = self.pve_db.choose_initial_school(self.gid, self.uid, "kiem_tu")
        member = _make_fake_member(self.uid, "KiemTuA")

        # Gọi thật build_character_profile_embed & format_item_detail_embed
        emb = build_character_profile_embed(
            member, char_state, detailed=True, requester=member
        )
        self.assertEqual(emb.color.value, int(realm["color"].lstrip("#"), 16))
        self.assertIn(realm["name"], emb.description or "")

        weapon = char_state["equipped"][0]
        item_emb = format_item_detail_embed(
            weapon, school_id="kiem_tu", requester=member
        )
        self.assertIn("Vũ Khí Chính", item_emb.description or "")

        # Gọi thật /pve top
        from cogs.PvE.misc import PveMisc

        bot = MagicMock()
        bot.get_guild.return_value = None
        misc_cog = PveMisc(bot)
        misc_cog.pve_db = self.pve_db
        inter = _make_strict_disnake_interaction(self.gid, self.uid)
        inter.guild.get_member.return_value = member
        asyncio.run(misc_cog.top.callback(misc_cog, inter))
        inter.response.send_message.assert_awaited_once()
        sent_emb = inter._sent_payloads[0]["embed"]
        self.assertIn("KiemTuA", sent_emb.description or "")

    # --- Blocker 2: Never pass view=None to send_message / followup.send ---

    def test_blocker2_no_view_none_in_nhiemvu_hungthu_khieuchien(self):
        self.pve_db.choose_initial_school(self.gid, self.uid, "kiem_tu")

        # 2a. /pve nhiemvu sau khi đã nhận thưởng
        from cogs.PvE.misc import PveMisc

        self.pve_db.get_daily_quests_state(self.gid, self.uid)
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            row = conn.execute(
                "SELECT date, quests_json FROM pve_daily WHERE guild_id = ? AND user_id = ?",
                (str(self.gid), str(self.uid)),
            ).fetchone()
            quests = json.loads(row["quests_json"])
            for q in quests:
                q["progress"] = q["target"]
            conn.execute(
                "UPDATE pve_daily SET quests_json = ?, claimed = 1 WHERE guild_id = ? AND user_id = ? AND date = ?",
                (json.dumps(quests), str(self.gid), str(self.uid), row["date"]),
            )
        bot = MagicMock()
        misc_cog = PveMisc(bot)
        misc_cog.pve_db = self.pve_db
        inter1 = _make_strict_disnake_interaction(self.gid, self.uid)
        asyncio.run(misc_cog.nhiemvu.callback(misc_cog, inter1))
        self.assertIs(inter1._sent_payloads[0]["view"], disnake.utils.MISSING)

        # 2b. /hungthu khi Hung Thú đã chết
        from cogs.PvE.raid import PveRaid

        raid = self.pve_db.spawn_daily_raid_if_needed(
            self.gid, channel_id=555, force=True
        )
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            conn.execute(
                "UPDATE pve_raids SET hp = 0, status = 'killed' WHERE id = ?",
                (raid["id"],),
            )
        raid_cog = PveRaid(bot)
        raid_cog.pve_db = self.pve_db
        inter2 = _make_strict_disnake_interaction(self.gid, self.uid)
        asyncio.run(raid_cog._run_hungthu(inter2))
        self.assertIs(inter2._sent_payloads[0]["view"], disnake.utils.MISSING)

        # 2c. /khieuchien khi session trả về status != 'active'
        from cogs.PvE.boss import PveBoss, build_boss_battle_embed

        boss_cog = PveBoss(bot)
        boss_cog.pve_db = self.pve_db
        # Mở tầng 5 và khởi tạo phiên đánh boss thật để lấy BattleState chuẩn
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            conn.execute(
                "UPDATE pve_characters SET tower_floor = 5, stamina = 100 WHERE guild_id = ? AND user_id = ?",
                (str(self.gid), str(self.uid)),
            )
        real_sess = self.pve_db.start_or_resume_boss_session(
            self.gid, self.uid, floor=5, player_name="TuSiTest"
        )
        real_sess["status"] = "won"
        real_sess["state"].status = "won"
        # Đảm bảo build_boss_battle_embed chạy không lỗi
        boss_emb = build_boss_battle_embed("TuSiTest", real_sess)
        self.assertIn("CHIẾN THẮNG", boss_emb.title or "")

        boss_cog.pve_db = MagicMock()
        boss_cog.pve_db.get_jail_until.return_value = 0
        boss_cog.pve_db.start_or_resume_boss_session.return_value = real_sess
        inter3 = _make_strict_disnake_interaction(self.gid, self.uid)
        asyncio.run(boss_cog._run_khieuchien(inter3, 5))
        self.assertIs(inter3._sent_payloads[0]["view"], disnake.utils.MISSING)

    # --- Blocker 3: Event loop non-blocking helper in PveRaid ---

    def test_blocker3_raid_settle_uses_pve_db_helper(self):
        self.pve_db.choose_initial_school(self.gid, self.uid, "kiem_tu")
        raid = self.pve_db.spawn_daily_raid_if_needed(
            self.gid, channel_id=555, force=True
        )
        self.pve_db.attack_raid_boss(
            self.gid, self.uid, raid_id=raid["id"], player_name="Tester"
        )
        pids = self.pve_db.get_raid_participant_ids(raid["id"])
        self.assertEqual(pids, [str(self.uid)])

        raid_src = (REPO_ROOT / "cogs" / "PvE" / "raid.py").read_text(encoding="utf-8")
        self.assertNotIn("eco_db._lock", raid_src)
        self.assertNotIn("eco_db._connect", raid_src)

    # --- Blocker 4: Persistent View registered once & personal view timed ---

    def test_blocker4_raid_persistent_view_no_leak(self):
        from cogs.PvE.raid import PveRaid, RaidPersistentView, RaidPersonalView

        async def _run():
            self.pve_db.choose_initial_school(self.gid, self.uid, "kiem_tu")
            raid = self.pve_db.spawn_daily_raid_if_needed(
                self.gid, channel_id=555, force=True
            )

            bot = MagicMock()
            bot.add_view = MagicMock()
            raid_cog = PveRaid(bot)
            raid_cog.pve_db = self.pve_db

            await raid_cog.cog_load()
            try:
                bot.add_view.assert_called_once_with(raid_cog._persistent_view)
                self.assertIsInstance(raid_cog._persistent_view, RaidPersistentView)
                self.assertIsNone(raid_cog._persistent_view.timeout)

                ch = MagicMock()
                ch.id = 555
                sent_msg = MagicMock(id=7777)
                ch.send = AsyncMock(return_value=sent_msg)
                guild = MagicMock(id=self.gid)
                guild.get_channel.return_value = ch
                guild.get_member.return_value = None
                await raid_cog.announce_spawned_raid(guild, ch, raid["id"])
                self.assertIs(
                    ch.send.call_args.kwargs["view"], raid_cog._persistent_view
                )

                inter = _make_strict_disnake_interaction(self.gid, self.uid)
                await raid_cog._run_hungthu(inter)
                personal_view = inter._sent_payloads[0]["view"]
                self.assertIsInstance(personal_view, RaidPersonalView)
                self.assertIsNotNone(personal_view.timeout)
                self.assertLessEqual(personal_view.timeout, 180.0)
                personal_view.stop()
            finally:
                raid_cog.cog_unload()

        asyncio.run(_run())

    # --- Blocker 5: Boss AFK Watchdog reaches full_auto & cleanup ---

    def test_blocker5_boss_afk_watchdog_full_auto_and_cleanup(self):
        from cogs.PvE.boss import BossBattleView, PveBoss

        async def _run():
            self.pve_db.choose_initial_school(self.gid, self.uid, "kiem_tu")
            with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
                conn.execute(
                    "UPDATE pve_characters SET tower_floor = 5, stamina = 100 WHERE guild_id = ? AND user_id = ?",
                    (str(self.gid), str(self.uid)),
                )
            sess = self.pve_db.start_or_resume_boss_session(
                self.gid, self.uid, floor=5, player_name="TuSiTest"
            )
            bot = MagicMock()
            bot.is_ready.return_value = True
            boss_cog = PveBoss(bot)
            boss_cog.pve_db = self.pve_db

            author = _make_fake_member(self.uid)
            view1 = BossBattleView(boss_cog, self.gid, author, sess)
            view2 = BossBattleView(boss_cog, self.gid, author, sess)
            msg = MagicMock(channel=MagicMock(id=555))
            msg.edit = AsyncMock()

            boss_cog._touch_active_view(sess["id"], view1, msg)
            boss_cog._touch_active_view(sess["id"], view2, msg)
            self.assertTrue(
                view1.is_finished(), "View cũ phải được stop() khi mở lại /khieuchien"
            )

            # Mô phỏng 65s đầu: chỉ đánh 1 lượt và giữ nguyên user_last_ts
            t0 = time.time() - 65.0
            boss_cog._active_views[sess["id"]] = (t0, t0, view2, msg)
            await boss_cog.afk_watchdog_loop.coro(boss_cog)
            if sess["id"] in boss_cog._active_views:
                self.assertEqual(boss_cog._active_views[sess["id"]][0], t0)
                # Mô phỏng đạt mốc >= 180s không thao tác người chơi -> phải kích hoạt full_auto kết thúc trận!
                t_old = time.time() - 190.0
                boss_cog._active_views[sess["id"]] = (
                    t_old,
                    time.time() - 65.0,
                    view2,
                    msg,
                )
                await boss_cog.afk_watchdog_loop.coro(boss_cog)

            self.assertNotIn(sess["id"], boss_cog._active_views)
            self.assertNotEqual(view2.sess["status"], "active")
            self.assertTrue(view2.is_finished())

            # Test clear_user_active_view cho /pve admin resetchar
            view3 = BossBattleView(boss_cog, self.gid, author, sess)
            boss_cog._active_views["fake_sid"] = (time.time(), time.time(), view3, None)
            boss_cog.clear_user_active_view(self.gid, self.uid)
            self.assertNotIn("fake_sid", boss_cog._active_views)
            self.assertTrue(view3.is_finished())

        asyncio.run(_run())

    # --- Blocker 6: Hộ Phù is never wasted below +13 ---

    def test_blocker6_ho_phu_not_consumed_below_13(self):
        from cogs.PvE.phapbao import EnhanceConfirmView

        char_state = self.pve_db.choose_initial_school(self.gid, self.uid, "kiem_tu")
        weapon = char_state["equipped"][0]
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            conn.execute(
                "UPDATE wallets SET balance = balance + 50000 WHERE guild_id = ? AND user_id = ?",
                (str(self.gid), str(self.uid)),
            )
        self.pve_db.admin_give_resource(self.gid, self.uid, "huyen_thiet", 100)
        self.pve_db.admin_give_resource(self.gid, self.uid, "ho_phu", 5)

        res = self.pve_db.enhance_item(
            self.gid, self.uid, weapon["id"], use_ho_phu=True
        )
        self.assertFalse(res["outcome"].ho_phu_consumed)
        after = self.pve_db.get_character_state(self.gid, self.uid)
        self.assertEqual(
            after["ho_phu"],
            5,
            "Hộ Phù tuyệt đối không được trừ ở cấp cường hóa dưới +13",
        )

        async def _check_view():
            v = EnhanceConfirmView(
                MagicMock(),
                self.gid,
                _make_fake_member(self.uid),
                weapon["id"],
                False,
                True,
            )
            v.build_preview_embed(res["outcome"].item, after)
            self.assertFalse(v.use_ho_phu)
            self.assertTrue(v.toggle_hp_btn.disabled)
            v.stop()

        asyncio.run(_check_view())

    # --- Blocker 7: Config value 0 respected + /config & Web Admin Portal wired ---

    def test_blocker7_zero_config_and_admin_portal_wiring(self):
        self._set_cfg_in_mem("PVE_CONFIG.raid_spawn_hour", 0)
        self._set_cfg_in_mem("PVE_CONFIG.raid_min_account_age_days", 0)
        self._set_cfg_in_mem("PVE_CONFIG.captcha_random_one_in", 0)

        # Guide phải hiện 00:00 thay vì bị ép về 12:00
        g_emb = build_pve_guide_embed("tong_quan")
        self.assertIn("00:00 giờ VN", g_emb.fields[0].value)

        # settle_raid_if_due với min_account_age_days = 0 phải chấp nhận tài khoản mới 0 ngày (đủ Cảnh Giới & Cấp)
        self.pve_db.choose_initial_school(self.gid, self.uid, "kiem_tu")
        # Cho đủ Tu Vi lên Luyện Khí / Cấp >= 10
        self.eco_db.add_cultivation_exp(self.gid, self.uid, 15_000)
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            conn.execute(
                "UPDATE user_cultivation SET realm_idx = 1 WHERE guild_id = ? AND user_id = ?",
                (str(self.gid), str(self.uid)),
            )
        raid = self.pve_db.spawn_daily_raid_if_needed(
            self.gid, channel_id=555, force=True
        )
        self.pve_db.attack_raid_boss(
            self.gid, self.uid, raid_id=raid["id"], player_name="NewAcc"
        )
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            conn.execute(
                "UPDATE pve_raids SET hp = 0, status = 'killed' WHERE id = ?",
                (raid["id"],),
            )
        summary = self.pve_db.settle_raid_if_due(
            raid["id"], account_ages_days={str(self.uid): 0.0}
        )
        self.assertIsNotNone(summary)
        self.assertTrue(summary["payouts"][0]["reward"].eligible)

        # Web Admin index.html kiểm tra toàn bộ khóa PVE_CONFIG + CULTIVATION_CONFIG.hunt_event_chance + reset option
        html_text = (
            REPO_ROOT / "dashboard" / "static" / "admin" / "index.html"
        ).read_text(encoding="utf-8")
        parser = _AdminHtmlInspector()
        parser.feed(html_text)
        expected_pve_scalars = {
            f"PVE_CONFIG.{k}"
            for k in config.DEFAULT_SETTINGS["PVE_CONFIG"]
            if k != "allowed_channel_ids"
        }
        missing = sorted(expected_pve_scalars - parser.cfg_paths)
        self.assertEqual(
            missing, [], f"Thiếu ô cấu hình PVE_CONFIG trong index.html: {missing}"
        )
        self.assertIn("pveAllowedChannelsPicker", parser.element_ids)
        self.assertIn("CULTIVATION_CONFIG.hunt_event_chance", parser.cfg_paths)
        self.assertIn("PVE_CONFIG", parser.reset_options)

        js_text = (REPO_ROOT / "dashboard" / "static" / "admin" / "admin.js").read_text(
            encoding="utf-8"
        )
        self.assertIn("pve_tower:", js_text)
        self.assertIn("PVE_CONFIG.allowed_channel_ids", js_text)

        srv_src = (REPO_ROOT / "cogs" / "Utils" / "server_config.py").read_text(
            encoding="utf-8"
        )
        self.assertIn("PVE_CONFIG.raid_channel_id", srv_src)
        self.assertIn("PVE_SETTING_CHOICES", srv_src)
        self.assertIn("config_pve", srv_src)
        self.assertIn('"PVE_CONFIG"', srv_src)

    # --- Section 3: Cooldowns cross-midnight, soft-overcap, force-spawn duplicate guard, captcha hardening ---

    def test_section3_cooldowns_cross_midnight_and_duplicate_spawn_guard(self):
        self.pve_db.choose_initial_school(self.gid, self.uid, "kiem_tu")
        raid = self.pve_db.spawn_daily_raid_if_needed(
            self.gid, channel_id=555, force=True
        )

        # Không được phép force-spawn trùng khi đã có raid đang hoạt động
        with self.assertRaises(PveError):
            self.pve_db.spawn_daily_raid_if_needed(self.gid, channel_id=555, force=True)

        # Giả lập raid mở từ ngày hôm qua (00:00–10:00 VN hôm sau) vẫn còn sống
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            conn.execute(
                "UPDATE pve_raids SET raid_date = '2025-01-01', ends_at = ? WHERE id = ?",
                (int(time.time()) + 3600, raid["id"]),
            )
        cd = self.pve_db.get_cooldown_summary(self.gid, self.uid)
        self.assertTrue(cd["raid_active"])
        self.assertEqual(cd["raid_tickets_left"], 3)

    def test_section3_soft_overcap_keeps_cam_do_items_on_raid_settle(self):
        self.pve_db.choose_initial_school(self.gid, self.uid, "kiem_tu")
        rng = random.Random(42)
        now = int(time.time())
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            # Đổ đầy kho đúng tới inv_cap (40 món)
            for _ in range(39):
                it = generate_item(10, "pham", rng, now_ts=now)
                self.pve_db._insert_item_locked(
                    conn, str(self.gid), str(self.uid), it, now
                )
            cam_item = generate_item(35, "cam", rng, now_ts=now)
            char_row = self.pve_db._ensure_character_locked(
                conn, str(self.gid), str(self.uid), now
            )
            kept, auto_dis, _ = self.pve_db._store_or_autodismantle_items_locked(
                conn,
                str(self.gid),
                str(self.uid),
                char_row,
                [cam_item],
                now,
                respect_auto_setting=True,
                allow_rare_overcap=True,
            )
        self.assertEqual(
            len(kept),
            1,
            "Đồ Cam/Đỏ từ Rương Hung Thú phải vượt trần mềm thay vì bị hủy mất",
        )
        self.assertEqual(len(auto_dis), 0)

    def test_section3_captcha_hardening_and_emoji_hygiene(self):
        rng = random.Random(123)
        chal = create_captcha_challenge(rng)
        self.assertEqual(len(chal.options), 5)
        self.assertNotIn(chal.correct_id, chal.prompt)
        self.assertNotIn(chal.correct_label, chal.prompt)

        async def _check_captcha_view():
            view = TamMaCaptchaView(self.uid, chal)
            for idx, child in enumerate(view.children):
                self.assertEqual(child.custom_id, f"pve:captcha:{self.uid}:{idx}")
                self.assertNotIn(chal.correct_id, child.custom_id)
            fake_msg = MagicMock()
            fake_msg.edit = AsyncMock()
            view.message = fake_msg
            await view.on_timeout()
            self.assertFalse(view.passed)
            self.assertTrue(all(c.disabled for c in view.children))
            fake_msg.edit.assert_awaited_once()
            view.stop()

        asyncio.run(_check_captcha_view())

        # Đảm bảo JSON ngoài items_base.json không chứa emoji trang trí
        for fname in (
            "schools.json",
            "sets.json",
            "zones.json",
            "bosses.json",
            "raids.json",
        ):
            data = json.loads(
                (REPO_ROOT / "game_data" / "pve" / fname).read_text(encoding="utf-8")
            )
            self.assertNotIn('"emoji": "⚔', json.dumps(data, ensure_ascii=False))
            for k, v in data.items():
                if isinstance(v, dict) and "emoji" in v:
                    self.assertEqual(
                        v["emoji"], "", f"{fname}:{k} vẫn còn emoji trang trí"
                    )

    # --- Review vòng 2: 5 regression test bổ sung (P1 #1, #2, #3 & 4.2) ---

    def test_p1_config_parent_and_child_callbacks_no_double_response(self):
        """Gọi tuần tự callback cha `/config` trước callback con `/config pve`, `/config pve_channel`, `/config show` — chỉ phản hồi đúng 1 lần."""
        from cogs.Utils.server_config import ServerConfig

        def _make_once_interaction():
            inter = _make_strict_disnake_interaction(self.gid, self.uid)
            inter.author.guild_permissions = MagicMock(administrator=True)
            responded = {"count": 0}

            async def _only_once(*args, **kwargs):
                if responded["count"] > 0:
                    raise disnake.InteractionResponded(inter)
                responded["count"] += 1
                inter._sent_payloads.append(kwargs)
                return MagicMock(id=9999)

            inter.response.send_message = AsyncMock(side_effect=_only_once)
            inter._responded = responded
            return inter

        async def _run():
            srv = ServerConfig(MagicMock())
            srv._log_config_change = AsyncMock()
            with patch.object(config, "save_settings", lambda: None):
                # 1. /config -> /config pve setting:raid_spawn_hour value:0
                inter_pve = _make_once_interaction()
                await srv.config_command.callback(srv, inter_pve)
                await srv.config_pve.callback(
                    srv, inter_pve, setting="raid_spawn_hour", value="0"
                )
                self.assertEqual(inter_pve._responded["count"], 1)
                self.assertEqual(config.get_nested("PVE_CONFIG.raid_spawn_hour"), 0)

                # 2. /config -> /config pve_channel add / list / remove / clear
                fake_ch = MagicMock(
                    id=777888, mention="<#777888>", type=disnake.ChannelType.text
                )
                inter_ch = _make_once_interaction()
                await srv.config_command.callback(srv, inter_ch)
                await srv.config_pve_channel.callback(
                    srv, inter_ch, action="add", channel=fake_ch
                )
                self.assertEqual(inter_ch._responded["count"], 1)
                self.assertIn(
                    777888, config.get_nested("PVE_CONFIG.allowed_channel_ids")
                )

                inter_clr = _make_once_interaction()
                await srv.config_command.callback(srv, inter_clr)
                await srv.config_pve_channel.callback(
                    srv, inter_clr, action="clear", channel=None
                )
                self.assertEqual(inter_clr._responded["count"], 1)
                self.assertEqual(
                    config.get_nested("PVE_CONFIG.allowed_channel_ids"), []
                )

                # 3. /config -> /config show vẫn hoạt động bình thường
                inter_show = _make_once_interaction()
                await srv.config_command.callback(srv, inter_show)
                await srv.config_show.callback(srv, inter_show)
                self.assertEqual(inter_show._responded["count"], 1)

        asyncio.run(_run())

    def test_p1_raid_late_restart_spanning_midnight_no_duplicate_active(self):
        """Mô phỏng bot offline buổi trưa, spawn kỳ #1 lúc 23:00 ngày 18/12 -> 12:00 ngày 19/12 tuyệt đối không spawn kỳ #2 chồng lấn."""
        vn_tz = timezone(timedelta(hours=7))
        t_day1_23h = int(datetime(2026, 12, 18, 23, 0, 0, tzinfo=vn_tz).timestamp())
        t_day2_12h = int(datetime(2026, 12, 19, 12, 0, 0, tzinfo=vn_tz).timestamp())

        r1 = self.pve_db.spawn_daily_raid_if_needed(
            self.gid, channel_id=555, force=False, now_ts=t_day1_23h
        )
        self.assertIsNotNone(r1)
        self.assertEqual(r1["raid_date"], "2026-12-18")

        # 12:00 ngày 19/12: kỳ #1 vẫn còn 9 giờ (ends_at = 21:00 ngày 19/12) -> auto spawn phải trả về None
        r2 = self.pve_db.spawn_daily_raid_if_needed(
            self.gid, channel_id=555, force=False, now_ts=t_day2_12h
        )
        self.assertIsNone(r2)

        with self.eco_db._lock, self.eco_db._connect(write=False) as conn:
            active_rows = conn.execute(
                "SELECT id, raid_date, status FROM pve_raids WHERE guild_id = ? AND status = 'active'",
                (str(self.gid),),
            ).fetchall()
        self.assertEqual(
            len(active_rows),
            1,
            "Không bao giờ được tồn tại 2 Hung Thú active song song",
        )

    def test_p1_raid_concurrent_spawn_requests_create_single_raid(self):
        """Hai (hoặc nhiều) yêu cầu spawn đồng thời từ nhiều thread chỉ tạo duy nhất 1 Hung Thú."""
        vn_tz = timezone(timedelta(hours=7))
        t_noon = int(datetime(2026, 12, 20, 12, 5, 0, tzinfo=vn_tz).timestamp())

        def _worker_auto(_):
            return self.pve_db.spawn_daily_raid_if_needed(
                self.gid, channel_id=555, force=False, now_ts=t_noon
            )

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(_worker_auto, range(8)))
        created = [r for r in results if r is not None]
        self.assertEqual(len(created), 1)

        # Kiểm tra cả 2 yêu cầu force=True đồng thời sau khi kỳ cũ đã kết thúc
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            conn.execute(
                "UPDATE pve_raids SET status = 'killed', hp = 0, settled = 1 WHERE id = ?",
                (created[0]["id"],),
            )

        def _worker_force(_):
            try:
                return self.pve_db.spawn_daily_raid_if_needed(
                    self.gid, channel_id=555, force=True, now_ts=t_noon + 10
                )
            except PveError:
                return None

        with ThreadPoolExecutor(max_workers=6) as pool:
            f_results = list(pool.map(_worker_force, range(6)))
        f_created = [r for r in f_results if r is not None]
        self.assertEqual(len(f_created), 1)

    def test_p1_admin_commands_emit_audit_logs(self):
        """Toàn bộ lệnh quản trị /pve admin (resetchar, setchannel, spawnraid) đều ghi audit log qua emit_log."""
        from cogs.PvE.misc import PveMisc

        async def _run():
            self.pve_db.choose_initial_school(self.gid, self.uid, "kiem_tu")
            bot = MagicMock()
            bot.get_cog.return_value = None
            misc_cog = PveMisc(bot)
            misc_cog.pve_db = self.pve_db

            with (
                patch("cogs.PvE.misc.emit_log", new_callable=AsyncMock) as mock_log,
                patch.object(config, "save_settings", lambda: None),
            ):
                # 1. /pve admin resetchar
                inter_rst = _make_strict_disnake_interaction(self.gid, self.uid)
                inter_rst.author.guild_permissions = MagicMock(administrator=True)
                target = _make_fake_member(2002, "BiReset")
                await misc_cog.admin_resetchar.callback(
                    misc_cog, inter_rst, member=target
                )
                self.assertTrue(
                    any(
                        c.kwargs.get("action") == "pve_admin_resetchar"
                        and c.kwargs.get("level") == "warn"
                        for c in mock_log.await_args_list
                    ),
                    "Thiếu audit log level=warn cho /pve admin resetchar",
                )

                # 2. /pve admin setchannel
                inter_ch = _make_strict_disnake_interaction(self.gid, self.uid)
                inter_ch.author.guild_permissions = MagicMock(administrator=True)
                fake_ch = MagicMock(id=444555)
                await misc_cog.admin_setchannel.callback(
                    misc_cog, inter_ch, channel=fake_ch
                )
                self.assertTrue(
                    any(
                        c.kwargs.get("action") == "pve_admin_setchannel"
                        for c in mock_log.await_args_list
                    ),
                    "Thiếu audit log cho /pve admin setchannel",
                )

                # 3. /pve admin spawnraid
                inter_sp = _make_strict_disnake_interaction(self.gid, self.uid)
                inter_sp.author.guild_permissions = MagicMock(administrator=True)
                inter_sp.guild.get_channel.return_value = MagicMock(id=444555)
                await misc_cog.admin_spawnraid.callback(misc_cog, inter_sp)
                self.assertTrue(
                    any(
                        c.kwargs.get("action") == "pve_admin_spawnraid"
                        for c in mock_log.await_args_list
                    ),
                    "Thiếu audit log cho /pve admin spawnraid",
                )

        asyncio.run(_run())

    def test_p1_old_raid_buttons_cannot_affect_new_raid(self):
        """Nút bấm trên tin nhắn Hung Thú kỳ #1 (cả persistent message_id lẫn personal view) tuyệt đối không tác động sang kỳ #2."""
        from cogs.PvE.raid import PveRaid, RaidPersonalView

        async def _run():
            self.pve_db.choose_initial_school(self.gid, self.uid, "kiem_tu")
            r1 = self.pve_db.spawn_daily_raid_if_needed(
                self.gid, channel_id=555, force=True
            )
            self.pve_db.bind_raid_message(r1["id"], 555, 11111)
            # Kết thúc kỳ #1 rồi mở kỳ #2
            with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
                conn.execute(
                    "UPDATE pve_raids SET status = 'killed', hp = 0, settled = 1 WHERE id = ?",
                    (r1["id"],),
                )
            r2 = self.pve_db.spawn_daily_raid_if_needed(
                self.gid, channel_id=555, force=True
            )
            self.pve_db.bind_raid_message(r2["id"], 555, 22222)
            r2_hp_before = r2["hp"]

            raid_cog = PveRaid(MagicMock())
            raid_cog.pve_db = self.pve_db

            # 1. Bấm nút Tấn công trên tin nhắn công khai CŨ (message_id = 11111)
            inter_old_pub = _make_strict_disnake_interaction(self.gid, self.uid)
            inter_old_pub.message = MagicMock(id=11111)
            await raid_cog.handle_attack(inter_old_pub, None)

            # 2. Bấm nút Mua vé trên tin nhắn công khai CŨ (message_id = 11111)
            inter_old_buy = _make_strict_disnake_interaction(self.gid, self.uid)
            inter_old_buy.message = MagicMock(id=11111)
            await raid_cog.handle_buy_ticket(inter_old_buy, None)

            # 3. Bấm nút trên RaidPersonalView CŨ (gắn raid_id = r1["id"])
            old_personal = RaidPersonalView(raid_cog, r1["id"])
            inter_old_pers = _make_strict_disnake_interaction(self.gid, self.uid)
            await raid_cog.handle_attack(inter_old_pers, old_personal.raid_id)
            old_personal.stop()

            # Kỳ #2 hoàn toàn nguyên vẹn: chưa mất 1 giọt máu nào và chưa có bản ghi hit nào
            ov2 = self.pve_db.get_current_raid_overview(self.gid, self.uid)
            self.assertEqual(ov2["raid"]["id"], r2["id"])
            self.assertEqual(ov2["raid"]["hp"], r2_hp_before)
            self.assertEqual(ov2["user_status"]["hits"], 0)
            self.assertEqual(ov2["user_status"]["tickets_bought"], 0)

        asyncio.run(_run())

    def test_section42_runtime_pve_config_knobs_take_effect(self):
        """Các chỉ số kinh tế mới trong PVE_CONFIG (loss_stamina_refund_pct, forge_cost_multiplier, hoi_linh_dan_stamina_gain) có hiệu lực tức thì."""
        from pve.forge import preview_enhance

        self._set_cfg_in_mem("PVE_CONFIG.hoi_linh_dan_stamina_gain", 75)
        self._set_cfg_in_mem("PVE_CONFIG.forge_cost_multiplier", 2.0)

        char_state = self.pve_db.choose_initial_school(self.gid, self.uid, "kiem_tu")
        self.pve_db.admin_give_resource(self.gid, self.uid, "hoi_linh_dan", 1)
        st_before = self.pve_db.get_character_state(self.gid, self.uid)["stamina"]
        st_after = self.pve_db.use_pve_resource_hoi_linh_dan(self.gid, self.uid)
        self.assertEqual(st_after - st_before, 75)

        weapon = dict(char_state["equipped"][0], ilv=5)
        base_sc = preview_enhance(weapon, cost_mult=1.0).sc_cost
        doubled_sc = preview_enhance(weapon, cost_mult=2.0).sc_cost
        self.assertEqual(doubled_sc, base_sc * 2)

    # --- Review vòng 3 / Post-merge hotfix regressions ---

    def test_p1_unbound_raid_button_rejected_while_slash_command_allowed(self):
        """Button có message_id không tồn tại trong DB phải bị từ chối (không trừ tiền/đánh nhầm kỳ mới), còn slash command vẫn hoạt động."""
        from cogs.PvE.raid import PveRaid

        async def _run():
            self.pve_db.choose_initial_school(self.gid, self.uid, "kiem_tu")
            self.eco_db.credit(
                self.gid, self.uid, 100_000, tx_type="test", source="test_seed"
            )
            bal_before = self.eco_db.get_wallet(self.gid, self.uid)["balance"]

            raid = self.pve_db.spawn_daily_raid_if_needed(
                self.gid, channel_id=555, force=True
            )
            self.pve_db.bind_raid_message(raid["id"], 555, 22222)
            hp_before = raid["hp"]

            raid_cog = PveRaid(MagicMock())
            raid_cog.pve_db = self.pve_db

            # 1. Nút từ tin nhắn không có trong DB (message_id = 11111) -> từ chối mọi thao tác
            for handler in (
                raid_cog.handle_buy_ticket,
                raid_cog.handle_attack,
                raid_cog.handle_my_stats,
                raid_cog.handle_mechanics,
            ):
                inter_unbound = _make_strict_disnake_interaction(self.gid, self.uid)
                inter_unbound.message = MagicMock(id=11111)
                await handler(inter_unbound, None)

            ov_after_btn = self.pve_db.get_current_raid_overview(self.gid, self.uid)
            self.assertEqual(ov_after_btn["raid"]["hp"], hp_before)
            self.assertEqual(ov_after_btn["user_status"]["hits"], 0)
            self.assertEqual(ov_after_btn["user_status"]["tickets_bought"], 0)
            self.assertEqual(
                self.eco_db.get_wallet(self.gid, self.uid)["balance"], bal_before
            )

            # 2. Slash command /hungthu muave và /hungthu tancong vẫn tự tìm kỳ đang hoạt động
            inter_slash_buy = _make_strict_disnake_interaction(self.gid, self.uid)
            inter_slash_buy.message = None
            await raid_cog.hungthu_muave.callback(raid_cog, inter_slash_buy)

            inter_slash_atk = _make_strict_disnake_interaction(self.gid, self.uid)
            inter_slash_atk.message = None
            inter_slash_atk.guild.get_channel.return_value = None
            raid_cog.bot.get_channel.return_value = None
            await raid_cog.hungthu_tancong.callback(raid_cog, inter_slash_atk)

            ov_after_slash = self.pve_db.get_current_raid_overview(self.gid, self.uid)
            self.assertEqual(ov_after_slash["user_status"]["tickets_bought"], 1)
            self.assertEqual(ov_after_slash["user_status"]["hits"], 1)
            self.assertLess(ov_after_slash["raid"]["hp"], hp_before)

        asyncio.run(_run())

    def test_p2_boss_stamina_refund_uses_session_paid_cost_and_runtime_pct(self):
        """Đổi boss_cost giữa trận không được hoàn vượt chi phí lúc mở phiên; Embed hiển thị đúng refund_pct runtime."""
        from cogs.PvE.boss import build_boss_battle_embed

        self.pve_db.choose_initial_school(self.gid, self.uid, "kiem_tu")
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            conn.execute(
                "UPDATE pve_characters SET tower_floor = 5, stamina = 120, stamina_ts = ? WHERE guild_id = ? AND user_id = ?",
                (int(time.time()), str(self.gid), str(self.uid)),
            )

        self._set_cfg_in_mem("PVE_CONFIG.boss_cost", 20)
        self._set_cfg_in_mem("PVE_CONFIG.loss_stamina_refund_pct", 50)
        sess = self.pve_db.start_or_resume_boss_session(
            self.gid, self.uid, floor=5, player_name="Tester", seed=42
        )
        self.assertEqual(sess["stamina_cost"], 20)
        self.assertEqual(
            self.pve_db.get_character_state(self.gid, self.uid)["stamina"], 100
        )

        # Admin tăng boss_cost lên 100 và chỉnh hoàn về 20% giữa trận
        self._set_cfg_in_mem("PVE_CONFIG.boss_cost", 100)
        self._set_cfg_in_mem("PVE_CONFIG.loss_stamina_refund_pct", 20)

        updated = self.pve_db.step_boss_session(
            self.gid, self.uid, sess["id"], sess["turn"], "flee"
        )
        settlement = updated["settlement"]
        self.assertFalse(settlement["won"])
        self.assertEqual(settlement["stamina_cost"], 20)
        self.assertEqual(settlement["refund_pct"], 20)
        self.assertEqual(settlement["stamina_refunded"], 4)
        self.assertEqual(
            self.pve_db.get_character_state(self.gid, self.uid)["stamina"], 104
        )

        sess.update(updated)
        emb = build_boss_battle_embed("Tester", sess)
        result_field = next(f for f in emb.fields if f.name == "Kết Quả")
        self.assertIn("+4 Linh Lực", result_field.value)
        self.assertIn("(20%)", result_field.value)
        self.assertNotIn("(50%)", result_field.value)

    def test_p2_hunt_and_cooldowns_display_reflect_runtime_config(self):
        """UI /pve sanyeu hiển thị đúng % hoàn Linh Lực runtime; /cooldowns hiển thị đúng raid_spawn_hour=0."""
        from cogs.Economy.cooldowns import CooldownCommands
        from cogs.PvE.hunt import _build_hunt_result_embed

        member = _make_fake_member(self.uid, "Tester")
        base_res = {
            "floor": 1,
            "runs_executed": 1,
            "wins": 0,
            "encounters": [
                {
                    "monster_name": "Yêu Lang",
                    "is_elite": False,
                    "won": False,
                    "turns": 5,
                    "hp_pct": 0.0,
                }
            ],
            "last_hp_pct": 0.0,
            "stamina_spent": 4,
            "stamina_after": 116,
            "refund_pct": 25,
            "sc_gained": 0,
            "balance_after": 100,
            "tuvi_gained": 0,
            "level_after": 1,
            "stones_gained": 0,
            "kept_items": [],
            "auto_dismantled": [],
            "auto_dust": 0,
            "unlocked_next_floor": False,
            "new_tower_floor": 1,
            "boss_gate_pending": False,
        }
        emb25 = _build_hunt_result_embed(member, base_res)
        self.assertIn("hoàn 25% Linh Lực", emb25.description)
        self.assertNotIn("hoàn 50% Linh Lực", emb25.description)

        emb0 = _build_hunt_result_embed(member, {**base_res, "refund_pct": 0})
        self.assertIn("không hoàn Linh Lực", emb0.description)

        # Kiểm tra /cooldowns đọc đúng raid_spawn_hour = 0 (không hardcode 12:00 VN)
        self._set_cfg_in_mem("PVE_CONFIG.raid_spawn_hour", 0)
        self.pve_db.choose_initial_school(self.gid, self.uid, "kiem_tu")

        async def _run_cd():
            cd_cog = CooldownCommands(MagicMock())
            cd_cog.db = self.eco_db
            inter = _make_strict_disnake_interaction(self.gid, self.uid)
            with patch("utils.pve_db.get_pve_db", return_value=self.pve_db):
                await cd_cog._run_cooldowns(inter, None)
            emb = inter._sent_payloads[-1]["embed"]
            pve_field = next(f for f in emb.fields if f.name == "Trấn Yêu Tháp (PvE)")
            self.assertIn("(00:00 VN)", pve_field.value)
            self.assertNotIn("(12:00 VN)", pve_field.value)

        asyncio.run(_run_cd())

    def test_p3_no_dead_pve_aliases_and_no_stale_command_texts(self):
        """Không còn alias chết (/ht, /nv, /sy, /kc) trong utils/ui.py và không còn tên lệnh cũ/text +50 cứng ở Shop & Admin."""
        from cogs.Economy.shop import USABLE_ITEM_CHOICES
        from utils.economy_db import (
            DEFAULT_SHOP_CATALOG,
            LEGACY_DEFAULT_SHOP_DESCRIPTIONS,
        )
        from utils.ui import COMMAND_ALIASES

        for dead in ("nhanvat", "sanyeu", "khieuchien", "hungthu"):
            self.assertNotIn(
                dead,
                COMMAND_ALIASES,
                f"Alias cũ '{dead}' phải được gỡ khỏi COMMAND_ALIASES",
            )

        hoi_linh_labels = [
            lbl
            for lbl, code in USABLE_ITEM_CHOICES.items()
            if code == "pve_hoi_linh_dan"
        ]
        self.assertEqual(len(hoi_linh_labels), 1)
        self.assertNotIn("+50", hoi_linh_labels[0])

        by_code = {entry["effect_code"]: entry for entry in DEFAULT_SHOP_CATALOG}
        self.assertIn("/pve khieuchien", by_code["pve_dai_hoan_dan"]["description"])
        self.assertNotIn("+50", by_code["pve_hoi_linh_dan"]["description"])
        self.assertIn("pve_dai_hoan_dan", LEGACY_DEFAULT_SHOP_DESCRIPTIONS)
        self.assertIn("pve_hoi_linh_dan", LEGACY_DEFAULT_SHOP_DESCRIPTIONS)

        eco_json_txt = (REPO_ROOT / "game_data" / "pve" / "economy.json").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("/nhanvat", eco_json_txt)
        self.assertNotIn("+50", eco_json_txt)

        admin_html = (
            REPO_ROOT / "dashboard" / "static" / "admin" / "index.html"
        ).read_text(encoding="utf-8")
        self.assertNotIn("khi /sanyeu", admin_html)
        self.assertIn("khi /pve sanyeu", admin_html)

    # --- Cập nhật cân bằng 6h Linh Lực, bảng thưởng SC mới, tên thuần Việt, UI Kho/Mặc đồ & Admin Give mở rộng ---

    def test_stamina_6h_and_rebalanced_sc_rewards_table(self):
        """Linh Lực hồi đầy 120 trong 6 tiếng (180s/LL); thưởng SC khớp chính xác bảng Lv 1/10/25/50 & Yêu Vương ×8."""
        from pve.loot import roll_boss_loot, roll_hunt_loot
        from pve.progression import compute_stamina, sc_hunt_base

        # 1. Linh Lực mặc định: 120 * 180s = 21,600s = 6 giờ
        self.assertEqual(
            config.DEFAULT_SETTINGS["PVE_CONFIG"]["stamina_regen_sec"], 180
        )
        cur, ts, sec_full = compute_stamina(0, 1000, 1000)
        self.assertEqual(cur, 0)
        self.assertEqual(sec_full, 6 * 3600)
        cur_after, _, sec_after = compute_stamina(0, 1000, 1000 + 6 * 3600)
        self.assertEqual(cur_after, 120)
        self.assertEqual(sec_after, 0)

        # 2. Bảng SC 1 lượt /pve sanyeu: Lv1=24, Lv10=42, Lv25=72, Lv50=122
        gd = get_game_data()
        self.assertEqual(round(sc_hunt_base(1)), 24)
        self.assertEqual(round(sc_hunt_base(10)), 42)
        self.assertEqual(round(sc_hunt_base(25)), 72)
        self.assertEqual(round(sc_hunt_base(50)), 122)

        rng = random.Random(101)
        for lv, expected_sc in ((1, 24), (10, 42), (25, 72), (50, 122)):
            out = roll_hunt_loot(lv, rng, is_elite=False)
            self.assertEqual(out.raw_sc, expected_sc)

        # 3. Tỉ lệ Tinh Anh 8% (×3) -> EV mỗi lượt = 1.16× => 8 lượt ~223 / ~390 / ~668 / ~1132
        elite_p = float(gd.monsters_cfg["elite"]["spawn_chance"])
        elite_m = float(gd.economy["activities"]["hunt_elite"]["sc_mult"])
        ev_mult = (1.0 - elite_p) * 1.0 + elite_p * elite_m
        self.assertAlmostEqual(ev_mult, 1.16, places=4)
        self.assertEqual(round(sc_hunt_base(1) * 8 * ev_mult), 223)
        self.assertEqual(round(sc_hunt_base(10) * 8 * ev_mult), 390)
        self.assertEqual(round(sc_hunt_base(25) * 8 * ev_mult), 668)

        # 4. Đánh Yêu Vương khu (20 LL, ×8): Lv10=336, Lv50=976 (và Lv25 công thức 72*8=576)
        b10 = roll_boss_loot(10, random.Random(202), first_clear=False)
        b50 = roll_boss_loot(50, random.Random(202), first_clear=False)
        self.assertEqual(b10.raw_sc, 336)
        self.assertEqual(b50.raw_sc, 976)
        self.assertEqual(
            round(
                sc_hunt_base(25)
                * float(gd.economy["activities"]["zone_boss"]["sc_mult"])
            ),
            576,
        )

    def test_pure_vietnamese_slot_and_piece_names(self):
        """Tên 7 ô trang bị, đồ theo khu, Set và Unique chuyển sang tiếng Việt thuần."""
        from cogs.PvE.misc import SLOT_SELECT_CHOICES
        from cogs.PvE.phapbao import SLOT_CHOICES

        gd = get_game_data()
        expected_slots = {
            "weapon": "Vũ Khí Chính",
            "offhand": "Vũ Khí Phụ",
            "helmet": "Mũ",
            "armor": "Quần Áo",
            "boots": "Giày",
            "ring": "Nhẫn",
            "necklace": "Dây Chuyền",
        }
        for sid, expected_name in expected_slots.items():
            self.assertEqual(gd.slots[sid]["name"], expected_name)
            self.assertIn(expected_name, SLOT_CHOICES)
            self.assertIn(expected_name, SLOT_SELECT_CHOICES)

        # Không còn từ Hán-Việt cũ trong tên slot & tên bộ giáp khu vực
        for zone_map in gd.items_base["zone_armor_names"].values():
            for name in zone_map.values():
                for old_word in ("Quan ", "Bào ", "Hài ", "Giới Chỉ", "Bội "):
                    self.assertNotIn(old_word, name)

        for scfg in gd.sets.values():
            for name in scfg["piece_names"].values():
                self.assertTrue(
                    name.startswith(("Mũ ", "Áo ", "Giày ", "Dây Chuyền ")),
                    f"Tên mảnh Set chưa thuần Việt: {name}",
                )

    def test_inventory_and_equipment_interactive_ui_flow(self):
        """UI /phapbao kho, tab Trang Bị, xem chi tiết so sánh chỉ số, mặc/tháo, khóa và luyện hóa."""
        from cogs.PvE.character import CharacterProfileView
        from cogs.PvE.phapbao import PhapBaoInventoryView, PvePhapBao

        async def _run():
            self.pve_db.choose_initial_school(self.gid, self.uid, "kiem_tu")
            # Tạo thêm đồ vào kho để test lọc, so sánh, mặc/tháo & luyện hóa
            added_w = self.pve_db.admin_give_items(
                self.gid,
                self.uid,
                rarity="cam",
                slot="weapon",
                base_type="truong_kiem",
                ilv=20,
                enhance=3,
                seed=11,
            )[0]
            added_armor = self.pve_db.admin_give_items(
                self.gid, self.uid, rarity="tim", slot="armor", ilv=15, seed=12
            )[0]
            junk = self.pve_db.admin_give_items(
                self.gid, self.uid, rarity="pham", slot="boots", ilv=5, seed=13
            )[0]

            bot = MagicMock()
            cog = PvePhapBao(bot)
            cog.pve_db = self.pve_db

            # 1. /phapbao kho mở PhapBaoInventoryView chế độ kho
            inter_kho = _make_strict_disnake_interaction(self.gid, self.uid)
            await cog.kho.callback(cog, inter_kho, o=None, pham=None)
            view = inter_kho._sent_payloads[0]["view"]
            blocked = _make_strict_disnake_interaction(self.gid, self.uid)
            with (
                patch("cogs.PvE.phapbao.ensure_pve_access", return_value=False),
                patch.object(self.pve_db, "auto_equip_best") as equip,
            ):
                await view._on_auto_equip_best(blocked)
                equip.assert_not_called()
            with patch(
                "cogs.PvE.phapbao.record_and_gate_captcha", return_value=False
            ) as gate:
                await view._open_enhance_for_item(blocked, added_w["id"])
                gate.assert_awaited_once()
                blocked.send.assert_not_called()
            self.assertIsInstance(view, PhapBaoInventoryView)
            self.assertEqual(view.mode, "kho")

            # 2. Chọn xem món Vũ Khí Chính Cam -> hiện mục so sánh với món đang mặc
            inter_pick = _make_strict_disnake_interaction(self.gid, self.uid)
            inter_pick.values = [added_w["id"]]
            await view._on_item_pick(inter_pick)
            self.assertEqual(view.mode, "chitiet")
            detail_emb = inter_pick.response.edit_message.await_args.kwargs["embed"]
            self.assertTrue(
                any(
                    f.name == "So sánh với món đang mặc cùng ô"
                    for f in detail_emb.fields
                ),
                "Thiếu bảng so sánh chỉ số với món đang mặc",
            )

            # 3. Bấm Mặc Trang Bị ngay trên UI chi tiết -> Chiến Lực tăng & trang bị đổi sang món mới
            cp_before = view.char_state["stats"].combat_power
            inter_eq = _make_strict_disnake_interaction(self.gid, self.uid)
            await view._on_toggle_equip_selected(inter_eq)
            self.assertGreater(view.char_state["stats"].combat_power, cp_before)
            self.assertTrue(view._find_item(added_w["id"])["equipped"])

            # 4. Bấm Khóa Bảo Vệ -> item được khóa
            inter_lock = _make_strict_disnake_interaction(self.gid, self.uid)
            await view._on_toggle_lock_selected(inter_lock)
            self.assertTrue(view._find_item(added_w["id"])["locked"])

            # 5. Chuyển sang chế độ Trang Bị Đang Mặc (7 ô) và mặc nhanh Quần Áo
            inter_tb = _make_strict_disnake_interaction(self.gid, self.uid)
            await view._on_mode_trangbi(inter_tb)
            self.assertEqual(view.mode, "trangbi")
            inter_slot = _make_strict_disnake_interaction(self.gid, self.uid)
            inter_slot.values = ["armor"]
            await view._on_equip_slot_select(inter_slot)
            self.assertEqual(view.selected_slot, "armor")

            inter_qeq = _make_strict_disnake_interaction(self.gid, self.uid)
            inter_qeq.values = [added_armor["id"]]
            await view._on_quick_equip_select(inter_qeq)
            self.assertTrue(view._find_item(added_armor["id"])["equipped"])

            # 6. Tháo ô Quần Áo bằng nút Tháo Ô Này
            inter_un = _make_strict_disnake_interaction(self.gid, self.uid)
            await view._on_unequip_current_slot(inter_un)
            self.assertFalse(view._find_item(added_armor["id"])["equipped"])

            # 7. Luyện Hóa món rác có xác nhận ngay trong UI
            view.selected_item_id = junk["id"]
            view.mode = "chitiet"
            inter_req_dis = _make_strict_disnake_interaction(self.gid, self.uid)
            await view._on_request_dismantle(inter_req_dis)
            self.assertTrue(view.confirm_dismantle)
            inter_cfm_dis = _make_strict_disnake_interaction(self.gid, self.uid)
            confirm = view.children[0].callback
            view.selected_item_id = added_armor["id"]
            stale = _make_strict_disnake_interaction(self.gid, self.uid)
            await confirm(stale)
            stale.response.defer.assert_awaited_once()
            view.selected_item_id = junk["id"]
            await confirm(inter_cfm_dis)
            self.assertEqual(view.mode, "kho")
            self.assertIsNone(view._find_item(junk["id"]))

            # 8. Open the equipment tab through the unified inventory.
            for name in ("mac", "thao", "cuonghoa"):
                self.assertNotIn(name, cog.phapbao.children)
            inter_mac_ui = _make_strict_disnake_interaction(self.gid, self.uid)
            await cog.kho.callback(cog, inter_mac_ui, o=None, pham=None)
            mac_view = inter_mac_ui._sent_payloads[0]["view"]
            await mac_view._on_mode_trangbi(
                _make_strict_disnake_interaction(self.gid, self.uid)
            )
            self.assertIsInstance(mac_view, PhapBaoInventoryView)
            self.assertEqual(mac_view.mode, "trangbi")
            mac_view.stop()

            # 9. Nút "Kho & Mặc Đồ" trong /pve nhanvat mở được PhapBaoInventoryView
            char_st = self.pve_db.get_character_state(self.gid, self.uid)
            prof_view = CharacterProfileView(
                self.gid, _make_fake_member(self.uid), self.uid, char_st
            )
            inter_prof = _make_strict_disnake_interaction(self.gid, self.uid)
            inter_prof.client = bot
            with patch("cogs.PvE.character.get_pve_db", return_value=self.pve_db):
                await prof_view.equip_ui_btn.callback(inter_prof)
            opened_view = inter_prof._sent_payloads[0]["view"]
            self.assertIsInstance(opened_view, PhapBaoInventoryView)
            self.assertEqual(opened_view.mode, "trangbi")
            opened_view.stop()
            prof_view.stop()
            view.stop()

        asyncio.run(_run())

    def test_admin_adjusts_shared_shop_effect_across_stacks(self):
        code = "pve_dai_hoan_dan"
        self.pve_db.admin_give_resource(self.gid, self.uid, code, 2)
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            duplicate = conn.execute(
                "INSERT INTO shop_items (guild_id, name, price, effect_code, created_at) VALUES (?, 'Extra', 1, ?, 0)",
                (self.gid, code),
            )
            conn.execute(
                "INSERT INTO user_inventory (guild_id, user_id, item_id, quantity, acquired_at) VALUES (?, ?, ?, 3, 0)",
                (self.gid, self.uid, duplicate.lastrowid),
            )
        for delta, expected in ((1, 6), (-4, 2), (-9, 0)):
            state = self.pve_db.admin_give_resource(self.gid, self.uid, code, delta)
            self.assertEqual(state["value_after"], expected)
            self.assertEqual(state["shop_dai_hoan_dan"], expected)

    def test_expanded_pve_admin_give_commands_and_audit_logs(self):
        """Mở rộng /pve admin give (SC, Tu Vi, shop items, tầng, pity, kho) + giveitem/giveset/givechest/givetitle."""
        from cogs.PvE.misc import PveMisc

        async def _run():
            self.pve_db.choose_initial_school(self.gid, self.uid, "kiem_tu")
            target = _make_fake_member(self.uid, "AdminTarget")
            bot = MagicMock()
            misc_cog = PveMisc(bot)
            misc_cog.pve_db = self.pve_db

            with patch("cogs.PvE.misc.emit_log", new_callable=AsyncMock) as mock_log:
                # 1. /pve admin give cho SC, Tu Vi, tầng tháp, sức chứa kho, bảo hiểm Cam và vật phẩm Shop PvE
                for res_key, amt, expected_val in (
                    ("sc", 5000, 5000),
                    ("tu_vi", 12000, 12000),
                    ("tower_floor", 9, 10),
                    ("cam_pity", 55, 55),
                    ("inv_cap", 20, 80),
                    ("pve_dai_hoan_dan", 3, 3),
                    ("pve_thien_cong_phu", 4, 4),
                    ("pve_hoi_linh_dan", 2, 2),
                    ("pve_chuyen_tu_dan", 1, 1),
                ):
                    inter = _make_strict_disnake_interaction(self.gid, self.uid)
                    inter.author.guild_permissions = MagicMock(administrator=True)
                    await misc_cog.admin_give.callback(
                        misc_cog, inter, member=target, resource=res_key, amount=amt
                    )
                    inter.response.send_message.assert_awaited_once()
                    st = self.pve_db.get_character_state(self.gid, self.uid)
                    if res_key == "sc":
                        self.assertEqual(st["wallet_balance"], expected_val)
                    elif res_key == "tu_vi":
                        self.assertEqual(st["level_progress"].current_exp, expected_val)
                    elif res_key == "pve_dai_hoan_dan":
                        self.assertEqual(st["shop_dai_hoan_dan"], expected_val)
                    elif res_key == "pve_thien_cong_phu":
                        self.assertEqual(st["shop_thien_cong_phu"], expected_val)
                    elif res_key in ("pve_hoi_linh_dan", "pve_chuyen_tu_dan"):
                        self.assertEqual(
                            self.eco_db.count_inventory_by_effect(
                                self.gid, self.uid, res_key
                            ),
                            expected_val,
                        )
                    else:
                        self.assertEqual(st[res_key], expected_val)

                # 2. /pve admin giveitem (Unique Đỏ +15)
                inter_gi = _make_strict_disnake_interaction(self.gid, self.uid)
                inter_gi.author.guild_permissions = MagicMock(administrator=True)
                await misc_cog.admin_giveitem.callback(
                    misc_cog,
                    inter_gi,
                    member=target,
                    pham="do",
                    o=None,
                    ilv=50,
                    cuong_hoa=15,
                    so_luong=1,
                    unique="khai_thien_dao",
                    bo_set=None,
                    loai_vu_khi=None,
                )
                items_now = self.pve_db.list_items(self.gid, self.uid)
                mythics = [
                    it for it in items_now if it.get("unique_id") == "khai_thien_dao"
                ]
                self.assertEqual(len(mythics), 1)
                self.assertEqual(mythics[0]["enhance"], 15)
                self.assertEqual(mythics[0]["ilv"], 50)

                # 3. /pve admin giveset (trọn bộ 4 mảnh Viêm Ma +8)
                inter_gs = _make_strict_disnake_interaction(self.gid, self.uid)
                inter_gs.author.guild_permissions = MagicMock(administrator=True)
                await misc_cog.admin_giveset.callback(
                    misc_cog,
                    inter_gs,
                    member=target,
                    bo_set="viem_ma",
                    ilv=40,
                    cuong_hoa=8,
                )
                set_items = [
                    it
                    for it in self.pve_db.list_items(self.gid, self.uid)
                    if it.get("set_id") == "viem_ma"
                ]
                self.assertEqual(len(set_items), 4)
                self.assertEqual(
                    {it["slot"] for it in set_items},
                    {"helmet", "armor", "boots", "necklace"},
                )
                self.assertTrue(all(it["enhance"] == 8 for it in set_items))

                # 4. /pve admin givechest (Thiên Đạo Bảo Rương x2 -> lưu vào Túi PvE, chưa tự mở)
                bal_before_ch = self.pve_db.get_character_state(self.gid, self.uid)[
                    "wallet_balance"
                ]
                inter_gc = _make_strict_disnake_interaction(self.gid, self.uid)
                inter_gc.author.guild_permissions = MagicMock(administrator=True)
                await misc_cog.admin_givechest.callback(
                    misc_cog,
                    inter_gc,
                    member=target,
                    ruong="thien_dao",
                    so_luong=2,
                    cap_ruong=45,
                )
                inv_after_gc = self.pve_db.get_pve_inventory(self.gid, self.uid)
                self.assertEqual(inv_after_gc["chests_by_type"].get("thien_dao"), 2)
                self.assertEqual(inv_after_gc["wallet_balance"], bal_before_ch)
                # Khi người chơi khai ấn 2 rương từ Túi PvE -> cộng SC & Mảnh Thiên Đạo, rương về 0
                opened_ch = self.pve_db.open_stored_chests(
                    self.gid, self.uid, "thien_dao", 2, seed=42
                )
                self.assertEqual(opened_ch["opened_count"], 2)
                self.assertEqual(opened_ch["remaining_of_type"], 0)
                st_after_ch = self.pve_db.get_character_state(self.gid, self.uid)
                self.assertGreater(st_after_ch["wallet_balance"], bal_before_ch)
                self.assertGreaterEqual(st_after_ch["manh_thien_dao"], 2)

                # 5. /pve admin givetitle (Trao & Gỡ Đồ Long Giả)
                inter_gt = _make_strict_disnake_interaction(self.gid, self.uid)
                inter_gt.author.guild_permissions = MagicMock(administrator=True)
                await misc_cog.admin_givetitle.callback(
                    misc_cog,
                    inter_gt,
                    member=target,
                    danh_hieu="do_long_gia:0",
                    thao_tac="grant",
                )
                self.assertIn(
                    "do_long_gia",
                    self.pve_db.get_character_state(self.gid, self.uid)["titles"],
                )

                inter_gt2 = _make_strict_disnake_interaction(self.gid, self.uid)
                inter_gt2.author.guild_permissions = MagicMock(administrator=True)
                await misc_cog.admin_givetitle.callback(
                    misc_cog,
                    inter_gt2,
                    member=target,
                    danh_hieu="do_long_gia:0",
                    thao_tac="revoke",
                )
                self.assertNotIn(
                    "do_long_gia",
                    self.pve_db.get_character_state(self.gid, self.uid)["titles"],
                )

                actions_logged = {
                    c.kwargs.get("action") for c in mock_log.await_args_list
                }
                for act in (
                    "pve_admin_give",
                    "pve_admin_giveitem",
                    "pve_admin_giveset",
                    "pve_admin_givechest",
                    "pve_admin_givetitle",
                ):
                    self.assertIn(act, actions_logged)

        asyncio.run(_run())

    def test_auto_equip_marks_only_final_drop_in_same_slot(self):
        self.pve_db.choose_initial_school(self.gid, self.uid, "kiem_tu")
        self.pve_db.update_character_settings(self.gid, self.uid, auto_equip="on")
        now = int(time.time())
        weak = generate_item(1, "pham", random.Random(10), slot="ring", now_ts=now)
        strong = generate_item(50, "cam", random.Random(11), slot="ring", now_ts=now)
        gid, uid = str(self.gid), str(self.uid)
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            row = self.pve_db._ensure_character_locked(conn, gid, uid, now)
            kept, _, _ = self.pve_db._store_or_autodismantle_items_locked(
                conn, gid, uid, row, [weak, strong], now
            )
        for flag in ("equipped", "auto_equipped"):
            self.assertEqual([it["id"] for it in kept if it.get(flag)], [strong["id"]])

    def test_auto_equip_best_command_ui_and_on_drop_setting(self):
        """Tự động mặc đồ tối ưu (/phapbao tumac, nút UI, 1H+Phụ vs Song Thủ, Set, và tự mặc khi nhặt đồ)."""
        from cogs.PvE.hunt import _build_hunt_result_embed
        from cogs.PvE.misc import PveMisc
        from cogs.PvE.phapbao import PhapBaoInventoryView, PvePhapBao

        async def _run():
            self.pve_db.choose_initial_school(self.gid, self.uid, "kiem_tu")
            # Tạo nhiều đồ ở các ô khác nhau, gồm cả 1 tay yếu + phụ khí và Song Thủ mạnh hơn
            self.pve_db.admin_give_items(
                self.gid,
                self.uid,
                rarity="luc",
                slot="weapon",
                base_type="truong_kiem",
                ilv=5,
                seed=1,
            )
            self.pve_db.admin_give_items(
                self.gid,
                self.uid,
                rarity="luc",
                slot="offhand",
                base_type="ho_thuan",
                ilv=5,
                seed=2,
            )
            strong_2h = self.pve_db.admin_give_items(
                self.gid,
                self.uid,
                rarity="cam",
                slot="weapon",
                base_type="trong_kiem",
                ilv=30,
                enhance=8,
                seed=3,
            )[0]
            strong_armor = self.pve_db.admin_give_items(
                self.gid,
                self.uid,
                rarity="cam",
                slot="armor",
                ilv=28,
                enhance=5,
                seed=4,
            )[0]
            strong_boots = self.pve_db.admin_give_items(
                self.gid, self.uid, rarity="tim", slot="boots", ilv=25, seed=5
            )[0]
            self.pve_db.admin_give_items(
                self.gid, self.uid, rarity="pham", slot="armor", ilv=3, seed=6
            )

            bot = MagicMock()
            pb_cog = PvePhapBao(bot)
            pb_cog.pve_db = self.pve_db
            misc_cog = PveMisc(bot)
            misc_cog.pve_db = self.pve_db

            # 1. /phapbao tumac -> chọn Song Thủ Cam + Áo Cam + Giày Tím, không mặc Vũ Khí Phụ vì Song Thủ mạnh hơn
            inter_auto = _make_strict_disnake_interaction(self.gid, self.uid)
            await pb_cog.tumac.callback(pb_cog, inter_auto, uu_tien="combat_power")
            st1 = self.pve_db.get_character_state(self.gid, self.uid)
            eq_ids = {it["slot"]: it["id"] for it in st1["equipped"]}
            self.assertEqual(eq_ids.get("weapon"), strong_2h["id"])
            self.assertNotIn("offhand", eq_ids)
            self.assertEqual(eq_ids.get("armor"), strong_armor["id"])
            self.assertEqual(eq_ids.get("boots"), strong_boots["id"])

            # 2. Chạy lại /phapbao tumac lần 2 -> không thay đổi (idempotent)
            res_noop = self.pve_db.auto_equip_best(
                self.gid, self.uid, priority="combat_power"
            )
            self.assertFalse(res_noop["changed"])

            # 3. Thêm combo 1 tay Đỏ +15 + Vũ Khí Phụ Đỏ +15 -> Tự Động Mặc chuyển sang 1 Tay + Phụ Khí!
            mythic_1h = self.pve_db.admin_give_items(
                self.gid,
                self.uid,
                unique_id="hu_vo_song_kiem",
                ilv=50,
                enhance=15,
                seed=7,
            )[0]
            mythic_off = self.pve_db.admin_give_items(
                self.gid,
                self.uid,
                unique_id="tran_quoc_than_thuan",
                ilv=50,
                enhance=15,
                seed=8,
            )[0]

            # Test bấm nút Tự Động Mặc ngay trên PhapBaoInventoryView
            all_items = self.pve_db.list_items(self.gid, self.uid)
            view = PhapBaoInventoryView(
                bot,
                self.gid,
                _make_fake_member(self.uid),
                st1,
                all_items,
                mode="trangbi",
                pve_db=self.pve_db,
            )
            inter_btn = _make_strict_disnake_interaction(self.gid, self.uid)
            await view._on_auto_equip_best(inter_btn)
            eq_after_btn = {it["slot"]: it["id"] for it in view.char_state["equipped"]}
            self.assertEqual(eq_after_btn.get("weapon"), mythic_1h["id"])
            self.assertEqual(eq_after_btn.get("offhand"), mythic_off["id"])

            # 4. Bật chế độ "Tự mặc khi nhặt" bằng nút UI và qua /pve caidat
            inter_tog = _make_strict_disnake_interaction(self.gid, self.uid)
            await view._on_toggle_auto_equip_setting(inter_tog)
            self.assertEqual(view.char_state["settings"]["auto_equip"], "on")
            view.stop()

            # 5. Khi auto_equip = "on", nhặt được món mạnh hơn (hoặc vào ô trống) sẽ tự mặc và gắn cờ auto_equipped
            now = int(time.time())
            new_ring = generate_item(
                45, "cam", random.Random(99), slot="ring", now_ts=now
            )
            weak_armor = generate_item(
                1, "pham", random.Random(100), slot="armor", now_ts=now
            )
            with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
                char_row = self.pve_db._ensure_character_locked(
                    conn, str(self.gid), str(self.uid), now
                )
                kept, _, _ = self.pve_db._store_or_autodismantle_items_locked(
                    conn,
                    str(self.gid),
                    str(self.uid),
                    char_row,
                    [new_ring, weak_armor],
                    now,
                )
            by_id = {it["id"]: it for it in kept}
            self.assertTrue(by_id[new_ring["id"]].get("auto_equipped"))
            self.assertTrue(by_id[new_ring["id"]].get("equipped"))
            self.assertFalse(by_id[weak_armor["id"]].get("auto_equipped", False))
            self.assertFalse(by_id[weak_armor["id"]].get("equipped", False))

            # Kiểm tra Embed /pve sanyeu hiển thị nhãn [Đã tự mặc]
            hunt_emb = _build_hunt_result_embed(
                _make_fake_member(self.uid),
                {
                    "floor": 1,
                    "runs_executed": 1,
                    "wins": 1,
                    "encounters": [
                        {
                            "monster_name": "Hoang Lang",
                            "is_elite": False,
                            "won": True,
                            "turns": 2,
                            "hp_pct": 100.0,
                        }
                    ],
                    "last_hp_pct": 100.0,
                    "stamina_spent": 5,
                    "stamina_after": 115,
                    "refund_pct": 50,
                    "sc_gained": 24,
                    "balance_after": 24,
                    "tuvi_gained": 11,
                    "level_after": 1,
                    "stones_gained": 0,
                    "kept_items": [by_id[new_ring["id"]]],
                    "auto_dismantled": [],
                    "auto_dust": 0,
                    "unlocked_next_floor": False,
                    "new_tower_floor": 1,
                    "boss_gate_pending": False,
                },
            )
            drop_field = next(f for f in hunt_emb.fields if f.name == "Pháp Bảo rơi ra")
            self.assertIn("[Đã tự mặc]", drop_field.value)

            # 6. Tắt tự mặc qua /pve caidat tu_mac:off
            inter_cfg = _make_strict_disnake_interaction(self.gid, self.uid)
            await misc_cog.caidat.callback(
                misc_cog, inter_cfg, hien_thi=None, tu_luyen_hoa=None, tu_mac="off"
            )
            self.assertEqual(
                self.pve_db.get_character_state(self.gid, self.uid)["settings"][
                    "auto_equip"
                ],
                "off",
            )

        asyncio.run(_run())

    def test_boss_auto_ai_uses_dai_hoan_dan_and_respects_setting_and_ui_toggle(self):
        """AI Khiêu Chiến tự động dùng Đại Hoàn Đan nguyên tử trong DB, tôn trọng cài đặt & nút bật/tắt ngay trên BossBattleView."""
        from cogs.PvE.boss import BossBattleView, PveBoss, build_boss_battle_embed
        from cogs.PvE.misc import PveMisc

        async def _run():
            self.pve_db.choose_initial_school(self.gid, self.uid, "kiem_tu")
            self.pve_db.admin_give_resource(self.gid, self.uid, "tu_vi", 3500)
            self.pve_db.admin_give_resource(self.gid, self.uid, "tower_floor", 4)
            self.pve_db.admin_give_resource(self.gid, self.uid, "pve_dai_hoan_dan", 2)

            # Mặc định auto_use_items = "on"
            st0 = self.pve_db.get_character_state(self.gid, self.uid)
            self.assertEqual(st0["settings"]["auto_use_items"], "on")
            self.assertEqual(st0["shop_dai_hoan_dan"], 2)

            def _force_critical_state(session_id: str) -> dict:
                with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
                    row = conn.execute(
                        "SELECT state_json FROM pve_boss_sessions WHERE id = ?",
                        (session_id,),
                    ).fetchone()
                    st_dict = json.loads(row["state_json"])
                    st_dict["player"]["potions_left"] = 0
                    st_dict["player"]["cur_hp"] = max(
                        1, int(st_dict["player"]["max_hp"] * 0.20)
                    )
                    st_dict["player"]["weapon_cd"] = 2
                    st_dict["player"]["sig_cd"] = 2
                    st_dict["enemy"]["gauge"] = 950
                    st_dict["enemy"]["actions_taken"] = 1
                    st_dict["boss_charging"] = False
                    conn.execute(
                        "UPDATE pve_boss_sessions SET state_json = ? WHERE id = ?",
                        (json.dumps(st_dict, ensure_ascii=False), session_id),
                    )
                return self.pve_db.get_active_boss_session(self.gid, self.uid)

            # 1. auto_step (tương đương watchdog 60s) tự dùng Đại Hoàn Đan khi đang bật & trừ kho nguyên tử 2 -> 1
            sess1 = self.pve_db.start_or_resume_boss_session(
                self.gid, self.uid, floor=5, player_name="Tester", seed=42
            )
            self.assertTrue(sess1["auto_use_items"])
            sess1 = _force_critical_state(sess1["id"])
            step1 = self.pve_db.step_boss_session(
                self.gid, self.uid, sess1["id"], sess1["turn"], "auto_step"
            )
            self.assertTrue(step1["state"].player.big_potion_used)
            self.assertTrue(step1["auto_used_big_potion"])
            self.assertEqual(step1["shop_dai_hoan_dan"], 1)
            self.assertEqual(
                self.pve_db.get_character_state(self.gid, self.uid)[
                    "shop_dai_hoan_dan"
                ],
                1,
            )

            emb1 = build_boss_battle_embed("Tester", step1)
            self.assertIn("Đại Hoàn Đan: **0/1** *(đã dùng)*", emb1.description or "")
            self.assertIn("AI dùng đồ: **BẬT**", emb1.description or "")

            # Kết thúc phiên #1 bằng rút lui để thử phiên #2
            if step1["status"] == "active":
                self.pve_db.step_boss_session(
                    self.gid, self.uid, sess1["id"], step1["turn"], "flee"
                )

            # 2. Tắt AI dùng đồ bằng nút trên BossBattleView -> chạy "auto" tuyệt đối không trừ Đại Hoàn Đan
            self.pve_db.admin_give_resource(self.gid, self.uid, "stamina", 100)
            sess2 = self.pve_db.start_or_resume_boss_session(
                self.gid, self.uid, floor=5, player_name="Tester", seed=99
            )
            bot = MagicMock()
            boss_cog = PveBoss(bot)
            boss_cog.pve_db = self.pve_db
            author = _make_fake_member(self.uid, "Tester")
            view = BossBattleView(boss_cog, self.gid, author, sess2)
            inter_tog = _make_strict_disnake_interaction(self.gid, self.uid)
            await view._on_toggle_auto_use_items(inter_tog)
            self.assertFalse(view.sess["auto_use_items"])
            self.assertEqual(
                self.pve_db.get_character_state(self.gid, self.uid)["settings"][
                    "auto_use_items"
                ],
                "off",
            )
            view.stop()

            sess2 = _force_critical_state(sess2["id"])
            done2 = self.pve_db.step_boss_session(
                self.gid, self.uid, sess2["id"], sess2["turn"], "auto"
            )
            self.assertFalse(done2["state"].player.big_potion_used)
            self.assertFalse(done2["auto_used_big_potion"])
            self.assertEqual(done2["shop_dai_hoan_dan"], 1)

            # 3. Bật lại qua /pve caidat tu_dung_do:on -> chạy "auto" được phép tự dùng Đại Hoàn Đan (1 -> 0)
            misc_cog = PveMisc(bot)
            misc_cog.pve_db = self.pve_db
            inter_cfg = _make_strict_disnake_interaction(self.gid, self.uid)
            await misc_cog.caidat.callback(
                misc_cog,
                inter_cfg,
                hien_thi=None,
                tu_luyen_hoa=None,
                tu_mac=None,
                tu_dung_do="on",
            )
            self.assertEqual(
                self.pve_db.get_character_state(self.gid, self.uid)["settings"][
                    "auto_use_items"
                ],
                "on",
            )

            sess3 = self.pve_db.start_or_resume_boss_session(
                self.gid, self.uid, floor=5, player_name="Tester", seed=77
            )
            sess3 = _force_critical_state(sess3["id"])
            done3 = self.pve_db.step_boss_session(
                self.gid, self.uid, sess3["id"], sess3["turn"], "auto"
            )
            self.assertTrue(done3["state"].player.big_potion_used)
            self.assertTrue(done3["auto_used_big_potion"])
            self.assertEqual(done3["shop_dai_hoan_dan"], 0)
            self.assertEqual(
                self.pve_db.get_character_state(self.gid, self.uid)[
                    "shop_dai_hoan_dan"
                ],
                0,
            )

        asyncio.run(_run())

    def test_auto_equip_diff_shows_old_to_new_everywhere(self):
        """Tự động mặc (/phapbao tumac, nút UI, và tự mặc khi nhặt đồ) phải hiển thị rõ đổi từ món cũ sang món mới."""
        from cogs.PvE.boss import build_boss_battle_embed
        from cogs.PvE.hunt import _build_hunt_result_embed
        from cogs.PvE.phapbao import (
            PhapBaoInventoryView,
            PvePhapBao,
            QuickOpenEquipView,
        )
        from pve.items import get_item_display_name

        async def _run():
            st0 = self.pve_db.choose_initial_school(self.gid, self.uid, "kiem_tu")
            starter_weapon = st0["equipped"][0]
            starter_name = get_item_display_name(starter_weapon)

            better_weapon = self.pve_db.admin_give_items(
                self.gid,
                self.uid,
                rarity="cam",
                slot="weapon",
                base_type="truong_kiem",
                ilv=35,
                enhance=6,
                seed=101,
            )[0]
            better_name = get_item_display_name(better_weapon)
            offhand_it = self.pve_db.admin_give_items(
                self.gid,
                self.uid,
                rarity="tim",
                slot="offhand",
                base_type="ho_thuan",
                ilv=20,
                seed=102,
            )[0]
            offhand_name = get_item_display_name(offhand_it)

            bot = MagicMock()
            pb_cog = PvePhapBao(bot)
            pb_cog.pve_db = self.pve_db

            # 1. /phapbao tumac: hiển thị rõ món cũ -> món mới (starter -> better_weapon) và ô trống -> offhand
            inter_tm = _make_strict_disnake_interaction(self.gid, self.uid)
            await pb_cog.tumac.callback(pb_cog, inter_tm, uu_tien="combat_power")
            tm_emb = inter_tm._sent_payloads[0]["embed"]
            tm_desc = tm_emb.description or ""
            self.assertIn(starter_name, tm_desc)
            self.assertIn("→", tm_desc)
            self.assertIn(better_name, tm_desc)
            self.assertIn("(Trống)", tm_desc)
            self.assertIn(offhand_name, tm_desc)

            # 2. Bấm nút Tự Động Mặc trên PhapBaoInventoryView khi có vũ khí Song Thủ mạnh hơn -> hiện đổi vũ khí & tháo phụ khí
            strong_2h = self.pve_db.admin_give_items(
                self.gid,
                self.uid,
                rarity="cam",
                slot="weapon",
                base_type="trong_kiem",
                ilv=50,
                enhance=15,
                seed=103,
            )[0]
            strong_2h_name = get_item_display_name(strong_2h)
            st1 = self.pve_db.get_character_state(self.gid, self.uid)
            view = PhapBaoInventoryView(
                bot,
                self.gid,
                _make_fake_member(self.uid),
                st1,
                self.pve_db.list_items(self.gid, self.uid),
                mode="trangbi",
                pve_db=self.pve_db,
            )
            inter_btn = _make_strict_disnake_interaction(self.gid, self.uid)
            await view._on_auto_equip_best(inter_btn)
            self.assertIn(better_name, view.status_note or "")
            self.assertIn(strong_2h_name, view.status_note or "")
            self.assertIn(offhand_name, view.status_note or "")
            self.assertIn("Tháo", view.status_note or "")
            view.stop()

            # 3. Bấm nút QuickOpenEquipView.auto_equip_btn khi có Áo mạnh hơn -> status_note hiện đổi áo cũ -> áo mới
            weak_armor = self.pve_db.admin_give_items(
                self.gid, self.uid, rarity="luc", slot="armor", ilv=5, seed=104
            )[0]
            self.pve_db.equip_item(self.gid, self.uid, weak_armor["id"])
            strong_armor = self.pve_db.admin_give_items(
                self.gid, self.uid, rarity="cam", slot="armor", ilv=45, seed=105
            )[0]
            q_view = QuickOpenEquipView(
                bot, self.gid, _make_fake_member(self.uid), pve_db=self.pve_db
            )
            inter_q = _make_strict_disnake_interaction(self.gid, self.uid)
            await q_view.auto_equip_btn.callback(inter_q)
            edited_emb = inter_q.response.edit_message.await_args.kwargs["embed"]
            self.assertIn(
                get_item_display_name(weak_armor), edited_emb.description or ""
            )
            self.assertIn(
                get_item_display_name(strong_armor), edited_emb.description or ""
            )
            self.assertIn("→", edited_emb.description or "")
            q_view.stop()

            # 4. Tự mặc khi nhặt đồ (auto_equip = "on") ghi nhận auto_equipped_from và hiển thị old -> new trong Hunt & Boss embed
            self.pve_db.update_character_settings(self.gid, self.uid, auto_equip="on")
            old_ring = self.pve_db.admin_give_items(
                self.gid, self.uid, rarity="luc", slot="ring", ilv=5, seed=106
            )[0]
            self.pve_db.equip_item(self.gid, self.uid, old_ring["id"])
            now = int(time.time())
            new_ring = generate_item(
                48, "cam", random.Random(107), slot="ring", now_ts=now
            )
            with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
                char_row = self.pve_db._ensure_character_locked(
                    conn, str(self.gid), str(self.uid), now
                )
                kept, _, _ = self.pve_db._store_or_autodismantle_items_locked(
                    conn, str(self.gid), str(self.uid), char_row, [new_ring], now
                )
            self.assertTrue(kept[0].get("auto_equipped"))
            self.assertEqual(kept[0]["auto_equipped_from"]["id"], old_ring["id"])

            hunt_emb = _build_hunt_result_embed(
                _make_fake_member(self.uid),
                {
                    "floor": 1,
                    "runs_executed": 1,
                    "wins": 1,
                    "encounters": [
                        {
                            "monster_name": "Hoang Lang",
                            "is_elite": False,
                            "won": True,
                            "turns": 2,
                            "hp_pct": 100.0,
                        }
                    ],
                    "last_hp_pct": 100.0,
                    "stamina_spent": 5,
                    "stamina_after": 115,
                    "refund_pct": 50,
                    "sc_gained": 24,
                    "balance_after": 24,
                    "tuvi_gained": 11,
                    "level_after": 1,
                    "stones_gained": 0,
                    "kept_items": kept,
                    "auto_dismantled": [],
                    "auto_dust": 0,
                    "unlocked_next_floor": False,
                    "new_tower_floor": 1,
                    "boss_gate_pending": False,
                    "spawned_raid": None,
                },
            )
            drop_val = next(
                f.value for f in hunt_emb.fields if f.name == "Pháp Bảo rơi ra"
            )
            self.assertIn("[Đã tự mặc]", drop_val)
            self.assertIn(get_item_display_name(old_ring), drop_val)
            self.assertIn("→", drop_val)
            self.assertIn(get_item_display_name(new_ring), drop_val)

            # Kiểm tra Boss embed cũng hiển thị diff đổi từ món cũ -> món mới
            self.pve_db.admin_give_resource(self.gid, self.uid, "tower_floor", 4)
            sess = self.pve_db.start_or_resume_boss_session(
                self.gid, self.uid, floor=5, player_name="Tester", seed=108
            )
            sess["state"].status = "won"
            sess["settlement"] = {
                "won": True,
                "first_clear": False,
                "unlocked_next_floor": False,
                "new_tower_floor": 5,
                "tuvi_gained": 100,
                "sc_gained": 200,
                "stones_gained": 2,
                "shards_gained": 0,
                "kept_items": kept,
                "auto_dismantled": [],
                "cam_pity_after": 1,
            }
            boss_emb = build_boss_battle_embed("Tester", sess)
            boss_loot_val = next(
                f.value for f in boss_emb.fields if f.name == "Chiến Lợi Phẩm"
            )
            self.assertIn("[Đã tự mặc]", boss_loot_val)
            self.assertIn(get_item_display_name(old_ring), boss_loot_val)
            self.assertIn("→", boss_loot_val)

        asyncio.run(_run())

    def test_hunt_rare_raid_summon_and_channel_announcement(self):
        """Mỗi lượt /pve sanyeu có 0.5% (cấu hình) triệu hồi Hung Thú và gửi thông báo lên kênh raid; không spawn trùng khi đang có raid."""
        from cogs.PvE.hunt import PveHunt
        from cogs.PvE.raid import PveRaid

        self.assertAlmostEqual(
            float(config.DEFAULT_SETTINGS["PVE_CONFIG"]["hunt_raid_spawn_chance"]),
            0.5,
            places=4,
        )

        async def _run():
            self.pve_db.choose_initial_school(self.gid, self.uid, "kiem_tu")
            raid_ch = MagicMock(id=777888)
            raid_ch.send = AsyncMock(return_value=MagicMock(id=555666))

            bot = MagicMock()
            raid_cog = PveRaid(bot)
            raid_cog.pve_db = self.pve_db
            hunt_cog = PveHunt(bot)
            hunt_cog.pve_db = self.pve_db
            bot.get_cog.side_effect = lambda name: (
                raid_cog if name == "PveRaid" else None
            )
            bot.get_channel.side_effect = lambda cid: (
                raid_ch if int(cid) == 777888 else None
            )

            self._set_cfg_in_mem("PVE_CONFIG.raid_channel_id", 777888)
            self._set_cfg_in_mem("PVE_CONFIG.hunt_raid_spawn_chance", 100.0)

            inter1 = _make_strict_disnake_interaction(self.gid, self.uid)
            inter1.guild.get_channel.side_effect = lambda cid: (
                raid_ch if int(cid) == 777888 else None
            )

            with (
                patch(
                    "cogs.PvE.hunt.record_and_gate_captcha",
                    new_callable=AsyncMock,
                    return_value=True,
                ),
                patch("cogs.PvE.hunt.emit_log", new_callable=AsyncMock) as mock_log,
            ):
                await hunt_cog._execute_hunt_interaction(inter1, tang=1, so_lan=1)

            # Hung Thú đã được tạo trong DB và gắn với raid_ch
            ov = self.pve_db.get_current_raid_overview(self.gid)
            self.assertIsNotNone(ov)
            self.assertEqual(ov["raid"]["status"], "active")
            self.assertIn("-hunt-", ov["raid"]["raid_date"])
            self.assertEqual(str(ov["raid"]["channel_id"]), "777888")
            self.assertEqual(str(ov["raid"]["message_id"]), "555666")

            # Kênh raid đã nhận thông báo công khai kèm mention người triệu hồi + nút RaidPersistentView
            raid_ch.send.assert_awaited_once()
            send_kw = raid_ch.send.await_args.kwargs
            self.assertIn(inter1.author.mention, send_kw.get("content", ""))
            self.assertIsNotNone(send_kw.get("embed"))
            self.assertIsNotNone(send_kw.get("view"))

            # Embed kết quả Săn Yêu cũng báo Dị Tượng Hung Thú & nhắc kênh <#777888>
            hunt_emb = inter1._sent_payloads[0]["embed"]
            raid_field = next(
                (f for f in hunt_emb.fields if "Hung Thú" in f.name), None
            )
            self.assertIsNotNone(raid_field)
            self.assertIn("<#777888>", raid_field.value)
            self.assertTrue(
                any(
                    c.kwargs.get("action") == "pve_hunt_spawn_raid"
                    for c in mock_log.await_args_list
                )
            )

            # Săn tiếp khi Hung Thú vẫn đang active -> tuyệt đối không spawn trùng kỳ thứ 2!
            inter2 = _make_strict_disnake_interaction(self.gid, self.uid)
            inter2.guild.get_channel.side_effect = lambda cid: (
                raid_ch if int(cid) == 777888 else None
            )
            with (
                patch(
                    "cogs.PvE.hunt.record_and_gate_captcha",
                    new_callable=AsyncMock,
                    return_value=True,
                ),
                patch("cogs.PvE.hunt.emit_log", new_callable=AsyncMock),
            ):
                await hunt_cog._execute_hunt_interaction(inter2, tang=1, so_lan=2)

            self.assertEqual(
                raid_ch.send.await_count,
                1,
                "Không được spawn thêm Hung Thú khi đã có kỳ active",
            )
            with self.eco_db._lock, self.eco_db._connect(write=False) as conn:
                cnt = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM pve_raids WHERE guild_id = ?",
                        (str(self.gid),),
                    ).fetchone()[0]
                )
            self.assertEqual(cnt, 1)

        asyncio.run(_run())

    def test_pve_inventory_stored_chests_and_genshin_gacha_animation(self):
        """Túi PvE riêng (/pve tui), lưu Bảo Rương không tự mở (Hung Thú, Shop Cống Hiến, Admin) & animation Gacha hiện dần."""
        from cogs.PvE.character import CharacterProfileView
        from cogs.PvE.misc import PveMisc
        from cogs.PvE.raid import build_raid_settlement_embed
        from utils.pve_chest_ui import (
            ChestResultView,
            PveInventoryView,
            build_gacha_animation_frames,
            play_chest_gacha_open,
        )

        async def _run():
            self.pve_db.choose_initial_school(self.gid, self.uid, "kiem_tu")
            self.eco_db.add_cultivation_exp(self.gid, self.uid, 15_000)
            with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
                conn.execute(
                    "UPDATE user_cultivation SET realm_idx = 1 WHERE guild_id = ? AND user_id = ?",
                    (str(self.gid), str(self.uid)),
                )

            # 1. Chốt thưởng Hung Thú lưu Bảo Rương vào pve_chests thay vì tự mở ngay
            bal_before = self.eco_db.get_wallet(self.gid, self.uid)["balance"]
            items_before = len(self.pve_db.list_items(self.gid, self.uid))
            raid = self.pve_db.spawn_daily_raid_if_needed(
                self.gid, channel_id=555, force=True, seed=11
            )
            self.pve_db.attack_raid_boss(
                self.gid,
                self.uid,
                raid_id=raid["id"],
                raw_damage_override=raid["hp"],
                seed=12,
            )
            summary = self.pve_db.settle_raid_if_due(
                raid["id"], account_ages_days={str(self.uid): 30.0}, seed=13
            )
            self.assertIsNotNone(summary)
            self.assertTrue(summary["killed"])
            self.assertGreater(len(summary["payouts"][0]["chests_stored"]), 0)
            self.assertEqual(
                self.eco_db.get_wallet(self.gid, self.uid)["balance"], bal_before
            )
            self.assertEqual(
                len(self.pve_db.list_items(self.gid, self.uid)), items_before
            )

            settle_emb = await build_raid_settlement_embed(MagicMock(), None, summary)
            self.assertIn("/pve tui", settle_emb.description or "")

            # 2. Đổi Cam Bảo Rương (Chọn Ô) tại Shop Cống Hiến cũng lưu vào Túi PvE thay vì tự mở ngay
            self.pve_db.admin_give_resource(self.gid, self.uid, "cong_hien", 500)
            shop_buy = self.pve_db.buy_cong_hien_item(
                self.gid, self.uid, "cam_ruong_chon_o", chosen_slot="necklace"
            )
            self.assertIsNone(shop_buy["granted_item"])
            self.assertEqual(shop_buy["stored_chest"]["chest_id"], "cam_ruong_chon_o")
            self.assertEqual(shop_buy["stored_chest"]["chosen_slot"], "necklace")

            # 3. /pve tui hiển thị đủ Bảo Rương, Tài nguyên Lò Rèn & Đan dược Shop PvE
            self.pve_db.admin_give_resource(self.gid, self.uid, "pve_dai_hoan_dan", 2)
            bot = MagicMock()
            misc_cog = PveMisc(bot)
            misc_cog.pve_db = self.pve_db
            inter_tui = _make_strict_disnake_interaction(self.gid, self.uid)
            await misc_cog.pve_tui.callback(misc_cog, inter_tui, member=None)
            tui_view = inter_tui._sent_payloads[0]["view"]
            tui_emb = inter_tui._sent_payloads[0]["embed"]
            self.assertIsInstance(tui_view, PveInventoryView)
            self.assertIn("Bảo Rương Chưa Mở", tui_emb.fields[0].name)
            self.assertIn("Tài Nguyên Lò Rèn", tui_emb.fields[1].name)
            self.assertIn("Đan Dược & Phù Chú PvE", tui_emb.fields[2].name)
            tui_view.stop()

            # Nút "Túi PvE" trên CharacterProfileView hiện số rương chưa mở và mở được PveInventoryView
            char_st = self.pve_db.get_character_state(self.gid, self.uid)
            self.assertGreater(char_st["chests_total"], 0)
            prof_view = CharacterProfileView(
                self.gid, _make_fake_member(self.uid), self.uid, char_st
            )
            self.assertIn("rương", prof_view.pve_tui_btn.label)
            inter_prof = _make_strict_disnake_interaction(self.gid, self.uid)
            inter_prof.client = bot
            with patch("cogs.PvE.character.get_pve_db", return_value=self.pve_db):
                await prof_view.pve_tui_btn.callback(inter_prof)
            self.assertIsInstance(
                inter_prof._sent_payloads[0]["view"], PveInventoryView
            )
            inter_prof._sent_payloads[0]["view"].stop()
            prof_view.stop()

            # 4. Mở Cam Bảo Rương (Chọn Ô) bằng animation Gacha -> xác minh pha Tử Quang -> Kim Quang (5★) & đúng ô Dây Chuyền!
            inter_cam = _make_strict_disnake_interaction(self.gid, self.uid)
            inter_cam.edit_original_response = AsyncMock()
            res_cam = await play_chest_gacha_open(
                inter_cam,
                bot,
                self.gid,
                _make_fake_member(self.uid),
                "cam_ruong_chon_o",
                1,
                pve_db=self.pve_db,
                delay_sec=0.0,
                seed=2025,
            )
            self.assertIsNotNone(res_cam)
            self.assertEqual(res_cam["highest_rarity"], "cam")
            self.assertEqual(len(res_cam["kept_items"]), 1)
            self.assertEqual(res_cam["kept_items"][0]["slot"], "necklace")
            self.assertEqual(res_cam["kept_items"][0]["rarity"], "cam")

            # Khung đầu qua edit_message, các khung hiện dần + tổng kết qua edit_original_response
            inter_cam.response.edit_message.assert_awaited_once()
            self.assertIsNone(inter_cam.response.edit_message.await_args.kwargs["view"])
            self.assertGreaterEqual(inter_cam.edit_original_response.await_count, 4)
            frames_sent = [
                inter_cam.response.edit_message.await_args.kwargs["embed"]
            ] + [
                c.kwargs["embed"]
                for c in inter_cam.edit_original_response.await_args_list
            ]
            # Có pha tím (0x9B59B6) -> pha kim quang (0xF1C40F) -> khung lộ diện -> khung tổng kết kèm ChestResultView
            colors = [e.color.value for e in frames_sent]
            self.assertIn(0x9B59B6, colors)
            self.assertIn(0xF1C40F, colors)
            self.assertTrue(any("Lộ Diện" in (e.title or "") for e in frames_sent))
            final_view = inter_cam.edit_original_response.await_args_list[-1].kwargs[
                "view"
            ]
            self.assertIsInstance(final_view, ChestResultView)
            final_view.stop()

            # Mở lại Cam Bảo Rương khi đã hết -> báo lỗi, không mở trùng
            with self.assertRaises(PveError):
                self.pve_db.open_stored_chests(
                    self.gid, self.uid, "cam_ruong_chon_o", 1
                )

            # 5. Mở Kim Rương (từ Hung Thú) với auto_equip = "on" -> nhận SC, Huyền Thiết, Pháp Bảo & tự mặc kèm diff
            self.pve_db.update_character_settings(self.gid, self.uid, auto_equip="on")
            self.pve_db.admin_give_raid_chests(
                self.gid, self.uid, "kim", count=3, raid_level=45
            )
            inter_kim = _make_strict_disnake_interaction(self.gid, self.uid)
            inter_kim.edit_original_response = AsyncMock()
            with patch("utils.pve_chest_ui.emit_log", new_callable=AsyncMock):
                res_kim = await play_chest_gacha_open(
                    inter_kim,
                    bot,
                    self.gid,
                    _make_fake_member(self.uid),
                    "kim",
                    3,
                    pve_db=self.pve_db,
                    delay_sec=0.0,
                    seed=777,
                )
            self.assertEqual(res_kim["opened_count"], 3)
            self.assertGreater(res_kim["sc_gained"], 0)
            self.assertGreater(res_kim["stones_gained"], 0)
            self.assertGreaterEqual(len(res_kim["all_rolled_items"]), 3)
            frames_kim = build_gacha_animation_frames(
                _make_fake_member(self.uid), res_kim
            )
            self.assertGreaterEqual(len(frames_kim), 4)
            final_kim_view = inter_kim.edit_original_response.await_args_list[
                -1
            ].kwargs["view"]
            final_kim_view.stop()

            # 6. admin_reset_character phải dọn sạch cả pve_chests
            self.pve_db.admin_give_raid_chests(
                self.gid, self.uid, "dong", count=2, raid_level=10
            )
            self.assertGreater(
                self.pve_db.get_pve_inventory(self.gid, self.uid)["total_chests"], 0
            )
            self.pve_db.admin_reset_character(self.gid, self.uid)
            self.assertEqual(
                self.pve_db.get_pve_inventory(self.gid, self.uid)["total_chests"], 0
            )

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
