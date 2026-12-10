"""Lifecycle cog that starts and stops the embedded Wispbyte public web dashboard."""

from __future__ import annotations

import asyncio

from disnake.ext import commands

import config
from dashboard.server import DashboardServer


class WebDashboard(commands.Cog):
    """Runs the public-safe server dashboard HTTP server on the allocated Wispbyte port."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.server = DashboardServer(bot)
        self._started = False

    @commands.Cog.listener()
    async def on_ready(self):
        if self._started or not getattr(config, "DASHBOARD_ENABLED", True):
            return
        self._started = True
        try:
            host, port = await self.server.start()
            public_url = getattr(config, "DASHBOARD_PUBLIC_URL", f"http://{host}:{port}")
            print(f"[Dashboard] Public Server Dashboard đang chạy tại http://{host}:{port} (Public: {public_url})")
        except OSError as exc:
            self._started = False
            print(f"[Dashboard] Không thể khởi động web server trên port: {exc}")

    def cog_unload(self):
        if self._started:
            self._started = False
            asyncio.create_task(self.server.stop())


def setup(bot: commands.Bot):
    bot.add_cog(WebDashboard(bot))
