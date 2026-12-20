"""Lò Rèn Pháp Bảo: Cường Hóa (+1..+15), Kế Thừa, Tẩy Luyện, Luyện Hóa, Hoán Hình, Luyện Chế Đỏ & Mở kho."""

from __future__ import annotations

from dataclasses import dataclass
import math
import random
from typing import Any

from pve.constants import RARITY_INDEX
from pve.data import get_game_data
from pve.items import (
    clone_item,
    generate_item,
    roll_affix_value,
    slot_affix_pool,
    weighted_pick_affix,
)
from pve.progression import sc_hunt_base


class ForgeError(ValueError):
    """Lỗi nghiệp vụ khi thao tác Lò Rèn không hợp lệ."""


@dataclass(frozen=True)
class EnhancePreview:
    current_level: int
    target_level: int
    max_enhance: int
    base_rate: float
    pity_bonus: float
    talisman_bonus: float
    effective_rate: float
    sc_cost: int
    stone_cost: int
    can_downgrade: bool


@dataclass
class EnhanceOutcome:
    success: bool
    downgraded: bool
    ho_phu_saved: bool
    old_level: int
    new_level: int
    sc_cost: int
    stone_cost: int
    effective_rate: float
    item: dict[str, Any]
    ho_phu_consumed: bool = False


def enhance_step_cost(target_level: int, ilv: int, *, cost_mult: float = 1.0) -> tuple[int, int]:
    """Chi phí Cường Hóa lên cấp `target_level` (1..15) ở `ilv`:
    - SC = `round(2 * n^2 * (1 + iLv/5) * cost_mult)`
    - Huyền Thiết = `ceil(n/2)` nếu n <= 10, ngược lại `n - 5`
    """
    gd = get_game_data()
    n = int(target_level)
    if n < 1 or n > int(gd.enhance["max_level"]):
        raise ForgeError(f"Cấp Cường Hóa đích không hợp lệ: +{n}")
    f = gd.enhance["sc_formula"]
    sc = max(1, round(float(f["base_mult"]) * (n * n) * (1.0 + max(1, int(ilv)) / float(f["ilv_divisor"])) * max(0.1, float(cost_mult))))
    stones = math.ceil(n / 2) if n <= 10 else (n - 5)
    return int(sc), int(stones)


def preview_enhance(
    item: dict[str, Any],
    *,
    use_thien_cong_phu: bool = False,
    use_ho_phu: bool = False,
    cost_mult: float = 1.0,
) -> EnhancePreview:
    """Tính toán trước tỉ lệ thành công, Thiên Công Tích Lũy và chi phí Cường Hóa."""
    gd = get_game_data()
    cur = int(item.get("enhance", 0))
    rarity = str(item["rarity"])
    max_enh = int(gd.rarities[rarity]["max_enhance"])
    if cur >= max_enh:
        raise ForgeError(f"Pháp Bảo phẩm {gd.rarities[rarity]['name']} đã đạt giới hạn Cường Hóa +{max_enh}.")

    target = cur + 1
    rates: list[float] = gd.enhance["success_rates"]
    base_rate = float(rates[target - 1])

    pity_lv = int(item.get("pity_level", 0))
    pity_bonus = float(item.get("pity_bonus", 0.0)) if pity_lv == target else 0.0
    talisman_bonus = float(gd.enhance["thien_cong_phu_flat_bonus"]) if use_thien_cong_phu else 0.0
    eff_rate = min(100.0, round(base_rate + pity_bonus + talisman_bonus, 2))

    sc_cost, stone_cost = enhance_step_cost(target, int(item["ilv"]), cost_mult=cost_mult)
    downgrade_from = int(gd.enhance["downgrade_from_target"])
    eff_ho_phu = bool(use_ho_phu) and (target >= downgrade_from)
    can_downgrade = (target >= downgrade_from) and not eff_ho_phu

    return EnhancePreview(
        current_level=cur,
        target_level=target,
        max_enhance=max_enh,
        base_rate=base_rate,
        pity_bonus=round(pity_bonus, 2),
        talisman_bonus=talisman_bonus,
        effective_rate=eff_rate,
        sc_cost=sc_cost,
        stone_cost=stone_cost,
        can_downgrade=can_downgrade,
    )


