import asyncio
from pathlib import Path

import disnake
from disnake.ext import commands

import config
from utils.data_files import load_truong_counts, save_truong_counts


class MessageFilter(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.counter_path = Path(config.TRUONG_COUNTER_FILE)

    def load_counter(self) -> dict[str, int]:
        return load_truong_counts(self.counter_path)

    def save_counter(self, count_dict: dict[str, int]) -> None:
        save_truong_counts(self.counter_path, count_dict)

    def _increment_counter(self, user_id: str) -> None:
        count_dict = self.load_counter()
        count_dict[user_id] = count_dict.get(user_id, 0) + 1
        self.save_counter(count_dict)

    @commands.Cog.listener()
    async def on_message(self, message: disnake.Message):
        if not config.is_feature_enabled("truong_filter", True):
            return
        if message.author.bot or not message.content:
            return

        content_lower = message.content.lower()
        if not any(word in content_lower for word in config.TRUONG_WORDS):
            return

        await asyncio.to_thread(self._increment_counter, str(message.author.id))


def setup(bot: commands.Bot):
    bot.add_cog(MessageFilter(bot))
