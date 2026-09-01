# BOSS 自动投递 · 安装包制作指南

完整从 0 到打包的流程。

---

## 环境要求

- **Python 3.10+**（推荐 3.11）
- **Windows 10/11**（其他系统未测试）
- 约 **500MB 磁盘空间**（打包产物）

---

## 一、源码安装（开发/调试用）

```bash
# 1. 克隆仓库
git clone https://github.com/你的用户名/boss_deliver.git
cd boss_deliver

# 2. 创建虚拟环境（推荐）
python -m venv .venv
.venv\Scripts\activate

# 3. 装依赖
pip install -r requirements.txt

# 4. 装 Playwright 浏览器（约 200MB）
playwright install chromium

# 5. 启动
python boss_app.py --no-tunnel --no-tray

# 浏览器访问 http://127.0.0.1:8010
```

---

## 二、打包 EXE（分发给用户用）

### 完整打包

```bash
python build.py
```

脚本会自动：
1. 装打包依赖（pyinstaller / pypdf / python-docx / pystray / Pillow）
2. 装 Playwright Chromium 浏览器
3. 生成图标（assets/icon.ico）
4. 清理旧产物
5. PyInstaller 打包
6. 复制浏览器到产物目录
7. 生成 `运行.bat`

跳过装步骤（已经装过）：

```bash
python build.py --skip-install
```

单文件 EXE（启动慢 2-3 秒，但只有一个文件）：

```bash
python build.py --onefile
```

### 产物结构

```
dist/
└── boss_deliver/
    ├── boss_deliver.exe          ← 主程序
    ├── 运行.bat                  ← 启动脚本（推荐用这个）
    ├── _internal/                ← Python 运行时 + 依赖
    │   ├── python311.dll
    │   ├── ...
    ├── browsers/                 ← Playwright 浏览器（首次启动必需）
    │   └── chromium-XXXX/
    └── static/ prompts/ interview/  ← 应用资源
```

### 分发

把整个 `dist/boss_deliver/` 目录打包成 zip：

```bash
# 在 dist 目录外执行
cd dist
powershell Compress-Archive -Path boss_deliver -DestinationPath boss_deliver_v0.1.0.zip
```

把 `boss_deliver_v0.1.0.zip` 上传到 GitHub Releases。

---

## 三、用户使用流程

1. 解压 `boss_deliver_v0.1.0.zip` 到任意位置
2. **右键 `运行.bat` → 以管理员身份运行**（首次要写注册表 / 文件）
   - 或直接双击 `boss_deliver.exe`
3. 系统托盘会出现蓝色 BD 图标
4. 浏览器自动打开 `http://127.0.0.1:8010`
5. 按 4 个 tab 顺序配置：
   - **LLM 配置** → 填 API Key
   - **求职偏好** → 填关键词、城市、经验
   - **简历管理** → 上传简历 + 优化（可选）
   - **运行控制** → 启动浏览器 → 扫码登录 → 一键投递

---

## 四、常见问题

### Q1: 启动报错 `'NoneType' object has no attribute 'buffer'`

**原因**：源码里有 `sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")`，
PyInstaller `--noconsole` 下 `sys.stdout` 为 `None`。

**修复**（已自动处理）：用 `if sys.stdout is not None and sys.stdout.buffer is not None:` 守护。

### Q2: 启动报错 `playwright._impl._driver` 找不到

**原因**：PyInstaller 没自动识别 Playwright 内部模块。

**修复**（已自动处理）：在 `build.py` 加了大量 `--hidden-import=playwright.*`。

### Q3: 启动报错 `Executable doesn't exist at ...\chromium-XXXX\chrome.exe`

**原因**：Playwright 浏览器没装或没复制到 dist。

**修复**：
```bash
# 重新装浏览器
playwright install chromium

# 重新打包（自动复制浏览器）
python build.py
```

### Q4: 浏览器能打开但页面空白 / 401

**原因**：BOSS 直聘登录态失效。

**修复**：
- 在「运行控制」tab 点「重新登录」
- 扫码完成后再点「一键投递」

### Q5: 投递过程中卡住不动

**原因**：BOSS 风控检测到异常行为。

**修复**：
- 立即关闭浏览器，停止自动操作
- 改用平台手动操作 1-2 天
- 调低「每日投递上限」（建议 ≤ 30）

### Q6: 杀软报毒

**原因**：PyInstaller 打包的 EXE 没有数字签名，杀软普遍会误报。

**修复**：
- 添加白名单
- 或用 [pyinstaller --key 加密](https://pyinstaller.org/en/stable/usage.html#encrypting-python-bytecode)
- 或申请代码签名证书（需购买）

---

## 五、文件结构总览

| 路径 | 作用 | 是否进 EXE |
|------|------|----------|
| `boss_app.py` | FastAPI + 托盘 + 单实例 | ✅ |
| `boss_automation.py` | BOSS 操作 | ✅ |
| `boss_firefox.py` | Playwright 浏览器 | ✅ |
| `boss_replier.py` | LLM 回复 + 简历优化 | ✅ |
| `boss_state.py` | SQLite 数据层 | ✅ |
| `static/dashboard.html` | Web UI | ✅（资源） |
| `prompts/*.md` | LLM prompt | ✅（资源） |
| `interview/` | LLM client | ✅（资源） |
| `build.py` | 打包脚本 | ❌ |
| `requirements.txt` | 依赖 | ❌ |
| `assets/icon.ico` | 图标 | ✅（资源） |
| `.boss_profile/` | 用户数据（运行时生成） | ❌ |
| `dist/boss_deliver/browsers/` | Playwright 浏览器 | ✅ |

---

## 六、版本管理

每次发版：

1. 更新 `pyproject.toml` 的 `version`
2. 跑 `python build.py`
3. 上传 `dist/boss_deliver_v0.X.0.zip` 到 GitHub Releases
4. 在 CHANGELOG.md 写改动日志

---

## 七、未来扩展

| 功能 | 复杂度 |
|------|--------|
| 多用户（云端账号池） | 高 |
| 数字签名证书 | 中（要钱） |
| 自动更新 | 中 |
| 安装包安装器（NSIS） | 低 |
| Mac / Linux 支持 | 中 |
