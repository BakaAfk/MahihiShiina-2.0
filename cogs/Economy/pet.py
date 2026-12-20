"""Companion Pet Gacha & Progression slash commands (/pet roll|bag|equip|upgrade|codex|config)."""

from __future__ import annotations

import asyncio
import math
from typing import Any

import disnake
from disnake.ext import commands

import config
from utils.audit_logger import emit_log, emit_story_unlock_logs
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
    "exp_daily": "PET_CONFIG.exp_daily",
    "exp_work": "PET_CONFIG.exp_work",
    "effect_scale_pct": "PET_CONFIG.effect_scale_pct",
}

PET_CONFIG_EDIT_CHOICES: list[str] = [k for k in PET_CONFIG_KEYS if k != "rate_common"]


def _cfg_val(cfg: dict[str, Any] | None, key: str, default: Any) -> Any:
    if not cfg:
        return default
    raw = cfg.get(key)
    return default if raw is None else raw


def format_pet_effect_line(archetype: str, fx: dict[str, Any], *, compact: bool = False) -> str:
    if archetype == "work":
        if compact:
            return f"`+{fx['work_pct']}%` /work, `+{fx['daily_pct']}%` /daily"
        return f"`+{fx['work_pct']}%` thu nhập `/work` & `+{fx['daily_pct']}%` thưởng `/daily`"
    if archetype == "protector":
        keep_pct = int(round(float(fx["shield_keep_chance"]) * 100))
        if compact:
            return f"`{keep_pct}%` giữ Khiên, `+{fx['daily_pct']}%` /daily"
        return f"`{keep_pct}%` cơ hội giữ Khiên khi chặn & `+{fx['daily_pct']}%` thưởng `/daily`"
    if archetype == "guard":
        if compact:
            return f"`+{fx['bank_cap_pct']}%` Bank, `-{fx['rob_loss_reduce_pct']}%` mất /rob"
        return f"`+{fx['bank_cap_pct']}%` hạn mức Ngân hàng & giảm `{fx['rob_loss_reduce_pct']}%` coin bị `/rob`"
    if archetype == "mystic":
        dig_pct = int(round(float(fx["extra_digestion_chance"]) * 100))
        if compact:
            return f"`+{fx['exp_pct']}%` Tu Vi, `{dig_pct}%` +2% Tiêu Hóa"
        return f"`+{fx['exp_pct']}%` Tu Vi nhận được & `{dig_pct}%` cơ hội cộng thêm `+2%` Tiêu Hóa khi `/work`"
    return ""


def _format_unlocked_stories_banner(unlocked_stories: list[dict[str, Any]] | None) -> str:
    if not unlocked_stories:
        return ""
    blocks: list[str] = []
    for unl in unlocked_stories:
        if not unl:
            continue
        verb = "Thăng bậc" if unl.get("is_upgrade") else "Khai sinh"
        blocks.append(
            f"**[KÊNH TINH LƯU]** {verb} Câu Chuyện: **{unl['grade_tag']} {unl['story_name']} — {unl['grade_title']}**\n"
            f"*{unl['lore_quote']}*"
        )
    return ("\n\n" + "\n\n".join(blocks)) if blocks else ""


class PetRollAgainView(disnake.ui.View):
    """Quick replay buttons after opening 1 or 10 Pet Contracts (double-click protected + timeout cleanup)."""

    def __init__(self, cog: "PetCommands", user_id: int):
        super().__init__(timeout=60.0)
        self.cog = cog
        self.user_id = user_id
        self._busy = False
        self.message: disnake.Message | None = None
        pet_cfg = config.get_setting("PET_CONFIG", {}) or {}
        c1 = int(_cfg_val(pet_cfg, "roll_1_cost", 1500))
        c10 = int(_cfg_val(pet_cfg, "roll_10_cost", 13500))
        self.roll1_btn.label = f"Quay tiếp x1 ({fmt_coins(c1)})"
        self.roll10_btn.label = f"Quay tiếp x10 ({fmt_coins(c10)})"

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.user_id:
            await interaction.response.send_message("Hãy tự dùng `/pet roll` để mở Khế Ước của bạn.", ephemeral=True)
            return False
        return True

    async def _handle_roll(self, interaction: disnake.MessageInteraction, count: int) -> None:
        if self._busy:
            await interaction.response.send_message(
                "Đang xử lý lượt triệu hồi trước, vui lòng chờ hoàn tất.",
                ephemeral=True,
            )
            return
        self._busy = True
        try:
            await interaction.response.defer()
            await self.cog._execute_roll(interaction, count, edit_existing=True, deferred=True, parent_view=self)
        finally:
            self._busy = False

    @disnake.ui.button(label="Quay tiếp x1", style=disnake.ButtonStyle.primary)
    async def roll1_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        await self._handle_roll(interaction, 1)

    @disnake.ui.button(label="Quay tiếp x10", style=disnake.ButtonStyle.success)
    async def roll10_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        await self._handle_roll(interaction, 10)

    async def on_timeout(self) -> None:
        disable_all_buttons(self)
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except (disnake.Forbidden, disnake.HTTPException):
                pass


