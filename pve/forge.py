"""Lò Rèn Pháp Bảo: Cường Hóa (+1..+15), Kế Thừa, Tẩy Luyện, Luyện Hóa, Hoán Hình, Luyện Chế Đỏ, Tế Luyện, Khắc Linh Văn, Tinh Luyện Đồ Đỏ & Mở kho."""

from __future__ import annotations

import functools
import json
import math
import random
from dataclasses import dataclass
from pathlib import Path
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


def enhance_step_cost(
    target_level: int, ilv: int, *, cost_mult: float = 1.0
) -> tuple[int, int]:
    """Chi phí Cường Hóa lên cấp `target_level` (1..15) ở `ilv`:
    - SC = `round(2 * n^2 * (1 + iLv/5) * cost_mult)`
    - Huyền Thiết = `ceil(n/2)` nếu n <= 10, ngược lại `n - 5`
    """
    gd = get_game_data()
    n = int(target_level)
    if n < 1 or n > int(gd.enhance["max_level"]):
        raise ForgeError(f"Cấp Cường Hóa đích không hợp lệ: +{n}")
    f = gd.enhance["sc_formula"]
    sc = max(
        1,
        round(
            float(f["base_mult"])
            * (n * n)
            * (1.0 + max(1, int(ilv)) / float(f["ilv_divisor"]))
            * max(0.1, float(cost_mult))
        ),
    )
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
        raise ForgeError(
            f"Pháp Bảo phẩm {gd.rarities[rarity]['name']} đã đạt giới hạn Cường Hóa +{max_enh}."
        )

    target = cur + 1
    rates: list[float] = gd.enhance["success_rates"]
    base_rate = float(rates[target - 1])

    pity_lv = int(item.get("pity_level", 0))
    pity_bonus = float(item.get("pity_bonus", 0.0)) if pity_lv == target else 0.0
    talisman_bonus = (
        float(gd.enhance["thien_cong_phu_flat_bonus"]) if use_thien_cong_phu else 0.0
    )
    eff_rate = min(100.0, round(base_rate + pity_bonus + talisman_bonus, 2))

    sc_cost, stone_cost = enhance_step_cost(
        target, int(item["ilv"]), cost_mult=cost_mult
    )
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
    prev = preview_enhance(
        item,
        use_thien_cong_phu=use_thien_cong_phu,
        use_ho_phu=use_ho_phu,
        cost_mult=cost_mult,
    )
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
            updated["pity_bonus"] = round(
                prev.pity_bonus + prev.base_rate * pity_frac, 2
            )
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


def dismantle_yield(
    item: dict[str, Any], *, refund_stones: bool = True
) -> tuple[int, int]:
    """Tính `(linh_tran, huyen_thiet_hoan)` khi Luyện Hóa 1 Pháp Bảo."""
    gd = get_game_data()
    dust = int(gd.rarities[str(item["rarity"])]["dust"])
    if not refund_stones:
        return dust, 0
    ratio = float(gd.enhance["dismantle"]["stone_refund_ratio"])
    stones = math.floor(int(item.get("stones_spent", 0)) * ratio)
    return dust, stones


def transfer_cost(
    src_item: dict[str, Any], dst_item: dict[str, Any], *, cost_mult: float = 1.0
) -> tuple[int, int, int]:
    """Tính `(sc_cost, dust_cost, transferred_level)` cho Kế Thừa cường hóa (SPEC §5)."""
    gd = get_game_data()
    if src_item.get("id") == dst_item.get("id"):
        raise ForgeError("Không thể Kế Thừa trên cùng một Pháp Bảo.")
    if src_item.get("slot") != dst_item.get("slot"):
        raise ForgeError("Hai Pháp Bảo phải cùng vị trí trang bị để Kế Thừa.")
    if src_item.get("locked"):
        raise ForgeError("Pháp Bảo nguồn đang bị khóa, hãy mở khóa trước khi Kế Thừa.")
    if src_item.get("equipped"):
        raise ForgeError(
            "Pháp Bảo nguồn đang được trang bị, hãy tháo ra trước khi Kế Thừa."
        )

    src_enh = int(src_item.get("enhance", 0))
    dst_enh = int(dst_item.get("enhance", 0))
    if src_enh <= 0:
        raise ForgeError("Pháp Bảo nguồn chưa được Cường Hóa (+0).")
    if src_enh <= dst_enh:
        raise ForgeError(
            f"Cấp Cường Hóa nguồn (+{src_enh}) phải cao hơn đích (+{dst_enh})."
        )

    dst_rarity = str(dst_item["rarity"])
    max_dst_enh = int(gd.rarities[dst_rarity]["max_enhance"])
    if src_enh > max_dst_enh:
        raise ForgeError(
            f"Pháp Bảo đích phẩm {gd.rarities[dst_rarity]['name']} chỉ nhận tối đa +{max_dst_enh} (nguồn đang +{src_enh})."
        )

    dst_ilv = int(dst_item["ilv"])
    nominal_sum = sum(
        enhance_step_cost(k, dst_ilv, cost_mult=cost_mult)[0]
        for k in range(1, src_enh + 1)
    )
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


