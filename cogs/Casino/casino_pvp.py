"""Casino PvP Games: 1v1 Duel (Coinflip/Dice/RPS/HighCard), Russian Roulette, and Tài Xỉu Pot Chung."""

from __future__ import annotations

import asyncio
import random
import time

import disnake
from disnake.ext import commands

import config
from cogs.Casino.game_logic import (
    apply_house_rake,
    check_casino_allowed,
    create_deck,
    highcard_winner,
    roll_taixiu,
    rps_winner,
)
from utils.audit_logger import emit_log
from utils.economy_db import EconomyError, fmt_coins, get_economy_db
from utils.ui import Theme, make_embed, send_error, warning_embed

RPS_LABELS = {"rock": "Búa", "paper": "Bao", "scissors": "Kéo"}
GAME_LABELS = {
    "coinflip": "Tung xu 1v1",
    "dice": "Đổ xí ngầu 1v1 (2 viên)",
    "rps": "Oẳn tù tì 1v1",
    "highcard": "Rút bài cao điểm 1v1",
}


# --- 1v1 Duel Invite View ---

class DuelInviteView(disnake.ui.View):
    def __init__(self, challenger: disnake.Member, opponent: disnake.Member, game: str, bet: int):
        super().__init__(timeout=45.0)
        self.challenger = challenger
        self.opponent = opponent
        self.game = game
        self.bet = bet
        self.accepted: bool | None = None

    def _disable_all(self):
        for child in self.children:
            if isinstance(child, disnake.ui.Button):
                child.disabled = True

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.opponent.id:
            await interaction.response.send_message(
                embed=warning_embed("Không phải lời mời của bạn", f"Chỉ {self.opponent.mention} mới được phản hồi.", use_now=False),
                ephemeral=True,
            )
            return False
        return True

    @disnake.ui.button(label="Chấp nhận kèo", style=disnake.ButtonStyle.success)
    async def accept_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        self.accepted = True
        self._disable_all()
        await interaction.response.defer()
        self.stop()

    @disnake.ui.button(label="Từ chối", style=disnake.ButtonStyle.danger)
    async def decline_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        self.accepted = False
        self._disable_all()
        embed = make_embed(
            title=f"PvP Duel — {GAME_LABELS[self.game]} (Đã hủy)",
            description=f"{self.opponent.mention} đã từ chối lời thách đấu của {self.challenger.mention}.",
            color=Theme.ERROR,
        )
        await interaction.response.edit_message(embed=embed, view=self)
        self.stop()


# --- 1v1 RPS Secret Picker View ---

class RpsPickView(disnake.ui.View):
    def __init__(self, p1: disnake.Member, p2: disnake.Member):
        super().__init__(timeout=30.0)
        self.p1 = p1
        self.p2 = p2
        self.picks: dict[int, str] = {}

    async def _pick(self, choice: str, interaction: disnake.MessageInteraction):
        uid = interaction.author.id
        if uid not in (self.p1.id, self.p2.id):
            await interaction.response.send_message(
                embed=warning_embed("Không phải trận của bạn", "Chỉ 2 người chơi trong kèo mới được bấm.", use_now=False),
                ephemeral=True,
            )
            return
        self.picks[uid] = choice
        await interaction.response.send_message(
            f"Bạn đã chọn bí mật: **{RPS_LABELS[choice]}**.",
            ephemeral=True,
        )
        if len(self.picks) >= 2:
            for c in self.children:
                if isinstance(c, disnake.ui.Button):
                    c.disabled = True
            self.stop()

    @disnake.ui.button(label="Búa", style=disnake.ButtonStyle.primary)
    async def rock_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        await self._pick("rock", interaction)

    @disnake.ui.button(label="Bao", style=disnake.ButtonStyle.primary)
    async def paper_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        await self._pick("paper", interaction)

    @disnake.ui.button(label="Kéo", style=disnake.ButtonStyle.primary)
    async def scissors_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        await self._pick("scissors", interaction)


# --- Russian Roulette Lobby & Trigger Views ---

