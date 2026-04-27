#!/usr/bin/env bash
# Agent Gateway 安装脚本
# 用法: bash install.sh

set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
GATEWAY_DIR="$SCRIPT_DIR"

echo "=========================================="
echo "  Agent Gateway 安装"
echo "=========================================="

# 1. 检查 Python
echo ""
echo "[1/5] 检查 Python..."
if ! command -v python3 &>/dev/null; then
    echo "错误: 未找到 python3，请先安装 Python 3.10+"
    exit 1
fi
PYTHON_VERSION=$(python3 -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")
echo "  Python 版本: $PYTHON_VERSION"

# 2. 安装依赖
echo ""
echo "[2/5] 安装 Python 依赖..."
pip3 install --break-system-packages -q lark-oapi pyyaml websockets 2>/dev/null || \
pip3 install -q lark-oapi pyyaml websockets 2>/dev/null || \
pip install -q lark-oapi pyyaml websockets
echo "  依赖安装完成"

# 3. 检查 Agent CLI
echo ""
echo "[3/5] 检查 Agent CLI..."
FOUND_AGENTS=()
if command -v claude &>/dev/null; then
    FOUND_AGENTS+=("Claude Code")
    echo "  ✓ Claude Code: $(which claude)"
else
    echo "  ✗ Claude Code: 未安装"
fi
if command -v codex &>/dev/null; then
    FOUND_AGENTS+=("Codex CLI")
    echo "  ✓ Codex CLI: $(which codex)"
else
    echo "  ✗ Codex CLI: 未安装"
fi

if [ ${#FOUND_AGENTS[@]} -eq 0 ]; then
    echo ""
    echo "警告: 未找到任何 Agent CLI。请至少安装一个："
    echo "  Claude Code: https://docs.anthropic.com/en/docs/claude-code"
    echo "  Codex CLI:   https://github.com/openai/codex"
fi

# 4. 创建配置文件
echo ""
echo "[4/5] 配置文件..."
if [ ! -f "$GATEWAY_DIR/config.local.yaml" ]; then
    cp "$GATEWAY_DIR/config.yaml" "$GATEWAY_DIR/config.local.yaml"
    echo "  已创建 config.local.yaml，请编辑填入飞书凭证："
    echo "    vim $GATEWAY_DIR/config.local.yaml"
else
    echo "  config.local.yaml 已存在，跳过"
fi

# 创建日志目录
mkdir -p "$GATEWAY_DIR/logs"

# 5. 安装 systemd 服务
echo ""
echo "[5/5] 安装 systemd 服务..."
SERVICE_FILE="$HOME/.config/systemd/user/agent-gateway.service"

mkdir -p "$HOME/.config/systemd/user/"

cat > "$SERVICE_FILE" << EOF
[Unit]
Description=Agent Gateway - Feishu to Claude/Codex Bridge
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
ExecStart=/usr/bin/python3 $GATEWAY_DIR/gateway.py $GATEWAY_DIR/config.yaml
WorkingDirectory=$GATEWAY_DIR
Restart=always
RestartSec=10
KillMode=process
Environment=HOME=$HOME
Environment=PATH=$(dirname $(which python3)):$(dirname $(which claude 2>/dev/null || echo /usr/bin/claude)):$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=default.target
EOF

systemctl --user daemon-reload
systemctl --user enable agent-gateway.service

echo "  服务已安装并启用"

# 完成
echo ""
echo "=========================================="
echo "  安装完成!"
echo "=========================================="
echo ""
echo "下一步:"
echo ""
echo "  1. 编辑配置文件，填入飞书凭证:"
echo "     vim $GATEWAY_DIR/config.local.yaml"
echo ""
echo "  2. 获取你的飞书 open_id:"
echo "     python3 $GATEWAY_DIR/setup_feishu.py"
echo ""
echo "  3. 启动服务:"
echo "     systemctl --user start agent-gateway"
echo ""
echo "  4. 在飞书中给机器人发 /help 测试"
echo ""
echo "  查看日志:"
echo "     tail -f $GATEWAY_DIR/logs/gateway.log"
echo ""
