"""Giao diện Bí Cảnh Tổ Đội Co-op 2–4 người ("Cấm Địa Liên Đấu") — gọi từ `/pve bicanh`."""

from __future__ import annotations

import asyncio
import logging
from contextlib import AsyncExitStack
from typing import Any

import disnake
from disnake.ext import commands

from pve.coop import (
    CoopBattleResult,
    classify_member_role,
    get_coop_config,
    get_coop_dungeon,
    list_all_dungeons,
)
from pve.data import get_game_data
from pve.items import format_item_label
from utils.audit_logger import emit_log
from utils.economy_db import EconomyError, fmt_coins
from utils.pve_db import get_pve_db
from utils.pve_ui import ensure_pve_access, get_pve_user_lock, hp_bar
from utils.ui import (
    Theme,
    disable_all_buttons,
    info_embed,
    make_embed,
    send_error,
    truncate,
    warning_embed,
)

logger = logging.getLogger(__name__)


def _build_dungeon_choices() -> dict[str, str]:
    out: dict[str, str] = {}
    for d in list_all_dungeons():
        lbl = f"{d['name']} ({d['difficulty_label']} • {d['recommended_text']})"[:100]
        out[lbl] = str(d["id"])
    return out


COOP_DUNGEON_CHOICES: dict[str, str] = _build_dungeon_choices()

ROLE_TAGS: dict[str, str] = {
    "tank": "[Đỡ Đòn]",
    "support": "[Hỗ Trợ]",
    "dps": "[Sát Thương]",
}

DUNGEON_TIPS: dict[str, str] = {
    "cuu_u_ma_vuc": (
        "• Cần đủ sát thương dồn phá **Ma Thuẫn (Phase 2)** trong 3 vòng kẻo nổ AoE.\n"
        "• **Phù Lục Sư** (*Sơn Thủy Cấm Chế Phù*) hoặc Linh Văn *Cấm Liệu* giúp chặn Boss **Hút Hồn** ở Phase 3.\n"
        "• **Binh Gia / Hộ Thuẫn / Phù Lục** chia khiên nhóm giảm sát thương quét ngang."
    ),
    "thai_co_kiem_mo": (
        "• Nên có ít nhất 1 **Đỡ Đòn** (**Binh Gia**, **Mặc Gia** hoặc cầm **Hộ Thuẫn**) để chặn **Kiếm Khí Xuyên Phá** nhắm vào người thấp máu.\n"
        "• Mang **Như Ý** để lập tức giải **Đóng Băng** cho đồng đội ở Phase 2.\n"
        "• Dồn sát thương tối đa ở Phase 3 khi Boss chịu thêm +25% sát thương!"
    ),
    "thien_dao_cam_dia": (
        "• **Nho Gia** (*Ngôn Xuất Pháp Tùy −25% Thủ*) + vũ khí **Phá Giáp** là chìa khóa xuyên **Thần Giáp ×2.2** ở Phase 1.\n"
        "• Mang **Khiên nhóm** (**Binh Gia / Kim Giáp Phù / Hộ Thuẫn**), **Dưỡng Kiếm Hồ Lô** và **Như Ý** để vượt qua **Phản 15% + Bỏng** ở Phase 2.\n"
        "• Giữ đủ DPS mạnh (**Kiếm Tu / Võ Phu**) để kết liễu trong **6 vòng Diệt Thế** ở Phase 3!"
    ),
}


def _as_battle_dict(battle: CoopBattleResult | dict[str, Any]) -> dict[str, Any]:
    if isinstance(battle, CoopBattleResult):
        return battle.to_dict()
    return dict(battle)


def _school_name(school_id: str | None) -> str:
    if not school_id:
        return "Chưa nhập môn"
    gd = get_game_data()
    sch = gd.schools.get(str(school_id))
    return str(sch["name"]) if sch else str(school_id)


def _format_rewards_preview(dungeon: dict[str, Any], mvp_bonus: dict[str, Any]) -> str:
    rw = dungeon["rewards"]
    if dungeon.get("min_level"):
        return f"{rw['linh_tran']} Linh Trần • {rw['huyen_thiet']} Huyền Thiết • {rw['linh_van_thach']} Linh Văn Thạch"
    shard_pct = round(float(rw.get("manh_thien_dao_chance", 0.0)) * 100)
    w = rw.get("item_drop_weights") or {}
    title_note = (
        f"\n• Danh hiệu độc quyền: **「{rw['title_name']}」**"
        if rw.get("title_name")
        else ""
    )
    return (
        f"• Cơ bản mỗi người: **{fmt_coins(rw['sc'])}** • **{rw['tu_vi']:,} Tu Vi** • "
        f"**{rw['huyen_thiet']} Huyền Thiết** • **{rw['linh_tran']} Linh Trần** • **{rw['cong_hien']} Cống Hiến**\n"
        f"• Tài nguyên Endgame: **+{rw['linh_van_thach']} Linh Văn Thạch** • "
        f"**{shard_pct}%** rơi **Mảnh Thiên Đạo**\n"
        f"• Trang bị chắc chắn *(iLv theo cấp, tối đa 50)*: "
        f"Tím **{w.get('tim', 0):.0f}%** / Cam **{w.get('cam', 0):.1f}%** / Đỏ **{w.get('do', 0):.1f}%**\n"
        f"• Thưởng **MVP**: **+{mvp_bonus.get('linh_van_thach', 1)} Linh Văn Thạch** & **+{mvp_bonus.get('cong_hien', 10)} Cống Hiến**"
        f"{title_note}"
    )


