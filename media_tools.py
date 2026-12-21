"""Explicit QQ media commands; no model turn is needed."""
from contextlib import closing
import hashlib
import io
import os
from pathlib import Path
import re
import random
import sqlite3
import time
import unicodedata

from PIL import Image, ImageOps

import bot_env
import bot_permissions
import chat_history
import onebot_common
import qq_actions

DB = Path(__file__).resolve().parent / "data" / "stickers.db"
MAX_BYTES = 6 * 1024 * 1024
MAX_GIF_BYTES = 12 * 1024 * 1024
MAX_FRAMES = 160
GIF_PIXEL_BUDGET = 48_000_000
PIXEL_BUDGET = 24_000_000
MAX_STICKERS_PER_CHAT = 100
DEFAULT_AUTO_STEAL_DAILY_LIMIT = 4
LIBRARY_QUOTA = 256 * 1024 * 1024
FORMATS = {"PNG": "image/png", "JPEG": "image/jpeg", "GIF": "image/gif", "WEBP": "image/webp"}
COMMANDS = {
    "/img": ("MEDIA_TRANSFORM_ENABLED", "image_transform"),
}
GLOBAL_COMMANDS = {}
HELP = "/img flip x|y；/img mirror left|right|top|bottom；/img rotate 90|180|270；/img resize 最长边；/img crop x y 宽 高。请附图或引用图片。"
SCHEMA = """CREATE TABLE IF NOT EXISTS stickers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope TEXT NOT NULL,
    name TEXT NOT NULL,
    name_key TEXT NOT NULL,
    format TEXT NOT NULL,
    payload BLOB NOT NULL,
    tags TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    sha256 TEXT NOT NULL DEFAULT '',
    use_count INTEGER NOT NULL DEFAULT 0,
    UNIQUE(scope, name_key)
)"""
VISION_CACHE_SCHEMA = """CREATE TABLE IF NOT EXISTS vision_cache (
    cache_key TEXT PRIMARY KEY,
    kind TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    hit_count INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL DEFAULT 0
)"""
AUTO_STEAL_LOG_SCHEMA = """CREATE TABLE IF NOT EXISTS sticker_auto_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope TEXT NOT NULL,
    day_key TEXT NOT NULL,
    sticker_name TEXT NOT NULL DEFAULT '',
    ts INTEGER NOT NULL DEFAULT 0
)"""


def _connect_rw():
    DB.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB, timeout=5.0)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=3000")
    _ensure_schema(conn)
    return conn


def _connect_ro():
    conn = sqlite3.connect(DB.as_uri() + "?mode=ro", uri=True, timeout=5.0)
    conn.execute("PRAGMA busy_timeout=3000")
    return conn


def _ensure_schema(conn):
    conn.execute(SCHEMA)
    conn.execute(VISION_CACHE_SCHEMA)
    conn.execute(AUTO_STEAL_LOG_SCHEMA)
    existing = {row[1] for row in conn.execute("PRAGMA table_info(stickers)").fetchall()}
    migrations = {
        "tags": "TEXT NOT NULL DEFAULT ''",
        "description": "TEXT NOT NULL DEFAULT ''",
        "sha256": "TEXT NOT NULL DEFAULT ''",
        "use_count": "INTEGER NOT NULL DEFAULT 0",
    }
    for col, ddl in migrations.items():
        if col not in existing:
            conn.execute(f"ALTER TABLE stickers ADD COLUMN {col} {ddl}")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_stickers_sha256 ON stickers(sha256)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_auto_steal_scope_day ON sticker_auto_log(scope, day_key)")


def compute_sha256(data):
    return hashlib.sha256(data).hexdigest() if data else ""


def normalize_tags(raw_tags):
    """Normalize comma/space/hash separated tags into compact `a,b,c` form."""
    text = str(raw_tags or "").strip()
    if not text:
        return ""
    seen = []
    seen_cf = set()
    for part in re.split(r"[,，、;；\s]+", text):
        tag = part.lstrip("#").strip()
        if not tag:
            continue
        cf = tag.casefold()
        if cf in seen_cf:
            continue
        seen_cf.add(cf)
        seen.append(tag)
        if len(seen) >= 8:
            break
    return ",".join(seen)[:80]


def _china_day_key(ts=None):
    t = int(ts if ts is not None else time.time()) + 8 * 3600
    return time.strftime("%Y-%m-%d", time.gmtime(t))


