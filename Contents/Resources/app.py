#!/usr/bin/env python3
"""一键发布 v2 图形界面（tkinter，零依赖，Mac/Windows 双击启动）。

选视频、填标题文案话题、勾平台 → 先 dry-run 看命令 → 一键发布。
也可一键检测五平台登录态是否过期。
"""
import json
import subprocess
import sys
import threading
from pathlib import Path
from tkinter import (BOTH, END, BooleanVar, Button, Checkbutton, Entry, Frame,
                     Label, StringVar, Text, Tk, filedialog, messagebox)

HERE = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent


def cli_cmd(*args):
    """源码运行走 cli.py；打包 exe 时 sys.executable 就是工具本身。"""
    if getattr(sys, "frozen", False):
        return [sys.executable, *args]
    return [sys.executable, str(HERE / "cli.py"), *args]
PLATFORMS = [("douyin", "抖音"), ("kuaishou", "快手"), ("xiaohongshu", "小红书"),
             ("bilibili", "B站"), ("tencent", "视频号")]


class App:
    def __init__(self, root: Tk):
        root.title("一键发布 v2 · 登录态只存本机")
        root.geometry("720x640")
        self.video = StringVar()
        self.cover = StringVar()
        self.title = StringVar()
        self.tags = StringVar(value="搞钱,创业,副业,AI,雾中观")
        self.account = StringVar(value="wuzhongguan")
        self.checks = {p: BooleanVar(value=True) for p, _ in PLATFORMS}

        def row(label, var, browse=None):
            f = Frame(root); f.pack(fill=BOTH, padx=12, pady=4)
            Label(f, text=label, width=10, anchor="w").pack(side="left")
            Entry(f, textvariable=var).pack(side="left", fill=BOTH, expand=True)
            if browse:
                Button(f, text="选择…", command=browse).pack(side="left", padx=4)

        row("视频文件", self.video, lambda: self._pick(self.video,
            [("视频", "*.mp4 *.mov *.mkv")]))
        row("封面(可选)", self.cover, lambda: self._pick(self.cover,
            [("图片", "*.jpg *.png")]))
        row("标题", self.title)
        row("话题(逗号分隔)", self.tags)
        row("账号名", self.account)

        f = Frame(root); f.pack(fill=BOTH, padx=12, pady=4)
        Label(f, text="简介", width=10, anchor="w").pack(side="left")
        self.desc = Text(f, height=3)
        self.desc.pack(side="left", fill=BOTH, expand=True)

        f = Frame(root); f.pack(padx=12, pady=6, anchor="w")
        Label(f, text="发布到:").pack(side="left")
        for p, cn in PLATFORMS:
            Checkbutton(f, text=cn, variable=self.checks[p]).pack(side="left")

        f = Frame(root); f.pack(padx=12, pady=6)
        Button(f, text="① 检测登录态", command=self.check_login).pack(side="left", padx=4)
        Button(f, text="② 预览命令(dry-run)", command=lambda: self.run(False)).pack(side="left", padx=4)
        Button(f, text="③ 一键发布", command=self.confirm_publish).pack(side="left", padx=4)

        self.log = Text(root, height=18)
        self.log.pack(fill=BOTH, expand=True, padx=12, pady=8)
        self.say("就绪。首次使用点「检测登录态」前先在命令行跑 setup 自动装 sau，再逐平台扫码登录。")

    def _pick(self, var, types):
        path = filedialog.askopenfilename(filetypes=types)
        if path:
            var.set(path)

    def say(self, text):
        self.log.insert(END, text + "\n")
        self.log.see(END)

    def platforms(self):
        return [p for p, _ in PLATFORMS if self.checks[p].get()]

    def write_post(self) -> Path:
        if not self.video.get() or not self.title.get():
            raise ValueError("视频和标题必填")
        post = {
            "file": self.video.get(),
            "cover": self.cover.get() or None,
            "title": self.title.get().strip(),
            "desc": self.desc.get("1.0", END).strip(),
            "tags": [t.strip().lstrip("#") for t in
                     self.tags.get().replace("，", ",").split(",") if t.strip()],
            "schedule": None,
            "ai_declaration": False,
        }
        path = HERE / "post.current.json"
        path.write_text(json.dumps(post, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    def spawn(self, cmd):
        def worker():
            self.say("$ " + " ".join(cmd))
            import os
            env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True,
                                    encoding="utf-8", errors="replace", env=env)
            for line in proc.stdout:
                self.say(line.rstrip())
            proc.wait()
            self.say(f"[结束] exit {proc.returncode}")
        threading.Thread(target=worker, daemon=True).start()

    def check_login(self):
        self.spawn(cli_cmd("check", "--account", self.account.get(),
                           "--platforms", ",".join(self.platforms())))

    def run(self, execute: bool):
        try:
            post = self.write_post()
        except ValueError as e:
            messagebox.showwarning("缺内容", str(e)); return
        cmd = cli_cmd("publish", str(post), "--account", self.account.get(),
                      "--platforms", ",".join(self.platforms()))
        if execute:
            cmd.append("--execute")
        self.spawn(cmd)

    def confirm_publish(self):
        names = "、".join(cn for p, cn in PLATFORMS if self.checks[p].get())
        if messagebox.askyesno("确认发布", f"将发布到: {names}\n逐个平台发，失败停下。继续?"):
            self.run(True)


if __name__ == "__main__":
    root = Tk()
    App(root)
    root.mainloop()
