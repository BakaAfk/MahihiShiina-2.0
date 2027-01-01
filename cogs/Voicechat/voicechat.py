import asyncio

import disnake
from disnake.ext import commands

from utils.ui import Theme, info_embed, make_embed, send_error, success_embed


class VoicechatCommands(commands.Cog):
    async def _safe_disconnect(self, guild: disnake.Guild):
        """Safe disconnect and cleanup voice client"""
        vc = guild.voice_client
        if vc is not None:
            if isinstance(vc, disnake.VoiceClient):
                try:
                    vc.stop()
                except Exception:
                    pass
            try:
                await vc.disconnect(force=True)
            except Exception:
                pass
        if guild.me and guild.me.voice and guild.me.voice.channel is not None:
            try:
                await guild.change_voice_state(channel=None)
            except Exception:
                pass
        await asyncio.sleep(0.5)

    async def _run_voicejoin(
        self,
        inter: disnake.ApplicationCommandInteraction,
        channel: disnake.VoiceChannel | None,
    ):
        guild = inter.guild
        if guild is None:
            await send_error(inter, "Lệnh chỉ hoạt động trong server.")
            return

        target_channel: disnake.VoiceChannel | disnake.StageChannel | None = channel
        if target_channel is None:
            voice_state = getattr(inter.author, "voice", None)
            if voice_state and voice_state.channel:
                target_channel = voice_state.channel
            else:
                await send_error(
                    inter,
                    "Bạn cần ở trong một kênh voice hoặc chọn cụ thể kênh muốn bot tham gia.",
                    title="Chưa xác định kênh Voice",
                )
                return

        await inter.response.defer(ephemeral=True)

        vc = guild.voice_client
        if (
            isinstance(vc, disnake.VoiceClient)
            and vc.is_connected()
            and vc.channel
            and vc.channel.id == target_channel.id
        ):
            await inter.edit_original_message(
                embed=info_embed(
                    "Bot đã ở trong kênh",
                    f"Bot hiện đã kết nối trong {target_channel.mention} rồi.",
                )
            )
            return

        await self._safe_disconnect(guild)

        try:
            await asyncio.wait_for(target_channel.connect(), timeout=15.0)
            embed = make_embed(
                title="Đã tham gia kênh Voice",
                description=f"Bot đã kết nối thành công vào {target_channel.mention}.",
                color=Theme.VOICE,
                requester=inter.author,
            )
            await inter.edit_original_message(embed=embed)
        except TimeoutError:
            await self._safe_disconnect(guild)
            await inter.edit_original_message(
                embed=make_embed(
                    title="Quá thời gian kết nối",
                    description="Không thể kết nối tới kênh voice do timeout. Máy chủ Discord có thể đang chậm.",
                    color=Theme.ERROR,
                )
            )
        except Exception as exc:
            await self._safe_disconnect(guild)
            await inter.edit_original_message(
                embed=make_embed(
                    title="Lỗi kết nối Voice",
                    description=f"Không thể vào kênh voice: `{exc}`",
                    color=Theme.ERROR,
                )
            )

    async def _run_voiceleave(self, inter: disnake.ApplicationCommandInteraction):
        guild = inter.guild
        if guild is None:
            await send_error(inter, "Lệnh chỉ hoạt động trong server.")
            return

        await inter.response.defer(ephemeral=True)
        vc = guild.voice_client
        me_channel = guild.me.voice.channel if guild.me and guild.me.voice else None
        if vc is None and me_channel is None:
            await inter.edit_original_message(
                embed=info_embed(
                    "Bot chưa kết nối Voice", "Bot hiện không ở trong kênh voice nào."
                )
            )
            return

        channel_name = (
            getattr(vc.channel, "name", "Voice")
            if (vc and vc.channel)
            else (me_channel.name if me_channel else "Voice")
        )
        await self._safe_disconnect(guild)
        await inter.edit_original_message(
            embed=success_embed(
                "Đã rời kênh Voice",
                f"Bot đã ngắt kết nối khỏi **{channel_name}**.",
                requester=inter.author,
            )
        )

    @commands.slash_command(name="voicejoin", description="Mời bot tham gia kênh voice")
    async def voicejoin(
        self,
        inter: disnake.ApplicationCommandInteraction,
        channel: disnake.VoiceChannel = commands.Param(
            default=None, description="Kênh voice để bot tham gia (tùy chọn)"
        ),
    ):
        await self._run_voicejoin(inter, channel)

    @commands.slash_command(
        name="join", description="Alias của /voicejoin — Mời bot tham gia kênh voice"
    )
    async def join(
        self,
        inter: disnake.ApplicationCommandInteraction,
        channel: disnake.VoiceChannel = commands.Param(
            default=None, description="Kênh voice để bot tham gia (tùy chọn)"
        ),
    ):
        await self._run_voicejoin(inter, channel)

    @commands.slash_command(
        name="voiceleave", description="Cho bot rời khỏi kênh voice hiện tại"
    )
    async def voiceleave(self, inter: disnake.ApplicationCommandInteraction):
        await self._run_voiceleave(inter)

    @commands.slash_command(
        name="leave", description="Alias của /voiceleave — Cho bot rời kênh voice"
    )
    async def leave(self, inter: disnake.ApplicationCommandInteraction):
        await self._run_voiceleave(inter)

    @commands.slash_command(
        name="dc", description="Alias của /voiceleave — Ngắt kết nối voice"
    )
    async def dc(self, inter: disnake.ApplicationCommandInteraction):
        await self._run_voiceleave(inter)


def setup(bot: commands.Bot):
    bot.add_cog(VoicechatCommands(bot))
