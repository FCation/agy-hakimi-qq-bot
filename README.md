# Hakimi QQ Bot（Antigravity CLI + OneBot 11）

一个基于 **Antigravity CLI (`agy` ACP)**、`cc-connect` 与 **OneBot 11（SnowLuma / NapCat）** 的可移植 QQ 群聊 AI 机器人与可视化 WebUI 控制台。

项目几乎零第三方 Python 依赖（除图片渲染模块需要 `Pillow` 外，全部基于 Python 3.9+ 标准库），支持 **Windows / Linux / macOS** 开箱部署。

---

## 核心特性

- **三层队列消息守卫（`onebot-ws-guard.py`）**：
  - `priority_queues`（`@`/引用/叫名字/私聊） > `poke_queues`（戳一戳独立车道） > `sampled_queues`（群聊随缘插话）。
  - 排队期间自动合并同一发送者连续纯文本消息，防刷屏、防漏回、支持复读与轻量本地互动。
- **长期记忆引擎（`memory_engine/`）**：
  - 支持用户画像、群聊情景记忆、连续性上下文召回、夜间自动整理归档（Sleep Cycle）与可选向量检索。
- **智能表情包系统（`media_tools.py` + `qq_actions.py`）**：
  - 多模态审图收图（动图自动拼关键帧）、`SHA256` 去重、自主打标签与自然语言语义检索发图；WebUI 配套可视化画廊与在线编辑。
- **AI 绘图与改图多账号池（`codex_image_gen.py`）**：
  - 可选集成官方 Codex OAuth 多账号轮询与故障冷却，后台异步出图不阻塞群聊；内置模块化角色参考图（`data/hakimi_refs/`）。
- **可视化群聊排行榜（`rank_cards.py`）**：
  - 4 套 2x 超采样高清卡片：水群龙王榜（`chat`）、揉耳朵榜（`poke`）、夜猫子修仙榜（`night`）、斗图大户榜（`media`）。
- **实时统计与互动动作（`bot_stats.py` / `qq_actions.py` / `qq_faces.py` / `guess_game.py`）**：
  - 支持实时统计查询、100+ QQ 小黄脸双向适配、戳一戳轻回复池、自愿禁言、群管动作权限矩阵、音游猜曲小游戏。
- **响应式 WebUI 控制面板（`webui/`）**：
  - 本地控制台（`127.0.0.1:8766`）+ 可选密码保护公网反代（`webui/public_access.py`，90 天持久化 Cookie + 严格 Host/CSP 校验）。
- **细粒度沙盒隔离**：
  - 管理员私聊在 `workspace/` 运行；群聊与非管理员私聊隔离在 `chat-sandbox/` 或 `chat-sandbox-custom/`，防止越权访问宿主文件。

---

## 运行架构

```text
QQ 客户端
  └─ OneBot 11 协议端 (SnowLuma / NapCat, 127.0.0.1:3000 HTTP & :3001 WS)
       └─ onebot-ws-guard.py (127.0.0.1:3002 消息排队 / 过滤 / 合并)
            └─ cc-connect (会话与权限调度)
                 └─ agy-acp-wrapper.py (上下文 / 长期记忆 / QQ动作 / 沙盒隔离)
                      └─ Antigravity CLI (agy acp)
```

---

## 环境要求

1. **Python 3.9+**（推荐 3.10+）与 `Pillow`：
   ```bash
   pip install -r requirements.txt
   ```
2. **Antigravity CLI (`agy`)**：已安装并完成登录（执行 `agy --version` 可正常输出）。
3. **`cc-connect`**：已安装并在 `PATH` 中（负责连接 OneBot WS 与 ACP）。
4. **OneBot 11 协议端**（任选其一，默认监听本机 `3000` HTTP / `3001` WS）：
   - **SnowLuma**：可使用 `deploy/docker-compose.snowluma.yml` 或 `deploy/systemd/hakimi-snowluma.service.tpl`
   - **NapCatQQ**：运行 `setup_wizard.py` 会自动生成 `docker-compose.napcat.yml` 与 `napcat/config/` 配置
5. **可选组件**：
   - 排行榜中文字体：Linux 建议安装 `fonts-noto-cjk`（Noto Sans CJK SC）
   - AI 绘图账号池：需 Node.js + `@openai/codex`（可安装到 `.tools/codex-pkg` 或全局 `codex`）

---

## 快速开始

### 1. 安装依赖

```bash
pip install -r requirements.txt
```

### 2. 初始化配置

