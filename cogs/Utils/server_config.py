import disnake
from disnake.ext import commands

import config
from utils.ui import Theme, make_embed, send_error, success_embed


CHANNEL_SETTINGS = {
    "log_channel": "LOG_CHANNEL_ID",
    "dm_dump_channel": "DM_DUMP_CHANNEL_ID",
    "hex_channel": "HEX_CHANNEL_ID",
    "poketwo_channel": "POKETWO_CHANNEL_ID",
    "online_channel": "MEMBER_COUNTER_CHANNEL_IDS.online",
    "offline_channel": "MEMBER_COUNTER_CHANNEL_IDS.offline",
    "idle_channel": "MEMBER_COUNTER_CHANNEL_IDS.idle",
    "dnd_channel": "MEMBER_COUNTER_CHANNEL_IDS.dnd",
}

ROLE_SETTINGS = {
    "muted_role": "MUTED_ROLE_ID",
    "poketwo_ping_role": "POKETWO_PING_ROLE_ID",
}


class ServerConfig(commands.Cog):
    """Server config commands"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    def _fmt_channel(self, guild: disnake.Guild | None, channel_id: int) -> str:
        ch = guild.get_channel(channel_id) if guild else None
        status = "[OK]" if ch else "[Chưa thấy]"
        return f"`{status}` <#{channel_id}>"

    def _fmt_role(self, guild: disnake.Guild | None, role_id: int) -> str:
        role = guild.get_role(role_id) if guild else None
        status = "[OK]" if role else "[Chưa thấy]"
        return f"`{status}` <@&{role_id}>"

    def _current_config_embed(self, guild: disnake.Guild | None, requester: disnake.abc.User) -> disnake.Embed:
        embed = make_embed(
            title="Cấu hình Bot cho Server",
            description="Trạng thái cấu hình hiện tại (`[OK]` hợp lệ • `[Chưa thấy]` không tồn tại trong server).",
            color=Theme.PRIMARY,
            thumbnail=guild.icon.url if guild and guild.icon else None,
            requester=requester,
        )
        embed.add_field(
            name="Kênh chức năng",
            value=(
                f"**Log:** {self._fmt_channel(guild, config.LOG_CHANNEL_ID)}\n"
                f"**Modmail / DM Dump:** {self._fmt_channel(guild, config.DM_DUMP_CHANNEL_ID)}\n"
                f"**Hex Decode:** {self._fmt_channel(guild, config.HEX_CHANNEL_ID)}\n"
                f"**Poketwo:** {self._fmt_channel(guild, config.POKETWO_CHANNEL_ID)}"
            ),
            inline=False,
        )
        embed.add_field(
            name="Vai trò (Roles)",
            value=(
                f"**Muted Role:** {self._fmt_role(guild, config.MUTED_ROLE_ID)}\n"
                f"**Poketwo Ping:** {self._fmt_role(guild, config.POKETWO_PING_ROLE_ID)}"
            ),
            inline=True,
        )
        embed.add_field(
            name="Kênh đếm thành viên",
            value=(
                f"Online: {self._fmt_channel(guild, config.MEMBER_COUNTER_CHANNEL_IDS['online'])}\n"
                f"Offline: {self._fmt_channel(guild, config.MEMBER_COUNTER_CHANNEL_IDS['offline'])}\n"
                f"Idle: {self._fmt_channel(guild, config.MEMBER_COUNTER_CHANNEL_IDS['idle'])}\n"
                f"DND: {self._fmt_channel(guild, config.MEMBER_COUNTER_CHANNEL_IDS['dnd'])}"
            ),
            inline=True,
        )
        dash_state = "Đang bật" if getattr(config, "DASHBOARD_ENABLED", True) else "Đang tắt"
        dash_url = getattr(config, "DASHBOARD_PUBLIC_URL", "")
        embed.add_field(
            name="Web Dashboard",
            value=f"Trạng thái: **{dash_state}**\nPort: `{getattr(config, 'DASHBOARD_PORT', 14640)}` • URL: `{dash_url}`",
            inline=False,
        )
        return embed

    def _set_channel_setting(self, setting: str, channel: disnake.abc.GuildChannel):
        if setting == "log_channel":
            config.set_setting("LOG_CHANNEL_ID", channel.id)
        elif setting == "dm_dump_channel":
            config.set_setting("DM_DUMP_CHANNEL_ID", channel.id)
        elif setting == "hex_channel":
            config.set_setting("HEX_CHANNEL_ID", channel.id)
        elif setting == "poketwo_channel":
            config.set_setting("POKETWO_CHANNEL_ID", channel.id)
        elif setting == "online_channel":
            config.MEMBER_COUNTER_CHANNEL_IDS["online"] = channel.id
            config.set_setting("MEMBER_COUNTER_CHANNEL_IDS", config.MEMBER_COUNTER_CHANNEL_IDS)
        elif setting == "offline_channel":
            config.MEMBER_COUNTER_CHANNEL_IDS["offline"] = channel.id
            config.set_setting("MEMBER_COUNTER_CHANNEL_IDS", config.MEMBER_COUNTER_CHANNEL_IDS)
        elif setting == "idle_channel":
            config.MEMBER_COUNTER_CHANNEL_IDS["idle"] = channel.id
            config.set_setting("MEMBER_COUNTER_CHANNEL_IDS", config.MEMBER_COUNTER_CHANNEL_IDS)
        elif setting == "dnd_channel":
            config.MEMBER_COUNTER_CHANNEL_IDS["dnd"] = channel.id
            config.set_setting("MEMBER_COUNTER_CHANNEL_IDS", config.MEMBER_COUNTER_CHANNEL_IDS)

    def _set_role_setting(self, setting: str, role: disnake.Role):
        if setting == "muted_role":
            config.set_setting("MUTED_ROLE_ID", role.id)
        elif setting == "poketwo_ping_role":
            config.set_setting("POKETWO_PING_ROLE_ID", role.id)

    @commands.slash_command(name="config", description="Cấu hình bot cho server")
    @commands.has_permissions(administrator=True)
    async def config_command(self, inter: disnake.ApplicationCommandInteraction):
        await inter.response.send_message(embed=self._current_config_embed(inter.guild, inter.author), ephemeral=True)

    @config_command.sub_command(name="show", description="Xem cấu hình hiện tại")
    @commands.has_permissions(administrator=True)
    async def config_show(self, inter: disnake.ApplicationCommandInteraction):
        await inter.response.send_message(embed=self._current_config_embed(inter.guild, inter.author), ephemeral=True)

    @config_command.sub_command(name="channel", description="Đặt channel cho setting")
    @commands.has_permissions(administrator=True)
    async def config_channel(
        self,
        inter: disnake.ApplicationCommandInteraction,
        setting: str = commands.Param(choices=list(CHANNEL_SETTINGS.keys())),
        channel: disnake.abc.GuildChannel = commands.Param(
            channel_types=[disnake.ChannelType.text, disnake.ChannelType.voice],
            description="Chọn kênh text hoặc voice",
        ),
    ):
        self._set_channel_setting(setting, channel)
        embed = success_embed(
            "Đã cập nhật Channel Config",
            f"Thiết lập **`{setting}`** đã được gán cho {channel.mention}.",
            requester=inter.author,
        )
        await inter.response.send_message(embed=embed, ephemeral=True)

    @config_command.sub_command(name="role", description="Đặt role cho setting")
    @commands.has_permissions(administrator=True)
    async def config_role(
        self,
        inter: disnake.ApplicationCommandInteraction,
        setting: str = commands.Param(choices=list(ROLE_SETTINGS.keys())),
        role: disnake.Role = commands.Param(),
    ):
        self._set_role_setting(setting, role)
        embed = success_embed(
            "Đã cập nhật Role Config",
            f"Thiết lập **`{setting}`** đã được gán cho {role.mention}.",
            requester=inter.author,
        )
        await inter.response.send_message(embed=embed, ephemeral=True)

    @config_command.sub_command(name="reset", description="Reset toàn bộ config về mặc định")
    @commands.has_permissions(administrator=True)
    async def config_reset(self, inter: disnake.ApplicationCommandInteraction):
        config.reset_setting()
        embed = success_embed(
            "Đã đặt lại cấu hình",
            "Toàn bộ cấu hình server đã được khôi phục về mặc định.",
            requester=inter.author,
        )
        await inter.response.send_message(embed=embed, ephemeral=True)

    @config_command.error
    @config_show.error
    @config_channel.error
    @config_role.error
    @config_reset.error
    async def config_error(self, inter: disnake.ApplicationCommandInteraction, error):
        if isinstance(error, commands.MissingPermissions):
            await send_error(inter, "Bạn cần quyền `Administrator` để quản lý cấu hình server.", title="Thiếu quyền hạn")
        else:
            await send_error(inter, f"Đã có lỗi xảy ra: `{error}`")


def setup(bot: commands.Bot):
    bot.add_cog(ServerConfig(bot))
