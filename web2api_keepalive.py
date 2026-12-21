#!/usr/bin/env python3
"""Gemini 网页端 cookie 保活（代替反代自己做 1PSIDTS 轮换）。

背景：gemini-web2api-go 的 [rotate] 保活走 Go utls 直连，不读 HTTPS_PROXY / ALL_PROXY，
在需要代理出网的环境下 dial accounts.google.com 会超时，于是 `__Secure-1PSIDTS`
不会刷新，面板里贴的 cookie 只能活几小时到几天。

本脚本用同样的手法（经本地 HTTP 代理出网，可通过 WEB2API_PROXY_HOST / WEB2API_PROXY_PORT 配置）做三件事：
  1. GET  gemini.google.com/app        —— 探活（页面里有没有 SNlM0e）+ 顺手收 app 下发的 Set-Cookie
  2. POST accounts.google.com/RotateCookies  —— 轮换 __Secure-1PSIDTS
  3. GET  accounts.google.com/RotateCookiesPage —— 顺手续 SIDCC / 1PSIDCC
把结果合并写回反代 DB（gemini.db 的 accounts.cookie），反代每个请求都会重读 DB，
所以不需要重启服务。Cookie 挂了就标记 disabled、写状态文件、QQ 通知管理员。

用法：
    python3 web2api_keepalive.py            # 跑一轮（systemd timer 每 20 分钟调一次）
    python3 web2api_keepalive.py --force    # 忽略节流，强制探活+轮换
    python3 web2api_keepalive.py --status   # 只打印当前状态文件
"""

from __future__ import annotations

import http.client
import json
import os
import re
import sqlite3
import ssl
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import bot_env

ROOT = Path(__file__).resolve().parent
ENV_PATH = ROOT / "bot.env"
STATUS_PATH = ROOT / "data" / "web2api-keepalive.json"
PROXY_CONFIG = Path(os.environ.get("WEB2API_CONFIG_PATH") or (ROOT / "data" / "web2api" / "config.json"))

PROXY_HOST = os.environ.get("WEB2API_PROXY_HOST") or "127.0.0.1"
PROXY_PORT = int(os.environ.get("WEB2API_PROXY_PORT") or "7890")
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36"
)
ROTATE_BODY = b'[000,"-0000000000000000000"]'
ROTATE_PAGE = (
    "/RotateCookiesPage?og_pid=658&rot=3"
    "&origin=https%3A%2F%2Fgemini.google.com&exp_id=0"
)
# 只接受这些名字的 Set-Cookie，避免把 _ga 之类的统计 cookie 反复写脏
KEEP = re.compile(
    r"^(__Secure-1PSID|__Secure-1PSIDTS|__Secure-1PSIDCC|__Secure-1PAPISID|"
    r"__Secure-3PSID|__Secure-3PSIDTS|__Secure-3PAPISID|__Secure-OSID|"
    r"SID|HSID|SSID|APISID|SAPISID|OSID|SIDCC|NID|AEC|SEARCH_SAMESITE)$"
)
ORDER = [
    "SID", "HSID", "SSID", "APISID", "SAPISID",
    "__Secure-1PSID", "__Secure-1PSIDTS", "__Secure-1PSIDCC", "__Secure-1PAPISID",
    "__Secure-3PSID", "__Secure-3PSIDTS", "__Secure-3PAPISID",
    "OSID", "__Secure-OSID", "SIDCC", "NID", "AEC", "SEARCH_SAMESITE",
]

VERIFY_MIN_INTERVAL = 6 * 3600  # 端到端校验（真发一句话）最快 6 小时一次


