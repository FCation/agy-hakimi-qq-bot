"""The agy profiles supported for QQ chat, independent of prompt deduplication."""

from hashlib import sha256
import os
from pathlib import Path

import bot_env

DEFAULT = "default"
CUSTOM = "custom"
SETTING = "AGY_CHAT_PROFILE"
CHOICES = {DEFAULT, CUSTOM}
AGENT = "hakimi-chat"
CUSTOM_SESSIONS = Path(__file__).resolve().parent / "data" / "agy-custom-sessions"

CUSTOM_HEADER = """---
name: hakimi-chat
description: Hakimi QQ chat
mainAgent: true
subagent: false
excludeDefaultComponents: true
inheritMcp: false
commandExecutionPolicy: off
tools: [__CHAT_TOOLS__]
skills: []
---

"""


def custom_header(search_enabled):
    return CUSTOM_HEADER.replace("__CHAT_TOOLS__", "search_web" if search_enabled else "")


def configured():
    profile = os.environ.get(SETTING, DEFAULT)
    if profile not in CHOICES:
        raise ValueError(f"{SETTING} must be default or custom")
    return profile


def command(binary, profile, extra_args):
    args = [binary, "acp", "--include-default-customizations=false"]
    if profile == CUSTOM:
        args.extend(("--agent", AGENT))
    return [*args, *extra_args]


def _session_marker(session_id):
    return CUSTOM_SESSIONS / sha256(session_id.encode()).hexdigest()


def session_profile(session_id):
    return CUSTOM if _session_marker(session_id).is_file() else DEFAULT


def remember_session(session_id, profile):
    if profile == CUSTOM:
        CUSTOM_SESSIONS.mkdir(parents=True, exist_ok=True, mode=0o700)
        bot_env.atomic_write_text(_session_marker(session_id), "", mode=0o600)
