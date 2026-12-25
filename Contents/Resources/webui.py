#!/usr/bin/env python3
"""一键发布 v2.0.6 本地网页界面（纯标准库，无 tkinter）。

双击 .app → 起本地服务 127.0.0.1 随机端口 → 自动开浏览器。
选视频路径、填标题文案话题、勾平台 → 真实检测登录态 / 预览 dry-run / 一键发布。
一键发布前逐平台真校验，未登录/失效先拉起真实二维码登录，完成后再真发。
只绑 127.0.0.1，不对外暴露。
"""
import glob
import html
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import secrets
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import setup_sau  # noqa: E402
import publish as core  # noqa: E402

PLATFORMS = [("douyin", "抖音"), ("kuaishou", "快手"), ("xiaohongshu", "小红书"),
             ("bilibili", "B站"), ("tencent", "视频号")]
PLAT_CN = dict(PLATFORMS)
LOG_LINES = []
LOCK = threading.RLock()



APP_HOME = Path.home() / "Library/Application Support/WuzhongguanPublish"
TOKEN_FILE = APP_HOME / ".webui.token"


def _load_token():
    """本机 CSRF 令牌跨服务重启保持稳定，避免旧标签页/扫码页全部被拒。"""
    try:
        t = TOKEN_FILE.read_text(encoding="utf-8").strip()
        if len(t) == 32 and all(c in "0123456789abcdef" for c in t):
            return t
    except Exception:
        pass
    t = secrets.token_hex(16)
    try:
        APP_HOME.mkdir(parents=True, exist_ok=True)
        TOKEN_FILE.write_text(t, encoding="utf-8")
    except Exception:
        pass
    return t


TOKEN = _load_token()
SAU_ROOT = APP_HOME / "social-auto-upload"
BASE_URL = ["http://127.0.0.1:18765/"]
QR_SINCE = {}        # 按平台记录出码起点，支持多平台并发出码互不干扰
QR_PLATFORM = [""]
QR_ACCOUNT = ["wuzhongguan"]
QR_TTL = 75          # 抖音二维码一分钟量级失效（vp-publish 实测），到期自动换
QR_AGE = [0.0]
JOB = {"proc": None, "kind": None}
LOGINS = {}          # plat -> 登录进程，支持 5 平台同时出小码
# 一键发布门禁流程：预检 → 待扫码队列（全部在主界面二维码区显示）→ 自动续发
FLOW = {"active": False, "stage": "idle", "pending": [], "current": None,
        "done": [], "account": "wuzhongguan", "platforms": [], "post_path": None,
        "error": "", "started": 0.0, "skip": False, "cancel": False}
FLOW_LOCK = threading.Lock()
# 逐平台发布结果：plat -> {"status": idle/checking/login/loading/success/failed/skipped, "reason": str}
RESULTS = {}
RESULTS_LOCK = threading.Lock()
STATE = {"account": "wuzhongguan", "data": {}, "updated": 0.0, "busy": False}
STATE_LOCK = threading.Lock()
STATE_TTL = 180
_ANSI = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]")
_BLOCKS = set("█▀▄▌▐░▒▓ ")


def clean_env():
    """去掉沙箱注入的 PYTHONPATH shim，避免 sau 子进程 import 时崩溃。"""
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONSTARTUP", None)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


LAST_DIR_FILE = APP_HOME / ".last_pick_dir"


def _as_applescript(s):
    return s.replace("\\", "\\\\").replace('"', '\\"')


def pick_path(kind="video"):
    """弹 macOS 原生文件选择框，返回真实绝对路径（浏览器 file input 拿不到绝对路径）。"""
    if os.name != "posix" or not Path("/usr/bin/osascript").exists():
        return "", "当前系统不支持原生文件选择框，请手动填写路径"
    prompt, uti = ("选择视频文件", "public.movie") if kind == "video" else ("选择封面图片", "public.image")
    loc = ""
    try:
        d = LAST_DIR_FILE.read_text(encoding="utf-8").strip()
        if d and Path(d).is_dir():
            loc = f' default location (POSIX file "{_as_applescript(d)}" as alias)'
    except Exception:
        pass
    script = (f'POSIX path of (choose file with prompt "{prompt}" '
              f'of type {{"{uti}"}}{loc})')
    try:
        r = subprocess.run(["/usr/bin/osascript", "-e", script],
                           capture_output=True, text=True, timeout=180)
    except subprocess.TimeoutExpired:
        return "", "文件选择超时"
    except Exception as e:
        return "", str(e)[:160]
    if r.returncode != 0:
        err = (r.stderr or "").strip()
        if "User canceled" in err or "-128" in err:
            return "", ""
        return "", err[:160]
    path = r.stdout.strip()
    try:
        LAST_DIR_FILE.write_text(str(Path(path).parent), encoding="utf-8")
    except Exception:
        pass
    return path, ""


def _join_tags(tags):
    return ",".join(str(t).strip().lstrip("#") for t in (tags or []) if str(t).strip())


def variant_defaults(post: dict) -> dict:
    """每个平台一组 title/desc/tags：优先用已保存的定制文案，否则按差异化规则生成。"""
    saved = (post.get("variants") or {})
    out = {}
    for p, _ in PLATFORMS:
        diff = core.differentiate(post, p)
        v = saved.get(p) or {}
        tags = v.get("tags")
        if isinstance(tags, str):
            tags = [t.strip().lstrip("#") for t in tags.replace("，", ",").split(",") if t.strip()]
        out[p] = {
            "title": str(v.get("title") or diff["title"]),
            "desc": str(v.get("desc") if v.get("desc") is not None else diff["desc"]),
            "tags": _join_tags(tags if tags is not None else diff["tags"]),
        }
    return out


def current_post_defaults():
    """用当前文案包完整预填表单（视频/封面/通用文案/五平台定制文案），点开即可一键发布。"""
    post = {}
    try:
        p = APP_HOME / "post.current.json"
        if p.exists():
            post = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        pass
    defaults = {"video": "", "cover": "", "title": "", "desc": "",
                "tags": "可爱,动画,雾中观,雾龙,雾蛙", "account": "wuzhongguan"}
    defaults.update({
        "video": str(post.get("file") or ""),
        "cover": str(post.get("cover") or ""),
        "title": str(post.get("title") or ""),
        "desc": str(post.get("desc") or ""),
        "tags": _join_tags(post.get("tags")) or defaults["tags"],
        "account": str(post.get("account") or "wuzhongguan"),
    })
    defaults["variants"] = variant_defaults(post)
    return defaults


def strip_qr_noise(text):
    """清掉终端二维码方块字符，日志只看人能读的信息。"""
    out = []
    for line in _ANSI.sub("", text).splitlines():
        body = line.strip()
        if len(body) > 16 and sum(c in _BLOCKS for c in body) / len(body) > 0.6:
            continue
        out.append(line.rstrip())
    return "\n".join(out)


