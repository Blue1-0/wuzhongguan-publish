#!/usr/bin/env python3
"""五平台 cookie 保活：校验通过后把平台下发的续期 storage_state 写回原 cookie 文件。

sau 自带的 cookie_auth 只校验、不写回，导致平台下发的续期 token 丢失、会话偏短。
本脚本用 sau 同款 patchright 浏览器上下文，只访问创作者中心并写回刷新后的状态，
不发布、不点任何按钮、不删除失效 cookie（失效交给 sau check 与扫码流程处理）。
需由 sau 虚拟环境的 python 运行，确保 patchright 可用。
"""
import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

APP_HOME = Path.home() / "Library/Application Support/WuzhongguanPublish"
SAU_ROOT = APP_HOME / "social-auto-upload"
COOKIES = SAU_ROOT / "cookies"
STATE_FILE = APP_HOME / ".keepalive.json"
sys.path.insert(0, str(SAU_ROOT))

from conf import LOCAL_CHROME_PATH  # noqa: E402
from patchright.async_api import async_playwright  # noqa: E402
from utils.base_social_media import set_init_script  # noqa: E402

PLATFORMS = [("douyin", "抖音"), ("kuaishou", "快手"),
             ("xiaohongshu", "小红书"), ("bilibili", "B站"), ("tencent", "视频号")]
URLS = {
    "douyin": "https://creator.douyin.com/creator-micro/content/upload",
    "kuaishou": "https://cp.kuaishou.com/article/publish/video",
    "xiaohongshu": "https://creator.xiaohongshu.com/publish/publish?from=homepage&target=video",
    "tencent": "https://channels.weixin.qq.com/platform/post/create",
}
# 抖音禁用 stealth.min.js（sau issue325：会破坏 blob Worker）；其余平台沿用 sau 注入
STEALTH = {"douyin": False, "kuaishou": True, "xiaohongshu": True, "tencent": True}


async def _valid(plat, page):
    """与 sau 各平台 cookie_auth 保持一致的正向判据。"""
    url = page.url
    if plat == "douyin":
        if "content/upload" not in url:
            return False
        has_login = await page.get_by_text("手机号登录").count() or await page.get_by_text("扫码登录").count()
        return not has_login
    if plat == "kuaishou":
        if "passport.kuaishou.com" in url or await page.get_by_text("立即登录").count() > 0:
            return False
        try:
            await page.locator("button[class^='_upload-btn']").wait_for(state="visible", timeout=8000)
            return True
        except Exception:
            return False
    if plat == "xiaohongshu":
        if url.startswith("https://creator.xiaohongshu.com/login"):
            return False
        box = page.locator(".login-container, [class*='login-box'], [class*='qrcode']").first
        if await box.count():
            try:
                if await box.is_visible():
                    return False
            except Exception:
                return False
        return True
    if plat == "tencent":
        try:
            await page.wait_for_url("**/login.html**", timeout=6000)
            return False
        except Exception:
            pass
        for fr in page.frames:
            if "open.weixin.qq.com/connect/qrconnect" in fr.url:
                return False
        return True
    return False


async def keepalive_browser(plat, account):
    """访问创作者中心，有效则原子写回 storage_state。返回 (ok, detail)。"""
    f = COOKIES / f"{plat}_{account}.json"
    if not f.exists():
        return False, "无 cookie"
    launch = {"headless": True, "args": ["--no-sandbox", "--disable-blink-features=AutomationControlled"]}
    if LOCAL_CHROME_PATH:
        launch["executable_path"] = LOCAL_CHROME_PATH
    else:
        launch["channel"] = "chromium"
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(**launch)
        try:
            context = await browser.new_context(storage_state=str(f))
            if STEALTH.get(plat):
                context = await set_init_script(context)
            page = await context.new_page()
            await page.goto(URLS[plat], wait_until="domcontentloaded", timeout=45000)
            await page.wait_for_timeout(2500)
            if not await _valid(plat, page):
                return False, "登录态已失效，留待扫码"
            tmp = f.with_suffix(".ka.tmp")
            await context.storage_state(path=str(tmp))
            os.chmod(tmp, f.stat().st_mode)
            os.replace(tmp, f)
            return True, "已刷新并写回 cookie"
        except Exception as e:
            return False, f"保活异常: {str(e)[:80]}"
        finally:
            await browser.close()


def keepalive_biliup(account):
    """B站 biliup 的 renew 自身就会续期写回，沿用 sau check。"""
    sau = SAU_ROOT / ".venv/bin/sau"
    try:
        r = subprocess.run([str(sau), "bilibili", "check", "--account", account],
                           capture_output=True, text=True, timeout=90,
                           env={k: v for k, v in os.environ.items()
                                if k not in ("PYTHONPATH", "PYTHONSTARTUP")})
        return r.returncode == 0, "biliup renew 已续期" if r.returncode == 0 else "登录态已失效"
    except Exception as e:
        return False, f"保活异常: {str(e)[:80]}"


def main():
    import asyncio
    ap = argparse.ArgumentParser()
    ap.add_argument("--account", default="wuzhongguan")
    ap.add_argument("--platforms", default=",".join(p for p, _ in PLATFORMS))
    args = ap.parse_args()
    plats = [p.strip() for p in args.platforms.split(",") if p.strip()]
    results = {}
    for plat, cn in PLATFORMS:
        if plat not in plats:
            continue
        if plat == "bilibili":
            ok, detail = keepalive_biliup(args.account)
        else:
            ok, detail = asyncio.run(keepalive_browser(plat, args.account))
        results[plat] = {"cn": cn, "ok": ok, "detail": detail}
        print(f"[保活] {cn}: {'成功' if ok else '跳过'} — {detail}", flush=True)
    try:
        STATE_FILE.write_text(json.dumps({"ts": time.time(), "results": results},
                                         ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass
    return 0 if any(v["ok"] for v in results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
