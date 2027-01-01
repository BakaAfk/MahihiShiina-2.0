"""Automated tests for Companion Pets (/pet) and Story v1 coexistence & migration."""

from __future__ import annotations

import io
import random
import sqlite3
import tempfile
import unittest
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from PIL import Image

import config
from cogs.Economy.pet import bag_page, filter_and_sort_pets
from utils.economy_db import EconomyDB, EconomyError, InsufficientFundsError
from utils.pet_card_ui import BUNDLED_FONT_DIR, render_companion_card, render_roll_grid
from utils.story_data import STORY_DEFS, STORY_ORDER
from utils.story_pet_data import (
    MYTHIC_PET_IDS,
    PET_DEFS,
    compute_effective_roll_rates,
    compute_pet_effects,
    compute_roll_cost,
    grow,
)


class TestCompanionPetsAndStoryV1Migration(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_cfg_file = config.CONFIG_FILE
        config.CONFIG_FILE = Path(self._tmpdir.name) / "server_config.json"
        config.reset_setting(None)
        self.db = EconomyDB(Path(self._tmpdir.name) / "economy.db")
        self.gid = 1001
        self.uid = 777

    def tearDown(self):
        config.reset_setting(None)
        config.CONFIG_FILE = self._orig_cfg_file
        self._tmpdir.cleanup()

    # ------------------------------------------------------------------
    # Reverse migration: Story v2 user_stories(grade) -> Story v1 user_stories(tier)
    # ------------------------------------------------------------------
    def test_v2_user_stories_reverse_migration_to_v1_and_idempotency(self):
        v2_path = Path(self._tmpdir.name) / "story_v2_snapshot.db"
        with closing(sqlite3.connect(v2_path)) as conn:
            conn.execute(
                """
                CREATE TABLE user_stories (
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    story_id TEXT NOT NULL,
                    grade INTEGER NOT NULL DEFAULT 1,
                    unlocked_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    PRIMARY KEY (guild_id, user_id, story_id)
                )
                """
            )
            conn.executemany(
                "INSERT INTO user_stories VALUES (?, ?, ?, ?, ?, ?)",
                [
                    ("1001", "888", "sage_eye", 4, 100, 100),
                    (
                        "1001",
                        "888",
                        "supreme_skill",
                        3,
                        110,
                        110,
                    ),  # clamps to tier 4 for (2, 4)
                    ("1001", "888", "lie_eater", 2, 120, 120),
                    ("1001", "888", "rebel_scenario", 2, 130, 130),
                    ("1001", "888", "dao_heart", 1, 140, 140),
                    (
                        "1001",
                        "888",
                        "abyss_dancer",
                        3,
                        150,
                        150,
                    ),  # v2-only, dropped cleanly
                    (
                        "1001",
                        "888",
                        "beast_sovereign",
                        2,
                        160,
                        160,
                    ),  # v2-only, dropped cleanly
                ],
            )
            conn.commit()

        migrated_db = EconomyDB(v2_path)
        with closing(sqlite3.connect(v2_path)) as conn:
            cols = {
                r[1] for r in conn.execute("PRAGMA table_info(user_stories)").fetchall()
            }
        self.assertIn("tier", cols)
        self.assertNotIn("grade", cols)

        prof = migrated_db.get_user_story_profile(1001, 888)
        self.assertEqual(
            set(prof["unlocked"].keys()),
            {
                "sages_eye",
                "industrial_revolution",
                "absolute_strength",
                "mystic_punch",
                "lie_eater",
            },
        )
        self.assertEqual(prof["unlocked"]["sages_eye"]["tier"], 4)
        self.assertEqual(prof["unlocked"]["absolute_strength"]["tier"], 4)
        self.assertEqual(prof["unlocked"]["lie_eater"]["tier"], 2)
        self.assertEqual(prof["unlocked"]["industrial_revolution"]["tier"], 2)
        self.assertEqual(prof["unlocked"]["mystic_punch"]["tier"], 1)

        # Post-migration Story v1 unlock must work cleanly
        migrated_db.credit(1001, 999, 10_000)
        m = migrated_db.place_pve_bet(1001, 999, "mines", 500)
        res = migrated_db.settle_pve_match(
            1001,
            999,
            m["match_id"],
            "mines",
            total_wagered=500,
            payout=2000,
            won=True,
            details={"bombs": 8, "revealed": 8, "cleared_all": True},
        )
        self.assertEqual([u["story_id"] for u in res["story_unlocks"]], ["sages_eye"])
        self.assertEqual(res["story_unlocks"][0]["new_tier"], 4)

        # Re-opening DB is idempotent
        migrated_db_2 = EconomyDB(v2_path)
        prof2 = migrated_db_2.get_user_story_profile(1001, 888)
        self.assertEqual(len(prof2["unlocked"]), 5)

    def test_settle_pve_match_double_settle_no_deadlock(self):
        self.db.credit(self.gid, self.uid, 10_000)
        placed = self.db.place_pve_bet(self.gid, self.uid, "blackjack", 1000)
        first = self.db.settle_pve_match(
            self.gid,
            self.uid,
            placed["match_id"],
            "blackjack",
            total_wagered=1000,
            payout=2000,
            won=True,
            details={"player_natural_bj": False, "is_push": False},
        )
        self.assertEqual(first["balance"], 11_000)
        second = self.db.settle_pve_match(
            self.gid,
            self.uid,
            placed["match_id"],
            "blackjack",
            total_wagered=1000,
            payout=2000,
            won=True,
        )
        self.assertEqual(second["balance"], 11_000)
        self.assertEqual(second["story_win_bonus"], 0)
        self.assertEqual(second["story_unlocks"], [])

    # ------------------------------------------------------------------
    def test_pet_bag_65_species_respects_discord_limits(self):
        self.assertEqual(
            Counter(p["tier"] for p in PET_DEFS.values()),
            {"common": 25, "rare": 15, "epic": 12, "legendary": 8, "mythic": 5},
        )
        for pid in PET_DEFS:
            self.db.grant_companion(self.gid, self.uid, pid)
        bag = self.db.get_pet_bag(self.gid, self.uid)
        self.assertEqual(set(bag["codex"]), set(PET_DEFS))
        pages = [bag_page(bag, page) for page in range(1, 8)]
        for page in pages:
            self.assertLessEqual(len(page), 2000)
        for pet in bag["pets"]:
            self.assertEqual(sum(page.count(f"#{pet['id']} ") for page in pages), 1)
        self.assertEqual(set(STORY_DEFS), set(STORY_ORDER))
        self.assertEqual(
            self.db.get_user_story_profile(self.gid, self.uid)["unlocked"][
                "beast_call"
            ]["tier"],
            4,
        )

    def test_pet_instance_guards_and_stacking(self):
        ids = [self.db.grant_companion(1, 2, "ararycan") for _ in range(4)]
        for iid in ids[:3]:
            self.db.companion_action(1, 2, iid, "equip")
        for iid in (ids[0], ids[3]):
            with self.assertRaises(EconomyError):
                self.db.companion_action(1, 2, iid, "equip")
        with self.assertRaises(EconomyError):
            self.db.companion_action(1, 2, ids[0], "dismantle")
        with self.assertRaises(EconomyError):
            self.db.companion_action(1, 3, ids[3], "equip")
        self.db.companion_action(1, 2, ids[3], "lock")
        with self.assertRaises(EconomyError):
            self.db.companion_action(1, 2, ids[3], "dismantle")
        self.db.companion_chat(1, 2)
        self.db.companion_chat(1, 2)
        self.assertEqual(
            [p["exp"] for p in self.db.get_pet_bag(1, 2)["pets"]], [3, 3, 3, 0]
        )
        self.assertEqual(len(self.db.get_pet_bag(1, 2)["codex"]), 1)
        self.assertEqual(self.db.get_pet_bonuses(1, 2)["work_cd_reduce_pct"], 6)

    def test_pet_growth_and_readonly_queries(self):
        self.assertEqual(self.db.get_pet_bag(1, 2)["pets"], [])
        with self.db._connect() as conn:
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM user_pet_profile").fetchone()[0], 0
            )
        level, exp = grow(1, 100000, 0)
        self.assertEqual(level, 20)
        self.assertGreater(exp, 0)
        self.assertEqual(grow(level, exp, 1)[0], 40)
        self.assertEqual(grow(level, exp, 4), (100, 0))
        for pid, item in PET_DEFS.items():
            effects = compute_pet_effects(
                {"pet_id": pid, "level": 100, "ascension_stage": 4}
            )
            for k, v in item["stats"].items():
                self.assertAlmostEqual(effects[k], 2 * v)

    def test_concurrent_dismantle_preserves_codex(self):
        iid = self.db.grant_companion(1, 2, "ararycan")

        def dismantle(_):
            try:
                self.db.companion_action(1, 2, iid, "dismantle")
                return True
            except EconomyError:
                return False

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(dismantle, range(2))), 1)
        bag = self.db.get_pet_bag(1, 2)
        self.assertEqual(bag["essence"], 5)
        self.assertEqual(bag["codex"], ["ararycan"])
        self.assertEqual(bag["pets"], [])

    def test_companion_migration_atomic_across_guilds(self):
        path = Path(self._tmpdir.name) / "legacy.db"
        with closing(sqlite3.connect(path)) as conn:
            conn.executescript("""
            CREATE TABLE user_pet_profile (guild_id TEXT,user_id TEXT,essence INTEGER);
            INSERT INTO user_pet_profile VALUES('1','2',400),('3','4',500);
            CREATE TABLE user_pets(id INTEGER);
            INSERT INTO user_pets VALUES (1),(2);
            CREATE TABLE user_companion_codex (id INTEGER);
            """)
        with self.assertRaises(sqlite3.OperationalError):
            EconomyDB(path)
        with closing(sqlite3.connect(path)) as conn:
            self.assertEqual(
                conn.execute("SELECT sum(essence) FROM user_pet_profile").fetchone()[0],
                900,
            )
            self.assertEqual(
                conn.execute("SELECT count(*) FROM user_pets").fetchone()[0], 2
            )
            conn.execute("DROP TABLE user_companion_codex")
            conn.execute("DROP TABLE user_pets")
        eco = EconomyDB(path)
        for gid, uid in ((1, 2), (3, 4)):
            self.assertEqual(
                eco.get_pet_bag(gid, uid),
                {"essence": 0, "slots": [], "pets": [], "codex": []},
            )
            eco.grant_companion(gid, uid, "ararycan")
            eco.credit(gid, uid, 100)
        with eco._connect(write=True) as conn:
            conn.execute("CREATE TABLE user_pets(id INTEGER)")
        for _ in range(2):
            eco = EconomyDB(path)
            for gid, uid in ((1, 2), (3, 4)):
                self.assertEqual(eco.get_pet_bag(gid, uid)["codex"], ["ararycan"])
                self.assertEqual(eco.get_wallet(gid, uid)["balance"], 100)

    def test_roll_rates_hard_caps_and_cost_discount(self):
        # Even with DS0 Error (+100%), Rally Banner (x1.5), Oldest Dream (+35%) and Acid (x5),
        # Legendary is hard-capped at 5.0% and Mythic at 1.0%.
        rates = compute_effective_roll_rates(
            error_pct=100,
            rally_banner_active=True,
            oldest_dream_pct=35,
            acid_active=True,
        )
        self.assertLessEqual(rates["legendary"], 5.0)
        self.assertLessEqual(rates["mythic"], 1.0)
        self.assertAlmostEqual(sum(rates.values()), 100.0, places=3)

        # Unbroken Vow discounts: Tier 2 = -150/roll, Tier 4 = -500/roll, scaled by Oldest Dream
        self.assertEqual(compute_roll_cost(1, unbroken_vow_tier=0), (1500, 1500, 0))
        self.assertEqual(compute_roll_cost(10, unbroken_vow_tier=0), (15000, 15000, 0))
        self.assertEqual(compute_roll_cost(1, unbroken_vow_tier=2), (1350, 1500, 150))
        self.assertEqual(
            compute_roll_cost(1, unbroken_vow_tier=2, oldest_dream_pct=35),
            (1298, 1500, 202),
        )
        self.assertEqual(
            compute_roll_cost(10, unbroken_vow_tier=4, oldest_dream_pct=35),
            (8250, 15000, 6750),
        )

    def test_roll_companions_pity_acid_stories_and_concurrency(self):
        # Concurrency guard: with only 1,500 SC, only 1 of 2 simultaneous x1 rolls may succeed
        self.db.credit(self.gid, self.uid, 1500)

        def try_roll(_):
            try:
                self.db.roll_companions(self.gid, self.uid, 1, rng=random.Random(42))
                return True
            except InsufficientFundsError:
                return False

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(try_roll, range(2))), 1)
        self.assertEqual(self.db.get_wallet(self.gid, self.uid)["balance"], 0)
        self.assertEqual(len(self.db.get_pet_bag(self.gid, self.uid)["pets"]), 1)

        # Deterministic fixed RNG returning 0.999 (always natural common) tests Epic pity at roll 15
        class _LowRng(random.Random):
            def random(self) -> float:
                return 0.999

        self.db.credit(self.gid, self.uid, 200_000)
        # Already did 1 roll (pity_epic == 1 or 0 if epic); reset cleanly with fresh user
        uid2 = 778
        self.db.credit(self.gid, uid2, 50_000)
        r10 = self.db.roll_companions(self.gid, uid2, 10, rng=_LowRng(0))
        self.assertEqual(r10["cost"], 15000)
        self.assertEqual(r10["pity"]["epic"], 10)
        for _ in range(4):
            self.db.roll_companions(self.gid, uid2, 1, rng=_LowRng(0))
        r15 = self.db.roll_companions(self.gid, uid2, 1, rng=_LowRng(0))
        self.assertEqual(r15["pulls"][0]["tier"], "epic")
        self.assertEqual(r15["pulls"][0]["pity_triggered"], "epic")
        self.assertEqual(r15["pity"]["epic"], 0)

        # Rally Banner unlocks when x10 hits >= 2 Legendary+
        class _HighRng(random.Random):
            def random(self) -> float:
                return 0.0001  # always natural mythic

        uid3 = 779
        self.db.credit(self.gid, uid3, 30_000)
        r_myth = self.db.roll_companions(self.gid, uid3, 10, rng=_HighRng(1))
        unlocked_ids = {u["story_id"] for u in r_myth["story_unlocks"]}
        self.assertIn("rally_banner", unlocked_ids)
        self.assertIn("unbroken_vow", unlocked_ids)

        # Grant all 5 Mythics -> upgrades Unbroken Vow to Tier 4 (-500/roll)
        for mpid in MYTHIC_PET_IDS:
            self.db.grant_companion(self.gid, uid3, mpid)
        pv = self.db.get_pet_roll_preview(self.gid, uid3)
        self.assertEqual(pv["unbroken_vow_tier"], 4)
        self.assertEqual(pv["roll_1_cost"], 1000)
        self.assertEqual(pv["roll_10_cost"], 10000)

        # Essence -> Vé Epic+ exchange & guaranteed Epic+ pull
        with self.db._lock, self.db._connect(write=True) as conn:
            conn.execute(
                "UPDATE user_pet_profile SET essence = 500 WHERE guild_id=? AND user_id=?",
                (str(self.gid), str(uid3)),
            )
        ex = self.db.exchange_essence_for_epic_ticket(self.gid, uid3, 1)
        self.assertEqual(ex["epic_tickets"], 1)
        self.assertEqual(ex["essence_left"], 0)
        rtick = self.db.roll_companions(
            self.gid, uid3, 1, use_epic_ticket=True, rng=_LowRng(0)
        )
        self.assertEqual(rtick["cost"], 0)
        self.assertEqual(rtick["pulls"][0]["tier"], "epic")
        self.assertEqual(rtick["pulls"][0]["pity_triggered"], "ticket")

    def test_pet_card_ui_renders_all_rarity_frames_and_grid(self):
        sample_ids = [
            ("ararycan", "common"),
            ("eevee", "rare"),
            ("chibi_elysia", "epic"),
            ("cuu_vi", "legendary"),
            ("acid", "mythic"),
            ("happy", "common"),  # placeholder fallback without image asset
        ]
        pulls = []
        for idx, (pid, tier) in enumerate(sample_ids, 1):
            png = render_companion_card(pid, instance_id=idx, is_new=True)
            im = Image.open(io.BytesIO(png))
            self.assertEqual(im.format, "PNG")
            self.assertEqual(im.size, (420, 560))
            pulls.append({"id": idx, "pet_id": pid, "tier": tier, "is_new": idx <= 3})

        grid_png = render_roll_grid(pulls + pulls[:4], subtitle="Test x10")
        grid_im = Image.open(io.BytesIO(grid_png))
        self.assertEqual(grid_im.format, "PNG")
        self.assertGreater(grid_im.width, 1000)
        self.assertGreater(grid_im.height, 600)
        self.assertTrue((BUNDLED_FONT_DIR / "DejaVuSans.ttf").is_file())
        self.assertTrue((BUNDLED_FONT_DIR / "DejaVuSans-Bold.ttf").is_file())

    def test_bag_filters_sorting_and_party_summary(self):
        c1 = self.db.grant_companion(self.gid, self.uid, "ararycan")
        c2 = self.db.grant_companion(self.gid, self.uid, "ararycan")
        r1 = self.db.grant_companion(self.gid, self.uid, "catcake")
        m1 = self.db.grant_companion(self.gid, self.uid, "acid")
        self.db.companion_action(self.gid, self.uid, m1, "equip")
        self.db.companion_action(self.gid, self.uid, r1, "lock")
        with self.db._lock, self.db._connect(write=True) as conn:
            conn.execute(
                "UPDATE user_companion_instances SET level=20 WHERE id=?", (c1,)
            )

        bag = self.db.get_pet_bag(self.gid, self.uid)
        self.assertEqual(
            [p["id"] for p in filter_and_sort_pets(bag, filter_key="equipped")], [m1]
        )
        self.assertEqual(
            [p["id"] for p in filter_and_sort_pets(bag, filter_key="locked")], [r1]
        )
        self.assertEqual(
            [p["id"] for p in filter_and_sort_pets(bag, filter_key="ascendable")], [c1]
        )
        self.assertEqual(
            {p["id"] for p in filter_and_sort_pets(bag, filter_key="dupes")}, {c1, c2}
        )
        self.assertEqual(
            filter_and_sort_pets(bag, filter_key="all", sort_key="tier")[0]["id"], m1
        )
        self.assertEqual(
            filter_and_sort_pets(bag, filter_key="all", sort_key="level")[0]["id"], c1
        )
        self.assertEqual(
            filter_and_sort_pets(bag, filter_key="all", sort_key="newest")[0]["id"], m1
        )

        summary = self.db.get_pet_party_summary(self.gid, self.uid)
        self.assertEqual(summary["slot_cap"], 3)
        self.assertEqual([p["id"] for p in summary["equipped"]], [m1])
        self.assertGreater(summary["stats"]["atk"], 0)

    def test_bulk_dismantle_protections_duplicates_and_concurrency(self):
        # 3 ararycan (common): #1 equipped, #2 Lv.5 (leveled), #3 Lv.1 (eligible)
        c1 = self.db.grant_companion(self.gid, self.uid, "ararycan")
        c2 = self.db.grant_companion(self.gid, self.uid, "ararycan")
        c3 = self.db.grant_companion(self.gid, self.uid, "ararycan")
        # 2 bangboo (common): both Lv.1 unlocked -> keep_duplicates=1 should dismantle 1
        b1 = self.db.grant_companion(self.gid, self.uid, "bangboo")
        b2 = self.db.grant_companion(self.gid, self.uid, "bangboo")
        # 1 catcake (rare) locked -> protected
        r1 = self.db.grant_companion(self.gid, self.uid, "catcake")
        # 1 ryuk (rare) unlocked Lv.1
        r2 = self.db.grant_companion(self.gid, self.uid, "ryuk")

        self.db.companion_action(self.gid, self.uid, c1, "equip")
        self.db.companion_action(self.gid, self.uid, r1, "lock")
        with self.db._lock, self.db._connect(write=True) as conn:
            conn.execute(
                "UPDATE user_companion_instances SET level=5 WHERE id=?", (c2,)
            )

        # Preview duplicate cleanup for common/rare (keep 1/species, exclude leveled)
        pv = self.db.preview_bulk_dismantle(
            self.gid, self.uid, tiers=("common", "rare"), keep_duplicates=1
        )
        # c3 (dupe ararycan Lv.1) + b2 (dupe bangboo Lv.1) => 2 commons = 10 essence
        self.assertEqual(pv["count"], 2)
        self.assertEqual(pv["essence_gain"], 10)
        self.assertEqual(set(pv["instance_ids"]), {c3, b2})

        # Concurrent bulk dismantle on same preset -> only 1 succeeds, zero double essence!
        def run_bulk(_):
            try:
                return self.db.bulk_dismantle_companions(
                    self.gid, self.uid, tiers=("common", "rare"), keep_duplicates=1
                )["essence_gained"]
            except EconomyError:
                return 0

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(run_bulk, range(2))), [0, 10])

        # Manual instance_ids attempt including equipped c1, locked r1, unlocked b1 & r2
        res = self.db.bulk_dismantle_companions(
            self.gid, self.uid, instance_ids=[c1, r1, b1, r2]
        )
        self.assertEqual(set(res["removed_ids"]), {b1, r2})
        self.assertEqual(res["essence_gained"], 5 + 12)
        bag = self.db.get_pet_bag(self.gid, self.uid)
        self.assertEqual(bag["essence"], 27)
        self.assertEqual({p["id"] for p in bag["pets"]}, {c1, c2, r1})
        # Codex still preserves all 4 species even though bangboo & ryuk were dismantled
        self.assertEqual(set(bag["codex"]), {"ararycan", "bangboo", "catcake", "ryuk"})