def kill_proc_group(proc):
    """连浏览器子进程一起收掉，防止换码/取消后残留 Chromium（含主进程已退出的情况）。"""
    if proc is None:
        return
    if os.name != "posix":
        if proc.poll() is None:
            proc.terminate()
        return
    try:
        pgid = os.getpgid(proc.pid)
    except OSError:
        pgid = proc.pid  # start_new_session=True 时 pgid 通常就是主进程 pid
    try:
        os.killpg(pgid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        return
    if proc.poll() is None:
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        pass


def cookie_path(plat, account):
    return APP_HOME / "social-auto-upload" / "cookies" / f"{plat}_{account}.json"


def probe_one(plat, cn, account):
    """真校验：跑 sau <平台> check，不靠 cookie 文件在不在猜。"""
    f = cookie_path(plat, account)
    base = {"cn": cn, "cookie": f.exists(),
            "mtime": time.strftime("%m-%d %H:%M", time.localtime(f.stat().st_mtime)) if f.exists() else None,
            "state": "unknown", "ok": False, "detail": ""}
    if not f.exists():
        base.update(state="invalid", detail="无本地 cookie，需扫码登录")
        return base
    sau = setup_sau.sau_path()
    if not sau:
        base["detail"] = "sau 引擎未安装"
        return base
    try:
        r = subprocess.run([sau, plat, "check", "--account", account],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=25, env=clean_env())
        out = (r.stdout or "") + (r.stderr or "")
        low = out.lower()
        if any(k in low for k in ("invalid", "expired", "过期", "失效", "未登录", "not logged")):
            # 与 publish.check_login 一致：抖音无头校验撞反爬误判失效时，cookie 在盘上照常尝试
            if plat == "douyin":
                state, ok = "stale-check", True
            else:
                state, ok = "invalid", False
        elif r.returncode == 0:
            state, ok = "valid", True
        else:
            state, ok = "unknown", False
        lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
        base.update(state=state, ok=ok,
                    detail=lines[-1][:100] if lines else f"exit {r.returncode}")
    except subprocess.TimeoutExpired:
        base.update(state="unknown", detail="检测超时(25s)，不强制重扫")
    except Exception as e:
        base.update(state="unknown", detail=str(e)[:100])
    return base


def refresh_states(account, force=False):
    """后台逐个真实校验，结果边测边更新，避免网页每 1.5 秒轮询卡住。"""
    with STATE_LOCK:
        if STATE["busy"]:
            return
        if STATE["account"] != account:
            STATE["data"], STATE["updated"] = {}, 0.0
            STATE["account"] = account
        STATE["busy"] = True
    say("[检测] 开始真实 sau 登录态校验（逐平台，约需十几秒）…")

    def worker():
        probe = {}
        try:
            for plat, cn in PLATFORMS:
                res = probe_one(plat, cn, account)
                probe[plat] = res
                with STATE_LOCK:
                    STATE["data"] = dict(probe)
                say(f"[检测] {cn}: {res['state']} — {res['detail']}")
        finally:
            with STATE_LOCK:
                STATE["busy"] = False
                STATE["updated"] = time.time()
    threading.Thread(target=worker, daemon=True).start()


def login_states(account):
    """返回最近一次真实校验结果；缓存过期或 cookie 有更新时后台重检。"""
    with STATE_LOCK:
        data = dict(STATE["data"])
        updated, busy = STATE["updated"], STATE["busy"]
        same = STATE["account"] == account
    if not same or not data:
        data = {p: {"cn": cn, "cookie": cookie_path(p, account).exists(),
                    "mtime": None, "state": "checking", "ok": False,
                    "detail": "真实校验中…"}
                for p, cn in PLATFORMS}
    files_changed = any(
        cookie_path(p, account).exists()
        and cookie_path(p, account).stat().st_mtime > updated
        for p, _ in PLATFORMS)
    stale = (time.time() - updated > STATE_TTL) or files_changed
    with LOCK:
        job_running = (JOB["proc"] is not None and JOB["proc"].poll() is None
                       and JOB["kind"] not in ("dry", None)) or bool(LOGINS)
    if stale and not busy:
        if job_running:
            for v in data.values():
                if v.get("state") == "checking":
                    v["state"], v["detail"] = "paused", "发布/登录任务进行中，暂不重复校验"
        else:
            refresh_states(account)
    return data

def newest_qr(plat=None, account=None):
    """只认当前平台+账号自己的二维码，绝不捞到上一个平台的码（vp-publish 教训）。"""
    plat = plat or QR_PLATFORM[0]
    account = account or QR_ACCOUNT[0]
    if not plat:
        return None
    best = None
    pat = f"{glob.escape(plat)}_{glob.escape(account)}_*qrcode*.png"
    patterns = list((SAU_ROOT / "cookies").glob(pat))
    if plat == "bilibili":  # biliup 需要真终端，二维码落在运行目录 qrcode.png
        patterns += list(SAU_ROOT.glob("qrcode*.png")) + list(APP_HOME.glob("qrcode*.png"))
    for f in patterns:
        try:
            mt = f.stat().st_mtime
        except OSError:
            continue
        if mt >= QR_SINCE.get(plat, 0) - 5 and (best is None or mt > best.stat().st_mtime):
            best = f
    if best:
        QR_AGE[0] = time.time() - best.stat().st_mtime
    return best


def say(line):
    with LOCK:
        LOG_LINES.append(line.rstrip())
        del LOG_LINES[:-500]


def results_snapshot():
    with RESULTS_LOCK:
        return {p: dict(v) for p, v in RESULTS.items()}


def set_result(plat, status, reason=""):
    with RESULTS_LOCK:
        cur = RESULTS.get(plat, {})
        RESULTS[plat] = {"status": status, "reason": str(reason or "")[:400],
                         "updated": time.time(), "prev": cur.get("status", "")}


def cli_cmd(*args):
    return [sys.executable, str(HERE / "cli.py"), *args]


def spawn(cmd, kind="job"):
    """同步创建进程并登记 JOB，避免调用方等待时读不到 proc；后台线程只负责读日志。"""
    with LOCK:
        old = JOB["proc"]
        if old and old.poll() is None:
            if kind == "login" and JOB["kind"] == "login":
                JOB["proc"], JOB["kind"] = None, None
            else:
                busy_kind = JOB["kind"]
                say(f"[拒绝] 已有任务在跑（{busy_kind}），防重复发布，等它结束")
                return False
        say("$ " + " ".join(cmd))
        try:
            kw = {"start_new_session": True} if os.name == "posix" else {}
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, encoding="utf-8", errors="replace",
                                    env=clean_env(), **kw)
        except Exception as e:
            say(f"[出错] {e}")
            return False
        JOB["proc"], JOB["kind"] = proc, kind
    if old and old.poll() is None and kind == "login":
        kill_proc_group(old)
        say("[换码] 已停旧登录会话（含浏览器），生成新二维码…")

    def on_exit(p):
        with LOCK:
            if JOB["proc"] is p:
                JOB["proc"], JOB["kind"] = None, None
    _pump(proc, on_exit)
    return True


def _pump(proc, on_exit=None):
    """后台流式收子进程日志，退出时回调清理登记。"""
    def worker():
        try:
            for line in proc.stdout:
                line = str(line).rstrip("\n")
                if line.startswith("@@WZG_PROGRESS@@"):
                    try:
                        ev = json.loads(line[len("@@WZG_PROGRESS@@"):])
                        p = ev.get("platform")
                        if p in PLAT_CN:
                            if ev.get("event") == "start":
                                set_result(p, "loading", "发布中…")
                            elif ev.get("event") == "done":
                                set_result(p, ev.get("status", "success"), ev.get("reason", ""))
                    except Exception:
                        pass
                    continue
                say(strip_qr_noise(line))
            proc.wait()
            say(f"[结束] exit {proc.returncode}")
        except Exception as e:
            say(f"[出错] {e}")
        finally:
            if on_exit:
                on_exit(proc)
    threading.Thread(target=worker, daemon=True).start()


def kill_all_logins():
    """收掉所有并发出码的登录会话（含各自 Chromium 子进程）。"""
    with LOCK:
        procs = list(LOGINS.values())
        LOGINS.clear()
    for proc in procs:
        kill_proc_group(proc)


def open_qr_page(plat, account):
    """页面内显示不了真实二维码时，直接打开独立扫码页让用户扫。"""
    if os.environ.get("WZG_NO_BROWSER") == "1":
        say(f"[扫码页] {PLAT_CN[plat]} 独立扫码页已就绪（测试模式不自动弹窗）")
        return
    url = (BASE_URL[0].rstrip("/") + "/qrpage?platform="
           + quote(plat) + "&account=" + quote(account))
    try:
        webbrowser.open(url)
    except Exception as e:
        say(f"[提示] 自动打开扫码页失败: {e}（可手动打开 {url}）")


