"""QQ OneBot v11 merged-forward ("聊天记录") parser & bounded recursive fetcher.

Inspired by AstrBot's `quoted_message` extractor:
- Compatible `get_forward_msg` calling convention (`message_id` / `id`, str / int)
- Handles `messages` / `message` / `nodes` / `nodeList`, inline `content`, and JSON-encoded node bodies
- Bounded recursive expansion for nested forward cards with cycle detection
- Fallback summary extraction for `com.tencent.multimsg` JSON cards
- Extracts both indented chat transcript text and embedded image/sticker metadata
- In-memory TTL cache so repeated renders across history/wrapper/guard avoid extra NapCat calls
"""

from __future__ import annotations

import collections
import json
import re
import threading
import time

DEFAULT_MAX_DEPTH = 4
DEFAULT_MAX_FETCH = 8
DEFAULT_MAX_LINES = 36
DEFAULT_MAX_CHARS = 1800
CACHE_TTL_SECS = 300.0
CACHE_MAX_ENTRIES = 200

_CACHE_LOCK = threading.Lock()
_FORWARD_CACHE: "collections.OrderedDict[str, tuple[float, list]]" = collections.OrderedDict()

_MULTIMSG_JSON_HINT_RE = re.compile(r"com\.tencent\.multimsg", re.IGNORECASE)


def _unwrap_nodes(payload):
    """Extract node list from a OneBot `get_forward_msg` response dict."""
    if not isinstance(payload, dict):
        return None
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    for key in ("messages", "message", "nodes", "nodeList"):
        val = data.get(key)
        if isinstance(val, list):
            return val
    return None


def _cache_get(fid: str):
    now = time.monotonic()
    with _CACHE_LOCK:
        item = _FORWARD_CACHE.get(fid)
        if not item:
            return None
        ts, nodes = item
        if now - ts > CACHE_TTL_SECS:
            _FORWARD_CACHE.pop(fid, None)
            return None
        _FORWARD_CACHE.move_to_end(fid)
        return nodes


def _cache_put(fid: str, nodes: list):
    now = time.monotonic()
    with _CACHE_LOCK:
        _FORWARD_CACHE[fid] = (now, nodes)
        _FORWARD_CACHE.move_to_end(fid)
        while len(_FORWARD_CACHE) > CACHE_MAX_ENTRIES:
            _FORWARD_CACHE.popitem(last=False)


def fetch_forward_nodes(forward_id, call_api):
    """Fetch OneBot merged-forward nodes with parameter-shape fallbacks & TTL cache."""
    fid = str(forward_id or "").strip()
    if not fid:
        return []
    cached = _cache_get(fid)
    if cached is not None:
        return cached
    if call_api is None:
        return []

    params_list = [{"message_id": fid}, {"id": fid}]
    if fid.lstrip("-").isdigit():
        int_id = int(fid)
        params_list.extend([{"message_id": int_id}, {"id": int_id}])

    for params in params_list:
        try:
            resp = call_api("get_forward_msg", params)
        except Exception:
            continue
        if isinstance(resp, tuple) and len(resp) >= 2:
            # Handle (ok, data, err) adapters cleanly
            ok, data = resp[0], resp[1]
            if not ok:
                continue
            resp = data
        nodes = _unwrap_nodes(resp)
        if isinstance(nodes, list):
            _cache_put(fid, nodes)
            return nodes
    return []


def extract_multimsg_preview(raw_json: str) -> str:
    """Extract fallback preview lines from a `com.tencent.multimsg` JSON card."""
    if not isinstance(raw_json, str) or not _MULTIMSG_JSON_HINT_RE.search(raw_json):
        return ""
    cleaned_raw = raw_json.replace("&#44;", ",").strip()
    try:
        parsed = json.loads(cleaned_raw)
    except Exception:
        return ""
    if not isinstance(parsed, dict) or parsed.get("app") != "com.tencent.multimsg":
        return ""
    config = parsed.get("config")
    if not isinstance(config, dict) or config.get("forward") != 1:
        return ""
    detail = (parsed.get("meta") or {}).get("detail")
    if not isinstance(detail, dict):
        return ""
    news = detail.get("news")
    if not isinstance(news, list):
        return ""
    lines = []
    for item in news:
        if isinstance(item, dict):
            txt = str(item.get("text") or "").strip()
            if txt:
                lines.append(txt)
    return "\n".join(lines[:12]).strip()