class RRLobbyView(disnake.ui.View):
    def __init__(
        self,
        guild_id: int,
        host: disnake.Member,
        match_id: int,
        bet: int,
        max_players: int,
        deadline: int,
    ):
        super().__init__(timeout=45.0)
        self.guild_id = guild_id
        self.host = host
        self.match_id = match_id
        self.bet = bet
        self.max_players = max_players
        self.deadline = deadline
        self.players: list[disnake.Member] = [host]
        self.pot = bet
        self.started = False
        self.cancelled = False

    def build_embed(self) -> disnake.Embed:
        plist = "\n".join(f"`{i}.` {m.mention}" for i, m in enumerate(self.players, start=1))
        embed = make_embed(
            title="Russian Roulette PvP — Đang mở sảnh",
            description=(
                f"Mức cược mỗi người: **{fmt_coins(self.bet)}** • Tổng Pot hiện tại: **{fmt_coins(self.pot)}**\n"
                f"Người chơi (**{len(self.players)}/{self.max_players}**) • Tự động bắt đầu <t:{self.deadline}:R>"
            ),
            color=Theme.GAME,
            requester=self.host,
        )
        embed.add_field(name="Danh sách tham gia", value=plist or "(Trống)", inline=False)
        return embed

    def _disable_all(self):
        for c in self.children:
            if isinstance(c, disnake.ui.Button):
                c.disabled = True

    @disnake.ui.button(label="Tham gia", style=disnake.ButtonStyle.success)
    async def join_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        if any(m.id == interaction.author.id for m in self.players):
            await interaction.response.send_message("Bạn đã ở trong phòng rồi.", ephemeral=True)
            return
        if len(self.players) >= self.max_players:
            await interaction.response.send_message("Phòng đã đủ người chơi.", ephemeral=True)
            return

        try:
            res = await asyncio.to_thread(
                get_economy_db().escrow_add_player,
                self.guild_id,
                self.match_id,
                "russian_roulette",
                interaction.author.id,
                self.bet,
            )
        except EconomyError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return

        self.players.append(interaction.author)
        self.pot = res["pot"]
        if len(self.players) >= self.max_players:
            self.started = True
            self._disable_all()
            await interaction.response.edit_message(embed=self.build_embed(), view=self)
            self.stop()
        else:
            await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @disnake.ui.button(label="Rời phòng", style=disnake.ButtonStyle.secondary)
    async def leave_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        if interaction.author.id == self.host.id:
            await interaction.response.send_message("Chủ phòng hãy dùng nút **Hủy phòng** nếu muốn hủy.", ephemeral=True)
            return
        if not any(m.id == interaction.author.id for m in self.players):
            await interaction.response.send_message("Bạn chưa tham gia phòng này.", ephemeral=True)
            return

        try:
            res = await asyncio.to_thread(
                get_economy_db().escrow_remove_player,
                self.guild_id,
                self.match_id,
                "russian_roulette",
                interaction.author.id,
                self.bet,
            )
        except EconomyError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return

        self.players = [m for m in self.players if m.id != interaction.author.id]
        self.pot = res["pot"]
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @disnake.ui.button(label="Bắt đầu ngay", style=disnake.ButtonStyle.primary)
    async def start_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        if interaction.author.id != self.host.id:
            await interaction.response.send_message("Chỉ chủ phòng mới có thể bắt đầu sớm.", ephemeral=True)
            return
        if len(self.players) < 2:
            await interaction.response.send_message("Cần ít nhất 2 người chơi để bắt đầu.", ephemeral=True)
            return
        self.started = True
        self._disable_all()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)
        self.stop()

    @disnake.ui.button(label="Hủy phòng", style=disnake.ButtonStyle.danger)
    async def cancel_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        if interaction.author.id != self.host.id:
            await interaction.response.send_message("Chỉ chủ phòng mới có thể hủy phòng.", ephemeral=True)
            return
        self.cancelled = True
        self._disable_all()
        await interaction.response.edit_message(
            embed=make_embed(
                title="Russian Roulette PvP — Đã hủy",
                description="Chủ phòng đã hủy sảnh. Toàn bộ tiền cược đã được hoàn lại.",
                color=Theme.WARNING,
            ),
            view=self,
        )
        self.stop()


