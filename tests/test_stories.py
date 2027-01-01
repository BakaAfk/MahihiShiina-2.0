"""Comprehensive tests for the ORV Story System (/story): config, data/math, DB, buffs, admin parity, and cogs."""

from __future__ import annotations

import ast
import asyncio
import random
import tempfile
import time
import types
import unittest
from copy import deepcopy
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import AsyncMock, patch

import disnake
from disnake.ext import commands

import config
from cogs.Casino.casino_pve import BlackjackView, CasinoPvE, MinesView
from cogs.Casino.game_logic import Card
from cogs.Casino.taixiu_live import TaiXiuLive
from cogs.Economy.cooldowns import CooldownCommands
from cogs.Economy.economy import EconomyCommands
from cogs.Economy.shop import ShopCommands
from cogs.Economy.stories import (
    StoryCommands,
    build_story_unlock_embeds,
    format_story_pve_note,
)
from cogs.Utils.help import _collect_categories
from utils.economy_db import (
    VN_TZ,
    EconomyDB,
    command_cooldown_seconds,
    compute_effective_cooldown,
)
from utils.story_data import (
    LIE_EATER_ELIGIBLE_GAMES,
    STORY_DEFS,
    STORY_ORDER,
    compute_story_modifiers,
    format_story_effect,
    get_tier_info,
    resolve_story_tier,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def _make_member(
    user_id: int, display_name: str, *, guild=None
) -> types.SimpleNamespace:
    return types.SimpleNamespace(
        id=user_id,
        bot=False,
        display_name=display_name,
        name=display_name,
        mention=f"<@{user_id}>",
        display_avatar=types.SimpleNamespace(url=f"https://example.com/{user_id}.png"),
        guild=guild,
        roles=[],
    )


def _make_inter(author, guild, channel=None):
    sent: list[dict] = []
    edited: list[dict] = []
    orig_edits: list[dict] = []
    orig_msg = types.SimpleNamespace(
        id=999001,
        edit=AsyncMock(side_effect=lambda **kw: orig_edits.append(kw)),
    )
    ch = channel or types.SimpleNamespace(
        id=5001,
        parent_id=None,
        send=AsyncMock(),
    )
    inter = types.SimpleNamespace(
        guild=guild,
        channel=ch,
        author=author,
        message=orig_msg,
        response=types.SimpleNamespace(
            is_done=lambda: False,
            send_message=AsyncMock(
                side_effect=lambda *a, **kw: sent.append({"args": a, **kw})
            ),
            edit_message=AsyncMock(
                side_effect=lambda *a, **kw: edited.append({"args": a, **kw})
            ),
        ),
        followup=types.SimpleNamespace(
            send=AsyncMock(side_effect=lambda *a, **kw: sent.append({"args": a, **kw})),
        ),
        original_message=AsyncMock(return_value=orig_msg),
    )
    return inter, sent, edited, orig_edits


class _FixedRng(random.Random):
    def __init__(self, value: float):
        super().__init__(0)
        self._value = float(value)

    def random(self) -> float:
        return self._value


class _StoryInputParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.story_inputs: dict[str, dict[str, str]] = {}
        self.reset_options: set[str] = set()
        self._in_reset_select = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]):
        attr_map = {k: (v or "") for k, v in attrs}
        if tag == "select" and attr_map.get("id") == "resetSectionSelect":
            self._in_reset_select = True
        elif tag == "option" and self._in_reset_select:
            if attr_map.get("value"):
                self.reset_options.add(attr_map["value"])
        elif tag == "input":
            data_path = attr_map.get("data-path", "")
            if data_path.startswith("STORY_CONFIG."):
                self.story_inputs[data_path] = attr_map

    def handle_endtag(self, tag: str):
        if tag == "select" and self._in_reset_select:
            self._in_reset_select = False


class _StoryBaseTestCase(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmpdir.name)
        self._orig_cfg_file = config.CONFIG_FILE
        self._orig_runtime = deepcopy(config.RUNTIME_SETTINGS)
        config.CONFIG_FILE = self.tmp / "server_config.json"
        config.reset_setting()
        self.db = EconomyDB(self.tmp / "economy_stories.db")
        self.gid = 7070

    def tearDown(self):
        config.CONFIG_FILE = self._orig_cfg_file
        config.RUNTIME_SETTINGS.clear()
        config.RUNTIME_SETTINGS.update(self._orig_runtime)
        config._sync_globals()
        self._tmpdir.cleanup()

    def _unlock_story_direct(self, user_id: int, story_id: str, tier: int) -> None:
        now = int(time.time())
        with self.db._lock, self.db._connect(write=True) as conn:
            conn.execute(
                """
                INSERT INTO user_stories (guild_id, user_id, story_id, tier, unlocked_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(guild_id, user_id, story_id)
                DO UPDATE SET tier = excluded.tier, updated_at = excluded.updated_at
                """,
                (str(self.gid), str(user_id), story_id, int(tier), now, now),
            )


class TestStoryConfigAndAdminParity(_StoryBaseTestCase):
    def test_story_data_is_pure_and_tier_names_exact(self):
        src = (REPO_ROOT / "utils" / "story_data.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertFalse(
                        alias.name.startswith("disnake"),
                        "utils/story_data.py must not import disnake",
                    )
            elif isinstance(node, ast.ImportFrom):
                self.assertFalse(
                    (node.module or "").startswith("disnake"),
                    "utils/story_data.py must not import disnake",
                )

        expected_labels = {
            1: "Lịch Sử",
            2: "Huyền Thoại",
            3: "Bán Thần Thoại",
            4: "Thần Thoại",
            5: "Tier ???",
        }
        for tier_num, label in expected_labels.items():
            info = get_tier_info(tier_num)
            self.assertEqual(info["label"], label)
            self.assertEqual(info["tag"], f"[{label}]")

        self.assertEqual(
            list(STORY_ORDER),
            [
                "sages_eye",
                "industrial_revolution",
                "absolute_strength",
                "mystic_punch",
                "lie_eater",
                "divine_time",
                "war_master",
                "world_shock",
                "king_of_paths",
                "beast_call",
                "unbroken_vow",
                "rally_banner",
                "star_abyss",
                "great_fortune",
            ],
        )
        self.assertEqual(set(STORY_DEFS.keys()), set(STORY_ORDER))
        self.assertEqual(
            set(LIE_EATER_ELIGIBLE_GAMES),
            {"coinflip", "dice", "taixiu_pve", "blackjack"},
        )

    def test_story_config_defaults_validation_and_invariants(self):
        self.assertIn("stories", config.DEFAULT_SETTINGS["FEATURE_FLAGS"])
        self.assertTrue(config.DEFAULT_SETTINGS["FEATURE_FLAGS"]["stories"])
        self.assertEqual(
            config.CONFIG_VALIDATION_RULES.get("FEATURE_FLAGS.stories"),
            {"type": "bool"},
        )

        story_defaults = config.DEFAULT_SETTINGS["STORY_CONFIG"]
        self.assertEqual(len(story_defaults), 56)
        for key, default_val in story_defaults.items():
            path = f"STORY_CONFIG.{key}"
            self.assertIn(
                path,
                config.CONFIG_VALIDATION_RULES,
                f"Missing validation rule for {path}",
            )
            rule = config.CONFIG_VALIDATION_RULES[path]
            self.assertEqual(rule["type"], "int")
            self.assertGreaterEqual(
                default_val, rule["min"], f"Default for {path} below min"
            )
            self.assertLessEqual(
                default_val, rule["max"], f"Default for {path} above max"
            )

        # Out of range rejected
        with self.assertRaises(ValueError):
            config.update_config_patch({"STORY_CONFIG.mines_k_t4": 9})
        with self.assertRaises(ValueError):
            config.update_config_patch({"STORY_CONFIG.lie_eater_window_size": 10})
        with self.assertRaises(ValueError):
            config.update_config_patch({"STORY_CONFIG.work_cd_min_sec": 30})
        with self.assertRaises(ValueError):
            config.update_config_patch({"STORY_CONFIG.lie_eater_wr_t1": 39})

        # Cross-field monotonic invariants (t1 <= t2 <= t3 <= t4, t2 <= t4)
        invariant_violations = [
            {"STORY_CONFIG.mines_k_t1": 5, "STORY_CONFIG.mines_k_t2": 4},
            {"STORY_CONFIG.work_daily_t2": 35, "STORY_CONFIG.work_daily_t3": 30},
            {"STORY_CONFIG.bj_nbj_streak_t2": 4, "STORY_CONFIG.bj_nbj_streak_t4": 3},
            {
                "STORY_CONFIG.work_high_roll_streak_t3": 7,
                "STORY_CONFIG.work_high_roll_streak_t4": 6,
            },
            {"STORY_CONFIG.lie_eater_wr_t1": 60, "STORY_CONFIG.lie_eater_wr_t2": 55},
            {"STORY_CONFIG.pve_win_pct_t2": 30, "STORY_CONFIG.pve_win_pct_t3": 20},
            {
                "STORY_CONFIG.pve_win_cap_t3": 12000,
                "STORY_CONFIG.pve_win_cap_t4": 10000,
            },
            {
                "STORY_CONFIG.work_bonus_pct_t1": 25,
                "STORY_CONFIG.work_bonus_pct_t2": 20,
            },
            {
                "STORY_CONFIG.bj_cashback_pct_t2": 20,
                "STORY_CONFIG.bj_cashback_pct_t4": 15,
            },
            {
                "STORY_CONFIG.bj_cashback_cap_t2": 5000,
                "STORY_CONFIG.bj_cashback_cap_t4": 4000,
            },
            {
                "STORY_CONFIG.work_cd_flat_min_t2": 7,
                "STORY_CONFIG.work_cd_flat_min_t3": 6,
            },
            {
                "STORY_CONFIG.lie_eater_save_pct_t3": 30,
                "STORY_CONFIG.lie_eater_save_pct_t4": 25,
            },
            {
                "STORY_CONFIG.lie_eater_save_cap_t1": 4000,
                "STORY_CONFIG.lie_eater_save_cap_t2": 3500,
            },
            {
                "STORY_CONFIG.daily_casino_cap_t3": 120000,
                "STORY_CONFIG.daily_casino_cap_t4": 100000,
            },
        ]
        for bad_patch in invariant_violations:
            with self.subTest(bad_patch=bad_patch):
                with self.assertRaises(ValueError):
                    config.update_config_patch(bad_patch)

    def test_html_admin_story_config_100_percent_parity(self):
        html_text = (
            REPO_ROOT / "dashboard" / "static" / "admin" / "index.html"
        ).read_text(encoding="utf-8")
        parser = _StoryInputParser()
        parser.feed(html_text)

        expected_paths = {
            f"STORY_CONFIG.{k}" for k in config.DEFAULT_SETTINGS["STORY_CONFIG"]
        }
        actual_paths = set(parser.story_inputs.keys())

        missing = sorted(expected_paths - actual_paths)
        extra = sorted(actual_paths - expected_paths)
        self.assertEqual(
            missing, [], f"Missing STORY_CONFIG inputs in index.html: {missing}"
        )
        self.assertEqual(
            extra, [], f"Unexpected STORY_CONFIG inputs in index.html: {extra}"
        )

        for path in sorted(expected_paths):
            rule = config.CONFIG_VALIDATION_RULES[path]
            attrs = parser.story_inputs[path]
            self.assertEqual(
                attrs.get("data-kind"), "int", f"{path} must have data-kind='int'"
            )
            self.assertIn("min", attrs, f"{path} missing min attribute in index.html")
            self.assertIn("max", attrs, f"{path} missing max attribute in index.html")
            self.assertEqual(
                int(attrs["min"]),
                int(rule["min"]),
                f"{path} min mismatch with config.py",
            )
            self.assertEqual(
                int(attrs["max"]),
                int(rule["max"]),
                f"{path} max mismatch with config.py",
            )

        self.assertIn("STORY_CONFIG", parser.reset_options)

        admin_js = (
            REPO_ROOT / "dashboard" / "static" / "admin" / "admin.js"
        ).read_text(encoding="utf-8")
        self.assertRegex(admin_js, r"stories\s*:\s*['\"]")

    def test_help_and_server_config_and_casino_user_decisions_preserved(self):
        # /help maps StoryCommands -> Economy & Shop
        with patch("cogs.Economy.stories.get_economy_db", return_value=self.db):
            story_cog = StoryCommands(bot=types.SimpleNamespace())
        fake_bot = types.SimpleNamespace(cogs={"StoryCommands": story_cog})
        categories = _collect_categories(fake_bot)
        self.assertIn("Economy & Shop", categories)
        self.assertIn(
            "story", [cmd.qualified_name for cmd in categories["Economy & Shop"]]
        )

        # /config reset includes STORY_CONFIG
        srv_src = (REPO_ROOT / "cogs" / "Utils" / "server_config.py").read_text(
            encoding="utf-8"
        )
        self.assertIn("STORY_CONFIG", srv_src)

        # Mines bomb limit MUST remain ge=2, le=12
        mines_src = (REPO_ROOT / "cogs" / "Casino" / "casino_pve.py").read_text(
            encoding="utf-8"
        )
        self.assertRegex(
            mines_src,
            r"bombs:\s*int\s*=\s*commands\.Param\(\s*default=3\s*,\s*ge=2\s*,\s*le=12",
        )