def attempt_enhance(
    item: dict[str, Any],
    rng: random.Random,
    *,
    use_thien_cong_phu: bool = False,
    use_ho_phu: bool = False,
    cost_mult: float = 1.0,
) -> EnhanceOutcome:
    """Thực hiện 1 lần đập Cường Hóa (cập nhật bảo hiểm Thiên Công Tích Lũy và lịch sử tiêu hao)."""
    gd = get_game_data()
    prev = preview_enhance(item, use_thien_cong_phu=use_thien_cong_phu, use_ho_phu=use_ho_phu, cost_mult=cost_mult)
    updated = clone_item(item)

    updated["sc_spent"] = int(updated.get("sc_spent", 0)) + prev.sc_cost
    updated["stones_spent"] = int(updated.get("stones_spent", 0)) + prev.stone_cost

    roll = rng.uniform(0.0, 100.0)
    downgrade_from = int(gd.enhance["downgrade_from_target"])
    eff_ho_phu = bool(use_ho_phu) and (prev.target_level >= downgrade_from)
    pity_frac = float(gd.enhance["pity_bonus_fraction"])

    if roll < prev.effective_rate:
        updated["enhance"] = prev.target_level
        updated["pity_level"] = 0
        updated["pity_bonus"] = 0.0
        return EnhanceOutcome(
            success=True,
            downgraded=False,
            ho_phu_saved=False,
            old_level=prev.current_level,
            new_level=prev.target_level,
            sc_cost=prev.sc_cost,
            stone_cost=prev.stone_cost,
            effective_rate=prev.effective_rate,
            item=updated,
            ho_phu_consumed=eff_ho_phu,
        )

    # Thất bại: kiểm tra tụt cấp từ +13 trở lên
    if prev.target_level >= downgrade_from:
        if eff_ho_phu:
            # Hộ Phù giữ nguyên cấp hiện tại, nên tiếp tục cộng dồn Thiên Công Tích Lũy ở cấp target
            new_lv = prev.current_level
            updated["enhance"] = new_lv
            updated["pity_level"] = prev.target_level
            updated["pity_bonus"] = round(prev.pity_bonus + prev.base_rate * pity_frac, 2)
            return EnhanceOutcome(
                success=False,
                downgraded=False,
                ho_phu_saved=True,
                old_level=prev.current_level,
                new_level=new_lv,
                sc_cost=prev.sc_cost,
                stone_cost=prev.stone_cost,
                effective_rate=prev.effective_rate,
                item=updated,
                ho_phu_consumed=True,
            )

        # Tụt 1 cấp -> cấp thử tiếp theo đổi nên reset Thiên Công Tích Lũy theo SPEC §5
        new_lv = max(0, prev.current_level - 1)
        updated["enhance"] = new_lv
        updated["pity_level"] = 0
        updated["pity_bonus"] = 0.0
        return EnhanceOutcome(
            success=False,
            downgraded=True,
            ho_phu_saved=False,
            old_level=prev.current_level,
            new_level=new_lv,
            sc_cost=prev.sc_cost,
            stone_cost=prev.stone_cost,
            effective_rate=prev.effective_rate,
            item=updated,
            ho_phu_consumed=False,
        )

    # Thất bại ở +1..+12: giữ nguyên cấp và cộng +50% tỉ lệ gốc vào Thiên Công Tích Lũy (KHÔNG tiêu Hộ Phù)
    updated["pity_level"] = prev.target_level
    updated["pity_bonus"] = round(prev.pity_bonus + prev.base_rate * pity_frac, 2)
    return EnhanceOutcome(
        success=False,
        downgraded=False,
        ho_phu_saved=False,
        old_level=prev.current_level,
        new_level=prev.current_level,
        sc_cost=prev.sc_cost,
        stone_cost=prev.stone_cost,
        effective_rate=prev.effective_rate,
        item=updated,
        ho_phu_consumed=False,
    )


