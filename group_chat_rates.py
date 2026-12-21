"""Saved per-group overrides for chat pacing and light poke replies."""

import json
from pathlib import Path

PATH = Path(__file__).resolve().parent / "data" / "group_chat_rates.json"
POKE_LIGHT_MODE = "QQ_POKE_LIGHT_MODE"
DEFAULTS = {
    "GROUP_AMBIENT_REPLY_PERCENT": 20,
    "GROUP_AMBIENT_TEXT_MIN_GAP_SECS": 0.0,
    "GROUP_AMBIENT_TEXT_MAX_PER_HOUR": 0,
    "GUARD_AMBIENT_GAP_SECS": 20.0,
    "GUARD_AMBIENT_MAX_PER_HOUR": 20,
    "GUARD_AMBIENT_BACKOFF": True,
    "GUARD_AMBIENT_MAX_GAP_SECS": 300.0,
    "ACTIVE_CONV_WINDOW_SECS": 25.0,
    "ACTIVE_CONV_MAX_PER_WINDOW": 1,
    POKE_LIGHT_MODE: True,
}


def load():
    try:
        saved = json.loads(PATH.read_text(encoding="utf-8"))
        return {group: {key: value for key, value in rates.items() if key in DEFAULTS}
                for group, rates in saved.items()}
    except FileNotFoundError:
        return {}
