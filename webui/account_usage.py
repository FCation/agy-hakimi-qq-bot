"""Read Antigravity account status and Hakimi's own usage ledger."""

from contextlib import closing
from datetime import date, datetime, time as clock_time, timedelta
import errno
import json
import os
from pathlib import Path
import shlex
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import time
from zoneinfo import ZoneInfo

import bot_env
from token_usage import TOKEN_USAGE_DB_PATH

# Gemini Developer API Standard paid prices in USD per million tokens.
# https://aistudio.google.com/docs/pricing
API_RATES = {
    "gemini-4-hydrogen": (1.50, 0.075, 7.50),
    "gemini-4-neon": (3.00, 0.15, 15.00),
}


def agy_status():
    status = {"email": None, "quota": {}}
    if os.name != "posix":
        return status

    import pty
    import select
    import termios

    with TemporaryDirectory(prefix="hakimi-agy-") as directory:
        snapshot = Path(directory) / "status.json"
        path = shlex.quote(str(snapshot))
        # Use the official status-line JSON; no prompt or OAuth token is needed.
        settings = json.dumps({"statusLine": {
            "type": "command", "command": f"cat > {path}.tmp && mv {path}.tmp {path}",
        }})
        master, slave = pty.openpty()
        try:
            try:
                termios.tcsetwinsize(slave, (40, 160))
                process = subprocess.Popen(
                    [bot_env.resolve_agy_bin(), "--settings", settings],
                    cwd=directory, env=bot_env.build_subprocess_env({"TERM": "xterm-256color"}),
                    stdin=slave, stdout=slave, stderr=slave, start_new_session=True,
                )
            finally:
                os.close(slave)

            deadline = time.monotonic() + 12
            try:
                while time.monotonic() < deadline and process.poll() is None:
                    if select.select([master], [], [], 0.1)[0]:
                        try:
                            os.read(master, 65536)
                        except OSError as exc:
                            if exc.errno != errno.EIO:
                                raise
                            break
                    if not snapshot.exists():
                        continue
                    state = json.loads(snapshot.read_bytes())
                    email = state.get("email")
                    if email:
                        status = {"email": email, "quota": {
                            key: {field: entry[field] for field in
                                  ("remaining_fraction", "remaining_amount", "reset_time", "disabled")
                                  if field in entry}
                            for key, entry in state.get("quota", {}).items()
                        }}
                        if status["quota"]:
                            break
            finally:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        finally:
            os.close(master)
    return status


def qq_interaction_stats(hours):
    end = time.time()
    path = Path(TOKEN_USAGE_DB_PATH).resolve()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        rows = connection.execute(
            """
            SELECT sender_id, COUNT(*) AS total,
                   COUNT(*) FILTER (WHERE reason != 'light_poke') AS wakeups,
                   COUNT(*) FILTER (WHERE reason IN ('mention_reply', 'name_keyword')) AS direct,
                   COUNT(*) FILTER (WHERE reason = 'ambient') AS ambient,
                   COUNT(*) FILTER (WHERE reason = 'dm') AS dm,
                   COUNT(*) FILTER (WHERE reason = 'poke') AS poke,
                   COUNT(*) FILTER (WHERE reason = 'light_poke') AS light_poke
            FROM qq_interaction_events
            WHERE ts > ? AND ts <= ?
            GROUP BY sender_id
            ORDER BY total DESC, sender_id
            """,
            (end - hours * 3600, end),
        )
        return [dict(row) for row in rows]


