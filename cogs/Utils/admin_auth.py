"""Discord slash commands for Admin Dashboard login (OTP / Magic Link) and session management."""

from __future__ import annotations

import asyncio

import disnake
from disnake.ext import commands

import config
from dashboard.admin_auth import get_admin_auth
from utils.audit_logger import emit_log
from utils.log_db import get_log_db
from utils.ui import Theme, info_embed, make_embed, send_error, success_embed


class AdminAuthCommands(commands.Cog):
    """Admin authentication & web session management commands."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    def _check_admin(self, inter: disnake.ApplicationCommandInteraction) -> tuple[bool, bool]:
        auth = get_admin_auth(self.bot)
        allowed, is_owner, _ = auth.verify_admin_user(inter.author.id)
        return allowed, is_owner

    @commands.slash_command(name="admin", description="Đăng nhập và quản lý phiên Admin Web Dashboard")
    async def admin_group(self, inter: disnake.ApplicationCommandInteraction):
        pass

    @admin_group.sub_command(name="login", description="Tạo mã OTP 6 số & Magic Link đăng nhập 1 lần vào Admin Dashboard")
    async def admin_login(self, inter: disnake.ApplicationCommandInteraction):
        allowed, is_owner = self._check_admin(inter)
        if not allowed:
            await send_error(
                inter,
                "Bạn cần quyền `Administrator`, vai trò trong `ADMIN_ROLE_IDS`, hoặc là Owner bot để đăng nhập Admin Dashboard.",
                title="Không có quyền Admin",
            )
            return

        auth = get_admin_auth(self.bot)
        challenge = auth.issue_login_challenge(inter.author, is_owner=is_owner)

        base_url = str(config.get_setting("DASHBOARD_PUBLIC_URL", "") or f"http://localhost:{config.DASHBOARD_PORT}").rstrip("/")
        magic_url = f"{base_url}/admin/magic?token={challenge['magic_token']}"
        admin_url = f"{base_url}/admin"

        embed = make_embed(
            title="Đăng nhập Admin Web Dashboard",
            description=(
                "Chọn 1 trong 2 cách sau để đăng nhập (hiệu lực **5 phút**, chỉ dùng **1 lần duy nhất**):\n"
                "1. Bấm nút **Mở Magic Link** bên dưới để vào thẳng bảng điều khiển.\n"
                f"2. Mở `{admin_url}` và nhập mã OTP 6 chữ số."
            ),
            color=Theme.PRIMARY,
            requester=inter.author,
            footer="Không chia sẻ mã OTP hoặc Magic Link này cho bất kỳ ai.",
        )
        embed.add_field(name="Mã OTP (6 số)", value=f"```text\n{challenge['otp_code']}\n```", inline=True)
        embed.add_field(name="Hết hạn", value=f"<t:{challenge['expires_at']}:R>", inline=True)
        embed.add_field(name="Quyền hạn", value="Bot Owner" if is_owner else "Server Admin", inline=True)

        view = disnake.ui.View()
        view.add_item(
            disnake.ui.Button(
                label="Mở Magic Link (Đăng nhập nhanh)",
                style=disnake.ButtonStyle.link,
                url=magic_url,
            )
        )
        view.add_item(
            disnake.ui.Button(
                label="Trang Admin Panel",
                style=disnake.ButtonStyle.link,
                url=admin_url,
            )
        )

        await inter.response.send_message(embed=embed, view=view, ephemeral=True)

        await emit_log(
            self.bot,
            guild_id=inter.guild.id if inter.guild else config.GUILD_ID,
            category="config",
            action="admin_login_issued",
            level="info",
            source="discord",
            actor=inter.author,
            title="Cấp mã đăng nhập Admin Dashboard",
            summary=f"{inter.author.display_name} đã tạo OTP / Magic Link đăng nhập Admin Web Dashboard.",
            send_to_discord=False,
            respect_ignore_user=False,
        )

    @admin_group.sub_command(name="sessions", description="Xem các phiên Admin Dashboard đang hoạt động")
    async def admin_sessions(self, inter: disnake.ApplicationCommandInteraction):
        allowed, _ = self._check_admin(inter)
        if not allowed:
            await send_error(inter, "Bạn không có quyền quản trị viên.", title="Không có quyền Admin")
            return

        sessions = await asyncio.to_thread(get_log_db().list_active_sessions)
        if not sessions:
            await inter.response.send_message(
                embed=info_embed("Không có phiên nào", "Hiện không có quản trị viên nào đang đăng nhập trên Web Dashboard."),
                ephemeral=True,
            )
            return

        lines = []
        for idx, s in enumerate(sessions[:15], start=1):
            role_tag = "Owner" if s["is_owner"] else "Admin"
            ip = s.get("ip_address") or "?"
            lines.append(
                f"**{idx}.** **{s['display_name']}** (`{role_tag}`) • `{s['auth_method']}` • "
                f"IP: `{ip}` • Hết hạn <t:{s['expires_at']}:R>"
            )

        embed = make_embed(
            title=f"Phiên Admin Dashboard đang hoạt động ({len(sessions)})",
            description="\n".join(lines),
            color=Theme.INFO,
            requester=inter.author,
        )
        await inter.response.send_message(embed=embed, ephemeral=True)

    @admin_group.sub_command(name="logout_all", description="Đăng xuất toàn bộ phiên Admin Web Dashboard ngay lập tức")
    async def admin_logout_all(self, inter: disnake.ApplicationCommandInteraction):
        allowed, is_owner = self._check_admin(inter)
        is_guild_admin = bool(inter.guild and inter.author.guild_permissions.administrator)
        if not (allowed and (is_owner or is_guild_admin)):
            await send_error(inter, "Chỉ Owner hoặc Administrator mới có thể thu hồi toàn bộ phiên.", title="Thiếu quyền hạn")
            return

        revoked = await asyncio.to_thread(get_log_db().delete_all_sessions)
        await inter.response.send_message(
            embed=success_embed(
                "Đã thu hồi toàn bộ phiên",
                f"Đã đăng xuất cưỡng bức **{revoked}** phiên Admin Web Dashboard.",
                requester=inter.author,
            ),
            ephemeral=True,
        )

        await emit_log(
            self.bot,
            guild_id=inter.guild.id if inter.guild else config.GUILD_ID,
            category="config",
            action="admin_sessions_revoked",
            level="warn",
            source="discord",
            actor=inter.author,
            title="Thu hồi toàn bộ phiên Admin",
            summary=f"{inter.author.display_name} đã đăng xuất {revoked} phiên Admin Web Dashboard.",
            details={"revoked_count": revoked},
            respect_ignore_user=False,
        )


def setup(bot: commands.Bot):
    bot.add_cog(AdminAuthCommands(bot))
