"""Giao diện Túi Đồ PvE riêng (`/pve tui`) & hiệu ứng khai ấn Bảo Rương kiểu Gacha hiện dần (Genshin-style)."""

from __future__ import annotations

import asyncio
from typing import Any

import disnake

from pve.constants import RARITY_INDEX
from pve.data import get_game_data
from pve.items import compute_item_main_stats, format_item_label, get_item_display_name
from utils.audit_logger import emit_log
from utils.economy_db import EconomyError, fmt_coins
from utils.pve_db import PveDB, get_pve_db
from utils.pve_ui import (
    STAT_LABELS,
    ensure_pve_access,
    format_auto_equip_drop_tag,
    get_pve_user_lock,
)
from utils.ui import Theme, make_embed, warning_embed

CHEST_BADGE_MAP: dict[str, str] = {
    "thien_dao": "🟥",
    "kim": "🟧",
    "cam_ruong_chon_o": "🟧",
    "ngan": "🟪",
    "dong": "🟦",
}

GACHA_RARITY_STYLE: dict[str, dict[str, Any]] = {
    "pham": {
        "color": 0x95A5A6,
        "stars": "★",
        "banner": "PHÀM QUANG HIỂN HIỆN",
        "bar": "`[ ✦ ═══════ ☄ ⬜ ]`",
        "flavor": "Một tia linh quang nhạt vừa hạ xuống pháp đài...",
    },
    "luc": {
        "color": 0x2ECC71,
        "stars": "★★",
        "banner": "LỤC QUANG TỤ HỘI",
        "bar": "`[ ✦ ═══════ ☄ 🟩 ]`",
        "flavor": "Ánh lục bích thanh mát tỏa ra từ cổ rương...",
    },
    "lam": {
        "color": 0x3498DB,
        "stars": "★★★",
        "banner": "LAM TINH QUANG",
        "bar": "`[ ✦ ═══════ ☄ 🟦 ]`",
        "flavor": "Vệt sao băng xanh lam rẽ mây đáp xuống pháp đài...",
    },
    "tim": {
        "color": 0x9B59B6,
        "stars": "★★★★",
        "banner": "TỬ TINH LƯU QUANG!",
        "bar": "`[ ✦ ════════ ☄ 🟪 ]`",
        "flavor": "Tử quang rực rỡ quét ngang tầng mây Trấn Yêu Tháp!",
    },
    "cam": {
        "color": 0xF1C40F,
        "stars": "★★★★★",
        "banner": "KIM QUANG GIÁNG THẾ!",
        "bar": "`[ ✨ ══════════ ☄ 🟧 ✨ ]`",
        "flavor": "Tử quang chợt biến sắc — **KIM QUANG VẠN TRƯỢNG** bùng nổ rọi sáng cả Trấn Yêu Tháp!",
    },
    "do": {
        "color": 0xE74C3C,
        "stars": "★★★★★★",
        "banner": "THIÊN ĐẠO CHÍ TÔN GIÁNG THẾ!",
        "bar": "`[ 🔥 ══════════ ☄ 🟥 🔥 ]`",
        "flavor": "Thiên địa rung chuyển! Tử quang hóa thành **HUYẾT QUANG THIÊN ĐẠO** rực cháy khắp chân trời!",
    },
}

DEFAULT_GACHA_FRAME_DELAY_SEC = 0.95


def _short_main_stats(item: dict[str, Any]) -> str:
    stats = compute_item_main_stats(item)
    parts: list[str] = []
    for k, v in stats.items():
        lbl = STAT_LABELS.get(k, k)
        if k in ("crit", "cdmg"):
            parts.append(f"+{v:.1f}% {lbl}")
        else:
            parts.append(f"+{round(v):,} {lbl}")
    return " • ".join(parts)


