@echo off
chcp 65001 >nul
where python >nul 2>nul
if errorlevel 1 (
  echo Python not found. Please install Python 3.9+ and add it to PATH.
  exit /b 1
)
python "%~dp0main.py" %*
