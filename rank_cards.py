"""Visual group ranking card generator for Hakimi Bot.

Renders four distinct, 2x supersampled PNG ranking card styles using Pillow +
Noto Sans CJK SC into ``workspace/artifacts/charts/`` from read-only
``chat_history.db`` and ``token_usage.db`` snapshots:
  - ``chat``:  Dreamy violet podium + golden crown + 24h bar chart
  - ``poke``:  Sakura pink soft card + cat-paw banner deco + cat-ear crown
  - ``night``: Starry dark-mode cultivation theme + crescent moon + zoomed 00-05h chart
  - ``media``: Magazine warm-amber gallery + watermarked Top 3 strips + 2-column grid
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import io
import math
import os
from pathlib import Path
import sqlite3
import time
import unicodedata
import urllib.request

from PIL import Image, ImageDraw, ImageFont

import bot_stats
import chat_history
from token_usage import TOKEN_USAGE_DB_PATH

CHINA = timezone(timedelta(hours=8))
PROJECT_DIR = Path(__file__).resolve().parent
CHARTS_DIR = PROJECT_DIR / "workspace" / "artifacts" / "charts"
AVATAR_CACHE_DIR = PROJECT_DIR / "data" / "avatar_cache"
AVATAR_TTL_SECONDS = 24 * 3600
MAX_SAVED_CHARTS = 40

FONT_BOLD_CANDIDATES = (
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "C:/Windows/Fonts/msyhbd.ttc",
    "C:/Windows/Fonts/msyh.ttc",
)
FONT_REG_CANDIDATES = (
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "C:/Windows/Fonts/msyh.ttc",
)

KIND_ALIASES = {
    "chat": "chat",
    "talk": "chat",
    "water": "chat",
    "dragon": "chat",
    "水群": "chat",
    "龙王": "chat",
    "发言": "chat",
    "活跃": "chat",
    "poke": "poke",
    "ear": "poke",
    "戳一戳": "poke",
    "揉耳朵": "poke",
    "揉一揉": "poke",
    "night": "night",
    "owl": "night",
    "夜猫子": "night",
    "熬夜": "night",
    "修仙": "night",
    "media": "media",
    "image": "media",
    "sticker": "media",
    "斗图": "media",
    "表情包": "media",
    "发图": "media",
}

THEMES = {
    "chat": {
        "badge": "HAKIMI RANKING · DRAGON KING",
        "title_suffix": "水群龙王榜",
        "unit": "条",
        "dark": False,
        "bg": (245, 244, 251),
        "card": (255, 255, 255),
        "card_border": (231, 228, 245),
        "banner_top": (104, 70, 214),
        "banner_bot": (152, 104, 240),
        "accent": (124, 77, 255),
        "accent_soft": (238, 233, 255),
        "bar_start": (124, 77, 255),
        "bar_end": (182, 126, 255),
        "ink": (30, 27, 46),
        "ink_sub": (110, 106, 134),
        "track": (237, 235, 247),
    },
    "poke": {
        "badge": "HAKIMI RANKING · EAR RUB",
        "title_suffix": "揉耳朵排行榜",
        "unit": "次",
        "dark": False,
        "bg": (253, 245, 249),
        "card": (255, 255, 255),
        "card_border": (246, 226, 237),
        "banner_top": (222, 84, 152),
        "banner_bot": (166, 102, 234),
        "accent": (219, 86, 152),
        "accent_soft": (253, 235, 244),
        "bar_start": (232, 98, 164),
        "bar_end": (176, 118, 242),
        "ink": (44, 27, 39),
        "ink_sub": (132, 102, 122),
        "track": (248, 234, 242),
    },
    "night": {
        "badge": "HAKIMI RANKING · NIGHT OWL",
        "title_suffix": "夜猫子修仙榜",
        "unit": "条",
        "dark": True,
        "bg": (14, 17, 34),
        "card": (24, 29, 56),
        "card_border": (46, 54, 96),
        "banner_top": (32, 34, 98),
        "banner_bot": (88, 56, 166),
        "accent": (246, 198, 98),
        "accent_soft": (38, 38, 78),
        "bar_start": (132, 102, 255),
        "bar_end": (246, 198, 98),
        "ink": (242, 243, 252),
        "ink_sub": (158, 166, 202),
        "track": (36, 42, 76),
    },
    "media": {
        "badge": "HAKIMI RANKING · MEME GALLERY",
        "title_suffix": "斗图大户榜",
        "unit": "张",
        "dark": False,
        "bg": (251, 248, 242),
        "card": (255, 255, 255),
        "card_border": (242, 231, 216),
        "banner_top": (232, 118, 56),
        "banner_bot": (132, 82, 216),
        "accent": (224, 112, 52),
        "accent_soft": (253, 240, 228),
        "bar_start": (238, 128, 62),
        "bar_end": (152, 98, 234),
        "ink": (39, 31, 27),
        "ink_sub": (128, 114, 104),
        "track": (245, 237, 226),
    },
}

MEDAL_COLORS = {
    1: ((245, 184, 46), (255, 247, 222), "NO.1"),
    2: ((148, 163, 184), (241, 245, 249), "NO.2"),
    3: ((205, 127, 74), (252, 241, 232), "NO.3"),
}

NIGHT_TITLES = {
    1: "渡劫大能",
    2: "化神真君",
    3: "元婴老祖",
}

POKE_TITLES = {
    1: "揉秃担当",
    2: "高频撸猫",
    3: "爱揉星人",
}

FALLBACK_AVATAR_PALETTE = (
    (124, 92, 230),
    (219, 98, 152),
    (68, 154, 226),
    (52, 174, 148),
    (230, 142, 68),
    (158, 104, 224),
)

_FONT_CACHE = {}
_NOTDEF_BYTES_CACHE = {}

_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_DEFAULT_OPENER = urllib.request.build_opener()

_INVISIBLE_CHARS = frozenset(
    "\u200b\u200c\u200d\u200e\u200f\u202a\u202b\u202c\u202d\u202e"
    "\u2060\u2066\u2067\u2068\u2069\ufeff\ufe0e\ufe0f"
)

_EMOJI_FALLBACK_MAP = {
    "🐟": "鱼",
    "🐠": "鱼",
    "🦈": "鲨",
    "🐱": "猫",
    "🐈": "猫",
    "🐶": "狗",
    "🦊": "狐",
    "🐰": "兔",
    "🐻": "熊",
    "🐼": "熊猫",
    "🐧": "企鹅",
    "🦆": "鸭",
    "🦋": "蝶",
    "🌸": "❀",
    "🌺": "✿",
    "🌹": "✿",
    "🍀": "♣",
    "🍁": "枫",
    "⭐": "★",
    "🌟": "★",
    "✨": "✦",
    "🌙": "☾",
    "☀": "☀",
    "🔥": "炎",
    "💧": "水",
    "❄": "❄",
    "⚡": "⚡",
    "❤": "♥",
    "💕": "♥",
    "💖": "♥",
    "💜": "♥",
    "💙": "♥",
    "🖤": "♥",
    "🤍": "♡",
    "🎵": "♪",
    "🎶": "♫",
    "👑": "♛",
    "💎": "◆",
    "🎮": "游",
    "🎉": "★",
    "🍰": "糕",
    "🍓": "莓",
    "🍑": "桃",
    "🍋": "柠",
    "🍉": "瓜",
    "🌙": "☾",
    "👻": "幽",
    "💀": "☠",
}


def _notdef_bytes(font):
    key = id(font)
    if key not in _NOTDEF_BYTES_CACHE:
        try:
            _NOTDEF_BYTES_CACHE[key] = bytes(font.getmask("\u0378"))
        except Exception:
            _NOTDEF_BYTES_CACHE[key] = b""
    return _NOTDEF_BYTES_CACHE[key]


def _glyph_supported(font, ch):
    if ch.isspace():
        return True
    try:
        m = font.getmask(ch)
        if m.size[0] == 0 or m.size[1] == 0:
            return False
        nd = _notdef_bytes(font)
        if nd and bytes(m) == nd:
            return False
        return True
    except Exception:
        return False


def _sanitize_text_for_font(text, font, fallback=""):
    """Strip bidi/control/combining noise and replace unsupported emoji glyphs."""
    raw = str(text or "")
    out = []
    for ch in raw:
        if ch in _INVISIBLE_CHARS:
            continue
        cat = unicodedata.category(ch)
        if cat in ("Cc", "Cf", "Cs", "Co", "Cn", "Mn", "Me"):
            continue
        if _glyph_supported(font, ch):
            out.append(ch)
            continue
        rep = _EMOJI_FALLBACK_MAP.get(ch)
        if rep and all(_glyph_supported(font, c) for c in rep):
            out.append(rep)
    cleaned = "".join(out).strip()
    return cleaned if cleaned else str(fallback or "").strip()


def normalize_kind(raw_kind):
    key = str(raw_kind or "chat").strip().lower()
    return KIND_ALIASES.get(key, "chat")


def _pick_font_path(bold=False):
    for p in (FONT_BOLD_CANDIDATES if bold else FONT_REG_CANDIDATES):
        if os.path.isfile(p):
            return p
    return None


def _font(size, bold=False):
    key = (int(size), bool(bold))
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    path = _pick_font_path(bold=bold)
    if path:
        try:
            # NotoSansCJK*.ttc bundles JP(0), KR(1), SC(2), TC(3), HK(4)
            if path.lower().endswith(".ttc") and "notosanscjk" in path.lower():
                f = ImageFont.truetype(path, int(size), index=2)
            else:
                f = ImageFont.truetype(path, int(size))
        except Exception:
            try:
                f = ImageFont.truetype(path, int(size))
            except Exception:
                f = ImageFont.load_default()
    else:
        f = ImageFont.load_default()
    _FONT_CACHE[key] = f
    return f


def _window_bounds(time_range="today", start_expr="", end_expr=""):
    raw = str(time_range or "today").strip().lower()
    now = int(time.time())
    now_dt = datetime.fromtimestamp(now, CHINA)
    if not start_expr and not end_expr:
        if raw in ("week", "this_week", "本周"):
            monday = (now_dt - timedelta(days=now_dt.weekday())).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            return int(monday.timestamp()), now, "本周"
        if raw in ("month", "this_month", "本月"):
            first = now_dt.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            return int(first.timestamp()), now, "本月"
    start, end, label = bot_stats._window_bounds(
        raw, now_ts=now, start_expr=start_expr, end_expr=end_expr
    )
    short_label = label.replace("（北京时间）", "").strip()
    return start, end, short_label


def _open_ro(path):
    p = Path(path)
    if not p.is_file():
        return None
    conn = sqlite3.connect(p.as_uri() + "?mode=ro", uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=3000")
    return conn


def _lookup_group_names(group_id, user_ids):
    """Resolve display names for QQ user IDs from chat_history.db."""
    names = {}
    if not user_ids:
        return names
    conn = _open_ro(chat_history.HISTORY_DB_PATH)
    if conn is None:
        return names
    chat_key = f"g:{group_id}"
    with closing(conn):
        for uid in user_ids:
            row = conn.execute(
                """
                SELECT sender_name FROM messages
                WHERE chat_key=? AND user_id=? AND sender_name != ''
                ORDER BY id DESC LIMIT 1
                """,
                (chat_key, str(uid)),
            ).fetchone()
            if row and row["sender_name"]:
                names[str(uid)] = str(row["sender_name"]).strip()
    return names


def query_rank_data(group_id, kind="chat", time_range="today", start_expr="", end_expr="", limit=10):
    kind = normalize_kind(kind)
    start, end, range_label = _window_bounds(time_range, start_expr=start_expr, end_expr=end_expr)
    chat_key = f"g:{group_id}"
    hourly = [0] * 24
    items = []
    total_count = 0
    unique_users = 0

    if kind == "poke":
        conn = _open_ro(TOKEN_USAGE_DB_PATH)
        if conn is not None:
            with closing(conn):
                tables = {
                    r[0]
                    for r in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                if "qq_interaction_events" in tables:
                    cols = {
                        r[1]
                        for r in conn.execute(
                            "PRAGMA table_info(qq_interaction_events)"
                        ).fetchall()
                    }
                    where = "ts >= ? AND ts <= ? AND reason IN ('poke', 'light_poke')"
                    params = [start, end]
                    if "group_id" in cols:
                        where += " AND group_id = ?"
                        params.append(str(group_id))
                    rows = conn.execute(
                        f"SELECT sender_id, ts FROM qq_interaction_events WHERE {where}",
                        params,
                    ).fetchall()
                    counts = {}
                    for r in rows:
                        uid = str(r["sender_id"] or "").strip()
                        if not uid:
                            continue
                        counts[uid] = counts.get(uid, 0) + 1
                        h = datetime.fromtimestamp(int(r["ts"]), CHINA).hour
                        hourly[h] += 1
                    total_count = sum(counts.values())
                    unique_users = len(counts)
                    top = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
                    name_map = _lookup_group_names(group_id, [u for u, _ in top])
                    for uid, cnt in top:
                        items.append(
                            {
                                "user_id": uid,
                                "name": name_map.get(uid) or f"QQ {uid[-4:]}",
                                "count": cnt,
                            }
                        )
    else:
        conn = _open_ro(chat_history.HISTORY_DB_PATH)
        if conn is not None:
            with closing(conn):
                extra = ""
                if kind == "media":
                    extra = " AND has_image = 1"
                rows = conn.execute(
                    f"""
                    SELECT user_id, sender_name, ts
                    FROM messages
                    WHERE chat_key = ? AND is_bot = 0 AND ts >= ? AND ts <= ?{extra}
                    ORDER BY id ASC
                    """,
                    (chat_key, start, end),
                ).fetchall()
                counts = {}
                latest_name = {}
                for r in rows:
                    uid = str(r["user_id"] or "").strip()
                    if not uid:
                        continue
                    h = datetime.fromtimestamp(int(r["ts"]), CHINA).hour
                    if kind == "night" and h not in (0, 1, 2, 3, 4, 5):
                        continue
                    hourly[h] += 1
                    counts[uid] = counts.get(uid, 0) + 1
                    sname = str(r["sender_name"] or "").strip()
                    if sname:
                        latest_name[uid] = sname
                total_count = sum(counts.values())
                unique_users = len(counts)
                top = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
                for uid, cnt in top:
                    items.append(
                        {
                            "user_id": uid,
                            "name": latest_name.get(uid) or f"QQ {uid[-4:]}",
                            "count": cnt,
                        }
                    )

    if kind == "night":
        peak_hour = max(range(6), key=lambda h: hourly[h]) if total_count > 0 else 0
    else:
        peak_hour = max(range(24), key=lambda h: hourly[h]) if total_count > 0 else 0
    return {
        "group_id": str(group_id),
        "kind": kind,
        "range_label": range_label,
        "start": start,
        "end": end,
        "total_count": total_count,
        "unique_users": unique_users,
        "peak_hour": peak_hour,
        "hourly": hourly,
        "items": items,
    }


def _fetch_avatar(user_id, size_px, display_name=""):
    """Fetch and circular-crop a QQ avatar with 24h disk cache and dual endpoints."""
    uid = str(user_id or "").strip()
    img = None
    if uid.isdigit():
        AVATAR_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        cache_file = AVATAR_CACHE_DIR / f"{uid}.jpg"
        need_fetch = True
        if cache_file.is_file():
            try:
                if time.time() - cache_file.stat().st_mtime < AVATAR_TTL_SECONDS:
                    img = Image.open(cache_file).convert("RGBA")
                    need_fetch = False
            except Exception:
                img = None
        if need_fetch:
            urls = (
                f"https://q1.qlogo.cn/g?b=qq&nk={uid}&s=100",
                f"https://q.qlogo.cn/headimg_dl?dst_uin={uid}&spec=100",
            )
            # Always try direct connection first so HTTPS_PROXY (e.g. overseas proxy
            # in environment or network.env) never breaks domestic Tencent qlogo TLS.
            for opener in (_DIRECT_OPENER, _DEFAULT_OPENER):
                for url in urls:
                    try:
                        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                        with opener.open(req, timeout=4.0) as resp:
                            raw = resp.read(256 * 1024)
                        if raw and len(raw) >= 128:
                            loaded = Image.open(io.BytesIO(raw)).convert("RGBA")
                            cache_file.write_bytes(raw)
                            img = loaded
                            break
                    except Exception:
                        continue
                if img is not None:
                    break
            if img is None and cache_file.is_file():
                try:
                    img = Image.open(cache_file).convert("RGBA")
                except Exception:
                    img = None

    if img is None:
        digest = hashlib.md5((uid or display_name or "x").encode("utf-8")).digest()
        bg = FALLBACK_AVATAR_PALETTE[digest[0] % len(FALLBACK_AVATAR_PALETTE)]
        img = Image.new("RGBA", (size_px, size_px), bg + (255,))
        d = ImageDraw.Draw(img)
        ch = _sanitize_text_for_font(display_name, _font(int(size_px * 0.48), bold=True), fallback=uid[-1:] or "?")[:1].upper()
        f = _font(int(size_px * 0.48), bold=True)
        bbox = d.textbbox((0, 0), ch, font=f)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        d.text(
            ((size_px - tw) // 2 - bbox[0], (size_px - th) // 2 - bbox[1]),
            ch,
            font=f,
            fill=(255, 255, 255, 255),
        )
    else:
        img = img.resize((size_px, size_px), Image.LANCZOS)

    mask = Image.new("L", (size_px, size_px), 0)
    md = ImageDraw.Draw(mask)
    md.ellipse((0, 0, size_px - 1, size_px - 1), fill=255)
    out = Image.new("RGBA", (size_px, size_px), (0, 0, 0, 0))
    out.paste(img, (0, 0), mask)
    return out


def _draw_linear_gradient(size, c1, c2, vertical=False):
    w, h = size
    grad = Image.new("RGBA", (w, h))
    draw = ImageDraw.Draw(grad)
    steps = h if vertical else w
    if steps <= 1:
        draw.rectangle((0, 0, w, h), fill=c1 + (255,))
        return grad
    for i in range(steps):
        t = i / (steps - 1)
        col = (
            int(c1[0] + (c2[0] - c1[0]) * t),
            int(c1[1] + (c2[1] - c1[1]) * t),
            int(c1[2] + (c2[2] - c1[2]) * t),
            255,
        )
        if vertical:
            draw.line((0, i, w, i), fill=col)
        else:
            draw.line((i, 0, i, h), fill=col)
    return grad


def _paste_rounded_gradient(canvas, box, radius, c1, c2, vertical=False):
    x1, y1, x2, y2 = box
    w, h = max(1, x2 - x1), max(1, y2 - y1)
    grad = _draw_linear_gradient((w, h), c1, c2, vertical=vertical)
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, fill=255)
    canvas.paste(grad, (x1, y1), mask)


def _truncate_text(draw, text, font, max_width, fallback=""):
    s = _sanitize_text_for_font(text, font, fallback=fallback)
    if not s:
        return ""
    if draw.textlength(s, font=font) <= max_width:
        return s
    ell = "…"
    lo, hi = 0, len(s)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if draw.textlength(s[:mid] + ell, font=font) <= max_width:
            lo = mid
        else:
            hi = mid - 1
    return (s[:lo] + ell) if lo > 0 else ell


def _draw_crown(draw, cx, bottom_y, scale=2, color=(245, 184, 46)):
    """Draw a crisp vector golden crown centered at ``(cx, bottom_y)``."""
    w = 24 * scale
    h = 15 * scale
    pts = [
        (cx - w, bottom_y),
        (cx - w - 3 * scale, bottom_y - h + 3 * scale),
        (cx - w * 0.42, bottom_y - h * 0.45),
        (cx, bottom_y - h - 2 * scale),
        (cx + w * 0.42, bottom_y - h * 0.45),
        (cx + w + 3 * scale, bottom_y - h + 3 * scale),
        (cx + w, bottom_y),
    ]
    draw.polygon(pts, fill=color + (255,))
    # Tiny crown jewels
    for jx, jy in (
        (cx - w - 3 * scale, bottom_y - h + 2 * scale),
        (cx, bottom_y - h - 3 * scale),
        (cx + w + 3 * scale, bottom_y - h + 2 * scale),
    ):
        r = 2.5 * scale
        draw.ellipse((jx - r, jy - r, jx + r, jy + r), fill=(255, 240, 178, 255))


def _draw_cat_ears(draw, cx, top_y, av_sz, scale=2, color=(236, 112, 174)):
    """Draw cute vector cat ears perched above a circular avatar."""
    r = av_sz // 2
    # Left ear
    lx = cx - int(r * 0.52)
    ly = top_y + int(r * 0.25)
    l_pts = [
        (lx - 13 * scale, ly + 8 * scale),
        (lx - 6 * scale, ly - 18 * scale),
        (lx + 12 * scale, ly - 4 * scale),
    ]
    l_in = [
        (lx - 8 * scale, ly + 4 * scale),
        (lx - 4 * scale, ly - 10 * scale),
        (lx + 6 * scale, ly - 2 * scale),
    ]
    draw.polygon(l_pts, fill=color + (255,))
    draw.polygon(l_in, fill=(255, 206, 228, 255))
    # Right ear
    rx = cx + int(r * 0.52)
    ry = ly
    r_pts = [
        (rx + 13 * scale, ry + 8 * scale),
        (rx + 6 * scale, ry - 18 * scale),
        (rx - 12 * scale, ry - 4 * scale),
    ]
    r_in = [
        (rx + 8 * scale, ry + 4 * scale),
        (rx + 4 * scale, ry - 10 * scale),
        (rx - 6 * scale, ry - 2 * scale),
    ]
    draw.polygon(r_pts, fill=color + (255,))
    draw.polygon(r_in, fill=(255, 206, 228, 255))


def _draw_banner_decorations(overlay_draw, kind, W, PAD, y, header_h, S):
    """Draw theme-specific translucent vector decorations inside the header banner."""
    if kind == "night":
        # Crescent moon + scattered stars on the right side
        mx = W - PAD - 108 * S
        my = y + 64 * S
        r = 42 * S
        overlay_draw.ellipse((mx - r, my - r, mx + r, my + r), fill=(255, 232, 152, 62))
        # Carve out inner circle with transparent-ish banner match using smaller shadow overlay
        # Instead draw a crisp crescent via polygon approximation
        pts_outer = []
        pts_inner = []
        for deg in range(-65, 245, 8):
            rad = math.radians(deg)
            pts_outer.append((mx + math.cos(rad) * r, my + math.sin(rad) * r))
        for deg in range(235, -55, -8):
            rad = math.radians(deg)
            pts_inner.append((mx + 16 * S + math.cos(rad) * (r * 0.86), my - 8 * S + math.sin(rad) * (r * 0.86)))
        overlay_draw.polygon(pts_outer + pts_inner, fill=(255, 236, 168, 92))
        stars = (
            (W - PAD - 210 * S, y + 36 * S, 4 * S),
            (W - PAD - 172 * S, y + 88 * S, 3 * S),
            (W - PAD - 245 * S, y + 72 * S, 2.5 * S),
            (W - PAD - 52 * S, y + 32 * S, 3 * S),
            (W - PAD - 64 * S, y + 114 * S, 4 * S),
            (W - PAD - 290 * S, y + 44 * S, 2.5 * S),
        )
        for sx, sy, sr in stars:
            overlay_draw.polygon(
                [(sx, sy - sr * 2.2), (sx + sr * 0.7, sy - sr * 0.7), (sx + sr * 2.2, sy),
                 (sx + sr * 0.7, sy + sr * 0.7), (sx, sy + sr * 2.2), (sx - sr * 0.7, sy + sr * 0.7),
                 (sx - sr * 2.2, sy), (sx - sr * 0.7, sy - sr * 0.7)],
                fill=(255, 244, 198, 120),
            )
    elif kind == "poke":
        # Cute translucent cat paw print on right side
        px = W - PAD - 110 * S
        py = y + 86 * S
        overlay_draw.ellipse((px - 34 * S, py - 24 * S, px + 34 * S, py + 28 * S), fill=(255, 255, 255, 34))
        for dx, dy, rx, ry in ((-38, -28, 14, 18), (-14, -44, 14, 19), (14, -44, 14, 19), (38, -28, 14, 18)):
            overlay_draw.ellipse(
                (px + (dx - rx) * S, py + (dy - ry) * S, px + (dx + rx) * S, py + (dy + ry) * S),
                fill=(255, 255, 255, 34),
            )
        overlay_draw.ellipse((W - PAD - 280 * S, y - 50 * S, W - PAD - 120 * S, y + 110 * S), fill=(255, 255, 255, 18))
    elif kind == "media":
        # Stylized tilted photo-frame / gallery rectangles
        overlay_draw.rounded_rectangle(
            (W - PAD - 165 * S, y + 18 * S, W - PAD - 35 * S, y + 124 * S),
            radius=16 * S,
            outline=(255, 255, 255, 58),
            width=4 * S,
        )
        overlay_draw.rounded_rectangle(
            (W - PAD - 220 * S, y + 46 * S, W - PAD - 95 * S, y + 136 * S),
            radius=14 * S,
            fill=(255, 255, 255, 24),
        )
        overlay_draw.ellipse((W - PAD - 196 * S, y + 66 * S, W - PAD - 172 * S, y + 90 * S), fill=(255, 255, 255, 52))
        overlay_draw.polygon(
            [(W - PAD - 210 * S, y + 126 * S), (W - PAD - 164 * S, y + 86 * S), (W - PAD - 126 * S, y + 126 * S)],
            fill=(255, 255, 255, 38),
        )
    else:
        # Classic dreamy bokeh circles
        overlay_draw.ellipse((W - PAD - 220 * S, y - 70 * S, W - PAD + 40 * S, y + 190 * S), fill=(255, 255, 255, 28))
        overlay_draw.ellipse((W - PAD - 320 * S, y + 60 * S, W - PAD - 120 * S, y + 260 * S), fill=(255, 255, 255, 18))


def _cleanup_old_charts():
    if not CHARTS_DIR.is_dir():
        return
    files = sorted(
        (p for p in CHARTS_DIR.glob("rank_*.png") if p.is_file()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for old in files[MAX_SAVED_CHARTS:]:
        try:
            old.unlink()
        except OSError:
            pass


def render_rank_card(data, group_name="", comment=""):
    """Render ranking data into a theme-distinct 2x supersampled PNG."""
    kind = data["kind"]
    theme = THEMES.get(kind, THEMES["chat"])
    items = data["items"]
    total = int(data["total_count"] or 0)
    unit = theme["unit"]
    S = 2

    W = 900 * S
    PAD = 36 * S
    INNER_W = W - PAD * 2

    top3 = items[:3]
    rest = items[3:10]
    has_comment = bool(str(comment or "").strip())
    is_media_layout = (kind == "media")

    # Dynamic height per layout
    header_h = 205 * S
    chart_h = (164 * S) if kind == "night" else (152 * S)
    if not top3:
        top_section_h = 120 * S
    elif is_media_layout:
        # 3 horizontal magazine strips
        top_section_h = len(top3) * 96 * S + max(0, len(top3) - 1) * 14 * S
    else:
        top_section_h = 266 * S

    if not rest:
        list_h = 0
    elif is_media_layout:
        grid_rows = (len(rest) + 1) // 2
        list_h = grid_rows * 86 * S + max(0, grid_rows - 1) * 14 * S + 16 * S
    else:
        row_h = 74 * S
        row_gap = 12 * S
        list_h = len(rest) * row_h + max(0, len(rest) - 1) * row_gap + 20 * S

    comment_h = (78 * S) if has_comment else 0
    footer_h = 56 * S
    H = (
        PAD
        + header_h
        + 22 * S
        + chart_h
        + 22 * S
        + top_section_h
        + (20 * S if rest else 0)
        + list_h
        + (18 * S if has_comment else 0)
        + comment_h
        + footer_h
    )

    canvas = Image.new("RGBA", (W, H), theme["bg"] + (255,))
    draw = ImageDraw.Draw(canvas)

    # Prefetch all needed avatars concurrently
    avatar_map = {}
    if items:
        with ThreadPoolExecutor(max_workers=6) as pool:
            futs = {}
            for idx_it, it in enumerate(items[:10]):
                if is_media_layout:
                    sz = (64 if idx_it < 3 else 48) * S
                else:
                    sz = (84 if idx_it == 0 else (70 if idx_it < 3 else 46)) * S
                futs[pool.submit(_fetch_avatar, it["user_id"], sz, it["name"])] = (it["user_id"], sz)
            for fut, key_av in futs.items():
                try:
                    avatar_map[key_av] = fut.result()
                except Exception:
                    pass

    # 1. Header Banner
    y = PAD
    _paste_rounded_gradient(
        canvas,
        (PAD, y, W - PAD, y + header_h),
        radius=26 * S,
        c1=theme["banner_top"],
        c2=theme["banner_bot"],
        vertical=False,
    )
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    _draw_banner_decorations(od, kind, W, PAD, y, header_h, S)
    banner_mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(banner_mask).rounded_rectangle((PAD, y, W - PAD, y + header_h), radius=26 * S, fill=255)
    clipped_deco = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    clipped_deco.paste(overlay, (0, 0), banner_mask)
    canvas = Image.alpha_composite(canvas, clipped_deco)

    pills_layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    pd = ImageDraw.Draw(pills_layer)
    f_badge = _font(13 * S, bold=True)
    badge_txt = theme["badge"]
    bw = int(pd.textlength(badge_txt, font=f_badge)) + 26 * S
    pd.rounded_rectangle(
        (PAD + 28 * S, y + 24 * S, PAD + 28 * S + bw, y + 50 * S),
        radius=13 * S,
        fill=(255, 255, 255, 48),
    )

    kpis = [
        ("总计", f"{total:,} {unit}"),
        ("上榜/活跃", f"{data['unique_users']} 人"),
        ("峰值时段", f"{data['peak_hour']:02d}:00" if total > 0 else "--:--"),
    ]
    kpi_y = y + 146 * S
    kpi_h = 40 * S
    kpi_w = (INNER_W - 56 * S - 24 * S) // 3
    for idx in range(len(kpis)):
        kx = PAD + 28 * S + idx * (kpi_w + 12 * S)
        pd.rounded_rectangle((kx, kpi_y, kx + kpi_w, kpi_y + kpi_h), radius=12 * S, fill=(255, 255, 255, 42))
    canvas = Image.alpha_composite(canvas, pills_layer)
    draw = ImageDraw.Draw(canvas)

    draw.text((PAD + 41 * S, y + 29 * S), badge_txt, font=f_badge, fill=(255, 255, 255, 245))
    title_str = f"{data['range_label']}{theme['title_suffix']}"
    f_title = _font(34 * S, bold=True)
    draw.text((PAD + 28 * S, y + 60 * S), _truncate_text(draw, title_str, f_title, INNER_W - 56 * S), font=f_title, fill=(255, 255, 255, 255))

    g_label = f"{group_name} ({data['group_id']})" if group_name else f"群 {data['group_id']}"
    sub_str = f"{g_label}  ·  统计区间：{data['range_label']}"
    f_sub = _font(15 * S, bold=False)
    draw.text((PAD + 28 * S, y + 112 * S), _truncate_text(draw, sub_str, f_sub, INNER_W - 56 * S), font=f_sub, fill=(255, 255, 255, 225))

    f_kpi_lbl = _font(13 * S, bold=False)
    f_kpi_val = _font(16 * S, bold=True)
    for idx, (kl, kv) in enumerate(kpis):
        kx = PAD + 28 * S + idx * (kpi_w + 12 * S)
        draw.text((kx + 14 * S, kpi_y + 11 * S), kl, font=f_kpi_lbl, fill=(255, 255, 255, 220))
        vw = draw.textlength(kv, font=f_kpi_val)
        draw.text((kx + kpi_w - 14 * S - vw, kpi_y + 9 * S), kv, font=f_kpi_val, fill=(255, 255, 255, 255))

    y += header_h + 22 * S

    # 2. Activity Bar Chart (Night zooms 00-05h with value labels; others show 24h)
    draw.rounded_rectangle(
        (PAD, y, W - PAD, y + chart_h),
        radius=20 * S,
        fill=theme["card"] + (255,),
        outline=theme["card_border"] + (255,),
        width=1 * S,
    )
    f_sec = _font(16 * S, bold=True)
    f_tiny = _font(12 * S, bold=False)
    f_val_small = _font(12 * S, bold=True)
    chart_title = "修仙深夜时段能量图 (00:00 - 05:59)" if kind == "night" else "24 小时活跃时段分布"
    draw.text((PAD + 24 * S, y + 16 * S), chart_title, font=f_sec, fill=theme["ink"] + (255,))
    peak_txt = f"最高峰 {data['peak_hour']:02d}:00（{data['hourly'][data['peak_hour']]}{unit}）" if total > 0 else "暂无数据"
    pw = draw.textlength(peak_txt, font=f_tiny)
    draw.text((W - PAD - 24 * S - pw, y + 20 * S), peak_txt, font=f_tiny, fill=theme["ink_sub"] + (255,))

    hourly = data["hourly"]
    bar_area_x = PAD + 26 * S
    bar_area_w = INNER_W - 52 * S
    bar_bot = y + chart_h - 32 * S

    if kind == "night":
        bar_top = y + 62 * S
        bar_max_h = max(14 * S, bar_bot - bar_top)
        night_vals = hourly[:6]
        max_h = max(night_vals) if any(night_vals) else 1
        slot_w = bar_area_w / 6.0
        bar_w = int(slot_w * 0.44)
        for h in range(6):
            cx = int(bar_area_x + h * slot_w + (slot_w - bar_w) / 2)
            val = night_vals[h]
            bh = max(6 * S, int((val / max_h) * bar_max_h)) if val > 0 else 6 * S
            is_peak = (h == data["peak_hour"] and val > 0)
            if is_peak:
                _paste_rounded_gradient(
                    canvas, (cx, bar_bot - bh, cx + bar_w, bar_bot), radius=8 * S,
                    c1=(250, 206, 108), c2=(162, 114, 255), vertical=True,
                )
            elif val > 0:
                _paste_rounded_gradient(
                    canvas, (cx, bar_bot - bh, cx + bar_w, bar_bot), radius=8 * S,
                    c1=(138, 110, 255), c2=(76, 66, 158), vertical=True,
                )
            else:
                draw.rounded_rectangle((cx, bar_bot - bh, cx + bar_w, bar_bot), radius=6 * S, fill=theme["track"] + (255,))
            draw = ImageDraw.Draw(canvas)
            v_str = f"{val}"
            vw2 = draw.textlength(v_str, font=f_val_small)
            draw.text((cx + bar_w / 2 - vw2 / 2, bar_bot - bh - 18 * S), v_str, font=f_val_small, fill=(theme["accent"] if is_peak else theme["ink_sub"]) + (255,))
            lbl = f"{h:02d}:00"
            lw = draw.textlength(lbl, font=f_tiny)
            draw.text((cx + bar_w / 2 - lw / 2, bar_bot + 7 * S), lbl, font=f_tiny, fill=theme["ink_sub"] + (255,))
    else:
        bar_top = y + 52 * S
        bar_max_h = max(12 * S, bar_bot - bar_top)
        max_h = max(hourly) if any(hourly) else 1
        slot_w = bar_area_w / 24.0
        bar_w = max(8 * S, int(slot_w * 0.56))
        for h in range(24):
            cx = int(bar_area_x + h * slot_w + (slot_w - bar_w) / 2)
            val = hourly[h]
            bh = max(4 * S, int((val / max_h) * bar_max_h)) if val > 0 else 4 * S
            is_peak = (h == data["peak_hour"] and val > 0)
            if is_peak:
                col = theme["accent"]
            elif val > 0:
                col = (
                    int((theme["bar_start"][0] + theme["bar_end"][0]) / 2),
                    int((theme["bar_start"][1] + theme["bar_end"][1]) / 2),
                    int((theme["bar_start"][2] + theme["bar_end"][2]) / 2),
                )
            else:
                col = theme["track"]
            draw.rounded_rectangle((cx, bar_bot - bh, cx + bar_w, bar_bot), radius=4 * S, fill=col + (255,))
            if h in (0, 6, 12, 18, 23):
                lbl = f"{h:02d}h"
                lw = draw.textlength(lbl, font=f_tiny)
                draw.text((cx + bar_w / 2 - lw / 2, bar_bot + 6 * S), lbl, font=f_tiny, fill=theme["ink_sub"] + (255,))

    y += chart_h + 22 * S

    # 3. Top 3 Section
    if not top3:
        draw.rounded_rectangle(
            (PAD, y, W - PAD, y + top_section_h),
            radius=20 * S,
            fill=theme["card"] + (255,),
            outline=theme["card_border"] + (255,),
            width=1 * S,
        )
        empty_msg = f"{data['range_label']}还没有{theme['title_suffix']}记录，大家快多聊聊呀~"
        f_emp = _font(18 * S, bold=False)
        ew = draw.textlength(empty_msg, font=f_emp)
        draw.text(((W - ew) // 2, y + top_section_h // 2 - 12 * S), empty_msg, font=f_emp, fill=theme["ink_sub"] + (255,))
        y += top_section_h
    elif is_media_layout:
        # Magazine horizontal Top 3 strips with giant watermark rank numbers
        top_count = max(1, items[0]["count"])
        f_wm = _font(64 * S, bold=True)
        f_mtag = _font(12 * S, bold=True)
        f_mname = _font(20 * S, bold=True)
        f_mcnt = _font(24 * S, bold=True)
        f_mpct = _font(13 * S, bold=False)
        strip_h = 96 * S
        strip_gap = 14 * S
        for idx_m, item in enumerate(top3):
            rank_no = idx_m + 1
            medal_col, medal_soft, medal_lbl = MEDAL_COLORS[rank_no]
            sy1 = y + idx_m * (strip_h + strip_gap)
            sy2 = sy1 + strip_h
            draw.rounded_rectangle(
                (PAD, sy1, W - PAD, sy2),
                radius=20 * S,
                fill=theme["card"] + (255,),
                outline=(medal_col if rank_no == 1 else theme["card_border"]) + (255,),
                width=(2 * S if rank_no == 1 else 1 * S),
            )
            # Left accent vertical bar
            draw.rounded_rectangle((PAD + 10 * S, sy1 + 18 * S, PAD + 16 * S, sy2 - 18 * S), radius=3 * S, fill=medal_col + (255,))
            # Giant faint watermark on right
            wm_layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            wmd = ImageDraw.Draw(wm_layer)
            wm_str = f"0{rank_no}"
            wm_w = wmd.textlength(wm_str, font=f_wm)
            wmd.text((W - PAD - 22 * S - wm_w, sy1 + 8 * S), wm_str, font=f_wm, fill=medal_col + (28,))
            canvas = Image.alpha_composite(canvas, wm_layer)
            draw = ImageDraw.Draw(canvas)

            # Avatar
            av_sz = 64 * S
            ax = PAD + 32 * S
            ay = sy1 + (strip_h - av_sz) // 2
            draw.ellipse((ax - 3 * S, ay - 3 * S, ax + av_sz + 3 * S, ay + av_sz + 3 * S), fill=medal_col + (255,))
            av_img = avatar_map.get((item["user_id"], av_sz)) or _fetch_avatar(item["user_id"], av_sz, item["name"])
            canvas.paste(av_img, (ax, ay), av_img)

            # Badge + Name + Progress bar
            tx = ax + av_sz + 20 * S
            right_w = 185 * S
            bar_w = (W - PAD - right_w) - tx
            mw = int(draw.textlength(medal_lbl, font=f_mtag)) + 18 * S
            draw.rounded_rectangle((tx, sy1 + 16 * S, tx + mw, sy1 + 36 * S), radius=10 * S, fill=medal_soft + (255,))
            draw.text((tx + 9 * S, sy1 + 18 * S), medal_lbl, font=f_mtag, fill=medal_col + (255,))

            nm = _truncate_text(draw, item["name"], f_mname, bar_w - mw - 14 * S, fallback=f"QQ {item['user_id'][-4:]}")
            draw.text((tx + mw + 12 * S, sy1 + 12 * S), nm, font=f_mname, fill=theme["ink"] + (255,))

            by1 = sy1 + 58 * S
            by2 = by1 + 14 * S
            draw.rounded_rectangle((tx, by1, tx + bar_w, by2), radius=7 * S, fill=theme["track"] + (255,))
            ratio = max(0.08, min(1.0, item["count"] / top_count))
            _paste_rounded_gradient(
                canvas, (tx, by1, tx + max(20 * S, int(bar_w * ratio)), by2),
                radius=7 * S, c1=theme["bar_start"], c2=theme["bar_end"], vertical=False,
            )
            draw = ImageDraw.Draw(canvas)

            cnt_str = f"{item['count']:,} {unit}"
            cw = draw.textlength(cnt_str, font=f_mcnt)
            draw.text((W - PAD - 28 * S - cw, sy1 + 20 * S), cnt_str, font=f_mcnt, fill=(medal_col if rank_no == 1 else theme["accent"]) + (255,))
            pct = (item["count"] / total * 100.0) if total > 0 else 0.0
            pct_str = f"占全群 {pct:.1f}%"
            pw2 = draw.textlength(pct_str, font=f_mpct)
            draw.text((W - PAD - 28 * S - pw2, sy1 + 56 * S), pct_str, font=f_mpct, fill=theme["ink_sub"] + (255,))

        y += top_section_h
    else:
        # 3-Column Podium (chat / poke / night) with bespoke toppers & titles
        col_gap = 16 * S
        col_w = (INNER_W - col_gap * 2) // 3
        slots = [
            (1, 0, 26 * S),
            (0, 1, 0),
            (2, 2, 36 * S),
        ]
        f_rank_tag = _font(13 * S, bold=True)
        f_pod_name = _font(17 * S, bold=True)
        f_pod_num = _font(26 * S, bold=True)
        f_pod_pct = _font(13 * S, bold=False)

        for item_idx, col_idx, y_off in slots:
            if item_idx >= len(top3):
                continue
            rank_no = item_idx + 1
            item = top3[item_idx]
            medal_col, medal_soft, medal_lbl = MEDAL_COLORS[rank_no]
            if kind == "night" and rank_no in NIGHT_TITLES:
                pill_text = f"{medal_lbl} · {NIGHT_TITLES[rank_no]}"
            elif kind == "poke" and rank_no in POKE_TITLES:
                pill_text = f"{medal_lbl} · {POKE_TITLES[rank_no]}"
            else:
                pill_text = medal_lbl

            cx1 = PAD + col_idx * (col_w + col_gap)
            cy1 = y + y_off
            cx2 = cx1 + col_w
            cy2 = y + top_section_h
            card_fill = (32, 38, 72) if (theme["dark"] and rank_no == 1) else theme["card"]
            outline_col = medal_col if rank_no == 1 else theme["card_border"]
            outline_w = (2 * S) if rank_no == 1 else (1 * S)
            card_rad = (24 * S) if kind == "poke" else (20 * S)
            draw.rounded_rectangle(
                (cx1, cy1, cx2, cy2),
                radius=card_rad,
                fill=card_fill + (255,),
                outline=outline_col + (255,),
                width=outline_w,
            )

            mw = int(draw.textlength(pill_text, font=f_rank_tag)) + 24 * S
            mx = (cx1 + cx2 - mw) // 2
            my = cy1 + 14 * S
            pill_bg = medal_col if rank_no == 1 else (medal_soft if not theme["dark"] else theme["accent_soft"])
            pill_fg = (255, 255, 255) if rank_no == 1 else medal_col
            if kind == "night" and rank_no == 1:
                pill_fg = (28, 22, 10)
            draw.rounded_rectangle((mx, my, mx + mw, my + 24 * S), radius=12 * S, fill=pill_bg + (255,))
            draw.text((mx + 12 * S, my + 3 * S), pill_text, font=f_rank_tag, fill=pill_fg + (255,))

            av_sz = (84 if rank_no == 1 else 70) * S
            ring_pad = 4 * S
            ax = (cx1 + cx2 - av_sz) // 2
            ay = my + (44 if rank_no == 1 else 36) * S

            # Bespoke Top 1 topper above avatar
            if rank_no == 1:
                if kind == "poke":
                    _draw_cat_ears(draw, (cx1 + cx2) // 2, ay, av_sz, scale=S, color=(234, 108, 170))
                else:
                    _draw_crown(draw, (cx1 + cx2) // 2, ay - 6 * S, scale=S, color=medal_col)

            draw.ellipse(
                (ax - ring_pad, ay - ring_pad, ax + av_sz + ring_pad, ay + av_sz + ring_pad),
                fill=medal_col + (255,),
            )
            av_img = avatar_map.get((item["user_id"], av_sz)) or _fetch_avatar(item["user_id"], av_sz, item["name"])
            canvas.paste(av_img, (ax, ay), av_img)

            nm = _truncate_text(draw, item["name"], f_pod_name, col_w - 28 * S, fallback=f"QQ {item['user_id'][-4:]}")
            nw = draw.textlength(nm, font=f_pod_name)
            ny = ay + av_sz + 14 * S
            draw.text(((cx1 + cx2 - nw) // 2, ny), nm, font=f_pod_name, fill=theme["ink"] + (255,))

            cnt_str = f"{item['count']:,} {unit}"
            cw = draw.textlength(cnt_str, font=f_pod_num)
            cnt_y = ny + 26 * S
            draw.text(
                ((cx1 + cx2 - cw) // 2, cnt_y),
                cnt_str,
                font=f_pod_num,
                fill=(medal_col if rank_no == 1 else theme["accent"]) + (255,),
            )

            pct = (item["count"] / total * 100.0) if total > 0 else 0.0
            pct_str = f"占全群 {pct:.1f}%"
            pw2 = draw.textlength(pct_str, font=f_pod_pct)
            draw.text(((cx1 + cx2 - pw2) // 2, cnt_y + 34 * S), pct_str, font=f_pod_pct, fill=theme["ink_sub"] + (255,))

        y += top_section_h

    # 4. Rank 4 - 10 Section
    if rest:
        y += 20 * S
        top_count = max(1, items[0]["count"])
        if is_media_layout:
            # 2-column compact gallery grid for ranks 4-10
            col_gap = 14 * S
            cell_w = (INNER_W - col_gap) // 2
            cell_h = 86 * S
            row_gap = 14 * S
            f_idx = _font(15 * S, bold=True)
            f_rname = _font(15 * S, bold=True)
            f_rcnt = _font(15 * S, bold=True)
            f_rpct = _font(12 * S, bold=False)

            for idx_offset, item in enumerate(rest):
                rank_no = idx_offset + 4
                c_col = idx_offset % 2
                c_row = idx_offset // 2
                gx1 = PAD + c_col * (cell_w + col_gap)
                gy1 = y + c_row * (cell_h + row_gap)
                gx2 = gx1 + cell_w
                gy2 = gy1 + cell_h
                draw.rounded_rectangle(
                    (gx1, gy1, gx2, gy2),
                    radius=16 * S,
                    fill=theme["card"] + (255,),
                    outline=theme["card_border"] + (255,),
                    width=1 * S,
                )
                r_str = f"{rank_no:02d}"
                draw.text((gx1 + 14 * S, gy1 + 32 * S), r_str, font=f_idx, fill=theme["ink_sub"] + (255,))

                av_sz = 48 * S
                ax = gx1 + 42 * S
                ay = gy1 + (cell_h - av_sz) // 2
                av_img = avatar_map.get((item["user_id"], av_sz)) or _fetch_avatar(item["user_id"], av_sz, item["name"])
                canvas.paste(av_img, (ax, ay), av_img)

                tx = ax + av_sz + 14 * S
                cnt_str = f"{item['count']:,}{unit}"
                cw = draw.textlength(cnt_str, font=f_rcnt)
                name_max = (gx2 - 14 * S - cw - 8 * S) - tx
                nm = _truncate_text(draw, item["name"], f_rname, max(40 * S, name_max), fallback=f"QQ {item['user_id'][-4:]}")
                draw.text((tx, gy1 + 18 * S), nm, font=f_rname, fill=theme["ink"] + (255,))
                draw.text((gx2 - 14 * S - cw, gy1 + 18 * S), cnt_str, font=f_rcnt, fill=theme["accent"] + (255,))

                bar_w = (gx2 - 14 * S) - tx
                by1 = gy1 + 52 * S
                by2 = by1 + 9 * S
                draw.rounded_rectangle((tx, by1, tx + bar_w, by2), radius=4 * S, fill=theme["track"] + (255,))
                ratio = max(0.08, min(1.0, item["count"] / top_count))
                _paste_rounded_gradient(
                    canvas, (tx, by1, tx + max(12 * S, int(bar_w * ratio)), by2),
                    radius=4 * S, c1=theme["bar_start"], c2=theme["bar_end"], vertical=False,
                )
                draw = ImageDraw.Draw(canvas)
                pct = (item["count"] / total * 100.0) if total > 0 else 0.0
                p_str = f"{pct:.1f}%"
                pw2 = draw.textlength(p_str, font=f_rpct)
                draw.text((gx2 - 14 * S - pw2, gy1 + 64 * S), p_str, font=f_rpct, fill=theme["ink_sub"] + (255,))

            grid_rows = (len(rest) + 1) // 2
            y += grid_rows * cell_h + max(0, grid_rows - 1) * row_gap + 16 * S
        else:
            row_h = 74 * S
            row_gap = 12 * S
            f_idx = _font(18 * S, bold=True)
            f_rname = _font(17 * S, bold=True)
            f_rcnt = _font(17 * S, bold=True)
            f_rpct = _font(13 * S, bold=False)

            for idx_offset, item in enumerate(rest):
                rank_no = idx_offset + 4
                ry1 = y + idx_offset * (row_h + row_gap)
                ry2 = ry1 + row_h
                draw.rounded_rectangle(
                    (PAD, ry1, W - PAD, ry2),
                    radius=(20 * S if kind == "poke" else 16 * S),
                    fill=theme["card"] + (255,),
                    outline=theme["card_border"] + (255,),
                    width=1 * S,
                )

                r_str = f"{rank_no:02d}"
                rw = draw.textlength(r_str, font=f_idx)
                draw.text((PAD + 28 * S - rw / 2, ry1 + (row_h - 22 * S) // 2), r_str, font=f_idx, fill=theme["ink_sub"] + (255,))

                av_sz = 46 * S
                ax = PAD + 56 * S
                ay = ry1 + (row_h - av_sz) // 2
                av_img = avatar_map.get((item["user_id"], av_sz)) or _fetch_avatar(item["user_id"], av_sz, item["name"])
                canvas.paste(av_img, (ax, ay), av_img)

                text_x = ax + av_sz + 18 * S
                right_col_w = 138 * S
                bar_max_w = (W - PAD - 22 * S - right_col_w) - text_x
                nm = _truncate_text(draw, item["name"], f_rname, bar_max_w, fallback=f"QQ {item['user_id'][-4:]}")
                draw.text((text_x, ry1 + 13 * S), nm, font=f_rname, fill=theme["ink"] + (255,))

                bar_y1 = ry1 + 46 * S
                bar_y2 = bar_y1 + 11 * S
                draw.rounded_rectangle((text_x, bar_y1, text_x + bar_max_w, bar_y2), radius=5 * S, fill=theme["track"] + (255,))
                ratio = max(0.06, min(1.0, item["count"] / top_count))
                fill_w = max(14 * S, int(bar_max_w * ratio))
                _paste_rounded_gradient(
                    canvas,
                    (text_x, bar_y1, text_x + fill_w, bar_y2),
                    radius=5 * S,
                    c1=theme["bar_start"],
                    c2=theme["bar_end"],
                    vertical=False,
                )
                draw = ImageDraw.Draw(canvas)

                cnt_str = f"{item['count']:,} {unit}"
                cw = draw.textlength(cnt_str, font=f_rcnt)
                draw.text((W - PAD - 24 * S - cw, ry1 + 15 * S), cnt_str, font=f_rcnt, fill=theme["ink"] + (255,))

                pct = (item["count"] / total * 100.0) if total > 0 else 0.0
                pct_str = f"{pct:.1f}%"
                pw2 = draw.textlength(pct_str, font=f_rpct)
                draw.text((W - PAD - 24 * S - pw2, ry1 + 43 * S), pct_str, font=f_rpct, fill=theme["ink_sub"] + (255,))

            y += len(rest) * row_h + max(0, len(rest) - 1) * row_gap + 20 * S

    # 5. Optional Hakimi Comment Card
    if has_comment:
        y += 18 * S
        cy1 = y
        cy2 = y + comment_h - 14 * S
        draw.rounded_rectangle(
            (PAD, cy1, W - PAD, cy2),
            radius=16 * S,
            fill=theme["accent_soft"] + (255,),
        )
        f_cmt_lbl = _font(13 * S, bold=True)
        f_cmt = _font(15 * S, bold=False)
        draw.text((PAD + 20 * S, cy1 + 12 * S), "哈基米锐评：", font=f_cmt_lbl, fill=theme["accent"] + (255,))
        cmt_clean = " ".join(str(comment).split())
        cmt_txt = _truncate_text(draw, cmt_clean, f_cmt, INNER_W - 40 * S)
        draw.text((PAD + 20 * S, cy1 + 34 * S), cmt_txt, font=f_cmt, fill=theme["ink"] + (255,))
        y += comment_h

    # 6. Footer
    now_str = datetime.now(CHINA).strftime("%Y-%m-%d %H:%M")
    footer_txt = f"Generated by Hakimi  ·  {now_str}  ·  workspace/artifacts/charts"
    f_foot = _font(12 * S, bold=False)
    fw = draw.textlength(footer_txt, font=f_foot)
    draw.text(((W - fw) // 2, H - 36 * S), footer_txt, font=f_foot, fill=theme["ink_sub"] + (255,))

    final_img = canvas.convert("RGB").resize((W // S, H // S), Image.LANCZOS)
    buf = io.BytesIO()
    final_img.save(buf, format="PNG", optimize=True)
    png_bytes = buf.getvalue()

    CHARTS_DIR.mkdir(parents=True, exist_ok=True)
    fname = f"rank_{data['group_id']}_{data['kind']}_{int(time.time())}.png"
    out_path = CHARTS_DIR / fname
    out_path.write_bytes(png_bytes)
    _cleanup_old_charts()
    return out_path, png_bytes


def generate_group_rank_card(
    group_id,
    kind="chat",
    time_range="today",
    start_expr="",
    end_expr="",
    group_name="",
    comment="",
    limit=10,
):
    data = query_rank_data(
        group_id=group_id,
        kind=kind,
        time_range=time_range,
        start_expr=start_expr,
        end_expr=end_expr,
        limit=limit,
    )
    out_path, png_bytes = render_rank_card(data, group_name=group_name, comment=comment)
    return {
        "path": str(out_path),
        "bytes": png_bytes,
        "data": data,
    }
