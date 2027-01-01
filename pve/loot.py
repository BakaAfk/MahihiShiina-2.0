"""Bảng rơi phẩm màu, Cơ Duyên (MF), Bảo hiểm Cam 80, rương Hung Thú và Mảnh Thiên Đạo."""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any

from pve.constants import RARITY_IDS, RARITY_INDEX, STAT_CAPS
from pve.data import get_game_data
from pve.items import generate_item
from pve.progression import sc_hunt_base, tuvi_hunt_base


@dataclass
class LootOutcome:
    raw_sc: int = 0
    raw_tuvi: int = 0
    huyen_thiet: int = 0
    manh_thien_dao: int = 0
    items: list[dict[str, Any]] = field(default_factory=list)
    cam_pity_after: int = 0
    pity_triggered: bool = False


def resolve_drop_table_name(
    table_key: str,
    *,
    boss_floor: int | None = None,
    player_level: int = 1,
) -> str:
    """Ánh xạ khóa bảng rơi sang bảng cụ thể theo tầng boss / cấp người chơi."""
    gd = get_game_data()
    mythic_min_lv = int(gd.drop_tables["mythic_min_level"])

    if table_key == "sub_boss" and boss_floor == 45:
        return "sub_boss_45"
    if table_key == "zone_boss" and boss_floor == 50:
        return "zone_boss_50"
    if table_key == "chest_kim":
        return (
            "chest_kim_high" if int(player_level) >= mythic_min_lv else "chest_kim_low"
        )
    return table_key


def roll_rarity(
    table_name: str,
    rng: random.Random,
    *,
    mf_pct: float = 0.0,
    cam_pity: int = 0,
    count_pity: bool = False,
    min_rarity: str | None = None,
    player_level: int = 1,
    boss_floor: int | None = None,
) -> tuple[str, int, bool]:
    """Roll phẩm màu từ bảng rơi có tính Cơ Duyên và Bảo hiểm Cam 80.

    Trả về `(rarity_id, new_cam_pity, pity_triggered)`.
    - Khi `count_pity=True` và `cam_pity >= 80`: chắc chắn ra `"cam"` và reset `new_cam_pity = 0`.
    - Nếu roll tự nhiên ra `"cam"` hoặc `"do"`: reset `new_cam_pity = 0`.
    - Ngược lại nếu `count_pity=True`: tăng `new_cam_pity = cam_pity + 1`.
    """
    gd = get_game_data()
    threshold = int(gd.drop_tables["cam_pity_threshold"])
    cur_pity = max(0, int(cam_pity))

    if count_pity and cur_pity >= threshold:
        return "cam", 0, True

    resolved = resolve_drop_table_name(
        table_name, boss_floor=boss_floor, player_level=player_level
    )
    raw_weights = gd.drop_tables["tables"][resolved]
    eff_mf = max(0.0, min(STAT_CAPS["mf"], float(mf_pct))) / 100.0
    mf_set = set(gd.drop_tables["mf_eligible_rarities"])
    min_idx = RARITY_INDEX.get(min_rarity, 0)

    weights: list[tuple[str, float]] = []
    for rid in RARITY_IDS:
        if RARITY_INDEX[rid] < min_idx:
            continue
        w = float(raw_weights.get(rid, 0.0))
        if w <= 0.0:
            continue
        if rid in mf_set and eff_mf > 0.0:
            w *= 1.0 + eff_mf
        weights.append((rid, w))

    if not weights:
        fallback_r = min_rarity if min_rarity in RARITY_INDEX else "lam"
        new_pity = (
            0
            if fallback_r in ("cam", "do")
            else (cur_pity + 1 if count_pity else cur_pity)
        )
        return fallback_r, new_pity, False

    total = sum(w for _, w in weights)
    pick = rng.uniform(0.0, total)
    chosen = weights[-1][0]
    acc = 0.0
    for rid, w in weights:
        acc += w
        if pick <= acc:
            chosen = rid
            break

    if count_pity:
        new_pity = 0 if chosen in ("cam", "do") else cur_pity + 1
    else:
        new_pity = 0 if chosen in ("cam", "do") else cur_pity
    return chosen, new_pity, False


