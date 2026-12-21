"""验证「额度耗尽兜底」决策逻辑，不产生任何真实模型调用。"""

import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parent
sys.path.insert(0, str(PROJECT))

import bot_env
import memory_engine.consolidate as c
import web2api_client as w

ENV = PROJECT / "bot.env"


def set_flag(value: str) -> None:
    lines = ENV.read_text(encoding="utf-8").splitlines()
    out = [f"MEMORY_WEB_FALLBACK={value}" if line.startswith("MEMORY_WEB_FALLBACK=") else line
           for line in lines]
    ENV.write_text("\n".join(out) + "\n", encoding="utf-8")


calls = {"web": 0}

# 替身：native 永远失败，web 永远成功，两者都不联网
def fake_native(prompt, schema, model=None, effort=None, timeout=90.0, usage_meta=None):
    return None


def fake_web(prompt, schema, kind="memory", model=None, timeout=90.0, usage_meta=None):
    calls["web"] += 1
    return {"from": "web"}


c._call_agy_json_native = fake_native
w.json_completion = fake_web

results = []

# 1) 兜底关闭 + 额度耗尽 → 不应调 web
set_flag("false")
c._set_last_agy_error({"error": "quota_paused"})
results.append(("关闭+额度耗尽", c.call_agy_json("p", {"a": 1}), calls["web"]))

# 2) 兜底开启 + 额度耗尽 → 应调 web 一次
set_flag("true")
c._set_last_agy_error({"error": "quota_paused"})
calls["web"] = 0
results.append(("开启+额度耗尽", c.call_agy_json("p", {"a": 1}), calls["web"]))

# 3) 兜底开启 + 非额度错误 → 不应调 web
calls["web"] = 0
c._set_last_agy_error({"error": "timeout"})
results.append(("开启+超时错误", c.call_agy_json("p", {"a": 1}), calls["web"]))

# 4) 兜底开启 + 主链路成功 → 不应调 web
def fake_ok(prompt, schema, model=None, effort=None, timeout=90.0, usage_meta=None):
    return {"from": "agy"}


c._call_agy_json_native = fake_ok
calls["web"] = 0
results.append(("开启+主链路成功", c.call_agy_json("p", {"a": 1}), calls["web"]))

set_flag("false")

ok = True
for name, payload, web_calls in results:
    print(f"{name}: payload={payload} web_calls={web_calls}")
expected = [
    ("关闭+额度耗尽", None, 0),
    ("开启+额度耗尽", {"from": "web"}, 1),
    ("开启+超时错误", None, 0),
    ("开启+主链路成功", {"from": "agy"}, 0),
]
for (name, payload, web_calls), (ename, epayload, ecalls) in zip(results, expected):
    if payload != epayload or web_calls != ecalls:
        ok = False
        print(f"MISMATCH {name}: got {payload}/{web_calls} want {epayload}/{ecalls}")

print("flag restored:", [l for l in ENV.read_text(encoding="utf-8").splitlines()
                         if l.startswith("MEMORY_WEB_FALLBACK=")])
print("ALL PASS" if ok else "FAILED")
sys.exit(0 if ok else 1)
