@echo off
chcp 65001 >nul
cd /d %~dp0
echo [*] Activating virtual environment...
if not exist "%~dp0venv\Scripts\activate.bat" (
    echo [!] venv not found. Please create it first.
    pause
    exit /b 1
)
call "%~dp0venv\Scripts\activate.bat"
echo [*] Starting Upbit Golden Hour Scalper...
python main.py
pause
