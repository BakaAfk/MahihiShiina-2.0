"""Casino PvE Games: Blackjack, Slots, Tài Xỉu (Sic Bo), Coinflip, Dice, and 4x4 Mines."""

from __future__ import annotations

import asyncio
import random

import disnake
from disnake.ext import commands

import config
from cogs.Casino.game_logic import (
    Card,
    check_casino_allowed,
    create_deck,
    evaluate_slots,
    evaluate_taixiu,
    format_hand,
    hand_value,
    is_natural_blackjack,
    mines_multiplier,
    roll_taixiu,
    spin_slots,
)
from utils.audit_logger import emit_log
from utils.economy_db import EconomyError, fmt_coins, get_economy_db
from utils.ui import Theme, make_embed, send_error, warning_embed


# --- Interactive Blackjack View ---

class BlackjackView(disnake.ui.View):
    def __init__(
        self,
        bot: commands.Bot,
        guild_id: int,
        channel_id: int,
        user: disnake.Member,
        match_id: int,
        bet: int,
        deck: list[Card],
        player_hand: list[Card],
        dealer_hand: list[Card],
        active_users: set[int],
    ):
        super().__init__(timeout=60.0)
        self.bot = bot
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.user = user
        self.match_id = match_id
        self.bet = bet
        self.deck = deck
        self.player_hand = player_hand
        self.dealer_hand = dealer_hand
        self.active_users = active_users
        self.finished = False
        self.message: disnake.Message | None = None

    def _disable_all(self):
        for child in self.children:
            if isinstance(child, disnake.ui.Button):
                child.disabled = True

    def build_embed(self, *, status_text: str | None = None, color: int = Theme.GAME, reveal_dealer: bool = False) -> disnake.Embed:
        p_val = hand_value(self.player_hand)
        d_val_txt = str(hand_value(self.dealer_hand)) if reveal_dealer else f"{self.dealer_hand[0].bj_value}+?"
        embed = make_embed(
            title="Blackjack (Xì Dách) — PvE",
            description=status_text or f"Cược hiện tại: **{fmt_coins(self.bet)}** • Chọn **Rút bài**, **Dừng** hoặc **Gấp đôi**.",
            color=color,
            author=self.user,
        )
        embed.add_field(
            name=f"Bài của bạn ({p_val} điểm)",
            value=format_hand(self.player_hand),
            inline=True,
        )
        embed.add_field(
            name=f"Bài Nhà cái ({d_val_txt} điểm)",
            value=format_hand(self.dealer_hand, hide_second=not reveal_dealer),
            inline=True,
        )
        return embed

    async def _finish(self, interaction: disnake.MessageInteraction | None, *, busted: bool = False):
        if self.finished:
            return
        self.finished = True
        self._disable_all()
        self.active_users.discard(self.user.id)

        p_val = hand_value(self.player_hand)
        if not busted:
            while hand_value(self.dealer_hand) < 17 and self.deck:
                self.dealer_hand.append(self.deck.pop())
        d_val = hand_value(self.dealer_hand)

        won = False
        if busted or p_val > 21:
            payout = 0
            color = Theme.ERROR
            outcome = f"Quắc ({p_val} điểm)! Bạn thua **{fmt_coins(self.bet)}**."
        elif d_val > 21 or p_val > d_val:
            payout = self.bet * 2
            won = True
            color = Theme.SUCCESS
            outcome = f"Bạn thắng! Nhận **{fmt_coins(payout)}** (lãi **+{fmt_coins(self.bet)}**)."
        elif p_val == d_val:
            payout = self.bet
            color = Theme.INFO
            outcome = f"Hòa ({p_val} - {d_val})! Hoàn lại **{fmt_coins(self.bet)}**."
        else:
            payout = 0
            color = Theme.ERROR
            outcome = f"Nhà cái thắng ({d_val} vs {p_val}). Bạn thua **{fmt_coins(self.bet)}**."

        db = get_economy_db()
        wallet = await asyncio.to_thread(
            db.settle_pve_match,
            self.guild_id,
            self.user.id,
            self.match_id,
            "blackjack",
            total_wagered=self.bet,
            payout=payout,
            won=won,
            details={"player": [str(c) for c in self.player_hand], "dealer": [str(c) for c in self.dealer_hand]},
        )
        embed = self.build_embed(status_text=f"{outcome}\nVí hiện tại: **{fmt_coins(wallet['balance'])}**", color=color, reveal_dealer=True)
        if interaction is not None:
            await interaction.response.edit_message(embed=embed, view=self)
        elif self.message is not None:
            try:
                await self.message.edit(embed=embed, view=self)
            except (disnake.Forbidden, disnake.HTTPException):
                pass
        self.stop()

        big_threshold = int(config.get_nested("CASINO_CONFIG.big_win_log_threshold", 5000) or 5000)
        if won and (payout - self.bet) >= big_threshold:
            await emit_log(
                self.bot,
                guild_id=self.guild_id,
                category="economy",
                action="casino_big_win",
                level="info",
                actor=self.user,
                channel_id=self.channel_id,
                title="Thắng lớn tại Blackjack",
                summary=f"{self.user.display_name} thắng {fmt_coins(payout)} (cược {fmt_coins(self.bet)}) tại Blackjack.",
                details={"game": "blackjack", "bet": self.bet, "payout": payout},
                respect_ignore_user=False,
            )

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.user.id:
            await interaction.response.send_message(
                embed=warning_embed("Không phải bàn của bạn", "Hãy tự mở bàn bằng `/blackjack`.", use_now=False),
                ephemeral=True,
            )
            return False
        return True

    async def on_timeout(self):
        if not self.finished:
            await self._finish(None, busted=False)

    @disnake.ui.button(label="Rút bài (Hit)", style=disnake.ButtonStyle.primary)
    async def hit_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        self.double_btn.disabled = True
        self.player_hand.append(self.deck.pop())
        p_val = hand_value(self.player_hand)
        if p_val >= 21:
            await self._finish(interaction, busted=(p_val > 21))
        else:
            await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @disnake.ui.button(label="Dừng (Stand)", style=disnake.ButtonStyle.secondary)
    async def stand_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        await self._finish(interaction, busted=False)

    @disnake.ui.button(label="Gấp đôi (Double)", style=disnake.ButtonStyle.success)
    async def double_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        db = get_economy_db()
        try:
            await asyncio.to_thread(db.add_pve_wager, self.guild_id, self.user.id, self.match_id, "blackjack", self.bet)
        except EconomyError as exc:
            await interaction.response.send_message(
                embed=warning_embed("Không thể gấp đôi", str(exc), use_now=False),
                ephemeral=True,
            )
            return
        self.bet *= 2
        self.player_hand.append(self.deck.pop())
        p_val = hand_value(self.player_hand)
        await self._finish(interaction, busted=(p_val > 21))


