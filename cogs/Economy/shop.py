"""Server Shop & Inventory commands (Role rewards and custom items)."""

from __future__ import annotations

import asyncio

import disnake
from disnake.ext import commands

import config
from utils.audit_logger import emit_log
from utils.economy_db import EconomyError, fmt_coins, get_economy_db
from utils.ui import (
    EmbedPaginatorView,
    Theme,
    chunk_items,
    info_embed,
    make_embed,
    send_error,
    success_embed,
)


class ShopCommands(commands.Cog):
    """Shop and Inventory commands for spending economy coins."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.db = get_economy_db()

    async def _ensure_enabled(self, inter: disnake.ApplicationCommandInteraction) -> bool:
        if inter.guild is None:
            await send_error(inter, "Lệnh Shop chỉ hoạt động trong server.")
            return False
        if not config.is_feature_enabled("economy", True):
            await send_error(inter, "Hệ thống Economy hiện đang tạm tắt.", title="Tính năng đang tắt")
            return False
        return True

    @commands.slash_command(name="shop", description="Cửa hàng vật phẩm & Role thưởng của server")
    async def shop_group(self, inter: disnake.ApplicationCommandInteraction):
        pass

    @shop_group.sub_command(name="view", description="Xem danh sách vật phẩm & Role đang mở bán")
    async def shop_view(self, inter: disnake.ApplicationCommandInteraction):
        if not await self._ensure_enabled(inter):
            return
        items = await asyncio.to_thread(self.db.list_shop_items, inter.guild.id)
        if not items:
            await inter.response.send_message(
                embed=info_embed(
                    "Cửa hàng đang trống",
                    "Chưa có vật phẩm nào được mở bán. Admin có thể thêm qua `/shop add_role`, `/shop add_item` hoặc Web Dashboard `/admin`.",
                )
            )
            return

        pages = chunk_items(items, 8)
        embeds: list[disnake.Embed] = []
        for idx, chunk in enumerate(pages, start=1):
            embed = make_embed(
                title=f"Cửa hàng Server — {inter.guild.name}",
                description="Dùng `/shop buy <id>` để mua vật phẩm bằng số dư ví tiền mặt.",
                color=Theme.GOLD,
                requester=inter.author,
                footer=f"Trang {idx}/{len(pages)} • {len(items)} vật phẩm",
            )
            for item in chunk:
                tag = f"Role <@&{item['role_id']}>" if item["item_type"] == "role" and item["role_id"] else "Vật phẩm"
                stock_txt = "Vô hạn" if item["stock"] < 0 else f"Còn {item['stock']}"
                desc = item["description"] or "Không có mô tả."
                embed.add_field(
                    name=f"[ID #{item['id']}] {item['name']} — {fmt_coins(item['price'])}",
                    value=f"{desc}\n`Loại: {tag}` • `Kho: {stock_txt}` • `Tối đa/người: {item['max_per_user']}`",
                    inline=False,
                )
            embeds.append(embed)

        if len(embeds) == 1:
            await inter.response.send_message(embed=embeds[0])
        else:
            await inter.response.send_message(embed=embeds[0], view=EmbedPaginatorView(embeds, author_id=inter.author.id))

    @shop_group.sub_command(name="buy", description="Mua vật phẩm hoặc Role từ cửa hàng")
    async def shop_buy(
        self,
        inter: disnake.ApplicationCommandInteraction,
        item_id: int = commands.Param(ge=1, description="ID vật phẩm (xem trong /shop view)"),
    ):
        if not await self._ensure_enabled(inter):
            return

        try:
            purchase = await asyncio.to_thread(self.db.buy_shop_item, inter.guild.id, inter.author.id, item_id)
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return

        item = purchase["item"]
        extra_note = ""
        if item["item_type"] == "role" and item["role_id"]:
            role = inter.guild.get_role(int(item["role_id"]))
            if role is None:
                await asyncio.to_thread(self.db.refund_shop_purchase, inter.guild.id, inter.author.id, item_id, item["price"])
                await send_error(inter, "Role gắn với vật phẩm không còn tồn tại trong server. Đã hoàn tiền 100%.")
                return
            try:
                await inter.author.add_roles(role, reason=f"Mua từ Server Shop (#{item_id})")
                extra_note = f"\nĐã tự động trao vai trò {role.mention} cho bạn!"
            except (disnake.Forbidden, disnake.HTTPException):
                await asyncio.to_thread(self.db.refund_shop_purchase, inter.guild.id, inter.author.id, item_id, item["price"])
                await send_error(
                    inter,
                    f"Bot không đủ quyền để trao vai trò {role.mention} (hãy đặt Role của bot cao hơn). Đã hoàn tiền 100%.",
                    title="Lỗi cấp Role",
                )
                return

        embed = success_embed(
            "Mua hàng thành công",
            f"Bạn đã mua **{item['name']}** với giá **{fmt_coins(item['price'])}**.{extra_note}",
            requester=inter.author,
        )
        embed.add_field(name="Ví còn lại", value=f"**{fmt_coins(purchase['balance_after'])}**", inline=True)
        embed.add_field(name="Đang sở hữu", value=f"**{purchase['owned_after']}**", inline=True)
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
            summary=f"{inter.author.display_name} mua '{item['name']}' giá {fmt_coins(item['price'])}.",
            details=purchase,
            send_to_discord=False,
            respect_ignore_user=False,
        )

    @shop_group.sub_command(name="add_role", description="Thêm Role thưởng vào cửa hàng (Admin)")
    @commands.has_permissions(administrator=True)
    async def shop_add_role(
        self,
        inter: disnake.ApplicationCommandInteraction,
        role: disnake.Role = commands.Param(description="Role sẽ trao khi mua"),
        price: int = commands.Param(ge=1, description="Giá bán (coin)"),
        name: str = commands.Param(default=None, description="Tên hiển thị (mặc định tên Role)"),
        description: str = commands.Param(default="", description="Mô tả vật phẩm"),
        stock: int = commands.Param(default=-1, ge=-1, description="Số lượng kho (-1 = vô hạn)"),
    ):
        if not await self._ensure_enabled(inter):
            return
        if role.is_default() or role.managed:
            await send_error(inter, "Không thể bán `@everyone` hoặc Role do tích hợp quản lý.")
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

    @shop_group.sub_command(name="add_item", description="Thêm vật phẩm tùy chỉnh vào cửa hàng (Admin)")
    @commands.has_permissions(administrator=True)
    async def shop_add_item(
        self,
        inter: disnake.ApplicationCommandInteraction,
        name: str = commands.Param(description="Tên vật phẩm"),
        price: int = commands.Param(ge=1, description="Giá bán"),
        description: str = commands.Param(default="", description="Mô tả vật phẩm"),
        stock: int = commands.Param(default=-1, ge=-1, description="Số lượng kho (-1 = vô hạn)"),
        max_per_user: int = commands.Param(default=1, ge=1, le=99, description="Tối đa mỗi người sở hữu"),
    ):
        if not await self._ensure_enabled(inter):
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

    @shop_group.sub_command(name="remove", description="Xóa vật phẩm khỏi cửa hàng (Admin)")
    @commands.has_permissions(administrator=True)
    async def shop_remove(
        self,
        inter: disnake.ApplicationCommandInteraction,
        item_id: int = commands.Param(ge=1, description="ID vật phẩm cần xóa"),
    ):
        if not await self._ensure_enabled(inter):
            return
        deleted = await asyncio.to_thread(self.db.delete_shop_item, inter.guild.id, item_id)
        if not deleted:
            await send_error(inter, f"Không tìm thấy vật phẩm ID `#{item_id}`.")
            return
        await inter.response.send_message(
            embed=success_embed("Đã xóa vật phẩm", f"Đã gỡ vật phẩm `#{item_id}` khỏi cửa hàng.", requester=inter.author),
            ephemeral=True,
        )

    async def _run_inventory(self, inter: disnake.ApplicationCommandInteraction, member: disnake.Member | None):
        if not await self._ensure_enabled(inter):
            return
        target = member or inter.author
        items = await asyncio.to_thread(self.db.get_user_inventory, inter.guild.id, target.id)
        if not items:
            await inter.response.send_message(
                embed=info_embed("Túi đồ trống", f"{target.display_name} chưa sở hữu vật phẩm nào từ cửa hàng."),
                ephemeral=True,
            )
            return

        lines = []
        for item in items:
            tag = f"<@&{item['role_id']}>" if item["item_type"] == "role" and item["role_id"] else "Vật phẩm"
            lines.append(f"**{item['name']}** `x{item['quantity']}` • {tag}\n> {item['description'] or 'Không có mô tả.'}")

        embed = make_embed(
            title=f"Túi đồ của {target.display_name}",
            description="\n".join(lines),
            color=Theme.PRIMARY,
            author=target,
            requester=inter.author,
        )
        await inter.response.send_message(embed=embed)

    @commands.slash_command(name="inventory", description="Xem các vật phẩm và Role đã mua từ cửa hàng")
    async def inventory(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member = commands.Param(default=None, description="Thành viên muốn xem"),
    ):
        await self._run_inventory(inter, member)

    @commands.slash_command(name="inv", description="Alias của /inventory — Xem túi đồ")
    async def inv(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member = commands.Param(default=None, description="Thành viên muốn xem"),
    ):
        await self._run_inventory(inter, member)

    @shop_add_role.error
    @shop_add_item.error
    @shop_remove.error
    async def shop_admin_error(self, inter: disnake.ApplicationCommandInteraction, error):
        if isinstance(error, commands.MissingPermissions):
            await send_error(inter, "Bạn cần quyền `Administrator` để quản lý cửa hàng.", title="Thiếu quyền hạn")
        else:
            await send_error(inter, f"Đã xảy ra lỗi: `{error}`")


def setup(bot: commands.Bot):
    bot.add_cog(ShopCommands(bot))
