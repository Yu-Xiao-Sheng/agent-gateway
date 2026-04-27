#!/usr/bin/env python3
"""会话管理器：会话创建、切换、恢复、持久化。

蒸馏自 Hermes gateway/session.py 的核心能力：
- 按飞书用户（open_id）隔离会话
- 会话创建/切换/恢复
- JSON 文件持久化
- 历史会话扫描
"""
import json
import logging
import os
import time
import uuid
from typing import Optional

logger = logging.getLogger(__name__)


class Session:
    """单个 Agent 会话。"""

    def __init__(self, agent_type: str, session_id: str, project_dir: str):
        self.agent_type = agent_type  # "claude" or "codex"
        self.session_id = session_id
        self.project_dir = project_dir
        self.created_at = time.strftime("%Y-%m-%d %H:%M:%S")
        self.message_count = 0
        self.last_active = self.created_at

    def to_dict(self) -> dict:
        return {
            "agent_type": self.agent_type,
            "session_id": self.session_id,
            "project_dir": self.project_dir,
            "created_at": self.created_at,
            "message_count": self.message_count,
            "last_active": self.last_active,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Session":
        s = cls(d["agent_type"], d["session_id"], d["project_dir"])
        s.created_at = d.get("created_at", "")
        s.message_count = d.get("message_count", 0)
        s.last_active = d.get("last_active", "")
        return s


class UserSessions:
    """单个飞书用户的会话集合。"""

    def __init__(self):
        self.active_agent: str = "claude"  # 当前活跃 agent 类型
        self.sessions: dict[str, Session] = {}  # agent_type -> Session
        self.history: list[dict] = []  # 历史会话记录

    def to_dict(self) -> dict:
        return {
            "active_agent": self.active_agent,
            "sessions": {k: v.to_dict() for k, v in self.sessions.items()},
            "history": self.history[-50:],  # 保留最近 50 条历史
        }

    @classmethod
    def from_dict(cls, d: dict) -> "UserSessions":
        us = cls()
        us.active_agent = d.get("active_agent", "claude")
        for k, v in d.get("sessions", {}).items():
            us.sessions[k] = Session.from_dict(v)
        us.history = d.get("history", [])
        return us


class SessionManager:
    """会话管理器。

    蒸馏自 Hermes gateway/session.py:
    - build_session_key: open_id 作为 key
    - get_or_create_session: 获取或创建会话
    - 持久化到 JSON 文件
    """

    def __init__(self, sessions_file: str, default_cwd: str):
        self.sessions_file = sessions_file
        self.default_cwd = default_cwd
        self._users: dict[str, UserSessions] = {}
        self._load()

    def _load(self):
        if os.path.exists(self.sessions_file):
            try:
                with open(self.sessions_file) as f:
                    data = json.load(f)
                for uid, ud in data.items():
                    self._users[uid] = UserSessions.from_dict(ud)
                logger.info(f"加载 {len(self._users)} 个用户的会话数据")
            except Exception as e:
                logger.error(f"加载会话文件失败: {e}")

    def _save(self):
        os.makedirs(os.path.dirname(self.sessions_file), exist_ok=True)
        data = {uid: us.to_dict() for uid, us in self._users.items()}
        tmp = self.sessions_file + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        os.replace(tmp, self.sessions_file)

    def _get_user(self, open_id: str) -> UserSessions:
        if open_id not in self._users:
            self._users[open_id] = UserSessions()
        return self._users[open_id]

    def get_active_session(self, open_id: str) -> Optional[Session]:
        """获取当前活跃会话。"""
        user = self._get_user(open_id)
        return user.sessions.get(user.active_agent)

    def create_session(self, open_id: str, agent_type: str,
                       project_dir: str = None) -> Session:
        """创建新会话。"""
        user = self._get_user(open_id)
        cwd = project_dir or self.default_cwd

        # 如果有旧会话，移入历史
        old = user.sessions.get(agent_type)
        if old and old.session_id:
            user.history.append(old.to_dict())

        session_id = str(uuid.uuid4())  # 标准UUID格式，Claude --session-id 要求
        session = Session(agent_type, session_id, cwd)
        user.sessions[agent_type] = session
        user.active_agent = agent_type
        self._save()

        logger.info(f"创建会话: {agent_type} {session_id} (cwd={cwd})")
        return session

    def switch_agent(self, open_id: str, agent_type: str) -> Optional[Session]:
        """切换活跃 Agent。"""
        user = self._get_user(open_id)
        if agent_type not in ("claude", "codex"):
            return None
        user.active_agent = agent_type
        self._save()
        return user.sessions.get(agent_type)

    def resume_session(self, open_id: str, agent_type: str,
                       session_id: str) -> Optional[Session]:
        """恢复指定会话。"""
        user = self._get_user(open_id)

        # 先在活跃会话中查找
        active = user.sessions.get(agent_type)
        if active and active.session_id == session_id:
            return active

        # 在历史中查找
        for hist in user.history:
            if hist.get("session_id") == session_id:
                session = Session.from_dict(hist)
                # 把旧活跃移入历史
                if active:
                    user.history.append(active.to_dict())
                user.sessions[agent_type] = session
                user.active_agent = agent_type
                self._save()
                return session

        return None

    def touch_session(self, open_id: str):
        """更新会话活跃时间。"""
        session = self.get_active_session(open_id)
        if session:
            session.message_count += 1
            session.last_active = time.strftime("%Y-%m-%d %H:%M:%S")
            self._save()

    def list_sessions(self, open_id: str) -> dict:
        """列出所有会话（活跃 + 历史）。"""
        user = self._get_user(open_id)
        active = {}
        for agent_type, session in user.sessions.items():
            active[agent_type] = session.to_dict()
        return {
            "active_agent": user.active_agent,
            "active": active,
            "history": user.history[-10:],
        }

    def scan_claude_sessions(self, project_dir: str = None) -> list[dict]:
        """扫描 Claude Code 的历史会话目录。"""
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
                    fpath = os.path.join(session_dir, fname)
                    mtime = os.path.getmtime(fpath)
                    sessions.append({
                        "session_id": fname.replace(".jsonl", ""),
                        "project": project_path.replace("-home-yuxs-", "~/").replace("-", "/"),
                        "agent": "claude",
                        "last_active": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(mtime)),
                        "size": os.path.getsize(fpath),
                    })

        sessions.sort(key=lambda x: x["last_active"], reverse=True)
        return sessions[:20]

    def scan_codex_sessions(self) -> list[dict]:
        """扫描 Codex 的历史会话。"""
        sessions = []
        codex_home = os.environ.get("CODEX_HOME", os.path.expanduser("~/.codex"))
        sessions_dir = os.path.join(codex_home, "sessions")
        if not os.path.isdir(sessions_dir):
            return sessions

        for fname in os.listdir(sessions_dir):
            fpath = os.path.join(sessions_dir, fname)
            if os.path.isdir(fpath) or fname.endswith((".jsonl", ".json")):
                mtime = os.path.getmtime(fpath)
                sessions.append({
                    "session_id": fname.replace(".jsonl", "").replace(".json", ""),
                    "agent": "codex",
                    "last_active": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(mtime)),
                })

        sessions.sort(key=lambda x: x["last_active"], reverse=True)
        return sessions[:20]
