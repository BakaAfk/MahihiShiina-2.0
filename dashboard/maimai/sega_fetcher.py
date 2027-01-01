"""
SEGA maimai DX NET Data Fetcher (with Smart Disk Cache & Incremental Recent Sync)
=================================================================================
Supports:
  1. Direct SEGA ID Login via official ALL.Net gateway (INTL: maimaidx-eng.com, JP: maimaidx.jp)
  2. Existing Browser Session Cookies (clal / userId / raw Cookie header)
  3. In-Memory Session Reuse (30-min RAM TTL — no need to re-enter password for incremental sync or Tournament checks!)
  4. 3 Sync Modes:
     - `cache_only`  : instant (<5ms) load from local cache (`artifacts/sega_cache/`)
     - `incremental` : fast (~0.8s) fetch of /home/ + /home/ratingTargetMusic/ + /record/ (Recent 50),
                       merged into cached full history so 1,000+ chart players never wait for full re-scrape!
     - `full`        : complete 5-difficulty fetch (/record/musicGenre/search/?genre=99&diff=0..4) + cache save
  5. Live Recent Plays parser (/record/) with playDate, achievementRate, dxScore / dxScoreMax, FC/FS
     for Tournament Mode live match score verification!

Privacy: Passwords and cookies are NEVER written to disk or logged.
"""

from __future__ import annotations

import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from bs4 import BeautifulSoup

from dashboard.maimai.sega_cache import (
    create_session,
    extract_new_plays_until_watermark,
    get_session,
    load_cache,
    make_cache_key,
    make_play_signature,
    merge_records,
    prepend_recent_history,
    save_cache,
)

JST_TZ = timezone(timedelta(hours=9))


def parse_play_date_jst_to_ts(play_date: str) -> float | None:
    """Parse maimai DX NET timestamp ('YYYY/MM/DD HH:MM' in JST) to Unix epoch seconds."""
    s = (play_date or "").strip()
    if not s:
        return None
    for fmt in ("%Y/%m/%d %H:%M", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M:%S"):
        try:
            dt = datetime.strptime(s, fmt).replace(tzinfo=JST_TZ)
            return dt.timestamp()
        except ValueError:
            continue
    return None


SERVER_CONFIG = {
    "intl": {
        "site_id": "maimaidxex",
        "base_url": "https://maimaidx-eng.com/maimai-mobile",
        "back_url": "https://maimai.sega.com/",
        "host": "maimaidx-eng.com",
    },
    "jp": {
        "site_id": "maimaidx",
        "base_url": "https://maimaidx.jp/maimai-mobile",
        "back_url": "https://maimai.sega.jp/",
        "host": "maimaidx.jp",
    },
}

DIFF_NAMES = {0: "basic", 1: "advanced", 2: "expert", 3: "master", 4: "remaster"}
DIFF_CLASS_PATTERNS = [
    ("remaster", "remaster"),
    ("master", "master"),
    ("expert", "expert"),
    ("advanced", "advanced"),
    ("basic", "basic"),
]

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9,ja;q=0.8",
}


class SegaFetchError(Exception):
    """Raised with a user-friendly message when SEGA login or fetching fails."""


def _parse_cookie_string(raw: str) -> dict[str, str]:
    cookies: dict[str, str] = {}
    for part in raw.split(";"):
        part = part.strip()
        if "=" in part:
            k, v = part.split("=", 1)
            k = k.strip()
            v = v.strip()
            if k:
                cookies[k] = v
    return cookies


def _detect_captcha_or_login_block(html: str, url: str) -> str | None:
    low = html.lower()
    if any(k in low for k in ("recaptcha", "hcaptcha", "cf-turnstile", "g-recaptcha")):
        return (
            "SEGA đang yêu cầu xác minh CAPTCHA cho phiên đăng nhập này. "
            "Vui lòng đăng nhập thủ công trên trình duyệt rồi dùng tab 'Session Cookie' hoặc 'Bookmarklet'."
        )
    if "maintenance" in low or "メンテナンス" in html:
        return "maimai DX NET hiện đang bảo trì (maintenance). Vui lòng thử lại sau."
    if "common_auth/login" in url:
        soup = BeautifulSoup(html, "html.parser")
        err_el = soup.select_one(".error_msg, .c_red, .err_msg, p.red")
        if err_el and err_el.get_text(strip=True):
            return f"Đăng nhập SEGA thất bại: {err_el.get_text(strip=True)}"
        return "Đăng nhập SEGA ID thất bại. Kiểm tra lại SEGA ID / Mật khẩu (hoặc tài khoản dùng đăng nhập SNS như Google/X/LINE)."
    return None


