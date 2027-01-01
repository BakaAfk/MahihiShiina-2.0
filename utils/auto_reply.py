"""Pure validation, normalization, matching, and template rendering helpers for Auto-Reply rules."""

from __future__ import annotations

import re
import secrets
import unicodedata
from typing import Any

VALID_ACTION_TYPES = ("message", "reaction", "member_join", "voice_join")
VALID_MATCH_MODES = ("contains", "exact", "starts_with", "ends_with", "word", "regex")
VALID_REPLY_MODES = ("reply", "send", "react", "dm")

MAX_AUTO_REPLY_RULES = 100
MAX_NAME_LEN = 80
MAX_TRIGGER_LEN = 200
MAX_RESPONSE_LEN = 1900


def strip_vietnamese_accents(text: str) -> str:
    """Fold Vietnamese diacritics (including đ/Đ) for accent-insensitive trigger matching."""
    replaced = text.replace("đ", "d").replace("Đ", "D")
    normalized = unicodedata.normalize("NFD", replaced)
    return "".join(ch for ch in normalized if unicodedata.category(ch) != "Mn")


def _coerce_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("1", "true", "yes", "on", "bat", "bật"):
            return True
        if low in ("0", "false", "no", "off", "tat", "tắt"):
            return False
    raise ValueError(f"Giá trị boolean không hợp lệ: {value!r}")


def _coerce_id_list(value: Any, field_name: str) -> list[int]:
    if value in (None, ""):
        return []
    if isinstance(value, str):
        raw_items = [x.strip() for x in re.split(r"[\s,;]+", value) if x.strip()]
    elif isinstance(value, (list, tuple, set)):
        raw_items = list(value)
    else:
        raise ValueError(f"'{field_name}' phải là danh sách ID.")

    cleaned: list[int] = []
    seen: set[int] = set()
    for item in raw_items:
        if item in (None, "", 0, "0"):
            continue
        try:
            iv = int(str(item).strip())
        except (TypeError, ValueError) as exc:
            raise ValueError(f"ID không hợp lệ trong '{field_name}': {item!r}") from exc
        if iv < 0:
            raise ValueError(f"ID trong '{field_name}' không được âm.")
        if iv > 0 and iv not in seen:
            seen.add(iv)
            cleaned.append(iv)
    return cleaned


def _coerce_int_range(
    value: Any, field_name: str, *, default: int, min_val: int, max_val: int
) -> int:
    if value in (None, ""):
        return default
    if isinstance(value, bool):
        raise ValueError(f"'{field_name}' phải là số nguyên.")
    try:
        iv = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"'{field_name}' phải là số nguyên hợp lệ.") from exc
    if iv < min_val or iv > max_val:
        raise ValueError(f"'{field_name}' phải nằm trong khoảng {min_val}..{max_val}.")
    return iv


def generate_rule_id(existing_ids: set[str] | None = None) -> str:
    used = existing_ids or set()
    for _ in range(32):
        candidate = f"ar_{secrets.token_hex(4)}"
        if candidate not in used:
            return candidate
    return f"ar_{secrets.token_hex(8)}"


