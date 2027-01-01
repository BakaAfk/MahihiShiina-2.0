"""ORV Hidden Story System (/story) Cog and shared announcement/formatting helpers."""

from __future__ import annotations

import asyncio
from typing import Any

import disnake
from disnake.ext import commands

import config
from utils.audit_logger import emit_log
from utils.economy_db import fmt_coins, get_economy_db
from utils.story_data import (
    STORY_DEFS,
    STORY_ORDER,
    STORY_TIERS,
    format_story_effect,
    get_story_def,
    get_tier_info,
)
from utils.ui import (
    Theme,
    format_duration,
    info_embed,
    make_embed,
    rank_label,
    send_error,
    success_embed,
    truncate,
)


def _obj_get(obj: Any, *keys: str, default: Any = None) -> Any:
    """Safely read an attribute or dictionary key from a tier/story descriptor."""
    if obj is None:
        return default
    for key in keys:
        if isinstance(obj, dict) and key in obj and obj[key] is not None:
            return obj[key]
        if hasattr(obj, key):
            val = getattr(obj, key)
            if val is not None:
                return val
    return default


def _parse_color(raw: Any, fallback: int = Theme.GOLD) -> int:
    if raw is None:
        return fallback
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str):
        text = raw.strip().lstrip("#")
        try:
            return int(text, 16)
        except ValueError:
            return fallback
    return fallback


def _member_display_name(member: Any) -> str:
    if member is None:
        return "Ẩn Danh"
    name = getattr(member, "display_name", None) or getattr(member, "name", None)
    if name:
        return str(name)
    uid = getattr(member, "id", None)
    return f"User #{uid}" if uid is not None else "Ẩn Danh"


def _member_ref(member: Any) -> str:
    mention = getattr(member, "mention", None)
    if mention:
        return str(mention)
    uid = getattr(member, "id", None)
    if uid is not None:
        return f"<@{uid}>"
    return _member_display_name(member)


def _member_avatar_url(member: Any) -> str | None:
    avatar = getattr(member, "display_avatar", None)
    url = getattr(avatar, "url", None) if avatar is not None else None
    return str(url) if url else None


def _requester_kwargs(user: Any) -> dict[str, Any]:
    """Build footer/requester kwargs safely for both disnake.User and lightweight test stubs."""
    if _member_avatar_url(user):
        return {"requester": user}
    if user is not None:
        return {"footer": f"Yêu cầu bởi {_member_display_name(user)}"}
    return {}


def _extract_unlocked_tiers(profile: dict[str, Any]) -> dict[str, int]:
    """Normalize unlocked story_id -> tier mapping from a user story profile."""
    tiers: dict[str, int] = {}
    mods = profile.get("modifiers") or {}
    mod_tiers = mods.get("tiers")
    if isinstance(mod_tiers, dict):
        for sid, raw_tier in mod_tiers.items():
            t = int(raw_tier or 0)
            if t > 0:
                tiers[str(sid)] = t

    unlocked = profile.get("unlocked")
    if isinstance(unlocked, dict):
        for sid, entry in unlocked.items():
            if isinstance(entry, dict):
                t = int(entry.get("tier") or entry.get("new_tier") or 0)
            else:
                t = int(entry or 0)
            if t > 0:
                tiers.setdefault(str(sid), t)
    elif isinstance(unlocked, list):
        for entry in unlocked:
            if isinstance(entry, dict):
                sid = str(entry.get("story_id") or entry.get("id") or "")
                t = int(entry.get("tier") or entry.get("new_tier") or 0)
                if sid and t > 0:
                    tiers.setdefault(sid, t)
    return tiers


def _get_story_config_keys() -> list[str]:
    defaults = config.DEFAULT_SETTINGS.get("STORY_CONFIG") or {}
    return list(defaults.keys())


async def _autocomplete_story_setting(
    inter: disnake.ApplicationCommandInteraction,
    user_input: str,
) -> list[str]:
    q = (user_input or "").strip().lower()
    keys = _get_story_config_keys()
    if not q:
        return keys[:25]
    return [k for k in keys if q in k.lower()][:25]


