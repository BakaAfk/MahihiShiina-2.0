"""aiohttp routes for maimai DX B50 Hub V2 mounted under /maimai.

All ML inference and SEGA network calls run off the event loop via
``asyncio.to_thread`` so the Discord bot gateway is never blocked.
The recommender engine is lazily loaded on first /maimai/api/* request so
bot startup stays fast and uses zero extra RAM when /maimai is idle.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import threading
import time
from typing import Any

from aiohttp import web

ROOT = Path(__file__).resolve().parents[2]
STATIC_MAIMAI_DIR = Path(__file__).resolve().parents[1] / "static" / "maimai"
ARTIFACTS_DIR = Path(os.getenv("MAIMAI_ARTIFACTS_DIR") or (ROOT / "data" / "maimai"))
DEMO_B50_PATH = ARTIFACTS_DIR / "demo_b50.json"

REQUIRED_ARTIFACTS = ("catalog.json", "ease_B.npy", "model_arrays.npz")
MAX_UPLOAD_BYTES = 5 * 1024 * 1024  # 5 MB safety limit for uploaded JSON

_recommender: Any = None
_rec_lock = threading.Lock()


class MaimaiUnavailableError(RuntimeError):
    """Raised when required artifacts or dependencies are missing."""


def _shared_sega_cache_enabled() -> bool:
    return os.getenv("MAIMAI_SHARED_SEGA_CACHE", "").strip().lower() in ("1", "true", "yes", "on")


def _get_recommender():
    global _recommender
    if _recommender is not None:
        return _recommender

    with _rec_lock:
        if _recommender is not None:
            return _recommender

        missing = [name for name in REQUIRED_ARTIFACTS if not (ARTIFACTS_DIR / name).exists()]
        if missing:
            raise MaimaiUnavailableError(
                f"Chưa tìm thấy file artifacts trong `{ARTIFACTS_DIR.name}`: {', '.join(missing)}. "
                "Hãy upload đủ catalog.json, ease_B.npy và model_arrays.npz vào thư mục data/maimai/."
            )

        try:
            from dashboard.maimai.recommender import MaimaiRecommenderV2
        except ModuleNotFoundError as exc:
            raise MaimaiUnavailableError(
                f"Thiếu thư viện Python cho maimai B50 Hub ({exc.name}). Hãy cài đặt requirements.txt."
            ) from exc

        _recommender = MaimaiRecommenderV2(artifacts_dir=ARTIFACTS_DIR)
        return _recommender


def _clamp_int(value: Any, default: int, lo: int, hi: int) -> int:
    try:
        v = int(value)
    except (TypeError, ValueError):
        v = default
    return max(lo, min(hi, v))


def _opt_float(value: Any, default: float | None = None) -> float | None:
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _opt_int(value: Any, default: int | None = None) -> int | None:
    if value is None or value == "":
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def _as_str_list(value: Any) -> list[str] | None:
    if value is None:
        return None
    if isinstance(value, list):
        return [str(x) for x in value]
    return None


async def _read_json_body(request: web.Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except Exception as exc:
        raise web.HTTPBadRequest(
            text=json.dumps({"detail": f"JSON body không hợp lệ: {exc}"}, ensure_ascii=False),
            content_type="application/json",
        )
    if not isinstance(body, dict):
        raise web.HTTPBadRequest(
            text=json.dumps({"detail": "JSON body phải là object."}, ensure_ascii=False),
            content_type="application/json",
        )
    return body


def _json_error(detail: str, status: int = 400) -> web.Response:
    return web.json_response({"detail": detail}, status=status)


# ── Page & Static Handlers ────────────────────────────────────────────────────
async def handle_maimai_index(request: web.Request) -> web.StreamResponse:
    index_path = STATIC_MAIMAI_DIR / "index.html"
    if not index_path.exists():
        return _json_error("Frontend maimai chưa được cài đặt.", status=404)
    return web.FileResponse(index_path)


# ── Core & Meta Endpoints ─────────────────────────────────────────────────────
async def handle_health(request: web.Request) -> web.Response:
    try:
        rec = await asyncio.to_thread(_get_recommender)
    except MaimaiUnavailableError as exc:
        return _json_error(str(exc), status=503)
    return web.json_response(
        {
            "status": "ok",
            "charts": rec.n_charts,
            "historicalCharts": rec.n_hist,
            "coldStartCharts": rec.n_charts - rec.n_hist,
        }
    )


async def handle_meta(request: web.Request) -> web.Response:
    def _build() -> dict[str, Any]:
        rec = _get_recommender()
        from dashboard.maimai.roulette import DAN_PRESETS, DAN_THEMES
        from dashboard.maimai.sega_cache import list_cached_profiles

        categories = sorted(set(c["category"] for c in rec.charts if c.get("category")))
        cached_profiles = list_cached_profiles() if _shared_sega_cache_enabled() else []
        return {
            "updatedAt": rec.catalog.get("updatedAt", ""),
            "servers": rec.servers,
            "versions": rec.versions[-12:],
            "allVersions": [v["version"] for v in reversed(rec.versions)],
            "categories": categories,
            "tagGroups": rec.tag_groups,
            "tags": rec.tags,
            "danPresets": DAN_PRESETS,
            "danThemes": [{"id": k, "label": v["label"]} for k, v in DAN_THEMES.items()],
            "cachedSegaProfiles": cached_profiles,
            "sharedCacheDisabled": not _shared_sega_cache_enabled(),
            "modelReport": rec.model_report,
            "hasDemo": DEMO_B50_PATH.exists(),
        }

    try:
        payload = await asyncio.to_thread(_build)
    except MaimaiUnavailableError as exc:
        return _json_error(str(exc), status=503)
    return web.json_response(payload, headers={"Cache-Control": "public, max-age=60"})


# ── Recommender V2 Endpoints ──────────────────────────────────────────────────
async def handle_recommend(request: web.Request) -> web.Response:
    body = await _read_json_body(request)
    if "b50" not in body:
        return _json_error("Thiếu trường 'b50' trong request.", status=400)

    def _run() -> dict[str, Any]:
        rec = _get_recommender()
        t0 = time.perf_counter()
        result = rec.recommend(
            raw_b50=body.get("b50"),
            server=str(body.get("server") or "auto"),
            pool=str(body.get("pool") or "all"),
            mode=str(body.get("mode") or "balanced"),
            difficulties=_as_str_list(body.get("difficulties")),
            level_min=_opt_float(body.get("levelMin")),
            level_max=_opt_float(body.get("levelMax")),
            include_tags=_as_str_list(body.get("includeTags")),
            exclude_tags=_as_str_list(body.get("excludeTags")),
            search=str(body.get("search") or ""),
            only_positive_delta=_as_bool(body.get("onlyPositiveDelta"), False),
            top_k=_clamp_int(body.get("topK"), 60, 5, 200),
        )
        result["latencyMs"] = round((time.perf_counter() - t0) * 1000, 1)
        return result

    try:
        result = await asyncio.to_thread(_run)
    except MaimaiUnavailableError as exc:
        return _json_error(str(exc), status=503)
    except ValueError as exc:
        return _json_error(str(exc), status=400)
    return web.json_response(result)


async def handle_recommend_upload(request: web.Request) -> web.Response:
    raw_bytes = b""
    if request.content_type and request.content_type.startswith("multipart/"):
        reader = await request.multipart()
        while True:
            field = await reader.next()
            if field is None:
                break
            if field.name == "file":
                chunks = []
                total = 0
                while True:
                    chunk = await field.read_chunk(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_UPLOAD_BYTES:
                        return _json_error("File JSON vượt quá giới hạn 5 MB.", status=413)
                    chunks.append(chunk)
                raw_bytes = b"".join(chunks)
                break
    else:
        raw_bytes = await request.read()
        if len(raw_bytes) > MAX_UPLOAD_BYTES:
            return _json_error("File JSON vượt quá giới hạn 5 MB.", status=413)

    if not raw_bytes:
        return _json_error("Không tìm thấy file JSON được tải lên.", status=400)

    try:
        raw_b50 = json.loads(raw_bytes.decode("utf-8"))
    except Exception as exc:
        return _json_error(f"File JSON không hợp lệ: {exc}", status=400)

    q = request.query
    server = str(q.get("server") or "auto")
    pool = str(q.get("pool") or "all")
    mode = str(q.get("mode") or "balanced")
    top_k = _clamp_int(q.get("topK"), 60, 5, 200)

    def _run() -> dict[str, Any]:
        rec = _get_recommender()
        t0 = time.perf_counter()
        result = rec.recommend(raw_b50=raw_b50, server=server, pool=pool, mode=mode, top_k=top_k)
        result["latencyMs"] = round((time.perf_counter() - t0) * 1000, 1)
        return result

    try:
        result = await asyncio.to_thread(_run)
    except MaimaiUnavailableError as exc:
        return _json_error(str(exc), status=503)
    except ValueError as exc:
        return _json_error(str(exc), status=400)
    return web.json_response(result)


async def handle_demo(request: web.Request) -> web.Response:
    if not DEMO_B50_PATH.exists():
        return _json_error("Không tìm thấy file demo B50.", status=404)

    q = request.query
    server = str(q.get("server") or "auto")
    pool = str(q.get("pool") or "all")
    mode = str(q.get("mode") or "balanced")
    only_pos = _as_bool(q.get("onlyPositiveDelta"), False)
    top_k = _clamp_int(q.get("topK"), 60, 5, 200)

    def _run() -> dict[str, Any]:
        with open(DEMO_B50_PATH, "r", encoding="utf-8") as f:
            raw_b50 = json.load(f)
        rec = _get_recommender()
        t0 = time.perf_counter()
        result = rec.recommend(
            raw_b50=raw_b50,
            server=server,
            pool=pool,
            mode=mode,
            only_positive_delta=only_pos,
            top_k=top_k,
        )
        result["latencyMs"] = round((time.perf_counter() - t0) * 1000, 1)
        result["rawB50"] = raw_b50
        return result

    try:
        result = await asyncio.to_thread(_run)
    except MaimaiUnavailableError as exc:
        return _json_error(str(exc), status=503)
    except ValueError as exc:
        return _json_error(str(exc), status=400)
    return web.json_response(result)


async def handle_chart_detail(request: web.Request) -> web.Response:
    sheet_id = request.match_info.get("sheet_id", "")

    def _run():
        rec = _get_recommender()
        return rec.get_chart_detail(sheet_id)

    try:
        detail = await asyncio.to_thread(_run)
    except MaimaiUnavailableError as exc:
        return _json_error(str(exc), status=503)

    if detail is None:
        return _json_error("Không tìm thấy chart.", status=404)
    return web.json_response(detail)


# ── Roulette & Dan Simulator Endpoints ────────────────────────────────────────
async def handle_roulette_spin(request: web.Request) -> web.Response:
    body = await _read_json_body(request)

    def _run() -> dict[str, Any]:
        rec = _get_recommender()
        from dashboard.maimai.roulette import spin_roulette

        return spin_roulette(
            rec=rec,
            count=_clamp_int(body.get("count"), 4, 1, 12),
            server=str(body.get("server") or "intl"),
            pool=str(body.get("pool") or "all"),
            difficulties=_as_str_list(body.get("difficulties")),
            chart_types=_as_str_list(body.get("chartTypes")),
            level_min=_opt_float(body.get("levelMin"), 11.0) or 11.0,
            level_max=_opt_float(body.get("levelMax"), 14.5) or 14.5,
            bpm_min=_opt_float(body.get("bpmMin")),
            bpm_max=_opt_float(body.get("bpmMax")),
            version=str(body.get("version") or "") or None,
            category=str(body.get("category") or "") or None,
            include_tags=_as_str_list(body.get("includeTags")),
            exclude_tags=_as_str_list(body.get("excludeTags")),
            play_status=str(body.get("playStatus") or "all"),
            no_duplicate_song=_as_bool(body.get("noDuplicateSong"), True),
            weighted_by_skillset=_as_bool(body.get("weightedBySkillset"), False),
            locked_sheet_ids=_as_str_list(body.get("lockedSheetIds")),
            raw_b50=body.get("b50"),
            raw_played=body.get("playedHistory"),
        )

    try:
        result = await asyncio.to_thread(_run)
    except MaimaiUnavailableError as exc:
        return _json_error(str(exc), status=503)
    except ValueError as exc:
        return _json_error(str(exc), status=400)
    return web.json_response(result)


async def handle_dan_generate(request: web.Request) -> web.Response:
    body = await _read_json_body(request)

    def _run() -> dict[str, Any]:
        rec = _get_recommender()
        from dashboard.maimai.roulette import generate_dan_course

        return generate_dan_course(
            rec=rec,
            preset_id=str(body.get("presetId") or "dan_7"),
            server=str(body.get("server") or "intl"),
            theme=str(body.get("theme") or "any"),
            play_status=str(body.get("playStatus") or "all"),
            custom_lv_start=_opt_float(body.get("customLvStart"), 12.5) or 12.5,
            custom_lv_end=_opt_float(body.get("customLvEnd"), 13.5) or 13.5,
            custom_life=_clamp_int(body.get("customLife"), 50, 1, 999),
            custom_recovery=_clamp_int(body.get("customRecovery"), 10, 0, 999),
            custom_damage_mode=str(body.get("customDamageMode") or "standard"),
            custom_difficulties=_as_str_list(body.get("customDifficulties")),
            raw_b50=body.get("b50"),
            raw_played=body.get("playedHistory"),
        )

    try:
        result = await asyncio.to_thread(_run)
    except MaimaiUnavailableError as exc:
        return _json_error(str(exc), status=503)
    except ValueError as exc:
        return _json_error(str(exc), status=400)
    return web.json_response(result)


# ── Tournament Mode 1v1 Endpoints ─────────────────────────────────────────────
async def handle_tournament_pool(request: web.Request) -> web.Response:
    body = await _read_json_body(request)

    def _run() -> dict[str, Any]:
        rec = _get_recommender()
        from dashboard.maimai.tournament import generate_tournament_pool

        return generate_tournament_pool(
            rec=rec,
            pool_size=_clamp_int(body.get("poolSize"), 8, 8, 16),
            match_format=str(body.get("matchFormat") or "credit4"),
            best_of=_opt_int(body.get("bestOf")),
            first_player=str(body.get("firstPlayer") or "A"),
            server=str(body.get("server") or "intl"),
            pool_filter=str(body.get("poolFilter") or "all"),
            difficulties=_as_str_list(body.get("difficulties")),
            level_min=_opt_float(body.get("levelMin")),
            level_max=_opt_float(body.get("levelMax")),
            player_a_name=str(body.get("playerAName") or "Player A"),
            player_b_name=str(body.get("playerBName") or "Player B"),
            player_a_b50=body.get("playerAB50"),
            player_b_b50=body.get("playerBB50"),
            player_a_history=body.get("playerAHistory"),
            player_b_history=body.get("playerBHistory"),
        )

    try:
        result = await asyncio.to_thread(_run)
    except MaimaiUnavailableError as exc:
        return _json_error(str(exc), status=503)
    except ValueError as exc:
        return _json_error(str(exc), status=400)
    return web.json_response(result)


async def handle_tournament_check_scores(request: web.Request) -> web.Response:
    body = await _read_json_body(request)
    sheet_ids = _as_str_list(body.get("sheetIds")) or []

    def _run() -> dict[str, Any]:
        rec = _get_recommender()
        from dashboard.maimai.tournament import check_tournament_scores_sega

        return check_tournament_scores_sega(
            rec=rec,
            sheet_ids=sheet_ids,
            player_a_auth=body.get("playerAAuth"),
            player_b_auth=body.get("playerBAuth"),
            source_mode=str(body.get("sourceMode") or "first_after_pool"),
            pool_generated_at_ts=_opt_float(body.get("poolGeneratedAtTs")),
            pool_generated_at_jst=str(body.get("poolGeneratedAtJst") or ""),
        )

    try:
        result = await asyncio.to_thread(_run)
    except MaimaiUnavailableError as exc:
        return _json_error(str(exc), status=503)
    except ValueError as exc:
        return _json_error(str(exc), status=400)
    return web.json_response(result)


# ── Skillset Trainer Endpoints ────────────────────────────────────────────────
async def handle_trainer_plan(request: web.Request) -> web.Response:
    body = await _read_json_body(request)

    def _run() -> dict[str, Any]:
        rec = _get_recommender()
        from dashboard.maimai.trainer import build_training_ladder

        return build_training_ladder(
            rec=rec,
            skill_name=str(body.get("skillName") or ""),
            server=str(body.get("server") or "intl"),
            target_level=_opt_float(body.get("targetLevel")),
            prefer_unplayed=_as_bool(body.get("preferUnplayed"), False),
            difficulties=_as_str_list(body.get("difficulties")),
            raw_b50=body.get("b50"),
            raw_played=body.get("playedHistory"),
        )

    try:
        result = await asyncio.to_thread(_run)
    except MaimaiUnavailableError as exc:
        return _json_error(str(exc), status=503)
    except ValueError as exc:
        return _json_error(str(exc), status=400)
    return web.json_response(result)


# ── SEGA Cache & Smart Sync Endpoints ─────────────────────────────────────────
async def handle_sega_cache_list(request: web.Request) -> web.Response:
    if not _shared_sega_cache_enabled():
        return web.json_response({"profiles": [], "sharedCacheDisabled": True})

    def _run() -> list[dict[str, Any]]:
        from dashboard.maimai.sega_cache import list_cached_profiles

        return list_cached_profiles()

    profiles = await asyncio.to_thread(_run)
    return web.json_response({"profiles": profiles, "sharedCacheDisabled": False})


async def handle_sega_cache_delete(request: web.Request) -> web.Response:
    if not _shared_sega_cache_enabled():
        return _json_error("Danh sách cache server dùng chung đang tắt trên web public.", status=403)

    cache_key = request.match_info.get("cache_key", "")

    def _run() -> bool:
        from dashboard.maimai.sega_cache import delete_cache

        return delete_cache(cache_key)

    ok = await asyncio.to_thread(_run)
    if not ok:
        return _json_error("Không tìm thấy cache.", status=404)
    return web.json_response({"deleted": True, "cacheKey": cache_key})


async def handle_sega_fetch(request: web.Request) -> web.Response:
    body = await _read_json_body(request)

    def _run() -> dict[str, Any]:
        try:
            from dashboard.maimai.sega_fetcher import SegaFetchError, fetch_sega_smart
        except ModuleNotFoundError as exc:
            raise MaimaiUnavailableError(
                f"Thiếu thư viện Python để fetch SEGA ({exc.name}). Hãy cài đặt httpx và beautifulsoup4."
            ) from exc

        t0 = time.perf_counter()
        try:
            sega_data = fetch_sega_smart(
                auth_mode=str(body.get("authMode") or "credentials"),
                server=str(body.get("server") or "intl"),
                sega_id=str(body.get("segaId") or ""),
                password=str(body.get("password") or ""),
                aime_idx=_clamp_int(body.get("aimeIdx"), 0, 0, 10),
                clal=str(body.get("clal") or ""),
                user_id=str(body.get("userId") or ""),
                raw_cookie=str(body.get("rawCookie") or ""),
                session_id=str(body.get("sessionId") or ""),
                cache_key=str(body.get("cacheKey") or ""),
                sync_mode=str(body.get("syncMode") or "auto"),
                fetch_all_history=_as_bool(body.get("fetchAllHistory"), True),
            )
        except SegaFetchError as exc:
            raise ValueError(str(exc)) from exc

        rec = _get_recommender()
        b50_records = sega_data.get("b50Records") or []
        all_records = sega_data.get("allRecords") or b50_records
        recent_records = sega_data.get("recentRecords") or []

        parsed_b50, unmatched_b50 = rec.parse_b50_payload(b50_records)
        parsed_all, _ = rec.parse_b50_payload(all_records)

        if not parsed_b50:
            raise ValueError("Đã tải được dữ liệu từ SEGA nhưng không khớp được tên bài hát nào với catalog.")

        rec_result = None
        if _as_bool(body.get("runRecommend"), True):
            rec_result = rec.recommend(
                raw_b50=b50_records,
                server=sega_data.get("server", str(body.get("server") or "intl")),
                pool="all",
                mode="balanced",
                difficulties=["expert", "master", "remaster"],
                top_k=60,
            )
            rec_result["latencyMs"] = round((time.perf_counter() - t0) * 1000, 1)

        return {
            "profile": sega_data.get("profile", {}),
            "server": sega_data.get("server", str(body.get("server") or "intl")),
            "cacheKey": sega_data.get("cacheKey", ""),
            "sessionId": sega_data.get("sessionId"),
            "fromCache": bool(sega_data.get("fromCache")),
            "syncPerformed": sega_data.get("syncPerformed", "full"),
            "newPlaysMerged": int(sega_data.get("newPlaysMerged") or 0),
            "hitWatermark": bool(sega_data.get("hitWatermark")),
            "latestPlayDate": sega_data.get("latestPlayDate", ""),
            "cachedAt": sega_data.get("cachedAt", ""),
            "fullSyncAt": sega_data.get("fullSyncAt", ""),
            "fetchedFullHistory": bool(sega_data.get("fetchedFullHistory")),
            "matchedB50Count": len(parsed_b50),
            "unmatchedB50Count": unmatched_b50,
            "matchedAllHistoryCount": len(parsed_all),
            "recentCount": len(recent_records),
            "rawB50": b50_records,
            "allHistory": all_records,
            "recentRecords": recent_records,
            "recommendation": rec_result,
            "latencyMs": round((time.perf_counter() - t0) * 1000, 1),
        }

    try:
        result = await asyncio.to_thread(_run)
    except MaimaiUnavailableError as exc:
        return _json_error(str(exc), status=503)
    except ValueError as exc:
        return _json_error(str(exc), status=400)
    return web.json_response(result)


def register_maimai_routes(app: web.Application) -> None:
    """Mount maimai DX B50 Hub V2 pages, static assets, and APIs under /maimai."""
    app.router.add_get("/maimai", handle_maimai_index)
    app.router.add_get("/maimai/", handle_maimai_index)

    if STATIC_MAIMAI_DIR.exists():
        app.router.add_static("/maimai/static", STATIC_MAIMAI_DIR, show_index=False)

    app.router.add_get("/maimai/api/health", handle_health)
    app.router.add_get("/maimai/api/meta", handle_meta)
    app.router.add_post("/maimai/api/recommend", handle_recommend)
    app.router.add_post("/maimai/api/recommend/upload", handle_recommend_upload)
    app.router.add_get("/maimai/api/demo", handle_demo)
    app.router.add_get("/maimai/api/chart/{sheet_id}", handle_chart_detail)
    app.router.add_post("/maimai/api/roulette/spin", handle_roulette_spin)
    app.router.add_post("/maimai/api/dan/generate", handle_dan_generate)
    app.router.add_post("/maimai/api/tournament/pool", handle_tournament_pool)
    app.router.add_post("/maimai/api/tournament/check-scores", handle_tournament_check_scores)
    app.router.add_post("/maimai/api/trainer/plan", handle_trainer_plan)
    app.router.add_get("/maimai/api/sega/cache", handle_sega_cache_list)
    app.router.add_delete("/maimai/api/sega/cache/{cache_key}", handle_sega_cache_delete)
    app.router.add_post("/maimai/api/sega/fetch", handle_sega_fetch)
