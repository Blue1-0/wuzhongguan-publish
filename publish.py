#!/usr/bin/env python3
"""一键五发 v1（Mac/Windows 本地跑，配合 social-auto-upload 的 sau CLI）。

定位：可单卖的本机分发工具（对标蚁小二类 SaaS），登录态只存本机 cookies/，
不托管、不外传。也可与 AI 生产服务组合卖。

规矩：
- 一个个来：逐个平台发完再下一个，失败停下汇报，不并行。
- 默认 dry-run，只打印命令；加 --execute 才真发。
- 已发台账 published.json 防重复（双机同步台账，另一台自动跳过）。
- 文案包相对路径：file/cover 相对 post.json 所在目录解析，双机通用。
- 发布前登录态检测：sau <平台> check，过期提醒重扫（--skip-check 可跳过）。
- 平台规矩自动裁剪：抖音话题≤5、快手≤4、小红书标题≤20字。
"""
import argparse
import hashlib
import json
import platform as _platform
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
    """同一条视频的唯一键：文件名+标题。双机一致，防重复发。"""
    raw = f"{Path(post['file']).name}|{post['title']}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def load_ledger(base: Path) -> dict:
    p = base / LEDGER_NAME
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            print(f"[警告] 台账 {p} 损坏，当作空台账", file=sys.stderr)
    return {}


def save_ledger(base: Path, ledger: dict) -> None:
    (base / LEDGER_NAME).write_text(
        json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")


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
                           capture_output=True, text=True, timeout=60)
    except (subprocess.TimeoutExpired, OSError):
        return "unknown"
    out = (r.stdout + r.stderr).lower()
    if any(k in out for k in ("invalid", "expired", "过期", "失效", "未登录", "not logged")):
        return "expired"
    if r.returncode == 0 and any(k in out for k in ("valid", "有效", "已登录")):
        return "valid"
    return "valid" if r.returncode == 0 else "expired"


def build_cmd(platform: str, post: dict, account: str, base: Path) -> list[str]:
    title = post["title"]
    limit = TITLE_LIMIT.get(platform)
    if limit and len(title) > limit:
        print(f"  [裁剪] {PLATFORM_CN[platform]} 标题 {len(title)}字 > {limit}，截断",
              file=sys.stderr)
        title = title[:limit]
    tags = post.get("tags", [])[: TAG_LIMIT[platform]]
    cmd = ["sau", platform, "upload-video",
           "--account", account,
           "--file", resolve(base, post["file"]),
           "--title", title]
    if post.get("desc"):
        cmd += ["--desc", post["desc"]]
    if tags:
        cmd += ["--tags", ",".join(tags)]
    if post.get("cover"):
        cmd += ["--thumbnail-portrait", resolve(base, post["cover"])]
    if post.get("schedule"):
        cmd += ["--schedule", post["schedule"]]
    if platform == "douyin" and post.get("ai_declaration", True):
        cmd += ["--declaration", "内容由AI生成"]
    return cmd


def main() -> int:
    ap = argparse.ArgumentParser(description="一键五发 v1（默认 dry-run）")
    ap.add_argument("post_json", nargs="?", help="文案包 JSON，格式见 post.example.json")
    ap.add_argument("--account", default="wuzhongguan", help="sau 本地账号名")
    ap.add_argument("--platforms", default=",".join(PLATFORMS),
                    help="逗号分隔，默认五平台全发")
    ap.add_argument("--execute", action="store_true", help="真发；不加只打印命令")
    ap.add_argument("--force", action="store_true", help="忽略台账，强制重发")
    ap.add_argument("--skip-check", action="store_true", help="跳过登录态检测")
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
                   "unknown": "⚠️ 无法检测（sau 未安装或命令异常）"}[state]
            print(f"{PLATFORM_CN[p]}({p}): {tip}")
        return 0

    if not args.post_json:
        ap.error("需要文案包 JSON（或用 --check-only 只查登录态）")
    post_path = Path(args.post_json).resolve()
    base = post_path.parent
    post = json.loads(post_path.read_text(encoding="utf-8"))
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

    for platform in platforms:  # 一个个来
        cn = PLATFORM_CN[platform]
        print(f"\n== {cn}({platform}) ==")
        if platform in done and not args.force:
            print(f"  [跳过] 台账显示已发（{done[platform].get('time','')} "
                  f"{done[platform].get('machine','')}），防重复。强制重发加 --force")
            continue
        if args.execute and not args.skip_check:
            state = check_login(platform, args.account)
            if state == "expired":
                print(f"  [停] {cn} 登录态已过期，先重新扫码: "
                      f"sau {platform} login --account {args.account}", file=sys.stderr)
                return 3
            if state == "unknown":
                print("  [警告] 登录态无法检测（sau 未装？），继续尝试", file=sys.stderr)
        cmd = build_cmd(platform, post, args.account, base)
        print("  " + " ".join(shlex.quote(c) for c in cmd))
        if not args.execute:
            continue
        result = subprocess.run(cmd)
        if result.returncode != 0:
            print(f"[停] {cn} 失败（exit {result.returncode}），后面平台未发，先处理卡点",
                  file=sys.stderr)
            return result.returncode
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


if __name__ == "__main__":
    raise SystemExit(main())