class RRTriggerView(disnake.ui.View):
    def __init__(self, current_player: disnake.Member):
        super().__init__(timeout=20.0)
        self.current_player = current_player
        self.pulled = False

    @disnake.ui.button(label="Bóp cò!", style=disnake.ButtonStyle.danger)
    async def pull_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        if interaction.author.id != self.current_player.id:
            await interaction.response.send_message(
                f"Đang đến lượt của {self.current_player.mention}!",
                ephemeral=True,
            )
            return
        self.pulled = True
        button.disabled = True
        await interaction.response.edit_message(view=self)
        self.stop()


# --- Tài Xỉu PvP Shared Pot Lobby View ---

class TaiXiuPvPLobbyView(disnake.ui.View):
    def __init__(self, guild_id: int, host: disnake.Member, match_id: int, bet: int, deadline: int):
        super().__init__(timeout=35.0)
        self.guild_id = guild_id
        self.host = host
        self.match_id = match_id
        self.bet = bet
        self.deadline = deadline
        self.tai_players: dict[int, disnake.Member] = {}
        self.xiu_players: dict[int, disnake.Member] = {}

    def all_player_ids(self) -> set[int]:
        return set(self.tai_players.keys()) | set(self.xiu_players.keys())

    def total_pot(self) -> int:
        return len(self.all_player_ids()) * self.bet

    def build_embed(self) -> disnake.Embed:
        tai_list = ", ".join(m.display_name for m in self.tai_players.values()) or "*(Chưa có)*"
        xiu_list = ", ".join(m.display_name for m in self.xiu_players.values()) or "*(Chưa có)*"
        embed = make_embed(
            title="Tài Xỉu PvP (Pot Chung) — Đang nhận cược",
            description=(
                f"Mức cược cố định: **{fmt_coins(self.bet)}**/người • Tổng Pot: **{fmt_coins(self.total_pot())}**\n"
                f"Tự động mở bát <t:{self.deadline}:R> *(Cần ít nhất 1 người mỗi cửa, nếu không sẽ hoàn tiền 100%)*."
            ),
            color=Theme.GAME,
            requester=self.host,
        )
        embed.add_field(
            name=f"Phe TÀI (11–17) — {len(self.tai_players)} người",
            value=tai_list[:1000],
            inline=True,
        )
        embed.add_field(
            name=f"Phe XỈU (4–10) — {len(self.xiu_players)} người",
            value=xiu_list[:1000],
            inline=True,
        )
        return embed

    async def _join_side(self, side: str, interaction: disnake.MessageInteraction):
        uid = interaction.author.id
        if uid in self.tai_players or uid in self.xiu_players:
            await interaction.response.send_message("Bạn đã đặt cược trong ván này rồi.", ephemeral=True)
            return

        try:
            await asyncio.to_thread(
                get_economy_db().escrow_add_player,
                self.guild_id,
                self.match_id,
                "taixiu_pvp",
                uid,
                self.bet,
            )
        except EconomyError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return

        if side == "tai":
            self.tai_players[uid] = interaction.author
        else:
            self.xiu_players[uid] = interaction.author
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @disnake.ui.button(label="Đặt TÀI (11-17)", style=disnake.ButtonStyle.primary)
    async def tai_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        await self._join_side("tai", interaction)

    @disnake.ui.button(label="Đặt XỈU (4-10)", style=disnake.ButtonStyle.success)
    async def xiu_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        await self._join_side("xiu", interaction)


