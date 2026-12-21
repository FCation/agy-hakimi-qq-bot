"""Real-time on-demand statistics query interface for Hakimi Bot.

Reads local SQLite ledgers (token_usage.db, chat_history.db) in read-only mode
and agy_quota.json so the model can answer live questions about pokes, quotas,
API-equivalent pricing, token/call usage, and message counts without guessing.
"""

from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import sqlite3
import time

import agy_quota
import chat_history
import onebot_common
from token_usage import TOKEN_USAGE_DB_PATH
from webui.account_usage import API_RATES

CHINA = timezone(timedelta(hours=8))

VALID_TOPICS = {"all", "overview", "poke", "quota", "usage", "messages", "wakeups", "user"}
VALID_RANGES = {
    "today": "今日（北京时间）",
    "yesterday": "昨日（北京时间）",
    "1h": "最近 1 小时",
    "24h": "最近 24 小时",
    "7d": "最近 7 天",
    "30d": "最近 30 天",
}

_REL_RANGE_RE = re.compile(r"^(\d{1,4})([mhd])$", re.IGNORECASE)
_DT_FORMATS = (
    ("%Y-%m-%d %H:%M:%S", False),
    ("%Y-%m-%dT%H:%M:%S", False),
    ("%Y-%m-%d %H:%M", False),
    ("%Y-%m-%dT%H:%M", False),
    ("%Y-%m-%d", True),
)

_STATS_DIRECTIVE_RE = re.compile(
    r"^\s*\[\[\s*(?:QQ\s*:\s*(?:usage|stats)|STATS)\s*([^\]]*)\]\]\s*$",
    re.IGNORECASE,
)

_WAKEUP_LABELS = (
    ("mention_reply", "@ / 引用"),
    ("name_keyword", "点名 / 关键词"),
    ("ambient", "主动插话"),
    ("poke", "戳一戳"),
    ("dm", "私聊"),
)


def parse_stats_directive(raw_text):
    """Parse a standalone ``[[QQ:usage]]`` or ``[[QQ:stats ...]]`` directive.

    Returns ``{"topic": ..., "range": ...}`` when matched, otherwise ``None``.
    """
    text = str(raw_text or "").strip()
    match = _STATS_DIRECTIVE_RE.match(text)
    if not match:
        return None
    arg_str = (match.group(1) or "").strip()
    args = {}
    if arg_str:
        for m in onebot_common.ARG_TOKEN_RE.finditer(arg_str):
            k = (m.group(1) or "").strip().lower()
            v = m.group(2) if m.group(2) is not None else (m.group(3) if m.group(3) is not None else (m.group(4) or ""))
            if k:
                args[k] = v.strip()
    raw_topic = str(args.get("topic") or args.get("scope") or args.get("type") or "all").strip().lower()
    topic = raw_topic if raw_topic in VALID_TOPICS else "all"
    if topic == "overview":
        topic = "all"
    raw_range = str(args.get("range") or args.get("window") or args.get("period") or "today").strip().lower()
    time_range = raw_range if (raw_range in VALID_RANGES or _REL_RANGE_RE.match(raw_range)) else "today"
    start_expr = str(args.get("start") or args.get("from") or args.get("since") or "").strip()
    end_expr = str(args.get("end") or args.get("to") or args.get("until") or "").strip()
    return {
        "topic": topic,
        "range": time_range,
        "start": start_expr,
        "end": end_expr,
    }


def _parse_china_dt(expr):
    """Parse ``YYYY-MM-DD`` or ``YYYY-MM-DD HH:MM[:SS]`` in Asia/Shanghai."""
    s = str(expr or "").strip()
    if not s:
        return None, False
    for fmt, is_date_only in _DT_FORMATS:
        try:
            dt = datetime.strptime(s, fmt).replace(tzinfo=CHINA)
            return dt, is_date_only
        except ValueError:
            continue
    return None, False


