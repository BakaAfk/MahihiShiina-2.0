from datetime import datetime
import json
from pathlib import Path

import disnake
from disnake.ext import commands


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
    async def afk(self, inter: disnake.ApplicationCommandInteraction, reason: str = "AFK"):
        """Set AFK status for the user"""
        user_id = str(inter.author.id)

        self.afk_users[user_id] = {
            "reason": reason,
            "timestamp": datetime.now().isoformat(),
            "guild_id": str(inter.guild.id) if inter.guild else None,
            "channel_id": str(inter.channel.id) if inter.channel else None,
        }
        self.save_afk_users()

        embed = disnake.Embed(
            title="Đã Đặt Trạng Thái AFK",
            description=f"Bạn hiện đang AFK: **{reason}**",
            color=disnake.Color.blue(),
            timestamp=datetime.now(),
        )
        embed.set_footer(text=f"Đặt bởi {inter.author.display_name}")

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

            afk_time = datetime.fromisoformat(afk_data["timestamp"])
            duration = datetime.now() - afk_time

            await message.channel.send(
                f"{message.author.mention} đã trở lại sau **{self.format_duration(duration)}**!"
            )

        notified: set[str] = set()
        for mention in message.mentions:
            mentioned_user_id = str(mention.id)
            if mentioned_user_id in notified or mentioned_user_id == user_id:
                continue
            if mentioned_user_id in self.afk_users:
                notified.add(mentioned_user_id)
                afk_data = self.afk_users[mentioned_user_id]
                afk_time = datetime.fromisoformat(afk_data["timestamp"])
                duration = datetime.now() - afk_time

                await message.channel.send(
                    f"{mention.mention} đang AFK: **{afk_data['reason']}**\n"
                    f"Họ đã AFK trong **{self.format_duration(duration)}**"
                )

    def format_duration(self, duration):
        """Format duration in a readable way"""
        total_seconds = max(0, int(duration.total_seconds()))

        if total_seconds < 60:
            return f"{total_seconds} giây"
        elif total_seconds < 3600:
            minutes = total_seconds // 60
            return f"{minutes} phút"
        elif total_seconds < 86400:
            hours = total_seconds // 3600
            return f"{hours} giờ"
        else:
            days = total_seconds // 86400
            return f"{days} ngày"

    @commands.slash_command(name="afklist", description="Hiển thị tất cả người dùng đang AFK")
    async def afklist(self, inter: disnake.ApplicationCommandInteraction):
        """Show list of all AFK users"""
        if not self.afk_users:
            embed = disnake.Embed(
                title="Người Dùng AFK",
                description="Không có người dùng nào đang AFK",
                color=disnake.Color.blue(),
            )
            await inter.response.send_message(embed=embed, ephemeral=True)
            return

        await inter.response.defer(ephemeral=True)

        embed = disnake.Embed(
            title="Người Dùng Đang AFK",
            color=disnake.Color.blue(),
            timestamp=datetime.now(),
        )

        for user_id, afk_data in list(self.afk_users.items())[:25]:
            try:
                user = self.bot.get_user(int(user_id)) or await self.bot.fetch_user(int(user_id))
                display_name = user.display_name
            except Exception:
                display_name = f"User {user_id}"

            try:
                afk_time = datetime.fromisoformat(afk_data["timestamp"])
                duration = datetime.now() - afk_time
                duration_text = self.format_duration(duration)
            except Exception:
                duration_text = "Không rõ"

            embed.add_field(
                name=display_name,
                value=f"Lý do: {afk_data.get('reason', 'AFK')}\nThời gian: {duration_text}",
                inline=False,
            )

        await inter.edit_original_message(embed=embed)

    @commands.slash_command(name="removeafk", description="Gỡ bỏ trạng thái AFK cho bản thân hoặc người dùng khác")
    async def removeafk(self, inter: disnake.ApplicationCommandInteraction, user: disnake.Member = None):
        """Remove AFK status for the user"""
        target_user = user or inter.author

        if target_user.id != inter.author.id:
            perms = inter.author.guild_permissions
            if not (perms.manage_messages or perms.administrator):
                await inter.response.send_message(
                    "Bạn cần quyền `Manage Messages` để gỡ trạng thái AFK của người khác.",
                    ephemeral=True,
                )
                return

        user_id = str(target_user.id)
        if user_id not in self.afk_users:
            await inter.response.send_message(f"{target_user.mention} hiện không đang AFK.", ephemeral=True)
            return

        del self.afk_users[user_id]
        self.save_afk_users()
        await inter.response.send_message(f"Trạng thái AFK đã được gỡ bỏ cho {target_user.mention}")


def setup(bot: commands.Bot):
    bot.add_cog(AFK(bot))