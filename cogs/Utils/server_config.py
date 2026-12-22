"""Server configuration slash commands (/config) synced with server_config.json and Audit Logs."""

from __future__ import annotations

import asyncio

import disnake
from disnake.ext import commands

import config
from utils.audit_logger import emit_log
from utils.ui import Theme, info_embed, make_embed, send_error, success_embed, truncate


CHANNEL_SETTINGS = {
    "log_channel": "LOG_CHANNEL_ID",
    "mod_log_channel": "LOGGING_CONFIG.mod_log_channel_id",
    "economy_log_channel": "LOGGING_CONFIG.economy_log_channel_id",
    "dm_dump_channel": "DM_DUMP_CHANNEL_ID",
    "hex_channel": "HEX_CHANNEL_ID",
    "poketwo_channel": "POKETWO_CHANNEL_ID",
    "pve_raid_channel": "PVE_CONFIG.raid_channel_id",
    "online_channel": "MEMBER_COUNTER_CHANNEL_IDS.online",
    "offline_channel": "MEMBER_COUNTER_CHANNEL_IDS.offline",
    "idle_channel": "MEMBER_COUNTER_CHANNEL_IDS.idle",
    "dnd_channel": "MEMBER_COUNTER_CHANNEL_IDS.dnd",
}

ROLE_SETTINGS = {
    "muted_role": "MUTED_ROLE_ID",
    "poketwo_ping_role": "POKETWO_PING_ROLE_ID",
}

FEATURE_CHOICES = list(config.DEFAULT_SETTINGS["FEATURE_FLAGS"].keys())
LOG_CATEGORY_CHOICES = list(config.DEFAULT_SETTINGS["LOGGING_CONFIG"]["categories"].keys())

ECONOMY_SETTING_CHOICES = [
    "currency_name",
    "currency_symbol",
    "msg_reward_min",
    "msg_reward_max",
    "msg_cooldown_sec",
    "msg_min_chars",
    "voice_reward_per_min",
    "voice_min_humans",
    "voice_stream_multiplier",
    "reaction_reward",
    "daily_base",
    "daily_streak_bonus",
    "daily_streak_cap",
    "work_min",
    "work_max",
    "work_cooldown_sec",
    "rob_enabled",
    "rob_success_chance",
    "rob_min_target_wallet",
    "rob_steal_min_pct",
    "rob_steal_max_pct",
    "rob_fine_pct",
    "rob_cooldown_sec",
    "rob_shield_block_chance",
    "bank_max_balance",
    "bank_max_pct",
    "bank_min_safe_floor",
    "bank_withdraw_fee_pct",
    "bank_withdraw_cooldown_sec",
    "transfer_tax_pct",
]


async def _autocomplete_economy_setting(inter: disnake.ApplicationCommandInteraction, user_input: str) -> list[str]:
    q = (user_input or "").strip().lower()
    matches = [k for k in ECONOMY_SETTING_CHOICES if q in k.lower()]
    return matches[:25]

CASINO_SETTING_CHOICES = [
    "min_bet",
    "max_bet",
    "pvp_max_bet",
    "pvp_house_rake_pct",
    "blackjack_natural_payout",
    "big_win_log_threshold",
    "taixiu_round_seconds",
    "games.blackjack",
    "games.slots",
    "games.taixiu",
    "games.coinflip",
    "games.dice",
    "games.mines",
    "games.tok",
    "games.duel",
    "games.russian_roulette",
]

PVE_SETTING_CHOICES = [
    "coin_multiplier",
    "exp_multiplier",
    "stamina_max",
    "stamina_regen_sec",
    "hunt_cost",
    "boss_cost",
    "loss_stamina_refund_pct",
    "hoi_linh_dan_stamina_gain",
    "hoi_linh_dan_shop_daily_limit",
    "forge_cost_multiplier",
    "raid_reward_multiplier",
    "raid_spawn_hour",
    "raid_duration_hours",
    "raid_tickets",
    "raid_min_account_age_days",
    "hunt_raid_spawn_chance",
    "captcha_actions_per_hour",
    "captcha_random_one_in",
    "hunt_event_chance",
]


async def _autocomplete_pve_setting(inter: disnake.ApplicationCommandInteraction, user_input: str) -> list[str]:
    q = (user_input or "").strip().lower()
    matches = [k for k in PVE_SETTING_CHOICES if q in k.lower()]
    return matches[:25]


