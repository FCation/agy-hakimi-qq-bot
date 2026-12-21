"""Store structured grade submissions, without images or image references."""

from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sqlite3
from statistics import mean
import time

ROOT = Path.home() / ".local" / "state" / "hakimi-grades"
DIRECTIVE = re.compile(r"(?m)^\s*\[\[QQ:score_save\s+([^\n]*?)\]\][ \t]*$")
GRADE_QUERY = re.compile(r"成绩|查分|考分|分数|绩点|最佳|纪录|战绩|进步|GPA|score", re.I)
GAME_METRICS = {
    "phigros": {"score": 1_000_000, "accuracy": 100},
    "arcaea": {"score": 20_000_000, "far": 20_000, "lost": 20_000},
    "maimai dx": {"achievement": 101, "dx_score": 100_000},
}
GAME_MARKS = {
    "phigros": {"FC", "AP"},
    "arcaea": {"FR", "PM"},
    "maimai dx": {"FC", "FC+", "AP", "AP+"},
}
GAME_QUERY = {
    "phigros": re.compile(r"phigros|菲格罗斯|鸽游", re.I),
    "arcaea": re.compile(r"arcaea|韵律源点", re.I),
    "maimai dx": re.compile(r"maimai|舞萌", re.I),
}
GAME_PROMPT = (
    "音游 subject 写曲名、game 用 phigros / arcaea / maimai dx，chart 写谱面难度"
    "（舞萌须含 DX 或 STD，如 DX MASTER）。Phigros 可填 score、accuracy；"
    "Arcaea 可填 score、far、lost；舞萌可填 achievement、dx_score。"
    "百分比写 98.76 这样的数字；mark 仅抄清晰可见的 FC/AP/FR/PM 等标记。"
    "不记录昵称、学号、图片和网址，不猜字段。不把改速、自制等非标准成绩混进标准谱面。"
)
GROUP_PROMPT = (
    '[本群 Hakimi 成绩表] 本条是明确发给你的原图。由你判断是否是清楚、可确认谱面的音游成绩。'
    '适合计入本群共同成绩表时另起一行输出 '
    '[[QQ:score_save {"scores":[{"game":"phigros","subject":"曲名","chart":"IN","score":900000}]}]]。'
    '尊重不记录的要求；不报投喂人身份，也不录考试成绩。由系统确认保存。' + GAME_PROMPT
)
PRIVATE_PROMPT = (
    '[私聊成绩记忆] 只有本条直发图片中确实是本人清晰可读的成绩、适合保存且用户没有拒绝时，'
    '另起一行输出 [[QQ:score_save {"scores":[{"subject":"科目","score":90,"max_score":100}]}]]。'
    '考试可附 exam；不明字段省略。私聊只记入本人私聊库，不计入任何群。' + GAME_PROMPT
)


def scope_path(group_id, uploader):
    filename = f"group-{int(group_id)}" if group_id else f"dm-{int(uploader)}"
    return ROOT / (filename + ".sqlite3")


def connect(path):
    ROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE IF NOT EXISTS grade_submissions (uploader TEXT NOT NULL, scores TEXT NOT NULL, recorded_at INTEGER NOT NULL)")
    return conn


