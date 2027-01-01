"""Cultivation & Khí Vận Cog: /khivan (/kv), /dotpha (/dp), /tuvi_top, and Kỳ Ngộ events."""

from __future__ import annotations

import asyncio
import random
from typing import Protocol

import disnake
from disnake.ext import commands

import config
from utils.audit_logger import emit_log
from utils.destiny_data import (
    ALL_DESTINIES,
    RARITY_META,
    DestinyDef,
    pick_ky_ngo_outcome,
    pick_ky_ngo_scenario,
    roll_breakthrough_choices,
    roll_innate_destinies,
)
from utils.economy_db import EconomyDB, EconomyError, fmt_coins, get_economy_db
from utils.ui import (
    Theme,
    UserLike,
    disable_all_buttons,
    info_embed,
    make_embed,
    send_error,
    success_embed,
    warning_embed,
)


class _HasEconomyDB(Protocol):
    bot: commands.Bot
    db: EconomyDB


def _fmt_destiny_line(d: DestinyDef | dict, prefix: str = "") -> str:
    if isinstance(d, dict):
        rar = d.get("rarity", "green")
        name = d.get("name", d.get("code", "?"))
        summary = d.get("summary", "")
        exp_ts = int(d.get("expires_at", 0) or 0)
    else:
        rar = d.rarity
        name = d.name
        summary = d.summary
        exp_ts = 0
    meta = RARITY_META.get(rar, RARITY_META["green"])
    exp_str = f" *(hết <t:{exp_ts}:R>)*" if exp_ts > 0 else ""
    return (
        f"{prefix}{meta['emoji']} **[{meta['label']}] {name}**{exp_str}\n↳ *{summary}*"
    )


def _progress_bar(cur: int, target: int, width: int = 14) -> str:
    if target <= 0:
        return "█" * width + " 100%"
    ratio = max(0.0, min(1.0, cur / target))
    filled = round(ratio * width)
    return f"`{'█' * filled}{'░' * (width - filled)}` **{ratio * 100:.1f}%**"


def _format_destiny_modifiers(mods: dict) -> str:
    """Render the combined active effects from innate, breakthrough, and acquired destinies."""
    labels = {
        "activity_coin_pct": "% coin Chat/Voice/Reaction",
        "exp_pct": "% Tu Vi nhận được",
        "work_reward_pct": "% thưởng /work",
        "daily_reward_pct": "% thưởng /daily",
        "work_cd_reduce_pct": "% giảm hồi chiêu /work",
        "rob_cd_reduce_pct": "% giảm hồi chiêu /rob",
        "rob_chance_bonus": "% tỉ lệ /rob",
        "rob_fine_delta_pct": "% thay đổi tiền phạt /rob",
        "rob_defense_reduce_pct": "% giảm tiền bị cướp",
        "rob_vulnerability_bonus": "% tỉ lệ bị cướp (/rob)",
        "bank_cap_pct": "% trần Ngân hàng",
        "bank_pct_bonus": "% hạn mức Ngân hàng",
        "bank_fee_reduce_pct": "% giảm phí rút Bank",
        "pay_tax_reduce_pct": "% giảm thuế /pay",
        "shop_discount_pct": "% giảm giá Shop",
        "pve_cashback_pct": "% hoàn tiền thua PvE",
        "buff_duration_pct": "% thời lượng bùa Shop",
        "ky_ngo_good_bonus_pct": "% cơ hội Kỳ Ngộ tốt",
        "ky_ngo_debuff_reduce_pct": "% giảm Kỳ Ngộ xấu",
        "voice_group_bonus_pct": "% thưởng Voice nhóm",
    }
    lines = [
        f"• **{int(mods.get(key, 0)):+d}{label}**"
        for key, label in labels.items()
        if int(mods.get(key, 0)) != 0
    ]

    cashback_cap = int(mods.get("pve_cashback_cap", 0))
    if cashback_cap:
        lines.append(f"• **{fmt_coins(cashback_cap)}** giới hạn hoàn tiền PvE mỗi ván")

    special_effects = {
        "has_daily_reversal": "Tự hoàn cược PvE 1 lần/ngày",
        "has_hap_tinh": "Nhận 150 Tu Vi khi bị /rob",
        "has_than_tai_streak": "Thưởng Hộp Quà mỗi chuỗi /daily chia hết cho 5",
        "has_bach_chien": "Thưởng chuỗi thắng PvE",
    }
    lines.extend(
        f"• {label}" for key, label in special_effects.items() if mods.get(key)
    )
    return (
        "\n".join(lines)
        if lines
        else "*(Chưa có chỉ số cộng thêm từ Khí Vận / Nghịch Thiên / Kỳ Ngộ)*"
    )


