import disnake
from disnake.ext import commands
import importlib.util
import os
import sys
import time
from pathlib import Path
from dotenv import load_dotenv

# Client setup
# Tạo object flags và bật debug
sync_flags = commands.CommandSyncFlags.default()
sync_flags.sync_commands_debug = True

# Khởi tạo bot với tham số command_sync_flags mới
client = commands.Bot(
    command_prefix='?', 
    intents=disnake.Intents.all(), 
    command_sync_flags=sync_flags
)
client.start_time = time.time()
load_dotenv()

# Load cogs and events
@client.event
async def on_ready():
    print(f'We have logged in as {client.user}')
    # Set bot presence
    await client.change_presence(activity=disnake.Activity(type=disnake.ActivityType.listening, name="Amane-kun's heart", large_image_url="https://i.imgur.com/TMRW6LD.jpeg"))

def load_modules(folder_name: str):
    base_path = Path(__file__).resolve().parent / folder_name
    for file_path in base_path.rglob("*.py"):
        if "__pycache__" in file_path.parts:
            continue

        module_name = f"{folder_name}.{file_path.stem}.{abs(hash(file_path))}"
        spec = importlib.util.spec_from_file_location(module_name, file_path)
        if not spec or not spec.loader:
            print(f"Không thể load module: {file_path}")
            continue

        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        spec.loader.exec_module(module)

        if hasattr(module, "setup"):
            module.setup(client)


load_modules("cogs")
load_modules("events")
if (Path(__file__).resolve().parent / "private_ext").is_dir():
    load_modules("private_ext")

# Run the bot
client.run(os.getenv('DISCORD_TOKEN'))