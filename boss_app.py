#!/usr/bin/env python3
"""
BOSS直聘自动化控制台 —— FastAPI 后端
提供 REST API + WebSocket + 后台监控循环。
用法: python boss_app.py --port 8000
"""

import argparse
import asyncio
import json
import os
import random
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Optional, List
from urllib.parse import urljoin

from fastapi import FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from boss_automation import BossAutomation
from boss_state import (
    add_application,
    get_application,
    get_application_by_url,
    update_application_from_job,
    list_applications,
    update_application_status,
    get_today_application_count,
    get_or_create_conversation,
    get_conversation,
    list_active_conversations,
    add_message,
    get_messages,
    replace_conversation_messages,
    update_conversation_last_message,
    update_conversation_status,
    set_auto_reply,
    get_setting,
    set_setting,
    get_all_settings,
    get_daily_stats,
    get_wechat_exchanges,
    get_today_pending_count,
    count_hours_replied_in_range,
    count_interest_level,
    add_to_shortlist,
    remove_from_shortlist,
    list_shortlists,
    is_in_shortlist,
    add_resume_file,
    list_resume_files,
    get_resume_file,
    delete_resume_file,
    add_resume_optimization,
    list_resume_optimizations,
)
from boss_replier import generate_greeting
from wecom_bot import init_wecom, reload_wecom, get_handler, get_crypto, update_automation
from wcferry_bot import init_wcferry

# ── FastAPI 应用 ──
app = FastAPI(title="BOSS直聘自动化控制台", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

static_dir = Path(__file__).parent / "static"
static_dir.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

# ── 全局状态 ──
automation: Optional[BossAutomation] = None
monitor_task: Optional[asyncio.Task] = None
ws_clients: List[WebSocket] = []
monitor_paused: bool = False
browser_sync_lock: Optional[asyncio.Lock] = None


@app.on_event("startup")
async def on_startup():
    global automation, monitor_task, browser_sync_lock
    browser_sync_lock = asyncio.Lock()
    # 清理旧垃圾会话 + 合并同名重复会话
    try:
        from boss_state import get_db

        db = get_db()
        junk_names = [
            "HR",
            "你好",
            "消息",
            "未知HR",
            "AI简历",
            "简历更新",
            "附件简历制作",
            "附件上传",
        ]
        for name in junk_names:
            db.execute("DELETE FROM conversations WHERE hr_name = ?", (name,))
        db.execute("DELETE FROM conversations WHERE hr_name IS NULL OR length(hr_name) < 2")
        # 合并同名重复：保留最早的，把重复的改成 closed
        db.execute("""
            UPDATE conversations SET status = 'closed'
            WHERE id NOT IN (
                SELECT MIN(id) FROM conversations WHERE status != 'closed' GROUP BY hr_name
            ) AND status != 'closed'
        """)
        db.commit()
    except Exception:
        pass
    if automation is not None and automation.page is not None:
        monitor_task = asyncio.create_task(chat_monitor_loop())

    # 初始化企业微信机器人
    try:
        init_wecom(automation, _run_pw)
    except Exception as e:
        print(f"[企微] 初始化失败: {e}")

    # WeChatFerry（需要旧版微信 WeChat.exe 3.9.x，新版微信不支持，按需启用）
    # try:
    #     init_wcferry(automation, asyncio.get_event_loop())
    # except Exception as e:
    #     print(f"[WCFerry] 初始化失败: {e}")


# Playwright 同步 API 要求所有操作在同一线程 —— 用单线程池保证
_playwright_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pw")


async def _run_pw(fn, *args):
    """在 Playwright 专属线程中执行同步操作，清除该线程的 asyncio 状态。"""

    def _wrapper():
        # Playwright sync API 检测到 event loop 会拒绝运行，先清掉
        try:
            asyncio.set_event_loop(None)
        except Exception:
            pass
        return fn(*args)

    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_playwright_executor, _wrapper)


# BOSS直聘城市代码（按省份分组）
CITY_MAP = {
    # 山东省
    "济南": "101120100",
    "青岛": "101120200",
    "淄博": "101120300",
    "德州": "101120400",
    "烟台": "101120500",
    "潍坊": "101120600",
    "济宁": "101120700",
    "泰安": "101120800",
    "临沂": "101120900",
    "菏泽": "101121000",
    "滨州": "101121100",
    "东营": "101121200",
    "威海": "101121300",
    "枣庄": "101121400",
    "日照": "101121500",
    "聊城": "101121700",
    # 一线城市
    "北京": "101010100",
    "上海": "101020100",
    "广州": "101280100",
    "深圳": "101280600",
    # 新一线城市
    "成都": "101270100",
    "杭州": "101210100",
    "武汉": "101200100",
    "南京": "101190100",
    "重庆": "101040100",
    "西安": "101110100",
    "长沙": "101250100",
    "天津": "101030100",
    "苏州": "101190400",
    "郑州": "101180100",
    "东莞": "101281600",
    "沈阳": "101070100",
    "宁波": "101210400",
    "昆明": "101290100",
    # 其他省会城市
    "合肥": "101220100",
    "福州": "101230100",
    "厦门": "101230200",
    "南昌": "101240100",
    "贵阳": "101260100",
    "南宁": "101300100",
    "太原": "101100100",
    "石家庄": "101090100",
    "哈尔滨": "101050100",
    "长春": "101060100",
    "兰州": "101160100",
    "乌鲁木齐": "101130100",
    "呼和浩特": "101080100",
    "拉萨": "101140100",
    "西宁": "101150100",
    "银川": "101170100",
    "海口": "101310100",
    "三亚": "101310200",
    # 特殊选项
    "全国": "100010000",
}


def _normalize_job_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        return ""
    return urljoin("https://www.zhipin.com", url)


def _search_job_payload(job: dict, application: Optional[dict] = None) -> dict:
    """统一搜索结果和数据库记录的字段名，方便前端直接渲染。"""
    application = application or {}
    return {
        "id": application.get("id"),
        "job_title": application.get("job_title") or job.get("title", ""),
        "company": application.get("company") or job.get("company", ""),
        "salary": application.get("salary") or job.get("salary", ""),
        "job_url": application.get("job_url") or _normalize_job_url(job.get("url", "")),
        "city": application.get("city") or job.get("city", ""),
        "experience": application.get("experience") or job.get("experience", ""),
        "education": application.get("education") or job.get("education", ""),
        "hr_name": application.get("hr_name") or job.get("hr_name", ""),
        "hr_title": application.get("hr_title") or job.get("hr_title", ""),
        "description": application.get("description") or job.get("description", ""),
        "status": application.get("status") or ("pending" if job.get("url") else "missing_url"),
    }


def _clean_messages_for_web(messages: List[dict]) -> List[dict]:
    """清理 BOSS DOM 里混入的已读/送达状态，保持 Web 端只展示聊天正文。"""
    cleaned = []
    status_words = ("已读", "未读", "送达", "发送失败", "已发送")
    for msg in messages:
        item = dict(msg)
        content = (item.get("content") or "").strip()
        for word in status_words:
            if content.startswith(word):
                content = content[len(word) :].strip()
            if content.endswith(word):
                content = content[: -len(word)].strip()
        item["content"] = content
        if content:
            cleaned.append(item)
    return cleaned


# ══════════════════════════════════════
#  Pydantic Models
# ══════════════════════════════════════


class SearchRequest(BaseModel):
    keyword: str = "AI Agent"
    city: str = "淄博"
    welfare: Optional[str] = None  # 福利筛选 如 "双休,五险一金"
    limit: int = 60


class ApplyRequest(BaseModel):
    job_url: str
    greeting: Optional[str] = None


