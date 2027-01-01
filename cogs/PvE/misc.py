"""Nhóm lệnh `/pve`: Bản đồ Tháp (`thap`), BXH (`top`), Nhiệm Vụ (`nhiemvu`), Shop Cống Hiến (`conghien`), Luyện Chế Đỏ (`luyenche`), Cài đặt (`caidat`) & Quản trị (`admin`)."""

from __future__ import annotations

import asyncio
from typing import Any

import disnake
from disnake.ext import commands

import config
from cogs.PvE.coop import COOP_DUNGEON_CHOICES
from pve import spirit
from pve.data import get_game_data
from pve.forge import ForgeError
from pve.items import format_item_label
from utils.audit_logger import emit_log
from utils.economy_db import EconomyError, fmt_coins
from utils.pve_chest_ui import PveInventoryView
from utils.pve_db import get_pve_db
from utils.pve_guide import GUIDE_TAB_CHOICES, PveGuideView, build_pve_guide_embed
from utils.pve_ui import (
    build_character_profile_embed,
    ensure_pve_access,
    format_item_detail_embed,
    get_pve_user_lock,
)
from utils.ui import (
    Theme,
    disable_all_buttons,
    info_embed,
    make_embed,
    progress_bar,
    resolve_user_display_name,
    send_error,
    success_embed,
    warning_embed,
)

SLOT_SELECT_CHOICES: dict[str, str] = {
    "Vũ Khí Chính": "weapon",
    "Vũ Khí Phụ": "offhand",
    "Mũ": "helmet",
    "Quần Áo": "armor",
    "Giày": "boots",
    "Nhẫn": "ring",
    "Dây Chuyền": "necklace",
}

ADMIN_RESOURCE_CHOICES: dict[str, str] = {
    "Huyền Thiết": "huyen_thiet",
    "Linh Trần": "linh_tran",
    "Linh Văn Thạch": "linh_van_thach",
    "Điểm Cống Hiến": "cong_hien",
    "Mảnh Thiên Đạo": "manh_thien_dao",
    "Hồi Linh Đan (Tông Môn)": "hoi_linh_dan",
    "Hộ Phù": "ho_phu",
    "Linh Lực": "stamina",
    "Shiina Coin (SC)": "sc",
    "Tu Vi (EXP)": "tu_vi",
    "Bảo Hiểm Cam (Pity)": "cam_pity",
    "Sức Chứa Kho (+Ô)": "inv_cap",
    "Tầng Tháp (+/- Tầng)": "tower_floor",
    "Đại Hoàn Đan (Đánh Boss)": "pve_dai_hoan_dan",
    "Thiên Công Phù (+5% Cường Hóa)": "pve_thien_cong_phu",
    "Hồi Linh Đan (Shop)": "pve_hoi_linh_dan",
    "Chuyển Tu Đan (Đổi Lưu Phái)": "pve_chuyen_tu_dan",
}

ADMIN_RESOURCE_LABELS: dict[str, str] = {
    v: k for k, v in ADMIN_RESOURCE_CHOICES.items()
}

ADMIN_RARITY_CHOICES: dict[str, str] = {
    "⬜ Phàm": "pham",
    "🟩 Lục": "luc",
    "🟦 Lam": "lam",
    "🟪 Tím": "tim",
    "🟧 Cam": "cam",
    "🟥 Đỏ": "do",
}

ADMIN_SET_CHOICES: dict[str, str] = {
    "Bộ Thụ Linh (Khu 1 • Tầng 10)": "thu_linh",
    "Bộ Thạch Khôi (Khu 2 • Tầng 20)": "thach_khoi",
    "Bộ Độc Giao (Khu 3 • Tầng 30)": "doc_giao",
    "Bộ Viêm Ma (Khu 4 • Tầng 40)": "viem_ma",
    "Bộ Hàn Long (Khu 5 • Tầng 50)": "han_long",
}

ADMIN_CHEST_CHOICES: dict[str, str] = {
    "Đồng Rương": "dong",
    "Ngân Rương": "ngan",
    "Kim Rương": "kim",
    "Thiên Đạo Bảo Rương": "thien_dao",
}

ADMIN_TITLE_CHOICES: dict[str, str] = {
    "Đồ Long Giả (Vĩnh viễn)": "do_long_gia:0",
    "Trảm Yêu Giả (24 giờ)": "tram_yeu_gia:86400",
    "Trảm Yêu Giả (Vĩnh viễn)": "tram_yeu_gia:0",
}


async def _ac_admin_uniques(
    inter: disnake.ApplicationCommandInteraction, user_input: str
) -> dict[str, str]:
    gd = get_game_data()
    q = (user_input or "").strip().lower()
    out: dict[str, str] = {}
    for uid, u in gd.uniques.items():
        rcfg = gd.rarities[u["rarity"]]
        s_name = gd.slots[u["slot"]]["name"]
        label = f"{rcfg['emoji']} {u['name']} ({s_name})"[:100]
        if not q or q in uid.lower() or q in label.lower():
            out[label] = uid
        if len(out) >= 25:
            break
    return out


async def _ac_admin_weapon_types(
    inter: disnake.ApplicationCommandInteraction, user_input: str
) -> dict[str, str]:
    gd = get_game_data()
    q = (user_input or "").strip().lower()
    out: dict[str, str] = {}
    for wid, w in gd.weapons.items():
        two_note = " (Song Thủ)" if w.get("two_handed") else ""
        label = f"[Vũ Khí Chính] {w['name']}{two_note}"[:100]
        if not q or q in wid.lower() or q in label.lower():
            out[label] = wid
    for oid, o in gd.offhands.items():
        label = f"[Vũ Khí Phụ] {o['name']}"[:100]
        if not q or q in oid.lower() or q in label.lower():
            out[label] = oid
    return dict(list(out.items())[:25])


def _mythic_choices() -> dict[str, str]:
    gd = get_game_data()
    out: dict[str, str] = {}
    for uid in gd.uniques_cfg["mythic_pool"]:
        u = gd.uniques[uid]
        out[f"🟥 {u['name']} ({gd.slots[u['slot']]['name']})"[:100]] = uid
    return out


MYTHIC_CRAFT_CHOICES: dict[str, str] = _mythic_choices()


