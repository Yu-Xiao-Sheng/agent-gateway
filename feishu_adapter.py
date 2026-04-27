#!/usr/bin/env python3
"""飞书适配器：WebSocket 连接、消息收发、Reaction 管理。

基于 ~/.bin/feishu_setup.py 的 WebSocket 模式扩展而来，
蒸馏自 Hermes gateway/platforms/feishu.py 的核心能力：
- 持久 WebSocket 连接 + 自动重连
- 消息去重
- Reaction 管理（Typing = 处理中，CrossMark = 失败）
- 长消息分片（飞书限制 8000 字符）
- Markdown 富文本回复
"""
import asyncio
import json
import logging
import os
import time
import urllib.error
import urllib.request
from collections import OrderedDict
from typing import Callable, Optional

logger = logging.getLogger(__name__)

# 飞书 Reaction 类型（蒸馏自 Hermes feishu.py:232-233）
REACTION_TYPING = "Typing"
REACTION_FAILURE = "CrossMark"
MAX_MESSAGE_LENGTH = 8000


class FeishuAPI:
    """飞书 REST API 封装（发送消息、Reaction 管理）。

    蒸馏自 ~/.bin/codex_notifier.py 的 FeishuClient，
    增加 Reaction API 和 Markdown 消息支持。
    """

    def __init__(self, app_id: str, app_secret: str, base_url: str = "https://open.feishu.cn"):
        self.app_id = app_id
        self.app_secret = app_secret
        self.base_url = base_url
        self._token: Optional[str] = None
        self._token_expires = 0

    def _ensure_token(self):
        if self._token and time.time() < self._token_expires - 60:
            return
        result = self._post(
            "/open-apis/auth/v3/tenant_access_token/internal",
            {"app_id": self.app_id, "app_secret": self.app_secret},
        )
        self._token = result.get("tenant_access_token")
        if not self._token:
            raise RuntimeError(f"获取飞书 token 失败: {result}")
        self._token_expires = time.time() + result.get("expire", 7200)
        logger.info("飞书 token 刷新成功")

    def _post(self, path: str, data: dict, headers: dict = None, params: dict = None) -> dict:
        url = self.base_url + path
        if params:
            qs = "&".join(f"{k}={v}" for k, v in params.items())
            url += f"?{qs}"
        hdrs = {"Content-Type": "application/json"}
        if headers:
            hdrs.update(headers)
        req = urllib.request.Request(
            url, data=json.dumps(data).encode("utf-8"), headers=hdrs
        )
        with urllib.request.urlopen(req) as resp:
            return json.loads(resp.read())

    def send_message(
        self,
        receive_id: str,
        content: str,
        receive_id_type: str = "open_id",
        msg_type: str = "text",
        reply_to: Optional[str] = None,
    ) -> dict:
        """发送消息到飞书。

        Args:
            receive_id: 接收者 ID（open_id 或 chat_id）
            content: 消息内容
            receive_id_type: ID 类型
            msg_type: 消息类型（text 或 post）
            reply_to: 回复的消息 ID
        """
        self._ensure_token()
        body = {
            "receive_id": receive_id,
            "msg_type": msg_type,
            "content": content if msg_type == "text" else json.dumps(
                {"zh_cn": {"title": "", "content": content}}, ensure_ascii=False
            ),
        }
        if msg_type == "text":
            body["content"] = json.dumps({"text": content}, ensure_ascii=False)
        elif msg_type == "post":
            # 飞书富文本格式
            body["content"] = content if isinstance(content, str) else json.dumps(
                content, ensure_ascii=False
            )

        headers = {"Authorization": f"Bearer {self._token}"}
        params = {"receive_id_type": receive_id_type}

        if reply_to:
            return self._post(
                f"/open-apis/im/v1/messages/{reply_to}/reply",
                body, headers=headers,
            )
        return self._post(
            "/open-apis/im/v1/messages", body, headers=headers, params=params
        )

    def send_markdown(self, receive_id: str, title: str, content_md: str,
                      receive_id_type: str = "open_id") -> dict:
        """发送 Markdown 富文本消息。"""
        self._ensure_token()
        # 飞书 post 消息格式
        # 将 markdown 文本包装为飞书富文本
        lines = content_md.split("\n")
        post_content = []
        for line in lines:
            if line.strip():
                post_content.append([{"tag": "text", "text": line + "\n"}])
            else:
                post_content.append([{"tag": "text", "text": "\n"}])

        post_data = {
            "zh_cn": {
                "title": title,
                "content": post_content,
            }
        }

        body = {
            "receive_id": receive_id,
            "msg_type": "post",
            "content": json.dumps(post_data, ensure_ascii=False),
        }
        headers = {"Authorization": f"Bearer {self._token}"}
        params = {"receive_id_type": receive_id_type}
        return self._post(
            "/open-apis/im/v1/messages", body, headers=headers, params=params
        )

    def add_reaction(self, message_id: str, reaction_type: str) -> Optional[str]:
        """添加 Reaction 到消息。蒸馏自 Hermes feishu.py:on_processing_start。

        Returns:
            reaction_id（用于后续删除）
        """
        self._ensure_token()
        try:
            result = self._post(
                f"/open-apis/im/v1/messages/{message_id}/reactions",
                {"reaction_type": reaction_type},
                headers={"Authorization": f"Bearer {self._token}"},
            )
            reaction_id = result.get("data", {}).get("reaction_id")
            logger.info(f"添加 Reaction [{reaction_type}] -> {message_id}: {reaction_id}")
            return reaction_id
        except Exception as e:
            logger.warning(f"添加 Reaction 失败: {e}")
            return None

    def delete_reaction(self, reaction_id: str) -> bool:
        """删除 Reaction。蒸馏自 Hermes feishu.py:on_processing_complete。"""
        self._ensure_token()
        try:
            self._post(
                f"/open-apis/im/v1/messages/{self._last_reaction_msg_id}/reactions/{reaction_id}",
                {},
                headers={"Authorization": f"Bearer {self._token}"},
            )
            logger.info(f"删除 Reaction: {reaction_id}")
            return True
        except Exception as e:
            logger.warning(f"删除 Reaction 失败: {e}")
            return False

    def delete_reaction_by_message(self, message_id: str, reaction_id: str) -> bool:
        """删除指定消息的 Reaction。"""
        self._ensure_token()
        try:
            import urllib.request
            url = f"{self.base_url}/open-apis/im/v1/messages/{message_id}/reactions/{reaction_id}"
            req = urllib.request.Request(
                url,
                data=json.dumps({}).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {self._token}",
                },
                method="DELETE",
            )
            with urllib.request.urlopen(req) as resp:
                result = json.loads(resp.read())
                logger.info(f"删除 Reaction: {reaction_id} -> {result.get('code')}")
                return result.get("code") == 0
        except Exception as e:
            logger.warning(f"删除 Reaction 失败: {e}")
            return False

    _last_reaction_msg_id: str = ""


