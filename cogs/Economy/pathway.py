"""Mundane Jobs (/job), Secret Beyonder Pathways (/pathway), ID Pawn/Steal (/borrow_id, /steal_id, /redeem_id),
and admin configuration commands (/pathway_config, /id_config)."""

from __future__ import annotations

import asyncio
from collections import Counter

import disnake
from disnake.ext import commands

import config
from utils.economy_db import (
    CooldownError,
    EconomyError,
    InsufficientFundsError,
    fmt_coins,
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
    format_duration,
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

ID_CONFIG_KEYS = {
    "pawn_pct": "CCCD_CONFIG.pawn_pct",
    "redeem_pct": "CCCD_CONFIG.redeem_pct",
    "due_seconds": "CCCD_CONFIG.due_seconds",
    "steal_success_chance": "CCCD_CONFIG.steal_success_chance",
    "steal_cooldown_sec": "CCCD_CONFIG.steal_cooldown_sec",
    "min_payout": "CCCD_CONFIG.min_payout",
}


def _coerce_config_value(full_path: str, raw: str):
    schema = config.CONFIG_SCHEMA.get(full_path, {})
    kind = schema.get("type")
    if kind == "int":
        return int(raw.strip())
    if kind == "float":
        return float(raw.strip())
    return raw.strip()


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
                style=disnake.ButtonStyle.success if jid == current_job_id else disnake.ButtonStyle.secondary,
                row=idx // 4,
            )
            btn.callback = self._make_cb(jid)
            self.add_item(btn)

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.user_id:
            await interaction.response.send_message("Chỉ người gọi lệnh mới có thể chọn nghề.", ephemeral=True)
            return False
        return True

    def _make_cb(self, job_id: str):
        async def _cb(interaction: disnake.MessageInteraction):
            try:
                await asyncio.to_thread(self.db.set_mundane_job, self.guild_id, self.user_id, job_id)
            except EconomyError as exc:
                await interaction.response.send_message(embed=warning_embed("Lỗi chọn nghề", str(exc)), ephemeral=True)
                return
            jdef = JOBS[job_id]
            for item in self.children:
                item.disabled = True
            embed = success_embed(
                "Đã nhận công việc mới",
                f"Bạn hiện đang làm nghề **{jdef.name}**.\n*{jdef.description}*\n\nHãy dùng `/work` để bắt đầu đi làm.",
                requester=interaction.author,
            )
            await interaction.response.edit_message(embed=embed, view=self)

        return _cb


