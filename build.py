"""
BOSS 自动投递 · 打包脚本

打包方案：--onedir（多文件目录）
- 启动比 --onefile 快（不需要解压临时目录）
- 容易附带 Playwright 浏览器
- 用户拿到的是 dist/boss_deliver/ 整个文件夹

用法:
  python build.py                  # 完整流程：装依赖 + 装浏览器 + 打包 + 复制浏览器
  python build.py --skip-install   # 跳过装依赖
  python build.py --onefile        # 改成单文件 EXE（启动慢 2-3 秒，但只有一个文件）
"""
import argparse
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).parent
DIST = ROOT / "dist"
BUILD = ROOT / "build"
ASSETS = ROOT / "assets"


# ═══════════════════════════════════════ ═══════════════════════════════════════


def run(cmd, **kw):
    """运行命令，失败抛错。"""
    print(f"\n>>> {' '.join(cmd) if isinstance(cmd, list) else cmd}\n")
    r = subprocess.run(cmd, cwd=ROOT, **kw)
    if r.returncode != 0:
        sys.exit(r.returncode)


def ensure_pip_deps():
    """装打包相关依赖。"""
    pkgs = ["pyinstaller>=6.0", "pypdf>=4.0", "python-docx>=1.0", "pystray>=0.19.5", "Pillow>=10.0"]
    run([sys.executable, "-m", "pip", "install"] + pkgs)


def ensure_playwright_browsers():
    """装 Playwright Chromium 浏览器。"""
    try:
        # 探测是否已装
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            p.chromium.executable_path
        print("[playwright] 浏览器已装")
    except Exception:
        print("[playwright] 装浏览器中...")
        run([sys.executable, "-m", "playwright", "install", "chromium"])


def ensure_icon() -> Path:
    """生成占位图标。"""
    ico = ASSETS / "icon.ico"
    if ico.exists():
        return ico
    ASSETS.mkdir(parents=True, exist_ok=True)
    try:
        from PIL import Image, ImageDraw, ImageFont

        img = Image.new("RGBA", (256, 256), color=(70, 130, 240, 255))
        d = ImageDraw.Draw(img)
        try:
            font = ImageFont.truetype("arial.ttf", 80)
        except Exception:
            font = ImageFont.load_default()
        d.text((30, 80), "BD", fill="white", font=font)
        img.save(ico, format="ICO", sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
        print(f"[图标] 已生成: {ico}")
    except ImportError:
        print("[图标] Pillow 未安装")
    return ico


def clean():
    """重命名旧目录而非删除，避开 Windows 文件锁。锁住的旧产物保留为 .old。"""
    import time
    for p in [DIST, BUILD]:
        if p.exists():
            old = p.with_suffix(p.suffix + ".old")
            if old.exists():
                shutil.rmtree(old, ignore_errors=True)
            try:
                p.rename(old)
                print(f"[清理] {p.name} → {old.name}")
            except OSError:
                shutil.rmtree(p, ignore_errors=True)
                print(f"[清理] {p.name} 强删")
            time.sleep(0.5)
    for spec in ROOT.glob("*.spec"):
        try:
            spec.unlink()
        except OSError:
            pass
    print("[清理] 完毕")


def build_pyinstaller(onefile: bool):
    ico = ASSETS / "icon.ico"
    icon_arg = [f"--icon={ico}"] if ico.exists() else []

    extra_args = ["--onefile"] if onefile else ["--onedir"]

    # 用唯一目录名避免 Windows 上 dist/boss_deliver 的 delete-pending 锁
    import time as _time
    distpath = DIST / f"_build_{int(_time.time())}"
    distpath.mkdir(parents=True, exist_ok=True)

    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--name=boss_deliver",
        "--noconsole",
        "--noconfirm",
        "--clean",
        *extra_args,
        f"--distpath={distpath}",
        *icon_arg,
        # 资源
        "--add-data", f"{ROOT / 'static'};static",
        "--add-data", f"{ROOT / 'prompts'};prompts",
        "--add-data", f"{ROOT / 'interview'};interview",
        # Playwright 关键隐藏导入
        "--hidden-import=playwright.sync_api",
        "--hidden-import=playwright._impl._driver",
        "--hidden-import=playwright._impl._api_types",
        "--hidden-import=playwright._impl._connection",
        "--hidden-import=playwright._impl._browser",
        "--hidden-import=playwright._impl._browser_context",
        "--hidden-import=playwright._impl._page",
        "--hidden-import=playwright._impl._element",
        "--hidden-import=playwright._impl._event_context_manager",
        "--hidden-import=playwright._impl._network",
        # uvicorn
        "--hidden-import=uvicorn.logging",
        "--hidden-import=uvicorn.loops",
        "--hidden-import=uvicorn.loops.auto",
        "--hidden-import=uvicorn.protocols",
        "--hidden-import=uvicorn.protocols.http",
        "--hidden-import=uvicorn.protocols.http.auto",
        "--hidden-import=uvicorn.protocols.websockets",
        "--hidden-import=uvicorn.protocols.websockets.auto",
        "--hidden-import=uvicorn.lifespan",
        "--hidden-import=uvicorn.lifespan.on",
        # pystray Windows
        "--hidden-import=pystray._win32",
        # 排除
        "--exclude-module=matplotlib",
        "--exclude-module=tkinter",
        "--exclude-module=PyQt5",
        "--exclude-module=PyQt6",
        "--exclude-module=IPython",
        "--exclude-module=jupyter",
        str(ROOT / "boss_app.py"),
    ]
    run(cmd)


