from pathlib import Path

import disnake
from disnake.ext import commands

import config
from utils.ui import Theme, make_embed, progress_bar, rank_label, send_error


class Counts(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    def _load_counts(self) -> dict[str, int]:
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
        return count_dict

    @commands.slash_command(description="Xem số lần yêu trường của bạn hoặc thành viên khác")
    async def count(
        self,
        inter: disnake.ApplicationCommandInteraction,
        user: disnake.Member = commands.Param(default=None, description="Thành viên muốn kiểm tra (tùy chọn)"),
    ):
        try:
            target = user or inter.author
            count_dict = self._load_counts()
            user_id = str(target.id)
            count_value = count_dict.get(user_id, 0)

            ranked = sorted(count_dict.items(), key=lambda x: x[1], reverse=True)
            rank_pos = next((idx for idx, (uid, _) in enumerate(ranked, start=1) if uid == user_id), None)
            top_value = ranked[0][1] if ranked else 0
            ratio = (count_value / top_value * 100) if top_value > 0 else 0.0

            embed = make_embed(
                title="Thống kê Yêu Trường",
                description=f"Thành tích của {target.mention}",
                color=Theme.GOLD,
                thumbnail=target.display_avatar.url,
                requester=inter.author,
            )
            embed.add_field(name="Số lần", value=f"**{count_value:,}** lần", inline=True)
            embed.add_field(
                name="Hạng hiện tại",
                value=rank_label(rank_pos) if rank_pos else "Chưa xếp hạng",
                inline=True,
            )
            if top_value > 0:
                embed.add_field(
                    name="So với Top 1",
                    value=f"`{progress_bar(ratio)}` **{ratio:.0f}%** (Top 1: {top_value:,} lần)",
                    inline=False,
                )

            await inter.response.send_message(embed=embed)

        except Exception as exc:
            await send_error(inter, f"Đã xảy ra lỗi khi đọc dữ liệu: `{exc}`")


def setup(bot: commands.Bot):
    bot.add_cog(Counts(bot))