class FeishuAdapter:
    """飞书 WebSocket 适配器。

    从 Hermes 的 feishu.py 蒸馏出核心能力：
    - WebSocket 持久连接（基于 lark_oapi SDK）
    - 消息接收与去重
    - Reaction 生命周期管理
    - 长消息分片发送
    """

    def __init__(self, config: dict, message_handler: Callable):
        self.app_id = config["app_id"]
        self.app_secret = config["app_secret"]
        self.base_url = config.get("base_url", "https://open.feishu.cn")
        self.allowed_users = set(config.get("allowed_users", []))
        self.message_handler = message_handler  # async callback

        self.api = FeishuAPI(self.app_id, self.app_secret, self.base_url)
        self._seen_messages: OrderedDict = OrderedDict()  # message_id -> timestamp (去重)
        self._seen_max = 1000
        self._reaction_cache: OrderedDict = OrderedDict()  # message_id -> reaction_id
        self._reaction_cache_max = 256
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._running = False

    def start(self, loop: asyncio.AbstractEventLoop):
        """在指定事件循环上启动 WebSocket 连接。"""
        self._loop = loop
        self._running = True

        # lark_oapi SDK 的 WS 客户端在自己的线程中运行
        # 通过 run_coroutine_threadsafe 将消息分发到我们的 async loop
        import threading

        def _run_ws():
            import lark_oapi as lark
            from lark_oapi.ws import Client as FeishuWSClient
            from lark_oapi.event.dispatcher_handler import EventDispatcherHandler

            handler = (
                EventDispatcherHandler.builder("", "")
                .register_p2_im_message_receive_v1(self._on_message)
                .build()
            )

            client = FeishuWSClient(
                app_id=self.app_id,
                app_secret=self.app_secret,
                log_level=lark.LogLevel.WARNING,
                event_handler=handler,
            )

            logger.info("飞书 WebSocket 连接启动...")
            try:
                client.start()  # 阻塞运行
            except Exception as e:
                logger.error(f"飞书 WebSocket 异常: {e}")
                if self._running:
                    logger.info("5 秒后重连...")
                    time.sleep(5)
                    _run_ws()  # 自动重连

        thread = threading.Thread(target=_run_ws, daemon=True, name="feishu-ws")
        thread.start()
        logger.info("飞书适配器已启动")

    def stop(self):
        self._running = False

    def _on_message(self, data):
        """消息回调（在 SDK 线程中调用）。

        蒸馏自 Hermes feishu.py:_on_message_event (line 2045)
        """
        event = getattr(data, "event", None)
        message = getattr(event, "message", None)
        sender = getattr(event, "sender", None)
        if not message or not sender:
            return

        message_id = getattr(message, "message_id", "")
        chat_id = getattr(message, "chat_id", "")
        chat_type = getattr(message, "chat_type", "")
        msg_type = getattr(message, "msg_type", "")

        # 去重（蒸馏自 Hermes _is_duplicate）
        if self._is_duplicate(message_id):
            return

        # 自身消息过滤（Hermes: _is_self_sent_bot_message）
        sender_type = getattr(sender, "sender_type", "")
        if sender_type == "app":
            return

        # 获取发送者 ID
        sender_id = getattr(sender, "sender_id", None)
        open_id = getattr(sender_id, "open_id", None) if sender_id else None
        if not open_id:
            return

        # 用户白名单
        if self.allowed_users and open_id not in self.allowed_users:
            logger.warning(f"未授权用户: {open_id}")
            return

        # 群聊需要 @机器人（简化：v1 只处理私聊）
        if chat_type == "group":
            # TODO: 群聊 @ 机器人支持
            return

        # 提取文本内容
        text = self._extract_text(message)
        if not text:
            return

        logger.info(f"收到消息 [{chat_type}] {open_id}: {text[:100]}")

        # 通过 run_coroutine_threadsafe 分发到 async loop
        if self._loop and self._running:
            logger.info(f"调度协程到事件循环...")
            future = asyncio.run_coroutine_threadsafe(
                self.message_handler(
                    message_id=message_id,
                    chat_id=chat_id,
                    open_id=open_id,
                    text=text,
                ),
                self._loop,
            )
            # 不等待结果，异步处理
            logger.info(f"协程已调度")

    def _is_duplicate(self, message_id: str) -> bool:
        """消息去重。蒸馏自 Hermes feishu.py:_is_duplicate。"""
        if message_id in self._seen_messages:
            return True
        self._seen_messages[message_id] = time.time()
        # LRU 清理
        while len(self._seen_messages) > self._seen_max:
            self._seen_messages.popitem(last=False)
        return False

    def _extract_text(self, message) -> str:
        """提取消息文本内容。"""
        content_str = getattr(message, "content", "{}")
        msg_type = getattr(message, "msg_type", "text")
        try:
            content = json.loads(content_str) if isinstance(content_str, str) else {}
        except json.JSONDecodeError:
            return ""
        if msg_type == "text":
            return content.get("text", "").strip()
        return ""

    # ======== 发送方法（供 Gateway 调用）========

    async def add_typing_reaction(self, message_id: str) -> Optional[str]:
        """添加 Typing Reaction。蒸馏自 Hermes feishu.py:on_processing_start (line 2605)。"""
        reaction_id = self.api.add_reaction(message_id, REACTION_TYPING)
        if reaction_id:
            self._reaction_cache[message_id] = reaction_id
            while len(self._reaction_cache) > self._reaction_cache_max:
                self._reaction_cache.popitem(last=False)
        return reaction_id

    async def remove_typing_reaction(self, message_id: str, success: bool = True):
        """移除 Typing Reaction，失败时添加 CrossMark。

        蒸馏自 Hermes feishu.py:on_processing_complete (line 2615)。
        """
        reaction_id = self._reaction_cache.pop(message_id, None)
        if reaction_id:
            self.api.delete_reaction_by_message(message_id, reaction_id)
        if not success:
            self.api.add_reaction(message_id, REACTION_FAILURE)

    async def send_text(self, open_id: str, text: str, reply_to: str = None):
        """发送文本消息（自动分片）。蒸馏自 Hermes feishu.py:send (line 1634)。"""
        try:
            # 分片发送
            chunks = self._split_message(text)
            last_result = None
            for i, chunk in enumerate(chunks):
                last_result = self.api.send_message(
                    open_id, chunk, reply_to=reply_to
                )
                logger.info(f"消息已发送 [{i+1}/{len(chunks)}]: code={last_result.get('code')}")
                # 首条用 reply，后续用新消息
                reply_to = None
            return last_result
        except Exception as e:
            logger.error(f"发送消息失败: {e}", exc_info=True)
            return None

    async def send_long_text(self, open_id: str, text: str, title: str = ""):
        """发送长文本（自动分片，超过 8000 字符时截断提示）。"""
        if len(text) <= MAX_MESSAGE_LENGTH:
            return await self.send_text(open_id, text)

        chunks = self._split_message(text)
        total = len(chunks)
        for i, chunk in enumerate(chunks):
            prefix = f"[{i+1}/{total}] " if total > 1 else ""
            self.api.send_message(open_id, prefix + chunk)
        return None

    def _split_message(self, text: str) -> list[str]:
        """将长消息分片。蒸馏自 Hermes feishu.py:send 的分片逻辑。"""
        if len(text) <= MAX_MESSAGE_LENGTH:
            return [text]

        chunks = []
        remaining = text
        while remaining:
            if len(remaining) <= MAX_MESSAGE_LENGTH:
                chunks.append(remaining)
                break
            # 在 MAX_MESSAGE_LENGTH 内找最后一个换行符
            cut = remaining[:MAX_MESSAGE_LENGTH].rfind("\n")
            if cut == -1:
                cut = MAX_MESSAGE_LENGTH
            chunks.append(remaining[:cut])
            remaining = remaining[cut:].lstrip("\n")
        return chunks
