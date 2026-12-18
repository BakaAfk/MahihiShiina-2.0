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
    format_hand,
    hand_value,
    is_natural_blackjack,
    mines_multiplier,
    spin_slots,
)
from cogs.Economy.stories import announce_story_unlocks, format_story_pve_note
from utils.audit_logger import emit_log
from utils.economy_db import EconomyError, fmt_coins, get_economy_db
from utils.ui import Theme, disable_all_buttons, make_embed, send_error, warning_embed


def _insurance_note(res: dict) -> str:
    refund = int(res.get("insurance_refund", 0) or 0)
    if refund <= 0:
        return ""
    label = res.get("insurance_label") or "Bảo hiểm Casino"
    return f"\n🛡️ **{label}**: Hoàn lại **+{fmt_coins(refund)}**!"


def _story_note(res: dict) -> str:
    note = format_story_pve_note(res)
    if not note or not note.strip():
        return ""
    return note if note.startswith("\n") else f"\n{note}"


def _resolve_channel(bot, channel_id: int | None, interaction=None, message=None):
    if interaction is not None:
        ch = getattr(interaction, "channel", None)
        if ch is not None:
            return ch
    if message is not None:
        ch = getattr(message, "channel", None)
        if ch is not None:
            return ch
    if bot is not None and channel_id is not None:
        get_channel = getattr(bot, "get_channel", None)
        if callable(get_channel):
            return get_channel(channel_id)
    return None


# --- Interactive Blackjack Views ---