class ApplyBatchRequest(BaseModel):
    job_urls: List[str]
    greeting: Optional[str] = None


class AnalyzeRequest(BaseModel):
    job_url: str
    job_title: Optional[str] = ""
    company: Optional[str] = ""
    description: Optional[str] = ""


class SendMessageRequest(BaseModel):
    content: str


class SettingsUpdate(BaseModel):
    greeting_template: Optional[str] = None
    greeting_enabled: Optional[str] = None
    ai_reply_style: Optional[str] = None
    daily_apply_limit: Optional[str] = None
    auto_reply_enabled: Optional[str] = None
    auto_reply_keywords: Optional[str] = None  # 意向岗位关键词（逗号分隔）
    min_reply_delay_sec: Optional[str] = None
    max_reply_delay_sec: Optional[str] = None
    batch_delay_min_sec: Optional[str] = None
    batch_delay_max_sec: Optional[str] = None
    resume_summary: Optional[str] = None
    wechat_id: Optional[str] = None
    search_keywords: Optional[str] = None  # 逗号分隔的搜索关键词
    search_city: Optional[str] = None  # 搜索城市（单个，兼容旧版）
    search_cities: Optional[str] = None  # 意向城市列表（逗号分隔，按优先级排序）
    auto_apply_enabled: Optional[str] = None  # 自动投递开关
    selector_overrides: Optional[str] = None  # JSON 格式的选择器覆盖
    ai_api_key: Optional[str] = None  # AI API Key
    ai_base_url: Optional[str] = None  # AI Base URL
    ai_model: Optional[str] = None  # AI 模型名称
    wecom_corpid: Optional[str] = None  # 企业微信 CorpID
    wecom_corpsecret: Optional[str] = None  # 企业微信应用 Secret
    wecom_agentid: Optional[str] = None  # 企业微信应用 AgentId
    wecom_token: Optional[str] = None  # 企业微信回调 Token
    wecom_encoding_aes_key: Optional[str] = None  # 企业微信消息加密密钥
    search_pages: Optional[str] = None  # 每个关键词搜索页数
    experience_types: Optional[str] = None  # 工作经验类型（多选，逗号分隔）
    expected_salary: Optional[str] = None  # 期望薪资
    education: Optional[str] = None  # 学历


# ══════════════════════════════════════
#  WebSocket 广播
# ══════════════════════════════════════


async def broadcast_ws(message: dict):
    dead = []
    for ws in ws_clients:
        try:
            await ws.send_json(message)
        except Exception:
            dead.append(ws)
    for ws in dead:
        if ws in ws_clients:
            ws_clients.remove(ws)


# ══════════════════════════════════════
#  页面
# ══════════════════════════════════════


@app.get("/", response_class=HTMLResponse)
def index():
    html_path = static_dir / "dashboard.html"
    if html_path.exists():
        return HTMLResponse(content=html_path.read_text(encoding="utf-8"))
    return HTMLResponse(content="<h1>BOSS直聘自动化控制台</h1><p>dashboard.html 未找到</p>")


# ══════════════════════════════════════
#  系统状态
# ══════════════════════════════════════


@app.get("/api/status")
def get_status():
    browser_ok = automation is not None and automation.page is not None
    return {
        "browser_running": browser_ok,
        "auto_reply_enabled": get_setting("auto_reply_enabled", "false") == "true",
        "auto_apply_enabled": get_setting("auto_apply_enabled", "true") == "true",
        "monitor_running": monitor_task is not None and not monitor_task.done(),
        "monitor_paused": monitor_paused,
        "today_applications": get_today_application_count(),
        "active_conversations": len(list_active_conversations()),
        "daily_stats": get_daily_stats(),
    }


@app.get("/api/stats")
def get_stats():
    """投递转化漏斗统计。"""
    today = get_daily_stats()
    return {
        "today_applications": get_today_application_count(),
        "pending": get_today_pending_count(),
        "replied": count_hours_replied_in_range(24),
        "interview": count_interest_level("high"),
        "active_conversations": len(list_active_conversations()),
        "daily_stats": today,
    }


@app.get("/api/doctor")
def doctor():
    """诊断环境：Python版本、浏览器状态、登录态、AI配置等。"""
    import os
    import sys as _sys

    try:
        _sys.path.insert(0, str(Path(__file__).parent / "interview"))
        from llm_client import _load_ai_config

        cfg = _load_ai_config()
        ai_key_ok = bool(cfg.get("api_key") and len(cfg["api_key"]) > 10)
    except Exception:
        ai_key_ok = False

    browser_ok = automation is not None and automation.page is not None
    checks = {
        "python": {"ok": True, "detail": _sys.version.split()[0]},
        "browser": {"ok": browser_ok, "detail": "运行中" if browser_ok else "未启动"},
        "boss_login": {"ok": browser_ok, "detail": "已登录" if browser_ok else "未登录"},
        "ai_key": {"ok": ai_key_ok, "detail": "已配置" if ai_key_ok else "未配置"},
        "today_applications": get_today_application_count(),
        "pending_jobs": get_today_pending_count(),
    }
    all_ok = all(v.get("ok", True) for v in checks.values())
    return {"ok": all_ok, "checks": checks}


@app.post("/api/system/start")
async def start_automation():
    global automation, monitor_task
    if automation is not None and automation.page is not None:
        return {"status": "already_started"}

    # 在后台线程启动浏览器，避免阻塞事件循环
    def _do_start():
        a = BossAutomation(headless=False)
        a.start()
        return a

    try:
        automation = await _run_pw(_do_start)
    except Exception as e:
        automation = None
        return {"status": "error", "message": f"浏览器启动失败: {e}"}

    if automation is None or automation.page is None:
        automation = None
        return {"status": "error", "message": "浏览器启动后页面为空，请重试"}

    # 同步更新企微机器人的 automation 引用
    update_automation(automation)

    if monitor_task is None or monitor_task.done():
        monitor_task = asyncio.create_task(chat_monitor_loop())
    await broadcast_ws({"type": "system", "event": "started"})
    return {"status": "started"}


@app.post("/api/system/stop")
async def stop_automation():
    global automation, monitor_task
    if monitor_task and not monitor_task.done():
        monitor_task.cancel()
        monitor_task = None
    if automation:
        try:
            await _run_pw(automation._save_state)  # 正常关闭时保存登录态
        except Exception:
            pass
        try:
            await _run_pw(automation.close)
        except Exception:
            pass
        automation = None
    await broadcast_ws({"type": "system", "event": "stopped"})
    return {"status": "stopped"}


@app.post("/api/system/auto-apply")
async def trigger_auto_apply():
    """手动触发：直接开始关键词搜索投递。"""
    global automation, monitor_paused
    if not automation or automation.page is None:
        raise HTTPException(status_code=503, detail="浏览器未启动")

    set_setting("auto_apply_enabled", "true")
    monitor_paused = False

    async def _run():
        try:
            print("[手动投递] 开始关键词搜索投递...")
            await _auto_apply_cycle()
        except Exception as e:
            print(f"[手动投递] 异常: {e}")

    asyncio.create_task(_run())
    return {"status": "started", "message": "开始关键词搜索投递"}


@app.post("/api/system/relogin")
async def relogin():
    """重新登录 BOSS直聘。会打开浏览器让用户扫码。"""
    global automation, monitor_task
    if monitor_task and not monitor_task.done():
        monitor_task.cancel()
        monitor_task = None
    if automation:
        try:
            await _run_pw(automation.close)
        except Exception:
            pass
        automation = None

    def _do_relogin():
        a = BossAutomation(headless=False)
        a.start()
        a.login()
        # login() 会轮询等用户扫码，完成后保存状态
        return a

    try:
        automation = await _run_pw(_do_relogin)
    except Exception as e:
        automation = None
        return {"status": "error", "message": f"登录失败: {e}"}

    if automation is None or automation.page is None:
        automation = None
        return {"status": "error", "message": "登录后页面异常，请重试"}

    if monitor_task is None or monitor_task.done():
        monitor_task = asyncio.create_task(chat_monitor_loop())
    await broadcast_ws({"type": "system", "event": "relogin_ok"})
    return {"status": "ok", "message": "扫码登录成功"}