class DailyQuestClaimView(disnake.ui.View):
    """Nút Nhận thưởng khi hoàn thành 3/3 Nhiệm Vụ Tông Môn."""

    def __init__(self, guild_id: int, author: disnake.abc.User, can_claim: bool):
        super().__init__(timeout=90.0)
        self.guild_id = guild_id
        self.author = author
        self.claim_btn.disabled = not can_claim

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.author.id:
            await interaction.response.send_message(
                embed=warning_embed(
                    "Không phải của bạn",
                    "Hãy dùng `/pve nhiemvu` để xem nhiệm vụ riêng.",
                    use_now=False,
                ),
                ephemeral=True,
            )
            return False
        return True

    @disnake.ui.button(label="Nhận thưởng Tông Môn", style=disnake.ButtonStyle.success)
    async def claim_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        pve_db = get_pve_db()
        lock = get_pve_user_lock(self.guild_id, self.author.id)
        async with lock:
            try:
                rw = await asyncio.to_thread(
                    pve_db.claim_daily_quests_reward, self.guild_id, self.author.id
                )
            except EconomyError as exc:
                await interaction.response.send_message(
                    embed=warning_embed("Không thể nhận", str(exc)), ephemeral=True
                )
                return

        disable_all_buttons(self)
        await interaction.response.edit_message(view=self)
        await interaction.followup.send(
            embed=success_embed(
                "Đã Nhận Thưởng Nhiệm Vụ Tông Môn!",
                f"Thu hoạch: **+{fmt_coins(rw['sc_gained'])}** • **+{rw['tuvi_gained']:,} Tu Vi** • "
                f"**+{rw['huyen_thiet']} Huyền Thiết** • **+{rw['hoi_linh_dan']} Hồi Linh Đan** *(dùng trong `/pve nhanvat`)*.",
                requester=self.author,
            )
        )
        self.stop()


class CongHienShopView(disnake.ui.View):
    """Menu đổi Điểm Cống Hiến hằng tuần (có hỗ trợ chọn vị trí cho Cam Bảo Rương)."""

    def __init__(
        self, guild_id: int, author: disnake.abc.User, shop_state: dict[str, Any]
    ):
        super().__init__(timeout=120.0)
        self.guild_id = guild_id
        self.author = author
        self.shop_state = shop_state
        self.selected_slot = "weapon"

        catalog = shop_state["catalog"]
        purchases = shop_state["purchases"]
        opts: list[disnake.SelectOption] = []
        for skey, scfg in catalog.items():
            bought = int(purchases.get(skey, 0))
            lim = int(scfg["weekly_limit"])
            opts.append(
                disnake.SelectOption(
                    label=f"{scfg['name']} — {scfg['cost']} Cống Hiến ({bought}/{lim})"[
                        :100
                    ],
                    value=skey,
                    description=scfg["description"][:100],
                )
            )

        self.item_select = disnake.ui.StringSelect(
            placeholder="Chọn vật phẩm muốn đổi bằng Điểm Cống Hiến...",
            options=opts,
            row=0,
        )
        self.item_select.callback = self._on_buy_select
        self.add_item(self.item_select)

        slot_opts = [
            disnake.SelectOption(
                label=f"Vị trí Cam Bảo Rương: {lbl}",
                value=val,
                default=(val == "weapon"),
            )
            for lbl, val in SLOT_SELECT_CHOICES.items()
        ]
        self.slot_select = disnake.ui.StringSelect(
            placeholder="Chọn sẵn ô cho Cam Bảo Rương (mặc định: Vũ Khí Chính)...",
            options=slot_opts,
            row=1,
        )
        self.slot_select.callback = self._on_slot_change
        self.add_item(self.slot_select)

    def build_embed(self) -> disnake.Embed:
        st = self.shop_state
        lines = [
            f"Điểm Cống Hiến hiện có: **{st['cong_hien']:,}** • Tuần: `{st['week']}` *(làm mới mỗi Thứ Hai 00:00 VN)*\n"
        ]
        for skey, scfg in st["catalog"].items():
            bought = int(st["purchases"].get(skey, 0))
            lim = int(scfg["weekly_limit"])
            owned_note = (
                " *(Đã sở hữu)*"
                if (scfg.get("lifetime_once") and scfg["title_id"] in st["titles"])
                else ""
            )
            lines.append(
                f"• **{scfg['name']}** — **{scfg['cost']} Cống Hiến** (`{bought}/{lim}` tuần này){owned_note}\n  *{scfg['description']}*"
            )
        return make_embed(
            title="Shop Cống Hiến Tông Môn",
            description="\n".join(lines),
            color=Theme.GOLD,
            requester=self.author,
        )

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.author.id:
            await interaction.response.send_message(
                embed=warning_embed(
                    "Không phải của bạn",
                    "Hãy dùng `/pve conghien` để mở shop riêng.",
                    use_now=False,
                ),
                ephemeral=True,
            )
            return False
        return True

    async def _on_slot_change(self, interaction: disnake.MessageInteraction):
        self.selected_slot = self.slot_select.values[0]
        for opt in self.slot_select.options:
            opt.default = opt.value == self.selected_slot
        await interaction.response.edit_message(view=self)

    async def _on_buy_select(self, interaction: disnake.MessageInteraction):
        shop_key = self.item_select.values[0]
        pve_db = get_pve_db()
        lock = get_pve_user_lock(self.guild_id, self.author.id)
        async with lock:
            try:
                res = await asyncio.to_thread(
                    pve_db.buy_cong_hien_item,
                    self.guild_id,
                    self.author.id,
                    shop_key,
                    chosen_slot=self.selected_slot,
                )
                self.shop_state = await asyncio.to_thread(
                    pve_db.get_cong_hien_shop_state, self.guild_id, self.author.id
                )
            except EconomyError as exc:
                await interaction.response.send_message(
                    embed=warning_embed("Không thể đổi", str(exc)), ephemeral=True
                )
                return

        # Cập nhật lại số lượng đã mua trên dropdown
        for opt in self.item_select.options:
            scfg = self.shop_state["catalog"][opt.value]
            bought = int(self.shop_state["purchases"].get(opt.value, 0))
            opt.label = f"{scfg['name']} — {scfg['cost']} Cống Hiến ({bought}/{scfg['weekly_limit']})"[
                :100
            ]

        await interaction.response.edit_message(embed=self.build_embed(), view=self)
        item_note = ""
        if res.get("granted_item"):
            item_note = f"\nNhận được: {format_item_label(res['granted_item'], include_short_id=True)}"
        elif res.get("stored_chest"):
            gd = get_game_data()
            sl_id = res["stored_chest"].get("chosen_slot")
            sl_name = gd.slots[sl_id]["name"] if sl_id in gd.slots else "Ngẫu nhiên"
            item_note = f"\nĐã lưu **Cam Bảo Rương (Ô: {sl_name})** vào Túi PvE — dùng `/pve tui` để khai ấn!"
        await interaction.followup.send(
            embed=success_embed(
                "Đổi Thưởng Cống Hiến Thành Công",
                f"Đã đổi **{res['item_cfg']['name']}** (−{res['cost']} Cống Hiến, còn **{res['cong_hien_after']:,}**).{item_note}",
                requester=self.author,
            ),
            ephemeral=True,
        )


