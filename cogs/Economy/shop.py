"""Server Shop, Inventory & Power-Up /use Engine (Custom Role, Dashboard Badge, Mute Special, Nick Prank, Boosters)."""

from __future__ import annotations

import asyncio
import random
import re
import time
from datetime import datetime

import disnake
from disnake.ext import commands, tasks

import config
from utils.audit_logger import emit_log
from utils.economy_db import (
    SPECIAL_MUTE_DURATION_SEC,
    SPECIAL_MUTE_TARGET_ID,
    VN_TZ,
    EconomyError,
    command_cooldown_seconds,
    fmt_coins,
    get_economy_db,
)
from utils.economy_mixins.common import BATTLE_BUFFS
from utils.ui import (
    EmbedPaginatorView,
    Theme,
    UserLike,
    chunk_items,
    info_embed,
    make_embed,
    send_error,
    success_embed,
    warning_embed,
)

HEX_COLOR_RE = re.compile(r"^#?([0-9a-fA-F]{6})$")

USABLE_ITEM_CHOICES = {
    **{f"Bùa PvE {label}": code for code, label in BATTLE_BUFFS.items()},
    "Role Màu Tùy Chỉnh": "custom_role",
    "Huy hiệu Web Dashboard": "dashboard_badge",
    "Bùa x2 Activity (2 giờ)": "activity_boost_2h",
    "Bùa x2 Activity (24 giờ)": "activity_boost_24h",
    "Bảo Hiểm Casino 24 giờ": "casino_insurance_24h",
    "Cà Phê Tăng Ca (Reset /work)": "work_reset",
    "Vé Đổi Biệt Danh (12 giờ)": "nick_prank",
    "Hộp Quà Bí Ẩn (Gacha)": "mystery_box",
    "Gô bồ ban (Mute 30 phút)": "mute_special_30m",
    "Tẩy Tủy Đan (Roll lại Tiên Thiên)": "tay_tuy_dan",
    "Định Mệnh Thạch (Khóa Slot Roll)": "dinh_menh_thach",
    "Cải Mệnh Phù (Đổi Nghịch Thiên)": "cai_menh_phu",
    "Tịnh Tâm Đan (Giải Khí Vận Xám)": "tinh_tam_dan",
    "Hồi Linh Đan (Hồi Linh Lực PvE)": "pve_hoi_linh_dan",
    "Chuyển Tu Đan (Đổi Lưu Phái PvE)": "pve_chuyen_tu_dan",
}


def _parse_hex_color(raw: str, default_hex: str = "#7AA7CE") -> tuple[int, str]:
    text = (raw or "").strip()
    if not text:
        text = default_hex
    m = HEX_COLOR_RE.match(text)
    if not m:
        raise ValueError(
            "Mã màu Hex phải có dạng `#RRGGBB` (ví dụ `#7AA7CE` hoặc `#E06C75`)."
        )
    hex_str = f"#{m.group(1).upper()}"
    return int(m.group(1), 16), hex_str


