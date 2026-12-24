#!/bin/bash
# 一键五发 v2 · Mac 打包（在 Wen 的 Mac 上跑，出 dist/一键五发.app + dist/wuzhongguan-cli）
set -e
cd "$(dirname "$0")"
command -v python3 >/dev/null || { echo "缺 python3，先装 https://www.python.org/downloads/"; exit 1; }
python3 -m venv .build-venv
source .build-venv/bin/activate
python -m pip install --upgrade pip pyinstaller
pyinstaller --noconfirm build.spec
echo "打包完成: dist/一键五发.app + dist/wuzhongguan-cli"
echo "未签名 app 首次打开: 右键→打开（Gatekeeper 拦截时）"
echo "首次使用先跑: ./dist/wuzhongguan-cli setup --json"