def build_pve_inventory_embed(
    target: disnake.abc.User,
    inv_state: dict[str, Any],
    *,
    requester: disnake.abc.User | None = None,
    selected_chest_id: str | None = None,
    status_note: str | None = None,
) -> disnake.Embed:
    """Dựng Embed Túi Đồ PvE riêng biệt với `/inv` Economy và `/phapbao kho`."""
    gd = get_game_data()
    total_chests = int(inv_state.get("total_chests", 0))
    res = inv_state["resources"]
    shop = inv_state["shop_items"]

    note_prefix = f"{status_note}\n\n" if status_note else ""
    header = (
        f"{note_prefix}"
        f"Linh Lực: **{inv_state['stamina']}/{inv_state['stamina_max']}** • "
        f"Bảo hiểm Cam: **{inv_state['cam_pity']}/80** • "
        f"Kho Pháp Bảo: **{inv_state['inv_count']}/{inv_state['inv_cap']}**"
    )

    embed = make_embed(
        title=f"Túi Đồ PvE — {target.display_name}",
        description=header,
        color=Theme.GOLD if total_chests > 0 else Theme.PRIMARY,
        thumbnail=target.display_avatar.url
        if hasattr(target, "display_avatar")
        else None,
        footer="Túi PvE riêng biệt với /inv • Chọn rương bên dưới để khai ấn Gacha • Trang bị xem tại /phapbao kho",
        requester=requester or target,
    )

    chest_lines: list[str] = []
    for c in inv_state["chests"]:
        cnt = int(c["count"])
        if cnt <= 0:
            continue
        cid = c["chest_id"]
        badge = CHEST_BADGE_MAP.get(cid, "📦")
        marker = "▶ " if cid == selected_chest_id else "  "
        lv_txt = ""
        if c["min_level"] > 0:
            lv_txt = (
                f" *(Cấp {c['min_level']})*"
                if c["min_level"] == c["max_level"]
                else f" *(Cấp {c['min_level']}–{c['max_level']})*"
            )
        mult_txt = (
            f" **[×{c['max_mult']:.1f}]**"
            if float(c.get("max_mult", 1.0)) > 1.0
            else ""
        )
        slot_txt = ""
        if cid == "cam_ruong_chon_o" and c.get("chosen_slots"):
            parts = [
                f"{gd.slots[sl]['name']} ×{q}"
                for sl, q in c["chosen_slots"].items()
                if sl in gd.slots
            ]
            if parts:
                slot_txt = f" — {', '.join(parts)}"
        chest_lines.append(
            f"{marker}{badge} **{c['name']}** `x{cnt}`{lv_txt}{mult_txt}{slot_txt}"
        )

    if chest_lines:
        embed.add_field(
            name=f"1. Bảo Rương Chưa Mở ({total_chests} rương)",
            value="\n".join(chest_lines),
            inline=False,
        )
    else:
        embed.add_field(
            name="1. Bảo Rương Chưa Mở (0 rương)",
            value="*(Hiện chưa có Bảo Rương nào. Tham gia `/hungthu xem` hoặc đổi Cam Bảo Rương ở `/pve conghien` để tích trữ!)*",
            inline=False,
        )

    embed.add_field(
        name="2. Tài Nguyên Lò Rèn & Tông Môn",
        value=(
            f"• **Huyền Thiết:** `{res['huyen_thiet']:,}` *(Cường Hóa)* • **Linh Trần:** `{res['linh_tran']:,}` *(Tẩy Luyện / Kế Thừa)*\n"
            f"• **Linh Văn Thạch:** `{int(res.get('linh_van_thach', 0)):,}` *(Tế Luyện / Khắc Linh Văn)* • **Mảnh Thiên Đạo:** `{res['manh_thien_dao']}/15` *(`/pve luyenche`)*\n"
            f"• **Điểm Cống Hiến:** `{res['cong_hien']:,}` *(`/pve conghien`)* • **Hồi Linh Đan (Tông Môn):** `{res['hoi_linh_dan']}` • **Hộ Phù (+13→+15):** `{res['ho_phu']}`"
        ),
        inline=False,
    )

    embed.add_field(
        name="3. Đan Dược & Phù Chú PvE (Shop)",
        value=(
            f"• **Đại Hoàn Đan:** `{shop['pve_dai_hoan_dan']}` *(dùng trong `/pve khieuchien`)*\n"
            f"• **Thiên Công Phù:** `{shop['pve_thien_cong_phu']}` *(+5% tỉ lệ `/phapbao kho`)*\n"
            f"• **Hồi Linh Đan (Shop):** `{shop['pve_hoi_linh_dan']}` *(`/use`)* • **Chuyển Tu Đan:** `{shop['pve_chuyen_tu_dan']}` *(`/use`)*"
        ),
        inline=False,
    )
    return embed


