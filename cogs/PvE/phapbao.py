"""Nhóm lệnh `/phapbao`: Kho, Xem, Mặc, Tháo, Khóa, Cường Hóa, Tẩy Luyện, Kế Thừa, Luyện Hóa, Hoán Hình & Mở rộng kho."""

from __future__ import annotations

import asyncio
from typing import Any

import disnake
from disnake.ext import commands

import config
from pve.data import get_game_data
from pve.forge import ForgeError, hoanhinh_cost, inventory_expansion_cost, preview_enhance, reroll_cost, transfer_cost
from pve.items import compute_item_main_stats, format_item_label
from utils.audit_logger import emit_log
from utils.economy_db import EconomyError, fmt_coins
from utils.pve_db import get_pve_db
from utils.pve_ui import (
    STAT_LABELS,
    autocomplete_user_items,
    ensure_pve_access,
    format_item_detail_embed,
    get_pve_user_lock,
    record_and_gate_captcha,
)
from utils.ui import (
    EmbedPaginatorView,
    Theme,
    chunk_items,
    disable_all_buttons,
    info_embed,
    make_embed,
    send_error,
    success_embed,
    warning_embed,
)

SLOT_CHOICES: dict[str, str] = {
    "Vũ Khí Chính": "weapon",
    "Vũ Khí Phụ": "offhand",
    "Mũ": "helmet",
    "Quần Áo": "armor",
    "Giày": "boots",
    "Nhẫn": "ring",
    "Dây Chuyền": "necklace",
}

RARITY_CHOICES: dict[str, str] = {
    "⬜ Phàm": "pham",
    "🟩 Lục": "luc",
    "🟦 Lam": "lam",
    "🟪 Tím": "tim",
    "🟧 Cam": "cam",
    "🟥 Đỏ": "do",
}

DISMANTLE_RARITY_CHOICES: dict[str, str] = {
    "⬜ Phàm": "pham",
    "🟩 Từ Lục trở xuống": "luc",
    "🟦 Từ Lam trở xuống": "lam",
    "🟪 Từ Tím trở xuống (bỏ qua Set)": "tim",
}