def start_login(plat, account, open_page=False):
    """拉起真实扫码登录：支持多平台并发出码，二维码统一显示在主界面小网格。"""
    if plat not in PLAT_CN:
        say(f"[登录] 未知平台 {plat}")
        return False
    QR_PLATFORM[0], QR_ACCOUNT[0] = plat, account
    QR_SINCE[plat] = time.time() - 5
    with LOCK:
        old = LOGINS.pop(plat, None)
    if old and old.poll() is None:
        kill_proc_group(old)
        say(f"[换码] 已停 {PLAT_CN[plat]} 旧登录会话，生成新二维码…")
    if plat == "bilibili":
        # biliup 硬要求 stdin/stdout 都是 tty，网页子进程给不了，开真终端跑
        sau = setup_sau.sau_path()
        script = APP_HOME / "login_bilibili.command"
        APP_HOME.mkdir(parents=True, exist_ok=True)
        script.write_text(
            '#!/bin/sh\n'
            f'cd "{SAU_ROOT}"\n'
            f'"{sau}" bilibili login --account "{account}"\n'
            'echo "\n登录完成后按回车关闭本窗口"\nread -r _\n',
            encoding="utf-8")
        script.chmod(0o755)
        say("[扫码登录] B站需真终端出码，已打开终端；二维码同时显示在主界面供扫描…")
        try:
            subprocess.Popen(["open", str(script)], env=clean_env())
        except Exception as e:
            say(f"[出错] 打开终端失败: {e}，请在终端手动执行 sau bilibili login --account {account}")
    else:
        sau = setup_sau.sau_path()
        if not sau:
            say("[登录] sau 引擎未安装，请先点「检测登录态」触发自动安装")
            return False
        cmd = [sau, plat, "login", "--account", account, "--headed"]
        say(f"[扫码登录] {PLAT_CN[plat]} 正在生成真实二维码（过期自动换新）…")
        kw = {"start_new_session": True} if os.name == "posix" else {}
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, encoding="utf-8", errors="replace",
                                    env=clean_env(), **kw)
        except Exception as e:
            say(f"[出错] {e}")
            return False
        with LOCK:
            LOGINS[plat] = proc

        def clear(p):
            with LOCK:
                if LOGINS.get(plat) is p:
                    LOGINS.pop(plat, None)
        _pump(proc, clear)
    if open_page:
        open_qr_page(plat, account)
    return True


def flow_snapshot():
    with FLOW_LOCK:
        d = dict(FLOW)
    for k in ("pending", "done", "platforms"):
        d[k] = list(d.get(k) or [])
    d["results"] = results_snapshot()
    return d


def wait_logins(plats, account, before_map):
    """同时等待所有待扫码平台：cookie 更新后真校验；每平台独立过期换码、退出重试。"""
    started = time.time()
    track = {p: {"before": before_map.get(p, 0.0), "qr_at": time.time(), "restarts": 0}
             for p in plats}
    while time.time() - started < 600:
        with FLOW_LOCK:
            if FLOW.get("cancel") or FLOW.get("skip"):
                return False
        if not track:
            return True
        for p in list(track):
            st = track[p]
            f = cookie_path(p, account)
            mtime = f.stat().st_mtime if f.exists() else 0.0
            if mtime > st["before"] + 0.5:
                res = probe_one(p, PLAT_CN[p], account)
                with STATE_LOCK:
                    STATE["data"][p] = res
                if res["ok"]:
                    say(f"[扫码完成] {PLAT_CN[p]} 登录态 {res['state']} — {res['detail']}")
                    with LOCK:
                        proc = LOGINS.pop(p, None)
                    if proc:
                        kill_proc_group(proc)
                    with FLOW_LOCK:
                        if p in FLOW["pending"]:
                            FLOW["pending"].remove(p)
                        if p not in FLOW["done"]:
                            FLOW["done"].append(p)
                    del track[p]
                    continue
                st["before"] = mtime
                say(f"[扫码] {PLAT_CN[p]} cookie 已更新但校验 {res['state']}，继续等待确认…")
            with LOCK:
                proc = LOGINS.get(p)
            # B站登录终端由用户自行关闭，不归 LOGINS 管理
            alive = (proc is not None and proc.poll() is None) or p == "bilibili"
            if not alive:
                res = probe_one(p, PLAT_CN[p], account)
                with STATE_LOCK:
                    STATE["data"][p] = res
                if res["ok"]:
                    say(f"[扫码完成] {PLAT_CN[p]} 登录态 {res['state']}")
                    with FLOW_LOCK:
                        if p in FLOW["pending"]:
                            FLOW["pending"].remove(p)
                        if p not in FLOW["done"]:
                            FLOW["done"].append(p)
                    del track[p]
                    continue
                st["restarts"] += 1
                if st["restarts"] <= 3:
                    say(f"[重试] {PLAT_CN[p]} 登录会话退出且未生效，第 {st['restarts']} 次重新出码…")
                    start_login(p, account)
                    st["qr_at"] = time.time()
                    st["before"] = f.stat().st_mtime if f.exists() else 0.0
                else:
                    say(f"[跳过] {PLAT_CN[p]} 多次扫码未成功")
                    with FLOW_LOCK:
                        if p in FLOW["pending"]:
                            FLOW["pending"].remove(p)
                    del track[p]
            elif time.time() - st["qr_at"] > QR_TTL:
                say(f"[换码] {PLAT_CN[p]} 二维码超过 {QR_TTL} 秒，自动换新…")
                start_login(p, account)
                st["qr_at"] = time.time()
        time.sleep(1.5)
    say("[超时] 等待扫码超过 10 分钟")
    return False


def start_publish_flow(account, plats, post_path):
    """一键发布门禁：真检测 → 主界面列出需登录平台并显示真实二维码 → 完成后真发。"""
    with FLOW_LOCK:
        if FLOW["active"]:
            say("[拒绝] 一键发布流程已在进行中，请等它结束")
            return False
        FLOW.update(active=True, stage="checking", pending=[], current=None,
                    done=[], account=account, platforms=list(plats),
                    post_path=str(post_path), error="", started=time.time(),
                    skip=False, cancel=False)
    with RESULTS_LOCK:
        RESULTS.clear()
        for p in plats:
            RESULTS[p] = {"status": "checking", "reason": "检测登录态中…",
                          "updated": time.time(), "prev": ""}
    threading.Thread(target=flow_worker, args=(account, list(plats), str(post_path)),
                     daemon=True).start()
    return True


def run_publish(account, plats, post_path):
    cmd = cli_cmd("publish", str(post_path), "--account", account,
                  "--platforms", ",".join(plats), "--execute", "--progress")
    say("[一键发布] 登录态就绪，开始真实发布…")
    spawn(cmd, kind="publish")
    while True:
        with LOCK:
            proc = JOB["proc"]
        if proc is None or proc.poll() is not None:
            break
        time.sleep(1.0)