def reroll_cost(
    item: dict[str, Any], mode: str, *, cost_mult: float = 1.0
) -> tuple[int, int]:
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
    base_sc = (
        sc_hunt_base(int(item["ilv"]))
        * float(mcfg["sc_hunt_mult"])
        * max(0.1, float(cost_mult))
    )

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
        raise ForgeError(
            "Không thể Tẩy Luyện dòng chỉ số cố định của Bộ Trang Phục (Set)."
        )

    rarity = str(item["rarity"])
    slot = str(item["slot"])
    updated = clone_item(item)
    old_entry = dict(target_aff)

    if mode == "mai_giua":
        new_val = roll_affix_value(str(old_entry["id"]), rarity, rng)
        new_entry = {"id": str(old_entry["id"]), "val": new_val, "fixed": False}
    else:
        other_ids = {
            str(a["id"]) for idx, a in enumerate(affixes) if idx != affix_index
        }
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
    sc_cost = max(
        1,
        round(
            sc_hunt_base(int(item["ilv"]))
            * float(hcfg["sc_hunt_mult"])
            * max(0.1, float(cost_mult))
        ),
    )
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
    elif slot == "offhand" and new_base_type not in gd.offhands:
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
        kept_affixes.append(
            {"id": picked, "val": roll_affix_value(picked, rarity, rng), "fixed": False}
        )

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
        raise ForgeError(
            f"Pháp Bảo Đỏ không nằm trong danh sách Luyện Chế: {unique_id}"
        )
    cost = int(gd.economy["mythic_craft"]["manh_thien_dao_cost"])
    ilv = max(1, min(50, int(player_level)))
    item = generate_item(
        ilv, "do", rng, unique_id=unique_id, item_id=item_id, now_ts=now_ts
    )
    return item, cost


def inventory_expansion_cost(
    current_expansions: int, *, cost_mult: float = 1.0
) -> tuple[int, int]:
    """Trả về `(sc_cost, added_slots)` cho lần mở rộng kho kế tiếp."""
    gd = get_game_data()
    inv_cfg = gd.economy["inventory"]
    prices: list[int] = inv_cfg["expansion_prices"]
    idx = max(0, int(current_expansions))
    if idx >= len(prices):
        raise ForgeError(f"Kho Pháp Bảo đã mở rộng tối đa ({len(prices)} lần).")
    return max(1, round(int(prices[idx]) * max(0.1, float(cost_mult)))), int(
        inv_cfg["expansion_step"]
    )


# =============================================================================
# ENDGAME FORGE (IDEA 3): TẾ LUYỆN iLv/SET, KHẮC LINH VĂN, TINH LUYỆN ĐỒ ĐỎ
# =============================================================================


@functools.lru_cache(maxsize=1)
def _load_endgame_forge_fallback() -> dict[str, Any]:
    path = (
        Path(__file__).resolve().parent.parent
        / "game_data"
        / "pve"
        / "endgame_forge.json"
    )
    if not path.is_file():
        raise FileNotFoundError(f"Thiếu file dữ liệu Endgame Forge: {path}")
    with path.open("r", encoding="utf-8") as fp:
        loaded = json.load(fp)
    if not isinstance(loaded, dict):
        raise ValueError(f"File Endgame Forge phải là JSON object: {path}")
    return loaded


