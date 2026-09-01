#!/usr/bin/env python3
"""
企业微信自建应用聊天机器人 —— 消息加解密、命令路由、业务处理。
用户在企业微信中发消息，机器人解析意图并调用 BOSS 自动化系统执行操作。

依赖: pycryptodome
"""

import asyncio
import base64
import hashlib
import json
import os
import random
import re
import struct
import threading
import time
import xml.etree.ElementTree as ET
from typing import Optional, Tuple
from urllib.parse import urljoin

import httpx

from boss_state import (
    get_setting,
    set_setting,
    get_application,
    get_application_by_url,
    add_application,
    update_application_from_job,
    list_applications,
    get_today_application_count,
    get_today_pending_count,
    get_pending_applications,
    get_daily_stats,
    count_hours_replied_in_range,
    count_interest_level,
    list_active_conversations,
    list_shortlists,
    get_conversation,
    get_messages,
    get_recent_messages,
)

# ══════════════════════════════════════
#  BOSS直聘城市代码（从 boss_app.py 复用）
# ══════════════════════════════════════
CITY_MAP = {
    "济南": "101120100", "青岛": "101120200", "淄博": "101120300",
    "德州": "101120400", "烟台": "101120500", "潍坊": "101120600",
    "济宁": "101120700", "泰安": "101120800", "临沂": "101120900",
    "菏泽": "101121000", "滨州": "101121100", "东营": "101121200",
    "威海": "101121300", "枣庄": "101121400", "日照": "101121500",
    "聊城": "101121700",
    "北京": "101010100", "上海": "101020100", "广州": "101280100", "深圳": "101280600",
    "成都": "101270100", "杭州": "101210100", "武汉": "101200100", "南京": "101190100",
    "重庆": "101040100", "西安": "101110100", "长沙": "101250100", "天津": "101030100",
    "苏州": "101190400", "郑州": "101180100", "东莞": "101281600", "沈阳": "101070100",
    "宁波": "101210400", "昆明": "101290100",
    "合肥": "101220100", "福州": "101230100", "厦门": "101230200", "南昌": "101240100",
    "贵阳": "101260100", "南宁": "101300100", "太原": "101100100", "石家庄": "101090100",
    "哈尔滨": "101050100", "长春": "101060100", "兰州": "101160100",
    "乌鲁木齐": "101130100", "呼和浩特": "101080100", "拉萨": "101140100",
    "西宁": "101150100", "银川": "101170100", "海口": "101310100", "三亚": "101310200",
    "全国": "100010000",
}


# ══════════════════════════════════════
#  WeComCrypto — 企业微信消息加解密
# ══════════════════════════════════════

class WeComCrypto:
    """企业微信消息加解密（AES-256-CBC，PKCS7 块大小 32）。"""

    BLOCK_SIZE = 32

    def __init__(self, token: str, encoding_aes_key: str, corp_id: str):
        self.token = token
        self.corp_id = corp_id
        # encoding_aes_key 是 43 字符，Base64 解码后得到 32 字节 AES 密钥
        self.aes_key = base64.b64decode(encoding_aes_key + "=")

    @staticmethod
    def _pkcs7_pad(data: bytes) -> bytes:
        pad_len = WeComCrypto.BLOCK_SIZE - (len(data) % WeComCrypto.BLOCK_SIZE)
        return data + bytes([pad_len] * pad_len)

    @staticmethod
    def _pkcs7_unpad(data: bytes) -> bytes:
        pad_len = data[-1]
        if pad_len < 1 or pad_len > WeComCrypto.BLOCK_SIZE:
            raise ValueError(f"Invalid PKCS7 padding: {pad_len}")
        if data[-pad_len:] != bytes([pad_len] * pad_len):
            raise ValueError("Corrupted PKCS7 padding")
        return data[:-pad_len]

    def decrypt(self, encrypted: str) -> str:
        """解密企业微信回调消息，返回 XML 明文。"""
        from Crypto.Cipher import AES

        cipher_data = base64.b64decode(encrypted)
        iv = self.aes_key[:16]
        cipher = AES.new(self.aes_key, AES.MODE_CBC, iv)
        plain = self._pkcs7_unpad(cipher.decrypt(cipher_data))
        # 结构: 16字节随机 + 4字节消息长度(网络序) + XML内容 + corp_id
        msg_len = struct.unpack("!I", plain[16:20])[0]
        content = plain[20:20 + msg_len].decode("utf-8")
        from_corp_id = plain[20 + msg_len:].decode("utf-8")
        if from_corp_id != self.corp_id:
            raise ValueError(f"CorpId mismatch: {from_corp_id} != {self.corp_id}")
        return content

    def encrypt(self, reply_msg: str) -> str:
        """加密回复消息，返回 Base64 编码的密文。"""
        from Crypto.Cipher import AES

        msg_bytes = reply_msg.encode("utf-8")
        # 16字节随机 + 4字节消息长度 + 消息内容 + corp_id
        random_bytes = os.urandom(16)
        msg_len = struct.pack("!I", len(msg_bytes))
        plain = random_bytes + msg_len + msg_bytes + self.corp_id.encode("utf-8")
        padded = self._pkcs7_pad(plain)
        iv = self.aes_key[:16]
        cipher = AES.new(self.aes_key, AES.MODE_CBC, iv)
        encrypted = cipher.encrypt(padded)
        return base64.b64encode(encrypted).decode("utf-8")

    def verify_signature(self, msg_signature: str, timestamp: str, nonce: str, encrypt: str) -> bool:
        """验证回调消息签名。"""
        return self._calc_signature(timestamp, nonce, encrypt) == msg_signature

    def generate_signature(self, timestamp: str, nonce: str, encrypt: str) -> str:
        """生成回复消息签名。"""
        return self._calc_signature(timestamp, nonce, encrypt)

    def _calc_signature(self, timestamp: str, nonce: str, encrypt: str) -> str:
        parts = sorted([self.token, timestamp, nonce, encrypt])
        return hashlib.sha1("".join(parts).encode("utf-8")).hexdigest()