def dismantle_yield(item: dict[str, Any], *, refund_stones: bool = True) -> tuple[int, int]:
    """Tính `(linh_tran, huyen_thiet_hoan)` khi Luyện Hóa 1 Pháp Bảo."""
    gd = get_game_data()
    dust = int(gd.rarities[str(item["rarity"])]["dust"])
    if not refund_stones:
        return dust, 0
    ratio = float(gd.enhance["dismantle"]["stone_refund_ratio"])
    stones = int(math.floor(int(item.get("stones_spent", 0)) * ratio))
    return dust, stones


def transfer_cost(src_item: dict[str, Any], dst_item: dict[str, Any], *, cost_mult: float = 1.0) -> tuple[int, int, int]:
    """Tính `(sc_cost, dust_cost, transferred_level)` cho Kế Thừa cường hóa (SPEC §5)."""
    gd = get_game_data()
    if src_item.get("id") == dst_item.get("id"):
        raise ForgeError("Không thể Kế Thừa trên cùng một Pháp Bảo.")
    if src_item.get("slot") != dst_item.get("slot"):
        raise ForgeError("Hai Pháp Bảo phải cùng vị trí trang bị để Kế Thừa.")
    if src_item.get("locked"):
        raise ForgeError("Pháp Bảo nguồn đang bị khóa, hãy mở khóa trước khi Kế Thừa.")
    if src_item.get("equipped"):
        raise ForgeError("Pháp Bảo nguồn đang được trang bị, hãy tháo ra trước khi Kế Thừa.")

    src_enh = int(src_item.get("enhance", 0))
    dst_enh = int(dst_item.get("enhance", 0))
    if src_enh <= 0:
        raise ForgeError("Pháp Bảo nguồn chưa được Cường Hóa (+0).")
    if src_enh <= dst_enh:
        raise ForgeError(f"Cấp Cường Hóa nguồn (+{src_enh}) phải cao hơn đích (+{dst_enh}).")

    dst_rarity = str(dst_item["rarity"])
    max_dst_enh = int(gd.rarities[dst_rarity]["max_enhance"])
    if src_enh > max_dst_enh:
        raise ForgeError(
            f"Pháp Bảo đích phẩm {gd.rarities[dst_rarity]['name']} chỉ nhận tối đa +{max_dst_enh} (nguồn đang +{src_enh})."
        )

    dst_ilv = int(dst_item["ilv"])
    nominal_sum = sum(enhance_step_cost(k, dst_ilv, cost_mult=cost_mult)[0] for k in range(1, src_enh + 1))
    tcfg = gd.enhance["transfer"]
    sc_cost = max(1, round(float(tcfg["nominal_sc_ratio"]) * nominal_sum))
    dust_cost = int(tcfg["dust_per_level"]) * src_enh
    return int(sc_cost), int(dust_cost), src_enh


def execute_transfer(
    src_item: dict[str, Any],
    dst_item: dict[str, Any],
    *,
    cost_mult: float = 1.0,
) -> tuple[dict[str, Any], int, int, int]:
    """Thực thi Kế Thừa: trả về `(updated_dst, sc_cost, dust_cost, dismantle_dust_from_src)`.

    Theo SPEC §5: món nguồn bị Luyện Hóa, vẫn nhận Linh Trần theo phẩm nhưng KHÔNG hoàn Huyền Thiết.
    """
    sc_cost, dust_cost, new_enh = transfer_cost(src_item, dst_item, cost_mult=cost_mult)
    updated_dst = clone_item(dst_item)
    updated_dst["enhance"] = new_enh
    updated_dst["pity_level"] = 0
    updated_dst["pity_bonus"] = 0.0
    src_dust, _ = dismantle_yield(src_item, refund_stones=False)
    return updated_dst, sc_cost, dust_cost, src_dust