def _group_story_config_keys(keys: list[str]) -> list[tuple[str, list[str]]]:
    groups: list[tuple[str, tuple[str, ...], list[str]]] = [
        ("Chung & Trần ngày Casino", ("min_bet_", "daily_casino_cap_"), []),
        ("Con Ngươi Của Hiền Giả (Mines)", ("mines_k_", "pve_win_"), []),
        ("Cách Mạng Công Nghiệp (/work ngày)", ("work_daily_", "work_bonus_"), []),
        ("Thực Lực Tối Thượng (Natural BJ)", ("bj_nbj_", "bj_cashback_"), []),
        ("Cú Đấm Thần Bí (/work high roll)", ("work_high_roll_", "work_cd_"), []),
        ("Lie Eater (Cửa sổ trượt PvE)", ("lie_eater_",), []),
    ]
    other: list[str] = []
    for key in keys:
        matched = False
        for _, prefixes, bucket in groups:
            if key.startswith(prefixes):
                bucket.append(key)
                matched = True
                break
        if not matched:
            other.append(key)

    result = [(title, bucket) for title, _, bucket in groups if bucket]
    if other:
        result.append(("Thông số khác", other))
    return result


# --- Shared Exported Helpers (used by economy.py, casino_pve.py, taixiu_live.py) ---


def format_story_pve_note(res: dict[str, Any] | None) -> str:
    """Format triggered Story PvE bonus/save/cashback lines (emoji-free, empty if none)."""
    if not isinstance(res, dict):
        return ""

    win_bonus = int(res.get("story_win_bonus", 0) or 0)
    loss_save = int(res.get("story_loss_save", 0) or 0)
    cashback = int(res.get("story_cashback", 0) or 0)
    cap_hit = bool(res.get("story_daily_cap_hit", False))

    lines: list[str] = []
    if win_bonus > 0:
        lines.append(
            f"[Câu Chuyện] **Con Ngươi Của Hiền Giả**: Thưởng lãi ròng **+{fmt_coins(win_bonus)}**."
        )
    if loss_save > 0:
        lines.append(
            f"[Câu Chuyện] **Lie Eater**: Triệt tiêu tổn thất, giữ lại **+{fmt_coins(loss_save)}**."
        )
    if cashback > 0:
        lines.append(
            f"[Câu Chuyện] **Thực Lực Tối Thượng**: Hoàn tiền thua **+{fmt_coins(cashback)}**."
        )
    if cap_hit:
        lines.append(
            "[Câu Chuyện] *(Đã đạt trần thưởng Casino từ Câu Chuyện trong hôm nay.)*"
        )

    if not lines:
        return ""
    return "\n" + "\n".join(lines)


def build_story_unlock_embeds(
    member: Any, unlocks: list[dict[str, Any]] | None
) -> list[disnake.Embed]:
    """Build ORV [Dòng Chảy Tinh Tú] announcement embeds for newly unlocked/upgraded Stories."""
    if not unlocks:
        return []

    cfg = config.get_setting("STORY_CONFIG", {}) or {}
    member_name = _member_display_name(member)
    member_ref = _member_ref(member)
    avatar_url = _member_avatar_url(member)

    embeds: list[disnake.Embed] = []
    for item in unlocks:
        if not isinstance(item, dict):
            continue
        sid = str(item.get("story_id") or "")
        old_tier = int(item.get("old_tier", 0) or 0)
        new_tier = int(item.get("new_tier", 0) or 0)
        is_upgrade = bool(item.get("is_upgrade", old_tier > 0))

        tinfo = get_tier_info(new_tier) if new_tier > 0 else None
        tier_label = str(
            item.get("tier_label")
            or _obj_get(tinfo, "label", "name", default=f"Bậc {new_tier}")
        )
        tier_tag = str(
            item.get("tier_tag") or _obj_get(tinfo, "tag", default=f"[{tier_label}]")
        )
        color = _parse_color(
            item.get("tier_color") or _obj_get(tinfo, "color"),
            fallback=Theme.GOLD,
        )

        sdef = get_story_def(sid) if sid else None
        story_name = str(
            item.get("story_name")
            or _obj_get(sdef, "name", default=sid or "Câu Chuyện Ẩn")
        )
        effect_text = str(item.get("effect_text") or "").strip()
        if not effect_text and sid and new_tier > 0:
            effect_text = format_story_effect(sid, new_tier, cfg)

        if is_upgrade and old_tier > 0:
            old_info = get_tier_info(old_tier)
            old_label = str(
                _obj_get(old_info, "label", "name", default=f"Bậc {old_tier}")
            )
            title = f"[Dòng Chảy Tinh Tú] Câu Chuyện Thăng Cấp — {tier_tag}"
            headline = (
                f"Các Chòm Sao chấn động trước **{member_name}** ({member_ref}). "
                f"Câu Chuyện đã thăng cấp từ **{old_label}** lên **{tier_label}**!"
            )
        else:
            title = f"[Dòng Chảy Tinh Tú] Khai Sinh Câu Chuyện Mới — {tier_tag}"
            headline = (
                f"Ánh nhìn từ Dòng Chảy Tinh Tú đổ dồn về **{member_name}** ({member_ref}). "
                f"Một Câu Chuyện mới đã khắc sâu vào lịch sử!"
            )

        desc_lines = [
            headline,
            "",
            f'- **Câu Chuyện:** **"{story_name}"**',
            f"- **Phẩm cấp:** `{tier_tag}` (**{tier_label}**)",
        ]
        if effect_text:
            desc_lines.append(f"- **Hiệu ứng vĩnh viễn:** {effect_text}")
        desc_lines.extend(
            [
                "",
                "*(Điều kiện lĩnh hội vẫn là bí mật của Dòng Chảy Tinh Tú. Dùng `/story view` để xem bộ sưu tập.)*",
            ]
        )

        embed = make_embed(
            title=title,
            description="\n".join(desc_lines),
            color=color,
            author_name=member_name,
            author_icon=avatar_url,
            thumbnail=avatar_url,
            footer="Dòng Chảy Tinh Tú • Hệ thống Câu Chuyện (/story)",
        )
        embeds.append(embed)

    return embeds