def flow_worker(account, plats, post_path):
    try:
        say("[一键发布] 第 1 步：真实检测所选平台登录态…")
        need = []
        for p in plats:
            res = probe_one(p, PLAT_CN[p], account)
            with STATE_LOCK:
                STATE["data"][p] = res
            say(f"[预检] {PLAT_CN[p]}: {res['state']} — {res['detail']}")
            # 只有明确失效/无 cookie 才要求扫码；检测超时或引擎异常不逼用户重扫，
            # 与 publish.check_login 一致，交给发布器按 cookie 尝试。
            if res["state"] == "invalid":
                need.append(p)
                set_result(p, "login", "待扫码登录（登录态已失效）")
            else:
                set_result(p, "checking", "登录态可用，等待发布" if res["ok"] else f"检测异常（{res['detail'][:80]}），将按 cookie 尝试")
        with FLOW_LOCK:
            if FLOW.get("cancel"):
                with RESULTS_LOCK:
                    for r in RESULTS.values():
                        if r["status"] in ("checking", "login", "loading"):
                            r["status"], r["reason"] = "failed", "已取消"
                return
            FLOW["pending"] = list(need)
            FLOW["stage"] = "need_login" if need else "publishing"
        if need:
            say("[待扫码] 需要登录：" + "、".join(PLAT_CN[p] for p in need)
                + " —— 小二维码已同时显示在主界面，逐个扫完自动继续真发布")
            before_map = {}
            for p in need:
                with FLOW_LOCK:
                    if FLOW.get("cancel"):
                        kill_all_logins()
                        with RESULTS_LOCK:
                            for r in RESULTS.values():
                                if r["status"] in ("checking", "login", "loading"):
                                    r["status"], r["reason"] = "failed", "已取消"
                        return
                f = cookie_path(p, account)
                before_map[p] = f.stat().st_mtime if f.exists() else 0.0
                start_login(p, account)
                time.sleep(0.4)  # 错峰启动，避免多个 Chromium 同时抢资源
            with FLOW_LOCK:
                FLOW["current"] = need[0]
            wait_logins(need, account, before_map)
            kill_all_logins()
            with FLOW_LOCK:
                FLOW["current"] = None
                skip = FLOW.get("skip")
            if skip:
                say("[一键发布] 已跳过剩余扫码，直接尝试发布（失效平台会被发布器拦下）")
                with RESULTS_LOCK:
                    for p in plats:
                        if RESULTS.get(p, {}).get("status") == "login":
                            RESULTS[p]["reason"] = "跳过扫码，直接尝试发布"
        with FLOW_LOCK:
            if FLOW.get("cancel"):
                with RESULTS_LOCK:
                    for r in RESULTS.values():
                        if r["status"] in ("checking", "login", "loading"):
                            r["status"], r["reason"] = "failed", "已取消"
                return
            FLOW["pending"] = []
            FLOW["current"] = None
            FLOW["stage"] = "publishing"
        with RESULTS_LOCK:
            for p in plats:
                if RESULTS.get(p, {}).get("status") not in ("success", "failed", "skipped"):
                    RESULTS[p] = {"status": "loading", "reason": "发布中…",
                                  "updated": time.time(), "prev": ""}
        run_publish(account, plats, post_path)
        with RESULTS_LOCK:
            for p in plats:
                r = RESULTS.get(p)
                if r and r["status"] == "loading":
                    r["status"], r["reason"] = "failed", "发布进程已结束，未收到该平台结果"
        with FLOW_LOCK:
            FLOW["stage"] = "done"
            FLOW["active"] = False
        say("[一键发布] 发布流程结束，逐平台结果见上方「发布结果」")
    except Exception as e:
        say(f"[一键发布出错] {e}")
        with RESULTS_LOCK:
            for r in RESULTS.values():
                if r["status"] in ("checking", "login", "loading"):
                    r["status"], r["reason"] = "failed", f"流程出错：{str(e)[:120]}"
        with FLOW_LOCK:
            FLOW["stage"] = "error"
            FLOW["error"] = str(e)[:200]
            FLOW["active"] = False


