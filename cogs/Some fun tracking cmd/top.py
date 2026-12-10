from pathlib import Path

import disnake
from disnake.ext import commands

import config


class Tops(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.slash_command(description="Top yêu trường")
    async def top(self, inter: disnake.ApplicationCommandInteraction):
        await inter.response.defer()
        try:
            counter_path = Path(config.TRUONG_COUNTER_FILE)
            count_dict: dict[str, int] = {}
            if counter_path.exists():
                with counter_path.open("r", encoding="utf-8") as f:
                    for line in f:
                        parts = line.split()
                        if len(parts) != 2:
                            continue
                        user_id, count_value = parts
                        try:
                            count_dict[user_id] = int(count_value)
                        except ValueError:
                            continue

            if not count_dict:
                await inter.edit_original_message(content="Chưa có dữ liệu hợp lệ trong danh sách.")
                return

            top_ids = sorted(count_dict, key=lambda x: count_dict[x], reverse=True)[:10]
            lines: list[str] = []
            for index, user_id in enumerate(top_ids, start=1):
                try:
                    uid = int(user_id)
                    user = self.bot.get_user(uid) or await self.bot.fetch_user(uid)
                    display = user.display_name
                except Exception:
                    display = f"<@{user_id}>"
                lines.append(f"**{index}.** {display} — **{count_dict[user_id]}** lần")

            embed = disnake.Embed(
                title="Top Yêu Trường",
                description="\n".join(lines),
                color=disnake.Color.gold(),
            )
            await inter.edit_original_message(embed=embed)

        except Exception as e:
            await inter.edit_original_message(content=f"Đã xảy ra lỗi khi đọc tệp: {e}")


def setup(bot: commands.Bot):
    bot.add_cog(Tops(bot))