def build_dungeon_mechanics_embed(
    dungeon_id: str, *, requester: disnake.abc.User | None = None
) -> disnake.Embed:
    """Embed mô tả chi tiết 3 Phase, chỉ số Boss và mẹo phối hợp 6 Lưu Phái của 1 Bí Cảnh."""
    cfg = get_coop_config()
    dungeon = get_coop_dungeon(dungeon_id)
    boss = dungeon["boss"]
    hp_map = cfg.get("party_size_hp_mult") or {"2": 0.75, "3": 1.0, "4": 1.25}
    base_hp = int(boss["hp"])

    desc = (
        f"**{dungeon['difficulty_label']}** • Khuyến nghị: **{dungeon['recommended_text']}** *(Chiến Lực ~{dungeon.get('recommended_cp', 1500):,}+)*\n"
        f"{dungeon['description']}\n\n"
        f"**Thủ Lĩnh:** **{boss['name']}** (Cấp {boss['level']})\n"
        f"• Sinh Lực theo tổ đội: 2 người `{round(base_hp * float(hp_map.get('2', 0.75))):,}` • "
        f"3 người `{round(base_hp * float(hp_map.get('3', 1.0))):,}` • "
        f"4 người `{round(base_hp * float(hp_map.get('4', 1.25))):,}`\n"
        f"• Công `{boss['atk']:,}` • Thủ `{boss['def']:,}` • Tốc `{boss['spd']}`"
    )
    embed = make_embed(
        title=truncate(f"Cơ Chế Bí Cảnh — {dungeon['name']}", 256),
        description=truncate(desc, 4096),
        color=Theme.INFO,
        requester=requester,
    )

    for ph in boss["phases"]:
        thr = round(float(ph["hp_threshold"]) * 100)
        thr_lbl = "Khởi đầu" if int(ph["phase"]) == 1 else f"≤ {thr}% SL"
        embed.add_field(
            name=truncate(f"Phase {ph['phase']}: {ph['name']} ({thr_lbl})", 256),
            value=truncate(str(ph["description"]), 1024),
            inline=False,
        )

    tips = DUNGEON_TIPS.get(str(dungeon["id"]), "")
    if tips:
        embed.add_field(
            name="Chiến Thuật Phối Hợp 6 Lưu Phái",
            value=truncate(tips, 1024),
            inline=False,
        )

    embed.add_field(
        name="Phần Thưởng Vượt Ải (Mỗi Thành Viên)",
        value=truncate(
            _format_rewards_preview(dungeon, cfg.get("mvp_bonus") or {}), 1024
        ),
        inline=False,
    )
    return embed


