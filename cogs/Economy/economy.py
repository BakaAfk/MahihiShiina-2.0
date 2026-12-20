"""Economy slash commands: balance, daily, work, deposit, withdraw, pay, rob, richest, history, eco-admin."""

from __future__ import annotations

import asyncio
import random
import re
import time

import disnake
from disnake.ext import commands

import config
from utils.audit_logger import emit_log, emit_story_unlock_logs
from utils.economy_db import (
    CooldownError,
    EconomyError,
    InsufficientFundsError,
    compute_effective_bank_cap,
    compute_effective_cooldown,
    command_cooldown_seconds,
    currency_name,
    effective_command_cd_reduce_pct,
    fmt_coins,
    get_economy_db,
)
from utils.economy_dm import send_economy_dm
from utils.pathway_data import (
    DIGESTION_TRIGGER_CHANCE,
    FIRST_DISCOVERY_LORE,
    MATERIAL_DROP_CHANCE,
    MATERIAL_PITY_WORKS,
    get_job_def,
    get_pathway_def,
    make_digestion_bar,
)
from utils.story_pet_data import (
    GRADE_GIANT,
    WORK_SUB_SCENARIOS,
    build_special_bribe_scenario,
)
from utils.ui import (
    EmbedPaginatorView,
    Theme,
    chunk_items,
    disable_all_buttons,
    format_duration,
    info_embed,
    make_embed,
    rank_label,
    send_error,
    success_embed,
    warning_embed,
)

WORK_SCENARIOS = [
    "đánh 10 quả lọ liên tiếp",
    "ngồi đếm từng hạt gạo trong nồi cơm",
    "đi bán nước mía nhưng tự uống hết 8 ly",
    "dắt cá đi dạo quanh công viên",
    "xin cô Diệp nghỉ học nhưng 'em không học thì để cho các bạn khác học'",
    "quay lại với nyc",
    "làm thuê cho Thái tử Trọng Loan",
    "thua tài xỉu và đi làm côn ti bắt nin bắt gian",
    "nặn 6 3 ra 1",
    "x10 ra 9 xanh 1 hồng",
    "gánh 4 thằng ngu trong rank",
    "đập tdv như cái đb",
    "cuối tháng eco 3 bữa mì tôm",
    "bị thiểu năng trí tuệ",
    "làm diễn viên đóng vai ông chồng bất lực",
    "đẹp trai có j sai",
    "all in navi -2.5",
    "gian thương ssd đểu",
    "cướp ngân hàng",
    "code web tài xỉu",
]


def _parse_amount(raw: str, available: int) -> int:
    text = str(raw or "").strip().lower().replace(",", "").replace(".", "")
    if text in ("all", "max", "het", "hết"):
        return available
    if text in ("half", "nua", "nửa"):
        return available // 2
    try:
        val = int(text)
    except ValueError as exc:
        raise EconomyError("Số tiền không hợp lệ. Nhập số nguyên dương, `all`, hoặc `half`.") from exc
    if val <= 0:
        raise EconomyError("Số tiền phải lớn hơn 0.")
    return val


ID_CONFIG_KEYS = {
    "pawn_pct": "CCCD_CONFIG.pawn_pct",
    "redeem_pct": "CCCD_CONFIG.redeem_pct",
    "due_seconds": "CCCD_CONFIG.due_seconds",
    "steal_success_chance": "CCCD_CONFIG.steal_success_chance",
    "steal_cooldown_sec": "CCCD_CONFIG.steal_cooldown_sec",
    "min_payout": "CCCD_CONFIG.min_payout",
    "max_interest_pct": "CCCD_CONFIG.max_interest_pct",
    "min_due_seconds": "CCCD_CONFIG.min_due_seconds",
    "max_due_seconds": "CCCD_CONFIG.max_due_seconds",
    "cccd_shield_block_chance": "CCCD_CONFIG.cccd_shield_block_chance",
    "alias_cooldown_sec": "CCCD_CONFIG.alias_cooldown_sec",
}

_DURATION_PART_RE = re.compile(r"(\d+)\s*([smhdgp]|phut|phút|gio|giờ|ngay|ngày)?", re.IGNORECASE)


def parse_due_duration_seconds(raw: str, *, min_sec: int = 60, max_sec: int = 604800) -> int:
    """Parse flexible due-date duration string (e.g. '2h', '30m', '1d', '1h30m', or plain minutes '120')."""
    text = str(raw or "").strip().lower()
    if not text:
        raise EconomyError("Thời hạn trả không được để trống.")
    if text.isdigit():
        sec = int(text) * 60
    else:
        matches = list(_DURATION_PART_RE.finditer(text))
        if not matches or "".join(m.group(0) for m in matches).replace(" ", "") != text.replace(" ", ""):
            raise EconomyError("Thời hạn không hợp lệ. Nhập dạng `30m`, `2h`, `1d` hoặc số phút (ví dụ `120`).")
        sec = 0
        for m in matches:
            val = int(m.group(1))
            unit = (m.group(2) or "m").lower()
            if unit == "s":
                sec += val
            elif unit in ("m", "p", "phut", "phút"):
                sec += val * 60
            elif unit in ("h", "g", "gio", "giờ"):
                sec += val * 3600
            elif unit in ("d", "ngay", "ngày"):
                sec += val * 86400
    if sec < min_sec or sec > max_sec:
        raise EconomyError(
            f"Thời hạn vay phải nằm trong khoảng **{format_duration(min_sec)}** đến **{format_duration(max_sec)}**."
        )
    return sec


class BorrowIdDebtorSignView(disnake.ui.View):
    """Step 2 of /id borrow: Debtor confirms the interest rate & due date proposed by the lender."""

    def __init__(
        self,
        db,
        guild_id: int,
        debtor: disnake.abc.User,
        lender: disnake.abc.User,
        *,
        amount: int,
        interest_pct: int,
        due_seconds: int,
        min_payout: int,
    ):
        super().__init__(timeout=90)
        self.db = db
        self.guild_id = guild_id
        self.debtor = debtor
        self.lender = lender
        self.amount = amount
        self.interest_pct = interest_pct
        self.due_seconds = due_seconds
        self.min_payout = min_payout

    @disnake.ui.button(label="Ký giấy nợ & nhận tiền", style=disnake.ButtonStyle.success)
    async def sign_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        if interaction.author.id != self.debtor.id:
            await interaction.response.send_message(
                f"Chỉ người vay ({self.debtor.mention}) mới có quyền ký nhận khoản vay này.",
                ephemeral=True,
            )
            return
        try:
            res = await asyncio.to_thread(
                self.db.create_p2p_cccd_loan,
                self.guild_id,
                self.debtor.id,
                self.lender.id,
                amount=self.amount,
                interest_pct=self.interest_pct,
                due_seconds=self.due_seconds,
                min_payout=self.min_payout,
            )
        except InsufficientFundsError as exc:
            disable_all_buttons(self)
            await interaction.response.edit_message(
                embed=warning_embed(
                    "Chủ nợ không đủ tiền giải ngân",
                    f"Ví của {self.lender.mention} hiện không còn đủ **{fmt_coins(exc.required)}** để cho vay.",
                    requester=interaction.author,
                ),
                view=self,
            )
            return
        except EconomyError as exc:
            disable_all_buttons(self)
            await interaction.response.edit_message(
                embed=warning_embed("Không thể giải ngân", str(exc), requester=interaction.author),
                view=self,
            )
            return

        disable_all_buttons(self)
        embed = success_embed(
            "Đã ký hợp đồng vay thế chấp CCCD",
            (
                f"{self.debtor.mention} đã thế chấp **CCCD** cho {self.lender.mention} để vay tiền thành công.\n\n"
                f"- **Số tiền vay:** **+{fmt_coins(res['borrowed_amount'])}** *(chuyển từ ví {self.lender.mention})*\n"
                f"- **Lãi suất:** `{res['interest_pct']}%` -> **Tổng phải trả:** **{fmt_coins(res['redeem_total'])}**\n"
                f"- **Hạn trả (`/id redeem`):** <t:{res['due_ts']}:R>\n"
                f"- Quá hạn chưa trả sẽ bị **Anh Thơ Nụ siết nợ** tự động thu họ từ mọi khoản thu của {self.debtor.mention} chuyển về cho {self.lender.mention}."
            ),
            requester=interaction.author,
        )
        await interaction.response.edit_message(content=f"{self.debtor.mention} {self.lender.mention}", embed=embed, view=self)

    @disnake.ui.button(label="Hủy giao dịch", style=disnake.ButtonStyle.secondary)
    async def cancel_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        if interaction.author.id not in (self.debtor.id, self.lender.id):
            await interaction.response.send_message("Bạn không tham gia giao dịch này.", ephemeral=True)
            return
        disable_all_buttons(self)
        await interaction.response.edit_message(
            embed=warning_embed(
                "Đã hủy hợp đồng vay",
                f"{interaction.author.mention} đã hủy giao dịch vay thế chấp CCCD.",
                requester=interaction.author,
            ),
            view=self,
        )


class LenderLoanTermsModal(disnake.ui.Modal):
    """Modal for the lender (phú ông) to choose interest rate (%) and due duration."""

    def __init__(self, parent_view: "BorrowIdLenderView"):
        self.parent_view = parent_view
        cfg = parent_view.cccd_cfg
        default_interest = max(0, int(cfg.get("redeem_pct", 120)) - 100)
        max_interest = int(cfg.get("max_interest_pct", 200))
        components = [
            disnake.ui.TextInput(
                label=f"Lãi suất % (0 - {max_interest}%)",
                custom_id="interest_pct",
                style=disnake.TextInputStyle.short,
                placeholder="Ví dụ: 20 (vay 1,000 phải trả 1,200)",
                value=str(min(default_interest, max_interest)),
                min_length=1,
                max_length=4,
                required=True,
            ),
            disnake.ui.TextInput(
                label="Thời hạn trả (vd: 30m, 2h, 1d hoặc số phút)",
                custom_id="due_duration",
                style=disnake.TextInputStyle.short,
                placeholder="Ví dụ: 2h hoặc 120",
                value="2h",
                min_length=1,
                max_length=16,
                required=True,
            ),
        ]
        super().__init__(title="Đặt điều kiện cho vay CCCD", components=components)

    async def callback(self, inter: disnake.ModalInteraction):
        pv = self.parent_view
        cfg = pv.cccd_cfg
        max_interest = int(cfg.get("max_interest_pct", 200))
        min_due = int(cfg.get("min_due_seconds", 60))
        max_due = int(cfg.get("max_due_seconds", 604800))

        raw_interest = (inter.text_values.get("interest_pct") or "").strip()
        raw_due = (inter.text_values.get("due_duration") or "").strip()
        try:
            interest_pct = int(raw_interest)
        except ValueError:
            await inter.response.send_message(
                embed=warning_embed("Lãi suất không hợp lệ", "Vui lòng nhập số nguyên (ví dụ `20`)."),
                ephemeral=True,
            )
            return
        if interest_pct < 0 or interest_pct > max_interest:
            await inter.response.send_message(
                embed=warning_embed("Lãi suất vượt giới hạn", f"Lãi suất phải nằm trong khoảng `0%` đến `{max_interest}%`."),
                ephemeral=True,
            )
            return

        try:
            due_seconds = parse_due_duration_seconds(raw_due, min_sec=min_due, max_sec=max_due)
        except EconomyError as exc:
            await inter.response.send_message(embed=warning_embed("Thời hạn không hợp lệ", str(exc)), ephemeral=True)
            return

        redeem_total = max(pv.amount, int(round(pv.amount * (1.0 + interest_pct / 100.0))))
        sign_view = BorrowIdDebtorSignView(
            pv.db,
            pv.guild_id,
            pv.debtor,
            pv.lender,
            amount=pv.amount,
            interest_pct=interest_pct,
            due_seconds=due_seconds,
            min_payout=int(cfg.get("min_payout", 10)),
        )
        embed = make_embed(
            title="Đề nghị cho vay thế chấp CCCD",
            description=(
                f"Chủ nợ {pv.lender.mention} đã đưa ra điều kiện cho {pv.debtor.mention} vay:\n\n"
                f"- **Số tiền cho vay:** **{fmt_coins(pv.amount)}**\n"
                f"- **Lãi suất chủ nợ đặt:** `{interest_pct}%`\n"
                f"- **Tổng tiền phải trả để chuộc CCCD:** **{fmt_coins(redeem_total)}**\n"
                f"- **Thời hạn trả:** **{format_duration(due_seconds)}**\n\n"
                f"{pv.debtor.mention} bấm **Ký giấy nợ & nhận tiền** bên dưới nếu đồng ý với mức lãi và thời hạn này."
            ),
            color=Theme.INFO,
            requester=pv.lender,
        )
        await inter.response.edit_message(content=pv.debtor.mention, embed=embed, view=sign_view)


