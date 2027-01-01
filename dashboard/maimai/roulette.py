"""
maimai DX Roulette & Dan (段位認定) Course Simulator
===================================================
Provides:
  1. Filtered Random Roulette (1-12 tracks, played/unplayed/rank/FC status,
     difficulty, level, BPM, tags, server, B15/B35, lock-slot re-roll,
     optional V2 skillset-weighted draw)
  2. Official-style & Custom Dan Simulator (1st Dan -> 10th Dan, Shin Kaiden,
     Ura Kaiden, Skillset-Themed Dan, Custom Dan) with authentic 4-track
     progression and LIFE gauge rules (start life, GREAT/GOOD/MISS damage,
     clear recovery, plus AI expected run simulation from player's Skill Curve)
"""

from __future__ import annotations

import random
from typing import Any

import numpy as np

from dashboard.maimai.recommender import (
    SERVER_B15_VERSIONS,
    MaimaiRecommenderV2,
    ach_to_rank_label,
    calculate_dx_rating,
)

# Permanently excluded songs from ALL random pools (Roulette & Dan Simulator)
RANDOM_POOL_BLACKLIST_SONG_IDS: set[str] = {
    "dsng_e8a948zvt4",  # 星界ちゃんと可不ちゃんのおつかい合騒曲 (Sekai-chan and Kafu-chan's Otsukai Gassoukyoku)
}
RANDOM_POOL_BLACKLIST_TITLES: set[str] = {
    "星界ちゃんと可不ちゃんのおつかい合騒曲",
}


def _chart_pool_versions(
    server: str, versions: dict[str, list[str]]
) -> tuple[str, set[str]]:
    """Keep explicit server filters, including 'all', when using the international B15 fallback."""
    if server not in versions and server == "auto":
        server = "intl"
    return server, set(versions.get(server, versions["intl"]))


def _is_blacklisted_for_random(c: dict[str, Any]) -> bool:
    return (
        c.get("songId") in RANDOM_POOL_BLACKLIST_SONG_IDS
        or c.get("title") in RANDOM_POOL_BLACKLIST_TITLES
    )