class InnateInitView(disnake.ui.View):
    """Interactive 3-roll selector for first-time Tiên Thiên Khí Vận initialization."""

    def __init__(
        self,
        cog: _HasEconomyDB,
        guild_id: int,
        user: UserLike,
        candidates: list[DestinyDef],
        rolls_left: int,
    ):
        super().__init__(timeout=180.0)
        self.cog = cog
        self.guild_id = guild_id
        self.user = user
        self.candidates = candidates
        self.rolls_left = rolls_left
        self.reroll_btn.label = f"Roll lại ({rolls_left} lượt miễn phí)"
        self.reroll_btn.disabled = rolls_left <= 0

    def build_embed(self) -> disnake.Embed:
        lines = [
            _fmt_destiny_line(d, f"`#{idx + 1}` ")
            for idx, d in enumerate(self.candidates)
        ]
        return make_embed(
            title="Đoán Mệnh — Chọn 3 Tiên Thiên Khí Vận",
            description=(
                "Chào mừng bạn bước vào con đường Tu Luyện!\n"
                "Hãy chọn **Chốt bộ Khí Vận này** hoặc bấm **Roll lại** nếu chưa ưng ý.\n\n"
                + "\n\n".join(lines)
            ),
            color=Theme.GOLD,
            author=self.user,
            footer="Có thể tẩy đổi sau này bằng Tẩy Tủy Đan hoặc Định Mệnh Thạch trong /shop view",
        )

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.user.id:
            await interaction.response.send_message(
                embed=warning_embed(
                    "Không phải bảng của bạn",
                    "Hãy tự chạy `/khivan` nhé.",
                    use_now=False,
                ),
                ephemeral=True,
            )
            return False
        return True

    @disnake.ui.button(label="Chốt bộ Khí Vận này", style=disnake.ButtonStyle.success)
    async def confirm_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        entries = [
            (idx, d.code, d.rarity, False) for idx, d in enumerate(self.candidates)
        ]
        try:
            await asyncio.to_thread(
                self.cog.db.confirm_innate_draft,
                self.guild_id,
                self.user.id,
                entries,
            )
        except EconomyError as exc:
            disable_all_buttons(self)
            await interaction.response.edit_message(view=self)
            await interaction.followup.send(
                embed=info_embed("Đã xác định Tiên Thiên", str(exc)), ephemeral=True
            )
            self.stop()
            return

        disable_all_buttons(self)
        lines = [
            _fmt_destiny_line(d, f"`Slot {idx + 1}` ")
            for idx, d in enumerate(self.candidates)
        ]
        embed = success_embed(
            "Đã Xác Định Tiên Thiên Khí Vận!",
            "\n\n".join(lines)
            + "\n\n*Dùng `/khivan` để xem đầy đủ Cảnh Giới & Tu Vi của bạn!*",
            requester=self.user,
        )
        await interaction.response.edit_message(embed=embed, view=self)
        self.stop()

    @disnake.ui.button(label="Roll lại", style=disnake.ButtonStyle.primary)
    async def reroll_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        if self.rolls_left <= 0:
            button.disabled = True
            await interaction.response.edit_message(view=self)
            return
        new_candidates = roll_innate_destinies(3)
        entries = [
            (idx, d.code, d.rarity, False) for idx, d in enumerate(new_candidates)
        ]
        try:
            free_left = await asyncio.to_thread(
                self.cog.db.save_innate_draft,
                self.guild_id,
                self.user.id,
                entries,
                decrement_free=True,
            )
        except EconomyError as exc:
            disable_all_buttons(self)
            await interaction.response.edit_message(view=self)
            await interaction.followup.send(
                embed=warning_embed("Không thể Roll lại", str(exc), use_now=False),
                ephemeral=True,
            )
            self.stop()
            return

        self.candidates = new_candidates
        self.rolls_left = free_left
        button.label = f"Roll lại ({self.rolls_left} lượt miễn phí)"
        button.disabled = self.rolls_left <= 0
        await interaction.response.edit_message(embed=self.build_embed(), view=self)


