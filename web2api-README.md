# 网页端反代（gemini-web2api-go）—— 额度耗尽兜底（可选模块）

反代**不是主链路**。平时聊天和后台记忆都照旧走 Antigravity（`agy`），只有在
`agy` 报额度耗尽（`quota_paused`）时，打开开关才会让**这一次任务**改用
gemini.google.com 的网页端额度重试或接管。

## 可选部署参考

| 项目 | 说明 |
|---|---|
| 二进制 | `gemini-web2api-go`（需自行下载对应平台版本，监听 `127.0.0.1:8083`） |
| 配置路径 | 默认读取 `WEB2API_CONFIG_PATH`（默认 `./data/web2api/config.json`） |
| 代理出口 | 如需代理出网，设置 `WEB2API_PROXY_HOST` / `WEB2API_PROXY_PORT`（默认 `127.0.0.1:7890`） |
| 客户端 | `web2api_client.py` / `web2api_keepalive.py` |
| 面板 | WebUI「网页反代」页签：`/api/settings/webproxy`、`/api/webproxy/{status,cookie,test}` |

## 配置项（`bot.env`）

```env
WEB_TAKEOVER=false
WEB2API_URL=http://127.0.0.1:8083
WEB2API_KEY=your-web2api-key
WEB2API_ADMIN_TOKEN=your-web2api-admin-token
WEB2API_MEMORY_MODEL=gemini-4-hydrogen
WEB2API_CHAT_MODEL=gemini-4-hydrogen
MEMORY_MODEL=gemini-4-hydrogen
```

## 触发逻辑

1. 主链路始终优先调用 `agy`。
2. 仅在判定额度耗尽（`quota_paused`）且开关开启时才走网页反代。
3. 未填 Cookie 时仅支持匿名档；填写 Cookie 后可使用订阅档位，配合 `web2api_keepalive.py` 定时轮换 `__Secure-1PSIDTS`。
