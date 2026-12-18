"""Unit, persistence, interaction, and Monte Carlo balance tests for Co-op Beyonder Boss Raid (/boss)."""

from __future__ import annotations

import asyncio
from copy import deepcopy
import json
from pathlib import Path
import random
import tempfile
import types
import unittest
from unittest.mock import AsyncMock, patch

import config
from cogs.Minigame.boss_raid import (
    BossCombatView,
    BossLobbyView,
    BossRaidCommands,
)
from utils.boss_data import (
    BOSS_DEFS,
    BOSS_ORDER,
    PATHWAY_PASSIVES,
    SEQUENCE_BASE_STATS,
    clamp_sync_seq_for_boss,
    get_unlocked_passives,
)
from utils.combat_engine import (
    ACTION_ATTACK,
    ACTION_DEFEND,
    ACTION_DODGE,
    BossIntent,
    RaidCombatState,
    compute_dodge_chance,
    compute_mitigation,
    create_raid_state,
    resolve_round,
)
from utils.economy_db import EconomyDB, EconomyError, InsufficientFundsError
from utils.pathway_data import PATHWAY_ORDER, compute_breakthrough_chance


def _smart_policy(state: RaidCombatState, uid: int) -> str:
    """Telegraph-reading tactical policy used for Monte Carlo balance verification."""
    player = next(p for p in state.players if p.user_id == uid)
    intent = state.intent

    if intent.key == "charge":
        return ACTION_ATTACK
    if player.stunned:
        return ACTION_DEFEND
    if intent.key in ("sweep", "cataclysm", "haunt_thorns"):
        return ACTION_DEFEND
    if intent.key in ("pierce", "pierce_lock"):
        if intent.key == "pierce_lock" and intent.target_uid is not None and intent.target_uid != uid:
            return ACTION_ATTACK if player.tru_luc > 0 else ACTION_DEFEND
        if player.consecutive_dodges == 0 and state.decree != "no_hide":
            return ACTION_DODGE
        return ACTION_DEFEND
    # Normal intent
    if state.decree == "no_force" and player.consecutive_dodges == 0:
        return ACTION_DODGE
    return ACTION_ATTACK


def _simulate_match(
    boss_id: str,
    participants: list[dict],
    policy_fn,
    rng: random.Random,
) -> RaidCombatState:
    state = create_raid_state(boss_id, participants)
    while state.status == "active":
        acts = {p.user_id: policy_fn(state, p.user_id, rng) for p in state.active_players()}
        resolve_round(state, acts, rng=rng)
    return state


