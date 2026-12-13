import asyncio
import random
import time

import disnake
from disnake.ext import commands

import config
from cogs.Casino.game_logic import apply_house_rake, check_casino_allowed
from utils.audit_logger import emit_log
from utils.economy_db import EconomyError, fmt_coins, get_economy_db
from utils.ui import Theme, make_embed, send_error, success_embed, warning_embed

# Active games per channel_id -> set of player IDs
active_games: dict[int, set[int]] = {}
game_tasks: dict[int, asyncio.Task] = {}


class TokChallengeView(disnake.ui.View):
    """Interactive Accept / Decline buttons for Tower of Karma duel invite."""

    def __init__(self, challenger: disnake.Member, opponent: disnake.Member, bet: int):
        super().__init__(timeout=30.0)
        self.challenger = challenger
        self.opponent = opponent
        self.bet = bet
        self.accepted: bool | None = None

    def _disable_all(self) -> None:
        for child in self.children:
            if isinstance(child, disnake.ui.Button):
                child.disabled = True

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.opponent.id:
            await interaction.response.send_message(
                embed=warning_embed(
                    "Không phải lời mời của bạn",
                    f"Chỉ {self.opponent.mention} mới có thể phản hồi lời thách đấu này.",
                    use_now=False,
                ),
                ephemeral=True,
            )
            return False
        return True

    @disnake.ui.button(label="Chấp nhận thách đấu", style=disnake.ButtonStyle.success)
    async def accept_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        self.accepted = True
        self._disable_all()
        bet_text = fmt_coins(self.bet) if self.bet > 0 else "Giao hữu (0)"
        embed = make_embed(
            title="Tower of Karma — Đã Chấp Nhận",
            description=(
                f"{self.opponent.mention} đã nhận lời thách đấu của {self.challenger.mention}.\n"
                f"Tiền cược: **{bet_text}** • Hãy kiểm tra **DM** để chọn bí mật số hạt đậu (`1–10`)."
            ),
            color=Theme.SUCCESS,
        )
        await interaction.response.edit_message(embed=embed, view=self)
        self.stop()

    @disnake.ui.button(label="Từ chối", style=disnake.ButtonStyle.danger)
    async def decline_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        self.accepted = False
        self._disable_all()
        embed = make_embed(
            title="Tower of Karma — Đã Hủy",
            description=f"{self.opponent.mention} đã từ chối lời thách đấu.",
            color=Theme.ERROR,
        )
        await interaction.response.edit_message(embed=embed, view=self)
        self.stop()


