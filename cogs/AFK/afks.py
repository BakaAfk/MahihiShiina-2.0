from datetime import datetime
import json
from pathlib import Path

import disnake
from disnake.ext import commands

from utils.ui import (
    EmbedPaginatorView,
    Theme,
    chunk_items,
    format_duration,
    info_embed,
    make_embed,
    send_error,
    success_embed,
    truncate,
)


class AFK(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.afk_file = Path(__file__).resolve().parent / "afks.json"
        self.afk_users = self.load_afk_users()

    def load_afk_users(self):
        """Load AFK users from JSON file"""
        if self.afk_file.exists():
            try:
                with self.afk_file.open("r", encoding="utf-8") as f:
                    data = json.load(f)
                    return data if isinstance(data, dict) else {}
            except (OSError, json.JSONDecodeError):
                return {}
        return {}

    def save_afk_users(self):
        """Save AFK users to JSON file"""
        try:
            with self.afk_file.open("w", encoding="utf-8") as f:
                json.dump(self.afk_users, f, indent=4, ensure_ascii=False)
        except OSError as e:
            print(f"Error saving AFK users: {e}")

    @commands.slash_command(name="afk", description="Đặt trạng thái AFK")
    async def afk(
        self,
        inter: disnake.ApplicationCommandInteraction,
        reason: str = commands.Param(default="AFK", description="Lý do tạm vắng"),
    ):
        """Set AFK status for the user"""
        now = datetime.now()
        user_id = str(inter.author.id)

        self.afk_users[user_id] = {
            "reason": reason,
            "timestamp": now.isoformat(),
            "guild_id": str(inter.guild.id) if inter.guild else None,
            "channel_id": str(inter.channel.id) if inter.channel else None,
        }
        self.save_afk_users()

        embed = make_embed(
            title="Đã bật trạng thái AFK",
            description=f"Mọi người nhắc tới bạn sẽ được thông báo tự động.\n> **Lý do:** {truncate(reason, 300)}",
            color=Theme.INFO,
            author=inter.author,
            thumbnail=inter.author.display_avatar.url,
        )
        embed.add_field(name="Bắt đầu", value=f"<t:{int(now.timestamp())}:R>", inline=True)
        await inter.response.send_message(embed=embed, ephemeral=True)

    @commands.Cog.listener()
    async def on_message(self, message: disnake.Message):
        """Handle AFK removal and mentions"""
        if message.author.bot or message.guild is None:
            return

        user_id = str(message.author.id)

        if user_id in self.afk_users:
            afk_data = self.afk_users.pop(user_id)
            self.save_afk_users()

            try:
                afk_time = datetime.fromisoformat(afk_data["timestamp"])
                duration_text = format_duration((datetime.now() - afk_time).total_seconds())
            except Exception:
                duration_text = "một lúc"

            welcome_embed = make_embed(
                description=f"Chào mừng {message.author.mention} đã quay trở lại! *(AFK trong **{duration_text}**)*",
                color=Theme.SUCCESS,
                use_now=False,
            )
            await message.channel.send(embed=welcome_embed, delete_after=15)

        notified: set[str] = set()
        for mention in message.mentions:
            mentioned_user_id = str(mention.id)
            if mentioned_user_id in notified or mentioned_user_id == user_id:
                continue
            if mentioned_user_id in self.afk_users:
                notified.add(mentioned_user_id)
                afk_data = self.afk_users[mentioned_user_id]
                try:
                    afk_time = datetime.fromisoformat(afk_data["timestamp"])
                    ts_text = f"<t:{int(afk_time.timestamp())}:R>"
                except Exception:
                    ts_text = "không rõ"

                afk_notice = make_embed(
                    description=(
                        f"{mention.mention} hiện đang **AFK** ({ts_text})\n"
                        f"> **Lý do:** {truncate(afk_data.get('reason', 'AFK'), 300)}"
                    ),
                    color=Theme.INFO,
                    use_now=False,
                )
                await message.channel.send(embed=afk_notice)

    @commands.slash_command(name="afklist", description="Hiển thị tất cả người dùng đang AFK")
    async def afklist(self, inter: disnake.ApplicationCommandInteraction):
        """Show list of all AFK users"""
        if not self.afk_users:
            await inter.response.send_message(
                embed=info_embed("Danh sách AFK trống", "Hiện không có thành viên nào đang AFK."),
                ephemeral=True,
            )
            return

        await inter.response.defer(ephemeral=True)

        items = list(self.afk_users.items())
        pages = chunk_items(items, 8)
        embeds: list[disnake.Embed] = []

        for page_idx, page_items in enumerate(pages, start=1):
            embed = make_embed(
                title=f"Thành viên đang AFK ({len(items)})",
                color=Theme.INFO,
                requester=inter.author,
                footer=f"Trang {page_idx}/{len(pages)} • Tổng {len(items)} người đang AFK",
                footer_icon=inter.author.display_avatar.url,
            )
            for user_id, afk_data in page_items:
                try:
                    uid = int(user_id)
                    member = inter.guild.get_member(uid) if inter.guild else None
                    user = member or self.bot.get_user(uid) or await self.bot.fetch_user(uid)
                    display_name = user.display_name
                except Exception:
                    display_name = f"User {user_id}"

                try:
                    afk_time = datetime.fromisoformat(afk_data["timestamp"])
                    when_text = f"<t:{int(afk_time.timestamp())}:R>"
                except Exception:
                    when_text = "Không rõ"

                reason = truncate(afk_data.get("reason", "AFK"), 200)
                embed.add_field(
                    name=display_name,
                    value=f"Lý do: {reason} • Bắt đầu: {when_text}",
                    inline=False,
                )
            embeds.append(embed)

        if len(embeds) == 1:
            await inter.edit_original_message(embed=embeds[0])
        else:
            view = EmbedPaginatorView(embeds, author_id=inter.author.id)
            await inter.edit_original_message(embed=embeds[0], view=view)

    async def _run_removeafk(self, inter: disnake.ApplicationCommandInteraction, user: disnake.Member | None):
        target_user = user or inter.author

        if target_user.id != inter.author.id:
            perms = inter.author.guild_permissions
            if not (perms.manage_messages or perms.administrator):
                await send_error(
                    inter,
                    "Bạn cần quyền `Manage Messages` để gỡ trạng thái AFK của người khác.",
                    title="Thiếu quyền hạn",
                )
                return

        user_id = str(target_user.id)
        if user_id not in self.afk_users:
            await inter.response.send_message(
                embed=info_embed("Không ở trạng thái AFK", f"{target_user.mention} hiện không đang AFK."),
                ephemeral=True,
            )
            return

        del self.afk_users[user_id]
        self.save_afk_users()
        await inter.response.send_message(
            embed=success_embed(
                "Đã gỡ trạng thái AFK",
                f"Trạng thái AFK của {target_user.mention} đã được gỡ bỏ.",
                requester=inter.author,
            )
        )

    @commands.slash_command(name="removeafk", description="Gỡ bỏ trạng thái AFK cho bản thân hoặc người dùng khác")
    async def removeafk(
        self,
        inter: disnake.ApplicationCommandInteraction,
        user: disnake.Member = commands.Param(default=None, description="Thành viên cần gỡ AFK"),
    ):
        await self._run_removeafk(inter, user)

    @commands.slash_command(name="unafk", description="Alias của /removeafk — Gỡ bỏ trạng thái AFK")
    async def unafk(
        self,
        inter: disnake.ApplicationCommandInteraction,
        user: disnake.Member = commands.Param(default=None, description="Thành viên cần gỡ AFK"),
    ):
        await self._run_removeafk(inter, user)


def setup(bot: commands.Bot):
    bot.add_cog(AFK(bot))
