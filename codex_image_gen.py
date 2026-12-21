"""Multi-account official Codex OAuth GPT Image generation & editing engine.

Uses isolated ``CODEX_HOME`` directories under ``data/codex-accounts/<name>/``
so multiple ChatGPT Plus subscriptions can be rotated cleanly without API keys
or third-party web proxies. Images are rendered asynchronously in a bounded
background worker pool so group chat queues are never blocked.
"""

import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from PIL import Image

import bot_env
import onebot_common

CHINA = timezone(timedelta(hours=8))
PROJECT_DIR = Path(__file__).resolve().parent
CODEX_BIN_LOCAL = PROJECT_DIR / ".tools" / "codex-pkg" / "node_modules" / ".bin" / "codex"
ACCOUNTS_DIR = PROJECT_DIR / "data" / "codex-accounts"
STATE_FILE = PROJECT_DIR / "data" / "codex_image_state.json"
OUTPUT_DIR = PROJECT_DIR / "workspace" / "artifacts" / "gen"
CHAR_REFS_DIR = PROJECT_DIR / "data" / "hakimi_refs"
SANDBOX_CWD = PROJECT_DIR / "data" / "codex-image-cwd"
NETWORK_ENV_FILE = Path(os.environ.get("HAKIMI_NETWORK_ENV") or (PROJECT_DIR / "network.env"))

CHAR_REF_MODULES = {
    "front": ("front.png", "Character front full-body appearance reference"),
    "side": ("side.png", "Character side profile appearance reference"),
    "back": ("back.png", "Character back view, ribbon, hair & tail reference"),
    "turnaround": ("turnaround.png", "Character 3-view turnaround appearance reference"),
    "expressions": ("expressions.png", "Character face, heterochromia eyes & expressions reference"),
    "details": ("details.png", "Character eye close-up, cat ears & starlight hairpin details reference"),
    "costume": ("costume.png", "Character official starlight outfit breakdown reference"),
    "palette": ("palette.png", "Character official color palette & four-pointed star motif reference"),
    "sheet_full": ("sheet_full.png", "Complete character reference sheet"),
}

CHAR_REF_PRESETS = {
    "face": ("expressions", "details"),
    "avatar": ("expressions", "details"),
    "closeup": ("expressions", "details"),
    "front": ("front", "expressions"),
    "default": ("front", "expressions"),
    "1": ("front", "expressions"),
    "true": ("front", "expressions"),
    "yes": ("front", "expressions"),
    "on": ("front", "expressions"),
    "auto": ("front", "expressions"),
    "outfit": ("front", "costume", "details"),
    "full": ("turnaround", "costume", "details"),
    "side": ("side", "expressions"),
    "back": ("back", "details"),
}

CHAR_SELF_HINT_RE = re.compile(
    r"哈基米|hakimi|紫发猫娘|极其猫|极其极其猫|星光猫娘",
    re.IGNORECASE,
)

CHAR_ANCHOR_TEXT = (
    "Character identity (Hakimi / 哈基米): young anime catgirl with long wavy periwinkle-blue to lavender-pink "
    "gradient hair with small twin side buns and ahoge, fluffy purple-lavender cat ears with pale-pink inner ears, "
    "fluffy purple-blue gradient cat tail, distinct heterochromia eyes (viewer's left eye rosy pink-magenta, "
    "viewer's right eye warm amber-gold), four-pointed starlight hairpins and starlight accents, "
    "dark indigo / lavender / crisp white / soft gold palette."
)

CODEX_OAUTH_TOKEN_URL = "https://auth.openai.com/oauth/token"
CODEX_OAUTH_CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"

ACCOUNT_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")
VALID_ASPECTS = {"square", "landscape", "portrait"}
ASPECT_ALIASES = {
    "square": "square",
    "1:1": "square",
    "方": "square",
    "正方形": "square",
    "landscape": "landscape",
    "wide": "landscape",
    "16:9": "landscape",
    "4:3": "landscape",
    "横": "landscape",
    "横图": "landscape",
    "横屏": "landscape",
    "portrait": "portrait",
    "tall": "portrait",
    "9:16": "portrait",
    "3:4": "portrait",
    "竖": "portrait",
    "竖图": "portrait",
    "竖屏": "portrait",
}

DEFAULT_USER_DAILY_LIMIT = 3
DEFAULT_GROUP_DAILY_LIMIT = 20
DEFAULT_AUTO_DAILY_LIMIT = 2
DEFAULT_AUTO_COOLDOWN_SECS = 1800  # 30 min per group for autonomous drawing
DEFAULT_COOLDOWN_RATE_LIMIT = 1800  # 30 min
DEFAULT_COOLDOWN_AUTH_ERROR = 3600  # 60 min
DEFAULT_COOLDOWN_GENERIC = 300      # 5 min
MAX_SAVED_IMAGES = 60
MAX_CONCURRENT_JOBS = 2
MAX_PENDING_JOBS = 4
GENERATION_TIMEOUT_SECS = 220