def _collect_ordered_reveal_entries(res: dict[str, Any]) -> list[dict[str, Any]]:
    """Sắp xếp toàn bộ Pháp Bảo rơi ra theo độ kịch tính tăng dần để món hiếm nhất xuất hiện sau cùng."""
    entries: list[dict[str, Any]] = []
    for it in res.get("kept_items") or []:
        entries.append({"item": it, "dismantled": False, "dust": 0, "reason": ""})
    for it, dust, reason in res.get("auto_dismantled") or []:
        entries.append(
            {"item": it, "dismantled": True, "dust": int(dust), "reason": str(reason)}
        )

    def _excitement_key(entry: dict[str, Any]) -> tuple[int, int, int, int]:
        it = entry["item"]
        r_idx = RARITY_INDEX.get(str(it.get("rarity", "pham")), 0)
        special = 2 if it.get("unique_id") else (1 if it.get("set_id") else 0)
        kept_rank = 0 if entry["dismantled"] else 1
        return (r_idx, special, kept_rank, int(it.get("ilv", 1)))

    entries.sort(key=_excitement_key)
    return entries


def _format_reveal_entry_line(
    entry: dict[str, Any], *, include_short_id: bool = True
) -> str:
    it = entry["item"]
    if entry["dismantled"]:
        why = "kho đầy" if entry["reason"] == "inventory_full" else "tự Luyện Hóa"
        return f"• {format_item_label(it)} *(iLv {it['ilv']})* → {why} (**+{entry['dust']} Linh Trần**)"
    auto_tag = format_auto_equip_drop_tag(it)
    return f"• {format_item_label(it, include_short_id=include_short_id)} *(iLv {it['ilv']})*{auto_tag}"


def build_gacha_animation_frames(
    author: disnake.abc.User,
    res: dict[str, Any],
) -> list[disnake.Embed]:
    """Tạo chuỗi khung hình animation khai ấn Bảo Rương kiểu Gacha (tụ linh → sao băng biến sắc → hiện dần vật phẩm)."""
    gd = get_game_data()
    chest_name = str(res["chest_name"])
    opened_cnt = int(res["opened_count"])
    highest = str(res.get("highest_rarity", "lam"))
    style = GACHA_RARITY_STYLE.get(highest, GACHA_RARITY_STYLE["lam"])
    pity_note = "\n\n**[Bảo Hiểm Cam kích hoạt!]**" if res.get("pity_triggered") else ""

    frames: list[disnake.Embed] = []

    # Khung 1: Khai ấn & tụ linh (trung tính tạo hồi hộp)
    frames.append(
        make_embed(
            title=f"✦ Khai Ấn {opened_cnt}× {chest_name}...",
            description=(
                f"Linh ấn cổ xưa trên **{chest_name}** bắt đầu rạn nứt...\n\n"
                "`[ ✦ · · · · · · · · · ]`  *Đang dẫn động tinh quang*"
            ),
            color=0x2C3E50,
            footer="Đang khai ấn Bảo Rương... Xin chờ giây lát",
            requester=author,
        )
    )

    # Khung 2: Sao băng hạ giới — nếu nổ Cam (5★) hoặc Đỏ (6★) sẽ có pha Tử Quang biến sắc sang Kim/Huyết Quang!
    if highest in ("cam", "do"):
        frames.append(
            make_embed(
                title=f"✦ Sao Băng Xé Trời — {opened_cnt}× {chest_name}",
                description=(
                    "Một vệt tinh quang lao vút qua tầng mây Trấn Yêu Tháp...\n\n"
                    "`[ ✦ ✦ ✦ ✦ ✦ ☄ · · · · ]`  *Linh khí chợt chấn động dữ dội!*"
                ),
                color=0x9B59B6,
                footer="Tinh quang đang biến sắc...",
                requester=author,
            )
        )
        frames.append(
            make_embed(
                title=f"{style['stars']} {style['banner']}",
                description=f"{style['flavor']}\n\n{style['bar']}{pity_note}",
                color=int(style["color"]),
                footer=f"Khai ấn {opened_cnt}× {chest_name} • Chuẩn bị lộ diện Pháp Bảo!",
                requester=author,
            )
        )
    else:
        frames.append(
            make_embed(
                title=f"{style['stars']} {style['banner']} — {opened_cnt}× {chest_name}",
                description=f"{style['flavor']}\n\n{style['bar']}",
                color=int(style["color"]),
                footer="Đang hiện dần chiến lợi phẩm...",
                requester=author,
            )
        )

    # Khung 3..K: Hiện dần từng Pháp Bảo (giới hạn tối đa 2 nhịp hiện dần để mượt & an toàn rate-limit Discord)
    ordered = _collect_ordered_reveal_entries(res)
    total_items = len(ordered)
    if total_items == 1:
        frames.append(_build_spotlight_embed(author, chest_name, ordered[0], 1, 1, gd))
    elif total_items == 2:
        frames.append(_build_spotlight_embed(author, chest_name, ordered[0], 1, 2, gd))
        frames.append(_build_spotlight_embed(author, chest_name, ordered[1], 2, 2, gd))
    elif total_items >= 3:
        # Nhịp 1: Hiện nhóm đầu (các món bậc thấp hơn trước)
        first_batch = ordered[:-1]
        batch_rar = max(
            (str(e["item"].get("rarity", "pham")) for e in first_batch),
            key=lambda r_id: RARITY_INDEX.get(r_id, 0),
        )
        b_style = GACHA_RARITY_STYLE.get(batch_rar, GACHA_RARITY_STYLE["lam"])
        shown_lines = [
            _format_reveal_entry_line(e, include_short_id=False)
            for e in first_batch[:8]
        ]
        if len(first_batch) > 8:
            shown_lines.append(f"*...và {len(first_batch) - 8} Pháp Bảo khác.*")
        frames.append(
            make_embed(
                title=f"✦ Lộ Diện ({len(first_batch)}/{total_items}) — {chest_name}",
                description="\n".join(shown_lines)
                + "\n\n*Còn 1 luồng linh quang mạnh nhất đang hiện hình...*",
                color=int(b_style["color"]),
                footer=f"Đang hiện dần chiến lợi phẩm ({len(first_batch)}/{total_items})",
                requester=author,
            )
        )
        # Nhịp 2 (Cao trào): Spotlight riêng món hiếm nhất / xịn nhất!
        frames.append(
            _build_spotlight_embed(
                author, chest_name, ordered[-1], total_items, total_items, gd
            )
        )

    return frames