@app.post("/api/system/heartbeat")
async def manual_heartbeat():
    """手动心跳保活。"""
    if not automation or automation.page is None:
        raise HTTPException(status_code=503, detail="浏览器未启动")
    alive = await _run_pw(automation.heartbeat)
    if not alive:
        raise HTTPException(status_code=401, detail="登录已过期，请重新登录")
    return {"status": "ok", "alive": True}


@app.post("/api/monitor/pause")
async def pause_monitor():
    global monitor_paused
    monitor_paused = True
    await broadcast_ws({"type": "monitor_paused"})
    return {"status": "paused"}


@app.post("/api/monitor/resume")
async def resume_monitor():
    global monitor_paused
    monitor_paused = False
    await broadcast_ws({"type": "monitor_resumed"})
    return {"status": "resumed"}


@app.post("/api/system/navigate-chat")
async def navigate_to_chat_page():
    """在浏览器中打开 BOSS 直聘聊天页。"""
    if not automation or automation.page is None:
        raise HTTPException(status_code=503, detail="浏览器未启动")
    success = await _run_pw(automation.navigate_to_chat)
    return {
        "status": "ok" if success else "error",
        "message": "已跳转到聊天页" if success else "跳转失败，请检查登录状态",
    }


@app.get("/api/health")
def health():
    return {"status": "ok", "browser": automation is not None}


# ══════════════════════════════════════
#  调试 / 页面分析（BOSS改版时诊断选择器）
# ══════════════════════════════════════


class SelectorTest(BaseModel):
    selector: str


@app.post("/api/debug/selector-test")
async def test_selector(req: SelectorTest):
    """测试任意 CSS 选择器，返回匹配元素数和文本。"""
    if not automation or automation.page is None:
        raise HTTPException(status_code=503, detail="浏览器未启动")
    result = await _run_pw(
        lambda: automation.page.evaluate(
            """(sel) => {
            try {
                const els = document.querySelectorAll(sel);
                const items = [];
                for (let i = 0; i < Math.min(els.length, 10); i++) {
                    items.push((els[i].innerText || '').trim().substring(0, 200));
                }
                return {count: els.length, samples: items};
            } catch(e) {
                return {error: e.message};
            }
        }""",
            req.selector,
        )
    )
    return result


@app.get("/api/debug/page-stats")
async def page_stats():
    """返回当前页面 DOM 统计，帮助诊断选择器失效。"""
    if not automation or automation.page is None:
        raise HTTPException(status_code=503, detail="浏览器未启动")
    result = await _run_pw(
        lambda: automation.page.evaluate("""() => {
        const stats = {};
        stats.url = window.location.href;
        stats.title = document.title;
        stats.bodyLength = (document.body?.innerText || '').length;
        // 关键元素计数
        stats.liCount = document.querySelectorAll('li').length;
        stats.inputCount = document.querySelectorAll('input, textarea, [contenteditable]').length;
        stats.buttonCount = document.querySelectorAll('button').length;
        stats.messageItems = document.querySelectorAll('li.message-item, [class*="message-item"]').length;
        stats.listItems = document.querySelectorAll('li[role="listitem"]').length;
        stats.chatInput = document.querySelector('#chat-input') ? 1 : 0;
        stats.sendButton = document.querySelector('button[type="send"]') ? 1 : 0;
        // body 前 500 字符
        stats.bodyPreview = (document.body?.innerText || '').substring(0, 500);
        return stats;
    }""")
    )
    return result


@app.get("/api/debug/selectors-status")
async def selectors_status():
    """检查所有关键选择器的有效性。"""
    if not automation or automation.page is None:
        raise HTTPException(status_code=503, detail="浏览器未启动")
    from boss_automation import SELECTORS

    result = await _run_pw(
        lambda: automation.page.evaluate(
            """(groups) => {
            const res = {};
            for (const [key, sels] of Object.entries(groups)) {
                for (const sel of sels) {
                    try {
                        const count = document.querySelectorAll(sel).length;
                        if (count > 0) {
                            res[key] = {selector: sel, count: count, ok: true};
                            break;
                        }
                    } catch(e) {}
                }
                if (!res[key]) res[key] = {selector: sels[sels.length-1], count: 0, ok: false};
            }
            return res;
        }""",
            SELECTORS,
        )
    )
    return result


# ══════════════════════════════════════
#  岗位搜索 & 管理
# ══════════════════════════════════════


@app.get("/api/jobs")
def list_jobs(status: Optional[str] = None, limit: int = 100):
    jobs = list_applications(status, limit)
    return {"jobs": jobs, "total": len(jobs)}


@app.post("/api/jobs/search")
async def search_jobs(req: SearchRequest):
    global monitor_paused
    if not automation or automation.page is None:
        raise HTTPException(status_code=503, detail="浏览器未启动，请先到设置Tab点击「启动浏览器」")
    was_paused = monitor_paused
    monitor_paused = True
    try:
        city_code = CITY_MAP.get(req.city, "100010000")
        try:
            jobs = await _run_pw(automation.search, req.keyword, city_code)
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"搜索失败: {e}")

        # 福利筛选
        if req.welfare:
            welfare_kw = [w.strip() for w in req.welfare.split(",") if w.strip()]
            jobs = automation._filter_by_welfare(jobs, welfare_kw)

        saved_ids = []
        result_jobs = []
        for j in jobs:
            j["url"] = _normalize_job_url(j.get("url", ""))
            if j.get("url"):
                existing = get_application_by_url(j["url"])
                if existing:
                    updated = update_application_from_job(existing["id"], j) or existing
                    saved_ids.append(updated["id"])
                    result_jobs.append(_search_job_payload(j, updated))
                else:
                    aid = add_application(j)
                    if aid:
                        saved_ids.append(aid)
                        result_jobs.append(_search_job_payload(j, get_application(aid)))
                    else:
                        result_jobs.append(_search_job_payload(j))
            else:
                result_jobs.append(_search_job_payload(j))

        await broadcast_ws(
            {
                "type": "search_complete",
                "keyword": req.keyword,
                "city": req.city,
                "found": len(jobs),
            }
        )
        return {"jobs_found": len(jobs), "saved": len(saved_ids), "jobs": result_jobs}
    finally:
        monitor_paused = was_paused


@app.get("/api/jobs/{job_id}")
def get_job(job_id: int):
    job = get_application(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="岗位不存在")
    return {"job": job}


@app.post("/api/jobs/{job_id}/skip")
async def skip_job(job_id: int):
    update_application_status(job_id, "skipped")
    await broadcast_ws({"type": "job_updated", "job_id": job_id, "status": "skipped"})
    return {"status": "ok"}


# ══════════════════════════════════════
#  投递
# ══════════════════════════════════════


@app.post("/api/jobs/apply")
async def apply_to_job(req: ApplyRequest):
    if not automation:
        raise HTTPException(status_code=503, detail="浏览器未启动")

    daily_limit = int(get_setting("daily_apply_limit", "9999"))
    if get_today_application_count() >= daily_limit:
        raise HTTPException(status_code=429, detail="已达到今日投递上限")

    greeting = req.greeting
    if not greeting:
        job = get_application_by_url(req.job_url)
        title = job["job_title"] if job else "相关岗位"
        company = job["company"] if job else "贵公司"
        style = get_setting("ai_reply_style", "professional")
        greeting = generate_greeting(title, company, style=style)

    # 在后台线程运行（Playwright 是同步的）
    result = await _run_pw(automation.apply_to_job, req.job_url, greeting)
    if result.get("success"):
        await broadcast_ws(
            {
                "type": "apply_complete",
                "job_url": req.job_url,
                "job_id": result.get("application_id"),
            }
        )
    return result


