"""Nhóm lệnh `/phapbao`: Kho, Xem, Mặc, Tháo, Khóa, Cường Hóa, Tẩy Luyện, Kế Thừa, Luyện Hóa, Hoán Hình & Mở rộng kho."""

from __future__ import annotations

import asyncio
from functools import partial
from typing import Any

import disnake
from disnake.ext import commands

import config
from pve.data import get_game_data
from pve.forge import (
    ForgeError,
    dismantle_yield,
    preview_enhance,
    reroll_cost,
)
from pve.items import compute_item_main_stats, format_item_label, get_item_display_name
from utils.audit_logger import emit_log
from utils.economy_db import EconomyError, fmt_coins
from utils.pve_db import get_pve_db
from utils.pve_ui import (
    STAT_LABELS,
    autocomplete_user_items,
    ensure_pve_access,
    format_auto_equip_change_lines,
    format_item_detail_embed,
    get_pve_user_lock,
    record_and_gate_captcha,
)
from utils.ui import (
    Theme,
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

AUTO_EQUIP_PRIORITY_CHOICES: dict[str, str] = {
    "Chiến Lực cao nhất (Mặc định)": "combat_power",
    "Tấn Công / Bạo Kích tối đa": "offense",
    "Phòng Thủ / Sinh Lực tối đa": "defense",
    "Tốc Độ cao nhất": "speed",
}

AUTO_EQUIP_PRIORITY_LABELS: dict[str, str] = {
    "combat_power": "Chiến Lực cao nhất",
    "offense": "Tấn Công / Bạo Kích",
    "defense": "Phòng Thủ / Sinh Lực",
    "speed": "Tốc Độ",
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
                embed=warning_embed(
                    "Không phải Lò Rèn của bạn",
                    "Hãy tự chạy `/phapbao kho`.",
                    use_now=False,
                ),
                ephemeral=True,
            )
            return False
        return True

    def build_preview_embed(
        self, item: dict[str, Any], char_state: dict[str, Any], note: str | None = None
    ) -> disnake.Embed:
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

        pity_txt = (
            f" + Thiên Công Tích Lũy **{prev.pity_bonus:.1f}%**"
            if prev.pity_bonus > 0
            else ""
        )
        talis_txt = (
            f" + Thiên Công Phù **{prev.talisman_bonus:.0f}%**"
            if prev.talisman_bonus > 0
            else ""
        )
        fail_txt = (
            "**Tụt 1 cấp** (gắn Hộ Phù để bảo vệ)"
            if prev.can_downgrade
            else (
                "Giữ nguyên cấp *(đã gắn Hộ Phù)*"
                if (prev.target_level >= 13 and self.use_ho_phu)
                else f"Giữ nguyên +{prev.current_level}"
            )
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

        self.toggle_tcp_btn.label = (
            f"Thiên Công Phù: {'BẬT' if self.use_thien_cong_phu else 'TẮT'}"
        )
        self.toggle_hp_btn.label = f"Hộ Phù: {'BẬT' if self.use_ho_phu else 'TẮT'}"
        self.toggle_hp_btn.disabled = prev.target_level < 13

        return make_embed(
            title=f"Cường Hóa — {format_item_label(item, include_short_id=True)}",
            description="\n".join(lines),
            color=Theme.GOLD,
            requester=self.author,
        )

    @disnake.ui.button(label="Đập Cường Hóa", style=disnake.ButtonStyle.success)
    async def confirm_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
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
                char_state = await asyncio.to_thread(
                    pve_db.get_character_state, self.guild_id, self.author.id
                )
            except (EconomyError, ForgeError) as exc:
                await interaction.response.send_message(
                    embed=warning_embed("Không thể Cường Hóa", str(exc)), ephemeral=True
                )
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
    async def toggle_tcp_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        self.use_thien_cong_phu = not self.use_thien_cong_phu
        pve_db = get_pve_db()
        try:
            item = await asyncio.to_thread(
                pve_db.get_item, self.guild_id, self.author.id, self.item_id
            )
            char_state = await asyncio.to_thread(
                pve_db.get_character_state, self.guild_id, self.author.id
            )
        except EconomyError as exc:
            disable_all_buttons(self)
            await interaction.response.edit_message(view=self)
            await interaction.followup.send(
                embed=warning_embed("Pháp Bảo không còn khả dụng", str(exc)),
                ephemeral=True,
            )
            self.stop()
            return
        await interaction.response.edit_message(
            embed=self.build_preview_embed(item, char_state), view=self
        )

    @disnake.ui.button(label="Hộ Phù: TẮT", style=disnake.ButtonStyle.secondary)
    async def toggle_hp_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        self.use_ho_phu = not self.use_ho_phu
        pve_db = get_pve_db()
        try:
            item = await asyncio.to_thread(
                pve_db.get_item, self.guild_id, self.author.id, self.item_id
            )
            char_state = await asyncio.to_thread(
                pve_db.get_character_state, self.guild_id, self.author.id
            )
        except EconomyError as exc:
            disable_all_buttons(self)
            await interaction.response.edit_message(view=self)
            await interaction.followup.send(
                embed=warning_embed("Pháp Bảo không còn khả dụng", str(exc)),
                ephemeral=True,
            )
            self.stop()
            return
        await interaction.response.edit_message(
            embed=self.build_preview_embed(item, char_state), view=self
        )

    @disnake.ui.button(label="Đóng", style=disnake.ButtonStyle.danger)
    async def close_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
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
                embed=warning_embed(
                    "Không phải của bạn",
                    "Chỉ chủ kho mới xác nhận Luyện Hóa được.",
                    use_now=False,
                ),
                ephemeral=True,
            )
            return False
        return True

    @disnake.ui.button(label="Xác nhận Luyện Hóa", style=disnake.ButtonStyle.danger)
    async def confirm_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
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
                await interaction.response.send_message(
                    embed=warning_embed("Không thể Luyện Hóa", str(exc)), ephemeral=True
                )
                return

        disable_all_buttons(self)
        stone_note = (
            f" • Hoàn **+{res['stones_refunded']:,} Huyền Thiết**"
            if res["stones_refunded"] > 0
            else ""
        )
        embed = success_embed(
            "Luyện Hóa Thành Công",
            f"Đã Luyện Hóa **{res['count']} Pháp Bảo** → Nhận **+{res['dust_gained']:,} Linh Trần**{stone_note}.\n"
            f"Linh Trần hiện có: **{res['linh_tran_after']:,}** • Huyền Thiết: **{res['huyen_thiet_after']:,}**.",
            requester=self.author,
        )
        await interaction.response.edit_message(embed=embed, view=self)
        self.stop()

    @disnake.ui.button(label="Hủy", style=disnake.ButtonStyle.secondary)
    async def cancel_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        disable_all_buttons(self)
        await interaction.response.edit_message(
            embed=info_embed(
                "Đã hủy Luyện Hóa", "Pháp Bảo trong kho của bạn vẫn được giữ nguyên."
            ),
            view=self,
        )
        self.stop()


def _format_main_stats_short(item: dict[str, Any], school_id: str | None) -> str:
    mains = compute_item_main_stats(
        item, school_id=school_id, apply_weapon_bonuses=True
    )
    return ", ".join(
        f"{STAT_LABELS.get(k, k)} {v:.1f}%"
        if k in ("crit", "cdmg")
        else f"{STAT_LABELS.get(k, k)} {round(v):,}"
        for k, v in mains.items()
    )


class PhapBaoInventoryView(disnake.ui.View):
    """Giao diện tương tác thống nhất cho Kho Pháp Bảo, Trang Bị Đang Mặc (7 ô) và Chi Tiết/Thao tác nhanh."""

    PAGE_SIZE = 8

    def __init__(
        self,
        bot: commands.Bot,
        guild_id: int,
        author: disnake.abc.User,
        char_state: dict[str, Any],
        all_items: list[dict[str, Any]],
        *,
        mode: str = "kho",
        slot_filter: str | None = None,
        rarity_filter: str | None = None,
        selected_slot: str = "weapon",
        selected_item_id: str | None = None,
        pve_db: Any | None = None,
    ):
        super().__init__(timeout=180.0)
        self.bot = bot
        self.guild_id = int(guild_id)
        self.author = author
        self.char_state = char_state
        self.all_items = list(all_items)
        self.pve_db = pve_db
        self.mode = mode if mode in ("kho", "trangbi", "chitiet") else "kho"
        self.prev_mode = "trangbi" if self.mode == "trangbi" else "kho"
        self.slot_filter = slot_filter
        self.rarity_filter = rarity_filter
        self.page = 0
        self.selected_slot = (
            selected_slot if selected_slot in SLOT_CHOICES.values() else "weapon"
        )
        self.selected_item_id = selected_item_id
        self.confirm_dismantle = False
        self.status_note: str | None = None
        self._rebuild_components()

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.author.id:
            await interaction.response.send_message(
                embed=warning_embed(
                    "Không phải kho của bạn",
                    "Hãy tự gõ `/phapbao kho` để mở giao diện Kho & Mặc Đồ riêng.",
                    use_now=False,
                ),
                ephemeral=True,
            )
            return False
        return True

    def _filtered_items(self) -> list[dict[str, Any]]:
        out = self.all_items
        if self.slot_filter:
            out = [it for it in out if it["slot"] == self.slot_filter]
        if self.rarity_filter:
            out = [it for it in out if it["rarity"] == self.rarity_filter]
        return out

    def _equipped_by_slot(self) -> dict[str, dict[str, Any]]:
        return {str(it["slot"]): it for it in self.char_state.get("equipped") or []}

    def _find_item(self, item_id: str | None) -> dict[str, Any] | None:
        if not item_id:
            return None
        for it in self.all_items:
            if str(it["id"]) == str(item_id):
                return it
        return None

    def _db(self):
        return self.pve_db or get_pve_db()

    async def _reload_state(self) -> None:
        pve_db = self._db()
        self.char_state, self.all_items = await asyncio.to_thread(
            lambda: (
                pve_db.get_character_state(self.guild_id, self.author.id),
                pve_db.list_items(self.guild_id, self.author.id),
            )
        )

    def build_embed(self) -> disnake.Embed:
        gd = get_game_data()
        note_prefix = f"{self.status_note}\n\n" if self.status_note else ""

        if self.mode == "chitiet":
            item = self._find_item(self.selected_item_id)
            if item is None:
                self.mode = self.prev_mode
                self.confirm_dismantle = False
            else:
                eq_map = self._equipped_by_slot()
                eq_same = eq_map.get(str(item["slot"]))
                embed = format_item_detail_embed(
                    item,
                    school_id=self.char_state.get("school_id"),
                    requester=self.author,
                    equipped_in_slot=eq_same
                    if (eq_same and not item.get("equipped"))
                    else None,
                )
                if self.status_note:
                    embed.description = (
                        f"{self.status_note}\n\n{embed.description or ''}"
                    )
                if self.confirm_dismantle:
                    dust, stones = dismantle_yield(item)
                    stone_txt = (
                        f" + **{stones:,} Huyền Thiết** hoàn lại" if stones > 0 else ""
                    )
                    embed.add_field(
                        name="Xác nhận Luyện Hóa",
                        value=(
                            f"Bạn có chắc chắn muốn phân giải {format_item_label(item, include_short_id=True)} không?\n"
                            f"Thu hồi: **+{dust:,} Linh Trần**{stone_txt}."
                        ),
                        inline=False,
                    )
                return embed

        if self.mode == "trangbi":
            stats = self.char_state["stats"]
            eq_map = self._equipped_by_slot()
            slot_order = gd.items_base["slot_order"]

            set_parts: list[str] = []
            for sid, cnt in (stats.set_counts or {}).items():
                if cnt >= 2 and sid in gd.sets:
                    set_parts.append(f"{gd.sets[sid]['name']} ({cnt}/4)")
            set_line = f"\nHiệu ứng Bộ: **{', '.join(set_parts)}**" if set_parts else ""

            header = (
                f"{note_prefix}"
                f"Chiến Lực: **{stats.combat_power:,}** • "
                f"Sinh Lực **{stats.hp:,}** • Công **{stats.atk:,}** • Thủ **{stats.def_:,}** • Tốc **{stats.spd}**\n"
                f"Bạo Kích **{stats.crit:.1f}%** • Bạo Thương **{stats.cdmg:.1f}%**{set_line}"
            )
            embed = make_embed(
                title=f"Trang Bị Đang Mặc — {self.author.display_name} ({len(eq_map)}/7 ô)",
                description=header,
                color=Theme.GOLD,
                footer=(
                    f"Kho: {self.char_state['inv_count']}/{self.char_state['inv_cap']} • "
                    f"Huyền Thiết: {self.char_state['huyen_thiet']:,} • Linh Trần: {self.char_state['linh_tran']:,}"
                ),
                requester=self.author,
            )

            eq_lines: list[str] = []
            for slot_id in slot_order:
                s_name = gd.slots[slot_id]["name"]
                marker = "▶ " if slot_id == self.selected_slot else "  "
                it = eq_map.get(slot_id)
                if slot_id == "offhand" and stats.two_handed:
                    eq_lines.append(
                        f"{marker}`{s_name:<12}` *(Khóa bởi vũ khí Song Thủ)*"
                    )
                elif it is None:
                    eq_lines.append(f"{marker}`{s_name:<12}` *(Trống)*")
                else:
                    eq_lines.append(
                        f"{marker}`{s_name:<12}` {format_item_label(it, include_short_id=True)} *(iLv {it['ilv']})*"
                    )
            embed.add_field(
                name="7 Ô Trang Bị", value="\n".join(eq_lines), inline=False
            )

            cur_slot_name = gd.slots[self.selected_slot]["name"]
            cur_eq = eq_map.get(self.selected_slot)
            candidates = [
                it
                for it in self.all_items
                if it["slot"] == self.selected_slot and not it.get("equipped")
            ]
            if self.selected_slot == "offhand" and stats.two_handed:
                sel_info = "Đang dùng **Vũ Khí Chính Song Thủ** nên ô Vũ Khí Phụ bị khóa. Hãy đổi sang vũ khí 1 tay trước."
            elif cur_eq is not None:
                sel_info = (
                    f"Đang mặc: {format_item_label(cur_eq, include_short_id=True)} *(iLv {cur_eq['ilv']})*\n"
                    f"Chỉ số chính: {_format_main_stats_short(cur_eq, self.char_state.get('school_id'))}\n"
                    f"Có **{len(candidates)}** món khác cùng ô trong kho — chọn ở menu bên dưới để mặc ngay."
                )
            else:
                sel_info = (
                    f"Ô **{cur_slot_name}** hiện đang trống.\n"
                    f"Có **{len(candidates)}** món phù hợp trong kho — chọn ở menu bên dưới để trang bị ngay."
                )
            embed.add_field(
                name=f"Ô đang chọn: {cur_slot_name}", value=sel_info, inline=False
            )
            return embed

        # mode == "kho"
        filtered = self._filtered_items()
        total_pages = max(1, (len(filtered) + self.PAGE_SIZE - 1) // self.PAGE_SIZE)
        self.page = max(0, min(self.page, total_pages - 1))
        start = self.page * self.PAGE_SIZE
        chunk = filtered[start : start + self.PAGE_SIZE]

        slot_lbl = gd.slots[self.slot_filter]["name"] if self.slot_filter else "Tất cả"
        rar_lbl = (
            gd.rarities[self.rarity_filter]["name"] if self.rarity_filter else "Tất cả"
        )
        filter_line = f"Bộ lọc: Vị trí **{slot_lbl}** • Phẩm **{rar_lbl}** • Khớp **{len(filtered)}/{len(self.all_items)}** món"

        if not chunk:
            body = (
                f"{note_prefix}{filter_line}\n\n"
                "Không có Pháp Bảo nào khớp bộ lọc hiện tại. Hãy đổi bộ lọc hoặc đi `/pve sanyeu` / `/pve khieuchien`!"
            )
        else:
            lines: list[str] = [f"{note_prefix}{filter_line}\n"]
            for idx, it in enumerate(chunk, start=start + 1):
                s_name = gd.slots[it["slot"]]["name"]
                eq_badge = "**[Đang mặc]** " if it.get("equipped") else ""
                m_txt = _format_main_stats_short(it, self.char_state.get("school_id"))
                lines.append(
                    f"`{idx:02d}.` {eq_badge}{format_item_label(it, include_short_id=True)} — `{s_name}` • iLv {it['ilv']} • {m_txt}"
                )
            body = "\n".join(lines)

        return make_embed(
            title=f"Kho Pháp Bảo — {self.author.display_name} ({self.char_state['inv_count']}/{self.char_state['inv_cap']})",
            description=body,
            color=Theme.PRIMARY,
            footer=(
                f"Trang {self.page + 1}/{total_pages} • Chiến Lực: {self.char_state['stats'].combat_power:,} • "
                f"Linh Trần: {self.char_state['linh_tran']:,} • Huyền Thiết: {self.char_state['huyen_thiet']:,}"
            ),
            requester=self.author,
        )

    def _rebuild_components(self) -> None:
        self.clear_items()
        gd = get_game_data()

        if self.mode == "chitiet":
            item = self._find_item(self.selected_item_id)
            if item is None:
                self.mode = self.prev_mode
                self.confirm_dismantle = False
            else:
                if self.confirm_dismantle:
                    yes_btn = disnake.ui.Button(
                        label="Xác nhận Luyện Hóa",
                        style=disnake.ButtonStyle.danger,
                        row=0,
                    )
                    yes_btn.callback = partial(
                        self._on_confirm_dismantle, item_id=str(item["id"])
                    )
                    self.add_item(yes_btn)

                    no_btn = disnake.ui.Button(
                        label="Hủy", style=disnake.ButtonStyle.secondary, row=0
                    )
                    no_btn.callback = self._on_cancel_dismantle
                    self.add_item(no_btn)
                    return

                is_eq = bool(item.get("equipped"))
                is_locked = bool(item.get("locked"))
                max_enh = int(gd.rarities[str(item["rarity"])]["max_enhance"])
                at_max_enh = int(item.get("enhance", 0)) >= max_enh

                eq_btn = disnake.ui.Button(
                    label="Tháo Trang Bị" if is_eq else "Mặc Trang Bị",
                    style=disnake.ButtonStyle.secondary
                    if is_eq
                    else disnake.ButtonStyle.success,
                    row=0,
                )
                eq_btn.callback = self._on_toggle_equip_selected
                self.add_item(eq_btn)

                lock_btn = disnake.ui.Button(
                    label="Mở Khóa" if is_locked else "Khóa Bảo Vệ",
                    style=disnake.ButtonStyle.secondary,
                    row=0,
                )
                lock_btn.callback = self._on_toggle_lock_selected
                self.add_item(lock_btn)

                enh_btn = disnake.ui.Button(
                    label="Đã tối đa" if at_max_enh else "Cường Hóa",
                    style=disnake.ButtonStyle.primary,
                    disabled=at_max_enh,
                    row=0,
                )
                enh_btn.callback = self._on_enhance_selected
                self.add_item(enh_btn)

                dis_btn = disnake.ui.Button(
                    label="Luyện Hóa",
                    style=disnake.ButtonStyle.danger,
                    disabled=(is_eq or is_locked),
                    row=0,
                )
                dis_btn.callback = self._on_request_dismantle
                self.add_item(dis_btn)

                back_kho = disnake.ui.Button(
                    label="◀ Quay lại Kho", style=disnake.ButtonStyle.secondary, row=1
                )
                back_kho.callback = self._on_mode_kho
                self.add_item(back_kho)

                to_eq = disnake.ui.Button(
                    label="Trang Bị Đang Mặc", style=disnake.ButtonStyle.primary, row=1
                )
                to_eq.callback = self._on_mode_trangbi_of_item
                self.add_item(to_eq)

                forge_btn = disnake.ui.Button(
                    label="Lò Rèn", style=disnake.ButtonStyle.success, row=1
                )
                forge_btn.callback = self._on_open_forge_selected
                self.add_item(forge_btn)

                close_btn = disnake.ui.Button(
                    label="Đóng", style=disnake.ButtonStyle.danger, row=1
                )
                close_btn.callback = self._on_close
                self.add_item(close_btn)
                return

        if self.mode == "trangbi":
            eq_map = self._equipped_by_slot()
            stats = self.char_state["stats"]

            slot_opts: list[disnake.SelectOption] = []
            for sid in gd.items_base["slot_order"]:
                s_name = gd.slots[sid]["name"]
                it = eq_map.get(sid)
                bag_cnt = sum(
                    1
                    for x in self.all_items
                    if x["slot"] == sid and not x.get("equipped")
                )
                if sid == "offhand" and stats.two_handed:
                    lbl = f"{s_name} — (Khóa: Vũ khí Song Thủ)"
                    desc = "Đổi Vũ Khí Chính 1 tay để dùng Vũ Khí Phụ"
                elif it is None:
                    lbl = f"{s_name} — (Trống)"
                    desc = f"Có {bag_cnt} món trong kho có thể mặc"
                else:
                    rcfg = gd.rarities[it["rarity"]]
                    enh = f" +{it['enhance']}" if int(it.get("enhance", 0)) > 0 else ""
                    lbl = (
                        f"{s_name} — [{rcfg['name']}] {get_item_display_name(it)}{enh}"
                    )
                    desc = f"iLv {it['ilv']} • {_format_main_stats_short(it, self.char_state.get('school_id'))} • {bag_cnt} món thay thế"
                slot_opts.append(
                    disnake.SelectOption(
                        label=lbl[:100],
                        value=sid,
                        description=desc[:100],
                        default=(sid == self.selected_slot),
                    )
                )

            slot_sel = disnake.ui.StringSelect(
                placeholder="Chọn ô trang bị cần quản lý (1 trong 7 ô)...",
                options=slot_opts,
                row=0,
            )
            slot_sel.callback = self._on_equip_slot_select
            self.add_item(slot_sel)

            cur_slot_name = gd.slots[self.selected_slot]["name"]
            candidates = [
                it
                for it in self.all_items
                if it["slot"] == self.selected_slot and not it.get("equipped")
            ]
            offhand_locked = self.selected_slot == "offhand" and stats.two_handed

            if offhand_locked:
                cand_opts = [
                    disnake.SelectOption(
                        label="Đang cầm vũ khí Song Thủ — không thể mặc Vũ Khí Phụ",
                        value="__none__",
                    )
                ]
                cand_disabled = True
                cand_ph = "Vũ Khí Phụ đang bị khóa bởi vũ khí Song Thủ"
            elif not candidates:
                cand_opts = [
                    disnake.SelectOption(
                        label=f"Không có {cur_slot_name} nào khác trong kho",
                        value="__none__",
                    )
                ]
                cand_disabled = True
                cand_ph = f"Kho không có {cur_slot_name} chưa mặc"
            else:
                cand_opts = []
                for it in candidates[:25]:
                    rcfg = gd.rarities[it["rarity"]]
                    enh = f" +{it['enhance']}" if int(it.get("enhance", 0)) > 0 else ""
                    lbl = f"[{rcfg['name']}] {get_item_display_name(it)}{enh} (iLv {it['ilv']})"
                    desc = f"{_format_main_stats_short(it, self.char_state.get('school_id'))} • ID {str(it['id'])[:6]}"
                    cand_opts.append(
                        disnake.SelectOption(
                            label=lbl[:100], value=str(it["id"]), description=desc[:100]
                        )
                    )
                cand_disabled = False
                cand_ph = f"Chọn {cur_slot_name} từ kho để mặc ngay ({len(candidates)} món)..."

            cand_sel = disnake.ui.StringSelect(
                placeholder=cand_ph[:150],
                options=cand_opts,
                disabled=cand_disabled,
                row=1,
            )
            cand_sel.callback = self._on_quick_equip_select
            self.add_item(cand_sel)

            cur_eq = eq_map.get(self.selected_slot)
            at_max = True
            if cur_eq is not None:
                max_enh = int(gd.rarities[str(cur_eq["rarity"])]["max_enhance"])
                at_max = int(cur_eq.get("enhance", 0)) >= max_enh

            view_btn = disnake.ui.Button(
                label="Xem Chi Tiết",
                style=disnake.ButtonStyle.primary,
                disabled=(cur_eq is None),
                row=2,
            )
            view_btn.callback = self._on_view_equipped_slot
            self.add_item(view_btn)

            un_btn = disnake.ui.Button(
                label="Tháo Ô Này",
                style=disnake.ButtonStyle.secondary,
                disabled=(cur_eq is None),
                row=2,
            )
            un_btn.callback = self._on_unequip_current_slot
            self.add_item(un_btn)

            enh_btn = disnake.ui.Button(
                label="Cường Hóa",
                style=disnake.ButtonStyle.success,
                disabled=(cur_eq is None or at_max),
                row=2,
            )
            enh_btn.callback = self._on_enhance_equipped_slot
            self.add_item(enh_btn)

            kho_btn = disnake.ui.Button(
                label="Mở Kho Pháp Bảo", style=disnake.ButtonStyle.primary, row=2
            )
            kho_btn.callback = self._on_mode_kho
            self.add_item(kho_btn)

            close_btn = disnake.ui.Button(
                label="Đóng", style=disnake.ButtonStyle.danger, row=2
            )
            close_btn.callback = self._on_close
            self.add_item(close_btn)

            auto_eq_btn = disnake.ui.Button(
                label="Tự Động Mặc Mạnh Nhất",
                style=disnake.ButtonStyle.success,
                disabled=(len(self.all_items) == 0),
                row=3,
            )
            auto_eq_btn.callback = self._on_auto_equip_best
            self.add_item(auto_eq_btn)

            auto_on = (self.char_state.get("settings") or {}).get("auto_equip") == "on"
            toggle_auto_btn = disnake.ui.Button(
                label=f"Tự mặc khi nhặt: {'BẬT' if auto_on else 'TẮT'}",
                style=disnake.ButtonStyle.success
                if auto_on
                else disnake.ButtonStyle.secondary,
                row=3,
            )
            toggle_auto_btn.callback = self._on_toggle_auto_equip_setting
            self.add_item(toggle_auto_btn)

            forge_eq_btn = disnake.ui.Button(
                label="Lò Rèn",
                style=disnake.ButtonStyle.primary,
                disabled=(len(self.all_items) == 0),
                row=3,
            )
            forge_eq_btn.callback = self._on_open_forge_equipped_slot
            self.add_item(forge_eq_btn)
            return

        # mode == "kho"
        slot_counts: dict[str, int] = {}
        rar_counts: dict[str, int] = {}
        for it in self.all_items:
            slot_counts[it["slot"]] = slot_counts.get(it["slot"], 0) + 1
            rar_counts[it["rarity"]] = rar_counts.get(it["rarity"], 0) + 1

        slot_filter_opts = [
            disnake.SelectOption(
                label=f"Tất cả vị trí ({len(self.all_items)})",
                value="__all__",
                default=(self.slot_filter is None),
            )
        ]
        for sid in gd.items_base["slot_order"]:
            s_name = gd.slots[sid]["name"]
            slot_filter_opts.append(
                disnake.SelectOption(
                    label=f"{s_name} ({slot_counts.get(sid, 0)})",
                    value=sid,
                    default=(self.slot_filter == sid),
                )
            )
        sf_sel = disnake.ui.StringSelect(
            placeholder="Lọc theo vị trí trang bị...", options=slot_filter_opts, row=0
        )
        sf_sel.callback = self._on_slot_filter
        self.add_item(sf_sel)

        rar_filter_opts = [
            disnake.SelectOption(
                label=f"Tất cả phẩm màu ({len(self.all_items)})",
                value="__all__",
                default=(self.rarity_filter is None),
            )
        ]
        for rid in gd.items_base["rarity_order"]:
            rcfg = gd.rarities[rid]
            rar_filter_opts.append(
                disnake.SelectOption(
                    label=f"{rcfg['emoji']} {rcfg['name']} ({rar_counts.get(rid, 0)})",
                    value=rid,
                    default=(self.rarity_filter == rid),
                )
            )
        rf_sel = disnake.ui.StringSelect(
            placeholder="Lọc theo phẩm màu...", options=rar_filter_opts, row=1
        )
        rf_sel.callback = self._on_rarity_filter
        self.add_item(rf_sel)

        filtered = self._filtered_items()
        total_pages = max(1, (len(filtered) + self.PAGE_SIZE - 1) // self.PAGE_SIZE)
        self.page = max(0, min(self.page, total_pages - 1))
        start = self.page * self.PAGE_SIZE
        chunk = filtered[start : start + self.PAGE_SIZE]

        if not chunk:
            pick_opts = [
                disnake.SelectOption(
                    label="(Không có Pháp Bảo khớp bộ lọc)", value="__none__"
                )
            ]
            pick_disabled = True
        else:
            pick_opts = []
            for idx, it in enumerate(chunk, start=start + 1):
                rcfg = gd.rarities[it["rarity"]]
                s_name = gd.slots[it["slot"]]["name"]
                eq_tag = "[Mặc] " if it.get("equipped") else ""
                lock_tag = " [Khóa]" if it.get("locked") else ""
                enh = f" +{it['enhance']}" if int(it.get("enhance", 0)) > 0 else ""
                lbl = f"{idx}. {eq_tag}[{rcfg['name']}] {get_item_display_name(it)}{enh}{lock_tag}"
                desc = f"{s_name} • iLv {it['ilv']} • {_format_main_stats_short(it, self.char_state.get('school_id'))}"
                pick_opts.append(
                    disnake.SelectOption(
                        label=lbl[:100], value=str(it["id"]), description=desc[:100]
                    )
                )
            pick_disabled = False

        pick_sel = disnake.ui.StringSelect(
            placeholder="Chọn Pháp Bảo để xem chi tiết / Mặc / Cường Hóa / Luyện Hóa...",
            options=pick_opts,
            disabled=pick_disabled,
            row=2,
        )
        pick_sel.callback = self._on_item_pick
        self.add_item(pick_sel)

        first_btn = disnake.ui.Button(
            label="<<",
            style=disnake.ButtonStyle.secondary,
            disabled=(self.page <= 0),
            row=3,
        )
        first_btn.callback = self._on_first_page
        self.add_item(first_btn)

        prev_btn = disnake.ui.Button(
            label="<",
            style=disnake.ButtonStyle.primary,
            disabled=(self.page <= 0),
            row=3,
        )
        prev_btn.callback = self._on_prev_page
        self.add_item(prev_btn)

        page_btn = disnake.ui.Button(
            label=f"Trang {self.page + 1}/{total_pages}",
            style=disnake.ButtonStyle.secondary,
            disabled=True,
            row=3,
        )
        self.add_item(page_btn)

        next_btn = disnake.ui.Button(
            label=">",
            style=disnake.ButtonStyle.primary,
            disabled=(self.page >= total_pages - 1),
            row=3,
        )
        next_btn.callback = self._on_next_page
        self.add_item(next_btn)

        last_btn = disnake.ui.Button(
            label=">>",
            style=disnake.ButtonStyle.secondary,
            disabled=(self.page >= total_pages - 1),
            row=3,
        )
        last_btn.callback = self._on_last_page
        self.add_item(last_btn)

        eq_cnt = len(self.char_state.get("equipped") or [])
        eq_mode_btn = disnake.ui.Button(
            label=f"Trang Bị ({eq_cnt}/7)",
            style=disnake.ButtonStyle.primary,
            row=4,
        )
        eq_mode_btn.callback = self._on_mode_trangbi
        self.add_item(eq_mode_btn)

        auto_eq_btn = disnake.ui.Button(
            label="Tự Động Mặc",
            style=disnake.ButtonStyle.success,
            disabled=(len(self.all_items) == 0),
            row=4,
        )
        auto_eq_btn.callback = self._on_auto_equip_best
        self.add_item(auto_eq_btn)

        clear_btn = disnake.ui.Button(
            label="Xóa Lọc",
            style=disnake.ButtonStyle.secondary,
            disabled=(self.slot_filter is None and self.rarity_filter is None),
            row=4,
        )
        clear_btn.callback = self._on_clear_filters
        self.add_item(clear_btn)

        refresh_btn = disnake.ui.Button(
            label="Làm Mới", style=disnake.ButtonStyle.secondary, row=4
        )
        refresh_btn.callback = self._on_refresh
        self.add_item(refresh_btn)

        close_btn = disnake.ui.Button(
            label="Đóng", style=disnake.ButtonStyle.danger, row=4
        )
        close_btn.callback = self._on_close
        self.add_item(close_btn)

    async def _render_update(self, interaction: disnake.MessageInteraction) -> None:
        self._rebuild_components()
        embed = self.build_embed()
        await interaction.response.edit_message(embed=embed, view=self)

    async def _open_enhance_for_item(
        self, interaction: disnake.MessageInteraction, item_id: str
    ) -> None:
        if not await ensure_pve_access(interaction):
            return
        if not await record_and_gate_captcha(interaction, self.bot):
            return
        pve_db = self._db()
        try:
            item = await asyncio.to_thread(
                pve_db.get_item, self.guild_id, self.author.id, item_id
            )
            char_state = await asyncio.to_thread(
                pve_db.get_character_state, self.guild_id, self.author.id
            )
            raw_mult = config.get_nested("PVE_CONFIG.forge_cost_multiplier", 1.0)
            cost_mult = 1.0 if raw_mult is None else float(raw_mult)
            preview_enhance(item, cost_mult=cost_mult)
        except (EconomyError, ForgeError) as exc:
            await interaction.send(
                embed=warning_embed("Không thể Cường Hóa", str(exc)), ephemeral=True
            )
            return

        enh_view = EnhanceConfirmView(
            self.bot, self.guild_id, self.author, item["id"], False, False
        )
        embed = enh_view.build_preview_embed(item, char_state)
        await interaction.send(embed=embed, view=enh_view)

    # --- Callbacks: Mode Kho ---

    async def _on_slot_filter(self, interaction: disnake.MessageInteraction):
        val = interaction.values[0]
        self.slot_filter = None if val == "__all__" else val
        self.page = 0
        self.status_note = None
        await self._render_update(interaction)

    async def _on_rarity_filter(self, interaction: disnake.MessageInteraction):
        val = interaction.values[0]
        self.rarity_filter = None if val == "__all__" else val
        self.page = 0
        self.status_note = None
        await self._render_update(interaction)

    async def _on_item_pick(self, interaction: disnake.MessageInteraction):
        val = interaction.values[0]
        if val == "__none__":
            await interaction.response.defer()
            return
        self.prev_mode = "kho"
        self.selected_item_id = val
        self.mode = "chitiet"
        self.confirm_dismantle = False
        self.status_note = None
        await self._render_update(interaction)

    async def _on_first_page(self, interaction: disnake.MessageInteraction):
        self.page = 0
        self.status_note = None
        await self._render_update(interaction)

    async def _on_prev_page(self, interaction: disnake.MessageInteraction):
        self.page = max(0, self.page - 1)
        self.status_note = None
        await self._render_update(interaction)

    async def _on_next_page(self, interaction: disnake.MessageInteraction):
        self.page += 1
        self.status_note = None
        await self._render_update(interaction)

    async def _on_last_page(self, interaction: disnake.MessageInteraction):
        filtered = self._filtered_items()
        self.page = max(0, (len(filtered) - 1) // self.PAGE_SIZE)
        self.status_note = None
        await self._render_update(interaction)

    async def _on_clear_filters(self, interaction: disnake.MessageInteraction):
        self.slot_filter = None
        self.rarity_filter = None
        self.page = 0
        self.status_note = None
        await self._render_update(interaction)

    async def _on_refresh(self, interaction: disnake.MessageInteraction):
        await self._reload_state()
        self.status_note = "Đã cập nhật dữ liệu mới nhất từ kho."
        await self._render_update(interaction)

    async def _on_mode_kho(self, interaction: disnake.MessageInteraction):
        self.mode = "kho"
        self.confirm_dismantle = False
        self.status_note = None
        await self._render_update(interaction)

    async def _on_mode_trangbi(self, interaction: disnake.MessageInteraction):
        self.mode = "trangbi"
        self.confirm_dismantle = False
        self.status_note = None
        await self._render_update(interaction)

    async def _on_mode_trangbi_of_item(self, interaction: disnake.MessageInteraction):
        it = self._find_item(self.selected_item_id)
        if it is not None:
            self.selected_slot = str(it["slot"])
        self.mode = "trangbi"
        self.confirm_dismantle = False
        self.status_note = None
        await self._render_update(interaction)

    async def _on_close(self, interaction: disnake.MessageInteraction):
        disable_all_buttons(self)
        await interaction.response.edit_message(view=self)
        self.stop()

    async def _on_auto_equip_best(self, interaction: disnake.MessageInteraction):
        if not await ensure_pve_access(interaction):
            return
        pve_db = self._db()
        lock = get_pve_user_lock(self.guild_id, self.author.id)
        async with lock:
            try:
                res = await asyncio.to_thread(
                    pve_db.auto_equip_best, self.guild_id, self.author.id
                )
            except EconomyError as exc:
                await interaction.response.send_message(
                    embed=warning_embed("Không thể tự động mặc", str(exc)),
                    ephemeral=True,
                )
                return
            await self._reload_state()

        if res["changed"]:
            delta = int(res["combat_power_delta"])
            delta_txt = f" (`{delta:+,}`)" if delta != 0 else ""
            change_lines = format_auto_equip_change_lines(
                res["changes"], include_short_id=False
            )
            self.status_note = (
                f"**Tự Động Mặc Thành Công!** Đã cập nhật **{len(res['changes'])} ô** trang bị • "
                f"Chiến Lực: **{res['old_stats'].combat_power:,} → {res['stats'].combat_power:,}**{delta_txt}\n"
                + "\n".join(change_lines)
            )
        else:
            self.status_note = f"Bạn đã đang mặc bộ Pháp Bảo mạnh nhất rồi! *(Chiến Lực: **{res['stats'].combat_power:,}**)*"
        await self._render_update(interaction)

    async def _on_toggle_auto_equip_setting(
        self, interaction: disnake.MessageInteraction
    ):
        if not await ensure_pve_access(interaction):
            return
        cur_on = (self.char_state.get("settings") or {}).get("auto_equip") == "on"
        next_val = "off" if cur_on else "on"
        pve_db = self._db()
        lock = get_pve_user_lock(self.guild_id, self.author.id)
        async with lock:
            await asyncio.to_thread(
                pve_db.update_character_settings,
                self.guild_id,
                self.author.id,
                auto_equip=next_val,
            )
            await self._reload_state()

        self.status_note = (
            "**Đã BẬT Tự động mặc khi nhặt đồ mạnh hơn!**"
            if next_val == "on"
            else "**Đã TẮT Tự động mặc khi nhặt đồ mới.**"
        )
        await self._render_update(interaction)

    # --- Callbacks: Mode Trang Bi ---

    async def _on_equip_slot_select(self, interaction: disnake.MessageInteraction):
        self.selected_slot = interaction.values[0]
        self.status_note = None
        await self._render_update(interaction)

    async def _on_quick_equip_select(self, interaction: disnake.MessageInteraction):
        if not await ensure_pve_access(interaction):
            return
        val = interaction.values[0]
        if val == "__none__":
            await interaction.response.defer()
            return
        old_cp = int(self.char_state["stats"].combat_power)
        pve_db = self._db()
        lock = get_pve_user_lock(self.guild_id, self.author.id)
        async with lock:
            try:
                res = await asyncio.to_thread(
                    pve_db.equip_item, self.guild_id, self.author.id, val
                )
            except EconomyError as exc:
                await interaction.response.send_message(
                    embed=warning_embed("Không thể trang bị", str(exc)), ephemeral=True
                )
                return
            await self._reload_state()

        it = res["equipped_item"]
        new_cp = int(res["stats"].combat_power)
        diff = new_cp - old_cp
        diff_txt = f" (`{diff:+,}`)" if diff != 0 else ""
        extra = ""
        if res["unequipped_offhand"] is not None:
            extra = f" *(đã tự tháo Vũ Khí Phụ {format_item_label(res['unequipped_offhand'])})*"
        self.status_note = f"Đã mặc {format_item_label(it, include_short_id=True)} • Chiến Lực: **{new_cp:,}**{diff_txt}{extra}"
        await self._render_update(interaction)

    async def _on_view_equipped_slot(self, interaction: disnake.MessageInteraction):
        cur_eq = self._equipped_by_slot().get(self.selected_slot)
        if cur_eq is None:
            await interaction.response.send_message(
                embed=warning_embed("Ô trống", "Ô trang bị này hiện đang trống."),
                ephemeral=True,
            )
            return
        self.prev_mode = "trangbi"
        self.selected_item_id = str(cur_eq["id"])
        self.mode = "chitiet"
        self.confirm_dismantle = False
        self.status_note = None
        await self._render_update(interaction)

    async def _on_unequip_current_slot(self, interaction: disnake.MessageInteraction):
        if not await ensure_pve_access(interaction):
            return
        old_cp = int(self.char_state["stats"].combat_power)
        pve_db = self._db()
        lock = get_pve_user_lock(self.guild_id, self.author.id)
        async with lock:
            try:
                res = await asyncio.to_thread(
                    pve_db.unequip_slot,
                    self.guild_id,
                    self.author.id,
                    self.selected_slot,
                )
            except EconomyError as exc:
                await interaction.response.send_message(
                    embed=warning_embed("Không thể tháo", str(exc)), ephemeral=True
                )
                return
            await self._reload_state()

        it = res["unequipped_item"]
        new_cp = int(res["stats"].combat_power)
        diff = new_cp - old_cp
        diff_txt = f" (`{diff:+,}`)" if diff != 0 else ""
        self.status_note = f"Đã tháo {format_item_label(it, include_short_id=True)} về kho • Chiến Lực: **{new_cp:,}**{diff_txt}"
        await self._render_update(interaction)

    async def _open_unified_forge(
        self, interaction: disnake.MessageInteraction, item_id: str | None
    ) -> None:
        from cogs.PvE.forge_ui import UnifiedForgeView

        if not await ensure_pve_access(interaction, check_jail=False):
            return
        pve_db = self._db()
        char_state, all_items = await asyncio.to_thread(
            lambda: (
                pve_db.get_character_state(self.guild_id, self.author.id),
                pve_db.list_items(self.guild_id, self.author.id),
            )
        )
        forge_view = UnifiedForgeView(
            self.bot,
            self.guild_id,
            self.author,
            char_state,
            all_items,
            initial_item_id=item_id,
            pve_db=pve_db,
        )
        await interaction.response.edit_message(
            embed=forge_view.build_embed(), view=forge_view
        )
        self.stop()

    async def _on_open_forge_selected(self, interaction: disnake.MessageInteraction):
        await self._open_unified_forge(interaction, self.selected_item_id)

    async def _on_open_forge_equipped_slot(
        self, interaction: disnake.MessageInteraction
    ):
        cur_eq = self._equipped_by_slot().get(self.selected_slot)
        await self._open_unified_forge(
            interaction, str(cur_eq["id"]) if cur_eq is not None else None
        )

    async def _on_enhance_equipped_slot(self, interaction: disnake.MessageInteraction):
        cur_eq = self._equipped_by_slot().get(self.selected_slot)
        if cur_eq is None:
            await interaction.response.send_message(
                embed=warning_embed("Ô trống", "Ô trang bị này hiện đang trống."),
                ephemeral=True,
            )
            return
        await self._open_enhance_for_item(interaction, str(cur_eq["id"]))

    # --- Callbacks: Mode Chi Tiet ---

    async def _on_toggle_equip_selected(self, interaction: disnake.MessageInteraction):
        if not await ensure_pve_access(interaction):
            return
        it = self._find_item(self.selected_item_id)
        if it is None:
            self.mode = "kho"
            self.status_note = "Pháp Bảo này không còn trong kho."
            await self._render_update(interaction)
            return

        old_cp = int(self.char_state["stats"].combat_power)
        pve_db = self._db()
        lock = get_pve_user_lock(self.guild_id, self.author.id)
        async with lock:
            try:
                if it.get("equipped"):
                    res = await asyncio.to_thread(
                        pve_db.unequip_slot,
                        self.guild_id,
                        self.author.id,
                        str(it["slot"]),
                    )
                    new_cp = int(res["stats"].combat_power)
                    diff = new_cp - old_cp
                    diff_txt = f" (`{diff:+,}`)" if diff != 0 else ""
                    self.status_note = f"Đã tháo {format_item_label(it)} về kho • Chiến Lực: **{new_cp:,}**{diff_txt}"
                else:
                    res = await asyncio.to_thread(
                        pve_db.equip_item, self.guild_id, self.author.id, str(it["id"])
                    )
                    new_cp = int(res["stats"].combat_power)
                    diff = new_cp - old_cp
                    diff_txt = f" (`{diff:+,}`)" if diff != 0 else ""
                    extra = ""
                    if res["unequipped_offhand"] is not None:
                        extra = f" *(đã tự tháo Vũ Khí Phụ {format_item_label(res['unequipped_offhand'])})*"
                    self.status_note = f"Đã mặc {format_item_label(it)} • Chiến Lực: **{new_cp:,}**{diff_txt}{extra}"
            except EconomyError as exc:
                await interaction.response.send_message(
                    embed=warning_embed("Không thể thực hiện", str(exc)), ephemeral=True
                )
                return
            await self._reload_state()

        await self._render_update(interaction)

    async def _on_toggle_lock_selected(self, interaction: disnake.MessageInteraction):
        if not await ensure_pve_access(interaction):
            return
        if not self.selected_item_id:
            await interaction.response.defer()
            return
        pve_db = self._db()
        lock = get_pve_user_lock(self.guild_id, self.author.id)
        async with lock:
            try:
                updated = await asyncio.to_thread(
                    pve_db.toggle_lock_item,
                    self.guild_id,
                    self.author.id,
                    self.selected_item_id,
                )
            except EconomyError as exc:
                await interaction.response.send_message(
                    embed=warning_embed("Không thể thực hiện", str(exc)), ephemeral=True
                )
                return
            await self._reload_state()

        self.status_note = (
            "**Đã khóa bảo vệ** Pháp Bảo."
            if updated["locked"]
            else "**Đã mở khóa** Pháp Bảo."
        )
        await self._render_update(interaction)

    async def _on_enhance_selected(self, interaction: disnake.MessageInteraction):
        if not self.selected_item_id:
            await interaction.response.defer()
            return
        await self._open_enhance_for_item(interaction, self.selected_item_id)

    async def _on_request_dismantle(self, interaction: disnake.MessageInteraction):
        it = self._find_item(self.selected_item_id)
        if it is None or it.get("equipped") or it.get("locked"):
            await interaction.response.send_message(
                embed=warning_embed(
                    "Không thể Luyện Hóa",
                    "Không thể Luyện Hóa Pháp Bảo đang trang bị hoặc đang khóa.",
                ),
                ephemeral=True,
            )
            return
        self.confirm_dismantle = True
        self.status_note = None
        await self._render_update(interaction)

    async def _on_cancel_dismantle(self, interaction: disnake.MessageInteraction):
        self.confirm_dismantle = False
        self.status_note = "Đã hủy Luyện Hóa."
        await self._render_update(interaction)

    async def _on_confirm_dismantle(
        self, interaction: disnake.MessageInteraction, *, item_id: str
    ):
        if not await ensure_pve_access(interaction):
            return
        pve_db = self._db()
        lock = get_pve_user_lock(self.guild_id, self.author.id)
        async with lock:
            if not self.confirm_dismantle or self.selected_item_id != item_id:
                await interaction.response.defer()
                return
            try:
                res = await asyncio.to_thread(
                    pve_db.dismantle_items,
                    self.guild_id,
                    self.author.id,
                    item_id_or_prefix=item_id,
                )
            except EconomyError as exc:
                await interaction.response.send_message(
                    embed=warning_embed("Không thể Luyện Hóa", str(exc)), ephemeral=True
                )
                return
            await self._reload_state()

        stone_note = (
            f" + **{res['stones_refunded']:,} Huyền Thiết**"
            if res["stones_refunded"] > 0
            else ""
        )
        self.selected_item_id = None
        self.confirm_dismantle = False
        self.mode = "kho"
        self.status_note = f"Đã Luyện Hóa thành công → Nhận **+{res['dust_gained']:,} Linh Trần**{stone_note}."
        await self._render_update(interaction)


class QuickOpenEquipView(disnake.ui.View):
    """Nút mở nhanh Kho và Trang Bị sau khi tự mặc đồ."""

    def __init__(
        self,
        bot: commands.Bot,
        guild_id: int,
        author: disnake.abc.User,
        initial_slot: str = "weapon",
        pve_db: Any | None = None,
    ):
        super().__init__(timeout=90.0)
        self.bot = bot
        self.guild_id = int(guild_id)
        self.author = author
        self.initial_slot = initial_slot
        self.pve_db = pve_db

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.author.id:
            await interaction.response.send_message(
                embed=warning_embed(
                    "Không phải của bạn",
                    "Hãy dùng `/phapbao kho` để mở kho riêng.",
                    use_now=False,
                ),
                ephemeral=True,
            )
            return False
        return True

    @disnake.ui.button(label="Mở Bảng Mặc Đồ (7 Ô)", style=disnake.ButtonStyle.primary)
    async def open_equip_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        pve_db = self.pve_db or get_pve_db()
        char_state, all_items = await asyncio.to_thread(
            lambda: (
                pve_db.get_character_state(self.guild_id, self.author.id),
                pve_db.list_items(self.guild_id, self.author.id),
            )
        )
        view = PhapBaoInventoryView(
            self.bot,
            self.guild_id,
            self.author,
            char_state,
            all_items,
            mode="trangbi",
            selected_slot=self.initial_slot,
            pve_db=pve_db,
        )
        await interaction.response.edit_message(embed=view.build_embed(), view=view)
        self.stop()

    @disnake.ui.button(label="Mở Kho Pháp Bảo", style=disnake.ButtonStyle.secondary)
    async def open_kho_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        pve_db = self.pve_db or get_pve_db()
        char_state, all_items = await asyncio.to_thread(
            lambda: (
                pve_db.get_character_state(self.guild_id, self.author.id),
                pve_db.list_items(self.guild_id, self.author.id),
            )
        )
        view = PhapBaoInventoryView(
            self.bot,
            self.guild_id,
            self.author,
            char_state,
            all_items,
            mode="kho",
            pve_db=pve_db,
        )
        await interaction.response.edit_message(embed=view.build_embed(), view=view)
        self.stop()

    @disnake.ui.button(label="Tự Động Mặc Mạnh Nhất", style=disnake.ButtonStyle.success)
    async def auto_equip_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        if not await ensure_pve_access(interaction):
            return
        pve_db = self.pve_db or get_pve_db()
        lock = get_pve_user_lock(self.guild_id, self.author.id)
        async with lock:
            try:
                res = await asyncio.to_thread(
                    pve_db.auto_equip_best, self.guild_id, self.author.id
                )
            except EconomyError as exc:
                await interaction.response.send_message(
                    embed=warning_embed("Không thể tự động mặc", str(exc)),
                    ephemeral=True,
                )
                return
            char_state, all_items = await asyncio.to_thread(
                lambda: (
                    pve_db.get_character_state(self.guild_id, self.author.id),
                    pve_db.list_items(self.guild_id, self.author.id),
                )
            )
        view = PhapBaoInventoryView(
            self.bot,
            self.guild_id,
            self.author,
            char_state,
            all_items,
            mode="trangbi",
            selected_slot=self.initial_slot,
            pve_db=pve_db,
        )
        if res["changed"]:
            delta = int(res["combat_power_delta"])
            delta_txt = f" (`{delta:+,}`)" if delta != 0 else ""
            change_lines = format_auto_equip_change_lines(
                res["changes"], include_short_id=False
            )
            view.status_note = (
                f"**Tự Động Mặc Thành Công!** Đã cập nhật **{len(res['changes'])} ô** • "
                f"Chiến Lực: **{res['old_stats'].combat_power:,} → {res['stats'].combat_power:,}**{delta_txt}\n"
                + "\n".join(change_lines)
            )
        else:
            view.status_note = f"Bạn đang mặc bộ Pháp Bảo tối ưu nhất rồi! *(Chiến Lực: **{res['stats'].combat_power:,}**)*"
        await interaction.response.edit_message(embed=view.build_embed(), view=view)
        self.stop()


async def _ac_all_items(
    inter: disnake.ApplicationCommandInteraction, user_input: str
) -> dict[str, str]:
    return await autocomplete_user_items(inter, user_input)


async def _ac_unequipped_items(
    inter: disnake.ApplicationCommandInteraction, user_input: str
) -> dict[str, str]:
    return await autocomplete_user_items(inter, user_input, only_unequipped=True)


async def _ac_weapon_offhand_items(
    inter: disnake.ApplicationCommandInteraction, user_input: str
) -> dict[str, str]:
    return await autocomplete_user_items(
        inter, user_input, allowed_slots={"weapon", "offhand"}
    )


async def _ac_hoanhinh_types(
    inter: disnake.ApplicationCommandInteraction, user_input: str
) -> dict[str, str]:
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

    @commands.slash_command(
        name="phapbao", description="Kho Pháp Bảo, trang bị và Lò Rèn Trấn Yêu Tháp"
    )
    async def phapbao(self, inter: disnake.ApplicationCommandInteraction):
        pass

    @phapbao.sub_command(
        name="kho",
        description="Mở giao diện Kho Pháp Bảo & Trang Bị (lọc, xem, mặc/tháo, cường hóa, luyện hóa)",
    )
    async def kho(
        self,
        inter: disnake.ApplicationCommandInteraction,
        o: str = commands.Param(
            default=None, choices=SLOT_CHOICES, description="Lọc theo vị trí trang bị"
        ),
        pham: str = commands.Param(
            default=None, choices=RARITY_CHOICES, description="Lọc theo phẩm màu"
        ),
    ):
        if not await ensure_pve_access(inter, check_jail=False):
            return
        char_state, all_items = await asyncio.to_thread(
            lambda: (
                self.pve_db.get_character_state(inter.guild.id, inter.author.id),
                self.pve_db.list_items(inter.guild.id, inter.author.id),
            )
        )

        if not all_items:
            await inter.response.send_message(
                embed=info_embed(
                    f"Kho Pháp Bảo — {inter.author.display_name}",
                    "Kho Pháp Bảo của bạn hiện đang trống. Hãy dùng `/pve nhanvat` để nhập môn rồi đi `/pve sanyeu` hoặc `/pve khieuchien`!",
                    requester=inter.author,
                )
            )
            return

        view = PhapBaoInventoryView(
            self.bot,
            inter.guild.id,
            inter.author,
            char_state,
            all_items,
            mode="kho",
            slot_filter=o,
            rarity_filter=pham,
            pve_db=self.pve_db,
        )
        await inter.response.send_message(embed=view.build_embed(), view=view)

    @phapbao.sub_command(
        name="xem",
        description="Xem thông tin chi tiết, dòng Affix, so sánh & thao tác nhanh cho 1 Pháp Bảo",
    )
    async def xem(
        self,
        inter: disnake.ApplicationCommandInteraction,
        id: str = commands.Param(
            autocomplete=_ac_all_items, description="Mã ID ngắn (6 ký tự) của Pháp Bảo"
        ),
    ):
        if not await ensure_pve_access(inter, check_jail=False):
            return
        try:
            char_state = await asyncio.to_thread(
                self.pve_db.get_character_state, inter.guild.id, inter.author.id
            )
            item = await asyncio.to_thread(
                self.pve_db.get_item, inter.guild.id, inter.author.id, id
            )
            all_items = await asyncio.to_thread(
                self.pve_db.list_items, inter.guild.id, inter.author.id
            )
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return

        view = PhapBaoInventoryView(
            self.bot,
            inter.guild.id,
            inter.author,
            char_state,
            all_items,
            mode="chitiet",
            selected_slot=str(item["slot"]),
            selected_item_id=str(item["id"]),
            pve_db=self.pve_db,
        )
        await inter.response.send_message(embed=view.build_embed(), view=view)

    @phapbao.sub_command(
        name="chebo", description="Chế tạo một món theo bộ bằng Linh Văn Thạch"
    )
    async def chebo(
        self,
        inter: disnake.ApplicationCommandInteraction,
        bo: str = commands.Param(
            choices={
                "Sương Mai • 3 đá": "suong_mai",
                "Nhật Quang • 10 đá": "nhat_quang",
                "Thiên Hà • 25 đá": "thien_ha",
            }
        ),
        o: str = commands.Param(
            choices={
                "Mũ": "helmet",
                "Áo": "armor",
                "Giày": "boots",
                "Dây chuyền": "necklace",
            }
        ),
    ):
        if not await ensure_pve_access(inter):
            return
        try:
            item = await asyncio.to_thread(
                self.pve_db.craft_set_piece, inter.guild.id, inter.author.id, bo, o
            )
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return
        await inter.response.send_message(
            f"Đã chế tạo **{get_item_display_name(item)}**. Xem trong `/phapbao kho`."
        )

    @phapbao.sub_command(
        name="tumac",
        description="Tự động chọn và mặc bộ Pháp Bảo mạnh nhất trong kho (hỗ trợ Song Thủ & Bộ Set)",
    )
    async def tumac(
        self,
        inter: disnake.ApplicationCommandInteraction,
        uu_tien: str = commands.Param(
            default="combat_power",
            choices=AUTO_EQUIP_PRIORITY_CHOICES,
            description="Tiêu chí tối ưu trang bị (mặc định: Chiến Lực cao nhất)",
        ),
    ):
        if not await ensure_pve_access(inter):
            return
        lock = get_pve_user_lock(inter.guild.id, inter.author.id)
        async with lock:
            try:
                res = await asyncio.to_thread(
                    self.pve_db.auto_equip_best,
                    inter.guild.id,
                    inter.author.id,
                    priority=uu_tien,
                )
            except EconomyError as exc:
                await send_error(inter, str(exc))
                return

        gd = get_game_data()
        prio_lbl = AUTO_EQUIP_PRIORITY_LABELS.get(res["priority"], "Chiến Lực cao nhất")
        stats = res["stats"]
        old_stats = res["old_stats"]
        delta = int(res["combat_power_delta"])
        delta_txt = f" (`{delta:+,}`)" if delta != 0 else ""

        if not res["changed"]:
            view = QuickOpenEquipView(
                self.bot, inter.guild.id, inter.author, pve_db=self.pve_db
            )
            await inter.response.send_message(
                embed=info_embed(
                    "Đang Mặc Bộ Trang Bị Tối Ưu",
                    f"Tiêu chí: **{prio_lbl}**\n"
                    f"Bạn đã đang mặc tổ hợp Pháp Bảo tốt nhất trong kho rồi!\n"
                    f"Chiến Lực hiện tại: **{stats.combat_power:,}** "
                    f"(SL **{stats.hp:,}** • Công **{stats.atk:,}** • Thủ **{stats.def_:,}** • Tốc **{stats.spd}**).",
                    requester=inter.author,
                ),
                view=view,
            )
            return

        change_lines = format_auto_equip_change_lines(
            res["changes"], include_short_id=True
        )

        set_parts = [
            f"{gd.sets[sid]['name']} ({cnt}/4)"
            for sid, cnt in (stats.set_counts or {}).items()
            if cnt >= 2 and sid in gd.sets
        ]
        set_note = (
            f"\nHiệu ứng Bộ kích hoạt: **{', '.join(set_parts)}**" if set_parts else ""
        )

        view = QuickOpenEquipView(
            self.bot, inter.guild.id, inter.author, pve_db=self.pve_db
        )
        await inter.response.send_message(
            embed=success_embed(
                f"Tự Động Mặc Thành Công ({len(res['changes'])} ô)",
                f"Tiêu chí: **{prio_lbl}**\n"
                f"Chiến Lực: **{old_stats.combat_power:,} → {stats.combat_power:,}**{delta_txt}\n"
                f"Chỉ số: SL **{stats.hp:,}** • Công **{stats.atk:,}** • Thủ **{stats.def_:,}** • Tốc **{stats.spd}**"
                f"{set_note}\n\n" + "\n".join(change_lines),
                requester=inter.author,
            ),
            view=view,
        )

    @phapbao.sub_command(
        name="khoa", description="Khóa hoặc mở khóa Pháp Bảo để tránh Luyện Hóa nhầm"
    )
    async def khoa(
        self,
        inter: disnake.ApplicationCommandInteraction,
        id: str = commands.Param(
            autocomplete=_ac_all_items, description="Mã ID ngắn của Pháp Bảo"
        ),
    ):
        if not await ensure_pve_access(inter):
            return
        lock = get_pve_user_lock(inter.guild.id, inter.author.id)
        async with lock:
            try:
                item = await asyncio.to_thread(
                    self.pve_db.toggle_lock_item, inter.guild.id, inter.author.id, id
                )
            except EconomyError as exc:
                await send_error(inter, str(exc))
                return

        state_txt = "**Đã khóa** bảo vệ" if item["locked"] else "**Đã mở khóa**"
        await inter.response.send_message(
            embed=success_embed(
                "Cập nhật khóa Pháp Bảo",
                f"{format_item_label(item, include_short_id=True)} → {state_txt}.",
                requester=inter.author,
            )
        )

    @phapbao.sub_command(
        name="loren",
        description="Mở Lò Rèn để Cường Hóa, Tẩy Luyện, Tế Luyện, Khắc Linh Văn, Tinh Luyện Đỏ, Kế Thừa và Hoán Hình",
    )
    async def loren(
        self,
        inter: disnake.ApplicationCommandInteraction,
        id: str = commands.Param(
            default=None,
            autocomplete=_ac_all_items,
            description="Mã ID ngắn của Pháp Bảo muốn chọn sẵn (bỏ trống để chọn ngay trên bảng)",
        ),
    ):
        from cogs.PvE.forge_ui import UnifiedForgeView

        if not await ensure_pve_access(inter, check_jail=False):
            return
        initial_item_id: str | None = None
        if id:
            try:
                picked = await asyncio.to_thread(
                    self.pve_db.get_item, inter.guild.id, inter.author.id, id
                )
                initial_item_id = str(picked["id"])
            except EconomyError as exc:
                await send_error(inter, str(exc))
                return

        char_state, all_items = await asyncio.to_thread(
            lambda: (
                self.pve_db.get_character_state(inter.guild.id, inter.author.id),
                self.pve_db.list_items(inter.guild.id, inter.author.id),
            )
        )
        view = UnifiedForgeView(
            self.bot,
            inter.guild.id,
            inter.author,
            char_state,
            all_items,
            initial_item_id=initial_item_id,
            pve_db=self.pve_db,
        )
        await inter.response.send_message(embed=view.build_embed(), view=view)

    @phapbao.sub_command(
        name="tayluyen",
        description="Mài Giũa (đổi giá trị) hoặc Tẩy Luyện (đổi loại + giá trị) 1 dòng Affix",
    )
    async def tayluyen(
        self,
        inter: disnake.ApplicationCommandInteraction,
        id: str = commands.Param(
            autocomplete=_ac_all_items, description="Mã ID ngắn của Pháp Bảo"
        ),
        dong: int = commands.Param(
            ge=1, le=4, description="Số thứ tự dòng chỉ số cần tẩy (1..4)"
        ),
        kieu: str = commands.Param(
            choices={
                "Mài Giũa (giữ loại, roll lại số)": "mai_giua",
                "Tẩy Luyện (đổi cả loại + số)": "tay_luyen",
            },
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
                res = await asyncio.to_thread(
                    self.pve_db.reroll_item,
                    inter.guild.id,
                    inter.author.id,
                    id,
                    dong,
                    kieu,
                )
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

    @phapbao.sub_command(
        name="kethua",
        description="Chuyển toàn bộ cấp Cường Hóa sang Pháp Bảo mới cùng vị trí (món cũ bị Luyện Hóa)",
    )
    async def kethua(
        self,
        inter: disnake.ApplicationCommandInteraction,
        tu_id: str = commands.Param(
            autocomplete=_ac_unequipped_items,
            description="Mã ID Pháp Bảo nguồn (sẽ bị Luyện Hóa)",
        ),
        den_id: str = commands.Param(
            autocomplete=_ac_all_items,
            description="Mã ID Pháp Bảo đích nhận cấp Cường Hóa",
        ),
    ):
        if not await ensure_pve_access(inter):
            return
        lock = get_pve_user_lock(inter.guild.id, inter.author.id)
        async with lock:
            try:
                res = await asyncio.to_thread(
                    self.pve_db.transfer_item,
                    inter.guild.id,
                    inter.author.id,
                    tu_id,
                    den_id,
                )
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

    @phapbao.sub_command(
        name="luyenhoa",
        description="Phân giải Pháp Bảo lấy Linh Trần và hoàn 50% Huyền Thiết đã Cường Hóa",
    )
    async def luyenhoa(
        self,
        inter: disnake.ApplicationCommandInteraction,
        id: str = commands.Param(
            default=None,
            autocomplete=_ac_unequipped_items,
            description="Mã ID Pháp Bảo cần Luyện Hóa lẻ",
        ),
        pham: str = commands.Param(
            default=None,
            choices=DISMANTLE_RARITY_CHOICES,
            description="Hoặc chọn phẩm tối đa để Luyện Hóa hàng loạt (bỏ qua đồ mặc, khóa, Set, Unique)",
        ),
    ):
        if not await ensure_pve_access(inter):
            return
        if not id and not pham:
            await send_error(
                inter,
                "Hãy chọn `id` để Luyện Hóa 1 món hoặc chọn `pham` để Luyện Hóa hàng loạt.",
            )
            return
        if id and pham:
            await send_error(
                inter, "Chỉ chọn một trong hai: `id` (1 món) hoặc `pham` (hàng loạt)."
            )
            return

        if id:
            try:
                it = await asyncio.to_thread(
                    self.pve_db.get_item, inter.guild.id, inter.author.id, id
                )
            except EconomyError as exc:
                await send_error(inter, str(exc))
                return
            if it["equipped"] or it["locked"]:
                await send_error(
                    inter, "Không thể Luyện Hóa Pháp Bảo đang trang bị hoặc đang khóa."
                )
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
            embed=warning_embed(
                "Xác nhận Luyện Hóa Pháp Bảo", prompt, requester=inter.author
            ),
            view=view,
        )

    @phapbao.sub_command(
        name="hoanhinh",
        description="Đổi loại Vũ Khí Chính / Vũ Khí Phụ sang loại khác cùng ô (giữ phẩm, iLv, Cường Hóa)",
    )
    async def hoanhinh(
        self,
        inter: disnake.ApplicationCommandInteraction,
        id: str = commands.Param(
            autocomplete=_ac_weapon_offhand_items,
            description="Mã ID của Vũ Khí Chính hoặc Vũ Khí Phụ",
        ),
        loai: str = commands.Param(
            autocomplete=_ac_hoanhinh_types, description="Loại binh khí muốn đổi sang"
        ),
    ):
        if not await ensure_pve_access(inter):
            return
        lock = get_pve_user_lock(inter.guild.id, inter.author.id)
        async with lock:
            try:
                res = await asyncio.to_thread(
                    self.pve_db.hoanhinh_item, inter.guild.id, inter.author.id, id, loai
                )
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

    @phapbao.sub_command(
        name="morong", description="Mở rộng sức chứa Kho Pháp Bảo thêm +20 ô"
    )
    async def morong(self, inter: disnake.ApplicationCommandInteraction):
        if not await ensure_pve_access(inter):
            return
        lock = get_pve_user_lock(inter.guild.id, inter.author.id)
        async with lock:
            try:
                res = await asyncio.to_thread(
                    self.pve_db.expand_inventory, inter.guild.id, inter.author.id
                )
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