class TayTuyChooseView(disnake.ui.View):
    """Choose between applying the newly rolled 3 innate destinies or keeping the old 3."""

    def __init__(
        self,
        cog: _HasEconomyDB,
        guild_id: int,
        user: UserLike,
        old_innate: list[dict],
        new_innate: list[dict],
        *,
        pity_after: int,
        guarantee: bool = False,
        resumed: bool = False,
    ):
        super().__init__(timeout=180.0)
        self.cog = cog
        self.guild_id = guild_id
        self.user = user
        self.old_innate = old_innate
        self.new_innate = new_innate
        self.pity_after = pity_after
        self.guarantee = guarantee
        self.resumed = resumed
        self.resolved = False
        self.message: disnake.Message | None = None

    def build_embed(self, *, timed_out: bool = False) -> disnake.Embed:
        if timed_out:
            desc = (
                "Đã hết thời gian lựa chọn — **bộ Tiên Thiên cũ vẫn đang được giữ nguyên**.\n"
                "Hãy dùng lại `/use tay_tuy_dan` để mở lại bảng chọn này *(không tốn thêm Tẩy Tủy Đan)*."
            )
            color = Theme.WARNING
        else:
            if self.resumed:
                note = "*Khôi phục bộ Tẩy Tủy chưa chọn trước đó (không tốn thêm Tẩy Tủy Đan).*"
            elif self.guarantee:
                note = "*Bảo hiểm 10 lần đã kích hoạt — chắc chắn có Cam/Đỏ!*"
            else:
                note = f"*(Bảo hiểm Cam/Đỏ tiếp theo: {self.pity_after}/10)*"
            desc = (
                "So sánh bộ Tiên Thiên mới với bộ hiện tại rồi chọn **Lấy bộ mới** hoặc **Giữ bộ cũ**.\n"
                + note
            )
            color = Theme.GOLD

        embed = make_embed(
            title="Tẩy Tủy Đan — Chọn Bộ Tiên Thiên Khí Vận",
            description=desc,
            color=color,
            author=self.user,
            footer=f"Bảo hiểm Cam/Đỏ: {self.pity_after}/10 • Đan đã tiêu thụ khi roll",
        )
        old_lines = [
            _fmt_destiny_line(d, f"`Slot {idx + 1}` ")
            for idx, d in enumerate(self.old_innate)
        ]
        new_lines = [
            _fmt_destiny_line(d, f"`Slot {idx + 1}` ")
            for idx, d in enumerate(self.new_innate)
        ]
        embed.add_field(
            name="Bộ hiện tại (Giữ bộ cũ)",
            value="\n\n".join(old_lines) if old_lines else "*(Không có)*",
            inline=False,
        )
        embed.add_field(
            name="Bộ mới vừa Tẩy Tủy (Lấy bộ mới)",
            value="\n\n".join(new_lines) if new_lines else "*(Không có)*",
            inline=False,
        )
        return embed

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.user.id:
            await interaction.response.send_message(
                embed=warning_embed(
                    "Không phải bảng của bạn",
                    "Đây là giao diện Tẩy Tủy Đan của người khác.",
                    use_now=False,
                ),
                ephemeral=True,
            )
            return False
        return True

    async def _finalize(
        self, interaction: disnake.MessageInteraction, *, keep_new: bool
    ) -> None:
        if self.resolved:
            await interaction.response.send_message(
                embed=info_embed(
                    "Đã xử lý", "Lựa chọn Tẩy Tủy này đã được xác nhận trước đó."
                ),
                ephemeral=True,
            )
            return
        self.resolved = True
        expected_codes = [d["code"] for d in self.new_innate]
        try:
            res = await asyncio.to_thread(
                self.cog.db.resolve_tay_tuy_reroll,
                self.guild_id,
                self.user.id,
                keep_new=keep_new,
                expected_codes=expected_codes,
            )
        except EconomyError as exc:
            disable_all_buttons(self)
            await interaction.response.edit_message(view=self)
            await interaction.followup.send(
                embed=info_embed("Không thể xác nhận", str(exc)), ephemeral=True
            )
            self.stop()
            return

        disable_all_buttons(self)
        lines = [
            _fmt_destiny_line(d, f"`Slot {idx + 1}` ")
            for idx, d in enumerate(res["innate"])
        ]
        pity_txt = f"\n\n*(Bảo hiểm Cam/Đỏ tiếp theo: {res['pity_after']}/10)*"
        if keep_new:
            embed = success_embed(
                "Tẩy Tủy Thành Công — Đã Nhận Bộ Mới!",
                "\n\n".join(lines) + pity_txt,
                requester=self.user,
            )
        else:
            embed = info_embed(
                "Tẩy Tủy Hoàn Tất — Đã Giữ Bộ Cũ",
                "Bạn đã từ chối bộ 3 mới và giữ nguyên 3 Tiên Thiên Khí Vận hiện tại:\n\n"
                + "\n\n".join(lines)
                + pity_txt,
                requester=self.user,
            )
        await interaction.response.edit_message(embed=embed, view=self)
        self.stop()

    @disnake.ui.button(label="Lấy bộ mới", style=disnake.ButtonStyle.success)
    async def accept_new_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        await self._finalize(interaction, keep_new=True)

    @disnake.ui.button(label="Giữ bộ cũ", style=disnake.ButtonStyle.secondary)
    async def keep_old_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        await self._finalize(interaction, keep_new=False)

    async def on_timeout(self) -> None:
        if self.resolved:
            return
        disable_all_buttons(self)
        if self.message is not None:
            try:
                await self.message.edit(
                    embed=self.build_embed(timed_out=True), view=self
                )
            except (disnake.Forbidden, disnake.HTTPException):
                pass


