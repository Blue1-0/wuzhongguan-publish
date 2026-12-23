# 一键五发 v2（打包版：exe 图形界面 + CLI）

Wen 要求：可安装工具，Windows 打开就是图形界面；同时有 CLI，后续 Muse 一键指挥发布。
现金 ¥0，未真登录、未真发布（等 Wen 扫码）。

## 形态（外部工人肖恩/deepseek 建议+Muse 验收采纳）
- **双 exe**，避开单 exe 的黑窗问题：
  - `一键五发.exe` 图形界面（windowed，双击打开，选视频填标题一键五发）
  - `wuzhongguan-cli.exe` 命令行（console，Muse 调用，`--json` 输出）
- Mac 同理：`一键五发.app` + `wuzhongguan-cli`。未签名首次右键→打开。
- PyInstaller 单文件，实测 Linux 版每个约 12MB。
- **sau+Chromium 不内置**（上百 MB、平台相关、更新频繁）：首次运行 `setup`
  自动装到用户目录（Win `%LOCALAPPDATA%\WuzhongguanPublish`，
  Mac `~/Library/Application Support/WuzhongguanPublish`），免管理员；
  缺 git/uv 给明确下载指引；装完逐平台验 `upload-video --help`，命令变了停下不硬发；
  失败可重试。登录态 cookie 只存本机，不托管、不同步。

## CLI（Muse 一键指挥接口）
```
wuzhongguan-cli setup --json                                  # 首次自动装 sau
wuzhongguan-cli login --platform douyin                       # 扫码登录（逐个平台）
wuzhongguan-cli check --json                                  # 查五平台登录态
wuzhongguan-cli publish post.json --json                      # dry-run 预览
wuzhongguan-cli publish post.json --execute --json            # 真发（逐个，失败停）
wuzhongguan-cli schedule post.json --at "2026-12-24 20:00" --execute --json
wuzhongguan-cli status post.json --json                       # sau/登录态/台账总览
```
退出码：0 成功 / 2 参数或文案包错误 / 3 登录过期或未装 sau / 4 发布失败 / 5 安装失败。
`--json` 时 stdout 只出 JSON，日志走 stderr，agent 可直接解析。
台账防双机重复、话题/标题自动裁剪、AI 生成声明沿用 v1。

## 打包（必须在目标系统打，不能跨系统出 exe）
- Windows：双击 `build-windows.bat`（前提 Python 3.12）→ `dist\一键五发.exe` + `dist\wuzhongguan-cli.exe`
- Mac：`./build-mac.sh` → `dist/一键五发.app` + `dist/wuzhongguan-cli`
- 后续做安装包（Inno Setup/NSIS）与代码签名：卖之前再做，未签名 exe 可能被 SmartScreen 拦，
  点「更多信息→仍要运行」；杀软误报是 PyInstaller 单文件通病，签名可缓解（需付费证书，暂不花）。

## 验收状态（2026-12-23 云端 Linux 实测）
- ✅ CLI 五命令 + status/setup/login dry-run：JSON 输出、退出码、话题裁剪实测通过
- ✅ PyInstaller 6.22.3 用 build.spec 打出双单文件（各 12MB），打包后 CLI
  status/publish dry-run/--version 实跑通过
- ⚠️ 图形界面打包产物未在有屏环境点验（云端无显示器）；源码 app.py 沿用 v1 已验逻辑
- ⚠️ Windows exe / Mac app 需在 Wen 机器各跑一条打包命令后点验（本机云端打不出）
- ⚠️ sau 真装/真登录/真发未做：等 Wen 选机器扫码，逐个平台来

## 工人派发记录
- DoCode/deepseek 长单 120 秒超时、grok 503、free.v36 500、Gemini 404（线路问题，如实记录）
- 肖恩/deepseek 小单成功：双 exe、tkinter 收集、Mac BUNDLE/Gatekeeper、首次安装坑，
  已采纳进 build.spec/setup_sau.py，Muse 验收后落地
