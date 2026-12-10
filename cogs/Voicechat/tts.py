import asyncio
import os
from pathlib import Path
import shutil
import tempfile

import disnake
from disnake import FFmpegPCMAudio
from disnake.ext import commands
from gtts import gTTS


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

    @commands.slash_command(description="Chuyển văn bản thành giọng nói")
    async def tts(
        self,
        inter: disnake.ApplicationCommandInteraction,
        text: str = commands.Param(description="Nội dung để phát TTS"),
        channel: disnake.VoiceChannel = commands.Param(default=None, description="Kênh voice để bot tham gia (tùy chọn)"),
        language: str = commands.Param(default="vi", description="Ngôn ngữ (optional, mặc định là tiếng Việt)"),
    ):
        if not channel:
            if inter.author.voice and inter.author.voice.channel:
                channel = inter.author.voice.channel
            else:
                await inter.response.send_message(
                    "Bạn cần ở trong một kênh voice hoặc chỉ định kênh để bot tham gia.",
                    ephemeral=True,
                )
                return

        await inter.response.defer()

        try:
            file_path = await asyncio.to_thread(self._generate_tts_file, text, language)
        except Exception as e:
            await inter.edit_original_message(content=f"Không thể tạo file TTS (kiểm tra lại mã ngôn ngữ `{language}`): {e}")
            return

        queue = self._get_queue(inter.guild.id)
        await queue.put((channel, file_path))
        self._ensure_worker(inter.guild)

        position = queue.qsize()
        if position > 1:
            await inter.edit_original_message(
                content=f"Đã thêm vào hàng đợi TTS (#{position}) trong kênh **{channel.name}**: {text}"
            )
        else:
            await inter.edit_original_message(
                content=f"Đang phát trong kênh voice: **{channel.name}**, nội dung: {text}"
            )


def setup(bot: commands.Bot):
    bot.add_cog(TTSs(bot))