def get_endgame_forge_config() -> dict[str, Any]:
    """Lấy cấu hình `endgame_forge.json` từ `GameData` (có fallback an toàn nếu chưa nạp vào GameData)."""
    gd = get_game_data()
    cfg = getattr(gd, "endgame_forge", None)
    if isinstance(cfg, dict) and cfg:
        return cfg
    return _load_endgame_forge_fallback()


def slot_engraving_pool(slot: str) -> list[str]:
    """Danh sách ID Linh Văn hợp lệ cho vị trí trang bị `slot`."""
    engravings = get_endgame_forge_config().get("engravings") or {}
    return [
        eid for eid, ecfg in engravings.items() if slot in (ecfg.get("slots") or [])
    ]


def get_engraving_info(engraving: dict[str, Any] | None) -> dict[str, Any] | None:
    """Trả về cấu hình tĩnh của Linh Văn đang khắc trên Pháp Bảo (hoặc `None`)."""
    if not isinstance(engraving, dict) or not engraving.get("id"):
        return None
    engravings = get_endgame_forge_config().get("engravings") or {}
    return engravings.get(str(engraving["id"]))


def format_engraving_description(engraving: dict[str, Any]) -> str:
    """Định dạng mô tả chi tiết cho 1 Linh Văn kèm giá trị thực tế đã khắc."""
    ecfg = get_engraving_info(engraving)
    if ecfg is None:
        return str(engraving.get("id", "Linh Văn"))
    val = engraving.get("val", 0)
    val_disp = f"{val:g}" if isinstance(val, float) else str(val)
    tpl = str(ecfg.get("description", ""))
    try:
        return tpl.format(val=val_disp)
    except (KeyError, ValueError):
        return tpl


def get_mythic_refine_params(unique_id: str, refine_level: int = 0) -> dict[str, float]:
    """Tính bộ tham số hiệu ứng Thiên Ấn của Pháp Bảo Đỏ tại mức Tinh Luyện `refine_level` (0..4)."""
    mcfg = get_endgame_forge_config().get("mythic_refine") or {}
    max_ref = int(mcfg.get("max_refine", 4))
    r = max(0, min(max_ref, int(refine_level or 0)))
    ucfg = (mcfg.get("uniques") or {}).get(str(unique_id))
    if not ucfg:
        return {}
    base = ucfg.get("base") or {}
    per_lv = ucfg.get("per_level") or {}
    keys = set(base.keys()) | set(per_lv.keys())
    return {
        k: round(float(base.get(k, 0.0)) + float(per_lv.get(k, 0.0)) * r, 6)
        for k in keys
    }


def format_mythic_refine_description(unique_id: str, refine_level: int = 0) -> str:
    """Định dạng mô tả Thiên Ấn của Pháp Bảo Đỏ theo bậc Tinh Luyện thực tế (`0..4` = Bậc 1..5)."""
    gd = get_game_data()
    mcfg = get_endgame_forge_config().get("mythic_refine") or {}
    ucfg = (mcfg.get("uniques") or {}).get(str(unique_id))
    if not ucfg:
        base_u = gd.uniques.get(str(unique_id)) or {}
        return str(base_u.get("description", ""))

    params = get_mythic_refine_params(unique_id, refine_level)
    base_spd = float(
        ((gd.uniques.get(str(unique_id)) or {}).get("stats") or {}).get("spd", 30)
    )
    ctx: dict[str, float] = dict(params)
    if "strike_mult" in params:
        ctx["strike_pct"] = params["strike_mult"] * 100.0
    if "second_hit_mult" in params:
        ctx["second_hit_pct"] = params["second_hit_mult"] * 100.0
    if "cur_hp_pct" in params:
        ctx["cur_hp_pct_disp"] = params["cur_hp_pct"] * 100.0
    if "def_down_per_debuff" in params:
        ctx["def_down_pct"] = params["def_down_per_debuff"] * 100.0
    if "burst_mult" in params:
        ctx["burst_pct"] = params["burst_mult"] * 100.0
    if "explode_mult" in params:
        ctx["explode_pct"] = params["explode_mult"] * 100.0
    if "puppet_atk_bonus" in params:
        ctx["puppet_atk_pct"] = params["puppet_atk_bonus"] * 100.0
    if "extra_spd" in params:
        ctx["total_spd"] = base_spd + params["extra_spd"]
    if "revive_hp_pct" in params:
        ctx["revive_pct"] = params["revive_hp_pct"] * 100.0

    tpl = str(ucfg.get("description_template", ""))
    try:
        return tpl.format(**ctx)
    except (KeyError, ValueError):
        base_u = gd.uniques.get(str(unique_id)) or {}
        return str(base_u.get("description", ""))


