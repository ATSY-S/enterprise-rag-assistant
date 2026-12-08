@echo off
REM ===========================================================================
REM  把本机 8000 端口临时暴露到公网（Cloudflare Quick Tunnel）
REM  用法：先确保 8000 在跑（python main.py server），再双击本文件。
REM  控制台会打印 https://xxx.trycloudflare.com，关掉窗口链接即失效。
REM ===========================================================================
setlocal
cd /d "%~dp0.."

if not exist "tools\cloudflared.exe" (
  echo [error] tools\cloudflared.exe not found.
  echo Download: https://github.com/cloudflare/cloudflared/releases/latest
  pause
  exit /b 1
)

echo Checking local service ...
curl -s -o nul -w "local /api/health -> %%{http_code}\n" --max-time 5 http://127.0.0.1:8000/api/health
if errorlevel 1 goto :no_service

echo.
echo Starting tunnel (Ctrl+C to stop) ...
echo.
tools\cloudflared.exe tunnel --url http://127.0.0.1:8000 --no-autoupdate --protocol http2
goto :eof

:no_service
echo [error] http://127.0.0.1:8000 is not responding.
echo Start the server first:  .venv\Scripts\python.exe main.py server
pause
