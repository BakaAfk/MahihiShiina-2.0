"""Hybrid Admin Authentication for the embedded aiohttp Dashboard.

Supports two methods simultaneously:
1. Discord OTP (6-digit) & One-Time Magic Link issued via `/admin login` in Discord (zero setup required).
2. Discord OAuth2 (automatically enabled when DISCORD_CLIENT_ID & DISCORD_CLIENT_SECRET are set in .env).

Security features:
- Live Discord guild permission verification (OWNER_ID, Administrator, or configured ADMIN_ROLE_IDS).
- Server-side sessions in data/logs.db keyed by HMAC-SHA256 hash of random cookie token.
- HttpOnly + SameSite=Lax (+ auto Secure over HTTPS) cookies.
- CSRF token verification (`X-CSRF-Token`) on all state-mutating admin endpoints.
- In-memory sliding-window IP rate limiter on OTP/login attempts.
"""

from __future__ import annotations

import asyncio
from collections import deque
import hashlib
import hmac
import os
from pathlib import Path
import secrets
import threading
import time
from typing import Any
from urllib.parse import urlencode

import aiohttp
from aiohttp import web
import disnake
from disnake.ext import commands

import config
from utils.log_db import LogDB, get_log_db

SESSION_COOKIE_NAME = "shiina_admin_session"
OAUTH_STATE_COOKIE_NAME = "shiina_oauth_state"
SESSION_TTL_SECONDS = 24 * 3600
CHALLENGE_TTL_SECONDS = 300
OTP_RATE_LIMIT_MAX = 5
OTP_RATE_LIMIT_WINDOW = 300


def _load_or_create_secret() -> bytes:
    env_secret = os.getenv("ADMIN_SESSION_SECRET", "").strip()
    if env_secret:
        return env_secret.encode("utf-8")

    secret_path = Path(__file__).resolve().parents[1] / "data" / ".admin_secret"
    secret_path.parent.mkdir(parents=True, exist_ok=True)
    if secret_path.exists():
        try:
            raw = secret_path.read_text(encoding="utf-8").strip()
            if len(raw) >= 32:
                return raw.encode("utf-8")
        except OSError:
            pass

    generated = secrets.token_hex(32)
    try:
        secret_path.write_text(generated, encoding="utf-8")
    except OSError:
        pass
    return generated.encode("utf-8")