def _roll_engraving_value(ecfg: dict[str, Any], rng: random.Random) -> int | float:
    lo, hi = ecfg["range"][0], ecfg["range"][1]
    if ecfg.get("is_float"):
        return round(rng.uniform(float(lo), float(hi)), 2)
    return int(rng.randint(int(lo), int(hi)))


def _weighted_pick_engraving(
    pool_ids: list[str], engravings: dict[str, dict[str, Any]], rng: random.Random
) -> str:
    weights = [float(engravings[eid].get("weight", 10)) for eid in pool_ids]
    total = sum(weights)
    pick = rng.uniform(0.0, total)
    acc = 0.0
    for eid, w in zip(pool_ids, weights):
        acc += w
        if pick <= acc:
            return eid
    return pool_ids[-1]


def _upgrade_affix_value_to_cam(affix_entry: dict[str, Any]) -> int | float:
    """Nâng tỉ lệ giá trị dòng affix từ khung Tím lên khung Cam (không bao giờ giảm giá trị)."""
    gd = get_game_data()
    aid = str(affix_entry["id"])
    acfg = gd.affixes.get(aid)
    old_val = affix_entry["val"]
    if not acfg:
        return old_val
    ranges = acfg.get("ranges") or {}
    tim_bounds = ranges.get("tim")
    cam_bounds = ranges.get("cam")
    if not tim_bounds or not cam_bounds:
        return old_val
    t_lo, t_hi = float(tim_bounds[0]), float(tim_bounds[1])
    c_lo, c_hi = float(cam_bounds[0]), float(cam_bounds[1])
    span = t_hi - t_lo
    pct = 0.5 if span <= 0 else max(0.0, min(1.0, (float(old_val) - t_lo) / span))
    scaled = c_lo + pct * (c_hi - c_lo)
    upgraded = max(float(old_val), scaled)
    upgraded = max(c_lo, min(c_hi, upgraded))
    if acfg.get("is_float"):
        return round(upgraded, 2)
    return round(upgraded)


def ascend_ilv_cost(
    item: dict[str, Any],
    *,
    target_ilv: int = 50,
    cost_mult: float = 1.0,
) -> dict[str, int]:
    """Tính chi phí Tế Luyện Thăng Cấp iLv lên `target_ilv` (mặc định 50) cho Pháp Bảo Tím/Cam/Đỏ."""
    cfg = get_endgame_forge_config()["ascend_ilv"]
    rarity = str(item.get("rarity", ""))
    allowed = cfg.get("allowed_rarities") or ["tim", "cam", "do"]
    if rarity not in allowed:
        raise ForgeError(
            "Chỉ Pháp Bảo phẩm Tím, Cam hoặc Đỏ mới có thể Tế Luyện Thăng Cấp iLv."
        )

    max_target = int(cfg.get("target_ilv", 50))
    eff_target = int(target_ilv)
    if eff_target < 1 or eff_target > max_target:
        raise ForgeError(
            f"Cấp vật phẩm đích không hợp lệ (1..{max_target}): iLv {eff_target}."
        )

    cur_ilv = int(item.get("ilv", 1))
    if cur_ilv >= eff_target:
        raise ForgeError(
            f"Pháp Bảo đã đạt iLv {cur_ilv}, không cần Thăng Cấp lên iLv {eff_target}."
        )

    delta = eff_target - cur_ilv
    rm = float((cfg.get("rarity_mult") or {}).get(rarity, 1.0))
    mult = max(0.1, float(cost_mult))

    raw_sc = (float(cfg["base_sc"]) + float(cfg["sc_per_ilv"]) * delta) * rm * mult
    raw_dust = (
        float(cfg["base_linh_tran"]) + float(cfg["linh_tran_per_ilv"]) * delta
    ) * rm
    raw_stones = (
        float(cfg["base_huyen_thiet"])
        + math.ceil(delta * float(cfg["huyen_thiet_per_ilv"]))
    ) * rm
    lv_step = max(1, int(cfg.get("ilv_per_linh_van_thach", 10)))
    raw_lvt = int(cfg["base_linh_van_thach"]) + math.ceil(delta / lv_step)

    return {
        "sc": max(1, round(raw_sc)),
        "linh_tran": max(1, round(raw_dust)),
        "huyen_thiet": max(1, round(raw_stones)),
        "linh_van_thach": max(1, int(raw_lvt)),
        "target_ilv": eff_target,
    }