def _build_spotlight_embed(
    author: disnake.abc.User,
    chest_name: str,
    entry: dict[str, Any],
    idx: int,
    total: int,
    gd: Any,
) -> disnake.Embed:
    """Khung hình cận cảnh cho 1 Pháp Bảo vừa lộ diện (nhấn mạnh sao, loại binh khí, dòng truyền thuyết & tự mặc)."""
    it = entry["item"]
    rar = str(it.get("rarity", "lam"))
    st = GACHA_RARITY_STYLE.get(rar, GACHA_RARITY_STYLE["lam"])
    rcfg = gd.rarities[rar]
    slot_name = gd.slots[it["slot"]]["name"]
    name = get_item_display_name(it)
    stats_txt = _short_main_stats(it)

    lines = [
        f"{st['stars']} **{rcfg['emoji']} {name}** *(iLv {it['ilv']})*",
        f"Vị trí: **{slot_name}** • Phẩm: **{rcfg['name']}**",
        f"Chỉ số chính: **{stats_txt}**",
    ]
    if it.get("unique_id") and it["unique_id"] in gd.uniques:
        u = gd.uniques[it["unique_id"]]
        lines.append(
            f"• *Truyền Thuyết — {u['legendary_name']}:* {u['legendary_description']}"
        )
    elif it.get("set_id") and it["set_id"] in gd.sets:
        lines.append(f"• *Thuộc Bộ Trang Phục:* **Bộ {gd.sets[it['set_id']]['name']}**")

    if entry["dismantled"]:
        why = "kho đầy" if entry["reason"] == "inventory_full" else "tự Luyện Hóa"
        lines.append(f"\n→ {why}: **+{entry['dust']} Linh Trần**")
    elif it.get("auto_equipped"):
        lines.append(f"\n{format_auto_equip_drop_tag(it).strip()}")

    return make_embed(
        title=f"✦ Lộ Diện ({idx}/{total}) — {chest_name}",
        description="\n".join(lines),
        color=int(st["color"]),
        footer=f"Vật phẩm {idx}/{total} • Đang tổng hợp toàn bộ chiến lợi phẩm...",
        requester=author,
    )