class TowerOfKarma(commands.Cog):
    """Tower of Karma PvP gambling game integrated with the server Economy."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.db = get_economy_db()
        if not hasattr(bot, "tok_dm_users"):
            bot.tok_dm_users = set()

    def _game_embed(self, title: str, description: str, color: int = Theme.GAME) -> disnake.Embed:
        return make_embed(title=f"Tower of Karma — {title}", description=description, color=color)

    async def _run_forceend(self, inter: disnake.ApplicationCommandInteraction):
        channel_id = inter.channel.id
        if channel_id not in active_games:
            await send_error(inter, "Không có trận Tower of Karma nào đang diễn ra trong kênh này!", title="Không có trận đấu")
            return

        players_in_game = active_games[channel_id]
        perms = inter.author.guild_permissions if inter.guild else None
        is_mod = bool(perms and (perms.manage_messages or perms.administrator))
        if inter.author.id not in players_in_game and not is_mod:
            await send_error(
                inter,
                "Chỉ người chơi trong trận hoặc Moderator mới có thể dùng `/forceend`.",
                title="Không có quyền",
            )
            return

        task = game_tasks.pop(channel_id, None)
        if task and not task.done():
            task.cancel()
        active_games.pop(channel_id, None)
        await inter.response.send_message(
            embed=success_embed(
                "Đã kết thúc trận đấu",
                "Trận **Tower of Karma** đã bị dừng cưỡng bức (nếu có tiền cược đang khóa sẽ được hoàn lại 100%).",
                requester=inter.author,
            )
        )

    @commands.slash_command(name="forceend", description="Kết thúc khẩn cấp trận Tower of Karma trong kênh")
    async def forceend(self, inter: disnake.ApplicationCommandInteraction):
        await self._run_forceend(inter)

    @commands.slash_command(name="endtok", description="Alias của /forceend — Kết thúc trận Tower of Karma")
    async def endtok(self, inter: disnake.ApplicationCommandInteraction):
        await self._run_forceend(inter)

    @commands.slash_command(name="tok", description="Thách đấu minigame Tower of Karma PvP (cược coin thật hoặc 0 để giao hữu)")
    async def tok(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member = commands.Param(description="Người chơi thứ 2"),
        bet: int = commands.Param(default=100, description="Số coin đặt cược mỗi người (nhập 0 để chơi giao hữu)", ge=0),
    ):
        channel_id = inter.channel.id
        if channel_id in active_games:
            await send_error(
                inter,
                "Đã có một trận Tower of Karma đang diễn ra trong kênh này! Dùng `/forceend` để kết thúc trước.",
                title="Kênh đang bận",
            )
            return

        if member is None or member == inter.author or member.bot:
            await send_error(
                inter,
                "Bạn cần chọn một đối thủ hợp lệ (không phải bot và không phải chính bạn).",
                title="Đối thủ không hợp lệ",
            )
            return

        if bet > 0:
            err = check_casino_allowed(inter, mode="pvp", game_key="tok", bet=bet, allow_zero_bet=True)
            if err:
                await send_error(inter, err)
                return
            w1, w2 = await asyncio.to_thread(
                lambda: (self.db.get_wallet(inter.guild.id, inter.author.id), self.db.get_wallet(inter.guild.id, member.id))
            )
            if w1["balance"] < bet:
                await send_error(inter, f"Ví bạn không đủ **{fmt_coins(bet)}** (hiện có {fmt_coins(w1['balance'])}).")
                return
            if w2["balance"] < bet:
                await send_error(inter, f"Ví của {member.mention} không đủ **{fmt_coins(bet)}** để nhận kèo.")
                return

        active_games[channel_id] = {inter.author.id, member.id}
        deadline = int(time.time() + 30)

        net_pot, _ = apply_house_rake(bet * 2) if bet > 0 else (0, 0)
        bet_label = fmt_coins(bet) if bet > 0 else "Giao hữu (0)"
        pot_label = fmt_coins(net_pot) if bet > 0 else "Danh dự"

        challenge_embed = make_embed(
            title="Lời Thách Đấu — Tower of Karma",
            description=(
                f"{inter.author.mention} thách đấu {member.mention}.\n"
                f"Hãy bấm nút bên dưới để phản hồi trước <t:{deadline}:R>."
            ),
            color=Theme.GAME,
            thumbnail=member.display_avatar.url,
            requester=inter.author,
        )
        challenge_embed.add_field(name="Mức cược mỗi bên", value=f"**{bet_label}**", inline=True)
        challenge_embed.add_field(name="Thưởng người thắng", value=f"**{pot_label}**", inline=True)

        view = TokChallengeView(inter.author, member, bet)
        await inter.response.send_message(content=member.mention, embed=challenge_embed, view=view)
        challenge_msg = await inter.original_message()

        task = asyncio.create_task(self.tower_of_karma(inter.channel, inter.author, member, bet, view, challenge_msg))
        game_tasks[channel_id] = task

    async def _settle_winner(
        self,
        guild_id: int,
        channel: disnake.TextChannel,
        match_id: int | None,
        winner: disnake.Member,
        loser: disnake.Member,
        bet: int,
        reason_detail: str,
    ) -> str:
        if match_id is None or bet <= 0:
            return "Trận giao hữu (không cược coin)."
        net_pot, rake = apply_house_rake(bet * 2)
        await asyncio.to_thread(
            self.db.escrow_settle,
            guild_id,
            match_id,
            "tok",
            payouts={winner.id: net_pot},
            winner_ids=[winner.id],
            house_rake=rake,
            details={"reason": reason_detail},
        )
        big_threshold = int(config.get_nested("CASINO_CONFIG.big_win_log_threshold", 5000) or 5000)
        if net_pot >= big_threshold:
            await emit_log(
                self.bot,
                guild_id=guild_id,
                category="economy",
                action="tok_win",
                level="info",
                actor=winner,
                target=loser,
                channel=channel,
                title="Chiến thắng Tower of Karma",
                summary=f"{winner.display_name} thắng {fmt_coins(net_pot)} trước {loser.display_name} tại /tok.",
                details={"bet": bet, "net_pot": net_pot, "rake": rake},
                respect_ignore_user=False,
            )
        rake_note = f" *(phí sàn {fmt_coins(rake)})*" if rake > 0 else ""
        return f"nhận **{fmt_coins(net_pot)}**{rake_note}"

    async def tower_of_karma(
        self,
        channel: disnake.TextChannel,
        p1: disnake.Member,
        p2: disnake.Member,
        bet: int,
        challenge_view: TokChallengeView,
        challenge_msg: disnake.Message,
    ):
        channel_id = channel.id
        guild_id = channel.guild.id
        match_id: int | None = None
        settled = False

        try:
            await challenge_view.wait()
            if challenge_view.accepted is not True:
                if challenge_view.accepted is None:
                    challenge_view._disable_all()
                    timeout_embed = self._game_embed(
                        "Hết thời gian xác nhận",
                        f"{p2.mention} không phản hồi trong 30 giây. Trận đấu đã bị hủy.",
                        color=Theme.WARNING,
                    )
                    try:
                        await challenge_msg.edit(embed=timeout_embed, view=challenge_view)
                    except disnake.HTTPException:
                        await channel.send(embed=timeout_embed)
                return

            # Atomically lock bets in escrow once accepted
            if bet > 0:
                try:
                    match_id = await asyncio.to_thread(
                        self.db.escrow_lock, guild_id, "tok", bet, [p1.id, p2.id]
                    )
                except EconomyError as exc:
                    await channel.send(
                        embed=self._game_embed("Không thể khóa tiền cược", f"{exc}\nTrận đấu đã bị hủy.", color=Theme.ERROR)
                    )
                    return

            players = {
                p1.id: {"user": p1, "beans": 0, "guesses_left": 2, "name": p1.display_name},
                p2.id: {"user": p2, "beans": 0, "guesses_left": 2, "name": p2.display_name},
            }

            # Phase 1: Chọn đậu bí mật qua DM
            beans_chosen: dict[int, int] = {}
            for pid, pdata in players.items():
                user = pdata["user"]
                self.bot.tok_dm_users.add(user.id)
                try:
                    dm = await user.create_dm()
                    await dm.send(
                        embed=self._game_embed(
                            "Chọn số hạt đậu bí mật",
                            "Hãy nhắn một số từ **`1`** đến **`10`** trong vòng **60 giây**.\n"
                            "*(Nếu nhập sai hoặc hết giờ, hệ thống sẽ chọn ngẫu nhiên)*",
                            color=Theme.INFO,
                        )
                    )

                    def check_dm(m: disnake.Message, target=user):
                        return (
                            m.author.id == target.id
                            and isinstance(m.channel, disnake.DMChannel)
                            and m.content.strip().isdigit()
                        )

                    msg = await self.bot.wait_for("message", timeout=60.0, check=check_dm)
                    beans = int(msg.content.strip())
                    if 1 <= beans <= 10:
                        beans_chosen[pid] = beans
                        pdata["beans"] = beans
                        await dm.send(embed=success_embed("Đã khóa lựa chọn", f"Bạn đã chọn bí mật **{beans}** hạt đậu."))
                    else:
                        beans_chosen[pid] = random.randint(1, 10)
                        pdata["beans"] = beans_chosen[pid]
                        await dm.send(
                            embed=warning_embed(
                                "Số ngoài phạm vi (1–10)",
                                f"Hệ thống đã chọn ngẫu nhiên **{beans_chosen[pid]}** hạt đậu cho bạn.",
                            )
                        )
                except Exception as exc:
                    beans_chosen[pid] = random.randint(1, 10)
                    pdata["beans"] = beans_chosen[pid]
                    print(
                        f"[Tower of Karma] Không thể gửi/nhận DM cho {user.display_name}! "
                        f"Chọn ngẫu nhiên {beans_chosen[pid]} hạt đậu. Lỗi: {exc}"
                    )
                finally:
                    self.bot.tok_dm_users.discard(user.id)

            total_beans = sum(beans_chosen.values())
            round_num = 1

            while True:
                # Exchange Phase
                turn_order = [p1.id, p2.id]
                random.shuffle(turn_order)
                for current_turn in turn_order:
                    timeout_timestamp = int(time.time() + 180)
                    turn_embed = self._game_embed(
                        f"Round {round_num} • Exchange Phase",
                        f"Đến lượt **{players[current_turn]['name']}** (<@{current_turn}>) đoán **tổng số đậu**.\n"
                        f"Hãy nhắn một con số vào kênh này.\n"
                        f"Hết giờ: <t:{timeout_timestamp}:R>",
                        color=Theme.GAME,
                    )
                    await channel.send(embed=turn_embed)

                    def check_guess(m: disnake.Message, turn_id=current_turn):
                        return m.author.id == turn_id and m.channel == channel and m.content.strip().isdigit()

                    try:
                        msg = await self.bot.wait_for("message", timeout=180.0, check=check_guess)
                        guess = int(msg.content.strip())
                        player_beans = players[current_turn]["beans"]
                        if guess < player_beans or guess > (player_beans + 10):
                            winner_id = p2.id if current_turn == p1.id else p1.id
                            reward_txt = await self._settle_winner(
                                guild_id, channel, match_id, players[winner_id]["user"], players[current_turn]["user"], bet, "invalid_guess_exchange"
                            )
                            settled = True
                            await channel.send(
                                embed=self._game_embed(
                                    f"Round {round_num} • Đoán Không Hợp Lệ",
                                    f"**{players[current_turn]['name']}** đoán **`{guess}`** (vượt phạm vi hợp lệ) và thua ngay lập tức.\n\n"
                                    f"Người thắng: **{players[winner_id]['name']}** — {reward_txt}.\n"
                                    f"Tổng số đậu thực tế: **`{total_beans}`**",
                                    color=Theme.GOLD,
                                )
                            )
                            return
                        if guess == total_beans:
                            loser_id = p2.id if current_turn == p1.id else p1.id
                            reward_txt = await self._settle_winner(
                                guild_id, channel, match_id, players[current_turn]["user"], players[loser_id]["user"], bet, "exact_exchange"
                            )
                            settled = True
                            await channel.send(
                                embed=self._game_embed(
                                    f"Round {round_num} • Chiến Thắng",
                                    f"**{players[current_turn]['name']}** đoán chính xác **`{guess}`** hạt đậu.\n\n"
                                    f"Phần thưởng: {reward_txt}",
                                    color=Theme.GOLD,
                                )
                            )
                            return
                        await channel.send(
                            embed=self._game_embed(
                                f"Round {round_num} • Đoán Sai",
                                f"**{players[current_turn]['name']}** đoán **`{guess}`** — chưa chính xác.",
                                color=Theme.INFO,
                            )
                        )
                    except asyncio.TimeoutError:
                        await channel.send(
                            embed=self._game_embed(
                                f"Round {round_num} • Hết Giờ",
                                f"**{players[current_turn]['name']}** đã hết thời gian lượt này.",
                                color=Theme.WARNING,
                            )
                        )

                # Guessing Phase
                timeout_timestamp = int(time.time() + 180)
                phase_embed = self._game_embed(
                    f"Round {round_num} • Guessing Phase",
                    "Gõ **`guess <số>`** để đoán tổng số đậu hoặc **`skip`** để bỏ lượt.\n"
                    f"Hết giờ: <t:{timeout_timestamp}:R>",
                    color=Theme.PRIMARY,
                )
                phase_embed.add_field(
                    name=players[p1.id]["name"],
                    value=f"Còn **`{players[p1.id]['guesses_left']}`** lượt đoán",
                    inline=True,
                )
                phase_embed.add_field(
                    name=players[p2.id]["name"],
                    value=f"Còn **`{players[p2.id]['guesses_left']}`** lượt đoán",
                    inline=True,
                )
                await channel.send(embed=phase_embed)

                skipped_players: set[int] = set()
                guessing_phase = True
                while guessing_phase:
                    def check_guess_phase(m: disnake.Message):
                        return m.author.id in players and m.channel == channel

                    try:
                        msg = await self.bot.wait_for("message", timeout=180.0, check=check_guess_phase)
                        content_lower = msg.content.strip().lower()
                        pid = msg.author.id

                        if content_lower == "skip":
                            if pid in skipped_players:
                                await channel.send(
                                    embed=warning_embed(
                                        "Đã Skip",
                                        f"**{msg.author.display_name}** đã skip rồi, đang chờ người còn lại.",
                                        use_now=False,
                                    )
                                )
                                continue
                            skipped_players.add(pid)
                            if len(skipped_players) >= 2:
                                guessing_phase = False
                                await channel.send(
                                    embed=self._game_embed(
                                        f"Round {round_num} • Chuyển Round",
                                        "Cả hai người chơi đều đã skip. Tiến vào vòng tiếp theo.",
                                        color=Theme.INFO,
                                    )
                                )
                                break
                            await channel.send(
                                embed=self._game_embed(
                                    f"Round {round_num} • Skip",
                                    f"**{msg.author.display_name}** đã skip lượt này.",
                                    color=Theme.NEUTRAL,
                                )
                            )
                            continue

                        if content_lower.startswith("guess "):
                            try:
                                guess = int(content_lower.split()[1])
                            except (ValueError, IndexError):
                                await channel.send(
                                    embed=warning_embed("Sai cú pháp", "Hãy nhập đúng định dạng: `guess <số>`", use_now=False)
                                )
                                continue

                            if players[pid]["guesses_left"] <= 0:
                                await channel.send(
                                    embed=warning_embed(
                                        "Hết lượt đoán",
                                        f"**{players[pid]['name']}** đã dùng hết 2 lượt đoán.",
                                        use_now=False,
                                    )
                                )
                                continue

                            player_beans = players[pid]["beans"]
                            if guess < player_beans or guess > (player_beans + 10):
                                winner_id = p2.id if pid == p1.id else p1.id
                                reward_txt = await self._settle_winner(
                                    guild_id, channel, match_id, players[winner_id]["user"], players[pid]["user"], bet, "invalid_guess_phase"
                                )
                                settled = True
                                await channel.send(
                                    embed=self._game_embed(
                                        f"Round {round_num} • Đoán Không Hợp Lệ",
                                        f"**{players[pid]['name']}** đoán **`{guess}`** (vượt phạm vi hợp lệ) và thua ngay lập tức.\n\n"
                                        f"Người thắng: **{players[winner_id]['name']}** — {reward_txt}.\n"
                                        f"Tổng số đậu thực tế: **`{total_beans}`**",
                                        color=Theme.GOLD,
                                    )
                                )
                                return

                            players[pid]["guesses_left"] -= 1
                            if guess == total_beans:
                                loser_id = p2.id if pid == p1.id else p1.id
                                reward_txt = await self._settle_winner(
                                    guild_id, channel, match_id, players[pid]["user"], players[loser_id]["user"], bet, "exact_guess_phase"
                                )
                                settled = True
                                await channel.send(
                                    embed=self._game_embed(
                                        f"Round {round_num} • Chiến Thắng",
                                        f"**{players[pid]['name']}** đoán chính xác **`{guess}`** trong Guessing Phase.\n\n"
                                        f"Phần thưởng: {reward_txt}",
                                        color=Theme.GOLD,
                                    )
                                )
                                return

                            await channel.send(
                                embed=self._game_embed(
                                    f"Round {round_num} • Đoán Sai",
                                    f"**{players[pid]['name']}** đoán **`{guess}`** — chưa đúng. "
                                    f"*(Còn **{players[pid]['guesses_left']}** lượt đoán)*",
                                    color=Theme.INFO,
                                )
                            )
                    except asyncio.TimeoutError:
                        guessing_phase = False

                if all(players[pid]["guesses_left"] == 0 for pid in players):
                    refund_note = f"\nĐã hoàn lại **{fmt_coins(bet)}** cho mỗi người." if match_id else ""
                    await channel.send(
                        embed=self._game_embed(
                            "Kết quả: Hòa",
                            f"Cả hai người chơi đều đã hết lượt đoán.\nTổng số đậu thực tế là **`{total_beans}`**.{refund_note}",
                            color=Theme.WARNING,
                        )
                    )
                    break

                round_num += 1
                if round_num > 10:
                    refund_note = f"\nĐã hoàn lại **{fmt_coins(bet)}** cho mỗi người." if match_id else ""
                    await channel.send(
                        embed=self._game_embed(
                            "Kết quả: Hòa",
                            f"Trận đấu đã vượt quá 10 round.\nTổng số đậu thực tế là **`{total_beans}`**.{refund_note}",
                            color=Theme.WARNING,
                        )
                    )
                    break

        except asyncio.CancelledError:
            refund_note = f" Đã hoàn lại **{fmt_coins(bet)}** cho mỗi người." if match_id and not settled else ""
            await channel.send(
                embed=self._game_embed("Đã Dừng Trận Đấu", f"Trận đấu đã được kết thúc bởi `/forceend`.{refund_note}", color=Theme.WARNING)
            )
        except Exception as exc:
            await channel.send(
                embed=self._game_embed("Lỗi Hệ Thống", f"Đã xảy ra lỗi ngoài ý muốn: `{exc}`", color=Theme.ERROR)
            )
        finally:
            if match_id is not None and not settled:
                try:
                    await asyncio.to_thread(self.db.escrow_refund, guild_id, match_id, "tok", reason="ended_without_winner")
                except Exception as exc:
                    print(f"[Tower of Karma] Lỗi hoàn tiền escrow match #{match_id}: {exc}")
            self.bot.tok_dm_users.discard(p1.id)
            self.bot.tok_dm_users.discard(p2.id)
            active_games.pop(channel_id, None)
            if game_tasks.get(channel_id) is asyncio.current_task():
                game_tasks.pop(channel_id, None)


def setup(bot: commands.Bot):
    bot.add_cog(TowerOfKarma(bot))
