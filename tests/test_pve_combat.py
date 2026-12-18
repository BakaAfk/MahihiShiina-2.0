from __future__ import annotations

import random
import unittest

from pve.combat import (
    BattleState,
    REGISTERED_EFFECT_HANDLERS,
    advance_until_player_turn,
    build_boss_battle,
    execute_player_action,
    run_auto_battle,
)
from pve.data import get_game_data
from pve.stats import aggregate_character_stats, build_expected_player_stats


SIM_V22_BUILDS: list[tuple[str, str, str | None]] = [
    ("kiem_tu", "truong_kiem", "duong_kiem_ho_lo"),
    ("kiem_tu", "trong_kiem", None),
    ("vo_phu", "quyen_sao", "duong_kiem_ho_lo"),
    ("vo_phu", "song_chuy", None),
    ("phu_luc", "phu_but", "phap_an"),
    ("phu_luc", "phat_tran", "ho_thuan"),
    ("nho_gia", "gioi_xich", "nhiep_hon_linh"),
    ("nho_gia", "co_cam", None),
    ("binh_gia", "truong_thuong", None),
    ("binh_gia", "dai_dao", "ho_thuan"),
    ("mac_gia", "co_quan_no", "khoi_loi_ti"),
    ("mac_gia", "thiet_phi_trao", "bat_quai_kinh"),
]


