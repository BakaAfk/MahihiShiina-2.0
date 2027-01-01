"""Companion Pet Gacha, framed image UI, bag management and collection slash commands."""

from __future__ import annotations

import asyncio
import io
from typing import Any

import disnake
from disnake.ext import commands

import config
from cogs.Economy.stories import announce_story_unlocks
from utils.economy_db import (
    EconomyError,
    InsufficientFundsError,
    fmt_coins,
    get_economy_db,
)
from utils.pet_card_ui import render_companion_card, render_roll_grid
from utils.story_pet_data import (
    MYTHIC_UNIQUE_DESCRIPTIONS,
    PET_DEFS,
    PET_TIER_META,
    TIERS,
    compute_pet_effects,
    costs,
    format_stat_entry,
)
from utils.ui import (
    Theme,
    UserLike,
    disable_all_buttons,
    make_embed,
    send_error,
    success_embed,
)


def bag_page(bag: dict[str, Any], page: int) -> str:
    pages = max(1, (len(bag["pets"]) + 9) // 10)
    page = max(1, min(page, pages))
    lines = [
        f"**Bạn đồng hành • {page}/{pages}** — {bag['essence']} Tinh Hoa • {len(bag['slots'])}/3 ô"
    ]
    for p in bag["pets"][(page - 1) * 10 : page * 10]:
        definition = PET_DEFS[p["pet_id"]]
        label = ("🔒" if p["locked"] else "") + (
            " ✅" if p["id"] in bag["slots"] else ""
        )
        stats = ", ".join(f"{k} +{v:.2f}" for k, v in compute_pet_effects(p).items())
        lines.append(
            f"**#{p['id']} {definition['name']}** ({p['tier']}) {label} • Lv.{p['level']}/{20 * (p['ascension_stage'] + 1)} • {p['exp']} EXP\n{stats}"
        )
    return "\n".join(lines)


def _format_pet_stats_lines(pet: dict[str, Any]) -> str:
    fx = compute_pet_effects(pet)
    return " • ".join(format_stat_entry(k, v) for k, v in fx.items())


def _highest_tier(pulls: list[dict[str, Any]]) -> str:
    return max(
        (str(p["tier"]) for p in pulls),
        key=lambda t: int(PET_TIER_META.get(t, PET_TIER_META["common"])["order"]),
    )


def build_roll_result_embed(
    author: UserLike,
    result: dict[str, Any],
    *,
    filename: str,
) -> disnake.Embed:
    pulls: list[dict[str, Any]] = result["pulls"]
    best_tier = _highest_tier(pulls)
    best_meta = PET_TIER_META[best_tier]
    pity = result["pity"]

    if result["used_ticket"]:
        cost_line = f"Vé Epic+ (còn `{result['epic_tickets']}`)"
    elif result["discount"] > 0:
        cost_line = (
            f"**{fmt_coins(result['cost'])}** *(giảm {fmt_coins(result['discount'])})*"
        )
    else:
        cost_line = f"**{fmt_coins(result['cost'])}**"

    if result["count"] == 1:
        p = pulls[0]
        t_meta = PET_TIER_META[p["tier"]]
        title = f"{p['name']} — {t_meta['name']}"
        flags: list[str] = []
        if p["is_new"]:
            flags.append("Mới")
        if p.get("acid_triggered"):
            flags.append("Acid ×5")
        if p.get("pity_triggered") == "ticket":
            flags.append("Vé Epic+")
        elif p.get("pity_triggered"):
            flags.append("Bảo hiểm")
        flag_suffix = f" • {' · '.join(flags)}" if flags else ""
        lines = [
            f"Mã `#{p['id']}`{flag_suffix} • Chi phí {cost_line} • Ví **{fmt_coins(result['balance'])}**",
            f"Chỉ số Lv.1: {_format_pet_stats_lines(p)}",
        ]
        unique_desc = MYTHIC_UNIQUE_DESCRIPTIONS.get(p["pet_id"])
        if unique_desc:
            lines.append(f"**Kỹ năng Độc Quyền:** {unique_desc}")
    else:
        title = "Triệu Hồi Bạn Đồng Hành ×10"
        new_cnt = sum(1 for p in pulls if p["is_new"])
        new_part = f" • **+{new_cnt}** loài mới" if new_cnt else ""
        lines = [
            f"Chi phí {cost_line} • Ví **{fmt_coins(result['balance'])}** • Bộ sưu tập **{result['codex_count']}/{result['codex_total']}**{new_part}",
        ]
        highlights = [
            p for p in pulls if PET_TIER_META[p["tier"]]["order"] >= 3 or p["is_new"]
        ]
        shown = highlights[:6] if highlights else pulls[:5]
        compact_rows = [
            f"`#{p['id']}` **{p['name']}** ({PET_TIER_META[p['tier']]['name']})"
            + (" · `NEW`" if p["is_new"] else "")
            + (" · `ACID`" if p.get("acid_triggered") else "")
            for p in shown
        ]
        lines.append("\n".join(compact_rows))

    embed = make_embed(
        title=title,
        description="\n".join(lines),
        color=int(best_meta["color"]),
        footer=(
            f"Pity: Sử Thi {pity['epic']}/{pity['epic_max']} · "
            f"Huyền Thoại {pity['legendary']}/{pity['legendary_max']} · "
            f"Thần Thoại {pity['mythic']}/{pity['mythic_max']} · "
            f"Tổng {pity['total_rolls']:,} lượt"
        ),
        requester=author,
    )
    embed.set_image(url=f"attachment://{filename}")
    return embed


def build_companion_detail_embed(
    author: UserLike,
    pet: dict[str, Any],
    *,
    equipped: bool,
    essence: int,
    filename: str,
) -> disnake.Embed:
    pid = str(pet["pet_id"])
    info = PET_DEFS[pid]
    t_meta = PET_TIER_META[str(pet["tier"])]
    stage = int(pet["ascension_stage"])
    cap_lv = 20 * (stage + 1)
    flags: list[str] = []
    if equipped:
        flags.append("✅ Đang trang bị")
    if pet["locked"]:
        flags.append("🔒 Đã khóa")
    flag_txt = " • ".join(flags) if flags else "Đang trong túi"

    desc_lines = [
        f"**{t_meta['stars']} {t_meta['name']}** {t_meta['tag']} • {flag_txt}",
        f"Cấp độ: **Lv.{pet['level']}/{cap_lv}** • EXP hiện tại: **{pet['exp']:,}** • Đột phá: **{stage}/4**",
        f"Chỉ số hiện tại: {_format_pet_stats_lines(pet)}",
    ]
    if stage < 4:
        ess_cost, seed_cost = costs(str(pet["tier"]), stage)
        seed_part = f" + **{seed_cost} Hạt Giống Ký Ức**" if seed_cost > 0 else ""
        desc_lines.append(
            f"Đột phá mốc Lv.{cap_lv}: **{ess_cost:,} Tinh Hoa**{seed_part} *(đang có {essence:,} Tinh Hoa)*"
        )
    else:
        desc_lines.append("Đã mở tối đa giới hạn Lv.100.")

    unique_desc = MYTHIC_UNIQUE_DESCRIPTIONS.get(pid)
    if unique_desc:
        desc_lines.append(f"\n**Kỹ năng Độc Quyền:** {unique_desc}")

    embed = make_embed(
        title=f"#{pet['id']} {info['name']}",
        description="\n".join(desc_lines),
        color=int(t_meta["color"]),
        footer="Dùng nút bên dưới hoặc /pet manage để quản lý nhanh bạn đồng hành này",
        requester=author,
    )
    embed.set_image(url=f"attachment://{filename}")
    return embed


class _PullInspectSelect(disnake.ui.StringSelect):
    def __init__(self, pulls: list[dict[str, Any]]):
        options: list[disnake.SelectOption] = []
        for idx, p in enumerate(pulls[:25], 1):
            t_meta = PET_TIER_META[p["tier"]]
            tag = " [NEW]" if p.get("is_new") else ""
            options.append(
                disnake.SelectOption(
                    label=f"#{p['id']} {p['name']}{tag}"[:100],
                    value=str(idx - 1),
                    description=f"{t_meta['name']} ({t_meta['color_name']}) • {t_meta['stars']}",
                )
            )
        super().__init__(
            placeholder="Soi thẻ khung màu chi tiết của từng pet vừa quay...",
            options=options,
            row=1,
        )
        self._pulls = pulls

    async def callback(self, interaction: disnake.MessageInteraction) -> None:
        view = self.view
        if not isinstance(view, PetRollResultView):
            return
        idx = int(self.values[0])
        pull = self._pulls[idx]
        await interaction.response.defer(ephemeral=True)
        bag = await asyncio.to_thread(
            view.cog.db.get_pet_bag, interaction.guild_id or 0, interaction.author.id
        )
        pet_row = next(
            (p for p in bag["pets"] if int(p["id"]) == int(pull["id"])),
            {
                "id": pull["id"],
                "pet_id": pull["pet_id"],
                "tier": pull["tier"],
                "level": 1,
                "exp": 0,
                "ascension_stage": 0,
                "locked": 0,
            },
        )
        equipped = int(pet_row["id"]) in bag["slots"]
        png = await asyncio.to_thread(
            render_companion_card,
            str(pet_row["pet_id"]),
            instance_id=int(pet_row["id"]),
            level=int(pet_row["level"]),
            ascension_stage=int(pet_row["ascension_stage"]),
            is_new=bool(pull.get("is_new", False)),
            locked=bool(pet_row["locked"]),
            equipped=equipped,
        )
        fname = f"pet_{pet_row['id']}.png"
        embed = build_companion_detail_embed(
            interaction.author,
            pet_row,
            equipped=equipped,
            essence=int(bag["essence"]),
            filename=fname,
        )
        await interaction.followup.send(
            embed=embed,
            file=disnake.File(io.BytesIO(png), filename=fname),
            ephemeral=True,
        )


class PetRollResultView(disnake.ui.View):
    """Interactive replay + inspect controls shown right under a /pet roll image."""

    def __init__(
        self,
        cog: PetCommands,
        user_id: int,
        preview: dict[str, Any],
        pulls: list[dict[str, Any]],
    ):
        super().__init__(timeout=120.0)
        self.cog = cog
        self.user_id = user_id
        self._busy = False
        self.message: disnake.Message | None = None

        self.roll1_btn.label = f"Quay tiếp x1 ({fmt_coins(preview['roll_1_cost'])})"
        self.roll10_btn.label = f"Quay tiếp x10 ({fmt_coins(preview['roll_10_cost'])})"
        tickets = int(preview.get("epic_tickets", 0))
        if tickets > 0:
            self.ticket_btn.label = f"Dùng Vé Epic+ ({tickets})"
            self.ticket_btn.disabled = False
        else:
            self.remove_item(self.ticket_btn)

        if len(pulls) > 1:
            self.add_item(_PullInspectSelect(pulls))

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.user_id:
            await interaction.response.send_message(
                "Hãy dùng `/pet roll` để tự triệu hồi bạn đồng hành của bạn.",
                ephemeral=True,
            )
            return False
        return True

    async def on_timeout(self) -> None:
        disable_all_buttons(self)
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except disnake.HTTPException:
                pass

    async def _run_roll(
        self,
        interaction: disnake.MessageInteraction,
        count: int,
        *,
        use_ticket: bool = False,
    ) -> None:
        if self._busy:
            await interaction.response.send_message(
                "Đang xử lý lượt triệu hồi trước, vui lòng đợi một chút.",
                ephemeral=True,
            )
            return
        if not interaction.guild:
            return
        self._busy = True
        try:
            await interaction.response.defer()
            await self.cog._execute_roll(
                interaction, count=count, use_ticket=use_ticket, as_followup=True
            )
        finally:
            self._busy = False

    @disnake.ui.button(label="Quay tiếp x1", style=disnake.ButtonStyle.primary, row=0)
    async def roll1_btn(
        self, _button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ) -> None:
        await self._run_roll(interaction, 1)

    @disnake.ui.button(label="Quay tiếp x10", style=disnake.ButtonStyle.success, row=0)
    async def roll10_btn(
        self, _button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ) -> None:
        await self._run_roll(interaction, 10)

    @disnake.ui.button(
        label="Dùng Vé Epic+", style=disnake.ButtonStyle.secondary, row=0
    )
    async def ticket_btn(
        self, _button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ) -> None:
        await self._run_roll(interaction, 1, use_ticket=True)


class PetDetailActionView(disnake.ui.View):
    """Quick equip/lock/ascend/feed actions under /pet info framed card."""

    def __init__(
        self,
        cog: PetCommands,
        user_id: int,
        instance_id: int,
        pet: dict[str, Any],
        equipped: bool,
    ):
        super().__init__(timeout=120.0)
        self.cog = cog
        self.user_id = user_id
        self.instance_id = instance_id
        self.message: disnake.Message | None = None
        self._sync_labels(pet, equipped)

    def _sync_labels(self, pet: dict[str, Any], equipped: bool) -> None:
        self.equip_btn.label = "Tháo khỏi đội" if equipped else "Trang bị"
        self.equip_btn.style = (
            disnake.ButtonStyle.secondary if equipped else disnake.ButtonStyle.success
        )
        self.lock_btn.label = "Mở khóa" if pet["locked"] else "Khóa"
        stage = int(pet["ascension_stage"])
        can_ascend = stage < 4 and int(pet["level"]) == 20 * (stage + 1)
        self.ascend_btn.disabled = not can_ascend

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.user_id:
            await interaction.response.send_message(
                "Đây không phải bạn đồng hành của bạn.", ephemeral=True
            )
            return False
        return True

    async def on_timeout(self) -> None:
        disable_all_buttons(self)
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except disnake.HTTPException:
                pass

    async def _do_action(
        self, interaction: disnake.MessageInteraction, action: str
    ) -> None:
        if not interaction.guild:
            return
        await interaction.response.defer()
        try:
            msg = await asyncio.to_thread(
                self.cog.db.companion_action,
                interaction.guild.id,
                interaction.author.id,
                self.instance_id,
                action,
            )
        except EconomyError as exc:
            await interaction.followup.send(str(exc), ephemeral=True)
            return
        bag = await asyncio.to_thread(
            self.cog.db.get_pet_bag, interaction.guild.id, interaction.author.id
        )
        pet = next((p for p in bag["pets"] if int(p["id"]) == self.instance_id), None)
        if pet is None:
            await interaction.followup.send(msg, ephemeral=True)
            return
        equipped = self.instance_id in bag["slots"]
        self._sync_labels(pet, equipped)
        png = await asyncio.to_thread(
            render_companion_card,
            str(pet["pet_id"]),
            instance_id=self.instance_id,
            level=int(pet["level"]),
            ascension_stage=int(pet["ascension_stage"]),
            locked=bool(pet["locked"]),
            equipped=equipped,
        )
        fname = f"pet_{self.instance_id}.png"
        embed = build_companion_detail_embed(
            interaction.author,
            pet,
            equipped=equipped,
            essence=int(bag["essence"]),
            filename=fname,
        )
        embed.add_field(name="Cập nhật", value=msg, inline=False)
        await interaction.edit_original_response(
            embed=embed,
            attachments=[],
            file=disnake.File(io.BytesIO(png), filename=fname),
            view=self,
        )

    @disnake.ui.button(label="Trang bị", style=disnake.ButtonStyle.success, row=0)
    async def equip_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ) -> None:
        action = "unequip" if button.label == "Tháo khỏi đội" else "equip"
        await self._do_action(interaction, action)

    @disnake.ui.button(label="Khóa", style=disnake.ButtonStyle.secondary, row=0)
    async def lock_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ) -> None:
        action = "unlock" if button.label == "Mở khóa" else "lock"
        await self._do_action(interaction, action)

    @disnake.ui.button(label="Đột phá", style=disnake.ButtonStyle.primary, row=0)
    async def ascend_btn(
        self, _button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ) -> None:
        await self._do_action(interaction, "ascend")

    @disnake.ui.button(label="Cho ăn Nhỏ", style=disnake.ButtonStyle.secondary, row=1)
    async def feed_small_btn(
        self, _button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ) -> None:
        await self._do_action(interaction, "small")

    @disnake.ui.button(label="Cho ăn Lớn", style=disnake.ButtonStyle.secondary, row=1)
    async def feed_large_btn(
        self, _button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ) -> None:
        await self._do_action(interaction, "large")


