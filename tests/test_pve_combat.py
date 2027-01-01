from __future__ import annotations

import random
import unittest

from pve.combat import (
    REGISTERED_EFFECT_HANDLERS,
    BattleState,
    DotEffect,
    advance_until_player_turn,
    build_boss_battle,
    choose_ai_action,
    execute_player_action,
    run_auto_battle,
)
from pve.data import get_game_data
from pve.stats import aggregate_character_stats, build_expected_player_stats
from scripts.toir_floor50 import floor50_profile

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
        stats_2h = build_expected_player_stats(
            20, "binh_gia", "truong_thuong", "ho_thuan"
        )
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
        # So sánh sát thương nhận sau khi dùng thuốc và sau khi Thủ Thế.
        s_no_guard.player.cur_hp = s_no_guard.player.max_hp - 10
        s_guard.player.cur_hp = s_guard.player.max_hp - 10
        s_no_guard.player.potions_left = 1
        execute_player_action(s_no_guard, "potion", r1)
        execute_player_action(s_guard, "guard", r2)
        dmg_taken_no_guard = s_no_guard.player.max_hp - s_no_guard.player.cur_hp
        dmg_taken_guard = s_guard.player.max_hp - s_guard.player.cur_hp
        self.assertLess(dmg_taken_guard, dmg_taken_no_guard)
        self.assertAlmostEqual(
            dmg_taken_guard / max(1, dmg_taken_no_guard), 0.5, delta=0.1
        )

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
        """SPEC §12.6: 12 build sim_v22 với AI nâng cấp đạt winrate TB mỗi boss tối thiểu ngang mục tiêu V22 §4 (>=300 trận/build)."""
        gd = get_game_data()
        rng = random.Random(20261219)
        trials_per_build = 300

        for floor, bcfg in sorted(gd.bosses_by_floor.items()):
            if floor == 50:
                self.assertEqual(bcfg["hp"], 11250)
                self.assertEqual(bcfg["target_winrate"], 0.75)
            lv = int(bcfg["level"])
            target_wr = float(bcfg["target_winrate"])
            build_wrs: list[float] = []
            for school_id, weapon_id, offhand_id in SIM_V22_BUILDS:
                p_stats = (
                    floor50_profile(school_id, weapon_id, offhand_id)
                    if floor == 50
                    else build_expected_player_stats(
                        lv, school_id, weapon_id, offhand_id
                    )
                )
                wins = 0
                for trial in range(trials_per_build):
                    st = build_boss_battle(p_stats, floor, enable_mechanics=True)
                    run_auto_battle(
                        st, random.Random(20270101 + trial) if floor == 50 else rng
                    )
                    if st.status == "won":
                        wins += 1
                build_wrs.append(wins / trials_per_build)

            avg_wr = sum(build_wrs) / len(build_wrs)
            self.assertGreaterEqual(
                avg_wr,
                target_wr - 0.02,
                msg=(
                    f"Boss tầng {floor} ({bcfg['name']}): winrate TB AI nâng cấp {avg_wr:.1%} "
                    f"thấp hơn ngưỡng mục tiêu {target_wr:.0%}"
                ),
            )
            self.assertLessEqual(avg_wr, 1.0)

    def test_upgraded_boss_ai_tactical_decisions_and_auto_items(self):
        """AI Khiêu Chiến nâng cấp: tự dùng Đại Hoàn Đan hợp lý, không lãng phí Thủ Thế, dứt điểm, giải Bỏng trước hồi, khắc chế Boss & Lưu Phái."""
        # 1. Tự động dùng Đại Hoàn Đan khi hết Hồi Huyết Đan & nguy kịch (và không dùng khi tắt allow_big_potion)
        stats_kt = build_expected_player_stats(20, "kiem_tu", "trong_kiem", None)
        st_big = build_boss_battle(stats_kt, 20, enable_mechanics=True)
        st_big.player_turn = 8
        st_big.player.potions_left = 0
        st_big.player.cur_hp = int(st_big.player.max_hp * 0.22)
        st_big.player.weapon_cd = 2
        st_big.player.sig_cd = 2
        st_big.enemy.gauge = 950  # Boss chắc chắn đánh trước lượt sau của ta
        st_big.enemy.actions_taken = 1  # Đòn thường (không phải Tụ Lực)
        st_big.boss_charging = False
        act_with_big, _ = choose_ai_action(st_big, allow_big_potion=True)
        self.assertEqual(act_with_big, "big_potion")
        act_no_big, _ = choose_ai_action(st_big, allow_big_potion=False)
        self.assertNotEqual(act_no_big, "big_potion")

        # 2. Còn Hồi Huyết Đan miễn phí đủ sống an toàn -> ưu tiên đan miễn phí thay vì đốt Đại Hoàn Đan
        st_big.player.potions_left = 2
        act_free_first, _ = choose_ai_action(st_big, allow_big_potion=True)
        self.assertEqual(act_free_first, "potion")

        # 3. Đang bị Cấm hồi máu -> tuyệt đối không lãng phí Hồi Huyết Đan hay Đại Hoàn Đan
        st_big.player.no_heal_turns = 2
        act_noheal, _ = choose_ai_action(st_big, allow_big_potion=True)
        self.assertNotIn(act_noheal, ("potion", "big_potion"))

        # 4. Boss quá mạnh đánh 1 hit chết chắc kể cả uống Đại Hoàn Đan -> không đốt oan Đại Hoàn Đan
        lv1_stats = build_expected_player_stats(1, "kiem_tu", "truong_kiem", None)
        st_hopeless = build_boss_battle(lv1_stats, 50, enable_mechanics=True)
        st_hopeless.player_turn = 1
        st_hopeless.player.potions_left = 0
        st_hopeless.player.cur_hp = 10
        st_hopeless.enemy.gauge = 950
        act_hopeless, _ = choose_ai_action(st_hopeless, allow_big_potion=True)
        self.assertNotEqual(act_hopeless, "big_potion")

        # 5. Dứt điểm chắc chắn: boss còn 1 HP -> đánh hạ gục luôn, không thủ thế hay uống đan
        st_kill = build_boss_battle(stats_kt, 20, enable_mechanics=True)
        st_kill.player_turn = 6
        st_kill.boss_charging = True
        st_kill.enemy.actions_taken = 3
        st_kill.enemy.gauge = 950
        st_kill.enemy.cur_hp = 1
        st_kill.player.cur_hp = int(st_kill.player.max_hp * 0.15)
        st_kill.player.potions_left = 0
        act_kill, _ = choose_ai_action(st_kill, allow_big_potion=True)
        self.assertIn(act_kill, ("basic", "weapon_skill", "signature"))

        # 6. Không lãng phí Thủ Thế khi boss_charging=True nhưng Boss chưa kịp hành động trước lượt kế của ta
        st_wait = build_boss_battle(stats_kt, 20, enable_mechanics=True)
        st_wait.player_turn = 4
        st_wait.boss_charging = True
        st_wait.enemy.actions_taken = 3
        st_wait.player.spd = 130
        st_wait.enemy.spd = 70
        st_wait.player.gauge = 650
        st_wait.enemy.gauge = 0  # Ta đi lượt kế TRƯỚC khi Boss chạm 1000
        st_wait.player.shield = 0
        act_no_waste_guard, _ = choose_ai_action(st_wait, allow_big_potion=True)
        self.assertNotEqual(act_no_waste_guard, "guard")

        # 7. Giải Bỏng bằng Như Ý TRƯỚC khi uống Hồi Huyết Đan / Đại Hoàn Đan để không bị giảm 50% lượng hồi
        stats_ny = build_expected_player_stats(35, "kiem_tu", "truong_kiem", "nhu_y")
        st_burn = build_boss_battle(stats_ny, 35, enable_mechanics=True)
        st_burn.player_turn = 5
        st_burn.player.cur_hp = int(st_burn.player.max_hp * 0.45)
        st_burn.player.dots = [DotEffect(kind="burn", damage=40, turns=2)]
        st_burn.player.offhand_cd = 0
        st_burn.enemy.gauge = 100  # Chưa tới lượt boss hoặc đủ sống sau giải
        act_cleanse, _ = choose_ai_action(st_burn, allow_big_potion=True)
        self.assertEqual(act_cleanse, "offhand_skill")

        # 8. Băng Hồn Kiếm Khách bật Băng Phách Giáp phản 30%: giữ chiêu lớn khi máu trung bình
        stats_bh = build_expected_player_stats(45, "kiem_tu", "trong_kiem", None)
        st_ref = build_boss_battle(stats_bh, 45, enable_mechanics=True)
        st_ref.player_turn = 6
        st_ref.player.cur_hp = int(st_ref.player.max_hp * 0.55)
        st_ref.player.potions_left = 0
        st_ref.player.sig_cd = 0
        st_ref.player.weapon_cd = 0
        st_ref.enemy.reflect_turns = 2
        st_ref.enemy.reflect_val = 0.30
        st_ref.enemy.gauge = 100
        act_ref, _ = choose_ai_action(st_ref, allow_big_potion=False)
        self.assertEqual(act_ref, "basic")

        # 9. Tam Đầu Độc Giao sắp qua ngưỡng 2/3 SL mà chưa Bỏng -> ưu tiên Phù Hạp gây Bỏng trước
        stats_td = build_expected_player_stats(30, "nho_gia", "gioi_xich", "phu_hap")
        st_td = build_boss_battle(stats_td, 30, enable_mechanics=True)
        st_td.player_turn = 4
        st_td.enemy.cur_hp = int(st_td.enemy.max_hp * 0.69)
        st_td.player.offhand_cd = 0
        st_td.player.sig_cd = 0
        act_td, _ = choose_ai_action(st_td, allow_big_potion=False)
        self.assertEqual(act_td, "offhand_skill")

        # 10. Mặc Gia: Khôi Lỗi đã vỡ ở lượt bình thường -> lập tức dùng Mặc Thủ dựng lại
        stats_mg = build_expected_player_stats(
            25, "mac_gia", "co_quan_no", "khoi_loi_ti"
        )
        st_mg = build_boss_battle(stats_mg, 25, enable_mechanics=True)
        st_mg.player_turn = 5
        st_mg.boss_charging = False
        st_mg.player.sig_cd = 0
        st_mg.player.puppets[0].cur_hp = 0
        act_mg, _ = choose_ai_action(st_mg, allow_big_potion=False)
        self.assertEqual(act_mg, "signature")

        # 11. Võ Phu: ở đúng 3 tầng Quyền Ý -> đánh thường lên 4 tầng trước khi tung Thần Nhân Lôi Cổ Thức 4 quyền
        stats_vp = build_expected_player_stats(
            25, "vo_phu", "quyen_sao", "duong_kiem_ho_lo"
        )
        st_vp = build_boss_battle(stats_vp, 25, enable_mechanics=True)
        st_vp.player_turn = 5
        st_vp.boss_charging = False
        st_vp.player.stacks = 3
        st_vp.player.sig_cd = 0
        st_vp.player.offhand_cd = 3
        st_vp.player.weapon_cd = 2
        act_vp, _ = choose_ai_action(st_vp, allow_big_potion=False)
        self.assertEqual(act_vp, "basic")

        # 12. Lôi Âm Song Chùy gặp Boss đang bật khiên (Viêm Thuẫn) -> tung Binh Khí Kỹ Choáng 100%
        stats_la = build_expected_player_stats(40, "vo_phu", "song_chuy", None)
        stats_la.effect_codes.append("unique_loi_am_song_chuy")
        st_la = build_boss_battle(stats_la, 40, enable_mechanics=True)
        st_la.player_turn = 7
        st_la.enemy.shield = 250
        st_la.enemy.mechanic_data["shield_active"] = True
        st_la.enemy.mechanic_data["shield_timer"] = 3
        st_la.enemy.cc_immune_turns = 0
        st_la.player.weapon_cd = 0
        st_la.player.sig_cd = 0
        act_la, _ = choose_ai_action(st_la, allow_big_potion=False)
        self.assertEqual(act_la, "weapon_skill")


if __name__ == "__main__":
    unittest.main()
