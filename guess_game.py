"""Local group letter game. Mask/reveal adapted from apshuang's MIT guess_character.py."""

from dataclasses import dataclass, field
import json
from pathlib import Path
import random
import re
import time
import unicodedata

CATALOG = Path(__file__).resolve().parent / "data" / "guess_catalog.json"
LABELS = {"phigros": "Phigros", "arcaea": "Arcaea", "mix": "Phigros + Arcaea"}
GAMES = {"": "mix", "mix": "mix", "混合": "mix", "phigros": "phigros", "phi": "phigros", "鸽游": "phigros",
         "arcaea": "arcaea", "arc": "arcaea", "韵律源点": "arcaea"}
OPEN = re.compile(r"(#?(?:开|出|翻|open))(\s*)(\w)", re.I)
NUMBERED = re.compile(r"(?:#?猜\s*([1-5])\s*[.:、]?\s*|#?n([1-5])\s*[.:、]?\s*|#?第([1-5])个\s*)(.+)", re.I)
SHORT_NUMBERED = re.compile(r"([1-5])[.、:]\s*(.+)")
START = re.compile(r"(?:开字母|猜字母)(.*)", re.I)
IDLE_SECS = 600
REPLY_PREFIX = "【开字母】"
HELP = (
    "开字母猜曲：/guess（混合）、/guess phigros、/guess arcaea。\n"
    "开A｜猜1 曲名｜开歌 曲名｜/guess hint 提示｜/guess end 公布答案。\n"
    "也可以引用游戏盘面直接发字母或曲名。"
)


def name_key(text):
    return "".join(char for char in unicodedata.normalize("NFKD", text).casefold() if char.isalnum())


def covered(title, opened):
    return "".join(char if not char.isalnum() or name_key(char) in opened else "＊" for char in title)


@dataclass(frozen=True)
class Song:
    title: str
    keys: frozenset
    game: str


@dataclass
class Round:
    game: str
    owner: str
    songs: list
    updated: float
    opened: dict = field(default_factory=dict)
    solved: set = field(default_factory=set)

    def board(self, reveal=False):
        lines = [REPLY_PREFIX + LABELS[self.game]]
        for i, song in enumerate(self.songs):
            tag = "✓" if i in self.solved else " "
            title = song.title if reveal or i in self.solved else covered(song.title, self.opened)
            suffix = f" [{LABELS[song.game]}]" if self.game == "mix" else ""
            lines.append(f"{tag}{i + 1}. {title}{suffix}")
        if self.opened:
            lines.append("已开：" + "、".join(self.opened.values()))
        return "\n".join(lines)


class Game:
    def __init__(self):
        data = json.loads(CATALOG.read_text(encoding="utf-8"))
        self.pools = {game: [
            Song(title, frozenset(name_key(name) for name in (title, *aliases)), game)
            for title, aliases in rows if any(char.isalnum() for char in title)
        ] for game, rows in data.items()}
        self.pools["mix"] = list({
            name_key(song.title): song for pool in self.pools.values() for song in pool
        }.values())
        self.keys = {key for pool in self.pools.values() for song in pool for key in song.keys}
        self.rounds = {}

    def active(self, group):
        game = self.rounds.get(group)
        if game and time.monotonic() - game.updated >= IDLE_SECS:
            del self.rounds[group]
            return None
        return game

    def request(self, group, text, *, mentioned_bot=False, game_reply=False):
        text = unicodedata.normalize("NFKC", text).strip()
        if not text:
            return None
        cmd = text.split(None, 1)
        if cmd[0].lower() == "/guess":
            arg = cmd[1].strip() if len(cmd) > 1 else ""
            if "\n" in text:
                return ("help", "")
            if not group:
                return ("group_only", "")
            args = arg.split(None, 1)
            if args and args[0].lower() in {"open", "letter", "answer"} and len(args) == 2:
                return ("answer", (None, args[1])) if args[0].lower() == "answer" else ("open", args[1])
            if arg.lower() in {"help", "hint", "end", "status"}:
                return (arg.lower(), "")
            return ("start", arg.lower())
        if not group or "\n" in text or text.startswith("/"):
            return None
        start = START.fullmatch(text)
        if start and start[1].strip().lower() in GAMES:
            return ("start", start[1].strip().lower())
        if text in ("结束开字母", "开字母答案", "不玩了"):
            return ("end", "") if self.active(group) or text != "不玩了" else None
        if text in ("开字母提示", "猜歌提示"):
            return ("hint", "")
        game = self.active(group)
        if len(text) == 1 and text.isalnum() and (game_reply or (game and mentioned_bot and text.isascii())):
            return ("open", text)
        match = OPEN.fullmatch(text)
        if match:
            command, separator, char = match.groups()
            if char.isalnum() and (char.isascii() or game_reply or (game and (separator or command.startswith("#")))):
                return ("open", char)
        for pattern in (NUMBERED, SHORT_NUMBERED) if game else (NUMBERED,):
            answer = pattern.fullmatch(text)
            if answer:
                groups = answer.groups()
                return ("answer", (int(next(item for item in groups[:-1] if item)), groups[-1]))
        song = re.fullmatch(r"#?(?:开歌\s*|猜歌\s+)(.+)", text)
        if song:
            return ("answer", (None, song[1]))
        if game_reply or (game and len(text) >= 2 and name_key(text) in self.keys):
            return ("answer", (None, text))
        return None

    def play(self, request, group, user, is_admin):
        cmd, value = request
        if cmd == "group_only":
            return "开字母是群聊游戏，请到群里发送 /guess。"
        if cmd == "help":
            return HELP
        game = self.active(group)
        if cmd == "start":
            if value not in GAMES:
                return HELP
            if game:
                return game.board()
            level = GAMES[value]
            game = self.rounds[group] = Round(level, user, random.sample(self.pools[level], 5), time.monotonic())
            return game.board() + "\n开A 翻字母，猜1 曲名 抢答；/guess help 查看玩法。"
        if not game:
            return "本群还没开局，发送 /guess 开始。" if cmd == "status" else ""
        if cmd == "status":
            return game.board()
        if cmd == "end":
            if user != game.owner and not is_admin:
                return ""
            del self.rounds[group]
            return "本局结束，答案：\n" + game.board(reveal=True)
        if cmd == "hint":
            hidden = {name_key(ch): ch for i, song in enumerate(game.songs) if i not in game.solved
                      for ch in song.title if ch.isalnum() and name_key(ch) not in game.opened}
            if not hidden:
                return ""
            value = random.choice(list(hidden.values()))
            cmd = "open"
        if cmd == "open":
            if len(value) != 1 or not value.isalnum():
                return "一次只能开一个字母或数字，例如：开A。"
            key = name_key(value)
            if not key or key in game.opened:
                return ""
            game.updated = time.monotonic()
            game.opened[key] = value.upper()
            return game.board()

        slot, title = value
        key = name_key(title)
        hits = [i for i, song in enumerate(game.songs) if i not in game.solved
                and (slot is None or i + 1 == slot) and key in song.keys]
        if not hits:
            return ""
        if len(hits) > 1:
            return "这个别名对应不止一道题，请加题号，例如：猜1 曲名。"
        game.solved.add(hits[0])
        game.updated = time.monotonic()
        finished = len(game.solved) == len(game.songs)
        if finished:
            del self.rounds[group]
        return ("全部猜对啦！" if finished else f"第 {hits[0] + 1} 首猜对：{game.songs[hits[0]].title}") + "\n" + game.board()
