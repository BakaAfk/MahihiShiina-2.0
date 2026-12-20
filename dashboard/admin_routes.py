"""Admin Web Dashboard HTTP routes: Hybrid Auth, Live Bot Config, Audit Logs & Economy Admin."""

from __future__ import annotations

import asyncio
import csv
from datetime import datetime, timezone
import io
import json
from pathlib import Path
from typing import Any

from aiohttp import web
import disnake
from disnake.ext import commands

import config
from cogs.Moderation.say import parse_reply_target
from dashboard.admin_auth import AdminAuthManager, OAUTH_STATE_COOKIE_NAME, get_admin_auth
from utils.audit_logger import emit_log
from utils.auto_reply import (
    normalize_auto_reply_rule,
    serialize_auto_reply_rule_web,
    serialize_auto_reply_rules_web,
)
from utils.economy_db import EconomyDB, EconomyError, get_economy_db
from utils.log_db import LogDB, get_log_db

ADMIN_STATIC_DIR = Path(__file__).resolve().parent / "static" / "admin"


def _parse_optional_int(raw: str | None) -> int | None:
    if raw is None or raw == "":
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _parse_date_ts(raw: str | None, *, end_of_day: bool = False) -> int | None:
    if not raw or not raw.strip():
        return None
    text = raw.strip()
    if text.isdigit():
        return int(text)
    try:
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        if end_of_day and len(text) == 10:
            dt = dt.replace(hour=23, minute=59, second=59)
        return int(dt.timestamp())
    except ValueError:
        return None


