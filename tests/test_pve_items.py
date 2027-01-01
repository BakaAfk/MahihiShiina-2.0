from __future__ import annotations

import random
import unittest
from collections import Counter
from typing import Any

from pve.data import get_game_data
from pve.forge import (
    ForgeError,
    attempt_enhance,
    craft_mythic_item,
    dismantle_yield,
    enhance_step_cost,
    execute_hoanhinh,
    execute_reroll,
    execute_transfer,
)
from pve.items import compute_item_main_stats, generate_item, slot_affix_pool
from pve.loot import roll_rarity


class TestPveItemsAndForge(unittest.TestCase):
    def test_deterministic_item_generation_and_affix_pools(self):
        """SPEC §12.3: Seed cố định -> xác định; affix không trùng, đúng pool ô, đúng khoảng; set/unique chuẩn."""
        gd = get_game_data()
        it1 = generate_item(
            35,
            "cam",
            random.Random(12345),
            slot="weapon",
            school_id="kiem_tu",
            item_id="fixed1",
        )
        it2 = generate_item(
            35,
            "cam",
            random.Random(12345),
            slot="weapon",
            school_id="kiem_tu",
            item_id="fixed1",
        )
        self.assertEqual(it1, it2)

        rng = random.Random(2026)
        for slot in gd.slots:
            valid_pool = set(slot_affix_pool(slot))
            for rarity in ("pham", "luc", "lam", "tim", "cam"):
                item = generate_item(28, rarity, rng, slot=slot, school_id="binh_gia")
                affixes = item["affixes"]
                self.assertEqual(len(affixes), gd.rarities[rarity]["affix_count"])
                aff_ids = [a["id"] for a in affixes]
                self.assertEqual(
                    len(aff_ids), len(set(aff_ids)), "Affix không được trùng loại"
                )
                for a in affixes:
                    self.assertIn(a["id"], valid_pool)
                    lo, hi = gd.affixes[a["id"]]["ranges"][rarity]
                    self.assertGreaterEqual(a["val"], lo)
                    self.assertLessEqual(a["val"], hi)

        # Kiểm tra mảnh Set: khung Tím, 2 affix cố định + 1 ngẫu nhiên
        set_piece = generate_item(30, "tim", rng, slot="armor", set_id="doc_giao")
        self.assertEqual(set_piece["rarity"], "tim")
        self.assertEqual(len(set_piece["affixes"]), 3)
        fixed = [a["id"] for a in set_piece["affixes"] if a["fixed"]]
        self.assertEqual(fixed, ["crit", "cdmg"])

        # Kiểm tra Cam có tên (3 affix) và Đỏ có tên (4 affix)
        cam_named = generate_item(40, "cam", rng, unique_id="huyet_ma_dao")
        self.assertEqual(len(cam_named["affixes"]), 3)
        self.assertEqual(cam_named["base_type"], "dai_dao")

        do_named, shard_cost = craft_mythic_item("khai_thien_dao", 50, rng)
        self.assertEqual(shard_cost, 15)
        self.assertEqual(do_named["rarity"], "do")
        self.assertEqual(len(do_named["affixes"]), 4)

        # Đối chiếu ví dụ GDD §4.7: [Tím] Băng Tinh Đao (iLv 46, quality 0.80, mult 1.0)
        ex_item = {
            "slot": "weapon",
            "base_type": "truong_kiem",
            "rarity": "tim",
            "ilv": 46,
            "quality": 0.80,
            "enhance": 0,
        }
        self.assertEqual(round(compute_item_main_stats(ex_item)["atk"]), 118)
        ex_item["enhance"] = 8
        self.assertEqual(round(compute_item_main_stats(ex_item)["atk"]), 155)

    def test_100k_drop_distribution_and_cam_pity_80(self):
        """SPEC §12.4: Thống kê 100k lần roll phẩm khớp bảng ±1%; bảo hiểm Cam kích hoạt đúng ở 80."""
        gd = get_game_data()
        rng = random.Random(777)
        n = 100_000
        counts: Counter[str] = Counter()
        for _ in range(n):
            r, _, _ = roll_rarity("sub_boss", rng, count_pity=False)
            counts[r] += 1

        expected = gd.drop_tables["tables"]["sub_boss"]
        for rid, exp_pct in expected.items():
            obs_pct = (counts[rid] / n) * 100.0
            self.assertAlmostEqual(
                obs_pct, exp_pct, delta=1.0, msg=f"Phẩm {rid} lệch quá ±1%"
            )

        # Kiểm tra bảo hiểm Cam kích hoạt đúng khi cam_pity đạt 80
        r79, p79, trig79 = roll_rarity(
            "ZoneTest" if False else "sub_boss",
            random.Random(1),
            cam_pity=79,
            count_pity=True,
        )
        self.assertFalse(trig79)
        if r79 not in ("cam", "do"):
            self.assertEqual(p79, 80)
        r80, p80, trig80 = roll_rarity(
            "sub_boss", random.Random(1), cam_pity=80, count_pity=True
        )
        self.assertTrue(trig80)
        self.assertEqual(r80, "cam")
        self.assertEqual(p80, 0)

    def test_enhance_costs_monte_carlo_and_forge_operations(self):
        """SPEC §12.5: Chi phí đúng công thức; kỳ vọng +0->+10 ở iLv48 ≈ 12.8k SC (±5%); tụt từ +13; Hộ Phù chặn tụt."""
        # Kiểm tra bảng chi phí iLv 48 trong GDD §4.4
        self.assertEqual(enhance_step_cost(1, 48), (21, 1))
        self.assertEqual(enhance_step_cost(9, 48), (1717, 5))
        self.assertEqual(enhance_step_cost(10, 48), (2120, 5))
        self.assertEqual(enhance_step_cost(13, 48), (3583, 8))
        self.assertEqual(enhance_step_cost(15, 48), (4770, 10))

        # Mô phỏng Monte Carlo 3.000 lần đẩy +0 -> +10 ở iLv 48 (có Thiên Công Tích Lũy)
        rng = random.Random(9001)
        trials = 3_000
        total_sc = 0
        for _ in range(trials):
            it: dict[str, Any] = {
                "id": "sim",
                "slot": "weapon",
                "base_type": "truong_kiem",
                "rarity": "cam",
                "ilv": 48,
                "quality": 0.5,
                "enhance": 0,
                "pity_level": 0,
                "pity_bonus": 0.0,
                "stones_spent": 0,
                "sc_spent": 0,
                "affixes": [],
            }
            while it["enhance"] < 10:
                out = attempt_enhance(it, rng)
                it = out.item
            total_sc += it["sc_spent"]
        avg_sc = total_sc / trials
        # GDD §4.4: ~12.800 SC (±5% => [12160, 13440])
        self.assertGreaterEqual(avg_sc, 12_800 * 0.95)
        self.assertLessEqual(avg_sc, 12_800 * 1.05)

        # Kiểm tra tụt cấp từ +13 và Hộ Phù bảo vệ
        class AlwaysFailRng(random.Random):
            def uniform(self, a: float, b: float) -> float:
                return 99.99

        fail_rng = AlwaysFailRng()
        plus12 = {
            "id": "i12",
            "slot": "weapon",
            "base_type": "truong_kiem",
            "rarity": "cam",
            "ilv": 48,
            "quality": 0.5,
            "enhance": 12,
            "pity_level": 0,
            "pity_bonus": 0.0,
            "stones_spent": 40,
            "sc_spent": 0,
            "affixes": [{"id": "atk_pct", "val": 8, "fixed": False}],
            "locked": False,
            "equipped": False,
            "reroll_count": 0,
        }
        saved_out = attempt_enhance(plus12, fail_rng, use_ho_phu=True)
        self.assertFalse(saved_out.success)
        self.assertFalse(saved_out.downgraded)
        self.assertTrue(saved_out.ho_phu_saved)
        self.assertEqual(saved_out.new_level, 12)
        self.assertGreater(saved_out.item["pity_bonus"], 0.0)

        drop_out = attempt_enhance(plus12, fail_rng, use_ho_phu=False)
        self.assertFalse(drop_out.success)
        self.assertTrue(drop_out.downgraded)
        self.assertEqual(drop_out.new_level, 11)

        # Kế Thừa, Tẩy Luyện, Luyện Hóa, Hoán Hình
        dst_item = generate_item(
            50, "cam", random.Random(3), slot="weapon", base_type="dai_dao"
        )
        tr_dst, tr_sc, tr_dust, src_dust = execute_transfer(plus12, dst_item)
        self.assertEqual(tr_dst["enhance"], 12)
        self.assertGreater(tr_sc, 0)
        self.assertEqual(tr_dust, 120)
        self.assertEqual(src_dust, 60)

        rerolled, _, _, _, _ = execute_reroll(tr_dst, 0, "tay_luyen", random.Random(4))
        self.assertEqual(rerolled["reroll_count"], 1)

        morphed, _, _ = execute_hoanhinh(rerolled, "truong_thuong", random.Random(5))
        self.assertEqual(morphed["base_type"], "truong_thuong")

        named_cam = generate_item(40, "cam", random.Random(6), unique_id="huyet_ma_dao")
        with self.assertRaises(ForgeError):
            execute_hoanhinh(named_cam, "truong_kiem", random.Random(7))

        dust, stones = dismantle_yield(plus12)
        self.assertEqual((dust, stones), (60, 20))


if __name__ == "__main__":
    unittest.main()
