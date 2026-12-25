#!/usr/bin/env python3
"""一键发布 v1（Mac/Windows 本地跑，配合 social-auto-upload 的 sau CLI）。

定位：可单卖的本机分发工具（对标蚁小二类 SaaS），登录态只存本机 cookies/，
不托管、不外传。也可与 AI 生产服务组合卖。

规矩（v2.0.4，吸收 vp-publish / social-auto-upload 上游成熟做法）：
- 一个个来：逐个平台发，单平台失败隔离不堵后面平台，最后汇总（--stop-on-fail 可恢复旧行为）。
- 每平台有超时看门狗（默认600秒），卡死杀进程组记失败，不无限等。
- 登录检测误报不拦发布：cookie 文件在盘上就尝试发布（抖音无头校验误判失效是上游已知问题）。
- 台账中央化：文案包目录 + 应用目录双写双读，换文件名/换入口都不重发。
- 默认 dry-run，只打印命令；加 --execute 才真发。
- 已发台账 published.json 防重复（双机同步台账，另一台自动跳过）。
- 文案包相对路径：file/cover 相对 post.json 所在目录解析，双机通用。
- 发布前登录态检测：sau <平台> check，过期提醒重扫（--skip-check 可跳过）。
- 平台规矩自动裁剪：抖音话题≤5、快手≤4、小红书标题≤20字。
"""
import argparse
import hashlib
import json
import os
import platform as _platform
import signal
import time
import shlex
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

PLATFORMS = ["douyin", "kuaishou", "xiaohongshu", "bilibili", "tencent"]
PLATFORM_CN = {"douyin": "抖音", "kuaishou": "快手", "xiaohongshu": "小红书",
               "bilibili": "B站", "tencent": "视频号"}
TAG_LIMIT = {"douyin": 5, "kuaishou": 4, "xiaohongshu": 10, "bilibili": 10, "tencent": 5}
TITLE_LIMIT = {"xiaohongshu": 20}
LEDGER_NAME = "published.json"


def post_key(post: dict) -> str:
    """同一条视频的唯一键：标题+简介。文件名在双机/改名后会变，不能当键（v2.0.4）。"""
    raw = f"{post['title'].strip()}|{(post.get('desc') or '').strip()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def app_home() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData/Local")
        return Path(base) / "WuzhongguanPublish"
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/WuzhongguanPublish"
    return Path.home() / ".wuzhongguan-publish"


def cookie_file(platform: str, account: str) -> Path:
    return app_home() / "social-auto-upload" / "cookies" / f"{platform}_{account}.json"


def clean_env() -> dict:
    """去掉外部注入的 PYTHONPATH shim，避免 sau/pip 子进程 import 时崩溃。"""
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONSTARTUP", None)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


def run_with_timeout(cmd: list[str], timeout: int = 600, tail: list[str] | None = None) -> int:
    """流式输出+看门狗线程超时杀进程组（无输出卡死也能杀）。超时返回124。

    tail 传入列表时收集最近 12 行输出，供界面展示失败原因。
    """
    import threading
    kw = {"start_new_session": True} if os.name == "posix" else {}
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="replace",
                            env=clean_env(), **kw)
    killed = []
    def watchdog():
        if proc.poll() is None:
            killed.append(True)
            print(f"[超时] {timeout}秒未完成，杀进程组防卡死", file=sys.stderr, flush=True)
            try:
                if os.name == "posix":
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                else:
                    proc.kill()
            except (ProcessLookupError, PermissionError, OSError):
                pass
    timer = threading.Timer(timeout, watchdog)
    timer.daemon = True
    timer.start()
    try:
        for line in proc.stdout:
            print(line, end="", flush=True)
            if tail is not None and line.strip():
                tail.append(line.rstrip())
                del tail[:-12]
        proc.wait()
    finally:
        timer.cancel()
    return 124 if killed else proc.returncode


def _read_ledger_file(p: Path) -> dict:
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            print(f"[警告] 台账 {p} 损坏，跳过该份", file=sys.stderr)
    return {}


