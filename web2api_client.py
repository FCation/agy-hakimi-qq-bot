#!/usr/bin/env python3
"""Minimal client for the local Gemini *web-end* proxy (gemini-web2api-go).

Why this exists
---------------
Hakimi's chat and background memory normally spend Antigravity quota through the
`agy` CLI. The same work can be served by the Gemini web endpoint
(gemini.google.com) through the OpenAI-compatible proxy on 127.0.0.1:8083,
which spends the Google AI subscription's *web* quota instead.

Switching is per-backend and off by default:
    MEMORY_BACKEND=agy|web
    CHAT_BACKEND=agy|web
With `agy` (the default) nothing in this module runs, so behaviour is identical
to before it was added.

Only stdlib is used. All failures raise Web2ApiError so callers can fall back or
report a quota/transport problem instead of silently returning empty output.
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import bot_env

ROOT = Path(__file__).resolve().parent
ENV_PATH = ROOT / "bot.env"

DEFAULT_MODEL = "gemini-4-hydrogen"
DEFAULT_TIMEOUT = 90.0
RETRY_STATUSES = {429, 502, 503, 504}
RETRY_DELAY_SEC = 6.0
MAX_RETRIES = 1

JSON_INSTRUCTION = (
    "你是结构化抽取器。只输出一个 JSON 对象，不要输出解释、前后缀或 markdown 代码块。\n"
    "输出必须严格符合下面的 JSON Schema：\n"
)


class Web2ApiError(RuntimeError):
    """Raised when the web-end proxy cannot serve the request."""


def _env() -> dict[str, str]:
    try:
        return bot_env.parse_file(ENV_PATH)
    except Exception:
        return {}


def backend(kind: str = "memory") -> str:
    """Legacy accessor kept for callers that still ask which side is primary.

    The proxy is now a quota fallback, not a primary backend, so `agy` is
    answered whenever MEMORY_BACKEND is unset.
    """
    key = "CHAT_BACKEND" if str(kind).lower() == "chat" else "MEMORY_BACKEND"
    value = (_env().get(key) or "agy").strip().lower()
    return "web" if value == "web" else "agy"


TAKEOVER_KEY = "WEB_TAKEOVER"


def fallback_enabled() -> bool:
    """agy 额度耗尽时是否允许网页反代接管（热读 bot.env 的 WEB_TAKEOVER）。"""
    env = _env()
    raw = str(env.get(TAKEOVER_KEY) or "").strip().lower()
    if not raw:
        raw = str(env.get("MEMORY_WEB_FALLBACK") or "").strip().lower()
    return raw in {"1", "true", "yes", "on", "enabled"}


def model_for(kind: str = "memory") -> str:
    key = "WEB2API_CHAT_MODEL" if str(kind).lower() == "chat" else "WEB2API_MEMORY_MODEL"
    return (_env().get(key) or DEFAULT_MODEL).strip() or DEFAULT_MODEL


def endpoint() -> tuple[str, str]:
    env = _env()
    base = (env.get("WEB2API_URL") or "").strip().rstrip("/")
    key = (env.get("WEB2API_KEY") or "").strip()
    if not base:
        raise Web2ApiError("WEB2API_URL 未配置")
    return base, key


def _post(path: str, payload: dict[str, Any], timeout: float) -> tuple[int, str]:
    base, key = endpoint()
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(base + path, data=body, method="POST", headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise Web2ApiError(f"连不上网页端反代：{exc}") from exc


def chat(
    prompt: str,
    *,
    kind: str = "memory",
    model: str | None = None,
    system: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    max_tokens: int | None = None,
) -> dict[str, Any]:
    """One non-streaming completion. Returns {text, model, usage, elapsed_ms}."""
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": str(prompt)})
    payload: dict[str, Any] = {
        "model": model or model_for(kind),
        "messages": messages,
        "stream": False,
    }
    if max_tokens:
        payload["max_tokens"] = int(max_tokens)

    last_error = ""
    for attempt in range(MAX_RETRIES + 1):
        started = time.monotonic()
        status, text = _post("/v1/chat/completions", payload, float(timeout))
        elapsed_ms = int((time.monotonic() - started) * 1000)
        if status == 200:
            try:
                data = json.loads(text)
            except json.JSONDecodeError as exc:
                raise Web2ApiError(f"反代返回的不是 JSON：{text[:200]}") from exc
            choices = data.get("choices") or []
            content = ""
            if choices:
                content = ((choices[0] or {}).get("message") or {}).get("content") or ""
            return {
                "text": content,
                "model": data.get("model") or payload["model"],
                "usage": data.get("usage") or {},
                "elapsed_ms": elapsed_ms,
            }
        last_error = f"HTTP {status}: {text[:300]}"
        if status in RETRY_STATUSES and attempt < MAX_RETRIES:
            time.sleep(RETRY_DELAY_SEC)
            continue
        raise Web2ApiError(last_error)
    raise Web2ApiError(last_error or "未知错误")


_BLOCK = re.compile(r"```(?:json)?\s*(.+?)\s*```", re.S)


def _parse_json(text: str) -> dict[str, Any] | None:
    text = (text or "").strip()
    if not text:
        return None
    candidate = text
    match = _BLOCK.search(text)
    if match:
        candidate = match.group(1).strip()
    try:
        value = json.loads(candidate)
        return value if isinstance(value, dict) else None
    except json.JSONDecodeError:
        pass
    start = candidate.find("{")
    if start < 0:
        return None
    decoder = json.JSONDecoder()
    try:
        value, _end = decoder.raw_decode(candidate[start:])
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def json_completion(
    prompt: str,
    schema: str | dict[str, Any],
    *,
    kind: str = "memory",
    model: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    usage_meta: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Ask the web backend for one JSON object matching `schema`.

    The web endpoint has no `--json-schema` flag, so the schema is delivered as
    an instruction and the reply is parsed defensively (code fences, prefixes).
    """
    schema_text = schema if isinstance(schema, str) else json.dumps(schema, ensure_ascii=False)
    result = chat(
        JSON_INSTRUCTION + str(schema_text).strip() + "\n\n---\n\n" + str(prompt),
        kind=kind,
        model=model,
        timeout=timeout,
    )
    payload = _parse_json(result.get("text") or "")
    _record_usage(result, kind=kind, usage_meta=usage_meta)
    return payload


