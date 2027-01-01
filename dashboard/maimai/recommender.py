"""
maimai B50 Recommender V2 - Production Hybrid Inference Engine
==============================================================
Combines:
  - EASE^R Collaborative Filtering (320k+ players, closed-form)
  - TruncatedSVD Collaborative Latent Space + Ridge Cold-Start Projection
  - Bidirectional Skillset-Twin Cold-Start Bridge (handles new charts in BOTH input & output)
  - Performance-Residual Skillset Profiling (21 DXRating tags + note composition + BPM + designer)
  - Empirical + Predicted Chart Scoreability Calibration
  - True Official maimai DX B35 / B15 Rating Calculation & Gain Prediction
"""

from __future__ import annotations

import json
import math
import os
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
ARTIFACTS_DIR = Path(os.getenv("MAIMAI_ARTIFACTS_DIR") or (ROOT / "data" / "maimai"))


def _fit_isotonic_decreasing(
    x: np.ndarray, y: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """Pure-NumPy Pool Adjacent Violators (PAV) for non-increasing isotonic regression.

    Numerically matches ``sklearn.isotonic.IsotonicRegression(increasing=False)``
    without pulling in scikit-learn or scipy at runtime.
    """
    order = np.argsort(x, kind="mergesort")
    x_sorted = np.asarray(x[order], dtype=np.float64)
    y_sorted = np.asarray(y[order], dtype=np.float64)

    # Collapse duplicate x values by unweighted mean with multiplicity weights
    uniq_x, inv, counts = np.unique(x_sorted, return_inverse=True, return_counts=True)
    sum_y = np.bincount(inv, weights=y_sorted)
    weights = counts.astype(np.float64)
    means = sum_y / weights

    # PAV stack for non-increasing sequence (prev_mean >= curr_mean)
    blocks: list[list[float]] = []  # [weighted_sum, total_weight, start_idx, end_idx]
    for i in range(len(uniq_x)):
        blocks.append([float(means[i] * weights[i]), float(weights[i]), i, i])
        while len(blocks) >= 2 and (blocks[-2][0] / blocks[-2][1]) < (
            blocks[-1][0] / blocks[-1][1]
        ):
            curr = blocks.pop()
            prev = blocks[-1]
            prev[0] += curr[0]
            prev[1] += curr[1]
            prev[3] = curr[3]

    y_iso = np.empty(len(uniq_x), dtype=np.float64)
    for wy, w, start, end in blocks:
        y_iso[int(start) : int(end) + 1] = wy / w

    return uniq_x, y_iso


# Official maimai DX rank tier thresholds (rating)
RATING_TIERS = [
    (15000, "Rainbow", "#ff6ec7"),
    (14500, "Platinum", "#e2e8f0"),
    (14000, "Gold", "#facc15"),
    (13000, "Silver", "#94a3b8"),
    (12000, "Bronze", "#d97706"),
    (10000, "Purple", "#a855f7"),
    (7000, "Red", "#ef4444"),
    (4000, "Yellow", "#eab308"),
    (2000, "Green", "#22c55e"),
    (1000, "Blue", "#3b82f6"),
    (0, "White", "#cbd5e1"),
]

# Server -> default current B15 versions (in dxdata as of late 2026)
SERVER_B15_VERSIONS = {
    "jp": ["MAGiCAL"],
    "intl": ["CiRCLE", "CiRCLE PLUS"],
    "usa": ["CiRCLE", "CiRCLE PLUS"],
    "cn": ["PRiSM", "PRiSM PLUS"],
}


def calculate_dx_rating(achievement_rate_pct: float, internal_level: float) -> int:
    """Official maimai DX rating formula (caps achievement at 100.5000%)."""
    if internal_level <= 0 or achievement_rate_pct <= 0:
        return 0
    a = min(float(achievement_rate_pct), 100.5)
    if a >= 100.5:
        factor = 0.224
    elif a >= 100.4999:
        factor = 0.222
    elif a >= 100.0:
        factor = 0.216
    elif a >= 99.9999:
        factor = 0.214
    elif a >= 99.5:
        factor = 0.211
    elif a >= 99.0:
        factor = 0.208
    elif a >= 98.9999:
        factor = 0.206
    elif a >= 98.0:
        factor = 0.203
    elif a >= 97.0:
        factor = 0.200
    elif a >= 96.9999:
        factor = 0.176
    elif a >= 94.0:
        factor = 0.168
    elif a >= 90.0:
        factor = 0.152
    elif a >= 80.0:
        factor = 0.136
    elif a >= 79.9999:
        factor = 0.128
    elif a >= 75.0:
        factor = 0.120
    elif a >= 70.0:
        factor = 0.112
    elif a >= 60.0:
        factor = 0.096
    elif a >= 50.0:
        factor = 0.080
    else:
        factor = 0.0
    return math.floor(internal_level * a * factor + 1e-9)


def ach_to_rank_label(ach: float) -> str:
    if ach >= 100.5:
        return "SSS+"
    if ach >= 100.0:
        return "SSS"
    if ach >= 99.5:
        return "SS+"
    if ach >= 99.0:
        return "SS"
    if ach >= 98.0:
        return "S+"
    if ach >= 97.0:
        return "S"
    if ach >= 94.0:
        return "AAA"
    if ach >= 90.0:
        return "AA"
    if ach >= 80.0:
        return "A"
    return "B"


def ach_to_weight_scalar(ach_pct: float) -> float:
    a = max(0.0, min(float(ach_pct), 101.0))
    if a >= 100.5:
        return 1.00 + 0.05 * min((a - 100.5) / 0.5, 1.0)
    if a >= 100.0:
        return 0.90 + 0.10 * (a - 100.0) / 0.5
    if a >= 99.0:
        return 0.78 + 0.12 * (a - 99.0)
    if a >= 97.0:
        return 0.62 + 0.16 * (a - 97.0) / 2.0
    if a >= 90.0:
        return 0.35 + 0.27 * (a - 90.0) / 7.0
    return 0.35 * (a / 90.0)


def get_rating_tier(total_rating: int) -> dict[str, str]:
    for threshold, name, color in RATING_TIERS:
        if total_rating >= threshold:
            return {"name": name, "color": color}
    return {"name": "White", "color": "#cbd5e1"}


def _robust_minmax(arr: np.ndarray, mask: np.ndarray | None = None) -> np.ndarray:
    """Normalize array to [0, 1] using P2..P99 clipping so outliers don't squash scores."""
    vals = arr[mask] if mask is not None else arr
    if vals.size == 0:
        return np.zeros_like(arr, dtype=np.float32)
    lo = float(np.percentile(vals, 2))
    hi = float(np.percentile(vals, 99.2))
    if hi - lo < 1e-8:
        return np.full_like(arr, 0.5, dtype=np.float32)
    return np.clip((arr - lo) / (hi - lo), 0.0, 1.0).astype(np.float32)


class MaimaiRecommenderV2:
    def __init__(self, artifacts_dir: Path = ARTIFACTS_DIR):
        self.artifacts_dir = Path(artifacts_dir)
        print(f"[RecommenderV2] Loading artifacts from {self.artifacts_dir} ...")

        with open(self.artifacts_dir / "catalog.json", "r", encoding="utf-8") as f:
            self.catalog = json.load(f)

        self.charts: list[dict[str, Any]] = self.catalog["charts"]
        self.n_charts = len(self.charts)
        self.tags: list[dict[str, Any]] = self.catalog["tags"]
        self.tag_groups: list[dict[str, Any]] = self.catalog["tagGroups"]
        self.versions: list[dict[str, Any]] = self.catalog["versions"]
        self.servers: list[dict[str, Any]] = self.catalog["servers"]
        self.model_report: dict[str, Any] = self.catalog.get("modelReport", {})

        lookups = self.catalog["lookups"]
        self.dsht_to_idx: dict[str, int] = lookups["dsht_to_idx"]
        self.internal_to_idx: dict[str, int] = lookups["internal_to_idx"]
        self.legacy_to_idx: dict[str, int] = lookups["legacy_to_idx"]
        self.key_to_idx: dict[str, int] = lookups["key_to_idx"]

        # Memory-map float16 EASE^R matrix (~73 MB on disk -> ~0 MB resident RAM;
        # only ~50 active rows are cast to float32 per recommendation request)
        self.B_ease = np.load(self.artifacts_dir / "ease_B.npy", mmap_mode="r")
        arrs = np.load(self.artifacts_dir / "model_arrays.npz")
        self.hist_cat_indices = arrs["hist_cat_indices"].astype(np.int32)
        self.F_skill = arrs["F_skill"].astype(np.float32)
        self.F_full = arrs["F_full"].astype(np.float32)
        self.V_all = arrs["V_all"].astype(np.float32)
        self.tag_mat = arrs["tag_mat"].astype(np.float32)
        self.twin_hist_indices = arrs["twin_hist_indices"].astype(np.int32)
        self.twin_weights = arrs["twin_weights"].astype(np.float32)
        self.pop_hist = arrs["pop_hist"].astype(np.float32)

        self.n_hist = len(self.hist_cat_indices)
        self.lv_arr = np.array(
            [c["internalLevelValue"] for c in self.charts], dtype=np.float32
        )
        self.bpm_arr = np.array([c["bpm"] for c in self.charts], dtype=np.float32)
        self.scoreability_arr = np.array(
            [c["scoreability"] for c in self.charts], dtype=np.float32
        )
        self.in_parquet_arr = np.array(
            [c["inParquet"] for c in self.charts], dtype=bool
        )
        self.hist_idx_arr = np.array(
            [c["histIdx"] for c in self.charts], dtype=np.int32
        )

        # Precompute note ratios for player analytics
        self.note_ratios = np.zeros((self.n_charts, 5), dtype=np.float32)
        for i, c in enumerate(self.charts):
            nc = c["noteCounts"]
            tot = max(float(nc["total"]), 1.0)
            self.note_ratios[i] = [
                nc["tap"] / tot,
                nc["hold"] / tot,
                nc["slide"] / tot,
                nc["touch"] / tot,
                nc["break"] / tot,
            ]

        print(
            f"[RecommenderV2] Ready! {self.n_charts:,} charts "
            f"({self.n_hist:,} historical + {self.n_charts - self.n_hist:,} cold-start new)"
        )

    # ── Multi-format B50 parser ───────────────────────────────────────────────
    def parse_b50_payload(self, raw_data: Any) -> tuple[list[dict[str, Any]], int]:
        """
        Accepts:
          1. DXRating current export: [{"sheetId": "dsht_...", "achievementRate": 100.56}, ...]
          2. DXRating legacy export:  [{"sheetId": "Title__dxrt__dx__dxrt__master", "achievementRate": ...}]
          3. Generic list:            [{"title": "...", "type": "dx", "difficulty": "master", "achievementRate": ...}]
          4. Diving-Fish / wrapped:   {"charts": {"dx": [...], "sd": [...]}} or {"records": [...]}
        Returns (parsed_entries, unmatched_count) deduplicated by chart idx (max ach).
        """
        entries: list[dict[str, Any]] = []
        if isinstance(raw_data, list):
            entries = raw_data
        elif isinstance(raw_data, dict):
            if "charts" in raw_data and isinstance(raw_data["charts"], dict):
                for lst in raw_data["charts"].values():
                    if isinstance(lst, list):
                        entries.extend(lst)
            elif "records" in raw_data and isinstance(raw_data["records"], list):
                entries = raw_data["records"]
            elif "b50" in raw_data and isinstance(raw_data["b50"], list):
                entries = raw_data["b50"]
            elif "data" in raw_data and isinstance(raw_data["data"], list):
                entries = raw_data["data"]

        diff_aliases = {
            "0": "basic",
            "1": "advanced",
            "2": "expert",
            "3": "master",
            "4": "remaster",
            "bas": "basic",
            "adv": "advanced",
            "exp": "expert",
            "mas": "master",
            "remas": "remaster",
            "re:master": "remaster",
            "remaster": "remaster",
        }
        type_aliases = {
            "sd": "std",
            "standard": "std",
            "std": "std",
            "dx": "dx",
            "deluxe": "dx",
        }

        best_by_idx: dict[int, float] = {}
        unmatched = 0

        for item in entries:
            if not isinstance(item, dict):
                continue
            ach = (
                item.get("achievementRate")
                if item.get("achievementRate") is not None
                else item.get("achievements", item.get("achievement", 0.0))
            )
            if ach is None:
                continue
            try:
                ach_pct = float(ach)
            except (TypeError, ValueError):
                continue
            if ach_pct > 101.0 and ach_pct <= 1_010_000:
                ach_pct = ach_pct / 10_000.0
            if ach_pct <= 0 or ach_pct > 101.0:
                continue

            cidx = None
            sid = item.get("sheetId") or item.get("sheet_id")
            if isinstance(sid, str):
                if sid in self.dsht_to_idx:
                    cidx = self.dsht_to_idx[sid]
                elif sid in self.legacy_to_idx:
                    cidx = self.legacy_to_idx[sid]
                elif "__dxrt__" in sid:
                    parts = sid.split("__dxrt__")
                    if len(parts) == 3:
                        t_norm = type_aliases.get(parts[1].lower(), parts[1].lower())
                        d_norm = diff_aliases.get(parts[2].lower(), parts[2].lower())
                        cidx = self.key_to_idx.get(f"{parts[0]}|{t_norm}|{d_norm}")

            if cidx is None and ("song_id" in item or "music_id" in item):
                mid = item.get("song_id", item.get("music_id"))
                lv_i = item.get("level_index", item.get("level"))
                d_norm = diff_aliases.get(str(lv_i).lower(), "")
                if mid is not None and d_norm:
                    cidx = self.internal_to_idx.get(f"{int(mid)}|{d_norm}")

            if cidx is None and "title" in item:
                title = str(item.get("title", ""))
                t_raw = str(item.get("type", "dx")).lower()
                d_raw = str(
                    item.get("difficulty", item.get("level_label", "master"))
                ).lower()
                t_norm = type_aliases.get(t_raw, t_raw)
                d_norm = diff_aliases.get(d_raw, d_raw)
                cidx = self.key_to_idx.get(f"{title}|{t_norm}|{d_norm}")

            if cidx is None:
                unmatched += 1
                continue

            if cidx not in best_by_idx or ach_pct > best_by_idx[cidx]:
                best_by_idx[cidx] = ach_pct

        parsed = []
        for cidx, ach_pct in best_by_idx.items():
            c = self.charts[cidx]
            rating = calculate_dx_rating(ach_pct, c["internalLevelValue"])
            parsed.append(
                {
                    "idx": cidx,
                    "sheetId": c["sheetId"],
                    "title": c["title"],
                    "artist": c["artist"],
                    "type": c["type"],
                    "difficulty": c["difficulty"],
                    "level": c["level"],
                    "internalLevelValue": c["internalLevelValue"],
                    "version": c["version"],
                    "coverUrl": c["coverUrl"],
                    "tags": c["tags"],
                    "bpm": c["bpm"],
                    "noteDesigner": c["noteDesigner"],
                    "achievementRate": round(ach_pct, 4),
                    "rank": ach_to_rank_label(ach_pct),
                    "rating": rating,
                    "inParquet": c["inParquet"],
                }
            )

        return parsed, unmatched

    def detect_server_and_b15(
        self, parsed_b50: list[dict[str, Any]], server_param: str = "auto"
    ) -> tuple[str, list[str]]:
        """Auto-detect player's server & active B15 versions from their B50 charts."""
        if server_param in SERVER_B15_VERSIONS:
            return server_param, SERVER_B15_VERSIONS[server_param]

        ver_counts = Counter(p["version"] for p in parsed_b50)
        if ver_counts.get("MAGiCAL", 0) >= 1:
            return "jp", SERVER_B15_VERSIONS["jp"]
        if ver_counts.get("CiRCLE", 0) + ver_counts.get("CiRCLE PLUS", 0) >= 1:
            return "intl", SERVER_B15_VERSIONS["intl"]
        if ver_counts.get("PRiSM", 0) + ver_counts.get("PRiSM PLUS", 0) >= 1:
            return "cn", SERVER_B15_VERSIONS["cn"]
        return "intl", SERVER_B15_VERSIONS["intl"]

    def _fit_skill_curve(self, parsed_b50: list[dict[str, Any]]):
        """
        Fits a smooth, monotonic decreasing skill curve lv -> expected achievement %
        on ALL parsed B50 charts (both historical and new!).
        Includes gentle linear extrapolation beyond the observed level range so harder
        charts properly decay in predicted achievement instead of staying flat.
        """
        lvs = np.array([p["internalLevelValue"] for p in parsed_b50], dtype=np.float64)
        achs = np.array(
            [min(p["achievementRate"], 100.9) for p in parsed_b50], dtype=np.float64
        )

        if len(lvs) < 4:
            med_ach = float(np.median(achs)) if len(achs) else 98.0
            med_lv = float(np.median(lvs)) if len(lvs) else 12.0

            def fallback(lv: float) -> float:
                return float(
                    np.clip(med_ach - 1.2 * max(0.0, lv - med_lv), 80.0, 100.8)
                )

            return fallback, []

        iso_x, iso_y = _fit_isotonic_decreasing(lvs, achs)

        lv_min, lv_max = float(iso_x[0]), float(iso_x[-1])
        # Estimate slope near upper tail for realistic extrapolation above player's max level
        upper_slope = (
            -1.35
        )  # ~ -1.35% per +1.0 internal level above player's max observed level
        if lv_max - lv_min >= 0.8:
            # Weighted linear fit slope as sanity bound
            poly_slope = float(np.polyfit(lvs, achs, 1)[0])
            upper_slope = float(np.clip(poly_slope, -2.5, -0.75))

        top_ach_at_max = float(iso_y[-1])
        top_ach_at_min = float(iso_y[0])

        def predict_ach(lv: float) -> float:
            lv_f = float(lv)
            if lv_f <= lv_min:
                val = top_ach_at_min + 0.35 * (lv_min - lv_f)
            elif lv_f >= lv_max:
                val = top_ach_at_max + upper_slope * (lv_f - lv_max)
            else:
                val = float(np.interp(lv_f, iso_x, iso_y))
            return float(np.clip(val, 80.0, 100.85))

        # Generate curve grid for UI visualization
        grid_lvs = np.round(
            np.arange(max(1.0, lv_min - 0.5), min(15.0, lv_max + 0.8) + 0.01, 0.1), 1
        )
        curve_points = [
            {"level": float(g), "predictedAch": round(predict_ach(float(g)), 2)}
            for g in grid_lvs
        ]
        return predict_ach, curve_points

    def _build_player_analytics(
        self,
        parsed_b50: list[dict[str, Any]],
        b35: list[dict[str, Any]],
        b15: list[dict[str, Any]],
        weights: np.ndarray,
        residuals: np.ndarray,
        server: str,
        b15_versions: list[str],
        unmatched_count: int,
        curve_points: list[dict[str, float]],
    ) -> dict[str, Any]:
        idxs = np.array([p["idx"] for p in parsed_b50], dtype=np.int32)
        lvs = np.array([p["internalLevelValue"] for p in parsed_b50], dtype=np.float32)
        bpms = np.array(
            [p["bpm"] for p in parsed_b50 if p["bpm"] > 0], dtype=np.float32
        )

        lv_lo, lv_hi = (
            float(np.percentile(lvs, 10)) - 0.5,
            float(np.percentile(lvs, 90)) + 0.5,
        )
        band_mask = (self.lv_arr >= lv_lo) & (self.lv_arr <= lv_hi)
        if band_mask.sum() < 20:
            band_mask = np.ones(self.n_charts, dtype=bool)

        # Tag affinity (comparing player's weighted B50 tag rate vs catalog baseline in same level band)
        w_norm = weights / max(float(weights.sum()), 1e-8)
        player_tag_freq = (self.tag_mat[idxs] * w_norm[:, None]).sum(axis=0)
        base_tag_freq = self.tag_mat[band_mask].mean(axis=0)

        tag_profile = []
        raw_tag_counts = self.tag_mat[idxs].sum(axis=0)
        for t in self.tags:
            pos = t["pos"]
            cnt = int(raw_tag_counts[pos])
            if cnt == 0:
                continue
            p_freq = float(player_tag_freq[pos])
            b_freq = float(base_tag_freq[pos])
            lift = (p_freq + 0.02) / (b_freq + 0.02)
            # Average performance residual on charts with this tag
            mask_t = self.tag_mat[idxs, pos] > 0
            avg_res = float(residuals[mask_t].mean()) if mask_t.any() else 0.0
            tag_profile.append(
                {
                    "id": t["id"],
                    "name": t["name"],
                    "nameJa": t["name_ja"],
                    "group": t["group_name"],
                    "color": t["color"],
                    "count": cnt,
                    "sharePct": round(cnt / len(parsed_b50) * 100.0, 1),
                    "lift": round(lift, 2),
                    "perfDelta": round(avg_res, 3),
                    "affinityScore": round(p_freq * (0.65 + 0.35 * min(lift, 2.5)), 4),
                }
            )
        tag_profile.sort(key=lambda x: (-x["affinityScore"], -x["count"]))

        # Note composition radar vs level-band average
        player_notes = (self.note_ratios[idxs] * w_norm[:, None]).sum(axis=0)
        base_notes = self.note_ratios[band_mask].mean(axis=0)
        note_labels = ["Tap", "Hold", "Slide", "Touch", "Break"]
        note_profile = [
            {
                "type": lbl,
                "playerPct": round(float(player_notes[i] * 100), 1),
                "baselinePct": round(float(base_notes[i] * 100), 1),
                "diffPct": round(float((player_notes[i] - base_notes[i]) * 100), 1),
            }
            for i, lbl in enumerate(note_labels)
        ]

        # Difficulty & designer breakdown
        diff_counts = Counter(p["difficulty"] for p in parsed_b50)
        designer_counts = Counter(
            p["noteDesigner"]
            for p in parsed_b50
            if p["noteDesigner"] not in ("-", "?", "")
        )
        top_designers = [
            {"name": d, "count": c} for d, c in designer_counts.most_common(5)
        ]

        total_b35 = sum(p["rating"] for p in b35)
        total_b15 = sum(p["rating"] for p in b15)
        total_rating = total_b35 + total_b15

        min_b35 = (
            b35[-1]["rating"] if len(b35) >= 35 else (b35[-1]["rating"] if b35 else 0)
        )
        max_b35 = b35[0]["rating"] if b35 else 0
        avg_b35 = round(total_b35 / len(b35), 1) if b35 else 0.0

        min_b15 = (
            b15[-1]["rating"] if len(b15) >= 15 else (b15[-1]["rating"] if b15 else 0)
        )
        max_b15 = b15[0]["rating"] if b15 else 0
        avg_b15 = round(total_b15 / len(b15), 1) if b15 else 0.0

        n_hist_in_b50 = sum(1 for p in parsed_b50 if p["inParquet"])
        n_new_in_b50 = len(parsed_b50) - n_hist_in_b50

        return {
            "totalRating": total_rating,
            "tier": get_rating_tier(total_rating),
            "server": server,
            "b15Versions": b15_versions,
            "parsedCount": len(parsed_b50),
            "unmatchedCount": unmatched_count,
            "historicalCount": n_hist_in_b50,
            "coldStartBridgedCount": n_new_in_b50,
            "b35": {
                "count": len(b35),
                "total": total_b35,
                "min": min_b35,
                "avg": avg_b35,
                "max": max_b35,
            },
            "b15": {
                "count": len(b15),
                "total": total_b15,
                "min": min_b15,
                "avg": avg_b15,
                "max": max_b15,
            },
            "levelStats": {
                "min": round(float(lvs.min()), 1),
                "median": round(float(np.median(lvs)), 2),
                "max": round(float(lvs.max()), 1),
            },
            "bpmStats": {
                "median": round(float(np.median(bpms)), 0) if len(bpms) else 150,
                "p25": round(float(np.percentile(bpms, 25)), 0) if len(bpms) else 130,
                "p75": round(float(np.percentile(bpms, 75)), 0) if len(bpms) else 185,
            },
            "difficultyBreakdown": dict(diff_counts),
            "topTags": tag_profile[:10],
            "noteProfile": note_profile,
            "topDesigners": top_designers,
            "skillCurve": curve_points,
            "b50Scatter": [
                {
                    "title": p["title"],
                    "difficulty": p["difficulty"],
                    "level": p["internalLevelValue"],
                    "ach": round(p["achievementRate"], 2),
                    "rating": p["rating"],
                    "pool": "b15" if p["version"] in b15_versions else "b35",
                    "inParquet": p["inParquet"],
                }
                for p in parsed_b50
            ],
        }

    # ── Main Recommendation Method ────────────────────────────────────────────
    def recommend(
        self,
        raw_b50: Any,
        server: str = "auto",
        pool: str = "all",  # "all" | "b15" | "b35" | "coldstart"
        mode: str = "balanced",  # "balanced" | "rating_farm" | "skillset_push"
        difficulties: list[str] | None = None,
        level_min: float | None = None,
        level_max: float | None = None,
        include_tags: list[str] | None = None,
        exclude_tags: list[str] | None = None,
        search: str = "",
        only_positive_delta: bool = False,
        top_k: int = 60,
    ) -> dict[str, Any]:
        parsed_all, unmatched = self.parse_b50_payload(raw_b50)
        if not parsed_all:
            raise ValueError(
                "Không thể đọc được chart nào từ file B50 JSON. Vui lòng kiểm tra định dạng file."
            )

        active_server, b15_versions = self.detect_server_and_b15(parsed_all, server)
        b15_ver_set = set(b15_versions)

        # Official B35 + B15 split
        b15_candidates = sorted(
            [p for p in parsed_all if p["version"] in b15_ver_set],
            key=lambda x: (-x["rating"], -x["achievementRate"]),
        )
        b35_candidates = sorted(
            [p for p in parsed_all if p["version"] not in b15_ver_set],
            key=lambda x: (-x["rating"], -x["achievementRate"]),
        )
        b15 = b15_candidates[:15]
        b35 = b35_candidates[:35]

        min_b35 = b35[-1]["rating"] if len(b35) >= 35 else 0
        min_b15 = b15[-1]["rating"] if len(b15) >= 15 else 0
        max_b35 = b35[0]["rating"] if b35 else 0
        max_b15 = b15[0]["rating"] if b15 else 0

        # Active B50 list for modeling (all parsed charts, usually 50)
        played_idx_set = {p["idx"] for p in parsed_all}
        played_idxs = np.array([p["idx"] for p in parsed_all], dtype=np.int32)
        played_lvs = np.array(
            [p["internalLevelValue"] for p in parsed_all], dtype=np.float32
        )
        played_achs = np.array(
            [p["achievementRate"] for p in parsed_all], dtype=np.float32
        )
        played_ratings = np.array([p["rating"] for p in parsed_all], dtype=np.float32)

        # Step 1: Fit personalized isotonic skill curve on ALL 50 charts
        predict_ach_base, curve_points = self._fit_skill_curve(parsed_all)
        expected_played = np.array(
            [predict_ach_base(float(lv)) for lv in played_lvs], dtype=np.float32
        )
        residuals = played_achs - expected_played

        # Performance-weighted profile weights: charts where player overperforms get extra skillset emphasis
        max_r = max(float(played_ratings.max()), 1.0)
        base_w = np.array(
            [ach_to_weight_scalar(a) for a in played_achs], dtype=np.float32
        )
        perf_boost = 1.0 + 0.35 * np.tanh(residuals / 0.65)
        rating_boost = 0.5 + 0.5 * (played_ratings / max_r)
        profile_weights = (base_w * perf_boost * rating_boost).astype(np.float32)

        # Step 2: Pure Skillset Profile Vector (uses ALL 50 charts natively!)
        u_skill = (self.F_skill[played_idxs] * profile_weights[:, None]).sum(axis=0)
        u_skill /= max(float(np.linalg.norm(u_skill)), 1e-8)
        skill_sim_all = (self.F_skill @ u_skill).astype(np.float32)

        # Step 3: Bidirectional Cold-Start EASE^R + SVD Latent CF
        u_hist = np.zeros(self.n_hist, dtype=np.float32)
        for p, w in zip(parsed_all, base_w):
            cidx = p["idx"]
            hidx = self.hist_idx_arr[cidx]
            if hidx >= 0:
                u_hist[hidx] = max(u_hist[hidx], float(w))
            else:
                # INPUT COLD-START BRIDGE: project new chart onto its Top-12 historical skillset twins!
                tw_h = self.twin_hist_indices[cidx]
                tw_w = self.twin_weights[cidx]
                u_hist[tw_h] += 0.55 * float(w) * tw_w

        # Exact EASE^R inference (~1ms; slices only active B50 rows from mmap float16)
        nz = np.nonzero(u_hist)[0]
        if nz.size > 0:
            rows = np.asarray(self.B_ease[nz], dtype=np.float32)
            ease_hist = (u_hist[nz] @ rows).astype(np.float32)
        else:
            ease_hist = np.zeros(self.n_hist, dtype=np.float32)

        # OUTPUT COLD-START BRIDGE: map EASE^R to ALL charts (exact for historical, twin-transfer for new!)
        ease_all = np.zeros(self.n_charts, dtype=np.float32)
        ease_all[self.hist_cat_indices] = ease_hist
        new_mask = ~self.in_parquet_arr
        if new_mask.any():
            new_indices = np.where(new_mask)[0]
            # Weighted average of top-12 historical skillset twins' EASE^R scores
            ease_all[new_indices] = np.sum(
                ease_hist[self.twin_hist_indices[new_indices]]
                * self.twin_weights[new_indices],
                axis=1,
            )

        # Unified SVD CF latent similarity (exact SVD for historical, Ridge-projected for new!)
        u_cf = (self.V_all[played_idxs] * profile_weights[:, None]).sum(axis=0)
        u_cf /= max(float(np.linalg.norm(u_cf)), 1e-8)
        svd_sim_all = (self.V_all @ u_cf).astype(np.float32)

        # Calibrate CF scores cleanly within historical vs cold-start pools so new charts compete fairly!
        med_lv = float(np.median(played_lvs))
        band_eval_mask = (self.lv_arr >= med_lv - 1.5) & (self.lv_arr <= med_lv + 1.5)
        hist_band = band_eval_mask & self.in_parquet_arr
        new_band = band_eval_mask & new_mask

        cf_norm_all = np.zeros(self.n_charts, dtype=np.float32)
        # Historical pool CF normalization
        hist_cf_raw = 0.72 * _robust_minmax(
            ease_all, hist_band
        ) + 0.28 * _robust_minmax(svd_sim_all, hist_band)
        # New chart pool CF normalization (slightly more weight on SVD Ridge projection + twins)
        new_cf_raw = 0.55 * _robust_minmax(
            ease_all, new_band if new_band.sum() >= 10 else new_mask
        ) + 0.45 * _robust_minmax(
            svd_sim_all, new_band if new_band.sum() >= 10 else new_mask
        )

        cf_norm_all[self.in_parquet_arr] = hist_cf_raw[self.in_parquet_arr]
        cf_norm_all[new_mask] = new_cf_raw[new_mask]

        skill_norm_all = _robust_minmax(skill_sim_all, band_eval_mask)
        mean_band_skill = (
            float(skill_sim_all[band_eval_mask].mean()) if band_eval_mask.any() else 0.0
        )

        # Difficulty preference prior (mild, so an Expert-focused player sees Expert+Master naturally)
        diff_counts = Counter(p["difficulty"] for p in parsed_all)
        total_p = max(len(parsed_all), 1)
        diff_prior = {
            d: 0.55 + 0.45 * (diff_counts.get(d, 0) / total_p)
            for d in ["basic", "advanced", "expert", "master", "remaster"]
        }

        # Level target bands separately for B35 and B15
        b35_lvs = [p["internalLevelValue"] for p in b35] if b35 else list(played_lvs)
        b15_lvs = [p["internalLevelValue"] for p in b15] if b15 else list(played_lvs)
        target_lv_b35 = float(np.median(b35_lvs)) + 0.20
        target_lv_b15 = float(np.median(b15_lvs)) + 0.15

        # Similarity matrix between ALL candidate charts and the player's B50 (for "Similar to your B50" explanations!)
        b50_sim_mat = (
            0.55 * (self.F_skill @ self.F_skill[played_idxs].T)
            + 0.45 * (self.V_all @ self.V_all[played_idxs].T)
        ).astype(np.float32)

        # Build player analytics
        analytics = self._build_player_analytics(
            parsed_all,
            b35,
            b15,
            profile_weights,
            residuals,
            active_server,
            b15_versions,
            unmatched,
            curve_points,
        )
        player_top_tag_names = [t["name"] for t in analytics["topTags"][:6]]

        # Mode weights
        if mode == "rating_farm":
            w_cf, w_sk, w_dl, w_lv = 0.24, 0.18, 0.46, 0.12
        elif mode == "skillset_push":
            w_cf, w_sk, w_dl, w_lv = 0.24, 0.52, 0.10, 0.14
        else:  # balanced
            w_cf, w_sk, w_dl, w_lv = 0.34, 0.28, 0.24, 0.14

        # Filter parameters
        diff_filter_set = {d.lower() for d in difficulties} if difficulties else None
        inc_tag_set = set(include_tags) if include_tags else None
        exc_tag_set = set(exclude_tags) if exclude_tags else None
        search_q = search.strip().lower()

        # Candidate scoring loop
        recommendations: list[dict[str, Any]] = []
        lv_lo_default = max(1.0, float(np.min(played_lvs)) - 1.5)
        lv_hi_default = min(15.0, float(np.max(played_lvs)) + 1.2)
        eff_lv_min = level_min if level_min is not None else lv_lo_default
        eff_lv_max = level_max if level_max is not None else lv_hi_default

        for cidx, c in enumerate(self.charts):
            if cidx in played_idx_set:
                continue

            # Server availability filter (skip if server='all' or serverIds empty)
            if (
                active_server != "all"
                and c["serverIds"]
                and active_server not in c["serverIds"]
            ):
                continue

            lv = c["internalLevelValue"]
            if lv < eff_lv_min or lv > eff_lv_max:
                continue

            if diff_filter_set and c["difficulty"] not in diff_filter_set:
                continue

            chart_pool = "b15" if c["version"] in b15_ver_set else "b35"
            if pool == "b15" and chart_pool != "b15":
                continue
            if pool == "b35" and chart_pool != "b35":
                continue
            if pool == "coldstart" and c["inParquet"]:
                continue

            c_tags = c["tags"]
            if inc_tag_set and not inc_tag_set.issubset(set(c_tags)):
                continue
            if exc_tag_set and exc_tag_set.intersection(set(c_tags)):
                continue

            if search_q:
                hay = f"{c['title']} {c['artist']} {c['noteDesigner']} {' '.join(c.get('searchAcronyms', []))}".lower()
                if search_q not in hay:
                    continue

            # Predicted achievement: Skill Curve + Shrunk Scoreability + Skillset Affinity bonus
            base_ach = predict_ach_base(lv)
            sc_off = float(c["scoreability"])
            sk_bonus = float(
                np.clip(0.35 * (skill_sim_all[cidx] - mean_band_skill), -0.35, 0.45)
            )
            pred_ach = float(np.clip(base_ach + 0.45 * sc_off + sk_bonus, 80.0, 100.85))
            pred_rating = calculate_dx_rating(pred_ach, lv)

            floor_rating = min_b15 if chart_pool == "b15" else min_b35
            ceil_rating = max_b15 if chart_pool == "b15" else max_b35
            rating_delta = pred_rating - floor_rating

            if only_positive_delta and rating_delta <= 0:
                continue
            if mode == "rating_farm" and rating_delta <= 0:
                continue

            # Rating gain normalized score in [0, 1]
            span = max(ceil_rating - floor_rating + 8, 12)
            if rating_delta > 0:
                delta_norm = min(1.0, (rating_delta / span) ** 0.75)
            else:
                # Soft decay below floor so skillset_push can still surface great practice charts
                delta_norm = max(0.0, 0.25 * math.exp(rating_delta / 10.0))

            # Level fit
            target_lv = target_lv_b15 if chart_pool == "b15" else target_lv_b35
            lv_gap = abs(lv - target_lv)
            lv_fit = math.exp(
                -0.5 * (max(0.0, lv_gap - 0.2) / 0.75) ** 2
            ) * diff_prior.get(c["difficulty"], 0.75)

            cf_s = float(cf_norm_all[cidx])
            sk_s = float(skill_norm_all[cidx])

            rank_score = w_cf * cf_s + w_sk * sk_s + w_dl * delta_norm + w_lv * lv_fit

            # Find top-2 similar charts from player's own B50
            sims_to_b50 = b50_sim_mat[cidx]
            top2_local = np.argpartition(sims_to_b50, -min(2, len(sims_to_b50)))[
                -min(2, len(sims_to_b50)) :
            ]
            top2_local = top2_local[np.argsort(sims_to_b50[top2_local])[::-1]]
            similar_b50 = [
                {
                    "title": parsed_all[int(li)]["title"],
                    "difficulty": parsed_all[int(li)]["difficulty"],
                    "level": parsed_all[int(li)]["internalLevelValue"],
                    "ach": round(parsed_all[int(li)]["achievementRate"], 2),
                    "sim": round(float(sims_to_b50[int(li)]) * 100, 0),
                }
                for li in top2_local
            ]

            # Build concise human-readable reasons
            reasons = []
            matched_skills = [t for t in c_tags if t in player_top_tag_names]
            if matched_skills:
                reasons.append(f"Khớp skillset: {', '.join(matched_skills[:3])}")
            if chart_pool == "b15" and rating_delta > 0:
                reasons.append(f"Chart B15 mới (+{rating_delta} DX Rating)")
            elif rating_delta >= 5:
                reasons.append(f"Cải thiện mạnh B35 (+{rating_delta} DX Rating)")
            if not c["inParquet"]:
                reasons.append("Chart mới (Cold-Start V2 Bridge)")
            elif cf_s >= 0.75:
                reasons.append("Rất phổ biến ở player cùng trình độ")
            if sc_off >= 0.25:
                reasons.append("Chart dễ kéo điểm (Overrated)")
            elif sc_off <= -0.30:
                reasons.append("Chart kỹ thuật cao (Technical)")

            scoreability_label = (
                "Overrated"
                if sc_off >= 0.22
                else ("Technical" if sc_off <= -0.25 else "Standard")
            )

            recommendations.append(
                {
                    "idx": cidx,
                    "sheetId": c["sheetId"],
                    "title": c["title"],
                    "artist": c["artist"],
                    "category": c["category"],
                    "type": c["type"],
                    "difficulty": c["difficulty"],
                    "level": c["level"],
                    "internalLevelValue": lv,
                    "bpm": c["bpm"],
                    "version": c["version"],
                    "releaseDate": c["releaseDate"],
                    "noteDesigner": c["noteDesigner"],
                    "noteCounts": c["noteCounts"],
                    "coverUrl": c["coverUrl"],
                    "tags": c_tags,
                    "matchedSkills": matched_skills,
                    "pool": chart_pool,
                    "isNewChart": not c["inParquet"],
                    "playCount": c["playCount"],
                    "predictedAch": round(pred_ach, 2),
                    "predictedRank": ach_to_rank_label(pred_ach),
                    "predictedRating": pred_rating,
                    "ratingDelta": int(rating_delta),
                    "scoreability": round(sc_off, 2),
                    "scoreabilityLabel": scoreability_label,
                    "cfScore": round(cf_s * 100, 1),
                    "skillScore": round(sk_s * 100, 1),
                    "rankScore": round(rank_score * 100, 1),
                    "similarB50": similar_b50,
                    "reasons": reasons[:3],
                }
            )

        recommendations.sort(key=lambda x: (-x["rankScore"], -x["ratingDelta"]))

        # Quick summary counts across filtered candidates
        total_candidates = len(recommendations)
        b15_rec_count = sum(
            1 for r in recommendations if r["pool"] == "b15" and r["ratingDelta"] > 0
        )
        b35_rec_count = sum(
            1 for r in recommendations if r["pool"] == "b35" and r["ratingDelta"] > 0
        )
        new_rec_count = sum(1 for r in recommendations if r["isNewChart"])

        # Estimate potential rating gain if player gets top-5 B15 + top-5 B35 recommendations
        top_b15_gain = sum(
            max(0, r["ratingDelta"])
            for r in sorted(
                [r for r in recommendations if r["pool"] == "b15"],
                key=lambda x: -x["ratingDelta"],
            )[:5]
        )
        top_b35_gain = sum(
            max(0, r["ratingDelta"])
            for r in sorted(
                [r for r in recommendations if r["pool"] == "b35"],
                key=lambda x: -x["ratingDelta"],
            )[:5]
        )

        return {
            "player": analytics,
            "b50": {
                "b35": b35,
                "b15": b15,
            },
            "summary": {
                "totalCandidates": total_candidates,
                "b15GainableCount": b15_rec_count,
                "b35GainableCount": b35_rec_count,
                "newChartCandidates": new_rec_count,
                "potentialTop5B15Gain": int(top_b15_gain),
                "potentialTop5B35Gain": int(top_b35_gain),
            },
            "recommendations": recommendations[:top_k],
        }

    def get_chart_detail(self, sheet_id: str) -> dict[str, Any] | None:
        cidx = self.dsht_to_idx.get(sheet_id)
        if cidx is None:
            return None
        c = self.charts[cidx]
        # Find 6 most similar charts in entire catalog (old + new)
        sims = 0.55 * (self.F_full @ self.F_full[cidx]) + 0.45 * (
            self.V_all @ self.V_all[cidx]
        )
        sims[cidx] = -1e9
        top6 = np.argpartition(sims, -6)[-6:]
        top6 = top6[np.argsort(sims[top6])[::-1]]
        similar = [
            {
                "sheetId": self.charts[int(i)]["sheetId"],
                "title": self.charts[int(i)]["title"],
                "type": self.charts[int(i)]["type"],
                "difficulty": self.charts[int(i)]["difficulty"],
                "internalLevelValue": self.charts[int(i)]["internalLevelValue"],
                "coverUrl": self.charts[int(i)]["coverUrl"],
                "version": self.charts[int(i)]["version"],
                "tags": self.charts[int(i)]["tags"],
                "sim": round(float(sims[int(i)]) * 100, 1),
            }
            for i in top6
        ]
        return {**c, "similarCharts": similar}
