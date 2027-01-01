"""Admin `/say` command: let the bot speak cleanly on behalf of an administrator."""

from __future__ import annotations

import re

import disnake
from disnake.ext import commands

import config
from utils.audit_logger import emit_log
from utils.ui import send_error, success_embed, truncate

_MSG_LINK_RE = re.compile(
    r"^https?://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/channels/(?P<guild_id>\d+)/(?P<channel_id>\d+)/(?P<message_id>\d+)/?$"
)


def parse_reply_target(raw: str | None) -> tuple[int | None, int | None]:
    """Parse a raw message ID or Discord jump link into `(channel_id_or_None, message_id_or_None)`."""
    text = (raw or "").strip()
    if not text:
        return None, None
    if text.isdigit():
        return None, int(text)
    m = _MSG_LINK_RE.match(text)
    if m:
        return int(m.group("channel_id")), int(m.group("message_id"))
    raise ValueError(
        "`reply_to` phải là ID tin nhắn (chỉ gồm số) hoặc link tin nhắn Discord hợp lệ."
    )


def is_say_admin(author: disnake.abc.User | disnake.Member) -> bool:
    """Allow Bot Owner, guild Administrator, or members holding a role in ADMIN_ROLE_IDS."""
    if int(author.id) == int(config.OWNER_ID):
        return True
    perms = getattr(author, "guild_permissions", None)
    if perms is not None and bool(getattr(perms, "administrator", False)):
        return True
    admin_roles = {
        int(x) for x in (config.get_setting("ADMIN_ROLE_IDS", []) or []) if x
    }
    if admin_roles:
        member_roles = {int(r.id) for r in getattr(author, "roles", [])}
        if member_roles.intersection(admin_roles):
            return True
    return False


