"""Bộ nạp và kiểm tra dữ liệu cấu hình tĩnh từ `game_data/pve/*.json`."""

from __future__ import annotations

import functools
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pve.constants import (
    ABYSS_AFFIX_IDS,
    ENGRAVING_IDS,
    RARITY_IDS,
    SCHOOL_IDS,
    SLOT_IDS,
)

DATA_DIR = Path(__file__).resolve().parent.parent / "game_data" / "pve"


@dataclass(frozen=True)
class GameData:
    schools: dict[str, dict[str, Any]]
    weapons_cfg: dict[str, Any]
    weapons: dict[str, dict[str, Any]]
    offhands: dict[str, dict[str, Any]]
    items_base: dict[str, Any]
    slots: dict[str, dict[str, Any]]
    rarities: dict[str, dict[str, Any]]
    affixes: dict[str, dict[str, Any]]
    sets_cfg: dict[str, Any]
    sets: dict[str, dict[str, Any]]
    uniques_cfg: dict[str, Any]
    uniques: dict[str, dict[str, Any]]
    zones_cfg: dict[str, Any]
    zones: dict[int, dict[str, Any]]
    monsters_cfg: dict[str, Any]
    bosses_cfg: dict[str, Any]
    bosses_by_floor: dict[int, dict[str, Any]]
    raids_cfg: dict[str, Any]
    raid_bosses: dict[str, dict[str, Any]]
    economy: dict[str, Any]
    enhance: dict[str, Any]
    drop_tables: dict[str, Any]
    quests: dict[str, Any]
    endgame_forge: dict[str, Any] = field(default_factory=dict)
    abyss: dict[str, Any] = field(default_factory=dict)
    coop: dict[str, Any] = field(default_factory=dict)


def _read_json(base_dir: Path, filename: str) -> dict[str, Any]:
    file_path = base_dir / filename
    if not file_path.is_file():
        raise FileNotFoundError(f"Thiếu file dữ liệu PvE bắt buộc: {file_path}")
    with file_path.open("r", encoding="utf-8") as fp:
        loaded = json.load(fp)
    if not isinstance(loaded, dict):
        raise ValueError(f"File dữ liệu PvE phải là JSON object: {file_path}")
    return loaded


def _read_optional_json(base_dir: Path, filename: str) -> dict[str, Any]:
    """Đọc file JSON endgame tùy chọn; rơi về DATA_DIR hoặc `{}` nếu thư mục kiểm thử thiếu file."""
    file_path = base_dir / filename
    if file_path.is_file():
        return _read_json(base_dir, filename)
    if base_dir != DATA_DIR and (DATA_DIR / filename).is_file():
        return _read_json(DATA_DIR, filename)
    return {}


def _extract_engraving_id_set(endgame_forge: dict[str, Any]) -> set[str] | None:
    """Trích tập mã Linh Văn từ `endgame_forge.json` (hỗ trợ cả dạng bọc pool/items lẫn map trực tiếp)."""
    eng = endgame_forge.get("engravings")
    if not isinstance(eng, dict):
        return None
    for subkey in ("pool", "items", "definitions", "list", "engravings"):
        sub = eng.get(subkey)
        if isinstance(sub, dict):
            return set(sub.keys())
        if isinstance(sub, list):
            return {str(x["id"]) for x in sub if isinstance(x, dict) and "id" in x}
    lv_keys = {k for k in eng if isinstance(k, str) and k.startswith("lv_")}
    if lv_keys:
        return lv_keys
    return None


