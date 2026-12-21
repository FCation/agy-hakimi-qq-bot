"""Local settings for the installed Hakimi bot."""
import argparse
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import sqlite3
import subprocess
from threading import Lock
import urllib.error
import urllib.parse
import urllib.request

import agy_chat_profile
import agy_chat_search
import agy_quota
import bot_env
import poke_rates
import poke_replies
from file_lock import file_lock
import bot_permissions
import group_chat_rates
import media_tools
import message_filter
from webui import account_usage

ROOT = Path(__file__).resolve().parent.parent
ENV = ROOT / "bot.env"
CONFIG = ROOT / "config.toml"
PERSONA = ROOT / "workspace" / "GEMINI.md"
PAGE = Path(__file__).resolve().parent
SETTINGS_WRITE_LOCK = Lock()

ENV_FIELDS = {
    "media": {
        "MEDIA_STICKERS_ENABLED": True,
        "MEDIA_TRANSFORM_ENABLED": True,
        "MEDIA_MODEL_STICKERS_ENABLED": False,
        "MEDIA_MODEL_STICKER_PERCENT": 20,
        "MEDIA_MODEL_STICKERS_CHAT": True,
        "MEDIA_MODEL_STICKERS_GLOBAL": True,
        "IMAGE_GEN_ENABLED": True,
        "IMAGE_GEN_USER_DAILY_LIMIT": 3,
        "IMAGE_GEN_GROUP_DAILY_LIMIT": 20,
        "IMAGE_GEN_AUTO_DAILY_LIMIT": 2,
        "IMAGE_GEN_AUTO_COOLDOWN_SECS": 1800,
    },
    "scope": {
        "GROUP_WHITELIST_ENABLED": False,
        "GROUP_WHITELIST_IDS": "",
        "DM_WHITELIST_ENABLED": False,
        "DM_WHITELIST_IDS": "",
    },
    "group_chat": {
        **poke_rates.RESPONSE_DEFAULTS,
        "GUARD_AMBIENT_LISTEN": True,
        "BOT_CALL_NAMES": "",
        "BOT_SOFT_CALL_CUES": "",
        "QQ_POKE_WAKEUP": True,
        "QQ_POKE_WAKEUP_COOLDOWN_SECS": 15,
        **poke_rates.DEFAULTS,
        "QQ_POKE_MODEL_PERCENT": 5,
        "QQ_REPLY_POKE_PERCENT": 5,
        **group_chat_rates.DEFAULTS,
    },
    "memory": {
        "CHAT_HISTORY_ENABLED": True,
        "USER_MEMORY_ENABLED": True,
        "MEMORY_GROUP_MEMORY_ENABLED": True,
        "CHAT_HISTORY_RETENTION_DAYS": 30,
    },
    "model": {
        agy_chat_profile.SETTING: agy_chat_profile.DEFAULT,
        agy_chat_search.SETTING: False,
        "AGY_MODEL": "",
        "MEMORY_MODEL": "gemini-4-hydrogen",
        "AGY_THOUGHT_LEVEL": "medium",
        "AGY_LURK_THOUGHT_LEVEL": "low",
        "AGY_TASK_THOUGHT_LEVEL": "xhigh",
    },
    "webproxy": {
        "WEB_TAKEOVER": False,
        "WEB2API_CHAT_MODEL": "gemini-4-hydrogen",
        "WEB2API_MEMORY_MODEL": "gemini-4-hydrogen",
    },
    "context": {
        "GROUP_HISTORY_COUNT": 30,
        "BOT_PROMPT_MODE": "lean",
        "BOT_HISTORY_DELTA": True,
        "BOT_PROMPT_REFRESH_TURNS": 30,
    },
}
EFFORTS = {"low", "medium", "high", "xhigh", "max"}
ENUMS = {
    agy_chat_profile.SETTING: agy_chat_profile.CHOICES,
    "AGY_THOUGHT_LEVEL": EFFORTS,
    "AGY_LURK_THOUGHT_LEVEL": EFFORTS,
    "AGY_TASK_THOUGHT_LEVEL": EFFORTS,
    "BOT_PROMPT_MODE": {"lean", "full"},
}
MODEL_KEYS = {"AGY_MODEL", "MEMORY_MODEL", "WEB2API_CHAT_MODEL", "WEB2API_MEMORY_MODEL"}
SESSION_FIELDS = {
    "[[projects]]": ("agent_session_idle_timeout_mins", "reset_on_idle_mins"),
    "[projects.agent.options]": ("group_session_max_turns", "group_session_max_tokens"),
    "[projects.auto_compress]": (
        "enabled", "max_tokens", "hard_max_tokens", "min_gap_mins", "hard_min_gap_mins",
    ),
}
SECTIONS = (*ENV_FIELDS, "chat_power", "message_filters", "group_rates", "poke_rates", "poke_replies", "session", "persona", "permissions")
MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,159}")
LISTS = {"GROUP_WHITELIST_IDS", "DM_WHITELIST_IDS"}
QQ_ID = re.compile(r"[0-9]{5,15}")
FILES = {
    "/": ("index.html", "text/html"),
    "/settings.js": ("settings.js", "text/javascript"),
    "/avatar.png": ("avatar.png", "image/png"),
    "/favicon.ico": ("avatar.png", "image/png"),
}