class _BagInspectSelect(disnake.ui.StringSelect):
    def __init__(self, pets: list[dict[str, Any]], slots: list[int]):
        options: list[disnake.SelectOption] = []
        for p in pets[:25]:
            info = PET_DEFS[p["pet_id"]]
            t_meta = PET_TIER_META[p["tier"]]
            mark = " [ĐEO]" if p["id"] in slots else ""
            options.append(
                disnake.SelectOption(
                    label=f"#{p['id']} {info['name']}{mark}"[:100],
                    value=str(p["id"]),
                    description=f"{t_meta['name']} ({t_meta['color_name']}) • Lv.{p['level']}",
                )
            )
        super().__init__(
            placeholder="Chọn bạn đồng hành để xem ảnh khung màu & quản lý...",
            options=options,
            row=1,
        )

    async def callback(self, interaction: disnake.MessageInteraction) -> None:
        view = self.view
        if not isinstance(view, PetBagView) or not interaction.guild:
            return
        iid = int(self.values[0])
        await interaction.response.defer(ephemeral=True)
        bag = await asyncio.to_thread(
            view.cog.db.get_pet_bag, interaction.guild.id, interaction.author.id
        )
        pet = next((p for p in bag["pets"] if int(p["id"]) == iid), None)
        if pet is None:
            await interaction.followup.send(
                "Không tìm thấy bạn đồng hành này trong túi.", ephemeral=True
            )
            return
        equipped = iid in bag["slots"]
        png = await asyncio.to_thread(
            render_companion_card,
            str(pet["pet_id"]),
            instance_id=iid,
            level=int(pet["level"]),
            ascension_stage=int(pet["ascension_stage"]),
            locked=bool(pet["locked"]),
            equipped=equipped,
        )
        fname = f"pet_{iid}.png"
        embed = build_companion_detail_embed(
            interaction.author,
            pet,
            equipped=equipped,
            essence=int(bag["essence"]),
            filename=fname,
        )
        action_view = PetDetailActionView(
            view.cog, interaction.author.id, iid, pet, equipped
        )
        await interaction.followup.send(
            embed=embed,
            file=disnake.File(io.BytesIO(png), filename=fname),
            view=action_view,
            ephemeral=True,
        )