_STATE_LOCK = threading.RLock()
_EXECUTOR = ThreadPoolExecutor(max_workers=MAX_CONCURRENT_JOBS, thread_name_prefix="codex-imggen")
_INFLIGHT_LOCK = threading.Lock()
_INFLIGHT_COUNT = 0


def _log(msg):
    sys.stderr.write(f"[codex-image-gen] {msg}\n")
    sys.stderr.flush()


def _today_key(ts=None):
    t = int(ts if ts is not None else time.time())
    return datetime.fromtimestamp(t, CHINA).strftime("%Y-%m-%d")


def _codex_bin():
    if CODEX_BIN_LOCAL.is_file():
        return str(CODEX_BIN_LOCAL)
    found = shutil.which("codex")
    return found or ""


def _build_subprocess_env(codex_home: Path):
    env = dict(os.environ)
    # Never bill API key; always use ChatGPT OAuth subscription
    env.pop("OPENAI_API_KEY", None)
    env.pop("OPENAI_BASE_URL", None)
    if NETWORK_ENV_FILE.is_file():
        try:
            for line in NETWORK_ENV_FILE.read_text("utf-8", errors="replace").splitlines():
                s = line.strip()
                if s and not s.startswith("#") and "=" in s:
                    k, v = s.split("=", 1)
                    k = k.strip()
                    if k and k not in env:
                        env[k] = v.strip().strip('"').strip("'")
        except OSError:
            pass
    env["CODEX_HOME"] = str(codex_home)
    env["HOME"] = str(codex_home)
    return env


def _load_state():
    with _STATE_LOCK:
        if not STATE_FILE.is_file():
            return {"rr_index": 0, "accounts": {}, "daily": {}}
        try:
            data = json.loads(STATE_FILE.read_text("utf-8"))
            if isinstance(data, dict):
                data.setdefault("rr_index", 0)
                data.setdefault("accounts", {})
                data.setdefault("daily", {})
                return data
        except Exception:
            pass
        return {"rr_index": 0, "accounts": {}, "daily": {}}


def _save_state(state):
    with _STATE_LOCK:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        # Keep only recent 7 days of daily counters
        daily = state.get("daily")
        if isinstance(daily, dict) and len(daily) > 7:
            for old_k in sorted(daily.keys())[:-7]:
                daily.pop(old_k, None)
        tmp = STATE_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, STATE_FILE)


def _validate_account_name(name):
    clean = str(name or "").strip()
    if not ACCOUNT_NAME_RE.fullmatch(clean):
        raise ValueError("账号名仅支持 1–32 位字母、数字、下划线、点或横线（如 plus-1）。")
    return clean


def _account_dir(name):
    return ACCOUNTS_DIR / _validate_account_name(name)


def _ensure_accounts_dir():
    ACCOUNTS_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(ACCOUNTS_DIR, 0o700)
    except OSError:
        pass


def _decode_jwt_payload(token: str):
    try:
        parts = str(token or "").split(".")
        if len(parts) < 2:
            return {}
        b64 = parts[1] + "=" * (-len(parts[1]) % 4)
        return json.loads(base64.urlsafe_b64decode(b64.encode("ascii")).decode("utf-8"))
    except Exception:
        return {}


def _extract_account_id_from_jwt(id_token: str, access_token: str = ""):
    for tok in (id_token, access_token):
        payload = _decode_jwt_payload(tok)
        auth_claim = payload.get("https://api.openai.com/auth")
        if isinstance(auth_claim, dict) and auth_claim.get("chatgpt_account_id"):
            return str(auth_claim["chatgpt_account_id"])
    return ""


def _extract_email_from_jwt(id_token: str):
    payload = _decode_jwt_payload(id_token)
    email = str(payload.get("email") or "").strip()
    if email and "@" in email:
        user, dom = email.split("@", 1)
        masked = (user[:2] + "***") if len(user) > 2 else "***"
        return f"{masked}@{dom}"
    return ""