@app.post("/api/jobs/apply-batch")
async def apply_batch(req: ApplyBatchRequest):
    if not automation:
        raise HTTPException(status_code=503, detail="浏览器未启动")

    daily_limit = int(get_setting("daily_apply_limit", "9999"))
    remaining = daily_limit - get_today_application_count()
    urls = req.job_urls[: max(1, remaining)]

    results = await _run_pw(automation.apply_batch, urls, req.greeting)
    await broadcast_ws(
        {
            "type": "batch_complete",
            "total": len(results),
            "success": sum(1 for r in results if r.get("success")),
        }
    )
    return {"results": results}


@app.post("/api/jobs/analyze")
async def analyze_jd(req: AnalyzeRequest):
    """AI分析岗位JD，返回匹配度、关键技能、差距、建议。"""
    resume = get_setting("resume_summary", "")
    desc = req.description or ""
    title = req.job_title or ""
    company = req.company or ""

    if resume and len(resume.strip()) > 5:
        prompt = f"""你是求职辅导专家。分析以下岗位JD，对比求职者简历，输出JSON。

## 求职者简历
{resume}

## 岗位信息
- 公司: {company}
- 职位: {title}
- JD: {desc[:2000]}

## 输出格式（严格JSON）
{{
  "match_score": 85,
  "key_skills": ["Python", "LangChain", "RAG"],
  "gap": "缺少K8s部署经验",
  "advice": "建议强调Agent开发经验，问对方技术栈",
  "summary": "整体匹配度较高，注意补充部署相关经验"
}}"""
    else:
        prompt = f"""你是求职辅导专家。分析以下岗位JD，提取关键信息，输出JSON。

## 岗位信息
- 公司: {company}
- 职位: {title}
- JD: {desc[:2000]}

## 输出格式（严格JSON）
{{
  "match_score": 70,
  "key_skills": ["Python", "LangChain", "RAG"],
  "gap": "",
  "advice": "",
  "summary": "该岗位的核心要求是..."
}}

注意：match_score 基于 JD 难度和市场需求预估即可，不必对比简历。summary 用一两句总结这个岗位的核心要求。"""

    try:
        sys.path.insert(0, str(Path(__file__).parent / "interview"))
        from llm_client import llm_chat_deepseek

        raw = llm_chat_deepseek(
            [{"role": "user", "content": prompt}],
            system_prompt="你是求职辅导专家，输出严格JSON。",
            temperature=0.3,
        )
        import json

        return json.loads(raw.strip().strip("`").strip("json").strip())
    except Exception as e:
        return {"error": f"AI分析失败: {e}", "match_score": 0, "summary": "请检查AI配置"}


# ══════════════════════════════════════
#  候选池
# ══════════════════════════════════════


@app.get("/api/shortlists")
def get_shortlists():
    return {"shortlists": list_shortlists()}


@app.post("/api/shortlists")
def add_shortlist(req: dict = {}):
    url = req.get("job_url", "")
    if not url:
        raise HTTPException(status_code=400, detail="缺少 job_url")
    if is_in_shortlist(url):
        return {"status": "already_exists"}
    sid = add_to_shortlist(
        url,
        req.get("title", ""),
        req.get("company", ""),
        req.get("salary", ""),
        req.get("city", ""),
        req.get("note", ""),
    )
    if sid:
        return {"status": "ok", "id": sid}
    return {"status": "duplicate"}


@app.delete("/api/shortlists/{sid}")
def remove_shortlist(sid: int):
    remove_from_shortlist(sid)
    return {"status": "ok"}


# ══════════════════════════════════════
#  会话 & 聊天
# ══════════════════════════════════════


@app.get("/api/wechat-exchanges")
def list_wechat_exchanges():
    """返回所有已获取到 HR 微信号的会话。"""
    records = get_wechat_exchanges()
    return {"exchanges": records}


@app.get("/api/conversations")
def list_conversations():
    convs = list_active_conversations()
    return {"conversations": convs}


@app.get("/api/conversations/{conv_id}")
def get_conversation_detail(conv_id: int):
    conv = get_conversation(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="会话不存在")
    messages = _clean_messages_for_web(get_messages(conv_id, 100))
    return {"conversation": conv, "messages": messages}


@app.get("/api/conversations/{conv_id}/messages")
def get_conversation_messages(conv_id: int, limit: int = 50):
    # 这个接口被前端频繁轮询，必须只读本地缓存，不能每次都控制浏览器。
    return {"messages": _clean_messages_for_web(get_messages(conv_id, limit))}


@app.post("/api/conversations/{conv_id}/sync")
async def sync_conversation_messages(conv_id: int):
    """按需从当前 BOSS 浏览器会话同步一次消息。"""
    global browser_sync_lock
    conv = get_conversation(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="会话不存在")
    if not automation or automation.page is None:
        return {
            "success": False,
            "message": "浏览器未启动",
            "messages": _clean_messages_for_web(get_messages(conv_id, 100)),
        }

    hr_name = conv.get("hr_name", "")
    if not hr_name:
        raise HTTPException(status_code=400, detail="会话缺少HR姓名")

    if browser_sync_lock is None:
        browser_sync_lock = asyncio.Lock()
    if browser_sync_lock.locked():
        return {
            "success": False,
            "message": "浏览器正忙，先显示缓存",
            "messages": _clean_messages_for_web(get_messages(conv_id, 100)),
        }

    try:
        async with browser_sync_lock:
            opened = await asyncio.wait_for(_run_pw(automation.open_conversation_by_name, hr_name), timeout=8)
            if not opened:
                return {
                    "success": False,
                    "message": f"无法打开 {hr_name} 的会话",
                    "messages": _clean_messages_for_web(get_messages(conv_id, 100)),
                }

            live_messages = await asyncio.wait_for(_run_pw(automation.read_visible_messages), timeout=5)
            if live_messages:
                replace_conversation_messages(conv_id, live_messages)
                last = live_messages[-1]
                update_conversation_last_message(conv_id, last.get("content", ""), last.get("sender", "hr"))
    except asyncio.TimeoutError:
        return {
            "success": False,
            "message": "同步超时，先显示缓存",
            "messages": _clean_messages_for_web(get_messages(conv_id, 100)),
        }

    return {
        "success": True,
        "messages": _clean_messages_for_web(get_messages(conv_id, 100)),
    }


@app.post("/api/conversations/{conv_id}/send")
async def send_manual_message(conv_id: int, req: SendMessageRequest):
    if not automation:
        raise HTTPException(status_code=503, detail="浏览器未启动")
    conv = get_conversation(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="会话不存在")
    hr_name = conv.get("hr_name", "")
    if not hr_name:
        raise HTTPException(status_code=400, detail="会话缺少HR姓名")

    # 先打开对应会话
    opened = await _run_pw(automation.open_conversation_by_name, hr_name)
    if not opened:
        raise HTTPException(status_code=500, detail=f"无法在浏览器中打开 {hr_name} 的会话")

    browser_ok = await _run_pw(automation.send_message, req.content, False)
    if not browser_ok:
        raise HTTPException(status_code=500, detail="浏览器发送失败，本地不会写入这条消息")

    add_message(conv_id, "me", req.content, ai_generated=False)
    update_conversation_last_message(conv_id, req.content, "me")
    await broadcast_ws(
        {
            "type": "manual_message_sent",
            "conversation_id": conv_id,
        }
    )
    return {"success": True, "browser_sent": browser_ok}


