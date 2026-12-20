"""ORV Story / Fable system slash commands (/story profile|equip|title|codex|config)."""

from __future__ import annotations

import asyncio
from typing import Any

import disnake
from disnake.ext import commands

import config
from utils.audit_logger import emit_log
from utils.economy_db import EconomyError, fmt_coins, get_economy_db
from utils.story_pet_data import (
    STORY_DEFS,
    STORY_GRADE_META,
    STORY_ORDER,
    format_story_grade_cond,
    format_story_grade_effect,
)
from utils.ui import (
    Theme,
    info_embed,
    make_embed,
    send_error,
    success_embed,
)

STORY_CONFIG_KEYS: dict[str, str] = {
    "daily_probability_limit": "STORY_CONFIG.daily_probability_limit",
    "min_casino_bet": "STORY_CONFIG.min_casino_bet",
    "sub_scenario_chance": "STORY_CONFIG.sub_scenario_chance",
    "bribe_reward_sc": "STORY_CONFIG.bribe_reward_sc",
    "constellation_req_count": "STORY_CONFIG.constellation_req_count",
    "work_cd_cap_pct": "STORY_CONFIG.work_cd_cap_pct",
    "lie_eater_window_games": "STORY_CONFIG.lie_eater_window_games",
    "lie_eater_min_mult": "STORY_CONFIG.lie_eater_min_mult",
    "sage_eye_prob_cost": "STORY_CONFIG.sage_eye_prob_cost",
    "lie_eater_prob_cost": "STORY_CONFIG.lie_eater_prob_cost",
    "supreme_skill_prob_cost": "STORY_CONFIG.supreme_skill_prob_cost",
    "effect_scale_pct": "STORY_CONFIG.effect_scale_pct",
    "dao_heart_streak_g1": "STORY_CONFIG.dao_heart_streak_g1",
    "dao_heart_streak_g2": "STORY_CONFIG.dao_heart_streak_g2",
    "dao_heart_streak_g3": "STORY_CONFIG.dao_heart_streak_g3",
    "dao_heart_streak_g4": "STORY_CONFIG.dao_heart_streak_g4",
}

SLOT_CHOICES: dict[str, str] = {
    "Ô Khắc Ấn 1 (Mọi cấp)": "slot_1",
    "Ô Khắc Ấn 2 (Mọi cấp)": "slot_2",
    "Ô Khổng Lồ (Chòm Sao — Cấp Khổng Lồ)": "slot_giant",
}


def _cfg_val(cfg: dict[str, Any] | None, key: str, default: Any) -> Any:
    if not cfg:
        return default
    raw = cfg.get(key)
    return default if raw is None else raw