def _exchange_refresh_token(refresh_token: str):
    """Exchange a ChatGPT/Codex OAuth refresh_token for fresh auth.json tokens."""
    rt = str(refresh_token or "").strip()
    if not rt or len(rt) < 12:
        raise ValueError("Refresh Token 格式无效。")
    body = urllib.parse.urlencode({
        "grant_type": "refresh_token",
        "client_id": CODEX_OAUTH_CLIENT_ID,
        "refresh_token": rt,
    }).encode("utf-8")
    req = urllib.request.Request(
        CODEX_OAUTH_TOKEN_URL,
        data=body,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
            "User-Agent": "codex-cli",
        },
        method="POST",
    )
    # Use network.env proxy when configured
    proxies = {}
    if NETWORK_ENV_FILE.is_file():
        try:
            for line in NETWORK_ENV_FILE.read_text("utf-8", errors="replace").splitlines():
                s = line.strip()
                if s and not s.startswith("#") and "=" in s:
                    k, v = s.split("=", 1)
                    kl = k.strip().lower()
                    if kl in ("http_proxy", "https_proxy"):
                        proxies[kl.replace("_proxy", "")] = v.strip().strip('"').strip("'")
        except OSError:
            pass
    opener = (
        urllib.request.build_opener(urllib.request.ProxyHandler(proxies))
        if proxies
        else urllib.request.build_opener()
    )
    try:
        with opener.open(req, timeout=20.0) as resp:
            raw = resp.read(256 * 1024).decode("utf-8", errors="replace")
            data = json.loads(raw)
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            err_body = exc.read(512).decode("utf-8", errors="replace")
        except Exception:
            pass
        raise ValueError(f"OAuth 换取 Token 失败（HTTP {exc.code}）：{err_body[:120] or '请检查 Refresh Token 是否有效或已过期'}")
    except Exception as exc:
        raise ValueError(f"OAuth 请求失败：{type(exc).__name__}: {exc}")

    access_token = str(data.get("access_token") or "").strip()
    id_token = str(data.get("id_token") or "").strip()
    new_rt = str(data.get("refresh_token") or rt).strip()
    if not access_token:
        raise ValueError("OAuth 响应缺少 access_token，请确认该 Refresh Token 来自 ChatGPT/Codex OAuth。")
    account_id = _extract_account_id_from_jwt(id_token, access_token)
    return {
        "OPENAI_API_KEY": None,
        "auth_mode": "chatgpt",
        "last_refresh": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tokens": {
            "id_token": id_token,
            "access_token": access_token,
            "refresh_token": new_rt,
            "account_id": account_id,
        },
    }


def _check_login_status(acc_dir: Path):
    codex = _codex_bin()
    if not codex:
        return False, "未安装 codex CLI"
    auth_file = acc_dir / "auth.json"
    if not auth_file.is_file():
        return False, "未找到 auth.json"
    try:
        r = subprocess.run(
            [codex, "login", "status"],
            env=_build_subprocess_env(acc_dir),
            capture_output=True,
            text=True,
            timeout=15,
        )
        out = ((r.stdout or "") + " " + (r.stderr or "")).strip()
        if r.returncode == 0 and ("logged in" in out.lower() or "chatgpt" in out.lower()):
            return True, out[:120]
        return False, (out[:120] or f"exit={r.returncode}")
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


