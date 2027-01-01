"""Comprehensive Discord server event logger + scheduled log/session retention maintenance."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import disnake
from disnake.ext import commands, tasks

import config
from utils.audit_logger import emit_log, install_python_log_bridge
from utils.log_db import get_log_db
from utils.ui import Theme, make_embed, truncate


class ServerLogger(commands.Cog):
    """Logs server-wide events (members, voice, channels, roles, bulk deletes, system errors)."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        install_python_log_bridge(bot)
        self.maintenance_task.start()

    def cog_unload(self):
        self.maintenance_task.cancel()

    @tasks.loop(hours=24)
    async def maintenance_task(self):
        db = get_log_db()
        retention = int(config.get_nested("LOGGING_CONFIG.retention_days", 90) or 90)
        try:
            pruned_logs = await asyncio.to_thread(db.prune_old_logs, retention)
            pruned_sessions = await asyncio.to_thread(db.prune_expired_sessions)
            if pruned_logs or pruned_sessions:
                print(
                    f"[ServerLogger] Maintenance: đã dọn {pruned_logs} log cũ (> {retention} ngày) "
                    f"và {pruned_sessions} session hết hạn."
                )
        except Exception as exc:
            print(f"[ServerLogger] Lỗi maintenance: {exc}")

    @maintenance_task.before_loop
    async def before_maintenance_task(self):
        await self.bot.wait_until_ready()

    # --- Message Bulk Delete ---

    @commands.Cog.listener()
    async def on_bulk_message_delete(self, messages: list[disnake.Message]):
        if not messages:
            return
        first = messages[0]
        if first.guild is None or config.is_log_exempt_channel(first.channel.id):
            return

        authors = sorted(
            {m.author.display_name for m in messages if m.author and not m.author.bot}
        )
        sample_authors = ", ".join(authors[:8]) + (
            f" (+{len(authors) - 8})" if len(authors) > 8 else ""
        )
        channel_mention = getattr(first.channel, "mention", f"<#{first.channel.id}>")
        embed = make_embed(
            title="Xóa tin nhắn hàng loạt (Bulk Delete)",
            description=f"**{len(messages)}** tin nhắn đã bị xóa cùng lúc tại {channel_mention}.",
            color=Theme.WARNING,
            footer=f"Channel ID: {first.channel.id}",
        )
        if sample_authors:
            embed.add_field(
                name="Tác giả liên quan",
                value=truncate(sample_authors, 1000),
                inline=False,
            )

        await emit_log(
            self.bot,
            guild_id=first.guild.id,
            category="message",
            action="message_bulk_delete",
            level="warn",
            channel=first.channel,
            title="Xóa tin nhắn hàng loạt",
            summary=f"Đã xóa {len(messages)} tin nhắn tại #{getattr(first.channel, 'name', first.channel.id)}",
            details={
                "count": len(messages),
                "authors": authors[:20],
                "message_ids": [str(m.id) for m in messages[:25]],
            },
            discord_embed=embed,
            respect_ignore_user=False,
        )

    # --- Member Join / Leave / Ban / Unban ---

    @commands.Cog.listener()
    async def on_member_join(self, member: disnake.Member):
        if member.guild is None or member.bot:
            return
        now = datetime.now(UTC)
        age_days = max(0, (now - member.created_at).days)
        is_new_acc = age_days < 7

        embed = make_embed(
            title="Thành viên tham gia server",
            description=f"{member.mention} (`{member}` • `{member.id}`) vừa tham gia server.",
            color=Theme.WARNING if is_new_acc else Theme.SUCCESS,
            author=member,
            thumbnail=member.display_avatar.url,
            footer=f"Tổng thành viên: {member.guild.member_count}",
        )
        embed.add_field(
            name="Tuổi tài khoản",
            value=f"**{age_days}** ngày" + (" (Tài khoản mới)" if is_new_acc else ""),
            inline=True,
        )
        embed.add_field(
            name="Ngày tạo",
            value=f"<t:{int(member.created_at.timestamp())}:R>",
            inline=True,
        )

        await emit_log(
            self.bot,
            guild_id=member.guild.id,
            category="member",
            action="member_join",
            level="warn" if is_new_acc else "info",
            target=member,
            title="Thành viên tham gia",
            summary=f"{member.display_name} ({member.id}) đã vào server (tuổi tài khoản {age_days} ngày).",
            details={
                "account_age_days": age_days,
                "created_at": member.created_at.isoformat(),
                "member_count": member.guild.member_count,
                "new_account_warning": is_new_acc,
            },
            discord_embed=embed,
            respect_ignore_user=False,
        )

    @commands.Cog.listener()
    async def on_member_remove(self, member: disnake.Member):
        if member.guild is None or member.bot:
            return
        roles = [r.name for r in member.roles if not r.is_default()]
        days_in = (
            max(0, (datetime.now(UTC) - member.joined_at).days)
            if member.joined_at
            else 0
        )

        embed = make_embed(
            title="Thành viên rời server",
            description=f"{member.mention} (`{member}` • `{member.id}`) đã rời khỏi server.",
            color=Theme.NEUTRAL,
            author=member,
            thumbnail=member.display_avatar.url,
            footer=f"Còn lại: {member.guild.member_count} thành viên",
        )
        embed.add_field(
            name="Thời gian gắn bó", value=f"**{days_in}** ngày", inline=True
        )
        if roles:
            embed.add_field(
                name="Roles trước khi rời",
                value=truncate(", ".join(roles), 1000),
                inline=False,
            )

        await emit_log(
            self.bot,
            guild_id=member.guild.id,
            category="member",
            action="member_leave",
            level="info",
            target=member,
            title="Thành viên rời server",
            summary=f"{member.display_name} ({member.id}) đã rời server sau {days_in} ngày.",
            details={
                "days_in_server": days_in,
                "roles": roles,
                "member_count": member.guild.member_count,
            },
            discord_embed=embed,
            respect_ignore_user=False,
        )

    async def _find_recent_audit_actor(
        self,
        guild: disnake.Guild,
        target_id: int,
        action: disnake.AuditLogAction,
    ) -> tuple[disnake.abc.User | None, str | None]:
        try:
            async for entry in guild.audit_logs(limit=3, action=action):
                if entry.target and entry.target.id == target_id:
                    actor = (
                        entry.user if isinstance(entry.user, disnake.abc.User) else None
                    )
                    return actor, entry.reason
        except (disnake.Forbidden, disnake.HTTPException):
            pass
        return None, None

    @commands.Cog.listener()
    async def on_member_ban(
        self, guild: disnake.Guild, user: disnake.User | disnake.Member
    ):
        actor, reason = await self._find_recent_audit_actor(
            guild, user.id, disnake.AuditLogAction.ban
        )

        # Avoid duplicate Discord embed if banned by the bot's own /ban command (which already sends an embed)
        by_self = bool(actor and self.bot.user and actor.id == self.bot.user.id)
        await emit_log(
            self.bot,
            guild_id=guild.id,
            category="moderation",
            action="member_ban_event",
            level="warn",
            actor=actor,
            target=user,
            title="Thành viên bị Ban",
            summary=f"{user} ({user.id}) bị ban khỏi server."
            + (f" Lý do: {reason}" if reason else ""),
            details={"reason": reason or "Không rõ", "via_bot_command": by_self},
            send_to_discord=not by_self,
            respect_ignore_user=False,
        )

    @commands.Cog.listener()
    async def on_member_unban(self, guild: disnake.Guild, user: disnake.User):
        actor, reason = await self._find_recent_audit_actor(
            guild, user.id, disnake.AuditLogAction.unban
        )

        by_self = bool(actor and self.bot.user and actor.id == self.bot.user.id)
        await emit_log(
            self.bot,
            guild_id=guild.id,
            category="moderation",
            action="member_unban_event",
            level="info",
            actor=actor,
            target=user,
            title="Thành viên được Unban",
            summary=f"{user} ({user.id}) đã được gỡ ban.",
            details={"reason": reason or "Không có", "via_bot_command": by_self},
            send_to_discord=not by_self,
            respect_ignore_user=False,
        )

    # --- Voice State Logging ---

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: disnake.Member,
        before: disnake.VoiceState,
        after: disnake.VoiceState,
    ):
        if member.bot or member.guild is None:
            return

        if before.channel is None and after.channel is not None:
            await emit_log(
                self.bot,
                guild_id=member.guild.id,
                category="voice",
                action="voice_join",
                level="info",
                actor=member,
                channel=after.channel,
                title="Tham gia Voice",
                summary=f"{member.display_name} vào phòng voice #{after.channel.name}",
                details={
                    "channel_id": str(after.channel.id),
                    "channel_name": after.channel.name,
                },
                send_to_discord=False,  # Lưu DB đầy đủ, không spam kênh log Discord trừ khi cần
            )
        elif before.channel is not None and after.channel is None:
            await emit_log(
                self.bot,
                guild_id=member.guild.id,
                category="voice",
                action="voice_leave",
                level="info",
                actor=member,
                channel=before.channel,
                title="Rời Voice",
                summary=f"{member.display_name} rời phòng voice #{before.channel.name}",
                details={
                    "channel_id": str(before.channel.id),
                    "channel_name": before.channel.name,
                },
                send_to_discord=False,
            )
        elif (
            before.channel is not None
            and after.channel is not None
            and before.channel.id != after.channel.id
        ):
            await emit_log(
                self.bot,
                guild_id=member.guild.id,
                category="voice",
                action="voice_move",
                level="info",
                actor=member,
                channel=after.channel,
                title="Chuyển phòng Voice",
                summary=f"{member.display_name} chuyển từ #{before.channel.name} -> #{after.channel.name}",
                details={
                    "before": before.channel.name,
                    "after": after.channel.name,
                    "from_channel_id": str(before.channel.id),
                    "to_channel_id": str(after.channel.id),
                },
                send_to_discord=False,
            )

        if before.mute != after.mute or before.deaf != after.deaf:
            changes = []
            if before.mute != after.mute:
                changes.append(f"Server Mute: {before.mute} -> {after.mute}")
            if before.deaf != after.deaf:
                changes.append(f"Server Deaf: {before.deaf} -> {after.deaf}")
            await emit_log(
                self.bot,
                guild_id=member.guild.id,
                category="voice",
                action="voice_server_mod",
                level="warn",
                target=member,
                channel=after.channel or before.channel,
                title="Thay đổi trạng thái Voice (Server)",
                summary=f"{member.display_name}: {'; '.join(changes)}",
                details={"changes": changes},
                send_to_discord=True,
            )

    # --- Server Structure (Channels & Roles) ---

    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel: disnake.abc.GuildChannel):
        if config.is_log_exempt_channel(channel.id):
            return
        await emit_log(
            self.bot,
            guild_id=channel.guild.id,
            category="server",
            action="channel_create",
            level="info",
            channel=channel,
            title="Tạo kênh mới",
            summary=f"Đã tạo kênh #{channel.name} ({channel.type})",
            details={
                "channel_type": str(channel.type),
                "category": channel.category.name if channel.category else None,
            },
            respect_ignore_user=False,
        )

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: disnake.abc.GuildChannel):
        if config.is_log_exempt_channel(channel.id):
            return
        await emit_log(
            self.bot,
            guild_id=channel.guild.id,
            category="server",
            action="channel_delete",
            level="warn",
            channel_id=channel.id,
            channel_name=channel.name,
            title="Xóa kênh",
            summary=f"Đã xóa kênh #{channel.name} ({channel.type})",
            details={"channel_type": str(channel.type)},
            respect_ignore_user=False,
        )

    @commands.Cog.listener()
    async def on_guild_channel_update(
        self, before: disnake.abc.GuildChannel, after: disnake.abc.GuildChannel
    ):
        if config.is_log_exempt_channel(after.id):
            return
        # Skip automated member-counter channel renames to avoid flooding logs
        counter_ids = {
            int(v)
            for v in (
                config.get_setting("MEMBER_COUNTER_CHANNEL_IDS", {}) or {}
            ).values()
            if v
        }
        if after.id in counter_ids:
            return
        if before.name != after.name:
            await emit_log(
                self.bot,
                guild_id=after.guild.id,
                category="server",
                action="channel_rename",
                level="info",
                channel=after,
                title="Đổi tên kênh",
                summary=f"Kênh đổi tên: #{before.name} -> #{after.name}",
                details={"before": before.name, "after": after.name},
                respect_ignore_user=False,
            )

    @commands.Cog.listener()
    async def on_guild_role_create(self, role: disnake.Role):
        await emit_log(
            self.bot,
            guild_id=role.guild.id,
            category="server",
            action="role_create",
            level="info",
            title="Tạo Role mới",
            summary=f"Đã tạo role @{role.name} ({role.id})",
            details={
                "role_id": str(role.id),
                "role_name": role.name,
                "color": str(role.color),
            },
            respect_ignore_user=False,
        )

    @commands.Cog.listener()
    async def on_guild_role_delete(self, role: disnake.Role):
        await emit_log(
            self.bot,
            guild_id=role.guild.id,
            category="server",
            action="role_delete",
            level="warn",
            title="Xóa Role",
            summary=f"Đã xóa role @{role.name} ({role.id})",
            details={"role_id": str(role.id), "role_name": role.name},
            respect_ignore_user=False,
        )

    @commands.Cog.listener()
    async def on_guild_role_update(self, before: disnake.Role, after: disnake.Role):
        diffs = []
        if before.name != after.name:
            diffs.append(f"Tên: {before.name} -> {after.name}")
        if before.color != after.color:
            diffs.append(f"Màu: {before.color} -> {after.color}")
        if before.permissions != after.permissions:
            diffs.append("Quyền hạn thay đổi")
        if not diffs:
            return
        await emit_log(
            self.bot,
            guild_id=after.guild.id,
            category="server",
            action="role_update",
            level="info",
            title="Cập nhật Role",
            summary=f"Role @{after.name}: {'; '.join(diffs)}",
            details={
                "role_id": str(after.id),
                "before": {"name": before.name, "color": str(before.color)},
                "after": {"name": after.name, "color": str(after.color)},
                "diffs": diffs,
            },
            respect_ignore_user=False,
        )

    # --- Slash Command Error Logging ---

    @commands.Cog.listener()
    async def on_slash_command_error(
        self, inter: disnake.ApplicationCommandInteraction, error: Exception
    ):
        # Ignore common permission/check errors handled locally
        if isinstance(
            error,
            (
                commands.MissingPermissions,
                commands.CommandOnCooldown,
                commands.CheckFailure,
            ),
        ):
            return
        cmd_name = getattr(inter.application_command, "qualified_name", "unknown")
        await emit_log(
            self.bot,
            guild_id=inter.guild.id if inter.guild else getattr(config, "GUILD_ID", 0),
            category="system",
            action="slash_command_error",
            level="error",
            source="system",
            actor=inter.author,
            channel=inter.channel,
            title=f"Lỗi lệnh /{cmd_name}",
            summary=f"{type(error).__name__}: {error}",
            details={
                "command": cmd_name,
                "error_type": type(error).__name__,
                "error": str(error),
            },
            send_to_discord=False,
            respect_ignore_user=False,
        )


def setup(bot: commands.Bot):
    bot.add_cog(ServerLogger(bot))
