"""Shared Discord UI toolkit for consistent, emoji-free command embeds and interactive views."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Protocol, runtime_checkable

import disnake

UserLike = disnake.abc.User | disnake.User | disnake.Member
InteractionLike = (
    disnake.ApplicationCommandInteraction
    | disnake.MessageInteraction
    | disnake.ModalInteraction
)


@runtime_checkable
class _Disableable(Protocol):
    disabled: bool


class Theme:
    """Unified soft color palette for bot embeds."""

    PRIMARY = 0x7BA7CC  # Pastel Blue
    SUCCESS = 0x6BA884  # Sage Green
    WARNING = 0xD8A85E  # Warm Sand Amber
    ERROR = 0xCE7878  # Dusty Coral Red
    INFO = 0x8CB4D8  # Soft Sky Blue
    MODERATION = 0xC96E6E  # Muted Crimson
    GOLD = 0xD4AF6A  # Soft Gold
    VOICE = 0x9B93C9  # Soft Periwinkle
    GAME = 0xC484A0  # Muted Rose
    NEUTRAL = 0x8A94A0  # Warm Slate


# Canonical mapping of primary slash command -> common slash aliases.
COMMAND_ALIASES: dict[str, list[str]] = {
    "serverinfo": ["si"],
    "userinfo": ["ui"],
    "dashboard": ["dash"],
    "voicejoin": ["join"],
    "voiceleave": ["leave", "dc"],
    "balance": ["bal"],
    "inventory": ["inv"],
    "cooldowns": ["cd"],
    "khivan": ["kv"],
    "dotpha": ["dp"],
    "taixiu_cau": ["cau"],
    "blackjack": ["bj"],
    "coinflip": ["cf"],
    "russian_roulette": ["rr"],
}

ALIAS_TO_PRIMARY: dict[str, str] = {
    alias: primary for primary, aliases in COMMAND_ALIASES.items() for alias in aliases
}


STATUS_MAP: dict[str, str] = {
    "online": "Trực tuyến (Online)",
    "idle": "Chờ (Idle)",
    "dnd": "Không làm phiền (DND)",
    "offline": "Ngoại tuyến (Offline)",
    "invisible": "Ngoại tuyến (Offline)",
}


def status_badge(status: disnake.Status | str) -> str:
    key = str(status).lower()
    return STATUS_MAP.get(key, key.capitalize())


def rank_label(rank: int) -> str:
    return f"`#{rank}`"


def progress_bar(percent: float, length: int = 12) -> str:
    clamped = max(0.0, min(100.0, float(percent)))
    filled = round((clamped / 100.0) * length)
    return "█" * filled + "░" * (length - filled)


def format_duration(seconds: float) -> str:
    total = max(0, int(seconds))
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)

    parts: list[str] = []
    if days:
        parts.append(f"{days} ngày")
    if hours:
        parts.append(f"{hours} giờ")
    if minutes:
        parts.append(f"{minutes} phút")
    if secs or not parts:
        parts.append(f"{secs} giây")
    return " ".join(parts[:2])


def format_voice_minutes(total_seconds: int) -> str:
    total_seconds = max(0, int(total_seconds))
    hours, rem = divmod(total_seconds, 3600)
    minutes = rem // 60
    if hours > 0:
        return f"{hours}h {minutes}m"
    if minutes > 0:
        return f"{minutes} phút"
    return f"{total_seconds} giây"


def truncate(text: str, limit: int = 1024) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 3)] + "..."


def make_embed(
    *,
    title: str | None = None,
    description: str | None = None,
    color: int | disnake.Color = Theme.PRIMARY,
    author: UserLike | None = None,
    author_name: str | None = None,
    author_icon: str | None = None,
    thumbnail: str | None = None,
    image: str | None = None,
    footer: str | None = None,
    footer_icon: str | None = None,
    requester: UserLike | None = None,
    timestamp: datetime | None = None,
    use_now: bool = True,
) -> disnake.Embed:
    ts = (
        timestamp if timestamp is not None else (datetime.now(UTC) if use_now else None)
    )
    embed = disnake.Embed(
        title=title,
        description=description,
        color=color,
        timestamp=ts,
    )

    if author is not None:
        author_avatar = getattr(author, "display_avatar", None)
        embed.set_author(
            name=author.display_name,
            icon_url=author_avatar.url if author_avatar is not None else None,
        )
    elif author_name:
        if author_icon:
            embed.set_author(name=author_name, icon_url=author_icon)
        else:
            embed.set_author(name=author_name)

    if thumbnail:
        embed.set_thumbnail(url=thumbnail)
    if image:
        embed.set_image(url=image)

    if footer:
        embed.set_footer(text=footer, icon_url=footer_icon)
    elif requester is not None:
        req_avatar = getattr(requester, "display_avatar", None)
        embed.set_footer(
            text=f"Yêu cầu bởi {requester.display_name}",
            icon_url=req_avatar.url if req_avatar is not None else None,
        )

    return embed


def success_embed(
    title: str, description: str | None = None, **kwargs
) -> disnake.Embed:
    return make_embed(
        title=title, description=description, color=Theme.SUCCESS, **kwargs
    )


def error_embed(title: str, description: str | None = None, **kwargs) -> disnake.Embed:
    return make_embed(title=title, description=description, color=Theme.ERROR, **kwargs)


def warning_embed(
    title: str, description: str | None = None, **kwargs
) -> disnake.Embed:
    return make_embed(
        title=title, description=description, color=Theme.WARNING, **kwargs
    )


def info_embed(title: str, description: str | None = None, **kwargs) -> disnake.Embed:
    return make_embed(title=title, description=description, color=Theme.INFO, **kwargs)


async def send_embed(
    inter: InteractionLike,
    embed: disnake.Embed,
    *,
    ephemeral: bool = False,
    view: disnake.ui.View | None = None,
    components: Sequence[disnake.ui.ActionRow] | None = None,
) -> None:
    kwargs: dict = {"embed": embed}
    if view is not None:
        kwargs["view"] = view
    if components is not None:
        kwargs["components"] = components

    if inter.response.is_done():
        await inter.followup.send(**kwargs, ephemeral=ephemeral)
    else:
        await inter.response.send_message(**kwargs, ephemeral=ephemeral)


async def send_error(
    inter: InteractionLike,
    message: str,
    *,
    title: str = "Không thể thực hiện",
    ephemeral: bool = True,
) -> None:
    await send_embed(
        inter, error_embed(title, message, use_now=False), ephemeral=ephemeral
    )


def is_same_log_channel(inter: InteractionLike, log_channel_id: int | None) -> bool:
    """Return True when the interaction channel is also the configured Discord log channel."""
    return bool(inter.channel and log_channel_id == inter.channel.id)


async def try_send_dm_embed(
    user: disnake.abc.Messageable, embed: disnake.Embed
) -> bool:
    """Attempt to send an embed via DM, returning False when blocked or unreachable."""
    try:
        await user.send(embed=embed)
        return True
    except (disnake.Forbidden, disnake.HTTPException):
        return False


def chunk_items(items: Sequence, page_size: int) -> list[list]:
    if not items:
        return [[]]
    return [list(items[i : i + page_size]) for i in range(0, len(items), page_size)]


def disable_all_buttons(view: disnake.ui.View) -> None:
    """Disable every interactive component inside a `disnake.ui.View`."""
    for child in view.children:
        if isinstance(child, _Disableable):
            child.disabled = True


async def resolve_user_display_name(
    bot: disnake.Client,
    guild: disnake.Guild | None,
    raw_user_id: int | str,
    *,
    fallback: str | None = None,
) -> str:
    """Resolve a user's display name from guild cache, bot cache, or Discord API."""
    default_label = fallback if fallback is not None else f"User `{raw_user_id}`"
    try:
        uid = int(raw_user_id)
    except (TypeError, ValueError):
        return default_label

    user = guild.get_member(uid) if guild else None
    if user is None:
        user = bot.get_user(uid)
    if user is None:
        try:
            user = await bot.fetch_user(uid)
        except (disnake.NotFound, disnake.HTTPException):
            user = None
    return user.display_name if user is not None else default_label


