#!/usr/bin/env python3
"""一键五发 v2.0.4 本地网页界面（纯标准库，无 tkinter）。

双击 .app → 起本地服务 127.0.0.1 随机端口 → 自动开浏览器。
选视频路径、填标题文案话题、勾平台 → 检测登录态 / 预览 dry-run / 一键五发。
只绑 127.0.0.1，不对外暴露。
"""
import json
import os
import subprocess
import sys
import threading
import time
import secrets
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import setup_sau  # noqa: E402

PLATFORMS = [("douyin", "抖音"), ("kuaishou", "快手"), ("xiaohongshu", "小红书"),
             ("bilibili", "B站"), ("tencent", "视频号")]
TOKEN = secrets.token_hex(16)
LOG_LINES = []
LOCK = threading.Lock()



APP_HOME = Path.home() / "Library/Application Support/WuzhongguanPublish"
QR_SINCE = [0.0]
QR_PLATFORM = [""]
QR_ACCOUNT = ["wuzhongguan"]
QR_TTL = 60
JOB = {"proc": None, "kind": None}
STATE = {"account": "wuzhongguan", "data": {}, "updated": 0.0, "busy": False}
STATE_LOCK = threading.Lock()
STATE_TTL = 180


def cookie_path(plat, account):
    return APP_HOME / "social-auto-upload" / "cookies" / f"{plat}_{account}.json"


def probe_one(plat, cn, account):
    """真校验：跑 sau <平台> check，不靠 cookie 文件在不在猜。"""
    f = cookie_path(plat, account)
    base = {"cn": cn, "cookie": f.exists(),
            "mtime": time.strftime("%m-%d %H:%M", time.localtime(f.stat().st_mtime)) if f.exists() else None,
            "state": "unknown", "ok": False, "detail": ""}
    sau = setup_sau.sau_path()
    if not sau:
        base["detail"] = "sau 引擎未安装"
        return base
    try:
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
        r = subprocess.run([sau, plat, "check", "--account", account],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=60, env=env)
        out = (r.stdout or "") + (r.stderr or "")
        low = out.lower()
        if any(k in low for k in ("invalid", "expired", "过期", "失效", "未登录", "not logged")):
            state, ok = "invalid", False
        elif r.returncode == 0:
            state, ok = "valid", True
        else:
            state, ok = "unknown", False
        lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
        base.update(state=state, ok=ok,
                    detail=lines[-1][:100] if lines else f"exit {r.returncode}")
    except subprocess.TimeoutExpired:
        base.update(state="unknown", detail="检测超时(60s)")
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
                       and JOB["kind"] not in ("dry", None))
    if stale and not busy:
        if job_running:
            for v in data.values():
                if v.get("state") == "checking":
                    v["state"], v["detail"] = "paused", "发布/登录任务进行中，暂不重复校验"
        else:
            refresh_states(account)
    return data

def newest_qr():
    plat, account = QR_PLATFORM[0], QR_ACCOUNT[0]
    if not plat:
        return None
    sau = APP_HOME / "social-auto-upload"
    best = None
    # sau 各平台二维码落点不一：cookies/{plat}_{account}*qrcode*.png 或运行目录 qrcode.png（视频号实测空白根因）
    patterns = [(sau / "cookies", f"{plat}_{account}*qrcode*.png"),
                (sau / "cookies", "*qrcode*.png"),
                (sau, "qrcode*.png"), (APP_HOME, "qrcode*.png")]
    try:
        for d, pat in patterns:
            for f in d.glob(pat):
                if f.stat().st_mtime >= QR_SINCE[0] and (best is None or f.stat().st_mtime > best.stat().st_mtime):
                    best = f
    except Exception:
        pass
    return best

def say(line):
    with LOCK:
        LOG_LINES.append(line)
        del LOG_LINES[:-500]


def cli_cmd(*args):
    return [sys.executable, str(HERE / "cli.py"), *args]


def spawn(cmd, kind="job"):
    with LOCK:
        old = JOB["proc"]
        if old and old.poll() is None:
            if kind == "login" and JOB["kind"] == "login":
                old.kill()
                say("[换码] 已停旧登录会话，生成新二维码…")
            else:
                say(f"[拒绝] 已有任务在跑（{JOB['kind']}），防重复发布，等它结束")
                return False
    def worker():
        proc = None
        say("$ " + " ".join(cmd))
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", env=env)
            with LOCK:
                JOB["proc"], JOB["kind"] = proc, kind
            for line in proc.stdout:
                say(line.rstrip())
            proc.wait()
            say(f"[结束] exit {proc.returncode}")
        except Exception as e:
            say(f"[出错] {e}")
        finally:
            with LOCK:
                if proc is not None and JOB["proc"] is proc:
                    JOB["proc"], JOB["kind"] = None, None
    threading.Thread(target=worker, daemon=True).start()
    return True


