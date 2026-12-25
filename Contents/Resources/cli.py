#!/usr/bin/env python3
"""一键发布 v2 CLI（供人用，也供 Muse 一键指挥）。

命令:
  setup                       首次运行自动装 sau+Chromium（已装跳过）
  oneclick [post.json]        一键发布：真检测登录态 → 弹浏览器逐个扫码 → 自动真发
  login   --platform douyin   扫码登录一个平台（交互，逐个来）
  check   [--platforms a,b]   查登录态
  publish post.json [--execute] [--force]   默认 dry-run，真发加 --execute
  schedule post.json --at "2026-12-24 20:00" [--execute]  平台原生定时
  status  [post.json]         sau/登录态/台账总览
全部支持 --json（stdout 只出 JSON，日志走 stderr），退出码:
  0 成功 / 2 参数或文案包错误 / 3 登录过期或未装 sau / 4 平台发布失败 / 5 安装失败
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import publish as core  # noqa: E402
import setup_sau  # noqa: E402

VERSION = "2.0.6"
# 清掉外部注入的 PYTHONPATH shim，保证 sau/pip 等子进程不会因 sitecustomize 崩溃
os.environ.pop("PYTHONPATH", None)
os.environ.pop("PYTHONSTARTUP", None)
os.environ["PYTHONIOENCODING"] = "utf-8"
os.environ["PYTHONUTF8"] = "1"
APP_HOME = setup_sau.app_home()
for _s in (sys.stdout, sys.stderr):
    try: _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception: pass


def emit(args, payload: dict, human: str = "") -> None:
    if getattr(args, "json", False):
        print(json.dumps(payload, ensure_ascii=False))
    elif human:
        print(human)


def ensure_patchright(sau: str) -> None:
    """patchright<1.61 上传卡0%无限重试（上游已知坑）。只升一次，标记文件防重复。"""
    marker = setup_sau.app_home() / ".patchright-161-done"
    if marker.exists() or not sau:
        return
    venv_py = Path(sau).parent / ("python.exe" if sys.platform == "win32" else "python")
    if not venv_py.exists():
        return
    print("升级 patchright 到 >=1.61（修上传卡0%）…", flush=True)
    r = subprocess.run([str(venv_py), "-m", "pip", "install", "-U",
                        "patchright>=1.61", "playwright"],
                       capture_output=True, text=True, timeout=600)
    if r.returncode == 0:
        pr = Path(sau).parent / ("patchright.exe" if sys.platform == "win32" else "patchright")
        if pr.exists():
            subprocess.run([str(pr), "install", "chromium"],
                           capture_output=True, text=True, timeout=600)
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("done", encoding="utf-8")
        print("✅ patchright 已升级", flush=True)
    else:
        print(f"⚠️ patchright 升级失败，继续尝试发布: {r.stderr[-300:]}", flush=True)


def activate_sau() -> str | None:
    sau = setup_sau.sau_path()
    if not sau:
        # 网页界面没有 setup 按钮：检测/发布时自动装引擎（2026-12-23 实测卡点）
        print("发布引擎未装，自动安装中（首次约几分钟）…", flush=True)
        r = setup_sau.ensure_sau(log=lambda s: print(s, flush=True))
        if not r["ok"]:
            print(f"❌ 引擎安装失败: {r['error']}", flush=True)
            return None
        print(f"✅ 引擎就绪: {r['sau']}", flush=True)
        sau = setup_sau.sau_path()
    if sau:
        ensure_patchright(sau)
        bindir = str(Path(sau).parent)
        if bindir not in os.environ.get("PATH", ""):
            os.environ["PATH"] = bindir + os.pathsep + os.environ.get("PATH", "")
    return sau


def parse_platforms(args) -> list[str] | None:
    raw = getattr(args, "platforms", None) or ",".join(core.PLATFORMS)
    plats = [p.strip() for p in raw.split(",") if p.strip()]
    return plats if all(p in core.PLATFORMS for p in plats) else None


def cmd_setup(args) -> int:
    log = (lambda s: print(s, file=sys.stderr)) if args.json else print
    r = setup_sau.ensure_sau(log=log)
    emit(args, {"command": "setup", **r},
         f"{'✅ sau 就绪: ' + str(r['sau']) if r['ok'] else '❌ ' + str(r['error'])}")
    return 0 if r["ok"] else 5


def cmd_login(args) -> int:
    sau = activate_sau()
    cmd = [sau or "sau", args.platform, "login", "--account", args.account]
    if args.platform != "bilibili":  # bilibili login 不认 --headed，加了被 argparse 打回
        cmd.append("--headed")  # 无headed二维码窗口不出现(2026-12-23实测)
    if args.dry_run or not sau:
        emit(args, {"command": "login", "platform": args.platform,
                    "account": args.account, "cmd": cmd, "executed": False,
                    "error": None if sau else "sau 未安装，先跑 setup"},
             " ".join(cmd) + ("" if sau else "（sau 未装，先 setup）"))
        return 0 if sau else 3
    print(f"扫码登录 {core.PLATFORM_CN[args.platform]}（一次一个平台）…", file=sys.stderr)
    rc = core.run_with_timeout(cmd, timeout=240)
    state = core.check_login(args.platform, args.account) if rc == 0 else "unknown"
    emit(args, {"command": "login", "platform": args.platform, "account": args.account,
                "executed": True, "login_state": state, "exit": rc},
         f"{core.PLATFORM_CN[args.platform]} 登录态: {state}")
    return 0 if rc == 0 else 4


def cmd_check(args) -> int:
    plats = parse_platforms(args)
    if plats is None:
        emit(args, {"command": "check", "error": f"未知平台，可选 {core.PLATFORMS}"})
        return 2
    sau = activate_sau()
    states = {p: core.check_login(p, args.account) for p in plats}
    emit(args, {"command": "check", "account": args.account, "sau": sau, "platforms": states},
         "\n".join(f"{core.PLATFORM_CN[p]}({p}): {states[p]}" for p in plats))
    return 0 if all(s in ("valid", "stale-check") for s in states.values()) else 3


def _publish(args, schedule: str | None) -> int:
    plats = parse_platforms(args)
    if plats is None:
        emit(args, {"command": "publish", "error": f"未知平台，可选 {core.PLATFORMS}"})
        return 2
    post_path = Path(args.post_json).resolve()
    if not post_path.exists():
        emit(args, {"command": "publish", "error": f"文案包不存在: {post_path}"})
        return 2
    try:
        post = json.loads(post_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        emit(args, {"command": "publish", "error": f"文案包 JSON 损坏: {e}"})
        return 2
    post.setdefault("file", post.get("video"))  # 兼容 video/file 两种文案包字段
    if not post.get("file") or not post.get("title"):
        emit(args, {"command": "publish", "error": "文案包缺 file/title"})
        return 2
    if args.execute and not Path(core.resolve(post_path.parent, post["file"])).exists():
        emit(args, {"command": "publish", "error": f"视频文件不存在: {post['file']}"})
        return 2
    if schedule:
        post["schedule"] = schedule
    sau = activate_sau()
    base = post_path.parent
    ledger = core.load_ledger(base)
    key = core.post_key(post)
    done = ledger.get(key, {}).get("platforms", {})
    results = []
    use_progress = bool(getattr(args, "progress", False)) and not args.json

    def progress(event, p, status="", reason=""):
        if not use_progress:
            return
        d = {"event": event, "platform": p, "cn": core.PLATFORM_CN.get(p, p)}
        if status:
            d["status"] = status
        if reason:
            d["reason"] = reason
        print("@@WZG_PROGRESS@@" + json.dumps(d, ensure_ascii=False), flush=True)

    for p in plats:  # 一个个来，失败隔离
        cmd = core.build_cmd(p, post, args.account, base)
        if sau:
            cmd[0] = sau
        if p in done and not args.force:
            ts = done[p].get("time", "")
            reason = f"台账已记录发布{('（' + ts + '）') if ts else ''}，跳过防重复"
            results.append({"platform": p, "status": "skipped-ledger", "cmd": cmd, "reason": reason})
            progress("start", p)
            progress("done", p, "skipped", reason)
            continue
        progress("start", p)
        if args.execute:
            if not sau:
                reason = "sau 引擎未安装，请先跑 setup"
                results.append({"platform": p, "status": "no-sau", "cmd": cmd, "reason": reason})
                progress("done", p, "failed", reason)
                emit(args, {"command": "publish", "executed": False, "results": results,
                            "error": "sau 未安装，先跑 setup"})
                return 3
            if not args.skip_check and core.check_login(p, args.account) == "expired":
                reason = "登录态已过期，需重新扫码登录"
                results.append({"platform": p, "status": "login-expired", "cmd": cmd,
                                "fix": f"cli login --platform {p}", "reason": reason})
                progress("done", p, "failed", reason)
                continue  # 失败隔离：一个平台过期不堵其他平台
            tail = []
            rc = core.run_with_timeout(cmd, timeout=getattr(args, "timeout", 600), tail=tail)
            if rc != 0:
                detail = " | ".join(tail[-3:])[:300] if tail else ""
                reason = (f"超时（{args.timeout}秒未完成）" if rc == 124 else f"发布进程退出码 {rc}")
                if detail:
                    reason += "：" + detail
                results.append({"platform": p, "status": "failed", "exit": rc,
                                "cmd": cmd, "reason": reason})
                progress("done", p, "failed", reason)
                continue
            from datetime import datetime
            import platform as _pf
            ts = datetime.now().isoformat(timespec="seconds")
            entry = ledger.setdefault(key, {"title": post["title"],
                                            "file": Path(post["file"]).name, "platforms": {}})
            entry["platforms"][p] = {"time": ts,
                                     "machine": _pf.node() or _pf.system(),
                                     "schedule": schedule}
            core.save_ledger(base, ledger)
            status = "scheduled" if schedule else "published"
            reason = ("已定时 " + str(schedule)) if schedule else "发布成功 ✓"
            results.append({"platform": p, "status": status, "cmd": cmd, "reason": reason})
            progress("done", p, "success", reason)
        else:
            results.append({"platform": p, "status": "dry-run", "cmd": cmd})
            progress("done", p, "skipped", "仅预览命令（dry-run）")
    human = "\n".join(f"{core.PLATFORM_CN[r['platform']]}: {r['status']}  "
                      + " ".join(r["cmd"]) for r in results)
    if not args.execute:
        human += "\n这是 dry-run，没真发。加 --execute 真发。"
    emit(args, {"command": "schedule" if schedule else "publish",
                "executed": bool(args.execute), "schedule": schedule,
                "post_key": key, "results": results}, human)
    bad = [r for r in results if r["status"] in ("failed", "login-expired", "no-sau")]
    return 4 if (args.execute and bad) else 0


def cmd_status(args) -> int:
    sau = activate_sau()
    plats = parse_platforms(args) or core.PLATFORMS
    states = {p: core.check_login(p, args.account) for p in plats}
    ledger_info = None
    if args.post_json:
        base = Path(args.post_json).resolve().parent
        ledger = core.load_ledger(base)
        ledger_info = {"entries": len(ledger),
                       "published": {k: list(v.get("platforms", {})) for k, v in ledger.items()}}
    payload = {"command": "status", "version": VERSION, "sau": sau,
               "app_home": str(setup_sau.app_home()), "account": args.account,
               "platforms": states, "ledger": ledger_info}
    emit(args, payload,
         f"v{VERSION} sau={sau or '未装(跑 setup)'} 登录态={states} 台账={ledger_info}")
    return 0


def _http_get(url: str, timeout: int = 5) -> str:
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def _http_post(url: str, data: dict, timeout: int = 20) -> str:
    req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode("utf-8"))
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def ensure_webui() -> str | None:
    """确保本地一键发布服务在线；没开就后台拉起，扫码页仍会自动弹浏览器。"""
    url_file = APP_HOME / "webui.url"
    if url_file.exists():
        url = url_file.read_text(encoding="utf-8").strip().rstrip("/")
        try:
            _http_get(url + "/flow", timeout=2)
            return url
        except Exception:
            pass
    script = HERE / "webui.py"
    if not script.exists():
        return None
    env = os.environ.copy()
    env["WZG_NO_BROWSER"] = "1"  # 主页面不重复弹；扫码页由发布流程自己弹
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONSTARTUP", None)
    log_path = Path.home() / "Library/Logs/WuzhongguanPublish.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "a", encoding="utf-8") as log:
        kw = {"start_new_session": True} if os.name == "posix" else {}
        subprocess.Popen([sys.executable, str(script)], stdout=log, stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, env=env, **kw)
    for _ in range(60):
        time.sleep(0.4)
        if url_file.exists():
            url = url_file.read_text(encoding="utf-8").strip().rstrip("/")
            try:
                _http_get(url + "/flow", timeout=2)
                return url
            except Exception:
                pass
    return None


def cmd_oneclick(args) -> int:
    """一键发布：真检测登录态 → 待扫码置顶并弹浏览器逐个扫码 → 扫完自动真实发布。"""
    post_path = Path(args.post_json or (APP_HOME / "post.current.json")).resolve()
    if not post_path.exists():
        emit(args, {"command": "oneclick", "error": f"文案包不存在: {post_path}"})
        return 2
    try:
        post = json.loads(post_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        emit(args, {"command": "oneclick", "error": f"文案包 JSON 损坏: {e}"})
        return 2
    post.setdefault("file", post.get("video"))
    if not post.get("file") or not post.get("title"):
        emit(args, {"command": "oneclick", "error": "文案包缺 file/title"})
        return 2
    if not Path(core.resolve(post_path.parent, post["file"])).exists():
        emit(args, {"command": "oneclick", "error": f"视频文件不存在: {post['file']}"})
        return 2
    plats = parse_platforms(args)
    if plats is None:
        emit(args, {"command": "oneclick", "error": f"未知平台，可选 {core.PLATFORMS}"})
        return 2
    if args.dry_run:
        args.post_json = str(post_path)
        args.execute = False
        args.force = False
        args.skip_check = False
        return _publish(args, None)
    url = ensure_webui()
    if not url:
        emit(args, {"command": "oneclick", "error": "本地一键发布服务启动失败"})
        return 5
    try:
        tok_file = APP_HOME / ".webui.token"
        token = (tok_file.read_text(encoding="utf-8").strip() if tok_file.exists() else "")
        if not re.fullmatch(r"[0-9a-f]{16,64}", token):
            m = re.search(r"fd\.set\('token','([0-9a-f]+)'\)", _http_get(url + "/", timeout=5))
            token = m.group(1) if m else ""
    except Exception as e:
        emit(args, {"command": "oneclick", "error": f"读取本地令牌失败: {e}"})
        return 5
    if not token:
        emit(args, {"command": "oneclick", "error": "找不到本地令牌"})
        return 5
    APP_HOME.mkdir(parents=True, exist_ok=True)
    current = APP_HOME / "post.current.json"
    data = dict(post)
    data["account"] = args.account
    current.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tags = ",".join(str(t).lstrip("#") for t in (post.get("tags") or []))
    form = {"action": "go", "token": token, "account": args.account,
            "video": core.resolve(post_path.parent, post["file"]),
            "cover": core.resolve(post_path.parent, post["cover"]) if post.get("cover") else "",
            "title": post["title"], "desc": post.get("desc") or "",
            "tags": tags, "platforms": ",".join(plats)}
    # 逐平台定制文案（与 WebUI 五个输入框一一对应），避免 oneclick 把 variants 覆盖掉
    for p in core.PLATFORMS:
        pv = core.platform_post(post, p)
        form[f"v_{p}_title"] = pv["title"]
        form[f"v_{p}_desc"] = pv["desc"]
        form[f"v_{p}_tags"] = ",".join(pv["tags"])
    try:
        _http_post(url + "/act", form, timeout=20)
    except Exception as e:
        emit(args, {"command": "oneclick", "error": f"触发一键发布失败: {e}"})
        return 5
    # 只打开一次主界面；各平台二维码全部显示在主界面，不再逐个弹独立页
    if os.environ.get("WZG_NO_BROWSER") != "1":
        import webbrowser
        try:
            webbrowser.open(url)
        except Exception:
            pass
    if args.no_wait:
        emit(args, {"command": "oneclick", "url": url, "stage": "started", "platforms": plats},
             f"一键发布已触发，请按浏览器弹出的扫码页逐个扫码：{url}")
        return 0
    t0, last, was_active = time.time(), None, False
    while time.time() - t0 < args.timeout:
        time.sleep(1.2)
        try:
            fl = json.loads(_http_get(url + "/flow", timeout=5))
        except Exception:
            continue
        if fl.get("active"):
            was_active = True
        sig = (fl.get("stage"), tuple(fl.get("pending") or []), fl.get("current"), fl.get("active"))
        if sig != last:
            last = sig
            if not args.json:
                print(f"[{fl.get('stage')}] 待扫码={fl.get('pending')} 当前={fl.get('current')}", flush=True)
        if fl.get("stage") in ("done", "error") or (was_active and not fl.get("active")):
            break
    try:
        fl = json.loads(_http_get(url + "/flow", timeout=5))
        log_tail = "\n".join(_http_get(url + "/log", timeout=5).splitlines()[-25:])
    except Exception:
        fl, log_tail = {}, ""
    stage = fl.get("stage")
    payload = {"command": "oneclick", "url": url, "stage": stage,
               "pending": fl.get("pending") or [], "done": fl.get("done") or [],
               "platforms": plats, "log_tail": log_tail}
    if stage == "done":
        emit(args, payload, "一键发布流程完成：\n" + log_tail)
        return 0
    if stage == "error":
        emit(args, payload, "一键发布流程出错：\n" + log_tail)
        return 4
    emit(args, {**payload, "error": "等待超时或流程已取消"},
         "等待超时或流程已取消，可在浏览器继续操作：\n" + log_tail)
    return 3


def main() -> int:
    ap = argparse.ArgumentParser(prog="wuzhongguan-publish", description="一键发布 v2 CLI")
    ap.add_argument("--version", action="version", version=VERSION)
    sub = ap.add_subparsers(dest="command", required=True)

    def common(p):
        p.add_argument("--account", default="wuzhongguan")
        p.add_argument("--json", action="store_true", help="stdout 只出 JSON（供 agent 调用）")

    p = sub.add_parser("setup", help="首次自动装 sau+Chromium"); common(p); p.set_defaults(fn=cmd_setup)
    p = sub.add_parser("oneclick", aliases=["go", "auto"],
                       help="一键发布：真检测+弹浏览器逐个扫码+自动真发"); common(p)
    p.add_argument("post_json", nargs="?", help="文案包 JSON，默认当前文案包")
    p.add_argument("--platforms"); p.add_argument("--dry-run", action="store_true",
                   help="只预览命令，不扫码不真发")
    p.add_argument("--no-wait", action="store_true", help="只触发流程，不等待结束")
    p.add_argument("--timeout", type=int, default=900, help="等待扫码与发布完成秒数")
    p.set_defaults(fn=cmd_oneclick)
    p = sub.add_parser("login", help="扫码登录一个平台"); common(p)
    p.add_argument("--platform", required=True, choices=core.PLATFORMS)
    p.add_argument("--dry-run", action="store_true"); p.set_defaults(fn=cmd_login)
    p = sub.add_parser("check", help="查登录态"); common(p)
    p.add_argument("--platforms"); p.set_defaults(fn=cmd_check)
    for name, help_ in (("publish", "发布（默认 dry-run）"), ("schedule", "定时发布（平台原生）")):
        p = sub.add_parser(name, help=help_); common(p)
        p.add_argument("post_json"); p.add_argument("--platforms")
        p.add_argument("--execute", action="store_true"); p.add_argument("--force", action="store_true")
        p.add_argument("--skip-check", action="store_true")
        p.add_argument("--progress", action="store_true", help="输出逐平台进度事件（供网页界面）")
        p.add_argument("--timeout", type=int, default=600, help="单平台超时秒数")
        if name == "schedule":
            p.add_argument("--at", required=True, help='如 "2026-12-24 20:00"，建议提前>2小时')
            p.set_defaults(fn=lambda a: _publish(a, a.at))
        else:
            p.set_defaults(fn=lambda a: _publish(a, None))
    p = sub.add_parser("status", help="总览"); common(p)
    p.add_argument("post_json", nargs="?"); p.add_argument("--platforms")
    p.set_defaults(fn=cmd_status)
    args = ap.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
