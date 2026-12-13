import io

import aiohttp
import disnake
from disnake.ext import commands

import config
from utils.audit_logger import emit_log
from utils.ui import Theme, make_embed, truncate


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

        # STRICT RULE: Vent channel logs ONLY go to OWNER_ID via DM; never output to vent, logs.db, or any public channel.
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

        if message.guild is None:
            return

        if message.author.id == config.IGNORE_LOG_USER_ID:
            return

        found_message = None
        try:
            be4 = await message.channel.history(limit=5, before=message).flatten()
            found_message = be4[0] if be4 else None
        except (disnake.Forbidden, disnake.HTTPException):
            pass

        content_parts = [self._describe_message_content(message)]
        attachment_urls = [attachment.url for attachment in message.attachments]
        if attachment_urls:
            content_parts.extend(attachment_urls)
        content = "\n".join(content_parts)

        embed = make_embed(
            title="Tin nhắn đã bị xóa",
            color=Theme.ERROR,
            author=message.author,
            footer=f"Message ID: {message.id}",
        )
        embed.add_field(name="Nội dung", value=truncate(content, 1024), inline=False)
        embed.add_field(name="Người gửi", value=message.author.mention, inline=True)
        embed.add_field(name="Kênh", value=message.channel.mention, inline=True)
        if found_message:
            embed.add_field(name="Vị trí gần nhất", value=f"[Jump to message]({found_message.jump_url})", inline=True)

        await emit_log(
            self.bot,
            guild_id=message.guild.id,
            category="message",
            action="message_delete",
            level="info",
            actor=message.author,
            channel=message.channel,
            title="Tin nhắn bị xóa",
            summary=truncate(f"{message.author.display_name} xóa tin nhắn tại #{getattr(message.channel, 'name', message.channel.id)}: {content}", 1500),
            details={
                "message_id": str(message.id),
                "content": truncate(content, 1800),
                "attachments": attachment_urls,
                "jump_url": found_message.jump_url if found_message else None,
            },
            discord_embed=embed,
        )


def setup(bot: commands.Bot):
    bot.add_cog(DeleteChecker(bot))
