import io

import aiohttp
import disnake
from disnake.ext import commands

import config
from utils.audit_logger import emit_log
from utils.ui import send_error, success_embed


class Clear(commands.Cog):
    """Clear messages command"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def _run_clear(
        self,
        inter: disnake.ApplicationCommandInteraction,
        amount: int,
        member: disnake.Member | None,
    ):
        await inter.response.defer(ephemeral=True)

        def _check(message):
            if member:
                if message.author != member:
                    return False
                _check.count += 1
                return _check.count <= amount
            return True

        _check.count = 0

        if member:
            deleted_messages = await inter.channel.purge(limit=1000, check=_check)
        else:
            deleted_messages = await inter.channel.purge(limit=amount)

        summary = success_embed(
            "Đã dọn dẹp tin nhắn",
            f"Đã xóa thành công **{len(deleted_messages)}** tin nhắn trong {inter.channel.mention}.",
            requester=inter.author,
        )
        if member:
            summary.add_field(name="Bộ lọc thành viên", value=member.mention, inline=True)
        summary.add_field(name="Số lượng yêu cầu", value=f"`{amount}`", inline=True)

        try:
            await inter.edit_original_message(embed=summary)
        except disnake.NotFound:
            await inter.followup.send(embed=summary, ephemeral=True)

        # STRICT RULE: Vent channel logs ONLY go to OWNER_ID via DM; never output publicly or to logs.db.
        if inter.channel.id == config.VENT_CHANNEL_ID:
            try:
                user = self.bot.get_user(config.OWNER_ID) or await self.bot.fetch_user(config.OWNER_ID)
            except Exception as exc:
                print(f"[VENT CLEAR] Không thể lấy thông tin owner: {exc}")
                return

            if user:
                async with aiohttp.ClientSession() as session:
                    for msg in reversed(deleted_messages):
                        try:
                            parts = [msg.content] if msg.content else []
                            if msg.flags.voice:
                                parts.append("(Tin nhắn thoại / Voice message)")
                            if msg.stickers:
                                sticker_names = ", ".join(s.name for s in msg.stickers)
                                parts.append(f"(Stickers: {sticker_names})")
                            content = "\n".join(parts) or "(Không có nội dung)"
                            await user.send(
                                f"[VENT CLEAR] {msg.author.mention} trong {inter.channel.mention}:\n{content}"
                            )

                            for attachment in msg.attachments:
                                try:
                                    async with session.get(attachment.url) as resp:
                                        if resp.status == 200:
                                            data = await resp.read()
                                            file = disnake.File(io.BytesIO(data), filename=attachment.filename)
                                            await user.send(file=file)
                                        else:
                                            await user.send(
                                                f"Không thể tải file đính kèm (HTTP {resp.status}): {attachment.filename}"
                                            )
                                except Exception as exc:
                                    print(f"[VENT CLEAR] Lỗi gửi attachment {attachment.filename}: {exc}")
                        except (disnake.Forbidden, disnake.HTTPException) as exc:
                            print(f"[VENT CLEAR] Không thể gửi tin nhắn đến owner: {exc}")
            return

        if inter.guild is not None:
            await emit_log(
                self.bot,
                guild_id=inter.guild.id,
                category="moderation",
                action="clear_messages",
                level="warn",
                actor=inter.author,
                target=member,
                channel=inter.channel,
                title="Dọn dẹp tin nhắn (/clear)",
                summary=f"{inter.author.display_name} đã xóa {len(deleted_messages)} tin nhắn tại #{getattr(inter.channel, 'name', inter.channel.id)}.",
                details={"deleted_count": len(deleted_messages), "requested": amount},
                respect_ignore_user=False,
            )

    @commands.slash_command(name="clear", description="Xóa nhanh tin nhắn trong kênh hiện tại")
    @commands.has_permissions(manage_messages=True)
    async def clear(
        self,
        inter: disnake.ApplicationCommandInteraction,
        amount: int = commands.Param(ge=1, le=1000, description="Số lượng tin nhắn muốn xóa"),
        member: disnake.Member = commands.Param(default=None, description="Chỉ xóa tin nhắn của thành viên này (tùy chọn)"),
    ):
        await self._run_clear(inter, amount, member)

    @commands.slash_command(name="purge", description="Alias của /clear — Xóa nhanh tin nhắn trong kênh hiện tại")
    @commands.has_permissions(manage_messages=True)
    async def purge(
        self,
        inter: disnake.ApplicationCommandInteraction,
        amount: int = commands.Param(ge=1, le=1000, description="Số lượng tin nhắn muốn xóa"),
        member: disnake.Member = commands.Param(default=None, description="Chỉ xóa tin nhắn của thành viên này (tùy chọn)"),
    ):
        await self._run_clear(inter, amount, member)

    @clear.error
    @purge.error
    async def clear_error(self, inter: disnake.ApplicationCommandInteraction, error):
        if isinstance(error, commands.MissingPermissions):
            await send_error(inter, "Bạn cần quyền `Manage Messages` để sử dụng lệnh này.", title="Thiếu quyền hạn")
        else:
            await send_error(inter, f"Không thể xóa tin nhắn: `{error}`")


def setup(bot: commands.Bot):
    bot.add_cog(Clear(bot))
