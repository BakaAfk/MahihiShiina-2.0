import disnake
from disnake.ext import commands

import config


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

        # STRICT RULE: Vent channel logs ONLY go to OWNER_ID via DM; never output to vent or any public channel.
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

        if before.author.id == config.IGNORE_LOG_USER_ID:
            return

        channel = self.bot.get_channel(config.LOG_CHANNEL_ID)
        if not channel:
            return

        before_text = self._describe_message(before)
        after_text = self._describe_message(after)
        if len(before_text) > 1024:
            before_text = before_text[:1020] + "..."
        if len(after_text) > 1024:
            after_text = after_text[:1020] + "..."

        embed = disnake.Embed(
            title="Edit ehe",
            color=disnake.Color.orange(),
        )
        embed.add_field(name="Tin nhắn trước", value=before_text, inline=False)
        embed.add_field(name="Tin nhắn sau", value=after_text, inline=False)
        embed.add_field(name="Người gửi", value=before.author.mention, inline=False)
        embed.add_field(name="Channel", value=before.channel.mention, inline=False)
        embed.add_field(name="Link dị điểm", value=f"[Jump to message]({after.jump_url})")
        embed.set_footer(text=f"ID tin nhắn: {before.id}")
        await channel.send(embed=embed)


def setup(bot: commands.Bot):
    bot.add_cog(MessageEdit(bot))