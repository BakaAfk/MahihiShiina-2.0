from pathlib import Path

import disnake
from disnake.ext import commands

import config


class Counts(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.slash_command(description="Xem số lần chửi trường")
    async def count(self, inter: disnake.ApplicationCommandInteraction):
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

            user_id = str(inter.author.id)
            count_value = count_dict.get(user_id, 0)

            await inter.response.send_message(f"Bạn đã chửi trường {count_value} lần")

        except Exception as e:
            await inter.response.send_message(f"Đã xảy ra lỗi khi đọc dữ liệu: {e}", ephemeral=True)


def setup(bot: commands.Bot):
    bot.add_cog(Counts(bot))
