"""Lệnh `/khieuchien` (`/kc`): Đánh Yêu Vương theo lượt qua Discord Buttons & khôi phục session sau restart."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import disnake
from disnake.ext import commands, tasks

from pve.combat import BattleState, choose_ai_action
from pve.data import get_game_data
from pve.items import format_item_label
from utils.audit_logger import emit_log
from utils.economy_db import EconomyError, fmt_coins
from utils.pve_db import get_pve_db
from utils.pve_ui import ensure_pve_access, get_pve_user_lock, hp_bar, record_and_gate_captcha
from utils.ui import Theme, disable_all_buttons, make_embed, send_error, warning_embed


def build_boss_battle_embed(
    author_name: str,
    sess: dict[str, Any],
) -> disnake.Embed:
    """Dựng Embed trận Khiêu Chiến Yêu Vương theo đúng bố cục V22 §5.2 & GDD §10.2."""
    gd = get_game_data()
    st: BattleState = sess["state"]
    p = st.player
    b = st.enemy
    bcfg = gd.bosses_by_floor[int(sess["floor"])]

    boss_tags: list[str] = []
    if b.shield > 0:
        boss_tags.append(f"Khiên {b.shield:,}")
    if b.reflect_turns > 0:
        boss_tags.append(f"Phản đòn ({b.reflect_turns})")
    if b.mechanic_code == "tam_dau":
        heads = 1 + int(b.mechanic_data.get("extra_heads", 0))
        boss_tags.append(f"{heads} đầu")
    if st.player_turn >= st.enrage_turn:
        boss_tags.append("🔥 Cuồng Nộ!")
    for d in b.dots:
        lbl = "Bỏng" if d.kind == "burn" else "Độc"
        boss_tags.append(f"{lbl} ({d.turns})")
    boss_tag_str = (" • " + " • ".join(boss_tags)) if boss_tags else ""

    lines = [
        f"{bcfg['emoji']} **{b.name}** {hp_bar(b.cur_hp, b.max_hp)} **{b.cur_hp:,} / {b.max_hp:,}**{boss_tag_str}",
    ]
    if st.boss_charging and st.status == "active":
        lines.append("⚠️ **Yêu Vương đang Tụ Lực! Đòn kế tiếp gây 200% sát thương.**")

    sch = gd.schools.get(p.school_id) if p.school_id else None
    sch_name = f"{sch['emoji']} {sch['name']}" if sch else "Tu Sĩ"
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

    dai_avail = 0 if p.big_potion_used else min(1, int(sess.get("shop_dai_hoan_dan", 0)))
    lines.extend(
        [
            "",
            f"**{author_name}** — {sch_name} Cấp {p.level}{w_txt}",
            f"Sinh Lực {hp_bar(p.cur_hp, p.max_hp)} **{p.cur_hp:,} / {p.max_hp:,}** • " + " • ".join(p_tags),
            f"Hồi Huyết Đan: **{p.potions_left}/3** • Đại Hoàn Đan: **{dai_avail}/1**",
        ]
    )

    recent_logs = st.last_turn_logs[-6:] if st.last_turn_logs else st.logs[-6:]
    if recent_logs:
        lines.append("\n" + "\n".join(f"• {lg}" for lg in recent_logs))

    color = Theme.PRIMARY
    title_suffix = f"Lượt {min(st.player_turn, st.max_player_turns)}/{st.max_player_turns}"
    if st.status == "won":
        color = Theme.SUCCESS
        title_suffix = "CHIẾN THẮNG!"
    elif st.status == "lost":
        color = Theme.ERROR
        title_suffix = "THẤT BẠI"
    elif st.status == "fled":
        color = Theme.WARNING
        title_suffix = "ĐÃ RÚT LUI"

    embed = make_embed(
        title=f"Khiêu Chiến — {b.name} (Cấp {b.level}) • {title_suffix}",
        description="\n".join(lines),
        color=color,
        footer=f"Phiên #{sess['id']} • Tự động AI nếu treo máy quá 60 giây",
    )

    settlement = sess.get("settlement")
    if settlement:
        if settlement["won"]:
            fc_badge = "🌟 **Thưởng Hạ Lần Đầu!**\n" if settlement["first_clear"] else ""
            unlock_txt = (
                f"\n🔓 Đã mở khóa **Tầng {settlement['new_tower_floor']}**!"
                if settlement["unlocked_next_floor"]
                else ""
            )
            shard_txt = f" • **+{settlement['shards_gained']} Mảnh Thiên Đạo**" if settlement["shards_gained"] else ""
            drop_lines = [f"• {format_item_label(it, include_short_id=True)} *(iLv {it['ilv']})*" for it in settlement["kept_items"]]
            for it, dust, _ in settlement["auto_dismantled"]:
                drop_lines.append(f"• {format_item_label(it)} → tự Luyện Hóa (**+{dust} Linh Trần**)")
            embed.add_field(
                name="Chiến Lợi Phẩm",
                value=(
                    f"{fc_badge}**+{settlement['tuvi_gained']:,} Tu Vi** • **+{fmt_coins(settlement['sc_gained'])}** • "
                    f"**+{settlement['stones_gained']} Huyền Thiết**{shard_txt}\n"
                    + "\n".join(drop_lines)
                    + f"\nBảo hiểm Cam: `{settlement['cam_pity_after']}/80`"
                    + unlock_txt
                ),
                inline=False,
            )
        else:
            embed.add_field(
                name="Kết Quả",
                value=f"Không tổn thất Tu Vi hay SC • Đã hoàn lại **+{settlement['stamina_refunded']} Linh Lực** (50%).",
                inline=False,
            )

    return embed


class BossBattleView(disnake.ui.View):
    """Bảng điều khiển trận đánh Yêu Vương theo lượt (custom_id gắn `session_id:turn:action`)."""

    def __init__(self, cog: "PveBoss", guild_id: int, author: disnake.abc.User, sess: dict[str, Any]):
        super().__init__(timeout=240.0)
        self.cog = cog
        self.guild_id = guild_id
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

        # Hàng 0: Đánh thường · Binh Khí Kỹ · Phụ Khí Kỹ · Bản Mệnh Thần Thông · Thủ Thế
        self._add_action_btn("Đánh", disnake.ButtonStyle.primary, f"pve:boss:{sid}:{turn}:basic", "basic", row=0)

        if p.weapon_id and p.weapon_id in gd.weapons:
            w_sk = gd.weapons[p.weapon_id]["skill"]
            w_lbl = f"{w_sk['name']} ({p.weapon_cd})" if p.weapon_cd > 0 else w_sk["name"]
            self._add_action_btn(
                w_lbl[:80],
                disnake.ButtonStyle.primary,
                f"pve:boss:{sid}:{turn}:weapon_skill",
                "weapon_skill",
                disabled=p.weapon_cd > 0,
                row=0,
            )

        if not p.two_handed and p.offhand_id and p.offhand_id in gd.offhands:
            o_sk = gd.offhands[p.offhand_id]["skill"]
            o_lbl = f"{o_sk['name']} ({p.offhand_cd})" if p.offhand_cd > 0 else o_sk["name"]
            self._add_action_btn(
                o_lbl[:80],
                disnake.ButtonStyle.secondary,
                f"pve:boss:{sid}:{turn}:offhand_skill",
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
                f"pve:boss:{sid}:{turn}:signature",
                "signature",
                disabled=p.sig_cd > 0,
                row=0,
            )

        self._add_action_btn("Thủ Thế", disnake.ButtonStyle.secondary, f"pve:boss:{sid}:{turn}:guard", "guard", row=0)

        # Hàng 1 (riêng cho Phù Lục Sư): Select Menu chọn lá phù trong Phù Lục Bảo Hạp
        next_row = 1
        if p.school_id == "phu_luc":
            talis_cfg = gd.schools["phu_luc"]["signature"]["talismans"]
            avail_opts: list[disnake.SelectOption] = []
            for tk, tinfo in talis_cfg.items():
                if p.talismans.get(tk, 0) > 0:
                    avail_opts.append(
                        disnake.SelectOption(
                            label=tinfo["name"],
                            value=tk,
                            description=tinfo["description"][:100],
                        )
                    )
            if avail_opts and p.talisman_cd == 0:
                sel = disnake.ui.StringSelect(
                    placeholder="Phù Lục Bảo Hạp — Chọn lá phù để xuất chiêu...",
                    options=avail_opts,
                    custom_id=f"pve:boss:{sid}:{turn}:talisman_select",
                    row=1,
                )
                sel.callback = self._on_talisman_select
                self.add_item(sel)
            else:
                wait_txt = f"Phù Lục Bảo Hạp (hồi {p.talisman_cd})" if p.talisman_cd > 0 else "Phù Lục Bảo Hạp (chờ vẽ phù)"
                self._add_action_btn(
                    wait_txt,
                    disnake.ButtonStyle.success,
                    f"pve:boss:{sid}:{turn}:sig_disabled",
                    "signature",
                    disabled=True,
                    row=1,
                )
            next_row = 2

        # Hàng cuối: Hồi Huyết Đan · Đại Hoàn Đan · Tự động · Rút lui
        self._add_action_btn(
            f"Hồi Huyết Đan ({p.potions_left})",
            disnake.ButtonStyle.success,
            f"pve:boss:{sid}:{turn}:potion",
            "potion",
            disabled=p.potions_left <= 0,
            row=next_row,
        )
        can_big = (not p.big_potion_used) and int(self.sess.get("shop_dai_hoan_dan", 0)) > 0
        self._add_action_btn(
            "Đại Hoàn Đan",
            disnake.ButtonStyle.success,
            f"pve:boss:{sid}:{turn}:big_potion",
            "big_potion",
            disabled=not can_big,
            row=next_row,
        )
        self._add_action_btn("Tự động", disnake.ButtonStyle.secondary, f"pve:boss:{sid}:{turn}:auto", "auto", row=next_row)
        self._add_action_btn("Rút lui", disnake.ButtonStyle.danger, f"pve:boss:{sid}:{turn}:flee", "flee", row=next_row)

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
        btn = disnake.ui.Button(label=label, style=style, custom_id=custom_id, disabled=disabled, row=row)
        btn.callback = self._make_action_cb(action)
        self.add_item(btn)

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.author.id:
            await interaction.response.send_message(
                embed=warning_embed("Không phải trận đấu của bạn", "Chỉ người khiêu chiến mới điều khiển được trận này.", use_now=False),
                ephemeral=True,
            )
            return False
        return True

    def _make_action_cb(self, action: str):
        async def _cb(interaction: disnake.MessageInteraction):
            await self._dispatch(interaction, action, None)

        return _cb

    async def _on_talisman_select(self, interaction: disnake.MessageInteraction):
        chosen = interaction.values[0] if interaction.values else None
        await self._dispatch(interaction, "signature", chosen)

    async def _dispatch(self, interaction: disnake.MessageInteraction, action: str, talisman: str | None) -> None:
        lock = get_pve_user_lock(self.guild_id, self.author.id)
        async with lock:
            try:
                updated = await asyncio.to_thread(
                    self.cog.pve_db.step_boss_session,
                    self.guild_id,
                    self.author.id,
                    self.sess["id"],
                    self.sess["turn"],
                    action,
                    talisman=talisman,
                )
            except (EconomyError, ValueError) as exc:
                await interaction.response.send_message(embed=warning_embed("Không thể thực hiện", str(exc)), ephemeral=True)
                return

        self.sess.update(updated)
        self._rebuild_components()
        embed = build_boss_battle_embed(self.author.display_name, self.sess)
        await interaction.response.edit_message(embed=embed, view=self if self.sess["status"] == "active" else None)

        if self.sess["status"] != "active":
            self.cog._active_views.pop(self.sess["id"], None)
            self.stop()
            await self.cog._log_mythic_if_any(self.guild_id, self.author, interaction.channel, self.sess)
        else:
            self.cog._touch_active_view(self.sess["id"], self)


class PveBoss(commands.Cog):
    """Khiêu Chiến Tiểu Yêu Vương & Yêu Vương theo lượt (`/khieuchien`, `/kc`)."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.pve_db = get_pve_db()
        self._active_views: dict[str, tuple[float, float, BossBattleView, disnake.Message | None]] = {}

    async def cog_load(self):
        self.afk_watchdog_loop.start()

    def cog_unload(self):
        self.afk_watchdog_loop.cancel()

    def _touch_active_view(
        self,
        session_id: str,
        view: BossBattleView,
        message: disnake.Message | None = None,
    ) -> None:
        now = time.time()
        old = self._active_views.get(session_id)
        started = old[0] if old else now
        msg = message or (old[3] if old else None)
        self._active_views[session_id] = (started, now, view, msg)

    @tasks.loop(seconds=20)
    async def afk_watchdog_loop(self):
        """SPEC §9: Treo máy 60s -> AI đánh lượt hiện tại; treo máy 180s -> AI đánh hết trận."""
        if not self.bot.is_ready() or not self._active_views:
            return
        now = time.time()
        for sid, (started_ts, last_act_ts, view, msg) in list(self._active_views.items()):
            idle = now - last_act_ts
            if idle < 60.0:
                continue
            full_auto = (now - started_ts >= 180.0) and (idle >= 180.0)
            lock = get_pve_user_lock(view.guild_id, view.author.id)
            async with lock:
                try:
                    if full_auto:
                        act, param = "auto", None
                    else:
                        act, param = choose_ai_action(view.sess["state"])
                    updated = await asyncio.to_thread(
                        self.pve_db.step_boss_session,
                        view.guild_id,
                        view.author.id,
                        sid,
                        view.sess["turn"],
                        act,
                        talisman=param,
                    )
                except Exception:
                    self._active_views.pop(sid, None)
                    continue

            view.sess.update(updated)
            view._rebuild_components()
            if view.sess["status"] != "active":
                self._active_views.pop(sid, None)
                view.stop()
            else:
                self._active_views[sid] = (started_ts, now, view, msg)

            if msg is not None:
                try:
                    embed = build_boss_battle_embed(view.author.display_name, view.sess)
                    await msg.edit(embed=embed, view=view if view.sess["status"] == "active" else None)
                except disnake.HTTPException:
                    pass

    async def _log_mythic_if_any(self, guild_id: int, author: disnake.abc.User, channel: Any, sess: dict[str, Any]) -> None:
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
                    title="Thiên Đạo Pháp Bảo Giáng Thế!",
                    summary=f"{author.display_name} đã đoạt được {format_item_label(it)} khi hạ Yêu Vương Tầng {sess['floor']}!",
                )

    async def _run_khieuchien(self, inter: disnake.ApplicationCommandInteraction, tang: int | None):
        if not await ensure_pve_access(inter):
            return
        if not await record_and_gate_captcha(inter, self.bot):
            return

        lock = get_pve_user_lock(inter.guild.id, inter.author.id)
        async with lock:
            try:
                sess = await asyncio.to_thread(
                    self.pve_db.start_or_resume_boss_session,
                    inter.guild.id,
                    inter.author.id,
                    floor=tang,
                    player_name=inter.author.display_name,
                )
            except EconomyError as exc:
                await send_error(inter, str(exc))
                return

        view = BossBattleView(self, inter.guild.id, inter.author, sess)
        embed = build_boss_battle_embed(inter.author.display_name, sess)
        active_view = view if sess["status"] == "active" else None

        if inter.response.is_done():
            msg = await inter.followup.send(embed=embed, view=active_view, wait=True)
        else:
            await inter.response.send_message(embed=embed, view=active_view)
            try:
                msg = await inter.original_response()
            except disnake.HTTPException:
                msg = None

        if sess["status"] == "active":
            if msg is not None:
                await asyncio.to_thread(self.pve_db.bind_boss_session_message, sess["id"], inter.channel.id, msg.id)
            self._touch_active_view(sess["id"], view, msg)
        else:
            await self._log_mythic_if_any(inter.guild.id, inter.author, inter.channel, sess)

    @commands.slash_command(name="khieuchien", description="Khiêu Chiến Tiểu Yêu Vương / Yêu Vương theo lượt (tầng 5, 10, ..., 50)")
    async def khieuchien(
        self,
        inter: disnake.ApplicationCommandInteraction,
        tang: int = commands.Param(default=None, ge=5, le=50, description="Tầng Yêu Vương (5, 10, 15, ..., 50)"),
    ):
        await self._run_khieuchien(inter, tang)

    @commands.slash_command(name="kc", description="Alias của /khieuchien — Khiêu Chiến Yêu Vương theo lượt")
    async def kc(
        self,
        inter: disnake.ApplicationCommandInteraction,
        tang: int = commands.Param(default=None, ge=5, le=50, description="Tầng Yêu Vương (5, 10, 15, ..., 50)"),
    ):
        await self._run_khieuchien(inter, tang)


def setup(bot: commands.Bot):
    bot.add_cog(PveBoss(bot))
