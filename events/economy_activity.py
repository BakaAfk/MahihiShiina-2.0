"""Live activity -> Economy coin reward engine (messages, voice, reactions).

Strictly rewards live activity starting from when the system is enabled (never backfilled history).
"""

from __future__ import annotations

import asyncio
import random
import time

import disnake
from disnake.ext import commands, tasks

import config
from utils.economy_db import get_economy_db


class EconomyActivityEngine(commands.Cog):
    """Awards economy currency for genuine live member activity with anti-spam cooldowns."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.db = get_economy_db()
        # (guild_id, user_id) -> last_reward_ts
        self._msg_cooldowns: dict[tuple[int, int], float] = {}
        self._react_cooldowns: dict[tuple[int, int], float] = {}
        self.voice_reward_loop.start()

    def cog_unload(self):
        self.voice_reward_loop.cancel()

    @staticmethod
    def _parse_id_set(raw_ids: object) -> set[int]:
        if not isinstance(raw_ids, (list, tuple, set)):
            return set()
        return {int(x) for x in raw_ids if x}

    def _is_member_or_channel_ignored(
        self,
        *,
        channel_id: int | None,
        member: disnake.Member | None,
        eco_cfg: dict,
    ) -> bool:
        ignored_channels = self._parse_id_set(eco_cfg.get("ignored_channel_ids"))
        if channel_id and int(channel_id) in ignored_channels:
            return True
        if member is not None:
            ignored_roles = self._parse_id_set(eco_cfg.get("ignored_role_ids"))
            if ignored_roles and any(r.id in ignored_roles for r in member.roles):
                return True
        return False

    def _compute_activity_reward(
        self,
        guild_id: int,
        user_id: int,
        base_amount: int,
        *,
        cult_on: bool,
        is_group3: bool = False,
    ) -> tuple[int, int]:
        mult = 2 if self.db.get_active_buff(guild_id, user_id, "activity_boost") else 1
        coin_pct = 0
        extra_exp_pct = 0
        if cult_on:
            mods = self.db.get_destiny_modifiers(guild_id, user_id)
            coin_pct = int(mods.get("activity_coin_pct", 0))
            if is_group3:
                group_bonus = int(mods.get("voice_group_bonus_pct", 0))
                coin_pct += group_bonus
                extra_exp_pct += group_bonus
        final_coin = max(1, round(base_amount * (1.0 + coin_pct / 100.0))) * mult
        return final_coin, extra_exp_pct

    @commands.Cog.listener()
    async def on_message(self, message: disnake.Message):
        guild = message.guild
        if message.author.bot or guild is None:
            return
        if not config.is_feature_enabled("economy", True):
            return

        eco_cfg = config.get_setting("ECONOMY_CONFIG", {}) or {}
        r_min = int(eco_cfg.get("msg_reward_min", 8))
        r_max = int(eco_cfg.get("msg_reward_max", 15))
        if r_max <= 0:
            return

        min_chars = int(eco_cfg.get("msg_min_chars", 5))
        content = (message.content or "").strip()
        if len(content) < min_chars and not message.attachments:
            return

        member = message.author if isinstance(message.author, disnake.Member) else None
        channel_id = (
            message.channel.parent_id
            if isinstance(message.channel, disnake.Thread)
            else message.channel.id
        )
        if self._is_member_or_channel_ignored(
            channel_id=channel_id, member=member, eco_cfg=eco_cfg
        ):
            return

        if config.is_feature_enabled("pets", True):
            await asyncio.to_thread(self.db.companion_chat, guild.id, message.author.id)
        cooldown = max(5, int(eco_cfg.get("msg_cooldown_sec", 60)))
        key = (guild.id, message.author.id)
        now = time.time()
        last = self._msg_cooldowns.get(key, 0.0)
        if (now - last) < cooldown:
            return
        self._msg_cooldowns[key] = now

        amount = random.randint(min(r_min, r_max), max(r_min, r_max))
        if amount <= 0:
            return

        def _credit_chat():
            cult_on = config.is_feature_enabled("cultivation", True)
            final_coin, _ = self._compute_activity_reward(
                guild.id,
                message.author.id,
                amount,
                cult_on=cult_on,
            )
            self.db.credit(
                guild.id,
                message.author.id,
                final_coin,
                tx_type="activity_chat",
                source="chat",
                is_activity=True,
                record_tx=False,
            )
            if cult_on:
                base_exp = random.randint(10, 18)
                self.db.add_cultivation_exp(guild.id, message.author.id, base_exp)

        try:
            await asyncio.to_thread(_credit_chat)
            cult_cog = self.bot.get_cog("CultivationCommands")
            trigger_ky_ngo = getattr(cult_cog, "maybe_trigger_ky_ngo", None)
            if callable(trigger_ky_ngo):
                await trigger_ky_ngo(
                    message.channel, guild.id, message.author, source="chat"
                )
        except Exception as exc:
            print(f"[EconomyActivity] Lỗi cộng coin chat: {exc}")

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: disnake.RawReactionActionEvent):
        guild_id = payload.guild_id
        if guild_id is None:
            return
        if payload.member and payload.member.bot:
            return
        if not config.is_feature_enabled("economy", True):
            return

        eco_cfg = config.get_setting("ECONOMY_CONFIG", {}) or {}
        reward = int(eco_cfg.get("reaction_reward", 2))
        if reward <= 0:
            return

        if self._is_member_or_channel_ignored(
            channel_id=payload.channel_id, member=payload.member, eco_cfg=eco_cfg
        ):
            return

        cooldown = max(5, int(eco_cfg.get("reaction_cooldown_sec", 30)))
        key = (guild_id, payload.user_id)
        now = time.time()
        if (now - self._react_cooldowns.get(key, 0.0)) < cooldown:
            return
        self._react_cooldowns[key] = now

        def _credit_react():
            cult_on = config.is_feature_enabled("cultivation", True)
            final_coin, _ = self._compute_activity_reward(
                guild_id,
                payload.user_id,
                reward,
                cult_on=cult_on,
            )
            self.db.credit(
                guild_id,
                payload.user_id,
                final_coin,
                tx_type="activity_reaction",
                source="reaction",
                is_activity=True,
                record_tx=False,
            )

        try:
            await asyncio.to_thread(_credit_react)
        except Exception as exc:
            print(f"[EconomyActivity] Lỗi cộng coin reaction: {exc}")

    @tasks.loop(minutes=1)
    async def voice_reward_loop(self):
        if not config.is_feature_enabled("economy", True):
            return

        eco_cfg = config.get_setting("ECONOMY_CONFIG", {}) or {}
        per_min = int(eco_cfg.get("voice_reward_per_min", 5))
        if per_min <= 0:
            return

        min_humans = max(1, int(eco_cfg.get("voice_min_humans", 2)))
        stream_mult = max(1.0, float(eco_cfg.get("voice_stream_multiplier", 1.5)))
        ignored_channels = self._parse_id_set(eco_cfg.get("ignored_channel_ids"))
        ignored_roles = self._parse_id_set(eco_cfg.get("ignored_role_ids"))

        awards: list[tuple[int, int, int, int, bool]] = []
        for guild in self.bot.guilds:
            afk_id = guild.afk_channel.id if guild.afk_channel else None
            for vc in list(guild.voice_channels) + list(
                getattr(guild, "stage_channels", [])
            ):
                if (afk_id and vc.id == afk_id) or vc.id in ignored_channels:
                    continue
                eligible: list[disnake.Member] = []
                for m in vc.members:
                    if m.bot:
                        continue
                    if m.voice and (m.voice.self_deaf or m.voice.deaf):
                        continue
                    if ignored_roles and any(r.id in ignored_roles for r in m.roles):
                        continue
                    eligible.append(m)

                if len(eligible) < min_humans:
                    continue

                is_group3 = len(eligible) >= 3
                for m in eligible:
                    is_streaming = bool(m.voice and m.voice.self_stream)
                    amt = round(per_min * stream_mult) if is_streaming else per_min
                    exp_amt = round(8 * stream_mult) if is_streaming else 8
                    if amt > 0:
                        awards.append((guild.id, m.id, amt, exp_amt, is_group3))

        if not awards:
            return

        def _apply_batch():
            cult_on = config.is_feature_enabled("cultivation", True)
            for g_id, u_id, amt, exp_amt, is_group3 in awards:
                final_coin, extra_exp_pct = self._compute_activity_reward(
                    g_id,
                    u_id,
                    amt,
                    cult_on=cult_on,
                    is_group3=is_group3,
                )
                self.db.credit(
                    g_id,
                    u_id,
                    final_coin,
                    tx_type="activity_voice",
                    source="voice",
                    is_activity=True,
                    record_tx=False,
                )
                if cult_on and exp_amt > 0:
                    self.db.add_cultivation_exp(
                        g_id, u_id, exp_amt, extra_pct=extra_exp_pct
                    )

        try:
            await asyncio.to_thread(_apply_batch)
        except Exception as exc:
            print(f"[EconomyActivity] Lỗi cộng coin voice: {exc}")

    @voice_reward_loop.before_loop
    async def before_voice_reward_loop(self):
        await self.bot.wait_until_ready()


def setup(bot: commands.Bot):
    bot.add_cog(EconomyActivityEngine(bot))