def has_forward_segment(segments) -> bool:
    """True when `segments` contains a merged-forward segment or multimsg JSON card."""
    if isinstance(segments, str):
        return "[CQ:forward," in segments or "com.tencent.multimsg" in segments
    if not isinstance(segments, list):
        return False
    for seg in segments:
        if not isinstance(seg, dict):
            continue
        st = str(seg.get("type") or "").strip().lower()
        if st in ("forward", "forward_msg", "nodes"):
            return True
        if st == "json":
            raw_json = str((seg.get("data") or {}).get("data") or "")
            if _MULTIMSG_JSON_HINT_RE.search(raw_json):
                return True
    return False


def _coerce_node_segments(raw_content):
    if isinstance(raw_content, list):
        return raw_content
    if isinstance(raw_content, str):
        s = raw_content.strip()
        if not s:
            return []
        if s.startswith("["):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, list):
                    return parsed
            except Exception:
                pass
        return [{"type": "text", "data": {"text": s}}]
    return []


def _parse_segments(
    segments,
    *,
    call_api,
    member_map,
    bot_qq_id,
    depth: int,
    max_depth: int,
    budget: list,
    seen_ids: set,
):
    parts = []
    nested_lines = []
    image_items = []

    for seg in segments:
        if not isinstance(seg, dict):
            continue
        stype = str(seg.get("type") or "").strip().lower()
        data = seg.get("data") if isinstance(seg.get("data"), dict) else {}

        if stype in ("text", "plain"):
            parts.append(str(data.get("text") or ""))
        elif stype == "at":
            qq = str(data.get("qq") or "").strip()
            if qq == "all":
                parts.append("@全体成员")
            elif bot_qq_id and qq == str(bot_qq_id):
                parts.append(f"@{member_map.get(qq, '机器人')}(你自己)")
            else:
                name = member_map.get(qq) or str(data.get("name") or "").strip()
                parts.append(f"@{name}({qq})" if name else f"@{qq}")
        elif stype == "reply":
            rid = str(data.get("id") or "").strip()
            if rid:
                parts.append(f"[回复#{rid}] ")
        elif stype == "image":
            url = str(data.get("url") or data.get("file") or "").strip()
            summary = str(data.get("summary") or "").strip()
            is_sticker = data.get("sub_type") == 1 or "表情" in summary
            kind = "表情包" if is_sticker else "图片"
            parts.append(summary if (is_sticker and summary) else f"[{kind}]")
            if url.startswith(("http://", "https://")):
                image_items.append({"url": url, "kind": kind, "summary": summary})
        elif stype == "mface":
            url = str(data.get("url") or "").strip()
            summary = str(data.get("summary") or "").strip()
            parts.append(summary or "[商城表情]")
            if url.startswith(("http://", "https://")):
                image_items.append({"url": url, "kind": "商城表情包", "summary": summary or "[商城表情]"})
        elif stype == "face":
            raw_face = data.get("raw")
            ft = str(raw_face.get("faceText") or "").strip() if isinstance(raw_face, dict) else ""
            parts.append(f"[表情:{ft}]" if ft else "[表情]")
        elif stype == "record":
            parts.append("[语音]")
        elif stype == "video":
            parts.append("[视频]")
        elif stype == "file":
            fname = str(data.get("name") or data.get("file_name") or data.get("file") or "").strip()
            parts.append(f"[文件:{fname}]" if fname else "[文件]")
        elif stype in ("forward", "forward_msg", "nodes"):
            inline_nodes = data.get("content")
            fid = str(data.get("id") or data.get("message_id") or "").strip()
            sub_nodes = []
            if isinstance(inline_nodes, list) and inline_nodes:
                sub_nodes = inline_nodes
            elif fid and fid not in seen_ids and depth < max_depth and budget[0] > 0:
                seen_ids.add(fid)
                budget[0] -= 1
                sub_nodes = fetch_forward_nodes(fid, call_api)
            if sub_nodes and depth < max_depth:
                sub_lines, sub_imgs = _parse_node_list(
                    sub_nodes,
                    call_api=call_api,
                    member_map=member_map,
                    bot_qq_id=bot_qq_id,
                    depth=depth + 1,
                    max_depth=max_depth,
                    budget=budget,
                    seen_ids=seen_ids,
                )
                if sub_lines:
                    parts.append("[嵌套合并转发]")
                    nested_lines.extend(sub_lines)
                    image_items.extend(sub_imgs)
                else:
                    parts.append("[合并转发]")
            else:
                parts.append("[合并转发]")
        elif stype == "json":
            preview = extract_multimsg_preview(str(data.get("data") or ""))
            parts.append(f"[聊天记录卡片: {preview}]" if preview else "[卡片消息]")

    inline_text = re.sub(r"[ \t]+", " ", "".join(parts)).strip()
    return inline_text, nested_lines, image_items


