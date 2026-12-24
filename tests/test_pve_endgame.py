from __future__ import annotations

import asyncio
from copy import deepcopy
from pathlib import Path
import random
import sqlite3
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import disnake

import config
from pve.abyss import (
    compute_abyss_wave_configs,
    get_abyss_milestones,
    get_abyss_season_id,
    get_weekly_abyss_affixes,
    is_abyss_boss_floor,
    is_abyss_unlocked,
    roll_abyss_rewards,
)
from pve.combat import (
    BattleState,
    Combatant,
    DotEffect,
    advance_until_player_turn,
    build_boss_battle,
    execute_player_action,
    run_auto_battle,
)
from pve.combat.ai import _estimate_hit_damage
from pve.combat.builders import build_abyss_battle, build_player_combatant, build_raid_battle
from pve.combat.engine import (
    _apply_damage_to_player, _apply_poison_to_unit as _apply_solo_poison, _effective_spd, _effective_unit_def,
    _execute_enemy_turn, _heal_unit, calc_hit_damage,
)
from pve.constants import ABYSS_AFFIX_IDS, ENGRAVING_IDS
from pve.coop import (
    _CoopBattleRunner,
    _apply_burn_to_boss,
    _apply_poison_to_unit,
    classify_member_role,
    get_coop_config,
    get_coop_dungeon,
    is_member_coop_eligible,
    list_coop_dungeons,
    roll_coop_member_rewards,
    run_coop_dungeon_battle,
)
from pve.data import get_game_data
from pve.forge import (
    ForgeError,
    ascend_ilv_cost,
    ascend_set_rarity_cost,
    craft_mythic_item,
    engrave_cost,
    execute_ascend_ilv,
    execute_ascend_set_rarity,
    execute_engrave,
    execute_refine_mythic,
    execute_reroll,
    format_engraving_description,
    format_mythic_refine_description,
    preview_enhance,
    refine_mythic_cost,
    slot_engraving_pool,
)
from pve.items import format_item_label, generate_item, slot_affix_pool
from pve.stats import aggregate_character_stats, build_expected_player_stats
from utils.economy_db import EconomyDB, InsufficientFundsError
from utils.pve_db import PveDB, PveError
from utils.pve_ui import build_character_profile_embed, format_item_detail_embed


def _assert_embed_fits_discord_limits(tc: unittest.TestCase, embed: disnake.Embed, label: str = "embed") -> None:
    title = embed.title or ""
    desc = embed.description or ""
    footer_txt = (embed.footer.text if embed.footer and embed.footer.text else "") or ""
    author_name = (embed.author.name if embed.author and embed.author.name else "") or ""
    tc.assertLessEqual(len(title), 256, f"{label}: title > 256 ({len(title)})")
    tc.assertLessEqual(len(desc), 4096, f"{label}: description > 4096 ({len(desc)})")
    tc.assertLessEqual(len(footer_txt), 2048, f"{label}: footer > 2048 ({len(footer_txt)})")
    tc.assertLessEqual(len(embed.fields), 25, f"{label}: fields > 25 ({len(embed.fields)})")
    total = len(title) + len(desc) + len(footer_txt) + len(author_name)
    for idx, fld in enumerate(embed.fields):
        tc.assertLessEqual(len(fld.name), 256, f"{label}: field #{idx} name > 256 ({len(fld.name)})")
        tc.assertLessEqual(len(fld.value), 1024, f"{label}: field #{idx} '{fld.name}' value > 1024 ({len(fld.value)})")
        total += len(fld.name) + len(fld.value)
    tc.assertLessEqual(total, 6000, f"{label}: total embed length > 6000 ({total})")