# Authentic maimai DX Dan Presets (Track 1 -> Track 4 level targets + LIFE gauge rules)
DAN_PRESETS: list[dict[str, Any]] = [
    {
        "id": "dan_1",
        "name": "初段 (1st Dan)",
        "tier": "standard",
        "color": "#38bdf8",
        "subtitle": "Khởi đầu hành trình — Advanced / Expert cơ bản",
        "difficulties": ["advanced", "expert"],
        "trackLevels": [(8.0, 9.0), (8.5, 9.5), (9.0, 10.0), (9.5, 10.5)],
        "life": 50,
        "recovery": 10,
        "damage": {"great": 0, "good": 2, "miss": 5},
    },
    {
        "id": "dan_2",
        "name": "二段 (2nd Dan)",
        "tier": "standard",
        "color": "#38bdf8",
        "subtitle": "Luyện nhịp & đọc nốt Expert Lv 9–11",
        "difficulties": ["expert"],
        "trackLevels": [(9.5, 10.5), (10.0, 10.8), (10.5, 11.2), (10.8, 11.6)],
        "life": 50,
        "recovery": 10,
        "damage": {"great": 0, "good": 2, "miss": 5},
    },
    {
        "id": "dan_3",
        "name": "三段 (3rd Dan)",
        "tier": "standard",
        "color": "#22c55e",
        "subtitle": "Expert trung cấp & chạm ngõ Master 11+",
        "difficulties": ["expert", "master"],
        "trackLevels": [(10.5, 11.3), (11.0, 11.7), (11.3, 12.0), (11.6, 12.3)],
        "life": 50,
        "recovery": 10,
        "damage": {"great": 0, "good": 2, "miss": 5},
    },
    {
        "id": "dan_4",
        "name": "四段 (4th Dan)",
        "tier": "standard",
        "color": "#22c55e",
        "subtitle": "Củng cố nền tảng Lv 11+ – 12+",
        "difficulties": ["expert", "master"],
        "trackLevels": [(11.5, 12.1), (11.8, 12.4), (12.0, 12.6), (12.3, 12.8)],
        "life": 50,
        "recovery": 10,
        "damage": {"great": 0, "good": 2, "miss": 5},
    },
    {
        "id": "dan_5",
        "name": "五段 (5th Dan)",
        "tier": "standard",
        "color": "#eab308",
        "subtitle": "Thử thách Lv 12 – 13.0 chuẩn 13k+",
        "difficulties": ["expert", "master"],
        "trackLevels": [(12.0, 12.5), (12.3, 12.8), (12.5, 13.0), (12.7, 13.2)],
        "life": 50,
        "recovery": 10,
        "damage": {"great": 0, "good": 2, "miss": 5},
    },
    {
        "id": "dan_6",
        "name": "六段 (6th Dan)",
        "tier": "standard",
        "color": "#eab308",
        "subtitle": "Bắt đầu tính sát thương GREAT (-1 LIFE)",
        "difficulties": ["expert", "master", "remaster"],
        "trackLevels": [(12.4, 12.9), (12.6, 13.1), (12.9, 13.3), (13.1, 13.5)],
        "life": 50,
        "recovery": 10,
        "damage": {"great": 1, "good": 2, "miss": 5},
    },
    {
        "id": "dan_7",
        "name": "七段 (7th Dan)",
        "tier": "standard",
        "color": "#f97316",
        "subtitle": "Master 13 – 13+ nền tảng (chuẩn 14k)",
        "difficulties": ["expert", "master", "remaster"],
        "trackLevels": [(12.8, 13.2), (13.0, 13.4), (13.2, 13.6), (13.4, 13.8)],
        "life": 50,
        "recovery": 10,
        "damage": {"great": 1, "good": 2, "miss": 5},
    },
    {
        "id": "dan_8",
        "name": "八段 (8th Dan)",
        "tier": "standard",
        "color": "#f97316",
        "subtitle": "Master 13+ tốc độ & kỹ thuật (14.5k+)",
        "difficulties": ["master", "remaster", "expert"],
        "trackLevels": [(13.1, 13.5), (13.4, 13.7), (13.6, 13.9), (13.8, 14.1)],
        "life": 50,
        "recovery": 10,
        "damage": {"great": 1, "good": 2, "miss": 5},
    },
    {
        "id": "dan_9",
        "name": "九段 (9th Dan)",
        "tier": "standard",
        "color": "#ef4444",
        "subtitle": "Bước vào lãnh địa Lv 14 (chuẩn Rainbow 15k)",
        "difficulties": ["master", "remaster"],
        "trackLevels": [(13.5, 13.9), (13.7, 14.1), (13.9, 14.3), (14.1, 14.5)],
        "life": 50,
        "recovery": 10,
        "damage": {"great": 1, "good": 2, "miss": 5},
    },
    {
        "id": "dan_10",
        "name": "十段 (10th Dan)",
        "tier": "standard",
        "color": "#ef4444",
        "subtitle": "Đỉnh cao Đoạn vị thường — Lv 14 đến 14+",
        "difficulties": ["master", "remaster"],
        "trackLevels": [(13.8, 14.2), (14.0, 14.4), (14.2, 14.6), (14.4, 14.7)],
        "life": 50,
        "recovery": 10,
        "damage": {"great": 1, "good": 2, "miss": 5},
    },
    {
        "id": "shin_kaiden",
        "name": "真皆伝 (Shin Kaiden)",
        "tier": "shin",
        "color": "#c084fc",
        "subtitle": "Thử thách bậc thầy — 4 bài 14+ liên tiếp, LIFE 50",
        "difficulties": ["master", "remaster"],
        "trackLevels": [(14.2, 14.5), (14.4, 14.7), (14.6, 14.8), (14.7, 14.9)],
        "life": 50,
        "recovery": 10,
        "damage": {"great": 1, "good": 2, "miss": 3},
    },
    {
        "id": "ura_kaiden",
        "name": "裏皆伝 (Ura Kaiden)",
        "tier": "ura",
        "color": "#f472b6",
        "subtitle": "Boss Rush tối thượng — Lv 14.6 – 15.0, LIFE 100",
        "difficulties": ["master", "remaster"],
        "trackLevels": [(14.5, 14.7), (14.6, 14.8), (14.7, 14.9), (14.8, 15.0)],
        "life": 100,
        "recovery": 10,
        "damage": {"great": 1, "good": 2, "miss": 3},
    },
]