def build_coop_result_embed(
    settlement: dict[str, Any],
    *,
    requester: disnake.abc.User | None = None,
) -> disnake.Embed:
    """Dựng Embed Tổng Kết trận Bí Cảnh Tổ Đội (Thắng/Thua, Boss HP, Diễn biến, Bảng đóng góp MVP & Thưởng)."""
    dungeon = settlement.get("dungeon") or get_coop_dungeon(
        str(settlement["dungeon_id"])
    )
    battle = _as_battle_dict(settlement["battle"])
    won = bool(settlement.get("won", battle.get("won", False)))
    tickets_consumed = bool(settlement.get("tickets_consumed", won))

    boss_hp_left = int(battle.get("boss_hp_left", 0))
    boss_max_hp = max(1, int(battle.get("boss_max_hp", 1)))
    hp_pct = round((boss_hp_left / boss_max_hp) * 100.0, 1)

    if won:
        title = f"Đại Thắng Bí Cảnh — {dungeon['name']} ({dungeon['difficulty_label']})"
        color = (
            Theme.GOLD if int(dungeon.get("difficulty_tier", 1)) >= 3 else Theme.SUCCESS
        )
        status_line = f"**Tổ đội đã hạ gục {battle['boss_name']}** sau **{battle['turns_elapsed']} vòng** (đạt Phase {battle.get('phases_reached', 3)}/3)!"
        ticket_note = (
            "Đã tiêu hao **1 vé tuần** của mỗi thành viên."
            if tickets_consumed
            else "Không tiêu hao vé tuần."
        )
    else:
        title = f"Thất Bại Bí Cảnh — {dungeon['name']} ({dungeon['difficulty_label']})"
        color = Theme.ERROR
        status_line = f"**Tổ đội thất thủ trước {battle['boss_name']}** sau **{battle['turns_elapsed']} vòng** (đạt Phase {battle.get('phases_reached', 1)}/3)."
        ticket_note = (
            "Thất bại — **đã hoàn trả 100% vé tuần** cho cả tổ đội! Hãy điều chỉnh đội hình và thử lại."
            if not tickets_consumed
            else "Đã tiêu hao 1 vé tuần."
        )

    header = (
        f"{status_line}\n"
        f"Sinh Lực Boss: {hp_bar(boss_hp_left, boss_max_hp)} **{hp_pct:.1f}%** (`{boss_hp_left:,} / {boss_max_hp:,}`)\n"
        f"{ticket_note}"
    )

    embed = make_embed(
        title=truncate(title, 256),
        description=truncate(header, 4096),
        color=color,
        footer=f"Bí Cảnh Kỳ #{settlement.get('run_id', '?')} • Tuần {settlement.get('week', '')} • Bấm nút bên dưới để xem Nhật Ký Chiến Đấu",
        requester=requester,
    )

    # 1. Diễn biến nổi bật
    highlights = list(battle.get("highlights") or [])
    if highlights:
        hi_lines: list[str] = []
        acc_len = 0
        for hl in highlights[:8]:
            line = f"• {hl}"
            if acc_len + len(line) + 1 > 980:
                break
            hi_lines.append(line)
            acc_len += len(line) + 1
        embed.add_field(
            name="Diễn Biến Nổi Bật",
            value=truncate("\n".join(hi_lines), 1024),
            inline=False,
        )

    # 2. Bảng đóng góp từng thành viên (DPS / Chặn & Khiên / Hồi máu / Chịu đòn + MVP)
    mvp_uid = str(battle.get("mvp_user_id") or "")
    contrib_lines: list[str] = []
    for ms in battle.get("member_stats") or []:
        uid = str(ms["user_id"])
        mvp_tag = (
            " **[MVP]**"
            if (won and uid == mvp_uid)
            else (" *[Đóng góp cao nhất]*" if uid == mvp_uid else "")
        )
        role_tag = ROLE_TAGS.get(
            str(ms.get("role_code", "")), f"[{ms.get('role_label', 'Tu Sĩ')}]"
        )
        sch_txt = _school_name(ms.get("school_id"))
        hp_state = (
            f"Còn `{ms['hp_left']:,}/{ms['max_hp']:,}` SL"
            if ms.get("alive")
            else "**Gục ngã**"
        )
        contrib_lines.append(
            f"• **{ms['name']}**{mvp_tag} `{role_tag}` *({sch_txt})* — {hp_state}\n"
            f"  ST: **{ms['damage_dealt']:,}** • Chặn/Khiên: **{ms['damage_mitigated']:,}** • "
            f"Hồi: **{ms['healing_done']:,}** • Chịu: **{ms['damage_taken']:,}**"
        )
    if contrib_lines:
        embed.add_field(
            name="Bảng Đóng Góp Tổ Đội",
            value=truncate("\n".join(contrib_lines), 1024),
            inline=False,
        )

    # 3. Phần thưởng từng thành viên (khi thắng) hoặc Gợi ý chiến thuật (khi thua)
    if won:
        rw_lines: list[str] = []
        for mr in settlement.get("member_rewards") or []:
            mvp_mark = " **[MVP]**" if mr.get("is_mvp") else ""
            parts = [
                f"+{fmt_coins(mr.get('sc_gained', 0))}",
                f"+{int(mr.get('tuvi_gained', 0)):,} Tu Vi",
                f"+{int(mr.get('linh_van_thach', 0))} Linh Văn Thạch",
                f"+{int(mr.get('cong_hien', 0))} Cống Hiến",
                f"+{int(mr.get('huyen_thiet', 0))} HT",
                f"+{int(mr.get('linh_tran', 0))} LT",
            ]
            if int(mr.get("manh_thien_dao", 0)) > 0:
                parts.append(f"**+{int(mr['manh_thien_dao'])} Mảnh Thiên Đạo**")

            items = mr.get("items") or []
            item_str = ""
            if items:
                item_str = "\n  Nhặt: " + ", ".join(
                    format_item_label(it, include_short_id=True) for it in items[:2]
                )
            elif int(mr.get("auto_dismantled", 0)) > 0:
                item_str = (
                    f"\n  *(Tự luyện hóa +{int(mr.get('auto_dust', 0))} Linh Trần)*"
                )

            title_str = (
                f" • Danh hiệu **「{mr['title_unlocked']}」**"
                if mr.get("title_unlocked")
                else ""
            )
            t_left = mr.get("tickets_left")
            t_note = f" *(Vé còn: {t_left})*" if t_left is not None else ""
            rw_lines.append(
                f"• **{mr['name']}**{mvp_mark}{t_note}: "
                + " • ".join(parts)
                + title_str
                + item_str
            )

        if rw_lines:
            embed.add_field(
                name="Phần Thưởng Tổ Đội",
                value=truncate("\n".join(rw_lines), 1024),
                inline=False,
            )
    else:
        tip = DUNGEON_TIPS.get(
            str(dungeon["id"]),
            "Hãy cân bằng Đội Hình gồm Đỡ Đòn, Hỗ Trợ và Sát Thương rồi thử lại!",
        )
        embed.add_field(
            name="Gợi Ý Chiến Thuật", value=truncate(tip, 1024), inline=False
        )

    return embed


def build_coop_phases_embed(
    settlement: dict[str, Any], *, requester: disnake.abc.User | None = None
) -> disnake.Embed:
    """Embed trình chiếu từng giai đoạn Phase 1 → Phase 2 → Phase 3 của trận Bí Cảnh."""
    dungeon = settlement.get("dungeon") or get_coop_dungeon(
        str(settlement["dungeon_id"])
    )
    battle = _as_battle_dict(settlement["battle"])
    boss_max = max(1, int(battle.get("boss_max_hp", 1)))

    embed = make_embed(
        title=truncate(f"Diễn Biến Theo Giai Đoạn — {dungeon['name']}", 256),
        description=f"Thủ lĩnh: **{battle['boss_name']}** • Tổng cộng **{battle['turns_elapsed']} vòng** • Kết quả: **{'Đại Thắng' if battle.get('won') else 'Thất Bại'}**",
        color=Theme.PRIMARY,
        requester=requester,
    )
    for pinfo in (battle.get("phases_log") or [])[:5]:
        ev_lines = [f"• {ev}" for ev in (pinfo.get("events") or [])[:6]]
        hp_end = int(pinfo.get("boss_hp_end", 0))
        hp_pct = round((hp_end / boss_max) * 100.0, 1)
        body = (
            "\n".join(ev_lines)
            if ev_lines
            else "*(Giao tranh diễn ra ác liệt qua giai đoạn này)*"
        )
        body += f"\n*Cuối giai đoạn (Vòng {pinfo.get('end_round', '?')}): Boss còn `{hp_end:,}` SL ({hp_pct:.1f}%)*"
        embed.add_field(
            name=truncate(
                f"Phase {pinfo['phase']}: {pinfo['name']} (Vòng {pinfo.get('start_round', 1)}–{pinfo.get('end_round', 1)})",
                256,
            ),
            value=truncate(body, 1024),
            inline=False,
        )
    return embed