class BorrowIdLenderView(disnake.ui.View):
    """Step 1 of /id borrow: Debtor asks Lender for a loan; Lender sets interest & due date or declines."""

    def __init__(self, db, guild_id: int, debtor: disnake.abc.User, lender: disnake.abc.User, amount: int, cccd_cfg: dict):
        super().__init__(timeout=120)
        self.db = db
        self.guild_id = guild_id
        self.debtor = debtor
        self.lender = lender
        self.amount = amount
        self.cccd_cfg = cccd_cfg

    @disnake.ui.button(label="Đặt lãi suất & thời hạn cho vay", style=disnake.ButtonStyle.primary)
    async def set_terms_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        if interaction.author.id != self.lender.id:
            await interaction.response.send_message(
                f"Chỉ chủ nợ được hỏi vay ({self.lender.mention}) mới có thể ra điều kiện cho vay.",
                ephemeral=True,
            )
            return
        await interaction.response.send_modal(LenderLoanTermsModal(self))

    @disnake.ui.button(label="Từ chối cho vay", style=disnake.ButtonStyle.danger)
    async def decline_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        if interaction.author.id not in (self.lender.id, self.debtor.id):
            await interaction.response.send_message("Bạn không tham gia giao dịch này.", ephemeral=True)
            return
        disable_all_buttons(self)
        msg = (
            f"{self.lender.mention} đã từ chối cho {self.debtor.mention} vay tiền."
            if interaction.author.id == self.lender.id
            else f"{self.debtor.mention} đã hủy yêu cầu xin vay."
        )
        await interaction.response.edit_message(
            embed=warning_embed("Đã hủy yêu cầu vay", msg, requester=interaction.author),
            view=self,
        )


class StealIdAliasQuizView(disnake.ui.View):
    """Interactive 3-choice alias verification quiz for /id steal."""

    def __init__(
        self,
        cog: "EconomyCommands",
        guild_id: int,
        thief: disnake.abc.User,
        target: disnake.Member,
        *,
        target_alias: str,
        choices: list[str],
        cccd_cfg: dict,
    ):
        super().__init__(timeout=20)
        self.cog = cog
        self.guild_id = guild_id
        self.thief = thief
        self.target = target
        self.target_alias = target_alias
        self.cccd_cfg = cccd_cfg
        self._resolved = False
        self.message: disnake.Message | None = None

        for label in choices:
            btn = disnake.ui.Button(label=label[:80], style=disnake.ButtonStyle.primary)
            btn.callback = self._make_cb(label)
            self.add_item(btn)

    def _release_session(self):
        self.cog._active_steal_sessions.discard((self.guild_id, self.thief.id))

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.thief.id:
            await interaction.response.send_message(
                f"Chỉ {self.thief.mention} mới có quyền chọn đáp án cho lượt trộm này.",
                ephemeral=True,
            )
            return False
        return True

    async def _notify_target(self, result: dict) -> None:
        if result["success"]:
            outcome = (
                f"CCCD của bạn đã bị cầm cố để lấy **{fmt_coins(result['borrowed_amount'])}**.\n"
                f"Dùng `/id redeem` trả **{fmt_coins(result['redeem_total'])}** trước <t:{result['due_ts']}:F> "
                "để tránh bị tự động trừ thu nhập."
            )
        elif result.get("blocked_by_shield"):
            outcome = "Bảo Vệ CCCD đã chặn lượt trộm. Bạn đã dùng một khiên."
        else:
            outcome = "Lượt trộm thất bại. CCCD của bạn vẫn an toàn."
        if result.get("shield_broken"):
            outcome += "\nMột khiên Bảo Vệ CCCD của bạn đã vỡ."
        await send_economy_dm(
            self.target,
            "Có người trộm CCCD của bạn" if result["success"] else "Có người định trộm CCCD của bạn",
            f"{self.thief.mention} đã dùng `/id steal` nhắm vào bạn ở **{self.target.guild.name}**.\n{outcome}",
        )

    def _make_cb(self, chosen_alias: str):
        async def _cb(interaction: disnake.MessageInteraction):
            if self._resolved:
                return
            self._resolved = True
            self.stop()
            disable_all_buttons(self)

            guessed_correctly = chosen_alias.strip().lower() == self.target_alias.strip().lower()
            rate_pct = int(self.cccd_cfg.get("pawn_pct", 10))
            redeem_pct = int(self.cccd_cfg.get("redeem_pct", 120))
            due_seconds = int(self.cccd_cfg.get("due_seconds", 7200))
            try:
                res = await asyncio.to_thread(
                    self.cog.db.attempt_steal_cccd,
                    self.guild_id,
                    self.thief.id,
                    self.target.id,
                    guessed_correctly=guessed_correctly,
                    success_chance=float(self.cccd_cfg.get("steal_success_chance", 0.30)),
                    shield_block_chance=float(self.cccd_cfg.get("cccd_shield_block_chance", 0.70)),
                    cooldown_sec=int(self.cccd_cfg.get("steal_cooldown_sec", 7200)),
                    rate_pct=rate_pct,
                    redeem_pct=redeem_pct,
                    due_seconds=due_seconds,
                    min_payout=int(self.cccd_cfg.get("min_payout", 10)),
                )
            except EconomyError as exc:
                await interaction.response.edit_message(
                    embed=warning_embed("Không thể trộm CCCD", str(exc), requester=interaction.author),
                    view=self,
                )
                return
            finally:
                self._release_session()

            broken_note = (
                "\n*Vật phẩm **Bảo Vệ CCCD** của mục tiêu đã bị xuyên phá và vỡ vụn.*"
                if res.get("shield_broken")
                else ""
            )
            if res.get("wrong_alias"):
                embed = warning_embed(
                    "Đoán sai biệt danh — Trộm thất bại",
                    (
                        f"{self.thief.mention} chọn **{chosen_alias}** nhưng đó không phải biệt danh trên CCCD của {self.target.mention}.\n"
                        f"Phi vụ thất bại ngay lập tức. Thử lại <t:{res['next_steal_ts']}:R>."
                    ),
                    requester=interaction.author,
                )
            elif res.get("blocked_by_shield"):
                kept_txt = " *(Khiên không bị vỡ nhờ Câu Chuyện/Linh Thú!)*" if res.get("shield_kept") else ""
                t_unlocked = res.get("target_unlocked_stories") or ([res["target_unlocked_story"]] if res.get("target_unlocked_story") else [])
                t_story = _format_story_unlock_note(t_unlocked, prefix_user=self.target.mention)
                embed = warning_embed(
                    "Bị Bảo Vệ CCCD chặn đứng",
                    (
                        f"{self.thief.mention} đoán đúng biệt danh của {self.target.mention}, "
                        f"nhưng vật phẩm **Bảo Vệ CCCD** đã tự động kích hoạt chặn đứng pha trộm.{kept_txt} "
                        f"Thử lại <t:{res['next_steal_ts']}:R>.{t_story}"
                    ),
                    requester=interaction.author,
                )
            elif not res.get("success"):
                embed = warning_embed(
                    "Trộm CCCD thất bại",
                    (
                        f"{self.thief.mention} đoán đúng biệt danh của {self.target.mention} nhưng lúc rút ví lại bị phát hiện.{broken_note}\n"
                        f"Thử lại <t:{res['next_steal_ts']}:R>."
                    ),
                    requester=interaction.author,
                )
            else:
                s_unlocked = res.get("unlocked_stories") or ([res["unlocked_story"]] if res.get("unlocked_story") else [])
                story_txt = _format_story_unlock_note(s_unlocked)
                embed = success_embed(
                    "Trộm CCCD và cắm nhà cái thành công",
                    (
                        f"{self.thief.mention} đã đoán đúng biệt danh, trộm trót lọt CCCD của {self.target.mention} và đem cắm nhà cái.{broken_note}\n\n"
                        f"- {self.thief.mention} nhận **+{fmt_coins(res['borrowed_amount'])}** *({rate_pct}% tổng tài sản ví + bank)*.\n"
                        f"- {self.target.mention} phải dùng `/id redeem` trả **{fmt_coins(res['redeem_total'])}** *({redeem_pct}%)* trước <t:{res['due_ts']}:R>.\n"
                        f"- Quá hạn **{format_duration(due_seconds)}** chưa chuộc sẽ bị **Anh Thơ Nụ siết nợ** tự động thu họ mỗi khi có tiền.{story_txt}"
                    ),
                    requester=interaction.author,
                )
            mention = self.target.mention if res["success"] or res.get("blocked_by_shield") else None
            await asyncio.gather(
                interaction.response.edit_message(content=mention, embed=embed, view=self),
                self._notify_target(res),
            )
            if res.get("blocked_by_shield"):
                t_u = res.get("target_unlocked_stories") or ([res["target_unlocked_story"]] if res.get("target_unlocked_story") else [])
                await emit_story_unlock_logs(
                    self.cog.bot,
                    guild_id=self.guild_id,
                    actor=self.target,
                    channel=getattr(interaction, "channel", None),
                    unlocked_stories=t_u,
                    trigger_source="id_steal_defense",
                )
            elif res.get("success"):
                s_u = res.get("unlocked_stories") or ([res["unlocked_story"]] if res.get("unlocked_story") else [])
                await emit_story_unlock_logs(
                    self.cog.bot,
                    guild_id=self.guild_id,
                    actor=self.thief,
                    channel=getattr(interaction, "channel", None),
                    unlocked_stories=s_u,
                    trigger_source="id_steal",
                )

        return _cb

    async def on_timeout(self):
        if self._resolved:
            return
        self._resolved = True
        disable_all_buttons(self)
        try:
            result = await asyncio.to_thread(
                self.cog.db.attempt_steal_cccd,
                self.guild_id,
                self.thief.id,
                self.target.id,
                guessed_correctly=False,
                cooldown_sec=int(self.cccd_cfg.get("steal_cooldown_sec", 7200)),
                rate_pct=int(self.cccd_cfg.get("pawn_pct", 10)),
                min_payout=int(self.cccd_cfg.get("min_payout", 10)),
            )
        except Exception:
            result = None
        finally:
            self._release_session()
        if self.message is not None:
            try:
                await self.message.edit(
                    embed=warning_embed(
                        "Hết thời gian chọn biệt danh",
                        f"{self.thief.mention} chần chừ quá 20 giây nên bị phát hiện và chạy mất dép.",
                        requester=self.thief,
                    ),
                    view=self,
                )
            except Exception:
                pass
        if result is not None:
            await self._notify_target(result)


def _format_story_unlock_note(unlocked: dict | list[dict] | None, *, prefix_user: str = "") -> str:
    if not unlocked:
        return ""
    items = unlocked if isinstance(unlocked, list) else [unlocked]
    parts: list[str] = []
    for item in items:
        if not item:
            continue
        verb = "thăng cấp" if item.get("is_upgrade") else "khai sinh"
        who = f"{prefix_user} vừa {verb} Câu Chuyện" if prefix_user else f"Kênh Tinh Lưu khắc ghi Câu Chuyện mới ({verb})"
        parts.append(
            f"\n\n**[KÊNH TINH LƯU]** {who}: **{item['grade_tag']} {item['story_name']} — {item['grade_title']}**\n"
            f"*{item['lore_quote']}*"
        )
    return "".join(parts)