# ══════════════════════════════════════
#  WeComClient — 企业微信 API 客户端
# ══════════════════════════════════════

class WeComClient:
    """管理 access_token 生命周期和消息发送。"""

    API_BASE = "https://qyapi.weixin.qq.com/cgi-bin"

    def __init__(self, corp_id: str, corp_secret: str, agent_id: str):
        self.corp_id = corp_id
        self.corp_secret = corp_secret
        self.agent_id = int(agent_id)
        self._access_token: Optional[str] = None
        self._token_expires_at: float = 0

    def get_access_token(self) -> str:
        """获取 access_token，带缓存（提前 300 秒刷新）。"""
        if self._access_token and time.time() < self._token_expires_at - 300:
            return self._access_token
        resp = httpx.get(
            f"{self.API_BASE}/gettoken",
            params={"corpid": self.corp_id, "corpsecret": self.corp_secret},
            timeout=10,
        )
        data = resp.json()
        if data.get("errcode", 0) != 0:
            raise RuntimeError(f"获取access_token失败: {data}")
        self._access_token = data["access_token"]
        self._token_expires_at = time.time() + data.get("expires_in", 7200)
        return self._access_token

    def _invalidate_token(self):
        self._access_token = None
        self._token_expires_at = 0

    def send_text_message(self, user_id: str, content: str) -> dict:
        """发送文本消息给企业微信用户。"""
        return self._send_message(user_id, "text", {"content": content})

    def send_markdown_message(self, user_id: str, content: str) -> dict:
        """发送 Markdown 消息给企业微信用户。"""
        return self._send_message(user_id, "markdown", {"content": content})

    def _send_message(self, user_id: str, msgtype: str, msg_body: dict) -> dict:
        """发送消息，自动处理 token 过期重试。"""
        for attempt in range(2):
            token = self.get_access_token()
            body = {
                "touser": user_id,
                "msgtype": msgtype,
                "agentid": self.agent_id,
                msgtype: msg_body,
            }
            resp = httpx.post(
                f"{self.API_BASE}/message/send",
                params={"access_token": token},
                json=body,
                timeout=10,
            )
            data = resp.json()
            errcode = data.get("errcode", 0)
            if errcode == 0:
                return data
            # token 过期，刷新重试
            if errcode in (40014, 42001) and attempt == 0:
                self._invalidate_token()
                continue
            raise RuntimeError(f"发送消息失败: {data}")
        return data


# ══════════════════════════════════════
#  命令模式定义
# ══════════════════════════════════════

# (正则模式, intent名称) — 高优先级在前
COMMAND_PATTERNS = [
    # 帮助（最高优先级）
    (re.compile(r"^(帮助|help|菜单|menu|功能)$", re.I), "show_help"),
    # 浏览器控制
    (re.compile(r"^(启动浏览器|打开浏览器|启动)$", re.I), "start_browser"),
    (re.compile(r"^(关闭浏览器|停止浏览器|停止|关掉浏览器)$", re.I), "stop_browser"),
    # 自动投递控制（必须在"投递"相关之前）
    (re.compile(r"(开启|打开|启用|开始).*(自动投递|自动搜索)", re.I), "toggle_auto_apply"),
    (re.compile(r"(关闭|停止|暂停|禁用|别投了?|不要投了?|不想投了?).*(自动投递|自动搜索|投递|投了?)", re.I), "toggle_auto_apply"),
    (re.compile(r"^(停止|暂停|别投了?|不要投了?|不想投了?)$", re.I), "toggle_auto_apply"),
    (re.compile(r"^(自动投递|自动搜索)$", re.I), "show_auto_apply"),
    # 自动回复控制
    (re.compile(r"(开启|打开).*(自动回复|回复消息)", re.I), "toggle_auto_reply"),
    (re.compile(r"(关闭|停止|暂停).*(自动回复|回复消息)", re.I), "toggle_auto_reply"),
    (re.compile(r"^(停止回复|暂停回复|关闭回复|开启回复)$", re.I), "toggle_auto_reply"),
    # 城市和关键词设置
    (re.compile(r"(设置|配置|改|添加).*(城市|意向城市)", re.I), "set_cities"),
    (re.compile(r"(查看|看|显示).*(城市|意向城市)", re.I), "show_cities"),
    (re.compile(r"(设置|配置|改|添加).*(关键词|意向)", re.I), "set_keywords"),
    (re.compile(r"(查看|看|显示).*(关键词|意向)", re.I), "show_keywords"),
    # 搜索
    (re.compile(r"(搜索|搜|找|查).*(岗位|工作|职位|job)", re.I), "search_jobs"),
    (re.compile(r"^(搜索|搜|找|查).{2,}", re.I), "search_jobs"),
    # 投递
    (re.compile(r"(批量投递|一键投递|海投|全部投递|手动投递)", re.I), "batch_apply"),
    (re.compile(r"^(投递|投了|申请)$", re.I), "batch_apply"),
    # 统计（必须在"投递"之后，且排除自动投递相关）
    (re.compile(r"(今天|今日|昨天).*(投了|投递|申请|多少|几份|几个)", re.I), "today_stats"),
    (re.compile(r"^(统计|投递情况|投递记录|进度|进展)$", re.I), "today_stats"),
    # 系统状态
    (re.compile(r"(系统|浏览器|运行).*(状态|怎么样|好吗|诊断)", re.I), "system_status"),
    # HR反馈
    (re.compile(r"(回复|反馈|消息|HR|hr).*(什么|有没有|最新|看看|查看)", re.I), "recent_feedback"),
    (re.compile(r"(什么|有没有|最新).*(回复|反馈|消息)", re.I), "recent_feedback"),
    (re.compile(r"(最近|最新).*(回复|反馈|消息)", re.I), "recent_feedback"),
    # 岗位列表
    (re.compile(r"(岗位|职位|工作).*(列表|最近|看看|查看|有哪些)", re.I), "list_jobs"),
    (re.compile(r"(看|查看|列出).*(岗位|职位|工作)", re.I), "list_jobs"),
    # 分析
    (re.compile(r"(分析|评估|看看).*(岗位|JD|jd|职位)", re.I), "analyze_latest"),
    # 收藏
    (re.compile(r"(候选|收藏|短名单|shortlist)", re.I), "list_shortlists"),
]


