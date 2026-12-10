import json
from pathlib import Path

import disnake
from disnake.ext import commands

import config
from utils.ui import Theme, info_embed, make_embed, send_error


CATEGORY_DISPLAY: dict[str, str] = {
    "fastest_grab": "Fastest Grab",
    "slowest_grab": "Slowest Grab",
    "burn_highest": "Highest Burn",
}


class Records(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.server_record_path = Path(config.SERVER_RECORD_FILE)
        self.user_record_path = Path(config.USER_RECORD_FILE)

    def _load_json(self, path: Path, default):
        if not path.exists():
            return default
        try:
            with path.open("r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            return default
        return data if isinstance(data, type(default)) else default

    def _format_value(self, category: str, value) -> str:
        if category in ("fastest_grab", "slowest_grab"):
            return f"**`{value}s`**"
        if category == "burn_highest":
            return f"**`{value:,}`** gold/bits" if isinstance(value, (int, float)) else f"**`{value}`**"
        return f"**`{value}`**"

    def _add_record_fields(self, embed: disnake.Embed, records: list[dict], *, include_user: bool) -> int:
        added = 0
        for rec in records:
            if not isinstance(rec, dict):
                continue
            category = rec.get("category", "unknown")
            label = CATEGORY_DISPLAY.get(category, category)
            value_text = self._format_value(category, rec.get("value", "N/A"))

            lines = [f"Thành tích: {value_text}"]
            if include_user and rec.get("userid"):
                lines.append(f"Người giữ: <@{rec['userid']}>")
            if rec.get("cardcode"):
                lines.append(f"Mã thẻ: `{rec['cardcode']}`")
            if rec.get("message_link"):
                lines.append(f"[Xem tin nhắn gốc]({rec['message_link']})")

            embed.add_field(name=label, value="\n".join(lines), inline=True)
            added += 1
        return added

    def _get_user_record_entry(self, records: list[dict], userid: int) -> dict | None:
        return next((item for item in records if isinstance(item, dict) and item.get("userid") == userid), None)

    async def _run_record(
        self,
        inter: disnake.ApplicationCommandInteraction,
        scope: str,
        target: disnake.User | None,
    ):
        try:
            if scope == "server":
                records = self._load_json(self.server_record_path, [])
                if not isinstance(records, list) or not records:
                    await inter.response.send_message(
                        embed=info_embed("Karuta Server Records", "Chưa có dữ liệu kỷ lục nào của server.")
                    )
                    return

                embed = make_embed(
                    title="Karuta Server Records",
                    description="Các kỷ lục nổi bật nhất từng được ghi nhận trong server.",
                    color=Theme.GOLD,
                    thumbnail=inter.guild.icon.url if inter.guild and inter.guild.icon else None,
                    requester=inter.author,
                )
                added = self._add_record_fields(embed, records, include_user=True)
                if added == 0:
                    embed.description = "Không có dữ liệu kỷ lục server hợp lệ."
                await inter.response.send_message(embed=embed)
                return

            records = self._load_json(self.user_record_path, [])
            if not isinstance(records, list):
                records = []
            selected_user = target or inter.author
            user_entry = self._get_user_record_entry(records, selected_user.id)

            if user_entry is None or not user_entry.get("record"):
                await inter.response.send_message(
                    embed=info_embed(
                        f"Karuta Records — {selected_user.display_name}",
                        f"Chưa có kỷ lục Karuta nào được ghi nhận cho {selected_user.mention}.",
                        thumbnail=selected_user.display_avatar.url,
                    )
                )
                return

            embed = make_embed(
                title=f"Karuta Records — {selected_user.display_name}",
                description=f"Kỷ lục cá nhân của {selected_user.mention}",
                color=Theme.PRIMARY,
                thumbnail=selected_user.display_avatar.url,
                requester=inter.author,
            )
            self._add_record_fields(embed, user_entry.get("record", []), include_user=False)
            await inter.response.send_message(embed=embed)

        except Exception as exc:
            await send_error(inter, f"Đã xảy ra lỗi khi đọc record: `{exc}`")

    @commands.slash_command(name="record", description="Xem bảng kỷ lục Karuta đã lưu")
    async def record(
        self,
        inter: disnake.ApplicationCommandInteraction,
        scope: str = commands.Param(choices=["server", "user"], description="Chọn loại kỷ lục muốn xem"),
        target: disnake.User = commands.Param(default=None, description="Người dùng muốn xem kỷ lục (tùy chọn)"),
    ):
        await self._run_record(inter, scope, target)

    @commands.slash_command(name="rec", description="Alias của /record — Xem bảng kỷ lục Karuta")
    async def rec(
        self,
        inter: disnake.ApplicationCommandInteraction,
        scope: str = commands.Param(choices=["server", "user"], description="Chọn loại kỷ lục muốn xem"),
        target: disnake.User = commands.Param(default=None, description="Người dùng muốn xem kỷ lục (tùy chọn)"),
    ):
        await self._run_record(inter, scope, target)


def setup(bot: commands.Bot):
    bot.add_cog(Records(bot))