def _extract_profile(html: str) -> dict[str, Any]:
    soup = BeautifulSoup(html, "html.parser")
    name_el = soup.select_one(".name_block")
    rating_el = soup.select_one(".rating_block")
    player_name = name_el.get_text(strip=True) if name_el else ""
    rating_txt = rating_el.get_text(strip=True) if rating_el else ""
    rating_num = (
        int(re.sub(r"\D", "", rating_txt)) if re.search(r"\d", rating_txt) else None
    )

    dan_rank = None
    for img in soup.select("img[src*='course_rank']"):
        raw_src = img.get("src")
        src_str = raw_src if isinstance(raw_src, str) else ""
        m = re.search(r"course_rank_(\d+)", src_str)
        if m:
            dan_rank = int(m.group(1))
            break

    return {
        "playerName": player_name,
        "displayedRating": rating_num,
        "courseRankId": dan_rank,
    }


def _detect_chart_type(block: Any) -> str:
    for img in block.find_all("img"):
        src = (img.get("src") or "").lower()
        if "music_dx" in src:
            return "dx"
        if "music_standard" in src:
            return "std"
    cls = " ".join(block.get("class") or []).lower()
    if "std" in cls and "dx" not in cls:
        return "std"
    return "dx"


def _detect_difficulty(block: Any, fallback_diff: str | None = None) -> str:
    inp = block.find("input", {"name": "diff"})
    if inp and inp.get("value") is not None:
        try:
            return DIFF_NAMES.get(int(inp["value"]), fallback_diff or "master")
        except ValueError:
            pass
    cls = " ".join(block.get("class") or []).lower()
    for token, dname in DIFF_CLASS_PATTERNS:
        if (
            f"_{token}_" in cls
            or f"diff_{token}" in cls
            or f"music_{token}" in cls
            or f"playlog_{token}" in cls
        ):
            return dname
    for img in block.find_all("img"):
        src = (img.get("src") or "").lower()
        for token, dname in DIFF_CLASS_PATTERNS:
            if f"diff_{token}" in src or f"btn_{token}" in src:
                return dname
    return fallback_diff or "master"


def _detect_fc_fs(block: Any) -> tuple[str | None, str | None]:
    fc = None
    fs = None
    for img in block.find_all("img"):
        src = (img.get("src") or "").lower()
        if "app" in src and ("icon_app" in src or "playlog_app" in src):
            fc = "AP+"
        elif ("icon_ap" in src or "playlog_ap" in src) and fc != "AP+":
            fc = "AP"
        elif ("icon_fcp" in src or "playlog_fcp" in src) and fc is None:
            fc = "FC+"
        elif ("icon_fc" in src or "playlog_fc" in src) and fc is None:
            fc = "FC"
        if "fdxp" in src:
            fs = "FDX+"
        elif "fdx" in src and fs != "FDX+":
            fs = "FDX"
        elif "fsp" in src and fs is None:
            fs = "FS+"
        elif ("icon_fs" in src or "playlog_fs" in src) and fs is None:
            fs = "FS"
    return fc, fs


