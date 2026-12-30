"""Unified 24/7 Live Tài Xỉu (PvP Cân Cửa + PvE Nhà Cái) with Persistent Round History & Soi Cầu."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import time
from types import SimpleNamespace
from typing import Any

import disnake
from disnake.ext import commands, tasks

import config
from cogs.Casino.game_logic import apply_house_rake, evaluate_taixiu, roll_taixiu
from cogs.Economy.stories import announce_story_unlocks
from utils.economy_db import EconomyError, fmt_coins, get_economy_db
from utils.ui import Theme, make_embed, send_error, warning_embed

BET_LABELS = {
    "pvp_tai": "[PvP] Phe TÀI",
    "pvp_xiu": "[PvP] Phe XỈU",
    "pve_tai": "[PvE] Tài (x2)",
    "pve_xiu": "[PvE] Xỉu (x2)",
    "pve_chan": "[PvE] Chẵn (x2)",
    "pve_le": "[PvE] Lẻ (x2)",
    "pve_triple": "[PvE] Bộ Ba (x25)",
}


def analyze_taixiu_cau(history: list[dict[str, Any]]) -> dict[str, Any]:
    """Analyze newest-first `taixiu_rounds` rows into Bead Road, ratios, pattern, and dice frequencies."""
    if not history:
        return {
            "total_rounds": 0,
            "bead_road": "*(Chưa có lịch sử phiên)*",
            "stats_20": {"tai": 0, "xiu": 0, "triple": 0, "chan": 0, "le": 0, "n": 0},
            "stats_100": {"tai": 0, "xiu": 0, "triple": 0, "chan": 0, "le": 0, "n": 0},
            "pattern": "Chưa đủ dữ liệu soi cầu",
            "dice_freq": {i: 0 for i in range(1, 7)},
            "recent_lines": [],
        }

    # Chronological oldest -> newest for bead road display
    chron_25 = list(reversed(history[:25]))
    bead_tokens = []
    for r in chron_25:
        if r["is_triple"] or r["result_tx"] == "triple":
            bead_tokens.append("🟡B")
        elif r["result_tx"] == "tai":
            bead_tokens.append("🔴T")
        else:
            bead_tokens.append("🔵X")

    def _calc_window(rows: list[dict[str, Any]]) -> dict[str, Any]:
        n = len(rows)
        if n == 0:
            return {"tai": 0, "xiu": 0, "triple": 0, "chan": 0, "le": 0, "n": 0}
        tai = sum(1 for r in rows if r["result_tx"] == "tai")
        xiu = sum(1 for r in rows if r["result_tx"] == "xiu")
        trip = sum(1 for r in rows if r["is_triple"])
        chan = sum(1 for r in rows if r["result_oe"] == "chan")
        le = sum(1 for r in rows if r["result_oe"] == "le")
        return {
            "n": n,
            "tai": tai,
            "xiu": xiu,
            "triple": trip,
            "chan": chan,
            "le": le,
            "tai_pct": round(tai * 100 / n, 1),
            "xiu_pct": round(xiu * 100 / n, 1),
            "chan_pct": round(chan * 100 / n, 1),
            "le_pct": round(le * 100 / n, 1),
        }

    # Pattern recognition from newest backwards
    non_triple = [r["result_tx"] for r in history[:12] if r["result_tx"] in ("tai", "xiu")]
    pattern = "Cầu hỗn hợp"
    if non_triple:
        first = non_triple[0]
        streak = 0
        for item in non_triple:
            if item == first:
                streak += 1
            else:
                break
        if streak >= 3:
            lbl = "TÀI" if first == "tai" else "XỈU"
            pattern = f"Đang cầu bệt **{lbl}** ({streak} tay liên tiếp)"
        else:
            # Check 1-1 alternation
            alt = 1
            for idx in range(1, len(non_triple)):
                if non_triple[idx] != non_triple[idx - 1]:
                    alt += 1
                else:
                    break
            if alt >= 4:
                pattern = f"Đang cầu đảo **1-1** ({alt} tay liên tiếp)"
            elif streak == 2:
                lbl = "TÀI" if first == "tai" else "XỈU"
                pattern = f"Đôi **{lbl}** (2 tay gần nhất)"

    dice_freq = {i: 0 for i in range(1, 7)}
    for r in history[:100]:
        for k in ("d1", "d2", "d3"):
            val = int(r[k])
            if 1 <= val <= 6:
                dice_freq[val] += 1

    recent_lines = []
    for r in history[:10]:
        if r["is_triple"]:
            tag = "🟡 BỘ BA"
        elif r["result_tx"] == "tai":
            tag = "🔴 TÀI"
        else:
            tag = "🔵 XỈU"
        oe = "Bộ ba" if r["is_triple"] else ("Chẵn" if r["result_oe"] == "chan" else "Lẻ")
        recent_lines.append(
            f"`#{r['round_no']}` {tag} ({oe}) — `[{r['d1']}-{r['d2']}-{r['d3']}]` = **{r['total']}**"
        )

    return {
        "total_rounds": len(history),
        "bead_road": " ".join(bead_tokens),
        "stats_20": _calc_window(history[:20]),
        "stats_100": _calc_window(history[:100]),
        "pattern": pattern,
        "dice_freq": dice_freq,
        "recent_lines": recent_lines,
    }


@dataclass
class TaiXiuGuildTable:
    guild_id: int
    round_no: int
    phase: str = "betting"  # betting | locked | rolling | cooldown
    phase_end_ts: float = 0.0
    # user_id -> {"side": "tai"|"xiu", "amount": int, "name": str}
    pvp_bets: dict[int, dict[str, Any]] = field(default_factory=dict)
    # list of {"user_id": int, "name": str, "choice": str, "amount": int}
    pve_bets: list[dict[str, Any]] = field(default_factory=list)
    channel_id: int | None = None
    message_id: int | None = None
    last_activity_ts: float = 0.0
    last_summary: str = ""
    last_dice: tuple[int, int, int] | None = None
    rolling_lock: bool = False


class TaiXiuBetModal(disnake.ui.Modal):
    def __init__(self, cog: "TaiXiuLive", bet_key: str, table: TaiXiuGuildTable):
        self.cog = cog
        self.bet_key = bet_key
        self.table = table
        label = BET_LABELS.get(bet_key, bet_key)
        components = [
            disnake.ui.TextInput(
                label=f"Số tiền cược ({label})",
                custom_id="bet_amount",
                style=disnake.TextInputStyle.short,
                placeholder="Nhập số coin (ví dụ: 500, all, hoặc half)",
                min_length=1,
                max_length=16,
                required=True,
            )
        ]
        super().__init__(title=f"Phiên #{table.round_no} — {label}"[:45], components=components)

    async def callback(self, interaction: disnake.ModalInteraction):
        if interaction.guild is None:
            return
        await self.cog.process_modal_bet(interaction, self.table, self.bet_key, interaction.text_values.get("bet_amount", ""))


class TaiXiuTableView(disnake.ui.View):
    def __init__(self, cog: "TaiXiuLive", guild_id: int, *, betting_open: bool = True):
        super().__init__(timeout=None)
        self.cog = cog
        self.guild_id = guild_id
        for child in self.children:
            if isinstance(child, disnake.ui.Button) and child.custom_id and child.custom_id.startswith("tx_bet:"):
                child.disabled = not betting_open

    async def _open_bet_modal(self, bet_key: str, interaction: disnake.MessageInteraction):
        if interaction.guild is None:
            return
        table = self.cog.get_table(interaction.guild.id)
        if table.phase != "betting":
            await interaction.response.send_message(
                embed=warning_embed("Đã khóa sổ phiên này", "Vui lòng chờ giây lát để mở bát và sang phiên kế tiếp!", use_now=False),
                ephemeral=True,
            )
            return
        await interaction.response.send_modal(TaiXiuBetModal(self.cog, bet_key, table))

    # Row 0: PvP Cân Cửa
    @disnake.ui.button(label="[PvP] Đặt TÀI", style=disnake.ButtonStyle.primary, row=0, custom_id="tx_bet:pvp_tai")
    async def pvp_tai_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        await self._open_bet_modal("pvp_tai", interaction)

    @disnake.ui.button(label="[PvP] Đặt XỈU", style=disnake.ButtonStyle.success, row=0, custom_id="tx_bet:pvp_xiu")
    async def pvp_xiu_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        await self._open_bet_modal("pvp_xiu", interaction)

    # Row 1: PvE Nhà Cái
    @disnake.ui.button(label="Tài x2", style=disnake.ButtonStyle.secondary, row=1, custom_id="tx_bet:pve_tai")
    async def pve_tai_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        await self._open_bet_modal("pve_tai", interaction)

    @disnake.ui.button(label="Xỉu x2", style=disnake.ButtonStyle.secondary, row=1, custom_id="tx_bet:pve_xiu")
    async def pve_xiu_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        await self._open_bet_modal("pve_xiu", interaction)

    @disnake.ui.button(label="Chẵn x2", style=disnake.ButtonStyle.secondary, row=1, custom_id="tx_bet:pve_chan")
    async def pve_chan_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        await self._open_bet_modal("pve_chan", interaction)

    @disnake.ui.button(label="Lẻ x2", style=disnake.ButtonStyle.secondary, row=1, custom_id="tx_bet:pve_le")
    async def pve_le_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        await self._open_bet_modal("pve_le", interaction)

    @disnake.ui.button(label="Bộ Ba x25", style=disnake.ButtonStyle.danger, row=1, custom_id="tx_bet:pve_triple")
    async def pve_triple_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        await self._open_bet_modal("pve_triple", interaction)

    # Row 2: Utility
    @disnake.ui.button(label="Soi Cầu", style=disnake.ButtonStyle.primary, row=2, custom_id="tx_util:cau")
    async def soi_cau_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        if interaction.guild is None:
            return
        embed = await self.cog.build_cau_embed(interaction.guild.id, interaction.author)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @disnake.ui.button(label="Cược của tôi", style=disnake.ButtonStyle.secondary, row=2, custom_id="tx_util:mybets")
    async def my_bets_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        if interaction.guild is None:
            return
        table = self.cog.get_table(interaction.guild.id)
        uid = interaction.author.id
        lines = []
        pvp = table.pvp_bets.get(uid)
        if pvp:
            side_lbl = "TÀI" if pvp["side"] == "tai" else "XỈU"
            lines.append(f"• **PvP Phe {side_lbl}**: `{fmt_coins(pvp['amount'])}`")
        for b in table.pve_bets:
            if b["user_id"] == uid:
                lines.append(f"• **{BET_LABELS.get('pve_' + b['choice'], b['choice'])}**: `{fmt_coins(b['amount'])}`")
        wallet = await asyncio.to_thread(self.cog.db.get_wallet, interaction.guild.id, uid)
        desc = "\n".join(lines) if lines else "Bạn chưa đặt cửa nào trong phiên này."
        desc += f"\n\nSố dư ví hiện tại: **{fmt_coins(wallet['balance'])}**"
        await interaction.response.send_message(
            embed=make_embed(title=f"Vé cược Phiên #{table.round_no}", description=desc, color=Theme.INFO),
            ephemeral=True,
        )

    @disnake.ui.button(label="Làm mới", style=disnake.ButtonStyle.secondary, row=2, custom_id="tx_util:refresh")
    async def refresh_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        if interaction.guild is None:
            return
        table = self.cog.get_table(interaction.guild.id)
        embed = await self.cog.build_table_embed(table)
        view = TaiXiuTableView(self.cog, interaction.guild.id, betting_open=(table.phase == "betting"))
        await interaction.response.edit_message(embed=embed, view=view)


class TaiXiuLive(commands.Cog):
    """24/7 Unified PvE & PvP Tài Xỉu table with live bead-road Soi Cầu."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.db = get_economy_db()
        self.tables: dict[int, TaiXiuGuildTable] = {}
        self.round_ticker.start()

    def cog_unload(self):
        self.round_ticker.cancel()
        # Synchronously refund any open round bets so zero coins are lost on shutdown
        for gid, table in list(self.tables.items()):
            for uid, b in list(table.pvp_bets.items()):
                try:
                    self.db.credit(gid, uid, b["amount"], tx_type="taixiu_shutdown_refund", source="taixiu_pvp")
                except Exception:
                    pass
            for b in list(table.pve_bets):
                try:
                    self.db.credit(gid, b["user_id"], b["amount"], tx_type="taixiu_shutdown_refund", source="taixiu_pve")
                except Exception:
                    pass
            table.pvp_bets.clear()
            table.pve_bets.clear()

    def _round_seconds(self) -> int:
        return max(30, min(180, int(config.get_nested("CASINO_CONFIG.taixiu_round_seconds", 60) or 60)))

    def get_table(self, guild_id: int) -> TaiXiuGuildTable:
        table = self.tables.get(guild_id)
        if table is None:
            latest = self.db.get_latest_taixiu_round_no(guild_id)
            now = time.time()
            table = TaiXiuGuildTable(
                guild_id=guild_id,
                round_no=latest + 1,
                phase="betting",
                phase_end_ts=now + self._round_seconds(),
                last_activity_ts=0.0,
            )
            self.tables[guild_id] = table
        return table

    @commands.Cog.listener()
    async def on_ready(self):
        for guild in self.bot.guilds:
            await asyncio.to_thread(self.get_table, guild.id)

    async def build_cau_embed(self, guild_id: int, requester=None) -> disnake.Embed:
        history = await asyncio.to_thread(self.db.get_taixiu_history, guild_id, 100)
        info = analyze_taixiu_cau(history)
        s20 = info["stats_20"]
        s100 = info["stats_100"]

        embed = make_embed(
            title="Soi Cầu Tài Xỉu 24/7",
            description=(
                f"**Nhận định hiện tại:** {info['pattern']}\n\n"
                f"**Cầu 25 phiên gần nhất (Trái → Phải):**\n{info['bead_road']}"
            ),
            color=Theme.PRIMARY,
            requester=requester,
        )
        if s20["n"] > 0:
            embed.add_field(
                name=f"Thống kê {s20['n']} phiên gần nhất",
                value=(
                    f"🔴 Tài: **{s20['tai']}** (`{s20['tai_pct']}%`) • 🔵 Xỉu: **{s20['xiu']}** (`{s20['xiu_pct']}%`)\n"
                    f"Chẵn: **{s20['chan']}** (`{s20['chan_pct']}%`) • Lẻ: **{s20['le']}** (`{s20['le_pct']}%`) • Bộ Ba: **{s20['triple']}**"
                ),
                inline=False,
            )
        if s100["n"] > 20:
            embed.add_field(
                name=f"Thống kê dài hạn ({s100['n']} phiên)",
                value=(
                    f"🔴 Tài: **{s100['tai_pct']}%** • 🔵 Xỉu: **{s100['xiu_pct']}%** • "
                    f"Chẵn: **{s100['chan_pct']}%** • Lẻ: **{s100['le_pct']}%** • Bộ Ba: **{s100['triple']}**"
                ),
                inline=False,
            )
        if info["recent_lines"]:
            embed.add_field(
                name="10 phiên gần nhất",
                value="\n".join(info["recent_lines"]),
                inline=False,
            )
        freq = info["dice_freq"]
        embed.add_field(
            name="Tần suất mặt xí ngầu (100 phiên)",
            value=" • ".join(f"`[{i}]`: **{freq[i]}**" for i in range(1, 7)),
            inline=False,
        )
        return embed

    async def build_table_embed(
        self,
        table: TaiXiuGuildTable,
        *,
        reveal_line: str | None = None,
        status_banner: str | None = None,
    ) -> disnake.Embed:
        history = await asyncio.to_thread(self.db.get_taixiu_history, table.guild_id, 25)
        info = analyze_taixiu_cau(history)

        pvp_tai = [b for b in table.pvp_bets.values() if b["side"] == "tai"]
        pvp_xiu = [b for b in table.pvp_bets.values() if b["side"] == "xiu"]
        pvp_tai_sum = sum(b["amount"] for b in pvp_tai)
        pvp_xiu_sum = sum(b["amount"] for b in pvp_xiu)

        pve_sums = {"tai": 0, "xiu": 0, "chan": 0, "le": 0, "triple": 0}
        for b in table.pve_bets:
            pve_sums[b["choice"]] = pve_sums.get(b["choice"], 0) + b["amount"]
        pve_total = sum(pve_sums.values())

        if status_banner:
            header_line = status_banner
        elif table.phase == "betting":
            header_line = f"**ĐANG NHẬN CƯỢC** • Khóa sổ & mở bát <t:{int(table.phase_end_ts)}:R>"
        elif table.phase == "locked":
            header_line = f"**ĐÃ KHÓA SỔ** • Chuẩn bị xóc bát <t:{int(table.phase_end_ts)}:R>..."
        else:
            header_line = "**ĐANG MỞ BÁT...**"

        desc_parts = [header_line]
        if reveal_line:
            desc_parts.append(f"\n{reveal_line}")
        elif table.last_summary:
            desc_parts.append(f"\n**Phiên trước:** {table.last_summary}")

        embed = make_embed(
            title=f"Sảnh Tài Xỉu 24/7 — Phiên #{table.round_no}",
            description="\n".join(desc_parts),
            color=Theme.GOLD if reveal_line else (Theme.GAME if table.phase == "betting" else Theme.WARNING),
            footer="PvP Cân Cửa: Phe thắng chia toàn bộ Pot • PvE Nhà Cái: Tài/Xỉu/Chẵn/Lẻ x2 | Bộ Ba x25",
        )
        embed.add_field(
            name=f"Cầu 25 phiên gần nhất ({info['pattern']})",
            value=info["bead_road"],
            inline=False,
        )
        embed.add_field(
            name=f"[PvP] Phe TÀI ({len(pvp_tai)} người)",
            value=f"Tổng Pot: **{fmt_coins(pvp_tai_sum)}**\n"
            + (", ".join(f"{b['name']} ({b['amount']:,})" for b in pvp_tai[:5]) or "*(Trống)*"),
            inline=True,
        )
        embed.add_field(
            name=f"[PvP] Phe XỈU ({len(pvp_xiu)} người)",
            value=f"Tổng Pot: **{fmt_coins(pvp_xiu_sum)}**\n"
            + (", ".join(f"{b['name']} ({b['amount']:,})" for b in pvp_xiu[:5]) or "*(Trống)*"),
            inline=True,
        )
        embed.add_field(
            name=f"[PvE] Cược Nhà Cái ({len(table.pve_bets)} vé • {fmt_coins(pve_total)})",
            value=(
                f"Tài: `{pve_sums['tai']:,}` • Xỉu: `{pve_sums['xiu']:,}` • "
                f"Chẵn: `{pve_sums['chan']:,}` • Lẻ: `{pve_sums['le']:,}` • Bộ Ba: `{pve_sums['triple']:,}`"
            ),
            inline=False,
        )
        return embed

    async def _fetch_table_message(self, table: TaiXiuGuildTable) -> disnake.Message | None:
        if not table.channel_id or not table.message_id:
            return None
        channel = self.bot.get_channel(table.channel_id)
        if channel is None:
            return None
        try:
            return await channel.fetch_message(table.message_id)
        except (disnake.NotFound, disnake.Forbidden, disnake.HTTPException):
            return None

    async def process_modal_bet(
        self,
        interaction: disnake.ModalInteraction,
        table: TaiXiuGuildTable,
        bet_key: str,
        raw_amount: str,
    ) -> None:
        guild = interaction.guild
        if guild is None:
            return
        if not config.is_feature_enabled("economy", True):
            await interaction.response.send_message(
                embed=warning_embed("Tính năng đang tắt", "Hệ thống Economy hiện đang tắt.", use_now=False),
                ephemeral=True,
            )
            return

        is_pvp = bet_key.startswith("pvp_")
        flag_key = "casino_pvp" if is_pvp else "casino_pve"
        if not config.is_feature_enabled(flag_key, True):
            await interaction.response.send_message(
                embed=warning_embed("Chế độ đang tắt", f"Casino {flag_key.split('_')[1].upper()} hiện đang tạm tắt.", use_now=False),
                ephemeral=True,
            )
            return
        if not config.get_nested("CASINO_CONFIG.games.taixiu", True):
            await interaction.response.send_message(
                embed=warning_embed("Trò chơi đang tắt", "Tài Xỉu hiện đang tạm tắt.", use_now=False),
                ephemeral=True,
            )
            return

        if table.phase != "betting":
            await interaction.response.send_message(
                embed=warning_embed("Đã khóa sổ", "Phiên này đã hết giờ nhận cược. Chờ phiên sau nhé!", use_now=False),
                ephemeral=True,
            )
            return

        wallet = await asyncio.to_thread(self.db.get_wallet, guild.id, interaction.author.id)
        text = str(raw_amount or "").strip().lower().replace(",", "").replace(".", "")
        if text in ("all", "max", "het", "hết"):
            bet_amt = wallet["balance"]
        elif text in ("half", "nua", "nửa"):
            bet_amt = wallet["balance"] // 2
        else:
            try:
                bet_amt = int(text)
            except ValueError:
                await interaction.response.send_message(
                    embed=warning_embed("Số tiền không hợp lệ", "Vui lòng nhập số nguyên dương, `all`, hoặc `half`.", use_now=False),
                    ephemeral=True,
                )
                return

        c_cfg = config.get_setting("CASINO_CONFIG", {}) or {}
        min_bet = int(c_cfg.get("min_bet", 10))
        if config.is_feature_enabled("cultivation", True) and interaction.guild is not None:
            mods = get_economy_db().get_destiny_modifiers(interaction.guild.id, interaction.author.id)
            min_floor = int(mods.get("casino_min_bet_floor", 0) or 0)
            if min_floor > min_bet:
                min_bet = min_floor
        max_bet = int(c_cfg.get("pvp_max_bet", 250000) if is_pvp else c_cfg.get("max_bet", 50000))
        if bet_amt < min_bet:
            await interaction.response.send_message(
                embed=warning_embed("Cược quá nhỏ", f"Mức cược tối thiểu là **{fmt_coins(min_bet)}**.", use_now=False),
                ephemeral=True,
            )
            return

        if is_pvp:
            side = bet_key.split("_", 1)[1]
            existing_pvp = table.pvp_bets.get(interaction.author.id)
            if existing_pvp and existing_pvp["side"] != side:
                await interaction.response.send_message(
                    embed=warning_embed("Không thể đặt 2 phe PvP", "Bạn đã đặt phe đối diện trong phiên này rồi!", use_now=False),
                    ephemeral=True,
                )
                return
            if ((existing_pvp["amount"] if existing_pvp else 0) + bet_amt) > max_bet:
                await interaction.response.send_message(
                    embed=warning_embed("Vượt giới hạn PvP", f"Tổng cược PvP tối đa mỗi phiên là **{fmt_coins(max_bet)}**.", use_now=False),
                    ephemeral=True,
                )
                return
        elif bet_amt > max_bet:
            await interaction.response.send_message(
                embed=warning_embed("Cược vượt giới hạn", f"Cược PvE tối đa mỗi vé là **{fmt_coins(max_bet)}**.", use_now=False),
                ephemeral=True,
            )
            return

        try:
            updated_w = await asyncio.to_thread(
                self.db.debit,
                guild.id,
                interaction.author.id,
                bet_amt,
                tx_type="taixiu_bet",
                source="taixiu_pvp" if is_pvp else "taixiu_pve",
                meta={"round_no": table.round_no, "bet_key": bet_key},
            )
        except EconomyError as exc:
            await interaction.response.send_message(
                embed=warning_embed("Không đủ tiền", str(exc), use_now=False),
                ephemeral=True,
            )
            return

        table.last_activity_ts = time.time()
        if is_pvp:
            side = bet_key.split("_", 1)[1]
            cur = table.pvp_bets.get(interaction.author.id)
            if cur:
                cur["amount"] += bet_amt
            else:
                table.pvp_bets[interaction.author.id] = {
                    "side": side,
                    "amount": bet_amt,
                    "name": interaction.author.display_name,
                }
        else:
            choice = bet_key.split("_", 1)[1]
            table.pve_bets.append(
                {
                    "user_id": interaction.author.id,
                    "name": interaction.author.display_name,
                    "choice": choice,
                    "amount": bet_amt,
                }
            )

        await interaction.response.send_message(
            f"Đã đặt **{fmt_coins(bet_amt)}** vào **{BET_LABELS[bet_key]}** (Phiên #{table.round_no}). Ví còn: **{fmt_coins(updated_w['balance'])}**.",
            ephemeral=True,
        )

        # Refresh sticky message live
        msg = await self._fetch_table_message(table)
        if msg is not None and table.phase == "betting":
            try:
                embed = await self.build_table_embed(table)
                await msg.edit(embed=embed, view=TaiXiuTableView(self, guild.id, betting_open=True))
            except (disnake.Forbidden, disnake.HTTPException):
                pass

    async def _settle_and_advance_round(self, table: TaiXiuGuildTable) -> None:
        if table.rolling_lock:
            return
        table.rolling_lock = True
        try:
            now = time.time()
            has_bets = bool(table.pvp_bets or table.pve_bets)
            msg = await self._fetch_table_message(table)
            is_recently_active = has_bets or (msg is not None and (now - table.last_activity_ts) <= 600)

            dice = roll_taixiu()
            d1, d2, d3 = dice
            total = d1 + d2 + d3
            is_triple = (d1 == d2 == d3)

            if is_recently_active and msg is not None:
                table.phase = "rolling"
                locked_view = TaiXiuTableView(self, table.guild_id, betting_open=False)
                for step_txt, wait_s in (
                    ("**Đang xóc bát...** `[ ? ] • [ ? ] • [ ? ]`", 0.9),
                    (f"**Mở viên 1:** `[{d1}]` • `[ ? ]` • `[ ? ]`", 0.9),
                    (f"**Mở viên 2:** `[{d1}]` • `[{d2}]` • `[ ? ]` *(Tạm tính: `{d1 + d2}`)*", 1.1),
                ):
                    try:
                        emb = await self.build_table_embed(
                            table,
                            reveal_line=step_txt,
                            status_banner=f"**ĐANG MỞ BÁT PHIÊN #{table.round_no}...**",
                        )
                        await msg.edit(embed=emb, view=locked_view)
                    except (disnake.Forbidden, disnake.HTTPException):
                        pass
                    await asyncio.sleep(wait_s)

            # Compute totals
            pvp_tai_total = sum(b["amount"] for b in table.pvp_bets.values() if b["side"] == "tai")
            pvp_xiu_total = sum(b["amount"] for b in table.pvp_bets.values() if b["side"] == "xiu")
            pve_total = sum(b["amount"] for b in table.pve_bets)

            await asyncio.to_thread(
                self.db.record_taixiu_round,
                table.guild_id,
                table.round_no,
                d1,
                d2,
                d3,
                pvp_tai_total=pvp_tai_total,
                pvp_xiu_total=pvp_xiu_total,
                pve_total=pve_total,
            )

            winner_notes: list[str] = []

            # Settle PvP proportionally
            if table.pvp_bets:
                if is_triple or pvp_tai_total == 0 or pvp_xiu_total == 0:
                    reason = "Ra Bộ Ba (Hòa)" if is_triple else "Chỉ có 1 phe đặt"
                    for uid, b in table.pvp_bets.items():
                        await asyncio.to_thread(
                            self.db.settle_taixiu_user_bet,
                            table.guild_id,
                            uid,
                            stake=b["amount"],
                            payout=b["amount"],
                            won=False,
                            is_pve=False,
                            source="taixiu_pvp",
                            round_no=table.round_no,
                        )
                    winner_notes.append(f"PvP hoàn tiền 100% ({reason})")
                else:
                    win_side = "tai" if total >= 11 else "xiu"
                    win_side_total = pvp_tai_total if win_side == "tai" else pvp_xiu_total
                    total_pot = pvp_tai_total + pvp_xiu_total
                    net_pot, rake = apply_house_rake(total_pot)
                    winners = [(uid, b) for uid, b in table.pvp_bets.items() if b["side"] == win_side]
                    losers = [(uid, b) for uid, b in table.pvp_bets.items() if b["side"] != win_side]

                    allocated = 0
                    payouts: dict[int, int] = {}
                    for uid, b in winners:
                        share = (net_pot * b["amount"]) // win_side_total
                        payouts[uid] = share
                        allocated += share
                    rem = net_pot - allocated
                    if rem > 0 and winners:
                        top_uid = max(winners, key=lambda x: x[1]["amount"])[0]
                        payouts[top_uid] += rem

                    for uid, b in winners:
                        pay = payouts[uid]
                        await asyncio.to_thread(
                            self.db.settle_taixiu_user_bet,
                            table.guild_id,
                            uid,
                            stake=b["amount"],
                            payout=pay,
                            won=True,
                            is_pve=False,
                            source="taixiu_pvp",
                            round_no=table.round_no,
                        )
                        winner_notes.append(f"PvP: **{b['name']}** `+{fmt_coins(pay - b['amount'])}`")
                    for uid, b in losers:
                        await asyncio.to_thread(
                            self.db.settle_taixiu_user_bet,
                            table.guild_id,
                            uid,
                            stake=b["amount"],
                            payout=0,
                            won=False,
                            is_pve=False,
                            source="taixiu_pvp",
                            round_no=table.round_no,
                        )

            # Settle PvE individual bets (with auto-insurance and Story effects)
            pending_story_unlocks: dict[int, tuple[str, list[dict[str, Any]]]] = {}
            for b in table.pve_bets:
                pay, won, _ = evaluate_taixiu(dice, b["choice"], b["amount"])
                res = await asyncio.to_thread(
                    self.db.settle_taixiu_user_bet,
                    table.guild_id,
                    b["user_id"],
                    stake=b["amount"],
                    payout=pay,
                    won=won,
                    is_pve=True,
                    source="taixiu_pve",
                    round_no=table.round_no,
                )
                story_win_bonus = int(res.get("story_win_bonus", 0) or 0)
                if won:
                    bonus_txt = f" (+{fmt_coins(story_win_bonus)} Câu Chuyện)" if story_win_bonus > 0 else ""
                    winner_notes.append(f"PvE ({b['choice']}): **{b['name']}** nhận **{fmt_coins(pay)}**{bonus_txt}")
                else:
                    story_loss_save = int(res.get("story_loss_save", 0) or 0)
                    story_cashback = int(res.get("story_cashback", 0) or 0)
                    story_loss_parts: list[str] = []
                    if story_loss_save > 0:
                        story_loss_parts.append(f"miễn thua **{fmt_coins(story_loss_save)}**")
                    if story_cashback > 0:
                        story_loss_parts.append(f"hoàn **{fmt_coins(story_cashback)}**")
                    if story_loss_parts:
                        winner_notes.append(f"Câu Chuyện ({b['name']}): " + ", ".join(story_loss_parts))
                    ins_refund = int(res.get("insurance_refund", 0) or 0)
                    if ins_refund > 0:
                        winner_notes.append(f"BH ({b['name']}): hoàn **{fmt_coins(ins_refund)}**")
                unlocks = res.get("story_unlocks") or []
                if unlocks:
                    entry = pending_story_unlocks.get(b["user_id"])
                    if entry is None:
                        pending_story_unlocks[b["user_id"]] = (b["name"], list(unlocks))
                    else:
                        entry[1].extend(unlocks)

            if is_triple:
                res_badge = f"🟡 BỘ BA `[{d1}-{d2}-{d3}]` ({total})"
            elif total >= 11:
                oe = "Chẵn" if total % 2 == 0 else "Lẻ"
                res_badge = f"🔴 TÀI • {oe} `[{d1}-{d2}-{d3}]` ({total})"
            else:
                oe = "Chẵn" if total % 2 == 0 else "Lẻ"
                res_badge = f"🔵 XỈU • {oe} `[{d1}-{d2}-{d3}]` ({total})"

            table.last_summary = f"Phiên `#{table.round_no}`: {res_badge}"
            if winner_notes:
                table.last_summary += " — " + "; ".join(winner_notes[:4])

            if is_recently_active and msg is not None:
                reveal_block = f"**KẾT QUẢ PHIÊN #{table.round_no}:** {res_badge}"
                if winner_notes:
                    reveal_block += "\n" + "\n".join(f"• {w}" for w in winner_notes[:6])
                try:
                    res_emb = await self.build_table_embed(
                        table,
                        reveal_line=reveal_block,
                        status_banner=f"**PHIÊN #{table.round_no} ĐÃ HOÀN TẤT** • Chuẩn bị sang phiên mới...",
                    )
                    await msg.edit(embed=res_emb, view=TaiXiuTableView(self, table.guild_id, betting_open=False))
                except (disnake.Forbidden, disnake.HTTPException):
                    pass

            if pending_story_unlocks:
                announce_channel = getattr(msg, "channel", None) if msg is not None else None
                if announce_channel is None and table.channel_id and self.bot is not None:
                    get_channel = getattr(self.bot, "get_channel", None)
                    if callable(get_channel):
                        announce_channel = get_channel(table.channel_id)
                guild = (
                    self.bot.get_guild(table.guild_id)
                    if self.bot is not None and callable(getattr(self.bot, "get_guild", None))
                    else None
                )
                get_user = getattr(self.bot, "get_user", None) if self.bot is not None else None
                for uid, (display_name, unlocks) in pending_story_unlocks.items():
                    member_obj = (
                        guild.get_member(uid)
                        if guild is not None and callable(getattr(guild, "get_member", None))
                        else None
                    )
                    if member_obj is None and callable(get_user):
                        member_obj = get_user(uid)
                    if member_obj is None:
                        member_obj = SimpleNamespace(
                            id=uid,
                            display_name=display_name,
                            mention=f"<@{uid}>",
                            display_avatar=SimpleNamespace(url=None),
                        )
                    await announce_story_unlocks(
                        self.bot,
                        announce_channel,
                        table.guild_id,
                        member_obj,
                        unlocks,
                        source="taixiu_pve",
                    )

            if is_recently_active and msg is not None:
                await asyncio.sleep(5.0)

            # Advance to next 24/7 round
            table.round_no += 1
            table.pvp_bets.clear()
            table.pve_bets.clear()
            table.phase = "betting"
            table.phase_end_ts = time.time() + self._round_seconds()

            if is_recently_active and msg is not None:
                try:
                    next_emb = await self.build_table_embed(table)
                    await msg.edit(embed=next_emb, view=TaiXiuTableView(self, table.guild_id, betting_open=True))
                except (disnake.Forbidden, disnake.HTTPException):
                    pass
        finally:
            table.rolling_lock = False

    @tasks.loop(seconds=1)
    async def round_ticker(self):
        now = time.time()
        for guild in self.bot.guilds:
            table = self.tables.get(guild.id)
            if table is None or table.rolling_lock:
                continue
            remaining = table.phase_end_ts - now
            if table.phase == "betting" and remaining <= 5.0:
                if table.pvp_bets or table.pve_bets:
                    table.phase = "locked"
                    msg = await self._fetch_table_message(table)
                    if msg is not None:
                        try:
                            emb = await self.build_table_embed(table)
                            await msg.edit(embed=emb, view=TaiXiuTableView(self, guild.id, betting_open=False))
                        except (disnake.Forbidden, disnake.HTTPException):
                            pass
            if remaining <= 0:
                asyncio.create_task(self._settle_and_advance_round(table))

    @round_ticker.before_loop
    async def before_round_ticker(self):
        await self.bot.wait_until_ready()

    @commands.slash_command(name="taixiu", description="Mở sảnh Tài Xỉu 24/7 (chung PvP Cân Cửa & PvE Nhà Cái + Soi Cầu)")
    async def taixiu(self, inter: disnake.ApplicationCommandInteraction):
        if inter.guild is None:
            await send_error(inter, "Lệnh chỉ hoạt động trong server.")
            return
        if not config.is_feature_enabled("economy", True) or not config.get_nested("CASINO_CONFIG.games.taixiu", True):
            await send_error(inter, "Tài Xỉu hiện đang tạm tắt trong cấu hình server.")
            return

        c_cfg = config.get_setting("CASINO_CONFIG", {}) or {}
        allowed = [int(x) for x in (c_cfg.get("allowed_channel_ids") or []) if x]
        if allowed and inter.channel and inter.channel.id not in allowed:
            await send_error(inter, "Casino chỉ được phép chơi tại: " + ", ".join(f"<#{cid}>" for cid in allowed[:5]))
            return

        table = self.get_table(inter.guild.id)
        old_msg = await self._fetch_table_message(table)
        if old_msg is not None:
            try:
                await old_msg.delete()
            except (disnake.Forbidden, disnake.HTTPException):
                pass

        table.last_activity_ts = time.time()
        embed = await self.build_table_embed(table)
        view = TaiXiuTableView(self, inter.guild.id, betting_open=(table.phase == "betting"))
        await inter.response.send_message(embed=embed, view=view)
        new_msg = await inter.original_message()
        table.channel_id = inter.channel.id
        table.message_id = new_msg.id

    async def _run_cau(self, inter: disnake.ApplicationCommandInteraction):
        if inter.guild is None:
            await send_error(inter, "Lệnh chỉ hoạt động trong server.")
            return
        embed = await self.build_cau_embed(inter.guild.id, inter.author)
        await inter.response.send_message(embed=embed)

    @commands.slash_command(name="taixiu_cau", description="Xem bảng Soi Cầu, chuỗi bệt & thống kê 100 phiên Tài Xỉu 24/7")
    async def taixiu_cau(self, inter: disnake.ApplicationCommandInteraction):
        await self._run_cau(inter)

    @commands.slash_command(name="cau", description="Alias của /taixiu_cau — Xem Soi Cầu Tài Xỉu")
    async def cau(self, inter: disnake.ApplicationCommandInteraction):
        await self._run_cau(inter)


def setup(bot: commands.Bot):
    bot.add_cog(TaiXiuLive(bot))
