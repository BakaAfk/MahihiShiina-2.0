"""
Local Disk Cache & In-Memory Session Store for SEGA maimai DX NET
=================================================================
1. Disk Cache (`artifacts/sega_cache/<key>.json`):
   - Stores ONLY public score/profile data (NEVER passwords, NEVER cookies!).
   - Enables instant (<5ms) reloads and fast 1-request incremental sync via /record/.
2. In-Memory Session Store (`SEGA_SESSIONS`):
   - Keeps active cookies in RAM only (30-min TTL) so players can run
     incremental syncs or check Tournament Mode live match results without
     re-entering credentials every round.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
ARTIFACTS_DIR = Path(os.getenv("MAIMAI_ARTIFACTS_DIR") or (ROOT / "data" / "maimai"))
CACHE_DIR = ARTIFACTS_DIR / "sega_cache"
CACHE_DIR.mkdir(parents=True, exist_ok=True)

SESSION_TTL_SECONDS = 1800  # 30 minutes in RAM only
_SESSIONS: dict[str, dict[str, Any]] = {}


def make_cache_key(server: str, identifier: str) -> str:
    """Stable anonymized cache filename derived from (server, segaId or userId or playerName)."""
    norm = f"{server.strip().lower()}::{identifier.strip().lower()}"
    digest = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]
    return f"{server.strip().lower()}_{digest}"


def _cache_path(cache_key: str) -> Path:
    safe = "".join(ch for ch in cache_key if ch.isalnum() or ch in ("_", "-"))
    return CACHE_DIR / f"{safe}.json"


def load_cache(cache_key: str) -> dict[str, Any] | None:
    p = _cache_path(cache_key)
    if not p.exists():
        return None
    try:
        with open(p, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def save_cache(cache_key: str, payload: dict[str, Any]) -> dict[str, Any]:
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    data = {
        **payload,
        "cacheKey": cache_key,
        "cachedAt": now_iso,
        "cachedAtTs": time.time(),
    }
    p = _cache_path(cache_key)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    return data


def make_play_signature(rec: dict[str, Any]) -> str:
    """Unique fingerprint for a playlog entry in /record/ used as cache watermark."""
    return "|".join(
        [
            str(rec.get("playDate") or "").strip(),
            str(rec.get("title") or "").strip(),
            str(rec.get("type") or "dx").strip().lower(),
            str(rec.get("difficulty") or "master").strip().lower(),
            f"{float(rec.get('achievementRate') or 0.0):.4f}",
        ]
    )


def extract_new_plays_until_watermark(
    fetched_recent: list[dict[str, Any]],
    watermark_sig: str | None,
    watermark_date: str | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """
    Scan newest-first /record/ entries and STOP immediately when we encounter
    the latest play stored in the previous cache (watermark).
    Returns (new_plays_newest_first, hit_watermark).
    """
    if not watermark_sig and not watermark_date:
        return list(fetched_recent), False

    new_plays: list[dict[str, Any]] = []
    hit_watermark = False
    for r in fetched_recent:
        sig = make_play_signature(r)
        if watermark_sig and sig == watermark_sig:
            hit_watermark = True
            break
        r_date = str(r.get("playDate") or "").strip()
        if watermark_date and r_date and r_date < watermark_date:
            hit_watermark = True
            break
        new_plays.append(r)

    return new_plays, hit_watermark


def prepend_recent_history(
    new_plays: list[dict[str, Any]],
    old_recent: list[dict[str, Any]],
    max_len: int = 200,
) -> list[dict[str, Any]]:
    """Prepend newly discovered plays above old cached recent plays (deduped by signature)."""
    seen: set[str] = set()
    combined: list[dict[str, Any]] = []
    for r in (*new_plays, *old_recent):
        sig = make_play_signature(r)
        if sig in seen:
            continue
        seen.add(sig)
        combined.append(r)
        if len(combined) >= max_len:
            break
    return combined


def list_cached_profiles() -> list[dict[str, Any]]:
    """Return lightweight metadata for all locally cached SEGA profiles."""
    out = []
    for p in sorted(
        CACHE_DIR.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True
    ):
        try:
            with open(p, "r", encoding="utf-8") as f:
                d = json.load(f)
            prof = d.get("profile") or {}
            out.append(
                {
                    "cacheKey": d.get("cacheKey", p.stem),
                    "server": d.get("server", "intl"),
                    "playerName": prof.get("playerName") or "maimai Player",
                    "displayedRating": prof.get("displayedRating"),
                    "b50Count": len(d.get("b50Records") or []),
                    "allCount": len(d.get("allRecords") or []),
                    "recentCount": len(d.get("recentRecords") or []),
                    "latestPlayDate": d.get("latestPlayDate", ""),
                    "cachedAt": d.get("cachedAt", ""),
                    "fullSyncAt": d.get("fullSyncAt", ""),
                }
            )
        except Exception:
            continue
    return out


def delete_cache(cache_key: str) -> bool:
    p = _cache_path(cache_key)
    if p.exists():
        p.unlink()
        return True
    return False


def merge_records(
    existing: list[dict[str, Any]], incoming: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """
    Merge incoming scores (e.g. from /record/ recent 50 plays) into cached allRecords,
    keeping highest achievementRate and best FC/FS badge per (title, type, difficulty).
    """
    fc_rank = {None: 0, "FC": 1, "FC+": 2, "AP": 3, "AP+": 4}
    fs_rank = {None: 0, "FS": 1, "FS+": 2, "FDX": 3, "FDX+": 4}

    def record_key(record: dict[str, Any]) -> str:
        return f"{record.get('title', '')}|{record.get('type', 'dx')}|{record.get('difficulty', 'master')}"

    by_key = {record_key(record): dict(record) for record in existing}
    for record in incoming:
        key = record_key(record)
        best = by_key.get(key)
        if best is None:
            by_key[key] = dict(record)
            continue

        if float(record.get("achievementRate", 0)) > float(
            best.get("achievementRate", 0)
        ):
            best["achievementRate"] = record["achievementRate"]
        for badge, ranks in (("fc", fc_rank), ("fs", fs_rank)):
            if ranks.get(record.get(badge), 0) > ranks.get(best.get(badge), 0):
                best[badge] = record.get(badge)
        if record.get("dxScore") is not None and (
            best.get("dxScore") is None or int(record["dxScore"]) > int(best["dxScore"])
        ):
            best["dxScore"] = record["dxScore"]
            best["dxScoreMax"] = record.get("dxScoreMax")
    return list(by_key.values())


# ── In-memory ephemeral session store (RAM only, 30-min TTL) ──────────────────
def _prune_sessions():
    now = time.time()
    expired = [
        k for k, v in _SESSIONS.items() if now - v["createdAt"] > SESSION_TTL_SECONDS
    ]
    for k in expired:
        _SESSIONS.pop(k, None)


def create_session(
    server: str, cookies: dict[str, str], cache_key: str, player_name: str = ""
) -> str:
    _prune_sessions()
    sid = secrets.token_urlsafe(18)
    _SESSIONS[sid] = {
        "server": server,
        "cookies": dict(cookies),
        "cacheKey": cache_key,
        "playerName": player_name,
        "createdAt": time.time(),
    }
    return sid


def get_session(session_id: str) -> dict[str, Any] | None:
    _prune_sessions()
    s = _SESSIONS.get(session_id)
    if not s:
        return None
    s["createdAt"] = time.time()  # sliding TTL
    return s