async def announce_story_unlocks(
    bot: commands.Bot | None,
    channel: Any,
    guild_id: int,
    member: Any,
    unlocks: list[dict[str, Any]] | None,
    *,
    source: str = "",
) -> None:
    """Publicly announce Story unlocks in channel and record every unlock in Audit Logs."""
    if not unlocks:
        return

    embeds = build_story_unlock_embeds(member, unlocks)
    if channel is not None and hasattr(channel, "send"):
        for embed in embeds:
            try:
                await channel.send(embed=embed)
            except disnake.Forbidden:
                break
            except disnake.HTTPException:
                continue

    member_name = _member_display_name(member)
    for item in unlocks:
        if not isinstance(item, dict):
            continue
        sid = str(item.get("story_id") or "")
        old_tier = int(item.get("old_tier", 0) or 0)
        new_tier = int(item.get("new_tier", 0) or 0)
        is_upgrade = bool(item.get("is_upgrade", old_tier > 0))
        tinfo = get_tier_info(new_tier) if new_tier > 0 else None
        tier_label = str(
            item.get("tier_label")
            or _obj_get(tinfo, "label", "name", default=f"Bậc {new_tier}")
        )
        sdef = get_story_def(sid) if sid else None
        story_name = str(
            item.get("story_name")
            or _obj_get(sdef, "name", default=sid or "Câu Chuyện Ẩn")
        )
        verb = "thăng cấp" if is_upgrade else "khai sinh"
        src_note = f" (nguồn: {source})" if source else ""

        await emit_log(
            bot,
            guild_id=guild_id,
            category="economy",
            action="story_unlock",
            level="info",
            actor=member,
            channel=channel,
            title=f"Câu Chuyện: {story_name} [{tier_label}]",
            summary=f"{member_name} đã {verb} Câu Chuyện '{story_name}' đạt phẩm cấp {tier_label}{src_note}.",
            details={
                "story_id": sid,
                "story_name": story_name,
                "old_tier": old_tier,
                "new_tier": new_tier,
                "tier_label": tier_label,
                "source": source,
            },
            respect_ignore_user=False,
        )


# --- /story Slash Command Cog ---