DAN_PRESETS_BY_ID = {d["id"]: d for d in DAN_PRESETS}

DAN_THEMES: dict[str, dict[str, Any]] = {
    "any": {"label": "Ngẫu nhiên tổng hợp", "tags": []},
    "tap_stamina": {
        "label": "Tap & Stamina (Thể lực)",
        "tags": ["Tap-heavy", "Stamina", "Scatter", "Dense"],
    },
    "slide_umiyuri": {
        "label": "Slide & Umiyuri (Kỹ thuật)",
        "tags": ["Umiyuri", "Slide-heavy", "Chain Slide", "Deciphering"],
    },
    "trill_burst": {
        "label": "Trill & Burst (Tốc độ)",
        "tags": ["Trill", "Burst", "Swipe", "Spinning", "Jacks"],
    },
    "break_precision": {
        "label": "Break & Foundation (Độ chuẩn)",
        "tags": ["Break Section", "Foundation", "Steady Beat"],
    },
    "b15_new": {"label": "B15 New Version Dan", "tags": []},
    "ai_skillset": {"label": "AI Skillset Dan (Theo B50 của bạn)", "tags": []},
}


def build_played_lookup(
    rec: MaimaiRecommenderV2,
    raw_played: Any = None,
    raw_b50: Any = None,
) -> dict[str, dict[str, Any]]:
    """
    Build a unified sheetId -> {achievementRate, rank, rating, fc, fs, inB50} lookup
    from full SEGA history (`raw_played`) and/or uploaded B50 (`raw_b50`).
    """
    played_map: dict[str, dict[str, Any]] = {}
    b50_ids: set[str] = set()

    if raw_b50:
        parsed_b50, _ = rec.parse_b50_payload(raw_b50)
        for p in parsed_b50:
            sid = p["sheetId"]
            b50_ids.add(sid)
            played_map[sid] = {
                "achievementRate": p["achievementRate"],
                "rank": p["rank"],
                "rating": p["rating"],
                "fc": None,
                "fs": None,
                "inB50": True,
            }

    if raw_played:
        # Preserve fc/fs if provided in SEGA records
        meta_by_key: dict[str, tuple[str | None, str | None]] = {}
        if isinstance(raw_played, list):
            for item in raw_played:
                if isinstance(item, dict):
                    fc = item.get("fc")
                    fs = item.get("fs")
                    if fc or fs:
                        t = str(item.get("title", ""))
                        tp = str(item.get("type", "dx")).lower()
                        df = str(item.get("difficulty", "master")).lower()
                        meta_by_key[f"{t}|{tp}|{df}"] = (fc, fs)
                        if item.get("sheetId"):
                            meta_by_key[str(item["sheetId"])] = (fc, fs)

        parsed_all, _ = rec.parse_b50_payload(raw_played)
        for p in parsed_all:
            sid = p["sheetId"]
            key = f"{p['title']}|{p['type']}|{p['difficulty']}"
            fc, fs = meta_by_key.get(sid) or meta_by_key.get(key) or (None, None)
            prev = played_map.get(sid)
            if prev is None or p["achievementRate"] >= prev["achievementRate"]:
                played_map[sid] = {
                    "achievementRate": p["achievementRate"],
                    "rank": p["rank"],
                    "rating": p["rating"],
                    "fc": fc or (prev["fc"] if prev else None),
                    "fs": fs or (prev["fs"] if prev else None),
                    "inB50": sid in b50_ids,
                }

    return played_map


