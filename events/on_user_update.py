import disnake
from disnake.ext import commands

import config
from utils.audit_logger import emit_log
from utils.ui import Theme, make_embed, truncate


class MemberUpdate(commands.Cog):
    """Log member updates such as role changes, nickname changes, avatar changes, and timeouts."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def _log_role_diff(
        self,
        member: disnake.Member,
        roles: list[disnake.Role],
        *,
        added: bool,
    ) -> None:
        if not roles:
            return

        role_names = [role.name for role in roles]
        embed = make_embed(
            title="Cập nhật Role thành viên",
            description=f"Đã thêm role cho {member.mention}."
            if added
            else f"Đã gỡ role khỏi {member.mention}.",
            color=Theme.SUCCESS if added else Theme.WARNING,
            author=member,
            footer=f"User ID: {member.id}",
        )
        embed.add_field(
            name="Role đã thêm" if added else "Role đã gỡ",
            value=truncate(", ".join(role.mention for role in roles), 1024),
            inline=False,
        )
        detail_key = "added_roles" if added else "removed_roles"
        summary = (
            f"Thêm role {', '.join(role_names)} cho {member.display_name}"
            if added
            else f"Gỡ role {', '.join(role_names)} khỏi {member.display_name}"
        )
        await emit_log(
            self.bot,
            guild_id=member.guild.id,
            category="member",
            action="member_role_add" if added else "member_role_remove",
            level="info",
            target=member,
            title="Thêm Role thành viên" if added else "Gỡ Role thành viên",
            summary=summary,
            details={
                detail_key: role_names,
                "role_ids": [str(role.id) for role in roles],
            },
            discord_embed=embed,
            respect_ignore_user=False,
        )

    @commands.Cog.listener()
    async def on_member_update(self, before: disnake.Member, after: disnake.Member):
        if config.is_log_exempt_user(after.id):
            return
        if after.guild is None:
            return

        added_roles = [
            role
            for role in after.roles
            if role not in before.roles and not role.is_default()
        ]
        removed_roles = [
            role
            for role in before.roles
            if role not in after.roles and not role.is_default()
        ]

        await self._log_role_diff(after, added_roles, added=True)
        await self._log_role_diff(after, removed_roles, added=False)

        if before.nick != after.nick:
            old_nick = before.nick or "(Không có)"
            new_nick = after.nick or "(Không có)"
            embed = make_embed(
                title="Đổi Nickname",
                description=f"Nickname của {after.mention} đã thay đổi.",
                color=Theme.INFO,
                author=after,
                footer=f"User ID: {after.id}",
            )
            embed.add_field(
                name="Nickname", value=f"`{old_nick}` -> `{new_nick}`", inline=False
            )
            await emit_log(
                self.bot,
                guild_id=after.guild.id,
                category="member",
                action="member_nick_change",
                level="info",
                actor=after,
                target=after,
                title="Đổi Nickname",
                summary=f"{after.display_name}: {old_nick} -> {new_nick}",
                details={"before": old_nick, "after": new_nick},
                discord_embed=embed,
            )

        if before.display_avatar.url != after.display_avatar.url:
            embed = make_embed(
                title="Đổi Avatar",
                description=f"Avatar của {after.mention} đã thay đổi.",
                color=Theme.INFO,
                author=after,
                thumbnail=after.display_avatar.url,
                footer=f"User ID: {after.id}",
            )
            embed.add_field(name="Trước", value=before.display_avatar.url, inline=False)
            embed.add_field(name="Sau", value=after.display_avatar.url, inline=False)
            await emit_log(
                self.bot,
                guild_id=after.guild.id,
                category="member",
                action="member_avatar_change",
                level="info",
                actor=after,
                target=after,
                title="Đổi Avatar",
                summary=f"{after.display_name} đã thay đổi ảnh đại diện.",
                details={
                    "before": before.display_avatar.url,
                    "after": after.display_avatar.url,
                },
                discord_embed=embed,
            )

        before_to = getattr(before, "current_timeout", None)
        after_to = getattr(after, "current_timeout", None)
        if before_to != after_to:
            if after_to is not None:
                embed = make_embed(
                    title="Thành viên bị Timeout",
                    description=f"{after.mention} bị tạm khóa giao tiếp đến <t:{int(after_to.timestamp())}:F>.",
                    color=Theme.MODERATION,
                    author=after,
                    footer=f"User ID: {after.id}",
                )
                await emit_log(
                    self.bot,
                    guild_id=after.guild.id,
                    category="moderation",
                    action="member_timeout",
                    level="warn",
                    target=after,
                    title="Thành viên bị Timeout",
                    summary=f"{after.display_name} bị timeout đến {after_to.isoformat()}",
                    details={"until": after_to.isoformat()},
                    discord_embed=embed,
                    respect_ignore_user=False,
                )
            else:
                embed = make_embed(
                    title="Gỡ Timeout thành viên",
                    description=f"{after.mention} đã được gỡ trạng thái timeout.",
                    color=Theme.SUCCESS,
                    author=after,
                    footer=f"User ID: {after.id}",
                )
                await emit_log(
                    self.bot,
                    guild_id=after.guild.id,
                    category="moderation",
                    action="member_timeout_clear",
                    level="info",
                    target=after,
                    title="Gỡ Timeout thành viên",
                    summary=f"{after.display_name} đã được gỡ timeout.",
                    details={
                        "previous_until": before_to.isoformat() if before_to else None
                    },
                    discord_embed=embed,
                    respect_ignore_user=False,
                )


def setup(bot: commands.Bot):
    bot.add_cog(MemberUpdate(bot))