class EnhanceConfirmView(disnake.ui.View):
    """Bảng xác nhận & đập Cường Hóa liên tiếp trên cùng 1 Embed."""

    def __init__(
        self,
        bot: commands.Bot,
        guild_id: int,
        author: disnake.abc.User,
        item_id: str,
        use_thien_cong_phu: bool,
        use_ho_phu: bool,
    ):
        super().__init__(timeout=90.0)
        self.bot = bot
        self.guild_id = guild_id
        self.author = author
        self.item_id = item_id
        self.use_thien_cong_phu = use_thien_cong_phu
        self.use_ho_phu = use_ho_phu

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.author.id:
            await interaction.response.send_message(
                embed=warning_embed("Không phải Lò Rèn của bạn", "Hãy tự chạy `/phapbao cuonghoa`.", use_now=False),
                ephemeral=True,
            )
            return False
        return True

    def build_preview_embed(self, item: dict[str, Any], char_state: dict[str, Any], note: str | None = None) -> disnake.Embed:
        # Không giữ trạng thái Hộ Phù khi mục tiêu cường hóa dưới +13 (chưa có nguy cơ tụt cấp)
        if int(item.get("enhance", 0)) + 1 < 13:
            self.use_ho_phu = False
        try:
            raw_mult = config.get_nested("PVE_CONFIG.forge_cost_multiplier", 1.0)
            cost_mult = 1.0 if raw_mult is None else float(raw_mult)
            prev = preview_enhance(
                item,
                use_thien_cong_phu=self.use_thien_cong_phu,
                use_ho_phu=self.use_ho_phu,
                cost_mult=cost_mult,
            )
        except ForgeError as exc:
            disable_all_buttons(self)
            return info_embed(
                f"Cường Hóa — {format_item_label(item)}",
                (f"{note}\n\n" if note else "") + str(exc),
                requester=self.author,
            )

        pity_txt = f" + Thiên Công Tích Lũy **{prev.pity_bonus:.1f}%**" if prev.pity_bonus > 0 else ""
        talis_txt = f" + Thiên Công Phù **{prev.talisman_bonus:.0f}%**" if prev.talisman_bonus > 0 else ""
        fail_txt = (
            "**Tụt 1 cấp** (gắn Hộ Phù để bảo vệ)"
            if prev.can_downgrade
            else ("Giữ nguyên cấp *(đã gắn Hộ Phù)*" if (prev.target_level >= 13 and self.use_ho_phu) else f"Giữ nguyên +{prev.current_level}")
        )

        lines = []
        if note:
            lines.append(note + "\n")
        lines.extend(
            [
                f"Mục tiêu: **+{prev.current_level} → +{prev.target_level}** *(tối đa +{prev.max_enhance})*",
                f"Tỉ lệ thành công: **{prev.base_rate:.0f}%**{pity_txt}{talis_txt} = **{prev.effective_rate:.1f}%**",
                f"Chi phí: **{fmt_coins(prev.sc_cost)}** • **{prev.stone_cost} Huyền Thiết**",
                f"Hiện có: **{fmt_coins(char_state['wallet_balance'])}** • **{char_state['huyen_thiet']:,} Huyền Thiết** • Thiên Công Phù `{char_state['shop_thien_cong_phu']}` • Hộ Phù `{char_state['ho_phu']}`",
                f"Khi thất bại: {fail_txt}",
            ]
        )

        self.toggle_tcp_btn.label = f"Thiên Công Phù: {'BẬT' if self.use_thien_cong_phu else 'TẮT'}"
        self.toggle_hp_btn.label = f"Hộ Phù: {'BẬT' if self.use_ho_phu else 'TẮT'}"
        self.toggle_hp_btn.disabled = prev.target_level < 13

        return make_embed(
            title=f"Cường Hóa — {format_item_label(item, include_short_id=True)}",
            description="\n".join(lines),
            color=Theme.GOLD,
            requester=self.author,
        )

    @disnake.ui.button(label="Đập Cường Hóa", style=disnake.ButtonStyle.success)
    async def confirm_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        pve_db = get_pve_db()
        lock = get_pve_user_lock(self.guild_id, self.author.id)
        async with lock:
            try:
                res = await asyncio.to_thread(
                    pve_db.enhance_item,
                    self.guild_id,
                    self.author.id,
                    self.item_id,
                    use_thien_cong_phu=self.use_thien_cong_phu,
                    use_ho_phu=self.use_ho_phu,
                )
                char_state = await asyncio.to_thread(pve_db.get_character_state, self.guild_id, self.author.id)
            except (EconomyError, ForgeError) as exc:
                await interaction.response.send_message(embed=warning_embed("Không thể Cường Hóa", str(exc)), ephemeral=True)
                return

        out = res["outcome"]
        # Sau mỗi lần đập tự tắt bùa 1 lần để tránh tốn nhầm lần sau
        self.use_thien_cong_phu = False
        self.use_ho_phu = False

        if out.success:
            note = f"**Thành công!** Pháp Bảo thăng lên **+{out.new_level}**."
        elif out.ho_phu_saved:
            note = f"**Thất bại** (tỉ lệ {out.effective_rate:.1f}%), nhưng **Hộ Phù** đã giữ nguyên **+{out.new_level}**!"
        elif out.downgraded:
            note = f"**Thất bại!** Pháp Bảo bị tụt về **+{out.new_level}**."
        else:
            note = f"**Thất bại!** Giữ nguyên **+{out.new_level}** (đã tích lũy Thiên Công cho lần đập kế)."

        embed = self.build_preview_embed(out.item, char_state, note=note)
        await interaction.response.edit_message(embed=embed, view=self)

        # Gửi Audit Log sau khi đã phản hồi Interaction để tránh quá hạn 3 giây (404 Unknown Interaction)
        if out.success and out.new_level >= 13:
            await emit_log(
                self.bot,
                guild_id=self.guild_id,
                category="economy",
                action="pve_enhance_high",
                actor=self.author,
                channel=interaction.channel,
                title=f"Thần Binh Xuất Thế (+{out.new_level})!",
                summary=f"{self.author.display_name} đã Cường Hóa thành công {format_item_label(out.item)} lên **+{out.new_level}**!",
            )

    @disnake.ui.button(label="Thiên Công Phù: TẮT", style=disnake.ButtonStyle.secondary)
    async def toggle_tcp_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        self.use_thien_cong_phu = not self.use_thien_cong_phu
        pve_db = get_pve_db()
        try:
            item = await asyncio.to_thread(pve_db.get_item, self.guild_id, self.author.id, self.item_id)
            char_state = await asyncio.to_thread(pve_db.get_character_state, self.guild_id, self.author.id)
        except EconomyError as exc:
            disable_all_buttons(self)
            await interaction.response.edit_message(view=self)
            await interaction.followup.send(embed=warning_embed("Pháp Bảo không còn khả dụng", str(exc)), ephemeral=True)
            self.stop()
            return
        await interaction.response.edit_message(embed=self.build_preview_embed(item, char_state), view=self)

    @disnake.ui.button(label="Hộ Phù: TẮT", style=disnake.ButtonStyle.secondary)
    async def toggle_hp_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        self.use_ho_phu = not self.use_ho_phu
        pve_db = get_pve_db()
        try:
            item = await asyncio.to_thread(pve_db.get_item, self.guild_id, self.author.id, self.item_id)
            char_state = await asyncio.to_thread(pve_db.get_character_state, self.guild_id, self.author.id)
        except EconomyError as exc:
            disable_all_buttons(self)
            await interaction.response.edit_message(view=self)
            await interaction.followup.send(embed=warning_embed("Pháp Bảo không còn khả dụng", str(exc)), ephemeral=True)
            self.stop()
            return
        await interaction.response.edit_message(embed=self.build_preview_embed(item, char_state), view=self)

    @disnake.ui.button(label="Đóng", style=disnake.ButtonStyle.danger)
    async def close_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        disable_all_buttons(self)
        await interaction.response.edit_message(view=self)
        self.stop()


