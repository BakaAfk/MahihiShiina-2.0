import disnake
from disnake.ext import commands

import config


class BanCommands(commands.Cog):
    """Ban related commands"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def _send_error(self, inter: disnake.ApplicationCommandInteraction, message: str, *, ephemeral: bool = True):
        if inter.response.is_done():
            await inter.followup.send(message, ephemeral=ephemeral)
        else:
            await inter.response.send_message(message, ephemeral=ephemeral)

    @commands.slash_command(description="Ban mấy con gà")
    @commands.has_permissions(ban_members=True)
    async def ban(self, inter: disnake.ApplicationCommandInteraction, user: disnake.User, *, reason: str):
        try:
            await user.send(f"Bạn đã bị ban khỏi {inter.guild.name} với lý do: {reason}")
        except (disnake.Forbidden, disnake.HTTPException):
            pass

        await inter.guild.ban(user, reason=reason)
        await inter.response.send_message(f"Đã ban {user.mention}")

        embed = disnake.Embed(title="Ban", description=f"{user.mention} đã bị ban", color=0xFF0000)
        embed.add_field(name="Moderator", value=inter.author.mention)
        embed.add_field(name="Reason", value=reason)
        embed.set_author(name=str(user), icon_url=user.display_avatar.url)
        log_channel = inter.guild.get_channel(config.LOG_CHANNEL_ID)
        if log_channel:
            await log_channel.send(embed=embed)
        if inter.channel and inter.channel.id != config.LOG_CHANNEL_ID:
            await inter.channel.send(embed=embed)

    @ban.error
    async def ban_error(self, inter: disnake.ApplicationCommandInteraction, error):
        if isinstance(error, commands.MissingPermissions):
            await self._send_error(inter, "Bạn không đủ quyền hạn để sử dụng lệnh này")
        else:
            await self._send_error(inter, f"Đã có lỗi xảy ra: {error}")

    @commands.slash_command(description="Ân xá cho mấy con gà")
    @commands.has_permissions(ban_members=True)
    async def unban(self, inter: disnake.ApplicationCommandInteraction, user: disnake.User):
        await inter.guild.unban(user)
        await inter.response.send_message(f"Đã unban {user.mention}", ephemeral=True)

        embed = disnake.Embed(title="Unban", description=f"{user.mention} đã được unban", color=0x00FF00)
        embed.add_field(name="Moderator", value=inter.author.mention)
        embed.set_author(name=str(user), icon_url=user.display_avatar.url)
        log_channel = inter.guild.get_channel(config.LOG_CHANNEL_ID)
        if log_channel:
            await log_channel.send(embed=embed)
        if inter.channel and inter.channel.id != config.LOG_CHANNEL_ID:
            await inter.channel.send(embed=embed)

    @unban.error
    async def unban_error(self, inter: disnake.ApplicationCommandInteraction, error):
        if isinstance(error, commands.MissingPermissions):
            await self._send_error(inter, "Bạn không đủ quyền hạn để sử dụng lệnh này")
        else:
            await self._send_error(inter, f"Đã có lỗi xảy ra: {error}")

    @commands.slash_command(description="Mấy con gà")
    async def banlist(self, inter: disnake.ApplicationCommandInteraction):
        await inter.response.defer()
        bans = await inter.guild.bans().flatten()

        embed = disnake.Embed(title=f"Danh sách member bị ban ({len(bans)})", color=0xFF0000)
        embed.set_author(name=str(inter.author), icon_url=inter.author.display_avatar.url)

        if not bans:
            embed.description = "Hiện không có member nào bị ban."
        else:
            lines: list[str] = []
            current_len = 0
            shown = 0
            for ban_entry in bans:
                user = ban_entry.user
                reason = ban_entry.reason or "Không có lý do"
                line = f"- **{user}** (`{user.id}`) — Lý do: {reason}"
                if current_len + len(line) + 1 > 3900:
                    remaining = len(bans) - shown
                    lines.append(f"... và còn {remaining} người khác.")
                    break
                lines.append(line)
                current_len += len(line) + 1
                shown += 1
            embed.description = "\n".join(lines)

        await inter.edit_original_message(embed=embed)


def setup(bot: commands.Bot):
    bot.add_cog(BanCommands(bot))
