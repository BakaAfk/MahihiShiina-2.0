from __future__ import annotations

import asyncio
from copy import deepcopy
from html.parser import HTMLParser
import json
from pathlib import Path
import random
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, MagicMock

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


def _make_strict_disnake_interaction(guild_id: int = 999, user_id: int = 1001) -> MagicMock:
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
    inter.response.defer = AsyncMock(side_effect=lambda **kw: done_flag.update({"done": True}))
    inter.followup = MagicMock()
    inter.followup.send = AsyncMock(side_effect=_strict_send)
    inter.original_response = AsyncMock(return_value=MagicMock(id=8888, channel=inter.channel, edit=AsyncMock()))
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
        emb = build_character_profile_embed(member, char_state, detailed=True, requester=member)
        self.assertEqual(emb.color.value, int(realm["color"].lstrip("#"), 16))
        self.assertIn(realm["name"], emb.description or "")

        weapon = char_state["equipped"][0]
        item_emb = format_item_detail_embed(weapon, school_id="kiem_tu", requester=member)
        self.assertIn("Chủ Khí", item_emb.description or "")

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

        raid = self.pve_db.spawn_daily_raid_if_needed(self.gid, channel_id=555, force=True)
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            conn.execute("UPDATE pve_raids SET hp = 0, status = 'killed' WHERE id = ?", (raid["id"],))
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
        real_sess = self.pve_db.start_or_resume_boss_session(self.gid, self.uid, floor=5, player_name="TuSiTest")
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
        raid = self.pve_db.spawn_daily_raid_if_needed(self.gid, channel_id=555, force=True)
        self.pve_db.attack_raid_boss(self.gid, self.uid, raid_id=raid["id"], player_name="Tester")
        pids = self.pve_db.get_raid_participant_ids(raid["id"])
        self.assertEqual(pids, [str(self.uid)])

        raid_src = (REPO_ROOT / "cogs" / "PvE" / "raid.py").read_text(encoding="utf-8")
        self.assertNotIn("eco_db._lock", raid_src)
        self.assertNotIn("eco_db._connect", raid_src)

    # --- Blocker 4: Persistent View registered once & personal view timed ---

    def test_blocker4_raid_persistent_view_no_leak(self):
        from cogs.PvE.raid import PveRaid, RaidPersonalView, RaidPersistentView

        async def _run():
            self.pve_db.choose_initial_school(self.gid, self.uid, "kiem_tu")
            raid = self.pve_db.spawn_daily_raid_if_needed(self.gid, channel_id=555, force=True)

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
                self.assertIs(ch.send.call_args.kwargs["view"], raid_cog._persistent_view)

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
            sess = self.pve_db.start_or_resume_boss_session(self.gid, self.uid, floor=5, player_name="TuSiTest")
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
            self.assertTrue(view1.is_finished(), "View cũ phải được stop() khi mở lại /khieuchien")

            # Mô phỏng 65s đầu: chỉ đánh 1 lượt và giữ nguyên user_last_ts
            t0 = time.time() - 65.0
            boss_cog._active_views[sess["id"]] = (t0, t0, view2, msg)
            await boss_cog.afk_watchdog_loop.coro(boss_cog)
            if sess["id"] in boss_cog._active_views:
                self.assertEqual(boss_cog._active_views[sess["id"]][0], t0)
                # Mô phỏng đạt mốc >= 180s không thao tác người chơi -> phải kích hoạt full_auto kết thúc trận!
                t_old = time.time() - 190.0
                boss_cog._active_views[sess["id"]] = (t_old, time.time() - 65.0, view2, msg)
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

        res = self.pve_db.enhance_item(self.gid, self.uid, weapon["id"], use_ho_phu=True)
        self.assertFalse(res["outcome"].ho_phu_consumed)
        after = self.pve_db.get_character_state(self.gid, self.uid)
        self.assertEqual(after["ho_phu"], 5, "Hộ Phù tuyệt đối không được trừ ở cấp cường hóa dưới +13")

        async def _check_view():
            v = EnhanceConfirmView(MagicMock(), self.gid, _make_fake_member(self.uid), weapon["id"], False, True)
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
        raid = self.pve_db.spawn_daily_raid_if_needed(self.gid, channel_id=555, force=True)
        self.pve_db.attack_raid_boss(self.gid, self.uid, raid_id=raid["id"], player_name="NewAcc")
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            conn.execute("UPDATE pve_raids SET hp = 0, status = 'killed' WHERE id = ?", (raid["id"],))
        summary = self.pve_db.settle_raid_if_due(raid["id"], account_ages_days={str(self.uid): 0.0})
        self.assertIsNotNone(summary)
        self.assertTrue(summary["payouts"][0]["reward"].eligible)

        # Web Admin index.html kiểm tra toàn bộ khóa PVE_CONFIG + CULTIVATION_CONFIG.hunt_event_chance + reset option
        html_text = (REPO_ROOT / "dashboard" / "static" / "admin" / "index.html").read_text(encoding="utf-8")
        parser = _AdminHtmlInspector()
        parser.feed(html_text)
        expected_pve_scalars = {
            f"PVE_CONFIG.{k}"
            for k in config.DEFAULT_SETTINGS["PVE_CONFIG"]
            if k != "allowed_channel_ids"
        }
        missing = sorted(expected_pve_scalars - parser.cfg_paths)
        self.assertEqual(missing, [], f"Thiếu ô cấu hình PVE_CONFIG trong index.html: {missing}")
        self.assertIn("pveAllowedChannelsPicker", parser.element_ids)
        self.assertIn("CULTIVATION_CONFIG.hunt_event_chance", parser.cfg_paths)
        self.assertIn("PVE_CONFIG", parser.reset_options)

        js_text = (REPO_ROOT / "dashboard" / "static" / "admin" / "admin.js").read_text(encoding="utf-8")
        self.assertIn("pve_tower:", js_text)
        self.assertIn("PVE_CONFIG.allowed_channel_ids", js_text)

        srv_src = (REPO_ROOT / "cogs" / "Utils" / "server_config.py").read_text(encoding="utf-8")
        self.assertIn("PVE_CONFIG.raid_channel_id", srv_src)
        self.assertIn("PVE_SETTING_CHOICES", srv_src)
        self.assertIn("config_pve", srv_src)
        self.assertIn('"PVE_CONFIG"', srv_src)

    # --- Section 3: Cooldowns cross-midnight, soft-overcap, force-spawn duplicate guard, captcha hardening ---

    def test_section3_cooldowns_cross_midnight_and_duplicate_spawn_guard(self):
        self.pve_db.choose_initial_school(self.gid, self.uid, "kiem_tu")
        raid = self.pve_db.spawn_daily_raid_if_needed(self.gid, channel_id=555, force=True)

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
                self.pve_db._insert_item_locked(conn, str(self.gid), str(self.uid), it, now)
            cam_item = generate_item(35, "cam", rng, now_ts=now)
            char_row = self.pve_db._ensure_character_locked(conn, str(self.gid), str(self.uid), now)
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
        self.assertEqual(len(kept), 1, "Đồ Cam/Đỏ từ Rương Hung Thú phải vượt trần mềm thay vì bị hủy mất")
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
        for fname in ("schools.json", "sets.json", "zones.json", "bosses.json", "raids.json"):
            data = json.loads((REPO_ROOT / "game_data" / "pve" / fname).read_text(encoding="utf-8"))
            self.assertNotIn('"emoji": "⚔', json.dumps(data, ensure_ascii=False))
            for k, v in data.items():
                if isinstance(v, dict) and "emoji" in v:
                    self.assertEqual(v["emoji"], "", f"{fname}:{k} vẫn còn emoji trang trí")


if __name__ == "__main__":
    unittest.main()