class WorkSubScenarioView(disnake.ui.View):
    """15-second ORV Sub-Scenario choice spawned during /work."""

    def __init__(
        self,
        bot: commands.Bot,
        db,
        guild_id: int,
        author: disnake.abc.User,
        *,
        job_id: str,
        base_wage: int,
        is_special_bribe: bool = False,
        bribe_amount: int = 5000,
    ):
        super().__init__(timeout=15.0)
        self.bot = bot
        self.db = db
        self.guild_id = guild_id
        self.author = author
        self.job_id = job_id
        self.base_wage = base_wage
        self.is_special_bribe = is_special_bribe
        self.bribe_amount = max(0, int(bribe_amount))
        self.resolved = False
        self.message: disnake.Message | None = None

        sc = (
            build_special_bribe_scenario(self.bribe_amount)
            if is_special_bribe
            else WORK_SUB_SCENARIOS.get(job_id, WORK_SUB_SCENARIOS["dunggay"])
        )
        self.scenario = sc
        self.safe_btn.label = sc["safe_btn"][:80]
        self.rebel_btn.label = sc["rebel_btn"][:80]

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.author.id:
            await interaction.response.send_message(
                f"Kịch Bản Phụ này chỉ dành riêng cho {self.author.mention}.",
                ephemeral=True,
            )
            return False
        return True

    async def _resolve(self, interaction: disnake.MessageInteraction, *, rebelled: bool) -> None:
        if self.resolved:
            await interaction.response.send_message(
                "Kịch Bản Phụ này đã được xử lý rồi.",
                ephemeral=True,
            )
            return
        self.resolved = True
        self.stop()
        disable_all_buttons(self)

        try:
            res = await asyncio.to_thread(
                self.db.resolve_work_sub_scenario,
                self.guild_id,
                self.author.id,
                self.job_id,
                rebelled=rebelled,
                base_wage=self.base_wage,
                is_special_bribe=self.is_special_bribe,
            )
        except EconomyError as exc:
            await interaction.response.edit_message(
                embed=warning_embed("Không thể xử lý Kịch Bản Phụ", str(exc), requester=interaction.author),
                view=self,
            )
            return

        unlocked_list = res.get("unlocked_stories") or ([res["unlocked_story"]] if res.get("unlocked_story") else [])
        unlock_txt = _format_story_unlock_note(unlocked_list)
        garnish_txt = (
            f"\n**Anh Thơ Nụ siết nợ:** Đã thu họ ngay **-{fmt_coins(res['garnished'])}** "
            f"(còn nợ `{fmt_coins(res['debt_remaining'])}`)."
            if res.get("garnished", 0) > 0
            else ""
        )

        if self.is_special_bribe:
            if not rebelled:
                embed = info_embed(
                    "Đã Nhận Phong Bì Thỏa Hiệp",
                    (
                        f"{self.author.mention} đã nhận ngay **+{fmt_coins(res['coin_delta'])}** và ký giấy đi làm đúng khuôn mẫu.{garnish_txt}\n"
                        f"*(Các Chòm Sao thở dài tiếc nuối rồi chuyển kênh...)*"
                        f"{unlock_txt}"
                    ),
                    requester=interaction.author,
                )
            else:
                embed = success_embed(
                    "Xé Nát Phong Bì — Huyền Thoại Phố Thị",
                    (
                        f"{self.author.mention} thẳng tay xé đôi chiếc phong bì **{fmt_coins(self.bribe_amount)}** trước sự chấn động của toàn Kênh Tinh Lưu!"
                        f"{unlock_txt}"
                    ),
                    requester=interaction.author,
                )
        elif not rebelled:
            embed = info_embed(
                "Hoàn Tất Theo Đúng Kịch Bản",
                (
                    f"{self.author.mention} chọn phương án an toàn và nhận thêm tiền bo **+{fmt_coins(res['coin_delta'])}** "
                    f"(Ví: **{fmt_coins(res['balance_after'])}**).{garnish_txt}"
                    f"{unlock_txt}"
                ),
                requester=interaction.author,
            )
        elif res["rebel_won"]:
            embed = success_embed(
                "Phá Vỡ Kịch Bản Thành Công",
                (
                    f"{self.scenario['win_text']}\n"
                    f"- Thưởng đột biến: **+{fmt_coins(res['coin_delta'])}** (Ví: **{fmt_coins(res['balance_after'])}**)\n"
                    f"- Nghề đã phá kịch bản: **`{res['rebel_jobs_count']}/7`**{garnish_txt}"
                    f"{unlock_txt}"
                ),
                requester=interaction.author,
            )
        else:
            loss_abs = abs(int(res["coin_delta"]))
            embed = warning_embed(
                "Phản Kháng Kịch Bản Gặp Sự Cố",
                (
                    f"{self.scenario['fail_text']}\n"
                    f"- Thiệt hại phát sinh: **`-{fmt_coins(loss_abs)}`** (Ví: **{fmt_coins(res['balance_after'])}**)"
                ),
                requester=interaction.author,
            )
        await interaction.response.edit_message(embed=embed, view=self)
        if unlocked_list:
            await emit_story_unlock_logs(
                self.bot,
                guild_id=self.guild_id,
                actor=self.author,
                channel=getattr(interaction, "channel", None),
                unlocked_stories=unlocked_list,
                trigger_source="work_sub_scenario",
            )

    @disnake.ui.button(label="Làm theo kịch bản", style=disnake.ButtonStyle.secondary)
    async def safe_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        await self._resolve(interaction, rebelled=False)

    @disnake.ui.button(label="Xé kịch bản!", style=disnake.ButtonStyle.danger)
    async def rebel_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        await self._resolve(interaction, rebelled=True)

    async def on_timeout(self) -> None:
        if self.resolved:
            return
        self.resolved = True
        disable_all_buttons(self)
        if self.message is not None:
            try:
                await self.message.edit(
                    embed=info_embed(
                        "Kịch Bản Phụ Đã Khép Lại",
                        f"Quá 15 giây không phản hồi — Kênh Tinh Lưu đã đóng luồng phát sóng của {self.author.mention}.",
                    ),
                    view=self,
                )
            except Exception:
                pass