def parse(payload, *, games_only=False):
    decoded = json.loads(payload)
    if not isinstance(decoded, dict) or set(decoded) != {"scores"}:
        raise ValueError("expected scores")
    scores = decoded["scores"]
    if not isinstance(scores, list) or not 1 <= len(scores) <= 24:
        raise ValueError("expected 1–24 scores")
    for item in scores:
        if not isinstance(item, dict):
            raise ValueError("invalid score fields")
        game = item.get("game")
        if "game" not in item:
            if games_only:
                raise ValueError("only game results belong to a group scoreboard")
            required = {"subject", "score"}
            allowed = required | {"max_score", "exam"}
            units = {"score": 10_000, "max_score": 10_000}
            labels = ("subject", "exam")
        else:
            if not isinstance(game, str) or game not in GAME_METRICS:
                raise ValueError("unsupported game")
            required = {"game", "subject", "chart"}
            units = GAME_METRICS[game]
            allowed = required | set(units) | {"mark"}
            labels = ("subject", "chart")
            if not item.keys() & units.keys():
                raise ValueError("missing game result")
            if "mark" in item and (not isinstance(item["mark"], str) or item["mark"] not in GAME_MARKS[game]):
                raise ValueError("invalid clear mark")
        if not required <= item.keys() <= allowed:
            raise ValueError("invalid score fields")
        for key in labels:
            if key in item:
                value = item[key]
                if not isinstance(value, str) or not 0 < len(value.strip()) <= 100 or any(ord(c) < 32 for c in value):
                    raise ValueError("invalid grade description")
                item[key] = value.strip()
        for key, maximum in units.items():
            if key in item and (type(item[key]) not in (int, float) or not 0 <= item[key] <= maximum):
                raise ValueError("invalid grade number")
        if game:
            item["chart"] = item["chart"].upper()
            if game == "maimai dx" and not item["chart"].startswith(("DX ", "STD ")):
                raise ValueError("maimai requires chart type")
        if "max_score" in item and (item["max_score"] <= 0 or item["score"] > item["max_score"]):
            raise ValueError("invalid maximum")
    return scores


def save(group_id, uploader, scores):
    with closing(connect(scope_path(group_id, uploader))) as conn, conn:
        conn.execute(
            "INSERT INTO grade_submissions VALUES (?, ?, ?)",
            (uploader, json.dumps(scores, ensure_ascii=False), int(time.time())),
        )


def recent(uploader):
    path = scope_path("", uploader)
    if not path.exists():
        return []
    with closing(connect(path)) as conn:
        return [
            {"recorded_at": datetime.fromtimestamp(recorded_at, timezone(timedelta(hours=8))).isoformat(timespec="minutes"),
             "scores": json.loads(scores)}
            for scores, recorded_at in conn.execute(
                "SELECT scores, recorded_at FROM grade_submissions WHERE uploader=? ORDER BY recorded_at DESC, rowid DESC LIMIT 5",
                (uploader,),
            )
        ]

def game_stats(group_id, uploader, question):
    games = [game for game, pattern in GAME_QUERY.items() if pattern.search(question)]
    path = scope_path(group_id, uploader)
    if not path.exists():
        return {}
    titles = defaultdict(lambda: defaultdict(list))
    with closing(connect(path)) as conn:
        for (payload,) in conn.execute("SELECT scores FROM grade_submissions ORDER BY recorded_at, rowid"):
            for score in json.loads(payload):
                game = score.get("game")
                if game and (not games or game in games):
                    key = (score["subject"].casefold(), score["chart"])
                    rows = titles[game].pop(key, [])
                    rows.append(score)
                    titles[game][key] = rows
    result = {}
    for game, charts in titles.items():
        summary = []
        for chart_scores in charts.values():
            latest = chart_scores[-1]
            metrics = {}
            for field in GAME_METRICS[game]:
                values = [item[field] for item in chart_scores if field in item]
                if values:
                    metrics[field] = {
                        "samples": len(values),
                        "best": min(values) if field in ("far", "lost") else max(values),
                        "average": round(mean(values), 4),
                        "last": values[-1],
                        "last_minus_first": round(values[-1] - values[0], 4) if len(values) > 1 else None,
                    }
            order = {
                "phigros": ("score", "accuracy"),
                "arcaea": ("score",),
                "maimai dx": ("achievement", "dx_score"),
            }[game]
            best = max(chart_scores, key=lambda item: tuple(item.get(field, -1) for field in order))
            summary.append({
                "song": latest["subject"], "chart": latest["chart"], "records": len(chart_scores),
                "best_submission": {field: best[field] for field in (*GAME_METRICS[game], "mark") if field in best},
                "metrics": metrics,
                "marks": {mark: sum(item.get("mark") == mark for item in chart_scores)
                          for mark in sorted(GAME_MARKS[game])},
            })
        # Put a named song first, then recent charts; totals account for the full ledger.
        summary.reverse()
        summary.sort(key=lambda row: row["song"].casefold() not in question.casefold())
        result[game] = {
            "records": sum(len(items) for items in charts.values()),
            "chart_count": len(charts),
            "charts": summary[:10],
        }
    return result
