#!/usr/bin/env python3
"""
WeChatFerry 微信机器人 —— 通过 PC 端微信收发消息。
复用 wecom_bot.py 中的 WeComMessageHandler 命令处理逻辑。

依赖: wcferry
前置: PC 微信客户端已登录（需特定版本，通常 3.9.x）
"""

import asyncio
import threading
import time
from typing import Optional

from wecom_bot import WeComMessageHandler, _match_intent, _llm_parse_intent


class WCFerryClientAdapter:
    """把 WeChatFerry 的 send_text 适配为 WeComMessageHandler 期望的接口。"""

    def __init__(self, wcf):
        self.wcf = wcf

    def send_text_message(self, user_id: str, content: str) -> dict:
        """发送文本消息，兼容 WeComMessageHandler 的调用方式。"""
        try:
            self.wcf.send_text(content, user_id)
            return {"errcode": 0, "errmsg": "ok"}
        except Exception as e:
            print(f"[WCFerry] 发送消息失败: {e}")
            return {"errcode": -1, "errmsg": str(e)}

    def send_markdown_message(self, user_id: str, content: str) -> dict:
        """WeChatFerry 不原生支持 Markdown，降级为纯文本。"""
        return self.send_text_message(user_id, content)


class WCFerryBot:
    """WeChatFerry 机器人，后台线程接收消息，复用 WeComMessageHandler 处理命令。"""

    def __init__(self, automation_ref, loop: asyncio.AbstractEventLoop):
        from wcferry import Wcf

        self.wcf = Wcf()
        self.loop = loop
        self._adapter = WCFerryClientAdapter(self.wcf)
        # 用可变容器保持引用，浏览器启动后自动生效
        self._holder = {"automation": automation_ref, "run_pw": self._make_run_pw()}
        # 创建一个轻量的消息处理器（crypto 参数不用，只用 handler 方法）
        self._handler = WeComMessageHandler(
            client=self._adapter,
            crypto=None,  # WCFerry 不需要加解密
            holder=self._holder,
        )
        self._running = False
        self._thread: Optional[threading.Thread] = None

    def _make_run_pw(self):
        """创建 run_pw 函数，把同步 Playwright 操作提交到事件循环的线程池。"""
        from concurrent.futures import ThreadPoolExecutor

        executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pw-wcf")

        async def run_pw(fn, *args):
            def _wrapper():
                try:
                    asyncio.set_event_loop(None)
                except Exception:
                    pass
                return fn(*args)

            # 使用当前运行的事件循环（兼容 FastAPI 主循环和 asyncio.run 创建的子循环）
            loop = asyncio.get_running_loop()
            return await loop.run_in_executor(executor, _wrapper)

        return run_pw

    def start(self):
        """开启消息接收，启动后台消息循环线程。"""
        if self._running:
            return

        self.wcf.enable_receiving_msg()
        self._running = True
        self._thread = threading.Thread(target=self._msg_loop, daemon=True, name="wcferry-msg")
        self._thread.start()
        print("[WCFerry] 消息接收已启动")

    def stop(self):
        """停止消息循环。"""
        self._running = False
        if self._thread:
            self._thread.join(timeout=5)
        print("[WCFerry] 已停止")

    def _msg_loop(self):
        """后台消息循环（在守护线程中运行）。"""
        print("[WCFerry] 消息循环启动，等待消息...")
        while self._running:
            try:
                if not self.wcf.is_receiving_msg():
                    time.sleep(1)
                    continue

                msg = self.wcf.get_msg()
                if msg is None:
                    time.sleep(0.1)
                    continue

                # 只处理文本消息 (type=1)
                if msg.type != 1:
                    continue

                sender = msg.sender or ""
                content = (msg.content or "").strip()
                if not content or not sender:
                    continue

                print(f"[WCFerry] 收到消息 [{sender}]: {content}")

                # 处理消息并回复
                try:
                    reply = self._handler._handle_text_message(sender, content)
                    if reply:
                        self._adapter.send_text_message(sender, reply)
                except Exception as e:
                    print(f"[WCFerry] 处理消息异常: {e}")
                    try:
                        self._adapter.send_text_message(sender, f"处理出错了: {e}")
                    except Exception:
                        pass

            except Exception as e:
                # get_msg 可能抛异常（微信未登录等）
                err_str = str(e)
                if "logout" in err_str.lower() or "login" in err_str.lower():
                    print(f"[WCFerry] 微信未登录，等待重试...")
                    time.sleep(5)
                else:
                    print(f"[WCFerry] 消息循环异常: {e}")
                    time.sleep(1)

    def get_contacts(self):
        """获取联系人列表（调试用）。"""
        return self.wcf.get_contacts()


# ══════════════════════════════════════
#  模块级初始化
# ══════════════════════════════════════

_bot: Optional[WCFerryBot] = None


def init_wcferry(automation_ref, loop: asyncio.AbstractEventLoop) -> bool:
    """从 boss_app.py 启动时调用，初始化 WeChatFerry 机器人。"""
    global _bot

    try:
        _bot = WCFerryBot(automation_ref, loop)
        _bot.start()
        print("[WCFerry] 初始化完成")
        return True
    except ImportError:
        print("[WCFerry] wcferry 未安装，跳过（pip install wcferry）")
        return False
    except Exception as e:
        print(f"[WCFerry] 初始化失败: {e}")
        return False


def get_bot() -> Optional[WCFerryBot]:
    return _bot


def stop_wcferry():
    """停止 WeChatFerry 机器人。"""
    if _bot:
        _bot.stop()
