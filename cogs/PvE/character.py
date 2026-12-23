"""Dịch vụ Hồ Sơ Tu Sĩ Trấn Yêu Tháp (`/pve nhanvat`), chọn Lưu Phái nhập môn và dùng Hồi Linh Đan."""

from __future__ import annotations

import asyncio

import disnake
from disnake.ext import commands

from pve.data import get_game_data
from utils.economy_db import EconomyError
from utils.pve_db import get_pve_db
from utils.pve_guide import PveGuideView, build_pve_guide_embed
from utils.pve_ui import (
    build_character_profile_embed,
    ensure_pve_access,
    get_pve_user_lock,
)
from utils.ui import Theme, disable_all_buttons, make_embed, send_error, success_embed, warning_embed


class InitialSchoolSelectView(disnake.ui.View):
    """Bảng chọn Lưu Phái lần đầu khi bước vào Trấn Yêu Tháp."""

    def __init__(self, guild_id: int, author: disnake.abc.User):
        super().__init__(timeout=180.0)
        self.guild_id = guild_id
        self.author = author
        gd = get_game_data()

        options: list[disnake.SelectOption] = []
        for sid, scfg in gd.schools.items():
            sig = scfg["signature"]
            options.append(
                disnake.SelectOption(
                    label=f"{scfg['name']} — {sig['name']}"[:100],
                    value=sid,
                    description=sig["description"][:100],
                )
            )

        self.select = disnake.ui.StringSelect(
            placeholder="Chọn Lưu Phái nhập môn Trấn Yêu Tháp...",
            options=options,
            min_values=1,
            max_values=1,
            row=0,
        )
        self.select.callback = self._on_select
        self.add_item(self.select)

        self.guide_btn = disnake.ui.Button(
            label="Cẩm Nang Tân Thủ",
            style=disnake.ButtonStyle.secondary,
            row=1,
        )
        self.guide_btn.callback = self._on_guide
        self.add_item(self.guide_btn)

    def build_intro_embed(self) -> disnake.Embed:
        gd = get_game_data()
        lines = [
            "*\"Yêu thú trấn dưới tháp ngàn năm. Người dùng binh khí, binh khí định chiêu thức.\"*\n",
            "Mọi Lưu Phái đều sử dụng được **toàn bộ 16 Vũ Khí Chính và 8 Vũ Khí Phụ**. "
            "Lưu Phái mang lại thiên hướng chỉ số nhẹ, **+8% Công** với họ vũ khí sở trường và **1 Bản Mệnh Thần Thông** riêng:",
        ]
        for scfg in gd.schools.values():
            sig = scfg["signature"]
            pas = scfg["passive"]
            lines.append(f"\n**{scfg['name']}** — Thần Thông: **{sig['name']}**\n• *{pas['name']}:* {pas['description']}")

        return make_embed(
            title="Nhập Môn Trấn Yêu Tháp — Chọn Lưu Phái",
            description="\n".join(lines),
            color=Theme.GOLD,
            footer="Chọn miễn phí lần đầu • Đổi Lưu Phái sau này dùng Chuyển Tu Đan (/shop)",
            requester=self.author,
        )

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.author.id:
            await interaction.response.send_message(
                embed=warning_embed("Không phải của bạn", "Hãy tự gõ `/pve nhanvat` để chọn Lưu Phái của riêng mình.", use_now=False),
                ephemeral=True,
            )
            return False
        return True

    async def _on_select(self, interaction: disnake.MessageInteraction):
        chosen = self.select.values[0]
        pve_db = get_pve_db()
        lock = get_pve_user_lock(self.guild_id, self.author.id)
        async with lock:
            try:
                char_state = await asyncio.to_thread(pve_db.choose_initial_school, self.guild_id, self.author.id, chosen)
            except EconomyError as exc:
                await interaction.response.send_message(embed=warning_embed("Không thể chọn", str(exc)), ephemeral=True)
                return

        disable_all_buttons(self)
        profile_view = CharacterProfileView(self.guild_id, self.author, self.author.id, char_state)
        embed = build_character_profile_embed(self.author, char_state, detailed=False, requester=self.author)
        await interaction.response.edit_message(embed=embed, view=profile_view)
        self.stop()

    async def _on_guide(self, interaction: disnake.MessageInteraction):
        g_view = PveGuideView(interaction.author.id, "tong_quan")
        await interaction.response.send_message(
            embed=build_pve_guide_embed("tong_quan", requester=interaction.author),
            view=g_view,
            ephemeral=True,
        )