def register_admin_routes(
    app: web.Application,
    bot: commands.Bot,
    dashboard_server: Any | None = None,
    *,
    auth: AdminAuthManager | None = None,
    log_db: LogDB | None = None,
    economy_db: EconomyDB | None = None,
) -> None:
    l_db = log_db or get_log_db()
    e_db = economy_db or get_economy_db()
    auth_mgr = auth or get_admin_auth(bot, log_db=l_db)

    def _get_guild() -> disnake.Guild | None:
        g = bot.get_guild(config.GUILD_ID)
        if g is not None:
            return g
        return bot.guilds[0] if bot.guilds else None

    def _guild_id() -> int:
        g = _get_guild()
        return g.id if g is not None else int(getattr(config, "GUILD_ID", 0))

    # --- Static Admin UI ---

    async def handle_admin_index(request: web.Request) -> web.StreamResponse:
        return web.FileResponse(ADMIN_STATIC_DIR / "index.html")

    # --- Hybrid Auth Endpoints ---

    async def handle_me(request: web.Request) -> web.Response:
        session = await auth_mgr.get_session(request)
        guild = _get_guild()
        if session is None:
            return web.json_response(
                {
                    "authenticated": False,
                    "oauth_enabled": auth_mgr.oauth_enabled(),
                    "server_name": guild.name if guild else "Server",
                    "server_icon": guild.icon.url if (guild and guild.icon) else None,
                },
                headers={"Cache-Control": "no-store"},
            )
        return web.json_response(
            {
                "authenticated": True,
                "oauth_enabled": auth_mgr.oauth_enabled(),
                "csrf_token": session["csrf_token"],
                "user": {
                    "user_id": session["user_id"],
                    "username": session["username"],
                    "display_name": session["display_name"],
                    "avatar_url": session["avatar_url"],
                    "auth_method": session["auth_method"],
                    "is_owner": session["is_owner"],
                    "expires_at": session["expires_at"],
                },
                "server_name": guild.name if guild else "Server",
                "server_icon": guild.icon.url if (guild and guild.icon) else None,
            },
            headers={"Cache-Control": "no-store"},
        )

    async def handle_magic_login(request: web.Request) -> web.StreamResponse:
        token = request.query.get("token", "").strip()
        ip = auth_mgr.get_client_ip(request)
        ok_rl, retry_after = auth_mgr.check_rate_limit(ip)
        if not ok_rl:
            return web.Response(
                text=f"Quá nhiều yêu cầu đăng nhập. Vui lòng thử lại sau {retry_after} giây.",
                status=429,
            )

        challenge = auth_mgr.consume_magic_token(token)
        if challenge is None:
            auth_mgr.record_failed_attempt(ip)
            raise web.HTTPFound("/admin?error=invalid_magic")

        allowed, is_owner, profile = auth_mgr.verify_admin_user(challenge["user_id"])
        if not allowed:
            raise web.HTTPFound("/admin?error=forbidden")

        auth_mgr.clear_rate_limit(ip)
        raw_token, _ = await auth_mgr.create_session_for_user(
            request,
            user_id=challenge["user_id"],
            username=(profile or challenge)["username"],
            display_name=(profile or challenge)["display_name"],
            avatar_url=(profile or challenge).get("avatar_url"),
            auth_method="magic",
            is_owner=is_owner,
        )
        await emit_log(
            bot,
            guild_id=_guild_id(),
            category="config",
            action="admin_login",
            level="info",
            source="web",
            actor_id=challenge["user_id"],
            actor_name=(profile or challenge)["display_name"],
            title="Đăng nhập Admin Dashboard (Magic Link)",
            summary=f"{(profile or challenge)['display_name']} đăng nhập Admin Panel qua Magic Link.",
            details={"auth_method": "magic", "ip": ip},
            send_to_discord=False,
            respect_ignore_user=False,
            db=l_db,
        )
        resp = web.HTTPFound("/admin")
        auth_mgr.attach_session_cookie(request, resp, raw_token)
        raise resp

    async def handle_otp_login(request: web.Request) -> web.Response:
        ip = auth_mgr.get_client_ip(request)
        ok_rl, retry_after = auth_mgr.check_rate_limit(ip)
        if not ok_rl:
            return web.json_response(
                {"error": f"Bạn nhập sai quá nhiều lần. Vui lòng thử lại sau {retry_after} giây."},
                status=429,
            )

        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "Payload JSON không hợp lệ."}, status=400)

        code = str(body.get("code", "")).strip()
        challenge = auth_mgr.consume_otp_code(code)
        if challenge is None:
            auth_mgr.record_failed_attempt(ip)
            return web.json_response({"error": "Mã OTP không đúng hoặc đã hết hạn (hiệu lực 5 phút)."}, status=401)

        allowed, is_owner, profile = auth_mgr.verify_admin_user(challenge["user_id"])
        if not allowed:
            return web.json_response({"error": "Tài khoản không còn quyền quản trị viên."}, status=403)

        auth_mgr.clear_rate_limit(ip)
        raw_token, session = await auth_mgr.create_session_for_user(
            request,
            user_id=challenge["user_id"],
            username=(profile or challenge)["username"],
            display_name=(profile or challenge)["display_name"],
            avatar_url=(profile or challenge).get("avatar_url"),
            auth_method="otp",
            is_owner=is_owner,
        )
        await emit_log(
            bot,
            guild_id=_guild_id(),
            category="config",
            action="admin_login",
            level="info",
            source="web",
            actor_id=challenge["user_id"],
            actor_name=session["display_name"],
            title="Đăng nhập Admin Dashboard (OTP)",
            summary=f"{session['display_name']} đăng nhập Admin Panel bằng mã OTP 6 số.",
            details={"auth_method": "otp", "ip": ip},
            send_to_discord=False,
            respect_ignore_user=False,
            db=l_db,
        )
        resp = web.json_response(
            {
                "ok": True,
                "csrf_token": session["csrf_token"],
                "user": {
                    "user_id": session["user_id"],
                    "display_name": session["display_name"],
                    "avatar_url": session["avatar_url"],
                    "is_owner": session["is_owner"],
                    "auth_method": "otp",
                },
            }
        )
        auth_mgr.attach_session_cookie(request, resp, raw_token)
        return resp

    async def handle_oauth_start(request: web.Request) -> web.StreamResponse:
        if not auth_mgr.oauth_enabled():
            raise web.HTTPFound("/admin?error=oauth_disabled")
        url, state = auth_mgr.build_oauth_authorize_url(request)
        resp = web.HTTPFound(url)
        resp.set_cookie(
            OAUTH_STATE_COOKIE_NAME,
            state,
            max_age=300,
            httponly=True,
            samesite="Lax",
            secure=auth_mgr.is_https(request),
            path="/",
        )
        raise resp

    async def handle_oauth_callback(request: web.Request) -> web.StreamResponse:
        if not auth_mgr.oauth_enabled():
            raise web.HTTPFound("/admin?error=oauth_disabled")
        code = request.query.get("code", "")
        state = request.query.get("state", "")
        cookie_state = request.cookies.get(OAUTH_STATE_COOKIE_NAME, "")
        if not code or not state or state != cookie_state or not auth_mgr.verify_oauth_state(state):
            raise web.HTTPFound("/admin?error=oauth_state")

        try:
            user_data = await auth_mgr.exchange_oauth_code(request, code)
        except Exception as exc:
            print(f"[AdminAuth] OAuth2 callback error: {exc}")
            raise web.HTTPFound("/admin?error=oauth_failed")

        user_id = str(user_data.get("id", ""))
        allowed, is_owner, profile = auth_mgr.verify_admin_user(user_id)
        if not allowed:
            raise web.HTTPFound("/admin?error=forbidden")

        avatar_hash = user_data.get("avatar")
        fallback_avatar = f"https://cdn.discordapp.com/avatars/{user_id}/{avatar_hash}.png" if avatar_hash else None
        raw_token, session = await auth_mgr.create_session_for_user(
            request,
            user_id=user_id,
            username=(profile or {}).get("username") or user_data.get("username", "admin"),
            display_name=(profile or {}).get("display_name") or user_data.get("global_name") or user_data.get("username", "Admin"),
            avatar_url=(profile or {}).get("avatar_url") or fallback_avatar,
            auth_method="oauth2",
            is_owner=is_owner,
        )
        await emit_log(
            bot,
            guild_id=_guild_id(),
            category="config",
            action="admin_login",
            level="info",
            source="web",
            actor_id=user_id,
            actor_name=session["display_name"],
            title="Đăng nhập Admin Dashboard (Discord OAuth2)",
            summary=f"{session['display_name']} đăng nhập Admin Panel qua Discord OAuth2.",
            details={"auth_method": "oauth2", "ip": auth_mgr.get_client_ip(request)},
            send_to_discord=False,
            respect_ignore_user=False,
            db=l_db,
        )
        resp = web.HTTPFound("/admin")
        resp.del_cookie(OAUTH_STATE_COOKIE_NAME, path="/")
        auth_mgr.attach_session_cookie(request, resp, raw_token)
        raise resp

    async def handle_logout(request: web.Request) -> web.Response:
        session = await auth_mgr.require_admin(request, check_csrf=True)
        await auth_mgr.destroy_session(request)
        await emit_log(
            bot,
            guild_id=_guild_id(),
            category="config",
            action="admin_logout",
            level="info",
            source="web",
            actor_id=session["user_id"],
            actor_name=session["display_name"],
            title="Đăng xuất Admin Dashboard",
            summary=f"{session['display_name']} đã đăng xuất khỏi Admin Panel.",
            send_to_discord=False,
            respect_ignore_user=False,
            db=l_db,
        )
        resp = web.json_response({"ok": True})
        auth_mgr.clear_session_cookie(resp)
        return resp

    # --- Discord Server Metadata for Dropdowns ---

    async def handle_discord_meta(request: web.Request) -> web.Response:
        await auth_mgr.require_admin(request)
        guild = _get_guild()
        if guild is None:
            return web.json_response({"text_channels": [], "voice_channels": [], "roles": [], "members": []})

        text_channels = [
            {
                "id": str(ch.id),
                "name": ch.name,
                "category": ch.category.name if ch.category else "Không có danh mục",
            }
            for ch in sorted(guild.text_channels, key=lambda c: (c.category.position if c.category else -1, c.position))
            if not config.is_log_exempt_channel(ch.id)
        ]
        voice_channels = [
            {
                "id": str(vc.id),
                "name": vc.name,
                "category": vc.category.name if vc.category else "Voice",
            }
            for vc in sorted(
                list(guild.voice_channels) + list(getattr(guild, "stage_channels", [])),
                key=lambda c: (c.category.position if c.category else -1, c.position),
            )
        ]
        roles = [
            {
                "id": str(r.id),
                "name": r.name,
                "color": f"#{r.color.value:06x}" if r.color.value else "#94a3b8",
                "managed": bool(r.managed),
            }
            for r in sorted(guild.roles, key=lambda r: r.position, reverse=True)
            if not r.is_default()
        ]
        members = [
            {
                "id": str(m.id),
                "name": m.display_name,
                "username": m.name,
                "avatar": m.display_avatar.url if m.display_avatar else None,
            }
            for m in sorted((m for m in guild.members if not m.bot), key=lambda m: m.display_name.lower())[:250]
        ]
        return web.json_response(
            {
                "guild_id": str(guild.id),
                "guild_name": guild.name,
                "text_channels": text_channels,
                "voice_channels": voice_channels,
                "roles": roles,
                "members": members,
            },
            headers={"Cache-Control": "no-store"},
        )

    # --- Bot Configuration API ---

    async def handle_get_config(request: web.Request) -> web.Response:
        await auth_mgr.require_admin(request)
        return web.json_response(
            {
                "config": config.get_web_safe_config(),
                "defaults": config.get_web_safe_config(config.DEFAULT_SETTINGS),
            },
            headers={"Cache-Control": "no-store"},
        )

    async def handle_put_config(request: web.Request) -> web.Response:
        session = await auth_mgr.require_admin(request, check_csrf=True)
        try:
            patch = await request.json()
        except Exception:
            return web.json_response({"error": "Payload JSON không hợp lệ."}, status=400)

        try:
            changes = config.update_config_patch(patch)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)

        if changes:
            if dashboard_server is not None and hasattr(dashboard_server, "_cache_ts"):
                dashboard_server._cache_ts = 0.0

            changed_keys = ", ".join(c["key"] for c in changes[:8])
            if len(changes) > 8:
                changed_keys += f" (+{len(changes) - 8})"
            await emit_log(
                bot,
                guild_id=_guild_id(),
                category="config",
                action="config_update_web",
                level="info",
                source="web",
                actor_id=session["user_id"],
                actor_name=session["display_name"],
                title=f"Cập nhật cấu hình từ Web ({len(changes)} mục)",
                summary=f"{session['display_name']} đã cập nhật: {changed_keys}",
                details={"changes": changes},
                send_to_discord=True,
                respect_ignore_user=False,
                db=l_db,
            )

        def _web_serialize_change(key: str, val: Any) -> Any:
            kind = config.CONFIG_VALIDATION_RULES.get(key, {}).get("type")
            if kind == "id":
                return str(val)
            if kind == "id_list" and isinstance(val, list):
                return [str(x) for x in val]
            if kind == "auto_reply_rules" and isinstance(val, list):
                return serialize_auto_reply_rules_web(val)
            return val

        web_changes = [
            {
                "key": c["key"],
                "old": _web_serialize_change(c["key"], c["old"]),
                "new": _web_serialize_change(c["key"], c["new"]),
            }
            for c in changes
        ]

        return web.json_response(
            {
                "ok": True,
                "changes_count": len(changes),
                "changes": web_changes,
                "config": config.get_web_safe_config(),
            }
        )

    async def handle_reset_config(request: web.Request) -> web.Response:
        session = await auth_mgr.require_admin(request, check_csrf=True)
        try:
            body = await request.json()
        except Exception:
            body = {}
        section = body.get("section")
        if section in ("", "all", None):
            target = None
            label = "all"
        else:
            target = str(section)
            label = target

        try:
            changes = config.reset_setting(target)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)

        if dashboard_server is not None and hasattr(dashboard_server, "_cache_ts"):
            dashboard_server._cache_ts = 0.0

        await emit_log(
            bot,
            guild_id=_guild_id(),
            category="config",
            action="config_reset_web",
            level="warn",
            source="web",
            actor_id=session["user_id"],
            actor_name=session["display_name"],
            title=f"Reset cấu hình từ Web ({label})",
            summary=f"{session['display_name']} đã khôi phục mặc định nhóm '{label}' ({len(changes)} thay đổi).",
            details={"section": label, "changes_count": len(changes)},
            send_to_discord=True,
            respect_ignore_user=False,
            db=l_db,
        )
        return web.json_response({"ok": True, "changes_count": len(changes), "config": config.get_web_safe_config()})

    # --- Audit Logs API ---

    async def handle_get_logs(request: web.Request) -> web.Response:
        await auth_mgr.require_admin(request)
        q = request.query
        page = _parse_optional_int(q.get("page")) or 1
        page_size = _parse_optional_int(q.get("page_size")) or 50
        data = await asyncio.to_thread(
            l_db.query_logs,
            _guild_id(),
            category=q.get("category"),
            action=q.get("action"),
            level=q.get("level"),
            source=q.get("source"),
            user_id=q.get("user_id"),
            channel_id=q.get("channel_id"),
            search=q.get("search"),
            date_from=_parse_date_ts(q.get("date_from"), end_of_day=False),
            date_to=_parse_date_ts(q.get("date_to"), end_of_day=True),
            page=page,
            page_size=page_size,
        )
        return web.json_response(data, headers={"Cache-Control": "no-store"})

    async def handle_get_log_stats(request: web.Request) -> web.Response:
        await auth_mgr.require_admin(request)
        hours = _parse_optional_int(request.query.get("hours")) or 24
        stats = await asyncio.to_thread(l_db.get_log_stats, _guild_id(), hours)
        return web.json_response(stats, headers={"Cache-Control": "no-store"})

    async def handle_export_logs(request: web.Request) -> web.Response:
        await auth_mgr.require_admin(request)
        q = request.query
        fmt = (q.get("format") or "json").lower()
        rows = await asyncio.to_thread(
            l_db.export_logs,
            _guild_id(),
            category=q.get("category"),
            level=q.get("level"),
            source=q.get("source"),
            user_id=q.get("user_id"),
            channel_id=q.get("channel_id"),
            search=q.get("search"),
            date_from=_parse_date_ts(q.get("date_from"), end_of_day=False),
            date_to=_parse_date_ts(q.get("date_to"), end_of_day=True),
            limit=2000,
        )

        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        if fmt == "csv":
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow(
                ["id", "created_at_iso", "category", "action", "level", "source", "actor_id", "actor_name", "target_id", "target_name", "channel_name", "title", "summary", "details"]
            )
            for r in rows:
                writer.writerow(
                    [
                        r["id"],
                        r["created_at_iso"],
                        r["category"],
                        r["action"],
                        r["level"],
                        r["source"],
                        r["actor_id"] or "",
                        r["actor_name"] or "",
                        r["target_id"] or "",
                        r["target_name"] or "",
                        r["channel_name"] or "",
                        r["title"],
                        r["summary"],
                        json.dumps(r["details"], ensure_ascii=False) if r["details"] else "",
                    ]
                )
            return web.Response(
                text=buf.getvalue(),
                content_type="text/csv",
                charset="utf-8",
                headers={"Content-Disposition": f'attachment; filename="audit_logs_{stamp}.csv"'},
            )

        return web.Response(
            text=json.dumps(rows, ensure_ascii=False, indent=2),
            content_type="application/json",
            charset="utf-8",
            headers={"Content-Disposition": f'attachment; filename="audit_logs_{stamp}.json"'},
        )

    # --- Admin Economy & Shop API ---

    async def handle_economy_overview(request: web.Request) -> web.Response:
        await auth_mgr.require_admin(request)
        gid = _guild_id()
        guild = _get_guild()
        summary, top_wallets, shop_items, recent_tx = await asyncio.to_thread(
            lambda: (
                e_db.get_economy_summary(gid),
                e_db.get_leaderboard(gid, sort_by="net_worth", limit=20),
                e_db.list_shop_items(gid, include_disabled=True),
                e_db.get_transactions(gid, page=1, page_size=20)["items"],
            )
        )

        def _resolve_name(uid: str | None) -> str:
            if not uid:
                return "-"
            if guild:
                try:
                    m = guild.get_member(int(uid))
                    if m:
                        return m.display_name
                except ValueError:
                    pass
            return f"Member #{uid[-4:]}"

        for w in top_wallets:
            w["display_name"] = _resolve_name(w["user_id"])
        for tx in recent_tx:
            tx["display_name"] = _resolve_name(tx["user_id"])

        return web.json_response(
            {
                "summary": summary,
                "top_wallets": top_wallets,
                "shop_items": shop_items,
                "recent_transactions": recent_tx,
            },
            headers={"Cache-Control": "no-store"},
        )

    async def handle_economy_adjust(request: web.Request) -> web.Response:
        session = await auth_mgr.require_admin(request, check_csrf=True)
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "Payload JSON không hợp lệ."}, status=400)

        action = str(body.get("action", "")).lower()
        user_id = str(body.get("user_id", "")).strip()
        reason = str(body.get("reason", "")).strip() or "Điều chỉnh từ Admin Web Dashboard"
        try:
            amount = int(body.get("amount", 0))
        except (TypeError, ValueError):
            return web.json_response({"error": "Số tiền không hợp lệ."}, status=400)

        if not user_id.isdigit():
            return web.json_response({"error": "User ID không hợp lệ."}, status=400)

        gid = _guild_id()
        meta = {"admin_id": session["user_id"], "admin_name": session["display_name"], "reason": reason}
        try:
            if action == "give":
                wallet = await asyncio.to_thread(
                    e_db.credit, gid, user_id, amount, tx_type="admin_give", source="admin_web", meta=meta
                )
            elif action == "take":
                wallet = await asyncio.to_thread(
                    e_db.debit, gid, user_id, amount, tx_type="admin_take", source="admin_web", meta=meta, allow_clamp=True
                )
            elif action == "set":
                wallet = await asyncio.to_thread(
                    e_db.set_balance, gid, user_id, amount, source="admin_web", meta=meta
                )
            elif action == "reset":
                wallet = await asyncio.to_thread(
                    e_db.reset_wallet, gid, user_id, source="admin_web", meta=meta
                )
            else:
                return web.json_response({"error": "Action phải là give, take, set hoặc reset."}, status=400)
        except (EconomyError, ValueError) as exc:
            return web.json_response({"error": str(exc)}, status=400)

        if dashboard_server is not None and hasattr(dashboard_server, "_cache_ts"):
            dashboard_server._cache_ts = 0.0

        await emit_log(
            bot,
            guild_id=gid,
            category="economy",
            action=f"admin_web_{action}",
            level="warn",
            source="web",
            actor_id=session["user_id"],
            actor_name=session["display_name"],
            target_id=user_id,
            title=f"Admin Web Economy ({action})",
            summary=f"{session['display_name']} thực hiện {action} ({amount:,}) cho user {user_id}. Lý do: {reason}",
            details={"action": action, "amount": amount, "reason": reason, "wallet_after": wallet},
            send_to_discord=True,
            respect_ignore_user=False,
            db=l_db,
        )
        return web.json_response({"ok": True, "wallet": wallet})

    async def handle_shop_create(request: web.Request) -> web.Response:
        session = await auth_mgr.require_admin(request, check_csrf=True)
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "Payload JSON không hợp lệ."}, status=400)

        gid = _guild_id()
        try:
            created = await asyncio.to_thread(
                e_db.create_shop_item,
                gid,
                name=body.get("name", ""),
                price=int(body.get("price", 0)),
                description=body.get("description", ""),
                item_type=body.get("item_type", "custom"),
                role_id=body.get("role_id") or None,
                stock=int(body.get("stock", -1)),
                max_per_user=int(body.get("max_per_user", 1)),
            )
        except (EconomyError, ValueError, TypeError) as exc:
            return web.json_response({"error": str(exc)}, status=400)

        await emit_log(
            bot,
            guild_id=gid,
            category="economy",
            action="shop_item_create_web",
            level="info",
            source="web",
            actor_id=session["user_id"],
            actor_name=session["display_name"],
            title="Thêm vật phẩm Shop từ Web",
            summary=f"{session['display_name']} tạo vật phẩm '{created['name']}' giá {created['price']:,}.",
            details=created,
            send_to_discord=False,
            respect_ignore_user=False,
            db=l_db,
        )
        return web.json_response({"ok": True, "item": created}, status=201)

    async def handle_shop_update(request: web.Request) -> web.Response:
        session = await auth_mgr.require_admin(request, check_csrf=True)
        item_id = _parse_optional_int(request.match_info.get("item_id"))
        if not item_id:
            return web.json_response({"error": "Item ID không hợp lệ."}, status=400)
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "Payload JSON không hợp lệ."}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"error": "Payload phải là JSON object."}, status=400)

        gid = _guild_id()
        try:
            kwargs: dict[str, Any] = {}
            if "name" in body and body["name"] is not None:
                kwargs["name"] = str(body["name"])
            if "description" in body and body["description"] is not None:
                kwargs["description"] = str(body["description"])
            if "price" in body and body["price"] is not None:
                kwargs["price"] = int(body["price"])
            if "stock" in body and body["stock"] is not None:
                kwargs["stock"] = int(body["stock"])
            if "max_per_user" in body and body["max_per_user"] is not None:
                kwargs["max_per_user"] = int(body["max_per_user"])
            if "enabled" in body and body["enabled"] is not None:
                kwargs["enabled"] = bool(body["enabled"])

            if not kwargs:
                return web.json_response({"error": "Không có trường nào được gửi để cập nhật."}, status=400)

            res = await asyncio.to_thread(e_db.update_shop_item, gid, item_id, **kwargs)
        except (EconomyError, ValueError, TypeError) as exc:
            return web.json_response({"error": str(exc)}, status=400)

        old = res["old"]
        updated = res["item"]
        await emit_log(
            bot,
            guild_id=gid,
            category="economy",
            action="shop_item_update_web",
            level="info",
            source="web",
            actor_id=session["user_id"],
            actor_name=session["display_name"],
            title=f"Cập nhật vật phẩm Shop #{item_id} từ Web",
            summary=f"{session['display_name']} sửa '{updated['name']}' (giá {old['price']:,} → {updated['price']:,}).",
            details={"old": old, "new": updated},
            send_to_discord=False,
            respect_ignore_user=False,
            db=l_db,
        )
        return web.json_response({"ok": True, "item": updated, "old": old})

    async def handle_shop_delete(request: web.Request) -> web.Response:
        session = await auth_mgr.require_admin(request, check_csrf=True)
        item_id = _parse_optional_int(request.match_info.get("item_id"))
        if not item_id:
            return web.json_response({"error": "Item ID không hợp lệ."}, status=400)
        gid = _guild_id()
        deleted = await asyncio.to_thread(e_db.delete_shop_item, gid, item_id)
        if not deleted:
            return web.json_response({"error": "Không tìm thấy vật phẩm."}, status=404)

        await emit_log(
            bot,
            guild_id=gid,
            category="economy",
            action="shop_item_delete_web",
            level="warn",
            source="web",
            actor_id=session["user_id"],
            actor_name=session["display_name"],
            title="Xóa vật phẩm Shop từ Web",
            summary=f"{session['display_name']} đã xóa vật phẩm #{item_id}.",
            details={"item_id": item_id},
            send_to_discord=False,
            respect_ignore_user=False,
            db=l_db,
        )
        return web.json_response({"ok": True})

    async def handle_shop_seed(request: web.Request) -> web.Response:
        session = await auth_mgr.require_admin(request, check_csrf=True)
        gid = _guild_id()
        added = await asyncio.to_thread(e_db.seed_default_shop_items, gid)
        if added > 0:
            await emit_log(
                bot,
                guild_id=gid,
                category="economy",
                action="shop_seed_web",
                level="info",
                source="web",
                actor_id=session["user_id"],
                actor_name=session["display_name"],
                title="Khởi tạo vật phẩm Shop mặc định",
                summary=f"{session['display_name']} đã thêm {added} vật phẩm Power-up mặc định vào Shop.",
                details={"added_count": added},
                send_to_discord=False,
                respect_ignore_user=False,
                db=l_db,
            )
        return web.json_response({"ok": True, "added_count": added})

    # --- Auto-Reply Rules CRUD & Admin Say API ---

    def _auto_reply_snapshot() -> dict[str, Any]:
        ar_cfg = config.get_setting("AUTO_REPLY_CONFIG", {}) or {}
        return {
            "enabled": config.is_feature_enabled("auto_reply", True),
            "default_cooldown_sec": int(ar_cfg.get("default_cooldown_sec", 5)),
            "ignored_channel_ids": [str(x) for x in (ar_cfg.get("ignored_channel_ids") or []) if x],
            "rules": serialize_auto_reply_rules_web(ar_cfg.get("rules") or []),
        }

    async def handle_auto_reply_list(request: web.Request) -> web.Response:
        await auth_mgr.require_admin(request)
        return web.json_response(_auto_reply_snapshot(), headers={"Cache-Control": "no-store"})

    async def handle_auto_reply_create(request: web.Request) -> web.Response:
        session = await auth_mgr.require_admin(request, check_csrf=True)
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "Payload JSON không hợp lệ."}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"error": "Payload phải là JSON object."}, status=400)

        current_rules = list(config.get_nested("AUTO_REPLY_CONFIG.rules", []) or [])
        existing_ids = {str(r.get("id", "")) for r in current_rules if isinstance(r, dict)}
        try:
            new_rule = normalize_auto_reply_rule(body, existing_ids=existing_ids)
            if new_rule["id"] in existing_ids:
                raise ValueError(f"Mã quy tắc '{new_rule['id']}' đã tồn tại.")
            updated_rules = current_rules + [new_rule]
            config.set_nested("AUTO_REPLY_CONFIG.rules", updated_rules)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)

        await emit_log(
            bot,
            guild_id=_guild_id(),
            category="config",
            action="auto_reply_create_web",
            level="info",
            source="web",
            actor_id=session["user_id"],
            actor_name=session["display_name"],
            title=f"Thêm quy tắc Auto-Reply ({new_rule['id']})",
            summary=f"{session['display_name']} đã thêm quy tắc '{new_rule['name'] or new_rule['trigger'] or new_rule['action_type']}'.",
            details={"rule": serialize_auto_reply_rule_web(new_rule)},
            send_to_discord=False,
            respect_ignore_user=False,
            db=l_db,
        )
        snap = _auto_reply_snapshot()
        return web.json_response(
            {"ok": True, "rule": serialize_auto_reply_rule_web(new_rule), **snap},
            status=201,
        )

    async def handle_auto_reply_update(request: web.Request) -> web.Response:
        session = await auth_mgr.require_admin(request, check_csrf=True)
        rule_id = (request.match_info.get("rule_id") or "").strip()
        if not rule_id:
            return web.json_response({"error": "Thiếu mã quy tắc."}, status=400)
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "Payload JSON không hợp lệ."}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"error": "Payload phải là JSON object."}, status=400)

        current_rules = list(config.get_nested("AUTO_REPLY_CONFIG.rules", []) or [])
        target_idx = next(
            (i for i, r in enumerate(current_rules) if isinstance(r, dict) and str(r.get("id")) == rule_id),
            None,
        )
        if target_idx is None:
            return web.json_response({"error": f"Không tìm thấy quy tắc '{rule_id}'."}, status=404)

        old_rule = dict(current_rules[target_idx])
        merged = dict(old_rule)
        merged.update(body)
        merged["id"] = rule_id

        try:
            updated_rule = normalize_auto_reply_rule(merged, fallback_id=rule_id)
            updated_rules = list(current_rules)
            updated_rules[target_idx] = updated_rule
            config.set_nested("AUTO_REPLY_CONFIG.rules", updated_rules)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)

        await emit_log(
            bot,
            guild_id=_guild_id(),
            category="config",
            action="auto_reply_update_web",
            level="info",
            source="web",
            actor_id=session["user_id"],
            actor_name=session["display_name"],
            title=f"Cập nhật quy tắc Auto-Reply ({rule_id})",
            summary=f"{session['display_name']} đã cập nhật quy tắc '{updated_rule['name'] or updated_rule['trigger'] or updated_rule['action_type']}'.",
            details={
                "old": serialize_auto_reply_rule_web(old_rule),
                "new": serialize_auto_reply_rule_web(updated_rule),
            },
            send_to_discord=False,
            respect_ignore_user=False,
            db=l_db,
        )
        snap = _auto_reply_snapshot()
        return web.json_response({"ok": True, "rule": serialize_auto_reply_rule_web(updated_rule), **snap})

    async def handle_auto_reply_delete(request: web.Request) -> web.Response:
        session = await auth_mgr.require_admin(request, check_csrf=True)
        rule_id = (request.match_info.get("rule_id") or "").strip()
        if not rule_id:
            return web.json_response({"error": "Thiếu mã quy tắc."}, status=400)

        current_rules = list(config.get_nested("AUTO_REPLY_CONFIG.rules", []) or [])
        deleted_rule = next(
            (r for r in current_rules if isinstance(r, dict) and str(r.get("id")) == rule_id),
            None,
        )
        if deleted_rule is None:
            return web.json_response({"error": f"Không tìm thấy quy tắc '{rule_id}'."}, status=404)

        updated_rules = [r for r in current_rules if not (isinstance(r, dict) and str(r.get("id")) == rule_id)]
        config.set_nested("AUTO_REPLY_CONFIG.rules", updated_rules)

        await emit_log(
            bot,
            guild_id=_guild_id(),
            category="config",
            action="auto_reply_delete_web",
            level="warn",
            source="web",
            actor_id=session["user_id"],
            actor_name=session["display_name"],
            title=f"Xóa quy tắc Auto-Reply ({rule_id})",
            summary=f"{session['display_name']} đã xóa quy tắc '{deleted_rule.get('name') or deleted_rule.get('trigger') or rule_id}'.",
            details={"deleted": serialize_auto_reply_rule_web(deleted_rule)},
            send_to_discord=False,
            respect_ignore_user=False,
            db=l_db,
        )
        return web.json_response({"ok": True, **_auto_reply_snapshot()})

    async def handle_admin_say(request: web.Request) -> web.Response:
        session = await auth_mgr.require_admin(request, check_csrf=True)
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "Payload JSON không hợp lệ."}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"error": "Payload phải là JSON object."}, status=400)

        channel_id_raw = str(body.get("channel_id") or "").strip()
        content = str(body.get("message") or "").strip()
        reply_to_raw = str(body.get("reply_to") or "").strip()
        allow_mentions = bool(body.get("allow_mentions", False))

        if not content:
            return web.json_response({"error": "Nội dung tin nhắn không được để trống."}, status=400)
        if len(content) > 2000:
            return web.json_response({"error": "Nội dung tin nhắn vượt quá 2000 ký tự."}, status=400)

        try:
            link_ch_id, reply_msg_id = parse_reply_target(reply_to_raw)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)

        if not channel_id_raw or channel_id_raw == "0":
            if link_ch_id is not None:
                channel_id = link_ch_id
            else:
                return web.json_response({"error": "Vui lòng chọn kênh muốn gửi tin nhắn."}, status=400)
        elif channel_id_raw.isdigit():
            channel_id = int(channel_id_raw)
        else:
            return web.json_response({"error": "Channel ID không hợp lệ."}, status=400)

        if link_ch_id is not None and link_ch_id != channel_id:
            return web.json_response(
                {"error": "Link tin nhắn reply_to không khớp với kênh đã chọn."},
                status=400,
            )

        guild = _get_guild()
        if guild is None:
            return web.json_response({"error": "Bot chưa kết nối server Discord."}, status=503)

        resolver = getattr(guild, "get_channel_or_thread", None)
        target_channel = resolver(channel_id) if callable(resolver) else guild.get_channel(channel_id)
        if target_channel is None or not hasattr(target_channel, "send"):
            return web.json_response({"error": "Không tìm thấy kênh văn bản hợp lệ trong server."}, status=404)
        if config.is_log_exempt_channel(channel_id):
            return web.json_response({"error": "Không thể gửi vào kênh này từ Web Dashboard."}, status=403)

        allowed_mentions = (
            disnake.AllowedMentions.all()
            if allow_mentions
            else disnake.AllowedMentions(everyone=False, roles=False, users=True, replied_user=True)
        )
        send_kwargs: dict[str, Any] = {
            "content": content,
            "allowed_mentions": allowed_mentions,
        }
        if reply_msg_id is not None:
            send_kwargs["reference"] = disnake.MessageReference(
                message_id=reply_msg_id,
                channel_id=channel_id,
                guild_id=guild.id,
                fail_if_not_exists=False,
            )

        try:
            sent = await target_channel.send(**send_kwargs)
        except disnake.Forbidden:
            return web.json_response({"error": "Bot không có quyền gửi tin nhắn tại kênh đã chọn."}, status=403)
        except Exception as exc:
            return web.json_response({"error": f"Không thể gửi tin nhắn: {exc}"}, status=500)

        await emit_log(
            bot,
            guild_id=_guild_id(),
            category="moderation",
            action="admin_say_web",
            level="info",
            source="web",
            actor_id=session["user_id"],
            actor_name=session["display_name"],
            channel=target_channel,
            title="Bot nói thay Admin (Web Dashboard)",
            summary=f"{session['display_name']} cho bot gửi tin tại #{getattr(target_channel, 'name', channel_id)}.",
            details={
                "content": content[:500],
                "reply_to_message_id": str(reply_msg_id) if reply_msg_id else None,
                "allow_mentions": allow_mentions,
                "sent_message_id": str(getattr(sent, "id", "")),
                "jump_url": getattr(sent, "jump_url", None),
            },
            send_to_discord=False,
            respect_ignore_user=False,
            db=l_db,
        )
        return web.json_response(
            {
                "ok": True,
                "channel_id": str(channel_id),
                "message_id": str(getattr(sent, "id", "")),
                "jump_url": getattr(sent, "jump_url", None),
            }
        )

    # --- Register Routes ---
    app.router.add_get("/admin", handle_admin_index)
    app.router.add_get("/admin/", handle_admin_index)
    if ADMIN_STATIC_DIR.exists():
        app.router.add_static("/admin/static", ADMIN_STATIC_DIR, show_index=False)

    app.router.add_get("/admin/magic", handle_magic_login)
    app.router.add_get("/admin/auth/discord", handle_oauth_start)
    app.router.add_get("/admin/auth/callback", handle_oauth_callback)

    app.router.add_get("/api/admin/me", handle_me)
    app.router.add_post("/api/admin/auth/otp", handle_otp_login)
    app.router.add_post("/api/admin/logout", handle_logout)

    app.router.add_get("/api/admin/discord-meta", handle_discord_meta)
    app.router.add_get("/api/admin/config", handle_get_config)
    app.router.add_put("/api/admin/config", handle_put_config)
    app.router.add_post("/api/admin/config/reset", handle_reset_config)

    app.router.add_get("/api/admin/logs", handle_get_logs)
    app.router.add_get("/api/admin/logs/stats", handle_get_log_stats)
    app.router.add_get("/api/admin/logs/export", handle_export_logs)

    app.router.add_get("/api/admin/economy/overview", handle_economy_overview)
    app.router.add_post("/api/admin/economy/adjust", handle_economy_adjust)
    app.router.add_post("/api/admin/economy/shop", handle_shop_create)
    app.router.add_post("/api/admin/economy/shop/seed", handle_shop_seed)
    app.router.add_patch("/api/admin/economy/shop/{item_id}", handle_shop_update)
    app.router.add_put("/api/admin/economy/shop/{item_id}", handle_shop_update)
    app.router.add_delete("/api/admin/economy/shop/{item_id}", handle_shop_delete)

    app.router.add_get("/api/admin/auto-replies", handle_auto_reply_list)
    app.router.add_post("/api/admin/auto-replies", handle_auto_reply_create)
    app.router.add_patch("/api/admin/auto-replies/{rule_id}", handle_auto_reply_update)
    app.router.add_put("/api/admin/auto-replies/{rule_id}", handle_auto_reply_update)
    app.router.add_delete("/api/admin/auto-replies/{rule_id}", handle_auto_reply_delete)
    app.router.add_post("/api/admin/say", handle_admin_say)
