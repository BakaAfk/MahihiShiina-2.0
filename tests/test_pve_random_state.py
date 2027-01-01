"""Preserve seeded combat and item generation across cleanups."""

import random
import unittest

from pve.combat.engine import calc_hit_damage
from pve.combat.model import Combatant
from pve.items import generate_item


class RandomStateTests(unittest.TestCase):
    def test_unknown_set_fails_before_random_selection(self):
        rng = random.Random(42)
        before = rng.getstate()
        with self.assertRaises(KeyError) as raised:
            generate_item(10, "tim", rng, set_id="missing-set")
        self.assertEqual(raised.exception.args, ("missing-set",))
        self.assertEqual(rng.getstate(), before)

    def test_critical_hit_short_circuit_preserves_random_draws(self):
        attacker = Combatant("A", 10, 516, 516, 59, 36, 101, crit=0)
        defender = Combatant("B", 10, 180, 180, 38, 26, 110)
        for force, allow in (
            (True, False),
            (True, True),
            (False, False),
            (False, True),
        ):
            with self.subTest(force=force, allow=allow):
                rng = random.Random(42)
                expected = random.Random(42)
                if not force and allow:
                    expected.uniform(0, 100)
                _, critical = calc_hit_damage(
                    attacker,
                    defender,
                    1.0,
                    rng,
                    force_crit=force,
                    allow_crit=allow,
                    use_variance=False,
                )
                self.assertIs(critical, force)
                self.assertEqual(rng.getstate(), expected.getstate())
