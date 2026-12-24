#!/usr/bin/env python3
"""sau 首次运行自动安装（v2）。

为什么不把 sau+Chromium 内置进 exe：Chromium 上百 MB、平台相关、sau 更新频繁，
内置会让安装包臃肿且过期。方案：exe 只带本工具（几 MB），首次运行检测，
缺失则自动装到用户目录（免管理员），装完逐平台验命令，失败可重试。
登录态 cookie 只存本机该目录，不外传、不同步。
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO = "https://github.com/dreammis/social-auto-upload.git"
PLATFORMS = ["douyin", "kuaishou", "xiaohongshu", "bilibili", "tencent"]


def app_home() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData/Local")
        return Path(base) / "WuzhongguanPublish"
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/WuzhongguanPublish"
    return Path.home() / ".wuzhongguan-publish"


def sau_path() -> str | None:
    found = shutil.which("sau")
    if found:
        return found
    exe = "sau.exe" if sys.platform == "win32" else "sau"
    sub = "Scripts" if sys.platform == "win32" else "bin"
    cand = app_home() / "social-auto-upload" / ".venv" / sub / exe
    return str(cand) if cand.exists() else None


def _run(cmd, cwd=None, env=None, log=print) -> int:
    log("$ " + " ".join(str(c) for c in cmd))
    return subprocess.run([str(c) for c in cmd], cwd=cwd, env=env).returncode


def ensure_sau(log=print) -> dict:
    """返回 {ok, sau, step, error}。已装直接返回；缺 git/uv 给明确指引不硬装系统软件。"""
    existing = sau_path()
    if existing:
        return {"ok": True, "sau": existing, "step": "already-installed", "error": None}
    if not shutil.which("git"):
        return {"ok": False, "sau": None, "step": "missing-git",
                "error": "缺 git，先装: https://git-scm.com/downloads，装完重新运行本工具自动继续"}
    # uv 可选：没有就用系统 python3 -m venv + pip（Wen Mac 实测缺 uv，2026-12-23）
    has_uv = bool(shutil.which("uv"))
    home = app_home(); home.mkdir(parents=True, exist_ok=True)
    repo = home / "social-auto-upload"
    lock = home / ".installing"
    if lock.exists():
        log("[提示] 检测到上次安装未完成标记，将继续/重试（残缺目录可删后重跑）")
    lock.write_text("installing", encoding="utf-8")
    try:
        if not (repo / ".git").exists():
            if _run(["git", "clone", "--depth", "1", REPO, repo], log=log):
                return {"ok": False, "sau": None, "step": "clone",
                        "error": "克隆失败（网络/代理），可重试；或手动克隆到 " + str(repo)}
        venv = repo / ".venv"
        py = venv / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
        if not venv.exists():
            cmd = (["uv", "venv", "--python", "3.12", venv] if has_uv
                   else [sys.executable, "-m", "venv", venv])
            if _run(cmd, cwd=repo, log=log):
                return {"ok": False, "sau": None, "step": "venv", "error": "建虚拟环境失败"}
        if has_uv:
            rc = _run(["uv", "pip", "install", "--python", py, "-e", "."], cwd=repo, log=log)
        else:
            _run([py, "-m", "pip", "install", "--upgrade", "pip"], cwd=repo, log=log)
            rc = _run([py, "-m", "pip", "install", "-e", "."], cwd=repo, log=log)
        if rc:
            return {"ok": False, "sau": None, "step": "pip", "error": "依赖安装失败，可重试"}
        env = dict(os.environ)
        env.setdefault("PLAYWRIGHT_DOWNLOAD_HOST", "https://npmmirror.com/mirrors/playwright")
        patchright = venv / ("Scripts/patchright.exe" if sys.platform == "win32" else "bin/patchright")
        if _run([patchright, "install", "chromium"], cwd=repo, env=env, log=log):
            log("[警告] 镜像装 Chromium 失败，去掉镜像重试一次")
            env.pop("PLAYWRIGHT_DOWNLOAD_HOST", None)
            if _run([patchright, "install", "chromium"], cwd=repo, env=env, log=log):
                return {"ok": False, "sau": None, "step": "chromium",
                        "error": "Chromium 下载失败（网络），可重试"}
        conf, example = repo / "conf.py", repo / "conf.example.py"
        if example.exists() and not conf.exists():
            shutil.copy(example, conf)
        sau = sau_path()
        if not sau:
            return {"ok": False, "sau": None, "step": "verify", "error": "装完未找到 sau 命令"}
        for p in PLATFORMS:  # 逐平台验命令，参数变了停下不硬发
            r = subprocess.run([sau, p, "upload-video", "--help"],
                               capture_output=True, text=True, timeout=60)
            log(f"  {p} upload-video: {'OK' if r.returncode == 0 else '命令异常，核对 sau docs/CLI.md'}")
            if r.returncode != 0:
                return {"ok": False, "sau": sau, "step": f"verify-{p}",
                        "error": f"{p} upload-video 命令异常，停下核对，不要硬发"}
        return {"ok": True, "sau": sau, "step": "installed", "error": None}
    finally:
        lock.unlink(missing_ok=True)