def execute_ascend_ilv(
    item: dict[str, Any],
    *,
    target_ilv: int = 50,
    cost_mult: float = 1.0,
) -> tuple[dict[str, Any], dict[str, int]]:
    """Thực thi Tế Luyện Thăng Cấp iLv lên `target_ilv` (mặc định 50)."""
    costs = ascend_ilv_cost(item, target_ilv=target_ilv, cost_mult=cost_mult)
    updated = clone_item(item)
    updated["ilv"] = costs["target_ilv"]
    return updated, costs


def ascend_set_rarity_cost(
    item: dict[str, Any],
    *,
    cost_mult: float = 1.0,
) -> dict[str, int]:
    """Tính chi phí Thăng Phẩm mảnh Bộ Trang Phục (Set) từ Tím lên Cam (+15, mở dòng affix thứ 4)."""
    gd = get_game_data()
    cfg = get_endgame_forge_config()["ascend_set_rarity"]
    sid = item.get("set_id")
    if not sid or sid not in gd.sets:
        raise ForgeError("Chỉ mảnh Bộ Trang Phục (Set) mới có thể Thăng Phẩm Set.")

    from_rarity = str(cfg.get("from_rarity", "tim"))
    rarity = str(item.get("rarity", ""))
    if rarity != from_rarity:
        if rarity == str(cfg.get("to_rarity", "cam")):
            raise ForgeError("Mảnh Bộ Trang Phục này đã được Thăng Phẩm lên Cam rồi.")
        raise ForgeError(
            "Chỉ mảnh Bộ Trang Phục phẩm Tím mới có thể Thăng Phẩm lên Cam."
        )

    target_ilv = int(cfg.get("target_ilv", 50))
    mult = max(0.1, float(cost_mult))
    sc_total = max(1, round(float(cfg["sc"]) * mult))
    linh_tran = int(cfg["linh_tran"])
    huyen_thiet = int(cfg["huyen_thiet"])
    linh_van_thach = int(cfg["linh_van_thach"])
    manh_thien_dao = int(cfg["manh_thien_dao"])

    cur_ilv = int(item.get("ilv", 1))
    if cur_ilv < target_ilv:
        ilv_costs = ascend_ilv_cost(item, target_ilv=target_ilv, cost_mult=cost_mult)
        sc_total += ilv_costs["sc"]
        linh_tran += ilv_costs["linh_tran"]
        huyen_thiet += ilv_costs["huyen_thiet"]
        linh_van_thach += ilv_costs["linh_van_thach"]

    return {
        "sc": int(sc_total),
        "linh_tran": int(linh_tran),
        "huyen_thiet": int(huyen_thiet),
        "linh_van_thach": int(linh_van_thach),
        "manh_thien_dao": int(manh_thien_dao),
    }