class LockSlotView(disnake.ui.View):
    """Select 1–2 innate slots to keep when consuming Định Mệnh Thạch."""

    def __init__(
        self,
        cog: _HasEconomyDB,
        guild_id: int,
        user: UserLike,
        current_innate: list[dict],
        pity_counter: int,
    ):
        super().__init__(timeout=120.0)
        self.cog = cog
        self.guild_id = guild_id
        self.user = user
        self.current_innate = current_innate
        self.pity_counter = pity_counter
        self.locked_indices: set[int] = set()
        self._sync_buttons()

    def _sync_buttons(self):
        btns = [self.slot1_btn, self.slot2_btn, self.slot3_btn]
        for idx, btn in enumerate(btns):
            is_locked = idx in self.locked_indices
            name = (
                self.current_innate[idx]["name"]
                if idx < len(self.current_innate)
                else f"Slot {idx + 1}"
            )
            btn.label = f"{'🔒 Đã khóa' if is_locked else '🔓 Mở'}: {name[:24]}"
            btn.style = (
                disnake.ButtonStyle.primary
                if is_locked
                else disnake.ButtonStyle.secondary
            )
        self.roll_btn.disabled = (
            len(self.locked_indices) == 0 or len(self.locked_indices) >= 3
        )

    def build_embed(self) -> disnake.Embed:
        lines = []
        for idx, item in enumerate(self.current_innate):
            lock_tag = (
                " 🔒 *(Giữ lại)*"
                if idx in self.locked_indices
                else " 🎲 *(Sẽ Roll mới)*"
            )
            lines.append(_fmt_destiny_line(item, f"`Slot {idx + 1}`{lock_tag}\n"))
        return make_embed(
            title="Định Mệnh Thạch — Chọn Slot Muốn Khóa",
            description=(
                "Chọn **1 hoặc 2 Tiên Thiên Khí Vận** muốn giữ lại, rồi bấm **Xác nhận Roll lại**.\n\n"
                + "\n\n".join(lines)
            ),
            color=Theme.INFO,
            author=self.user,
            footer=f"Bảo hiểm Cam/Đỏ: {self.pity_counter}/10",
        )

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.user.id:
            await interaction.response.send_message(
                embed=warning_embed(
                    "Không phải bảng của bạn",
                    "Đây là giao diện Định Mệnh Thạch của người khác.",
                    use_now=False,
                ),
                ephemeral=True,
            )
            return False
        return True

    def _toggle_slot(self, idx: int):
        if idx in self.locked_indices:
            self.locked_indices.remove(idx)
        elif len(self.locked_indices) < 2:
            self.locked_indices.add(idx)
        self._sync_buttons()

    @disnake.ui.button(label="Slot 1", style=disnake.ButtonStyle.secondary, row=0)
    async def slot1_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        self._toggle_slot(0)
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @disnake.ui.button(label="Slot 2", style=disnake.ButtonStyle.secondary, row=0)
    async def slot2_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        self._toggle_slot(1)
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @disnake.ui.button(label="Slot 3", style=disnake.ButtonStyle.secondary, row=0)
    async def slot3_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        self._toggle_slot(2)
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @disnake.ui.button(
        label="Xác nhận Roll lại", style=disnake.ButtonStyle.success, row=1
    )
    async def roll_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        if not self.locked_indices or len(self.locked_indices) >= 3:
            await interaction.response.send_message(
                embed=warning_embed(
                    "Chưa hợp lệ",
                    "Hãy khóa 1 hoặc 2 slot trước khi roll.",
                    use_now=False,
                ),
                ephemeral=True,
            )
            return
        consumed = await asyncio.to_thread(
            self.cog.db.consume_inventory_by_effect,
            self.guild_id,
            self.user.id,
            "dinh_menh_thach",
        )
        if not consumed:
            await interaction.response.send_message(
                embed=warning_embed(
                    "Không đủ vật phẩm",
                    "Bạn không còn **Định Mệnh Thạch** trong túi đồ.",
                    use_now=False,
                ),
                ephemeral=True,
            )
            return

        locked_codes = {
            self.current_innate[idx]["code"]
            for idx in self.locked_indices
            if idx < len(self.current_innate)
        }
        unlocked_slots = [
            idx
            for idx in range(len(self.current_innate))
            if idx not in self.locked_indices
        ]
        guarantee = self.pity_counter >= 10
        rolled = roll_innate_destinies(
            len(unlocked_slots),
            exclude_codes=locked_codes,
            guarantee_orange_plus=guarantee,
        )

        new_entries: list[tuple[int, str, str, bool]] = []
        display_lines: list[str] = []
        hit_high = any(d.rarity in ("orange", "red") for d in rolled)
        roll_iter = iter(rolled)
        for idx in range(len(self.current_innate)):
            if idx in self.locked_indices:
                old = self.current_innate[idx]
                new_entries.append((idx, old["code"], old["rarity"], True))
                display_lines.append(_fmt_destiny_line(old, f"`Slot {idx + 1}` 🔒 "))
            else:
                d = next(roll_iter)
                new_entries.append((idx, d.code, d.rarity, False))
                display_lines.append(_fmt_destiny_line(d, f"`Slot {idx + 1}` 🆕 "))

        await asyncio.to_thread(
            self.cog.db.save_innate_destinies,
            self.guild_id,
            self.user.id,
            new_entries,
            decrement_free=False,
            pity_action="reset" if hit_high else "increment",
        )

        disable_all_buttons(self)
        pity_note = " *(Bảo hiểm Cam/Đỏ đã kích hoạt!)*" if guarantee else ""
        embed = success_embed(
            "Định Mệnh Thạch Thành Công!",
            "\n\n".join(display_lines) + pity_note,
            requester=self.user,
        )
        await interaction.response.edit_message(embed=embed, view=self)
        self.stop()


