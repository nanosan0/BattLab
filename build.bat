@echo off
rem Build BattLab: dist\BattLab.exe (GUI) + dist\battlab-cli.exe (CLI)
rem Requirements: Python 3.9+ on PATH.
setlocal
chcp 65001 >nul
cd /d "%~dp0"

echo [1/4] Installing build dependencies (pyinstaller, pillow) ...
python -m pip install --disable-pip-version-check -q pyinstaller pillow PyQt6 pywin32
if errorlevel 1 goto :fail

echo [2/4] Generating application icon ...
python tools\make_icon.py
if errorlevel 1 goto :fail

echo [3/4] Packaging GUI (BattLab.exe) ...
python -m PyInstaller --noconfirm --clean battlab-gui.spec
if errorlevel 1 goto :fail

echo [4/4] Packaging CLI (battlab-cli.exe) ...
python -m PyInstaller --noconfirm --clean battlab-cli.spec
if errorlevel 1 goto :fail

echo.
echo Done: dist\BattLab.exe (GUI) and dist\battlab-cli.exe (CLI)
exit /b 0

:fail
echo.
echo Build failed.
exit /b 1
