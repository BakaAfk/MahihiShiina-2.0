import disnake
from disnake.ext import commands


class UserInfo(commands.Cog):
    """Get information about a user"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.slash_command(description="Lấy thông tin của user")
    async def userinfo(self, inter: disnake.ApplicationCommandInteraction, user: disnake.Member = None):
        if not user:
            user = inter.author

        acc_created = int(user.created_at.timestamp())
        acc_join = f"<t:{int(user.joined_at.timestamp())}:F>" if user.joined_at else "Không rõ"

        rank = "Member"
        if user.guild_permissions.administrator:
            perm = "Admin"
            rank = "Server Admin"
        else:
            perm_list = [perm_name for perm_name, allowed in user.guild_permissions if allowed]
            perm_real = [
                "manage_guild",
                "manage_roles",
                "manage_channels",
                "manage_messages",
                "manage_webhooks",
                "manage_nicknames",
                "manage_emojis",
                "kick_members",
                "ban_members",
                "mention_everyone",
            ]
            perm = "\n".join(p for p in perm_list if p in perm_real) or "Không có"

        roles = [role.mention for role in user.roles if role.name != "@everyone"]
        role_text = " ".join(roles) if roles else "Không có"
        if len(role_text) > 1024:
            role_text = role_text[:1020] + "..."

        if user.bot:
            rank = "Bot"
        elif inter.guild and user == inter.guild.owner:
            rank = "Server Owner"

        embed = disnake.Embed(title=f"Thông tin của {user}", color=inter.user.color, timestamp=inter.created_at)
        embed.set_footer(
            text=f"Requested bởi {inter.author} | ID: {inter.author.id}",
            icon_url=inter.author.display_avatar.url,
        )
        embed.set_author(name=str(user), icon_url=user.display_avatar.url)
        embed.set_thumbnail(url=user.display_avatar.url)
        embed.add_field(name="User ID", value=str(user.id), inline=False)
        embed.add_field(name="Ngày tạo tài khoản", value=f"<t:{acc_created}:F>", inline=False)
        embed.add_field(name="Ngày tham gia server", value=acc_join, inline=False)
        embed.add_field(name="Vai trò", value=role_text, inline=False)
        embed.add_field(name="Trạng thái", value=str(user.status), inline=True)
        embed.add_field(name="Quyền công dân", value=perm, inline=True)
        embed.add_field(name="Rank", value=rank, inline=False)
        await inter.response.send_message(embed=embed)


def setup(bot: commands.Bot):
    bot.add_cog(UserInfo(bot))