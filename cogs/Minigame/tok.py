import asyncio
import random
import time

import disnake
from disnake.ext import commands

# Active games per channel_id -> set of player IDs
active_games: dict[int, set[int]] = {}
game_tasks: dict[int, asyncio.Task] = {}


class TowerOfKarma(commands.Cog):
    """Tower of Karma gambling game"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.slash_command(name="forceend", description="Kết thúc Tower of Karma game")
    async def forceend(self, inter: disnake.ApplicationCommandInteraction):
        channel_id = inter.channel.id
        if channel_id not in active_games:
            await inter.response.send_message("Không có game nào đang chạy trong channel này!", ephemeral=True)
            return

        players_in_game = active_games[channel_id]
        perms = inter.author.guild_permissions if inter.guild else None
        is_mod = bool(perms and (perms.manage_messages or perms.administrator))
        if inter.author.id not in players_in_game and not is_mod:
            await inter.response.send_message(
                "Chỉ người chơi trong trận hoặc Moderator mới có thể dùng `/forceend`.",
                ephemeral=True,
            )
            return

        task = game_tasks.pop(channel_id, None)
        if task and not task.done():
            task.cancel()
        active_games.pop(channel_id, None)
        await inter.response.send_message("Game đã được force end!")

    @commands.slash_command(name="tok", description="Tower of Karma gambling game (2 người)")
    async def tok(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member = commands.Param(description="Người chơi thứ 2"),
        bet: int = commands.Param(default=100, description="Số tiền cược", ge=1),
    ):
        channel_id = inter.channel.id
        if channel_id in active_games:
            await inter.response.send_message(
                "Đã có một game Tower of Karma đang chạy trong channel này! Dùng `/forceend` để kết thúc game hiện tại.",
                ephemeral=True,
            )
            return

        if member is None or member == inter.author or member.bot:
            await inter.response.send_message(
                "Bạn cần chọn một người chơi hợp lệ (không phải bot, không phải chính bạn)!",
                ephemeral=True,
            )
            return

        active_games[channel_id] = {inter.author.id, member.id}
        await inter.response.send_message(
            f"**[Tower of Karma]**\n{member.mention}, bạn có đồng ý tham gia Tower of Karma với "
            f"{inter.author.mention} với cược **{bet:,}** không? "
            "(gõ `yes` để chấp nhận hoặc `no` để từ chối trong 30 giây)"
        )

        task = asyncio.create_task(self.tower_of_karma(inter.channel, inter.author, member, bet))
        game_tasks[channel_id] = task

    async def tower_of_karma(self, channel: disnake.TextChannel, p1: disnake.Member, p2: disnake.Member, bet: int):
        channel_id = channel.id
        try:
            def check_confirm(m: disnake.Message):
                return (
                    m.author.id == p2.id
                    and m.channel == channel
                    and m.content.strip().lower() in ["đồng ý", "yes", "y", "từ chối", "decline", "no", "n"]
                )

            try:
                msg = await self.bot.wait_for("message", timeout=30.0, check=check_confirm)
                if msg.content.strip().lower() in ["từ chối", "decline", "no", "n"]:
                    await channel.send(f"**[Tower of Karma]**\n{p2.mention} đã từ chối tham gia. Hủy game.")
                    return
            except asyncio.TimeoutError:
                await channel.send(f"**[Tower of Karma]**\n{p2.mention} không xác nhận tham gia. Hủy game.")
                return

            players = {
                p1.id: {"user": p1, "beans": 0, "guesses_left": 2, "name": p1.display_name},
                p2.id: {"user": p2, "beans": 0, "guesses_left": 2, "name": p2.display_name},
            }

            await channel.send(
                "**[Tower of Karma]** Trận đấu bắt đầu! Hãy kiểm tra DM để chọn bí mật số hạt đậu (1–10)."
            )

            # Phase 1: Chọn đậu
            beans_chosen: dict[int, int] = {}
            for pid, pdata in players.items():
                user = pdata["user"]
                try:
                    dm = await user.create_dm()
                    await dm.send("Chọn số hạt đậu từ 1-10 (trong 60 giây):")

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
                        await dm.send(f"Bạn đã chọn **{beans}** hạt đậu!")
                    else:
                        beans_chosen[pid] = random.randint(1, 10)
                        pdata["beans"] = beans_chosen[pid]
                        await dm.send(f"Số không hợp lệ! Chọn ngẫu nhiên **{beans_chosen[pid]}** hạt đậu.")
                except Exception as e:
                    beans_chosen[pid] = random.randint(1, 10)
                    pdata["beans"] = beans_chosen[pid]
                    print(
                        f"[Tower of Karma] Không thể gửi/nhận DM cho {user.display_name}! "
                        f"Chọn ngẫu nhiên {beans_chosen[pid]} hạt đậu. Lỗi: {e}"
                    )

            total_beans = sum(beans_chosen.values())
            round_num = 1

            while True:
                # Exchange Phase
                turn_order = [p1.id, p2.id]
                random.shuffle(turn_order)
                for current_turn in turn_order:
                    timeout_timestamp = int(time.time() + 180)
                    await channel.send(
                        f"**[Tower of Karma] Round {round_num} - Exchange Phase**\n"
                        f"**{players[current_turn]['name']}** đoán tổng số đậu:\n"
                        f"Thời gian còn lại: <t:{timeout_timestamp}:R>"
                    )

                    def check_guess(m: disnake.Message, turn_id=current_turn):
                        return m.author.id == turn_id and m.channel == channel and m.content.strip().isdigit()

                    try:
                        msg = await self.bot.wait_for("message", timeout=180.0, check=check_guess)
                        guess = int(msg.content.strip())
                        player_beans = players[current_turn]["beans"]
                        if guess < player_beans or guess > (player_beans + 10):
                            winner = p2.id if current_turn == p1.id else p1.id
                            await channel.send(
                                f"**[Tower of Karma] Round {round_num} - Exchange Phase**\n"
                                f"**{players[current_turn]['name']}** đoán không hợp lệ (**{guess}**)! Bạn thua!\n"
                                f"**{players[winner]['name']}** thắng và nhận **{int(bet * 1.2):,}** (cược + 20% bonus)"
                            )
                            return
                        if guess == total_beans:
                            await channel.send(
                                f"**[Tower of Karma] Round {round_num} - Exchange Phase**\n"
                                f"**{players[current_turn]['name']}** đoán đúng (**{guess}**)! "
                                f"Thắng: **{int(bet * 1.2):,}** (cược + 20% bonus)"
                            )
                            return
                        else:
                            await channel.send(
                                f"**[Tower of Karma] Round {round_num} - Exchange Phase**\n"
                                f"**{players[current_turn]['name']}** đoán sai (**{guess}**)."
                            )
                    except asyncio.TimeoutError:
                        await channel.send(
                            f"**[Tower of Karma] Round {round_num} - Exchange Phase**\n"
                            f"**{players[current_turn]['name']}** hết thời gian!"
                        )

                # Guessing Phase
                timeout_timestamp = int(time.time() + 180)
                await channel.send(
                    f"**[Tower of Karma] Round {round_num} - Guessing Phase**\n"
                    "Gõ `guess <số>` để đoán hoặc `skip` để bỏ lượt. Mỗi người chỉ được đoán 2 lần trong cả game.\n"
                    f"Thời gian còn lại: <t:{timeout_timestamp}:R>"
                )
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
                                    f"**[Tower of Karma] Round {round_num} - Guessing Phase**\n"
                                    f"**{msg.author.display_name}** đã skip rồi, đang chờ người chơi còn lại."
                                )
                                continue
                            skipped_players.add(pid)
                            await channel.send(
                                f"**[Tower of Karma] Round {round_num} - Guessing Phase**\n"
                                f"**{msg.author.display_name}** đã skip."
                            )
                            if len(skipped_players) >= 2:
                                guessing_phase = False
                                await channel.send(
                                    f"**[Tower of Karma] Round {round_num} - Guessing Phase**\n"
                                    "Cả hai người chơi đã skip. Chuyển sang round tiếp theo."
                                )
                                break
                            continue

                        if content_lower.startswith("guess "):
                            try:
                                guess = int(content_lower.split()[1])
                            except (ValueError, IndexError):
                                await channel.send(
                                    f"**[Tower of Karma] Round {round_num} - Guessing Phase**\nFormat: `guess <số>`"
                                )
                                continue

                            if players[pid]["guesses_left"] <= 0:
                                await channel.send(
                                    f"**[Tower of Karma] Round {round_num} - Guessing Phase**\n"
                                    f"**{players[pid]['name']}** đã hết lượt đoán!"
                                )
                                continue

                            player_beans = players[pid]["beans"]
                            if guess < player_beans or guess > (player_beans + 10):
                                winner = p2.id if pid == p1.id else p1.id
                                await channel.send(
                                    f"**[Tower of Karma] Round {round_num} - Guessing Phase**\n"
                                    f"**{players[pid]['name']}** đoán không hợp lệ (**{guess}**)! Bạn thua!\n"
                                    f"**{players[winner]['name']}** thắng và nhận **{int(bet * 1.2):,}** (cược + 20% bonus)"
                                )
                                return

                            players[pid]["guesses_left"] -= 1
                            if guess == total_beans:
                                await channel.send(
                                    f"**[Tower of Karma] Round {round_num} - Guessing Phase**\n"
                                    f"**{players[pid]['name']}** đoán đúng (**{guess}**) trong guessing phase! "
                                    f"Thắng: **{bet:,}**"
                                )
                                return
                            else:
                                await channel.send(
                                    f"**[Tower of Karma] Round {round_num} - Guessing Phase**\n"
                                    f"**{players[pid]['name']}** đoán sai (**{guess}**)! "
                                    f"Còn {players[pid]['guesses_left']} lượt đoán."
                                )
                    except asyncio.TimeoutError:
                        guessing_phase = False

                if all(players[pid]["guesses_left"] == 0 for pid in players):
                    await channel.send(
                        f"**[Tower of Karma] Round {round_num} - Guessing Phase**\nCả hai đều hết lượt đoán! Hòa!"
                    )
                    break

                round_num += 1
                if round_num > 10:
                    await channel.send(f"**[Tower of Karma] Round {round_num}**\nQuá nhiều round! Hòa!")
                    break

        except asyncio.CancelledError:
            await channel.send("**[Tower of Karma]** Game đã bị force end!")
        except Exception as e:
            await channel.send(f"**[Tower of Karma]** Lỗi: {e}")
        finally:
            active_games.pop(channel_id, None)
            if game_tasks.get(channel_id) is asyncio.current_task():
                game_tasks.pop(channel_id, None)


def setup(bot: commands.Bot):
    bot.add_cog(TowerOfKarma(bot))