# --- Interactive 4x4 Mines View ---

class MinesTileButton(disnake.ui.Button):
    def __init__(self, idx: int, row: int):
        super().__init__(label="?", style=disnake.ButtonStyle.secondary, row=row, custom_id=f"mines_tile_{idx}")
        self.idx = idx

    async def callback(self, interaction: disnake.MessageInteraction):
        view: MinesView = self.view
        await view.handle_tile_click(self.idx, interaction)


class MinesCashoutButton(disnake.ui.Button):
    def __init__(self):
        super().__init__(label="Rút tiền (Chưa mở ô nào)", style=disnake.ButtonStyle.success, row=4, disabled=True)

    async def callback(self, interaction: disnake.MessageInteraction):
        view: MinesView = self.view
        await view.handle_cashout(interaction)


class MinesView(disnake.ui.View):
    def __init__(
        self,
        bot: commands.Bot,
        guild_id: int,
        channel_id: int,
        user: disnake.Member,
        match_id: int,
        bet: int,
        bombs: int,
        active_users: set[int],
    ):
        super().__init__(timeout=90.0)
        self.bot = bot
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.user = user
        self.match_id = match_id
        self.bet = bet
        self.bombs = bombs
        self.bomb_indices = set(random.sample(range(16), bombs))
        self.revealed: set[int] = set()
        self.active_users = active_users
        self.finished = False
        self.message: disnake.Message | None = None

        self.tile_buttons: list[MinesTileButton] = []
        for idx in range(16):
            btn = MinesTileButton(idx, row=idx // 4)
            self.tile_buttons.append(btn)
            self.add_item(btn)
        self.cashout_btn = MinesCashoutButton()
        self.add_item(self.cashout_btn)

    def current_payout(self) -> tuple[float, int]:
        mult = mines_multiplier(len(self.revealed), self.bombs)
        return mult, int(round(self.bet * mult)) if self.revealed else 0

    def _reveal_board(self, exploded_idx: int | None = None):
        for idx, btn in enumerate(self.tile_buttons):
            btn.disabled = True
            if idx == exploded_idx:
                btn.label = "BOOM"
                btn.style = disnake.ButtonStyle.danger
            elif idx in self.bomb_indices:
                btn.label = "X"
                btn.style = disnake.ButtonStyle.danger if exploded_idx is None else disnake.ButtonStyle.secondary
            elif idx in self.revealed:
                btn.label = "OK"
                btn.style = disnake.ButtonStyle.success
            else:
                btn.label = "-"
                btn.style = disnake.ButtonStyle.secondary
        self.cashout_btn.disabled = True

    def build_embed(self, *, status: str | None = None, color: int = Theme.GAME) -> disnake.Embed:
        mult, pot = self.current_payout()
        next_mult = mines_multiplier(len(self.revealed) + 1, self.bombs)
        embed = make_embed(
            title=f"Mines (4x4) — {self.bombs} Bom",
            description=status or (
                f"Cược: **{fmt_coins(self.bet)}** • Đã mở: **{len(self.revealed)}/{16 - self.bombs}** ô an toàn\n"
                f"Hệ số hiện tại: **`x{mult:.2f}`** (`{fmt_coins(pot)}`) • Ô kế tiếp: **`x{next_mult:.2f}`**"
            ),
            color=color,
            author=self.user,
        )
        return embed

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.user.id:
            await interaction.response.send_message(
                embed=warning_embed("Không phải bàn của bạn", "Hãy tự mở bàn bằng `/mines`.", use_now=False),
                ephemeral=True,
            )
            return False
        return True

    async def handle_tile_click(self, idx: int, interaction: disnake.MessageInteraction):
        if self.finished or idx in self.revealed:
            return

        if idx in self.bomb_indices:
            self.finished = True
            self.active_users.discard(self.user.id)
            self._reveal_board(exploded_idx=idx)
            wallet = await asyncio.to_thread(
                get_economy_db().settle_pve_match,
                self.guild_id,
                self.user.id,
                self.match_id,
                "mines",
                total_wagered=self.bet,
                payout=0,
                won=False,
                details={"bombs": self.bombs, "revealed": len(self.revealed), "hit_bomb": idx},
            )
            embed = self.build_embed(
                status=f"Bạn đã dẫm trúng bom ở ô `#{idx + 1}`! Mất **{fmt_coins(self.bet)}**.\nVí hiện tại: **{fmt_coins(wallet['balance'])}**",
                color=Theme.ERROR,
            )
            await interaction.response.edit_message(embed=embed, view=self)
            self.stop()
            return

        self.revealed.add(idx)
        btn = self.tile_buttons[idx]
        btn.label = "OK"
        btn.style = disnake.ButtonStyle.success
        btn.disabled = True

        # Check if all safe cells cleared
        if len(self.revealed) >= (16 - self.bombs):
            await self.handle_cashout(interaction)
            return

        mult, pot = self.current_payout()
        self.cashout_btn.disabled = False
        self.cashout_btn.label = f"Rút tiền ({fmt_coins(pot)} • x{mult:.2f})"
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    async def handle_cashout(self, interaction: disnake.MessageInteraction | None):
        if self.finished:
            return
        self.finished = True
        self.active_users.discard(self.user.id)
        self._reveal_board()

        mult, payout = self.current_payout()
        won = payout > self.bet
        wallet = await asyncio.to_thread(
            get_economy_db().settle_pve_match,
            self.guild_id,
            self.user.id,
            self.match_id,
            "mines",
            total_wagered=self.bet,
            payout=payout,
            won=won,
            details={"bombs": self.bombs, "revealed": len(self.revealed), "multiplier": mult},
        )
        if payout > 0:
            msg = (
                f"Rút tiền thành công tại hệ số **`x{mult:.2f}`**! Nhận **{fmt_coins(payout)}** "
                f"(lãi **+{fmt_coins(payout - self.bet)}**).\nVí hiện tại: **{fmt_coins(wallet['balance'])}**"
            )
            color = Theme.SUCCESS
        else:
            msg = f"Hết giờ mà chưa mở ô nào — mất cược **{fmt_coins(self.bet)}**.\nVí hiện tại: **{fmt_coins(wallet['balance'])}**"
            color = Theme.ERROR

        embed = self.build_embed(status=msg, color=color)
        if interaction is not None:
            await interaction.response.edit_message(embed=embed, view=self)
        elif self.message is not None:
            try:
                await self.message.edit(embed=embed, view=self)
            except (disnake.Forbidden, disnake.HTTPException):
                pass
        self.stop()

        big_threshold = int(config.get_nested("CASINO_CONFIG.big_win_log_threshold", 5000) or 5000)
        if won and (payout - self.bet) >= big_threshold:
            await emit_log(
                self.bot,
                guild_id=self.guild_id,
                category="economy",
                action="casino_big_win",
                level="info",
                actor=self.user,
                channel_id=self.channel_id,
                title="Thắng lớn tại Mines",
                summary=f"{self.user.display_name} rút {fmt_coins(payout)} (x{mult:.2f}, {self.bombs} bom) tại Mines.",
                details={"game": "mines", "bet": self.bet, "payout": payout, "multiplier": mult},
                respect_ignore_user=False,
            )

    async def on_timeout(self):
        if not self.finished:
            await self.handle_cashout(None)


# --- Slots Replay View ---

class SlotsReplayView(disnake.ui.View):
    def __init__(self, cog: "CasinoPvE", user_id: int, bet: int):
        super().__init__(timeout=45.0)
        self.cog = cog
        self.user_id = user_id
        self.bet = bet

    @disnake.ui.button(label="Quay lại (Cùng mức cược)", style=disnake.ButtonStyle.primary)
    async def replay_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        if interaction.author.id != self.user_id:
            await interaction.response.send_message(
                embed=warning_embed("Không phải máy của bạn", "Hãy tự chạy `/slots`.", use_now=False),
                ephemeral=True,
            )
            return
        err = check_casino_allowed(interaction, mode="pve", game_key="slots", bet=self.bet)
        if err:
            await interaction.response.send_message(embed=warning_embed("Không thể quay", err, use_now=False), ephemeral=True)
            return

        reels = spin_slots()
        payout, mult, label = evaluate_slots(reels, self.bet)
        try:
            res = await asyncio.to_thread(
                self.cog.db.play_instant_pve,
                interaction.guild.id,
                interaction.author.id,
                "slots",
                bet=self.bet,
                payout=payout,
                won=payout > 0,
                details={"reels": [r[0] for r in reels], "multiplier": mult},
            )
        except EconomyError as exc:
            await interaction.response.send_message(embed=warning_embed("Không đủ tiền", str(exc), use_now=False), ephemeral=True)
            return

        embed = self.cog._build_slots_embed(interaction.author, reels, self.bet, payout, mult, label, res["balance"])
        await interaction.response.edit_message(embed=embed, view=self)


class CasinoPvE(commands.Cog):
    """PvE Casino games using the server economy."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.db = get_economy_db()
        self.active_users: set[int] = set()

    def _build_slots_embed(self, author, reels, bet: int, payout: int, mult: float, label: str, balance: int) -> disnake.Embed:
        line = "  |  ".join(r[1] for r in reels)
        won = payout > 0
        net = payout - bet
        net_txt = f"+{fmt_coins(net)}" if net >= 0 else fmt_coins(net)
        embed = make_embed(
            title="Slots Machine — PvE",
            description=(
                f"```text\n[  {line}  ]\n```\n"
                f"**{label}**\n"
                f"Cược: **{fmt_coins(bet)}** • Trả thưởng: **{fmt_coins(payout)}** (`{net_txt}`)"
            ),
            color=Theme.SUCCESS if won else Theme.ERROR,
            author=author,
            footer=f"Ví hiện tại: {fmt_coins(balance)} • [7]x25 | [DM]x12 | [BL]x6 | [GR]x4 | [LM]x3 | [CH]x2.5",
        )
        return embed

    async def _run_blackjack(self, inter: disnake.ApplicationCommandInteraction, bet: int):
        err = check_casino_allowed(inter, mode="pve", game_key="blackjack", bet=bet)
        if err:
            await send_error(inter, err)
            return
        if inter.author.id in self.active_users:
            await send_error(inter, "Bạn đang có một bàn PvE khác chưa kết thúc. Hãy hoàn tất bàn cũ trước.")
            return

        try:
            placed = await asyncio.to_thread(self.db.place_pve_bet, inter.guild.id, inter.author.id, "blackjack", bet)
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return

        deck = create_deck()
        player_hand = [deck.pop(), deck.pop()]
        dealer_hand = [deck.pop(), deck.pop()]
        match_id = placed["match_id"]

        # Check immediate natural Blackjack
        p_bj = is_natural_blackjack(player_hand)
        d_bj = is_natural_blackjack(dealer_hand)
        if p_bj or d_bj:
            bj_mult = float(config.get_nested("CASINO_CONFIG.blackjack_natural_payout", 1.5) or 1.5)
            if p_bj and not d_bj:
                payout = int(round(bet * (1.0 + bj_mult)))
                won = True
                color = Theme.GOLD
                outcome = f"**NATURAL BLACKJACK!** Bạn nhận **{fmt_coins(payout)}** (`x{1 + bj_mult:.1f}`)."
            elif p_bj and d_bj:
                payout = bet
                won = False
                color = Theme.INFO
                outcome = f"Cả hai cùng Blackjack — Hòa! Hoàn lại **{fmt_coins(bet)}**."
            else:
                payout = 0
                won = False
                color = Theme.ERROR
                outcome = f"Nhà cái có Natural Blackjack! Bạn thua **{fmt_coins(bet)}**."

            wallet = await asyncio.to_thread(
                self.db.settle_pve_match,
                inter.guild.id,
                inter.author.id,
                match_id,
                "blackjack",
                total_wagered=bet,
                payout=payout,
                won=won,
                details={"natural_bj": True, "player": [str(c) for c in player_hand], "dealer": [str(c) for c in dealer_hand]},
            )
            embed = make_embed(
                title="Blackjack (Xì Dách) — PvE",
                description=f"{outcome}\nVí hiện tại: **{fmt_coins(wallet['balance'])}**",
                color=color,
                author=inter.author,
            )
            embed.add_field(name=f"Bài của bạn ({hand_value(player_hand)})", value=format_hand(player_hand), inline=True)
            embed.add_field(name=f"Bài Nhà cái ({hand_value(dealer_hand)})", value=format_hand(dealer_hand), inline=True)
            await inter.response.send_message(embed=embed)
            return

        self.active_users.add(inter.author.id)
        view = BlackjackView(
            self.bot, inter.guild.id, inter.channel.id, inter.author, match_id, bet, deck, player_hand, dealer_hand, self.active_users
        )
        await inter.response.send_message(embed=view.build_embed(), view=view)
        view.message = await inter.original_message()

    @commands.slash_command(name="blackjack", description="Chơi Blackjack (Xì Dách) với Nhà cái")
    async def blackjack(
        self,
        inter: disnake.ApplicationCommandInteraction,
        bet: int = commands.Param(ge=1, description="Số coin đặt cược"),
    ):
        await self._run_blackjack(inter, bet)

    @commands.slash_command(name="bj", description="Alias của /blackjack — Chơi Blackjack PvE")
    async def bj(
        self,
        inter: disnake.ApplicationCommandInteraction,
        bet: int = commands.Param(ge=1, description="Số coin đặt cược"),
    ):
        await self._run_blackjack(inter, bet)

    @commands.slash_command(name="slots", description="Quay máy Slots 3 cuộn nhận thưởng tối đa x25")
    async def slots(
        self,
        inter: disnake.ApplicationCommandInteraction,
        bet: int = commands.Param(ge=1, description="Số coin đặt cược"),
    ):
        err = check_casino_allowed(inter, mode="pve", game_key="slots", bet=bet)
        if err:
            await send_error(inter, err)
            return

        reels = spin_slots()
        payout, mult, label = evaluate_slots(reels, bet)
        try:
            res = await asyncio.to_thread(
                self.db.play_instant_pve,
                inter.guild.id,
                inter.author.id,
                "slots",
                bet=bet,
                payout=payout,
                won=payout > 0,
                details={"reels": [r[0] for r in reels], "multiplier": mult},
            )
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return

        embed = self._build_slots_embed(inter.author, reels, bet, payout, mult, label, res["balance"])
        view = SlotsReplayView(self, inter.author.id, bet)
        await inter.response.send_message(embed=embed, view=view)

        big_threshold = int(config.get_nested("CASINO_CONFIG.big_win_log_threshold", 5000) or 5000)
        if (payout - bet) >= big_threshold:
            await emit_log(
                self.bot,
                guild_id=inter.guild.id,
                category="economy",
                action="casino_big_win",
                level="info",
                actor=inter.author,
                channel=inter.channel,
                title="Nổ hũ Slots",
                summary=f"{inter.author.display_name} trúng {fmt_coins(payout)} (x{mult}) tại Slots!",
                details={"game": "slots", "bet": bet, "payout": payout, "reels": [r[0] for r in reels]},
                respect_ignore_user=False,
            )

    @commands.slash_command(name="taixiu", description="Đặt cược Tài Xỉu (Sic Bo 3 xí ngầu) với Nhà cái")
    async def taixiu(
        self,
        inter: disnake.ApplicationCommandInteraction,
        bet: int = commands.Param(ge=1, description="Số coin đặt cược"),
        choice: str = commands.Param(
            choices={
                "Tài (11-17) [x2]": "tai",
                "Xỉu (4-10) [x2]": "xiu",
                "Chẵn [x2]": "chan",
                "Lẻ [x2]": "le",
                "Bộ ba đồng nhất [x25]": "triple",
            },
            description="Cửa đặt cược",
        ),
    ):
        err = check_casino_allowed(inter, mode="pve", game_key="taixiu", bet=bet)
        if err:
            await send_error(inter, err)
            return

        dice = roll_taixiu()
        payout, won, msg = evaluate_taixiu(dice, choice, bet)
        try:
            res = await asyncio.to_thread(
                self.db.play_instant_pve,
                inter.guild.id,
                inter.author.id,
                "taixiu",
                bet=bet,
                payout=payout,
                won=won,
                details={"dice": list(dice), "choice": choice},
            )
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return

        d_str = " • ".join(f"[{d}]" for d in dice)
        embed = make_embed(
            title="Tài Xỉu (Sic Bo) — PvE",
            description=(
                f"Kết quả xí ngầu: **{d_str}** (Tổng **{sum(dice)}**)\n"
                f"{msg}\n"
                f"Cược: **{fmt_coins(bet)}** • Nhận: **{fmt_coins(payout)}**"
            ),
            color=Theme.SUCCESS if won else Theme.ERROR,
            author=inter.author,
            footer=f"Ví hiện tại: {fmt_coins(res['balance'])}",
        )
        await inter.response.send_message(embed=embed)

    async def _run_coinflip(self, inter: disnake.ApplicationCommandInteraction, bet: int, side: str):
        err = check_casino_allowed(inter, mode="pve", game_key="coinflip", bet=bet)
        if err:
            await send_error(inter, err)
            return

        rolled = random.choice(["heads", "tails"])
        won = rolled == side
        payout = bet * 2 if won else 0
        try:
            res = await asyncio.to_thread(
                self.db.play_instant_pve,
                inter.guild.id,
                inter.author.id,
                "coinflip",
                bet=bet,
                payout=payout,
                won=won,
                details={"choice": side, "rolled": rolled},
            )
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return

        label = {"heads": "Ngửa (Heads)", "tails": "Sấp (Tails)"}
        embed = make_embed(
            title="Tung đồng xu (Coinflip) — PvE",
            description=(
                f"Đồng xu rơi mặt: **{label[rolled]}** (bạn chọn **{label[side]}**)\n"
                + (f"Bạn thắng **{fmt_coins(payout)}** (lãi **+{fmt_coins(bet)}**)!" if won else f"Bạn thua **{fmt_coins(bet)}**.")
            ),
            color=Theme.SUCCESS if won else Theme.ERROR,
            author=inter.author,
            footer=f"Ví hiện tại: {fmt_coins(res['balance'])}",
        )
        await inter.response.send_message(embed=embed)

    @commands.slash_command(name="coinflip", description="Tung đồng xu Sấp/Ngửa x2 tiền cược")
    async def coinflip(
        self,
        inter: disnake.ApplicationCommandInteraction,
        bet: int = commands.Param(ge=1, description="Số coin đặt cược"),
        side: str = commands.Param(choices={"Ngửa (Heads)": "heads", "Sấp (Tails)": "tails"}, description="Chọn mặt"),
    ):
        await self._run_coinflip(inter, bet, side)

    @commands.slash_command(name="cf", description="Alias của /coinflip — Tung đồng xu PvE")
    async def cf(
        self,
        inter: disnake.ApplicationCommandInteraction,
        bet: int = commands.Param(ge=1, description="Số coin đặt cược"),
        side: str = commands.Param(choices={"Ngửa (Heads)": "heads", "Sấp (Tails)": "tails"}, description="Chọn mặt"),
    ):
        await self._run_coinflip(inter, bet, side)

    @commands.slash_command(name="dice", description="Đổ xí ngầu 1-6 (đoán Cao/Thấp x2 hoặc đoán chính xác số x5)")
    async def dice(
        self,
        inter: disnake.ApplicationCommandInteraction,
        bet: int = commands.Param(ge=1, description="Số coin đặt cược"),
        guess: str = commands.Param(
            choices={
                "Cao (4-6) [x2]": "high",
                "Thấp (1-3) [x2]": "low",
                "Số 1 [x5]": "1",
                "Số 2 [x5]": "2",
                "Số 3 [x5]": "3",
                "Số 4 [x5]": "4",
                "Số 5 [x5]": "5",
                "Số 6 [x5]": "6",
            },
            description="Cửa đặt cược",
        ),
    ):
        err = check_casino_allowed(inter, mode="pve", game_key="dice", bet=bet)
        if err:
            await send_error(inter, err)
            return

        rolled = random.randint(1, 6)
        if guess == "high":
            won = rolled >= 4
            payout = bet * 2 if won else 0
        elif guess == "low":
            won = rolled <= 3
            payout = bet * 2 if won else 0
        else:
            won = rolled == int(guess)
            payout = bet * 5 if won else 0

        try:
            res = await asyncio.to_thread(
                self.db.play_instant_pve,
                inter.guild.id,
                inter.author.id,
                "dice",
                bet=bet,
                payout=payout,
                won=won,
                details={"guess": guess, "rolled": rolled},
            )
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return

        embed = make_embed(
            title="Xí ngầu (Dice) — PvE",
            description=(
                f"Xí ngầu lăn ra số **`{rolled}`** (bạn đặt `{guess}`)\n"
                + (f"Bạn thắng **{fmt_coins(payout)}**!" if won else f"Bạn thua **{fmt_coins(bet)}**.")
            ),
            color=Theme.SUCCESS if won else Theme.ERROR,
            author=inter.author,
            footer=f"Ví hiện tại: {fmt_coins(res['balance'])}",
        )
        await inter.response.send_message(embed=embed)

    @commands.slash_command(name="mines", description="Chơi dò mìn Mines 4x4 — Mở ô an toàn tăng hệ số, rút tiền bất cứ lúc nào")
    async def mines(
        self,
        inter: disnake.ApplicationCommandInteraction,
        bet: int = commands.Param(ge=1, description="Số coin đặt cược"),
        bombs: int = commands.Param(default=3, ge=2, le=12, description="Số bom ẩn trong bàn 4x4 (2-12, mặc định 3)"),
    ):
        err = check_casino_allowed(inter, mode="pve", game_key="mines", bet=bet)
        if err:
            await send_error(inter, err)
            return
        if inter.author.id in self.active_users:
            await send_error(inter, "Bạn đang có một bàn PvE khác chưa kết thúc. Hãy hoàn tất bàn cũ trước.")
            return

        try:
            placed = await asyncio.to_thread(self.db.place_pve_bet, inter.guild.id, inter.author.id, "mines", bet)
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return

        self.active_users.add(inter.author.id)
        view = MinesView(
            self.bot, inter.guild.id, inter.channel.id, inter.author, placed["match_id"], bet, bombs, self.active_users
        )
        await inter.response.send_message(embed=view.build_embed(), view=view)
        view.message = await inter.original_message()


def setup(bot: commands.Bot):
    bot.add_cog(CasinoPvE(bot))
