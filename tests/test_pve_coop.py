"""Offline unit tests for PvE Co-op dungeons, boss phases, party roles, and rewards."""

from __future__ import annotations

import random
import unittest

from pve.coop import (
    classify_member_role,
    get_coop_dungeon,
    is_member_coop_eligible,
    list_coop_dungeons,
    roll_coop_member_rewards,
    run_coop_dungeon_battle,
)
from pve.items import generate_item
from pve.stats import aggregate_character_stats


class PveCoopTests(unittest.TestCase):
    def _build_party(self, level: int = 50) -> list[dict[str, object]]:
        specs = [
            (1, "Kiếm Khách", "kiem_tu", "truong_kiem", "kiem_nang"),
            (2, "Thủ Lĩnh", "binh_gia", "truong_thuong", "ho_thuan"),
            (3, "Hỗ Trợ", "nho_gia", "ngoc_but", "nhu_y"),
            (4, "Phù Sư", "phu_luc", "phu_but", "duong_kiem_ho_lo"),
        ]
        rng = random.Random(2026)
        party: list[dict[str, object]] = []
        for uid, name, school_id, weapon_id, offhand_id in specs:
            items = [
                {
                    "id": f"w_{uid}",
                    "slot": "weapon",
                    "base_type": weapon_id,
                    "rarity": "cam",
                    "ilv": level,
                    "quality": 0.9,
                    "enhance": 12,
                    "affixes": [
                        {"id": "atk_pct", "val": 12.0},
                        {"id": "crit", "val": 10.0},
                    ],
                },
                {
                    "id": f"o_{uid}",
                    "slot": "offhand",
                    "base_type": offhand_id,
                    "rarity": "cam",
                    "ilv": level,
                    "quality": 0.9,
                    "enhance": 12,
                    "affixes": [
                        {"id": "hp_pct", "val": 12.0},
                        {"id": "spd", "val": 10},
                    ],
                },
                generate_item(level, "cam", rng, slot="armor", school_id=school_id),
                generate_item(level, "cam", rng, slot="helm", school_id=school_id),
                generate_item(level, "cam", rng, slot="boots", school_id=school_id),
            ]
            stats = aggregate_character_stats(level, school_id, items)
            party.append({"user_id": str(uid), "name": name, "stats": stats})
        return party

    def test_dungeon_catalog_eligibility_and_role_classification(self):
        dungeons = list_coop_dungeons()
        self.assertGreaterEqual(len(dungeons), 1)
        first_id = str(dungeons[0]["id"])
        self.assertIsNotNone(get_coop_dungeon(first_id))
        with self.assertRaises(ValueError):
            get_coop_dungeon("nonexistent_dungeon_id")

        ok_low, _ = is_member_coop_eligible(10, "kiem_tu", set())
        self.assertFalse(ok_low)
        ok_no_school, _ = is_member_coop_eligible(50, None, {50})
        self.assertFalse(ok_no_school)
        ok_ready, _ = is_member_coop_eligible(50, "kiem_tu", {50})
        self.assertTrue(ok_ready)

        tank_code, _ = classify_member_role("binh_gia", "ho_thuan", False)
        self.assertEqual(tank_code, "tank")
        healer_code, _ = classify_member_role("nho_gia", "duong_kiem_ho_lo", False)
        self.assertEqual(healer_code, "support")
        dps_code, _ = classify_member_role("kiem_tu", None, True)
        self.assertEqual(dps_code, "dps")

    def test_all_coop_dungeons_run_deterministically_and_roll_rewards(self):
        party = self._build_party(level=50)
        for dcfg in list_coop_dungeons():
            did = str(dcfg["id"])
            with self.subTest(dungeon_id=did):
                res1 = run_coop_dungeon_battle(did, party, random.Random(4242))
                res2 = run_coop_dungeon_battle(did, party, random.Random(4242))

                self.assertEqual(res1.to_dict(), res2.to_dict())
                self.assertEqual(res1.dungeon_id, did)
                self.assertGreaterEqual(res1.turns_elapsed, 1)
                self.assertGreaterEqual(res1.phases_reached, 1)
                self.assertEqual(len(res1.member_stats), len(party))
                self.assertIn(res1.mvp_user_id, {str(m["user_id"]) for m in party})
                self.assertTrue(res1.full_log)

                reward = roll_coop_member_rewards(
                    did,
                    random.Random(99),
                    player_level=50,
                    school_id="kiem_tu",
                    is_mvp=True,
                    mf_pct=15.0,
                    cam_pity=0,
                )
                self.assertIn("items", reward)
                self.assertGreaterEqual(int(reward.get("sc_coin", 0)), 0)