def _match_intent(text: str) -> Tuple[Optional[str], dict]:
    """快速关键词匹配，返回 (intent, params)。"""
    for pattern, intent in COMMAND_PATTERNS:
        if pattern.search(text):
            params = _extract_params(text, intent)
            return intent, params
    return None, {}


def _extract_params(text: str, intent: str) -> dict:
    """从用户消息中提取命令参数（城市、关键词等）。"""
    params = {}
    if intent == "search_jobs":
        # 提取城市
        for city in CITY_MAP:
            if city in text:
                params["city"] = city
                break
        # 提取关键词：去掉命令词和城市，剩余部分作为关键词
        cleaned = text
        for word in ["搜索", "搜", "找", "查", "岗位", "工作", "职位", "的", "一下", "帮我", "帮我看", "有没有"]:
            cleaned = cleaned.replace(word, " ")
        for city in CITY_MAP:
            cleaned = cleaned.replace(city, " ")
        keywords = cleaned.strip()
        if keywords and len(keywords) >= 2:
            params["keyword"] = keywords
    return params


def _llm_parse_intent(text: str) -> Tuple[Optional[str], dict]:
    """用 LLM 理解自然语言意图。"""
    try:
        from interview.llm_client import llm_chat_deepseek

        system_prompt = """你是一个智能求职助手机器人的意图分类器。用户会用自然语言和你交流，你需要理解他们的意图并分类。

可选意图：
- search_jobs: 搜索岗位（用户想找工作/搜索职位）
- batch_apply: 批量投递（用户想投递/申请岗位）
- today_stats: 查看统计（用户想知道今天投了多少/进度）
- recent_feedback: 查看HR回复/反馈
- list_jobs: 查看岗位列表
- analyze_latest: 分析岗位JD
- show_help: 查看帮助/菜单
- system_status: 查看系统状态
- list_shortlists: 查看收藏
- start_browser: 启动浏览器
- stop_browser: 关闭浏览器
- toggle_auto_apply: 开启/关闭自动投递（从content判断是开启还是关闭）
- toggle_auto_reply: 开启/关闭自动回复
- set_cities: 设置意向城市
- set_keywords: 设置意向关键词
- show_cities: 查看当前城市设置
- show_keywords: 查看当前关键词设置
- show_auto_apply: 查看自动投递状态
- unknown: 无法识别

请严格输出JSON，格式：{"intent": "xxx", "params": {"keyword": "...", "city": "..."}}

注意：
- 如果用户提到城市，提取到 params.city
- 如果用户提到搜索关键词，提取到 params.keyword
- toggle_auto_apply 和 toggle_auto_reply 需要保留原始 content 用于判断开关
- params 中只放有值的字段
- 只输出JSON，不要其他文字"""

        messages = [{"role": "user", "content": text}]
        raw = llm_chat_deepseek(messages, system_prompt=system_prompt, temperature=0.1)
        raw = raw.strip()

        # 尝试解析JSON
        json_match = re.search(r"\{.*\}", raw, re.DOTALL)
        if json_match:
            parsed = json.loads(json_match.group())
            intent = parsed.get("intent", "unknown")
            params = parsed.get("params", {})
            if intent == "unknown":
                return None, {}
            return intent, params
    except Exception as e:
        print(f"[企微] LLM意图解析失败: {e}")
    return None, {}


# ══════════════════════════════════════
#  WeComMessageHandler — 消息处理核心
# ══════════════════════════════════════