class BreakthroughChooseView(disnake.ui.View):
    """Choose 1 of 3 Nghịch Thiên Cải Mệnh cards for /dotpha or Cải Mệnh Phù replacement."""

    def __init__(
        self,
        cog: _HasEconomyDB,
        guild_id: int,
        user: UserLike,
        choices: list[DestinyDef],
        *,
        replace_slot_idx: int | None = None,
    ):
        super().__init__(timeout=180.0)
        self.cog = cog
        self.guild_id = guild_id
        self.user = user
        self.choices = choices
        self.replace_slot_idx = replace_slot_idx

        for idx, d in enumerate(choices):
            btn = disnake.ui.Button(
                label=f"Chọn #{idx + 1}: {d.name[:32]}",
                style=disnake.ButtonStyle.danger
                if d.rarity == "red"
                else (
                    disnake.ButtonStyle.success
                    if d.rarity == "orange"
                    else disnake.ButtonStyle.primary
                ),
            )
            btn.callback = self._make_cb(d)
            self.add_item(btn)

    def _make_cb(self, destiny: DestinyDef):
        async def _cb(interaction: disnake.MessageInteraction):
            if interaction.author.id != self.user.id:
                await interaction.response.send_message(
                    embed=warning_embed(
                        "Không phải lựa chọn của bạn",
                        "Hãy tự chạy `/dotpha` hoặc `/use`.",
                        use_now=False,
                    ),
                    ephemeral=True,
                )
                return

            if self.replace_slot_idx is not None:
                consumed = await asyncio.to_thread(
                    self.cog.db.consume_inventory_by_effect,
                    self.guild_id,
                    self.user.id,
                    "cai_menh_phu",
                )
                if not consumed:
                    await interaction.response.send_message(
                        embed=warning_embed(
                            "Không đủ vật phẩm",
                            "Bạn không còn **Cải Mệnh Phù** trong túi đồ.",
                            use_now=False,
                        ),
                        ephemeral=True,
                    )
                    return
                try:
                    await asyncio.to_thread(
                        self.cog.db.replace_breakthrough_destiny,
                        self.guild_id,
                        self.user.id,
                        self.replace_slot_idx,
                        destiny.code,
                    )
                except EconomyError as exc:
                    await interaction.response.send_message(
                        embed=warning_embed("Không thể đổi", str(exc), use_now=False),
                        ephemeral=True,
                    )
                    return

                disable_all_buttons(self)
                embed = success_embed(
                    "Cải Mệnh Thành Công!",
                    f"Slot Nghịch Thiên `#{self.replace_slot_idx + 1}` đã đổi thành:\n\n{_fmt_destiny_line(destiny)}",
                    requester=self.user,
                )
                await interaction.response.edit_message(embed=embed, view=self)
                self.stop()
                return

            # Normal breakthrough via /dotpha
            try:
                res = await asyncio.to_thread(
                    self.cog.db.perform_breakthrough,
                    self.guild_id,
                    self.user.id,
                    destiny.code,
                )
            except EconomyError as exc:
                await interaction.response.send_message(
                    embed=warning_embed("Độ kiếp thất bại", str(exc), use_now=False),
                    ephemeral=True,
                )
                return

            disable_all_buttons(self)

            realm = res["realm"]
            bonus_txt = (
                "\n🎁 Phần thưởng cảnh giới tối thượng: Tặng kèm **1x Cải Mệnh Phù** trong `/inventory`!"
                if res.get("bonus_cai_menh_phu")
                else ""
            )
            slot_txt = (
                f"**Nghịch Thiên Cải Mệnh mới:**\n{_fmt_destiny_line(destiny)}"
                if res.get("gained_slot")
                else f"**Hộ Đạo Ý Chí:** Đạt cảnh giới tối thượng **{realm['name']}**!"
            )
            embed = make_embed(
                title=f"Đột Phá Thành Công — {realm['badge']} {realm['name']}!",
                description=(
                    f"{self.user.mention} đã vượt qua thiên kiếp, chính thức bước vào cảnh giới **{realm['name']}**!\n"
                    f"Phí độ kiếp: **{fmt_coins(res['fee'])}** • Ví còn lại: **{fmt_coins(res['balance_after'])}**\n\n"
                    f"{slot_txt}{bonus_txt}"
                ),
                color=int(realm["color"].lstrip("#"), 16),
                requester=self.user,
            )
            await interaction.response.edit_message(embed=embed, view=self)
            self.stop()

            await emit_log(
                self.cog.bot,
                guild_id=self.guild_id,
                category="economy",
                action="cultivation_breakthrough",
                level="info",
                actor=self.user,
                channel=interaction.channel,
                title=f"Đột phá cảnh giới {realm['name']}",
                summary=f"{self.user.display_name} đột phá {realm['name']} (phí {fmt_coins(res['fee'])}), chọn {destiny.name}.",
                details={
                    "realm": realm["name"],
                    "destiny": destiny.code,
                    "fee": res["fee"],
                },
                respect_ignore_user=False,
            )

        return _cb


class CaiMenhSlotSelectView(disnake.ui.View):
    """Select which existing Nghịch Thiên slot to reroll with Cải Mệnh Phù."""

    def __init__(
        self,
        cog: _HasEconomyDB,
        guild_id: int,
        user: UserLike,
        bt_list: list[dict],
    ):
        super().__init__(timeout=120.0)
        self.cog = cog
        self.guild_id = guild_id
        self.user = user
        self.bt_list = bt_list
        for idx, item in enumerate(bt_list[:25]):
            slot_idx = int(item["slot_idx"])
            btn = disnake.ui.Button(
                label=f"Đổi Slot #{slot_idx + 1}: {item['name'][:28]}",
                style=disnake.ButtonStyle.primary,
                row=idx // 3,
            )
            btn.callback = self._make_slot_cb(slot_idx, item["code"])
            self.add_item(btn)

    def _make_slot_cb(self, slot_idx: int, current_code: str):
        async def _cb(interaction: disnake.MessageInteraction):
            if interaction.author.id != self.user.id:
                await interaction.response.send_message(
                    embed=warning_embed(
                        "Không phải của bạn",
                        "Đây là giao diện Cải Mệnh Phù của người khác.",
                        use_now=False,
                    ),
                    ephemeral=True,
                )
                return
            owned_codes = {b["code"] for b in self.bt_list}
            choices = roll_breakthrough_choices(exclude_codes=owned_codes, count=3)
            if not choices:
                choices = roll_breakthrough_choices(
                    exclude_codes={current_code}, count=3
                )
            lines = [
                _fmt_destiny_line(d, f"`#{idx + 1}` ") for idx, d in enumerate(choices)
            ]
            embed = make_embed(
                title=f"Cải Mệnh Phù — Chọn Dòng Mới Cho Slot #{slot_idx + 1}",
                description="\n\n".join(lines),
                color=Theme.GOLD,
                author=self.user,
            )
            next_view = BreakthroughChooseView(
                self.cog, self.guild_id, self.user, choices, replace_slot_idx=slot_idx
            )
            await interaction.response.edit_message(embed=embed, view=next_view)
            self.stop()

        return _cb


