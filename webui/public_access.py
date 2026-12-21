"""Password gate for the Hakimi panel published through its own Cloudflare Tunnel."""

import argparse
from collections import deque
from hashlib import sha256, scrypt
from html import escape
import hmac
from http.cookies import SimpleCookie, CookieError
import ipaddress
import json
import secrets
from threading import Lock
from time import monotonic, time as now_epoch
from urllib.parse import parse_qs

import bot_env
from webui.server import PAGE, ROOT, SettingsHandler, ThreadingHTTPServer

COOKIE = "__Host-hakimi"
SESSION_LIFETIME = 12 * 60 * 60
REMEMBER_LIFETIME = 90 * 24 * 60 * 60
AUTH_PATH = ROOT / "data" / "public_webui_auth.json"
SESSIONS_PATH = ROOT / "data" / "public_webui_sessions.json"
FORM_TYPE = "application/x-www-form-urlencoded"

ACCOUNT_LINKS = b'<div class="account"><a href="/password">&#x4fee;&#x6539;&#x5bc6;&#x7801;</a><form method="post" action="/logout"><button type="submit">&#x9000;&#x51fa;&#x767b;&#x5f55;</button></form></div>'


def digest(password, salt):
    return scrypt(password.encode(), salt=bytes.fromhex(salt), n=32768, r=8, p=1, maxmem=64 << 20).hex()


def password_record(password):
    salt = secrets.token_hex(16)
    return {"salt": salt, "hash": digest(password, salt)}


def token_hash(token):
    return sha256(token.encode()).hexdigest()