def _window_bounds(time_range, now_ts=None, start_expr="", end_expr=""):
    now = int(now_ts if now_ts is not None else time.time())
    now_dt = datetime.fromtimestamp(now, CHINA)
    today_dt = now_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    today_start = int(today_dt.timestamp())

    if start_expr or end_expr:
        s_dt, s_date_only = _parse_china_dt(start_expr)
        e_dt, e_date_only = _parse_china_dt(end_expr)
        if s_dt is None and e_dt is None:
            return today_start, now, f"{VALID_RANGES['today']}（时间格式未识别，已回退今日）"
        if s_dt is None:
            s_dt = e_dt.replace(hour=0, minute=0, second=0, microsecond=0)
            s_date_only = True
        if e_dt is None:
            if s_date_only and s_dt.date() < now_dt.date():
                e_dt = s_dt + timedelta(days=1) - timedelta(seconds=1)
                e_date_only = True
            else:
                e_dt = now_dt
                e_date_only = False
        elif e_date_only:
            e_dt = min(e_dt + timedelta(days=1) - timedelta(seconds=1), now_dt)
        start_ts = int(s_dt.timestamp())
        end_ts = min(int(e_dt.timestamp()), now)
        if start_ts > end_ts:
            start_ts, end_ts = end_ts, start_ts
        max_span = 365 * 86400
        if end_ts - start_ts > max_span:
            start_ts = end_ts - max_span
        fmt = "%Y-%m-%d" if (s_date_only and e_date_only) else "%Y-%m-%d %H:%M"
        label = (
            f"{datetime.fromtimestamp(start_ts, CHINA).strftime(fmt)}"
            f" 至 {datetime.fromtimestamp(end_ts, CHINA).strftime(fmt)}（北京时间）"
        )
        return start_ts, end_ts, label

    if time_range == "yesterday":
        y_start = int((today_dt - timedelta(days=1)).timestamp())
        return y_start, today_start - 1, VALID_RANGES["yesterday"]
    if time_range == "1h":
        return now - 3600, now, VALID_RANGES["1h"]
    if time_range == "24h":
        return now - 86400, now, VALID_RANGES["24h"]
    if time_range == "7d":
        return int((today_dt - timedelta(days=6)).timestamp()), now, VALID_RANGES["7d"]
    if time_range == "30d":
        return int((today_dt - timedelta(days=29)).timestamp()), now, VALID_RANGES["30d"]

    m = _REL_RANGE_RE.match(str(time_range or ""))
    if m:
        num = max(1, int(m.group(1)))
        unit = m.group(2).lower()
        if unit == "m":
            num = min(num, 1440)
            return now - num * 60, now, f"最近 {num} 分钟"
        if unit == "h":
            num = min(num, 720)
            return now - num * 3600, now, f"最近 {num} 小时"
        if unit == "d":
            num = min(num, 365)
            return int((today_dt - timedelta(days=num - 1)).timestamp()), now, f"最近 {num} 天"

    return today_start, now, VALID_RANGES["today"]