class ServerConfig(commands.Cog):
    """Server config commands synced with Admin Web Dashboard."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    def _fmt_channel(self, guild: disnake.Guild | None, channel_id: int) -> str:
        if not channel_id:
            return "`[Mặc định/Chưa đặt]`"
        ch = guild.get_channel(int(channel_id)) if guild else None
        status = "[OK]" if ch else "[Chưa thấy]"
        return f"`{status}` <#{channel_id}>"

    def _fmt_role(self, guild: disnake.Guild | None, role_id: int) -> str:
        if not role_id:
            return "`[Chưa đặt]`"
        role = guild.get_role(int(role_id)) if guild else None
        status = "[OK]" if role else "[Chưa thấy]"
        return f"`{status}` <@&{role_id}>"

    def _fmt_channel_list(self, channel_ids: list[int], *, empty_text: str, limit: int = 8) -> str:
        cleaned = [int(x) for x in (channel_ids or []) if x]
        if not cleaned:
            return empty_text
        shown = ", ".join(f"<#{cid}>" for cid in cleaned[:limit])
        if len(cleaned) > limit:
            shown += f" *(+{len(cleaned) - limit} kênh khác)*"
        return shown

    async def _log_config_change(
        self,
        inter: disnake.ApplicationCommandInteraction,
        key: str,
        old_val,
        new_val,
    ) -> None:
        await emit_log(
            self.bot,
            guild_id=inter.guild.id if inter.guild else config.GUILD_ID,
            category="config",
            action="config_update",
            level="info",
            source="discord",
            actor=inter.author,
            channel=inter.channel,
            title=f"Cập nhật cấu hình ({key})",
            summary=f"{inter.author.display_name} đổi `{key}` từ `{old_val}` -> `{new_val}`.",
            details={"key": key, "before": old_val, "after": new_val},
            send_to_discord=False,
            respect_ignore_user=False,
        )

    def _current_config_embed(self, guild: disnake.Guild | None, requester: disnake.abc.User) -> disnake.Embed:
        eco = config.get_setting("ECONOMY_CONFIG", {}) or {}
        cas = config.get_setting("CASINO_CONFIG", {}) or {}
        log_cfg = config.get_setting("LOGGING_CONFIG", {}) or {}
        flags = config.get_setting("FEATURE_FLAGS", {}) or {}
        admin_roles = config.get_setting("ADMIN_ROLE_IDS", []) or []

        embed = make_embed(
            title="Cấu hình Bot cho Server",
            description=(
                "Cấu hình hiện tại được đồng bộ hai chiều giữa Discord `/config` và **Admin Web Dashboard (`/admin`)**."
            ),
            color=Theme.PRIMARY,
            thumbnail=guild.icon.url if guild and guild.icon else None,
            requester=requester,
        )
        embed.add_field(
            name="Kênh chức năng",
            value=(
                f"**Log chính:** {self._fmt_channel(guild, config.LOG_CHANNEL_ID)}\n"
                f"**Mod Log:** {self._fmt_channel(guild, log_cfg.get('mod_log_channel_id', 0))}\n"
                f"**Economy Log:** {self._fmt_channel(guild, log_cfg.get('economy_log_channel_id', 0))}\n"
                f"**Modmail:** {self._fmt_channel(guild, config.DM_DUMP_CHANNEL_ID)}\n"
                f"**Hex Decode:** {self._fmt_channel(guild, config.HEX_CHANNEL_ID)} • "
                f"**Poketwo:** {self._fmt_channel(guild, config.POKETWO_CHANNEL_ID)}\n"
                f"**Hung Thú (PvE):** {self._fmt_channel(guild, config.get_nested('PVE_CONFIG.raid_channel_id', 0))}"
            ),
            inline=False,
        )
        admin_roles_txt = ", ".join(f"<@&{rid}>" for rid in admin_roles) if admin_roles else "*(Chỉ Owner & Administrator)*"
        embed.add_field(
            name="Vai trò (Roles)",
            value=(
                f"**Muted:** {self._fmt_role(guild, config.MUTED_ROLE_ID)}\n"
                f"**Poketwo Ping:** {self._fmt_role(guild, config.POKETWO_PING_ROLE_ID)}\n"
                f"**Dashboard Admin:** {admin_roles_txt}"
            ),
            inline=True,
        )
        enabled_flags = [k for k, v in flags.items() if v]
        disabled_flags = [k for k, v in flags.items() if not v]
        embed.add_field(
            name="Tính năng (Feature Flags)",
            value=(
                f"Đang bật ({len(enabled_flags)}): `{', '.join(enabled_flags[:8])}`\n"
                + (f"Đang tắt ({len(disabled_flags)}): `{', '.join(disabled_flags)}`" if disabled_flags else "Tất cả đều đang bật")
            ),
            inline=True,
        )
        eco_allowed_txt = self._fmt_channel_list(
            eco.get("allowed_channel_ids", []),
            empty_text="Mọi kênh",
            limit=5,
        )
        eco_blocked_txt = self._fmt_channel_list(
            eco.get("blocked_channel_ids", []),
            empty_text="Không có",
            limit=5,
        )
        embed.add_field(
            name="Economy & Casino",
            value=(
                f"Tiền tệ: **{eco.get('currency_name', 'Shiina Coin')} (`{eco.get('currency_symbol', 'SC')}`)**\n"
                f"Chat: `{eco.get('msg_reward_min')}–{eco.get('msg_reward_max')}` / `{eco.get('msg_cooldown_sec')}s` • "
                f"Voice: `{eco.get('voice_reward_per_min')}/phút` (tối thiểu `{eco.get('voice_min_humans')}` người)\n"
                f"Daily: `{eco.get('daily_base')}` (+`{eco.get('daily_streak_bonus')}`/ngày) • "
                f"Cược PvE: `{cas.get('min_bet'):,}–{cas.get('max_bet'):,}` • PvP Max: `{cas.get('pvp_max_bet'):,}` (Rake `{cas.get('pvp_house_rake_pct')}%`)\n"
                f"Kênh lệnh Economy: {eco_allowed_txt} • Kênh chặn lệnh: {eco_blocked_txt}"
            ),
            inline=False,
        )
        active_log_cats = [k for k, v in (log_cfg.get("categories") or {}).items() if v]
        dash_url = str(getattr(config, "DASHBOARD_PUBLIC_URL", "")).rstrip("/")
        embed.add_field(
            name="Logging & Web Admin",
            value=(
                f"DB Log: **{'Bật' if log_cfg.get('db_enabled', True) else 'Tắt'}** • "
                f"Discord Log: **{'Bật' if log_cfg.get('discord_enabled', True) else 'Tắt'}** • "
                f"Lưu trữ: `{log_cfg.get('retention_days', 90)} ngày`\n"
                f"Danh mục log bật: `{', '.join(active_log_cats) or 'Không có'}`\n"
                f"Admin Panel: `{dash_url}/admin` *(dùng `/admin login` để đăng nhập)*"
            ),
            inline=False,
        )
        return embed

    @commands.slash_command(name="config", description="Cấu hình toàn bộ hệ thống bot cho server (Admin)")
    @commands.has_permissions(administrator=True)
    async def config_command(self, inter: disnake.ApplicationCommandInteraction):
        # Callback cha không gửi phản hồi để tránh lỗi InteractionResponded trước khi chạy lệnh con
        pass

    @config_command.sub_command(name="show", description="Xem tổng quan cấu hình hiện tại")
    @commands.has_permissions(administrator=True)
    async def config_show(self, inter: disnake.ApplicationCommandInteraction):
        await inter.response.send_message(embed=self._current_config_embed(inter.guild, inter.author), ephemeral=True)

    @config_command.sub_command(name="channel", description="Gán kênh cho một chức năng")
    @commands.has_permissions(administrator=True)
    async def config_channel(
        self,
        inter: disnake.ApplicationCommandInteraction,
        setting: str = commands.Param(choices=list(CHANNEL_SETTINGS.keys())),
        channel: disnake.abc.GuildChannel = commands.Param(
            channel_types=[disnake.ChannelType.text, disnake.ChannelType.voice],
            description="Chọn kênh text hoặc voice",
        ),
    ):
        dotted = CHANNEL_SETTINGS[setting]
        old_val, new_val = config.set_nested(dotted, channel.id)
        await self._log_config_change(inter, dotted, old_val, new_val)
        embed = success_embed(
            "Đã cập nhật Channel Config",
            f"Thiết lập **`{setting}`** đã được gán cho {channel.mention}.",
            requester=inter.author,
        )
        await inter.response.send_message(embed=embed, ephemeral=True)

    @config_command.sub_command(name="role", description="Gán role cho một chức năng")
    @commands.has_permissions(administrator=True)
    async def config_role(
        self,
        inter: disnake.ApplicationCommandInteraction,
        setting: str = commands.Param(choices=list(ROLE_SETTINGS.keys())),
        role: disnake.Role = commands.Param(),
    ):
        dotted = ROLE_SETTINGS[setting]
        old_val, new_val = config.set_nested(dotted, role.id)
        await self._log_config_change(inter, dotted, old_val, new_val)
        embed = success_embed(
            "Đã cập nhật Role Config",
            f"Thiết lập **`{setting}`** đã được gán cho {role.mention}.",
            requester=inter.author,
        )
        await inter.response.send_message(embed=embed, ephemeral=True)

    @config_command.sub_command(name="toggle", description="Bật hoặc tắt nhanh một module/tính năng")
    @commands.has_permissions(administrator=True)
    async def config_toggle(
        self,
        inter: disnake.ApplicationCommandInteraction,
        feature: str = commands.Param(choices=FEATURE_CHOICES, description="Tên tính năng"),
        enabled: bool = commands.Param(description="True = Bật, False = Tắt"),
    ):
        dotted = f"FEATURE_FLAGS.{feature}"
        old_val, new_val = config.set_nested(dotted, enabled)
        await self._log_config_change(inter, dotted, old_val, new_val)
        state = "ĐÃ BẬT" if new_val else "ĐÃ TẮT"
        await inter.response.send_message(
            embed=success_embed("Đã cập nhật Feature Flag", f"Tính năng **`{feature}`** hiện **{state}**.", requester=inter.author),
            ephemeral=True,
        )

    @config_command.sub_command(name="economy", description="Chỉnh thông số hệ thống Economy")
    @commands.has_permissions(administrator=True)
    async def config_economy(
        self,
        inter: disnake.ApplicationCommandInteraction,
        setting: str = commands.Param(autocomplete=_autocomplete_economy_setting, description="Tham số Economy"),
        value: str = commands.Param(description="Giá trị mới"),
    ):
        if setting not in ECONOMY_SETTING_CHOICES:
            await send_error(
                inter,
                f"Tham số `{setting}` không hợp lệ. Hãy chọn từ gợi ý autocomplete của lệnh.",
                title="Tham số không hợp lệ",
            )
            return
        dotted = f"ECONOMY_CONFIG.{setting}"
        try:
            old_val, new_val = config.set_nested(dotted, value)
        except ValueError as exc:
            await send_error(inter, str(exc), title="Giá trị không hợp lệ")
            return
        await self._log_config_change(inter, dotted, old_val, new_val)
        await inter.response.send_message(
            embed=success_embed(
                "Đã cập nhật Economy Config",
                f"**`{setting}`**: `{old_val}` -> **`{new_val}`**",
                requester=inter.author,
            ),
            ephemeral=True,
        )

    async def _run_economy_channel(
        self,
        inter: disnake.ApplicationCommandInteraction,
        *,
        mode: str,
        action: str,
        channel: disnake.abc.GuildChannel | None = None,
    ) -> None:
        allowed_key = "ECONOMY_CONFIG.allowed_channel_ids"
        blocked_key = "ECONOMY_CONFIG.blocked_channel_ids"
        target_key = allowed_key if mode == "allow" else blocked_key
        opposite_key = blocked_key if mode == "allow" else allowed_key
        list_label = "được phép dùng lệnh Economy" if mode == "allow" else "không được dùng lệnh Economy"

        def _summary_lines() -> str:
            cur_allowed = config.get_nested(allowed_key, []) or []
            cur_blocked = config.get_nested(blocked_key, []) or []
            allowed_str = self._fmt_channel_list(
                cur_allowed,
                empty_text="*(Mặc định: Mọi kênh chưa bị chặn)*",
                limit=15,
            )
            blocked_str = self._fmt_channel_list(
                cur_blocked,
                empty_text="*(Không có kênh nào bị chặn)*",
                limit=15,
            )
            return (
                f"**Kênh được dùng lệnh Economy:** {allowed_str}\n"
                f"**Kênh không được dùng lệnh Economy:** {blocked_str}"
            )

        if action == "list":
            embed = info_embed(
                "Cấu hình kênh dùng lệnh Economy",
                (
                    f"{_summary_lines()}\n\n"
                    "*Mặc định khi danh sách kênh được dùng để trống, thành viên có thể dùng lệnh Economy ở mọi kênh "
                    "ngoại trừ các kênh nằm trong danh sách chặn.*"
                ),
                requester=inter.author,
            )
            await inter.response.send_message(embed=embed, ephemeral=True)
            return

        if action == "clear":
            changes = await asyncio.to_thread(config.update_config_patch, {target_key: []})
            for chg in changes:
                await self._log_config_change(inter, chg["key"], chg["old"], chg["new"])
            note = (
                "Đã xóa giới hạn kênh cho phép -> **Mặc định dùng lệnh Economy ở mọi kênh** (trừ các kênh bị chặn)."
                if mode == "allow"
                else "Đã xóa toàn bộ danh sách kênh bị chặn dùng lệnh Economy."
            )
            await inter.response.send_message(
                embed=success_embed(
                    "Đã cập nhật kênh lệnh Economy",
                    f"{note}\n\n{_summary_lines()}",
                    requester=inter.author,
                ),
                ephemeral=True,
            )
            return

        if channel is None:
            await send_error(inter, "Vui lòng chọn `channel` khi thực hiện thao tác thêm hoặc gỡ kênh.")
            return

        if getattr(channel, "type", None) == disnake.ChannelType.category:
            await send_error(inter, "Vui lòng chọn kênh cụ thể thay vì danh mục (Category).")
            return

        cid = int(channel.id)
        cur_target = [int(x) for x in (config.get_nested(target_key, []) or []) if x]
        cur_opposite = [int(x) for x in (config.get_nested(opposite_key, []) or []) if x]

        if action == "add":
            if cid not in cur_target:
                cur_target.append(cid)
            removed_opposite = cid in cur_opposite
            if removed_opposite:
                cur_opposite = [x for x in cur_opposite if x != cid]
            patch = {target_key: cur_target, opposite_key: cur_opposite}
            changes = await asyncio.to_thread(config.update_config_patch, patch)
            for chg in changes:
                await self._log_config_change(inter, chg["key"], chg["old"], chg["new"])
            extra_note = (
                " *(đồng thời đã gỡ khỏi danh sách ngược lại)*"
                if removed_opposite
                else ""
            )
            msg = f"Đã thêm {channel.mention} vào danh sách kênh **{list_label}**{extra_note}."
        else:
            cur_target = [x for x in cur_target if x != cid]
            changes = await asyncio.to_thread(config.update_config_patch, {target_key: cur_target})
            for chg in changes:
                await self._log_config_change(inter, chg["key"], chg["old"], chg["new"])
            msg = f"Đã gỡ {channel.mention} khỏi danh sách kênh **{list_label}**."

        await inter.response.send_message(
            embed=success_embed(
                "Đã cập nhật kênh lệnh Economy",
                f"{msg}\n\n{_summary_lines()}",
                requester=inter.author,
            ),
            ephemeral=True,
        )

    @config_command.sub_command(
        name="economy_channel",
        description="Cấu hình các kênh được phép dùng hoặc không được dùng lệnh Economy",
    )
    @commands.has_permissions(administrator=True)
    async def config_economy_channel(
        self,
        inter: disnake.ApplicationCommandInteraction,
        mode: str = commands.Param(
            choices={"Kênh được dùng": "allow", "Kênh không được dùng": "block"},
            description="Chọn danh sách kênh được phép dùng hoặc không được dùng lệnh Economy",
        ),
        action: str = commands.Param(
            choices={"Xem danh sách": "list", "Thêm kênh": "add", "Gỡ kênh": "remove", "Xóa toàn bộ": "clear"},
            description="Thao tác với danh sách kênh",
        ),
        channel: disnake.abc.GuildChannel = commands.Param(
            default=None,
            description="Kênh áp dụng (cần chọn khi Thêm kênh hoặc Gỡ kênh)",
        ),
    ):
        await self._run_economy_channel(inter, mode=mode, action=action, channel=channel)

    @config_command.sub_command(name="casino", description="Chỉnh thông số hoặc bật/tắt trò chơi Casino")
    @commands.has_permissions(administrator=True)
    async def config_casino(
        self,
        inter: disnake.ApplicationCommandInteraction,
        setting: str = commands.Param(choices=CASINO_SETTING_CHOICES, description="Tham số Casino hoặc games.<tên>"),
        value: str = commands.Param(description="Giá trị mới (số hoặc true/false)"),
    ):
        dotted = f"CASINO_CONFIG.{setting}"
        try:
            old_val, new_val = config.set_nested(dotted, value)
        except ValueError as exc:
            await send_error(inter, str(exc), title="Giá trị không hợp lệ")
            return
        await self._log_config_change(inter, dotted, old_val, new_val)
        await inter.response.send_message(
            embed=success_embed(
                "Đã cập nhật Casino Config",
                f"**`{setting}`**: `{old_val}` -> **`{new_val}`**",
                requester=inter.author,
            ),
            ephemeral=True,
        )

    @config_command.sub_command(name="pve", description="Chỉnh thông số Trấn Yêu Tháp (PVE_CONFIG & tỉ lệ Kỳ Ngộ khi Săn Yêu)")
    @commands.has_permissions(administrator=True)
    async def config_pve(
        self,
        inter: disnake.ApplicationCommandInteraction,
        setting: str = commands.Param(autocomplete=_autocomplete_pve_setting, description="Tham số PvE Trấn Yêu Tháp"),
        value: str = commands.Param(description="Giá trị mới"),
    ):
        if setting not in PVE_SETTING_CHOICES:
            await send_error(
                inter,
                f"Tham số `{setting}` không hợp lệ. Hãy chọn từ gợi ý autocomplete của lệnh.",
                title="Tham số không hợp lệ",
            )
            return
        dotted = (
            "CULTIVATION_CONFIG.hunt_event_chance"
            if setting == "hunt_event_chance"
            else f"PVE_CONFIG.{setting}"
        )
        try:
            old_val, new_val = config.set_nested(dotted, value)
        except ValueError as exc:
            await send_error(inter, str(exc), title="Giá trị không hợp lệ")
            return
        await self._log_config_change(inter, dotted, old_val, new_val)
        await inter.response.send_message(
            embed=success_embed(
                "Đã cập nhật PvE Config",
                f"**`{dotted}`**: `{old_val}` -> **`{new_val}`**",
                requester=inter.author,
            ),
            ephemeral=True,
        )

    @config_command.sub_command(
        name="pve_channel",
        description="Quản lý danh sách kênh riêng được phép dùng lệnh PvE (PVE_CONFIG.allowed_channel_ids)",
    )
    @commands.has_permissions(administrator=True)
    async def config_pve_channel(
        self,
        inter: disnake.ApplicationCommandInteraction,
        action: str = commands.Param(
            choices={"Xem danh sách": "list", "Thêm kênh": "add", "Gỡ kênh": "remove", "Xóa toàn bộ": "clear"},
            description="Thao tác với danh sách kênh PvE",
        ),
        channel: disnake.abc.GuildChannel = commands.Param(
            default=None,
            description="Kênh áp dụng (cần chọn khi Thêm kênh hoặc Gỡ kênh)",
        ),
    ):
        target_key = "PVE_CONFIG.allowed_channel_ids"

        def _summary() -> str:
            cur = config.get_nested(target_key, []) or []
            return "**Kênh riêng được phép dùng lệnh PvE:** " + self._fmt_channel_list(
                cur,
                empty_text="*(Đang để trống — áp dụng theo kênh Economy)*",
                limit=15,
            )

        if action == "list":
            await inter.response.send_message(
                embed=info_embed("Cấu hình kênh dùng lệnh PvE", _summary(), requester=inter.author),
                ephemeral=True,
            )
            return

        if action == "clear":
            changes = await asyncio.to_thread(config.update_config_patch, {target_key: []})
            for chg in changes:
                await self._log_config_change(inter, chg["key"], chg["old"], chg["new"])
            await inter.response.send_message(
                embed=success_embed(
                    "Đã xóa giới hạn kênh PvE",
                    f"Danh sách kênh riêng PvE đã được xóa (dùng chung quy tắc kênh Economy).\n\n{_summary()}",
                    requester=inter.author,
                ),
                ephemeral=True,
            )
            return

        if channel is None:
            await send_error(inter, "Vui lòng chọn `channel` khi thực hiện thao tác thêm hoặc gỡ kênh.")
            return
        if getattr(channel, "type", None) == disnake.ChannelType.category:
            await send_error(inter, "Vui lòng chọn kênh cụ thể thay vì danh mục (Category).")
            return

        cid = int(channel.id)
        cur_list = [int(x) for x in (config.get_nested(target_key, []) or []) if x]
        if action == "add":
            if cid not in cur_list:
                cur_list.append(cid)
            msg = f"Đã thêm {channel.mention} vào danh sách kênh riêng được phép dùng lệnh PvE."
        else:
            cur_list = [x for x in cur_list if x != cid]
            msg = f"Đã gỡ {channel.mention} khỏi danh sách kênh riêng PvE."

        changes = await asyncio.to_thread(config.update_config_patch, {target_key: cur_list})
        for chg in changes:
            await self._log_config_change(inter, chg["key"], chg["old"], chg["new"])

        await inter.response.send_message(
            embed=success_embed("Đã cập nhật kênh PvE", f"{msg}\n\n{_summary()}", requester=inter.author),
            ephemeral=True,
        )

    @config_command.sub_command(name="logging", description="Bật/tắt một danh mục Log (message, member, moderation, voice, ...)")
    @commands.has_permissions(administrator=True)
    async def config_logging(
        self,
        inter: disnake.ApplicationCommandInteraction,
        category: str = commands.Param(choices=LOG_CATEGORY_CHOICES, description="Danh mục Log"),
        enabled: bool = commands.Param(description="True = Bật, False = Tắt"),
    ):
        dotted = f"LOGGING_CONFIG.categories.{category}"
        old_val, new_val = config.set_nested(dotted, enabled)
        await self._log_config_change(inter, dotted, old_val, new_val)
        state = "ĐÃ BẬT" if new_val else "ĐÃ TẮT"
        await inter.response.send_message(
            embed=success_embed("Đã cập nhật Logging Config", f"Danh mục log **`{category}`** hiện **{state}**.", requester=inter.author),
            ephemeral=True,
        )

    @config_command.sub_command(name="log_ignore", description="Thêm hoặc gỡ kênh khỏi danh sách bỏ qua ghi log")
    @commands.has_permissions(administrator=True)
    async def config_log_ignore(
        self,
        inter: disnake.ApplicationCommandInteraction,
        action: str = commands.Param(choices=["add", "remove"], description="Thêm hoặc gỡ"),
        channel: disnake.abc.GuildChannel = commands.Param(description="Kênh áp dụng"),
    ):
        current = list(config.get_nested("LOGGING_CONFIG.ignored_channel_ids", []) or [])
        if action == "add" and channel.id not in current:
            current.append(channel.id)
        elif action == "remove" and channel.id in current:
            current.remove(channel.id)
        old_val, new_val = config.set_nested("LOGGING_CONFIG.ignored_channel_ids", current)
        await self._log_config_change(inter, "LOGGING_CONFIG.ignored_channel_ids", old_val, new_val)
        verb = "đã thêm vào" if action == "add" else "đã gỡ khỏi"
        await inter.response.send_message(
            embed=success_embed("Đã cập nhật kênh bỏ qua Log", f"{channel.mention} {verb} danh sách bỏ qua log.", requester=inter.author),
            ephemeral=True,
        )

    @config_command.sub_command(name="admin_role", description="Thêm hoặc gỡ Role được phép đăng nhập Admin Web Dashboard")
    @commands.has_permissions(administrator=True)
    async def config_admin_role(
        self,
        inter: disnake.ApplicationCommandInteraction,
        action: str = commands.Param(choices=["add", "remove"], description="Thêm hoặc gỡ Role"),
        role: disnake.Role = commands.Param(description="Role quản trị Dashboard"),
    ):
        current = list(config.get_setting("ADMIN_ROLE_IDS", []) or [])
        if action == "add" and role.id not in current:
            current.append(role.id)
        elif action == "remove" and role.id in current:
            current.remove(role.id)
        old_val, new_val = config.set_nested("ADMIN_ROLE_IDS", current)
        await self._log_config_change(inter, "ADMIN_ROLE_IDS", old_val, new_val)
        verb = "đã được cấp quyền" if action == "add" else "đã bị thu hồi quyền"
        await inter.response.send_message(
            embed=success_embed("Đã cập nhật Admin Role", f"Vai trò {role.mention} {verb} đăng nhập Admin Dashboard.", requester=inter.author),
            ephemeral=True,
        )

    @config_command.sub_command(name="truong_word", description="Xem, thêm hoặc xóa từ khóa bộ đếm 'chửi trường'")
    @commands.has_permissions(administrator=True)
    async def config_truong_word(
        self,
        inter: disnake.ApplicationCommandInteraction,
        action: str = commands.Param(choices=["list", "add", "remove"], description="Thao tác"),
        word: str = commands.Param(default="", description="Từ khóa cần thêm/xóa"),
    ):
        words = list(config.get_setting("TRUONG_WORDS", []) or [])
        if action == "list":
            body = ", ".join(f"`{w}`" for w in words) if words else "*(Danh sách trống)*"
            await inter.response.send_message(
                embed=info_embed(f"Danh sách từ khóa ({len(words)})", truncate(body, 3500), requester=inter.author),
                ephemeral=True,
            )
            return

        cleaned = word.strip()
        if not cleaned:
            await send_error(inter, "Vui lòng nhập từ khóa.")
            return

        if action == "add":
            if any(w.lower() == cleaned.lower() for w in words):
                await send_error(inter, f"Từ khóa `{cleaned}` đã tồn tại.")
                return
            words.append(cleaned)
        else:
            words = [w for w in words if w.lower() != cleaned.lower()]

        old_val, new_val = config.set_nested("TRUONG_WORDS", words)
        await self._log_config_change(inter, "TRUONG_WORDS", len(old_val), len(new_val))
        await inter.response.send_message(
            embed=success_embed(
                "Đã cập nhật từ khóa",
                f"Đã {'thêm' if action == 'add' else 'xóa'} `{cleaned}`. Tổng cộng hiện có **{len(new_val)}** từ khóa.",
                requester=inter.author,
            ),
            ephemeral=True,
        )

    @config_command.sub_command(name="reset", description="Reset một nhóm cấu hình hoặc toàn bộ về mặc định")
    @commands.has_permissions(administrator=True)
    async def config_reset(
        self,
        inter: disnake.ApplicationCommandInteraction,
        section: str = commands.Param(
            default="all",
            choices=[
                "all",
                "ECONOMY_CONFIG",
                "CULTIVATION_CONFIG",
                "PVE_CONFIG",
                "PATHWAY_CONFIG",
                "STORY_CONFIG",
                "PET_CONFIG",
                "CCCD_CONFIG",
                "CASINO_CONFIG",
                "AUTO_REPLY_CONFIG",
                "LOGGING_CONFIG",
                "FEATURE_FLAGS",
            ],
            description="Nhóm cấu hình muốn đặt lại",
        ),
    ):
        target = None if section == "all" else section
        changes = config.reset_setting(target)
        await emit_log(
            self.bot,
            guild_id=inter.guild.id if inter.guild else config.GUILD_ID,
            category="config",
            action="config_reset",
            level="warn",
            source="discord",
            actor=inter.author,
            channel=inter.channel,
            title=f"Reset cấu hình ({section})",
            summary=f"{inter.author.display_name} đã reset cấu hình `{section}` ({len(changes)} thay đổi).",
            details={"section": section, "changes_count": len(changes)},
            respect_ignore_user=False,
        )
        embed = success_embed(
            "Đã đặt lại cấu hình",
            f"Nhóm cấu hình **`{section}`** đã được khôi phục về mặc định.",
            requester=inter.author,
        )
        await inter.response.send_message(embed=embed, ephemeral=True)

    @config_command.error
    @config_show.error
    @config_channel.error
    @config_role.error
    @config_toggle.error
    @config_economy.error
    @config_economy_channel.error
    @config_casino.error
    @config_pve.error
    @config_pve_channel.error
    @config_logging.error
    @config_log_ignore.error
    @config_admin_role.error
    @config_truong_word.error
    @config_reset.error
    async def config_error(self, inter: disnake.ApplicationCommandInteraction, error):
        if isinstance(error, commands.MissingPermissions):
            await send_error(inter, "Bạn cần quyền `Administrator` để quản lý cấu hình server.", title="Thiếu quyền hạn")
        else:
            await send_error(inter, f"Đã có lỗi xảy ra: `{error}`")


def setup(bot: commands.Bot):
    bot.add_cog(ServerConfig(bot))
