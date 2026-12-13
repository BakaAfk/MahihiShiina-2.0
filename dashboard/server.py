"""Read-only, public-safe aiohttp web dashboard server embedded inside the Discord bot.

Designed for Wispbyte / Pterodactyl port allocations (e.g. 78.154.103.37:14640).
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import time
from typing import Any

from aiohttp import web
import disnake
from disnake.ext import commands

import config
from dashboard.admin_routes import register_admin_routes
from dashboard.maimai.routes import register_maimai_routes
from utils.activity_db import get_activity_db
from utils.economy_db import get_economy_db

STATIC_DIR = Path(__file__).resolve().parent / "static"


def _apply_security_headers(request: web.Request, response: web.StreamResponse) -> None:
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    img_sources = "'self' data: https://cdn.discordapp.com https://media.discordapp.net"
    if request.path.startswith("/maimai"):
        img_sources += " https://dp4p6x0xfi5o9.cloudfront.net"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        f"img-src {img_sources}; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com; "
        "script-src 'self'; "
        "connect-src 'self';"
    )


@web.middleware
async def security_headers_middleware(request: web.Request, handler):
    try:
        response = await handler(request)
    except web.HTTPException as exc:
        _apply_security_headers(request, exc)
        raise
    _apply_security_headers(request, response)
    return response


class DashboardServer:
    """Serves static UI and cached public-safe server statistics JSON."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.db = get_activity_db()
        self.economy_db = get_economy_db()
        self.runner: web.AppRunner | None = None
        self.site: web.TCPSite | None = None
        self._cache_payload: dict[str, Any] | None = None
        self._cache_ts: float = 0.0
        self._cache_ttl: float = 5.0

    def resolve_bind(self) -> tuple[str, int]:
        host = os.getenv("DASHBOARD_HOST") or getattr(config, "DASHBOARD_HOST", "0.0.0.0")
        port_raw = (
            os.getenv("SERVER_PORT")
            or os.getenv("DASHBOARD_PORT")
            or str(getattr(config, "DASHBOARD_PORT", 14640))
        )
        try:
            port = int(port_raw)
        except ValueError:
            port = 14640
        return host, port

    def _get_target_guild(self) -> disnake.Guild | None:
        guild = self.bot.get_guild(config.GUILD_ID)
        if guild is not None:
            return guild
        return self.bot.guilds[0] if self.bot.guilds else None

    def _load_afk_ids(self) -> set[str]:
        afk_cog = self.bot.get_cog("AFK")
        if afk_cog is not None and isinstance(getattr(afk_cog, "afk_users", None), dict):
            return set(afk_cog.afk_users.keys())
        afk_path = Path(__file__).resolve().parents[1] / "cogs" / "AFK" / "afks.json"
        if afk_path.exists():
            try:
                data = json.loads(afk_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return set(data.keys())
            except Exception:
                pass
        return set()

    def _load_karuta_server_records(self, guild: disnake.Guild) -> list[dict[str, Any]]:
        path = Path(config.SERVER_RECORD_FILE)
        if not path.exists():
            return []
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return []
        if not isinstance(raw, list):
            return []

        label_map = {
            "fastest_grab": ("Fastest Grab", "s"),
            "slowest_grab": ("Slowest Grab", "s"),
            "burn_highest": ("Highest Burn", ""),
        }
        items: list[dict[str, Any]] = []
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            cat = str(entry.get("category", "unknown"))
            label, unit = label_map.get(cat, (cat, ""))
            uid = entry.get("userid")
            member = guild.get_member(int(uid)) if isinstance(uid, int) else None
            display_name = member.display_name if member else f"Member #{str(uid)[-4:]}" if uid else "Unknown"
            avatar = member.display_avatar.url if member else None
            items.append(
                {
                    "category": cat,
                    "label": label,
                    "value": entry.get("value"),
                    "unit": unit,
                    "cardcode": entry.get("cardcode"),
                    "holder_name": display_name,
                    "holder_avatar": avatar,
                }
            )
        return items

    def _load_truong_leaderboard(self, guild: disnake.Guild, limit: int = 10) -> list[dict[str, Any]]:
        path = Path(config.TRUONG_COUNTER_FILE)
        if not path.exists():
            return []
        counts: dict[int, int] = {}
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                parts = line.split()
                if len(parts) == 2:
                    counts[int(parts[0])] = int(parts[1])
        except Exception:
            return []

        ranked = sorted(counts.items(), key=lambda x: x[1], reverse=True)[:limit]
        results: list[dict[str, Any]] = []
        for rank, (uid, count) in enumerate(ranked, start=1):
            member = guild.get_member(uid)
            results.append(
                {
                    "rank": rank,
                    "name": member.display_name if member else f"Former Member",
                    "avatar": member.display_avatar.url if member else None,
                    "count": count,
                }
            )
        return results

    def _role_hex(self, role: disnake.Role | None) -> str:
        if role is None or role.color.value == 0:
            return "#94a3b8"
        return f"#{role.color.value:06x}"

    async def build_snapshot(self) -> dict[str, Any]:
        now_ts = time.time()
        if self._cache_payload is not None and (now_ts - self._cache_ts) < self._cache_ttl:
            return self._cache_payload

        guild = self._get_target_guild()
        start_time = getattr(self.bot, "start_time", now_ts)
        bot_info = {
            "ready": self.bot.is_ready(),
            "name": self.bot.user.display_name if self.bot.user else "MahihiShiina 2.0",
            "avatar": self.bot.user.display_avatar.url if self.bot.user else None,
            "uptime_seconds": max(0, int(now_ts - start_time)),
            "latency_ms": round(self.bot.latency * 1000) if self.bot.latency == self.bot.latency else 0,
        }

        if guild is None:
            payload = {
                "ready": False,
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "bot": bot_info,
                "server": None,
                "members": [],
                "charts": {"daily": [], "hourly": []},
                "leaderboards": {},
                "voice_live": [],
                "roles": [],
            }
            return payload

        # Fetch aggregate DB metrics off the event loop
        (
            member_stats,
            daily_series_90,
            monthly_series,
            daily_analytics,
            hourly_series,
            top_channels,
            top_voice_channels,
            totals,
            content_totals,
            top_emojis,
            top_domains,
            top_commands,
            top_pairs_raw,
            member_flow,
            dashboard_badges,
            cultivation_map,
        ) = await asyncio.to_thread(
            lambda: (
                self.db.get_all_member_stats(guild.id),
                self.db.get_guild_daily_series(guild.id, 90),
                self.db.get_guild_monthly_series(guild.id, 24),
                self.db.get_guild_daily_analytics(guild.id),
                self.db.get_guild_hourly_series(guild.id),
                self.db.get_public_channel_stats(guild.id, 8),
                self.db.get_guild_top_voice_channels(guild.id, 8),
                self.db.get_guild_totals(guild.id),
                self.db.get_guild_content_totals(guild.id),
                self.db.get_guild_top_emojis(guild.id, 12),
                self.db.get_guild_top_domains(guild.id, 8),
                self.db.get_guild_top_commands(guild.id, 8),
                self.db.get_guild_top_pairs(guild.id, 10),
                self.db.get_guild_member_flow_summary(guild.id, 30),
                self.economy_db.get_all_dashboard_badges(guild.id),
                self.economy_db.get_all_cultivation_summaries(guild.id),
            )
        )
        daily_series = daily_series_90[-14:]

        # Include live ongoing voice sessions into member voice totals for accuracy
        tracker_cog = self.bot.get_cog("ActivityTracker")
        live_voice_map: dict[int, int] = {}
        live_stream_map: dict[int, int] = {}
        if tracker_cog is not None and hasattr(tracker_cog, "voice_sessions"):
            for (g_id, u_id), sess in list(tracker_cog.voice_sessions.items()):
                if g_id != guild.id:
                    continue
                if isinstance(sess, dict):
                    live_voice_map[u_id] = max(0, int(now_ts - float(sess.get("started", now_ts))))
                    if sess.get("stream_started"):
                        live_stream_map[u_id] = max(0, int(now_ts - float(sess["stream_started"])))
                else:
                    live_voice_map[u_id] = max(0, int(now_ts - float(sess)))

        afk_ids = self._load_afk_ids()
        now_dt = datetime.now(timezone.utc)

        humans: list[disnake.Member] = []
        bot_count = 0
        presence = {"online": 0, "idle": 0, "dnd": 0, "offline": 0}

        for m in guild.members:
            if m.bot:
                bot_count += 1
                continue
            humans.append(m)
            st = str(m.status).lower()
            if st in presence:
                presence[st] += 1
            else:
                presence["offline"] += 1

        # Live voice & stage channels (all channels, both public and private)
        voice_live: list[dict[str, Any]] = []
        voice_member_ids: set[int] = set()
        for vc in list(guild.voice_channels) + list(getattr(guild, "stage_channels", [])):
            vc_humans = [m for m in vc.members if not m.bot]
            if not vc_humans:
                continue
            for m in vc_humans:
                voice_member_ids.add(m.id)
            voice_live.append(
                {
                    "name": vc.name,
                    "count": len(vc_humans),
                    "members": [
                        {
                            "name": m.display_name,
                            "avatar": m.display_avatar.url,
                            "muted": bool(m.voice and (m.voice.self_mute or m.voice.mute)),
                            "streaming": bool(m.voice and m.voice.self_stream),
                        }
                        for m in vc_humans[:12]
                    ],
                }
            )

        members_data: list[dict[str, Any]] = []
        tenure_days_list: list[int] = []

        for m in humans:
            stat = member_stats.get(str(m.id), {})
            extra_voice = live_voice_map.get(m.id, 0)
            total_voice_sec = int(stat.get("voice_seconds", 0)) + extra_voice

            if m.joined_at:
                days_in_server = max(0, (now_dt - m.joined_at).days)
                joined_iso = m.joined_at.date().isoformat()
                tenure_days_list.append(days_in_server)
            else:
                days_in_server = 0
                joined_iso = None

            account_age_days = max(0, (now_dt - m.created_at).days)

            # Top visible non-default role
            visible_roles = [r for r in reversed(m.roles) if not r.is_default()]
            top_role = visible_roles[0] if visible_roles else None

            m_content = stat.get("content") or {
                "text_only": 0,
                "images": 0,
                "videos": 0,
                "files": 0,
                "stickers": 0,
                "links": 0,
                "replies": 0,
                "mentions": 0,
                "voice_msgs": 0,
                "word_count": 0,
                "char_count": 0,
                "max_msg_chars": 0,
                "reactions_received": 0,
                "reactions_given": 0,
                "max_msg_reactions": 0,
                "edits_count": 0,
                "deletes_count": 0,
                "commands_used": 0,
                "voice_sessions": 0,
                "voice_stream_seconds": 0,
            }
            media_total = int(m_content.get("images", 0)) + int(m_content.get("videos", 0))
            total_stream_sec = int(m_content.get("voice_stream_seconds", 0)) + live_stream_map.get(m.id, 0)

            partner = stat.get("top_partner")
            partner_name = None
            partner_count = 0
            if partner and partner.get("user_id"):
                try:
                    pm = guild.get_member(int(partner["user_id"]))
                    partner_name = pm.display_name if pm else f"Member #{str(partner['user_id'])[-4:]}"
                    partner_count = int(partner.get("count", 0))
                except Exception:
                    pass

            members_data.append(
                {
                    "name": m.display_name,
                    "username": m.name,
                    "avatar": m.display_avatar.url,
                    "status": str(m.status).lower(),
                    "is_afk": str(m.id) in afk_ids,
                    "in_voice": m.id in voice_member_ids,
                    "is_booster": m.premium_since is not None,
                    "dashboard_badge": dashboard_badges.get(str(m.id)),
                    "cultivation": cultivation_map.get(str(m.id)),
                    "top_role": top_role.name if top_role else "Member",
                    "role_color": self._role_hex(top_role),
                    "role_count": len(visible_roles),
                    "joined_at": joined_iso,
                    "days_in_server": days_in_server,
                    "account_age_days": account_age_days,
                    "messages": int(stat.get("message_count", 0)),
                    "messages_7d": int(stat.get("messages_7d", 0)),
                    "voice_seconds": total_voice_sec,
                    "voice_stream_seconds": total_stream_sec,
                    "active_days": int(stat.get("active_days", 0)),
                    "longest_streak": int(stat.get("longest_streak", 0)),
                    "current_streak": int(stat.get("current_streak", 0)),
                    "best_day": stat.get("best_day"),
                    "daily_14d": stat.get("daily_14d") or [],
                    "first_message_date": stat.get("first_message_date"),
                    "last_active_date": stat.get("last_message_date"),
                    "hourly": stat.get("hourly") or [0] * 24,
                    "peak_hour": stat.get("peak_hour"),
                    "chronotype": stat.get("chronotype") or "Chưa xác định",
                    "night_messages": int(stat.get("night_messages", 0)),
                    "favorite_channel": stat.get("favorite_channel"),
                    "content": m_content,
                    "media_total": media_total,
                    "avg_words_per_msg": float(stat.get("avg_words_per_msg", 0.0)),
                    "mentioned_count": int(stat.get("mentioned_count", 0)),
                    "reactions_received": int(m_content.get("reactions_received", 0)),
                    "reactions_given": int(m_content.get("reactions_given", 0)),
                    "top_partner_name": partner_name,
                    "top_partner_count": partner_count,
                    "top_emojis": stat.get("top_emojis") or [],
                    "total_emojis_used": int(stat.get("total_emojis_used", 0)),
                }
            )

        avg_tenure_days = round(sum(tenure_days_list) / len(tenure_days_list)) if tenure_days_list else 0

        # Role distribution (top 10 non-managed roles with humans)
        role_dist: list[dict[str, Any]] = []
        for role in sorted(guild.roles, key=lambda r: r.position, reverse=True):
            if role.is_default() or role.managed:
                continue
            human_count = sum(1 for m in role.members if not m.bot)
            if human_count > 0:
                role_dist.append(
                    {
                        "name": role.name,
                        "color": self._role_hex(role),
                        "count": human_count,
                    }
                )
        role_dist = role_dist[:10]

        text_channel_count = len(guild.text_channels) + len(getattr(guild, "forum_channels", []))
        voice_channel_count = len(guild.voice_channels) + len(getattr(guild, "stage_channels", []))
        server_age_days = max(0, (now_dt - guild.created_at).days)

        # Leaderboards
        top_chatters = sorted(
            [m for m in members_data if m["messages"] > 0],
            key=lambda x: x["messages"],
            reverse=True,
        )[:10]
        top_voice = sorted(
            [m for m in members_data if m["voice_seconds"] > 0],
            key=lambda x: x["voice_seconds"],
            reverse=True,
        )[:10]
        top_veterans = sorted(
            members_data,
            key=lambda x: x["days_in_server"],
            reverse=True,
        )[:10]
        top_night_owls = sorted(
            [m for m in members_data if m["night_messages"] > 0],
            key=lambda x: x["night_messages"],
            reverse=True,
        )[:10]
        top_media = sorted(
            [m for m in members_data if m["media_total"] > 0],
            key=lambda x: x["media_total"],
            reverse=True,
        )[:10]
        top_replies = sorted(
            [m for m in members_data if m["content"].get("replies", 0) > 0],
            key=lambda x: x["content"].get("replies", 0),
            reverse=True,
        )[:10]
        top_streaks = sorted(
            [m for m in members_data if m["longest_streak"] > 0],
            key=lambda x: (x["longest_streak"], x["current_streak"], x["active_days"]),
            reverse=True,
        )[:10]
        top_best_days = sorted(
            [m for m in members_data if m["best_day"] is not None],
            key=lambda x: x["best_day"]["messages"],
            reverse=True,
        )[:10]
        top_emoji_users = sorted(
            [m for m in members_data if m["total_emojis_used"] > 0],
            key=lambda x: x["total_emojis_used"],
            reverse=True,
        )[:10]
        top_reactions = sorted(
            [m for m in members_data if m["reactions_received"] > 0],
            key=lambda x: x["reactions_received"],
            reverse=True,
        )[:10]
        top_mentioned = sorted(
            [m for m in members_data if m["mentioned_count"] > 0],
            key=lambda x: x["mentioned_count"],
            reverse=True,
        )[:10]
        top_writers = sorted(
            [m for m in members_data if m["messages"] >= 20 and m["avg_words_per_msg"] > 0],
            key=lambda x: x["avg_words_per_msg"],
            reverse=True,
        )[:10]
        top_streamers = sorted(
            [m for m in members_data if m["voice_stream_seconds"] > 0],
            key=lambda x: x["voice_stream_seconds"],
            reverse=True,
        )[:10]

        # Resolve display names for Top Interaction Pairs (Besties)
        top_pairs = []
        for p in top_pairs_raw:
            ma = guild.get_member(int(p["user_a"]))
            mb = guild.get_member(int(p["user_b"]))
            top_pairs.append(
                {
                    "name_a": ma.display_name if ma else f"Member #{str(p['user_a'])[-4:]}",
                    "avatar_a": ma.display_avatar.url if ma else None,
                    "name_b": mb.display_name if mb else f"Member #{str(p['user_b'])[-4:]}",
                    "avatar_b": mb.display_avatar.url if mb else None,
                    "replies": p["replies"],
                    "mentions": p["mentions"],
                    "total": p["total"],
                }
            )

        # Chronotype distribution across active members
        chronotype_buckets = {
            "Cú đêm (00h-04h)": 0,
            "Dậy sớm (05h-08h)": 0,
            "Ban ngày (09h-17h)": 0,
            "Buổi tối (18h-23h)": 0,
        }
        for m in members_data:
            if m["chronotype"] in chronotype_buckets:
                chronotype_buckets[m["chronotype"]] += 1
        chronotype_dist = [{"label": k, "count": v} for k, v in chronotype_buckets.items()]

        karuta_records = await asyncio.to_thread(self._load_karuta_server_records, guild)
        truong_top = await asyncio.to_thread(self._load_truong_leaderboard, guild, 10)
        eco_summary, eco_richest_raw, eco_casino_raw = await asyncio.to_thread(
            lambda: (
                self.economy_db.get_economy_summary(guild.id),
                self.economy_db.get_leaderboard(guild.id, sort_by="net_worth", limit=10),
                self.economy_db.get_leaderboard(guild.id, sort_by="casino_profit", limit=10),
            )
        )

        def _fmt_eco_row(w: dict[str, Any]) -> dict[str, Any]:
            uid = int(w["user_id"])
            m = guild.get_member(uid)
            return {
                "name": m.display_name if m else f"Member #{w['user_id'][-4:]}",
                "avatar": m.display_avatar.url if m else None,
                "balance": w["balance"],
                "bank": w["bank"],
                "net_worth": w["net_worth"],
                "casino_net": w["casino_net"],
                "games_played": w["games_played"],
                "win_rate": w["win_rate"],
            }

        eco_richest = [_fmt_eco_row(w) for w in eco_richest_raw]
        eco_casino_winners = [_fmt_eco_row(w) for w in eco_casino_raw]

        live_extra_total_voice = sum(live_voice_map.values())
        backfill_info = dict(totals.get("backfill") or {})
        if tracker_cog is not None and hasattr(tracker_cog, "get_live_backfill_telemetry"):
            backfill_info.update(tracker_cog.get_live_backfill_telemetry(guild.id))
        else:
            backfill_info.setdefault("running", False)
            backfill_info.setdefault("paused", False)
            backfill_info.setdefault("current_channel", None)
            backfill_info.setdefault("current_channel_id", None)
            backfill_info.setdefault("current_channel_scanned", 0)
            backfill_info.setdefault("current_cursor_date", None)
            backfill_info.setdefault("elapsed_seconds", 0)
            backfill_info.setdefault("session_scanned", 0)
            backfill_info.setdefault("msgs_per_sec", 0.0)
            backfill_info.setdefault("note", "")

        payload = {
            "ready": True,
            "generated_at": now_dt.isoformat(),
            "bot": bot_info,
            "server": {
                "name": guild.name,
                "description": guild.description or "Cộng đồng Discord • Public Server Telemetry",
                "icon": guild.icon.url if guild.icon else None,
                "banner": guild.banner.url if guild.banner else None,
                "created_at": guild.created_at.date().isoformat(),
                "age_days": server_age_days,
                "human_count": len(humans),
                "bot_count": bot_count,
                "online_now": presence["online"] + presence["idle"] + presence["dnd"],
                "presence": presence,
                "afk_count": sum(1 for m in members_data if m["is_afk"]),
                "in_voice_now": len(voice_member_ids),
                "boost_tier": guild.premium_tier,
                "boost_count": guild.premium_subscription_count,
                "text_channels": text_channel_count,
                "voice_channels": voice_channel_count,
                "public_text_channels": text_channel_count,
                "public_voice_channels": voice_channel_count,
                "emoji_count": len(guild.emojis),
                "avg_tenure_days": avg_tenure_days,
                "total_messages": totals["total_messages"],
                "messages_today": totals["messages_today"],
                "active_today": totals["active_today"],
                "total_voice_seconds": totals["total_voice_seconds"] + live_extra_total_voice,
                "tracking_started_at": totals["tracking_started_at"],
                "peak_day": daily_analytics.get("peak_day"),
                "avg_daily_messages": daily_analytics.get("avg_daily_messages", 0.0),
                "active_days_total": daily_analytics.get("active_days_total", 0),
                "total_words": int(content_totals.get("word_count", 0)),
                "avg_words_per_msg": (
                    round(content_totals.get("word_count", 0) / totals["total_messages"], 1)
                    if totals["total_messages"] > 0
                    else 0.0
                ),
                "total_reactions": int(content_totals.get("reactions_received", 0)),
                "joins_30d": member_flow.get("joins_30d", 0),
                "leaves_30d": member_flow.get("leaves_30d", 0),
                "backfill": backfill_info,
            },
            "members": members_data,
            "charts": {
                "daily": daily_series,
                "daily_90d": daily_series_90,
                "monthly": monthly_series,
                "weekdays": daily_analytics.get("weekdays", []),
                "hourly": hourly_series,
                "content": content_totals,
                "chronotypes": chronotype_dist,
                "top_emojis": top_emojis,
                "top_domains": top_domains,
                "top_commands": top_commands,
                "top_voice_channels": top_voice_channels,
            },
            "leaderboards": {
                "chatters": top_chatters,
                "voice": top_voice,
                "veterans": top_veterans,
                "night_owls": top_night_owls,
                "media": top_media,
                "replies": top_replies,
                "streaks": top_streaks,
                "best_days": top_best_days,
                "emoji_users": top_emoji_users,
                "reactions": top_reactions,
                "mentioned": top_mentioned,
                "writers": top_writers,
                "streamers": top_streamers,
                "pairs": top_pairs,
                "channels": top_channels,
                "karuta": karuta_records,
                "truong": truong_top,
                "richest": eco_richest,
                "casino_winners": eco_casino_winners,
            },
            "economy": eco_summary,
            "voice_live": voice_live,
            "roles": role_dist,
        }

        self._cache_payload = payload
        self._cache_ts = now_ts
        return payload

    async def handle_index(self, request: web.Request) -> web.StreamResponse:
        return web.FileResponse(STATIC_DIR / "index.html")

    async def handle_health(self, request: web.Request) -> web.Response:
        return web.json_response(
            {
                "status": "ok",
                "bot_ready": self.bot.is_ready(),
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        )

    async def handle_stats(self, request: web.Request) -> web.Response:
        data = await self.build_snapshot()
        return web.json_response(data, headers={"Cache-Control": "public, max-age=5"})

    async def handle_recap(self, request: web.Request) -> web.Response:
        guild = self._get_target_guild()
        if guild is None:
            return web.json_response({"ready": False, "error": "Guild not ready"}, status=503)

        year_raw = request.query.get("year")
        try:
            year = int(year_raw) if year_raw else datetime.now(timezone.utc).year
        except ValueError:
            return web.json_response({"error": "Invalid year parameter"}, status=400)

        recap = await asyncio.to_thread(self.db.get_yearly_recap, guild.id, year)
        # Resolve member display names & avatars safely
        enriched_members = []
        for entry in recap.get("members", []):
            uid = int(entry["user_id"])
            m = guild.get_member(uid)
            enriched_members.append(
                {
                    "name": m.display_name if m else f"Member #{str(uid)[-4:]}",
                    "avatar": m.display_avatar.url if m else None,
                    "messages": entry["messages"],
                    "voice_seconds": entry["voice_seconds"],
                    "active_days": entry["active_days"],
                    "longest_streak": entry.get("longest_streak", 0),
                    "best_day": entry.get("best_day"),
                    "peak_hour": entry["peak_hour"],
                    "chronotype": entry["chronotype"],
                    "night_messages": entry["night_messages"],
                    "hourly": entry["hourly"],
                    "content": entry["content"],
                    "avg_words_per_msg": entry.get("avg_words_per_msg", 0.0),
                    "favorite_channel": entry["favorite_channel"],
                    "top_emojis": entry.get("top_emojis", []),
                }
            )
        recap["members"] = enriched_members
        recap["top_pairs"] = [
            {
                "name_a": (guild.get_member(int(p["user_a"])).display_name if guild.get_member(int(p["user_a"])) else f"Member #{str(p['user_a'])[-4:]}"),
                "name_b": (guild.get_member(int(p["user_b"])).display_name if guild.get_member(int(p["user_b"])) else f"Member #{str(p['user_b'])[-4:]}"),
                "replies": p["replies"],
                "mentions": p["mentions"],
                "total": p["total"],
            }
            for p in recap.get("top_pairs", [])
        ]
        recap["server_name"] = guild.name
        return web.json_response(recap, headers={"Cache-Control": "public, max-age=30"})

    def create_app(self) -> web.Application:
        app = web.Application(
            middlewares=[security_headers_middleware],
            client_max_size=6 * 1024 * 1024,
        )
        app.router.add_get("/", self.handle_index)
        app.router.add_get("/api/health", self.handle_health)
        app.router.add_get("/api/stats", self.handle_stats)
        app.router.add_get("/api/recap", self.handle_recap)
        app.router.add_static("/static", STATIC_DIR, show_index=False)
        register_maimai_routes(app)
        register_admin_routes(app, self.bot, self)
        return app

    async def start(self) -> tuple[str, int]:
        if self.runner is not None:
            return self.resolve_bind()
        host, port = self.resolve_bind()
        app = self.create_app()
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        self.site = web.TCPSite(self.runner, host=host, port=port)
        await self.site.start()
        return host, port

    async def stop(self) -> None:
        if self.runner is not None:
            await self.runner.cleanup()
            self.runner = None
            self.site = None