def reroll_cost(item: dict[str, Any], mode: str, *, cost_mult: float = 1.0) -> tuple[int, int]:
    """Tính `(sc_cost, dust_cost)` cho `mai_giua` hoặc `tay_luyen` (SPEC §5)."""
    gd = get_game_data()
    rcfg = gd.enhance["reroll"]
    if mode not in ("mai_giua", "tay_luyen"):
        raise ForgeError(f"Kiểu Tẩy Luyện không hợp lệ: {mode}")

    rarity = str(item["rarity"])
    if rarity == "pham":
        raise ForgeError("Pháp Bảo phẩm Phàm không có dòng chỉ số để Tẩy Luyện.")

    mcfg = rcfg[mode]
    base_dust = int(mcfg["dust_by_rarity"][rarity])
    base_sc = sc_hunt_base(int(item["ilv"])) * float(mcfg["sc_hunt_mult"]) * max(0.1, float(cost_mult))

    if mode == "tay_luyen":
        rcount = max(0, int(item.get("reroll_count", 0)))
        mult = min(float(rcfg["max_cost_mult"]), float(rcfg["cost_growth"]) ** rcount)
    else:
        mult = 1.0

    return max(1, round(base_sc * mult)), max(1, round(base_dust * mult))


def execute_reroll(
    item: dict[str, Any],
    affix_index: int,
    mode: str,
    rng: random.Random,
    *,
    cost_mult: float = 1.0,
) -> tuple[dict[str, Any], int, int, dict[str, Any], dict[str, Any]]:
    """Mài Giũa (đổi giá trị) hoặc Tẩy Luyện (đổi loại + giá trị) dòng `affix_index` (0-based)."""
    sc_cost, dust_cost = reroll_cost(item, mode, cost_mult=cost_mult)
    affixes = list(item.get("affixes") or [])
    if affix_index < 0 or affix_index >= len(affixes):
        raise ForgeError(f"Vị trí dòng chỉ số không hợp lệ (1..{len(affixes)}).")

    target_aff = affixes[affix_index]
    if target_aff.get("fixed"):
        raise ForgeError("Không thể Tẩy Luyện dòng chỉ số cố định của Bộ Trang Phục (Set).")

    rarity = str(item["rarity"])
    slot = str(item["slot"])
    updated = clone_item(item)
    old_entry = dict(target_aff)

    if mode == "mai_giua":
        new_val = roll_affix_value(str(old_entry["id"]), rarity, rng)
        new_entry = {"id": str(old_entry["id"]), "val": new_val, "fixed": False}
    else:
        other_ids = {str(a["id"]) for idx, a in enumerate(affixes) if idx != affix_index}
        pool = [aid for aid in slot_affix_pool(slot) if aid not in other_ids]
        if not pool:
            raise ForgeError("Không còn dòng chỉ số hợp lệ để Tẩy Luyện.")
        picked_id = weighted_pick_affix(pool, rng)
        new_val = roll_affix_value(picked_id, rarity, rng)
        new_entry = {"id": picked_id, "val": new_val, "fixed": False}
        updated["reroll_count"] = int(updated.get("reroll_count", 0)) + 1

    updated["affixes"][affix_index] = new_entry
    return updated, sc_cost, dust_cost, old_entry, new_entry


def hoanhinh_cost(item: dict[str, Any], *, cost_mult: float = 1.0) -> tuple[int, int]:
    """Chi phí Hoán Hình: `5 * sc_hunt(iLv) * cost_mult` SC + `30 * max(1, rarity_index)` Linh Trần (SPEC §5 & D3)."""
    gd = get_game_data()
    hcfg = gd.enhance["hoanhinh"]
    slot = str(item["slot"])
    if slot not in hcfg["allowed_slots"]:
        raise ForgeError("Chỉ Vũ Khí Chính và Vũ Khí Phụ mới có thể Hoán Hình.")
    if item.get("unique_id"):
        raise ForgeError("Pháp Bảo Cam/Đỏ có tên riêng không thể Hoán Hình.")

    r_idx = RARITY_INDEX[str(item["rarity"])]
    sc_cost = max(1, round(sc_hunt_base(int(item["ilv"])) * float(hcfg["sc_hunt_mult"]) * max(0.1, float(cost_mult))))
    dust_cost = int(hcfg["dust_per_rarity_index"]) * max(1, r_idx)
    return int(sc_cost), int(dust_cost)