class EmbedPaginatorView(disnake.ui.View):
    """Reusable button paginator for multi-page embeds (no emojis)."""

    def __init__(
        self,
        embeds: list[disnake.Embed],
        *,
        author_id: int | None = None,
        timeout: float = 120.0,
    ):
        super().__init__(timeout=timeout)
        self.embeds = embeds
        self.author_id = author_id
        self.index = 0
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        total = len(self.embeds)
        self.first_btn.disabled = self.index <= 0
        self.prev_btn.disabled = self.index <= 0
        self.next_btn.disabled = self.index >= total - 1
        self.last_btn.disabled = self.index >= total - 1
        self.page_btn.label = f"Trang {self.index + 1}/{total}"

    async def interaction_check(self, interaction: disnake.MessageInteraction) -> bool:
        if self.author_id is not None and interaction.author.id != self.author_id:
            await interaction.response.send_message(
                embed=warning_embed(
                    "Không phải của bạn",
                    "Hãy tự chạy lệnh để điều khiển menu này.",
                    use_now=False,
                ),
                ephemeral=True,
            )
            return False
        return True

    @disnake.ui.button(label="<<", style=disnake.ButtonStyle.secondary)
    async def first_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        self.index = 0
        self._sync_buttons()
        await interaction.response.edit_message(
            embed=self.embeds[self.index], view=self
        )

    @disnake.ui.button(label="<", style=disnake.ButtonStyle.primary)
    async def prev_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        self.index = max(0, self.index - 1)
        self._sync_buttons()
        await interaction.response.edit_message(
            embed=self.embeds[self.index], view=self
        )

    @disnake.ui.button(
        label="Trang 1/1", style=disnake.ButtonStyle.secondary, disabled=True
    )
    async def page_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        pass

    @disnake.ui.button(label=">", style=disnake.ButtonStyle.primary)
    async def next_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        self.index = min(len(self.embeds) - 1, self.index + 1)
        self._sync_buttons()
        await interaction.response.edit_message(
            embed=self.embeds[self.index], view=self
        )

    @disnake.ui.button(label=">>", style=disnake.ButtonStyle.secondary)
    async def last_btn(
        self, button: disnake.ui.Button, interaction: disnake.MessageInteraction
    ):
        self.index = len(self.embeds) - 1
        self._sync_buttons()
        await interaction.response.edit_message(
            embed=self.embeds[self.index], view=self
        )
