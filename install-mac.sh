#!/bin/bash
# Mac 本地发布中枢安装（Wen 2026-12-22 已批准，发布完首发后落地）
# 只装工具+验命令，不登录、不发布。登录扫码是 Wen 的一步，装完单独做。
set -euo pipefail

DEST="${1:-$HOME/wuzhongguan-publish}"
mkdir -p "$DEST" && cd "$DEST"

command -v git >/dev/null || { echo "缺 git，先装 Xcode Command Line Tools: xcode-select --install"; exit 1; }
command -v uv  >/dev/null || { echo "缺 uv，安装: curl -LsSf https://astral.sh/uv/install.sh | sh"; exit 1; }

if [ ! -d social-auto-upload ]; then
  git clone --depth 1 https://github.com/dreammis/social-auto-upload.git
fi
cd social-auto-upload

# Python 锁定 3.10-3.12（项目 pyproject 要求）
uv venv --python 3.12 .venv
source .venv/bin/activate
uv pip install -e .
patchright install chromium
[ -f conf.py ] || cp conf.example.py conf.py

echo "== 验收 sau 命令 =="
sau --help >/dev/null && echo "sau 主命令 OK"
for p in douyin kuaishou xiaohongshu bilibili tencent; do
  if sau "$p" upload-video --help >/dev/null 2>&1; then
    echo "$p upload-video OK"
  else
    echo "$p upload-video 命令不存在或参数变了，停下核对 docs/CLI.md，不要硬发"
  fi
done
echo "装完。下一步（Wen 扫码，一次一个平台）:"
echo "  sau douyin login --account wuzhongguan && sau douyin check --account wuzhongguan"
echo "  其余平台同理：kuaishou / xiaohongshu / bilibili / tencent"
echo "登录态 cookie 只存本机 cookies/，不外传、不进 Git。"
