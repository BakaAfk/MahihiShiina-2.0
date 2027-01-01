from __future__ import annotations

import random
import unittest

from pve.captcha import (
    compute_jail_penalty,
    create_captcha_challenge,
    should_trigger_captcha,
)
from pve.combat.engine import calc_hit_damage
from pve.combat.model import Combatant
from pve.data import get_game_data
from pve.progression import (
    compute_level_from_exp,
    compute_level_progress,
    compute_stamina,
    exp_to_next,
    total_exp_for_level,
)
from pve.quests import (
    advance_quest_progress,
    are_all_quests_completed,
    compute_daily_quest_reward,
    generate_daily_quests,
)
from pve.raid import (
    compute_initial_raid_hp,
    compute_median_raid_level,
    compute_next_guild_hp_mult,
    compute_raid_settlement_rewards,
    pick_raid_boss_for_weekday,
)
from pve.world import (
    compute_tower_progress_after_boss,
    compute_tower_progress_after_hunt,
)


class TestPveEngine(unittest.TestCase):
    def test_game_data_loads_and_validates(self):
        gd = get_game_data()
        self.assertEqual(len(gd.schools), 6)
        self.assertEqual(len(gd.weapons), 16)
        self.assertEqual(len(gd.offhands), 8)
        self.assertEqual(len(gd.affixes), 14)
        self.assertEqual(len(gd.sets), 8)
        self.assertEqual(
            set(gd.items_base["set_recipes"]), {"suong_mai", "nhat_quang", "thien_ha"}
        )
        self.assertEqual(len(gd.bosses_by_floor), 10)
        self.assertEqual(len(gd.raid_bosses), 3)

    def test_tu_vi_to_level_and_realm_caps(self):
        """SPEC §12.1: Biên Tu Vi 3k/10k/28k/64k/130k/240k/440k -> 7/11/17/23/30/38/47 và trần Cảnh Giới."""
        self.assertEqual(exp_to_next(1), 90)
        self.assertEqual(total_exp_for_level(1), 0)

        boundaries = [
            (3_000, 0, 7),
            (10_000, 1, 11),
            (28_000, 2, 17),
            (64_000, 3, 23),
            (130_000, 4, 30),
            (240_000, 5, 38),
            (440_000, 6, 47),
        ]
        for exp_val, realm_idx, expected_lv in boundaries:
            # Không giới hạn trần (realm 7 = Đăng Tiên)
            uncapped = compute_level_from_exp(exp_val, realm_idx=7)
            self.assertEqual(
                uncapped, expected_lv, f"exp={exp_val} phải đạt Cấp {expected_lv}"
            )
            # Khi chưa đột phá sang cảnh giới tiếp theo, bị kẹp đúng bằng trần Cảnh Giới hiện tại
            capped_with_huge_exp = compute_level_progress(999_999, realm_idx=realm_idx)
            self.assertEqual(capped_with_huge_exp.level, expected_lv)
            self.assertTrue(capped_with_huge_exp.is_realm_capped)

        max_prog = compute_level_progress(2_000_000, realm_idx=7)
        self.assertEqual(max_prog.level, 50)
        self.assertFalse(max_prog.is_realm_capped)

    def test_hand_calculated_damage_formula(self):
        """SPEC §12.2: Công 59 Cấp 10 đánh Thủ 26 -> 52 (1.0) & 94 (1.8); Công 38 Cấp 10 đánh Thủ 36 -> 32."""
        player = Combatant(
            name="Thể Tu", level=10, max_hp=516, cur_hp=516, atk=59, def_=36, spd=101
        )
        wolf = Combatant(
            name="Hoang Lang",
            level=10,
            max_hp=180,
            cur_hp=180,
            atk=38,
            def_=26,
            spd=110,
        )

        d_basic, is_crit1 = calc_hit_damage(
            player, wolf, 1.0, allow_crit=False, use_variance=False
        )
        self.assertFalse(is_crit1)
        self.assertEqual(d_basic, 52)

        d_skill, _ = calc_hit_damage(
            player, wolf, 1.8, allow_crit=False, use_variance=False
        )
        self.assertEqual(d_skill, 94)

        d_wolf, _ = calc_hit_damage(
            wolf, player, 1.0, allow_crit=False, use_variance=False
        )
        self.assertEqual(d_wolf, 32)

    def test_lazy_stamina_regeneration(self):
        cur, ts, sec_full = compute_stamina(
            50, 1000, 1000 + 360 * 10 + 120, stamina_max=120, regen_sec=360
        )
        self.assertEqual(cur, 60)
        self.assertEqual(ts, 1000 + 360 * 10)
        self.assertEqual(sec_full, 240 + 59 * 360)

        # Vượt trần từ Hồi Linh Đan được bảo toàn
        over_cur, over_ts, over_sec = compute_stamina(
            145, 1000, 2000, stamina_max=120, regen_sec=360
        )
        self.assertEqual(over_cur, 145)
        self.assertEqual(over_ts, 2000)
        self.assertEqual(over_sec, 0)

    def test_tower_unlock_rules(self):
        # Tầng thường: cần 3 trận thắng
        f, w, unlocked = compute_tower_progress_after_hunt(1, 2, 1, 0, [])
        self.assertEqual((f, w, unlocked), (1, 2, False))
        f, w, unlocked = compute_tower_progress_after_hunt(1, 1, f, w, [])
        self.assertEqual((f, w, unlocked), (2, 0, True))

        # Tầng 5 (boss): săn thắng bao nhiêu lần cũng không tự mở tầng 6 nếu chưa hạ boss
        f, w, unlocked = compute_tower_progress_after_hunt(5, 5, 5, 0, [])
        self.assertEqual((f, unlocked), (5, False))
        f, w, cleared, first_clear, unlocked = compute_tower_progress_after_boss(
            5, 5, w, []
        )
        self.assertEqual(
            (f, w, cleared, first_clear, unlocked), (6, 0, [5], True, True)
        )

    def test_daily_quests_and_captcha(self):
        q1 = generate_daily_quests(123, 456, "2026-12-19")
        q2 = generate_daily_quests(123, 456, "2026-12-19")
        self.assertEqual(q1, q2)
        self.assertEqual(len(q1), 3)

        for q in q1:
            q1, _ = advance_quest_progress(q1, q["id"], q["target"])
        self.assertTrue(are_all_quests_completed(q1))
        rw = compute_daily_quest_reward(20)
        self.assertEqual(rw["huyen_thiet"], 2)
        self.assertEqual(rw["hoi_linh_dan"], 1)

        rng = random.Random(42)
        # 21 mốc thời gian cách nhau đúng 2.00s (độ lệch chuẩn = 0 < 0.3s) -> phát hiện macro
        macro_ts = [1000.0 + i * 2.0 for i in range(21)]
        trig, reason = should_trigger_captcha(macro_ts, 1040.0, rng)
        self.assertTrue(trig)
        self.assertEqual(reason, "low_jitter_macro")

        chal = create_captcha_challenge(rng)
        self.assertEqual(len(chal.options), 5)
        self.assertIn(chal.correct_id, [oid for oid, _ in chal.options])

        d1, s1, a1 = compute_jail_penalty(0, 0, 5000)
        self.assertEqual((d1, s1, a1), (900, 1, False))
        d2, s2, a2 = compute_jail_penalty(s1, 5000, 6000)
        self.assertEqual((d2, s2, a2), (3600, 2, False))
        d3, s3, a3 = compute_jail_penalty(s2, 6000, 7000)
        self.assertEqual((d3, s3, a3), (86400, 3, True))

    def test_raid_scaling_and_settlement(self):
        rng = random.Random(99)
        b_mon, m_mon = pick_raid_boss_for_weekday(0, rng)
        self.assertEqual((b_mon, m_mon), ("bac_minh_con", 1.0))
        _, m_sun = pick_raid_boss_for_weekday(6, rng)
        self.assertEqual(m_sun, 1.5)

        self.assertEqual(compute_median_raid_level([3, 7]), 10)
        self.assertEqual(compute_median_raid_level([12, 20, 30]), 20)

        hp = compute_initial_raid_hp(5, 20, 1.0)
        self.assertGreater(hp, 5000)
        self.assertEqual(
            compute_next_guild_hp_mult(1.0, killed=True, elapsed_hours=3.0), 1.2
        )
        self.assertEqual(compute_next_guild_hp_mult(1.0, killed=False), 0.85)

        parts = [
            {
                "user_id": str(100 + i),
                "damage": (12 - i) * 1000,
                "level": 20,
                "realm_idx": 2,
                "account_age_days": 30,
            }
            for i in range(10)
        ]
        parts.append(
            {
                "user_id": "999",
                "damage": 500,
                "level": 8,
                "realm_idx": 0,
                "account_age_days": 30,
            }
        )
        rewards = compute_raid_settlement_rewards(
            parts, killed=True, killer_id="104", reward_mult=1.0
        )
        top1 = rewards[0]
        self.assertEqual(top1.user_id, "100")
        self.assertIn("thien_dao", top1.chests)
        killer_rw = next(r for r in rewards if r.user_id == "104")
        self.assertTrue(killer_rw.is_last_hit)
        self.assertEqual(killer_rw.granted_title_id, "tram_yeu_gia")
        inelig = next(r for r in rewards if r.user_id == "999")
        self.assertFalse(inelig.eligible)
        self.assertEqual(inelig.chests, [])


if __name__ == "__main__":
    unittest.main()