运行交互式向导（会自动生成强随机 Token、`bot.env`、`config.toml`、`chat-sandbox-custom/.agents/hooks.json` 并同步沙盒人设）：

- **Windows**：双击 `1-初始化配置.bat`
- **Linux / macOS**：
  ```bash
  chmod +x scripts/*.sh
  ./scripts/setup.sh
  ```
- **非交互式（自动化部署）**：
  ```bash
  python3 setup_wizard.py --non-interactive \
    --bot-qq 1000000000 \
    --admin-qq 2000000000 \
    --bot-name 哈基米
  ```

> 如需手动配置，可参考根目录的 `bot.env.example`、`config.toml.example` 与 `network.env.example`。

### 3. 启动 OneBot 11 协议端

先启动你的 SnowLuma 或 NapCatQQ 并扫码登录机器人 QQ（确保 OneBot HTTP `127.0.0.1:3000`、WS `127.0.0.1:3001` 与 `bot.env` 中的 `NAPCAT_TOKEN` 一致）。

使用 Docker 启动 SnowLuma 示例：
```bash
docker compose -f deploy/docker-compose.snowluma.yml up -d
```

### 4. 启动机器人与 WebUI

- **Windows**：
  - 双击 `2-启动.bat` 启动机器人
  - 双击 `4-启动WebUI.bat` 打开本地控制台（`http://127.0.0.1:8766/`）
  - 双击 `3-停止.bat` 停止机器人
- **Linux / macOS**：
  ```bash
  ./scripts/start.sh
  ./scripts/start-webui.sh
  ```

### 5. Linux Systemd 常驻部署（推荐）

```bash
chmod +x deploy/systemd/install-systemd.sh
PUBLIC_HOSTNAME=bot.example.com ./deploy/systemd/install-systemd.sh
systemctl --user enable --now hakimi-bot.service hakimi-webui.service
```

---

## 可选功能说明

### 公网安全访问 WebUI
```bash
python3 -m webui.public_access --hostname bot.example.com --port 8767
```
首次访问会引导设置管理员密码，会话采用 90 天持久化 HttpOnly Cookie，内置 Host 校验与严格 CSP，适合配合 Cloudflare Tunnel 或 Nginx 反代使用。

### AI 绘图多账号池（Codex OAuth）
在 WebUI「媒体与表情包」页签粘贴 Refresh Token / `auth.json`，或在终端运行：
```bash
python3 codex_image_gen.py login plus-1
```
角色参考图位于 `data/hakimi_refs/`，可按需替换为你自己的角色设定图。

### 网页端反代兜底（可选）
参见 [web2api-README.md](web2api-README.md)。默认关闭（`WEB_TAKEOVER=false`），仅在 `agy` 额度耗尽时按需接管。

---

## 目录结构

```text
.
├── agy-acp-wrapper.py      # ACP 协议包装层、人设/记忆/动作注入
├── onebot-ws-guard.py      # OneBot WS 守护代理与三层消息队列
├── bot_runner.py           # 统一进程启停管理
├── setup_wizard.py         # 跨平台初始化向导
├── bot_permissions.py      # 群管与功能权限矩阵
├── qq_actions.py           # [[QQ:...]] 动作解析与执行
├── media_tools.py          # 表情包审核、去重与语义库
├── codex_image_gen.py      # Codex OAuth AI 绘图多账号池
├── rank_cards.py           # Pillow 高清群聊排行榜卡片
├── bot_stats.py            # 实时统计查询
├── memory_engine/          # 长期记忆与睡眠整理引擎
├── plugins/                # 可插拔上下文与行为插件
├── webui/                  # 本地控制面板与公网认证反代
├── workspace/              # 管理员工作区与主 GEMINI.md 人设
├── chat-sandbox/           # 群聊/非管理员隔离沙盒
├── chat-sandbox-custom/    # 精简聊天 Agent 沙盒配置
├── data/                   # 静态默认配置与角色参考图（运行态库已忽略）
├── scripts/                # Linux/macOS 启停脚本
└── deploy/                 # Systemd 模板与 Docker Compose
```

---

## 安全提醒

- 切勿提交或分享包含真实 Token、QQ 号、Cookie 的 `bot.env`、`config.toml`、`network.env`、`data/*.db`、`data/codex-accounts/` 与 `data/public_webui_*.json`（均已在 `.gitignore` 中排除）。
- 建议将 `cc-connect` 管理端口（默认 `9820`）通过防火墙限制为仅本机访问。
- 如需自定义机器人性格，编辑 `workspace/GEMINI.md` 后重启（或直接在 WebUI 内编辑保存）即可自动同步至沙盒。
