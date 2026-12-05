@echo off
chcp 65001 >nul
title 3D感知 期刊会议实时投稿监控器
cd /d "%~dp0"

echo ============================================================
echo   3D感知 期刊与顶会实时监控看板 (http://127.0.0.1:8765)
echo ============================================================

:: Check if already running on port 8765
powershell -NoProfile -Command "try { $c = New-Object System.Net.Sockets.TcpClient('127.0.0.1', 8765); $c.Close(); exit 0 } catch { exit 1 }"
if %errorlevel%==0 (
    echo [提示] 监控器已在后台运行，正在直接打开浏览器...
    start "" "http://127.0.0.1:8765"
    exit /b 0
)

echo [启动] 正在启动本地实时监控服务并打开看板...
start "" /b cmd /c "timeout /t 2 /nobreak >nul & start "" http://127.0.0.1:8765"
python "%~dp0monitor_server.py"
pause
