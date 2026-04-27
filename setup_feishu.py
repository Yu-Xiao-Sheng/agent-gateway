#!/usr/bin/env python3
"""飞书 open_id 获取工具。

用法:
  1. 确认 config.local.yaml 中已填入飞书 App ID 和 Secret
  2. 运行此脚本
  3. 用飞书给机器人发一条任意消息
  4. 脚本自动捕获 open_id 并保存
"""
import json
import os
import sys
import time

try:
    import yaml
except ImportError:
    print("请先安装依赖: pip install pyyaml lark-oapi websockets")
    sys.exit(1)

# 加载配置
config_path = os.path.join(os.path.dirname(__file__), "config.local.yaml")
if not os.path.exists(config_path):
    print("错误: 未找到 config.local.yaml")
    print("请先运行: cp config.yaml config.local.yaml")
    print("然后编辑 config.local.yaml 填入飞书凭证")
    sys.exit(1)

with open(config_path) as f:
    cfg = yaml.safe_load(f)

APP_ID = cfg["feishu"]["app_id"]
APP_SECRET = cfg["feishu"]["app_secret"]

if APP_ID.startswith("${") or APP_SECRET.startswith("${"):
    print("错误: 请先在 config.local.yaml 中填入真实的飞书 App ID 和 Secret")
    sys.exit(1)

CACHE_FILE = os.path.expanduser("~/.agent-gateway/feishu_cache.json")


def run_setup():
    try:
        import lark_oapi as lark
        from lark_oapi.ws import Client as FeishuWSClient
    except ImportError:
        print("请安装依赖: pip install lark-oapi websockets")
        sys.exit(1)

    captured = {}

    def on_message(data):
        event = getattr(data, "event", None)
        message = getattr(event, "message", None)
        sender = getattr(event, "sender", None)
        if not message or not sender:
            return

        sender_id = getattr(sender, "sender_id", None)
        open_id = getattr(sender_id, "open_id", None) if sender_id else None
        if not open_id:
            return

        chat_id = getattr(message, "chat_id", "")
        chat_type = getattr(message, "chat_type", "")

        captured["open_id"] = open_id
        captured["chat_id"] = chat_id
        captured["chat_type"] = chat_type

        print(f"\n  捕获成功!")
        print(f"    open_id:   {open_id}")
        print(f"    chat_id:   {chat_id}")
        print(f"    chat_type: {chat_type}")

        cache = {
            "open_id": open_id,
            "chat_id": chat_id,
            "captured_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        os.makedirs(os.path.dirname(CACHE_FILE), exist_ok=True)
        with open(CACHE_FILE, "w") as f:
            json.dump(cache, f, indent=2, ensure_ascii=False)

        print(f"\n  已保存到 {CACHE_FILE}")
        print("  现在可以 Ctrl+C 退出")

        # 提示用户将 open_id 加入 allowed_users
        print(f"\n  提示: 将以下内容添加到 config.local.yaml 的 allowed_users:")
        print(f'    - "{open_id}"')

    from lark_oapi.event.dispatcher_handler import EventDispatcherHandler

    handler = (
        EventDispatcherHandler.builder("", "")
        .register_p2_im_message_receive_v1(on_message)
        .build()
    )

    client = FeishuWSClient(
        app_id=APP_ID,
        app_secret=APP_SECRET,
        log_level=lark.LogLevel.WARNING,
        event_handler=handler,
    )

    print(f"飞书 App ID: {APP_ID}")
    print("等待你给飞书机器人发送任意消息...")
    print("（发送后 open_id 会被自动捕获）")
    print()

    client.start()


if __name__ == "__main__":
    if os.path.exists(CACHE_FILE):
        with open(CACHE_FILE) as f:
            cache = json.load(f)
        if cache.get("open_id"):
            print(f"已有缓存: {CACHE_FILE}")
            print(f"  open_id: {cache['open_id']}")
            print(f"  chat_id: {cache.get('chat_id', '')}")
            ans = input("\n是否重新捕获？(y/N): ").strip().lower()
            if ans != "y":
                print("退出。当前缓存可继续使用。")
                sys.exit(0)

    run_setup()
