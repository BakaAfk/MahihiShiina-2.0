"""Dịch vụ Săn Yêu tự động (`/pve sanyeu`), mở tầng Trấn Yêu Tháp và kích hoạt Kỳ Ngộ."""

from __future__ import annotations

import asyncio
from typing import Any

import disnake
from disnake.ext import commands

import config
from pve.data import get_game_data
from pve.items import format_item_label
from pve.world import get_floor_info
from utils.audit_logger import emit_log
from utils.economy_db import EconomyError, fmt_coins
from utils.pve_db import get_pve_db
from utils.pve_ui import (
    ensure_pve_access,
    format_auto_equip_drop_tag,
    get_pve_user_lock,
    record_and_gate_captcha,
)
from utils.ui import Theme, make_embed, send_error, warning_embed


def _build_hunt_result_embed(
    author: disnake.abc.User,
    res: dict[str, Any],
) -> disnake.Embed:
    f_info = get_floor_info(res["floor"])
    runs = res["runs_executed"]
    wins = res["wins"]

    raw_refund = res.get("refund_pct")
    if raw_refund is None:
        raw_cfg = config.get_nested("PVE_CONFIG.loss_stamina_refund_pct", 50)
        refund_pct = 50 if raw_cfg is None else int(raw_cfg)
    else:
        refund_pct = int(raw_refund)
    loss_txt = (
        f"**Thất bại** (hoàn {refund_pct}% Linh Lực)"
        if refund_pct > 0
        else "**Thất bại** (không hoàn Linh Lực)"
    )

    enc_lines: list[str] = []
    for enc in res["encounters"]:
        status_txt = f"{enc['turns']} lượt" if enc["won"] else loss_txt
        bonus_txt = " *(thưởng ×3)*" if (enc["is_elite"] and enc["won"]) else ""
        enc_lines.append(f"• **{enc['monster_name']}** — {status_txt}{bonus_txt}")

    reward_parts = [
        f"**+{res['tuvi_gained']:,} Tu Vi**",
        f"**+{fmt_coins(res['sc_gained'])}**",
    ]
    if "daily_hunt_wins" in res:
        reward_parts.append(f"{res['daily_hunt_wins']} trận thắng hôm nay")
    if res["stones_gained"] > 0:
        reward_parts.append(f"**+{res['stones_gained']} Huyền Thiết**")

    drop_lines: list[str] = []
    for it in res["kept_items"]:
        auto_tag = format_auto_equip_drop_tag(it)
        drop_lines.append(
            f"• {format_item_label(it, include_short_id=True)} *(iLv {it['ilv']})*{auto_tag}"
        )
    for it, dust, reason in res["auto_dismantled"]:
        why = "kho đầy" if reason == "inventory_full" else "tự Luyện Hóa"
        drop_lines.append(f"• {format_item_label(it)} → {why} (**+{dust} Linh Trần**)")

    unlock_note = ""
    if res["unlocked_next_floor"]:
        unlock_note = f"\n\n**[Phá Tầng]** Bạn đã mở khóa **Tầng {res['new_tower_floor']}** của Trấn Yêu Tháp!"
    elif res["boss_gate_pending"]:
        unlock_note = f"\n\n**[Cổng Yêu Vương]** Dùng `/pve khieuchien tang:{res['floor']}` hạ boss tầng {res['floor']} để mở tầng tiếp theo!"

    header = (
        f"Thắng **{wins}/{runs}** • Sinh Lực còn **{res['last_hp_pct']:.0f}%** • "
        f"Linh Lực **−{res['stamina_spent']}** *(còn {res['stamina_after']})*\n\n"
        + "\n".join(enc_lines)
        + unlock_note
    )

    embed = make_embed(
        title=f"Săn Yêu — {f_info['zone_name']}, Tầng {res['floor']} (x{runs})",
        description=header,
        color=Theme.GAME if wins > 0 else Theme.WARNING,
        footer=f"Ví: {fmt_coins(res['balance_after'])} • Cấp chiến đấu: {res['level_after']} • Kỳ Ngộ có thể xuất hiện khi săn",
        requester=author,
    )
    embed.add_field(name="Thu hoạch", value=" • ".join(reward_parts), inline=False)
    if drop_lines:
        embed.add_field(
            name="Pháp Bảo rơi ra", value="\n".join(drop_lines[:10]), inline=False
        )

    spawned_raid = res.get("spawned_raid")
    if spawned_raid:
        gd = get_game_data()
        bcfg = gd.raid_bosses.get(spawned_raid["boss_id"], {})
        b_name = bcfg.get("name", spawned_raid["boss_id"])
        ch_id = res.get("spawned_raid_channel_id") or spawned_raid.get("channel_id")
        ch_txt = f" tại <#{ch_id}>" if ch_id else ""
        embed.add_field(
            name="Dị Tượng — Hung Thú Giáng Thế!",
            value=(
                f"Khí tức Săn Yêu của bạn đã đánh thức **{b_name} (Cấp {spawned_raid['level']})**{ch_txt}!\n"
                "Dùng `/hungthu xem` hoặc bấm nút tại kênh Hung Thú để cùng toàn server tiêu diệt."
            ),
            inline=False,
        )
    return embed


