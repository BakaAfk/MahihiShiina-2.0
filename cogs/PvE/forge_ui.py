"""Lò Rèn Thống Nhất (`UnifiedForgeView`) — gom toàn bộ Cường Hóa, Tẩy Luyện, Tế Luyện, Khắc Linh Văn, Tinh Luyện Đồ Đỏ, Kế Thừa, Hoán Hình & Luyện Chế Đỏ vào 1 bảng tương tác duy nhất."""

from __future__ import annotations

import asyncio
from typing import Any

import disnake
from disnake.ext import commands

import config
from pve import forge as pve_forge
from pve.constants import RARITY_INDEX
from pve.data import get_game_data
from pve.forge import (
    ForgeError,
    hoanhinh_cost,
    preview_enhance,
    reroll_cost,
    transfer_cost,
)
from pve.items import compute_item_main_stats, format_item_label, get_item_display_name
from utils.audit_logger import emit_log
from utils.economy_db import EconomyError, fmt_coins
from utils.pve_db import get_pve_db
from utils.pve_ui import (
    STAT_LABELS,
    ensure_pve_access,
    get_pve_user_lock,
    record_and_gate_captcha,
)
from utils.ui import (
    Theme,
    disable_all_buttons,
    make_embed,
    truncate,
    warning_embed,
)

FORGE_MODE_SPECS: list[tuple[str, str, str]] = [
    ("cuong_hoa", "1. Cường Hóa (+1 → +15)", "Đập cường hóa +4% chỉ số/cấp, Thiên Công Tích Lũy, Thiên Công Phù & Hộ Phù"),
    ("tay_luyen", "2. Tẩy Luyện & Mài Giũa", "Mài Giũa giữ loại đổi số, hoặc Tẩy Luyện đổi cả loại + số dòng Affix"),
    ("te_luyen", "3. Tế Luyện (iLv 50 & Set → Cam)", "Thăng cấp iLv → 50 (Tím/Cam/Đỏ) & Thăng Phẩm Set Tím → Cam (+15, 4 dòng)"),
    ("khac_linh", "4. Khắc Linh Văn (+12 & Tầng 50)", "Khắc 1 trong 12 Linh Văn chiến đấu hoặc Mài Giũa chỉ số Linh Văn"),
    ("tinh_luyen", "5. Tinh Luyện Đồ Đỏ (Bậc 1 → 5)", "Nâng Thiên Ấn Đồ Đỏ bằng Mảnh Thiên Đạo hoặc dung hợp Đồ Đỏ trùng tên"),
    ("ke_thua_hoan_hinh", "6. Kế Thừa & Hoán Hình", "Chuyển cấp Cường Hóa sang món đang chọn hoặc đổi loại Vũ Khí Chính/Phụ"),
]

FORGE_MODE_IDS: tuple[str, ...] = tuple(m[0] for m in FORGE_MODE_SPECS)


def _forge_cost_mult() -> float:
    raw = config.get_nested("PVE_CONFIG.forge_cost_multiplier", 1.0)
    return 1.0 if raw is None else float(raw)


def _fmt_num(val: float | int) -> str:
    fval = float(val)
    if abs(fval - round(fval)) < 1e-6:
        return f"{int(round(fval))}"
    return f"{fval:.1f}"


def _format_main_stats_short(item: dict[str, Any], school_id: str | None) -> str:
    mains = compute_item_main_stats(item, school_id=school_id, apply_weapon_bonuses=True)
    parts: list[str] = []
    for k, v in mains.items():
        lbl = STAT_LABELS.get(k, k)
        if k in ("crit", "cdmg"):
            parts.append(f"{lbl} {v:.1f}%")
        else:
            parts.append(f"{lbl} {round(v):,}")
    return " • ".join(parts) or "—"


def _format_main_stats_diff(
    before_item: dict[str, Any],
    after_item: dict[str, Any],
    school_id: str | None,
) -> str:
    m1 = compute_item_main_stats(before_item, school_id=school_id, apply_weapon_bonuses=True)
    m2 = compute_item_main_stats(after_item, school_id=school_id, apply_weapon_bonuses=True)
    parts: list[str] = []
    for k in dict.fromkeys([*m1.keys(), *m2.keys()]):
        v1 = float(m1.get(k, 0.0))
        v2 = float(m2.get(k, 0.0))
        lbl = STAT_LABELS.get(k, k)
        if k in ("crit", "cdmg"):
            delta = v2 - v1
            sign = "+" if delta >= 0 else ""
            parts.append(f"{lbl} `{v1:.1f}% → {v2:.1f}%` ({sign}{delta:.1f}%)")
        else:
            r1, r2 = round(v1), round(v2)
            delta = r2 - r1
            sign = "+" if delta >= 0 else ""
            parts.append(f"{lbl} `{r1:,} → {r2:,}` ({sign}{delta:,})")
    return " • ".join(parts) or "—"


def _format_engraving_text(eng: dict[str, Any] | None, gd: Any) -> str:
    if not eng or not eng.get("id"):
        return "*(Chưa khắc Linh Văn)*"
    ecfg = pve_forge.get_engraving_info(eng)
    val = eng.get("val", 0)
    if not ecfg:
        return f"**{eng['id']}** (`+{_fmt_num(val)}`)"
    lo, hi = ecfg.get("range", [0, 0])
    unit = str(ecfg.get("unit", ""))
    val_txt = _fmt_num(val)
    desc = pve_forge.format_engraving_description(eng)
    return f"**{ecfg['name']}** (`{val_txt}{unit}` / khoảng `{lo}–{hi}{unit}`) — {desc}"


def _format_mythic_effect_at_level(gd: Any, unique_id: str, refine_level: int) -> str:
    return pve_forge.format_mythic_refine_description(unique_id, refine_level)


def _sort_items_for_forge(items: list[dict[str, Any]], gd: Any) -> list[dict[str, Any]]:
    """Sắp xếp Pháp Bảo cho dropdown Lò Rèn: đồ đang mặc lên đầu theo thứ tự 7 ô, sau đó theo phẩm/cường hóa/iLv giảm dần."""
    slot_order = list(gd.items_base.get("slot_order") or [])
    slot_rank = {sid: idx for idx, sid in enumerate(slot_order)}

    def _key(it: dict[str, Any]) -> tuple[int, int, int, int, int, int, int, str]:
        equipped = 0 if it.get("equipped") else 1
        s_rank = slot_rank.get(str(it.get("slot")), 99) if equipped == 0 else 0
        r_idx = -RARITY_INDEX.get(str(it.get("rarity", "pham")), 0)
        enh = -int(it.get("enhance", 0))
        ilv = -int(it.get("ilv", 1))
        uniq = -1 if it.get("unique_id") else 0
        set_flag = -1 if it.get("set_id") else 0
        return (equipped, s_rank, r_idx, enh, ilv, uniq, set_flag, str(it.get("id", "")))

    return sorted(items, key=_key)


def _format_costs_line(costs: dict[str, Any], char_state: dict[str, Any]) -> str:
    parts: list[str] = []
    if int(costs.get("sc", 0)) > 0:
        need = int(costs["sc"])
        ok = int(char_state.get("wallet_balance", 0)) >= need
        parts.append(f"**{fmt_coins(need)}**" + ("" if ok else " *(thiếu)*"))
    if int(costs.get("huyen_thiet", 0)) > 0:
        need = int(costs["huyen_thiet"])
        ok = int(char_state.get("huyen_thiet", 0)) >= need
        parts.append(f"**{need:,} Huyền Thiết**" + ("" if ok else " *(thiếu)*"))
    if int(costs.get("linh_tran", 0)) > 0:
        need = int(costs["linh_tran"])
        ok = int(char_state.get("linh_tran", 0)) >= need
        parts.append(f"**{need:,} Linh Trần**" + ("" if ok else " *(thiếu)*"))
    if int(costs.get("linh_van_thach", 0)) > 0:
        need = int(costs["linh_van_thach"])
        ok = int(char_state.get("linh_van_thach", 0)) >= need
        parts.append(f"**{need:,} Linh Văn Thạch**" + ("" if ok else " *(thiếu)*"))
    if int(costs.get("manh_thien_dao", 0)) > 0:
        need = int(costs["manh_thien_dao"])
        ok = int(char_state.get("manh_thien_dao", 0)) >= need
        parts.append(f"**{need:,} Mảnh Thiên Đạo**" + ("" if ok else " *(thiếu)*"))
    return " • ".join(parts) or "Miễn phí"


async def _edit_or_send(interaction: disnake.MessageInteraction, *, embed: disnake.Embed, view: disnake.ui.View | None) -> None:
    if not interaction.response.is_done():
        await interaction.response.edit_message(embed=embed, view=view)
        return
    msg = getattr(interaction, "message", None)
    if msg is not None and hasattr(msg, "edit"):
        try:
            await msg.edit(embed=embed, view=view)
            return
        except disnake.HTTPException:
            pass
    kwargs: dict[str, Any] = {"embed": embed}
    if view is not None:
        kwargs["view"] = view
    await interaction.followup.send(**kwargs)


async def _send_ephemeral_warn(interaction: disnake.MessageInteraction, title: str, message: str) -> None:
    emb = warning_embed(title, message, use_now=False)
    if interaction.response.is_done():
        await interaction.followup.send(embed=emb, ephemeral=True)
    else:
        await interaction.response.send_message(embed=emb, ephemeral=True)