def _get_player_skill_context(rec: MaimaiRecommenderV2, raw_b50: Any):
    """Return (predict_ach_fn, u_skill_vec) if player B50 is provided, else (None, None)."""
    if not raw_b50:
        return None, None
    parsed, _ = rec.parse_b50_payload(raw_b50)
    if not parsed:
        return None, None
    predict_ach, _ = rec._fit_skill_curve(parsed)
    idxs = np.array([p["idx"] for p in parsed], dtype=np.int32)
    u_skill = rec.F_skill[idxs].mean(axis=0)
    u_skill /= max(float(np.linalg.norm(u_skill)), 1e-8)
    return predict_ach, u_skill


def _matches_play_status(
    sheet_id: str, play_status: str, played_map: dict[str, dict[str, Any]]
) -> bool:
    info = played_map.get(sheet_id)
    if play_status == "all":
        return True
    if play_status == "unplayed":
        return info is None
    if play_status == "played":
        return info is not None
    if play_status == "played_below_sss":
        return info is not None and info["achievementRate"] < 100.0
    if play_status == "played_below_sssp":
        return info is not None and info["achievementRate"] < 100.5
    if play_status == "played_not_fc":
        return info is not None and info.get("fc") not in ("FC", "FC+", "AP", "AP+")
    if play_status == "in_b50":
        return info is not None and bool(info.get("inB50"))
    return True


def _format_track(
    c: dict[str, Any],
    played_map: dict[str, dict[str, Any]],
    b15_ver_set: set[str],
    predict_ach_fn: Any = None,
    locked: bool = False,
    slot: int = 1,
) -> dict[str, Any]:
    sid = c["sheetId"]
    pinfo = played_map.get(sid)
    pred_ach = None
    pred_rating = None
    if predict_ach_fn is not None:
        base = predict_ach_fn(c["internalLevelValue"])
        pred_ach = round(
            float(np.clip(base + 0.40 * c["scoreability"], 80.0, 100.85)), 2
        )
        pred_rating = calculate_dx_rating(pred_ach, c["internalLevelValue"])

    return {
        "slot": slot,
        "locked": locked,
        "sheetId": sid,
        "songId": c["songId"],
        "title": c["title"],
        "artist": c["artist"],
        "category": c["category"],
        "type": c["type"],
        "difficulty": c["difficulty"],
        "level": c["level"],
        "internalLevelValue": c["internalLevelValue"],
        "bpm": c["bpm"],
        "version": c["version"],
        "noteDesigner": c["noteDesigner"],
        "noteCounts": c["noteCounts"],
        "coverUrl": c["coverUrl"],
        "tags": c["tags"],
        "pool": "b15" if c["version"] in b15_ver_set else "b35",
        "isNewChart": not c["inParquet"],
        "scoreability": c["scoreability"],
        "playInfo": pinfo,
        "predictedAch": pred_ach,
        "predictedRank": ach_to_rank_label(pred_ach) if pred_ach is not None else None,
        "predictedRating": pred_rating,
    }


