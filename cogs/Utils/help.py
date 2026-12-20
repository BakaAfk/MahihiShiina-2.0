from __future__ import annotations

import disnake
from disnake.ext import commands

import config
from utils.ui import ALIAS_TO_PRIMARY, COMMAND_ALIASES, Theme, make_embed, warning_embed


def _collect_categories(bot: commands.Bot) -> dict[str, list[commands.InvokableSlashCommand]]:
    groups: dict[str, list[commands.InvokableSlashCommand]] = {}

    bucket_map = {
        "BanCommands": "Moderation",
        "KickCommands": "Moderation",
        "MuteCommands": "Moderation",
        "Clear": "Moderation",
        "Communication": "Moderation",
        "SayCommands": "Moderation",
        "ModmailCommands": "Modmail",
        "AFK": "AFK",
        "TowerOfKarma": "Casino (PvE & PvP)",
        "CasinoPvE": "Casino (PvE & PvP)",
        "CasinoPvP": "Casino (PvE & PvP)",
        "TaiXiuLive": "Casino (PvE & PvP)",
        "EconomyCommands": "Economy & Shop",
        "ShopCommands": "Economy & Shop",
        "CooldownCommands": "Economy & Shop",
        "PathwayCommands": "Economy & Shop",
        "StoryCommands": "Economy & Shop",
        "PetCommands": "Economy & Shop",
        "CultivationCommands": "Tu Luyện & Khí Vận",
        "PveCharacter": "Trấn Yêu Tháp (PvE)",
        "PvePhapBao": "Trấn Yêu Tháp (PvE)",
        "PveHunt": "Trấn Yêu Tháp (PvE)",
        "PveBoss": "Trấn Yêu Tháp (PvE)",
        "PveRaid": "Trấn Yêu Tháp (PvE)",
        "PveMisc": "Trấn Yêu Tháp (PvE)",
        "Counts": "Fun & Tracking",
        "Tops": "Fun & Tracking",
        "Records": "Fun & Tracking",
        "VoicechatCommands": "Voice & TTS",
        "TTSs": "Voice & TTS",
        "ServerConfig": "Quản trị & Hệ thống",
        "AdminAuthCommands": "Quản trị & Hệ thống",
        "WispbyteReminder": "Quản trị & Hệ thống",
        "ActivityTracker": "Quản trị & Hệ thống",
        "Stat": "Quản trị & Hệ thống",
        "PingCommand": "Quản trị & Hệ thống",
    }

    for cog_name, cog in sorted(bot.cogs.items(), key=lambda item: item[0].lower()):
        slash_commands = getattr(cog, "get_slash_commands", lambda: [])()
        if not slash_commands:
            continue
        bucket = bucket_map.get(cog_name, "Tiện ích")
        for cmd in slash_commands:
            # Skip standalone alias commands here; they are shown inline under their primary command.
            if cmd.qualified_name in ALIAS_TO_PRIMARY:
                continue
            groups.setdefault(bucket, []).append(cmd)

    for bucket in groups:
        groups[bucket].sort(key=lambda c: c.qualified_name)
    return dict(sorted(groups.items(), key=lambda item: item[0]))