class StoryCodexView(disnake.ui.View):
    """Interactive Select Menu to inspect all 8 ORV Stories and their grade milestones."""

    def __init__(self, author_id: int):
        super().__init__(timeout=180.0)
        self.author_id = author_id
        self.message: disnake.Message | None = None

        options = [
            disnake.SelectOption(
                label="Tổng quan 8 Câu Chuyện",
                value="__overview__",
                description="Xem danh sách 8 Câu Chuyện và cơ chế Điểm Xác Suất & Chòm Sao",
                default=True,
            )
        ]
        for sid in STORY_ORDER:
            sdef = STORY_DEFS[sid]
            max_tag = STORY_GRADE_META[sdef.max_grade]["name"]
            options.append(
                disnake.SelectOption(
                    label=sdef.name[:100],
                    value=sdef.id,
                    description=f"Tối đa: {max_tag}",
                )
            )
        self.select = disnake.ui.StringSelect(
            placeholder="Chọn một Câu Chuyện để xem điều kiện mở khóa & hiệu ứng...",
            options=options,
            min_values=1,
            max_values=1,
        )
        self.select.callback = self._on_select
        self.add_item(self.select)

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.author_id:
            await interaction.response.send_message("Hãy tự gọi `/story codex` để tra cứu riêng.", ephemeral=True)
            return False
        return True

    @staticmethod
    def build_overview_embed(requester: disnake.abc.User) -> disnake.Embed:
        story_cfg = config.get_setting("STORY_CONFIG", {}) or {}
        prob_lim = int(_cfg_val(story_cfg, "daily_probability_limit", 100))
        min_bet = int(_cfg_val(story_cfg, "min_casino_bet", 500))
        req_cnt = int(_cfg_val(story_cfg, "constellation_req_count", 5))
        cd_cap = int(_cfg_val(story_cfg, "work_cd_cap_pct", 45))

        lines: list[str] = []
        for sid in STORY_ORDER:
            sdef = STORY_DEFS[sid]
            g_tags = " -> ".join(STORY_GRADE_META[g]["tag"] for g in sorted(sdef.grades.keys()))
            lines.append(f"- **{sdef.name}** (`{sdef.id}`): {g_tags}")

        return make_embed(
            title="Sổ Tay Kênh Tinh Lưu — Hệ Thống Câu Chuyện (ORV)",
            description=(
                "Mỗi kỳ tích kịch tính bạn lập nên trên server sẽ được **Kênh Tinh Lưu** kết tinh thành **Câu Chuyện** "
                "mang lại hệ số nhân độc lập và cơ chế riêng.\n\n"
                f"- **Ô Khắc Ấn:** Tối đa **2 Ô Chính** (+ **1 Ô Khổng Lồ** khi tốt nghiệp **Chòm Sao** với `{req_cnt}` Câu Chuyện bậc Huyền Thoại trở lên).\n"
                f"- **Điểm Xác Suất Casino:** **`{prob_lim}` điểm/ngày** (hồi đầy lúc `00:00 GMT+7`, cược tối thiểu **`{fmt_coins(min_bet)}`** để tích lũy kỳ tích Casino).\n"
                f"- **Trần giảm hồi `/work`:** tối đa **`-{cd_cap}%`**.\n\n"
                "**Danh sách 8 Câu Chuyện:**\n" + "\n".join(lines)
            ),
            color=Theme.PRIMARY,
            requester=requester,
        )

    @staticmethod
    def build_story_embed(story_id: str, requester: disnake.abc.User) -> disnake.Embed:
        story_cfg = config.get_setting("STORY_CONFIG", {}) or {}
        sdef = STORY_DEFS[story_id]
        max_color = STORY_GRADE_META[sdef.max_grade]["color"]
        embed = make_embed(
            title=f"Câu Chuyện: {sdef.name}",
            description=f"*{sdef.lore_quote}*\nMã định danh: `{sdef.id}`",
            color=max_color,
            requester=requester,
        )
        for g in sorted(sdef.grades.keys()):
            g_meta = STORY_GRADE_META[g]
            g_info = sdef.grades[g]
            embed.add_field(
                name=f"{g_meta['tag']} {g_info['title']}",
                value=(
                    f"- **Điều kiện:** {format_story_grade_cond(story_id, g, story_cfg)}\n"
                    f"- **Hiệu ứng:** {format_story_grade_effect(story_id, g, story_cfg)}"
                ),
                inline=False,
            )
        return embed

    async def _on_select(self, interaction: disnake.MessageInteraction) -> None:
        chosen = self.select.values[0]
        for opt in self.select.options:
            opt.default = opt.value == chosen
        if chosen == "__overview__":
            embed = self.build_overview_embed(interaction.author)
        else:
            embed = self.build_story_embed(chosen, interaction.author)
        await interaction.response.edit_message(embed=embed, view=self)

    async def on_timeout(self) -> None:
        self.select.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except (disnake.Forbidden, disnake.HTTPException):
                pass