class PotionDiscoveryView(disnake.ui.View):
    """Private (ephemeral) buttons shown when a mortal discovers a mysterious potion during /work."""

    def __init__(self, db, guild_id: int, user_id: int, pathway_id: str):
        super().__init__(timeout=180)
        self.db = db
        self.guild_id = guild_id
        self.user_id = user_id
        self.pathway_id = pathway_id

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if interaction.author.id != self.user_id:
            await interaction.response.send_message("Chỉ chủ nhân vật phẩm mới có thể thao tác.", ephemeral=True)
            return False
        return True

    @disnake.ui.button(label="Uống Ma Dược ngay", style=disnake.ButtonStyle.success)
    async def drink_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        try:
            res = await asyncio.to_thread(self.db.drink_stashed_potion, self.guild_id, self.user_id, self.pathway_id)
        except EconomyError as exc:
            await interaction.response.send_message(embed=warning_embed("Không thể uống", str(exc)), ephemeral=True)
            return
        pdef = get_pathway_def(res["pathway_id"])
        seq_info = res["profile"]["seq_info"]
        disable_all_buttons(self)
        embed = success_embed(
            "Thức tỉnh thành Phi Phàm Nhân",
            (
                f"Bạn đã uống **{pdef.potion_item_name}** và chính thức bước vào **{pdef.name}**.\n\n"
                f"- **Danh Sách hiện tại:** {seq_info['sequence_label']} — **{seq_info['sequence_name']}** (*{seq_info['tier_label']}*)\n"
                f"- **Thưởng `/work`:** `+{seq_info['work_bonus_pct']}%`\n\n"
                f"Thông tin **Phi Phàm Nhân** của bạn đã được hiển thị trong `/balance`. "
                f"Dùng `/pathway profile` để theo dõi tiêu hóa và đột phá (chỉ mình bạn thấy)."
            ),
            requester=interaction.author,
        )
        await interaction.response.edit_message(embed=embed, view=self)

    @disnake.ui.button(label="Cất vào kho chờ đợi", style=disnake.ButtonStyle.secondary)
    async def keep_btn(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        pdef = get_pathway_def(self.pathway_id)
        disable_all_buttons(self)
        embed = info_embed(
            "Đã cất Ma Dược vào kho",
            (
                f"Bạn đã cất gọn **{pdef.potion_item_name}** vào kho riêng tư.\n"
                f"Bạn có thể tiếp tục `/work` tìm Con Đường khác, hoặc dùng `/pathway awaken` bất cứ lúc nào để uống."
            ),
            requester=interaction.author,
        )
        await interaction.response.edit_message(embed=embed, view=self)


class EconomyCommands(commands.Cog):
    """Activity-based Economy commands."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.db = get_economy_db()
        self._active_steal_sessions: set[tuple[int, int]] = set()

    async def _ensure_enabled(self, inter: disnake.ApplicationCommandInteraction) -> bool:
        if inter.guild is None:
            await send_error(inter, "Lệnh Economy chỉ sử dụng trong server.")
            return False
        if not config.is_feature_enabled("economy", True):
            await send_error(inter, "Hệ thống Economy hiện đang tạm tắt trong cấu hình server.", title="Tính năng đang tắt")
            return False
        ch_err = config.check_economy_channel_access(getattr(inter, "channel", None))
        if ch_err:
            await send_error(inter, ch_err, title="Kênh bị giới hạn lệnh Economy")
            return False
        return True

    def _compute_user_bank_rules_sync(self, guild_id: int, user_id: int, net_worth: int) -> dict[str, int]:
        eco_cfg = config.get_setting("ECONOMY_CONFIG", {}) or {}
        abs_cap = int(eco_cfg.get("bank_max_balance", 0) or 0)
        base_pct = int(eco_cfg.get("bank_max_pct", 0) or 0)
        safe_floor = int(eco_cfg.get("bank_min_safe_floor", 500) or 0)
        base_fee = int(eco_cfg.get("bank_withdraw_fee_pct", 0) or 0)
        wd_cd = int(eco_cfg.get("bank_withdraw_cooldown_sec", 0) or 0)

        eff_pct = base_pct
        eff_fee = base_fee
        if config.is_feature_enabled("cultivation", True):
            mods = self.db.get_destiny_modifiers(guild_id, user_id)
            if abs_cap > 0:
                cap_pct = int(mods.get("bank_cap_pct", 0))
                if cap_pct > 0:
                    abs_cap = int(round(abs_cap * (1.0 + cap_pct / 100.0)))
            if 0 < base_pct < 100:
                eff_pct = min(85, base_pct + int(mods.get("bank_pct_bonus", 0)))
            if base_fee > 0:
                fee_red = int(mods.get("bank_fee_reduce_pct", 0))
                eff_fee = max(0, int(round(base_fee * (1.0 - fee_red / 100.0))))

        sp_bonuses = self.db.get_story_pet_bonuses(guild_id, user_id)
        sp_cap_pct = int(sp_bonuses.get("bank_cap_pct", 0))
        if sp_cap_pct > 0:
            if abs_cap > 0:
                abs_cap = int(round(abs_cap * (1.0 + sp_cap_pct / 100.0)))
            if 0 < base_pct < 100:
                eff_pct = min(90, eff_pct + sp_cap_pct)

        effective_cap = compute_effective_bank_cap(
            net_worth,
            max_bank_balance=abs_cap,
            max_bank_pct=eff_pct,
            safe_floor=safe_floor,
        )
        return {
            "abs_cap": abs_cap,
            "eff_pct": eff_pct,
            "safe_floor": safe_floor,
            "effective_cap": effective_cap,
            "eff_fee": eff_fee,
            "wd_cd": wd_cd,
        }

    async def _run_balance(self, inter: disnake.ApplicationCommandInteraction, member: disnake.Member | None):
        if not await self._ensure_enabled(inter):
            return
        target = member or inter.author
        if target.bot:
            await send_error(inter, "Bot không có ví tiền.")
            return

        wallet, rank = await asyncio.to_thread(
            lambda: (self.db.get_wallet(inter.guild.id, target.id), self.db.get_user_rank(inter.guild.id, target.id))
        )
        net_casino = wallet["casino_net"]
        net_sign = "+" if net_casino > 0 else ""

        embed = make_embed(
            title=f"Ví {currency_name()} — {target.display_name}",
            description=(
                f"Xếp hạng tài sản: **{rank_label(rank) if rank else 'Chưa xếp hạng'}** • "
                f"Chuỗi điểm danh: **{wallet['daily_streak']} ngày**"
            ),
            color=Theme.GOLD,
            author=target,
            thumbnail=target.display_avatar.url,
            requester=inter.author,
        )
        bank_rules = await asyncio.to_thread(
            self._compute_user_bank_rules_sync, inter.guild.id, target.id, wallet["net_worth"]
        )
        cult_prof = None
        if config.is_feature_enabled("cultivation", True):
            cult_prof = await asyncio.to_thread(self.db.get_cultivation_profile, inter.guild.id, target.id)
        eff_cap = bank_rules["effective_cap"]
        pct_label = f" ({bank_rules['eff_pct']}% tổng TS)" if bank_rules["eff_pct"] > 0 else ""
        bank_str = (
            f"**{fmt_coins(wallet['bank'])}** / `{fmt_coins(eff_cap)}`{pct_label}"
            if eff_cap > 0
            else f"**{fmt_coins(wallet['bank'])}**"
        )
        embed.add_field(name="Ví tiền mặt", value=f"**{fmt_coins(wallet['balance'])}**", inline=True)
        embed.add_field(name="Ngân hàng (An toàn)", value=bank_str, inline=True)
        embed.add_field(name="Tổng tài sản", value=f"**{fmt_coins(wallet['net_worth'])}**", inline=True)
        embed.add_field(
            name="Thu nhập từ Activity",
            value=f"**{fmt_coins(wallet['total_earned_activity'])}**\n*(Chat, Voice, Reaction, Daily, Work)*",
            inline=True,
        )
        embed.add_field(
            name="Thống kê Casino",
            value=(
                f"Số ván: **{wallet['games_played']:,}** • Thắng: **{wallet['win_rate']:.1f}%**\n"
                f"Tổng cược: `{fmt_coins(wallet['total_wagered'])}` • Lãi/lỗ: `{net_sign}{fmt_coins(net_casino)}`"
            ),
            inline=True,
        )
        if cult_prof is not None:
            r_info = cult_prof["realm"]
            nr_info = cult_prof["next_realm"]
            tuvi_txt = (
                f"{r_info['badge']} **{r_info['name']}** (`{cult_prof['exp']:,}/{nr_info['exp']:,} Tu Vi`)"
                if nr_info
                else f"{r_info['badge']} **{r_info['name']}** (`{cult_prof['exp']:,} Tu Vi` — Đỉnh Phong)"
            )
            embed.add_field(name="Cảnh giới Tu Luyện (/khivan)", value=tuvi_txt, inline=True)
        pathway_prof = await asyncio.to_thread(self.db.get_pathway_profile, inter.guild.id, target.id)
        seq_info = pathway_prof["seq_info"]
        if seq_info["is_beyonder"]:
            embed.add_field(
                name="Phi Phàm Nhân",
                value=(
                    f"**{seq_info['pathway_name']}**\n"
                    f"**{seq_info['sequence_label']}** — {seq_info['sequence_name']} (*{seq_info['tier_label']}*)"
                ),
                inline=True,
            )
        sp_bonuses = await asyncio.to_thread(self.db.get_story_pet_bonuses, inter.guild.id, target.id)
        if sp_bonuses["is_constellation"] or sp_bonuses["equipped_stories"]:
            s_lines: list[str] = []
            if sp_bonuses["is_constellation"]:
                c_title = sp_bonuses["constellation_title"] or "Chòm Sao Chưa Đặt Chân Danh"
                s_lines.append(f"Chòm Sao: **[{c_title}]**")
            for st in sp_bonuses["equipped_stories"]:
                s_lines.append(f"- {st['grade_tag']} **{st['name']}**")
            embed.add_field(
                name="Câu Chuyện & Chòm Sao (/story)",
                value="\n".join(s_lines),
                inline=True,
            )
        if sp_bonuses["equipped_pet"] is not None:
            ep = sp_bonuses["equipped_pet"]
            embed.add_field(
                name="Linh Thú Đồng Hành (/pet)",
                value=(
                    f"{ep['tier_tag']} **{ep['name']}**\n"
                    f"Cấp **Lv.{ep['level']}** • **{'★' * int(ep['stars'])}**"
                ),
                inline=True,
            )
        cccd_loan = await asyncio.to_thread(self.db.get_cccd_loan, inter.guild.id, target.id)
        if cccd_loan is not None:
            lender_note = (
                f" • Chủ nợ: <@{cccd_loan['lender_id']}>"
                if cccd_loan.get("loan_kind") == "p2p" and cccd_loan.get("lender_id")
                else " • Chủ nợ: Nhà cái"
            )
            if cccd_loan["is_overdue"]:
                cccd_txt = (
                    f"**Đang bị Anh Thơ Nụ siết nợ**{lender_note}\n"
                    f"Còn nợ: **{fmt_coins(cccd_loan['debt_remaining'])}** *(tự động thu họ khi có tiền)*"
                )
            else:
                cccd_txt = (
                    f"**CCCD đang bị thế chấp/cầm cố**{lender_note}\n"
                    f"Cần chuộc: **{fmt_coins(cccd_loan['debt_remaining'])}** • Hạn: <t:{cccd_loan['due_ts']}:R>"
                )
            embed.add_field(name="Tình trạng CCCD (/id redeem)", value=cccd_txt, inline=False)
        await inter.response.send_message(embed=embed)

    @commands.slash_command(name="balance", description="Xem số dư ví, ngân hàng và thống kê Economy")
    async def balance(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member = commands.Param(default=None, description="Thành viên muốn xem (bỏ trống = chính bạn)"),
    ):
        await self._run_balance(inter, member)

    @commands.slash_command(name="bal", description="Alias của /balance — Xem số dư ví tiền")
    async def bal(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member = commands.Param(default=None, description="Thành viên muốn xem"),
    ):
        await self._run_balance(inter, member)

    @commands.slash_command(name="daily", description="Điểm danh hằng ngày nhận coin và tích chuỗi streak")
    async def daily(self, inter: disnake.ApplicationCommandInteraction):
        if not await self._ensure_enabled(inter):
            return
        eco_cfg = config.get_setting("ECONOMY_CONFIG", {}) or {}
        cult_on = config.is_feature_enabled("cultivation", True)
        mods = await asyncio.to_thread(self.db.get_destiny_modifiers, inter.guild.id, inter.author.id) if cult_on else {}
        d_mult = 1.0 + int(mods.get("daily_reward_pct", 0)) / 100.0
        try:
            res = await asyncio.to_thread(
                self.db.claim_daily,
                inter.guild.id,
                inter.author.id,
                base=int(round(int(eco_cfg.get("daily_base", 250)) * d_mult)),
                streak_bonus=int(round(int(eco_cfg.get("daily_streak_bonus", 50)) * d_mult)),
                streak_cap=int(round(int(eco_cfg.get("daily_streak_cap", 700)) * d_mult)),
            )
        except CooldownError as exc:
            await inter.response.send_message(
                embed=warning_embed(
                    "Đã điểm danh hôm nay",
                    f"{exc}\nMở lại sau khoảng **{format_duration(exc.remaining_seconds)}**.",
                    requester=inter.author,
                ),
                ephemeral=True,
            )
            return

        exp_note = ""
        streak_box_note = ""
        if cult_on:
            exp_res = await asyncio.to_thread(self.db.add_cultivation_exp, inter.guild.id, inter.author.id, 120)
            exp_note = f"\nTu Vi tăng **+{exp_res['added_exp']:,}** (tổng `{exp_res['exp']:,}`)."
            if mods.get("has_than_tai_streak") and res["streak"] % 5 == 0:
                if await asyncio.to_thread(self.db.grant_inventory_by_effect, inter.guild.id, inter.author.id, "mystery_box", 1):
                    streak_box_note = "\n🎁 **Thần Tài Nhập Thể**: Chuỗi chia hết cho 5 — tặng **+1 Hộp Quà Bí Ẩn**!"

        freeze_note = (
            "\n*(Đã tự động dùng **1x Đóng Băng Streak Daily** để giữ nguyên chuỗi của bạn!)*"
            if res.get("freeze_used")
            else ""
        )
        garnish_note = (
            f"\n**Anh Thơ Nụ siết nợ:** Đã thu họ ngay **-{fmt_coins(res['garnished'])}** "
            f"(còn nợ `{fmt_coins(res['debt_remaining'])}`)."
            if res.get("garnished", 0) > 0
            else ""
        )
        pet_lv = res.get("pet_level_up")
        pet_note = (
            f"\nLinh Thú **{pet_lv['pet_name']}** đã lên cấp **Lv.{pet_lv['new_level']}**!"
            if pet_lv
            else ""
        )
        daily_unlocked = res.get("unlocked_stories") or ([res["unlocked_story"]] if res.get("unlocked_story") else [])
        story_note = _format_story_unlock_note(daily_unlocked)
        embed = success_embed(
            "Điểm danh thành công",
            f"Bạn nhận được **+{fmt_coins(res['reward'])}** vào ví tiền mặt!{freeze_note}{exp_note}{streak_box_note}{pet_note}{garnish_note}{story_note}",
            author=inter.author,
            requester=inter.author,
        )
        embed.add_field(name="Chuỗi điểm danh", value=f"**{res['streak']} ngày liên tiếp**", inline=True)
        embed.add_field(name="Số dư ví hiện tại", value=f"**{fmt_coins(res['balance'])}**", inline=True)
        await inter.response.send_message(embed=embed)

        if daily_unlocked:
            await emit_story_unlock_logs(
                self.bot,
                guild_id=inter.guild.id,
                actor=inter.author,
                channel=inter.channel,
                unlocked_stories=daily_unlocked,
                trigger_source="daily",
            )

        cult_cog = self.bot.get_cog("CultivationCommands")
        if cult_cog is not None and hasattr(cult_cog, "maybe_trigger_ky_ngo"):
            await cult_cog.maybe_trigger_ky_ngo(inter.channel, inter.guild.id, inter.author, source="daily")

    @commands.slash_command(name="work", description="Làm việc kiếm thêm coin theo thời gian hồi")
    async def work(self, inter: disnake.ApplicationCommandInteraction):
        if not await self._ensure_enabled(inter):
            return
        eco_cfg = config.get_setting("ECONOMY_CONFIG", {}) or {}
        pathway_cfg = config.get_setting("PATHWAY_CONFIG", {}) or {}
        cult_on = config.is_feature_enabled("cultivation", True)
        mods = await asyncio.to_thread(self.db.get_destiny_modifiers, inter.guild.id, inter.author.id) if cult_on else {}
        pathway_prof = await asyncio.to_thread(self.db.get_pathway_profile, inter.guild.id, inter.author.id)
        sp_bonuses = await asyncio.to_thread(self.db.get_story_pet_bonuses, inter.guild.id, inter.author.id)
        seq_info = pathway_prof["seq_info"]
        jdef = get_job_def(pathway_prof["job_id"])

        w_min = int(eco_cfg.get("work_min", 80))
        w_max = int(eco_cfg.get("work_max", 180))
        work_mods = mods if cult_on else {}
        story_work_cd = int(sp_bonuses["work_cd_pct"])
        cd_red = effective_command_cd_reduce_pct("work", work_mods, story_cd_pct=story_work_cd)
        cd = command_cooldown_seconds("work", work_mods, story_cd_pct=story_work_cd)
        raw_reward = random.randint(min(w_min, w_max), max(w_min, w_max))
        rebel_crit = sp_bonuses["rebel_proc_chance"] > 0 and random.random() < float(sp_bonuses["rebel_proc_chance"])
        eff_raw = raw_reward * (2 if rebel_crit else 1)
        w_pct = int(mods.get("work_reward_pct", 0)) + int(seq_info.get("work_bonus_pct", 0)) + int(sp_bonuses["pet_work_pct"])
        reward = max(1, int(round(eff_raw * (1.0 + w_pct / 100.0) * float(sp_bonuses["work_mult"]))))
        job = random.choice(jdef.work_scenarios) if jdef is not None else random.choice(WORK_SCENARIOS)

        try:
            res = await asyncio.to_thread(
                self.db.claim_work,
                inter.guild.id,
                inter.author.id,
                reward=reward,
                cooldown_sec=cd,
                job_title=job,
            )
        except CooldownError as exc:
            cd_note = f" *(đã áp dụng giảm hồi chiêu -{cd_red}%)*" if cd_red > 0 else ""
            await inter.response.send_message(
                embed=warning_embed(
                    "Đang trong thời gian nghỉ",
                    f"Bạn vừa làm việc xong. Hãy thử lại sau **{format_duration(exc.remaining_seconds)}**.{cd_note}",
                    requester=inter.author,
                ),
                ephemeral=True,
            )
            return

        tick = await asyncio.to_thread(
            self.db.process_work_pathway_tick,
            inter.guild.id,
            inter.author.id,
            lotm_drop_chance=float(pathway_cfg.get("lotm_drop_chance", 0.15)),
            special_drop_chance=float(pathway_cfg.get("special_drop_chance", 0.10)),
            affinity_drop_bonus=float(pathway_cfg.get("affinity_drop_bonus", 0.02)),
            beyonder_lotm_drop_chance=float(pathway_cfg.get("beyonder_lotm_drop_chance", 0.05)),
            beyonder_special_drop_chance=float(pathway_cfg.get("beyonder_special_drop_chance", 0.03)),
            beyonder_affinity_bonus=float(pathway_cfg.get("beyonder_affinity_bonus", 0.01)),
            potion_pity_max=int(pathway_cfg.get("potion_pity_works", 80)),
            digestion_chance=float(pathway_cfg.get("digestion_chance", DIGESTION_TRIGGER_CHANCE)),
            digestion_gain_min=int(pathway_cfg.get("digestion_gain_min", 20)),
            digestion_gain_max=int(pathway_cfg.get("digestion_gain_max", 30)),
            material_chance=float(pathway_cfg.get("material_drop_chance", MATERIAL_DROP_CHANCE)),
            material_pity_max=int(pathway_cfg.get("material_pity_works", MATERIAL_PITY_WORKS)),
            extra_digestion_bonus=int(sp_bonuses["rebel_digestion"]) if rebel_crit else 0,
        )

        exp_note = ""
        if cult_on:
            exp_res = await asyncio.to_thread(self.db.add_cultivation_exp, inter.guild.id, inter.author.id, 45)
            exp_note = f"\nTu Vi tăng **+{exp_res['added_exp']:,}**."

        job_prefix = f"**[{jdef.name}]** " if jdef is not None else ""
        rebel_note = "\n**[Thưởng Vượt Kịch Bản x2]** Nhân đôi lương gốc ca làm!" if rebel_crit else ""
        pet_lv = tick.get("pet_level_up")
        pet_note = (
            f"\nLinh Thú **{pet_lv['pet_name']}** đã lên cấp **Lv.{pet_lv['new_level']}**!"
            if pet_lv
            else ""
        )
        garnish_note = (
            f"\n**Anh Thơ Nụ siết nợ:** Đã thu họ ngay **-{fmt_coins(res['garnished'])}** "
            f"(còn nợ `{fmt_coins(res['debt_remaining'])}`)."
            if res.get("garnished", 0) > 0
            else ""
        )
        work_unlocked = res.get("unlocked_stories") or ([res["unlocked_story"]] if res.get("unlocked_story") else [])
        story_note = _format_story_unlock_note(work_unlocked)
        job_tip = "\n*Mẹo: Dùng `/pathway job` để chọn nghề nghiệp của riêng bạn.*" if jdef is None else ""

        embed = success_embed(
            "Hoàn thành công việc",
            f"{job_prefix}Bạn đã hoàn thành việc **{job}** và nhận được **+{fmt_coins(res['reward'])}**.{rebel_note}{exp_note}{pet_note}{garnish_note}{story_note}{job_tip}",
            author=inter.author,
            requester=inter.author,
        )
        work_cd_suffix = f" *({format_duration(cd)} • Giảm hồi -{cd_red}%)*" if cd_red > 0 else f" *({format_duration(cd)})*"
        embed.add_field(name="Ví hiện tại", value=f"**{fmt_coins(res['balance'])}**", inline=True)
        embed.add_field(name="Lần làm việc tiếp theo", value=f"<t:{res['next_work_ts']}:R>{work_cd_suffix}", inline=True)
        await inter.response.send_message(embed=embed)

        if work_unlocked:
            await emit_story_unlock_logs(
                self.bot,
                guild_id=inter.guild.id,
                actor=inter.author,
                channel=inter.channel,
                unlocked_stories=work_unlocked,
                trigger_source="work",
            )

        # Secret private (ephemeral) notification for Beyonder drops & digestion
        dropped_pid = tick.get("dropped_potion_id")
        dig_added = int(tick.get("digestion_added", 0))
        dropped_mat = bool(tick.get("dropped_material"))
        if dropped_pid or dig_added > 0 or dropped_mat:
            prof = tick["profile"]
            p_seq = prof["seq_info"]
            lines: list[str] = []
            view: disnake.ui.View | None = None

            if dropped_pid:
                pdef = get_pathway_def(dropped_pid)
                if tick.get("first_discovery"):
                    lines.append(FIRST_DISCOVERY_LORE)
                    lines.append("-" * 28)
                pity_tag = " *(Kích hoạt bảo hiểm)*" if tick.get("hit_pity") else ""
                lines.append(
                    f"**Bạn vừa nhặt được Ma Dược bí ẩn:** **{pdef.potion_item_name}**{pity_tag}\n"
                    f"- Con Đường: **{pdef.name}**\n"
                    f"- Danh Sách 9: **{pdef.sequence_name(9)}**"
                )
                if not p_seq["is_beyonder"]:
                    lines.append("\nBạn muốn **uống ngay** để trở thành Phi Phàm Nhân hay **cất vào kho** chờ đợi?")
                    view = PotionDiscoveryView(self.db, inter.guild.id, inter.author.id, pdef.id)
                else:
                    lines.append(
                        "\n*Đã tự động cất vào kho riêng. Bạn có thể mua **Thuốc Chuyển Đổi Con Đường (5,000)** ở `/shop` và dùng `/pathway switch` nếu muốn đổi Con Đường (giữ nguyên cấp Danh Sách).*"
                    )

            if dig_added > 0:
                lines.append(
                    f"\n**Tiêu hóa Ma Dược:** `+{dig_added}%` -> `{make_digestion_bar(prof['digestion'])}`"
                )
            if dropped_mat:
                cur_pdef = get_pathway_def(prof["pathway_id"])
                mat_name = cur_pdef.characteristic_name if cur_pdef else "Đặc Tính Phi Phàm"
                lines.append(
                    f"\n**Nhặt được nguyên liệu:** `+1 {mat_name}` (đang có **{prof['materials']}**)"
                )

            secret_embed = make_embed(
                title="Tín hiệu bí ẩn từ thế giới Phi Phàm",
                description="\n".join(lines),
                color=Theme.VOICE,
                requester=inter.author,
            )
            if view is not None:
                await inter.followup.send(embed=secret_embed, view=view, ephemeral=True)
            else:
                await inter.followup.send(embed=secret_embed, ephemeral=True)

        if config.is_feature_enabled("stories", True):
            raw_sub = config.get_nested("STORY_CONFIG.sub_scenario_chance", 0.12)
            sub_chance = 0.12 if raw_sub is None else float(raw_sub)
            if sub_chance > 0.0 and random.random() < sub_chance:
                s_prof = await asyncio.to_thread(self.db.get_story_profile, inter.guild.id, inter.author.id)
                rebel_owned = s_prof["owned_map"].get("rebel_scenario")
                is_bribe = (
                    len(s_prof["rebel_jobs"]) >= 7
                    and not s_prof["refused_bribe"]
                    and not s_prof["bribe_claimed"]
                    and (rebel_owned is None or int(rebel_owned["grade"]) < GRADE_GIANT)
                )
                raw_bribe = config.get_nested("STORY_CONFIG.bribe_reward_sc", 5000)
                bribe_amt = 5000 if raw_bribe is None else int(raw_bribe)
                eff_jid = jdef.id if jdef is not None else random.choice(tuple(WORK_SUB_SCENARIOS.keys()))
                sc_view = WorkSubScenarioView(
                    self.bot,
                    self.db,
                    inter.guild.id,
                    inter.author,
                    job_id=eff_jid,
                    base_wage=raw_reward,
                    is_special_bribe=is_bribe,
                    bribe_amount=bribe_amt,
                )
                sc_embed = make_embed(
                    title=sc_view.scenario["title"],
                    description=(
                        f"{inter.author.mention} — {sc_view.scenario['prompt']}\n\n"
                        "*Bạn có **15 giây** để đưa ra quyết định trước các Chòm Sao!*"
                    ),
                    color=Theme.WARNING,
                    requester=inter.author,
                )
                try:
                    sc_view.message = await inter.followup.send(embed=sc_embed, view=sc_view)
                except Exception:
                    pass

        cult_cog = self.bot.get_cog("CultivationCommands")
        if cult_cog is not None and hasattr(cult_cog, "maybe_trigger_ky_ngo"):
            await cult_cog.maybe_trigger_ky_ngo(inter.channel, inter.guild.id, inter.author, source="work")

    @commands.slash_command(name="deposit", description="Gửi coin từ ví vào ngân hàng (an toàn trước /rob)")
    async def deposit(
        self,
        inter: disnake.ApplicationCommandInteraction,
        amount: str = commands.Param(description="Số tiền muốn gửi (hoặc nhập 'all' / 'half')"),
    ):
        if not await self._ensure_enabled(inter):
            return
        wallet = await asyncio.to_thread(self.db.get_wallet, inter.guild.id, inter.author.id)
        rules = await asyncio.to_thread(
            self._compute_user_bank_rules_sync, inter.guild.id, inter.author.id, wallet["net_worth"]
        )
        eff_cap = rules["effective_cap"]
        try:
            if amount.strip().lower() in ("all", "max") and eff_cap > 0:
                remaining = max(0, eff_cap - wallet["bank"])
                if remaining <= 0:
                    pct_hint = f" ({rules['eff_pct']}% tổng tài sản)" if rules["eff_pct"] > 0 else ""
                    raise EconomyError(
                        f"Ngân hàng của bạn đã đạt giới hạn tối đa (**{fmt_coins(eff_cap)}**{pct_hint}). Không thể gửi thêm!"
                    )
                if wallet["balance"] <= 0:
                    raise InsufficientFundsError(wallet["balance"], 1, "Ví của bạn hiện không có coin để gửi.")
                parsed = min(wallet["balance"], remaining)
            else:
                parsed = _parse_amount(amount, wallet["balance"])
                if parsed <= 0:
                    raise InsufficientFundsError(wallet["balance"], 1, "Ví của bạn hiện không có coin để gửi.")
            updated = await asyncio.to_thread(
                self.db.bank_move,
                inter.guild.id,
                inter.author.id,
                parsed,
                direction="deposit",
                max_bank=rules["abs_cap"],
                max_bank_pct=rules["eff_pct"],
                safe_floor=rules["safe_floor"],
            )
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return

        embed = success_embed(
            "Đã gửi vào Ngân hàng",
            f"Đã chuyển **{fmt_coins(parsed)}** vào tài khoản ngân hàng an toàn.",
            requester=inter.author,
        )
        pct_hint = f" ({rules['eff_pct']}% tổng TS)" if rules["eff_pct"] > 0 else ""
        bank_after_str = (
            f"**{fmt_coins(updated['bank'])}** / `{fmt_coins(eff_cap)}`{pct_hint}"
            if eff_cap > 0
            else f"**{fmt_coins(updated['bank'])}**"
        )
        embed.add_field(name="Ví tiền mặt", value=f"**{fmt_coins(updated['balance'])}**", inline=True)
        embed.add_field(name="Ngân hàng", value=bank_after_str, inline=True)
        await inter.response.send_message(embed=embed)

    @commands.slash_command(name="withdraw", description="Rút coin từ ngân hàng về ví để sử dụng / đặt cược")
    async def withdraw(
        self,
        inter: disnake.ApplicationCommandInteraction,
        amount: str = commands.Param(description="Số tiền muốn rút (hoặc nhập 'all' / 'half')"),
    ):
        if not await self._ensure_enabled(inter):
            return
        wallet = await asyncio.to_thread(self.db.get_wallet, inter.guild.id, inter.author.id)
        rules = await asyncio.to_thread(
            self._compute_user_bank_rules_sync, inter.guild.id, inter.author.id, wallet["net_worth"]
        )
        try:
            parsed = _parse_amount(amount, wallet["bank"])
            if parsed <= 0:
                raise InsufficientFundsError(wallet["bank"], 1, "Ngân hàng của bạn hiện không có coin để rút.")
            updated = await asyncio.to_thread(
                self.db.bank_move,
                inter.guild.id,
                inter.author.id,
                parsed,
                direction="withdraw",
                withdraw_fee_pct=rules["eff_fee"],
                withdraw_cooldown_sec=rules["wd_cd"],
            )
        except CooldownError as exc:
            await inter.response.send_message(
                embed=warning_embed(
                    "Ngân hàng đang tạm khóa lượt rút",
                    f"Bạn vừa rút tiền gần đây. Có thể rút tiếp sau **{format_duration(exc.remaining_seconds)}**.",
                    requester=inter.author,
                ),
                ephemeral=True,
            )
            return
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return

        fee = int(updated.get("fee", 0) or 0)
        received = int(updated.get("received", parsed))
        fee_note = f" *(Phí rút {updated.get('fee_pct', 0)}%: `-{fmt_coins(fee)}`, thực nhận **{fmt_coins(received)}**)*" if fee > 0 else ""
        cd_note = f"\nLượt rút kế tiếp: <t:{updated['next_withdraw_ts']}:R>." if updated.get("next_withdraw_ts") else ""
        embed = success_embed(
            "Đã rút tiền từ Ngân hàng",
            f"Đã rút **{fmt_coins(parsed)}** về ví tiền mặt.{fee_note}{cd_note}",
            requester=inter.author,
        )
        embed.add_field(name="Ví tiền mặt", value=f"**{fmt_coins(updated['balance'])}**", inline=True)
        embed.add_field(name="Ngân hàng", value=f"**{fmt_coins(updated['bank'])}**", inline=True)
        await inter.response.send_message(embed=embed)

    @commands.slash_command(name="pay", description="Chuyển coin cho một thành viên khác")
    async def pay(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member = commands.Param(description="Người nhận coin"),
        amount: int = commands.Param(ge=1, description="Số tiền muốn chuyển"),
    ):
        if not await self._ensure_enabled(inter):
            return
        if member.bot:
            await send_error(inter, "Không thể chuyển coin cho bot.")
            return
        if member.id == inter.author.id:
            await send_error(inter, "Bạn không thể tự chuyển tiền cho chính mình.")
            return

        tax_pct = int(config.get_nested("ECONOMY_CONFIG.transfer_tax_pct", 0) or 0)
        if tax_pct > 0 and config.is_feature_enabled("cultivation", True):
            mods = await asyncio.to_thread(self.db.get_destiny_modifiers, inter.guild.id, inter.author.id)
            tax_red = int(mods.get("pay_tax_reduce_pct", 0))
            if tax_red > 0:
                tax_pct = max(0, int(round(tax_pct * (1.0 - tax_red / 100.0))))
        try:
            res = await asyncio.to_thread(
                self.db.transfer,
                inter.guild.id,
                inter.author.id,
                member.id,
                amount,
                tax_pct=tax_pct,
            )
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return

        tax_note = f"\nThuế giao dịch ({tax_pct}%): `{fmt_coins(res['tax'])}`" if res["tax"] > 0 else ""
        embed = success_embed(
            "Chuyển khoản thành công",
            f"{inter.author.mention} đã chuyển **{fmt_coins(res['received'])}** cho {member.mention}.{tax_note}",
            requester=inter.author,
        )
        embed.add_field(name="Ví còn lại của bạn", value=f"**{fmt_coins(res['sender_balance'])}**", inline=True)
        embed.add_field(name=f"Ví của {member.display_name}", value=f"**{fmt_coins(res['receiver_balance'])}**", inline=True)
        await inter.response.send_message(embed=embed)

        big_threshold = int(config.get_nested("CASINO_CONFIG.big_win_log_threshold", 5000) or 5000)
        await emit_log(
            self.bot,
            guild_id=inter.guild.id,
            category="economy",
            action="transfer",
            level="info",
            actor=inter.author,
            target=member,
            channel=inter.channel,
            title="Chuyển coin (/pay)",
            summary=f"{inter.author.display_name} chuyển {fmt_coins(res['received'])} cho {member.display_name} (thuế {res['tax']}).",
            details=res,
            send_to_discord=amount >= big_threshold,
            respect_ignore_user=False,
        )

    @commands.slash_command(name="rob", description="Thử cướp coin từ ví tiền mặt của thành viên khác")
    async def rob(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member = commands.Param(description="Mục tiêu muốn cướp"),
    ):
        if not await self._ensure_enabled(inter):
            return
        eco_cfg = config.get_setting("ECONOMY_CONFIG", {}) or {}
        if not eco_cfg.get("rob_enabled", True):
            await send_error(inter, "Tính năng `/rob` hiện đang tắt trong cấu hình server.", title="Đã tắt")
            return
        if member.bot or member.id == inter.author.id:
            await send_error(inter, "Hãy chọn một thành viên thật khác trong server.")
            return

        chance = int(eco_cfg.get("rob_success_chance", 40))
        min_pct = int(eco_cfg.get("rob_steal_min_pct", 15))
        max_pct = int(eco_cfg.get("rob_steal_max_pct", 35))
        fine_pct = int(eco_cfg.get("rob_fine_pct", 25))
        min_wallet = int(eco_cfg.get("rob_min_target_wallet", 100))

        cult_on = config.is_feature_enabled("cultivation", True)
        robber_mods = await asyncio.to_thread(self.db.get_destiny_modifiers, inter.guild.id, inter.author.id) if cult_on else {}
        target_mods = await asyncio.to_thread(self.db.get_destiny_modifiers, inter.guild.id, member.id) if cult_on else {}
        rob_cd_red = 0
        if cult_on:
            chance = max(5, min(85, chance + int(robber_mods.get("rob_chance_bonus", 0)) + int(target_mods.get("rob_vulnerability_bonus", 0))))
            fine_pct = max(5, min(80, fine_pct + int(robber_mods.get("rob_fine_delta_pct", 0))))
            rob_cd_red = int(robber_mods.get("rob_cd_reduce_pct", 0))
        cd = command_cooldown_seconds("rob", robber_mods)

        # Check rob_charm (+20% chance) only when not on cooldown & target eligible
        charm_used = False
        robber_w = await asyncio.to_thread(self.db.get_wallet, inter.guild.id, inter.author.id)
        target_w = await asyncio.to_thread(self.db.get_wallet, inter.guild.id, member.id)
        now_ts = int(time.time())
        if (robber_w["last_rob_ts"] <= 0 or (now_ts - robber_w["last_rob_ts"]) >= max(60, cd)) and target_w["balance"] >= min_wallet:
            if await asyncio.to_thread(self.db.consume_inventory_by_effect, inter.guild.id, inter.author.id, "rob_charm"):
                chance = min(95, chance + 20)
                charm_used = True

        success = random.randint(1, 100) <= chance
        steal_pct = random.randint(min(min_pct, max_pct), max(min_pct, max_pct))
        if cult_on:
            def_red = int(target_mods.get("rob_defense_reduce_pct", 0))
            if def_red > 0:
                steal_pct = max(1, int(round(steal_pct * (1.0 - def_red / 100.0))))

        rob_shield_block_chance = float(eco_cfg.get("rob_shield_block_chance", 0.70))
        try:
            res = await asyncio.to_thread(
                self.db.execute_rob,
                inter.guild.id,
                inter.author.id,
                member.id,
                success=success,
                steal_pct=steal_pct,
                fine_pct=fine_pct,
                min_target_wallet=min_wallet,
                cooldown_sec=cd,
                shield_block_chance=rob_shield_block_chance,
            )
        except CooldownError as exc:
            cd_note = f" *(đã áp dụng Khí Vận -{rob_cd_red}%)*" if rob_cd_red > 0 else ""
            await inter.response.send_message(
                embed=warning_embed(
                    "Đang bị cảnh sát để ý",
                    f"Bạn cần chờ **{format_duration(exc.remaining_seconds)}** nữa mới có thể dùng `/rob`.{cd_note}",
                    requester=inter.author,
                ),
                ephemeral=True,
            )
            return
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return

        hap_tinh_note = ""
        if cult_on and target_mods.get("has_hap_tinh"):
            ht_exp = await asyncio.to_thread(self.db.add_cultivation_exp, inter.guild.id, member.id, 150)
            hap_tinh_note = f"\n🌀 **Hấp Tinh Đại Pháp**: {member.mention} hấp thụ **+{ht_exp['added_exp']:,} Tu Vi**!"

        charm_note = "\n*(Đã dùng **Bùa Đạo Chích** +20% tỉ lệ thành công)*" if charm_used else ""
        shield_broken_note = (
            "\n*(**Khiên Chống Cướp** của mục tiêu đã bị xuyên phá và vỡ vụn)*"
            if res.get("shield_broken")
            else ""
        )
        robber_unlocked = res.get("unlocked_stories") or ([res["unlocked_story"]] if res.get("unlocked_story") else [])
        target_unlocked = res.get("target_unlocked_stories") or ([res["target_unlocked_story"]] if res.get("target_unlocked_story") else [])
        if res.get("shield_triggered"):
            kept_txt = " *(Khiên không bị vỡ nhờ Câu Chuyện/Linh Thú!)*" if res.get("shield_kept") else ""
            t_story = _format_story_unlock_note(target_unlocked, prefix_user=member.mention)
            embed = make_embed(
                title="Bị Chặn Bởi Khiên Chống Cướp!",
                description=(
                    f"{member.mention} đã **tự động kích hoạt Khiên Chống Cướp**!{kept_txt}\n"
                    f"{inter.author.mention} bị phản phạt gấp 1.5x: mất **{fmt_coins(res['amount'])}** bồi thường thẳng cho nạn nhân.{charm_note}{hap_tinh_note}{t_story}"
                ),
                color=Theme.PRIMARY,
                requester=inter.author,
            )
            embed.add_field(name="Ví của bạn", value=f"**{fmt_coins(res['robber_balance'])}**", inline=True)
            embed.add_field(name=f"Ví của {member.display_name}", value=f"**{fmt_coins(res['target_balance'])}**", inline=True)
        elif res["success"]:
            story_txt = _format_story_unlock_note(robber_unlocked)
            embed = make_embed(
                title="Phi vụ thành công",
                description=f"{inter.author.mention} đã lấy gọn **{fmt_coins(res['amount'])}** từ ví của {member.mention}!{charm_note}{shield_broken_note}{hap_tinh_note}{story_txt}",
                color=Theme.WARNING,
                requester=inter.author,
            )
            embed.add_field(name="Ví của bạn", value=f"**{fmt_coins(res['robber_balance'])}**", inline=True)
            embed.add_field(name=f"Ví của {member.display_name}", value=f"**{fmt_coins(res['target_balance'])}**", inline=True)
        else:
            t_story = _format_story_unlock_note(target_unlocked, prefix_user=member.mention)
            fine_text = (
                f"bị phạt **{fmt_coins(res['amount'])}** bồi thường cho {member.mention}"
                if res["amount"] > 0
                else "may mắn thoát được vì trong ví không còn xu nào"
            )
            embed = make_embed(
                title="Phi vụ thất bại",
                description=f"{inter.author.mention} bị bắt quả tang khi định cướp {member.mention} và {fine_text}.{charm_note}{shield_broken_note}{hap_tinh_note}{t_story}",
                color=Theme.ERROR,
                requester=inter.author,
            )
            embed.add_field(name="Ví của bạn", value=f"**{fmt_coins(res['robber_balance'])}**", inline=True)
            embed.add_field(name=f"Ví của {member.display_name}", value=f"**{fmt_coins(res['target_balance'])}**", inline=True)

        rob_cd_suffix = f" *({format_duration(cd)} • Khí Vận -{rob_cd_red}%)*" if rob_cd_red > 0 else f" *({format_duration(cd)})*"
        embed.add_field(name="Lần cướp tiếp theo", value=f"<t:{res['next_rob_ts']}:R>{rob_cd_suffix}", inline=True)

        if res["success"]:
            outcome = f"Bạn bị lấy **{fmt_coins(res['amount'])}**."
        else:
            outcome = f"Lượt cướp thất bại. Bạn nhận **{fmt_coins(res['amount'])}** tiền bồi thường."
        if res.get("shield_triggered"):
            outcome += " Một Khiên Chống Cướp đã chặn lượt này."
        elif res.get("shield_broken"):
            outcome += " Một Khiên Chống Cướp đã vỡ."
        await asyncio.gather(
            inter.response.send_message(embed=embed),
            send_economy_dm(
                member,
                "Bạn bị cướp coin" if res["success"] else "Có người định cướp coin của bạn",
                f"{inter.author.mention} đã dùng `/rob` nhắm vào bạn ở **{inter.guild.name}**.\n"
                f"{outcome}\nSố dư ví sau lượt này: **{fmt_coins(res['target_balance'])}**.",
            ),
        )

        await emit_log(
            self.bot,
            guild_id=inter.guild.id,
            category="economy",
            action="rob_success" if res["success"] else "rob_fail",
            level="info",
            actor=inter.author,
            target=member,
            channel=inter.channel,
            title="Cướp coin (/rob)",
            summary=f"{inter.author.display_name} {'cướp thành công' if res['success'] else 'cướp thất bại'} {fmt_coins(res['amount'])} từ {member.display_name}.",
            details=res,
            send_to_discord=False,
            respect_ignore_user=False,
        )
        if robber_unlocked:
            await emit_story_unlock_logs(
                self.bot,
                guild_id=inter.guild.id,
                actor=inter.author,
                channel=inter.channel,
                unlocked_stories=robber_unlocked,
                trigger_source="rob",
            )
        if target_unlocked:
            await emit_story_unlock_logs(
                self.bot,
                guild_id=inter.guild.id,
                actor=member,
                channel=inter.channel,
                unlocked_stories=target_unlocked,
                trigger_source="rob_defense",
            )

    async def _run_richest(self, inter: disnake.ApplicationCommandInteraction, mode: str):
        if not await self._ensure_enabled(inter):
            return
        rows = await asyncio.to_thread(self.db.get_leaderboard, inter.guild.id, sort_by=mode, limit=30)
        if not rows:
            await inter.response.send_message(
                embed=info_embed("Bảng xếp hạng trống", "Chưa có thành viên nào sở hữu coin trong server."),
                ephemeral=True,
            )
            return

        title_map = {
            "net_worth": f"Bảng xếp hạng Đại gia — {currency_name()}",
            "casino_profit": "Bảng xếp hạng Cao thủ Casino (Lãi ròng)",
            "activity": "Bảng xếp hạng Chăm chỉ Activity",
        }
        pages = chunk_items(rows, 10)
        embeds: list[disnake.Embed] = []
        for idx, chunk in enumerate(pages, start=1):
            lines = []
            offset = (idx - 1) * 10
            for pos, w in enumerate(chunk, start=offset + 1):
                uid = int(w["user_id"])
                m = inter.guild.get_member(uid)
                name = m.display_name if m else f"Member #{w['user_id'][-4:]}"
                if mode == "casino_profit":
                    sign = "+" if w["casino_net"] > 0 else ""
                    metric = f"**{sign}{fmt_coins(w['casino_net'])}** *(WR {w['win_rate']:.1f}% • {w['games_played']} ván)*"
                elif mode == "activity":
                    metric = f"**{fmt_coins(w['total_earned_activity'])}**"
                else:
                    metric = f"**{fmt_coins(w['net_worth'])}** *(Ví: {w['balance']:,} • Bank: {w['bank']:,})*"
                lines.append(f"{rank_label(pos)} **{name}** — {metric}")

            embeds.append(
                make_embed(
                    title=title_map.get(mode, title_map["net_worth"]),
                    description="\n".join(lines),
                    color=Theme.GOLD,
                    requester=inter.author,
                    footer=f"Trang {idx}/{len(pages)} • Top {len(rows)} thành viên",
                )
            )

        if len(embeds) == 1:
            await inter.response.send_message(embed=embeds[0])
        else:
            await inter.response.send_message(embed=embeds[0], view=EmbedPaginatorView(embeds, author_id=inter.author.id))

    @commands.slash_command(name="richest", description="Xem bảng xếp hạng giàu nhất & cao thủ Casino")
    async def richest(
        self,
        inter: disnake.ApplicationCommandInteraction,
        mode: str = commands.Param(
            default="net_worth",
            choices={"Tổng tài sản": "net_worth", "Lãi Casino": "casino_profit", "Thu nhập Activity": "activity"},
            description="Tiêu chí xếp hạng",
        ),
    ):
        await self._run_richest(inter, mode)

    @commands.slash_command(name="history", description="Xem lịch sử giao dịch gần nhất của bạn")
    async def history(
        self,
        inter: disnake.ApplicationCommandInteraction,
        page: int = commands.Param(default=1, ge=1, description="Số trang"),
    ):
        if not await self._ensure_enabled(inter):
            return
        res = await asyncio.to_thread(
            self.db.get_transactions, inter.guild.id, user_id=inter.author.id, page=page, page_size=10
        )
        items = res["items"]
        if not items:
            await inter.response.send_message(
                embed=info_embed("Chưa có giao dịch", "Bạn chưa có giao dịch nào được ghi nhận ở trang này."),
                ephemeral=True,
            )
            return

        lines = []
        for tx in items:
            sign = "+" if tx["delta"] >= 0 else ""
            lines.append(
                f"<t:{tx['created_at']}:R> • `{tx['source']}` (`{tx['tx_type']}`) • "
                f"**{sign}{fmt_coins(tx['delta'])}** -> `{tx['balance_after']:,}`"
            )

        embed = make_embed(
            title=f"Lịch sử giao dịch — {inter.author.display_name}",
            description="\n".join(lines),
            color=Theme.INFO,
            requester=inter.author,
            footer=f"Trang {res['page']}/{res['total_pages']} • Tổng {res['total']} giao dịch",
        )
        await inter.response.send_message(embed=embed, ephemeral=True)

    # --- Admin Economy Management ---

    @commands.slash_command(name="eco_admin", description="Quản trị số dư Economy của thành viên (Admin)")
    @commands.has_permissions(administrator=True)
    async def eco_admin(
        self,
        inter: disnake.ApplicationCommandInteraction,
        action: str = commands.Param(choices=["give", "take", "set", "reset"], description="Thao tác"),
        member: disnake.Member = commands.Param(description="Thành viên mục tiêu"),
        amount: int = commands.Param(default=0, ge=0, description="Số tiền (bỏ trống khi dùng reset)"),
        reason: str = commands.Param(default="Điều chỉnh bởi Admin", description="Lý do điều chỉnh"),
    ):
        if inter.guild is None:
            return
        if member.bot:
            await send_error(inter, "Không thể điều chỉnh ví cho bot.")
            return

        try:
            if action == "give":
                if amount <= 0:
                    raise EconomyError("Số tiền cộng phải > 0.")
                wallet = await asyncio.to_thread(
                    self.db.credit,
                    inter.guild.id,
                    member.id,
                    amount,
                    tx_type="admin_give",
                    source="admin_discord",
                    meta={"admin_id": str(inter.author.id), "reason": reason},
                )
                desc = f"Đã cộng **+{fmt_coins(amount)}** cho {member.mention}."
            elif action == "take":
                if amount <= 0:
                    raise EconomyError("Số tiền trừ phải > 0.")
                wallet = await asyncio.to_thread(
                    self.db.debit,
                    inter.guild.id,
                    member.id,
                    amount,
                    tx_type="admin_take",
                    source="admin_discord",
                    meta={"admin_id": str(inter.author.id), "reason": reason},
                    allow_clamp=True,
                )
                desc = f"Đã trừ **{fmt_coins(amount)}** từ ví của {member.mention}."
            elif action == "set":
                wallet = await asyncio.to_thread(
                    self.db.set_balance,
                    inter.guild.id,
                    member.id,
                    amount,
                    source="admin_discord",
                    meta={"admin_id": str(inter.author.id), "reason": reason},
                )
                desc = f"Đã đặt ví tiền mặt của {member.mention} thành **{fmt_coins(amount)}**."
            else:
                wallet = await asyncio.to_thread(
                    self.db.reset_wallet,
                    inter.guild.id,
                    member.id,
                    source="admin_discord",
                    meta={"admin_id": str(inter.author.id), "reason": reason},
                )
                desc = f"Đã đặt lại toàn bộ ví & ngân hàng của {member.mention} về **0**."
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return

        embed = success_embed("Đã cập nhật Economy", desc, requester=inter.author)
        embed.add_field(name="Ví mới", value=f"**{fmt_coins(wallet['balance'])}**", inline=True)
        embed.add_field(name="Ngân hàng", value=f"**{fmt_coins(wallet['bank'])}**", inline=True)
        embed.add_field(name="Lý do", value=reason, inline=False)
        await inter.response.send_message(embed=embed)

        await emit_log(
            self.bot,
            guild_id=inter.guild.id,
            category="economy",
            action=f"admin_{action}",
            level="warn",
            source="discord",
            actor=inter.author,
            target=member,
            channel=inter.channel,
            title=f"Admin Economy ({action})",
            summary=f"{inter.author.display_name} thực hiện {action} ({fmt_coins(amount)}) với {member.display_name}. Lý do: {reason}",
            details={"action": action, "amount": amount, "reason": reason, "wallet_after": wallet},
            respect_ignore_user=False,
        )

    @eco_admin.error
    async def eco_admin_error(self, inter: disnake.ApplicationCommandInteraction, error):
        if isinstance(error, commands.MissingPermissions):
            await send_error(inter, "Bạn cần quyền `Administrator` để dùng lệnh này.", title="Thiếu quyền hạn")
        else:
            await send_error(inter, f"Đã xảy ra lỗi: `{error}`")

    # --- /id Command Group (borrow, steal, redeem, alias, config) ---

    @commands.slash_command(
        name="id",
        description="Hệ thống CCCD: đặt biệt danh, thế chấp vay tiền, trộm CCCD và chuộc CCCD",
    )
    async def id_group(self, inter: disnake.ApplicationCommandInteraction):
        pass

    @id_group.sub_command(
        name="alias",
        description="Xem hoặc đặt biệt danh CCCD (tối đa 2 từ, đổi được sau mỗi 2 giờ)",
    )
    async def id_alias(
        self,
        inter: disnake.ApplicationCommandInteraction,
        name: str = commands.Param(
            default=None,
            description="Biệt danh CCCD tối đa 2 từ (bỏ trống để xem biệt danh hiện tại)",
        ),
    ):
        if not await self._ensure_enabled(inter):
            return
        cccd_cfg = config.get_setting("CCCD_CONFIG", {}) or {}
        alias_cd = int(cccd_cfg.get("alias_cooldown_sec", 7200))
        if name is None:
            info = await asyncio.to_thread(self.db.get_cccd_alias, inter.guild.id, inter.author.id)
            kind_note = (
                "*(biệt danh do bạn tự đặt)*"
                if info["is_custom"]
                else "*(biệt danh bí mật ngẫu nhiên — bạn có thể đổi ngay bằng `/id alias name:<2 từ>`)*"
            )
            embed = info_embed(
                "Biệt danh CCCD hiện tại",
                f"Biệt danh bí mật trên CCCD của bạn là: **`{info['alias']}`** {kind_note}\n"
                f"*(Tin nhắn này chỉ mình bạn thấy.)*",
                requester=inter.author,
            )
            await inter.response.send_message(embed=embed, ephemeral=True)
            return
        try:
            res = await asyncio.to_thread(
                self.db.set_cccd_alias,
                inter.guild.id,
                inter.author.id,
                name,
                cooldown_sec=alias_cd,
            )
        except CooldownError as exc:
            await inter.response.send_message(
                embed=warning_embed(
                    "Chưa thể đổi biệt danh CCCD",
                    f"Bạn vừa đổi biệt danh gần đây. Hãy thử lại sau **{format_duration(exc.remaining_seconds)}**.",
                    requester=inter.author,
                ),
                ephemeral=True,
            )
            return
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return

        embed = success_embed(
            "Đã cập nhật biệt danh CCCD",
            (
                f"Biệt danh CCCD hiện tại của bạn là: **`{res['alias']}`**\n"
                f"Lần đổi tiếp theo: <t:{res['next_alias_ts']}:R>.\n"
                f"*(Tin nhắn này chỉ mình bạn thấy để giữ bí mật trước kẻ trộm `/id steal`.)*"
            ),
            requester=inter.author,
        )
        await inter.response.send_message(embed=embed, ephemeral=True)

    @id_group.sub_command(
        name="borrow",
        description="Thế chấp CCCD của bạn để xin vay tiền từ chủ nợ (chủ nợ tự chọn lãi suất và thời hạn)",
    )
    async def id_borrow(
        self,
        inter: disnake.ApplicationCommandInteraction,
        lender: disnake.Member = commands.Param(description="Chủ nợ / phú ông bạn muốn xin vay tiền"),
        amount: str = commands.Param(description="Số tiền muốn xin vay"),
    ):
        if not await self._ensure_enabled(inter):
            return
        if lender.bot or lender.id == inter.author.id:
            await send_error(inter, "Không thể xin vay tiền từ bot hoặc từ chính bạn.")
            return

        cccd_cfg = config.get_setting("CCCD_CONFIG", {}) or {}
        min_payout = int(cccd_cfg.get("min_payout", 10))
        existing = await asyncio.to_thread(self.db.get_cccd_loan, inter.guild.id, inter.author.id)
        if existing is not None:
            await send_error(inter, "CCCD của bạn hiện đang bị thế chấp/cầm cố rồi, hãy `/id redeem` trước khi vay mới.")
            return

        lender_w = await asyncio.to_thread(self.db.get_wallet, inter.guild.id, lender.id)
        try:
            amt = _parse_amount(amount, lender_w["balance"])
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return
        if amt < min_payout:
            await send_error(inter, f"Số tiền xin vay tối thiểu là **{fmt_coins(min_payout)}**.")
            return
        if lender_w["balance"] < amt:
            await send_error(
                inter,
                f"Ví tiền mặt của {lender.mention} hiện không đủ **{fmt_coins(amt)}** để cho bạn vay.",
            )
            return

        embed = make_embed(
            title="Yêu cầu vay tiền thế chấp CCCD",
            description=(
                f"{inter.author.mention} mang **CCCD** đến xin vay {lender.mention} số tiền **{fmt_coins(amt)}**.\n\n"
                f"- {lender.mention} có thể bấm **Đặt lãi suất & thời hạn cho vay** để tự chọn mức lãi (%) và hạn trả.\n"
                f"- Sau khi chủ nợ ra điều kiện, {inter.author.mention} sẽ xem lại và ký xác nhận trước khi giải ngân.\n"
                f"- Nếu quá hạn không `/id redeem`, **Anh Thơ Nụ** sẽ tự động thu họ từ mọi nguồn thu của con nợ chuyển trả về cho {lender.mention}."
            ),
            color=Theme.WARNING,
            requester=inter.author,
        )
        view = BorrowIdLenderView(self.db, inter.guild.id, inter.author, lender, amt, cccd_cfg)
        await inter.response.send_message(content=lender.mention, embed=embed, view=view)

    async def _run_id_steal(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member,
    ) -> None:
        if not await self._ensure_enabled(inter):
            return
        if member.bot or member.id == inter.author.id:
            await send_error(inter, "Không thể trộm CCCD của bot hoặc của chính bạn.")
            return

        session_key = (inter.guild.id, inter.author.id)
        if session_key in self._active_steal_sessions:
            await send_error(inter, "Bạn đang có một lượt đoán biệt danh `/id steal` chưa hoàn thành.")
            return

        # Reserve immediately before the first await so concurrent calls cannot open two quizzes
        self._active_steal_sessions.add(session_key)
        quiz_sent = False
        view: StealIdAliasQuizView | None = None
        try:
            cccd_cfg = config.get_setting("CCCD_CONFIG", {}) or {}
            try:
                await asyncio.to_thread(
                    self.db.check_steal_cccd_ready,
                    inter.guild.id,
                    inter.author.id,
                    member.id,
                    cooldown_sec=int(cccd_cfg.get("steal_cooldown_sec", 7200)),
                    rate_pct=int(cccd_cfg.get("pawn_pct", 10)),
                    min_payout=int(cccd_cfg.get("min_payout", 10)),
                )
            except CooldownError as exc:
                await inter.response.send_message(
                    embed=warning_embed(
                        "Đang hồi chiêu /id steal",
                        f"Bạn vừa đi trộm CCCD gần đây. Hãy thử lại sau **{format_duration(exc.remaining_seconds)}**.",
                        requester=inter.author,
                    ),
                    ephemeral=True,
                )
                return
            except EconomyError as exc:
                await send_error(inter, str(exc))
                return

            quiz = await asyncio.to_thread(
                self.db.get_cccd_alias_quiz,
                inter.guild.id,
                member.id,
                fallback_name=member.display_name,
            )
            view = StealIdAliasQuizView(
                self,
                inter.guild.id,
                inter.author,
                member,
                target_alias=quiz["target_alias"],
                choices=quiz["choices"],
                cccd_cfg=cccd_cfg,
            )
            embed = make_embed(
                title="Xác minh biệt danh để trộm CCCD",
                description=(
                    f"{inter.author.mention} đang tiếp cận ví của {member.mention}.\n\n"
                    f"Chọn đúng **biệt danh CCCD** của {member.mention} trong 3 đáp án bên dưới trong vòng **20 giây** "
                    f"để có cơ hội trộm CCCD đem cắm nhà cái!"
                ),
                color=Theme.WARNING,
                requester=inter.author,
            )
            await inter.response.send_message(embed=embed, view=view)
            quiz_sent = True
        finally:
            if not quiz_sent:
                if view is not None:
                    view._resolved = True
                    view.stop()
                self._active_steal_sessions.discard(session_key)

        try:
            view.message = await inter.original_message()
        except Exception:
            pass

    @id_group.sub_command(
        name="steal",
        description="Đoán đúng biệt danh CCCD (1 trong 3) để có cơ hội trộm CCCD đem cắm nhà cái",
    )
    async def id_steal(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member = commands.Param(description="Mục tiêu muốn trộm CCCD"),
    ):
        await self._run_id_steal(inter, member)

    @id_group.sub_command(
        name="redeem",
        description="Trả nợ để chuộc lại CCCD đang bị thế chấp/cầm cố và gỡ siết nợ Anh Thơ Nụ",
    )
    async def id_redeem(self, inter: disnake.ApplicationCommandInteraction):
        if not await self._ensure_enabled(inter):
            return
        try:
            res = await asyncio.to_thread(self.db.redeem_cccd, inter.guild.id, inter.author.id)
        except InsufficientFundsError as exc:
            await send_error(
                inter,
                f"Tổng tiền ví + ngân hàng của bạn chưa đủ để chuộc CCCD (cần **{fmt_coins(exc.required)}**, hiện có **{fmt_coins(exc.available)}**).",
            )
            return
        except EconomyError as exc:
            await send_error(inter, str(exc))
            return

        repaid_to = (
            f" cho chủ nợ <@{res['lender_id']}>"
            if res.get("loan_kind") == "p2p" and res.get("lender_id")
            else " cho nhà cái"
        )
        redeem_unlocked = res.get("unlocked_stories") or ([res["unlocked_story"]] if res.get("unlocked_story") else [])
        story_txt = _format_story_unlock_note(redeem_unlocked)
        embed = success_embed(
            "Đã chuộc lại CCCD thành công",
            (
                f"Bạn đã thanh toán đủ **{fmt_coins(res['paid'])}**{repaid_to} "
                f"*(Ví: `{fmt_coins(res['from_wallet'])}` • Ngân hàng: `{fmt_coins(res['from_bank'])}`)* và lấy lại CCCD an toàn.\n"
                f"Anh Thơ Nụ đã rút quân khỏi nhà bạn.{story_txt}"
            ),
            requester=inter.author,
        )
        embed.add_field(name="Ví còn lại", value=f"**{fmt_coins(res['balance'])}**", inline=True)
        embed.add_field(name="Ngân hàng còn lại", value=f"**{fmt_coins(res['bank'])}**", inline=True)
        await inter.response.send_message(embed=embed)
        if redeem_unlocked:
            await emit_story_unlock_logs(
                self.bot,
                guild_id=inter.guild.id,
                actor=inter.author,
                channel=inter.channel,
                unlocked_stories=redeem_unlocked,
                trigger_source="id_redeem",
            )

    @id_group.sub_command(
        name="config",
        description="Xem hoặc chỉnh cấu hình CCCD, tỉ lệ trộm, tỉ lệ khiên & hồi chiêu biệt danh (Admin)",
    )
    @commands.has_permissions(manage_guild=True)
    async def id_config(
        self,
        inter: disnake.ApplicationCommandInteraction,
        setting: str = commands.Param(
            default=None,
            choices=list(ID_CONFIG_KEYS.keys()),
            description="Thông số muốn thay đổi (bỏ trống để xem toàn bộ)",
        ),
        value: str = commands.Param(default=None, description="Giá trị mới muốn đặt"),
    ):
        if inter.guild is None:
            await send_error(inter, "Lệnh này chỉ sử dụng trong server.")
            return
        if setting is None or value is None:
            cfg = config.get_setting("CCCD_CONFIG", {}) or {}
            lines = [f"- `{k}`: **{cfg.get(k)}**" for k in ID_CONFIG_KEYS]
            embed = info_embed("Cấu hình CCCD hiện tại", "\n".join(lines), requester=inter.author)
            await inter.response.send_message(embed=embed, ephemeral=True)
            return

        full_path = ID_CONFIG_KEYS[setting]
        try:
            await asyncio.to_thread(config.update_config_patch, {full_path: value.strip()})
        except (ValueError, TypeError) as exc:
            await send_error(inter, f"Giá trị không hợp lệ cho `{setting}`: {exc}")
            return

        embed = success_embed(
            "Đã cập nhật cấu hình CCCD",
            f"`{full_path}` = **{config.get_nested(full_path)}** *(đồng bộ ngay với Dashboard `/admin`)*.",
            requester=inter.author,
        )
        await inter.response.send_message(embed=embed, ephemeral=True)

    @id_config.error
    async def id_config_error(self, inter: disnake.ApplicationCommandInteraction, error):
        if isinstance(error, commands.MissingPermissions):
            await send_error(inter, "Bạn cần quyền `Manage Server` để dùng lệnh này.", title="Thiếu quyền hạn")
        else:
            await send_error(inter, f"Đã xảy ra lỗi: `{error}`")


def setup(bot: commands.Bot):
    bot.add_cog(EconomyCommands(bot))
