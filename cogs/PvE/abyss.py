"""Dịch vụ Tâm Ma Vực Endgame (`/pve vuc` — Tầng 51→∞): Hub, Thiên Kiếp tuần, Chiến đấu nhiều đợt theo lượt, Mốc Mùa & BXH."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import disnake
from disnake.ext import commands, tasks

import config
from pve.combat import BattleState
from pve.data import get_game_data
from pve.items import format_item_label
from utils.audit_logger import emit_log
from utils.economy_db import EconomyError, fmt_coins
from utils.pve_db import get_pve_db
from utils.pve_ui import (
    announce_session_raid,
    ensure_pve_access,
    format_auto_equip_drop_tag,
    get_pve_user_lock,
    hp_bar,
    record_and_gate_captcha,
)
from utils.ui import (
    Theme,
    disable_all_buttons,
    make_embed,
    resolve_user_display_name,
    send_error,
    truncate,
    warning_embed,
)


def _resolve_affix_dicts(raw_affixes: list[Any], gd: Any) -> list[dict[str, Any]]:
    abyss_cfg = getattr(gd, "abyss", None) or {}
    catalog = abyss_cfg.get("affixes") or {}
    out: list[dict[str, Any]] = []
    for entry in raw_affixes or []:
        if isinstance(entry, dict):
            aid = str(entry.get("id", ""))
            merged = dict(entry)
            merged.update(catalog.get(aid) or {})
            if not merged.get("name"):
                merged["name"] = aid or "Thiên Kiếp"
            out.append(merged)
        else:
            aid = str(entry)
            cfg = catalog.get(aid)
            if cfg:
                out.append(dict(cfg))
            else:
                out.append({"id": aid, "name": aid, "short": aid, "description": aid})
    return out


def _format_milestone_rewards(ms: dict[str, Any]) -> str:
    rw = ms.get("rewards") or {}
    parts: list[str] = []
    if int(rw.get("linh_van_thach", 0)) > 0:
        parts.append(f"**+{int(rw['linh_van_thach']):,} Linh Văn Thạch**")
    if int(rw.get("manh_thien_dao", 0)) > 0:
        parts.append(f"**+{int(rw['manh_thien_dao']):,} Mảnh Thiên Đạo**")
    if int(rw.get("sc", 0)) > 0:
        parts.append(f"+{fmt_coins(int(rw['sc']))}")
    if int(rw.get("huyen_thiet", 0)) > 0:
        parts.append(f"+{int(rw['huyen_thiet']):,} Huyền Thiết")
    if int(rw.get("linh_tran", 0)) > 0:
        parts.append(f"+{int(rw['linh_tran']):,} Linh Trần")
    if int(rw.get("cong_hien", 0)) > 0:
        parts.append(f"+{int(rw['cong_hien']):,} Cống Hiến")
    if ms.get("title_name"):
        parts.append(f"Danh hiệu **「{ms['title_name']}」**")
    return " • ".join(parts) or "—"


def build_abyss_hub_embed(
    author: disnake.abc.User,
    overview: dict[str, Any],
    *,
    selected_floor: int | None = None,
    status_note: str | None = None,
) -> disnake.Embed:
    """Dựng Embed màn hình chính Tâm Ma Vực (trạng thái mở khóa, Thiên Kiếp tuần, tiến độ mùa & Linh Lực)."""
    gd = get_game_data()
    unlocked = bool(overview.get("unlocked", False))
    season_id = str(overview.get("season_id") or "—")
    iso_week = str(overview.get("iso_week") or "—")
    highest = int(overview.get("highest_floor", 50))
    next_floor = max(51, int(overview.get("next_floor", max(51, highest + 1))))
    clears = int(overview.get("clears_count", 0))
    stamina = int(overview.get("stamina", 0))
    stamina_max = int(overview.get("stamina_max", 120))
    stamina_cost = int(overview.get("stamina_cost", 15))
    lvt = int(overview.get("linh_van_thach", 0))
    active_sess = overview.get("active_session")

    highest_txt = f"**Tầng {highest}**" if highest >= 51 else "*(Chưa vượt Tầng 51)*"
    chosen = (
        selected_floor
        if (selected_floor and 51 <= selected_floor <= next_floor)
        else next_floor
    )
    waves_of_chosen = 3 if (chosen % 5 == 0) else 2
    tier_tag = (
        " *(Tầng Yêu Vương — 3 Đợt)*"
        if waves_of_chosen == 3
        else " *(2 Đợt liên tiếp)*"
    )

    desc_lines: list[str] = []
    if status_note:
        desc_lines.append(status_note + "\n")

    if not unlocked:
        desc_lines.extend(
            [
                "**[Chưa Mở Khóa Tâm Ma Vực]**",
                "Hãy hạ gục **Yêu Vương Tầng 50** trong Trấn Yêu Tháp (`/pve khieuchien tang:50`) để bước vào thử thách vô tận từ **Tầng 51 → ∞**!",
                "",
                f"Mùa hiện tại: **`{season_id}`** • Tuần Thiên Kiếp: `{iso_week}`",
                f"Linh Lực: **{stamina}/{stamina_max}** • Linh Văn Thạch: **{lvt:,}**",
            ]
        )
    else:
        desc_lines.extend(
            [
                f"Mùa hiện tại: **`{season_id}`** • Tuần Thiên Kiếp: `{iso_week}`",
                f"Kỷ lục mùa này: {highest_txt} • Tầng kế tiếp: **Tầng {next_floor}** • Số lần vượt: **{clears}**",
                f"Đang chọn: **Tầng {chosen}**{tier_tag}",
                f"Linh Lực: **{stamina}/{stamina_max}** *(tốn {stamina_cost} LL/trận, thua/rút lui hoàn 50%)* • Linh Văn Thạch: **{lvt:,}**",
            ]
        )
        if active_sess is not None:
            st_obj = active_sess.get("state")
            w_idx = int(getattr(st_obj, "wave_index", 1))
            w_tot = int(getattr(st_obj, "total_waves", 2))
            desc_lines.append(
                f"\n**[Trận Đang Dở Dang]** Bạn đang chiến đấu tại **Tầng {active_sess['floor']}** (Đợt **{w_idx}/{w_tot}**) — bấm **Tiếp Tục Trận** bên dưới!"
            )

    repair = gd.abyss["between_wave_puppet_repair_pct"]
    embed = make_embed(
        title=f"Tâm Ma Vực — Vô Tận Thí Luyện (Mùa {season_id})",
        description=truncate("\n".join(desc_lines), 4000),
        color=Theme.GAME if unlocked else Theme.WARNING,
        footer=(
            f"Giữa đợt hồi 10% SL, sửa {repair:.0%} SL Bản Mệnh Khôi Lỗi • Giữ Khiên và hồi chiêu"
            " • Rơi Linh Văn Thạch & Pháp Bảo iLv 50"
        ),
        requester=author,
    )

    affixes = _resolve_affix_dicts(overview.get("weekly_affixes") or [], gd)
    if affixes:
        aff_lines = [
            f"• **{a['name']}** — {a.get('description') or a.get('short', '')}"
            for a in affixes
        ]
        abyss_cfg = getattr(gd, "abyss", None) or {}
        deep_min = int(abyss_cfg.get("deep_affix_min_floor", 70))
        aff_lines.append(
            f"*(Lưu ý: Từ **Tầng {deep_min}** trở lên sẽ kích hoạt đồng thời **3 Thiên Kiếp**!)*"
        )
        embed.add_field(
            name=f"Thiên Kiếp Tuần Này ({iso_week})",
            value=truncate("\n".join(aff_lines), 1020),
            inline=False,
        )

    milestones = overview.get("milestones") or []
    claimed_set = {int(x) for x in (overview.get("claimed_milestones") or [])}
    claimable = [
        m
        for m in milestones
        if int(m["floor"]) <= highest and int(m["floor"]) not in claimed_set
    ]
    ms_summary = (
        f"Đã nhận: **{len(claimed_set)}/{len(milestones)}** mốc"
        + (f" • **Có {len(claimable)} mốc thưởng sẵn sàng nhận!**" if claimable else "")
        + "\nBấm **Mốc Thưởng Mùa** để xem & nhận thưởng Linh Văn Thạch, Mảnh Thiên Đạo và Danh hiệu."
    )
    embed.add_field(
        name="Mốc Thưởng Mùa", value=truncate(ms_summary, 1020), inline=False
    )
    return embed


def build_abyss_milestones_embed(
    author: disnake.abc.User,
    overview: dict[str, Any],
    *,
    selected_floor: int | None = None,
    status_note: str | None = None,
) -> disnake.Embed:
    """Dựng Embed danh sách Mốc Thưởng Mùa Tâm Ma Vực (chia 2 field để luôn dưới giới hạn 1024 ký tự)."""
    season_id = str(overview.get("season_id") or "—")
    highest = int(overview.get("highest_floor", 50))
    claimed_set = {int(x) for x in (overview.get("claimed_milestones") or [])}
    milestones = list(overview.get("milestones") or [])

    header_lines: list[str] = []
    if status_note:
        header_lines.append(status_note + "\n")
    highest_txt = f"Tầng **{highest}**" if highest >= 51 else "chưa vượt Tầng 51"
    header_lines.append(
        f"Mùa **`{season_id}`** • Kỷ lục hiện tại: {highest_txt} • Đã nhận **{len(claimed_set)}/{len(milestones)}** mốc.\n"
        f"Linh Văn Thạch hiện có: **{int(overview.get('linh_van_thach', 0)):,}**"
    )

    embed = make_embed(
        title=f"Mốc Thưởng Mùa Tâm Ma Vực — {season_id}",
        description=truncate("\n".join(header_lines), 4000),
        color=Theme.GOLD,
        footer="Chọn mốc đã đạt ở menu bên dưới rồi bấm Nhận Mốc Thưởng • Mốc thưởng làm mới mỗi tháng",
        requester=author,
    )

    def _fmt_group(group: list[dict[str, Any]]) -> str:
        lines: list[str] = []
        for ms in group:
            fl = int(ms["floor"])
            mark = "▶ " if fl == selected_floor else ""
            if fl in claimed_set:
                tag = "[Đã nhận]"
            elif fl <= highest:
                tag = "**[Có thể nhận!]**"
            else:
                tag = f"[Cần Tầng {fl}]"
            lines.append(
                f"{mark}{tag} **Tầng {fl} — {ms.get('name', '')}**\n  {_format_milestone_rewards(ms)}"
            )
        return truncate("\n".join(lines) or "—", 1020)

    mid = max(1, (len(milestones) + 1) // 2)
    first_half = milestones[:mid]
    second_half = milestones[mid:]
    if first_half:
        lo_f, hi_f = first_half[0]["floor"], first_half[-1]["floor"]
        embed.add_field(
            name=f"Mốc Tầng {lo_f}–{hi_f}", value=_fmt_group(first_half), inline=False
        )
    if second_half:
        lo_f, hi_f = second_half[0]["floor"], second_half[-1]["floor"]
        embed.add_field(
            name=f"Mốc Tầng {lo_f}–{hi_f}", value=_fmt_group(second_half), inline=False
        )
    return embed


def build_abyss_leaderboard_embed(
    guild_name: str,
    season_id: str,
    entries_with_names: list[tuple[dict[str, Any], str]],
    *,
    requester: disnake.abc.User | None = None,
) -> disnake.Embed:
    """Dựng Embed Bảng Xếp Hạng Top 10 Tâm Ma Vực của mùa hiện tại."""
    gd = get_game_data()
    if not entries_with_names:
        desc = f"Chưa có Tu Sĩ nào chinh phục Tâm Ma Vực trong mùa **`{season_id}`**."
    else:
        lines: list[str] = []
        for idx, (entry, uname) in enumerate(entries_with_names[:10], start=1):
            sch = gd.schools.get(entry.get("school_id") or "", {})
            sch_txt = str(sch.get("name", "")).strip() or "Chưa nhập môn"
            realm = entry.get("realm") or {}
            badge = str(realm.get("badge") or "").strip()
            badge_prefix = f"{badge} " if badge else ""
            lines.append(
                f"`#{idx:02d}` **{uname}** — **Tầng {int(entry.get('highest_floor', 50))}** "
                f"*(vượt {int(entry.get('clears_count', 0))} lần)* • "
                f"{badge_prefix}Cấp {int(entry.get('level', 1))} ({sch_txt}) • CL **{int(entry.get('combat_power', 0)):,}**"
            )
        desc = "\n".join(lines)

    return make_embed(
        title=f"BXH Tâm Ma Vực (Mùa {season_id}) — {guild_name}",
        description=truncate(desc, 4000),
        color=Theme.GOLD,
        footer="Xếp hạng theo Tầng cao nhất mùa hiện tại (bằng tầng ưu tiên đạt sớm hơn)",
        requester=requester,
    )


def build_abyss_battle_embed(
    author_name: str,
    sess: dict[str, Any],
) -> disnake.Embed:
    """Dựng Embed chiến đấu nhiều đợt theo lượt của Tâm Ma Vực (hiển thị Tầng N, Đợt X/Y và Thiên Kiếp)."""
    gd = get_game_data()
    st: BattleState = sess["state"]
    p = st.player
    b = st.enemy
    floor = int(sess.get("floor") or getattr(st, "abyss_floor", 51) or 51)
    wave_idx = int(getattr(st, "wave_index", 1) or 1)
    total_waves = int(getattr(st, "total_waves", 1) or 1)

    raw_affixes = sess.get("affixes") or getattr(st, "abyss_affixes", None) or []
    affixes = _resolve_affix_dicts(raw_affixes, gd)
    affix_line = (
        "**Thiên Kiếp:** "
        + " • ".join(
            f"**{a['name']}** *({a.get('short') or a.get('description', '')})*"
            for a in affixes
        )
        if affixes
        else ""
    )

    enemy_tags: list[str] = []
    if b.shield > 0:
        enemy_tags.append(f"Khiên {b.shield:,}")
    if b.reflect_turns > 0:
        enemy_tags.append(f"Phản đòn ({b.reflect_turns})")
    if b.mechanic_code == "tam_dau":
        heads = 1 + int(b.mechanic_data.get("extra_heads", 0))
        enemy_tags.append(f"{heads} đầu")
    if st.player_turn >= st.enrage_turn:
        enemy_tags.append("Cuồng Nộ!")
    for d in b.dots:
        lbl = "Bỏng" if d.kind == "burn" else "Độc"
        enemy_tags.append(f"{lbl} ({d.turns})")
    enemy_tag_str = (" • " + " • ".join(enemy_tags)) if enemy_tags else ""

    lines: list[str] = []
    if affix_line:
        lines.append(affix_line)
    lines.append(
        f"**[Đợt {wave_idx}/{total_waves}] {b.name}** {hp_bar(b.cur_hp, b.max_hp)} **{b.cur_hp:,} / {b.max_hp:,}**{enemy_tag_str}"
    )
    if st.boss_charging and st.status == "active":
        lines.append(
            "**[Cảnh báo] Kẻ địch đang Tụ Lực! Đòn kế tiếp gây 200% sát thương.**"
        )

    sch = gd.schools.get(p.school_id) if p.school_id else None
    sch_name = sch["name"] if sch else "Tu Sĩ"
    w_txt = ""
    if p.weapon_id and p.weapon_id in gd.weapons:
        w = gd.weapons[p.weapon_id]
        w_txt = f" • {w['name']}" + (" (Song Thủ)" if p.two_handed else "")

    p_tags = [f"Khiên **{p.shield:,}**"]
    if p.school_id == "vo_phu":
        p_tags.append(f"Quyền Ý **{p.stacks}/5**")
    elif p.school_id == "binh_gia":
        p_tags.append(f"Sát Khí **{p.stacks}/5**")
    if p.puppets:
        alive_p = [pup for pup in p.puppets if pup.cur_hp > 0]
        if alive_p:
            p_tags.append(f"Khôi Lỗi **{alive_p[0].cur_hp:,} SL**")

    dai_avail = (
        0 if p.big_potion_used else min(1, int(sess.get("shop_dai_hoan_dan", 0)))
    )
    dai_note = " *(đã dùng)*" if p.big_potion_used else ""
    ai_item_on = bool(sess.get("auto_use_items", True))
    lines.extend(
        [
            "",
            f"**{author_name}** — {sch_name} Cấp {p.level}{w_txt}",
            f"Sinh Lực {hp_bar(p.cur_hp, p.max_hp)} **{p.cur_hp:,} / {p.max_hp:,}** • "
            + " • ".join(p_tags),
            f"Hồi Huyết Đan: **{p.potions_left}/3** • Đại Hoàn Đan: **{dai_avail}/1**{dai_note} • AI dùng đồ: **{'BẬT' if ai_item_on else 'TẮT'}**",
        ]
    )

    recent_logs = (
        st.logs[-6:]
        if st.status != "active"
        else (st.last_turn_logs[-6:] if st.last_turn_logs else st.logs[-6:])
    )
    if recent_logs:
        lines.append("\n" + "\n".join(f"• {lg}" for lg in recent_logs))

    color = Theme.GAME
    title_suffix = (
        f"Lượt {min(st.player_turn, st.max_player_turns)}/{st.max_player_turns}"
    )
    if st.status == "won":
        color = Theme.SUCCESS
        title_suffix = "CHINH PHỤC THÀNH CÔNG!"
    elif st.status == "lost":
        color = Theme.ERROR
        title_suffix = "THẤT BẠI"
    elif st.status == "fled":
        color = Theme.WARNING
        title_suffix = "ĐÃ RÚT LUI"

    embed = make_embed(
        title=f"Tâm Ma Vực Tầng {floor} • Đợt {wave_idx}/{total_waves} • {title_suffix}",
        description=truncate("\n".join(lines), 4000),
        color=color,
        footer=f"Mùa {sess.get('season_id', '—')} • Phiên #{str(sess.get('id', ''))[:8]} • Tự động AI nếu treo máy quá 60 giây",
    )

    settlement = sess.get("settlement")
    if settlement:
        if settlement.get("won"):
            fc_badge = (
                "**[Thưởng Vượt Lần Đầu Mùa Này]**\n"
                if settlement.get("first_season_clear")
                else ""
            )
            lvt_txt = (
                f" • **+{int(settlement['linh_van_thach_gained']):,} Linh Văn Thạch**"
                if int(settlement.get("linh_van_thach_gained", 0)) > 0
                else ""
            )
            shard_txt = (
                f" • **+{int(settlement['shards_gained'])} Mảnh Thiên Đạo**"
                if int(settlement.get("shards_gained", 0)) > 0
                else ""
            )
            drop_lines = [
                f"• {format_item_label(it, include_short_id=True)} *(iLv {it['ilv']})*"
                + format_auto_equip_drop_tag(it)
                for it in (settlement.get("kept_items") or [])
            ]
            for it, dust, _ in settlement.get("auto_dismantled") or []:
                drop_lines.append(
                    f"• {format_item_label(it)} → tự Luyện Hóa (**+{dust} Linh Trần**)"
                )
            rec_txt = f"\nKỷ lục Tâm Ma Vực mùa này: **Tầng {settlement.get('new_highest_floor', floor)}**"
            drop_block = ("\n" + "\n".join(drop_lines)) if drop_lines else ""
            embed.add_field(
                name="Chiến Lợi Phẩm Tâm Ma Vực",
                value=truncate(
                    f"{fc_badge}**+{int(settlement.get('tuvi_gained', 0)):,} Tu Vi** • "
                    f"**+{fmt_coins(int(settlement.get('sc_gained', 0)))}** • "
                    f"**+{int(settlement.get('stones_gained', 0))} Huyền Thiết**{lvt_txt}{shard_txt}"
                    f"{drop_block}"
                    f"\nBảo hiểm Cam: `{settlement.get('cam_pity_after', 0)}/80`{rec_txt}",
                    1020,
                ),
                inline=False,
            )
        else:
            raw_refund = settlement.get("refund_pct")
            if raw_refund is None:
                raw_cfg = config.get_nested("PVE_CONFIG.loss_stamina_refund_pct", 50)
                refund_pct = 50 if raw_cfg is None else int(raw_cfg)
            else:
                refund_pct = int(raw_refund)
            embed.add_field(
                name="Kết Quả",
                value=f"Không tổn thất Tu Vi hay SC • Đã hoàn lại **+{int(settlement.get('stamina_refunded', 0))} Linh Lực** ({refund_pct}%).",
                inline=False,
            )

    return embed


class AbyssBattleView(disnake.ui.View):
    """Bảng điều khiển trận đánh nhiều đợt Tâm Ma Vực theo lượt (cùng bố cục tiện dụng như BossBattleView)."""

    def __init__(
        self,
        cog: PveAbyss,
        guild_id: int,
        author: disnake.abc.User,
        sess: dict[str, Any],
    ):
        super().__init__(timeout=600.0)
        self.cog = cog
        self.guild_id = int(guild_id)
        self.author = author
        self.sess = sess
        self._rebuild_components()

    def _rebuild_components(self) -> None:
        self.clear_items()
        st: BattleState = self.sess["state"]
        if st.status != "active":
            return

        gd = get_game_data()
        p = st.player
        sid = self.sess["id"]
        turn = st.player_turn

        # Hàng 0: Đánh · Binh Khí Kỹ · Phụ Khí Kỹ · Thần Thông · Thủ Thế
        self._add_action_btn(
            "Đánh",
            disnake.ButtonStyle.primary,
            f"pve:abyss:{sid}:{turn}:basic",
            "basic",
            row=0,
        )

        if p.weapon_id and p.weapon_id in gd.weapons:
            w_sk = gd.weapons[p.weapon_id]["skill"]
            w_lbl = (
                f"{w_sk['name']} ({p.weapon_cd})" if p.weapon_cd > 0 else w_sk["name"]
            )
            self._add_action_btn(
                w_lbl[:80],
                disnake.ButtonStyle.primary,
                f"pve:abyss:{sid}:{turn}:weapon_skill",
                "weapon_skill",
                disabled=p.weapon_cd > 0,
                row=0,
            )

        if not p.two_handed and p.offhand_id and p.offhand_id in gd.offhands:
            o_sk = gd.offhands[p.offhand_id]["skill"]
            o_lbl = (
                f"{o_sk['name']} ({p.offhand_cd})" if p.offhand_cd > 0 else o_sk["name"]
            )
            self._add_action_btn(
                o_lbl[:80],
                disnake.ButtonStyle.secondary,
                f"pve:abyss:{sid}:{turn}:offhand_skill",
                "offhand_skill",
                disabled=p.offhand_cd > 0,
                row=0,
            )

        if p.school_id and p.school_id in gd.schools and p.school_id != "phu_luc":
            sig = gd.schools[p.school_id]["signature"]
            s_lbl = f"{sig['name']} ({p.sig_cd})" if p.sig_cd > 0 else sig["name"]
            self._add_action_btn(
                s_lbl[:80],
                disnake.ButtonStyle.success,
                f"pve:abyss:{sid}:{turn}:signature",
                "signature",
                disabled=p.sig_cd > 0,
                row=0,
            )

        self._add_action_btn(
            "Thủ Thế",
            disnake.ButtonStyle.secondary,
            f"pve:abyss:{sid}:{turn}:guard",
            "guard",
            row=0,
        )

        # Hàng 1 (Phù Lục Sư): Select Phù
        next_row = 1
        if p.school_id == "phu_luc":
            talis_cfg = gd.schools["phu_luc"]["signature"]["talismans"]
            avail_opts: list[disnake.SelectOption] = []
            for tk, tinfo in talis_cfg.items():
                if p.talismans.get(tk, 0) > 0:
                    avail_opts.append(
                        disnake.SelectOption(
                            label=tinfo["name"][:100],
                            value=tk,
                            description=tinfo["description"][:100],
                        )
                    )
            if avail_opts and p.talisman_cd == 0:
                sel = disnake.ui.StringSelect(
                    placeholder="Phù Lục Bảo Hạp — Chọn lá phù để xuất chiêu...",
                    options=avail_opts[:25],
                    custom_id=f"pve:abyss:{sid}:{turn}:talisman_select",
                    row=1,
                )
                sel.callback = self._make_action_cb("signature", select_talisman=True)
                self.add_item(sel)
            else:
                wait_txt = (
                    f"Phù Lục Bảo Hạp (hồi {p.talisman_cd})"
                    if p.talisman_cd > 0
                    else "Phù Lục Bảo Hạp (chờ vẽ phù)"
                )
                self._add_action_btn(
                    wait_txt[:80],
                    disnake.ButtonStyle.success,
                    f"pve:abyss:{sid}:{turn}:sig_disabled",
                    "signature",
                    disabled=True,
                    row=1,
                )
            next_row = 2

        # Hàng cuối: Hồi Huyết Đan · Đại Hoàn Đan · Tự động · AI dùng đồ · Rút lui
        self._add_action_btn(
            f"Hồi Huyết Đan ({p.potions_left})",
            disnake.ButtonStyle.success,
            f"pve:abyss:{sid}:{turn}:potion",
            "potion",
            disabled=p.potions_left <= 0,
            row=next_row,
        )
        dai_avail = (
            0
            if p.big_potion_used
            else min(1, int(self.sess.get("shop_dai_hoan_dan", 0)))
        )
        self._add_action_btn(
            f"Đại Hoàn Đan ({dai_avail})",
            disnake.ButtonStyle.success,
            f"pve:abyss:{sid}:{turn}:big_potion",
            "big_potion",
            disabled=(dai_avail <= 0),
            row=next_row,
        )
        self._add_action_btn(
            "Tự động",
            disnake.ButtonStyle.secondary,
            f"pve:abyss:{sid}:{turn}:auto",
            "auto",
            row=next_row,
        )

        ai_item_on = bool(self.sess.get("auto_use_items", True))
        toggle_item_btn = disnake.ui.Button(
            label=f"AI dùng đồ: {'BẬT' if ai_item_on else 'TẮT'}",
            style=disnake.ButtonStyle.success
            if ai_item_on
            else disnake.ButtonStyle.secondary,
            custom_id=f"pve:abyss:{sid}:{turn}:toggle_auto_items",
            row=next_row,
        )
        toggle_item_btn.callback = self._on_toggle_auto_use_items
        self.add_item(toggle_item_btn)

        self._add_action_btn(
            "Rút lui",
            disnake.ButtonStyle.danger,
            f"pve:abyss:{sid}:{turn}:flee",
            "flee",
            row=next_row,
        )

    def _add_action_btn(
        self,
        label: str,
        style: disnake.ButtonStyle,
        custom_id: str,
        action: str,
        *,
        disabled: bool = False,
        row: int = 0,
    ) -> None:
        btn = disnake.ui.Button(
            label=label, style=style, custom_id=custom_id, disabled=disabled, row=row
        )
        btn.callback = self._make_action_cb(action)
        self.add_item(btn)

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.author.id:
            await interaction.response.send_message(
                embed=warning_embed(
                    "Không phải trận đấu của bạn",
                    "Chỉ người khiêu chiến Tâm Ma Vực mới điều khiển được.",
                    use_now=False,
                ),
                ephemeral=True,
            )
            return False
        return True

    def _make_action_cb(self, action: str, *, select_talisman: bool = False):
        # Gắn lượt vào nút ngay khi dựng bảng, trước khi callback phải chờ khóa.
        expected_turn = self.sess["turn"]

        async def _cb(interaction: disnake.MessageInteraction):
            chosen = (
                interaction.values[0]
                if select_talisman and interaction.values
                else None
            )
            await self._dispatch(interaction, action, chosen, expected_turn)

        return _cb

    async def _on_toggle_auto_use_items(
        self, interaction: disnake.MessageInteraction
    ) -> None:
        lock = get_pve_user_lock(self.guild_id, self.author.id)
        async with lock:
            if self.sess.get("status") != "active":
                await interaction.response.send_message(
                    embed=warning_embed(
                        "Trận đã kết thúc", "Trận Tâm Ma Vực này đã kết thúc rồi."
                    ),
                    ephemeral=True,
                )
                return
            cur_on = bool(self.sess.get("auto_use_items", True))
            next_val = "off" if cur_on else "on"
            try:
                await asyncio.to_thread(
                    self.cog.pve_db.update_character_settings,
                    self.guild_id,
                    self.author.id,
                    auto_use_items=next_val,
                )
            except (EconomyError, ValueError) as exc:
                await interaction.response.send_message(
                    embed=warning_embed("Không thể cập nhật", str(exc)), ephemeral=True
                )
                return
            self.sess["auto_use_items"] = next_val == "on"
            self._rebuild_components()
            embed = build_abyss_battle_embed(self.author.display_name, self.sess)
            self.cog._touch_active_view(self.sess["id"], self, user_action=True)

        await interaction.response.edit_message(embed=embed, view=self)

    async def _dispatch(
        self,
        interaction: disnake.MessageInteraction,
        action: str,
        talisman: str | None,
        expected_turn: int,
    ) -> None:
        lock = get_pve_user_lock(self.guild_id, self.author.id)
        async with lock:
            try:
                updated = await asyncio.to_thread(
                    self.cog.pve_db.step_abyss_session,
                    self.guild_id,
                    self.author.id,
                    self.sess["id"],
                    expected_turn,
                    action,
                    talisman=talisman,
                )
            except (EconomyError, ValueError) as exc:
                await interaction.response.send_message(
                    embed=warning_embed("Không thể thực hiện", str(exc)), ephemeral=True
                )
                return

            self.sess.update(updated)
            self._rebuild_components()
            embed = build_abyss_battle_embed(self.author.display_name, self.sess)
            finished = self.sess["status"] != "active"
            if finished:
                self.cog._active_views.pop(self.sess["id"], None)
                self.stop()
            else:
                self.cog._touch_active_view(self.sess["id"], self, user_action=True)

        await interaction.response.edit_message(
            embed=embed, view=None if finished else self
        )
        if finished:
            await self.cog._log_mythic_if_any(
                self.guild_id, self.author, interaction.channel, self.sess
            )


class AbyssHubView(disnake.ui.View):
    """Giao diện Hub Tâm Ma Vực: Chọn tầng đã mở, Khiêu chiến tầng kế, Mốc Thưởng Mùa & BXH mùa."""

    def __init__(
        self,
        cog: PveAbyss,
        guild_id: int,
        author: disnake.abc.User,
        overview: dict[str, Any],
        *,
        mode: str = "hub",
    ):
        super().__init__(timeout=240.0)
        self.cog = cog
        self.guild_id = int(guild_id)
        self.author = author
        self.overview = overview
        self.mode = mode if mode in ("hub", "milestones", "leaderboard") else "hub"
        self.selected_floor: int = max(51, int(overview.get("next_floor", 51)))
        self.selected_milestone_floor: int | None = self._pick_default_milestone()
        self.leaderboard_entries: list[tuple[dict[str, Any], str]] = []
        self.status_note: str | None = None
        self._rebuild_components()

    def _pick_default_milestone(self) -> int | None:
        milestones = self.overview.get("milestones") or []
        if not milestones:
            return None
        highest = int(self.overview.get("highest_floor", 50))
        claimed = {int(x) for x in (self.overview.get("claimed_milestones") or [])}
        for ms in milestones:
            fl = int(ms["floor"])
            if fl <= highest and fl not in claimed:
                return fl
        return int(milestones[0]["floor"])

    def _sync_selections(self) -> None:
        next_floor = max(51, int(self.overview.get("next_floor", 51)))
        if self.selected_floor < 51 or self.selected_floor > next_floor:
            self.selected_floor = next_floor
        milestones = self.overview.get("milestones") or []
        valid_ms = {int(m["floor"]) for m in milestones}
        if self.selected_milestone_floor not in valid_ms:
            self.selected_milestone_floor = self._pick_default_milestone()

    async def _reload_overview(self) -> None:
        self.overview = await asyncio.to_thread(
            self.cog.pve_db.get_abyss_overview, self.guild_id, self.author.id
        )
        self._sync_selections()

    def build_embed(self, guild_name: str = "Server") -> disnake.Embed:
        self._sync_selections()
        if self.mode == "milestones":
            return build_abyss_milestones_embed(
                self.author,
                self.overview,
                selected_floor=self.selected_milestone_floor,
                status_note=self.status_note,
            )
        if self.mode == "leaderboard":
            return build_abyss_leaderboard_embed(
                guild_name,
                str(self.overview.get("season_id") or "—"),
                self.leaderboard_entries,
                requester=self.author,
            )
        return build_abyss_hub_embed(
            self.author,
            self.overview,
            selected_floor=self.selected_floor,
            status_note=self.status_note,
        )

    def _rebuild_components(self) -> None:
        self.clear_items()
        self._sync_selections()

        if self.mode == "milestones":
            milestones = list(self.overview.get("milestones") or [])
            highest = int(self.overview.get("highest_floor", 50))
            claimed = {int(x) for x in (self.overview.get("claimed_milestones") or [])}

            if not milestones:
                ms_opts = [
                    disnake.SelectOption(
                        label="(Không có mốc thưởng mùa)", value="__none__"
                    )
                ]
                ms_disabled = True
            else:
                ms_opts = []
                for ms in milestones[:25]:
                    fl = int(ms["floor"])
                    status = (
                        "Đã nhận"
                        if fl in claimed
                        else ("Có thể nhận!" if fl <= highest else f"Cần Tầng {fl}")
                    )
                    lbl = f"Tầng {fl} — {ms.get('name', '')} [{status}]"[:100]
                    rw = ms.get("rewards") or {}
                    desc = (
                        f"+{int(rw.get('linh_van_thach', 0))} Linh Văn Thạch • "
                        f"+{int(rw.get('manh_thien_dao', 0))} Mảnh Đỏ • +{int(rw.get('sc', 0)):,} SC"
                    )[:100]
                    ms_opts.append(
                        disnake.SelectOption(
                            label=lbl,
                            value=str(fl),
                            description=desc,
                            default=(fl == self.selected_milestone_floor),
                        )
                    )
                ms_disabled = False

            ms_sel = disnake.ui.StringSelect(
                placeholder="Chọn Mốc Thưởng Mùa Tâm Ma Vực...",
                options=ms_opts,
                disabled=ms_disabled,
                row=0,
            )
            ms_sel.callback = self._on_select_milestone
            self.add_item(ms_sel)

            sel_fl = self.selected_milestone_floor
            can_claim = bool(
                sel_fl is not None and sel_fl <= highest and sel_fl not in claimed
            )
            claim_lbl = f"Nhận Mốc Tầng {sel_fl}" if sel_fl else "Nhận Mốc Thưởng"
            claim_btn = disnake.ui.Button(
                label=claim_lbl[:80],
                style=disnake.ButtonStyle.success,
                disabled=(not can_claim),
                row=1,
            )
            claim_btn.callback = self._on_claim_milestone
            self.add_item(claim_btn)

            back_btn = disnake.ui.Button(
                label="◀ Quay lại Tâm Ma Vực",
                style=disnake.ButtonStyle.secondary,
                row=1,
            )
            back_btn.callback = self._on_back_hub
            self.add_item(back_btn)

            close_btn = disnake.ui.Button(
                label="Đóng", style=disnake.ButtonStyle.danger, row=1
            )
            close_btn.callback = self._on_close
            self.add_item(close_btn)
            return

        if self.mode == "leaderboard":
            back_btn = disnake.ui.Button(
                label="◀ Quay lại Tâm Ma Vực",
                style=disnake.ButtonStyle.secondary,
                row=0,
            )
            back_btn.callback = self._on_back_hub
            self.add_item(back_btn)

            ref_btn = disnake.ui.Button(
                label="Làm Mới BXH", style=disnake.ButtonStyle.primary, row=0
            )
            ref_btn.callback = self._on_open_leaderboard
            self.add_item(ref_btn)

            close_btn = disnake.ui.Button(
                label="Đóng", style=disnake.ButtonStyle.danger, row=0
            )
            close_btn.callback = self._on_close
            self.add_item(close_btn)
            return

        # mode == "hub"
        unlocked = bool(self.overview.get("unlocked", False))
        highest = int(self.overview.get("highest_floor", 50))
        next_floor = max(51, int(self.overview.get("next_floor", 51)))
        active_sess = self.overview.get("active_session")

        # Row 0: Chọn tầng đã mở (tối đa 25 options — lấy 25 tầng cao nhất từ next_floor trở xuống)
        if not unlocked:
            floor_opts = [
                disnake.SelectOption(
                    label="Cần hạ Yêu Vương Tầng 50 để mở khóa", value="__none__"
                )
            ]
            floor_disabled = True
        else:
            start_fl = max(51, next_floor - 24)
            floor_opts = []
            for fl in range(next_floor, start_fl - 1, -1):
                is_boss = fl % 5 == 0
                is_new = fl == next_floor and fl > highest
                tag = (
                    " [Tầng Kế]" if is_new else (" [Đã vượt]" if fl <= highest else "")
                )
                kind_txt = "Yêu Vương 3 Đợt" if is_boss else "2 Đợt liên tiếp"
                aff_cnt = 3 if fl >= 70 else 2
                floor_opts.append(
                    disnake.SelectOption(
                        label=f"Tầng {fl}{tag}"[:100],
                        value=str(fl),
                        description=f"{kind_txt} • {aff_cnt} Thiên Kiếp"[:100],
                        default=(fl == self.selected_floor),
                    )
                )
            floor_disabled = False

        fl_sel = disnake.ui.StringSelect(
            placeholder="Chọn tầng Tâm Ma Vực đã mở để khiêu chiến...",
            options=floor_opts[:25],
            disabled=floor_disabled,
            row=0,
        )
        fl_sel.callback = self._on_select_floor
        self.add_item(fl_sel)

        # Row 1: Khiêu chiến Tầng Kế / Tiếp Tục · Đánh Tầng Đã Chọn · Mốc Thưởng Mùa · BXH Tâm Ma Vực
        if active_sess is not None:
            next_btn = disnake.ui.Button(
                label=f"▶ Tiếp Tục Tầng {active_sess['floor']}"[:80],
                style=disnake.ButtonStyle.success,
                row=1,
            )
            next_btn.callback = self._on_challenge_next
            self.add_item(next_btn)
        else:
            next_btn = disnake.ui.Button(
                label=f"Khiêu Chiến Tầng Kế (Tầng {next_floor})"[:80],
                style=disnake.ButtonStyle.success,
                disabled=(not unlocked),
                row=1,
            )
            next_btn.callback = self._on_challenge_next
            self.add_item(next_btn)

        pick_btn = disnake.ui.Button(
            label=f"Đánh Tầng {self.selected_floor}"[:80],
            style=disnake.ButtonStyle.primary,
            disabled=(not unlocked or active_sess is not None),
            row=1,
        )
        pick_btn.callback = self._on_challenge_selected
        self.add_item(pick_btn)

        milestones = self.overview.get("milestones") or []
        claimed = {int(x) for x in (self.overview.get("claimed_milestones") or [])}
        claimable_cnt = sum(
            1
            for m in milestones
            if int(m["floor"]) <= highest and int(m["floor"]) not in claimed
        )
        ms_lbl = (
            f"Mốc Thưởng Mùa ({claimable_cnt} mới)"
            if claimable_cnt > 0
            else "Mốc Thưởng Mùa"
        )
        ms_btn = disnake.ui.Button(
            label=ms_lbl[:80],
            style=disnake.ButtonStyle.success
            if claimable_cnt > 0
            else disnake.ButtonStyle.primary,
            row=1,
        )
        ms_btn.callback = self._on_open_milestones
        self.add_item(ms_btn)

        lb_btn = disnake.ui.Button(
            label="BXH Tâm Ma Vực", style=disnake.ButtonStyle.secondary, row=1
        )
        lb_btn.callback = self._on_open_leaderboard
        self.add_item(lb_btn)

        # Row 2: Làm mới · Đóng
        ref_btn = disnake.ui.Button(
            label="Làm Mới", style=disnake.ButtonStyle.secondary, row=2
        )
        ref_btn.callback = self._on_refresh
        self.add_item(ref_btn)

        close_btn = disnake.ui.Button(
            label="Đóng", style=disnake.ButtonStyle.danger, row=2
        )
        close_btn.callback = self._on_close
        self.add_item(close_btn)

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.author.id:
            await interaction.response.send_message(
                embed=warning_embed(
                    "Không phải bảng của bạn",
                    "Hãy tự gõ `/pve vuc` để mở Tâm Ma Vực riêng.",
                    use_now=False,
                ),
                ephemeral=True,
            )
            return False
        return True

    async def _on_select_floor(self, interaction: disnake.MessageInteraction):
        val = interaction.values[0]
        if val == "__none__":
            await interaction.response.defer()
            return
        try:
            self.selected_floor = int(val)
        except ValueError:
            pass
        self.status_note = None
        self._rebuild_components()
        await interaction.response.edit_message(
            embed=self.build_embed(
                interaction.guild.name if interaction.guild else "Server"
            ),
            view=self,
        )

    async def _start_battle(
        self, interaction: disnake.MessageInteraction, target_floor: int | None
    ):
        if not await ensure_pve_access(interaction):
            return
        if not await record_and_gate_captcha(interaction, self.cog.bot):
            return

        lock = get_pve_user_lock(self.guild_id, self.author.id)
        async with lock:
            try:
                sess = await asyncio.to_thread(
                    self.cog.pve_db.start_or_resume_abyss_session,
                    self.guild_id,
                    self.author.id,
                    floor=target_floor,
                    player_name=self.author.display_name,
                )
            except EconomyError as exc:
                emb = warning_embed("Không thể vào Tâm Ma Vực", str(exc), use_now=False)
                if interaction.response.is_done():
                    await interaction.followup.send(embed=emb, ephemeral=True)
                else:
                    await interaction.response.send_message(embed=emb, ephemeral=True)
                return

        battle_view = AbyssBattleView(self.cog, self.guild_id, self.author, sess)
        embed = build_abyss_battle_embed(self.author.display_name, sess)
        is_active = sess["status"] == "active"

        msg: disnake.Message | None = None
        if interaction.response.is_done():
            try:
                msg = await interaction.followup.send(
                    embed=embed,
                    view=battle_view if is_active else disnake.utils.MISSING,
                    wait=True,
                )
            except TypeError:
                await interaction.followup.send(
                    embed=embed,
                    view=battle_view if is_active else disnake.utils.MISSING,
                )
                msg = getattr(interaction, "message", None)
        else:
            await interaction.response.edit_message(
                embed=embed, view=battle_view if is_active else None
            )
            msg = getattr(interaction, "message", None)

        self.stop()
        if is_active:
            if msg is not None and getattr(interaction, "channel", None) is not None:
                await asyncio.to_thread(
                    self.cog.pve_db.bind_abyss_session_message,
                    sess["id"],
                    interaction.channel.id,
                    msg.id,
                )
            self.cog._touch_active_view(sess["id"], battle_view, msg, user_action=True)
        else:
            battle_view.stop()
            await self.cog._log_mythic_if_any(
                self.guild_id, self.author, interaction.channel, sess
            )
        await announce_session_raid(self.cog.bot, interaction, sess)

    async def _on_challenge_next(self, interaction: disnake.MessageInteraction):
        active_sess = self.overview.get("active_session")
        floor = (
            None
            if active_sess is not None
            else max(51, int(self.overview.get("next_floor", 51)))
        )
        await self._start_battle(interaction, floor)

    async def _on_challenge_selected(self, interaction: disnake.MessageInteraction):
        await self._start_battle(interaction, self.selected_floor)

    async def _on_open_milestones(self, interaction: disnake.MessageInteraction):
        await self._reload_overview()
        self.mode = "milestones"
        self.selected_milestone_floor = self._pick_default_milestone()
        self.status_note = None
        self._rebuild_components()
        await interaction.response.edit_message(
            embed=self.build_embed(
                interaction.guild.name if interaction.guild else "Server"
            ),
            view=self,
        )

    async def _on_select_milestone(self, interaction: disnake.MessageInteraction):
        val = interaction.values[0]
        if val == "__none__":
            await interaction.response.defer()
            return
        try:
            self.selected_milestone_floor = int(val)
        except ValueError:
            pass
        self.status_note = None
        self._rebuild_components()
        await interaction.response.edit_message(
            embed=self.build_embed(
                interaction.guild.name if interaction.guild else "Server"
            ),
            view=self,
        )

    async def _on_claim_milestone(self, interaction: disnake.MessageInteraction):
        if not await ensure_pve_access(interaction):
            return
        if self.selected_milestone_floor is None:
            await interaction.response.defer()
            return
        lock = get_pve_user_lock(self.guild_id, self.author.id)
        async with lock:
            try:
                res = await asyncio.to_thread(
                    self.cog.pve_db.claim_abyss_milestone,
                    self.guild_id,
                    self.author.id,
                    int(self.selected_milestone_floor),
                )
            except EconomyError as exc:
                await interaction.response.send_message(
                    embed=warning_embed("Không thể nhận mốc", str(exc)), ephemeral=True
                )
                return
            await self._reload_overview()

        ms = res.get("milestone") or {
            "floor": res.get("milestone_floor"),
            "rewards": res.get("rewards") or {},
        }
        self.status_note = f"**[Đã Nhận Mốc Tầng {res['milestone_floor']}!]** {_format_milestone_rewards(ms)}"
        self.selected_milestone_floor = self._pick_default_milestone()
        self._rebuild_components()
        await interaction.response.edit_message(
            embed=self.build_embed(
                interaction.guild.name if interaction.guild else "Server"
            ),
            view=self,
        )

    async def _on_open_leaderboard(self, interaction: disnake.MessageInteraction):
        season_id = self.overview.get("season_id")
        board = await asyncio.to_thread(
            self.cog.pve_db.get_abyss_leaderboard, self.guild_id, 10, season_id
        )
        entries_with_names: list[tuple[dict[str, Any], str]] = []
        for entry in board:
            uname = await resolve_user_display_name(
                self.cog.bot, interaction.guild, entry["user_id"]
            )
            entries_with_names.append((entry, uname))
        self.leaderboard_entries = entries_with_names
        self.mode = "leaderboard"
        self.status_note = None
        self._rebuild_components()
        await interaction.response.edit_message(
            embed=self.build_embed(
                interaction.guild.name if interaction.guild else "Server"
            ),
            view=self,
        )

    async def _on_back_hub(self, interaction: disnake.MessageInteraction):
        await self._reload_overview()
        self.mode = "hub"
        self.status_note = None
        self._rebuild_components()
        await interaction.response.edit_message(
            embed=self.build_embed(
                interaction.guild.name if interaction.guild else "Server"
            ),
            view=self,
        )

    async def _on_refresh(self, interaction: disnake.MessageInteraction):
        await self._reload_overview()
        self.status_note = "Đã cập nhật dữ liệu Tâm Ma Vực mới nhất."
        self._rebuild_components()
        await interaction.response.edit_message(
            embed=self.build_embed(
                interaction.guild.name if interaction.guild else "Server"
            ),
            view=self,
        )

    async def _on_close(self, interaction: disnake.MessageInteraction):
        disable_all_buttons(self)
        await interaction.response.edit_message(view=self)
        self.stop()


class PveAbyss(commands.Cog):
    """Tâm Ma Vực Endgame theo lượt nhiều đợt (gọi qua `/pve vuc`, không đăng ký slash command gốc mới)."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.pve_db = get_pve_db()
        # session_id -> (user_last_act_ts, last_step_ts, view, message)
        self._active_views: dict[
            str, tuple[float, float, AbyssBattleView, disnake.Message | None]
        ] = {}

    async def cog_load(self):
        self.afk_watchdog_loop.start()

    def cog_unload(self):
        self.afk_watchdog_loop.cancel()

    def _touch_active_view(
        self,
        session_id: str,
        view: AbyssBattleView,
        message: disnake.Message | None = None,
        *,
        user_action: bool = True,
    ) -> None:
        now = time.time()
        old = self._active_views.get(session_id)
        if old is not None and old[2] is not view:
            old[2].stop()
        user_last = now if (user_action or old is None) else old[0]
        msg = message if message is not None else (old[3] if old else None)
        self._active_views[session_id] = (user_last, now, view, msg)

    def clear_user_active_view(self, guild_id: int, user_id: int) -> None:
        """Dừng và gỡ mọi AbyssBattleView đang mở của người chơi (dùng khi admin reset nhân vật)."""
        gid, uid = int(guild_id), int(user_id)
        for sid, (_, _, view, _) in list(self._active_views.items()):
            if int(view.guild_id) == gid and int(view.author.id) == uid:
                self._active_views.pop(sid, None)
                view.stop()

    @tasks.loop(seconds=20)
    async def afk_watchdog_loop(self):
        """Treo máy 60s -> AI đánh lượt hiện tại (`auto_step`); treo máy 180s -> AI đánh hết trận (`auto`)."""
        if not self.bot.is_ready() or not self._active_views:
            return
        now = time.time()
        for sid, (user_last_ts, last_step_ts, view, msg) in list(
            self._active_views.items()
        ):
            if (now - last_step_ts) < 60.0:
                continue
            lock = get_pve_user_lock(view.guild_id, view.author.id)
            finished = False
            embed: disnake.Embed | None = None
            async with lock:
                cur_entry = self._active_views.get(sid)
                if cur_entry is None or cur_entry[2] is not view:
                    continue
                if (time.time() - cur_entry[1]) < 60.0:
                    continue
                full_auto = (time.time() - cur_entry[0]) >= 180.0
                try:
                    act = "auto" if full_auto else "auto_step"
                    updated = await asyncio.to_thread(
                        self.pve_db.step_abyss_session,
                        view.guild_id,
                        view.author.id,
                        sid,
                        view.sess["turn"],
                        act,
                    )
                except Exception:
                    self._active_views.pop(sid, None)
                    view.stop()
                    continue

                view.sess.update(updated)
                view._rebuild_components()
                embed = build_abyss_battle_embed(view.author.display_name, view.sess)
                finished = view.sess["status"] != "active"
                if finished:
                    self._active_views.pop(sid, None)
                    view.stop()
                else:
                    self._active_views[sid] = (
                        cur_entry[0],
                        time.time(),
                        view,
                        cur_entry[3],
                    )
                    msg = cur_entry[3]

            if msg is not None and embed is not None:
                try:
                    await msg.edit(embed=embed, view=None if finished else view)
                except disnake.HTTPException:
                    pass
            if finished:
                await self._log_mythic_if_any(
                    view.guild_id, view.author, getattr(msg, "channel", None), view.sess
                )

    async def _log_mythic_if_any(
        self,
        guild_id: int,
        author: disnake.abc.User,
        channel: Any,
        sess: dict[str, Any],
    ) -> None:
        settlement = sess.get("settlement") or {}
        for it in settlement.get("kept_items") or []:
            if it.get("rarity") == "do":
                await emit_log(
                    self.bot,
                    guild_id=guild_id,
                    category="economy",
                    action="pve_mythic_drop",
                    actor=author,
                    channel=channel,
                    title="Thiên Đạo Pháp Bảo Giáng Thế (Tâm Ma Vực)!",
                    summary=f"{author.display_name} đã đoạt được {format_item_label(it)} khi vượt **Tâm Ma Vực Tầng {sess['floor']}**!",
                )

    async def _run_vuc(
        self, inter: disnake.ApplicationCommandInteraction, tang: int | None = None
    ) -> None:
        if tang is not None:
            if not await ensure_pve_access(inter):
                return
            if not await record_and_gate_captcha(inter, self.bot):
                return
            lock = get_pve_user_lock(inter.guild.id, inter.author.id)
            async with lock:
                try:
                    sess = await asyncio.to_thread(
                        self.pve_db.start_or_resume_abyss_session,
                        inter.guild.id,
                        inter.author.id,
                        floor=tang,
                        player_name=inter.author.display_name,
                    )
                except EconomyError as exc:
                    await send_error(inter, str(exc))
                    return

            view = AbyssBattleView(self, inter.guild.id, inter.author, sess)
            embed = build_abyss_battle_embed(inter.author.display_name, sess)
            active_view = view if sess["status"] == "active" else disnake.utils.MISSING

            if inter.response.is_done():
                msg = await inter.followup.send(
                    embed=embed, view=active_view, wait=True
                )
            else:
                await inter.response.send_message(embed=embed, view=active_view)
                try:
                    msg = await inter.original_response()
                except disnake.HTTPException:
                    msg = None

            if sess["status"] == "active":
                if msg is not None:
                    await asyncio.to_thread(
                        self.pve_db.bind_abyss_session_message,
                        sess["id"],
                        inter.channel.id,
                        msg.id,
                    )
                self._touch_active_view(sess["id"], view, msg, user_action=True)
            else:
                view.stop()
                await self._log_mythic_if_any(
                    inter.guild.id, inter.author, inter.channel, sess
                )
            await announce_session_raid(self.bot, inter, sess)
            return

        if not await ensure_pve_access(inter, check_jail=False):
            return
        overview = await asyncio.to_thread(
            self.pve_db.get_abyss_overview, inter.guild.id, inter.author.id
        )
        hub_view = AbyssHubView(
            self, inter.guild.id, inter.author, overview, mode="hub"
        )
        embed = hub_view.build_embed(inter.guild.name if inter.guild else "Server")
        await inter.response.send_message(embed=embed, view=hub_view)


def setup(bot: commands.Bot) -> None:
    bot.add_cog(PveAbyss(bot))
