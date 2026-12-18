"""Co-op Beyonder Boss Raid minigame (/boss lobby|solo|status|codex|config).

Implements 1-3 player simultaneous We-Go turn-based raids integrated with the 7 Beyonder
Pathways, Spiritual Level Sync, Telegraph counter-play, Dual-Mode zero-RAM Discord
attachments, atomic SQLite persistence, and post-restart raid recovery.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
import time
from typing import Any

import disnake
from disnake.ext import commands, tasks

import config
from utils.audit_logger import emit_log
from utils.boss_data import (
    BOSS_DEFS,
    BOSS_ORDER,
    BossDef,
    get_boss_def,
    get_unlocked_passives,
)
from utils.combat_engine import (
    ACTION_ATTACK,
    ACTION_DEFEND,
    ACTION_DODGE,
    CombatPlayer,
    RaidCombatState,
    create_raid_state,
    resolve_round,
)
from utils.economy_db import (
    EconomyError,
    InsufficientFundsError,
    fmt_coins,
    get_economy_db,
)
from utils.pathway_data import get_pathway_def, get_sequence_info
from utils.ui import (
    Theme,
    info_embed,
    make_embed,
    send_error,
    success_embed,
    truncate,
    warning_embed,
)

REPO_ROOT = Path(__file__).resolve().parents[2]

BOSS_CHOICES: dict[str, str] = {
    f"{BOSS_DEFS[bid].name} (DS {BOSS_DEFS[bid].min_recommended_seq}-{BOSS_DEFS[bid].max_recommended_seq})": bid
    for bid in BOSS_ORDER
}

BOSS_CONFIG_KEYS: dict[str, str] = {
    "daily_ticket_limit": "BOSS_CONFIG.daily_ticket_limit",
    "lobby_timeout_sec": "BOSS_CONFIG.lobby_timeout_sec",
    "create_cooldown_sec": "BOSS_CONFIG.create_cooldown_sec",
    "round_seconds": "BOSS_CONFIG.round_seconds",
    "afk_short_seconds": "BOSS_CONFIG.afk_short_seconds",
    "max_rounds": "BOSS_CONFIG.max_rounds",
    "enrage_start_round": "BOSS_CONFIG.enrage_start_round",
    "fee_boss_1": "BOSS_CONFIG.fee_boss_1",
    "fee_boss_2": "BOSS_CONFIG.fee_boss_2",
    "fee_boss_3": "BOSS_CONFIG.fee_boss_3",
    "loss_refund_pct": "BOSS_CONFIG.loss_refund_pct",
    "digestion_reward_min": "BOSS_CONFIG.digestion_reward_min",
    "digestion_reward_max": "BOSS_CONFIG.digestion_reward_max",
    "material_drop_chance": "BOSS_CONFIG.material_drop_chance",
    "material_pity_wins": "BOSS_CONFIG.material_pity_wins",
    "max_ritual_seals": "BOSS_CONFIG.max_ritual_seals",
    "seal_bonus_pct": "BOSS_CONFIG.seal_bonus_pct",
    "min_contribution_pct": "BOSS_CONFIG.min_contribution_pct",
    "hp_scale_2p": "BOSS_CONFIG.hp_scale_2p",
    "hp_scale_3p": "BOSS_CONFIG.hp_scale_3p",
    "atk_scale_2p": "BOSS_CONFIG.atk_scale_2p",
    "atk_scale_3p": "BOSS_CONFIG.atk_scale_3p",
    "boss_1_enabled": "BOSS_CONFIG.boss_1_enabled",
    "boss_2_enabled": "BOSS_CONFIG.boss_2_enabled",
    "boss_3_enabled": "BOSS_CONFIG.boss_3_enabled",
}

ACTION_LABELS: dict[str, str] = {
    ACTION_ATTACK: "Tấn Công",
    ACTION_DEFEND: "Phòng Thủ",
    ACTION_DODGE: "Né Tránh",
}

DECREE_LABELS: dict[str, str] = {
    "no_force": "Sắc Lệnh: Cấm Bạo Lực (-40% Tấn Công, x2 Phản Kích Né)",
    "no_hide": "Sắc Lệnh: Cấm Lẩn Trốn (Trần Né 20%, Phòng Thủ +2 Trữ Lực)",
}


async def _autocomplete_boss_setting(
    inter: disnake.ApplicationCommandInteraction,
    user_input: str,
) -> list[str]:
    q = (user_input or "").strip().lower()
    return [k for k in BOSS_CONFIG_KEYS if q in k.lower()][:25]


def _ascii_bar(current: int, maximum: int, width: int = 12, fill: str = "█", empty: str = "░") -> str:
    if maximum <= 0:
        return empty * width
    ratio = max(0.0, min(1.0, float(current) / float(maximum)))
    filled = int(round(ratio * width))
    if current > 0 and filled == 0:
        filled = 1
    return fill * filled + empty * (width - filled)


def _combat_embed_color(state: RaidCombatState, boss: BossDef) -> int:
    if state.vulnerable_rounds > 0:
        return 0x2ECC71
    if state.intent.key in ("charge", "cataclysm") or state.round_no >= state.enrage_start_round:
        return 0xE74C3C
    idx = max(0, min(len(boss.phase_colors) - 1, state.phase - 1))
    return boss.phase_colors[idx]


@dataclass
class RaidRuntimeSession:
    raid_id: int
    guild_id: int
    channel_id: int
    host_id: int
    boss_id: str
    status: str  # "lobby" | "active" | "closed"
    fee_per_player: int
    participant_ids: list[int]
    participant_names: dict[int, str] = field(default_factory=dict)
    participant_profiles: dict[int, dict[str, Any]] = field(default_factory=dict)
    message_id: int | None = None
    state: RaidCombatState | None = None
    actions: dict[int, str] = field(default_factory=dict)
    retreat_votes: set[int] = field(default_factory=set)
    deadline_ts: float = 0.0
    shortened_afk: bool = False
    dirty_ui: bool = False
    last_ui_edit_ts: float = 0.0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class BossLobbyView(disnake.ui.View):
    """Persistent recruitment lobby buttons (Tham Gia, Rời Sảnh, Bắt Đầu Ngay, Hủy Sảnh)."""

    def __init__(self, cog: BossRaidCommands, *, disabled: bool = False):
        super().__init__(timeout=None)
        self.cog = cog
        if disabled:
            for item in self.children:
                item.disabled = True

    @disnake.ui.button(label="Tham Gia", style=disnake.ButtonStyle.success, custom_id="boss_lobby:join")
    async def join_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        await self.cog.handle_lobby_join(interaction)

    @disnake.ui.button(label="Rời Sảnh", style=disnake.ButtonStyle.secondary, custom_id="boss_lobby:leave")
    async def leave_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        await self.cog.handle_lobby_leave(interaction)

    @disnake.ui.button(label="Bắt Đầu Ngay", style=disnake.ButtonStyle.primary, custom_id="boss_lobby:start")
    async def start_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        await self.cog.handle_lobby_start(interaction)

    @disnake.ui.button(label="Hủy Sảnh", style=disnake.ButtonStyle.danger, custom_id="boss_lobby:cancel")
    async def cancel_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        await self.cog.handle_lobby_cancel(interaction)


class BossCombatView(disnake.ui.View):
    """Persistent We-Go combat action buttons (Tấn Công, Phòng Thủ, Né Tránh, Rút Lui)."""

    def __init__(self, cog: BossRaidCommands, *, disabled: bool = False):
        super().__init__(timeout=None)
        self.cog = cog
        if disabled:
            for item in self.children:
                item.disabled = True

    @disnake.ui.button(label="Tấn Công", style=disnake.ButtonStyle.danger, custom_id="boss_act:atk")
    async def atk_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        await self.cog.handle_combat_action(interaction, ACTION_ATTACK)

    @disnake.ui.button(label="Phòng Thủ", style=disnake.ButtonStyle.primary, custom_id="boss_act:def")
    async def def_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        await self.cog.handle_combat_action(interaction, ACTION_DEFEND)

    @disnake.ui.button(label="Né Tránh", style=disnake.ButtonStyle.success, custom_id="boss_act:dodge")
    async def dodge_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        await self.cog.handle_combat_action(interaction, ACTION_DODGE)

    @disnake.ui.button(label="Rút Lui", style=disnake.ButtonStyle.secondary, custom_id="boss_act:retreat")
    async def retreat_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        await self.cog.handle_combat_retreat(interaction)


class BossRaidCommands(commands.Cog):
    """1-3 player simultaneous turn-based Beyonder Boss Raid system (/boss)."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.db = get_economy_db()
        self._sessions: dict[int, RaidRuntimeSession] = {}
        self._msg_to_raid: dict[int, int] = {}
        self._recovered = False
        self._views_registered = False
        try:
            asyncio.get_running_loop()
            self._raid_ticker.start()
        except RuntimeError:
            pass

    async def cog_load(self) -> None:
        if not self._raid_ticker.is_running():
            self._raid_ticker.start()

    def cog_unload(self) -> None:
        if self._raid_ticker.is_running():
            self._raid_ticker.cancel()

    @staticmethod
    def _boss_cfg() -> dict[str, Any]:
        return dict(config.get_setting("BOSS_CONFIG", {}) or {})

    @staticmethod
    def _make_boss_file(boss: BossDef) -> disnake.File | None:
        path = boss.image_path if isinstance(boss.image_path, Path) else (REPO_ROOT / str(boss.image_path))
        if path.is_file():
            return disnake.File(str(path), filename=boss.image_filename)
        return None

    def _register_session(self, session: RaidRuntimeSession) -> None:
        self._sessions[session.raid_id] = session
        if session.message_id:
            self._msg_to_raid[int(session.message_id)] = session.raid_id

    def _unregister_session(self, raid_id: int) -> None:
        sess = self._sessions.pop(raid_id, None)
        if sess and sess.message_id:
            self._msg_to_raid.pop(int(sess.message_id), None)

    def _resolve_display_name(self, guild_id: int, user_id: int, fallback: str | None = None) -> str:
        guild = self.bot.get_guild(int(guild_id)) if hasattr(self.bot, "get_guild") else None
        if guild is not None:
            member = guild.get_member(int(user_id))
            if member is not None:
                return member.display_name
        return fallback or f"Phi Phàm #{str(user_id)[-4:]}"

    def get_session_for_interaction(self, interaction: disnake.MessageInteraction) -> RaidRuntimeSession | None:
        msg_id = getattr(getattr(interaction, "message", None), "id", None)
        if msg_id is not None:
            rid = self._msg_to_raid.get(int(msg_id))
            if rid is not None and rid in self._sessions:
                return self._sessions[rid]
        ch_id = getattr(getattr(interaction, "channel", None), "id", None)
        if ch_id is not None:
            for sess in self._sessions.values():
                if sess.channel_id == int(ch_id) and sess.status in ("lobby", "active"):
                    return sess
        return None

    async def _ensure_enabled(self, inter: disnake.ApplicationCommandInteraction) -> bool:
        if inter.guild is None:
            await send_error(inter, "Lệnh này chỉ sử dụng trong server.")
            return False
        if not config.is_feature_enabled("economy", True):
            await send_error(inter, "Hệ thống Economy hiện đang tắt trên server này.")
            return False
        if not config.is_feature_enabled("boss_raid", True):
            await send_error(inter, "Tính năng Đánh Boss Phi Phàm (`/boss`) hiện đang tạm tắt trên server này.")
            return False
        ch_err = config.check_economy_channel_access(getattr(inter, "channel", None))
        if ch_err:
            await send_error(inter, ch_err, title="Kênh bị giới hạn lệnh Economy")
            return False
        return True

    def _check_boss_unlocked(self, boss: BossDef, cfg: dict[str, Any]) -> str | None:
        if not bool(cfg.get(boss.enable_config_key, True)):
            return f"Boss **{boss.name}** hiện đang tạm đóng bởi Admin."
        return None

    def _boss_fee(self, boss: BossDef, cfg: dict[str, Any]) -> int:
        return max(0, int(cfg.get(boss.fee_config_key, boss.default_fee)))

    # ------------------------------------------------------------------
    # Embed Builders (Lobby / Active Combat / Final Result / Codex)
    # ------------------------------------------------------------------
    def build_lobby_embed(self, session: RaidRuntimeSession, boss: BossDef) -> disnake.Embed:
        cfg = self._boss_cfg()
        refund_pct = int(cfg.get("loss_refund_pct", 50))
        lines: list[str] = []
        for idx, uid in enumerate(session.participant_ids, start=1):
            name = session.participant_names.get(uid) or self._resolve_display_name(session.guild_id, uid)
            prof = session.participant_profiles.get(uid) or {}
            s_info = prof.get("seq_info") or get_sequence_info(prof.get("pathway_id"), prof.get("sequence_num"))
            pdef = get_pathway_def(s_info.get("pathway_id"))
            p_name = pdef.name if pdef else "Chưa rõ"
            host_tag = " `[Chủ phòng]`" if uid == session.host_id else ""
            lines.append(f"`{idx}.` **{name}**{host_tag} — {s_info['sequence_label']} (*{p_name}*)")

        while len(lines) < 3:
            lines.append(f"`{len(lines) + 1}.` *(Trống — bấm Tham Gia)*")

        embed = make_embed(
            title=f"Sảnh Khiêu Chiến — {boss.name}",
            description=(
                f"*{boss.subtitle}*\n"
                f"{boss.lore}\n\n"
                f"- **Bậc khuyến nghị:** Danh Sách {boss.min_recommended_seq} -> Danh Sách {boss.max_recommended_seq} "
                f"*(Đồng bộ Linh Tính vào khung DS {boss.min_recommended_seq}–{boss.max_recommended_seq})*\n"
                f"- **Lệ phí nghi thức:** **{fmt_coins(session.fee_per_player)}** / người "
                f"*(Thua/Rút lui hoàn `{refund_pct}%` & không mất vé ngày)*\n"
                f"- **Tự đóng sảnh:** <t:{int(session.deadline_ts)}:R>"
            ),
            color=Theme.WARNING,
        )
        embed.add_field(
            name=f"Đội hình ({len(session.participant_ids)}/3)",
            value="\n".join(lines),
            inline=False,
        )
        embed.set_image(url=f"attachment://{boss.image_filename}")
        return embed

    def build_combat_embed(self, session: RaidRuntimeSession, boss: BossDef) -> disnake.Embed:
        state = session.state
        assert state is not None
        hp_pct = max(0, int(round(state.boss_hp * 100.0 / max(1, state.boss_max_hp))))
        hp_bar = _ascii_bar(state.boss_hp, state.boss_max_hp, width=14)
        intent = state.intent

        if state.vulnerable_rounds > 0:
            tough_line = "**Định Lực:** `[SUY YẾU — SÁT THƯƠNG NHẬN +40%]`"
        else:
            t_bar = _ascii_bar(state.toughness, state.max_toughness, width=8, fill="■", empty="□")
            seal_txt = (
                f" • **Ấn Nghi Thức:** `{intent.seals_left}/{intent.seals_max}`"
                if intent.key == "charge" and intent.seals_max > 0
                else ""
            )
            def_zero_txt = " • `[SẬP GIÁP DEF=0]`" if state.boss_def_zero_rounds > 0 else ""
            tough_line = f"**Định Lực:** `{t_bar}` `{state.toughness}/{state.max_toughness}`{seal_txt}{def_zero_txt}"

        if intent.key in ("sweep", "cataclysm", "haunt_thorns"):
            target_txt = "Toàn đội"
        elif intent.key == "charge":
            target_txt = "Tụ lực đại chiêu"
        elif intent.target_uid is not None:
            target_txt = session.participant_names.get(intent.target_uid) or self._resolve_display_name(
                session.guild_id,
                intent.target_uid,
            )
        else:
            target_txt = "Đơn mục tiêu (+Dư chấn)"

        decree_line = f"\n**Quy Tắc:** `{DECREE_LABELS[state.decree]}`" if state.decree in DECREE_LABELS else ""
        enrage_warn = " • `[CUỒNG NỘ]`" if state.round_no >= state.enrage_start_round else ""
        short_warn = " *(Rút ngắn AFK)*" if session.shortened_afk else ""
        alive_players = state.active_players()
        retreat_alive = [p.user_id for p in alive_players]
        retreat_note = (
            f" • Rút lui: `{len(session.retreat_votes.intersection(retreat_alive))}/{len(retreat_alive)}`"
            if session.retreat_votes and len(retreat_alive) > 1
            else ""
        )

        desc = (
            f"**Sinh Lực:** `{hp_bar}` **{state.boss_hp:,}/{state.boss_max_hp:,}** (`{hp_pct}%`)\n"
            f"{tough_line}{decree_line}\n"
            f"**Dự Báo:** `{intent.tag}` **{intent.name}** -> **{target_txt}**\n"
            f"*{intent.description}*\n"
            f"**Chốt lượt:** <t:{int(session.deadline_ts)}:R>{short_warn}{retreat_note}"
        )

        embed = make_embed(
            title=f"{boss.name} — Vòng {state.round_no}/{state.max_rounds} (Pha {state.phase}){enrage_warn}",
            description=desc,
            color=_combat_embed_color(state, boss),
        )
        embed.set_thumbnail(url=f"attachment://{boss.image_filename}")

        party_lines: list[str] = []
        for p in state.players:
            locked = p.user_id in session.actions or not p.alive
            mark = "[OK]" if locked else "[..]"
            sync_tag = f"DS {p.true_seq}->DS {state.sync_seq}" if state.sync_seq != p.true_seq else f"DS {p.true_seq}"
            pdef = get_pathway_def(p.pathway_id)
            p_short = (
                pdef.name.replace("Con Đường ", "").replace("con đường ", "").replace("con duong ", "")[:18]
                if pdef
                else p.pathway_id
            )
            p_bar = _ascii_bar(p.hp, p.max_hp, width=8)
            shield_txt = f" `+{p.shield} Giáp`" if p.shield > 0 else ""

            badges: list[str] = []
            if p.coma:
                badges.append("Hôn Mê")
            elif not p.alive:
                badges.append("Ngất")
            else:
                if p.stunned:
                    badges.append("Choáng — bấm Phòng Thủ để hóa giải")
                if p.tru_luc > 0:
                    badges.append(f"Trữ Lực x{p.tru_luc}")
                if p.consecutive_dodges > 0:
                    badges.append(f"Mỏi Né x{p.consecutive_dodges}")
                if p.figurines > 0:
                    badges.append(f"Hình Nhân x{p.figurines}")
                if p.crumbs > 0:
                    badges.append(f"Cơm x{p.crumbs}")
                if p.soul_trauma_rounds > 0:
                    badges.append(f"Tổn Thương {p.soul_trauma_rounds}v")
            badge_txt = f" • *({', '.join(badges)})*" if badges else ""
            party_lines.append(
                f"`{mark}` **{p.name}** (`{sync_tag}` • {p_short})\n"
                f"`{p_bar}` **{p.hp}/{p.max_hp}**{shield_txt}{badge_txt}"
            )

        embed.add_field(
            name=f"Đội Hình Phi Phàm ({len(alive_players)}/{len(state.players)})",
            value=truncate("\n".join(party_lines), 950),
            inline=False,
        )

        if state.last_round_logs:
            log_txt = "\n".join(f"- {line}" for line in state.last_round_logs[-5:])
            embed.add_field(
                name="Diễn Biến Vòng Trước",
                value=truncate(log_txt, 460),
                inline=False,
            )

        return embed

    def build_result_embed(
        self,
        session: RaidRuntimeSession,
        boss: BossDef,
        settlement: dict[str, Any],
    ) -> disnake.Embed:
        state = session.state
        assert state is not None
        won = bool(settlement.get("won"))
        status = str(settlement.get("status", "lost"))
        contribs = state.contribution_percentages()
        p_results = settlement.get("player_results") or {}
        cfg = self._boss_cfg()
        daily_lim = max(1, int(cfg.get("daily_ticket_limit", 3)))
        pity_cap = max(1, int(cfg.get("material_pity_wins", 3)))

        if won:
            title = f"Chiến Thắng — Đã Thanh Trừng {boss.name}"
            color = Theme.SUCCESS
            lead = (
                f"Đội hình đã hạ gục **{boss.name}** ở **Vòng {state.round_no}**.\n"
                f"Lệ phí nghi thức **{fmt_coins(session.fee_per_player)}**/người đã hiến tế thành công để đổi lấy linh tính."
            )
        elif status == "retreated":
            title = f"Rút Lui An Toàn — {boss.name}"
            color = Theme.WARNING
            lead = (
                f"Đội hình đã chủ động rút lui khỏi nghi thức **{boss.name}**.\n"
                f"Hoàn lại **{fmt_coins(settlement.get('refund_each', 0))}**/người và **không tiêu hao vé thắng ngày**."
            )
        else:
            title = f"Thất Bại — {boss.name} Trỗi Dậy"
            color = Theme.DANGER
            lead = (
                f"Đội hình đã gục ngã trước **{boss.name}** (còn `{state.boss_hp:,}/{state.boss_max_hp:,}` HP).\n"
                f"Hoàn lại **{fmt_coins(settlement.get('refund_each', 0))}**/người và **không tiêu hao vé thắng ngày**."
            )

        embed = make_embed(title=title, description=lead, color=color)
        embed.set_image(url=f"attachment://{boss.image_filename}")

        if state.last_round_logs:
            embed.add_field(
                name="Khoảnh Khắc Cuối Trận",
                value=truncate("\n".join(f"- {line}" for line in state.last_round_logs[-5:]), 500),
                inline=False,
            )

        reward_lines: list[str] = []
        for p in state.players:
            uid_s = str(p.user_id)
            pr = p_results.get(uid_s) or {}
            c_pct = contribs.get(p.user_id, 0.0)
            if not won:
                reward_lines.append(
                    f"- **{p.name}** (`{c_pct:.1f}%` đóng góp): Hoàn **{fmt_coins(pr.get('refunded', 0))}** • Giữ nguyên vé ngày"
                )
                continue

            if pr.get("leech_blocked"):
                reward_lines.append(
                    f"- **{p.name}** (`{c_pct:.1f}%` đóng góp): *Đóng góp dưới ngưỡng `{cfg.get('min_contribution_pct', 15)}%` — không nhận thưởng (trừ 1 vé ngày)*"
                )
                continue

            parts: list[str] = []
            if pr.get("digestion_added", 0) > 0:
                parts.append(f"`+{pr['digestion_added']}%` Tiêu hóa (`{pr['digestion_after']}%`)")
            if pr.get("dropped_material"):
                pdef = get_pathway_def(pr.get("pathway_id") or p.pathway_id)
                c_name = pdef.characteristic_name if pdef else "Đặc Tính Phi Phàm"
                pity_tag = " *(Bảo hiểm)*" if pr.get("hit_pity") else ""
                parts.append(f"`+1` **{c_name}**{pity_tag}")
            elif pr.get("rank_capped"):
                parts.append("*(Khóa Đặc Tính: vượt >1 bậc Danh Sách)*")
            else:
                parts.append(f"Bảo hiểm Đặc Tính `{pr.get('win_pity_after', 0)}/{pity_cap}`")
            if pr.get("seal_added", 0) > 0:
                parts.append(f"`+1` Ấn Hộ Tâm (`{pr['seals_after']}`)")
            if pr.get("exp_added", 0) > 0:
                parts.append(f"`+{pr['exp_added']}` Tu Vi")
            parts.append(f"Vé ngày `{pr.get('tickets_used', 1)}/{daily_lim}`")
            reward_lines.append(f"- **{p.name}** (`{c_pct:.1f}%`): " + " • ".join(parts))

        embed.add_field(
            name="Tổng Kết & Phần Thưởng",
            value=truncate("\n".join(reward_lines), 950),
            inline=False,
        )
        return embed

    # ------------------------------------------------------------------
    # Message Edit Helpers & Combat Lifecycle
    # ------------------------------------------------------------------
    async def _edit_session_message(
        self,
        session: RaidRuntimeSession,
        *,
        embed: disnake.Embed,
        view: disnake.ui.View | None,
    ) -> None:
        if not session.message_id:
            return
        try:
            channel = None
            if hasattr(self.bot, "get_channel"):
                channel = self.bot.get_channel(int(session.channel_id))
            if channel is None and hasattr(self.bot, "get_partial_messageable"):
                channel = self.bot.get_partial_messageable(int(session.channel_id))
            if channel is not None and hasattr(channel, "get_partial_message"):
                msg = channel.get_partial_message(int(session.message_id))
                await msg.edit(embed=embed, view=view)
        except Exception:
            pass

    def _build_combat_state_for_session(self, session: RaidRuntimeSession) -> RaidCombatState:
        cfg = self._boss_cfg()
        players_payload: list[dict[str, Any]] = []
        for uid in session.participant_ids:
            prof = session.participant_profiles.get(uid) or {}
            seq = int(prof["sequence_num"]) if prof.get("sequence_num") is not None else 9
            s_info = prof.get("seq_info") or get_sequence_info(prof.get("pathway_id"), seq)
            players_payload.append(
                {
                    "user_id": uid,
                    "name": session.participant_names.get(uid)
                    or self._resolve_display_name(session.guild_id, uid),
                    "pathway_id": prof.get("pathway_id") or "fool",
                    "sequence_num": seq,
                    "seq_name": s_info.get("sequence_name", f"DS {seq}"),
                }
            )
        host_prof = session.participant_profiles.get(session.host_id) or {}
        host_seq = int(host_prof["sequence_num"]) if host_prof.get("sequence_num") is not None else None
        return create_raid_state(
            session.boss_id,
            players_payload,
            host_seq=host_seq,
            hp_scale_2p=float(cfg.get("hp_scale_2p", 2.05)),
            hp_scale_3p=float(cfg.get("hp_scale_3p", 3.35)),
            atk_scale_2p=float(cfg.get("atk_scale_2p", 1.12)),
            atk_scale_3p=float(cfg.get("atk_scale_3p", 1.22)),
            max_rounds=int(cfg.get("max_rounds", 18)),
            enrage_start_round=int(cfg.get("enrage_start_round", 16)),
        )

    @staticmethod
    def _eligible_voters(state: RaidCombatState) -> list[CombatPlayer]:
        return state.active_players()

    async def _resolve_and_advance_locked(
        self,
        session: RaidRuntimeSession,
        *,
        interaction: disnake.MessageInteraction | None = None,
    ) -> None:
        if session.status != "active" or session.state is None:
            return
        boss = get_boss_def(session.boss_id)
        if boss is None:
            return

        cfg = self._boss_cfg()
        resolve_round(session.state, dict(session.actions))
        session.actions.clear()
        session.retreat_votes.clear()
        session.shortened_afk = False
        session.dirty_ui = False

        if session.state.status in ("won", "lost"):
            await self._settle_and_close_locked(
                session,
                boss,
                won=(session.state.status == "won"),
                retreated=False,
                interaction=interaction,
            )
            return

        now = time.time()
        eligible = self._eligible_voters(session.state)
        round_sec = float(cfg.get("round_seconds", 25))
        short_sec = float(cfg.get("afk_short_seconds", 8))
        if eligible and all(p.afk_streak >= 2 for p in eligible):
            session.deadline_ts = now + short_sec
            session.shortened_afk = True
        else:
            session.deadline_ts = now + round_sec

        await asyncio.to_thread(
            self.db.save_boss_raid_state,
            session.raid_id,
            session.state.to_dict(),
            session.actions,
            session.deadline_ts,
        )
        embed = self.build_combat_embed(session, boss)
        view = BossCombatView(self)
        session.last_ui_edit_ts = now
        if interaction is not None and not interaction.response.is_done():
            await interaction.response.edit_message(embed=embed, view=view)
        else:
            await self._edit_session_message(session, embed=embed, view=view)

    async def _settle_and_close_locked(
        self,
        session: RaidRuntimeSession,
        boss: BossDef,
        *,
        won: bool,
        retreated: bool,
        interaction: disnake.MessageInteraction | None = None,
    ) -> None:
        if session.status == "closed" or session.state is None:
            return
        session.status = "closed"
        cfg = self._boss_cfg()
        contribs = session.state.contribution_percentages()
        settlement = await asyncio.to_thread(
            self.db.settle_boss_raid,
            session.guild_id,
            session.raid_id,
            won=won,
            retreated=retreated,
            contributions=contribs,
            loss_refund_pct=int(cfg.get("loss_refund_pct", 50)),
            min_contribution_pct=int(cfg.get("min_contribution_pct", 15)),
            digestion_min=int(cfg.get("digestion_reward_min", 20)),
            digestion_max=int(cfg.get("digestion_reward_max", 30)),
            material_chance=float(cfg.get("material_drop_chance", 0.60)),
            material_pity_wins=int(cfg.get("material_pity_wins", 3)),
            max_ritual_seals=int(cfg.get("max_ritual_seals", 3)),
            exp_reward=boss.exp_reward,
            boss_entry_seq=boss.min_recommended_seq,
            cult_enabled=config.is_feature_enabled("economy", True),
        )
        self._unregister_session(session.raid_id)
        embed = self.build_result_embed(session, boss, settlement)
        disabled_view = BossCombatView(self, disabled=True)
        if interaction is not None and not interaction.response.is_done():
            await interaction.response.edit_message(embed=embed, view=disabled_view)
        else:
            await self._edit_session_message(session, embed=embed, view=disabled_view)

    # ------------------------------------------------------------------
    # Background 1s Raid Ticker & Crash Recovery
    # ------------------------------------------------------------------
    @commands.Cog.listener()
    async def on_ready(self) -> None:
        if not self._views_registered:
            try:
                self.bot.add_view(BossLobbyView(self))
                self.bot.add_view(BossCombatView(self))
                self._views_registered = True
            except Exception:
                pass
        if not self._recovered:
            self._recovered = True
            await self._recover_persisted_raids()

    async def _recover_persisted_raids(self) -> None:
        cfg = self._boss_cfg()
        extend_sec = max(25, int(cfg.get("round_seconds", 25)) + 10)
        recovery = await asyncio.to_thread(
            self.db.recover_raids_after_restart,
            time.time(),
            max_downtime_sec=300,
            extend_sec=extend_sec,
        )

        for ref in recovery.get("refunded", []):
            boss = get_boss_def(ref.get("boss_id"))
            b_name = boss.name if boss else str(ref.get("boss_id"))
            msg_id = ref.get("message_id")
            if msg_id:
                dummy = RaidRuntimeSession(
                    raid_id=int(ref["raid_id"]),
                    guild_id=int(ref["guild_id"]),
                    channel_id=int(ref["channel_id"]),
                    host_id=0,
                    boss_id=str(ref["boss_id"]),
                    status="closed",
                    fee_per_player=int(ref["refunded_each"]),
                    participant_ids=[int(u) for u in ref["participant_ids"]],
                    message_id=int(msg_id),
                )
                embed = warning_embed(
                    f"Phiên Boss đã hoàn phí — {b_name}",
                    (
                        "Bot vừa khởi động lại khi phiên đang tạm gián đoạn.\n"
                        f"Đã tự động hoàn **100%** lệ phí (**{fmt_coins(ref['refunded_each'])}**/người) và **không trừ vé ngày**."
                    ),
                )
                is_lobby = ref.get("status_before") == "lobby"
                view = BossLobbyView(self, disabled=True) if is_lobby else BossCombatView(self, disabled=True)
                await self._edit_session_message(dummy, embed=embed, view=view)

        for row in recovery.get("resumed", []):
            state_raw = row.get("state")
            boss = get_boss_def(row.get("boss_id"))
            if not state_raw or boss is None:
                continue
            state = RaidCombatState.from_dict(state_raw)
            pids = [int(u) for u in row["participant_ids"]]
            names = {p.user_id: p.name for p in state.players}
            actions = {int(k): str(v) for k, v in (row.get("actions") or {}).items()}
            sess = RaidRuntimeSession(
                raid_id=int(row["raid_id"]),
                guild_id=int(row["guild_id"]),
                channel_id=int(row["channel_id"]),
                host_id=int(row["host_id"]),
                boss_id=boss.id,
                status="active",
                fee_per_player=int(row["fee_per_player"]),
                participant_ids=pids,
                participant_names=names,
                message_id=int(row["message_id"]) if row.get("message_id") else None,
                state=state,
                actions=actions,
                deadline_ts=float(row["deadline_ts"]),
                dirty_ui=True,
            )
            self._register_session(sess)

    @tasks.loop(seconds=1.0)
    async def _raid_ticker(self) -> None:
        if not self._sessions:
            return
        now = time.time()
        for session in list(self._sessions.values()):
            if session.lock.locked():
                continue
            async with session.lock:
                if session.raid_id not in self._sessions or session.status == "closed":
                    continue
                boss = get_boss_def(session.boss_id)
                if boss is None:
                    self._unregister_session(session.raid_id)
                    continue

                if session.status == "lobby":
                    if now >= session.deadline_ts:
                        session.status = "closed"
                        res = await asyncio.to_thread(
                            self.db.cancel_boss_raid,
                            session.guild_id,
                            session.raid_id,
                            status_after="expired",
                            reason="lobby_timeout",
                        )
                        self._unregister_session(session.raid_id)
                        embed = warning_embed(
                            f"Sảnh Khiêu Chiến Đã Đóng — {boss.name}",
                            (
                                "Hết thời gian chờ tập hợp đội hình.\n"
                                f"Đã hoàn lại **100%** lệ phí (**{fmt_coins(res.get('refunded_each', session.fee_per_player))}**/người)."
                            ),
                        )
                        await self._edit_session_message(session, embed=embed, view=BossLobbyView(self, disabled=True))
                    continue

                if session.status == "active" and session.state is not None:
                    if now >= session.deadline_ts:
                        await self._resolve_and_advance_locked(session)
                    elif session.dirty_ui and (now - session.last_ui_edit_ts) >= 1.5:
                        session.dirty_ui = False
                        session.last_ui_edit_ts = now
                        embed = self.build_combat_embed(session, boss)
                        await self._edit_session_message(session, embed=embed, view=BossCombatView(self))

    @_raid_ticker.before_loop
    async def _before_raid_ticker(self) -> None:
        await self.bot.wait_until_ready()

    # ------------------------------------------------------------------
    # Button Interaction Handlers (Lobby & Active Combat)
    # ------------------------------------------------------------------
    async def handle_lobby_join(self, interaction: disnake.MessageInteraction) -> None:
        session = self.get_session_for_interaction(interaction)
        if session is None or session.status != "lobby":
            await interaction.response.send_message("Sảnh Boss này không còn mở.", ephemeral=True)
            return
        boss = get_boss_def(session.boss_id)
        if boss is None:
            return

        cfg = self._boss_cfg()
        daily_lim = int(cfg.get("daily_ticket_limit", 3))
        async with session.lock:
            if session.status != "lobby":
                await interaction.response.send_message("Trận chiến đã bắt đầu hoặc sảnh đã đóng.", ephemeral=True)
                return
            try:
                res = await asyncio.to_thread(
                    self.db.join_boss_raid_lobby,
                    session.guild_id,
                    session.raid_id,
                    interaction.author.id,
                    daily_limit=daily_lim,
                )
            except InsufficientFundsError as exc:
                await interaction.response.send_message(
                    embed=warning_embed(
                        "Không đủ tiền mặt",
                        f"Cần **{fmt_coins(exc.required)}** trong ví để tham gia nghi thức (hiện có **{fmt_coins(exc.balance)}**).",
                    ),
                    ephemeral=True,
                )
                return
            except EconomyError as exc:
                await interaction.response.send_message(embed=warning_embed("Không thể vào sảnh", str(exc)), ephemeral=True)
                return

            uid = int(interaction.author.id)
            session.participant_ids = [int(x) for x in res["raid"]["participant_ids"]]
            session.participant_names[uid] = interaction.author.display_name
            session.participant_profiles[uid] = res["member_profile"]
            embed = self.build_lobby_embed(session, boss)
            await interaction.response.edit_message(embed=embed, view=BossLobbyView(self))

    async def handle_lobby_leave(self, interaction: disnake.MessageInteraction) -> None:
        session = self.get_session_for_interaction(interaction)
        if session is None or session.status != "lobby":
            await interaction.response.send_message("Sảnh Boss này không còn ở trạng thái chờ.", ephemeral=True)
            return
        boss = get_boss_def(session.boss_id)
        if boss is None:
            return

        async with session.lock:
            if session.status != "lobby":
                await interaction.response.send_message("Trận chiến đã bắt đầu hoặc sảnh đã đóng.", ephemeral=True)
                return
            try:
                res = await asyncio.to_thread(
                    self.db.leave_boss_raid_lobby,
                    session.guild_id,
                    session.raid_id,
                    interaction.author.id,
                )
            except EconomyError as exc:
                await interaction.response.send_message(embed=warning_embed("Không thể rời sảnh", str(exc)), ephemeral=True)
                return

            uid = int(interaction.author.id)
            session.participant_ids = [int(x) for x in res["raid"]["participant_ids"]]
            session.participant_names.pop(uid, None)
            session.participant_profiles.pop(uid, None)
            embed = self.build_lobby_embed(session, boss)
            await interaction.response.edit_message(embed=embed, view=BossLobbyView(self))

    async def handle_lobby_start(self, interaction: disnake.MessageInteraction) -> None:
        session = self.get_session_for_interaction(interaction)
        if session is None or session.status != "lobby":
            await interaction.response.send_message("Sảnh Boss này không còn mở.", ephemeral=True)
            return
        if int(interaction.author.id) != session.host_id:
            await interaction.response.send_message("Chỉ **Chủ phòng** mới có thể bấm **Bắt Đầu Ngay**.", ephemeral=True)
            return
        boss = get_boss_def(session.boss_id)
        if boss is None:
            return

        cfg = self._boss_cfg()
        async with session.lock:
            if session.status != "lobby":
                await interaction.response.send_message("Sảnh này đã bắt đầu hoặc đã đóng.", ephemeral=True)
                return
            fresh_profiles = await asyncio.to_thread(
                self.db.get_raid_participant_profiles,
                session.guild_id,
                session.participant_ids,
            )
            for uid in session.participant_ids:
                session.participant_profiles[uid] = fresh_profiles.get(str(uid)) or session.participant_profiles.get(uid) or {}

            state = self._build_combat_state_for_session(session)
            deadline = time.time() + float(cfg.get("round_seconds", 25))
            try:
                await asyncio.to_thread(
                    self.db.activate_boss_raid,
                    session.guild_id,
                    session.raid_id,
                    state.to_dict(),
                    deadline,
                )
            except EconomyError as exc:
                await interaction.response.send_message(embed=warning_embed("Không thể bắt đầu", str(exc)), ephemeral=True)
                return

            session.state = state
            session.status = "active"
            session.deadline_ts = deadline
            session.actions.clear()
            session.retreat_votes.clear()
            session.last_ui_edit_ts = time.time()
            embed = self.build_combat_embed(session, boss)
            await interaction.response.edit_message(embed=embed, view=BossCombatView(self))

    async def handle_lobby_cancel(self, interaction: disnake.MessageInteraction) -> None:
        session = self.get_session_for_interaction(interaction)
        if session is None or session.status != "lobby":
            await interaction.response.send_message("Sảnh Boss này không còn mở.", ephemeral=True)
            return
        is_host = int(interaction.author.id) == session.host_id
        is_admin = bool(getattr(getattr(interaction.author, "guild_permissions", None), "manage_guild", False))
        if not (is_host or is_admin):
            await interaction.response.send_message("Chỉ **Chủ phòng** (hoặc Admin) mới có thể hủy sảnh.", ephemeral=True)
            return
        boss = get_boss_def(session.boss_id)
        b_name = boss.name if boss else session.boss_id

        async with session.lock:
            if session.status != "lobby":
                await interaction.response.send_message("Trận chiến đã bắt đầu, không thể hủy sảnh chờ.", ephemeral=True)
                return
            session.status = "closed"
            res = await asyncio.to_thread(
                self.db.cancel_boss_raid,
                session.guild_id,
                session.raid_id,
                status_after="cancelled",
                reason="host_cancelled",
            )
            self._unregister_session(session.raid_id)
            embed = info_embed(
                f"Đã Giải Tán Sảnh — {b_name}",
                f"Đã hoàn lại **100%** lệ phí (**{fmt_coins(res.get('refunded_each', session.fee_per_player))}**/người) cho toàn đội.",
            )
            await interaction.response.edit_message(embed=embed, view=BossLobbyView(self, disabled=True))

    async def handle_combat_action(self, interaction: disnake.MessageInteraction, action: str) -> None:
        session = self.get_session_for_interaction(interaction)
        if session is None or session.status != "active" or session.state is None:
            await interaction.response.send_message("Trận đánh Boss này đã kết thúc.", ephemeral=True)
            return

        uid = int(interaction.author.id)
        async with session.lock:
            if session.status != "active" or session.state is None:
                await interaction.response.send_message("Trận đánh Boss này đã kết thúc.", ephemeral=True)
                return

            player = next((p for p in session.state.players if p.user_id == uid), None)
            if player is None:
                await interaction.response.send_message("Bạn không nằm trong đội hình của trận Boss này.", ephemeral=True)
                return
            if not player.alive:
                msg = (
                    "Nhân vật của bạn đã rơi vào **Hôn Mê Linh Thể** do AFK 3 vòng."
                    if player.coma
                    else "Nhân vật của bạn đã ngất — hãy cổ vũ đồng đội kết liễu Boss."
                )
                await interaction.response.send_message(msg, ephemeral=True)
                return

            session.actions[uid] = action
            eligible = self._eligible_voters(session.state)
            unsubmitted = [p for p in eligible if p.user_id not in session.actions]

            if not unsubmitted:
                await self._resolve_and_advance_locked(session, interaction=interaction)
                return

            cfg = self._boss_cfg()
            now = time.time()
            if not session.shortened_afk and all(p.afk_streak >= 2 for p in unsubmitted):
                short_sec = float(cfg.get("afk_short_seconds", 8))
                session.deadline_ts = min(session.deadline_ts, now + short_sec)
                session.shortened_afk = True

            await asyncio.to_thread(
                self.db.save_boss_raid_state,
                session.raid_id,
                session.state.to_dict(),
                session.actions,
                session.deadline_ts,
            )
            session.dirty_ui = True
            act_lbl = ACTION_LABELS.get(action, action)
            stun_hint = (
                " *(Lưu ý: bạn đang bị Choáng — chọn Phòng Thủ để tự hóa giải Choáng)*"
                if player.stunned and action != ACTION_DEFEND
                else ""
            )
            await interaction.response.send_message(
                f"Đã khóa lệnh **[{act_lbl}]** cho **Vòng {session.state.round_no}** *(còn chờ {len(unsubmitted)} đồng đội)*{stun_hint}.",
                ephemeral=True,
            )

    async def handle_combat_retreat(self, interaction: disnake.MessageInteraction) -> None:
        session = self.get_session_for_interaction(interaction)
        if session is None or session.status != "active" or session.state is None:
            await interaction.response.send_message("Trận đánh Boss này đã kết thúc.", ephemeral=True)
            return
        boss = get_boss_def(session.boss_id)
        if boss is None:
            return

        uid = int(interaction.author.id)
        async with session.lock:
            if session.status != "active" or session.state is None:
                await interaction.response.send_message("Trận đánh Boss này đã kết thúc.", ephemeral=True)
                return
            player = next((p for p in session.state.players if p.user_id == uid), None)
            if player is None:
                await interaction.response.send_message("Bạn không nằm trong đội hình trận Boss này.", ephemeral=True)
                return
            if not player.alive:
                await interaction.response.send_message("Chỉ thành viên còn sống mới có thể bỏ phiếu rút lui.", ephemeral=True)
                return

            session.retreat_votes.add(uid)
            alive_ids = {p.user_id for p in session.state.active_players()}
            agreed = len(session.retreat_votes.intersection(alive_ids))
            needed = len(alive_ids)

            if agreed >= needed:
                await self._settle_and_close_locked(
                    session,
                    boss,
                    won=False,
                    retreated=True,
                    interaction=interaction,
                )
                return

            session.dirty_ui = True
            await interaction.response.send_message(
                f"Đã ghi nhận phiếu **Rút Lui** (`{agreed}/{needed}` thành viên còn sống đồng thuận).",
                ephemeral=True,
            )

    # ------------------------------------------------------------------
    # Slash Command Group: /boss (lobby, solo, status, codex, config)
    # ------------------------------------------------------------------
    @commands.slash_command(name="boss", description="Minigame Co-op 1-3 người khiêu chiến Boss Phi Phàm theo lượt đồng thời")
    async def boss_group(self, inter: disnake.ApplicationCommandInteraction):
        pass

    @boss_group.sub_command(name="lobby", description="Mở sảnh tập hợp đội hình 1-3 Phi Phàm Nhân cùng đánh Boss")
    async def boss_lobby(
        self,
        inter: disnake.ApplicationCommandInteraction,
        boss_id: str = commands.Param(
            name="boss",
            default="nightwatcher",
            choices=BOSS_CHOICES,
            description="Chọn Boss muốn mở sảnh khiêu chiến",
        ),
    ):
        if not await self._ensure_enabled(inter):
            return
        boss = get_boss_def(boss_id)
        if boss is None:
            await send_error(inter, "Boss không hợp lệ.")
            return

        cfg = self._boss_cfg()
        lock_msg = self._check_boss_unlocked(boss, cfg)
        if lock_msg:
            await send_error(inter, lock_msg)
            return

        fee = self._boss_fee(boss, cfg)
        daily_lim = int(cfg.get("daily_ticket_limit", 3))
        create_cd = int(cfg.get("create_cooldown_sec", 45))
        lobby_sec = float(cfg.get("lobby_timeout_sec", 60))
        deadline = time.time() + lobby_sec

        try:
            created = await asyncio.to_thread(
                self.db.create_boss_raid,
                inter.guild.id,
                inter.channel.id,
                inter.author.id,
                boss.id,
                fee=fee,
                daily_limit=daily_lim,
                create_cooldown_sec=create_cd,
                initial_status="lobby",
                deadline_ts=deadline,
            )
        except InsufficientFundsError as exc:
            await send_error(
                inter,
                f"Cần **{fmt_coins(exc.required)}** trong ví để mở sảnh **{boss.name}** (hiện có **{fmt_coins(exc.balance)}**).",
            )
            return
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return

        raid = created["raid"]
        rid = int(raid["raid_id"])
        uid = int(inter.author.id)
        session = RaidRuntimeSession(
            raid_id=rid,
            guild_id=int(inter.guild.id),
            channel_id=int(inter.channel.id),
            host_id=uid,
            boss_id=boss.id,
            status="lobby",
            fee_per_player=fee,
            participant_ids=[uid],
            participant_names={uid: inter.author.display_name},
            participant_profiles={uid: created["host_profile"]},
            deadline_ts=deadline,
        )
        embed = self.build_lobby_embed(session, boss)
        view = BossLobbyView(self)
        file = self._make_boss_file(boss)

        sent_ok = False
        try:
            send_kwargs: dict[str, Any] = {"embed": embed, "view": view}
            if file is not None:
                send_kwargs["file"] = file
            await inter.response.send_message(**send_kwargs)
            sent_ok = True
        finally:
            if not sent_ok:
                await asyncio.to_thread(
                    self.db.cancel_boss_raid,
                    inter.guild.id,
                    rid,
                    status_after="cancelled",
                    reason="send_failed",
                )

        try:
            orig = await inter.original_message()
            session.message_id = int(orig.id)
            await asyncio.to_thread(self.db.bind_boss_raid_message, rid, orig.id)
        except Exception:
            pass
        self._register_session(session)

    @boss_group.sub_command(name="solo", description="Khiêu chiến Boss một mình ngay lập tức (không cần chờ sảnh)")
    async def boss_solo(
        self,
        inter: disnake.ApplicationCommandInteraction,
        boss_id: str = commands.Param(
            name="boss",
            default="nightwatcher",
            choices=BOSS_CHOICES,
            description="Chọn Boss muốn khiêu chiến đơn độc",
        ),
    ):
        if not await self._ensure_enabled(inter):
            return
        boss = get_boss_def(boss_id)
        if boss is None:
            await send_error(inter, "Boss không hợp lệ.")
            return

        cfg = self._boss_cfg()
        lock_msg = self._check_boss_unlocked(boss, cfg)
        if lock_msg:
            await send_error(inter, lock_msg)
            return

        fee = self._boss_fee(boss, cfg)
        daily_lim = int(cfg.get("daily_ticket_limit", 3))
        create_cd = int(cfg.get("create_cooldown_sec", 45))
        deadline = time.time() + float(cfg.get("round_seconds", 25))

        try:
            created = await asyncio.to_thread(
                self.db.create_boss_raid,
                inter.guild.id,
                inter.channel.id,
                inter.author.id,
                boss.id,
                fee=fee,
                daily_limit=daily_lim,
                create_cooldown_sec=create_cd,
                initial_status="lobby",
                deadline_ts=deadline,
            )
        except InsufficientFundsError as exc:
            await send_error(
                inter,
                f"Cần **{fmt_coins(exc.required)}** trong ví để khiêu chiến **{boss.name}** (hiện có **{fmt_coins(exc.balance)}**).",
            )
            return
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return

        raid = created["raid"]
        rid = int(raid["raid_id"])
        uid = int(inter.author.id)
        session = RaidRuntimeSession(
            raid_id=rid,
            guild_id=int(inter.guild.id),
            channel_id=int(inter.channel.id),
            host_id=uid,
            boss_id=boss.id,
            status="active",
            fee_per_player=fee,
            participant_ids=[uid],
            participant_names={uid: inter.author.display_name},
            participant_profiles={uid: created["host_profile"]},
            deadline_ts=deadline,
        )
        session.state = self._build_combat_state_for_session(session)
        await asyncio.to_thread(
            self.db.activate_boss_raid,
            inter.guild.id,
            rid,
            session.state.to_dict(),
            deadline,
        )

        embed = self.build_combat_embed(session, boss)
        view = BossCombatView(self)
        file = self._make_boss_file(boss)

        sent_ok = False
        try:
            send_kwargs: dict[str, Any] = {"embed": embed, "view": view}
            if file is not None:
                send_kwargs["file"] = file
            await inter.response.send_message(**send_kwargs)
            sent_ok = True
        finally:
            if not sent_ok:
                await asyncio.to_thread(
                    self.db.cancel_boss_raid,
                    inter.guild.id,
                    rid,
                    status_after="cancelled",
                    reason="send_failed",
                    allow_active=True,
                )

        session.last_ui_edit_ts = time.time()
        try:
            orig = await inter.original_message()
            session.message_id = int(orig.id)
            await asyncio.to_thread(self.db.bind_boss_raid_message, rid, orig.id)
        except Exception:
            pass
        self._register_session(session)

    @boss_group.sub_command(name="status", description="Xem số vé Boss còn lại hôm nay, bảo hiểm Đặc Tính và Ấn Hộ Tâm")
    async def boss_status(self, inter: disnake.ApplicationCommandInteraction):
        if not await self._ensure_enabled(inter):
            return
        cfg = self._boss_cfg()
        daily_lim = int(cfg.get("daily_ticket_limit", 3))
        pity_cap = int(cfg.get("material_pity_wins", 3))
        max_seals = int(cfg.get("max_ritual_seals", 3))
        seal_bonus = int(cfg.get("seal_bonus_pct", 5))

        st = await asyncio.to_thread(
            self.db.get_boss_player_status,
            inter.guild.id,
            inter.author.id,
            daily_limit=daily_lim,
        )
        prof = st["profile"]
        s_info = prof["seq_info"]
        seals = min(max_seals, int(prof.get("ritual_seals", 0)))

        embed = make_embed(
            title="Hồ Sơ Chinh Phạt Boss Phi Phàm",
            description=(
                f"- **Vé thắng còn lại hôm nay:** **`{st['tickets_remaining']}/{st['tickets_limit']}`** *(hồi lúc 00:00 GMT+7; thua không trừ vé)*\n"
                f"- **Bảo hiểm Đặc Tính từ Boss:** **`{st['win_pity']}/{pity_cap}`** trận thắng\n"
                f"- **Tổng số lần thanh trừng Boss:** **{st['total_wins']:,}** trận\n"
                f"- **Ấn Hộ Tâm tích lũy:** **`{seals}/{max_seals}`** *(+{seals * seal_bonus}% tỉ lệ `/pathway advance` & giảm 50% phạt thất bại)*"
            ),
            color=Theme.PRIMARY,
            requester=inter.author,
        )

        if s_info["is_beyonder"]:
            pdef = get_pathway_def(s_info["pathway_id"])
            passives = get_unlocked_passives(s_info["pathway_id"], s_info["sequence"])
            passive_lines = [f"- **Mốc DS {ps['seq']} — {ps['name']}:** {ps['desc']}" for ps in passives]
            embed.add_field(
                name=f"Nội Tại Chiến Đấu ({pdef.name} • {s_info['sequence_label']})",
                value="\n".join(passive_lines) if passive_lines else "*(Chưa mở khóa nội tại)*",
                inline=False,
            )
        else:
            embed.add_field(
                name="Trạng thái",
                value="**Người Thường** — hãy đi `/work` tìm Ma Dược và dùng `/pathway awaken` để tham chiến.",
                inline=False,
            )

        if st["open_raid_id"] is not None:
            embed.add_field(
                name="Phiên Boss đang tham gia",
                value=f"Đang có phiên mở tại kênh <#{st['open_raid_channel_id']}>.",
                inline=False,
            )

        await inter.response.send_message(embed=embed, ephemeral=True)

    @boss_group.sub_command(name="codex", description="Tra cứu chỉ số, cơ chế pha và bí kíp khắc chế từng Boss Phi Phàm")
    async def boss_codex(
        self,
        inter: disnake.ApplicationCommandInteraction,
        boss_id: str = commands.Param(
            name="boss",
            default="nightwatcher",
            choices=BOSS_CHOICES,
            description="Chọn Boss muốn tra cứu hồ sơ",
        ),
    ):
        if not await self._ensure_enabled(inter):
            return
        boss = get_boss_def(boss_id)
        if boss is None:
            await send_error(inter, "Boss không hợp lệ.")
            return

        cfg = self._boss_cfg()
        fee = self._boss_fee(boss, cfg)
        enabled = bool(cfg.get(boss.enable_config_key, True))
        state_lbl = "Đang mở khiêu chiến" if enabled else "Đang tạm đóng"

        embed = make_embed(
            title=f"Hồ Sơ Dị Thường — {boss.name}",
            description=(
                f"*{boss.subtitle}* • **`[{state_lbl}]`**\n"
                f"{boss.lore}\n\n"
                f"- **Danh Sách khuyến nghị:** DS {boss.min_recommended_seq} -> DS {boss.max_recommended_seq} "
                f"*(Đồng bộ Linh Tính vào khung DS {boss.min_recommended_seq}–{boss.max_recommended_seq})*\n"
                f"- **Lệ phí nghi thức:** **{fmt_coins(fee)}** / người • **Thưởng Tu Vi:** `+{boss.exp_reward}`\n"
                f"- **Hệ số Boss:** `HP x{boss.hp_mult:.2f}` • `ATK x{boss.atk_mult:.2f}` • `DEF x{boss.def_mult:.2f}`"
            ),
            color=Theme.VOICE,
            requester=inter.author,
        )
        embed.add_field(
            name="Cơ Chế Đặc Thù & Mẹo Khắc Chế",
            value="\n".join(f"- {tip}" for tip in boss.counter_tips),
            inline=False,
        )
        embed.add_field(
            name="Cẩm Nang Khắc Chế Dự Báo (Telegraph)",
            value=(
                "- `[PHÁ GIÁP]`: Xuyên Phòng Thủ và xuyên 55% DEF, nhưng chậm -> **Né Tránh** để Phản kích `1.25x ATK`.\n"
                "- `[QUÉT RỘNG]`: Đánh 3 hit toàn đội, bắt trúng Né Tránh & gây Choáng -> **Phòng Thủ** miễn Choáng và nạp **Trữ Lực**.\n"
                "- `[TỤ LỰC]`: Boss ngưng đánh để tích Ấn -> Cả đội dồn **Tấn Công** phá hết Ấn để làm Boss **Suy Yếu** (`+40%` DMG nhận) và chặn `[THẢM HỌA]`.\n"
                "- `[ÁM ẢNH]`: Phản sát thương đòn đánh -> **Phòng Thủ** nạp Trữ Lực thay vì Tấn Công mù quáng."
            ),
            inline=False,
        )
        embed.set_image(url=f"attachment://{boss.image_filename}")
        file = self._make_boss_file(boss)
        send_kwargs: dict[str, Any] = {"embed": embed, "ephemeral": True}
        if file is not None:
            send_kwargs["file"] = file
        await inter.response.send_message(**send_kwargs)

    @boss_group.sub_command(
        name="config",
        description="Xem hoặc chỉnh cấu hình lệ phí, phần thưởng, hệ số co giãn và bật/tắt Boss (Admin)",
    )
    @commands.has_permissions(manage_guild=True)
    async def boss_config(
        self,
        inter: disnake.ApplicationCommandInteraction,
        setting: str = commands.Param(
            default=None,
            autocomplete=_autocomplete_boss_setting,
            description="Thông số muốn thay đổi (bỏ trống để xem toàn bộ)",
        ),
        value: str = commands.Param(default=None, description="Giá trị mới muốn đặt"),
    ):
        if inter.guild is None:
            await send_error(inter, "Lệnh này chỉ sử dụng trong server.")
            return
        if setting is None or value is None:
            cfg = self._boss_cfg()
            lines = [f"- `{k}`: **{cfg.get(k)}**" for k in BOSS_CONFIG_KEYS]
            embed = info_embed("Cấu hình Boss Raid hiện tại", "\n".join(lines), requester=inter.author)
            await inter.response.send_message(embed=embed, ephemeral=True)
            return

        key = setting.strip()
        if key not in BOSS_CONFIG_KEYS:
            await send_error(inter, f"Thông số `{key}` không tồn tại trong `BOSS_CONFIG`.")
            return

        full_path = BOSS_CONFIG_KEYS[key]
        old_val = config.get_nested(full_path)
        try:
            await asyncio.to_thread(config.update_config_patch, {full_path: value.strip()})
        except (ValueError, TypeError) as exc:
            await send_error(inter, f"Giá trị không hợp lệ cho `{key}`: {exc}")
            return

        new_val = config.get_nested(full_path)
        await emit_log(
            self.bot,
            guild_id=inter.guild.id,
            category="config",
            action="boss_config_update",
            level="info",
            source="discord",
            actor=inter.author,
            channel=inter.channel,
            title=f"Cập nhật cấu hình Boss Raid ({key})",
            summary=f"{inter.author.display_name} đổi `{full_path}` từ `{old_val}` -> `{new_val}`.",
            details={"key": full_path, "before": old_val, "after": new_val},
            send_to_discord=False,
            respect_ignore_user=False,
        )
        embed = success_embed(
            "Đã cập nhật cấu hình Boss Raid",
            f"Đã đặt `{key}` = **`{new_val}`** *(trước đó: `{old_val}`)*.",
            requester=inter.author,
        )
        await inter.response.send_message(embed=embed, ephemeral=True)


def setup(bot: commands.Bot) -> None:
    bot.add_cog(BossRaidCommands(bot))
