"""Mundane Jobs & Secret Beyonder Pathways (/pathway job|profile|awaken|advance|switch|config)."""

from __future__ import annotations

import asyncio
from collections import Counter

import disnake
from disnake.ext import commands

import config
from utils.economy_db import (
    EconomyError,
    get_economy_db,
)
from utils.pathway_data import (
    JOB_ORDER,
    JOBS,
    POTION_PITY_WORKS,
    compute_breakthrough_chance,
    get_job_def,
    get_pathway_def,
    make_digestion_bar,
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

PATHWAY_CONFIG_KEYS = {
    "lotm_drop_chance": "PATHWAY_CONFIG.lotm_drop_chance",
    "special_drop_chance": "PATHWAY_CONFIG.special_drop_chance",
    "affinity_drop_bonus": "PATHWAY_CONFIG.affinity_drop_bonus",
    "beyonder_lotm_drop_chance": "PATHWAY_CONFIG.beyonder_lotm_drop_chance",
    "beyonder_special_drop_chance": "PATHWAY_CONFIG.beyonder_special_drop_chance",
    "beyonder_affinity_bonus": "PATHWAY_CONFIG.beyonder_affinity_bonus",
    "potion_pity_works": "PATHWAY_CONFIG.potion_pity_works",
    "digestion_chance": "PATHWAY_CONFIG.digestion_chance",
    "digestion_gain_min": "PATHWAY_CONFIG.digestion_gain_min",
    "digestion_gain_max": "PATHWAY_CONFIG.digestion_gain_max",
    "material_drop_chance": "PATHWAY_CONFIG.material_drop_chance",
    "material_pity_works": "PATHWAY_CONFIG.material_pity_works",
    "lose_control_digestion_penalty": "PATHWAY_CONFIG.lose_control_digestion_penalty",
}


class JobChooseView(disnake.ui.View):
    """Interactive buttons for choosing 1 of the 7 mundane jobs (emoji-free, no secret spoilers)."""

    def __init__(self, db, guild_id: int, user_id: int, current_job_id: str | None):
        super().__init__(timeout=120)
        self.db = db
        self.guild_id = guild_id
        self.user_id = user_id
        for idx, jid in enumerate(JOB_ORDER):
            jdef = JOBS[jid]
            btn = disnake.ui.Button(
                label=jdef.name,
                style=disnake.ButtonStyle.success
                if jid == current_job_id
                else disnake.ButtonStyle.secondary,
                row=idx // 4,
            )
            btn.callback = self._make_cb(jid)
            self.add_item(btn)

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.user_id:
            await interaction.response.send_message(
                "Chỉ người gọi lệnh mới có thể chọn nghề.", ephemeral=True
            )
            return False
        return True

    def _make_cb(self, job_id: str):
        async def _cb(interaction: disnake.MessageInteraction):
            try:
                await asyncio.to_thread(
                    self.db.set_mundane_job, self.guild_id, self.user_id, job_id
                )
            except EconomyError as exc:
                await interaction.response.send_message(
                    embed=warning_embed("Lỗi chọn nghề", str(exc)), ephemeral=True
                )
                return
            jdef = JOBS[job_id]
            disable_all_buttons(self)
            embed = success_embed(
                "Đã nhận công việc mới",
                f"Bạn hiện đang làm nghề **{jdef.name}**.\n*{jdef.description}*\n\nHãy dùng `/work` để bắt đầu đi làm.",
                requester=interaction.author,
            )
            await interaction.response.edit_message(embed=embed, view=self)

        return _cb


class PotionSelectView(disnake.ui.View):
    """Private buttons to drink a stashed potion (awaken or switch Pathway)."""

    def __init__(
        self, db, guild_id: int, user_id: int, pathway_ids: list[str], *, mode: str
    ):
        super().__init__(timeout=120)
        self.db = db
        self.guild_id = guild_id
        self.user_id = user_id
        self.mode = mode  # "awaken" | "switch"
        counts = Counter(pathway_ids)
        for idx, (pid, qty) in enumerate(counts.items()):
            pdef = get_pathway_def(pid)
            if pdef is None:
                continue
            label = (
                pdef.name if mode == "switch" else f"{pdef.potion_item_name} (x{qty})"
            )[:80]
            btn = disnake.ui.Button(
                label=label,
                style=disnake.ButtonStyle.primary,
                row=idx // 3,
            )
            btn.callback = self._make_cb(pid)
            self.add_item(btn)

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.user_id:
            await interaction.response.send_message(
                "Chỉ chủ nhân kho Ma Dược mới có thể thao tác.", ephemeral=True
            )
            return False
        return True

    def _make_cb(self, pathway_id: str):
        async def _cb(interaction: disnake.MessageInteraction):
            try:
                if self.mode == "awaken":
                    res = await asyncio.to_thread(
                        self.db.drink_stashed_potion,
                        self.guild_id,
                        self.user_id,
                        pathway_id,
                    )
                else:
                    res = await asyncio.to_thread(
                        self.db.switch_pathway_with_item,
                        self.guild_id,
                        self.user_id,
                        pathway_id,
                    )
            except EconomyError as exc:
                await interaction.response.send_message(
                    embed=warning_embed("Không thể thực hiện", str(exc)), ephemeral=True
                )
                return

            disable_all_buttons(self)

            prof = res["profile"]
            s_info = prof["seq_info"]
            pdef = get_pathway_def(s_info["pathway_id"])
            pdef_name = pdef.name if pdef is not None else str(s_info["pathway_id"])
            potion_name = (
                pdef.potion_item_name if pdef is not None else str(s_info["pathway_id"])
            )
            if self.mode == "awaken":
                embed = success_embed(
                    "Thức tỉnh thành Phi Phàm Nhân",
                    (
                        f"Bạn đã uống **{potion_name}** và bước vào **{pdef_name}**.\n\n"
                        f"- **Danh Sách hiện tại:** {s_info['sequence_label']} — **{s_info['sequence_name']}** (*{s_info['tier_label']}*)\n"
                        f"- **{s_info['effect_label']}:** `+{s_info['effect_pct']}%`\n"
                        f"- Thông tin **Phi Phàm Nhân** đã xuất hiện trong `/balance`."
                    ),
                    requester=interaction.author,
                )
            else:
                embed = success_embed(
                    "Chuyển đổi Con Đường thành công",
                    (
                        f"Bạn đã chuyển sang **{pdef_name}**.\n\n"
                        f"- **Danh Sách:** {s_info['sequence_label']} — **{s_info['sequence_name']}** (*{s_info['tier_label']}*)\n"
                        f"- **{s_info['effect_label']}:** `+{s_info['effect_pct']}%`"
                    ),
                    requester=interaction.author,
                )
            await interaction.response.edit_message(embed=embed, view=self)

        return _cb


class AdvanceConfirmView(disnake.ui.View):
    """Private confirmation view before attempting Sequence breakthrough."""

    def __init__(self, db, guild_id: int, user_id: int, *, lose_control_penalty: int):
        super().__init__(timeout=60)
        self.db = db
        self.guild_id = guild_id
        self.user_id = user_id
        self.lose_control_penalty = lose_control_penalty

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.user_id:
            await interaction.response.send_message(
                "Chỉ chủ nhân lệnh mới có thể bấm.", ephemeral=True
            )
            return False
        return True

    @disnake.ui.button(label="Uống Ma Dược Đột Phá", style=disnake.ButtonStyle.danger)
    async def confirm_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        try:
            res = await asyncio.to_thread(
                self.db.advance_pathway,
                self.guild_id,
                self.user_id,
                lose_control_penalty=self.lose_control_penalty,
            )
        except EconomyError as exc:
            await interaction.response.send_message(
                embed=warning_embed("Không thể đột phá", str(exc)), ephemeral=True
            )
            return

        disable_all_buttons(self)

        prof = res["profile"]
        s_info = prof["seq_info"]
        pdef = get_pathway_def(res["pathway_id"])
        pdef_name = pdef.name if pdef is not None else str(res["pathway_id"])
        if res["success"]:
            embed = success_embed(
                "Đột phá Danh Sách thành công",
                (
                    f"Bạn đã vượt qua tiếng thì thầm điên loạn (tỉ lệ `{res['chance_pct']:.1f}%`) và tấn thăng.\n\n"
                    f"- **Con Đường:** **{pdef_name}**\n"
                    f"- **Danh Sách mới:** {s_info['sequence_label']} — **{s_info['sequence_name']}** (*{s_info['tier_label']}*)\n"
                    f"- **{s_info['effect_label']}:** `+{s_info['effect_pct']}%`"
                ),
                requester=interaction.author,
            )
        else:
            embed = warning_embed(
                "Mất Kiểm Soát — Đột phá thất bại",
                (
                    f"Tiếng thì thầm quá dữ dội khiến nghi thức thất bại (tỉ lệ `{res['chance_pct']:.1f}%`).\n\n"
                    f"- Bạn giữ nguyên **{s_info['sequence_label']} — {s_info['sequence_name']}**\n"
                    f"- Hao tổn **1** nguyên liệu và giảm **{self.lose_control_penalty}%** độ tiêu hóa (còn `{prof['digestion']}%`).\n"
                    f"- Hãy tiếp tục `/work` để tiêu hóa đủ 100% trước khi thử lại."
                ),
                requester=interaction.author,
            )
        await interaction.response.edit_message(embed=embed, view=self)

    @disnake.ui.button(label="Hủy", style=disnake.ButtonStyle.secondary)
    async def cancel_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        disable_all_buttons(self)
        await interaction.response.edit_message(
            embed=info_embed(
                "Đã hủy đột phá",
                "Bạn quyết định chờ tiêu hóa thêm cho an toàn.",
                requester=interaction.author,
            ),
            view=self,
        )


class PathwayCommands(commands.Cog):
    """Mundane Jobs, Secret Beyonder Pathways, and Pathway runtime config commands."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.db = get_economy_db()

    async def _ensure_enabled(
        self, inter: disnake.ApplicationCommandInteraction
    ) -> bool:
        if inter.guild is None:
            await send_error(inter, "Lệnh này chỉ sử dụng trong server.")
            return False
        if not config.is_feature_enabled("economy", True):
            await send_error(inter, "Hệ thống Economy hiện đang tắt trên server này.")
            return False
        ch_err = config.check_economy_channel_access(getattr(inter, "channel", None))
        if ch_err:
            await send_error(inter, ch_err, title="Kênh bị giới hạn lệnh Economy")
            return False
        return True

    # ------------------------------------------------------------------
    # /pathway (single top-level command group: job, profile, awaken, advance, switch, config)
    # ------------------------------------------------------------------
    @commands.slash_command(
        name="pathway",
        description="Quản lý nghề nghiệp /work và hồ sơ Con Đường Phi Phàm",
    )
    async def pathway_group(self, inter: disnake.ApplicationCommandInteraction):
        pass

    @pathway_group.sub_command(
        name="job", description="Chọn nghề nghiệp cho lệnh /work"
    )
    async def pathway_job(self, inter: disnake.ApplicationCommandInteraction):
        if not await self._ensure_enabled(inter) or inter.guild is None:
            return
        prof = await asyncio.to_thread(
            self.db.get_pathway_profile, inter.guild.id, inter.author.id
        )
        cur_job = get_job_def(prof["job_id"])
        lines = []
        for jid in JOB_ORDER:
            jdef = JOBS[jid]
            mark = " *(đang làm)*" if prof["job_id"] == jid else ""
            lines.append(f"- **{jdef.name}**{mark} — {jdef.description}")

        embed = make_embed(
            title="Danh sách Nghề Nghiệp",
            description=(
                f"Nghề hiện tại: **{cur_job.name}**\n\n"
                if cur_job
                else "Bạn chưa chọn nghề nào.\n\n"
            )
            + "\n".join(lines)
            + "\n\n*Tất cả các nghề có mức lương cơ bản như nhau — chọn nghề bạn thích bên dưới.*",
            color=Theme.PRIMARY,
            requester=inter.author,
        )
        view = JobChooseView(self.db, inter.guild.id, inter.author.id, prof["job_id"])
        await inter.response.send_message(embed=embed, view=view, ephemeral=True)

    @pathway_group.sub_command(
        name="profile",
        description="Xem hồ sơ Phi Phàm, kho Ma Dược và tiến độ tiêu hóa (riêng tư)",
    )
    async def pathway_profile(self, inter: disnake.ApplicationCommandInteraction):
        if not await self._ensure_enabled(inter) or inter.guild is None:
            return
        pathway_cfg = config.get_setting("PATHWAY_CONFIG", {}) or {}
        pity_max = int(pathway_cfg.get("potion_pity_works", POTION_PITY_WORKS))
        prof = await asyncio.to_thread(
            self.db.get_pathway_profile, inter.guild.id, inter.author.id
        )
        s_info = prof["seq_info"]
        cur_job = get_job_def(prof["job_id"])

        stash_counts = Counter(prof["stash"])
        if stash_counts:
            stash_lines = []
            for pid, qty in stash_counts.items():
                pdef = get_pathway_def(pid)
                if pdef:
                    stash_lines.append(
                        f"- **{pdef.potion_item_name}** (`{pdef.name}`) x**{qty}**"
                    )
            stash_txt = "\n".join(stash_lines)
        else:
            stash_txt = "*Trống — hãy đi `/work` để tìm kiếm.*"

        embed = make_embed(
            title="Hồ Sơ Riêng Tư — Thế Giới Phi Phàm",
            description=(
                f"Nghề hiện tại: **{cur_job.name}**\n"
                if cur_job
                else "Nghề hiện tại: *Chưa chọn (`/pathway job`)*\n"
            )
            + f"Tổng số lần `/work`: **{prof['works_completed']:,}** • Bảo hiểm Ma Dược: **`{prof['potion_pity']}/{pity_max}`**",
            color=Theme.VOICE,
            requester=inter.author,
        )

        if s_info["is_beyonder"]:
            pdef = get_pathway_def(s_info["pathway_id"])
            pdef_name = pdef.name if pdef is not None else str(s_info["pathway_id"])
            char_name = (
                pdef.characteristic_name if pdef is not None else "Đặc Tính Phi Phàm"
            )
            embed.add_field(
                name="Con Đường & Danh Sách",
                value=(
                    f"**{pdef_name}**\n"
                    f"**{s_info['sequence_label']}** — **{s_info['sequence_name']}**\n"
                    f"Cấp bậc: *{s_info['tier_label']}* • {s_info['effect_label']}: **`+{s_info['effect_pct']}%`**"
                ),
                inline=False,
            )
            if s_info["next_sequence"] is not None:
                bt_chance = compute_breakthrough_chance(
                    s_info["next_sequence"], prof["digestion"]
                )
                embed.add_field(
                    name="Tiến độ tiêu hóa & Đột phá",
                    value=(
                        f"Tiêu hóa: `{make_digestion_bar(prof['digestion'])}`\n"
                        f"Nguyên liệu ({char_name}): **{prof['materials']}/{s_info['materials_for_next']}**\n"
                        f"Tỉ lệ đột phá Danh Sách {s_info['next_sequence']} hiện tại: **`{bt_chance:.1f}%`** "
                        f"*(tối đa `{s_info['max_breakthrough_pct']}%` khi tiêu hóa 100%)*"
                    ),
                    inline=False,
                )
            else:
                embed.add_field(
                    name="Đỉnh cao tối thượng",
                    value="Bạn đã đạt **Danh Sách 0 — Chân Thần**.",
                    inline=False,
                )
        else:
            embed.add_field(
                name="Trạng thái",
                value="**Người Thường** *(chưa uống Ma Dược — dùng `/pathway awaken` nếu đã có Ma Dược trong kho)*",
                inline=False,
            )

        embed.add_field(name="Kho Ma Dược đang cất", value=stash_txt, inline=False)
        await inter.response.send_message(embed=embed, ephemeral=True)

    @pathway_group.sub_command(
        name="awaken",
        description="Uống 1 Ma Dược đã cất trong kho để thức tỉnh thành Phi Phàm Nhân",
    )
    async def pathway_awaken(self, inter: disnake.ApplicationCommandInteraction):
        if not await self._ensure_enabled(inter) or inter.guild is None:
            return
        prof = await asyncio.to_thread(
            self.db.get_pathway_profile, inter.guild.id, inter.author.id
        )
        if prof["seq_info"]["is_beyonder"]:
            await inter.response.send_message(
                embed=warning_embed(
                    "Bạn đã là Phi Phàm Nhân",
                    "Để đổi sang Con Đường khác trong kho, hãy mua **Thuốc Chuyển Đổi Con Đường (15,000)** ở `/shop` và dùng `/pathway switch`.",
                    requester=inter.author,
                ),
                ephemeral=True,
            )
            return
        if not prof["stash"]:
            await inter.response.send_message(
                embed=warning_embed(
                    "Kho Ma Dược trống",
                    "Bạn chưa nhặt được Ma Dược nào. Hãy tiếp tục `/work` để tìm kiếm.",
                    requester=inter.author,
                ),
                ephemeral=True,
            )
            return

        embed = make_embed(
            title="Chọn Ma Dược để uống",
            description="Chọn 1 Ma Dược bạn đã cất trong kho bên dưới để chính thức bước vào **Danh Sách 9**:",
            color=Theme.VOICE,
            requester=inter.author,
        )
        view = PotionSelectView(
            self.db, inter.guild.id, inter.author.id, prof["stash"], mode="awaken"
        )
        await inter.response.send_message(embed=embed, view=view, ephemeral=True)

    @pathway_group.sub_command(
        name="advance", description="Đột phá lên Danh Sách tiếp theo"
    )
    async def pathway_advance(self, inter: disnake.ApplicationCommandInteraction):
        if not await self._ensure_enabled(inter) or inter.guild is None:
            return
        pathway_cfg = config.get_setting("PATHWAY_CONFIG", {}) or {}
        lose_penalty = int(pathway_cfg.get("lose_control_digestion_penalty", 20))
        prof = await asyncio.to_thread(
            self.db.get_pathway_profile, inter.guild.id, inter.author.id
        )
        s_info = prof["seq_info"]
        if not s_info["is_beyonder"]:
            await inter.response.send_message(
                embed=warning_embed(
                    "Chưa thức tỉnh",
                    "Bạn chưa uống Ma Dược nào. Hãy dùng `/pathway awaken` trước.",
                    requester=inter.author,
                ),
                ephemeral=True,
            )
            return
        if s_info["next_sequence"] is None:
            await inter.response.send_message(
                embed=success_embed(
                    "Đã đạt Chân Thần",
                    "Bạn đã ở **Danh Sách 0 — Chân Thần**, không thể đột phá cao hơn nữa.",
                    requester=inter.author,
                ),
                ephemeral=True,
            )
            return

        pdef = get_pathway_def(s_info["pathway_id"])
        pdef_name = pdef.name if pdef is not None else str(s_info["pathway_id"])
        char_name = (
            pdef.characteristic_name if pdef is not None else "Đặc Tính Phi Phàm"
        )
        needed = s_info["materials_for_next"]
        if prof["materials"] < needed:
            await inter.response.send_message(
                embed=warning_embed(
                    "Chưa đủ nguyên liệu đột phá",
                    f"Cần **{needed}** `{char_name}` để đột phá lên **Danh Sách {s_info['next_sequence']}** "
                    f"(bạn đang có **{prof['materials']}**). Hãy tiếp tục `/work` để thu thập.",
                    requester=inter.author,
                ),
                ephemeral=True,
            )
            return

        chance_pct = compute_breakthrough_chance(
            s_info["next_sequence"], prof["digestion"]
        )
        warn_line = (
            "\n*Độ tiêu hóa chưa đạt 100% — tỉ lệ thành công đang bị giảm và có nguy cơ Mất Kiểm Soát.*"
            if prof["digestion"] < 100
            else "\n*Đã tiêu hóa 100% — đạt tỉ lệ đột phá tối đa của bậc này.*"
        )
        embed = make_embed(
            title=f"Nghi thức Đột Phá -> Danh Sách {s_info['next_sequence']}",
            description=(
                f"- **Con Đường:** **{pdef_name}**\n"
                f"- **Hiện tại:** {s_info['sequence_label']} — **{s_info['sequence_name']}**\n"
                f"- **Độ tiêu hóa:** `{make_digestion_bar(prof['digestion'])}`\n"
                f"- **Nguyên liệu tiêu hao:** `{needed}x {char_name}`\n"
                f"- **Tỉ lệ thành công:** **`{chance_pct:.1f}%`** *(tối đa `{s_info['max_breakthrough_pct']}%`)*"
                f"{warn_line}"
            ),
            color=Theme.WARNING,
            requester=inter.author,
        )
        view = AdvanceConfirmView(
            self.db, inter.guild.id, inter.author.id, lose_control_penalty=lose_penalty
        )
        await inter.response.send_message(embed=embed, view=view, ephemeral=True)

    @pathway_group.sub_command(
        name="switch",
        description="Dùng Thuốc Chuyển Đổi Con Đường (15,000 ở /shop) để đổi sang Con Đường khác",
    )
    async def pathway_switch(self, inter: disnake.ApplicationCommandInteraction):
        if not await self._ensure_enabled(inter) or inter.guild is None:
            return
        prof = await asyncio.to_thread(
            self.db.get_pathway_profile, inter.guild.id, inter.author.id
        )
        s_info = prof["seq_info"]
        if not s_info["is_beyonder"]:
            await inter.response.send_message(
                embed=warning_embed(
                    "Chưa cần đổi Con Đường",
                    "Bạn chưa uống Ma Dược nào — hãy dùng `/pathway awaken` miễn phí.",
                    requester=inter.author,
                ),
                ephemeral=True,
            )
            return

        other_potions = [
            pid
            for pid in dict.fromkeys([*prof["stash"], *prof["unlocked"]])
            if pid != s_info["pathway_id"]
        ]
        if not other_potions:
            await inter.response.send_message(
                embed=warning_embed(
                    "Chưa có Con Đường khác trong kho",
                    "Bạn chưa nhặt được Ma Dược của Con Đường khác. Hãy tiếp tục `/work` để tìm.",
                    requester=inter.author,
                ),
                ephemeral=True,
            )
            return

        embed = make_embed(
            title="Chuyển Đổi Con Đường",
            description=(
                f"Con Đường hiện tại: **{s_info['pathway_name']}** (**{s_info['sequence_label']}**)\n\n"
                "Mở đường mới ở DS9 cần Ma Dược và Thuốc Chuyển Đổi (15.000). "
                "Quay lại đường đã mở giữ tiến độ, phí 3.000 (miễn phí khi đủ 7 DS0).\n"
                + "\n".join(
                    f"• {pid} — DS{seq}" for pid, seq in prof["unlocked"].items()
                )
            ),
            color=Theme.VOICE,
            requester=inter.author,
        )
        view = PotionSelectView(
            self.db, inter.guild.id, inter.author.id, other_potions, mode="switch"
        )
        await inter.response.send_message(embed=embed, view=view, ephemeral=True)

    @pathway_group.sub_command(
        name="config",
        description="Xem hoặc chỉnh cấu hình tỉ lệ rơi Ma Dược, tiêu hóa & bảo hiểm Pathway (Admin)",
    )
    @commands.has_permissions(manage_guild=True)
    async def pathway_config(
        self,
        inter: disnake.ApplicationCommandInteraction,
        setting: str = commands.Param(
            default=None,
            choices=list(PATHWAY_CONFIG_KEYS.keys()),
            description="Thông số muốn thay đổi (bỏ trống để xem toàn bộ)",
        ),
        value: str = commands.Param(default=None, description="Giá trị mới muốn đặt"),
    ):
        if inter.guild is None:
            await send_error(inter, "Lệnh này chỉ sử dụng trong server.")
            return
        if setting is None or value is None:
            cfg = config.get_setting("PATHWAY_CONFIG", {}) or {}
            lines = [f"- `{k}`: **{cfg.get(k)}**" for k in PATHWAY_CONFIG_KEYS]
            embed = info_embed(
                "Cấu hình Pathway hiện tại", "\n".join(lines), requester=inter.author
            )
            await inter.response.send_message(embed=embed, ephemeral=True)
            return

        full_path = PATHWAY_CONFIG_KEYS[setting]
        try:
            await asyncio.to_thread(
                config.update_config_patch, {full_path: value.strip()}
            )
        except (ValueError, TypeError) as exc:
            await send_error(inter, f"Giá trị không hợp lệ cho `{setting}`: {exc}")
            return

        embed = success_embed(
            "Đã cập nhật cấu hình Pathway",
            f"`{full_path}` = **{config.get_nested(full_path)}** *(đồng bộ ngay với Dashboard `/admin`)*.",
            requester=inter.author,
        )
        await inter.response.send_message(embed=embed, ephemeral=True)

    @pathway_config.error
    async def pathway_config_error(
        self, inter: disnake.ApplicationCommandInteraction, error
    ):
        if isinstance(error, commands.MissingPermissions):
            await send_error(
                inter,
                "Bạn cần quyền `Manage Server` để dùng lệnh này.",
                title="Thiếu quyền hạn",
            )
        else:
            await send_error(inter, f"Đã xảy ra lỗi: `{error}`")


def setup(bot: commands.Bot):
    bot.add_cog(PathwayCommands(bot))