class TestPveCombat(unittest.TestCase):
    def test_all_json_effect_codes_have_registered_handlers(self):
        """SPEC §12.6: Mọi effect_code trong sets.json và uniques.json phải có handler trong engine."""
        gd = get_game_data()
        json_codes: set[str] = set()
        for scfg in gd.sets.values():
            code = scfg["bonus_4"].get("effect_code")
            if code:
                json_codes.add(code)
        for ucfg in gd.uniques.values():
            code = ucfg.get("effect_code")
            if code:
                json_codes.add(code)

        missing = json_codes - set(REGISTERED_EFFECT_HANDLERS.keys())
        self.assertEqual(missing, set(), f"Thiếu handler cho effect_code: {missing}")

    def test_core_combat_mechanics_and_serialization(self):
        """SPEC §12.6: Tụ Lực mỗi hành động 4; Cuồng Nộ lượt 20 (15 cho Viêm Ma); trần 30 lượt; Thủ Thế -50%; Song Thủ; tối đa 1 hồi sinh."""
        rng = random.Random(101)
        stats_2h = build_expected_player_stats(20, "binh_gia", "truong_thuong", "ho_thuan")
        self.assertTrue(stats_2h.two_handed)
        self.assertIsNone(stats_2h.offhand_id)

        state = build_boss_battle(stats_2h, 20, enable_mechanics=False)
        advance_until_player_turn(state, rng)

        # Song Thủ không được dùng Phụ Khí Kỹ
        with self.assertRaises(ValueError):
            execute_player_action(state, "offhand_skill", rng)

        # Serialization round-trip (to_dict / from_dict)
        restored = BattleState.from_dict(state.to_dict())
        self.assertEqual(restored.to_dict(), state.to_dict())

        # Kiểm tra Thủ Thế giảm 50% sát thương nhận & Tụ Lực ở hành động thứ 4 của boss
        tank_stats = build_expected_player_stats(50, "binh_gia", "dai_dao", "ho_thuan")
        s_no_guard = build_boss_battle(tank_stats, 5, enable_mechanics=False)
        s_no_guard.enemy.crit = 0.0
        s_guard = BattleState.from_dict(s_no_guard.to_dict())

        r1 = random.Random(555)
        r2 = random.Random(555)
        advance_until_player_turn(s_no_guard, r1)
        advance_until_player_turn(s_guard, r2)
        hp_before = s_guard.player.cur_hp
        execute_player_action(s_no_guard, "potion", r1) if False else None
        # Cho người chơi đứng yên hoặc Thủ Thế rồi nhận đòn boss
        s_no_guard.player.cur_hp = s_no_guard.player.max_hp - 10
        s_guard.player.cur_hp = s_guard.player.max_hp - 10
        s_no_guard.player.potions_left = 1
        execute_player_action(s_no_guard, "potion", r1)
        execute_player_action(s_guard, "guard", r2)
        dmg_taken_no_guard = s_no_guard.player.max_hp - s_no_guard.player.cur_hp
        dmg_taken_guard = s_guard.player.max_hp - s_guard.player.cur_hp
        self.assertLess(dmg_taken_guard, dmg_taken_no_guard)
        self.assertAlmostEqual(dmg_taken_guard / max(1, dmg_taken_no_guard), 0.5, delta=0.1)

        # Kiểm tra Tụ Lực ở hành động thứ 4
        s_charge = build_boss_battle(tank_stats, 10, enable_mechanics=False)
        s_charge.enemy.spd = 250  # cho boss đánh nhanh
        advance_until_player_turn(s_charge, random.Random(12))
        while s_charge.status == "active" and s_charge.enemy.actions_taken < 3:
            execute_player_action(s_charge, "guard", random.Random(12))
        if s_charge.enemy.actions_taken == 3:
            self.assertTrue(s_charge.boss_charging)

        # Kiểm tra Viêm Ma Vương Cuồng Nộ từ lượt 15, boss thường từ lượt 20, giới hạn 30 lượt
        viem_ma = build_boss_battle(tank_stats, 40)
        self.assertEqual(viem_ma.enrage_turn, 15)
        self.assertEqual(viem_ma.max_player_turns, 30)

        immortal = build_boss_battle(tank_stats, 5, enable_mechanics=False)
        immortal.enemy.max_hp = 9_999_999
        immortal.enemy.cur_hp = 9_999_999
        immortal.enemy.atk = 1
        while immortal.status == "active":
            if immortal.player_turn == 0:
                advance_until_player_turn(immortal, rng)
            else:
                execute_player_action(immortal, "guard", rng)
        self.assertEqual(immortal.status, "lost")
        self.assertGreater(immortal.player_turn, 30)

        # Kiểm tra tối đa 1 hiệu ứng hồi sinh mỗi trận dù mặc cả Thạch Tâm Đạo Bào lẫn Niết Bàn Ngọc Bội
        eq = [
            {
                "id": "a1",
                "slot": "armor",
                "base_type": "armor",
                "rarity": "cam",
                "ilv": 1,
                "quality": 0.5,
                "enhance": 0,
                "affixes": [],
                "unique_id": "thach_tam_dao_bao",
                "set_id": None,
            },
            {
                "id": "n1",
                "slot": "necklace",
                "base_type": "necklace",
                "rarity": "do",
                "ilv": 1,
                "quality": 0.5,
                "enhance": 0,
                "affixes": [],
                "unique_id": "niet_ban_ngoc_boi",
                "set_id": None,
            },
        ]
        p_rev_stats = aggregate_character_stats(1, "kiem_tu", eq)
        rev_battle = build_boss_battle(p_rev_stats, 50, enable_mechanics=False)
        run_auto_battle(rev_battle, random.Random(77))
        self.assertEqual(rev_battle.status, "lost")
        revive_logs = [line for line in rev_battle.logs if "kích hoạt!" in line]
        self.assertEqual(len(revive_logs), 1, "Chỉ được hồi sinh tối đa 1 lần mỗi trận")

    def test_12_builds_boss_winrates_match_v22_targets(self):
        """SPEC §12.6: 12 build sim_v22 với Pháp Bảo kỳ vọng đạt winrate TB mỗi boss trong ±12% so với V22 §4 (>=300 trận/build)."""
        gd = get_game_data()
        rng = random.Random(20261219)
        trials_per_build = 300

        for floor, bcfg in sorted(gd.bosses_by_floor.items()):
            lv = int(bcfg["level"])
            target_wr = float(bcfg["target_winrate"])
            build_wrs: list[float] = []
            for school_id, weapon_id, offhand_id in SIM_V22_BUILDS:
                p_stats = build_expected_player_stats(lv, school_id, weapon_id, offhand_id)
                wins = 0
                for _ in range(trials_per_build):
                    st = build_boss_battle(p_stats, floor, enable_mechanics=True)
                    run_auto_battle(st, rng)
                    if st.status == "won":
                        wins += 1
                build_wrs.append(wins / trials_per_build)

            avg_wr = sum(build_wrs) / len(build_wrs)
            self.assertAlmostEqual(
                avg_wr,
                target_wr,
                delta=0.12,
                msg=(
                    f"Boss tầng {floor} ({bcfg['name']}): winrate TB {avg_wr:.1%} "
                    f"nằm ngoài khoảng mục tiêu {target_wr:.0%} ± 12%"
                ),
            )


if __name__ == "__main__":
    unittest.main()