class PetBagView(disnake.ui.View):
    def __init__(self, cog: PetCommands, user_id: int, bag: dict[str, Any], page: int):
        super().__init__(timeout=120.0)
        self.cog = cog
        self.user_id = user_id
        self.bag = bag
        self.pages = max(1, (len(bag["pets"]) + 9) // 10)
        self.page = max(1, min(page, self.pages))
        self.message: disnake.Message | None = None
        self._rebuild_controls()

    def _rebuild_controls(self) -> None:
        self.prev_btn.disabled = self.page <= 1
        self.next_btn.disabled = self.page >= self.pages
        for item in list(self.children):
            if isinstance(item, _BagInspectSelect):
                self.remove_item(item)
        slice_pets = self.bag["pets"][(self.page - 1) * 10 : self.page * 10]
        if slice_pets:
            self.add_item(_BagInspectSelect(slice_pets, self.bag["slots"]))

    def build_embed(self, author: UserLike) -> disnake.Embed:
        return make_embed(
            title=f"Túi Bạn Đồng Hành — Trang {self.page}/{self.pages}",
            description=bag_page(self.bag, self.page),
            color=Theme.PRIMARY,
            footer="Chọn bạn đồng hành ở menu bên dưới để xem thẻ ảnh khung màu & thao tác nhanh",
            requester=author,
        )

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.user_id:
            await interaction.response.send_message(
                "Hãy dùng `/pet bag` để xem túi của bạn.", ephemeral=True
            )
            return False
        return True

    async def on_timeout(self) -> None:
        disable_all_buttons(self)
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except disnake.HTTPException:
                pass

    @disnake.ui.button(
        label="◀ Trang trước", style=disnake.ButtonStyle.secondary, row=0
    )
    async def prev_btn(
        self, _button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ) -> None:
        self.page = max(1, self.page - 1)
        self._rebuild_controls()
        await interaction.response.edit_message(
            embed=self.build_embed(interaction.author), view=self
        )

    @disnake.ui.button(label="Trang sau ▶", style=disnake.ButtonStyle.secondary, row=0)
    async def next_btn(
        self, _button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ) -> None:
        self.page = min(self.pages, self.page + 1)
        self._rebuild_controls()
        await interaction.response.edit_message(
            embed=self.build_embed(interaction.author), view=self
        )


class PetCommands(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.db = get_economy_db()

    async def _execute_roll(
        self,
        inter: disnake.ApplicationCommandInteraction | disnake.MessageInteraction,
        *,
        count: int,
        use_ticket: bool = False,
        as_followup: bool = False,
    ) -> None:
        if not inter.guild:
            return
        try:
            result = await asyncio.to_thread(
                self.db.roll_companions,
                inter.guild.id,
                inter.author.id,
                count,
                use_epic_ticket=use_ticket,
            )
        except (EconomyError, InsufficientFundsError) as exc:
            if as_followup:
                await inter.followup.send(str(exc), ephemeral=True)
            else:
                await send_error(inter, str(exc))
            return

        pulls = result["pulls"]
        if len(pulls) == 1:
            p = pulls[0]
            extra = "ACID ×5" if p.get("acid_triggered") else None
            png = await asyncio.to_thread(
                render_companion_card,
                str(p["pet_id"]),
                instance_id=int(p["id"]),
                level=1,
                ascension_stage=0,
                is_new=bool(p["is_new"]),
                extra_badge=extra,
            )
            fname = f"pet_roll_{p['id']}.png"
        else:
            subtitle = (
                f"{inter.author.display_name} • Bộ sưu tập "
                f"{result['codex_count']}/{result['codex_total']} loài"
            )
            png = await asyncio.to_thread(
                render_roll_grid,
                pulls,
                subtitle=subtitle,
            )
            fname = f"pet_roll10_{pulls[0]['id']}.png"

        preview = await asyncio.to_thread(
            self.db.get_pet_roll_preview, inter.guild.id, inter.author.id
        )
        embed = build_roll_result_embed(inter.author, result, filename=fname)
        view = PetRollResultView(self, inter.author.id, preview, pulls)
        file_obj = disnake.File(io.BytesIO(png), filename=fname)

        if as_followup:
            msg = await inter.followup.send(
                embed=embed, file=file_obj, view=view, wait=True
            )
            view.message = msg
        else:
            await inter.followup.send(embed=embed, file=file_obj, view=view)
            try:
                view.message = await inter.original_response()
            except disnake.HTTPException:
                pass

        if result.get("story_unlocks"):
            await announce_story_unlocks(
                self.bot,
                inter.channel,
                inter.guild.id,
                inter.author,
                result["story_unlocks"],
                source="pet_roll",
            )

    @commands.slash_command(
        name="pet",
        description="Triệu hồi và quản lý bạn đồng hành",
        contexts=disnake.InteractionContextTypes(guild=True),
    )
    async def pet_group(self, inter: disnake.ApplicationCommandInteraction):
        if not config.is_feature_enabled("pets", True):
            await inter.response.send_message("Tính năng đang tắt.", ephemeral=True)

    @pet_group.sub_command(
        name="roll",
        description="Triệu hồi Bạn Đồng Hành (x1, x10 hoặc dùng Vé Epic+) kèm thẻ ảnh khung màu",
    )
    async def pet_roll(
        self,
        inter: disnake.ApplicationCommandInteraction,
        mode: str = commands.Param(
            default="x1",
            description="Chọn kiểu triệu hồi",
            choices={
                "Quay x1 (1,500 mmb)": "x1",
                "Quay x10 (15,000 mmb)": "x10",
                "Dùng Vé Epic+ (đảm bảo Sử Thi+)": "ticket",
            },
        ),
    ):
        if not inter.guild or inter.response.is_done():
            return
        await inter.response.defer()
        if mode == "ticket":
            await self._execute_roll(inter, count=1, use_ticket=True)
        elif mode == "x10":
            await self._execute_roll(inter, count=10)
        else:
            await self._execute_roll(inter, count=1)

    @pet_group.sub_command(
        name="rates",
        description="Xem tỉ lệ triệu hồi hiệu lực, giá quay, pity và Vé Epic+",
    )
    async def pet_rates(self, inter: disnake.ApplicationCommandInteraction):
        if not inter.guild or inter.response.is_done():
            return
        pv = await asyncio.to_thread(
            self.db.get_pet_roll_preview, inter.guild.id, inter.author.id
        )
        rates = pv["effective_rates"]
        rate_lines = "\n".join(
            f"{PET_TIER_META[t]['tag']} **{PET_TIER_META[t]['name']}** ({PET_TIER_META[t]['stars']}): `{rates[t]:.2f}%`"
            for t in reversed(TIERS)
        )
        buffs: list[str] = []
        if pv["error_pct"] > 0:
            buffs.append(f"Con Đường Sai Lầm: `+{pv['error_pct']:.0f}%` rate Epic+")
        if pv["rally_banner_active"]:
            buffs.append("Story Ngọn cờ quy tụ: `×1.5` rate Huyền Thoại / Thần Thoại")
        if pv["unbroken_vow_tier"] > 0:
            buffs.append(
                f"Story Lời thề không phai: giảm `{fmt_coins(pv['roll_1_discount'])}`/lượt"
            )
        if pv["acid_equipped"]:
            a_rates = pv["acid_rates"]
            buffs.append(
                f"Acid đang trang bị (mỗi lượt thứ {pv['acid_every_n']}): "
                f"Huyền Thoại `{a_rates['legendary']:.2f}%` • Thần Thoại `{a_rates['mythic']:.2f}%`"
            )
        if pv["oldest_dream_pct"] > 0:
            buffs.append(
                f"Oldest Dream: `+{pv['oldest_dream_pct']:.0f}%` hiệu ứng Story"
            )

        embed = make_embed(
            title="Bảng Tỉ Lệ & Bảo Hiểm Triệu Hồi Bạn Đồng Hành",
            description=(
                f"**Giá hiện tại:** x1 = **{fmt_coins(pv['roll_1_cost'])}** • "
                f"x10 = **{fmt_coins(pv['roll_10_cost'])}**\n"
                f"**Tài sản:** Ví `{fmt_coins(pv['balance'])}` • "
                f"Tinh Hoa `{pv['essence']:,}` • Vé Epic+ `{pv['epic_tickets']}`\n"
                f"**Bảo hiểm (Pity):** Sử Thi `{pv['pity_epic']}/{pv['pity_epic_max']}` • "
                f"Huyền Thoại `{pv['pity_legendary']}/{pv['pity_legendary_max']}` • "
                f"Thần Thoại `{pv['pity_mythic']}/{pv['pity_mythic_max']}`"
            ),
            color=Theme.GOLD,
            requester=inter.author,
        )
        embed.add_field(
            name="Tỉ lệ hiệu lực (đã tính trần cứng Leg ≤ 5%, Mythic ≤ 1%)",
            value=rate_lines,
            inline=False,
        )
        embed.add_field(
            name="Hiệu ứng đang kích hoạt",
            value="\n".join(f"• {b}" for b in buffs)
            if buffs
            else "*(Chưa có buff tăng tỉ lệ hoặc giảm giá)*",
            inline=False,
        )
        await inter.response.send_message(embed=embed, ephemeral=True)

    @pet_group.sub_command(
        name="exchange",
        description="Đổi 500 Tinh Hoa Linh Thú lấy 1 Vé Epic+ (đảm bảo Sử Thi trở lên)",
    )
    async def pet_exchange(
        self,
        inter: disnake.ApplicationCommandInteraction,
        quantity: int = commands.Param(default=1, ge=1, le=20),
    ):
        if not inter.guild or inter.response.is_done():
            return
        try:
            res = await asyncio.to_thread(
                self.db.exchange_essence_for_epic_ticket,
                inter.guild.id,
                inter.author.id,
                quantity,
            )
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return
        embed = success_embed(
            "Đổi Vé Epic+ Thành Công",
            (
                f"Đã đổi **{res['essence_spent']:,} Tinh Hoa** lấy **{res['quantity']} Vé Epic+**.\n"
                f"Tinh Hoa còn: **{res['essence_left']:,}** • Tổng Vé Epic+: **{res['epic_tickets']}**\n"
                f"Dùng `/pet roll` chọn **Dùng Vé Epic+** để triệu hồi ngay!"
            ),
            requester=inter.author,
        )
        await inter.response.send_message(embed=embed, ephemeral=True)

    @pet_group.sub_command(
        name="info",
        description="Xem ảnh thẻ khung màu và chỉ số chi tiết của một bạn đồng hành",
    )
    async def pet_info(
        self,
        inter: disnake.ApplicationCommandInteraction,
        instance: int = commands.Param(ge=1, description="Mã #ID trong /pet bag"),
    ):
        if not inter.guild or inter.response.is_done():
            return
        await inter.response.defer(ephemeral=True)
        bag = await asyncio.to_thread(
            self.db.get_pet_bag, inter.guild.id, inter.author.id
        )
        pet = next((p for p in bag["pets"] if int(p["id"]) == instance), None)
        if pet is None:
            await inter.followup.send(
                "Không tìm thấy bạn đồng hành với mã đó trong túi của bạn.",
                ephemeral=True,
            )
            return
        equipped = instance in bag["slots"]
        png = await asyncio.to_thread(
            render_companion_card,
            str(pet["pet_id"]),
            instance_id=instance,
            level=int(pet["level"]),
            ascension_stage=int(pet["ascension_stage"]),
            locked=bool(pet["locked"]),
            equipped=equipped,
        )
        fname = f"pet_{instance}.png"
        embed = build_companion_detail_embed(
            inter.author,
            pet,
            equipped=equipped,
            essence=int(bag["essence"]),
            filename=fname,
        )
        view = PetDetailActionView(self, inter.author.id, instance, pet, equipped)
        await inter.followup.send(
            embed=embed,
            file=disnake.File(io.BytesIO(png), filename=fname),
            view=view,
            ephemeral=True,
        )

    @pet_group.sub_command(
        name="bag", description="Xem túi bạn đồng hành và mở thẻ ảnh chi tiết"
    )
    async def pet_bag(
        self,
        inter: disnake.ApplicationCommandInteraction,
        page: int = commands.Param(default=1, ge=1),
    ):
        if not inter.guild or inter.response.is_done():
            return
        bag = await asyncio.to_thread(
            self.db.get_pet_bag, inter.guild.id, inter.author.id
        )
        view = PetBagView(self, inter.author.id, bag, page)
        await inter.response.send_message(
            embed=view.build_embed(inter.author), view=view, ephemeral=True
        )
        try:
            view.message = await inter.original_response()
        except disnake.HTTPException:
            pass

    @pet_group.sub_command(
        name="codex", description="Bộ sưu tập các loài bạn đồng hành từng sở hữu"
    )
    async def pet_codex(self, inter: disnake.ApplicationCommandInteraction):
        if not inter.guild or inter.response.is_done():
            return
        bag = await asyncio.to_thread(
            self.db.get_pet_bag, inter.guild.id, inter.author.id
        )
        owned = set(bag["codex"])
        embed = make_embed(
            title=f"Bộ Sưu Tập Bạn Đồng Hành — {len(owned)}/{len(PET_DEFS)} Loài",
            description="Sở hữu **50 / 55 / 60 / 65** loài để mở Story **Muôn thú hiệu triệu**.",
            color=Theme.PRIMARY,
            requester=inter.author,
        )
        for tier in reversed(TIERS):
            t_meta = PET_TIER_META[tier]
            all_tier = [pid for pid, meta in PET_DEFS.items() if meta["tier"] == tier]
            have = [PET_DEFS[pid]["name"] for pid in all_tier if pid in owned]
            val = ", ".join(have) if have else "*(Chưa mở khóa loài nào)*"
            if len(val) > 1000:
                val = val[:997] + "..."
            embed.add_field(
                name=f"{t_meta['tag']} {t_meta['name']} ({len(have)}/{len(all_tier)})",
                value=val,
                inline=False,
            )
        await inter.response.send_message(embed=embed, ephemeral=True)

    @pet_group.sub_command(
        name="manage",
        description="Trang bị, cho ăn, khóa, đột phá hoặc tách theo mã trong /pet bag",
    )
    async def pet_manage(
        self,
        inter: disnake.ApplicationCommandInteraction,
        instance: int = commands.Param(ge=1),
        action: str = commands.Param(
            choices={
                "Trang bị": "equip",
                "Tháo": "unequip",
                "Khóa": "lock",
                "Mở khóa": "unlock",
                "Đột phá": "ascend",
                "Thức ăn nhỏ": "small",
                "Linh quả lớn": "large",
                "Tách vĩnh viễn": "dismantle",
            }
        ),
    ):
        if not inter.guild or inter.response.is_done():
            return
        try:
            result = await asyncio.to_thread(
                self.db.companion_action,
                inter.guild.id,
                inter.author.id,
                instance,
                action,
            )
        except EconomyError as exc:
            result = str(exc)
        await inter.response.send_message(result, ephemeral=True)

    @pet_group.sub_command(
        name="grant", description="Quản trị viên cấp bạn đồng hành theo tên loài"
    )
    async def grant(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member,
        name: str,
    ):
        if not inter.guild or inter.response.is_done():
            return
        if (
            not isinstance(inter.author, disnake.Member)
            or not inter.author.guild_permissions.administrator
        ):
            await inter.response.send_message(
                "Chỉ quản trị viên được cấp bạn đồng hành.", ephemeral=True
            )
            return
        pid = next(
            (
                k
                for k, v in PET_DEFS.items()
                if v["name"].casefold() == name.strip().casefold()
            ),
            None,
        )
        if not pid:
            await inter.response.send_message("Tên loài không hợp lệ.", ephemeral=True)
            return
        iid = await asyncio.to_thread(
            self.db.grant_companion, inter.guild.id, member.id, pid
        )
        await inter.response.send_message(
            f"Đã cấp #{iid} {PET_DEFS[pid]['name']} cho {member.display_name}.",
            ephemeral=True,
        )

    @grant.autocomplete("name")
    async def species(
        self, inter: disnake.ApplicationCommandInteraction, user_input: str
    ):
        return [
            v["name"]
            for v in PET_DEFS.values()
            if user_input.casefold() in v["name"].casefold()
        ][:25]


def setup(bot: commands.Bot):
    bot.add_cog(PetCommands(bot))