class PotionSelectView(disnake.ui.View):
    """Private buttons to drink a stashed potion (awaken or switch Pathway)."""

    def __init__(self, db, guild_id: int, user_id: int, pathway_ids: list[str], *, mode: str):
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
            label = f"{pdef.potion_item_name} (x{qty})"[:80]
            btn = disnake.ui.Button(
                label=label,
                style=disnake.ButtonStyle.primary,
                row=idx // 3,
            )
            btn.callback = self._make_cb(pid)
            self.add_item(btn)

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.user_id:
            await interaction.response.send_message("Chỉ chủ nhân kho Ma Dược mới có thể thao tác.", ephemeral=True)
            return False
        return True

    def _make_cb(self, pathway_id: str):
        async def _cb(interaction: disnake.MessageInteraction):
            try:
                if self.mode == "awaken":
                    res = await asyncio.to_thread(self.db.drink_stashed_potion, self.guild_id, self.user_id, pathway_id)
                else:
                    res = await asyncio.to_thread(self.db.switch_pathway_with_item, self.guild_id, self.user_id, pathway_id)
            except EconomyError as exc:
                await interaction.response.send_message(embed=warning_embed("Không thể thực hiện", str(exc)), ephemeral=True)
                return

            for item in self.children:
                item.disabled = True

            prof = res["profile"]
            s_info = prof["seq_info"]
            pdef = get_pathway_def(s_info["pathway_id"])
            if self.mode == "awaken":
                embed = success_embed(
                    "Thức tỉnh thành Phi Phàm Nhân",
                    (
                        f"Bạn đã uống **{pdef.potion_item_name}** và bước vào **{pdef.name}**.\n\n"
                        f"- **Danh Sách hiện tại:** {s_info['sequence_label']} — **{s_info['sequence_name']}** (*{s_info['tier_label']}*)\n"
                        f"- **Thưởng `/work`:** `+{s_info['work_bonus_pct']}%`\n"
                        f"- Thông tin **Phi Phàm Nhân** đã xuất hiện trong `/balance`."
                    ),
                    requester=interaction.author,
                )
            else:
                embed = success_embed(
                    "Chuyển đổi Con Đường thành công",
                    (
                        f"Bạn đã dùng **1x Thuốc Chuyển Đổi Con Đường** và chuyển sang **{pdef.name}**.\n\n"
                        f"- **Giữ nguyên cấp:** {s_info['sequence_label']} — **{s_info['sequence_name']}** (*{s_info['tier_label']}*)\n"
                        f"- **Thưởng `/work`:** `+{s_info['work_bonus_pct']}%`"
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
            await interaction.response.send_message("Chỉ chủ nhân lệnh mới có thể bấm.", ephemeral=True)
            return False
        return True

    @disnake.ui.button(label="Uống Ma Dược Đột Phá", style=disnake.ButtonStyle.danger)
    async def confirm_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        try:
            res = await asyncio.to_thread(
                self.db.advance_pathway,
                self.guild_id,
                self.user_id,
                lose_control_penalty=self.lose_control_penalty,
            )
        except EconomyError as exc:
            await interaction.response.send_message(embed=warning_embed("Không thể đột phá", str(exc)), ephemeral=True)
            return

        for item in self.children:
            item.disabled = True

        prof = res["profile"]
        s_info = prof["seq_info"]
        pdef = get_pathway_def(res["pathway_id"])
        if res["success"]:
            embed = success_embed(
                "Đột phá Danh Sách thành công",
                (
                    f"Bạn đã vượt qua tiếng thì thầm điên loạn (tỉ lệ `{res['chance_pct']:.1f}%`) và tấn thăng.\n\n"
                    f"- **Con Đường:** **{pdef.name}**\n"
                    f"- **Danh Sách mới:** {s_info['sequence_label']} — **{s_info['sequence_name']}** (*{s_info['tier_label']}*)\n"
                    f"- **Thưởng `/work` mới:** `+{s_info['work_bonus_pct']}%`"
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
    async def cancel_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(
            embed=info_embed("Đã hủy đột phá", "Bạn quyết định chờ tiêu hóa thêm cho an toàn.", requester=interaction.author),
            view=self,
        )


class IdBorrowConfirmView(disnake.ui.View):
    """Interactive consent buttons for /borrow_id (only target owner can accept/decline)."""

    def __init__(self, db, guild_id: int, borrower: disnake.abc.User, owner: disnake.abc.User, cccd_cfg: dict):
        super().__init__(timeout=60)
        self.db = db
        self.guild_id = guild_id
        self.borrower = borrower
        self.owner = owner
        self.cccd_cfg = cccd_cfg

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.owner.id:
            await interaction.response.send_message(
                f"Chỉ {self.owner.mention} mới có quyền đồng ý hoặc từ chối cho mượn CCCD.",
                ephemeral=True,
            )
            return False
        return True

    @disnake.ui.button(label="Đồng ý cho mượn CCCD", style=disnake.ButtonStyle.success)
    async def accept_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        rate_pct = int(self.cccd_cfg.get("pawn_pct", 10))
        redeem_pct = int(self.cccd_cfg.get("redeem_pct", 120))
        due_seconds = int(self.cccd_cfg.get("due_seconds", 7200))
        try:
            res = await asyncio.to_thread(
                self.db.pawn_cccd,
                self.guild_id,
                self.borrower.id,
                self.owner.id,
                rate_pct=rate_pct,
                redeem_pct=redeem_pct,
                due_seconds=due_seconds,
                min_payout=int(self.cccd_cfg.get("min_payout", 10)),
            )
        except EconomyError as exc:
            for item in self.children:
                item.disabled = True
            await interaction.response.edit_message(
                embed=warning_embed("Không thể cắm CCCD", str(exc), requester=interaction.author),
                view=self,
            )
            return

        for item in self.children:
            item.disabled = True
        embed = success_embed(
            "Đã cắm CCCD với nhà cái",
            (
                f"{self.owner.mention} đã đồng ý cho {self.borrower.mention} mượn CCCD đi cắm nhà cái.\n\n"
                f"- {self.borrower.mention} nhận ngay **+{fmt_coins(res['borrowed_amount'])}** *({rate_pct}% tổng tài sản ví + bank)*.\n"
                f"- {self.owner.mention} phải dùng `/redeem_id` chuộc lại với giá **{fmt_coins(res['redeem_total'])}** *({redeem_pct}%)* "
                f"trước <t:{res['due_ts']}:R>.\n"
                f"- Quá hạn **{format_duration(due_seconds)}** chưa trả sẽ bị **Anh Thơ Nụ siết nợ** tự động thu họ mỗi khi có tiền."
            ),
            requester=interaction.author,
        )
        await interaction.response.edit_message(embed=embed, view=self)

    @disnake.ui.button(label="Từ chối", style=disnake.ButtonStyle.danger)
    async def decline_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        for item in self.children:
            item.disabled = True
        embed = warning_embed(
            "Đã từ chối cho mượn CCCD",
            f"{self.owner.mention} đã từ chối yêu cầu mượn CCCD của {self.borrower.mention}.",
            requester=interaction.author,
        )
        await interaction.response.edit_message(embed=embed, view=self)


class PathwayAndIdCommands(commands.Cog):
    """Mundane Jobs, Secret Beyonder Pathways, ID Pawn/Steal, and runtime config commands."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.db = get_economy_db()

    async def _ensure_enabled(self, inter: disnake.ApplicationCommandInteraction) -> bool:
        if inter.guild is None:
            await send_error(inter, "Lệnh này chỉ sử dụng trong server.")
            return False
        if not config.is_feature_enabled("economy", True):
            await send_error(inter, "Hệ thống Economy hiện đang tắt trên server này.")
            return False
        return True

    # ------------------------------------------------------------------
    # /job choose (100% mundane, keeps Pathways secret)
    # ------------------------------------------------------------------
    @commands.slash_command(name="job", description="Manage your /work job")
    async def job_group(self, inter: disnake.ApplicationCommandInteraction):
        pass

    @job_group.sub_command(name="choose", description="Choose a job for /work")
    async def job_choose(self, inter: disnake.ApplicationCommandInteraction):
        if not await self._ensure_enabled(inter):
            return
        prof = await asyncio.to_thread(self.db.get_pathway_profile, inter.guild.id, inter.author.id)
        cur_job = get_job_def(prof["job_id"])
        lines = []
        for jid in JOB_ORDER:
            jdef = JOBS[jid]
            mark = " *(đang làm)*" if prof["job_id"] == jid else ""
            lines.append(f"- **{jdef.name}**{mark} — {jdef.description}")

        embed = make_embed(
            title="Danh sách Nghề Nghiệp",
            description=(
                f"Nghề hiện tại: **{cur_job.name}**\n\n" if cur_job else "Bạn chưa chọn nghề nào.\n\n"
            )
            + "\n".join(lines)
            + "\n\n*Tất cả các nghề có mức lương cơ bản như nhau — chọn nghề bạn thích bên dưới.*",
            color=Theme.PRIMARY,
            requester=inter.author,
        )
        view = JobChooseView(self.db, inter.guild.id, inter.author.id, prof["job_id"])
        await inter.response.send_message(embed=embed, view=view, ephemeral=True)

    # ------------------------------------------------------------------
    # /pathway (ephemeral / private)
    # ------------------------------------------------------------------
    @commands.slash_command(name="pathway", description="Private Beyonder Pathway dossier and progression")
    async def pathway_group(self, inter: disnake.ApplicationCommandInteraction):
        pass

    @pathway_group.sub_command(name="profile", description="View your private Pathway profile, potion stash, and digestion")
    async def pathway_profile(self, inter: disnake.ApplicationCommandInteraction):
        if not await self._ensure_enabled(inter):
            return
        pathway_cfg = config.get_setting("PATHWAY_CONFIG", {}) or {}
        pity_max = int(pathway_cfg.get("potion_pity_works", POTION_PITY_WORKS))
        prof = await asyncio.to_thread(self.db.get_pathway_profile, inter.guild.id, inter.author.id)
        s_info = prof["seq_info"]
        cur_job = get_job_def(prof["job_id"])

        stash_counts = Counter(prof["stash"])
        if stash_counts:
            stash_lines = []
            for pid, qty in stash_counts.items():
                pdef = get_pathway_def(pid)
                if pdef:
                    stash_lines.append(f"- **{pdef.potion_item_name}** (`{pdef.name}`) x**{qty}**")
            stash_txt = "\n".join(stash_lines)
        else:
            stash_txt = "*Trống — hãy đi `/work` để tìm kiếm.*"

        embed = make_embed(
            title="Hồ Sơ Riêng Tư — Thế Giới Phi Phàm",
            description=(
                f"Nghề hiện tại: **{cur_job.name}**\n"
                if cur_job
                else "Nghề hiện tại: *Chưa chọn (`/job choose`)*\n"
            )
            + f"Tổng số lần `/work`: **{prof['works_completed']:,}** • Bảo hiểm Ma Dược: **`{prof['potion_pity']}/{pity_max}`**",
            color=Theme.VOICE,
            requester=inter.author,
        )

        if s_info["is_beyonder"]:
            pdef = get_pathway_def(s_info["pathway_id"])
            embed.add_field(
                name="Con Đường & Danh Sách",
                value=(
                    f"**{pdef.name}**\n"
                    f"**{s_info['sequence_label']}** — **{s_info['sequence_name']}**\n"
                    f"Cấp bậc: *{s_info['tier_label']}* • Thưởng `/work`: **`+{s_info['work_bonus_pct']}%`**"
                ),
                inline=False,
            )
            if s_info["next_sequence"] is not None:
                bt_chance = compute_breakthrough_chance(s_info["next_sequence"], prof["digestion"])
                embed.add_field(
                    name="Tiến độ tiêu hóa & Đột phá",
                    value=(
                        f"Tiêu hóa: `{make_digestion_bar(prof['digestion'])}`\n"
                        f"Nguyên liệu ({pdef.characteristic_name}): **{prof['materials']}/{s_info['materials_for_next']}**\n"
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

    @pathway_group.sub_command(name="awaken", description="Drink a stashed potion to awaken as Sequence 9")
    async def pathway_awaken(self, inter: disnake.ApplicationCommandInteraction):
        if not await self._ensure_enabled(inter):
            return
        prof = await asyncio.to_thread(self.db.get_pathway_profile, inter.guild.id, inter.author.id)
        if prof["seq_info"]["is_beyonder"]:
            await inter.response.send_message(
                embed=warning_embed(
                    "Bạn đã là Phi Phàm Nhân",
                    "Để đổi sang Con Đường khác trong kho, hãy mua **Thuốc Chuyển Đổi Con Đường (5,000)** ở `/shop` và dùng `/pathway switch`.",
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
        view = PotionSelectView(self.db, inter.guild.id, inter.author.id, prof["stash"], mode="awaken")
        await inter.response.send_message(embed=embed, view=view, ephemeral=True)

    @pathway_group.sub_command(name="advance", description="Attempt breakthrough to the next Sequence")
    async def pathway_advance(self, inter: disnake.ApplicationCommandInteraction):
        if not await self._ensure_enabled(inter):
            return
        pathway_cfg = config.get_setting("PATHWAY_CONFIG", {}) or {}
        lose_penalty = int(pathway_cfg.get("lose_control_digestion_penalty", 20))
        prof = await asyncio.to_thread(self.db.get_pathway_profile, inter.guild.id, inter.author.id)
        s_info = prof["seq_info"]
        if not s_info["is_beyonder"]:
            await inter.response.send_message(
                embed=warning_embed("Chưa thức tỉnh", "Bạn chưa uống Ma Dược nào. Hãy dùng `/pathway awaken` trước.", requester=inter.author),
                ephemeral=True,
            )
            return
        if s_info["next_sequence"] is None:
            await inter.response.send_message(
                embed=success_embed("Đã đạt Chân Thần", "Bạn đã ở **Danh Sách 0 — Chân Thần**, không thể đột phá cao hơn nữa.", requester=inter.author),
                ephemeral=True,
            )
            return

        pdef = get_pathway_def(s_info["pathway_id"])
        needed = s_info["materials_for_next"]
        if prof["materials"] < needed:
            await inter.response.send_message(
                embed=warning_embed(
                    "Chưa đủ nguyên liệu đột phá",
                    f"Cần **{needed}** `{pdef.characteristic_name}` để đột phá lên **Danh Sách {s_info['next_sequence']}** "
                    f"(bạn đang có **{prof['materials']}**). Hãy tiếp tục `/work` để thu thập.",
                    requester=inter.author,
                ),
                ephemeral=True,
            )
            return

        chance_pct = compute_breakthrough_chance(s_info["next_sequence"], prof["digestion"])
        warn_line = (
            "\n*Độ tiêu hóa chưa đạt 100% — tỉ lệ thành công đang bị giảm và có nguy cơ Mất Kiểm Soát.*"
            if prof["digestion"] < 100
            else "\n*Đã tiêu hóa 100% — đạt tỉ lệ đột phá tối đa của bậc này.*"
        )
        embed = make_embed(
            title=f"Nghi thức Đột Phá -> Danh Sách {s_info['next_sequence']}",
            description=(
                f"- **Con Đường:** **{pdef.name}**\n"
                f"- **Hiện tại:** {s_info['sequence_label']} — **{s_info['sequence_name']}**\n"
                f"- **Độ tiêu hóa:** `{make_digestion_bar(prof['digestion'])}`\n"
                f"- **Nguyên liệu tiêu hao:** `{needed}x {pdef.characteristic_name}`\n"
                f"- **Tỉ lệ thành công:** **`{chance_pct:.1f}%`** *(tối đa `{s_info['max_breakthrough_pct']}%`)*"
                f"{warn_line}"
            ),
            color=Theme.WARNING,
            requester=inter.author,
        )
        view = AdvanceConfirmView(self.db, inter.guild.id, inter.author.id, lose_control_penalty=lose_penalty)
        await inter.response.send_message(embed=embed, view=view, ephemeral=True)

    @pathway_group.sub_command(name="switch", description="Switch to another stashed Pathway using the 5,000 shop item")
    async def pathway_switch(self, inter: disnake.ApplicationCommandInteraction):
        if not await self._ensure_enabled(inter):
            return
        prof = await asyncio.to_thread(self.db.get_pathway_profile, inter.guild.id, inter.author.id)
        s_info = prof["seq_info"]
        if not s_info["is_beyonder"]:
            await inter.response.send_message(
                embed=warning_embed("Chưa cần đổi Con Đường", "Bạn chưa uống Ma Dược nào — hãy dùng `/pathway awaken` miễn phí.", requester=inter.author),
                ephemeral=True,
            )
            return

        other_potions = [pid for pid in prof["stash"] if pid != s_info["pathway_id"]]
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
                "Chọn Con Đường mới trong kho bên dưới để chuyển đổi (tiêu hao **1x Thuốc Chuyển Đổi Con Đường** mua giá `5,000` ở `/shop`, "
                "**giữ nguyên cấp Danh Sách hiện tại**):"
            ),
            color=Theme.VOICE,
            requester=inter.author,
        )
        view = PotionSelectView(self.db, inter.guild.id, inter.author.id, other_potions, mode="switch")
        await inter.response.send_message(embed=embed, view=view, ephemeral=True)

    # ------------------------------------------------------------------
    # ID Pawn / Steal / Redeem (/borrow_id, /steal_id, /redeem_id)
    # ------------------------------------------------------------------
    @commands.slash_command(name="borrow_id", description="Ask to borrow a member's ID to pawn for 10% of their total wealth")
    async def borrow_id(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member = commands.Param(description="Member whose ID you want to borrow"),
    ):
        if not await self._ensure_enabled(inter):
            return
        if member.bot or member.id == inter.author.id:
            await send_error(inter, "Không thể mượn CCCD của bot hoặc của chính bạn.")
            return

        cccd_cfg = config.get_setting("CCCD_CONFIG", {}) or {}
        existing = await asyncio.to_thread(self.db.get_cccd_loan, inter.guild.id, member.id)
        if existing is not None:
            await send_error(inter, f"CCCD của {member.mention} hiện đang bị cắm ở nhà cái rồi.")
            return

        target_w = await asyncio.to_thread(self.db.get_wallet, inter.guild.id, member.id)
        rate_pct = int(cccd_cfg.get("pawn_pct", 10))
        redeem_pct = int(cccd_cfg.get("redeem_pct", 120))
        due_seconds = int(cccd_cfg.get("due_seconds", 7200))
        min_payout = int(cccd_cfg.get("min_payout", 10))
        est_payout = int(round(target_w["net_worth"] * (rate_pct / 100.0)))
        if est_payout < min_payout:
            await send_error(
                inter,
                f"Tài sản của {member.mention} quá thấp ({rate_pct}% chỉ được `{est_payout:,}`, cần tối thiểu `{min_payout:,}`).",
            )
            return
        est_redeem = max(est_payout + 1, int(round(est_payout * (redeem_pct / 100.0))))

        embed = make_embed(
            title="Yêu cầu mượn CCCD đi cắm nhà cái",
            description=(
                f"{inter.author.mention} đang hỏi mượn **CCCD** của {member.mention}.\n\n"
                f"- Nếu đồng ý, {inter.author.mention} sẽ nhận ngay **{fmt_coins(est_payout)}** *({rate_pct}% tổng tài sản ví + bank)*.\n"
                f"- {member.mention} sẽ phải chuộc lại với giá **{fmt_coins(est_redeem)}** *({redeem_pct}%)* trong vòng **{format_duration(due_seconds)}**.\n"
                f"- Quá hạn chưa chuộc sẽ bị **Anh Thơ Nụ siết nợ** thu họ mỗi khi có tiền."
            ),
            color=Theme.WARNING,
            requester=inter.author,
        )
        view = IdBorrowConfirmView(self.db, inter.guild.id, inter.author, member, cccd_cfg)
        await inter.response.send_message(content=member.mention, embed=embed, view=view)

    @commands.slash_command(name="steal_id", description="Attempt to steal a member's ID and pawn it")
    async def steal_id(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member = commands.Param(description="Target member to steal ID from"),
    ):
        if not await self._ensure_enabled(inter):
            return
        if member.bot or member.id == inter.author.id:
            await send_error(inter, "Không thể trộm CCCD của bot hoặc của chính bạn.")
            return

        cccd_cfg = config.get_setting("CCCD_CONFIG", {}) or {}
        rate_pct = int(cccd_cfg.get("pawn_pct", 10))
        redeem_pct = int(cccd_cfg.get("redeem_pct", 120))
        due_seconds = int(cccd_cfg.get("due_seconds", 7200))
        try:
            res = await asyncio.to_thread(
                self.db.attempt_steal_cccd,
                inter.guild.id,
                inter.author.id,
                member.id,
                success_chance=float(cccd_cfg.get("steal_success_chance", 0.30)),
                cooldown_sec=int(cccd_cfg.get("steal_cooldown_sec", 7200)),
                rate_pct=rate_pct,
                redeem_pct=redeem_pct,
                due_seconds=due_seconds,
                min_payout=int(cccd_cfg.get("min_payout", 10)),
            )
        except CooldownError as exc:
            await inter.response.send_message(
                embed=warning_embed(
                    "Đang hồi chiêu /steal_id",
                    f"Bạn vừa đi trộm CCCD gần đây. Hãy thử lại sau **{format_duration(exc.remaining_seconds)}**.",
                    requester=inter.author,
                ),
                ephemeral=True,
            )
            return
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return

        if res.get("blocked_by_shield"):
            embed = warning_embed(
                "Bị Bảo Vệ CCCD chặn đứng",
                f"{inter.author.mention} định lén trộm CCCD của {member.mention}, nhưng vật phẩm **Bảo Vệ CCCD** đã tự động kích hoạt chặn đứng pha trộm.",
                requester=inter.author,
            )
            await inter.response.send_message(content=member.mention, embed=embed)
            return

        if not res.get("success"):
            embed = warning_embed(
                "Trộm CCCD thất bại",
                f"{inter.author.mention} lén thò tay vào ví của {member.mention} nhưng bị phát hiện. Thử lại <t:{res['next_steal_ts']}:R>.",
                requester=inter.author,
            )
            await inter.response.send_message(embed=embed)
            return

        embed = success_embed(
            "Trộm CCCD và cắm nhà cái thành công",
            (
                f"{inter.author.mention} đã trộm trót lọt CCCD của {member.mention} và đem cắm nhà cái.\n\n"
                f"- {inter.author.mention} nhận **+{fmt_coins(res['borrowed_amount'])}** *({rate_pct}% tổng tài sản ví + bank)*.\n"
                f"- {member.mention} phải dùng `/redeem_id` trả **{fmt_coins(res['redeem_total'])}** *({redeem_pct}%)* trước <t:{res['due_ts']}:R>.\n"
                f"- Quá hạn **{format_duration(due_seconds)}** chưa chuộc sẽ bị **Anh Thơ Nụ siết nợ** tự động thu họ mỗi khi có tiền."
            ),
            requester=inter.author,
        )
        await inter.response.send_message(content=member.mention, embed=embed)

    @commands.slash_command(name="redeem_id", description="Redeem your pawned ID and clear Anh Tho Nu debt")
    async def redeem_id(self, inter: disnake.ApplicationCommandInteraction):
        if not await self._ensure_enabled(inter):
            return
        try:
            res = await asyncio.to_thread(self.db.redeem_cccd, inter.guild.id, inter.author.id)
        except InsufficientFundsError as exc:
            await send_error(
                inter,
                f"Tổng tiền ví + ngân hàng của bạn chưa đủ để chuộc CCCD (cần **{fmt_coins(exc.required)}**, hiện có **{fmt_coins(exc.available)}**).",
            )
            return
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return

        embed = success_embed(
            "Đã chuộc lại CCCD thành công",
            (
                f"Bạn đã thanh toán đủ **{fmt_coins(res['paid'])}** "
                f"*(Ví: `{fmt_coins(res['from_wallet'])}` • Ngân hàng: `{fmt_coins(res['from_bank'])}`)* và lấy lại CCCD an toàn.\n"
                f"Anh Thơ Nụ đã rút quân khỏi nhà bạn."
            ),
            requester=inter.author,
        )
        embed.add_field(name="Ví còn lại", value=f"**{fmt_coins(res['balance'])}**", inline=True)
        embed.add_field(name="Ngân hàng còn lại", value=f"**{fmt_coins(res['bank'])}**", inline=True)
        await inter.response.send_message(embed=embed)

    # ------------------------------------------------------------------
    # Admin Config Commands (/pathway_config, /id_config)
    # ------------------------------------------------------------------
    @commands.slash_command(
        name="pathway_config",
        description="View or update Pathway runtime settings (Admin)",
        default_member_permissions=disnake.Permissions(manage_guild=True),
    )
    async def pathway_config(
        self,
        inter: disnake.ApplicationCommandInteraction,
        setting: str = commands.Param(
            default=None,
            choices=list(PATHWAY_CONFIG_KEYS.keys()),
            description="Setting key to update (leave empty to view all)",
        ),
        value: str = commands.Param(default=None, description="New numeric value"),
    ):
        if inter.guild is None:
            await send_error(inter, "Lệnh này chỉ sử dụng trong server.")
            return
        if setting is None or value is None:
            cfg = config.get_setting("PATHWAY_CONFIG", {}) or {}
            lines = [f"- `{k}`: **{cfg.get(k)}**" for k in PATHWAY_CONFIG_KEYS]
            embed = info_embed("Cấu hình Pathway hiện tại", "\n".join(lines), requester=inter.author)
            await inter.response.send_message(embed=embed, ephemeral=True)
            return

        full_path = PATHWAY_CONFIG_KEYS[setting]
        try:
            coerced = _coerce_config_value(full_path, value)
            await asyncio.to_thread(config.update_config_patch, {full_path: coerced})
        except (ValueError, TypeError) as exc:
            await send_error(inter, f"Giá trị không hợp lệ cho `{setting}`: {exc}")
            return

        embed = success_embed(
            "Đã cập nhật cấu hình Pathway",
            f"`{full_path}` = **{config.get_nested(full_path)}** *(đồng bộ ngay với Dashboard `/admin`)*.",
            requester=inter.author,
        )
        await inter.response.send_message(embed=embed, ephemeral=True)

    @commands.slash_command(
        name="id_config",
        description="View or update ID Pawn/Steal runtime settings (Admin)",
        default_member_permissions=disnake.Permissions(manage_guild=True),
    )
    async def id_config(
        self,
        inter: disnake.ApplicationCommandInteraction,
        setting: str = commands.Param(
            default=None,
            choices=list(ID_CONFIG_KEYS.keys()),
            description="Setting key to update (leave empty to view all)",
        ),
        value: str = commands.Param(default=None, description="New numeric value"),
    ):
        if inter.guild is None:
            await send_error(inter, "Lệnh này chỉ sử dụng trong server.")
            return
        if setting is None or value is None:
            cfg = config.get_setting("CCCD_CONFIG", {}) or {}
            lines = [f"- `{k}`: **{cfg.get(k)}**" for k in ID_CONFIG_KEYS]
            embed = info_embed("Cấu hình ID Pawn / Steal hiện tại", "\n".join(lines), requester=inter.author)
            await inter.response.send_message(embed=embed, ephemeral=True)
            return

        full_path = ID_CONFIG_KEYS[setting]
        try:
            coerced = _coerce_config_value(full_path, value)
            await asyncio.to_thread(config.update_config_patch, {full_path: coerced})
        except (ValueError, TypeError) as exc:
            await send_error(inter, f"Giá trị không hợp lệ cho `{setting}`: {exc}")
            return

        embed = success_embed(
            "Đã cập nhật cấu hình ID Pawn / Steal",
            f"`{full_path}` = **{config.get_nested(full_path)}** *(đồng bộ ngay với Dashboard `/admin`)*.",
            requester=inter.author,
        )
        await inter.response.send_message(embed=embed, ephemeral=True)


def setup(bot: commands.Bot):
    bot.add_cog(PathwayAndIdCommands(bot))