class HuntAgainView(disnake.ui.View):
    """Nút săn tiếp nhanh cùng tầng & số lượt."""

    def __init__(
        self,
        cog: PveHunt,
        guild_id: int,
        author: disnake.abc.User,
        floor: int,
        runs: int,
    ):
        super().__init__(timeout=90.0)
        self.cog = cog
        self.guild_id = guild_id
        self.author = author
        self.floor = floor
        self.runs = runs
        self.again_btn.label = f"Săn tiếp x{runs} (Tầng {floor})"

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.author.id:
            await interaction.response.send_message(
                embed=warning_embed(
                    "Không phải của bạn",
                    "Hãy tự gõ `/pve sanyeu` để Săn Yêu.",
                    use_now=False,
                ),
                ephemeral=True,
            )
            return False
        return True

    @disnake.ui.button(label="Săn tiếp", style=disnake.ButtonStyle.primary)
    async def again_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        await self.cog._execute_hunt_interaction(interaction, self.floor, self.runs)


class PveHunt(commands.Cog):
    """Săn Yêu tự động trong Trấn Yêu Tháp (gọi qua `/pve sanyeu`)."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.pve_db = get_pve_db()

    async def _execute_hunt_interaction(
        self,
        inter: Any,
        tang: int | None,
        so_lan: int,
    ) -> None:
        if not await ensure_pve_access(inter):
            return
        if not await record_and_gate_captcha(inter, self.bot, is_hunt=True):
            return

        lock = get_pve_user_lock(inter.guild.id, inter.author.id)
        async with lock:
            try:
                res = await asyncio.to_thread(
                    self.pve_db.execute_hunt_batch,
                    inter.guild.id,
                    inter.author.id,
                    floor=tang,
                    runs=so_lan,
                    player_name=inter.author.display_name,
                    raid_channel_id=getattr(inter.channel, "id", None),
                )
            except EconomyError as exc:
                await send_error(inter, str(exc))
                return

        spawned_raid = res.get("spawned_raid")
        raid_target_ch = None
        if spawned_raid is not None:
            cfg_ch_id = int(config.get_nested("PVE_CONFIG.raid_channel_id", 0) or 0)
            if cfg_ch_id > 0:
                raid_target_ch = (
                    inter.guild.get_channel(cfg_ch_id) if inter.guild else None
                ) or self.bot.get_channel(cfg_ch_id)
            if raid_target_ch is None:
                raid_target_ch = inter.channel
            if raid_target_ch is not None:
                res["spawned_raid_channel_id"] = getattr(raid_target_ch, "id", None)

        next_floor = (
            res["new_tower_floor"]
            if (tang is None and res["unlocked_next_floor"])
            else res["floor"]
        )
        view = HuntAgainView(self, inter.guild.id, inter.author, next_floor, so_lan)
        embed = _build_hunt_result_embed(inter.author, res)

        if inter.response.is_done():
            await inter.followup.send(embed=embed, view=view)
        else:
            await inter.response.send_message(embed=embed, view=view)

        if spawned_raid is not None and raid_target_ch is not None:
            raid_cog = self.bot.get_cog("PveRaid")
            if raid_cog is None:
                from cogs.PvE.raid import PveRaid

                raid_cog = PveRaid(self.bot)
                raid_cog.pve_db = self.pve_db
            await raid_cog.announce_spawned_raid(
                inter.guild,
                raid_target_ch,
                spawned_raid["id"],
                triggered_by=inter.author,
            )
            gd = get_game_data()
            bcfg = gd.raid_bosses.get(spawned_raid["boss_id"], {})
            await emit_log(
                self.bot,
                guild_id=inter.guild.id,
                category="economy",
                action="pve_hunt_spawn_raid",
                actor=inter.author,
                channel=raid_target_ch,
                title="Triệu Hồi Hung Thú Khi Săn Yêu!",
                summary=(
                    f"{inter.author.display_name} đã kích hoạt tỉ lệ hiếm khi Săn Yêu ở Tầng {res['floor']}, "
                    f"triệu hồi **{bcfg.get('name', spawned_raid['boss_id'])} (Cấp {spawned_raid['level']})**!"
                ),
                details={
                    "raid_id": spawned_raid["id"],
                    "boss_id": spawned_raid["boss_id"],
                    "level": spawned_raid["level"],
                    "channel_id": getattr(raid_target_ch, "id", None),
                },
            )

        # Log nếu rơi Pháp Bảo Đỏ và thử kích hoạt Kỳ Ngộ cho mỗi lượt săn thắng
        for it in res["kept_items"]:
            if it.get("rarity") == "do":
                await emit_log(
                    self.bot,
                    guild_id=inter.guild.id,
                    category="economy",
                    action="pve_mythic_drop",
                    actor=inter.author,
                    channel=inter.channel,
                    title="Thiên Đạo Pháp Bảo Giáng Thế!",
                    summary=f"{inter.author.display_name} đã nhặt được {format_item_label(it)} khi Săn Yêu ở Tầng {res['floor']}!",
                )

        cult_cog = self.bot.get_cog("CultivationCommands")
        if (
            cult_cog is not None
            and hasattr(cult_cog, "maybe_trigger_ky_ngo")
            and res["wins"] > 0
        ):
            for _ in range(res["wins"]):
                spawned = await cult_cog.maybe_trigger_ky_ngo(
                    inter.channel,
                    inter.guild.id,
                    inter.author,
                    source="hunt",
                )
                if spawned:
                    break


def setup(bot: commands.Bot):
    bot.add_cog(PveHunt(bot))