def execute_ascend_set_rarity(
    item: dict[str, Any],
    rng: random.Random,
    *,
    cost_mult: float = 1.0,
) -> tuple[dict[str, Any], dict[str, int], dict[str, Any]]:
    """Thăng Phẩm mảnh Set từ Tím lên Cam (iLv 50, max_enhance 15, giữ `set_id` & 2 dòng cố định, thêm dòng thứ 4)."""
    cfg = get_endgame_forge_config()["ascend_set_rarity"]
    costs = ascend_set_rarity_cost(item, cost_mult=cost_mult)
    to_rarity = str(cfg.get("to_rarity", "cam"))
    target_ilv = int(cfg.get("target_ilv", 50))

    updated = clone_item(item)
    updated["rarity"] = to_rarity
    updated["ilv"] = target_ilv

    upgraded_affixes: list[dict[str, Any]] = []
    existing_ids: set[str] = set()
    for aff in updated.get("affixes") or []:
        aid = str(aff["id"])
        existing_ids.add(aid)
        upgraded_affixes.append(
            {
                "id": aid,
                "val": _upgrade_affix_value_to_cam(aff),
                "fixed": bool(aff.get("fixed", False)),
            }
        )

    slot = str(updated["slot"])
    pool = [aid for aid in slot_affix_pool(slot) if aid not in existing_ids]
    if not pool:
        raise ForgeError(
            "Không còn dòng chỉ số hợp lệ để mở khóa dòng thứ 4 cho mảnh Set."
        )

    picked_id = weighted_pick_affix(pool, rng)
    new_affix: dict[str, Any] = {
        "id": picked_id,
        "val": roll_affix_value(picked_id, to_rarity, rng),
        "fixed": False,
    }
    upgraded_affixes.append(new_affix)
    updated["affixes"] = upgraded_affixes
    return updated, costs, dict(new_affix)


def engrave_cost(
    item: dict[str, Any],
    mode: str = "khac_moi",
    *,
    cost_mult: float = 1.0,
) -> dict[str, int]:
    """Tính chi phí Khắc Linh Văn (`khac_moi` đổi loại + số; `mai_van` mài lại số giữ nguyên loại)."""
    cfg = get_endgame_forge_config()
    ecfg_meta = cfg["engravings_cfg"]
    engravings = cfg["engravings"]
    if mode not in ("khac_moi", "mai_van"):
        raise ForgeError(f"Chế độ Khắc Linh Văn không hợp lệ: {mode}")

    min_enh = int(ecfg_meta.get("min_enhance", 12))
    cur_enh = int(item.get("enhance", 0) or 0)
    if cur_enh < min_enh:
        raise ForgeError(
            f"Pháp Bảo phải đạt Cường Hóa +{min_enh} trở lên mới có thể Khắc Linh Văn (hiện +{cur_enh})."
        )

    slot = str(item.get("slot", ""))
    pool = slot_engraving_pool(slot)
    if not pool:
        raise ForgeError(f"Vị trí trang bị '{slot}' không hỗ trợ Khắc Linh Văn.")

    if mode == "mai_van":
        cur_eng = item.get("engraving")
        if (
            not isinstance(cur_eng, dict)
            or str(cur_eng.get("id", "")) not in engravings
        ):
            raise ForgeError("Pháp Bảo chưa khắc Linh Văn để Mài Giũa chỉ số.")

    mcfg = ecfg_meta["modes"][mode]
    mult = max(0.1, float(cost_mult))
    return {
        "sc": max(1, round(float(mcfg["sc"]) * mult)),
        "linh_tran": int(mcfg["linh_tran"]),
        "linh_van_thach": int(mcfg["linh_van_thach"]),
    }


def execute_engrave(
    item: dict[str, Any],
    mode: str,
    rng: random.Random,
    *,
    cost_mult: float = 1.0,
) -> tuple[dict[str, Any], dict[str, int], dict[str, Any] | None, dict[str, Any]]:
    """Thực thi Khắc Linh Văn (`khac_moi` hoặc `mai_van`), trả về `(updated_item, costs, old_engraving, new_engraving)`."""
    cfg = get_endgame_forge_config()
    engravings = cfg["engravings"]
    costs = engrave_cost(item, mode=mode, cost_mult=cost_mult)

    updated = clone_item(item)
    raw_old = item.get("engraving")
    old_engraving = (
        dict(raw_old) if (isinstance(raw_old, dict) and raw_old.get("id")) else None
    )

    if mode == "mai_van":
        assert old_engraving is not None
        eid = str(old_engraving["id"])
        new_val = _roll_engraving_value(engravings[eid], rng)
        new_engraving: dict[str, Any] = {"id": eid, "val": new_val}
    else:
        pool = slot_engraving_pool(str(updated["slot"]))
        if (
            old_engraving is not None
            and str(old_engraving["id"]) in pool
            and len(pool) > 1
        ):
            pool = [eid for eid in pool if eid != str(old_engraving["id"])]
        picked_id = _weighted_pick_engraving(pool, engravings, rng)
        new_val = _roll_engraving_value(engravings[picked_id], rng)
        new_engraving = {"id": picked_id, "val": new_val}

    updated["engraving"] = dict(new_engraving)
    return updated, costs, old_engraving, dict(new_engraving)