def load_ledger(base: Path) -> dict:
    """文案包目录 + 应用中央台账合并读，任一入口发过都算已发。"""
    merged: dict = {}
    for src in (_read_ledger_file(base / LEDGER_NAME),
                _read_ledger_file(app_home() / LEDGER_NAME)):
        for key, entry in src.items():
            cur = merged.setdefault(key, {"title": entry.get("title", ""),
                                          "file": entry.get("file", ""), "platforms": {}})
            cur["platforms"].update(entry.get("platforms", {}))
    return merged


def save_ledger(base: Path, ledger: dict) -> None:
    text = json.dumps(ledger, ensure_ascii=False, indent=2)
    for dest in {base / LEDGER_NAME, app_home() / LEDGER_NAME}:
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text, encoding="utf-8")
        except OSError as e:
            print(f"[警告] 台账写入失败 {dest}: {e}", file=sys.stderr)


def resolve(base: Path, value: str) -> str:
    """相对路径相对文案包目录解析；绝对路径原样。"""
    p = Path(value)
    return str(p if p.is_absolute() else (base / p).resolve())


def check_login(platform: str, account: str) -> str:
    """返回 valid / expired / unknown（sau 未装或命令异常）。"""
    if not shutil.which("sau"):
        return "unknown"
    try:
        r = subprocess.run(["sau", platform, "check", "--account", account],
                           capture_output=True, text=True, timeout=60, env=clean_env())
    except (subprocess.TimeoutExpired, OSError):
        return "unknown"
    out = (r.stdout + r.stderr).lower()
    has_cookie = cookie_file(platform, account).exists()
    if any(k in out for k in ("invalid", "expired", "过期", "失效", "未登录", "not logged")):
        # 抖音无头校验撞反爬墙会误判失效：仅抖音在 cookie 在盘上时放行尝试；
        # 其余平台显式报失效就是真失效，必须拦下并触发登录，不拿旧 cookie 硬发。
        return "stale-check" if (platform == "douyin" and has_cookie) else "expired"
    if r.returncode == 0 and any(k in out for k in ("valid", "有效", "已登录")):
        return "valid"
    if r.returncode == 0:
        return "valid"
    return "stale-check" if (platform == "douyin" and has_cookie) else "expired"


# 各平台差异化默认风格：避免五平台标题/简介/话题逐字相同被风控判为批量矩阵分发。
# 仅为缺省值，WebUI 每个平台都有独立输入框，用户可随时覆盖。
PLATFORM_EXTRA_TAGS = {
    "douyin": ["日常分享", "记录美好"],
    "kuaishou": ["记录生活", "今天拍点啥"],
    "xiaohongshu": ["日常记录", "生活碎片"],
    "bilibili": ["随手拍", "日常"],
    "tencent": ["分享日常", "治愈一刻"],
}
PLATFORM_TITLE_DECO = {
    "douyin": "",
    "kuaishou": "～",
    "xiaohongshu": "✨",
    "bilibili": "【日常】",
    "tencent": "·日常",
}
PLATFORM_DESC_TAIL = {
    "douyin": "",
    "kuaishou": " 评论区聊聊～",
    "xiaohongshu": " ✨记录一下",
    "bilibili": " 喜欢的话点个赞～",
    "tencent": " 分享给喜欢的人～",
}