def build_chest_result_embed(
    author: disnake.abc.User,
    res: dict[str, Any],
) -> disnake.Embed:
    """Embed tổng kết sau khi hoàn tất animation khai ấn Bảo Rương."""
    highest = str(res.get("highest_rarity", "lam"))
    style = GACHA_RARITY_STYLE.get(highest, GACHA_RARITY_STYLE["lam"])
    opened_cnt = int(res["opened_count"])
    chest_name = str(res["chest_name"])

    reward_parts: list[str] = []
    if res.get("sc_gained", 0) > 0:
        reward_parts.append(f"**+{fmt_coins(res['sc_gained'])}**")
    if res.get("stones_gained", 0) > 0:
        reward_parts.append(f"**+{res['stones_gained']:,} Huyền Thiết**")
    if res.get("shards_gained", 0) > 0:
        reward_parts.append(f"**+{res['shards_gained']:,} Mảnh Thiên Đạo**")
    if res.get("auto_dust", 0) > 0:
        reward_parts.append(f"**+{res['auto_dust']:,} Linh Trần** *(tự Luyện Hóa)*")

    pity_banner = (
        " • **[Bảo Hiểm Cam kích hoạt!]**" if res.get("pity_triggered") else ""
    )
    header_lines = [
        f"{style['stars']} **{style['banner']}**{pity_banner}",
        f"Đã khai ấn **{opened_cnt}× {chest_name}** • Còn lại: **{res['remaining_of_type']}** rương cùng loại *(tổng Túi PvE: {res['total_chests_after']})*",
    ]
    if reward_parts:
        header_lines.append("Tài nguyên: " + " • ".join(reward_parts))

    embed = make_embed(
        title=f"Tổng Kết Khai Ấn — {opened_cnt}× {chest_name}",
        description="\n".join(header_lines),
        color=int(style["color"]),
        footer=(
            f"Ví: {fmt_coins(res['balance_after'])} • Bảo hiểm Cam: {res['cam_pity_after']}/80 • "
            "Xem chi tiết đồ tại /phapbao kho"
        ),
        requester=author,
    )

    ordered_desc = list(reversed(_collect_ordered_reveal_entries(res)))
    drop_lines = [
        _format_reveal_entry_line(e, include_short_id=True) for e in ordered_desc[:12]
    ]
    if len(ordered_desc) > 12:
        drop_lines.append(
            f"*...và {len(ordered_desc) - 12} Pháp Bảo khác đã chuyển vào `/phapbao kho`.*"
        )

    embed.add_field(
        name=f"Pháp Bảo nhận được ({len(ordered_desc)} món)",
        value="\n".join(drop_lines) or "*(Không có trang bị rơi ra)*",
        inline=False,
    )
    return embed


async def _edit_interaction_frame(
    interaction: disnake.MessageInteraction,
    *,
    embed: disnake.Embed,
    view: disnake.ui.View | None,
    is_first: bool,
) -> None:
    if is_first and not interaction.response.is_done():
        await interaction.response.edit_message(embed=embed, view=view)
        return
    try:
        await interaction.edit_original_response(embed=embed, view=view)
    except (AttributeError, disnake.HTTPException):
        msg = getattr(interaction, "message", None)
        if msg is not None and hasattr(msg, "edit"):
            await msg.edit(embed=embed, view=view)


async def play_chest_gacha_open(
    interaction: disnake.MessageInteraction,
    bot: Any,
    guild_id: int,
    author: disnake.abc.User,
    chest_id: str,
    count: int,
    *,
    pve_db: PveDB | None = None,
    delay_sec: float = DEFAULT_GACHA_FRAME_DELAY_SEC,
    seed: int | None = None,
) -> dict[str, Any] | None:
    """Thực thi mở rương nguyên tử trong DB rồi phát chuỗi animation Gacha hiện dần ngay trên tin nhắn."""
    db = pve_db or get_pve_db()
    lock = get_pve_user_lock(guild_id, author.id)
    async with lock:
        try:
            res = await asyncio.to_thread(
                db.open_stored_chests,
                guild_id,
                author.id,
                chest_id,
                count,
                seed=seed,
            )
        except EconomyError as exc:
            await interaction.response.send_message(
                embed=warning_embed("Không thể khai ấn Bảo Rương", str(exc)),
                ephemeral=True,
            )
            return None

    frames = build_gacha_animation_frames(author, res)
    for idx, frame in enumerate(frames):
        try:
            await _edit_interaction_frame(
                interaction, embed=frame, view=None, is_first=(idx == 0)
            )
        except disnake.HTTPException:
            break
        if delay_sec > 0:
            await asyncio.sleep(delay_sec)

    final_embed = build_chest_result_embed(author, res)
    result_view = ChestResultView(
        bot,
        guild_id,
        author,
        chest_id=chest_id,
        remaining_of_type=int(res["remaining_of_type"]),
        pve_db=db,
        delay_sec=delay_sec,
    )
    try:
        await _edit_interaction_frame(
            interaction,
            embed=final_embed,
            view=result_view,
            is_first=(len(frames) == 0),
        )
    except disnake.HTTPException:
        pass

    # Ghi Audit Log nếu nổ Pháp Bảo Đỏ (Thiên Đạo) khi khai ấn rương!
    for it in res.get("kept_items") or []:
        if it.get("rarity") == "do":
            await emit_log(
                bot,
                guild_id=guild_id,
                category="economy",
                action="pve_mythic_drop",
                actor=author,
                channel=getattr(interaction, "channel", None),
                title="Thiên Đạo Pháp Bảo Từ Khai Ấn Bảo Rương!",
                summary=f"{author.display_name} đã khai ấn **{res['chest_name']}** và nhận được {format_item_label(it)}!",
            )

    return res


