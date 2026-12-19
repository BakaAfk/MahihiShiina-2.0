"""Bộ nạp và kiểm tra dữ liệu cấu hình tĩnh từ `game_data/pve/*.json`."""

from __future__ import annotations

from dataclasses import dataclass
import functools
import json
from pathlib import Path
from typing import Any

from pve.constants import RARITY_IDS, SCHOOL_IDS, SLOT_IDS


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


def _read_json(base_dir: Path, filename: str) -> dict[str, Any]:
    file_path = base_dir / filename
    if not file_path.is_file():
        raise FileNotFoundError(f"Thiếu file dữ liệu PvE bắt buộc: {file_path}")
    with file_path.open("r", encoding="utf-8") as fp:
        loaded = json.load(fp)
    if not isinstance(loaded, dict):
        raise ValueError(f"File dữ liệu PvE phải là JSON object: {file_path}")
    return loaded


def _validate_game_data(gd: GameData) -> None:
    """Kiểm tra tính toàn vẹn của toàn bộ file JSON trước khi đưa vào RAM."""
    if set(gd.schools.keys()) != set(SCHOOL_IDS):
        raise ValueError(f"schools.json không khớp danh sách 6 Lưu Phái: {list(gd.schools.keys())}")
    if len(gd.weapons) != 16:
        raise ValueError(f"weapons.json phải có đúng 16 Chủ Khí, hiện có {len(gd.weapons)}")
    if len(gd.offhands) != 8:
        raise ValueError(f"weapons.json phải có đúng 8 Phụ Khí, hiện có {len(gd.offhands)}")
    if set(gd.slots.keys()) != set(SLOT_IDS):
        raise ValueError(f"items_base.json không khớp 7 vị trí trang bị: {list(gd.slots.keys())}")
    if set(gd.rarities.keys()) != set(RARITY_IDS):
        raise ValueError(f"items_base.json không khớp 6 phẩm màu: {list(gd.rarities.keys())}")
    if len(gd.affixes) != 14:
        raise ValueError(f"affixes.json phải có đúng 14 dòng chỉ số, hiện có {len(gd.affixes)}")
    if len(gd.sets) != 5:
        raise ValueError(f"sets.json phải có đúng 5 bộ trang phục, hiện có {len(gd.sets)}")
    if len(gd.bosses_by_floor) != 10:
        raise ValueError(f"bosses.json phải có đúng 10 boss tầng, hiện có {len(gd.bosses_by_floor)}")
    if len(gd.raid_bosses) != 3:
        raise ValueError(f"raids.json phải có đúng 3 Hung Thú, hiện có {len(gd.raid_bosses)}")

    mythic_pool = gd.uniques_cfg.get("mythic_pool") or []
    if len(mythic_pool) != 8:
        raise ValueError(f"uniques.json mythic_pool phải có đúng 8 Pháp Bảo Đỏ, hiện có {len(mythic_pool)}")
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
            raise ValueError(f"Unique weapon '{uid}' có base_type không tồn tại: {btype}")
        if slot == "offhand" and btype not in gd.offhands:
            raise ValueError(f"Unique offhand '{uid}' có base_type không tồn tại: {btype}")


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
    )
    _validate_game_data(gd)
    return gd
