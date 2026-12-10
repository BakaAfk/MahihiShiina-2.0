from pathlib import Path

import disnake
from disnake.ext import commands

import config
from utils.ui import Theme, info_embed, make_embed, progress_bar, rank_label, send_error


class Tops(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def _run_top(self, inter: disnake.ApplicationCommandInteraction):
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
                await inter.edit_original_message(
                    embed=info_embed("Bảng xếp hạng trống", "Chưa có dữ liệu yêu trường nào được ghi nhận.")
                )
                return

            ranked = sorted(count_dict.items(), key=lambda x: x[1], reverse=True)
            top_entries = ranked[:10]
            max_val = top_entries[0][1] or 1
            total_sum = sum(count_dict.values())

            lines: list[str] = []
            for index, (user_id, val) in enumerate(top_entries, start=1):
                try:
                    uid = int(user_id)
                    member = inter.guild.get_member(uid) if inter.guild else None
                    user = member or self.bot.get_user(uid) or await self.bot.fetch_user(uid)
                    display = user.display_name
                except Exception:
                    display = f"<@{user_id}>"
                pct = val / max_val * 100
                lines.append(f"{rank_label(index)} **{display}** — `{val:,}` lần\n`{progress_bar(pct, 10)}`")

            my_rank = next((i for i, (uid, _) in enumerate(ranked, start=1) if uid == str(inter.author.id)), None)
            my_val = count_dict.get(str(inter.author.id), 0)
            footer = (
                f"Hạng của bạn: #{my_rank} ({my_val:,} lần) • Tổng toàn server: {total_sum:,} lần"
                if my_rank
                else f"Tổng toàn server: {total_sum:,} lần • {len(count_dict)} thành viên"
            )

            embed = make_embed(
                title="Bảng Xếp Hạng Yêu Trường",
                description="\n".join(lines),
                color=Theme.GOLD,
                thumbnail=inter.guild.icon.url if inter.guild and inter.guild.icon else None,
                footer=footer,
                footer_icon=inter.author.display_avatar.url,
            )
            await inter.edit_original_message(embed=embed)

        except Exception as exc:
            await send_error(inter, f"Đã xảy ra lỗi khi đọc dữ liệu: `{exc}`")

    @commands.slash_command(name="top", description="Bảng xếp hạng Top yêu trường")
    async def top(self, inter: disnake.ApplicationCommandInteraction):
        await self._run_top(inter)

    @commands.slash_command(name="lb", description="Alias của /top — Bảng xếp hạng Top yêu trường")
    async def lb(self, inter: disnake.ApplicationCommandInteraction):
        await self._run_top(inter)


def setup(bot: commands.Bot):
    bot.add_cog(Tops(bot))