@app.post("/api/conversations/{conv_id}/open")
async def open_conversation_in_browser(conv_id: int):
    """在浏览器中打开对应会话。"""
    if not automation:
        raise HTTPException(status_code=503, detail="浏览器未启动")
    conv = get_conversation(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="会话不存在")
    hr_name = conv.get("hr_name", "")
    if not hr_name:
        raise HTTPException(status_code=400, detail="会话缺少HR姓名")
    success = await _run_pw(automation.open_conversation_by_name, hr_name)
    return {
        "success": success,
        "message": f"已在浏览器中打开 {hr_name} 的会话" if success else "打开失败",
    }


@app.post("/api/conversations/{conv_id}/pause")
async def pause_auto_reply(conv_id: int):
    set_auto_reply(conv_id, False)
    await broadcast_ws(
        {
            "type": "auto_reply_toggled",
            "conversation_id": conv_id,
            "enabled": False,
        }
    )
    return {"status": "ok"}


@app.post("/api/conversations/{conv_id}/resume")
async def resume_auto_reply(conv_id: int):
    set_auto_reply(conv_id, True)
    update_conversation_status(conv_id, "active")
    await broadcast_ws(
        {
            "type": "auto_reply_toggled",
            "conversation_id": conv_id,
            "enabled": True,
        }
    )
    return {"status": "ok"}


# ══════════════════════════════════════
#  设置
# ══════════════════════════════════════


@app.get("/api/settings")
def read_settings():
    settings = get_all_settings()
    # 检查AI Key是否已配置
    ai_key = settings.get("ai_api_key", "")
    settings["ai_key_configured"] = "true" if ai_key and len(ai_key) > 10 else "false"
    return {"settings": settings}


@app.put("/api/settings")
async def update_settings(req: SettingsUpdate):
    updates = {}
    for k, v in req.model_dump().items():
        if k == "ai_api_key" and v:
            set_setting("ai_api_key", str(v))
            updates["ai_key_configured"] = "true"
            continue
        if v is not None and v != "":
            set_setting(k, str(v))
            updates[k] = str(v)
    await broadcast_ws({"type": "settings_updated", "updates": updates})

    # 如果更新了企业微信配置，重新初始化
    wecom_keys = {"wecom_corpid", "wecom_corpsecret", "wecom_agentid", "wecom_token", "wecom_encoding_aes_key"}
    if wecom_keys & set(updates.keys()):
        try:
            reload_wecom(automation, _run_pw)
        except Exception as e:
            print(f"[企微] 热更新失败: {e}")

    return {"status": "ok", "updated": updates}


# ══════════════════════════════════════
#  企业微信回调
# ══════════════════════════════════════


@app.get("/api/wecom/callback")
async def wecom_verify(msg_signature: str, timestamp: str, nonce: str, echostr: str):
    """企业微信URL验证（配置回调URL时的GET请求）。"""
    crypto = get_crypto()
    if not crypto:
        raise HTTPException(status_code=500, detail="企业微信未配置")
    if not crypto.verify_signature(msg_signature, timestamp, nonce, echostr):
        raise HTTPException(status_code=403, detail="签名验证失败")
    decrypted = crypto.decrypt(echostr)
    return Response(content=decrypted, media_type="text/plain")


@app.post("/api/wecom/callback")
async def wecom_callback(msg_signature: str, timestamp: str, nonce: str, request: Request):
    """接收企业微信用户消息。"""
    handler = get_handler()
    if not handler:
        raise HTTPException(status_code=500, detail="企业微信未配置")
    body = await request.body()
    reply_xml, status_code = handler.handle_callback(body, msg_signature, timestamp, nonce)
    return Response(content=reply_xml, status_code=status_code, media_type="application/xml")


# ══════════════════════════════════════
#  WebSocket
# ══════════════════════════════════════


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()
    ws_clients.append(websocket)
    try:
        await websocket.send_json(
            {
                "type": "connected",
                "status": {
                    "browser_running": automation is not None,
                    "monitor_running": monitor_task is not None and not monitor_task.done(),
                },
            }
        )
        while True:
            data = await websocket.receive_text()
            try:
                msg = json.loads(data)
                if msg.get("type") == "ping":
                    await websocket.send_json({"type": "pong"})
            except Exception:
                pass
    except WebSocketDisconnect:
        pass
    finally:
        if websocket in ws_clients:
            ws_clients.remove(websocket)


# ══════════════════════════════════════
#  后台监控循环
# ══════════════════════════════════════


