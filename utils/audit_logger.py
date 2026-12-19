"""Centralized server & audit logger dispatching to SQLite (data/logs.db) and Discord log channels.

Privacy invariants enforced centrally:
1. Events from config.LOG_EXEMPT_CHANNEL_IDS are NEVER written to logs.db or sent to shared log channels.
2. User-triggered Discord events from config.LOG_EXEMPT_USER_IDS are excluded when respect_ignore_user=True.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import disnake
from disnake.ext import commands

import config
from utils.log_db import LogDB, get_log_db
from utils.ui import Theme, make_embed, truncate

CATEGORY_COLORS = {
    "message": Theme.WARNING,
    "member": Theme.INFO,
    "moderation": Theme.MODERATION,
    "voice": Theme.VOICE,
    "server": Theme.PRIMARY,
    "economy": Theme.GOLD,
    "config": Theme.SUCCESS,
    "system": Theme.ERROR,
}

LEVEL_COLORS = {
    "info": Theme.INFO,
    "warn": Theme.WARNING,
    "error": Theme.ERROR,
}


def _should_ignore_event(
    *,
    category: str,
    actor_id: int | str | None,
    channel_id: int | str | None,
    actor_role_ids: set[int] | None,
    respect_ignore_user: bool,
) -> bool:
    if config.is_log_exempt_channel(channel_id):
        return True

    if respect_ignore_user and config.is_log_exempt_user(actor_id):
        return True

    log_cfg = config.get_setting("LOGGING_CONFIG", {}) or {}
    categories = log_cfg.get("categories") or {}
    if not categories.get(category, True):
        return True

    # Config & moderation & system events should still log even if triggered in an ignored chat channel
    if category in ("message", "voice"):
        ignored_channels = set(int(x) for x in (log_cfg.get("ignored_channel_ids") or []) if x)
        if channel_id is not None:
            try:
                if int(channel_id) in ignored_channels:
                    return True
            except (TypeError, ValueError):
                pass

    if actor_role_ids and category in ("message", "member", "voice"):
        ignored_roles = set(int(x) for x in (log_cfg.get("ignored_role_ids") or []) if x)
        if actor_role_ids.intersection(ignored_roles):
            return True

    return False


def _resolve_discord_log_channel(bot: commands.Bot | None, guild_id: int | str, category: str):
    if bot is None:
        return None
    log_cfg = config.get_setting("LOGGING_CONFIG", {}) or {}
    target_id = 0
    if category == "moderation":
        target_id = int(log_cfg.get("mod_log_channel_id") or 0)
    elif category == "economy":
        target_id = int(log_cfg.get("economy_log_channel_id") or 0)

    if not target_id:
        target_id = int(getattr(config, "LOG_CHANNEL_ID", 0) or 0)
    if not target_id:
        return None

    channel = bot.get_channel(target_id)
    if channel is None:
        try:
            guild = bot.get_guild(int(guild_id))
            if guild is not None:
                channel = guild.get_channel(target_id)
        except (TypeError, ValueError):
            pass
    return channel


def _build_default_embed(
    *,
    category: str,
    level: str,
    title: str,
    summary: str,
    actor_id: int | str | None = None,
    actor_name: str | None = None,
    target_id: int | str | None = None,
    target_name: str | None = None,
    channel_id: int | str | None = None,
    details: dict[str, Any] | None = None,
) -> disnake.Embed:
    color = LEVEL_COLORS.get(level, CATEGORY_COLORS.get(category, Theme.PRIMARY))
    if level == "info":
        color = CATEGORY_COLORS.get(category, Theme.PRIMARY)

    embed = make_embed(
        title=truncate(title, 250),
        description=truncate(summary, 3500),
        color=color,
        footer=f"Log • {category.upper()} • {level.upper()}",
    )
    if actor_id:
        actor_val = f"<@{actor_id}>" + (f" (`{actor_name}`)" if actor_name else "")
        embed.add_field(name="Thực hiện bởi", value=truncate(actor_val, 512), inline=True)
    elif actor_name:
        embed.add_field(name="Thực hiện bởi", value=truncate(actor_name, 512), inline=True)

    if target_id:
        target_val = f"<@{target_id}>" + (f" (`{target_name}`)" if target_name else "")
        embed.add_field(name="Đối tượng", value=truncate(target_val, 512), inline=True)
    elif target_name:
        embed.add_field(name="Đối tượng", value=truncate(target_name, 512), inline=True)

    if channel_id:
        embed.add_field(name="Kênh", value=f"<#{channel_id}>", inline=True)

    if details:
        if "before" in details and "after" in details:
            embed.add_field(name="Trước", value=truncate(str(details["before"]) or "(Trống)", 1000), inline=False)
            embed.add_field(name="Sau", value=truncate(str(details["after"]) or "(Trống)", 1000), inline=False)
        if details.get("reason"):
            embed.add_field(name="Lý do", value=truncate(str(details["reason"]), 1000), inline=False)
        if details.get("jump_url"):
            embed.add_field(name="Liên kết", value=f"[Đi tới tin nhắn]({details['jump_url']})", inline=True)

    return embed


async def emit_log(
    bot: commands.Bot | None,
    *,
    guild_id: int | str | None,
    category: str,
    action: str,
    title: str,
    summary: str,
    level: str = "info",
    source: str = "discord",
    actor: disnake.abc.User | None = None,
    actor_id: int | str | None = None,
    actor_name: str | None = None,
    target: disnake.abc.User | None = None,
    target_id: int | str | None = None,
    target_name: str | None = None,
    channel: Any | None = None,
    channel_id: int | str | None = None,
    channel_name: str | None = None,
    details: dict[str, Any] | None = None,
    send_to_discord: bool = True,
    discord_embed: disnake.Embed | None = None,
    respect_ignore_user: bool = True,
    db: LogDB | None = None,
) -> int | None:
    """Record a structured audit log to SQLite and optionally post to the configured Discord log channel."""
    resolved_guild_id = guild_id or getattr(config, "GUILD_ID", 0)
    if not resolved_guild_id:
        return None

    actor_role_ids: set[int] | None = None
    if actor is not None:
        if actor_id is None:
            actor_id = actor.id
        if actor_name is None:
            actor_name = getattr(actor, "display_name", None) or str(actor)
        if isinstance(actor, disnake.Member):
            actor_role_ids = {r.id for r in actor.roles if not r.is_default()}

    if target is not None:
        if target_id is None:
            target_id = target.id
        if target_name is None:
            target_name = getattr(target, "display_name", None) or str(target)

    if channel is not None:
        if channel_id is None:
            channel_id = getattr(channel, "id", None)
        if channel_name is None:
            channel_name = getattr(channel, "name", None)

    if _should_ignore_event(
        category=category,
        actor_id=actor_id,
        channel_id=channel_id,
        actor_role_ids=actor_role_ids,
        respect_ignore_user=respect_ignore_user,
    ):
        return None

    log_cfg = config.get_setting("LOGGING_CONFIG", {}) or {}
    db_enabled = bool(config.is_feature_enabled("logging_db", True) and log_cfg.get("db_enabled", True))
    discord_enabled = bool(
        send_to_discord
        and config.is_feature_enabled("logging_discord", True)
        and log_cfg.get("discord_enabled", True)
    )

    log_id: int | None = None
    if db_enabled:
        target_db = db or get_log_db()
        try:
            log_id = await asyncio.to_thread(
                target_db.insert_log,
                guild_id=resolved_guild_id,
                category=category,
                action=action,
                title=title,
                summary=summary,
                level=level,
                source=source,
                actor_id=actor_id,
                actor_name=actor_name,
                target_id=target_id,
                target_name=target_name,
                channel_id=channel_id,
                channel_name=channel_name,
                details=details,
            )
        except Exception as exc:
            print(f"[AuditLogger] Không thể ghi log vào SQLite: {exc}")

    if discord_enabled and bot is not None:
        log_channel = _resolve_discord_log_channel(bot, resolved_guild_id, category)
        if log_channel is not None:
            embed = discord_embed or _build_default_embed(
                category=category,
                level=level,
                title=title,
                summary=summary,
                actor_id=actor_id,
                actor_name=actor_name,
                target_id=target_id,
                target_name=target_name,
                channel_id=channel_id,
                details=details,
            )
            try:
                await log_channel.send(embed=embed)
            except (disnake.Forbidden, disnake.HTTPException) as exc:
                print(f"[AuditLogger] Không thể gửi log lên Discord channel {log_channel.id}: {exc}")

    return log_id


class BotLogHandler(logging.Handler):
    """Bridges Python WARNING/ERROR records into data/logs.db (category='system') with flood protection."""

    def __init__(self, bot: commands.Bot):
        super().__init__(level=logging.WARNING)
        self.bot = bot
        self._in_emit = False
        self._window_start = 0.0
        self._window_count = 0

    def emit(self, record: logging.LogRecord) -> None:
        if self._in_emit:
            return
        now = time.time()
        if now - self._window_start > 60.0:
            self._window_start = now
            self._window_count = 0
        if self._window_count >= 25:
            return
        self._window_count += 1

        try:
            self._in_emit = True
            level = "error" if record.levelno >= logging.ERROR else "warn"
            msg = self.format(record) if self.formatter else record.getMessage()
            details = {
                "logger": record.name,
                "module": record.module,
                "lineno": record.lineno,
            }
            if record.exc_info:
                details["exception"] = logging.Formatter().formatException(record.exc_info)[:1800]

            db = get_log_db()
            loop = getattr(self.bot, "loop", None)
            if loop is not None and loop.is_running():
                loop.call_soon_threadsafe(
                    lambda: asyncio.create_task(
                        emit_log(
                            self.bot,
                            guild_id=getattr(config, "GUILD_ID", 0),
                            category="system",
                            action=f"python_{level}",
                            title=f"System {level.upper()}: {record.name}",
                            summary=msg[:1500],
                            level=level,
                            source="system",
                            details=details,
                            send_to_discord=False,
                            respect_ignore_user=False,
                            db=db,
                        )
                    )
                )
        except Exception:
            pass
        finally:
            self._in_emit = False


def install_python_log_bridge(bot: commands.Bot) -> None:
    root_logger = logging.getLogger()
    for existing in root_logger.handlers:
        if isinstance(existing, BotLogHandler):
            return
    root_logger.addHandler(BotLogHandler(bot))


async def emit_story_unlock_logs(
    bot: commands.Bot | None,
    *,
    guild_id: int | str | None,
    actor: disnake.abc.User | None = None,
    actor_id: int | str | None = None,
    actor_name: str | None = None,
    channel=None,
    channel_id: int | str | None = None,
    unlocked_stories: list[dict[str, Any]] | None = None,
    trigger_source: str = "story",
) -> None:
    """Safely record audit logs for each unlocked/upgraded ORV Story without rolling back gameplay."""
    if not unlocked_stories:
        return
    for item in unlocked_stories:
        if not item:
            continue
        try:
            old_g = int(item.get("old_grade", 0) or 0)
            new_g = int(item.get("grade", 1) or 1)
            verb = "thăng bậc" if item.get("is_upgrade") else "khai sinh"
            who = actor.display_name if actor is not None else (actor_name or f"User#{actor_id}")
            await emit_log(
                bot,
                guild_id=guild_id,
                category="economy",
                action="story_unlock",
                level="info",
                source="discord",
                actor=actor,
                actor_id=actor_id,
                actor_name=actor_name,
                channel=channel,
                channel_id=channel_id,
                title=f"Câu Chuyện ORV ({verb}): {item.get('story_name')}",
                summary=(
                    f"{who} vừa {verb} Câu Chuyện `{item.get('story_id')}` "
                    f"(bậc {old_g} -> {new_g}: {item.get('grade_tag')} {item.get('grade_title')}) "
                    f"từ nguồn `{trigger_source}`."
                ),
                details={
                    "story_id": item.get("story_id"),
                    "story_name": item.get("story_name"),
                    "old_grade": old_g,
                    "new_grade": new_g,
                    "grade_title": item.get("grade_title"),
                    "trigger_source": trigger_source,
                },
                send_to_discord=False,
                respect_ignore_user=False,
            )
        except Exception:
            logger.exception("Không thể ghi audit log cho Câu Chuyện %s", item.get("story_id"))