def generate_dropped_item(
    ilv: int,
    rarity: str,
    rng: random.Random,
    *,
    school_id: str | None = None,
    set_source_id: str | None = None,
    unique_source_key: str | None = None,
    forced_slot: str | None = None,
    now_ts: int = 0,
) -> dict[str, Any]:
    """Sinh Pháp Bảo rơi từ quái/boss/rương có xét tỷ lệ ra mảnh Set hoặc Cam/Đỏ có tên."""
    gd = get_game_data()

    # 1. Phẩm Đỏ rơi tự nhiên: chọn đều 1 trong 8 Pháp Bảo Đỏ
    if rarity == "do":
        mythic_pool: list[str] = list(gd.uniques_cfg["mythic_pool"])
        if forced_slot:
            filtered = [
                uid for uid in mythic_pool if gd.uniques[uid]["slot"] == forced_slot
            ]
            if filtered:
                mythic_pool = filtered
        uid = rng.choice(mythic_pool)
        return generate_item(
            ilv, "do", rng, unique_id=uid, school_id=school_id, now_ts=now_ts
        )

    # 2. Phẩm Cam từ nguồn có bảng riêng: 40% ra món Cam có tên của nguồn đó
    if rarity == "cam" and unique_source_key:
        pool = list(
            (gd.uniques_cfg.get("source_pools") or {}).get(unique_source_key) or []
        )
        if forced_slot:
            pool = [uid for uid in pool if gd.uniques[uid]["slot"] == forced_slot]
        named_chance = float(gd.uniques_cfg.get("named_cam_chance_on_source", 0.40))
        if pool and rng.random() < named_chance:
            uid = rng.choice(pool)
            return generate_item(
                ilv, "cam", rng, unique_id=uid, school_id=school_id, now_ts=now_ts
            )

    # 3. Phẩm Tím ở Yêu Vương tầng 10/20/30/40/50: 35% thành mảnh Set
    if rarity == "tim" and set_source_id and set_source_id in gd.sets:
        set_chance = float(gd.sets_cfg.get("set_drop_chance_on_tim", 0.35))
        if (
            forced_slot is None or forced_slot in gd.sets_cfg["set_slots"]
        ) and rng.random() < set_chance:
            return generate_item(
                ilv,
                "tim",
                rng,
                slot=forced_slot,
                set_id=set_source_id,
                school_id=school_id,
                now_ts=now_ts,
            )

    return generate_item(
        ilv, rarity, rng, slot=forced_slot, school_id=school_id, now_ts=now_ts
    )


def roll_hunt_loot(
    monster_level: int,
    rng: random.Random,
    *,
    is_elite: bool = False,
    school_id: str | None = None,
    mf_pct: float = 0.0,
    cam_pity: int = 0,
    now_ts: int = 0,
) -> LootOutcome:
    """Tính thưởng 1 trận Săn Yêu thắng (không tăng bảo hiểm Cam)."""
    gd = get_game_data()
    act_key = "hunt_elite" if is_elite else "hunt"
    act = gd.economy["activities"][act_key]

    raw_sc = round(sc_hunt_base(monster_level) * float(act["sc_mult"]))
    raw_tuvi = round(tuvi_hunt_base(monster_level) * float(act["tuvi_mult"]))
    stones = int(act["stone_count"]) if rng.random() < float(act["stone_chance"]) else 0

    items: list[dict[str, Any]] = []
    pity = int(cam_pity)
    if rng.random() < float(act["item_drop_chance"]):
        rarity, pity, _ = roll_rarity(
            "hunt",
            rng,
            mf_pct=mf_pct,
            cam_pity=pity,
            count_pity=False,
            player_level=monster_level,
        )
        items.append(
            generate_dropped_item(
                monster_level, rarity, rng, school_id=school_id, now_ts=now_ts
            )
        )

    return LootOutcome(
        raw_sc=raw_sc,
        raw_tuvi=raw_tuvi,
        huyen_thiet=stones,
        items=items,
        cam_pity_after=pity,
    )


