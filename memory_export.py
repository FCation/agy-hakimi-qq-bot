#!/usr/bin/env python3
"""Export Hakimi's long-term memory to human-readable files.

Purpose
-------
The memory lives in `data/memory.db` (SQLite, with embeddings and an FTS index).
That file cannot be handed to a web chat: it is binary, it is written by the bot
at runtime, and copying it around risks corruption. This exporter produces
read-only, human-readable snapshots instead:

    data/export/hakimi-memory.md     # 按范围/分类分组的可读清单
    data/export/memory-facts.csv     # 逐条事实，适合表格/Sheets
    data/export/memory-profiles.csv  # 人物画像
    data/export/manifest.json        # 导出时间与条数

Safe by construction: opens the database with `mode=ro`, never writes to it,
and only ever emits `status='active'` facts in the readable view.

Usage:
    python3 memory_export.py [--out DIR] [--include-ended]
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import sqlite3
import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent
DEFAULT_DB = PROJECT_DIR / "data" / "memory.db"
DEFAULT_OUT = PROJECT_DIR / "data" / "export"
CST = dt.timezone(dt.timedelta(hours=8))


def connect(db_path: Path) -> sqlite3.Connection:
    if not db_path.is_file():
        raise SystemExit(f"memory db not found: {db_path}")
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def ts_to_text(value: int | float | None) -> str:
    if not value:
        return ""
    try:
        return dt.datetime.fromtimestamp(float(value), CST).strftime("%Y-%m-%d %H:%M")
    except (ValueError, OSError, OverflowError):
        return ""


def scope_label(scope: str, owner_uid: str, group_id: str) -> str:
    if scope.startswith("group") or group_id:
        return f"群 {group_id or '(未标注)'}"
    if owner_uid:
        return f"用户 {owner_uid}"
    return f"范围 {scope or '(未标注)'}"


def fetch_memories(conn: sqlite3.Connection, include_ended: bool) -> list[sqlite3.Row]:
    sql = (
        "SELECT id, scope, owner_uid, group_id, kind, category, fact_key, text, "
        "importance, proof_count, occurred_at, status, superseded_by, "
        "last_mentioned_ts, created_at, updated_at FROM memories"
    )
    if not include_ended:
        sql += " WHERE status = 'active'"
    sql += " ORDER BY group_id, owner_uid, category, importance DESC, updated_at DESC"
    return list(conn.execute(sql))


def fetch_profiles(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return list(
        conn.execute(
            "SELECT profile_key, scope, entity_id, nicknames_json, seen_groups_json, "
            "relationship, summary, msg_count, first_seen_ts, last_seen_ts "
            "FROM profiles ORDER BY msg_count DESC"
        )
    )


def json_list(raw: str) -> list[str]:
    try:
        value = json.loads(raw or "[]")
        return [str(item) for item in value] if isinstance(value, list) else []
    except (json.JSONDecodeError, TypeError):
        return []


def write_markdown(path: Path, rows: list[sqlite3.Row], profiles: list[sqlite3.Row],
                   counts: dict[str, int], stamp: str) -> None:
    lines: list[str] = []
    lines.append("# Hakimi 长期记忆导出")
    lines.append("")
    lines.append(f"- 导出时间：{stamp}（北京时间）")
    lines.append(f"- 记忆条数：{counts['memories_total']}（active {counts['memories_active']}）")
    lines.append(f"- 人物画像：{counts['profiles']}")
    lines.append(f"- 原始消息：{counts['raw_messages']}")
    lines.append("")
    lines.append("> 这是只读快照，用于阅读和讨论；实际生效的记忆以机器人数据库为准。")
    lines.append("")

    current = None
    for row in rows:
        label = scope_label(row["scope"], row["owner_uid"], row["group_id"])
        if label != current:
            current = label
            lines.append("")
            lines.append(f"## {label}")
        lines.append("")
        lines.append(f"### {row['category'] or '其他'}")
        lines.append("")
        meta = [f"重要度 {row['importance']}", f"证据 {row['proof_count']} 次"]
        if row["occurred_at"]:
            meta.append(f"发生于 {row['occurred_at']}")
        if row["status"] != "active":
            meta.append(f"状态 {row['status']}")
        lines.append(f"- （{'; '.join(meta)}）{row['text']}")

    if profiles:
        lines.append("")
        lines.append("## 人物画像")
        for row in profiles:
            nicknames = "/".join(json_list(row["nicknames_json"]))
            groups = "/".join(json_list(row["seen_groups_json"]))
            bits = [f"**{row['entity_id']}**"]
            if nicknames:
                bits.append(f"称呼：{nicknames}")
            if groups:
                bits.append(f"出现于：{groups}")
            bits.append(f"消息 {row['msg_count']} 条")
            if row["relationship"]:
                bits.append(f"关系：{row['relationship']}")
            lines.append("")
            lines.append("- " + "；".join(bits))
            if row["summary"]:
                lines.append(f"  - {row['summary']}")

    lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def write_csv(path: Path, header: list[str], rows: list[list[str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="导出 Hakimi 长期记忆为可读文件")
    parser.add_argument("--db", default=str(DEFAULT_DB))
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--include-ended", action="store_true", help="包含已结束/被取代的事实")
    args = parser.parse_args(argv)

    db_path = Path(args.db)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    conn = connect(db_path)
    try:
        memories = fetch_memories(conn, args.include_ended)
        profiles = fetch_profiles(conn)
        counts = {
            "memories_total": conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0],
            "memories_active": conn.execute(
                "SELECT COUNT(*) FROM memories WHERE status = 'active'").fetchone()[0],
            "profiles": conn.execute("SELECT COUNT(*) FROM profiles").fetchone()[0],
            "raw_messages": conn.execute("SELECT COUNT(*) FROM raw_messages").fetchone()[0],
        }
    finally:
        conn.close()

    stamp = dt.datetime.now(CST).strftime("%Y-%m-%d %H:%M")

    write_markdown(out_dir / "hakimi-memory.md", memories, profiles, counts, stamp)
    write_csv(
        out_dir / "memory-facts.csv",
        ["id", "scope", "group_id", "owner_uid", "category", "kind", "text",
         "importance", "proof_count", "occurred_at", "status", "updated_at"],
        [[row["id"], row["scope"], row["group_id"], row["owner_uid"], row["category"],
          row["kind"], row["text"], str(row["importance"]), str(row["proof_count"]),
          row["occurred_at"], row["status"], ts_to_text(row["updated_at"])] for row in memories],
    )
    write_csv(
        out_dir / "memory-profiles.csv",
        ["entity_id", "scope", "nicknames", "seen_groups", "relationship", "summary",
         "msg_count", "first_seen", "last_seen"],
        [[row["entity_id"], row["scope"], "/".join(json_list(row["nicknames_json"])),
          "/".join(json_list(row["seen_groups_json"])), row["relationship"], row["summary"],
          str(row["msg_count"]), ts_to_text(row["first_seen_ts"]),
          ts_to_text(row["last_seen_ts"])] for row in profiles],
    )

    manifest = {
        "exported_at": stamp,
        "source_db": str(db_path),
        "counts": counts,
        "files": {
            "hakimi-memory.md": (out_dir / "hakimi-memory.md").stat().st_size,
            "memory-facts.csv": (out_dir / "memory-facts.csv").stat().st_size,
            "memory-profiles.csv": (out_dir / "memory-profiles.csv").stat().st_size,
        },
    }
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"exported {len(memories)} memories / {len(profiles)} profiles -> {out_dir}")
    for name, size in manifest["files"].items():
        print(f"  {name}: {size} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