class SayCommands(commands.Cog):
    """Send channel messages through the bot on behalf of administrators."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def _run_say(
        self,
        inter: disnake.ApplicationCommandInteraction,
        message: str,
        channel: disnake.TextChannel | disnake.Thread | None,
        reply_to: str | None,
        attachment: disnake.Attachment | None,
        allow_mentions: bool,
    ) -> None:
        if not is_say_admin(inter.author):
            await send_error(
                inter,
                "Bạn cần quyền `Administrator`, vai trò trong `ADMIN_ROLE_IDS`, hoặc là Owner bot để dùng `/say`.",
                title="Thiếu quyền hạn",
            )
            return

        content = (message or "").strip()
        if not content and attachment is None:
            await send_error(inter, "Nội dung tin nhắn không được để trống.")
            return
        if len(content) > 2000:
            await send_error(
                inter, "Nội dung tin nhắn vượt quá giới hạn **2000 ký tự** của Discord."
            )
            return

        try:
            link_ch_id, reply_msg_id = parse_reply_target(reply_to)
        except ValueError as exc:
            await send_error(inter, str(exc))
            return

        target_channel = channel
        if (
            target_channel is None
            and link_ch_id is not None
            and inter.guild is not None
        ):
            resolved = inter.guild.get_channel_or_thread(link_ch_id)
            if isinstance(resolved, (disnake.TextChannel, disnake.Thread)):
                target_channel = resolved
        if target_channel is None:
            target_channel = inter.channel

        if target_channel is None or not hasattr(target_channel, "send"):
            await send_error(
                inter, "Không xác định được kênh văn bản hợp lệ để gửi tin nhắn."
            )
            return

        if (
            link_ch_id is not None
            and int(getattr(target_channel, "id", 0)) != link_ch_id
        ):
            await send_error(
                inter,
                f"Link tin nhắn `reply_to` thuộc kênh <#{link_ch_id}>, không khớp với kênh đích <#{target_channel.id}>.",
            )
            return

        target_guild = getattr(target_channel, "guild", None)
        if (
            inter.guild is not None
            and target_guild is not None
            and target_guild.id != inter.guild.id
        ):
            await send_error(inter, "Kênh đích không thuộc server hiện tại.")
            return

        await inter.response.defer(ephemeral=True)

        reference = None
        if reply_msg_id is not None:
            reference = disnake.MessageReference(
                message_id=reply_msg_id,
                channel_id=target_channel.id,
                guild_id=inter.guild.id if inter.guild else None,
                fail_if_not_exists=False,
            )

        allowed_mentions = (
            disnake.AllowedMentions.all()
            if allow_mentions
            else disnake.AllowedMentions(
                everyone=False, roles=False, users=True, replied_user=True
            )
        )

        send_kwargs: dict = {
            "content": content or None,
            "allowed_mentions": allowed_mentions,
        }
        if reference is not None:
            send_kwargs["reference"] = reference
        if attachment is not None:
            send_kwargs["file"] = await attachment.to_file()

        try:
            sent = await target_channel.send(**send_kwargs)
        except disnake.Forbidden:
            await send_error(
                inter, f"Bot không có quyền gửi tin nhắn tại <#{target_channel.id}>."
            )
            return
        except disnake.HTTPException as exc:
            await send_error(inter, f"Không thể gửi tin nhắn: `{exc}`")
            return

        jump_note = (
            f"\n[Mở tin nhắn vừa gửi]({sent.jump_url})"
            if getattr(sent, "jump_url", None)
            else ""
        )
        embed = success_embed(
            "Bot đã gửi tin nhắn",
            f"Đã phát ngôn tại <#{target_channel.id}>.{jump_note}",
            requester=inter.author,
        )
        if content:
            embed.add_field(name="Nội dung", value=truncate(content, 900), inline=False)
        if reply_msg_id is not None:
            embed.add_field(
                name="Trả lời tin nhắn ID", value=f"`{reply_msg_id}`", inline=True
            )
        if attachment is not None:
            embed.add_field(name="Tệp đính kèm", value=attachment.filename, inline=True)

        await inter.edit_original_message(embed=embed)

        if inter.guild is not None:
            await emit_log(
                self.bot,
                guild_id=inter.guild.id,
                category="moderation",
                action="admin_say",
                level="info",
                source="discord",
                actor=inter.author,
                channel=target_channel,
                title="Bot nói thay Admin (/say)",
                summary=f"{inter.author.display_name} cho bot gửi tin tại #{getattr(target_channel, 'name', target_channel.id)}.",
                details={
                    "content": truncate(content, 500),
                    "reply_to_message_id": str(reply_msg_id) if reply_msg_id else None,
                    "allow_mentions": bool(allow_mentions),
                    "has_attachment": bool(attachment),
                    "sent_message_id": str(getattr(sent, "id", "")),
                    "jump_url": getattr(sent, "jump_url", None),
                },
                send_to_discord=False,
                respect_ignore_user=False,
            )

    @commands.slash_command(
        name="say",
        description="Cho bot gửi tin nhắn thay cho Admin trong kênh chỉ định",
    )
    async def say(
        self,
        inter: disnake.ApplicationCommandInteraction,
        message: str = commands.Param(
            description="Nội dung bot sẽ nói (tối đa 2000 ký tự)"
        ),
        channel: disnake.TextChannel | disnake.Thread | None = commands.Param(
            default=None,
            description="Kênh hoặc Thread muốn gửi (mặc định: kênh hiện tại)",
        ),
        reply_to: str | None = commands.Param(
            default=None,
            description="ID hoặc link tin nhắn muốn bot Reply (tùy chọn)",
        ),
        attachment: disnake.Attachment | None = commands.Param(
            default=None,
            description="Ảnh hoặc tệp đính kèm (tùy chọn)",
        ),
        allow_mentions: bool = commands.Param(
            default=False,
            description="Cho phép ping @everyone / @here / Role (mặc định: Tắt để an toàn)",
        ),
    ):
        await self._run_say(
            inter, message, channel, reply_to, attachment, allow_mentions
        )


def setup(bot: commands.Bot):
    bot.add_cog(SayCommands(bot))
