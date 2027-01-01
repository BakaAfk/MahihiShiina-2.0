"""
maimai DX 1v1 Tournament Mode Engine (V2.3)
===========================================
Upgrades:
  1. Match Formats:
       - `credit4` (1 Credit = exact 4 tracks, 2 picks by A + 2 picks by B, no tiebreaker)
       - `bo3` / `bo5` / `bo7` (2/4/6 picks + 1 automatic Tiebreaker)
  2. Fair ABBA Snake Draft (`build_draft_sequence`):
       Round 0 (even): A BAN -> B BAN -> B PICK -> A PICK
       Round 1 (odd):  B BAN -> A BAN -> A PICK -> B PICK
       Extra ban rounds (when pool_size > 2*n_picks) run before picks using alternating AB/BA pairs.
  3. Exact Pool Composition (1/4 Familiar A + 1/4 Familiar B + 1/2 Overlap):
       - Pool 8  -> 2 A + 2 B + 4 Overlap
       - Pool 10 -> 2 A + 2 B + 6 Overlap
       - Pool 12 -> 3 A + 3 B + 6 Overlap
       - Always excludes permanent blacklist (`dsng_e8a948zvt4`).
  4. Anti-Grind Live SEGA Verification (`first_after_pool`):
       - Stamps `poolGeneratedAtTs` & `poolGeneratedAtJst` (`YYYY/MM/DD HH:MM` JST) on pool creation.
       - Filters `/record/` entries to `playTimestamp >= cutoff_ts` and takes the CHRONOLOGICALLY
         FIRST (earliest) play after pool creation — preventing repeated grinding for a better score!
"""

from __future__ import annotations

import random
from datetime import UTC, datetime
from typing import Any

import numpy as np

from dashboard.maimai.recommender import (
    SERVER_B15_VERSIONS,
    MaimaiRecommenderV2,
    ach_to_rank_label,
)
from dashboard.maimai.roulette import (
    _chart_pool_versions,
    _get_player_skill_context,
    _is_blacklisted_for_random,
    build_played_lookup,
)
from dashboard.maimai.sega_fetcher import (
    JST_TZ,
    SegaFetchError,
    fetch_recent_plays_live,
    parse_play_date_jst_to_ts,
)

VALID_FORMATS = {"credit4", "bo3", "bo5", "bo7"}


def normalize_match_format(match_format: str | None, best_of: int | None = None) -> str:
    if match_format in VALID_FORMATS:
        return match_format
    if best_of == 3:
        return "bo3"
    if best_of == 5:
        return "bo5"
    if best_of == 7:
        return "bo7"
    if best_of == 4:
        return "credit4"
    return "credit4"


