import disnake
from disnake.ext import commands, tasks

import config


class MemberCounter(commands.Cog):
    """Monitor member count and update channel names accordingly"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def _rename_if_changed(self, channel_id: int, new_name: str) -> None:
        channel = self.bot.get_channel(channel_id)
        edit_fn = getattr(channel, "edit", None)
        if (
            channel is None
            or getattr(channel, "name", None) == new_name
            or not callable(edit_fn)
        ):
            return
        try:
            await edit_fn(name=new_name)
        except (disnake.Forbidden, disnake.HTTPException) as exc:
            print(f"[MemberCounter] Không thể đổi tên kênh {channel_id}: {exc}")

    @tasks.loop(minutes=10)
    async def count_members(self):
        if not config.is_feature_enabled("member_counter", True):
            return
        guild = self.bot.get_guild(config.GUILD_ID)
        if not guild:
            return

        online_count = 0
        offline_count = 0
        idle_count = 0
        dnd_count = 0
        total_count = 0

        for member in guild.members:
            if member.bot:
                continue
            total_count += 1
            if member.status == disnake.Status.online:
                online_count += 1
            elif member.status == disnake.Status.offline:
                offline_count += 1
            elif member.status == disnake.Status.idle:
                idle_count += 1
            elif member.status == disnake.Status.dnd:
                dnd_count += 1

        ids = config.MEMBER_COUNTER_CHANNEL_IDS
        await self._rename_if_changed(
            ids["online"], f"🟢・Online: {online_count} / {total_count}"
        )
        await self._rename_if_changed(
            ids["offline"], f"⚫・Offline: {offline_count} / {total_count}"
        )
        await self._rename_if_changed(
            ids["idle"], f"🌙・Idle: {idle_count} / {total_count}"
        )
        await self._rename_if_changed(
            ids["dnd"], f"🔴・DND: {dnd_count} / {total_count}"
        )

    @count_members.before_loop
    async def before_count_members(self):
        await self.bot.wait_until_ready()

    def cog_unload(self):
        self.count_members.cancel()


def setup(bot: commands.Bot):
    cog = MemberCounter(bot)
    bot.add_cog(cog)
    cog.count_members.start()