def _assert_view_fits_discord_limits(tc: unittest.TestCase, view: disnake.ui.View, label: str = "view") -> None:
    rows: dict[int, list[disnake.ui.Item]] = {}
    for idx, child in enumerate(view.children):
        row_idx = child.row if child.row is not None else (idx // 5)
        rows.setdefault(row_idx, []).append(child)
    tc.assertLessEqual(len(rows), 5, f"{label}: > 5 component rows ({len(rows)})")
    for r_idx, items in rows.items():
        tc.assertGreaterEqual(r_idx, 0, f"{label}: negative row {r_idx}")
        tc.assertLessEqual(r_idx, 4, f"{label}: row index {r_idx} > 4")
        selects = [c for c in items if isinstance(c, disnake.ui.StringSelect)]
        buttons = [c for c in items if isinstance(c, disnake.ui.Button)]
        if selects:
            tc.assertEqual(len(items), 1, f"{label}: row {r_idx} mixes StringSelect with other components")
            sel = selects[0]
            tc.assertGreaterEqual(len(sel.options), 1, f"{label}: StringSelect on row {r_idx} has 0 options")
            tc.assertLessEqual(len(sel.options), 25, f"{label}: StringSelect on row {r_idx} > 25 options")
            for opt in sel.options:
                tc.assertLessEqual(len(opt.label), 100, f"{label}: select option label > 100")
                if opt.description:
                    tc.assertLessEqual(len(opt.description), 100, f"{label}: select option desc > 100")
        else:
            tc.assertLessEqual(len(buttons), 5, f"{label}: row {r_idx} > 5 buttons ({len(buttons)})")
            for btn in buttons:
                if btn.label:
                    tc.assertLessEqual(len(btn.label), 80, f"{label}: button label > 80 ({btn.label})")


def _make_fake_member(user_id: int = 1001, display_name: str = "TuSiEndgame") -> MagicMock:
    m = MagicMock()
    m.id = user_id
    m.display_name = display_name
    m.bot = False
    m.display_avatar = MagicMock()
    m.display_avatar.url = "https://cdn.discordapp.com/embed/avatars/0.png"
    m.mention = f"<@{user_id}>"
    return m


def _make_strict_interaction(guild_id: int = 888, user_id: int = 1001, display_name: str = "TuSiEndgame") -> MagicMock:
    inter = MagicMock()
    inter.guild = MagicMock()
    inter.guild.id = guild_id
    inter.guild.name = "Endgame Guild"
    inter.channel = MagicMock()
    inter.channel.id = 777
    inter.channel.parent_id = None
    inter.author = _make_fake_member(user_id, display_name)

    sent_payloads: list[dict] = []
    edited_payloads: list[dict] = []
    done_flag = {"done": False}

    async def _strict_send(*args, **kwargs):
        if "view" in kwargs and kwargs["view"] is None:
            raise AttributeError("'NoneType' object has no attribute 'to_components'")
        done_flag["done"] = True
        sent_payloads.append(kwargs)
        msg = MagicMock()
        msg.id = 9999
        msg.channel = inter.channel
        msg.edit = AsyncMock()
        return msg

    async def _strict_edit(*args, **kwargs):
        if "view" in kwargs and kwargs["view"] is None:
            raise AttributeError("'NoneType' object has no attribute 'to_components'")
        edited_payloads.append(kwargs)
        return MagicMock(id=9999, channel=inter.channel)

    inter.response = MagicMock()
    inter.response.is_done = MagicMock(side_effect=lambda: done_flag["done"])
    inter.response.send_message = AsyncMock(side_effect=_strict_send)
    inter.response.edit_message = AsyncMock(side_effect=_strict_edit)
    inter.response.defer = AsyncMock(side_effect=lambda **kw: done_flag.update({"done": True}))
    inter.followup = MagicMock()
    inter.followup.send = AsyncMock(side_effect=_strict_send)
    inter.edit_original_response = AsyncMock(side_effect=_strict_edit)
    inter.original_response = AsyncMock(return_value=MagicMock(id=9999, channel=inter.channel, edit=AsyncMock()))
    inter._sent_payloads = sent_payloads
    inter._edited_payloads = edited_payloads
    return inter


def _setup_endgame_character(
    eco_db: EconomyDB,
    pve_db: PveDB,
    gid: int,
    uid: int,
    *,
    school_id: str = "kiem_tu",
    level_exp: int = 2_000_000,
    realm_idx: int = 7,
    cleared_floors: list[int] | None = None,
    balance: int = 500_000,
    huyen_thiet: int = 500,
    linh_tran: int = 5_000,
    linh_van_thach: int = 200,
    manh_thien_dao: int = 100,
) -> dict:
    cur_state = pve_db.get_character_state(gid, uid)
    if not cur_state.get("school_id"):
        pve_db.choose_initial_school(gid, uid, school_id)
    floors = cleared_floors if cleared_floors is not None else [5, 10, 15, 20, 25, 30, 35, 40, 45, 50]
    import json as _json

    with eco_db._lock, eco_db._connect(write=True) as conn:
        eco_db._ensure_wallet_row(conn, str(gid), str(uid), 1_700_000_000)
        conn.execute(
            "UPDATE wallets SET balance = ? WHERE guild_id = ? AND user_id = ?",
            (int(balance), str(gid), str(uid)),
        )
        eco_db._ensure_cultivation_row(conn, str(gid), str(uid), 1_700_000_000)
        conn.execute(
            "UPDATE user_cultivation SET realm_idx = ?, exp = ? WHERE guild_id = ? AND user_id = ?",
            (int(realm_idx), int(level_exp), str(gid), str(uid)),
        )
        conn.execute(
            """
            UPDATE pve_characters
            SET tower_floor = 50,
                cleared_json = ?,
                huyen_thiet = ?,
                linh_tran = ?,
                linh_van_thach = ?,
                manh_thien_dao = ?,
                stamina = 120
            WHERE guild_id = ? AND user_id = ?
            """,
            (
                _json.dumps(floors),
                int(huyen_thiet),
                int(linh_tran),
                int(linh_van_thach),
                int(manh_thien_dao),
                str(gid),
                str(uid),
            ),
        )
    return pve_db.get_character_state(gid, uid)


def _insert_custom_item(pve_db: PveDB, gid: int, uid: int, item: dict) -> dict:
    with pve_db.eco_db._lock, pve_db.eco_db._connect(write=True) as conn:
        pve_db._insert_item_locked(conn, str(gid), str(uid), item, 1_700_000_000)
    return item


# =============================================================================
# IDEA 3: ENDGAME FORGE (TẾ LUYỆN, THĂNG PHẨM SET, 12 LINH VĂN, TINH LUYỆN ĐỎ)
# =============================================================================


class TestIdea3EndgameForge(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "test_forge_endgame.db"
        self.eco_db = EconomyDB(self.db_path)
        self.pve_db = PveDB(self.eco_db)
        self.gid = 100100
        self.uid = 200200
        with config._CONFIG_LOCK:
            self._orig_cfg = deepcopy(config.RUNTIME_SETTINGS)

    def tearDown(self):
        with config._CONFIG_LOCK:
            config.RUNTIME_SETTINGS = self._orig_cfg
            config._sync_globals()
        self._tmp.cleanup()

    def test_truy_menh_uses_real_raid_hp_for_hits_and_ai(self):
        stats = build_expected_player_stats(50, "kiem_tu", "truong_kiem", "duong_kiem_ho_lo")
        state = build_raid_battle(stats, "bac_minh_con", 50, 350_000, 1_000_000)
        p, boss = state.player, state.enemy

        def damage():
            actual = calc_hit_damage(p, boss, 1, random.Random(1), allow_crit=False)[0]
            predicted = _estimate_hit_damage(p, boss, 1, allow_crit=False)
            return actual, predicted

        baseline = damage()
        p.engraving_codes = ["lv_truy_menh"]
        p.engraving_vals = {"lv_truy_menh": 18}
        self.assertEqual(damage(), baseline)  # Đúng 35% chưa được cộng sát thương.
        boss.cur_hp -= 1
        for buffed, plain in zip(damage(), baseline):
            self.assertAlmostEqual(buffed, plain * 1.18, delta=1)

    def test_ascend_ilv_set_and_cam_uniques(self):
        """Tế Luyện nâng iLv lên 50 cho Set Tím và Cam Unique (Ám Dạ Song Kiếm iLv25, Huyết Ma Đao iLv30, Set Độc Giao/Viêm Ma)."""
        rng = random.Random(301)

        # Reject pham/luc/lam and already iLv 50
        lam_it = generate_item(30, "lam", rng, slot="weapon", base_type="truong_kiem")
        with self.assertRaises(ForgeError):
            ascend_ilv_cost(lam_it)

        already_50 = generate_item(50, "cam", rng, unique_id="huyet_ma_dao")
        with self.assertRaises(ForgeError):
            ascend_ilv_cost(already_50)

        # Cam unique iLv25 vs iLv30: cost scales strictly with (50 - ilv)
        am_da = generate_item(25, "cam", rng, unique_id="am_da_song_kiem")
        huyet_ma = generate_item(30, "cam", rng, unique_id="huyet_ma_dao")
        c_25 = ascend_ilv_cost(am_da)
        c_30 = ascend_ilv_cost(huyet_ma)
        self.assertGreater(c_25["sc"], c_30["sc"])
        self.assertGreater(c_25["linh_tran"], c_30["linh_tran"])
        self.assertGreater(c_25["huyen_thiet"], c_30["huyen_thiet"])
        self.assertGreaterEqual(c_25["linh_van_thach"], c_30["linh_van_thach"])

        up_am_da, paid = execute_ascend_ilv(am_da)
        self.assertEqual(up_am_da["ilv"], 50)
        self.assertEqual(up_am_da["unique_id"], "am_da_song_kiem")
        self.assertEqual(am_da["ilv"], 25)  # pure function does not mutate input
        self.assertEqual(paid["target_ilv"], 50)

        # Set Độc Giao iLv30 -> iLv50
        doc_giao = generate_item(30, "tim", rng, slot="armor", set_id="doc_giao")
        up_set, _ = execute_ascend_ilv(doc_giao)
        self.assertEqual(up_set["ilv"], 50)
        self.assertEqual(up_set["set_id"], "doc_giao")
        self.assertEqual(up_set["rarity"], "tim")

    def test_ascend_set_rarity_tim_to_cam_plus15(self):
        """Thăng Phẩm Set Tím -> Cam: giữ set_id & 2 dòng cố định, nâng iLv=50, mở dòng thứ 4 ở khung Cam, max_enhance=15."""
        gd = get_game_data()
        rng = random.Random(302)
        viem_ma = generate_item(40, "tim", rng, slot="helmet", set_id="viem_ma")
        viem_ma["enhance"] = 12
        old_vals = {a["id"]: a["val"] for a in viem_ma["affixes"]}
        fixed_before = [a["id"] for a in viem_ma["affixes"] if a["fixed"]]
        self.assertEqual(len(fixed_before), 2)

        # Before ascension, Tim max enhance is 12
        with self.assertRaises(ForgeError):
            preview_enhance(viem_ma)

        # Auto-includes iLv->50 surcharge when ilv < 50
        cost_ilv40 = ascend_set_rarity_cost(viem_ma)
        viem_ma_50, _ = execute_ascend_ilv(viem_ma)
        cost_ilv50 = ascend_set_rarity_cost(viem_ma_50)
        self.assertGreater(cost_ilv40["sc"], cost_ilv50["sc"])
        self.assertEqual(cost_ilv40["manh_thien_dao"], cost_ilv50["manh_thien_dao"])

        ascended, costs, new_affix = execute_ascend_set_rarity(viem_ma, rng)
        self.assertEqual(ascended["rarity"], "cam")
        self.assertEqual(ascended["ilv"], 50)
        self.assertEqual(ascended["set_id"], "viem_ma")
        self.assertEqual(len(ascended["affixes"]), 4)
        aff_ids = [a["id"] for a in ascended["affixes"]]
        self.assertEqual(len(aff_ids), len(set(aff_ids)), "Affix sau Thăng Phẩm không được trùng")
        self.assertEqual([a["id"] for a in ascended["affixes"] if a["fixed"]], fixed_before)
        for a in ascended["affixes"][:3]:
            self.assertGreaterEqual(a["val"], old_vals[a["id"]], "Giá trị affix không được giảm khi Thăng Phẩm")

        self.assertIn(new_affix["id"], slot_affix_pool("helmet"))
        self.assertFalse(new_affix["fixed"])
        cam_lo, cam_hi = gd.affixes[new_affix["id"]]["ranges"]["cam"]
        self.assertGreaterEqual(new_affix["val"], cam_lo)
        self.assertLessEqual(new_affix["val"], cam_hi)

        # Now max_enhance is 15 -> preview_enhance succeeds for +12 -> +13!
        prev = preview_enhance(ascended)
        self.assertEqual(prev.max_enhance, 15)
        self.assertEqual(prev.target_level, 13)

        # Reroll still protects fixed affixes (0, 1) and allows rerolling 4th affix (3)
        with self.assertRaises(ForgeError):
            execute_reroll(ascended, 0, "tay_luyen", rng)
        rerolled, _, _, _, new4 = execute_reroll(ascended, 3, "tay_luyen", rng)
        self.assertEqual(len(rerolled["affixes"]), 4)
        self.assertIn(new4["id"], slot_affix_pool("helmet"))

        # Cannot ascend again once Cam, and cannot ascend non-set item
        with self.assertRaises(ForgeError):
            ascend_set_rarity_cost(ascended)
        non_set = generate_item(50, "tim", rng, slot="helmet")
        with self.assertRaises(ForgeError):
            ascend_set_rarity_cost(non_set)

    def test_engrave_gate_modes_and_all_12_engravings_in_stats_and_combat(self):
        """Khắc Linh Văn: cổng +12, khac_moi/mai_van, và kiểm chứng TẤT CẢ 12 Linh Văn trong stats & combat."""
        gd = get_game_data()
        rng = random.Random(303)
        self.assertEqual(set(gd.endgame_forge["engravings"].keys()), set(ENGRAVING_IDS))

        # +11 gate fails, +12 passes
        wep = generate_item(50, "cam", rng, slot="weapon", base_type="truong_kiem")
        wep["enhance"] = 11
        with self.assertRaises(ForgeError):
            engrave_cost(wep, "khac_moi")
        wep["enhance"] = 12
        with self.assertRaises(ForgeError):
            engrave_cost(wep, "mai_van")  # chưa có Linh Văn

        eng1_item, c_new, old_e, new_e = execute_engrave(wep, "khac_moi", rng)
        self.assertIsNone(old_e)
        self.assertIn(new_e["id"], slot_engraving_pool("weapon"))
        self.assertEqual(eng1_item["engraving"], new_e)
        self.assertIn("[Văn]", format_item_label(eng1_item))
        self.assertTrue(len(format_engraving_description(new_e)) > 5)

        # khac_moi re-roll rolls a DIFFERENT engraving when pool > 1
        eng2_item, _, old_e2, new_e2 = execute_engrave(eng1_item, "khac_moi", rng)
        self.assertEqual(old_e2["id"], new_e["id"])
        self.assertNotEqual(new_e2["id"], new_e["id"])

        # mai_van keeps engraving ID and stays inside configured range
        eng3_item, c_mai, old_e3, new_e3 = execute_engrave(eng2_item, "mai_van", rng)
        self.assertEqual(new_e3["id"], old_e3["id"])
        lo, hi = gd.endgame_forge["engravings"][new_e3["id"]]["range"]
        self.assertGreaterEqual(new_e3["val"], lo)
        self.assertLessEqual(new_e3["val"], hi)
        self.assertLess(c_mai["linh_van_thach"], c_new["linh_van_thach"])

        # --- Verify 2 static stat engravings in pve/stats.py ---
        base_ring = generate_item(50, "cam", random.Random(10), slot="ring")
        base_ring["enhance"] = 12
        base_stats = aggregate_character_stats(50, "kiem_tu", [base_ring])

        # 1. lv_bao_liet (+cdmg)
        r_bl = deepcopy(base_ring)
        r_bl["engraving"] = {"id": "lv_bao_liet", "val": 18}
        st_bl = aggregate_character_stats(50, "kiem_tu", [r_bl])
        self.assertAlmostEqual(st_bl.cdmg - base_stats.cdmg, 18.0, places=2)
        self.assertIn("lv_bao_liet", st_bl.engraving_codes)

        # 2. lv_ho_than (+dr)
        base_armor = generate_item(50, "cam", random.Random(11), slot="armor")
        base_armor["enhance"] = 12
        st_arm_base = aggregate_character_stats(50, "binh_gia", [base_armor])
        a_ht = deepcopy(base_armor)
        a_ht["engraving"] = {"id": "lv_ho_than", "val": 6}
        st_ht = aggregate_character_stats(50, "binh_gia", [a_ht])
        self.assertAlmostEqual(st_ht.dr - st_arm_base.dr, 6.0, places=2)

        # --- Verify 10 combat engravings in builders.py & engine.py ---
        def _mk_pair(eng_code: str | None = None, eng_val: float = 0.0, *, school: str = "kiem_tu"):
            p = Combatant(
                name="P",
                level=50,
                max_hp=1000,
                cur_hp=1000,
                atk=200,
                def_=100,
                spd=110,
                crit=10.0,
                cdmg=150.0,
                school_id=school,
                weapon_id="truong_kiem",
                engraving_codes=[eng_code] if eng_code else [],
                engraving_vals={eng_code: eng_val} if eng_code else {},
            )
            e = Combatant(
                name="E",
                level=50,
                max_hp=2000,
                cur_hp=2000,
                atk=200,
                def_=100,
                spd=100,
                is_boss=True,
            )
            return p, e

        # 3. lv_cuong_cong (+14% dmg when HP > 70%)
        p0, e0 = _mk_pair()
        p1, e1 = _mk_pair("lv_cuong_cong", 14.0)
        d0, _ = calc_hit_damage(p0, e0, 1.0, allow_crit=False, use_variance=False, attacker_is_enemy=False, defender_is_enemy=True)
        d1, _ = calc_hit_damage(p1, e1, 1.0, allow_crit=False, use_variance=False, attacker_is_enemy=False, defender_is_enemy=True)
        self.assertAlmostEqual(d1 / d0, 1.14, delta=0.02)
        p1.cur_hp = 600  # <= 70%
        d1_low, _ = calc_hit_damage(p1, e1, 1.0, allow_crit=False, use_variance=False, attacker_is_enemy=False, defender_is_enemy=True)
        self.assertEqual(d1_low, d0)

        # 4. lv_pha_khien (+35% dmg vs shielded enemy)
        p0, e0 = _mk_pair()
        p1, e1 = _mk_pair("lv_pha_khien", 35.0)
        e0.shield = 500
        e1.shield = 500
        d0, _ = calc_hit_damage(p0, e0, 1.0, allow_crit=False, use_variance=False, attacker_is_enemy=False, defender_is_enemy=True)
        d1, _ = calc_hit_damage(p1, e1, 1.0, allow_crit=False, use_variance=False, attacker_is_enemy=False, defender_is_enemy=True)
        self.assertAlmostEqual(d1 / d0, 1.35, delta=0.02)
        e1.shield = 0
        d1_nosh, _ = calc_hit_damage(p1, e1, 1.0, allow_crit=False, use_variance=False, attacker_is_enemy=False, defender_is_enemy=True)
        self.assertEqual(d1_nosh, d0)

        # 5. lv_truy_menh (+18% dmg vs enemy < 35% HP)
        p0, e0 = _mk_pair()
        p1, e1 = _mk_pair("lv_truy_menh", 18.0)
        e0.cur_hp = 600
        e1.cur_hp = 600  # 30% < 35%
        d0, _ = calc_hit_damage(p0, e0, 1.0, allow_crit=False, use_variance=False, attacker_is_enemy=False, defender_is_enemy=True)
        d1, _ = calc_hit_damage(p1, e1, 1.0, allow_crit=False, use_variance=False, attacker_is_enemy=False, defender_is_enemy=True)
        self.assertAlmostEqual(d1 / d0, 1.18, delta=0.02)
        e1.cur_hp = 1000  # 50% >= 35%
        d1_hi, _ = calc_hit_damage(p1, e1, 1.0, allow_crit=False, use_variance=False, attacker_is_enemy=False, defender_is_enemy=True)
        self.assertEqual(d1_hi, d0)

        # 6. lv_khai_thuan (battle start shield 15% Max HP)
        st_base = build_expected_player_stats(50, "binh_gia", "dai_dao", "ho_thuan")
        st_kt = deepcopy(st_base)
        st_kt.engraving_codes = ["lv_khai_thuan"]
        st_kt.engraving_vals = {"lv_khai_thuan": 15.0}
        c_kt = build_player_combatant(st_kt)
        self.assertEqual(c_kt.shield, round(c_kt.max_hp * 0.15))

        # 7. lv_phan_thu (while guarding, reflect 45% raw_dmg)
        p1, e1 = _mk_pair("lv_phan_thu", 45.0)
        p1.guarding = True
        st_ref = BattleState(mode="boss", player=p1, enemy=e1, player_turn=1)
        hp_before = e1.cur_hp
        _apply_damage_to_player(st_ref, 200, allow_reflect=True, rng=random.Random(1))
        self.assertEqual(hp_before - e1.cur_hp, round(200 * 0.45))

        # 8. lv_bat_khuat (<40% HP reduces incoming dmg by 18%)
        p0, e0 = _mk_pair()
        p1, e1 = _mk_pair("lv_bat_khuat", 18.0)
        p0.cur_hp = 350
        p1.cur_hp = 350  # 35% < 40%
        d0, _ = calc_hit_damage(e0, p0, 1.0, allow_crit=False, use_variance=False, attacker_is_enemy=True, defender_is_enemy=False)
        d1, _ = calc_hit_damage(e1, p1, 1.0, allow_crit=False, use_variance=False, attacker_is_enemy=True, defender_is_enemy=False)
        self.assertAlmostEqual(d1 / d0, 0.82, delta=0.02)
        p1.cur_hp = 800  # 80% >= 40%
        d1_hi, _ = calc_hit_damage(e1, p1, 1.0, allow_crit=False, use_variance=False, attacker_is_enemy=True, defender_is_enemy=False)
        self.assertEqual(d1_hi, d0)

        # 9. lv_toc_hanh (+300 gauge at battle start)
        st_th = deepcopy(st_base)
        st_th.engraving_codes = ["lv_toc_hanh"]
        st_th.engraving_vals = {"lv_toc_hanh": 300.0}
        c_th = build_player_combatant(st_th)
        self.assertEqual(c_th.gauge, 300)

        # 10. lv_cam_lieu (crit applies 1t no_heal_turns)
        p_cl, e_cl = _mk_pair("lv_cam_lieu", 100.0)  # 100% for deterministic trigger check
        p_cl.crit = 100.0
        st_cl = BattleState(mode="boss", player=p_cl, enemy=e_cl, player_turn=1)
        execute_player_action(st_cl, "basic", random.Random(5), auto_advance=False)
        self.assertGreaterEqual(e_cl.no_heal_turns, 1)

        # 11. lv_khoi_linh (puppets +30% max_hp & atk_factor)
        st_mg = build_expected_player_stats(50, "mac_gia", "co_quan_no", "khoi_loi_ti")
        c_mg0 = build_player_combatant(st_mg)
        st_mg_kl = deepcopy(st_mg)
        st_mg_kl.engraving_codes = ["lv_khoi_linh"]
        st_mg_kl.engraving_vals = {"lv_khoi_linh": 30.0}
        c_mg1 = build_player_combatant(st_mg_kl)
        self.assertAlmostEqual(c_mg1.puppets[0].max_hp / c_mg0.puppets[0].max_hp, 1.30, delta=0.02)
        self.assertAlmostEqual(c_mg1.puppets[0].atk_factor / c_mg0.puppets[0].atk_factor, 1.30, delta=0.02)

        # 12. lv_linh_van_hoi (every 3 turns heals 8% Max HP)
        p_lvh, e_lvh = _mk_pair("lv_linh_van_hoi", 8.0)
        p_lvh.cur_hp = 500
        p_lvh.gauge = 1000
        e_lvh.gauge = 0
        e_lvh.spd = 20
        st_lvh = BattleState(mode="boss", player=p_lvh, enemy=e_lvh, player_turn=2)
        advance_until_player_turn(st_lvh, random.Random(9))
        self.assertEqual(st_lvh.player_turn, 3)
        self.assertEqual(p_lvh.cur_hp, 500 + round(1000 * 0.08))

    def test_mythic_refine_both_paths_and_all_8_combat_scalings(self):
        """Tinh Luyện Đồ Đỏ R1->R5 qua cả Mảnh Thiên Đạo & dung hợp trùng; kiểm chứng scaling của cả 8 Đồ Đỏ."""
        rng = random.Random(304)
        mythic, _ = craft_mythic_item("khai_thien_dao", 50, rng, item_id="m_main")
        dup1, _ = craft_mythic_item("khai_thien_dao", 50, rng, item_id="m_dup1")
        other_m, _ = craft_mythic_item("hu_vo_song_kiem", 50, rng, item_id="m_other")

        # Reject non-mythic, self-sacrifice, wrong unique_id, equipped/locked duplicate
        cam_w = generate_item(50, "cam", rng, slot="weapon", base_type="dai_dao")
        with self.assertRaises(ForgeError):
            refine_mythic_cost(cam_w)
        with self.assertRaises(ForgeError):
            execute_refine_mythic(mythic, sacrifice_item=mythic)
        with self.assertRaises(ForgeError):
            execute_refine_mythic(mythic, sacrifice_item=other_m)
        dup_locked = deepcopy(dup1)
        dup_locked["locked"] = True
        with self.assertRaises(ForgeError):
            execute_refine_mythic(mythic, sacrifice_item=dup_locked)
        dup_eq = deepcopy(dup1)
        dup_eq["equipped"] = True
        with self.assertRaises(ForgeError):
            execute_refine_mythic(mythic, sacrifice_item=dup_eq)

        # Path A: Mảnh Thiên Đạo (R1 -> R2)
        m_r2, c_shard = execute_refine_mythic(mythic)
        self.assertEqual(m_r2["refine_level"], 1)
        self.assertGreater(c_shard["manh_thien_dao"], 0)
        self.assertIn("[R2]", format_item_label(m_r2))

        # Path B: Duplicate sacrifice (R2 -> R3) has 0 shards & discounted SC/dust
        c_step2_shard = refine_mythic_cost(m_r2, use_duplicate=False)
        m_r3, c_dup = execute_refine_mythic(m_r2, sacrifice_item=dup1)
        self.assertEqual(m_r3["refine_level"], 2)
        self.assertEqual(c_dup["manh_thien_dao"], 0)
        self.assertLess(c_dup["sc"], c_step2_shard["sc"])
        self.assertLess(c_dup["linh_tran"], c_step2_shard["linh_tran"])

        # Continue to R5 (refine_level == 4), then reject R6
        m_r4, _ = execute_refine_mythic(m_r3)
        m_r5, _ = execute_refine_mythic(m_r4)
        self.assertEqual(m_r5["refine_level"], 4)
        self.assertIn("[R5]", format_item_label(m_r5))
        with self.assertRaises(ForgeError):
            refine_mythic_cost(m_r5)

        # --- Verify ALL 8 Mythics scaling R1 (r=0) vs R5 (r=4) ---
        for uid_key in get_game_data().uniques_cfg["mythic_pool"]:
            d0 = format_mythic_refine_description(uid_key, 0)
            d4 = format_mythic_refine_description(uid_key, 4)
            self.assertNotEqual(d0, d4, f"Mô tả Tinh Luyện {uid_key} phải khác giữa R1 và R5")

        # 1. khai_thien_dao: 4.00 vs 5.00 on turn 5
        def _run_ktd(r_lv: int) -> int:
            p = Combatant(
                name="P", level=50, max_hp=2000, cur_hp=2000, atk=300, def_=100, spd=100, crit=0.0,
                school_id="binh_gia", weapon_id="dai_dao", effect_codes=["unique_khai_thien_dao"],
                refine_map={"khai_thien_dao": r_lv},
            )
            e = Combatant(name="E", level=50, max_hp=50000, cur_hp=50000, atk=10, def_=500, spd=100, is_boss=True)
            st = BattleState(mode="boss", player=p, enemy=e, player_turn=5)
            execute_player_action(st, "guard", random.Random(7), auto_advance=False)
            return 50000 - e.cur_hp

        self.assertGreater(_run_ktd(4), _run_ktd(0) * 1.18)

        # 2. hu_vo_song_kiem: second_hit_mult 0.50 vs 0.74
        def _run_hvsk(r_lv: int) -> int:
            p = Combatant(
                name="P", level=50, max_hp=2000, cur_hp=2000, atk=300, def_=100, spd=100, crit=0.0,
                school_id="vo_phu", weapon_id="song_kiem", effect_codes=["unique_hu_vo_song_kiem"],
                refine_map={"hu_vo_song_kiem": r_lv},
            )
            e = Combatant(name="E", level=50, max_hp=50000, cur_hp=50000, atk=10, def_=100, spd=100, is_boss=True)
            st = BattleState(mode="boss", player=p, enemy=e, player_turn=1)
            execute_player_action(st, "basic", random.Random(8), auto_advance=False)
            return 50000 - e.cur_hp

        self.assertGreater(_run_hvsk(4), _run_hvsk(0) * 1.10)

        # 3. tinh_ha_phu_but: cur_hp_pct 0.15->0.21, max_atk_cap 3.0->4.2
        def _run_thpb(r_lv: int) -> int:
            p = Combatant(
                name="P", level=50, max_hp=2000, cur_hp=2000, atk=300, def_=100, spd=100, crit=0.0,
                school_id="phu_luc", weapon_id="phu_but", effect_codes=["unique_tinh_ha_phu_but"],
                refine_map={"tinh_ha_phu_but": r_lv},
            )
            e = Combatant(name="E", level=50, max_hp=50000, cur_hp=50000, atk=10, def_=100, spd=100, is_boss=True)
            st = BattleState(mode="boss", player=p, enemy=e, player_turn=1)
            execute_player_action(st, "weapon_skill", random.Random(9), auto_advance=False)
            return 50000 - e.cur_hp

        self.assertGreater(_run_thpb(4), _run_thpb(0) + 300)

        # 4. thanh_nhan_gioi_xich: def_down_per_debuff 0.04 -> 0.072 (5 debuffs: -20% vs -36%)
        e_deb = Combatant(
            name="E", level=50, max_hp=10000, cur_hp=10000, atk=100, def_=1000, spd=100, is_boss=True,
            atk_down_turns=2, def_down_turns=2, def_down_val=0.0, spd_down_turns=2, no_heal_turns=2, silenced_turns=2,
        )
        p_tn0 = Combatant(
            name="P", level=50, max_hp=1000, cur_hp=1000, atk=200, def_=100, spd=100,
            school_id="nho_gia", effect_codes=["unique_thanh_nhan_gioi_xich"], refine_map={"thanh_nhan_gioi_xich": 0},
        )
        p_tn4 = deepcopy(p_tn0)
        p_tn4.refine_map = {"thanh_nhan_gioi_xich": 4}
        self.assertAlmostEqual(_effective_unit_def(e_deb, p_tn0), 800.0, places=2)
        self.assertAlmostEqual(_effective_unit_def(e_deb, p_tn4), 640.0, places=2)

        # 5. tran_quoc_than_thuan: burst_mult 1.00 vs 1.48 on shield break
        def _run_tqtt(r_lv: int) -> int:
            p = Combatant(
                name="P", level=50, max_hp=2000, cur_hp=2000, atk=200, def_=100, spd=100,
                school_id="binh_gia", shield=500, effect_codes=["unique_tran_quoc_than_thuan"],
                refine_map={"tran_quoc_than_thuan": r_lv},
            )
            e = Combatant(name="E", level=50, max_hp=10000, cur_hp=10000, atk=100, def_=100, spd=100, is_boss=True)
            st = BattleState(mode="boss", player=p, enemy=e, player_turn=1)
            _apply_damage_to_player(st, 600, allow_reflect=False, rng=random.Random(1))
            return 10000 - e.cur_hp

        self.assertEqual(_run_tqtt(0), 500)
        self.assertEqual(_run_tqtt(4), round(500 * 1.48))

        # 6. van_co_khoi_ti: explode_mult 1.50->2.50, puppet_atk_bonus 0.00->0.20
        vc0, _ = craft_mythic_item("van_co_khoi_ti", 50, random.Random(31))
        vc4 = deepcopy(vc0)
        vc4["refine_level"] = 4
        c_vc0 = build_player_combatant(aggregate_character_stats(50, "mac_gia", [vc0]))
        c_vc4 = build_player_combatant(aggregate_character_stats(50, "mac_gia", [vc4]))
        self.assertAlmostEqual(c_vc4.puppets[0].atk_factor - c_vc0.puppets[0].atk_factor, 0.20, places=4)
        self.assertAlmostEqual(c_vc0.puppets[0].explode_mult, 1.50, places=4)
        self.assertAlmostEqual(c_vc4.puppets[0].explode_mult, 2.50, places=4)

        # 7. thoi_khong_gioi_chi: extra_spd = 3 * r in aggregate_character_stats
        tk0, _ = craft_mythic_item("thoi_khong_gioi_chi", 50, random.Random(32))
        tk4 = deepcopy(tk0)
        tk4["refine_level"] = 4
        st_tk0 = aggregate_character_stats(50, "kiem_tu", [tk0])
        st_tk4 = aggregate_character_stats(50, "kiem_tu", [tk4])
        self.assertEqual(st_tk4.spd - st_tk0.spd, 12)

        # 8. niet_ban_ngoc_boi: revive_hp_pct 0.40 vs 0.72
        def _run_nb(r_lv: int) -> int:
            p = Combatant(
                name="P", level=50, max_hp=1000, cur_hp=100, atk=200, def_=100, spd=100,
                school_id="kiem_tu", effect_codes=["unique_niet_ban_ngoc_boi"],
                refine_map={"niet_ban_ngoc_boi": r_lv},
            )
            e = Combatant(name="E", level=50, max_hp=10000, cur_hp=10000, atk=100, def_=100, spd=100, is_boss=True)
            st = BattleState(mode="boss", player=p, enemy=e, player_turn=1)
            _apply_damage_to_player(st, 500, allow_reflect=False, rng=random.Random(1))
            return p.cur_hp

        self.assertEqual(_run_nb(0), 400)
        self.assertEqual(_run_nb(4), 720)

    def test_db_endgame_forge_acid_rollback_and_legacy_migration(self):
        """DB ACID: cổng Tầng 50, rollback nguyên tử khi thiếu SC/tài nguyên, và migration từ schema cũ."""
        # 1. Floor 50 gate enforced before clearing 50
        _setup_endgame_character(self.eco_db, self.pve_db, self.gid, self.uid, cleared_floors=[5, 10])
        set_it = _insert_custom_item(
            self.pve_db, self.gid, self.uid, generate_item(30, "tim", random.Random(41), slot="armor", set_id="doc_giao")
        )
        with self.assertRaises(PveError):
            self.pve_db.ascend_item_ilv(self.gid, self.uid, set_it["id"][:6])

        # Unlock floor 50 & test ACID rollback on insufficient SC (resources must NOT be deducted)
        _setup_endgame_character(
            self.eco_db,
            self.pve_db,
            self.gid,
            self.uid,
            cleared_floors=[50],
            balance=10,
            huyen_thiet=50,
            linh_tran=500,
            linh_van_thach=20,
            manh_thien_dao=10,
        )
        with self.assertRaises(InsufficientFundsError):
            self.pve_db.ascend_item_ilv(self.gid, self.uid, set_it["id"][:6])
        st = self.pve_db.get_character_state(self.gid, self.uid)
        self.assertEqual(st["huyen_thiet"], 50)
        self.assertEqual(st["linh_tran"], 500)
        self.assertEqual(st["linh_van_thach"], 20)
        self.assertEqual(self.pve_db.get_item(self.gid, self.uid, set_it["id"])["ilv"], 30)

        # Fund SC -> full pipeline: ascend_ilv -> ascend_set_rarity -> enhance+12 -> engrave -> refine mythic (both paths)
        _setup_endgame_character(self.eco_db, self.pve_db, self.gid, self.uid, balance=500_000)
        res_ilv = self.pve_db.ascend_item_ilv(self.gid, self.uid, set_it["id"][:6])
        self.assertEqual(res_ilv["new_ilv"], 50)

        res_set = self.pve_db.ascend_set_rarity(self.gid, self.uid, set_it["id"][:6], seed=99)
        self.assertEqual(res_set["item"]["rarity"], "cam")
        self.assertEqual(len(res_set["item"]["affixes"]), 4)
        self.assertEqual(res_set["item"]["set_id"], "doc_giao")

        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            conn.execute("UPDATE pve_items SET enhance = 12, equipped = 1 WHERE id = ?", (set_it["id"],))
        res_eng = self.pve_db.engrave_item(self.gid, self.uid, set_it["id"][:6], mode="khac_moi", seed=123)
        self.assertIsNotNone(res_eng["new_engraving"])
        reloaded = self.pve_db.get_item(self.gid, self.uid, set_it["id"])
        self.assertEqual(reloaded["engraving"], res_eng["new_engraving"])

        # Refine mythic via shards and via duplicate sacrifice (verifies sacrifice deleted atomically)
        m1, _ = craft_mythic_item("khai_thien_dao", 50, random.Random(51), item_id="mythic_keep_01")
        m2, _ = craft_mythic_item("khai_thien_dao", 50, random.Random(52), item_id="mythic_sac_02")
        _insert_custom_item(self.pve_db, self.gid, self.uid, m1)
        _insert_custom_item(self.pve_db, self.gid, self.uid, m2)
        ref1 = self.pve_db.refine_mythic_item(self.gid, self.uid, m1["id"][:8])
        self.assertEqual(ref1["new_refine_level"], 1)
        ref2 = self.pve_db.refine_mythic_item(self.gid, self.uid, m1["id"][:8], sacrifice_item_id=m2["id"][:8])
        self.assertEqual(ref2["new_refine_level"], 2)
        self.assertTrue(ref2["used_duplicate"])
        with self.assertRaises(PveError):
            self.pve_db.get_item(self.gid, self.uid, m2["id"])

        # Verify UI embeds for engraved Set & refined Mythic fit Discord limits
        member = _make_fake_member(self.uid, "ForgeMaster")
        item_emb1 = format_item_detail_embed(reloaded, school_id="kiem_tu", requester=member)
        item_emb2 = format_item_detail_embed(ref2["item"], school_id="kiem_tu", requester=member)
        prof_emb = build_character_profile_embed(member, self.pve_db.get_character_state(self.gid, self.uid), detailed=True, requester=member)
        _assert_embed_fits_discord_limits(self, item_emb1, "engraved_set_embed")
        _assert_embed_fits_discord_limits(self, item_emb2, "refined_mythic_embed")
        _assert_embed_fits_discord_limits(self, prof_emb, "endgame_profile_embed")
        self.assertIn("Linh Văn Thạch", prof_emb.fields[2].value)

        # 2. Legacy schema migration test (old DB lacking linh_van_thach / engraving_json / refine_level)
        legacy_path = Path(self._tmp.name) / "legacy.db"
        eco_legacy = EconomyDB(legacy_path)
        with eco_legacy._lock, eco_legacy._connect(write=True) as conn:
            conn.executescript(
                """
                CREATE TABLE pve_characters (
                    guild_id TEXT NOT NULL, user_id TEXT NOT NULL, school_id TEXT,
                    stamina INTEGER NOT NULL DEFAULT 120, stamina_ts INTEGER NOT NULL DEFAULT 0,
                    huyen_thiet INTEGER NOT NULL DEFAULT 0, linh_tran INTEGER NOT NULL DEFAULT 0,
                    cong_hien INTEGER NOT NULL DEFAULT 0, manh_thien_dao INTEGER NOT NULL DEFAULT 0,
                    hoi_linh_dan INTEGER NOT NULL DEFAULT 0, tower_floor INTEGER NOT NULL DEFAULT 1,
                    floor_wins INTEGER NOT NULL DEFAULT 0, cleared_json TEXT NOT NULL DEFAULT '[]',
                    cam_pity INTEGER NOT NULL DEFAULT 0, inv_cap INTEGER NOT NULL DEFAULT 60,
                    inv_expansions INTEGER NOT NULL DEFAULT 0, settings_json TEXT NOT NULL DEFAULT '{}',
                    titles_json TEXT NOT NULL DEFAULT '{}', jail_until INTEGER NOT NULL DEFAULT 0,
                    jail_strikes INTEGER NOT NULL DEFAULT 0, jail_strike_ts INTEGER NOT NULL DEFAULT 0,
                    daily_shop_date TEXT, daily_shop_hoi_linh INTEGER NOT NULL DEFAULT 0,
                    last_action_ts INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
                    PRIMARY KEY (guild_id, user_id)
                );
                CREATE TABLE pve_items (
                    id TEXT PRIMARY KEY, guild_id TEXT NOT NULL, user_id TEXT NOT NULL,
                    slot TEXT NOT NULL, base_type TEXT NOT NULL, rarity TEXT NOT NULL,
                    ilv INTEGER NOT NULL, quality REAL NOT NULL, enhance INTEGER NOT NULL DEFAULT 0,
                    pity_level INTEGER NOT NULL DEFAULT 0, pity_bonus REAL NOT NULL DEFAULT 0.0,
                    stones_spent INTEGER NOT NULL DEFAULT 0, sc_spent INTEGER NOT NULL DEFAULT 0,
                    affixes_json TEXT NOT NULL DEFAULT '[]', unique_id TEXT, set_id TEXT,
                    locked INTEGER NOT NULL DEFAULT 0, equipped INTEGER NOT NULL DEFAULT 0,
                    reroll_count INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL
                );
                """
            )
        pve_legacy = PveDB(eco_legacy)
        with eco_legacy._lock, eco_legacy._connect(write=False) as conn:
            c_cols = {r["name"] for r in conn.execute("PRAGMA table_info(pve_characters)").fetchall()}
            i_cols = {r["name"] for r in conn.execute("PRAGMA table_info(pve_items)").fetchall()}
        self.assertIn("linh_van_thach", c_cols)
        self.assertIn("engraving_json", i_cols)
        self.assertIn("refine_level", i_cols)
        pve_legacy.admin_give_resource(1, 2, "linh_van_thach", 7)
        self.assertEqual(pve_legacy.get_character_state(1, 2)["linh_van_thach"], 7)


# =============================================================================
# IDEA 1: TÂM MA VỰC (ENDLESS 51->INF, 8 THIÊN KIẾP, ĐA ĐỢT, DB & BXH)
# =============================================================================


class TestIdea1TamMaVucAbyss(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "test_abyss.db"
        self.eco_db = EconomyDB(self.db_path)
        self.pve_db = PveDB(self.eco_db)
        self.gid = 300300
        self.uid = 400400

    def tearDown(self):
        self._tmp.cleanup()

    def test_shield_burst_and_reflect_do_not_hit_next_wave(self):
        stats = build_expected_player_stats(50, "binh_gia", "dai_dao", "ho_thuan")
        stats.effect_codes = ["unique_tran_quoc_than_thuan", "unique_kinh_cuc_quan"]
        state = build_abyss_battle(stats, 51, [], random.Random(123))
        state.enemy.cur_hp = 5
        state.player.shield = 100
        _apply_damage_to_player(state, 200)
        self.assertEqual(state.wave_index, 2)
        self.assertEqual(state.enemy.cur_hp, state.enemy.max_hp)
        self.assertEqual(state.player.cur_hp, state.player.max_hp - 100)

    def test_unlock_gate_weekly_affixes_and_wave_configs(self):
        """Cổng Tầng 50, Thiên Kiếp tuần xác định (2 ở T51..69, 3 ở T70+), cấu trúc 2 đợt / 3 đợt Boss."""
        self.assertFalse(is_abyss_unlocked([5, 10, 45]))
        self.assertTrue(is_abyss_unlocked([5, 50]))

        a1 = get_weekly_abyss_affixes("2026-W52", floor=51)
        a2 = get_weekly_abyss_affixes("2026-W52", floor=51)
        a_deep = get_weekly_abyss_affixes("2026-W52", floor=70)
        self.assertEqual(a1, a2)
        self.assertEqual(len(a1), 2)
        self.assertEqual(len(a_deep), 3)
        self.assertEqual([x["id"] for x in a_deep[:2]], [x["id"] for x in a1])
        for a in a_deep:
            self.assertIn(a["id"], ABYSS_AFFIX_IDS)

        w51 = compute_abyss_wave_configs(51, random.Random(1))
        w55 = compute_abyss_wave_configs(55, random.Random(1))
        w60 = compute_abyss_wave_configs(60, random.Random(1))
        self.assertEqual(len(w51), 2)
        self.assertFalse(is_abyss_boss_floor(51))
        self.assertEqual(len(w55), 3)
        self.assertTrue(is_abyss_boss_floor(55))
        self.assertEqual(w55[2]["role"], "abyss_boss")
        self.assertGreater(w60[2]["max_hp"], w55[2]["max_hp"])

        # Rewards scale and guarantee linh_van_thach + iLv50 items
        rw51 = roll_abyss_rewards(51, random.Random(7), first_season_clear=True)
        self.assertGreaterEqual(rw51["linh_van_thach"], 2)
        self.assertGreaterEqual(len(rw51["items"]), 2)
        for it in rw51["items"]:
            self.assertEqual(it["ilv"], 50)

    def test_abyss_hp_curve_and_boss_overrides(self):
        from pve.abyss import _abyss_hp_scale

        scaling = get_game_data().abyss["scaling"]
        regular = [f for f in range(51, 112) if not is_abyss_boss_floor(f)]
        hp = [compute_abyss_wave_configs(f, random.Random(10))[-1]["max_hp"] for f in regular]
        self.assertTrue(all(a < b for a, b in zip(hp, hp[1:])))
        for f in (55, 60, 65, 70, 80):
            self.assertEqual(_abyss_hp_scale(f, scaling), scaling["boss_hp_curve"][str(f)])
        self.assertAlmostEqual(
            _abyss_hp_scale(54, scaling) + _abyss_hp_scale(56, scaling),
            2 * _abyss_hp_scale(55, dict(scaling, boss_hp_curve={})),
        )
        for affix in get_weekly_abyss_affixes("2026-W52", floor=70):
            self.assertNotIn("{", affix["short"])
            self.assertTrue(affix["description"])

    def test_abyss_respite_repairs_only_innate_puppet_once(self):
        from pve.combat.engine import _handle_enemy_defeated
        from pve.combat.model import PuppetState

        stats = build_expected_player_stats(50, "mac_gia", "co_quan_no", "khoi_loi_ti")
        state = build_abyss_battle(stats, 55, [], random.Random(8))
        innate = state.player.puppets[0]
        innate.cur_hp = 0
        state.player.puppets.append(PuppetState("expired", 100, 0, 0.2, 0.1))
        self.assertTrue(_handle_enemy_defeated(state))
        restored = BattleState.from_dict(state.to_dict())
        self.assertEqual(restored.player.puppets[0].cur_hp, round(innate.max_hp * 0.65))
        self.assertEqual(restored.player.puppets[1].cur_hp, 0)
        restored.player.puppets[0].cur_hp = innate.max_hp - 1
        self.assertTrue(_handle_enemy_defeated(restored))
        self.assertEqual(restored.player.puppets[0].cur_hp, innate.max_hp)

    def test_all_8_abyss_affixes_and_multiwave_progression(self):
        """Kiểm chứng TẤT CẢ 8 Thiên Kiếp trong combat engine & chuyển đợt đa wave."""
        # 1. bang_tam: burn and poison remain active, reduced only on damage ticks
        p = Combatant(
            name="P", level=50, max_hp=2000, cur_hp=2000, atk=250, def_=120, spd=120, crit=100.0,
            school_id="kiem_tu", weapon_id="truong_kiem", offhand_id="phu_hap",
            effect_codes=["set_doc_giao_4", "set_viem_ma_4"],
        )
        e = Combatant(name="E", level=51, max_hp=50000, cur_hp=50000, atk=100, def_=100, spd=100, is_boss=True)
        st_bt = BattleState(mode="abyss", player=p, enemy=e, player_turn=1, abyss_floor=51, abyss_affixes=["bang_tam"])
        execute_player_action(st_bt, "offhand_skill", random.Random(1), auto_advance=False)

        self.assertTrue(any(dot.kind == "burn" for dot in e.dots))
        self.assertTrue(_apply_solo_poison(e, 40, 3, is_enemy=True, abyss_affixes=["bang_tam"]))
        restored = BattleState.from_dict(st_bt.to_dict())
        for turn in range(2):
            enemy = restored.enemy
            before = enemy.cur_hp
            raw = sum(dot.damage for dot in enemy.dots)
            _execute_enemy_turn(restored, random.Random(turn))
            self.assertEqual(before - enemy.cur_hp, round(raw * 0.70))
        e.mechanic_code = "tam_dau"
        self.assertFalse(_apply_solo_poison(e, 40, 3, is_enemy=True, abyss_affixes=["bang_tam"]))

        # 2. thiet_giap: enemy +40% effective DEF
        d_norm = _effective_unit_def(e, is_enemy=True, abyss_affixes=[])
        d_tg = _effective_unit_def(e, is_enemy=True, abyss_affixes=["thiet_giap"])
        self.assertAlmostEqual(d_tg, d_norm * 1.40, places=2)

        # 3. huyet_kho: player healing reduced 25%
        p_hk = Combatant(name="P", level=50, max_hp=1000, cur_hp=200, atk=200, def_=100, spd=100, school_id="kiem_tu")
        healed = _heal_unit(p_hk, 200, is_player=True, abyss_affixes=["huyet_kho"])
        self.assertEqual(healed, 150)

        # 4. phan_chan: reflects 7% on basic attack ONLY, NOT on skills
        p_pc = Combatant(name="P", level=50, max_hp=5000, cur_hp=5000, atk=300, def_=100, spd=100, crit=0.0, school_id="vo_phu", weapon_id="quyen_sao")
        e_pc = Combatant(name="E", level=51, max_hp=50000, cur_hp=50000, atk=10, def_=100, spd=100, is_boss=True)
        st_pc = BattleState(mode="abyss", player=p_pc, enemy=e_pc, player_turn=1, abyss_floor=51, abyss_affixes=["phan_chan"])
        execute_player_action(st_pc, "basic", random.Random(2), auto_advance=False)
        self.assertLess(p_pc.cur_hp, 5000, "Phản Chấn phải phản sát thương đòn đánh thường")
        hp_after_basic = p_pc.cur_hp
        execute_player_action(st_pc, "weapon_skill", random.Random(3), auto_advance=False)
        self.assertEqual(p_pc.cur_hp, hp_after_basic, "Phản Chấn KHÔNG được phản kỹ năng")

        # 5. tat_phong: enemy +12 SPD
        self.assertEqual(
            _effective_spd(e, is_enemy=True, abyss_affixes=["tat_phong"]) - _effective_spd(e, is_enemy=True, abyss_affixes=[]),
            12.0,
        )

        # 6. cuong_bao & 8. hu_vo_giap applied on battle build and wave transitions
        stats = build_expected_player_stats(50, "binh_gia", "dai_dao", "ho_thuan")
        b_plain = build_abyss_battle(stats, 51, [], random.Random(10))
        b_aff = build_abyss_battle(stats, 51, ["cuong_bao", "hu_vo_giap"], random.Random(10))
        self.assertEqual(b_aff.enemy.atk, round(b_plain.enemy.atk * 1.10))
        self.assertAlmostEqual(b_aff.enemy.crit, b_plain.enemy.crit + 6.0, places=2)
        self.assertEqual(b_aff.enemy.shield, round(b_aff.enemy.max_hp * 0.10))

        # 7. loi_kiep: every third turn deals 4% Max HP
        p_lk = Combatant(name="P", level=50, max_hp=1000, cur_hp=1000, atk=100, def_=100, spd=100, school_id="binh_gia")
        e_lk = Combatant(name="E", level=51, max_hp=50000, cur_hp=50000, atk=10, def_=100, spd=100, is_boss=True)
        st_lk = BattleState(mode="abyss", player=p_lk, enemy=e_lk, player_turn=3, abyss_floor=51, abyss_affixes=["loi_kiep"])
        # Guard halves incoming 40 -> 20
        execute_player_action(st_lk, "guard", random.Random(4), auto_advance=False)
        self.assertEqual(p_lk.cur_hp, 980)

        # Multi-wave progression: kill wave 1 -> wave 2 spawns with hu_vo_giap shield, player HP/CD carried over + 10% heal
        mw = build_abyss_battle(stats, 51, ["hu_vo_giap"], random.Random(20))
        mw.player_turn = 1
        mw.player.ls = 0.0  # isolate 10% respite heal from weapon lifesteal
        mw.player.cur_hp = int(mw.player.max_hp * 0.50)
        mw.player.weapon_cd = 2
        mw.enemy.shield = 0
        mw.enemy.cur_hp = 1
        hp_before_transition = mw.player.cur_hp
        execute_player_action(mw, "basic", random.Random(21), auto_advance=False)
        self.assertEqual(mw.status, "active")
        self.assertEqual(mw.wave_index, 2)
        self.assertEqual(mw.total_waves, 2)
        self.assertEqual(mw.enemy.gauge, 0)
        self.assertEqual(mw.enemy.shield, round(mw.enemy.max_hp * 0.10))
        self.assertEqual(mw.player.weapon_cd, 2)
        self.assertEqual(mw.player.cur_hp, hp_before_transition + round(mw.player.max_hp * 0.10))

        # BattleState serialization round-trip + legacy backward-compatibility
        rt = BattleState.from_dict(mw.to_dict())
        self.assertEqual(rt.to_dict(), mw.to_dict())
        legacy_dict = mw.to_dict()
        for k in ("abyss_floor", "abyss_affixes", "wave_index", "total_waves", "wave_queue"):
            legacy_dict.pop(k, None)
        for k in ("engraving_codes", "engraving_vals", "refine_map"):
            legacy_dict["player"].pop(k, None)
        legacy_restored = BattleState.from_dict(legacy_dict)
        self.assertEqual(legacy_restored.wave_index, 1)
        self.assertEqual(legacy_restored.player.engraving_codes, [])

    def test_abyss_rebalance_reset_once(self):
        from unittest.mock import patch
        import sqlite3
        from contextlib import closing

        with patch("utils.pve_db.get_abyss_season_id", return_value="2026-12"):
            for gid in (self.gid, self.gid + 1):
                _setup_endgame_character(self.eco_db, self.pve_db, gid, self.uid, cleared_floors=[50])
                self.pve_db.start_or_resume_abyss_session(gid, self.uid, seed=5101)
            with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
                conn.execute("DELETE FROM pve_migrations WHERE name = 'abyss-rebalance-2026-12'")
                conn.execute("UPDATE pve_abyss_sessions SET stamina_cost = 11")
                conn.execute("UPDATE pve_characters SET stamina = 100, stamina_ts = unixepoch()")
                for season in ("2026-11", "2026-12"):
                    conn.execute(
                        "INSERT INTO pve_abyss_progress SELECT guild_id, user_id, ?, 62, '[60]', 12, 1 "
                        "FROM pve_characters", (season,)
                    )
            # A failed backup must leave the marker and all player data untouched.
            with patch.object(Path, "with_name", return_value=self.db_path.parent):
                with self.assertRaises(sqlite3.OperationalError):
                    PveDB(self.eco_db)
            self.assertIsNotNone(self.pve_db.get_active_abyss_session(self.gid, self.uid))
            db = PveDB(self.eco_db)
            backup, = self.db_path.parent.glob("*.abyss-rebalance-*.db")
            with closing(sqlite3.connect(backup)) as snapshot:
                self.assertEqual(snapshot.execute("SELECT count(*) FROM pve_abyss_progress").fetchone()[0], 4)
            for gid in (self.gid, self.gid + 1):
                ov = db.get_abyss_overview(gid, self.uid)
                self.assertTrue(ov["unlocked"])
                self.assertEqual((ov["next_floor"], ov["clears_count"], ov["claimed_milestones"]), (51, 0, []))
                self.assertIsNone(ov["active_session"])
                self.assertEqual(ov["stamina"], 111)
                self.assertFalse(db.get_abyss_leaderboard(gid))
                self.assertTrue(db.get_abyss_leaderboard(gid, season_id="2026-11"))
            with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
                conn.execute("INSERT INTO pve_abyss_progress VALUES (?, ?, '2026-12', 60, '[]', 10, 1)",
                             (self.gid, self.uid))
            db.claim_abyss_milestone(self.gid, self.uid, 60)
            restarted = PveDB(self.eco_db).get_abyss_overview(self.gid, self.uid)
            self.assertEqual(restarted["claimed_milestones"], [60])
            self.assertEqual(restarted["stamina"], 111)

    def test_db_abyss_session_win_flee_refund_milestone_and_leaderboard(self):
        """DB Tâm Ma Vực: cổng T50, resume idempotent, thắng/rút lui hoàn 50% Linh Lực, nhận mốc thưởng + danh hiệu, BXH."""
        # Locked before Floor 50
        _setup_endgame_character(self.eco_db, self.pve_db, self.gid, self.uid, cleared_floors=[45])
        ov_locked = self.pve_db.get_abyss_overview(self.gid, self.uid)
        self.assertFalse(ov_locked["unlocked"])
        with self.assertRaises(PveError):
            self.pve_db.start_or_resume_abyss_session(self.gid, self.uid, floor=51)

        # Unlock Floor 50
        _setup_endgame_character(self.eco_db, self.pve_db, self.gid, self.uid, cleared_floors=[50], linh_van_thach=0)
        ov = self.pve_db.get_abyss_overview(self.gid, self.uid)
        self.assertTrue(ov["unlocked"])
        self.assertEqual(ov["next_floor"], 51)

        # Start session deducts 15 stamina; calling again resumes without deducting stamina twice
        s1 = self.pve_db.start_or_resume_abyss_session(self.gid, self.uid, floor=51, seed=5101)
        self.assertFalse(s1["resumed"])
        st_mid = self.pve_db.get_character_state(self.gid, self.uid)
        self.assertEqual(st_mid["stamina"], 120 - 15)

        s1_resume = self.pve_db.start_or_resume_abyss_session(self.gid, self.uid, floor=51, seed=9999)
        self.assertTrue(s1_resume["resumed"])
        self.assertEqual(s1_resume["id"], s1["id"])
        self.assertEqual(self.pve_db.get_character_state(self.gid, self.uid)["stamina"], 120 - 15)

        self.pve_db.bind_abyss_session_message(s1["id"], 777, 8888)

        # Stale turn rejected
        with self.assertRaises(PveError):
            self.pve_db.step_abyss_session(self.gid, self.uid, s1["id"], s1["turn"] + 9, "basic")

        # Flee -> refunds 50% stamina (round(15 * 0.5) = 8)
        fled = self.pve_db.step_abyss_session(self.gid, self.uid, s1["id"], s1["turn"], "flee")
        self.assertEqual(fled["status"], "fled")
        self.assertFalse(fled["settlement"]["won"])
        self.assertEqual(fled["settlement"]["stamina_refunded"], 8)
        self.assertEqual(self.pve_db.get_character_state(self.gid, self.uid)["stamina"], 120 - 15 + 8)

        # Win Floor 51 (make player overwhelmingly strong for deterministic win)
        s2 = self.pve_db.start_or_resume_abyss_session(self.gid, self.uid, floor=51, seed=5102)
        import json as _json

        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            row = conn.execute("SELECT state_json FROM pve_abyss_sessions WHERE id = ?", (s2["id"],)).fetchone()
            st_dict = _json.loads(row["state_json"])
            st_dict["player"]["atk"] = 99_999
            st_dict["player"]["max_hp"] = 99_999
            st_dict["player"]["cur_hp"] = 99_999
            conn.execute("UPDATE pve_abyss_sessions SET state_json = ? WHERE id = ?", (_json.dumps(st_dict), s2["id"]))

        won_res = self.pve_db.step_abyss_session(self.gid, self.uid, s2["id"], s2["turn"], "auto")
        self.assertEqual(won_res["status"], "won")
        self.assertTrue(won_res["settlement"]["won"])
        self.assertEqual(won_res["settlement"]["new_highest_floor"], 51)
        self.assertGreater(won_res["settlement"]["linh_van_thach_gained"], 0)

        # Idempotent: cannot step finished session
        with self.assertRaises(PveError):
            self.pve_db.step_abyss_session(self.gid, self.uid, s2["id"], won_res["turn"], "basic")

        # Milestone unlock gate & claim (with Vietnamese title name stored!)
        with self.assertRaises(PveError):
            self.pve_db.claim_abyss_milestone(self.gid, self.uid, 60)

        season_id = get_abyss_season_id()
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            conn.execute(
                "UPDATE pve_abyss_progress SET highest_floor = 62 WHERE guild_id = ? AND user_id = ? AND season_id = ?",
                (str(self.gid), str(self.uid), season_id),
            )
        cl = self.pve_db.claim_abyss_milestone(self.gid, self.uid, 60)
        self.assertEqual(cl["milestone_floor"], 60)
        self.assertEqual(cl["title_unlocked"], "Tâm Ma Hành Giả")
        self.assertIn(60, cl["claimed_milestones"])
        # Duplicate claim rejected
        with self.assertRaises(PveError):
            self.pve_db.claim_abyss_milestone(self.gid, self.uid, 60)
        # Profile embed shows Vietnamese title name (not raw ID)
        prof_after = self.pve_db.get_character_state(self.gid, self.uid)
        self.assertEqual(prof_after["titles"]["tam_ma_hanh_gia"]["name"], "Tâm Ma Hành Giả")
        prof_emb = build_character_profile_embed(_make_fake_member(self.uid), prof_after, detailed=False)
        self.assertIn("Tâm Ma Hành Giả", prof_emb.description or "")

        # Leaderboard ordering (highest_floor DESC, updated_at ASC)
        uid2 = 400401
        _setup_endgame_character(self.eco_db, self.pve_db, self.gid, uid2, cleared_floors=[50])
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            conn.execute(
                """
                INSERT INTO pve_abyss_progress (guild_id, user_id, season_id, highest_floor, claimed_milestones_json, clears_count, updated_at)
                VALUES (?, ?, ?, 70, '[]', 20, 1700000100)
                """,
                (str(self.gid), str(uid2), season_id),
            )
        lb = self.pve_db.get_abyss_leaderboard(self.gid, limit=10, season_id=season_id)
        self.assertEqual(len(lb), 2)
        self.assertEqual(lb[0]["user_id"], str(uid2))
        self.assertEqual(lb[0]["highest_floor"], 70)
        self.assertEqual(lb[1]["user_id"], str(self.uid))


# =============================================================================
# IDEA 5: BÍ CẢNH TỔ ĐỘI CO-OP 2–4 NGƯỜI ("CẤM ĐỊA LIÊN ĐẤU")
# =============================================================================


class TestIdea5CoopDungeon(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "test_coop.db"
        self.eco_db = EconomyDB(self.db_path)
        self.pve_db = PveDB(self.eco_db)
        self.gid = 500500

    def tearDown(self):
        self._tmp.cleanup()

    def _cuu_u_runner(self):
        tank = build_expected_player_stats(50, "binh_gia", "dai_dao", "ho_thuan")
        mage = build_expected_player_stats(50, "phu_luc", "phu_but", "phap_an")
        return _CoopBattleRunner(
            "cuu_u_ma_vuc", [{"user_id": 1, "stats": tank}, {"user_id": 2, "stats": mage}], random.Random(1)
        )

    def test_coop_rechecks_jail_before_settlement(self):
        members = [{"user_id": 1}, {"user_id": 2}]
        for uid in (1, 2):
            _setup_endgame_character(self.eco_db, self.pve_db, self.gid, uid)
            self.assertTrue(self.pve_db.get_coop_member_snapshot(self.gid, uid)["eligible"])
        until, _, _ = self.pve_db.record_captcha_fail(self.gid, 2)
        with self.assertRaisesRegex(PveError, "Tẩu Hỏa Nhập Ma"):
            self.pve_db.run_and_settle_coop_dungeon(self.gid, "cuu_u_ma_vuc", 1, members, now_ts=until - 1)
        with self.eco_db._connect(write=False) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM pve_coop_runs").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM pve_coop_weekly").fetchone()[0], 0)
        result = self.pve_db.run_and_settle_coop_dungeon(self.gid, "cuu_u_ma_vuc", 1, members, now_ts=until, seed=1)
        self.assertGreater(result["run_id"], 0)

    def test_dot_credit_follows_source_even_after_death(self):
        run = self._cuu_u_runner()
        tank, mage = run.party
        _apply_burn_to_boss(mage, run.boss, 0.15, 2)
        burn = run.boss.dots[0].damage
        _apply_poison_to_unit(run.boss, 19, 2, source_user_id=tank.user_id)
        run._execute_boss_turn()
        self.assertEqual((tank.damage_dealt, mage.damage_dealt), (19, burn))
        mage.unit.cur_hp = 0
        run._execute_boss_turn()
        self.assertEqual((tank.damage_dealt, mage.damage_dealt), (38, 2 * burn))

    def test_dot_breaks_ma_thuan_and_stuns_immediately(self):
        run = self._cuu_u_runner()
        tank, mage = run.party
        run._apply_damage_to_boss(tank, round(run.boss.max_hp * 0.40))
        self.assertTrue(run.shield_active)
        run._apply_damage_to_boss(tank, run.boss.shield - 1)
        hp = run.boss.cur_hp
        _apply_burn_to_boss(mage, run.boss, 0.15, 2)
        burn = run.boss.dots[0].damage
        run._execute_boss_turn()
        self.assertFalse(run.shield_active)
        self.assertEqual((run.boss.shield, run.shield_timer), (0, 0))
        self.assertEqual(run.boss.cur_hp, hp - (burn - 1))
        self.assertGreater(run.boss.def_down_turns, 0)
        self.assertEqual(run.boss.def_down_val, 0.15)
        self.assertEqual(tank.damage_taken + mage.damage_taken, 0)
        self.assertIn("bỏ lỡ hành động", run.full_log[-1])

    def test_cam_lieu_blocks_last_turn_of_drain(self):
        run = self._cuu_u_runner()
        tank = run.party[0]
        run._apply_damage_to_boss(tank, round(run.boss.max_hp * 0.4))
        run._apply_damage_to_boss(tank, run.boss.shield + round(run.boss.max_hp * 0.35))
        run._execute_boss_turn()  # Bỏ lượt vì Ma Thuẫn vừa vỡ.
        self.assertEqual(run.current_phase, 3)
        tank.unit.engraving_codes = ["lv_cam_lieu"]
        tank.unit.engraving_vals = {"lv_cam_lieu": 45}
        run._apply_damage_to_boss(tank, 1, is_crit=True)
        self.assertEqual(run.boss.no_heal_turns, 1)
        hp = run.boss.cur_hp
        run._execute_boss_turn()
        self.assertEqual(run.boss.cur_hp, hp)
        self.assertEqual(run.boss.no_heal_turns, 0)
        run._execute_boss_turn()
        self.assertGreater(run.boss.cur_hp, hp)

    def test_eligibility_roles_party_scaling_and_6school_synergies(self):
        """Kiểm chứng điều kiện, phân vai, co giãn HP 2/3/4 người, và vai trò thực tế của 6 Lưu Phái."""
        self.assertFalse(is_member_coop_eligible(45, None, [45])[0])
        self.assertFalse(is_member_coop_eligible(35, "kiem_tu", [35])[0])
        self.assertTrue(is_member_coop_eligible(40, "kiem_tu", [10])[0])
        self.assertTrue(is_member_coop_eligible(30, "kiem_tu", [40])[0])

        self.assertEqual(classify_member_role("binh_gia")[0], "tank")
        self.assertEqual(classify_member_role("mac_gia")[0], "tank")
        self.assertEqual(classify_member_role("kiem_tu", "ho_thuan", False)[0], "tank")
        self.assertEqual(classify_member_role("nho_gia")[0], "support")
        self.assertEqual(classify_member_role("kiem_tu", "nhu_y", False)[0], "support")
        self.assertEqual(classify_member_role("kiem_tu", "duong_kiem_ho_lo", False)[0], "dps")

        # Party size validation & HP scaling (2 -> 0.75, 3 -> 1.00, 4 -> 1.25)
        st_tank = build_expected_player_stats(50, "binh_gia", "dai_dao", "ho_thuan")
        st_sup = build_expected_player_stats(50, "nho_gia", "gioi_xich", "nhu_y")
        st_dps1 = build_expected_player_stats(50, "kiem_tu", "truong_kiem", "duong_kiem_ho_lo")
        st_dps2 = build_expected_player_stats(50, "phu_luc", "phu_but", "phap_an")

        with self.assertRaises(ValueError):
            run_coop_dungeon_battle("cuu_u_ma_vuc", [{"user_id": "1", "name": "A", "stats": st_tank}], random.Random(1))
        with self.assertRaises(ValueError):
            run_coop_dungeon_battle(
                "cuu_u_ma_vuc",
                [{"user_id": "1", "name": "A", "stats": st_tank}, {"user_id": "1", "name": "A2", "stats": st_sup}],
                random.Random(1),
            )

        r2 = _CoopBattleRunner(
            "cuu_u_ma_vuc",
            [{"user_id": "1", "name": "T", "stats": st_tank}, {"user_id": "2", "name": "D", "stats": st_dps1}],
            random.Random(10),
        )
        r3 = _CoopBattleRunner(
            "cuu_u_ma_vuc",
            [
                {"user_id": "1", "name": "T", "stats": st_tank},
                {"user_id": "2", "name": "S", "stats": st_sup},
                {"user_id": "3", "name": "D", "stats": st_dps1},
            ],
            random.Random(10),
        )
        r4 = _CoopBattleRunner(
            "cuu_u_ma_vuc",
            [
                {"user_id": "1", "name": "T", "stats": st_tank},
                {"user_id": "2", "name": "S", "stats": st_sup},
                {"user_id": "3", "name": "D1", "stats": st_dps1},
                {"user_id": "4", "name": "D2", "stats": st_dps2},
            ],
            random.Random(10),
        )
        base_hp = get_coop_dungeon("cuu_u_ma_vuc")["boss"]["hp"]
        self.assertEqual(r2.boss.max_hp, round(base_hp * 0.75))
        self.assertEqual(r3.boss.max_hp, round(base_hp * 1.00))
        self.assertEqual(r4.boss.max_hp, round(base_hp * 1.25))

        # Direct verification of 6-school synergies:
        # a) Binh Gia Giáp Hoàn -> grants 50% party barrier to all allies
        runner = _CoopBattleRunner(
            "thien_dao_cam_dia",
            [
                {"user_id": "1", "name": "BinhTank", "stats": st_tank},
                {"user_id": "2", "name": "NhoSup", "stats": st_sup},
                {"user_id": "3", "name": "KiemDps", "stats": st_dps1},
                {"user_id": "4", "name": "PhuSup", "stats": st_dps2},
            ],
            random.Random(42),
        )
        # Binh Gia turn 1 activates Giáp Hoàn Hóa Khải -> shares 50% shield to allies
        runner._execute_member_turn(runner.party[0])
        self.assertGreater(runner.party[0].unit.shield, 0)
        self.assertGreater(runner.party[1].unit.shield, 0)
        self.assertGreater(runner.party[2].unit.shield, 0)

        # b) Nho Gia signature applies -25% DEF on boss, boosting KiemDps damage
        dmg_before_defdown, _ = runner._calc_member_hit(runner.party[2], 1.0, allow_crit=False)
        runner._execute_member_turn(runner.party[1])
        self.assertGreater(runner.boss.def_down_turns, 0)
        self.assertAlmostEqual(runner.boss.def_down_val, 0.25, places=2)
        dmg_after_defdown, _ = runner._calc_member_hit(runner.party[2], 1.0, allow_crit=False)
        self.assertGreater(dmg_after_defdown, dmg_before_defdown)

        # c) Như Ý unfreezes frozen teammate & grants cc_immune to party
        runner.party[2].unit.frozen = True
        runner.party[1].unit.offhand_cd = 0
        runner._execute_member_turn(runner.party[1])
        self.assertFalse(runner.party[2].unit.frozen, "Như Ý phải giải Đóng Băng cho đồng đội")
        self.assertGreater(runner.party[2].unit.cc_immune_turns, 0)

        # d) Aggro: Tank absorbs noticeably more hits than squishy DPS over repeated draws
        hits = {"1": 0, "3": 0}
        from pve.coop import _pick_weighted_target

        rng_aggro = random.Random(77)
        for _ in range(400):
            picked = _pick_weighted_target([runner.party[0], runner.party[2]], rng_aggro)
            hits[picked.user_id] += 1
        self.assertGreater(hits["1"], hits["3"] * 3)

    def test_all_3_coop_dungeons_and_phases(self):
        """Chạy thực tế cả 3 Bí Cảnh (Cửu U Ma Vực, Thái Cổ Kiếm Mộ, Thiên Đạo Cấm Địa) kiểm tra chuyển Phase."""
        def _boosted(school: str, wep: str, off: str | None):
            st = build_expected_player_stats(50, school, wep, off)
            st.hp = round(st.hp * 1.45)
            st.atk = round(st.atk * 1.45)
            st.def_ = round(st.def_ * 1.25)
            return st

        party = [
            {"user_id": "1", "name": "Tank", "stats": _boosted("binh_gia", "dai_dao", "ho_thuan")},
            {"user_id": "2", "name": "Support", "stats": _boosted("nho_gia", "gioi_xich", "nhu_y")},
            {"user_id": "3", "name": "DPS1", "stats": _boosted("kiem_tu", "truong_kiem", "duong_kiem_ho_lo")},
            {"user_id": "4", "name": "DPS2", "stats": _boosted("vo_phu", "quyen_sao", "phu_hap")},
        ]
        for idx, d in enumerate(list_coop_dungeons()):
            res = run_coop_dungeon_battle(d["id"], party, random.Random(900 + idx))
            self.assertTrue(res.won, f"Đội hình endgame mạnh phải thắng được {d['id']}")
            self.assertEqual(res.phases_reached, 3, f"{d['id']} phải đi qua đủ 3 Phase")
            self.assertEqual(len(res.member_stats), 4)
            self.assertIn(res.mvp_user_id, {"1", "2", "3", "4"})
            self.assertGreater(len(res.highlights), 0)
            self.assertGreater(len(res.full_log), 0)

    def test_db_coop_atomic_settlement_defeat_refund_and_ui_limits(self):
        """DB Bí Cảnh: vé tuần, chốt thưởng nguyên tử cả tổ đội, danh hiệu Độ Khó III, hoàn vé khi thua, kiểm tra UI limits."""
        uids = [601, 602, 603, 604]
        loadouts = [
            ("binh_gia", "khai_thien_dao", "tran_quoc_than_thuan", "ho_thuan"),
            ("nho_gia", "thanh_nhan_gioi_xich", None, "nhu_y"),
            ("kiem_tu", "hu_vo_song_kiem", None, "duong_kiem_ho_lo"),
            ("phu_luc", "tinh_ha_phu_but", None, "phu_hap"),
        ]
        for uid, (sch, wep_uid, off_uid, off_base) in zip(uids, loadouts):
            _setup_endgame_character(self.eco_db, self.pve_db, self.gid, uid, school_id=sch, cleared_floors=[50], linh_van_thach=0)
            with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
                conn.execute("UPDATE pve_items SET equipped = 0 WHERE guild_id = ? AND user_id = ?", (str(self.gid), str(uid)))
            wep = generate_item(50, "do", random.Random(uid), unique_id=wep_uid)
            wep["enhance"] = 15
            wep["refine_level"] = 4
            wep["quality"] = 0.98
            wep["engraving"] = {"id": "lv_cuong_cong", "val": 14}
            wep["equipped"] = True
            _insert_custom_item(self.pve_db, self.gid, uid, wep)

            if off_uid:
                off_it = generate_item(50, "do", random.Random(uid + 5), unique_id=off_uid)
                off_it["refine_level"] = 4
            else:
                off_it = generate_item(50, "cam", random.Random(uid + 5), slot="offhand", base_type=off_base)
            off_it["enhance"] = 15
            off_it["quality"] = 0.98
            off_it["engraving"] = {"id": "lv_ho_than", "val": 6}
            off_it["equipped"] = True
            _insert_custom_item(self.pve_db, self.gid, uid, off_it)

            for slot_idx, sl in enumerate(("helmet", "armor", "boots", "ring", "necklace")):
                if sl == "ring":
                    it = generate_item(50, "do", random.Random(uid + 10 + slot_idx), unique_id="thoi_khong_gioi_chi")
                    it["refine_level"] = 4
                    it["engraving"] = {"id": "lv_bao_liet", "val": 18}
                elif sl == "necklace":
                    it = generate_item(50, "do", random.Random(uid + 10 + slot_idx), unique_id="niet_ban_ngoc_boi")
                    it["refine_level"] = 4
                    it["engraving"] = {"id": "lv_toc_hanh", "val": 250}
                else:
                    it = generate_item(50, "cam", random.Random(uid + 10 + slot_idx), slot=sl)
                    if sl == "armor":
                        it["engraving"] = {"id": "lv_khai_thuan", "val": 15}
                it["enhance"] = 15
                it["quality"] = 0.98
                it["equipped"] = True
                _insert_custom_item(self.pve_db, self.gid, uid, it)

        # Ineligible member (Lv1, floor 1) blocks run atomically
        uid_low = 699
        self.pve_db.choose_initial_school(self.gid, uid_low, "kiem_tu")
        with self.assertRaises(PveError):
            self.pve_db.run_and_settle_coop_dungeon(
                self.gid,
                "cuu_u_ma_vuc",
                uids[0],
                [{"user_id": uids[0], "name": "A"}, {"user_id": uid_low, "name": "Low"}],
                seed=1,
            )

        # Defeat test -> 100% ticket refund (`tickets_consumed == False`)
        uid_weak1, uid_weak2 = 681, 682
        for wuid in (uid_weak1, uid_weak2):
            _setup_endgame_character(self.eco_db, self.pve_db, self.gid, wuid, school_id="kiem_tu", cleared_floors=[40], level_exp=5000, realm_idx=1)
        defeat_res = self.pve_db.run_and_settle_coop_dungeon(
            self.gid,
            "thien_dao_cam_dia",
            uid_weak1,
            [{"user_id": uid_weak1, "name": "W1"}, {"user_id": uid_weak2, "name": "W2"}],
            seed=77,
        )
        self.assertFalse(defeat_res["won"])
        self.assertFalse(defeat_res["tickets_consumed"])
        self.assertEqual(self.pve_db.get_coop_overview(self.gid, uid_weak1)["tickets_left"], 3)

        # Victory test on Difficulty III -> consumes 1 ticket per member, grants rewards, MVP bonus, title
        win_res = self.pve_db.run_and_settle_coop_dungeon(
            self.gid,
            "thien_dao_cam_dia",
            uids[0],
            [
                {"user_id": uids[0], "name": "Tank601"},
                {"user_id": uids[1], "name": "Sup602"},
                {"user_id": uids[2], "name": "Dps603"},
                {"user_id": uids[3], "name": "Phu604"},
            ],
            seed=2026,
        )
        self.assertTrue(win_res["won"])
        self.assertTrue(win_res["tickets_consumed"])
        self.assertEqual(len(win_res["member_rewards"]), 4)
        mvp_count = 0
        for mr in win_res["member_rewards"]:
            self.assertEqual(mr["tickets_left"], 2)
            self.assertEqual(mr["title_unlocked"], "Cấm Địa Chiến Tử")
            if mr["is_mvp"]:
                mvp_count += 1
                self.assertEqual(mr["linh_van_thach"], 7)  # 6 base + 1 MVP
            else:
                self.assertEqual(mr["linh_van_thach"], 6)
            st_m = self.pve_db.get_character_state(self.gid, mr["user_id"])
            self.assertEqual(st_m["linh_van_thach"], mr["linh_van_thach"])
            self.assertEqual(st_m["titles"]["cam_dia_chien_tu"]["name"], "Cấm Địa Chiến Tử")
        self.assertEqual(mvp_count, 1)

        # Verify CoopLobbyView & CoopResultView embeds and component limits
        from cogs.PvE.coop import (
            CoopLobbyView,
            CoopResultView,
            PveCoop,
            build_coop_detail_log_embed,
            build_coop_phases_embed,
            build_coop_result_embed,
            build_dungeon_mechanics_embed,
        )

        async def _check_coop_ui():
            bot = MagicMock()
            cog = PveCoop(bot)
            cog.pve_db = self.pve_db
            host = _make_fake_member(uids[0], "Tank601")
            snap = self.pve_db.get_coop_member_snapshot(self.gid, uids[0])
            lobby = CoopLobbyView(cog, self.gid, host, snap, week=win_res["week"])
            _assert_view_fits_discord_limits(self, lobby, "CoopLobbyView")
            for d in list_coop_dungeons():
                lobby.dungeon_id = d["id"]
                _assert_embed_fits_discord_limits(self, lobby.build_embed(), f"CoopLobby:{d['id']}")
                _assert_embed_fits_discord_limits(self, build_dungeon_mechanics_embed(d["id"], requester=host), f"CoopMech:{d['id']}")

            res_view = CoopResultView(win_res, set(uids), requester=host)
            _assert_view_fits_discord_limits(self, res_view, "CoopResultView")
            _assert_embed_fits_discord_limits(self, build_coop_result_embed(win_res, requester=host), "CoopResultWin")
            _assert_embed_fits_discord_limits(self, build_coop_result_embed(defeat_res, requester=host), "CoopResultDefeat")
            _assert_embed_fits_discord_limits(self, build_coop_phases_embed(win_res, requester=host), "CoopPhases")
            log_emb, _ = build_coop_detail_log_embed(win_res, page=0, requester=host)
            _assert_embed_fits_discord_limits(self, log_emb, "CoopLogPage0")

        asyncio.run(_check_coop_ui())


# =============================================================================
# UNIFIED FORGE UI, ABYSS UI, TÚI PVE, GUIDE & DISCORD LIMITS
# =============================================================================


class TestUnifiedForgeAndEndgameUI(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "test_endgame_ui.db"
        self.eco_db = EconomyDB(self.db_path)
        self.pve_db = PveDB(self.eco_db)
        self.gid = 700700
        self.uid = 800800
        with config._CONFIG_LOCK:
            self._orig_cfg = deepcopy(config.RUNTIME_SETTINGS)

    def tearDown(self):
        with config._CONFIG_LOCK:
            config.RUNTIME_SETTINGS = self._orig_cfg
            config._sync_globals()
        self._tmp.cleanup()

    def test_discord_subcommand_descriptions(self):
        from cogs.PvE.misc import PveMisc
        from cogs.PvE.phapbao import PvePhapBao

        for command in (PvePhapBao.phapbao, PveMisc.pve):
            payload = command.body.to_dict()
            for option in payload["options"]:
                with self.subTest(command=payload["name"], option=option["name"]):
                    self.assertTrue(1 <= len(option["description"]) <= 100)

    def test_abyss_button_keeps_rendered_turn_when_clicked_twice(self):
        from cogs.PvE.abyss import AbyssBattleView

        _setup_endgame_character(self.eco_db, self.pve_db, self.gid, self.uid)
        session = self.pve_db.start_or_resume_abyss_session(self.gid, self.uid, seed=11, now_ts=1_700_000_000)
        turn = session["turn"]

        async def check():
            cog = MagicMock(pve_db=self.pve_db)
            view = AbyssBattleView(cog, self.gid, _make_fake_member(self.uid), session)
            guard = next(c for c in view.children if c.custom_id.endswith(":guard"))
            clicks = [_make_strict_interaction(self.gid, self.uid) for _ in range(2)]
            await asyncio.gather(*(guard.callback(click) for click in clicks))
            self.assertEqual(sum(len(c._edited_payloads) for c in clicks), 1)
            self.assertEqual(sum(len(c._sent_payloads) for c in clicks), 1)
            self.assertEqual(view.sess["turn"], turn + 1)

        asyncio.run(check())
        self.assertEqual(self.pve_db.get_active_abyss_session(self.gid, self.uid)["turn"], turn + 1)

    def test_refine_double_click_and_stale_forge_view_charge_only_once(self):
        from cogs.PvE.forge_ui import UnifiedForgeView, _forge_cost_mult

        state = _setup_endgame_character(self.eco_db, self.pve_db, self.gid, self.uid)
        item, _ = craft_mythic_item("khai_thien_dao", 50, random.Random(2))
        _insert_custom_item(self.pve_db, self.gid, self.uid, item)
        costs = refine_mythic_cost(item, cost_mult=_forge_cost_mult())

        async def check():
            def make_view():
                return UnifiedForgeView(
                    MagicMock(), self.gid, _make_fake_member(self.uid), state, [item],
                    initial_mode="tinh_luyen", pve_db=self.pve_db,
                )

            def refine_button(view):
                return next(c for c in view.children if isinstance(c, disnake.ui.Button) and c.label.startswith("Tinh Luyện +1"))

            view, stale = make_view(), make_view()
            btn = refine_button(view)
            clicks = [_make_strict_interaction(self.gid, self.uid) for _ in range(4)]
            with patch("cogs.PvE.forge_ui.ensure_pve_access", new=AsyncMock(return_value=True)):
                await asyncio.gather(btn.callback(clicks[0]), btn.callback(clicks[1]))
                await btn.callback(clicks[2])
                await refine_button(stale).callback(clicks[3])
            self.assertEqual(sum(len(c._edited_payloads) for c in clicks), 1)
            self.assertEqual(sum(len(c._sent_payloads) for c in clicks), 3)

        asyncio.run(check())
        self.assertEqual(self.pve_db.get_item(self.gid, self.uid, item["id"])["refine_level"], 1)
        after = self.pve_db.get_character_state(self.gid, self.uid)
        self.assertEqual(state["wallet_balance"] - after["wallet_balance"], costs["sc"])
        for key in ("manh_thien_dao", "linh_tran"):
            self.assertEqual(state[key] - after[key], costs[key])

    def test_all_forge_sources_reachable_across_pages(self):
        from cogs.PvE.forge_ui import UnifiedForgeView

        state = _setup_endgame_character(self.eco_db, self.pve_db, self.gid, self.uid)
        rng = random.Random(42)
        items = [craft_mythic_item("khai_thien_dao", 50, rng, item_id=f"src_{i:03d}")[0] for i in range(52)]
        for it in items[1:]:
            it["enhance"] = 8

        async def check(mode):
            view = UnifiedForgeView(
                MagicMock(), self.gid, _make_fake_member(self.uid), state, items,
                initial_item_id=items[0]["id"], initial_mode=mode, pve_db=self.pve_db,
            )
            seen = set()

            async def choose(select, value):
                click = _make_strict_interaction(self.gid, self.uid)
                click.values = [value]
                await select.callback(click)

            for page in range(3):
                _assert_view_fits_discord_limits(self, view)
                select = next(c for c in view.children if c.row == 2)
                values = [opt.value for opt in select.options]
                if mode == "tinh_luyen":
                    self.assertIn("__shards__", values)
                seen.update(v for v in values if v.startswith("src_"))
                if page < 2:
                    self.assertIn("__page_next__", values)
                    await choose(select, "__page_next__")
            self.assertEqual(seen, {it["id"] for it in items[1:]})
            self.assertNotIn("__page_next__", values)
            chosen = next(v for v in values if v.startswith("src_"))
            await choose(select, chosen)
            select = next(c for c in view.children if c.row == 2)
            self.assertEqual([o.value for o in select.options if o.default], [chosen])
            await choose(select, "__page_prev__")
            self.assertEqual(view.source_page, 1)
            self.assertEqual(view.selected_item_id, items[0]["id"])
            self.assertEqual(view.refine_source if mode == "tinh_luyen" else view.selected_transfer_src_id, chosen)

        for mode in ("tinh_luyen", "ke_thua_hoan_hinh"):
            with self.subTest(mode=mode):
                asyncio.run(check(mode))

    def test_unified_forge_view_all_6_modes_pagination_and_callbacks(self):
        """Khởi tạo UnifiedForgeView đủ 6 chế độ + Luyện Chế Đỏ + phân trang >25 món + thực thi thao tác thật."""
        from cogs.PvE.forge_ui import FORGE_MODE_IDS, UnifiedForgeView

        _setup_endgame_character(
            self.eco_db,
            self.pve_db,
            self.gid,
            self.uid,
            school_id="kiem_tu",
            cleared_floors=[50],
            balance=900_000,
            huyen_thiet=500,
            linh_tran=10_000,
            linh_van_thach=200,
            manh_thien_dao=60,
        )
        rng = random.Random(701)

        # Populate >25 items including Set Tim iLv30, Cam +12 weapon, Mythic + duplicate, transfer src +8
        set_it = generate_item(30, "tim", rng, slot="armor", set_id="doc_giao", item_id="set_ui_0001")
        cam_w = generate_item(50, "cam", rng, slot="weapon", base_type="truong_kiem", item_id="cam_w_0002")
        cam_w["enhance"] = 12
        cam_w["equipped"] = True
        src_w = generate_item(45, "tim", rng, slot="weapon", base_type="dai_dao", item_id="src_w_0003")
        src_w["enhance"] = 8
        dst_w = generate_item(50, "cam", rng, slot="weapon", base_type="truong_kiem", item_id="dst_w_0004")
        m_main, _ = craft_mythic_item("khai_thien_dao", 50, rng, item_id="myth_m_0005")
        m_dup, _ = craft_mythic_item("khai_thien_dao", 50, rng, item_id="myth_d_0006")
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            conn.execute("UPDATE pve_items SET equipped = 0 WHERE guild_id = ? AND user_id = ?", (str(self.gid), str(self.uid)))
        for it in (set_it, cam_w, src_w, dst_w, m_main, m_dup):
            _insert_custom_item(self.pve_db, self.gid, self.uid, it)
        for i in range(25):
            extra = generate_item(40, "lam", rng, slot="boots", item_id=f"extra_it_{i:02d}")
            _insert_custom_item(self.pve_db, self.gid, self.uid, extra)

        char_state = self.pve_db.get_character_state(self.gid, self.uid)
        all_items = self.pve_db.list_items(self.gid, self.uid)
        self.assertGreater(len(all_items), 25)

        async def _run_ui():
            bot = MagicMock()
            bot.get_guild.return_value = None
            bot.get_channel.return_value = None
            author = _make_fake_member(self.uid, "ForgeUser")
            view = UnifiedForgeView(
                bot,
                self.gid,
                author,
                char_state,
                all_items,
                initial_item_id=cam_w["id"],
                pve_db=self.pve_db,
            )

            # 1. Check all 6 modes + luyen_che_do + both ke_thua_hoan_hinh submodes fit Discord limits
            mode_item_pairs = [
                ("cuong_hoa", cam_w["id"], "ke_thua"),
                ("tay_luyen", cam_w["id"], "ke_thua"),
                ("te_luyen", set_it["id"], "ke_thua"),
                ("khac_linh", cam_w["id"], "ke_thua"),
                ("tinh_luyen", m_main["id"], "ke_thua"),
                ("ke_thua_hoan_hinh", dst_w["id"], "ke_thua"),
                ("ke_thua_hoan_hinh", dst_w["id"], "hoan_hinh"),
                ("luyen_che_do", m_main["id"], "ke_thua"),
            ]
            self.assertEqual(len(FORGE_MODE_IDS), 6)
            for mode, iid, sub in mode_item_pairs:
                view.mode = mode
                view.kh_submode = sub
                view.selected_item_id = iid
                view._sync_page_to_selected()
                view._rebuild_components()
                emb = view.build_embed()
                _assert_view_fits_discord_limits(self, view, f"UnifiedForge:{mode}:{sub}")
                _assert_embed_fits_discord_limits(self, emb, f"UnifiedForgeEmbed:{mode}:{sub}")

            # 2. Verify empty inventory renders cleanly within Discord limits
            empty_view = UnifiedForgeView(bot, self.gid, author, char_state, [], pve_db=self.pve_db)
            _assert_view_fits_discord_limits(self, empty_view, "UnifiedForgeEmpty")
            _assert_embed_fits_discord_limits(self, empty_view.build_embed(), "UnifiedForgeEmptyEmbed")

            # 3. Execute live UI callbacks against real DB (ascend_ilv, ascend_set, engrave, refine_mythic)
            inter1 = _make_strict_interaction(self.gid, self.uid, "ForgeUser")
            view.mode = "te_luyen"
            view.selected_item_id = set_it["id"]
            view._rebuild_components()
            await view._on_execute_ascend_ilv(inter1)
            self.assertEqual(self.pve_db.get_item(self.gid, self.uid, set_it["id"])["ilv"], 50)
            self.assertIn("Tế Luyện Thăng Cấp Thành Công", view.status_banner or "")

            inter2 = _make_strict_interaction(self.gid, self.uid, "ForgeUser")
            await view._on_execute_ascend_set(inter2)
            up_set = self.pve_db.get_item(self.gid, self.uid, set_it["id"])
            self.assertEqual(up_set["rarity"], "cam")
            self.assertEqual(len(up_set["affixes"]), 4)

            inter3 = _make_strict_interaction(self.gid, self.uid, "ForgeUser")
            view.mode = "khac_linh"
            view.selected_item_id = cam_w["id"]
            view._rebuild_components()
            await view._on_execute_engrave_new(inter3)
            self.assertIsNotNone(self.pve_db.get_item(self.gid, self.uid, cam_w["id"])["engraving"])

            inter4 = _make_strict_interaction(self.gid, self.uid, "ForgeUser")
            view.mode = "tinh_luyen"
            view.selected_item_id = m_main["id"]
            view.refine_source = m_dup["id"]
            view._rebuild_components()
            await view._on_execute_refine(inter4)
            self.assertEqual(self.pve_db.get_item(self.gid, self.uid, m_main["id"])["refine_level"], 1)
            with self.assertRaises(PveError):
                self.pve_db.get_item(self.gid, self.uid, m_dup["id"])

            # Mode 2: Mài Giũa & Tẩy Luyện
            inter5 = _make_strict_interaction(self.gid, self.uid, "ForgeUser")
            view.mode = "tay_luyen"
            view.selected_item_id = cam_w["id"]
            view.selected_affix_idx = 0
            view._rebuild_components()
            await view._on_execute_mai_giua(inter5)
            self.assertIn("Mài Giũa Thành Công", view.status_banner or "")

            inter6 = _make_strict_interaction(self.gid, self.uid, "ForgeUser")
            await view._on_execute_tay_luyen(inter6)
            self.assertIn("Tẩy Luyện Thành Công", view.status_banner or "")
            self.assertEqual(self.pve_db.get_item(self.gid, self.uid, cam_w["id"])["reroll_count"], 1)

            # Mode 6: Kế Thừa & Hoán Hình
            inter7 = _make_strict_interaction(self.gid, self.uid, "ForgeUser")
            view.mode = "ke_thua_hoan_hinh"
            view.kh_submode = "ke_thua"
            view.selected_item_id = dst_w["id"]
            view.selected_transfer_src_id = src_w["id"]
            view._rebuild_components()
            await view._on_execute_transfer(inter7)
            self.assertEqual(self.pve_db.get_item(self.gid, self.uid, dst_w["id"])["enhance"], 8)

            inter8 = _make_strict_interaction(self.gid, self.uid, "ForgeUser")
            view.kh_submode = "hoan_hinh"
            view.selected_item_id = dst_w["id"]
            view.selected_hoanhinh_type = "truong_thuong"
            view._rebuild_components()
            await view._on_execute_hoanhinh(inter8)
            self.assertEqual(self.pve_db.get_item(self.gid, self.uid, dst_w["id"])["base_type"], "truong_thuong")

            # Luyện Chế Đỏ (15 Mảnh) + Khóa/Mở Khóa
            inter9 = _make_strict_interaction(self.gid, self.uid, "ForgeUser")
            view.mode = "luyen_che_do"
            view.selected_mythic_craft_id = "niet_ban_ngoc_boi"
            view._rebuild_components()
            await view._on_execute_mythic_craft(inter9)
            self.assertIn("Luyện Chế Thiên Đạo Thành Công", view.status_banner or "")

            inter10 = _make_strict_interaction(self.gid, self.uid, "ForgeUser")
            await view._on_toggle_lock(inter10)
            self.assertIn("Đã Khóa Bảo Vệ", view.status_banner or "")

        asyncio.run(_run_ui())

    def test_abyss_hub_and_battle_views_discord_limits(self):
        """Kiểm tra AbyssHubView (khóa/mở/>30 tầng/milestones/leaderboard) & AbyssBattleView (kể cả Phù Lục Sư)."""
        from cogs.PvE.abyss import AbyssBattleView, AbyssHubView, PveAbyss, build_abyss_battle_embed

        # Locked state
        _setup_endgame_character(self.eco_db, self.pve_db, self.gid, self.uid, school_id="phu_luc", cleared_floors=[45])
        ov_locked = self.pve_db.get_abyss_overview(self.gid, self.uid)

        # Unlocked with highest_floor = 85 (> 25 unlocked floors to verify 25-option cap!)
        _setup_endgame_character(self.eco_db, self.pve_db, self.gid, self.uid, school_id="phu_luc", cleared_floors=[50])
        season_id = get_abyss_season_id()
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            conn.execute(
                """
                INSERT INTO pve_abyss_progress (guild_id, user_id, season_id, highest_floor, claimed_milestones_json, clears_count, updated_at)
                VALUES (?, ?, ?, 85, '[55]', 40, 1700000000)
                """,
                (str(self.gid), str(self.uid), season_id),
            )
        ov_deep = self.pve_db.get_abyss_overview(self.gid, self.uid)
        sess = self.pve_db.start_or_resume_abyss_session(self.gid, self.uid, floor=55, seed=888)

        async def _run_abyss_ui():
            bot = MagicMock()
            cog = PveAbyss(bot)
            cog.pve_db = self.pve_db
            author = _make_fake_member(self.uid, "AbyssRunner")

            # Locked hub
            v_locked = AbyssHubView(cog, self.gid, author, ov_locked, mode="hub")
            _assert_view_fits_discord_limits(self, v_locked, "AbyssHubLocked")
            _assert_embed_fits_discord_limits(self, v_locked.build_embed("TestGuild"), "AbyssHubLockedEmbed")

            # Unlocked deep hub across hub / milestones / leaderboard tabs
            for tab in ("hub", "milestones", "leaderboard"):
                v_hub = AbyssHubView(cog, self.gid, author, ov_deep, mode=tab)
                if tab == "leaderboard":
                    lb = self.pve_db.get_abyss_leaderboard(self.gid, limit=10, season_id=season_id)
                    v_hub.leaderboard_entries = [(e, f"Player{i}") for i, e in enumerate(lb, start=1)]
                _assert_view_fits_discord_limits(self, v_hub, f"AbyssHub:{tab}")
                _assert_embed_fits_discord_limits(self, v_hub.build_embed("TestGuild"), f"AbyssHubEmbed:{tab}")

            # Battle view (Phù Lục Sư has extra Row 1 talisman StringSelect!)
            b_view = AbyssBattleView(cog, self.gid, author, sess)
            _assert_view_fits_discord_limits(self, b_view, "AbyssBattlePhuLuc")
            _assert_embed_fits_discord_limits(self, build_abyss_battle_embed("AbyssRunner", sess), "AbyssBattleEmbed")

            # Invoke /pve vuc (hub mode) with strict interaction
            inter = _make_strict_interaction(self.gid, self.uid, "AbyssRunner")
            await cog._run_vuc(inter, tang=None)
            inter.response.send_message.assert_awaited_once()
            _assert_embed_fits_discord_limits(self, inter._sent_payloads[0]["embed"], "AbyssCmdHubEmbed")
            _assert_view_fits_discord_limits(self, inter._sent_payloads[0]["view"], "AbyssCmdHubView")

        asyncio.run(_run_abyss_ui())

    def test_wiring_commands_character_phapbao_tui_and_guide(self):
        """Kiểm tra tích hợp CharacterProfileView, PhapBaoInventoryView, /phapbao loren, Túi PvE, /pve vuc|bicanh & Cẩm Nang 7 tab."""
        from cogs.PvE.character import CharacterProfileView
        from cogs.PvE.misc import ADMIN_RESOURCE_CHOICES, PveMisc
        from cogs.PvE.phapbao import PhapBaoInventoryView, PvePhapBao
        from utils.pve_chest_ui import build_pve_inventory_embed
        from utils.pve_guide import GUIDE_TABS, build_pve_guide_embed

        self.assertEqual(ADMIN_RESOURCE_CHOICES.get("Linh Văn Thạch"), "linh_van_thach")
        self.assertEqual(len(GUIDE_TABS), 7)

        tab5 = build_pve_guide_embed("lo_ren")
        tab6 = build_pve_guide_embed("chien_dau")
        _assert_embed_fits_discord_limits(self, tab5, "GuideTab5")
        _assert_embed_fits_discord_limits(self, tab6, "GuideTab6")
        tab5_text = (tab5.description or "") + " ".join(f.value for f in tab5.fields)
        tab6_text = (tab6.description or "") + " ".join(f.value for f in tab6.fields)
        self.assertIn("Tế Luyện", tab5_text)
        self.assertIn("Khắc Linh Văn", tab5_text)
        self.assertIn("Tinh Luyện Đồ Đỏ", tab5_text)
        self.assertIn("Tâm Ma Vực", tab6_text)
        self.assertIn("Bí Cảnh Tổ Đội", tab6_text)

        _setup_endgame_character(self.eco_db, self.pve_db, self.gid, self.uid, linh_van_thach=42)
        char_state = self.pve_db.get_character_state(self.gid, self.uid)
        all_items = self.pve_db.list_items(self.gid, self.uid)
        inv_state = self.pve_db.get_pve_inventory(self.gid, self.uid)
        member = _make_fake_member(self.uid, "WireUser")

        # Túi PvE shows Linh Văn Thạch
        tui_emb = build_pve_inventory_embed(member, inv_state)
        _assert_embed_fits_discord_limits(self, tui_emb, "PveTuiEmbed")
        self.assertIn("Linh Văn Thạch", " ".join(f.value for f in tui_emb.fields))

        async def _check_views_and_cmds():
            bot = MagicMock()
            bot.get_cog.return_value = None

            # CharacterProfileView has Lò Rèn button and fits <= 5 buttons per row
            prof_view = CharacterProfileView(self.gid, member, self.uid, char_state)
            _assert_view_fits_discord_limits(self, prof_view, "CharacterProfileView")
            self.assertTrue(any(getattr(c, "label", "") == "Lò Rèn" for c in prof_view.children))

            # PhapBaoInventoryView in chitiet & trangbi modes fits limits & has Lò Rèn button
            for mode in ("chitiet", "trangbi"):
                inv_view = PhapBaoInventoryView(
                    bot,
                    self.gid,
                    member,
                    char_state,
                    all_items,
                    mode=mode,
                    selected_item_id=all_items[0]["id"],
                    pve_db=self.pve_db,
                )
                _assert_view_fits_discord_limits(self, inv_view, f"PhapBaoInv:{mode}")
                _assert_embed_fits_discord_limits(self, inv_view.build_embed(), f"PhapBaoInvEmbed:{mode}")
                self.assertTrue(any(getattr(c, "label", "") == "Lò Rèn" for c in inv_view.children))

            # /phapbao loren command opens UnifiedForgeView cleanly (both no-id & prefix-id)
            pb_cog = PvePhapBao(bot)
            pb_cog.pve_db = self.pve_db
            inter_lr = _make_strict_interaction(self.gid, self.uid, "WireUser")
            await pb_cog.loren.callback(pb_cog, inter_lr, id=None)
            inter_lr.response.send_message.assert_awaited_once()
            _assert_embed_fits_discord_limits(self, inter_lr._sent_payloads[0]["embed"], "CmdLorenEmbed")
            _assert_view_fits_discord_limits(self, inter_lr._sent_payloads[0]["view"], "CmdLorenView")

            inter_lr2 = _make_strict_interaction(self.gid, self.uid, "WireUser")
            await pb_cog.loren.callback(pb_cog, inter_lr2, id=all_items[0]["id"][:6])
            self.assertEqual(inter_lr2._sent_payloads[0]["view"].selected_item_id, all_items[0]["id"])

            # /pve vuc and /pve bicanh subcommands exist on PveMisc and delegate properly
            misc_cog = PveMisc(bot)
            self.assertTrue(hasattr(misc_cog, "pve_vuc"))
            self.assertTrue(hasattr(misc_cog, "pve_bicanh"))

        asyncio.run(_check_views_and_cmds())


if __name__ == "__main__":
    unittest.main()