def build_draft_sequence(
    pool_size: int = 8,
    match_format: str = "credit4",
    first_player: str = "A",
) -> list[dict[str, Any]]:
    """
    Fair ABBA Snake Draft sequence:
      - `credit4`: 4 picks (2 per player), 0 tiebreaker -> n_bans = pool_size - 4.
      - `bo3` / `bo5` / `bo7`: 2 / 4 / 6 picks + 1 automatic tiebreaker -> n_bans = pool_size - 1 - n_picks.
    Snake pattern per round r (when ban & pick pairs align):
      - even r: p1 BAN -> p2 BAN -> p2 PICK -> p1 PICK
      - odd  r: p2 BAN -> p1 BAN -> p1 PICK -> p2 PICK
    Any extra ban pairs beyond pick_pairs happen first in alternating snake order so
    the pool is pruned cleanly before picks begin.
    """
    p1 = "A" if first_player == "A" else "B"
    p2 = "B" if p1 == "A" else "A"

    if match_format == "credit4":
        n_picks = max(min(4, pool_size - (pool_size % 2)), 2)
        n_bans = max(0, pool_size - n_picks)
        # If odd pool_size with credit4, leave 1 unused chart rather than making uneven bans
        if n_bans % 2 == 1:
            n_bans -= 1
    else:
        target_tracks = {"bo3": 3, "bo5": 5, "bo7": 7}.get(match_format, 5)
        n_picks = max(2, min(target_tracks - 1, pool_size - 1))
        if n_picks % 2 != 0:
            n_picks -= 1
        n_bans = max(0, pool_size - 1 - n_picks)
        if n_bans % 2 == 1:
            n_bans -= 1

    ban_pairs = n_bans // 2
    pick_pairs = n_picks // 2
    extra_ban_pairs = max(0, ban_pairs - pick_pairs)
    paired_rounds = min(ban_pairs, pick_pairs)

    steps: list[dict[str, Any]] = []
    round_idx = 0

    # Extra opening ban pairs (e.g., Pool 12 + credit4 has 4 ban pairs, 2 pick pairs -> 2 opening ban pairs)
    for _ in range(extra_ban_pairs):
        a_first = round_idx % 2 == 0
        b1, b2 = (p1, p2) if a_first else (p2, p1)
        steps.append({"player": b1, "action": "ban"})
        steps.append({"player": b2, "action": "ban"})
        round_idx += 1

    # Paired ABBA Snake rounds: (BAN, BAN, reversed PICK, PICK)
    for r in range(paired_rounds):
        even_phase = (round_idx + r) % 2 == 0
        if even_phase:
            steps.append({"player": p1, "action": "ban"})
            steps.append({"player": p2, "action": "ban"})
            steps.append({"player": p2, "action": "pick"})
            steps.append({"player": p1, "action": "pick"})
        else:
            steps.append({"player": p2, "action": "ban"})
            steps.append({"player": p1, "action": "ban"})
            steps.append({"player": p1, "action": "pick"})
            steps.append({"player": p2, "action": "pick"})

    # Remaining picks if pool_size was tight (e.g. Pool 8 Bo7)
    extra_pick_pairs = max(0, pick_pairs - paired_rounds)
    for r in range(extra_pick_pairs):
        even_phase = (round_idx + paired_rounds + r) % 2 == 0
        pk1, pk2 = (p2, p1) if even_phase else (p1, p2)
        steps.append({"player": pk1, "action": "pick"})
        steps.append({"player": pk2, "action": "pick"})

    for idx, s in enumerate(steps, start=1):
        s["turn"] = idx
    return steps


def _summarize_player_quick(
    rec: MaimaiRecommenderV2, raw_b50: Any, name: str
) -> dict[str, Any]:
    if not raw_b50:
        return {
            "name": name,
            "loaded": False,
            "medianLevel": None,
            "levelRange": None,
            "topTags": [],
        }
    parsed, _ = rec.parse_b50_payload(raw_b50)
    if not parsed:
        return {
            "name": name,
            "loaded": False,
            "medianLevel": None,
            "levelRange": None,
            "topTags": [],
        }
    lvs = np.array([p["internalLevelValue"] for p in parsed], dtype=np.float32)
    idxs = np.array([p["idx"] for p in parsed], dtype=np.int32)
    tag_counts = rec.tag_mat[idxs].sum(axis=0)
    top_t = []
    for t in rec.tags:
        if t["group_name"] == "Difficulty":
            continue
        cnt = int(tag_counts[t["pos"]])
        if cnt > 0:
            top_t.append((cnt, t["name"]))
    top_t.sort(reverse=True)
    return {
        "name": name,
        "loaded": True,
        "b50Count": len(parsed),
        "medianLevel": round(float(np.median(lvs)), 2),
        "levelRange": [round(float(lvs.min()), 1), round(float(lvs.max()), 1)],
        "topTags": [name_t for _, name_t in top_t[:4]],
    }


def _weighted_sample_one(
    candidates: list[dict[str, Any]], scores: np.ndarray, temperature: float = 4.0
) -> dict[str, Any]:
    s = np.asarray(scores, dtype=np.float64)
    s = s - np.max(s)
    w = np.exp(temperature * s)
    tot = float(w.sum())
    if tot <= 0 or not np.isfinite(tot):
        return random.choice(candidates)
    probs = w / tot
    return candidates[int(np.random.choice(len(candidates), p=probs))]


def _interleave_roles(n_a: int, n_b: int, n_overlap: int) -> list[str]:
    """Interleave 1/4 A, 1/4 B, 1/2 Overlap cleanly so roles alternate across the pool."""
    total = n_a + n_b + n_overlap
    roles: list[str] = []
    rem = {"player_a": n_a, "player_b": n_b, "overlap": n_overlap}
    pattern = ["player_a", "overlap", "player_b", "overlap"]
    pat_i = 0
    while len(roles) < total:
        pick_role = pattern[pat_i % len(pattern)]
        pat_i += 1
        if rem[pick_role] > 0:
            roles.append(pick_role)
            rem[pick_role] -= 1
        else:
            # Fallback to whichever bucket still has remaining slots (prefer overlap first)
            for fallback in ("overlap", "player_a", "player_b"):
                if rem[fallback] > 0:
                    roles.append(fallback)
                    rem[fallback] -= 1
                    break
    return roles