class ChestResultView(disnake.ui.View):
    """Các nút thao tác nhanh sau khi mở rương xong: Mở tiếp / Quay lại Túi PvE / Kho Pháp Bảo."""

    def __init__(
        self,
        bot: Any,
        guild_id: int,
        author: disnake.abc.User,
        *,
        chest_id: str,
        remaining_of_type: int,
        pve_db: PveDB | None = None,
        delay_sec: float = DEFAULT_GACHA_FRAME_DELAY_SEC,
    ):
        super().__init__(timeout=180.0)
        self.bot = bot
        self.guild_id = guild_id
        self.author = author
        self.chest_id = chest_id
        self.remaining_of_type = int(remaining_of_type)
        self.pve_db = pve_db
        self.delay_sec = delay_sec
        self._busy = False
        self._rebuild_buttons()

    def _rebuild_buttons(self) -> None:
        self.clear_items()
        if self.remaining_of_type >= 1:
            b1 = disnake.ui.Button(
                label=f"Khai Ấn tiếp x1 (còn {self.remaining_of_type})",
                style=disnake.ButtonStyle.success,
                row=0,
            )
            b1.callback = self._on_open_one
            self.add_item(b1)

        if self.remaining_of_type >= 2:
            batch = min(10, self.remaining_of_type)
            bm = disnake.ui.Button(
                label=f"Khai Ấn tiếp x{batch}",
                style=disnake.ButtonStyle.primary,
                row=0,
            )
            bm.callback = self._on_open_multi
            self.add_item(bm)

        back_btn = disnake.ui.Button(
            label="Quay lại Túi PvE", style=disnake.ButtonStyle.secondary, row=0
        )
        back_btn.callback = self._on_back_to_tui
        self.add_item(back_btn)

        equip_btn = disnake.ui.Button(
            label="Kho & Mặc Đồ", style=disnake.ButtonStyle.secondary, row=0
        )
        equip_btn.callback = self._on_open_phapbao
        self.add_item(equip_btn)

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.author.id:
            await interaction.response.send_message(
                embed=warning_embed(
                    "Không phải của bạn",
                    "Hãy gõ `/pve tui` để mở Túi Đồ PvE của riêng mình.",
                    use_now=False,
                ),
                ephemeral=True,
            )
            return False
        return True

    async def _on_open_one(self, interaction: disnake.MessageInteraction):
        if self._busy or not await ensure_pve_access(interaction):
            return
        self._busy = True
        self.stop()
        await play_chest_gacha_open(
            interaction,
            self.bot,
            self.guild_id,
            self.author,
            self.chest_id,
            1,
            pve_db=self.pve_db,
            delay_sec=self.delay_sec,
        )

    async def _on_open_multi(self, interaction: disnake.MessageInteraction):
        if self._busy or not await ensure_pve_access(interaction):
            return
        self._busy = True
        self.stop()
        batch = min(10, max(2, self.remaining_of_type))
        await play_chest_gacha_open(
            interaction,
            self.bot,
            self.guild_id,
            self.author,
            self.chest_id,
            batch,
            pve_db=self.pve_db,
            delay_sec=self.delay_sec,
        )

    async def _on_back_to_tui(self, interaction: disnake.MessageInteraction):
        db = self.pve_db or get_pve_db()
        inv_state = await asyncio.to_thread(
            db.get_pve_inventory, self.guild_id, self.author.id
        )
        view = PveInventoryView(
            self.bot,
            self.guild_id,
            self.author,
            self.author.id,
            inv_state,
            pve_db=db,
            delay_sec=self.delay_sec,
        )
        await interaction.response.edit_message(embed=view.build_embed(), view=view)
        self.stop()

    async def _on_open_phapbao(self, interaction: disnake.MessageInteraction):
        from cogs.PvE.phapbao import PhapBaoInventoryView

        db = self.pve_db or get_pve_db()
        char_state, all_items = await asyncio.to_thread(
            lambda: (
                db.get_character_state(self.guild_id, self.author.id),
                db.list_items(self.guild_id, self.author.id),
            )
        )
        inv_view = PhapBaoInventoryView(
            self.bot,
            self.guild_id,
            self.author,
            char_state,
            all_items,
            mode="trangbi",
            pve_db=db,
        )
        await interaction.response.edit_message(
            embed=inv_view.build_embed(), view=inv_view
        )
        self.stop()


