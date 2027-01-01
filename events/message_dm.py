"""Advanced Threaded Modmail Engine.

- Every user DM opens (or reuses) a dedicated Thread under DM_DUMP_CHANNEL_ID.
- Staff reply directly inside that Thread to message the user via DM.
- Prefixing a staff message with `!` or `//` records an internal staff note without DMing the user.
- Supports persistent control buttons (Close, Toggle Anonymous, Export Transcript) and full transcripts.
"""

from __future__ import annotations

import asyncio
import io
import re
from datetime import UTC, datetime

import disnake
from disnake.ext import commands

import config
from utils.modmail_db import get_modmail_db
from utils.ui import (
    Theme,
    error_embed,
    info_embed,
    make_embed,
    send_error,
    success_embed,
    truncate,
)


def is_modmail_staff(member: disnake.Member | disnake.User) -> bool:
    if member.id == config.OWNER_ID:
        return True
    perms = getattr(member, "guild_permissions", None)
    if perms is None:
        return False
    return bool(perms.administrator or perms.manage_messages or perms.manage_threads)


def build_ticket_controls(
    ticket_id: int,
    anonymous: bool = False,
    *,
    closed: bool = False,
) -> list[disnake.ui.ActionRow]:
    anon_label = "Chế độ ẩn danh: BẬT" if anonymous else "Chế độ ẩn danh: TẮT"
    anon_style = (
        disnake.ButtonStyle.primary if anonymous else disnake.ButtonStyle.secondary
    )
    return [
        disnake.ui.ActionRow(
            disnake.ui.Button(
                label="Đã đóng" if closed else "Đóng Ticket",
                style=disnake.ButtonStyle.danger,
                custom_id=f"modmail:close:{ticket_id}",
                disabled=closed,
            ),
            disnake.ui.Button(
                label=anon_label,
                style=anon_style,
                custom_id=f"modmail:anon:{ticket_id}",
                disabled=closed,
            ),
            disnake.ui.Button(
                label="Xuất Transcript",
                style=disnake.ButtonStyle.secondary,
                custom_id=f"modmail:transcript:{ticket_id}",
            ),
        )
    ]