class StoryCommands(commands.Cog):
    """ORV Hidden Story System commands (/story view|buffs|top|config)."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.db = get_economy_db()

    async def _ensure_enabled(
        self, inter: disnake.ApplicationCommandInteraction
    ) -> bool:
        if inter.guild is None:
            await send_error(inter, "Lệnh Câu Chuyện chỉ sử dụng trong server.")
            return False
        if not config.is_feature_enabled("economy", True):
            await send_error(
                inter,
                "Hệ thống Economy hiện đang tạm tắt trong cấu hình server.",
                title="Tính năng đang tắt",
            )
            return False
        if not config.is_feature_enabled("stories", True):
            await send_error(
                inter,
                "Hệ thống Câu Chuyện (/story) hiện đang tạm tắt trong cấu hình server.",
                title="Tính năng đang tắt",
            )
            return False
        ch_err = config.check_economy_channel_access(getattr(inter, "channel", None))
        if ch_err:
            await send_error(inter, ch_err, title="Kênh bị giới hạn lệnh Economy")
            return False
        return True

    @commands.slash_command(
        name="story",
        description="Hệ thống Câu Chuyện ẩn (ORV): xem bộ sưu tập, hiệu ứng, xếp hạng & cấu hình",
    )
    async def story_group(self, inter: disnake.ApplicationCommandInteraction):
        pass

    async def _run_story_view(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member | None = None,
    ) -> None:
        if not await self._ensure_enabled(inter) or inter.guild is None:
            return
        target = (
            member if (member is not None and hasattr(member, "id")) else inter.author
        )
        if getattr(target, "bot", False):
            await send_error(inter, "Bot không có Câu Chuyện.")
            return

        profile = await asyncio.to_thread(
            self.db.get_user_story_profile, inter.guild.id, target.id
        )
        cfg = config.get_setting("STORY_CONFIG", {}) or {}
        mods = profile.get("modifiers") or {}
        unlocked_tiers = _extract_unlocked_tiers(profile)

        unlocked_count = int(mods.get("unlocked_count", len(unlocked_tiers)) or 0)
        total_score = int(mods.get("total_score", 0) or 0)
        highest_tier = int(mods.get("highest_tier", 0) or 0)
        highest_tier_label = str(mods.get("highest_tier_label") or "Chưa có")

        top_info = get_tier_info(highest_tier) if highest_tier > 0 else None
        embed_color = _parse_color(_obj_get(top_info, "color"), fallback=Theme.PRIMARY)
        target_name = _member_display_name(target)
        avatar_url = _member_avatar_url(target)

        if unlocked_count > 0:
            desc = (
                f"Phẩm cấp cao nhất: **{highest_tier_label}** • Điểm Câu Chuyện: **{total_score}**\n"
                "*Những Câu Chuyện đã khai sinh sẽ luôn đồng hành và cộng hưởng sức mạnh cho bạn.*"
            )
        else:
            desc = (
                "Chưa có Câu Chuyện nào được khai sinh.\n"
                "*Hãy tiếp tục trải nghiệm trong server — các Câu Chuyện ẩn sẽ tự thức tỉnh khi hội tụ đủ duyên cơ.*"
            )

        embed = make_embed(
            title=f"Câu Chuyện — {target_name} ({unlocked_count}/{len(STORY_ORDER)})",
            description=desc,
            color=embed_color,
            author_name=target_name,
            author_icon=avatar_url,
            thumbnail=avatar_url,
            requester=inter.author,
            footer="Dùng /story buffs để xem tổng hợp chỉ số • /story top để xem bảng xếp hạng",
        )

        all_tier_keys = [int(k) for k in STORY_TIERS] if STORY_TIERS else [1]
        global_max_tier = max(all_tier_keys)

        for sid in STORY_ORDER:
            sdef = get_story_def(sid) or STORY_DEFS.get(sid)
            tier = int(unlocked_tiers.get(sid, 0) or 0)
            if tier > 0:
                tinfo = get_tier_info(tier)
                tier_label = str(
                    _obj_get(tinfo, "label", "name", default=f"Bậc {tier}")
                )
                tier_tag = str(_obj_get(tinfo, "tag", default=f"[{tier_label}]"))
                story_name = str(_obj_get(sdef, "name", default=sid))
                effect_txt = format_story_effect(sid, tier, cfg)

                avail = _obj_get(sdef, "available_tiers", "tiers", default=None)
                max_tier = max(avail) if avail else global_max_tier
                tier_note = (
                    "\n*Đã đạt phẩm cấp tối thượng.*"
                    if tier >= max_tier
                    else "\n*Câu Chuyện vẫn còn có thể thăng cấp cao hơn.*"
                )
                embed.add_field(
                    name=f"{tier_tag} {story_name}",
                    value=f"**Hiệu ứng:** {effect_txt}{tier_note}",
                    inline=False,
                )
            else:
                hint = str(
                    _obj_get(
                        sdef,
                        "hidden_hint",
                        default="Một Câu Chuyện ẩn giấu trong Dòng Chảy Tinh Tú...",
                    )
                )
                embed.add_field(
                    name="??? — [Chưa khai sinh]",
                    value=f"*{hint}*",
                    inline=False,
                )

        await inter.response.send_message(embed=embed)

    @story_group.sub_command(
        name="view",
        description="Xem bộ sưu tập Câu Chuyện đã khai sinh và manh mối các Câu Chuyện ẩn",
    )
    async def story_view(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member = commands.Param(
            default=None,
            description="Thành viên muốn xem (bỏ trống = chính bạn)",
        ),
    ):
        await self._run_story_view(inter, member)

    async def _run_story_buffs(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member | None = None,
    ) -> None:
        if not await self._ensure_enabled(inter) or inter.guild is None:
            return
        target = (
            member if (member is not None and hasattr(member, "id")) else inter.author
        )
        if getattr(target, "bot", False):
            await send_error(inter, "Bot không có hiệu ứng Câu Chuyện.")
            return

        profile = await asyncio.to_thread(
            self.db.get_user_story_profile, inter.guild.id, target.id
        )
        cfg = config.get_setting("STORY_CONFIG", {}) or {}
        mods = profile.get("modifiers") or {}

        unlocked_count = int(mods.get("unlocked_count", 0) or 0)
        total_score = int(mods.get("total_score", 0) or 0)
        highest_tier = int(mods.get("highest_tier", 0) or 0)
        highest_tier_label = str(mods.get("highest_tier_label") or "Chưa có")

        work_reward_pct = int(mods.get("work_reward_pct", 0) or 0)
        work_cd_reduce_min = int(mods.get("work_cd_reduce_min", 0) or 0)
        work_cd_reduce_sec = int(mods.get("work_cd_reduce_sec", 0) or 0)
        pve_win_profit_pct = int(mods.get("pve_win_profit_pct", 0) or 0)
        pve_win_cap = int(mods.get("pve_win_cap", 0) or 0)
        pve_cashback_pct = int(mods.get("pve_cashback_pct", 0) or 0)
        pve_cashback_cap = int(mods.get("pve_cashback_cap", 0) or 0)
        pve_save_chance_pct = int(mods.get("pve_save_chance_pct", 0) or 0)
        pve_save_cap = int(mods.get("pve_save_cap", 0) or 0)
        daily_cap = int(mods.get("daily_casino_bonus_cap", 0) or 0)
        daily_used = int(profile.get("daily_casino_bonus_used", 0) or 0)
        daily_remaining = int(
            profile.get("daily_casino_bonus_remaining", max(0, daily_cap - daily_used))
            or 0
        )

        buff_lines: list[str] = []
        if work_reward_pct > 0:
            buff_lines.append(
                f"- Thưởng `/work`: **+{work_reward_pct}%** *(nhân độc lập sau Khí Vận & Con Đường)*"
            )
        if work_cd_reduce_sec > 0 or work_cd_reduce_min > 0:
            cd_min_sec = int(cfg.get("work_cd_min_sec") or 0)
            floor_note = (
                f", tối thiểu {format_duration(cd_min_sec)}" if cd_min_sec > 0 else ""
            )
            shown_min = (
                work_cd_reduce_min
                if work_cd_reduce_min > 0
                else (work_cd_reduce_sec // 60)
            )
            buff_lines.append(
                f"- Giảm hồi chiêu `/work`: **-{shown_min} phút** *(trừ trước % Khí Vận{floor_note})*"
            )
        if pve_win_profit_pct > 0:
            buff_lines.append(
                f"- Thưởng lãi ròng thắng Casino PvE: **+{pve_win_profit_pct}%** "
                f"*(tối đa **{fmt_coins(pve_win_cap)}**/ván)*"
            )
        if pve_save_chance_pct > 0:
            buff_lines.append(
                f"- Tỉ lệ triệt tiêu tổn thất Casino PvE: **{pve_save_chance_pct}%** "
                f"*(tối đa **{fmt_coins(pve_save_cap)}**/ván)*"
            )
        if pve_cashback_pct > 0:
            buff_lines.append(
                f"- Hoàn tiền thua Casino PvE vĩnh viễn: **{pve_cashback_pct}%** "
                f"*(tối đa **{fmt_coins(pve_cashback_cap)}**/ván)*"
            )

        top_info = get_tier_info(highest_tier) if highest_tier > 0 else None
        embed_color = _parse_color(_obj_get(top_info, "color"), fallback=Theme.INFO)
        target_name = _member_display_name(target)
        avatar_url = _member_avatar_url(target)

        embed = make_embed(
            title=f"Hiệu ứng Câu Chuyện — {target_name}",
            description=(
                f"Đã khai sinh: **{unlocked_count}/{len(STORY_ORDER)}** • "
                f"Phẩm cấp cao nhất: **{highest_tier_label}** • "
                f"Điểm: **{total_score}**"
            ),
            color=embed_color,
            author_name=target_name,
            author_icon=avatar_url,
            thumbnail=avatar_url,
            **_requester_kwargs(inter.author),
        )
        embed.add_field(
            name="Tổng hợp chỉ số đang kích hoạt",
            value="\n".join(buff_lines)
            if buff_lines
            else "*(Chưa có hiệu ứng Câu Chuyện nào đang kích hoạt. Dùng `/story view` để xem manh mối.)*",
            inline=False,
        )
        if daily_cap > 0:
            cap_text = (
                f"Đã dùng hôm nay: **{fmt_coins(daily_used)}** / **{fmt_coins(daily_cap)}**\n"
                f"Còn lại hôm nay: **{fmt_coins(daily_remaining)}** *(làm mới lúc 00:00 GMT+7)*"
            )
        else:
            cap_text = "*(Chưa kích hoạt trần thưởng Casino — hãy khai sinh Câu Chuyện trước.)*"
        embed.add_field(
            name="Hạn mức thưởng Casino từ Câu Chuyện (Ngày)",
            value=cap_text,
            inline=False,
        )

        await inter.response.send_message(embed=embed)

    @story_group.sub_command(
        name="buffs",
        description="Xem tổng hợp hiệu ứng Câu Chuyện đang kích hoạt và hạn mức Casino hôm nay",
    )
    async def story_buffs(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member = commands.Param(
            default=None,
            description="Thành viên muốn xem (bỏ trống = chính bạn)",
        ),
    ):
        await self._run_story_buffs(inter, member)

    async def _run_story_top(
        self, inter: disnake.ApplicationCommandInteraction
    ) -> None:
        if not await self._ensure_enabled(inter) or inter.guild is None:
            return

        rows = await asyncio.to_thread(
            self.db.get_story_leaderboard, inter.guild.id, 15
        )
        if not rows:
            await inter.response.send_message(
                embed=info_embed(
                    "Bảng Xếp Hạng Câu Chuyện",
                    "Chưa có thành viên nào khai sinh Câu Chuyện trong server.",
                    **_requester_kwargs(inter.author),
                )
            )
            return

        lines: list[str] = []
        total_stories = len(STORY_ORDER)
        get_member = getattr(inter.guild, "get_member", None)
        for idx, row in enumerate(rows, start=1):
            uid = int(row["user_id"])
            m = get_member(uid) if callable(get_member) else None
            name = m.display_name if m else f"<@{row['user_id']}>"
            tier_label = str(row.get("highest_tier_label") or "Chưa có")
            unlocked_cnt = int(row.get("unlocked_count", 0) or 0)
            score = int(row.get("total_score", 0) or 0)
            lines.append(
                f"{rank_label(idx)} **{name}** — `[{tier_label}]` • "
                f"**{score}** điểm • `{unlocked_cnt}/{total_stories}` Câu Chuyện"
            )

        embed = make_embed(
            title=f"Bảng Xếp Hạng Câu Chuyện — {inter.guild.name}",
            description="\n".join(lines),
            color=Theme.GOLD,
            requester=inter.author,
            footer=f"Top {len(rows)} thành viên theo Điểm Câu Chuyện & Số lượng khai sinh",
        )
        await inter.response.send_message(embed=embed)

    @story_group.sub_command(
        name="top",
        description="Bảng xếp hạng thành viên theo Điểm Câu Chuyện và số lượng đã khai sinh",
    )
    async def story_top(self, inter: disnake.ApplicationCommandInteraction):
        await self._run_story_top(inter)

    async def _run_story_config(
        self,
        inter: disnake.ApplicationCommandInteraction,
        setting: str | None = None,
        value: str | None = None,
    ) -> None:
        if inter.guild is None:
            await send_error(inter, "Lệnh này chỉ sử dụng trong server.")
            return

        setting_str = (
            setting.strip() if isinstance(setting, str) and setting.strip() else None
        )
        value_str = value.strip() if isinstance(value, str) and value.strip() else None
        defaults = config.DEFAULT_SETTINGS.get("STORY_CONFIG") or {}
        valid_keys = list(defaults.keys())
        cfg = config.get_setting("STORY_CONFIG", {}) or {}

        if setting_str is None and value_str is None:
            embed = info_embed(
                "Cấu hình Hệ thống Câu Chuyện (STORY_CONFIG)",
                (
                    f"Tổng cộng **{len(valid_keys)}** thông số (đồng bộ 2 chiều với Dashboard `/admin`).\n"
                    "Dùng `/story config setting:<tên> value:<giá trị>` để cập nhật."
                ),
                **_requester_kwargs(inter.author),
            )
            for group_title, bucket in _group_story_config_keys(valid_keys):
                text = " • ".join(
                    f"`{k}`: **{cfg.get(k, defaults.get(k))}**" for k in bucket
                )
                embed.add_field(
                    name=group_title, value=truncate(text, 1020), inline=False
                )
            await inter.response.send_message(embed=embed, ephemeral=True)
            return

        if setting_str is None:
            await send_error(
                inter, "Vui lòng chọn `setting` cần thay đổi cùng với `value`."
            )
            return

        if setting_str not in valid_keys:
            await send_error(
                inter,
                f"Thông số `{setting_str}` không tồn tại trong `STORY_CONFIG`. Hãy chọn từ gợi ý autocomplete.",
                title="Thông số không hợp lệ",
            )
            return

        full_path = f"STORY_CONFIG.{setting_str}"
        if value_str is None:
            cur_val = cfg.get(setting_str, defaults.get(setting_str))
            embed = info_embed(
                f"Thông số STORY_CONFIG: {setting_str}",
                (
                    f"Giá trị hiện tại của `{full_path}`: **{cur_val}**.\n"
                    f"Nhập thêm `value` trong `/story config setting:{setting_str} value:<mới>` để cập nhật."
                ),
                **_requester_kwargs(inter.author),
            )
            await inter.response.send_message(embed=embed, ephemeral=True)
            return

        old_val = config.get_nested(full_path)
        try:
            await asyncio.to_thread(config.update_config_patch, {full_path: value_str})
        except (ValueError, TypeError) as exc:
            await send_error(
                inter,
                f"Giá trị không hợp lệ cho `{setting_str}`: {exc}",
                title="Cập nhật thất bại",
            )
            return

        new_val = config.get_nested(full_path)
        await emit_log(
            self.bot,
            guild_id=inter.guild.id,
            category="config",
            action="story_config_update",
            level="info",
            source="discord",
            actor=inter.author,
            channel=inter.channel,
            title=f"Cập nhật cấu hình Câu Chuyện ({setting_str})",
            summary=f"{_member_display_name(inter.author)} đổi `{full_path}` từ `{old_val}` -> `{new_val}`.",
            details={
                "key": full_path,
                "setting": setting_str,
                "before": old_val,
                "after": new_val,
            },
            send_to_discord=False,
            respect_ignore_user=False,
        )

        embed = success_embed(
            "Đã cập nhật cấu hình Câu Chuyện",
            f"`{full_path}`: `{old_val}` -> **{new_val}** *(đồng bộ ngay với Dashboard `/admin`)*.",
            **_requester_kwargs(inter.author),
        )
        await inter.response.send_message(embed=embed, ephemeral=True)

    @story_group.sub_command(
        name="config",
        description="Xem hoặc chỉnh cấu hình thông số Hệ thống Câu Chuyện (Admin)",
    )
    @commands.has_permissions(manage_guild=True)
    async def story_config(
        self,
        inter: disnake.ApplicationCommandInteraction,
        setting: str = commands.Param(
            default=None,
            autocomplete=_autocomplete_story_setting,
            description="Thông số STORY_CONFIG muốn thay đổi (bỏ trống để xem tổng quan)",
        ),
        value: str = commands.Param(
            default=None,
            description="Giá trị mới muốn đặt",
        ),
    ):
        await self._run_story_config(inter, setting, value)

    @story_config.error
    async def story_config_error(
        self, inter: disnake.ApplicationCommandInteraction, error
    ):
        if isinstance(error, commands.MissingPermissions):
            await send_error(
                inter,
                "Bạn cần quyền `Manage Server` để dùng lệnh này.",
                title="Thiếu quyền hạn",
            )
        else:
            await send_error(inter, f"Đã xảy ra lỗi: `{error}`")


def setup(bot: commands.Bot):
    bot.add_cog(StoryCommands(bot))