def normalize_auto_reply_rule(
    raw: dict[str, Any],
    *,
    existing_ids: set[str] | None = None,
    fallback_id: str | None = None,
) -> dict[str, Any]:
    """Validate and return a canonical Auto-Reply rule dict."""
    if not isinstance(raw, dict):
        raise ValueError("Mỗi quy tắc Auto-Reply phải là một JSON object.")

    raw_id = str(raw.get("id") or fallback_id or "").strip()
    if raw_id:
        if not re.fullmatch(r"[A-Za-z0-9_-]{2,40}", raw_id):
            raise ValueError(
                "Mã quy tắc (id) chỉ được gồm chữ, số, '_' hoặc '-' (2-40 ký tự)."
            )
        rule_id = raw_id
    else:
        rule_id = generate_rule_id(existing_ids)

    action_type = str(raw.get("action_type") or "message").strip().lower()
    if action_type not in VALID_ACTION_TYPES:
        raise ValueError(
            f"Loại hành động không hợp lệ: '{action_type}'. Hỗ trợ: {', '.join(VALID_ACTION_TYPES)}."
        )

    match_mode = str(raw.get("match_mode") or "contains").strip().lower()
    if match_mode not in VALID_MATCH_MODES:
        raise ValueError(
            f"Kiểu so khớp không hợp lệ: '{match_mode}'. Hỗ trợ: {', '.join(VALID_MATCH_MODES)}."
        )

    reply_mode_default = "reply" if action_type == "message" else "send"
    reply_mode = str(raw.get("reply_mode") or reply_mode_default).strip().lower()
    if reply_mode not in VALID_REPLY_MODES:
        raise ValueError(
            f"Kiểu phản hồi không hợp lệ: '{reply_mode}'. Hỗ trợ: {', '.join(VALID_REPLY_MODES)}."
        )

    if action_type in ("member_join", "voice_join") and reply_mode in (
        "reply",
        "react",
    ):
        reply_mode = "send"

    name = str(raw.get("name") or "").strip()
    if len(name) > MAX_NAME_LEN:
        raise ValueError(f"Tên quy tắc không được vượt quá {MAX_NAME_LEN} ký tự.")

    trigger = str(raw.get("trigger") or "").strip()
    if len(trigger) > MAX_TRIGGER_LEN:
        raise ValueError(
            f"Nội dung kích hoạt không được vượt quá {MAX_TRIGGER_LEN} ký tự."
        )
    if action_type == "message" and not trigger:
        raise ValueError(
            "Quy tắc theo tin nhắn bắt buộc phải có từ khóa / cụm từ kích hoạt."
        )

    case_sensitive = _coerce_bool(raw.get("case_sensitive"), default=False)
    ignore_accents = _coerce_bool(raw.get("ignore_accents"), default=False)

    if action_type == "message" and match_mode == "regex":
        flags = 0 if case_sensitive else re.IGNORECASE
        try:
            re.compile(trigger, flags)
        except re.error as exc:
            raise ValueError(f"Biểu thức Regex không hợp lệ: {exc}") from exc

    response = str(raw.get("response") or "").strip()
    if not response:
        raise ValueError("Nội dung bot trả lời không được để trống.")
    if len(response) > MAX_RESPONSE_LEN:
        raise ValueError(
            f"Nội dung trả lời không được vượt quá {MAX_RESPONSE_LEN} ký tự."
        )

    enabled = _coerce_bool(raw.get("enabled"), default=True)
    mention_author = _coerce_bool(raw.get("mention_author"), default=True)
    cooldown_sec = _coerce_int_range(
        raw.get("cooldown_sec"), "cooldown_sec", default=5, min_val=0, max_val=86400
    )
    chance_pct = _coerce_int_range(
        raw.get("chance_pct"), "chance_pct", default=100, min_val=1, max_val=100
    )

    channel_ids = _coerce_id_list(raw.get("channel_ids"), "channel_ids")
    user_ids = _coerce_id_list(raw.get("user_ids"), "user_ids")
    role_ids = _coerce_id_list(raw.get("role_ids"), "role_ids")

    return {
        "id": rule_id,
        "name": name,
        "enabled": enabled,
        "action_type": action_type,
        "match_mode": match_mode,
        "trigger": trigger,
        "case_sensitive": case_sensitive,
        "ignore_accents": ignore_accents,
        "response": response,
        "reply_mode": reply_mode,
        "mention_author": mention_author,
        "cooldown_sec": cooldown_sec,
        "chance_pct": chance_pct,
        "channel_ids": channel_ids,
        "user_ids": user_ids,
        "role_ids": role_ids,
    }


def normalize_auto_reply_rules(
    raw_rules: Any, *, max_items: int = MAX_AUTO_REPLY_RULES
) -> list[dict[str, Any]]:
    if raw_rules is None:
        return []
    if not isinstance(raw_rules, list):
        raise ValueError("Danh sách quy tắc Auto-Reply phải là một mảng (list).")
    if len(raw_rules) > max_items:
        raise ValueError(
            f"Số quy tắc Auto-Reply vượt quá giới hạn tối đa ({max_items})."
        )

    normalized: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for entry in raw_rules:
        rule = normalize_auto_reply_rule(entry, existing_ids=seen_ids)
        if rule["id"] in seen_ids:
            raise ValueError(f"Trùng mã quy tắc Auto-Reply: '{rule['id']}'.")
        seen_ids.add(rule["id"])
        normalized.append(rule)
    return normalized


def serialize_auto_reply_rule_web(rule: dict[str, Any]) -> dict[str, Any]:
    """Serialize a rule dict with 64-bit Snowflake IDs as strings for lossless JS JSON."""
    out = dict(rule)
    for field in ("channel_ids", "user_ids", "role_ids"):
        out[field] = [str(value) for value in (rule.get(field) or []) if value]
    return out