PAGE = """<!doctype html><html lang="zh"><head><meta charset="utf-8">
<title>一键发布 v2.0.6</title><style>
body{font-family:-apple-system,sans-serif;background:#101418;color:#e8edf2;margin:0;padding:24px}
.card{max-width:760px;margin:auto;background:#1a2129;border-radius:16px;padding:24px}
h1{font-size:22px;margin:0 0 4px}.sub{color:#93a3b5;font-size:13px;margin-bottom:16px}
label{display:block;font-size:13px;color:#93a3b5;margin:12px 0 4px}
input,textarea{width:100%;box-sizing:border-box;background:#0d1117;color:#e8edf2;border:1px solid #303a46;border-radius:8px;padding:10px;font-size:15px}
.pathrow{display:flex;gap:8px;align-items:center}.pathrow input{flex:1;min-width:0}
.pathrow button{white-space:nowrap;padding:10px 14px;font-size:14px;background:#2b3644}
.hint{font-size:12px;color:#93a3b5;margin-top:4px;min-height:16px}
.plats{display:flex;gap:16px;flex-wrap:wrap;margin-top:6px}.plats label{color:#e8edf2;font-size:15px;margin:0}
.vgrid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;margin-top:8px}
.vcard{background:#0d1117;border:1px solid #303a46;border-radius:10px;padding:10px}
.vhead{display:flex;justify-content:space-between;align-items:center;font-weight:700;font-size:14px;margin-bottom:4px}
.vhead button{padding:4px 9px;font-size:12px;border-radius:6px}
.vcard label{margin:6px 0 3px;font-size:12px}
.vcard input,.vcard textarea{padding:7px 9px;font-size:13px}
.vbtns{display:flex;gap:8px;margin-top:8px;flex-wrap:wrap}
.vbtns button{padding:7px 12px;font-size:13px}
@media(max-width:680px){.vgrid{grid-template-columns:1fr}}
.btns{display:flex;gap:10px;margin-top:20px;flex-wrap:wrap}
button{border:0;border-radius:10px;padding:12px 18px;font-size:15px;cursor:pointer;background:#2b3644;color:#e8edf2}
button.go{background:#0a84ff;color:#fff;font-weight:700}
.results{background:#0d1117;border:1px solid #303a46;border-radius:10px;overflow:hidden}
.rrow{display:flex;align-items:center;gap:12px;padding:11px 14px;border-bottom:1px solid #202a34;font-size:14px}
.rrow:last-child{border-bottom:0}
.rname{width:84px;font-weight:700;flex:none}
.rstatus{width:112px;flex:none;display:flex;align-items:center;gap:6px;font-weight:700}
.rreason{color:#93a3b5;font-size:13px;flex:1;word-break:break-word}
.spin{width:13px;height:13px;border:2px solid #303a46;border-top-color:#0a84ff;border-radius:50%;display:inline-block;animation:spin .8s linear infinite}
@keyframes spin{to{transform:rotate(360deg)}}
</style></head><body><div class="card">
<h1>一键发布 v2.0.6</h1><div class="sub">已预填当前文案，点开即可一键发布 · 登录态真实校验 · 未登录先扫码 · 逐个平台发，失败隔离</div>
<div id="states" style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px"></div>
<div id="loginqueue" style="display:none;background:#2a2113;border:1px solid #ffd60a;border-radius:12px;padding:14px;margin-bottom:12px">
<div id="lqtitle" style="color:#ffd60a;font-size:16px;font-weight:800;margin-bottom:8px"></div>
<div id="lqlist" style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:8px"></div>
<div id="lqtip" style="font-size:13px;color:#e8edf2;margin-bottom:8px"></div>
<div class="btns" style="margin-top:0">
<button type="button" onclick="openQRPage()">需要大图？打开独立页</button>
<button type="button" id="btn-renew-lq" onclick="renewQR()">换一张二维码</button>
<button type="button" onclick="act('skip_login')">跳过扫码直接发布</button>
<button type="button" onclick="act('cancel_flow')">取消流程</button>
</div></div>
<div id="qrbox" style="display:none;text-align:center;margin-bottom:12px;background:#2a2113;border:1px solid #ffd60a;border-radius:12px;padding:12px">
<div style="color:#ffd60a;font-size:15px;font-weight:800;margin-bottom:8px" id="qrtip">请用对应 App 扫码登录</div>
<div id="qrgrid" style="display:flex;flex-wrap:wrap;gap:8px;justify-content:center"></div>
<div style="margin-top:8px;font-size:12px"><a href="#" onclick="openQRPage();return false" style="color:#0a84ff">需要大图？打开独立页</a> · <a href="#" id="lnk-renew" onclick="renewQR();return false" style="color:#ffd60a">换一张二维码</a></div></div>
<form id="f">
<label>视频文件（点「选择视频…」弹系统文件框，也可手动填完整路径）</label>
<div class="pathrow"><input name="video" value="__VIDEO__" placeholder="/Users/你/Movies/成品.mp4">
<button type="button" onclick="pickFile('video')">选择视频…</button></div>
<div class="hint" id="hint-video"></div>
<label>封面图片（可选，点「选择封面…」或手动填路径）</label>
<div class="pathrow"><input name="cover" value="__COVER__" placeholder="/Users/你/Movies/封面.jpg">
<button type="button" onclick="pickFile('cover')">选择封面…</button>
<button type="button" onclick="previewCover()">预览封面…</button></div>
<div class="hint" id="hint-cover"></div>
<label>账号名</label><input name="account" value="__ACCOUNT__">
<label>发布到</label><div class="plats">
__PLATS__
</div>
<label>通用文案（基准，用于批量生成各平台差异化文案）</label>
<input name="title" value="__TITLE__" placeholder="标题写这里">
<label>简介</label><textarea name="desc" rows="2">__DESC__</textarea>
<label>话题（逗号分隔）</label><input name="tags" value="__TAGS__">
<label>各平台定制文案（最终发布以这里每个平台的输入框为准）</label>
<div class="vbtns">
<button type="button" onclick="syncBase()">同步通用文案到全部</button>
<button type="button" onclick="regenVariants()">重新生成差异化</button>
</div>
<div class="vgrid">__VARIANTS__</div>
<div class="btns">
<button type="button" onclick="act('check')">① 检测登录态</button>
<button type="button" onclick="act('keepalive')">保活续期</button>
<button type="button" onclick="act('dry')">② 预览命令</button>
<button type="button" class="go" onclick="if(confirm('确认一键发布？\\n会先真校验所选平台登录态；需要扫码的平台会显示在本页面二维码区，逐个扫码完成后自动真实发布。'))act('go')">③ 一键发布（检测+扫码+真发）</button>
</div></form>
<label>发布结果</label>
<div id="resulttable" class="results"><div class="rrow" style="color:#93a3b5">点「③ 一键发布」后，这里逐行显示每个平台的发布状态与结果</div></div>
</div>
<div id="covermodal" style="display:none;position:fixed;inset:0;background:rgba(0,0,0,.78);z-index:99;align-items:center;justify-content:center" onclick="if(event.target===this)closeCover()">
<div style="background:#1a2129;padding:16px;border-radius:14px;max-width:92vw;max-height:92vh;overflow:auto;text-align:center">
<div style="display:flex;gap:12px;justify-content:space-between;align-items:center;margin-bottom:10px">
<span id="covername" style="font-size:13px;color:#93a3b5;overflow:hidden;text-overflow:ellipsis;white-space:nowrap"></span>
<button type="button" onclick="closeCover()" style="padding:6px 12px;font-size:13px">关闭</button>
</div>
<img id="coverimg" style="max-width:85vw;max-height:76vh;border-radius:8px;background:#0d1117" alt="封面预览">
<div id="covererr" style="display:none;color:#ffd60a;font-size:13px;margin-top:8px">找不到该封面文件，请重新选择</div>
</div></div>
<script>
async function postAct(fd){
 fd.set('token','__TOKEN__');
 const r=await fetch('/act',{method:'POST',body:new URLSearchParams(fd)});
 if(r.status===403){
  if(!sessionStorage.getItem('wzg_reloaded')){
   sessionStorage.setItem('wzg_reloaded','1');
   alert('本地服务已重启，页面将自动刷新');
   location.reload();
  }
  return false;
 }
 return true;
}
async function act(a){
 const fd=new FormData(document.getElementById('f')); fd.set('action',a);
 await postAct(fd);
}
const VARIANT_PLATS=['douyin','kuaishou','xiaohongshu','bilibili','tencent'];
function baseFields(){
 const f=document.getElementById('f');
 return {title:f.elements.title.value.trim(),desc:f.elements.desc.value.trim(),tags:f.elements.tags.value.trim()};
}
function copyBaseTo(p){
 const b=baseFields(),f=document.getElementById('f');
 f.elements['v_'+p+'_title'].value=b.title;
 f.elements['v_'+p+'_desc'].value=b.desc;
 f.elements['v_'+p+'_tags'].value=b.tags;
}
function syncBase(){VARIANT_PLATS.forEach(copyBaseTo);}
async function regenVariants(){
 const fd=new FormData(document.getElementById('f')); fd.set('action','regen_variants');
 if(await postAct(fd)) location.reload();
}
async function pickFile(kind){
 const r=await fetch('/pick?kind='+encodeURIComponent(kind));const d=await r.json();
 if(d.error){alert(d.error);return;}
 if(d.path){document.querySelector('[name='+kind+']').value=d.path;checkFile(kind);}
}
async function checkFile(kind){
 const p=document.querySelector('[name='+kind+']').value.trim();
 const hint=document.getElementById('hint-'+kind);
 if(!p){hint.textContent='';hint.style.color='#93a3b5';return;}
 const r=await fetch('/fexists?path='+encodeURIComponent(p));const d=await r.json();
 hint.textContent=d.exists?'已找到文件':'找不到文件，请重新选择或检查路径';
 hint.style.color=d.exists?'#30d158':'#ffd60a';
}
for(const k of ['video','cover']){
 document.querySelector('[name='+k+']').addEventListener('change',()=>checkFile(k));
 checkFile(k);
}
function previewCover(){
 const p=document.querySelector('[name=cover]').value.trim();
 if(!p){alert('先选择或填写封面图片路径');return;}
 document.getElementById('covername').textContent=p;
 document.getElementById('covererr').style.display='none';
 const img=document.getElementById('coverimg');
 img.style.display='block';
 img.onerror=()=>{img.style.display='none';document.getElementById('covererr').style.display='block';};
 img.src='/cover?t='+Date.now()+'&path='+encodeURIComponent(p);
 document.getElementById('covermodal').style.display='flex';
}
function closeCover(){
 document.getElementById('covermodal').style.display='none';
 const img=document.getElementById('coverimg');
 img.onerror=null; img.src='';
}
const PLAT_CN={douyin:'抖音',kuaishou:'快手',xiaohongshu:'小红书',bilibili:'B站',tencent:'视频号'};
const RESULT_UI={idle:['待发布','#8e8e93'],checking:['检测中…','#8e8e93'],login:['待扫码登录','#ffd60a'],
 loading:['发布中…','#0a84ff'],success:['发布成功','#30d158'],failed:['发布失败','#ff453a'],skipped:['已跳过','#ffd60a']};
function renderResults(fl){
 const el=document.getElementById('resulttable');
 const order=Object.keys(PLAT_CN);
 let rows=fl.results&&Object.keys(fl.results).length
  ? Object.entries(fl.results).sort((a,b)=>order.indexOf(a[0])-order.indexOf(b[0]))
  : (fl.platforms||[]).map(p=>[p,{status:'idle',reason:''}]);
 if(!rows.length){
  el.innerHTML='<div class="rrow" style="color:#93a3b5">点「③ 一键发布」后，这里逐行显示每个平台的发布状态与结果</div>';
  return;
 }
 el.innerHTML=rows.map(([p,r])=>{
  const [label,color]=RESULT_UI[r.status]||RESULT_UI.idle;
  const icon=r.status==='loading'?'<span class="spin"></span>':(r.status==='success'?'✓':(r.status==='failed'?'✕':''));
  const reason=String(r.reason||'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
  return `<div class="rrow"><span class="rname">${PLAT_CN[p]||p}</span><span class="rstatus" style="color:${color}">${icon}${label}</span><span class="rreason">${reason}</span></div>`;
 }).join('');
}

const STATE_UI={valid:['✅有效','#30d158'],'stale-check':['⚠️可尝试','#ffd60a'],invalid:['❌已失效','#ff453a'],unknown:['⚠️检测异常','#ffd60a'],checking:['⏳检测中','#8e8e93'],paused:['⏸稍后检测','#8e8e93']};
let qrPlat=null, qrBorn=0, lastFlowPlat=null, lastGridSig='', qrTick=0;
function renderQRGrid(plats, doneSet, acc){
 const grid=document.getElementById('qrgrid');
 const sig=plats.join(',')+'|'+[...doneSet].sort().join(',');
 if(sig!==lastGridSig){
  lastGridSig=sig; qrTick=0;
  grid.innerHTML=plats.map(p=>{
   const cn=PLAT_CN[p]||p, done=doneSet.has(p);
   return `<div style="width:132px;background:#101418;border:1px solid ${done?'#30d158':'#ffd60a'};border-radius:10px;padding:6px;text-align:center">
    <div style="font-size:13px;font-weight:700;color:${done?'#30d158':'#ffd60a'};margin-bottom:4px">${cn}${done?' ✓':''}</div>
    ${done?'<div style="width:116px;height:116px;line-height:116px;background:#0d1117;border-radius:6px;color:#30d158;font-size:12px">已扫码登录</div>'
         :`<img class="qrimg" data-p="${p}" style="width:116px;height:116px;background:#fff;border-radius:6px;padding:3px;object-fit:contain" alt="${cn}二维码">`}
    <div class="qrst" data-p="${p}" style="font-size:11px;color:#93a3b5;margin-top:3px">${done?'已就绪':'出码中…'}</div>
   </div>`;
  }).join('');
 }
 const tick=Math.floor(Date.now()/3000);
 if(tick!==qrTick){
  qrTick=tick;
  grid.querySelectorAll('img.qrimg').forEach(img=>{
   const p=img.dataset.p;
   img.onload=()=>{const s=grid.querySelector('.qrst[data-p="'+p+'"]');if(s)s.textContent='待扫码';};
   img.onerror=()=>{const s=grid.querySelector('.qrst[data-p="'+p+'"]');if(s)s.textContent='出码中…';};
   img.src='/qr?platform='+encodeURIComponent(p)+'&account='+acc+'&t='+tick;
  });
 }
}
function openQRPage(){
 const p=qrPlat||'douyin', a=document.querySelector('[name=account]').value||'wuzhongguan';
 window.open('/qrpage?platform='+encodeURIComponent(p)+'&account='+encodeURIComponent(a),'_blank');
}
async function renewQR(){ if(qrPlat) await loginPlat(qrPlat,false); }
async function loginPlat(p,showBox=true){
 qrPlat=p; qrBorn=Date.now();
 document.getElementById('qrtip').textContent=(PLAT_CN[p]||p)+'扫码登录 — 请用'+(PLAT_CN[p]||p)+' App 扫真实二维码（过期自动换新）';
 const fd=new FormData(); fd.set('action','login'); fd.set('platform',p);
 fd.set('account',document.querySelector('[name=account]').value||'wuzhongguan');
 if(showBox) document.getElementById('qrbox').style.display='block';
 await postAct(fd);
}
async function pollState(){
 try{
  const acc=encodeURIComponent(document.querySelector('[name=account]').value||'wuzhongguan');
  const [fr,sr]=await Promise.all([fetch('/flow'),fetch('/status?account='+acc)]);
  const fl=await fr.json(), d=await sr.json();
  renderResults(fl);
  const pending=new Set(fl.pending||[]), done=new Set(fl.done||[]);
  document.getElementById('states').innerHTML=Object.entries(d).map(([p,v])=>{
   const [label,color]=STATE_UI[v.state]||STATE_UI.unknown;
   const badge=pending.has(p)?' <b style="color:#ffd60a">· 待扫码</b>':(done.has(p)?' <b style="color:#30d158">· 已扫码</b>':'');
   const tail=v.state==='valid'?(v.mtime?' '+v.mtime:''):(v.detail?' · '+v.detail.slice(0,24):'');
   return `<span title="${(v.detail||'').replace(/"/g,'&quot;')}" style="background:#0d1117;border:1px solid ${pending.has(p)?'#ffd60a':color};border-radius:999px;padding:6px 12px;font-size:14px">${v.cn} ${label}${tail}${badge} <a href="#" onclick="loginPlat('${p}');return false" style="color:#0a84ff">扫码登录</a></span>`;
  }).join('');
  const lq=document.getElementById('loginqueue');
  const inFlowNeed=fl.active && fl.stage==='need_login' && (fl.pending||[]).length;
  if(inFlowNeed){
   const allQr=[...new Set([...(fl.pending||[]), ...(fl.done||[])])];
   lq.style.display='block';
   document.getElementById('lqtitle').textContent='⚠️ 一键发布前检测到 '+fl.pending.length+' 个平台待扫码';
   document.getElementById('lqlist').style.display='none';
   document.getElementById('lqtip').textContent='下方小二维码已同时生成，用对应 App 逐个扫完即自动继续真发布（无需另开页面）。';
   document.getElementById('btn-renew-lq').style.display='none';
   document.getElementById('lnk-renew').style.display='none';
   if(fl.current){ qrPlat=fl.current; qrBorn=Date.now(); }
   document.getElementById('qrtip').textContent='同时扫描下方二维码（每行 3 个，两行放 5 个）';
   document.getElementById('qrbox').style.display='block';
   renderQRGrid(allQr, new Set(fl.done||[]), acc);
   if(!lastFlowPlat){
    lastFlowPlat='on';
    document.getElementById('qrbox').scrollIntoView({behavior:'smooth',block:'center'});
   }
  }else{
   lq.style.display='none';
   document.getElementById('lqlist').style.display='flex';
   document.getElementById('btn-renew-lq').style.display='';
   document.getElementById('lnk-renew').style.display='';
   if(!fl.active) lastFlowPlat=null;
   document.getElementById('qrbox').style.display='none';
   renderQRGrid([], new Set(), acc);
   if(qrPlat){
    document.getElementById('qrtip').textContent=(PLAT_CN[qrPlat]||qrPlat)+'扫码登录 — 请用对应 App 扫码';
    document.getElementById('qrbox').style.display='block';
    renderQRGrid([qrPlat], new Set(), acc);
   }
  }
  if(qrPlat && (Date.now()-qrBorn>75000) && !(d[qrPlat]&&d[qrPlat].ok) && !inFlowNeed){renewQR();return;}
 }catch(e){}
}
setInterval(pollState,1500); pollState();
</script></body></html>"""