class CustomRoleModal(disnake.ui.Modal):
    def __init__(self, cog: ShopCommands, guild_id: int, existing_meta: dict | None):
        self.cog = cog
        self.guild_id = guild_id
        self.existing_meta = existing_meta or {}
        components = [
            disnake.ui.Label(
                "Tên Role tùy chỉnh",
                disnake.ui.TextInput(
                    custom_id="role_name",
                    style=disnake.TextInputStyle.short,
                    placeholder="Ví dụ: Thần Bài Server",
                    value=str(self.existing_meta.get("name") or "")[:32] or None,
                    min_length=2,
                    max_length=32,
                    required=True,
                ),
            ),
            disnake.ui.Label(
                "Mã màu Hex (#RRGGBB)",
                disnake.ui.TextInput(
                    custom_id="role_color",
                    style=disnake.TextInputStyle.short,
                    placeholder="#7AA7CE",
                    value=str(self.existing_meta.get("color") or "#7AA7CE"),
                    min_length=6,
                    max_length=7,
                    required=True,
                ),
            ),
        ]
        super().__init__(title="Tùy chỉnh Role Màu Riêng", components=components)

    async def callback(self, interaction: disnake.ModalInteraction):
        guild = interaction.guild
        if guild is None or not isinstance(interaction.author, disnake.Member):
            await interaction.response.send_message(
                "Lệnh chỉ hoạt động trong server.", ephemeral=True
            )
            return

        role_name = (interaction.text_values.get("role_name") or "").strip()
        raw_color = (interaction.text_values.get("role_color") or "").strip()
        try:
            color_int, hex_str = _parse_hex_color(raw_color)
        except ValueError as exc:
            await interaction.response.send_message(
                embed=warning_embed("Mã màu không hợp lệ", str(exc), use_now=False),
                ephemeral=True,
            )
            return

        if len(role_name) < 2 or "@" in role_name:
            await interaction.response.send_message(
                embed=warning_embed(
                    "Tên Role không hợp lệ",
                    "Tên Role phải dài từ 2–32 ký tự và không chứa `@`.",
                    use_now=False,
                ),
                ephemeral=True,
            )
            return

        # Verify ownership (either existing custom_role buff OR unused custom_role in inventory)
        existing_buff = await asyncio.to_thread(
            self.cog.db.get_active_buff, guild.id, interaction.author.id, "custom_role"
        )
        has_inv = (
            await asyncio.to_thread(
                self.cog.db.count_inventory_by_effect,
                guild.id,
                interaction.author.id,
                "custom_role",
            )
        ) > 0
        if existing_buff is None and not has_inv:
            await interaction.response.send_message(
                embed=warning_embed(
                    "Chưa sở hữu",
                    "Bạn cần mua **Role Màu Tùy Chỉnh** trong `/shop view` trước.",
                    use_now=False,
                ),
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        role_id = (existing_buff or {}).get("meta", {}).get("role_id")
        role_obj = guild.get_role(int(role_id)) if role_id else None

        try:
            if role_obj is not None:
                await role_obj.edit(
                    name=role_name,
                    colour=disnake.Colour(color_int),
                    reason=f"Custom role edit by {interaction.author}",
                )
            else:
                role_obj = await guild.create_role(
                    name=role_name,
                    colour=disnake.Colour(color_int),
                    reason=f"Custom role created by {interaction.author}",
                )
                # Position just below bot's highest role for visibility if permitted
                me = guild.me
                if me and me.top_role and me.top_role.position > 1:
                    try:
                        await role_obj.edit(position=max(1, me.top_role.position - 1))
                    except (disnake.Forbidden, disnake.HTTPException):
                        pass

            if role_obj not in interaction.author.roles:
                await interaction.author.add_roles(
                    role_obj, reason="Equip custom shop role"
                )
        except (disnake.Forbidden, disnake.HTTPException) as exc:
            await interaction.edit_original_message(
                embed=warning_embed(
                    "Không đủ quyền Discord",
                    f"Bot không thể tạo/chỉnh Role: `{exc}`",
                    use_now=False,
                )
            )
            return

        if existing_buff is None and has_inv:
            await asyncio.to_thread(
                self.cog.db.consume_inventory_by_effect,
                guild.id,
                interaction.author.id,
                "custom_role",
            )
        await asyncio.to_thread(
            self.cog.db.set_persistent_buff,
            guild.id,
            interaction.author.id,
            "custom_role",
            {"role_id": str(role_obj.id), "name": role_name, "color": hex_str},
        )

        embed = success_embed(
            "Đã cập nhật Role Màu Tùy Chỉnh",
            f"Role riêng của bạn: {role_obj.mention} (`{hex_str}`)\n*Bạn có thể dùng lại `/use custom_role` bất cứ lúc nào để đổi tên hoặc màu!*",
            requester=interaction.author,
        )
        await interaction.edit_original_message(embed=embed)


class DashboardBadgeModal(disnake.ui.Modal):
    def __init__(self, cog: ShopCommands, guild_id: int, existing_meta: dict | None):
        self.cog = cog
        self.guild_id = guild_id
        self.existing_meta = existing_meta or {}
        components = [
            disnake.ui.Label(
                "Nội dung Huy hiệu Web (tối đa 20 ký tự)",
                disnake.ui.TextInput(
                    custom_id="badge_label",
                    style=disnake.TextInputStyle.short,
                    placeholder="Ví dụ: Thần Tài • VIP",
                    value=str(self.existing_meta.get("label") or "")[:20] or None,
                    min_length=2,
                    max_length=20,
                    required=True,
                ),
            ),
            disnake.ui.Label(
                "Mã màu nền Hex (#RRGGBB)",
                disnake.ui.TextInput(
                    custom_id="badge_color",
                    style=disnake.TextInputStyle.short,
                    placeholder="#7AA7CE",
                    value=str(self.existing_meta.get("color") or "#7AA7CE"),
                    min_length=6,
                    max_length=7,
                    required=True,
                ),
            ),
        ]
        super().__init__(
            title="Tùy chỉnh Huy hiệu Web Dashboard", components=components
        )

    async def callback(self, interaction: disnake.ModalInteraction):
        if interaction.guild is None:
            return
        label = (interaction.text_values.get("badge_label") or "").strip()
        raw_color = (interaction.text_values.get("badge_color") or "").strip()
        try:
            _, hex_str = _parse_hex_color(raw_color)
        except ValueError as exc:
            await interaction.response.send_message(
                embed=warning_embed("Mã màu không hợp lệ", str(exc), use_now=False),
                ephemeral=True,
            )
            return

        if len(label) < 2 or len(label) > 20:
            await interaction.response.send_message(
                embed=warning_embed(
                    "Nội dung không hợp lệ",
                    "Huy hiệu phải dài 2–20 ký tự.",
                    use_now=False,
                ),
                ephemeral=True,
            )
            return

        existing_buff = await asyncio.to_thread(
            self.cog.db.get_active_buff,
            interaction.guild.id,
            interaction.author.id,
            "dashboard_badge",
        )
        has_inv = (
            await asyncio.to_thread(
                self.cog.db.count_inventory_by_effect,
                interaction.guild.id,
                interaction.author.id,
                "dashboard_badge",
            )
        ) > 0
        if existing_buff is None and not has_inv:
            await interaction.response.send_message(
                embed=warning_embed(
                    "Chưa sở hữu",
                    "Bạn cần mua **Huy hiệu Web Dashboard** trong `/shop view` trước.",
                    use_now=False,
                ),
                ephemeral=True,
            )
            return

        if existing_buff is None and has_inv:
            await asyncio.to_thread(
                self.cog.db.consume_inventory_by_effect,
                interaction.guild.id,
                interaction.author.id,
                "dashboard_badge",
            )

        await asyncio.to_thread(
            self.cog.db.set_persistent_buff,
            interaction.guild.id,
            interaction.author.id,
            "dashboard_badge",
            {"label": label, "color": hex_str},
        )
        embed = success_embed(
            "Đã cập nhật Huy hiệu Web Dashboard",
            f"Huy hiệu **`{label}`** (`{hex_str}`) sẽ hiển thị cạnh tên bạn trên trang `/` (cập nhật sau tối đa 5 giây).\n*Bạn có thể dùng lại `/use dashboard_badge` bất cứ lúc nào để chỉnh sửa!*",
            requester=interaction.author,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)


class ShopCommands(commands.Cog):
    """Shop, Inventory, and Power-Up /use commands."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.db = get_economy_db()
        self._seeded_guilds: set[int] = set()
        self.restore_expired_nicks.start()

    def cog_unload(self):
        self.restore_expired_nicks.cancel()

    @commands.Cog.listener()
    async def on_ready(self):
        for guild in self.bot.guilds:
            if guild.id in self._seeded_guilds:
                continue
            self._seeded_guilds.add(guild.id)
            try:
                added = await asyncio.to_thread(
                    self.db.seed_default_shop_items, guild.id
                )
                if added > 0:
                    print(
                        f"[Shop] Đã khởi tạo {added} vật phẩm mặc định cho server {guild.name}."
                    )
            except Exception as exc:
                print(f"[Shop] Lỗi auto-seed cho {guild.id}: {exc}")

    @tasks.loop(minutes=1)
    async def restore_expired_nicks(self):
        try:
            expired = await asyncio.to_thread(self.db.get_expired_nick_pranks)
        except Exception:
            return
        for rec in expired:
            gid = int(rec["guild_id"])
            uid = int(rec["target_user_id"])
            orig = rec.get("original_nick")
            guild = self.bot.get_guild(gid)
            if guild:
                member = guild.get_member(uid)
                if member:
                    try:
                        await member.edit(
                            nick=orig, reason="Hết hạn Vé Đổi Biệt Danh (12h)"
                        )
                    except (disnake.Forbidden, disnake.HTTPException):
                        pass
            await asyncio.to_thread(self.db.delete_nick_prank, gid, uid)

    @restore_expired_nicks.before_loop
    async def before_restore_expired_nicks(self):
        await self.bot.wait_until_ready()

    async def _ensure_enabled(
        self,
        inter: disnake.ApplicationCommandInteraction,
        *,
        check_channel: bool = True,
    ) -> bool:
        if inter.guild is None:
            await send_error(inter, "Lệnh Shop chỉ hoạt động trong server.")
            return False
        if not config.is_feature_enabled("economy", True):
            await send_error(
                inter, "Hệ thống Economy hiện đang tạm tắt.", title="Tính năng đang tắt"
            )
            return False
        if check_channel:
            ch_err = config.check_economy_channel_access(
                getattr(inter, "channel", None)
            )
            if ch_err:
                await send_error(inter, ch_err, title="Kênh bị giới hạn lệnh Economy")
                return False
        return True

    @commands.slash_command(
        name="shop", description="Cửa hàng vật phẩm, Power-up & Role thưởng của server"
    )
    async def shop_group(self, inter: disnake.ApplicationCommandInteraction):
        pass

    async def _run_shop_view(
        self, inter: disnake.ApplicationCommandInteraction
    ) -> None:
        if not await self._ensure_enabled(inter) or inter.guild is None:
            return
        items = await asyncio.to_thread(self.db.list_shop_items, inter.guild.id)
        if not items:
            await asyncio.to_thread(self.db.seed_default_shop_items, inter.guild.id)
            items = await asyncio.to_thread(self.db.list_shop_items, inter.guild.id)

        if not items:
            await inter.response.send_message(
                embed=info_embed(
                    "Cửa hàng đang trống", "Chưa có vật phẩm nào được mở bán."
                )
            )
            return

        pages = chunk_items(items, 7)
        embeds: list[disnake.Embed] = []
        passive_codes = {
            "rob_shield",
            "cccd_shield",
            "streak_freeze",
            "casino_insurance",
            "rob_charm",
        }
        for idx, chunk in enumerate(pages, start=1):
            embed = make_embed(
                title=f"Cửa hàng Server — {inter.guild.name}",
                description="Mua bằng `/shop buy <id> [quantity]` • Kích hoạt Power-up bằng `/use` • Xem hiệu ứng tại `/cooldowns`.",
                color=Theme.GOLD,
                requester=inter.author,
                footer=f"Trang {idx}/{len(pages)} • {len(items)} vật phẩm",
            )
            for item in chunk:
                if item["item_type"] == "role" and item["role_id"]:
                    tag = f"Role <@&{item['role_id']}>"
                elif item["item_type"] == "powerup":
                    ecode = item.get("effect_code") or ""
                    if ecode in passive_codes:
                        tag = "Tự động kích hoạt"
                    elif ecode in ("pet_food_small", "pet_food_large"):
                        tag = "Dùng bằng /pet manage"
                    elif ecode == "pathway_switch":
                        tag = "Dùng bằng /pathway switch"
                    else:
                        tag = "Dùng bằng /use"
                else:
                    tag = "Vật phẩm"
                stock_txt = "Vô hạn" if item["stock"] < 0 else f"Còn {item['stock']}"
                desc = item["description"] or "Không có mô tả."
                embed.add_field(
                    name=f"[ID #{item['id']}] {item['name']} — {fmt_coins(item['price'])}",
                    value=f"{desc}\n`{tag}` • `Kho: {stock_txt}` • `Tối đa/người: {item['max_per_user']}`",
                    inline=False,
                )
            embeds.append(embed)

        if len(embeds) == 1:
            await inter.response.send_message(embed=embeds[0])
        else:
            await inter.response.send_message(
                embed=embeds[0],
                view=EmbedPaginatorView(embeds, author_id=inter.author.id),
            )

    @shop_group.sub_command(
        name="view", description="Xem danh sách vật phẩm & Role đang mở bán"
    )
    async def shop_view(self, inter: disnake.ApplicationCommandInteraction):
        await self._run_shop_view(inter)

    @shop_group.sub_command(
        name="buy",
        description="Mua vật phẩm, Power-up hoặc Role từ cửa hàng (hỗ trợ mua số lượng lớn)",
    )
    async def shop_buy(
        self,
        inter: disnake.ApplicationCommandInteraction,
        item_id: int = commands.Param(
            ge=1, description="ID vật phẩm (xem trong /shop view)"
        ),
        quantity: int = commands.Param(
            default=1, ge=1, le=99, description="Số lượng muốn mua (mặc định: 1)"
        ),
    ):
        if not await self._ensure_enabled(inter) or inter.guild is None:
            return

        discount_pct = 0
        if config.is_feature_enabled("cultivation", True):
            mods = await asyncio.to_thread(
                self.db.get_destiny_modifiers, inter.guild.id, inter.author.id
            )
            discount_pct = int(mods.get("shop_discount_pct", 0))

        try:
            purchase = await asyncio.to_thread(
                self.db.buy_shop_item,
                inter.guild.id,
                inter.author.id,
                item_id,
                quantity=quantity,
                discount_pct=discount_pct,
            )
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return

        item = purchase["item"]
        qty = int(purchase.get("quantity", 1))
        unit_price = int(purchase.get("unit_price", item["price"]))
        total_price = int(purchase.get("total_price", unit_price * qty))
        orig_total = int(
            purchase.get(
                "original_total_price", item.get("original_price", unit_price) * qty
            )
        )

        extra_note = ""
        if purchase.get("merchant_expiry"):
            extra_note = f"\nThương nhân lang thang giảm giá món đầu tiên còn **{fmt_coins(purchase['first_price'])}**."
        if purchase.get("discount_applied", 0) > 0:
            extra_note += f"\n*(Khí Vận giảm **{purchase['discount_applied']}%** — giá gốc {fmt_coins(orig_total)})*"
        if item["item_type"] == "role" and item["role_id"]:
            role = inter.guild.get_role(int(item["role_id"]))
            if role is None:
                await asyncio.to_thread(
                    self.db.refund_shop_purchase,
                    inter.guild.id,
                    inter.author.id,
                    item_id,
                    total_price,
                    qty,
                    merchant_expiry=purchase.get("merchant_expiry", 0),
                )
                await send_error(
                    inter,
                    "Role gắn với vật phẩm không còn tồn tại trong server. Đã hoàn tiền 100%.",
                )
                return
            if not isinstance(inter.author, disnake.Member):
                await asyncio.to_thread(
                    self.db.refund_shop_purchase,
                    inter.guild.id,
                    inter.author.id,
                    item_id,
                    total_price,
                    qty,
                    merchant_expiry=purchase.get("merchant_expiry", 0),
                )
                await send_error(
                    inter,
                    "Không xác định được thành viên server để trao Role. Đã hoàn tiền 100%.",
                )
                return
            try:
                await inter.author.add_roles(
                    role, reason=f"Mua từ Server Shop (#{item_id})"
                )
                extra_note += f"\nĐã tự động trao vai trò {role.mention} cho bạn!"
            except (disnake.Forbidden, disnake.HTTPException):
                await asyncio.to_thread(
                    self.db.refund_shop_purchase,
                    inter.guild.id,
                    inter.author.id,
                    item_id,
                    total_price,
                    qty,
                    merchant_expiry=purchase.get("merchant_expiry", 0),
                )
                await send_error(
                    inter,
                    f"Bot không đủ quyền để trao vai trò {role.mention} (hãy đặt Role của bot cao hơn). Đã hoàn tiền 100%.",
                    title="Lỗi cấp Role",
                )
                return
        elif item["item_type"] == "powerup":
            ecode = item.get("effect_code") or ""
            if ecode in (
                "rob_shield",
                "cccd_shield",
                "streak_freeze",
                "casino_insurance",
                "rob_charm",
            ):
                extra_note += "\n*Vật phẩm này sẽ **tự động kích hoạt** khi đủ điều kiện (xem số lượng tại `/inv`).*"
            elif ecode in ("pet_food_small", "pet_food_large"):
                extra_note += "\nDùng /pet manage để cho bạn đồng hành ăn."
            elif ecode == "pathway_switch":
                extra_note += "\n*Dùng lệnh `/pathway switch` để chuyển sang Con Đường mới ở DS9 hoặc khôi phục tiến độ đường đã mở.*"
            elif ecode == "pve_dai_hoan_dan":
                extra_note += "\n*Dùng trực tiếp trong trận `/pve khieuchien` (xem tại `/pve tui`).*"
            elif ecode == "pve_thien_cong_phu":
                extra_note += (
                    "\n*Dùng khi cường hóa tại `/phapbao kho` (xem tại `/pve tui`).*"
                )
            elif ecode in ("pve_hoi_linh_dan", "pve_chuyen_tu_dan"):
                extra_note += f"\n*Dùng lệnh `/use` để kích hoạt **{item['name']}** (xem tại `/pve tui`).*"
            else:
                extra_note += f"\n*Dùng lệnh `/use` để kích hoạt **{item['name']}** bất cứ lúc nào!*"

        if qty > 1:
            buy_desc = (
                f"Bạn đã mua **{qty}× {item['name']}** với tổng giá **{fmt_coins(total_price)}** "
                f"*(từ món thứ hai {fmt_coins(unit_price)}/cái)*.{extra_note}"
            )
            log_summary = (
                f"{inter.author.display_name} mua {qty}× '{item['name']}' "
                f"tổng giá {fmt_coins(total_price)} ({fmt_coins(unit_price)}/cái)."
            )
        else:
            buy_desc = f"Bạn đã mua **{item['name']}** với giá **{fmt_coins(total_price)}**.{extra_note}"
            log_summary = f"{inter.author.display_name} mua '{item['name']}' giá {fmt_coins(total_price)}."

        embed = success_embed(
            "Mua hàng thành công",
            buy_desc,
            requester=inter.author,
        )
        embed.add_field(name="Số lượng mua", value=f"**{qty}**", inline=True)
        embed.add_field(
            name="Ví còn lại",
            value=f"**{fmt_coins(purchase['balance_after'])}**",
            inline=True,
        )
        embed.add_field(
            name="Đang sở hữu", value=f"**{purchase['owned_after']}**", inline=True
        )
        await inter.response.send_message(embed=embed)

        await emit_log(
            self.bot,
            guild_id=inter.guild.id,
            category="economy",
            action="shop_buy",
            level="info",
            actor=inter.author,
            channel=inter.channel,
            title="Mua vật phẩm Shop",
            summary=log_summary,
            details=purchase,
            send_to_discord=False,
            respect_ignore_user=False,
        )

    @shop_group.sub_command(
        name="seed",
        description="Khởi tạo lại các vật phẩm Power-up mặc định còn thiếu vào Shop (Admin)",
    )
    @commands.has_permissions(administrator=True)
    async def shop_seed(self, inter: disnake.ApplicationCommandInteraction):
        if (
            not await self._ensure_enabled(inter, check_channel=False)
            or inter.guild is None
        ):
            return
        added = await asyncio.to_thread(self.db.seed_default_shop_items, inter.guild.id)
        await inter.response.send_message(
            embed=success_embed(
                "Đã đồng bộ Shop mặc định",
                f"Đã thêm **{added}** vật phẩm Power-up/Custom mặc định còn thiếu vào cửa hàng.",
                requester=inter.author,
            ),
            ephemeral=True,
        )

    @shop_group.sub_command(
        name="add_role", description="Thêm Role thưởng vào cửa hàng (Admin)"
    )
    @commands.has_permissions(administrator=True)
    async def shop_add_role(
        self,
        inter: disnake.ApplicationCommandInteraction,
        role: disnake.Role = commands.Param(description="Role sẽ trao khi mua"),
        price: int = commands.Param(ge=1, description="Giá bán (coin)"),
        name: str = commands.Param(
            default=None, description="Tên hiển thị (mặc định tên Role)"
        ),
        description: str = commands.Param(default="", description="Mô tả vật phẩm"),
        stock: int = commands.Param(
            default=-1, ge=-1, description="Số lượng kho (-1 = vô hạn)"
        ),
    ):
        if (
            not await self._ensure_enabled(inter, check_channel=False)
            or inter.guild is None
        ):
            return
        if role.is_default() or role.managed:
            await send_error(
                inter, "Không thể bán `@everyone` hoặc Role do tích hợp quản lý."
            )
            return
        item_name = name or f"Role {role.name}"
        try:
            created = await asyncio.to_thread(
                self.db.create_shop_item,
                inter.guild.id,
                name=item_name,
                price=price,
                description=description or f"Sở hữu vai trò @{role.name} trong server.",
                item_type="role",
                role_id=role.id,
                stock=stock,
                max_per_user=1,
            )
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return

        embed = success_embed(
            "Đã thêm Role vào Cửa hàng",
            f"**[ID #{created['id']}] {created['name']}** ({role.mention}) — Giá **{fmt_coins(created['price'])}**.",
            requester=inter.author,
        )
        await inter.response.send_message(embed=embed, ephemeral=True)

        await emit_log(
            self.bot,
            guild_id=inter.guild.id,
            category="economy",
            action="shop_item_create",
            level="info",
            actor=inter.author,
            title="Thêm Role vào Shop",
            summary=f"{inter.author.display_name} thêm Role '{created['name']}' giá {fmt_coins(created['price'])}.",
            details=created,
            send_to_discord=False,
            respect_ignore_user=False,
        )

    @shop_group.sub_command(
        name="add_item", description="Thêm vật phẩm tùy chỉnh vào cửa hàng (Admin)"
    )
    @commands.has_permissions(administrator=True)
    async def shop_add_item(
        self,
        inter: disnake.ApplicationCommandInteraction,
        name: str = commands.Param(description="Tên vật phẩm"),
        price: int = commands.Param(ge=1, description="Giá bán"),
        description: str = commands.Param(default="", description="Mô tả vật phẩm"),
        stock: int = commands.Param(
            default=-1, ge=-1, description="Số lượng kho (-1 = vô hạn)"
        ),
        max_per_user: int = commands.Param(
            default=1, ge=1, le=99, description="Tối đa mỗi người sở hữu"
        ),
    ):
        if (
            not await self._ensure_enabled(inter, check_channel=False)
            or inter.guild is None
        ):
            return
        try:
            created = await asyncio.to_thread(
                self.db.create_shop_item,
                inter.guild.id,
                name=name,
                price=price,
                description=description,
                item_type="custom",
                stock=stock,
                max_per_user=max_per_user,
            )
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return

        await inter.response.send_message(
            embed=success_embed(
                "Đã thêm vật phẩm vào Cửa hàng",
                f"**[ID #{created['id']}] {created['name']}** — Giá **{fmt_coins(created['price'])}**.",
                requester=inter.author,
            ),
            ephemeral=True,
        )

    @shop_group.sub_command(
        name="edit",
        description="Chỉnh sửa giá, tên, kho hoặc mô tả vật phẩm trong cửa hàng (Admin)",
    )
    @commands.has_permissions(administrator=True)
    async def shop_edit(
        self,
        inter: disnake.ApplicationCommandInteraction,
        item_id: int = commands.Param(
            ge=1, description="ID vật phẩm cần chỉnh sửa (xem trong /shop view)"
        ),
        price: int = commands.Param(
            default=None, ge=1, description="Giá bán mới (coin)"
        ),
        name: str = commands.Param(
            default=None, description="Tên hiển thị mới (1-80 ký tự)"
        ),
        stock: int = commands.Param(
            default=None, ge=-1, description="Số lượng kho mới (-1 = vô hạn)"
        ),
        max_per_user: int = commands.Param(
            default=None, ge=1, le=99, description="Giới hạn sở hữu mới mỗi người"
        ),
        description: str = commands.Param(
            default=None, description="Mô tả mới (tối đa 300 ký tự)"
        ),
    ):
        if (
            not await self._ensure_enabled(inter, check_channel=False)
            or inter.guild is None
        ):
            return
        if all(v is None for v in (price, name, stock, max_per_user, description)):
            await send_error(
                inter,
                "Bạn cần cung cấp ít nhất một thông số để chỉnh sửa (`price`, `name`, `stock`, `max_per_user` hoặc `description`).",
            )
            return

        try:
            res = await asyncio.to_thread(
                self.db.update_shop_item,
                inter.guild.id,
                item_id,
                name=name,
                description=description,
                price=price,
                stock=stock,
                max_per_user=max_per_user,
            )
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return

        old = res["old"]
        updated = res["item"]
        changes: list[str] = []
        if old["name"] != updated["name"]:
            changes.append(f"• Tên: `{old['name']}` → **`{updated['name']}`**")
        if old["price"] != updated["price"]:
            changes.append(
                f"• Giá: `{fmt_coins(old['price'])}` → **{fmt_coins(updated['price'])}**"
            )
        if old["stock"] != updated["stock"]:
            o_stk = "Vô hạn" if old["stock"] < 0 else str(old["stock"])
            n_stk = "Vô hạn" if updated["stock"] < 0 else str(updated["stock"])
            changes.append(f"• Kho: `{o_stk}` → **{n_stk}**")
        if old["max_per_user"] != updated["max_per_user"]:
            changes.append(
                f"• Tối đa/người: `{old['max_per_user']}` → **{updated['max_per_user']}**"
            )
        if old["description"] != updated["description"]:
            changes.append(f"• Mô tả mới: {updated['description'] or '(trống)'}")

        body = "\n".join(changes) if changes else "Không có trường nào thay đổi."
        await inter.response.send_message(
            embed=success_embed(
                f"Đã cập nhật vật phẩm #{updated['id']}",
                f"**{updated['name']}** — Giá hiện tại: **{fmt_coins(updated['price'])}**\n{body}",
                requester=inter.author,
            ),
            ephemeral=True,
        )

        if changes:
            await emit_log(
                self.bot,
                guild_id=inter.guild.id,
                category="economy",
                action="shop_item_update",
                level="info",
                actor=inter.author,
                title=f"Cập nhật vật phẩm Shop #{updated['id']}",
                summary=f"{inter.author.display_name} đã chỉnh sửa '{updated['name']}' (giá {fmt_coins(old['price'])} → {fmt_coins(updated['price'])}).",
                details={"old": old, "new": updated},
                send_to_discord=False,
                respect_ignore_user=False,
            )

    @shop_group.sub_command(
        name="remove", description="Xóa vật phẩm khỏi cửa hàng (Admin)"
    )
    @commands.has_permissions(administrator=True)
    async def shop_remove(
        self,
        inter: disnake.ApplicationCommandInteraction,
        item_id: int = commands.Param(ge=1, description="ID vật phẩm cần xóa"),
    ):
        if (
            not await self._ensure_enabled(inter, check_channel=False)
            or inter.guild is None
        ):
            return
        deleted = await asyncio.to_thread(
            self.db.delete_shop_item, inter.guild.id, item_id
        )
        if not deleted:
            await send_error(inter, f"Không tìm thấy vật phẩm ID `#{item_id}`.")
            return
        await inter.response.send_message(
            embed=success_embed(
                "Đã xóa vật phẩm",
                f"Đã gỡ vật phẩm `#{item_id}` khỏi cửa hàng.",
                requester=inter.author,
            ),
            ephemeral=True,
        )

    # --- /use Power-up Engine ---

    @commands.slash_command(
        name="use", description="Sử dụng vật phẩm / Power-up trong túi đồ của bạn"
    )
    async def use_item(
        self,
        inter: disnake.ApplicationCommandInteraction,
        item: str = commands.Param(
            choices=USABLE_ITEM_CHOICES, description="Chọn vật phẩm muốn sử dụng"
        ),
        member: disnake.Member = commands.Param(
            default=None, description="Thành viên mục tiêu (dùng cho Vé Đổi Biệt Danh)"
        ),
        nickname: str = commands.Param(
            default="",
            description="Biệt danh mới (dùng cho Vé Đổi Biệt Danh, tối đa 32 ký tự)",
        ),
    ):
        if not await self._ensure_enabled(inter) or inter.guild is None:
            return
        gid = inter.guild.id
        uid = inter.author.id

        if item in BATTLE_BUFFS:
            try:
                await asyncio.to_thread(self.db.activate_battle_buff, gid, uid, item)
            except EconomyError as exc:
                await send_error(inter, str(exc))
                return
            await inter.response.send_message(
                f"Đã kích hoạt **{BATTLE_BUFFS[item]}** cho trận PvE tiếp theo ngoài Tâm Ma Vực.",
                ephemeral=True,
            )
            return

        # 1. Modal-based permanent unlock items (allow re-editing anytime after first buy)
        if item == "custom_role":
            existing_buff = await asyncio.to_thread(
                self.db.get_active_buff, gid, uid, "custom_role"
            )
            has_inv = (
                await asyncio.to_thread(
                    self.db.count_inventory_by_effect, gid, uid, "custom_role"
                )
            ) > 0
            if existing_buff is None and not has_inv:
                await send_error(
                    inter,
                    "Bạn chưa sở hữu **Role Màu Tùy Chỉnh**. Hãy mua trong `/shop view` trước.",
                )
                return
            await inter.response.send_modal(
                CustomRoleModal(self, gid, (existing_buff or {}).get("meta"))
            )
            return

        if item == "dashboard_badge":
            existing_buff = await asyncio.to_thread(
                self.db.get_active_buff, gid, uid, "dashboard_badge"
            )
            has_inv = (
                await asyncio.to_thread(
                    self.db.count_inventory_by_effect, gid, uid, "dashboard_badge"
                )
            ) > 0
            if existing_buff is None and not has_inv:
                await send_error(
                    inter,
                    "Bạn chưa sở hữu **Huy hiệu Web Dashboard**. Hãy mua trong `/shop view` trước.",
                )
                return
            await inter.response.send_modal(
                DashboardBadgeModal(self, gid, (existing_buff or {}).get("meta"))
            )
            return

        # 2. Check inventory ownership first for consumable items
        owned_count = await asyncio.to_thread(
            self.db.count_inventory_by_effect, gid, uid, item
        )
        if owned_count <= 0:
            await send_error(
                inter,
                "Bạn chưa có vật phẩm này trong túi đồ. Hãy xem `/shop view` để mua.",
            )
            return

        # 3. Timed Boosters
        if item in ("activity_boost_2h", "activity_boost_24h"):
            duration = 7200 if item == "activity_boost_2h" else 86400
            if config.is_feature_enabled("cultivation", True):
                mods = await asyncio.to_thread(self.db.get_destiny_modifiers, gid, uid)
                dur_pct = int(mods.get("buff_duration_pct", 0))
                if dur_pct > 0:
                    duration = round(duration * (1.0 + dur_pct / 100.0))
            consumed = await asyncio.to_thread(
                self.db.consume_inventory_by_effect, gid, uid, item
            )
            if not consumed:
                await send_error(inter, "Bạn chưa có vật phẩm này trong túi đồ.")
                return
            buff = await asyncio.to_thread(
                self.db.set_timed_buff,
                gid,
                uid,
                "activity_boost",
                duration,
                meta={"multiplier": 2},
                stack=True,
            )
            await inter.response.send_message(
                embed=success_embed(
                    "Đã kích hoạt Bùa x2 Activity!",
                    f"Mọi coin kiếm từ **Chat, Voice và Reaction** của bạn được **nhân đôi (2x)**!\n"
                    f"Hết hạn: <t:{buff['expires_at']}:R> (<t:{buff['expires_at']}:F>).",
                    requester=inter.author,
                )
            )
            return

        if item == "casino_insurance_24h":
            duration = 86400
            if config.is_feature_enabled("cultivation", True):
                mods = await asyncio.to_thread(self.db.get_destiny_modifiers, gid, uid)
                dur_pct = int(mods.get("buff_duration_pct", 0))
                if dur_pct > 0:
                    duration = round(duration * (1.0 + dur_pct / 100.0))
            consumed = await asyncio.to_thread(
                self.db.consume_inventory_by_effect, gid, uid, item
            )
            if not consumed:
                await send_error(inter, "Bạn chưa có vật phẩm này trong túi đồ.")
                return
            buff = await asyncio.to_thread(
                self.db.set_timed_buff,
                gid,
                uid,
                "casino_insurance_24h",
                duration,
                meta={"refund_pct": 25, "cap": 5000},
                stack=True,
            )
            await inter.response.send_message(
                embed=success_embed(
                    "Đã kích hoạt Bảo Hiểm Casino 24 Giờ!",
                    f"Tự động hoàn **25% tiền cược** (tối đa `5,000`/ván) cho mọi ván Casino PvE thua!\n"
                    f"Hết hạn: <t:{buff['expires_at']}:R>.",
                    requester=inter.author,
                )
            )
            return

        # 4. Work Reset (max 3/day)
        if item == "work_reset":
            wallet = await asyncio.to_thread(self.db.get_wallet, gid, uid)
            mods = {}
            if config.is_feature_enabled("cultivation", True):
                mods = await asyncio.to_thread(self.db.get_destiny_modifiers, gid, uid)
            story_mods = None
            if config.is_feature_enabled("stories", True):
                story_mods = await asyncio.to_thread(
                    self.db.get_story_modifiers, gid, uid
                )
            work_cd = command_cooldown_seconds("work", mods, story_mods=story_mods)
            now_ts = int(time.time())
            if (
                wallet["last_work_ts"] <= 0
                or (now_ts - wallet["last_work_ts"]) >= work_cd
            ):
                await send_error(
                    inter,
                    "Lệnh `/work` của bạn hiện đang **sẵn sàng** rồi, không cần tốn Cà Phê Tăng Ca!",
                )
                return

            today_str = datetime.now(VN_TZ).strftime("%Y-%m-%d")
            usage_buff = await asyncio.to_thread(
                self.db.get_active_buff, gid, uid, "work_reset_daily"
            )
            u_meta = (usage_buff or {}).get("meta") or {}
            used_today = (
                int(u_meta.get("count", 0)) if u_meta.get("date") == today_str else 0
            )
            if used_today >= 3:
                await send_error(
                    inter,
                    "Bạn đã dùng tối đa **3 lần** Cà Phê Tăng Ca trong hôm nay. Hãy quay lại vào ngày mai!",
                )
                return

            consumed = await asyncio.to_thread(
                self.db.consume_inventory_by_effect, gid, uid, "work_reset"
            )
            if not consumed:
                await send_error(inter, "Bạn chưa có Cà Phê Tăng Ca trong túi đồ.")
                return
            await asyncio.to_thread(self.db.reset_work_cooldown, gid, uid)
            await asyncio.to_thread(
                self.db.set_persistent_buff,
                gid,
                uid,
                "work_reset_daily",
                {"date": today_str, "count": used_today + 1},
            )
            await inter.response.send_message(
                embed=success_embed(
                    "Đã xóa Cooldown /work!",
                    f"Bạn đã uống **Cà Phê Tăng Ca** và có thể gõ `/work` ngay lập tức!\n"
                    f"Lượt dùng hôm nay: **{used_today + 1}/3**.",
                    requester=inter.author,
                )
            )
            return

        # 5. Nick Prank (12h)
        if item == "nick_prank":
            if member is None or not nickname.strip():
                await send_error(
                    inter,
                    "Khi dùng **Vé Đổi Biệt Danh**, bạn cần chọn `member` và nhập `nickname` mới!",
                )
                return
            new_nick = nickname.strip()[:32]
            if member.bot or member.id == uid:
                await send_error(
                    inter, "Hãy chọn một thành viên thật khác trong server."
                )
                return
            if member.id == config.OWNER_ID or member.guild_permissions.administrator:
                await send_error(
                    inter, "Không thể đổi biệt danh của Owner hoặc Administrator."
                )
                return
            existing_prank = await asyncio.to_thread(
                self.db.get_nick_prank, gid, member.id
            )
            if existing_prank:
                await send_error(
                    inter,
                    f"{member.mention} đang bị đổi biệt danh đến <t:{existing_prank['expires_at']}:R>.",
                )
                return
            immunity = await asyncio.to_thread(
                self.db.get_active_buff, gid, member.id, "nick_prank_immunity"
            )
            if immunity:
                await send_error(
                    inter,
                    f"{member.mention} đang có miễn nhiễm đổi biệt danh đến <t:{immunity['expires_at']}:R>.",
                )
                return

            target_shields = await asyncio.to_thread(
                self.db.count_inventory_by_effect, gid, member.id, "rob_shield"
            )
            if target_shields > 0:
                await send_error(
                    inter,
                    f"{member.mention} đang mang **Khiên Chống Cướp** nên miễn nhiễm Vé Đổi Biệt Danh!",
                )
                return

            original_nick = member.nick
            try:
                await member.edit(
                    nick=new_nick, reason=f"Nick Prank by {inter.author} (12h)"
                )
            except (disnake.Forbidden, disnake.HTTPException) as exc:
                await send_error(
                    inter,
                    f"Bot không đủ quyền đổi biệt danh của {member.mention}: `{exc}`",
                )
                return

            consumed = await asyncio.to_thread(
                self.db.consume_inventory_by_effect, gid, uid, "nick_prank"
            )
            if not consumed:
                return
            exp_ts = int(time.time()) + 43200
            await asyncio.to_thread(
                self.db.save_nick_prank,
                gid,
                member.id,
                uid,
                original_nick,
                new_nick,
                exp_ts,
            )
            await asyncio.to_thread(
                self.db.set_timed_buff,
                gid,
                member.id,
                "nick_prank_immunity",
                86400,
                stack=False,
            )

            await inter.response.send_message(
                embed=success_embed(
                    "Đổi Biệt Danh Thành Công!",
                    f"{inter.author.mention} đã đổi biệt danh của {member.mention} thành **`{new_nick}`**!\n"
                    f"Bot sẽ tự động trả lại tên cũ sau 12 giờ (<t:{exp_ts}:R>).",
                    requester=inter.author,
                )
            )
            return

        # 6. Special Mute 30m for target 1060201579631878204
        if item == "mute_special_30m":
            target_id = int(SPECIAL_MUTE_TARGET_ID)
            target_member = inter.guild.get_member(target_id)
            if target_member is None:
                try:
                    target_member = await inter.guild.fetch_member(target_id)
                except (disnake.NotFound, disnake.HTTPException):
                    target_member = None
            if target_member is None:
                await send_error(
                    inter, f"Không tìm thấy thành viên <@{target_id}> trong server này."
                )
                return

            muted_role = inter.guild.get_role(config.MUTED_ROLE_ID)
            if muted_role is None:
                await send_error(
                    inter,
                    "Chưa cấu hình Role Mute (`MUTED_ROLE_ID`). Hãy thiết lập qua `/config role` hoặc `/admin`.",
                )
                return
            if muted_role in target_member.roles:
                await send_error(
                    inter,
                    f"{target_member.mention} hiện đang bị Mute rồi! Đừng lãng phí vé nhé.",
                )
                return

            try:
                await target_member.add_roles(
                    muted_role, reason=f"Gô bồ ban sử dụng bởi {inter.author}"
                )
            except (disnake.Forbidden, disnake.HTTPException) as exc:
                await send_error(
                    inter,
                    f"Bot không đủ quyền gắn Role Mute cho {target_member.mention}: `{exc}`",
                )
                return

            consumed = await asyncio.to_thread(
                self.db.consume_inventory_by_effect, gid, uid, "mute_special_30m"
            )
            if not consumed:
                return

            unmute_at = time.time() + SPECIAL_MUTE_DURATION_SEC
            mute_cog = self.bot.get_cog("MuteCommands")
            record_mute = getattr(mute_cog, "_record_mute", None)
            if callable(record_mute):
                record_mute(gid, target_member.id, unmute_at)
            else:

                async def _fallback_unmute():
                    await asyncio.sleep(SPECIAL_MUTE_DURATION_SEC)
                    try:
                        await target_member.remove_roles(
                            muted_role, reason="Hết hạn Gô bồ ban (30 phút)"
                        )
                    except (disnake.Forbidden, disnake.HTTPException):
                        pass

                asyncio.create_task(_fallback_unmute())

            embed = make_embed(
                title="Gô bồ ban Đã Kích Hoạt!",
                description=(
                    f"{inter.author.mention} đã sử dụng **Gô bồ ban** lên {target_member.mention}!\n"
                    f"Thời hạn im lặng: **30 phút** • Tự động gỡ Mute: <t:{int(unmute_at)}:R>."
                ),
                color=Theme.MODERATION,
                thumbnail=target_member.display_avatar.url,
                requester=inter.author,
            )
            await inter.response.send_message(embed=embed)

            await emit_log(
                self.bot,
                guild_id=gid,
                category="moderation",
                action="shop_special_mute",
                level="warn",
                actor=inter.author,
                target=target_member,
                channel=inter.channel,
                title="Sử dụng Gô bồ ban",
                summary=f"{inter.author.display_name} dùng Gô bồ ban mute {target_member.display_name} trong 30 phút.",
                details={
                    "duration_sec": SPECIAL_MUTE_DURATION_SEC,
                    "unmute_at": int(unmute_at),
                },
                respect_ignore_user=False,
            )
            return

        # 7. Mystery Box (Gacha with dramatic suspense reveal)
        if item == "mystery_box":
            consumed = await asyncio.to_thread(
                self.db.consume_inventory_by_effect, gid, uid, "mystery_box"
            )
            if not consumed:
                await send_error(inter, "Bạn chưa có Hộp Quà Bí Ẩn trong túi đồ.")
                return

            roll = random.randint(1, 100)
            if roll <= 45:
                coin_amt = random.randint(800, 2600)
                w = await asyncio.to_thread(
                    self.db.credit,
                    gid,
                    uid,
                    coin_amt,
                    tx_type="mystery_box",
                    source="mystery_box",
                )
                result_txt = f"Bạn nhận được **+{fmt_coins(coin_amt)}**!\nVí hiện tại: **{fmt_coins(w['balance'])}**"
                color = Theme.SUCCESS
            elif roll <= 60:
                coin_amt = random.randint(3500, 5500)
                w = await asyncio.to_thread(
                    self.db.credit,
                    gid,
                    uid,
                    coin_amt,
                    tx_type="mystery_box",
                    source="mystery_box",
                )
                result_txt = f"**TRÚNG LỚN!** Bạn nhận được **+{fmt_coins(coin_amt)}**!\nVí hiện tại: **{fmt_coins(w['balance'])}**"
                color = Theme.GOLD
            else:
                drop_pool = [
                    ("rob_shield", "Khiên Chống Cướp"),
                    ("activity_boost_24h", "Bùa x2 Coin Activity (24 giờ)"),
                    ("casino_insurance_24h", "Bảo Hiểm Casino 24 Giờ"),
                    ("nick_prank", "Vé Đổi Biệt Danh (12 giờ)"),
                    ("rob_charm", "Bùa Đạo Chích (+20% /rob)"),
                    ("streak_freeze", "Đóng Băng Streak Daily"),
                ]
                drop_code, drop_name = random.choice(drop_pool)
                granted = await asyncio.to_thread(
                    self.db.grant_inventory_by_effect, gid, uid, drop_code, 1
                )
                if granted:
                    result_txt = f"Bạn mở trúng vật phẩm hiếm: **{drop_name}** (đã thêm vào `/inventory`)!"
                    color = Theme.GOLD
                else:
                    w = await asyncio.to_thread(
                        self.db.credit,
                        gid,
                        uid,
                        3000,
                        tx_type="mystery_box",
                        source="mystery_box",
                    )
                    result_txt = f"Bạn nhận được **+{fmt_coins(3000)}**!\nVí hiện tại: **{fmt_coins(w['balance'])}**"
                    color = Theme.SUCCESS

            tease = make_embed(
                title="Hộp Quà Bí Ẩn",
                description="Đang mở hộp quà bí ẩn... Hồi hộp chờ kết quả...",
                color=Theme.GAME,
                author=inter.author,
            )
            await inter.response.send_message(embed=tease)
            msg = await inter.original_message()

            await asyncio.sleep(1.0)
            final = make_embed(
                title="Hộp Quà Bí Ẩn — Phần Thưởng!",
                description=result_txt,
                color=color,
                author=inter.author,
                requester=inter.author,
            )
            await msg.edit(embed=final)
            return

        # 8. Cultivation & Khí Vận Pills
        if item in ("tay_tuy_dan", "dinh_menh_thach", "cai_menh_phu", "tinh_tam_dan"):
            if not config.is_feature_enabled("cultivation", True):
                await send_error(
                    inter, "Hệ thống Khí Vận & Tu Luyện hiện đang tạm tắt."
                )
                return
            from cogs.Economy.cultivation import (
                CaiMenhSlotSelectView,
                CultivationCommands,
                LockSlotView,
                TayTuyChooseView,
            )

            raw_cult_cog = self.bot.get_cog("CultivationCommands")
            cult_cog = (
                raw_cult_cog if isinstance(raw_cult_cog, CultivationCommands) else self
            )
            prof = await asyncio.to_thread(self.db.get_cultivation_profile, gid, uid)

            if item == "tinh_tam_dan":
                if not any(d.get("rarity") == "gray" for d in prof["acquired"]):
                    await send_error(
                        inter,
                        "Bạn hiện không có Hậu Thiên Khí Vận bậc Xám (Nghịch Cảnh) nào cần hóa giải.",
                    )
                    return
                consumed = await asyncio.to_thread(
                    self.db.consume_inventory_by_effect, gid, uid, "tinh_tam_dan"
                )
                if not consumed:
                    await send_error(inter, "Bạn chưa có Tịnh Tâm Đan.")
                    return
                cleared = await asyncio.to_thread(
                    self.db.clear_gray_acquired_destinies, gid, uid
                )
                await inter.response.send_message(
                    embed=success_embed(
                        "Tịnh Tâm Đan Thành Công",
                        f"Đạo tâm thanh tịnh! Đã hóa giải **{cleared}** Hậu Thiên Khí Vận bậc Xám.",
                        requester=inter.author,
                    )
                )
                return

            if item == "tay_tuy_dan":
                try:
                    reroll = await asyncio.to_thread(
                        self.db.begin_tay_tuy_reroll, gid, uid
                    )
                except EconomyError as exc:
                    await send_error(inter, str(exc))
                    return
                view = TayTuyChooseView(
                    cult_cog,
                    gid,
                    inter.author,
                    reroll["old_innate"],
                    reroll["new_innate"],
                    pity_after=reroll["pity_after"],
                    guarantee=reroll["guarantee"],
                    resumed=reroll["resumed"],
                )
                await inter.response.send_message(embed=view.build_embed(), view=view)
                try:
                    view.message = await inter.original_message()
                except Exception:
                    pass
                return

            if item == "dinh_menh_thach":
                if not prof["has_initialized_innate"]:
                    await send_error(
                        inter,
                        "Hãy dùng `/khivan` nhận 3 Tiên Thiên Khí Vận miễn phí lần đầu trước!",
                    )
                    return
                if prof.get("innate_reroll"):
                    await send_error(
                        inter,
                        "Bạn đang có bộ Tẩy Tủy Đan chưa quyết định. Hãy dùng `/use tay_tuy_dan` để chọn lấy bộ mới hoặc giữ bộ cũ trước!",
                    )
                    return
                view = LockSlotView(
                    cult_cog, gid, inter.author, prof["innate"], prof["pity_counter"]
                )
                await inter.response.send_message(embed=view.build_embed(), view=view)
                return

            if item == "cai_menh_phu":
                if not prof["breakthrough"]:
                    await send_error(
                        inter,
                        "Bạn chưa có Nghịch Thiên Cải Mệnh nào. Hãy tu luyện và dùng `/dotpha` lên Luyện Khí trước!",
                    )
                    return
                view = CaiMenhSlotSelectView(
                    cult_cog, gid, inter.author, prof["breakthrough"]
                )
                embed = make_embed(
                    title="Cải Mệnh Phù — Chọn Slot Nghịch Thiên Muốn Đổi",
                    description="Chọn 1 slot Nghịch Thiên Cải Mệnh bên dưới để roll lại 3 lựa chọn mới:",
                    color=Theme.GOLD,
                    author=inter.author,
                )
                await inter.response.send_message(embed=embed, view=view)
                return

        # 9. PvE Trấn Yêu Tháp Pills (Hồi Linh Đan & Chuyển Tu Đan)
        if item in ("pve_hoi_linh_dan", "pve_chuyen_tu_dan"):
            if not config.is_feature_enabled("pve_tower", True):
                await send_error(inter, "Hệ thống Trấn Yêu Tháp hiện đang tạm tắt.")
                return
            from pve.data import get_game_data
            from utils.pve_db import get_pve_db
            from utils.pve_ui import get_pve_user_lock

            pve_db = get_pve_db()
            if item == "pve_hoi_linh_dan":
                lock = get_pve_user_lock(gid, uid)
                async with lock:
                    try:
                        new_stamina = await asyncio.to_thread(
                            pve_db.use_shop_hoi_linh_dan, gid, uid
                        )
                    except EconomyError as exc:
                        await send_error(inter, str(exc))
                        return
                raw_st_max = config.get_nested("PVE_CONFIG.stamina_max", 120)
                st_max = 120 if raw_st_max is None else int(raw_st_max)
                raw_gain = config.get_nested("PVE_CONFIG.hoi_linh_dan_stamina_gain", 50)
                gain = 50 if raw_gain is None else int(raw_gain)
                raw_lim = config.get_nested(
                    "PVE_CONFIG.hoi_linh_dan_shop_daily_limit", 1
                )
                daily_lim = 1 if raw_lim is None else int(raw_lim)
                await inter.response.send_message(
                    embed=success_embed(
                        "Đã Dùng Hồi Linh Đan!",
                        f"Linh Lực tăng thêm **+{gain}** → Hiện có **{new_stamina}/{st_max}** *(giới hạn Shop: {daily_lim}/ngày)*.",
                        requester=inter.author,
                    )
                )
                return

            if item == "pve_chuyen_tu_dan":
                char_state = await asyncio.to_thread(
                    pve_db.get_character_state, gid, uid
                )
                if not char_state["school_id"]:
                    await send_error(
                        inter,
                        "Bạn chưa nhập môn Trấn Yêu Tháp — hãy gõ `/pve nhanvat` để chọn Lưu Phái miễn phí trước!",
                    )
                    return

                gd = get_game_data()
                cur_sch = char_state["school_id"]

                class ChuyenTuSelectView(disnake.ui.View):
                    def __init__(self, author_user: UserLike):
                        super().__init__(timeout=120.0)
                        self.author_user = author_user
                        opts = [
                            disnake.SelectOption(
                                label=f"{scfg['name']} — {scfg['signature']['name']}"[
                                    :100
                                ],
                                value=sid,
                                description=scfg["signature"]["description"][:100],
                            )
                            for sid, scfg in gd.schools.items()
                            if sid != cur_sch
                        ]
                        self.sel = disnake.ui.StringSelect(
                            placeholder="Chọn Lưu Phái mới để chuyển tu...",
                            options=opts,
                        )
                        self.sel.callback = self._on_pick
                        self.add_item(self.sel)

                    async def interaction_check(
                        self, interaction: disnake.MessageInteraction
                    ) -> bool:
                        if interaction.author.id != self.author_user.id:
                            await interaction.response.send_message(
                                embed=warning_embed(
                                    "Không phải của bạn",
                                    "Hãy tự dùng `/use` trong túi đồ riêng.",
                                    use_now=False,
                                ),
                                ephemeral=True,
                            )
                            return False
                        return True

                    async def _on_pick(self, interaction: disnake.MessageInteraction):
                        chosen_sid = self.sel.values[0]
                        lock = get_pve_user_lock(gid, uid)
                        async with lock:
                            try:
                                updated_st = await asyncio.to_thread(
                                    pve_db.switch_school_with_shop_pill,
                                    gid,
                                    uid,
                                    chosen_sid,
                                )
                            except EconomyError as exc:
                                await interaction.response.send_message(
                                    embed=warning_embed(
                                        "Không thể chuyển tu", str(exc)
                                    ),
                                    ephemeral=True,
                                )
                                return
                        new_sch = gd.schools[chosen_sid]
                        await interaction.response.edit_message(
                            embed=success_embed(
                                "Chuyển Tu Thành Công!",
                                f"Bạn đã chuyển sang Lưu Phái **{new_sch['name']}** "
                                f"(Thần Thông: **{new_sch['signature']['name']}**) • Chiến Lực hiện tại: **{updated_st['stats'].combat_power:,}**.",
                                requester=self.author_user,
                            ),
                            view=None,
                        )
                        self.stop()

                cur_info = gd.schools[cur_sch]
                await inter.response.send_message(
                    embed=make_embed(
                        title="Chuyển Tu Đan — Đổi Lưu Phái Trấn Yêu Tháp",
                        description=(
                            f"Lưu Phái hiện tại: **{cur_info['name']}**.\n"
                            "Chọn Lưu Phái mới bên dưới *(Chuyển Tu Đan chỉ bị tiêu hao sau khi bạn chọn)*:"
                        ),
                        color=Theme.GOLD,
                        requester=inter.author,
                    ),
                    view=ChuyenTuSelectView(inter.author),
                )
                return

    async def _run_inventory(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member | None,
    ):
        if not await self._ensure_enabled(inter) or inter.guild is None:
            return
        target = member or inter.author
        items = await asyncio.to_thread(
            self.db.get_user_inventory, inter.guild.id, target.id
        )
        buffs = await asyncio.to_thread(
            self.db.get_all_user_buffs, inter.guild.id, target.id
        )

        if not items and not buffs:
            await inter.response.send_message(
                embed=info_embed(
                    "Túi đồ trống",
                    f"{target.display_name} chưa sở hữu vật phẩm hay hiệu ứng nào.",
                ),
                ephemeral=True,
            )
            return

        shield_chances = {
            "rob_shield": config.get_nested(
                "ECONOMY_CONFIG.rob_shield_block_chance", 0.70
            ),
            "cccd_shield": config.get_nested(
                "CCCD_CONFIG.cccd_shield_block_chance", 0.70
            ),
        }
        stock = []
        lines = []
        for item in items:
            code = item["effect_code"]
            label = f"**{item['name']}** `x{item['quantity']}`"
            if item["item_type"] == "powerup":
                if code in shield_chances:
                    label += f" • Tự động chặn {shield_chances[code]:.0%}"
                elif code in ("streak_freeze", "casino_insurance", "rob_charm"):
                    label += " • Tự động"
                elif code == "pathway_switch":
                    label += " • `/pathway switch`"
                elif code == "pve_dai_hoan_dan":
                    label += " • Dùng trong `/pve khieuchien`"
                elif code == "pve_thien_cong_phu":
                    label += " • Dùng trong `/phapbao kho`"
                stock.append(label)
            else:
                if item["item_type"] == "role" and item["role_id"]:
                    label += f" • <@&{item['role_id']}>"
                lines.append(f"{label}\n> {item['description'] or 'Không có mô tả.'}")

        embed = make_embed(
            title=f"Túi đồ của {target.display_name}",
            description="\n".join(lines) or None,
            color=Theme.PRIMARY,
            author=target,
            requester=inter.author,
            footer="Xem mô tả tại /shop view • Dùng với /use • Túi PvE & Bảo Rương: /pve tui",
        )
        # Keep each field within Discord's 1024-character limit even with renamed items.
        for index, group in enumerate(chunk_items(stock, 7)):
            if group:
                title = "Số lượng Power-Up dự trữ" if index == 0 else "Power-Up (tiếp)"
                embed.add_field(name=title, value="\n".join(group), inline=False)
        active_lines = []
        if "custom_role" in buffs:
            cr = buffs["custom_role"]["meta"]
            active_lines.append(
                f"Role Tùy Chỉnh: <@&{cr.get('role_id')}> (`{cr.get('color')}`)"
            )
        if "dashboard_badge" in buffs:
            db_meta = buffs["dashboard_badge"]["meta"]
            active_lines.append(
                f"Huy hiệu Web: **`{db_meta.get('label')}`** (`{db_meta.get('color')}`)"
            )
        if "activity_boost" in buffs:
            active_lines.append(
                f"Bùa x2 Activity: hết hạn <t:{buffs['activity_boost']['expires_at']}:R>"
            )
        if "casino_insurance_24h" in buffs:
            active_lines.append(
                f"Bảo Hiểm Casino 24h: hết hạn <t:{buffs['casino_insurance_24h']['expires_at']}:R>"
            )
        if active_lines:
            embed.add_field(
                name="Hiệu ứng đang kích hoạt",
                value="\n".join(active_lines),
                inline=False,
            )

        await inter.response.send_message(embed=embed)

    @commands.slash_command(
        name="inventory",
        description="Xem các vật phẩm, Power-up và Role đã mua từ cửa hàng",
    )
    async def inventory(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member = commands.Param(
            default=None, description="Thành viên muốn xem"
        ),
    ):
        await self._run_inventory(inter, member)

    @commands.slash_command(name="inv", description="Alias của /inventory — Xem túi đồ")
    async def inv(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member = commands.Param(
            default=None, description="Thành viên muốn xem"
        ),
    ):
        await self._run_inventory(inter, member)

    @shop_seed.error
    @shop_add_role.error
    @shop_add_item.error
    @shop_remove.error
    async def shop_admin_error(
        self, inter: disnake.ApplicationCommandInteraction, error
    ):
        if isinstance(error, commands.MissingPermissions):
            await send_error(
                inter,
                "Bạn cần quyền `Administrator` để quản lý cửa hàng.",
                title="Thiếu quyền hạn",
            )
        else:
            await send_error(inter, f"Đã xảy ra lỗi: `{error}`")


def setup(bot: commands.Bot):
    bot.add_cog(ShopCommands(bot))
