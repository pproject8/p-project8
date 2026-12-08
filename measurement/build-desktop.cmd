@echo off
setlocal
cd /d "%~dp0"
py -3 -m venv .desktop-build-env
if errorlevel 1 exit /b 1
.desktop-build-env\Scripts\python.exe -m pip install pyinstaller==6.22.3
if errorlevel 1 exit /b 1
.desktop-build-env\Scripts\python.exe -m PyInstaller --onefile --windowed --name ThreadGuide --distpath dist --workpath .desktop-build --specpath .desktop-build src\thread_desktop.py