def generate_tournament_pool(
    rec: MaimaiRecommenderV2,
    pool_size: int = 8,
    match_format: str = "credit4",
    best_of: int | None = None,
    first_player: str = "A",
    server: str = "intl",
    pool_filter: str = "all",
    difficulties: list[str] | None = None,
    level_min: float | None = None,
    level_max: float | None = None,
    player_a_name: str = "Player A",
    player_b_name: str = "Player B",
    player_a_b50: Any = None,
    player_b_b50: Any = None,
    player_a_history: Any = None,
    player_b_history: Any = None,
) -> dict[str, Any]:
    pool_size = max(8, min(16, int(pool_size)))
    eff_format = normalize_match_format(match_format, best_of)
    has_tiebreaker = eff_format != "credit4"
    tracks_to_play = (
        4 if eff_format == "credit4" else {"bo3": 3, "bo5": 5, "bo7": 7}[eff_format]
    )

    eff_server, b15_ver_set = _chart_pool_versions(server, SERVER_B15_VERSIONS)
    diff_set = (
        {d.lower() for d in difficulties}
        if difficulties
        else {"expert", "master", "remaster"}
    )

    pred_a, u_skill_a = _get_player_skill_context(rec, player_a_b50)
    pred_b, u_skill_b = _get_player_skill_context(rec, player_b_b50)
    played_a = build_played_lookup(
        rec, raw_played=player_a_history, raw_b50=player_a_b50
    )
    played_b = build_played_lookup(
        rec, raw_played=player_b_history, raw_b50=player_b_b50
    )

    sum_a = _summarize_player_quick(rec, player_a_b50, player_a_name)
    sum_b = _summarize_player_quick(rec, player_b_b50, player_b_name)

    if level_min is None or level_max is None:
        meds = [
            m
            for m in (sum_a.get("medianLevel"), sum_b.get("medianLevel"))
            if m is not None
        ]
        center = float(np.mean(meds)) if meds else 13.3
        eff_lv_min = (
            level_min if level_min is not None else round(max(7.0, center - 0.6), 1)
        )
        eff_lv_max = (
            level_max if level_max is not None else round(min(15.0, center + 0.7), 1)
        )
    else:
        eff_lv_min = min(level_min, level_max)
        eff_lv_max = max(level_min, level_max)

    candidates: list[dict[str, Any]] = []
    for c in rec.charts:
        if _is_blacklisted_for_random(c):
            continue
        if eff_server != "all" and c["serverIds"] and eff_server not in c["serverIds"]:
            continue
        if c["difficulty"] not in diff_set:
            continue
        lv = c["internalLevelValue"]
        if lv < eff_lv_min - 1e-6 or lv > eff_lv_max + 1e-6:
            continue
        cpool = "b15" if c["version"] in b15_ver_set else "b35"
        if pool_filter == "b15" and cpool != "b15":
            continue
        if pool_filter == "b35" and cpool != "b35":
            continue
        candidates.append(c)

    if len(candidates) < pool_size:
        raise ValueError(
            f"Chỉ có {len(candidates)} chart khớp khoảng Lv {eff_lv_min:.1f}–{eff_lv_max:.1f}, "
            f"không đủ để tạo Pool {pool_size} bài. Vui lòng mở rộng khoảng Level hoặc Độ khó."
        )

    cand_idxs = np.array([c["idx"] for c in candidates], dtype=np.int32)
    sim_a = (
        (rec.F_skill[cand_idxs] @ u_skill_a).astype(np.float32)
        if u_skill_a is not None
        else np.random.uniform(0.3, 0.7, len(candidates)).astype(np.float32)
    )
    sim_b = (
        (rec.F_skill[cand_idxs] @ u_skill_b).astype(np.float32)
        if u_skill_b is not None
        else np.random.uniform(0.3, 0.7, len(candidates)).astype(np.float32)
    )

    # Familiarity threshold for A/B lean slots:
    # >= 97.0% (Rank S+) = 1.0, any played chart (< 97%) = 0.75, unplayed = 0.0.
    # Deliberately NO extra bonus for top B50 100.5%+ farm charts so the pool stays
    # genuinely random and doesn't repeat the same comfort charts.
    def _fam_score(played_map: dict[str, dict[str, Any]], sid: str) -> float:
        info = played_map.get(sid)
        if not info:
            return 0.0
        return 1.0 if float(info.get("achievementRate") or 0.0) >= 97.0 else 0.75

    in_pa = np.array(
        [1.0 if c["sheetId"] in played_a else 0.0 for c in candidates], dtype=np.float32
    )
    in_pb = np.array(
        [1.0 if c["sheetId"] in played_b else 0.0 for c in candidates], dtype=np.float32
    )
    fam_a_arr = np.array(
        [_fam_score(played_a, c["sheetId"]) for c in candidates], dtype=np.float32
    )
    fam_b_arr = np.array(
        [_fam_score(played_b, c["sheetId"]) for c in candidates], dtype=np.float32
    )

    # Exact 1/4 A + 1/4 B + 1/2 Overlap composition
    n_a = max(1, round(pool_size / 4))
    n_b = max(1, round(pool_size / 4))
    n_overlap = max(1, pool_size - n_a - n_b)
    slot_roles = _interleave_roles(n_a, n_b, n_overlap)

    used_songs: set[str] = set()
    selected: list[dict[str, Any]] = []

    for slot_idx, role in enumerate(slot_roles, start=1):
        avail_pos = [
            i for i, c in enumerate(candidates) if c["songId"] not in used_songs
        ]
        if not avail_pos:
            break
        avail_cands = [candidates[i] for i in avail_pos]
        sa = sim_a[avail_pos]
        sb = sim_b[avail_pos]
        pa = in_pa[avail_pos]
        pb = in_pb[avail_pos]
        fa = fam_a_arr[avail_pos]
        fb = fam_b_arr[avail_pos]

        if role == "player_a":
            # 1/4 Nghiêng A: ngưỡng >=97% hoặc đã từng chơi (không thiên vị quá mức vào top B50)
            scores = 0.45 * fa + 0.35 * sa - 0.15 * sb
            lean_label = f"Nghiêng {player_a_name}"
            temp = 1.6
            top_k_n = min(100, len(avail_cands))
        elif role == "player_b":
            # 1/4 Nghiêng B: ngưỡng >=97% hoặc đã từng chơi (không thiên vị quá mức vào top B50)
            scores = 0.45 * fb + 0.35 * sb - 0.15 * sa
            lean_label = f"Nghiêng {player_b_name}"
            temp = 1.6
            top_k_n = min(100, len(avail_cands))
        else:
            # 1/2 Giao thoa A & B: cân bằng giữa 2 người, giữ độ random rộng
            both_played = pa * pb
            neither_played = (1.0 - pa) * (1.0 - pb)
            scores = (
                0.45 * np.minimum(sa, sb)
                + 0.25 * (1.0 - np.abs(sa - sb))
                + 0.15 * both_played
                + 0.10 * neither_played
            )
            lean_label = "Giao thoa A & B"
            temp = 1.8
            top_k_n = min(120, len(avail_cands))

        top_local = np.argpartition(scores, -top_k_n)[-top_k_n:]
        chosen = _weighted_sample_one(
            [avail_cands[i] for i in top_local], scores[top_local], temperature=temp
        )
        used_songs.add(chosen["songId"])

        sid = chosen["sheetId"]
        pa_info = played_a.get(sid)
        pb_info = played_b.get(sid)
        pa_pred = (
            round(
                float(
                    np.clip(
                        pred_a(chosen["internalLevelValue"])
                        + 0.4 * chosen["scoreability"],
                        80.0,
                        100.85,
                    )
                ),
                2,
            )
            if pred_a
            else None
        )
        pb_pred = (
            round(
                float(
                    np.clip(
                        pred_b(chosen["internalLevelValue"])
                        + 0.4 * chosen["scoreability"],
                        80.0,
                        100.85,
                    )
                ),
                2,
            )
            if pred_b
            else None
        )

        selected.append(
            {
                "slot": slot_idx,
                "lean": role,
                "leanLabel": lean_label,
                "sheetId": sid,
                "songId": chosen["songId"],
                "title": chosen["title"],
                "artist": chosen["artist"],
                "type": chosen["type"],
                "difficulty": chosen["difficulty"],
                "level": chosen["level"],
                "internalLevelValue": chosen["internalLevelValue"],
                "bpm": chosen["bpm"],
                "version": chosen["version"],
                "noteDesigner": chosen["noteDesigner"],
                "noteCounts": chosen["noteCounts"],
                "coverUrl": chosen["coverUrl"],
                "tags": chosen["tags"],
                "pool": "b15" if chosen["version"] in b15_ver_set else "b35",
                "playerA": {
                    "pb": pa_info["achievementRate"] if pa_info else None,
                    "fc": pa_info.get("fc") if pa_info else None,
                    "predictedAch": pa_pred,
                },
                "playerB": {
                    "pb": pb_info["achievementRate"] if pb_info else None,
                    "fc": pb_info.get("fc") if pb_info else None,
                    "predictedAch": pb_pred,
                },
            }
        )

    draft_steps = build_draft_sequence(
        pool_size=len(selected), match_format=eff_format, first_player=first_player
    )

    now_utc = datetime.now(UTC)
    now_jst = now_utc.astimezone(JST_TZ).replace(second=0, microsecond=0)

    return {
        "poolSize": len(selected),
        "matchFormat": eff_format,
        "tracksToPlay": tracks_to_play,
        "hasTiebreaker": has_tiebreaker,
        "bestOf": tracks_to_play,
        "firstPlayer": first_player,
        "composition": {
            "playerA": n_a,
            "playerB": n_b,
            "overlap": n_overlap,
        },
        "poolGeneratedAtTs": int(now_jst.timestamp()),
        "poolGeneratedAtJst": now_jst.strftime("%Y/%m/%d %H:%M"),
        "poolGeneratedAtUtc": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "levelRangeUsed": [eff_lv_min, eff_lv_max],
        "eligibleCatalogCount": len(candidates),
        "playerA": sum_a,
        "playerB": sum_b,
        "draftSequence": draft_steps,
        "pool": selected,
    }