def spin_roulette(
    rec: MaimaiRecommenderV2,
    count: int = 4,
    server: str = "intl",
    pool: str = "all",
    difficulties: list[str] | None = None,
    chart_types: list[str] | None = None,
    level_min: float = 11.0,
    level_max: float = 14.5,
    bpm_min: float | None = None,
    bpm_max: float | None = None,
    version: str | None = None,
    category: str | None = None,
    include_tags: list[str] | None = None,
    exclude_tags: list[str] | None = None,
    play_status: str = "all",
    no_duplicate_song: bool = True,
    weighted_by_skillset: bool = False,
    locked_sheet_ids: list[str] | None = None,
    raw_b50: Any = None,
    raw_played: Any = None,
) -> dict[str, Any]:
    count = max(1, min(int(count), 12))
    played_map = build_played_lookup(rec, raw_played=raw_played, raw_b50=raw_b50)
    predict_ach_fn, u_skill = _get_player_skill_context(rec, raw_b50)

    eff_server, b15_ver_set = _chart_pool_versions(server, SERVER_B15_VERSIONS)

    diff_set = {d.lower() for d in difficulties} if difficulties else None
    type_set = {t.lower() for t in chart_types} if chart_types else None
    inc_tags = set(include_tags) if include_tags else None
    exc_tags = set(exclude_tags) if exclude_tags else None

    # Keep locked charts first
    locked_tracks: list[dict[str, Any]] = []
    locked_song_ids: set[str] = set()
    locked_sheet_set: set[str] = set()
    for sid in locked_sheet_ids or []:
        cidx = rec.dsht_to_idx.get(sid)
        if cidx is not None and sid not in locked_sheet_set:
            c = rec.charts[cidx]
            locked_sheet_set.add(sid)
            locked_song_ids.add(c["songId"])
            locked_tracks.append(
                _format_track(
                    c,
                    played_map,
                    b15_ver_set,
                    predict_ach_fn,
                    locked=True,
                    slot=len(locked_tracks) + 1,
                )
            )

    # Filter candidate pool
    candidates: list[dict[str, Any]] = []
    for c in rec.charts:
        if _is_blacklisted_for_random(c):
            continue
        if c["sheetId"] in locked_sheet_set:
            continue
        if no_duplicate_song and c["songId"] in locked_song_ids:
            continue
        if eff_server != "all" and c["serverIds"] and eff_server not in c["serverIds"]:
            continue
        lv = c["internalLevelValue"]
        if lv < level_min - 1e-6 or lv > level_max + 1e-6:
            continue
        if diff_set and c["difficulty"] not in diff_set:
            continue
        if type_set and c["type"] not in type_set:
            continue
        if bpm_min is not None and c["bpm"] < bpm_min:
            continue
        if bpm_max is not None and c["bpm"] > bpm_max:
            continue
        if version and c["version"] != version:
            continue
        if category and c["category"] != category:
            continue

        cpool = "b15" if c["version"] in b15_ver_set else "b35"
        if pool == "b15" and cpool != "b15":
            continue
        if pool == "b35" and cpool != "b35":
            continue
        if pool == "coldstart" and c["inParquet"]:
            continue

        c_tags = set(c["tags"])
        if inc_tags and not inc_tags.issubset(c_tags):
            continue
        if exc_tags and exc_tags.intersection(c_tags):
            continue

        if not _matches_play_status(c["sheetId"], play_status, played_map):
            continue

        candidates.append(c)

    need = max(0, count - len(locked_tracks))
    picked: list[dict[str, Any]] = []
    used_songs = set(locked_song_ids)

    if need > 0 and candidates:
        # Compute weights (uniform or skillset-boosted)
        if weighted_by_skillset and u_skill is not None:
            c_idxs = np.array([c["idx"] for c in candidates], dtype=np.int32)
            sims = np.clip((rec.F_skill[c_idxs] @ u_skill).astype(np.float64), 0.0, 1.0)
            weights = np.exp(3.0 * sims)
        else:
            weights = np.ones(len(candidates), dtype=np.float64)

        remaining = list(range(len(candidates)))
        rem_w = list(weights)

        while len(picked) < need and remaining:
            tot_w = sum(rem_w)
            if tot_w <= 0:
                choice_pos = random.randrange(len(remaining))
            else:
                r = random.random() * tot_w
                acc = 0.0
                choice_pos = len(remaining) - 1
                for idx_pos, w in enumerate(rem_w):
                    acc += w
                    if acc >= r:
                        choice_pos = idx_pos
                        break

            cand_idx = remaining.pop(choice_pos)
            rem_w.pop(choice_pos)
            c = candidates[cand_idx]
            if no_duplicate_song and c["songId"] in used_songs:
                continue
            used_songs.add(c["songId"])
            picked.append(c)

    final_tracks = list(locked_tracks)
    for c in picked:
        final_tracks.append(
            _format_track(
                c,
                played_map,
                b15_ver_set,
                predict_ach_fn,
                locked=False,
                slot=len(final_tracks) + 1,
            )
        )

    return {
        "poolSize": len(candidates) + len(locked_tracks),
        "playedHistorySize": len(played_map),
        "tracks": final_tracks,
        "requestedCount": count,
    }