def parse_score_blocks(
    html: str, fallback_diff: str | None = None
) -> list[dict[str, Any]]:
    """Parse maimai DX NET score blocks from /home/ratingTargetMusic/ or /record/musicGenre/search/."""
    soup = BeautifulSoup(html, "html.parser")
    results: list[dict[str, Any]] = []

    candidates = soup.select(
        "div.music_basic_score_back, div.music_advanced_score_back, "
        "div.music_expert_score_back, div.music_master_score_back, "
        "div.music_remaster_score_back, div.w_450.m_15.p_r.f_0"
    )
    seen_el = set()
    for block in candidates:
        bid = id(block)
        if bid in seen_el:
            continue
        seen_el.add(bid)

        name_el = block.select_one(".music_name_block")
        if not name_el:
            continue
        title = name_el.get_text(strip=True)
        if not title:
            continue

        ach_pct = None
        for sc in block.select(".music_score_block"):
            m = re.search(r"(\d{1,3}\.\d{1,4})\s*%", sc.get_text(strip=True))
            if m:
                ach_pct = float(m.group(1))
                break
        if ach_pct is None or ach_pct <= 0:
            continue

        chart_type = _detect_chart_type(block)
        if block.parent and not block.select_one(
            "img[src*='music_dx'], img[src*='music_standard']"
        ):
            parent_img = block.parent.select_one(
                "img[src*='music_dx'], img[src*='music_standard']"
            )
            if parent_img:
                raw_src = parent_img.get("src")
                src = (raw_src if isinstance(raw_src, str) else "").lower()
                chart_type = "dx" if "music_dx" in src else "std"

        diff = _detect_difficulty(block, fallback_diff=fallback_diff)
        fc, fs = _detect_fc_fs(block)

        results.append(
            {
                "title": title,
                "type": chart_type,
                "difficulty": diff,
                "achievementRate": ach_pct,
                "fc": fc,
                "fs": fs,
            }
        )

    return results


def parse_recent_playlog(html: str) -> list[dict[str, Any]]:
    """
    Parse /maimai-mobile/record/ (Recent 50 plays).
    Extracts title, type (dx/std), difficulty, achievementRate, dxScore, dxScoreMax, playDate, fc, fs.
    """
    soup = BeautifulSoup(html, "html.parser")
    results: list[dict[str, Any]] = []

    blocks = soup.select("div.p_10.t_l.f_0.v_b")
    for block in blocks:
        # Song title inside .basic_block
        title_el = block.select_one(".basic_block")
        if not title_el:
            continue
        # Remove level span if nested
        title = title_el.get_text(" ", strip=True)
        # Often .basic_block has trailing/leading text; extract direct text or clean
        # In maimai DX NET, the song title is inside div.basic_block.p_5.f_13.break
        exact_title_el = block.select_one(
            "div.basic_block.break, div.m_5.p_5.t_l.f_13.break, .basic_block.f_13"
        )
        if exact_title_el:
            # Strip child spans like playlog level if any
            clone = BeautifulSoup(str(exact_title_el), "html.parser")
            for sp in clone.select("span"):
                sp.decompose()
            title = clone.get_text(strip=True) or title
        if not title:
            continue

        # Achievement % inside .playlog_achievement_txt
        ach_el = block.select_one(".playlog_achievement_txt")
        if not ach_el:
            continue
        m_ach = re.search(r"(\d{1,3}\.\d{1,4})\s*%", ach_el.get_text(strip=True))
        if not m_ach:
            continue
        ach_pct = float(m_ach.group(1))

        # DX Score e.g. "1,842 / 1,920" inside .playlog_score_block
        dx_score = None
        dx_score_max = None
        dx_el = block.select_one(".playlog_score_block, .white.p_r_5.f_15.f_r")
        if dx_el:
            m_dx = re.search(r"([\d,]+)\s*/\s*([\d,]+)", dx_el.get_text(strip=True))
            if m_dx:
                dx_score = int(m_dx.group(1).replace(",", ""))
                dx_score_max = int(m_dx.group(2).replace(",", ""))

        # Play date e.g. "2026/12/08 19:45" (JST on maimai DX NET)
        play_date = ""
        for sp in block.select(".sub_title span, span.v_b"):
            txt = sp.get_text(strip=True)
            if re.search(r"\d{4}/\d{2}/\d{2}", txt):
                play_date = txt
                break

        chart_type = _detect_chart_type(block)
        diff = _detect_difficulty(block)
        fc, fs = _detect_fc_fs(block)

        results.append(
            {
                "title": title,
                "type": chart_type,
                "difficulty": diff,
                "achievementRate": ach_pct,
                "dxScore": dx_score,
                "dxScoreMax": dx_score_max,
                "playDate": play_date,
                "playTimestamp": parse_play_date_jst_to_ts(play_date),
                "fc": fc,
                "fs": fs,
            }
        )

    return results


def _select_aime_if_needed(
    client: httpx.Client, resp: httpx.Response, base_url: str, aime_idx: int
) -> httpx.Response:
    if "aimeList" in str(resp.url) or "aimeList/submit" in resp.text:
        return client.get(
            f"{base_url}/aimeList/submit/?idx={aime_idx}", follow_redirects=True
        )
    return resp


