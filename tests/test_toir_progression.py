"""Offline coverage for the TOIR progression changes."""

import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from pve.combat.builders import build_boss_battle, build_monster_battle
from pve.combat.engine import (
    _apply_damage_to_enemy,
    _check_player_low_hp_and_lethal,
    _heal_unit,
)
from pve.coop import is_member_coop_eligible
from pve.raid import compute_raid_settlement_rewards
from pve.stats import build_expected_player_stats
from utils.economy_db import EconomyDB, EconomyError, InsufficientFundsError
from utils.pathway_data import PATHWAYS
from utils.pve_db import PveDB


class Progression(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "test.db"
        self.eco = EconomyDB(self.path)
        self.db = PveDB(self.eco)

    def destiny(self, user, code, layer="breakthrough"):
        with self.eco._lock, self.eco._connect(write=True) as conn:
            conn.execute(
                "INSERT INTO user_destinies(guild_id,user_id,layer,destiny_code,rarity,created_at) VALUES ('1',?,?,?,'orange',1)",
                (str(user), layer, code),
            )

    def test_zero_sum(self):
        self.destiny(2, "chi_mot_con_duong")
        for user, amount, due in [(3, 100000, 9100), (4, 100006, 9101)]:
            self.destiny(user, "ngai_vang_troi_cao")
            self.eco.credit(1, user, amount)
            before = self.eco.get_wallet(1, 2)["balance"]
            now = user * 6000
            quote = self.eco.check_steal_cccd_ready(1, 2, user, now_override=now)
            self.assertEqual(quote["est_payout"], due)
            self.eco.attempt_steal_cccd(1, 2, user, success_chance=1, now_override=now)
            self.assertEqual(self.eco.get_wallet(1, 2)["balance"] - before, due)
            with self.eco._lock, self.eco._connect(write=True) as conn:
                conn.execute("DELETE FROM user_destinies WHERE user_id=?", (str(user),))
            loan = self.eco.get_cccd_loan(1, user)
            assert loan is not None
            for field in ("borrowed_amount", "redeem_total", "debt_remaining"):
                self.assertEqual(loan[field], due)

    def test_peaceful(self):
        self.destiny(2, "cong_dan_mau_muc", "innate")
        self.eco.credit(1, 3, 100000)
        with self.assertRaises(EconomyError):
            self.eco.attempt_steal_cccd(1, 2, 3, success_chance=1)
        self.assertIsNone(self.eco.get_cccd_loan(1, 3))
        self.assertEqual(
            self.eco.claim_work(1, 2, reward=100, cooldown_sec=60, path_pet_pct=0)[
                "reward"
            ],
            125,
        )

    def test_work_stages(self):
        self.destiny(2, "gia_tri_thang_du", "innate")
        self.eco.credit(1, 2, 50000)
        self.eco.claim_work(1, 2, reward=1500, cooldown_sec=60, path_pet_pct=0)
        with self.eco._lock, self.eco._connect(write=True) as conn:
            self.eco._try_unlock_story_locked(
                conn, "1", "2", "industrial_revolution", 1, self.eco._story_cfg(), 1
            )
            conn.execute("UPDATE wallets SET last_work_ts=0")
        self.assertEqual(self.eco.get_story_modifiers(1, 2)["highest_tier"], 5)
        self.assertEqual(
            self.eco.claim_work(1, 2, reward=100, cooldown_sec=60, path_pet_pct=0)[
                "reward"
            ],
            363,
        )

    def test_hunt_day(self):
        def hunt(count, now):
            with self.eco._lock, self.eco._connect(write=True) as conn:
                return self.db._credit_sc_locked(
                    conn, "1", "2", [100] * count, source="san_yeu", now=now
                )[0]

        midnight = 20000 * 86400 + 17 * 3600
        self.assertEqual(hunt(96, midnight - 2), 9600)
        self.eco = EconomyDB(self.path)
        self.db = PveDB(self.eco)
        self.assertEqual(hunt(97, midnight - 1), 6025)
        self.assertEqual(hunt(1, midnight), 100)

    def test_concurrent_spirit(self):
        self.db.choose_initial_school(1, 2, "kiem_tu")
        self.eco.credit(1, 2, 1)

        def upgrade(_):
            try:
                return self.db.spirit_body(1, 2, "hp")["cost"]
            except InsufficientFundsError:
                return 0

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(upgrade, range(2))), [0, 1])
        self.assertEqual(self.db.spirit_body(1, 2)["levels"]["hp_lv"], 1)
        self.assertEqual(self.eco.get_wallet(1, 2)["balance"], 0)

    def test_path_backfill(self):
        with self.eco._lock, self.eco._connect(write=True) as conn:
            self.eco._ensure_pathway_row(conn, "1", "2", 1)
            for pid in PATHWAYS:
                conn.execute(
                    "UPDATE user_pathways SET pathway_id=?,sequence_num=0", (pid,)
                )
        for _ in range(2):
            eco = EconomyDB(self.path)
            with eco._lock, eco._connect(write=False) as conn:
                self.assertEqual(
                    eco._get_unlocked_story_tiers_locked(conn, "1", "2"),
                    {"divine_time": 2, "king_of_paths": 5},
                )

    def test_raid_rank(self):
        party = [
            {
                "user_id": str(i),
                "damage": 500 - i,
                "level": 50,
                "realm_idx": 6,
                "account_age_days": 30 if i else 1,
            }
            for i in range(5)
        ]
        for n, chests in [(4, ["kim", "kim"]), (5, ["thien_dao"])]:
            rewards = compute_raid_settlement_rewards(party[:n], killed=True)
            self.assertEqual(rewards[0].user_id, "1")
            self.assertEqual(rewards[0].chests, chests)
            self.assertEqual(rewards[-1].rank, 0)

    def test_shared_work(self):
        for uid in (3, 4):
            self.eco.claim_work(1, uid, reward=100, cooldown_sec=60)
        self.assertEqual(set(self.eco.start_work_group(1, 2)), {"3", "4"})
        res = self.eco.claim_work(1, 2, reward=2100, cooldown_sec=60)
        self.assertEqual(res["reward"], 700)
        for uid in (3, 4):
            self.assertEqual(self.eco.get_wallet(1, uid)["balance"], 800)
        self.assertNotIn(
            "world_shock", self.eco.get_user_story_profile(1, 2)["unlocked"]
        )
        self.assertEqual(self.eco.clear_gray_acquired_destinies(1, 3), 1)
        with self.eco._lock, self.eco._connect(write=True) as conn:
            conn.execute("UPDATE wallets SET last_work_ts=0")
        self.assertEqual(
            self.eco.claim_work(1, 2, reward=100, path_pet_pct=0, cooldown_sec=60)[
                "reward"
            ],
            65,
        )
        self.assertEqual(self.eco.clear_gray_acquired_destinies(1, 4), 1)
        self.assertEqual(self.eco.get_cultivation_profile(1, 2)["acquired"], [])

    def test_interest(self):
        self.destiny(2, "ky_quan_thu_tam")
        self.eco.credit(1, 2, 400000)
        with patch("utils.economy_db.time.time", return_value=1800000000):
            self.eco.bank_move(1, 2, 300000, direction="deposit")
            self.assertEqual(
                self.eco.claim_daily(
                    1,
                    2,
                    base=100,
                    streak_bonus=0,
                    streak_cap=100,
                    today_override="2027-01-01",
                )["interest"],
                0,
            )
        with patch("utils.economy_db.time.time", return_value=1800300000):
            self.assertEqual(
                self.eco.claim_daily(
                    1,
                    2,
                    base=100,
                    streak_bonus=0,
                    streak_cap=100,
                    today_override="2027-01-04",
                )["interest"],
                5000,
            )

    def test_merchant_rollback_and_race(self):
        item = self.eco.create_shop_item(1, name="Test", price=100, max_per_user=100)[
            "id"
        ]
        self.eco.set_timed_buff(1, 2, "wandering_merchant", 7200)
        with self.assertRaises(InsufficientFundsError):
            self.eco.buy_shop_item(1, 2, item, quantity=10)
        self.eco.credit(1, 2, 2000)

        def buy(_):
            return self.eco.buy_shop_item(1, 2, item, quantity=10, discount_pct=10)[
                "total_price"
            ]

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(buy, range(2))), [860, 900])

    def test_food_daily_limits(self):
        self.eco.seed_default_shop_items(1)
        item = next(
            x["id"]
            for x in self.eco.list_shop_items(1)
            if x["effect_code"] == "pet_food_small"
        )
        self.eco.credit(1, 2, 10000)
        iid = self.eco.grant_companion(1, 2, "ararycan")
        self.eco.buy_shop_item(1, 2, item, quantity=5)
        self.eco.companion_action(1, 2, iid, "small")
        self.assertEqual(self.eco.get_pet_bag(1, 2)["pets"][0]["level"], 3)
        with self.assertRaises(EconomyError):
            self.eco.buy_shop_item(1, 2, item)
        self.assertEqual(self.eco.get_wallet(1, 2)["balance"], 8000)

    def test_raid_cannot_execute_and_revive_only_once(self):
        stats = build_expected_player_stats(50, "kiem_tu", "trong_kiem")
        stats.effect_codes.extend(
            [
                "indescribable_distance",
                "perpetual_matrix",
                "perpetual_matrix",
                "divine_skull_indulgence",
                "final_dragon_apocalypse",
            ]
        )
        stats.healing_pct = 20
        state = build_boss_battle(stats, 50)
        player = state.player
        player.cur_hp = 1
        self.assertEqual(_heal_unit(player, 100), 120)
        self.assertTrue(player.dragon_opener("signature"))
        self.assertFalse(player.dragon_opener("signature"))
        self.assertTrue(player.dragon_opener("weapon_skill"))
        start = player.cdmg
        for _ in range(20):
            player.companion_crit()
        self.assertEqual(player.cdmg, start + 36)
        state.mode = "raid"
        state.enemy.cur_hp = 5
        _apply_damage_to_enemy(state, 1)
        self.assertEqual(state.enemy.cur_hp, 4)
        state.mode = "boss"
        _apply_damage_to_enemy(state, 1)
        self.assertEqual(state.enemy.cur_hp, 0)
        player.cur_hp = 0
        self.assertFalse(_check_player_low_hp_and_lethal(state))
        self.assertEqual(player.cur_hp, 1)
        player.cur_hp = 0
        self.assertTrue(_check_player_low_hp_and_lethal(state))

    def test_farm_levels_and_party(self):
        for i, level in enumerate([1, 15, 25, 35, 45], 1):
            self.assertFalse(
                is_member_coop_eligible(level - 1, "kiem_tu", [], f"farm_{i}")[0]
            )
            self.assertTrue(
                is_member_coop_eligible(level, "kiem_tu", [], f"farm_{i}")[0]
            )
        members = [{"user_id": i} for i in (2, 3)]
        for user in (2, 3):
            self.db.choose_initial_school(1, user, "kiem_tu")
        with self.assertRaises(EconomyError):
            self.db.run_and_settle_coop_dungeon(1, "farm_2", 2, members, seed=100)
        result = self.db.run_and_settle_coop_dungeon(1, "farm_1", 2, members, seed=100)
        self.assertEqual(result["dungeon_id"], "farm_1")
        self.assertEqual(len(result["member_rewards"]), 2 if result["won"] else 0)

    def test_craft_race(self):
        self.db.choose_initial_school(1, 2, "kiem_tu")
        with self.eco._lock, self.eco._connect(write=True) as conn:
            conn.execute("UPDATE user_cultivation SET exp=1000000,realm_idx=7")
        self.db.admin_give_resource(1, 2, "linh_van_thach", 25)

        def craft(_):
            try:
                return self.db.craft_set_piece(1, 2, "thien_ha", "boots")["rarity"]
            except EconomyError:
                return "failed"

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(craft, range(2))), ["do", "failed"])
        self.assertEqual(self.db.get_character_state(1, 2)["linh_van_thach"], 0)

    def test_battle_buff_single_use(self):
        self.db.choose_initial_school(1, 2, "kiem_tu")
        self.eco.seed_default_shop_items(1)
        item = next(
            x["id"]
            for x in self.eco.list_shop_items(1)
            if x["effect_code"] == "pve_buff_atk"
        )
        self.eco.credit(1, 2, 2000)
        self.eco.buy_shop_item(1, 2, item, quantity=2)
        self.eco.activate_battle_buff(1, 2, "pve_buff_atk")
        with self.assertRaises(EconomyError):
            self.eco.activate_battle_buff(1, 2, "pve_buff_atk")
        self.assertEqual(self.eco.count_inventory_by_effect(1, 2, "pve_buff_atk"), 1)
        with self.assertRaises(EconomyError):
            self.db.execute_hunt_batch(1, 2, floor=49)
        self.assertIsNotNone(self.eco.get_active_buff(1, 2, "pve_next"))
        with patch(
            "utils.pve_db.build_monster_battle", wraps=build_monster_battle
        ) as build:
            self.db.execute_hunt_batch(1, 2, runs=2, seed=2)
            first, second = build.call_args_list
            self.assertEqual(first.args[0].atk, round(second.args[0].atk * 1.1))
        self.assertIsNone(self.eco.get_active_buff(1, 2, "pve_next"))

    def test_overload_and_dancer(self):
        self.destiny(2, "qua_tai_dong_co", "innate")
        self.destiny(2, "vu_cong_thiet_hai")
        with (
            patch("utils.economy_db.time.time", return_value=1800000000),
            patch("utils.economy_mixins.cultivation.secrets.randbelow", return_value=0),
        ):
            res = self.eco.claim_work(
                1, 2, reward=100, cooldown_sec=1800, path_pet_pct=0
            )
            self.assertEqual(res["next_work_ts"] - 1800000000, round(1800 * 0.69) * 2)
            with self.assertRaises(EconomyError):
                self.eco.claim_work(1, 2, reward=100, cooldown_sec=1800, path_pet_pct=0)

    def test_concurrent_hunt_boundary(self):
        def hunt(count):
            with self.eco._lock, self.eco._connect(write=True) as conn:
                return self.db._credit_sc_locked(
                    conn, "1", "2", [100] * count, source="san_yeu", now=1800000000
                )[0]

        self.assertEqual(hunt(95), 9500)
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(hunt, [2, 3])), 400)
        self.assertEqual(self.eco.get_wallet(1, 2)["balance"], 9900)

    def test_hunt_losses_do_not_consume_brackets(self):
        self.db.choose_initial_school(1, 2, "kiem_tu")
        outcomes = iter(["won", "lost", "won", "lost", "won"])

        def finish(state, rng):
            state.status = next(outcomes)

        loot = SimpleNamespace(
            raw_sc=100, raw_tuvi=1, huyen_thiet=0, items=[], cam_pity_after=0
        )
        with patch("utils.pve_db.time.time", return_value=1800000000):
            with self.eco._lock, self.eco._connect(write=True) as conn:
                self.db._credit_sc_locked(
                    conn, "1", "2", [100] * 95, source="san_yeu", now=1800000000
                )
            with (
                patch("utils.pve_db.run_auto_battle", side_effect=finish),
                patch("utils.pve_db.roll_hunt_loot", return_value=loot),
            ):
                res = self.db.execute_hunt_batch(1, 2, runs=5, seed=101)
        self.assertEqual(res["wins"], 3)
        self.assertEqual(res["daily_hunt_wins"], 98)
        self.assertEqual(res["sc_gained"], 250)

    def test_path_legacy_migration(self):
        with self.eco._lock, self.eco._connect(write=True) as conn:
            conn.execute("DROP TRIGGER sync_pathway_UPDATE")
            self.eco._ensure_pathway_row(conn, "1", "2", 1)
            conn.execute(
                """UPDATE user_pathways SET pathway_id='phong_phap',sequence_num=4,
                digestion=77,materials=10,material_pity=14,stash_json=?""",
                ('["thong_tri_vn","thong_tri_vn"]',),
            )
        for _ in range(2):
            eco = EconomyDB(self.path)
            profile = eco.get_pathway_profile(1, 2)
            self.assertEqual(profile["unlocked"], {"chung_mat": 4})
            self.assertEqual(profile["stash"], ["oldest_dream", "oldest_dream"])
            self.assertEqual(
                (profile["digestion"], profile["materials"], profile["material_pity"]),
                (77, 10, 14),
            )

    def test_pr12_user_pathway_progress_schema_migration(self):
        with tempfile.TemporaryDirectory() as td:
            legacy_db = Path(td) / "pr12.db"
            eco0 = EconomyDB(legacy_db)
            with eco0._lock, eco0._connect(write=True) as conn:
                conn.execute("DROP TRIGGER IF EXISTS sync_pathway_INSERT")
                conn.execute("DROP TRIGGER IF EXISTS sync_pathway_UPDATE")
                conn.execute("DROP TABLE user_pathway_progress")
                conn.execute(
                    """CREATE TABLE user_pathway_progress (
                        guild_id TEXT NOT NULL,
                        user_id TEXT NOT NULL,
                        pathway_id TEXT NOT NULL,
                        sequence_num INTEGER NOT NULL DEFAULT 9,
                        digestion INTEGER NOT NULL DEFAULT 0,
                        materials INTEGER NOT NULL DEFAULT 0,
                        updated_at INTEGER NOT NULL,
                        PRIMARY KEY (guild_id, user_id, pathway_id)
                    )"""
                )
                eco0._ensure_pathway_row(conn, "1", "10", 1)
                conn.execute(
                    """UPDATE user_pathways
                       SET pathway_id='phong_phap', sequence_num=4, digestion=50,
                           materials=2, material_pity=7, stash_json='["thong_tri_vn"]'
                       WHERE guild_id='1' AND user_id='10'"""
                )
                conn.execute(
                    """INSERT INTO user_pathway_progress
                       (guild_id, user_id, pathway_id, sequence_num, digestion, materials, updated_at)
                       VALUES ('1','10','phong_phap',4,50,2,1),
                              ('1','10','thong_tri_vn',6,30,1,1),
                              ('1','10','fool',0,100,5,1)"""
                )

            for _ in range(2):
                eco = EconomyDB(legacy_db)
                prof = eco.get_pathway_profile(1, 10)
                self.assertEqual(prof["pathway_id"], "chung_mat")
                self.assertEqual(
                    prof["unlocked"], {"chung_mat": 4, "oldest_dream": 6, "fool": 0}
                )
                self.assertIn(
                    "divine_time", eco.get_user_story_profile(1, 10)["unlocked"]
                )

    def test_spirit_essence_and_ascension_rollback(self):
        self.db.choose_initial_school(1, 2, "kiem_tu")
        iid = self.eco.grant_companion(1, 2, "ararycan")
        with self.eco._lock, self.eco._connect(write=True) as conn:
            conn.execute("UPDATE user_pet_profile SET essence=46")
            conn.execute(
                "UPDATE user_companion_instances SET level=60,ascension_stage=2"
            )
        self.assertEqual(self.db.spirit_body(1, 2, "hp", essence=True)["cost"], 1)
        with self.assertRaises(EconomyError):
            self.eco.companion_action(1, 2, iid, "ascend")
        self.assertEqual(self.eco.get_pet_bag(1, 2)["essence"], 45)
        with self.eco._lock, self.eco._connect(write=True) as conn:
            conn.execute("UPDATE pve_characters SET hat_giong_ky_uc=1")
        self.eco.companion_action(1, 2, iid, "ascend")
        self.assertEqual(self.eco.get_pet_bag(1, 2)["essence"], 0)
        self.assertEqual(self.db.get_character_state(1, 2)["hat_giong_ky_uc"], 0)