class Auth:
    def __init__(self, path, sessions_path=SESSIONS_PATH):
        self.path = path
        self.sessions_path = sessions_path
        self.state = json.loads(path.read_text(encoding="utf-8"))
        self.sessions = self._load_sessions()
        self.failures = deque()
        self.lock = Lock()

    def _load_sessions(self):
        try:
            raw = json.loads(self.sessions_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return {}
        if not isinstance(raw, dict):
            return {}
        now = now_epoch()
        return {
            str(k): float(v)
            for k, v in raw.items()
            if isinstance(k, str) and isinstance(v, (int, float)) and v > now
        }

    def _save_sessions(self):
        now = now_epoch()
        alive = {k: v for k, v in self.sessions.items() if v > now}
        self.sessions = alive
        try:
            bot_env.atomic_write_text(
                self.sessions_path, json.dumps(alive) + "\n", mode=0o600
            )
        except OSError:
            pass

    def pending_setup(self):
        with self.lock:
            return "setup" in self.state

    def authorized(self, token):
        if not token:
            return False
        with self.lock:
            return self.sessions.get(token_hash(token), 0) > now_epoch()

    def logout(self, token):
        with self.lock:
            if token and self.sessions.pop(token_hash(token), None) is not None:
                self._save_sessions()

    def submit(self, ip, fields, operation, token):
        with self.lock:
            mono = monotonic()
            now = now_epoch()
            while self.failures and mono - self.failures[0][0] >= 300:
                self.failures.popleft()
            if len(self.failures) >= 60 or sum(addr == ip for _, addr in self.failures) >= 6:
                return 429, "尝试次数过多，请五分钟后再试。", "", 0

            pending = "setup" in self.state
            if operation == "password" and self.sessions.get(token_hash(token), 0) <= now:
                return 401, "登录已过期，请重新登录。", "", 0
            if (operation == "setup") != pending:
                return 409, "设置状态已更新，请重新打开登录页。", "", 0
            password = fields.get("password", "")
            code_ok = not pending or hmac.compare_digest(self.state["setup"], token_hash(fields.get("code", "").strip()))
            if not code_ok or not 1 <= len(password) <= 128 or not hmac.compare_digest(
                self.state["hash"], digest(password, self.state["salt"])
            ):
                self.failures.append((mono, ip))
                return (403 if operation == "password" else 401), "密码或设置码不正确。", "", 0

            if operation != "login":
                replacement = fields.get("new_password", "")
                if not 12 <= len(replacement) <= 128:
                    return 400, "新密码须为 12–128 个字符。", "", 0
                if replacement != fields.get("confirmation"):
                    return 400, "两次输入的新密码不一致。", "", 0
                if replacement == password:
                    return 400, "请输入与当前密码不同的新密码。", "", 0
                state = password_record(replacement)
                bot_env.atomic_write_text(self.path, json.dumps(state) + "\n", mode=0o600)
                self.state = state
                self.sessions.clear()
            remember = fields.get("remember") == "1"
            lifetime = REMEMBER_LIFETIME if (remember or operation != "login") else SESSION_LIFETIME
            session = secrets.token_urlsafe(32)
            self.sessions[token_hash(session)] = now + lifetime
            self._save_sessions()
            return 303, "", session, lifetime


def form(operation, message=""):
    setup = operation == "setup"
    change = operation != "login"
    title = {"setup": "首次设置", "password": "修改密码", "login": "登录"}[operation]
    heading = "Hakimi · " + title
    hint = "输入初始密码和一次性设置码，然后设置你自己的密码。" if setup else ""
    code = '<label>一次性设置码<input name="code" autocomplete="off" autocapitalize="none" spellcheck="false" required maxlength="128"></label>' if setup else ""
    replacement = ('<label>新密码<input name="new_password" type="password" autocomplete="new-password" '
                   'required minlength="12" maxlength="128"></label>'
                   '<label>再输一次新密码<input name="confirmation" type="password" autocomplete="new-password" '
                   'required minlength="12" maxlength="128"></label>') if change else ""
    remember_box = (
        '<label class="remember"><input type="checkbox" name="remember" value="1" checked>'
        '<span>记住此浏览器（90 天内 Cookie 免密直登，服务重启不失效）</span></label>'
    ) if operation == "login" else ""
    path = "/password" if operation == "password" else "/login"
    return f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<link rel="icon" type="image/png" href="/avatar.png">
<link rel="apple-touch-icon" href="/avatar.png">
<title>{heading}</title>
<style>
:root{{color-scheme:light dark;--bg:#f5f6f9;--surface:#fff;--subtle:#f1f3f7;--text:#111827;--muted:#4b5563;--line:#e3e7f0;--accent:#0066e6;--danger:#e11d48}}
@media(prefers-color-scheme:dark){{:root{{--bg:#050507;--surface:#0c0d11;--subtle:#13151c;--text:#f1f3f8;--muted:#9aa3b5;--line:#222633;--accent:#0070f3;--danger:#fb7185}}}}
*{{box-sizing:border-box}}body{{margin:0;min-height:100dvh;display:grid;place-items:center;padding:20px;background:var(--bg);color:var(--text);font:14px/1.6 'Inter','PingFang SC','Microsoft YaHei',system-ui,sans-serif}}
main{{width:100%;max-width:25rem;padding:28px 24px;background:var(--surface);border:1px solid var(--line);border-radius:14px;box-shadow:0 12px 32px rgba(0,0,0,.12)}}
.brand{{display:flex;align-items:center;gap:12px;margin-bottom:18px}}
.brand img{{width:40px;height:40px;border-radius:10px;object-fit:cover;border:1px solid var(--line)}}
h1{{margin:0;font-size:1.3rem;letter-spacing:-.02em}}p{{margin:0 0 12px;color:var(--muted);font-size:13px}}p:empty{{display:none}}
form{{display:grid;gap:14px}}
label{{display:grid;gap:6px;font-weight:600;font-size:13px}}
label.remember{{display:flex;align-items:center;gap:8px;font-weight:500;color:var(--muted);cursor:pointer}}
label.remember input{{width:16px;height:16px;min-height:0;accent-color:var(--accent);margin:0}}
input,button{{width:100%;min-height:42px;border-radius:8px;font:inherit;padding:9px 12px}}
input{{border:1px solid var(--line);background:var(--subtle);color:var(--text)}}
input:focus{{outline:none;border-color:var(--accent);box-shadow:0 0 0 3px rgba(0,112,243,.22)}}
button{{border:0;background:var(--accent);color:#fff;font-weight:600;cursor:pointer}}
a{{color:var(--accent);display:inline-block;margin-top:12px;font-size:13px;text-decoration:none}}[role=alert]{{color:var(--danger);font-weight:600}}
</style></head><body><main><div class="brand"><img src="/avatar.png" alt="Hakimi" width="40" height="40"><h1>{heading}</h1></div><p>{hint}</p><p role="alert">{escape(message)}</p>
<form method="post" action="{path}"><label>当前密码<input name="password" type="password"
autocomplete="current-password" required maxlength="128"></label>{code}{replacement}{remember_box}<button>{title}</button></form>
{('<a href="/">← 返回控制台</a>' if operation == "password" else '')}</main></body></html>'''.encode()


class PublicHandler(SettingsHandler):
    def reply(self, code, body, content_type="application/json", settings_revision=None, location=None, cookie=None, cookie_max_age=None):
        self.send_response(code)
        header_ct = content_type if content_type.startswith("image/") else f"{content_type}; charset=utf-8"
        self.send_header("Content-Type", header_ct)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Strict-Transport-Security", "max-age=31536000")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                         "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        if settings_revision is not None:
            self.send_header("X-Hakimi-Revision", settings_revision)
        if location is not None:
            self.send_header("Location", location)
        if cookie is not None:
            max_age = (cookie_max_age if cookie_max_age is not None else SESSION_LIFETIME) if cookie else 0
            self.send_header("Set-Cookie", f"{COOKIE}={cookie}; Path=/; Max-Age={max_age}; Secure; HttpOnly; SameSite=Strict")
        self.end_headers()
        self.wfile.write(body)

    def trusted_transport(self):
        if self.headers.get("Host") != self.server.hostname:
            self.error(421, "地址不正确。")
            return False
        if self.headers.get("X-Forwarded-Proto") != "https":
            if self.command == "GET":
                self.reply(308, b"", location=self.server.origin + "/")
            else:
                self.error(403, "请使用 HTTPS。")
            return False
        return True

    def session(self):
        try:
            cookie = SimpleCookie(self.headers.get("Cookie", "")).get(COOKIE)
        except CookieError:
            return ""
        return cookie.value if cookie else ""

    def allowed(self, write=False):
        if not self.trusted_transport():
            return False
        if write and not self.same_origin("application/json"):
            return False
        if self.server.auth.authorized(self.session()):
            return True
        if self.path.startswith("/api/"):
            self.error(401, "登录已过期，请重新登录。")
        else:
            self.reply(303, b"", location="/login")
        return False

    def same_origin(self, content_type):
        if self.headers.get("Origin") != self.server.origin or self.headers.get_content_type() != content_type:
            self.error(403, "请从 Hakimi 设置页提交请求。")
            return False
        return True

    def login_operation(self):
        return "setup" if self.server.auth.pending_setup() else "login"

    def do_GET(self):
        if self.path in ("/avatar.png", "/favicon.ico"):
            if self.trusted_transport():
                avatar = PAGE / "avatar.png"
                if avatar.is_file():
                    self.reply(200, avatar.read_bytes(), "image/png")
                else:
                    self.error(404, "页面不存在。")
        elif self.path == "/login":
            if self.trusted_transport():
                self.reply(200, form(self.login_operation()), "text/html")
        elif self.path == "/password":
            if self.allowed():
                self.reply(200, form("password"), "text/html")
        elif self.path == "/":
            if self.allowed():
                body = (PAGE / "index.html").read_bytes().replace(b"<!-- public-account -->", ACCOUNT_LINKS)
                self.reply(200, body, "text/html")
        else:
            super().do_GET()

    def do_POST(self):
        if self.path not in ("/login", "/password", "/logout"):
            super().do_POST()
            return
        if not self.trusted_transport() or not self.same_origin(FORM_TYPE):
            return
        token = self.session()
        if self.path == "/logout":
            self.server.auth.logout(token)
            self.reply(303, b"", location="/login", cookie="")
            return
        try:
            ip = str(ipaddress.ip_address(self.headers["CF-Connecting-IP"]))
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 8192:
                raise ValueError
            fields = {key: values[0] for key, values in parse_qs(
                self.rfile.read(length).decode(), max_num_fields=6, strict_parsing=True
            ).items()}
        except (ValueError, KeyError):
            self.error(400, "请求格式不正确。")
            return
        operation = self.login_operation() if self.path == "/login" else "password"
        status, message, cookie, lifetime = self.server.auth.submit(ip, fields, operation, token)
        if status == 303:
            self.reply(303, b"", location="/", cookie=cookie, cookie_max_age=lifetime)
        elif status == 409 or (status == 401 and operation == "password"):
            self.reply(303, b"", location="/login")
        else:
            self.reply(status, form(operation, message), "text/html")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--hostname", required=True)
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()
    with ThreadingHTTPServer(("127.0.0.1", args.port), PublicHandler) as server:
        server.hostname = args.hostname
        server.origin = "https://" + args.hostname
        server.auth = Auth(AUTH_PATH)
        server.serve_forever()


if __name__ == "__main__":
    main()
