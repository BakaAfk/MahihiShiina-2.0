"""Companion Pet Gacha & Progression slash commands (/pet roll|bag|equip|upgrade|codex|config)."""

from __future__ import annotations

import asyncio
from typing import Any

import disnake
from disnake.ext import commands

import config
from utils.economy_db import (
    EconomyError,
    InsufficientFundsError,
    fmt_coins,
    get_economy_db,
)
from utils.story_pet_data import (
    PET_ARCHETYPE_LABELS,
    PET_DEFS,
    PET_ORDER,
    PET_TIER_META,
    compute_pet_effects,
    compute_pet_upgrade_cost,
    get_pet_def,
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

PET_CONFIG_KEYS: dict[str, str] = {
    "roll_1_cost": "PET_CONFIG.roll_1_cost",
    "roll_10_cost": "PET_CONFIG.roll_10_cost",
    "rate_common": "PET_CONFIG.rate_common",
    "rate_rare": "PET_CONFIG.rate_rare",
    "rate_epic": "PET_CONFIG.rate_epic",
    "rate_legendary": "PET_CONFIG.rate_legendary",
    "rate_mythic": "PET_CONFIG.rate_mythic",
    "pity_epic": "PET_CONFIG.pity_epic",
    "pity_legendary": "PET_CONFIG.pity_legendary",
    "pity_mythic": "PET_CONFIG.pity_mythic",
    "upgrade_essence_base": "PET_CONFIG.upgrade_essence_base",
    "upgrade_coin_base": "PET_CONFIG.upgrade_coin_base",
}


def format_pet_effect_line(archetype: str, fx: dict[str, Any]) -> str:
    if archetype == "work":
        return f"`+{fx['work_pct']}%` thu nhập `/work` & `+{fx['daily_pct']}%` thưởng `/daily`"
    if archetype == "boss":
        t_txt = f" & cào `{fx['boss_tough_break_3r']}` Định Lực Boss mỗi 3 vòng" if fx["boss_tough_break_3r"] > 0 else ""
        return f"Hồi `{fx['boss_heal_pct']}%` HP tối đa mỗi vòng `/boss`{t_txt}"
    if archetype == "guard":
        return f"`+{fx['bank_cap_pct']}%` hạn mức Ngân hàng & giảm `{fx['rob_loss_reduce_pct']}%` coin bị `/rob`"
    if archetype == "mystic":
        dig_pct = int(round(float(fx["extra_digestion_chance"]) * 100))
        return f"`+{fx['exp_pct']}%` Tu Vi nhận được & `{dig_pct}%` cơ hội cộng thêm `+2%` Tiêu Hóa khi `/work`"
    return ""


class PetRollAgainView(disnake.ui.View):
    """Quick replay buttons after opening 1 or 10 Pet Contracts."""

    def __init__(self, cog: "PetCommands", user_id: int):
        super().__init__(timeout=60.0)
        self.cog = cog
        self.user_id = user_id
        pet_cfg = config.get_setting("PET_CONFIG", {}) or {}
        c1 = int(pet_cfg.get("roll_1_cost", 1500))
        c10 = int(pet_cfg.get("roll_10_cost", 13500))
        self.roll1_btn.label = f"Quay tiếp x1 ({fmt_coins(c1)})"
        self.roll10_btn.label = f"Quay tiếp x10 ({fmt_coins(c10)})"

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.user_id:
            await interaction.response.send_message("Hãy tự dùng `/pet roll` để mở Khế Ước của bạn.", ephemeral=True)
            return False
        return True

    @disnake.ui.button(label="Quay tiếp x1", style=disnake.ButtonStyle.primary)
    async def roll1_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        await self.cog._execute_roll(interaction, 1, edit_existing=True)

    @disnake.ui.button(label="Quay tiếp x10", style=disnake.ButtonStyle.success)
    async def roll10_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        await self.cog._execute_roll(interaction, 10, edit_existing=True)


class PetCommands(commands.Cog):
    """Companion Pet Gacha, Star-Merge & Level-Up system (/pet)."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.db = get_economy_db()

    async def _ensure_enabled(self, inter: disnake.ApplicationCommandInteraction | disnake.MessageInteraction) -> bool:
        if inter.guild is None:
            if isinstance(inter, disnake.ApplicationCommandInteraction):
                await send_error(inter, "Lệnh này chỉ sử dụng trong server.")
            return False
        if not config.is_feature_enabled("economy", True):
            if isinstance(inter, disnake.ApplicationCommandInteraction):
                await send_error(inter, "Hệ thống Economy hiện đang tắt trên server này.")
            return False
        if not config.is_feature_enabled("pets", True):
            if isinstance(inter, disnake.ApplicationCommandInteraction):
                await send_error(inter, "Hệ thống Linh Thú (`/pet`) hiện đang tạm tắt trong cấu hình server.")
            return False
        ch_err = config.check_economy_channel_access(getattr(inter, "channel", None))
        if ch_err:
            if isinstance(inter, disnake.ApplicationCommandInteraction):
                await send_error(inter, ch_err, title="Kênh bị giới hạn lệnh Economy")
            return False
        return True

    async def _autocomplete_owned_pets(
        self,
        inter: disnake.ApplicationCommandInteraction,
        user_input: str,
    ) -> dict[str, str]:
        q = (user_input or "").strip().lower()
        choices: dict[str, str] = {"Cho Linh Thú nghỉ ngơi (clear)": "clear"}
        if inter.guild is None:
            return choices
        bag = await asyncio.to_thread(self.db.get_pet_bag, inter.guild.id, inter.author.id)
        for p in bag["pets"]:
            label = f"{p['tier_tag']} {p['name']} (Lv.{p['level']} • {'★' * p['stars']})"[:95]
            if not q or q in label.lower() or q in p["pet_id"]:
                choices[label] = p["pet_id"]
        return dict(list(choices.items())[:25])

    async def _autocomplete_upgradable_pets(
        self,
        inter: disnake.ApplicationCommandInteraction,
        user_input: str,
    ) -> dict[str, str]:
        q = (user_input or "").strip().lower()
        if inter.guild is None:
            return {}
        pet_cfg = config.get_setting("PET_CONFIG", {}) or {}
        ess_base = int(pet_cfg.get("upgrade_essence_base", 10))
        coin_base = int(pet_cfg.get("upgrade_coin_base", 800))
        bag = await asyncio.to_thread(self.db.get_pet_bag, inter.guild.id, inter.author.id)
        choices: dict[str, str] = {}
        for p in bag["pets"]:
            if int(p["level"]) >= 10:
                continue
            ess_c, coin_c = compute_pet_upgrade_cost(
                p["tier"], p["level"], essence_base=ess_base, coin_base=coin_base
            )
            label = f"{p['tier_tag']} {p['name']} (Lv.{p['level']}->Lv.{p['level'] + 1}: {ess_c} Tinh Hoa + {coin_c:,} SC)"[:95]
            if not q or q in label.lower() or q in p["pet_id"]:
                choices[label] = p["pet_id"]
        return dict(list(choices.items())[:25])

    async def _execute_roll(
        self,
        inter: disnake.ApplicationCommandInteraction | disnake.MessageInteraction,
        count: int,
        *,
        edit_existing: bool = False,
    ) -> None:
        if not await self._ensure_enabled(inter):
            if edit_existing:
                await inter.response.send_message("Tính năng Linh Thú hiện không khả dụng ở kênh này.", ephemeral=True)
            return

        try:
            res = await asyncio.to_thread(self.db.roll_pets, inter.guild.id, inter.author.id, count)
        except InsufficientFundsError as exc:
            msg = f"Cần **{fmt_coins(exc.required)}** trong ví tiền mặt để mở Khế Ước (hiện có **{fmt_coins(exc.balance)}**)."
            if edit_existing:
                await inter.response.send_message(embed=warning_embed("Không đủ tiền mặt", msg), ephemeral=True)
            else:
                await send_error(inter, msg)
            return
        except EconomyError as exc:
            if edit_existing:
                await inter.response.send_message(embed=warning_embed("Không thể mở Khế Ước", str(exc)), ephemeral=True)
            else:
                await send_error(inter, str(exc))
            return

        pet_cfg = config.get_setting("PET_CONFIG", {}) or {}
        cap_e = int(pet_cfg.get("pity_epic", 15))
        cap_l = int(pet_cfg.get("pity_legendary", 80))
        cap_m = int(pet_cfg.get("pity_mythic", 400))

        best_order = 1
        lines: list[str] = []
        for idx, item in enumerate(res["results"], start=1):
            t_order = PET_TIER_META[item["tier"]]["order"]
            best_order = max(best_order, t_order)
            if item["status"] == "new":
                st_txt = "**[MỚI — 1★]**"
            elif item["status"] == "star_up":
                st_txt = f"**[TĂNG SAO -> {'★' * item['stars_after']}]**"
            else:
                st_txt = f"*[Trùng 5★ -> +{item['essence_gained']} Tinh Hoa]*"
            prefix = f"`{idx:02d}.` " if count > 1 else "- "
            lines.append(f"{prefix}{item['tier_tag']} **{item['name']}** — {st_txt}")

        best_tier_key = next((k for k, v in PET_TIER_META.items() if v["order"] == best_order), "common")
        color = PET_TIER_META[best_tier_key]["color"]

        unl = res.get("unlocked_story")
        story_banner = (
            f"\n\n**[KÊNH TINH LƯU]** Khai sinh Câu Chuyện: **{unl['grade_tag']} {unl['story_name']} — {unl['grade_title']}**\n"
            f"*{unl['lore_quote']}*"
            if unl
            else ""
        )

        embed = make_embed(
            title=f" Triệu Hồi Khế Ước Linh Thú (x{count})".strip(),
            description=(
                f"Chi phí: **`-{fmt_coins(res['cost'])}`** • Ví còn lại: **{fmt_coins(res['balance_after'])}**\n"
                f"Tinh Hoa hiện có: **`{res['essence_after']:,}`** "
                + (f"*(+{res['essence_gained']:,} từ trùng 5★)*" if res["essence_gained"] > 0 else "")
                + "\n\n"
                + "\n".join(lines)
                + story_banner
            ),
            color=color,
            author=inter.author,
            footer=(
                f"Bảo hiểm Tím: {res['pity_epic']}/{cap_e} • "
                f"Cam (1%): {res['pity_legendary']}/{cap_l} • "
                f"Đỏ (0.1%): {res['pity_mythic']}/{cap_m} • "
                f"Bộ sưu tập: {res['species_owned']}/{len(PET_DEFS)}"
            ),
            requester=inter.author,
        )
        view = PetRollAgainView(self, inter.author.id)
        if edit_existing:
            await inter.response.edit_message(embed=embed, view=view)
        else:
            await inter.response.send_message(embed=embed, view=view)

    @commands.slash_command(name="pet", description="Hệ thống Linh Thú Đồng Hành — Triệu hồi Khế Ước, tăng sao và nâng cấp")
    async def pet_group(self, inter: disnake.ApplicationCommandInteraction):
        pass

    @pet_group.sub_command(name="roll", description="Mở 1 hoặc 10 Khế Ước Linh Thú (x10 giảm 10% phí & cam kết tối thiểu bậc Hiếm+)")
    async def pet_roll(
        self,
        inter: disnake.ApplicationCommandInteraction,
        count: int = commands.Param(
            default=1,
            choices={"Quay 1 Khế Ước": 1, "Quay 10 Khế Ước (Giảm 10%)": 10},
            description="Số lượng Khế Ước muốn mở",
        ),
    ):
        await self._execute_roll(inter, int(count), edit_existing=False)

    @pet_group.sub_command(name="bag", description="Xem túi Linh Thú, cấp độ, số sao, Tinh Hoa và tiến độ bảo hiểm Gacha")
    async def pet_bag(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member = commands.Param(default=None, description="Thành viên muốn xem (bỏ trống = chính bạn)"),
    ):
        if not await self._ensure_enabled(inter):
            return
        target = member or inter.author
        if target.bot:
            await send_error(inter, "Bot không nuôi Linh Thú.")
            return

        bag = await asyncio.to_thread(self.db.get_pet_bag, inter.guild.id, target.id)
        pet_cfg = config.get_setting("PET_CONFIG", {}) or {}
        cap_e = int(pet_cfg.get("pity_epic", 15))
        cap_l = int(pet_cfg.get("pity_legendary", 80))
        cap_m = int(pet_cfg.get("pity_mythic", 400))
        story_note = f" *(Câu Chuyện Muôn Thú Hiệu Triệu: `+{bag['story_boost_pct']}%` chỉ số)*" if bag["story_boost_pct"] > 0 else ""

        embed = make_embed(
            title=f"Khế Ước Linh Thú — {target.display_name}",
            description=(
                f"Bộ sưu tập: **`{bag['owned_count']}/{bag['total_species']}`** loài • "
                f"Tổng lượt triệu hồi: **`{bag['total_rolls']:,}`**\n"
                f"Tinh Hoa Linh Thú: **`{bag['essence']:,}`**{story_note}\n"
                f"Bảo hiểm: Tím **`{bag['pity_epic']}/{cap_e}`** • "
                f"Cam **`{bag['pity_legendary']}/{cap_l}`** • "
                f"Đỏ **`{bag['pity_mythic']}/{cap_m}`**"
            ),
            color=Theme.PRIMARY,
            author=target,
            thumbnail=target.display_avatar.url,
            requester=inter.author,
        )

        eq_id = bag["equipped_pet_id"]
        eq_item = next((x for x in bag["pets"] if x["pet_id"] == eq_id), None)
        if eq_item is not None:
            exp_txt = (
                f"`{eq_item['exp']}/{eq_item['next_exp']} EXP`"
                if eq_item["level"] < 10
                else "`MAX Lv.10`"
            )
            embed.add_field(
                name="Linh Thú Đang Đồng Hành",
                value=(
                    f"{eq_item['tier_tag']} **{eq_item['name']}** — **Lv.{eq_item['level']}** ({exp_txt}) • **{'★' * eq_item['stars']}**\n"
                    f"- **Hệ:** {PET_ARCHETYPE_LABELS[eq_item['archetype']]}\n"
                    f"- **Hiệu lực hiện tại (`x{eq_item['multiplier']:.2f}`):** {format_pet_effect_line(eq_item['archetype'], eq_item['effects'])}\n"
                    f"*{eq_item['lore']}*"
                ),
                inline=False,
            )
        else:
            embed.add_field(
                name="Linh Thú Đang Đồng Hành",
                value="*(Chưa chọn — dùng `/pet roll` hoặc `/pet equip`)*",
                inline=False,
            )

        if bag["pets"]:
            list_lines: list[str] = []
            for p in bag["pets"][:15]:
                mark = " `[Đang dùng]`" if p["equipped"] else ""
                list_lines.append(
                    f"- {p['tier_tag']} **{p['name']}** (`Lv.{p['level']}` • `{'★' * p['stars']}`){mark} — "
                    f"{format_pet_effect_line(p['archetype'], p['effects'])}"
                )
            if len(bag["pets"]) > 15:
                list_lines.append(f"*... và {len(bag['pets']) - 15} loài khác.*")
            embed.add_field(name="Danh Sách Linh Thú Đang Sở Hữu", value="\n".join(list_lines), inline=False)
        else:
            embed.add_field(
                name="Danh Sách Linh Thú",
                value="*Túi trống — dùng `/pet roll` để triệu hồi Linh Thú đầu tiên!*",
                inline=False,
            )
        await inter.response.send_message(embed=embed)

    @pet_group.sub_command(name="equip", description="Chọn 1 Linh Thú đi theo đồng hành (nhận EXP tự động khi /work, /daily, /boss)")
    async def pet_equip(
        self,
        inter: disnake.ApplicationCommandInteraction,
        pet_id: str = commands.Param(
            autocomplete=_autocomplete_owned_pets,
            description="Chọn Linh Thú muốn đồng hành (hoặc 'clear' để cho nghỉ)",
        ),
    ):
        if not await self._ensure_enabled(inter):
            return
        try:
            bag = await asyncio.to_thread(self.db.equip_pet, inter.guild.id, inter.author.id, pet_id)
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return

        eq_id = bag["equipped_pet_id"]
        if not eq_id:
            await inter.response.send_message(
                embed=info_embed("Đã Cho Linh Thú Nghỉ Ngơi", "Hiện không có Linh Thú nào đi theo bạn.", requester=inter.author)
            )
            return

        p = next(x for x in bag["pets"] if x["pet_id"] == eq_id)
        embed = success_embed(
            "Đã Triệu Hồi Linh Thú Đồng Hành",
            (
                f"{p['tier_tag']} **{p['name']}** (**Lv.{p['level']}** • **{'★' * p['stars']}**) đã bắt đầu đi theo bạn!\n\n"
                f"- **Hiệu lực:** {format_pet_effect_line(p['archetype'], p['effects'])}\n"
                "- Linh Thú sẽ tự động tăng EXP lên cấp khi bạn dùng `/work`, `/daily` và `/boss`."
            ),
            requester=inter.author,
        )
        await inter.response.send_message(embed=embed)

    @pet_group.sub_command(name="upgrade", description="Dùng Tinh Hoa Linh Thú và Coin để nâng cấp nhanh cho Linh Thú (tối đa Lv.10)")
    async def pet_upgrade(
        self,
        inter: disnake.ApplicationCommandInteraction,
        pet_id: str = commands.Param(
            autocomplete=_autocomplete_upgradable_pets,
            description="Chọn Linh Thú muốn nâng cấp",
        ),
    ):
        if not await self._ensure_enabled(inter):
            return
        try:
            res = await asyncio.to_thread(self.db.upgrade_pet_with_essence, inter.guild.id, inter.author.id, pet_id)
        except InsufficientFundsError as exc:
            await send_error(inter, str(exc))
            return
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return

        p = res["pet"]
        embed = success_embed(
            "Nâng Cấp Linh Thú Thành Công",
            (
                f"{p['tier_tag']} **{p['name']}** đã đột phá từ **Lv.{res['old_level']} -> Lv.{res['new_level']}** (**{'★' * p['stars']}**)!\n\n"
                f"- **Tiêu hao:** `-{res['essence_spent']:,}` Tinh Hoa & `-{fmt_coins(res['coin_spent'])}`\n"
                f"- **Còn lại:** `{res['essence_after']:,}` Tinh Hoa • Ví: **{fmt_coins(res['balance_after'])}**\n"
                f"- **Hiệu lực mới (`x{p['multiplier']:.2f}`):** {format_pet_effect_line(p['archetype'], p['effects'])}"
            ),
            requester=inter.author,
        )
        await inter.response.send_message(embed=embed)

    @pet_group.sub_command(name="codex", description="Xem sổ tay 20 loài Linh Thú và bảng tỉ lệ triệu hồi")
    async def pet_codex(
        self,
        inter: disnake.ApplicationCommandInteraction,
        tier: str = commands.Param(
            default="all",
            choices={
                "Tất cả 5 bậc (20 loài)": "all",
                "[Phổ Thông] (58.9%)": "common",
                "[Hiếm] (30.0%)": "rare",
                "[Sử Thi - Tím] (10.0%)": "epic",
                "[Huyền Thoại - Cam] (1.0%)": "legendary",
                "[Thần Thoại - Đỏ] (0.1%)": "mythic",
            },
            description="Lọc theo bậc hiếm",
        ),
    ):
        if not await self._ensure_enabled(inter):
            return
        pet_cfg = config.get_setting("PET_CONFIG", {}) or {}
        rates = {
            "common": float(pet_cfg.get("rate_common", 58.9)),
            "rare": float(pet_cfg.get("rate_rare", 30.0)),
            "epic": float(pet_cfg.get("rate_epic", 10.0)),
            "legendary": float(pet_cfg.get("rate_legendary", 1.0)),
            "mythic": float(pet_cfg.get("rate_mythic", 0.1)),
        }
        c1 = int(pet_cfg.get("roll_1_cost", 1500))
        c10 = int(pet_cfg.get("roll_10_cost", 13500))

        embed = make_embed(
            title="Sổ Tay Linh Thú Đồng Hành (20 Loài)",
            description=(
                f"Phí triệu hồi: **`{fmt_coins(c1)}`** / x1 • **`{fmt_coins(c10)}`** / x10 *(giảm 10% & tối thiểu Hiếm+)*\n"
                "Trùng loài tự động tăng sao (**1★ -> 5★**); ở **Lv.10 + 5★** Linh Thú đạt đúng **`x2.00`** chỉ số gốc!\n"
            ),
            color=PET_TIER_META[tier]["color"] if tier in PET_TIER_META else Theme.PRIMARY,
            requester=inter.author,
        )

        target_tiers = [tier] if tier in PET_TIER_META else list(PET_TIER_META.keys())
        for t_key in target_tiers:
            t_meta = PET_TIER_META[t_key]
            t_lines: list[str] = []
            for pid in PET_ORDER:
                pdef = PET_DEFS[pid]
                if pdef.tier != t_key:
                    continue
                fx_base = compute_pet_effects(pid, 1, 1)
                fx_max = compute_pet_effects(pid, 10, 5)
                t_lines.append(
                    f"- **{pdef.name}** (`{pid}`): {format_pet_effect_line(pdef.archetype, fx_base)} "
                    f"*(Max Lv.10 5★: {format_pet_effect_line(pdef.archetype, fx_max)})*"
                )
            embed.add_field(
                name=f"{t_meta['tag']} — Tỉ lệ: {rates[t_key]}% (Trùng 5★: +{t_meta['dupe_essence']} Tinh Hoa)",
                value="\n".join(t_lines),
                inline=False,
            )
        await inter.response.send_message(embed=embed)

    @pet_group.sub_command(
        name="config",
        description="Xem hoặc chỉnh cấu hình Hệ thống Linh Thú & tỉ lệ Gacha (Admin)",
    )
    @commands.has_permissions(manage_guild=True)
    async def pet_config(
        self,
        inter: disnake.ApplicationCommandInteraction,
        setting: str = commands.Param(
            default=None,
            choices=list(PET_CONFIG_KEYS.keys()),
            description="Thông số muốn thay đổi (bỏ trống để xem hiện tại)",
        ),
        value: str = commands.Param(default=None, description="Giá trị mới muốn đặt"),
    ):
        if inter.guild is None:
            await send_error(inter, "Lệnh này chỉ sử dụng trong server.")
            return
        if setting is None or value is None:
            cfg = config.get_setting("PET_CONFIG", {}) or {}
            lines = [f"- `{k}`: **{cfg.get(k)}**" for k in PET_CONFIG_KEYS]
            await inter.response.send_message(
                embed=info_embed("Cấu hình Linh Thú (/pet)", "\n".join(lines), requester=inter.author),
                ephemeral=True,
            )
            return

        full_path = PET_CONFIG_KEYS[setting]
        try:
            await asyncio.to_thread(config.update_config_patch, {full_path: value.strip()})
        except (ValueError, TypeError) as exc:
            await send_error(inter, f"Giá trị không hợp lệ cho `{setting}`: {exc}")
            return

        await inter.response.send_message(
            embed=success_embed(
                "Đã cập nhật cấu hình Linh Thú",
                f"`{full_path}` = **{config.get_nested(full_path)}** *(đồng bộ ngay với Dashboard `/admin`)*.",
                requester=inter.author,
            ),
            ephemeral=True,
        )

    @pet_config.error
    async def pet_config_error(self, inter: disnake.ApplicationCommandInteraction, error):
        if isinstance(error, commands.MissingPermissions):
            await send_error(inter, "Bạn cần quyền `Manage Server` để dùng lệnh này.", title="Thiếu quyền hạn")
        else:
            await send_error(inter, f"Đã xảy ra lỗi: `{error}`")


def setup(bot: commands.Bot):
    bot.add_cog(PetCommands(bot))
