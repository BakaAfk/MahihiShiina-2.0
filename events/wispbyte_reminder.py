import json
import time
from pathlib import Path

import disnake
from disnake.ext import commands, tasks

import config
from utils.ui import Theme, make_embed, send_error, success_embed

REMIND_AFTER_SECONDS = 12 * 24 * 3600  # 12 ngày (trước mốc 14 ngày của Wispbyte)
INACTIVITY_LIMIT_SECONDS = 14 * 24 * 3600
RENOTIFY_SECONDS = 24 * 3600  # Nhắc lại sau 24h nếu chưa bấm xác nhận
WISPBYTE_PANEL_URL = "https://wispbyte.com/client"
CHECKIN_BUTTON_ID = "wispbyte_checkin_done"


class WispbyteReminder(commands.Cog):
    """Nhắc Owner đăng nhập Wispbyte định kỳ để tránh server bị dừng do inactivity 14 ngày"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.state_file = Path(__file__).resolve().parent / "wispbyte_reminder.json"
        self.state = self._load_state()
        self.check_reminder.start()

    def cog_unload(self):
        self.check_reminder.cancel()

    def _load_state(self) -> dict[str, float | None]:
        if self.state_file.exists():
            try:
                with self.state_file.open("r", encoding="utf-8") as file:
                    data = json.load(file)
                if isinstance(data, dict) and isinstance(
                    data.get("last_checkin"), (int, float)
                ):
                    return {
                        "last_checkin": float(data["last_checkin"]),
                        "last_reminded": (
                            float(data["last_reminded"])
                            if isinstance(data.get("last_reminded"), (int, float))
                            else None
                        ),
                    }
            except (OSError, json.JSONDecodeError):
                pass

        state = {"last_checkin": time.time(), "last_reminded": None}
        self._save_state(state)
        return state

    def _save_state(self, state: dict[str, float | None] | None = None) -> None:
        data = state if state is not None else self.state
        try:
            with self.state_file.open("w", encoding="utf-8") as file:
                json.dump(data, file, indent=4)
        except OSError as exc:
            print(f"[WispbyteReminder] Không thể lưu state: {exc}")

    def _build_reminder_components(self) -> list[disnake.ui.ActionRow]:
        return [
            disnake.ui.ActionRow(
                disnake.ui.Button(
                    label="Mở Wispbyte Panel",
                    style=disnake.ButtonStyle.link,
                    url=WISPBYTE_PANEL_URL,
                ),
                disnake.ui.Button(
                    label="Đã đăng nhập",
                    style=disnake.ButtonStyle.success,
                    custom_id=CHECKIN_BUTTON_ID,
                ),
            )
        ]

    def _build_reminder_embed(self, now: float) -> disnake.Embed:
        last_checkin = float(self.state["last_checkin"] or now)
        deadline = int(last_checkin + INACTIVITY_LIMIT_SECONDS)
        elapsed_days = (now - last_checkin) / 86400

        embed = make_embed(
            title="Nhắc lịch đăng nhập Wispbyte",
            description=(
                f"Đã **{elapsed_days:.1f} ngày** kể từ lần đăng nhập Wispbyte gần nhất.\n"
                "Hãy mở panel Wispbyte đăng nhập, sau đó bấm nút **Đã đăng nhập** bên dưới để đặt lại bộ đếm 12 ngày."
            ),
            color=Theme.WARNING,
        )
        embed.add_field(
            name="Mốc tự dừng (14 ngày)",
            value=f"<t:{deadline}:F>\n(<t:{deadline}:R>)",
            inline=False,
        )
        return embed

    async def _send_owner_reminder(self, now: float) -> bool:
        try:
            owner = self.bot.get_user(config.OWNER_ID) or await self.bot.fetch_user(
                config.OWNER_ID
            )
            if not owner:
                return False
            await owner.send(
                embed=self._build_reminder_embed(now),
                components=self._build_reminder_components(),
            )
            return True
        except Exception as exc:
            print(f"[WispbyteReminder] Không thể gửi DM nhắc lịch cho owner: {exc}")
            return False

    @tasks.loop(hours=6)
    async def check_reminder(self):
        now = time.time()
        last_checkin = float(self.state["last_checkin"] or now)
        last_reminded = self.state.get("last_reminded")

        if now - last_checkin < REMIND_AFTER_SECONDS:
            return
        if last_reminded is not None and (now - last_reminded) < RENOTIFY_SECONDS:
            return

        sent = await self._send_owner_reminder(now)
        if sent:
            self.state["last_reminded"] = now
            self._save_state()

    @check_reminder.before_loop
    async def before_check_reminder(self):
        await self.bot.wait_until_ready()

    @commands.Cog.listener()
    async def on_button_click(self, inter: disnake.MessageInteraction):
        if inter.component.custom_id != CHECKIN_BUTTON_ID:
            return
        if inter.author.id != config.OWNER_ID:
            await send_error(
                inter, "Chỉ Owner mới có thể xác nhận check-in.", title="Không có quyền"
            )
            return

        now = time.time()
        self.state["last_checkin"] = now
        self.state["last_reminded"] = None
        self._save_state()

        next_remind = int(now + REMIND_AFTER_SECONDS)
        embed = success_embed(
            "Đã ghi nhận check-in Wispbyte",
            f"Đã đặt lại bộ đếm thành công.\nLần nhắc kế tiếp: <t:{next_remind}:F> (<t:{next_remind}:R>).",
        )
        await inter.response.edit_message(embed=embed, components=[])

    @commands.slash_command(
        name="wispbyte_checkin",
        description="Xem trạng thái hoặc reset bộ đếm nhắc đăng nhập Wispbyte (Owner)",
    )
    async def wispbyte_checkin(
        self,
        inter: disnake.ApplicationCommandInteraction,
        action: str = commands.Param(
            default="status",
            choices=["status", "reset", "test_dm"],
            description="status: xem hạn | reset: đánh dấu vừa đăng nhập | test_dm: gửi thử DM nhắc lịch",
        ),
    ):
        if inter.author.id != config.OWNER_ID:
            await send_error(
                inter, "Chỉ Owner mới có thể sử dụng lệnh này.", title="Không có quyền"
            )
            return

        now = time.time()
        if action == "reset":
            self.state["last_checkin"] = now
            self.state["last_reminded"] = None
            self._save_state()
            next_remind = int(now + REMIND_AFTER_SECONDS)
            await inter.response.send_message(
                embed=success_embed(
                    "Đã reset bộ đếm Wispbyte",
                    f"Sẽ nhắc lại vào <t:{next_remind}:F> (<t:{next_remind}:R>).",
                    requester=inter.author,
                ),
                ephemeral=True,
            )
            return

        if action == "test_dm":
            await inter.response.defer(ephemeral=True)
            ok = await self._send_owner_reminder(now)
            embed = (
                success_embed(
                    "Đã gửi DM thử nghiệm",
                    "Hãy kiểm tra hộp thư DM từ bot.",
                    requester=inter.author,
                )
                if ok
                else make_embed(
                    title="Không thể gửi DM",
                    description="Kiểm tra cài đặt nhận tin nhắn trực tiếp từ thành viên server.",
                    color=Theme.ERROR,
                )
            )
            await inter.edit_original_message(embed=embed)
            return

        last_checkin = float(self.state["last_checkin"] or now)
        next_remind = int(last_checkin + REMIND_AFTER_SECONDS)
        deadline = int(last_checkin + INACTIVITY_LIMIT_SECONDS)
        embed = make_embed(
            title="Trạng thái Wispbyte Check-in",
            color=Theme.INFO,
            requester=inter.author,
        )
        embed.add_field(
            name="Check-in gần nhất", value=f"<t:{int(last_checkin)}:F>", inline=False
        )
        embed.add_field(
            name="Nhắc kế tiếp (12 ngày)",
            value=f"<t:{next_remind}:F>\n(<t:{next_remind}:R>)",
            inline=True,
        )
        embed.add_field(
            name="Hạn 14 ngày Wispbyte",
            value=f"<t:{deadline}:F>\n(<t:{deadline}:R>)",
            inline=True,
        )
        await inter.response.send_message(embed=embed, ephemeral=True)


def setup(bot: commands.Bot):
    bot.add_cog(WispbyteReminder(bot))
