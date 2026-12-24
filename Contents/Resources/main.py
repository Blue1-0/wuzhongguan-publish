#!/usr/bin/env python3
"""双入口：无参数开图形界面；带子命令走 CLI（供 Muse 一键指挥）。

打包后 Windows 有两个 exe（工人建议，避开 console 黑窗问题）：
  一键发布.exe      图形界面（windowed，双击打开）
  wuzhongguan-cli.exe 命令行（console，agent 调用，--json 输出）
两者共用本入口代码，靠打包 spec 的 console 开关区分；
源码运行时: python main.py            -> GUI
            python main.py publish …  -> CLI
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
CLI_COMMANDS = {"setup", "oneclick", "go", "auto", "login", "check", "publish",
                "schedule", "status", "webui", "-h", "--help", "--version"}


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "webui":
        sys.argv.pop(1)  # "webui" 显式打开界面，与无参数等价
    elif len(sys.argv) > 1 and sys.argv[1] in CLI_COMMANDS:
        import cli
        return cli.main()
    import webui
    webui.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
