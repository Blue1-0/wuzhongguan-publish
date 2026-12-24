@echo off
cd /d %~dp0
where python >nul 2>nul || (echo Python not found. Install Python 3.12 from python.org, check Add to PATH. & pause & exit /b 1)
python app.py
pause