class TestBossDataAndMath(unittest.TestCase):
    def test_boss_definitions_and_optimized_assets_exist(self):
        self.assertEqual(len(BOSS_ORDER), 3)
        for bid in BOSS_ORDER:
            bdef = BOSS_DEFS[bid]
            self.assertTrue(bdef.image_path.is_file(), f"Missing boss portrait: {bdef.image_path}")
            size_bytes = bdef.image_path.stat().st_size
            self.assertGreater(size_bytes, 10_000)
            self.assertLess(size_bytes, 150_000)

    def test_all_35_pathway_passives_and_monotonic_unlocks(self):
        self.assertEqual(set(PATHWAY_PASSIVES.keys()), set(PATHWAY_ORDER))
        total_passives = sum(len(v) for v in PATHWAY_PASSIVES.values())
        self.assertEqual(total_passives, 35)
        for pid in PATHWAY_ORDER:
            self.assertEqual(len(get_unlocked_passives(pid, 9)), 1)
            self.assertEqual(len(get_unlocked_passives(pid, 7)), 2)
            self.assertEqual(len(get_unlocked_passives(pid, 5)), 3)
            self.assertEqual(len(get_unlocked_passives(pid, 3)), 4)
            self.assertEqual(len(get_unlocked_passives(pid, 0)), 5)

    def test_hyperbolic_mitigation_dodge_fatigue_and_spiritual_sync(self):
        # At DEF = 0.5 * K_S, baseline mitigation is 1/3 (~33.33%)
        for seq, row in SEQUENCE_BASE_STATS.items():
            mit = compute_mitigation(row["def"], row["k_s"])
            self.assertAlmostEqual(mit, row["def"] / (row["def"] + row["k_s"]), places=5)
            self.assertGreater(mit, 0.30, f"Seq {seq} mitigation drifted")
            self.assertLess(mit, 0.36, f"Seq {seq} mitigation drifted")

        # Armor penetration lowers mitigation strictly
        self.assertLess(compute_mitigation(100, 100, pen=0.55), compute_mitigation(100, 100, pen=0.0))

        # Dodge fatigue drops by 25% per consecutive dodge down to 10% floor
        d0 = compute_dodge_chance(20, 20, 0)
        d1 = compute_dodge_chance(20, 20, 1)
        d2 = compute_dodge_chance(20, 20, 2)
        self.assertAlmostEqual(d0, 0.55, places=4)
        self.assertAlmostEqual(d1, 0.30, places=4)
        self.assertAlmostEqual(d2, 0.10, places=4)

        # Spiritual Level Sync clamps high/low hosts into Boss's designed Sequence bracket
        self.assertEqual(clamp_sync_seq_for_boss(BOSS_DEFS["nightwatcher"], 2), 7)
        self.assertEqual(clamp_sync_seq_for_boss(BOSS_DEFS["nightwatcher"], 8), 8)
        self.assertEqual(clamp_sync_seq_for_boss(BOSS_DEFS["void_arbiter"], 9), 3)
        self.assertEqual(clamp_sync_seq_for_boss(BOSS_DEFS["void_arbiter"], 1), 1)

    def test_ritual_seals_breakthrough_bonus(self):
        # Default 0 seals preserves legacy breakthrough percentage
        self.assertEqual(compute_breakthrough_chance(4, 100), 55.0)
        # 3 seals (+5% each) boosts DS 4 breakthrough from 55% -> 70%
        self.assertEqual(compute_breakthrough_chance(4, 100, ritual_seals=3, seal_bonus_pct=5), 70.0)
        # Clamped at 100% and requires digestion > 0
        self.assertEqual(compute_breakthrough_chance(8, 100, ritual_seals=3, seal_bonus_pct=5), 100.0)
        self.assertEqual(compute_breakthrough_chance(4, 0, ritual_seals=3, seal_bonus_pct=5), 0.0)