async def chat_monitor_loop():
    """启动自动投递（跑一轮就停）。"""
    global automation
    await asyncio.sleep(3)  # 启动后简短等待

    if not automation:
        print("[系统] 浏览器未启动，请先启动浏览器")
        return

    print("[系统] 后台任务已启动")
    await _run_pw(automation.keep_alive)

    # ── 自动搜索+投递 ──
    async def _expand_keywords(base_keywords: list) -> list:
        """用 LLM 扩充岗位关键词，基于用户简历精准扩展。"""
        try:
            from interview.llm_client import llm_chat_deepseek

            # 获取用户简历信息
            resume = get_setting("resume_summary", "")

            prompt = f"""你是一个求职顾问。根据用户提供的基础岗位关键词，扩展出相关的岗位名称。

基础关键词: {', '.join(base_keywords)}

用户简历摘要: {resume[:500] if resume else '未提供'}

规则：
1. 保留所有原始关键词
2. 每个基础词扩展2-3个相关岗位名
3. 只输出岗位名称，用逗号分隔
4. 不要输出编号、解释、多余文字
5. 岗位名称要简洁，适合在招聘网站搜索
6. 【重要】只扩展与用户技能/经验相关的岗位，不要扩展不相关的岗位
7. 不要扩展"XX系统工程师"这类硬件/嵌入式岗位（除非用户明确有相关经验）
8. 重点扩展AI、大模型、算法、开发类岗位

示例输出: AI开发,大模型开发,算法工程师,NLP工程师,机器学习工程师,AI产品经理"""

            messages = [{"role": "user", "content": prompt}]
            raw = llm_chat_deepseek(messages, temperature=0.3)
            expanded = [kw.strip() for kw in raw.replace("，", ",").replace("\n", ",").split(",") if kw.strip() and len(kw.strip()) >= 2]
            seen = set()
            result = []
            for kw in expanded:
                if kw not in seen:
                    seen.add(kw)
                    result.append(kw)
            print(f"[自动投递] LLM扩充关键词: {base_keywords} → {result}")
            return result if result else base_keywords
        except Exception as e:
            print(f"[自动投递] 关键词扩充失败，使用原始关键词: {e}")
            return base_keywords

    def _is_city_matched(job_city: str, target_cities: list) -> bool:
        """检查岗位城市是否在意向城市列表中。"""
        if not job_city:
            return False
        if "全国" in target_cities:
            return True
        for tc in target_cities:
            if tc in job_city or job_city in tc:
                return True
        return False

    async def _auto_apply_cycle():
        """自动搜索+投递：先搜关键词，再逐个结果对照意向城市匹配。"""
        keywords_str = get_setting("search_keywords", "AI Agent")
        base_keywords = [kw.strip() for kw in keywords_str.replace("，", ",").split(",") if kw.strip()]
        if not base_keywords:
            print("[自动投递] 未设置搜索关键词，跳过")
            return

        daily_limit = int(get_setting("daily_apply_limit", "9999"))
        today_count = get_today_application_count()
        if today_count >= daily_limit:
            print(f"[自动投递] 今日已达上限 {today_count}/{daily_limit}，跳过")
            return

        # 解析意向城市列表
        cities_str = get_setting("search_cities", get_setting("search_city", "全国"))
        target_cities = [c.strip() for c in cities_str.replace("，", ",").split(",") if c.strip()]
        if not target_cities:
            target_cities = ["全国"]

        # LLM 扩充关键词
        keywords = await _expand_keywords(base_keywords)

    # search_pages 已废弃，搜索函数现在无限滚动加载全部岗位

        # 不相关岗位标题关键词（排除这些岗位）
        exclude_keywords = [
            "光伏", "座舱", "嵌入式", "硬件", "机械", "电气", "化工", "外贸",
            "销售", "客服", "行政", "财务", "会计", "出纳", "人事", "HR",
            "厨师", "司机", "保安", "保洁", "快递", "外卖", "骑手",
            "建筑", "装修", "施工", "监理", "造价", "测量",
            "医疗", "护士", "医生", "药剂", "护理",
            "教师", "幼师", "培训师", "讲师",
        ]

        applied_total = 0
        matched_total = 0

        def _is_experience_matched(exp_str):
            """判断岗位经验要求类型：应届/经验不限=junior，实习=intern，其他=social"""
            exp = exp_str.lower()
            if (not exp
                or "不限" in exp
                or "应届" in exp
                or "在校" in exp
            ):
                return "junior"
            if "实习" in exp:
                return "intern"
            return "social"

        # 读用户配置的经验类型，映射到可投递的分类
        # 应届/经验不限 → junior；1-3年/3-5年/5-10年/10年以上/1年以下 → social；实习 → intern
        _EXP_TO_CAT = {
            "应届": "junior", "经验不限": "junior",
            "1-3年": "social", "3-5年": "social", "5-10年": "social",
            "10年以上": "social", "1年以下": "social",
            "实习": "intern",
        }
        exp_types_setting = get_setting("experience_types", "")
        if exp_types_setting.strip():
            allowed_cats = {_EXP_TO_CAT.get(t.strip(), "") for t in exp_types_setting.split(",") if t.strip()}
            allowed_cats.discard("")
        else:
            # 默认：应届/经验不限 + 社招，不投实习
            allowed_cats = {"junior", "social"}

        def _should_apply_now(exp_type, junior_exhausted):
            if exp_type == "intern":
                return False
            if exp_type == "junior":
                return "junior" in allowed_cats
            if exp_type == "social":
                return "social" in allowed_cats and (junior_exhausted or "junior" not in allowed_cats)
            return False

        # 决定要跑几轮：junior + social 都允许 → 两轮；否则单轮
        do_two_rounds = "junior" in allowed_cats and "social" in allowed_cats
        rounds = [("应届/经验不限", False), ("社招", True)] if do_two_rounds else [("投递", False)]

        # ── 第一轮：只投应届/经验不限的岗位（如配置了）──
        junior_exhausted = False
        for round_name, allow_social in rounds:
            if allow_social:
                junior_exhausted = True
                remaining = daily_limit - get_today_application_count()
                if remaining <= 0:
                    print(f"[自动投递] 应届岗位已投完，今日已达上限 {get_today_application_count()} 条，跳过社招")
                    break
                print(f"[自动投递] === 进入第二轮：社招岗位（已投 {get_today_application_count()} 条）===")
            else:
                print(f"[自动投递] === 第{'一' if do_two_rounds else ''}轮：{round_name}岗位（已投 {get_today_application_count()} 条）===")
                if not do_two_rounds:
                    exp_label = "、".join(exp_types_setting.split(",")) if exp_types_setting else "应届/经验不限+社招"
                    print(f"[自动投递] 经验类型: {exp_label}")

            # 逐关键词搜索
            for kw in keywords:
                # 检查是否被关闭或暂停
                if get_setting("auto_apply_enabled", "true") != "true" or monitor_paused:
                    print(f"[自动投递] ⚠️ 自动投递已关闭或暂停，停止")
                    await broadcast_ws({"type": "auto_apply_stopped", "reason": "disabled"})
                    return

                remaining = daily_limit - get_today_application_count()
                if remaining <= 0:
                    print(f"[自动投递] 今日已达上限，停止")
                    break

                print(f"[自动投递] 搜索关键词: {kw}")
                try:
                    # 用"全国"搜索，一直滚到底加载全部岗位
                    jobs = await _run_pw(automation.search, kw, "100010000")
                    print(f"[自动投递] 找到 {len(jobs)} 个岗位，开始匹配意向城市...")

                    # 逐个岗位对照意向城市列表筛选
                    matched_jobs = []
                    for j in jobs:
                        job_city = (j.get("city") or "").strip()
                        job_title = (j.get("title") or "").strip()
                        j["url"] = urljoin("https://www.zhipin.com", j.get("url", ""))

                        # 城市匹配
                        if not _is_city_matched(job_city, target_cities):
                            continue

                        # 岗位标题过滤（排除不相关岗位）
                        title_lower = job_title.lower()
                        if any(ex_kw in title_lower for ex_kw in exclude_keywords):
                            continue

                        # 经验筛选（实习不投）
                        job_exp = (j.get("experience") or "").strip()
                        exp_type = _is_experience_matched(job_exp)
                        if exp_type == "intern":
                            continue  # 跳过实习

                        # 根据当前轮次决定是否投递（第一轮只投应届，第二轮投社招）
                        if not _should_apply_now(exp_type, junior_exhausted):
                            continue

                        matched_jobs.append(j)

                    matched_total += len(matched_jobs)
                    city_count = sum(1 for j in jobs if _is_city_matched((j.get("city") or "").strip(), target_cities))
                    print(f"[自动投递] 「{kw}」({round_name}) 搜索 {len(jobs)} 个 → 城市匹配 {city_count} 个 → 经验筛选后 {len(matched_jobs)} 个")

                    # 按搜索结果顺序投递匹配的岗位
                    for j in matched_jobs:
                        # 检查是否被关闭或暂停
                        if get_setting("auto_apply_enabled", "true") != "true" or monitor_paused:
                            print(f"[自动投递] ⚠️ 自动投递已关闭或暂停，停止")
                            await broadcast_ws({"type": "auto_apply_stopped", "reason": "disabled"})
                            return

                        remaining = daily_limit - get_today_application_count()
                        if remaining <= 0:
                            print(f"[自动投递] ⚠️ 今日已达上限 {get_today_application_count()} 条，停止投递")
                            break

                        if not j.get("url"):
                            continue

                        existing = get_application_by_url(j["url"])
                        if existing:
                            if existing["status"] != "pending":
                                continue
                            # 已存在且待投递
                        else:
                            aid = add_application(j)
                            if not aid:
                                continue

                        # 投递这一个岗位
                        try:
                            greeting = get_setting("greeting_template", "")
                            results = await _run_pw(automation.apply_batch, [j["url"]], greeting)
                            if results and results[0].get("success"):
                                if results[0].get("already_applied"):
                                    print(f"[自动投递] ⏭️ {j.get('title', '')} @ {j.get('city', '')} - 已沟通过，跳过")
                                else:
                                    applied_total += 1
                                    print(f"[自动投递] ✅ {j.get('title', '')} @ {j.get('city', '')} ({j.get('company', '')})")
                            else:
                                msg = results[0].get("message", "") if results else ""
                                print(f"[自动投递] ❌ {j.get('title', '')} @ {j.get('city', '')} - {msg}")
                                # 只在BOSS上限时停止
                                if "上限" in msg or "已用完" in msg or "次数" in msg:
                                    print(f"[自动投递] ⚠️ 检测到BOSS直聘沟通上限，停止投递")
                                    await broadcast_ws({"type": "auto_apply_limit", "applied": applied_total})
                                    return
                            await broadcast_ws({
                                "type": "auto_apply_progress",
                                "keyword": kw,
                                "applied": applied_total,
                            })
                        except Exception as e:
                            print(f"[自动投递] 投递失败: {e}")

                        # 投递间隔
                        await asyncio.sleep(random.randint(2, 4))

                except Exception as e:
                    print(f"[自动投递] 搜索「{kw}」失败: {e}")

                # 关键词间隔
                await asyncio.sleep(random.randint(3, 5))

        print(f"[自动投递] ==============================")
        print(f"[自动投递] 全部完成！今日已投 {get_today_application_count()} 条")
        print(f"[自动投递] 本轮: 匹配 {matched_total} 个，成功投递 {applied_total} 个")
        print(f"[自动投递] ==============================")
        await broadcast_ws({"type": "auto_apply_complete", "applied": applied_total, "matched": matched_total})

    # ── 消息回复循环（独立运行）──
    async def _reply_monitor_loop():
        """后台轮询HR消息并自动回复，每30分钟一轮。"""
        global automation
        print("[回复] 消息回复循环已启动")

        _heartbeat_count = 0
        _heartbeat_misses = 0

        while True:
            try:

                if monitor_paused:
                    continue

                if not automation:
                    continue

                # 心跳检查（用聊天线程池）
                _heartbeat_count += 1
                alive = await _run_pw(automation.heartbeat)
                if not alive:
                    await asyncio.sleep(5)
                    alive = await _run_pw(automation.heartbeat)

                if not alive:
                    _heartbeat_misses += 1
                else:
                    _heartbeat_misses = 0

                if _heartbeat_misses >= 2:
                    print("[回复] BOSS直聘登录已过期，暂停回复")
                    await asyncio.sleep(300)
                    _heartbeat_misses = 0
                    continue

                # 保活
                await _run_pw(automation.keep_alive)

                # 检查是否开启自动回复
                if get_setting("auto_reply_enabled", "true") != "true":
                    continue

                print("[回复] 扫描未读消息...")
                result = await _run_pw(automation.run_chat_monitor_cycle)

                if result.get("new_messages", 0) > 0:
                    await broadcast_ws({"type": "new_messages", "summary": result})
                if result.get("replies_sent", 0) > 0:
                    await broadcast_ws({"type": "auto_reply_sent", "summary": result})
                    print(f"[回复] 回复了 {result['replies_sent']} 条消息")
                if result.get("new_conversations"):
                    await broadcast_ws({"type": "new_messages"})
                if result.get("wechat_exchanged"):
                    await broadcast_ws({"type": "wechat_exchanged"})

            except Exception as e:
                print(f"[回复] 循环异常: {e}")

            # 等待30分钟后下一轮
            print("[回复] 等待30分钟后检查下一轮...")
            await asyncio.sleep(30 * 60)

    # ── 自动投递（跑一轮就停）──
    async def _run_auto_apply():
        """等待登录后自动开始关键词搜索投递，投到BOSS上限为止。"""
        global automation
        print("[系统] 自动投递任务已启动")

        # 等待BOSS直聘登录（最多等5分钟）
        print("[系统] 等待BOSS直聘登录（请在浏览器中扫码登录）...")

        def _check_and_navigate():
            """在线程中检查登录状态并跳转"""
            try:
                url = automation.page.url
                # 如果在登录页，跳转到聊天页
                if any(p in url for p in ["/web/user/", "/login/", "about:blank", "ka=header-login"]):
                    automation.page.goto("https://www.zhipin.com/web/geek/chat", wait_until="load", timeout=30000)
                    import time
                    time.sleep(2)
                return automation.check_logged_in()
            except Exception:
                return False

        for i in range(60):  # 每5秒检查一次，最多等5分钟
            if not automation:
                print("[系统] 浏览器已关闭，停止")
                return
            alive = await _run_pw(_check_and_navigate)
            if alive:
                print("[系统] BOSS直聘已登录，开始自动投递")
                break
            if i % 6 == 0 and i > 0:  # 每30秒打印一次
                print(f"[系统] 仍在等待登录... ({i*5}秒)")
            await asyncio.sleep(5)
        else:
            print("[系统] 等待登录超时（5分钟），请手动登录后点击「一键投递」")
            return

        # 直接进行关键词搜索投递
        print("[系统] 开始关键词搜索投递...")
        try:
            await _auto_apply_cycle()
        except Exception as e:
            print(f"[自动投递] 异常: {e}")
            import traceback
            traceback.print_exc()

        print("[系统] 自动投递任务结束")

    await _run_auto_apply()