def _login_client_with_credentials(
    client: httpx.Client,
    sega_id: str,
    password: str,
    server: str,
    aime_idx: int,
) -> None:
    cfg = SERVER_CONFIG[server]
    base_url = cfg["base_url"]
    login_url = (
        f"https://lng-tgk-aime-gw.am-all.net/common_auth/login"
        f"?site_id={cfg['site_id']}&redirect_url={base_url}/&back_url={cfg['back_url']}"
    )
    r_init = client.get(login_url)
    err = _detect_captcha_or_login_block(r_init.text, "")
    if err:
        raise SegaFetchError(err)

    r_post = client.post(
        "https://lng-tgk-aime-gw.am-all.net/common_auth/login/sid",
        data={"retention": "1", "sid": sega_id.strip(), "password": password},
        headers={"Referer": login_url},
    )
    err = _detect_captcha_or_login_block(r_post.text, str(r_post.url))
    if err:
        raise SegaFetchError(err)

    _select_aime_if_needed(client, r_post, base_url, aime_idx)


def _extract_client_cookies(client: httpx.Client) -> dict[str, str]:
    out: dict[str, str] = {}
    for c in client.cookies.jar:
        if c.name and c.value:
            out[c.name] = c.value
    return out


def fetch_sega_smart(
    auth_mode: str = "credentials",  # credentials | cookie | session | cache
    server: str = "intl",
    sega_id: str = "",
    password: str = "",
    aime_idx: int = 0,
    clal: str = "",
    user_id: str = "",
    raw_cookie: str = "",
    session_id: str = "",
    cache_key: str = "",
    sync_mode: str = "auto",  # auto | incremental | full | cache_only
    fetch_all_history: bool = True,
) -> dict[str, Any]:
    """
    Unified smart SEGA fetcher with disk caching + incremental recent sync:
      - `cache_only` (or `auth_mode == "cache"`): instant load from local cache (<5ms)
      - `auto`: if cache already has full history, runs FAST incremental sync (/home/ + /ratingTargetMusic/ + /record/)
                and merges into cache! If no cache yet (and fetch_all_history=True), runs full 5-diff sync and caches it.
      - `incremental`: always fast 3-request sync merged into cache.
      - `full`: forces complete 5-difficulty refresh and overwrites cache.
    """
    if auth_mode == "cache" or sync_mode == "cache_only":
        if not cache_key:
            raise SegaFetchError("Thiếu cacheKey để tải hồ sơ từ bộ nhớ đệm.")
        cached = load_cache(cache_key)
        if not cached:
            raise SegaFetchError("Không tìm thấy dữ liệu cache cho tài khoản này.")
        return {
            **cached,
            "fromCache": True,
            "syncPerformed": "cache_only",
            "sessionId": session_id or None,
        }

    if server not in SERVER_CONFIG:
        raise SegaFetchError(
            f"Server không hỗ trợ: {server}. Chỉ hỗ trợ 'intl' hoặc 'jp'."
        )

    cfg = SERVER_CONFIG[server]
    base_url = cfg["base_url"]

    # Determine initial cache key (may refine after reading playerName)
    derived_key = cache_key.strip() if cache_key else ""
    if not derived_key and auth_mode == "credentials" and sega_id.strip():
        derived_key = make_cache_key(server, f"sid:{sega_id.strip()}:{aime_idx}")
    elif not derived_key and auth_mode == "cookie" and user_id.strip():
        derived_key = make_cache_key(server, f"uid:{user_id.strip()}")

    # Prepare cookies if session or cookie mode
    init_cookies: dict[str, str] = {}
    if auth_mode == "session":
        sess = get_session(session_id)
        if not sess:
            raise SegaFetchError(
                "Phiên đăng nhập SEGA trong RAM đã hết hạn (30 phút). Vui lòng đăng nhập lại."
            )
        server = sess["server"]
        cfg = SERVER_CONFIG[server]
        base_url = cfg["base_url"]
        init_cookies = dict(sess["cookies"])
        derived_key = derived_key or sess["cacheKey"]
    elif auth_mode == "cookie":
        if raw_cookie.strip():
            init_cookies.update(_parse_cookie_string(raw_cookie))
        if clal.strip():
            init_cookies["clal"] = clal.strip()
        if user_id.strip():
            init_cookies["userId"] = user_id.strip()
        if not init_cookies:
            raise SegaFetchError(
                "Vui lòng nhập ít nhất cookie `clal` hoặc `userId` (hoặc chuỗi Cookie)."
            )
    elif auth_mode == "credentials":
        if not sega_id.strip() or not password:
            raise SegaFetchError("Vui lòng nhập đầy đủ SEGA ID và mật khẩu.")
    else:
        raise SegaFetchError(f"Phương thức xác thực không hợp lệ: {auth_mode}")

    try:
        with httpx.Client(
            headers={**DEFAULT_HEADERS, "Referer": f"{base_url}/"},
            cookies=init_cookies,
            timeout=25.0,
            follow_redirects=True,
        ) as client:
            if auth_mode == "credentials":
                _login_client_with_credentials(
                    client, sega_id, password, server, aime_idx
                )

            # 1. Verify /home/ & extract profile
            home_resp = client.get(f"{base_url}/home/")
            err = _detect_captcha_or_login_block(home_resp.text, str(home_resp.url))
            if err:
                raise SegaFetchError(err)
            if (
                "login" in str(home_resp.url).lower()
                or "error" in str(home_resp.url).lower()
            ):
                raise SegaFetchError(
                    "Phiên đăng nhập maimai DX NET không hợp lệ hoặc đã hết hạn. Vui lòng kiểm tra lại tài khoản/cookie."
                )

            profile = _extract_profile(home_resp.text)
            if not derived_key:
                ident = (
                    profile.get("playerName") or init_cookies.get("userId") or "default"
                )
                derived_key = make_cache_key(server, f"player:{ident}")

            existing_cache = load_cache(derived_key)
            has_full_cached = bool(
                existing_cache
                and existing_cache.get("fetchedFullHistory")
                and existing_cache.get("allRecords")
            )
            watermark_sig = (
                existing_cache.get("latestPlaySignature") if existing_cache else None
            )
            watermark_date = (
                existing_cache.get("latestPlayDate") if existing_cache else None
            )
            old_recent = (
                (existing_cache.get("recentRecords") or []) if existing_cache else []
            )

            now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

            # 2. Fetch /record/ FIRST to check against cached watermark!
            rec_resp = client.get(f"{base_url}/record/")
            recent_records = (
                parse_recent_playlog(rec_resp.text)
                if rec_resp.status_code == 200
                else []
            )
            new_plays, hit_watermark = extract_new_plays_until_watermark(
                recent_records, watermark_sig, watermark_date
            )

            # Decide sync strategy based on watermark check
            do_full = False
            skip_b50_fetch = False
            if sync_mode == "full":
                do_full = fetch_all_history
            elif sync_mode == "incremental":
                do_full = False
                if has_full_cached and hit_watermark and len(new_plays) == 0:
                    skip_b50_fetch = True
            else:  # auto
                if has_full_cached:
                    if hit_watermark and len(new_plays) == 0:
                        skip_b50_fetch = True
                    elif not hit_watermark and fetch_all_history:
                        # Player played >50 songs since last sync (watermark fell off /record/) -> full resync
                        do_full = True
                else:
                    do_full = fetch_all_history

            # 3. Fetch Official Rating Target B50 (skipped if 0 new plays since cache watermark!)
            if skip_b50_fetch and existing_cache:
                b50_records = existing_cache.get("b50Records") or []
                all_records = existing_cache.get("allRecords") or []
                combined_recent = old_recent or recent_records
                sync_performed = "up_to_date"
                full_sync_at = existing_cache.get("fullSyncAt", now_iso)
                fetched_full = True
            else:
                rt_resp = client.get(f"{base_url}/home/ratingTargetMusic/")
                b50_records = parse_score_blocks(rt_resp.text)
                combined_recent = (
                    prepend_recent_history(new_plays, old_recent)
                    if hit_watermark
                    else recent_records
                )

                if do_full:
                    all_records = []
                    for d in (0, 1, 2, 3, 4):
                        url = f"{base_url}/record/musicGenre/search/?genre=99&diff={d}"
                        r_diff = client.get(url)
                        if (
                            r_diff.status_code == 200
                            and "login" not in str(r_diff.url).lower()
                        ):
                            all_records.extend(
                                parse_score_blocks(
                                    r_diff.text, fallback_diff=DIFF_NAMES.get(d)
                                )
                            )
                    all_records = merge_records(all_records, combined_recent)
                    all_records = merge_records(all_records, b50_records)
                    sync_performed = (
                        "full_watermark_miss"
                        if (has_full_cached and not hit_watermark)
                        else "full"
                    )
                    full_sync_at = now_iso
                    fetched_full = True
                elif has_full_cached and existing_cache:
                    # Watermark-stop incremental merge: merge ONLY new_plays + b50 into cached full history!
                    base_all = existing_cache.get("allRecords") or []
                    all_records = merge_records(base_all, new_plays)
                    all_records = merge_records(all_records, b50_records)
                    sync_performed = (
                        "watermark_incremental"
                        if hit_watermark
                        else "incremental_partial"
                    )
                    full_sync_at = existing_cache.get("fullSyncAt", now_iso)
                    fetched_full = True
                else:
                    all_records = merge_records(b50_records, recent_records)
                    sync_performed = "b50_and_recent"
                    full_sync_at = ""
                    fetched_full = False

            if not b50_records and all_records:
                b50_records = all_records
            if not b50_records:
                raise SegaFetchError(
                    "Đăng nhập thành công nhưng không đọc được dữ liệu điểm trên maimai DX NET "
                    "(kiểm tra lại server INTL/JP hoặc thứ tự Aime Card)."
                )

            latest_sig = (
                make_play_signature(combined_recent[0])
                if combined_recent
                else (watermark_sig or "")
            )
            latest_date = (
                (combined_recent[0].get("playDate") or "")
                if combined_recent
                else (watermark_date or "")
            )

            # Save sanitized score/profile cache to disk (NO credentials/cookies!)
            saved = save_cache(
                derived_key,
                {
                    "server": server,
                    "profile": profile,
                    "b50Records": b50_records,
                    "allRecords": all_records,
                    "recentRecords": combined_recent,
                    "latestPlaySignature": latest_sig,
                    "latestPlayDate": latest_date,
                    "fetchedFullHistory": fetched_full,
                    "fullSyncAt": full_sync_at,
                    "recentSyncAt": now_iso,
                },
            )

            # Create/refresh in-memory session (RAM only) so user can check live scores quickly!
            active_cookies = _extract_client_cookies(client)
            new_sid = create_session(
                server, active_cookies, derived_key, profile.get("playerName", "")
            )

            return {
                **saved,
                "fromCache": False,
                "syncPerformed": sync_performed,
                "newPlaysMerged": len(new_plays),
                "hitWatermark": hit_watermark,
                "sessionId": new_sid,
            }

    except SegaFetchError:
        raise
    except httpx.TimeoutException:
        raise SegaFetchError(
            "Kết nối tới máy chủ SEGA bị quá thời gian (timeout). Vui lòng thử lại."
        )
    except httpx.HTTPError as e:
        raise SegaFetchError(f"Lỗi mạng khi kết nối tới SEGA: {e}")


