from pathlib import Path
import json
import re

import disnake
from disnake.ext import commands

import config


class KarutaFilter(commands.Cog):
    """Filter messages from Karuta for specific words and update record for server and users"""
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.karuta_id = 646937666251915264
        self.server_record_path = Path(config.SERVER_RECORD_FILE)
        self.user_record_path = Path(config.USER_RECORD_FILE)

    def _load_json(self, path: Path, default):
        if not path.exists():
            return default

        try:
            with path.open("r", encoding="utf-8") as file:
                data = json.load(file)
        except (OSError, json.JSONDecodeError):
            return default

        return data if isinstance(data, type(default)) else default

    def _save_json(self, path: Path, data) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8") as file:
            json.dump(data, file, indent=4, ensure_ascii=False)

    def _parse_time(self, time_text: str) -> float | None:
        match = re.search(r"\d+(?:\.\d+)?", time_text)
        if match is None:
            return None

        try:
            return float(match.group())
        except ValueError:
            return None

    def _update_record(self, records: list[dict], category: str, userid: int, cardcode: str | None, record_value: float, prefer: str, message_link: str) -> bool:
        record = next((item for item in records if isinstance(item, dict) and item.get("category") == category), None)
        if record is None:
            record_data = {
                "category": category,
                "userid": userid,
                "value": record_value,
                "message_link": message_link,
            }
            if cardcode:
                record_data["cardcode"] = cardcode
            records.append(record_data)
            return True

        current_value = record.get("value")
        if not isinstance(current_value, (int, float)):
            record_data = {
                "userid": userid,
                "value": record_value,
                "message_link": message_link,
            }
            if cardcode:
                record_data["cardcode"] = cardcode
            record.update(record_data)
            return True

        is_better = record_value < current_value if prefer == "min" else record_value > current_value
        if not is_better:
            return False

        record_data = {
            "userid": userid,
            "value": record_value,
            "message_link": message_link,
        }
        if cardcode:
            record_data["cardcode"] = cardcode
        record.update(record_data)
        return True

    def _get_or_create_user_record(self, user_records: list[dict], userid: int) -> dict:
        record = next((item for item in user_records if isinstance(item, dict) and item.get("userid") == userid), None)
        if record is None:
            record = {"userid": userid, "record": []}
            user_records.append(record)
        elif not isinstance(record.get("record"), list):
            record["record"] = []
        return record

    def _update_user_record(self, user_record: dict, category: str, cardcode: str | None, record_value: float, prefer: str, message_link: str) -> bool:
        records = user_record["record"]
        record = next((item for item in records if isinstance(item, dict) and item.get("category") == category), None)
        if record is None:
            record_data = {
                "category": category,
                "value": record_value,
                "message_link": message_link,
            }
            if cardcode:
                record_data["cardcode"] = cardcode
            records.append(record_data)
            return True

        current_value = record.get("value")
        if not isinstance(current_value, (int, float)):
            record_data = {
                "value": record_value,
                "message_link": message_link,
            }
            if cardcode:
                record_data["cardcode"] = cardcode
            record.update(record_data)
            return True

        is_better = record_value < current_value if prefer == "min" else record_value > current_value
        if not is_better:
            return False

        record_data = {
            "value": record_value,
            "message_link": message_link,
        }
        if cardcode:
            record_data["cardcode"] = cardcode
        record.update(record_data)
        return True

    def _extract_first_number(self, text: str) -> float | None:
        match = re.search(r"\d+(?:\.\d+)?", text)
        if match is None:
            return None

        try:
            return float(match.group())
        except ValueError:
            return None

    def _extract_cardcode(self, embed_texts: list[str]) -> str:
        for text in embed_texts:
            match = re.search(r"\b[a-z0-9]{6,8}\b", text, re.IGNORECASE)
            if match is not None:
                return match.group(0)
        return "unknown"


    def _parse_kci_fields(self, embed_texts: list[str]) -> tuple[str | None, int | None, float | None]:
        cardcode = None
        grabber = None
        record_value = None

        # Prefer keyword-based extraction so format/line shifts in Karuta embeds don't break parsing.
        for line in embed_texts[1:]:
            lower = line.lower()
            if cardcode is None:
                code_match = re.search(r"`+([a-z0-9]{4,10})`+", line, re.IGNORECASE)
                if code_match:
                    cardcode = code_match.group(1)

            if grabber is None and "grabbed by" in lower:
                grabber_match = re.search(r"<@!?(\d+)>|(\d{15,22})", line)
                if grabber_match:
                    grabber = int(grabber_match.group(1) or grabber_match.group(2))

            if record_value is None and ("grab time" in lower or "taken in" in lower or "seconds" in lower):
                record_value = self._parse_time(line)

        # Fallback to original positional indices for full backward compatibility.
        if cardcode is None and len(embed_texts) > 1:
            first_token = embed_texts[1].split(" ")[0].strip("`* ")
            cardcode = first_token or None

        if grabber is None and len(embed_texts) > 7:
            grabber_match = re.search(r"\d+", embed_texts[7])
            if grabber_match:
                grabber = int(grabber_match.group())

        if record_value is None and len(embed_texts) > 11:
            record_value = self._parse_time(embed_texts[11])

        return cardcode, grabber, record_value

    def _parse_burn_value(self, embed_texts: list[str]) -> int | None:
        # Try keyword/bold match first, then fall back to original index 3.
        for line in embed_texts[1:]:
            lower = line.lower()
            if any(token in lower for token in ("ticket", "bit", "gold", "burn", "you will receive", "received")):
                bold_match = re.search(r"\*\*(\d+)\*\*", line)
                if bold_match:
                    try:
                        return int(bold_match.group(1))
                    except ValueError:
                        pass

        if len(embed_texts) > 3:
            tokens = embed_texts[3].split(" ")
            if len(tokens) > 1:
                cleaned = tokens[1].strip("*` ")
                try:
                    return int(cleaned)
                except ValueError:
                    pass
        return None

    async def kci_record(self, message: disnake.Message, embed_texts: list[str]):
        cardcode, grabber, record_value = self._parse_kci_fields(embed_texts)
        if grabber is None or record_value is None:
            return

        message_link = message.jump_url
        server_records = self._load_json(self.server_record_path, [])
        user_records = self._load_json(self.user_record_path, [])
        if not isinstance(server_records, list):
            server_records = []
        if not isinstance(user_records, list):
            user_records = []

        server_updated = False
        server_updated |= self._update_record(server_records, "fastest_grab", grabber, cardcode, record_value, "min", message_link)
        server_updated |= self._update_record(server_records, "slowest_grab", grabber, cardcode, record_value, "max", message_link)
        if server_updated:
            self._save_json(self.server_record_path, server_records)

        user_record = self._get_or_create_user_record(user_records, grabber)
        user_updated = False
        user_updated |= self._update_user_record(user_record, "fastest_grab", cardcode, record_value, "min", message_link)
        user_updated |= self._update_user_record(user_record, "slowest_grab", cardcode, record_value, "max", message_link)
        if user_updated:
            self._save_json(self.user_record_path, user_records)

        if server_updated or user_updated:
            await message.channel.send(
                "Đã ghi nhận:\n"
                f"Card code: `{cardcode or 'unknown'}`\n"
                f"Grabber: <@{grabber}>\n"
                f"Time: `{record_value}s`"
            )
            if server_updated:
                await message.channel.send("Cập nhật kỷ lục server thành công!")
            if user_updated:
                await message.channel.send("Cập nhật kỷ lục người dùng thành công!")

    async def burn_record(self, message: disnake.Message, embed_texts: list[str]):
        burn_value = self._parse_burn_value(embed_texts)
        if burn_value is None:
            return

        burn_message = message.reference.resolved if message.reference else None
        if not isinstance(burn_message, disnake.Message) and message.reference and message.reference.message_id:
            try:
                burn_message = await message.channel.fetch_message(message.reference.message_id)
            except (disnake.NotFound, disnake.Forbidden, disnake.HTTPException):
                burn_message = None

        if not isinstance(burn_message, disnake.Message):
            return

        userid = burn_message.author.id
        message_link = message.jump_url
        server_records = self._load_json(self.server_record_path, [])
        user_records = self._load_json(self.user_record_path, [])
        if not isinstance(server_records, list):
            server_records = []
        if not isinstance(user_records, list):
            user_records = []

        server_updated = self._update_record(server_records, "burn_highest", userid, None, burn_value, "max", message_link)
        if server_updated:
            self._save_json(self.server_record_path, server_records)

        user_record = self._get_or_create_user_record(user_records, userid)
        user_updated = self._update_user_record(user_record, "burn_highest", None, burn_value, "max", message_link)
        if user_updated:
            self._save_json(self.user_record_path, user_records)

        if server_updated or user_updated:
            await message.channel.send(
                "Đã ghi nhận burn record:\n"
                f"User: <@{userid}>\n"
                f"Burn value: `{burn_value}`"
            )
            if server_updated:
                await message.channel.send("Cập nhật kỷ lục burn server thành công!")
            if user_updated:
                await message.channel.send("Cập nhật kỷ lục burn người dùng thành công!")

    @commands.Cog.listener()
    async def on_message(self, message: disnake.Message):
        if message.author.id != self.karuta_id:
            return
        if not message.embeds:
            return

        embed_texts: list[str] = []
        for embed in message.embeds:
            if embed.title:
                embed_texts.append(embed.title)
            if embed.description:
                embed_texts.extend(embed.description.split("\n"))

        if not embed_texts:
            return

        if embed_texts[0] == "Burn Card":
            await self.burn_record(message, embed_texts)
        elif embed_texts[0] == "Card Details":
            await self.kci_record(message, embed_texts)
            
        


def setup(bot: commands.Bot):
    bot.add_cog(KarutaFilter(bot))