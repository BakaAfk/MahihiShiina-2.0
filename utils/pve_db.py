"""Repository SQLite nguyên tử (ACID) cho hệ thống PvE Trấn Yêu Tháp.

Chia sẻ trực tiếp cùng file `data/economy.db`, cùng `self.eco_db._lock` (non-reentrant Lock)
và cùng transaction `BEGIN IMMEDIATE` với `EconomyDB` để mọi thao tác trừ/cộng Shiina Coin,
ghi bảng `transactions`, cộng Tu Vi (`user_cultivation.exp`), sinh Pháp Bảo và trừ Sinh Lực
Hung Thú luôn nhất quán tuyệt đối, không bao giờ xảy ra deadlock hay lệch máu khi nhiều người đánh cùng lúc.
"""

from __future__ import annotations

import json
import random
import sqlite3
import threading
import time
import uuid
from contextlib import closing
from dataclasses import replace
from datetime import datetime
from typing import Any

import config
from pve import spirit
from pve.abyss import (
    get_abyss_iso_week,
    get_abyss_milestones,
    get_abyss_season_id,
    get_abyss_stamina_cost,
    get_weekly_abyss_affixes,
    is_abyss_unlocked,
    roll_abyss_rewards,
)
from pve.captcha import compute_jail_penalty
from pve.combat import (
    BattleState,
    advance_until_player_turn,
    build_boss_battle,
    build_monster_battle,
    build_raid_battle,
    choose_ai_action,
    execute_player_action,
    run_auto_battle,
)
from pve.combat.builders import build_abyss_battle
from pve.constants import (
    DEFAULT_CHARACTER_SETTINGS,
    RARITY_IDS,
    RARITY_INDEX,
    SCHOOL_IDS,
    SET_SLOT_IDS,
    SLOT_IDS,
)
from pve.coop import (
    get_coop_config,
    get_coop_dungeon,
    is_member_coop_eligible,
    list_coop_dungeons,
    roll_coop_member_rewards,
    run_coop_dungeon_battle,
)
from pve.data import get_game_data
from pve.forge import (
    attempt_enhance,
    craft_mythic_item,
    dismantle_yield,
    execute_ascend_ilv,
    execute_ascend_set_rarity,
    execute_engrave,
    execute_hoanhinh,
    execute_refine_mythic,
    execute_reroll,
    execute_transfer,
    get_endgame_forge_config,
    inventory_expansion_cost,
)
from pve.items import generate_item, is_two_handed_weapon
from pve.loot import LootOutcome, open_raid_chest, roll_boss_loot, roll_hunt_loot
from pve.progression import compute_level_progress, compute_stamina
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
    get_raid_phase_info,
    pick_raid_boss_for_weekday,
    raid_extra_ticket_price,
)
from pve.stats import (
    AUTO_EQUIP_PRIORITIES,
    CharacterStats,
    aggregate_character_stats,
    select_best_equipment,
)
from pve.world import (
    can_access_floor,
    compute_tower_progress_after_boss,
    compute_tower_progress_after_hunt,
    is_boss_floor,
)
from utils.destiny_data import get_realm_info
from utils.economy_db import (
    DEFAULT_SHOP_CATALOG,
    VN_TZ,
    EconomyDB,
    EconomyError,
    InsufficientFundsError,
    get_economy_db,
)


class PveError(EconomyError):
    """Lỗi nghiệp vụ của hệ thống PvE Trấn Yêu Tháp."""


def _vn_now(now_ts: int | None = None) -> datetime:
    ts = int(now_ts if now_ts is not None else time.time())
    return datetime.fromtimestamp(ts, tz=VN_TZ)


def _vn_date_str(now_ts: int | None = None) -> str:
    return _vn_now(now_ts).strftime("%Y-%m-%d")


def _vn_iso_week_str(now_ts: int | None = None) -> str:
    iso = _vn_now(now_ts).isocalendar()
    return f"{iso[0]}-W{iso[1]:02d}"


def _pve_cfg() -> dict[str, Any]:
    return config.get_setting("PVE_CONFIG", {}) or {}


def _cfg_int(key: str, default: int) -> int:
    val = _pve_cfg().get(key)
    return default if val is None else int(val)


def _cfg_float(key: str, default: float) -> float:
    val = _pve_cfg().get(key)
    return default if val is None else float(val)