class PveMisc(commands.Cog):
    """Nhóm lệnh `/pve` tổng hợp: Nhân Vật, Săn Yêu, Khiêu Chiến, Bản đồ Tháp, BXH, Nhiệm Vụ, Cống Hiến, Luyện Chế Đỏ, Hướng Dẫn, Cài Đặt & Admin."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.pve_db = get_pve_db()

    def _get_or_create_cog(self, name: str):
        cog = self.bot.get_cog(name)
        if cog is not None:
            return cog
        if name == "PveCharacter":
            from cogs.PvE.character import PveCharacter

            return PveCharacter(self.bot)
        if name == "PveHunt":
            from cogs.PvE.hunt import PveHunt

            return PveHunt(self.bot)
        if name == "PveBoss":
            from cogs.PvE.boss import PveBoss

            return PveBoss(self.bot)
        if name == "PveAbyss":
            from cogs.PvE.abyss import PveAbyss

            return PveAbyss(self.bot)
        if name == "PveCoop":
            from cogs.PvE.coop import PveCoop

            return PveCoop(self.bot)
        return None

    @commands.slash_command(
        name="pve",
        description="Trấn Yêu Tháp — Nhân Vật, Săn Yêu, Khiêu Chiến, Bản đồ, BXH, Nhiệm Vụ & Quản trị",
    )
    async def pve(self, inter: disnake.ApplicationCommandInteraction):
        pass

    @pve.sub_command(
        name="nhanvat",
        description="Xem Hồ Sơ Tu Sĩ, chọn Lưu Phái nhập môn, 7 ô Pháp Bảo và Linh Lực",
    )
    async def pve_nhanvat(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member = commands.Param(
            default=None, description="Thành viên muốn xem hồ sơ"
        ),
    ):
        cog = self._get_or_create_cog("PveCharacter")
        await cog._run_nhanvat(inter, member)

    @pve.sub_command(
        name="sanyeu", description="Săn Yêu tự động trong Trấn Yêu Tháp (1–5 lượt/lần)"
    )
    async def pve_sanyeu(
        self,
        inter: disnake.ApplicationCommandInteraction,
        tang: int = commands.Param(
            default=None,
            ge=1,
            le=50,
            description="Tầng muốn săn (mặc định: tầng cao nhất đã mở)",
        ),
        so_lan: int = commands.Param(
            default=1, ge=1, le=5, description="Số lượt săn liên tiếp (1–5)"
        ),
    ):
        cog = self._get_or_create_cog("PveHunt")
        await cog._execute_hunt_interaction(inter, tang, so_lan)

    @pve.sub_command(
        name="khieuchien",
        description="Khiêu Chiến Tiểu Yêu Vương / Yêu Vương theo lượt (tầng 5, 10, ..., 50)",
    )
    async def pve_khieuchien(
        self,
        inter: disnake.ApplicationCommandInteraction,
        tang: int = commands.Param(
            default=None, ge=5, le=50, description="Tầng Yêu Vương (5, 10, 15, ..., 50)"
        ),
    ):
        cog = self._get_or_create_cog("PveBoss")
        await cog._run_khieuchien(inter, tang)

    @pve.sub_command(
        name="vuc",
        description="Mở Tâm Ma Vực Endgame (Tầng 51→∞, Thiên Kiếp tuần, Mốc Mùa & BXH)",
    )
    async def pve_vuc(
        self,
        inter: disnake.ApplicationCommandInteraction,
        tang: int = commands.Param(
            default=None,
            ge=51,
            description="Tầng Tâm Ma Vực muốn khiêu chiến ngay (≥51, bỏ trống để mở Hub)",
        ),
    ):
        cog = self._get_or_create_cog("PveAbyss")
        await cog._run_vuc(inter, tang)

    @pve.sub_command(
        name="bicanh",
        description="Mở phòng Bí Cảnh Tổ Đội Co-op 2–4 người (3 vé/tuần, 3 Cấm Địa 3 Giai Đoạn)",
    )
    async def pve_bicanh(
        self,
        inter: disnake.ApplicationCommandInteraction,
        bi_canh: str = commands.Param(
            default=None,
            choices=COOP_DUNGEON_CHOICES,
            description="Chọn sẵn Bí Cảnh muốn mở phòng (có thể đổi lại trong phòng chờ)",
        ),
    ):
        cog = self._get_or_create_cog("PveCoop")
        await cog._run_bicanh(inter, bi_canh)

    @pve.sub_command(
        name="tui",
        description="Mở Túi Đồ PvE riêng — xem Bảo Rương chưa mở, Tài nguyên Lò Rèn, Đan dược & khai ấn Gacha",
    )
    async def pve_tui(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member = commands.Param(
            default=None, description="Thành viên muốn xem Túi Đồ PvE"
        ),
    ):
        if not await ensure_pve_access(inter, check_jail=False):
            return
        target = member or inter.author
        if target.bot:
            await send_error(inter, "Bot không có Túi Đồ PvE.")
            return
        inv_state = await asyncio.to_thread(
            self.pve_db.get_pve_inventory, inter.guild.id, target.id
        )
        if (
            not inv_state["school_id"]
            and target.id != inter.author.id
            and inv_state["total_chests"] == 0
        ):
            await send_error(
                inter, f"**{target.display_name}** chưa nhập môn Trấn Yêu Tháp."
            )
            return
        view = PveInventoryView(
            self.bot,
            inter.guild.id,
            target,
            inter.author.id,
            inv_state,
            pve_db=self.pve_db,
        )
        send_view = view if view.is_owner else disnake.utils.MISSING
        await inter.response.send_message(embed=view.build_embed(), view=send_view)

    @pve.sub_command(
        name="huongdan",
        description="Mở Cẩm Nang Tân Thủ & bảng hướng dẫn toàn bộ tính năng Trấn Yêu Tháp",
    )
    async def huongdan(
        self,
        inter: disnake.ApplicationCommandInteraction,
        muc: str = commands.Param(
            default="tong_quan",
            choices=GUIDE_TAB_CHOICES,
            description="Chuyên mục muốn xem (mặc định: Tổng Quan & Tân Thủ)",
        ),
    ):
        if not await ensure_pve_access(inter, check_jail=False):
            return
        view = PveGuideView(inter.author.id, muc)
        await inter.response.send_message(
            embed=build_pve_guide_embed(muc, requester=inter.author),
            view=view,
        )

    @pve.sub_command(
        name="thap",
        description="Xem bản đồ 5 khu × 10 tầng của Trấn Yêu Tháp và tiến độ phá tầng",
    )
    async def thap(self, inter: disnake.ApplicationCommandInteraction):
        if not await ensure_pve_access(inter, check_jail=False):
            return
        gd = get_game_data()
        char_state = await asyncio.to_thread(
            self.pve_db.get_character_state, inter.guild.id, inter.author.id
        )
        cur_f = char_state["tower_floor"]
        cleared = set(char_state["cleared_floors"])

        lines = [
            f"Tiến độ hiện tại: **Tầng {cur_f}/50** *(Thắng tầng: {char_state['floor_wins']}/3)* • Đã hạ **{len(cleared)}/10** Yêu Vương.\n"
        ]
        for z_id in sorted(gd.zones.keys()):
            z = gd.zones[z_id]
            sub_b = gd.bosses_by_floor[z["sub_boss_floor"]]
            main_b = gd.bosses_by_floor[z["boss_floor"]]
            sub_mark = (
                "[Đã hạ]"
                if z["sub_boss_floor"] in cleared
                else ("[Mở]" if cur_f >= z["sub_boss_floor"] else "[Khóa]")
            )
            main_mark = (
                "[Đã hạ]"
                if z["boss_floor"] in cleared
                else ("[Mở]" if cur_f >= z["boss_floor"] else "[Khóa]")
            )
            active_tag = (
                " — *Đang chinh phục*"
                if z["floor_min"] <= cur_f <= z["floor_max"]
                else ""
            )
            lines.append(
                f"**Khu {z_id}: {z['name']}** *(Tầng {z['floor_min']}–{z['floor_max']} • {z['recommended_realms']})*{active_tag}\n"
                f"  • Tầng {z['sub_boss_floor']}: {sub_mark} {sub_b['name']} | Tầng {z['boss_floor']}: {main_mark} **{main_b['name']}**"
            )

        await inter.response.send_message(
            embed=make_embed(
                title="Bản Đồ Trấn Yêu Tháp (50 Tầng)",
                description="\n".join(lines),
                color=Theme.PRIMARY,
                footer="Thắng 3 lần /pve sanyeu mở tầng thường • Hạ Yêu Vương bằng /pve khieuchien mở tầng boss",
                requester=inter.author,
            )
        )

    @pve.sub_command(
        name="linhthe",
        description="Xem Linh Thể hoặc trả tiền nâng một chỉ số thêm một cấp",
    )
    async def linhthe(
        self,
        inter: disnake.ApplicationCommandInteraction,
        nang: str | None = commands.Param(
            default=None,
            choices=list(spirit.ATTRIBUTES),
            description="Bỏ trống để xem giá, chọn để mua một cấp",
        ),
        tinh_hoa: bool = commands.Param(
            default=False, description="Trả bằng Tinh Hoa, làm tròn lên mỗi 100 mmb"
        ),
    ):
        if not await ensure_pve_access(inter):
            return
        try:
            result = await asyncio.to_thread(
                self.pve_db.spirit_body,
                inter.guild.id,
                inter.author.id,
                nang,
                essence=tinh_hoa,
            )
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return
        levels = result["levels"]
        lines = [
            f"Tu luyện hằng ngày **{levels.get('daily_train_pts', 0)}/{spirit.MAX_TRAINING}**"
        ]
        if nang:
            paid = (
                f"{result['cost']} Tinh Hoa" if tinh_hoa else fmt_coins(result["cost"])
            )
            lines.append(f"Đã nâng **{nang.upper()}** với {paid}.")
        for key in spirit.ATTRIBUTES:
            level = levels.get(key + "_lv", 0)
            price = (
                fmt_coins(spirit.upgrade_price(level + 1))
                if level < spirit.MAX_LEVEL
                else "Tối đa"
            )
            lines.append(
                f"**{key.upper()}** cấp {level} • Tổng cộng +{result['bonuses'][key]} • Cấp tiếp theo {price}"
            )
        await inter.response.send_message(
            embed=info_embed(
                "Bồi dưỡng Linh Thể", "\n".join(lines), requester=inter.author
            )
        )

    @pve.sub_command(
        name="top",
        description="Bảng xếp hạng Chiến Lực Tu Sĩ Trấn Yêu Tháp trong server",
    )
    async def top(self, inter: disnake.ApplicationCommandInteraction):
        if not await ensure_pve_access(inter, check_jail=False):
            return
        board = await asyncio.to_thread(
            self.pve_db.get_combat_power_leaderboard, inter.guild.id, 10
        )
        gd = get_game_data()

        if not board:
            await inter.response.send_message(
                embed=info_embed(
                    "BXH Chiến Lực Trấn Yêu Tháp",
                    "Chưa có Tu Sĩ nào nhập môn trong server.",
                    requester=inter.author,
                )
            )
            return

        lines: list[str] = []
        for idx, entry in enumerate(board, start=1):
            uname = await resolve_user_display_name(
                self.bot, inter.guild, entry["user_id"]
            )
            sch = gd.schools.get(entry["school_id"], {})
            sch_txt = str(sch.get("name", "")).strip() or "Chưa nhập môn"
            realm = entry["realm"]
            realm_badge = str(realm.get("badge") or "").strip()
            realm_prefix = f"{realm_badge} " if realm_badge else ""
            lines.append(
                f"`#{idx:02d}` **{uname}** — Chiến Lực **{entry['combat_power']:,}** • "
                f"{realm_prefix}Cấp {entry['level']} ({sch_txt}) • Tầng {entry['tower_floor']}"
            )

        await inter.response.send_message(
            embed=make_embed(
                title=f"Bảng Xếp Hạng Chiến Lực — {inter.guild.name}",
                description="\n".join(lines),
                color=Theme.GOLD,
                requester=inter.author,
            )
        )

    @pve.sub_command(
        name="nhiemvu",
        description="Xem và nhận thưởng Nhiệm Vụ Tông Môn hằng ngày (làm mới 00:00 VN)",
    )
    async def nhiemvu(self, inter: disnake.ApplicationCommandInteraction):
        if not await ensure_pve_access(inter, check_jail=False):
            return
        q_state = await asyncio.to_thread(
            self.pve_db.get_daily_quests_state, inter.guild.id, inter.author.id
        )
        rw = q_state["reward_preview"]

        q_lines: list[str] = []
        for q in q_state["quests"]:
            prog = int(q["progress"])
            target = int(q["target"])
            pct = (prog / max(1, target)) * 100.0
            done_mark = "[Xong]" if prog >= target else "[Đang làm]"
            q_lines.append(
                f"{done_mark} **{q['name']}** — {q['description']}\n"
                f"  `{progress_bar(pct, 12)}` **{prog}/{target}**"
            )

        status_line = (
            "**Đã nhận thưởng hôm nay!**"
            if q_state["claimed"]
            else (
                "**Đã hoàn thành 3/3 — bấm nút bên dưới để nhận thưởng!**"
                if q_state["all_completed"]
                else "Hoàn thành đủ 3/3 nhiệm vụ để nhận thưởng Tông Môn:"
            )
        )
        reward_txt = (
            f"Phần thưởng gốc (nhân thêm hệ số & Tụ Bảo): **~{fmt_coins(rw['raw_sc'])}** • **~{rw['raw_tuvi']:,} Tu Vi** • "
            f"**+{rw['huyen_thiet']} Huyền Thiết** • **+{rw['hoi_linh_dan']} Hồi Linh Đan**"
        )

        embed = make_embed(
            title=f"Nhiệm Vụ Tông Môn — Ngày {q_state['date']}",
            description="\n\n".join(q_lines) + f"\n\n{status_line}\n{reward_txt}",
            color=Theme.SUCCESS if q_state["all_completed"] else Theme.PRIMARY,
            requester=inter.author,
        )
        can_claim = q_state["all_completed"] and (not q_state["claimed"])
        view = (
            DailyQuestClaimView(inter.guild.id, inter.author, can_claim)
            if not q_state["claimed"]
            else disnake.utils.MISSING
        )
        await inter.response.send_message(embed=embed, view=view)

    @pve.sub_command(
        name="conghien",
        description="Mở Shop Cống Hiến đổi Hộ Phù, Cam Bảo Rương chọn ô, Mảnh Thiên Đạo, Danh hiệu",
    )
    async def conghien(self, inter: disnake.ApplicationCommandInteraction):
        if not await ensure_pve_access(inter):
            return
        shop_state = await asyncio.to_thread(
            self.pve_db.get_cong_hien_shop_state, inter.guild.id, inter.author.id
        )
        view = CongHienShopView(inter.guild.id, inter.author, shop_state)
        await inter.response.send_message(embed=view.build_embed(), view=view)

    @pve.sub_command(
        name="luyenche",
        description="Dùng 15 Mảnh Thiên Đạo để Luyện Chế 1 trong 8 Pháp Bảo Đỏ tự chọn",
    )
    async def luyenche(
        self,
        inter: disnake.ApplicationCommandInteraction,
        phap_bao_do: str = commands.Param(
            choices=MYTHIC_CRAFT_CHOICES, description="Chọn Pháp Bảo Đỏ muốn Luyện Chế"
        ),
    ):
        if not await ensure_pve_access(inter):
            return
        lock = get_pve_user_lock(inter.guild.id, inter.author.id)
        async with lock:
            try:
                res = await asyncio.to_thread(
                    self.pve_db.craft_mythic,
                    inter.guild.id,
                    inter.author.id,
                    phap_bao_do,
                )
                char_state = await asyncio.to_thread(
                    self.pve_db.get_character_state, inter.guild.id, inter.author.id
                )
            except (EconomyError, ForgeError) as exc:
                await send_error(inter, str(exc))
                return

        item = res["item"]
        embed = format_item_detail_embed(
            item, school_id=char_state["school_id"], requester=inter.author
        )
        embed.title = f"Luyện Chế Thành Công — {embed.title}"
        await inter.response.send_message(embed=embed)

        await emit_log(
            self.bot,
            guild_id=inter.guild.id,
            category="economy",
            action="pve_mythic_craft",
            actor=inter.author,
            channel=inter.channel,
            title="Luyện Chế Thiên Đạo Pháp Bảo!",
            summary=f"{inter.author.display_name} đã hợp nhất 15 Mảnh Thiên Đạo để Luyện Chế {format_item_label(item)}!",
        )

    @pve.sub_command(
        name="caidat",
        description="Tùy chỉnh hiển thị, tự mặc đồ, tự dùng đồ Khiêu Chiến và tự Luyện Hóa",
    )
    async def caidat(
        self,
        inter: disnake.ApplicationCommandInteraction,
        hien_thi: str = commands.Param(
            default=None,
            choices={"Đầy đủ": "day_du", "Gọn gàng": "gon"},
            description="Kiểu hiển thị thông tin chiến đấu",
        ),
        tu_luyen_hoa: str = commands.Param(
            default=None,
            choices={
                "Tắt tự động": "none",
                "Tự Luyện Hóa ⬜ Phàm": "pham",
                "Tự Luyện Hóa ≤ 🟩 Lục": "luc",
                "Tự Luyện Hóa ≤ 🟦 Lam": "lam",
            },
            description="Tự động chuyển Pháp Bảo rơi ra ở phẩm thấp thành Linh Trần",
        ),
        tu_mac: str = commands.Param(
            default=None,
            choices={"Bật (tự mặc khi nhặt đồ mạnh hơn)": "on", "Tắt": "off"},
            description="Tự động trang bị Pháp Bảo mới nhặt được nếu làm tăng Chiến Lực",
        ),
        tu_dung_do: str = commands.Param(
            default=None,
            choices={
                "Bật (AI Khiêu Chiến tự dùng Đại Hoàn Đan)": "on",
                "Tắt (chỉ dùng Hồi Huyết Đan miễn phí)": "off",
            },
            description="Cho phép AI Tự động trong Khiêu Chiến tự dùng Đại Hoàn Đan khi nguy kịch",
        ),
    ):
        if not await ensure_pve_access(inter, check_jail=False):
            return
        settings = await asyncio.to_thread(
            self.pve_db.update_character_settings,
            inter.guild.id,
            inter.author.id,
            display_mode=hien_thi,
            auto_dismantle=tu_luyen_hoa,
            auto_equip=tu_mac,
            auto_use_items=tu_dung_do,
        )
        auto_map = {
            "none": "Tắt",
            "pham": "⬜ Phàm",
            "luc": "Từ 🟩 Lục trở xuống",
            "lam": "Từ 🟦 Lam trở xuống",
        }
        auto_eq_txt = (
            "Bật *(tự mặc nếu tăng Chiến Lực)*"
            if settings.get("auto_equip") == "on"
            else "Tắt"
        )
        auto_item_txt = (
            "Bật *(AI Khiêu Chiến tự dùng Đại Hoàn Đan khi nguy kịch)*"
            if settings.get("auto_use_items", "on") == "on"
            else "Tắt *(chỉ dùng Hồi Huyết Đan miễn phí)*"
        )
        await inter.response.send_message(
            embed=success_embed(
                "Cài Đặt Trấn Yêu Tháp",
                f"• Kiểu hiển thị: **{'Đầy đủ' if settings['display_mode'] == 'day_du' else 'Gọn'}**\n"
                f"• Tự động Luyện Hóa khi nhặt đồ: **{auto_map.get(settings['auto_dismantle'], 'Tắt')}** *(luôn giữ an toàn Set & Unique)*\n"
                f"• Tự động Mặc đồ mạnh hơn khi nhặt: **{auto_eq_txt}**\n"
                f"• AI Khiêu Chiến tự động dùng đồ: **{auto_item_txt}**.",
                requester=inter.author,
            ),
            ephemeral=True,
        )

    # --- Nhóm lệnh Quản trị /pve admin ---

    @pve.sub_command_group(
        name="admin",
        description="Công cụ quản trị Trấn Yêu Tháp dành cho Administrator",
    )
    async def admin_group(self, inter: disnake.ApplicationCommandInteraction):
        pass

    async def _ensure_admin(self, inter: disnake.ApplicationCommandInteraction) -> bool:
        if inter.guild is None:
            await send_error(inter, "Lệnh chỉ dùng trong server.")
            return False
        if (
            inter.author.id != config.OWNER_ID
            and not inter.author.guild_permissions.administrator
        ):
            await send_error(
                inter, "Bạn cần quyền **Administrator** để sử dụng lệnh quản trị PvE."
            )
            return False
        return True

    @admin_group.sub_command(
        name="setchannel",
        description="Đặt kênh triệu hồi Hung Thú Giáng Thế hằng ngày (Admin)",
    )
    async def admin_setchannel(
        self,
        inter: disnake.ApplicationCommandInteraction,
        channel: disnake.TextChannel = commands.Param(
            description="Kênh văn bản để triệu hồi Hung Thú hằng ngày"
        ),
    ):
        if not await self._ensure_admin(inter):
            return
        old_val, new_val = await asyncio.to_thread(
            config.set_nested, "PVE_CONFIG.raid_channel_id", channel.id
        )
        await inter.response.send_message(
            embed=success_embed(
                "Đã Cập Nhật Kênh Hung Thú",
                f"Kênh triệu hồi Hung Thú Giáng Thế: <#{new_val}> *(trước đó: `{old_val}`)*.",
                requester=inter.author,
            ),
            ephemeral=True,
        )
        await emit_log(
            self.bot,
            guild_id=inter.guild.id,
            category="config",
            action="pve_admin_setchannel",
            actor=inter.author,
            channel=inter.channel,
            title="Admin cập nhật kênh Hung Thú PvE",
            summary=f"{inter.author.display_name} đổi kênh Hung Thú (`PVE_CONFIG.raid_channel_id`) từ `{old_val}` -> `{new_val}`.",
            details={
                "key": "PVE_CONFIG.raid_channel_id",
                "before": old_val,
                "after": new_val,
            },
        )

    @admin_group.sub_command(
        name="spawnraid",
        description="Triệu hồi ngay lập tức một kỳ Hung Thú Giáng Thế (Admin)",
    )
    async def admin_spawnraid(self, inter: disnake.ApplicationCommandInteraction):
        if not await self._ensure_admin(inter):
            return
        # Defer trước để tránh quá hạn 3 giây (404 Unknown Interaction) khi gửi tin nhắn công khai lên kênh raid
        await inter.response.defer(ephemeral=True)
        ch_id = (
            int(config.get_nested("PVE_CONFIG.raid_channel_id", 0) or 0)
            or inter.channel.id
        )
        target_ch = inter.guild.get_channel(ch_id) or inter.channel
        try:
            spawned = await asyncio.to_thread(
                self.pve_db.spawn_daily_raid_if_needed,
                inter.guild.id,
                channel_id=target_ch.id,
                force=True,
            )
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return
        if spawned is None:
            await send_error(inter, "Không thể triệu hồi Hung Thú mới.")
            return

        raid_cog = self.bot.get_cog("PveRaid")
        if raid_cog is not None and hasattr(raid_cog, "announce_spawned_raid"):
            await raid_cog.announce_spawned_raid(inter.guild, target_ch, spawned["id"])

        await inter.followup.send(
            embed=success_embed(
                "Đã Triệu Hồi Hung Thú",
                f"Đã triệu hồi Hung Thú kỳ `#{spawned['id']}` (Cấp {spawned['level']}, `{spawned['max_hp']:,}` SL) tại <#{target_ch.id}>.",
                requester=inter.author,
            ),
            ephemeral=True,
        )
        await emit_log(
            self.bot,
            guild_id=inter.guild.id,
            category="economy",
            action="pve_admin_spawnraid",
            actor=inter.author,
            channel=target_ch,
            title="Admin triệu hồi Hung Thú thủ công",
            summary=f"{inter.author.display_name} đã triệu hồi Hung Thú kỳ #{spawned['id']} (`{spawned['boss_id']}`, Cấp {spawned['level']}, {spawned['max_hp']:,} SL) tại <#{target_ch.id}>.",
            details={
                "raid_id": spawned["id"],
                "boss_id": spawned["boss_id"],
                "level": spawned["level"],
                "max_hp": spawned["max_hp"],
                "channel_id": target_ch.id,
            },
        )

    @admin_group.sub_command(
        name="give",
        description="Cấp/trừ tài nguyên, SC, Tu Vi, tầng tháp, vật phẩm Shop PvE cho thành viên (Admin)",
    )
    async def admin_give(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member = commands.Param(
            description="Thành viên nhận tài nguyên"
        ),
        resource: str = commands.Param(
            choices=ADMIN_RESOURCE_CHOICES,
            description="Loại tài nguyên / chỉ số / vật phẩm PvE",
        ),
        amount: int = commands.Param(description="Số lượng cộng (hoặc số âm để trừ)"),
    ):
        if not await self._ensure_admin(inter):
            return
        try:
            st = await asyncio.to_thread(
                self.pve_db.admin_give_resource,
                inter.guild.id,
                member.id,
                resource,
                amount,
            )
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return
        res_label = ADMIN_RESOURCE_LABELS.get(resource, resource)
        val_after = st.get("value_after", st.get(resource, 0))
        val_txt = fmt_coins(val_after) if resource == "sc" else f"**{val_after:,}**"
        await inter.response.send_message(
            embed=success_embed(
                "Đã Điều Chỉnh Tài Nguyên PvE",
                f"Thành viên: {member.mention} • **{res_label}** (`{resource}`) thay đổi `{amount:+d}` → hiện có {val_txt}.",
                requester=inter.author,
            ),
            ephemeral=True,
        )
        await emit_log(
            self.bot,
            guild_id=inter.guild.id,
            category="economy",
            action="pve_admin_give",
            actor=inter.author,
            target=member,
            channel=inter.channel,
            title="Admin điều chỉnh tài nguyên PvE",
            summary=f"{inter.author.display_name} điều chỉnh `{resource}` ({amount:+d}) cho {member.display_name} → {val_after}.",
            details={"resource": resource, "amount": amount, "value_after": val_after},
        )

    @admin_group.sub_command(
        name="giveitem",
        description="Tạo & tặng Pháp Bảo tùy chỉnh (thường, Set hoặc Unique Cam/Đỏ) cho thành viên (Admin)",
    )
    async def admin_giveitem(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member = commands.Param(description="Thành viên nhận Pháp Bảo"),
        pham: str = commands.Param(
            default="cam",
            choices=ADMIN_RARITY_CHOICES,
            description="Phẩm màu (mặc định: Cam)",
        ),
        o: str = commands.Param(
            default=None,
            choices=SLOT_SELECT_CHOICES,
            description="Vị trí trang bị (bỏ trống = ngẫu nhiên)",
        ),
        ilv: int = commands.Param(
            default=None,
            ge=1,
            le=50,
            description="Cấp vật phẩm iLv 1–50 (mặc định: theo cấp thành viên)",
        ),
        cuong_hoa: int = commands.Param(
            default=0, ge=0, le=15, description="Cấp Cường Hóa ban đầu (+0 đến +15)"
        ),
        so_luong: int = commands.Param(
            default=1, ge=1, le=10, description="Số lượng món tạo (1–10)"
        ),
        unique: str = commands.Param(
            default=None,
            autocomplete=_ac_admin_uniques,
            description="Chọn Pháp Bảo Cam/Đỏ có tên cụ thể (Unique)",
        ),
        bo_set: str = commands.Param(
            default=None,
            choices=ADMIN_SET_CHOICES,
            description="Hoặc chọn Bộ Trang Phục (Set Tím)",
        ),
        loai_vu_khi: str = commands.Param(
            default=None,
            autocomplete=_ac_admin_weapon_types,
            description="Chỉ định loại Vũ Khí Chính / Vũ Khí Phụ cụ thể",
        ),
    ):
        if not await self._ensure_admin(inter):
            return
        try:
            items = await asyncio.to_thread(
                self.pve_db.admin_give_items,
                inter.guild.id,
                member.id,
                rarity=pham,
                slot=o,
                base_type=loai_vu_khi,
                ilv=ilv,
                enhance=cuong_hoa,
                count=so_luong,
                unique_id=unique,
                set_id=bo_set,
            )
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return

        gd = get_game_data()
        lines = [
            f"• {format_item_label(it, include_short_id=True)} — `{gd.slots[it['slot']]['name']}` • iLv **{it['ilv']}**"
            for it in items
        ]
        await inter.response.send_message(
            embed=success_embed(
                f"Đã Tặng {len(items)} Pháp Bảo",
                f"Người nhận: {member.mention}\n\n" + "\n".join(lines),
                requester=inter.author,
            ),
            ephemeral=True,
        )
        await emit_log(
            self.bot,
            guild_id=inter.guild.id,
            category="economy",
            action="pve_admin_giveitem",
            actor=inter.author,
            target=member,
            channel=inter.channel,
            title="Admin tặng Pháp Bảo PvE",
            summary=f"{inter.author.display_name} đã tặng {len(items)} Pháp Bảo cho {member.display_name}.",
            details={
                "count": len(items),
                "item_ids": [it["id"] for it in items],
                "rarity": pham,
                "unique_id": unique,
                "set_id": bo_set,
            },
        )

    @admin_group.sub_command(
        name="giveset",
        description="Tặng trọn bộ 4 mảnh Set Tím (Mũ, Quần Áo, Giày, Dây Chuyền) cho thành viên (Admin)",
    )
    async def admin_giveset(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member = commands.Param(description="Thành viên nhận bộ Set"),
        bo_set: str = commands.Param(
            choices=ADMIN_SET_CHOICES, description="Chọn Bộ Trang Phục (4 mảnh)"
        ),
        ilv: int = commands.Param(
            default=None,
            ge=1,
            le=50,
            description="iLv của bộ Set (mặc định: tầng boss của bộ)",
        ),
        cuong_hoa: int = commands.Param(
            default=0,
            ge=0,
            le=12,
            description="Cấp Cường Hóa cho cả 4 mảnh (+0 đến +12)",
        ),
    ):
        if not await self._ensure_admin(inter):
            return
        try:
            items = await asyncio.to_thread(
                self.pve_db.admin_give_set,
                inter.guild.id,
                member.id,
                bo_set,
                ilv=ilv,
                enhance=cuong_hoa,
            )
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return

        gd = get_game_data()
        set_name = gd.sets[bo_set]["name"]
        lines = [
            f"• {format_item_label(it, include_short_id=True)} — `{gd.slots[it['slot']]['name']}` • iLv **{it['ilv']}**"
            for it in items
        ]
        await inter.response.send_message(
            embed=success_embed(
                f"Đã Tặng Trọn Bộ {set_name}",
                f"Người nhận: {member.mention}\n\n" + "\n".join(lines),
                requester=inter.author,
            ),
            ephemeral=True,
        )
        await emit_log(
            self.bot,
            guild_id=inter.guild.id,
            category="economy",
            action="pve_admin_giveset",
            actor=inter.author,
            target=member,
            channel=inter.channel,
            title=f"Admin tặng trọn bộ Set {set_name}",
            summary=f"{inter.author.display_name} đã tặng trọn bộ 4 mảnh **{set_name}** cho {member.display_name}.",
            details={
                "set_id": bo_set,
                "ilv": items[0]["ilv"] if items else ilv,
                "enhance": cuong_hoa,
            },
        )

    @admin_group.sub_command(
        name="givechest",
        description="Trao 1–10 Bảo Rương Hung Thú vào Túi PvE (/pve tui) của thành viên (Admin)",
    )
    async def admin_givechest(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member = commands.Param(description="Thành viên nhận rương"),
        ruong: str = commands.Param(
            choices=ADMIN_CHEST_CHOICES, description="Loại Bảo Rương Hung Thú"
        ),
        so_luong: int = commands.Param(
            default=1, ge=1, le=10, description="Số lượng rương trao (1–10)"
        ),
        cap_ruong: int = commands.Param(
            default=None,
            ge=10,
            le=50,
            description="Cấp rương 10–50 (mặc định: theo cấp thành viên)",
        ),
    ):
        if not await self._ensure_admin(inter):
            return
        try:
            res = await asyncio.to_thread(
                self.pve_db.admin_give_raid_chests,
                inter.guild.id,
                member.id,
                ruong,
                count=so_luong,
                raid_level=cap_ruong,
            )
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return

        await inter.response.send_message(
            embed=success_embed(
                f"Đã Trao {res['count']}× {res['chest_name']}",
                f"Người nhận: {member.mention} *(Cấp rương {res['raid_level']})*\n"
                f"Bảo Rương đã được lưu vào **Túi PvE (`/pve tui`)** của người chơi để tự khai ấn.\n"
                f"Hiện đang sở hữu: **{res['total_of_type']}× {res['chest_name']}** *(tổng {res['total_chests']} rương chưa mở)*.",
                requester=inter.author,
            ),
            ephemeral=True,
        )
        await emit_log(
            self.bot,
            guild_id=inter.guild.id,
            category="economy",
            action="pve_admin_givechest",
            actor=inter.author,
            target=member,
            channel=inter.channel,
            title=f"Admin trao {res['count']}× {res['chest_name']}",
            summary=f"{inter.author.display_name} đã trao {res['count']}× **{res['chest_name']}** (Cấp {res['raid_level']}) vào Túi PvE của {member.display_name}.",
            details={
                "chest_id": ruong,
                "count": res["count"],
                "raid_level": res["raid_level"],
                "stored": True,
            },
        )

    @admin_group.sub_command(
        name="givetitle",
        description="Trao hoặc gỡ Danh Hiệu Trấn Yêu Tháp cho thành viên (Admin)",
    )
    async def admin_givetitle(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member = commands.Param(description="Thành viên áp dụng"),
        danh_hieu: str = commands.Param(
            choices=ADMIN_TITLE_CHOICES, description="Chọn danh hiệu PvE"
        ),
        thao_tac: str = commands.Param(
            default="grant",
            choices={"Trao danh hiệu": "grant", "Gỡ danh hiệu": "revoke"},
            description="Trao hoặc gỡ",
        ),
    ):
        if not await self._ensure_admin(inter):
            return
        tid, dur_raw = danh_hieu.split(":", 1)
        dur = int(dur_raw)
        try:
            await asyncio.to_thread(
                self.pve_db.admin_manage_title,
                inter.guild.id,
                member.id,
                tid,
                action=thao_tac,
                duration_sec=dur,
            )
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return

        label_map = {"do_long_gia": "Đồ Long Giả", "tram_yeu_gia": "Trảm Yêu Giả"}
        t_name = label_map.get(tid, tid)
        verb = "Đã trao" if thao_tac == "grant" else "Đã gỡ"
        dur_txt = (
            ""
            if thao_tac == "revoke"
            else (" *(vĩnh viễn)*" if dur == 0 else " *(24 giờ)*")
        )
        await inter.response.send_message(
            embed=success_embed(
                f"{verb} Danh Hiệu PvE",
                f"{verb} danh hiệu **「{t_name}」**{dur_txt} cho {member.mention}.",
                requester=inter.author,
            ),
            ephemeral=True,
        )
        await emit_log(
            self.bot,
            guild_id=inter.guild.id,
            category="economy",
            action="pve_admin_givetitle",
            actor=inter.author,
            target=member,
            channel=inter.channel,
            title=f"Admin {thao_tac} danh hiệu PvE",
            summary=f"{inter.author.display_name} {verb.lower()} danh hiệu 「{t_name}」 cho {member.display_name}.",
            details={"title_id": tid, "action": thao_tac, "duration_sec": dur},
        )

    @admin_group.sub_command(
        name="resetchar",
        description="Xóa và đặt lại dữ liệu nhân vật Trấn Yêu Tháp của thành viên (Admin)",
    )
    async def admin_resetchar(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member = commands.Param(
            description="Thành viên cần reset dữ liệu PvE"
        ),
    ):
        if not await self._ensure_admin(inter):
            return
        boss_cog = self.bot.get_cog("PveBoss")
        if boss_cog is not None and hasattr(boss_cog, "clear_user_active_view"):
            boss_cog.clear_user_active_view(inter.guild.id, member.id)
        abyss_cog = self.bot.get_cog("PveAbyss")
        if abyss_cog is not None and hasattr(abyss_cog, "clear_user_active_view"):
            abyss_cog.clear_user_active_view(inter.guild.id, member.id)
        await asyncio.to_thread(
            self.pve_db.admin_reset_character, inter.guild.id, member.id
        )
        await inter.response.send_message(
            embed=success_embed(
                "Đã Đặt Lại Nhân Vật PvE",
                f"Toàn bộ dữ liệu Trấn Yêu Tháp (Lưu Phái, Pháp Bảo, tầng tháp) của {member.mention} đã được đặt lại. *(Ví SC và Cảnh Giới Tu Vi giữ nguyên.)*",
                requester=inter.author,
            ),
            ephemeral=True,
        )
        await emit_log(
            self.bot,
            guild_id=inter.guild.id,
            category="economy",
            action="pve_admin_resetchar",
            level="warn",
            actor=inter.author,
            target=member,
            channel=inter.channel,
            title="Admin đặt lại dữ liệu nhân vật PvE",
            summary=f"{inter.author.display_name} đã xóa và đặt lại toàn bộ dữ liệu Trấn Yêu Tháp của {member.display_name} (`{member.id}`).",
            details={
                "target_id": str(member.id),
                "tables_cleared": [
                    "pve_items",
                    "pve_chests",
                    "pve_boss_sessions",
                    "pve_daily",
                    "pve_characters",
                ],
            },
        )

    @admin_group.sub_command(
        name="info", description="Xem hồ sơ chi tiết dữ liệu PvE của thành viên (Admin)"
    )
    async def admin_info(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member = commands.Param(description="Thành viên cần kiểm tra"),
    ):
        if not await self._ensure_admin(inter):
            return
        char_state = await asyncio.to_thread(
            self.pve_db.get_character_state, inter.guild.id, member.id
        )
        embed = build_character_profile_embed(
            member, char_state, detailed=True, requester=inter.author
        )
        await inter.response.send_message(embed=embed, ephemeral=True)


def setup(bot: commands.Bot):
    bot.add_cog(PveMisc(bot))
