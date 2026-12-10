"""Staff slash commands for the Advanced Threaded Modmail system (/modmail & alias /mm)."""

from __future__ import annotations

import asyncio

import disnake
from disnake.ext import commands

import config
from events.message_dm import build_ticket_controls, is_modmail_staff
from utils.modmail_db import get_modmail_db
from utils.ui import (
    Theme,
    info_embed,
    make_embed,
    send_error,
    success_embed,
    truncate,
)


class ModmailCommands(commands.Cog):
    """Manage threaded Modmail tickets, blocks, and quick reply snippets."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.db = get_modmail_db()

    def _get_engine(self):
        return self.bot.get_cog("ModmailEngine")

    def _check_staff(self, inter: disnake.ApplicationCommandInteraction) -> bool:
        return is_modmail_staff(inter.author)

    async def _run_open(
        self,
        inter: disnake.ApplicationCommandInteraction,
        user: disnake.User,
        reason: str | None,
    ):
        if not self._check_staff(inter):
            await send_error(inter, "Bạn cần quyền Moderator/Admin để mở Modmail.", title="Thiếu quyền hạn")
            return
        if user.bot:
            await send_error(inter, "Không thể mở Modmail với tài khoản bot.")
            return

        engine = self._get_engine()
        if engine is None:
            await send_error(inter, "Hệ thống ModmailEngine chưa được tải.")
            return

        await inter.response.defer(ephemeral=True)
        try:
            ticket, thread, created = await engine.open_ticket_for_user(
                user,
                opened_by_staff=inter.author,
                reason=reason,
            )
        except Exception as exc:
            await send_error(inter, f"Không thể mở Modmail: `{exc}`")
            return

        title = f"Đã mở Modmail Ticket #{ticket['id']}" if created else f"Ticket #{ticket['id']} đã tồn tại"
        embed = success_embed(
            title,
            f"Thread hỗ trợ cho {user.mention}: {thread.mention}",
            requester=inter.author,
        )
        await inter.edit_original_message(embed=embed)

    async def _run_close(self, inter: disnake.ApplicationCommandInteraction, reason: str):
        if not self._check_staff(inter):
            await send_error(inter, "Bạn cần quyền Moderator/Admin để đóng Modmail.", title="Thiếu quyền hạn")
            return
        if not isinstance(inter.channel, disnake.Thread):
            await send_error(inter, "Hãy chạy lệnh này ngay bên trong một thread Modmail đang mở.")
            return

        ticket = await asyncio.to_thread(self.db.get_ticket_by_thread, inter.channel.id, open_only=True)
        if not ticket:
            await send_error(inter, "Thread này không phải một Modmail ticket đang mở.")
            return

        engine = self._get_engine()
        if engine is None:
            await send_error(inter, "Hệ thống ModmailEngine chưa được tải.")
            return

        await inter.response.defer(ephemeral=True)
        await engine.close_ticket_flow(
            ticket,
            inter.channel,
            inter.author,
            reason=reason,
            archive_after=False,
        )
        try:
            await inter.edit_original_message(
                embed=success_embed(f"Đã đóng Ticket #{ticket['id']}", "Đã gửi thông báo cho user và lưu transcript.")
            )
        except disnake.HTTPException:
            pass
        try:
            await inter.channel.edit(archived=True, locked=True)
        except disnake.HTTPException:
            pass

    async def _run_reply(
        self,
        inter: disnake.ApplicationCommandInteraction,
        message: str,
        anonymous: bool | None,
        attachment: disnake.Attachment | None,
    ):
        if not self._check_staff(inter):
            await send_error(inter, "Bạn cần quyền Moderator/Admin để trả lời Modmail.", title="Thiếu quyền hạn")
            return
        if not isinstance(inter.channel, disnake.Thread):
            await send_error(inter, "Hãy chạy lệnh này bên trong một thread Modmail đang mở.")
            return

        ticket = await asyncio.to_thread(self.db.get_ticket_by_thread, inter.channel.id, open_only=True)
        if not ticket:
            await send_error(inter, "Thread này không phải một Modmail ticket đang mở.")
            return

        engine = self._get_engine()
        if engine is None:
            await send_error(inter, "Hệ thống ModmailEngine chưa được tải.")
            return

        await inter.response.defer(ephemeral=True)
        files = [attachment] if attachment else []
        ok, err = await engine.send_staff_reply(
            ticket,
            inter.channel,
            inter.author,
            message,
            files=files,
            anonymous_override=anonymous,
        )
        if not ok:
            await send_error(inter, err or "Không thể gửi phản hồi.")
            return

        use_anon = bool(ticket.get("anonymous")) if anonymous is None else anonymous
        log_in_thread = make_embed(
            description=truncate(message, 4000),
            color=Theme.PRIMARY,
            author=inter.author,
            footer=f"Phản hồi qua lệnh ({'Ẩn danh' if use_anon else 'Công khai'}) • Ticket #{ticket['id']}",
        )
        await inter.channel.send(embed=log_in_thread)
        await inter.edit_original_message(
            embed=success_embed("Đã gửi phản hồi", f"Tin nhắn đã được gửi qua DM tới <@{ticket['user_id']}>.")
        )

    async def _run_list(self, inter: disnake.ApplicationCommandInteraction):
        if not self._check_staff(inter):
            await send_error(inter, "Bạn cần quyền Moderator/Admin để xem danh sách Modmail.", title="Thiếu quyền hạn")
            return

        tickets = await asyncio.to_thread(self.db.list_open_tickets, inter.guild.id if inter.guild else None)
        if not tickets:
            await inter.response.send_message(
                embed=info_embed("Không có Modmail đang mở", "Tất cả các ticket Modmail hiện đã được xử lý."),
                ephemeral=True,
            )
            return

        lines = []
        for t in tickets[:20]:
            anon_str = " [Ẩn danh]" if t.get("anonymous") else ""
            lines.append(
                f"- **Ticket #{t['id']}**{anon_str} — <@{t['user_id']}> | <#{t['thread_id']}> *(Mở: {t['opened_at']})*"
            )

        embed = make_embed(
            title=f"Danh sách Modmail đang mở ({len(tickets)})",
            description="\n".join(lines),
            color=Theme.PRIMARY,
            requester=inter.author,
        )
        await inter.response.send_message(embed=embed, ephemeral=True)

    async def _run_block(self, inter: disnake.ApplicationCommandInteraction, user: disnake.User, reason: str):
        if not self._check_staff(inter):
            await send_error(inter, "Bạn cần quyền Moderator/Admin để chặn Modmail.", title="Thiếu quyền hạn")
            return
        await asyncio.to_thread(self.db.block_user, user.id, reason, f"{inter.author.display_name} ({inter.author.id})")
        await inter.response.send_message(
            embed=success_embed(
                "Đã chặn Modmail",
                f"{user.mention} (`{user.id}`) sẽ không thể mở hoặc gửi tin nhắn Modmail.\n**Lý do:** {reason}",
                requester=inter.author,
            ),
            ephemeral=True,
        )

    async def _run_unblock(self, inter: disnake.ApplicationCommandInteraction, user: disnake.User):
        if not self._check_staff(inter):
            await send_error(inter, "Bạn cần quyền Moderator/Admin để gỡ chặn Modmail.", title="Thiếu quyền hạn")
            return
        removed = await asyncio.to_thread(self.db.unblock_user, user.id)
        if not removed:
            await inter.response.send_message(
                embed=info_embed("Không nằm trong danh sách chặn", f"{user.mention} hiện không bị chặn Modmail."),
                ephemeral=True,
            )
            return
        await inter.response.send_message(
            embed=success_embed("Đã gỡ chặn Modmail", f"{user.mention} đã có thể sử dụng Modmail trở lại.", requester=inter.author),
            ephemeral=True,
        )

    async def _run_snippet(
        self,
        inter: disnake.ApplicationCommandInteraction,
        action: str,
        name: str | None,
        content: str | None,
    ):
        if not self._check_staff(inter):
            await send_error(inter, "Bạn cần quyền Moderator/Admin để quản lý snippet Modmail.", title="Thiếu quyền hạn")
            return

        if action == "list":
            snippets = await asyncio.to_thread(self.db.list_snippets)
            if not snippets:
                await inter.response.send_message(
                    embed=info_embed("Chưa có mẫu trả lời (Snippet)", "Dùng `/modmail snippet save` để tạo mẫu mới."),
                    ephemeral=True,
                )
                return
            lines = [f"- **`{s['name']}`**: {truncate(s['content'], 120)}" for s in snippets[:20]]
            await inter.response.send_message(
                embed=make_embed(title=f"Danh sách Snippet Modmail ({len(snippets)})", description="\n".join(lines), color=Theme.INFO),
                ephemeral=True,
            )
            return

        if not name:
            await send_error(inter, "Vui lòng nhập tên `name` cho snippet.")
            return

        if action == "save":
            if not content:
                await send_error(inter, "Vui lòng nhập nội dung `content` cần lưu cho snippet.")
                return
            await asyncio.to_thread(self.db.save_snippet, name, content, inter.author.display_name)
            await inter.response.send_message(
                embed=success_embed("Đã lưu Snippet", f"Đã lưu mẫu **`{name.lower()}`**."),
                ephemeral=True,
            )
            return

        if action == "delete":
            ok = await asyncio.to_thread(self.db.delete_snippet, name)
            if not ok:
                await send_error(inter, f"Không tìm thấy snippet `{name}`.")
                return
            await inter.response.send_message(
                embed=success_embed("Đã xóa Snippet", f"Đã xóa mẫu **`{name.lower()}`**."),
                ephemeral=True,
            )
            return

        if action == "send":
            snippet = await asyncio.to_thread(self.db.get_snippet, name)
            if not snippet:
                await send_error(inter, f"Không tìm thấy snippet `{name}`.")
                return
            await self._run_reply(inter, snippet["content"], None, None)

    # Primary command group: /modmail
    @commands.slash_command(name="modmail", description="Quản lý hệ thống Modmail dạng Thread")
    async def modmail(self, inter: disnake.ApplicationCommandInteraction):
        pass

    @modmail.sub_command(name="open", description="Mở một thread Modmail mới với người dùng")
    async def modmail_open(
        self,
        inter: disnake.ApplicationCommandInteraction,
        user: disnake.User = commands.Param(description="Người dùng cần liên hệ"),
        reason: str = commands.Param(default=None, description="Chủ đề / lý do mở ticket"),
    ):
        await self._run_open(inter, user, reason)

    @modmail.sub_command(name="close", description="Đóng thread Modmail hiện tại và lưu transcript")
    async def modmail_close(
        self,
        inter: disnake.ApplicationCommandInteraction,
        reason: str = commands.Param(default="Đã giải quyết xong", description="Lý do đóng ticket"),
    ):
        await self._run_close(inter, reason)

    @modmail.sub_command(name="reply", description="Trả lời người dùng trong thread Modmail (hỗ trợ ẩn danh)")
    async def modmail_reply(
        self,
        inter: disnake.ApplicationCommandInteraction,
        message: str = commands.Param(description="Nội dung phản hồi"),
        anonymous: bool = commands.Param(default=None, description="Gửi ẩn danh dưới tên Ban quản trị"),
        attachment: disnake.Attachment = commands.Param(default=None, description="Tệp đính kèm (tùy chọn)"),
    ):
        await self._run_reply(inter, message, anonymous, attachment)

    @modmail.sub_command(name="list", description="Xem danh sách các Modmail ticket đang mở")
    async def modmail_list(self, inter: disnake.ApplicationCommandInteraction):
        await self._run_list(inter)

    @modmail.sub_command(name="block", description="Chặn một người dùng gửi tin nhắn Modmail")
    async def modmail_block(
        self,
        inter: disnake.ApplicationCommandInteraction,
        user: disnake.User = commands.Param(description="Người dùng cần chặn"),
        reason: str = commands.Param(default="Spam / lạm dụng Modmail", description="Lý do chặn"),
    ):
        await self._run_block(inter, user, reason)

    @modmail.sub_command(name="unblock", description="Gỡ chặn Modmail cho người dùng")
    async def modmail_unblock(
        self,
        inter: disnake.ApplicationCommandInteraction,
        user: disnake.User = commands.Param(description="Người dùng cần gỡ chặn"),
    ):
        await self._run_unblock(inter, user)

    @modmail.sub_command(name="snippet", description="Quản lý hoặc gửi mẫu trả lời nhanh (Snippet)")
    async def modmail_snippet(
        self,
        inter: disnake.ApplicationCommandInteraction,
        action: str = commands.Param(choices=["list", "save", "send", "delete"], description="Thao tác với snippet"),
        name: str = commands.Param(default=None, description="Tên snippet"),
        content: str = commands.Param(default=None, description="Nội dung snippet (khi chọn save)"),
    ):
        await self._run_snippet(inter, action, name, content)

    # Alias command group: /mm
    @commands.slash_command(name="mm", description="Alias của /modmail — Quản lý hệ thống Modmail")
    async def mm(self, inter: disnake.ApplicationCommandInteraction):
        pass

    @mm.sub_command(name="open", description="Mở một thread Modmail mới với người dùng")
    async def mm_open(
        self,
        inter: disnake.ApplicationCommandInteraction,
        user: disnake.User = commands.Param(description="Người dùng cần liên hệ"),
        reason: str = commands.Param(default=None, description="Chủ đề / lý do mở ticket"),
    ):
        await self._run_open(inter, user, reason)

    @mm.sub_command(name="close", description="Đóng thread Modmail hiện tại và lưu transcript")
    async def mm_close(
        self,
        inter: disnake.ApplicationCommandInteraction,
        reason: str = commands.Param(default="Đã giải quyết xong", description="Lý do đóng ticket"),
    ):
        await self._run_close(inter, reason)

    @mm.sub_command(name="reply", description="Trả lời người dùng trong thread Modmail")
    async def mm_reply(
        self,
        inter: disnake.ApplicationCommandInteraction,
        message: str = commands.Param(description="Nội dung phản hồi"),
        anonymous: bool = commands.Param(default=None, description="Gửi ẩn danh dưới tên Ban quản trị"),
        attachment: disnake.Attachment = commands.Param(default=None, description="Tệp đính kèm (tùy chọn)"),
    ):
        await self._run_reply(inter, message, anonymous, attachment)

    @mm.sub_command(name="list", description="Xem danh sách các Modmail ticket đang mở")
    async def mm_list(self, inter: disnake.ApplicationCommandInteraction):
        await self._run_list(inter)

    @mm.sub_command(name="block", description="Chặn một người dùng gửi tin nhắn Modmail")
    async def mm_block(
        self,
        inter: disnake.ApplicationCommandInteraction,
        user: disnake.User = commands.Param(description="Người dùng cần chặn"),
        reason: str = commands.Param(default="Spam / lạm dụng Modmail", description="Lý do chặn"),
    ):
        await self._run_block(inter, user, reason)

    @mm.sub_command(name="unblock", description="Gỡ chặn Modmail cho người dùng")
    async def mm_unblock(
        self,
        inter: disnake.ApplicationCommandInteraction,
        user: disnake.User = commands.Param(description="Người dùng cần gỡ chặn"),
    ):
        await self._run_unblock(inter, user)

    @mm.sub_command(name="snippet", description="Quản lý hoặc gửi mẫu trả lời nhanh (Snippet)")
    async def mm_snippet(
        self,
        inter: disnake.ApplicationCommandInteraction,
        action: str = commands.Param(choices=["list", "save", "send", "delete"], description="Thao tác với snippet"),
        name: str = commands.Param(default=None, description="Tên snippet"),
        content: str = commands.Param(default=None, description="Nội dung snippet (khi chọn save)"),
    ):
        await self._run_snippet(inter, action, name, content)


def setup(bot: commands.Bot):
    bot.add_cog(ModmailCommands(bot))
