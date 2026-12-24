@echo off
setlocal
cd /d %~dp0
where python >nul 2>nul || (echo  Python 3.12 https://www.python.org/downloads/ & pause & exit /b 1)
python -m venv .build-venv
call .build-venv\Scripts\activate.bat
python -m pip install --upgrade pip
python -m pip install pyinstaller
pyinstaller --noconfirm build.spec
echo.
echo : dist\.exe+ dist\wuzhongguan-cli.exe
echo : dist\wuzhongguan-cli.exe setup --json
pause
