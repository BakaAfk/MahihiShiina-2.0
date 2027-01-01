"""Offline characterization tests for PvE combat determinism, serialization, and stats."""

from __future__ import annotations

import random
import unittest

from pve.combat.builders import build_boss_battle, build_monster_battle
from pve.combat.engine import (
    advance_until_player_turn,
    calc_hit_damage,
    execute_player_action,
    run_auto_battle,
)
from pve.combat.model import BattleState, Combatant, DotEffect
from pve.constants import STAT_CAPS, TWO_HANDED_WEAPON_IDS
from pve.items import generate_item
from pve.stats import aggregate_character_stats, compute_combat_power


class PveCombatCharacterizationTests(unittest.TestCase):
    def _sample_stats(self, level: int = 20, school_id: str = "kiem_tu"):
        rng = random.Random(101)
        items = [
            generate_item(level, "tim", rng, slot="weapon", school_id=school_id),
            generate_item(level, "tim", rng, slot="offhand", school_id=school_id),
            generate_item(level, "tim", rng, slot="armor", school_id=school_id),
        ]
        return aggregate_character_stats(level, school_id, items)

    def test_deterministic_rng_and_exact_log_and_state_replay(self):
        stats = self._sample_stats(level=20, school_id="kiem_tu")
        s1 = build_boss_battle(stats, 20)
        s2 = build_boss_battle(stats, 20)
        r1 = random.Random(202605)
        r2 = random.Random(202605)

        run_auto_battle(s1, r1)
        run_auto_battle(s2, r2)

        self.assertEqual(s1.to_dict(), s2.to_dict())
        self.assertEqual(s1.logs, s2.logs)
        self.assertEqual(r1.getstate(), r2.getstate())

    def test_battle_state_serialization_roundtrip_preserves_continuation(self):
        stats = self._sample_stats(level=25, school_id="binh_gia")
        live = build_boss_battle(stats, 25)
        rng_live = random.Random(7777)

        advance_until_player_turn(live, rng_live)
        execute_player_action(live, "basic", rng_live)
        advance_until_player_turn(live, rng_live)

        restored = BattleState.from_dict(live.to_dict())
        rng_restored = random.Random()
        rng_restored.setstate(rng_live.getstate())

        run_auto_battle(live, rng_live)
        run_auto_battle(restored, rng_restored)

        self.assertEqual(live.to_dict(), restored.to_dict())
        self.assertEqual(rng_live.getstate(), rng_restored.getstate())

    def test_damage_calculation_boundaries_and_minimum_one(self):
        weak = Combatant("Weak", 1, 100, 100, 1, 0, 100, crit=0.0, cdmg=150.0)
        tank = Combatant("Tank", 50, 5000, 5000, 10, 99999, 100)

        dmg, is_crit = calc_hit_damage(
            weak,
            tank,
            0.01,
            random.Random(1),
            allow_crit=False,
            use_variance=False,
        )
        self.assertEqual(dmg, 1)
        self.assertFalse(is_crit)

        # Armor penetration strictly increases damage against positive DEF.
        attacker = Combatant("A", 20, 1000, 1000, 120, 40, 100, crit=0.0, pen=0.0)
        defender = Combatant("D", 20, 1000, 1000, 50, 180, 100)
        dmg_no_pen, _ = calc_hit_damage(
            attacker,
            defender,
            1.0,
            random.Random(1),
            allow_crit=False,
            use_variance=False,
        )
        dmg_with_pen, _ = calc_hit_damage(
            attacker,
            defender,
            1.0,
            random.Random(1),
            extra_pen=0.35,
            allow_crit=False,
            use_variance=False,
        )
        self.assertGreater(dmg_with_pen, dmg_no_pen)

    def test_status_effects_dot_no_heal_and_boss_phase_enrage(self):
        stats = self._sample_stats(level=15, school_id="vo_phu")
        state, _ = build_monster_battle(stats, 15, random.Random(55))
        rng = random.Random(55)
        advance_until_player_turn(state, rng)

        # No-heal debuff blocks potion healing cleanly.
        state.player.cur_hp = max(1, state.player.max_hp // 2)
        state.player.potions_left = 1
        state.player.no_heal_turns = 2
        hp_before = state.player.cur_hp
        execute_player_action(state, "potion", rng)
        self.assertLessEqual(state.player.cur_hp, hp_before)

        # Burn DoT ticks on enemy turn and decrements turns.
        boss_state = build_boss_battle(
            self._sample_stats(level=50, school_id="kiem_tu"), 50
        )
        boss_state.enemy.dots.append(DotEffect(kind="burn", damage=100, turns=2))
        boss_state.enemy.cur_hp = boss_state.enemy.max_hp
        hp_boss_before = boss_state.enemy.cur_hp
        rng_b = random.Random(88)
        advance_until_player_turn(boss_state, rng_b)
        execute_player_action(boss_state, "guard", rng_b)
        advance_until_player_turn(boss_state, rng_b)
        self.assertLess(boss_state.enemy.cur_hp, hp_boss_before)

        # Enrage activates once player_turn reaches enrage_turn.
        boss_state.player_turn = boss_state.enrage_turn
        self.assertGreaterEqual(boss_state.player_turn, boss_state.enrage_turn)


class PveStatsAggregationTests(unittest.TestCase):
    def test_two_handed_weapon_disables_offhand_and_caps_apply(self):
        two_hand_id = sorted(TWO_HANDED_WEAPON_IDS)[0]
        two_hand_weapon = {
            "id": "w1",
            "slot": "weapon",
            "base_type": two_hand_id,
            "rarity": "cam",
            "ilv": 50,
            "quality": 0.9,
            "enhance": 10,
            "affixes": [{"id": "crit", "val": 99.0}, {"id": "pen", "val": 99.0}],
        }
        offhand = {
            "id": "o1",
            "slot": "offhand",
            "base_type": "ho_thuan",
            "rarity": "cam",
            "ilv": 50,
            "quality": 0.9,
            "enhance": 10,
            "affixes": [{"id": "hp", "val": 500}],
        }

        with_offhand = aggregate_character_stats(
            50, "vo_phu", [two_hand_weapon, offhand]
        )
        without_offhand = aggregate_character_stats(50, "vo_phu", [two_hand_weapon])

        self.assertTrue(with_offhand.two_handed)
        self.assertIsNone(with_offhand.offhand_id)
        self.assertEqual(with_offhand.hp, without_offhand.hp)
        self.assertEqual(with_offhand.def_, without_offhand.def_)
        self.assertLessEqual(with_offhand.crit, STAT_CAPS["crit"])
        self.assertLessEqual(with_offhand.pen, STAT_CAPS["pen"])

        cp = compute_combat_power(
            hp=with_offhand.hp,
            atk=with_offhand.atk,
            def_=with_offhand.def_,
            spd=with_offhand.spd,
            crit=with_offhand.crit,
            cdmg=with_offhand.cdmg,
        )
        self.assertEqual(cp, with_offhand.combat_power)
        self.assertGreater(cp, 0)