class DismantleConfirmView(disnake.ui.View):
    """Xác nhận Luyện Hóa Pháp Bảo đơn hoặc hàng loạt."""

    def __init__(
        self,
        guild_id: int,
        author: disnake.abc.User,
        *,
        item_id: str | None = None,
        max_rarity: str | None = None,
    ):
        super().__init__(timeout=60.0)
        self.guild_id = guild_id
        self.author = author
        self.item_id = item_id
        self.max_rarity = max_rarity

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.author.id:
            await interaction.response.send_message(
                embed=warning_embed("Không phải của bạn", "Chỉ chủ kho mới xác nhận Luyện Hóa được.", use_now=False),
                ephemeral=True,
            )
            return False
        return True

    @disnake.ui.button(label="Xác nhận Luyện Hóa", style=disnake.ButtonStyle.danger)
    async def confirm_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        pve_db = get_pve_db()
        lock = get_pve_user_lock(self.guild_id, self.author.id)
        async with lock:
            try:
                res = await asyncio.to_thread(
                    pve_db.dismantle_items,
                    self.guild_id,
                    self.author.id,
                    item_id_or_prefix=self.item_id,
                    max_rarity=self.max_rarity,
                )
            except EconomyError as exc:
                await interaction.response.send_message(embed=warning_embed("Không thể Luyện Hóa", str(exc)), ephemeral=True)
                return

        disable_all_buttons(self)
        stone_note = f" • Hoàn **+{res['stones_refunded']:,} Huyền Thiết**" if res["stones_refunded"] > 0 else ""
        embed = success_embed(
            "Luyện Hóa Thành Công",
            f"Đã Luyện Hóa **{res['count']} Pháp Bảo** → Nhận **+{res['dust_gained']:,} Linh Trần**{stone_note}.\n"
            f"Linh Trần hiện có: **{res['linh_tran_after']:,}** • Huyền Thiết: **{res['huyen_thiet_after']:,}**.",
            requester=self.author,
        )
        await interaction.response.edit_message(embed=embed, view=self)
        self.stop()

    @disnake.ui.button(label="Hủy", style=disnake.ButtonStyle.secondary)
    async def cancel_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        disable_all_buttons(self)
        await interaction.response.edit_message(
            embed=info_embed("Đã hủy Luyện Hóa", "Pháp Bảo trong kho của bạn vẫn được giữ nguyên."),
            view=self,
        )
        self.stop()


