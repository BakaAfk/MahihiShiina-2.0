import disnake
from disnake.ext import commands

import config
from utils.audit_logger import emit_log
from utils.ui import Theme, make_embed, truncate


class MemberUpdate(commands.Cog):
    """Log member updates such as role changes, nickname changes, avatar changes, and timeouts."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.Cog.listener()
    async def on_member_update(self, before: disnake.Member, after: disnake.Member):
        if after.id == config.IGNORE_LOG_USER_ID:
            return
        if after.guild is None:
            return

        added_roles = [role for role in after.roles if role not in before.roles and not role.is_default()]
        removed_roles = [role for role in before.roles if role not in after.roles and not role.is_default()]

        if added_roles:
            role_names = [r.name for r in added_roles]
            embed = make_embed(
                title="Cập nhật Role thành viên",
                description=f"Đã thêm role cho {after.mention}.",
                color=Theme.SUCCESS,
                author=after,
                footer=f"User ID: {after.id}",
            )
            embed.add_field(name="Role đã thêm", value=truncate(", ".join(r.mention for r in added_roles), 1024), inline=False)
            await emit_log(
                self.bot,
                guild_id=after.guild.id,
                category="member",
                action="member_role_add",
                level="info",
                target=after,
                title="Thêm Role thành viên",
                summary=f"Thêm role {', '.join(role_names)} cho {after.display_name}",
                details={"added_roles": role_names, "role_ids": [str(r.id) for r in added_roles]},
                discord_embed=embed,
                respect_ignore_user=False,
            )

        if removed_roles:
            role_names = [r.name for r in removed_roles]
            embed = make_embed(
                title="Cập nhật Role thành viên",
                description=f"Đã gỡ role khỏi {after.mention}.",
                color=Theme.WARNING,
                author=after,
                footer=f"User ID: {after.id}",
            )
            embed.add_field(name="Role đã gỡ", value=truncate(", ".join(r.mention for r in removed_roles), 1024), inline=False)
            await emit_log(
                self.bot,
                guild_id=after.guild.id,
                category="member",
                action="member_role_remove",
                level="info",
                target=after,
                title="Gỡ Role thành viên",
                summary=f"Gỡ role {', '.join(role_names)} khỏi {after.display_name}",
                details={"removed_roles": role_names, "role_ids": [str(r.id) for r in removed_roles]},
                discord_embed=embed,
                respect_ignore_user=False,
            )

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
            embed.add_field(name="Nickname", value=f"`{old_nick}` -> `{new_nick}`", inline=False)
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
                details={"before": before.display_avatar.url, "after": after.display_avatar.url},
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
                    details={"previous_until": before_to.isoformat() if before_to else None},
                    discord_embed=embed,
                    respect_ignore_user=False,
                )


def setup(bot: commands.Bot):
    bot.add_cog(MemberUpdate(bot))
