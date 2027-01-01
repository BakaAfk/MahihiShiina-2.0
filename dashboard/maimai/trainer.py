"""
maimai DX Skillset Trainer Engine
=================================
1. Diagnoses player strengths, weak spots, and under-exposed pattern skills
   across all 19 playable DXRating tags (using B50 + optional SEGA full history).
2. Builds a structured 3-stage Progression Ladder for any target skill:
     - Stage 1 (Warm-up / Nền tảng): baseLv - 1.0 .. baseLv - 0.3
     - Stage 2 (Core / Thực chiến):  baseLv - 0.2 .. baseLv + 0.3
     - Stage 3 (Push / Vượt ngưỡng): baseLv + 0.4 .. baseLv + 1.0
   Works both WITH a player's B50/SEGA history and WITHOUT one (manual target level).
"""

from __future__ import annotations

from typing import Any

import numpy as np

from dashboard.maimai.recommender import (
    SERVER_B15_VERSIONS,
    MaimaiRecommenderV2,
    ach_to_rank_label,
    calculate_dx_rating,
)
from dashboard.maimai.roulette import (
    _chart_pool_versions,
    _is_blacklisted_for_random,
    build_played_lookup,
)

SKILL_TIPS_VI: dict[str, str] = {
    "Umiyuri": "Tập tách độc lập tay gõ nút và tay trượt sao (nhịp 1-2-3-4 cố định). Ưu tiên giữ đều nhịp gõ đầu sao trước khi kéo slide.",
    "Spinning": "Lướt tròn đều bằng cổ tay và cẳng tay thay vì gồng cả vai; đếm nhịp điểm bắt đầu và điểm dừng vòng xoay để tránh trượt quá tay.",
    "Break Section": "Ghi nhớ vị trí cụm Break trước khi vào đoạn cao trào; giữ bình tĩnh nhắm Critical Perfect vì mỗi Break lệch dễ mất 0.25–0.5%.",
    "Swipe": "Vuốt gọn dứt khoát theo đường cong màn hình, canh đúng nút bắt đầu và nút kết thúc để không bị thừa/thiếu nút cuối.",
    "Scatter": "Mở rộng góc nhìn ra toàn vòng tròn thay vì nhìn sát 1 nút; di chuyển tay ngắn nhất giữa các phím đối diện.",
    "Trill": "Giữ khoảng cách lực gõ đều giữa hai tay, thả lỏng cổ tay; chú ý tay nào bắt đầu trước để không bị đảo tay giữa cụm.",
    "Cross-hand": "Quan sát hướng di chuyển sớm nửa nhịp, đặt một tay cao hơn tay kia nhẹ để tránh va chạm khi bắt chéo.",
    "Chain Slide": "Theo dõi điểm bắt đầu của từng đoạn slide nối tiếp; không kéo quá nhanh trước khi sao chạy để tránh đứt chuỗi.",
    "Slide-heavy": "Tập đọc độ trễ giữa lúc chạm đầu sao và lúc sao bắt đầu trượt (thường trễ 1 phách theo BPM bài hát).",
    "Tap-heavy": "Ưu tiên độ chính xác nhịp gõ (Fast/Late balance), luyện bấm gọn vào tâm nút và giữ đều sức tay trái/phải.",
    "Foundation": "Chart tổng hợp kỹ năng cơ bản toàn diện — luyện để nâng sàn accuracy (SSS / SSS+) và ổn định phong độ.",
    "Swing": "Cảm nhận nhịp nhảy 3 (shuffle / 12th) thay vì gõ đều 16th; nghe kỹ tiếng trống/hi-hat trong nhạc nền.",
    "Jacks": "Dùng độ nảy cổ tay nhẹ cho các cụm gõ liên tiếp cùng 1 nút, tránh ấn cứng làm chậm nhịp sau.",
    "Burst": "Hít thở đều trước cụm dồn tốc, giữ nhịp khung (phách mạnh 1-2-3-4) để không bị cuốn nhanh hơn BPM.",
    "Deciphering": "Giảm tốc độ mắt đọc từng cụm theo màu (Tap / Each vàng / Break cam), xem chart view trước nếu cần.",
    "Stamina": "Tối ưu biên độ vung tay nhỏ lại, thả lỏng vai ở đoạn nghỉ để giữ đủ lực cho 30 giây cuối bài.",
    "Dense": "Chia nhỏ dòng note mật độ cao thành từng phách 4 note; giữ tư thế đứng vững tâm để xử lý cụm Each liên tục.",
    "Steady Beat": "Tận dụng nhịp gõ đều để căn lại timing chuẩn (offset cá nhân) và tập giữ Critical Perfect ổn định.",
    "Jump": "Chuyển trọng tâm nhẹ theo hướng di chuyển lớn và chuẩn bị tay sẵn về phía đối diện ngay sau nốt kết thúc cụm.",
}