class TestStoryDataAndModifiers(_StoryBaseTestCase):
    def test_tier_replacement_not_additive_and_dynamic_config(self):
        cfg = deepcopy(config.DEFAULT_SETTINGS["STORY_CONFIG"])

        # Tier 2 replaces Tier 1 (12%, NOT 5% + 12%)
        mods_t2 = compute_story_modifiers({"sages_eye": 2}, cfg)
        self.assertEqual(mods_t2["pve_win_profit_pct"], 12)
        self.assertEqual(mods_t2["pve_win_cap"], 2500)
        self.assertEqual(mods_t2["daily_casino_bonus_cap"], 30000)
        self.assertEqual(mods_t2["highest_tier"], 2)
        self.assertEqual(mods_t2["highest_tier_label"], "Huyền Thoại")
        self.assertEqual(mods_t2["total_score"], 3)
        self.assertEqual(mods_t2["unlocked_count"], 1)

        # Upgrading sages_eye to T4 replaces T2, raises daily cap to T4 (100,000)
        mods_multi = compute_story_modifiers(
            {
                "sages_eye": 4,
                "industrial_revolution": 1,
                "absolute_strength": 2,
                "mystic_punch": 3,
                "lie_eater": 2,
            },
            cfg,
        )
        self.assertEqual(mods_multi["pve_win_profit_pct"], 35)
        self.assertEqual(mods_multi["pve_win_cap"], 10000)
        self.assertEqual(mods_multi["work_reward_pct"], 10)
        self.assertEqual(mods_multi["pve_cashback_pct"], 8)
        self.assertEqual(mods_multi["pve_cashback_cap"], 2000)
        self.assertEqual(mods_multi["work_cd_reduce_min"], 6)
        self.assertEqual(mods_multi["work_cd_reduce_sec"], 360)
        self.assertEqual(mods_multi["pve_save_chance_pct"], 12)
        self.assertEqual(mods_multi["pve_save_cap"], 3500)
        self.assertEqual(mods_multi["daily_casino_bonus_cap"], 100000)
        self.assertEqual(mods_multi["highest_tier"], 4)
        self.assertEqual(mods_multi["highest_tier_label"], "Thần Thoại")
        # Scores: 10 + 1 + 3 + 6 + 3 = 23
        self.assertEqual(mods_multi["total_score"], 23)
        self.assertEqual(mods_multi["unlocked_count"], 5)

        # Dynamic config change reflects immediately without hardcoded values
        cfg["pve_win_pct_t4"] = 50
        cfg["daily_casino_cap_t4"] = 250000
        mods_dyn = compute_story_modifiers({"sages_eye": 4}, cfg)
        self.assertEqual(mods_dyn["pve_win_profit_pct"], 50)
        self.assertEqual(mods_dyn["daily_casino_bonus_cap"], 250000)

        # Format effect reflects dynamic cfg
        eff_txt = format_story_effect("sages_eye", 4, cfg)
        self.assertIn("50", eff_txt)

    def test_resolve_story_tier_and_cooldown_math(self):
        cfg = deepcopy(config.DEFAULT_SETTINGS["STORY_CONFIG"])
        self.assertEqual(resolve_story_tier("sages_eye", 1, cfg), 0)
        self.assertEqual(resolve_story_tier("sages_eye", 2, cfg), 1)
        self.assertEqual(resolve_story_tier("sages_eye", 3, cfg), 1)
        self.assertEqual(resolve_story_tier("sages_eye", 4, cfg), 2)
        self.assertEqual(resolve_story_tier("sages_eye", 5, cfg), 2)
        self.assertEqual(resolve_story_tier("sages_eye", 6, cfg), 3)
        self.assertEqual(resolve_story_tier("sages_eye", 7, cfg), 3)
        self.assertEqual(resolve_story_tier("sages_eye", 8, cfg), 4)

        # Absolute strength only tiers 2 and 4
        self.assertEqual(resolve_story_tier("absolute_strength", 1, cfg), 0)
        self.assertEqual(resolve_story_tier("absolute_strength", 2, cfg), 2)
        self.assertEqual(resolve_story_tier("absolute_strength", 3, cfg), 4)

        # Flat subtraction BEFORE % reduction, floored at work_cd_min_sec (600)
        # (1800 - 480) * (1 - 0.18) = 1320 * 0.82 = 1082.4 -> 1082
        self.assertEqual(
            compute_effective_cooldown(1800, 18, flat_reduce_sec=480, min_sec=600),
            1082,
        )
        # Floor clamp: (1800 - 480) * (1 - 0.60) = 528 -> clamped to 600
        self.assertEqual(
            compute_effective_cooldown(1800, 60, flat_reduce_sec=480, min_sec=600),
            600,
        )
        # command_cooldown_seconds respects dynamic STORY_CONFIG.work_cd_min_sec
        story_mods = compute_story_modifiers({"mystic_punch": 4}, cfg)
        self.assertEqual(
            command_cooldown_seconds(
                "work", {"work_cd_reduce_pct": 18}, story_mods=story_mods
            ),
            1082,
        )
        config.update_config_patch({"STORY_CONFIG.work_cd_min_sec": 1200})
        self.assertEqual(
            command_cooldown_seconds(
                "work", {"work_cd_reduce_pct": 18}, story_mods=story_mods
            ),
            1200,
        )
        # Non-work commands unaffected by story work_cd_reduce_sec
        self.assertEqual(
            command_cooldown_seconds(
                "rob", {"rob_cd_reduce_pct": 0}, story_mods=story_mods
            ),
            7200,
        )