class StoryCommands(commands.Cog):
    """ORV Story & Constellation commands (/story)."""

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
        if not config.is_feature_enabled("stories", True):
            await send_error(inter, "Hệ thống Câu Chuyện (`/story`) hiện đang tạm tắt trong cấu hình server.")
            return False
        ch_err = config.check_economy_channel_access(getattr(inter, "channel", None))
        if ch_err:
            await send_error(inter, ch_err, title="Kênh bị giới hạn lệnh Economy")
            return False
        return True

    async def _autocomplete_user_stories(
        self,
        inter: disnake.ApplicationCommandInteraction,
        user_input: str,
    ) -> dict[str, str]:
        q = (user_input or "").strip().lower()
        choices: dict[str, str] = {"Tháo Câu Chuyện khỏi ô này (clear)": "clear"}
        if inter.guild is None:
            return choices
        prof = await asyncio.to_thread(self.db.get_story_profile, inter.guild.id, inter.author.id)
        for item in prof["owned_stories"]:
            label = f"{item['grade_tag']} {item['name']} — {item['title']}"[:95]
            if not q or q in label.lower() or q in item["story_id"]:
                choices[label] = item["story_id"]
        return dict(list(choices.items())[:25])

    @commands.slash_command(name="story", description="Hệ thống Câu Chuyện & Chòm Sao (Toàn Trí Độc Giả)")
    async def story_group(self, inter: disnake.ApplicationCommandInteraction):
        pass

    @story_group.sub_command(name="profile", description="Xem hồ sơ Câu Chuyện, Chòm Sao, Ô Khắc Ấn và Điểm Xác Suất")
    async def story_profile(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member = commands.Param(default=None, description="Thành viên muốn xem (bỏ trống = chính bạn)"),
    ):
        if not await self._ensure_enabled(inter):
            return
        target = member or inter.author
        if target.bot:
            await send_error(inter, "Bot không sở hữu Câu Chuyện.")
            return

        prof = await asyncio.to_thread(self.db.get_story_profile, inter.guild.id, target.id)
        if prof["is_constellation"]:
            c_name = prof["constellation_title"] or "Chòm Sao Chưa Đặt Chân Danh (dùng /story title)"
            rank_line = f"Bậc hiện tại: **Chòm Sao** — **[{c_name}]**"
        else:
            rank_line = (
                f"Bậc hiện tại: **Hóa Thân** *(Tiến độ Chòm Sao: **`{prof['legendary_plus_count']}/{prof['constellation_req']}`** "
                f"Câu Chuyện bậc Huyền Thoại trở lên)*"
            )

        embed = make_embed(
            title=f"Biên Niên Sử Kênh Tinh Lưu — {target.display_name}",
            description=(
                f"{rank_line}\n"
                f"Điểm Xác Suất hôm nay: **`{prof['prob_remaining']}/{prof['prob_limit']}`** khả dụng "
                f"*(đã tiêu hao `{prof['prob_used']}`)*"
            ),
            color=Theme.GOLD if prof["is_constellation"] else Theme.PRIMARY,
            author=target,
            thumbnail=target.display_avatar.url,
            requester=inter.author,
        )

        def _fmt_slot(sid: str | None, *, locked_giant: bool = False) -> str:
            if locked_giant:
                return "*[Khóa — Cần tốt nghiệp Chòm Sao]*"
            if not sid:
                return "*(Trống — dùng `/story equip`)*"
            info = prof["owned_map"].get(sid)
            if not info:
                return "*(Trống)*"
            return f"{info['grade_tag']} **{info['name']}** (*{info['title']}*)\n↳ {info['effect_desc']}"

        slot_lines = [
            f"**Ô 1:** {_fmt_slot(prof['slot_1'])}",
            f"**Ô 2:** {_fmt_slot(prof['slot_2'])}",
            f"**Ô Khổng Lồ:** {_fmt_slot(prof['slot_giant'], locked_giant=not prof['is_constellation'])}",
        ]
        embed.add_field(name="Câu Chuyện Đang Khắc Ấn", value="\n".join(slot_lines), inline=False)

        if prof["owned_stories"]:
            owned_lines = [
                f"- {s['grade_tag']} **{s['name']}** — *{s['title']}* (`{s['story_id']}`)"
                for s in prof["owned_stories"]
            ]
            embed.add_field(
                name=f"Kho Câu Chuyện Đã Khai Sinh ({len(prof['owned_stories'])}/{len(STORY_ORDER)})",
                value="\n".join(owned_lines),
                inline=False,
            )
        else:
            embed.add_field(
                name=f"Kho Câu Chuyện Đã Khai Sinh (0/{len(STORY_ORDER)})",
                value="*Chưa có Câu Chuyện nào. Dùng `/story codex` để xem các kỳ tích khai sinh Câu Chuyện!*",
                inline=False,
            )

        story_cfg = config.get_setting("STORY_CONFIG", {}) or {}
        min_mult = float(_cfg_val(story_cfg, "lie_eater_min_mult", 1.9))
        embed.add_field(
            name="Dấu Ấn Hành Trình",
            value=(
                f"- Nghề đã phá Kịch Bản Phụ `/work`: **`{len(prof['rebel_jobs'])}/7`**\n"
                f"- Cửa sổ Casino chuẩn (`>= x{min_mult:.2f}`): **`{prof['casino_qual_total']}/{prof['casino_qual_window_limit']}`** ván "
                f"(Thắng: **`{prof['casino_qual_wr']:.1f}%`**)\n"
                f"- Chuỗi Natural Blackjack hiện tại: **`{prof['bj_nat_streak']}`** • Phản đòn trộm/cướp: **`{prof['rob_defenses_count']}`**"
            ),
            inline=False,
        )
        await inter.response.send_message(embed=embed)

    @story_group.sub_command(name="equip", description="Khắc Ấn hoặc tháo Câu Chuyện vào Ô 1, Ô 2 hoặc Ô Khổng Lồ")
    async def story_equip(
        self,
        inter: disnake.ApplicationCommandInteraction,
        slot: str = commands.Param(choices=SLOT_CHOICES, description="Chọn ô muốn khắc ấn"),
        story_id: str = commands.Param(
            autocomplete=_autocomplete_user_stories,
            description="Chọn Câu Chuyện đã sở hữu (hoặc nhập 'clear' để tháo)",
        ),
    ):
        if not await self._ensure_enabled(inter):
            return
        try:
            prof = await asyncio.to_thread(self.db.equip_story, inter.guild.id, inter.author.id, slot, story_id)
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return

        slot_label = {"slot_1": "Ô Khắc Ấn 1", "slot_2": "Ô Khắc Ấn 2", "slot_giant": "Ô Câu Chuyện Khổng Lồ"}[slot]
        equipped_sid = prof.get(slot)
        if not equipped_sid:
            embed = info_embed(
                "Đã Tháo Câu Chuyện",
                f"Đã để trống **{slot_label}**.",
                requester=inter.author,
            )
        else:
            st = prof["owned_map"][equipped_sid]
            embed = success_embed(
                "Khắc Ấn Câu Chuyện Thành Công",
                (
                    f"Đã khắc ấn **{st['grade_tag']} {st['name']} — {st['title']}** vào **{slot_label}**.\n\n"
                    f"- **Hiệu ứng kích hoạt:** {st['effect_desc']}\n"
                    f"*{st['lore_quote']}*"
                ),
                requester=inter.author,
            )
        await inter.response.send_message(embed=embed)

    @story_group.sub_command(name="title", description="Đặt Chân Danh Chòm Sao hiển thị trên /balance (dành cho Chòm Sao)")
    async def story_title(
        self,
        inter: disnake.ApplicationCommandInteraction,
        constellation_title: str = commands.Param(
            min_length=3,
            max_length=42,
            description="Chân Danh Chòm Sao của bạn (3–42 ký tự, ví dụ: Kẻ Độc Hành Trên Sương Xám)",
        ),
    ):
        if not await self._ensure_enabled(inter):
            return
        try:
            prof = await asyncio.to_thread(
                self.db.set_constellation_title, inter.guild.id, inter.author.id, constellation_title
            )
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return

        embed = success_embed(
            "Kênh Tinh Lưu Công Bố Chân Danh Chòm Sao",
            (
                f"Chân Danh Chòm Sao của {inter.author.mention} đã được khắc ghi là:\n"
                f"**[{prof['constellation_title']}]**\n\n"
                "Danh hiệu này đã xuất hiện công khai trên `/balance` và `/story profile`."
            ),
            requester=inter.author,
        )
        await inter.response.send_message(embed=embed)

    @story_group.sub_command(name="codex", description="Sổ tay tra cứu toàn bộ 8 Câu Chuyện, điều kiện mở khóa và hiệu ứng")
    async def story_codex(self, inter: disnake.ApplicationCommandInteraction):
        if not await self._ensure_enabled(inter):
            return
        view = StoryCodexView(inter.author.id)
        embed = view.build_overview_embed(inter.author)
        await inter.response.send_message(embed=embed, view=view)
        try:
            view.message = await inter.original_message()
        except Exception:
            view.message = None

    @story_group.sub_command(
        name="config",
        description="Xem hoặc chỉnh cấu hình Hệ thống Câu Chuyện ORV (Admin)",
    )
    @commands.has_permissions(administrator=True)
    async def story_config(
        self,
        inter: disnake.ApplicationCommandInteraction,
        setting: str = commands.Param(
            default=None,
            choices=list(STORY_CONFIG_KEYS.keys()),
            description="Thông số muốn thay đổi (bỏ trống để xem hiện tại)",
        ),
        value: str = commands.Param(default=None, description="Giá trị mới muốn đặt"),
    ):
        if inter.guild is None:
            await send_error(inter, "Lệnh này chỉ sử dụng trong server.")
            return
        if setting is None or value is None:
            cfg = config.get_setting("STORY_CONFIG", {}) or {}
            lines = [f"- `{k}`: **{cfg.get(k)}**" for k in STORY_CONFIG_KEYS]
            await inter.response.send_message(
                embed=info_embed("Cấu hình Câu Chuyện (/story)", "\n".join(lines), requester=inter.author),
                ephemeral=True,
            )
            return

        full_path = STORY_CONFIG_KEYS[setting]
        try:
            changes = await asyncio.to_thread(config.update_config_patch, {full_path: value.strip()})
        except (ValueError, TypeError) as exc:
            await send_error(inter, f"Giá trị không hợp lệ cho `{setting}`: {exc}")
            return

        new_val = config.get_nested(full_path)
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
                summary=f"{inter.author.display_name} đổi `{ch['key']}` từ `{ch['old']}` -> `{ch['new']}` qua `/story config`.",
                details={"key": ch["key"], "before": ch["old"], "after": ch["new"]},
                send_to_discord=False,
                respect_ignore_user=False,
            )

        await inter.response.send_message(
            embed=success_embed(
                "Đã cập nhật cấu hình Câu Chuyện",
                f"`{full_path}` = **{new_val}** *(đồng bộ ngay với Dashboard `/admin`)*.",
                requester=inter.author,
            ),
            ephemeral=True,
        )

    @story_config.error
    async def story_config_error(self, inter: disnake.ApplicationCommandInteraction, error):
        if isinstance(error, commands.MissingPermissions):
            await send_error(inter, "Bạn cần quyền `Administrator` để dùng lệnh này.", title="Thiếu quyền hạn")
        else:
            await send_error(inter, f"Đã xảy ra lỗi: `{error}`")


def setup(bot: commands.Bot):
    bot.add_cog(StoryCommands(bot))