class CharacterProfileView(disnake.ui.View):
    """Nút tương tác dưới Hồ Sơ Tu Sĩ: bật/tắt chỉ số chi tiết và dùng Hồi Linh Đan."""

    def __init__(
        self,
        guild_id: int,
        target: disnake.abc.User,
        viewer_id: int,
        char_state: dict,
    ):
        super().__init__(timeout=120.0)
        self.guild_id = guild_id
        self.target = target
        self.viewer_id = viewer_id
        self.char_state = char_state
        self.detailed = False
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        self.toggle_detail_btn.label = "Thu gọn chỉ số" if self.detailed else "Chỉ số chi tiết"
        is_owner = self.target.id == self.viewer_id
        pills = int(self.char_state.get("hoi_linh_dan", 0))
        self.use_pill_btn.label = f"Dùng Hồi Linh Đan ({pills})"
        self.use_pill_btn.disabled = (not is_owner) or (pills <= 0)
        self.equip_ui_btn.disabled = not is_owner
        self.forge_ui_btn.disabled = not is_owner
        chests_cnt = int(self.char_state.get("chests_total", 0) or 0)
        self.pve_tui_btn.label = f"Túi PvE ({chests_cnt} rương)" if chests_cnt > 0 else "Túi PvE"
        self.pve_tui_btn.disabled = not is_owner

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.viewer_id:
            await interaction.response.send_message(
                embed=warning_embed("Không phải bảng của bạn", "Hãy dùng `/pve nhanvat` để mở hồ sơ riêng.", use_now=False),
                ephemeral=True,
            )
            return False
        return True

    @disnake.ui.button(label="Chỉ số chi tiết", style=disnake.ButtonStyle.secondary, row=0)
    async def toggle_detail_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        self.detailed = not self.detailed
        self._sync_buttons()
        embed = build_character_profile_embed(
            self.target, self.char_state, detailed=self.detailed, requester=interaction.author
        )
        await interaction.response.edit_message(embed=embed, view=self)

    @disnake.ui.button(label="Dùng Hồi Linh Đan (0)", style=disnake.ButtonStyle.success, row=0)
    async def use_pill_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        pve_db = get_pve_db()
        lock = get_pve_user_lock(self.guild_id, interaction.author.id)
        async with lock:
            try:
                await asyncio.to_thread(pve_db.use_pve_resource_hoi_linh_dan, self.guild_id, interaction.author.id)
                self.char_state = await asyncio.to_thread(
                    pve_db.get_character_state, self.guild_id, interaction.author.id
                )
            except EconomyError as exc:
                await interaction.response.send_message(embed=warning_embed("Không thể sử dụng", str(exc)), ephemeral=True)
                return

        self._sync_buttons()
        embed = build_character_profile_embed(
            self.target, self.char_state, detailed=self.detailed, requester=interaction.author
        )
        await interaction.response.edit_message(embed=embed, view=self)
        await interaction.followup.send(
            embed=success_embed("Đã dùng Hồi Linh Đan", f"Linh Lực hiện tại: **{self.char_state['stamina']}/{self.char_state['stamina_max']}**."),
            ephemeral=True,
        )

    @disnake.ui.button(label="Kho & Mặc Đồ", style=disnake.ButtonStyle.primary, row=0)
    async def equip_ui_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        from cogs.PvE.phapbao import PhapBaoInventoryView

        pve_db = get_pve_db()
        char_state, all_items = await asyncio.to_thread(
            lambda: (
                pve_db.get_character_state(self.guild_id, interaction.author.id),
                pve_db.list_items(self.guild_id, interaction.author.id),
            )
        )
        inv_view = PhapBaoInventoryView(
            interaction.client,
            self.guild_id,
            interaction.author,
            char_state,
            all_items,
            mode="trangbi",
            pve_db=pve_db,
        )
        await interaction.response.send_message(embed=inv_view.build_embed(), view=inv_view)

    @disnake.ui.button(label="Túi PvE", style=disnake.ButtonStyle.primary, row=0)
    async def pve_tui_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        from utils.pve_chest_ui import PveInventoryView

        pve_db = get_pve_db()
        inv_state = await asyncio.to_thread(pve_db.get_pve_inventory, self.guild_id, interaction.author.id)
        tui_view = PveInventoryView(
            interaction.client,
            self.guild_id,
            interaction.author,
            interaction.author.id,
            inv_state,
            pve_db=pve_db,
        )
        await interaction.response.send_message(embed=tui_view.build_embed(), view=tui_view)

    @disnake.ui.button(label="Lò Rèn", style=disnake.ButtonStyle.success, row=1)
    async def forge_ui_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        from cogs.PvE.forge_ui import UnifiedForgeView

        pve_db = get_pve_db()
        char_state, all_items = await asyncio.to_thread(
            lambda: (
                pve_db.get_character_state(self.guild_id, interaction.author.id),
                pve_db.list_items(self.guild_id, interaction.author.id),
            )
        )
        forge_view = UnifiedForgeView(
            interaction.client,
            self.guild_id,
            interaction.author,
            char_state,
            all_items,
            pve_db=pve_db,
        )
        await interaction.response.send_message(embed=forge_view.build_embed(), view=forge_view)

    @disnake.ui.button(label="Cẩm Nang Tân Thủ", style=disnake.ButtonStyle.secondary, row=1)
    async def guide_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        g_view = PveGuideView(interaction.author.id, "tong_quan")
        await interaction.response.send_message(
            embed=build_pve_guide_embed("tong_quan", requester=interaction.author),
            view=g_view,
            ephemeral=True,
        )


class PveCharacter(commands.Cog):
    """Hồ sơ Tu Sĩ Trấn Yêu Tháp (gọi qua `/pve nhanvat`)."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.pve_db = get_pve_db()

    async def _run_nhanvat(self, inter: disnake.ApplicationCommandInteraction, member: disnake.Member | None):
        if not await ensure_pve_access(inter, check_jail=False):
            return
        target = member or inter.author
        if target.bot:
            await send_error(inter, "Bot không tu luyện trong Trấn Yêu Tháp.")
            return

        char_state = await asyncio.to_thread(self.pve_db.get_character_state, inter.guild.id, target.id)
        if not char_state["school_id"]:
            if target.id != inter.author.id:
                await send_error(inter, f"**{target.display_name}** chưa nhập môn Trấn Yêu Tháp.")
                return
            view = InitialSchoolSelectView(inter.guild.id, inter.author)
            await inter.response.send_message(embed=view.build_intro_embed(), view=view)
            return

        view = CharacterProfileView(inter.guild.id, target, inter.author.id, char_state)
        embed = build_character_profile_embed(target, char_state, detailed=False, requester=inter.author)
        await inter.response.send_message(embed=embed, view=view)


def setup(bot: commands.Bot):
    bot.add_cog(PveCharacter(bot))
