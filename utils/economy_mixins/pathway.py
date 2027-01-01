"""Mundane Jobs & Secret Beyonder Pathways persistence mixin for EconomyDB."""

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
from utils.pathway_data import (
    AFFINITY_DROP_BONUS,
    BEYONDER_AFFINITY_BONUS,
    BEYONDER_LOTM_DROP_CHANCE,
    BEYONDER_SPECIAL_DROP_CHANCE,
    DIGESTION_GAIN_MAX,
    DIGESTION_GAIN_MIN,
    DIGESTION_TRIGGER_CHANCE,
    LOSE_CONTROL_DIGESTION_PENALTY,
    LOTM_GROUP_DROP_CHANCE,
    MATERIAL_DROP_CHANCE,
    MATERIAL_PITY_WORKS,
    PATHWAYS,
    POTION_PITY_WORKS,
    SEQUENCE_RULES,
    SPECIAL_GROUP_DROP_CHANCE,
    compute_breakthrough_chance,
    get_job_def,
    get_pathway_def,
    get_sequence_info,
    path_bonus,
    roll_pathway_potion_drop,
)


class PathwayMixin(_EconomyMixinBase):
    def _init_pathway_progress(self) -> None:
        with self._lock, self._connect(write=True) as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS user_pathway_progress (
                guild_id TEXT NOT NULL, user_id TEXT NOT NULL, pathway_id TEXT NOT NULL,
                sequence_num INTEGER NOT NULL DEFAULT 9, digestion INTEGER NOT NULL DEFAULT 0,
                materials INTEGER NOT NULL DEFAULT 0, material_pity INTEGER NOT NULL DEFAULT 0,
                reached_ds4 INTEGER NOT NULL DEFAULT 0, reached_ds0 INTEGER NOT NULL DEFAULT 0,
                updated_at INTEGER NOT NULL, PRIMARY KEY(guild_id,user_id,pathway_id))""")
            prog_cols = {
                str(r[1])
                for r in conn.execute(
                    "PRAGMA table_info(user_pathway_progress)"
                ).fetchall()
            }
            for col, ddl in (
                ("material_pity", "INTEGER NOT NULL DEFAULT 0"),
                ("reached_ds4", "INTEGER NOT NULL DEFAULT 0"),
                ("reached_ds0", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if col not in prog_cols:
                    conn.execute(
                        f"ALTER TABLE user_pathway_progress ADD COLUMN {col} {ddl}"
                    )
            conn.execute(
                """UPDATE user_pathway_progress
                SET reached_ds4 = CASE WHEN sequence_num <= 4 THEN 1 ELSE reached_ds4 END,
                    reached_ds0 = CASE WHEN sequence_num = 0 THEN 1 ELSE reached_ds0 END
                WHERE (sequence_num <= 4 AND reached_ds4 = 0)
                   OR (sequence_num = 0 AND reached_ds0 = 0)"""
            )
            for old, new in (
                ("phong_phap", "chung_mat"),
                ("thong_tri_vn", "oldest_dream"),
            ):
                conn.execute(
                    """UPDATE user_pathways SET
                    pathway_id=CASE WHEN pathway_id=? THEN ? ELSE pathway_id END,
                    stash_json=replace(stash_json,?,?) WHERE pathway_id=? OR instr(stash_json,?)>0""",
                    (old, new, json.dumps(old), json.dumps(new), old, old),
                )
                legacy_rows = conn.execute(
                    """SELECT guild_id, user_id, sequence_num, digestion, materials,
                              material_pity, reached_ds4, reached_ds0, updated_at
                       FROM user_pathway_progress WHERE pathway_id=?""",
                    (old,),
                ).fetchall()
                for lr in legacy_rows:
                    conn.execute(
                        """INSERT INTO user_pathway_progress
                        (guild_id,user_id,pathway_id,sequence_num,digestion,materials,material_pity,reached_ds4,reached_ds0,updated_at)
                        VALUES(?,?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(guild_id,user_id,pathway_id) DO UPDATE SET
                            sequence_num=min(sequence_num,excluded.sequence_num),
                            digestion=max(digestion,excluded.digestion),
                            materials=max(materials,excluded.materials),
                            material_pity=max(material_pity,excluded.material_pity),
                            reached_ds4=max(reached_ds4,excluded.reached_ds4),
                            reached_ds0=max(reached_ds0,excluded.reached_ds0),
                            updated_at=max(updated_at,excluded.updated_at)""",
                        (
                            lr["guild_id"],
                            lr["user_id"],
                            new,
                            lr["sequence_num"],
                            lr["digestion"],
                            lr["materials"],
                            lr["material_pity"],
                            lr["reached_ds4"],
                            lr["reached_ds0"],
                            lr["updated_at"],
                        ),
                    )
                if legacy_rows:
                    conn.execute(
                        "DELETE FROM user_pathway_progress WHERE pathway_id=?",
                        (old,),
                    )
            conn.execute("""INSERT OR IGNORE INTO user_pathway_progress
                (guild_id,user_id,pathway_id,sequence_num,digestion,materials,material_pity,reached_ds4,reached_ds0,updated_at)
                SELECT guild_id,user_id,pathway_id,sequence_num,digestion,materials,material_pity,
                sequence_num<=4,sequence_num=0,updated_at FROM user_pathways
                WHERE pathway_id IS NOT NULL AND sequence_num BETWEEN 0 AND 9""")
            # Recreate triggers safely in case older triggers exist without new columns.
            for action in ("INSERT", "UPDATE"):
                conn.execute(f"DROP TRIGGER IF EXISTS sync_pathway_{action}")
                conn.execute(f"""CREATE TRIGGER sync_pathway_{action}
                    AFTER {action} ON user_pathways
                    WHEN NEW.pathway_id IS NOT NULL AND NEW.sequence_num BETWEEN 0 AND 9
                    BEGIN
                    INSERT INTO user_pathway_progress
                    (guild_id,user_id,pathway_id,sequence_num,digestion,materials,material_pity,reached_ds4,reached_ds0,updated_at)
                    VALUES(NEW.guild_id,NEW.user_id,NEW.pathway_id,NEW.sequence_num,NEW.digestion,NEW.materials,
                        NEW.material_pity,NEW.sequence_num<=4,NEW.sequence_num=0,NEW.updated_at)
                    ON CONFLICT(guild_id,user_id,pathway_id) DO UPDATE SET
                        sequence_num=excluded.sequence_num,digestion=excluded.digestion,
                        materials=excluded.materials,material_pity=excluded.material_pity,
                        reached_ds4=max(reached_ds4,excluded.reached_ds4),
                        reached_ds0=max(reached_ds0,excluded.reached_ds0),updated_at=excluded.updated_at;
                    END""")
            conn.execute("""UPDATE shop_items SET price=15000,
                description='Mở Con Đường mới ở DS9 qua /pathway switch.'
                WHERE effect_code='pathway_switch' AND price=5000 AND
                description LIKE '%giữ nguyên cấp Danh Sách%'""")

            if config.is_feature_enabled("stories", True):
                for row in conn.execute(
                    "SELECT DISTINCT guild_id,user_id FROM user_pathway_progress WHERE reached_ds0=1"
                ):
                    self._award_path_stories_locked(
                        conn, row["guild_id"], row["user_id"], int(time.time())
                    )

    def _award_path_stories_locked(
        self, conn: sqlite3.Connection, gid: str, uid: str, now: int
    ) -> None:
        mastered = {
            r["pathway_id"]
            for r in conn.execute(
                "SELECT pathway_id FROM user_pathway_progress WHERE guild_id=? AND user_id=? AND reached_ds0=1",
                (gid, uid),
            )
        }
        if mastered & PATHWAYS.keys():
            self._try_unlock_story_locked(
                conn, gid, uid, "divine_time", 2, self._story_cfg(), now
            )
        if mastered >= PATHWAYS.keys():
            self._try_unlock_story_locked(
                conn, gid, uid, "king_of_paths", 5, self._story_cfg(), now
            )

    @staticmethod
    def _path_effects_locked(
        conn: sqlite3.Connection, gid: str, uid: str
    ) -> dict[str, int]:
        rows = conn.execute(
            """SELECT p.*, u.pathway_id AS active FROM user_pathway_progress p
            JOIN user_pathways u USING(guild_id,user_id) WHERE p.guild_id=? AND p.user_id=?""",
            (gid, uid),
        ).fetchall()
        master = {r["pathway_id"] for r in rows if r["reached_ds0"]} >= PATHWAYS.keys()
        effects = {}
        for row in rows:
            pid = row["pathway_id"]
            if pid not in PATHWAYS:
                continue
            active = row["sequence_num"] if row["active"] == pid else 10
            seq = min(active, 3 if master else 7 if row["reached_ds4"] else 10)
            if seq < 10:
                effects[pid] = path_bonus(pid, seq)
        return effects

    def _refund_action_locked(
        self, conn: sqlite3.Connection, gid: str, uid: str
    ) -> bool:
        chance = self._path_effects_locked(conn, gid, uid).get("chung_mat", 0)
        return chance > 0 and random.SystemRandom().randrange(100) < chance

    def _ensure_pathway_row(
        self, conn: sqlite3.Connection, gid: str, uid: str, now: int
    ) -> sqlite3.Row:
        row = conn.execute(
            "SELECT * FROM user_pathways WHERE guild_id = ? AND user_id = ?",
            (gid, uid),
        ).fetchone()
        if row is None:
            conn.execute(
                """
                INSERT INTO user_pathways (guild_id, user_id, created_at, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (gid, uid, now, now),
            )
            row = conn.execute(
                "SELECT * FROM user_pathways WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
        return row

    @staticmethod
    def _parse_stash(raw: str | None) -> list[str]:
        if not raw:
            return []
        try:
            data = json.loads(raw)
            if isinstance(data, list):
                return [str(x) for x in data if get_pathway_def(str(x)) is not None]
        except Exception:
            pass
        return []

    @classmethod
    def _format_pathway_row(cls, row: sqlite3.Row | None) -> dict[str, Any]:
        if row is None:
            return {
                "job_id": None,
                "pathway_id": None,
                "sequence_num": None,
                "digestion": 0,
                "materials": 0,
                "stash": [],
                "seen_intro": False,
                "potion_pity": 0,
                "material_pity": 0,
                "works_completed": 0,
                "seq_info": get_sequence_info(None, None),
            }
        pid = row["pathway_id"]
        seq = int(row["sequence_num"]) if row["sequence_num"] is not None else None
        return {
            "job_id": row["job_id"],
            "pathway_id": pid,
            "sequence_num": seq,
            "digestion": int(row["digestion"]),
            "materials": int(row["materials"]),
            "stash": cls._parse_stash(row["stash_json"]),
            "seen_intro": bool(row["seen_intro"]),
            "potion_pity": int(row["potion_pity"]),
            "material_pity": int(row["material_pity"]),
            "works_completed": int(row["works_completed"]),
            "seq_info": get_sequence_info(pid, seq),
        }

    def get_pathway_profile(
        self, guild_id: int | str, user_id: int | str
    ) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        with self._lock, self._connect(write=False) as conn:
            row = conn.execute(
                "SELECT * FROM user_pathways WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
            profile = self._format_pathway_row(row)
            profile["unlocked"] = dict(
                conn.execute(
                    "SELECT pathway_id,sequence_num FROM user_pathway_progress WHERE guild_id=? AND user_id=?",
                    (gid, uid),
                )
            )
            profile["effects"] = self._path_effects_locked(conn, gid, uid)
            profile["seq_info"]["work_bonus_pct"] = profile["effects"].get("sun", 0)
            return profile

    def set_mundane_job(
        self, guild_id: int | str, user_id: int | str, job_id: str
    ) -> dict[str, Any]:
        jdef = get_job_def(job_id)
        if jdef is None:
            raise EconomyError(f"Nghề nghiệp không hợp lệ: `{job_id}`.")
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self._lock, self._connect(write=True) as conn:
            self._ensure_pathway_row(conn, gid, uid, now)
            conn.execute(
                "UPDATE user_pathways SET job_id = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (jdef.id, now, gid, uid),
            )
            row = conn.execute(
                "SELECT * FROM user_pathways WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
        return self._format_pathway_row(row)

    def process_work_pathway_tick(
        self,
        guild_id: int | str,
        user_id: int | str,
        *,
        lotm_drop_chance: float = LOTM_GROUP_DROP_CHANCE,
        special_drop_chance: float = SPECIAL_GROUP_DROP_CHANCE,
        affinity_drop_bonus: float = AFFINITY_DROP_BONUS,
        beyonder_lotm_drop_chance: float = BEYONDER_LOTM_DROP_CHANCE,
        beyonder_special_drop_chance: float = BEYONDER_SPECIAL_DROP_CHANCE,
        beyonder_affinity_bonus: float = BEYONDER_AFFINITY_BONUS,
        potion_pity_max: int = POTION_PITY_WORKS,
        digestion_chance: float = DIGESTION_TRIGGER_CHANCE,
        digestion_gain_min: int = DIGESTION_GAIN_MIN,
        digestion_gain_max: int = DIGESTION_GAIN_MAX,
        material_chance: float = MATERIAL_DROP_CHANCE,
        material_pity_max: int = MATERIAL_PITY_WORKS,
        rng: random.Random | None = None,
    ) -> dict[str, Any]:
        """Process secret potion drop (with pity), digestion roll, and characteristic drop after /work."""
        r = rng or random
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self._lock, self._connect(write=True) as conn:
            row = self._ensure_pathway_row(conn, gid, uid, now)
            pet_lv = self._add_equipped_pet_exp_locked(
                conn, gid, uid, int(config.get_nested("PET_CONFIG.exp_work", 8)), now
            )
            job_id = row["job_id"]
            pathway_id = row["pathway_id"]
            seq = int(row["sequence_num"]) if row["sequence_num"] is not None else None
            digestion = int(row["digestion"])
            materials = int(row["materials"])
            stash = self._parse_stash(row["stash_json"])
            seen_intro = int(row["seen_intro"])
            potion_pity = int(row["potion_pity"]) + 1
            mat_pity = int(row["material_pity"])
            works = int(row["works_completed"]) + 1

            is_beyonder = pathway_id is not None and seq is not None
            guaranteed_potion = potion_pity >= max(1, int(potion_pity_max))
            dropped_pdef = roll_pathway_potion_drop(
                job_id,
                is_beyonder=is_beyonder,
                current_pathway_id=pathway_id,
                guaranteed=guaranteed_potion,
                lotm_drop_chance=lotm_drop_chance,
                special_drop_chance=special_drop_chance,
                affinity_drop_bonus=affinity_drop_bonus,
                beyonder_lotm_drop_chance=beyonder_lotm_drop_chance,
                beyonder_special_drop_chance=beyonder_special_drop_chance,
                beyonder_affinity_bonus=beyonder_affinity_bonus,
                rng=rng,
            )

            dropped_potion_id: str | None = None
            first_discovery = False
            if dropped_pdef is not None:
                dropped_potion_id = dropped_pdef.id
                stash.append(dropped_pdef.id)
                potion_pity = 0
                if not seen_intro:
                    first_discovery = True
                    seen_intro = 1

            digestion_added = 0
            dropped_material = False
            if is_beyonder and seq is not None and seq > 0:
                if (
                    config.is_feature_enabled("stories", True)
                    and conn.execute(
                        "SELECT 1 FROM user_pathway_progress WHERE guild_id=? AND user_id=? AND reached_ds0=1",
                        (gid, uid),
                    ).fetchone()
                ):
                    boost = (
                        2
                        + self._path_effects_locked(conn, gid, uid).get(
                            "oldest_dream", 0
                        )
                        / 100
                    )
                    digestion_chance *= boost
                    material_chance *= boost
                if digestion < 100 and r.random() < float(digestion_chance):
                    d_lo = max(1, min(int(digestion_gain_min), int(digestion_gain_max)))
                    d_hi = max(d_lo, int(digestion_gain_max))
                    gain = r.randint(d_lo, d_hi)
                    new_dig = min(100, digestion + gain)
                    digestion_added = new_dig - digestion
                    digestion = new_dig

                if config.is_feature_enabled(
                    "cultivation", True
                ) and "xac_nhap_ma" in self._get_active_destiny_codes_locked(
                    conn, gid, uid, now
                ):
                    material_chance *= (
                        1
                        + float(
                            config.get_nested(
                                "PATHWAY_CONFIG.material_destiny_bonus_pct", 5
                            )
                        )
                        / 100
                    )
                mat_pity += 1
                if mat_pity >= max(1, int(material_pity_max)) or r.random() < float(
                    material_chance
                ):
                    materials += 1
                    dropped_material = True
                    mat_pity = 0

            conn.execute(
                """
                UPDATE user_pathways
                SET digestion = ?, materials = ?, stash_json = ?, seen_intro = ?,
                    potion_pity = ?, material_pity = ?, works_completed = ?, updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (
                    digestion,
                    materials,
                    json.dumps(stash, ensure_ascii=False),
                    seen_intro,
                    potion_pity,
                    mat_pity,
                    works,
                    now,
                    gid,
                    uid,
                ),
            )
            updated = conn.execute(
                "SELECT * FROM user_pathways WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()

        return {
            "profile": self._format_pathway_row(updated),
            "dropped_potion_id": dropped_potion_id,
            "first_discovery": first_discovery,
            "hit_pity": guaranteed_potion and dropped_potion_id is not None,
            "digestion_added": digestion_added,
            "pet_level_up": pet_lv,
            "dropped_material": dropped_material,
        }

    def drink_stashed_potion(
        self,
        guild_id: int | str,
        user_id: int | str,
        pathway_id: str,
    ) -> dict[str, Any]:
        """Drink a stashed potion while mortal to awaken as a Sequence 9 Phi Phàm Nhân."""
        pdef = get_pathway_def(pathway_id)
        if pdef is None:
            raise EconomyError("Ma Dược không hợp lệ.")
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self._lock, self._connect(write=True) as conn:
            row = self._ensure_pathway_row(conn, gid, uid, now)
            if row["pathway_id"] is not None:
                raise EconomyError(
                    "Bạn đã là Phi Phàm Nhân rồi! Để đổi sang Con Đường khác, hãy mua **Thuốc Chuyển Đổi Con Đường (15,000)** ở `/shop` và dùng `/pathway switch`."
                )
            stash = self._parse_stash(row["stash_json"])
            if pdef.id not in stash:
                raise EconomyError(
                    "Trong kho của bạn không có Ma Dược của Con Đường này."
                )
            stash.remove(pdef.id)
            conn.execute(
                """
                UPDATE user_pathways
                SET pathway_id = ?, sequence_num = 9, digestion = 0, materials = 0,
                    stash_json = ?, updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (pdef.id, json.dumps(stash, ensure_ascii=False), now, gid, uid),
            )
            updated = conn.execute(
                "SELECT * FROM user_pathways WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
        return {"pathway_id": pdef.id, "profile": self._format_pathway_row(updated)}

    def switch_pathway_with_item(
        self,
        guild_id: int | str,
        user_id: int | str,
        target_pathway_id: str,
    ) -> dict[str, Any]:
        """Unlock at DS9 with two items or restore a saved path for a fee."""
        pdef = get_pathway_def(target_pathway_id)
        if pdef is None:
            raise EconomyError("Con Đường mục tiêu không hợp lệ.")
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self._lock, self._connect(write=True) as conn:
            row = self._ensure_pathway_row(conn, gid, uid, now)
            cur_pid = row["pathway_id"]
            if cur_pid is None or row["sequence_num"] is None:
                raise EconomyError(
                    "Bạn chưa uống Ma Dược nào — hãy dùng `/pathway awaken` để thức tỉnh miễn phí trước!"
                )
            if cur_pid == pdef.id:
                raise EconomyError("Bạn đang ở chính Con Đường này rồi.")
            stash = self._parse_stash(row["stash_json"])
            saved = conn.execute(
                """SELECT sequence_num,digestion,materials,material_pity
                FROM user_pathway_progress WHERE guild_id=? AND user_id=? AND pathway_id=?""",
                (gid, uid, pdef.id),
            ).fetchone()
            if saved is None:
                if pdef.id not in stash:
                    raise EconomyError("Bạn chưa có Ma Dược của Con Đường này.")
                if not self._consume_inventory_by_effect_locked(
                    conn, gid, uid, "pathway_switch"
                ):
                    raise EconomyError(
                        "Cần Thuốc Chuyển Đổi Con Đường (15.000 trong /shop)."
                    )
                stash.remove(pdef.id)
                progress = (9, 0, 0, 0)
            else:
                progress = tuple(saved)
                mastered = {
                    r[0]
                    for r in conn.execute(
                        "SELECT pathway_id FROM user_pathway_progress WHERE guild_id=? AND user_id=? AND reached_ds0=1",
                        (gid, uid),
                    )
                }
                if not mastered >= PATHWAYS.keys():
                    balance = int(
                        self._ensure_wallet_row(conn, gid, uid, now)["balance"]
                    )
                    if balance < 3000:
                        raise InsufficientFundsError(balance, 3000)
                    conn.execute(
                        "UPDATE wallets SET balance=balance-3000,updated_at=? WHERE guild_id=? AND user_id=?",
                        (now, gid, uid),
                    )
                    self._insert_tx(
                        conn,
                        gid=gid,
                        uid=uid,
                        delta=-3000,
                        balance_after=balance - 3000,
                        tx_type="pathway_switch",
                        source=pdef.id,
                        meta={"from": cur_pid},
                        now=now,
                    )
            conn.execute(
                """UPDATE user_pathways SET pathway_id=?,sequence_num=?,digestion=?,materials=?,
                material_pity=?,stash_json=?,updated_at=? WHERE guild_id=? AND user_id=?""",
                (pdef.id, *progress, json.dumps(stash), now, gid, uid),
            )
            updated = conn.execute(
                "SELECT * FROM user_pathways WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
        return {
            "old_pathway_id": cur_pid,
            "new_pathway_id": pdef.id,
            "sequence_num": int(updated["sequence_num"]),
            "profile": self._format_pathway_row(updated),
        }

    def advance_pathway(
        self,
        guild_id: int | str,
        user_id: int | str,
        *,
        lose_control_penalty: int = LOSE_CONTROL_DIGESTION_PENALTY,
        rng: random.Random | None = None,
    ) -> dict[str, Any]:
        """Attempt breakthrough from current Sequence to Sequence - 1 with decreasing max caps."""
        r = rng or random
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self._lock, self._connect(write=True) as conn:
            row = self._ensure_pathway_row(conn, gid, uid, now)
            pid = row["pathway_id"]
            if not pid or row["sequence_num"] is None:
                raise EconomyError(
                    "Bạn chưa trở thành Phi Phàm Nhân. Hãy uống Ma Dược bằng `/pathway awaken` trước!"
                )
            cur_seq = int(row["sequence_num"])
            if cur_seq <= 0:
                raise EconomyError(
                    "Bạn đã đạt **Danh Sách 0 — Chân Thần**, đỉnh cao tối thượng của Con Đường này!"
                )

            next_seq = cur_seq - 1
            needed = SEQUENCE_RULES[next_seq]["materials_needed"]
            materials = int(row["materials"])
            digestion = int(row["digestion"])
            if materials < needed:
                raise EconomyError(
                    f"Cần **{needed}** Đặc Tính Phi Phàm để đột phá Danh Sách {next_seq} (bạn mới có **{materials}**)."
                )

            chance_pct = compute_breakthrough_chance(next_seq, digestion)
            success = (r.random() * 100.0) < chance_pct
            if success:
                conn.execute(
                    """
                    UPDATE user_pathways
                    SET sequence_num = ?, digestion = 0, materials = ?, material_pity = 0, updated_at = ?
                    WHERE guild_id = ? AND user_id = ?
                    """,
                    (next_seq, materials - needed, now, gid, uid),
                )
                if next_seq == 0 and config.is_feature_enabled("stories", True):
                    self._award_path_stories_locked(conn, gid, uid, now)
                updated = conn.execute(
                    "SELECT * FROM user_pathways WHERE guild_id = ? AND user_id = ?",
                    (gid, uid),
                ).fetchone()
                return {
                    "success": True,
                    "lost_control": False,
                    "chance_pct": chance_pct,
                    "pathway_id": pid,
                    "old_seq": cur_seq,
                    "new_seq": next_seq,
                    "materials_spent": needed,
                    "profile": self._format_pathway_row(updated),
                }

            new_dig = max(0, digestion - max(0, int(lose_control_penalty)))
            new_mat = max(0, materials - 1)
            conn.execute(
                """
                UPDATE user_pathways
                SET digestion = ?, materials = ?, updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                """,
                (new_dig, new_mat, now, gid, uid),
            )
            updated = conn.execute(
                "SELECT * FROM user_pathways WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchone()
            return {
                "success": False,
                "lost_control": True,
                "chance_pct": chance_pct,
                "pathway_id": pid,
                "old_seq": cur_seq,
                "new_seq": cur_seq,
                "materials_spent": 1,
                "profile": self._format_pathway_row(updated),
            }

    def get_pathway_leaderboard(
        self, guild_id: int | str, limit: int = 10
    ) -> list[dict[str, Any]]:
        gid = str(guild_id)
        lim = max(1, min(25, int(limit)))
        with self._lock, self._connect(write=False) as conn:
            rows = conn.execute(
                """
                SELECT user_id, job_id, pathway_id, sequence_num, digestion, materials, works_completed
                FROM user_pathways
                WHERE guild_id = ? AND pathway_id IS NOT NULL AND sequence_num IS NOT NULL
                ORDER BY sequence_num ASC, digestion DESC, works_completed DESC
                LIMIT ?
                """,
                (gid, lim),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            seq = int(r["sequence_num"])
            out.append(
                {
                    "user_id": r["user_id"],
                    "job_id": r["job_id"],
                    "pathway_id": r["pathway_id"],
                    "sequence_num": seq,
                    "digestion": int(r["digestion"]),
                    "materials": int(r["materials"]),
                    "works_completed": int(r["works_completed"]),
                    "seq_info": get_sequence_info(r["pathway_id"], seq),
                }
            )
        return out