def build_coop_detail_log_embed(
    settlement: dict[str, Any],
    *,
    page: int = 0,
    lines_per_page: int = 18,
    requester: disnake.abc.User | None = None,
) -> tuple[disnake.Embed, int]:
    """Dựng 1 trang Nhật Ký Chiến Đấu chi tiết (trả về `(embed, total_pages)`)."""
    dungeon = settlement.get("dungeon") or get_coop_dungeon(
        str(settlement["dungeon_id"])
    )
    battle = _as_battle_dict(settlement["battle"])
    full_log: list[str] = list(battle.get("full_log") or [])
    if not full_log:
        full_log = ["*(Không có nhật ký chi tiết)*"]

    total_pages = max(1, (len(full_log) + lines_per_page - 1) // lines_per_page)
    cur_page = max(0, min(total_pages - 1, int(page)))
    chunk = full_log[cur_page * lines_per_page : (cur_page + 1) * lines_per_page]
    body = "\n".join(
        f"`{cur_page * lines_per_page + idx + 1:02d}.` {line}"
        for idx, line in enumerate(chunk)
    )

    embed = make_embed(
        title=truncate(f"Nhật Ký Chiến Đấu — {dungeon['name']}", 256),
        description=truncate(body, 4096),
        color=Theme.INFO,
        footer=f"Trang {cur_page + 1}/{total_pages} • Tổng {len(full_log)} dòng sự kiện",
        requester=requester,
    )
    return embed, total_pages


class CoopResultView(disnake.ui.View):
    """Thanh nút chuyển đổi giữa Tổng Kết, Diễn Biến 3 Phase và Nhật Ký Chiến Đấu chi tiết."""

    def __init__(
        self,
        settlement: dict[str, Any],
        party_user_ids: set[int],
        *,
        requester: disnake.abc.User | None = None,
    ):
        super().__init__(timeout=300.0)
        self.settlement = settlement
        self.party_user_ids = set(party_user_ids)
        self.requester = requester
        self.mode = "summary"  # summary | phases | log
        self.log_page = 0
        self.total_log_pages = 1
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        self.toggle_log_btn.label = (
            "Quay Lại Tổng Kết" if self.mode == "log" else "Xem Nhật Ký Chiến Đấu"
        )
        self.toggle_log_btn.style = (
            disnake.ButtonStyle.primary
            if self.mode == "log"
            else disnake.ButtonStyle.secondary
        )
        self.phases_btn.style = (
            disnake.ButtonStyle.primary
            if self.mode == "phases"
            else disnake.ButtonStyle.secondary
        )
        is_log = self.mode == "log"
        self.prev_page_btn.disabled = (not is_log) or (self.log_page <= 0)
        self.next_page_btn.disabled = (not is_log) or (
            self.log_page >= self.total_log_pages - 1
        )

    def _render_current_embed(self) -> disnake.Embed:
        if self.mode == "phases":
            return build_coop_phases_embed(self.settlement, requester=self.requester)
        if self.mode == "log":
            emb, total = build_coop_detail_log_embed(
                self.settlement, page=self.log_page, requester=self.requester
            )
            self.total_log_pages = total
            self.log_page = max(0, min(total - 1, self.log_page))
            return emb
        return build_coop_result_embed(self.settlement, requester=self.requester)

    async def _respond_for_user(
        self,
        interaction: disnake.MessageInteraction,
        *,
        new_mode: str,
        new_page: int = 0,
    ) -> None:
        # Thành viên tổ đội có thể lật trang trực tiếp trên bảng chung; người ngoài xem bản riêng tư để không làm phiền tổ đội
        if interaction.author.id not in self.party_user_ids:
            if new_mode == "phases":
                emb = build_coop_phases_embed(
                    self.settlement, requester=interaction.author
                )
            elif new_mode == "log":
                emb, _ = build_coop_detail_log_embed(
                    self.settlement, page=new_page, requester=interaction.author
                )
            else:
                emb = build_coop_result_embed(
                    self.settlement, requester=interaction.author
                )
            await interaction.response.send_message(embed=emb, ephemeral=True)
            return

        self.mode = new_mode
        self.log_page = new_page
        emb = self._render_current_embed()
        self._sync_buttons()
        await interaction.response.edit_message(embed=emb, view=self)

    @disnake.ui.button(
        label="Xem Nhật Ký Chiến Đấu", style=disnake.ButtonStyle.secondary, row=0
    )
    async def toggle_log_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        next_mode = "summary" if self.mode == "log" else "log"
        await self._respond_for_user(interaction, new_mode=next_mode, new_page=0)

    @disnake.ui.button(
        label="Xem 3 Giai Đoạn", style=disnake.ButtonStyle.secondary, row=0
    )
    async def phases_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        next_mode = "summary" if self.mode == "phases" else "phases"
        await self._respond_for_user(interaction, new_mode=next_mode, new_page=0)

    @disnake.ui.button(
        label="< Trang Trước", style=disnake.ButtonStyle.secondary, row=0, disabled=True
    )
    async def prev_page_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        await self._respond_for_user(
            interaction, new_mode="log", new_page=max(0, self.log_page - 1)
        )

    @disnake.ui.button(
        label="Trang Sau >", style=disnake.ButtonStyle.secondary, row=0, disabled=True
    )
    async def next_page_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        await self._respond_for_user(
            interaction, new_mode="log", new_page=self.log_page + 1
        )


class CoopLobbyView(disnake.ui.View):
    """Phòng chờ Tổ Đội Co-op 2–4 người cho Bí Cảnh Tổ Đội."""

    def __init__(
        self,
        cog: PveCoop,
        guild_id: int,
        host: disnake.abc.User,
        host_snapshot: dict[str, Any],
        *,
        initial_dungeon_id: str | None = None,
        week: str = "",
    ):
        super().__init__(timeout=300.0)
        self.cog = cog
        self.guild_id = int(guild_id)
        self.host_id = int(host.id)
        self.host_name = str(host.display_name)
        self.week = str(week)
        self.cfg = get_coop_config()
        self.min_party = int(self.cfg.get("min_party_size", 2))
        self.max_party = int(self.cfg.get("max_party_size", 4))
        self.weekly_max = int(self.cfg.get("weekly_free_tickets", 3))
        self._lobby_lock = asyncio.Lock()
        self.closed = False
        self.message: disnake.Message | None = None

        dungeons = list_all_dungeons()
        valid_ids = [str(d["id"]) for d in dungeons]
        self.dungeon_id = (
            str(initial_dungeon_id)
            if (initial_dungeon_id and str(initial_dungeon_id) in valid_ids)
            else valid_ids[0]
        )

        # Danh sách thành viên đang ở trong phòng (Chủ phòng đứng đầu)
        self.members: list[dict[str, Any]] = [
            self._pack_member(host.id, host.display_name, host_snapshot)
        ]

        # Row 0: Dropdown chọn 1 trong 3 Bí Cảnh
        opts: list[disnake.SelectOption] = []
        for d in dungeons:
            rw = d["rewards"]
            opts.append(
                disnake.SelectOption(
                    label=f"{d['name']} ({d['difficulty_label']} • {d['recommended_text']})"[
                        :100
                    ],
                    value=str(d["id"]),
                    description=_format_rewards_preview(d, {})[:100]
                    if d.get("min_level")
                    else (
                        f"+{rw['linh_van_thach']} Linh Văn Thạch • "
                        f"{round(float(rw['manh_thien_dao_chance']) * 100)}% Mảnh Đỏ • Đồ Tím/Cam/Đỏ"
                    )[:100],
                    default=(str(d["id"]) == self.dungeon_id),
                )
            )
        self.dungeon_select = disnake.ui.StringSelect(
            placeholder="Chọn Bí Cảnh Tổ Đội (Chỉ Chủ Phòng đổi được)...",
            options=opts,
            row=0,
        )
        self.dungeon_select.callback = self._on_dungeon_change
        self.add_item(self.dungeon_select)
        self._sync_controls()

    @staticmethod
    def _pack_member(
        user_id: int | str, display_name: str, snap: dict[str, Any]
    ) -> dict[str, Any]:
        rc, rl = classify_member_role(
            snap.get("school_id"),
            snap.get("offhand_id"),
            bool(snap.get("two_handed", False)),
        )
        return {
            "user_id": int(user_id),
            "name": str(display_name),
            "level": int(snap.get("level", 1)),
            "school_id": snap.get("school_id"),
            "role_code": rc,
            "role_label": rl,
            "combat_power": int(snap.get("combat_power", 0)),
            "tickets_left": int(snap.get("tickets_left", 0)),
            "weekly_max": int(snap.get("weekly_max", 3)),
        }

    def _sync_controls(self) -> None:
        cnt = len(self.members)
        self.join_btn.disabled = self.closed or (cnt >= self.max_party)
        self.leave_btn.disabled = self.closed or (cnt <= 1)
        self.start_btn.disabled = self.closed or (cnt < self.min_party)
        self.start_btn.label = f"Khởi Hành ({cnt}/{self.max_party})"
        self.mech_btn.disabled = self.closed
        self.cancel_btn.disabled = self.closed
        self.dungeon_select.disabled = self.closed
        for opt in self.dungeon_select.options:
            opt.default = opt.value == self.dungeon_id

    def build_embed(self) -> disnake.Embed:
        dungeon = get_coop_dungeon(self.dungeon_id)
        boss = dungeon["boss"]
        hp_map = self.cfg.get("party_size_hp_mult") or {"2": 0.75, "3": 1.0, "4": 1.25}
        eff_size = max(self.min_party, min(self.max_party, len(self.members)))
        scaled_hp = round(int(boss["hp"]) * float(hp_map.get(str(eff_size), 1.0)))

        min_lv = int(self.cfg.get("unlock_min_level", 40))
        min_fl = int(self.cfg.get("unlock_cleared_floor", 40))
        entry = (
            f"Cấp {dungeon['min_level']}+"
            if dungeon.get("min_level")
            else f"Cấp {min_lv}+ hoặc đã hạ Yêu Vương Tầng {min_fl}+"
        )
        week_note = f"Tuần `{self.week}` • " if self.week else ""

        desc = (
            f"**{dungeon['difficulty_label']}** • Khuyến nghị: **{dungeon['recommended_text']}** *(Chiến Lực ~{dungeon.get('recommended_cp', 1500):,}+)*\n"
            f"{dungeon['description']}\n\n"
            f"**Thủ Lĩnh:** **{boss['name']}** (Cấp {boss['level']}) — "
            f"SL dự kiến ({eff_size} người): **{scaled_hp:,}** • Công `{boss['atk']:,}` • Thủ `{boss['def']:,}` • Tốc `{boss['spd']}`\n"
            f"**Điều kiện vào phòng:** Đã nhập môn & đạt **{entry}** • "
            f"{week_note}Vé miễn phí: **{self.weekly_max}/tuần** *(làm mới Thứ Hai 00:00 VN)*"
        )

        embed = make_embed(
            title=truncate(
                f"Bí Cảnh Tổ Đội — {dungeon['name']} ({dungeon['difficulty_label']})",
                256,
            ),
            description=truncate(desc, 4096),
            color=Theme.GAME,
            footer=f"Chủ phòng: {self.host_name} • Cần {self.min_party}–{self.max_party} người để Khởi Hành • Thua trận hoàn 100% vé",
        )

        # Đội hình hiện tại
        roster_lines: list[str] = []
        role_counts = {"tank": 0, "support": 0, "dps": 0}
        for idx, m in enumerate(self.members, start=1):
            role_counts[m["role_code"]] = role_counts.get(m["role_code"], 0) + 1
            lead_mark = " `[Đội Trưởng]`" if m["user_id"] == self.host_id else ""
            rtag = ROLE_TAGS.get(m["role_code"], f"[{m['role_label']}]")
            roster_lines.append(
                f"`#{idx}` **{m['name']}**{lead_mark} — Cấp **{m['level']}** • {_school_name(m['school_id'])} "
                f"`{rtag}` • CL **{m['combat_power']:,}** • Vé **{m['tickets_left']}/{m['weekly_max']}**"
            )
        if len(self.members) < self.max_party:
            roster_lines.append(
                f"*Còn trống {self.max_party - len(self.members)} chỗ — thành viên khác bấm **Tham Gia Tổ Đội** bên dưới!*"
            )
        comp_note = f"*(Đỡ Đòn: {role_counts['tank']} • Hỗ Trợ: {role_counts['support']} • Sát Thương: {role_counts['dps']})*"
        embed.add_field(
            name=f"Đội Hình Hiện Tại ({len(self.members)}/{self.max_party})",
            value=truncate("\n".join(roster_lines) + f"\n{comp_note}", 1024),
            inline=False,
        )

        # Tóm tắt 3 Phase
        ph_lines: list[str] = []
        for ph in boss["phases"]:
            thr = round(float(ph["hp_threshold"]) * 100)
            tag = "P1" if int(ph["phase"]) == 1 else f"P{ph['phase']} ≤{thr}%"
            ph_lines.append(f"• **{tag} — {ph['name']}:** {ph['description']}")
        embed.add_field(
            name=truncate(f"Cơ Chế 3 Giai Đoạn — {boss['name']}", 256),
            value=truncate("\n".join(ph_lines), 1024),
            inline=False,
        )

        # Thưởng dự kiến
        embed.add_field(
            name="Phần Thưởng Vượt Ải",
            value=truncate(
                _format_rewards_preview(dungeon, self.cfg.get("mvp_bonus") or {}), 1024
            ),
            inline=False,
        )
        return embed

    async def _on_dungeon_change(self, interaction: disnake.MessageInteraction):
        if interaction.author.id != self.host_id:
            await interaction.response.send_message(
                embed=warning_embed(
                    "Chỉ Chủ Phòng",
                    "Chỉ Chủ Phòng mới có quyền đổi Bí Cảnh Tổ Đội.",
                    use_now=False,
                ),
                ephemeral=True,
            )
            return
        async with self._lobby_lock:
            if self.closed:
                await interaction.response.send_message(
                    embed=warning_embed(
                        "Phòng Đã Đóng", "Phòng tổ đội này đã kết thúc.", use_now=False
                    ),
                    ephemeral=True,
                )
                return
            self.dungeon_id = str(self.dungeon_select.values[0])
            self._sync_controls()
            await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @disnake.ui.button(
        label="Tham Gia Tổ Đội", style=disnake.ButtonStyle.success, row=1
    )
    async def join_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        if not await ensure_pve_access(interaction):
            return
        async with self._lobby_lock:
            if self.closed:
                await interaction.response.send_message(
                    embed=warning_embed(
                        "Phòng Đã Đóng", "Phòng tổ đội này đã kết thúc.", use_now=False
                    ),
                    ephemeral=True,
                )
                return
            uid = int(interaction.author.id)
            if any(m["user_id"] == uid for m in self.members):
                await interaction.response.send_message(
                    embed=warning_embed(
                        "Đã Ở Trong Đội",
                        "Bạn đã có tên trong tổ đội này rồi!",
                        use_now=False,
                    ),
                    ephemeral=True,
                )
                return
            if len(self.members) >= self.max_party:
                await interaction.response.send_message(
                    embed=warning_embed(
                        "Đội Đã Đủ Người",
                        f"Tổ đội đã đủ tối đa {self.max_party} thành viên.",
                        use_now=False,
                    ),
                    ephemeral=True,
                )
                return

            try:
                snap = await asyncio.to_thread(
                    self.cog.pve_db.get_coop_member_snapshot,
                    self.guild_id,
                    uid,
                    dungeon_id=self.dungeon_id,
                )
            except EconomyError as exc:
                await send_error(interaction, str(exc))
                return

            if not snap.get("eligible"):
                await interaction.response.send_message(
                    embed=warning_embed(
                        "Chưa Đủ Điều Kiện",
                        str(
                            snap.get("ineligible_reason")
                            or "Bạn chưa đủ điều kiện vào Bí Cảnh Tổ Đội."
                        ),
                        use_now=False,
                    ),
                    ephemeral=True,
                )
                return

            if int(snap.get("tickets_left", 0)) <= 0:
                await interaction.response.send_message(
                    embed=warning_embed(
                        "Hết Vé Bí Cảnh Tuần Này",
                        f"Bạn đã sử dụng hết **{snap.get('weekly_max', self.weekly_max)}/{snap.get('weekly_max', self.weekly_max)}** vé tuần này *(làm mới Thứ Hai 00:00 VN)*.",
                        use_now=False,
                    ),
                    ephemeral=True,
                )
                return

            self.members.append(
                self._pack_member(uid, interaction.author.display_name, snap)
            )
            self._sync_controls()
            await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @disnake.ui.button(label="Rời Tổ Đội", style=disnake.ButtonStyle.secondary, row=1)
    async def leave_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        async with self._lobby_lock:
            if self.closed:
                await interaction.response.send_message(
                    embed=warning_embed(
                        "Phòng Đã Đóng", "Phòng tổ đội này đã kết thúc.", use_now=False
                    ),
                    ephemeral=True,
                )
                return
            uid = int(interaction.author.id)
            if uid == self.host_id:
                await interaction.response.send_message(
                    embed=warning_embed(
                        "Bạn Là Chủ Phòng",
                        "Chủ phòng không thể rời trực tiếp — hãy bấm **Hủy Phòng** nếu muốn giải tán tổ đội.",
                        use_now=False,
                    ),
                    ephemeral=True,
                )
                return
            before = len(self.members)
            self.members = [m for m in self.members if m["user_id"] != uid]
            if len(self.members) == before:
                await interaction.response.send_message(
                    embed=warning_embed(
                        "Không Ở Trong Đội",
                        "Bạn hiện không nằm trong tổ đội này.",
                        use_now=False,
                    ),
                    ephemeral=True,
                )
                return
            self._sync_controls()
            await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @disnake.ui.button(
        label="Khởi Hành (1/4)", style=disnake.ButtonStyle.primary, row=1, disabled=True
    )
    async def start_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        if interaction.author.id != self.host_id:
            await interaction.response.send_message(
                embed=warning_embed(
                    "Chỉ Chủ Phòng",
                    "Chỉ Chủ Phòng mới có thể bấm **Khởi Hành**.",
                    use_now=False,
                ),
                ephemeral=True,
            )
            return

        async with self._lobby_lock:
            if self.closed:
                await interaction.response.send_message(
                    embed=warning_embed(
                        "Phòng Đã Đóng",
                        "Tổ đội này đã khởi hành hoặc bị hủy.",
                        use_now=False,
                    ),
                    ephemeral=True,
                )
                return
            if len(self.members) < self.min_party:
                await interaction.response.send_message(
                    embed=warning_embed(
                        "Chưa Đủ Thành Viên",
                        f"Cần tối thiểu **{self.min_party} thành viên** để khởi hành Bí Cảnh Tổ Đội.",
                        use_now=False,
                    ),
                    ephemeral=True,
                )
                return

            # Khóa phòng tạm thời trong lúc chạy trận để chống bấm đúp
            self.closed = True
            self._sync_controls()
            await interaction.response.defer()

            member_payloads = [
                {"user_id": str(m["user_id"]), "name": str(m["name"])}
                for m in self.members
            ]
            sorted_uids = sorted({int(m["user_id"]) for m in self.members})

            try:
                # Khóa lần lượt theo thứ tự user_id tăng dần để tránh deadlock giữa nhiều thành viên
                async with AsyncExitStack() as stack:
                    for uid in sorted_uids:
                        await stack.enter_async_context(
                            get_pve_user_lock(self.guild_id, uid)
                        )
                    settlement = await asyncio.to_thread(
                        self.cog.pve_db.run_and_settle_coop_dungeon,
                        self.guild_id,
                        self.dungeon_id,
                        self.host_id,
                        member_payloads,
                    )
            except (EconomyError, ValueError) as exc:
                # Nếu lỗi kiểm tra (vd có thành viên vừa hết vé), mở lại phòng để tổ đội xử lý
                self.closed = False
                self._sync_controls()
                await interaction.followup.send(
                    embed=warning_embed("Không Thể Khởi Hành", str(exc), use_now=False),
                    ephemeral=True,
                )
                try:
                    await interaction.edit_original_response(
                        embed=self.build_embed(), view=self
                    )
                except disnake.HTTPException:
                    pass
                return

        # Dựng Embed Tổng Kết & chuyển sang CoopResultView
        party_ids = {int(m["user_id"]) for m in self.members}
        result_embed = build_coop_result_embed(settlement, requester=interaction.author)
        result_view = CoopResultView(
            settlement, party_ids, requester=interaction.author
        )
        try:
            await interaction.edit_original_response(
                embed=result_embed, view=result_view
            )
        except disnake.HTTPException:
            await interaction.followup.send(embed=result_embed, view=result_view)
        self.stop()

        # Ghi nhật ký kiểm toán nếu có thành viên nhặt Pháp Bảo Đỏ (Mythic)
        dungeon = settlement.get("dungeon") or get_coop_dungeon(self.dungeon_id)
        for mr in settlement.get("member_rewards") or []:
            for it in mr.get("items") or []:
                if it.get("rarity") == "do":
                    try:
                        await emit_log(
                            self.cog.bot,
                            guild_id=self.guild_id,
                            category="economy",
                            action="pve_mythic_drop",
                            target_id=mr.get("user_id"),
                            channel=interaction.channel,
                            title="Thiên Đạo Pháp Bảo Từ Bí Cảnh Tổ Đội!",
                            summary=(
                                f"<@{mr.get('user_id')}> đã nhận được {format_item_label(it)} "
                                f"khi vượt Bí Cảnh **{dungeon['name']}**!"
                            ),
                        )
                    except Exception:
                        logger.exception("Lỗi gửi emit_log cho Pháp Bảo Đỏ Bí Cảnh")

    @disnake.ui.button(label="Xem Cơ Chế", style=disnake.ButtonStyle.secondary, row=1)
    async def mech_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        embed = build_dungeon_mechanics_embed(
            self.dungeon_id, requester=interaction.author
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @disnake.ui.button(label="Hủy Phòng", style=disnake.ButtonStyle.danger, row=1)
    async def cancel_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        if interaction.author.id != self.host_id:
            await interaction.response.send_message(
                embed=warning_embed(
                    "Chỉ Chủ Phòng",
                    "Chỉ Chủ Phòng mới có quyền hủy phòng tổ đội.",
                    use_now=False,
                ),
                ephemeral=True,
            )
            return
        async with self._lobby_lock:
            if self.closed:
                return
            self.closed = True
            disable_all_buttons(self)
            await interaction.response.edit_message(
                embed=info_embed(
                    "Phòng Bí Cảnh Đã Hủy",
                    f"Chủ phòng **{self.host_name}** đã giải tán phòng tổ đội.",
                    requester=interaction.author,
                ),
                view=self,
            )
            self.stop()

    async def on_timeout(self) -> None:
        if self.closed:
            return
        self.closed = True
        disable_all_buttons(self)
        if self.message is not None:
            try:
                await self.message.edit(
                    embed=info_embed(
                        "Phòng Bí Cảnh Hết Hạn",
                        "Phòng tổ đội đã tự động đóng sau 5 phút không khởi hành. Dùng `/pve bicanh` để tạo phòng mới!",
                    ),
                    view=self,
                )
            except disnake.HTTPException:
                pass


class PveCoop(commands.Cog):
    """Bí Cảnh Tổ Đội Co-op 2–4 Người ("Cấm Địa Liên Đấu") — điều phối bởi `/pve bicanh`."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.pve_db = get_pve_db()

    async def _run_bicanh(
        self,
        inter: disnake.ApplicationCommandInteraction,
        bi_canh: str | None = None,
    ) -> None:
        """Điểm vào từ `/pve bicanh`: mở phòng chờ Bí Cảnh Tổ Đội 2–4 người."""
        if not await ensure_pve_access(inter):
            return

        cfg = get_coop_config()
        try:
            overview = await asyncio.to_thread(
                self.pve_db.get_coop_overview, inter.guild.id, inter.author.id
            )
            if not bi_canh and not overview.get("eligible"):
                bi_canh = "farm_1"
            host_snap = await asyncio.to_thread(
                self.pve_db.get_coop_member_snapshot,
                inter.guild.id,
                inter.author.id,
                dungeon_id=bi_canh,
            )
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return

        if not host_snap.get("eligible"):
            min_lv = int(cfg.get("unlock_min_level", 40))
            min_fl = int(cfg.get("unlock_cleared_floor", 40))
            d_lines = [
                f"• **{d['name']}** *({d['difficulty_label']} • {d['recommended_text']})* — "
                f"+{d['rewards']['linh_van_thach']} Linh Văn Thạch"
                for d in list_all_dungeons()
            ]
            reason = str(
                host_snap.get("ineligible_reason")
                or f"Cần Cấp {min_lv}+ hoặc đã hạ Yêu Vương Tầng {min_fl}+."
            )
            await inter.response.send_message(
                embed=warning_embed(
                    "Chưa Mở Khóa Bí Cảnh Tổ Đội",
                    f"{reason}\n\n**Các Bí Cảnh đang chờ tổ đội 2–4 người chinh phục:**\n"
                    + "\n".join(d_lines),
                    requester=inter.author,
                ),
                ephemeral=True,
            )
            return

        if int(host_snap.get("tickets_left", 0)) <= 0:
            wmax = int(overview.get("weekly_max", cfg.get("weekly_free_tickets", 3)))
            await inter.response.send_message(
                embed=warning_embed(
                    "Hết Vé Bí Cảnh Tuần Này",
                    f"Bạn đã hoàn thành **{overview.get('tickets_used', wmax)}/{wmax}** lượt Bí Cảnh trong tuần `{overview.get('week', '')}`.\n"
                    f"Vé sẽ tự động làm mới vào **Thứ Hai 00:00 giờ VN**!",
                    requester=inter.author,
                ),
                ephemeral=True,
            )
            return

        view = CoopLobbyView(
            self,
            inter.guild.id,
            inter.author,
            host_snap,
            initial_dungeon_id=bi_canh,
            week=str(overview.get("week", "")),
        )
        await inter.response.send_message(embed=view.build_embed(), view=view)
        try:
            view.message = await inter.original_response()
        except (disnake.HTTPException, AttributeError):
            view.message = None


def setup(bot: commands.Bot):
    bot.add_cog(PveCoop(bot))