async def _ac_all_items(inter: disnake.ApplicationCommandInteraction, user_input: str) -> dict[str, str]:
    return await autocomplete_user_items(inter, user_input)


async def _ac_unequipped_items(inter: disnake.ApplicationCommandInteraction, user_input: str) -> dict[str, str]:
    return await autocomplete_user_items(inter, user_input, only_unequipped=True)


async def _ac_weapon_offhand_items(inter: disnake.ApplicationCommandInteraction, user_input: str) -> dict[str, str]:
    return await autocomplete_user_items(inter, user_input, allowed_slots={"weapon", "offhand"})


async def _ac_hoanhinh_types(inter: disnake.ApplicationCommandInteraction, user_input: str) -> dict[str, str]:
    gd = get_game_data()
    q = (user_input or "").strip().lower()
    out: dict[str, str] = {}
    for wid, w in gd.weapons.items():
        two_note = " (Song Thủ)" if w.get("two_handed") else ""
        label = f"[Vũ Khí Chính] {w['name']}{two_note}"
        if not q or q in wid or q in label.lower():
            out[label] = wid
    for oid, o in gd.offhands.items():
        label = f"[Vũ Khí Phụ] {o['name']}"
        if not q or q in oid or q in label.lower():
            out[label] = oid
    return dict(list(out.items())[:25])