def _match_player_scores_to_sheets(
    rec: MaimaiRecommenderV2,
    sheet_ids: list[str],
    recent_records: list[dict[str, Any]],
    all_records: list[dict[str, Any]],
    source_mode: str = "first_after_pool",
    pool_generated_at_ts: float | None = None,
    pool_generated_at_jst: str = "",
) -> dict[str, dict[str, Any]]:
    """
    Match SEGA /record/ & PB scores onto tournament picked sheetIds.
    When `source_mode == "first_after_pool"` (Anti-Grind):
      Filters recent_records to plays with timestamp >= cutoff_ts (pool generation time in JST)
      and selects the CHRONOLOGICALLY FIRST attempt (last in newest-first list).
    """
    cutoff_ts: float | None = None
    if pool_generated_at_jst.strip():
        cutoff_ts = parse_play_date_jst_to_ts(pool_generated_at_jst)
    if cutoff_ts is None and pool_generated_at_ts is not None:
        cutoff_ts = float(pool_generated_at_ts)

    def _sheet_id_for_record(r: dict[str, Any]) -> str | None:
        title = str(r.get("title", ""))
        tp = str(r.get("type", "dx")).lower()
        df = str(r.get("difficulty", "master")).lower()
        cidx = rec.key_to_idx.get(f"{title}|{tp}|{df}")
        if cidx is None:
            return None
        return rec.charts[cidx]["sheetId"]

    # Group recent plays per sheetId (preserving newest -> oldest order)
    recent_lists: dict[str, list[dict[str, Any]]] = {}
    for r in recent_records:
        sid = _sheet_id_for_record(r)
        if sid is not None:
            recent_lists.setdefault(sid, []).append(r)

    best_map: dict[str, dict[str, Any]] = {}
    for r in all_records:
        sid = _sheet_id_for_record(r)
        if sid is None:
            continue
        if sid not in best_map or float(r.get("achievementRate", 0)) > float(
            best_map[sid].get("achievementRate", 0)
        ):
            best_map[sid] = r

    matched: dict[str, dict[str, Any]] = {}
    for sid in sheet_ids:
        r_list = recent_lists.get(sid, [])
        best_hit = best_map.get(sid)
        chosen = None
        src = "not_found"
        attempts_after_pool = 0
        ignored_retakes = 0

        if source_mode == "first_after_pool":
            if cutoff_ts is not None:
                valid = []
                for r in r_list:
                    r_ts = r.get("playTimestamp")
                    if r_ts is None:
                        r_ts = parse_play_date_jst_to_ts(r.get("playDate", ""))
                    if r_ts is not None and r_ts >= cutoff_ts:
                        valid.append(r)
                attempts_after_pool = len(valid)
                if valid:
                    # /record/ is newest -> oldest, so valid[-1] is the FIRST attempt after pool generation!
                    chosen = valid[-1]
                    src = "first_after_pool"
                    ignored_retakes = max(0, len(valid) - 1)
                else:
                    src = "no_play_after_pool"
            else:
                # No cutoff timestamp provided -> earliest in recent_lists
                if r_list:
                    chosen = r_list[-1]
                    src = "first_after_pool"
                    attempts_after_pool = len(r_list)
                    ignored_retakes = max(0, len(r_list) - 1)
                else:
                    src = "no_play_after_pool"
        elif source_mode == "recent_only":
            if r_list:
                chosen, src = r_list[0], "recent_live"
        elif source_mode == "best_only":
            if best_hit:
                chosen, src = best_hit, "personal_best"
        else:  # recent_then_best
            if r_list:
                chosen, src = r_list[0], "recent_live"
            elif best_hit:
                chosen, src = best_hit, "personal_best"

        if chosen:
            ach = float(chosen.get("achievementRate", 0.0))
            matched[sid] = {
                "found": True,
                "source": src,
                "achievementRate": round(ach, 4),
                "rank": ach_to_rank_label(ach),
                "dxScore": chosen.get("dxScore"),
                "dxScoreMax": chosen.get("dxScoreMax"),
                "playDate": chosen.get("playDate", ""),
                "fc": chosen.get("fc"),
                "attemptsAfterPool": attempts_after_pool,
                "ignoredRetakes": ignored_retakes,
            }
        else:
            matched[sid] = {
                "found": False,
                "source": src,
                "achievementRate": None,
                "attemptsAfterPool": attempts_after_pool,
                "ignoredRetakes": 0,
            }
    return matched