def analyze_player_skills(
    rec: MaimaiRecommenderV2,
    raw_b50: Any = None,
    raw_played: Any = None,
    manual_level: float = 13.0,
) -> dict[str, Any]:
    """Evaluate all 19 playable skills for strengths, weaknesses, and blind spots."""
    playable_tags = [t for t in rec.tags if t["group_name"] != "Difficulty"]
    played_map = build_played_lookup(rec, raw_played=raw_played, raw_b50=raw_b50)

    has_b50 = False
    parsed_b50: list[dict[str, Any]] = []
    if raw_b50:
        parsed_b50, _ = rec.parse_b50_payload(raw_b50)
        has_b50 = len(parsed_b50) > 0

    if has_b50:
        b50_lvs = np.array(
            [p["internalLevelValue"] for p in parsed_b50], dtype=np.float32
        )
        base_lv = round(float(np.median(b50_lvs)), 1)
        predict_ach, _ = rec._fit_skill_curve(parsed_b50)
    else:
        base_lv = round(float(np.clip(manual_level, 7.0, 14.8)), 1)
        predict_ach = None

    # Gather all played charts near player's level band for performance analysis
    played_cidxs = []
    played_achs = []
    b50_cidxs = {p["idx"] for p in parsed_b50}

    for sid, pinfo in played_map.items():
        cidx = rec.dsht_to_idx.get(sid)
        if cidx is None:
            continue
        lv = rec.lv_arr[cidx]
        if abs(lv - base_lv) <= 1.8 or cidx in b50_cidxs:
            played_cidxs.append(cidx)
            played_achs.append(pinfo["achievementRate"])

    played_cidxs_arr = np.array(played_cidxs, dtype=np.int32)
    played_achs_arr = np.array(played_achs, dtype=np.float32)
    if predict_ach is not None and len(played_cidxs_arr) > 0:
        exp_arr = np.array(
            [predict_ach(float(rec.lv_arr[i])) for i in played_cidxs_arr],
            dtype=np.float32,
        )
        resid_arr = played_achs_arr - exp_arr
    else:
        resid_arr = np.zeros(len(played_cidxs_arr), dtype=np.float32)

    # Baseline tag rate in catalog at player's level band
    band_mask = (rec.lv_arr >= base_lv - 1.0) & (rec.lv_arr <= base_lv + 1.0)
    if band_mask.sum() < 30:
        band_mask = np.ones(rec.n_charts, dtype=bool)
    band_total_tagged = max(float((rec.tag_mat[band_mask].sum(axis=1) > 0).sum()), 1.0)

    b50_idxs_arr = (
        np.array(list(b50_cidxs), dtype=np.int32)
        if b50_cidxs
        else np.array([], dtype=np.int32)
    )
    b50_tagged_denom = (
        max(float((rec.tag_mat[b50_idxs_arr].sum(axis=1) > 0).sum()), 1.0)
        if len(b50_idxs_arr)
        else 1.0
    )

    skills_report: list[dict[str, Any]] = []
    for t in playable_tags:
        pos = t["pos"]
        base_rate = float(rec.tag_mat[band_mask, pos].sum()) / band_total_tagged
        catalog_in_band = int(rec.tag_mat[band_mask, pos].sum())

        b50_cnt = int(rec.tag_mat[b50_idxs_arr, pos].sum()) if len(b50_idxs_arr) else 0
        if len(played_cidxs_arr):
            mask_p = rec.tag_mat[played_cidxs_arr, pos] > 0
            hist_cnt = int(mask_p.sum())
            perf_delta = float(resid_arr[mask_p].mean()) if hist_cnt > 0 else 0.0
            avg_ach = float(played_achs_arr[mask_p].mean()) if hist_cnt > 0 else None
        else:
            hist_cnt = 0
            perf_delta = 0.0
            avg_ach = None

        player_rate = (b50_cnt / b50_tagged_denom) if has_b50 else 0.0
        cov_ratio = (player_rate + 0.015) / (base_rate + 0.015)

        # Compute proficiency score (0-100) & status
        if not has_b50:
            score = 50
            status = "neutral"
            status_label = "Sẵn sàng luyện"
        else:
            # Combine exposure coverage + performance delta
            raw_score = (
                52.0
                + 18.0 * np.tanh((cov_ratio - 1.0) * 1.1)
                + 28.0 * np.tanh(perf_delta / 0.55)
            )
            if b50_cnt == 0 and hist_cnt <= 1 and base_rate >= 0.06:
                raw_score = min(raw_score, 34.0)
            score = round(float(np.clip(raw_score, 12.0, 96.0)))

            if (hist_cnt >= 2 and perf_delta <= -0.15) or (
                b50_cnt == 0 and base_rate >= 0.07
            ):
                status = "weak"
                status_label = "Điểm yếu · Nên luyện"
            elif cov_ratio < 0.65:
                status = "underexposed"
                status_label = "Ít tiếp xúc"
            elif cov_ratio >= 1.20 and perf_delta >= -0.05:
                status = "strong"
                status_label = "Sở trường"
            else:
                status = "solid"
                status_label = "Ổn định"

        skills_report.append(
            {
                "id": t["id"],
                "name": t["name"],
                "nameJa": t["name_ja"],
                "group": t["group_name"],
                "tip": SKILL_TIPS_VI.get(t["name"], t.get("description", "")),
                "b50Count": b50_cnt,
                "historyCount": hist_cnt,
                "catalogInBand": catalog_in_band,
                "coverageRatio": round(cov_ratio, 2),
                "perfDelta": round(perf_delta, 3),
                "avgAch": round(avg_ach, 2) if avg_ach is not None else None,
                "score": score,
                "status": status,
                "statusLabel": status_label,
            }
        )

    # Sort: weak -> underexposed -> solid -> strong (putting training priorities first!)
    status_order = {"weak": 0, "underexposed": 1, "neutral": 2, "solid": 3, "strong": 4}
    skills_report.sort(
        key=lambda s: (
            status_order.get(s["status"], 2),
            s["score"],
            -s["catalogInBand"],
        )
    )

    weaknesses = [
        s["name"] for s in skills_report if s["status"] in ("weak", "underexposed")
    ][:4]
    strengths = [
        s["name"]
        for s in sorted(skills_report, key=lambda x: -x["score"])
        if s["status"] == "strong"
    ][:4]

    return {
        "hasPlayerB50": has_b50,
        "baseLevel": base_lv,
        "playedHistoryCount": len(played_map),
        "recommendedFocus": weaknesses[0]
        if weaknesses
        else (skills_report[0]["name"] if skills_report else "Umiyuri"),
        "weaknesses": weaknesses,
        "strengths": strengths,
        "skills": skills_report,
    }