class UnifiedForgeView(disnake.ui.View):
    """Bảng Lò Rèn Thống Nhất — tập trung toàn bộ thao tác rèn/nâng cấp Pháp Bảo trên 1 tin nhắn tương tác."""

    ITEM_PAGE_SIZE = 23

    def __init__(
        self,
        bot: commands.Bot,
        guild_id: int,
        author: disnake.abc.User,
        char_state: dict[str, Any],
        all_items: list[dict[str, Any]],
        *,
        initial_item_id: str | None = None,
        initial_mode: str = "cuong_hoa",
        pve_db: Any | None = None,
    ):
        super().__init__(timeout=240.0)
        self.bot = bot
        self.guild_id = int(guild_id)
        self.author = author
        self.char_state = char_state
        self.pve_db = pve_db
        gd = get_game_data()
        self.all_items = _sort_items_for_forge(list(all_items), gd)

        self.mode = initial_mode if initial_mode in (*FORGE_MODE_IDS, "luyen_che_do") else "cuong_hoa"
        self.prev_forge_mode = self.mode if self.mode in FORGE_MODE_IDS else "cuong_hoa"
        self.item_page = 0
        self.source_page = 0
        self._busy = False
        self.selected_item_id: str | None = None
        if initial_item_id and any(str(it["id"]) == str(initial_item_id) for it in self.all_items):
            self.selected_item_id = str(initial_item_id)
        elif self.all_items:
            self.selected_item_id = str(self.all_items[0]["id"])
        self._sync_page_to_selected()

        # Trạng thái riêng theo từng chế độ
        self.use_thien_cong_phu: bool = False
        self.use_ho_phu: bool = False
        self.selected_affix_idx: int = 0
        self.refine_source: str = "__shards__"
        self.kh_submode: str = "ke_thua"  # "ke_thua" | "hoan_hinh"
        self.selected_transfer_src_id: str | None = None
        self.selected_hoanhinh_type: str | None = None
        mythic_pool = list(gd.uniques_cfg.get("mythic_pool") or [])
        self.selected_mythic_craft_id: str | None = mythic_pool[0] if mythic_pool else None

        self.status_banner: str | None = None
        self._sync_item_dependent_defaults()
        self._rebuild_components()

    def _db(self):
        return self.pve_db or get_pve_db()

    def _find_item(self, item_id: str | None) -> dict[str, Any] | None:
        if not item_id:
            return None
        sid = str(item_id)
        for it in self.all_items:
            if str(it["id"]) == sid:
                return it
        return None

    def _selected_item(self) -> dict[str, Any] | None:
        it = self._find_item(self.selected_item_id)
        if it is None and self.all_items:
            it = self.all_items[0]
            self.selected_item_id = str(it["id"])
        return it

    def _sync_page_to_selected(self) -> None:
        if len(self.all_items) <= 25:
            self.item_page = 0
            return
        if not self.selected_item_id:
            self.item_page = 0
            return
        for idx, it in enumerate(self.all_items):
            if str(it["id"]) == str(self.selected_item_id):
                self.item_page = idx // self.ITEM_PAGE_SIZE
                return
        self.item_page = 0

    def _floor50_cleared(self) -> bool:
        cleared = self.char_state.get("cleared_floors") or []
        return 50 in cleared

    def _eligible_transfer_sources(self, dst: dict[str, Any] | None) -> list[dict[str, Any]]:
        if dst is None:
            return []
        gd = get_game_data()
        dst_id = str(dst["id"])
        dst_slot = str(dst["slot"])
        dst_enh = int(dst.get("enhance", 0))
        max_dst = int(gd.rarities[str(dst["rarity"])]["max_enhance"])
        out: list[dict[str, Any]] = []
        for it in self.all_items:
            if str(it["id"]) == dst_id:
                continue
            if str(it["slot"]) != dst_slot:
                continue
            if it.get("equipped") or it.get("locked"):
                continue
            s_enh = int(it.get("enhance", 0))
            if s_enh > dst_enh and s_enh <= max_dst:
                out.append(it)
        return out

    def _eligible_duplicate_mythics(self, target: dict[str, Any] | None) -> list[dict[str, Any]]:
        if target is None or str(target.get("rarity")) != "do" or not target.get("unique_id"):
            return []
        tid = str(target["id"])
        uid = str(target["unique_id"])
        return [
            it
            for it in self.all_items
            if str(it["id"]) != tid
            and str(it.get("unique_id") or "") == uid
            and not it.get("equipped")
            and not it.get("locked")
        ]

    def _eligible_hoanhinh_types(self, item: dict[str, Any] | None) -> list[tuple[str, str, str]]:
        """Trả về danh sách `(type_id, label, desc)` hợp lệ cho Hoán Hình."""
        if item is None or item.get("unique_id"):
            return []
        gd = get_game_data()
        slot = str(item.get("slot"))
        cur_base = str(item.get("base_type") or "")
        out: list[tuple[str, str, str]] = []
        if slot == "weapon":
            for wid, w in gd.weapons.items():
                if wid == cur_base:
                    continue
                sch = gd.schools.get(w.get("family", ""), {}).get("name", "")
                two_note = " [Song Thủ]" if w.get("two_handed") else ""
                sk = w.get("skill") or {}
                lbl = f"{w['name']}{two_note} ({sch})"[:100]
                desc = f"{sk.get('name', '')}: {sk.get('description', '')}"[:100]
                out.append((wid, lbl, desc))
        elif slot == "offhand":
            for oid, o in gd.offhands.items():
                if oid == cur_base:
                    continue
                sk = o.get("skill") or {}
                lbl = f"{o['name']}"[:100]
                desc = f"{sk.get('name', '')}: {sk.get('description', '')}"[:100]
                out.append((oid, lbl, desc))
        return out

    def _sync_item_dependent_defaults(self) -> None:
        item = self._selected_item()
        if item is None:
            self.selected_affix_idx = 0
            self.refine_source = "__shards__"
            self.selected_transfer_src_id = None
            self.selected_hoanhinh_type = None
            return

        # Hộ Phù chỉ hợp lệ khi mục tiêu >= +13
        if int(item.get("enhance", 0)) + 1 < 13:
            self.use_ho_phu = False

        # Affix mặc định: chọn dòng không cố định đầu tiên nếu dòng hiện tại không hợp lệ
        affixes = item.get("affixes") or []
        if not affixes:
            self.selected_affix_idx = 0
        else:
            if self.selected_affix_idx < 0 or self.selected_affix_idx >= len(affixes) or affixes[self.selected_affix_idx].get("fixed"):
                non_fixed = [i for i, a in enumerate(affixes) if not a.get("fixed")]
                self.selected_affix_idx = non_fixed[0] if non_fixed else 0

        # Nguồn Tinh Luyện Đồ Đỏ
        dups = self._eligible_duplicate_mythics(item)
        dup_ids = {str(d["id"]) for d in dups}
        if self.refine_source != "__shards__" and self.refine_source not in dup_ids:
            self.refine_source = "__shards__"

        # Nguồn Kế Thừa
        srcs = self._eligible_transfer_sources(item)
        src_ids = {str(s["id"]) for s in srcs}
        if self.selected_transfer_src_id not in src_ids:
            self.selected_transfer_src_id = str(srcs[0]["id"]) if srcs else None

        # Loại Hoán Hình
        hh_opts = self._eligible_hoanhinh_types(item)
        hh_ids = {t[0] for t in hh_opts}
        if self.selected_hoanhinh_type not in hh_ids:
            self.selected_hoanhinh_type = hh_opts[0][0] if hh_opts else None

    async def _reload_state(self, *, keep_item_id: str | None = None) -> None:
        pve_db = self._db()
        gd = get_game_data()
        char_state, raw_items = await asyncio.to_thread(
            lambda: (
                pve_db.get_character_state(self.guild_id, self.author.id),
                pve_db.list_items(self.guild_id, self.author.id),
            )
        )
        self.char_state = char_state
        self.all_items = _sort_items_for_forge(list(raw_items), gd)
        target_id = keep_item_id or self.selected_item_id
        if target_id and any(str(it["id"]) == str(target_id) for it in self.all_items):
            self.selected_item_id = str(target_id)
        elif self.all_items:
            self.selected_item_id = str(self.all_items[0]["id"])
        else:
            self.selected_item_id = None
        self._sync_page_to_selected()
        self._sync_item_dependent_defaults()

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.author.id:
            await interaction.response.send_message(
                embed=warning_embed(
                    "Không phải Lò Rèn của bạn",
                    "Hãy tự gõ `/phapbao loren` để mở giao diện Lò Rèn của riêng mình.",
                    use_now=False,
                ),
                ephemeral=True,
            )
            return False
        return True

    def _resource_summary_line(self) -> str:
        st = self.char_state
        return (
            f"Ví: **{fmt_coins(int(st.get('wallet_balance', 0)))}** • "
            f"Huyền Thiết: **{int(st.get('huyen_thiet', 0)):,}** • "
            f"Linh Trần: **{int(st.get('linh_tran', 0)):,}**\n"
            f"Linh Văn Thạch: **{int(st.get('linh_van_thach', 0)):,}** • "
            f"Mảnh Thiên Đạo: **{int(st.get('manh_thien_dao', 0))}/15** • "
            f"Thiên Công Phù: `{int(st.get('shop_thien_cong_phu', 0))}` • "
            f"Hộ Phù: `{int(st.get('ho_phu', 0))}`"
        )

    def _item_header_lines(self, item: dict[str, Any], gd: Any) -> list[str]:
        rcfg = gd.rarities[str(item["rarity"])]
        slot_name = gd.slots[str(item["slot"])]["name"]
        enh = int(item.get("enhance", 0))
        max_enh = int(rcfg["max_enhance"])
        q_pct = round(float(item.get("quality", 0.5)) * 100)
        badges: list[str] = []
        if item.get("equipped"):
            badges.append("**[Đang mặc]**")
        if item.get("locked"):
            badges.append("**[Đã khóa]**")
        if item.get("set_id") and item["set_id"] in gd.sets:
            badges.append(f"Bộ **{gd.sets[item['set_id']]['name']}**")
        if str(item.get("rarity")) == "do":
            r_lv = int(item.get("refine_level", 0))
            badges.append(f"Tinh Luyện **Bậc {r_lv + 1}/5**")
        badge_txt = (" • " + " ".join(badges)) if badges else ""
        lines = [
            f"Pháp Bảo: {format_item_label(item, include_short_id=True)}{badge_txt}",
            f"Vị trí: **{slot_name}** • **iLv {item['ilv']}** • Phẩm Chất: **{q_pct}%** • Cường Hóa: **+{enh}/{max_enh}**",
            f"Chỉ số chính: {_format_main_stats_short(item, self.char_state.get('school_id'))}",
        ]
        if item.get("engraving"):
            lines.append(f"Linh Văn: {_format_engraving_text(item.get('engraving'), gd)}")
        return lines

    def build_embed(self) -> disnake.Embed:
        gd = get_game_data()
        cost_mult = _forge_cost_mult()
        item = self._selected_item()
        school_id = self.char_state.get("school_id")
        cleared_50 = self._floor50_cleared()

        desc_parts: list[str] = []
        if self.status_banner:
            desc_parts.append(self.status_banner)
        desc_parts.append(self._resource_summary_line())

        if self.mode == "luyen_che_do":
            shards = int(self.char_state.get("manh_thien_dao", 0))
            need = int(gd.economy.get("mythic_craft", {}).get("manh_thien_dao_cost", 15))
            embed = make_embed(
                title=f"Lò Rèn Thống Nhất — Luyện Chế Pháp Bảo Đỏ ({shards}/{need} Mảnh)",
                description=truncate("\n\n".join(desc_parts), 4000),
                color=0xE74C3C,
                footer=f"Chiến Lực: {self.char_state['stats'].combat_power:,} • Chọn 1 trong 8 Pháp Bảo Đỏ bên dưới để rèn ngay",
                requester=self.author,
            )
            chosen_uid = self.selected_mythic_craft_id
            if chosen_uid and chosen_uid in gd.uniques:
                u = gd.uniques[chosen_uid]
                s_name = gd.slots[u["slot"]]["name"]
                ilv_preview = max(1, min(50, int(self.char_state["level_progress"].level)))
                embed.add_field(
                    name=f"Mục tiêu: 🟥 {u['name']} ({s_name} • iLv {ilv_preview})",
                    value=truncate(
                        f"**Thiên Ấn — {u['effect_name']}:** {_format_mythic_effect_at_level(gd, chosen_uid, 0)}\n"
                        f"Chi phí: **{need} Mảnh Thiên Đạo** *(hiện có `{shards}/{need}`)*",
                        1020,
                    ),
                    inline=False,
                )
            pool_lines: list[str] = []
            for uid in gd.uniques_cfg.get("mythic_pool") or []:
                u = gd.uniques[uid]
                mark = "▶ " if uid == chosen_uid else "• "
                pool_lines.append(f"{mark}**{u['name']}** (`{gd.slots[u['slot']]['name']}`) — *{u['effect_name']}*")
            embed.add_field(
                name="Danh sách 8 Pháp Bảo Đỏ (Thiên Đạo)",
                value=truncate("\n".join(pool_lines), 1020),
                inline=False,
            )
            return embed

        mode_title_map = {m[0]: m[1] for m in FORGE_MODE_SPECS}
        mode_lbl = mode_title_map.get(self.mode, "Lò Rèn")

        if item is None:
            desc_parts.append(
                "Kho Pháp Bảo hiện đang trống. Hãy đi `/pve sanyeu`, `/pve khieuchien` hoặc bấm **Luyện Chế Đỏ** khi đủ 15 Mảnh Thiên Đạo!"
            )
            return make_embed(
                title=f"Lò Rèn Thống Nhất — {mode_lbl}",
                description=truncate("\n\n".join(desc_parts), 4000),
                color=Theme.GOLD,
                footer="Chọn Pháp Bảo ở hàng 1 • Chọn Chức Năng Lò Rèn ở hàng 2",
                requester=self.author,
            )

        desc_parts.append("\n".join(self._item_header_lines(item, gd)))
        embed = make_embed(
            title=f"Lò Rèn Thống Nhất — {mode_lbl}",
            description=truncate("\n\n".join(desc_parts), 4000),
            color=int(gd.rarities[str(item["rarity"])]["color"]),
            footer=(
                f"Chiến Lực: {self.char_state['stats'].combat_power:,} • "
                f"Kho: {self.char_state['inv_count']}/{self.char_state['inv_cap']} • "
                f"Mọi thao tác cập nhật trực tiếp trên 1 bảng"
            ),
            requester=self.author,
        )

        # --- Mode 1: Cường Hóa ---
        if self.mode == "cuong_hoa":
            if int(item.get("enhance", 0)) + 1 < 13:
                self.use_ho_phu = False
            try:
                prev = preview_enhance(
                    item,
                    use_thien_cong_phu=self.use_thien_cong_phu,
                    use_ho_phu=self.use_ho_phu,
                    cost_mult=cost_mult,
                )
                pity_txt = f" + Thiên Công **{prev.pity_bonus:.1f}%**" if prev.pity_bonus > 0 else ""
                tcp_txt = f" + Thiên Công Phù **{prev.talisman_bonus:.0f}%**" if prev.talisman_bonus > 0 else ""
                fail_txt = (
                    "**Tụt 1 cấp** *(bật Hộ Phù để bảo vệ)*"
                    if prev.can_downgrade
                    else ("Giữ nguyên cấp *(đã gắn Hộ Phù)*" if (prev.target_level >= 13 and self.use_ho_phu) else f"Giữ nguyên +{prev.current_level}")
                )
                next_preview_item = dict(item, enhance=prev.target_level)
                val_lines = [
                    f"• Mục tiêu: **+{prev.current_level} → +{prev.target_level}** *(tối đa +{prev.max_enhance})*",
                    f"• Chỉ số chính dự kiến: {_format_main_stats_diff(item, next_preview_item, school_id)}",
                    f"• Tỉ lệ thành công: **{prev.base_rate:.0f}%**{pity_txt}{tcp_txt} = **{prev.effective_rate:.1f}%**",
                    f"• Chi phí: {_format_costs_line({'sc': prev.sc_cost, 'huyen_thiet': prev.stone_cost}, self.char_state)}",
                    f"• Khi thất bại: {fail_txt}",
                ]
                embed.add_field(name="Chi tiết Cường Hóa", value=truncate("\n".join(val_lines), 1020), inline=False)
            except ForgeError as exc:
                embed.add_field(
                    name="Trạng thái Cường Hóa",
                    value=f"{exc}\n*(Mẹo: Chuyển sang **3. Tế Luyện** để nâng Set Tím → Cam +15, hoặc **4. Khắc Linh Văn**!)*",
                    inline=False,
                )
            return embed

        # --- Mode 2: Tẩy Luyện & Mài Giũa ---
        if self.mode == "tay_luyen":
            affixes = item.get("affixes") or []
            rarity = str(item["rarity"])
            if not affixes or rarity == "pham":
                embed.add_field(
                    name="Dòng chỉ số (Affix)",
                    value="Pháp Bảo phẩm **Phàm** không có dòng chỉ số để Mài Giũa hoặc Tẩy Luyện.",
                    inline=False,
                )
                return embed

            aff_lines: list[str] = []
            for idx, aff in enumerate(affixes):
                aid = str(aff["id"])
                acfg = gd.affixes.get(aid, {})
                bounds = (acfg.get("ranges") or {}).get(rarity, [0, 0])
                unit = acfg.get("unit", "")
                mark = "▶ " if idx == self.selected_affix_idx else "  "
                fixed_tag = " **[Cố định Set — Khóa]**" if aff.get("fixed") else ""
                aff_lines.append(
                    f"{mark}`#{idx + 1}` **{acfg.get('name', aid)}:** `+{aff['val']}{unit}` *(khoảng {bounds[0]}–{bounds[1]}{unit})*{fixed_tag}"
                )
            embed.add_field(name="Danh sách dòng chỉ số", value=truncate("\n".join(aff_lines), 1020), inline=False)

            try:
                mg_sc, mg_dust = reroll_cost(item, "mai_giua", cost_mult=cost_mult)
                tl_sc, tl_dust = reroll_cost(item, "tay_luyen", cost_mult=cost_mult)
                sel_aff = affixes[self.selected_affix_idx] if 0 <= self.selected_affix_idx < len(affixes) else None
                sel_note = (
                    "*(Dòng đang chọn là dòng cố định Set — hãy chọn dòng khác ở menu bên dưới.)*"
                    if (sel_aff and sel_aff.get("fixed"))
                    else f"Đang chọn: **Dòng #{self.selected_affix_idx + 1}** *(đã Tẩy Luyện {int(item.get('reroll_count', 0))} lần)*"
                )
                cost_lines = [
                    sel_note,
                    f"• **Mài Giũa (giữ loại, đổi số):** {_format_costs_line({'sc': mg_sc, 'linh_tran': mg_dust}, self.char_state)}",
                    f"• **Tẩy Luyện (đổi loại + số):** {_format_costs_line({'sc': tl_sc, 'linh_tran': tl_dust}, self.char_state)}",
                ]
                embed.add_field(name="Chi phí dự kiến", value=truncate("\n".join(cost_lines), 1020), inline=False)
            except ForgeError as exc:
                embed.add_field(name="Chi phí dự kiến", value=str(exc), inline=False)
            return embed

        # --- Mode 3: Tế Luyện (iLv 50 & Thăng Phẩm Set) ---
        if self.mode == "te_luyen":
            gate_line = (
                "Trạng thái mở khóa: **Đã mở** *(đã hạ Yêu Vương Tầng 50)*"
                if cleared_50
                else "**[Chưa mở khóa]** Yêu cầu hạ **Yêu Vương Tầng 50** (`/pve khieuchien tang:50`) để dùng Tế Luyện!"
            )

            # 1) Thăng Cấp iLv -> 50
            ilv_lines: list[str] = [gate_line]
            asc_ilv_fn = getattr(pve_forge, "ascend_ilv_cost", None)
            if callable(asc_ilv_fn):
                try:
                    c_ilv = asc_ilv_fn(item, target_ilv=50, cost_mult=cost_mult)
                    preview_50 = dict(item, ilv=int(c_ilv.get("target_ilv", 50)))
                    ilv_lines.append(
                        f"• Nâng **iLv {item['ilv']} → {preview_50['ilv']}** (giữ nguyên phẩm, dòng, Set/Unique & Cường Hóa)"
                    )
                    ilv_lines.append(f"• Chỉ số chính: {_format_main_stats_diff(item, preview_50, school_id)}")
                    ilv_lines.append(f"• Chi phí: {_format_costs_line(c_ilv, self.char_state)}")
                except ForgeError as exc:
                    ilv_lines.append(f"• *{exc}*")
            else:
                ilv_lines.append("• *(Chức năng Thăng Cấp iLv đang đồng bộ dữ liệu)*")
            embed.add_field(name="1. Thăng Cấp iLv → 50", value=truncate("\n".join(ilv_lines), 1020), inline=False)

            # 2) Thăng Phẩm Set Tím -> Cam (+15)
            set_lines: list[str] = []
            asc_set_fn = getattr(pve_forge, "ascend_set_rarity_cost", None)
            if callable(asc_set_fn):
                try:
                    c_set = asc_set_fn(item, cost_mult=cost_mult)
                    preview_cam = dict(item, rarity="cam", ilv=50)
                    sname = gd.sets.get(str(item.get("set_id") or ""), {}).get("name", "Bộ Trang Phục")
                    set_lines.append(
                        f"• Thăng phẩm mảnh **Bộ {sname}**: 🟪 **Tím (+12)** → 🟧 **Cam (+15, iLv 50)**"
                    )
                    set_lines.append("• Giữ nguyên bộ Set & 2 dòng cố định, **mở thêm dòng Affix thứ 4** (roll tầm Cam)!")
                    set_lines.append(f"• Chỉ số chính: {_format_main_stats_diff(item, preview_cam, school_id)}")
                    set_lines.append(f"• Chi phí: {_format_costs_line(c_set, self.char_state)}")
                except ForgeError as exc:
                    set_lines.append(f"• *{exc}*")
            else:
                set_lines.append("• *(Chức năng Thăng Phẩm Set đang đồng bộ dữ liệu)*")
            embed.add_field(name="2. Thăng Phẩm Set Tím → Cam (+15)", value=truncate("\n".join(set_lines), 1020), inline=False)
            return embed

        # --- Mode 4: Khắc Linh Văn ---
        if self.mode == "khac_linh":
            ef_cfg = pve_forge.get_endgame_forge_config()
            min_enh = int((ef_cfg.get("engravings_cfg") or {}).get("min_enhance", 12))
            cur_enh = int(item.get("enhance", 0))
            gate_notes: list[str] = []
            if not cleared_50:
                gate_notes.append("**[Chưa mở khóa]** Yêu cầu hạ **Yêu Vương Tầng 50**.")
            if cur_enh < min_enh:
                gate_notes.append(f"Pháp Bảo cần đạt Cường Hóa tối thiểu **+{min_enh}** *(hiện tại +{cur_enh})*.")
            cur_eng = item.get("engraving")
            lines = [
                f"Linh Văn hiện tại: {_format_engraving_text(cur_eng, gd)}",
            ]
            if gate_notes:
                lines.append(" ".join(gate_notes))

            eng_cost_fn = getattr(pve_forge, "engrave_cost", None)
            if callable(eng_cost_fn):
                try:
                    c_new = eng_cost_fn(item, mode="khac_moi", cost_mult=cost_mult)
                    lines.append(f"• **Khắc Linh Văn Mới (đổi loại + số):** {_format_costs_line(c_new, self.char_state)}")
                except ForgeError as exc:
                    lines.append(f"• **Khắc Linh Văn Mới:** *{exc}*")
                if cur_eng:
                    try:
                        c_mai = eng_cost_fn(item, mode="mai_van", cost_mult=cost_mult)
                        lines.append(f"• **Mài Giũa Chỉ Số Văn (giữ loại, roll lại số):** {_format_costs_line(c_mai, self.char_state)}")
                    except ForgeError as exc:
                        lines.append(f"• **Mài Giũa Chỉ Số Văn:** *{exc}*")
            embed.add_field(name="Khắc & Mài Giũa Linh Văn", value=truncate("\n".join(lines), 1020), inline=False)

            slot = str(item["slot"])
            all_engs = ef_cfg.get("engravings") or {}
            slot_engs: list[str] = []
            other_engs: list[str] = []
            for ecfg in all_engs.values():
                lo, hi = ecfg.get("range", [0, 0])
                unit = str(ecfg.get("unit", ""))
                short = f"**{ecfg['name']}** (`{lo}–{hi}{unit}`)"
                if slot in (ecfg.get("slots") or []):
                    slot_engs.append(f"• {short} — {str(ecfg['description']).replace('{val}', f'{lo}–{hi}')}")
                else:
                    other_engs.append(ecfg["name"])
            if slot_engs:
                slot_title = f"Linh Văn có thể xuất hiện cho ô {gd.slots[slot]['name']} ({len(slot_engs)}/{len(all_engs)})"
                body = "\n".join(slot_engs)
                if other_engs:
                    body += f"\n*Các Linh Văn ô khác ({len(other_engs)}): {', '.join(other_engs)}*"
                embed.add_field(name=slot_title, value=truncate(body, 1020), inline=False)
            return embed

        # --- Mode 5: Tinh Luyện Đồ Đỏ ---
        if self.mode == "tinh_luyen":
            if str(item.get("rarity")) != "do" or not item.get("unique_id"):
                embed.add_field(
                    name="Tinh Luyện Đồ Đỏ (Bậc 1 → Bậc 5)",
                    value=(
                        "Chỉ **Pháp Bảo Đỏ (Thiên Đạo)** mới có thể Tinh Luyện!\n"
                        "Hãy chọn 1 Pháp Bảo 🟥 Đỏ ở hàng trên, hoặc bấm **Luyện Chế Đỏ (15 Mảnh)** để rèn ngay."
                    ),
                    inline=False,
                )
                return embed

            uid = str(item["unique_id"])
            ucfg = gd.uniques.get(uid, {})
            cur_r = int(item.get("refine_level", 0))
            max_r = int((pve_forge.get_endgame_forge_config().get("mythic_refine") or {}).get("max_refine", 4))
            cur_eff = _format_mythic_effect_at_level(gd, uid, cur_r)

            tl_lines = [
                f"**Thiên Ấn — {ucfg.get('effect_name', uid)}**",
                f"• Hiện tại (**Bậc {cur_r + 1}/{max_r + 1}**): {cur_eff}",
            ]
            if cur_r >= max_r:
                tl_lines.append("• **Đã đạt Tinh Luyện tối đa (Bậc 5/5)!**")
            else:
                next_eff = _format_mythic_effect_at_level(gd, uid, cur_r + 1)
                tl_lines.append(f"• Kế tiếp (**Bậc {cur_r + 2}/{max_r + 1}**): {next_eff}")
                use_dup = self.refine_source != "__shards__"
                ref_cost_fn = getattr(pve_forge, "refine_mythic_cost", None)
                if callable(ref_cost_fn):
                    try:
                        c_ref = ref_cost_fn(item, use_duplicate=use_dup, cost_mult=cost_mult)
                        if use_dup:
                            dup_it = self._find_item(self.refine_source)
                            dup_lbl = format_item_label(dup_it, include_short_id=True) if dup_it else self.refine_source
                            tl_lines.append(
                                f"• Nguyên liệu đang chọn: **Dung hợp bản trùng** {dup_lbl} *(bản trùng sẽ bị tiêu hủy, giảm 50% SC & Linh Trần)*"
                            )
                        else:
                            tl_lines.append("• Nguyên liệu đang chọn: **Tiêu Mảnh Thiên Đạo** *(hoặc chọn Đồ Đỏ trùng ở menu dưới để tiết kiệm)*")
                        tl_lines.append(f"• Chi phí: {_format_costs_line(c_ref, self.char_state)}")
                    except ForgeError as exc:
                        tl_lines.append(f"• *{exc}*")
            embed.add_field(name=f"Tinh Luyện Đồ Đỏ — Bậc {cur_r + 1}/{max_r + 1}", value=truncate("\n".join(tl_lines), 1020), inline=False)
            return embed

        # --- Mode 6: Kế Thừa & Hoán Hình ---
        if self.kh_submode == "ke_thua":
            srcs = self._eligible_transfer_sources(item)
            if not srcs:
                embed.add_field(
                    name="Kế Thừa Cường Hóa → Pháp Bảo đang chọn",
                    value=(
                        "Không có Pháp Bảo nguồn nào trong kho đủ điều kiện Kế Thừa sang món này.\n"
                        "*(Điều kiện món nguồn: cùng vị trí, đã tháo ra khỏi người, chưa khóa, cấp Cường Hóa cao hơn món đích và không vượt trần phẩm của món đích.)*"
                    ),
                    inline=False,
                )
            else:
                src_it = self._find_item(self.selected_transfer_src_id) or srcs[0]
                self.selected_transfer_src_id = str(src_it["id"])
                try:
                    sc_c, dust_c, new_enh = transfer_cost(src_it, item, cost_mult=cost_mult)
                    preview_dst = dict(item, enhance=new_enh)
                    kt_lines = [
                        f"• Món nguồn *(sẽ bị Luyện Hóa)*: {format_item_label(src_it, include_short_id=True)} *(iLv {src_it['ilv']})*",
                        f"• Món đích *(nhận +{new_enh})*: {format_item_label(item, include_short_id=True)}",
                        f"• Chỉ số đích sau Kế Thừa: {_format_main_stats_diff(item, preview_dst, school_id)}",
                        f"• Chi phí: {_format_costs_line({'sc': sc_c, 'linh_tran': dust_c}, self.char_state)}",
                        "*(Lưu ý: Món nguồn bị phân giải và hoàn Linh Trần theo phẩm, không hoàn Huyền Thiết.)*",
                    ]
                    embed.add_field(name="Kế Thừa Cường Hóa", value=truncate("\n".join(kt_lines), 1020), inline=False)
                except ForgeError as exc:
                    embed.add_field(name="Kế Thừa Cường Hóa", value=str(exc), inline=False)
        else:
            hh_opts = self._eligible_hoanhinh_types(item)
            if not hh_opts:
                reason = (
                    "Pháp Bảo Cam/Đỏ có tên riêng (Unique) không thể Hoán Hình."
                    if item.get("unique_id")
                    else "Chỉ **Vũ Khí Chính** và **Vũ Khí Phụ** thường mới có thể Hoán Hình."
                )
                embed.add_field(name="Hoán Hình Binh Khí", value=reason, inline=False)
            else:
                try:
                    sc_c, dust_c = hoanhinh_cost(item, cost_mult=cost_mult)
                    target_type = self.selected_hoanhinh_type or hh_opts[0][0]
                    self.selected_hoanhinh_type = target_type
                    t_cfg = gd.weapons.get(target_type) if item["slot"] == "weapon" else gd.offhands.get(target_type)
                    t_name = t_cfg["name"] if t_cfg else target_type
                    t_sk = (t_cfg or {}).get("skill") or {}
                    two_warn = (
                        "\n*(Lưu ý: Đổi sang vũ khí Song Thủ sẽ tự tháo Vũ Khí Phụ nếu món này đang trang bị.)*"
                        if (item["slot"] == "weapon" and (t_cfg or {}).get("two_handed") and item.get("equipped"))
                        else ""
                    )
                    hh_lines = [
                        f"• Đổi sang: **{t_name}**" + (" **(Song Thủ +12% Công)**" if (t_cfg or {}).get("two_handed") else ""),
                        f"• Kỹ năng mới: **{t_sk.get('name', '—')}** — {t_sk.get('description', '')}",
                        "• Giữ nguyên Phẩm màu, iLv, Phẩm Chất, Cường Hóa & Linh Văn.",
                        f"• Chi phí: {_format_costs_line({'sc': sc_c, 'linh_tran': dust_c}, self.char_state)}{two_warn}",
                    ]
                    embed.add_field(name="Hoán Hình Binh Khí", value=truncate("\n".join(hh_lines), 1020), inline=False)
                except ForgeError as exc:
                    embed.add_field(name="Hoán Hình Binh Khí", value=str(exc), inline=False)

        return embed

    def _add_bottom_utility_row(self, row: int, item: dict[str, Any] | None) -> None:
        shards = int(self.char_state.get("manh_thien_dao", 0))

        kho_btn = disnake.ui.Button(label="Kho & Mặc Đồ", style=disnake.ButtonStyle.primary, row=row)
        kho_btn.callback = self._on_open_kho
        self.add_item(kho_btn)

        craft_btn = disnake.ui.Button(
            label=f"Luyện Chế Đỏ ({shards}/15)",
            style=disnake.ButtonStyle.success if shards >= 15 else disnake.ButtonStyle.secondary,
            disabled=(self.mode == "luyen_che_do"),
            row=row,
        )
        craft_btn.callback = self._on_open_mythic_craft_mode
        self.add_item(craft_btn)

        is_locked = bool(item and item.get("locked"))
        lock_btn = disnake.ui.Button(
            label="Mở Khóa" if is_locked else "Khóa Đồ",
            style=disnake.ButtonStyle.secondary,
            disabled=(item is None),
            row=row,
        )
        lock_btn.callback = self._on_toggle_lock
        self.add_item(lock_btn)

        close_btn = disnake.ui.Button(label="Đóng", style=disnake.ButtonStyle.danger, row=row)
        close_btn.callback = self._on_close
        self.add_item(close_btn)

    def _guard_callback(self, component: disnake.ui.Item):
        callback = component.callback

        async def guarded(interaction: disnake.MessageInteraction) -> None:
            # Hai tương tác có thể đã được Discord chuyển tới cùng nút trước khi bảng đổi.
            if self._busy or self.is_finished() or component not in self.children:
                await _send_ephemeral_warn(interaction, "Lò Rèn đang cập nhật", "Hãy dùng bảng Lò Rèn mới nhất.")
                return
            self._busy = True
            try:
                await callback(interaction)
            finally:
                self._busy = False

        return guarded

    def _source_options(self, options: list[disnake.SelectOption], *, pin_first: bool = False) -> list[disnake.SelectOption]:
        """Giữ lựa chọn dùng Mảnh ở mọi trang và dành chỗ cho hai nút điều hướng."""
        if len(options) <= 25:
            self.source_page = 0
            return options
        pinned = options[:1] if pin_first else []
        sources = options[len(pinned):]
        size = 23 - len(pinned)
        pages = (len(sources) + size - 1) // size
        self.source_page = max(0, min(self.source_page, pages - 1))
        start = self.source_page * size
        result = pinned + sources[start:start + size]
        if self.source_page > 0:
            result.append(disnake.SelectOption(label=f"◀ Trang {self.source_page}/{pages}", value="__page_prev__"))
        if self.source_page + 1 < pages:
            result.append(disnake.SelectOption(label=f"▶ Trang {self.source_page + 2}/{pages}", value="__page_next__"))
        return result

    def _rebuild_components(self) -> None:
        self._build_controls()
        for component in self.children:
            component.callback = self._guard_callback(component)

    def _build_controls(self) -> None:
        self.clear_items()
        gd = get_game_data()
        cost_mult = _forge_cost_mult()
        self._sync_item_dependent_defaults()
        item = self._selected_item()

        # --- ROW 0: Chọn Pháp Bảo (tối đa 25 options, tự phân trang nếu > 25 món) ---
        if not self.all_items:
            item_opts = [disnake.SelectOption(label="(Kho chưa có Pháp Bảo)", value="__none__")]
            item_disabled = True
            item_ph = "Kho Pháp Bảo hiện đang trống..."
        else:
            item_disabled = False
            item_opts = []
            if len(self.all_items) <= 25:
                chunk = self.all_items
                item_ph = f"Chọn Pháp Bảo ({len(self.all_items)} món • đồ đang mặc ở trên cùng)..."
            else:
                total_pages = max(1, (len(self.all_items) + self.ITEM_PAGE_SIZE - 1) // self.ITEM_PAGE_SIZE)
                self.item_page = max(0, min(self.item_page, total_pages - 1))
                start = self.item_page * self.ITEM_PAGE_SIZE
                chunk = self.all_items[start : start + self.ITEM_PAGE_SIZE]
                if self.item_page > 0:
                    item_opts.append(
                        disnake.SelectOption(
                            label=f"◀ Trang trước (Trang {self.item_page}/{total_pages})",
                            value="__page_prev__",
                            description="Xem 23 Pháp Bảo phía trước",
                        )
                    )
                item_ph = f"Chọn Pháp Bảo (Trang {self.item_page + 1}/{total_pages} • {len(self.all_items)} món)..."

            for it in chunk:
                rcfg = gd.rarities[str(it["rarity"])]
                slot_name = gd.slots[str(it["slot"])]["name"]
                eq_tag = "[Mặc] " if it.get("equipped") else ""
                enh_tag = f" +{it['enhance']}" if int(it.get("enhance", 0)) > 0 else ""
                ref_lv = int(it.get("refine_level", 0))
                ref_tag = f" [R{ref_lv + 1}]" if (str(it.get("rarity")) == "do" and ref_lv > 0) else ""
                eng_tag = " [Văn]" if it.get("engraving") else ""
                lbl = f"{eq_tag}[{rcfg['name']}] {get_item_display_name(it)}{enh_tag}{ref_tag}{eng_tag}"[:100]
                lock_txt = " • Khóa" if it.get("locked") else ""
                desc = f"{slot_name} • iLv {it['ilv']} • ID {str(it['id'])[:6]}{lock_txt}"[:100]
                item_opts.append(
                    disnake.SelectOption(
                        label=lbl,
                        value=str(it["id"]),
                        description=desc,
                        default=(str(it["id"]) == str(self.selected_item_id)),
                    )
                )

            if len(self.all_items) > 25:
                total_pages = max(1, (len(self.all_items) + self.ITEM_PAGE_SIZE - 1) // self.ITEM_PAGE_SIZE)
                if self.item_page < total_pages - 1:
                    item_opts.append(
                        disnake.SelectOption(
                            label=f"▶ Trang kế (Trang {self.item_page + 2}/{total_pages})",
                            value="__page_next__",
                            description="Xem các Pháp Bảo tiếp theo trong kho",
                        )
                    )

        item_sel = disnake.ui.StringSelect(
            placeholder=item_ph[:150],
            options=item_opts[:25],
            disabled=item_disabled,
            row=0,
        )
        item_sel.callback = self._on_select_item
        self.add_item(item_sel)

        # --- ROW 1: Chọn Chức Năng Lò Rèn (6 chế độ) ---
        mode_opts = [
            disnake.SelectOption(
                label=label[:100],
                value=mid,
                description=desc[:100],
                default=(self.mode == mid),
            )
            for mid, label, desc in FORGE_MODE_SPECS
        ]
        mode_sel = disnake.ui.StringSelect(
            placeholder="Chọn chức năng Lò Rèn (Cường Hóa, Tẩy Luyện, Tế Luyện, Khắc Linh, Tinh Luyện...)",
            options=mode_opts,
            row=1,
        )
        mode_sel.callback = self._on_select_mode
        self.add_item(mode_sel)

        # --- Special Mode: Luyện Chế Đỏ (15 Mảnh Thiên Đạo) ---
        if self.mode == "luyen_che_do":
            pool = list(gd.uniques_cfg.get("mythic_pool") or [])
            craft_opts: list[disnake.SelectOption] = []
            for uid in pool[:25]:
                u = gd.uniques[uid]
                s_name = gd.slots[u["slot"]]["name"]
                craft_opts.append(
                    disnake.SelectOption(
                        label=f"🟥 {u['name']} ({s_name})"[:100],
                        value=uid,
                        description=f"{u['effect_name']}: {u['description']}"[:100],
                        default=(uid == self.selected_mythic_craft_id),
                    )
                )
            craft_sel = disnake.ui.StringSelect(
                placeholder="Chọn 1 trong 8 Pháp Bảo Đỏ muốn Luyện Chế...",
                options=craft_opts or [disnake.SelectOption(label="(Không có công thức)", value="__none__")],
                disabled=(not craft_opts),
                row=2,
            )
            craft_sel.callback = self._on_select_mythic_craft
            self.add_item(craft_sel)

            shards = int(self.char_state.get("manh_thien_dao", 0))
            need = int(gd.economy.get("mythic_craft", {}).get("manh_thien_dao_cost", 15))
            do_craft_btn = disnake.ui.Button(
                label=f"Rèn Pháp Bảo Đỏ ({shards}/{need} Mảnh)"[:80],
                style=disnake.ButtonStyle.success,
                disabled=(shards < need or not self.selected_mythic_craft_id),
                row=3,
            )
            do_craft_btn.callback = self._on_execute_mythic_craft
            self.add_item(do_craft_btn)

            back_btn = disnake.ui.Button(label="◀ Quay lại Lò Rèn", style=disnake.ButtonStyle.secondary, row=3)
            back_btn.callback = self._on_back_from_craft
            self.add_item(back_btn)

            self._add_bottom_utility_row(4, item)
            return

        # --- Mode 1: Cường Hóa (+1 → +15) ---
        if self.mode == "cuong_hoa":
            can_enh = False
            target_lv = 0
            if item is not None:
                try:
                    prev = preview_enhance(
                        item,
                        use_thien_cong_phu=self.use_thien_cong_phu,
                        use_ho_phu=self.use_ho_phu,
                        cost_mult=cost_mult,
                    )
                    can_enh = True
                    target_lv = prev.target_level
                except ForgeError:
                    can_enh = False
            if target_lv < 13:
                self.use_ho_phu = False

            enh_lbl = f"Đập Cường Hóa (+{target_lv - 1} → +{target_lv})" if can_enh else "Đã đạt cấp tối đa"
            enh_btn = disnake.ui.Button(
                label=enh_lbl[:80],
                style=disnake.ButtonStyle.success,
                disabled=(not can_enh),
                row=2,
            )
            enh_btn.callback = self._on_execute_enhance
            self.add_item(enh_btn)

            tcp_cnt = int(self.char_state.get("shop_thien_cong_phu", 0))
            tcp_btn = disnake.ui.Button(
                label=f"Thiên Công Phù: {'BẬT' if self.use_thien_cong_phu else 'TẮT'} ({tcp_cnt})"[:80],
                style=disnake.ButtonStyle.primary if self.use_thien_cong_phu else disnake.ButtonStyle.secondary,
                disabled=(not can_enh),
                row=2,
            )
            tcp_btn.callback = self._on_toggle_tcp
            self.add_item(tcp_btn)

            hp_cnt = int(self.char_state.get("ho_phu", 0))
            hp_btn = disnake.ui.Button(
                label=f"Hộ Phù: {'BẬT' if self.use_ho_phu else 'TẮT'} ({hp_cnt})"[:80],
                style=disnake.ButtonStyle.primary if self.use_ho_phu else disnake.ButtonStyle.secondary,
                disabled=(not can_enh or target_lv < 13),
                row=2,
            )
            hp_btn.callback = self._on_toggle_ho_phu
            self.add_item(hp_btn)

            self._add_bottom_utility_row(3, item)
            return

        # --- Mode 2: Tẩy Luyện & Mài Giũa ---
        if self.mode == "tay_luyen":
            affixes = (item.get("affixes") or []) if item else []
            can_reroll_line = False
            if item is None or str(item.get("rarity")) == "pham" or not affixes:
                aff_opts = [disnake.SelectOption(label="(Không có dòng chỉ số để tẩy)", value="__none__")]
                aff_disabled = True
            else:
                aff_opts = []
                for idx, aff in enumerate(affixes):
                    aid = str(aff["id"])
                    acfg = gd.affixes.get(aid, {})
                    unit = acfg.get("unit", "")
                    fixed_tag = " [Cố định Set]" if aff.get("fixed") else ""
                    lbl = f"Dòng #{idx + 1}: {acfg.get('name', aid)} +{aff['val']}{unit}{fixed_tag}"[:100]
                    bounds = (acfg.get("ranges") or {}).get(str(item["rarity"]), [0, 0])
                    desc = (
                        "Dòng cố định của Bộ Trang Phục — không thể tẩy"
                        if aff.get("fixed")
                        else f"Khoảng phẩm {gd.rarities[str(item['rarity'])]['name']}: {bounds[0]}–{bounds[1]}{unit}"
                    )[:100]
                    aff_opts.append(
                        disnake.SelectOption(
                            label=lbl,
                            value=str(idx),
                            description=desc,
                            default=(idx == self.selected_affix_idx),
                        )
                    )
                aff_disabled = False
                if 0 <= self.selected_affix_idx < len(affixes):
                    can_reroll_line = not bool(affixes[self.selected_affix_idx].get("fixed"))

            aff_sel = disnake.ui.StringSelect(
                placeholder="Chọn dòng chỉ số (1–4) cần Mài Giũa / Tẩy Luyện...",
                options=aff_opts[:25],
                disabled=aff_disabled,
                row=2,
            )
            aff_sel.callback = self._on_select_affix
            self.add_item(aff_sel)

            mg_btn = disnake.ui.Button(
                label="Mài Giũa (đổi số)",
                style=disnake.ButtonStyle.primary,
                disabled=(not can_reroll_line),
                row=3,
            )
            mg_btn.callback = self._on_execute_mai_giua
            self.add_item(mg_btn)

            tl_btn = disnake.ui.Button(
                label="Tẩy Luyện (đổi dòng + số)",
                style=disnake.ButtonStyle.success,
                disabled=(not can_reroll_line),
                row=3,
            )
            tl_btn.callback = self._on_execute_tay_luyen
            self.add_item(tl_btn)

            self._add_bottom_utility_row(4, item)
            return

        # --- Mode 3: Tế Luyện (iLv 50 & Thăng Phẩm Set) ---
        if self.mode == "te_luyen":
            cleared_50 = self._floor50_cleared()
            can_ilv = False
            can_set = False
            if item is not None and cleared_50:
                asc_ilv_fn = getattr(pve_forge, "ascend_ilv_cost", None)
                if callable(asc_ilv_fn):
                    try:
                        asc_ilv_fn(item, target_ilv=50, cost_mult=cost_mult)
                        can_ilv = True
                    except ForgeError:
                        can_ilv = False
                asc_set_fn = getattr(pve_forge, "ascend_set_rarity_cost", None)
                if callable(asc_set_fn):
                    try:
                        asc_set_fn(item, cost_mult=cost_mult)
                        can_set = True
                    except ForgeError:
                        can_set = False

            ilv_btn = disnake.ui.Button(
                label="Thăng Cấp iLv 50",
                style=disnake.ButtonStyle.primary,
                disabled=(not can_ilv),
                row=2,
            )
            ilv_btn.callback = self._on_execute_ascend_ilv
            self.add_item(ilv_btn)

            set_btn = disnake.ui.Button(
                label="Thăng Phẩm Set → Cam (+15)",
                style=disnake.ButtonStyle.success,
                disabled=(not can_set),
                row=2,
            )
            set_btn.callback = self._on_execute_ascend_set
            self.add_item(set_btn)

            self._add_bottom_utility_row(3, item)
            return

        # --- Mode 4: Khắc Linh Văn ---
        if self.mode == "khac_linh":
            cleared_50 = self._floor50_cleared()
            can_new = False
            can_mai = False
            if item is not None and cleared_50:
                eng_cost_fn = getattr(pve_forge, "engrave_cost", None)
                if callable(eng_cost_fn):
                    try:
                        eng_cost_fn(item, mode="khac_moi", cost_mult=cost_mult)
                        can_new = True
                    except ForgeError:
                        can_new = False
                    if item.get("engraving"):
                        try:
                            eng_cost_fn(item, mode="mai_van", cost_mult=cost_mult)
                            can_mai = True
                        except ForgeError:
                            can_mai = False

            new_btn = disnake.ui.Button(
                label="Khắc Linh Văn Mới",
                style=disnake.ButtonStyle.success,
                disabled=(not can_new),
                row=2,
            )
            new_btn.callback = self._on_execute_engrave_new
            self.add_item(new_btn)

            mai_btn = disnake.ui.Button(
                label="Mài Giũa Chỉ Số Văn",
                style=disnake.ButtonStyle.primary,
                disabled=(not can_mai),
                row=2,
            )
            mai_btn.callback = self._on_execute_engrave_mai
            self.add_item(mai_btn)

            self._add_bottom_utility_row(3, item)
            return

        # --- Mode 5: Tinh Luyện Đồ Đỏ ---
        if self.mode == "tinh_luyen":
            is_mythic = bool(item and str(item.get("rarity")) == "do" and item.get("unique_id"))
            cur_r = int(item.get("refine_level", 0)) if item else 0
            max_r = int((pve_forge.get_endgame_forge_config().get("mythic_refine") or {}).get("max_refine", 4))
            can_refine = is_mythic and cur_r < max_r

            if not can_refine:
                src_opts = [
                    disnake.SelectOption(
                        label="Đã đạt Bậc 5/5 tối đa" if is_mythic else "(Chỉ áp dụng cho Pháp Bảo Đỏ)",
                        value="__none__",
                    )
                ]
                src_disabled = True
            else:
                shard_cost_txt = ""
                ref_cost_fn = getattr(pve_forge, "refine_mythic_cost", None)
                if callable(ref_cost_fn):
                    try:
                        sc_info = ref_cost_fn(item, use_duplicate=False, cost_mult=cost_mult)
                        shard_cost_txt = f" ({sc_info.get('manh_thien_dao', 0)} Mảnh)"
                    except ForgeError:
                        shard_cost_txt = ""
                src_opts = [
                    disnake.SelectOption(
                        label=f"Tiêu Mảnh Thiên Đạo{shard_cost_txt}"[:100],
                        value="__shards__",
                        description=f"Hiện có {int(self.char_state.get('manh_thien_dao', 0))} Mảnh Thiên Đạo",
                        default=(self.refine_source == "__shards__"),
                    )
                ]
                for dup in self._eligible_duplicate_mythics(item):
                    enh_d = f" +{dup['enhance']}" if int(dup.get("enhance", 0)) > 0 else ""
                    src_opts.append(
                        disnake.SelectOption(
                            label=f"Dung hợp trùng: {get_item_display_name(dup)}{enh_d} (iLv {dup['ilv']})"[:100],
                            value=str(dup["id"]),
                            description=f"ID {str(dup['id'])[:6]} • Tiêu hủy bản trùng, không tốn Mảnh & giảm 50% SC/Linh Trần"[:100],
                            default=(self.refine_source == str(dup["id"])),
                        )
                    )
                src_disabled = False

            ref_sel = disnake.ui.StringSelect(
                placeholder="Chọn nguồn Tinh Luyện (Mảnh Thiên Đạo hoặc Đồ Đỏ trùng)...",
                options=self._source_options(src_opts, pin_first=True),
                disabled=src_disabled,
                row=2,
            )
            ref_sel.callback = self._on_select_source
            self.add_item(ref_sel)

            next_tier_lbl = f"Tinh Luyện +1 Bậc (→ Bậc {cur_r + 2}/5)" if can_refine else "Tinh Luyện +1 Bậc"
            ref_btn = disnake.ui.Button(
                label=next_tier_lbl[:80],
                style=disnake.ButtonStyle.success,
                disabled=(not can_refine),
                row=3,
            )
            ref_btn.callback = self._on_execute_refine
            self.add_item(ref_btn)

            self._add_bottom_utility_row(4, item)
            return

        # --- Mode 6: Kế Thừa & Hoán Hình ---
        if self.kh_submode == "ke_thua":
            srcs = self._eligible_transfer_sources(item)
            if not srcs:
                sel_opts = [disnake.SelectOption(label="(Không có món nguồn hợp lệ trong kho)", value="__none__")]
                sel_disabled = True
                can_act = False
                act_lbl = "Kế Thừa Cường Hóa"
            else:
                sel_opts = []
                for s in srcs:
                    rcfg = gd.rarities[str(s["rarity"])]
                    lbl = f"[{rcfg['name']}] {get_item_display_name(s)} +{s['enhance']} (iLv {s['ilv']})"[:100]
                    desc = f"ID {str(s['id'])[:6]} • Chuyển +{s['enhance']} sang món đích (món nguồn bị Luyện Hóa)"[:100]
                    sel_opts.append(
                        disnake.SelectOption(
                            label=lbl,
                            value=str(s["id"]),
                            description=desc,
                            default=(str(s["id"]) == str(self.selected_transfer_src_id)),
                        )
                    )
                sel_disabled = False
                can_act = True
                picked_src = self._find_item(self.selected_transfer_src_id) or srcs[0]
                act_lbl = f"Kế Thừa (+{picked_src['enhance']} → món này)"

            sub_sel = disnake.ui.StringSelect(
                placeholder="Chọn Pháp Bảo nguồn trong kho để chuyển cấp Cường Hóa...",
                options=self._source_options(sel_opts),
                disabled=sel_disabled,
                row=2,
            )
            sub_sel.callback = self._on_select_source
            self.add_item(sub_sel)

            kt_tab = disnake.ui.Button(label="Kế Thừa", style=disnake.ButtonStyle.primary, row=3)
            kt_tab.callback = self._on_submode_ke_thua
            self.add_item(kt_tab)

            hh_tab = disnake.ui.Button(label="Hoán Hình", style=disnake.ButtonStyle.secondary, row=3)
            hh_tab.callback = self._on_submode_hoan_hinh
            self.add_item(hh_tab)

            act_btn = disnake.ui.Button(
                label=act_lbl[:80],
                style=disnake.ButtonStyle.danger,
                disabled=(not can_act),
                row=3,
            )
            act_btn.callback = self._on_execute_transfer
            self.add_item(act_btn)
        else:
            hh_opts = self._eligible_hoanhinh_types(item)
            if not hh_opts:
                sel_opts = [disnake.SelectOption(label="(Chỉ Vũ Khí Chính / Phụ thường mới Hoán Hình được)", value="__none__")]
                sel_disabled = True
                can_act = False
                act_lbl = "Hoán Hình Binh Khí"
            else:
                sel_opts = [
                    disnake.SelectOption(
                        label=lbl,
                        value=tid,
                        description=desc,
                        default=(tid == self.selected_hoanhinh_type),
                    )
                    for tid, lbl, desc in hh_opts[:25]
                ]
                sel_disabled = False
                can_act = True
                picked_lbl = next((lbl for tid, lbl, _ in hh_opts if tid == self.selected_hoanhinh_type), hh_opts[0][1])
                short_name = picked_lbl.split(" (", 1)[0].split(" [", 1)[0]
                act_lbl = f"Hoán Hình → {short_name}"

            sub_sel = disnake.ui.StringSelect(
                placeholder="Chọn loại Vũ Khí Chính / Vũ Khí Phụ muốn Hoán Hình sang...",
                options=sel_opts[:25],
                disabled=sel_disabled,
                row=2,
            )
            sub_sel.callback = self._on_select_hoanhinh_type
            self.add_item(sub_sel)

            kt_tab = disnake.ui.Button(label="Kế Thừa", style=disnake.ButtonStyle.secondary, row=3)
            kt_tab.callback = self._on_submode_ke_thua
            self.add_item(kt_tab)

            hh_tab = disnake.ui.Button(label="Hoán Hình", style=disnake.ButtonStyle.primary, row=3)
            hh_tab.callback = self._on_submode_hoan_hinh
            self.add_item(hh_tab)

            act_btn = disnake.ui.Button(
                label=act_lbl[:80],
                style=disnake.ButtonStyle.success,
                disabled=(not can_act),
                row=3,
            )
            act_btn.callback = self._on_execute_hoanhinh
            self.add_item(act_btn)

        self._add_bottom_utility_row(4, item)

    async def _render(self, interaction: disnake.MessageInteraction) -> None:
        self._rebuild_components()
        embed = self.build_embed()
        await _edit_or_send(interaction, embed=embed, view=self)

    # --- Navigation Callbacks ---

    async def _on_select_item(self, interaction: disnake.MessageInteraction):
        val = interaction.values[0]
        if val == "__none__":
            await interaction.response.defer()
            return
        if val == "__page_prev__":
            self.item_page = max(0, self.item_page - 1)
            self.status_banner = None
            await self._render(interaction)
            return
        if val == "__page_next__":
            self.item_page += 1
            self.status_banner = None
            await self._render(interaction)
            return
        self.selected_item_id = val
        self.source_page = 0
        if self.mode == "luyen_che_do":
            self.mode = self.prev_forge_mode
        self.use_thien_cong_phu = False
        self.use_ho_phu = False
        self.status_banner = None
        await self._render(interaction)

    async def _on_select_mode(self, interaction: disnake.MessageInteraction):
        val = interaction.values[0]
        if val in FORGE_MODE_IDS:
            self.mode = val
            self.prev_forge_mode = val
            self.source_page = 0
        self.status_banner = None
        await self._render(interaction)

    async def _on_select_affix(self, interaction: disnake.MessageInteraction):
        val = interaction.values[0]
        if val == "__none__":
            await interaction.response.defer()
            return
        try:
            self.selected_affix_idx = int(val)
        except ValueError:
            self.selected_affix_idx = 0
        self.status_banner = None
        await self._render(interaction)

    async def _on_select_source(self, interaction: disnake.MessageInteraction):
        val = interaction.values[0]
        if val == "__none__":
            await interaction.response.defer()
            return
        if val == "__page_prev__":
            self.source_page -= 1
        elif val == "__page_next__":
            self.source_page += 1
        elif self.mode == "tinh_luyen":
            self.refine_source = val
        else:
            self.selected_transfer_src_id = val
        self.status_banner = None
        await self._render(interaction)

    async def _on_submode_ke_thua(self, interaction: disnake.MessageInteraction):
        self.kh_submode = "ke_thua"
        self.status_banner = None
        await self._render(interaction)

    async def _on_submode_hoan_hinh(self, interaction: disnake.MessageInteraction):
        self.kh_submode = "hoan_hinh"
        self.status_banner = None
        await self._render(interaction)

    async def _on_select_hoanhinh_type(self, interaction: disnake.MessageInteraction):
        val = interaction.values[0]
        if val == "__none__":
            await interaction.response.defer()
            return
        self.selected_hoanhinh_type = val
        self.status_banner = None
        await self._render(interaction)

    async def _on_open_mythic_craft_mode(self, interaction: disnake.MessageInteraction):
        if self.mode in FORGE_MODE_IDS:
            self.prev_forge_mode = self.mode
        self.mode = "luyen_che_do"
        self.status_banner = None
        await self._render(interaction)

    async def _on_back_from_craft(self, interaction: disnake.MessageInteraction):
        self.mode = self.prev_forge_mode
        self.status_banner = None
        await self._render(interaction)

    async def _on_select_mythic_craft(self, interaction: disnake.MessageInteraction):
        val = interaction.values[0]
        if val == "__none__":
            await interaction.response.defer()
            return
        self.selected_mythic_craft_id = val
        self.status_banner = None
        await self._render(interaction)

    # --- Action Callbacks ---

    async def _on_toggle_tcp(self, interaction: disnake.MessageInteraction):
        self.use_thien_cong_phu = not self.use_thien_cong_phu
        self.status_banner = None
        await self._render(interaction)

    async def _on_toggle_ho_phu(self, interaction: disnake.MessageInteraction):
        self.use_ho_phu = not self.use_ho_phu
        self.status_banner = None
        await self._render(interaction)

    async def _on_execute_enhance(self, interaction: disnake.MessageInteraction):
        if not await ensure_pve_access(interaction):
            return
        if not await record_and_gate_captcha(interaction, self.bot):
            return
        item = self._selected_item()
        if item is None:
            await _send_ephemeral_warn(interaction, "Chưa chọn Pháp Bảo", "Kho không có Pháp Bảo để Cường Hóa.")
            return
        item_id = str(item["id"])
        pve_db = self._db()
        lock = get_pve_user_lock(self.guild_id, self.author.id)
        async with lock:
            try:
                res = await asyncio.to_thread(
                    pve_db.enhance_item,
                    self.guild_id,
                    self.author.id,
                    item_id,
                    use_thien_cong_phu=self.use_thien_cong_phu,
                    use_ho_phu=self.use_ho_phu,
                )
            except (EconomyError, ForgeError) as exc:
                await _send_ephemeral_warn(interaction, "Không thể Cường Hóa", str(exc))
                return
            await self._reload_state(keep_item_id=item_id)

        out = res["outcome"]
        self.use_thien_cong_phu = False
        self.use_ho_phu = False
        if out.success:
            self.status_banner = (
                f"**[Cường Hóa Thành Công!]** **+{out.old_level} → +{out.new_level}** "
                f"*(tốn {fmt_coins(out.sc_cost)} + {out.stone_cost} Huyền Thiết)*."
            )
        elif out.ho_phu_saved:
            self.status_banner = (
                f"**[Cường Hóa Thất Bại — Hộ Phù Bảo Vệ!]** Giữ nguyên **+{out.new_level}** "
                f"*(tỉ lệ {out.effective_rate:.1f}%, đã tích Thiên Công)*."
            )
        elif out.downgraded:
            self.status_banner = (
                f"**[Cường Hóa Thất Bại!]** Tụt cấp **+{out.old_level} → +{out.new_level}** "
                f"*(tỉ lệ {out.effective_rate:.1f}%)*."
            )
        else:
            self.status_banner = (
                f"**[Cường Hóa Thất Bại]** Giữ nguyên **+{out.new_level}** "
                f"*(tỉ lệ {out.effective_rate:.1f}% • đã tích lũy Thiên Công cho lần đập kế)*."
            )

        await self._render(interaction)

        if out.success and out.new_level >= 13:
            await emit_log(
                self.bot,
                guild_id=self.guild_id,
                category="economy",
                action="pve_enhance_high",
                actor=self.author,
                channel=interaction.channel,
                title=f"Thần Binh Xuất Thế (+{out.new_level})!",
                summary=f"{self.author.display_name} đã Cường Hóa thành công {format_item_label(out.item)} lên **+{out.new_level}**!",
            )

    async def _execute_reroll_mode(self, interaction: disnake.MessageInteraction, reroll_mode: str):
        if not await ensure_pve_access(interaction):
            return
        if not await record_and_gate_captcha(interaction, self.bot):
            return
        item = self._selected_item()
        if item is None:
            await _send_ephemeral_warn(interaction, "Chưa chọn Pháp Bảo", "Không có Pháp Bảo để thao tác.")
            return
        item_id = str(item["id"])
        line_no = self.selected_affix_idx + 1
        pve_db = self._db()
        lock = get_pve_user_lock(self.guild_id, self.author.id)
        async with lock:
            try:
                res = await asyncio.to_thread(
                    pve_db.reroll_item,
                    self.guild_id,
                    self.author.id,
                    item_id,
                    line_no,
                    reroll_mode,
                )
            except (EconomyError, ForgeError) as exc:
                await _send_ephemeral_warn(interaction, "Không thể thực hiện", str(exc))
                return
            await self._reload_state(keep_item_id=item_id)

        gd = get_game_data()
        o_aff = res["old_affix"]
        n_aff = res["new_affix"]
        o_cfg = gd.affixes[str(o_aff["id"])]
        n_cfg = gd.affixes[str(n_aff["id"])]
        verb = "Mài Giũa" if reroll_mode == "mai_giua" else "Tẩy Luyện"
        self.status_banner = (
            f"**[{verb} Thành Công — Dòng #{line_no}]** "
            f"**{o_cfg['name']} +{o_aff['val']}{o_cfg['unit']}** → **{n_cfg['name']} +{n_aff['val']}{n_cfg['unit']}** "
            f"*(tốn {fmt_coins(res['sc_cost'])} + {res['dust_cost']} Linh Trần)*."
        )
        await self._render(interaction)

    async def _on_execute_mai_giua(self, interaction: disnake.MessageInteraction):
        await self._execute_reroll_mode(interaction, "mai_giua")

    async def _on_execute_tay_luyen(self, interaction: disnake.MessageInteraction):
        await self._execute_reroll_mode(interaction, "tay_luyen")

    async def _on_execute_ascend_ilv(self, interaction: disnake.MessageInteraction):
        if not await ensure_pve_access(interaction):
            return
        item = self._selected_item()
        if item is None:
            await _send_ephemeral_warn(interaction, "Chưa chọn Pháp Bảo", "Không có Pháp Bảo để Tế Luyện.")
            return
        item_id = str(item["id"])
        pve_db = self._db()
        lock = get_pve_user_lock(self.guild_id, self.author.id)
        async with lock:
            try:
                res = await asyncio.to_thread(pve_db.ascend_item_ilv, self.guild_id, self.author.id, item_id, target_ilv=50)
            except (EconomyError, ForgeError) as exc:
                await _send_ephemeral_warn(interaction, "Không thể Thăng Cấp iLv", str(exc))
                return
            await self._reload_state(keep_item_id=item_id)

        diff = _format_main_stats_diff(res["old_item"], res["item"], self.char_state.get("school_id"))
        self.status_banner = (
            f"**[Tế Luyện Thăng Cấp Thành Công!]** **iLv {res['old_ilv']} → iLv {res['new_ilv']}** • {diff}."
        )
        await self._render(interaction)

    async def _on_execute_ascend_set(self, interaction: disnake.MessageInteraction):
        if not await ensure_pve_access(interaction):
            return
        item = self._selected_item()
        if item is None:
            await _send_ephemeral_warn(interaction, "Chưa chọn Pháp Bảo", "Không có Pháp Bảo để Thăng Phẩm.")
            return
        item_id = str(item["id"])
        pve_db = self._db()
        lock = get_pve_user_lock(self.guild_id, self.author.id)
        async with lock:
            try:
                res = await asyncio.to_thread(pve_db.ascend_set_rarity, self.guild_id, self.author.id, item_id)
            except (EconomyError, ForgeError) as exc:
                await _send_ephemeral_warn(interaction, "Không thể Thăng Phẩm Set", str(exc))
                return
            await self._reload_state(keep_item_id=item_id)

        gd = get_game_data()
        n_aff = res.get("new_affix") or {}
        a_cfg = gd.affixes.get(str(n_aff.get("id", "")), {})
        aff_txt = (
            f" • Mở dòng mới: **{a_cfg.get('name', n_aff.get('id'))} +{n_aff.get('val')}{a_cfg.get('unit', '')}**"
            if n_aff
            else ""
        )
        self.status_banner = (
            f"**[Thăng Phẩm Set → Cam Thành Công!]** {format_item_label(res['item'])} "
            f"*(tối đa +15, giữ nguyên Set)*{aff_txt}."
        )
        await self._render(interaction)

    async def _execute_engrave_mode(self, interaction: disnake.MessageInteraction, eng_mode: str):
        if not await ensure_pve_access(interaction):
            return
        item = self._selected_item()
        if item is None:
            await _send_ephemeral_warn(interaction, "Chưa chọn Pháp Bảo", "Không có Pháp Bảo để Khắc Linh Văn.")
            return
        item_id = str(item["id"])
        pve_db = self._db()
        lock = get_pve_user_lock(self.guild_id, self.author.id)
        async with lock:
            try:
                res = await asyncio.to_thread(pve_db.engrave_item, self.guild_id, self.author.id, item_id, eng_mode)
            except (EconomyError, ForgeError) as exc:
                await _send_ephemeral_warn(interaction, "Không thể Khắc Linh Văn", str(exc))
                return
            await self._reload_state(keep_item_id=item_id)

        gd = get_game_data()
        old_txt = _format_engraving_text(res.get("old_engraving"), gd)
        new_txt = _format_engraving_text(res.get("new_engraving"), gd)
        verb = "Khắc Linh Văn Mới" if eng_mode == "khac_moi" else "Mài Giũa Linh Văn"
        self.status_banner = f"**[{verb} Thành Công!]**\n• Trước: {old_txt}\n• Sau: {new_txt}"
        await self._render(interaction)

    async def _on_execute_engrave_new(self, interaction: disnake.MessageInteraction):
        await self._execute_engrave_mode(interaction, "khac_moi")

    async def _on_execute_engrave_mai(self, interaction: disnake.MessageInteraction):
        await self._execute_engrave_mode(interaction, "mai_van")

    async def _on_execute_refine(self, interaction: disnake.MessageInteraction):
        if not await ensure_pve_access(interaction):
            return
        item = self._selected_item()
        if item is None:
            await _send_ephemeral_warn(interaction, "Chưa chọn Pháp Bảo", "Không có Pháp Bảo để Tinh Luyện.")
            return
        item_id = str(item["id"])
        sac_id = None if self.refine_source == "__shards__" else self.refine_source
        pve_db = self._db()
        lock = get_pve_user_lock(self.guild_id, self.author.id)
        async with lock:
            try:
                res = await asyncio.to_thread(
                    pve_db.refine_mythic_item,
                    self.guild_id,
                    self.author.id,
                    item_id,
                    sacrifice_item_id=sac_id,
                    expected_refine_level=int(item.get("refine_level", 0)),
                )
            except (EconomyError, ForgeError) as exc:
                await _send_ephemeral_warn(interaction, "Không thể Tinh Luyện Đồ Đỏ", str(exc))
                return
            self.refine_source = "__shards__"
            await self._reload_state(keep_item_id=item_id)

        gd = get_game_data()
        old_r = int(res.get("old_refine_level", 0))
        new_r = int(res.get("new_refine_level", old_r + 1))
        uid = str(res["item"].get("unique_id") or "")
        via_txt = " *(dung hợp bản trùng)*" if res.get("used_duplicate") else " *(tiêu Mảnh Thiên Đạo)*"
        eff_txt = _format_mythic_effect_at_level(gd, uid, new_r)
        self.status_banner = (
            f"**[Tinh Luyện Đồ Đỏ Thành Công!]** **Bậc {old_r + 1} → Bậc {new_r + 1}/5**{via_txt}\n"
            f"• Thiên Ấn mới: {eff_txt}"
        )
        await self._render(interaction)

    async def _on_execute_transfer(self, interaction: disnake.MessageInteraction):
        if not await ensure_pve_access(interaction):
            return
        dst = self._selected_item()
        if dst is None or not self.selected_transfer_src_id:
            await _send_ephemeral_warn(interaction, "Không thể Kế Thừa", "Hãy chọn món nguồn hợp lệ trước.")
            return
        dst_id = str(dst["id"])
        src_id = str(self.selected_transfer_src_id)
        pve_db = self._db()
        lock = get_pve_user_lock(self.guild_id, self.author.id)
        async with lock:
            try:
                res = await asyncio.to_thread(pve_db.transfer_item, self.guild_id, self.author.id, src_id, dst_id)
            except (EconomyError, ForgeError) as exc:
                await _send_ephemeral_warn(interaction, "Không thể Kế Thừa", str(exc))
                return
            self.selected_transfer_src_id = None
            await self._reload_state(keep_item_id=dst_id)

        self.status_banner = (
            f"**[Kế Thừa Thành Công!]** {format_item_label(res['dst_item'])} nhận cấp Cường Hóa mới "
            f"*(món nguồn hoàn +{res['src_dust_refund']} Linh Trần • tốn {fmt_coins(res['sc_cost'])} + {res['dust_cost']} Linh Trần)*."
        )
        await self._render(interaction)

    async def _on_execute_hoanhinh(self, interaction: disnake.MessageInteraction):
        if not await ensure_pve_access(interaction):
            return
        item = self._selected_item()
        if item is None or not self.selected_hoanhinh_type:
            await _send_ephemeral_warn(interaction, "Không thể Hoán Hình", "Hãy chọn loại binh khí đích hợp lệ trước.")
            return
        item_id = str(item["id"])
        target_type = str(self.selected_hoanhinh_type)
        pve_db = self._db()
        lock = get_pve_user_lock(self.guild_id, self.author.id)
        async with lock:
            try:
                res = await asyncio.to_thread(pve_db.hoanhinh_item, self.guild_id, self.author.id, item_id, target_type)
            except (EconomyError, ForgeError) as exc:
                await _send_ephemeral_warn(interaction, "Không thể Hoán Hình", str(exc))
                return
            self.selected_hoanhinh_type = None
            await self._reload_state(keep_item_id=item_id)

        off_note = (
            f" *(đã tự tháo Vũ Khí Phụ {format_item_label(res['unequipped_offhand'])})*"
            if res.get("unequipped_offhand") is not None
            else ""
        )
        self.status_banner = (
            f"**[Hoán Hình Thành Công!]** {format_item_label(res['old_item'])} → {format_item_label(res['item'])} "
            f"*(tốn {fmt_coins(res['sc_cost'])} + {res['dust_cost']} Linh Trần)*{off_note}."
        )
        await self._render(interaction)

    async def _on_execute_mythic_craft(self, interaction: disnake.MessageInteraction):
        if not await ensure_pve_access(interaction):
            return
        uid = self.selected_mythic_craft_id
        if not uid:
            await _send_ephemeral_warn(interaction, "Chưa chọn Pháp Bảo Đỏ", "Hãy chọn 1 trong 8 Pháp Bảo Đỏ trước.")
            return
        pve_db = self._db()
        lock = get_pve_user_lock(self.guild_id, self.author.id)
        async with lock:
            try:
                res = await asyncio.to_thread(pve_db.craft_mythic, self.guild_id, self.author.id, uid)
            except (EconomyError, ForgeError) as exc:
                await _send_ephemeral_warn(interaction, "Không thể Luyện Chế Đỏ", str(exc))
                return
            new_item = res["item"]
            self.mode = "cuong_hoa"
            self.prev_forge_mode = "cuong_hoa"
            await self._reload_state(keep_item_id=str(new_item["id"]))

        self.status_banner = (
            f"**[Luyện Chế Thiên Đạo Thành Công!]** Nhận {format_item_label(new_item, include_short_id=True)} *(iLv {new_item['ilv']})*!"
        )
        await self._render(interaction)

        await emit_log(
            self.bot,
            guild_id=self.guild_id,
            category="economy",
            action="pve_mythic_craft",
            actor=self.author,
            channel=interaction.channel,
            title="Luyện Chế Thiên Đạo Pháp Bảo!",
            summary=f"{self.author.display_name} đã hợp nhất 15 Mảnh Thiên Đạo để Luyện Chế {format_item_label(new_item)}!",
        )

    # --- Utility Row Callbacks ---

    async def _on_toggle_lock(self, interaction: disnake.MessageInteraction):
        if not await ensure_pve_access(interaction):
            return
        item = self._selected_item()
        if item is None:
            await interaction.response.defer()
            return
        item_id = str(item["id"])
        pve_db = self._db()
        lock = get_pve_user_lock(self.guild_id, self.author.id)
        async with lock:
            try:
                updated = await asyncio.to_thread(pve_db.toggle_lock_item, self.guild_id, self.author.id, item_id)
            except EconomyError as exc:
                await _send_ephemeral_warn(interaction, "Không thể đổi trạng thái khóa", str(exc))
                return
            await self._reload_state(keep_item_id=item_id)

        self.status_banner = (
            f"**[Đã Khóa Bảo Vệ]** {format_item_label(updated)}."
            if updated["locked"]
            else f"**[Đã Mở Khóa]** {format_item_label(updated)}."
        )
        await self._render(interaction)

    async def _on_open_kho(self, interaction: disnake.MessageInteraction):
        from cogs.PvE.phapbao import PhapBaoInventoryView

        pve_db = self._db()
        char_state, all_items = await asyncio.to_thread(
            lambda: (
                pve_db.get_character_state(self.guild_id, self.author.id),
                pve_db.list_items(self.guild_id, self.author.id),
            )
        )
        inv_view = PhapBaoInventoryView(
            self.bot,
            self.guild_id,
            self.author,
            char_state,
            all_items,
            mode="trangbi",
            pve_db=pve_db,
        )
        await interaction.response.edit_message(embed=inv_view.build_embed(), view=inv_view)
        self.stop()

    async def _on_close(self, interaction: disnake.MessageInteraction):
        disable_all_buttons(self)
        await interaction.response.edit_message(view=self)
        self.stop()


def setup(bot: commands.Bot) -> None:
    """Module giao diện Lò Rèn Thống Nhất (không đăng ký slash command gốc mới)."""
    return None