def import_account(name: str, credential: str):
    """Import a Codex OAuth account from either a refresh_token or full auth.json text."""
    clean_name = _validate_account_name(name)
    raw = str(credential or "").strip()
    if not raw:
        raise ValueError("请粘贴 Refresh Token 或完整 auth.json 内容。")

    if raw.startswith("{"):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            raise ValueError("auth.json 格式无效，无法解析 JSON。")
        if not isinstance(parsed, dict) or not isinstance(parsed.get("tokens"), dict):
            raise ValueError("auth.json 缺少 tokens 字段。")
        toks = parsed["tokens"]
        if not toks.get("refresh_token") and not toks.get("access_token"):
            raise ValueError("auth.json 缺少 refresh_token / access_token。")
        # If only refresh_token is provided inside JSON, exchange it
        if toks.get("refresh_token") and not toks.get("access_token"):
            auth_obj = _exchange_refresh_token(toks["refresh_token"])
        else:
            auth_obj = {
                "OPENAI_API_KEY": None,
                "auth_mode": "chatgpt",
                "last_refresh": str(parsed.get("last_refresh") or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")),
                "tokens": {
                    "id_token": str(toks.get("id_token") or ""),
                    "access_token": str(toks.get("access_token") or ""),
                    "refresh_token": str(toks.get("refresh_token") or ""),
                    "account_id": str(toks.get("account_id") or _extract_account_id_from_jwt(toks.get("id_token", ""), toks.get("access_token", ""))),
                },
            }
    else:
        auth_obj = _exchange_refresh_token(raw)

    _ensure_accounts_dir()
    acc_dir = _account_dir(clean_name)
    acc_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(acc_dir, 0o700)
    auth_file = acc_dir / "auth.json"
    tmp = acc_dir / "auth.json.tmp"
    tmp.write_text(json.dumps(auth_obj, ensure_ascii=False, indent=2), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, auth_file)

    ok_status, status_msg = _check_login_status(acc_dir)
    masked_email = _extract_email_from_jwt(auth_obj["tokens"].get("id_token", ""))

    with _STATE_LOCK:
        state = _load_state()
        meta = state["accounts"].setdefault(clean_name, {})
        meta["enabled"] = True
        meta["cooldown_until"] = 0
        meta["last_error"] = "" if ok_status else status_msg
        if masked_email:
            meta["email_hint"] = masked_email
        meta["imported_at"] = int(time.time())
        _save_state(state)

    _log(f"Imported account={clean_name} login_ok={ok_status}")
    return {
        "name": clean_name,
        "logged_in": ok_status,
        "status_msg": status_msg,
        "email_hint": masked_email,
    }


def toggle_account(name: str, enabled: bool):
    clean_name = _validate_account_name(name)
    acc_dir = _account_dir(clean_name)
    if not acc_dir.is_dir():
        raise ValueError("该账号不存在。")
    with _STATE_LOCK:
        state = _load_state()
        meta = state["accounts"].setdefault(clean_name, {})
        meta["enabled"] = bool(enabled)
        if enabled:
            meta["cooldown_until"] = 0
            meta["last_error"] = ""
        _save_state(state)
    return {"name": clean_name, "enabled": bool(enabled)}


def delete_account(name: str):
    clean_name = _validate_account_name(name)
    acc_dir = _account_dir(clean_name)
    if not acc_dir.is_dir():
        raise ValueError("该账号不存在。")
    shutil.rmtree(acc_dir)
    with _STATE_LOCK:
        state = _load_state()
        state["accounts"].pop(clean_name, None)
        _save_state(state)
    _log(f"Deleted account={clean_name}")
    return {"ok": True, "name": clean_name}


def _live_env_raw(name):
    disk = bot_env.parse_file()
    if name in disk:
        return disk[name]
    return os.environ.get(name)


def is_enabled():
    raw = _live_env_raw("IMAGE_GEN_ENABLED")
    if raw is None or not str(raw).strip():
        return True
    return str(raw).strip().lower() not in ("0", "false", "no", "off", "n")


def _env_int(name, default):
    raw = _live_env_raw(name)
    if raw is None or not str(raw).strip():
        return int(default)
    try:
        return int(float(str(raw).strip()))
    except ValueError:
        return int(default)


def get_limits():
    return {
        "enabled": is_enabled(),
        "user_daily_limit": max(0, _env_int("IMAGE_GEN_USER_DAILY_LIMIT", DEFAULT_USER_DAILY_LIMIT)),
        "group_daily_limit": max(0, _env_int("IMAGE_GEN_GROUP_DAILY_LIMIT", DEFAULT_GROUP_DAILY_LIMIT)),
        "auto_daily_limit": max(0, _env_int("IMAGE_GEN_AUTO_DAILY_LIMIT", DEFAULT_AUTO_DAILY_LIMIT)),
        "auto_cooldown_secs": max(0, _env_int("IMAGE_GEN_AUTO_COOLDOWN_SECS", DEFAULT_AUTO_COOLDOWN_SECS)),
    }


def list_character_refs():
    """Return available modular Hakimi character reference slices."""
    out = []
    if not CHAR_REFS_DIR.is_dir():
        return out
    for key, (fname, desc) in CHAR_REF_MODULES.items():
        p = CHAR_REFS_DIR / fname
        if p.is_file():
            out.append({"id": key, "file": fname, "desc": desc, "size": p.stat().st_size})
    return out


def resolve_character_refs(self_ref="", prompt=""):
    """Resolve requested or auto-detected character reference PNG paths (max 3)."""
    raw = str(self_ref or "").strip().lower()
    if raw in ("0", "false", "no", "off", "none"):
        return []
    if not CHAR_REFS_DIR.is_dir():
        return []

    chosen_keys = []
    if raw:
        if raw in CHAR_REF_PRESETS:
            chosen_keys = list(CHAR_REF_PRESETS[raw])
        else:
            for tok in re.split(r"[,，+\s]+", raw):
                tok = tok.strip()
                if not tok:
                    continue
                if tok in CHAR_REF_MODULES:
                    chosen_keys.append(tok)
                elif tok in CHAR_REF_PRESETS:
                    chosen_keys.extend(CHAR_REF_PRESETS[tok])
    elif CHAR_SELF_HINT_RE.search(str(prompt or "")):
        p_low = str(prompt or "").lower()
        if any(k in p_low for k in ("头像", "大头", "特写", "表情包", "avatar", "icon", "portrait close", "close-up", "chibi face")):
            chosen_keys = list(CHAR_REF_PRESETS["face"])
        elif any(k in p_low for k in ("背影", "背面", "后背", "from behind", "back view")):
            chosen_keys = list(CHAR_REF_PRESETS["back"])
        elif any(k in p_low for k in ("侧面", "侧颜", "side view", "side profile")):
            chosen_keys = list(CHAR_REF_PRESETS["side"])
        elif any(k in p_low for k in ("原皮", "原版服装", "设定服", "星光服", "三视图", "full body outfit", "official outfit")):
            chosen_keys = list(CHAR_REF_PRESETS["outfit"])
        else:
            chosen_keys = list(CHAR_REF_PRESETS["front"])

    # Deduplicate and cap to 3 slices so reference attention stays sharp
    resolved = []
    seen = set()
    for k in chosen_keys:
        if k in seen or k not in CHAR_REF_MODULES:
            continue
        fname, desc = CHAR_REF_MODULES[k]
        fp = CHAR_REFS_DIR / fname
        if fp.is_file():
            seen.add(k)
            resolved.append((k, fp, desc))
            if len(resolved) >= 3:
                break
    return resolved


def list_accounts():
    """Return safe account pool status & today's generation summary (never leaks tokens)."""
    state = _load_state()
    today = _today_key()
    now = time.time()
    daily_bucket = state.get("daily", {}).get(today, {})
    acc_daily = daily_bucket.get("accounts", {})
    accounts = []
    if ACCOUNTS_DIR.is_dir():
        for entry in sorted(ACCOUNTS_DIR.iterdir(), key=lambda p: p.name):
            if not entry.is_dir() or not ACCOUNT_NAME_RE.fullmatch(entry.name):
                continue
            auth_file = entry / "auth.json"
            has_auth = auth_file.is_file()
            meta = state.get("accounts", {}).get(entry.name, {})
            enabled = bool(meta.get("enabled", True))
            cd_until = float(meta.get("cooldown_until") or 0)
            cd_rem = max(0, int(cd_until - now))
            email_hint = str(meta.get("email_hint") or "")
            if not email_hint and has_auth:
                try:
                    au = json.loads(auth_file.read_text("utf-8"))
                    email_hint = _extract_email_from_jwt((au.get("tokens") or {}).get("id_token", ""))
                except Exception:
                    pass
            if not has_auth:
                status = "missing_auth"
            elif not enabled:
                status = "disabled"
            elif cd_rem > 0:
                status = "cooldown"
            else:
                status = "ready"
            accounts.append({
                "name": entry.name,
                "email_hint": email_hint,
                "enabled": enabled,
                "has_auth": has_auth,
                "status": status,
                "cooldown_remaining": cd_rem,
                "today_count": int(acc_daily.get(entry.name, 0)),
                "total_count": int(meta.get("total_count") or 0),
                "last_error": str(meta.get("last_error") or ""),
                "last_used": int(meta.get("last_used") or 0),
            })

    ready_count = sum(1 for a in accounts if a["status"] == "ready")
    return {
        "enabled": is_enabled(),
        "codex_installed": bool(_codex_bin()),
        "accounts": accounts,
        "ready_count": ready_count,
        "total_accounts": len(accounts),
        "today_total": int(daily_bucket.get("total", 0)),
        "inflight": _INFLIGHT_COUNT,
        "limits": get_limits(),
        "char_refs": list_character_refs(),
    }


def _select_candidate_accounts(max_tries=3):
    with _STATE_LOCK:
        state = _load_state()
        now = time.time()
        ready = []
        if ACCOUNTS_DIR.is_dir():
            for entry in sorted(ACCOUNTS_DIR.iterdir(), key=lambda p: p.name):
                if not entry.is_dir() or not ACCOUNT_NAME_RE.fullmatch(entry.name):
                    continue
                if not (entry / "auth.json").is_file():
                    continue
                meta = state.get("accounts", {}).get(entry.name, {})
                if not meta.get("enabled", True):
                    continue
                if float(meta.get("cooldown_until") or 0) > now:
                    continue
                ready.append(entry.name)
        if not ready:
            return []
        rr = int(state.get("rr_index") or 0) % len(ready)
        ordered = ready[rr:] + ready[:rr]
        state["rr_index"] = (rr + 1) % len(ready)
        _save_state(state)
        return ordered[:max_tries]


def _mark_account_result(name, ok, err_text=""):
    now = time.time()
    today = _today_key(now)
    with _STATE_LOCK:
        state = _load_state()
        meta = state["accounts"].setdefault(name, {"enabled": True})
        if ok:
            meta["cooldown_until"] = 0
            meta["last_error"] = ""
            meta["last_used"] = int(now)
            meta["total_count"] = int(meta.get("total_count") or 0) + 1
            day = state["daily"].setdefault(today, {"total": 0, "users": {}, "groups": {}, "accounts": {}})
            day["accounts"][name] = int(day["accounts"].get(name, 0)) + 1
        else:
            low = str(err_text or "").lower()
            m_reset = re.search(r'"resets_in_seconds"\s*:\s*(\d+)', str(err_text or ""))
            if m_reset:
                cd = max(120, min(86400, int(m_reset.group(1)) + 30))
            elif any(k in low for k in ("429", "rate limit", "usage limit", "usage_limit_reached", "quota", "too many requests", "limit reached")):
                cd = DEFAULT_COOLDOWN_RATE_LIMIT
            elif any(k in low for k in ("401", "unauthorized", "invalid_grant", "refresh_token", "login", "expired")):
                cd = DEFAULT_COOLDOWN_AUTH_ERROR
            else:
                cd = DEFAULT_COOLDOWN_GENERIC
            meta["cooldown_until"] = int(now + cd)
            meta["last_error"] = str(err_text or "生成失败")[:160]
        _save_state(state)


def _record_usage(chat_key, sender_id, is_auto=False):
    now = int(time.time())
    today = _today_key(now)
    with _STATE_LOCK:
        state = _load_state()
        day = state["daily"].setdefault(today, {"total": 0, "users": {}, "groups": {}, "accounts": {}, "auto_groups": {}})
        day.setdefault("auto_groups", {})
        day["total"] = int(day.get("total", 0)) + 1
        if is_auto:
            if chat_key:
                day["auto_groups"][str(chat_key)] = int(day["auto_groups"].get(str(chat_key), 0)) + 1
                state.setdefault("auto_last_ts", {})[str(chat_key)] = now
        elif sender_id:
            day["users"][str(sender_id)] = int(day["users"].get(str(sender_id), 0)) + 1
        if chat_key and str(chat_key).startswith("g:"):
            day["groups"][str(chat_key)] = int(day["groups"].get(str(chat_key), 0)) + 1
        _save_state(state)


def check_can_generate(actor_role, chat_key, sender_id, is_auto=False):
    """Synchronously validate readiness, limits, and queue capacity before accepting a job."""
    if not is_enabled():
        return False, "AI 绘图功能目前已在控制台关闭哦。"
    if not _codex_bin():
        return False, "云端绘图引擎还没装好，请联系管理员检查。"
    info = list_accounts()
    if info["total_accounts"] == 0:
        return False, "还没有配置可用的 GPT Plus 绘图账号，管理员可以在控制台添加哦。"
    if info["ready_count"] == 0:
        return False, "所有绘图账号目前都在冷却中，稍后再来找我画吧~"
    with _INFLIGHT_LOCK:
        if _INFLIGHT_COUNT >= MAX_PENDING_JOBS:
            return False, "我现在手里好几张画排着队呢，等画完这批再找我呀~"
    limits = get_limits()
    state = _load_state()
    day = state.get("daily", {}).get(_today_key(), {})
    if is_auto:
        a_lim = limits["auto_daily_limit"]
        a_cd = limits["auto_cooldown_secs"]
        if a_lim <= 0:
            return False, "自主画图每日额度已关闭"
        if chat_key and int(day.get("auto_groups", {}).get(str(chat_key), 0)) >= a_lim:
            return False, f"本群今日自主画图已达上限 ({a_lim} 张)"
        last_ts = float(state.get("auto_last_ts", {}).get(str(chat_key), 0) or 0)
        if a_cd > 0 and last_ts > 0 and (time.time() - last_ts) < a_cd:
            return False, "自主画图冷却中"
    if actor_role != "admin":
        u_lim = limits["user_daily_limit"]
        g_lim = limits["group_daily_limit"]
        if (not is_auto) and u_lim > 0 and sender_id and int(day.get("users", {}).get(str(sender_id), 0)) >= u_lim:
            return False, f"你今天已经画了 {u_lim} 张啦，明天再来找我画吧~"
        if g_lim > 0 and chat_key and str(chat_key).startswith("g:") and int(day.get("groups", {}).get(str(chat_key), 0)) >= g_lim:
            return False, f"本群今天的画画额度（{g_lim} 张）用完啦，明天再来画吧~"
    return True, ""


def _snapshot_generated_images(codex_home: Path):
    gen_dir = codex_home / "generated_images"
    if not gen_dir.is_dir():
        return {}
    snap = {}
    for p in gen_dir.rglob("*"):
        if p.is_file() and p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
            try:
                snap[str(p)] = p.stat().st_mtime_ns
            except OSError:
                pass
    return snap


def _cleanup_old_outputs():
    if not OUTPUT_DIR.is_dir():
        return
    files = sorted(
        (p for p in OUTPUT_DIR.glob("gen_*.*") if p.is_file()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for old in files[MAX_SAVED_IMAGES:]:
        try:
            old.unlink()
        except OSError:
            pass


def _normalize_aspect(raw_aspect):
    return ASPECT_ALIASES.get(str(raw_aspect or "square").strip().lower(), "square")


def _build_codex_prompt(prompt: str, mode: str, aspect: str, transparent: bool, ref_image_path=None, char_refs=()):
    aspect_desc = {
        "square": "square (1:1)",
        "landscape": "landscape (wide 16:9 or 3:2)",
        "portrait": "portrait (tall 2:3 or 9:16)",
    }.get(aspect, "square (1:1)")
    trans_clause = " Use a genuinely transparent background with clean alpha channel." if transparent else ""

    view_lines = []
    idx = 1
    for _, ref_fp, desc in char_refs:
        view_lines.append(f"{idx}. {ref_fp} ({desc} — appearance reference ONLY)")
        idx += 1
    if ref_image_path:
        view_lines.append(
            f"{idx}. {ref_image_path} (User's input image to edit or integrate into the scene)"
        )

    load_block = ""
    if view_lines:
        load_block = (
            "First load these local image(s) using the built-in view_image tool so they enter context:\n"
            + "\n".join(view_lines)
            + "\n\n"
        )

    char_block = ""
    if char_refs:
        char_block = (
            f"\n\n{CHAR_ANCHOR_TEXT}\n"
            "CRITICAL: Keep the character's face, heterochromia eyes (viewer's left rosy pink-magenta, "
            "viewer's right warm amber-gold), cat ears, purple-lavender gradient hair with twin buns, "
            "and four-pointed starlight hairpins consistent with the loaded reference images, while freely "
            "adapting pose, clothing (if requested), and camera angle to the requested scene. "
            "Do NOT output a turnaround sheet, multi-panel layout, callout boxes, or text labels — "
            "render a single cohesive scene."
        )

    if mode == "edit" and ref_image_path:
        return (
            f"$imagegen {load_block}"
            "Then immediately call built-in image_gen without asking for confirmation to edit the user's input image "
            f"according to the request below. Keep untouched elements faithful to the original image. "
            f"Orientation: {aspect_desc}.{trans_clause}"
            f"{char_block}\n\n"
            f"Edit instruction: {prompt.strip()}"
        )
    return (
        f"$imagegen {load_block}"
        "Then immediately call built-in image_gen without asking for confirmation to generate a high-quality "
        f"raster image according to the request below. Orientation: {aspect_desc}.{trans_clause}"
        f"{char_block}\n\n"
        f"Image description: {prompt.strip()}"
    )


def generate_image_sync(prompt: str, mode="create", aspect="square", transparent=False, ref_image_bytes=None, self_ref=""):
    """Run Codex image_gen across healthy accounts with automatic failover."""
    codex = _codex_bin()
    if not codex:
        raise RuntimeError("codex CLI 未安装")
    candidates = _select_candidate_accounts(max_tries=3)
    if not candidates:
        raise RuntimeError("当前没有可用的绘图账号")

    SANDBOX_CWD.mkdir(parents=True, exist_ok=True)
    aspect_norm = _normalize_aspect(aspect)
    has_ref = bool(ref_image_bytes)
    char_refs = resolve_character_refs(self_ref=self_ref, prompt=prompt)

    temp_ref_path = None
    if has_ref:
        try:
            im = Image.open(io.BytesIO(ref_image_bytes))
            ext = ".png" if im.format in ("PNG", "WEBP") else ".jpg"
            fd, temp_ref_path = tempfile.mkstemp(prefix="hakimi_ref_", suffix=ext, dir=str(SANDBOX_CWD))
            os.close(fd)
            Path(temp_ref_path).write_bytes(ref_image_bytes)
        except Exception as exc:
            raise RuntimeError(f"参考图解析失败: {exc}")

    full_prompt = _build_codex_prompt(
        prompt, mode, aspect_norm, bool(transparent),
        ref_image_path=temp_ref_path, char_refs=char_refs,
    )

    last_err = "生图未返回结果"
    try:
        for acc_name in candidates:
            acc_dir = _account_dir(acc_name)
            before = _snapshot_generated_images(acc_dir)
            cmd = [
                codex,
                "exec",
                "--skip-git-repo-check",
                "--ephemeral",
                "-s", "read-only",
                "-c", 'approval_policy="never"',
                "-c", "model_reasoning_effort=low",
                "-C", str(SANDBOX_CWD),
            ]
            if char_refs and CHAR_REFS_DIR.is_dir():
                cmd.extend(["--add-dir", str(CHAR_REFS_DIR)])
            cmd.append("-")  # Read prompt from stdin

            t0 = time.monotonic()
            try:
                r = subprocess.run(
                    cmd,
                    input=full_prompt,
                    env=_build_subprocess_env(acc_dir),
                    capture_output=True,
                    text=True,
                    timeout=GENERATION_TIMEOUT_SECS,
                )
            except subprocess.TimeoutExpired:
                last_err = f"账号 {acc_name} 出图超时"
                _mark_account_result(acc_name, False, "timeout")
                _log(f"TIMEOUT account={acc_name}")
                continue
            except Exception as exc:
                last_err = f"{type(exc).__name__}: {exc}"
                _mark_account_result(acc_name, False, last_err)
                continue

            after = _snapshot_generated_images(acc_dir)
            new_files = [
                (mtime, Path(p))
                for p, mtime in after.items()
                if p not in before or mtime > before[p]
            ]
            if new_files:
                new_files.sort(key=lambda pair: pair[0], reverse=True)
                src_path = new_files[0][1]
                raw_bytes = src_path.read_bytes()
                # Validate valid image
                with Image.open(io.BytesIO(raw_bytes)) as check_im:
                    check_im.verify()
                OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
                ext = src_path.suffix.lower() if src_path.suffix else ".png"
                out_path = OUTPUT_DIR / f"gen_{int(time.time())}_{acc_name}{ext}"
                out_path.write_bytes(raw_bytes)
                _cleanup_old_outputs()
                _mark_account_result(acc_name, True)
                elapsed = time.monotonic() - t0
                _log(f"SUCCESS account={acc_name} mode={mode} bytes={len(raw_bytes)} elapsed={elapsed:.1f}s -> {out_path.name}")
                return {
                    "account": acc_name,
                    "path": str(out_path),
                    "bytes": raw_bytes,
                    "elapsed": elapsed,
                }

            stderr_tail = (r.stderr or r.stdout or "").strip()[-300:]
            last_err = stderr_tail or f"codex rc={r.returncode} 未产出图片"
            _mark_account_result(acc_name, False, last_err)
            _log(f"FAIL account={acc_name} rc={r.returncode} err={last_err[:140]}")
        raise RuntimeError(last_err)
    finally:
        if temp_ref_path:
            try:
                os.unlink(temp_ref_path)
            except OSError:
                pass


def submit_async_generation(
    prompt: str,
    is_group: bool,
    group_id: str,
    dm_user_id: str,
    sender_id: str,
    reply_msg_id: str,
    call_api,
    mode="create",
    aspect="square",
    transparent=False,
    ref_image_bytes=None,
    self_ref="",
    is_auto=False,
):
    """Submit generation to background pool and push the resulting image back to QQ."""
    global _INFLIGHT_COUNT
    chat_key = f"g:{group_id}" if is_group else f"dm:{dm_user_id}"

    with _INFLIGHT_LOCK:
        _INFLIGHT_COUNT += 1

    def _worker():
        global _INFLIGHT_COUNT
        try:
            res = generate_image_sync(
                prompt=prompt,
                mode=mode,
                aspect=aspect,
                transparent=transparent,
                ref_image_bytes=ref_image_bytes,
                self_ref=self_ref,
            )
            _record_usage(chat_key, sender_id, is_auto=is_auto)
            b64 = "base64://" + base64.b64encode(res["bytes"]).decode("ascii")
            segs = []
            if is_group and reply_msg_id and str(reply_msg_id).lstrip("-").isdigit():
                segs.append({"type": "reply", "data": {"id": str(reply_msg_id)}})
            segs.append({"type": "image", "data": {"file": b64}})
            if is_group:
                ok, _, err = call_api("send_group_msg", {"group_id": int(group_id), "message": segs}, timeout=12.0)
            else:
                ok, _, err = call_api("send_private_msg", {"user_id": int(dm_user_id), "message": segs}, timeout=12.0)
            if not ok:
                _log(f"Send generated image failed ({chat_key}): {err}")
        except Exception as exc:
            _log(f"Async generation failed ({chat_key}, auto={is_auto}): {exc}")
            if is_auto:
                return
            low = str(exc).lower()
            if "safety" in low or "policy" in low or "content" in low or "refus" in low:
                fail_text = "这张图的描述触发了画师的安全限制，换个温和点的描述再试试吧~"
            elif "timeout" in low or "超时" in low:
                fail_text = "画着画着超时了，等会再喊我重试一下吧~"
            else:
                fail_text = "刚才画图这边出了点小状况没画出来，稍后再试试吧~"
            segs = []
            if is_group and reply_msg_id and str(reply_msg_id).lstrip("-").isdigit():
                segs.append({"type": "reply", "data": {"id": str(reply_msg_id)}})
            segs.append({"type": "text", "data": {"text": fail_text}})
            try:
                if is_group:
                    call_api("send_group_msg", {"group_id": int(group_id), "message": segs}, timeout=6.0)
                else:
                    call_api("send_private_msg", {"user_id": int(dm_user_id), "message": segs}, timeout=6.0)
            except Exception:
                pass
        finally:
            with _INFLIGHT_LOCK:
                _INFLIGHT_COUNT = max(0, _INFLIGHT_COUNT - 1)

    _EXECUTOR.submit(_worker)


def _cli_main(argv):
    if len(argv) < 2 or argv[1] in ("-h", "--help"):
        print(
            "Usage:\n"
            "  python3 codex_image_gen.py status\n"
            "  python3 codex_image_gen.py login <account_name>\n"
            "  python3 codex_image_gen.py import <account_name> <refresh_token_or_auth_json_file>\n"
            "  python3 codex_image_gen.py delete <account_name>\n"
            "  python3 codex_image_gen.py test <prompt>\n"
        )
        return 0
    sub = argv[1]
    if sub == "status":
        print(json.dumps(list_accounts(), ensure_ascii=False, indent=2))
        return 0
    if sub == "login" and len(argv) >= 3:
        name = _validate_account_name(argv[2])
        codex = _codex_bin()
        if not codex:
            print("codex CLI not installed", file=sys.stderr)
            return 1
        _ensure_accounts_dir()
        acc_dir = _account_dir(name)
        acc_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(acc_dir, 0o700)
        rc = subprocess.call([codex, "login", "--device-auth"], env=_build_subprocess_env(acc_dir))
        if rc == 0:
            ok, msg = _check_login_status(acc_dir)
            with _STATE_LOCK:
                st = _load_state()
                meta = st["accounts"].setdefault(name, {})
                meta["enabled"] = True
                meta["cooldown_until"] = 0
                meta["last_error"] = "" if ok else msg
                _save_state(st)
            print(f"Login status ({name}): ok={ok} {msg}")
        return rc
    if sub == "import" and len(argv) >= 4:
        name = argv[2]
        src = argv[3]
        cred = Path(src).read_text("utf-8") if os.path.isfile(src) else src
        res = import_account(name, cred)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if sub == "delete" and len(argv) >= 3:
        print(json.dumps(delete_account(argv[2]), ensure_ascii=False))
        return 0
    if sub == "test" and len(argv) >= 3:
        self_ref = ""
        args_rest = argv[2:]
        if args_rest and args_rest[0].startswith("--self-ref="):
            self_ref = args_rest[0].split("=", 1)[1]
            args_rest = args_rest[1:]
        res = generate_image_sync(" ".join(args_rest), self_ref=self_ref)
        print(f"Generated: {res['path']} ({len(res['bytes'])}B, account={res['account']}, {res['elapsed']:.1f}s)")
        return 0
    print("Invalid arguments.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(_cli_main(sys.argv))
