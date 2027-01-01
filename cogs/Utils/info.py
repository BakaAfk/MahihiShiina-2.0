from datetime import UTC, datetime

import disnake
from disnake.ext import commands

from utils.ui import Theme, make_embed, send_error


class OutsideUserInfo(commands.Cog):
    """Get information about any user by their ID, even if they are not in the server"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.slash_command(
        description="Tra cứu thông tin tài khoản Discord bất kỳ bằng User ID"
    )
    async def info(
        self,
        inter: disnake.ApplicationCommandInteraction,
        id: str = commands.Param(
            default=None, description="Discord User ID (để trống để xem của chính bạn)"
        ),
    ):
        try:
            if not id:
                user = await self.bot.fetch_user(inter.author.id)
            else:
                cleaned = id.strip().lstrip("<@!").rstrip(">")
                user_id = int(cleaned)
                if user_id <= 0:
                    raise ValueError("User ID phải là một số nguyên dương.")
                user = await self.bot.fetch_user(user_id)
        except ValueError as ve:
            await send_error(inter, str(ve), title="ID không hợp lệ")
            return
        except disnake.NotFound:
            await send_error(
                inter,
                f"Không tìm thấy người dùng Discord nào với ID `{id}`.",
                title="Không tìm thấy User",
            )
            return
        except Exception as exc:
            await send_error(inter, f"Không thể tra cứu người dùng: `{exc}`")
            return

        acc_created = int(user.created_at.timestamp())
        age_days = max(0, (datetime.now(UTC) - user.created_at).days)
        in_guild = inter.guild.get_member(user.id) is not None if inter.guild else False

        accent_color = user.accent_color if user.accent_color else Theme.INFO
        embed = make_embed(
            title=f"Thông tin tài khoản — {user.display_name}",
            description=f"{user.mention} • `{user}`",
            color=accent_color,
            thumbnail=user.display_avatar.url,
            image=user.banner.url if user.banner else None,
            requester=inter.author,
        )
        embed.add_field(name="User ID", value=f"`{user.id}`", inline=True)
        embed.add_field(
            name="Loại tài khoản",
            value="Bot" if user.bot else "Người dùng",
            inline=True,
        )
        embed.add_field(
            name="Trong server này", value="Có" if in_guild else "Không", inline=True
        )
        embed.add_field(
            name="Ngày tạo tài khoản",
            value=f"<t:{acc_created}:F> (<t:{acc_created}:R> • **{age_days:,} ngày**)",
            inline=False,
        )

        await inter.response.send_message(embed=embed)


def setup(bot: commands.Bot):
    bot.add_cog(OutsideUserInfo(bot))