def hakimi_usage():
    now = int(time.time())
    window_start = now - 24 * 3600
    today = int(datetime.fromtimestamp(now, ZoneInfo("Asia/Shanghai")).replace(
        hour=0, minute=0, second=0, microsecond=0,
    ).timestamp())
    first_day = today - 29 * 86400
    path = Path(TOKEN_USAGE_DB_PATH).resolve()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("BEGIN")
        hourly_rows = {
            row["bucket"]: row
            for row in connection.execute(
                """
                SELECT CAST((? - ts) / 3600 AS INTEGER) AS bucket,
                       COUNT(*) FILTER (WHERE source NOT IN ('memory_extract', 'memory_sleep')) AS chat,
                       COUNT(*) FILTER (WHERE source IN ('memory_extract', 'memory_sleep')) AS memory,
                       COUNT(*) AS total
                FROM token_events
                WHERE ts > ? AND ts <= ?
                GROUP BY bucket
                """,
                (now, window_start, now),
            )
        }
        daily_rows = {
            row["bucket"]: row
            for row in connection.execute(
                """
                SELECT CAST((ts - ?) / 86400 AS INTEGER) AS bucket,
                       COUNT(*) FILTER (WHERE source NOT IN ('memory_extract', 'memory_sleep')) AS chat,
                       COUNT(*) FILTER (WHERE source IN ('memory_extract', 'memory_sleep')) AS memory,
                       COUNT(*) AS total,
                       SUM(total_tokens) AS tokens
                FROM token_events
                WHERE ts >= ? AND ts <= ?
                GROUP BY bucket
                """,
                (first_day, first_day, now),
            )
        }
        wakeups = {
            row["reason"]: {key: row[key] for key in ("last_hour", "last_24h", "today", "last_30_days")}
            for row in connection.execute(
                """
                SELECT reason,
                       COUNT(*) FILTER (WHERE ts > ?) AS last_hour,
                       COUNT(*) FILTER (WHERE ts > ?) AS last_24h,
                       COUNT(*) FILTER (WHERE ts >= ?) AS today,
                       COUNT(*) AS last_30_days
                FROM wakeup_events
                WHERE ts >= ? AND ts <= ?
                GROUP BY reason
                """,
                (now - 3600, window_start, today, first_day, now),
            )
        }
        usage = _model_usage(connection, window_start, now)
    hourly = [
        {
            "start": now - (i + 1) * 3600,
            "end": now - i * 3600,
            **({key: int(hourly_rows[i][key]) for key in ("chat", "memory", "total")}
               if i in hourly_rows else {"chat": 0, "memory": 0, "total": 0}),
        }
        for i in range(24)
    ]
    daily = [
        {
            "start": first_day + i * 86400,
            **({key: daily_rows[i][key] for key in ("chat", "memory", "total", "tokens")}
               if i in daily_rows else {"chat": 0, "memory": 0, "total": 0, "tokens": 0}),
        }
        for i in reversed(range(30))
    ]
    return {"models": usage, "hourly": hourly, "daily": daily, "wakeups": wakeups}


def _model_usage(connection, start, end):
    rows = connection.execute(
        """
        SELECT model, COUNT(*) AS calls, SUM(total_tokens) AS total_tokens,
               COUNT(*) FILTER (WHERE precision = 'exact') AS exact_calls,
               SUM(input_tokens + cached_write_tokens) FILTER (WHERE precision = 'exact') AS uncached_input,
               SUM(cached_read_tokens) FILTER (WHERE precision = 'exact') AS cached_input,
               SUM(output_tokens) FILTER (WHERE precision = 'exact') AS output
        FROM token_events
        WHERE ts >= ? AND ts < ?
        GROUP BY model
        ORDER BY total_tokens DESC, model
        """,
        (start, end),
    ).fetchall()
    usage = []
    for row in rows:
        rates = API_RATES.get(row["model"])
        priced_calls = row["exact_calls"] if rates is not None else 0
        cost = None
        if priced_calls:
            # agy reports uncached and cached inputs separately; output already includes thinking.
            input_rate, cache_rate, output_rate = rates
            cost = (
                row["uncached_input"] * input_rate
                + row["cached_input"] * cache_rate
                + row["output"] * output_rate
            ) / 1_000_000
        usage.append({
            "model": row["model"],
            "calls": row["calls"],
            "total_tokens": row["total_tokens"],
            "api_equivalent_usd": cost,
            "priced_calls": priced_calls,
        })
    return usage


def model_usage_range(start, end):
    try:
        first, last = date.fromisoformat(start), date.fromisoformat(end)
    except ValueError as error:
        raise ValueError("请选择有效的开始和结束日期。") from error
    zone = ZoneInfo("Asia/Shanghai")
    now = datetime.now(zone)
    if first.isoformat() != start or last.isoformat() != end or not first <= last <= now.date():
        raise ValueError("开始日期须早于或等于结束日期，且不能查询未来日期。")
    lower = datetime.combine(first, clock_time.min, zone).timestamp()
    upper = min(datetime.combine(last + timedelta(days=1), clock_time.min, zone), now).timestamp()
    path = Path(TOKEN_USAGE_DB_PATH).resolve()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        return _model_usage(connection, lower, upper)