def _latest_version_dir(parent: Path, prefix: str) -> Optional[Path]:
    """在 parent 下找 prefix-XXXX 目录里版本号最大的那个。"""
    candidates = list(parent.glob(f"{prefix}-*"))
    if not candidates:
        return None

    def _ver(p: Path) -> tuple:
        # 提取 - 后面的数字，转成 tuple 用于比较
        suffix = p.name[len(prefix) + 1 :]
        parts = []
        for x in suffix.split("-"):
            try:
                parts.append(int(x))
            except ValueError:
                parts.append(0)
        return tuple(parts)

    return sorted(candidates, key=_ver, reverse=True)[0]


def copy_browsers():
    """复制项目实际用到的浏览器。

    项目当前用 firefox（boss_firefox.py: self._pw.firefox.launch_persistent_context）。
    """
    import os as _os

    pw_path = _os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "")
    candidates = []
    if pw_path:
        candidates.append(Path(pw_path))
    if _os.name == "nt":
        candidates.append(Path(_os.environ.get("LOCALAPPDATA", "")) / "ms-playwright")
    else:
        candidates.append(Path.home() / ".cache" / "ms-playwright")

    pw_root = None
    for c in candidates:
        if c.exists() and (any(c.glob("firefox-*")) or any(c.glob("chromium-*"))):
            pw_root = c
            break

    if not pw_root:
        print("[警告] 未找到 Playwright 浏览器目录")
        return

    # 找最新的 PyInstaller 产物目录
    build_dirs = sorted(DIST.glob("_build_*"), reverse=True)
    if not build_dirs:
        print("[警告] 没找到 _build_xxx 目录")
        return
    target = build_dirs[0] / "boss_deliver" / "browsers"
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True, exist_ok=True)

    # .links
    links_src = pw_root / ".links"
    if links_src.exists():
        shutil.copytree(links_src, target / ".links")
        print(f"  [复制] .links")

    # firefox（项目实际用到）
    firefox = _latest_version_dir(pw_root, "firefox")
    if firefox:
        print(f"  [复制] {firefox.name} (项目用)")
        shutil.copytree(firefox, target / firefox.name)
    else:
        print("  [警告] 未找到 firefox 目录，请运行: playwright install firefox")

    # winldd（Firefox 在 Windows 上需要的依赖扫描工具，PrintDeps.exe）
    winldd = _latest_version_dir(pw_root, "winldd")
    if winldd:
        print(f"  [复制] {winldd.name} (firefox 依赖)")
        shutil.copytree(winldd, target / winldd.name)

    # ffmpeg
    ffmpeg = _latest_version_dir(pw_root, "ffmpeg")
    if ffmpeg:
        print(f"  [复制] {ffmpeg.name}")
        shutil.copytree(ffmpeg, target / ffmpeg.name)

    print(f"[浏览器] 已复制到 {target}")

    total = sum(f.stat().st_size for f in target.rglob("*") if f.is_file())
    print(f"[浏览器] 体积: {total/1024/1024:.1f} MB")