class CasinoPvP(commands.Cog):
    """PvP Casino games with atomic escrow and automatic refund safety."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.db = get_economy_db()
        self.active_channels: set[int] = set()

    @commands.slash_command(name="duel", description="Thách đấu Casino PvP 1v1 (Coinflip / Dice / Oẳn tù tì / High Card)")
    async def duel(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member = commands.Param(description="Đối thủ thách đấu"),
        game: str = commands.Param(
            choices={
                "Tung xu (Coinflip)": "coinflip",
                "Đổ 2 xí ngầu (Dice)": "dice",
                "Oẳn tù tì (RPS)": "rps",
                "Rút bài cao điểm (High Card)": "highcard",
            },
            description="Trò chơi thách đấu",
        ),
        bet: int = commands.Param(ge=1, description="Số coin đặt cược mỗi bên"),
    ):
        err = check_casino_allowed(inter, mode="pvp", game_key="duel", bet=bet)
        if err:
            await send_error(inter, err)
            return
        if member.bot or member.id == inter.author.id:
            await send_error(inter, "Hãy chọn một đối thủ hợp lệ trong server.")
            return

        # Pre-check balances before sending invite
        w1, w2 = await asyncio.to_thread(
            lambda: (self.db.get_wallet(inter.guild.id, inter.author.id), self.db.get_wallet(inter.guild.id, member.id))
        )
        if w1["balance"] < bet:
            await send_error(inter, f"Ví bạn không đủ **{fmt_coins(bet)}** (hiện có {fmt_coins(w1['balance'])}).")
            return
        if w2["balance"] < bet:
            await send_error(inter, f"Ví của {member.mention} không đủ **{fmt_coins(bet)}** để nhận kèo.")
            return

        deadline = int(time.time() + 45)
        invite_embed = make_embed(
            title=f"Lời thách đấu PvP — {GAME_LABELS[game]}",
            description=(
                f"{inter.author.mention} thách đấu {member.mention}!\n"
                f"Mức cược mỗi bên: **{fmt_coins(bet)}** • Tổng Pot: **{fmt_coins(bet * 2)}**\n"
                f"Phản hồi trước <t:{deadline}:R>."
            ),
            color=Theme.GAME,
            requester=inter.author,
        )
        invite_view = DuelInviteView(inter.author, member, game, bet)
        await inter.response.send_message(content=member.mention, embed=invite_embed, view=invite_view)
        msg = await inter.original_message()

        await invite_view.wait()
        if invite_view.accepted is not True:
            if invite_view.accepted is None:
                invite_view._disable_all()
                await msg.edit(
                    embed=make_embed(
                        title=f"PvP Duel — {GAME_LABELS[game]} (Hết giờ)",
                        description=f"{member.mention} không phản hồi lời thách đấu.",
                        color=Theme.WARNING,
                    ),
                    view=invite_view,
                )
            return

        # Atomically lock escrow from BOTH players
        try:
            match_id = await asyncio.to_thread(
                self.db.escrow_lock, inter.guild.id, f"duel_{game}", bet, [inter.author.id, member.id]
            )
        except EconomyError as exc:
            await msg.edit(
                embed=make_embed(title="Không thể khóa cược", description=str(exc), color=Theme.ERROR),
                view=invite_view,
            )
            return

        settled = False
        try:
            winner: disnake.Member | None = None
            detail_lines: list[str] = []
            details_meta: dict = {"game": game}

            if game == "coinflip":
                rolled = random.choice([inter.author, member])
                winner = rolled
                face = "Ngửa" if rolled.id == inter.author.id else "Sấp"
                detail_lines.append(f"Mặt **Ngửa** = {inter.author.mention} • Mặt **Sấp** = {member.mention}")
                detail_lines.append(f"Kết quả tung xu: **{face}** -> {winner.mention} thắng!")
                details_meta["face"] = face

            elif game == "dice":
                for attempt in range(1, 6):
                    r1 = (random.randint(1, 6), random.randint(1, 6))
                    r2 = (random.randint(1, 6), random.randint(1, 6))
                    s1, s2 = sum(r1), sum(r2)
                    detail_lines.append(
                        f"Lượt {attempt}: {inter.author.display_name} `[{r1[0]}+{r1[1]}={s1}]` vs "
                        f"{member.display_name} `[{r2[0]}+{r2[1]}={s2}]`"
                    )
                    if s1 != s2:
                        winner = inter.author if s1 > s2 else member
                        break
                details_meta["rounds"] = detail_lines

            elif game == "highcard":
                deck = create_deck()
                c1, c2 = deck.pop(), deck.pop()
                res = highcard_winner(c1, c2)
                detail_lines.append(f"{inter.author.mention} rút được **`{c1}`**")
                detail_lines.append(f"{member.mention} rút được **`{c2}`**")
                winner = inter.author if res == 1 else member
                details_meta["cards"] = {str(inter.author.id): str(c1), str(member.id): str(c2)}

            elif game == "rps":
                for round_i in range(1, 4):
                    rps_view = RpsPickView(inter.author, member)
                    rps_embed = make_embed(
                        title=f"Oẳn tù tì PvP — Hiệp {round_i}/3",
                        description=(
                            f"{inter.author.mention} vs {member.mention} • Pot: **{fmt_coins(bet * 2)}**\n"
                            "Cả hai hãy bấm nút chọn bí mật trong **30 giây**!"
                        ),
                        color=Theme.GAME,
                    )
                    await msg.edit(embed=rps_embed, view=rps_view)
                    await rps_view.wait()
                    c1 = rps_view.picks.get(inter.author.id)
                    c2 = rps_view.picks.get(member.id)
                    if not c1 and not c2:
                        detail_lines.append("Cả hai đều không chọn kịp — Hoàn tiền 100%.")
                        break
                    if not c1:
                        detail_lines.append(f"{inter.author.display_name} không chọn kịp -> {member.display_name} thắng!")
                        winner = member
                        break
                    if not c2:
                        detail_lines.append(f"{member.display_name} không chọn kịp -> {inter.author.display_name} thắng!")
                        winner = inter.author
                        break
                    w_code = rps_winner(c1, c2)
                    detail_lines.append(
                        f"Hiệp {round_i}: {inter.author.display_name} (**{RPS_LABELS[c1]}**) vs "
                        f"{member.display_name} (**{RPS_LABELS[c2]}**)"
                    )
                    if w_code == 1:
                        winner = inter.author
                        break
                    if w_code == 2:
                        winner = member
                        break

            if winner is None:
                await asyncio.to_thread(
                    self.db.escrow_refund, inter.guild.id, match_id, f"duel_{game}", reason="draw"
                )
                settled = True
                embed = make_embed(
                    title=f"PvP Duel — {GAME_LABELS[game]} (Hòa)",
                    description="\n".join(detail_lines) + f"\n\nĐã hoàn lại **{fmt_coins(bet)}** cho cả hai người chơi.",
                    color=Theme.INFO,
                )
                await msg.edit(embed=embed, view=None)
            else:
                net_pot, rake = apply_house_rake(bet * 2)
                await asyncio.to_thread(
                    self.db.escrow_settle,
                    inter.guild.id,
                    match_id,
                    f"duel_{game}",
                    payouts={winner.id: net_pot},
                    winner_ids=[winner.id],
                    house_rake=rake,
                    details=details_meta,
                )
                settled = True
                rake_note = f" *(phí sàn {fmt_coins(rake)})*" if rake > 0 else ""
                embed = make_embed(
                    title=f"PvP Duel — {GAME_LABELS[game]} (Kết quả)",
                    description=(
                        "\n".join(detail_lines)
                        + f"\n\nNgười chiến thắng: {winner.mention} — nhận **{fmt_coins(net_pot)}**{rake_note}!"
                    ),
                    color=Theme.GOLD,
                )
                await msg.edit(embed=embed, view=None)

                big_threshold = int(config.get_nested("CASINO_CONFIG.big_win_log_threshold", 5000) or 5000)
                if net_pot >= big_threshold:
                    await emit_log(
                        self.bot,
                        guild_id=inter.guild.id,
                        category="economy",
                        action="pvp_duel_win",
                        level="info",
                        actor=winner,
                        target=member if winner.id == inter.author.id else inter.author,
                        channel=inter.channel,
                        title=f"Chiến thắng PvP Duel ({game})",
                        summary=f"{winner.display_name} thắng {fmt_coins(net_pot)} tại Duel {game}.",
                        details={"bet": bet, "pot": bet * 2, "net_pot": net_pot, "rake": rake},
                        respect_ignore_user=False,
                    )
        finally:
            if not settled:
                await asyncio.to_thread(
                    self.db.escrow_refund, inter.guild.id, match_id, f"duel_{game}", reason="error_refund"
                )

    async def _run_russian_roulette(
        self,
        inter: disnake.ApplicationCommandInteraction,
        bet: int,
        max_players: int,
    ):
        err = check_casino_allowed(inter, mode="pvp", game_key="russian_roulette", bet=bet)
        if err:
            await send_error(inter, err)
            return
        if inter.channel.id in self.active_channels:
            await send_error(inter, "Đang có một sảnh PvP khác diễn ra trong kênh này.")
            return

        try:
            match_id = await asyncio.to_thread(
                self.db.escrow_lock, inter.guild.id, "russian_roulette", bet, [inter.author.id]
            )
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return

        self.active_channels.add(inter.channel.id)
        settled = False
        try:
            deadline = int(time.time() + 45)
            lobby = RRLobbyView(inter.guild.id, inter.author, match_id, bet, max_players, deadline)
            await inter.response.send_message(embed=lobby.build_embed(), view=lobby)
            msg = await inter.original_message()

            await lobby.wait()
            if lobby.cancelled or len(lobby.players) < 2:
                await asyncio.to_thread(
                    self.db.escrow_refund, inter.guild.id, match_id, "russian_roulette", reason="not_enough_players"
                )
                settled = True
                if not lobby.cancelled:
                    lobby._disable_all()
                    await msg.edit(
                        embed=make_embed(
                            title="Russian Roulette PvP — Đã hủy",
                            description="Không đủ tối thiểu 2 người chơi sau 45 giây. Đã hoàn tiền 100%.",
                            color=Theme.WARNING,
                        ),
                        view=lobby,
                    )
                return

            alive = list(lobby.players)
            random.shuffle(alive)
            eliminated: list[str] = []
            chamber_pos = random.randint(0, 5)
            trigger_idx = 0
            turn_idx = 0
            total_pot = len(alive) * bet

            while len(alive) > 1:
                current = alive[turn_idx % len(alive)]
                bullets_left = 6 - trigger_idx
                trig_view = RRTriggerView(current)
                status_embed = make_embed(
                    title="Russian Roulette PvP — Đang diễn ra",
                    description=(
                        f"Tổng Pot: **{fmt_coins(total_pot)}** • Còn sống: **{len(alive)}** người\n"
                        f"Ổ đạn hiện tại: **1 viên thật / {bullets_left} nòng còn lại**\n\n"
                        f"Đến lượt {current.mention}! Bấm **Bóp cò!** trong vòng 20 giây."
                    ),
                    color=Theme.GAME,
                )
                status_embed.add_field(
                    name="Còn sống",
                    value=", ".join(m.display_name for m in alive),
                    inline=False,
                )
                if eliminated:
                    status_embed.add_field(name="Đã bị loại", value=", ".join(eliminated), inline=False)

                await msg.edit(embed=status_embed, view=trig_view)
                await trig_view.wait()

                if trigger_idx == chamber_pos:
                    # BANG!
                    alive.remove(current)
                    eliminated.append(current.display_name)
                    chamber_pos = random.randint(0, 5)
                    trigger_idx = 0
                    # Keep turn_idx pointing to next player cleanly
                    if alive:
                        turn_idx = turn_idx % len(alive)
                    await inter.channel.send(
                        embed=make_embed(
                            title="BANG! Có người trúng đạn",
                            description=f"**{current.display_name}** đã bị loại khỏi bàn! Ổ đạn được nạp lại cho vòng kế tiếp.",
                            color=Theme.ERROR,
                        )
                    )
                    await asyncio.sleep(1.5)
                else:
                    trigger_idx += 1
                    turn_idx = (turn_idx + 1) % len(alive)
                    await asyncio.sleep(0.6)

            winner = alive[0]
            net_pot, rake = apply_house_rake(total_pot)
            await asyncio.to_thread(
                self.db.escrow_settle,
                inter.guild.id,
                match_id,
                "russian_roulette",
                payouts={winner.id: net_pot},
                winner_ids=[winner.id],
                house_rake=rake,
                details={"players": [m.display_name for m in lobby.players], "winner": winner.display_name},
            )
            settled = True
            rake_note = f" *(phí sàn {fmt_coins(rake)})*" if rake > 0 else ""
            final_embed = make_embed(
                title="Russian Roulette PvP — Người sống sót duy nhất!",
                description=(
                    f"{winner.mention} là người sống sót cuối cùng và ẵm trọn **{fmt_coins(net_pot)}**{rake_note}!\n\n"
                    f"**Đã bị loại:** {', '.join(eliminated)}"
                ),
                color=Theme.GOLD,
                thumbnail=winner.display_avatar.url,
            )
            await msg.edit(embed=final_embed, view=None)

            big_threshold = int(config.get_nested("CASINO_CONFIG.big_win_log_threshold", 5000) or 5000)
            if net_pot >= big_threshold:
                await emit_log(
                    self.bot,
                    guild_id=inter.guild.id,
                    category="economy",
                    action="russian_roulette_win",
                    level="info",
                    actor=winner,
                    channel=inter.channel,
                    title="Thắng Pot Russian Roulette",
                    summary=f"{winner.display_name} thắng {fmt_coins(net_pot)} ({len(lobby.players)} người chơi).",
                    details={"bet": bet, "pot": total_pot, "net_pot": net_pot},
                    respect_ignore_user=False,
                )
        finally:
            self.active_channels.discard(inter.channel.id)
            if not settled:
                await asyncio.to_thread(
                    self.db.escrow_refund, inter.guild.id, match_id, "russian_roulette", reason="error_refund"
                )

    @commands.slash_command(name="russian_roulette", description="Mở sảnh Russian Roulette PvP nhiều người (2-6 người) ăn trọn Pot")
    async def russian_roulette(
        self,
        inter: disnake.ApplicationCommandInteraction,
        bet: int = commands.Param(ge=1, description="Mức cược mỗi người"),
        max_players: int = commands.Param(default=6, ge=2, le=6, description="Số người tối đa (2-6)"),
    ):
        await self._run_russian_roulette(inter, bet, max_players)

    @commands.slash_command(name="rr", description="Alias của /russian_roulette — Mở sảnh Russian Roulette PvP")
    async def rr(
        self,
        inter: disnake.ApplicationCommandInteraction,
        bet: int = commands.Param(ge=1, description="Mức cược mỗi người"),
        max_players: int = commands.Param(default=6, ge=2, le=6, description="Số người tối đa (2-6)"),
    ):
        await self._run_russian_roulette(inter, bet, max_players)

    @commands.slash_command(name="taixiu_pvp", description="Mở bàn Tài Xỉu PvP Pot Chung (phe thắng chia toàn bộ pot phe thua)")
    async def taixiu_pvp(
        self,
        inter: disnake.ApplicationCommandInteraction,
        bet: int = commands.Param(ge=1, description="Mức cược cố định mỗi người tham gia"),
        side: str = commands.Param(choices={"Phe Tài (11-17)": "tai", "Phe Xỉu (4-10)": "xiu"}, description="Phe bạn mở kèo"),
    ):
        err = check_casino_allowed(inter, mode="pvp", game_key="taixiu_pvp", bet=bet)
        if err:
            await send_error(inter, err)
            return
        if inter.channel.id in self.active_channels:
            await send_error(inter, "Đang có một sảnh PvP khác diễn ra trong kênh này.")
            return

        try:
            match_id = await asyncio.to_thread(
                self.db.escrow_lock, inter.guild.id, "taixiu_pvp", bet, [inter.author.id]
            )
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return

        self.active_channels.add(inter.channel.id)
        settled = False
        try:
            deadline = int(time.time() + 35)
            lobby = TaiXiuPvPLobbyView(inter.guild.id, inter.author, match_id, bet, deadline)
            if side == "tai":
                lobby.tai_players[inter.author.id] = inter.author
            else:
                lobby.xiu_players[inter.author.id] = inter.author

            await inter.response.send_message(embed=lobby.build_embed(), view=lobby)
            msg = await inter.original_message()

            await lobby.wait()
            for child in lobby.children:
                if isinstance(child, disnake.ui.Button):
                    child.disabled = True

            if not lobby.tai_players or not lobby.xiu_players:
                await asyncio.to_thread(
                    self.db.escrow_refund, inter.guild.id, match_id, "taixiu_pvp", reason="single_side"
                )
                settled = True
                await msg.edit(
                    embed=make_embed(
                        title="Tài Xỉu PvP — Hoàn tiền",
                        description="Chỉ có 1 phe đặt cược nên bàn bị hủy. Đã hoàn 100% tiền cược cho mọi người.",
                        color=Theme.WARNING,
                    ),
                    view=lobby,
                )
                return

            dice = roll_taixiu()
            total = sum(dice)
            is_triple = dice[0] == dice[1] == dice[2]
            d_str = " • ".join(f"[{d}]" for d in dice)

            if is_triple:
                await asyncio.to_thread(
                    self.db.escrow_refund, inter.guild.id, match_id, "taixiu_pvp", reason="triple_draw"
                )
                settled = True
                await msg.edit(
                    embed=make_embed(
                        title="Tài Xỉu PvP — Ra Bộ Ba (Hòa)",
                        description=f"Kết quả: **{d_str}** (Bộ ba đồng nhất!). Hoàn 100% tiền cược cho cả hai phe.",
                        color=Theme.INFO,
                    ),
                    view=lobby,
                )
                return

            winning_side = "tai" if total >= 11 else "xiu"
            winners_map = lobby.tai_players if winning_side == "tai" else lobby.xiu_players
            total_pot = lobby.total_pot()
            net_pot, rake = apply_house_rake(total_pot)

            share = net_pot // len(winners_map)
            remainder = net_pot - (share * len(winners_map))
            payouts: dict[int, int] = {}
            for idx, uid in enumerate(winners_map.keys()):
                payouts[uid] = share + (1 if idx < remainder else 0)

            await asyncio.to_thread(
                self.db.escrow_settle,
                inter.guild.id,
                match_id,
                "taixiu_pvp",
                payouts=payouts,
                winner_ids=list(winners_map.keys()),
                house_rake=rake,
                details={"dice": list(dice), "total": total, "winning_side": winning_side},
            )
            settled = True

            win_label = "TÀI" if winning_side == "tai" else "XỈU"
            winner_mentions = ", ".join(m.mention for m in winners_map.values())
            rake_note = f" *(phí sàn {fmt_coins(rake)})*" if rake > 0 else ""
            result_embed = make_embed(
                title=f"Tài Xỉu PvP — Kết quả: {win_label} ({total} điểm)",
                description=(
                    f"Xí ngầu: **{d_str}** • Tổng Pot: **{fmt_coins(total_pot)}**{rake_note}\n"
                    f"Phe **{win_label}** chiến thắng! Mỗi người nhận khoảng **{fmt_coins(share)}**.\n\n"
                    f"**Người thắng:** {winner_mentions}"
                ),
                color=Theme.GOLD,
            )
            await msg.edit(embed=result_embed, view=lobby)
        finally:
            self.active_channels.discard(inter.channel.id)
            if not settled:
                await asyncio.to_thread(
                    self.db.escrow_refund, inter.guild.id, match_id, "taixiu_pvp", reason="error_refund"
                )


def setup(bot: commands.Bot):
    bot.add_cog(CasinoPvP(bot))