QR_PAGE = """<!doctype html><html lang="zh"><head><meta charset="utf-8">
<title>扫码登录 · 一键发布 v2.0.6</title><style>
body{font-family:-apple-system,sans-serif;background:#f2f4f7;color:#18212b;margin:0;padding:28px;text-align:center}
.card{max-width:460px;margin:auto;background:#fff;border-radius:18px;padding:28px;box-shadow:0 8px 30px rgba(0,0,0,.08)}
h1{font-size:22px;margin:0 0 6px}.tip{color:#5a6a7a;font-size:14px;margin-bottom:18px}
#qr{width:320px;height:320px;object-fit:contain;background:#fff;border:1px solid #dfe5eb;border-radius:12px}
.wait{width:320px;height:320px;line-height:320px;margin:auto;background:#fafbfc;border:1px dashed #c7d0da;border-radius:12px;color:#7a8a99}
.btns{margin-top:18px;display:flex;gap:10px;justify-content:center}
button{border:0;border-radius:10px;padding:11px 18px;font-size:15px;cursor:pointer;background:#0a84ff;color:#fff;font-weight:700}
button.sec{background:#e7ecf2;color:#263444}
a{color:#0a84ff;font-size:14px;display:inline-block;margin-top:14px}
</style></head><body><div class="card">
<h1 id="title">扫码登录</h1><div class="tip" id="tip">请用对应 App 扫码，登录后自动继续发布</div>
<div id="box"><div class="wait">真实二维码生成中…</div></div>
<div class="btns"><button type="button" onclick="renew()">换一张二维码</button>
<button type="button" class="sec" onclick="location.href='/'">返回主页面</button></div>
<a href="#" onclick="renew();return false">过期了？点这里立即换码</a>
</div><script>
let first=true;
async function poll(){
 try{
  const q=await fetch('/qrstate?platform=__PLAT__&account=__ACC__');const st=await q.json();
  document.getElementById('title').textContent=(st.cn||'平台')+' 扫码登录';
  document.getElementById('tip').textContent=st.terminal_only
    ? 'B站登录在真终端里出码，终端二维码会同时保存到 qrcode.png；扫完自动继续发布'
    : '请用'+(st.cn||'对应')+' App 扫码 · 二维码 '+Math.round(st.age||0)+' 秒（'+st.ttl+' 秒自动换新）';
  const r=await fetch('/qr?t='+Date.now());
  if(r.ok){
   const blob=await r.blob(); const url=URL.createObjectURL(blob);
   const old=document.getElementById('qr');
   if(old && old.src) URL.revokeObjectURL(old.src);
   document.getElementById('box').innerHTML='<img id="qr" src="'+url+'" alt="登录二维码">';
   first=false;
  }else if(r.status===410){ renew(); }
 }catch(e){}
}
async function renew(){
 const fd=new FormData(); fd.set('action','login'); fd.set('platform','__PLAT__');
 fd.set('account','__ACC__'); fd.set('token','__TOKEN__');
 const r=await fetch('/act',{method:'POST',body:new URLSearchParams(fd)});
 if(r.status===403){
  if(!sessionStorage.getItem('wzg_reloaded')){
   sessionStorage.setItem('wzg_reloaded','1');
   location.reload();
  }
  return;
 }
 poll();
}
setInterval(poll,1500); poll();
</script></body></html>"""


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == "/flow":
            self._send(json.dumps(flow_snapshot(), ensure_ascii=False),
                       "application/json; charset=utf-8")
        elif self.path == "/results":
            self._send(json.dumps(results_snapshot(), ensure_ascii=False),
                       "application/json; charset=utf-8")
        elif self.path.startswith("/status"):
            qs = parse_qs(urlparse(self.path).query)
            account = (qs.get("account") or ["wuzhongguan"])[0].strip() or "wuzhongguan"
            self._send(json.dumps(login_states(account), ensure_ascii=False),
                       "application/json; charset=utf-8")
        elif self.path.startswith("/qrpage"):
            qs = parse_qs(urlparse(self.path).query)
            plat = (qs.get("platform") or [QR_PLATFORM[0] or "douyin"])[0]
            if plat not in PLAT_CN:
                plat = "douyin"
            account = (qs.get("account") or [QR_ACCOUNT[0] or "wuzhongguan"])[0]
            page = (QR_PAGE.replace("__PLAT__", plat).replace("__ACC__", quote(account))
                    .replace("__TOKEN__", TOKEN))
            self._send(page, "text/html; charset=utf-8")
        elif self.path.startswith("/pick"):
            qs = parse_qs(urlparse(self.path).query)
            kind = (qs.get("kind") or ["video"])[0]
            path, err = pick_path("cover" if kind == "cover" else "video")
            self._send(json.dumps({"path": path, "error": err}, ensure_ascii=False),
                       "application/json; charset=utf-8")
        elif self.path.startswith("/fexists"):
            qs = parse_qs(urlparse(self.path).query)
            p = (qs.get("path") or [""])[0]
            self._send(json.dumps({"exists": bool(p) and Path(p).is_file()},
                                  ensure_ascii=False), "application/json; charset=utf-8")
        elif self.path.startswith("/cover"):
            qs = parse_qs(urlparse(self.path).query)
            p = (qs.get("path") or [""])[0]
            types = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
                     ".webp": "image/webp", ".gif": "image/gif", ".bmp": "image/bmp",
                     ".heic": "image/heic"}
            f = Path(p) if p else None
            if (f and f.is_file() and f.suffix.lower() in types
                    and f.stat().st_size <= 30 * 1024 * 1024):
                data = f.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", types[f.suffix.lower()])
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            else:
                self.send_response(404)
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
        elif self.path.startswith("/qrstate"):
            qs = parse_qs(urlparse(self.path).query)
            plat = (qs.get("platform") or [QR_PLATFORM[0] or "douyin"])[0]
            account = (qs.get("account") or [QR_ACCOUNT[0] or "wuzhongguan"])[0]
            f = newest_qr(plat, account)
            age = round(time.time() - f.stat().st_mtime, 1) if f else 0.0
            self._send(json.dumps({"platform": plat, "cn": PLAT_CN.get(plat, plat),
                                   "has_qr": bool(f), "age": age, "ttl": QR_TTL,
                                   "terminal_only": plat == "bilibili"},
                                  ensure_ascii=False), "application/json; charset=utf-8")
        elif self.path.startswith("/qr"):
            qs = parse_qs(urlparse(self.path).query)
            plat = (qs.get("platform") or [QR_PLATFORM[0]])[0] or None
            account = (qs.get("account") or [QR_ACCOUNT[0]])[0] or None
            f = newest_qr(plat, account)
            if f and time.time() - f.stat().st_mtime > QR_TTL:
                self.send_response(410); self.send_header("Cache-Control", "no-store"); self.end_headers()
            elif f:
                data = f.read_bytes()
                self.send_response(200); self.send_header("Content-Type", "image/png")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(data))); self.end_headers()
                self.wfile.write(data)
            else:
                self.send_response(404); self.send_header("Cache-Control", "no-store"); self.end_headers()
        elif self.path == "/log":
            with LOCK:
                body = "\n".join(LOG_LINES) or "就绪。"
            self._send(body, "text/plain; charset=utf-8")
        else:
            plats = "".join(
                f'<label><input type="checkbox" name="platforms" value="{p}" checked> {cn}</label>'
                for p, cn in PLATFORMS)
            d = current_post_defaults()
            vcards = "".join(
                '<div class="vcard"><div class="vhead"><span>' + cn + '</span>'
                '<button type="button" onclick="copyBaseTo(\'' + p + '\')">用通用文案</button></div>'
                '<label>标题</label><input name="v_' + p + '_title" value="'
                + html.escape(d["variants"][p]["title"], quote=True) + '">'
                '<label>简介</label><textarea name="v_' + p + '_desc" rows="2">'
                + html.escape(d["variants"][p]["desc"]) + '</textarea>'
                '<label>话题（逗号分隔）</label><input name="v_' + p + '_tags" value="'
                + html.escape(d["variants"][p]["tags"], quote=True) + '"></div>'
                for p, cn in PLATFORMS)
            page = (PAGE.replace("__PLATS__", plats)
                        .replace("__VARIANTS__", vcards)
                        .replace("__VIDEO__", html.escape(d["video"], quote=True))
                        .replace("__COVER__", html.escape(d["cover"], quote=True))
                        .replace("__TITLE__", html.escape(d["title"], quote=True))
                        .replace("__DESC__", html.escape(d["desc"]))
                        .replace("__TAGS__", html.escape(d["tags"], quote=True))
                        .replace("__ACCOUNT__", html.escape(d["account"], quote=True))
                        .replace("__TOKEN__", TOKEN))
            self._send(page, "text/html; charset=utf-8")

    def _send(self, body, ctype):
        data = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        form = parse_qs(self.rfile.read(n).decode("utf-8"))
        get = lambda k: (form.get(k) or [""])[0].strip()
        if get("token") != TOKEN:
            say("[拒绝] 令牌不对，非本页面请求（页面可能已过期，刷新即可）")
            data = b"forbidden"
            self.send_response(403)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        action, account = get("action"), get("account") or "wuzhongguan"
        if action == "clearlog":
            with LOCK:
                LOG_LINES.clear()
                LOG_LINES.append("日志已清除。")
            self._send("ok", "text/plain"); return
        raw_plats = []
        for v in (form.get("platforms") or [p for p, _ in PLATFORMS]):
            raw_plats += [x.strip() for x in v.split(",") if x.strip()]
        plat_list = list(dict.fromkeys(p for p in raw_plats if p in PLAT_CN))
        plats = ",".join(plat_list)
        say(f"[收到] action={action} platforms={plats}")
        if action == "login" and get("platform") in PLAT_CN:
            start_login(get("platform"), account)
        elif action == "check":
            with STATE_LOCK:
                STATE["data"], STATE["updated"], STATE["account"] = {}, 0.0, account
            refresh_states(account, force=True)
        elif action == "keepalive":
            run_keepalive(account, manual=True)
        elif action == "skip_login":
            with FLOW_LOCK:
                FLOW["skip"] = True
            say("[流程] 跳过剩余扫码，直接尝试发布")
        elif action == "cancel_flow":
            with FLOW_LOCK:
                FLOW["cancel"] = True
                FLOW["active"] = False
                FLOW["stage"] = "idle"
                FLOW["current"] = None
                FLOW["pending"] = []
            with RESULTS_LOCK:
                for r in RESULTS.values():
                    if r["status"] in ("checking", "login", "loading"):
                        r["status"], r["reason"] = "failed", "已取消"
            kill_all_logins()
            with LOCK:
                proc = JOB["proc"] if JOB["kind"] == "login" else None
                if proc:
                    JOB["proc"], JOB["kind"] = None, None
            if proc:
                kill_proc_group(proc)
            say("[流程] 已取消一键发布流程")
        elif action == "regen_variants":
            home = Path.home() / "Library/Application Support/WuzhongguanPublish"
            home.mkdir(parents=True, exist_ok=True)
            path = home / "post.current.json"
            old = {}
            if path.exists():
                try:
                    old = json.loads(path.read_text(encoding="utf-8"))
                except Exception:
                    pass
            post = dict(old)
            post.update({
                "file": get("video") or old.get("file"),
                "cover": get("cover") or None,
                "title": get("title") or old.get("title", ""),
                "desc": get("desc"),
                "tags": [t.strip().lstrip("#") for t in
                         get("tags").replace("，", ",").split(",") if t.strip()],
                "account": account,
            })
            post.pop("variants", None)
            post["variants"] = {
                p: core.differentiate(post, p) for p, _ in PLATFORMS}
            path.write_text(json.dumps(post, ensure_ascii=False, indent=2),
                            encoding="utf-8")
            say("[文案] 已按通用文案重新生成五平台差异化文案")
        elif action in ("dry", "go"):
            if not plat_list:
                say("[缺内容] 至少勾选一个平台")
            elif not get("video") or not get("title"):
                say("[缺内容] 视频路径和标题必填")
            else:
                # AppTranslocation 下 HERE 只读/不存在，文案包写用户目录（2026-12-23 实测崩溃）
                home = Path.home() / "Library/Application Support/WuzhongguanPublish"
                home.mkdir(parents=True, exist_ok=True)
                path = home / "post.current.json"
                old = {}
                if path.exists():
                    try:
                        old = json.loads(path.read_text(encoding="utf-8"))
                    except Exception:
                        pass
                post = {"file": get("video"), "cover": get("cover") or None,
                        "title": get("title"), "desc": get("desc"),
                        "tags": [t.strip().lstrip("#") for t in
                                 get("tags").replace("，", ",").split(",") if t.strip()],
                        "schedule": None, "ai_declaration": False}
                variants = {}
                for p, _ in PLATFORMS:
                    if f"v_{p}_title" in form or f"v_{p}_desc" in form or f"v_{p}_tags" in form:
                        variants[p] = {
                            "title": get(f"v_{p}_title"),
                            "desc": get(f"v_{p}_desc"),
                            "tags": [t.strip().lstrip("#") for t in
                                     get(f"v_{p}_tags").replace("，", ",").split(",") if t.strip()],
                        }
                if variants:
                    post["variants"] = variants
                elif old.get("variants"):
                    post["variants"] = old["variants"]
                path.write_text(json.dumps(post, ensure_ascii=False, indent=2),
                                encoding="utf-8")
                if action == "go":
                    start_publish_flow(account, plat_list, path)
                else:
                    spawn(cli_cmd("publish", str(path), "--account", account,
                                  "--platforms", plats), kind="dry")
        self._send("ok", "text/plain")