PAGE = """<!doctype html><html lang="zh"><head><meta charset="utf-8">
<title>一键五发 v2.0.4</title><style>
body{font-family:-apple-system,sans-serif;background:#101418;color:#e8edf2;margin:0;padding:24px}
.card{max-width:760px;margin:auto;background:#1a2129;border-radius:16px;padding:24px}
h1{font-size:22px;margin:0 0 4px}.sub{color:#93a3b5;font-size:13px;margin-bottom:16px}
label{display:block;font-size:13px;color:#93a3b5;margin:12px 0 4px}
input,textarea{width:100%;box-sizing:border-box;background:#0d1117;color:#e8edf2;border:1px solid #303a46;border-radius:8px;padding:10px;font-size:15px}
.plats{display:flex;gap:16px;flex-wrap:wrap;margin-top:6px}.plats label{color:#e8edf2;font-size:15px;margin:0}
.btns{display:flex;gap:10px;margin-top:20px;flex-wrap:wrap}
button{border:0;border-radius:10px;padding:12px 18px;font-size:15px;cursor:pointer;background:#2b3644;color:#e8edf2}
button.go{background:#0a84ff;color:#fff;font-weight:700}
pre{background:#0d1117;border:1px solid #303a46;border-radius:10px;padding:14px;height:260px;overflow:auto;white-space:pre-wrap;font-size:13px}
</style></head><body><div class="card">
<h1>一键五发 v2.0.4</h1><div class="sub">登录态只存本机 · 逐个平台发，失败停下</div>
<div id="states" style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px"></div>
<div id="qrbox" style="display:none;text-align:center;margin-bottom:12px">
<div style="color:#ffd60a;font-size:24px;font-weight:800;margin-bottom:8px" id="qrtip">请用对应 App 扫码登录</div>
<img id="qrimg" style="width:260px;height:260px;background:#fff;border-radius:12px;padding:8px"></div>
<form id="f">
<label>视频文件路径（把视频文件拖进终端可看路径，或填完整路径）</label>
<input name="video" placeholder="/Users/你/Movies/成品.mp4">
<label>封面路径（可选）</label><input name="cover" placeholder="/Users/你/Movies/封面.jpg">
<label>标题</label><input name="title" placeholder="标题写这里">
<label>简介</label><textarea name="desc" rows="3"></textarea>
<label>话题（逗号分隔）</label><input name="tags" value="可爱,动画,雾中观,雾龙,雾蛙">
<label>账号名</label><input name="account" value="wuzhongguan">
<label>发布到</label><div class="plats">
__PLATS__
</div>
<div class="btns">
<button type="button" onclick="act('check')">① 检测登录态</button>
<button type="button" onclick="act('dry')">② 预览命令</button>
<button type="button" class="go" onclick="if(confirm('确认一键五发？逐个平台发，失败停下。'))act('go')">③ 一键五发</button>
</div></form>
<label>日志</label><pre id="log">就绪。首次使用先检测登录态，没装 sau 会如实报错。</pre>
<div class="btns"><button type="button" onclick="clearLog()">清除日志</button></div>
</div><script>
async function act(a){
 const fd=new FormData(document.getElementById('f')); fd.set('action',a); fd.set('token','__TOKEN__');
 await fetch('/act',{method:'POST',body:new URLSearchParams(fd)});
}
async function clearLog(){
 const fd=new FormData(); fd.set('action','clearlog'); fd.set('token','__TOKEN__');
 await fetch('/act',{method:'POST',body:new URLSearchParams(fd)});
 document.getElementById('log').textContent='日志已清除。';
}
setInterval(async()=>{const r=await fetch('/log');const t=await r.text();
 const el=document.getElementById('log'); if(el.textContent!==t){el.textContent=t;el.scrollTop=el.scrollHeight;}},800);

const PLAT_CN={douyin:'抖音',kuaishou:'快手',xiaohongshu:'小红书',bilibili:'B站',tencent:'视频号'};
const STATE_UI={valid:['✅有效','#30d158'],invalid:['❌已失效','#ff453a'],unknown:['⚠️检测异常','#ffd60a'],checking:['⏳检测中','#8e8e93'],paused:['⏸稍后检测','#8e8e93']};
let qrPlat=null, qrBorn=0;
async function loginPlat(p){
 qrPlat=p; qrBorn=Date.now(); document.getElementById('qrimg').removeAttribute('src');
 document.getElementById('qrtip').textContent='📱 '+(PLAT_CN[p]||p)+'扫码登录 — 请用'+(PLAT_CN[p]||p)+' App 扫下面二维码（过期自动换新）';
 const fd=new FormData(); fd.set('action','login'); fd.set('platform',p);
 fd.set('account',document.querySelector('[name=account]').value||'wuzhongguan'); fd.set('token','__TOKEN__');
 document.getElementById('qrbox').style.display='block';
 await fetch('/act',{method:'POST',body:new URLSearchParams(fd)});
}
async function pollState(){
 try{const acc=encodeURIComponent(document.querySelector('[name=account]').value||'wuzhongguan');
  const r=await fetch('/status?account='+acc);const d=await r.json();
  document.getElementById('states').innerHTML=Object.entries(d).map(([p,v])=>{
   const [label,color]=STATE_UI[v.state]||STATE_UI.unknown;
   const tail=v.state==='valid'?(v.mtime?' '+v.mtime:''):(v.detail?' · '+v.detail.slice(0,28):'');
   return `<span title="${(v.detail||'').replace(/"/g,'&quot;')}" style="background:#0d1117;border:1px solid ${color};border-radius:999px;padding:6px 12px;font-size:14px">${v.cn} ${label}${tail} <a href="#" onclick="loginPlat('${p}');return false" style="color:#0a84ff">扫码登录</a></span>`;
  }).join('');
  if(qrPlat && Date.now()-qrBorn>60000 && !(d[qrPlat]&&d[qrPlat].ok)){loginPlat(qrPlat);return;}
  const q=await fetch('/qr?t='+Date.now());
  if(q.ok){const b=await q.blob();document.getElementById('qrimg').src=URL.createObjectURL(b);
   document.getElementById('qrbox').style.display='block';}
  else if(q.status===410){document.getElementById('qrtip').textContent='二维码已过期，正在换新的…';}
 }catch(e){}
}
setInterval(pollState,1500); pollState();
</script></body></html>"""


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.startswith("/status"):
            qs = parse_qs(urlparse(self.path).query)
            account = (qs.get("account") or ["wuzhongguan"])[0].strip() or "wuzhongguan"
            self._send(json.dumps(login_states(account), ensure_ascii=False),
                       "application/json; charset=utf-8")
        elif self.path.startswith("/qr"):
            f = newest_qr()
            if f and time.time() - f.stat().st_mtime > QR_TTL:
                self.send_response(410); self.end_headers()
            elif f:
                data = f.read_bytes()
                self.send_response(200); self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(data))); self.end_headers()
                self.wfile.write(data)
            else:
                self.send_response(404); self.end_headers()
        elif self.path == "/log":
            with LOCK:
                body = "\n".join(LOG_LINES) or "就绪。"
            self._send(body, "text/plain; charset=utf-8")
        else:
            plats = "".join(
                f'<label><input type="checkbox" name="platforms" value="{p}" checked> {cn}</label>'
                for p, cn in PLATFORMS)
            self._send(PAGE.replace("__PLATS__", plats).replace("__TOKEN__", TOKEN), "text/html; charset=utf-8")

    def _send(self, body, ctype):
        data = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        form = parse_qs(self.rfile.read(n).decode("utf-8"))
        get = lambda k: (form.get(k) or [""])[0].strip()
        if get("token") != TOKEN:
            say("[拒绝] 令牌不对，非本页面请求")
            self._send("forbidden", "text/plain"); return
        action, account = get("action"), get("account") or "wuzhongguan"
        if action == "clearlog":
            with LOCK:
                LOG_LINES.clear()
                LOG_LINES.append("日志已清除。")
            self._send("ok", "text/plain"); return
        say(f"[收到] action={action} platforms={get(chr(39)+chr(39)) or ','.join(form.get('platforms') or [])}")
        plats = ",".join(form.get("platforms") or [p for p, _ in PLATFORMS])
        if action == "login" and get("platform") in dict(PLATFORMS):
            QR_SINCE[0] = time.time() - 5
            QR_PLATFORM[0], QR_ACCOUNT[0] = get("platform"), account
            say(f"[扫码登录] {dict(PLATFORMS)[get('platform')]} 二维码生成中，显示在本页面上方…")
            spawn(cli_cmd("login", "--platform", get("platform"), "--account", account), kind="login")
        elif action == "check":
            with STATE_LOCK:
                STATE["data"], STATE["updated"], STATE["account"] = {}, 0.0, account
            refresh_states(account, force=True)
        elif action in ("dry", "go"):
            if not get("video") or not get("title"):
                say("[缺内容] 视频路径和标题必填")
            else:
                post = {"file": get("video"), "cover": get("cover") or None,
                        "title": get("title"), "desc": get("desc"),
                        "tags": [t.strip().lstrip("#") for t in
                                 get("tags").replace("，", ",").split(",") if t.strip()],
                        "schedule": None, "ai_declaration": False}
                # AppTranslocation 下 HERE 只读/不存在，文案包写用户目录（2026-12-23 实测崩溃）
                home = Path.home() / "Library/Application Support/WuzhongguanPublish"
                home.mkdir(parents=True, exist_ok=True)
                path = home / "post.current.json"
                path.write_text(json.dumps(post, ensure_ascii=False, indent=2),
                                encoding="utf-8")
                cmd = cli_cmd("publish", str(path), "--account", account,
                              "--platforms", plats)
                if action == "go":
                    cmd.append("--execute")
                spawn(cmd, kind="publish" if action == "go" else "dry")
        self._send("ok", "text/plain")


def main():
    say("一键五发 v2.0.4 网页界面已启动（实时二维码+登录状态）")
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", 18765), H)
    except OSError:
        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    try:
        APP_HOME.mkdir(parents=True, exist_ok=True)
        (APP_HOME / "webui.url").write_text(url, encoding="utf-8")
    except Exception:
        pass
    print(f"一键五发界面: {url}", flush=True)
    if os.environ.get("WZG_NO_BROWSER") != "1":
        webbrowser.open(url)
    srv.serve_forever()


if __name__ == "__main__":
    main()