class TestStoryUnlocksAndProgress(_StoryBaseTestCase):
    def _play_mines_clear(
        self, uid: int, *, bet: int, bombs: int, cleared_all: bool = True
    ):
        self.db.credit(self.gid, uid, max(bet, 1000))
        placed = self.db.place_pve_bet(self.gid, uid, "mines", bet)
        return self.db.settle_pve_match(
            self.gid,
            uid,
            placed["match_id"],
            "mines",
            total_wagered=bet,
            payout=bet * 2 if cleared_all else 0,
            won=cleared_all,
            details={
                "bombs": bombs,
                "revealed": (16 - bombs) if cleared_all else 1,
                "cleared_all": cleared_all,
            },
        )

    def test_sages_eye_mines_k_eff_odd_symmetric_min_bet_skip_and_non_downgrade(self):
        # Verify k_eff = min(bombs, 16 - bombs) for all counts 2..12 including odd & symmetric
        expected_tiers = {
            2: (2, 1),  # k_eff=2 -> T1
            3: (3, 1),  # odd k_eff=3 -> T1
            4: (4, 2),  # sym k_eff=4 -> T2
            5: (5, 2),  # odd k_eff=5 -> T2
            6: (6, 3),  # sym k_eff=6 -> T3
            7: (7, 3),  # odd k_eff=7 -> T3
            8: (8, 4),  # max k_eff=8 -> T4
            9: (7, 3),  # odd k_eff=7 -> T3
            10: (6, 3),  # sym k_eff=6 -> T3
            11: (5, 2),  # odd k_eff=5 -> T2
            12: (4, 2),  # sym k_eff=4 -> T2
        }
        for bombs, (exp_keff, exp_tier) in expected_tiers.items():
            uid = 1000 + bombs
            res = self._play_mines_clear(uid, bet=100, bombs=bombs, cleared_all=True)
            unlocks = res["story_unlocks"]
            self.assertEqual(len(unlocks), 1, f"bombs={bombs} should unlock sages_eye")
            self.assertEqual(unlocks[0]["story_id"], "sages_eye")
            self.assertEqual(
                unlocks[0]["new_tier"], exp_tier, f"bombs={bombs} expected T{exp_tier}"
            )
            prof = self.db.get_user_story_profile(self.gid, uid)
            self.assertEqual(prof["best_mines_k_eff"], exp_keff)

        # min_bet_mines filter (bet=99 < 100) must NOT unlock
        uid_low = 1100
        res_low = self._play_mines_clear(uid_low, bet=99, bombs=8, cleared_all=True)
        self.assertEqual(res_low["story_unlocks"], [])
        self.assertEqual(
            self.db.get_story_modifiers(self.gid, uid_low)["unlocked_count"], 0
        )

        # cleared_all=False must NOT unlock even with bombs=8 & bet=500
        uid_partial = 1101
        res_partial = self._play_mines_clear(
            uid_partial, bet=500, bombs=8, cleared_all=False
        )
        self.assertEqual(res_partial["story_unlocks"], [])

        # Tier skipping (0 -> T2 -> T4) & monotonic non-downgrade (clearing 2 bombs stays T4)
        uid_prog = 1102
        r1 = self._play_mines_clear(
            uid_prog, bet=200, bombs=12, cleared_all=True
        )  # k_eff=4 -> T2
        self.assertEqual(r1["story_unlocks"][0]["old_tier"], 0)
        self.assertEqual(r1["story_unlocks"][0]["new_tier"], 2)
        self.assertFalse(r1["story_unlocks"][0]["is_upgrade"])

        r2 = self._play_mines_clear(
            uid_prog, bet=200, bombs=8, cleared_all=True
        )  # k_eff=8 -> T4
        self.assertEqual(r2["story_unlocks"][0]["old_tier"], 2)
        self.assertEqual(r2["story_unlocks"][0]["new_tier"], 4)
        self.assertTrue(r2["story_unlocks"][0]["is_upgrade"])

        # Lower k_eff later must NOT downgrade or re-trigger unlock
        r3 = self._play_mines_clear(uid_prog, bet=200, bombs=2, cleared_all=True)
        self.assertEqual(r3["story_unlocks"], [])
        self.assertEqual(
            self.db.get_story_modifiers(self.gid, uid_prog)["tiers"]["sages_eye"], 4
        )

    def test_industrial_revolution_work_daily_and_gmt7_reset(self):
        uid = 2001
        day1_ts = int(datetime(2026, 6, 10, 12, 0, tzinfo=VN_TZ).timestamp())
        day2_ts = int(datetime(2026, 6, 11, 1, 0, tzinfo=VN_TZ).timestamp())

        unlocks_seen: list[tuple[int, int]] = []
        for idx in range(1, 41):
            ts = day1_ts + idx * 120
            with patch("utils.economy_db.time.time", return_value=ts):
                res = self.db.claim_work(
                    self.gid, uid, reward=100, cooldown_sec=60, raw_reward=100
                )
            self.assertEqual(res["daily_work_count"], idx)
            for u in res["story_unlocks"]:
                if u["story_id"] == "industrial_revolution":
                    unlocks_seen.append((idx, u["new_tier"]))

        self.assertEqual(unlocks_seen, [(18, 1), (25, 2), (32, 3), (40, 4)])
        self.assertEqual(
            self.db.get_story_modifiers(self.gid, uid)["work_reward_pct"], 55
        )

        # Next GMT+7 day resets daily_work_count to 1, does NOT downgrade T4!
        with patch("utils.economy_db.time.time", return_value=day2_ts):
            res_next = self.db.claim_work(
                self.gid, uid, reward=100, cooldown_sec=60, raw_reward=100
            )
        self.assertEqual(res_next["daily_work_count"], 1)
        self.assertEqual(res_next["story_unlocks"], [])
        self.assertEqual(
            self.db.get_story_modifiers(self.gid, uid)["tiers"][
                "industrial_revolution"
            ],
            4,
        )

    def test_absolute_strength_bj_nbj_push_dealer_nbj_and_min_bet(self):
        uid = 3001
        self.db.credit(self.gid, uid, 50000)

        def _bj(bet: int, payout: int, won: bool, details: dict):
            placed = self.db.place_pve_bet(self.gid, uid, "blackjack", bet)
            return self.db.settle_pve_match(
                self.gid,
                uid,
                placed["match_id"],
                "blackjack",
                total_wagered=bet,
                payout=payout,
                won=won,
                details=details,
            )

        # Bet below min_bet_bj (100) ignored for streak
        r_low = _bj(50, 125, True, {"player_natural_bj": True, "is_push": False})
        self.assertEqual(
            self.db.get_user_story_profile(self.gid, uid)["bj_nbj_streak"], 0
        )
        self.assertEqual(r_low["story_unlocks"], [])

        # NBJ #1 -> streak 1
        r1 = _bj(100, 250, True, {"player_natural_bj": True, "is_push": False})
        self.assertEqual(
            self.db.get_user_story_profile(self.gid, uid)["bj_nbj_streak"], 1
        )
        self.assertEqual(r1["story_unlocks"], [])

        # Push preserves streak at 1 without incrementing
        r_push = _bj(100, 100, False, {"player_natural_bj": False, "is_push": True})
        self.assertEqual(
            self.db.get_user_story_profile(self.gid, uid)["bj_nbj_streak"], 1
        )
        self.assertEqual(r_push["story_unlocks"], [])

        # NBJ #2 -> streak 2 -> unlocks T2 (Huyền Thoại)
        r2 = _bj(100, 250, True, {"player_natural_bj": True, "is_push": False})
        self.assertEqual(
            self.db.get_user_story_profile(self.gid, uid)["bj_nbj_streak"], 2
        )
        self.assertEqual(len(r2["story_unlocks"]), 1)
        self.assertEqual(r2["story_unlocks"][0]["story_id"], "absolute_strength")
        self.assertEqual(r2["story_unlocks"][0]["new_tier"], 2)
        self.assertEqual(r2["story_unlocks"][0]["tier_label"], "Huyền Thoại")

        # Dealer NBJ resets streak to 0 (no downgrade!)
        _bj(
            100,
            0,
            False,
            {"player_natural_bj": False, "is_push": False, "natural_bj": True},
        )
        self.assertEqual(
            self.db.get_user_story_profile(self.gid, uid)["bj_nbj_streak"], 0
        )
        self.assertEqual(
            self.db.get_story_modifiers(self.gid, uid)["tiers"]["absolute_strength"], 2
        )

        # 3 consecutive NBJ -> upgrades T2 -> T4 (Thần Thoại)
        _bj(100, 250, True, {"player_natural_bj": True, "is_push": False})
        _bj(100, 250, True, {"player_natural_bj": True, "is_push": False})
        r3 = _bj(100, 250, True, {"player_natural_bj": True, "is_push": False})
        self.assertEqual(len(r3["story_unlocks"]), 1)
        self.assertEqual(r3["story_unlocks"][0]["old_tier"], 2)
        self.assertEqual(r3["story_unlocks"][0]["new_tier"], 4)
        self.assertEqual(r3["story_unlocks"][0]["tier_label"], "Thần Thoại")

        # Regular win (non-NBJ) resets streak to 0
        _bj(100, 200, True, {"player_natural_bj": False, "is_push": False})
        self.assertEqual(
            self.db.get_user_story_profile(self.gid, uid)["bj_nbj_streak"], 0
        )

    def test_mystic_punch_uses_raw_reward_and_resets_on_low_roll(self):
        uid = 4001
        base_ts = int(datetime(2026, 6, 12, 10, 0, tzinfo=VN_TZ).timestamp())
        step = 0

        def _do_work(raw_reward: int, boosted_reward: int):
            nonlocal step
            step += 1
            with patch("utils.economy_db.time.time", return_value=base_ts + step * 120):
                return self.db.claim_work(
                    self.gid,
                    uid,
                    reward=boosted_reward,
                    cooldown_sec=60,
                    raw_reward=raw_reward,
                )

        # 2 high rolls
        _do_work(159, 159)
        _do_work(180, 180)
        self.assertEqual(
            self.db.get_user_story_profile(self.gid, uid)["work_high_roll_streak"], 2
        )

        # Boosted reward is high (250) but raw_reward is 158 (< 159) -> MUST reset streak!
        r_break = _do_work(158, 250)
        self.assertEqual(r_break["work_high_roll_streak"], 0)
        self.assertEqual(r_break["story_unlocks"], [])

        # 6 consecutive raw >= 159 -> unlocks T1 at 3, T2 at 4, T3 at 5, T4 at 6
        tiers_hit = []
        for idx in range(1, 7):
            r = _do_work(160, 160)
            for u in r["story_unlocks"]:
                if u["story_id"] == "mystic_punch":
                    tiers_hit.append((idx, u["new_tier"]))
        self.assertEqual(tiers_hit, [(3, 1), (4, 2), (5, 3), (6, 4)])

        # Breaking streak later does NOT downgrade T4
        _do_work(90, 90)
        self.assertEqual(
            self.db.get_story_modifiers(self.gid, uid)["tiers"]["mystic_punch"], 4
        )

    def test_lie_eater_sliding_window_eligibility_eviction_and_saved_loss_records_L(
        self,
    ):
        uid = 5001
        self.db.credit(self.gid, uid, 500000)

        # Excluded games MUST NOT enter window: mines, slots, taixiu PvP, push, bet < min_bet
        placed_m = self.db.place_pve_bet(self.gid, uid, "mines", 100)
        self.db.settle_pve_match(
            self.gid,
            uid,
            placed_m["match_id"],
            "mines",
            total_wagered=100,
            payout=200,
            won=True,
        )
        self.db.play_instant_pve(self.gid, uid, "slots", bet=100, payout=250, won=True)
        self.db.settle_taixiu_user_bet(
            self.gid,
            uid,
            stake=100,
            payout=190,
            won=True,
            is_pve=False,
            source="taixiu_pvp",
            round_no=1,
        )
        # BJ push (payout == wager and not won) excluded
        placed_p = self.db.place_pve_bet(self.gid, uid, "blackjack", 100)
        self.db.settle_pve_match(
            self.gid,
            uid,
            placed_p["match_id"],
            "blackjack",
            total_wagered=100,
            payout=100,
            won=False,
            details={"is_push": True},
        )
        # Bet < min_bet_lie_eater (100) excluded
        self.db.play_instant_pve(
            self.gid, uid, "coinflip", bet=50, payout=100, won=True
        )

        prof0 = self.db.get_user_story_profile(self.gid, uid)
        self.assertEqual(prof0["lie_eater_games_in_window"], 0)

        # Play 99 eligible games across all 4 eligible types: 52 wins + 47 losses -> NOT yet 100 -> no unlock!
        for i in range(52):
            g = ("coinflip", "dice", "taixiu_pve", "blackjack")[i % 4]
            if g == "taixiu_pve":
                self.db.settle_taixiu_user_bet(
                    self.gid,
                    uid,
                    stake=100,
                    payout=200,
                    won=True,
                    is_pve=True,
                    source="taixiu_pve",
                    round_no=i + 10,
                )
            elif g == "blackjack":
                pm = self.db.place_pve_bet(self.gid, uid, "blackjack", 100)
                self.db.settle_pve_match(
                    self.gid,
                    uid,
                    pm["match_id"],
                    "blackjack",
                    total_wagered=100,
                    payout=200,
                    won=True,
                    details={"player_natural_bj": False, "is_push": False},
                )
            else:
                self.db.play_instant_pve(
                    self.gid, uid, g, bet=100, payout=200, won=True
                )

        for i in range(47):
            res = self.db.play_instant_pve(
                self.gid, uid, "coinflip", bet=100, payout=0, won=False
            )
            self.assertEqual(res["story_unlocks"], [])

        self.assertEqual(
            self.db.get_user_story_profile(self.gid, uid)["lie_eater_games_in_window"],
            99,
        )

        # 100th game is a loss -> 52/100 = 52% -> unlocks Lie Eater T1 (Lịch Sử)
        r100 = self.db.play_instant_pve(
            self.gid, uid, "dice", bet=100, payout=0, won=False
        )
        self.assertEqual(len(r100["story_unlocks"]), 1)
        self.assertEqual(r100["story_unlocks"][0]["story_id"], "lie_eater")
        self.assertEqual(r100["story_unlocks"][0]["new_tier"], 1)

        # Now user has Lie Eater T1 (6% save). Force a 100% saved loss!
        # Oldest game in window was a 'W' (game #1). Evicting 'W' and pushing 'L' drops WR from 52% -> 51%!
        with patch("utils.economy_db.random.random", return_value=0.0):
            r_saved = self.db.play_instant_pve(
                self.gid, uid, "coinflip", bet=100, payout=0, won=False
            )
        self.assertEqual(r_saved["story_loss_save"], 100)
        prof_after = self.db.get_user_story_profile(self.gid, uid)
        self.assertEqual(prof_after["lie_eater_games_in_window"], 100)
        self.assertAlmostEqual(prof_after["lie_eater_current_wr"], 51.0, places=2)
        # Monotonic non-downgrade: still T1 even though WR fell to 51%
        self.assertEqual(
            self.db.get_story_modifiers(self.gid, uid)["tiers"]["lie_eater"], 1
        )

        # Dynamic lie_eater_window_size = 20 works with fresh user
        config.update_config_patch({"STORY_CONFIG.lie_eater_window_size": 20})
        uid2 = 5002
        self.db.credit(self.gid, uid2, 50000)
        for _ in range(14):
            self.db.play_instant_pve(
                self.gid, uid2, "coinflip", bet=100, payout=200, won=True
            )
        for _ in range(5):
            self.db.play_instant_pve(
                self.gid, uid2, "coinflip", bet=100, payout=0, won=False
            )
        # 20th game: 14/20 = 70% >= 67% -> skips directly to T4 (Thần Thoại)!
        r20 = self.db.play_instant_pve(
            self.gid, uid2, "coinflip", bet=100, payout=0, won=False
        )
        self.assertEqual(len(r20["story_unlocks"]), 1)
        self.assertEqual(r20["story_unlocks"][0]["new_tier"], 4)