class ModmailEngine(commands.Cog):
    """Two-way threaded Modmail engine replacing one-way DM forwarding."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.db = get_modmail_db()
        self._user_locks: dict[int, asyncio.Lock] = {}

    def _get_user_lock(self, user_id: int) -> asyncio.Lock:
        lock = self._user_locks.get(user_id)
        if lock is None:
            lock = asyncio.Lock()
            self._user_locks[user_id] = lock
        return lock

    async def _get_dump_channel(self) -> disnake.TextChannel | None:
        ch = self.bot.get_channel(config.DM_DUMP_CHANNEL_ID)
        if ch is None:
            try:
                ch = await self.bot.fetch_channel(config.DM_DUMP_CHANNEL_ID)
            except (disnake.NotFound, disnake.Forbidden, disnake.HTTPException):
                return None
        return ch if isinstance(ch, disnake.TextChannel) else None

    async def _resolve_thread(
        self, guild: disnake.Guild, thread_id: int
    ) -> disnake.Thread | None:
        thread = guild.get_thread(thread_id)
        if thread is not None:
            return thread
        try:
            fetched = await self.bot.fetch_channel(thread_id)
            return fetched if isinstance(fetched, disnake.Thread) else None
        except (disnake.NotFound, disnake.Forbidden, disnake.HTTPException):
            return None

    async def open_ticket_for_user(
        self,
        user: disnake.User | disnake.Member,
        *,
        opened_by_staff: disnake.Member | None = None,
        reason: str | None = None,
    ) -> tuple[dict, disnake.Thread, bool]:
        """Return (ticket_dict, thread, created_new) for the user."""
        async with self._get_user_lock(user.id):
            dump_channel = await self._get_dump_channel()
            if dump_channel is None:
                raise RuntimeError(
                    "Không tìm thấy kênh DM_DUMP_CHANNEL_ID. Hãy kiểm tra lại bằng `/config`."
                )

            guild = dump_channel.guild
            existing = await asyncio.to_thread(self.db.get_open_ticket_by_user, user.id)
            if existing is not None:
                thread = await self._resolve_thread(guild, int(existing["thread_id"]))
                if thread is not None:
                    if thread.archived or thread.locked:
                        try:
                            await thread.edit(archived=False, locked=False)
                        except disnake.HTTPException:
                            pass
                    return existing, thread, False
                # Thread was deleted manually; mark old ticket closed before creating new one.
                await asyncio.to_thread(
                    self.db.close_ticket,
                    int(existing["id"]),
                    "System",
                    "Thread đã bị xóa thủ công",
                )

            member = guild.get_member(user.id)
            now = datetime.now(UTC)
            acc_age = max(0, (now - user.created_at).days)

            starter_embed = make_embed(
                title=f"Modmail Ticket — {user.display_name}",
                description=(
                    f"Người dùng: {user.mention} (`{user}` • `{user.id}`)\n"
                    f"Trạng thái: **Đang mở**"
                    + (
                        f"\nMở bởi: {opened_by_staff.mention}"
                        if opened_by_staff
                        else ""
                    )
                    + (f"\nLý do: {truncate(reason, 300)}" if reason else "")
                ),
                color=Theme.PRIMARY,
                thumbnail=user.display_avatar.url,
            )
            starter_msg = await dump_channel.send(embed=starter_embed)

            safe_slug = re.sub(r"[^a-zA-Z0-9_-]", "", user.name)[:24] or "user"
            thread_name = f"modmail-{safe_slug}-{str(user.id)[-4:]}"
            thread = await starter_msg.create_thread(
                name=thread_name, auto_archive_duration=1440
            )

            ticket = await asyncio.to_thread(
                self.db.create_ticket, guild.id, user.id, thread.id, starter_msg.id
            )
            ticket_id = int(ticket["id"])

            # Update starter embed with exact ticket number
            starter_embed.title = f"Modmail Ticket #{ticket_id} — {user.display_name}"
            try:
                await starter_msg.edit(embed=starter_embed)
            except disnake.HTTPException:
                pass

            # Post detailed staff header + persistent control buttons inside the thread
            header_embed = make_embed(
                title=f"Hồ sơ Modmail #{ticket_id}",
                description=(
                    f"Phiên hỗ trợ 2 chiều với {user.mention} (`{user.id}`).\n\n"
                    "**Hướng dẫn cho Staff:**\n"
                    "- Nhắn trực tiếp trong thread này để **gửi phản hồi qua DM** cho người dùng.\n"
                    "- Bắt đầu tin nhắn bằng **`!`** hoặc **`//`** để viết **ghi chú nội bộ** (không gửi cho user).\n"
                    "- Dùng `/modmail close` hoặc bấm nút **Đóng Ticket** để kết thúc và lưu transcript."
                ),
                color=Theme.PRIMARY,
                thumbnail=user.display_avatar.url,
            )
            header_embed.add_field(
                name="Tuổi tài khoản", value=f"{acc_age:,} ngày", inline=True
            )
            if member and member.joined_at:
                days_in = max(0, (now - member.joined_at).days)
                roles = [
                    r.mention for r in reversed(member.roles) if not r.is_default()
                ][:5]
                header_embed.add_field(
                    name="Trong server", value=f"{days_in:,} ngày", inline=True
                )
                header_embed.add_field(
                    name="Vai trò",
                    value=" ".join(roles) if roles else "Không có",
                    inline=False,
                )
            else:
                header_embed.add_field(
                    name="Trong server", value="Ngoài server", inline=True
                )

            await thread.send(
                embed=header_embed,
                components=build_ticket_controls(ticket_id, anonymous=False),
            )
            return ticket, thread, True

    async def send_staff_reply(
        self,
        ticket: dict,
        thread: disnake.Thread,
        staff: disnake.Member | disnake.User,
        content: str,
        *,
        files: list[disnake.Attachment] | None = None,
        anonymous_override: bool | None = None,
    ) -> tuple[bool, str | None]:
        """Forward a staff reply from thread -> user DM and log it."""
        user_id = int(ticket["user_id"])
        try:
            target_user = self.bot.get_user(user_id) or await self.bot.fetch_user(
                user_id
            )
        except Exception as exc:
            return False, f"Không tìm thấy người dùng (`{exc}`)."

        use_anon = (
            bool(ticket.get("anonymous"))
            if anonymous_override is None
            else anonymous_override
        )
        guild_name = thread.guild.name if thread.guild else "Server"
        if use_anon:
            sender_label = f"Ban quản trị — {guild_name}"
            if thread.guild and thread.guild.icon:
                sender_icon = thread.guild.icon.url
            elif self.bot.user:
                sender_icon = self.bot.user.display_avatar.url
            else:
                sender_icon = None
        else:
            sender_label = f"{staff.display_name} (Ban quản trị)"
            sender_icon = staff.display_avatar.url

        dm_embed = make_embed(
            description=truncate(content, 4000) if content else "(Tệp đính kèm)",
            color=Theme.PRIMARY,
            author_name=sender_label,
            author_icon=sender_icon,
            footer=f"Modmail Ticket #{ticket['id']} • Trả lời trực tiếp tại đây",
        )

        send_files: list[disnake.File] = []
        attachment_urls: list[str] = []
        if files:
            for att in files:
                attachment_urls.append(att.url)
                try:
                    send_files.append(await att.to_file())
                except Exception:
                    pass

        try:
            if send_files:
                await target_user.send(embed=dm_embed, files=send_files)
            else:
                await target_user.send(embed=dm_embed)
        except (disnake.Forbidden, disnake.HTTPException) as exc:
            return (
                False,
                f"Không thể gửi DM cho người dùng (có thể đã chặn DM): `{exc}`",
            )

        await asyncio.to_thread(
            self.db.log_message,
            int(ticket["id"]),
            "staff_anon" if use_anon else "staff",
            staff.id,
            staff.display_name,
            content or "(Tệp đính kèm)",
            attachments=attachment_urls,
            is_note=False,
        )
        return True, None

    async def close_ticket_flow(
        self,
        ticket: dict,
        thread: disnake.Thread,
        closer: disnake.Member | disnake.User,
        reason: str = "Đã giải quyết xong",
        *,
        archive_after: bool = True,
        control_message: disnake.Message | None = None,
    ) -> None:
        ticket_id = int(ticket["id"])
        user_id = int(ticket["user_id"])

        await asyncio.to_thread(
            self.db.close_ticket,
            ticket_id,
            f"{closer.display_name} ({closer.id})",
            reason,
        )
        transcript_text = await asyncio.to_thread(self.db.build_transcript, ticket_id)

        # Disable close/anon buttons on the control header if provided (keep Transcript enabled)
        if control_message is not None:
            try:
                await control_message.edit(
                    components=build_ticket_controls(
                        ticket_id,
                        anonymous=bool(ticket.get("anonymous")),
                        closed=True,
                    )
                )
            except disnake.HTTPException:
                pass

        # Notify user via DM
        try:
            target_user = self.bot.get_user(user_id) or await self.bot.fetch_user(
                user_id
            )
            if target_user:
                close_dm = info_embed(
                    f"Modmail Ticket #{ticket_id} đã đóng",
                    f"Phiên hỗ trợ của bạn với **{thread.guild.name}** đã được đóng.\n"
                    f"**Lý do:** {truncate(reason, 500)}\n\n"
                    "Nếu cần hỗ trợ thêm, bạn có thể nhắn tin lại tại đây bất cứ lúc nào để mở ticket mới.",
                )
                await target_user.send(embed=close_dm)
        except (disnake.Forbidden, disnake.HTTPException):
            pass

        # Update starter message in DM_DUMP_CHANNEL_ID
        dump_channel = await self._get_dump_channel()
        if dump_channel and ticket.get("starter_message_id"):
            try:
                starter_msg = await dump_channel.fetch_message(
                    int(ticket["starter_message_id"])
                )
                closed_starter = make_embed(
                    title=f"Modmail Ticket #{ticket_id} — Đã đóng",
                    description=(
                        f"User ID: `{user_id}`\n"
                        f"Đóng bởi: {closer.mention}\n"
                        f"Lý do: {truncate(reason, 400)}"
                    ),
                    color=Theme.NEUTRAL,
                )
                await starter_msg.edit(embed=closed_starter)
            except (disnake.NotFound, disnake.Forbidden, disnake.HTTPException):
                pass

        # Post transcript archive to LOG_CHANNEL_ID (or fallback to DM_DUMP_CHANNEL_ID)
        archive_channel = (
            thread.guild.get_channel(config.LOG_CHANNEL_ID) or dump_channel
        )
        if isinstance(archive_channel, disnake.abc.Messageable):
            transcript_file = disnake.File(
                io.BytesIO(transcript_text.encode("utf-8")),
                filename=f"modmail_ticket_{ticket_id}.txt",
            )
            log_embed = make_embed(
                title=f"Lưu trữ Modmail Transcript #{ticket_id}",
                description=f"Người dùng: <@{user_id}> (`{user_id}`)\nĐóng bởi: {closer.mention}\nLý do: {truncate(reason, 400)}",
                color=Theme.INFO,
            )
            try:
                await archive_channel.send(embed=log_embed, file=transcript_file)
            except (disnake.Forbidden, disnake.HTTPException):
                pass

        # Send closing notice in thread and optionally archive + lock it
        try:
            await thread.send(
                embed=success_embed(
                    f"Đã đóng Ticket #{ticket_id}",
                    f"Đóng bởi {closer.mention} • Lý do: {truncate(reason, 400)}\nTranscript đã được lưu trữ.",
                )
            )
            if archive_after:
                await thread.edit(archived=True, locked=True)
        except (disnake.Forbidden, disnake.HTTPException):
            pass

    @commands.Cog.listener()
    async def on_message(self, message: disnake.Message):
        if message.author.bot:
            return

        # 1) Incoming User DM -> Modmail Thread
        if message.guild is None:
            # Do not intercept Tower of Karma DM bean selection!
            tok_dm_users = getattr(self.bot, "tok_dm_users", set())
            if message.author.id in tok_dm_users and message.content.strip().isdigit():
                return

            blocked = await asyncio.to_thread(self.db.is_blocked, message.author.id)
            if blocked:
                try:
                    await message.author.send(
                        embed=error_embed(
                            "Không thể gửi Modmail",
                            f"Bạn hiện đang bị chặn gửi tin nhắn tới hệ thống Modmail.\n**Lý do:** {blocked['reason']}",
                        )
                    )
                except disnake.HTTPException:
                    pass
                return

            try:
                ticket, thread, created_new = await self.open_ticket_for_user(
                    message.author
                )
            except Exception as exc:
                print(f"[Modmail] Không thể mở ticket cho {message.author.id}: {exc}")
                try:
                    await message.author.send(
                        embed=error_embed(
                            "Không thể mở Modmail",
                            "Hệ thống Modmail đang gặp sự cố cấu hình hoặc thiếu quyền tạo Thread. Vui lòng thử lại sau.",
                        )
                    )
                except disnake.HTTPException:
                    pass
                return

            parts: list[str] = []
            if message.content:
                parts.append(message.content)
            if message.stickers:
                parts.append(
                    "[Stickers: " + ", ".join(s.name for s in message.stickers) + "]"
                )
            if getattr(message.flags, "is_voice_message", False):
                parts.append("[Tin nhắn thoại / Voice message]")
            body = "\n".join(parts) or "(Tệp đính kèm)"

            att_urls = [a.url for a in message.attachments]
            embed = make_embed(
                description=truncate(body, 4000),
                color=Theme.SUCCESS,
                author=message.author,
                footer=f"Tin nhắn từ User • Ticket #{ticket['id']}",
            )
            if message.attachments:
                first_img = next(
                    (
                        a.url
                        for a in message.attachments
                        if (a.content_type or "").startswith("image/")
                    ),
                    None,
                )
                if first_img:
                    embed.set_image(url=first_img)
                embed.add_field(
                    name=f"Tệp đính kèm ({len(message.attachments)})",
                    value=truncate(
                        "\n".join(
                            f"[{a.filename}]({a.url})" for a in message.attachments
                        ),
                        1000,
                    ),
                    inline=False,
                )

            await thread.send(embed=embed)
            await asyncio.to_thread(
                self.db.log_message,
                int(ticket["id"]),
                "user",
                message.author.id,
                message.author.display_name,
                body,
                attachments=att_urls,
                is_note=False,
            )

            if created_new:
                try:
                    await message.author.send(
                        embed=success_embed(
                            f"Đã mở Modmail Ticket #{ticket['id']}",
                            "Tin nhắn của bạn đã được chuyển tới Ban quản trị. "
                            "Bạn có thể tiếp tục nhắn tin hoặc gửi ảnh tại đây cho tới khi ticket được đóng.",
                        )
                    )
                except disnake.HTTPException:
                    pass
            return

        # 2) Staff reply inside an active Modmail Thread -> User DM
        if (
            isinstance(message.channel, disnake.Thread)
            and message.channel.parent_id == config.DM_DUMP_CHANNEL_ID
        ):
            # Ignore Discord system messages (e.g. pin notice, thread rename, member added)
            if message.type not in (
                disnake.MessageType.default,
                disnake.MessageType.reply,
            ):
                return

            content = message.content.strip()
            if not content and not message.attachments and not message.stickers:
                return

            ticket = await asyncio.to_thread(
                self.db.get_ticket_by_thread, message.channel.id, open_only=True
            )
            if ticket is None:
                return

            # Internal Staff Note (prefix `!` or `//`)
            if content.startswith(("!", "//")):
                note_body = (
                    content[2:].strip()
                    if content.startswith("//")
                    else content[1:].strip()
                )
                await asyncio.to_thread(
                    self.db.log_message,
                    int(ticket["id"]),
                    "staff",
                    message.author.id,
                    message.author.display_name,
                    note_body or "(Ghi chú)",
                    attachments=[a.url for a in message.attachments],
                    is_note=True,
                )
                return

            if not is_modmail_staff(message.author):
                return

            reply_text = content
            if not reply_text and message.stickers:
                reply_text = (
                    "[Stickers: " + ", ".join(s.name for s in message.stickers) + "]"
                )

            ok, err = await self.send_staff_reply(
                ticket,
                message.channel,
                message.author,
                reply_text,
                files=list(message.attachments),
            )
            if not ok:
                await message.channel.send(
                    embed=error_embed(
                        "Gửi phản hồi thất bại", err or "Lỗi không xác định."
                    )
                )
            else:
                mode_tag = (
                    "ẩn danh"
                    if ticket.get("anonymous")
                    else message.author.display_name
                )
                await message.channel.send(
                    embed=make_embed(
                        description=f"Đã chuyển phản hồi tới <@{ticket['user_id']}> *({mode_tag})*.",
                        color=Theme.INFO,
                        use_now=False,
                    ),
                    delete_after=8,
                )

    @commands.Cog.listener()
    async def on_button_click(self, inter: disnake.MessageInteraction):
        cid = inter.component.custom_id or ""
        if not cid.startswith("modmail:"):
            return

        if not is_modmail_staff(inter.author):
            await send_error(
                inter,
                "Chỉ Staff có quyền mới thao tác được trên Modmail.",
                title="Thiếu quyền hạn",
            )
            return

        parts = cid.split(":")
        if len(parts) != 3:
            return
        action, ticket_id_raw = parts[1], parts[2]
        try:
            ticket_id = int(ticket_id_raw)
        except ValueError:
            return

        ticket = await asyncio.to_thread(self.db.get_ticket_by_id, ticket_id)
        if not ticket:
            await send_error(
                inter,
                "Không tìm thấy ticket này trong cơ sở dữ liệu.",
                title="Không tìm thấy",
            )
            return

        if action == "transcript":
            transcript = await asyncio.to_thread(self.db.build_transcript, ticket_id)
            file = disnake.File(
                io.BytesIO(transcript.encode("utf-8")),
                filename=f"modmail_ticket_{ticket_id}.txt",
            )
            await inter.response.send_message(
                embed=info_embed(
                    f"Transcript Ticket #{ticket_id}",
                    "Tệp lịch sử hội thoại đính kèm bên dưới.",
                ),
                file=file,
                ephemeral=True,
            )
            return

        if ticket["status"] != "open":
            await send_error(
                inter,
                f"Ticket #{ticket_id} đã được đóng trước đó.",
                title="Ticket đã đóng",
            )
            return

        if action == "anon":
            new_state = await asyncio.to_thread(self.db.toggle_anonymous, ticket_id)
            await inter.response.edit_message(
                components=build_ticket_controls(ticket_id, anonymous=new_state)
            )
            await inter.followup.send(
                embed=info_embed(
                    "Đã đổi chế độ phản hồi",
                    f"Chế độ trả lời ẩn danh cho Ticket #{ticket_id}: **{'BẬT' if new_state else 'TẮT'}**.",
                ),
                ephemeral=True,
            )
            return

        if action == "close":
            if not isinstance(inter.channel, disnake.Thread):
                await send_error(inter, "Nút này chỉ dùng trong thread của ticket.")
                return
            await inter.response.defer(with_message=True, ephemeral=True)
            await self.close_ticket_flow(
                ticket,
                inter.channel,
                inter.author,
                reason="Đóng từ nút điều khiển",
                archive_after=False,
                control_message=inter.message,
            )
            try:
                await inter.edit_original_message(
                    embed=success_embed(
                        f"Đã đóng Ticket #{ticket_id}",
                        "Thread đã được khóa và lưu trữ.",
                    )
                )
            except disnake.HTTPException:
                pass
            try:
                await inter.channel.edit(archived=True, locked=True)
            except disnake.HTTPException:
                pass


def setup(bot: commands.Bot):
    bot.add_cog(ModmailEngine(bot))