def check_auto_steal_quota(scope, daily_limit=None):
    """Return `(allowed, used_today, limit)` for autonomous sticker collection."""
    if daily_limit is not None:
        limit = int(daily_limit)
    else:
        raw_lim = os.environ.get("MEDIA_AUTO_STEAL_DAILY_LIMIT", "")
        try:
            limit = int(float(str(raw_lim).strip())) if str(raw_lim).strip() else DEFAULT_AUTO_STEAL_DAILY_LIMIT
        except ValueError:
            limit = DEFAULT_AUTO_STEAL_DAILY_LIMIT
    if limit <= 0:
        return False, 0, 0
    if not DB.is_file():
        return True, 0, limit
    day = _china_day_key()
    with closing(_connect_rw()) as conn:
        used = int(
            conn.execute(
                "SELECT COUNT(*) FROM sticker_auto_log WHERE scope=? AND day_key=?",
                (scope, day),
            ).fetchone()[0]
        )
    return used < limit, used, limit


def record_auto_steal(scope, sticker_name=""):
    now = int(time.time())
    day = _china_day_key(now)
    with closing(_connect_rw()) as conn, conn:
        conn.execute(
            "INSERT INTO sticker_auto_log(scope,day_key,sticker_name,ts) VALUES (?,?,?,?)",
            (scope, day, str(sticker_name or "")[:32], now),
        )


def parse_name_and_tags(argument):
    """Parse optional `#tag1,tag2` or `#tag1 #tag2` suffix from sticker save argument."""
    raw = (argument or "").strip()
    tags = ""
    m = re.search(r"\s+#(.+)$", raw)
    if m:
        raw_tags = m.group(1).strip()
        raw = raw[: m.start()].strip()
        parts = [t.lstrip("#").strip() for t in re.split(r"[,，、\s]+", raw_tags)]
        tags = ",".join(t for t in parts if t)[:80]
    return raw, tags


class MediaError(ValueError):
    pass


def allowed(command, ctx, policy):
    flag, capability = COMMANDS[command]
    return bot_env.env_bool(flag, True) and policy(
        capability,
        actor_role="admin" if ctx["is_admin"] else "member",
        group_id=ctx["group_id"],
        is_dm=ctx["is_dm"],
    )["allowed"]


def reply_target(ctx):
    if ctx["is_group"]:
        return "send_group_msg", {"group_id": int(ctx["group_id"])}
    return "send_private_msg", {"user_id": int(ctx["user_id"])}


def send_text(ctx, text, call_api):
    action, target = reply_target(ctx)
    return call_api(action, {**target, "message": [{"type": "text", "data": {"text": text}}]})


def source_bytes(event, ctx, call_api, transform=False):
    url = qq_actions._extract_first_image_url(event)
    segments = event.get("message")
    if not url and isinstance(segments, list):
        reply = next((s["data"]["id"] for s in segments
                      if isinstance(s, dict) and s.get("type") == "reply" and (s.get("data") or {}).get("id") is not None), None)
        if reply is not None:
            ok, quoted, _ = qq_actions._verify_msg_in_chat(
                str(reply), ctx["is_group"], ctx["group_id"], ctx["user_id"], ctx["bot_qq_id"], call_api,
            )
            if not ok:
                raise MediaError("无法读取本会话中引用的消息。")
            url = qq_actions._extract_first_image_url(quoted)
            if url and transform:
                chat_history.exclude_context_message(ctx["chat_key"], reply)
    if not url:
        raise MediaError("请附图，或引用一条能下载原图的图片消息。")
    limit = MAX_GIF_BYTES if transform else MAX_BYTES
    data, _ = onebot_common.download_safe_public_bytes(url, max_bytes=limit, timeout=8.0)
    if not data:
        raise MediaError(f"原图下载失败、已过期或超过 {limit // (1024*1024)} MiB。")
    return data


def open_image(data, transform=False):
    if len(data) > (MAX_GIF_BYTES if transform else MAX_BYTES):
        raise MediaError("图片超过接收上限。")
    image = Image.open(io.BytesIO(data))
    if len(data) > MAX_BYTES and image.format != "GIF":
        image.close()
        raise MediaError("静图超过 6 MiB。")
    if image.format not in FORMATS or max(image.size) > 4096 or image.width * image.height > PIXEL_BUDGET:
        image.close()
        raise MediaError("请使用最长边不超过 4096 像素的 PNG、JPEG、GIF 或 WebP。")
    return image