def write_run_bat():
    """写一个启动脚本，设置环境变量。"""
    build_dirs = sorted(DIST.glob("_build_*"), reverse=True)
    if not build_dirs:
        return
    bat = build_dirs[0] / "boss_deliver" / "运行.bat"
    bat.write_text(
        """@echo off
chcp 65001 >nul
set PLAYWRIGHT_BROWSERS_PATH=%~dp0browsers
start "" "%~dp0boss_deliver.exe"
""",
        encoding="gbk",
    )
    print(f"[脚本] {bat}")


def finalize_build():
    """把 _build_xxx/boss_deliver 移到 dist/boss_deliver（覆盖旧版）。"""
    build_dirs = sorted(DIST.glob("_build_*"), reverse=True)
    if not build_dirs:
        print("[完成] 没找到构建产物")
        return
    src = build_dirs[0] / "boss_deliver"
    final = DIST / "boss_deliver"
    if final.exists() or final.is_symlink():
        try:
            shutil.rmtree(final, ignore_errors=True)
        except OSError:
            pass
    if not final.exists():
        src.rename(final)
        print(f"[完成] {src.name} → {final.name}")
    else:
        # 还是删不掉，复制内容
        print(f"[警告] {final} 删除失败，使用 _build 目录")
        final = src
    # 清理 _build 临时目录
    for d in DIST.glob("_build_*"):
        if d != final and d != build_dirs[0]:
            shutil.rmtree(d, ignore_errors=True)
    return final


def build_installer():
    """调用 Inno Setup 编译 .iss → 单个安装包 exe。"""
    iss = ROOT / "build_installer.iss"
    if not iss.exists():
        print("[installer] 缺少 build_installer.iss")
        return
    # 候选位置：Program Files / 用户本地 / 64位 Program Files
    candidates = [
        Path(r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe"),
        Path(r"C:\Program Files\Inno Setup 6\ISCC.exe"),
        Path.home() / "AppData" / "Local" / "Programs" / "Inno Setup 6" / "ISCC.exe",
    ]
    iscc = next((p for p in candidates if p.exists()), None)
    if not iscc:
        print("[installer] 未找到 ISCC.exe，请装 Inno Setup")
        print("  下载: https://jrsoftware.org/isdl.php")
        print("  或: winget install --id JRSoftware.InnoSetup")
        return
    run([str(iscc), str(iss)])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--skip-install", action="store_true", help="跳过装依赖和浏览器")
    parser.add_argument("--onefile", action="store_true", help="单文件 EXE（启动慢）")
    parser.add_argument("--installer", action="store_true", help="额外构建 Inno Setup 安装包")
    args = parser.parse_args()

    if not args.skip_install:
        ensure_pip_deps()
        ensure_playwright_browsers()

    ensure_icon()
    clean()
    build_pyinstaller(args.onefile)
    copy_browsers()
    write_run_bat()
    out_dir = finalize_build()

    if out_dir and out_dir.exists():
        total = sum(f.stat().st_size for f in out_dir.rglob("*") if f.is_file())
        print(f"\n[完成] {out_dir}")
        print(f"  总大小: {total/1024/1024:.1f} MB")
        print(f"  启动方式: 双击 运行.bat 或 boss_deliver.exe")

    if args.installer:
        build_installer()


if __name__ == "__main__":
    main()
