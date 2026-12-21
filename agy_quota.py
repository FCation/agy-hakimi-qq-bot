"""Shared Antigravity quota gate for chat and background memory."""

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
from threading import Lock
import time

import bot_env
from file_lock import file_lock

PATH = Path(__file__).resolve().parent / "data" / "agy_quota.json"
WINDOWS = ("5h", "weekly")
CHECK_INTERVAL = 300
CHINA = timezone(timedelta(hours=8))
_refresh_lock = Lock()
_duration = re.compile(r"\bresets in\s+((?:\d+(?:\.\d+)?[hms]\s*)+)", re.IGNORECASE)


def group(model):
    return "3p" if model.lower().startswith(("claude-", "gpt-")) else "gemini"


def read():
    try:
        return json.loads(PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"quota": {}, "blocked_until": {}, "checked_at": 0}


def _save(state):
    bot_env.atomic_write_text(PATH, json.dumps(state) + "\n", mode=0o600)


def _active_windows(state, family):
    return [
        entry for window in WINDOWS
        if (entry := state["quota"].get(f"{family}-{window}"))
        and not entry.get("disabled") and isinstance(entry.get("remaining_fraction"), (int, float))
    ]


def paused(model, state=None):
    if state is None:
        state = read()
    family = group(model)
    windows = _active_windows(state, family)
    return family in state["blocked_until"] or not windows or any(
        entry["remaining_fraction"] <= 0 for entry in windows
    )


TAKEOVER_KEY = "WEB_TAKEOVER"


def takeover_enabled():
    """网页反代全面接管开关（bot.env: WEB_TAKEOVER=1），每次热读文件。"""
    raw = ""
    try:
        raw = str(bot_env.parse_file().get(TAKEOVER_KEY, "") or "")
    except Exception:
        raw = ""
    if not raw:
        raw = os.environ.get(TAKEOVER_KEY, "")
    return str(raw).strip().lower() in {"1", "true", "yes", "on", "enabled"}


def blocks(model, state=None):
    """调用方是否应当停手：agy 没额度并且没有接管。

    paused() 只反映额度；refresh() 在窗口重置后会把 paused 翻回 False，
    所以这里天然是"额度恢复就自动切回 agy 主链路"。
    """
    return paused(model, state) and not takeover_enabled()


def note_exhausted(model, error):
    """Latch a provider 429 until a quota refresh confirms the model can resume."""
    match = _duration.search(error)
    delay = CHECK_INTERVAL
    if match:
        scale = {"h": 3600, "m": 60, "s": 1}
        delay = sum(float(n) * scale[unit.lower()] for n, unit in re.findall(r"(\d+(?:\.\d+)?)([hms])", match[1], re.I))
    family = group(model)
    with file_lock(PATH.with_suffix(".lock")):
        state = read()
        deadline = time.time() + delay
        if state["blocked_until"].get(family, 0) < deadline:
            state["blocked_until"][family] = deadline
            _save(state)


def _reset(entry):
    value = entry.get("reset_time")
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() if value else 0


def next_check(state, models):
    checked = state["checked_at"]
    checks = []
    for family in {group(model) for model in models}:
        windows = _active_windows(state, family)
        blocked = [window for window in windows if window["remaining_fraction"] <= 0]
        deadline = max([state["blocked_until"].get(family, 0), *(_reset(w) for w in blocked)])
        checks.append(deadline if deadline > checked else checked + CHECK_INTERVAL)
    return min(checks)


def refresh():
    from webui.account_usage import agy_status

    with _refresh_lock:
        snapshot = agy_status()
        if not snapshot["quota"]:
            raise ValueError("Antigravity 未返回官方额度")
        with file_lock(PATH.with_suffix(".lock")):
            state = read()
            now = time.time()
            state["checked_at"] = now
            state["quota"] = snapshot["quota"]
            for family, until in list(state["blocked_until"].items()):
                windows = _active_windows(state, family)
                if windows and all(w["remaining_fraction"] > 0 for w in windows):
                    del state["blocked_until"][family]
            _save(state)
            return state


def chat_model():
    return os.environ.get("AGY_MODEL", "").strip()


def memory_model():
    return os.environ.get("MEMORY_MODEL", "gemini-4-neon").strip()


def usage_report():
    from token_usage import today_usage

    total, chat, memory = today_usage()
    return (
        f"今日已入账（北京时间）：{total:,} Token；聊天 {chat:,}，后台记忆 {memory:,}。\n"
        + report(read())
    )


def report(state):
    lines = ["Antigravity 官方模型额度（北京时间）"]
    if state["checked_at"]:
        lines.append("查询时间：" + datetime.fromtimestamp(state["checked_at"], CHINA).strftime("%m-%d %H:%M"))
    for name, key in (("Gemini", "gemini"), ("Claude / GPT", "3p")):
        for label, window in (("5 小时", "5h"), ("每周", "weekly")):
            entry = state["quota"].get(f"{key}-{window}", {})
            remaining = entry.get("remaining_fraction")
            reset = _reset(entry)
            if entry.get("disabled"):
                text = "该窗口未启用"
            elif not isinstance(remaining, (int, float)):
                text = "官方数据不可用"
            else:
                text = f"剩余 {remaining:.2%}"
                if reset > time.time():
                    text += "，" + datetime.fromtimestamp(reset, CHINA).strftime("%m-%d %H:%M") + " 重置"
            lines.append(f"{name} · {label}：{text}")
    lines.append("聊天：" + ("暂停" if paused(chat_model(), state) else "可用"))
    lines.append("后台记忆：" + ("暂停" if paused(memory_model(), state) else "可用"))
    return "\n".join(lines)
