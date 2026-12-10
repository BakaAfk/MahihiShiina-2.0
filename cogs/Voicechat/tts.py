import asyncio
import os
from pathlib import Path
import shutil
import tempfile

import disnake
from disnake import FFmpegPCMAudio
from disnake.ext import commands
from gtts import gTTS

from utils.ui import Theme, make_embed, send_error, truncate


def _resolve_ffmpeg_executable() -> str:
    """Resolve ffmpeg binary: system PATH -> local ./ffmpeg -> imageio-ffmpeg bundled binary."""
    system_ffmpeg = shutil.which("ffmpeg")
    if system_ffmpeg:
        return system_ffmpeg

    local_ffmpeg = Path(__file__).resolve().parents[2] / "ffmpeg"
    if local_ffmpeg.exists():
        return str(local_ffmpeg)

    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return "ffmpeg"


class TTSs(commands.Cog):
    """Play text-to-speech in voice channels with per-guild queue"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.queues: dict[int, asyncio.Queue[tuple[disnake.VoiceChannel, str]]] = {}
        self.workers: dict[int, asyncio.Task] = {}

    def cog_unload(self):
        for task in self.workers.values():
            task.cancel()

    def _generate_tts_file(self, text: str, language: str) -> str:
        tmp = tempfile.NamedTemporaryFile(prefix="tts_", suffix=".mp3", delete=False)
        tmp_path = tmp.name
        tmp.close()
        try:
            tts = gTTS(text=text, lang=language)
            tts.save(tmp_path)
            return tmp_path
        except Exception:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            raise

    def _get_queue(self, guild_id: int) -> asyncio.Queue[tuple[disnake.VoiceChannel, str]]:
        queue = self.queues.get(guild_id)
        if queue is None:
            queue = asyncio.Queue()
            self.queues[guild_id] = queue
        return queue

    def _ensure_worker(self, guild: disnake.Guild) -> None:
        task = self.workers.get(guild.id)
        if task is None or task.done():
            self.workers[guild.id] = asyncio.create_task(self._queue_worker(guild))

    async def _queue_worker(self, guild: disnake.Guild) -> None:
        queue = self._get_queue(guild.id)
        loop = asyncio.get_running_loop()

        try:
            while True:
                channel, file_path = await queue.get()
                try:
                    voice_client = guild.voice_client
                    if voice_client is None or not voice_client.is_connected():
                        voice_client = await asyncio.wait_for(channel.connect(), timeout=15.0)
                    elif voice_client.channel.id != channel.id:
                        await voice_client.move_to(channel)

                    finished = asyncio.Event()

                    def _after_play(error):
                        if error:
                            print(f"[TTS] Lỗi phát audio: {error}")
                        loop.call_soon_threadsafe(finished.set)

                    voice_client.play(
                        FFmpegPCMAudio(file_path, executable=_resolve_ffmpeg_executable()),
                        after=_after_play,
                    )
                    await finished.wait()
                except Exception as exc:
                    print(f"[TTS] Lỗi trong hàng đợi phát voice: {exc}")
                finally:
                    if os.path.exists(file_path):
                        try:
                            os.remove(file_path)
                        except OSError:
                            pass
                    queue.task_done()
        except asyncio.CancelledError:
            while not queue.empty():
                _, leftover_path = queue.get_nowait()
                if os.path.exists(leftover_path):
                    try:
                        os.remove(leftover_path)
                    except OSError:
                        pass
                queue.task_done()

    async def _run_tts(
        self,
        inter: disnake.ApplicationCommandInteraction,
        text: str,
        channel: disnake.VoiceChannel | None,
        language: str,
    ):
        if not channel:
            if inter.author.voice and inter.author.voice.channel:
                channel = inter.author.voice.channel
            else:
                await send_error(
                    inter,
                    "Bạn cần ở trong một kênh voice hoặc chọn cụ thể kênh muốn phát TTS.",
                    title="Chưa xác định kênh Voice",
                )
                return

        await inter.response.defer()

        try:
            file_path = await asyncio.to_thread(self._generate_tts_file, text, language)
        except Exception as exc:
            await inter.edit_original_message(
                embed=make_embed(
                    title="Không thể tạo âm thanh TTS",
                    description=f"Vui lòng kiểm tra lại mã ngôn ngữ `{language}`.\nChi tiết: `{exc}`",
                    color=Theme.ERROR,
                )
            )
            return

        queue = self._get_queue(inter.guild.id)
        await queue.put((channel, file_path))
        self._ensure_worker(inter.guild)

        position = queue.qsize()
        is_queued = position > 1
        embed = make_embed(
            title="Đã thêm vào hàng đợi TTS" if is_queued else "Đang phát TTS",
            description=f"> {truncate(text, 800)}",
            color=Theme.VOICE,
            requester=inter.author,
        )
        embed.add_field(name="Kênh Voice", value=channel.mention, inline=True)
        embed.add_field(name="Ngôn ngữ", value=f"`{language}`", inline=True)
        embed.add_field(
            name="Trạng thái",
            value=f"Hàng đợi `#{position}`" if is_queued else "Đang phát ngay",
            inline=True,
        )
        await inter.edit_original_message(embed=embed)

    @commands.slash_command(name="tts", description="Chuyển văn bản thành giọng nói trong kênh Voice")
    async def tts(
        self,
        inter: disnake.ApplicationCommandInteraction,
        text: str = commands.Param(description="Nội dung để phát TTS"),
        channel: disnake.VoiceChannel = commands.Param(
            default=None, description="Kênh voice để bot tham gia (tùy chọn)"
        ),
        language: str = commands.Param(
            default="vi", description="Mã ngôn ngữ (mặc định: vi — tiếng Việt)"
        ),
    ):
        await self._run_tts(inter, text, channel, language)

    @commands.slash_command(name="say", description="Alias của /tts — Đọc văn bản trong kênh Voice")
    async def say(
        self,
        inter: disnake.ApplicationCommandInteraction,
        text: str = commands.Param(description="Nội dung để phát TTS"),
        channel: disnake.VoiceChannel = commands.Param(
            default=None, description="Kênh voice để bot tham gia (tùy chọn)"
        ),
        language: str = commands.Param(
            default="vi", description="Mã ngôn ngữ (mặc định: vi — tiếng Việt)"
        ),
    ):
        await self._run_tts(inter, text, channel, language)


def setup(bot: commands.Bot):
    bot.add_cog(TTSs(bot))
