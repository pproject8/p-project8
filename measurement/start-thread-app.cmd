@echo off
setlocal
cd /d "%~dp0"
where py >nul 2>&1
if errorlevel 1 (
    python src\thread_app.py --serve --port 8767
) else (
    py -3 src\thread_app.py --serve --port 8767
)
pause
