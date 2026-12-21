"""Allow agy to run only public web search, during a granted QQ turn."""

import json
import os
from pathlib import Path
import re
import shlex
import sys

import bot_env

SETTING = "AGY_CHAT_WEB_SEARCH"
GRANT_ENV = "HAKIMI_AGY_SEARCH_GRANT"
TOOL_NAME = "search_web"

_SEARCH_REQUEST = re.compile(
    r"联网(?:查|搜|核实)?|上网(?:查|搜)|网上(?:查|搜)|搜索|检索|查(?:一下|一查|查|证)|"
    r"搜(?:一下|一搜|搜)|核实|找(?:一下|找).{0,16}(?:资料|来源|出处)|"
    r"(?:最新|现在|目前|实时|今天|今日).{0,12}(?:版本|价格|新闻|汇率|天气|股价|消息)|"
    r"\b(?:look up|search (?:for|the web)|fact[- ]check)\b",
    re.I,
)
_NO_SEARCH = re.compile(r"(?:不(?:必|要|用)|别|禁止|无需)\s*(?:联网|上网|查|搜|检索|核实)|\b(?:don.t|do not|no need to) (?:search|look up)\b", re.I)


_QUESTION = re.compile(
    r"[?？]|请问|什么|为何|为什么|为啥|怎么|如何|哪(?:个|些|里|年|天|款)|"
    r"何时|何处|是谁|多少|是不是|是否|有没有|吗[。！!\s]*$|"
    r"\b(?:what|who|where|when|why|how|which)\b",
    re.I,
)

PROACTIVE_GUIDANCE = (
    "[本轮联网: 用户不必说「帮我搜」。遇到时效性事实、版本或公告、"
    "来源核对，或缺少关键且公开可核实的事实时，先主动用 search_web 查证再回答。"
    "闲聊、创作、常识和仅基于已提供材料能回答的问题不搜索。优先查官方或一手来源；"
    "查不到就明说。只用公开关键词，不发送聊天记录、个人信息或凭据。]"
)


def requested(text, *, proactive=False):
    return not _NO_SEARCH.search(text) and bool(
        _SEARCH_REQUEST.search(text) or (proactive and _QUESTION.search(text))
    )


def install_hook(sandbox):
    hooks = Path(sandbox) / ".agents" / "hooks.json"
    hooks.parent.mkdir(parents=True, exist_ok=True)
    command = shlex.join([sys.executable, str(Path(__file__).resolve())])
    spec = {"hakimi": {"PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": command}]}]}}
    bot_env.atomic_write_text(hooks, json.dumps(spec) + "\n")


def is_search_update(update, seen):
    call_id = update.get("toolCallId")
    if update["sessionUpdate"] == "tool_call":
        if (
            update.get("kind") != "search"
            or not update.get("title", "").endswith('" on Web')
            or set(update.get("rawInput", {})) != {"query"}
        ):
            return False
        seen.add(call_id)
    return call_id in seen


def decision(event):
    if event["toolCall"]["name"] == TOOL_NAME:
        grant = Path(os.environ[GRANT_ENV])
        try:
            allowed = grant.read_text() == event["conversationId"]
        except FileNotFoundError:
            allowed = False
        if allowed:
            return {"decision": "auto_approve"}
    return {"decision": "deny", "reason": "Tool not permitted for this QQ turn."}


if __name__ == "__main__":
    print(json.dumps(decision(json.load(sys.stdin))))