def _record_usage(result: dict[str, Any], *, kind: str, usage_meta: dict[str, Any] | None) -> None:
    """Best-effort token accounting; never let bookkeeping break a job."""
    try:
        import token_usage  # local module; optional
    except Exception:
        return
    usage = result.get("usage") or {}
    prompt_tokens = usage.get("prompt_tokens") or 0
    completion_tokens = usage.get("completion_tokens") or 0
    if not prompt_tokens and not completion_tokens:
        return
    meta = usage_meta if isinstance(usage_meta, dict) else {}
    try:
        token_usage.record_usage(
            usage={
                "input_tokens": prompt_tokens,
                "output_tokens": completion_tokens,
                "thought_tokens": 0,
                "context_used": usage.get("total_tokens") or prompt_tokens + completion_tokens,
            },
            session_key=str(meta.get("session_key") or ""),
            chat_key=str(meta.get("chat_key") or ""),
            is_group=meta.get("is_group"),
            group_id=str(meta.get("group_id") or ""),
            dm_user_id=str(meta.get("dm_user_id") or ""),
            sender_id=str(meta.get("sender_id") or ""),
            sender_name=str(meta.get("sender_name") or ""),
            source=str(meta.get("source") or ("chat_web" if kind == "chat" else "memory_extract")),
            model=str(result.get("model") or ""),
            thought_level="",
            duration_ms=int(result.get("elapsed_ms") or 0),
        )
    except Exception:
        return