def build_training_ladder(
    rec: MaimaiRecommenderV2,
    skill_name: str,
    server: str = "intl",
    target_level: float | None = None,
    prefer_unplayed: bool = False,
    difficulties: list[str] | None = None,
    raw_b50: Any = None,
    raw_played: Any = None,
) -> dict[str, Any]:
    """Build a 3-stage progression ladder (Warm-up -> Core -> Push) for a target skill tag."""
    analysis = analyze_player_skills(
        rec, raw_b50=raw_b50, raw_played=raw_played, manual_level=target_level or 13.0
    )

    # Resolve target tag
    tag_obj = next(
        (t for t in rec.tags if t["name"].lower() == skill_name.strip().lower()), None
    )
    if tag_obj is None:
        # Fallback to recommended focus
        rec_focus = analysis["recommendedFocus"]
        tag_obj = next((t for t in rec.tags if t["name"] == rec_focus), rec.tags[0])

    tag_pos = tag_obj["pos"]
    base_lv = (
        float(target_level)
        if target_level is not None
        else float(analysis["baseLevel"])
    )
    eff_server, b15_ver_set = _chart_pool_versions(server, SERVER_B15_VERSIONS)
    diff_set = (
        {d.lower() for d in difficulties}
        if difficulties
        else {"expert", "master", "remaster"}
    )

    played_map = build_played_lookup(rec, raw_played=raw_played, raw_b50=raw_b50)
    predict_ach = None
    if raw_b50:
        parsed_b50, _ = rec.parse_b50_payload(raw_b50)
        if parsed_b50:
            predict_ach, _ = rec._fit_skill_curve(parsed_b50)

    stages_spec: list[dict[str, Any]] = [
        {
            "id": "warmup",
            "title": "Chặng 1 · Khởi động & Định hình (Warm-up)",
            "subtitle": "Tập sạch pattern và giữ nhịp ổn định ở mức dễ hơn trình độ chính",
            "lvRange": (
                round(max(5.0, base_lv - 1.0), 1),
                round(max(5.5, base_lv - 0.3), 1),
            ),
            "goalFloor": 100.3,
            "count": 4,
        },
        {
            "id": "core",
            "title": "Chặng 2 · Thực chiến (Core Practice)",
            "subtitle": "Củng cố phản xạ & độ chính xác ngay đúng dải level B50 hiện tại",
            "lvRange": (
                round(max(5.5, base_lv - 0.2), 1),
                round(min(14.8, base_lv + 0.3), 1),
            ),
            "goalFloor": 99.5,
            "count": 4,
        },
        {
            "id": "push",
            "title": "Chặng 3 · Vượt ngưỡng (Breakthrough)",
            "subtitle": "Mở giới hạn tốc độ & khả năng đọc nốt ở dải level cao hơn",
            "lvRange": (
                round(min(14.5, base_lv + 0.4), 1),
                round(min(15.0, base_lv + 1.0), 1),
            ),
            "goalFloor": 98.0,
            "count": 4,
        },
    ]

    used_songs: set[str] = set()
    stages_out: list[dict[str, Any]] = []

    for st in stages_spec:
        lo, hi = st["lvRange"]
        scored_cands: list[tuple[float, dict[str, Any]]] = []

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
            if rec.tag_mat[c["idx"], tag_pos] <= 0:
                continue

            lv = c["internalLevelValue"]
            if lv < lo - 1e-6 or lv > hi + 1e-6:
                continue

            sid = c["sheetId"]
            pinfo = played_map.get(sid)
            if prefer_unplayed and pinfo is not None:
                continue

            # Quality score for training:
            # - High tag purity (fewer noisy unrelated tags => focused drill!)
            # - Well-known chart (playCount) or fresh B15 chart
            # - Good level placement near center of stage
            n_tags = max(len(c["tags"]), 1)
            purity = 1.0 / (0.6 + 0.22 * n_tags)
            pop = np.log1p(c["playCount"]) / 11.0 if c["playCount"] > 0 else 0.45
            center = 0.5 * (lo + hi)
            lv_fit = float(np.exp(-0.5 * ((lv - center) / 0.45) ** 2))
            # Mild preference for charts player hasn't SSS+'d yet (room to grow!)
            growth_bonus = (
                0.25 if (pinfo is None or pinfo["achievementRate"] < 100.5) else -0.15
            )
            # Slight bonus for fair/clean charts (not ultra-underrated traps on warm-up)
            sc_bonus = (
                0.15 * float(np.clip(c["scoreability"], -0.5, 0.5))
                if st["id"] == "warmup"
                else 0.0
            )

            q_score = (
                0.35 * purity + 0.30 * pop + 0.25 * lv_fit + growth_bonus + sc_bonus
            )
            scored_cands.append((q_score, c))

        scored_cands.sort(key=lambda x: (-x[0], x[1]["internalLevelValue"]))

        picked_charts: list[dict[str, Any]] = []
        for _, c in scored_cands:
            if c["songId"] in used_songs:
                continue
            used_songs.add(c["songId"])
            sid = c["sheetId"]
            pinfo = played_map.get(sid)
            pred_ach = None
            if predict_ach is not None:
                pred_ach = round(
                    float(
                        np.clip(
                            predict_ach(c["internalLevelValue"])
                            + 0.35 * c["scoreability"],
                            80.0,
                            100.85,
                        )
                    ),
                    2,
                )

            # Personalized target goal for this drill
            if pinfo is not None:
                cur_a = pinfo["achievementRate"]
                if cur_a < 97.0:
                    goal_ach = 97.0
                elif cur_a < 99.0:
                    goal_ach = 99.0
                elif cur_a < 100.0:
                    goal_ach = 100.0
                elif cur_a < 100.5:
                    goal_ach = 100.5
                else:
                    goal_ach = min(100.8, round(cur_a + 0.15, 2))
            elif pred_ach is not None:
                goal_ach = round(
                    float(np.clip(max(st["goalFloor"], pred_ach + 0.15), 97.0, 100.5)),
                    2,
                )
            else:
                goal_ach = st["goalFloor"]

            nc = c["noteCounts"]
            tot = max(int(nc.get("total") or 1), 1)
            picked_charts.append(
                {
                    "sheetId": sid,
                    "title": c["title"],
                    "artist": c["artist"],
                    "type": c["type"],
                    "difficulty": c["difficulty"],
                    "level": c["level"],
                    "internalLevelValue": c["internalLevelValue"],
                    "bpm": c["bpm"],
                    "version": c["version"],
                    "noteDesigner": c["noteDesigner"],
                    "coverUrl": c["coverUrl"],
                    "tags": c["tags"],
                    "pool": "b15" if c["version"] in b15_ver_set else "b35",
                    "noteSummary": {
                        "total": tot,
                        "tapPct": round(nc.get("tap", 0) / tot * 100, 0),
                        "slidePct": round(nc.get("slide", 0) / tot * 100, 0),
                        "breakCount": nc.get("break", 0),
                    },
                    "playInfo": pinfo,
                    "predictedAch": pred_ach,
                    "goalAch": goal_ach,
                    "goalRank": ach_to_rank_label(goal_ach),
                    "goalRating": calculate_dx_rating(
                        goal_ach, c["internalLevelValue"]
                    ),
                }
            )
            if len(picked_charts) >= st["count"]:
                break

        # Sort drills inside stage by ascending internal level!
        picked_charts.sort(key=lambda x: x["internalLevelValue"])
        stages_out.append(
            {
                "id": st["id"],
                "title": st["title"],
                "subtitle": st["subtitle"],
                "lvRange": list(st["lvRange"]),
                "charts": picked_charts,
            }
        )

    selected_skill_meta = next(
        (s for s in analysis["skills"] if s["name"] == tag_obj["name"]), None
    )

    return {
        "analysis": analysis,
        "selectedSkill": {
            "id": tag_obj["id"],
            "name": tag_obj["name"],
            "nameJa": tag_obj["name_ja"],
            "tip": SKILL_TIPS_VI.get(tag_obj["name"], tag_obj.get("description", "")),
            "stats": selected_skill_meta,
        },
        "baseLevel": base_lv,
        "stages": stages_out,
    }