def _validate_game_data(gd: GameData) -> None:
    """Kiểm tra tính toàn vẹn của toàn bộ file JSON trước khi đưa vào RAM."""
    if set(gd.schools.keys()) != set(SCHOOL_IDS):
        raise ValueError(
            f"schools.json không khớp danh sách 6 Lưu Phái: {list(gd.schools.keys())}"
        )
    if len(gd.weapons) != 16:
        raise ValueError(
            f"weapons.json phải có đúng 16 Chủ Khí, hiện có {len(gd.weapons)}"
        )
    if len(gd.offhands) != 8:
        raise ValueError(
            f"weapons.json phải có đúng 8 Phụ Khí, hiện có {len(gd.offhands)}"
        )
    if set(gd.slots.keys()) != set(SLOT_IDS):
        raise ValueError(
            f"items_base.json không khớp 7 vị trí trang bị: {list(gd.slots.keys())}"
        )
    if set(gd.rarities.keys()) != set(RARITY_IDS):
        raise ValueError(
            f"items_base.json không khớp 6 phẩm màu: {list(gd.rarities.keys())}"
        )
    if len(gd.affixes) != 14:
        raise ValueError(
            f"affixes.json phải có đúng 14 dòng chỉ số, hiện có {len(gd.affixes)}"
        )
    recipes = gd.items_base["set_recipes"]
    if set(gd.sets) != {
        "thu_linh",
        "thach_khoi",
        "doc_giao",
        "viem_ma",
        "han_long",
        "suong_mai",
        "nhat_quang",
        "thien_ha",
    } or set(recipes) != {"suong_mai", "nhat_quang", "thien_ha"}:
        raise ValueError("Danh sách bộ trang bị không khớp công thức chế tạo.")
    for sid, recipe in recipes.items():
        if (
            recipe["linh_van_thach"] <= 0
            or not 1 <= recipe["level"] <= 50
            or gd.sets[sid]["rarity"] not in gd.rarities
        ):
            raise ValueError(f"Công thức không hợp lệ: {sid}")
    if len(gd.bosses_by_floor) != 10:
        raise ValueError(
            f"bosses.json phải có đúng 10 boss tầng, hiện có {len(gd.bosses_by_floor)}"
        )
    if len(gd.raid_bosses) != 3:
        raise ValueError(
            f"raids.json phải có đúng 3 Hung Thú, hiện có {len(gd.raid_bosses)}"
        )

    mythic_pool = gd.uniques_cfg.get("mythic_pool") or []
    if len(mythic_pool) != 8:
        raise ValueError(
            f"uniques.json mythic_pool phải có đúng 8 Pháp Bảo Đỏ, hiện có {len(mythic_pool)}"
        )
    for uid in mythic_pool:
        u = gd.uniques.get(uid)
        if not u or u.get("rarity") != "do":
            raise ValueError(f"Pháp Bảo Đỏ '{uid}' không hợp lệ trong uniques.json")

    for uid, u in gd.uniques.items():
        slot = u.get("slot")
        btype = u.get("base_type")
        if slot not in gd.slots:
            raise ValueError(f"Unique '{uid}' có slot không hợp lệ: {slot}")
        if slot == "weapon" and btype not in gd.weapons:
            raise ValueError(
                f"Unique weapon '{uid}' có base_type không tồn tại: {btype}"
            )
        if slot == "offhand" and btype not in gd.offhands:
            raise ValueError(
                f"Unique offhand '{uid}' có base_type không tồn tại: {btype}"
            )

    # Kiểm tra các cấu hình Endgame khi có mặt
    if gd.abyss:
        abyss_affixes = gd.abyss.get("affixes")
        if not isinstance(abyss_affixes, dict) or set(abyss_affixes.keys()) != set(
            ABYSS_AFFIX_IDS
        ):
            raise ValueError(
                f"abyss.json phải có đúng 8 Thiên Kiếp {list(ABYSS_AFFIX_IDS)}, hiện có: "
                f"{list(abyss_affixes.keys()) if isinstance(abyss_affixes, dict) else type(abyss_affixes)}"
            )
        if int(gd.abyss.get("start_floor", 0)) < 51:
            raise ValueError("abyss.json start_floor phải >= 51")
        milestones = gd.abyss.get("milestones")
        if not isinstance(milestones, list) or not milestones:
            raise ValueError("abyss.json phải có danh sách milestones hợp lệ")

    if gd.endgame_forge:
        eng_ids = _extract_engraving_id_set(gd.endgame_forge)
        if eng_ids is not None and eng_ids != set(ENGRAVING_IDS):
            raise ValueError(
                f"endgame_forge.json phải có đúng 12 Linh Văn {list(ENGRAVING_IDS)}, hiện có: {sorted(eng_ids)}"
            )

    if gd.coop:
        dungeons = gd.coop.get("dungeons")
        if not isinstance(dungeons, (dict, list)) or len(dungeons) != 3:
            raise ValueError("coop.json phải có đúng 3 Bí Cảnh Tổ Đội")


@functools.lru_cache(maxsize=1)
def get_game_data(data_dir: str | Path | None = None) -> GameData:
    """Đọc, kiểm tra và lưu cache toàn bộ dữ liệu tĩnh PvE trong bộ nhớ."""
    base = Path(data_dir) if data_dir is not None else DATA_DIR

    schools_raw = _read_json(base, "schools.json")
    weapons_raw = _read_json(base, "weapons.json")
    items_base_raw = _read_json(base, "items_base.json")
    affixes_raw = _read_json(base, "affixes.json")
    sets_raw = _read_json(base, "sets.json")
    uniques_raw = _read_json(base, "uniques.json")
    zones_raw = _read_json(base, "zones.json")
    monsters_raw = _read_json(base, "monsters.json")
    bosses_raw = _read_json(base, "bosses.json")
    raids_raw = _read_json(base, "raids.json")
    economy_raw = _read_json(base, "economy.json")
    enhance_raw = _read_json(base, "enhance.json")
    drop_tables_raw = _read_json(base, "drop_tables.json")
    quests_raw = _read_json(base, "quests.json")
    endgame_forge_raw = _read_optional_json(base, "endgame_forge.json")
    abyss_raw = _read_optional_json(base, "abyss.json")
    for affix in abyss_raw.get("affixes", {}).values():
        affix["short"] = affix["short"].format_map(affix)
        affix.setdefault("description", affix["short"])
    coop_raw = _read_optional_json(base, "coop.json")

    zones_by_id = {int(z["id"]): z for z in zones_raw.get("zones", [])}
    bosses_by_floor = {int(k): v for k, v in (bosses_raw.get("bosses") or {}).items()}

    gd = GameData(
        schools=schools_raw["schools"],
        weapons_cfg=weapons_raw,
        weapons=weapons_raw["weapons"],
        offhands=weapons_raw["offhands"],
        items_base=items_base_raw,
        slots=items_base_raw["slots"],
        rarities=items_base_raw["rarities"],
        affixes=affixes_raw["affixes"],
        sets_cfg=sets_raw,
        sets=sets_raw["sets"],
        uniques_cfg=uniques_raw,
        uniques=uniques_raw["uniques"],
        zones_cfg=zones_raw,
        zones=zones_by_id,
        monsters_cfg=monsters_raw,
        bosses_cfg=bosses_raw,
        bosses_by_floor=bosses_by_floor,
        raids_cfg=raids_raw,
        raid_bosses=raids_raw["bosses"],
        economy=economy_raw,
        enhance=enhance_raw,
        drop_tables=drop_tables_raw,
        quests=quests_raw,
        endgame_forge=endgame_forge_raw,
        abyss=abyss_raw,
        coop=coop_raw,
    )
    _validate_game_data(gd)
    return gd