def _estimate_dan_run_for_track(
    c: dict[str, Any],
    pred_ach: float | None,
    damage: dict[str, int],
) -> dict[str, Any]:
    """
    Estimate typical GREAT / GOOD / MISS counts from predicted achievement %
    so the user can preview an AI-simulated Dan run before playing at the arcade!
    """
    total_notes = max(int(c["noteCounts"].get("total") or 500), 150)
    ach = pred_ach if pred_ach is not None else 98.5
    # Rough maimai error loss model:
    # 100.5%+ -> very few greats (~1.5% of notes), ~0 goods/misses
    # 99.0%   -> ~4.5% greats, ~0.8% goods, ~0.4% misses
    # 97.0%   -> ~8% greats, ~2% goods, ~1.2% misses
    deficit = max(0.0, 100.7 - ach)
    est_miss = round(total_notes * min(0.08, 0.0022 * (deficit**1.35)))
    est_good = round(total_notes * min(0.10, 0.0040 * (deficit**1.25)))
    est_great = round(total_notes * min(0.22, 0.008 + 0.015 * deficit))
    life_loss = (
        est_great * damage["great"]
        + est_good * damage["good"]
        + est_miss * damage["miss"]
    )
    return {
        "estimatedAch": round(ach, 2),
        "great": est_great,
        "good": est_good,
        "miss": est_miss,
        "lifeLoss": int(life_loss),
    }