# ══════════════════════════════════════
#  简历管理 API
# ══════════════════════════════════════


def _read_resume_file(content: bytes, filename: str) -> str:
    """从上传文件读取纯文本。"""
    name = filename.lower()
    if name.endswith(".pdf"):
        try:
            from pypdf import PdfReader
            import io

            reader = PdfReader(io.BytesIO(content))
            return "\n".join((page.extract_text() or "") for page in reader.pages)
        except Exception as e:
            raise ValueError(f"PDF 解析失败: {e}")
    if name.endswith(".docx"):
        try:
            from docx import Document
            import io

            doc = Document(io.BytesIO(content))
            return "\n".join(p.text for p in doc.paragraphs)
        except Exception as e:
            raise ValueError(f"Word 解析失败: {e}")
    # 默认按 utf-8 文本读取
    for enc in ("utf-8", "gbk", "utf-16"):
        try:
            return content.decode(enc)
        except UnicodeDecodeError:
            continue
    return content.decode("utf-8", errors="ignore")


@app.post("/api/resume/upload")
async def upload_resume(request: Request):
    """上传简历文件。"""
    import io

    form = await request.form()
    upload = form.get("file")
    if not upload:
        raise HTTPException(status_code=400, detail="未收到文件")
    filename = upload.filename or "resume.txt"
    content = await upload.read()
    if not content:
        raise HTTPException(status_code=400, detail="文件为空")
    try:
        text = _read_resume_file(content, filename)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    text = text.strip()
    if len(text) < 20:
        raise HTTPException(status_code=400, detail="简历内容过短（<20字符）")

    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else "txt"
    mime_map = {"pdf": "application/pdf", "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}
    resume_id = add_resume_file(filename, text, mime_map.get(ext, "text/plain"))
    return {"id": resume_id, "filename": filename, "char_count": len(text)}


@app.get("/api/resume/list")
def list_resumes():
    items = list_resume_files()
    return {"resumes": items}


@app.get("/api/resume/{resume_id}")
def get_resume(resume_id: int):
    item = get_resume_file(resume_id)
    if not item:
        raise HTTPException(status_code=404, detail="简历不存在")
    return {"resume": item}


@app.delete("/api/resume/{resume_id}")
def delete_resume(resume_id: int):
    delete_resume_file(resume_id)
    return {"status": "ok"}


class OptimizeResumeRequest(BaseModel):
    resume_id: Optional[int] = None
    resume_text: Optional[str] = None
    target_keywords: str = ""
    experience_type: str = ""
    cities: str = ""


@app.post("/api/resume/optimize")
async def optimize_resume_api(req: OptimizeResumeRequest):
    """调用 LLM 优化简历。基于用户配置的 base_url/api_key/model。"""
    if req.resume_text:
        text = req.resume_text
    elif req.resume_id:
        item = get_resume_file(req.resume_id)
        if not item:
            raise HTTPException(status_code=404, detail="简历不存在")
        text = item.get("content", "")
    else:
        raise HTTPException(status_code=400, detail="缺少 resume_id 或 resume_text")

    api_key = get_setting("ai_api_key", "")
    if not api_key or len(api_key) < 10:
        raise HTTPException(status_code=400, detail="请先在 LLM 配置页填写 API Key")

    from boss_replier import optimize_resume as _optimize

    optimized = _optimize(
        resume_text=text,
        target_keywords=req.target_keywords,
        experience_type=req.experience_type,
        cities=req.cities,
    )
    if not optimized:
        raise HTTPException(status_code=500, detail="LLM 优化失败，请检查网络或 API 配置")

    saved_id = 0
    if req.resume_id:
        saved_id = add_resume_optimization(req.resume_id, req.target_keywords, text, optimized)
    return {
        "status": "ok",
        "optimization_id": saved_id,
        "optimized": optimized,
        "char_count": len(optimized),
    }


@app.get("/api/resume/optimizations")
def list_optimizations(resume_id: Optional[int] = None, limit: int = 20):
    items = list_resume_optimizations(resume_id, limit)
    return {"optimizations": items}


# ══════════════════════════════════════
#  启动
# ══════════════════════════════════════


def _start_cloudflared(port: int):
    """自动启动 cloudflared 隧道。"""
    import subprocess

    cf_path = Path(r"C:\Users\19617\miniconda3\Scripts\cloudflared.exe")
    if not cf_path.exists():
        print("[隧道] cloudflared 未找到，跳过（需要手动启动隧道）")
        return None

    try:
        proc = subprocess.Popen(
            [str(cf_path), "tunnel", "--url", f"http://localhost:{port}"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        # 等待输出隧道地址
        import time
        tunnel_url = None
        for _ in range(30):
            line = proc.stdout.readline()
            if not line:
                time.sleep(0.5)
                continue
            line = line.strip()
            if "trycloudflare.com" in line:
                # 提取 URL
                for word in line.split():
                    if "trycloudflare.com" in word:
                        tunnel_url = word.strip("|")
                        break
            if tunnel_url:
                break

        if tunnel_url:
            callback_url = f"{tunnel_url}/api/wecom/callback"
            print(f"[隧道] cloudflared 已启动")
            print(f"[隧道] 公网地址: {tunnel_url}")
            print(f"[隧道] 企业微信回调URL: {callback_url}")
        else:
            print("[隧道] cloudflared 启动中，请查看输出获取地址")

        return proc
    except Exception as e:
        print(f"[隧道] 启动失败: {e}")
        return None


def _acquire_single_instance() -> Optional["object"]:
    """获取单实例锁。返回 None 表示已有实例在跑。"""
    if sys.platform != "win32":
        return None
    try:
        import msvcrt

        from boss_state import get_user_data_dir
        lock_path = get_user_data_dir() / "boss_deliver.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = open(lock_path, "w")
        try:
            msvcrt.locking(fd.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return None
        fd.write(str(os.getpid()))
        fd.flush()
        return fd
    except Exception:
        return None


def _open_browser_delayed(url: str, delay: float = 1.5):
    """延迟打开浏览器（等 uvicorn 起好）。"""
    import threading
    import time
    import webbrowser

    def _open():
        time.sleep(delay)
        try:
            webbrowser.open(url)
            print(f"[启动] 已自动打开浏览器: {url}")
        except Exception as e:
            print(f"[启动] 打开浏览器失败: {e}")

    threading.Thread(target=_open, daemon=True).start()


def _run_tray_icon(url: str, stop_event) -> Optional["object"]:
    """启动系统托盘图标。失败时返回 None（不影响主流程）。"""
    try:
        import pystray
        from PIL import Image

        icon_path = Path(__file__).parent / "assets" / "icon.ico"
        if not icon_path.exists():
            png_path = Path(__file__).parent / "assets" / "icon.png"
            icon_path = png_path if png_path.exists() else None
        if icon_path:
            image = Image.open(icon_path)
        else:
            # 兜底：生成 16x16 纯色图
            image = Image.new("RGB", (16, 16), color=(70, 130, 240))

        def on_open(icon, item):
            import webbrowser
            webbrowser.open(url)

        def on_quit(icon, item):
            stop_event.set()
            icon.stop()
            os._exit(0)

        menu = pystray.Menu(
            pystray.MenuItem("打开控制台", on_open, default=True),
            pystray.MenuItem("退出", on_quit),
        )
        icon = pystray.Icon("boss_deliver", image, "BOSS 自动投递", menu)
        threading.Thread(target=icon.run, daemon=True).start()
        return icon
    except Exception as e:
        print(f"[托盘] 启动失败（不影响主程序）: {e}")
        return None


def _setup_console_for_pyinstaller():
    """PyInstaller --noconsole 下 sys.stdout/sys.stderr 为 None，导致 uvicorn 日志配置挂掉。
    这里把 stdout/stderr 重定向到日志文件，并设 log_config=None 走我们自己的 logging。
    """
    import logging

    if sys.stdout is not None and sys.stderr is not None:
        return  # 终端环境，无需重定向

    from boss_state import get_user_data_dir
    log_dir = get_user_data_dir()
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "boss_deliver.log"

    # 重定向到文件（带行缓冲，方便 tail 跟）
    log_file = open(log_path, "a", encoding="utf-8", buffering=1)
    sys.stdout = log_file
    sys.stderr = log_file
    print(f"\n[{datetime.now().isoformat()}] 启动 (noconsole 模式)", flush=True)
    print(f"日志文件: {log_path}", flush=True)


def main():
    import uvicorn

    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8010)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--auto-start", action="store_true", help="启动时自动打开浏览器")
    parser.add_argument("--no-tunnel", action="store_true", help="不自动启动隧道")
    parser.add_argument("--no-tray", action="store_true", help="不启动系统托盘")
    parser.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    args = parser.parse_args()

    # PyInstaller --noconsole 兼容
    _setup_console_for_pyinstaller()

    # 单实例锁
    lock_fd = _acquire_single_instance()
    if lock_fd is None and sys.platform == "win32":
        # 已有实例在跑：弹窗提示
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(
                0,
                f"BOSS 自动投递已在运行\n\n访问 http://{args.host}:{args.port}",
                "boss_deliver",
                0x40 | 0x0,  # MB_ICONINFORMATION | MB_TOPMOST
            )
        except Exception:
            pass
        try:
            import webbrowser
            webbrowser.open(f"http://{args.host}:{args.port}")
        except Exception:
            pass
        sys.exit(0)

    # 自动启动 cloudflared 隧道
    tunnel_proc = None
    if not args.no_tunnel:
        tunnel_proc = _start_cloudflared(args.port)

    if args.auto_start:
        global automation, monitor_task
        try:

            def _do_start():
                a = BossAutomation(headless=False)
                a.start()
                return a

            automation = _playwright_executor.submit(_do_start).result()
            print("✅ 浏览器已启动")
        except Exception as e:
            print(f"⚠️ 自动启动失败: {e}")

    url = f"http://{args.host}:{args.port}"
    print(f"\n🚀 BOSS 自动投递控制台: {url}")
    print("   按 Ctrl+C 退出")

    # 启动系统托盘
    if not args.no_tray and sys.platform == "win32":
        stop_event = threading.Event()
        _run_tray_icon(url, stop_event)

    # 自动打开浏览器
    if not args.no_browser and not args.no_tray:
        # 有托盘时延迟打开（让用户看到托盘图标）
        _open_browser_delayed(url, delay=1.5)
    elif not args.no_browser:
        import webbrowser
        webbrowser.open(url)

    try:
        # 关键：log_config=None 避免 uvicorn 默认配置访问 sys.stdout.isatty()
        uvicorn.run(
            app,
            host=args.host,
            port=args.port,
            log_config=None,
            log_level="info",
        )
    finally:
        if lock_fd is not None:
            try:
                lock_fd.close()
            except Exception:
                pass


if __name__ == "__main__":
    main()