def differentiate(post: dict, platform: str) -> dict:
    """按平台生成差异化 title/desc/tags（保留主文案语义，不引入题材错配词）。"""
    base_title = str(post.get("title") or "").strip()
    base_desc = str(post.get("desc") or "").strip()
    base_tags = [str(t).strip().lstrip("#") for t in (post.get("tags") or []) if str(t).strip()]
    deco = PLATFORM_TITLE_DECO.get(platform, "")
    title = base_title
    if deco == "【日常】" and not title.startswith("【"):
        title = deco + title
    elif deco and deco not in title and not title.endswith(("～", "!", "！", "✨")):
        title = title + deco
    desc = base_desc
    tail = PLATFORM_DESC_TAIL.get(platform, "")
    if tail and tail not in desc:
        desc = (desc + tail).strip()
    # 各平台话题顺序与组合不同，打破完全一致的话题指纹
    core = list(reversed(base_tags)) if platform in ("kuaishou", "bilibili") else list(base_tags)
    extra = PLATFORM_EXTRA_TAGS.get(platform, [])
    tags = []
    for t in core + extra:
        if t and t not in tags:
            tags.append(t)
    return {"title": title, "desc": desc, "tags": tags}


def platform_post(post: dict, platform: str) -> dict:
    """取该平台实际文案：variants[platform] 显式字段优先，否则按差异化规则生成。"""
    v = ((post.get("variants") or {}).get(platform) or {})
    diff = differentiate(post, platform)
    out = dict(diff)
    for k in ("title", "desc", "tags"):
        val = v.get(k)
        if val is None or val == "" or val == []:
            continue
        if k == "tags":
            out[k] = [str(t).strip().lstrip("#") for t in
                      (val.replace("，", ",").split(",") if isinstance(val, str) else val)
                      if str(t).strip()]
        else:
            out[k] = str(val).strip()
    return out


def build_cmd(platform: str, post: dict, account: str, base: Path) -> list[str]:
    pv = platform_post(post, platform)
    title = pv["title"] or post["title"]
    limit = TITLE_LIMIT.get(platform)
    if limit and len(title) > limit:
        print(f"  [裁剪] {PLATFORM_CN[platform]} 标题 {len(title)}字 > {limit}，截断",
              file=sys.stderr)
        title = title[:limit]
    tags = pv["tags"][: TAG_LIMIT[platform]]
    cmd = ["sau", platform, "upload-video",
           "--account", account,
           "--file", resolve(base, post["file"]),
           "--title", title]
    desc = pv["desc"] or (title if platform == "bilibili" else None)
    if desc:
        cmd += ["--desc", desc]
    if platform == "bilibili":
        cmd += ["--tid", str(post.get("tid", 171))]  # sau bilibili --tid 必填
    if tags:
        cmd += ["--tags", ",".join(tags)]
    if post.get("cover"):
        cover = resolve(base, post["cover"])
        if platform in ("douyin", "tencent"):
            cmd += ["--thumbnail-portrait", cover, "--thumbnail-landscape", cover]
        else:
            cmd += ["--thumbnail", cover]
    if post.get("schedule"):
        cmd += ["--schedule", post["schedule"]]
    if platform != "bilibili":
        cmd += ["--headed"]  # 有头发布：短信验证码弹窗可见可填（2026-12-24实测无头卡死）
    if platform == "douyin":
        # sau 上传器在未传 --declaration 时会默认强制选「内容由AI生成」；
        # 默认显式选「无需添加自主声明」（即原创/不打 AI 标），仅 ai_declaration=True 才标 AI。
        decl = "内容由AI生成" if post.get("ai_declaration", False) else "无需添加自主声明"
        cmd += ["--declaration", decl]
    return cmd


