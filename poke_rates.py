"""Saved per-account overrides for QQ poke and chat interactions."""

from collections import defaultdict, deque
import json
import os
import random
from pathlib import Path

PATH = Path(__file__).resolve().parent / "data" / "poke_rates.json"
GAP = "QQ_POKE_SENDER_GAP_SECS"
HOURLY = "QQ_POKE_SENDER_MAX_PER_HOUR"
DEFAULTS = {GAP: 90, HOURLY: 5}
CHAT_GAP = "QQ_CHAT_SENDER_GAP_SECS"
CHAT_HOURLY = "QQ_CHAT_SENDER_MAX_PER_HOUR"
CHAT_AMBIENT_PERCENT = "QQ_CHAT_SENDER_AMBIENT_PERCENT"
CHAT_DIRECT_PERCENT = "QQ_CHAT_SENDER_DIRECT_PERCENT"
CHAT_DM_PERCENT = "QQ_CHAT_SENDER_DM_PERCENT"
POKE_PERCENT = "QQ_POKE_RESPONSE_PERCENT"
MENTION_PERCENT = "GROUP_MENTION_RESPONSE_PERCENT"
REPLY_PERCENT = "GROUP_REPLY_RESPONSE_PERCENT"
KEYWORD_PERCENT = "GROUP_KEYWORD_RESPONSE_PERCENT"
RESPONSE_DEFAULTS = dict.fromkeys((MENTION_PERCENT, REPLY_PERCENT, KEYWORD_PERCENT, POKE_PERCENT), 100)
PROBABILITIES = {CHAT_AMBIENT_PERCENT, CHAT_DIRECT_PERCENT, CHAT_DM_PERCENT, *RESPONSE_DEFAULTS}
OVERRIDE_DEFAULTS = {
    **DEFAULTS, CHAT_GAP: 0, CHAT_HOURLY: 0,
    CHAT_AMBIENT_PERCENT: 0, CHAT_DIRECT_PERCENT: 100, CHAT_DM_PERCENT: 100, POKE_PERCENT: 100,
}


def load():
    try:
        return json.loads(PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def draw(uid, key, inherited):
    chance = load().get(uid, {}).get(key, inherited)
    return chance == 100 or (chance > 0 and random.randrange(100) < chance)


class SenderLimits:
    def __init__(self, gap_key, hourly_key):
        self.gap_key = gap_key
        self.hourly_key = hourly_key
        self.recent = defaultdict(deque)

    def allows(self, uid, now):
        overrides = load().get(uid, {})
        gap = overrides.get(self.gap_key, int(os.environ.get(self.gap_key, OVERRIDE_DEFAULTS[self.gap_key])))
        maximum = overrides.get(self.hourly_key, int(os.environ.get(self.hourly_key, OVERRIDE_DEFAULTS[self.hourly_key])))
        recent = self.recent[uid]
        if recent and now - recent[-1] < gap:
            return False
        while recent and now - recent[0] >= 3600:
            recent.popleft()
        return not maximum or len(recent) < maximum

    def record(self, uid, now):
        self.recent[uid].append(now)