class PetCommands(commands.Cog):
    """Companion Pet Gacha, Star-Merge & Level-Up system (/pet)."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.db = get_economy_db()
        self._active_rolls: set[tuple[int, int]] = set()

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
        ess_base = max(1, int(_cfg_val(pet_cfg, "upgrade_essence_base", 10)))
        coin_base = max(0, int(_cfg_val(pet_cfg, "upgrade_coin_base", 800)))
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

    @staticmethod
    def _build_bag_embeds(target: disnake.abc.User, requester: disnake.abc.User, bag: dict[str, Any]) -> list[disnake.Embed]:
        pet_cfg = config.get_setting("PET_CONFIG", {}) or {}
        cap_e = int(_cfg_val(pet_cfg, "pity_epic", 15))
        cap_l = int(_cfg_val(pet_cfg, "pity_legendary", 80))
        cap_m = int(_cfg_val(pet_cfg, "pity_mythic", 400))
        story_note = f" *(Câu Chuyện Muôn Thú Hiệu Triệu: `+{bag['story_boost_pct']}%` chỉ số)*" if bag["story_boost_pct"] > 0 else ""

        eq_id = bag["equipped_pet_id"]
        eq_item = next((x for x in bag["pets"] if x["pet_id"] == eq_id), None)
        if eq_item is not None:
            exp_txt = (
                f"`{eq_item['exp']}/{eq_item['next_exp']} EXP`"
                if eq_item["level"] < 10
                else "`MAX Lv.10`"
            )
            eq_value = (
                f"{eq_item['tier_tag']} **{eq_item['name']}** — **Lv.{eq_item['level']}** ({exp_txt}) • **{'★' * eq_item['stars']}**\n"
                f"- **Hệ:** {PET_ARCHETYPE_LABELS[eq_item['archetype']]}\n"
                f"- **Hiệu lực (`x{eq_item['multiplier']:.2f}`):** {format_pet_effect_line(eq_item['archetype'], eq_item['effects'])}\n"
                f"*{eq_item['lore']}*"
            )
        else:
            eq_value = "*(Chưa chọn — dùng `/pet roll` hoặc `/pet equip`)*"

        pages = chunk_items(bag["pets"], 6) if bag["pets"] else [[]]
        embeds: list[disnake.Embed] = []
        total_pages = len(pages)
        for page_idx, chunk in enumerate(pages, start=1):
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
                requester=requester,
                footer=f"Trang {page_idx}/{total_pages} • Sở hữu {bag['owned_count']}/{bag['total_species']} loài",
            )
            embed.add_field(name="Linh Thú Đang Đồng Hành", value=eq_value, inline=False)
            if chunk:
                list_lines = [
                    (
                        f"- {p['tier_tag']} **{p['name']}** (`Lv.{p['level']}` • `{'★' * p['stars']}`)"
                        f"{' `[Đang dùng]`' if p['equipped'] else ''} — "
                        f"{format_pet_effect_line(p['archetype'], p['effects'], compact=True)}"
                    )
                    for p in chunk
                ]
                embed.add_field(
                    name=f"Danh Sách Linh Thú ({(page_idx - 1) * 6 + 1}–{(page_idx - 1) * 6 + len(chunk)}/{bag['owned_count']})",
                    value="\n".join(list_lines),
                    inline=False,
                )
            else:
                embed.add_field(
                    name="Danh Sách Linh Thú",
                    value="*Túi trống — dùng `/pet roll` để triệu hồi Linh Thú đầu tiên!*",
                    inline=False,
                )
            embeds.append(embed)
        return embeds

    async def _send_roll_error(
        self,
        inter: disnake.ApplicationCommandInteraction | disnake.MessageInteraction,
        title: str,
        msg: str,
        *,
        edit_existing: bool,
        deferred: bool,
    ) -> None:
        if deferred:
            await inter.followup.send(embed=warning_embed(title, msg), ephemeral=True)
        elif edit_existing:
            await inter.response.send_message(embed=warning_embed(title, msg), ephemeral=True)
        else:
            await send_error(inter, msg, title=title)

    async def _execute_roll(
        self,
        inter: disnake.ApplicationCommandInteraction | disnake.MessageInteraction,
        count: int,
        *,
        edit_existing: bool = False,
        deferred: bool = False,
        parent_view: PetRollAgainView | None = None,
    ) -> None:
        if not await self._ensure_enabled(inter):
            if edit_existing:
                await self._send_roll_error(
                    inter,
                    "Không khả dụng",
                    "Tính năng Linh Thú hiện không khả dụng ở kênh này.",
                    edit_existing=edit_existing,
                    deferred=deferred,
                )
            return

        roll_key = (inter.guild.id, inter.author.id)
        if roll_key in self._active_rolls:
            await self._send_roll_error(
                inter,
                "Đang xử lý lượt triệu hồi",
                "Bạn đang có một lượt mở Khế Ước đang chạy. Vui lòng chờ hoàn tất.",
                edit_existing=edit_existing,
                deferred=deferred,
            )
            return

        self._active_rolls.add(roll_key)
        try:
            res = await asyncio.to_thread(self.db.roll_pets, inter.guild.id, inter.author.id, count)
        except InsufficientFundsError as exc:
            msg = f"Cần **{fmt_coins(exc.required)}** trong ví tiền mặt để mở Khế Ước (hiện có **{fmt_coins(exc.balance)}**)."
            await self._send_roll_error(inter, "Không đủ tiền mặt", msg, edit_existing=edit_existing, deferred=deferred)
            return
        except EconomyError as exc:
            await self._send_roll_error(inter, "Không thể mở Khế Ước", str(exc), edit_existing=edit_existing, deferred=deferred)
            return
        finally:
            self._active_rolls.discard(roll_key)

        pet_cfg = config.get_setting("PET_CONFIG", {}) or {}
        cap_e = int(_cfg_val(pet_cfg, "pity_epic", 15))
        cap_l = int(_cfg_val(pet_cfg, "pity_legendary", 80))
        cap_m = int(_cfg_val(pet_cfg, "pity_mythic", 400))
        rate_l = float(_cfg_val(pet_cfg, "rate_legendary", 1.0))
        rate_m = float(_cfg_val(pet_cfg, "rate_mythic", 0.1))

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

        unlocked_stories = res.get("unlocked_stories") or ([res["unlocked_story"]] if res.get("unlocked_story") else [])
        story_banner = _format_unlocked_stories_banner(unlocked_stories)

        embed = make_embed(
            title=f"Triệu Hồi Khế Ước Linh Thú (x{count})",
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
                f"Cam ({rate_l:g}%): {res['pity_legendary']}/{cap_l} • "
                f"Đỏ ({rate_m:g}%): {res['pity_mythic']}/{cap_m} • "
                f"Bộ sưu tập: {res['species_owned']}/{len(PET_DEFS)}"
            ),
            requester=inter.author,
        )
        view = PetRollAgainView(self, inter.author.id)
        if parent_view is not None:
            parent_view.stop()
        if deferred:
            await inter.edit_original_response(embed=embed, view=view)
            view.message = getattr(inter, "message", None)
        elif edit_existing:
            await inter.response.edit_message(embed=embed, view=view)
            view.message = getattr(inter, "message", None)
        else:
            await inter.response.send_message(embed=embed, view=view)
            try:
                view.message = await inter.original_message()
            except Exception:
                view.message = None

        if unlocked_stories:
            await emit_story_unlock_logs(
                self.bot,
                guild_id=inter.guild.id,
                actor=inter.author,
                channel=getattr(inter, "channel", None),
                unlocked_stories=unlocked_stories,
                trigger_source=f"pet_roll_{count}",
            )

    @commands.slash_command(name="pet", description="Hệ thống Linh Thú Đồng Hành — Triệu hồi Khế Ước, tăng sao và nâng cấp")
    async def pet_group(self, inter: disnake.ApplicationCommandInteraction):
        pass

    @pet_group.sub_command(name="roll", description="Mở 1 hoặc 10 Khế Ước Linh Thú (x10 cam kết tối thiểu bậc Hiếm+)")
    async def pet_roll(
        self,
        inter: disnake.ApplicationCommandInteraction,
        count: int = commands.Param(
            default=1,
            choices={"Quay 1 Khế Ước": 1, "Quay 10 Khế Ước (Cam kết Hiếm+)": 10},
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
        embeds = self._build_bag_embeds(target, inter.author, bag)
        if len(embeds) == 1:
            await inter.response.send_message(embed=embeds[0])
        else:
            await inter.response.send_message(embed=embeds[0], view=EmbedPaginatorView(embeds, author_id=inter.author.id))

    @pet_group.sub_command(name="equip", description="Chọn 1 Linh Thú đi theo đồng hành (nhận EXP tự động khi /work và /daily)")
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

        pet_cfg = config.get_setting("PET_CONFIG", {}) or {}
        exp_w = int(_cfg_val(pet_cfg, "exp_work", 8))
        exp_d = int(_cfg_val(pet_cfg, "exp_daily", 12))
        p = next(x for x in bag["pets"] if x["pet_id"] == eq_id)
        embed = success_embed(
            "Đã Triệu Hồi Linh Thú Đồng Hành",
            (
                f"{p['tier_tag']} **{p['name']}** (**Lv.{p['level']}** • **{'★' * p['stars']}**) đã bắt đầu đi theo bạn!\n\n"
                f"- **Hiệu lực:** {format_pet_effect_line(p['archetype'], p['effects'])}\n"
                f"- Linh Thú sẽ tự động nhận EXP khi bạn dùng `/work` (`+{exp_w}`) và `/daily` (`+{exp_d}`)."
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

    @pet_group.sub_command(name="codex", description="Xem sổ tay 20 loài Linh Thú và bảng tỉ lệ triệu hồi hiện hành")
    async def pet_codex(
        self,
        inter: disnake.ApplicationCommandInteraction,
        tier: str = commands.Param(
            default="all",
            choices={
                "Tất cả 5 bậc (20 loài)": "all",
                "[Phổ Thông]": "common",
                "[Hiếm]": "rare",
                "[Sử Thi - Tím]": "epic",
                "[Huyền Thoại - Cam]": "legendary",
                "[Thần Thoại - Đỏ]": "mythic",
            },
            description="Lọc theo bậc hiếm",
        ),
    ):
        if not await self._ensure_enabled(inter):
            return
        pet_cfg = config.get_setting("PET_CONFIG", {}) or {}
        rates = {
            "common": float(_cfg_val(pet_cfg, "rate_common", 58.9)),
            "rare": float(_cfg_val(pet_cfg, "rate_rare", 30.0)),
            "epic": float(_cfg_val(pet_cfg, "rate_epic", 10.0)),
            "legendary": float(_cfg_val(pet_cfg, "rate_legendary", 1.0)),
            "mythic": float(_cfg_val(pet_cfg, "rate_mythic", 0.1)),
        }
        p_scale = max(50, min(200, int(_cfg_val(pet_cfg, "effect_scale_pct", 100))))
        c1 = int(_cfg_val(pet_cfg, "roll_1_cost", 1500))
        c10 = int(_cfg_val(pet_cfg, "roll_10_cost", 13500))
        disc_txt = ""
        if c1 > 0 and c10 < c1 * 10:
            disc_pct = int(round((1.0 - c10 / (c1 * 10.0)) * 100))
            disc_txt = f"giảm {disc_pct}% & "

        embed = make_embed(
            title="Sổ Tay Linh Thú Đồng Hành (20 Loài)",
            description=(
                f"Phí triệu hồi: **`{fmt_coins(c1)}`** / x1 • **`{fmt_coins(c10)}`** / x10 *({disc_txt}tối thiểu Hiếm+)*\n"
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
                fx_base = compute_pet_effects(pid, 1, 1, effect_scale_pct=p_scale)
                fx_max = compute_pet_effects(pid, 10, 5, effect_scale_pct=p_scale)
                t_lines.append(
                    f"- **{pdef.name}** (`{pid}`): {format_pet_effect_line(pdef.archetype, fx_base, compact=True)} "
                    f"*(Max: {format_pet_effect_line(pdef.archetype, fx_max, compact=True)})*"
                )
            embed.add_field(
                name=f"{t_meta['tag']} — Tỉ lệ: {rates[t_key]:g}% (Trùng 5★: +{t_meta['dupe_essence']} Tinh Hoa)",
                value="\n".join(t_lines),
                inline=False,
            )
        await inter.response.send_message(embed=embed)

    @pet_group.sub_command(
        name="config",
        description="Xem hoặc chỉnh cấu hình Hệ thống Linh Thú & tỉ lệ Gacha (Admin)",
    )
    @commands.has_permissions(administrator=True)
    async def pet_config(
        self,
        inter: disnake.ApplicationCommandInteraction,
        setting: str = commands.Param(
            default=None,
            choices=PET_CONFIG_EDIT_CHOICES,
            description="Thông số muốn thay đổi (bỏ trống để xem; rate_common tự cân bằng)",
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

        if setting == "rate_common":
            await send_error(
                inter,
                "`rate_common` tự động cân bằng để tổng 5 bậc luôn đúng `100%`. "
                "Hãy chỉnh 1 trong 4 bậc (`rate_rare`, `rate_epic`, `rate_legendary`, `rate_mythic`) "
                "hoặc chỉnh đồng loạt trên Dashboard `/admin`.",
            )
            return

        full_path = PET_CONFIG_KEYS[setting]
        patch: dict[str, Any] = {full_path: value.strip()}
        rebalanced_common: float | None = None
        if setting in ("rate_rare", "rate_epic", "rate_legendary", "rate_mythic"):
            try:
                parsed_rate = float(value.strip())
            except ValueError:
                await send_error(inter, f"Giá trị tỉ lệ `{value}` không hợp lệ.")
                return
            if not math.isfinite(parsed_rate) or parsed_rate < 0.0 or parsed_rate > 100.0:
                await send_error(inter, f"Giá trị tỉ lệ `{value}` phải là số hữu hạn trong khoảng `0` đến `100`.")
                return
            cur_cfg = config.get_setting("PET_CONFIG", {}) or {}
            others = {
                "rate_rare": float(_cfg_val(cur_cfg, "rate_rare", 30.0)),
                "rate_epic": float(_cfg_val(cur_cfg, "rate_epic", 10.0)),
                "rate_legendary": float(_cfg_val(cur_cfg, "rate_legendary", 1.0)),
                "rate_mythic": float(_cfg_val(cur_cfg, "rate_mythic", 0.1)),
            }
            others[setting] = round(parsed_rate, 4)
            rem_common = round(100.0 - sum(others.values()), 4)
            if rem_common < 0.0:
                await send_error(
                    inter,
                    f"Tổng 4 bậc hiếm mới là `{sum(others.values()):.2f}%` vượt quá `100%`. Hãy giảm bậc khác trước.",
                )
                return
            patch["PET_CONFIG.rate_common"] = str(rem_common)
            rebalanced_common = rem_common

        try:
            changes = await asyncio.to_thread(config.update_config_patch, patch)
        except (ValueError, TypeError) as exc:
            await send_error(inter, f"Giá trị không hợp lệ cho `{setting}`: {exc}")
            return

        for ch in changes:
            await emit_log(
                self.bot,
                guild_id=inter.guild.id,
                category="config",
                action="config_update",
                level="info",
                source="discord",
                actor=inter.author,
                channel=inter.channel,
                title=f"Cập nhật cấu hình ({ch['key']})",
                summary=f"{inter.author.display_name} đổi `{ch['key']}` từ `{ch['old']}` -> `{ch['new']}` qua `/pet config`.",
                details={"key": ch["key"], "before": ch["old"], "after": ch["new"]},
                send_to_discord=False,
                respect_ignore_user=False,
            )

        extra = (
            f"\n*(Đã tự cân bằng `PET_CONFIG.rate_common` = **{rebalanced_common:g}%** để tổng 5 bậc đúng `100%`.)*"
            if rebalanced_common is not None
            else ""
        )
        await inter.response.send_message(
            embed=success_embed(
                "Đã cập nhật cấu hình Linh Thú",
                f"`{full_path}` = **{config.get_nested(full_path)}** *(đồng bộ ngay với Dashboard `/admin`)*{extra}",
                requester=inter.author,
            ),
            ephemeral=True,
        )

    @pet_config.error
    async def pet_config_error(self, inter: disnake.ApplicationCommandInteraction, error):
        if isinstance(error, commands.MissingPermissions):
            await send_error(inter, "Bạn cần quyền `Administrator` để dùng lệnh này.", title="Thiếu quyền hạn")
        else:
            await send_error(inter, f"Đã xảy ra lỗi: `{error}`")


def setup(bot: commands.Bot):
    bot.add_cog(PetCommands(bot))
