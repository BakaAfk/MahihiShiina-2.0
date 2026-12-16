"""Shared UTF-8 JSON and text counter file helpers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, TypeVar

T = TypeVar("T")


def load_json_file(path: Path | str, default: T) -> T:
    """Load a UTF-8 JSON file and return `default` on missing/corrupt/mismatched root type."""
    file_path = Path(path)
    if not file_path.exists():
        return default

    try:
        with file_path.open("r", encoding="utf-8") as file:
            data = json.load(file)
    except (OSError, json.JSONDecodeError):
        return default

    return data if isinstance(data, type(default)) else default


def save_json_file(path: Path | str, data: Any, *, indent: int = 4) -> None:
    """Persist `data` as formatted UTF-8 JSON, creating parent directories as needed."""
    file_path = Path(path)
    file_path.parent.mkdir(parents=True, exist_ok=True)
    with file_path.open("w", encoding="utf-8") as file:
        json.dump(data, file, indent=indent, ensure_ascii=False)


def load_truong_counts(path: Path | str) -> dict[str, int]:
    """Read `<user_id> <count>` rows from the Truong counter text file."""
    file_path = Path(path)
    if not file_path.exists():
        return {}

    counts: dict[str, int] = {}
    try:
        with file_path.open("r", encoding="utf-8") as file:
            for line in file:
                parts = line.split()
                if len(parts) != 2:
                    continue
                user_id, raw_count = parts
                try:
                    counts[user_id] = int(raw_count)
                except ValueError:
                    continue
    except OSError:
        return {}
    return counts


def save_truong_counts(path: Path | str, counts: dict[str, int]) -> None:
    """Write `<user_id> <count>` rows back to the Truong counter text file."""
    file_path = Path(path)
    file_path.parent.mkdir(parents=True, exist_ok=True)
    with file_path.open("w", encoding="utf-8") as file:
        for user_id, count_value in counts.items():
            file.write(f"{user_id} {count_value}\n")
