#!/usr/bin/env python3
"""Agent 调用器：封装 Claude Code 和 Codex CLI 子进程调用。

已验证 CLI 参数：
  Claude Code: claude --print / --resume <id> --print / --continue --print
  Codex:       codex exec / codex exec resume <id>
"""
import asyncio
import json
import logging
import os
import shutil
from typing import Optional

logger = logging.getLogger(__name__)


class AgentResult:
    """Agent 执行结果。"""

    def __init__(self, success: bool, output: str, error: str = "",
                 session_id: str = None, exit_code: int = 0):
        self.success = success
        self.output = output
        self.error = error
        self.session_id = session_id
        self.exit_code = exit_code


class AgentInvoker:
    """Agent CLI 调用器。"""

    def __init__(self, config: dict):
        self.agents = config  # agents section from config.yaml
        self._process: Optional[asyncio.subprocess.Process] = None

    async def invoke(
        self,
        agent_type: str,
        prompt: str,
        cwd: str = None,
        session_id: str = None,
        resume: bool = False,
        timeout: int = 300,
    ) -> AgentResult:
        """调用 Agent CLI。

        Args:
            agent_type: "claude" or "codex"
            prompt: 用户消息
            cwd: 工作目录
            session_id: 要恢复的会话 ID（None 则新建）
            resume: 是否恢复模式
            timeout: 超时秒数
        """
        agent_cfg = self.agents.get(agent_type)
        if not agent_cfg:
            return AgentResult(False, "", f"未知 agent: {agent_type}")

        cmd = self._build_command(agent_type, agent_cfg, prompt, session_id, resume)
        work_dir = cwd or agent_cfg.get("default_cwd", os.path.expanduser("~"))
        cmd_timeout = timeout or agent_cfg.get("timeout", 300)

        logger.info(f"执行命令: {' '.join(cmd)} (cwd={work_dir})")

        try:
            self._process = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=work_dir,
                env={**os.environ, "TERM": "dumb"},  # 禁用交互式终端特性
            )

            stdout, stderr = await asyncio.wait_for(
                self._process.communicate(), timeout=cmd_timeout
            )

            output = stdout.decode("utf-8", errors="replace").strip()
            error = stderr.decode("utf-8", errors="replace").strip()
            exit_code = self._process.returncode

            # 解析 Claude 的 JSON 输出（提取 session_id 和 result 文本）
            parsed_session_id = None
            display_output = output
            if agent_type == "claude" and output:
                try:
                    data = json.loads(output)
                    parsed_session_id = data.get("session_id")
                    result_text = data.get("result", output)
                    is_error = data.get("is_error", False)
                    if is_error:
                        return AgentResult(False, result_text, error,
                                           session_id=parsed_session_id, exit_code=exit_code)
                    display_output = result_text
                except json.JSONDecodeError:
                    pass  # 非 JSON 输出，直接使用原始文本

            logger.info(f"Agent 完成: exit={exit_code}, output_len={len(output)}, session={parsed_session_id}")

            if exit_code == 0 and display_output:
                return AgentResult(True, display_output, error,
                                   session_id=parsed_session_id, exit_code=exit_code)
            elif exit_code != 0:
                return AgentResult(False, display_output or error, error,
                                   session_id=parsed_session_id, exit_code=exit_code)
            else:
                return AgentResult(False, error or "无输出",
                                   session_id=parsed_session_id, exit_code=exit_code)

        except asyncio.TimeoutError:
            if self._process:
                self._process.kill()
            return AgentResult(False, "", f"超时 ({cmd_timeout}s)")
        except Exception as e:
            return AgentResult(False, "", str(e))
        finally:
            self._process = None

    async def stop(self):
        """中断当前运行的 Agent。"""
        if self._process and self._process.returncode is None:
            self._process.kill()
            logger.info("Agent 已中断")

    def _build_command(
        self,
        agent_type: str,
        cfg: dict,
        prompt: str,
        session_id: str = None,
        resume: bool = False,
    ) -> list[str]:
        """构建 CLI 命令。"""
        if agent_type == "claude":
            return self._build_claude_command(cfg, prompt, session_id, resume)
        elif agent_type == "codex":
            return self._build_codex_command(cfg, prompt, session_id, resume)
        else:
            raise ValueError(f"未知 agent: {agent_type}")

    def _build_claude_command(
        self, cfg: dict, prompt: str, session_id: str = None, resume: bool = False
    ) -> list[str]:
        """构建 Claude Code 命令。

        claude --print --output-format json [--resume <id> | --continue] [...] "prompt"
        使用 --output-format json 以获取 session_id 用于后续 resume。
        """
        cmd_path = shutil.which("claude") or "claude"
        cmd = [cmd_path, "--print", "--output-format", "json"]

        if session_id and resume:
            # 恢复已有会话
            cmd.extend(["--resume", session_id])
        elif session_id:
            # 新会话但指定 session ID（通知脚本按此 ID 精确抑制）
            cmd.extend(["--session-id", session_id])
        elif resume:
            cmd.append("--continue")

        # 默认参数（跳过 permissions）
        cmd.extend(cfg.get("default_args", []))

        # prompt
        cmd.append(prompt)

        return cmd

    def _build_codex_command(
        self, cfg: dict, prompt: str, session_id: str = None, resume: bool = False
    ) -> list[str]:
        """构建 Codex CLI 命令。

        codex exec [--full-auto] "prompt"
        codex exec resume <session-id>
        """
        cmd_path = shutil.which("codex") or "codex"
        cmd = [cmd_path]

        exec_sub = cfg.get("exec_subcommand", "exec")
        cmd.append(exec_sub)

        if session_id:
            cmd.extend(["resume", session_id])
        else:
            # 默认参数
            cmd.extend(cfg.get("default_args", []))
            # prompt
            cmd.append(prompt)

        return cmd

    async def list_claude_sessions(self, project_dir: str = None) -> list[dict]:
        """通过 CLI 列出 Claude 会话（扫描文件系统）。"""
        sessions = []
        claude_base = os.path.expanduser("~/.claude/projects")
        if not os.path.exists(claude_base):
            return sessions

        for project_path in os.listdir(claude_base):
            session_dir = os.path.join(claude_base, project_path, "sessions")
            if not os.path.isdir(session_dir):
                continue
            for fname in os.listdir(session_dir):
                if fname.endswith(".jsonl"):
                    import time as _time
                    fpath = os.path.join(session_dir, fname)
                    mtime = _time.time() - os.path.getmtime(fpath)
                    sessions.append({
                        "id": fname.replace(".jsonl", ""),
                        "project": project_path,
                        "age_hours": round(mtime / 3600, 1),
                    })

        sessions.sort(key=lambda x: x["age_hours"])
        return sessions[:20]
