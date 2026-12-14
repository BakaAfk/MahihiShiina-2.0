"""/cooldowns (/cd) command showing Economy cooldowns, active Power-Ups, and passive charges."""

from __future__ import annotations

import asyncio
import time

import disnake
from disnake.ext import commands

import config
from utils.destiny_data import RARITY_META
from utils.economy_db import get_economy_db
from utils.ui import Theme, make_embed, send_error


class CooldownCommands(commands.Cog):
    """Display Economy cooldowns and active shop power-ups."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.db = get_economy_db()

    async def _run_cooldowns(self, inter: disnake.ApplicationCommandInteraction, member: disnake.Member | None):
        if inter.guild is None:
            await send_error(inter, "Lệnh chỉ hoạt động trong server.")
            return

        target = member or inter.author
        if target.bot:
            await send_error(inter, "Bot không có cooldown hay power-up.")
            return

        gid = inter.guild.id
        uid = target.id
        now = int(time.time())

        wallet, buffs, counts, nick_prank, cult_prof = await asyncio.to_thread(
            lambda: (
                self.db.get_wallet(gid, uid),
                self.db.get_all_user_buffs(gid, uid),
                self.db.get_all_passive_item_counts(gid, uid),
                self.db.get_nick_prank(gid, uid),
                self.db.get_cultivation_profile(gid, uid),
            )
        )

        eco_cfg = config.get_setting("ECONOMY_CONFIG", {}) or {}
        work_cd = int(eco_cfg.get("work_cooldown_sec", 1800))
        rob_cd = int(eco_cfg.get("rob_cooldown_sec", 7200))
        msg_cd = int(eco_cfg.get("msg_cooldown_sec", 60))
        react_cd = int(eco_cfg.get("reaction_cooldown_sec", 30))

        # Daily status (GMT+7 date string)
        from datetime import datetime, timedelta
        from utils.economy_db import VN_TZ

        now_vn = datetime.now(VN_TZ)
        today_str = now_vn.strftime("%Y-%m-%d")
        if wallet["last_daily_date"] == today_str:
            tomorrow_vn = (now_vn + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
            daily_ts = int(tomorrow_vn.timestamp())
            daily_line = f"Hồi lại <t:{daily_ts}:R> *(Streak: **{wallet['daily_streak']} ngày**)*"
        else:
            daily_line = f"**Sẵn sàng ngay** *(Streak: **{wallet['daily_streak']} ngày**)*"

        work_next = int(wallet["last_work_ts"]) + work_cd
        work_line = f"Hồi lại <t:{work_next}:R>" if (wallet["last_work_ts"] > 0 and work_next > now) else "**Sẵn sàng ngay**"

        rob_next = int(wallet["last_rob_ts"]) + rob_cd
        rob_line = f"Hồi lại <t:{rob_next}:R>" if (wallet["last_rob_ts"] > 0 and rob_next > now) else "**Sẵn sàng ngay**"

        wd_cd = int(eco_cfg.get("bank_withdraw_cooldown_sec", 900) or 0)
        last_wd = int(wallet.get("last_bank_withdraw_ts", 0) or 0)
        wd_next = last_wd + wd_cd
        if wd_cd <= 0:
            wd_line = "**Không giới hạn**"
        elif last_wd > 0 and wd_next > now:
            wd_line = f"Hồi lại <t:{wd_next}:R>"
        else:
            wd_line = "**Sẵn sàng ngay**"

        # Live activity RAM cooldowns
        act_cog = self.bot.get_cog("EconomyActivityEngine")
        chat_line = "**Sẵn sàng**"
        react_line = "**Sẵn sàng**"
        if act_cog is not None:
            last_msg = float(getattr(act_cog, "_msg_cooldowns", {}).get((gid, uid), 0.0))
            if last_msg > 0 and (last_msg + msg_cd) > now:
                chat_line = f"Nhận thưởng <t:{int(last_msg + msg_cd)}:R>"
            last_react = float(getattr(act_cog, "_react_cooldowns", {}).get((gid, uid), 0.0))
            if last_react > 0 and (last_react + react_cd) > now:
                react_line = f"Nhận thưởng <t:{int(last_react + react_cd)}:R>"

        embed = make_embed(
            title=f"Cooldown & Power-Up — {target.display_name}",
            description="Theo dõi thời gian hồi lệnh Economy và các vật phẩm hỗ trợ đang kích hoạt.",
            color=Theme.INFO,
            author=target,
            thumbnail=target.display_avatar.url,
            requester=inter.author,
        )
        embed.add_field(
            name="Thời gian hồi lệnh Economy",
            value=(
                f"**/daily:** {daily_line}\n"
                f"**/work:** {work_line}\n"
                f"**/rob:** {rob_line}\n"
                f"**/withdraw (Ngân hàng):** {wd_line}\n"
                f"**Chat Coin:** {chat_line} • **Reaction Coin:** {react_line}"
            ),
            inline=False,
        )

        active_lines: list[str] = []
        if "activity_boost" in buffs:
            active_lines.append(f"**Bùa x2 Coin Activity:** Hết hạn <t:{buffs['activity_boost']['expires_at']}:R>")
        if "casino_insurance_24h" in buffs:
            active_lines.append(f"**Bảo Hiểm Casino 24h (Hoàn 25%):** Hết hạn <t:{buffs['casino_insurance_24h']['expires_at']}:R>")
        if "custom_role" in buffs:
            cr = buffs["custom_role"]["meta"]
            active_lines.append(f"**Role Tùy Chỉnh:** <@&{cr.get('role_id')}> (`{cr.get('color')}`)")
        if "dashboard_badge" in buffs:
            db_meta = buffs["dashboard_badge"]["meta"]
            active_lines.append(f"**Huy hiệu Web Dashboard:** `{db_meta.get('label')}` (`{db_meta.get('color')}`)")
        if nick_prank:
            active_lines.append(f"**Đang bị Vé Đổi Biệt Danh:** Trả tên cũ <t:{nick_prank['expires_at']}:R>")
        if "nick_prank_immunity" in buffs:
            active_lines.append(f"**Miễn nhiễm Đổi Biệt Danh:** Còn <t:{buffs['nick_prank_immunity']['expires_at']}:R>")

        embed.add_field(
            name="Hiệu ứng đang bật",
            value="\n".join(active_lines) if active_lines else "*(Không có hiệu ứng thời hạn nào đang chạy)*",
            inline=False,
        )

        passive_lines = [
            f"**Khiên Chống Cướp** *(Tự kích hoạt)*: `{counts.get('rob_shield', 0)}`",
            f"**Đóng Băng Streak Daily** *(Tự kích hoạt)*: `{counts.get('streak_freeze', 0)}`",
            f"**Bảo Hiểm Casino 1 Ván** *(Tự kích hoạt)*: `{counts.get('casino_insurance', 0)}`",
            f"**Bùa Đạo Chích (+20% /rob)** *(Tự kích hoạt)*: `{counts.get('rob_charm', 0)}`",
            f"**Cà Phê Tăng Ca (Reset /work)**: `{counts.get('work_reset', 0)}`",
            f"**Vé Đổi Biệt Danh**: `{counts.get('nick_prank', 0)}` • **Gô bồ ban**: `{counts.get('mute_special_30m', 0)}`",
            f"**Tẩy Tủy Đan**: `{counts.get('tay_tuy_dan', 0)}` • **Định Mệnh Thạch**: `{counts.get('dinh_menh_thach', 0)}` • **Cải Mệnh Phù**: `{counts.get('cai_menh_phu', 0)}` • **Tịnh Tâm Đan**: `{counts.get('tinh_tam_dan', 0)}`",
        ]
        embed.add_field(
            name="Kho Power-Up dự trữ (/use & Tự động)",
            value="\n".join(passive_lines),
            inline=False,
        )
        if config.is_feature_enabled("cultivation", True):
            r_info = cult_prof["realm"]
            acq_lines = [
                f"{RARITY_META.get(a['rarity'], RARITY_META['green'])['emoji']} **{a['name']}** — {a['summary']} *(hết <t:{a['expires_at']}:R>)*"
                for a in cult_prof["acquired"]
            ]
            embed.add_field(
                name=f"Tu Luyện & Hậu Thiên Khí Vận ({r_info['badge']} {r_info['name']})",
                value="\n".join(acq_lines) if acq_lines else f"Cảnh giới: {r_info['badge']} **{r_info['name']}** (`{cult_prof['exp']:,} Tu Vi`) • Không có Hậu Thiên đang chạy.",
                inline=False,
            )
        await inter.response.send_message(embed=embed)

    @commands.slash_command(name="cooldowns", description="Xem thời gian hồi lệnh Economy và các Power-up đang bật")
    async def cooldowns(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member = commands.Param(default=None, description="Thành viên muốn xem"),
    ):
        await self._run_cooldowns(inter, member)

    @commands.slash_command(name="cd", description="Alias của /cooldowns — Xem cooldown & Power-up")
    async def cd(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member = commands.Param(default=None, description="Thành viên muốn xem"),
    ):
        await self._run_cooldowns(inter, member)


def setup(bot: commands.Bot):
    bot.add_cog(CooldownCommands(bot))