def _open_ro(path):
    p = Path(path).resolve()
    if not p.is_file():
        return None
    conn = sqlite3.connect(p.as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _table_exists(conn, name):
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


def _query_poke_and_user(start, end, sender_id="", is_admin=False):
    conn = _open_ro(TOKEN_USAGE_DB_PATH)
    if conn is None:
        return None
    with closing(conn):
        if not _table_exists(conn, "qq_interaction_events"):
            return None
        row = conn.execute(
            """
            SELECT
                COUNT(*) FILTER (WHERE reason IN ('poke', 'light_poke')) AS poke_total,
                COUNT(*) FILTER (WHERE reason = 'poke') AS poke_model,
                COUNT(*) FILTER (WHERE reason = 'light_poke') AS poke_light,
                COUNT(*) AS interaction_total,
                COUNT(DISTINCT sender_id) AS unique_users
            FROM qq_interaction_events
            WHERE ts >= ? AND ts <= ?
            """,
            (start, end),
        ).fetchone()
        result = {
            "poke_total": int(row["poke_total"] or 0),
            "poke_model": int(row["poke_model"] or 0),
            "poke_light": int(row["poke_light"] or 0),
            "interaction_total": int(row["interaction_total"] or 0),
            "unique_users": int(row["unique_users"] or 0),
            "sender": None,
            "top_pokers": [],
        }
        if sender_id:
            srow = conn.execute(
                """
                SELECT
                    COUNT(*) AS total,
                    COUNT(*) FILTER (WHERE reason IN ('poke', 'light_poke')) AS poke_total,
                    COUNT(*) FILTER (WHERE reason = 'poke') AS poke_model,
                    COUNT(*) FILTER (WHERE reason = 'light_poke') AS poke_light,
                    COUNT(*) FILTER (WHERE reason IN ('mention_reply', 'name_keyword')) AS direct,
                    COUNT(*) FILTER (WHERE reason = 'ambient') AS ambient,
                    COUNT(*) FILTER (WHERE reason = 'dm') AS dm
                FROM qq_interaction_events
                WHERE ts >= ? AND ts <= ? AND sender_id = ?
                """,
                (start, end, str(sender_id)),
            ).fetchone()
            result["sender"] = {k: int(srow[k] or 0) for k in srow.keys()}
        if is_admin:
            top_rows = conn.execute(
                """
                SELECT sender_id, COUNT(*) AS cnt
                FROM qq_interaction_events
                WHERE ts >= ? AND ts <= ? AND reason IN ('poke', 'light_poke')
                GROUP BY sender_id
                ORDER BY cnt DESC, sender_id
                LIMIT 5
                """,
                (start, end),
            ).fetchall()
            result["top_pokers"] = [(r["sender_id"], int(r["cnt"])) for r in top_rows]
        return result


def _query_wakeups(start, end):
    conn = _open_ro(TOKEN_USAGE_DB_PATH)
    if conn is None:
        return None
    with closing(conn):
        if not _table_exists(conn, "wakeup_events"):
            return None
        rows = conn.execute(
            """
            SELECT reason, COUNT(*) AS cnt
            FROM wakeup_events
            WHERE ts >= ? AND ts <= ?
            GROUP BY reason
            """,
            (start, end),
        ).fetchall()
        return {r["reason"]: int(r["cnt"] or 0) for r in rows}


def _query_usage_and_cost(start, end):
    conn = _open_ro(TOKEN_USAGE_DB_PATH)
    if conn is None:
        return None
    with closing(conn):
        if not _table_exists(conn, "token_events"):
            return None
        totals = conn.execute(
            """
            SELECT
                COUNT(*) AS calls,
                COUNT(*) FILTER (WHERE source NOT IN ('memory_extract', 'memory_sleep')) AS chat_calls,
                COUNT(*) FILTER (WHERE source IN ('memory_extract', 'memory_sleep')) AS memory_calls,
                COALESCE(SUM(total_tokens), 0) AS total_tokens,
                COALESCE(SUM(total_tokens) FILTER (WHERE source NOT IN ('memory_extract', 'memory_sleep')), 0) AS chat_tokens,
                COALESCE(SUM(total_tokens) FILTER (WHERE source IN ('memory_extract', 'memory_sleep')), 0) AS memory_tokens,
                COALESCE(SUM(input_tokens + cached_write_tokens), 0) AS uncached_input,
                COALESCE(SUM(cached_read_tokens), 0) AS cached_input,
                COALESCE(SUM(output_tokens), 0) AS output_tokens
            FROM token_events
            WHERE ts >= ? AND ts <= ?
            """,
            (start, end),
        ).fetchone()
        model_rows = conn.execute(
            """
            SELECT model, COUNT(*) AS calls, COALESCE(SUM(total_tokens), 0) AS total_tokens,
                   COUNT(*) FILTER (WHERE precision = 'exact') AS exact_calls,
                   COALESCE(SUM(input_tokens + cached_write_tokens) FILTER (WHERE precision = 'exact'), 0) AS uncached_input,
                   COALESCE(SUM(cached_read_tokens) FILTER (WHERE precision = 'exact'), 0) AS cached_input,
                   COALESCE(SUM(output_tokens) FILTER (WHERE precision = 'exact'), 0) AS output
            FROM token_events
            WHERE ts >= ? AND ts <= ?
            GROUP BY model
            ORDER BY total_tokens DESC, model
            """,
            (start, end),
        ).fetchall()
        models = []
        total_usd = 0.0
        priced_any = False
        for row in model_rows:
            rates = API_RATES.get(row["model"])
            priced_calls = int(row["exact_calls"] or 0) if rates is not None else 0
            cost = None
            if priced_calls:
                input_rate, cache_rate, output_rate = rates
                cost = (
                    row["uncached_input"] * input_rate
                    + row["cached_input"] * cache_rate
                    + row["output"] * output_rate
                ) / 1_000_000
                total_usd += cost
                priced_any = True
            models.append({
                "model": row["model"] or "未记录模型",
                "calls": int(row["calls"] or 0),
                "total_tokens": int(row["total_tokens"] or 0),
                "usd": cost,
                "priced_calls": priced_calls,
            })
        return {
            **{k: int(totals[k] or 0) for k in totals.keys()},
            "models": models,
            "total_usd": total_usd if priced_any else None,
        }


def _query_messages(start, end, chat_key="", sender_id=""):
    conn = _open_ro(chat_history.HISTORY_DB_PATH)
    if conn is None:
        return None
    with closing(conn):
        if not _table_exists(conn, "messages"):
            return None
        all_row = conn.execute(
            """
            SELECT
                COUNT(*) AS total,
                COUNT(*) FILTER (WHERE is_bot = 1) AS bot_sent,
                COUNT(*) FILTER (WHERE is_bot = 0) AS user_sent
            FROM messages
            WHERE ts >= ? AND ts <= ?
            """,
            (start, end),
        ).fetchone()
        result = {
            "all_total": int(all_row["total"] or 0),
            "all_bot_sent": int(all_row["bot_sent"] or 0),
            "all_user_sent": int(all_row["user_sent"] or 0),
            "chat_total": None,
            "chat_bot_sent": None,
            "chat_user_sent": None,
            "sender_sent": None,
        }
        if chat_key:
            crow = conn.execute(
                """
                SELECT
                    COUNT(*) AS total,
                    COUNT(*) FILTER (WHERE is_bot = 1) AS bot_sent,
                    COUNT(*) FILTER (WHERE is_bot = 0) AS user_sent
                FROM messages
                WHERE ts >= ? AND ts <= ? AND chat_key = ?
                """,
                (start, end, chat_key),
            ).fetchone()
            result["chat_total"] = int(crow["total"] or 0)
            result["chat_bot_sent"] = int(crow["bot_sent"] or 0)
            result["chat_user_sent"] = int(crow["user_sent"] or 0)
            if sender_id:
                srow = conn.execute(
                    """
                    SELECT COUNT(*) AS cnt
                    FROM messages
                    WHERE ts >= ? AND ts <= ? AND chat_key = ? AND user_id = ? AND is_bot = 0
                    """,
                    (start, end, chat_key, str(sender_id)),
                ).fetchone()
                result["sender_sent"] = int(srow["cnt"] or 0)
        return result


def build_stats_report(
    topic="all",
    time_range="today",
    chat_key="",
    sender_id="",
    is_group=False,
    is_admin=False,
    now_ts=None,
    start_expr="",
    end_expr="",
):
    """Build a compact, factual plain-text stats snapshot for model consumption."""
    topic = topic if topic in VALID_TOPICS else "all"
    if topic == "overview":
        topic = "all"
    start, end, range_label = _window_bounds(
        time_range, now_ts=now_ts, start_expr=start_expr, end_expr=end_expr,
    )
    now_str = datetime.fromtimestamp(end, CHINA).strftime("%Y-%m-%d %H:%M")

    sections = [f"实时统计快照（统计窗口：{range_label}，截至北京时间 {now_str}）"]

    if topic in ("all", "poke", "user"):
        poke_data = _query_poke_and_user(start, end, sender_id=sender_id, is_admin=is_admin)
        if poke_data is not None:
            if topic in ("all", "poke"):
                line = (
                    f"【被戳与互动】共被戳 {poke_data['poke_total']} 次"
                    f"（戳醒模型 {poke_data['poke_model']} 次，轻回复短句 {poke_data['poke_light']} 次）；"
                    f"总互动 {poke_data['interaction_total']} 次（涉及 {poke_data['unique_users']} 位 QQ 用户）。"
                )
                if is_admin and poke_data["top_pokers"]:
                    top_txt = "、".join(f"{uid}({cnt}次)" for uid, cnt in poke_data["top_pokers"])
                    line += f" 被戳最多：{top_txt}。"
                sections.append(line)
            if poke_data["sender"] is not None:
                s = poke_data["sender"]
                sections.append(
                    f"【当前发言者互动】总互动 {s['total']} 次（戳一戳 {s['poke_total']} 次："
                    f"模型 {s['poke_model']} + 轻回复 {s['poke_light']}；"
                    f"群点名 {s['direct']}、插话 {s['ambient']}、私聊 {s['dm']}）。"
                )

    if topic in ("all", "messages", "user"):
        msg_data = _query_messages(start, end, chat_key=chat_key, sender_id=sender_id)
        if msg_data is not None:
            parts = []
            if msg_data["chat_total"] is not None:
                scope_name = "本群" if is_group else "本私聊"
                parts.append(
                    f"{scope_name}共 {msg_data['chat_total']} 条"
                    f"（哈基米发了 {msg_data['chat_bot_sent']} 条，群友/对方发了 {msg_data['chat_user_sent']} 条"
                    + (f"，当前发言者发了 {msg_data['sender_sent']} 条" if msg_data["sender_sent"] is not None else "")
                    + "）"
                )
            if topic in ("all", "messages"):
                parts.append(
                    f"全站累计归档 {msg_data['all_total']} 条"
                    f"（哈基米共发了 {msg_data['all_bot_sent']} 条）"
                )
            if parts:
                sections.append("【发消息条数】" + "；".join(parts) + "。")

    if topic in ("all", "usage"):
        usage = _query_usage_and_cost(start, end)
        if usage is not None:
            total_in = usage["uncached_input"] + usage["cached_input"]
            cache_rate = (usage["cached_input"] / total_in * 100.0) if total_in > 0 else 0.0
            cost_str = f"${usage['total_usd']:.4f}" if usage["total_usd"] is not None else "未计价"
            lines = [
                f"【模型用量与等效 API 价格】共调用 {usage['calls']:,} 次"
                f"（聊天 {usage['chat_calls']:,}，后台记忆 {usage['memory_calls']:,}）；"
                f"总 Token {usage['total_tokens']:,}（聊天 {usage['chat_tokens']:,}，记忆 {usage['memory_tokens']:,}；"
                f"缓存命中率 {cache_rate:.1f}%）；等效 Gemini Standard API 计费 {cost_str}（折算参考，非实际扣费）。"
            ]
            if usage["models"]:
                m_parts = []
                for m in usage["models"][:5]:
                    m_cost = f"${m['usd']:.4f}" if m["usd"] is not None else "未计价"
                    m_parts.append(f"{m['model']}: {m['calls']:,}次 / {m['total_tokens']:,} tok / {m_cost}")
                lines.append("按模型明细：" + "；".join(m_parts) + "。")
            sections.append("\n".join(lines))

    if topic in ("all", "wakeups"):
        w = _query_wakeups(start, end)
        if w is not None:
            total_w = sum(w.values())
            detail = "、".join(f"{label} {w.get(key, 0)}" for key, label in _WAKEUP_LABELS)
            sections.append(f"【聊天唤醒次数】共 {total_w} 次（{detail}）。")

    if topic in ("all", "quota"):
        q_report = agy_quota.report(agy_quota.read())
        tk = "已开启" if agy_quota.takeover_enabled() else "关闭"
        sections.append(
            f"【官方额度与状态】聊天模型={agy_quota.chat_model() or '默认'}，"
            f"记忆模型={agy_quota.memory_model()}，网页反代接管={tk}。\n{q_report}"
        )

    return "\n".join(sections)
