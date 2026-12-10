import io

import aiohttp
import disnake
from disnake.ext import commands

import config


class DeleteChecker(commands.Cog):
    """Logging deleted messages"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    def _describe_message_content(self, message: disnake.Message) -> str:
        parts: list[str] = []
        if message.content:
            parts.append(message.content)
        if message.flags.voice:
            parts.append("(Tin nhắn thoại / Voice message)")
        if message.stickers:
            parts.append("(Stickers: " + ", ".join(s.name for s in message.stickers) + ")")
        if message.embeds and not message.content:
            parts.append(f"({len(message.embeds)} embed)")
        return "\n".join(parts) or "(Không có nội dung)"

    @commands.Cog.listener()
    async def on_message_delete(self, message: disnake.Message):
        if message.author.bot:
            return

        # STRICT RULE: Vent channel logs ONLY go to OWNER_ID via DM; never output to vent or any public channel.
        if message.channel.id == config.VENT_CHANNEL_ID:
            try:
                user = self.bot.get_user(config.OWNER_ID) or await self.bot.fetch_user(config.OWNER_ID)
                if not user:
                    return

                content = self._describe_message_content(message)
                await user.send(
                    f"[VENT DELETE] {message.author.mention} trong {message.channel.mention}:\n{content}"
                )

                if message.attachments:
                    async with aiohttp.ClientSession() as session:
                        for attachment in message.attachments:
                            try:
                                async with session.get(attachment.url) as resp:
                                    if resp.status == 200:
                                        data = await resp.read()
                                        file = disnake.File(io.BytesIO(data), filename=attachment.filename)
                                        await user.send(file=file)
                                    else:
                                        await user.send(
                                            f"[VENT DELETE] Không thể tải file đính kèm (HTTP {resp.status}): "
                                            f"{attachment.filename} ({attachment.content_type or 'unknown'})"
                                        )
                            except Exception as exc:
                                print(f"[VENT DELETE] Lỗi gửi attachment {attachment.filename}: {exc}")
            except Exception as exc:
                print(f"[VENT DELETE] Lỗi gửi DM cho owner: {exc}")
            return

        if message.author.id == config.IGNORE_LOG_USER_ID:
            return

        channel = self.bot.get_channel(config.LOG_CHANNEL_ID)
        if not channel:
            return

        be4 = await message.channel.history(limit=10, before=message).flatten()
        found_message = be4[0] if be4 else None

        embed = disnake.Embed(
            title="Delete ehe",
            color=disnake.Color.red(),
        )

        content_parts = [self._describe_message_content(message)]
        if message.attachments:
            content_parts.extend(attachment.url for attachment in message.attachments)
        content = "\n".join(content_parts)
        if len(content) > 1024:
            content = content[:1020] + "..."

        embed.add_field(name="Tin nhắn bị xóa", value=content, inline=False)
        embed.add_field(name="Người gửi", value=message.author.mention, inline=False)
        embed.add_field(name="Channel", value=message.channel.mention, inline=False)

        if found_message:
            embed.add_field(name="Link dị điểm", value=f"[Jump to message]({found_message.jump_url})")

        embed.set_footer(text=f"ID: {message.id}")
        await channel.send(embed=embed)


def setup(bot: commands.Bot):
    bot.add_cog(DeleteChecker(bot))