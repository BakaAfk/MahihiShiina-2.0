"""Private Economy notifications. A closed inbox must not interrupt a transaction."""

import logging

import aiohttp
import disnake

from utils.ui import info_embed

logger = logging.getLogger(__name__)


async def send_economy_dm(member: disnake.Member, title: str, description: str) -> None:
    try:
        await member.send(embed=info_embed(title, description))
    except disnake.Forbidden:
        # Discord members can block DMs from server members.
        return
    except (disnake.HTTPException, aiohttp.ClientError, OSError):
        logger.warning("Không gửi được DM Economy cho %s", member.id, exc_info=True)