def main() -> int:
    ap = argparse.ArgumentParser(description="一键发布 v1（默认 dry-run）")
    ap.add_argument("post_json", nargs="?", help="文案包 JSON，格式见 post.example.json")
    ap.add_argument("--account", default="wuzhongguan", help="sau 本地账号名")
    ap.add_argument("--platforms", default=",".join(PLATFORMS),
                    help="逗号分隔，默认五平台全发")
    ap.add_argument("--execute", action="store_true", help="真发；不加只打印命令")
    ap.add_argument("--force", action="store_true", help="忽略台账，强制重发")
    ap.add_argument("--skip-check", action="store_true", help="跳过登录态检测")
    ap.add_argument("--timeout", type=int, default=600, help="单平台超时秒数")
    ap.add_argument("--stop-on-fail", action="store_true", help="任一平台失败就停（旧行为）")
    ap.add_argument("--check-only", action="store_true",
                    help="只检测五平台登录态是否过期，不发布")
    args = ap.parse_args()

    platforms = [p.strip() for p in args.platforms.split(",") if p.strip()]
    unknown = [p for p in platforms if p not in PLATFORMS]
    if unknown:
        print(f"未知平台: {unknown}，可选 {PLATFORMS}", file=sys.stderr)
        return 2

    if args.check_only:
        for p in platforms:
            state = check_login(p, args.account)
            tip = {"valid": "✅ 登录有效", "expired": "❌ 已过期，重新扫码: "
                   f"sau {p} login --account {args.account}",
                   "stale-check": "⚠️ 检测报失效但 cookie 在盘上，发布时照常尝试",
                   "unknown": "⚠️ 无法检测（sau 未安装或命令异常）"}[state]
            print(f"{PLATFORM_CN[p]}({p}): {tip}")
        return 0

    if not args.post_json:
        ap.error("需要文案包 JSON（或用 --check-only 只查登录态）")
    post_path = Path(args.post_json).resolve()
    base = post_path.parent
    post = json.loads(post_path.read_text(encoding="utf-8"))
    post.setdefault("file", post.get("video"))  # 兼容 video/file 两种文案包字段
    for field in ("file", "title"):
        if not post.get(field):
            print(f"文案包缺字段: {field}", file=sys.stderr)
            return 2
    video = Path(resolve(base, post["file"]))
    if not video.exists():
        print(f"[警告] 视频文件不存在: {video}（dry-run 可继续，真发前必须就位）",
              file=sys.stderr)
        if args.execute:
            return 2

    ledger = load_ledger(base)
    key = post_key(post)
    done = ledger.get(key, {}).get("platforms", {})

    failures = []
    for platform in platforms:  # 一个个来，失败隔离
        cn = PLATFORM_CN[platform]
        print(f"\n== {cn}({platform}) ==")
        if platform in done and not args.force:
            print(f"  [跳过] 台账显示已发（{done[platform].get('time','')} "
                  f"{done[platform].get('machine','')}），防重复。强制重发加 --force")
            continue
        if args.execute and not args.skip_check:
            state = check_login(platform, args.account)
            if state == "expired":
                print(f"  [跳过] {cn} 登录态已过期，先重新扫码: "
                      f"sau {platform} login --account {args.account}", file=sys.stderr)
                failures.append(platform)
                if args.stop_on_fail:
                    return 3
                continue
            if state == "stale-check":
                print("  [提示] 检测报失效但 cookie 在盘上，照常尝试发布", file=sys.stderr)
            if state == "unknown":
                print("  [警告] 登录态无法检测（sau 未装？），继续尝试", file=sys.stderr)
        cmd = build_cmd(platform, post, args.account, base)
        print("  " + " ".join(shlex.quote(c) for c in cmd))
        if not args.execute:
            continue
        rc = run_with_timeout(cmd, timeout=args.timeout)
        if rc != 0:
            print(f"[失败] {cn} exit {rc}，继续下一个平台（失败隔离）", file=sys.stderr)
            failures.append(platform)
            if args.stop_on_fail:
                return rc
            continue
        entry = ledger.setdefault(key, {"title": post["title"],
                                        "file": Path(post["file"]).name,
                                        "platforms": {}})
        entry["platforms"][platform] = {
            "time": datetime.now().isoformat(timespec="seconds"),
            "machine": _platform.node() or _platform.system(),
        }
        save_ledger(base, ledger)  # 逐平台落台账，中途失败不丢已发记录
        print(f"[完成] {cn}，已记台账")
    if not args.execute:
        print("\n这是 dry-run，没真发。确认无误后加 --execute。")
        return 0
    if failures:
        print(f"\n汇总：失败平台 {[PLATFORM_CN[f] for f in failures]}，其余已发/已跳过。重跑自动跳过已发。")
        return 1
    print("\n汇总：全部平台完成。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
