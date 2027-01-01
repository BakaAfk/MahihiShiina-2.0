"""Companion Pet Gacha, framed image UI, bag filters, bulk dismantle, codex and party commands."""

from __future__ import annotations

import asyncio
import io
from collections import Counter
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
    salvage_value,
)
from utils.ui import (
    Theme,
    UserLike,
    disable_all_buttons,
    make_embed,
    send_error,
    success_embed,
    warning_embed,
)

BAG_FILTER_LABELS: dict[str, str] = {
    "all": "Tất cả",
    "equipped": "Đang trang bị",
    "locked": "Đã khóa",
    "mythic": "Bậc Mythic",
    "legendary": "Bậc Legendary",
    "epic": "Bậc Epic",
    "rare": "Bậc Rare",
    "common": "Bậc Common",
    "ascendable": "Sẵn sàng đột phá",
    "dupes": "Bản sao trùng loài",
}

BAG_SORT_CYCLE: tuple[tuple[str, str], ...] = (
    ("tier", "Phẩm chất ↓"),
    ("level", "Cấp độ ↓"),
    ("newest", "Mới nhất ↓"),
    ("name", "Tên A–Z"),
)

BULK_DISMANTLE_PRESETS: dict[str, dict[str, Any]] = {
    "common_lv1": {
        "label": "Tách toàn bộ Common (Lv.1)",
        "description": "Chỉ tách Common Lv.1 chưa khóa và chưa trang bị",
        "tiers": ("common",),
        "keep_duplicates": 0,
        "exclude_leveled": True,
    },
    "common_rare_lv1": {
        "label": "Tách Common + Rare (Lv.1)",
        "description": "Chỉ tách Common & Rare Lv.1 chưa khóa và chưa trang bị",
        "tiers": ("common", "rare"),
        "keep_duplicates": 0,
        "exclude_leveled": True,
    },
    "up_to_epic_lv1": {
        "label": "Tách Common + Rare + Epic (Lv.1)",
        "description": "Chỉ tách đến Epic Lv.1 chưa khóa và chưa trang bị",
        "tiers": ("common", "rare", "epic"),
        "keep_duplicates": 0,
        "exclude_leveled": True,
    },
    "dupes_low": {
        "label": "Tách bản sao dư Common & Rare (giữ 1/loài)",
        "description": "Giữ 1 con mạnh nhất mỗi loài, tách bản sao Lv.1 còn lại",
        "tiers": ("common", "rare"),
        "keep_duplicates": 1,
        "exclude_leveled": True,
    },
    "dupes_non_mythic": {
        "label": "Tách bản sao dư trừ Mythic (giữ 1/loài)",
        "description": "Giữ 1 con mạnh nhất mỗi loài, tách bản sao Lv.1 (Common–Legendary)",
        "tiers": ("common", "rare", "epic", "legendary"),
        "keep_duplicates": 1,
        "exclude_leveled": True,
    },
}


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


def filter_and_sort_pets(
    bag: dict[str, Any],
    *,
    filter_key: str = "all",
    sort_key: str = "tier",
) -> list[dict[str, Any]]:
    """Filter and sort bag companions according to UI filter & sort mode."""
    pets: list[dict[str, Any]] = list(bag.get("pets") or [])
    slots = set(bag.get("slots") or [])
    species_counts = Counter(str(p["pet_id"]) for p in pets)

    if filter_key == "equipped":
        pets = [p for p in pets if int(p["id"]) in slots]
    elif filter_key == "locked":
        pets = [p for p in pets if int(p["locked"])]
    elif filter_key in TIERS:
        pets = [p for p in pets if str(p["tier"]) == filter_key]
    elif filter_key == "ascendable":
        pets = [
            p
            for p in pets
            if int(p["ascension_stage"]) < 4
            and int(p["level"]) == 20 * (int(p["ascension_stage"]) + 1)
        ]
    elif filter_key == "dupes":
        pets = [p for p in pets if species_counts[str(p["pet_id"])] > 1]

    if sort_key == "level":
        pets.sort(
            key=lambda p: (
                int(p["level"]),
                int(PET_TIER_META[str(p["tier"])]["order"]),
                -int(p["id"]),
            ),
            reverse=True,
        )
    elif sort_key == "newest":
        pets.sort(key=lambda p: int(p["id"]), reverse=True)
    elif sort_key == "name":
        pets.sort(
            key=lambda p: (
                str(PET_DEFS[str(p["pet_id"])]["name"]).casefold(),
                -int(p["level"]),
                int(p["id"]),
            )
        )
    else:
        # Default: tier desc -> equipped -> level desc -> id asc
        pets.sort(
            key=lambda p: (
                int(PET_TIER_META[str(p["tier"])]["order"]),
                int(int(p["id"]) in slots),
                int(p["level"]),
                -int(p["id"]),
            ),
            reverse=True,
        )
    return pets


def _format_pet_stats_lines(pet: dict[str, Any]) -> str:
    fx = compute_pet_effects(pet)
    return " • ".join(format_stat_entry(k, v) for k, v in fx.items())


def _highest_tier(pulls: list[dict[str, Any]]) -> str:
    return max(
        (str(p["tier"]) for p in pulls),
        key=lambda t: int(PET_TIER_META.get(t, PET_TIER_META["common"])["order"]),
    )


def _format_tier_breakdown(by_tier: dict[str, int]) -> str:
    parts = [
        f"**{PET_TIER_META[t]['name']}** ×{by_tier[t]}"
        for t in reversed(TIERS)
        if by_tier.get(t, 0) > 0
    ]
    return " • ".join(parts) if parts else "Không có"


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
            f"Pity: Epic {pity['epic']}/{pity['epic_max']} · "
            f"Legendary {pity['legendary']}/{pity['legendary_max']} · "
            f"Mythic {pity['mythic']}/{pity['mythic_max']} · "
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
        f"**{t_meta['stars']} {t_meta['name']}** • {flag_txt}",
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
        footer="Dùng nút bên dưới để trang bị, khóa, đột phá, cho ăn hoặc tách nhanh",
        requester=author,
    )
    embed.set_image(url=f"attachment://{filename}")
    return embed