# ---------------------------------------------------------------- cookie 工具
def parse_cookie(raw: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in str(raw or "").split(";"):
        if "=" not in part:
            continue
        name, value = part.split("=", 1)
        name, value = name.strip(), value.strip()
        if name:
            out[name] = value
    return out


def dump_cookie(jar: dict[str, str]) -> str:
    names = [n for n in ORDER if n in jar] + [n for n in jar if n not in ORDER]
    return "; ".join(f"{n}={jar[n]}" for n in names)


def apply_set_cookie(jar: dict[str, str], headers) -> list[str]:
    changed: list[str] = []
    for name, value in headers:
        if name.lower() != "set-cookie":
            continue
        first = value.split(";", 1)[0].strip()
        if "=" not in first:
            continue
        key, val = first.split("=", 1)
        key, val = key.strip(), val.strip()
        if not key or val in ("", "deleted"):
            continue
        if key in jar and jar[key] == val:
            continue
        if key in jar or KEEP.match(key):
            if jar.get(key) != val:
                changed.append(key)
            jar[key] = val
    return changed


# ------------------------------------------------------------------ http 通道
def request_via_proxy(method: str, host: str, path: str, cookie: str = "",
                      body: bytes | None = None, ctype: str | None = None,
                      timeout: float = 30.0):
    """经本地 HTTP 代理的 HTTPS 请求，返回 (status, headers, body_bytes)。"""
    context = ssl.create_default_context()
    conn = http.client.HTTPSConnection(PROXY_HOST, PROXY_PORT, timeout=timeout, context=context)
    try:
        conn.set_tunnel(host, 443)
        headers = {
            "Host": host,
            "User-Agent": UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Sec-Fetch-Mode": "navigate",
        }
        if cookie:
            headers["Cookie"] = cookie
        if body is not None:
            headers["Content-Type"] = ctype or "application/json"
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, resp.getheaders(), data
    finally:
        try:
            conn.close()
        except Exception:
            pass


def probe(cookie: str, authuser: int = 0):
    path = "/app" if not authuser else f"/app?authuser={authuser}"
    status, headers, body = request_via_proxy("GET", "gemini.google.com", path, cookie)
    text = body.decode("utf-8", "replace")
    return status, headers, text, ("SNlM0e" in text)


def rotate(cookie: str):
    status, headers, body = request_via_proxy(
        "POST", "accounts.google.com", "/RotateCookies", cookie,
        body=ROTATE_BODY, ctype="application/json",
    )
    return status, headers, body.decode("utf-8", "replace")[:200]


def rotate_page(cookie: str):
    status, headers, body = request_via_proxy(
        "GET", "accounts.google.com", ROTATE_PAGE, cookie
    )
    return status, headers


# ------------------------------------------------------------------ 反代接口
def proxy_conf() -> tuple[Path, str]:
    data = json.loads(PROXY_CONFIG.read_text(encoding="utf-8"))
    default_db = PROXY_CONFIG.parent / "data" / "gemini.db"
    return Path(data.get("db_path") or default_db), str(
        data.get("admin_token") or ""
    )


def verify_end_to_end(model: str, api_key: str) -> tuple[bool, str]:
    base = (bot_env.parse_file(ENV_PATH).get("WEB2API_URL") or "http://127.0.0.1:8083").rstrip("/")
    payload = json.dumps(
        {"model": model, "messages": [{"role": "user", "content": "说\"ok\""}], "stream": False}
    ).encode()
    req = urllib.request.Request(
        f"{base}/v1/chat/completions",
        data=payload,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            text = resp.read().decode("utf-8", "replace")
        data = json.loads(text)
        content = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        return bool(content.strip()), content.strip()[:80]
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:200]
        return False, f"HTTP {exc.code}: {detail}"
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


def notify_admin(text: str) -> None:
    env = bot_env.parse_file(ENV_PATH)
    url = (env.get("NAPCAT_HTTP_URL") or "").rstrip("/")
    token = env.get("NAPCAT_TOKEN") or ""
    ids = [i.strip() for i in str(env.get("ADMIN_QQ_IDS") or "").replace(" ", ",").split(",") if i.strip()]
    if not url or not ids:
        return
    for uid in ids:
        payload = json.dumps({"user_id": int(uid) if uid.isdigit() else uid, "message": text}).encode()
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(
            f"{url}/send_private_msg", data=payload, headers=headers, method="POST"
        )
        try:
            urllib.request.urlopen(req, timeout=10).read()
        except Exception as exc:
            sys.stderr.write(f"[keepalive] QQ 通知失败 {uid}: {exc}\n")


# --------------------------------------------------------------------- 主体
def read_accounts(db_path: Path) -> list[dict]:
    conn = sqlite3.connect(f"file:{db_path}?mode=rw", uri=True, timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "select id,label,cookie,status,authuser,fail_count,last_ok_at from accounts order by id"
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def write_account(db_path: Path, acct_id: int, cookie: str, status: str, error: str) -> None:
    for attempt in range(3):
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=rw", uri=True, timeout=20)
            try:
                if status == "enabled":
                    conn.execute(
                        "update accounts set cookie=?, status='enabled', fail_count=0, "
                        "last_error='', last_ok_at=? where id=?",
                        (cookie, int(time.time()), acct_id),
                    )
                else:
                    conn.execute(
                        "update accounts set cookie=?, status='disabled', last_error=? where id=?",
                        (cookie, error[:300], acct_id),
                    )
                conn.commit()
                return
            finally:
                conn.close()
        except sqlite3.OperationalError as exc:
            if attempt == 2:
                raise
            sys.stderr.write(f"[keepalive] DB busy ({exc}), retry\n")
            time.sleep(1.5)


def load_status() -> dict:
    try:
        return json.loads(STATUS_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_status(state: dict) -> None:
    STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATUS_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, STATUS_PATH)
    try:
        os.chmod(STATUS_PATH, 0o644)
    except OSError:
        pass


def main(argv: list[str]) -> int:
    if "--status" in argv:
        print(json.dumps(load_status(), ensure_ascii=False, indent=1))
        return 0
    force = "--force" in argv

    env = bot_env.parse_file(ENV_PATH)
    db_path, _admin = proxy_conf()
    prev = load_status()
    now = int(time.time())
    report: list[dict] = []
    changed_alert: list[str] = []

    accounts = read_accounts(db_path)
    any_enabled = any(a.get("status") == "enabled" for a in accounts)
    for acct in accounts:
        if acct.get("status") == "disabled" and not force and any_enabled:
            # 还有活号时，不反复去打已知的死号（换成新 cookie 前面板会重建启用号）
            report.append({"id": acct["id"], "label": acct.get("label"), "skip": "disabled"})
            continue
        jar = parse_cookie(acct.get("cookie") or "")
        if "__Secure-1PSID" not in jar:
            write_account(db_path, acct["id"], acct.get("cookie") or "", "disabled",
                          "cookie 里没有 __Secure-1PSID")
            report.append({"id": acct["id"], "label": acct.get("label"), "ok": False,
                           "error": "missing __Secure-1PSID"})
            continue

        before = dump_cookie(jar)
        entry: dict = {"id": acct["id"], "label": acct.get("label")}
        try:
            status, headers, _text, alive = probe(before, int(acct.get("authuser") or 0))
        except Exception as exc:
            entry.update({"ok": False, "error": f"探活失败: {type(exc).__name__}: {exc}"})
            report.append(entry)
            save_status({"checked_at": now, "ok": False, "error": entry["error"],
                         "accounts": report})
            return 1

        apply_set_cookie(jar, headers)
        entry["probe_status"] = status
        entry["alive"] = alive

        if not alive:
            write_account(db_path, acct["id"], dump_cookie(jar), "disabled",
                          "no SNlM0e in page (cookie expired or not signed in)")
            entry["error"] = f"页面无 SNlM0e（HTTP {status}），cookie 已失效"
            report.append(entry)
            continue

        # 探活通过 -> 续期
        try:
            r_status, r_headers, r_text = rotate(dump_cookie(jar))
            apply_set_cookie(jar, r_headers)
            entry["rotate_status"] = r_status
            entry["rotate_note"] = r_text
        except Exception as exc:
            entry["rotate_status"] = 0
            entry["rotate_note"] = f"{type(exc).__name__}: {exc}"
        try:
            p_status, p_headers = rotate_page(dump_cookie(jar))
            apply_set_cookie(jar, p_headers)
            entry["page_status"] = p_status
        except Exception as exc:
            entry["page_status"] = 0
            entry["page_note"] = f"{type(exc).__name__}: {exc}"

        after = dump_cookie(jar)
        entry["rotated"] = sorted(set(parse_cookie(after)) - set(parse_cookie(before))) or [
            k for k in parse_cookie(after)
            if parse_cookie(before).get(k) != parse_cookie(after)[k]
        ]
        write_account(db_path, acct["id"], after, "enabled", "")
        entry["ok"] = True
        report.append(entry)

        # 端到端校验：只在 cookie 真变了或距上次校验很久时做，避免白烧额度
        last_verify = int(prev.get("verified_at") or 0)
        if force or after != before or (now - last_verify) > VERIFY_MIN_INTERVAL:
            model = (env.get("WEB2API_CHAT_MODEL") or "gemini-4-hydrogen").strip()
            api_key = (env.get("WEB2API_KEY") or "").strip()
            if api_key:
                ok, detail = verify_end_to_end(model, api_key)
                entry["verify_ok"] = ok
                entry["verify_detail"] = detail
                if not ok:
                    entry["error"] = f"端到端校验失败：{detail}"

    dead_now = [e for e in report if e.get("alive") is False]
    alive_now = [e for e in report if e.get("ok")]

    def _labels(items):
        return "、".join(str(e.get("label") or e.get("id")) for e in items)

    if dead_now and prev.get("ok") is not False:
        changed_alert.append(
            f"Hakimi 网页端 cookie 失效（{_labels(dead_now)}）：agy 额度耗尽时无法接管，"
            f"去面板「网页反代」重新贴一份。"
        )
    if alive_now and prev.get("ok") is False:
        changed_alert.append(f"Hakimi 网页端 cookie 又活了（{_labels(alive_now)}），1PSIDTS 已轮换。")
    for e in report:
        if e.get("verify_ok") is True and prev.get("ok") is False:
            changed_alert.append(f"Hakimi 网页端接管可用：{e.get('verify_detail') or '已出字'}。")
        if e.get("verify_ok") is False:
            changed_alert.append(f"Hakimi 网页端探活通过但出字失败：{str(e.get('error') or '')[:140]}")

    # 只要有一个号活着就算正常；死号（历史遗留 / 未清理）不该把整体判成异常
    ok = any(e.get("ok") for e in report)
    state = {
        "checked_at": now,
        "ok": ok,
        "label": next((e.get("label") for e in report if e.get("ok")), prev.get("label")),
        "error": "" if ok else next((e.get("error") for e in report if e.get("error")), ""),
        "accounts": report,
        "verified_at": next((now for e in report if "verify_ok" in e), prev.get("verified_at") or 0),
    }
    save_status(state)
    for line in dict.fromkeys(changed_alert):
        sys.stderr.write(f"[keepalive] {line}\n")
        notify_admin(line)
    print(json.dumps(state, ensure_ascii=False)[:600])
    return 0  # 失败也算正常退出：状态走状态文件+QQ 告警，别让 systemd 记成 failed


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