def serialize_auto_reply_rules_web(
    rules: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    return [
        serialize_auto_reply_rule_web(r) for r in (rules or []) if isinstance(r, dict)
    ]


def _prepare_text(text: str, *, case_sensitive: bool, ignore_accents: bool) -> str:
    out = text
    if ignore_accents:
        out = strip_vietnamese_accents(out)
    if not case_sensitive:
        out = out.lower()
    return out


def match_message_trigger(content: str, rule: dict[str, Any]) -> bool:
    """Return True if `content` matches a message-action rule."""
    if not content:
        return False
    trigger = str(rule.get("trigger") or "")
    if not trigger:
        return False

    mode = str(rule.get("match_mode") or "contains").lower()
    case_sensitive = bool(rule.get("case_sensitive", False))
    ignore_accents = bool(rule.get("ignore_accents", False))

    if mode == "regex":
        haystack = strip_vietnamese_accents(content) if ignore_accents else content
        pattern = strip_vietnamese_accents(trigger) if ignore_accents else trigger
        flags = 0 if case_sensitive else re.IGNORECASE
        try:
            return re.search(pattern, haystack[:2000], flags) is not None
        except re.error:
            return False

    haystack = _prepare_text(
        content, case_sensitive=case_sensitive, ignore_accents=ignore_accents
    )
    needle = _prepare_text(
        trigger, case_sensitive=case_sensitive, ignore_accents=ignore_accents
    )

    if mode == "exact":
        return haystack.strip() == needle.strip()
    if mode == "starts_with":
        return haystack.lstrip().startswith(needle)
    if mode == "ends_with":
        return haystack.rstrip().endswith(needle)
    if mode == "word":
        pattern = rf"(?<!\w){re.escape(needle)}(?!\w)"
        return re.search(pattern, haystack) is not None
    # Default: contains
    return needle in haystack


def match_reaction_trigger(
    emoji_str: str, emoji_name: str, rule: dict[str, Any]
) -> bool:
    """Return True if an added reaction matches a reaction-action rule."""
    trigger = str(rule.get("trigger") or "").strip()
    if not trigger:
        return True
    case_sensitive = bool(rule.get("case_sensitive", False))
    if not case_sensitive:
        t = trigger.lower()
        return (
            t == emoji_str.lower()
            or t == emoji_name.lower()
            or t == f":{emoji_name.lower()}:"
        )
    return trigger == emoji_str or trigger == emoji_name or trigger == f":{emoji_name}:"


def matches_member_scope(
    *,
    user_id: int,
    role_ids: set[int] | list[int],
    rule: dict[str, Any],
) -> bool:
    """Check user_ids and role_ids scope filters on a rule."""
    allowed_users = rule.get("user_ids") or []
    if allowed_users and int(user_id) not in {int(x) for x in allowed_users}:
        return False

    allowed_roles = rule.get("role_ids") or []
    if allowed_roles:
        member_roles = {int(r) for r in role_ids}
        if not member_roles.intersection({int(x) for x in allowed_roles}):
            return False
    return True


def matches_channel_scope(
    *,
    channel_id: int,
    parent_channel_id: int | None,
    rule: dict[str, Any],
) -> bool:
    """Check channel_ids scope filter on a rule (supporting thread parent inheritance)."""
    allowed_channels = rule.get("channel_ids") or []
    if not allowed_channels:
        return True
    allowed_set = {int(x) for x in allowed_channels}
    if int(channel_id) in allowed_set:
        return True
    return bool(parent_channel_id and int(parent_channel_id) in allowed_set)


def render_response_template(
    template: str,
    *,
    user_id: int,
    username: str,
    display_name: str,
    channel_id: int | None = None,
    channel_name: str = "",
    trigger: str = "",
) -> str:
    """Safely render supported placeholders without crashing on arbitrary braces."""
    replacements = {
        "{user}": f"<@{user_id}>",
        "{username}": str(username or ""),
        "{display_name}": str(display_name or username or ""),
        "{channel}": f"<#{channel_id}>" if channel_id else "",
        "{channel_name}": str(channel_name or ""),
        "{trigger}": str(trigger or ""),
    }
    rendered = str(template)
    for token, val in replacements.items():
        if token in rendered:
            rendered = rendered.replace(token, val)
    return rendered[:2000]
