#!/usr/bin/env python3
"""Agent Gateway 主入口：飞书 ↔ 本地 Agent 双向通信网关。

架构：FeishuAdapter (WebSocket) → 命令解析 → SessionManager → AgentInvoker → 回复

蒸馏自 Hermes gateway/run.py 的核心消息管线：
- _handle_message: 消息路由和命令解析
- _handle_message_with_agent: Agent 调用和回复发送
- on_processing_start/complete: Reaction 状态管理
"""
import asyncio
import json
import logging
import os
import signal
import sys
import time
import yaml

from feishu_adapter import FeishuAdapter
from session_manager import SessionManager
from agent_invoker import AgentInvoker

logger = logging.getLogger("agent-gateway")

HELP_TEXT = """Agent Gateway 命令帮助

/new claude [目录]  - 新建 Claude 会话
/new codex [目录]   - 新建 Codex 会话
/switch claude      - 切换到 Claude
/switch codex       - 切换到 Codex
/sessions           - 列出活跃会话
/history            - 列出历史会话
/resume <会话ID>    - 恢复指定会话
/stop               - 中断当前处理
/status             - 查看当前状态
/help               - 显示本帮助

直接发消息 = 发送到当前活跃会话"""


class AgentGateway:
    """Agent 网关主类。

    蒸馏自 Hermes gateway/run.py:GatewayRunner 的核心逻辑：
    - 命令解析和路由
    - Agent 调用编排
    - Reaction 生命周期管理
    """

    def __init__(self, config_path: str):
        self.config = self._load_config(config_path)
        self._setup_logging()

        self.feishu = FeishuAdapter(
            self.config["feishu"],
            self._on_message,
        )
        self.sessions = SessionManager(
            self.config["gateway"]["sessions_file"],
            self.config["agents"]["claude"].get("default_cwd", os.path.expanduser("~/ai_workspace")),
        )
        self.invoker = AgentInvoker(self.config["agents"])

        self._processing = False
        self._current_message_id = None
        self._current_open_id = None

        # 活跃会话状态文件（通知脚本检查此文件决定是否发送飞书通知）
        self._active_file = os.path.join(
            os.path.dirname(self.config["gateway"]["sessions_file"]),
            "active_sessions.json",
        )

    def _load_config(self, path: str) -> dict:
        # 优先加载 config.local.yaml（包含敏感信息，不提交 Git）
        local_path = path.replace("config.yaml", "config.local.yaml")
        load_path = local_path if os.path.exists(local_path) else path
        if load_path != path:
            logger.info(f"使用本地配置: {load_path}")
        with open(load_path) as f:
            cfg = yaml.safe_load(f)

        # 展开 ~ 路径
        for agent in cfg.get("agents", {}).values():
            if "default_cwd" in agent:
                agent["default_cwd"] = os.path.expanduser(agent["default_cwd"])
        gw = cfg.get("gateway", {})
        for key in ("log_file", "sessions_file"):
            if key in gw:
                gw[key] = os.path.expanduser(gw[key])

        return cfg

    def _setup_logging(self):
        gw_cfg = self.config.get("gateway", {})
        log_file = gw_cfg.get("log_file")
        log_level = getattr(logging, gw_cfg.get("log_level", "INFO").upper())

        # 只使用文件 handler，避免 stdout 重定向到同一文件时重复
        handlers = []
        if log_file:
            os.makedirs(os.path.dirname(log_file), exist_ok=True)
            handlers.append(logging.FileHandler(log_file))

        logging.basicConfig(
            level=log_level,
            format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
            handlers=handlers,
            force=True,
        )

    async def start(self):
        """启动网关。"""
        logger.info("=" * 50)
        logger.info("Agent Gateway 启动")
        logger.info(f"飞书 App: {self.config['feishu']['app_id']}")
        logger.info("=" * 50)

        loop = asyncio.get_event_loop()
        self.feishu.start(loop)

        # 清理旧的活跃会话状态
        self._write_active_sessions({})

        # 保持运行
        try:
            while True:
                await asyncio.sleep(1)
        except asyncio.CancelledError:
            logger.info("网关关闭")
            self.feishu.stop()

    # ======== 消息处理（蒸馏自 Hermes GatewayRunner._handle_message）========

    async def _on_message(self, message_id: str, chat_id: str, open_id: str, text: str):
        """消息入口（由 FeishuAdapter 回调）。

        蒸馏自 Hermes gateway/run.py:_handle_message (line 3131)
        """
        logger.info(f"收到消息: {text[:100]}")

        try:
            # 命令解析
            if text.startswith("/"):
                await self._handle_command(message_id, open_id, text)
            else:
                await self._handle_user_message(message_id, open_id, text)
        except Exception as e:
            logger.error(f"处理消息异常: {e}", exc_info=True)
            try:
                await self.feishu.send_text(open_id, f"处理错误: {e}")
            except Exception:
                pass

    async def _handle_command(self, message_id: str, open_id: str, text: str):
        """处理斜杠命令。"""
        parts = text.strip().split(maxsplit=2)
        cmd = parts[0].lower()

        if cmd == "/new":
            agent_type = parts[1] if len(parts) > 1 else "claude"
            project_dir = parts[2] if len(parts) > 2 else None
            if agent_type not in ("claude", "codex"):
                await self.feishu.send_text(open_id, f"未知 agent: {agent_type}，可选: claude, codex")
                return
            # 创建新会话
            session = self.sessions.create_session(open_id, agent_type, project_dir)
            await self.feishu.send_text(
                open_id,
                f"已创建 {agent_type} 会话\n"
                f"  工作目录: {session.project_dir}\n"
                f"发送消息即可开始对话。",
            )

        elif cmd == "/switch":
            agent_type = parts[1] if len(parts) > 1 else None
            if agent_type not in ("claude", "codex"):
                await self.feishu.send_text(open_id, "用法: /switch claude 或 /switch codex")
                return
            # 切换会话
            old_session = self.sessions.get_active_session(open_id)
            # 取消旧会话的活跃标记
            if old_session and old_session.session_id:
                self._mark_session_inactive(old_session.session_id)
            session = self.sessions.switch_agent(open_id, agent_type)
            # 标记新会话活跃
            if session and session.session_id:
                self._mark_session_active(session.session_id, open_id)
            if session:
                await self.feishu.send_text(
                    open_id,
                    f"已切换到 {agent_type}\n"
                    f"  会话: {session.session_id}\n"
                    f"  工作目录: {session.project_dir}",
                )
            else:
                await self.feishu.send_text(
                    open_id,
                    f"已切换到 {agent_type}，但没有活跃会话。用 /new {agent_type} 创建。",
                )

        elif cmd == "/sessions":
            data = self.sessions.list_sessions(open_id)
            lines = ["当前活跃会话:"]
            for agent_type, info in data.get("active", {}).items():
                marker = " ◀" if agent_type == data.get("active_agent") else ""
                lines.append(
                    f"  [{agent_type}]{marker} {info.get('session_id', '无')}\n"
                    f"    目录: {info.get('project_dir', '-')}\n"
                    f"    消息数: {info.get('message_count', 0)}"
                )
            if not data.get("active"):
                lines.append("  (无)")
            await self.feishu.send_text(open_id, "\n".join(lines))

        elif cmd == "/history":
            # 扫描 Claude 和 Codex 历史会话
            claude_sessions = self.sessions.scan_claude_sessions()
            codex_sessions = self.sessions.scan_codex_sessions()

            lines = ["历史会话:"]
            if claude_sessions:
                lines.append("\nClaude Code:")
                for s in claude_sessions[:5]:
                    lines.append(f"  {s['session_id']} ({s['last_active']})")
            if codex_sessions:
                lines.append("\nCodex:")
                for s in codex_sessions[:5]:
                    lines.append(f"  {s['session_id']} ({s['last_active']})")
            if not claude_sessions and not codex_sessions:
                lines.append("  (无)")

            await self.feishu.send_text(open_id, "\n".join(lines))

        elif cmd == "/resume":
            session_id = parts[1] if len(parts) > 1 else None
            if not session_id:
                await self.feishu.send_text(open_id, "用法: /resume <会话ID>")
                return
            # 尝试从 Claude 和 Codex 中恢复
            for agent_type in ("claude", "codex"):
                session = self.sessions.resume_session(open_id, agent_type, session_id)
                if session:
                    await self.feishu.send_text(
                        open_id,
                        f"已恢复 {agent_type} 会话: {session_id}\n"
                        f"  工作目录: {session.project_dir}",
                    )
                    return
            await self.feishu.send_text(open_id, f"未找到会话: {session_id}")

        elif cmd == "/stop":
            if self._processing:
                await self.invoker.stop()
                if self._current_message_id:
                    await self.feishu.remove_typing_reaction(self._current_message_id, success=False)
                await self.feishu.send_text(open_id, "已中断当前处理")
            else:
                await self.feishu.send_text(open_id, "当前没有在处理中的任务")

        elif cmd == "/status":
            session = self.sessions.get_active_session(open_id)
            user_data = self.sessions.list_sessions(open_id)
            lines = [
                f"状态: {'处理中' if self._processing else '空闲'}",
                f"活跃 Agent: {user_data.get('active_agent', '无')}",
            ]
            if session:
                lines.extend([
                    f"会话 ID: {session.session_id}",
                    f"工作目录: {session.project_dir}",
                    f"消息数: {session.message_count}",
                ])
            await self.feishu.send_text(open_id, "\n".join(lines))

        elif cmd == "/help":
            await self.feishu.send_text(open_id, HELP_TEXT)

        else:
            await self.feishu.send_text(open_id, f"未知命令: {cmd}\n\n{HELP_TEXT}")

    async def _handle_user_message(self, message_id: str, open_id: str, text: str):
        """处理用户消息（非命令）。

        蒸馏自 Hermes GatewayRunner._handle_message_with_agent (line 4039)：
        1. 获取/创建会话
        2. 添加 Typing Reaction
        3. 调用 Agent
        4. 发送回复
        5. 移除 Reaction
        """
        # 检查是否在处理中
        if self._processing:
            await self.feishu.send_text(open_id, "正在处理中，请等待或发送 /stop 中断")
            return

        # 获取当前活跃会话
        session = self.sessions.get_active_session(open_id)
        if not session:
            await self.feishu.send_text(
                open_id,
                "没有活跃会话。先创建一个:\n"
                "  /new claude [目录]\n"
                "  /new codex [目录]",
            )
            return

        self._processing = True
        self._current_message_id = message_id
        self._current_open_id = open_id

        try:
            # 在调用 Agent 之前就标记 session 活跃（通知脚本按 session_id 抑制）
            if session.session_id:
                self._mark_session_active(session.session_id, open_id)

            # 添加 Typing Reaction（蒸馏自 Hermes on_processing_start）
            await self.feishu.add_typing_reaction(message_id)

            # 调用 Agent（蒸馏自 Hermes _run_agent）
            # 新会话：传 session_id 用 --session-id（通知脚本按此抑制）
            # 恢复会话：传 session_id + resume 用 --resume
            result = await self.invoker.invoke(
                agent_type=session.agent_type,
                prompt=text,
                cwd=session.project_dir,
                session_id=session.session_id,
                resume=session.message_count > 0,
            )

            if result.success:
                # 更新真实 session_id（Claude 返回 UUID 格式的 ID）
                if result.session_id and session.session_id != result.session_id:
                    logger.info(f"更新 session_id: {session.session_id} -> {result.session_id}")
                    session.session_id = result.session_id
                    # 同步更新活跃会话文件中的 session_id
                    self._mark_user_active(open_id, result.session_id)

                # 发送完整回复（蒸馏自 Hermes FeishuAdapter.send）
                await self.feishu.send_long_text(
                    open_id,
                    result.output,
                    title=f"{session.agent_type} 回复",
                )
                # 移除 Typing（蒸馏自 Hermes on_processing_complete: 成功）
                await self.feishu.remove_typing_reaction(message_id, success=True)
            else:
                # 发送错误 + CrossMark（蒸馏自 Hermes on_processing_complete: 失败）
                await self.feishu.send_text(
                    open_id,
                    f"处理失败:\n{result.error or result.output}",
                )
                await self.feishu.remove_typing_reaction(message_id, success=False)

            # 更新会话
            self.sessions.touch_session(open_id)

        except Exception as e:
            logger.error(f"处理消息异常: {e}", exc_info=True)
            await self.feishu.send_text(open_id, f"内部错误: {e}")
            await self.feishu.remove_typing_reaction(message_id, success=False)
        finally:
            self._processing = False
            self._current_message_id = None
            self._current_open_id = None

    # ======== 活跃会话状态管理（通知去重）========

    def _write_active_sessions(self, data: dict):
        """写入活跃会话状态文件，供通知脚本检查。"""
        try:
            with open(self._active_file, "w") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
        except Exception as e:
            logger.error(f"写入活跃会话文件失败: {e}")

    def _read_active_sessions(self) -> dict:
        try:
            if os.path.exists(self._active_file):
                with open(self._active_file) as f:
                    return json.load(f)
        except Exception:
            pass
        return {}

    def _mark_session_active(self, session_id: str, open_id: str):
        """标记特定会话为活跃（通知脚本按 session_id 精确抑制）。"""
        active = self._read_active_sessions()
        active[session_id] = {
            "open_id": open_id,
            "active": True,
            "connected_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        self._write_active_sessions(active)
        logger.info(f"标记活跃会话: {session_id}")

    def _mark_session_inactive(self, session_id: str):
        """取消会话活跃标记（通知脚本恢复发送）。"""
        active = self._read_active_sessions()
        if session_id in active:
            del active[session_id]
            self._write_active_sessions(active)
            logger.info(f"取消活跃会话: {session_id}")


def main():
    config_path = os.path.join(os.path.dirname(__file__), "config.yaml")
    if len(sys.argv) > 1:
        config_path = sys.argv[1]

    gateway = AgentGateway(config_path)

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    # 信号处理
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, lambda: loop.call_soon_threadsafe(loop.stop))

    try:
        loop.run_until_complete(gateway.start())
    except KeyboardInterrupt:
        pass
    finally:
        loop.close()


if __name__ == "__main__":
    main()