def check_tournament_scores_sega(
    rec: MaimaiRecommenderV2,
    sheet_ids: list[str],
    player_a_auth: dict[str, Any] | None = None,
    player_b_auth: dict[str, Any] | None = None,
    source_mode: str = "first_after_pool",
    pool_generated_at_ts: float | None = None,
    pool_generated_at_jst: str = "",
) -> dict[str, Any]:
    errors: dict[str, str] = {}
    res_a: dict[str, dict[str, Any]] = {}
    res_b: dict[str, dict[str, Any]] = {}
    meta_a: dict[str, Any] = {"live": False, "sessionId": None}
    meta_b: dict[str, Any] = {"live": False, "sessionId": None}

    for key, auth, target_res, target_meta in [
        ("playerA", player_a_auth, res_a, meta_a),
        ("playerB", player_b_auth, res_b, meta_b),
    ]:
        if not auth:
            continue
        has_any = any(
            auth.get(k)
            for k in ("sessionId", "clal", "userId", "rawCookie", "segaId", "cacheKey")
        )
        if not has_any:
            continue
        try:
            fetched = fetch_recent_plays_live(
                session_id=auth.get("sessionId") or "",
                server=auth.get("server") or "intl",
                clal=auth.get("clal") or "",
                user_id=auth.get("userId") or "",
                raw_cookie=auth.get("rawCookie") or "",
                sega_id=auth.get("segaId") or "",
                password=auth.get("password") or "",
                aime_idx=int(auth.get("aimeIdx") or 0),
                cache_key=auth.get("cacheKey") or "",
            )
            target_meta["live"] = fetched.get("live", False)
            target_meta["sessionId"] = fetched.get("sessionId")
            target_meta["recentCount"] = len(fetched.get("recentRecords") or [])
            matched = _match_player_scores_to_sheets(
                rec,
                sheet_ids,
                fetched.get("recentRecords") or [],
                fetched.get("allRecords") or [],
                source_mode=source_mode,
                pool_generated_at_ts=pool_generated_at_ts,
                pool_generated_at_jst=pool_generated_at_jst,
            )
            target_res.update(matched)
        except SegaFetchError as e:
            errors[key] = str(e)

    return {
        "playerA": res_a,
        "playerB": res_b,
        "metaA": meta_a,
        "metaB": meta_b,
        "errors": errors,
    }