def build_rates_embed(author: UserLike, pv: dict[str, Any]) -> disnake.Embed:
    rates = pv["effective_rates"]
    rate_lines = "\n".join(
        f"**{PET_TIER_META[t]['name']}** ({PET_TIER_META[t]['stars']}): `{rates[t]:.2f}%`"
        for t in reversed(TIERS)
    )
    buffs: list[str] = []
    if pv["error_pct"] > 0:
        buffs.append(f"Con Đường Sai Lầm: `+{pv['error_pct']:.0f}%` rate Epic+")
    if pv["rally_banner_active"]:
        buffs.append("Story Ngọn cờ quy tụ: `×1.5` rate Legendary / Mythic")
    if pv["unbroken_vow_tier"] > 0:
        buffs.append(
            f"Story Lời thề không phai: giảm `{fmt_coins(pv['roll_1_discount'])}`/lượt"
        )
    if pv["acid_equipped"]:
        a_rates = pv["acid_rates"]
        buffs.append(
            f"Acid đang trang bị (mỗi lượt thứ {pv['acid_every_n']}): "
            f"Legendary `{a_rates['legendary']:.2f}%` • Mythic `{a_rates['mythic']:.2f}%`"
        )
    if pv["oldest_dream_pct"] > 0:
        buffs.append(f"Oldest Dream: `+{pv['oldest_dream_pct']:.0f}%` hiệu ứng Story")

    embed = make_embed(
        title="Triệu Hồi Bạn Đồng Hành — Tỉ Lệ & Bảo Hiểm",
        description=(
            f"**Giá hiện tại:** x1 = **{fmt_coins(pv['roll_1_cost'])}** • "
            f"x10 = **{fmt_coins(pv['roll_10_cost'])}**\n"
            f"**Tài sản:** Ví `{fmt_coins(pv['balance'])}` • "
            f"Tinh Hoa `{pv['essence']:,}` • Vé Epic+ `{pv['epic_tickets']}`\n"
            f"**Bảo hiểm (Pity):** Epic `{pv['pity_epic']}/{pv['pity_epic_max']}` • "
            f"Legendary `{pv['pity_legendary']}/{pv['pity_legendary_max']}` • "
            f"Mythic `{pv['pity_mythic']}/{pv['pity_mythic_max']}`"
        ),
        color=Theme.GOLD,
        footer="Bấm nút bên dưới để quay ngay, đổi Vé Epic+ hoặc mở túi bạn đồng hành",
        requester=author,
    )
    embed.add_field(
        name="Tỉ lệ hiệu lực (trần cứng Legendary ≤ 5%, Mythic ≤ 1%)",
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
    return embed


def build_party_embed(author: UserLike, summary: dict[str, Any]) -> disnake.Embed:
    equipped: list[dict[str, Any]] = summary["equipped"]
    slot_cap = int(summary["slot_cap"])
    embed = make_embed(
        title=f"Đội Hình Bạn Đồng Hành ({len(equipped)}/{slot_cap} ô)",
        description=f"Tinh Hoa hiện có: **{summary['essence']:,}** • Chọn nút bên dưới để soi thẻ hoặc tháo nhanh.",
        color=Theme.PRIMARY,
        requester=author,
    )
    if equipped:
        slot_lines: list[str] = []
        unique_lines: list[str] = []
        for idx, p in enumerate(equipped, 1):
            pid = str(p["pet_id"])
            info = PET_DEFS[pid]
            t_meta = PET_TIER_META[str(p["tier"])]
            cap_lv = 20 * (int(p["ascension_stage"]) + 1)
            slot_lines.append(
                f"**Ô {idx}:** `#{p['id']}` **{info['name']}** ({t_meta['name']}) • Lv.{p['level']}/{cap_lv}\n"
                f"  ↳ {_format_pet_stats_lines(p)}"
            )
            udesc = MYTHIC_UNIQUE_DESCRIPTIONS.get(pid)
            if udesc:
                unique_lines.append(f"• **{info['name']}:** {udesc}")
        embed.add_field(name="Đang ra trận", value="\n".join(slot_lines), inline=False)
        if unique_lines:
            embed.add_field(
                name="Kỹ năng Độc Quyền đang kích hoạt",
                value="\n".join(unique_lines),
                inline=False,
            )
    else:
        embed.add_field(
            name="Đang ra trận",
            value="*(Chưa trang bị bạn đồng hành nào. Mở Túi Pet để trang bị tối đa 3 ô!)*",
            inline=False,
        )

    stats: dict[str, float] = summary["stats"]
    if stats:
        stat_text = " • ".join(format_stat_entry(k, v) for k, v in stats.items())
        embed.add_field(name="Tổng chỉ số cộng thêm", value=stat_text, inline=False)

    if summary["synergies"]:
        embed.add_field(
            name="Cộng hưởng đang áp dụng",
            value="\n".join(f"• {s}" for s in summary["synergies"]),
            inline=False,
        )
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
                    description=f"{t_meta['name']} • {t_meta['stars']}",
                )
            )
        super().__init__(
            placeholder="Soi thẻ chi tiết & thao tác nhanh cho từng pet vừa quay...",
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
            None,
        )
        if pet_row is None:
            await interaction.followup.send(
                "Bạn đồng hành này đã được tách khỏi túi.", ephemeral=True
            )
            return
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
        detail_view = PetDetailActionView(
            view.cog, interaction.author.id, int(pet_row["id"]), pet_row, equipped
        )
        await interaction.followup.send(
            embed=embed,
            file=disnake.File(io.BytesIO(png), filename=fname),
            view=detail_view,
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

    @disnake.ui.button(label="Mở Túi", style=disnake.ButtonStyle.secondary, row=0)
    async def bag_btn(
        self, _button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ) -> None:
        if not interaction.guild:
            return
        bag = await asyncio.to_thread(
            self.cog.db.get_pet_bag, interaction.guild.id, interaction.author.id
        )
        view = PetBagView(self.cog, interaction.author.id, bag, 1)
        await interaction.response.send_message(
            embed=view.build_embed(interaction.author), view=view, ephemeral=True
        )


class PetRatesView(disnake.ui.View):
    """Interactive Gacha Hub buttons shown directly under /pet rates."""

    def __init__(self, cog: PetCommands, user_id: int, preview: dict[str, Any]):
        super().__init__(timeout=120.0)
        self.cog = cog
        self.user_id = user_id
        self._busy = False
        self.message: disnake.Message | None = None
        self._sync(preview)

    def _sync(self, preview: dict[str, Any]) -> None:
        self.roll1_btn.label = f"Quay x1 ({fmt_coins(preview['roll_1_cost'])})"
        self.roll10_btn.label = f"Quay x10 ({fmt_coins(preview['roll_10_cost'])})"
        tickets = int(preview.get("epic_tickets", 0))
        self.ticket_btn.label = f"Vé Epic+ ({tickets})"
        self.ticket_btn.disabled = tickets <= 0
        unit_cost = int(preview.get("epic_ticket_essence_cost", 500))
        self.exchange_btn.label = f"Đổi 1 Vé ({unit_cost} TH)"
        self.exchange_btn.disabled = int(preview.get("essence", 0)) < unit_cost

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.user_id:
            await interaction.response.send_message(
                "Hãy dùng `/pet rates` của riêng bạn.", ephemeral=True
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
        if self._busy or not interaction.guild:
            return
        self._busy = True
        try:
            await interaction.response.defer()
            await self.cog._execute_roll(
                interaction, count=count, use_ticket=use_ticket, as_followup=True
            )
            pv = await asyncio.to_thread(
                self.cog.db.get_pet_roll_preview,
                interaction.guild.id,
                interaction.author.id,
            )
            self._sync(pv)
            await interaction.edit_original_response(
                embed=build_rates_embed(interaction.author, pv), view=self
            )
        finally:
            self._busy = False

    @disnake.ui.button(label="Quay x1", style=disnake.ButtonStyle.primary, row=0)
    async def roll1_btn(
        self, _button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ) -> None:
        await self._run_roll(interaction, 1)

    @disnake.ui.button(label="Quay x10", style=disnake.ButtonStyle.success, row=0)
    async def roll10_btn(
        self, _button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ) -> None:
        await self._run_roll(interaction, 10)

    @disnake.ui.button(label="Vé Epic+", style=disnake.ButtonStyle.secondary, row=0)
    async def ticket_btn(
        self, _button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ) -> None:
        await self._run_roll(interaction, 1, use_ticket=True)

    @disnake.ui.button(label="Đổi 1 Vé", style=disnake.ButtonStyle.secondary, row=1)
    async def exchange_btn(
        self, _button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ) -> None:
        if not interaction.guild:
            return
        try:
            res = await asyncio.to_thread(
                self.cog.db.exchange_essence_for_epic_ticket,
                interaction.guild.id,
                interaction.author.id,
                1,
            )
        except EconomyError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        pv = await asyncio.to_thread(
            self.cog.db.get_pet_roll_preview,
            interaction.guild.id,
            interaction.author.id,
        )
        self._sync(pv)
        embed = build_rates_embed(interaction.author, pv)
        embed.add_field(
            name="Cập nhật",
            value=f"Đã đổi **{res['essence_spent']:,} Tinh Hoa** lấy **1 Vé Epic+**.",
            inline=False,
        )
        await interaction.response.edit_message(embed=embed, view=self)

    @disnake.ui.button(label="Mở Túi Pet", style=disnake.ButtonStyle.secondary, row=1)
    async def open_bag_btn(
        self, _button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ) -> None:
        if not interaction.guild:
            return
        bag = await asyncio.to_thread(
            self.cog.db.get_pet_bag, interaction.guild.id, interaction.author.id
        )
        view = PetBagView(self.cog, interaction.author.id, bag, 1)
        await interaction.response.send_message(
            embed=view.build_embed(interaction.author), view=view, ephemeral=True
        )


class PetDetailActionView(disnake.ui.View):
    """Quick equip/lock/ascend/feed/dismantle actions under /pet info framed card."""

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
        self._confirm_dismantle = False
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
        val = salvage_value(str(pet["tier"]), stage)
        self.dismantle_btn.disabled = equipped or bool(pet["locked"])
        if self._confirm_dismantle and not self.dismantle_btn.disabled:
            self.dismantle_btn.label = f"Xác nhận tách (+{val} TH)"
        else:
            self.dismantle_btn.label = f"Tách (+{val} TH)"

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
        if action != "dismantle":
            self._confirm_dismantle = False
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
            disable_all_buttons(self)
            done_embed = success_embed(
                "Đã Tách Bạn Đồng Hành",
                f"{msg}\nTinh Hoa hiện có: **{bag['essence']:,}** *(Bộ sưu tập Codex vẫn được giữ nguyên)*.",
                requester=interaction.author,
            )
            await interaction.edit_original_response(
                embed=done_embed, attachments=[], view=self
            )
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

    @disnake.ui.button(label="Tách", style=disnake.ButtonStyle.danger, row=0)
    async def dismantle_btn(
        self, _button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ) -> None:
        if not interaction.guild:
            return
        if not self._confirm_dismantle:
            self._confirm_dismantle = True
            bag = await asyncio.to_thread(
                self.cog.db.get_pet_bag, interaction.guild.id, interaction.author.id
            )
            pet = next(
                (p for p in bag["pets"] if int(p["id"]) == self.instance_id), None
            )
            if pet is not None:
                self._sync_labels(pet, self.instance_id in bag["slots"])
            await interaction.response.edit_message(view=self)
            return
        await self._do_action(interaction, "dismantle")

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


class _BagFilterSelect(disnake.ui.StringSelect):
    def __init__(self, current_filter: str, bag: dict[str, Any]):
        pets = bag.get("pets") or []
        slots = set(bag.get("slots") or [])
        tier_counts = Counter(str(p["tier"]) for p in pets)
        species_counts = Counter(str(p["pet_id"]) for p in pets)
        asc_cnt = sum(
            1
            for p in pets
            if int(p["ascension_stage"]) < 4
            and int(p["level"]) == 20 * (int(p["ascension_stage"]) + 1)
        )
        dupe_cnt = sum(1 for p in pets if species_counts[str(p["pet_id"])] > 1)
        locked_cnt = sum(1 for p in pets if int(p["locked"]))

        counts_map = {
            "all": len(pets),
            "equipped": len(slots),
            "locked": locked_cnt,
            "mythic": tier_counts.get("mythic", 0),
            "legendary": tier_counts.get("legendary", 0),
            "epic": tier_counts.get("epic", 0),
            "rare": tier_counts.get("rare", 0),
            "common": tier_counts.get("common", 0),
            "ascendable": asc_cnt,
            "dupes": dupe_cnt,
        }
        options = [
            disnake.SelectOption(
                label=f"{label} ({counts_map[key]})",
                value=key,
                default=(key == current_filter),
            )
            for key, label in BAG_FILTER_LABELS.items()
        ]
        super().__init__(
            placeholder="Lọc túi theo bậc hoặc trạng thái...",
            options=options,
            row=1,
        )

    async def callback(self, interaction: disnake.MessageInteraction) -> None:
        view = self.view
        if not isinstance(view, PetBagView):
            return
        view.filter_key = self.values[0]
        view.page = 1
        view._rebuild_controls()
        await interaction.response.edit_message(
            embed=view.build_embed(interaction.author), view=view
        )


class _BagInspectSelect(disnake.ui.StringSelect):
    def __init__(self, pets: list[dict[str, Any]], slots: list[int]):
        options: list[disnake.SelectOption] = []
        for p in pets[:25]:
            info = PET_DEFS[p["pet_id"]]
            t_meta = PET_TIER_META[p["tier"]]
            marks = (" [ĐEO]" if p["id"] in slots else "") + (
                " [KHÓA]" if p["locked"] else ""
            )
            options.append(
                disnake.SelectOption(
                    label=f"#{p['id']} {info['name']}{marks}"[:100],
                    value=str(p["id"]),
                    description=f"{t_meta['name']} • Lv.{p['level']}",
                )
            )
        super().__init__(
            placeholder="Chọn bạn đồng hành để xem thẻ ảnh & quản lý...",
            options=options,
            row=2,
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
    """Interactive Companion Bag with tier/status filtering, sorting, inspect and bulk dismantle."""

    def __init__(
        self,
        cog: PetCommands,
        user_id: int,
        bag: dict[str, Any],
        page: int = 1,
        *,
        filter_key: str = "all",
        sort_key: str = "tier",
    ):
        super().__init__(timeout=180.0)
        self.cog = cog
        self.user_id = user_id
        self.bag = bag
        self.filter_key = filter_key if filter_key in BAG_FILTER_LABELS else "all"
        self.sort_key = sort_key
        self.filtered_pets: list[dict[str, Any]] = []
        self.pages = 1
        self.page = max(1, page)
        self.message: disnake.Message | None = None
        self._rebuild_controls()

    def _sort_label(self) -> str:
        for key, label in BAG_SORT_CYCLE:
            if key == self.sort_key:
                return label
        return BAG_SORT_CYCLE[0][1]

    def _rebuild_controls(self) -> None:
        self.filtered_pets = filter_and_sort_pets(
            self.bag, filter_key=self.filter_key, sort_key=self.sort_key
        )
        self.pages = max(1, (len(self.filtered_pets) + 9) // 10)
        self.page = max(1, min(self.page, self.pages))

        self.prev_btn.disabled = self.page <= 1
        self.next_btn.disabled = self.page >= self.pages
        self.sort_btn.label = f"Sắp xếp: {self._sort_label()}"
        self.bulk_btn.disabled = not any(
            int(p["id"]) not in self.bag["slots"] and not int(p["locked"])
            for p in self.bag["pets"]
        )

        for item in list(self.children):
            if isinstance(item, (_BagFilterSelect, _BagInspectSelect)):
                self.remove_item(item)

        self.add_item(_BagFilterSelect(self.filter_key, self.bag))
        slice_pets = self.filtered_pets[(self.page - 1) * 10 : self.page * 10]
        if slice_pets:
            self.add_item(_BagInspectSelect(slice_pets, self.bag["slots"]))

    def build_embed(self, author: UserLike) -> disnake.Embed:
        filter_lbl = BAG_FILTER_LABELS.get(self.filter_key, "Tất cả")
        header = (
            f"Lọc: **{filter_lbl}** ({len(self.filtered_pets)}/{len(self.bag['pets'])}) • "
            f"Sắp xếp: **{self._sort_label()}**\n"
            f"Tinh Hoa: **{self.bag['essence']:,}** • "
            f"Đội hình: **{len(self.bag['slots'])}/3** • "
            f"Codex: **{len(self.bag['codex'])}/{len(PET_DEFS)}**"
        )
        slice_pets = self.filtered_pets[(self.page - 1) * 10 : self.page * 10]
        if slice_pets:
            rows: list[str] = []
            for p in slice_pets:
                info = PET_DEFS[p["pet_id"]]
                t_meta = PET_TIER_META[p["tier"]]
                marks = (" ✅" if p["id"] in self.bag["slots"] else "") + (
                    " 🔒" if p["locked"] else ""
                )
                cap_lv = 20 * (int(p["ascension_stage"]) + 1)
                asc_mark = (
                    " ⚡"
                    if int(p["ascension_stage"]) < 4 and int(p["level"]) == cap_lv
                    else ""
                )
                fx = compute_pet_effects(p)
                top_stats = " · ".join(
                    format_stat_entry(k, v) for k, v in list(fx.items())[:2]
                )
                rows.append(
                    f"`#{p['id']}` **{info['name']}** ({t_meta['name']}){marks}{asc_mark} • "
                    f"Lv.{p['level']}/{cap_lv} • *{top_stats}*"
                )
            body = "\n".join(rows)
        else:
            body = "*(Không có bạn đồng hành nào khớp bộ lọc này.)*"

        return make_embed(
            title=f"Túi Bạn Đồng Hành — Trang {self.page}/{self.pages}",
            description=f"{header}\n\n{body}",
            color=Theme.PRIMARY,
            footer="Chọn pet ở menu dưới để xem thẻ ảnh • ⚡ = đủ cấp đột phá",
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

    @disnake.ui.button(label="◀ Trước", style=disnake.ButtonStyle.secondary, row=0)
    async def prev_btn(
        self, _button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ) -> None:
        self.page = max(1, self.page - 1)
        self._rebuild_controls()
        await interaction.response.edit_message(
            embed=self.build_embed(interaction.author), view=self
        )

    @disnake.ui.button(label="Sau ▶", style=disnake.ButtonStyle.secondary, row=0)
    async def next_btn(
        self, _button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ) -> None:
        self.page = min(self.pages, self.page + 1)
        self._rebuild_controls()
        await interaction.response.edit_message(
            embed=self.build_embed(interaction.author), view=self
        )

    @disnake.ui.button(label="Sắp xếp", style=disnake.ButtonStyle.secondary, row=0)
    async def sort_btn(
        self, _button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ) -> None:
        keys = [k for k, _ in BAG_SORT_CYCLE]
        cur_idx = keys.index(self.sort_key) if self.sort_key in keys else 0
        self.sort_key = keys[(cur_idx + 1) % len(keys)]
        self.page = 1
        self._rebuild_controls()
        await interaction.response.edit_message(
            embed=self.build_embed(interaction.author), view=self
        )

    @disnake.ui.button(label="Tách hàng loạt", style=disnake.ButtonStyle.danger, row=0)
    async def bulk_btn(
        self, _button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ) -> None:
        if not interaction.guild:
            return
        bag = await asyncio.to_thread(
            self.cog.db.get_pet_bag, interaction.guild.id, interaction.author.id
        )
        bulk_view = PetBulkDismantleView(self.cog, interaction.author.id, bag)
        await interaction.response.edit_message(
            embed=bulk_view.build_embed(interaction.author), view=bulk_view
        )

    @disnake.ui.button(label="Đội hình", style=disnake.ButtonStyle.primary, row=0)
    async def team_btn(
        self, _button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ) -> None:
        if not interaction.guild:
            return
        summary = await asyncio.to_thread(
            self.cog.db.get_pet_party_summary,
            interaction.guild.id,
            interaction.author.id,
        )
        team_view = PetTeamView(self.cog, interaction.author.id, summary)
        await interaction.response.edit_message(
            embed=build_party_embed(interaction.author, summary), view=team_view
        )


class _BulkPresetSelect(disnake.ui.StringSelect):
    def __init__(self, bag: dict[str, Any]):
        options = [
            disnake.SelectOption(
                label=cfg["label"],
                value=key,
                description=cfg["description"][:100],
            )
            for key, cfg in BULK_DISMANTLE_PRESETS.items()
        ]
        super().__init__(
            placeholder="Chọn nhanh chế độ tách theo bậc / bản sao dư...",
            options=options,
            row=1,
        )
        self._bag = bag

    async def callback(self, interaction: disnake.MessageInteraction) -> None:
        view = self.view
        if not isinstance(view, PetBulkDismantleView) or not interaction.guild:
            return
        preset_key = self.values[0]
        cfg = BULK_DISMANTLE_PRESETS[preset_key]
        preview = await asyncio.to_thread(
            view.cog.db.preview_bulk_dismantle,
            interaction.guild.id,
            interaction.author.id,
            tiers=cfg["tiers"],
            keep_duplicates=cfg["keep_duplicates"],
            exclude_leveled=cfg["exclude_leveled"],
        )
        if preview["count"] <= 0:
            await interaction.response.send_message(
                f"Không có bạn đồng hành nào phù hợp với **{cfg['label']}** (pet đang đeo, đã khóa hoặc trên Lv.1 được bảo vệ).",
                ephemeral=True,
            )
            return
        confirm_view = ConfirmBulkDismantleView(
            view.cog,
            interaction.author.id,
            title=cfg["label"],
            preview=preview,
            tiers=cfg["tiers"],
            keep_duplicates=cfg["keep_duplicates"],
            exclude_leveled=cfg["exclude_leveled"],
        )
        await interaction.response.edit_message(
            embed=confirm_view.build_embed(interaction.author), view=confirm_view
        )


class _BulkManualSelect(disnake.ui.StringSelect):
    def __init__(self, eligible_slice: list[dict[str, Any]]):
        options: list[disnake.SelectOption] = []
        for p in eligible_slice[:25]:
            info = PET_DEFS[p["pet_id"]]
            t_meta = PET_TIER_META[p["tier"]]
            val = salvage_value(str(p["tier"]), int(p["ascension_stage"]))
            options.append(
                disnake.SelectOption(
                    label=f"#{p['id']} {info['name']} (+{val} TH)"[:100],
                    value=str(p["id"]),
                    description=f"{t_meta['name']} • Lv.{p['level']}",
                )
            )
        super().__init__(
            placeholder="Hoặc tick chọn thủ công nhiều pet (tối đa 25 con/lần)...",
            min_values=1,
            max_values=len(options),
            options=options,
            row=2,
        )

    async def callback(self, interaction: disnake.MessageInteraction) -> None:
        view = self.view
        if not isinstance(view, PetBulkDismantleView) or not interaction.guild:
            return
        picked_ids = [int(v) for v in self.values]
        preview = await asyncio.to_thread(
            view.cog.db.preview_bulk_dismantle,
            interaction.guild.id,
            interaction.author.id,
            instance_ids=picked_ids,
        )
        if preview["count"] <= 0:
            await interaction.response.send_message(
                "Các pet đã chọn không còn đủ điều kiện tách.", ephemeral=True
            )
            return
        confirm_view = ConfirmBulkDismantleView(
            view.cog,
            interaction.author.id,
            title=f"Tách thủ công {preview['count']} bạn đồng hành",
            preview=preview,
            instance_ids=preview["instance_ids"],
        )
        await interaction.response.edit_message(
            embed=confirm_view.build_embed(interaction.author), view=confirm_view
        )


class PetBulkDismantleView(disnake.ui.View):
    """Interactive Bulk Dismantle Hub: quick presets + multi-select manual picker."""

    def __init__(
        self,
        cog: PetCommands,
        user_id: int,
        bag: dict[str, Any],
        page: int = 1,
    ):
        super().__init__(timeout=180.0)
        self.cog = cog
        self.user_id = user_id
        self.bag = bag
        slots = set(bag["slots"])
        self.eligible: list[dict[str, Any]] = [
            p
            for p in filter_and_sort_pets(bag, filter_key="all", sort_key="tier")
            if int(p["id"]) not in slots and not int(p["locked"])
        ]
        # Put Common/Rare first for easier bulk selection
        self.eligible.sort(
            key=lambda p: (
                int(PET_TIER_META[str(p["tier"])]["order"]),
                int(p["level"]),
                int(p["id"]),
            )
        )
        self.pages = max(1, (len(self.eligible) + 24) // 25)
        self.page = max(1, min(page, self.pages))
        self.message: disnake.Message | None = None
        self._rebuild_controls()

    def _rebuild_controls(self) -> None:
        self.prev_btn.disabled = self.page <= 1
        self.next_btn.disabled = self.page >= self.pages
        for item in list(self.children):
            if isinstance(item, (_BulkPresetSelect, _BulkManualSelect)):
                self.remove_item(item)
        if self.eligible:
            self.add_item(_BulkPresetSelect(self.bag))
            slice_pets = self.eligible[(self.page - 1) * 25 : self.page * 25]
            if slice_pets:
                self.add_item(_BulkManualSelect(slice_pets))

    def build_embed(self, author: UserLike) -> disnake.Embed:
        by_tier = Counter(str(p["tier"]) for p in self.eligible)
        total_possible = sum(
            salvage_value(str(p["tier"]), int(p["ascension_stage"]))
            for p in self.eligible
        )
        protected = len(self.bag["pets"]) - len(self.eligible)
        return make_embed(
            title=f"Tách Hàng Loạt Bạn Đồng Hành — Trang {self.page}/{self.pages}",
            description=(
                f"Có thể tách: **{len(self.eligible)}** con ({_format_tier_breakdown(dict(by_tier))})\n"
                f"Đang được bảo vệ (đang đeo / đã khóa): **{protected}** con\n"
                f"Tinh Hoa hiện có: **{self.bag['essence']:,}** • Giá trị tối đa phần mở khóa: **+{total_possible:,} Tinh Hoa**\n\n"
                "Chọn **chế độ tách nhanh** hoặc **tick nhiều pet thủ công** bên dưới. "
                "Mọi thao tác đều có bước xác nhận trước khi tách và **không làm mất Codex**."
            ),
            color=Theme.WARNING,
            requester=author,
        )

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.user_id:
            await interaction.response.send_message(
                "Hãy mở `/pet dismantle` của riêng bạn.", ephemeral=True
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

    @disnake.ui.button(label="Quay lại Túi", style=disnake.ButtonStyle.secondary, row=0)
    async def back_btn(
        self, _button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ) -> None:
        if not interaction.guild:
            return
        bag = await asyncio.to_thread(
            self.cog.db.get_pet_bag, interaction.guild.id, interaction.author.id
        )
        bag_view = PetBagView(self.cog, interaction.author.id, bag, 1)
        await interaction.response.edit_message(
            embed=bag_view.build_embed(interaction.author), view=bag_view
        )


class ConfirmBulkDismantleView(disnake.ui.View):
    """Explicit 2-step confirmation screen before executing an atomic bulk dismantle."""

    def __init__(
        self,
        cog: PetCommands,
        user_id: int,
        *,
        title: str,
        preview: dict[str, Any],
        instance_ids: list[int] | None = None,
        tiers: tuple[str, ...] | None = None,
        keep_duplicates: int = 0,
        exclude_leveled: bool = True,
    ):
        super().__init__(timeout=90.0)
        self.cog = cog
        self.user_id = user_id
        self.title = title
        self.preview = preview
        self.instance_ids = instance_ids
        self.tiers = tiers
        self.keep_duplicates = keep_duplicates
        self.exclude_leveled = exclude_leveled
        self._busy = False
        self.confirm_btn.label = (
            f"Xác nhận tách {preview['count']} con (+{preview['essence_gain']:,} TH)"
        )

    def build_embed(self, author: UserLike) -> disnake.Embed:
        sample = ", ".join(self.preview["sample_names"])
        if self.preview["count"] > len(self.preview["sample_names"]):
            sample += f", ... (+{self.preview['count'] - len(self.preview['sample_names'])} con khác)"
        return warning_embed(
            f"Xác nhận: {self.title}",
            (
                f"• Số lượng sẽ tách: **{self.preview['count']}** bạn đồng hành\n"
                f"• Phân bổ theo bậc: {_format_tier_breakdown(self.preview['by_tier'])}\n"
                f"• Tinh Hoa nhận được: **+{self.preview['essence_gain']:,} Tinh Hoa**\n"
                f"• Danh sách mẫu: {sample}\n\n"
                "*Thao tác tách là vĩnh viễn. Pet đang trang bị, đã khóa và tiến độ Codex không bị ảnh hưởng.*"
            ),
            requester=author,
        )

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.user_id:
            await interaction.response.send_message(
                "Chỉ chủ tài khoản mới được xác nhận tách.", ephemeral=True
            )
            return False
        return True

    @disnake.ui.button(label="Xác nhận tách", style=disnake.ButtonStyle.danger, row=0)
    async def confirm_btn(
        self, _button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ) -> None:
        if self._busy or not interaction.guild:
            return
        self._busy = True
        try:
            res = await asyncio.to_thread(
                self.cog.db.bulk_dismantle_companions,
                interaction.guild.id,
                interaction.author.id,
                instance_ids=self.instance_ids,
                tiers=self.tiers,
                keep_duplicates=self.keep_duplicates,
                exclude_leveled=self.exclude_leveled,
            )
        except EconomyError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            self._busy = False
            return

        bag = await asyncio.to_thread(
            self.cog.db.get_pet_bag, interaction.guild.id, interaction.author.id
        )
        next_view = PetBulkDismantleView(self.cog, interaction.author.id, bag)
        embed = success_embed(
            "Tách Hàng Loạt Thành Công",
            (
                f"Đã tách **{res['removed_count']}** bạn đồng hành ({_format_tier_breakdown(res['by_tier'])}).\n"
                f"Nhận được: **+{res['essence_gained']:,} Tinh Hoa** • "
                f"Tổng Tinh Hoa: **{res['essence_total']:,}**."
            ),
            requester=interaction.author,
        )
        await interaction.response.edit_message(embed=embed, view=next_view)

    @disnake.ui.button(
        label="Hủy / Quay lại", style=disnake.ButtonStyle.secondary, row=0
    )
    async def cancel_btn(
        self, _button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ) -> None:
        if not interaction.guild:
            return
        bag = await asyncio.to_thread(
            self.cog.db.get_pet_bag, interaction.guild.id, interaction.author.id
        )
        bulk_view = PetBulkDismantleView(self.cog, interaction.author.id, bag)
        await interaction.response.edit_message(
            embed=bulk_view.build_embed(interaction.author), view=bulk_view
        )


class _TeamInspectButton(disnake.ui.Button):
    def __init__(self, slot_idx: int, pet: dict[str, Any]):
        name = PET_DEFS[str(pet["pet_id"])]["name"]
        super().__init__(
            label=f"Ô {slot_idx}: {name}"[:80],
            style=disnake.ButtonStyle.secondary,
            row=0,
        )
        self.instance_id = int(pet["id"])

    async def callback(self, interaction: disnake.MessageInteraction) -> None:
        view = self.view
        if not isinstance(view, PetTeamView) or not interaction.guild:
            return
        await interaction.response.defer(ephemeral=True)
        bag = await asyncio.to_thread(
            view.cog.db.get_pet_bag, interaction.guild.id, interaction.author.id
        )
        pet = next((p for p in bag["pets"] if int(p["id"]) == self.instance_id), None)
        if pet is None:
            await interaction.followup.send(
                "Không tìm thấy bạn đồng hành này.", ephemeral=True
            )
            return
        equipped = self.instance_id in bag["slots"]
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
        action_view = PetDetailActionView(
            view.cog, interaction.author.id, self.instance_id, pet, equipped
        )
        await interaction.followup.send(
            embed=embed,
            file=disnake.File(io.BytesIO(png), filename=fname),
            view=action_view,
            ephemeral=True,
        )


class PetTeamView(disnake.ui.View):
    """Interactive Party view showing equipped slots with quick card inspect & bag jump."""

    def __init__(self, cog: PetCommands, user_id: int, summary: dict[str, Any]):
        super().__init__(timeout=180.0)
        self.cog = cog
        self.user_id = user_id
        self.message: disnake.Message | None = None
        for idx, pet in enumerate(summary["equipped"][:3], 1):
            self.add_item(_TeamInspectButton(idx, pet))

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.user_id:
            await interaction.response.send_message(
                "Hãy dùng `/pet team` của riêng bạn.", ephemeral=True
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

    @disnake.ui.button(label="Mở Túi Pet", style=disnake.ButtonStyle.primary, row=1)
    async def open_bag_btn(
        self, _button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ) -> None:
        if not interaction.guild:
            return
        bag = await asyncio.to_thread(
            self.cog.db.get_pet_bag, interaction.guild.id, interaction.author.id
        )
        bag_view = PetBagView(self.cog, interaction.author.id, bag, 1)
        await interaction.response.edit_message(
            embed=bag_view.build_embed(interaction.author), view=bag_view
        )

    @disnake.ui.button(label="Làm mới", style=disnake.ButtonStyle.secondary, row=1)
    async def refresh_btn(
        self, _button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ) -> None:
        if not interaction.guild:
            return
        summary = await asyncio.to_thread(
            self.cog.db.get_pet_party_summary,
            interaction.guild.id,
            interaction.author.id,
        )
        refreshed = PetTeamView(self.cog, interaction.author.id, summary)
        await interaction.response.edit_message(
            embed=build_party_embed(interaction.author, summary), view=refreshed
        )


class _CodexTierSelect(disnake.ui.StringSelect):
    def __init__(self, current_filter: str):
        options = [
            disnake.SelectOption(
                label="Tổng quan tất cả bậc",
                value="all",
                default=(current_filter == "all"),
            ),
            disnake.SelectOption(
                label="Chưa sở hữu",
                value="missing",
                default=(current_filter == "missing"),
            ),
            *(
                disnake.SelectOption(
                    label=f"Bậc {PET_TIER_META[t]['name']} ({PET_TIER_META[t]['stars']})",
                    value=t,
                    default=(current_filter == t),
                )
                for t in reversed(TIERS)
            ),
        ]
        super().__init__(
            placeholder="Lọc bộ sưu tập theo bậc...", options=options, row=0
        )

    async def callback(self, interaction: disnake.MessageInteraction) -> None:
        view = self.view
        if not isinstance(view, PetCodexView):
            return
        view.tier_filter = self.values[0]
        view._rebuild()
        await interaction.response.edit_message(
            embed=view.build_embed(interaction.author), view=view
        )


class _CodexSpeciesPreviewSelect(disnake.ui.StringSelect):
    def __init__(self, species_ids: list[str], owned: set[str]):
        options: list[disnake.SelectOption] = []
        for pid in species_ids[:25]:
            info = PET_DEFS[pid]
            t_meta = PET_TIER_META[info["tier"]]
            status = "Đã sở hữu" if pid in owned else "Chưa sở hữu"
            options.append(
                disnake.SelectOption(
                    label=f"{info['name']}"[:100],
                    value=pid,
                    description=f"{t_meta['name']} • {status}",
                )
            )
        super().__init__(
            placeholder="Xem thử thẻ ảnh & chỉ số gốc của từng loài...",
            options=options,
            row=1,
        )

    async def callback(self, interaction: disnake.MessageInteraction) -> None:
        view = self.view
        if not isinstance(view, PetCodexView):
            return
        pid = self.values[0]
        await interaction.response.defer(ephemeral=True)
        png = await asyncio.to_thread(render_companion_card, pid)
        info = PET_DEFS[pid]
        t_meta = PET_TIER_META[info["tier"]]
        owned_txt = (
            "✅ Đã mở khóa trong Codex"
            if pid in view.owned
            else "⬜ Chưa sở hữu loài này"
        )
        sample_pet = {"pet_id": pid, "level": 1, "ascension_stage": 0}
        max_pet = {"pet_id": pid, "level": 100, "ascension_stage": 4}
        lines = [
            f"**{t_meta['stars']} {t_meta['name']}** • {owned_txt}",
            f"**Chỉ số Lv.1:** {_format_pet_stats_lines(sample_pet)}",
            f"**Chỉ số Lv.100 (×2):** {_format_pet_stats_lines(max_pet)}",
        ]
        udesc = MYTHIC_UNIQUE_DESCRIPTIONS.get(pid)
        if udesc:
            lines.append(f"\n**Kỹ năng Độc Quyền:** {udesc}")
        fname = f"codex_{pid}.png"
        embed = make_embed(
            title=f"Codex — {info['name']}",
            description="\n".join(lines),
            color=int(t_meta["color"]),
            requester=interaction.author,
        )
        embed.set_image(url=f"attachment://{fname}")
        await interaction.followup.send(
            embed=embed,
            file=disnake.File(io.BytesIO(png), filename=fname),
            ephemeral=True,
        )


class PetCodexView(disnake.ui.View):
    """Interactive Codex browser with tier filters and collectible card preview."""

    def __init__(self, user_id: int, owned_ids: list[str], tier_filter: str = "all"):
        super().__init__(timeout=180.0)
        self.user_id = user_id
        self.owned: set[str] = set(owned_ids)
        self.tier_filter = tier_filter
        self.message: disnake.Message | None = None
        self._rebuild()

    def _filtered_species(self) -> list[str]:
        if self.tier_filter == "missing":
            return [
                pid
                for t in reversed(TIERS)
                for pid, m in PET_DEFS.items()
                if m["tier"] == t and pid not in self.owned
            ]
        if self.tier_filter in TIERS:
            return [pid for pid, m in PET_DEFS.items() if m["tier"] == self.tier_filter]
        # Default "all": prioritize highest tiers first for preview dropdown
        return [
            pid
            for t in reversed(TIERS)
            for pid, m in PET_DEFS.items()
            if m["tier"] == t
        ]

    def _rebuild(self) -> None:
        self.clear_items()
        self.add_item(_CodexTierSelect(self.tier_filter))
        species = self._filtered_species()
        if species:
            self.add_item(_CodexSpeciesPreviewSelect(species, self.owned))

    def build_embed(self, author: UserLike) -> disnake.Embed:
        embed = make_embed(
            title=f"Bộ Sưu Tập Bạn Đồng Hành — {len(self.owned)}/{len(PET_DEFS)} Loài",
            description="Sở hữu **50 / 55 / 60 / 65** loài để mở Story **Muôn thú hiệu triệu**. Chọn loài bên dưới để xem thẻ ảnh & chỉ số gốc.",
            color=Theme.PRIMARY,
            requester=author,
        )
        if self.tier_filter == "missing":
            missing = self._filtered_species()
            text = (
                ", ".join(
                    f"**{PET_DEFS[pid]['name']}** ({PET_TIER_META[PET_DEFS[pid]['tier']]['name']})"
                    for pid in missing
                )
                if missing
                else "Bạn đã sưu tầm trọn bộ 65/65 loài!"
            )
            if len(text) > 1000:
                text = text[:997] + "..."
            embed.add_field(
                name=f"Còn thiếu ({len(missing)} loài)", value=text, inline=False
            )
            return embed

        tiers_to_show = (
            (self.tier_filter,) if self.tier_filter in TIERS else tuple(reversed(TIERS))
        )
        for tier in tiers_to_show:
            t_meta = PET_TIER_META[tier]
            all_tier = [pid for pid, meta in PET_DEFS.items() if meta["tier"] == tier]
            have_cnt = sum(1 for pid in all_tier if pid in self.owned)
            if self.tier_filter in TIERS:
                val = ", ".join(
                    f"**{PET_DEFS[pid]['name']}**"
                    if pid in self.owned
                    else f"~~{PET_DEFS[pid]['name']}~~"
                    for pid in all_tier
                )
            else:
                have_names = [
                    PET_DEFS[pid]["name"] for pid in all_tier if pid in self.owned
                ]
                val = (
                    ", ".join(have_names) if have_names else "*(Chưa mở khóa loài nào)*"
                )
            if len(val) > 1000:
                val = val[:997] + "..."
            embed.add_field(
                name=f"{t_meta['stars']} {t_meta['name']} ({have_cnt}/{len(all_tier)})",
                value=val,
                inline=False,
            )
        return embed

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.user_id:
            await interaction.response.send_message(
                "Hãy dùng `/pet codex` của riêng bạn.", ephemeral=True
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
        description="Triệu hồi Bạn Đồng Hành (x1, x10 hoặc dùng Vé Epic+) kèm thẻ ảnh",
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
                "Dùng Vé Epic+ (đảm bảo Epic+)": "ticket",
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
        description="Trung tâm triệu hồi: xem tỉ lệ, pity, đổi Vé Epic+ và quay nhanh",
    )
    async def pet_rates(self, inter: disnake.ApplicationCommandInteraction):
        if not inter.guild or inter.response.is_done():
            return
        pv = await asyncio.to_thread(
            self.db.get_pet_roll_preview, inter.guild.id, inter.author.id
        )
        view = PetRatesView(self, inter.author.id, pv)
        await inter.response.send_message(
            embed=build_rates_embed(inter.author, pv), view=view, ephemeral=True
        )
        try:
            view.message = await inter.original_response()
        except disnake.HTTPException:
            pass

    @pet_group.sub_command(
        name="team",
        description="Xem đội hình bạn đồng hành đang trang bị, tổng chỉ số và cộng hưởng",
    )
    async def pet_team(self, inter: disnake.ApplicationCommandInteraction):
        if not inter.guild or inter.response.is_done():
            return
        summary = await asyncio.to_thread(
            self.db.get_pet_party_summary, inter.guild.id, inter.author.id
        )
        view = PetTeamView(self, inter.author.id, summary)
        await inter.response.send_message(
            embed=build_party_embed(inter.author, summary), view=view, ephemeral=True
        )
        try:
            view.message = await inter.original_response()
        except disnake.HTTPException:
            pass

    @pet_group.sub_command(
        name="dismantle",
        description="Mở menu tách hàng loạt bạn đồng hành lấy Tinh Hoa (có xác nhận an toàn)",
    )
    async def pet_dismantle(self, inter: disnake.ApplicationCommandInteraction):
        if not inter.guild or inter.response.is_done():
            return
        bag = await asyncio.to_thread(
            self.db.get_pet_bag, inter.guild.id, inter.author.id
        )
        view = PetBulkDismantleView(self, inter.author.id, bag)
        await inter.response.send_message(
            embed=view.build_embed(inter.author), view=view, ephemeral=True
        )
        try:
            view.message = await inter.original_response()
        except disnake.HTTPException:
            pass

    @pet_group.sub_command(
        name="exchange",
        description="Đổi 500 Tinh Hoa Linh Thú lấy 1 Vé Epic+ (đảm bảo Epic trở lên)",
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
        description="Xem ảnh thẻ và thao tác nhanh cho một bạn đồng hành",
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
        name="bag",
        description="Xem túi bạn đồng hành kèm bộ lọc, sắp xếp, soi thẻ và tách hàng loạt",
    )
    async def pet_bag(
        self,
        inter: disnake.ApplicationCommandInteraction,
        page: int = commands.Param(default=1, ge=1),
        tier: str = commands.Param(
            default="all",
            description="Lọc nhanh ngay khi mở túi",
            choices={
                "Tất cả": "all",
                "Đang trang bị": "equipped",
                "Đã khóa": "locked",
                "Mythic": "mythic",
                "Legendary": "legendary",
                "Epic": "epic",
                "Rare": "rare",
                "Common": "common",
                "Sẵn sàng đột phá": "ascendable",
                "Bản sao trùng loài": "dupes",
            },
        ),
    ):
        if not inter.guild or inter.response.is_done():
            return
        bag = await asyncio.to_thread(
            self.db.get_pet_bag, inter.guild.id, inter.author.id
        )
        view = PetBagView(self, inter.author.id, bag, page, filter_key=tier)
        await inter.response.send_message(
            embed=view.build_embed(inter.author), view=view, ephemeral=True
        )
        try:
            view.message = await inter.original_response()
        except disnake.HTTPException:
            pass

    @pet_group.sub_command(
        name="codex",
        description="Bộ sưu tập các loài bạn đồng hành kèm lọc bậc và xem trước thẻ ảnh",
    )
    async def pet_codex(self, inter: disnake.ApplicationCommandInteraction):
        if not inter.guild or inter.response.is_done():
            return
        bag = await asyncio.to_thread(
            self.db.get_pet_bag, inter.guild.id, inter.author.id
        )
        view = PetCodexView(inter.author.id, bag["codex"])
        await inter.response.send_message(
            embed=view.build_embed(inter.author), view=view, ephemeral=True
        )
        try:
            view.message = await inter.original_response()
        except disnake.HTTPException:
            pass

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