class TestStoryBuffsAndOrdering(_StoryBaseTestCase):
    def test_sages_eye_net_profit_push_surrender_caps_and_daily_reset(self):
        uid = 6001
        self.db.credit(self.gid, uid, 200000)
        self._unlock_story_direct(
            uid, "sages_eye", 2
        )  # T2: +12% net profit, cap 2500/match, daily cap 30000

        day1 = int(datetime(2026, 6, 15, 14, 0, tzinfo=VN_TZ).timestamp())
        day2 = int(datetime(2026, 6, 16, 0, 5, tzinfo=VN_TZ).timestamp())

        # Win: bet 1000, payout 3000 -> net_profit = 2000 -> 12% = 240 (NOT 12% of 3000 = 360!)
        with patch("utils.economy_db.time.time", return_value=day1):
            r_win = self.db.play_instant_pve(
                self.gid, uid, "coinflip", bet=1000, payout=3000, won=True
            )
        self.assertEqual(r_win["story_win_bonus"], 240)
        self.assertEqual(r_win["payout"], 3240)
        self.assertFalse(r_win["story_daily_cap_hit"])
        w = self.db.get_wallet(self.gid, uid)
        self.assertEqual(w["balance"], 200000 - 1000 + 3240)
        self.assertEqual(w["total_won"], 3240)
        self.assertEqual(w["total_earned_games"], 2240)

        # Push: payout == wager -> 0 bonus
        with patch("utils.economy_db.time.time", return_value=day1 + 5):
            pm = self.db.place_pve_bet(self.gid, uid, "blackjack", 1000)
            r_push = self.db.settle_pve_match(
                self.gid,
                uid,
                pm["match_id"],
                "blackjack",
                total_wagered=1000,
                payout=1000,
                won=False,
                details={"is_push": True},
            )
        self.assertEqual(r_push["story_win_bonus"], 0)

        # Surrender: payout 500 < wager 1000 -> 0 win bonus and 0 loss cashback
        with patch("utils.economy_db.time.time", return_value=day1 + 10):
            pm_s = self.db.place_pve_bet(self.gid, uid, "blackjack", 1000)
            r_surr = self.db.settle_pve_match(
                self.gid,
                uid,
                pm_s["match_id"],
                "blackjack",
                total_wagered=1000,
                payout=500,
                won=False,
                details={"surrendered": True},
            )
        self.assertEqual(r_surr["story_win_bonus"], 0)
        self.assertEqual(r_surr["story_loss_save"], 0)
        self.assertEqual(r_surr["story_cashback"], 0)

        # Per-match cap test: bet 10000, payout 50000 -> net_profit 40000 -> 12% = 4800 -> capped at 2500
        with patch("utils.economy_db.time.time", return_value=day1 + 15):
            r_cap = self.db.play_instant_pve(
                self.gid, uid, "slots", bet=10000, payout=50000, won=True
            )
        self.assertEqual(r_cap["story_win_bonus"], 2500)

        # Daily cap test: lower daily_casino_cap_t1 & t2 to 3000 (respecting t1 <= t2) so remaining = 3000 - (240 + 2500) = 260
        config.update_config_patch(
            {
                "STORY_CONFIG.daily_casino_cap_t1": 3000,
                "STORY_CONFIG.daily_casino_cap_t2": 3000,
            }
        )
        with patch("utils.economy_db.time.time", return_value=day1 + 20):
            r_dcap = self.db.play_instant_pve(
                self.gid, uid, "slots", bet=10000, payout=50000, won=True
            )
        self.assertEqual(r_dcap["story_win_bonus"], 260)
        self.assertTrue(r_dcap["story_daily_cap_hit"])

        # Another win same day -> 0 bonus, daily cap still hit
        with patch("utils.economy_db.time.time", return_value=day1 + 25):
            r_zero = self.db.play_instant_pve(
                self.gid, uid, "slots", bet=10000, payout=50000, won=True
            )
        self.assertEqual(r_zero["story_win_bonus"], 0)
        self.assertTrue(r_zero["story_daily_cap_hit"])

        # GMT+7 next day resets daily cap -> full per-match cap 2500 again!
        with patch("utils.economy_db.time.time", return_value=day2):
            r_reset = self.db.play_instant_pve(
                self.gid, uid, "slots", bet=10000, payout=50000, won=True
            )
        self.assertEqual(r_reset["story_win_bonus"], 2500)
        self.assertFalse(r_reset["story_daily_cap_hit"])

    def test_lie_eater_100pct_save_skips_shop_insurance_and_daily_reversal(self):
        uid = 6002
        self.db.seed_default_shop_items(self.gid)
        self.db.credit(self.gid, uid, 50000)
        # Grant 1-use Shop insurance + Nghịch Thiên Chuyển Vận daily reversal + Lie Eater T1 (cap 2000) + Thực Lực T4 (18%)
        self.db.grant_inventory_by_effect(self.gid, uid, "casino_insurance", 1)
        self.db.add_cultivation_exp(self.gid, uid, 3000)
        self.db.perform_breakthrough(self.gid, uid, "nghich_thien_chuyen_van")
        self._unlock_story_direct(uid, "lie_eater", 1)
        self._unlock_story_direct(uid, "absolute_strength", 4)

        bal_before = self.db.get_wallet(self.gid, uid)["balance"]
        # Loss 1500 <= save_cap 2000 -> Lie Eater triggers 100% save (1500) -> skips Thực Lực, skips Shop 1-use, skips daily reversal!
        with patch("utils.economy_db.random.random", return_value=0.0):
            res = self.db.play_instant_pve(
                self.gid, uid, "coinflip", bet=1500, payout=0, won=False
            )

        self.assertEqual(res["story_loss_save"], 1500)
        self.assertEqual(res["story_cashback"], 0)
        self.assertEqual(res["insurance_refund"], 0)
        self.assertEqual(self.db.get_wallet(self.gid, uid)["balance"], bal_before)
        # 1-use shop insurance NOT wasted!
        self.assertEqual(
            self.db.count_inventory_by_effect(self.gid, uid, "casino_insurance"), 1
        )
        # Daily reversal NOT wasted! (Verify on a subsequent non-saved loss of 2000 -> rem_loss 1640 >= 1000 -> BOTH Shop 35% + Daily Reversal 50% trigger!)
        with patch("utils.economy_db.random.random", return_value=0.99):
            res2 = self.db.play_instant_pve(
                self.gid, uid, "coinflip", bet=2000, payout=0, won=False
            )
        self.assertEqual(res2["story_loss_save"], 0)
        # Thực Lực T4 = 18% of 2000 = 360 -> rem_loss = 1640 -> Shop 35% (574) + Reversal 50% (820) = 1394
        self.assertEqual(res2["story_cashback"], 360)
        self.assertEqual(res2["insurance_refund"], 1394)
        self.assertIn("Nghịch Thiên Chuyển Vận", res2["insurance_label"] or "")
        self.assertLessEqual(res2["story_cashback"] + res2["insurance_refund"], 2000)
        self.assertEqual(
            self.db.count_inventory_by_effect(self.gid, uid, "casino_insurance"), 0
        )

    def test_thuc_luc_partial_save_and_insurance_never_refund_over_loss(self):
        uid = 6003
        self.db.seed_default_shop_items(self.gid)
        self.db.credit(self.gid, uid, 100000)
        # Extreme stacking: Lie Eater T1 (save_cap=2000), Thực Lực T4 (18%, cap=4500), Shop 24h (25%), Hồng Phúc (15%), Daily Reversal (50%)
        self.db.set_timed_buff(self.gid, uid, "casino_insurance_24h", 86400)
        self.db.add_acquired_destiny(self.gid, uid, "hong_phuc_te_thien")
        self.db.add_cultivation_exp(self.gid, uid, 3000)
        self.db.perform_breakthrough(self.gid, uid, "nghich_thien_chuyen_van")
        self._unlock_story_direct(uid, "lie_eater", 1)
        self._unlock_story_direct(uid, "absolute_strength", 4)

        # Partial save: loss = 3000 > save_cap 2000 -> save=2000, rem=1000 -> Thực Lực 18% of 1000 = 180, rem=820 -> insurance <= 820
        with patch("utils.economy_db.random.random", return_value=0.0):
            res = self.db.play_instant_pve(
                self.gid, uid, "dice", bet=3000, payout=0, won=False
            )
        self.assertEqual(res["story_loss_save"], 2000)
        self.assertEqual(res["story_cashback"], 180)
        total_refunded = (
            res["story_loss_save"] + res["story_cashback"] + res["insurance_refund"]
        )
        self.assertLessEqual(total_refunded, 3000)

        # Even if bj_cashback_pct_t4 is cranked to 100%, total refund NEVER exceeds loss
        config.update_config_patch(
            {
                "STORY_CONFIG.bj_cashback_pct_t4": 100,
                "STORY_CONFIG.bj_cashback_cap_t4": 100000,
            }
        )
        with patch("utils.economy_db.random.random", return_value=0.99):
            res_max = self.db.play_instant_pve(
                self.gid, uid, "coinflip", bet=1500, payout=0, won=False
            )
        self.assertEqual(res_max["story_cashback"], 1500)
        self.assertEqual(res_max["insurance_refund"], 0)
        self.assertEqual(res_max["story_cashback"] + res_max["insurance_refund"], 1500)

    def test_surrender_skips_story_loss_buffs(self):
        uid = 6004
        self.db.credit(self.gid, uid, 10000)
        self._unlock_story_direct(uid, "lie_eater", 4)
        self._unlock_story_direct(uid, "absolute_strength", 4)
        placed = self.db.place_pve_bet(self.gid, uid, "blackjack", 2000)
        with patch("utils.economy_db.random.random", return_value=0.0):
            res = self.db.settle_pve_match(
                self.gid,
                uid,
                placed["match_id"],
                "blackjack",
                total_wagered=2000,
                payout=1000,
                won=False,
                details={"surrendered": True},
            )
        self.assertEqual(res["story_loss_save"], 0)
        self.assertEqual(res["story_cashback"], 0)

    def test_cu_dam_due_reminders_and_set_reminder_sync(self):
        uid = 6005
        # Unlock mystic_punch T4 (-8 min = -480s) + Thần Hành Bách Biến (-18% work CD) -> effective CD = 1082s
        self._unlock_story_direct(uid, "mystic_punch", 4)
        self.db.add_cultivation_exp(self.gid, uid, 3000)
        self.db.credit(self.gid, uid, 3000)
        self.db.perform_breakthrough(self.gid, uid, "than_hanh_bach_bien")

        t0 = 1_750_000_000
        with patch("utils.economy_db.time.time", return_value=t0):
            self.db.claim_work(
                self.gid, uid, reward=100, cooldown_sec=1082, raw_reward=100
            )
            self.db.set_reminder(self.gid, uid, "work", True)

        # At t0 + 1081 -> NOT due yet
        with patch("utils.economy_db.time.time", return_value=t0 + 1081):
            self.assertEqual(self.db.due_reminders(), [])
        # At t0 + 1082 -> DUE! (Well before default 1800s or Khí Vận-only 1476s)
        with patch("utils.economy_db.time.time", return_value=t0 + 1082):
            self.assertEqual(self.db.due_reminders(), [(self.gid, uid, "work", t0)])

        # Enabling reminder after effective Story CD already passed must mark seen (no stale catch-up DM)
        self.db.set_reminder(self.gid, uid, "work", False)
        with patch("utils.economy_db.time.time", return_value=t0 + 1100):
            self.db.set_reminder(self.gid, uid, "work", True)
            self.assertEqual(self.db.due_reminders(), [])

    def test_feature_flag_stories_false_disables_buffs_and_tracking(self):
        uid = 6006
        self.db.credit(self.gid, uid, 50000)
        self._unlock_story_direct(uid, "sages_eye", 4)
        self._unlock_story_direct(uid, "lie_eater", 4)
        self._unlock_story_direct(uid, "absolute_strength", 4)
        self._unlock_story_direct(uid, "mystic_punch", 4)

        config.update_config_patch({"FEATURE_FLAGS.stories": False})

        # Win -> no story_win_bonus
        r_win = self.db.play_instant_pve(
            self.gid, uid, "coinflip", bet=1000, payout=2000, won=True
        )
        self.assertEqual(r_win["story_win_bonus"], 0)
        self.assertEqual(r_win["payout"], 2000)

        # Loss -> no Lie Eater save, no Thực Lực cashback
        with patch("utils.economy_db.random.random", return_value=0.0):
            r_loss = self.db.play_instant_pve(
                self.gid, uid, "coinflip", bet=1000, payout=0, won=False
            )
        self.assertEqual(r_loss["story_loss_save"], 0)
        self.assertEqual(r_loss["story_cashback"], 0)

        # Tracking disabled: Mines clear 8 bombs for a fresh user must NOT unlock
        uid_new = 6007
        self.db.credit(self.gid, uid_new, 5000)
        pm = self.db.place_pve_bet(self.gid, uid_new, "mines", 500)
        r_mines = self.db.settle_pve_match(
            self.gid,
            uid_new,
            pm["match_id"],
            "mines",
            total_wagered=500,
            payout=5000,
            won=True,
            details={"bombs": 8, "revealed": 8, "cleared_all": True},
        )
        self.assertEqual(r_mines["story_unlocks"], [])
        self.assertEqual(
            self.db.get_story_modifiers(self.gid, uid_new)["unlocked_count"], 0
        )

        # /work tracking disabled too
        r_work = self.db.claim_work(
            self.gid, uid_new, reward=170, cooldown_sec=60, raw_reward=170
        )
        self.assertEqual(r_work["story_unlocks"], [])
        prof = self.db.get_user_story_profile(self.gid, uid_new)
        self.assertEqual(prof["daily_work_count"], 0)
        self.assertEqual(prof["work_high_roll_streak"], 0)