def execute_hoanhinh(
    item: dict[str, Any],
    new_base_type: str,
    rng: random.Random,
    *,
    cost_mult: float = 1.0,
) -> tuple[dict[str, Any], int, int]:
    """Đổi loại Chủ Khí / Phụ Khí trong cùng ô, giữ phẩm/iLv/quality/enhance, roll lại affix không hợp lệ."""
    gd = get_game_data()
    sc_cost, dust_cost = hoanhinh_cost(item, cost_mult=cost_mult)
    slot = str(item["slot"])

    if slot == "weapon":
        if new_base_type not in gd.weapons:
            raise ForgeError(f"Loại Vũ Khí Chính không tồn tại: {new_base_type}")
    elif slot == "offhand":
        if new_base_type not in gd.offhands:
            raise ForgeError(f"Loại Vũ Khí Phụ không tồn tại: {new_base_type}")

    if str(item.get("base_type")) == new_base_type:
        raise ForgeError("Pháp Bảo đã thuộc loại binh khí này rồi.")

    updated = clone_item(item)
    updated["base_type"] = new_base_type

    valid_pool = set(slot_affix_pool(slot))
    rarity = str(updated["rarity"])
    kept_affixes: list[dict[str, Any]] = []
    used_ids: set[str] = set()
    reroll_slots = 0

    for aff in updated.get("affixes") or []:
        aid = str(aff["id"])
        if aid in valid_pool and aid not in used_ids:
            kept_affixes.append(aff)
            used_ids.add(aid)
        else:
            reroll_slots += 1

    avail = [aid for aid in slot_affix_pool(slot) if aid not in used_ids]
    for _ in range(min(reroll_slots, len(avail))):
        picked = weighted_pick_affix(avail, rng)
        avail.remove(picked)
        kept_affixes.append({"id": picked, "val": roll_affix_value(picked, rarity, rng), "fixed": False})

    updated["affixes"] = kept_affixes
    return updated, sc_cost, dust_cost


def craft_mythic_item(
    unique_id: str,
    player_level: int,
    rng: random.Random,
    *,
    item_id: str | None = None,
    now_ts: int = 0,
) -> tuple[dict[str, Any], int]:
    """Luyện Chế 1 trong 8 Pháp Bảo Đỏ bằng 15 Mảnh Thiên Đạo (SPEC §5)."""
    gd = get_game_data()
    mythic_pool = gd.uniques_cfg["mythic_pool"]
    if unique_id not in mythic_pool:
        raise ForgeError(f"Pháp Bảo Đỏ không nằm trong danh sách Luyện Chế: {unique_id}")
    cost = int(gd.economy["mythic_craft"]["manh_thien_dao_cost"])
    ilv = max(1, min(50, int(player_level)))
    item = generate_item(ilv, "do", rng, unique_id=unique_id, item_id=item_id, now_ts=now_ts)
    return item, cost


def inventory_expansion_cost(current_expansions: int, *, cost_mult: float = 1.0) -> tuple[int, int]:
    """Trả về `(sc_cost, added_slots)` cho lần mở rộng kho kế tiếp."""
    gd = get_game_data()
    inv_cfg = gd.economy["inventory"]
    prices: list[int] = inv_cfg["expansion_prices"]
    idx = max(0, int(current_expansions))
    if idx >= len(prices):
        raise ForgeError(f"Kho Pháp Bảo đã mở rộng tối đa ({len(prices)} lần).")
    return max(1, round(int(prices[idx]) * max(0.1, float(cost_mult)))), int(inv_cfg["expansion_step"])