class HelpView(disnake.ui.View):
    def __init__(self, bot: commands.Bot, author: disnake.abc.User, categories: dict[str, list[commands.InvokableSlashCommand]]):
        super().__init__(timeout=180.0)
        self.bot = bot
        self.author = author
        self.categories = categories

        options = [
            disnake.SelectOption(
                label="Tổng quan (Tất cả nhóm lệnh)",
                value="__home__",
                description="Xem nhanh toàn bộ các danh mục lệnh",
                default=True,
            )
        ]
        for name, cmds in list(categories.items())[:24]:
            options.append(
                disnake.SelectOption(
                    label=name[:100],
                    value=name,
                    description=f"{len(cmds)} lệnh chính",
                )
            )

        self.select = disnake.ui.StringSelect(
            placeholder="Chọn danh mục lệnh để xem chi tiết...",
            options=options,
            min_values=1,
            max_values=1,
        )
        self.select.callback = self._on_select
        self.add_item(self.select)

        dashboard_url = getattr(config, "DASHBOARD_PUBLIC_URL", "")
        if getattr(config, "DASHBOARD_ENABLED", False) and dashboard_url:
            self.add_item(
                disnake.ui.Button(
                    label="Mở Server Dashboard",
                    style=disnake.ButtonStyle.link,
                    url=dashboard_url,
                )
            )

    def build_home_embed(self) -> disnake.Embed:
        total_cmds = sum(len(cmds) for cmds in self.categories.values())
        total_aliases = sum(len(COMMAND_ALIASES.get(c.qualified_name, [])) for cmds in self.categories.values() for c in cmds)
        bot_avatar = self.bot.user.display_avatar.url if self.bot.user else None
        embed = make_embed(
            title="Trung tâm trợ giúp — MahihiShiina 2.0",
            description=(
                f"Hiện có **{total_cmds}** lệnh chính (và **{total_aliases}** alias viết tắt) chia thành **{len(self.categories)}** nhóm.\n"
                "Chọn một danh mục ở menu bên dưới để xem mô tả và các alias tương ứng."
            ),
            color=Theme.PRIMARY,
            thumbnail=bot_avatar,
            requester=self.author,
        )

        if not self.categories:
            embed.add_field(name="Trạng thái", value="Chưa có lệnh nào được tải.", inline=False)
            return embed

        for category, cmds in self.categories.items():
            preview = " ".join(f"`/{cmd.qualified_name}`" for cmd in cmds[:10])
            if len(cmds) > 10:
                preview += f" *+{len(cmds) - 10} lệnh khác*"
            embed.add_field(
                name=f"{category} ({len(cmds)})",
                value=preview,
                inline=False,
            )
        return embed

    def build_category_embed(self, category: str) -> disnake.Embed:
        cmds = self.categories.get(category, [])
        lines = []
        for cmd in cmds:
            desc = cmd.description or "Không có mô tả"
            aliases = COMMAND_ALIASES.get(cmd.qualified_name, [])
            alias_text = f" *(Alias: {', '.join(f'`/{a}`' for a in aliases)})*" if aliases else ""
            lines.append(f"- **`/{cmd.qualified_name}`**{alias_text} — {desc}")

        bot_avatar = self.bot.user.display_avatar.url if self.bot.user else None
        return make_embed(
            title=f"Danh mục: {category}",
            description="\n".join(lines) if lines else "Không có lệnh nào trong nhóm này.",
            color=Theme.INFO,
            thumbnail=bot_avatar,
            requester=self.author,
            footer=f"Danh mục {category} • {len(cmds)} lệnh",
            footer_icon=self.author.display_avatar.url,
        )

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.author.id:
            await interaction.response.send_message(
                embed=warning_embed("Không phải menu của bạn", "Hãy dùng `/help` để mở bảng trợ giúp riêng.", use_now=False),
                ephemeral=True,
            )
            return False
        return True

    async def _on_select(self, interaction: disnake.MessageInteraction):
        selected = self.select.values[0]
        for opt in self.select.options:
            opt.default = opt.value == selected

        embed = self.build_home_embed() if selected == "__home__" else self.build_category_embed(selected)
        await interaction.response.edit_message(embed=embed, view=self)


class HelpCommand(commands.Cog):
    """Các câu lệnh của bot"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def _run_help(self, inter: disnake.ApplicationCommandInteraction):
        categories = _collect_categories(self.bot)
        view = HelpView(self.bot, inter.author, categories)
        await inter.response.send_message(embed=view.build_home_embed(), view=view)

    @commands.slash_command(name="help", description="Hiển thị danh sách câu lệnh")
    async def help(self, inter: disnake.ApplicationCommandInteraction):
        await self._run_help(inter)


def setup(bot: commands.Bot):
    bot.add_cog(HelpCommand(bot))
