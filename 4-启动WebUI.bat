@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist "bot.env" (
    echo [错误] 未找到 bot.env，请先运行 1-初始化配置.bat
    pause
    exit /b 1
)
set WEBUI_PORT=8766
echo 启动本地 WebUI：http://127.0.0.1:%WEBUI_PORT%/
python -m webui.server --host 127.0.0.1 --port %WEBUI_PORT%
pause