def web2api_env():
    """读取网页端反代的地址与凭据；没配置就抛错，页面据此显示提示。"""
    env = bot_env.parse_file(ENV)
    base = (env.get("WEB2API_URL") or "").strip().rstrip("/")
    token = (env.get("WEB2API_ADMIN_TOKEN") or "").strip()
    key = (env.get("WEB2API_KEY") or "").strip()
    if not base or not token:
        raise ValueError("网页端反代未配置：bot.env 缺少 WEB2API_URL / WEB2API_ADMIN_TOKEN。")
    return base, token, key


def web2api_call(path, admin=True, method="GET", payload=None, timeout=20):
    base, token, key = web2api_env()
    headers = {"Content-Type": "application/json"}
    if admin:
        headers["Authorization"] = "Bearer " + token
    elif key:
        headers["Authorization"] = "Bearer " + key
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(base + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise ValueError(f"反代返回 HTTP {exc.code}：{detail}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ValueError(f"连不上网页端反代：{exc}") from exc


KEEPALIVE_STATE = Path(__file__).resolve().parent.parent / "data" / "web2api-keepalive.json"


def keepalive_state():
    """读 cookie 保活脚本写的状态文件（web2api_keepalive.py，systemd user timer 每 20 分钟）。"""
    try:
        data = json.loads(KEEPALIVE_STATE.read_text(encoding="utf-8"))
    except Exception:
        return {"ok": False, "checked_at": 0, "error": "保活未运行", "label": ""}
    if not isinstance(data, dict):
        return {"ok": False, "checked_at": 0, "error": "保活状态损坏", "label": ""}
    return {
        "ok": bool(data.get("ok")),
        "checked_at": int(data.get("checked_at") or 0),
        "error": str(data.get("error") or ""),
        "label": str(data.get("label") or ""),
    }


def takeover_state():
    """网页反代接管的当前状态：开关是否打开、agy 是不是已经没额度了。"""
    try:
        enabled = bool(agy_quota.takeover_enabled())
        paused = bool(agy_quota.paused("gemini"))
    except Exception as exc:  # 额度文件坏了也不该让整页白屏
        return {"enabled": None, "paused": None, "active": None, "error": str(exc)[:120]}
    return {
        "enabled": enabled,
        "paused": paused,
        "active": enabled and paused,
        "blocked": paused and not enabled,
    }


def web2api_status():
    env = bot_env.parse_file(ENV)
    base, _token, _key = web2api_env()
    cookies = web2api_call("/admin/api/cookies")
    usage = web2api_call("/admin/api/usage")
    proxies = web2api_call("/admin/api/proxies")
    try:
        models = [item.get("id") for item in web2api_call("/v1/models", admin=False).get("data", [])]
    except ValueError:
        models = []
    items = usage.get("items") or []
    return {
        "url": base,
        "cookies": cookies.get("total", len(cookies.get("items") or [])),
        "cookies_enabled": cookies.get("enabled", 0),
        "proxies": [{"name": p.get("name"), "fail": p.get("fail_count", 0)} for p in proxies.get("items") or []],
        "slots": [{"name": i.get("name"), "inflight": i.get("inflight", 0),
                   "rpm": i.get("rpm", 0), "rph": i.get("rph", 0),
                   "max_concurrent": i.get("limit_concurrent", 0),
                   "max_rpm": i.get("limit_rpm", 0), "max_rph": i.get("limit_rph", 0)} for i in items],
        "models": models,
        "fallback": str(env.get("WEB_TAKEOVER") or env.get("MEMORY_WEB_FALLBACK") or "")
        .strip().lower() in {"1", "true", "yes", "on"},
        "chat_model": env.get("WEB2API_CHAT_MODEL", ""),
        "memory_model": env.get("WEB2API_MEMORY_MODEL", ""),
        "keepalive": keepalive_state(),
        "takeover": takeover_state(),
    }


def web2api_save_cookie(values):
    cookie = str(values.get("cookie") or "").strip()
    if not cookie:
        raise ValueError("Cookie 不能为空。")
    if len(cookie) > 20000:
        raise ValueError("Cookie 过长，请只粘贴请求头里 cookie: 后面那一行。")
    if "__Secure-1PSID" not in cookie:
        raise ValueError("Cookie 里没有 __Secure-1PSID，多半粘错了。")
    label = str(values.get("label") or "").strip()[:60] or "hakimi"
    authuser = values.get("authuser") or 0
    try:
        authuser = int(authuser)
    except (TypeError, ValueError):
        raise ValueError("账号序号须为整数。") from None
    if not 0 <= authuser <= 9:
        raise ValueError("账号序号要在 0..9 之间（地址栏 /u/N 的 N）。")
    result = web2api_call("/admin/api/cookies", method="POST",
                          payload={"label": label, "cookie": cookie, "authuser": authuser})
    # 立刻跑一轮保活：探活 SNlM0e、轮换 1PSIDTS、真发一句话校验，结果写面板状态
    try:
        subprocess.Popen(
            ["systemctl", "--user", "start", "hakimi-web2api-keepalive.service"],
            env={"XDG_RUNTIME_DIR": "/run/user/1001", "PATH": "/usr/bin:/bin"},
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except Exception:
        pass
    return {"ok": True, "id": result.get("id"), "total": web2api_call("/admin/api/cookies").get("total", 0)}


def web2api_test():
    result = web2api_call("/admin/api/test?prompt=" + urllib.parse.quote("Reply with exactly: OK"), timeout=90)
    return {
        "ok": bool(result.get("ok")),
        "http_code": result.get("http_code"),
        "total_ms": result.get("total_ms"),
        "proxy": result.get("proxy_name") or ("direct" if result.get("use_direct") else ""),
        "text": (result.get("response_text") or "")[:200],
        "raw": "" if result.get("ok") else str(result)[:300],
    }


def encode(value):
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


def read_settings(section):
    if section == "chat_power":
        return message_filter.chat_enabled()
    if section in ENV_FIELDS:
        env = bot_env.parse_file(ENV)
        result = {}
        for key, default in ENV_FIELDS[section].items():
            if type(default) is bool:
                result[key] = bot_env.env_bool(key, default, env)
            elif type(default) in (int, float):
                result[key] = type(default)(env.get(key, default))
            else:
                result[key] = env.get(key, default)
        return result
    if section == "message_filters":
        return message_filter.read_settings()
    if section == "group_rates":
        return {"groups": group_chat_rates.load(), "fields": list(group_chat_rates.DEFAULTS)}
    if section == "poke_rates":
        return poke_rates.load()
    if section == "poke_replies":
        return poke_replies.load()
    if section == "session":
        toml = bot_env.parse_config_toml(CONFIG)
        return {key: toml[header][key] for header, keys in SESSION_FIELDS.items() for key in keys}
    if section == "persona":
        return PERSONA.read_text(encoding="utf-8")
    return bot_permissions.load_policy(force=True)


def validate_fields(values, fields):
    for key, default in fields.items():
        value = values[key]
        valid_types = (int, float) if type(default) is float else (type(default),)
        if type(value) not in valid_types:
            raise ValueError(f"{key} 的值类型不正确。")
        if key in LISTS:
            ids = [part for part in re.split(r"[,，\s]+", value.strip()) if part]
            if any(not QQ_ID.fullmatch(part) for part in ids):
                raise ValueError("QQ 号和群号须为 5–15 位数字。")
            values[key] = ",".join(dict.fromkeys(ids))
        elif type(default) in (int, float):
            if key in ("GROUP_AMBIENT_REPLY_PERCENT", "MEDIA_MODEL_STICKER_PERCENT", "QQ_REPLY_POKE_PERCENT", "QQ_POKE_MODEL_PERCENT") or key in poke_rates.PROBABILITIES:
                upper = 100
            elif type(default) is float or key in ("QQ_POKE_WAKEUP_COOLDOWN_SECS", "IMAGE_GEN_AUTO_COOLDOWN_SECS", poke_rates.GAP, poke_rates.CHAT_GAP):
                upper = 86400
            else:
                upper = 3650
            if not 0 <= value <= upper:
                raise ValueError(f"{key} 须在 0–{upper} 之间。")
            if key == "AMBIENT_WINDOW_SECS" and value == 0:
                raise ValueError("统计窗口须大于 0 秒。")
        elif key in ENUMS and value not in ENUMS[key]:
            raise ValueError(f"{key} 的选项无效。")
        elif key in MODEL_KEYS:
            values[key] = value.strip()
            if values[key] and not MODEL_ID.fullmatch(values[key]):
                raise ValueError("模型 ID 格式无效。")
        elif type(default) is str and ("\r" in value or "\n" in value or len(value) > 400):
            raise ValueError("点名词须为最多 400 字的单行文本。")


def validate_group_gaps(defaults, overrides):
    base = "GUARD_AMBIENT_GAP_SECS"
    maximum = "GUARD_AMBIENT_MAX_GAP_SECS"
    if defaults[maximum] < defaults[base]:
        raise ValueError("全局退避间隔上限不能小于派发间隔。")
    for gid, rates in overrides.items():
        if rates.get(maximum, defaults[maximum]) < rates.get(base, defaults[base]):
            raise ValueError(f"群 {gid} 的退避间隔上限不能小于派发间隔。")


def save_group_rates(groups):
    if not isinstance(groups, dict):
        raise ValueError("群聊覆盖格式不正确。")
    fields = group_chat_rates.DEFAULTS
    for gid, overrides in groups.items():
        if not QQ_ID.fullmatch(gid) or not isinstance(overrides, dict) or overrides.keys() - fields.keys():
            raise ValueError("群号或群聊设置字段不正确。")
        validate_fields(overrides, {key: fields[key] for key in overrides})
    validate_group_gaps(read_settings("group_chat"), groups)
    saved = {gid: rates for gid, rates in groups.items() if rates}
    bot_env.atomic_write_text(group_chat_rates.PATH, json.dumps(saved, indent=2) + "\n", mode=0o600)


def save_poke_rates(accounts):
    fields = poke_rates.OVERRIDE_DEFAULTS
    if not isinstance(accounts, dict):
        raise ValueError("逐 QQ 号互动设置格式不正确。")
    for uid, overrides in accounts.items():
        if not QQ_ID.fullmatch(uid) or not isinstance(overrides, dict) or overrides.keys() - fields.keys():
            raise ValueError("QQ 号或互动设置字段不正确。")
        validate_fields(overrides, {key: fields[key] for key in overrides})
    saved = {uid: overrides for uid, overrides in accounts.items() if overrides}
    bot_env.atomic_write_text(poke_rates.PATH, json.dumps(saved, indent=2) + "\n", mode=0o600)


def save_env(section, values):
    fields = ENV_FIELDS[section]
    if not isinstance(values, dict) or values.keys() != fields.keys():
        raise ValueError("设置字段不正确。")
    validate_fields(values, fields)
    if section == "group_chat":
        validate_group_gaps(values, group_chat_rates.load())
    text = ENV.read_bytes().decode("utf-8")
    newline = "\r\n" if "\r\n" in text else "\n"
    current = read_settings(section)
    for key, value in values.items():
        if value == current[key]:
            continue
        raw = str(int(value)) if type(value) is bool else str(value)
        line = f"{key}={bot_env.format_env_value(raw)}"
        text, count = re.subn(rf"(?m)^{key}=[^\r\n]*", lambda _: line, text)
        if not count:
            text = text.rstrip("\r\n") + newline + line + newline
    bot_env.atomic_write_bytes(ENV, text.encode("utf-8"), mode=0o600)


def save_session(values):
    current = read_settings("session")
    if not isinstance(values, dict) or values.keys() != current.keys():
        raise ValueError("会话设置字段不正确。")
    for key, value in values.items():
        if type(value) is not type(current[key]) or (type(value) is int and value < 0):
            raise ValueError(f"{key} 的值无效。")
    for key, maximum in (("group_session_max_turns", 10000), ("group_session_max_tokens", 2000000)):
        if values[key] > maximum:
            raise ValueError(f"{key} 须在 0–{maximum} 之间。")
    if not 0 < values["max_tokens"] <= values["hard_max_tokens"]:
        raise ValueError("常规压缩阈值须大于 0，且不超过硬阈值。")
    updates = {key: value for key, value in values.items() if value != current[key]}
    if not updates:
        return

    lines = CONFIG.read_bytes().decode("utf-8").splitlines(keepends=True)
    keys = ()
    for i, line in enumerate(lines):
        stripped = line.lstrip()
        if stripped.startswith("["):
            header = stripped.split("#", 1)[0].strip()
            keys = SESSION_FIELDS.get(header, ())
        match = re.match(r"\s*([a-z_]+)\s*=\s*(true|false|[0-9]+)(?=[\s#]|$)", line)
        if match and match[1] in keys and match[1] in updates:
            lines[i] = line[:match.start(2)] + json.dumps(updates.pop(match[1])) + line[match.end(2):]
    if updates:
        raise ValueError("找不到要修改的 TOML 设置。")
    bot_env.atomic_write_bytes(CONFIG, "".join(lines).encode("utf-8"), mode=0o600)


def available_models():
    result = subprocess.run(
        [bot_env.resolve_agy_bin(), "models"], cwd=ROOT, env=bot_env.build_subprocess_env(),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", timeout=15,
    )
    if result.returncode:
        raise ValueError("agy 无法列出模型。请检查 Antigravity 登录，或手动填入模型 ID。")
    grouped = {}
    for line in result.stdout.splitlines():
        model, sep, label = line.partition("\t")
        if sep and MODEL_ID.fullmatch(model):
            base, _, suffix = model.rpartition("-")
            grouped.setdefault(base if suffix in EFFORTS else model, []).append((model, label))
    if not grouped:
        raise ValueError("agy 未返回模型列表。")
    models = []
    for base, variants in grouped.items():
        model, label = variants[0]
        if len(variants) > 1:
            label = label.rsplit(" (", 1)[0]
            model = base
        models.append({"id": model, "label": label})
    return models


def save_settings(section, values):
    if section == "chat_power":
        message_filter.set_chat_enabled(values)
    elif section in ENV_FIELDS:
        save_env(section, values)
    elif section == "message_filters":
        message_filter.save_settings(values)
    elif section == "group_rates":
        save_group_rates(values)
    elif section == "poke_rates":
        save_poke_rates(values)
    elif section == "poke_replies":
        poke_replies.save(values)
    elif section == "session":
        save_session(values)
    elif section == "persona":
        if not isinstance(values, str) or not values.strip():
            raise ValueError("请填写人设。")
        bot_env.atomic_write_text(PERSONA, values, mode=0o600)
    else:
        current = read_settings("permissions")
        if not isinstance(values, dict) or values.keys() != {"global", "groups"}:
            raise ValueError("权限设置不正确。")
        candidate = {**current, **values}
        effective = bot_permissions.normalize_policy(candidate)
        if any(effective[key] != values[key] for key in ("global", "groups")):
            raise ValueError("权限设置含有无效的群号、角色或操作。")
        bot_permissions.save_policy(effective)


def rewrite_agy(body, content_type):
    if not any(k in content_type for k in ("html", "javascript")):
        return body
    return body.replace(b"'/api/", b"'/agy/api/").replace(b'"/api/', b'"/agy/api/')


AGY_PANEL = "http://127.0.0.1:18796"


def revision(value):
    return hashlib.sha256(encode(value)).hexdigest()


class SettingsHandler(BaseHTTPRequestHandler):
    def reply(self, code, body, content_type="application/json", settings_revision=None):
        self.send_response(code)
        header_ct = content_type if content_type.startswith("image/") else f"{content_type}; charset=utf-8"
        self.send_header("Content-Type", header_ct)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                         "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        if settings_revision is not None:
            self.send_header("X-Hakimi-Revision", settings_revision)
        self.end_headers()
        self.wfile.write(body)

    def _agy_send(self, code, body, content_type):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def proxy_agy(self):
        """把 /agy/* 反代给本机 agy 面板（127.0.0.1:18796）。

        面板只监听回环，这里转一手，公网面板也能切订阅。面板页面里的 /api/ 绝对
        前缀改写成 /agy/api/；令牌由面板自己注入页面，webui 不读也不转发它。
        """
        parsed = urllib.parse.urlparse(self.path)
        rest = parsed.path[len("/agy"):] or "/"
        query = parsed.query
        if rest == "/" and "embed=1" not in query:
            query = (query + "&" if query else "") + "embed=1"
        target = AGY_PANEL + rest + (("?" + query) if query else "")
        length = int(self.headers.get("Content-Length") or 0)
        payload = self.rfile.read(length) if length else None
        request = urllib.request.Request(target, data=payload, method=self.command)
        content_type = self.headers.get("Content-Type")
        if content_type:
            request.add_header("Content-Type", content_type)
        request.add_header("Accept-Encoding", "identity")
        try:
            with urllib.request.urlopen(request, timeout=120) as upstream:
                body = upstream.read()
                kind = upstream.headers.get("Content-Type", "application/octet-stream")
                self._agy_send(upstream.status, rewrite_agy(body, kind), kind)
        except urllib.error.HTTPError as exc:
            body = exc.read()
            kind = exc.headers.get("Content-Type", "application/json; charset=utf-8")
            self._agy_send(exc.code, rewrite_agy(body, kind), kind)
        except Exception as exc:  # noqa: BLE001
            self.error(502, "agy 面板不可达：%s: %s" % (type(exc).__name__, exc))

    def error(self, code, message):
        self.reply(code, encode({"error": message}))

    def allowed(self, write=False):
        authority = f"127.0.0.1:{self.server.server_port}"
        if self.headers.get("Host") != authority or (
            write and (
                self.headers.get("Origin") != f"http://{authority}"
                or self.headers.get_content_type() != "application/json"
            )
        ):
            self.error(403, "请从本机设置页提交请求。")
            return False
        return True

    def do_GET(self):
        if not self.allowed():
            return
        if self.path == "/agy" or self.path.startswith("/agy/"):
            return self.proxy_agy()
        if self.path in FILES:
            filename, content_type = FILES[self.path]
            self.reply(200, (PAGE / filename).read_bytes(), content_type)
        elif self.path == "/api/media/stickers":
            self.reply(200, encode(media_tools.read_stickers()))
        elif self.path == "/api/image-gen/accounts":
            import codex_image_gen
            self.reply(200, encode(codex_image_gen.list_accounts()))
        elif match := re.fullmatch(r"/api/image-gen/refs/([a-z_]{1,24})", self.path):
            import codex_image_gen
            ref_id = match[1]
            spec = codex_image_gen.CHAR_REF_MODULES.get(ref_id)
            ref_file = (codex_image_gen.CHAR_REFS_DIR / spec[0]) if spec else None
            if not ref_file or not ref_file.is_file():
                self.error(404, "参考图不存在。")
                return
            self.reply(200, ref_file.read_bytes(), "image/png")
        elif match := re.fullmatch(r"/api/media/stickers/([0-9]{1,18})", self.path):
            sticker = media_tools.preview_sticker(int(match[1]))
            if sticker is None:
                self.error(404, "表情不存在。")
                return
            format_name, payload = sticker
            self.reply(200, payload, media_tools.FORMATS[format_name])
        elif self.path == "/api/models":
            try:
                self.reply(200, encode(available_models()))
            except subprocess.TimeoutExpired:
                self.error(502, "读取 Antigravity 模型列表超时。")
            except ValueError as exc:
                self.error(502, str(exc))
        elif self.path == "/api/agy-status":
            try:
                value = account_usage.agy_status()
            except (OSError, ValueError):
                self.error(502, "无法从 Antigravity CLI 读取官方账号和额度数据。")
            else:
                self.reply(200, encode(value))
        elif self.path == "/api/webproxy/status":
            try:
                self.reply(200, encode(web2api_status()))
            except ValueError as exc:
                self.error(502, str(exc))
        elif self.path.partition("?")[0] == "/api/qq-interactions":
            hours = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("hours", ["24"])
            if len(hours) != 1 or hours[0] not in ("1", "24", "168", "720"):
                self.error(400, "统计范围无效。")
                return
            try:
                value = account_usage.qq_interaction_stats(int(hours[0]))
            except sqlite3.Error:
                self.error(503, "无法读取逐 QQ 号互动统计。")
            else:
                self.reply(200, encode(value))
        elif self.path.partition("?")[0] == "/api/hakimi-usage/models":
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query, keep_blank_values=True)
            try:
                if set(query) != {"start", "end"} or len(query["start"]) != 1 or len(query["end"]) != 1:
                    raise ValueError("请选择开始和结束日期。")
                value = account_usage.model_usage_range(query["start"][0], query["end"][0])
            except ValueError as error:
                self.error(400, str(error))
            except sqlite3.Error:
                self.error(503, "无法读取 Hakimi 的 Token 账本。")
            else:
                self.reply(200, encode(value))
        elif self.path == "/api/hakimi-usage":
            try:
                value = account_usage.hakimi_usage()
            except sqlite3.Error:
                self.error(503, "无法读取 Hakimi 的 Token 账本。")
            else:
                self.reply(200, encode(value))
        elif self.path == "/api/roles":
            capabilities = [
                {key: spec[key] for key in ("id", "label", "desc", "category", "role_locks")}
                | {"dm_admin_only": spec.get("dm_admin_only", False)}
                for spec in bot_permissions.CAPABILITY_CATALOG
            ]
            self.reply(200, encode({
                "capabilities": capabilities,
                "categories": bot_permissions.CAPABILITY_CATEGORIES,
                "admins": bot_env.parse_file(ENV)["ADMIN_QQ_IDS"],
            }))
        else:
            section = self.path.removeprefix("/api/settings/")
            if section not in SECTIONS:
                self.error(404, "页面不存在。")
                return
            value = read_settings(section)
            self.reply(200, encode(value), settings_revision=revision(value))

    def do_PUT(self):
        if not self.allowed(write=True):
            return
        section = self.path.removeprefix("/api/settings/")
        if section not in SECTIONS:
            self.error(404, "页面不存在。")
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 512 * 1024:
                raise ValueError("设置内容大小无效。")
            submitted_revision = self.headers.get("X-Hakimi-Revision", "")
            if not re.fullmatch(r"[a-f0-9]{64}", submitted_revision):
                raise ValueError("页面未加载到设置版本。请重新打开面板后再保存。")
            values = json.loads(self.rfile.read(length))
            with SETTINGS_WRITE_LOCK, file_lock(ROOT / "data" / "webui-settings.lock"):
                if submitted_revision != revision(read_settings(section)):
                    self.error(409, "这项设置在页面打开后有变化。请先记下刚填的内容，再刷新后重新保存。")
                    return
                save_settings(section, values)
                value = read_settings(section)
        except (json.JSONDecodeError, UnicodeDecodeError):
            self.error(400, "设置格式无效。")
            return
        except ValueError as exc:
            self.error(400, str(exc))
            return
        except TimeoutError:
            self.error(503, "设置正在保存，请稍后重试。")
            return
        self.reply(200, encode(value), settings_revision=revision(value))

    def sample_poke_replies(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 16000:
                raise ValueError("采样请求大小无效。")
            values = json.loads(self.rfile.read(length))
            if not isinstance(values, dict) or values.keys() != {"prompt"}:
                raise ValueError("采样请求格式无效。")
            prompt = poke_replies.validate_prompt(values["prompt"])
        except (ValueError, UnicodeDecodeError) as exc:
            self.error(400, str(exc))
            return
        from chat_history import HISTORY_DB_PATH
        from memory_engine.consolidate import call_agy_json

        model = agy_quota.memory_model()
        if agy_quota.blocks(model):
            self.error(429, "模型额度已暂停，现有回复池仍可使用。")
            return

        def complete(instruction, schema):
            return call_agy_json(instruction, schema, model=model, usage_meta={"source": "memory_poke_reply_sampling"})

        try:
            replies = poke_replies.select_from_history(prompt, HISTORY_DB_PATH, complete)
        except ValueError as exc:
            self.error(400, str(exc))
        except RuntimeError as exc:
            self.error(502, str(exc))
        except sqlite3.Error:
            self.error(503, "暂时无法读取群聊历史，回复池未更改。")
        else:
            self.reply(200, encode(replies))

    def do_POST(self):
        if not self.allowed(write=True):
            return
        if self.path == "/agy" or self.path.startswith("/agy/"):
            return self.proxy_agy()
        if self.path in ("/api/webproxy/cookie", "/api/webproxy/test"):
            try:
                length = int(self.headers.get("Content-Length", "0") or 0)
                raw = self.rfile.read(length) if length else b""
                values = json.loads(raw.decode("utf-8")) if raw.strip() else {}
                if not isinstance(values, dict):
                    raise ValueError("请求格式无效。")
            except (json.JSONDecodeError, UnicodeDecodeError):
                self.error(400, "请求格式无效。")
                return
            try:
                if self.path == "/api/webproxy/cookie":
                    self.reply(200, encode(web2api_save_cookie(values)))
                else:
                    self.reply(200, encode(web2api_test()))
            except ValueError as exc:
                self.error(400, str(exc))
            return
        if self.path == "/api/poke-replies/sample":
            self.sample_poke_replies()
            return
        if match := re.fullmatch(r"/api/media/stickers/([0-9]{1,18})/(rename|update|delete)", self.path):
            sticker_id, op = int(match[1]), match[2]
            try:
                length = int(self.headers.get("Content-Length", "0") or 0)
                if length > 8192:
                    raise ValueError("请求体过大。")
                raw = self.rfile.read(length) if length else b""
                values = json.loads(raw.decode("utf-8")) if raw.strip() else {}
                if not isinstance(values, dict):
                    raise ValueError("请求格式无效。")
                if op == "rename":
                    updated = media_tools.rename_sticker(sticker_id, str(values.get("name") or ""))
                    self.reply(200, encode(updated))
                elif op == "update":
                    updated = media_tools.update_sticker(
                        sticker_id,
                        name=values.get("name") if "name" in values else None,
                        tags=values.get("tags") if "tags" in values else None,
                        description=values.get("description") if "description" in values else None,
                    )
                    self.reply(200, encode(updated))
                else:
                    deleted_name = media_tools.delete_sticker_by_id(sticker_id)
                    self.reply(200, encode({"ok": True, "id": sticker_id, "name": deleted_name}))
            except (json.JSONDecodeError, UnicodeDecodeError):
                self.error(400, "请求格式无效。")
            except ValueError as exc:
                self.error(400, str(exc))
            except sqlite3.Error:
                self.error(503, "表情库暂时不可用，请稍后重试。")
            return
        if self.path == "/api/image-gen/accounts/import":
            import codex_image_gen
            try:
                length = int(self.headers.get("Content-Length", "0") or 0)
                if length > 65536:
                    raise ValueError("请求体过大。")
                raw = self.rfile.read(length) if length else b""
                values = json.loads(raw.decode("utf-8")) if raw.strip() else {}
                if not isinstance(values, dict):
                    raise ValueError("请求格式无效。")
                res = codex_image_gen.import_account(
                    str(values.get("name") or ""),
                    str(values.get("credential") or ""),
                )
                self.reply(200, encode(res))
            except (json.JSONDecodeError, UnicodeDecodeError):
                self.error(400, "请求格式无效。")
            except ValueError as exc:
                self.error(400, str(exc))
            except Exception as exc:
                self.error(500, f"导入账号失败：{exc}")
            return
        if match := re.fullmatch(r"/api/image-gen/accounts/([A-Za-z0-9_.-]{1,32})/(toggle|delete)", self.path):
            import codex_image_gen
            acc_name, op = match[1], match[2]
            try:
                length = int(self.headers.get("Content-Length", "0") or 0)
                if length > 4096:
                    raise ValueError("请求体过大。")
                raw = self.rfile.read(length) if length else b""
                values = json.loads(raw.decode("utf-8")) if raw.strip() else {}
                if not isinstance(values, dict):
                    raise ValueError("请求格式无效。")
                if op == "toggle":
                    res = codex_image_gen.toggle_account(acc_name, bool(values.get("enabled", True)))
                else:
                    res = codex_image_gen.delete_account(acc_name)
                self.reply(200, encode(res))
            except (json.JSONDecodeError, UnicodeDecodeError):
                self.error(400, "请求格式无效。")
            except ValueError as exc:
                self.error(400, str(exc))
            return
        if self.path != "/api/restart":
            self.error(404, "页面不存在。")
            return
        with SETTINGS_WRITE_LOCK:
            result = subprocess.run(
                ["systemctl", "--user", "restart", "hakimi-bot.service"],
                cwd=ROOT,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        if result.returncode:
            self.error(500, "Hakimi 重启失败，请查看 data/cc-connect.log 和 ws-guard.log。")
            return
        self.reply(200, encode({"ok": True}))


def main():
    parser = argparse.ArgumentParser(description="Hakimi 本机设置")
    parser.add_argument("--host", choices=["127.0.0.1"], default="127.0.0.1")
    parser.add_argument("--port", default=8765, type=int)
    args = parser.parse_args()
    with ThreadingHTTPServer((args.host, args.port), SettingsHandler) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
