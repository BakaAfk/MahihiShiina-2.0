"""Event-driven Auto-Reply engine configurable via Admin Web Dashboard (AUTO_REPLY_CONFIG)."""

from __future__ import annotations

import random
import time
from typing import Any

import disnake
from disnake.ext import commands

import config
from utils.auto_reply import (
    match_message_trigger,
    match_reaction_trigger,
    matches_channel_scope,
    matches_member_scope,
    render_response_template,
)


def _is_enabled_rule(rule: Any, action_type: str) -> bool:
    """Rules saved without an action type apply only to messages."""
    if not isinstance(rule, dict) or not rule.get("enabled", True):
        return False
    return str(rule.get("action_type") or "message") == action_type


class AutoReplyListener(commands.Cog):
    """Automatically respond to member actions (messages, reactions, joins, voice joins) based on dashboard rules."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._cooldowns: dict[tuple[str, int], float] = {}
        self._rng = random.Random()

    def _get_auto_reply_cfg(self) -> dict[str, Any]:
        cfg = config.get_setting("AUTO_REPLY_CONFIG", {}) or {}
        return cfg if isinstance(cfg, dict) else {}

    def _is_channel_ignored(
        self, channel_id: int | None, parent_id: int | None, cfg: dict[str, Any]
    ) -> bool:
        ignored = {int(x) for x in (cfg.get("ignored_channel_ids") or []) if x}
        if not ignored:
            return False
        if channel_id and int(channel_id) in ignored:
            return True
        return bool(parent_id and int(parent_id) in ignored)

    def _check_and_mark_cooldown(
        self, rule: dict[str, Any], scope_id: int, default_cd: int, now: float
    ) -> bool:
        raw_cd = rule.get("cooldown_sec")
        cooldown_sec = int(default_cd) if raw_cd is None else max(0, int(raw_cd))
        if cooldown_sec <= 0:
            return True
        key = (str(rule.get("id") or ""), int(scope_id))
        expires_at = self._cooldowns.get(key, 0.0)
        if now < expires_at:
            return False
        if len(self._cooldowns) > 2000:
            self._cooldowns = {k: v for k, v in self._cooldowns.items() if v > now}
        self._cooldowns[key] = now + cooldown_sec
        return True

    def _roll_chance(self, rule: dict[str, Any]) -> bool:
        chance = int(rule.get("chance_pct", 100))
        if chance >= 100:
            return True
        if chance <= 0:
            return False
        return self._rng.randint(1, 100) <= chance

    def _allowed_mentions(self, rule: dict[str, Any]) -> disnake.AllowedMentions:
        return disnake.AllowedMentions(
            everyone=False,
            roles=False,
            users=True,
            replied_user=bool(rule.get("mention_author", True)),
        )

    @staticmethod
    async def _deliver_channel_or_dm(
        *,
        member: disnake.Member,
        target_channel: Any,
        reply_mode: str,
        rendered: str,
        allowed_mentions: disnake.AllowedMentions,
    ) -> None:
        """Send rendered auto-reply via DM or a target guild channel, ignoring HTTP errors."""
        try:
            send_fn = getattr(target_channel, "send", None)
            if reply_mode == "dm":
                await member.send(rendered, allowed_mentions=allowed_mentions)
            elif target_channel is not None and callable(send_fn):
                await send_fn(rendered, allowed_mentions=allowed_mentions)
        except disnake.HTTPException:
            pass

    @commands.Cog.listener()
    async def on_message(self, message: disnake.Message) -> None:
        if not config.is_feature_enabled("auto_reply", True):
            return
        if message.author.bot or message.guild is None or not message.content:
            return

        cfg = self._get_auto_reply_cfg()
        ch_id = int(message.channel.id)
        parent_id = getattr(message.channel, "parent_id", None)
        if self._is_channel_ignored(ch_id, parent_id, cfg):
            return

        rules = cfg.get("rules") or []
        if not rules:
            return

        default_cd = int(cfg.get("default_cooldown_sec", 5))
        member_roles = {int(r.id) for r in getattr(message.author, "roles", [])}
        now = time.monotonic()

        for rule in rules:
            if not _is_enabled_rule(rule, "message"):
                continue
            if not matches_channel_scope(
                channel_id=ch_id, parent_channel_id=parent_id, rule=rule
            ):
                continue
            if not matches_member_scope(
                user_id=message.author.id, role_ids=member_roles, rule=rule
            ):
                continue
            if not match_message_trigger(message.content, rule):
                continue
            if not self._roll_chance(rule):
                continue
            if not self._check_and_mark_cooldown(rule, ch_id, default_cd, now):
                continue

            rendered = render_response_template(
                str(rule.get("response") or ""),
                user_id=message.author.id,
                username=message.author.name,
                display_name=message.author.display_name,
                channel_id=ch_id,
                channel_name=getattr(message.channel, "name", ""),
                trigger=str(rule.get("trigger") or ""),
            )
            if not rendered:
                return

            reply_mode = str(rule.get("reply_mode") or "reply").lower()
            allowed_mentions = self._allowed_mentions(rule)
            try:
                if reply_mode == "react":
                    await message.add_reaction(rendered.strip())
                elif reply_mode == "dm":
                    await message.author.send(
                        rendered, allowed_mentions=allowed_mentions
                    )
                elif reply_mode == "send":
                    await message.channel.send(
                        rendered, allowed_mentions=allowed_mentions
                    )
                else:
                    await message.reply(
                        rendered,
                        mention_author=bool(rule.get("mention_author", True)),
                        allowed_mentions=allowed_mentions,
                    )
            except disnake.HTTPException:
                pass
            return

    @commands.Cog.listener()
    async def on_raw_reaction_add(
        self, payload: disnake.RawReactionActionEvent
    ) -> None:
        if not config.is_feature_enabled("auto_reply", True):
            return
        if payload.guild_id is None:
            return
        if self.bot.user is not None and payload.user_id == self.bot.user.id:
            return

        guild = self.bot.get_guild(payload.guild_id)
        if guild is None:
            return
        member = payload.member or guild.get_member(payload.user_id)
        if member is None or member.bot:
            return

        cfg = self._get_auto_reply_cfg()
        channel = guild.get_channel_or_thread(payload.channel_id)
        if channel is None:
            return
        parent_id = getattr(channel, "parent_id", None)
        if self._is_channel_ignored(payload.channel_id, parent_id, cfg):
            return

        rules = cfg.get("rules") or []
        if not rules:
            return

        default_cd = int(cfg.get("default_cooldown_sec", 5))
        member_roles = {int(r.id) for r in getattr(member, "roles", [])}
        emoji_str = str(payload.emoji)
        emoji_name = str(getattr(payload.emoji, "name", "") or "")
        now = time.monotonic()

        for rule in rules:
            if not _is_enabled_rule(rule, "reaction"):
                continue
            if not matches_channel_scope(
                channel_id=payload.channel_id, parent_channel_id=parent_id, rule=rule
            ):
                continue
            if not matches_member_scope(
                user_id=member.id, role_ids=member_roles, rule=rule
            ):
                continue
            if not match_reaction_trigger(emoji_str, emoji_name, rule):
                continue
            if not self._roll_chance(rule):
                continue
            if not self._check_and_mark_cooldown(
                rule, payload.channel_id, default_cd, now
            ):
                continue

            rendered = render_response_template(
                str(rule.get("response") or ""),
                user_id=member.id,
                username=member.name,
                display_name=member.display_name,
                channel_id=payload.channel_id,
                channel_name=getattr(channel, "name", ""),
                trigger=emoji_str,
            )
            if not rendered:
                return

            reply_mode = str(rule.get("reply_mode") or "send").lower()
            allowed_mentions = self._allowed_mentions(rule)
            try:
                get_partial = getattr(channel, "get_partial_message", None)
                send_fn = getattr(channel, "send", None)
                if reply_mode == "dm":
                    await member.send(rendered, allowed_mentions=allowed_mentions)
                elif reply_mode == "react" and callable(get_partial):
                    partial_msg: Any = get_partial(payload.message_id)
                    await partial_msg.add_reaction(rendered.strip())
                elif reply_mode == "reply" and callable(send_fn):
                    ref = disnake.MessageReference(
                        message_id=payload.message_id,
                        channel_id=payload.channel_id,
                        guild_id=payload.guild_id,
                        fail_if_not_exists=False,
                    )
                    await send_fn(
                        rendered, reference=ref, allowed_mentions=allowed_mentions
                    )
                elif callable(send_fn):
                    await send_fn(rendered, allowed_mentions=allowed_mentions)
            except disnake.HTTPException:
                pass
            return

    @commands.Cog.listener()
    async def on_member_join(self, member: disnake.Member) -> None:
        if not config.is_feature_enabled("auto_reply", True):
            return
        if member.bot or member.guild is None:
            return

        cfg = self._get_auto_reply_cfg()
        rules = cfg.get("rules") or []
        if not rules:
            return

        default_cd = int(cfg.get("default_cooldown_sec", 5))
        member_roles = {int(r.id) for r in getattr(member, "roles", [])}
        now = time.monotonic()

        for rule in rules:
            if not _is_enabled_rule(rule, "member_join"):
                continue
            if not matches_member_scope(
                user_id=member.id, role_ids=member_roles, rule=rule
            ):
                continue

            target_channel = None
            for cid in rule.get("channel_ids") or []:
                ch = member.guild.get_channel_or_thread(int(cid))
                if ch is not None and hasattr(ch, "send"):
                    target_channel = ch
                    break
            if target_channel is None:
                target_channel = member.guild.system_channel

            reply_mode = str(rule.get("reply_mode") or "send").lower()
            if reply_mode != "dm" and target_channel is None:
                continue
            if target_channel is not None and self._is_channel_ignored(
                target_channel.id, getattr(target_channel, "parent_id", None), cfg
            ):
                continue
            if not self._roll_chance(rule):
                continue
            scope_id = (
                int(target_channel.id)
                if target_channel is not None
                else int(member.guild.id)
            )
            if not self._check_and_mark_cooldown(rule, scope_id, default_cd, now):
                continue

            rendered = render_response_template(
                str(rule.get("response") or ""),
                user_id=member.id,
                username=member.name,
                display_name=member.display_name,
                channel_id=target_channel.id if target_channel else None,
                channel_name=getattr(target_channel, "name", "")
                if target_channel
                else "",
                trigger="member_join",
            )
            if not rendered:
                return

            allowed_mentions = self._allowed_mentions(rule)
            await self._deliver_channel_or_dm(
                member=member,
                target_channel=target_channel,
                reply_mode=reply_mode,
                rendered=rendered,
                allowed_mentions=allowed_mentions,
            )
            return

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: disnake.Member,
        before: disnake.VoiceState,
        after: disnake.VoiceState,
    ) -> None:
        if not config.is_feature_enabled("auto_reply", True):
            return
        if member.bot or member.guild is None:
            return
        if after.channel is None or before.channel == after.channel:
            return

        cfg = self._get_auto_reply_cfg()
        voice_ch = after.channel
        if self._is_channel_ignored(voice_ch.id, None, cfg):
            return

        rules = cfg.get("rules") or []
        if not rules:
            return

        default_cd = int(cfg.get("default_cooldown_sec", 5))
        member_roles = {int(r.id) for r in getattr(member, "roles", [])}
        now = time.monotonic()

        for rule in rules:
            if not _is_enabled_rule(rule, "voice_join"):
                continue
            if not matches_member_scope(
                user_id=member.id, role_ids=member_roles, rule=rule
            ):
                continue

            configured_ids = [int(x) for x in (rule.get("channel_ids") or []) if x]
            voice_filter_ids: set[int] = set()
            text_target = None
            for cid in configured_ids:
                ch = member.guild.get_channel_or_thread(cid)
                if isinstance(ch, (disnake.VoiceChannel, disnake.StageChannel)):
                    voice_filter_ids.add(cid)
                elif ch is not None and hasattr(ch, "send") and text_target is None:
                    text_target = ch

            if voice_filter_ids and int(voice_ch.id) not in voice_filter_ids:
                continue

            target_channel = text_target if text_target is not None else voice_ch
            if self._is_channel_ignored(
                target_channel.id, getattr(target_channel, "parent_id", None), cfg
            ):
                continue
            if not self._roll_chance(rule):
                continue
            if not self._check_and_mark_cooldown(
                rule, target_channel.id, default_cd, now
            ):
                continue

            rendered = render_response_template(
                str(rule.get("response") or ""),
                user_id=member.id,
                username=member.name,
                display_name=member.display_name,
                channel_id=voice_ch.id,
                channel_name=getattr(voice_ch, "name", ""),
                trigger="voice_join",
            )
            if not rendered:
                return

            reply_mode = str(rule.get("reply_mode") or "send").lower()
            allowed_mentions = self._allowed_mentions(rule)
            await self._deliver_channel_or_dm(
                member=member,
                target_channel=target_channel,
                reply_mode=reply_mode,
                rendered=rendered,
                allowed_mentions=allowed_mentions,
            )
            return


def setup(bot: commands.Bot):
    bot.add_cog(AutoReplyListener(bot))