class KyNgoEventView(disnake.ui.View):
    """Interactive 2-choice Kỳ Ngộ encounter granting Hậu Thiên Khí Vận, EXP, or coins."""

    def __init__(
        self,
        cog: _HasEconomyDB,
        guild_id: int,
        user: UserLike,
        scenario: dict,
    ):
        super().__init__(timeout=60.0)
        self.cog = cog
        self.guild_id = guild_id
        self.user = user
        self.scenario = scenario
        self.resolved = False
        self.opt_a_btn.label = scenario["opt_a"]["label"][:80]
        self.opt_b_btn.label = scenario["opt_b"]["label"][:80]

    def build_embed(self) -> disnake.Embed:
        return make_embed(
            title=self.scenario["title"],
            description=(
                f"{self.user.mention} gặp được một sự kiện kỳ ngộ bất ngờ!\n\n"
                f"{self.scenario['description']}\n\n*Hãy chọn hướng xử lý trong vòng 60 giây:*"
            ),
            color=Theme.GOLD,
            author=self.user,
        )

    async def _resolve(self, interaction: disnake.MessageInteraction, opt_key: str):
        if self.resolved:
            return
        if interaction.author.id != self.user.id:
            await interaction.response.send_message(
                embed=warning_embed(
                    "Không phải cơ duyên của bạn",
                    "Kỳ ngộ này thuộc về người khác.",
                    use_now=False,
                ),
                ephemeral=True,
            )
            return

        opt = self.scenario[opt_key]
        cost = int(opt.get("cost", 0) or 0)
        if cost > 0:
            try:
                await asyncio.to_thread(
                    self.cog.db.debit,
                    self.guild_id,
                    self.user.id,
                    cost,
                    tx_type="ky_ngo_cost",
                    source="ky_ngo",
                )
            except EconomyError as exc:
                await interaction.response.send_message(
                    embed=warning_embed("Không đủ coin", str(exc), use_now=False),
                    ephemeral=True,
                )
                return

        self.resolved = True
        disable_all_buttons(self)

        mods = await asyncio.to_thread(
            self.cog.db.get_destiny_modifiers, self.guild_id, self.user.id
        )
        outcome = pick_ky_ngo_outcome(
            opt,
            good_bonus_pct=int(mods.get("ky_ngo_good_bonus_pct", 0)),
            debuff_reduce_pct=int(mods.get("ky_ngo_debuff_reduce_pct", 0)),
        )

        exp_gain = int(outcome.get("exp", 0) or 0)
        coin_gain = int(outcome.get("coins", 0) or 0)
        d_code = outcome.get("destiny")
        if outcome.get("share"):
            members = await asyncio.to_thread(
                self.cog.db.start_work_group, self.guild_id, self.user.id
            )
            outcome = {
                **outcome,
                "text": (
                    "Trong 6 giờ, chia đều thưởng /work cùng "
                    + " và ".join(f"<@{m}>" for m in members)
                )
                if members
                else "Bạn đang có nhóm hoặc không đủ hai người hoạt động hôm nay.",
            }
        if outcome.get("merchant"):
            await asyncio.to_thread(
                self.cog.db.set_timed_buff,
                self.guild_id,
                self.user.id,
                "wandering_merchant",
                7200,
                meta={"purchased_item_ids": []},
                stack=False,
            )

        if exp_gain > 0:
            await asyncio.to_thread(
                self.cog.db.add_cultivation_exp, self.guild_id, self.user.id, exp_gain
            )
        if coin_gain > 0:
            await asyncio.to_thread(
                self.cog.db.credit,
                self.guild_id,
                self.user.id,
                coin_gain,
                tx_type="ky_ngo_reward",
                source="ky_ngo",
            )
        if d_code:
            await asyncio.to_thread(
                self.cog.db.add_acquired_destiny, self.guild_id, self.user.id, d_code
            )

        d_def = ALL_DESTINIES.get(d_code) if d_code else None
        color = Theme.WARNING if (d_def and d_def.rarity == "gray") else Theme.SUCCESS
        embed = make_embed(
            title=f"{self.scenario['title']} — Kết Quả",
            description=outcome["text"],
            color=color,
            author=self.user,
        )
        await interaction.response.edit_message(embed=embed, view=self)
        self.stop()

    @disnake.ui.button(label="Lựa chọn A", style=disnake.ButtonStyle.primary)
    async def opt_a_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        await self._resolve(interaction, "opt_a")

    @disnake.ui.button(label="Lựa chọn B", style=disnake.ButtonStyle.secondary)
    async def opt_b_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        await self._resolve(interaction, "opt_b")