class WeComMessageHandler:
    """解析企业微信消息，路由到业务 handler，格式化回复。"""

    def __init__(self, client: WeComClient, crypto: WeComCrypto, holder: dict):
        self.client = client
        self.crypto = crypto
        self._holder = holder  # 可变容器，始终持有最新的 automation 和 run_pw

    @property
    def automation(self):
        return self._holder.get("automation")

    @property
    def _run_pw(self):
        return self._holder.get("run_pw")

    def handle_callback(self, body: bytes, msg_signature: str, timestamp: str, nonce: str) -> Tuple[str, int]:
        """处理企业微信回调消息，返回 (响应体, HTTP状态码)。"""
        try:
            root = ET.fromstring(body)
            encrypt_elem = root.find("Encrypt")
            if encrypt_elem is None:
                return "success", 200
            encrypted = encrypt_elem.text

            # 验证签名
            if not self.crypto.verify_signature(msg_signature, timestamp, nonce, encrypted):
                print("[企微] 签名验证失败")
                return "success", 200

            # 解密消息
            decrypted = self.crypto.decrypt(encrypted)
            msg_root = ET.fromstring(decrypted)

            msg_type = msg_root.findtext("MsgType", "")
            from_user = msg_root.findtext("FromUserName", "")

            # 事件消息
            if msg_type == "event":
                event = msg_root.findtext("Event", "")
                if event == "enter_agent":
                    return self._build_reply_xml(from_user, "你好！发送「帮助」查看可用命令。"), 200
                return "success", 200

            # 文本消息
            if msg_type == "text":
                content = msg_root.findtext("Content", "").strip()
                if not content:
                    return "success", 200

                reply_text = self._handle_text_message(from_user, content)
                return self._build_reply_xml(from_user, reply_text), 200

            # 其他消息类型
            return self._build_reply_xml(from_user, "暂时只支持文本消息哦～\n发送「帮助」查看可用命令。"), 200

        except Exception as e:
            print(f"[企微] 处理回调异常: {e}")
            return "success", 200

    def _handle_text_message(self, from_user: str, content: str) -> str:
        """路由文本消息到对应 handler，优先用 LLM 理解意图。"""
        # Stage 1: LLM 理解自然语言意图
        intent, params = _llm_parse_intent(content)

        # Stage 2: 关键词兜底
        if not intent:
            intent, params = _match_intent(content)

        if not intent:
            return self._handle_unknown(content)

        # Stage 3: 执行并返回
        try:
            handler = getattr(self, f"_cmd_{intent}", None)
            if handler:
                # 把原始消息内容传给需要它的命令（如设置关键词）
                params.setdefault("content", content)
                result = handler(from_user, **params)
                return result
            return self._handle_unknown(content)
        except Exception as e:
            print(f"[企微] 命令执行异常 [{intent}]: {e}")
            return f"执行出错了: {e}"

    # ── 命令 Handlers ──

    def _spawn_bg_task(self, coro):
        """在后台执行异步任务，兼容 async 和 sync 调用环境。"""
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(coro)
        except RuntimeError:
            # 没有运行中的事件循环（如从普通线程调用），用线程池执行
            import concurrent.futures
            def _run():
                asyncio.run(coro)
            threading.Thread(target=_run, daemon=True).start()

    def _cmd_show_help(self, from_user: str, **kwargs) -> str:
        return (
            "👋 你好！我是你的求职助手\n"
            "━━━━━━━━━━━━━━━\n"
            "🔍 搜索岗位 —— 「帮我找AI开发的工作」\n"
            "📮 投递简历 —— 「投递」「海投」\n"
            "📊 查看统计 —— 「今天投了多少」\n"
            "💬 HR回复 —— 「有什么回复」\n"
            "📃 岗位列表 —— 「看看岗位」\n"
            "🔬 分析JD —— 「分析岗位」\n"
            "⭐ 收藏列表 —— 「收藏」\n"
            "🖥️ 系统状态 —— 「系统怎么样」\n"
            "━━━━ 控制 ━━━━\n"
            "🤖 自动投递 —— 「开启/关闭自动投递」\n"
            "💬 自动回复 —— 「开启/关闭自动回复」\n"
            "🏙️ 意向城市 —— 「设置城市 北京,上海」\n"
            "🏷️ 关键词 —— 「设置关键词 AI,大模型」\n"
            "━━━━━━━━━━━━━━━\n"
            "💡 直接用自然语言和我聊天就行～"
        )

    def _cmd_search_jobs(self, from_user: str, keyword: str = "", city: str = "", **kwargs) -> str:
        """搜索岗位 —— 后台执行，结果通过消息推送。"""
        if not self.automation or self.automation.page is None:
            return "❌ 浏览器未启动，请先在 Web 控制台启动浏览器。"

        kw = keyword or get_setting("search_keywords", "AI Agent").split(",")[0].strip()
        city_name = city or "全国"
        city_code = CITY_MAP.get(city_name, "100010000")

        # 异步执行搜索
        self._spawn_bg_task(self._async_search(from_user, kw, city_name, city_code))
        return f"🔍 正在搜索「{kw}」({city_name})，请稍候..."

    async def _async_search(self, from_user: str, keyword: str, city_name: str, city_code: str):
        """后台搜索任务，完成后推送结果。"""
        try:
            jobs = await self._run_pw(self.automation.search, keyword, city_code)

            # 保存到数据库
            saved = 0
            for j in jobs:
                j["url"] = urljoin("https://www.zhipin.com", j.get("url", ""))
                if j.get("url"):
                    existing = get_application_by_url(j["url"])
                    if existing:
                        update_application_from_job(existing["id"], j)
                    else:
                        aid = add_application(j)
                        if aid:
                            saved += 1

            # 格式化结果
            total = len(jobs)
            lines = [f"✅ 搜索完成！找到 {total} 个「{keyword}」岗位（{city_name}），已保存 {saved} 条\n"]
            for i, j in enumerate(jobs[:8], 1):
                title = j.get("title", "未知岗位")
                company = j.get("company", "未知公司")
                salary = j.get("salary", "")
                lines.append(f"{i}. {title} - {company} ({salary})")

            if total > 8:
                lines.append(f"\n...还有 {total - 8} 个岗位，可在 Web 控制台查看完整列表")

            result = "\n".join(lines)
            self.client.send_text_message(from_user, result)

        except Exception as e:
            print(f"[企微] 后台搜索异常: {e}")
            self.client.send_text_message(from_user, f"❌ 搜索失败: {e}")

    def _cmd_batch_apply(self, from_user: str, **kwargs) -> str:
        """批量投递 —— 后台执行。"""
        if not self.automation or self.automation.page is None:
            return "❌ 浏览器未启动，请先在 Web 控制台启动浏览器。"

        daily_limit = int(get_setting("daily_apply_limit", "9999"))
        today_count = get_today_application_count()
        if today_count >= daily_limit:
            return f"⚠️ 今日投递已达上限（{today_count}/{daily_limit}），明天再来吧！"

        pending = get_pending_applications(limit=daily_limit - today_count)
        if not pending:
            return "📭 没有待投递的岗位，请先搜索岗位。"

        self._spawn_bg_task(self._async_apply(from_user, pending))
        return f"📮 正在投递 {len(pending)} 个岗位（今日已投 {today_count}），请稍候..."

    async def _async_apply(self, from_user: str, pending: list):
        """后台批量投递任务。"""
        try:
            urls = [p["job_url"] for p in pending if p.get("job_url")]
            greeting = get_setting("greeting_template", "")
            results = await self._run_pw(self.automation.apply_batch, urls, greeting)

            success = sum(1 for r in results if r.get("success"))
            fail = len(results) - success
            today_count = get_today_application_count()

            lines = [
                f"✅ 批量投递完成！",
                f"成功: {success} 条 | 失败: {fail} 条",
                f"今日已投: {today_count} 条",
            ]

            # 列出失败的
            failed = [r for r in results if not r.get("success")]
            if failed[:3]:
                lines.append("\n❌ 失败详情:")
                for r in failed[:3]:
                    lines.append(f"  · {r.get('error', '未知错误')[:50]}")

            self.client.send_text_message(from_user, "\n".join(lines))

        except Exception as e:
            print(f"[企微] 后台投递异常: {e}")
            self.client.send_text_message(from_user, f"❌ 批量投递失败: {e}")

    def _cmd_today_stats(self, from_user: str, **kwargs) -> str:
        """今日投递统计。"""
        today_count = get_today_application_count()
        pending_count = get_today_pending_count()
        daily_limit = int(get_setting("daily_apply_limit", "9999"))
        hr_replies_24h = count_hours_replied_in_range(24)
        high_interest = count_interest_level("high")
        medium_interest = count_interest_level("medium")

        # 获取每日统计详情
        stats = get_daily_stats()
        messages_sent = stats.get("messages_sent", 0) if stats else 0
        messages_received = stats.get("messages_received", 0) if stats else 0
        auto_replies = stats.get("auto_replies_sent", 0) if stats else 0

        return (
            f"📊 今日投递统计\n"
            f"━━━━━━━━━━━━━━━\n"
            f"📮 已投递: {today_count}/{daily_limit} 条\n"
            f"📋 待处理: {pending_count} 条\n"
            f"━━━━━━━━━━━━━━━\n"
            f"💬 HR回复(24h): {hr_replies_24h} 条\n"
            f"🔥 高意向: {high_interest} 个\n"
            f"📌 中意向: {medium_interest} 个\n"
            f"━━━━━━━━━━━━━━━\n"
            f"📤 发消息: {messages_sent} 条\n"
            f"📥 收消息: {messages_received} 条\n"
            f"🤖 自动回复: {auto_replies} 条"
        )

    def _cmd_recent_feedback(self, from_user: str, **kwargs) -> str:
        """最近 HR 反馈。"""
        convos = list_active_conversations()
        if not convos:
            return "💬 暂无 HR 对话记录。"

        lines = ["💬 最近 HR 动态\n━━━━━━━━━━━━━━━"]
        for i, c in enumerate(convos[:8], 1):
            hr_name = c.get("hr_name", "未知")
            company = c.get("hr_company", "")
            last_msg = c.get("last_message_text", "")
            interest = c.get("interest_level", "")
            from_who = "HR" if c.get("last_message_from") == "hr" else "我"

            # 兴趣度标记
            interest_tag = {"high": "🔥", "medium": "📌", "low": "💤"}.get(interest, "")

            # 截断消息
            if last_msg and len(last_msg) > 30:
                last_msg = last_msg[:30] + "..."

            lines.append(f"{i}. {interest_tag} {hr_name}({company})")
            lines.append(f"   {from_who}: {last_msg}")

        return "\n".join(lines)

    def _cmd_list_jobs(self, from_user: str, status: str = "", **kwargs) -> str:
        """查看岗位列表。"""
        jobs = list_applications(status or None, limit=10)
        if not jobs:
            return "📋 暂无岗位记录，请先搜索岗位。"

        lines = [f"📋 最近岗位列表（{len(jobs)} 条）\n━━━━━━━━━━━━━━━"]
        for i, j in enumerate(jobs, 1):
            title = j.get("job_title", "未知")
            company = j.get("company", "")
            salary = j.get("salary", "")
            st = j.get("status", "")
            status_icon = {"pending": "⬜", "applied": "✅", "skipped": "⏭️"}.get(st, "❓")
            lines.append(f"{i}. {status_icon} {title} - {company} ({salary})")

        return "\n".join(lines)

    def _cmd_analyze_latest(self, from_user: str, **kwargs) -> str:
        """AI 分析最新岗位 JD —— 后台执行。"""
        jobs = list_applications(limit=1)
        if not jobs:
            return "📭 没有可分析的岗位，请先搜索。"

        job = jobs[0]
        self._spawn_bg_task(self._async_analyze(from_user, job))
        return f"🔬 正在分析「{job.get('job_title', '')}」的 JD，请稍候..."

    async def _async_analyze(self, from_user: str, job: dict):
        """后台 AI 分析任务。"""
        try:
            from interview.llm_client import llm_chat_deepseek

            resume = get_setting("resume_summary", "")
            title = job.get("job_title", "")
            company = job.get("company", "")
            desc = job.get("description", "")

            prompt = f"""请分析以下岗位JD，评估与求职者的匹配度：

岗位: {title}
公司: {company}
JD: {desc[:800]}

求职者简历摘要: {resume[:500] if resume else '未提供'}

请从以下维度分析：
1. 匹配度（0-100分）
2. 关键技能要求
3. 求职者的优势
4. 需要补充的技能
5. 投递建议

简洁输出，每点2-3句话。"""

            messages = [{"role": "user", "content": prompt}]
            result = llm_chat_deepseek(messages, temperature=0.3)

            self.client.send_text_message(from_user, f"🔬 JD 分析结果\n━━━━━━━━━━━━━━━\n{result}")

        except Exception as e:
            print(f"[企微] 后台分析异常: {e}")
            self.client.send_text_message(from_user, f"❌ 分析失败: {e}")

    def _cmd_system_status(self, from_user: str, **kwargs) -> str:
        """系统运行状态。"""
        browser_ok = self.automation is not None and self.automation.page is not None
        today_count = get_today_application_count()
        daily_limit = int(get_setting("daily_apply_limit", "9999"))
        pending = get_today_pending_count()
        convos = list_active_conversations()

        return (
            f"🖥️ 系统状态\n"
            f"━━━━━━━━━━━━━━━\n"
            f"🌐 浏览器: {'✅ 运行中' if browser_ok else '❌ 未启动'}\n"
            f"📮 今日投递: {today_count}/{daily_limit}\n"
            f"📋 待处理: {pending} 条\n"
            f"💬 活跃对话: {len(convos)} 个\n"
            f"━━━━━━━━━━━━━━━\n"
            f"💡 如需启动浏览器，请在 Web 控制台操作"
        )

    def _cmd_list_shortlists(self, from_user: str, **kwargs) -> str:
        """查看收藏列表。"""
        items = list_shortlists(limit=10)
        if not items:
            return "⭐ 暂无收藏岗位。"

        lines = [f"⭐ 收藏列表（{len(items)} 条）\n━━━━━━━━━━━━━━━"]
        for i, s in enumerate(items, 1):
            title = s.get("job_title", "未知")
            company = s.get("company", "")
            salary = s.get("salary", "")
            note = s.get("note", "")
            note_str = f" [{note}]" if note else ""
            lines.append(f"{i}. {title} - {company} ({salary}){note_str}")

        return "\n".join(lines)

    def _cmd_set_keywords(self, from_user: str, content: str = "", **kwargs) -> str:
        """设置意向岗位关键词。"""
        # 从消息中提取关键词部分
        import re as _re
        # 去掉命令词，提取剩余内容作为关键词
        cleaned = content
        for word in ["设置", "配置", "关键词", "意向", "为", "：", ":", "改成", "改为"]:
            cleaned = cleaned.replace(word, " ")
        keywords = cleaned.strip()
        if not keywords or len(keywords) < 2:
            return (
                "📝 设置意向岗位关键词\n"
                "━━━━━━━━━━━━━━━\n"
                "格式: 设置关键词 AI,大模型,算法\n"
                "（逗号分隔多个关键词）\n\n"
                f"当前关键词: {get_setting('auto_reply_keywords', '未设置')}"
            )
        # 规范化：中文逗号转英文逗号，去空格
        keywords = keywords.replace("，", ",").replace("、", ",")
        set_setting("auto_reply_keywords", keywords)
        return f"✅ 意向关键词已更新为:\n{keywords}\n\n只回复岗位标题包含这些关键词的HR消息。"

    def _cmd_show_keywords(self, from_user: str, **kwargs) -> str:
        """查看当前意向关键词。"""
        kw = get_setting("auto_reply_keywords", "")
        if kw:
            return f"📋 当前意向关键词:\n{kw}\\n\n只回复岗位标题包含这些关键词的HR消息。\n发送「设置关键词 xxx」修改。"
        else:
            return "📋 意向关键词未设置（当前回复所有HR消息）\n\n发送「设置关键词 AI,大模型」来设置。"

    def _cmd_toggle_auto_apply(self, from_user: str, content: str = "", **kwargs) -> str:
        """开启/关闭自动投递。"""
        if any(kw in content for kw in ["开启", "打开", "启用", "开始"]):
            set_setting("auto_apply_enabled", "true")
            # 恢复监控
            try:
                httpx.post("http://127.0.0.1:8010/api/monitor/resume", timeout=2)
            except Exception:
                pass
            keywords = get_setting("search_keywords", "AI Agent")
            cities = get_setting("search_cities", get_setting("search_city", "全国"))
            # 触发实际投递
            try:
                resp = httpx.post("http://127.0.0.1:8010/api/system/auto-apply", timeout=5)
                if resp.status_code == 200:
                    return (
                        f"✅ 自动投递已启动\n"
                        f"━━━━━━━━━━━━━━━\n"
                        f"🔍 关键词: {keywords}\n"
                        f"🏙️ 城市: {cities}\n"
                        f"📮 投递中，完成后会通知你\n\n"
                        f"发送「停止」随时停止"
                    )
                else:
                    return f"⚠️ 启动失败: {resp.text}"
            except Exception as e:
                return f"❌ 启动失败: {e}"
        else:
            set_setting("auto_apply_enabled", "false")
            # 通知主服务暂停监控
            try:
                httpx.post("http://127.0.0.1:8010/api/monitor/pause", timeout=2)
            except Exception:
                pass
            return "⏹️ 自动投递已停止\n\n当前投递任务会在本轮结束后停止。\n发送「开启自动投递」重新启用。"

    def _cmd_toggle_auto_reply(self, from_user: str, content: str = "", **kwargs) -> str:
        """开启/关闭自动回复。"""
        if any(kw in content for kw in ["开启", "打开", "启用"]):
            set_setting("auto_reply_enabled", "true")
            return "✅ 自动回复已开启\n\n发送「关闭自动回复」停止。"
        else:
            set_setting("auto_reply_enabled", "false")
            return "⏹️ 自动回复已关闭\n\n你可以在BOSS直聘上手动回复。\n发送「开启自动回复」恢复。"

    def _cmd_start_browser(self, from_user: str, **kwargs) -> str:
        """启动浏览器。"""
        try:
            resp = httpx.post("http://127.0.0.1:8010/api/system/start", timeout=5)
            data = resp.json()
            if data.get("status") == "already_started":
                return "🌐 浏览器已经在运行中了"
            elif data.get("status") == "started":
                return "✅ 浏览器已启动\n\n请在弹出的浏览器窗口中登录 BOSS 直聘。"
            else:
                return f"⚠️ 启动结果: {data.get('status', '未知')}\n{data.get('message', '')}"
        except Exception as e:
            return f"❌ 启动失败: {e}"

    def _cmd_stop_browser(self, from_user: str, **kwargs) -> str:
        """关闭浏览器。"""
        try:
            resp = httpx.post("http://127.0.0.1:8010/api/system/stop", timeout=5)
            data = resp.json()
            if data.get("status") == "stopped":
                return "⏹️ 浏览器已关闭"
            elif data.get("status") == "not_running":
                return "🌐 浏览器本来就没在运行"
            else:
                return f"⚠️ 结果: {data.get('status', '未知')}"
        except Exception as e:
            return f"❌ 关闭失败: {e}"

    def _cmd_set_cities(self, from_user: str, content: str = "", **kwargs) -> str:
        """设置意向城市。"""
        import re as _re
        cleaned = content
        for word in ["设置", "配置", "改", "城市", "意向城市", "为", "：", ":", "改成", "改为"]:
            cleaned = cleaned.replace(word, " ")
        cities = cleaned.strip()
        if not cities or len(cities) < 2:
            return (
                "🏙️ 设置意向城市\n"
                "━━━━━━━━━━━━━━━\n"
                "格式: 设置城市 北京,上海,深圳\n"
                "（逗号分隔，按优先级排序）\n\n"
                f"当前城市: {get_setting('search_cities', get_setting('search_city', '全国'))}"
            )
        cities = cities.replace("，", ",").replace("、", ",")
        set_setting("search_cities", cities)
        set_setting("search_city", cities.split(",")[0].strip())
        return f"✅ 意向城市已更新为:\n{cities}\n\n搜索优先级从左到右，先搜先投。"

    def _cmd_show_cities(self, from_user: str, **kwargs) -> str:
        """查看当前意向城市。"""
        cities = get_setting("search_cities", get_setting("search_city", "全国"))
        keywords = get_setting("search_keywords", "AI Agent")
        return (
            f"🏙️ 当前意向城市:\n{cities}\n\n"
            f"🔍 搜索关键词: {keywords}\n\n"
            f"发送「设置城市 北京,上海」修改"
        )

    def _cmd_show_auto_apply(self, from_user: str, **kwargs) -> str:
        """查看自动投递状态。"""
        enabled = get_setting("auto_apply_enabled", "false") == "true"
        keywords = get_setting("search_keywords", "AI Agent")
        cities = get_setting("search_cities", get_setting("search_city", "全国"))
        limit = get_setting("daily_apply_limit", "15")
        status = "✅ 已开启" if enabled else "❌ 已关闭"
        return (
            f"📮 自动投递状态\n"
            f"━━━━━━━━━━━━━━━\n"
            f"状态: {status}\n"
            f"🔍 关键词: {keywords}\n"
            f"🏙️ 城市: {cities}\n"
            f"📊 每日上限: {limit} 条\n\n"
            f"发送「开启/关闭自动投递」切换"
        )

    def _handle_unknown(self, content: str) -> str:
        """无法识别的消息，用 LLM 生成友好回复。"""
        try:
            from interview.llm_client import llm_chat_deepseek

            prompt = f"""用户发来一条消息，但系统无法识别意图。请用友好、简洁的方式回复用户，告诉他们你可以做什么。

用户消息: {content}

你可以帮用户做的事情：
1. 搜索岗位 - "搜一下AI开发"
2. 投递简历 - "投递"、"海投"
3. 查看统计 - "今天投了多少"
4. 查看HR回复 - "有什么回复"
5. 开启/关闭自动投递 - "开启自动投递"
6. 设置意向城市 - "设置城市 北京,上海"
7. 设置关键词 - "设置关键词 AI,大模型"

请用轻松自然的语气回复，不要太长。"""

            messages = [{"role": "user", "content": prompt}]
            reply = llm_chat_deepseek(messages, temperature=0.7)
            return reply.strip()
        except Exception:
            return (
                f"🤔 没太明白你的意思，试试这些命令：\n\n"
                f"🔍 「搜一下AI开发」\n"
                f"📮 「投递」\n"
                f"📊 「今天投了多少」\n"
                f"💬 「有什么回复」\n\n"
                f"发送「帮助」查看完整命令列表"
            )

    # ── 回复 XML 构建 ──

    def _build_reply_xml(self, to_user: str, content: str) -> str:
        """构建企业微信回复 XML（加密）。"""
        timestamp = str(int(time.time()))
        nonce = str(random.randint(100000, 999999))

        # 构建明文回复 XML
        reply_xml = f"""<xml>
<ToUserName><![CDATA[{to_user}]]></ToUserName>
<FromUserName><![CDATA[{self.crypto.corp_id}]]></FromUserName>
<CreateTime>{timestamp}</CreateTime>
<MsgType><![CDATA[text]]></MsgType>
<Content><![CDATA[{content}]]></Content>
</xml>"""

        # 加密
        encrypted = self.crypto.encrypt(reply_xml)
        signature = self.crypto.generate_signature(timestamp, nonce, encrypted)

        return f"""<xml>
<Encrypt><![CDATA[{encrypted}]]></Encrypt>
<MsgSignature><![CDATA[{signature}]]></MsgSignature>
<TimeStamp>{timestamp}</TimeStamp>
<Nonce><![CDATA[{nonce}]]></Nonce>
</xml>"""