def refine_mythic_cost(
    item: dict[str, Any],
    *,
    use_duplicate: bool = False,
    cost_mult: float = 1.0,
) -> dict[str, int]:
    """Tính chi phí Tinh Luyện Pháp Bảo Đỏ lên bậc tiếp theo (R1→R5, `refine_level` 0→4)."""
    gd = get_game_data()
    mcfg = get_endgame_forge_config()["mythic_refine"]
    rarity = str(item.get("rarity", ""))
    uid = item.get("unique_id")
    if rarity != "do" or not uid or uid not in gd.uniques_cfg["mythic_pool"]:
        raise ForgeError("Chỉ Pháp Bảo phẩm Đỏ mới có thể Tinh Luyện.")

    max_ref = int(mcfg.get("max_refine", 4))
    cur_ref = max(0, int(item.get("refine_level", 0) or 0))
    if cur_ref >= max_ref:
        raise ForgeError(f"Pháp Bảo Đỏ đã đạt Tinh Luyện tối đa (Bậc {max_ref + 1}).")

    next_ref = cur_ref + 1
    step = mcfg["steps"][str(next_ref)]
    mult = max(0.1, float(cost_mult))

    if use_duplicate:
        sc_ratio = float(mcfg.get("duplicate_discount_sc_ratio", 0.5))
        dust_ratio = float(mcfg.get("duplicate_discount_dust_ratio", 0.5))
        sc_cost = max(1, round(float(step["sc"]) * sc_ratio * mult))
        dust_cost = max(1, round(float(step["linh_tran"]) * dust_ratio))
        shard_cost = 0
    else:
        sc_cost = max(1, round(float(step["sc"]) * mult))
        dust_cost = int(step["linh_tran"])
        shard_cost = int(step["manh_thien_dao"])

    return {
        "sc": int(sc_cost),
        "linh_tran": int(dust_cost),
        "manh_thien_dao": int(shard_cost),
        "next_refine_level": int(next_ref),
    }


def execute_refine_mythic(
    item: dict[str, Any],
    *,
    sacrifice_item: dict[str, Any] | None = None,
    cost_mult: float = 1.0,
) -> tuple[dict[str, Any], dict[str, int]]:
    """Thực thi Tinh Luyện Pháp Bảo Đỏ (+1 bậc) bằng Mảnh Thiên Đạo hoặc dung hợp Pháp Bảo Đỏ trùng tên."""
    use_dup = sacrifice_item is not None
    costs = refine_mythic_cost(item, use_duplicate=use_dup, cost_mult=cost_mult)

    if sacrifice_item is not None:
        if item.get("id") is not None and sacrifice_item.get("id") == item.get("id"):
            raise ForgeError(
                "Không thể dùng chính Pháp Bảo đang Tinh Luyện làm vật dung hợp."
            )
        if str(sacrifice_item.get("rarity", "")) != "do" or sacrifice_item.get(
            "unique_id"
        ) != item.get("unique_id"):
            raise ForgeError(
                "Pháp Bảo dung hợp phải là Pháp Bảo Đỏ trùng tên cùng loại."
            )
        if sacrifice_item.get("equipped"):
            raise ForgeError(
                "Pháp Bảo dung hợp đang được trang bị, hãy tháo ra trước khi Tinh Luyện."
            )
        if sacrifice_item.get("locked"):
            raise ForgeError(
                "Pháp Bảo dung hợp đang bị khóa, hãy mở khóa trước khi Tinh Luyện."
            )

    updated = clone_item(item)
    updated["refine_level"] = costs["next_refine_level"]
    return updated, costs
