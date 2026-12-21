@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist "bot.env" (
    echo [错误] 未找到 bot.env，请先运行 1-初始化配置.bat
    pause
    exit /b 1
)
python bot_runner.py start
pause