class AdminAuthManager:
    def __init__(self, bot: commands.Bot, log_db: LogDB | None = None):
        self.bot = bot
        self.log_db = log_db or get_log_db()
        self._secret = _load_or_create_secret()
        self._lock = threading.Lock()
        # challenge_id -> challenge dict
        self._challenges: dict[str, dict[str, Any]] = {}
        # oauth state -> expires_at
        self._oauth_states: dict[str, float] = {}
        # ip -> deque[timestamp]
        self._rate_buckets: dict[str, deque[float]] = {}

    def _hash_token(self, raw_token: str) -> str:
        return hmac.new(self._secret, raw_token.encode("utf-8"), hashlib.sha256).hexdigest()

    def _get_target_guild(self) -> disnake.Guild | None:
        guild = self.bot.get_guild(config.GUILD_ID)
        if guild is not None:
            return guild
        return self.bot.guilds[0] if self.bot.guilds else None

    def verify_admin_user(self, user_id: int | str) -> tuple[bool, bool, dict[str, Any] | None]:
        """Check live whether user_id is Owner, Guild Administrator, or holds an ADMIN_ROLE_IDS role.

        Returns: (is_allowed, is_owner, profile_dict_or_None)
        """
        try:
            uid = int(user_id)
        except (TypeError, ValueError):
            return False, False, None

        is_owner = uid == int(config.OWNER_ID)
        guild = self._get_target_guild()
        member = guild.get_member(uid) if guild is not None else None

        profile: dict[str, Any] | None = None
        if member is not None:
            profile = {
                "user_id": str(member.id),
                "username": member.name,
                "display_name": member.display_name,
                "avatar_url": member.display_avatar.url if member.display_avatar else None,
            }
        else:
            user_obj = self.bot.get_user(uid)
            if user_obj is not None:
                profile = {
                    "user_id": str(user_obj.id),
                    "username": user_obj.name,
                    "display_name": getattr(user_obj, "display_name", user_obj.name),
                    "avatar_url": user_obj.display_avatar.url if user_obj.display_avatar else None,
                }

        if is_owner:
            return True, True, profile or {
                "user_id": str(uid),
                "username": "owner",
                "display_name": "Bot Owner",
                "avatar_url": None,
            }

        if member is None:
            return False, False, None

        if member.guild_permissions.administrator:
            return True, False, profile

        admin_roles = set(int(r) for r in (config.get_setting("ADMIN_ROLE_IDS", []) or []) if r)
        if admin_roles and any(role.id in admin_roles for role in member.roles):
            return True, False, profile

        return False, False, None

    # --- Rate Limiter ---

    def get_client_ip(self, request: web.Request) -> str:
        forwarded = request.headers.get("X-Forwarded-For")
        if forwarded:
            return forwarded.split(",")[0].strip()
        return request.remote or "unknown"

    def is_https(self, request: web.Request) -> bool:
        proto = request.headers.get("X-Forwarded-Proto", "").lower()
        return request.scheme == "https" or proto == "https"

    def check_rate_limit(
        self,
        ip: str,
        *,
        limit: int = OTP_RATE_LIMIT_MAX,
        window_sec: int = OTP_RATE_LIMIT_WINDOW,
    ) -> tuple[bool, int]:
        now = time.time()
        with self._lock:
            bucket = self._rate_buckets.setdefault(ip, deque())
            while bucket and (now - bucket[0]) > window_sec:
                bucket.popleft()
            if len(bucket) >= limit:
                retry_after = max(1, int(window_sec - (now - bucket[0])))
                return False, retry_after
            return True, 0

    def record_failed_attempt(self, ip: str) -> None:
        now = time.time()
        with self._lock:
            bucket = self._rate_buckets.setdefault(ip, deque())
            bucket.append(now)

    def clear_rate_limit(self, ip: str) -> None:
        with self._lock:
            self._rate_buckets.pop(ip, None)

    # --- One-Time OTP / Magic Link Challenges ---

    def _prune_challenges_locked(self) -> None:
        now = time.time()
        expired = [cid for cid, c in self._challenges.items() if c["expires_at"] <= now]
        for cid in expired:
            self._challenges.pop(cid, None)

    def issue_login_challenge(self, user: disnake.abc.User, *, is_owner: bool = False) -> dict[str, Any]:
        """Generate a single-use Magic Token and 6-digit OTP bound to this verified Discord admin."""
        now = time.time()
        challenge_id = secrets.token_hex(12)
        magic_token = secrets.token_urlsafe(32)
        otp_code = f"{secrets.randbelow(900000) + 100000}"

        record = {
            "challenge_id": challenge_id,
            "magic_token": magic_token,
            "otp_code": otp_code,
            "user_id": str(user.id),
            "username": user.name,
            "display_name": getattr(user, "display_name", user.name),
            "avatar_url": user.display_avatar.url if getattr(user, "display_avatar", None) else None,
            "is_owner": bool(is_owner or user.id == config.OWNER_ID),
            "created_at": now,
            "expires_at": now + CHALLENGE_TTL_SECONDS,
        }

        with self._lock:
            self._prune_challenges_locked()
            # Replace any old pending challenge for the same user
            old_ids = [cid for cid, c in self._challenges.items() if c["user_id"] == str(user.id)]
            for cid in old_ids:
                self._challenges.pop(cid, None)
            self._challenges[challenge_id] = record

        return {
            "otp_code": otp_code,
            "magic_token": magic_token,
            "expires_in": CHALLENGE_TTL_SECONDS,
            "expires_at": int(record["expires_at"]),
        }

    def consume_magic_token(self, token: str) -> dict[str, Any] | None:
        if not token or len(token) < 16:
            return None
        with self._lock:
            self._prune_challenges_locked()
            for cid, rec in list(self._challenges.items()):
                if hmac.compare_digest(rec["magic_token"], token):
                    return self._challenges.pop(cid, None)
        return None

    def consume_otp_code(self, code: str) -> dict[str, Any] | None:
        cleaned = "".join(ch for ch in str(code or "") if ch.isdigit())
        if len(cleaned) != 6:
            return None
        with self._lock:
            self._prune_challenges_locked()
            for cid, rec in list(self._challenges.items()):
                if hmac.compare_digest(rec["otp_code"], cleaned):
                    return self._challenges.pop(cid, None)
        return None

    # --- Discord OAuth2 ---

    def oauth_enabled(self) -> bool:
        return bool(os.getenv("DISCORD_CLIENT_ID", "").strip() and os.getenv("DISCORD_CLIENT_SECRET", "").strip())

    def resolve_oauth_redirect_uri(self, request: web.Request) -> str:
        override = os.getenv("DISCORD_OAUTH_REDIRECT_URI", "").strip()
        if override:
            return override
        public_url = str(config.get_setting("DASHBOARD_PUBLIC_URL", "") or "").rstrip("/")
        if public_url:
            return f"{public_url}/admin/auth/callback"
        scheme = "https" if self.is_https(request) else request.scheme
        return f"{scheme}://{request.host}/admin/auth/callback"

    def build_oauth_authorize_url(self, request: web.Request) -> tuple[str, str]:
        state = secrets.token_urlsafe(24)
        with self._lock:
            now = time.time()
            for k in [s for s, exp in self._oauth_states.items() if exp <= now]:
                self._oauth_states.pop(k, None)
            self._oauth_states[state] = now + 300

        params = {
            "client_id": os.getenv("DISCORD_CLIENT_ID", "").strip(),
            "redirect_uri": self.resolve_oauth_redirect_uri(request),
            "response_type": "code",
            "scope": "identify",
            "state": state,
            "prompt": "none",
        }
        return f"https://discord.com/oauth2/authorize?{urlencode(params)}", state

    def verify_oauth_state(self, state: str) -> bool:
        if not state:
            return False
        with self._lock:
            exp = self._oauth_states.pop(state, None)
            return exp is not None and exp > time.time()

    async def exchange_oauth_code(self, request: web.Request, code: str) -> dict[str, Any]:
        client_id = os.getenv("DISCORD_CLIENT_ID", "").strip()
        client_secret = os.getenv("DISCORD_CLIENT_SECRET", "").strip()
        redirect_uri = self.resolve_oauth_redirect_uri(request)

        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
            async with session.post(
                "https://discord.com/api/v10/oauth2/token",
                data={
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": redirect_uri,
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            ) as token_resp:
                if token_resp.status != 200:
                    err_text = await token_resp.text()
                    raise ValueError(f"Discord OAuth token error ({token_resp.status}): {err_text[:200]}")
                token_data = await token_resp.json()

            access_token = token_data.get("access_token")
            if not access_token:
                raise ValueError("Thiếu access_token từ Discord OAuth2.")

            async with session.get(
                "https://discord.com/api/v10/users/@me",
                headers={"Authorization": f"Bearer {access_token}"},
            ) as me_resp:
                if me_resp.status != 200:
                    raise ValueError(f"Không thể lấy thông tin người dùng Discord ({me_resp.status}).")
                return await me_resp.json()

    # --- Session Management ---

    async def create_session_for_user(
        self,
        request: web.Request,
        *,
        user_id: int | str,
        username: str,
        display_name: str,
        avatar_url: str | None,
        auth_method: str,
        is_owner: bool,
    ) -> tuple[str, dict[str, Any]]:
        raw_token = secrets.token_urlsafe(32)
        session_hash = self._hash_token(raw_token)
        csrf_token = secrets.token_urlsafe(24)
        ip = self.get_client_ip(request)
        ua = request.headers.get("User-Agent", "")

        session = await asyncio.to_thread(
            self.log_db.create_session,
            session_id=session_hash,
            csrf_token=csrf_token,
            user_id=user_id,
            username=username,
            display_name=display_name,
            avatar_url=avatar_url,
            auth_method=auth_method,
            is_owner=is_owner,
            ip_address=ip,
            user_agent=ua,
            ttl_seconds=SESSION_TTL_SECONDS,
        )
        return raw_token, session

    def attach_session_cookie(self, request: web.Request, response: web.StreamResponse, raw_token: str) -> None:
        response.set_cookie(
            SESSION_COOKIE_NAME,
            raw_token,
            max_age=SESSION_TTL_SECONDS,
            httponly=True,
            samesite="Lax",
            secure=self.is_https(request),
            path="/",
        )

    def clear_session_cookie(self, response: web.StreamResponse) -> None:
        response.del_cookie(SESSION_COOKIE_NAME, path="/")

    async def get_session(self, request: web.Request) -> dict[str, Any] | None:
        raw_token = request.cookies.get(SESSION_COOKIE_NAME)
        if not raw_token:
            return None
        session_hash = self._hash_token(raw_token)
        session = await asyncio.to_thread(self.log_db.get_session, session_hash)
        if session is None:
            return None

        # Live re-verify Discord admin permissions
        allowed, is_owner, profile = self.verify_admin_user(session["user_id"])
        if not allowed:
            await asyncio.to_thread(self.log_db.delete_session, session_hash)
            return None

        session["is_owner"] = is_owner
        if profile:
            session["display_name"] = profile.get("display_name") or session["display_name"]
            session["avatar_url"] = profile.get("avatar_url") or session["avatar_url"]
        return session

    async def destroy_session(self, request: web.Request) -> dict[str, Any] | None:
        raw_token = request.cookies.get(SESSION_COOKIE_NAME)
        if not raw_token:
            return None
        session_hash = self._hash_token(raw_token)
        existing = await asyncio.to_thread(self.log_db.get_session, session_hash)
        await asyncio.to_thread(self.log_db.delete_session, session_hash)
        return existing

    async def require_admin(self, request: web.Request, *, check_csrf: bool = False) -> dict[str, Any]:
        session = await self.get_session(request)
        if session is None:
            raise web.HTTPUnauthorized(
                text='{"error": "Chưa đăng nhập Admin Dashboard hoặc phiên đã hết hạn."}',
                content_type="application/json",
            )
        if check_csrf:
            provided = request.headers.get("X-CSRF-Token", "")
            if not provided or not hmac.compare_digest(provided, session["csrf_token"]):
                raise web.HTTPForbidden(
                    text='{"error": "Thiếu hoặc sai mã CSRF token."}',
                    content_type="application/json",
                )
        return session


def get_admin_auth(bot: commands.Bot, log_db: LogDB | None = None) -> AdminAuthManager:
    existing = getattr(bot, "admin_auth", None)
    if isinstance(existing, AdminAuthManager):
        return existing
    manager = AdminAuthManager(bot, log_db=log_db)
    bot.admin_auth = manager
    return manager