def generate_dan_course(
    rec: MaimaiRecommenderV2,
    preset_id: str = "dan_7",
    server: str = "intl",
    theme: str = "any",
    play_status: str = "all",
    custom_lv_start: float = 12.5,
    custom_lv_end: float = 13.5,
    custom_life: int = 50,
    custom_recovery: int = 10,
    custom_damage_mode: str = "standard",  # relaxed | standard | strict
    custom_difficulties: list[str] | None = None,
    raw_b50: Any = None,
    raw_played: Any = None,
) -> dict[str, Any]:
    played_map = build_played_lookup(rec, raw_played=raw_played, raw_b50=raw_b50)
    predict_ach_fn, u_skill = _get_player_skill_context(rec, raw_b50)

    eff_server, b15_ver_set = _chart_pool_versions(server, SERVER_B15_VERSIONS)

    if preset_id == "custom":
        lo = min(custom_lv_start, custom_lv_end)
        hi = max(custom_lv_start, custom_lv_end)
        span = hi - lo
        track_levels = [
            (
                round(lo + span * (i / 4.0), 1),
                round(lo + span * ((i + 1) / 4.0) + 0.15, 1),
            )
            for i in range(4)
        ]
        dmg_map = {
            "relaxed": {"great": 0, "good": 2, "miss": 5},
            "standard": {"great": 1, "good": 2, "miss": 5},
            "strict": {"great": 1, "good": 3, "miss": 5},
        }
        preset: dict[str, Any] = {
            "id": "custom",
            "name": f"Custom Dan (Lv {lo:.1f} → {hi:.1f})",
            "tier": "custom",
            "color": "#38bdf8",
            "subtitle": f"Chủ đề: {DAN_THEMES.get(theme, DAN_THEMES['any'])['label']}",
            "difficulties": custom_difficulties or ["expert", "master", "remaster"],
            "trackLevels": track_levels,
            "life": max(10, min(999, int(custom_life))),
            "recovery": max(0, min(200, int(custom_recovery))),
            "damage": dmg_map.get(custom_damage_mode, dmg_map["standard"]),
        }
    else:
        preset = DAN_PRESETS_BY_ID.get(preset_id, DAN_PRESETS_BY_ID["dan_7"])

    diff_set = set(preset["difficulties"])
    theme_info = DAN_THEMES.get(theme, DAN_THEMES["any"])
    theme_tags = set(theme_info["tags"])

    used_songs: set[str] = set()
    tracks: list[dict[str, Any]] = []

    for slot_i, (lv_lo, lv_hi) in enumerate(preset["trackLevels"], start=1):
        # Gather eligible charts for this slot (relax window if too few)
        chosen = None
        for widen in (0.0, 0.2, 0.5, 1.0):
            cands = []
            for c in rec.charts:
                if _is_blacklisted_for_random(c):
                    continue
                if c["songId"] in used_songs:
                    continue
                if (
                    eff_server != "all"
                    and c["serverIds"]
                    and eff_server not in c["serverIds"]
                ):
                    continue
                if c["difficulty"] not in diff_set:
                    continue
                lv = c["internalLevelValue"]
                if lv < lv_lo - widen - 1e-6 or lv > lv_hi + widen + 1e-6:
                    continue
                if theme == "b15_new" and c["version"] not in b15_ver_set:
                    continue
                if not _matches_play_status(c["sheetId"], play_status, played_map):
                    continue
                cands.append(c)

            # Soft-prefer theme tags if theme has tags (fall back to all cands if none match)
            if theme_tags:
                tagged_cands = [
                    c for c in cands if theme_tags.intersection(set(c["tags"]))
                ]
                if len(tagged_cands) >= 2:
                    cands = tagged_cands

            if cands:
                if theme == "ai_skillset" and u_skill is not None:
                    c_idxs = np.array([c["idx"] for c in cands], dtype=np.int32)
                    sims = np.clip(
                        (rec.F_skill[c_idxs] @ u_skill).astype(np.float64), 0.0, 1.0
                    )
                    w = np.exp(3.5 * sims)
                    w /= w.sum()
                    chosen = cands[int(np.random.choice(len(cands), p=w))]
                else:
                    chosen = random.choice(cands)
                break

        if chosen is not None:
            used_songs.add(chosen["songId"])
            t_obj = _format_track(
                chosen,
                played_map,
                b15_ver_set,
                predict_ach_fn,
                locked=False,
                slot=slot_i,
            )
            t_obj["isBoss"] = slot_i == 4
            t_obj["targetLevelBand"] = [lv_lo, lv_hi]
            t_obj["aiSim"] = _estimate_dan_run_for_track(
                chosen, t_obj["predictedAch"], preset["damage"]
            )
            tracks.append(t_obj)

    # Compute AI simulated full course clear status
    max_life = preset["life"]
    cur_life = max_life
    recovery = preset["recovery"]
    sim_passed = True
    for idx_t, t in enumerate(tracks):
        cur_life = max(0, cur_life - t["aiSim"]["lifeLoss"])
        t["aiSim"]["lifeAfter"] = cur_life
        if cur_life <= 0:
            sim_passed = False
        elif idx_t < len(tracks) - 1:
            cur_life = min(max_life, cur_life + recovery)
        t["aiSim"]["lifeAfterRecovery"] = cur_life

    return {
        "course": {
            "id": preset["id"],
            "name": preset["name"],
            "tier": preset["tier"],
            "color": preset["color"],
            "subtitle": preset["subtitle"],
            "theme": theme,
            "themeLabel": theme_info["label"],
            "life": max_life,
            "recovery": recovery,
            "damage": preset["damage"],
        },
        "tracks": tracks,
        "aiSummary": {
            "hasPlayerB50": predict_ach_fn is not None,
            "passed": sim_passed,
            "remainingLife": cur_life,
            "avgPredictedAch": round(
                sum(t["aiSim"]["estimatedAch"] for t in tracks) / max(len(tracks), 1), 2
            ),
        },
    }
