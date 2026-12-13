import disnake
from disnake.ext import commands

import config
from utils.audit_logger import emit_log
from utils.ui import Theme, make_embed, truncate


class MessageEdit(commands.Cog):
    """Logging edited messages"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    def _describe_message(self, message: disnake.Message) -> str:
        parts: list[str] = []
        if message.content:
            parts.append(message.content)
        if message.attachments:
            parts.append(
                "(Attachments: " + ", ".join(a.filename for a in message.attachments) + ")"
            )
        if message.stickers:
            parts.append("(Stickers: " + ", ".join(s.name for s in message.stickers) + ")")
        return "\n".join(parts) or "(Không có nội dung)"

    @commands.Cog.listener()
    async def on_message_edit(self, before: disnake.Message, after: disnake.Message):
        if before.author.bot:
            return

        before_attachments = [a.id for a in before.attachments]
        after_attachments = [a.id for a in after.attachments]
        if before.content == after.content and before_attachments == after_attachments:
            return

        # STRICT RULE: Vent channel logs ONLY go to OWNER_ID via DM; never output to vent, logs.db, or any public channel.
        if before.channel.id == config.VENT_CHANNEL_ID:
            try:
                user = self.bot.get_user(config.OWNER_ID) or await self.bot.fetch_user(config.OWNER_ID)
                if not user:
                    return
                before_text = self._describe_message(before)
                after_text = self._describe_message(after)
                await user.send(
                    f"[VENT EDIT] {before.author.mention} trong {after.channel.mention}:\n"
                    f"Trước: {before_text}\nSau: {after_text}"
                )
            except Exception as exc:
                print(f"[VENT EDIT] Lỗi gửi DM cho owner: {exc}")
            return

        if before.guild is None:
            return

        if before.author.id == config.IGNORE_LOG_USER_ID:
            return

        before_text = self._describe_message(before)
        after_text = self._describe_message(after)

        embed = make_embed(
            title="Tin nhắn đã chỉnh sửa",
            color=Theme.WARNING,
            author=before.author,
            footer=f"Message ID: {before.id}",
        )
        embed.add_field(name="Trước khi sửa", value=truncate(before_text, 1024), inline=False)
        embed.add_field(name="Sau khi sửa", value=truncate(after_text, 1024), inline=False)
        embed.add_field(name="Người gửi", value=before.author.mention, inline=True)
        embed.add_field(name="Kênh", value=before.channel.mention, inline=True)
        embed.add_field(name="Liên kết", value=f"[Jump to message]({after.jump_url})", inline=True)

        await emit_log(
            self.bot,
            guild_id=before.guild.id,
            category="message",
            action="message_edit",
            level="info",
            actor=before.author,
            channel=before.channel,
            title="Tin nhắn bị chỉnh sửa",
            summary=truncate(f"{before.author.display_name} sửa tin nhắn tại #{getattr(before.channel, 'name', before.channel.id)}", 500),
            details={
                "message_id": str(before.id),
                "before": truncate(before_text, 1500),
                "after": truncate(after_text, 1500),
                "jump_url": after.jump_url,
            },
            discord_embed=embed,
        )


def setup(bot: commands.Bot):
    bot.add_cog(MessageEdit(bot))