# ══════════════════════════════════════
#  模块级单例和初始化
# ══════════════════════════════════════

_crypto: Optional[WeComCrypto] = None
_client: Optional[WeComClient] = None
_handler: Optional[WeComMessageHandler] = None
# 用可变容器保持 automation 引用，浏览器启动后自动生效
_automation_holder = {"automation": None, "run_pw": None}


def init_wecom(automation_ref, run_pw_fn) -> bool:
    """从 boss_app.py 启动时调用，初始化企业微信机器人。"""
    global _crypto, _client, _handler

    # 保存引用到可变容器（即使 automation 当前为 None，后续也会自动更新）
    _automation_holder["automation"] = automation_ref
    _automation_holder["run_pw"] = run_pw_fn

    corp_id = get_setting("wecom_corpid", "")
    corp_secret = get_setting("wecom_corpsecret", "")
    agent_id = get_setting("wecom_agentid", "")
    token = get_setting("wecom_token", "")
    aes_key = get_setting("wecom_encoding_aes_key", "")

    if not all([corp_id, corp_secret, agent_id, token, aes_key]):
        print("[企微] 配置不完整，跳过初始化（需配置: wecom_corpid, wecom_corpsecret, wecom_agentid, wecom_token, wecom_encoding_aes_key）")
        return False

    try:
        _crypto = WeComCrypto(token, aes_key, corp_id)
        _client = WeComClient(corp_id, corp_secret, agent_id)
        _handler = WeComMessageHandler(_client, _crypto, _automation_holder)
        print("[企微] 初始化完成 ✓")
        return True
    except Exception as e:
        print(f"[企微] 初始化失败: {e}")
        return False


def get_handler() -> Optional[WeComMessageHandler]:
    return _handler


def update_automation(automation_ref):
    """浏览器启动后调用，更新 automation 引用。"""
    _automation_holder["automation"] = automation_ref


def get_crypto() -> Optional[WeComCrypto]:
    return _crypto


def get_client() -> Optional[WeComClient]:
    return _client


def reload_wecom(automation_ref, run_pw_fn) -> bool:
    """重新加载企业微信配置（设置更新后调用）。"""
    return init_wecom(automation_ref, run_pw_fn)