class PveDB:
    def __init__(self, economy_db: EconomyDB | None = None):
        self.eco_db = economy_db or get_economy_db()
        self._init_schema()
        self._reset_abyss_once()

    def _reset_abyss_once(self) -> None:
        """Reset the rebalance season only, even if a server upgrades late."""
        season = "2026-12"
        migration = "abyss-rebalance-2026-12"
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS pve_migrations (name TEXT PRIMARY KEY, applied_at INTEGER NOT NULL)"
            )
            now = int(time.time())
            if (
                not conn.execute(
                    "INSERT OR IGNORE INTO pve_migrations VALUES (?, ?)",
                    (migration, now),
                ).rowcount
                or get_abyss_season_id(now) != season
            ):
                return
            sessions = conn.execute(
                "SELECT guild_id, user_id, stamina_cost FROM pve_abyss_sessions WHERE status = 'active'"
            ).fetchall()
            if (
                not sessions
                and not conn.execute(
                    "SELECT 1 FROM pve_abyss_progress WHERE season_id = ? LIMIT 1",
                    (season,),
                ).fetchone()
            ):
                return

            # Read the committed snapshot while BEGIN IMMEDIATE excludes other writers.
            path = self.eco_db.db_path
            backup = path.with_name(f"{path.stem}.{migration}.{uuid.uuid4().hex}.db")
            with (
                closing(sqlite3.connect(path)) as source,
                closing(sqlite3.connect(backup)) as dest,
            ):
                source.backup(dest)

            for session in sessions:
                gid, uid = session["guild_id"], session["user_id"]
                char = self._ensure_character_locked(conn, gid, uid, now)
                stamina, ts, _ = self._sync_stamina_locked(conn, gid, uid, char, now)
                conn.execute(
                    "UPDATE pve_characters SET stamina = ?, stamina_ts = ?, updated_at = ? "
                    "WHERE guild_id = ? AND user_id = ?",
                    (stamina + session["stamina_cost"], ts, now, gid, uid),
                )
            # Resume looks up active sessions across seasons.
            conn.execute(
                "UPDATE pve_abyss_sessions SET status = 'cancelled', updated_at = ? WHERE status = 'active'",
                (now,),
            )
            conn.execute(
                "DELETE FROM pve_abyss_progress WHERE season_id = ?", (season,)
            )

    def _init_schema(self) -> None:
        gd = get_game_data()
        base_cap = int(gd.economy["inventory"]["base_capacity"])
        default_stamina = _cfg_int("stamina_max", 120)

        with self.eco_db._lock, self.eco_db._connect(write=False) as conn:
            conn.executescript(
                f"""
                CREATE TABLE IF NOT EXISTS pve_characters (
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    school_id TEXT,
                    stamina INTEGER NOT NULL DEFAULT {default_stamina},
                    stamina_ts INTEGER NOT NULL DEFAULT 0,
                    huyen_thiet INTEGER NOT NULL DEFAULT 0,
                    linh_tran INTEGER NOT NULL DEFAULT 0,
                    cong_hien INTEGER NOT NULL DEFAULT 0,
                    manh_thien_dao INTEGER NOT NULL DEFAULT 0,
                    linh_van_thach INTEGER NOT NULL DEFAULT 0,
                    hoi_linh_dan INTEGER NOT NULL DEFAULT 0,
                    ho_phu INTEGER NOT NULL DEFAULT 0,
                    tower_floor INTEGER NOT NULL DEFAULT 1,
                    floor_wins INTEGER NOT NULL DEFAULT 0,
                    cleared_json TEXT NOT NULL DEFAULT '[]',
                    cam_pity INTEGER NOT NULL DEFAULT 0,
                    inv_cap INTEGER NOT NULL DEFAULT {base_cap},
                    inv_expansions INTEGER NOT NULL DEFAULT 0,
                    settings_json TEXT NOT NULL DEFAULT '{{}}',
                    titles_json TEXT NOT NULL DEFAULT '{{}}',
                    jail_until INTEGER NOT NULL DEFAULT 0,
                    jail_strikes INTEGER NOT NULL DEFAULT 0,
                    jail_strike_ts INTEGER NOT NULL DEFAULT 0,
                    daily_shop_date TEXT,
                    daily_shop_hoi_linh INTEGER NOT NULL DEFAULT 0,
                    last_action_ts INTEGER NOT NULL DEFAULT 0,
                    combat_power INTEGER NOT NULL DEFAULT 0,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    PRIMARY KEY (guild_id, user_id)
                );

                CREATE TABLE IF NOT EXISTS pve_items (
                    id TEXT PRIMARY KEY,
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    slot TEXT NOT NULL,
                    base_type TEXT NOT NULL,
                    rarity TEXT NOT NULL,
                    ilv INTEGER NOT NULL,
                    quality REAL NOT NULL,
                    enhance INTEGER NOT NULL DEFAULT 0,
                    pity_level INTEGER NOT NULL DEFAULT 0,
                    pity_bonus REAL NOT NULL DEFAULT 0.0,
                    stones_spent INTEGER NOT NULL DEFAULT 0,
                    sc_spent INTEGER NOT NULL DEFAULT 0,
                    affixes_json TEXT NOT NULL DEFAULT '[]',
                    unique_id TEXT,
                    set_id TEXT,
                    locked INTEGER NOT NULL DEFAULT 0,
                    equipped INTEGER NOT NULL DEFAULT 0,
                    reroll_count INTEGER NOT NULL DEFAULT 0,
                    engraving_json TEXT,
                    refine_level INTEGER NOT NULL DEFAULT 0,
                    created_at INTEGER NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_pve_items_owner_eq
                    ON pve_items (guild_id, user_id, equipped);
                CREATE INDEX IF NOT EXISTS idx_pve_items_owner_time
                    ON pve_items (guild_id, user_id, created_at DESC);

                CREATE TABLE IF NOT EXISTS pve_boss_sessions (
                    id TEXT PRIMARY KEY,
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    floor INTEGER NOT NULL,
                    boss_id TEXT NOT NULL,
                    state_json TEXT NOT NULL,
                    seed INTEGER NOT NULL,
                    turn INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'active',
                    stamina_cost INTEGER NOT NULL DEFAULT 0,
                    message_id TEXT,
                    channel_id TEXT,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_pve_boss_user_status
                    ON pve_boss_sessions (guild_id, user_id, status);

                CREATE TABLE IF NOT EXISTS pve_raids (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id TEXT NOT NULL,
                    raid_date TEXT NOT NULL,
                    boss_id TEXT NOT NULL,
                    level INTEGER NOT NULL,
                    max_hp INTEGER NOT NULL,
                    hp INTEGER NOT NULL,
                    phase INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'active',
                    reward_mult REAL NOT NULL DEFAULT 1.0,
                    spawned_at INTEGER NOT NULL,
                    ends_at INTEGER NOT NULL,
                    killer_id TEXT,
                    killed_at INTEGER,
                    message_id TEXT,
                    channel_id TEXT,
                    settled INTEGER NOT NULL DEFAULT 0,
                    UNIQUE (guild_id, raid_date)
                );

                CREATE TABLE IF NOT EXISTS pve_raid_hits (
                    raid_id INTEGER NOT NULL,
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    damage INTEGER NOT NULL DEFAULT 0,
                    hits INTEGER NOT NULL DEFAULT 0,
                    tickets_used INTEGER NOT NULL DEFAULT 0,
                    tickets_bought INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (raid_id, user_id)
                );

                CREATE TABLE IF NOT EXISTS pve_raid_state (
                    guild_id TEXT PRIMARY KEY,
                    hp_mult REAL NOT NULL DEFAULT 1.0
                );

                CREATE TABLE IF NOT EXISTS pve_spirit_body (
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    hp_lv INTEGER NOT NULL DEFAULT 0,
                    atk_lv INTEGER NOT NULL DEFAULT 0,
                    def_lv INTEGER NOT NULL DEFAULT 0,
                    spd_lv INTEGER NOT NULL DEFAULT 0,
                    daily_train_pts INTEGER NOT NULL DEFAULT 0,
                    updated_at INTEGER NOT NULL,
                    PRIMARY KEY (guild_id, user_id)
                );

                CREATE TABLE IF NOT EXISTS pve_hunt_daily (
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    day TEXT NOT NULL,
                    wins INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (guild_id, user_id)
                );

                CREATE TABLE IF NOT EXISTS pve_daily (
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    date TEXT NOT NULL,
                    quests_json TEXT NOT NULL,
                    claimed INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (guild_id, user_id, date)
                );

                CREATE TABLE IF NOT EXISTS pve_weekly (
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    week TEXT NOT NULL,
                    purchases_json TEXT NOT NULL DEFAULT '{{}}',
                    PRIMARY KEY (guild_id, user_id, week)
                );

                CREATE TABLE IF NOT EXISTS pve_chests (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    chest_id TEXT NOT NULL,
                    raid_level INTEGER NOT NULL DEFAULT 10,
                    reward_mult REAL NOT NULL DEFAULT 1.0,
                    chosen_slot TEXT,
                    source TEXT NOT NULL DEFAULT 'raid',
                    created_at INTEGER NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_pve_chests_owner
                    ON pve_chests (guild_id, user_id, chest_id, id);

                CREATE TABLE IF NOT EXISTS pve_abyss_progress (
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    season_id TEXT NOT NULL,
                    highest_floor INTEGER NOT NULL DEFAULT 50,
                    claimed_milestones_json TEXT NOT NULL DEFAULT '[]',
                    clears_count INTEGER NOT NULL DEFAULT 0,
                    updated_at INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (guild_id, user_id, season_id)
                );

                CREATE INDEX IF NOT EXISTS idx_pve_abyss_progress_lb
                    ON pve_abyss_progress (guild_id, season_id, highest_floor DESC, updated_at ASC);

                CREATE TABLE IF NOT EXISTS pve_abyss_sessions (
                    id TEXT PRIMARY KEY,
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    floor INTEGER NOT NULL,
                    season_id TEXT NOT NULL,
                    affixes_json TEXT NOT NULL DEFAULT '[]',
                    state_json TEXT NOT NULL,
                    seed INTEGER NOT NULL,
                    turn INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'active',
                    stamina_cost INTEGER NOT NULL DEFAULT 0,
                    message_id TEXT,
                    channel_id TEXT,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_pve_abyss_sessions_user_status
                    ON pve_abyss_sessions (guild_id, user_id, status);

                CREATE TABLE IF NOT EXISTS pve_coop_weekly (
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    week TEXT NOT NULL,
                    tickets_used INTEGER NOT NULL DEFAULT 0,
                    clears INTEGER NOT NULL DEFAULT 0,
                    best_damage INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (guild_id, user_id, week)
                );

                CREATE TABLE IF NOT EXISTS pve_coop_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id TEXT NOT NULL,
                    dungeon_id TEXT NOT NULL,
                    host_user_id TEXT NOT NULL,
                    members_json TEXT NOT NULL,
                    won INTEGER NOT NULL DEFAULT 0,
                    turns INTEGER NOT NULL DEFAULT 0,
                    mvp_user_id TEXT,
                    created_at INTEGER NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_pve_coop_runs_guild_time
                    ON pve_coop_runs (guild_id, created_at DESC);
                """
            )
            # Migration an toàn cho cột bổ sung
            c_cols = {
                r["name"]
                for r in conn.execute("PRAGMA table_info(pve_characters)").fetchall()
            }
            if "ho_phu" not in c_cols:
                conn.execute(
                    "ALTER TABLE pve_characters ADD COLUMN ho_phu INTEGER NOT NULL DEFAULT 0"
                )
            if "combat_power" not in c_cols:
                conn.execute(
                    "ALTER TABLE pve_characters ADD COLUMN combat_power INTEGER NOT NULL DEFAULT 0"
                )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_pve_chars_power ON pve_characters (guild_id, combat_power DESC)"
            )
            for resource in ("hat_giong_ky_uc", "pet_food_small", "pet_food_large"):
                if resource not in c_cols:
                    conn.execute(
                        f"ALTER TABLE pve_characters ADD COLUMN {resource} INTEGER NOT NULL DEFAULT 0"
                    )
            if "linh_van_thach" not in c_cols:
                conn.execute(
                    "ALTER TABLE pve_characters ADD COLUMN linh_van_thach INTEGER NOT NULL DEFAULT 0"
                )
            it_cols = {
                r["name"]
                for r in conn.execute("PRAGMA table_info(pve_items)").fetchall()
            }
            if "engraving_json" not in it_cols:
                conn.execute("ALTER TABLE pve_items ADD COLUMN engraving_json TEXT")
            if "refine_level" not in it_cols:
                conn.execute(
                    "ALTER TABLE pve_items ADD COLUMN refine_level INTEGER NOT NULL DEFAULT 0"
                )
            bs_cols = {
                r["name"]
                for r in conn.execute("PRAGMA table_info(pve_boss_sessions)").fetchall()
            }
            if "stamina_cost" not in bs_cols:
                conn.execute(
                    "ALTER TABLE pve_boss_sessions ADD COLUMN stamina_cost INTEGER NOT NULL DEFAULT 0"
                )

    # =========================================================================
    # INTERNAL HELPERS (CHẠY BÊN TRONG `self.eco_db._lock` — KHÔNG RE-LOCK!)
    # =========================================================================

    def _ensure_character_locked(
        self, conn: sqlite3.Connection, gid: str, uid: str, now: int
    ) -> sqlite3.Row:
        row = conn.execute(
            "SELECT * FROM pve_characters WHERE guild_id = ? AND user_id = ?",
            (gid, uid),
        ).fetchone()
        if row is None:
            st_max = _cfg_int("stamina_max", 120)
            base_cap = int(get_game_data().economy["inventory"]["base_capacity"])
            conn.execute(
                """
                INSERT INTO pve_characters (
                    guild_id, user_id, stamina, stamina_ts, inv_cap, settings_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    gid,
                    uid,
                    st_max,
                    now,
                    base_cap,
                    json.dumps(DEFAULT_CHARACTER_SETTINGS),
                    now,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM pve_characters WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
        return row

    @staticmethod
    def _row_to_item(row: sqlite3.Row) -> dict[str, Any]:
        try:
            affixes = json.loads(row["affixes_json"] or "[]")
        except Exception:
            affixes = []
        row_keys = set(row.keys())
        engraving: dict[str, Any] | None = None
        if "engraving_json" in row_keys and row["engraving_json"]:
            try:
                parsed_eng = json.loads(row["engraving_json"])
                if isinstance(parsed_eng, dict):
                    engraving = parsed_eng
            except Exception:
                engraving = None
        refine_level = (
            int(row["refine_level"])
            if "refine_level" in row_keys and row["refine_level"] is not None
            else 0
        )
        return {
            "id": str(row["id"]),
            "guild_id": str(row["guild_id"]),
            "user_id": str(row["user_id"]),
            "slot": str(row["slot"]),
            "base_type": str(row["base_type"]),
            "rarity": str(row["rarity"]),
            "ilv": int(row["ilv"]),
            "quality": float(row["quality"]),
            "enhance": int(row["enhance"]),
            "pity_level": int(row["pity_level"]),
            "pity_bonus": float(row["pity_bonus"]),
            "stones_spent": int(row["stones_spent"]),
            "sc_spent": int(row["sc_spent"]),
            "affixes": affixes,
            "unique_id": row["unique_id"],
            "set_id": row["set_id"],
            "locked": bool(row["locked"]),
            "equipped": bool(row["equipped"]),
            "reroll_count": int(row["reroll_count"]),
            "engraving": engraving,
            "refine_level": refine_level,
            "created_at": int(row["created_at"]),
        }

    def _get_equipped_items_locked(
        self, conn: sqlite3.Connection, gid: str, uid: str
    ) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT * FROM pve_items WHERE guild_id = ? AND user_id = ? AND equipped = 1",
            (gid, uid),
        ).fetchall()
        return [self._row_to_item(r) for r in rows]

    @staticmethod
    def _spirit_locked(conn: sqlite3.Connection, gid: str, uid: str) -> dict[str, int]:
        row = conn.execute(
            "SELECT hp_lv, atk_lv, def_lv, spd_lv, daily_train_pts FROM pve_spirit_body WHERE guild_id=? AND user_id=?",
            (gid, uid),
        ).fetchone()
        return dict(row) if row else {}

    def spirit_body(
        self,
        guild_id: int | str,
        user_id: int | str,
        attribute: str | None = None,
        *,
        essence: bool = False,
    ) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        if attribute is not None and attribute not in spirit.ATTRIBUTES:
            raise PveError("Chỉ số Linh Thể không hợp lệ.")
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char = self._ensure_character_locked(conn, gid, uid, now)
            if not char["school_id"]:
                raise PveError("Hãy chọn Lưu Phái trong /pve nhanvat trước.")
            body = self._spirit_locked(conn, gid, uid)
            cost = 0
            if attribute:
                column = attribute + "_lv"
                target = body.get(column, 0) + 1
                if target > spirit.MAX_LEVEL:
                    raise PveError("Chỉ số đã đạt cấp tối đa.")
                cost = spirit.upgrade_price(target)
                if essence:
                    cost = (cost + 99) // 100
                    if not conn.execute(
                        "UPDATE user_pet_profile SET essence=essence-?,updated_at=? WHERE guild_id=? AND user_id=? AND essence>=?",
                        (cost, now, gid, uid, cost),
                    ).rowcount:
                        raise PveError(f"Cần {cost} Tinh Hoa.")
                else:
                    self._debit_sc_locked(
                        conn,
                        gid,
                        uid,
                        cost,
                        tx_type="pve_spirit",
                        source=attribute,
                        meta={"target": target},
                        now=now,
                    )
                conn.execute(
                    f"""INSERT INTO pve_spirit_body(guild_id,user_id,{column},updated_at) VALUES(?,?,?,?)
                        ON CONFLICT(guild_id,user_id) DO UPDATE SET {column}=excluded.{column}, updated_at=excluded.updated_at""",
                    (gid, uid, target, now),
                )
                body[column] = target
                self._compute_stats_and_sync_power_locked(conn, gid, uid, char, now)
            return {"levels": body, "cost": cost, "bonuses": spirit.bonuses(body)}

    def _compute_stats_and_sync_power_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        char_row: sqlite3.Row,
        now: int,
        *,
        abyss: bool = False,
    ) -> tuple[CharacterStats, Any, dict[str, Any], list[dict[str, Any]]]:
        c_row = self.eco_db._ensure_cultivation_row(conn, gid, uid, now)
        realm_idx = int(c_row["realm_idx"])
        exp_val = int(c_row["exp"])
        prog = compute_level_progress(exp_val, realm_idx)
        realm_info = get_realm_info(realm_idx)
        equipped = self._get_equipped_items_locked(conn, gid, uid)
        training = spirit.bonuses(self._spirit_locked(conn, gid, uid))
        combat_items = equipped
        stories = (
            self.eco_db._get_unlocked_story_tiers_locked(conn, gid, uid)
            if config.is_feature_enabled("stories", True)
            else {}
        )
        if equipped and config.is_feature_enabled("stories", True):
            required = set(get_game_data().slots)
            by_slot = {item["slot"]: item for item in equipped}
            if is_two_handed_weapon(by_slot.get("weapon", {}).get("base_type")):
                required.discard("offhand")
            mastered = stories.get("war_master") == 2
            if not mastered and all(
                by_slot.get(slot, {}).get("rarity") in ("cam", "do")
                for slot in required
            ):
                self.eco_db._try_unlock_story_locked(
                    conn, gid, uid, "war_master", 2, self.eco_db._story_cfg(), now
                )
                mastered = True
            if mastered:
                combat_items = [
                    dict(item, enhance=min(16, item["enhance"] + 1))
                    if item["slot"] in required and item["rarity"] in ("cam", "do")
                    else item
                    for item in equipped
                ]
        companions = self.eco_db._get_pet_bonuses_locked(conn, gid, uid, abyss=abyss)
        stats = aggregate_character_stats(
            prog.level,
            char_row["school_id"],
            combat_items,
            training_bonus=training,
            companion_bonus={
                k: companions[k] for k in ("hp", "atk", "def", "spd") if k in companions
            },
        )

        stats.effect_codes.extend(
            sorted(
                {
                    pet["pet_id"]
                    for pet in companions["equipped"]
                    if pet["tier"] == "mythic" and pet["pet_id"] != "acid"
                }
            )
        )
        if "star_abyss" in stories:
            boost = self.eco_db._path_effects_locked(conn, gid, uid).get(
                "oldest_dream", 0
            )
            stats.healing_pct = 10 * stories["star_abyss"] * (1 + boost / 100)
        if (
            not abyss
            and int(char_row["combat_power"]) != stats.combat_power
            and char_row["school_id"]
        ):
            conn.execute(
                "UPDATE pve_characters SET combat_power = ? WHERE guild_id = ? AND user_id = ?",
                (stats.combat_power, gid, uid),
            )
        return stats, prog, realm_info, equipped

    @staticmethod
    def _battle_buff_locked(
        conn: sqlite3.Connection, gid: str, uid: str, stats: CharacterStats
    ) -> CharacterStats:
        row = conn.execute(
            "SELECT meta_json FROM user_buffs WHERE guild_id=? AND user_id=? AND buff_type='pve_next'",
            (gid, uid),
        ).fetchone()
        if not row:
            return stats
        code = json.loads(row["meta_json"])["code"]
        conn.execute(
            "DELETE FROM user_buffs WHERE guild_id=? AND user_id=? AND buff_type='pve_next'",
            (gid, uid),
        )
        if code == "pve_buff_shield":
            return replace(stats, effect_codes=[*stats.effect_codes, code])
        key = {"pve_buff_def": "def_", "pve_buff_atk": "atk", "pve_buff_spd": "spd"}[
            code
        ]
        return replace(stats, **{key: round(getattr(stats, key) * 1.10)})

    def _sync_stamina_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        char_row: sqlite3.Row,
        now: int,
    ) -> tuple[int, int, int]:
        st_max = _cfg_int("stamina_max", 120)
        speed = self.eco_db._path_effects_locked(conn, gid, uid).get("com_chuot", 0)
        regen_sec = max(
            1, round(_cfg_int("stamina_regen_sec", 180) / (1 + speed / 100))
        )
        cur, new_ts, sec_full = compute_stamina(
            int(char_row["stamina"]),
            int(char_row["stamina_ts"]),
            now,
            stamina_max=st_max,
            regen_sec=regen_sec,
        )
        if cur != int(char_row["stamina"]) or new_ts != int(char_row["stamina_ts"]):
            conn.execute(
                "UPDATE pve_characters SET stamina = ?, stamina_ts = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (cur, new_ts, now, gid, uid),
            )
        return cur, new_ts, sec_full

    def _credit_sc_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        raw_sc: int | list[int],
        *,
        reward_pct: float = 0.0,
        sc_bonus_pct: float = 0.0,
        tx_type: str = "pve_reward",
        source: str,
        meta: dict[str, Any] | None = None,
        now: int,
    ) -> tuple[int, int]:
        """Cộng SC vào Ví có nhân `PVE_CONFIG.coin_multiplier` và `(1 + reward_pct + sc_bonus_pct)`."""
        w_row = self.eco_db._ensure_wallet_row(conn, gid, uid, now)
        bal_before = int(w_row["balance"])
        coin_mult = _cfg_float("coin_multiplier", 1.0)
        pct_mult = max(0.0, 1.0 + (float(reward_pct) + float(sc_bonus_pct)) / 100.0)
        if isinstance(raw_sc, list):
            # Each entry is a victory. Round separately so batch size never affects pay.
            day = _vn_date_str(now)
            previous = conn.execute(
                "SELECT wins FROM pve_hunt_daily WHERE guild_id=? AND user_id=? AND day=?",
                (gid, uid, day),
            ).fetchone()
            start = int(previous["wins"]) if previous else 0
            final_sc = 0
            for number, amount in enumerate(raw_sc, start + 1):
                pct = (
                    100
                    if number <= 96
                    else 75
                    if number <= 144
                    else 50
                    if number <= 192
                    else 25
                )
                if amount > 0:
                    final_sc += max(1, round(amount * coin_mult * pct_mult * pct / 100))
            total = start + len(raw_sc)
            conn.execute(
                """INSERT INTO pve_hunt_daily (guild_id,user_id,day,wins) VALUES (?,?,?,?)
                   ON CONFLICT(guild_id,user_id) DO UPDATE SET day=excluded.day,wins=excluded.wins""",
                (gid, uid, day, total),
            )
            if meta is not None:
                meta["daily_hunt_wins"] = total
        else:
            final_sc = max(1, round(raw_sc * coin_mult * pct_mult)) if raw_sc > 0 else 0
        if not final_sc:
            return 0, bal_before
        bal_after = bal_before + final_sc

        conn.execute(
            """
            UPDATE wallets
            SET balance = ?, total_earned_games = total_earned_games + ?, updated_at = ?
            WHERE guild_id = ? AND user_id = ?
            """,
            (bal_after, final_sc, now, gid, uid),
        )
        self.eco_db._insert_tx(
            conn,
            gid=gid,
            uid=uid,
            delta=final_sc,
            balance_after=bal_after,
            tx_type=tx_type,
            source=source,
            meta=meta,
            now=now,
        )
        return final_sc, bal_after

    def _debit_sc_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        amount: int,
        *,
        tx_type: str,
        source: str,
        meta: dict[str, Any] | None = None,
        now: int,
    ) -> int:
        cost = max(0, int(amount))
        w_row = self.eco_db._ensure_wallet_row(conn, gid, uid, now)
        bal_before = int(w_row["balance"])
        if cost <= 0:
            return bal_before
        if bal_before < cost:
            raise InsufficientFundsError(bal_before, cost)
        bal_after = bal_before - cost
        conn.execute(
            "UPDATE wallets SET balance = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
            (bal_after, now, gid, uid),
        )
        self.eco_db._insert_tx(
            conn,
            gid=gid,
            uid=uid,
            delta=-cost,
            balance_after=bal_after,
            tx_type=tx_type,
            source=source,
            meta=meta,
            now=now,
        )
        return bal_after

    def _add_pve_tuvi_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        raw_tuvi: int,
        *,
        reward_pct: float = 0.0,
        now: int,
    ) -> tuple[int, int, int]:
        """Cộng Tu Vi PvE trong cùng transaction, nhân `CULTIVATION_CONFIG.exp_multiplier`,
        `PVE_CONFIG.exp_multiplier`, `(1 + reward_pct)` và `(1 + exp_pct)` của Khí Vận.
        """
        c_row = self.eco_db._ensure_cultivation_row(conn, gid, uid, now)
        cur_exp = int(c_row["exp"])
        realm_idx = int(c_row["realm_idx"])
        if raw_tuvi <= 0:
            return 0, cur_exp, realm_idx

        raw_cult_mult = config.get_nested("CULTIVATION_CONFIG.exp_multiplier", 1.0)
        cult_mult = 1.0 if raw_cult_mult is None else float(raw_cult_mult)
        pve_mult = _cfg_float("exp_multiplier", 1.0)
        mods = self.eco_db._compute_modifiers_locked(conn, gid, uid, now)
        exp_pct = float(mods.get("exp_pct", 0)) + self.eco_db._path_effects_locked(
            conn, gid, uid
        ).get("fool", 0)
        rw_mult = max(0.0, 1.0 + float(reward_pct) / 100.0)

        exp_pct += self.eco_db._get_pet_bonuses_locked(conn, gid, uid)["exp_pct"]
        added = max(
            1,
            round(
                int(raw_tuvi) * cult_mult * pve_mult * rw_mult * (1.0 + exp_pct / 100.0)
            ),
        )
        new_exp = cur_exp + added
        conn.execute(
            "UPDATE user_cultivation SET exp = ?, last_exp_ts = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
            (new_exp, now, now, gid, uid),
        )
        return added, new_exp, realm_idx

    def _count_shop_item_locked(
        self, conn: sqlite3.Connection, gid: str, uid: str, effect_code: str
    ) -> int:
        row = conn.execute(
            """
            SELECT COALESCE(SUM(ui.quantity), 0) AS qty
            FROM user_inventory ui
            JOIN shop_items si ON si.id = ui.item_id
            WHERE ui.guild_id = ? AND ui.user_id = ? AND si.guild_id = ? AND si.effect_code = ?
            """,
            (gid, uid, gid, effect_code),
        ).fetchone()
        return int(row["qty"]) if row else 0

    def _consume_shop_item_locked(
        self, conn: sqlite3.Connection, gid: str, uid: str, effect_code: str
    ) -> None:
        row = conn.execute(
            """
            SELECT ui.item_id, ui.quantity
            FROM user_inventory ui
            JOIN shop_items si ON si.id = ui.item_id
            WHERE ui.guild_id = ? AND ui.user_id = ? AND si.guild_id = ? AND si.effect_code = ? AND ui.quantity > 0
            ORDER BY ui.item_id ASC
            LIMIT 1
            """,
            (gid, uid, gid, effect_code),
        ).fetchone()
        if row is None:
            raise PveError("Bạn không có vật phẩm này trong túi đồ (`/shop`).")
        item_id = int(row["item_id"])
        qty = int(row["quantity"])
        if qty <= 1:
            conn.execute(
                "DELETE FROM user_inventory WHERE guild_id = ? AND user_id = ? AND item_id = ?",
                (gid, uid, item_id),
            )
        else:
            conn.execute(
                "UPDATE user_inventory SET quantity = quantity - 1 WHERE guild_id = ? AND user_id = ? AND item_id = ?",
                (gid, uid, item_id),
            )

    def _advance_daily_quest_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        event_id: str,
        amount: int,
        now: int,
    ) -> None:
        if amount <= 0:
            return
        d_str = _vn_date_str(now)
        row = conn.execute(
            "SELECT quests_json, claimed FROM pve_daily WHERE guild_id = ? AND user_id = ? AND date = ?",
            (gid, uid, d_str),
        ).fetchone()
        if row is None:
            quests = generate_daily_quests(gid, uid, d_str)
            quests, _ = advance_quest_progress(quests, event_id, amount)
            conn.execute(
                "INSERT INTO pve_daily (guild_id, user_id, date, quests_json, claimed) VALUES (?, ?, ?, ?, 0)",
                (gid, uid, d_str, json.dumps(quests, ensure_ascii=False)),
            )
        elif not int(row["claimed"]):
            quests = json.loads(row["quests_json"] or "[]")
            quests, changed = advance_quest_progress(quests, event_id, amount)
            if changed:
                conn.execute(
                    "UPDATE pve_daily SET quests_json = ? WHERE guild_id = ? AND user_id = ? AND date = ?",
                    (json.dumps(quests, ensure_ascii=False), gid, uid, d_str),
                )

    def _insert_item_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        item: dict[str, Any],
        now: int,
    ) -> None:
        engraving = item.get("engraving")
        engraving_json = (
            json.dumps(engraving, ensure_ascii=False)
            if isinstance(engraving, dict)
            else None
        )
        conn.execute(
            """
            INSERT INTO pve_items (
                id, guild_id, user_id, slot, base_type, rarity, ilv, quality,
                enhance, pity_level, pity_bonus, stones_spent, sc_spent,
                affixes_json, unique_id, set_id, locked, equipped, reroll_count,
                engraving_json, refine_level, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(item["id"]),
                gid,
                uid,
                str(item["slot"]),
                str(item["base_type"]),
                str(item["rarity"]),
                int(item["ilv"]),
                float(item["quality"]),
                int(item.get("enhance", 0)),
                int(item.get("pity_level", 0)),
                float(item.get("pity_bonus", 0.0)),
                int(item.get("stones_spent", 0)),
                int(item.get("sc_spent", 0)),
                json.dumps(item.get("affixes") or [], ensure_ascii=False),
                item.get("unique_id"),
                item.get("set_id"),
                1 if item.get("locked") else 0,
                1 if item.get("equipped") else 0,
                int(item.get("reroll_count", 0)),
                engraving_json,
                int(item.get("refine_level", 0)),
                int(item.get("created_at") or now),
            ),
        )

    def _save_item_changes_locked(
        self, conn: sqlite3.Connection, item: dict[str, Any]
    ) -> None:
        engraving = item.get("engraving")
        engraving_json = (
            json.dumps(engraving, ensure_ascii=False)
            if isinstance(engraving, dict)
            else None
        )
        conn.execute(
            """
            UPDATE pve_items
            SET slot = ?, base_type = ?, rarity = ?, ilv = ?, quality = ?,
                enhance = ?, pity_level = ?, pity_bonus = ?, stones_spent = ?, sc_spent = ?,
                affixes_json = ?, unique_id = ?, set_id = ?, locked = ?, equipped = ?, reroll_count = ?,
                engraving_json = ?, refine_level = ?
            WHERE id = ?
            """,
            (
                str(item["slot"]),
                str(item["base_type"]),
                str(item["rarity"]),
                int(item["ilv"]),
                float(item["quality"]),
                int(item.get("enhance", 0)),
                int(item.get("pity_level", 0)),
                float(item.get("pity_bonus", 0.0)),
                int(item.get("stones_spent", 0)),
                int(item.get("sc_spent", 0)),
                json.dumps(item.get("affixes") or [], ensure_ascii=False),
                item.get("unique_id"),
                item.get("set_id"),
                1 if item.get("locked") else 0,
                1 if item.get("equipped") else 0,
                int(item.get("reroll_count", 0)),
                engraving_json,
                int(item.get("refine_level", 0)),
                str(item["id"]),
            ),
        )

    def _store_or_autodismantle_items_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        char_row: sqlite3.Row,
        items: list[dict[str, Any]],
        now: int,
        *,
        respect_auto_setting: bool = True,
        allow_rare_overcap: bool = False,
    ) -> tuple[list[dict[str, Any]], list[tuple[dict[str, Any], int, str]], int]:
        """Lưu Pháp Bảo vào kho; nếu trúng cài đặt tự Luyện Hóa hoặc kho đầy thì tự chuyển thành Linh Trần.

        Khi `allow_rare_overcap=True` (chốt thưởng rương Hung Thú lúc người chơi offline),
        Pháp Bảo phẩm Cam/Đỏ, Unique hoặc Set được phép vượt trần mềm (soft-overcap) để không bao giờ bị xóa oan.
        """
        if not items:
            return [], [], 0

        try:
            settings = json.loads(char_row["settings_json"] or "{}")
        except Exception:
            settings = {}
        auto_rule = (
            str(settings.get("auto_dismantle", "none"))
            if respect_auto_setting
            else "none"
        )
        auto_max_idx = RARITY_INDEX.get(auto_rule, -1)

        inv_cap = int(char_row["inv_cap"])
        cur_count = int(
            conn.execute(
                "SELECT COUNT(*) AS cnt FROM pve_items WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()["cnt"]
        )

        kept: list[dict[str, Any]] = []
        dismantled: list[tuple[dict[str, Any], int, str]] = []
        total_dust = 0

        for it in items:
            r_idx = RARITY_INDEX[str(it["rarity"])]
            is_special = bool(it.get("unique_id") or it.get("set_id"))
            is_high_rare = is_special or str(it["rarity"]) in ("cam", "do")
            if not is_special and auto_max_idx >= 0 and r_idx <= auto_max_idx:
                dust, _ = dismantle_yield(it, refund_stones=False)
                total_dust += dust
                dismantled.append((it, dust, "auto_setting"))
            elif cur_count >= inv_cap and not (allow_rare_overcap and is_high_rare):
                dust, _ = dismantle_yield(it, refund_stones=False)
                total_dust += dust
                dismantled.append((it, dust, "inventory_full"))
            else:
                self._insert_item_locked(conn, gid, uid, it, now)
                cur_count += 1
                kept.append(it)

        if total_dust > 0:
            conn.execute(
                "UPDATE pve_characters SET linh_tran = linh_tran + ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (total_dust, now, gid, uid),
            )
            self._advance_daily_quest_locked(
                conn, gid, uid, "dismantle", len(dismantled), now
            )

        # Tự động mặc Pháp Bảo mới nhặt được nếu bật cài đặt `auto_equip = "on"` và món mới tăng Chiến Lực
        if (
            respect_auto_setting
            and str(settings.get("auto_equip", "off")) == "on"
            and kept
        ):
            c_row = self.eco_db._ensure_cultivation_row(conn, gid, uid, now)
            prog = compute_level_progress(int(c_row["exp"]), int(c_row["realm_idx"]))
            sch_id = char_row["school_id"]
            cur_eq = {
                str(x["slot"]): x
                for x in self._get_equipped_items_locked(conn, gid, uid)
            }
            orig_eq = dict(cur_eq)
            training = spirit.bonuses(self._spirit_locked(conn, gid, uid))
            cur_cp = aggregate_character_stats(
                prog.level, sch_id, cur_eq, training_bonus=training
            ).combat_power
            any_auto_eq = False

            for it in kept:
                sl = str(it["slot"])
                cur_w = cur_eq.get("weapon")
                if (
                    sl == "offhand"
                    and cur_w is not None
                    and is_two_handed_weapon(cur_w.get("base_type"))
                ):
                    continue

                trial = dict(cur_eq)
                trial[sl] = it
                drop_offhand = sl == "weapon" and is_two_handed_weapon(
                    it.get("base_type")
                )
                if drop_offhand:
                    trial.pop("offhand", None)

                trial_cp = aggregate_character_stats(
                    prog.level, sch_id, trial, training_bonus=training
                ).combat_power
                if trial_cp > cur_cp or (sl not in cur_eq and trial_cp >= cur_cp):
                    conn.execute(
                        "UPDATE pve_items SET equipped = 0 WHERE guild_id = ? AND user_id = ? AND slot = ? AND equipped = 1",
                        (gid, uid, sl),
                    )
                    if drop_offhand:
                        conn.execute(
                            "UPDATE pve_items SET equipped = 0 WHERE guild_id = ? AND user_id = ? AND slot = 'offhand' AND equipped = 1",
                            (gid, uid),
                        )
                    conn.execute(
                        "UPDATE pve_items SET equipped = 1 WHERE id = ?", (it["id"],)
                    )
                    cur_eq = trial
                    cur_cp = trial_cp
                    any_auto_eq = True

            if any_auto_eq:
                for it in kept:
                    sl = str(it["slot"])
                    if cur_eq.get(sl) is it:
                        it["equipped"] = True
                        it["auto_equipped"] = True
                        prev_it = orig_eq.get(sl)
                        it["auto_equipped_from"] = (
                            prev_it
                            if (
                                prev_it is not None
                                and prev_it.get("id") != it.get("id")
                            )
                            else None
                        )
                        if (
                            sl == "weapon"
                            and is_two_handed_weapon(it.get("base_type"))
                            and orig_eq.get("offhand") is not None
                            and "offhand" not in cur_eq
                        ):
                            it["auto_unequipped_offhand"] = orig_eq["offhand"]
                self._compute_stats_and_sync_power_locked(conn, gid, uid, char_row, now)

        return kept, dismantled, total_dust

    def _resolve_item_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        item_id_or_prefix: str,
    ) -> dict[str, Any]:
        token = (item_id_or_prefix or "").strip().lower()
        if not token:
            raise PveError("Vui lòng nhập mã ID của Pháp Bảo.")
        exact = conn.execute(
            "SELECT * FROM pve_items WHERE guild_id = ? AND user_id = ? AND LOWER(id) = ?",
            (gid, uid, token),
        ).fetchone()
        if exact is not None:
            return self._row_to_item(exact)

        matches = conn.execute(
            "SELECT * FROM pve_items WHERE guild_id = ? AND user_id = ? AND LOWER(id) LIKE ? ORDER BY created_at DESC LIMIT 3",
            (gid, uid, f"{token}%"),
        ).fetchall()
        if not matches:
            raise PveError(
                f"Không tìm thấy Pháp Bảo có mã `{token}` trong kho của bạn."
            )
        if len(matches) > 1:
            ids = ", ".join(f"`{r['id'][:8]}`" for r in matches)
            raise PveError(
                f"Mã `{token}` khớp với nhiều Pháp Bảo ({ids}), hãy nhập dài hơn."
            )
        return self._row_to_item(matches[0])

    # =========================================================================
    # CHARACTER & PROFILE
    # =========================================================================

    def get_jail_until(self, guild_id: int | str, user_id: int | str) -> int:
        """Truy vấn read-only nhẹ kiểm tra mốc Tẩu Hỏa Nhập Ma mà không mở write transaction."""
        gid, uid = str(guild_id), str(user_id)
        with self.eco_db._lock, self.eco_db._connect(write=False) as conn:
            row = conn.execute(
                "SELECT jail_until FROM pve_characters WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
            return int(row["jail_until"]) if row else 0

    def get_character_state(
        self, guild_id: int | str, user_id: int | str
    ) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            stamina, stamina_ts, sec_to_full = self._sync_stamina_locked(
                conn, gid, uid, char_row, now
            )
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            stats, prog, realm_info, equipped = (
                self._compute_stats_and_sync_power_locked(conn, gid, uid, char_row, now)
            )
            w_row = self.eco_db._ensure_wallet_row(conn, gid, uid, now)
            inv_count = int(
                conn.execute(
                    "SELECT COUNT(*) AS cnt FROM pve_items WHERE guild_id = ? AND user_id = ?",
                    (gid, uid),
                ).fetchone()["cnt"]
            )
            dai_hoan_qty = self._count_shop_item_locked(
                conn, gid, uid, "pve_dai_hoan_dan"
            )
            thien_cong_qty = self._count_shop_item_locked(
                conn, gid, uid, "pve_thien_cong_phu"
            )
            chest_rows = conn.execute(
                """
                SELECT chest_id, COUNT(*) AS cnt
                FROM pve_chests
                WHERE guild_id = ? AND user_id = ?
                GROUP BY chest_id
                """,
                (gid, uid),
            ).fetchall()
            chests_by_type = {str(r["chest_id"]): int(r["cnt"]) for r in chest_rows}
            chests_total = sum(chests_by_type.values())

        try:
            cleared = [int(x) for x in json.loads(char_row["cleared_json"] or "[]")]
        except Exception:
            cleared = []
        try:
            settings = {
                **DEFAULT_CHARACTER_SETTINGS,
                **json.loads(char_row["settings_json"] or "{}"),
            }
        except Exception:
            settings = dict(DEFAULT_CHARACTER_SETTINGS)
        try:
            titles = json.loads(char_row["titles_json"] or "{}")
        except Exception:
            titles = {}

        return {
            "guild_id": gid,
            "user_id": uid,
            "school_id": char_row["school_id"],
            "level_progress": prog,
            "realm": realm_info,
            "stats": stats,
            "equipped": equipped,
            "stamina": stamina,
            "stamina_max": _cfg_int("stamina_max", 120),
            "stamina_ts": stamina_ts,
            "seconds_to_full": sec_to_full,
            "wallet_balance": int(w_row["balance"]),
            "huyen_thiet": int(char_row["huyen_thiet"]),
            "linh_tran": int(char_row["linh_tran"]),
            "cong_hien": int(char_row["cong_hien"]),
            "manh_thien_dao": int(char_row["manh_thien_dao"]),
            **{
                k: int(char_row[k])
                for k in (
                    "linh_van_thach",
                    "hat_giong_ky_uc",
                    "pet_food_small",
                    "pet_food_large",
                )
            },
            "hoi_linh_dan": int(char_row["hoi_linh_dan"]),
            "ho_phu": int(char_row["ho_phu"]),
            "shop_dai_hoan_dan": dai_hoan_qty,
            "shop_thien_cong_phu": thien_cong_qty,
            "chests_total": chests_total,
            "chests_by_type": chests_by_type,
            "tower_floor": int(char_row["tower_floor"]),
            "floor_wins": int(char_row["floor_wins"]),
            "cleared_floors": cleared,
            "cam_pity": int(char_row["cam_pity"]),
            "inv_count": inv_count,
            "inv_cap": int(char_row["inv_cap"]),
            "inv_expansions": int(char_row["inv_expansions"]),
            "settings": settings,
            "titles": titles,
            "jail_until": int(char_row["jail_until"]),
            "jail_strikes": int(char_row["jail_strikes"]),
            "jail_strike_ts": int(char_row["jail_strike_ts"]),
        }

    def choose_initial_school(
        self, guild_id: int | str, user_id: int | str, school_id: str
    ) -> dict[str, Any]:
        if school_id not in SCHOOL_IDS:
            raise PveError("Lưu Phái không hợp lệ.")
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            if char_row["school_id"]:
                raise PveError(
                    "Bạn đã chọn Lưu Phái rồi. Muốn đổi Lưu Phái hãy dùng **Chuyển Tu Đan** (`/shop`)."
                )
            conn.execute(
                "UPDATE pve_characters SET school_id = ?, last_action_ts = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (school_id, now, now, gid, uid),
            )
            # Tặng 1 Chủ Khí Phàm iLv 1 thuộc họ Lưu Phái mới nhập môn nếu kho chưa có vũ khí nào
            has_weapon = conn.execute(
                "SELECT 1 FROM pve_items WHERE guild_id = ? AND user_id = ? AND slot = 'weapon' LIMIT 1",
                (gid, uid),
            ).fetchone()
            if has_weapon is None:
                rng = random.Random(int(uid) ^ now)
                starter = generate_item(
                    1, "pham", rng, slot="weapon", school_id=school_id, now_ts=now
                )
                starter["equipped"] = True
                self._insert_item_locked(conn, gid, uid, starter, now)
        return self.get_character_state(guild_id, user_id)

    def switch_school_with_shop_pill(
        self, guild_id: int | str, user_id: int | str, new_school_id: str
    ) -> dict[str, Any]:
        if new_school_id not in SCHOOL_IDS:
            raise PveError("Lưu Phái không hợp lệ.")
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            if not char_row["school_id"]:
                raise PveError(
                    "Bạn chưa nhập môn Trấn Yêu Tháp — hãy dùng `/pve nhanvat` để chọn Lưu Phái miễn phí lần đầu."
                )
            if char_row["school_id"] == new_school_id:
                raise PveError("Bạn đang thuộc Lưu Phái này rồi.")
            self._consume_shop_item_locked(conn, gid, uid, "pve_chuyen_tu_dan")
            conn.execute(
                "UPDATE pve_characters SET school_id = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (new_school_id, now, gid, uid),
            )
        return self.get_character_state(guild_id, user_id)

    def use_pve_resource_hoi_linh_dan(
        self, guild_id: int | str, user_id: int | str
    ) -> int:
        """Dùng 1 Hồi Linh Đan (tài nguyên Tông Môn / Nhiệm Vụ trong `/pve nhanvat`) cộng Linh Lực theo `PVE_CONFIG`."""
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        default_gain = int(get_game_data().economy.get("hoi_linh_dan_stamina_gain", 50))
        gain = _cfg_int("hoi_linh_dan_stamina_gain", default_gain)
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            if int(char_row["hoi_linh_dan"]) <= 0:
                raise PveError(
                    "Bạn không có Hồi Linh Đan trong túi tài nguyên Tông Môn."
                )
            cur, new_ts, _ = self._sync_stamina_locked(conn, gid, uid, char_row, now)
            new_stamina = cur + gain
            conn.execute(
                """
                UPDATE pve_characters
                SET hoi_linh_dan = hoi_linh_dan - 1, stamina = ?, stamina_ts = ?, updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (new_stamina, new_ts, now, gid, uid),
            )
            return new_stamina

    def use_shop_hoi_linh_dan(self, guild_id: int | str, user_id: int | str) -> int:
        """Dùng Hồi Linh Đan mua từ `/shop` qua `/use` (cộng Linh Lực & giới hạn ngày theo `PVE_CONFIG`)."""
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        today = _vn_date_str(now)
        eco_cfg = get_game_data().economy
        gain = _cfg_int(
            "hoi_linh_dan_stamina_gain",
            int(eco_cfg.get("hoi_linh_dan_stamina_gain", 50)),
        )
        daily_lim = _cfg_int(
            "hoi_linh_dan_shop_daily_limit",
            int(eco_cfg.get("hoi_linh_dan_shop_daily_limit", 1)),
        )
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            used_today = (
                int(char_row["daily_shop_hoi_linh"])
                if char_row["daily_shop_date"] == today
                else 0
            )
            if daily_lim <= 0:
                raise PveError(
                    "Admin hiện đang tạm tắt việc sử dụng Hồi Linh Đan (Shop)."
                )
            if used_today >= daily_lim:
                raise PveError(
                    f"Bạn đã dùng Hồi Linh Đan (Shop) tối đa **{daily_lim} viên/ngày** hôm nay rồi."
                )
            self._consume_shop_item_locked(conn, gid, uid, "pve_hoi_linh_dan")
            cur, new_ts, _ = self._sync_stamina_locked(conn, gid, uid, char_row, now)
            new_stamina = cur + gain
            conn.execute(
                """
                UPDATE pve_characters
                SET stamina = ?, stamina_ts = ?, daily_shop_date = ?, daily_shop_hoi_linh = ?, updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (new_stamina, new_ts, today, used_today + 1, now, gid, uid),
            )
            return new_stamina

    def update_character_settings(
        self,
        guild_id: int | str,
        user_id: int | str,
        *,
        display_mode: str | None = None,
        auto_dismantle: str | None = None,
        auto_equip: str | None = None,
        auto_use_items: str | None = None,
    ) -> dict[str, str]:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            try:
                settings = {
                    **DEFAULT_CHARACTER_SETTINGS,
                    **json.loads(char_row["settings_json"] or "{}"),
                }
            except Exception:
                settings = dict(DEFAULT_CHARACTER_SETTINGS)
            if display_mode in ("day_du", "gon"):
                settings["display_mode"] = display_mode
            if auto_dismantle in ("none", "pham", "luc", "lam"):
                settings["auto_dismantle"] = auto_dismantle
            if auto_equip in ("off", "on"):
                settings["auto_equip"] = auto_equip
            if auto_use_items in ("on", "off"):
                settings["auto_use_items"] = auto_use_items
            conn.execute(
                "UPDATE pve_characters SET settings_json = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (json.dumps(settings, ensure_ascii=False), now, gid, uid),
            )
            return settings

    def record_captcha_pass(self, guild_id: int | str, user_id: int | str) -> None:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            self._ensure_character_locked(conn, gid, uid, now)
            conn.execute(
                "UPDATE pve_characters SET huyen_thiet = huyen_thiet + 1, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (now, gid, uid),
            )

    def record_captcha_fail(
        self, guild_id: int | str, user_id: int | str
    ) -> tuple[int, int, bool]:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            dur, strikes, alert_admin = compute_jail_penalty(
                int(char_row["jail_strikes"]),
                int(char_row["jail_strike_ts"]),
                now,
            )
            jail_until = now + dur
            conn.execute(
                """
                UPDATE pve_characters
                SET jail_until = ?, jail_strikes = ?, jail_strike_ts = ?, updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (jail_until, strikes, now, now, gid, uid),
            )
            return jail_until, strikes, alert_admin

    def get_combat_power_leaderboard(
        self, guild_id: int | str, limit: int = 10
    ) -> list[dict[str, Any]]:
        """Truy vấn read-only theo index `idx_pve_chars_power` (không giữ write lock & không N+1)."""
        gid = str(guild_id)
        lim = max(1, min(25, int(limit)))
        with self.eco_db._lock, self.eco_db._connect(write=False) as conn:
            rows = conn.execute(
                """
                SELECT pc.user_id, pc.school_id, pc.tower_floor, pc.combat_power,
                       COALESCE(uc.exp, 0) AS exp, COALESCE(uc.realm_idx, 0) AS realm_idx
                FROM pve_characters pc
                LEFT JOIN user_cultivation uc ON uc.guild_id = pc.guild_id AND uc.user_id = pc.user_id
                WHERE pc.guild_id = ? AND pc.school_id IS NOT NULL
                ORDER BY pc.combat_power DESC, pc.tower_floor DESC
                LIMIT ?
                """,
                (gid, lim),
            ).fetchall()
        board: list[dict[str, Any]] = []
        for r in rows:
            realm_idx = int(r["realm_idx"])
            prog = compute_level_progress(int(r["exp"]), realm_idx)
            board.append(
                {
                    "user_id": str(r["user_id"]),
                    "school_id": r["school_id"],
                    "level": prog.level,
                    "realm": get_realm_info(realm_idx),
                    "tower_floor": int(r["tower_floor"]),
                    "combat_power": int(r["combat_power"]),
                }
            )
        return board

    def get_cooldown_summary(
        self, guild_id: int | str, user_id: int | str
    ) -> dict[str, Any] | None:
        """Trả về thông tin Linh Lực & vé Hung Thú để hiển thị trong `/cooldowns` (hỗ trợ raid qua 00:00 VN & force-spawn)."""
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        base_tickets = _cfg_int("raid_tickets", 3)
        with self.eco_db._lock, self.eco_db._connect(write=False) as conn:
            char_row = conn.execute(
                "SELECT * FROM pve_characters WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
            if char_row is None or not char_row["school_id"]:
                return None
            st_max = _cfg_int("stamina_max", 120)
            regen_sec = _cfg_int("stamina_regen_sec", 180)
            cur, _, sec_full = compute_stamina(
                int(char_row["stamina"]),
                int(char_row["stamina_ts"]),
                now,
                stamina_max=st_max,
                regen_sec=regen_sec,
            )
            raid_row = conn.execute(
                """
                SELECT id, status, ends_at FROM pve_raids
                WHERE guild_id = ? AND status = 'active' AND hp > 0 AND ends_at > ?
                ORDER BY id DESC LIMIT 1
                """,
                (gid, now),
            ).fetchone()
            raid_tickets_left: int | None = None
            if raid_row is not None:
                hit_row = conn.execute(
                    "SELECT tickets_used, tickets_bought FROM pve_raid_hits WHERE raid_id = ? AND user_id = ?",
                    (int(raid_row["id"]), uid),
                ).fetchone()
                used = int(hit_row["tickets_used"]) if hit_row else 0
                bought = int(hit_row["tickets_bought"]) if hit_row else 0
                raid_tickets_left = max(0, base_tickets + bought - used)

        return {
            "stamina": cur,
            "stamina_max": st_max,
            "seconds_to_full": sec_full,
            "raid_active": raid_tickets_left is not None,
            "raid_tickets_left": raid_tickets_left,
        }

    # =========================================================================
    # INVENTORY & FORGE
    # =========================================================================

    def list_items(
        self,
        guild_id: int | str,
        user_id: int | str,
        *,
        slot: str | None = None,
        rarity: str | None = None,
    ) -> list[dict[str, Any]]:
        gid, uid = str(guild_id), str(user_id)
        clauses = ["guild_id = ?", "user_id = ?"]
        params: list[Any] = [gid, uid]
        if slot and slot in SLOT_IDS:
            clauses.append("slot = ?")
            params.append(slot)
        if rarity and rarity in RARITY_IDS:
            clauses.append("rarity = ?")
            params.append(rarity)

        sql = f"SELECT * FROM pve_items WHERE {' AND '.join(clauses)} ORDER BY equipped DESC, ilv DESC, enhance DESC, created_at DESC"
        with self.eco_db._lock, self.eco_db._connect(write=False) as conn:
            rows = conn.execute(sql, params).fetchall()
            items = [self._row_to_item(r) for r in rows]
        items.sort(
            key=lambda x: (
                1 if x["equipped"] else 0,
                RARITY_INDEX.get(x["rarity"], 0),
                x["ilv"],
                x["enhance"],
            ),
            reverse=True,
        )
        return items

    def get_item(
        self, guild_id: int | str, user_id: int | str, item_id_or_prefix: str
    ) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        with self.eco_db._lock, self.eco_db._connect(write=False) as conn:
            return self._resolve_item_locked(conn, gid, uid, item_id_or_prefix)

    def equip_item(
        self, guild_id: int | str, user_id: int | str, item_id_or_prefix: str
    ) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            item = self._resolve_item_locked(conn, gid, uid, item_id_or_prefix)
            slot = str(item["slot"])

            unequipped_offhand: dict[str, Any] | None = None
            if slot == "offhand":
                # Kiểm tra nếu đang cầm Chủ Khí Song Thủ thì tháo Chủ Khí hoặc báo lỗi rõ ràng
                cur_w = conn.execute(
                    "SELECT * FROM pve_items WHERE guild_id = ? AND user_id = ? AND slot = 'weapon' AND equipped = 1",
                    (gid, uid),
                ).fetchone()
                if cur_w is not None and is_two_handed_weapon(cur_w["base_type"]):
                    raise PveError(
                        "Bạn đang cầm vũ khí **Song Thủ** nên không thể trang bị Vũ Khí Phụ. "
                        "Hãy đổi sang Vũ Khí Chính 1 tay hoặc tháo Vũ Khí Chính trước."
                    )

            conn.execute(
                "UPDATE pve_items SET equipped = 0 WHERE guild_id = ? AND user_id = ? AND slot = ? AND equipped = 1",
                (gid, uid, slot),
            )
            if slot == "weapon" and is_two_handed_weapon(item["base_type"]):
                off_row = conn.execute(
                    "SELECT * FROM pve_items WHERE guild_id = ? AND user_id = ? AND slot = 'offhand' AND equipped = 1",
                    (gid, uid),
                ).fetchone()
                if off_row is not None:
                    unequipped_offhand = self._row_to_item(off_row)
                    conn.execute(
                        "UPDATE pve_items SET equipped = 0 WHERE id = ?",
                        (off_row["id"],),
                    )

            conn.execute(
                "UPDATE pve_items SET equipped = 1 WHERE id = ?", (item["id"],)
            )
            item["equipped"] = True
            stats, _, _, _ = self._compute_stats_and_sync_power_locked(
                conn, gid, uid, char_row, now
            )
            return {
                "equipped_item": item,
                "unequipped_offhand": unequipped_offhand,
                "stats": stats,
            }

    def unequip_slot(
        self, guild_id: int | str, user_id: int | str, slot: str
    ) -> dict[str, Any]:
        if slot not in SLOT_IDS:
            raise PveError("Vị trí trang bị không hợp lệ.")
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            row = conn.execute(
                "SELECT * FROM pve_items WHERE guild_id = ? AND user_id = ? AND slot = ? AND equipped = 1",
                (gid, uid, slot),
            ).fetchone()
            if row is None:
                raise PveError("Ô trang bị này hiện đang trống.")
            conn.execute("UPDATE pve_items SET equipped = 0 WHERE id = ?", (row["id"],))
            item = self._row_to_item(row)
            item["equipped"] = False
            stats, _, _, _ = self._compute_stats_and_sync_power_locked(
                conn, gid, uid, char_row, now
            )
            return {"unequipped_item": item, "stats": stats}

    def auto_equip_best(
        self,
        guild_id: int | str,
        user_id: int | str,
        *,
        priority: str = "combat_power",
    ) -> dict[str, Any]:
        """Tự động chọn và trang bị bộ Pháp Bảo mạnh nhất trong kho theo tiêu chí ưu tiên."""
        eff_prio = priority if priority in AUTO_EQUIP_PRIORITIES else "combat_power"
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            old_stats, prog, _, old_equipped = (
                self._compute_stats_and_sync_power_locked(conn, gid, uid, char_row, now)
            )
            rows = conn.execute(
                "SELECT * FROM pve_items WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchall()
            all_items = [self._row_to_item(r) for r in rows]
            if not all_items:
                raise PveError(
                    "Kho Pháp Bảo của bạn hiện đang trống, chưa có trang bị để tự động mặc."
                )

            selected_by_slot, _ = select_best_equipment(
                prog.level,
                char_row["school_id"],
                all_items,
                priority=eff_prio,
            )

            old_by_slot = {str(it["slot"]): it for it in old_equipped}
            changes: list[dict[str, Any]] = []
            for sl in SLOT_IDS:
                old_it = old_by_slot.get(sl)
                new_it = selected_by_slot.get(sl)
                old_id = str(old_it["id"]) if old_it else None
                new_id = str(new_it["id"]) if new_it else None
                if old_id != new_id:
                    changes.append({"slot": sl, "old_item": old_it, "new_item": new_it})

            if changes:
                conn.execute(
                    "UPDATE pve_items SET equipped = 0 WHERE guild_id = ? AND user_id = ? AND equipped = 1",
                    (gid, uid),
                )
                for it in selected_by_slot.values():
                    conn.execute(
                        "UPDATE pve_items SET equipped = 1 WHERE id = ?",
                        (str(it["id"]),),
                    )
                    it["equipped"] = True
                conn.execute(
                    "UPDATE pve_characters SET last_action_ts = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (now, now, gid, uid),
                )
                new_stats, _, _, new_equipped = (
                    self._compute_stats_and_sync_power_locked(
                        conn, gid, uid, char_row, now
                    )
                )
            else:
                new_stats = old_stats
                new_equipped = old_equipped

            return {
                "priority": eff_prio,
                "changed": bool(changes),
                "changes": changes,
                "equipped": new_equipped,
                "old_stats": old_stats,
                "stats": new_stats,
                "combat_power_delta": int(new_stats.combat_power)
                - int(old_stats.combat_power),
            }

    def toggle_lock_item(
        self, guild_id: int | str, user_id: int | str, item_id_or_prefix: str
    ) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            item = self._resolve_item_locked(conn, gid, uid, item_id_or_prefix)
            new_locked = 0 if item["locked"] else 1
            conn.execute(
                "UPDATE pve_items SET locked = ? WHERE id = ?", (new_locked, item["id"])
            )
            item["locked"] = bool(new_locked)
            return item

    def enhance_item(
        self,
        guild_id: int | str,
        user_id: int | str,
        item_id_or_prefix: str,
        *,
        use_thien_cong_phu: bool = False,
        use_ho_phu: bool = False,
        seed: int | None = None,
    ) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        rng = random.Random(
            seed if seed is not None else random.SystemRandom().getrandbits(64)
        )

        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            item = self._resolve_item_locked(conn, gid, uid, item_id_or_prefix)

            outcome = attempt_enhance(
                item,
                rng,
                use_thien_cong_phu=use_thien_cong_phu,
                use_ho_phu=use_ho_phu,
                cost_mult=_cfg_float("forge_cost_multiplier", 1.0),
            )
            if int(char_row["huyen_thiet"]) < outcome.stone_cost:
                raise PveError(
                    f"Không đủ Huyền Thiết: cần **{outcome.stone_cost}**, hiện có **{char_row['huyen_thiet']}**."
                )
            if outcome.ho_phu_consumed and int(char_row["ho_phu"]) <= 0:
                raise PveError(
                    "Bạn không có **Hộ Phù** (đổi bằng Điểm Cống Hiến ở `/pve conghien`)."
                )
            if use_thien_cong_phu:
                self._consume_shop_item_locked(conn, gid, uid, "pve_thien_cong_phu")

            bal_after = self._debit_sc_locked(
                conn,
                gid,
                uid,
                outcome.sc_cost,
                tx_type="pve_enhance",
                source=f"cuong_hoa:+{outcome.old_level}->+{outcome.new_level}",
                meta={"item_id": item["id"], "success": outcome.success},
                now=now,
            )

            ho_phu_delta = 1 if outcome.ho_phu_consumed else 0
            conn.execute(
                """
                UPDATE pve_characters
                SET huyen_thiet = huyen_thiet - ?, ho_phu = ho_phu - ?, last_action_ts = ?, updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (outcome.stone_cost, ho_phu_delta, now, now, gid, uid),
            )
            self._save_item_changes_locked(conn, outcome.item)
            self._advance_daily_quest_locked(conn, gid, uid, "enhance", 1, now)
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            self._compute_stats_and_sync_power_locked(conn, gid, uid, char_row, now)

            return {
                "outcome": outcome,
                "balance_after": bal_after,
                "huyen_thiet_after": int(char_row["huyen_thiet"]),
                "ho_phu_after": int(char_row["ho_phu"]),
            }

    def reroll_item(
        self,
        guild_id: int | str,
        user_id: int | str,
        item_id_or_prefix: str,
        affix_line_1based: int,
        mode: str,
        *,
        seed: int | None = None,
    ) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        rng = random.Random(
            seed if seed is not None else random.SystemRandom().getrandbits(64)
        )

        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            item = self._resolve_item_locked(conn, gid, uid, item_id_or_prefix)
            updated, sc_cost, dust_cost, old_aff, new_aff = execute_reroll(
                item,
                int(affix_line_1based) - 1,
                mode,
                rng,
                cost_mult=_cfg_float("forge_cost_multiplier", 1.0),
            )
            if int(char_row["linh_tran"]) < dust_cost:
                raise PveError(
                    f"Không đủ Linh Trần: cần **{dust_cost}**, hiện có **{char_row['linh_tran']}**."
                )
            bal_after = self._debit_sc_locked(
                conn,
                gid,
                uid,
                sc_cost,
                tx_type="pve_reroll",
                source=f"tay_luyen:{mode}",
                meta={"item_id": item["id"], "line": affix_line_1based},
                now=now,
            )
            conn.execute(
                "UPDATE pve_characters SET linh_tran = linh_tran - ?, last_action_ts = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (dust_cost, now, now, gid, uid),
            )
            self._save_item_changes_locked(conn, updated)
            self._advance_daily_quest_locked(conn, gid, uid, "reroll", 1, now)
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            self._compute_stats_and_sync_power_locked(conn, gid, uid, char_row, now)
            return {
                "item": updated,
                "sc_cost": sc_cost,
                "dust_cost": dust_cost,
                "old_affix": old_aff,
                "new_affix": new_aff,
                "balance_after": bal_after,
                "linh_tran_after": int(char_row["linh_tran"]),
            }

    def transfer_item(
        self,
        guild_id: int | str,
        user_id: int | str,
        src_id_or_prefix: str,
        dst_id_or_prefix: str,
    ) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            src = self._resolve_item_locked(conn, gid, uid, src_id_or_prefix)
            dst = self._resolve_item_locked(conn, gid, uid, dst_id_or_prefix)
            updated_dst, sc_cost, dust_cost, src_dust = execute_transfer(
                src, dst, cost_mult=_cfg_float("forge_cost_multiplier", 1.0)
            )

            if int(char_row["linh_tran"]) < dust_cost:
                raise PveError(
                    f"Không đủ Linh Trần: cần **{dust_cost}**, hiện có **{char_row['linh_tran']}**."
                )
            bal_after = self._debit_sc_locked(
                conn,
                gid,
                uid,
                sc_cost,
                tx_type="pve_transfer",
                source=f"ke_thua:+{updated_dst['enhance']}",
                meta={"src_id": src["id"], "dst_id": dst["id"]},
                now=now,
            )
            net_dust_delta = src_dust - dust_cost
            conn.execute(
                "UPDATE pve_characters SET linh_tran = linh_tran + ?, last_action_ts = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (net_dust_delta, now, now, gid, uid),
            )
            conn.execute("DELETE FROM pve_items WHERE id = ?", (src["id"],))
            self._save_item_changes_locked(conn, updated_dst)
            self._advance_daily_quest_locked(conn, gid, uid, "dismantle", 1, now)
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            self._compute_stats_and_sync_power_locked(conn, gid, uid, char_row, now)
            return {
                "src_item": src,
                "dst_item": updated_dst,
                "sc_cost": sc_cost,
                "dust_cost": dust_cost,
                "src_dust_refund": src_dust,
                "balance_after": bal_after,
                "linh_tran_after": int(char_row["linh_tran"]),
            }

    def dismantle_items(
        self,
        guild_id: int | str,
        user_id: int | str,
        *,
        item_id_or_prefix: str | None = None,
        max_rarity: str | None = None,
    ) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            self._ensure_character_locked(conn, gid, uid, now)
            targets: list[dict[str, Any]] = []
            if item_id_or_prefix:
                it = self._resolve_item_locked(conn, gid, uid, item_id_or_prefix)
                if it["equipped"]:
                    raise PveError("Không thể Luyện Hóa Pháp Bảo đang trang bị.")
                if it["locked"]:
                    raise PveError(
                        "Pháp Bảo đang bị khóa, hãy mở khóa trước khi Luyện Hóa."
                    )
                targets.append(it)
            elif max_rarity in RARITY_INDEX:
                cap_idx = RARITY_INDEX[max_rarity]
                rows = conn.execute(
                    "SELECT * FROM pve_items WHERE guild_id = ? AND user_id = ? AND equipped = 0 AND locked = 0",
                    (gid, uid),
                ).fetchall()
                for r in rows:
                    it = self._row_to_item(r)
                    if (
                        RARITY_INDEX.get(it["rarity"], 99) <= cap_idx
                        and not it.get("unique_id")
                        and not it.get("set_id")
                    ):
                        targets.append(it)
            else:
                raise PveError(
                    "Hãy chỉ định mã Pháp Bảo hoặc phẩm màu tối đa để Luyện Hóa."
                )

            if not targets:
                raise PveError(
                    "Không có Pháp Bảo nào phù hợp để Luyện Hóa (bỏ qua đồ đang mặc, đã khóa, Set & Unique)."
                )

            total_dust = 0
            total_stones = 0
            for it in targets:
                d, s = dismantle_yield(it)
                total_dust += d
                total_stones += s
                conn.execute("DELETE FROM pve_items WHERE id = ?", (it["id"],))

            conn.execute(
                """
                UPDATE pve_characters
                SET linh_tran = linh_tran + ?, huyen_thiet = huyen_thiet + ?, last_action_ts = ?, updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (total_dust, total_stones, now, now, gid, uid),
            )
            self._advance_daily_quest_locked(
                conn, gid, uid, "dismantle", len(targets), now
            )
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            return {
                "count": len(targets),
                "items": targets,
                "dust_gained": total_dust,
                "stones_refunded": total_stones,
                "linh_tran_after": int(char_row["linh_tran"]),
                "huyen_thiet_after": int(char_row["huyen_thiet"]),
            }

    def hoanhinh_item(
        self,
        guild_id: int | str,
        user_id: int | str,
        item_id_or_prefix: str,
        new_base_type: str,
        *,
        seed: int | None = None,
    ) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        rng = random.Random(
            seed if seed is not None else random.SystemRandom().getrandbits(64)
        )

        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            item = self._resolve_item_locked(conn, gid, uid, item_id_or_prefix)
            updated, sc_cost, dust_cost = execute_hoanhinh(
                item,
                new_base_type,
                rng,
                cost_mult=_cfg_float("forge_cost_multiplier", 1.0),
            )

            if int(char_row["linh_tran"]) < dust_cost:
                raise PveError(
                    f"Không đủ Linh Trần: cần **{dust_cost}**, hiện có **{char_row['linh_tran']}**."
                )
            bal_after = self._debit_sc_locked(
                conn,
                gid,
                uid,
                sc_cost,
                tx_type="pve_hoanhinh",
                source=f"hoan_hinh:{item['base_type']}->{new_base_type}",
                meta={"item_id": item["id"]},
                now=now,
            )
            conn.execute(
                "UPDATE pve_characters SET linh_tran = linh_tran - ?, last_action_ts = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (dust_cost, now, now, gid, uid),
            )
            # Nếu đang mặc Chủ Khí và đổi sang Song Thủ thì tự tháo Phụ Khí
            unequipped_offhand = None
            if (
                updated["equipped"]
                and updated["slot"] == "weapon"
                and is_two_handed_weapon(new_base_type)
            ):
                off_row = conn.execute(
                    "SELECT * FROM pve_items WHERE guild_id = ? AND user_id = ? AND slot = 'offhand' AND equipped = 1",
                    (gid, uid),
                ).fetchone()
                if off_row is not None:
                    unequipped_offhand = self._row_to_item(off_row)
                    conn.execute(
                        "UPDATE pve_items SET equipped = 0 WHERE id = ?",
                        (off_row["id"],),
                    )

            self._save_item_changes_locked(conn, updated)
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            self._compute_stats_and_sync_power_locked(conn, gid, uid, char_row, now)
            return {
                "old_item": item,
                "item": updated,
                "sc_cost": sc_cost,
                "dust_cost": dust_cost,
                "unequipped_offhand": unequipped_offhand,
                "balance_after": bal_after,
                "linh_tran_after": int(char_row["linh_tran"]),
            }

    def expand_inventory(
        self, guild_id: int | str, user_id: int | str
    ) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            cur_exp = int(char_row["inv_expansions"])
            sc_cost, added_slots = inventory_expansion_cost(
                cur_exp, cost_mult=_cfg_float("forge_cost_multiplier", 1.0)
            )
            bal_after = self._debit_sc_locked(
                conn,
                gid,
                uid,
                sc_cost,
                tx_type="pve_inventory",
                source=f"mo_rong_kho:{cur_exp + 1}",
                now=now,
            )
            new_cap = int(char_row["inv_cap"]) + added_slots
            conn.execute(
                "UPDATE pve_characters SET inv_cap = ?, inv_expansions = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (new_cap, cur_exp + 1, now, gid, uid),
            )
            return {
                "sc_cost": sc_cost,
                "added_slots": added_slots,
                "new_cap": new_cap,
                "balance_after": bal_after,
            }

    def craft_set_piece(
        self, guild_id: int | str, user_id: int | str, sid: str, slot: str
    ) -> dict[str, Any]:
        gd = get_game_data()
        recipe = gd.items_base["set_recipes"].get(sid)
        if not recipe or slot not in gd.sets_cfg["set_slots"]:
            raise PveError("Công thức hoặc ô trang bị không hợp lệ.")
        gid, uid, now = str(guild_id), str(user_id), int(time.time())
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char = self._ensure_character_locked(conn, gid, uid, now)
            _, prog, _, _ = self._compute_stats_and_sync_power_locked(
                conn, gid, uid, char, now
            )
            if not char["school_id"] or prog.level < recipe["level"]:
                raise PveError(f"Cần nhập môn và đạt cấp {recipe['level']}.")
            if (
                conn.execute(
                    "SELECT COUNT(*) FROM pve_items WHERE guild_id=? AND user_id=?",
                    (gid, uid),
                ).fetchone()[0]
                >= char["inv_cap"]
            ):
                raise PveError("Kho Pháp Bảo đã đầy.")
            cost = recipe["linh_van_thach"]
            if not conn.execute(
                "UPDATE pve_characters SET linh_van_thach=linh_van_thach-?,updated_at=? WHERE guild_id=? AND user_id=? AND linh_van_thach>=?",
                (cost, now, gid, uid, cost),
            ).rowcount:
                raise PveError(f"Cần {cost} Linh Văn Thạch.")
            item = generate_item(
                prog.level,
                gd.sets[sid]["rarity"],
                random.Random(f"{sid}:{slot}"),
                slot=slot,
                set_id=sid,
                now_ts=now,
            )
            self._insert_item_locked(conn, gid, uid, item, now)
            return item

    def craft_mythic(
        self,
        guild_id: int | str,
        user_id: int | str,
        unique_id: str,
        *,
        seed: int | None = None,
    ) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        rng = random.Random(
            seed if seed is not None else random.SystemRandom().getrandbits(64)
        )

        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            stats, prog, _, _ = self._compute_stats_and_sync_power_locked(
                conn, gid, uid, char_row, now
            )
            cur_count = int(
                conn.execute(
                    "SELECT COUNT(*) AS cnt FROM pve_items WHERE guild_id = ? AND user_id = ?",
                    (gid, uid),
                ).fetchone()["cnt"]
            )
            if cur_count >= int(char_row["inv_cap"]):
                raise PveError(
                    "Kho Pháp Bảo đang đầy, hãy dọn kho hoặc mở rộng kho trước khi Luyện Chế."
                )

            item, shard_cost = craft_mythic_item(unique_id, prog.level, rng, now_ts=now)
            if int(char_row["manh_thien_dao"]) < shard_cost:
                raise PveError(
                    f"Không đủ Mảnh Thiên Đạo: cần **{shard_cost}**, hiện có **{char_row['manh_thien_dao']}**."
                )
            conn.execute(
                "UPDATE pve_characters SET manh_thien_dao = manh_thien_dao - ?, last_action_ts = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (shard_cost, now, now, gid, uid),
            )
            self._insert_item_locked(conn, gid, uid, item, now)
            return {
                "item": item,
                "shard_cost": shard_cost,
                "shards_after": int(char_row["manh_thien_dao"]) - shard_cost,
                "player_level": stats.level,
            }

    @staticmethod
    def _parse_cleared_floors(char_row: sqlite3.Row) -> list[int]:
        try:
            return [int(x) for x in json.loads(char_row["cleared_json"] or "[]")]
        except Exception:
            return []

    def _require_endgame_forge_unlocked(self, char_row: sqlite3.Row) -> None:
        req_floor = int(
            (get_endgame_forge_config().get("unlock_requirement") or {}).get(
                "cleared_boss_floor", 50
            )
        )
        cleared = self._parse_cleared_floors(char_row)
        if req_floor not in cleared:
            raise PveError(
                f"Bạn cần vượt ải Yêu Vương **Tầng {req_floor}** để mở khóa tính năng Lò Rèn Cuối Trận."
            )

    def ascend_item_ilv(
        self,
        guild_id: int | str,
        user_id: int | str,
        item_id_or_prefix: str,
        *,
        target_ilv: int = 50,
    ) -> dict[str, Any]:
        """Tế Luyện Thăng Cấp iLv lên `target_ilv` (mặc định 50) nguyên tử (ACID)."""
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        cost_mult = _cfg_float("forge_cost_multiplier", 1.0)

        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            self._require_endgame_forge_unlocked(char_row)
            item = self._resolve_item_locked(conn, gid, uid, item_id_or_prefix)
            updated, costs = execute_ascend_ilv(
                item, target_ilv=target_ilv, cost_mult=cost_mult
            )

            sc_cost = int(costs["sc"])
            dust_cost = int(costs["linh_tran"])
            stone_cost = int(costs["huyen_thiet"])
            lvt_cost = int(costs["linh_van_thach"])

            if int(char_row["linh_tran"]) < dust_cost:
                raise PveError(
                    f"Không đủ Linh Trần: cần **{dust_cost}**, hiện có **{char_row['linh_tran']}**."
                )
            if int(char_row["huyen_thiet"]) < stone_cost:
                raise PveError(
                    f"Không đủ Huyền Thiết: cần **{stone_cost}**, hiện có **{char_row['huyen_thiet']}**."
                )
            if int(char_row["linh_van_thach"]) < lvt_cost:
                raise PveError(
                    f"Không đủ Linh Văn Thạch: cần **{lvt_cost}**, hiện có **{char_row['linh_van_thach']}**."
                )

            bal_after = self._debit_sc_locked(
                conn,
                gid,
                uid,
                sc_cost,
                tx_type="pve_ascend_ilv",
                source=f"te_luyen_ilv:{item['ilv']}->{updated['ilv']}",
                meta={
                    "item_id": item["id"],
                    "old_ilv": item["ilv"],
                    "new_ilv": updated["ilv"],
                },
                now=now,
            )
            conn.execute(
                """
                UPDATE pve_characters
                SET linh_tran = linh_tran - ?, huyen_thiet = huyen_thiet - ?, linh_van_thach = linh_van_thach - ?,
                    last_action_ts = ?, updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (dust_cost, stone_cost, lvt_cost, now, now, gid, uid),
            )
            self._save_item_changes_locked(conn, updated)
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            stats, _, _, _ = self._compute_stats_and_sync_power_locked(
                conn, gid, uid, char_row, now
            )
            return {
                "old_item": item,
                "item": updated,
                "old_ilv": int(item["ilv"]),
                "new_ilv": int(updated["ilv"]),
                "costs": costs,
                "sc_cost": sc_cost,
                "balance_after": bal_after,
                "huyen_thiet_after": int(char_row["huyen_thiet"]),
                "linh_tran_after": int(char_row["linh_tran"]),
                "linh_van_thach_after": int(char_row["linh_van_thach"]),
                "stats": stats,
            }

    def ascend_set_rarity(
        self,
        guild_id: int | str,
        user_id: int | str,
        item_id_or_prefix: str,
        *,
        seed: int | None = None,
    ) -> dict[str, Any]:
        """Thăng Phẩm mảnh Set từ Tím lên Cam (iLv 50, mở khóa dòng affix thứ 4 & +15) nguyên tử (ACID)."""
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        rng = random.Random(
            seed if seed is not None else random.SystemRandom().getrandbits(64)
        )
        cost_mult = _cfg_float("forge_cost_multiplier", 1.0)

        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            self._require_endgame_forge_unlocked(char_row)
            item = self._resolve_item_locked(conn, gid, uid, item_id_or_prefix)
            updated, costs, new_affix = execute_ascend_set_rarity(
                item, rng, cost_mult=cost_mult
            )

            sc_cost = int(costs["sc"])
            dust_cost = int(costs["linh_tran"])
            stone_cost = int(costs["huyen_thiet"])
            lvt_cost = int(costs["linh_van_thach"])
            shard_cost = int(costs["manh_thien_dao"])

            if int(char_row["linh_tran"]) < dust_cost:
                raise PveError(
                    f"Không đủ Linh Trần: cần **{dust_cost}**, hiện có **{char_row['linh_tran']}**."
                )
            if int(char_row["huyen_thiet"]) < stone_cost:
                raise PveError(
                    f"Không đủ Huyền Thiết: cần **{stone_cost}**, hiện có **{char_row['huyen_thiet']}**."
                )
            if int(char_row["linh_van_thach"]) < lvt_cost:
                raise PveError(
                    f"Không đủ Linh Văn Thạch: cần **{lvt_cost}**, hiện có **{char_row['linh_van_thach']}**."
                )
            if int(char_row["manh_thien_dao"]) < shard_cost:
                raise PveError(
                    f"Không đủ Mảnh Thiên Đạo: cần **{shard_cost}**, hiện có **{char_row['manh_thien_dao']}**."
                )

            bal_after = self._debit_sc_locked(
                conn,
                gid,
                uid,
                sc_cost,
                tx_type="pve_ascend_set",
                source=f"thang_pham_set:{item.get('set_id') or ''}",
                meta={"item_id": item["id"], "set_id": item.get("set_id")},
                now=now,
            )
            conn.execute(
                """
                UPDATE pve_characters
                SET linh_tran = linh_tran - ?, huyen_thiet = huyen_thiet - ?,
                    linh_van_thach = linh_van_thach - ?, manh_thien_dao = manh_thien_dao - ?,
                    last_action_ts = ?, updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (dust_cost, stone_cost, lvt_cost, shard_cost, now, now, gid, uid),
            )
            self._save_item_changes_locked(conn, updated)
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            stats, _, _, _ = self._compute_stats_and_sync_power_locked(
                conn, gid, uid, char_row, now
            )
            return {
                "old_item": item,
                "item": updated,
                "new_affix": new_affix,
                "costs": costs,
                "sc_cost": sc_cost,
                "balance_after": bal_after,
                "huyen_thiet_after": int(char_row["huyen_thiet"]),
                "linh_tran_after": int(char_row["linh_tran"]),
                "linh_van_thach_after": int(char_row["linh_van_thach"]),
                "manh_thien_dao_after": int(char_row["manh_thien_dao"]),
                "stats": stats,
            }

    def engrave_item(
        self,
        guild_id: int | str,
        user_id: int | str,
        item_id_or_prefix: str,
        mode: str = "khac_moi",
        *,
        seed: int | None = None,
    ) -> dict[str, Any]:
        """Khắc Linh Văn Mới (`khac_moi`) hoặc Mài Giũa Chỉ Số Linh Văn (`mai_van`) nguyên tử (ACID)."""
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        rng = random.Random(
            seed if seed is not None else random.SystemRandom().getrandbits(64)
        )
        cost_mult = _cfg_float("forge_cost_multiplier", 1.0)

        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            self._require_endgame_forge_unlocked(char_row)
            item = self._resolve_item_locked(conn, gid, uid, item_id_or_prefix)
            updated, costs, old_engraving, new_engraving = execute_engrave(
                item, mode, rng, cost_mult=cost_mult
            )

            sc_cost = int(costs["sc"])
            dust_cost = int(costs["linh_tran"])
            lvt_cost = int(costs["linh_van_thach"])

            if int(char_row["linh_tran"]) < dust_cost:
                raise PveError(
                    f"Không đủ Linh Trần: cần **{dust_cost}**, hiện có **{char_row['linh_tran']}**."
                )
            if int(char_row["linh_van_thach"]) < lvt_cost:
                raise PveError(
                    f"Không đủ Linh Văn Thạch: cần **{lvt_cost}**, hiện có **{char_row['linh_van_thach']}**."
                )

            bal_after = self._debit_sc_locked(
                conn,
                gid,
                uid,
                sc_cost,
                tx_type="pve_engrave",
                source=f"khac_linh:{mode}",
                meta={
                    "item_id": item["id"],
                    "mode": mode,
                    "engraving_id": new_engraving["id"],
                },
                now=now,
            )
            conn.execute(
                """
                UPDATE pve_characters
                SET linh_tran = linh_tran - ?, linh_van_thach = linh_van_thach - ?,
                    last_action_ts = ?, updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (dust_cost, lvt_cost, now, now, gid, uid),
            )
            self._save_item_changes_locked(conn, updated)
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            stats, _, _, _ = self._compute_stats_and_sync_power_locked(
                conn, gid, uid, char_row, now
            )
            return {
                "old_item": item,
                "item": updated,
                "mode": mode,
                "old_engraving": old_engraving,
                "new_engraving": new_engraving,
                "costs": costs,
                "sc_cost": sc_cost,
                "balance_after": bal_after,
                "linh_tran_after": int(char_row["linh_tran"]),
                "linh_van_thach_after": int(char_row["linh_van_thach"]),
                "stats": stats,
            }

    def refine_mythic_item(
        self,
        guild_id: int | str,
        user_id: int | str,
        item_id_or_prefix: str,
        sacrifice_item_id: str | None = None,
        *,
        expected_refine_level: int | None = None,
    ) -> dict[str, Any]:
        """Tinh Luyện Pháp Bảo Đỏ (+1 bậc, R1→R5) bằng Mảnh Thiên Đạo hoặc dung hợp Pháp Bảo Đỏ trùng."""
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        cost_mult = _cfg_float("forge_cost_multiplier", 1.0)

        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            item = self._resolve_item_locked(conn, gid, uid, item_id_or_prefix)
            if (
                expected_refine_level is not None
                and int(item["refine_level"]) != expected_refine_level
            ):
                raise PveError(
                    "Bậc Tinh Luyện đã thay đổi. Hãy mở lại Lò Rèn để xem chi phí mới."
                )
            sacrifice_item = (
                self._resolve_item_locked(conn, gid, uid, sacrifice_item_id)
                if sacrifice_item_id
                else None
            )
            updated, costs = execute_refine_mythic(
                item, sacrifice_item=sacrifice_item, cost_mult=cost_mult
            )

            sc_cost = int(costs["sc"])
            dust_cost = int(costs["linh_tran"])
            shard_cost = int(costs["manh_thien_dao"])

            if int(char_row["linh_tran"]) < dust_cost:
                raise PveError(
                    f"Không đủ Linh Trần: cần **{dust_cost}**, hiện có **{char_row['linh_tran']}**."
                )
            if shard_cost > 0 and int(char_row["manh_thien_dao"]) < shard_cost:
                raise PveError(
                    f"Không đủ Mảnh Thiên Đạo: cần **{shard_cost}**, hiện có **{char_row['manh_thien_dao']}**."
                )

            bal_after = self._debit_sc_locked(
                conn,
                gid,
                uid,
                sc_cost,
                tx_type="pve_refine_mythic",
                source=f"tinh_luyen:{item.get('unique_id') or ''}:R{int(updated['refine_level']) + 1}",
                meta={
                    "item_id": item["id"],
                    "unique_id": item.get("unique_id"),
                    "refine_level": updated["refine_level"],
                    "sacrifice_item_id": sacrifice_item["id"]
                    if sacrifice_item
                    else None,
                },
                now=now,
            )
            conn.execute(
                """
                UPDATE pve_characters
                SET linh_tran = linh_tran - ?, manh_thien_dao = manh_thien_dao - ?,
                    last_action_ts = ?, updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (dust_cost, shard_cost, now, now, gid, uid),
            )
            if sacrifice_item is not None:
                cur = conn.execute(
                    "DELETE FROM pve_items WHERE id = ? AND guild_id = ? AND user_id = ? AND equipped = 0 AND locked = 0",
                    (sacrifice_item["id"], gid, uid),
                )
                if cur.rowcount != 1:
                    raise PveError(
                        "Pháp Bảo dung hợp không hợp lệ hoặc đã bị thay đổi."
                    )
            self._save_item_changes_locked(conn, updated)
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            stats, _, _, _ = self._compute_stats_and_sync_power_locked(
                conn, gid, uid, char_row, now
            )
            return {
                "old_item": item,
                "item": updated,
                "old_refine_level": int(item.get("refine_level", 0)),
                "new_refine_level": int(updated.get("refine_level", 0)),
                "used_duplicate": sacrifice_item is not None,
                "sacrificed_item": sacrifice_item,
                "costs": costs,
                "sc_cost": sc_cost,
                "balance_after": bal_after,
                "linh_tran_after": int(char_row["linh_tran"]),
                "manh_thien_dao_after": int(char_row["manh_thien_dao"]),
                "stats": stats,
            }

    # =========================================================================
    # HUNT (/pve sanyeu)
    # =========================================================================

    def execute_hunt_batch(
        self,
        guild_id: int | str,
        user_id: int | str,
        *,
        floor: int | None = None,
        runs: int = 1,
        player_name: str = "Tu Sĩ",
        raid_channel_id: int | str | None = None,
        seed: int | None = None,
    ) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        req_runs = max(1, min(5, int(runs)))
        hunt_cost = _cfg_int("hunt_cost", 5)
        refund_pct_int = _cfg_int("loss_stamina_refund_pct", 50)
        loss_refund = min(hunt_cost, round(hunt_cost * (refund_pct_int / 100.0)))
        rng = random.Random(
            seed if seed is not None else random.SystemRandom().getrandbits(64)
        )

        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            if not char_row["school_id"]:
                raise PveError(
                    "Bạn chưa chọn Lưu Phái. Hãy dùng `/pve nhanvat` để nhập môn trước!"
                )

            stamina, stamina_ts, _ = self._sync_stamina_locked(
                conn, gid, uid, char_row, now
            )
            if stamina < hunt_cost:
                raise PveError(
                    f"Không đủ Linh Lực để Săn Yêu (cần **{hunt_cost}**, hiện có **{stamina}**)."
                )

            max_f = int(char_row["tower_floor"])
            target_f = int(floor) if floor is not None else max_f
            if not can_access_floor(target_f, max_f):
                raise PveError(
                    f"Bạn chưa mở Tầng {target_f} (tầng cao nhất hiện tại: **{max_f}**)."
                )

            stats, _, _, _ = self._compute_stats_and_sync_power_locked(
                conn, gid, uid, char_row, now
            )
            try:
                cleared = [int(x) for x in json.loads(char_row["cleared_json"] or "[]")]
            except Exception:
                cleared = []

            encounters: list[dict[str, Any]] = []
            hunt_rewards: list[int] = []
            raw_tuvi_total = 0
            stones_total = 0
            dropped_raw: list[dict[str, Any]] = []
            wins = 0
            stamina_spent = 0
            refund_chance = self.eco_db._path_effects_locked(conn, gid, uid).get(
                "chung_mat", 0
            )
            refund_rng = random.SystemRandom()
            last_hp_pct = 100.0
            cur_pity = int(char_row["cam_pity"])

            for _ in range(req_runs):
                if stamina - stamina_spent < hunt_cost:
                    break
                stamina_spent += hunt_cost
                battle_stats = (
                    stats
                    if encounters
                    else self._battle_buff_locked(conn, gid, uid, stats)
                )
                b_state, is_elite = build_monster_battle(
                    battle_stats, target_f, rng, player_name=player_name
                )
                run_auto_battle(b_state, rng)
                won = b_state.status == "won"
                last_hp_pct = round(
                    (b_state.player.cur_hp / max(1, b_state.player.max_hp)) * 100.0, 1
                )

                if won:
                    wins += 1
                    loot = roll_hunt_loot(
                        target_f,
                        rng,
                        is_elite=is_elite,
                        school_id=char_row["school_id"],
                        mf_pct=stats.mf,
                        cam_pity=cur_pity,
                        now_ts=now,
                    )
                    cur_pity = loot.cam_pity_after
                    hunt_rewards.append(loot.raw_sc)
                    raw_tuvi_total += loot.raw_tuvi
                    stones_total += loot.huyen_thiet
                    dropped_raw.extend(loot.items)
                if refund_chance and refund_rng.randrange(100) < refund_chance:
                    stamina_spent -= hunt_cost
                elif not won:
                    stamina_spent -= loss_refund

                encounters.append(
                    {
                        "monster_name": b_state.enemy.name,
                        "is_elite": is_elite,
                        "won": won,
                        "turns": b_state.player_turn,
                        "hp_pct": last_hp_pct,
                    }
                )

            self.eco_db._add_equipped_pet_exp_locked(
                conn, gid, uid, 5 * len(encounters), now
            )
            new_stamina = max(0, stamina - stamina_spent)
            st_max = _cfg_int("stamina_max", 120)
            new_stamina_ts = (
                now if (stamina >= st_max and new_stamina < st_max) else stamina_ts
            )

            new_floor, new_floor_wins, unlocked_next = (
                compute_tower_progress_after_hunt(
                    target_f,
                    wins,
                    max_f,
                    int(char_row["floor_wins"]),
                    cleared,
                )
            )

            hunt_meta = {"floor": target_f, "wins": wins, "runs": len(encounters)}
            final_sc, bal_after = self._credit_sc_locked(
                conn,
                gid,
                uid,
                hunt_rewards,
                reward_pct=stats.reward_pct,
                sc_bonus_pct=stats.sc_bonus_pct,
                tx_type="pve_reward",
                source=f"san_yeu:tang_{target_f}:x{len(encounters)}",
                meta=hunt_meta,
                now=now,
            )
            final_tuvi, new_exp, realm_idx = self._add_pve_tuvi_locked(
                conn,
                gid,
                uid,
                raw_tuvi_total,
                reward_pct=stats.reward_pct,
                now=now,
            )
            kept_items, dismantled_items, dust_from_auto = (
                self._store_or_autodismantle_items_locked(
                    conn, gid, uid, char_row, dropped_raw, now
                )
            )

            conn.execute(
                """
                UPDATE pve_characters
                SET stamina = ?, stamina_ts = ?, huyen_thiet = huyen_thiet + ?,
                    tower_floor = ?, floor_wins = ?, cam_pity = ?, last_action_ts = ?, updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (
                    new_stamina,
                    new_stamina_ts,
                    stones_total,
                    new_floor,
                    new_floor_wins,
                    cur_pity,
                    now,
                    now,
                    gid,
                    uid,
                ),
            )
            if wins > 0:
                self._advance_daily_quest_locked(conn, gid, uid, "hunt_wins", wins, now)

            spawned_raid = self._try_spawn_hunt_raid_locked(
                conn,
                gid,
                channel_id=raid_channel_id,
                now=now,
                rng=rng,
                attempts=len(encounters),
                chance=_cfg_float("hunt_raid_spawn_chance", 0.5),
            )

            new_prog = compute_level_progress(new_exp, realm_idx)
            return {
                "floor": target_f,
                "runs_executed": len(encounters),
                "daily_hunt_wins": hunt_meta["daily_hunt_wins"],
                "wins": wins,
                "encounters": encounters,
                "last_hp_pct": last_hp_pct,
                "stamina_spent": stamina_spent,
                "stamina_after": new_stamina,
                "refund_pct": refund_pct_int,
                "sc_gained": final_sc,
                "balance_after": bal_after,
                "tuvi_gained": final_tuvi,
                "level_after": new_prog.level,
                "stones_gained": stones_total,
                "kept_items": kept_items,
                "auto_dismantled": dismantled_items,
                "auto_dust": dust_from_auto,
                "unlocked_next_floor": unlocked_next,
                "new_tower_floor": new_floor,
                "boss_gate_pending": is_boss_floor(target_f)
                and target_f not in cleared,
                "spawned_raid": spawned_raid,
            }

    # =========================================================================
    # BOSS SESSIONS (/pve khieuchien)
    # =========================================================================

    def _is_auto_use_items_enabled_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        char_row: sqlite3.Row | None = None,
    ) -> bool:
        row = char_row
        if row is None:
            row = conn.execute(
                "SELECT settings_json FROM pve_characters WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
        if row is None:
            return DEFAULT_CHARACTER_SETTINGS.get("auto_use_items", "on") == "on"
        try:
            settings = {
                **DEFAULT_CHARACTER_SETTINGS,
                **json.loads(row["settings_json"] or "{}"),
            }
        except Exception:
            settings = dict(DEFAULT_CHARACTER_SETTINGS)
        return str(settings.get("auto_use_items", "on")) == "on"

    def get_active_boss_session(
        self, guild_id: int | str, user_id: int | str
    ) -> dict[str, Any] | None:
        gid, uid = str(guild_id), str(user_id)
        with self.eco_db._lock, self.eco_db._connect(write=False) as conn:
            row = conn.execute(
                """
                SELECT * FROM pve_boss_sessions
                WHERE guild_id = ? AND user_id = ? AND status = 'active'
                ORDER BY created_at DESC LIMIT 1
                """,
                (gid, uid),
            ).fetchone()
            if row is None:
                return None
            dai_hoan_qty = self._count_shop_item_locked(
                conn, gid, uid, "pve_dai_hoan_dan"
            )
            auto_use_items = self._is_auto_use_items_enabled_locked(conn, gid, uid)
            return self._format_boss_session_row(
                row, dai_hoan_qty, auto_use_items=auto_use_items
            )

    @staticmethod
    def _format_boss_session_row(
        row: sqlite3.Row,
        dai_hoan_qty: int = 0,
        *,
        auto_use_items: bool = True,
    ) -> dict[str, Any]:
        st = BattleState.from_dict(json.loads(row["state_json"]))
        stamina_cost = (
            int(row["stamina_cost"]) if "stamina_cost" in set(row.keys()) else 0
        )
        return {
            "id": str(row["id"]),
            "guild_id": str(row["guild_id"]),
            "user_id": str(row["user_id"]),
            "floor": int(row["floor"]),
            "boss_id": str(row["boss_id"]),
            "state": st,
            "seed": int(row["seed"]),
            "turn": int(row["turn"]),
            "status": str(row["status"]),
            "stamina_cost": stamina_cost,
            "message_id": row["message_id"],
            "channel_id": row["channel_id"],
            "created_at": int(row["created_at"]),
            "updated_at": int(row["updated_at"]),
            "shop_dai_hoan_dan": dai_hoan_qty,
            "auto_use_items": bool(auto_use_items),
        }

    def start_or_resume_boss_session(
        self,
        guild_id: int | str,
        user_id: int | str,
        *,
        floor: int | None = None,
        player_name: str = "Tu Sĩ",
        seed: int | None = None,
    ) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        boss_cost = _cfg_int("boss_cost", 20)
        gd = get_game_data()

        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            existing = conn.execute(
                """
                SELECT * FROM pve_boss_sessions
                WHERE guild_id = ? AND user_id = ? AND status = 'active'
                ORDER BY created_at DESC LIMIT 1
                """,
                (gid, uid),
            ).fetchone()
            if existing is not None:
                dai_qty = self._count_shop_item_locked(
                    conn, gid, uid, "pve_dai_hoan_dan"
                )
                auto_use_items = self._is_auto_use_items_enabled_locked(conn, gid, uid)
                sess = self._format_boss_session_row(
                    existing, dai_qty, auto_use_items=auto_use_items
                )
                sess["resumed"] = True
                return sess

            char_row = self._ensure_character_locked(conn, gid, uid, now)
            auto_use_items = self._is_auto_use_items_enabled_locked(
                conn, gid, uid, char_row
            )
            if not char_row["school_id"]:
                raise PveError(
                    "Bạn chưa chọn Lưu Phái. Hãy dùng `/pve nhanvat` để nhập môn trước!"
                )

            max_f = int(char_row["tower_floor"])
            if floor is not None:
                target_f = int(floor)
            else:
                # Mặc định chọn tầng boss gần nhất đã mở
                boss_floors = sorted(gd.bosses_by_floor.keys())
                accessible_bosses = [bf for bf in boss_floors if bf <= max_f]
                if not accessible_bosses:
                    raise PveError(
                        "Bạn cần mở đến tối thiểu **Tầng 5** để Khiêu Chiến Yêu Vương."
                    )
                target_f = accessible_bosses[-1]

            if not is_boss_floor(target_f):
                raise PveError(
                    f"Tầng {target_f} không có Yêu Vương (boss ở các tầng 5, 10, 15, ..., 50)."
                )
            if not can_access_floor(target_f, max_f):
                raise PveError(
                    f"Bạn chưa mở tới Tầng {target_f} (hiện ở Tầng **{max_f}**)."
                )

            stamina, stamina_ts, _ = self._sync_stamina_locked(
                conn, gid, uid, char_row, now
            )
            if stamina < boss_cost:
                raise PveError(
                    f"Không đủ Linh Lực để Khiêu Chiến (cần **{boss_cost}**, hiện có **{stamina}**)."
                )

            st_max = _cfg_int("stamina_max", 120)
            if self.eco_db._refund_action_locked(conn, gid, uid):
                boss_cost = 0
            new_stamina = stamina - boss_cost
            new_ts = now if (stamina >= st_max and new_stamina < st_max) else stamina_ts
            conn.execute(
                "UPDATE pve_characters SET stamina = ?, stamina_ts = ?, last_action_ts = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (new_stamina, new_ts, now, now, gid, uid),
            )

            stats, _, _, _ = self._compute_stats_and_sync_power_locked(
                conn, gid, uid, char_row, now
            )
            eff_seed = int(
                seed if seed is not None else random.SystemRandom().getrandbits(31)
            )
            rng = random.Random(eff_seed)

            stats = self._battle_buff_locked(conn, gid, uid, stats)
            b_state = build_boss_battle(
                stats, target_f, player_name=player_name, enable_mechanics=True
            )
            advance_until_player_turn(b_state, rng)

            sess_id = uuid.uuid4().hex[:12]
            bcfg = gd.bosses_by_floor[target_f]
            conn.execute(
                """
                INSERT INTO pve_boss_sessions (
                    id, guild_id, user_id, floor, boss_id, state_json, seed, turn, status, stamina_cost, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sess_id,
                    gid,
                    uid,
                    target_f,
                    str(bcfg["id"]),
                    json.dumps(b_state.to_dict(), ensure_ascii=False),
                    eff_seed,
                    b_state.player_turn,
                    b_state.status,
                    boss_cost,
                    now,
                    now,
                ),
            )
            dai_qty = self._count_shop_item_locked(conn, gid, uid, "pve_dai_hoan_dan")
            settlement = None
            if b_state.status != "active":
                settlement = self._finalize_boss_session_locked(
                    conn,
                    gid,
                    uid,
                    sess_id,
                    b_state,
                    target_f,
                    eff_seed,
                    now,
                    stamina_cost=boss_cost,
                )

            return {
                "id": sess_id,
                "guild_id": gid,
                "user_id": uid,
                "floor": target_f,
                "boss_id": str(bcfg["id"]),
                "state": b_state,
                "seed": eff_seed,
                "turn": b_state.player_turn,
                "status": b_state.status,
                "stamina_cost": boss_cost,
                "spawned_raid": self._try_spawn_hunt_raid_locked(
                    conn,
                    gid,
                    channel_id=None,
                    now=now,
                    attempts=1,
                    chance=_cfg_float("boss_raid_spawn_chance", 2.0),
                    rng=random.Random(f"raid:{eff_seed}"),
                ),
                "resumed": False,
                "shop_dai_hoan_dan": dai_qty,
                "auto_use_items": auto_use_items,
                "settlement": settlement,
            }

    def bind_boss_session_message(
        self, session_id: str, channel_id: int | str, message_id: int | str
    ) -> None:
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            conn.execute(
                "UPDATE pve_boss_sessions SET channel_id = ?, message_id = ? WHERE id = ?",
                (str(channel_id), str(message_id), str(session_id)),
            )

    def _finalize_boss_session_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        session_id: str,
        state: BattleState,
        boss_floor: int,
        seed: int,
        now: int,
        *,
        stamina_cost: int | None = None,
    ) -> dict[str, Any]:
        """Chốt phần thưởng hoặc hoàn Linh Lực theo chi phí thực tế của phiên khi trận boss kết thúc."""
        char_row = self._ensure_character_locked(conn, gid, uid, now)
        paid_cost = (
            int(stamina_cost) if stamina_cost is not None else _cfg_int("boss_cost", 20)
        )
        refund_pct_int = _cfg_int("loss_stamina_refund_pct", 50)
        self.eco_db._add_equipped_pet_exp_locked(conn, gid, uid, 15, now)

        if state.status != "won":
            refund = min(paid_cost, round(paid_cost * (refund_pct_int / 100.0)))
            cur_st, new_ts, _ = self._sync_stamina_locked(conn, gid, uid, char_row, now)
            conn.execute(
                "UPDATE pve_characters SET stamina = ?, stamina_ts = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (cur_st + refund, new_ts, now, gid, uid),
            )
            return {
                "won": False,
                "status": state.status,
                "stamina_cost": paid_cost,
                "stamina_refunded": refund,
                "refund_pct": refund_pct_int,
            }

        stats, prog, _, _ = self._compute_stats_and_sync_power_locked(
            conn, gid, uid, char_row, now
        )
        try:
            cleared = [int(x) for x in json.loads(char_row["cleared_json"] or "[]")]
        except Exception:
            cleared = []

        conn.execute(
            "UPDATE user_cultivation SET realm_stones=realm_stones+1 WHERE guild_id=? AND user_id=?",
            (gid, uid),
        )
        if boss_floor == 50 and config.is_feature_enabled("stories", True):
            self.eco_db._try_unlock_story_locked(
                conn, gid, uid, "star_abyss", 1, self.eco_db._story_cfg(), now
            )
        new_floor, new_wins, new_cleared, first_clear, unlocked_next = (
            compute_tower_progress_after_boss(
                boss_floor,
                int(char_row["tower_floor"]),
                int(char_row["floor_wins"]),
                cleared,
            )
        )

        loot_rng = random.Random(seed ^ 0x5A5A5A5A ^ (state.player_turn * 131))
        loot: LootOutcome = roll_boss_loot(
            boss_floor,
            loot_rng,
            first_clear=first_clear,
            school_id=char_row["school_id"],
            mf_pct=stats.mf,
            cam_pity=int(char_row["cam_pity"]),
            player_level=prog.level,
            now_ts=now,
        )

        final_sc, bal_after = self._credit_sc_locked(
            conn,
            gid,
            uid,
            loot.raw_sc,
            reward_pct=stats.reward_pct,
            sc_bonus_pct=stats.sc_bonus_pct,
            tx_type="pve_reward",
            source=f"khieu_chien:tang_{boss_floor}",
            meta={
                "session_id": session_id,
                "floor": boss_floor,
                "first_clear": first_clear,
            },
            now=now,
        )
        final_tuvi, _, _ = self._add_pve_tuvi_locked(
            conn,
            gid,
            uid,
            loot.raw_tuvi,
            reward_pct=stats.reward_pct,
            now=now,
        )
        kept_items, dismantled_items, auto_dust = (
            self._store_or_autodismantle_items_locked(
                conn, gid, uid, char_row, loot.items, now
            )
        )

        conn.execute(
            """
            UPDATE pve_characters
            SET huyen_thiet = huyen_thiet + ?, manh_thien_dao = manh_thien_dao + ?,
                tower_floor = ?, floor_wins = ?, cleared_json = ?, cam_pity = ?,
                last_action_ts = ?, updated_at = ?
            WHERE guild_id = ? AND user_id = ?
            """,
            (
                loot.huyen_thiet,
                loot.manh_thien_dao,
                new_floor,
                new_wins,
                json.dumps(new_cleared),
                loot.cam_pity_after,
                now,
                now,
                gid,
                uid,
            ),
        )
        self._advance_daily_quest_locked(conn, gid, uid, "boss_wins", 1, now)
        return {
            "won": True,
            "status": "won",
            "first_clear": first_clear,
            "unlocked_next_floor": unlocked_next,
            "new_tower_floor": new_floor,
            "sc_gained": final_sc,
            "balance_after": bal_after,
            "tuvi_gained": final_tuvi,
            "stones_gained": loot.huyen_thiet,
            "realm_stones_gained": 1,
            "shards_gained": loot.manh_thien_dao,
            "kept_items": kept_items,
            "auto_dismantled": dismantled_items,
            "auto_dust": auto_dust,
            "cam_pity_after": loot.cam_pity_after,
            "pity_triggered": loot.pity_triggered,
        }

    def step_boss_session(
        self,
        guild_id: int | str,
        user_id: int | str,
        session_id: str,
        expected_turn: int | None,
        action: str,
        *,
        talisman: str | None = None,
    ) -> dict[str, Any]:
        """Thực thi 1 bước hành động trong trận boss theo lượt (idempotent theo `session_id` + `turn`)."""
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())

        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            row = conn.execute(
                "SELECT * FROM pve_boss_sessions WHERE id = ? AND guild_id = ? AND user_id = ?",
                (str(session_id), gid, uid),
            ).fetchone()
            if row is None:
                raise PveError("Không tìm thấy phiên Khiêu Chiến này.")
            if row["status"] != "active":
                raise PveError("Trận Khiêu Chiến này đã kết thúc rồi.")
            if expected_turn is not None and int(row["turn"]) != int(expected_turn):
                raise PveError(
                    "Nút bấm thuộc về lượt cũ — hãy dùng bảng điều khiển mới nhất."
                )

            state = BattleState.from_dict(json.loads(row["state_json"]))
            seed = int(row["seed"])
            rng = random.Random(seed + int(row["turn"]) * 7919)

            auto_use_items = self._is_auto_use_items_enabled_locked(conn, gid, uid)
            dai_qty_before = self._count_shop_item_locked(
                conn, gid, uid, "pve_dai_hoan_dan"
            )
            can_auto_big = (
                auto_use_items
                and (dai_qty_before > 0)
                and (not state.player.big_potion_used)
            )
            big_used_before = state.player.big_potion_used

            if action == "big_potion":
                if state.player.big_potion_used:
                    raise PveError("Mỗi trận chỉ được dùng tối đa 1 viên Đại Hoàn Đan.")
                self._consume_shop_item_locked(conn, gid, uid, "pve_dai_hoan_dan")
                execute_player_action(
                    state, action, rng, talisman=talisman, auto_advance=True
                )
            elif action == "auto":
                run_auto_battle(state, rng, allow_big_potion=can_auto_big)
                if (not big_used_before) and state.player.big_potion_used:
                    self._consume_shop_item_locked(conn, gid, uid, "pve_dai_hoan_dan")
            elif action == "auto_step":
                ai_act, ai_param = choose_ai_action(
                    state, allow_big_potion=can_auto_big
                )
                if ai_act == "big_potion":
                    self._consume_shop_item_locked(conn, gid, uid, "pve_dai_hoan_dan")
                execute_player_action(
                    state, ai_act, rng, talisman=ai_param, auto_advance=True
                )
            else:
                execute_player_action(
                    state, action, rng, talisman=talisman, auto_advance=True
                )

            cur = conn.execute(
                """
                UPDATE pve_boss_sessions
                SET state_json = ?, turn = ?, status = ?, updated_at = ?
                WHERE id = ? AND status = 'active'
                """,
                (
                    json.dumps(state.to_dict(), ensure_ascii=False),
                    state.player_turn,
                    state.status,
                    now,
                    str(session_id),
                ),
            )
            if cur.rowcount != 1:
                raise PveError("Phiên Khiêu Chiến đã được xử lý ở thao tác khác.")

            settlement = None
            if state.status != "active":
                paid_cost = (
                    int(row["stamina_cost"]) if "stamina_cost" in set(row.keys()) else 0
                )
                settlement = self._finalize_boss_session_locked(
                    conn,
                    gid,
                    uid,
                    str(session_id),
                    state,
                    int(row["floor"]),
                    seed,
                    now,
                    stamina_cost=paid_cost,
                )
            dai_qty = self._count_shop_item_locked(conn, gid, uid, "pve_dai_hoan_dan")
            return {
                "id": str(session_id),
                "floor": int(row["floor"]),
                "boss_id": str(row["boss_id"]),
                "state": state,
                "turn": state.player_turn,
                "status": state.status,
                "shop_dai_hoan_dan": dai_qty,
                "auto_use_items": auto_use_items,
                "auto_used_big_potion": (not big_used_before)
                and state.player.big_potion_used
                and action in ("auto", "auto_step"),
                "settlement": settlement,
            }

    # =========================================================================
    # TÂM MA VỰC — ENDLESS TẦNG 51→∞ (/pve vuc)
    # =========================================================================

    @staticmethod
    def _format_abyss_session_row(
        row: sqlite3.Row,
        dai_hoan_qty: int = 0,
        *,
        auto_use_items: bool = True,
    ) -> dict[str, Any]:
        st = BattleState.from_dict(json.loads(row["state_json"]))
        try:
            affixes = [str(x) for x in json.loads(row["affixes_json"] or "[]")]
        except Exception:
            affixes = list(st.abyss_affixes)
        stamina_cost = (
            int(row["stamina_cost"]) if "stamina_cost" in set(row.keys()) else 0
        )
        return {
            "id": str(row["id"]),
            "guild_id": str(row["guild_id"]),
            "user_id": str(row["user_id"]),
            "floor": int(row["floor"]),
            "season_id": str(row["season_id"]),
            "affixes": affixes,
            "state": st,
            "seed": int(row["seed"]),
            "turn": int(row["turn"]),
            "status": str(row["status"]),
            "stamina_cost": stamina_cost,
            "message_id": row["message_id"],
            "channel_id": row["channel_id"],
            "created_at": int(row["created_at"]),
            "updated_at": int(row["updated_at"]),
            "shop_dai_hoan_dan": dai_hoan_qty,
            "auto_use_items": bool(auto_use_items),
        }

    @staticmethod
    def _get_abyss_progress_locked(
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        season_id: str,
    ) -> tuple[int, list[int], int, int]:
        row = conn.execute(
            """
            SELECT highest_floor, claimed_milestones_json, clears_count, updated_at
            FROM pve_abyss_progress
            WHERE guild_id = ? AND user_id = ? AND season_id = ?
            """,
            (gid, uid, season_id),
        ).fetchone()
        if row is None:
            return 50, [], 0, 0
        try:
            claimed = sorted(
                {int(x) for x in json.loads(row["claimed_milestones_json"] or "[]")}
            )
        except Exception:
            claimed = []
        return (
            int(row["highest_floor"]),
            claimed,
            int(row["clears_count"]),
            int(row["updated_at"]),
        )

    def get_active_abyss_session(
        self, guild_id: int | str, user_id: int | str
    ) -> dict[str, Any] | None:
        gid, uid = str(guild_id), str(user_id)
        with self.eco_db._lock, self.eco_db._connect(write=False) as conn:
            row = conn.execute(
                """
                SELECT * FROM pve_abyss_sessions
                WHERE guild_id = ? AND user_id = ? AND status = 'active'
                ORDER BY created_at DESC LIMIT 1
                """,
                (gid, uid),
            ).fetchone()
            if row is None:
                return None
            dai_qty = self._count_shop_item_locked(conn, gid, uid, "pve_dai_hoan_dan")
            auto_use_items = self._is_auto_use_items_enabled_locked(conn, gid, uid)
            return self._format_abyss_session_row(
                row, dai_qty, auto_use_items=auto_use_items
            )

    def get_abyss_overview(
        self,
        guild_id: int | str,
        user_id: int | str,
        *,
        now_ts: int | None = None,
    ) -> dict[str, Any]:
        """Tổng quan Tâm Ma Vực (trạng thái mở khóa Tầng 50, mùa hiện tại, Thiên Kiếp tuần, mốc thưởng & phiên đang đánh)."""
        gid, uid = str(guild_id), str(user_id)
        now = int(now_ts if now_ts is not None else time.time())
        season_id = get_abyss_season_id(now)
        iso_week = get_abyss_iso_week(now)
        st_max = _cfg_int("stamina_max", 120)
        abyss_cost = get_abyss_stamina_cost()

        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            stamina, _, _ = self._sync_stamina_locked(conn, gid, uid, char_row, now)
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            highest_floor, claimed_milestones, clears_count, _ = (
                self._get_abyss_progress_locked(conn, gid, uid, season_id)
            )
            sess_row = conn.execute(
                """
                SELECT * FROM pve_abyss_sessions
                WHERE guild_id = ? AND user_id = ? AND status = 'active'
                ORDER BY created_at DESC LIMIT 1
                """,
                (gid, uid),
            ).fetchone()
            active_session: dict[str, Any] | None = None
            if sess_row is not None:
                dai_qty = self._count_shop_item_locked(
                    conn, gid, uid, "pve_dai_hoan_dan"
                )
                auto_use_items = self._is_auto_use_items_enabled_locked(
                    conn, gid, uid, char_row
                )
                active_session = self._format_abyss_session_row(
                    sess_row, dai_qty, auto_use_items=auto_use_items
                )

        cleared = self._parse_cleared_floors(char_row)
        unlocked = is_abyss_unlocked(cleared)
        next_floor = max(51, highest_floor + 1)
        weekly_affixes = get_weekly_abyss_affixes(iso_week, floor=next_floor)

        return {
            "guild_id": gid,
            "user_id": uid,
            "school_id": char_row["school_id"],
            "unlocked": unlocked,
            "season_id": season_id,
            "iso_week": iso_week,
            "weekly_affixes": weekly_affixes,
            "highest_floor": highest_floor,
            "next_floor": next_floor,
            "clears_count": clears_count,
            "claimed_milestones": claimed_milestones,
            "milestones": get_abyss_milestones(),
            "active_session": active_session,
            "stamina": stamina,
            "stamina_max": st_max,
            "stamina_cost": abyss_cost,
            **{
                k: int(char_row[k])
                for k in (
                    "linh_van_thach",
                    "hat_giong_ky_uc",
                    "pet_food_small",
                    "pet_food_large",
                )
            },
        }

    def start_or_resume_abyss_session(
        self,
        guild_id: int | str,
        user_id: int | str,
        *,
        floor: int | None = None,
        player_name: str = "Tu Sĩ",
        seed: int | None = None,
        now_ts: int | None = None,
    ) -> dict[str, Any]:
        """Khởi tạo hoặc khôi phục phiên Khiêu Chiến Tâm Ma Vực đa đợt theo lượt."""
        gid, uid = str(guild_id), str(user_id)
        now = int(now_ts if now_ts is not None else time.time())
        season_id = get_abyss_season_id(now)
        iso_week = get_abyss_iso_week(now)
        abyss_cost = get_abyss_stamina_cost()

        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            existing = conn.execute(
                """
                SELECT * FROM pve_abyss_sessions
                WHERE guild_id = ? AND user_id = ? AND status = 'active'
                ORDER BY created_at DESC LIMIT 1
                """,
                (gid, uid),
            ).fetchone()
            if existing is not None:
                dai_qty = self._count_shop_item_locked(
                    conn, gid, uid, "pve_dai_hoan_dan"
                )
                auto_use_items = self._is_auto_use_items_enabled_locked(conn, gid, uid)
                sess = self._format_abyss_session_row(
                    existing, dai_qty, auto_use_items=auto_use_items
                )
                sess["resumed"] = True
                return sess

            char_row = self._ensure_character_locked(conn, gid, uid, now)
            auto_use_items = self._is_auto_use_items_enabled_locked(
                conn, gid, uid, char_row
            )
            if not char_row["school_id"]:
                raise PveError(
                    "Bạn chưa chọn Lưu Phái. Hãy dùng `/pve nhanvat` để nhập môn trước!"
                )

            cleared = self._parse_cleared_floors(char_row)
            if not is_abyss_unlocked(cleared):
                raise PveError(
                    "Bạn cần hạ gục Yêu Vương **Tầng 50** trước để mở khóa **Tâm Ma Vực**!"
                )

            highest_floor, _, _, _ = self._get_abyss_progress_locked(
                conn, gid, uid, season_id
            )
            max_allowed = max(51, highest_floor + 1)
            target_f = int(floor) if floor is not None else max_allowed
            if target_f < 51 or target_f > max_allowed:
                raise PveError(
                    f"Tầng Tâm Ma Vực không hợp lệ (bạn có thể chọn từ **Tầng 51** đến **Tầng {max_allowed}**)."
                )

            stamina, stamina_ts, _ = self._sync_stamina_locked(
                conn, gid, uid, char_row, now
            )
            if stamina < abyss_cost:
                raise PveError(
                    f"Không đủ Linh Lực để vào Tâm Ma Vực (cần **{abyss_cost}**, hiện có **{stamina}**)."
                )

            st_max = _cfg_int("stamina_max", 120)
            if self.eco_db._refund_action_locked(conn, gid, uid):
                abyss_cost = 0
            new_stamina = stamina - abyss_cost
            new_ts = now if (stamina >= st_max and new_stamina < st_max) else stamina_ts
            conn.execute(
                "UPDATE pve_characters SET stamina = ?, stamina_ts = ?, last_action_ts = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (new_stamina, new_ts, now, now, gid, uid),
            )

            stats, _, _, _ = self._compute_stats_and_sync_power_locked(
                conn, gid, uid, char_row, now, abyss=True
            )
            eff_seed = int(
                seed if seed is not None else random.SystemRandom().getrandbits(31)
            )
            rng = random.Random(eff_seed)

            weekly_affixes = get_weekly_abyss_affixes(iso_week, floor=target_f)
            affix_ids = [str(a["id"]) for a in weekly_affixes]
            b_state = build_abyss_battle(
                stats, target_f, affix_ids, rng, player_name=player_name
            )
            advance_until_player_turn(b_state, rng)

            sess_id = uuid.uuid4().hex[:12]
            conn.execute(
                """
                INSERT INTO pve_abyss_sessions (
                    id, guild_id, user_id, floor, season_id, affixes_json, state_json,
                    seed, turn, status, stamina_cost, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sess_id,
                    gid,
                    uid,
                    target_f,
                    season_id,
                    json.dumps(affix_ids, ensure_ascii=False),
                    json.dumps(b_state.to_dict(), ensure_ascii=False),
                    eff_seed,
                    b_state.player_turn,
                    b_state.status,
                    abyss_cost,
                    now,
                    now,
                ),
            )
            dai_qty = self._count_shop_item_locked(conn, gid, uid, "pve_dai_hoan_dan")
            settlement = None
            if b_state.status != "active":
                settlement = self._finalize_abyss_session_locked(
                    conn,
                    gid,
                    uid,
                    sess_id,
                    b_state,
                    target_f,
                    season_id,
                    eff_seed,
                    now,
                    stamina_cost=abyss_cost,
                )

            return {
                "id": sess_id,
                "guild_id": gid,
                "user_id": uid,
                "floor": target_f,
                "season_id": season_id,
                "affixes": affix_ids,
                "state": b_state,
                "seed": eff_seed,
                "turn": b_state.player_turn,
                "status": b_state.status,
                "stamina_cost": abyss_cost,
                "spawned_raid": self._try_spawn_hunt_raid_locked(
                    conn,
                    gid,
                    channel_id=None,
                    now=now,
                    attempts=1,
                    chance=_cfg_float("abyss_raid_spawn_chance", 1.5),
                    rng=random.Random(f"raid:{eff_seed}"),
                ),
                "resumed": False,
                "shop_dai_hoan_dan": dai_qty,
                "auto_use_items": auto_use_items,
                "settlement": settlement,
            }

    def bind_abyss_session_message(
        self, session_id: str, channel_id: int | str, message_id: int | str
    ) -> None:
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            conn.execute(
                "UPDATE pve_abyss_sessions SET channel_id = ?, message_id = ? WHERE id = ?",
                (str(channel_id), str(message_id), str(session_id)),
            )

    def _finalize_abyss_session_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        session_id: str,
        state: BattleState,
        floor: int,
        season_id: str,
        seed: int,
        now: int,
        *,
        stamina_cost: int | None = None,
    ) -> dict[str, Any]:
        """Chốt thưởng Tâm Ma Vực khi thắng hoặc hoàn Linh Lực khi thua/rút lui."""
        char_row = self._ensure_character_locked(conn, gid, uid, now)
        paid_cost = (
            int(stamina_cost) if stamina_cost is not None else get_abyss_stamina_cost()
        )
        refund_pct_int = _cfg_int("loss_stamina_refund_pct", 50)
        self.eco_db._add_equipped_pet_exp_locked(conn, gid, uid, 15, now)

        if state.status != "won":
            refund = min(paid_cost, round(paid_cost * (refund_pct_int / 100.0)))
            cur_st, new_ts, _ = self._sync_stamina_locked(conn, gid, uid, char_row, now)
            conn.execute(
                "UPDATE pve_characters SET stamina = ?, stamina_ts = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (cur_st + refund, new_ts, now, gid, uid),
            )
            return {
                "won": False,
                "status": state.status,
                "floor": int(floor),
                "season_id": season_id,
                "stamina_cost": paid_cost,
                "stamina_refunded": refund,
                "refund_pct": refund_pct_int,
            }

        stats, _, _, _ = self._compute_stats_and_sync_power_locked(
            conn, gid, uid, char_row, now, abyss=True
        )
        prev_highest, _, _, prev_updated = self._get_abyss_progress_locked(
            conn, gid, uid, season_id
        )
        first_season_clear = int(floor) > prev_highest
        if floor >= 100 and config.is_feature_enabled("stories", True):
            self.eco_db._try_unlock_story_locked(
                conn, gid, uid, "star_abyss", 2, self.eco_db._story_cfg(), now
            )
        new_highest = max(prev_highest, int(floor))
        eff_updated = now if (first_season_clear or prev_updated == 0) else prev_updated

        conn.execute(
            """
            INSERT INTO pve_abyss_progress (
                guild_id, user_id, season_id, highest_floor, claimed_milestones_json, clears_count, updated_at
            ) VALUES (?, ?, ?, ?, '[]', 1, ?)
            ON CONFLICT(guild_id, user_id, season_id) DO UPDATE SET
                highest_floor = excluded.highest_floor,
                clears_count = pve_abyss_progress.clears_count + 1,
                updated_at = excluded.updated_at
            """,
            (gid, uid, season_id, new_highest, eff_updated),
        )

        loot_rng = random.Random(
            seed ^ 0x3C3C3C3C ^ (state.player_turn * 137) ^ int(floor)
        )
        loot = roll_abyss_rewards(
            int(floor),
            loot_rng,
            first_season_clear=first_season_clear,
            school_id=char_row["school_id"],
            mf_pct=stats.mf,
            cam_pity=int(char_row["cam_pity"]),
            now_ts=now,
        )

        final_sc, bal_after = self._credit_sc_locked(
            conn,
            gid,
            uid,
            int(loot["raw_sc"]),
            reward_pct=stats.reward_pct,
            sc_bonus_pct=stats.sc_bonus_pct,
            tx_type="pve_reward",
            source=f"tam_ma_vuc:tang_{floor}",
            meta={
                "session_id": session_id,
                "floor": int(floor),
                "season_id": season_id,
            },
            now=now,
        )
        final_tuvi, _, _ = self._add_pve_tuvi_locked(
            conn,
            gid,
            uid,
            int(loot["raw_tuvi"]),
            reward_pct=stats.reward_pct,
            now=now,
        )
        kept_items, dismantled_items, auto_dust = (
            self._store_or_autodismantle_items_locked(
                conn,
                gid,
                uid,
                char_row,
                list(loot.get("items") or []),
                now,
                allow_rare_overcap=True,
            )
        )

        conn.execute(
            """
            UPDATE pve_characters
            SET huyen_thiet = huyen_thiet + ?,
                linh_van_thach = linh_van_thach + ?,
                manh_thien_dao = manh_thien_dao + ?,
                cam_pity = ?,
                last_action_ts = ?,
                updated_at = ?
            WHERE guild_id = ? AND user_id = ?
            """,
            (
                int(loot["huyen_thiet"]),
                int(loot["linh_van_thach"]),
                int(loot["manh_thien_dao"]),
                int(loot["cam_pity_after"]),
                now,
                now,
                gid,
                uid,
            ),
        )
        self._advance_daily_quest_locked(conn, gid, uid, "boss_wins", 1, now)
        return {
            "won": True,
            "status": "won",
            "floor": int(floor),
            "season_id": season_id,
            "first_season_clear": first_season_clear,
            "new_highest_floor": new_highest,
            "sc_gained": final_sc,
            "balance_after": bal_after,
            "tuvi_gained": final_tuvi,
            "stones_gained": int(loot["huyen_thiet"]),
            "linh_van_thach_gained": int(loot["linh_van_thach"]),
            "shards_gained": int(loot["manh_thien_dao"]),
            "kept_items": kept_items,
            "auto_dismantled": dismantled_items,
            "auto_dust": auto_dust,
            "cam_pity_after": int(loot["cam_pity_after"]),
            "pity_triggered": bool(loot["pity_triggered"]),
        }

    def step_abyss_session(
        self,
        guild_id: int | str,
        user_id: int | str,
        session_id: str,
        expected_turn: int | None,
        action: str,
        *,
        talisman: str | None = None,
    ) -> dict[str, Any]:
        """Thực thi 1 bước hành động trong phiên Tâm Ma Vực theo lượt (idempotent theo `session_id` + `turn`)."""
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())

        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            row = conn.execute(
                "SELECT * FROM pve_abyss_sessions WHERE id = ? AND guild_id = ? AND user_id = ?",
                (str(session_id), gid, uid),
            ).fetchone()
            if row is None:
                raise PveError("Không tìm thấy phiên Tâm Ma Vực này.")
            if row["status"] != "active":
                raise PveError("Trận Tâm Ma Vực này đã kết thúc rồi.")
            if expected_turn is not None and int(row["turn"]) != int(expected_turn):
                raise PveError(
                    "Nút bấm thuộc về lượt cũ — hãy dùng bảng điều khiển mới nhất."
                )

            state = BattleState.from_dict(json.loads(row["state_json"]))
            seed = int(row["seed"])
            rng = random.Random(seed + int(row["turn"]) * 7919)

            auto_use_items = self._is_auto_use_items_enabled_locked(conn, gid, uid)
            dai_qty_before = self._count_shop_item_locked(
                conn, gid, uid, "pve_dai_hoan_dan"
            )
            can_auto_big = (
                auto_use_items
                and (dai_qty_before > 0)
                and (not state.player.big_potion_used)
            )
            big_used_before = state.player.big_potion_used

            if action == "big_potion":
                if state.player.big_potion_used:
                    raise PveError("Mỗi trận chỉ được dùng tối đa 1 viên Đại Hoàn Đan.")
                self._consume_shop_item_locked(conn, gid, uid, "pve_dai_hoan_dan")
                execute_player_action(
                    state, action, rng, talisman=talisman, auto_advance=True
                )
            elif action == "auto":
                run_auto_battle(state, rng, allow_big_potion=can_auto_big)
                if (not big_used_before) and state.player.big_potion_used:
                    self._consume_shop_item_locked(conn, gid, uid, "pve_dai_hoan_dan")
            elif action == "auto_step":
                ai_act, ai_param = choose_ai_action(
                    state, allow_big_potion=can_auto_big
                )
                if ai_act == "big_potion":
                    self._consume_shop_item_locked(conn, gid, uid, "pve_dai_hoan_dan")
                execute_player_action(
                    state, ai_act, rng, talisman=ai_param, auto_advance=True
                )
            else:
                execute_player_action(
                    state, action, rng, talisman=talisman, auto_advance=True
                )

            cur = conn.execute(
                """
                UPDATE pve_abyss_sessions
                SET state_json = ?, turn = ?, status = ?, updated_at = ?
                WHERE id = ? AND status = 'active'
                """,
                (
                    json.dumps(state.to_dict(), ensure_ascii=False),
                    state.player_turn,
                    state.status,
                    now,
                    str(session_id),
                ),
            )
            if cur.rowcount != 1:
                raise PveError("Phiên Tâm Ma Vực đã được xử lý ở thao tác khác.")

            settlement = None
            if state.status != "active":
                paid_cost = (
                    int(row["stamina_cost"]) if "stamina_cost" in set(row.keys()) else 0
                )
                settlement = self._finalize_abyss_session_locked(
                    conn,
                    gid,
                    uid,
                    str(session_id),
                    state,
                    int(row["floor"]),
                    str(row["season_id"]),
                    seed,
                    now,
                    stamina_cost=paid_cost,
                )

            dai_qty = self._count_shop_item_locked(conn, gid, uid, "pve_dai_hoan_dan")
            try:
                affixes = [str(x) for x in json.loads(row["affixes_json"] or "[]")]
            except Exception:
                affixes = list(state.abyss_affixes)
            return {
                "id": str(session_id),
                "floor": int(row["floor"]),
                "season_id": str(row["season_id"]),
                "affixes": affixes,
                "state": state,
                "turn": state.player_turn,
                "status": state.status,
                "shop_dai_hoan_dan": dai_qty,
                "auto_use_items": auto_use_items,
                "auto_used_big_potion": (not big_used_before)
                and state.player.big_potion_used
                and action in ("auto", "auto_step"),
                "settlement": settlement,
            }

    def claim_abyss_milestone(
        self,
        guild_id: int | str,
        user_id: int | str,
        milestone_floor: int,
        *,
        now_ts: int | None = None,
    ) -> dict[str, Any]:
        """Nhận thưởng mốc mùa Tâm Ma Vực nguyên tử (mỗi mốc chỉ nhận 1 lần trong mùa)."""
        gid, uid = str(guild_id), str(user_id)
        now = int(now_ts if now_ts is not None else time.time())
        season_id = get_abyss_season_id(now)
        m_floor = int(milestone_floor)

        milestones = get_abyss_milestones()
        m_cfg = next((m for m in milestones if int(m["floor"]) == m_floor), None)
        if m_cfg is None:
            raise PveError(f"Mốc thưởng Tâm Ma Vực Tầng **{m_floor}** không tồn tại.")

        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            highest_floor, claimed, _, _ = self._get_abyss_progress_locked(
                conn, gid, uid, season_id
            )
            if highest_floor < m_floor:
                raise PveError(
                    f"Bạn cần chinh phục tối thiểu **Tầng {m_floor}** trong mùa `{season_id}` "
                    f"(hiện cao nhất: **Tầng {highest_floor}**)."
                )
            if m_floor in claimed:
                raise PveError(
                    f"Bạn đã nhận mốc thưởng **Tầng {m_floor}** của mùa `{season_id}` rồi."
                )

            new_claimed = sorted(set(claimed) | {m_floor})
            cur = conn.execute(
                """
                UPDATE pve_abyss_progress
                SET claimed_milestones_json = ?
                WHERE guild_id = ? AND user_id = ? AND season_id = ?
                """,
                (json.dumps(new_claimed), gid, uid, season_id),
            )
            if cur.rowcount != 1:
                raise PveError("Không tìm thấy tiến độ Tâm Ma Vực của mùa hiện tại.")

            rw = dict(m_cfg.get("rewards") or {})
            raw_sc = int(rw.get("sc", 0))
            if raw_sc > 0:
                final_sc, bal_after = self._credit_sc_locked(
                    conn,
                    gid,
                    uid,
                    raw_sc,
                    reward_pct=0.0,
                    sc_bonus_pct=0.0,
                    tx_type="pve_reward",
                    source=f"tam_ma_vuc_moc:{season_id}:tang_{m_floor}",
                    meta={"season_id": season_id, "milestone_floor": m_floor},
                    now=now,
                )
            else:
                final_sc = 0
                w_row = self.eco_db._ensure_wallet_row(conn, gid, uid, now)
                bal_after = int(w_row["balance"])

            huyen_thiet = int(rw.get("huyen_thiet", 0))
            linh_tran = int(rw.get("linh_tran", 0))
            linh_van_thach = int(rw.get("linh_van_thach", 0))
            manh_thien_dao = int(rw.get("manh_thien_dao", 0))
            cong_hien = int(rw.get("cong_hien", 0))

            try:
                titles = json.loads(char_row["titles_json"] or "{}")
            except Exception:
                titles = {}
            title_unlocked: str | None = None
            t_id = m_cfg.get("title_id")
            if t_id:
                t_key = str(t_id)
                t_name = str(m_cfg.get("title_name") or t_key)
                if t_key not in titles:
                    titles[t_key] = {"expires_at": 0, "name": t_name}
                    title_unlocked = t_name
                elif isinstance(titles.get(t_key), dict) and not titles[t_key].get(
                    "name"
                ):
                    titles[t_key]["name"] = t_name

            conn.execute(
                """
                UPDATE pve_characters
                SET huyen_thiet = huyen_thiet + ?,
                    linh_tran = linh_tran + ?,
                    linh_van_thach = linh_van_thach + ?,
                    manh_thien_dao = manh_thien_dao + ?,
                    cong_hien = cong_hien + ?,
                    titles_json = ?,
                    updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (
                    huyen_thiet,
                    linh_tran,
                    linh_van_thach,
                    manh_thien_dao,
                    cong_hien,
                    json.dumps(titles, ensure_ascii=False),
                    now,
                    gid,
                    uid,
                ),
            )
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            granted = {
                "sc": final_sc,
                "huyen_thiet": huyen_thiet,
                "linh_tran": linh_tran,
                "linh_van_thach": linh_van_thach,
                "manh_thien_dao": manh_thien_dao,
                "cong_hien": cong_hien,
                "title_id": t_id,
                "title_name": m_cfg.get("title_name"),
            }
            return {
                "season_id": season_id,
                "milestone_floor": m_floor,
                "milestone": m_cfg,
                "rewards": granted,
                "sc_gained": final_sc,
                "title_unlocked": title_unlocked,
                "claimed_milestones": new_claimed,
                "balance_after": bal_after,
                "linh_van_thach_after": int(char_row["linh_van_thach"]),
                "manh_thien_dao_after": int(char_row["manh_thien_dao"]),
            }

    def get_abyss_leaderboard(
        self,
        guild_id: int | str,
        limit: int = 10,
        season_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Bảng xếp hạng Tâm Ma Vực mùa hiện tại (read-only dùng index `idx_pve_abyss_progress_lb`)."""
        gid = str(guild_id)
        lim = max(1, min(25, int(limit)))
        eff_season = str(season_id) if season_id else get_abyss_season_id()

        with self.eco_db._lock, self.eco_db._connect(write=False) as conn:
            rows = conn.execute(
                """
                SELECT ap.user_id, ap.highest_floor, ap.clears_count, ap.updated_at,
                       pc.school_id, pc.combat_power,
                       COALESCE(uc.exp, 0) AS exp, COALESCE(uc.realm_idx, 0) AS realm_idx
                FROM pve_abyss_progress ap
                LEFT JOIN pve_characters pc ON pc.guild_id = ap.guild_id AND pc.user_id = ap.user_id
                LEFT JOIN user_cultivation uc ON uc.guild_id = ap.guild_id AND uc.user_id = ap.user_id
                WHERE ap.guild_id = ? AND ap.season_id = ? AND ap.highest_floor >= 51
                ORDER BY ap.highest_floor DESC, ap.updated_at ASC
                LIMIT ?
                """,
                (gid, eff_season, lim),
            ).fetchall()

        board: list[dict[str, Any]] = []
        for r in rows:
            realm_idx = int(r["realm_idx"])
            prog = compute_level_progress(int(r["exp"]), realm_idx)
            board.append(
                {
                    "user_id": str(r["user_id"]),
                    "school_id": r["school_id"],
                    "level": prog.level,
                    "realm": get_realm_info(realm_idx),
                    "highest_floor": int(r["highest_floor"]),
                    "clears_count": int(r["clears_count"]),
                    "combat_power": int(r["combat_power"] or 0),
                    "updated_at": int(r["updated_at"]),
                    "season_id": eff_season,
                }
            )
        return board

    # =========================================================================
    # HUNG THÚ GIÁNG THẾ (/hungthu — WORLD BOSS CONCURRENCY-SAFE)
    # =========================================================================

    @staticmethod
    def _row_to_raid(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": int(row["id"]),
            "guild_id": str(row["guild_id"]),
            "raid_date": str(row["raid_date"]),
            "boss_id": str(row["boss_id"]),
            "level": int(row["level"]),
            "max_hp": int(row["max_hp"]),
            "hp": int(row["hp"]),
            "phase": int(row["phase"]),
            "status": str(row["status"]),
            "reward_mult": float(row["reward_mult"]),
            "spawned_at": int(row["spawned_at"]),
            "ends_at": int(row["ends_at"]),
            "killer_id": row["killer_id"],
            "killed_at": int(row["killed_at"]) if row["killed_at"] else None,
            "message_id": row["message_id"],
            "channel_id": row["channel_id"],
            "settled": bool(row["settled"]),
        }

    def _create_raid_record_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        *,
        r_date: str,
        vn_dt: datetime,
        channel_id: int | str | None,
        duration_hours: int,
        now: int,
        rng: random.Random,
    ) -> dict[str, Any]:
        gd = get_game_data()
        window_sec = int(gd.raids_cfg["active_window_days"]) * 86400
        active_rows = conn.execute(
            """
            SELECT pc.user_id, COALESCE(uc.exp, 0) AS exp, COALESCE(uc.realm_idx, 0) AS realm_idx
            FROM pve_characters pc
            LEFT JOIN user_cultivation uc ON uc.guild_id = pc.guild_id AND uc.user_id = pc.user_id
            WHERE pc.guild_id = ? AND pc.school_id IS NOT NULL AND pc.last_action_ts >= ?
            """,
            (gid, now - window_sec),
        ).fetchall()

        active_levels: list[int] = []
        for ar in active_rows:
            lv = compute_level_progress(int(ar["exp"]), int(ar["realm_idx"])).level
            if lv >= int(gd.raids_cfg["min_level"]):
                active_levels.append(lv)

        raid_lv = compute_median_raid_level(active_levels)
        st_row = conn.execute(
            "SELECT hp_mult FROM pve_raid_state WHERE guild_id = ?", (gid,)
        ).fetchone()
        hp_mult = float(st_row["hp_mult"]) if st_row else 1.0
        max_hp = compute_initial_raid_hp(len(active_levels), raid_lv, hp_mult)

        boss_id, reward_mult = pick_raid_boss_for_weekday(vn_dt.weekday(), rng)
        ends_at = now + duration_hours * 3600

        cur = conn.execute(
            """
            INSERT INTO pve_raids (
                guild_id, raid_date, boss_id, level, max_hp, hp, phase, status,
                reward_mult, spawned_at, ends_at, channel_id, settled
            ) VALUES (?, ?, ?, ?, ?, ?, 1, 'active', ?, ?, ?, ?, 0)
            """,
            (
                gid,
                r_date,
                boss_id,
                raid_lv,
                max_hp,
                max_hp,
                reward_mult,
                now,
                ends_at,
                str(channel_id) if channel_id else None,
            ),
        )
        created = conn.execute(
            "SELECT * FROM pve_raids WHERE id = ?", (cur.lastrowid,)
        ).fetchone()
        return self._row_to_raid(created)

    def _try_spawn_hunt_raid_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        *,
        channel_id: int | str | None,
        now: int,
        rng: random.Random,
        attempts: int,
        chance: float,
    ) -> dict[str, Any] | None:
        """One shared player-triggered raid per guild and VN day."""
        if chance <= 0 or attempts <= 0:
            return None
        active_any = conn.execute(
            """
            SELECT id FROM pve_raids
            WHERE guild_id = ? AND settled = 0 AND status = 'active' AND hp > 0 AND ends_at > ?
            ORDER BY id DESC LIMIT 1
            """,
            (gid, now),
        ).fetchone()
        if active_any is not None:
            return None

        vn_dt = _vn_now(now)
        duration_hours = _cfg_int("raid_duration_hours", 22)
        base_date = vn_dt.strftime("%Y-%m-%d")
        # Keep recognizing ids written by earlier releases.
        if conn.execute(
            "SELECT 1 FROM pve_raids WHERE guild_id=? AND raid_date LIKE ? LIMIT 1",
            (gid, f"{base_date}-hunt-%"),
        ).fetchone():
            return None
        if not any(rng.random() < chance / 100 for _ in range(attempts)):
            return None
        r_date = f"{base_date}-hunt-{now}"
        channel_id = _cfg_int("raid_channel_id", 0) or channel_id
        return self._create_raid_record_locked(
            conn,
            gid,
            r_date=r_date,
            vn_dt=vn_dt,
            channel_id=channel_id,
            duration_hours=duration_hours,
            now=now,
            rng=rng,
        )

    def spawn_daily_raid_if_needed(
        self,
        guild_id: int | str,
        *,
        channel_id: int | str | None = None,
        force: bool = False,
        now_ts: int | None = None,
        seed: int | None = None,
    ) -> dict[str, Any] | None:
        """Tạo Hung Thú ngày mới trong cùng 1 transaction nguyên tử (tuyệt đối không tồn tại 2 Hung Thú active song song)."""
        gid = str(guild_id)
        now = int(now_ts if now_ts is not None else time.time())
        vn_dt = _vn_now(now)
        spawn_hour = _cfg_int("raid_spawn_hour", 12)
        duration_hours = _cfg_int("raid_duration_hours", 22)

        if not force and vn_dt.hour < spawn_hour:
            return None

        r_date = vn_dt.strftime("%Y-%m-%d")
        rng = random.Random(seed if seed is not None else (int(gid) ^ now))

        # Kiểm tra raid đang hoạt động và tạo raid mới trong CÙNG 1 transaction BEGIN IMMEDIATE
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            active_any = conn.execute(
                """
                SELECT * FROM pve_raids
                WHERE guild_id = ? AND settled = 0 AND status = 'active' AND hp > 0 AND ends_at > ?
                ORDER BY id DESC LIMIT 1
                """,
                (gid, now),
            ).fetchone()
            if active_any is not None:
                if force:
                    raise PveError(
                        f"Hung Thú kỳ `#{active_any['id']}` hiện vẫn đang hoạt động (`{int(active_any['hp']):,}` SL). "
                        "Hãy dùng `/hungthu xem` để theo dõi kỳ hiện tại."
                    )
                return None

            existing = conn.execute(
                "SELECT * FROM pve_raids WHERE guild_id = ? AND raid_date = ?",
                (gid, r_date),
            ).fetchone()
            if existing is not None:
                if not force:
                    return None
                r_date = f"{r_date}-force-{now}"
                suffix = 1
                while conn.execute(
                    "SELECT 1 FROM pve_raids WHERE guild_id = ? AND raid_date = ?",
                    (gid, r_date),
                ).fetchone():
                    r_date = f"{vn_dt.strftime('%Y-%m-%d')}-force-{now}-{suffix}"
                    suffix += 1

            return self._create_raid_record_locked(
                conn,
                gid,
                r_date=r_date,
                vn_dt=vn_dt,
                channel_id=channel_id,
                duration_hours=duration_hours,
                now=now,
                rng=rng,
            )

    def bind_raid_message(
        self, raid_id: int, channel_id: int | str, message_id: int | str
    ) -> None:
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            conn.execute(
                "UPDATE pve_raids SET channel_id = ?, message_id = ? WHERE id = ?",
                (str(channel_id), str(message_id), int(raid_id)),
            )

    def get_raid_by_message(
        self, guild_id: int | str, message_id: int | str
    ) -> dict[str, Any] | None:
        """Tra cứu đúng kỳ Hung Thú gắn với một `message_id` công khai (ngăn nút cũ tác động sang kỳ mới)."""
        with self.eco_db._lock, self.eco_db._connect(write=False) as conn:
            row = conn.execute(
                "SELECT * FROM pve_raids WHERE guild_id = ? AND message_id = ? ORDER BY id DESC LIMIT 1",
                (str(guild_id), str(message_id)),
            ).fetchone()
            return self._row_to_raid(row) if row is not None else None

    def get_raid_participant_ids(self, raid_id: int) -> list[str]:
        """Lấy danh sách user_id tham gia một kỳ Hung Thú (read-only, gọi qua `asyncio.to_thread`)."""
        with self.eco_db._lock, self.eco_db._connect(write=False) as conn:
            rows = conn.execute(
                "SELECT user_id FROM pve_raid_hits WHERE raid_id = ? AND damage > 0",
                (int(raid_id),),
            ).fetchall()
            return [str(r["user_id"]) for r in rows]

    def get_current_raid_overview(
        self,
        guild_id: int | str,
        user_id: int | str | None = None,
        *,
        raid_id: int | None = None,
    ) -> dict[str, Any] | None:
        gid = str(guild_id)
        base_tickets = _cfg_int("raid_tickets", 3)
        with self.eco_db._lock, self.eco_db._connect(write=False) as conn:
            if raid_id is not None:
                row = conn.execute(
                    "SELECT * FROM pve_raids WHERE guild_id = ? AND id = ?",
                    (gid, int(raid_id)),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM pve_raids WHERE guild_id = ? ORDER BY id DESC LIMIT 1",
                    (gid,),
                ).fetchone()
            if row is None:
                return None
            raid = self._row_to_raid(row)
            rid = raid["id"]

            top_rows = conn.execute(
                """
                SELECT user_id, damage, hits
                FROM pve_raid_hits
                WHERE raid_id = ? AND damage > 0
                ORDER BY damage DESC, user_id ASC
                LIMIT 10
                """,
                (rid,),
            ).fetchall()
            totals = conn.execute(
                "SELECT COUNT(*) AS cnt, COALESCE(SUM(damage), 0) AS total_dmg FROM pve_raid_hits WHERE raid_id = ? AND damage > 0",
                (rid,),
            ).fetchone()

            user_hit = None
            if user_id is not None:
                uh = conn.execute(
                    "SELECT * FROM pve_raid_hits WHERE raid_id = ? AND user_id = ?",
                    (rid, str(user_id)),
                ).fetchone()
                used = int(uh["tickets_used"]) if uh else 0
                bought = int(uh["tickets_bought"]) if uh else 0
                user_hit = {
                    "damage": int(uh["damage"]) if uh else 0,
                    "hits": int(uh["hits"]) if uh else 0,
                    "tickets_used": used,
                    "tickets_bought": bought,
                    "tickets_left": max(0, base_tickets + bought - used),
                }

        phase_info = get_raid_phase_info(raid["boss_id"], raid["hp"], raid["max_hp"])
        return {
            "raid": raid,
            "phase_info": phase_info,
            "participant_count": int(totals["cnt"]),
            "total_damage": int(totals["total_dmg"]),
            "top_contributors": [
                {
                    "user_id": str(r["user_id"]),
                    "damage": int(r["damage"]),
                    "hits": int(r["hits"]),
                }
                for r in top_rows
            ],
            "user_status": user_hit,
        }

    def buy_extra_raid_ticket(
        self, guild_id: int | str, user_id: int | str, raid_id: int | None = None
    ) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        base_tickets = _cfg_int("raid_tickets", 3)

        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            _, prog, _, _ = self._compute_stats_and_sync_power_locked(
                conn, gid, uid, char_row, now
            )

            if raid_id is not None:
                r_row = conn.execute(
                    "SELECT * FROM pve_raids WHERE id = ? AND guild_id = ?",
                    (int(raid_id), gid),
                ).fetchone()
            else:
                r_row = conn.execute(
                    "SELECT * FROM pve_raids WHERE guild_id = ? AND status = 'active' ORDER BY id DESC LIMIT 1",
                    (gid,),
                ).fetchone()
            if (
                r_row is None
                or r_row["status"] != "active"
                or int(r_row["ends_at"]) <= now
                or int(r_row["hp"]) <= 0
            ):
                raise PveError(
                    "Hiện không có Hung Thú nào đang hoạt động để mua thêm vé."
                )

            rid = int(r_row["id"])
            h_row = conn.execute(
                "SELECT * FROM pve_raid_hits WHERE raid_id = ? AND user_id = ?",
                (rid, uid),
            ).fetchone()
            bought = int(h_row["tickets_bought"]) if h_row else 0
            used = int(h_row["tickets_used"]) if h_row else 0

            try:
                price = raid_extra_ticket_price(bought, prog.level)
            except ValueError as exc:
                raise PveError(str(exc)) from exc

            bal_after = self._debit_sc_locked(
                conn,
                gid,
                uid,
                price,
                tx_type="pve_raid_ticket",
                source=f"hung_thu_ve:{rid}:{bought + 1}",
                meta={"raid_id": rid},
                now=now,
            )
            if h_row is None:
                conn.execute(
                    "INSERT INTO pve_raid_hits (raid_id, guild_id, user_id, tickets_bought) VALUES (?, ?, ?, 1)",
                    (rid, gid, uid),
                )
            else:
                conn.execute(
                    "UPDATE pve_raid_hits SET tickets_bought = tickets_bought + 1 WHERE raid_id = ? AND user_id = ?",
                    (rid, uid),
                )
            return {
                "raid_id": rid,
                "price": price,
                "tickets_bought": bought + 1,
                "tickets_left": base_tickets + (bought + 1) - used,
                "balance_after": bal_after,
            }

    def attack_raid_boss(
        self,
        guild_id: int | str,
        user_id: int | str,
        *,
        raid_id: int | None = None,
        player_name: str = "Tu Sĩ",
        raw_damage_override: int | None = None,
        seed: int | None = None,
    ) -> dict[str, Any]:
        """Tấn công Hung Thú an toàn đồng thời (concurrency-safe atomic transaction).

        Toàn bộ đọc `hp_trước`, trừ `MAX(hp - dmg, 0)`, ghi nhận `actual_dmg = min(dmg, hp_trước)`,
        cập nhật `pve_raid_hits` và đánh dấu `killer_id` đều nằm trong 1 khóa + `BEGIN IMMEDIATE`.
        Nhờ đó dù 100 luồng gọi song song, tổng `SUM(pve_raid_hits.damage)` luôn bằng đúng `max_hp - hp`,
        Sinh Lực Hung Thú không bao giờ âm.
        """
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        base_tickets = _cfg_int("raid_tickets", 3)
        rng = random.Random(
            seed if seed is not None else random.SystemRandom().getrandbits(64)
        )

        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            if not char_row["school_id"]:
                raise PveError(
                    "Bạn chưa chọn Lưu Phái. Hãy dùng `/pve nhanvat` để nhập môn trước!"
                )

            if raid_id is not None:
                r_row = conn.execute(
                    "SELECT * FROM pve_raids WHERE id = ? AND guild_id = ?",
                    (int(raid_id), gid),
                ).fetchone()
            else:
                r_row = conn.execute(
                    "SELECT * FROM pve_raids WHERE guild_id = ? AND status = 'active' ORDER BY id DESC LIMIT 1",
                    (gid,),
                ).fetchone()

            if r_row is None:
                raise PveError("Hiện không có Hung Thú nào giáng thế trên server.")
            if r_row["status"] != "active" or int(r_row["hp"]) <= 0:
                raise PveError("Hung Thú này đã bị tiêu diệt hoặc đã kết thúc.")
            if int(r_row["ends_at"]) <= now:
                raise PveError(
                    "Hung Thú đã hết thời gian tồn tại, đang chờ chốt thưởng."
                )

            rid = int(r_row["id"])
            h_row = conn.execute(
                "SELECT * FROM pve_raid_hits WHERE raid_id = ? AND user_id = ?",
                (rid, uid),
            ).fetchone()
            used = int(h_row["tickets_used"]) if h_row else 0
            bought = int(h_row["tickets_bought"]) if h_row else 0
            tickets_left = base_tickets + bought - used
            if tickets_left <= 0:
                raise PveError(
                    "Bạn đã dùng hết vé tấn công Hung Thú kỳ này (có thể mua thêm tối đa 2 vé)."
                )

            stats, _, _, _ = self._compute_stats_and_sync_power_locked(
                conn, gid, uid, char_row, now
            )
            stats = self._battle_buff_locked(conn, gid, uid, stats)
            hp_before = int(r_row["hp"])
            max_hp = int(r_row["max_hp"])

            if raw_damage_override is not None:
                raw_dmg = max(1, int(raw_damage_override))
                turns_fought = 1
                sample_logs = [f"Tấn công gây {raw_dmg} sát thương."]
            else:
                b_state = build_raid_battle(
                    stats,
                    str(r_row["boss_id"]),
                    int(r_row["level"]),
                    hp_before,
                    max_hp,
                    player_name=player_name,
                )
                run_auto_battle(b_state, rng)
                raw_dmg = max(1, b_state.total_damage_dealt)
                turns_fought = min(b_state.player_turn, b_state.max_player_turns)
                sample_logs = list(b_state.logs[-6:])

            cur = conn.execute(
                "UPDATE pve_raids SET hp = MAX(hp - ?, 0) WHERE id = ? AND hp > 0 AND status = 'active'",
                (raw_dmg, rid),
            )
            if cur.rowcount != 1:
                raise PveError("Hung Thú vừa bị tiêu diệt bởi một Tu Sĩ khác!")

            after_row = conn.execute(
                "SELECT hp FROM pve_raids WHERE id = ?", (rid,)
            ).fetchone()
            hp_after = int(after_row["hp"])
            actual_dmg = max(0, hp_before - hp_after)
            is_killing_blow = hp_before > 0 and hp_after == 0

            new_phase = int(
                get_raid_phase_info(str(r_row["boss_id"]), hp_after, max_hp)["phase"]
            )
            if is_killing_blow:
                conn.execute(
                    "UPDATE pve_raids SET phase = ?, status = 'killed', killer_id = ?, killed_at = ? WHERE id = ?",
                    (new_phase, uid, now, rid),
                )
            elif new_phase != int(r_row["phase"]):
                conn.execute(
                    "UPDATE pve_raids SET phase = ? WHERE id = ?", (new_phase, rid)
                )

            self.eco_db._add_equipped_pet_exp_locked(conn, gid, uid, 20, now)
            if h_row is None:
                conn.execute(
                    """
                    INSERT INTO pve_raid_hits (raid_id, guild_id, user_id, damage, hits, tickets_used, tickets_bought)
                    VALUES (?, ?, ?, ?, 1, 1, 0)
                    """,
                    (rid, gid, uid, actual_dmg),
                )
                cum_dmg = actual_dmg
            else:
                conn.execute(
                    """
                    UPDATE pve_raid_hits
                    SET damage = damage + ?, hits = hits + 1, tickets_used = tickets_used + 1
                    WHERE raid_id = ? AND user_id = ?
                    """,
                    (actual_dmg, rid, uid),
                )
                cum_dmg = int(h_row["damage"]) + actual_dmg

            conn.execute(
                "UPDATE pve_characters SET last_action_ts = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (now, now, gid, uid),
            )
            self._advance_daily_quest_locked(conn, gid, uid, "raid_attack", 1, now)

            updated_raid = conn.execute(
                "SELECT * FROM pve_raids WHERE id = ?", (rid,)
            ).fetchone()
            return {
                "raid": self._row_to_raid(updated_raid),
                "raw_damage": raw_dmg,
                "recorded_damage": actual_dmg,
                "cumulative_damage": cum_dmg,
                "turns_fought": turns_fought,
                "tickets_left": tickets_left - 1,
                "killing_blow": is_killing_blow,
                "logs": sample_logs,
            }

    def list_due_unsettled_raids(
        self, now_ts: int | None = None
    ) -> list[dict[str, Any]]:
        now = int(now_ts if now_ts is not None else time.time())
        with self.eco_db._lock, self.eco_db._connect(write=False) as conn:
            rows = conn.execute(
                "SELECT * FROM pve_raids WHERE settled = 0 AND (hp <= 0 OR status = 'killed' OR ends_at <= ?)",
                (now,),
            ).fetchall()
            return [self._row_to_raid(r) for r in rows]

    def settle_raid_if_due(
        self,
        raid_id: int,
        *,
        account_ages_days: dict[str, float] | None = None,
        force: bool = False,
        now_ts: int | None = None,
        seed: int | None = None,
    ) -> dict[str, Any] | None:
        """Chốt và phát thưởng Hung Thú idempotent (`settled = 0 -> 1`)."""
        now = int(now_ts if now_ts is not None else time.time())
        min_age = _cfg_int("raid_min_account_age_days", 14)
        gd = get_game_data()

        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            r_row = conn.execute(
                "SELECT * FROM pve_raids WHERE id = ?", (int(raid_id),)
            ).fetchone()
            if r_row is None or int(r_row["settled"]):
                return None

            killed = int(r_row["hp"]) <= 0 or r_row["status"] == "killed"
            expired = int(r_row["ends_at"]) <= now
            if not (killed or expired or force):
                return None

            new_status = "killed" if killed else "expired"
            cur = conn.execute(
                "UPDATE pve_raids SET settled = 1, status = ? WHERE id = ? AND settled = 0",
                (new_status, int(raid_id)),
            )
            if cur.rowcount != 1:
                return None

            gid = str(r_row["guild_id"])
            raid_lv = int(r_row["level"])
            reward_mult = float(r_row["reward_mult"]) * _cfg_float(
                "raid_reward_multiplier", 1.0
            )
            killer_id = str(r_row["killer_id"]) if r_row["killer_id"] else None

            hit_rows = conn.execute(
                """
                SELECT rh.user_id, rh.damage,
                       COALESCE(uc.exp, 0) AS exp, COALESCE(uc.realm_idx, 0) AS realm_idx
                FROM pve_raid_hits rh
                LEFT JOIN user_cultivation uc ON uc.guild_id = rh.guild_id AND uc.user_id = rh.user_id
                WHERE rh.raid_id = ? AND rh.damage > 0
                """,
                (int(raid_id),),
            ).fetchall()

            participants: list[dict[str, Any]] = []
            for hr in hit_rows:
                uid = str(hr["user_id"])
                realm_idx = int(hr["realm_idx"])
                lv = compute_level_progress(int(hr["exp"]), realm_idx).level
                age_val = (account_ages_days or {}).get(uid)
                participants.append(
                    {
                        "user_id": uid,
                        "damage": int(hr["damage"]),
                        "level": lv,
                        "realm_idx": realm_idx,
                        "account_age_days": age_val,
                    }
                )

            settlement_rows = compute_raid_settlement_rewards(
                participants,
                killed=killed,
                killer_id=killer_id,
                reward_mult=reward_mult,
                min_account_age_days=min_age,
            )

            rng = random.Random(
                seed if seed is not None else (int(raid_id) * 65537 ^ now)
            )
            payouts: list[dict[str, Any]] = []

            eligible_count = sum(rw.eligible for rw in settlement_rows)
            for rw in settlement_rows:
                if not rw.eligible:
                    payouts.append(
                        {
                            "reward": rw,
                            "sc": 0,
                            "stones": 0,
                            "shards": 0,
                            "items": [],
                            "chests_stored": [],
                        }
                    )
                    continue

                uid = rw.user_id
                char_row = self._ensure_character_locked(conn, gid, uid, now)
                self._compute_stats_and_sync_power_locked(conn, gid, uid, char_row, now)

                if rw.rank == 1:
                    seeds = rng.randint(3, 4)
                elif rw.rank <= 3:
                    seeds = rng.randint(2, 3)
                elif rw.rank * 2 <= eligible_count:
                    seeds = rng.randint(1, 2)
                else:
                    seeds = 1
                stored_chests = list(rw.chests)
                if stored_chests:
                    self._grant_chests_locked(
                        conn,
                        gid,
                        uid,
                        stored_chests,
                        raid_level=raid_lv,
                        reward_mult=reward_mult,
                        source=f"hung_thu:{raid_id}:rank_{rw.rank}",
                        now=now,
                    )

                try:
                    titles = json.loads(char_row["titles_json"] or "{}")
                except Exception:
                    titles = {}
                if rw.granted_title_id:
                    dur = int(gd.raids_cfg["rewards"]["last_hit"]["title_duration_sec"])
                    titles[rw.granted_title_id] = {"expires_at": now + dur}

                conn.execute(
                    """
                    UPDATE pve_characters
                    SET cong_hien = cong_hien + ?, hat_giong_ky_uc = hat_giong_ky_uc + ?, titles_json = ?, updated_at = ?
                    WHERE guild_id = ? AND user_id = ?
                    """,
                    (
                        rw.cong_hien,
                        seeds,
                        json.dumps(titles, ensure_ascii=False),
                        now,
                        gid,
                        uid,
                    ),
                )
                payouts.append(
                    {
                        "reward": rw,
                        "sc": 0,
                        "stones": 0,
                        "shards": 0,
                        "items": [],
                        "auto_dismantled": 0,
                        "chests_stored": stored_chests,
                        "hat_giong_ky_uc": seeds,
                    }
                )

            # Cập nhật hệ số co giãn HP cho kỳ Hung Thú kế tiếp của server
            st_row = conn.execute(
                "SELECT hp_mult FROM pve_raid_state WHERE guild_id = ?", (gid,)
            ).fetchone()
            cur_mult = float(st_row["hp_mult"]) if st_row else 1.0
            killed_at = int(r_row["killed_at"] or now)
            elapsed_h = max(0.01, (killed_at - int(r_row["spawned_at"])) / 3600.0)
            next_mult = compute_next_guild_hp_mult(
                cur_mult, killed=killed, elapsed_hours=elapsed_h
            )
            conn.execute(
                """
                INSERT INTO pve_raid_state (guild_id, hp_mult) VALUES (?, ?)
                ON CONFLICT(guild_id) DO UPDATE SET hp_mult = excluded.hp_mult
                """,
                (gid, next_mult),
            )

            settled_row = conn.execute(
                "SELECT * FROM pve_raids WHERE id = ?", (int(raid_id),)
            ).fetchone()
            return {
                "raid": self._row_to_raid(settled_row),
                "killed": killed,
                "payouts": payouts,
                "next_hp_mult": next_mult,
            }

    # =========================================================================
    # BÍ CẢNH TỔ ĐỘI CO-OP 2–4 NGƯỜI (/pve bicanh)
    # =========================================================================

    def _get_coop_weekly_row_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        week: str,
    ) -> tuple[int, int, int]:
        row = conn.execute(
            "SELECT tickets_used, clears, best_damage FROM pve_coop_weekly WHERE guild_id = ? AND user_id = ? AND week = ?",
            (gid, uid, week),
        ).fetchone()
        if row is None:
            return 0, 0, 0
        return int(row["tickets_used"]), int(row["clears"]), int(row["best_damage"])

    def get_coop_overview(
        self,
        guild_id: int | str,
        user_id: int | str,
        *,
        now_ts: int | None = None,
    ) -> dict[str, Any]:
        """Tổng quan Bí Cảnh Tổ Đội tuần hiện tại (vé còn lại, điều kiện, 3 Bí Cảnh & lịch sử gần đây)."""
        gid, uid = str(guild_id), str(user_id)
        now = int(now_ts if now_ts is not None else time.time())
        week = _vn_iso_week_str(now)
        cfg = get_coop_config()
        weekly_max = int(cfg.get("weekly_free_tickets", 3))

        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            _, prog, _, _ = self._compute_stats_and_sync_power_locked(
                conn, gid, uid, char_row, now
            )
            tickets_used, clears, best_damage = self._get_coop_weekly_row_locked(
                conn, gid, uid, week
            )
            run_rows = conn.execute(
                """
                SELECT id, dungeon_id, host_user_id, members_json, won, turns, mvp_user_id, created_at
                FROM pve_coop_runs
                WHERE guild_id = ?
                ORDER BY id DESC
                LIMIT 10
                """,
                (gid,),
            ).fetchall()

        cleared = self._parse_cleared_floors(char_row)
        eligible, ineligible_reason = is_member_coop_eligible(
            prog.level, char_row["school_id"], cleared
        )
        recent_runs: list[dict[str, Any]] = []
        for rr in run_rows:
            try:
                members = json.loads(rr["members_json"] or "[]")
            except Exception:
                members = []
            recent_runs.append(
                {
                    "id": int(rr["id"]),
                    "dungeon_id": str(rr["dungeon_id"]),
                    "host_user_id": str(rr["host_user_id"]),
                    "members": members,
                    "won": bool(rr["won"]),
                    "turns": int(rr["turns"]),
                    "mvp_user_id": rr["mvp_user_id"],
                    "created_at": int(rr["created_at"]),
                }
            )

        return {
            "guild_id": gid,
            "user_id": uid,
            "week": week,
            "tickets_used": tickets_used,
            "tickets_left": max(0, weekly_max - tickets_used),
            "weekly_max": weekly_max,
            "clears": clears,
            "best_damage": best_damage,
            "eligible": eligible,
            "ineligible_reason": ineligible_reason,
            "dungeons": list_coop_dungeons(),
            "recent_runs": recent_runs,
        }

    def get_coop_member_snapshot(
        self,
        guild_id: int | str,
        user_id: int | str,
        *,
        now_ts: int | None = None,
        dungeon_id: str | None = None,
    ) -> dict[str, Any]:
        """Snapshot thông tin 1 thành viên để xác thực & hiển thị đội hình phòng chờ Bí Cảnh Tổ Đội."""
        gid, uid = str(guild_id), str(user_id)
        now = int(now_ts if now_ts is not None else time.time())
        week = _vn_iso_week_str(now)
        cfg = get_coop_config()
        weekly_max = int(cfg.get("weekly_free_tickets", 3))

        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            stats, prog, realm_info, _ = self._compute_stats_and_sync_power_locked(
                conn, gid, uid, char_row, now
            )
            tickets_used, clears, best_damage = self._get_coop_weekly_row_locked(
                conn, gid, uid, week
            )

        cleared = self._parse_cleared_floors(char_row)
        eligible, ineligible_reason = is_member_coop_eligible(
            prog.level, char_row["school_id"], cleared, dungeon_id
        )

        return {
            "guild_id": gid,
            "user_id": uid,
            "eligible": eligible,
            "ineligible_reason": ineligible_reason,
            "week": week,
            "tickets_used": tickets_used,
            "tickets_left": max(0, weekly_max - tickets_used),
            "weekly_max": weekly_max,
            "clears": clears,
            "best_damage": best_damage,
            "level": prog.level,
            "realm": realm_info,
            "school_id": char_row["school_id"],
            "weapon_id": stats.weapon_id,
            "offhand_id": stats.offhand_id,
            "two_handed": bool(stats.two_handed),
            "combat_power": int(stats.combat_power),
            "stats": stats,
        }

    def run_and_settle_coop_dungeon(
        self,
        guild_id: int | str,
        dungeon_id: str,
        host_user_id: int | str,
        member_infos: list[dict[str, Any]],
        *,
        seed: int | None = None,
        now_ts: int | None = None,
    ) -> dict[str, Any]:
        """Xác thực toàn đội (2–4 người), chạy trận Bí Cảnh Tổ Đội và chốt thưởng nguyên tử trong 1 transaction.

        Thua trận tự động hoàn 100% vé tuần (`tickets_consumed = False`) nếu cấu hình `refund_ticket_on_defeat` bật.
        """
        gid = str(guild_id)
        host_uid = str(host_user_id)
        now = int(now_ts if now_ts is not None else time.time())
        week = _vn_iso_week_str(now)
        cfg = get_coop_config()
        try:
            dungeon = get_coop_dungeon(str(dungeon_id))
        except ValueError as exc:
            raise PveError(str(exc)) from exc

        min_party = int(cfg.get("min_party_size", 2))
        max_party = int(cfg.get("max_party_size", 4))
        weekly_max = int(cfg.get("weekly_free_tickets", 3))
        refund_on_defeat = bool(cfg.get("refund_ticket_on_defeat", True))

        if (
            not member_infos
            or len(member_infos) < min_party
            or len(member_infos) > max_party
        ):
            raise PveError(
                f"Tổ đội Bí Cảnh cần từ **{min_party} đến {max_party} thành viên**."
            )

        normalized_members: list[tuple[str, str]] = []
        seen_uids: set[str] = set()
        for info in member_infos:
            uid = str(info["user_id"])
            if uid in seen_uids:
                raise PveError(
                    "Tổ đội có thành viên bị trùng lặp, không thể khởi hành."
                )
            seen_uids.add(uid)
            name = str(info.get("name") or f"Tu Sĩ {uid[:6]}")
            normalized_members.append((uid, name))

        eff_seed = int(
            seed if seed is not None else random.SystemRandom().getrandbits(64)
        )
        rng = random.Random(eff_seed)

        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            member_ctx: list[dict[str, Any]] = []
            party_members: list[dict[str, Any]] = []

            for uid, name in normalized_members:
                char_row = self._ensure_character_locked(conn, gid, uid, now)
                if int(char_row["jail_until"]) > now:
                    raise PveError(
                        f"**{name}** đang Tẩu Hỏa Nhập Ma, chưa thể khởi hành Bí Cảnh."
                    )
                stats, prog, _, _ = self._compute_stats_and_sync_power_locked(
                    conn, gid, uid, char_row, now
                )
                cleared = self._parse_cleared_floors(char_row)
                eligible, reason = is_member_coop_eligible(
                    prog.level, char_row["school_id"], cleared, dungeon_id
                )
                if not eligible:
                    raise PveError(
                        f"**{name}** chưa đủ điều kiện vào Bí Cảnh: {reason}"
                    )

                tickets_used, clears_cnt, best_dmg = self._get_coop_weekly_row_locked(
                    conn, gid, uid, week
                )
                tickets_left = max(0, weekly_max - tickets_used)
                if tickets_left <= 0:
                    raise PveError(
                        f"**{name}** đã dùng hết vé Bí Cảnh tuần `{week}` (**{weekly_max}/{weekly_max}**)."
                    )

                member_ctx.append(
                    {
                        "user_id": uid,
                        "name": name,
                        "char_row": char_row,
                        "stats": stats,
                        "level": prog.level,
                        "tickets_used": tickets_used,
                        "clears": clears_cnt,
                        "best_damage": best_dmg,
                    }
                )
                battle_stats = self._battle_buff_locked(conn, gid, uid, stats)
                party_members.append(
                    {"user_id": uid, "name": name, "stats": battle_stats}
                )

            battle = run_coop_dungeon_battle(str(dungeon["id"]), party_members, rng)
            won = bool(battle.won)
            tickets_consumed = won or (not refund_on_defeat)

            members_summary = [
                {
                    "user_id": str(ms["user_id"]),
                    "name": str(ms["name"]),
                    "school_id": ms.get("school_id"),
                    "damage_dealt": int(ms.get("damage_dealt", 0)),
                    "healing_done": int(ms.get("healing_done", 0)),
                    "damage_mitigated": int(ms.get("damage_mitigated", 0)),
                }
                for ms in battle.member_stats
            ]
            cur = conn.execute(
                """
                INSERT INTO pve_coop_runs (
                    guild_id, dungeon_id, host_user_id, members_json, won, turns, mvp_user_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    gid,
                    str(dungeon["id"]),
                    host_uid,
                    json.dumps(members_summary, ensure_ascii=False),
                    1 if won else 0,
                    int(battle.turns_elapsed),
                    battle.mvp_user_id or None,
                    now,
                ),
            )
            run_id = int(cur.lastrowid or 0)

            dmg_by_uid = {
                str(ms["user_id"]): int(ms.get("damage_dealt", 0))
                for ms in battle.member_stats
            }
            member_rewards: list[dict[str, Any]] = []

            for idx, mctx in enumerate(member_ctx):
                uid = mctx["user_id"]
                name = mctx["name"]
                char_row = mctx["char_row"]
                stats: CharacterStats = mctx["stats"]
                m_dmg = dmg_by_uid.get(uid, 0)
                ticket_delta = 1 if tickets_consumed else 0
                clear_delta = 1 if won else 0
                new_tickets_used = mctx["tickets_used"] + ticket_delta
                new_tickets_left = max(0, weekly_max - new_tickets_used)

                conn.execute(
                    """
                    INSERT INTO pve_coop_weekly (guild_id, user_id, week, tickets_used, clears, best_damage)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(guild_id, user_id, week) DO UPDATE SET
                        tickets_used = tickets_used + excluded.tickets_used,
                        clears = clears + excluded.clears,
                        best_damage = MAX(best_damage, excluded.best_damage)
                    """,
                    (gid, uid, week, ticket_delta, clear_delta, m_dmg),
                )

                if not won:
                    continue

                is_mvp = bool(battle.mvp_user_id) and (uid == str(battle.mvp_user_id))
                m_rng = random.Random(eff_seed ^ ((idx + 1) * 0x9E3779B9) ^ run_id)
                rw = roll_coop_member_rewards(
                    str(dungeon["id"]),
                    m_rng,
                    player_level=mctx["level"],
                    school_id=char_row["school_id"],
                    is_mvp=is_mvp,
                    mf_pct=stats.mf,
                    cam_pity=int(char_row["cam_pity"]),
                    now_ts=now,
                )

                farm_bonus = self.eco_db._get_pet_bonuses_locked(conn, gid, uid)
                for resource in ("huyen_thiet", "linh_tran", "linh_van_thach"):
                    rw[resource] = round(
                        rw[resource] * (1 + farm_bonus.get(resource + "_pct", 0) / 100)
                    )
                final_sc, bal_after = self._credit_sc_locked(
                    conn,
                    gid,
                    uid,
                    int(rw["raw_sc"]),
                    reward_pct=stats.reward_pct,
                    sc_bonus_pct=stats.sc_bonus_pct,
                    tx_type="pve_reward",
                    source=f"bi_canh:{dungeon['id']}",
                    meta={
                        "run_id": run_id,
                        "dungeon_id": dungeon["id"],
                        "is_mvp": is_mvp,
                    },
                    now=now,
                )
                final_tuvi, _, _ = self._add_pve_tuvi_locked(
                    conn,
                    gid,
                    uid,
                    int(rw["raw_tuvi"]),
                    reward_pct=stats.reward_pct,
                    now=now,
                )
                kept_items, dismantled_items, auto_dust = (
                    self._store_or_autodismantle_items_locked(
                        conn,
                        gid,
                        uid,
                        char_row,
                        list(rw.get("items") or []),
                        now,
                        allow_rare_overcap=True,
                    )
                )

                try:
                    titles = json.loads(char_row["titles_json"] or "{}")
                except Exception:
                    titles = {}
                title_unlocked: str | None = None
                t_id = rw.get("title_id")
                if t_id:
                    t_key = str(t_id)
                    t_name = str(rw.get("title_name") or t_key)
                    if t_key not in titles:
                        titles[t_key] = {"expires_at": 0, "name": t_name}
                        title_unlocked = t_name
                    elif isinstance(titles.get(t_key), dict) and not titles[t_key].get(
                        "name"
                    ):
                        titles[t_key]["name"] = t_name

                conn.execute(
                    """
                    UPDATE pve_characters
                    SET huyen_thiet = huyen_thiet + ?,
                        linh_tran = linh_tran + ?,
                        cong_hien = cong_hien + ?,
                        linh_van_thach = linh_van_thach + ?,
                        manh_thien_dao = manh_thien_dao + ?,
                        cam_pity = ?,
                        titles_json = ?,
                        last_action_ts = ?,
                        updated_at = ?
                    WHERE guild_id = ? AND user_id = ?
                    """,
                    (
                        int(rw["huyen_thiet"]),
                        int(rw["linh_tran"]),
                        int(rw["cong_hien"]),
                        int(rw["linh_van_thach"]),
                        int(rw["manh_thien_dao"]),
                        int(rw["cam_pity_after"]),
                        json.dumps(titles, ensure_ascii=False),
                        now,
                        now,
                        gid,
                        uid,
                    ),
                )
                self._advance_daily_quest_locked(conn, gid, uid, "boss_wins", 1, now)

                member_rewards.append(
                    {
                        "user_id": uid,
                        "name": name,
                        "is_mvp": is_mvp,
                        "sc_gained": final_sc,
                        "balance_after": bal_after,
                        "tuvi_gained": final_tuvi,
                        "huyen_thiet": int(rw["huyen_thiet"]),
                        "linh_tran": int(rw["linh_tran"]),
                        "cong_hien": int(rw["cong_hien"]),
                        "linh_van_thach": int(rw["linh_van_thach"]),
                        "manh_thien_dao": int(rw["manh_thien_dao"]),
                        "items": kept_items,
                        "auto_dismantled": len(dismantled_items),
                        "auto_dismantled_details": dismantled_items,
                        "auto_dust": auto_dust,
                        "cam_pity_after": int(rw["cam_pity_after"]),
                        "pity_triggered": bool(rw["pity_triggered"]),
                        "title_id": t_id,
                        "title_unlocked": title_unlocked,
                        "tickets_left": new_tickets_left,
                    }
                )

            return {
                "run_id": run_id,
                "guild_id": gid,
                "dungeon_id": str(dungeon["id"]),
                "dungeon": dungeon,
                "host_user_id": host_uid,
                "week": week,
                "won": won,
                "tickets_consumed": tickets_consumed,
                "battle": battle,
                "mvp_user_id": battle.mvp_user_id,
                "member_rewards": member_rewards,
            }

    # =========================================================================
    # NHIỆM VỤ TÔNG MÔN & SHOP CỐNG HIẾN & ADMIN
    # =========================================================================

    def get_daily_quests_state(
        self, guild_id: int | str, user_id: int | str
    ) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        today = _vn_date_str(now)
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            _, prog, _, _ = self._compute_stats_and_sync_power_locked(
                conn, gid, uid, char_row, now
            )
            row = conn.execute(
                "SELECT quests_json, claimed FROM pve_daily WHERE guild_id = ? AND user_id = ? AND date = ?",
                (gid, uid, today),
            ).fetchone()
            if row is None:
                quests = generate_daily_quests(gid, uid, today)
                conn.execute(
                    "INSERT INTO pve_daily (guild_id, user_id, date, quests_json, claimed) VALUES (?, ?, ?, ?, 0)",
                    (gid, uid, today, json.dumps(quests, ensure_ascii=False)),
                )
                claimed = False
            else:
                quests = json.loads(row["quests_json"] or "[]")
                claimed = bool(row["claimed"])

        return {
            "date": today,
            "quests": quests,
            "all_completed": are_all_quests_completed(quests),
            "claimed": claimed,
            "reward_preview": compute_daily_quest_reward(prog.level),
        }

    def claim_daily_quests_reward(
        self, guild_id: int | str, user_id: int | str
    ) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        today = _vn_date_str(now)
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            stats, prog, _, _ = self._compute_stats_and_sync_power_locked(
                conn, gid, uid, char_row, now
            )
            row = conn.execute(
                "SELECT quests_json, claimed FROM pve_daily WHERE guild_id = ? AND user_id = ? AND date = ?",
                (gid, uid, today),
            ).fetchone()
            if row is None:
                raise PveError("Bạn chưa mở bảng Nhiệm Vụ Tông Môn hôm nay.")
            if int(row["claimed"]):
                raise PveError("Bạn đã nhận thưởng Nhiệm Vụ Tông Môn hôm nay rồi.")
            quests = json.loads(row["quests_json"] or "[]")
            if not are_all_quests_completed(quests):
                raise PveError(
                    "Bạn cần hoàn thành đủ 3/3 Nhiệm Vụ Tông Môn mới có thể nhận thưởng."
                )

            rw = compute_daily_quest_reward(prog.level)
            cur = conn.execute(
                "UPDATE pve_daily SET claimed = 1 WHERE guild_id = ? AND user_id = ? AND date = ? AND claimed = 0",
                (gid, uid, today),
            )
            if cur.rowcount != 1:
                raise PveError("Phần thưởng đã được nhận trước đó.")
            conn.execute(
                """INSERT INTO pve_spirit_body(guild_id,user_id,daily_train_pts,updated_at) VALUES(?,?,1,?)
                   ON CONFLICT(guild_id,user_id) DO UPDATE SET daily_train_pts=MIN(?,daily_train_pts+1),
                   updated_at=excluded.updated_at""",
                (gid, uid, now, spirit.MAX_TRAINING),
            )

            final_sc, bal_after = self._credit_sc_locked(
                conn,
                gid,
                uid,
                rw["raw_sc"],
                reward_pct=stats.reward_pct,
                sc_bonus_pct=stats.sc_bonus_pct,
                tx_type="pve_reward",
                source=f"nhiem_vu_tong_mon:{today}",
                now=now,
            )
            final_tuvi, _, _ = self._add_pve_tuvi_locked(
                conn, gid, uid, rw["raw_tuvi"], reward_pct=stats.reward_pct, now=now
            )
            conn.execute(
                """
                UPDATE pve_characters
                SET huyen_thiet = huyen_thiet + ?, hoi_linh_dan = hoi_linh_dan + ?, updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (rw["huyen_thiet"], rw["hoi_linh_dan"], now, gid, uid),
            )
            self._compute_stats_and_sync_power_locked(conn, gid, uid, char_row, now)
            return {
                "sc_gained": final_sc,
                "balance_after": bal_after,
                "tuvi_gained": final_tuvi,
                "huyen_thiet": rw["huyen_thiet"],
                "hoi_linh_dan": rw["hoi_linh_dan"],
            }

    def get_cong_hien_shop_state(
        self, guild_id: int | str, user_id: int | str
    ) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        week = _vn_iso_week_str(now)
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            w_row = conn.execute(
                "SELECT purchases_json FROM pve_weekly WHERE guild_id = ? AND user_id = ? AND week = ?",
                (gid, uid, week),
            ).fetchone()
            purchases = json.loads(w_row["purchases_json"] or "{}") if w_row else {}
            try:
                titles = json.loads(char_row["titles_json"] or "{}")
            except Exception:
                titles = {}

        return {
            "week": week,
            "cong_hien": int(char_row["cong_hien"]),
            "purchases": purchases,
            "titles": titles,
            "catalog": get_game_data().economy["cong_hien_shop"],
        }

    def buy_cong_hien_item(
        self,
        guild_id: int | str,
        user_id: int | str,
        shop_key: str,
        *,
        chosen_slot: str | None = None,
        seed: int | None = None,
    ) -> dict[str, Any]:
        gd = get_game_data()
        catalog = gd.economy["cong_hien_shop"]
        if shop_key not in catalog:
            raise PveError("Vật phẩm Shop Cống Hiến không tồn tại.")
        item_cfg = catalog[shop_key]

        if shop_key == "cam_ruong_chon_o" and (
            not chosen_slot or chosen_slot not in SLOT_IDS
        ):
            raise PveError("Hãy chọn vị trí trang bị muốn mở từ Cam Bảo Rương.")

        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        week = _vn_iso_week_str(now)
        _ = seed

        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            _, prog, _, _ = self._compute_stats_and_sync_power_locked(
                conn, gid, uid, char_row, now
            )

            cost = int(item_cfg["cost"])
            if int(char_row["cong_hien"]) < cost:
                raise PveError(
                    f"Không đủ Điểm Cống Hiến: cần **{cost}**, hiện có **{char_row['cong_hien']}**."
                )

            w_row = conn.execute(
                "SELECT purchases_json FROM pve_weekly WHERE guild_id = ? AND user_id = ? AND week = ?",
                (gid, uid, week),
            ).fetchone()
            purchases = json.loads(w_row["purchases_json"] or "{}") if w_row else {}
            bought_cnt = int(purchases.get(shop_key, 0))
            limit = int(item_cfg["weekly_limit"])
            if bought_cnt >= limit:
                raise PveError(
                    f"Bạn đã mua tối đa **{limit}/{limit}** lần vật phẩm này trong tuần `{week}`."
                )

            try:
                titles = json.loads(char_row["titles_json"] or "{}")
            except Exception:
                titles = {}
            if item_cfg.get("lifetime_once") and item_cfg["title_id"] in titles:
                raise PveError("Bạn đã sở hữu vĩnh viễn danh hiệu này rồi.")

            granted_item: dict[str, Any] | None = None
            stored_chest: dict[str, Any] | None = None
            if shop_key in {
                "hat_giong_ky_uc",
                "pet_food_small",
                "pet_food_large",
                "linh_van_thach",
            }:
                conn.execute(
                    f"UPDATE pve_characters SET cong_hien = cong_hien - ?, {shop_key} = {shop_key} + 1, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (cost, now, gid, uid),
                )
            elif shop_key == "ho_phu":
                conn.execute(
                    "UPDATE pve_characters SET cong_hien = cong_hien - ?, ho_phu = ho_phu + 1, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (cost, now, gid, uid),
                )
            elif shop_key == "manh_thien_dao":
                conn.execute(
                    "UPDATE pve_characters SET cong_hien = cong_hien - ?, manh_thien_dao = manh_thien_dao + 1, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (cost, now, gid, uid),
                )
            elif shop_key == "hoi_linh_dan":
                conn.execute(
                    "UPDATE pve_characters SET cong_hien = cong_hien - ?, hoi_linh_dan = hoi_linh_dan + 1, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (cost, now, gid, uid),
                )
            elif shop_key == "danh_hieu_do_long_gia":
                titles[str(item_cfg["title_id"])] = {"expires_at": 0}
                conn.execute(
                    "UPDATE pve_characters SET cong_hien = cong_hien - ?, titles_json = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (cost, json.dumps(titles, ensure_ascii=False), now, gid, uid),
                )
            elif shop_key == "cam_ruong_chon_o":
                self._grant_chests_locked(
                    conn,
                    gid,
                    uid,
                    ["cam_ruong_chon_o"],
                    raid_level=max(1, prog.level),
                    reward_mult=1.0,
                    chosen_slot=chosen_slot,
                    source="cong_hien_shop",
                    now=now,
                )
                stored_chest = {
                    "chest_id": "cam_ruong_chon_o",
                    "chosen_slot": chosen_slot,
                }
                conn.execute(
                    "UPDATE pve_characters SET cong_hien = cong_hien - ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (cost, now, gid, uid),
                )

            purchases[shop_key] = bought_cnt + 1
            conn.execute(
                """
                INSERT INTO pve_weekly (guild_id, user_id, week, purchases_json)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(guild_id, user_id, week) DO UPDATE SET purchases_json = excluded.purchases_json
                """,
                (gid, uid, week, json.dumps(purchases, ensure_ascii=False)),
            )

            return {
                "shop_key": shop_key,
                "item_cfg": item_cfg,
                "cost": cost,
                "cong_hien_after": int(char_row["cong_hien"]) - cost,
                "granted_item": granted_item,
                "stored_chest": stored_chest,
            }

    # =========================================================================
    # TÚI ĐỒ PvE & BẢO RƯƠNG LƯU KHO (/pve tui)
    # =========================================================================

    CHEST_DISPLAY_ORDER: tuple[str, ...] = (
        "thien_dao",
        "kim",
        "cam_ruong_chon_o",
        "ngan",
        "dong",
    )

    @staticmethod
    def _chest_display_name(chest_id: str) -> str:
        gd = get_game_data()
        if chest_id == "cam_ruong_chon_o":
            return str(gd.economy["cong_hien_shop"]["cam_ruong_chon_o"]["name"])
        cfg = gd.drop_tables["chests"].get(chest_id)
        return str(cfg["name"]) if cfg else str(chest_id)

    def _grant_chests_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        chest_ids: list[str],
        *,
        raid_level: int = 10,
        reward_mult: float = 1.0,
        chosen_slot: str | None = None,
        source: str = "raid",
        now: int,
    ) -> list[int]:
        inserted_ids: list[int] = []
        eff_lv = max(1, min(50, int(raid_level)))
        eff_mult = max(0.1, float(reward_mult))
        for cid in chest_ids:
            cur = conn.execute(
                """
                INSERT INTO pve_chests (
                    guild_id, user_id, chest_id, raid_level, reward_mult, chosen_slot, source, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (gid, uid, str(cid), eff_lv, eff_mult, chosen_slot, str(source), now),
            )
            inserted_ids.append(int(cur.lastrowid or 0))
        return inserted_ids

    def get_pve_inventory(
        self, guild_id: int | str, user_id: int | str
    ) -> dict[str, Any]:
        """Truy vấn Túi Đồ PvE riêng biệt (Bảo Rương chưa mở, Tài nguyên Lò Rèn/Tông Môn & Đan dược PvE)."""
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            stamina, _, _ = self._sync_stamina_locked(conn, gid, uid, char_row, now)
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            _, prog, realm_info, _ = self._compute_stats_and_sync_power_locked(
                conn, gid, uid, char_row, now
            )
            w_row = self.eco_db._ensure_wallet_row(conn, gid, uid, now)
            inv_count = int(
                conn.execute(
                    "SELECT COUNT(*) AS cnt FROM pve_items WHERE guild_id = ? AND user_id = ?",
                    (gid, uid),
                ).fetchone()["cnt"]
            )
            chest_rows = conn.execute(
                """
                SELECT chest_id, COUNT(*) AS cnt, MIN(raid_level) AS min_lv, MAX(raid_level) AS max_lv,
                       MAX(reward_mult) AS max_mult
                FROM pve_chests
                WHERE guild_id = ? AND user_id = ?
                GROUP BY chest_id
                """,
                (gid, uid),
            ).fetchall()
            slot_rows = conn.execute(
                """
                SELECT chosen_slot, COUNT(*) AS cnt
                FROM pve_chests
                WHERE guild_id = ? AND user_id = ? AND chest_id = 'cam_ruong_chon_o' AND chosen_slot IS NOT NULL
                GROUP BY chosen_slot
                """,
                (gid, uid),
            ).fetchall()
            shop_items = {
                "pve_dai_hoan_dan": self._count_shop_item_locked(
                    conn, gid, uid, "pve_dai_hoan_dan"
                ),
                "pve_thien_cong_phu": self._count_shop_item_locked(
                    conn, gid, uid, "pve_thien_cong_phu"
                ),
                "pve_hoi_linh_dan": self._count_shop_item_locked(
                    conn, gid, uid, "pve_hoi_linh_dan"
                ),
                "pve_chuyen_tu_dan": self._count_shop_item_locked(
                    conn, gid, uid, "pve_chuyen_tu_dan"
                ),
            }

        raw_by_id = {str(r["chest_id"]): r for r in chest_rows}
        cam_slots = {str(r["chosen_slot"]): int(r["cnt"]) for r in slot_rows}
        chests_list: list[dict[str, Any]] = []
        seen: set[str] = set()
        for cid in list(self.CHEST_DISPLAY_ORDER) + [
            k for k in raw_by_id if k not in self.CHEST_DISPLAY_ORDER
        ]:
            if cid in seen:
                continue
            seen.add(cid)
            r = raw_by_id.get(cid)
            cnt = int(r["cnt"]) if r is not None else 0
            chests_list.append(
                {
                    "chest_id": cid,
                    "name": self._chest_display_name(cid),
                    "count": cnt,
                    "min_level": int(r["min_lv"]) if r is not None else 0,
                    "max_level": int(r["max_lv"]) if r is not None else 0,
                    "max_mult": float(r["max_mult"]) if r is not None else 1.0,
                    "chosen_slots": cam_slots if cid == "cam_ruong_chon_o" else {},
                }
            )

        return {
            "guild_id": gid,
            "user_id": uid,
            "school_id": char_row["school_id"],
            "level": prog.level,
            "realm": realm_info,
            "stamina": stamina,
            "stamina_max": _cfg_int("stamina_max", 120),
            "wallet_balance": int(w_row["balance"]),
            "inv_count": inv_count,
            "inv_cap": int(char_row["inv_cap"]),
            "cam_pity": int(char_row["cam_pity"]),
            "chests": chests_list,
            "chests_by_type": {
                c["chest_id"]: c["count"] for c in chests_list if c["count"] > 0
            },
            "total_chests": sum(c["count"] for c in chests_list),
            "resources": {
                "huyen_thiet": int(char_row["huyen_thiet"]),
                "linh_tran": int(char_row["linh_tran"]),
                "cong_hien": int(char_row["cong_hien"]),
                "manh_thien_dao": int(char_row["manh_thien_dao"]),
                **{
                    k: int(char_row[k])
                    for k in (
                        "linh_van_thach",
                        "hat_giong_ky_uc",
                        "pet_food_small",
                        "pet_food_large",
                    )
                },
                "hoi_linh_dan": int(char_row["hoi_linh_dan"]),
                "ho_phu": int(char_row["ho_phu"]),
            },
            "shop_items": shop_items,
        }

    def open_stored_chests(
        self,
        guild_id: int | str,
        user_id: int | str,
        chest_id: str,
        count: int = 1,
        *,
        seed: int | None = None,
    ) -> dict[str, Any]:
        """Mở nguyên tử 1–10 Bảo Rương đang lưu trong Túi PvE (`/pve tui`)."""
        gd = get_game_data()
        valid_chests = set(gd.drop_tables["chests"].keys()) | {"cam_ruong_chon_o"}
        if chest_id not in valid_chests:
            raise PveError(f"Loại Bảo Rương không hợp lệ: `{chest_id}`.")
        qty = max(1, min(10, int(count)))
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        rng = random.Random(
            seed if seed is not None else random.SystemRandom().getrandbits(64)
        )
        pity_threshold = int(gd.drop_tables["cam_pity_threshold"])

        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            if not char_row["school_id"]:
                raise PveError(
                    "Bạn chưa chọn Lưu Phái. Hãy dùng `/pve nhanvat` để nhập môn trước khi khai ấn Bảo Rương!"
                )
            stats, prog, _, _ = self._compute_stats_and_sync_power_locked(
                conn, gid, uid, char_row, now
            )

            rows = conn.execute(
                """
                SELECT id, raid_level, reward_mult, chosen_slot, source
                FROM pve_chests
                WHERE guild_id = ? AND user_id = ? AND chest_id = ?
                ORDER BY id ASC
                LIMIT ?
                """,
                (gid, uid, chest_id, qty),
            ).fetchall()
            if not rows:
                raise PveError(
                    f"Bạn không còn **{self._chest_display_name(chest_id)}** nào trong Túi PvE."
                )

            popped_ids = [int(r["id"]) for r in rows]
            placeholders = ", ".join("?" for _ in popped_ids)
            conn.execute(
                f"DELETE FROM pve_chests WHERE id IN ({placeholders})", popped_ids
            )

            total_raw_sc = 0
            total_stones = 0
            total_shards = 0
            all_items: list[dict[str, Any]] = []
            cur_pity = int(char_row["cam_pity"])
            pity_triggered = False
            chest_levels: list[int] = []
            chosen_slots: list[str] = []

            for r in rows:
                r_lv = int(r["raid_level"])
                r_mult = float(r["reward_mult"])
                c_slot = r["chosen_slot"]
                chest_levels.append(r_lv)

                if chest_id == "cam_ruong_chon_o":
                    eff_slot = str(c_slot) if c_slot in SLOT_IDS else None
                    if eff_slot:
                        chosen_slots.append(eff_slot)
                    it = generate_item(
                        max(prog.level, r_lv),
                        "cam",
                        rng,
                        slot=eff_slot,
                        school_id=char_row["school_id"],
                        now_ts=now,
                    )
                    all_items.append(it)
                else:
                    pity_before = cur_pity
                    c_loot = open_raid_chest(
                        chest_id,
                        r_lv,
                        rng,
                        player_level=max(prog.level, r_lv),
                        school_id=char_row["school_id"],
                        mf_pct=stats.mf,
                        cam_pity=cur_pity,
                        reward_mult=r_mult,
                        now_ts=now,
                    )
                    cur_pity = c_loot.cam_pity_after
                    if pity_before >= pity_threshold - 1 and cur_pity == 0:
                        pity_triggered = True
                    total_raw_sc += c_loot.raw_sc
                    total_stones += c_loot.huyen_thiet
                    total_shards += c_loot.manh_thien_dao
                    all_items.extend(c_loot.items)

            opened_count = len(rows)
            if total_raw_sc > 0:
                final_sc, bal_after = self._credit_sc_locked(
                    conn,
                    gid,
                    uid,
                    total_raw_sc,
                    reward_pct=stats.reward_pct,
                    sc_bonus_pct=stats.sc_bonus_pct,
                    tx_type="pve_chest_open",
                    source=f"pve_tui:{chest_id}:x{opened_count}",
                    meta={
                        "chest_id": chest_id,
                        "count": opened_count,
                        "levels": chest_levels,
                    },
                    now=now,
                )
            else:
                final_sc = 0
                w_row = self.eco_db._ensure_wallet_row(conn, gid, uid, now)
                bal_after = int(w_row["balance"])

            kept_items, dismantled_items, dust_from_auto = (
                self._store_or_autodismantle_items_locked(
                    conn,
                    gid,
                    uid,
                    char_row,
                    all_items,
                    now,
                    allow_rare_overcap=True,
                )
            )

            conn.execute(
                """
                UPDATE pve_characters
                SET huyen_thiet = huyen_thiet + ?, manh_thien_dao = manh_thien_dao + ?,
                    cam_pity = ?, last_action_ts = ?, updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (total_stones, total_shards, cur_pity, now, now, gid, uid),
            )

            remaining_of_type = int(
                conn.execute(
                    "SELECT COUNT(*) AS cnt FROM pve_chests WHERE guild_id = ? AND user_id = ? AND chest_id = ?",
                    (gid, uid, chest_id),
                ).fetchone()["cnt"]
            )
            total_chests_after = int(
                conn.execute(
                    "SELECT COUNT(*) AS cnt FROM pve_chests WHERE guild_id = ? AND user_id = ?",
                    (gid, uid),
                ).fetchone()["cnt"]
            )

        highest_rarity = "lam"
        if all_items:
            highest_rarity = max(
                (str(it.get("rarity", "pham")) for it in all_items),
                key=lambda r_id: RARITY_INDEX.get(r_id, 0),
            )
        elif chest_id == "cam_ruong_chon_o":
            highest_rarity = "cam"

        return {
            "chest_id": chest_id,
            "chest_name": self._chest_display_name(chest_id),
            "opened_count": opened_count,
            "sc_gained": final_sc,
            "balance_after": bal_after,
            "stones_gained": total_stones,
            "shards_gained": total_shards,
            "auto_dust": dust_from_auto,
            "kept_items": kept_items,
            "auto_dismantled": dismantled_items,
            "all_rolled_items": all_items,
            "highest_rarity": highest_rarity,
            "pity_triggered": pity_triggered,
            "cam_pity_after": cur_pity,
            "remaining_of_type": remaining_of_type,
            "total_chests_after": total_chests_after,
            "chest_levels": chest_levels,
            "chosen_slots": chosen_slots,
        }

    def _ensure_shop_item_id_locked(
        self, conn: sqlite3.Connection, gid: str, effect_code: str, now: int
    ) -> int:
        """Tìm ID vật phẩm Shop theo `effect_code` trong guild; tự khởi tạo từ `DEFAULT_SHOP_CATALOG` nếu chưa có."""
        row = conn.execute(
            "SELECT id FROM shop_items WHERE guild_id = ? AND effect_code = ? ORDER BY id ASC LIMIT 1",
            (gid, effect_code),
        ).fetchone()
        if row is not None:
            return int(row["id"])
        catalog_entry = next(
            (e for e in DEFAULT_SHOP_CATALOG if e.get("effect_code") == effect_code),
            None,
        )
        if catalog_entry is None:
            raise PveError(f"Không tìm thấy định nghĩa vật phẩm Shop: `{effect_code}`.")
        cur = conn.execute(
            """
            INSERT INTO shop_items (
                guild_id, name, description, price, item_type, role_id, stock, max_per_user,
                enabled, effect_code, effect_meta, created_at
            ) VALUES (?, ?, ?, ?, ?, NULL, -1, ?, 1, ?, ?, ?)
            """,
            (
                gid,
                str(catalog_entry["name"]),
                str(catalog_entry["description"]),
                int(catalog_entry["price"]),
                str(catalog_entry["item_type"]),
                int(catalog_entry["max_per_user"]),
                effect_code,
                json.dumps(catalog_entry.get("effect_meta") or {}, ensure_ascii=False),
                now,
            ),
        )
        return int(cur.lastrowid)

    def admin_give_resource(
        self,
        guild_id: int | str,
        user_id: int | str,
        resource: str,
        amount: int,
    ) -> dict[str, Any]:
        pve_cols = {
            "huyen_thiet",
            "linh_tran",
            "cong_hien",
            "manh_thien_dao",
            "linh_van_thach",
            "hoi_linh_dan",
            "ho_phu",
        }
        shop_codes = {
            "pve_dai_hoan_dan",
            "pve_thien_cong_phu",
            "pve_hoi_linh_dan",
            "pve_chuyen_tu_dan",
        }
        special = {"stamina", "sc", "tu_vi", "cam_pity", "inv_cap", "tower_floor"}
        allowed = pve_cols | shop_codes | special
        if resource not in allowed:
            raise PveError(f"Tài nguyên không hợp lệ: {resource}")

        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        delta = int(amount)
        value_after: int = 0

        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            if resource == "stamina":
                cur, new_ts, _ = self._sync_stamina_locked(
                    conn, gid, uid, char_row, now
                )
                st_max = _cfg_int("stamina_max", 120)
                new_val = max(0, cur + delta)
                final_ts = (
                    now
                    if (cur >= st_max and new_val < st_max) or new_val >= st_max
                    else new_ts
                )
                conn.execute(
                    "UPDATE pve_characters SET stamina = ?, stamina_ts = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (new_val, final_ts, now, gid, uid),
                )
                value_after = new_val
            elif resource in pve_cols:
                new_val = max(0, int(char_row[resource]) + delta)
                conn.execute(
                    f"UPDATE pve_characters SET {resource} = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (new_val, now, gid, uid),
                )
                value_after = new_val
            elif resource == "cam_pity":
                max_pity = int(get_game_data().drop_tables["cam_pity_threshold"])
                new_val = max(0, min(max_pity, int(char_row["cam_pity"]) + delta))
                conn.execute(
                    "UPDATE pve_characters SET cam_pity = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (new_val, now, gid, uid),
                )
                value_after = new_val
            elif resource == "inv_cap":
                new_val = max(20, min(500, int(char_row["inv_cap"]) + delta))
                conn.execute(
                    "UPDATE pve_characters SET inv_cap = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (new_val, now, gid, uid),
                )
                value_after = new_val
            elif resource == "tower_floor":
                new_val = max(1, min(50, int(char_row["tower_floor"]) + delta))
                conn.execute(
                    "UPDATE pve_characters SET tower_floor = ?, floor_wins = 0, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (new_val, now, gid, uid),
                )
                value_after = new_val
            elif resource == "sc":
                w_row = self.eco_db._ensure_wallet_row(conn, gid, uid, now)
                bal_before = int(w_row["balance"])
                bal_after = max(0, bal_before + delta)
                actual_delta = bal_after - bal_before
                conn.execute(
                    "UPDATE wallets SET balance = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (bal_after, now, gid, uid),
                )
                if actual_delta != 0:
                    self.eco_db._insert_tx(
                        conn,
                        gid=gid,
                        uid=uid,
                        delta=actual_delta,
                        balance_after=bal_after,
                        tx_type="admin_give" if actual_delta > 0 else "admin_take",
                        source="pve_admin_give",
                        meta={"requested_delta": delta},
                        now=now,
                    )
                value_after = bal_after
            elif resource == "tu_vi":
                c_row = self.eco_db._ensure_cultivation_row(conn, gid, uid, now)
                new_exp = max(0, int(c_row["exp"]) + delta)
                conn.execute(
                    "UPDATE user_cultivation SET exp = ?, last_exp_ts = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                    (new_exp, now, now, gid, uid),
                )
                self._compute_stats_and_sync_power_locked(conn, gid, uid, char_row, now)
                value_after = new_exp
            elif resource in shop_codes:
                if delta > 0:
                    shop_item_id = self._ensure_shop_item_id_locked(
                        conn, gid, resource, now
                    )
                    conn.execute(
                        """
                        INSERT INTO user_inventory (guild_id, user_id, item_id, quantity, acquired_at)
                        VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(guild_id, user_id, item_id) DO UPDATE SET
                            quantity = quantity + excluded.quantity, acquired_at = excluded.acquired_at
                        """,
                        (gid, uid, shop_item_id, delta, now),
                    )
                elif delta < 0:
                    stacks = conn.execute(
                        """
                        SELECT ui.item_id, ui.quantity FROM user_inventory ui
                        JOIN shop_items si ON si.id = ui.item_id
                        WHERE ui.guild_id = ? AND ui.user_id = ? AND si.guild_id = ? AND si.effect_code = ?
                        ORDER BY ui.item_id
                        """,
                        (gid, uid, gid, resource),
                    ).fetchall()
                    remaining = -delta
                    for stack in stacks:
                        key = (gid, uid, stack["item_id"])
                        qty = int(stack["quantity"])
                        if qty <= remaining:
                            conn.execute(
                                "DELETE FROM user_inventory WHERE guild_id = ? AND user_id = ? AND item_id = ?",
                                key,
                            )
                            remaining -= qty
                            if not remaining:
                                break
                        else:
                            conn.execute(
                                "UPDATE user_inventory SET quantity = ? WHERE guild_id = ? AND user_id = ? AND item_id = ?",
                                (qty - remaining, *key),
                            )
                            break
                value_after = self._count_shop_item_locked(conn, gid, uid, resource)

        st = self.get_character_state(guild_id, user_id)
        st["value_after"] = value_after
        return st

    def admin_give_items(
        self,
        guild_id: int | str,
        user_id: int | str,
        *,
        rarity: str = "cam",
        slot: str | None = None,
        base_type: str | None = None,
        ilv: int | None = None,
        enhance: int = 0,
        count: int = 1,
        unique_id: str | None = None,
        set_id: str | None = None,
        seed: int | None = None,
    ) -> list[dict[str, Any]]:
        """Admin tạo và trao trực tiếp 1–10 Pháp Bảo tùy chỉnh (thường / Set / Unique Cam & Đỏ), vượt trần kho."""
        gd = get_game_data()
        qty = max(1, min(10, int(count)))
        if unique_id and set_id:
            raise PveError(
                "Chỉ chọn một trong hai: Pháp Bảo Unique hoặc Bộ Trang Phục (Set)."
            )
        if unique_id and unique_id not in gd.uniques:
            raise PveError(f"Pháp Bảo Unique không tồn tại: `{unique_id}`.")
        if set_id and set_id not in gd.sets:
            raise PveError(f"Bộ Trang Phục (Set) không tồn tại: `{set_id}`.")
        if not unique_id and not set_id and rarity not in RARITY_IDS:
            raise PveError(f"Phẩm màu không hợp lệ: `{rarity}`.")

        eff_slot = slot
        eff_base = base_type
        if eff_base and not unique_id and not set_id:
            if eff_base in gd.weapons:
                if eff_slot and eff_slot != "weapon":
                    raise PveError(
                        "Loại vũ khí này thuộc ô **Vũ Khí Chính**, không khớp vị trí bạn chọn."
                    )
                eff_slot = "weapon"
            elif eff_base in gd.offhands:
                if eff_slot and eff_slot != "offhand":
                    raise PveError(
                        "Loại binh khí này thuộc ô **Vũ Khí Phụ**, không khớp vị trí bạn chọn."
                    )
                eff_slot = "offhand"
            else:
                raise PveError(f"Loại binh khí không tồn tại: `{eff_base}`.")

        if eff_slot and eff_slot not in SLOT_IDS:
            raise PveError(f"Vị trí trang bị không hợp lệ: `{eff_slot}`.")
        if set_id and eff_slot and eff_slot not in SET_SLOT_IDS:
            raise PveError(
                "Bộ Trang Phục (Set) chỉ gồm 4 vị trí: **Mũ, Quần Áo, Giày, Dây Chuyền**."
            )

        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        rng = random.Random(
            seed if seed is not None else random.SystemRandom().getrandbits(64)
        )

        created: list[dict[str, Any]] = []
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            _, prog, _, _ = self._compute_stats_and_sync_power_locked(
                conn, gid, uid, char_row, now
            )
            eff_ilv = max(1, min(50, int(ilv) if ilv is not None else prog.level))

            for _ in range(qty):
                picked_unique = unique_id
                if not picked_unique and not set_id and rarity == "do":
                    pool = list(gd.uniques_cfg["mythic_pool"])
                    if eff_slot:
                        filtered = [
                            u for u in pool if gd.uniques[u]["slot"] == eff_slot
                        ]
                        if eff_base:
                            filtered = [
                                u
                                for u in filtered
                                if gd.uniques[u]["base_type"] == eff_base
                            ]
                        if filtered:
                            picked_unique = rng.choice(filtered)
                    else:
                        picked_unique = rng.choice(pool)

                item = generate_item(
                    eff_ilv,
                    rarity,
                    rng,
                    slot=eff_slot,
                    base_type=eff_base,
                    school_id=char_row["school_id"],
                    set_id=None if picked_unique else set_id,
                    unique_id=picked_unique,
                    now_ts=now,
                )
                max_enh = int(gd.rarities[str(item["rarity"])]["max_enhance"])
                eff_enh = max(0, min(max_enh, int(enhance)))
                item["enhance"] = eff_enh
                self._insert_item_locked(conn, gid, uid, item, now)
                created.append(item)

        return created

    def admin_give_set(
        self,
        guild_id: int | str,
        user_id: int | str,
        set_id: str,
        *,
        ilv: int | None = None,
        enhance: int = 0,
        seed: int | None = None,
    ) -> list[dict[str, Any]]:
        """Admin trao trọn bộ 4 mảnh Set Tím (Mũ, Quần Áo, Giày, Dây Chuyền) cho thành viên."""
        gd = get_game_data()
        if set_id not in gd.sets:
            raise PveError(f"Bộ Trang Phục không tồn tại: `{set_id}`.")
        scfg = gd.sets[set_id]
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        rng = random.Random(
            seed if seed is not None else random.SystemRandom().getrandbits(64)
        )
        max_enh = int(gd.rarities["tim"]["max_enhance"])
        eff_enh = max(0, min(max_enh, int(enhance)))

        created: list[dict[str, Any]] = []
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            eff_ilv = max(
                1, min(50, int(ilv) if ilv is not None else int(scfg["boss_floor"]))
            )
            for slot_id in SET_SLOT_IDS:
                item = generate_item(
                    eff_ilv,
                    "tim",
                    rng,
                    slot=slot_id,
                    set_id=set_id,
                    school_id=char_row["school_id"],
                    now_ts=now,
                )
                item["enhance"] = eff_enh
                self._insert_item_locked(conn, gid, uid, item, now)
                created.append(item)
        return created

    def admin_give_raid_chests(
        self,
        guild_id: int | str,
        user_id: int | str,
        chest_id: str,
        *,
        count: int = 1,
        raid_level: int | None = None,
        seed: int | None = None,
    ) -> dict[str, Any]:
        """Admin trao 1–10 Bảo Rương Hung Thú vào Túi PvE (`/pve tui`) để thành viên tự khai ấn."""
        gd = get_game_data()
        chests_cfg = gd.drop_tables["chests"]
        if chest_id not in chests_cfg:
            raise PveError(f"Loại Bảo Rương không hợp lệ: `{chest_id}`.")
        qty = max(1, min(10, int(count)))
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())

        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            _, prog, _, _ = self._compute_stats_and_sync_power_locked(
                conn, gid, uid, char_row, now
            )
            eff_raid_lv = max(
                10,
                min(
                    50,
                    int(raid_level) if raid_level is not None else max(10, prog.level),
                ),
            )

            self._grant_chests_locked(
                conn,
                gid,
                uid,
                [chest_id] * qty,
                raid_level=eff_raid_lv,
                reward_mult=1.0,
                source=f"admin_givechest:{chest_id}",
                now=now,
            )
            total_of_type = int(
                conn.execute(
                    "SELECT COUNT(*) AS cnt FROM pve_chests WHERE guild_id = ? AND user_id = ? AND chest_id = ?",
                    (gid, uid, chest_id),
                ).fetchone()["cnt"]
            )
            total_chests = int(
                conn.execute(
                    "SELECT COUNT(*) AS cnt FROM pve_chests WHERE guild_id = ? AND user_id = ?",
                    (gid, uid),
                ).fetchone()["cnt"]
            )

        return {
            "chest_id": chest_id,
            "chest_name": str(chests_cfg[chest_id]["name"]),
            "count": qty,
            "raid_level": eff_raid_lv,
            "stored": True,
            "total_of_type": total_of_type,
            "total_chests": total_chests,
        }

    def admin_manage_title(
        self,
        guild_id: int | str,
        user_id: int | str,
        title_id: str,
        *,
        action: str = "grant",
        duration_sec: int = 0,
    ) -> dict[str, Any]:
        """Admin trao hoặc gỡ Danh Hiệu PvE (`do_long_gia`, `tram_yeu_gia`, ...)."""
        tid = (title_id or "").strip()
        if not tid:
            raise PveError("Mã danh hiệu không được để trống.")
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            char_row = self._ensure_character_locked(conn, gid, uid, now)
            try:
                titles = json.loads(char_row["titles_json"] or "{}")
            except Exception:
                titles = {}
            if action == "revoke":
                titles.pop(tid, None)
            else:
                exp_ts = (now + int(duration_sec)) if int(duration_sec) > 0 else 0
                titles[tid] = {"expires_at": exp_ts}
            conn.execute(
                "UPDATE pve_characters SET titles_json = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (json.dumps(titles, ensure_ascii=False), now, gid, uid),
            )
        return titles

    def admin_reset_character(self, guild_id: int | str, user_id: int | str) -> None:
        gid, uid = str(guild_id), str(user_id)
        with self.eco_db._lock, self.eco_db._connect(write=True) as conn:
            conn.execute(
                "DELETE FROM pve_items WHERE guild_id = ? AND user_id = ?", (gid, uid)
            )
            conn.execute(
                "DELETE FROM pve_chests WHERE guild_id = ? AND user_id = ?", (gid, uid)
            )
            conn.execute(
                "DELETE FROM pve_boss_sessions WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            )
            conn.execute(
                "DELETE FROM pve_abyss_sessions WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            )
            conn.execute(
                "DELETE FROM pve_abyss_progress WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            )
            conn.execute(
                "DELETE FROM pve_coop_weekly WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            )
            conn.execute(
                "DELETE FROM pve_spirit_body WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            )
            conn.execute(
                "DELETE FROM pve_daily WHERE guild_id = ? AND user_id = ?", (gid, uid)
            )
            conn.execute(
                "DELETE FROM pve_characters WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            )


_PVE_DB_INSTANCE: PveDB | None = None
_PVE_DB_LOCK = threading.Lock()


def get_pve_db() -> PveDB:
    global _PVE_DB_INSTANCE
    with _PVE_DB_LOCK:
        if _PVE_DB_INSTANCE is None:
            _PVE_DB_INSTANCE = PveDB()
        return _PVE_DB_INSTANCE
