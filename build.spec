# PyInstaller spec：一键五发 v2（Windows exe 双入口 / Mac app / Linux 验证）
# 用法: pyinstaller --noconfirm build.spec   （在目标系统上打包，不能跨系统打 exe）
import sys
from PyInstaller.utils.hooks import collect_data_files

datas = [("post.example.json", ".")]
try:
    datas += collect_data_files("tkinter")
except Exception:
    pass

common = dict(pathex=["."], binaries=[], datas=datas,
              hiddenimports=["publish", "setup_sau", "cli", "app"],
              hookspath=[], runtime_hooks=[], excludes=[],
              noarchive=False)

# GUI 版：Windows windowed 无黑窗；Mac 打 .app
a_gui = Analysis(["main.py"], **common)
pyz_gui = PYZ(a_gui.pure)
exe_gui = EXE(pyz_gui, a_gui.scripts, a_gui.binaries, a_gui.datas, [],
              name="一键五发", debug=False, strip=False, upx=False,
              console=False, disable_windowed_traceback=False,
              target_arch=None, codesign_identity=None, entitlements_file=None)
if sys.platform == "darwin":
    app_bundle = BUNDLE(exe_gui, name="一键五发.app", icon=None,
                        bundle_identifier="com.wuzhongguan.publish",
                        info_plist={"CFBundleName": "一键五发",
                                    "CFBundleShortVersionString": "2.0.0",
                                    "NSHighResolutionCapable": True,
                                    "LSMinimumSystemVersion": "11.0"})

# CLI 版：console，agent 调用看 --json 输出
a_cli = Analysis(["main.py"], **common)
pyz_cli = PYZ(a_cli.pure)
exe_cli = EXE(pyz_cli, a_cli.scripts, a_cli.binaries, a_cli.datas, [],
              name="wuzhongguan-cli", debug=False, strip=False, upx=False,
              console=True, disable_windowed_traceback=False,
              target_arch=None, codesign_identity=None, entitlements_file=None)
