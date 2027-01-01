"""Server Shop, Inventory, Buffs, Badges, and Nick Prank mixin for EconomyDB."""

from __future__ import annotations

import json
import sqlite3
import time
from typing import Any

from utils.economy_mixins.common import (
    BATTLE_BUFFS,
    DEFAULT_SHOP_CATALOG,
    InsufficientFundsError,
    ShopError,
    _EconomyMixinBase,
)


class ShopMixin(_EconomyMixinBase):
    def activate_battle_buff(
        self, guild_id: int | str, user_id: int | str, code: str
    ) -> None:
        gid, uid = str(guild_id), str(user_id)
        if code not in BATTLE_BUFFS:
            raise ShopError("Bùa không hợp lệ.")
        with self._lock, self._connect(write=True) as conn:
            if conn.execute(
                "SELECT 1 FROM user_buffs WHERE guild_id=? AND user_id=? AND buff_type='pve_next'",
                (gid, uid),
            ).fetchone():
                raise ShopError("Đã có bùa chờ trận PvE tiếp theo.")
            if not self._consume_inventory_by_effect_locked(conn, gid, uid, code):
                raise ShopError("Bạn chưa có bùa này.")
            conn.execute(
                "INSERT INTO user_buffs(guild_id,user_id,buff_type,charges,meta_json,updated_at) VALUES(?,?,'pve_next',1,?,?)",
                (gid, uid, json.dumps({"code": code}), int(time.time())),
            )

    def _consume_inventory_by_effect_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        effect_code: str,
    ) -> dict[str, Any] | None:
        row = conn.execute(
            """
            SELECT ui.item_id, ui.quantity, si.name, si.effect_code, si.effect_meta
            FROM user_inventory ui
            JOIN shop_items si ON si.id = ui.item_id
            WHERE ui.guild_id = ? AND ui.user_id = ? AND ui.quantity > 0 AND si.effect_code = ?
            ORDER BY ui.item_id ASC
            LIMIT 1
            """,
            (gid, uid, effect_code),
        ).fetchone()
        if row is None:
            return None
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
        meta = {}
        if row["effect_meta"]:
            try:
                meta = json.loads(row["effect_meta"])
            except Exception:
                meta = {}
        return {
            "item_id": item_id,
            "name": row["name"],
            "effect_code": row["effect_code"],
            "effect_meta": meta,
            "remaining_qty": max(0, qty - 1),
        }

    def _restore_inventory_item_locked(
        self,
        conn: sqlite3.Connection,
        gid: str,
        uid: str,
        item_id: int,
        now: int,
    ) -> None:
        conn.execute(
            """
            INSERT INTO user_inventory (guild_id, user_id, item_id, quantity, acquired_at)
            VALUES (?, ?, ?, 1, ?)
            ON CONFLICT(guild_id, user_id, item_id)
            DO UPDATE SET quantity = quantity + 1, acquired_at = excluded.acquired_at
            """,
            (gid, uid, int(item_id), now),
        )

    def list_shop_items(
        self, guild_id: int | str, *, include_disabled: bool = False
    ) -> list[dict[str, Any]]:
        gid = str(guild_id)
        where = "guild_id = ?" if include_disabled else "guild_id = ? AND enabled = 1"
        with self._lock, self._connect(write=False) as conn:
            rows = conn.execute(
                f"SELECT * FROM shop_items WHERE {where} ORDER BY price ASC, id ASC",
                (gid,),
            ).fetchall()
        items: list[dict[str, Any]] = []
        for r in rows:
            meta = {}
            if r["effect_meta"]:
                try:
                    meta = json.loads(r["effect_meta"])
                except Exception:
                    meta = {}
            items.append(
                {
                    "id": int(r["id"]),
                    "guild_id": r["guild_id"],
                    "name": r["name"],
                    "description": r["description"],
                    "price": int(r["price"]),
                    "item_type": r["item_type"],
                    "role_id": r["role_id"],
                    "effect_code": r["effect_code"],
                    "effect_meta": meta,
                    "stock": int(r["stock"]),
                    "max_per_user": int(r["max_per_user"]),
                    "enabled": bool(r["enabled"]),
                    "created_at": int(r["created_at"]),
                }
            )
        return items

    def create_shop_item(
        self,
        guild_id: int | str,
        *,
        name: str,
        price: int,
        description: str = "",
        item_type: str = "custom",
        role_id: int | str | None = None,
        effect_code: str | None = None,
        effect_meta: dict[str, Any] | None = None,
        stock: int = -1,
        max_per_user: int = 1,
    ) -> dict[str, Any]:
        gid = str(guild_id)
        clean_name = str(name or "").strip()[:80]
        if not clean_name:
            raise ShopError("Tên vật phẩm không được để trống.")
        p = int(price)
        if p < 1:
            raise ShopError("Giá vật phẩm phải >= 1.")
        if item_type in ("role", "powerup", "custom"):
            itype = item_type
        else:
            itype = "custom"
        rid = str(role_id) if (itype == "role" and role_id) else None
        if itype == "role" and not rid:
            raise ShopError("Vật phẩm loại Role bắt buộc phải có role_id.")
        ecode = str(effect_code).strip()[:64] if effect_code else None
        emeta_str = (
            json.dumps(effect_meta or {}, ensure_ascii=False) if effect_meta else None
        )
        stk = max(int(stock), -1)
        mpu = max(1, int(max_per_user))
        now = int(time.time())

        with self._lock, self._connect(write=True) as conn:
            cur = conn.execute(
                """
                INSERT INTO shop_items (
                    guild_id, name, description, price, item_type, role_id,
                    effect_code, effect_meta, stock, max_per_user, enabled, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                """,
                (
                    gid,
                    clean_name,
                    str(description or "").strip()[:300],
                    p,
                    itype,
                    rid,
                    ecode,
                    emeta_str,
                    stk,
                    mpu,
                    now,
                ),
            )
            item_id = int(cur.lastrowid or 0)
        return {
            "id": item_id,
            "guild_id": gid,
            "name": clean_name,
            "description": str(description or "").strip()[:300],
            "price": p,
            "item_type": itype,
            "role_id": rid,
            "effect_code": ecode,
            "effect_meta": effect_meta or {},
            "stock": stk,
            "max_per_user": mpu,
            "enabled": True,
            "created_at": now,
        }

    def seed_default_shop_items(self, guild_id: int | str) -> int:
        """Idempotently populate DEFAULT_SHOP_CATALOG for a guild (returns number of new items added)."""
        gid = str(guild_id)
        now = int(time.time())
        added = 0
        with self._lock, self._connect(write=True) as conn:
            self._sync_legacy_default_shop_descriptions(conn, gid)
            existing_codes = {
                r["effect_code"]
                for r in conn.execute(
                    "SELECT effect_code FROM shop_items WHERE guild_id = ? AND effect_code IS NOT NULL",
                    (gid,),
                ).fetchall()
            }
            for entry in DEFAULT_SHOP_CATALOG:
                code = entry["effect_code"]
                if code in existing_codes:
                    continue
                conn.execute(
                    """
                    INSERT INTO shop_items (
                        guild_id, name, description, price, item_type, role_id,
                        effect_code, effect_meta, stock, max_per_user, enabled, created_at
                    ) VALUES (?, ?, ?, ?, ?, NULL, ?, ?, -1, ?, 1, ?)
                    """,
                    (
                        gid,
                        entry["name"],
                        entry["description"],
                        int(entry["price"]),
                        entry["item_type"],
                        code,
                        json.dumps(entry.get("effect_meta") or {}, ensure_ascii=False),
                        int(entry.get("max_per_user", 1)),
                        now,
                    ),
                )
                added += 1
        return added

    def update_shop_item(
        self,
        guild_id: int | str,
        item_id: int,
        *,
        name: str | None = None,
        description: str | None = None,
        price: int | None = None,
        stock: int | None = None,
        max_per_user: int | None = None,
        enabled: bool | None = None,
    ) -> dict[str, Any]:
        """Update editable fields of an existing shop item (returns old and updated item dicts)."""
        gid = str(guild_id)
        iid = int(item_id)
        with self._lock, self._connect(write=True) as conn:
            row = conn.execute(
                "SELECT * FROM shop_items WHERE guild_id = ? AND id = ?",
                (gid, iid),
            ).fetchone()
            if row is None:
                raise ShopError(f"Không tìm thấy vật phẩm ID #{iid} trong cửa hàng.")

            def _row_to_item(r: sqlite3.Row) -> dict[str, Any]:
                meta = {}
                if r["effect_meta"]:
                    try:
                        meta = json.loads(r["effect_meta"])
                    except Exception:
                        meta = {}
                return {
                    "id": int(r["id"]),
                    "guild_id": r["guild_id"],
                    "name": r["name"],
                    "description": r["description"],
                    "price": int(r["price"]),
                    "item_type": r["item_type"],
                    "role_id": r["role_id"],
                    "effect_code": r["effect_code"],
                    "effect_meta": meta,
                    "stock": int(r["stock"]),
                    "max_per_user": int(r["max_per_user"]),
                    "enabled": bool(r["enabled"]),
                    "created_at": int(r["created_at"]),
                }

            old_item = _row_to_item(row)
            new_name = old_item["name"]
            if name is not None:
                clean_name = str(name).strip()[:80]
                if not clean_name:
                    raise ShopError("Tên vật phẩm không được để trống.")
                new_name = clean_name

            new_desc = old_item["description"]
            if description is not None:
                new_desc = str(description).strip()[:300]

            new_price = old_item["price"]
            if price is not None:
                p = int(price)
                if p < 1:
                    raise ShopError("Giá vật phẩm phải >= 1.")
                new_price = p

            new_stock = old_item["stock"]
            if stock is not None:
                stk = int(stock)
                if stk < -1:
                    raise ShopError("Kho phải >= -1 (-1 là vô hạn).")
                new_stock = stk

            new_max = old_item["max_per_user"]
            if max_per_user is not None:
                mpu = int(max_per_user)
                if mpu < 1 or mpu > 99:
                    raise ShopError("Giới hạn sở hữu mỗi người phải từ 1 đến 99.")
                new_max = mpu

            new_enabled = 1 if old_item["enabled"] else 0
            if enabled is not None:
                new_enabled = 1 if bool(enabled) else 0

            conn.execute(
                """
                UPDATE shop_items
                SET name = ?, description = ?, price = ?, stock = ?, max_per_user = ?, enabled = ?
                WHERE guild_id = ? AND id = ?
                """,
                (
                    new_name,
                    new_desc,
                    new_price,
                    new_stock,
                    new_max,
                    new_enabled,
                    gid,
                    iid,
                ),
            )
            updated_row = conn.execute(
                "SELECT * FROM shop_items WHERE guild_id = ? AND id = ?",
                (gid, iid),
            ).fetchone()
            return {"old": old_item, "item": _row_to_item(updated_row)}

    def delete_shop_item(self, guild_id: int | str, item_id: int) -> bool:
        with self._lock, self._connect(write=True) as conn:
            cur = conn.execute(
                "DELETE FROM shop_items WHERE guild_id = ? AND id = ?",
                (str(guild_id), int(item_id)),
            )
            return int(cur.rowcount or 0) > 0

    def buy_shop_item(
        self,
        guild_id: int | str,
        user_id: int | str,
        item_id: int,
        *,
        quantity: int = 1,
        discount_pct: int = 0,
    ) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        qty = int(quantity)
        if qty < 1:
            raise ShopError("Số lượng mua phải lớn hơn hoặc bằng 1.")
        if qty > 99:
            raise ShopError("Chỉ có thể mua tối đa **99** vật phẩm mỗi lần.")

        with self._lock, self._connect(write=True) as conn:
            item = conn.execute(
                "SELECT * FROM shop_items WHERE guild_id = ? AND id = ? AND enabled = 1",
                (gid, int(item_id)),
            ).fetchone()
            if item is None:
                raise ShopError("Không tìm thấy vật phẩm này trong cửa hàng.")

            if item["item_type"] == "role" and qty > 1:
                raise ShopError(
                    "Vật phẩm loại Role chỉ có thể mua số lượng **1** mỗi lần."
                )

            stock = int(item["stock"])
            if stock == 0:
                raise ShopError("Vật phẩm này đã hết hàng.")
            if stock > 0 and stock < qty:
                raise ShopError(
                    f"Kho chỉ còn **{stock}** vật phẩm này (bạn muốn mua **{qty}**)."
                )

            inv_row = conn.execute(
                "SELECT quantity FROM user_inventory WHERE guild_id = ? AND user_id = ? AND item_id = ?",
                (gid, uid, int(item_id)),
            ).fetchone()
            owned = int(inv_row["quantity"]) if inv_row else 0
            max_per = int(item["max_per_user"])
            if owned >= max_per:
                raise ShopError(
                    f"Bạn đã sở hữu tối đa ({owned}/{max_per}) vật phẩm này."
                )
            if owned + qty > max_per:
                remain = max(0, max_per - owned)
                raise ShopError(
                    f"Bạn chỉ có thể mua thêm tối đa **{remain}** vật phẩm này (đang sở hữu {owned}/{max_per})."
                )

            food = item["effect_code"]
            if food in ("pet_food_small", "pet_food_large"):
                limit = 5 if food == "pet_food_small" else 2
                day = self._today_vn(now)
                conn.execute(
                    """INSERT INTO food_purchases VALUES(?,?,?,?,?)
                    ON CONFLICT(guild_id,user_id,food) DO UPDATE SET day=excluded.day,
                    quantity=CASE WHEN day=excluded.day THEN quantity+excluded.quantity ELSE excluded.quantity END""",
                    (gid, uid, food, day, qty),
                )
                purchased_qty = conn.execute(
                    "SELECT quantity FROM food_purchases WHERE guild_id=? AND user_id=? AND food=?",
                    (gid, uid, food),
                ).fetchone()[0]
                if purchased_qty > limit:
                    raise ShopError(f"Chỉ mua được {limit} món này mỗi ngày.")
            raw_price = int(item["price"])
            eff_discount = (
                0
                if item["effect_code"] == "mute_special_30m"
                else max(0, min(15, int(discount_pct or 0)))
            )
            unit_price = (
                max(1, (raw_price * (100 - eff_discount)) // 100)
                if eff_discount > 0
                else raw_price
            )
            first_price = unit_price
            merchant = conn.execute(
                "SELECT expires_at,meta_json FROM user_buffs WHERE guild_id=? AND user_id=? AND buff_type='wandering_merchant' AND expires_at>?",
                (gid, uid, now),
            ).fetchone()
            merchant_expiry = 0
            if merchant:
                meta = json.loads(merchant["meta_json"] or "{}")
                purchased = meta.setdefault("purchased_item_ids", [])
                if int(item_id) not in purchased:
                    first_price = min(unit_price, max(1, raw_price // 2))
                    purchased.append(int(item_id))
                    merchant_expiry = int(merchant["expires_at"])
                    conn.execute(
                        "UPDATE user_buffs SET meta_json=?,updated_at=? WHERE guild_id=? AND user_id=? AND buff_type='wandering_merchant'",
                        (json.dumps(meta), now, gid, uid),
                    )
            total_price = first_price + unit_price * (qty - 1)
            original_total_price = raw_price * qty

            wallet = self._ensure_wallet_row(conn, gid, uid, now)
            bal = int(wallet["balance"])
            if bal < total_price:
                raise InsufficientFundsError(bal, total_price)

            new_bal = bal - total_price
            conn.execute(
                "UPDATE wallets SET balance = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (new_bal, now, gid, uid),
            )
            if stock > 0:
                conn.execute(
                    "UPDATE shop_items SET stock = stock - ? WHERE id = ?",
                    (qty, int(item_id)),
                )
            conn.execute(
                """
                INSERT INTO user_inventory (guild_id, user_id, item_id, quantity, acquired_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(guild_id, user_id, item_id)
                DO UPDATE SET quantity = quantity + excluded.quantity, acquired_at = excluded.acquired_at
                """,
                (gid, uid, int(item_id), qty, now),
            )
            self._insert_tx(
                conn,
                gid=gid,
                uid=uid,
                delta=-total_price,
                balance_after=new_bal,
                tx_type="shop_buy",
                source="shop",
                meta={
                    "item_id": int(item_id),
                    "item_name": item["name"],
                    "quantity": qty,
                    "unit_price": unit_price,
                    "first_price": first_price,
                    "discount_pct": eff_discount,
                },
                now=now,
            )
            return {
                "item": {
                    "id": int(item["id"]),
                    "name": item["name"],
                    "description": item["description"],
                    "price": unit_price,
                    "original_price": raw_price,
                    "item_type": item["item_type"],
                    "role_id": item["role_id"],
                    "effect_code": item["effect_code"],
                },
                "quantity": qty,
                "unit_price": unit_price,
                "total_price": total_price,
                "first_price": first_price,
                "merchant_expiry": merchant_expiry,
                "original_unit_price": raw_price,
                "original_total_price": original_total_price,
                "discount_applied": eff_discount,
                "balance_after": new_bal,
                "owned_after": owned + qty,
            }

    def refund_shop_purchase(
        self,
        guild_id: int | str,
        user_id: int | str,
        item_id: int,
        price: int,
        quantity: int = 1,
        merchant_expiry: int = 0,
    ) -> None:
        """Roll back a shop purchase if Discord role assignment fails."""
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        qty = max(1, int(quantity))
        with self._lock, self._connect(write=True) as conn:
            wallet = self._ensure_wallet_row(conn, gid, uid, now)
            if merchant_expiry > now:
                buff = conn.execute(
                    "SELECT meta_json FROM user_buffs WHERE guild_id=? AND user_id=? AND buff_type='wandering_merchant' AND expires_at=?",
                    (gid, uid, merchant_expiry),
                ).fetchone()
                if buff:
                    meta = json.loads(buff["meta_json"] or "{}")
                    purchased = meta.get("purchased_item_ids", [])
                    if int(item_id) in purchased:
                        purchased.remove(int(item_id))
                        conn.execute(
                            "UPDATE user_buffs SET meta_json=?,updated_at=? WHERE guild_id=? AND user_id=? AND buff_type='wandering_merchant'",
                            (json.dumps(meta), now, gid, uid),
                        )
            new_bal = int(wallet["balance"]) + int(price)
            conn.execute(
                "UPDATE wallets SET balance = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
                (new_bal, now, gid, uid),
            )
            conn.execute(
                "UPDATE shop_items SET stock = CASE WHEN stock >= 0 THEN stock + ? ELSE stock END WHERE id = ?",
                (qty, int(item_id)),
            )
            conn.execute(
                """
                UPDATE user_inventory SET quantity = MAX(0, quantity - ?)
                WHERE guild_id = ? AND user_id = ? AND item_id = ?
                """,
                (qty, gid, uid, int(item_id)),
            )
            conn.execute(
                "DELETE FROM user_inventory WHERE guild_id = ? AND user_id = ? AND item_id = ? AND quantity <= 0",
                (gid, uid, int(item_id)),
            )
            self._insert_tx(
                conn,
                gid=gid,
                uid=uid,
                delta=int(price),
                balance_after=new_bal,
                tx_type="shop_refund",
                source="shop",
                meta={
                    "item_id": int(item_id),
                    "quantity": qty,
                    "reason": "role_assign_failed",
                },
                now=now,
            )

    def get_user_inventory(
        self, guild_id: int | str, user_id: int | str
    ) -> list[dict[str, Any]]:
        gid, uid = str(guild_id), str(user_id)
        with self._lock, self._connect(write=False) as conn:
            rows = conn.execute(
                """
                SELECT ui.item_id, ui.quantity, ui.acquired_at,
                       si.name, si.description, si.price, si.item_type, si.role_id,
                       si.effect_code, si.effect_meta
                FROM user_inventory ui
                JOIN shop_items si ON si.id = ui.item_id
                WHERE ui.guild_id = ? AND ui.user_id = ? AND ui.quantity > 0
                ORDER BY ui.acquired_at DESC
                """,
                (gid, uid),
            ).fetchall()
        results: list[dict[str, Any]] = []
        for r in rows:
            meta = {}
            if r["effect_meta"]:
                try:
                    meta = json.loads(r["effect_meta"])
                except Exception:
                    meta = {}
            results.append(
                {
                    "item_id": int(r["item_id"]),
                    "name": r["name"],
                    "description": r["description"],
                    "price": int(r["price"]),
                    "item_type": r["item_type"],
                    "role_id": r["role_id"],
                    "effect_code": r["effect_code"],
                    "effect_meta": meta,
                    "quantity": int(r["quantity"]),
                    "acquired_at": int(r["acquired_at"]),
                }
            )
        return results

    def consume_inventory_by_effect(
        self,
        guild_id: int | str,
        user_id: int | str,
        effect_code: str,
    ) -> dict[str, Any] | None:
        with self._lock, self._connect(write=True) as conn:
            return self._consume_inventory_by_effect_locked(
                conn, str(guild_id), str(user_id), effect_code
            )

    def grant_inventory_by_effect(
        self,
        guild_id: int | str,
        user_id: int | str,
        effect_code: str,
        qty: int = 1,
    ) -> bool:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self._lock, self._connect(write=True) as conn:
            item = conn.execute(
                "SELECT id FROM shop_items WHERE guild_id = ? AND effect_code = ? LIMIT 1",
                (gid, effect_code),
            ).fetchone()
            if item is None:
                return False
            conn.execute(
                """
                INSERT INTO user_inventory (guild_id, user_id, item_id, quantity, acquired_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(guild_id, user_id, item_id)
                DO UPDATE SET quantity = quantity + excluded.quantity, acquired_at = excluded.acquired_at
                """,
                (gid, uid, int(item["id"]), max(1, int(qty)), now),
            )
            return True

    def count_inventory_by_effect(
        self, guild_id: int | str, user_id: int | str, effect_code: str
    ) -> int:
        gid, uid = str(guild_id), str(user_id)
        with self._lock, self._connect(write=False) as conn:
            row = conn.execute(
                """
                SELECT COALESCE(SUM(ui.quantity), 0) AS total
                FROM user_inventory ui
                JOIN shop_items si ON si.id = ui.item_id
                WHERE ui.guild_id = ? AND ui.user_id = ? AND si.effect_code = ?
                """,
                (gid, uid, effect_code),
            ).fetchone()
            return int(row["total"]) if row else 0

    def get_all_passive_item_counts(
        self, guild_id: int | str, user_id: int | str
    ) -> dict[str, int]:
        gid, uid = str(guild_id), str(user_id)
        with self._lock, self._connect(write=False) as conn:
            rows = conn.execute(
                """
                SELECT si.effect_code, SUM(ui.quantity) AS qty
                FROM user_inventory ui
                JOIN shop_items si ON si.id = ui.item_id
                WHERE ui.guild_id = ? AND ui.user_id = ? AND ui.quantity > 0 AND si.effect_code IS NOT NULL
                GROUP BY si.effect_code
                """,
                (gid, uid),
            ).fetchall()
        return {r["effect_code"]: int(r["qty"]) for r in rows}

    def set_timed_buff(
        self,
        guild_id: int | str,
        user_id: int | str,
        buff_type: str,
        duration_sec: int,
        *,
        meta: dict[str, Any] | None = None,
        stack: bool = True,
    ) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self._lock, self._connect(write=True) as conn:
            row = conn.execute(
                "SELECT expires_at, meta_json FROM user_buffs WHERE guild_id = ? AND user_id = ? AND buff_type = ?",
                (gid, uid, buff_type),
            ).fetchone()
            base_ts = (
                max(now, int(row["expires_at"])) if (stack and row is not None) else now
            )
            new_exp = base_ts + max(1, int(duration_sec))
            meta_str = json.dumps(meta or {}, ensure_ascii=False)
            conn.execute(
                """
                INSERT INTO user_buffs (guild_id, user_id, buff_type, expires_at, charges, meta_json, updated_at)
                VALUES (?, ?, ?, ?, 0, ?, ?)
                ON CONFLICT(guild_id, user_id, buff_type)
                DO UPDATE SET expires_at = excluded.expires_at, meta_json = excluded.meta_json, updated_at = excluded.updated_at
                """,
                (gid, uid, buff_type, new_exp, meta_str, now),
            )
        return {"buff_type": buff_type, "expires_at": new_exp, "meta": meta or {}}

    def set_persistent_buff(
        self,
        guild_id: int | str,
        user_id: int | str,
        buff_type: str,
        meta: dict[str, Any],
    ) -> dict[str, Any]:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        meta_str = json.dumps(meta, ensure_ascii=False)
        with self._lock, self._connect(write=True) as conn:
            conn.execute(
                """
                INSERT INTO user_buffs (guild_id, user_id, buff_type, expires_at, charges, meta_json, updated_at)
                VALUES (?, ?, ?, 0, 0, ?, ?)
                ON CONFLICT(guild_id, user_id, buff_type)
                DO UPDATE SET meta_json = excluded.meta_json, updated_at = excluded.updated_at
                """,
                (gid, uid, buff_type, meta_str, now),
            )
        return {"buff_type": buff_type, "expires_at": 0, "meta": meta}

    def get_active_buff(
        self, guild_id: int | str, user_id: int | str, buff_type: str
    ) -> dict[str, Any] | None:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self._lock, self._connect(write=False) as conn:
            row = conn.execute(
                "SELECT * FROM user_buffs WHERE guild_id = ? AND user_id = ? AND buff_type = ?",
                (gid, uid, buff_type),
            ).fetchone()
        if row is None:
            return None
        exp = int(row["expires_at"])
        if exp > 0 and exp <= now:
            return None
        meta = {}
        if row["meta_json"]:
            try:
                meta = json.loads(row["meta_json"])
            except Exception:
                meta = {}
        return {
            "buff_type": row["buff_type"],
            "expires_at": exp,
            "charges": int(row["charges"]),
            "meta": meta,
            "updated_at": int(row["updated_at"]),
        }

    def get_all_user_buffs(
        self, guild_id: int | str, user_id: int | str
    ) -> dict[str, dict[str, Any]]:
        gid, uid = str(guild_id), str(user_id)
        now = int(time.time())
        with self._lock, self._connect(write=False) as conn:
            rows = conn.execute(
                "SELECT * FROM user_buffs WHERE guild_id = ? AND user_id = ?",
                (gid, uid),
            ).fetchall()
        out: dict[str, dict[str, Any]] = {}
        for r in rows:
            exp = int(r["expires_at"])
            if exp > 0 and exp <= now:
                continue
            meta = {}
            if r["meta_json"]:
                try:
                    meta = json.loads(r["meta_json"])
                except Exception:
                    meta = {}
            out[r["buff_type"]] = {
                "buff_type": r["buff_type"],
                "expires_at": exp,
                "charges": int(r["charges"]),
                "meta": meta,
            }
        return out

    def get_all_dashboard_badges(
        self, guild_id: int | str
    ) -> dict[str, dict[str, str]]:
        gid = str(guild_id)
        with self._lock, self._connect(write=False) as conn:
            rows = conn.execute(
                "SELECT user_id, meta_json FROM user_buffs WHERE guild_id = ? AND buff_type = 'dashboard_badge'",
                (gid,),
            ).fetchall()
        badges: dict[str, dict[str, str]] = {}
        for r in rows:
            try:
                meta = json.loads(r["meta_json"] or "{}")
            except Exception:
                continue
            label = str(meta.get("label") or "").strip()
            if label:
                badges[r["user_id"]] = {
                    "label": label[:24],
                    "color": str(meta.get("color") or "#7aa7ce"),
                }
        return badges

    def save_nick_prank(
        self,
        guild_id: int | str,
        target_user_id: int | str,
        actor_user_id: int | str,
        original_nick: str | None,
        prank_nick: str,
        expires_at: int,
    ) -> None:
        with self._lock, self._connect(write=True) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO active_nick_pranks (
                    guild_id, target_user_id, actor_user_id, original_nick, prank_nick, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    str(guild_id),
                    str(target_user_id),
                    str(actor_user_id),
                    original_nick,
                    prank_nick,
                    int(expires_at),
                ),
            )

    def get_nick_prank(
        self, guild_id: int | str, target_user_id: int | str
    ) -> dict[str, Any] | None:
        now = int(time.time())
        with self._lock, self._connect(write=False) as conn:
            row = conn.execute(
                "SELECT * FROM active_nick_pranks WHERE guild_id = ? AND target_user_id = ? AND expires_at > ?",
                (str(guild_id), str(target_user_id), now),
            ).fetchone()
        return dict(row) if row else None

    def get_expired_nick_pranks(self) -> list[dict[str, Any]]:
        now = int(time.time())
        with self._lock, self._connect(write=False) as conn:
            rows = conn.execute(
                "SELECT * FROM active_nick_pranks WHERE expires_at <= ?",
                (now,),
            ).fetchall()
        return [dict(r) for r in rows]

    def delete_nick_prank(self, guild_id: int | str, target_user_id: int | str) -> None:
        with self._lock, self._connect(write=True) as conn:
            conn.execute(
                "DELETE FROM active_nick_pranks WHERE guild_id = ? AND target_user_id = ?",
                (str(guild_id), str(target_user_id)),
            )