def run_keepalive(account, manual=False):
    """后台静默跑保活：校验通过即写回续期 cookie，不发布、不删失效 cookie。"""
    sau = setup_sau.sau_path()
    if not sau:
        say("[保活] sau 引擎未安装")
        return
    py = Path(sau).parent / "python"
    script = HERE / "keepalive.py"
    if not py.exists() or not script.exists():
        say("[保活] 缺少保活脚本或 sau 虚拟环境")
        return
    cmd = [str(py), str(script), "--account", account]
    say("[保活] 开始静默续期有效 cookie（不发布）…")

    def worker():
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=300, env=clean_env())
            for ln in (r.stdout or "").splitlines():
                if ln.strip():
                    say(ln.strip())
            if r.returncode != 0 and not (r.stdout or "").strip():
                say(f"[保活] 结束 exit {r.returncode} {(r.stderr or '').strip()[:120]}")
        except Exception as e:
            say(f"[保活] 出错: {e}")

    threading.Thread(target=worker, daemon=True).start()


def keepalive_daemon():
    """服务启动后每天静默保活一次，尽量拉长登录态、减少扫码次数。"""
    def worker():
        time.sleep(30)
        while True:
            try:
                st = APP_HOME / ".keepalive.json"
                age = (time.time() - json.loads(st.read_text(encoding="utf-8")).get("ts", 0)
                       if st.exists() else 1e9)
                with LOCK:
                    busy = (JOB["proc"] is not None and JOB["proc"].poll() is None) or bool(LOGINS)
                if age > 86400 and not busy:
                    run_keepalive("wuzhongguan")
            except Exception:
                pass
            time.sleep(1800)
    threading.Thread(target=worker, daemon=True).start()


def main():
    say("一键发布 v2.0.6 网页界面已启动（真实登录校验+真实二维码+逐平台发布结果）")
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", 18765), H)
    except OSError:
        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    BASE_URL[0] = url  # 端口被占用时随机端口，扫码页必须跟着改
    try:
        APP_HOME.mkdir(parents=True, exist_ok=True)
        (APP_HOME / "webui.url").write_text(url, encoding="utf-8")
    except Exception:
        pass
    print(f"一键发布界面: {url}", flush=True)
    if os.environ.get("WZG_NO_BROWSER") != "1":
        webbrowser.open(url)
    keepalive_daemon()
    srv.serve_forever()


if __name__ == "__main__":
    main()
