"""/cooldowns (/cd) command showing Economy cooldowns, active Power-Ups and DM reminders."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time

import disnake
from disnake.ext import commands, tasks

import config
from utils.destiny_data import RARITY_META
from utils.economy_db import REMINDER_COLUMNS, command_cooldown_seconds, get_economy_db
from utils.economy_dm import send_economy_dm
from utils.ui import Theme, format_duration, info_embed, make_embed, send_error

logger = logging.getLogger(__name__)


class CooldownCommands(commands.Cog):
    """Display Economy cooldowns and active shop power-ups."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.db = get_economy_db()

    async def cog_load(self):
        self.reminder_loop.start()

    def cog_unload(self):
        self.reminder_loop.cancel()

    @tasks.loop(seconds=15)
    async def reminder_loop(self):
        if not self.bot.is_ready() or not config.is_feature_enabled("economy", True):
            return
        try:
            due = await asyncio.to_thread(self.db.due_reminders)
            for gid, uid, command, last in due:
                guild = self.bot.get_guild(gid)
                if guild is None or guild.unavailable:
                    continue
                member = guild.get_member(uid)
                if member is None:
                    continue
                if await asyncio.to_thread(
                    self.db.claim_reminder, gid, uid, command, last
                ):
                    await send_economy_dm(
                        member,
                        f"/{command} đã sẵn sàng",
                        f"Bạn có thể dùng lại `/{command}` trong **{guild.name}**.\n"
                        "Để đổi cài đặt nhắc, dùng `/reminder` trong server.",
                    )
        except sqlite3.Error:
            logger.exception("Không thể xử lý nhắc hồi lệnh Economy")

    async def _ensure_enabled(
        self, inter: disnake.ApplicationCommandInteraction
    ) -> bool:
        if inter.guild is None:
            await send_error(inter, "Lệnh chỉ hoạt động trong server.")
            return False
        if not config.is_feature_enabled("economy", True):
            await send_error(
                inter,
                "Hệ thống Economy hiện đang tạm tắt trong cấu hình server.",
                title="Tính năng đang tắt",
            )
            return False
        ch_err = config.check_economy_channel_access(getattr(inter, "channel", None))
        if ch_err:
            await send_error(inter, ch_err, title="Kênh bị giới hạn lệnh Economy")
            return False
        return True

    @commands.slash_command(
        name="reminder",
        description="Xem hoặc bật/tắt nhắc hồi lệnh qua DM cho từng lệnh Economy",
    )
    async def reminder(
        self,
        inter: disnake.ApplicationCommandInteraction,
        command: str = commands.Param(
            default=None,
            choices={f"/{name}": name for name in REMINDER_COLUMNS},
            description="Lệnh cần nhắc (bỏ trống để xem cài đặt)",
        ),
        enabled: bool = commands.Param(
            default=None, description="True để bật, False để tắt tin nhắn nhắc"
        ),
    ):
        if not await self._ensure_enabled(inter) or inter.guild is None:
            return
        if (command is None) != (enabled is None):
            await send_error(
                inter,
                "Chọn cả lệnh và trạng thái bật/tắt, hoặc bỏ trống cả hai để xem cài đặt.",
            )
            return
        gid, uid = inter.guild.id, inter.author.id
        if command is not None:
            await asyncio.to_thread(self.db.set_reminder, gid, uid, command, enabled)
        active = await asyncio.to_thread(self.db.get_reminders, gid, uid)
        lines = [
            f"`/{name}` — **{'Bật' if name in active else 'Tắt'}**"
            for name in REMINDER_COLUMNS
        ]
        embed = info_embed(
            f"Nhắc hồi lệnh qua DM — {inter.guild.name}",
            "\n".join(lines)
            + "\n\nDùng `/reminder` với `command` và `enabled` để thay đổi từng lệnh.",
        )
        await inter.response.send_message(embed=embed, ephemeral=True)

    async def _run_cooldowns(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member | None,
    ):
        if not await self._ensure_enabled(inter) or inter.guild is None:
            return

        target = member or inter.author
        if target.bot:
            await send_error(inter, "Bot không có cooldown hay power-up.")
            return

        gid = inter.guild.id
        uid = target.id
        now = int(time.time())

        cult_on = config.is_feature_enabled("cultivation", True)
        stories_on = config.is_feature_enabled("stories", True)
        wallet, buffs, nick_prank, cult_prof, story_mods = await asyncio.to_thread(
            lambda: (
                self.db.get_wallet(gid, uid),
                self.db.get_all_user_buffs(gid, uid),
                self.db.get_nick_prank(gid, uid),
                self.db.get_cultivation_profile(gid, uid) if cult_on else {},
                self.db.get_story_modifiers(gid, uid) if stories_on else {},
            )
        )

        mods = cult_prof.get("modifiers", {})

        # Daily status (GMT+7 date string)
        from datetime import datetime, timedelta

        from utils.economy_db import VN_TZ

        now_vn = datetime.now(VN_TZ)
        today_str = now_vn.strftime("%Y-%m-%d")
        if wallet["last_daily_date"] == today_str:
            tomorrow_vn = (now_vn + timedelta(days=1)).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            daily_ts = int(tomorrow_vn.timestamp())
            daily_line = f"Hồi lại <t:{daily_ts}:R>"
        else:
            daily_line = "**Sẵn sàng ngay**"

        def _fmt_cmd_cd(last_ts: int, cd: int, red: int, story_min: int = 0) -> str:
            next_ts = last_ts + cd
            tags: list[str] = []
            if story_min > 0:
                tags.append(f"Câu Chuyện -{story_min}p")
            if red > 0:
                tags.append(f"Khí Vận -{red}%")
            if last_ts > 0 and next_ts > now:
                tag_note = f" • {' • '.join(tags)}" if tags else ""
                return f"Hồi lại <t:{next_ts}:R> *(còn **{format_duration(next_ts - now)}**{tag_note})*"
            if tags:
                return f"**Sẵn sàng ngay** *(CD: {format_duration(cd)} • {' • '.join(tags)})*"
            return "**Sẵn sàng ngay**"

        cooldown_lines = [f"**/daily:** {daily_line}"]
        for command, column in REMINDER_COLUMNS.items():
            cmd_story_mods = story_mods if stories_on else None
            cd = command_cooldown_seconds(command, mods, story_mods=cmd_story_mods)
            reduction = int(mods.get(f"{command}_cd_reduce_pct", 0))
            story_min = (
                int(story_mods.get("work_cd_reduce_min", 0))
                if (stories_on and command == "work")
                else 0
            )
            line = _fmt_cmd_cd(wallet[column], cd, reduction, story_min)
            cooldown_lines.append(f"**/{command}:** {line}")

        alias_cd = max(
            60, int(config.get_nested("CCCD_CONFIG.alias_cooldown_sec", 7200))
        )
        alias_line = _fmt_cmd_cd(wallet["last_alias_ts"], alias_cd, 0)
        cooldown_lines.append(f"**/id alias (đổi tên):** {alias_line}")
        wd_cd = int(
            config.get_nested("ECONOMY_CONFIG.bank_withdraw_cooldown_sec", 0) or 0
        )
        wd_line = (
            _fmt_cmd_cd(wallet["last_bank_withdraw_ts"], wd_cd, 0)
            if wd_cd > 0
            else "Không giới hạn"
        )
        cooldown_lines.append(f"**/withdraw:** {wd_line}")

        embed = make_embed(
            title=f"Cooldown & Power-Up — {target.display_name}",
            footer="Nhắc hồi lệnh qua DM • /reminder"
            if target.id == inter.author.id
            else None,
            color=Theme.INFO,
            author=target,
            thumbnail=target.display_avatar.url,
            requester=inter.author,
        )
        embed.add_field(
            name="Thời gian hồi lệnh Economy",
            value="\n".join(cooldown_lines),
            inline=False,
        )

        active_lines: list[str] = []
        if "activity_boost" in buffs:
            active_lines.append(
                f"**Bùa x2 Coin Activity:** Hết hạn <t:{buffs['activity_boost']['expires_at']}:R>"
            )
        if "casino_insurance_24h" in buffs:
            active_lines.append(
                f"**Bảo Hiểm Casino 24h (Hoàn 25%):** Hết hạn <t:{buffs['casino_insurance_24h']['expires_at']}:R>"
            )
        if nick_prank:
            active_lines.append(
                f"**Đang bị Vé Đổi Biệt Danh:** Trả tên cũ <t:{nick_prank['expires_at']}:R>"
            )
        if "nick_prank_immunity" in buffs:
            active_lines.append(
                f"**Miễn nhiễm Đổi Biệt Danh:** Còn <t:{buffs['nick_prank_immunity']['expires_at']}:R>"
            )

        embed.add_field(
            name="Hiệu ứng đang bật",
            value="\n".join(active_lines)
            if active_lines
            else "*(Không có hiệu ứng thời hạn nào đang chạy)*",
            inline=False,
        )

        pve_on = config.is_feature_enabled("pve_tower", True)
        if pve_on:
            from utils.pve_db import get_pve_db

            pve_sum = await asyncio.to_thread(
                get_pve_db().get_cooldown_summary, gid, uid
            )
            if pve_sum is not None:
                full_txt = (
                    "Đã đầy"
                    if pve_sum["seconds_to_full"] <= 0
                    else f"Đầy sau **{format_duration(pve_sum['seconds_to_full'])}**"
                )
                raw_spawn_h = config.get_nested("PVE_CONFIG.raid_spawn_hour", 12)
                spawn_h = 12 if raw_spawn_h is None else int(raw_spawn_h)
                raid_txt = (
                    f"**{pve_sum['raid_tickets_left']} vé còn lại**"
                    if pve_sum["raid_active"]
                    else f"Chưa xuất hiện *({spawn_h:02d}:00 VN)*"
                )
                embed.add_field(
                    name="Trấn Yêu Tháp (PvE)",
                    value=(
                        f"**Linh Lực:** `{pve_sum['stamina']}/{pve_sum['stamina_max']}` • {full_txt}\n"
                        f"**Vé Hung Thú:** {raid_txt}"
                    ),
                    inline=False,
                )

        if cult_on and cult_prof["acquired"]:
            acq_lines = [
                f"{RARITY_META.get(a['rarity'], RARITY_META['green'])['emoji']} **{a['name']}** — {a['summary']} *(hết <t:{a['expires_at']}:R>)*"
                for a in cult_prof["acquired"]
            ]
            embed.add_field(
                name="Hậu Thiên Khí Vận", value="\n".join(acq_lines), inline=False
            )
        await inter.response.send_message(embed=embed)

    @commands.slash_command(
        name="cooldowns",
        description="Xem thời gian hồi lệnh Economy và các Power-up đang bật",
    )
    async def cooldowns(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member = commands.Param(
            default=None, description="Thành viên muốn xem"
        ),
    ):
        await self._run_cooldowns(inter, member)

    @commands.slash_command(
        name="cd", description="Alias của /cooldowns — Xem cooldown & Power-up"
    )
    async def cd(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member = commands.Param(
            default=None, description="Thành viên muốn xem"
        ),
    ):
        await self._run_cooldowns(inter, member)


def setup(bot: commands.Bot):
    bot.add_cog(CooldownCommands(bot))
