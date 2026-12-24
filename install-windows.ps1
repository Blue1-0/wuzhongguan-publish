# 一键五发 v1 · Windows 安装（PowerShell）
# 只装工具+验命令，不登录、不发布。登录扫码单独做，一次一个平台。
# 用法: 右键「使用 PowerShell 运行」，或 powershell -ExecutionPolicy Bypass -File install-windows.ps1
$ErrorActionPreference = "Stop"
$Dest = if ($args[0]) { $args[0] } else { "$HOME\wuzhongguan-publish" }
New-Item -ItemType Directory -Force -Path $Dest | Out-Null
Set-Location $Dest

if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    Write-Host "缺 git，先装: https://git-scm.com/download/win"; exit 1 }
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "缺 uv，安装: powershell -c `"irm https://astral.sh/uv/install.ps1 | iex`""; exit 1 }

if (-not (Test-Path "social-auto-upload")) {
    git clone --depth 1 https://github.com/dreammis/social-auto-upload.git
}
Set-Location social-auto-upload

# Python 锁定 3.12（项目要求 3.10-3.12）
uv venv --python 3.12 .venv
& .\.venv\Scripts\Activate.ps1
uv pip install -e .
# 国内镜像装 Chromium（失败可去掉镜像变量重试）
$env:PLAYWRIGHT_DOWNLOAD_HOST = "https://npmmirror.com/mirrors/playwright"
patchright install chromium
if (-not (Test-Path "conf.py")) { Copy-Item conf.example.py conf.py }

Write-Host "== 验收 sau 命令 =="
sau --help | Out-Null; if ($?) { Write-Host "sau 主命令 OK" }
foreach ($p in @("douyin","kuaishou","xiaohongshu","bilibili","tencent")) {
    sau $p upload-video --help | Out-Null
    if ($?) { Write-Host "$p upload-video OK" }
    else { Write-Host "$p upload-video 命令不存在或参数变了，停下核对 docs/CLI.md，不要硬发" }
}
Write-Host "装完。下一步（扫码登录，一次一个平台）:"
Write-Host "  sau douyin login --account wuzhongguan; sau douyin check --account wuzhongguan"
Write-Host "  其余平台同理: kuaishou / xiaohongshu / bilibili / tencent"
Write-Host "登录态 cookie 只存本机 cookies\，不外传、不进 Git、不同步到另一台。"