class BlackjackPostGameView(disnake.ui.View):
    def __init__(self, cog: "CasinoPvE", user_id: int, base_bet: int):
        super().__init__(timeout=90.0)
        self.cog = cog
        self.user_id = user_id
        self.base_bet = base_bet
        self.replay_btn.label = f"Chơi lại ({fmt_coins(base_bet)})"
        self.double_replay_btn.label = f"Cược x2 ({fmt_coins(base_bet * 2)})"

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.user_id:
            await interaction.response.send_message(
                embed=warning_embed("Không phải bàn của bạn", "Hãy tự mở bàn bằng `/blackjack`.", use_now=False),
                ephemeral=True,
            )
            return False
        return True

    @disnake.ui.button(label="Chơi lại", style=disnake.ButtonStyle.primary)
    async def replay_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        self.stop()
        await self.cog._start_blackjack_from_interaction(interaction, self.base_bet, via_component=True)

    @disnake.ui.button(label="Cược x2", style=disnake.ButtonStyle.success)
    async def double_replay_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        self.stop()
        await self.cog._start_blackjack_from_interaction(interaction, self.base_bet * 2, via_component=True)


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
        cog: "CasinoPvE | None" = None,
    ):
        super().__init__(timeout=60.0)
        self.bot = bot
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.user = user
        self.match_id = match_id
        self.base_bet = bet
        self.bet = bet
        self.insurance_bet = 0
        self.insurance_resolved = False
        self.deck = deck
        self.player_hand = player_hand
        self.dealer_hand = dealer_hand
        self.active_users = active_users
        self.cog = cog
        self.finished = False
        self.message: disnake.Message | None = None
        if self.dealer_hand[0].rank != "A":
            self.remove_item(self.insurance_btn)
        else:
            self.insurance_btn.label = f"Bảo hiểm ({fmt_coins(max(1, self.base_bet // 2))})"

    def _disable_all(self):
        disable_all_buttons(self)

    def build_embed(self, *, status_text: str | None = None, color: int = Theme.GAME, reveal_dealer: bool = False) -> disnake.Embed:
        p_val = hand_value(self.player_hand)
        d_val_txt = str(hand_value(self.dealer_hand)) if reveal_dealer else f"{self.dealer_hand[0].bj_value}+?"
        default_hint = f"Cược hiện tại: **{fmt_coins(self.bet)}**"
        if self.insurance_bet > 0:
            default_hint += f" (Bảo hiểm: **{fmt_coins(self.insurance_bet)}**)"
        default_hint += " • Chọn hành động bên dưới."
        embed = make_embed(
            title="Blackjack (Xì Dách) — PvE",
            description=status_text or default_hint,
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

    async def _finish(
        self,
        interaction: disnake.MessageInteraction | None,
        *,
        busted: bool = False,
        surrendered: bool = False,
        dealer_bj: bool = False,
    ):
        if self.finished:
            return
        self.finished = True
        self._disable_all()
        orig_channel = _resolve_channel(self.bot, self.channel_id, interaction=interaction, message=self.message)

        try:
            p_val = hand_value(self.player_hand)
            if not busted and not surrendered and not dealer_bj:
                # Reveal dealer's hole card first
                flip_embed = self.build_embed(
                    status_text=f"Cược: **{fmt_coins(self.bet)}** • Nhà cái lật lá bài úp...",
                    color=Theme.INFO,
                    reveal_dealer=True,
                )
                if interaction is not None:
                    await interaction.response.edit_message(embed=flip_embed, view=self)
                    msg = interaction.message
                else:
                    msg = self.message
                    if msg is not None:
                        try:
                            await msg.edit(embed=flip_embed, view=self)
                        except (disnake.Forbidden, disnake.HTTPException):
                            pass

                await asyncio.sleep(0.85)
                while hand_value(self.dealer_hand) < 17 and self.deck:
                    drawn = self.deck.pop()
                    self.dealer_hand.append(drawn)
                    if msg is not None:
                        draw_embed = self.build_embed(
                            status_text=f"Nhà cái rút thêm **`{drawn}`** (hiện **{hand_value(self.dealer_hand)}** điểm)...",
                            color=Theme.INFO,
                            reveal_dealer=True,
                        )
                        try:
                            await msg.edit(embed=draw_embed, view=self)
                        except (disnake.Forbidden, disnake.HTTPException):
                            pass
                    await asyncio.sleep(0.85)
                interaction = None  # already responded above
            else:
                msg = interaction.message if interaction is not None else self.message

            d_val = hand_value(self.dealer_hand)
            total_wagered = self.bet + self.insurance_bet

            won = False
            if surrendered:
                payout = max(1, self.base_bet // 2)
                color = Theme.WARNING
                outcome = f"Bạn đã **Bỏ bài (Surrender)** — nhận lại 50% cược (**{fmt_coins(payout)}**)."
            elif dealer_bj:
                ins_payout = self.insurance_bet * 3 if self.insurance_bet > 0 else 0
                payout = ins_payout
                won = payout > total_wagered
                if self.insurance_bet > 0:
                    color = Theme.INFO
                    outcome = (
                        f"Nhà cái có **Natural Blackjack**! Cược chính thua, nhưng **Bảo hiểm x3** "
                        f"trả lại **{fmt_coins(ins_payout)}**."
                    )
                else:
                    color = Theme.ERROR
                    outcome = f"Nhà cái có **Natural Blackjack**! Bạn thua **{fmt_coins(self.bet)}**."
            elif busted or p_val > 21:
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

            is_push = bool(
                not won
                and not busted
                and p_val <= 21
                and not surrendered
                and not dealer_bj
                and p_val == d_val
            )
            db = get_economy_db()
            wallet = await asyncio.to_thread(
                db.settle_pve_match,
                self.guild_id,
                self.user.id,
                self.match_id,
                "blackjack",
                total_wagered=total_wagered,
                payout=payout,
                won=won,
                details={
                    "player": [str(c) for c in self.player_hand],
                    "dealer": [str(c) for c in self.dealer_hand],
                    "surrendered": surrendered,
                    "insurance_bet": self.insurance_bet,
                    "player_natural_bj": False,
                    "is_push": is_push,
                },
            )
            ins_txt = _insurance_note(wallet)
            story_txt = _story_note(wallet)
            embed = self.build_embed(
                status_text=f"{outcome}{ins_txt}{story_txt}\nVí hiện tại: **{fmt_coins(wallet['balance'])}**",
                color=color,
                reveal_dealer=True,
            )
            next_view: disnake.ui.View = BlackjackPostGameView(self.cog, self.user.id, self.base_bet) if self.cog is not None else self
            if interaction is not None:
                await interaction.response.edit_message(embed=embed, view=next_view)
            elif msg is not None:
                try:
                    await msg.edit(embed=embed, view=next_view)
                except (disnake.Forbidden, disnake.HTTPException):
                    pass
            self.stop()

            unlocks = wallet.get("story_unlocks") or []
            if unlocks:
                channel = orig_channel or _resolve_channel(self.bot, self.channel_id, message=msg or self.message)
                await announce_story_unlocks(
                    self.bot,
                    channel,
                    self.guild_id,
                    self.user,
                    unlocks,
                    source="blackjack",
                )

            story_win_bonus = int(wallet.get("story_win_bonus", 0) or 0)
            actual_payout = int(wallet.get("payout", payout + story_win_bonus))
            big_threshold = int(config.get_nested("CASINO_CONFIG.big_win_log_threshold", 5000) or 5000)
            if won and (actual_payout - self.bet) >= big_threshold:
                await emit_log(
                    self.bot,
                    guild_id=self.guild_id,
                    category="economy",
                    action="casino_big_win",
                    level="info",
                    actor=self.user,
                    channel_id=self.channel_id,
                    title="Thắng lớn tại Blackjack",
                    summary=f"{self.user.display_name} thắng {fmt_coins(actual_payout)} (cược {fmt_coins(self.bet)}) tại Blackjack.",
                    details={
                        "game": "blackjack",
                        "bet": self.bet,
                        "payout": actual_payout,
                        "story_win_bonus": story_win_bonus,
                    },
                    respect_ignore_user=False,
                )
        finally:
            self.active_users.discard(self.user.id)

    async def _check_dealer_bj_before_play(self, interaction: disnake.MessageInteraction) -> bool:
        if not self.insurance_resolved and self.dealer_hand[0].rank == "A":
            self.insurance_resolved = True
            if is_natural_blackjack(self.dealer_hand):
                await self._finish(interaction, dealer_bj=True)
                return True
        return False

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

    @disnake.ui.button(label="Rút bài (Hit)", style=disnake.ButtonStyle.primary, row=0)
    async def hit_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        if await self._check_dealer_bj_before_play(interaction):
            return
        self.double_btn.disabled = True
        self.surrender_btn.disabled = True
        if self.dealer_hand[0].rank == "A":
            self.insurance_btn.disabled = True
        self.player_hand.append(self.deck.pop())
        p_val = hand_value(self.player_hand)
        if p_val >= 21:
            await self._finish(interaction, busted=(p_val > 21))
        else:
            await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @disnake.ui.button(label="Dừng (Stand)", style=disnake.ButtonStyle.secondary, row=0)
    async def stand_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        if await self._check_dealer_bj_before_play(interaction):
            return
        await self._finish(interaction, busted=False)

    @disnake.ui.button(label="Gấp đôi (Double)", style=disnake.ButtonStyle.success, row=0)
    async def double_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        if await self._check_dealer_bj_before_play(interaction):
            return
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

    @disnake.ui.button(label="Bỏ bài (Hoàn 50%)", style=disnake.ButtonStyle.danger, row=1)
    async def surrender_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        if await self._check_dealer_bj_before_play(interaction):
            return
        await self._finish(interaction, surrendered=True)

    @disnake.ui.button(label="Bảo hiểm", style=disnake.ButtonStyle.secondary, row=1)
    async def insurance_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        if self.insurance_resolved:
            return
        ins_cost = max(1, self.base_bet // 2)
        db = get_economy_db()
        try:
            await asyncio.to_thread(db.add_pve_wager, self.guild_id, self.user.id, self.match_id, "blackjack", ins_cost)
        except EconomyError as exc:
            await interaction.response.send_message(
                embed=warning_embed("Không đủ coin mua Bảo hiểm", str(exc), use_now=False),
                ephemeral=True,
            )
            return
        self.insurance_bet = ins_cost
        self.insurance_resolved = True
        button.disabled = True
        if is_natural_blackjack(self.dealer_hand):
            await self._finish(interaction, dealer_bj=True)
            return
        await interaction.response.edit_message(
            embed=self.build_embed(
                status_text=(
                    f"Đã mua Bảo hiểm **{fmt_coins(ins_cost)}**. Nhà cái không có Blackjack!\n"
                    f"Cược chính: **{fmt_coins(self.bet)}** • Chọn **Rút bài**, **Dừng**, **Gấp đôi** hoặc **Bỏ bài**."
                ),
                color=Theme.INFO,
            ),
            view=self,
        )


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
                details={
                    "bombs": self.bombs,
                    "revealed": len(self.revealed),
                    "hit_bomb": idx,
                    "cleared_all": False,
                },
            )
            ins_txt = _insurance_note(wallet)
            story_txt = _story_note(wallet)
            embed = self.build_embed(
                status=f"Bạn đã dẫm trúng bom ở ô `#{idx + 1}`! Mất **{fmt_coins(self.bet)}**.{ins_txt}{story_txt}\nVí hiện tại: **{fmt_coins(wallet['balance'])}**",
                color=Theme.ERROR,
            )
            await interaction.response.edit_message(embed=embed, view=self)
            self.stop()
            unlocks = wallet.get("story_unlocks") or []
            if unlocks:
                channel = _resolve_channel(self.bot, self.channel_id, interaction=interaction, message=self.message)
                await announce_story_unlocks(
                    self.bot,
                    channel,
                    self.guild_id,
                    self.user,
                    unlocks,
                    source="mines",
                )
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
        cleared_all = len(self.revealed) >= (16 - self.bombs)
        wallet = await asyncio.to_thread(
            get_economy_db().settle_pve_match,
            self.guild_id,
            self.user.id,
            self.match_id,
            "mines",
            total_wagered=self.bet,
            payout=payout,
            won=won,
            details={
                "bombs": self.bombs,
                "revealed": len(self.revealed),
                "multiplier": mult,
                "cleared_all": cleared_all,
            },
        )
        ins_txt = _insurance_note(wallet)
        story_txt = _story_note(wallet)
        if payout > 0:
            msg = (
                f"Rút tiền thành công tại hệ số **`x{mult:.2f}`**! Nhận **{fmt_coins(payout)}** "
                f"(lãi **+{fmt_coins(payout - self.bet)}**).{ins_txt}{story_txt}\nVí hiện tại: **{fmt_coins(wallet['balance'])}**"
            )
            color = Theme.SUCCESS
        else:
            msg = f"Hết giờ mà chưa mở ô nào — mất cược **{fmt_coins(self.bet)}**.{ins_txt}{story_txt}\nVí hiện tại: **{fmt_coins(wallet['balance'])}**"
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

        unlocks = wallet.get("story_unlocks") or []
        if unlocks:
            channel = _resolve_channel(self.bot, self.channel_id, interaction=interaction, message=self.message)
            await announce_story_unlocks(
                self.bot,
                channel,
                self.guild_id,
                self.user,
                unlocks,
                source="mines",
            )

        story_win_bonus = int(wallet.get("story_win_bonus", 0) or 0)
        actual_payout = int(wallet.get("payout", payout + story_win_bonus))
        big_threshold = int(config.get_nested("CASINO_CONFIG.big_win_log_threshold", 5000) or 5000)
        if won and (actual_payout - self.bet) >= big_threshold:
            await emit_log(
                self.bot,
                guild_id=self.guild_id,
                category="economy",
                action="casino_big_win",
                level="info",
                actor=self.user,
                channel_id=self.channel_id,
                title="Thắng lớn tại Mines",
                summary=f"{self.user.display_name} rút {fmt_coins(actual_payout)} (x{mult:.2f}, {self.bombs} bom) tại Mines.",
                details={
                    "game": "mines",
                    "bet": self.bet,
                    "payout": actual_payout,
                    "story_win_bonus": story_win_bonus,
                    "multiplier": mult,
                },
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
        if interaction.author.id in self.cog.active_users:
            await interaction.response.send_message(
                embed=warning_embed("Đang trong lượt khác", "Hãy chờ ván hiện tại mở xong kết quả.", use_now=False),
                ephemeral=True,
            )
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

        self.cog.active_users.add(interaction.author.id)
        button.disabled = True
        msg = None
        try:
            f0 = self.cog._build_slots_step_embed(interaction.author, ["[ ? ]", "[ ? ]", "[ ? ]"], self.bet, "Đang kéo cần máy Slots...")
            await interaction.response.edit_message(embed=f0, view=self)
            msg = interaction.message

            await asyncio.sleep(0.85)
            f1 = self.cog._build_slots_step_embed(interaction.author, [reels[0][1], "[ ? ]", "[ ? ]"], self.bet, "Cuộn 1 đã dừng!")
            await msg.edit(embed=f1, view=self)

            await asyncio.sleep(0.85)
            same_two = reels[0][0] == reels[1][0]
            hint = "Đã trùng 2 ô đầu — hồi hộp chờ cuộn cuối!" if same_two else "Cuộn 2 đã dừng! Đang chờ cuộn cuối..."
            f2 = self.cog._build_slots_step_embed(interaction.author, [reels[0][1], reels[1][1], "[ ? ]"], self.bet, hint)
            await msg.edit(embed=f2, view=self)

            await asyncio.sleep(1.15 if same_two else 0.85)
            button.disabled = False
            final_embed = self.cog._build_slots_embed(
                interaction.author,
                reels,
                self.bet,
                payout,
                mult,
                label,
                res["balance"],
                insurance_note=_insurance_note(res),
                story_note=_story_note(res),
            )
            await msg.edit(embed=final_embed, view=self)
        finally:
            button.disabled = False
            self.cog.active_users.discard(interaction.author.id)

        unlocks = res.get("story_unlocks") or []
        if unlocks:
            channel = _resolve_channel(
                self.cog.bot,
                getattr(interaction.channel, "id", None),
                interaction=interaction,
                message=msg,
            )
            await announce_story_unlocks(
                self.cog.bot,
                channel,
                interaction.guild.id,
                interaction.author,
                unlocks,
                source="slots",
            )

        await self.cog._maybe_log_slots_win(
            interaction.guild.id,
            interaction.author,
            interaction.channel,
            self.bet,
            payout,
            mult,
            reels,
            story_win_bonus=int(res.get("story_win_bonus", 0) or 0),
        )


class CasinoPvE(commands.Cog):
    """PvE Casino games using the server economy."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.db = get_economy_db()
        self.active_users: set[int] = set()

    def _build_slots_step_embed(self, author, cells: list[str], bet: int, status_text: str) -> disnake.Embed:
        line = "  |  ".join(cells)
        return make_embed(
            title="Slots Machine — PvE",
            description=f"```text\n[  {line}  ]\n```\n*{status_text}*\nCược: **{fmt_coins(bet)}**",
            color=Theme.GAME,
            author=author,
            footer="[7]x25 | [DM]x12 | [BL]x6 | [GR]x4 | [LM]x3 | [CH]x2.5",
        )

    async def _maybe_log_slots_win(
        self,
        guild_id: int,
        author,
        channel,
        bet: int,
        payout: int,
        mult: float,
        reels,
        *,
        story_win_bonus: int = 0,
    ):
        bonus = max(0, int(story_win_bonus or 0))
        actual_payout = int(payout) + bonus
        big_threshold = int(config.get_nested("CASINO_CONFIG.big_win_log_threshold", 5000) or 5000)
        if (actual_payout - bet) >= big_threshold:
            await emit_log(
                self.bot,
                guild_id=guild_id,
                category="economy",
                action="casino_big_win",
                level="info",
                actor=author,
                channel=channel,
                title="Nổ hũ Slots",
                summary=f"{author.display_name} trúng {fmt_coins(actual_payout)} (x{mult}) tại Slots!",
                details={
                    "game": "slots",
                    "bet": bet,
                    "payout": actual_payout,
                    "story_win_bonus": bonus,
                    "reels": [r[0] for r in reels],
                },
                respect_ignore_user=False,
            )

    def _build_slots_embed(
        self,
        author,
        reels,
        bet: int,
        payout: int,
        mult: float,
        label: str,
        balance: int,
        *,
        insurance_note: str = "",
        story_note: str = "",
    ) -> disnake.Embed:
        line = "  |  ".join(r[1] for r in reels)
        won = payout > 0
        net = payout - bet
        net_txt = f"+{fmt_coins(net)}" if net >= 0 else fmt_coins(net)
        embed = make_embed(
            title="Slots Machine — PvE",
            description=(
                f"```text\n[  {line}  ]\n```\n"
                f"**{label}**\n"
                f"Cược: **{fmt_coins(bet)}** • Trả thưởng: **{fmt_coins(payout)}** (`{net_txt}`){insurance_note}{story_note}"
            ),
            color=Theme.SUCCESS if won else Theme.ERROR,
            author=author,
            footer=f"Ví hiện tại: {fmt_coins(balance)} • [7]x25 | [DM]x12 | [BL]x6 | [GR]x4 | [LM]x3 | [CH]x2.5",
        )
        return embed

    async def _start_blackjack_from_interaction(self, inter, bet: int, *, via_component: bool = False):
        err = check_casino_allowed(inter, mode="pve", game_key="blackjack", bet=bet)
        if err:
            if via_component:
                await inter.response.send_message(embed=warning_embed("Không hợp lệ", err, use_now=False), ephemeral=True)
            else:
                await send_error(inter, err)
            return
        if inter.author.id in self.active_users:
            msg = "Bạn đang có một bàn PvE khác chưa kết thúc. Hãy hoàn tất bàn cũ trước."
            if via_component:
                await inter.response.send_message(embed=warning_embed("Đang bận", msg, use_now=False), ephemeral=True)
            else:
                await send_error(inter, msg)
            return

        try:
            placed = await asyncio.to_thread(self.db.place_pve_bet, inter.guild.id, inter.author.id, "blackjack", bet)
        except EconomyError as exc:
            if via_component:
                await inter.response.send_message(embed=warning_embed("Không đủ tiền", str(exc), use_now=False), ephemeral=True)
            else:
                await send_error(inter, str(exc))
            return

        deck = create_deck()
        player_hand = [deck.pop(), deck.pop()]
        dealer_hand = [deck.pop(), deck.pop()]
        match_id = placed["match_id"]

        self.active_users.add(inter.author.id)
        try:
            # Card-by-card suspenseful initial deal
            f0 = make_embed(
                title="Blackjack (Xì Dách) — PvE",
                description=f"Cược: **{fmt_coins(bet)}** • Đang chia lá đầu tiên cho bạn...",
                color=Theme.GAME,
                author=inter.author,
            )
            f0.add_field(name=f"Bài của bạn ({player_hand[0].bj_value}+?)", value=f"`{player_hand[0]}` `??`", inline=True)
            f0.add_field(name="Bài Nhà cái (?)", value="`??` `??`", inline=True)
            if via_component:
                await inter.response.edit_message(embed=f0, view=None)
                orig_msg = inter.message
            else:
                await inter.response.send_message(embed=f0)
                orig_msg = await inter.original_message()

            await asyncio.sleep(0.55)
            f1 = make_embed(
                title="Blackjack (Xì Dách) — PvE",
                description=f"Cược: **{fmt_coins(bet)}** • Chia lá ngửa cho Nhà cái...",
                color=Theme.GAME,
                author=inter.author,
            )
            f1.add_field(name=f"Bài của bạn ({player_hand[0].bj_value}+?)", value=f"`{player_hand[0]}` `??`", inline=True)
            f1.add_field(name=f"Bài Nhà cái ({dealer_hand[0].bj_value}+?)", value=f"`{dealer_hand[0]}` `??`", inline=True)
            await orig_msg.edit(embed=f1)

            await asyncio.sleep(0.55)
            p_val = hand_value(player_hand)
            f2 = make_embed(
                title="Blackjack (Xì Dách) — PvE",
                description=f"Cược: **{fmt_coins(bet)}** • Hoàn tất chia bài...",
                color=Theme.GAME,
                author=inter.author,
            )
            f2.add_field(name=f"Bài của bạn ({p_val} điểm)", value=format_hand(player_hand), inline=True)
            f2.add_field(name=f"Bài Nhà cái ({dealer_hand[0].bj_value}+?)", value=format_hand(dealer_hand, hide_second=True), inline=True)
            await orig_msg.edit(embed=f2)
            await asyncio.sleep(0.55)

            p_bj = is_natural_blackjack(player_hand)
            d_bj = is_natural_blackjack(dealer_hand)
            # If Dealer shows Ace and player doesn't have Natural BJ, let player see Insurance button first!
            if p_bj or (d_bj and dealer_hand[0].rank != "A"):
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
                    details={
                        "natural_bj": True,
                        "player_natural_bj": bool(p_bj and not d_bj),
                        "is_push": bool(p_bj and d_bj),
                        "player": [str(c) for c in player_hand],
                        "dealer": [str(c) for c in dealer_hand],
                    },
                )
                embed = make_embed(
                    title="Blackjack (Xì Dách) — PvE",
                    description=f"{outcome}{_insurance_note(wallet)}{_story_note(wallet)}\nVí hiện tại: **{fmt_coins(wallet['balance'])}**",
                    color=color,
                    author=inter.author,
                )
                embed.add_field(name=f"Bài của bạn ({p_val} điểm)", value=format_hand(player_hand), inline=True)
                embed.add_field(name=f"Bài Nhà cái ({hand_value(dealer_hand)} điểm)", value=format_hand(dealer_hand), inline=True)
                post_view = BlackjackPostGameView(self, inter.author.id, bet)
                await orig_msg.edit(embed=embed, view=post_view)
                self.active_users.discard(inter.author.id)

                unlocks = wallet.get("story_unlocks") or []
                if unlocks:
                    channel = _resolve_channel(
                        self.bot,
                        getattr(inter.channel, "id", None),
                        interaction=inter,
                        message=orig_msg,
                    )
                    await announce_story_unlocks(
                        self.bot,
                        channel,
                        inter.guild.id,
                        inter.author,
                        unlocks,
                        source="blackjack",
                    )

                story_win_bonus = int(wallet.get("story_win_bonus", 0) or 0)
                actual_payout = int(wallet.get("payout", payout + story_win_bonus))
                big_threshold = int(config.get_nested("CASINO_CONFIG.big_win_log_threshold", 5000) or 5000)
                if won and (actual_payout - bet) >= big_threshold:
                    await emit_log(
                        self.bot,
                        guild_id=inter.guild.id,
                        category="economy",
                        action="casino_big_win",
                        level="info",
                        actor=inter.author,
                        channel=inter.channel,
                        title="Thắng lớn tại Blackjack",
                        summary=f"{inter.author.display_name} thắng {fmt_coins(actual_payout)} (cược {fmt_coins(bet)}) tại Blackjack.",
                        details={
                            "game": "blackjack",
                            "bet": bet,
                            "payout": actual_payout,
                            "story_win_bonus": story_win_bonus,
                            "natural_bj": True,
                        },
                        respect_ignore_user=False,
                    )
                return

            view = BlackjackView(
                self.bot, inter.guild.id, inter.channel.id, inter.author, match_id, bet, deck, player_hand, dealer_hand, self.active_users, cog=self
            )
            view.message = orig_msg
            await orig_msg.edit(embed=view.build_embed(), view=view)
        except Exception:
            self.active_users.discard(inter.author.id)
            raise

    async def _run_blackjack(self, inter: disnake.ApplicationCommandInteraction, bet: int):
        await self._start_blackjack_from_interaction(inter, bet, via_component=False)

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
        if inter.author.id in self.active_users:
            await send_error(inter, "Bạn đang có một ván PvE khác đang mở kết quả. Vui lòng chờ giây lát.")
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

        self.active_users.add(inter.author.id)
        msg = None
        try:
            f0 = self._build_slots_step_embed(inter.author, ["[ ? ]", "[ ? ]", "[ ? ]"], bet, "Đang kéo cần máy Slots...")
            await inter.response.send_message(embed=f0)
            msg = await inter.original_message()

            await asyncio.sleep(0.85)
            f1 = self._build_slots_step_embed(inter.author, [reels[0][1], "[ ? ]", "[ ? ]"], bet, "Cuộn 1 đã dừng!")
            await msg.edit(embed=f1)

            await asyncio.sleep(0.85)
            same_two = reels[0][0] == reels[1][0]
            hint = "Đã trùng 2 ô đầu — hồi hộp chờ cuộn cuối!" if same_two else "Cuộn 2 đã dừng! Đang chờ cuộn cuối..."
            f2 = self._build_slots_step_embed(inter.author, [reels[0][1], reels[1][1], "[ ? ]"], bet, hint)
            await msg.edit(embed=f2)

            await asyncio.sleep(1.15 if same_two else 0.85)
            embed = self._build_slots_embed(
                inter.author,
                reels,
                bet,
                payout,
                mult,
                label,
                res["balance"],
                insurance_note=_insurance_note(res),
                story_note=_story_note(res),
            )
            view = SlotsReplayView(self, inter.author.id, bet)
            await msg.edit(embed=embed, view=view)
        finally:
            self.active_users.discard(inter.author.id)

        unlocks = res.get("story_unlocks") or []
        if unlocks:
            channel = _resolve_channel(self.bot, getattr(inter.channel, "id", None), interaction=inter, message=msg)
            await announce_story_unlocks(
                self.bot,
                channel,
                inter.guild.id,
                inter.author,
                unlocks,
                source="slots",
            )

        await self._maybe_log_slots_win(
            inter.guild.id,
            inter.author,
            inter.channel,
            bet,
            payout,
            mult,
            reels,
            story_win_bonus=int(res.get("story_win_bonus", 0) or 0),
        )

    async def _run_coinflip(self, inter: disnake.ApplicationCommandInteraction, bet: int, side: str):
        err = check_casino_allowed(inter, mode="pve", game_key="coinflip", bet=bet)
        if err:
            await send_error(inter, err)
            return
        if inter.author.id in self.active_users:
            await send_error(inter, "Bạn đang có một ván PvE khác đang mở kết quả. Vui lòng chờ giây lát.")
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
        self.active_users.add(inter.author.id)
        orig_msg = None
        try:
            tease = make_embed(
                title="Tung đồng xu (Coinflip) — PvE",
                description=f"Đồng xu đang xoay trên không... *(Bạn chọn **{label[side]}** • Cược **{fmt_coins(bet)}**)*",
                color=Theme.GAME,
                author=inter.author,
            )
            await inter.response.send_message(embed=tease)
            orig_msg = await inter.original_message()

            await asyncio.sleep(1.0)
            embed = make_embed(
                title="Tung đồng xu (Coinflip) — PvE",
                description=(
                    f"Đồng xu rơi mặt: **{label[rolled]}** (bạn chọn **{label[side]}**)\n"
                    + (f"Bạn thắng **{fmt_coins(payout)}** (lãi **+{fmt_coins(bet)}**)!" if won else f"Bạn thua **{fmt_coins(bet)}**.")
                    + _insurance_note(res)
                    + _story_note(res)
                ),
                color=Theme.SUCCESS if won else Theme.ERROR,
                author=inter.author,
                footer=f"Ví hiện tại: {fmt_coins(res['balance'])}",
            )
            await orig_msg.edit(embed=embed)
        finally:
            self.active_users.discard(inter.author.id)

        unlocks = res.get("story_unlocks") or []
        if unlocks:
            channel = _resolve_channel(self.bot, getattr(inter.channel, "id", None), interaction=inter, message=orig_msg)
            await announce_story_unlocks(
                self.bot,
                channel,
                inter.guild.id,
                inter.author,
                unlocks,
                source="coinflip",
            )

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
        if inter.author.id in self.active_users:
            await send_error(inter, "Bạn đang có một ván PvE khác đang mở kết quả. Vui lòng chờ giây lát.")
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

        self.active_users.add(inter.author.id)
        orig_msg = None
        try:
            tease = make_embed(
                title="Xí ngầu (Dice) — PvE",
                description=f"Đang lắc viên xí ngầu **`[ ? ]`**... *(Bạn đặt `{guess}` • Cược **{fmt_coins(bet)}**)*",
                color=Theme.GAME,
                author=inter.author,
            )
            await inter.response.send_message(embed=tease)
            orig_msg = await inter.original_message()

            await asyncio.sleep(1.0)
            embed = make_embed(
                title="Xí ngầu (Dice) — PvE",
                description=(
                    f"Xí ngầu lăn ra số **`{rolled}`** (bạn đặt `{guess}`)\n"
                    + (f"Bạn thắng **{fmt_coins(payout)}**!" if won else f"Bạn thua **{fmt_coins(bet)}**.")
                    + _insurance_note(res)
                    + _story_note(res)
                ),
                color=Theme.SUCCESS if won else Theme.ERROR,
                author=inter.author,
                footer=f"Ví hiện tại: {fmt_coins(res['balance'])}",
            )
            await orig_msg.edit(embed=embed)
        finally:
            self.active_users.discard(inter.author.id)

        unlocks = res.get("story_unlocks") or []
        if unlocks:
            channel = _resolve_channel(self.bot, getattr(inter.channel, "id", None), interaction=inter, message=orig_msg)
            await announce_story_unlocks(
                self.bot,
                channel,
                inter.guild.id,
                inter.author,
                unlocks,
                source="dice",
            )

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