class CultivationCommands(commands.Cog):
    """Khí Vận, Cảnh Giới Tu Luyện & Kỳ Ngộ commands."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.db = get_economy_db()

    async def _ensure_enabled(
        self, inter: disnake.ApplicationCommandInteraction
    ) -> bool:
        if inter.guild is None:
            await send_error(inter, "Lệnh này chỉ hoạt động trong server.")
            return False
        if not config.is_feature_enabled(
            "economy", True
        ) or not config.is_feature_enabled("cultivation", True):
            await send_error(
                inter,
                "Hệ thống Khí Vận & Tu Luyện hiện đang tạm tắt.",
                title="Tính năng đang tắt",
            )
            return False
        ch_err = config.check_economy_channel_access(getattr(inter, "channel", None))
        if ch_err:
            await send_error(inter, ch_err, title="Kênh bị giới hạn lệnh Economy")
            return False
        return True

    async def maybe_trigger_ky_ngo(
        self,
        channel,
        guild_id: int,
        member: disnake.abc.User,
        *,
        source: str,
    ) -> bool:
        """Roll chance to spawn a Kỳ Ngộ encounter in `channel`. Returns True if spawned."""
        if channel is None or not config.is_feature_enabled("cultivation", True):
            return False
        cult_cfg = config.get_setting("CULTIVATION_CONFIG", {}) or {}
        chance_key = {
            "chat": "chat_event_chance",
            "work": "work_event_chance",
            "daily": "daily_event_chance",
            "hunt": "hunt_event_chance",
        }.get(source, "chat_event_chance")
        chance = float(cult_cfg.get(chance_key, 0.5))
        if chance <= 0 or random.uniform(0.0, 100.0) > chance:
            return False

        cd_sec = int(cult_cfg.get("event_cooldown_sec", 21600))
        can_run = await asyncio.to_thread(
            self.db.can_trigger_ky_ngo, guild_id, member.id, cd_sec
        )
        if not can_run:
            return False

        await asyncio.to_thread(self.db.mark_ky_ngo_triggered, guild_id, member.id)
        scenario = pick_ky_ngo_scenario()
        view = KyNgoEventView(self, guild_id, member, scenario)
        try:
            await channel.send(embed=view.build_embed(), view=view)
            return True
        except (disnake.Forbidden, disnake.HTTPException):
            return False

    async def _run_khivan(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member | None,
    ):
        if not await self._ensure_enabled(inter) or inter.guild is None:
            return
        target = member or inter.author
        prof = await asyncio.to_thread(
            self.db.get_cultivation_profile, inter.guild.id, target.id
        )

        # First-time interactive roll if target is author and has not confirmed innate destinies yet
        if target.id == inter.author.id and not prof["has_initialized_innate"]:
            draft_defs = [
                ALL_DESTINIES[item["code"]]
                for item in (prof.get("innate_draft") or [])
                if item.get("code") in ALL_DESTINIES
            ]
            if len(draft_defs) == 3:
                candidates = draft_defs
                rolls_left = prof["free_rerolls_left"]
            else:
                candidates = roll_innate_destinies(3)
                entries = [
                    (idx, d.code, d.rarity, False) for idx, d in enumerate(candidates)
                ]
                rolls_left = await asyncio.to_thread(
                    self.db.save_innate_draft,
                    inter.guild.id,
                    target.id,
                    entries,
                    decrement_free=False,
                )
            view = InnateInitView(
                self, inter.guild.id, inter.author, candidates, rolls_left
            )
            await inter.response.send_message(embed=view.build_embed(), view=view)
            return

        realm = prof["realm"]
        next_r = prof["next_realm"]
        exp = prof["exp"]
        stage = ("Sơ", "Trung", "Hậu")[prof["sub_realm"]]
        if next_r:
            progress_txt = (
                f"**{exp:,} / {next_r['exp']:,} Tu Vi**\n"
                f"{_progress_bar(exp, next_r['exp'])}\n"
                f"Cảnh giới kế: {next_r['badge']} **{next_r['name']}** *(Phí độ kiếp: {fmt_coins(next_r['fee'])})*"
            )
        else:
            progress_txt = f"**{exp:,} Tu Vi** — Đã đạt Đỉnh Phong **Đăng Tiên**!"

        embed = make_embed(
            title=f"Khí Vận & Tu Luyện — {target.display_name}",
            description=f"**Cảnh giới:** {realm['badge']} **{realm['name']} {stage} kỳ**\nĐá Phá Cảnh **{prof['realm_stones']}** • `/tieucanh`\n{progress_txt}",
            color=int(realm["color"].lstrip("#"), 16),
            thumbnail=target.display_avatar.url,
            requester=inter.author,
            footer=f"Bảo hiểm Tẩy Tủy Cam/Đỏ: {prof['pity_counter']}/10 • Dùng /dotpha khi đủ Tu Vi",
        )

        innate_txt = (
            "\n\n".join(_fmt_destiny_line(d) for d in prof["innate"])
            if prof["innate"]
            else "*(Chưa Đoán Mệnh — chạy `/khivan` để nhận 3 Tiên Thiên Khí Vận miễn phí)*"
        )
        if target.id == inter.author.id and prof.get("innate_reroll"):
            innate_txt += "\n\n*Bạn đang có bộ Tẩy Tủy chờ chọn — dùng `/use tay_tuy_dan` để chọn lấy bộ mới hoặc giữ bộ cũ.*"
        embed.add_field(
            name="1. Tiên Thiên Khí Vận (3 Slot)", value=innate_txt, inline=False
        )

        bt_txt = (
            "\n\n".join(_fmt_destiny_line(d) for d in prof["breakthrough"])
            if prof["breakthrough"]
            else "*(Chưa đột phá cảnh giới nào — cần đạt Luyện Khí trở lên)*"
        )
        embed.add_field(
            name=f"2. Nghịch Thiên Cải Mệnh ({len(prof['breakthrough'])}/{realm['bt_slots']})",
            value=bt_txt,
            inline=False,
        )

        acq_txt = (
            "\n\n".join(_fmt_destiny_line(d) for d in prof["acquired"])
            if prof["acquired"]
            else "*(Không có Hậu Thiên Khí Vận nào đang hiệu lực)*"
        )
        embed.add_field(
            name=f"3. Hậu Thiên Khí Vận / Kỳ Ngộ ({len(prof['acquired'])}/2)",
            value=acq_txt,
            inline=False,
        )

        embed.add_field(
            name="4. Tổng chỉ số Khí Vận / Nghịch Thiên / Kỳ Ngộ",
            value=_format_destiny_modifiers(prof["modifiers"]),
            inline=False,
        )

        await inter.response.send_message(embed=embed)

    @commands.slash_command(
        name="khivan",
        description="Xem Cảnh Giới Tu Luyện & bảng Khí Vận (hoặc roll lần đầu)",
    )
    async def khivan(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member = commands.Param(
            default=None, description="Thành viên muốn xem (bỏ trống = chính bạn)"
        ),
    ):
        await self._run_khivan(inter, member)

    @commands.slash_command(
        name="kv", description="Alias của /khivan — Xem Cảnh Giới & Khí Vận"
    )
    async def kv(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member = commands.Param(
            default=None, description="Thành viên muốn xem"
        ),
    ):
        await self._run_khivan(inter, member)

    @commands.slash_command(
        name="tieucanh",
        description="Dùng một Đá Phá Cảnh từ Khiêu Chiến để tiến một tiểu cảnh giới",
    )
    async def tieucanh(self, inter: disnake.ApplicationCommandInteraction):
        if not await self._ensure_enabled(inter) or inter.guild is None:
            return
        try:
            stage = await asyncio.to_thread(
                self.db.advance_sub_realm, inter.guild.id, inter.author.id
            )
            result = f"Đã đạt {('Sơ', 'Trung', 'Hậu')[stage]} kỳ."
        except EconomyError as exc:
            result = str(exc)
        await inter.response.send_message(result, ephemeral=True)

    async def _run_dotpha(self, inter: disnake.ApplicationCommandInteraction):
        if not await self._ensure_enabled(inter) or inter.guild is None:
            return
        prof = await asyncio.to_thread(
            self.db.get_cultivation_profile, inter.guild.id, inter.author.id
        )
        next_r = prof["next_realm"]
        if next_r is None:
            await inter.response.send_message(
                embed=info_embed(
                    "Đỉnh Phong Chi Cảnh",
                    "Bạn đã đạt cảnh giới tối thượng **Đăng Tiên** rồi!",
                ),
                ephemeral=True,
            )
            return

        exp = prof["exp"]
        req_exp = int(next_r["exp"])
        fee = int(next_r["fee"])
        if exp < req_exp:
            await inter.response.send_message(
                embed=warning_embed(
                    "Tu Vi Chưa Đủ Độ Kiếp",
                    (
                        f"Mục tiêu: {next_r['badge']} **{next_r['name']}**\n"
                        f"Tu Vi hiện tại: **{exp:,} / {req_exp:,}** ({_progress_bar(exp, req_exp)})\n"
                        f"Phí độ kiếp cần chuẩn bị: **{fmt_coins(fee)}**\n\n"
                        "*Hãy tích cực Chat, Voice, `/daily`, `/work` để tăng Tu Vi!*"
                    ),
                    requester=inter.author,
                ),
                ephemeral=True,
            )
            return

        wallet = await asyncio.to_thread(
            self.db.get_wallet, inter.guild.id, inter.author.id
        )
        if wallet["balance"] < fee:
            await send_error(
                inter,
                f"Bạn đã đủ Tu Vi lên **{next_r['name']}**, nhưng ví chỉ có **{fmt_coins(wallet['balance'])}** (cần phí độ kiếp **{fmt_coins(fee)}**).",
            )
            return

        owned_bt = {b["code"] for b in prof["breakthrough"]}
        choices = roll_breakthrough_choices(exclude_codes=owned_bt, count=3)
        lines = [
            _fmt_destiny_line(d, f"`Lựa chọn #{idx + 1}` ")
            for idx, d in enumerate(choices)
        ]
        view = BreakthroughChooseView(self, inter.guild.id, inter.author, choices)
        embed = make_embed(
            title=f"Độ Kiếp Đột Phá — {next_r['badge']} {next_r['name']}",
            description=(
                f"Bạn đã đủ **{exp:,}/{req_exp:,} Tu Vi** và phí độ kiếp **{fmt_coins(fee)}**!\n"
                f"Hãy chọn **1 trong 3 Nghịch Thiên Cải Mệnh** dưới đây để đột phá:\n\n"
                + "\n\n".join(lines)
            ),
            color=int(next_r["color"].lstrip("#"), 16),
            author=inter.author,
        )
        await inter.response.send_message(embed=embed, view=view)

    @commands.slash_command(
        name="dotpha",
        description="Đột phá Cảnh Giới Tu Luyện & chọn Nghịch Thiên Cải Mệnh",
    )
    async def dotpha(self, inter: disnake.ApplicationCommandInteraction):
        await self._run_dotpha(inter)

    @commands.slash_command(
        name="dp", description="Alias của /dotpha — Đột phá Cảnh Giới"
    )
    async def dp(self, inter: disnake.ApplicationCommandInteraction):
        await self._run_dotpha(inter)

    @commands.slash_command(
        name="tuvi_top", description="Bảng xếp hạng Cảnh Giới & Tu Vi của server"
    )
    async def tuvi_top(self, inter: disnake.ApplicationCommandInteraction):
        if not await self._ensure_enabled(inter) or inter.guild is None:
            return
        rows = await asyncio.to_thread(
            self.db.get_cultivation_leaderboard, inter.guild.id, 15
        )
        if not rows:
            await inter.response.send_message(
                embed=info_embed(
                    "Chưa có tu sĩ", "Chưa có thành viên nào tích lũy Tu Vi."
                )
            )
            return
        lines: list[str] = []
        for idx, r in enumerate(rows, start=1):
            m = inter.guild.get_member(int(r["user_id"]))
            name = m.display_name if m else f"<@{r['user_id']}>"
            realm = r["realm"]
            lines.append(
                f"`#{idx:02d}` {realm['badge']} **{name}** — *{realm['name']}* • `{r['exp']:,} Tu Vi`"
            )
        embed = make_embed(
            title=f"Bảng Phong Thần Tu Vi — {inter.guild.name}",
            description="\n".join(lines),
            color=Theme.GOLD,
            requester=inter.author,
        )
        await inter.response.send_message(embed=embed)


def setup(bot: commands.Bot):
    bot.add_cog(CultivationCommands(bot))