def roll_boss_loot(
    boss_floor: int,
    rng: random.Random,
    *,
    first_clear: bool = False,
    school_id: str | None = None,
    mf_pct: float = 0.0,
    cam_pity: int = 0,
    player_level: int = 1,
    now_ts: int = 0,
) -> LootOutcome:
    """Tính thưởng khi hạ Yêu Vương / Tiểu Yêu Vương (có đếm bảo hiểm Cam và thưởng hạ lần đầu)."""
    gd = get_game_data()
    bcfg = gd.bosses_by_floor[int(boss_floor)]
    tier = str(bcfg["tier"])  # sub_boss | zone_boss
    lv = int(bcfg["level"])
    act = gd.economy["activities"][tier]

    sc_units = float(act["sc_mult"])
    tuvi_units = float(act["tuvi_mult"])
    stones = int(act["stone_count"])
    item_count = int(act["item_count"])

    items: list[dict[str, Any]] = []
    pity = int(cam_pity)
    any_pity = False
    set_id = bcfg.get("set_id")
    unique_source = bcfg.get("unique_source")

    for _ in range(item_count):
        rarity, pity, trig = roll_rarity(
            tier,
            rng,
            mf_pct=mf_pct,
            cam_pity=pity,
            count_pity=True,
            player_level=max(lv, int(player_level)),
            boss_floor=boss_floor,
        )
        any_pity = any_pity or trig
        items.append(
            generate_dropped_item(
                lv,
                rarity,
                rng,
                school_id=school_id,
                set_source_id=set_id,
                unique_source_key=unique_source,
                now_ts=now_ts,
            )
        )

    if first_clear:
        fc = gd.economy["activities"]["first_clear_bonus"]
        sc_units += float(fc["sc_mult"])
        tuvi_units += float(fc["tuvi_mult"])
        stones += int(fc["stone_count"])
        rarity, pity, trig = roll_rarity(
            tier,
            rng,
            mf_pct=mf_pct,
            cam_pity=pity,
            count_pity=True,
            min_rarity=str(fc.get("min_rarity", "lam")),
            player_level=max(lv, int(player_level)),
            boss_floor=boss_floor,
        )
        any_pity = any_pity or trig
        items.append(
            generate_dropped_item(
                lv,
                rarity,
                rng,
                school_id=school_id,
                set_source_id=set_id,
                unique_source_key=unique_source,
                now_ts=now_ts,
            )
        )

    shard_chance = float(bcfg.get("shard_drop_chance", 0.0))
    shards = 1 if (shard_chance > 0.0 and rng.random() < shard_chance) else 0

    return LootOutcome(
        raw_sc=round(sc_hunt_base(lv) * sc_units),
        raw_tuvi=round(tuvi_hunt_base(lv) * tuvi_units),
        huyen_thiet=stones,
        manh_thien_dao=shards,
        items=items,
        cam_pity_after=pity,
        pity_triggered=any_pity,
    )


def open_raid_chest(
    chest_id: str,
    raid_level: int,
    rng: random.Random,
    *,
    player_level: int = 10,
    school_id: str | None = None,
    mf_pct: float = 0.0,
    cam_pity: int = 0,
    reward_mult: float = 1.0,
    now_ts: int = 0,
) -> LootOutcome:
    """Mở 1 Bảo Rương Hung Thú (Đồng / Ngân / Kim / Thiên Đạo)."""
    gd = get_game_data()
    ccfg = gd.drop_tables["chests"][chest_id]
    ilv = max(1, min(50, int(player_level)))

    raw_sc = round(
        sc_hunt_base(raid_level) * float(ccfg["sc_hunt_mult"]) * float(reward_mult)
    )
    stones = round(int(ccfg["huyen_thiet"]) * float(reward_mult))
    shards = int(ccfg.get("manh_thien_dao", 0))

    items: list[dict[str, Any]] = []
    pity = int(cam_pity)
    any_pity = False

    # Thiên Đạo Bảo Rương tặng 1 Cam chắc chắn (có cơ hội ra Tụ Bảo Giới Chỉ)
    for _ in range(int(ccfg.get("guaranteed_cam", 0))):
        pity = 0
        items.append(
            generate_dropped_item(
                ilv,
                "cam",
                rng,
                school_id=school_id,
                unique_source_key="raid_chest",
                now_ts=now_ts,
            )
        )

    for roll_spec in ccfg.get("rolls") or []:
        tname = str(roll_spec["table"])
        cnt = int(roll_spec.get("count", 1))
        for _ in range(cnt):
            rarity, pity, trig = roll_rarity(
                tname,
                rng,
                mf_pct=mf_pct,
                cam_pity=pity,
                count_pity=True,
                player_level=player_level,
            )
            any_pity = any_pity or trig
            items.append(
                generate_dropped_item(
                    ilv,
                    rarity,
                    rng,
                    school_id=school_id,
                    unique_source_key="raid_chest",
                    now_ts=now_ts,
                )
            )

    return LootOutcome(
        raw_sc=raw_sc,
        raw_tuvi=0,
        huyen_thiet=stones,
        manh_thien_dao=shards,
        items=items,
        cam_pity_after=pity,
        pity_triggered=any_pity,
    )