class PveInventoryView(disnake.ui.View):
    """Bảng tương tác Túi Đồ PvE (`/pve tui`): chọn Bảo Rương để khai ấn Gacha, dùng Hồi Linh Đan & mở Kho Pháp Bảo."""

    def __init__(
        self,
        bot: Any,
        guild_id: int,
        target: disnake.abc.User,
        viewer_id: int,
        inv_state: dict[str, Any],
        *,
        pve_db: PveDB | None = None,
        delay_sec: float = DEFAULT_GACHA_FRAME_DELAY_SEC,
    ):
        super().__init__(timeout=180.0)
        self.bot = bot
        self.guild_id = guild_id
        self.target = target
        self.viewer_id = int(viewer_id)
        self.inv_state = inv_state
        self.pve_db = pve_db
        self.delay_sec = delay_sec
        self.status_note: str | None = None
        self.selected_chest_id: str | None = None
        self.selected_chest_id = self._pick_default_chest()
        self._busy = False
        self._rebuild_components()

    @property
    def is_owner(self) -> bool:
        return int(self.target.id) == self.viewer_id

    def _pick_default_chest(self) -> str | None:
        owned = [c for c in self.inv_state.get("chests") or [] if int(c["count"]) > 0]
        if not owned:
            return None
        if self.selected_chest_id and any(
            c["chest_id"] == self.selected_chest_id for c in owned
        ):
            return self.selected_chest_id
        return str(owned[0]["chest_id"])

    def _selected_chest_count(self) -> int:
        if not self.selected_chest_id:
            return 0
        for c in self.inv_state.get("chests") or []:
            if c["chest_id"] == self.selected_chest_id:
                return int(c["count"])
        return 0

    def build_embed(self) -> disnake.Embed:
        return build_pve_inventory_embed(
            self.target,
            self.inv_state,
            requester=self.target if self.is_owner else None,
            selected_chest_id=self.selected_chest_id,
            status_note=self.status_note,
        )

    def _rebuild_components(self) -> None:
        self.clear_items()
        self.selected_chest_id = self._pick_default_chest()
        if not self.is_owner:
            return

        owned = [c for c in self.inv_state.get("chests") or [] if int(c["count"]) > 0]
        if owned:
            opts: list[disnake.SelectOption] = []
            for c in owned:
                cid = str(c["chest_id"])
                badge = CHEST_BADGE_MAP.get(cid, "")
                lv_desc = (
                    f"Cấp {c['min_level']}"
                    if c["min_level"] == c["max_level"]
                    else f"Cấp {c['min_level']}–{c['max_level']}"
                )
                opts.append(
                    disnake.SelectOption(
                        label=f"{badge} {c['name']} (x{c['count']})"[:100].strip(),
                        value=cid,
                        description=f"Đang có {c['count']} rương • {lv_desc}"[:100],
                        default=(cid == self.selected_chest_id),
                    )
                )
            sel = disnake.ui.StringSelect(
                placeholder="Chọn loại Bảo Rương muốn khai ấn...",
                options=opts,
                row=0,
            )
            sel.callback = self._on_select_chest
            self.add_item(sel)

        sel_cnt = self._selected_chest_count()
        btn_open1 = disnake.ui.Button(
            label="Khai Ấn x1",
            style=disnake.ButtonStyle.success,
            disabled=(sel_cnt < 1),
            row=1,
        )
        btn_open1.callback = self._on_open_one
        self.add_item(btn_open1)

        if sel_cnt >= 2:
            batch = min(10, sel_cnt)
            btn_open_many = disnake.ui.Button(
                label=f"Khai Ấn x{batch}",
                style=disnake.ButtonStyle.primary,
                row=1,
            )
            btn_open_many.callback = self._on_open_multi
            self.add_item(btn_open_many)

        pills = int((self.inv_state.get("resources") or {}).get("hoi_linh_dan", 0))
        btn_pill = disnake.ui.Button(
            label=f"Hồi Linh Đan ({pills})",
            style=disnake.ButtonStyle.secondary,
            disabled=(pills <= 0),
            row=1,
        )
        btn_pill.callback = self._on_use_pill
        self.add_item(btn_pill)

        btn_equip = disnake.ui.Button(
            label="Kho Pháp Bảo",
            style=disnake.ButtonStyle.secondary,
            row=1,
        )
        btn_equip.callback = self._on_open_phapbao
        self.add_item(btn_equip)

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.viewer_id:
            await interaction.response.send_message(
                embed=warning_embed(
                    "Không phải bảng của bạn",
                    "Hãy gõ `/pve tui` để mở Túi Đồ PvE riêng.",
                    use_now=False,
                ),
                ephemeral=True,
            )
            return False
        return True

    async def _on_select_chest(self, interaction: disnake.MessageInteraction):
        self.selected_chest_id = interaction.values[0]
        self.status_note = None
        self._rebuild_components()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    async def _on_open_one(self, interaction: disnake.MessageInteraction):
        if self._busy or not self.selected_chest_id:
            return
        if not await ensure_pve_access(interaction):
            return
        self._busy = True
        self.stop()
        await play_chest_gacha_open(
            interaction,
            self.bot,
            self.guild_id,
            self.target,
            self.selected_chest_id,
            1,
            pve_db=self.pve_db,
            delay_sec=self.delay_sec,
        )

    async def _on_open_multi(self, interaction: disnake.MessageInteraction):
        if self._busy or not self.selected_chest_id:
            return
        if not await ensure_pve_access(interaction):
            return
        sel_cnt = self._selected_chest_count()
        if sel_cnt < 2:
            return
        self._busy = True
        self.stop()
        batch = min(10, sel_cnt)
        await play_chest_gacha_open(
            interaction,
            self.bot,
            self.guild_id,
            self.target,
            self.selected_chest_id,
            batch,
            pve_db=self.pve_db,
            delay_sec=self.delay_sec,
        )

    async def _on_use_pill(self, interaction: disnake.MessageInteraction):
        if not await ensure_pve_access(interaction):
            return
        db = self.pve_db or get_pve_db()
        lock = get_pve_user_lock(self.guild_id, interaction.author.id)
        async with lock:
            try:
                await asyncio.to_thread(
                    db.use_pve_resource_hoi_linh_dan,
                    self.guild_id,
                    interaction.author.id,
                )
                self.inv_state = await asyncio.to_thread(
                    db.get_pve_inventory, self.guild_id, interaction.author.id
                )
            except EconomyError as exc:
                await interaction.response.send_message(
                    embed=warning_embed("Không thể sử dụng", str(exc)), ephemeral=True
                )
                return

        self.status_note = f"**Đã dùng Hồi Linh Đan!** Linh Lực hiện tại: **{self.inv_state['stamina']}/{self.inv_state['stamina_max']}**."
        self._rebuild_components()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    async def _on_open_phapbao(self, interaction: disnake.MessageInteraction):
        from cogs.PvE.phapbao import PhapBaoInventoryView

        db = self.pve_db or get_pve_db()
        char_state, all_items = await asyncio.to_thread(
            lambda: (
                db.get_character_state(self.guild_id, interaction.author.id),
                db.list_items(self.guild_id, interaction.author.id),
            )
        )
        inv_view = PhapBaoInventoryView(
            self.bot,
            self.guild_id,
            interaction.author,
            char_state,
            all_items,
            mode="trangbi",
            pve_db=db,
        )
        await interaction.response.edit_message(
            embed=inv_view.build_embed(), view=inv_view
        )
        self.stop()