def fetch_recent_plays_live(
    session_id: str = "",
    server: str = "intl",
    clal: str = "",
    user_id: str = "",
    raw_cookie: str = "",
    sega_id: str = "",
    password: str = "",
    aime_idx: int = 0,
    cache_key: str = "",
) -> dict[str, Any]:
    """
    Ultra-fast 1-request live check of /maimai-mobile/record/ (Recent 50 plays)
    for Tournament Mode score verification! Updates disk cache automatically.
    """
    cookies: dict[str, str] = {}
    eff_server = server
    eff_cache_key = cache_key

    if session_id:
        sess = get_session(session_id)
        if sess:
            eff_server = sess["server"]
            cookies = dict(sess["cookies"])
            eff_cache_key = eff_cache_key or sess["cacheKey"]

    if not cookies and (clal or user_id or raw_cookie):
        if raw_cookie.strip():
            cookies.update(_parse_cookie_string(raw_cookie))
        if clal.strip():
            cookies["clal"] = clal.strip()
        if user_id.strip():
            cookies["userId"] = user_id.strip()

    use_creds = (not cookies) and bool(sega_id.strip() and password)
    if not cookies and not use_creds:
        # Fall back to local cache if available (offline / cached mode)
        if eff_cache_key:
            cached = load_cache(eff_cache_key)
            if cached:
                return {
                    "live": False,
                    "server": cached.get("server", eff_server),
                    "profile": cached.get("profile", {}),
                    "recentRecords": cached.get("recentRecords", []),
                    "allRecords": cached.get("allRecords", []),
                    "cacheKey": eff_cache_key,
                    "sessionId": None,
                }
        raise SegaFetchError(
            "Người chơi chưa có phiên SEGA còn hạn (hãy kết nối SEGA hoặc dùng Cookie)."
        )

    cfg = SERVER_CONFIG.get(eff_server, SERVER_CONFIG["intl"])
    base_url = cfg["base_url"]

    try:
        with httpx.Client(
            headers={**DEFAULT_HEADERS, "Referer": f"{base_url}/"},
            cookies=cookies,
            timeout=20.0,
            follow_redirects=True,
        ) as client:
            if use_creds:
                _login_client_with_credentials(
                    client, sega_id, password, eff_server, aime_idx
                )

            rec_resp = client.get(f"{base_url}/record/")
            err = _detect_captcha_or_login_block(rec_resp.text, str(rec_resp.url))
            if err:
                raise SegaFetchError(err)
            if "login" in str(rec_resp.url).lower():
                raise SegaFetchError(
                    "Phiên đăng nhập SEGA đã hết hạn. Vui lòng đăng nhập lại."
                )

            recent_records = parse_recent_playlog(rec_resp.text)
            all_records = recent_records
            profile = {}

            if eff_cache_key:
                cached = load_cache(eff_cache_key)
                if cached:
                    profile = cached.get("profile", {})
                    new_plays, hit_wm = extract_new_plays_until_watermark(
                        recent_records,
                        cached.get("latestPlaySignature"),
                        cached.get("latestPlayDate"),
                    )
                    merged = merge_records(cached.get("allRecords") or [], new_plays)
                    combined_recent = (
                        prepend_recent_history(
                            new_plays, cached.get("recentRecords") or []
                        )
                        if hit_wm
                        else recent_records
                    )
                    cached["allRecords"] = merged
                    cached["recentRecords"] = combined_recent
                    if combined_recent:
                        cached["latestPlaySignature"] = make_play_signature(
                            combined_recent[0]
                        )
                        cached["latestPlayDate"] = combined_recent[0].get(
                            "playDate", ""
                        )
                    cached["recentSyncAt"] = time.strftime(
                        "%Y-%m-%dT%H:%M:%SZ", time.gmtime()
                    )
                    save_cache(eff_cache_key, cached)
                    all_records = merged
                    recent_records = combined_recent

            new_sid = create_session(
                eff_server,
                _extract_client_cookies(client),
                eff_cache_key,
                profile.get("playerName", ""),
            )
            return {
                "live": True,
                "server": eff_server,
                "profile": profile,
                "recentRecords": recent_records,
                "allRecords": all_records,
                "cacheKey": eff_cache_key,
                "sessionId": new_sid,
            }
    except SegaFetchError:
        raise
    except httpx.HTTPError as e:
        raise SegaFetchError(f"Lỗi mạng khi kiểm tra kết quả trên SEGA: {e}")


# Backward-compatible aliases
def fetch_from_sega_credentials(
    sega_id: str,
    password: str,
    server: str = "intl",
    aime_idx: int = 0,
    fetch_all_history: bool = True,
) -> dict[str, Any]:
    return fetch_sega_smart(
        auth_mode="credentials",
        server=server,
        sega_id=sega_id,
        password=password,
        aime_idx=aime_idx,
        fetch_all_history=fetch_all_history,
    )


def fetch_from_sega_cookies(
    clal: str = "",
    user_id: str = "",
    raw_cookie: str = "",
    server: str = "intl",
    fetch_all_history: bool = True,
) -> dict[str, Any]:
    return fetch_sega_smart(
        auth_mode="cookie",
        server=server,
        clal=clal,
        user_id=user_id,
        raw_cookie=raw_cookie,
        fetch_all_history=fetch_all_history,
    )
