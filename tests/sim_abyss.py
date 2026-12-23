"""Run from repo root with PYTHONPATH=. and python tests/sim_abyss.py --trials 20 51 60."""

import argparse
import random
from concurrent.futures import ProcessPoolExecutor
from itertools import combinations
from statistics import mean

from test_pve_combat import SIM_V22_BUILDS

from pve.combat import advance_until_player_turn, run_auto_battle
from pve.combat.builders import build_abyss_battle
from pve.constants import ABYSS_AFFIX_IDS
from pve.data import get_game_data
from pve.forge import execute_engrave, slot_engraving_pool
from pve.items import generate_item
from pve.stats import aggregate_character_stats, build_expected_player_stats


def target_rate(floor):
    anchors = [(51, 90), (60, 65), (70, 30), (80, 10), (90, 0), (100, 0)]
    for (start, high), (end, low) in zip(anchors, anchors[1:]):
        if start <= floor <= end:
            return high + (low - high) * (floor - start) / (end - start)
    return None


def upgraded_build(school, weapon, offhand, seed):
    rng = random.Random(seed)
    items = []
    for slot in get_game_data().slots:
        if slot == "offhand" and not offhand:
            continue
        base = {"weapon": weapon, "offhand": offhand}.get(slot)
        item = generate_item(50, "cam", rng, school_id=school, slot=slot, base_type=base)
        item["enhance"] = 12
        if slot_engraving_pool(slot):
            item = execute_engrave(item, "khac_moi", rng)[0]
        items.append(item)
    return aggregate_character_stats(50, school, items)


def simulate(job):
    floor, trials, seed, upgraded = job
    cfg = get_game_data().abyss
    count = cfg["affix_count_deep" if floor >= cfg["deep_affix_min_floor"] else "affix_count_base"]
    builds = [
        upgraded_build(*build, 100 + i) if upgraded else build_expected_player_stats(50, *build)
        for i, build in enumerate(SIM_V22_BUILDS)
    ]
    rows = []
    for index, affixes in enumerate(combinations(ABYSS_AFFIX_IDS, count)):
        wins = {}
        for i, stats in enumerate(builds):
            school = stats.school_id
            wins.setdefault(school, [])
            for trial in range(trials):
                # Match DB auto mode. Keep each combination’s seeds stable across floors.
                battle_seed = seed + i * 1000000 + index * 10000 + trial
                rng = random.Random(battle_seed)
                state = build_abyss_battle(stats, floor, affixes, rng)
                advance_until_player_turn(state, rng)
                run_auto_battle(state, random.Random(battle_seed + state.player_turn * 7919))
                wins[school].append(state.status == "won")
        rates = {key: 100 * mean(values) for key, values in wins.items()}
        rows.append((mean(rates.values()), affixes, rates))
    worst, pair, _ = min(rows)
    low, school, ids = min((rate, key, a) for _, a, r in rows for key, rate in r.items())
    return floor, mean(row[0] for row in rows), worst, pair, low, school, ids


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("floors", nargs="*", type=int, default=range(51, 101))
    parser.add_argument("--trials", type=int, default=10, help="Trials per build per combination")
    parser.add_argument("--seed", type=int, default=20261223)
    parser.add_argument("--upgraded", action="store_true")
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    if args.trials < 1 or args.workers < 1:
        parser.error("--trials and --workers must be positive")
    jobs = [(f, args.trials, args.seed, args.upgraded) for f in args.floors]
    previous = None
    with ProcessPoolExecutor(args.workers) as pool:
        for floor, avg, worst, pair, low, school, ids in pool.map(simulate, jobs):
            line = f"{floor} avg={avg:.2f}"
            if previous and previous[0] == floor - 1:
                line += f" delta={avg - previous[1]:+.2f}"
            previous = floor, avg
            target = target_rate(floor)
            if target is not None and not args.upgraded:
                line += f" target={target:.2f}"
                if floor <= 60 and (worst < target - 10 or low < target - 20):
                    line += " CHECK"
            print(f"{line} min_week={worst:.2f} {','.join(pair)} "
                  f"min_school={low:.2f} {school} {','.join(ids)}", flush=True)