class TestCombatEngineMechanicsAndCaps(unittest.TestCase):
    def test_state_json_roundtrip_is_compact_and_exact(self):
        party = [
            {"user_id": 101, "name": "Klein", "pathway_id": "fool", "sequence_num": 5},
            {"user_id": 102, "name": "Derrick", "pathway_id": "sun", "sequence_num": 5},
            {"user_id": 103, "name": "Amon", "pathway_id": "error", "sequence_num": 3},
        ]
        state = create_raid_state("mirror_parasite", party)
        resolve_round(state, {101: "def", 102: "def", 103: "atk"}, rng=random.Random(7))
        raw_json = json.dumps(state.to_dict(), ensure_ascii=False)
        self.assertLess(len(raw_json.encode("utf-8")), 4096)

        restored = RaidCombatState.from_dict(json.loads(raw_json))
        self.assertEqual(restored.boss_hp, state.boss_hp)
        self.assertEqual(restored.round_no, state.round_no)
        self.assertEqual(restored.intent.key, state.intent.key)
        self.assertEqual([p.hp for p in restored.players], [p.hp for p in state.players])
        self.assertEqual([p.tru_luc for p in restored.players], [p.tru_luc for p in state.players])

    def test_seal_break_interrupts_climax_and_triggers_temperance_lock(self):
        state = create_raid_state(
            "void_arbiter",
            [{"user_id": 1, "name": "Saint", "pathway_id": "phong_phap", "sequence_num": 3}],
        )
        state.phase = 3
        state.players[0].tru_luc = 1  # Charged attack breaks 3 seals (2 + 1)
        state.intent = BossIntent(
            key="charge",
            tag="[TỤ LỰC]",
            name="Xử Quyết Hư Không",
            description="",
            mult=0.0,
            seals_max=3,
            seals_left=3,
        )
        resolve_round(state, {1: ACTION_ATTACK}, rng=random.Random(11))
        # Climax charge shattered -> DEF=0 debuff + Vulnerability + Temperance lock on wakeup
        self.assertGreater(state.vulnerable_rounds, 0)
        self.assertGreater(state.boss_def_zero_rounds, 0)
        self.assertNotEqual(state.intent.key, "cataclysm")

        # Temperance lock prevents chain-breaking Toughness on the immediate wakeup round
        t_before = state.toughness
        self.assertGreater(state.temperance_lock, 0)
        resolve_round(state, {1: ACTION_ATTACK}, rng=random.Random(11))
        self.assertEqual(state.toughness, t_before)

    def test_anti_cheese_caps_phase_gate_unique_aura_and_soul_trauma(self):
        # 1) Boss 3 Phase Gate at 35% HP dampens overflow by 75%
        s_gate = create_raid_state(
            "void_arbiter",
            [{"user_id": 1, "name": "Burst", "pathway_id": "phong_phap", "sequence_num": 0}],
        )
        gate_hp = int(round(s_gate.boss_max_hp * 0.35))
        s_gate.boss_hp = gate_hp + 50
        s_gate.players[0].atk = 5000
        resolve_round(s_gate, {1: ACTION_ATTACK}, rng=random.Random(3))
        self.assertTrue(s_gate.phase_gate_triggered)
        self.assertGreater(s_gate.boss_hp, 0)

        # 2) Unique Aura (-70% on duplicate Sun defenders in the same round)
        s_sun = create_raid_state(
            "nightwatcher",
            [
                {"user_id": 1, "name": "SunA", "pathway_id": "sun", "sequence_num": 5},
                {"user_id": 2, "name": "SunB", "pathway_id": "sun", "sequence_num": 5},
            ],
        )
        s_sun.intent = BossIntent(key="charge", tag="[TỤ LỰC]", name="Gồng", description="", mult=0.0, seals_max=4, seals_left=4)
        resolve_round(s_sun, {1: ACTION_DEFEND, 2: ACTION_DEFEND}, rng=random.Random(5))
        max_hp = s_sun.players[0].max_hp
        # Full 10% + 30% of 10% = 13% shield, NOT 20%
        expected_shield = int(round(max_hp * 0.10)) + int(round(max_hp * 0.10 * 0.30))
        self.assertEqual(s_sun.players[0].shield, expected_shield)

        # 3) Soul Trauma prevents chaining Com Chuot fake-death into Sun Seq 0 revive within 3 rounds
        s_trauma = create_raid_state(
            "void_arbiter",
            [
                {"user_id": 1, "name": "RatGod", "pathway_id": "com_chuot", "sequence_num": 0},
                {"user_id": 2, "name": "SunGod", "pathway_id": "sun", "sequence_num": 0},
            ],
        )
        s_trauma.boss_atk = 50_000
        s_trauma.intent = BossIntent(key="sweep", tag="[QUÉT RỘNG]", name="Hủy Diệt", description="", mult=2.0, hits=1)
        # Round 1: RatGod survives at 1 HP via Truyền Nước Cầm Hơi & receives 3-round Soul Trauma
        resolve_round(s_trauma, {1: ACTION_ATTACK, 2: ACTION_DEFEND}, rng=random.Random(9))
        self.assertTrue(s_trauma.players[0].fake_death_used)
        self.assertGreater(s_trauma.players[0].soul_trauma_rounds, 0)

    def test_three_tier_afk_escalation_and_coma_debuff(self):
        state = create_raid_state(
            "nightwatcher",
            [
                {"user_id": 1, "name": "Active", "pathway_id": "sun", "sequence_num": 7},
                {"user_id": 2, "name": "AFKer", "pathway_id": "fool", "sequence_num": 9},
            ],
        )
        # Round 1 AFK -> streak 1, auto-defend without Trữ Lực
        resolve_round(state, {1: ACTION_DEFEND}, rng=random.Random(1))
        self.assertEqual(state.players[1].afk_streak, 1)
        self.assertEqual(state.players[1].tru_luc, 0)
        self.assertFalse(state.has_short_afk_timer())

        # Round 2 AFK -> streak 2, triggers 8s short timer flag
        resolve_round(state, {1: ACTION_DEFEND}, rng=random.Random(2))
        self.assertEqual(state.players[1].afk_streak, 2)
        self.assertTrue(state.has_short_afk_timer())

        # Round 3 AFK -> streak 3, enters Spiritual Coma (removed from active_players)
        resolve_round(state, {1: ACTION_DEFEND}, rng=random.Random(3))
        self.assertTrue(state.players[1].coma)
        self.assertFalse(state.players[1].alive)
        self.assertEqual([p.user_id for p in state.active_players()], [1])

    def test_monte_carlo_tactical_smart_beats_single_button_spam(self):
        trials = 120
        solo_p = [{"user_id": 1, "name": "Klein", "pathway_id": "fool", "sequence_num": 9}]

        def _win_rate(boss_id: str, party: list[dict], policy_fn, seed: int) -> float:
            rng = random.Random(seed)
            wins = sum(1 for _ in range(trials) if _simulate_match(boss_id, party, policy_fn, rng).status == "won")
            return wins / trials

        atk_wr = _win_rate("nightwatcher", solo_p, lambda _s, _u, _r: ACTION_ATTACK, 1001)
        def_wr = _win_rate("nightwatcher", solo_p, lambda _s, _u, _r: ACTION_DEFEND, 1002)
        dod_wr = _win_rate("nightwatcher", solo_p, lambda _s, _u, _r: ACTION_DODGE, 1003)
        rnd_wr = _win_rate("nightwatcher", solo_p, lambda _s, _u, r: r.choice(["atk", "def", "dodge"]), 1004)
        smt_wr = _win_rate("nightwatcher", solo_p, lambda s, u, _r: _smart_policy(s, u), 1005)

        self.assertEqual(def_wr, 0.0)
        self.assertLess(atk_wr, 0.10)
        self.assertLess(dod_wr, 0.10)
        self.assertLess(rnd_wr, 0.20)
        self.assertGreaterEqual(smt_wr, 0.65)

        # Verify Boss 2 (2P) and Boss 3 (3P mixed DS 9 + DS 5 + DS 3 with Spiritual Level Sync)
        duo_p = [
            {"user_id": 1, "name": "Error6", "pathway_id": "error", "sequence_num": 6},
            {"user_id": 2, "name": "Sun6", "pathway_id": "sun", "sequence_num": 6},
        ]
        self.assertLess(_win_rate("mirror_parasite", duo_p, lambda _s, _u, _r: ACTION_ATTACK, 2001), 0.10)
        self.assertGreaterEqual(_win_rate("mirror_parasite", duo_p, lambda s, u, _r: _smart_policy(s, u), 2002), 0.65)

        trio_mixed = [
            {"user_id": 1, "name": "SaintHost", "pathway_id": "phong_phap", "sequence_num": 3},
            {"user_id": 2, "name": "MidSun", "pathway_id": "sun", "sequence_num": 5},
            {"user_id": 3, "name": "NewbieFool", "pathway_id": "fool", "sequence_num": 9},
        ]
        self.assertLess(_win_rate("void_arbiter", trio_mixed, lambda _s, _u, _r: ACTION_ATTACK, 3001), 0.10)
        self.assertGreaterEqual(_win_rate("void_arbiter", trio_mixed, lambda s, u, _r: _smart_policy(s, u), 3002), 0.60)


