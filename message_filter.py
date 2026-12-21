"""QQ message admission rules shared by the gateway and history backfill."""

import json
from pathlib import Path
import re
import time

import bot_env
import onebot_common

DATA = Path(__file__).resolve().parent / "data"
RULES_PATH = DATA / "message_filters.json"
QUIET_PATH = DATA / "quiet_windows.json"
CHAT_POWER_PATH = DATA / "chat_power.json"
DEFAULTS = {"ignored_accounts": "", "ignored_keywords": "", "ignore_foreign_slash": True}
QUIET_PREFIX = "【接收暂停】"
MAX_QUIET_SECONDS = 604800
_CQ = re.compile(r"\[CQ:(\w+)(?:,([^\]]*))?\]")


def _read(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def read_settings():
    return _read(RULES_PATH, dict(DEFAULTS))


def save_settings(values):
    if not isinstance(values, dict) or values.keys() != DEFAULTS.keys():
        raise ValueError("消息过滤设置格式不正确。")
    for key, default in DEFAULTS.items():
        if type(values[key]) is not type(default):
            raise ValueError("消息过滤设置格式不正确。")
    accounts = re.split(r"[,，\s]+", values["ignored_accounts"].strip())
    accounts = list(dict.fromkeys(filter(None, accounts)))
    if any(not re.fullmatch(r"[0-9]{5,15}", account) for account in accounts):
        raise ValueError("忽略账号须为 5–15 位 QQ 号，可用逗号或换行分隔。")
    keywords = list(dict.fromkeys(line.strip() for line in values["ignored_keywords"].splitlines() if line.strip()))
    state = {
        "ignored_accounts": "\n".join(accounts),
        "ignored_keywords": "\n".join(keywords),
        "ignore_foreign_slash": values["ignore_foreign_slash"],
    }
    bot_env.atomic_write_text(RULES_PATH, json.dumps(state, ensure_ascii=False) + "\n", mode=0o600)


def chat_enabled():
    return _read(CHAT_POWER_PATH, True)


def set_chat_enabled(enabled):
    if type(enabled) is not bool:
        raise ValueError("聊天开关只接受开启或关闭。")
    bot_env.atomic_write_text(CHAT_POWER_PATH, json.dumps(enabled) + "\n", mode=0o600)


def quiet_windows():
    return _read(QUIET_PATH, [])


def quiet_active(windows, now):
    return bool(windows and windows[-1][0] <= now < windows[-1][1])


def set_quiet(seconds, now):
    windows = quiet_windows()
    if quiet_active(windows, now):
        windows[-1][1] = now + seconds
    elif seconds:
        windows.append([now, now + seconds])
    bot_env.atomic_write_text(QUIET_PATH, json.dumps(windows) + "\n", mode=0o600)
    return windows


def message_parts(event):
    message = event.get("message") or event.get("raw_message", "")
    text, mentions, replies = [], set(), []
    if isinstance(message, str):
        for m in _CQ.finditer(message):
            if m[1] in ("at", "reply"):
                values = onebot_common.parse_cq_params(m[2] or "")
                if m[1] == "at":
                    mentions.add(str(values.get("qq", "")))
                else:
                    replies.append(str(values.get("id", "")))
        text.append(onebot_common.unescape_cq_value(_CQ.sub("", message), unescape_comma=False))
    elif isinstance(message, list):
        for segment in message:
            if not isinstance(segment, dict):
                continue
            data = segment.get("data") or {}
            if segment.get("type") == "text":
                text.append(str(data.get("text", "")))
            elif segment.get("type") == "at":
                mentions.add(str(data.get("qq", "")))
            elif segment.get("type") == "reply":
                replies.append(str(data.get("id", "")))
    return "".join(text).strip(), mentions - {"", "all"}, tuple(filter(None, replies))


def command_name(text):
    head = text.split(None, 1)
    return head[0].lower() if text.startswith("/") else ""


def foreign_slash(command, mentions, replies, bot_qq, is_group, is_bot_reply):
    if not command or not is_group:
        return False
    if mentions:
        return bot_qq not in mentions
    # Local commands may quote a message without addressing its sender.
    if command in ("/img", "/guess"):
        return False
    if replies:
        return not any(is_bot_reply(mid) for mid in replies)
    return command not in ("/quiet", "/guess")


def matches_rules(rules, user_id, text):
    if user_id in rules["ignored_accounts"].splitlines():
        return True
    text = text.casefold()
    return any(word.casefold() in text for word in rules["ignored_keywords"].splitlines())
