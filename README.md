<<<<<<< HEAD
<div align="center">

# boss_deliver

**BOSS 直聘自动投递工具 · 个人求职版**

> 4 步配置 · 一键投递 · LLM 智能优化简历

</div>

---

## 这是什么

桌面端 BOSS 直聘自动投递工具。本地运行，你的数据不离开电脑。

| 能力 | 说明 |
|------|------|
| 自动投递 | 按关键词 + 城市 + 经验自动搜索 + 沟通 |
| LLM 简历优化 | 上传简历 → 基于目标岗位关键词优化 |
| 自动回复 | HR 来消息自动回复（可关） |
| 微信号收集 | 自动识别 HR 发的微信号并保存 |

---

## 快速开始（终端用户）

### 1. 下载 EXE

从 GitHub Releases 下载 `boss_deliver.exe`，双击运行。

首次启动会：
1. 在系统托盘显示图标
2. 自动打开浏览器到 `http://127.0.0.1:8010`

### 2. 配置 LLM

切到「LLM 配置」标签，填：
- **API Base URL**（推荐硅基流动或 DeepSeek）
- **API Key**（去对应平台注册获取）
- **模型名称**（如 `deepseek-chat`）

点击「测试 API 连通性」验证。

### 3. 设置求职偏好

切到「求职偏好」标签：
- **岗位关键词**：逗号分隔，如 `AI Agent, RAG, 大模型应用`
- **期望城市**：多选，按优先级排
- **工作经验**：勾选你接受的类型
- **其他**：薪资、学历、每日上限、打招呼语

### 4. 上传简历（可选）

切到「简历管理」标签：
- 拖拽 PDF / Word / TXT 上传
- 填入目标岗位关键词
- 点击「优化简历」

LLM 会输出针对你目标的优化版本。

### 5. 启动自动投递

切到「运行控制」标签：
- 点击「启动」打开浏览器
- 扫码登录 BOSS
- 点击「一键投递」

---

## 推荐 LLM 渠道

| 渠道 | 价格 | 速度 | 适用 |
|------|------|------|------|
| **硅基流动** | 0.7 元/百万 token | 快 | 国内便宜首选 |
| **DeepSeek** | 1 元/百万 token | 中 | 质量好 |
| **智谱 BigModel** | 免费额度 | 快 | 测试用 |

对应 Base URL：
- 硅基流动: `https://api.siliconflow.cn/v1`
- DeepSeek: `https://api.deepseek.com`
- 智谱: `https://open.bigmodel.cn/api/paas/v4/`

---

## 开发者指南

### 源码运行

```bash
git clone https://github.com/你的用户名/boss_deliver.git
cd boss_deliver
pip install -r requirements.txt
playwright install chromium
python boss_app.py --no-tunnel --no-tray
```

浏览器访问 `http://127.0.0.1:8010`。

### 打包 EXE

```bash
pip install pyinstaller
python build.py
```

产物在 `dist/boss_deliver.exe`。

### 项目结构

| 目录/文件 | 作用 |
|------|------|
| `boss_app.py` | FastAPI 后端 + 系统托盘 + 单实例 |
| `boss_automation.py` | BOSS 操作封装（搜索、投递、聊天） |
| `boss_firefox.py` | Playwright 浏览器控制 |
| `boss_replier.py` | LLM 回复 + 简历优化 |
| `boss_state.py` | SQLite 数据层 |
| `static/dashboard.html` | 单文件 Web UI |
| `prompts/` | LLM prompt 模板 |
| `build.py` | PyInstaller 打包脚本 |

---

## ⚠️ 合规边界

- ✅ 仅用于**个人账号**求职辅助
- ❌ 不得批量注册、商业采集、规避风控
- ❌ 触发 BOSS 风控时立即停止自动化

---

## License

MIT