def _parse_node_list(
    nodes,
    *,
    call_api,
    member_map,
    bot_qq_id,
    depth: int,
    max_depth: int,
    budget: list,
    seen_ids: set,
):
    if not isinstance(nodes, list) or depth > max_depth:
        return [], []
    lines = []
    images = []
    indent = "  " * depth
    for node in nodes:
        if not isinstance(node, dict):
            continue
        sender = node.get("sender") if isinstance(node.get("sender"), dict) else {}
        uid = str(sender.get("user_id") or node.get("user_id") or "").strip()
        sender_name = (
            str(sender.get("card") or "").strip()
            or str(sender.get("nickname") or "").strip()
            or str(node.get("nickname") or "").strip()
            or (member_map or {}).get(uid, "")
            or uid
            or "群友"
        )
        raw_content = node.get("message")
        if raw_content is None:
            raw_content = node.get("content")
        segs = _coerce_node_segments(raw_content)
        text, nested_lines, imgs = _parse_segments(
            segs,
            call_api=call_api,
            member_map=member_map or {},
            bot_qq_id=bot_qq_id,
            depth=depth,
            max_depth=max_depth,
            budget=budget,
            seen_ids=seen_ids,
        )
        if text:
            single = re.sub(r"\s*\n+\s*", " / ", text).strip()
            lines.append(f"{indent}{sender_name}: {single}")
        if nested_lines:
            lines.extend(nested_lines)
        if imgs:
            images.extend(imgs)
    return lines, images


def _dedupe_images(items):
    seen = set()
    out = []
    for item in items:
        url = str((item or {}).get("url") or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        out.append(item)
    return out


def expand_forward_segment(
    seg_data: dict,
    call_api=None,
    member_map=None,
    bot_qq_id: str = "",
    *,
    max_depth: int = DEFAULT_MAX_DEPTH,
    max_fetch: int = DEFAULT_MAX_FETCH,
    max_lines: int = DEFAULT_MAX_LINES,
    max_chars: int = DEFAULT_MAX_CHARS,
):
    """Expand one `forward` / `forward_msg` / `nodes` segment into text & images."""
    if not isinstance(seg_data, dict):
        return {"text": "", "image_items": [], "node_count": 0}
    inline_nodes = seg_data.get("content")
    fid = str(seg_data.get("id") or seg_data.get("message_id") or "").strip()
    seen_ids = set()
    budget = [max(0, int(max_fetch))]
    nodes = []
    if isinstance(inline_nodes, list) and inline_nodes:
        nodes = inline_nodes
    elif fid and budget[0] > 0:
        seen_ids.add(fid)
        budget[0] -= 1
        nodes = fetch_forward_nodes(fid, call_api)

    if not nodes:
        return {"text": "", "image_items": [], "node_count": 0}

    lines, imgs = _parse_node_list(
        nodes,
        call_api=call_api,
        member_map=member_map or {},
        bot_qq_id=bot_qq_id,
        depth=1,
        max_depth=max_depth,
        budget=budget,
        seen_ids=seen_ids,
    )
    total = len(lines)
    if not lines:
        return {"text": "", "image_items": _dedupe_images(imgs), "node_count": 0}

    truncated = False
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        truncated = True
    body = "\n".join(lines)
    if len(body) > max_chars:
        body = body[:max_chars].rstrip() + "…"
        truncated = True
    if truncated:
        body += f"\n  …（共 {total} 条转发记录，已截断）"
    return {
        "text": body,
        "image_items": _dedupe_images(imgs),
        "node_count": total,
    }


def extract_forward_images(
    segments,
    call_api=None,
    *,
    max_depth: int = DEFAULT_MAX_DEPTH,
    max_fetch: int = DEFAULT_MAX_FETCH,
):
    """Extract deduplicated image/sticker metadata embedded inside forward segments."""
    if not isinstance(segments, list):
        return []
    collected = []
    for seg in segments:
        if not isinstance(seg, dict):
            continue
        st = str(seg.get("type") or "").strip().lower()
        if st in ("forward", "forward_msg", "nodes"):
            res = expand_forward_segment(
                seg.get("data") or {},
                call_api=call_api,
                max_depth=max_depth,
                max_fetch=max_fetch,
            )
            collected.extend(res["image_items"])
    return _dedupe_images(collected)
