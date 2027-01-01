"""Companion ownership, gacha rolling, party bonuses and progression."""

from __future__ import annotations

import json
import random
import sqlite3
import time
from typing import Any

import config
from utils.economy_mixins.common import (
    EconomyError,
    InsufficientFundsError,
    _EconomyMixinBase,
)
from utils.story_pet_data import (
    MYTHIC_PET_IDS,
    PET_DEFS,
    PET_IDS_BY_TIER,
    TIERS,
    compute_effective_roll_rates,
    compute_pet_effects,
    compute_roll_cost,
    costs,
    grow,
    salvage_value,
)

_PROFILE_EXTRA_COLS: tuple[tuple[str, str], ...] = (
    ("pity_epic", "INTEGER NOT NULL DEFAULT 0"),
    ("pity_legendary", "INTEGER NOT NULL DEFAULT 0"),
    ("pity_mythic", "INTEGER NOT NULL DEFAULT 0"),
    ("total_rolls", "INTEGER NOT NULL DEFAULT 0"),
    ("epic_tickets", "INTEGER NOT NULL DEFAULT 0"),
)


class PetsMixin(_EconomyMixinBase):
    @staticmethod
    def _pet_cfg() -> dict[str, Any]:
        raw = config.get_setting("PET_CONFIG", None)
        if isinstance(raw, dict):
            return raw
        return dict(config.DEFAULT_SETTINGS["PET_CONFIG"])

    def _init_companions(self) -> None:
        with self._lock, self._connect(write=True) as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS companion_migrations(version TEXT PRIMARY KEY)"
            )
            if not conn.execute(
                "SELECT 1 FROM companion_migrations WHERE version='companion_v2'"
            ).fetchone():
                conn.execute("DROP TABLE IF EXISTS user_pets")
                conn.execute("DROP TABLE IF EXISTS user_pet_profile")
                conn.execute(
                    """CREATE TABLE user_pet_profile(
                        guild_id TEXT NOT NULL,
                        user_id TEXT NOT NULL,
                        equipped_slots_json TEXT NOT NULL DEFAULT '[]',
                        essence INTEGER NOT NULL DEFAULT 0 CHECK(essence>=0),
                        last_chat_ts INTEGER NOT NULL DEFAULT 0,
                        pity_epic INTEGER NOT NULL DEFAULT 0,
                        pity_legendary INTEGER NOT NULL DEFAULT 0,
                        pity_mythic INTEGER NOT NULL DEFAULT 0,
                        total_rolls INTEGER NOT NULL DEFAULT 0,
                        epic_tickets INTEGER NOT NULL DEFAULT 0,
                        updated_at INTEGER NOT NULL,
                        PRIMARY KEY(guild_id, user_id)
                    )"""
                )
                conn.execute(
                    """CREATE TABLE user_companion_instances(
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        guild_id TEXT NOT NULL,
                        user_id TEXT NOT NULL,
                        pet_id TEXT NOT NULL,
                        tier TEXT NOT NULL,
                        level INTEGER NOT NULL DEFAULT 1 CHECK(level BETWEEN 1 AND 100),
                        exp INTEGER NOT NULL DEFAULT 0 CHECK(exp>=0),
                        ascension_stage INTEGER NOT NULL DEFAULT 0 CHECK(ascension_stage BETWEEN 0 AND 4),
                        locked INTEGER NOT NULL DEFAULT 0,
                        obtained_at INTEGER NOT NULL,
                        updated_at INTEGER NOT NULL
                    )"""
                )
                conn.execute(
                    "CREATE INDEX companion_owner ON user_companion_instances(guild_id,user_id)"
                )
                conn.execute(
                    """CREATE TABLE user_companion_codex(
                        guild_id TEXT NOT NULL,
                        user_id TEXT NOT NULL,
                        pet_id TEXT NOT NULL,
                        first_obtained_at INTEGER NOT NULL,
                        PRIMARY KEY(guild_id, user_id, pet_id)
                    )"""
                )
                conn.execute("INSERT INTO companion_migrations VALUES('companion_v2')")
            else:
                cols = {
                    str(r[1])
                    for r in conn.execute(
                        "PRAGMA table_info(user_pet_profile)"
                    ).fetchall()
                }
                for col, ddl in _PROFILE_EXTRA_COLS:
                    if col not in cols:
                        conn.execute(
                            f"ALTER TABLE user_pet_profile ADD COLUMN {col} {ddl}"
                        )

    @staticmethod
    def _slots(conn: sqlite3.Connection, gid: str, uid: str) -> list[int]:
        row = conn.execute(
            "SELECT equipped_slots_json FROM user_pet_profile WHERE guild_id=? AND user_id=?",
            (gid, uid),
        ).fetchone()
        return json.loads(row[0]) if row else []

    def _has_equipped_species_locked(
        self, conn: sqlite3.Connection, gid: str, uid: str, pet_id: str
    ) -> bool:
        slots = self._slots(conn, gid, uid)
        if not slots:
            return False
        if config.is_feature_enabled("cultivation", True) and "cap_doi_hoan_hao" in (
            self._get_active_destiny_codes_locked(conn, gid, uid, int(time.time()))
        ):
            slots = slots[:2]
        placeholders = ",".join("?" for _ in slots)
        row = conn.execute(
            f"SELECT 1 FROM user_companion_instances WHERE guild_id=? AND user_id=? AND pet_id=? AND id IN ({placeholders}) LIMIT 1",
            (gid, uid, pet_id, *slots),
        ).fetchone()
        return row is not None

    def _check_companion_stories_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        now: int,
        *,
        rally_banner_hit: bool = False,
    ) -> list[dict[str, Any]]:
        if not config.is_feature_enabled("stories", True):
            return []
        cfg = self._story_cfg()
        unlocks: list[dict[str, Any]] = []

        codex_ids = {
            str(r[0])
            for r in conn.execute(
                "SELECT pet_id FROM user_companion_codex WHERE guild_id=? AND user_id=?",
                (gid, uid),
            ).fetchall()
        }
        count = len(codex_ids)
        beast_tier = sum(count >= t for t in (50, 55, 60, 65))
        if beast_tier:
            ev = self._try_unlock_story_locked(
                conn, gid, uid, "beast_call", beast_tier, cfg, now
            )
            if ev:
                unlocks.append(ev)

        mythic_owned = len(codex_ids & MYTHIC_PET_IDS)
        vow_tier = (
            4
            if mythic_owned >= len(MYTHIC_PET_IDS)
            else (2 if mythic_owned >= 1 else 0)
        )
        if vow_tier:
            ev = self._try_unlock_story_locked(
                conn, gid, uid, "unbroken_vow", vow_tier, cfg, now
            )
            if ev:
                unlocks.append(ev)

        if rally_banner_hit:
            ev = self._try_unlock_story_locked(
                conn, gid, uid, "rally_banner", 3, cfg, now
            )
            if ev:
                unlocks.append(ev)

        return unlocks

    def grant_companion(
        self, guild_id: int | str, user_id: int | str, pet_id: str
    ) -> int:
        if pet_id not in PET_DEFS:
            raise EconomyError("Loài không hợp lệ.")
        gid, uid, now = str(guild_id), str(user_id), int(time.time())
        with self._lock, self._connect(write=True) as conn:
            conn.execute(
                "INSERT OR IGNORE INTO user_pet_profile(guild_id,user_id,updated_at) VALUES(?,?,?)",
                (gid, uid, now),
            )
            cur = conn.execute(
                "INSERT INTO user_companion_instances(guild_id,user_id,pet_id,tier,obtained_at,updated_at) VALUES(?,?,?,?,?,?)",
                (gid, uid, pet_id, PET_DEFS[pet_id]["tier"], now, now),
            )
            conn.execute(
                "INSERT OR IGNORE INTO user_companion_codex VALUES(?,?,?,?)",
                (gid, uid, pet_id, now),
            )
            self._check_companion_stories_locked(conn, gid, uid, now)
            return int(cur.lastrowid)

    def get_pet_bag(self, guild_id: int | str, user_id: int | str) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        with self._lock, self._connect(write=False) as conn:
            row = conn.execute(
                "SELECT essence FROM user_pet_profile WHERE guild_id=? AND user_id=?",
                (gid, uid),
            ).fetchone()
            return {
                "essence": row[0] if row else 0,
                "slots": self._slots(conn, gid, uid),
                "pets": [
                    dict(r)
                    for r in conn.execute(
                        "SELECT * FROM user_companion_instances WHERE guild_id=? AND user_id=? ORDER BY id",
                        (gid, uid),
                    )
                ],
                "codex": [
                    r[0]
                    for r in conn.execute(
                        "SELECT pet_id FROM user_companion_codex WHERE guild_id=? AND user_id=?",
                        (gid, uid),
                    )
                ],
            }

    def get_pet_roll_preview(
        self, guild_id: int | str, user_id: int | str
    ) -> dict[str, Any]:
        """Read-only snapshot of roll prices, effective rates, pity counters and tickets."""
        gid, uid = str(guild_id), str(user_id)
        pet_cfg = self._pet_cfg()
        with self._lock, self._connect(write=False) as conn:
            prof = conn.execute(
                """SELECT essence, pity_epic, pity_legendary, pity_mythic, total_rolls, epic_tickets
                   FROM user_pet_profile WHERE guild_id=? AND user_id=?""",
                (gid, uid),
            ).fetchone()
            wallet = conn.execute(
                "SELECT balance FROM wallets WHERE guild_id=? AND user_id=?",
                (gid, uid),
            ).fetchone()
            path_fx = self._path_effects_locked(conn, gid, uid)
            error_pct = float(path_fx.get("error", 0))
            oldest_dream_pct = float(path_fx.get("oldest_dream", 0))
            story_tiers = (
                self._get_unlocked_story_tiers_locked(conn, gid, uid)
                if config.is_feature_enabled("stories", True)
                else {}
            )
            vow_tier = int(story_tiers.get("unbroken_vow", 0))
            rally_active = int(story_tiers.get("rally_banner", 0)) > 0
            acid_equipped = self._has_equipped_species_locked(conn, gid, uid, "acid")

            cost_1, base_1, disc_1 = compute_roll_cost(
                1,
                unbroken_vow_tier=vow_tier,
                oldest_dream_pct=oldest_dream_pct,
                pet_cfg=pet_cfg,
            )
            cost_10, base_10, disc_10 = compute_roll_cost(
                10,
                unbroken_vow_tier=vow_tier,
                oldest_dream_pct=oldest_dream_pct,
                pet_cfg=pet_cfg,
            )
            rates = compute_effective_roll_rates(
                pet_cfg=pet_cfg,
                error_pct=error_pct,
                rally_banner_active=rally_active,
                oldest_dream_pct=oldest_dream_pct,
                acid_active=False,
            )
            acid_rates = compute_effective_roll_rates(
                pet_cfg=pet_cfg,
                error_pct=error_pct,
                rally_banner_active=rally_active,
                oldest_dream_pct=oldest_dream_pct,
                acid_active=True,
            )
            return {
                "roll_1_cost": cost_1,
                "roll_1_base": base_1,
                "roll_1_discount": disc_1,
                "roll_10_cost": cost_10,
                "roll_10_base": base_10,
                "roll_10_discount": disc_10,
                "essence": int(prof["essence"]) if prof else 0,
                "pity_epic": int(prof["pity_epic"]) if prof else 0,
                "pity_legendary": int(prof["pity_legendary"]) if prof else 0,
                "pity_mythic": int(prof["pity_mythic"]) if prof else 0,
                "pity_epic_max": int(pet_cfg.get("pity_epic", 15)),
                "pity_legendary_max": int(pet_cfg.get("pity_legendary", 80)),
                "pity_mythic_max": int(pet_cfg.get("pity_mythic", 800)),
                "total_rolls": int(prof["total_rolls"]) if prof else 0,
                "epic_tickets": int(prof["epic_tickets"]) if prof else 0,
                "epic_ticket_essence_cost": int(
                    pet_cfg.get("epic_ticket_essence_cost", 500)
                ),
                "balance": int(wallet["balance"]) if wallet else 0,
                "error_pct": error_pct,
                "oldest_dream_pct": oldest_dream_pct,
                "rally_banner_active": rally_active,
                "unbroken_vow_tier": vow_tier,
                "acid_equipped": acid_equipped,
                "acid_every_n": int(pet_cfg.get("acid_every_n_rolls", 10)),
                "effective_rates": rates,
                "acid_rates": acid_rates,
            }

    def exchange_essence_for_epic_ticket(
        self, guild_id: int | str, user_id: int | str, quantity: int = 1
    ) -> dict[str, Any]:
        qty = int(quantity)
        if qty < 1 or qty > 20:
            raise EconomyError("Số lượng đổi phải từ 1 đến 20 vé mỗi lần.")
        pet_cfg = self._pet_cfg()
        unit_cost = max(1, int(pet_cfg.get("epic_ticket_essence_cost", 500)))
        total_cost = unit_cost * qty
        gid, uid, now = str(guild_id), str(user_id), int(time.time())
        with self._lock, self._connect(write=True) as conn:
            conn.execute(
                "INSERT OR IGNORE INTO user_pet_profile(guild_id,user_id,updated_at) VALUES(?,?,?)",
                (gid, uid, now),
            )
            updated = conn.execute(
                """UPDATE user_pet_profile
                   SET essence = essence - ?, epic_tickets = epic_tickets + ?, updated_at = ?
                   WHERE guild_id = ? AND user_id = ? AND essence >= ?""",
                (total_cost, qty, now, gid, uid, total_cost),
            ).rowcount
            if not updated:
                row = conn.execute(
                    "SELECT essence FROM user_pet_profile WHERE guild_id=? AND user_id=?",
                    (gid, uid),
                ).fetchone()
                have = int(row["essence"]) if row else 0
                raise EconomyError(
                    f"Cần **{total_cost:,}** Tinh Hoa Linh Thú để đổi {qty} Vé Epic+ (hiện có **{have:,}**)."
                )
            row = conn.execute(
                "SELECT essence, epic_tickets FROM user_pet_profile WHERE guild_id=? AND user_id=?",
                (gid, uid),
            ).fetchone()
            return {
                "quantity": qty,
                "essence_spent": total_cost,
                "essence_left": int(row["essence"]),
                "epic_tickets": int(row["epic_tickets"]),
            }

    @staticmethod
    def _draw_tier(rates: dict[str, float], rng: random.Random) -> str:
        roll = rng.random() * 100.0
        acc = 0.0
        for tier in ("mythic", "legendary", "epic", "rare", "common"):
            acc += float(rates.get(tier, 0.0))
            if roll < acc:
                return tier
        return "common"

    def roll_companions(
        self,
        guild_id: int | str,
        user_id: int | str,
        count: int = 1,
        *,
        use_epic_ticket: bool = False,
        rng: random.Random | None = None,
    ) -> dict[str, Any]:
        """Atomically pay for and roll 1 or 10 companions (or spend 1 Vé Epic+)."""
        n = int(count)
        if use_epic_ticket:
            if n != 1:
                raise EconomyError("Vé Epic+ chỉ dùng từng lượt một (x1).")
        elif n not in (1, 10):
            raise EconomyError("Chỉ hỗ trợ quay x1 hoặc x10.")

        pet_cfg = self._pet_cfg()
        pity_epic_lim = max(1, int(pet_cfg.get("pity_epic", 15)))
        pity_leg_lim = max(1, int(pet_cfg.get("pity_legendary", 80)))
        pity_mythic_lim = max(1, int(pet_cfg.get("pity_mythic", 800)))
        acid_every = max(1, int(pet_cfg.get("acid_every_n_rolls", 10)))
        rand = rng if rng is not None else random.Random()

        gid, uid, now = str(guild_id), str(user_id), int(time.time())
        with self._lock, self._connect(write=True) as conn:
            conn.execute(
                "INSERT OR IGNORE INTO user_pet_profile(guild_id,user_id,updated_at) VALUES(?,?,?)",
                (gid, uid, now),
            )
            self._ensure_wallet_row(conn, gid, uid, now)

            path_fx = self._path_effects_locked(conn, gid, uid)
            error_pct = float(path_fx.get("error", 0))
            oldest_dream_pct = float(path_fx.get("oldest_dream", 0))
            story_tiers = (
                self._get_unlocked_story_tiers_locked(conn, gid, uid)
                if config.is_feature_enabled("stories", True)
                else {}
            )
            vow_tier = int(story_tiers.get("unbroken_vow", 0))
            rally_active = int(story_tiers.get("rally_banner", 0)) > 0
            acid_equipped = self._has_equipped_species_locked(conn, gid, uid, "acid")

            cost = 0
            base_cost = 0
            discount = 0
            if use_epic_ticket:
                dec = conn.execute(
                    """UPDATE user_pet_profile
                       SET epic_tickets = epic_tickets - 1, updated_at = ?
                       WHERE guild_id = ? AND user_id = ? AND epic_tickets >= 1""",
                    (now, gid, uid),
                ).rowcount
                if not dec:
                    raise EconomyError(
                        "Bạn chưa có **Vé Epic+** nào. Hãy dùng `/pet exchange` để đổi 500 Tinh Hoa lấy 1 vé."
                    )
            else:
                cost, base_cost, discount = compute_roll_cost(
                    n,
                    unbroken_vow_tier=vow_tier,
                    oldest_dream_pct=oldest_dream_pct,
                    pet_cfg=pet_cfg,
                )
                if cost > 0:
                    w_row = conn.execute(
                        "SELECT balance FROM wallets WHERE guild_id=? AND user_id=?",
                        (gid, uid),
                    ).fetchone()
                    bal = int(w_row["balance"]) if w_row else 0
                    if bal < cost:
                        raise InsufficientFundsError(
                            bal,
                            cost,
                            f"Không đủ tiền mặt để quay x{n} (cần **{cost:,}**, hiện có **{bal:,}**).",
                        )
                    conn.execute(
                        "UPDATE wallets SET balance = balance - ?, updated_at = ? WHERE guild_id=? AND user_id=?",
                        (cost, now, gid, uid),
                    )
                    self._insert_tx(
                        conn,
                        gid=gid,
                        uid=uid,
                        delta=-cost,
                        balance_after=bal - cost,
                        tx_type="pet_roll",
                        source="pet_roll",
                        meta={"count": n, "discount": discount},
                        now=now,
                    )

            prof = conn.execute(
                """SELECT pity_epic, pity_legendary, pity_mythic, total_rolls, epic_tickets, essence
                   FROM user_pet_profile WHERE guild_id=? AND user_id=?""",
                (gid, uid),
            ).fetchone()
            pity_epic = int(prof["pity_epic"])
            pity_leg = int(prof["pity_legendary"])
            pity_mythic = int(prof["pity_mythic"])
            total_rolls = int(prof["total_rolls"])

            base_rates = compute_effective_roll_rates(
                pet_cfg=pet_cfg,
                error_pct=error_pct,
                rally_banner_active=rally_active,
                oldest_dream_pct=oldest_dream_pct,
                acid_active=False,
            )
            acid_rates = compute_effective_roll_rates(
                pet_cfg=pet_cfg,
                error_pct=error_pct,
                rally_banner_active=rally_active,
                oldest_dream_pct=oldest_dream_pct,
                acid_active=True,
            )

            pulls: list[dict[str, Any]] = []
            leg_plus_count = 0
            for _ in range(n):
                total_rolls += 1
                pity_epic += 1
                pity_leg += 1
                pity_mythic += 1

                acid_triggered = acid_equipped and (total_rolls % acid_every == 0)
                active_rates = acid_rates if acid_triggered else base_rates
                tier = self._draw_tier(active_rates, rand)

                pity_triggered: str | None = None
                if pity_mythic >= pity_mythic_lim:
                    tier = "mythic"
                    pity_triggered = "mythic"
                elif pity_leg >= pity_leg_lim and tier not in ("legendary", "mythic"):
                    tier = "legendary"
                    pity_triggered = "legendary"
                elif (pity_epic >= pity_epic_lim or use_epic_ticket) and tier not in (
                    "epic",
                    "legendary",
                    "mythic",
                ):
                    tier = "epic"
                    pity_triggered = "ticket" if use_epic_ticket else "epic"

                if tier == "mythic":
                    pity_mythic = 0
                    pity_leg = 0
                    pity_epic = 0
                elif tier == "legendary":
                    pity_leg = 0
                    pity_epic = 0
                elif tier == "epic":
                    pity_epic = 0

                if tier in ("legendary", "mythic"):
                    leg_plus_count += 1

                pet_id = rand.choice(PET_IDS_BY_TIER[tier])
                cur = conn.execute(
                    """INSERT INTO user_companion_instances(
                           guild_id, user_id, pet_id, tier, obtained_at, updated_at
                       ) VALUES (?, ?, ?, ?, ?, ?)""",
                    (gid, uid, pet_id, tier, now, now),
                )
                inst_id = int(cur.lastrowid)
                codex_cur = conn.execute(
                    "INSERT OR IGNORE INTO user_companion_codex VALUES(?,?,?,?)",
                    (gid, uid, pet_id, now),
                )
                is_new = codex_cur.rowcount > 0
                pet_row = {
                    "id": inst_id,
                    "pet_id": pet_id,
                    "tier": tier,
                    "level": 1,
                    "exp": 0,
                    "ascension_stage": 0,
                    "locked": 0,
                }
                pulls.append(
                    {
                        "id": inst_id,
                        "pet_id": pet_id,
                        "name": PET_DEFS[pet_id]["name"],
                        "tier": tier,
                        "level": 1,
                        "ascension_stage": 0,
                        "is_new": is_new,
                        "pity_triggered": pity_triggered,
                        "acid_triggered": acid_triggered,
                        "stats": compute_pet_effects(pet_row),
                    }
                )

            conn.execute(
                """UPDATE user_pet_profile
                   SET pity_epic=?, pity_legendary=?, pity_mythic=?, total_rolls=?, updated_at=?
                   WHERE guild_id=? AND user_id=?""",
                (pity_epic, pity_leg, pity_mythic, total_rolls, now, gid, uid),
            )

            story_unlocks = self._check_companion_stories_locked(
                conn,
                gid,
                uid,
                now,
                rally_banner_hit=(
                    not use_epic_ticket and n == 10 and leg_plus_count >= 2
                ),
            )

            bal_row = conn.execute(
                "SELECT balance FROM wallets WHERE guild_id=? AND user_id=?",
                (gid, uid),
            ).fetchone()
            codex_count = int(
                conn.execute(
                    "SELECT count(*) FROM user_companion_codex WHERE guild_id=? AND user_id=?",
                    (gid, uid),
                ).fetchone()[0]
            )
            prof_after = conn.execute(
                "SELECT epic_tickets, essence FROM user_pet_profile WHERE guild_id=? AND user_id=?",
                (gid, uid),
            ).fetchone()

            return {
                "count": n,
                "used_ticket": use_epic_ticket,
                "cost": cost,
                "base_cost": base_cost,
                "discount": discount,
                "balance": int(bal_row["balance"]) if bal_row else 0,
                "essence": int(prof_after["essence"]) if prof_after else 0,
                "epic_tickets": int(prof_after["epic_tickets"]) if prof_after else 0,
                "pulls": pulls,
                "pity": {
                    "epic": pity_epic,
                    "epic_max": pity_epic_lim,
                    "legendary": pity_leg,
                    "legendary_max": pity_leg_lim,
                    "mythic": pity_mythic,
                    "mythic_max": pity_mythic_lim,
                    "total_rolls": total_rolls,
                },
                "effective_rates": base_rates,
                "story_unlocks": story_unlocks,
                "codex_count": codex_count,
                "codex_total": len(PET_DEFS),
            }

    def _get_pet_bonuses_locked(
        self, conn: sqlite3.Connection, gid: str, uid: str, *, abyss: bool = False
    ) -> dict[str, Any]:
        out: dict[str, Any] = {"exp_pct": 0, "equipped": []}
        if not config.is_feature_enabled("pets", True):
            return out
        slots = self._slots(conn, gid, uid)
        if not slots:
            return out
        bonus = 0.0
        if config.is_feature_enabled("stories", True):
            tier = self._get_unlocked_story_tiers_locked(conn, gid, uid).get(
                "beast_call", 0
            )
            bonus = (0, 5, 15, 25, 40)[tier] * (
                1
                + self._path_effects_locked(conn, gid, uid).get("oldest_dream", 0) / 100
            )
        codes = (
            self._get_active_destiny_codes_locked(conn, gid, uid, int(time.time()))
            if config.is_feature_enabled("cultivation", True)
            else []
        )
        if "cap_doi_hoan_hao" in codes:
            slots = slots[:2]
        for iid in slots:
            pet_row = conn.execute(
                "SELECT * FROM user_companion_instances WHERE guild_id=? AND user_id=? AND id=?",
                (gid, uid, iid),
            ).fetchone()
            if pet_row is not None:
                out["equipped"].append(dict(pet_row))
        if abyss:
            codes = []
        species = {p["pet_id"] for p in out["equipped"]}
        if "cap_doi_hoan_hao" in codes:
            bonus += 50 if len(slots) == 2 and len(species) == 1 else 30
        if (
            "chung_tay_gop_suc" in codes
            and len({p["tier"] for p in out["equipped"]}) == 3
        ):
            bonus += 25
        if "chien_huu_tot_nhat" in codes and len(slots) == 3 and len(species) == 1:
            bonus += 25
        for pet in out["equipped"]:
            for k, v in compute_pet_effects(pet, bonus).items():
                out[k] = out.get(k, 0) + v
        return out

    def get_pet_bonuses(
        self, guild_id: int | str, user_id: int | str
    ) -> dict[str, Any]:
        with self._lock, self._connect(write=False) as conn:
            return self._get_pet_bonuses_locked(conn, str(guild_id), str(user_id))

    @staticmethod
    def _grow_locked(
        conn: sqlite3.Connection, pet: dict[str, Any], xp: int, now: int
    ) -> int:
        level, exp = grow(pet["level"], pet["exp"] + xp, pet["ascension_stage"])
        conn.execute(
            "UPDATE user_companion_instances SET level=?,exp=?,ascension_stage=?,updated_at=? WHERE id=?",
            (level, exp, pet["ascension_stage"], now, pet["id"]),
        )
        return level

    def _add_equipped_pet_exp_locked(
        self, conn: sqlite3.Connection, gid: str, uid: str, amount: int, now: int
    ) -> dict[str, Any] | None:
        fx = self._get_pet_bonuses_locked(conn, gid, uid)
        if not fx["equipped"]:
            return None
        pct = fx.get("companion_exp_pct", 0) + self._path_effects_locked(
            conn, gid, uid
        ).get("door", 0)
        result = None
        for pet in fx["equipped"]:
            level = self._grow_locked(conn, pet, round(amount * (1 + pct / 100)), now)
            if level > pet["level"]:
                result = {
                    "new_level": level,
                    "pet_name": PET_DEFS[pet["pet_id"]]["name"],
                }
        return result

    def companion_chat(self, guild_id: int | str, user_id: int | str) -> None:
        gid, uid, now = str(guild_id), str(user_id), int(time.time())
        with self._lock, self._connect(write=True) as conn:
            if conn.execute(
                "UPDATE user_pet_profile SET last_chat_ts=? WHERE guild_id=? AND user_id=? AND equipped_slots_json!='[]' AND last_chat_ts<=?",
                (now, gid, uid, now - 60),
            ).rowcount:
                self._add_equipped_pet_exp_locked(conn, gid, uid, 3, now)

    def companion_action(
        self, guild_id: int | str, user_id: int | str, iid: int, action: str
    ) -> str:
        gid, uid, now = str(guild_id), str(user_id), int(time.time())
        with self._lock, self._connect(write=True) as conn:
            row = conn.execute(
                "SELECT * FROM user_companion_instances WHERE guild_id=? AND user_id=? AND id=?",
                (gid, uid, iid),
            ).fetchone()
            if row is None:
                raise EconomyError("Không tìm thấy bạn đồng hành trong túi.")
            pet = dict(row)
            slots = self._slots(conn, gid, uid)
            stage = pet["ascension_stage"]
            tier = pet["tier"]
            if action in ("equip", "unequip"):
                if action == "equip":
                    limit = (
                        2
                        if config.is_feature_enabled("cultivation", True)
                        and "cap_doi_hoan_hao"
                        in self._get_active_destiny_codes_locked(conn, gid, uid, now)
                        else 3
                    )
                    if iid in slots or len(slots) >= limit:
                        raise EconomyError("Đã trang bị hoặc đội đã đầy.")
                    slots.append(iid)
                else:
                    if iid not in slots:
                        raise EconomyError("Chưa trang bị.")
                    slots.remove(iid)
                conn.execute(
                    "UPDATE user_pet_profile SET equipped_slots_json=?,updated_at=? WHERE guild_id=? AND user_id=?",
                    (json.dumps(slots), now, gid, uid),
                )
                self._invalidate_mod_cache(gid, uid)
                return f"Đội hiện tại có {len(slots)} bạn đồng hành."
            if action in ("lock", "unlock"):
                conn.execute(
                    "UPDATE user_companion_instances SET locked=?,updated_at=? WHERE id=?",
                    (int(action == "lock"), now, iid),
                )
                return "Đã khóa." if action == "lock" else "Đã mở khóa."
            if action == "dismantle":
                if iid in slots or pet["locked"]:
                    raise EconomyError("Hãy tháo và mở khóa trước khi tách.")
                value = salvage_value(tier, stage)
                conn.execute("DELETE FROM user_companion_instances WHERE id=?", (iid,))
                conn.execute(
                    "UPDATE user_pet_profile SET essence=essence+?,updated_at=? WHERE guild_id=? AND user_id=?",
                    (value, now, gid, uid),
                )
                return f"Đã tách và nhận {value} Tinh Hoa."
            if action == "ascend":
                if stage >= 4 or pet["level"] != 20 * (stage + 1):
                    raise EconomyError("Chưa đạt mốc đột phá hoặc đã đạt tối đa.")
                price, seeds = costs(tier, stage)
                if not conn.execute(
                    "UPDATE user_pet_profile SET essence=essence-?,updated_at=? WHERE guild_id=? AND user_id=? AND essence>=?",
                    (price, now, gid, uid, price),
                ).rowcount:
                    raise EconomyError(f"Cần {price} Tinh Hoa.")
                if seeds:
                    self._consume_companion_resource(
                        conn, gid, uid, "hat_giong_ky_uc", seeds
                    )
                pet["ascension_stage"] += 1
                lv = self._grow_locked(conn, pet, 0, now)
                return f"Đã đột phá lên giới hạn {(stage + 2) * 20}. Cấp hiện tại {lv}."
            if action in ("small", "large"):
                if pet["level"] >= 100:
                    raise EconomyError("Đã đạt cấp tối đa.")
                if not self._consume_inventory_by_effect_locked(
                    conn, gid, uid, "pet_food_" + action
                ):
                    self._consume_companion_resource(
                        conn, gid, uid, "pet_food_" + action, 1
                    )
                lv = self._grow_locked(
                    conn, pet, 100 if action == "small" else 500, now
                )
                return f"Đã dùng thức ăn. Cấp hiện tại {lv}."
            raise EconomyError("Thao tác không hợp lệ.")

    @staticmethod
    def _select_bulk_dismantle_targets_locked(
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        *,
        instance_ids: list[int] | None = None,
        tiers: tuple[str, ...] | list[str] | None = None,
        keep_duplicates: int = 0,
        exclude_leveled: bool = True,
    ) -> list[dict[str, Any]]:
        """Resolve unlocked, unequipped companions eligible for bulk dismantle."""
        slots = set(PetsMixin._slots(conn, gid, uid))
        all_pets = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM user_companion_instances WHERE guild_id=? AND user_id=? ORDER BY id",
                (gid, uid),
            ).fetchall()
        ]
        if not all_pets:
            return []

        if instance_ids is not None:
            wanted = {int(i) for i in instance_ids}
            return [
                p
                for p in all_pets
                if int(p["id"]) in wanted
                and int(p["id"]) not in slots
                and not int(p["locked"])
            ]

        allowed_tiers = set(tiers) if tiers is not None else set(TIERS)
        if keep_duplicates > 0:
            by_species: dict[str, list[dict[str, Any]]] = {}
            for p in all_pets:
                by_species.setdefault(str(p["pet_id"]), []).append(p)
            targets: list[dict[str, Any]] = []
            for group in by_species.values():
                if len(group) <= keep_duplicates:
                    continue
                # Preserve equipped, locked, highest-level, highest-ascension, oldest copies first
                group.sort(
                    key=lambda p: (
                        int(int(p["id"]) in slots),
                        int(bool(p["locked"])),
                        int(p["level"]),
                        int(p["ascension_stage"]),
                        -int(p["id"]),
                    ),
                    reverse=True,
                )
                for p in group[keep_duplicates:]:
                    if str(p["tier"]) not in allowed_tiers:
                        continue
                    if int(p["id"]) in slots or int(p["locked"]):
                        continue
                    if exclude_leveled and (
                        int(p["level"]) > 1 or int(p["ascension_stage"]) > 0
                    ):
                        continue
                    targets.append(p)
            return targets

        return [
            p
            for p in all_pets
            if str(p["tier"]) in allowed_tiers
            and int(p["id"]) not in slots
            and not int(p["locked"])
            and (
                not exclude_leveled
                or (int(p["level"]) == 1 and int(p["ascension_stage"]) == 0)
            )
        ]

    def preview_bulk_dismantle(
        self,
        guild_id: int | str,
        user_id: int | str,
        *,
        instance_ids: list[int] | None = None,
        tiers: tuple[str, ...] | list[str] | None = None,
        keep_duplicates: int = 0,
        exclude_leveled: bool = True,
    ) -> dict[str, Any]:
        """Read-only preview of how many companions and how much Tinh Hoa a bulk dismantle yields."""
        gid, uid = str(guild_id), str(user_id)
        with self._lock, self._connect(write=False) as conn:
            targets = self._select_bulk_dismantle_targets_locked(
                conn,
                gid,
                uid,
                instance_ids=instance_ids,
                tiers=tiers,
                keep_duplicates=keep_duplicates,
                exclude_leveled=exclude_leveled,
            )
            by_tier: dict[str, int] = {}
            total_essence = 0
            for p in targets:
                t = str(p["tier"])
                by_tier[t] = by_tier.get(t, 0) + 1
                total_essence += salvage_value(t, int(p["ascension_stage"]))
            return {
                "count": len(targets),
                "essence_gain": total_essence,
                "by_tier": by_tier,
                "instance_ids": [int(p["id"]) for p in targets],
                "sample_names": [
                    f"#{p['id']} {PET_DEFS[p['pet_id']]['name']}" for p in targets[:10]
                ],
            }

    def bulk_dismantle_companions(
        self,
        guild_id: int | str,
        user_id: int | str,
        *,
        instance_ids: list[int] | None = None,
        tiers: tuple[str, ...] | list[str] | None = None,
        keep_duplicates: int = 0,
        exclude_leveled: bool = True,
    ) -> dict[str, Any]:
        """Atomically dismantle multiple unlocked, unequipped companions and credit Tinh Hoa."""
        gid, uid, now = str(guild_id), str(user_id), int(time.time())
        with self._lock, self._connect(write=True) as conn:
            targets = self._select_bulk_dismantle_targets_locked(
                conn,
                gid,
                uid,
                instance_ids=instance_ids,
                tiers=tiers,
                keep_duplicates=keep_duplicates,
                exclude_leveled=exclude_leveled,
            )
            if not targets:
                raise EconomyError(
                    "Không có bạn đồng hành nào đủ điều kiện tách (đang trang bị, đã khóa hoặc không khớp bộ lọc)."
                )
            by_tier: dict[str, int] = {}
            total_essence = 0
            ids_to_delete: list[int] = []
            for p in targets:
                t = str(p["tier"])
                by_tier[t] = by_tier.get(t, 0) + 1
                total_essence += salvage_value(t, int(p["ascension_stage"]))
                ids_to_delete.append(int(p["id"]))

            placeholders = ",".join("?" for _ in ids_to_delete)
            conn.execute(
                f"DELETE FROM user_companion_instances WHERE guild_id=? AND user_id=? AND id IN ({placeholders})",
                (gid, uid, *ids_to_delete),
            )
            conn.execute(
                "INSERT OR IGNORE INTO user_pet_profile(guild_id,user_id,updated_at) VALUES(?,?,?)",
                (gid, uid, now),
            )
            conn.execute(
                "UPDATE user_pet_profile SET essence=essence+?,updated_at=? WHERE guild_id=? AND user_id=?",
                (total_essence, now, gid, uid),
            )
            row = conn.execute(
                "SELECT essence FROM user_pet_profile WHERE guild_id=? AND user_id=?",
                (gid, uid),
            ).fetchone()
            return {
                "removed_count": len(ids_to_delete),
                "removed_ids": ids_to_delete,
                "essence_gained": total_essence,
                "essence_total": int(row["essence"]) if row else total_essence,
                "by_tier": by_tier,
            }

    def get_pet_party_summary(
        self, guild_id: int | str, user_id: int | str
    ) -> dict[str, Any]:
        """Read-only summary of the active Companion party, slot cap, synergies, and bonuses."""
        gid, uid, now = str(guild_id), str(user_id), int(time.time())
        with self._lock, self._connect(write=False) as conn:
            fx = self._get_pet_bonuses_locked(conn, gid, uid)
            codes = (
                set(self._get_active_destiny_codes_locked(conn, gid, uid, now))
                if config.is_feature_enabled("cultivation", True)
                else set()
            )
            slot_cap = 2 if "cap_doi_hoan_hao" in codes else 3
            story_tier = (
                self._get_unlocked_story_tiers_locked(conn, gid, uid).get(
                    "beast_call", 0
                )
                if config.is_feature_enabled("stories", True)
                else 0
            )
            synergies: list[str] = []
            equipped = fx["equipped"]
            species = {p["pet_id"] for p in equipped}
            if story_tier > 0:
                pct = (0, 5, 15, 25, 40)[story_tier]
                synergies.append(f"Story Muôn thú hiệu triệu: +{pct}%")
            if "cap_doi_hoan_hao" in codes:
                pct = 50 if len(equipped) == 2 and len(species) == 1 else 30
                synergies.append(f"Cặp đôi hoàn hảo (tối đa 2 ô): +{pct}%")
            if "chung_tay_gop_suc" in codes and len({p["tier"] for p in equipped}) == 3:
                synergies.append("Chung tay góp sức (3 bậc khác nhau): +25%")
            if (
                "chien_huu_tot_nhat" in codes
                and len(equipped) == 3
                and len(species) == 1
            ):
                synergies.append("Chiến hữu tốt nhất (3 bản sao giống nhau): +25%")
            row = conn.execute(
                "SELECT essence FROM user_pet_profile WHERE guild_id=? AND user_id=?",
                (gid, uid),
            ).fetchone()
            stats = {
                k: v
                for k, v in fx.items()
                if k != "equipped" and isinstance(v, (int, float)) and v > 0
            }
            return {
                "equipped": equipped,
                "slot_cap": slot_cap,
                "essence": int(row["essence"]) if row else 0,
                "synergies": synergies,
                "stats": stats,
            }

    @staticmethod
    def _consume_companion_resource(
        conn: sqlite3.Connection, gid: str, uid: str, key: str, amount: int
    ) -> None:
        if key not in ("pet_food_small", "pet_food_large", "hat_giong_ky_uc"):
            raise EconomyError("Nguyên liệu không hợp lệ.")
        if (
            not conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='pve_characters'"
            ).fetchone()
            or not conn.execute(
                f"UPDATE pve_characters SET {key}={key}-? WHERE guild_id=? AND user_id=? AND {key}>=?",
                (amount, gid, uid, amount),
            ).rowcount
        ):
            raise EconomyError(f"Không đủ nguyên liệu ({amount}).")