class TestEconomyDBRaidPersistenceAndRewards(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db = EconomyDB(Path(self._tmpdir.name) / "economy.db")
        self.gid = 3030
        self.cid = 4040

    def tearDown(self):
        self._tmpdir.cleanup()

    def _awaken_user(self, uid: int, pathway_id: str = "fool", seq: int = 9, coins: int = 10_000) -> None:
        self.db.credit(self.gid, uid, coins, tx_type="test_seed", source="test")
        with self.db._lock, self.db._connect(write=True) as conn:
            self.db._ensure_pathway_row(conn, str(self.gid), str(uid), 1_700_000_000)
            conn.execute(
                """
                UPDATE user_pathways
                SET pathway_id = ?, sequence_num = ?, digestion = 30, materials = 2
                WHERE guild_id = ? AND user_id = ?
                """,
                (pathway_id, seq, str(self.gid), str(uid)),
            )

    def test_lobby_locks_refunds_settlement_pity_rank_cap_and_crash_recovery(self):
        # Mortal cannot create raid
        self.db.credit(self.gid, 99, 5000, tx_type="seed", source="test")
        with self.assertRaises(EconomyError):
            self.db.create_boss_raid(self.gid, self.cid, 99, "nightwatcher", fee=400, create_cooldown_sec=0)

        self._awaken_user(1, "fool", seq=3, coins=5000)
        self._awaken_user(2, "sun", seq=9, coins=5000)
        self._awaken_user(3, "error", seq=5, coins=5000)

        # Insufficient funds raises InsufficientFundsError
        with self.assertRaises(InsufficientFundsError):
            self.db.create_boss_raid(self.gid, self.cid, 1, "void_arbiter", fee=99_999, create_cooldown_sec=0)

        # Create lobby debits host fee & enforces 1-channel-1-raid and 1-user-1-raid locks
        c1 = self.db.create_boss_raid(self.gid, self.cid, 1, "void_arbiter", fee=2500, create_cooldown_sec=0)
        rid = c1["raid"]["raid_id"]
        self.assertEqual(self.db.get_wallet(self.gid, 1)["balance"], 2500)

        with self.assertRaises(EconomyError):
            self.db.create_boss_raid(self.gid, self.cid, 3, "nightwatcher", fee=400, create_cooldown_sec=0)
        with self.assertRaises(EconomyError):
            self.db.create_boss_raid(self.gid, self.cid + 1, 1, "nightwatcher", fee=400, create_cooldown_sec=0)

        # Join & Leave refunds 100%
        self.db.join_boss_raid_lobby(self.gid, rid, 2)
        self.assertEqual(self.db.get_wallet(self.gid, 2)["balance"], 2500)
        self.db.leave_boss_raid_lobby(self.gid, rid, 2)
        self.assertEqual(self.db.get_wallet(self.gid, 2)["balance"], 5000)

        # Re-join player 2 & player 3, activate, then settle DEFEAT -> 50% refund & 0 tickets used
        self.db.join_boss_raid_lobby(self.gid, rid, 2)
        self.db.join_boss_raid_lobby(self.gid, rid, 3)
        self.db.activate_boss_raid(self.gid, rid, {"dummy": 1}, 1_800_000_000.0)
        loss_res = self.db.settle_boss_raid(self.gid, rid, won=False, loss_refund_pct=50)
        self.assertTrue(loss_res["settled"])
        self.assertEqual(loss_res["refund_each"], 1250)
        self.assertEqual(self.db.get_wallet(self.gid, 1)["balance"], 3750)
        self.assertEqual(self.db.get_boss_player_status(self.gid, 1)["tickets_used"], 0)

        # Victory settlement:
        # - Player 1 (DS 3): normal rewards + Hard Pity material check
        # - Player 2 (DS 9 in Boss 3 entry DS 3): rank_capped=True (gets Digestion + Seal + EXP, no material!)
        # - Player 3 (contribution 5% < 15%): leech_blocked=True (0 rewards, ticket still consumed!)
        c2 = self.db.create_boss_raid(self.gid, self.cid, 1, "void_arbiter", fee=1000, create_cooldown_sec=0)
        rid2 = c2["raid"]["raid_id"]
        self.db.join_boss_raid_lobby(self.gid, rid2, 2)
        self.db.join_boss_raid_lobby(self.gid, rid2, 3)
        self.db.activate_boss_raid(self.gid, rid2, {"dummy": 2}, 1_800_000_000.0)

        win_res = self.db.settle_boss_raid(
            self.gid,
            rid2,
            won=True,
            contributions={1: 65.0, 2: 30.0, 3: 5.0},
            min_contribution_pct=15,
            digestion_min=25,
            digestion_max=25,
            material_chance=0.0,
            material_pity_wins=1,  # Force guaranteed pity drop for eligible players
            max_ritual_seals=3,
            exp_reward=300,
            boss_entry_seq=3,
            cult_enabled=True,
            rng=random.Random(42),
        )
        pr = win_res["player_results"]
        self.assertTrue(pr["1"]["dropped_material"])
        self.assertTrue(pr["1"]["hit_pity"])
        self.assertEqual(pr["1"]["digestion_added"], 25)
        self.assertEqual(pr["1"]["seal_added"], 1)
        self.assertGreater(pr["1"]["exp_added"], 0)

        self.assertTrue(pr["2"]["rank_capped"])
        self.assertFalse(pr["2"]["dropped_material"])
        self.assertEqual(pr["2"]["digestion_added"], 25)
        self.assertEqual(pr["2"]["seal_added"], 1)

        self.assertTrue(pr["3"]["leech_blocked"])
        self.assertEqual(pr["3"]["digestion_added"], 0)
        self.assertEqual(pr["3"]["tickets_used"], 1)

        # Ritual seal consumed on advance_pathway: halves digestion loss on failed breakthrough
        adv_fail = self.db.advance_pathway(
            self.gid,
            2,
            lose_control_penalty=20,
            seal_bonus_pct=5,
            rng=random.Random(0),  # Wait: force failure with a mock rng returning 0.9999
        )
        # Let's explicitly test failed breakthrough with seal protection on user 1
        class _FailRng:
            def random(self):
                return 0.9999

        p1_before = self.db.get_pathway_profile(self.gid, 1)
        self.assertEqual(p1_before["ritual_seals"], 1)
        fail_res = self.db.advance_pathway(self.gid, 1, lose_control_penalty=20, rng=_FailRng())
        self.assertFalse(fail_res["success"])
        self.assertEqual(fail_res["seals_used"], 1)
        self.assertEqual(fail_res["effective_penalty"], 10)  # Halved from 20 -> 10!
        self.assertEqual(fail_res["profile"]["ritual_seals"], 0)
        _ = adv_fail

        # Crash recovery: <300s active raid resumes, lobby refunds 100%
        c_act = self.db.create_boss_raid(self.gid, self.cid, 1, "nightwatcher", fee=400, create_cooldown_sec=0)
        r_act = c_act["raid"]["raid_id"]
        st_obj = create_raid_state("nightwatcher", [{"user_id": 1, "name": "Klein", "pathway_id": "fool", "sequence_num": 3}])
        self.db.activate_boss_raid(self.gid, r_act, st_obj.to_dict(), 1_900_000_000.0)

        c_lob = self.db.create_boss_raid(self.gid, self.cid + 1, 2, "nightwatcher", fee=400, create_cooldown_sec=0)
        r_lob = c_lob["raid"]["raid_id"]
        bal2_before = self.db.get_wallet(self.gid, 2)["balance"]

        rec = self.db.recover_raids_after_restart(max_downtime_sec=300, extend_sec=35)
        self.assertEqual([x["raid_id"] for x in rec["resumed"]], [r_act])
        self.assertEqual([x["raid_id"] for x in rec["refunded"]], [r_lob])
        self.assertEqual(self.db.get_wallet(self.gid, 2)["balance"], bal2_before + 400)


class TestBossRaidCogInteractions(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db = EconomyDB(Path(self._tmpdir.name) / "economy.db")
        self._orig_cfg_file = config.CONFIG_FILE
        self._orig_settings = deepcopy(config.RUNTIME_SETTINGS)
        config.CONFIG_FILE = Path(self._tmpdir.name) / "server_config.json"
        self.gid = 7070

    def tearDown(self):
        config.CONFIG_FILE = self._orig_cfg_file
        config.RUNTIME_SETTINGS.clear()
        config.RUNTIME_SETTINGS.update(self._orig_settings)
        config._sync_globals()
        self._tmpdir.cleanup()

    def _seed_beyonder(self, uid: int, name: str, pathway_id: str = "fool", seq: int = 7) -> types.SimpleNamespace:
        self.db.credit(self.gid, uid, 10_000, tx_type="seed", source="test")
        with self.db._lock, self.db._connect(write=True) as conn:
            self.db._ensure_pathway_row(conn, str(self.gid), str(uid), 1_700_000_000)
            conn.execute(
                "UPDATE user_pathways SET pathway_id = ?, sequence_num = ? WHERE guild_id = ? AND user_id = ?",
                (pathway_id, seq, str(self.gid), str(uid)),
            )
        return types.SimpleNamespace(
            id=uid,
            display_name=name,
            mention=f"<@{uid}>",
            display_avatar=types.SimpleNamespace(url="https://example.com/av.png"),
            guild_permissions=types.SimpleNamespace(manage_guild=True),
        )

    def test_solo_combat_dual_mode_embed_and_lobby_coop_flow(self):
        u1 = self._seed_beyonder(501, "Klein", "fool", 7)
        u2 = self._seed_beyonder(502, "Audrey", "sun", 7)

        async def _run():
            mock_bot = types.SimpleNamespace(
                get_guild=lambda _gid: None,
                get_channel=lambda _cid: None,
                get_partial_messageable=lambda _cid: None,
                wait_until_ready=AsyncMock(),
                add_view=lambda _v: None,
            )
            # Patch get_economy_db BEFORE instantiating BossRaidCommands so data/economy.db is untouched
            with (
                patch("cogs.Minigame.boss_raid.get_economy_db", return_value=self.db),
                patch("cogs.Minigame.boss_raid.emit_log", new=AsyncMock()),
            ):
                cog = BossRaidCommands(mock_bot)
                try:
                    sent: list[dict] = []
                    edited: list[dict] = []

                    def _make_inter(user, channel_id: int, msg_id: int = 9001):
                        return types.SimpleNamespace(
                            guild=types.SimpleNamespace(id=self.gid, name="LoTM"),
                            channel=types.SimpleNamespace(id=channel_id),
                            author=user,
                            message=types.SimpleNamespace(id=msg_id),
                            response=types.SimpleNamespace(
                                is_done=lambda: False,
                                send_message=AsyncMock(side_effect=lambda *args, **kw: sent.append({"args": args, **kw})),
                                edit_message=AsyncMock(side_effect=lambda *args, **kw: edited.append({"args": args, **kw})),
                            ),
                            original_message=AsyncMock(return_value=types.SimpleNamespace(id=msg_id)),
                        )

                    # 1) /boss solo -> active combat embed uses compact thumbnail (<1400 chars), retreat -> full image
                    await cog.boss_solo.callback(cog, _make_inter(u1, 100, 9001), boss_id="nightwatcher")
                    self.assertEqual(len(sent), 1)
                    combat_emb = sent[0]["embed"]
                    self.assertEqual(combat_emb.thumbnail.url, "attachment://boss1_nightwatcher.jpg")
                    total_chars = len(combat_emb.title or "") + len(combat_emb.description or "") + sum(
                        len(f.name) + len(f.value) for f in combat_emb.fields
                    )
                    self.assertLess(total_chars, 1400)

                    c_view = BossCombatView(cog)
                    def_btn = next(b for b in c_view.children if b.custom_id == "boss_act:def")
                    await def_btn.callback(_make_inter(u1, 100, 9001))
                    self.assertEqual(len(edited), 1)  # Round 1 resolved immediately on sole player's lock-in!
                    self.assertIn("Vòng 2/", edited[-1]["embed"].title)

                    retreat_btn = next(b for b in c_view.children if b.custom_id == "boss_act:retreat")
                    await retreat_btn.callback(_make_inter(u1, 100, 9001))
                    res_emb = edited[-1]["embed"]
                    self.assertIn("Rút Lui An Toàn", res_emb.title)
                    self.assertEqual(res_emb.image.url, "attachment://boss1_nightwatcher.jpg")
                    self.assertEqual(self.db.get_wallet(self.gid, u1.id)["balance"], 9800)  # 400 fee, 50% (200) refunded

                    # 2) /boss config validates min=5 on create_cooldown_sec, updates valid values, plus /boss status & /boss codex
                    sent.clear()
                    await cog.boss_config.callback(cog, _make_inter(u1, 101), setting="create_cooldown_sec", value="0")
                    self.assertEqual(config.get_nested("BOSS_CONFIG.create_cooldown_sec"), 45)
                    await cog.boss_config.callback(cog, _make_inter(u1, 101), setting="create_cooldown_sec", value="5")
                    self.assertEqual(config.get_nested("BOSS_CONFIG.create_cooldown_sec"), 5)
                    with self.db._lock, self.db._connect(write=True) as conn:
                        conn.execute("UPDATE user_boss_progress SET last_create_ts = 0 WHERE guild_id = ?", (str(self.gid),))

                    await cog.boss_status.callback(cog, _make_inter(u1, 101))
                    self.assertIn("Vé thắng còn lại hôm nay", sent[-1]["embed"].description)

                    await cog.boss_codex.callback(cog, _make_inter(u1, 101), boss_id="void_arbiter")
                    self.assertEqual(sent[-1]["embed"].image.url, "attachment://boss3_arbiter.jpg")

                    # 3) /boss lobby -> u2 joins -> u1 starts -> 2-player unanimous retreat
                    sent.clear()
                    edited.clear()
                    await cog.boss_lobby.callback(cog, _make_inter(u1, 102, 9002), boss_id="mirror_parasite")
                    lobby_emb = sent[0]["embed"]
                    self.assertEqual(lobby_emb.image.url, "attachment://boss2_mirror.jpg")

                    l_view = BossLobbyView(cog)
                    join_btn = next(b for b in l_view.children if b.custom_id == "boss_lobby:join")
                    start_btn = next(b for b in l_view.children if b.custom_id == "boss_lobby:start")

                    await join_btn.callback(_make_inter(u2, 102, 9002))
                    self.assertIn("Đội hình (2/3)", edited[-1]["embed"].fields[0].name)

                    await start_btn.callback(_make_inter(u1, 102, 9002))
                    self.assertEqual(edited[-1]["embed"].thumbnail.url, "attachment://boss2_mirror.jpg")

                    # First retreat vote in 2P does NOT close raid yet; second vote closes and refunds 50%
                    sent.clear()
                    await retreat_btn.callback(_make_inter(u1, 102, 9002))
                    self.assertIn("1/2", sent[-1]["args"][0])

                    await retreat_btn.callback(_make_inter(u2, 102, 9002))
                    self.assertIn("Rút Lui An Toàn", edited[-1]["embed"].title)
                    self.assertEqual(self.db.get_wallet(self.gid, u2.id)["balance"], 9500)  # 1000 fee, 50% (500) refunded
                finally:
                    cog.cog_unload()

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
