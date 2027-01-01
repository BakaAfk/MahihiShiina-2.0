"""Nhóm lệnh `/hungthu` (`xem`, `tancong`, `muave`, `thongke`) & vòng lặp tự động triệu hồi / chốt thưởng Hung Thú Giáng Thế."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import UTC, datetime
from typing import Any

import disnake
from disnake.ext import commands, tasks

import config
from pve.data import get_game_data
from pve.items import format_item_label
from utils.audit_logger import emit_log
from utils.economy_db import EconomyError, fmt_coins
from utils.pve_db import get_pve_db
from utils.pve_ui import (
    ensure_pve_access,
    get_pve_user_lock,
    hp_bar,
    record_and_gate_captcha,
)
from utils.ui import (
    Theme,
    format_duration,
    info_embed,
    make_embed,
    resolve_user_display_name,
    send_error,
    success_embed,
)

logger = logging.getLogger(__name__)


def _snowflake_age_days(raw_user_id: str | int, now_ts: float | None = None) -> float:
    """Tính tuổi tài khoản Discord (ngày) trực tiếp từ Snowflake ID (không tốn HTTP call)."""
    try:
        uid = int(raw_user_id)
        created_ms = (uid >> 22) + 1420070400000
        now_ms = (now_ts if now_ts is not None else time.time()) * 1000.0
        return max(0.0, (now_ms - created_ms) / 86_400_000.0)
    except (TypeError, ValueError):
        return 0.0


async def build_raid_public_embed(
    bot: commands.Bot,
    guild: disnake.Guild | None,
    overview: dict[str, Any],
    *,
    requester: disnake.abc.User | None = None,
) -> disnake.Embed:
    """Dựng Embed Hung Thú Giáng Thế theo đúng mẫu GDD §10.2."""
    gd = get_game_data()
    raid = overview["raid"]
    phase = overview["phase_info"]
    bcfg = gd.raid_bosses[raid["boss_id"]]
    now = int(time.time())

    pct = round((raid["hp"] / max(1, raid["max_hp"])) * 100.0, 1)
    if raid["status"] == "active" and raid["hp"] > 0 and raid["ends_at"] > now:
        rem_txt = f"Còn **{format_duration(raid['ends_at'] - now)}** (<t:{raid['ends_at']}:R>)"
        color = Theme.GAME
    elif raid["hp"] <= 0 or raid["status"] == "killed":
        rem_txt = "**ĐÃ BỊ TIÊU DIỆT!**"
        color = Theme.SUCCESS
    else:
        rem_txt = "**ĐÃ KẾT THÚC**"
        color = Theme.NEUTRAL

    sun_txt = (
        f" • **Thưởng Chủ Nhật ×{raid['reward_mult']:.1f}**"
        if raid["reward_mult"] > 1.0
        else ""
    )
    header = (
        f"{hp_bar(raid['hp'], raid['max_hp'])} **{pct:.1f}%** (`{raid['hp']:,} / {raid['max_hp']:,}`)\n"
        f"**Phase {phase['phase']}: {phase['name']}** — {phase['description']}\n"
        f"{rem_txt} • **{overview['participant_count']}** tu sĩ tham chiến{sun_txt}"
    )

    embed = make_embed(
        title=f"Hung Thú Giáng Thế — {bcfg['name']} (Cấp {raid['level']})",
        description=header,
        color=color,
        footer=f"Kỳ #{raid['id']} ({raid['raid_date']}) • Kết quả từng lượt đánh hiển thị riêng tư",
        requester=requester,
    )

    tops = overview["top_contributors"]
    total_dmg = max(1, overview["total_damage"])
    if tops:
        rank_lines: list[str] = []
        for idx, row in enumerate(tops[:10], start=1):
            uname = await resolve_user_display_name(bot, guild, row["user_id"])
            share = (row["damage"] / total_dmg) * 100.0
            rank_lines.append(
                f"`#{idx:02d}` **{uname}** — **{row['damage']:,}** ({share:.1f}%)"
            )
        embed.add_field(
            name="Bảng Cống Hiến", value="\n".join(rank_lines), inline=False
        )
    else:
        embed.add_field(
            name="Bảng Cống Hiến",
            value="*(Chưa có tu sĩ nào xuất chiến)*",
            inline=False,
        )

    if overview.get("user_status") is not None:
        us = overview["user_status"]
        embed.add_field(
            name="Trạng thái của bạn",
            value=f"Vé còn lại: **{us['tickets_left']}** *(đã mua thêm {us['tickets_bought']}/2)* • Sát thương tích lũy: **{us['damage']:,}**",
            inline=False,
        )
    return embed


async def build_raid_settlement_embed(
    bot: commands.Bot,
    guild: disnake.Guild | None,
    summary: dict[str, Any],
) -> disnake.Embed:
    """Dựng Embed tổng kết phát thưởng Hung Thú lên kênh raid."""
    gd = get_game_data()
    raid = summary["raid"]
    bcfg = gd.raid_bosses[raid["boss_id"]]
    killed = summary["killed"]

    if killed:
        killer_name = (
            await resolve_user_display_name(bot, guild, raid["killer_id"])
            if raid["killer_id"]
            else "Ẩn danh"
        )
        status_line = f"**Đại thắng!** {bcfg['name']} đã bị tiêu diệt! Đòn kết liễu thuộc về **{killer_name}**."
        color = Theme.GOLD
    else:
        status_line = f"**Hết thời gian!** {bcfg['name']} rút về vực thẳm (còn `{raid['hp']:,}` Sinh Lực). Mọi rương thưởng hạ 1 bậc, Cống Hiến ×0.5."
        color = Theme.WARNING

    lines = [
        status_line,
        "\n**Tổng kết phần thưởng (Bảo Rương đã cất vào `/pve tui` để bạn tự khai ấn):**",
    ]
    chest_names = {k: v["name"] for k, v in gd.drop_tables["chests"].items()}

    for p in summary["payouts"][:10]:
        rw = p["reward"]
        uname = await resolve_user_display_name(bot, guild, rw.user_id)
        if not rw.eligible:
            lines.append(
                f"**{uname}** — {rw.damage:,} • *(Không nhận thưởng: {rw.ineligible_reason})*"
            )
            continue
        c_txt = ", ".join(chest_names.get(c, c) for c in rw.chests) or "Không có rương"
        lh_txt = " • **[Kết liễu +Trảm Yêu Giả 24h]**" if rw.is_last_hit else ""
        lines.append(
            f"`#{rw.rank:02d}` **{uname}** — **{rw.damage:,}** ({rw.share_pct:.1f}%) → {c_txt} *(đã lưu `/pve tui`)*, **+{rw.cong_hien} Cống Hiến** • +{p.get('hat_giong_ky_uc', 0)} Hạt Giống Ký Ức{lh_txt}"
        )

    if len(summary["payouts"]) > 10:
        lines.append(
            f"*...cùng {len(summary['payouts']) - 10} tu sĩ khác đã nhận Bảo Rương vào `/pve tui`.*"
        )

    return make_embed(
        title=f"Tổng Kết Hung Thú — {bcfg['name']} (Cấp {raid['level']})",
        description="\n".join(lines),
        color=color,
        footer=f"Gõ /pve tui để khai ấn Bảo Rương • Hệ số co giãn Sinh Lực kỳ tới: ×{summary['next_hp_mult']:.2f}",
    )


class RaidPersistentView(disnake.ui.View):
    """Persistent View duy nhất đăng ký 1 lần qua `bot.add_view` cho thông báo Hung Thú công khai (xác thực đúng kỳ qua `message_id`)."""

    def __init__(self, cog: PveRaid):
        super().__init__(timeout=None)
        self.cog = cog

    @disnake.ui.button(
        label="Tấn công Hung Thú",
        style=disnake.ButtonStyle.danger,
        custom_id="pve:raid:attack",
    )
    async def attack_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        await self.cog.handle_attack(interaction, None, from_button=True)

    @disnake.ui.button(
        label="Mua thêm vé (+1)",
        style=disnake.ButtonStyle.primary,
        custom_id="pve:raid:buy_ticket",
    )
    async def buy_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        await self.cog.handle_buy_ticket(interaction, None, from_button=True)

    @disnake.ui.button(
        label="Đóng góp của tôi",
        style=disnake.ButtonStyle.secondary,
        custom_id="pve:raid:my_stats",
    )
    async def stats_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        await self.cog.handle_my_stats(interaction, None, from_button=True)

    @disnake.ui.button(
        label="Cơ chế Phase",
        style=disnake.ButtonStyle.secondary,
        custom_id="pve:raid:mechanics",
    )
    async def mech_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        await self.cog.handle_mechanics(interaction, None, from_button=True)


class RaidPersonalView(disnake.ui.View):
    """View có thời hạn (120s, không dùng static custom_id) gắn chặt `raid_id` cho phản hồi `/hungthu xem`."""

    def __init__(self, cog: PveRaid, raid_id: int):
        super().__init__(timeout=120.0)
        self.cog = cog
        self.raid_id = int(raid_id)

    @disnake.ui.button(label="Tấn công Hung Thú", style=disnake.ButtonStyle.danger)
    async def attack_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        await self.cog.handle_attack(interaction, self.raid_id, from_button=True)

    @disnake.ui.button(label="Mua thêm vé (+1)", style=disnake.ButtonStyle.primary)
    async def buy_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        await self.cog.handle_buy_ticket(interaction, self.raid_id, from_button=True)

    @disnake.ui.button(label="Đóng góp của tôi", style=disnake.ButtonStyle.secondary)
    async def stats_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        await self.cog.handle_my_stats(interaction, self.raid_id, from_button=True)

    @disnake.ui.button(label="Cơ chế Phase", style=disnake.ButtonStyle.secondary)
    async def mech_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        await self.cog.handle_mechanics(interaction, self.raid_id, from_button=True)


class PveRaid(commands.Cog):
    """Hung Thú Giáng Thế theo server (`/hungthu xem|tancong|muave|thongke`)."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.pve_db = get_pve_db()
        self._last_public_edit_ts: dict[int, float] = {}
        # Khởi tạo lười trong event loop (`cog_load`) vì `disnake.ui.View()` yêu cầu có running event loop
        self._persistent_view: RaidPersistentView | None = None

    def _get_persistent_view(self) -> RaidPersistentView:
        if self._persistent_view is None:
            self._persistent_view = RaidPersistentView(self)
        return self._persistent_view

    async def cog_load(self):
        # Đăng ký duy nhất 1 persistent view để các nút trên Embed Hung Thú công khai luôn hoạt động sau restart
        view = self._get_persistent_view()
        if hasattr(self.bot, "add_view"):
            self.bot.add_view(view)
        self.raid_lifecycle_loop.start()

    def cog_unload(self):
        self.raid_lifecycle_loop.cancel()

    @tasks.loop(minutes=1)
    async def raid_lifecycle_loop(self):
        """SPEC §8: Mỗi phút kiểm tra triệu hồi Hung Thú lúc 12:00 VN và chốt thưởng các kỳ đã hết hạn/bị hạ."""
        if not self.bot.is_ready():
            return
        if not config.is_feature_enabled(
            "economy", True
        ) or not config.is_feature_enabled("pve_tower", True):
            return

        # 1. Chốt thưởng mọi kỳ Hung Thú đã bị hạ hoặc hết hạn
        try:
            due_raids = await asyncio.to_thread(self.pve_db.list_due_unsettled_raids)
            for r in due_raids:
                await self._settle_and_announce(r["id"], int(r["guild_id"]))
        except Exception:
            logger.exception("Lỗi khi chốt thưởng Hung Thú định kỳ")

        # 2. Triệu hồi Hung Thú ngày mới ở các guild có cấu hình raid_channel_id
        raid_ch_id = int(config.get_nested("PVE_CONFIG.raid_channel_id", 0) or 0)
        if raid_ch_id <= 0:
            return
        channel = self.bot.get_channel(raid_ch_id)
        guild = getattr(channel, "guild", None)
        if channel is None or guild is None:
            return

        try:
            spawned = await asyncio.to_thread(
                self.pve_db.spawn_daily_raid_if_needed,
                guild.id,
                channel_id=channel.id,
            )
            if spawned is not None:
                await self.announce_spawned_raid(guild, channel, spawned["id"])
        except Exception:
            logger.exception("Lỗi khi triệu hồi Hung Thú hằng ngày")

    async def announce_spawned_raid(
        self,
        guild: disnake.Guild,
        channel: Any,
        raid_id: int,
        *,
        triggered_by: disnake.abc.User | None = None,
    ) -> None:
        overview = await asyncio.to_thread(
            self.pve_db.get_current_raid_overview, guild.id, raid_id=raid_id
        )
        if not overview:
            return
        embed = await build_raid_public_embed(self.bot, guild, overview)
        send_kwargs: dict[str, Any] = {
            "embed": embed,
            "view": self._get_persistent_view(),
        }
        if triggered_by is not None:
            gd = get_game_data()
            bcfg = gd.raid_bosses[overview["raid"]["boss_id"]]
            send_kwargs["content"] = (
                f"**[Dị Tượng Trấn Yêu Tháp]** Trong lúc chiến đấu, {triggered_by.mention} đã vô tình triệu hồi "
                f"Hung Thú Giáng Thế **{bcfg['name']} (Cấp {overview['raid']['level']})**!"
            )
        try:
            msg = await channel.send(**send_kwargs)
            await asyncio.to_thread(
                self.pve_db.bind_raid_message, raid_id, channel.id, msg.id
            )
        except (disnake.Forbidden, disnake.HTTPException):
            logger.warning(
                "Không thể gửi thông báo Hung Thú vào kênh %s",
                getattr(channel, "id", 0),
            )

    async def _maybe_refresh_public_raid_message(
        self, guild: disnake.Guild, raid: dict[str, Any], *, force: bool = False
    ) -> None:
        """Cập nhật Embed công khai tối đa 1 lần / 10 giây (chống rate-limit Discord, SPEC §8)."""
        rid = int(raid["id"])
        now = time.time()
        if not force and (now - self._last_public_edit_ts.get(rid, 0.0)) < 10.0:
            return
        if not raid.get("channel_id") or not raid.get("message_id"):
            return

        ch = guild.get_channel(int(raid["channel_id"])) or self.bot.get_channel(
            int(raid["channel_id"])
        )
        if ch is None:
            return
        overview = await asyncio.to_thread(
            self.pve_db.get_current_raid_overview, guild.id, raid_id=rid
        )
        if not overview:
            return

        self._last_public_edit_ts[rid] = now
        embed = await build_raid_public_embed(self.bot, guild, overview)
        active = raid["status"] == "active" and int(raid["hp"]) > 0
        view = self._get_persistent_view() if active else None
        try:
            msg = await ch.fetch_message(int(raid["message_id"]))
            await msg.edit(embed=embed, view=view)
        except (disnake.NotFound, disnake.Forbidden, disnake.HTTPException):
            pass

    async def _settle_and_announce(
        self, raid_id: int, guild_id: int
    ) -> dict[str, Any] | None:
        guild = self.bot.get_guild(guild_id)
        ages: dict[str, float] = {}
        now_dt = datetime.now(UTC)
        # Truy vấn danh sách người tham gia qua thread pool để không chặn Event Loop Discord
        u_ids = await asyncio.to_thread(self.pve_db.get_raid_participant_ids, raid_id)
        for uid_str in u_ids:
            member = (
                guild.get_member(int(uid_str))
                if (guild and uid_str.isdigit())
                else None
            )
            if member is not None and getattr(member, "created_at", None):
                ages[uid_str] = max(
                    0.0, (now_dt - member.created_at).total_seconds() / 86400.0
                )
            else:
                ages[uid_str] = _snowflake_age_days(uid_str)

        summary = await asyncio.to_thread(
            self.pve_db.settle_raid_if_due, raid_id, account_ages_days=ages
        )
        if summary is None:
            return None

        raid = summary["raid"]
        if guild is not None:
            await self._maybe_refresh_public_raid_message(guild, raid, force=True)

        target_ch = None
        if raid.get("channel_id"):
            target_ch = (
                guild.get_channel(int(raid["channel_id"])) if guild else None
            ) or self.bot.get_channel(int(raid["channel_id"]))
        if target_ch is None:
            cfg_ch_id = int(config.get_nested("PVE_CONFIG.raid_channel_id", 0) or 0)
            if cfg_ch_id > 0:
                target_ch = self.bot.get_channel(cfg_ch_id)

        if target_ch is not None:
            embed = await build_raid_settlement_embed(self.bot, guild, summary)
            try:
                await target_ch.send(embed=embed)
            except (disnake.Forbidden, disnake.HTTPException):
                pass

        if summary["killed"]:
            gd = get_game_data()
            bcfg = gd.raid_bosses[raid["boss_id"]]
            await emit_log(
                self.bot,
                guild_id=guild_id,
                category="economy",
                action="pve_raid_kill",
                title=f"Hung Thú Bị Tiêu Diệt — {bcfg['name']}",
                summary=f"Server đã hạ gục {bcfg['name']} (Cấp {raid['level']}, {raid['max_hp']:,} SL) với {len(summary['payouts'])} tu sĩ tham chiến!",
                details={
                    "raid_id": raid_id,
                    "killer_id": raid["killer_id"],
                    "participants": len(summary["payouts"]),
                },
            )
            # Log nếu có Pháp Bảo Đỏ rơi ra từ Kim Rương / Thiên Đạo Rương
            for p in summary["payouts"]:
                for it in p.get("items") or []:
                    if it.get("rarity") == "do":
                        await emit_log(
                            self.bot,
                            guild_id=guild_id,
                            category="economy",
                            action="pve_mythic_drop",
                            target_id=p["reward"].user_id,
                            title="Thiên Đạo Pháp Bảo Từ Rương Hung Thú!",
                            summary=f"<@{p['reward'].user_id}> đã mở được {format_item_label(it)} từ Bảo Rương Hung Thú!",
                        )
        return summary

    @staticmethod
    def _is_button_interaction(inter: Any, from_button: bool | None) -> bool:
        if from_button is not None:
            return bool(from_button)
        if isinstance(inter, disnake.MessageInteraction):
            return True
        msg = getattr(inter, "message", None)
        msg_id = getattr(msg, "id", None) if msg is not None else None
        return isinstance(msg_id, int) or (isinstance(msg_id, str) and msg_id.isdigit())

    async def _resolve_button_raid_id(
        self,
        inter: Any,
        explicit_raid_id: int | None,
        *,
        from_button: bool | None = None,
    ) -> tuple[int | None, bool]:
        """Xác thực đúng kỳ Hung Thú cho interaction.

        Trả về `(raid_id, valid)`:
        - Với slash command (`is_button=False`): cho phép `raid_id=None` để tự tìm kỳ đang hoạt động mới nhất.
        - Với button interaction (`is_button=True`): bắt buộc xác thực được `explicit_raid_id` hoặc `message_id` trong DB;
          nếu không tìm thấy thì trả `(None, False)` để từ chối thay vì fallback nhầm sang kỳ Hung Thú khác.
        """
        if explicit_raid_id is not None:
            return int(explicit_raid_id), True

        is_button = self._is_button_interaction(inter, from_button)
        if not is_button:
            return None, True

        guild = getattr(inter, "guild", None)
        msg = getattr(inter, "message", None)
        msg_id = getattr(msg, "id", None) if msg is not None else None
        if guild is not None and (
            isinstance(msg_id, int) or (isinstance(msg_id, str) and msg_id.isdigit())
        ):
            bound = await asyncio.to_thread(
                self.pve_db.get_raid_by_message, guild.id, msg_id
            )
            if bound is not None:
                return int(bound["id"]), True
        return None, False

    async def handle_my_stats(
        self,
        interaction: Any,
        raid_id: int | None = None,
        *,
        from_button: bool | None = None,
    ) -> None:
        if interaction.guild is None:
            await send_error(interaction, "Chỉ dùng được trong server.")
            return
        resolved_rid, valid = await self._resolve_button_raid_id(
            interaction, raid_id, from_button=from_button
        )
        if not valid:
            await send_error(
                interaction,
                "Bảng Hung Thú này không còn liên kết với kỳ dữ liệu nào. Hãy dùng `/hungthu xem` hoặc `/hungthu thongke`.",
            )
            return
        overview = await asyncio.to_thread(
            self.pve_db.get_current_raid_overview,
            interaction.guild.id,
            interaction.author.id,
            raid_id=resolved_rid,
        )
        if not overview:
            await interaction.response.send_message(
                embed=info_embed("Trống", "Chưa có dữ liệu Hung Thú."), ephemeral=True
            )
            return
        raid = overview["raid"]
        us = overview["user_status"] or {
            "damage": 0,
            "hits": 0,
            "tickets_left": 0,
            "tickets_bought": 0,
        }
        total = max(1, overview["total_damage"])
        share = (us["damage"] / total) * 100.0 if overview["total_damage"] > 0 else 0.0
        await interaction.response.send_message(
            embed=info_embed(
                f"Đóng Góp Hung Thú Kỳ #{raid['id']}",
                f"• Tổng sát thương: **{us['damage']:,}** (**{share:.2f}%** toàn server)\n"
                f"• Số lượt đã đánh: **{us['hits']}**\n"
                f"• Vé còn lại: **{us['tickets_left']}** *(đã mua thêm {us['tickets_bought']}/2)*",
            ),
            ephemeral=True,
        )

    async def handle_mechanics(
        self,
        interaction: Any,
        raid_id: int | None = None,
        *,
        from_button: bool | None = None,
    ) -> None:
        if interaction.guild is None:
            await send_error(interaction, "Chỉ dùng được trong server.")
            return
        resolved_rid, valid = await self._resolve_button_raid_id(
            interaction, raid_id, from_button=from_button
        )
        if not valid:
            await send_error(
                interaction,
                "Bảng Hung Thú này không còn liên kết với kỳ dữ liệu nào. Hãy dùng `/hungthu xem` để mở bảng mới nhất.",
            )
            return
        overview = await asyncio.to_thread(
            self.pve_db.get_current_raid_overview,
            interaction.guild.id,
            raid_id=resolved_rid,
        )
        if not overview:
            await interaction.response.send_message(
                embed=info_embed("Trống", "Chưa có Hung Thú."), ephemeral=True
            )
            return
        gd = get_game_data()
        bcfg = gd.raid_bosses[overview["raid"]["boss_id"]]
        p_lines = [
            f"• **Phase {ph['phase']} — {ph['name']}** *(≥ {int(ph['hp_min_pct'] * 100)}% SL)*: {ph['description']}"
            for ph in bcfg["phases"]
        ]
        await interaction.response.send_message(
            embed=info_embed(f"Cơ Chế — {bcfg['name']}", "\n".join(p_lines)),
            ephemeral=True,
        )

    async def handle_attack(
        self,
        inter: Any,
        raid_id: int | None = None,
        *,
        from_button: bool | None = None,
    ) -> None:
        if not await ensure_pve_access(inter):
            return
        resolved_rid, valid = await self._resolve_button_raid_id(
            inter, raid_id, from_button=from_button
        )
        if not valid:
            await send_error(
                inter,
                "Nút bấm này không xác thực được kỳ Hung Thú tương ứng. Hãy dùng `/hungthu xem` hoặc `/hungthu tancong`.",
            )
            return
        if not await record_and_gate_captcha(inter, self.bot, ephemeral=True):
            return

        lock = get_pve_user_lock(inter.guild.id, inter.author.id)
        async with lock:
            try:
                res = await asyncio.to_thread(
                    self.pve_db.attack_raid_boss,
                    inter.guild.id,
                    inter.author.id,
                    raid_id=resolved_rid,
                    player_name=inter.author.display_name,
                )
            except EconomyError as exc:
                await send_error(inter, str(exc))
                return

        raid = res["raid"]
        kill_note = (
            "\n**[ĐÒN KẾT LIỄU]** Bạn đã chém nhát cuối cùng hạ gục Hung Thú!"
            if res["killing_blow"]
            else ""
        )
        log_preview = "\n".join(f"• {lg}" for lg in res["logs"][-4:])

        ephemeral_embed = success_embed(
            f"Xuất Chiến Hung Thú ({res['turns_fought']} lượt)",
            f"Sát thương ghi nhận: **{res['recorded_damage']:,}** *(tích lũy: **{res['cumulative_damage']:,}**)*\n"
            f"Sinh Lực Hung Thú còn: **{raid['hp']:,} / {raid['max_hp']:,}** • Vé còn: **{res['tickets_left']}**{kill_note}\n\n"
            f"{log_preview}",
            requester=inter.author,
        )
        if inter.response.is_done():
            await inter.followup.send(embed=ephemeral_embed, ephemeral=True)
        else:
            await inter.response.send_message(embed=ephemeral_embed, ephemeral=True)

        if res["killing_blow"]:
            await self._settle_and_announce(raid["id"], inter.guild.id)
        else:
            await self._maybe_refresh_public_raid_message(
                inter.guild, raid, force=False
            )

    async def handle_buy_ticket(
        self,
        inter: Any,
        raid_id: int | None = None,
        *,
        from_button: bool | None = None,
    ) -> None:
        if not await ensure_pve_access(inter):
            return
        resolved_rid, valid = await self._resolve_button_raid_id(
            inter, raid_id, from_button=from_button
        )
        if not valid:
            await send_error(
                inter,
                "Nút bấm này không xác thực được kỳ Hung Thú tương ứng. Hãy dùng `/hungthu xem` hoặc `/hungthu muave`.",
            )
            return
        lock = get_pve_user_lock(inter.guild.id, inter.author.id)
        async with lock:
            try:
                res = await asyncio.to_thread(
                    self.pve_db.buy_extra_raid_ticket,
                    inter.guild.id,
                    inter.author.id,
                    resolved_rid,
                )
            except EconomyError as exc:
                await send_error(inter, str(exc))
                return

        embed = success_embed(
            "Đã Mua Thêm Vé Hung Thú",
            f"Chi phí: **{fmt_coins(res['price'])}** *(đã mua thêm {res['tickets_bought']}/2)*.\n"
            f"Vé hiện có: **{res['tickets_left']}** • Ví còn: **{fmt_coins(res['balance_after'])}**.",
            requester=inter.author,
        )
        if inter.response.is_done():
            await inter.followup.send(embed=embed, ephemeral=True)
        else:
            await inter.response.send_message(embed=embed, ephemeral=True)

    async def _run_hungthu(self, inter: disnake.ApplicationCommandInteraction):
        if not await ensure_pve_access(inter, check_jail=False):
            return
        overview = await asyncio.to_thread(
            self.pve_db.get_current_raid_overview, inter.guild.id, inter.author.id
        )
        if overview is None:
            raw_spawn_h = config.get_nested("PVE_CONFIG.raid_spawn_hour", 12)
            spawn_h = 12 if raw_spawn_h is None else int(raw_spawn_h)
            ch_id = int(config.get_nested("PVE_CONFIG.raid_channel_id", 0) or 0)
            ch_txt = (
                f"tại <#{ch_id}>"
                if ch_id > 0
                else "*(Admin chưa cấu hình kênh Hung Thú — dùng `/pve admin setchannel`)*"
            )
            await inter.response.send_message(
                embed=info_embed(
                    "Hung Thú Giáng Thế",
                    f"Hiện chưa có Hung Thú nào giáng thế.\nHung Thú xuất hiện hằng ngày lúc **{spawn_h:02d}:00 giờ VN** {ch_txt}.",
                    requester=inter.author,
                )
            )
            return

        raid = overview["raid"]
        embed = await build_raid_public_embed(
            self.bot, inter.guild, overview, requester=inter.author
        )
        active = (
            raid["status"] == "active"
            and int(raid["hp"]) > 0
            and int(raid["ends_at"]) > int(time.time())
        )
        view = (
            RaidPersonalView(self, int(raid["id"])) if active else disnake.utils.MISSING
        )
        await inter.response.send_message(embed=embed, view=view)

    @commands.slash_command(
        name="hungthu",
        description="Hung Thú Giáng Thế (World Boss server): xem, tấn công, mua vé, thống kê",
    )
    async def hungthu(self, inter: disnake.ApplicationCommandInteraction):
        pass

    @hungthu.sub_command(
        name="xem",
        description="Xem bảng Hung Thú Giáng Thế hiện tại và bảng xếp hạng Cống Hiến",
    )
    async def hungthu_xem(self, inter: disnake.ApplicationCommandInteraction):
        await self._run_hungthu(inter)

    @hungthu.sub_command(
        name="tancong",
        description="Xuất chiến tấn công Hung Thú đang hoạt động (tốn 1 vé)",
    )
    async def hungthu_tancong(self, inter: disnake.ApplicationCommandInteraction):
        await self.handle_attack(inter, None, from_button=False)

    @hungthu.sub_command(
        name="muave",
        description="Mua thêm +1 vé tấn công Hung Thú bằng Shiina Coin (tối đa 2 vé/kỳ)",
    )
    async def hungthu_muave(self, inter: disnake.ApplicationCommandInteraction):
        await self.handle_buy_ticket(inter, None, from_button=False)

    @hungthu.sub_command(
        name="thongke",
        description="Xem sát thương đóng góp cá nhân và số vé còn lại của kỳ Hung Thú hiện tại",
    )
    async def hungthu_thongke(self, inter: disnake.ApplicationCommandInteraction):
        if not await ensure_pve_access(inter, check_jail=False):
            return
        await self.handle_my_stats(inter, None, from_button=False)


def setup(bot: commands.Bot):
    bot.add_cog(PveRaid(bot))
