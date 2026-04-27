# Agent Gateway

飞书 ↔ 本地 AI Agent 双向通信网关。通过飞书机器人远程控制本地的 Claude Code 和 Codex CLI，支持会话管理、处理状态标记和完整回复推送。

## 功能特性

- **双向通信**：从飞书发消息 → 本地 Agent 处理 → 完整回复推送到飞书
- **多 Agent 支持**：Claude Code 和 Codex CLI，可随时切换
- **会话管理**：新建、切换、恢复历史会话
- **处理状态**：Hermes 式 Reaction（Typing = 处理中，CrossMark = 失败）
- **通知去重**：网关管理的会话自动抑制飞书通知，本地会话不受影响
- **长消息分片**：自动拆分超过 8000 字符的回复
- **后台服务**：systemd user service，开机自启

## 架构

```
┌──────────┐    WebSocket     ┌─────────────────────────┐
│  飞书 App │ ←──────────────→ │  agent-gateway (Python)  │
└──────────┘                   │                         │
                               │  FeishuAdapter          │
                               │    ↕                    │
                               │  SessionManager         │
                               │    ↕                    │
                               │  AgentInvoker           │
                               │    ↕                    │
                               │  Claude / Codex CLI     │
                               └─────────────────────────┘
```

核心能力蒸馏自 [Hermes Agent](https://github.com/nicepkg/hermes-agent) 的飞书适配器（消息收发、Reaction 管理、去重、分片），简化为轻量级网关。

## 前置要求

- Python 3.10+
- [Claude Code CLI](https://docs.anthropic.com/en/docs/claude-code) 和/或 [Codex CLI](https://github.com/openai/codex) 已安装并可用
- 飞书开放平台创建的自建应用（机器人）

## 快速安装

```bash
# 1. 克隆仓库
git clone https://github.com/YUXSUN/agent-gateway.git ~/.agent-gateway

# 2. 运行安装脚本
cd ~/.agent-gateway
bash install.sh
```

安装脚本会自动：
- 安装 Python 依赖
- 创建配置文件模板
- 注册 systemd 用户服务

## 配置

### 1. 飞书机器人配置

前往 [飞书开放平台](https://open.feishu.cn/app) 创建自建应用：

1. **添加应用能力** → 机器人
2. **权限管理** → 开通以下权限：
   - `im:message` — 获取与发送单聊、群聊消息
   - `im:message:send_as_bot` — 以应用身份发送消息
   - `im:resource` — 获取消息中的资源文件
3. **事件订阅** → 添加事件：
   - `im.message.receive_v1` — 接收消息
4. **记录凭证**：
   - App ID（`cli_xxxxx`）
   - App Secret

### 2. 填写本地配置

```bash
# 复制模板
cp config.yaml config.local.yaml

# 编辑，填入你的飞书凭证和工作目录
vim config.local.yaml
```

`config.local.yaml` 示例：

```yaml
feishu:
  app_id: "cli_a92be8532fb95cca"        # 你的飞书 App ID
  app_secret: "your_app_secret_here"     # 你的飞书 App Secret
  base_url: "https://open.feishu.cn"
  allowed_users:                         # 允许的用户 open_id
    - "ou_xxxxxxxxxxxxxxxxx"

agents:
  claude:
    command: "claude"
    default_args: ["--print", "--dangerously-skip-permissions"]
    default_cwd: "/home/yourname/projects"  # 你的项目工作目录
    timeout: 300
  codex:
    command: "codex"
    exec_subcommand: "exec"
    default_args: ["--full-auto"]
    default_cwd: "/home/yourname/projects"
    timeout: 300

gateway:
  log_level: "INFO"
  log_file: "~/.agent-gateway/logs/gateway.log"
  sessions_file: "~/.agent-gateway/sessions.json"
  max_message_length: 8000
  reaction_typing: "Typing"
  reaction_failure: "CrossMark"
```

### 3. 获取你的 open_id

```bash
# 运行飞书 setup 脚本，然后给机器人发一条任意消息
python3 ~/.agent-gateway/setup_feishu.py
```

脚本会自动捕获并缓存你的 `open_id`。

> **注意**：`config.yaml` 是公开模板（已提交 Git），`config.local.yaml` 包含你的敏感信息（已被 `.gitignore` 忽略）。

## 使用方式

### 启动 / 停止服务

```bash
# 启动
systemctl --user start agent-gateway

# 查看状态
systemctl --user status agent-gateway

# 查看日志
tail -f ~/.agent-gateway/logs/gateway.log

# 停止
systemctl --user stop agent-gateway
```

### 飞书命令

在飞书中私聊机器人，发送以下命令：

| 命令 | 说明 |
|------|------|
| `/new claude [目录]` | 新建 Claude Code 会话 |
| `/new codex [目录]` | 新建 Codex 会话 |
| `/switch claude` | 切换到 Claude 会话 |
| `/switch codex` | 切换到 Codex 会话 |
| `/sessions` | 查看当前活跃会话 |
| `/history` | 查看历史会话列表 |
| `/resume <会话ID>` | 恢复指定历史会话 |
| `/stop` | 中断当前处理 |
| `/status` | 查看网关状态 |
| `/help` | 显示帮助 |
| `直接发消息` | 发送到当前活跃会话 |

### 使用示例

```
用户: /new claude ~/myproject
机器人: 已创建 claude 会话
  工作目录: ~/myproject
  发送消息即可开始对话。

用户: 帮我看看 src/main.py 有什么问题
机器人: [Typing Reaction]
        ...Agent 处理中...
        [完整回复，包含代码分析和建议]

用户: /switch codex
机器人: 已切换到 codex
  会话: xxx
  工作目录: ~/myproject

用户: 运行测试
机器人: [Codex 执行测试的完整输出]
```

## 通知去重

如果你已经配置了 Claude Code / Codex 的完成通知脚本（发送到飞书），Agent Gateway 会自动去重：

- **网关管理的会话**：只有网关的完整回复，不会触发通知脚本的飞书通知
- **本地终端会话**：通知脚本正常工作，不受影响

去重机制：网关将活跃会话 ID 写入 `~/.agent-gateway/active_sessions.json`，通知脚本按会话 ID 精确匹配后跳过飞书通知。

如果需要集成通知去重，参考本项目中的通知脚本逻辑，在你的 `~/.bin/claude_notifier.py` 和 `~/.bin/codex_notifier.py` 中添加 `active_sessions.json` 检查。

## 项目结构

```
~/.agent-gateway/
├── gateway.py              # 主入口：命令解析、消息路由
├── feishu_adapter.py       # 飞书 WebSocket 连接、Reaction 管理
├── session_manager.py      # 会话创建/切换/恢复
├── agent_invoker.py        # Claude/Codex CLI 调用封装
├── config.yaml             # 配置模板（公开）
├── config.local.yaml       # 本地配置（敏感，不提交）
├── requirements.txt        # Python 依赖
├── install.sh              # 安装脚本
├── setup_feishu.py         # 飞书 open_id 获取工具
├── sessions.json           # 会话数据（运行时生成）
├── active_sessions.json    # 活跃会话状态（运行时生成）
└── logs/                   # 日志目录
```

## 常见问题

### 飞书消息没有回复

1. 检查网关服务是否运行：`systemctl --user status agent-gateway`
2. 检查日志：`tail -20 ~/.agent-gateway/logs/gateway.log`
3. 确认飞书应用已发布，机器人可用
4. 确认 `config.local.yaml` 中的 `allowed_users` 包含你的 open_id

### Agent 调用失败

1. 确认 `claude` 和 `codex` 命令在终端可用
2. 检查工作目录路径是否正确
3. Claude Code 首次使用需要认证：`claude auth`

### 通知重复

1. 确认通知脚本中有 `active_sessions.json` 检查逻辑
2. 检查 `~/.agent-gateway/active_sessions.json` 是否正确更新

## 许可证

MIT License