class PvePhapBao(commands.Cog):
    """Quản lý kho Pháp Bảo và Lò Rèn (`/phapbao`)."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.pve_db = get_pve_db()

    @commands.slash_command(name="phapbao", description="Kho Pháp Bảo, trang bị và Lò Rèn Trấn Yêu Tháp")
    async def phapbao(self, inter: disnake.ApplicationCommandInteraction):
        pass

    @phapbao.sub_command(name="kho", description="Xem danh sách Pháp Bảo đang sở hữu trong kho")
    async def kho(
        self,
        inter: disnake.ApplicationCommandInteraction,
        o: str = commands.Param(default=None, choices=SLOT_CHOICES, description="Lọc theo vị trí trang bị"),
        pham: str = commands.Param(default=None, choices=RARITY_CHOICES, description="Lọc theo phẩm màu"),
    ):
        if not await ensure_pve_access(inter, check_jail=False):
            return
        char_state = await asyncio.to_thread(self.pve_db.get_character_state, inter.guild.id, inter.author.id)
        items = await asyncio.to_thread(self.pve_db.list_items, inter.guild.id, inter.author.id, slot=o, rarity=pham)
        gd = get_game_data()

        if not items:
            await inter.response.send_message(
                embed=info_embed(
                    f"Kho Pháp Bảo — {inter.author.display_name}",
                    "Không có Pháp Bảo nào khớp bộ lọc hiện tại. Hãy đi `/pve sanyeu` hoặc `/pve khieuchien` để thu thập!",
                    requester=inter.author,
                )
            )
            return

        pages_raw = chunk_items(items, 10)
        embeds: list[disnake.Embed] = []
        for p_idx, chunk in enumerate(pages_raw, start=1):
            lines: list[str] = []
            for it in chunk:
                slot_name = gd.slots[it["slot"]]["name"]
                eq_badge = "**[Đang mặc]** " if it["equipped"] else ""
                mains = compute_item_main_stats(it, school_id=char_state["school_id"], apply_weapon_bonuses=True)
                m_txt = ", ".join(
                    f"{STAT_LABELS.get(k, k)} {v:.1f}%" if k in ("crit", "cdmg") else f"{STAT_LABELS.get(k, k)} {round(v)}"
                    for k, v in mains.items()
                )
                lines.append(
                    f"• {eq_badge}{format_item_label(it, include_short_id=True)} — `{slot_name}` • iLv {it['ilv']} • {m_txt}"
                )
            embeds.append(
                make_embed(
                    title=f"Kho Pháp Bảo — {inter.author.display_name} ({char_state['inv_count']}/{char_state['inv_cap']})",
                    description="\n".join(lines),
                    color=Theme.PRIMARY,
                    footer=f"Trang {p_idx}/{len(pages_raw)} • Linh Trần: {char_state['linh_tran']:,} • Huyền Thiết: {char_state['huyen_thiet']:,}",
                    requester=inter.author,
                )
            )

        if len(embeds) == 1:
            await inter.response.send_message(embed=embeds[0])
        else:
            view = EmbedPaginatorView(embeds, author_id=inter.author.id)
            await inter.response.send_message(embed=embeds[0], view=view)

    @phapbao.sub_command(name="xem", description="Xem thông tin chi tiết, dòng Affix và kỹ năng của 1 Pháp Bảo")
    async def xem(
        self,
        inter: disnake.ApplicationCommandInteraction,
        id: str = commands.Param(autocomplete=_ac_all_items, description="Mã ID ngắn (6 ký tự) của Pháp Bảo"),
    ):
        if not await ensure_pve_access(inter, check_jail=False):
            return
        try:
            char_state = await asyncio.to_thread(self.pve_db.get_character_state, inter.guild.id, inter.author.id)
            item = await asyncio.to_thread(self.pve_db.get_item, inter.guild.id, inter.author.id, id)
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return

        embed = format_item_detail_embed(item, school_id=char_state["school_id"], requester=inter.author)
        await inter.response.send_message(embed=embed)

    @phapbao.sub_command(name="mac", description="Trang bị Pháp Bảo lên người (vũ khí Song Thủ tự tháo Phụ Khí)")
    async def mac(
        self,
        inter: disnake.ApplicationCommandInteraction,
        id: str = commands.Param(autocomplete=_ac_unequipped_items, description="Mã ID ngắn của Pháp Bảo cần mặc"),
    ):
        if not await ensure_pve_access(inter):
            return
        lock = get_pve_user_lock(inter.guild.id, inter.author.id)
        async with lock:
            try:
                res = await asyncio.to_thread(self.pve_db.equip_item, inter.guild.id, inter.author.id, id)
            except EconomyError as exc:
                await send_error(inter, str(exc))
                return

        it = res["equipped_item"]
        off_un = res["unequipped_offhand"]
        stats = res["stats"]
        extra = ""
        if off_un is not None:
            extra = f"\nLưu ý: Vũ khí **Song Thủ** đã tự động tháo Phụ Khí {format_item_label(off_un, include_short_id=True)} về kho."
        await inter.response.send_message(
            embed=success_embed(
                "Đã Trang Bị Pháp Bảo",
                f"Đã mặc {format_item_label(it, include_short_id=True)}!\n"
                f"Chiến Lực hiện tại: **{stats.combat_power:,}** (SL **{stats.hp:,}** • Công **{stats.atk:,}** • Thủ **{stats.def_:,}** • Tốc **{stats.spd}**).{extra}",
                requester=inter.author,
            )
        )

    @phapbao.sub_command(name="thao", description="Tháo Pháp Bảo ở một vị trí trang bị về kho")
    async def thao(
        self,
        inter: disnake.ApplicationCommandInteraction,
        o: str = commands.Param(choices=SLOT_CHOICES, description="Vị trí trang bị muốn tháo"),
    ):
        if not await ensure_pve_access(inter):
            return
        lock = get_pve_user_lock(inter.guild.id, inter.author.id)
        async with lock:
            try:
                res = await asyncio.to_thread(self.pve_db.unequip_slot, inter.guild.id, inter.author.id, o)
            except EconomyError as exc:
                await send_error(inter, str(exc))
                return

        it = res["unequipped_item"]
        await inter.response.send_message(
            embed=success_embed(
                "Đã Tháo Pháp Bảo",
                f"Đã cất {format_item_label(it, include_short_id=True)} vào kho. Chiến Lực: **{res['stats'].combat_power:,}**.",
                requester=inter.author,
            )
        )

    @phapbao.sub_command(name="khoa", description="Khóa hoặc mở khóa Pháp Bảo để tránh Luyện Hóa nhầm")
    async def khoa(
        self,
        inter: disnake.ApplicationCommandInteraction,
        id: str = commands.Param(autocomplete=_ac_all_items, description="Mã ID ngắn của Pháp Bảo"),
    ):
        if not await ensure_pve_access(inter):
            return
        lock = get_pve_user_lock(inter.guild.id, inter.author.id)
        async with lock:
            try:
                item = await asyncio.to_thread(self.pve_db.toggle_lock_item, inter.guild.id, inter.author.id, id)
            except EconomyError as exc:
                await send_error(inter, str(exc))
                return

        state_txt = "**Đã khóa** bảo vệ" if item["locked"] else "**Đã mở khóa**"
        await inter.response.send_message(
            embed=success_embed("Cập nhật khóa Pháp Bảo", f"{format_item_label(item, include_short_id=True)} → {state_txt}.", requester=inter.author)
        )

    @phapbao.sub_command(name="cuonghoa", description="Mở Lò Rèn Cường Hóa Pháp Bảo (+1 đến +15, có Thiên Công Tích Lũy)")
    async def cuonghoa(
        self,
        inter: disnake.ApplicationCommandInteraction,
        id: str = commands.Param(autocomplete=_ac_all_items, description="Mã ID ngắn của Pháp Bảo cần Cường Hóa"),
        thien_cong_phu: bool = commands.Param(default=False, description="Gắn sẵn Thiên Công Phù (+5% tỉ lệ)"),
        ho_phu: bool = commands.Param(default=False, description="Gắn sẵn Hộ Phù (chống tụt cấp từ +13)"),
    ):
        if not await ensure_pve_access(inter):
            return
        if not await record_and_gate_captcha(inter, self.bot):
            return
        try:
            item = await asyncio.to_thread(self.pve_db.get_item, inter.guild.id, inter.author.id, id)
            char_state = await asyncio.to_thread(self.pve_db.get_character_state, inter.guild.id, inter.author.id)
            raw_mult = config.get_nested("PVE_CONFIG.forge_cost_multiplier", 1.0)
            cost_mult = 1.0 if raw_mult is None else float(raw_mult)
            preview_enhance(item, use_thien_cong_phu=thien_cong_phu, use_ho_phu=ho_phu, cost_mult=cost_mult)
        except (EconomyError, ForgeError) as exc:
            await send_error(inter, str(exc))
            return

        view = EnhanceConfirmView(self.bot, inter.guild.id, inter.author, item["id"], thien_cong_phu, ho_phu)
        embed = view.build_preview_embed(item, char_state)
        if inter.response.is_done():
            await inter.followup.send(embed=embed, view=view)
        else:
            await inter.response.send_message(embed=embed, view=view)

    @phapbao.sub_command(name="tayluyen", description="Mài Giũa (đổi giá trị) hoặc Tẩy Luyện (đổi loại + giá trị) 1 dòng Affix")
    async def tayluyen(
        self,
        inter: disnake.ApplicationCommandInteraction,
        id: str = commands.Param(autocomplete=_ac_all_items, description="Mã ID ngắn của Pháp Bảo"),
        dong: int = commands.Param(ge=1, le=4, description="Số thứ tự dòng chỉ số cần tẩy (1..4)"),
        kieu: str = commands.Param(
            choices={"Mài Giũa (giữ loại, roll lại số)": "mai_giua", "Tẩy Luyện (đổi cả loại + số)": "tay_luyen"},
            description="Chọn Mài Giũa hoặc Tẩy Luyện",
        ),
    ):
        if not await ensure_pve_access(inter):
            return
        if not await record_and_gate_captcha(inter, self.bot):
            return
        lock = get_pve_user_lock(inter.guild.id, inter.author.id)
        async with lock:
            try:
                res = await asyncio.to_thread(self.pve_db.reroll_item, inter.guild.id, inter.author.id, id, dong, kieu)
            except (EconomyError, ForgeError) as exc:
                await send_error(inter, str(exc))
                return

        gd = get_game_data()
        o_aff = res["old_affix"]
        n_aff = res["new_affix"]
        o_cfg = gd.affixes[o_aff["id"]]
        n_cfg = gd.affixes[n_aff["id"]]

        raw_mult = config.get_nested("PVE_CONFIG.forge_cost_multiplier", 1.0)
        cost_mult = 1.0 if raw_mult is None else float(raw_mult)
        next_sc, next_dust = reroll_cost(res["item"], kieu, cost_mult=cost_mult)
        embed = success_embed(
            f"{'Mài Giũa' if kieu == 'mai_giua' else 'Tẩy Luyện'} Thành Công — Dòng #{dong}",
            f"Pháp Bảo: {format_item_label(res['item'], include_short_id=True)}\n"
            f"• Trước: **{o_cfg['name']} +{o_aff['val']}{o_cfg['unit']}**\n"
            f"• Sau: **{n_cfg['name']} +{n_aff['val']}{n_cfg['unit']}**\n\n"
            f"Đã dùng: **{fmt_coins(res['sc_cost'])}** + **{res['dust_cost']} Linh Trần**.\n"
            f"Chi phí lần kế: `{fmt_coins(next_sc)}` + `{next_dust} Linh Trần` • Ví còn: **{fmt_coins(res['balance_after'])}** • Linh Trần: **{res['linh_tran_after']:,}**.",
            requester=inter.author,
        )
        if inter.response.is_done():
            await inter.followup.send(embed=embed)
        else:
            await inter.response.send_message(embed=embed)

    @phapbao.sub_command(name="kethua", description="Chuyển toàn bộ cấp Cường Hóa sang Pháp Bảo mới cùng vị trí (món cũ bị Luyện Hóa)")
    async def kethua(
        self,
        inter: disnake.ApplicationCommandInteraction,
        tu_id: str = commands.Param(autocomplete=_ac_unequipped_items, description="Mã ID Pháp Bảo nguồn (sẽ bị Luyện Hóa)"),
        den_id: str = commands.Param(autocomplete=_ac_all_items, description="Mã ID Pháp Bảo đích nhận cấp Cường Hóa"),
    ):
        if not await ensure_pve_access(inter):
            return
        lock = get_pve_user_lock(inter.guild.id, inter.author.id)
        async with lock:
            try:
                res = await asyncio.to_thread(self.pve_db.transfer_item, inter.guild.id, inter.author.id, tu_id, den_id)
            except (EconomyError, ForgeError) as exc:
                await send_error(inter, str(exc))
                return

        await inter.response.send_message(
            embed=success_embed(
                "Kế Thừa Cường Hóa Thành Công",
                f"Đã chuyển cấp Cường Hóa sang {format_item_label(res['dst_item'], include_short_id=True)}!\n"
                f"• Món nguồn đã Luyện Hóa (+{res['src_dust_refund']} Linh Trần).\n"
                f"• Chi phí: **{fmt_coins(res['sc_cost'])}** + **{res['dust_cost']} Linh Trần**.\n"
                f"• Ví còn: **{fmt_coins(res['balance_after'])}** • Linh Trần: **{res['linh_tran_after']:,}**.",
                requester=inter.author,
            )
        )

    @phapbao.sub_command(name="luyenhoa", description="Phân giải Pháp Bảo lấy Linh Trần và hoàn 50% Huyền Thiết đã Cường Hóa")
    async def luyenhoa(
        self,
        inter: disnake.ApplicationCommandInteraction,
        id: str = commands.Param(default=None, autocomplete=_ac_unequipped_items, description="Mã ID Pháp Bảo cần Luyện Hóa lẻ"),
        pham: str = commands.Param(
            default=None,
            choices=DISMANTLE_RARITY_CHOICES,
            description="Hoặc chọn phẩm tối đa để Luyện Hóa hàng loạt (bỏ qua đồ mặc, khóa, Set, Unique)",
        ),
    ):
        if not await ensure_pve_access(inter):
            return
        if not id and not pham:
            await send_error(inter, "Hãy chọn `id` để Luyện Hóa 1 món hoặc chọn `pham` để Luyện Hóa hàng loạt.")
            return
        if id and pham:
            await send_error(inter, "Chỉ chọn một trong hai: `id` (1 món) hoặc `pham` (hàng loạt).")
            return

        if id:
            try:
                it = await asyncio.to_thread(self.pve_db.get_item, inter.guild.id, inter.author.id, id)
            except EconomyError as exc:
                await send_error(inter, str(exc))
                return
            if it["equipped"] or it["locked"]:
                await send_error(inter, "Không thể Luyện Hóa Pháp Bảo đang trang bị hoặc đang khóa.")
                return
            prompt = f"Bạn có chắc chắn muốn Luyện Hóa {format_item_label(it, include_short_id=True)} không?"
            view = DismantleConfirmView(inter.guild.id, inter.author, item_id=it["id"])
        else:
            gd = get_game_data()
            r_name = gd.rarities[pham]["name"]
            prompt = (
                f"Bạn có chắc chắn muốn Luyện Hóa **toàn bộ Pháp Bảo thường từ phẩm {r_name} trở xuống** trong kho không?\n"
                "*(Đồ đang mặc, đã khóa, mảnh Set và Pháp Bảo Cam/Đỏ có tên luôn được giữ lại an toàn.)*"
            )
            view = DismantleConfirmView(inter.guild.id, inter.author, max_rarity=pham)

        await inter.response.send_message(
            embed=warning_embed("Xác nhận Luyện Hóa Pháp Bảo", prompt, requester=inter.author),
            view=view,
        )

    @phapbao.sub_command(name="hoanhinh", description="Đổi loại Vũ Khí Chính / Vũ Khí Phụ sang loại khác cùng ô (giữ phẩm, iLv, Cường Hóa)")
    async def hoanhinh(
        self,
        inter: disnake.ApplicationCommandInteraction,
        id: str = commands.Param(autocomplete=_ac_weapon_offhand_items, description="Mã ID của Vũ Khí Chính hoặc Vũ Khí Phụ"),
        loai: str = commands.Param(autocomplete=_ac_hoanhinh_types, description="Loại binh khí muốn đổi sang"),
    ):
        if not await ensure_pve_access(inter):
            return
        lock = get_pve_user_lock(inter.guild.id, inter.author.id)
        async with lock:
            try:
                res = await asyncio.to_thread(self.pve_db.hoanhinh_item, inter.guild.id, inter.author.id, id, loai)
            except (EconomyError, ForgeError) as exc:
                await send_error(inter, str(exc))
                return

        off_note = ""
        if res["unequipped_offhand"] is not None:
            off_note = f"\nLưu ý: Đổi sang vũ khí **Song Thủ** nên đã tự tháo Vũ Khí Phụ {format_item_label(res['unequipped_offhand'])} về kho."

        await inter.response.send_message(
            embed=success_embed(
                "Hoán Hình Binh Khí Thành Công",
                f"Trước: {format_item_label(res['old_item'])}\n"
                f"Sau: {format_item_label(res['item'], include_short_id=True)}\n"
                f"Chi phí: **{fmt_coins(res['sc_cost'])}** + **{res['dust_cost']} Linh Trần** "
                f"*(Ví còn {fmt_coins(res['balance_after'])}, Linh Trần {res['linh_tran_after']:,})*.{off_note}",
                requester=inter.author,
            )
        )

    @phapbao.sub_command(name="morong", description="Mở rộng sức chứa Kho Pháp Bảo thêm +20 ô")
    async def morong(self, inter: disnake.ApplicationCommandInteraction):
        if not await ensure_pve_access(inter):
            return
        lock = get_pve_user_lock(inter.guild.id, inter.author.id)
        async with lock:
            try:
                res = await asyncio.to_thread(self.pve_db.expand_inventory, inter.guild.id, inter.author.id)
            except (EconomyError, ForgeError) as exc:
                await send_error(inter, str(exc))
                return

        await inter.response.send_message(
            embed=success_embed(
                "Đã Mở Rộng Kho Pháp Bảo",
                f"Sức chứa kho tăng thêm **+{res['added_slots']} ô** → Tối đa **{res['new_cap']} ô**!\n"
                f"Chi phí: **{fmt_coins(res['sc_cost'])}** • Ví còn: **{fmt_coins(res['balance_after'])}**.",
                requester=inter.author,
            )
        )


def setup(bot: commands.Bot):
    bot.add_cog(PvePhapBao(bot))
