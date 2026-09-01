# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Run commands

```bash
# Two windows required — run both simultaneously:

# Window 1: Main service (FastAPI + Playwright browser automation)
python boss_app.py --no-tunnel

# Window 2: Cloudflare tunnel (exposes localhost to internet for WeCom callbacks)
python start_tunnel.py

# Open http://127.0.0.1:8010 in browser, start browser, scan QR to login BOSS Zhipin.
# After login, auto-apply starts automatically.
```

## Architecture

This is a **BOSS Zhipin job hunting automation** tool with Web dashboard + WeCom bot integration.

### Core flow
```
dashboard.html (Web UI/Vanilla JS/WebSocket)
    ↕ REST + WS
boss_app.py (FastAPI, single-thread Playwright executor via `_run_pw`)
    ↕
boss_automation.py (apply_to_job, apply_batch, run_chat_monitor_cycle)
    ↕
boss_firefox.py (BossScraper: search with pagination, scroll, extract job cards)
    ↕
boss_replier.py (LLM reply generation via interview/llm_client.py)
    ↕
boss_state.py (SQLite: applications, conversations, settings, daily_stats)
```

### Key architectural constraints
- **All Playwright operations must go through `_run_pw(fn, *args)`** — it dispatches to a dedicated single-thread executor. Direct `automation.page.goto()` etc. from async context causes `Cannot switch to a different thread` greenlet errors.
- **`chat_monitor_loop()` is the orchestrator** — defines inner functions (`_expand_keywords`, `_auto_apply_cycle`, `_run_auto_apply`) and calls `_run_auto_apply()` at the end.
- **Auto-apply runs once and stops** — no looping. It runs until BOSS's daily 150-person communication limit.
- **Two-round experience priority**: Round 1 applies to "应届/经验不限" jobs only; Round 2 applies to "社招" jobs (skip "实习").
- **Pagination**: Clicks "next page" button rather than URL parameters.
- **Closed jobs**: Detected via page text patterns ("页面不存在", "职位已关闭") and marked as `status='closed'` in SQLite.

### Key files
| File | Role |
|------|------|
| `boss_app.py` | FastAPI backend: REST endpoints, WebSocket, WeCom callback, auto-apply orchestrator |
| `boss_automation.py` | `apply_to_job()`, `apply_batch()`, chat monitoring, message sending |
| `boss_firefox.py` | `search()` with pagination, job card extraction, login detection |
| `boss_replier.py` | LLM-based reply generation for HR conversations |
| `boss_state.py` | SQLite data layer: applications, conversations, settings, stats |
| `wecom_bot.py` | WeCom message crypto (AES-256-CBC), command routing, LLM intent parsing |
| `start_tunnel.py` | Cloudflare quick tunnel + auto-update WeCom callback URL via API |
| `static/dashboard.html` | Single-file SPA: settings, search, job list, stats |
| `lakejob_cli/` | Click-based CLI for AI Agent integration |
| `interview/` | Interview Q&A sub-module, houses `llm_client.py` |

### Settings (stored in SQLite `settings` table)
| Key | Purpose |
|-----|---------|
| `search_keywords` | Comma-separated base keywords (LLM expands) |
| `search_cities` | Target cities, priority-ordered |
| `search_pages` | Pages per keyword (default 6) |
| `auto_apply_enabled` | "true"/"false" — global auto-apply switch |
| `auto_reply_enabled` | "true"/"false" — defaults to "false" |
| `daily_apply_limit` | Max applications per day (default 9999, BOSS caps at 150) |
| `resume_summary` | Used by LLM for keyword expansion and reply generation |
| `wecom_corpid`, `wecom_corpsecret`, etc. | Enterprise WeChat bot config |
| `greeting_template` | Message sent when applying to a job |

### WeCom bot callback flow
```
WeChat user → WeCom server → POST to callback URL → boss_app.py:/api/wecom/callback
→ WeComCrypto.decrypt → WeComMessageHandler → LLM intent parse → command handler
→ encryption → XML response back to WeCom
```
- Callback URL must be manually verified in WeCom admin console after each tunnel restart.
- `start_tunnel.py` auto-updates the URL via WeCom API but manual verification is still required.
