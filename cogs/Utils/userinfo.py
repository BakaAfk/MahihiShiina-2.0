import asyncio
from datetime import UTC, datetime

import disnake
from disnake.ext import commands

try:
    from utils.activity_db import get_activity_db
except ImportError:
    get_activity_db = None

from utils.ui import Theme, format_voice_minutes, make_embed, status_badge, truncate

KEY_PERMISSIONS: dict[str, str] = {
    "administrator": "Administrator",
    "manage_guild": "Manage Server",
    "manage_roles": "Manage Roles",
    "manage_channels": "Manage Channels",
    "manage_messages": "Manage Messages",
    "manage_webhooks": "Manage Webhooks",
    "manage_nicknames": "Manage Nicknames",
    "manage_emojis": "Manage Emojis",
    "kick_members": "Kick Members",
    "ban_members": "Ban Members",
    "mention_everyone": "Mention Everyone",
}


class UserInfo(commands.Cog):
    """Get information about a user"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def _run_userinfo(
        self, inter: disnake.ApplicationCommandInteraction, user: disnake.Member | None
    ):
        target = user or inter.author
        is_member = isinstance(target, disnake.Member)
        now = datetime.now(UTC)

        acc_created = int(target.created_at.timestamp())
        acc_age_days = max(0, (now - target.created_at).days)

        joined_at = target.joined_at if is_member else None
        if joined_at:
            join_ts = int(joined_at.timestamp())
            days_in_server = max(0, (now - joined_at).days)
            join_text = f"<t:{join_ts}:D>\n(**{days_in_server:,} ngày** trong server)"
        else:
            join_text = "Không rõ"

        perms = target.guild_permissions if is_member else None
        if target.bot:
            rank = "Bot"
        elif inter.guild and target == inter.guild.owner:
            rank = "Server Owner"
        elif perms and perms.administrator:
            rank = "Server Admin"
        elif perms and (perms.manage_messages or perms.kick_members):
            rank = "Moderator"
        else:
            rank = "Member"

        if perms and perms.administrator:
            perm_text = "`Administrator (Toàn quyền)`"
        elif perms is not None:
            granted = [
                label
                for perm_attr, label in KEY_PERMISSIONS.items()
                if perm_attr != "administrator" and getattr(perms, perm_attr, False)
            ]
            perm_text = (
                ", ".join(f"`{p}`" for p in granted) if granted else "Thành viên thường"
            )
        else:
            perm_text = "Thành viên thường"

        roles = (
            [role.mention for role in reversed(target.roles) if not role.is_default()]
            if is_member
            else []
        )
        role_text = truncate(" ".join(roles), 1000) if roles else "Không có vai trò"

        activity_stat = None
        if inter.guild and not target.bot and get_activity_db is not None:
            activity_stat = await asyncio.to_thread(
                get_activity_db().get_member_stat, inter.guild.id, target.id
            )

        embed_color = target.color if target.color.value != 0 else Theme.PRIMARY
        embed = make_embed(
            title=f"Hồ sơ thành viên — {target.display_name}",
            description=f"{target.mention} • `{target}` (`{target.id}`)",
            color=embed_color,
            thumbnail=target.display_avatar.url,
            requester=inter.author,
        )

        embed.add_field(name="Phân hạng", value=rank, inline=True)
        target_status = target.status if is_member else disnake.Status.offline
        embed.add_field(
            name="Trạng thái", value=status_badge(target_status), inline=True
        )
        embed.add_field(
            name="Tạo tài khoản",
            value=f"<t:{acc_created}:D>\n({acc_age_days:,} ngày trước)",
            inline=True,
        )
        embed.add_field(name="Tham gia server", value=join_text, inline=True)

        if activity_stat:
            peak_h = activity_stat.get("peak_hour")
            peak_str = (
                f"`{peak_h:02d}h` ({activity_stat.get('chronotype', '')})"
                if peak_h is not None
                else "Chưa rõ"
            )
            c_stats = activity_stat.get("content") or {}
            media_total = c_stats.get("images", 0) + c_stats.get("videos", 0)
            fav_ch = activity_stat.get("favorite_channel")
            streak_max = activity_stat.get("longest_streak", 0)
            best_day = activity_stat.get("best_day")
            best_day_str = (
                f"`{best_day['day']}` ({best_day['messages']:,} tin)"
                if best_day
                else "Chưa có"
            )
            top_em = (activity_stat.get("top_emojis") or [None])[0]
            top_em_str = (
                f"`{'a' if top_em['is_animated'] else ''}:{top_em['name']}:` ({top_em['count']:,})"
                if (top_em and top_em.get("is_custom"))
                else (f"{top_em['name']} ({top_em['count']:,})" if top_em else None)
            )
            embed.add_field(
                name="Hoạt động Chat",
                value=(
                    f"Tổng: **{activity_stat['message_count']:,}** tin\n"
                    f"7 ngày qua: **{activity_stat['messages_7d']:,}** tin\n"
                    f"Ngày kỷ lục: {best_day_str}\n"
                    f"Media: **{media_total:,}** • Reply: **{c_stats.get('replies', 0):,}**"
                ),
                inline=True,
            )
            embed.add_field(
                name="Voice & Nhịp hoạt động",
                value=(
                    f"Voice: **{format_voice_minutes(activity_stat['voice_seconds'])}**\n"
                    f"Chuyên cần: **{activity_stat['active_days']} ngày** (Streak: **{streak_max}**)\n"
                    f"Giờ cao điểm: {peak_str}"
                    + (f"\nKênh ruột: `#{fav_ch}`" if fav_ch else "")
                    + (f"\nTop emoji: {top_em_str}" if top_em_str else "")
                ),
                inline=True,
            )

        embed.add_field(name=f"Vai trò ({len(roles)})", value=role_text, inline=False)
        embed.add_field(name="Quyền nổi bật", value=perm_text, inline=False)

        await inter.response.send_message(embed=embed)

    @commands.slash_command(
        name="userinfo", description="Xem hồ sơ và thống kê của thành viên trong server"
    )
    async def userinfo(
        self,
        inter: disnake.ApplicationCommandInteraction,
        user: disnake.Member = commands.Param(
            default=None, description="Thành viên cần xem (mặc định là bạn)"
        ),
    ):
        await self._run_userinfo(inter, user)

    @commands.slash_command(
        name="ui", description="Alias của /userinfo — Xem hồ sơ thành viên"
    )
    async def ui(
        self,
        inter: disnake.ApplicationCommandInteraction,
        user: disnake.Member = commands.Param(
            default=None, description="Thành viên cần xem (mặc định là bạn)"
        ),
    ):
        await self._run_userinfo(inter, user)


def setup(bot: commands.Bot):
    bot.add_cog(UserInfo(bot))