class TestStoryCogsAndIntegrations(_StoryBaseTestCase):
    def test_story_view_hides_locked_thresholds_and_buffs_and_top(self):
        guild = types.SimpleNamespace(
            id=self.gid, name="StarStream", get_member=lambda _uid: None
        )
        u1 = _make_member(7001, "KimDokja", guild=guild)
        u2 = _make_member(7002, "YooJoonghyuk", guild=guild)
        self._unlock_story_direct(u1.id, "sages_eye", 2)  # score 3
        self._unlock_story_direct(u2.id, "sages_eye", 4)  # score 10
        self._unlock_story_direct(u2.id, "lie_eater", 2)  # score +3 = 13

        bot = types.SimpleNamespace(
            get_user=lambda _uid: None,
            fetch_user=AsyncMock(
                side_effect=disnake.NotFound.__new__(disnake.NotFound)
            ),
        )
        with patch("cogs.Economy.stories.get_economy_db", return_value=self.db):
            cog = StoryCommands(bot)

        async def _run():
            # /story view for u1: shows sages_eye T2, hides exact thresholds for locked stories!
            inter_v, sent_v, _, _ = _make_inter(u1, guild)
            await cog.story_view.callback(cog, inter_v, member=None)
            self.assertEqual(len(sent_v), 1)
            emb_v = sent_v[0]["embed"]
            full_text = (
                (emb_v.description or "")
                + "\n"
                + "\n".join(f"{f.name}\n{f.value}" for f in emb_v.fields)
            )
            self.assertIn("Con Ngươi Của Hiền Giả", full_text)
            self.assertIn("Huyền Thoại", full_text)
            self.assertIn("???", full_text)
            # Locked story names & exact threshold numbers must NOT leak
            self.assertNotIn("Cách Mạng Công Nghiệp", full_text)
            self.assertNotIn("159", full_text)
            self.assertNotIn("52%", full_text)

            # /story buffs
            inter_b, sent_b, _, _ = _make_inter(u1, guild)
            await cog.story_buffs.callback(cog, inter_b, member=None)
            emb_b = sent_b[0]["embed"]
            buff_text = (
                (emb_b.description or "")
                + "\n"
                + "\n".join(f"{f.name}\n{f.value}" for f in emb_b.fields)
            )
            self.assertIn("12%", buff_text)
            self.assertIn("30,000", buff_text)

            # /story top: u2 (score 13) ranks above u1 (score 3)
            inter_t, sent_t, _, _ = _make_inter(u1, guild)
            await cog.story_top.callback(cog, inter_t)
            emb_t = sent_t[0]["embed"]
            top_text = (
                (emb_t.description or "")
                + "\n"
                + "\n".join(f"{f.name}\n{f.value}" for f in emb_t.fields)
            )
            pos_u2 = top_text.find(str(u2.id))
            pos_u1 = top_text.find(str(u1.id))
            self.assertNotEqual(pos_u2, -1)
            self.assertNotEqual(pos_u1, -1)
            self.assertLess(pos_u2, pos_u1)

            # FEATURE_FLAGS.stories = False disables /story view
            config.update_config_patch({"FEATURE_FLAGS.stories": False})
            inter_off, sent_off, _, _ = _make_inter(u1, guild)
            await cog.story_view.callback(cog, inter_off, member=None)
            self.assertTrue(sent_off[0].get("ephemeral", False))

        asyncio.run(_run())

    def test_story_config_overview_update_invariant_autocomplete_and_permissions(self):
        guild = types.SimpleNamespace(id=self.gid, name="StarStream")
        admin = _make_member(7010, "DokkaebiAdmin", guild=guild)
        with patch("cogs.Economy.stories.get_economy_db", return_value=self.db):
            cog = StoryCommands(bot=types.SimpleNamespace())

        async def _run():
            # 1. Overview (no args) under 4096 chars
            inter0, sent0, _, _ = _make_inter(admin, guild)
            await cog.story_config.callback(cog, inter0, setting=None, value=None)
            emb0 = sent0[0]["embed"]
            self.assertLess(len(emb0.description or ""), 4096)

            # 2. Valid update + emit_log(category="config", action="story_config_update")
            inter1, sent1, _, _ = _make_inter(admin, guild)
            with patch("cogs.Economy.stories.emit_log", new=AsyncMock()) as mock_log:
                await cog.story_config.callback(
                    cog, inter1, setting="min_bet_mines", value="250"
                )
            self.assertEqual(config.get_nested("STORY_CONFIG.min_bet_mines"), 250)
            mock_log.assert_awaited_once()
            self.assertEqual(mock_log.await_args.kwargs["category"], "config")
            self.assertEqual(
                mock_log.await_args.kwargs["action"], "story_config_update"
            )

            # 3. Invalid cross-field invariant -> ephemeral error, value unchanged
            inter2, sent2, _, _ = _make_inter(admin, guild)
            await cog.story_config.callback(
                cog, inter2, setting="mines_k_t1", value="7"
            )
            self.assertEqual(config.get_nested("STORY_CONFIG.mines_k_t1"), 2)
            self.assertTrue(sent2[0].get("ephemeral", False))

            # 4. MissingPermissions error handler
            inter3, sent3, _, _ = _make_inter(admin, guild)
            err_handler = cog.story_config.on_error
            self.assertIsNotNone(err_handler)
            await err_handler(
                cog, inter3, commands.MissingPermissions(["manage_guild"])
            )
            self.assertTrue(sent3[0].get("ephemeral", False))

            # 5. Autocomplete dynamically exposes STORY_CONFIG keys
            autocompleters = getattr(cog.story_config, "autocompleters", {})
            ac_fn = autocompleters.get("setting")
            self.assertIsNotNone(
                ac_fn, "story_config must register an autocomplete for 'setting'"
            )
            matches = await ac_fn(inter0, "daily_casino_cap")
            self.assertEqual(
                set(matches),
                {
                    "daily_casino_cap_t1",
                    "daily_casino_cap_t2",
                    "daily_casino_cap_t3",
                    "daily_casino_cap_t4",
                },
            )

        asyncio.run(_run())

    def test_work_bal_cd_and_work_reset_integration(self):
        guild = types.SimpleNamespace(id=self.gid, name="EcoGuild")
        member = _make_member(7020, "WorkerStar", guild=guild)
        channel = types.SimpleNamespace(id=5010, parent_id=None, send=AsyncMock())

        # Give Khí Vận: phúc lộc song toàn (+15% work) + thần hành bách biến (-18% work CD)
        self.db.save_innate_destinies(
            self.gid,
            member.id,
            [(0, "phuc_loc_song_toan", "orange", False)],
            decrement_free=False,
            pity_action="none",
        )
        self.db.add_cultivation_exp(self.gid, member.id, 3000)
        self.db.credit(self.gid, member.id, 3000)
        self.db.perform_breakthrough(self.gid, member.id, "than_hanh_bach_bien")

        # Sun DS9 grants 10% work reward
        self.db.set_mundane_job(self.gid, member.id, "codat")
        with self.db._lock, self.db._connect(write=True) as conn:
            conn.execute(
                "UPDATE user_pathways SET pathway_id = 'sun', sequence_num = 9 WHERE guild_id = ? AND user_id = ?",
                (str(self.gid), str(member.id)),
            )

        # Unlock Cách Mạng T2 (+20% independent multiplier) and Cú Đấm T1 (-2 min = -120s flat)
        self._unlock_story_direct(member.id, "industrial_revolution", 2)
        self._unlock_story_direct(member.id, "mystic_punch", 1)

        # Configure high_roll_streak_t2 = 1 so next raw_reward=170 triggers upgrade T1 -> T2!
        config.update_config_patch(
            {
                "STORY_CONFIG.work_high_roll_streak_t1": 1,
                "STORY_CONFIG.work_high_roll_streak_t2": 1,
            }
        )

        bot = types.SimpleNamespace(get_cog=lambda _n: None)
        with patch("cogs.Economy.economy.get_economy_db", return_value=self.db):
            eco_cog = EconomyCommands(bot)
        with patch("cogs.Economy.cooldowns.get_economy_db", return_value=self.db):
            cd_cog = CooldownCommands(bot)
        shop_cog = ShopCommands.__new__(ShopCommands)
        shop_cog.bot = bot
        shop_cog.db = self.db

        async def _run():
            # 1. /work: raw_reward = 170
            # Khí Vận (15%) + Sun DS9 (10%) = +25%
            # Cách Mạng T2 multiplies separately: round(170 * 1.25 * 1.20) = 255
            # CD: (1800 - 120) * (1 - 0.18) = 1680 * 0.82 = 1377.6 -> 1378s
            t_work = 1_760_000_000
            inter_w, sent_w, _, _ = _make_inter(member, guild, channel)
            with (
                patch("cogs.Economy.economy.random.randint", return_value=170),
                patch("utils.economy_db.time.time", return_value=t_work),
                patch("cogs.Economy.stories.emit_log", new=AsyncMock()) as mock_log,
            ):
                await eco_cog.work.callback(eco_cog, inter_w)

            self.assertGreaterEqual(len(sent_w), 1)
            work_emb = sent_w[0]["embed"]
            self.assertIn("+20%", work_emb.description)
            self.assertIn("-2p", work_emb.fields[1].value)
            # Check exact reward credited: 255 with a separate Story multiplier
            w_after = self.db.get_wallet(self.gid, member.id)
            self.assertEqual(w_after["last_work_ts"], t_work)
            txs = self.db.get_transactions(
                self.gid, user_id=member.id, page=1, page_size=5
            )["items"]
            work_tx = next(t for t in txs if t["tx_type"] == "work")
            self.assertEqual(work_tx["delta"], 255)
            self.assertEqual(work_tx["meta"].get("raw_reward"), 170)

            # Story unlock announced publicly on channel + emit_log called with economy / story_unlock
            channel.send.assert_awaited()
            mock_log.assert_awaited()
            self.assertEqual(mock_log.await_args.kwargs["category"], "economy")
            self.assertEqual(mock_log.await_args.kwargs["action"], "story_unlock")

            # 2. /bal shows Câu Chuyện (/story) field when unlocked, hides when FEATURE_FLAGS.stories is False
            inter_bal, sent_bal, _, _ = _make_inter(member, guild, channel)
            await eco_cog._run_balance(inter_bal, None)
            emb_bal = sent_bal[0]["embed"]
            field_names = [f.name for f in emb_bal.fields]
            self.assertIn("Câu Chuyện (/story)", field_names)

            config.update_config_patch({"FEATURE_FLAGS.stories": False})
            inter_bal_off, sent_bal_off, _, _ = _make_inter(member, guild, channel)
            await eco_cog._run_balance(inter_bal_off, None)
            self.assertNotIn(
                "Câu Chuyện (/story)", [f.name for f in sent_bal_off[0]["embed"].fields]
            )
            config.update_config_patch({"FEATURE_FLAGS.stories": True})

            # 3. /cd shows Story -Xp reduction note and reduced timestamp
            # After upgrade mystic_punch is now T2 (-4p = -240s): (1800 - 240) * 0.82 = 1279s
            inter_cd, sent_cd, _, _ = _make_inter(member, guild, channel)
            with patch("cogs.Economy.cooldowns.time.time", return_value=t_work + 10):
                await cd_cog._run_cooldowns(inter_cd, None)
            emb_cd = sent_cd[0]["embed"]
            cd_field = next(
                f for f in emb_cd.fields if f.name == "Thời gian hồi lệnh Economy"
            )
            self.assertIn(f"<t:{t_work + 1279}:R>", cd_field.value)
            self.assertIn("-4p", cd_field.value)

            # 4. /use work_reset respects Story-reduced CD:
            # At t_work + 1280 (> reduced 1279s, < Khí Vận-only 1476s), /work is ALREADY ready -> must NOT consume item!
            self.db.seed_default_shop_items(self.gid)
            self.db.grant_inventory_by_effect(self.gid, member.id, "work_reset", 1)
            inter_use, sent_use, _, _ = _make_inter(member, guild, channel)
            with patch("cogs.Economy.shop.time.time", return_value=t_work + 1280):
                await shop_cog.use_item.callback(
                    shop_cog, inter_use, item="work_reset", member=None, nickname=""
                )
            self.assertTrue(sent_use[0].get("ephemeral", False))
            self.assertEqual(
                self.db.count_inventory_by_effect(self.gid, member.id, "work_reset"), 1
            )

            # At t_work + 500 (< reduced 1279s), /use work_reset succeeds and resets last_work_ts!
            inter_use2, sent_use2, _, _ = _make_inter(member, guild, channel)
            with patch("cogs.Economy.shop.time.time", return_value=t_work + 500):
                await shop_cog.use_item.callback(
                    shop_cog, inter_use2, item="work_reset", member=None, nickname=""
                )
            self.assertEqual(
                self.db.count_inventory_by_effect(self.gid, member.id, "work_reset"), 0
            )
            self.assertEqual(self.db.get_wallet(self.gid, member.id)["last_work_ts"], 0)

        asyncio.run(_run())

    def test_casino_cogs_announce_unlocks_and_taixiu_pve_allows_opposite_doors(self):
        guild = types.SimpleNamespace(
            id=self.gid,
            name="CasinoGuild",
            get_member=lambda uid: _make_member(uid, f"Player{uid}"),
        )
        player = _make_member(7030, "CasinoStar", guild=guild)
        channel = types.SimpleNamespace(id=5020, parent_id=None, send=AsyncMock())
        bot = types.SimpleNamespace(
            get_cog=lambda _n: None,
            get_guild=lambda _gid: guild,
            get_channel=lambda _cid: channel,
            wait_until_ready=AsyncMock(),
            guilds=[guild],
        )

        self.db.credit(self.gid, player.id, 100000)

        # Lower lie_eater_window_size to 20 so instant PvE games unlock cleanly in cog tests
        config.update_config_patch({"STORY_CONFIG.lie_eater_window_size": 20})

        with patch("cogs.Casino.casino_pve.get_economy_db", return_value=self.db):
            casino_cog = CasinoPvE(bot)

        async def _run():
            # 1. Mines clear-all announces unlock publicly & calls emit_log
            placed_m = self.db.place_pve_bet(self.gid, player.id, "mines", 200)
            mview = MinesView(
                bot,
                self.gid,
                channel.id,
                player,
                placed_m["match_id"],
                200,
                bombs=4,
                active_users=casino_cog.active_users,
            )
            safe_tiles = [i for i in range(16) if i not in mview.bomb_indices]
            # Reveal all but last safe tile directly, then click last safe tile to trigger handle_cashout
            mview.revealed.update(safe_tiles[:-1])
            inter_m, _, _, _ = _make_inter(player, guild, channel)
            channel.send.reset_mock()
            with (
                patch("cogs.Casino.casino_pve.get_economy_db", return_value=self.db),
                patch("cogs.Economy.stories.emit_log", new=AsyncMock()) as mock_log_m,
            ):
                await mview.handle_tile_click(safe_tiles[-1], inter_m)
            channel.send.assert_awaited()
            mock_log_m.assert_awaited()
            self.assertEqual(mock_log_m.await_args.kwargs["action"], "story_unlock")
            self.assertEqual(
                mock_log_m.await_args.kwargs["details"]["story_id"], "sages_eye"
            )
            mview.stop()

            # 2. Blackjack Natural BJ x2 announces Thực Lực Tối Thượng publicly & calls emit_log
            # Deck pops from end: player gets [-1], [-2], dealer gets [-3], [-4]
            nbj_deck = [
                Card("2", "C"),
                Card("7", "D"),
                Card("9", "S"),  # dealer[1]
                Card("5", "H"),  # dealer[0]
                Card("K", "S"),  # player[1]
                Card("A", "H"),  # player[0]
            ]
            channel.send.reset_mock()
            with (
                patch("cogs.Casino.casino_pve.asyncio.sleep", new=AsyncMock()),
                patch(
                    "cogs.Casino.casino_pve.create_deck",
                    side_effect=[list(nbj_deck), list(nbj_deck)],
                ),
                patch("cogs.Economy.stories.emit_log", new=AsyncMock()) as mock_log_bj,
            ):
                inter_bj1, _, _, _ = _make_inter(player, guild, channel)
                await casino_cog._start_blackjack_from_interaction(inter_bj1, 200)
                inter_bj2, _, _, _ = _make_inter(player, guild, channel)
                await casino_cog._start_blackjack_from_interaction(inter_bj2, 200)
            channel.send.assert_awaited()
            mock_log_bj.assert_awaited()
            self.assertEqual(
                mock_log_bj.await_args.kwargs["details"]["story_id"],
                "absolute_strength",
            )

            # 3. Coinflip / Dice / Slots: seed 19 wins for a second player so 20th game via /coinflip & /dice triggers Lie Eater
            p_cf = _make_member(7031, "CoinflipStar", guild=guild)
            self.db.credit(self.gid, p_cf.id, 50000)
            for _ in range(19):
                self.db.play_instant_pve(
                    self.gid, p_cf.id, "coinflip", bet=100, payout=200, won=True
                )
            inter_cf, _, _, orig_cf = _make_inter(p_cf, guild, channel)
            channel.send.reset_mock()
            with (
                patch("cogs.Casino.casino_pve.asyncio.sleep", new=AsyncMock()),
                patch("cogs.Casino.casino_pve.random.choice", return_value="heads"),
                patch("cogs.Economy.stories.emit_log", new=AsyncMock()) as mock_log_cf,
            ):
                await casino_cog._run_coinflip(inter_cf, 100, "heads")
            channel.send.assert_awaited()
            mock_log_cf.assert_awaited()
            self.assertEqual(
                mock_log_cf.await_args.kwargs["details"]["story_id"], "lie_eater"
            )

            # Dice unlock test
            p_dice = _make_member(7032, "DiceStar", guild=guild)
            self.db.credit(self.gid, p_dice.id, 50000)
            for _ in range(19):
                self.db.play_instant_pve(
                    self.gid, p_dice.id, "dice", bet=100, payout=200, won=True
                )
            inter_d, _, _, _ = _make_inter(p_dice, guild, channel)
            channel.send.reset_mock()
            with (
                patch("cogs.Casino.casino_pve.asyncio.sleep", new=AsyncMock()),
                patch("cogs.Casino.casino_pve.random.randint", return_value=6),
                patch("cogs.Economy.stories.emit_log", new=AsyncMock()) as mock_log_d,
            ):
                await casino_cog.dice.callback(
                    casino_cog, inter_d, bet=100, guess="high"
                )
            channel.send.assert_awaited()
            mock_log_d.assert_awaited()
            self.assertEqual(
                mock_log_d.await_args.kwargs["details"]["story_id"], "lie_eater"
            )

            # Slots with sages_eye T4 shows Story PvE bonus note on embed
            self._unlock_story_direct(p_dice.id, "sages_eye", 4)
            seven = ("777", "[7]", 4, 25.0)
            inter_sl, _, _, orig_sl = _make_inter(p_dice, guild, channel)
            with (
                patch("cogs.Casino.casino_pve.asyncio.sleep", new=AsyncMock()),
                patch(
                    "cogs.Casino.casino_pve.spin_slots",
                    return_value=(seven, seven, seven),
                ),
                patch("cogs.Casino.casino_pve.emit_log", new=AsyncMock()),
            ):
                await casino_cog.slots.callback(casino_cog, inter_sl, bet=100)
            final_slot_emb = orig_sl[-1]["embed"]
            self.assertIn("Con Ngươi", final_slot_emb.description)

            # 4. TaiXiu PvE: MUST allow opposite doors (pve_tai AND pve_xiu) in the SAME round AND announce unlock!
            with patch("cogs.Casino.taixiu_live.get_economy_db", return_value=self.db):
                tx_cog = TaiXiuLive(bot)
            tx_cog.round_ticker.cancel()
            p_tx = _make_member(7033, "TaiXiuStar", guild=guild)
            self.db.credit(self.gid, p_tx.id, 50000)
            for _ in range(19):
                self.db.play_instant_pve(
                    self.gid, p_tx.id, "coinflip", bet=100, payout=200, won=True
                )

            table = tx_cog.get_table(self.gid)
            table.channel_id = channel.id
            table.message_id = 0

            # Both opposite PvE bets MUST succeed (no door blocking!)
            inter_tx1, sent_tx1, _, _ = _make_inter(p_tx, guild, channel)
            await tx_cog.process_modal_bet(inter_tx1, table, "pve_tai", "200")
            inter_tx2, sent_tx2, _, _ = _make_inter(p_tx, guild, channel)
            await tx_cog.process_modal_bet(inter_tx2, table, "pve_xiu", "200")

            self.assertEqual(len(table.pve_bets), 2)
            self.assertEqual({b["choice"] for b in table.pve_bets}, {"tai", "xiu"})

            channel.send.reset_mock()
            with (
                patch("cogs.Casino.taixiu_live.asyncio.sleep", new=AsyncMock()),
                patch(
                    "cogs.Casino.taixiu_live.roll_taixiu", return_value=(5, 4, 3)
                ),  # 12 -> Tai
                patch("cogs.Economy.stories.emit_log", new=AsyncMock()) as mock_log_tx,
            ):
                await tx_cog._settle_and_advance_round(table)

            channel.send.assert_awaited()
            mock_log_tx.assert_awaited()
            self.assertEqual(
                mock_log_tx.await_args.kwargs["details"]["story_id"], "lie_eater"
            )

        asyncio.run(_run())

    def test_story_helpers_reset_and_blackjack_push_dealer_nbj_and_finish_unlock(self):
        # format_story_pve_note & build_story_unlock_embeds helpers
        self.assertEqual(format_story_pve_note({}), "")
        note = format_story_pve_note(
            {
                "story_win_bonus": 500,
                "story_loss_save": 200,
                "story_cashback": 100,
                "story_daily_cap_hit": True,
            }
        )
        self.assertIn("Con Ngươi Của Hiền Giả", note)
        self.assertIn("Lie Eater", note)
        self.assertIn("Thực Lực Tối Thượng", note)
        self.assertIn("trần thưởng", note)

        guild = types.SimpleNamespace(id=self.gid, name="StarStream")
        member = _make_member(7040, "DokjaHelper", guild=guild)
        channel = types.SimpleNamespace(id=5030, parent_id=None, send=AsyncMock())
        embeds = build_story_unlock_embeds(
            member,
            [
                {
                    "story_id": "sages_eye",
                    "story_name": "Con Ngươi Của Hiền Giả",
                    "old_tier": 1,
                    "new_tier": 3,
                    "tier_label": "Bán Thần Thoại",
                    "tier_tag": "[Bán Thần Thoại]",
                    "tier_color": 0xF97316,
                    "effect_text": "+22% lợi nhuận ròng khi thắng Casino PvE (tối đa 5,000/ván)",
                    "is_upgrade": True,
                }
            ],
        )
        self.assertEqual(len(embeds), 1)
        self.assertIn("Dòng Chảy Tinh Tú", embeds[0].title)
        self.assertIn("Bán Thần Thoại", embeds[0].description)
        self.assertIn("Lịch Sử", embeds[0].description)

        # config.reset_setting("STORY_CONFIG") restores defaults cleanly
        config.update_config_patch({"STORY_CONFIG.min_bet_mines": 999})
        self.assertEqual(config.get_nested("STORY_CONFIG.min_bet_mines"), 999)
        config.reset_setting("STORY_CONFIG")
        self.assertEqual(config.get_nested("STORY_CONFIG.min_bet_mines"), 100)

        # Blackjack NBJ -> NBJ push (streak preserved) -> dealer NBJ (streak reset) + BlackjackView._finish unlock
        bot = types.SimpleNamespace(
            get_cog=lambda _n: None, get_channel=lambda _cid: channel
        )
        self.db.credit(self.gid, member.id, 50000)
        config.update_config_patch({"STORY_CONFIG.lie_eater_window_size": 20})
        with patch("cogs.Casino.casino_pve.get_economy_db", return_value=self.db):
            casino_cog = CasinoPvE(bot)

        async def _run():
            # NBJ #1 -> streak 1
            deck_p_nbj = [
                Card("2", "C"),
                Card("7", "D"),
                Card("9", "S"),
                Card("5", "H"),
                Card("K", "S"),
                Card("A", "H"),
            ]
            # Both NBJ (push) -> streak stays 1
            deck_both_nbj = [
                Card("2", "C"),
                Card("7", "D"),
                Card("Q", "S"),
                Card("A", "D"),
                Card("K", "S"),
                Card("A", "H"),
            ]
            # Dealer NBJ with 10 upcard (not Ace) -> streak resets to 0
            deck_d_nbj = [
                Card("2", "C"),
                Card("7", "D"),
                Card("A", "S"),
                Card("K", "D"),
                Card("8", "S"),
                Card("9", "H"),
            ]

            with (
                patch("cogs.Casino.casino_pve.asyncio.sleep", new=AsyncMock()),
                patch(
                    "cogs.Casino.casino_pve.create_deck",
                    side_effect=[deck_p_nbj, deck_both_nbj, deck_d_nbj],
                ),
                patch("cogs.Economy.stories.emit_log", new=AsyncMock()),
            ):
                i1, _, _, _ = _make_inter(member, guild, channel)
                await casino_cog._start_blackjack_from_interaction(i1, 200)
                self.assertEqual(
                    self.db.get_user_story_profile(self.gid, member.id)[
                        "bj_nbj_streak"
                    ],
                    1,
                )

                i2, _, _, _ = _make_inter(member, guild, channel)
                await casino_cog._start_blackjack_from_interaction(i2, 200)
                self.assertEqual(
                    self.db.get_user_story_profile(self.gid, member.id)[
                        "bj_nbj_streak"
                    ],
                    1,
                )

                i3, _, _, _ = _make_inter(member, guild, channel)
                await casino_cog._start_blackjack_from_interaction(i3, 200)
                self.assertEqual(
                    self.db.get_user_story_profile(self.gid, member.id)[
                        "bj_nbj_streak"
                    ],
                    0,
                )

            # Seed 17 more wins (total 19 eligible games in window: 1W from NBJ + 1L from Dealer NBJ + 17W = 19)
            for _ in range(17):
                self.db.play_instant_pve(
                    self.gid, member.id, "coinflip", bet=100, payout=200, won=True
                )

            # 20th game via BlackjackView._finish (player 20 vs dealer 18 -> win -> unlocks Lie Eater!)
            pm = self.db.place_pve_bet(self.gid, member.id, "blackjack", 200)
            bj_view = BlackjackView(
                bot,
                self.gid,
                channel.id,
                member,
                pm["match_id"],
                200,
                deck=[Card("2", "C")],
                player_hand=[Card("K", "H"), Card("Q", "S")],
                dealer_hand=[Card("10", "D"), Card("8", "C")],
                active_users=casino_cog.active_users,
                cog=casino_cog,
            )
            inter_fin, _, _, _ = _make_inter(member, guild, channel)
            channel.send.reset_mock()
            with (
                patch("cogs.Casino.casino_pve.get_economy_db", return_value=self.db),
                patch("cogs.Casino.casino_pve.asyncio.sleep", new=AsyncMock()),
                patch("cogs.Economy.stories.emit_log", new=AsyncMock()) as mock_log_fin,
            ):
                await bj_view._finish(inter_fin)
            channel.send.assert_awaited()
            mock_log_fin.assert_awaited()
            self.assertEqual(
                mock_log_fin.await_args.kwargs["details"]["story_id"], "lie_eater"
            )
            bj_view.stop()

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