def name_and_key(argument):
    name = unicodedata.normalize("NFC", argument.strip())
    if not 1 <= len(name) <= 32 or any(unicodedata.category(c).startswith("C") for c in name):
        raise MediaError("请输入 1–32 字的表情名称。")
    return name, name.casefold()


def store_sticker(scope, name, key, format_name, data, tags="", description=""):
    clean_tags = normalize_tags(tags)
    clean_desc = str(description or "").strip()[:120]
    sha = compute_sha256(data)
    with closing(_connect_rw()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        if sha:
            dup = conn.execute(
                "SELECT name FROM stickers WHERE scope=? AND sha256=? LIMIT 1",
                (scope, sha),
            ).fetchone()
            if dup is not None:
                raise MediaError(f"这张表情已经在库里啦，名字叫「{dup[0]}」。")
        if conn.execute("SELECT 1 FROM stickers WHERE scope=? AND name_key=?", (scope, key)).fetchone():
            raise MediaError("已有同名表情，请先删除旧图或另取名称。")
        if conn.execute("SELECT COUNT(*) FROM stickers WHERE scope=?", (scope,)).fetchone()[0] >= MAX_STICKERS_PER_CHAT:
            raise MediaError(f"当前会话的表情库已满（{MAX_STICKERS_PER_CHAT} 张）。")
        total = conn.execute("SELECT COALESCE(SUM(length(payload)),0) FROM stickers").fetchone()[0]
        if total + len(data) > LIBRARY_QUOTA:
            raise MediaError("表情库已满（256 MiB）。")
        conn.execute(
            "INSERT INTO stickers(scope,name,name_key,format,payload,tags,description,sha256,use_count) VALUES (?,?,?,?,?,?,?,?,0)",
            (scope, name, key, format_name, data, clean_tags, clean_desc, sha),
        )
        if sha and (clean_desc or clean_tags or name):
            desc_text = clean_desc or (f"{name}（{clean_tags}）" if clean_tags else name)
            conn.execute(
                """INSERT INTO vision_cache(cache_key,kind,summary,description,hit_count,updated_at)
                   VALUES (?,?,?,?,0,?)
                   ON CONFLICT(cache_key) DO UPDATE SET
                     summary=excluded.summary, description=excluded.description, updated_at=excluded.updated_at""",
                (f"sha:{sha}", "表情包", name, desc_text, int(time.time())),
            )


def read_stickers(scope=None):
    if not DB.is_file():
        return []
    where = " WHERE scope=?" if scope is not None else ""
    params = (scope,) if scope is not None else ()
    with closing(_connect_ro()) as conn:
        conn.row_factory = sqlite3.Row
        cols = {r[1] for r in conn.execute("PRAGMA table_info(stickers)").fetchall()}
        extra_cols = ",tags,description,sha256,use_count" if "tags" in cols else ",'' AS tags,'' AS description,'' AS sha256,0 AS use_count"
        return [dict(row) for row in conn.execute(
            f"SELECT id,scope,name,format,length(payload) AS size{extra_cols} FROM stickers{where} ORDER BY id", params
        )]


def preview_sticker(sticker_id):
    if not DB.is_file():
        return None
    with closing(_connect_ro()) as conn:
        return conn.execute("SELECT format,payload FROM stickers WHERE id=?", (sticker_id,)).fetchone()


def named_sticker(scope, key, delete=False):
    if not DB.is_file():
        raise MediaError("所选表情库没有这个表情。")
    with closing(_connect_rw()) as conn, conn:
        if delete:
            if conn.execute("DELETE FROM stickers WHERE scope=? AND name_key=?", (scope, key)).rowcount:
                return None
        else:
            row = conn.execute("SELECT id, payload FROM stickers WHERE scope=? AND name_key=?", (scope, key)).fetchone()
            if row is not None:
                conn.execute("UPDATE stickers SET use_count = COALESCE(use_count,0) + 1 WHERE id=?", (row[0],))
                return row[1]
    raise MediaError("所选表情库没有这个表情。")


def model_stickers_enabled(actor_role, group_id, is_dm, policy):
    return (
        bot_env.env_bool("MEDIA_STICKERS_ENABLED", True)
        and bot_env.env_bool("MEDIA_MODEL_STICKERS_ENABLED", True)
        and bot_permissions.is_allowed("sticker_library_model", actor_role, group_id, is_dm, policy)
    )


def model_sticker_catalog(chat_key, actor_role, group_id, is_dm, policy, max_items=80):
    """Deterministic, cache-friendly catalog of available stickers for `chat_key` + global."""
    if not model_stickers_enabled(actor_role, group_id, is_dm, policy):
        return []
    result = []
    for scope, flag in (("global", "MEDIA_MODEL_STICKERS_GLOBAL"), (chat_key, "MEDIA_MODEL_STICKERS_CHAT")):
        if not bot_env.env_bool(flag, True):
            continue
        for row in read_stickers(scope):
            result.append(row)
            if len(result) >= max_items:
                return result
    return result


def model_sticker_choices(chat_key, actor_role, group_id, is_dm, policy):
    """Compatibility wrapper returning the deterministic catalog."""
    return model_sticker_catalog(chat_key, actor_role, group_id, is_dm, policy)


def increment_sticker_use(sticker_id):
    if not DB.is_file():
        return
    try:
        with closing(_connect_rw()) as conn, conn:
            conn.execute("UPDATE stickers SET use_count = COALESCE(use_count,0) + 1 WHERE id=?", (int(sticker_id),))
    except Exception:
        pass


def lookup_vision_cache(raw_bytes=None, extra_key=""):
    """Lookup cached description for a sticker/image by SHA256 or external key."""
    if not DB.is_file():
        return None
    sha = compute_sha256(raw_bytes) if raw_bytes else ""
    keys = []
    if sha:
        keys.append(f"sha:{sha}")
    if extra_key:
        keys.append(str(extra_key))
    if not keys and not sha:
        return None
    try:
        with closing(_connect_ro()) as conn:
            conn.row_factory = sqlite3.Row
            cols = {r[1] for r in conn.execute("PRAGMA table_info(stickers)").fetchall()}
            if sha and "sha256" in cols:
                row = conn.execute(
                    "SELECT id, name, tags, description FROM stickers WHERE sha256=? ORDER BY id LIMIT 1",
                    (sha,),
                ).fetchone()
                if row:
                    return {
                        "source": "sticker_library",
                        "name": row["name"] or "",
                        "tags": row["tags"] or "",
                        "description": row["description"] or "",
                    }
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            if "vision_cache" in tables:
                for ck in keys:
                    row = conn.execute(
                        "SELECT kind, summary, description FROM vision_cache WHERE cache_key=?",
                        (ck,),
                    ).fetchone()
                    if row and (row["description"] or row["summary"]):
                        return {
                            "source": "vision_cache",
                            "name": row["summary"] or "",
                            "tags": "",
                            "description": row["description"] or row["summary"] or "",
                        }
    except Exception:
        return None
    return None


def save_vision_cache(cache_key, kind="", summary="", description=""):
    if not cache_key or not (description or summary):
        return
    try:
        with closing(_connect_rw()) as conn, conn:
            conn.execute(
                """INSERT INTO vision_cache(cache_key,kind,summary,description,hit_count,updated_at)
                   VALUES (?,?,?,?,0,?)
                   ON CONFLICT(cache_key) DO UPDATE SET
                     kind=excluded.kind, summary=excluded.summary, description=excluded.description, updated_at=excluded.updated_at""",
                (str(cache_key), str(kind or "")[:32], str(summary or "")[:64], str(description or "")[:160], int(time.time())),
            )
    except Exception:
        pass


def model_sticker_bytes(chat_key, sticker_id):
    if not DB.is_file():
        return None
    with closing(sqlite3.connect(DB.as_uri()+"?mode=ro", uri=True)) as conn:
        row = conn.execute(
            "SELECT payload FROM stickers WHERE id=? AND scope IN (?, 'global')", (sticker_id, chat_key)
        ).fetchone()
        return row[0] if row else None


def find_sticker_by_name(chat_key, name, scope=None):
    """Lookup a sticker by exact name, unique name substring, or unique tag/description match."""
    _, key = name_and_key(name)
    if not DB.is_file():
        raise MediaError("表情库里还没有收藏的表情。")
    scopes = [scope] if scope else [chat_key, "global"]
    with closing(sqlite3.connect(DB.as_uri() + "?mode=ro", uri=True)) as conn:
        for sc in scopes:
            row = conn.execute(
                "SELECT id, scope, name, payload FROM stickers WHERE scope=? AND name_key=?",
                (sc, key),
            ).fetchone()
            if row is not None:
                return {"id": row[0], "scope": row[1], "name": row[2], "payload": row[3]}
        # Fuzzy fallback 1: substring match on name_key
        candidates = []
        tag_candidates = []
        cols = {r[1] for r in conn.execute("PRAGMA table_info(stickers)").fetchall()}
        has_meta = "tags" in cols and "description" in cols
        sel_cols = "id, scope, name, name_key, tags, description" if has_meta else "id, scope, name, name_key, '', ''"
        for sc in scopes:
            for row in conn.execute(
                f"SELECT {sel_cols} FROM stickers WHERE scope=? ORDER BY id",
                (sc,),
            ):
                if key in row[3] or row[3] in key:
                    candidates.append(row)
                elif has_meta:
                    meta_blob = f"{row[4] or ''} {row[5] or ''}".casefold()
                    if key in meta_blob:
                        tag_candidates.append(row)
        hits = candidates or tag_candidates
        if len(hits) == 1:
            hit = hits[0]
            payload = conn.execute("SELECT payload FROM stickers WHERE id=?", (hit[0],)).fetchone()[0]
            return {"id": hit[0], "scope": hit[1], "name": hit[2], "payload": payload}
        if len(hits) > 1:
            names = "、".join(c[2] for c in hits[:5])
            raise MediaError(f"匹配到多个表情（{names}），请说得更具体一点。")
    raise MediaError(f"表情库里没找到「{name.strip()}」。")


def delete_sticker_by_name(chat_key, name, scope=None):
    """Delete a sticker by exact or unique substring match within the target scope."""
    target_scope = scope or chat_key
    _, key = name_and_key(name)
    if not DB.is_file():
        raise MediaError("所选表情库没有这个表情。")
    with closing(sqlite3.connect(DB)) as conn, conn:
        row = conn.execute(
            "SELECT id, name FROM stickers WHERE scope=? AND name_key=?",
            (target_scope, key),
        ).fetchone()
        if row is None:
            matches = [
                r for r in conn.execute(
                    "SELECT id, name, name_key FROM stickers WHERE scope=? ORDER BY id",
                    (target_scope,),
                )
                if key in r[2] or r[2] in key
            ]
            if len(matches) == 1:
                row = (matches[0][0], matches[0][1])
            elif len(matches) > 1:
                names = "、".join(m[1] for m in matches[:5])
                raise MediaError(f"匹配到多个表情（{names}），请指明要删哪一个。")
        if row is None:
            raise MediaError(f"所选表情库里没有「{name.strip()}」。")
        conn.execute("DELETE FROM stickers WHERE id=?", (row[0],))
        return row[1]


def save_sticker_from_msg_id(chat_key, name, msg_id, ctx, call_api, scope=None, tags="", description=""):
    """Save a sticker from a verified message in the current chat (or its replied message)."""
    target_scope = scope or chat_key
    clean_name, key = name_and_key(name)
    ok, event, err = qq_actions._verify_msg_in_chat(
        str(msg_id), ctx["is_group"], ctx["group_id"], ctx["user_id"], ctx["bot_qq_id"], call_api,
    )
    if not ok:
        raise MediaError(err or "无法读取本会话中对应的图片消息。")
    data = source_bytes(event, ctx, call_api)
    format_name = decode_action(verified_format, data)
    store_sticker(target_scope, clean_name, key, format_name, data, tags=tags, description=description)
    return clean_name


def list_sticker_summary(chat_key, max_items=80):
    """Return lightweight metadata (id, name, scope, tags, description) for chat + global stickers."""
    items = []
    for sc in ("global", chat_key):
        for row in read_stickers(sc):
            items.append({
                "id": row["id"],
                "name": row["name"],
                "scope": sc,
                "tags": row.get("tags") or "",
                "description": row.get("description") or "",
            })
            if len(items) >= max_items:
                return items
    return items


_STICKER_CHAT_HINT_RE = re.compile(
    r"表情|斗图|图库|收图|存图|收一下|存一下|存成|收进|删掉|删除|有哪些|有什么|列表",
    re.IGNORECASE,
)


def wants_sticker_catalog(text):
    return bool(text and _STICKER_CHAT_HINT_RE.search(text))


def mirror_half(image, side):
    horizontal = side in ("left", "right")
    length = image.width if horizontal else image.height
    half = length // 2
    if not half:
        return image
    w, h = image.size
    regions = {
        "left": ((0, 0, half, h), (w-half, 0)),
        "right": ((w-half, 0, w, h), (0, 0)),
        "top": ((0, 0, w, half), (0, h-half)),
        "bottom": ((0, h-half, w, h), (0, 0)),
    }
    region, offset = regions[side]
    patch = image.crop(region)
    image.paste(ImageOps.mirror(patch) if horizontal else ImageOps.flip(patch), offset)
    return image


def operation(argument):
    parts = argument.lower().split()
    if len(parts) == 5 and parts[0] == "crop" and all(re.fullmatch(r"[0-9]{1,4}", v) for v in parts[1:]):
        x, y, width, height = map(int, parts[1:])
        def crop(image):
            if not width or not height or x+width > image.width or y+height > image.height:
                raise MediaError("裁剪区域必须在图片内，宽高须大于 0。")
            return image.crop((x,y,x+width,y+height))
        return crop
    if len(parts) != 2:
        raise MediaError(HELP)
    op, value = parts
    if op == "flip" and value in ("x","y"):
        return ImageOps.mirror if value == "x" else ImageOps.flip
    if op == "mirror" and value in ("left","right","top","bottom"):
        return lambda image: mirror_half(image, value)
    if op == "rotate" and value in ("90","180","270"):
        transform = {"90": Image.Transpose.ROTATE_270, "180": Image.Transpose.ROTATE_180, "270": Image.Transpose.ROTATE_90}[value]
        return lambda image: image.transpose(transform)
    if op == "resize" and re.fullmatch(r"[0-9]{1,4}",value) and 1 <= int(value) <= 2048:
        longest = int(value)
        def resize(image):
            scale = longest / max(image.size)
            return image.resize(tuple(max(1, round(side*scale)) for side in image.size), Image.Resampling.LANCZOS)
        return resize
    raise MediaError(HELP)


def gif_frame(rgba):
    # Reserve palette index 255 so white, black and other opaque colors stay opaque.
    frame = rgba.convert("RGB").quantize(colors=255)
    frame.paste(255, mask=rgba.getchannel("A").point(lambda alpha: 255 if alpha < 128 else 0))
    return frame


def transform_image(data, transform):
    out = io.BytesIO()
    with open_image(data,transform=True) as image:
        if image.format != "GIF":
            if getattr(image, "is_animated", False):
                raise MediaError("目前只支持处理 GIF 动图。")
            rgba = ImageOps.exif_transpose(image).convert("RGBA")
            transform(rgba).save(out, format="PNG")
        else:
            frames, delays = [], []
            loop = {"loop": image.info["loop"]} if "loop" in image.info else {}
            output_pixels = 0
            for index in range(MAX_FRAMES+1):
                try:
                    image.seek(index)
                except EOFError:
                    break
                if index == MAX_FRAMES or (index+1)*image.width*image.height > GIF_PIXEL_BUDGET:
                    raise MediaError("GIF 太大或太长，请缩小后重试（上限 160 帧、累计 4800 万像素）。")
                transformed = transform(image.convert("RGBA"))
                output_pixels += transformed.width*transformed.height
                if output_pixels > GIF_PIXEL_BUDGET:
                    raise MediaError("放大后的 GIF 太大，请用更小的尺寸。")
                frames.append(gif_frame(transformed))
                delays.append(image.info.get("duration", 100))
            frames[0].save(out, format="GIF", save_all=True, append_images=frames[1:], duration=delays,
                           transparency=255, disposal=2, optimize=False, **loop)
    result = out.getvalue()
    if len(result) > MAX_BYTES:
        raise MediaError("处理后超过 6 MiB，请缩小图片后重试。")
    return result


def decode_action(action, data):
    try:
        return action(data)
    except (Image.DecompressionBombError, OSError) as error:
        raise MediaError("图片损坏、过大或格式不支持。") from error


def verified_format(data):
    with open_image(data) as image:
        format_name = image.format
        image.verify()
        return format_name


def execute(command, argument, event, ctx, call_api):
    scope = ctx["chat_key"]
    if command in GLOBAL_COMMANDS:
        scope = "global"
        command = GLOBAL_COMMANDS[command]
    if command == "/img":
        transport = call_api

        def call_api(action, payload, timeout=4.0):
            ok, data, error = transport(action, payload, timeout=timeout)
            if ok and action in ("send_group_msg", "send_private_msg") and isinstance(data, dict):
                chat_history.exclude_context_message(scope, data.get("message_id"))
            return ok, data, error

    try:
        if command == "表情列表":
            rows = read_stickers(scope)
            label = "全局" if scope == "global" else "本会话"
            text = f"{label}还没有收藏的表情。" if not rows else f"{label}的表情：\n" + "\n".join(row["name"] for row in rows)
            return send_text(ctx,text,call_api)
        if command == "/img":
            transform = operation(argument)
            data = decode_action(lambda raw: transform_image(raw,transform),source_bytes(event,ctx,call_api,transform=True))
        else:
            parsed_arg = argument
            parsed_tags = ""
            if command == "收表情":
                parsed_arg, parsed_tags = parse_name_and_tags(argument)
            name, key = name_and_key(parsed_arg)
            if command == "收表情":
                data = source_bytes(event,ctx,call_api)
                format_name = decode_action(verified_format,data)
                store_sticker(scope,name,key,format_name,data,tags=parsed_tags)
                tag_note = f"（标签：{parsed_tags}）" if parsed_tags else ""
                return send_text(ctx,f"已收藏：{name}{tag_note}",call_api)
            if command == "删表情":
                named_sticker(scope,key,delete=True)
                return send_text(ctx,f"已删除：{name}",call_api)
            data = named_sticker(scope,key)
        ok, result, _ = qq_actions._send_image_bytes(data, ctx["is_group"],ctx["group_id"],ctx["user_id"],call_api)
        if not ok:
            return send_text(ctx,"QQ 没有接受这张图片。",call_api)
        return ok, result, ""
    except MediaError as error:
        return send_text(ctx,str(error),call_api)


def update_sticker(sticker_id, name=None, tags=None, description=None):
    if not DB.is_file():
        raise MediaError("表情不存在。")
    with closing(_connect_rw()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT id, scope, name, name_key, format, length(payload) AS size, tags, description, sha256, use_count FROM stickers WHERE id=?",
            (sticker_id,),
        ).fetchone()
        if row is None:
            raise MediaError("表情不存在。")
        scope = row[1]
        if name is not None:
            clean_name, key = name_and_key(name)
        else:
            clean_name, key = row[2], row[3]
        conflict = conn.execute(
            "SELECT 1 FROM stickers WHERE scope=? AND name_key=? AND id!=?",
            (scope, key, sticker_id),
        ).fetchone()
        if conflict:
            raise MediaError("同一表情库里已有同名表情。")
        clean_tags = normalize_tags(tags) if tags is not None else (row[6] or "")
        clean_desc = str(description).strip()[:120] if description is not None else (row[7] or "")
        conn.execute(
            "UPDATE stickers SET name=?, name_key=?, tags=?, description=? WHERE id=?",
            (clean_name, key, clean_tags, clean_desc, sticker_id),
        )
        sha = row[8] or ""
        if sha:
            desc_text = clean_desc or (f"{clean_name}（{clean_tags}）" if clean_tags else clean_name)
            conn.execute(
                """INSERT INTO vision_cache(cache_key,kind,summary,description,hit_count,updated_at)
                   VALUES (?,?,?,?,0,?)
                   ON CONFLICT(cache_key) DO UPDATE SET
                     summary=excluded.summary, description=excluded.description, updated_at=excluded.updated_at""",
                (f"sha:{sha}", "表情包", clean_name, desc_text, int(time.time())),
            )
        return {
            "id": row[0],
            "scope": scope,
            "name": clean_name,
            "format": row[4],
            "size": row[5],
            "tags": clean_tags,
            "description": clean_desc,
            "use_count": row[9] or 0,
        }


def rename_sticker(sticker_id, new_name):
    return update_sticker(sticker_id, name=new_name)


def delete_sticker_by_id(sticker_id):
    if not DB.is_file():
        raise MediaError("表情不存在。")
    with closing(_connect_rw()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT name FROM stickers WHERE id=?", (sticker_id,)).fetchone()
        if row is None:
            raise MediaError("表情不存在。")
        conn.execute("DELETE FROM stickers WHERE id=?", (sticker_id,))
        return row[0]
