@echo off
rem ============================================================
rem  Enterprise RAG Assistant  -  本地一键启动
rem
rem  两件事跟旧版不一样：
rem    1. 路径用 %~dp0（脚本所在目录），不再写死 D:\web课程\...
rem        ——换个机器、换个盘符就能直接跑
rem    2. 优先用项目内 .venv，没有才退回系统 python
rem
rem  默认起「后端 + 前端 dev」两个窗口，这是开发形态（改代码热更新）。
rem  想验线上形态（单端口、后端托管 dist）：先 npm run build，
rem  然后只起后端，访问 http://localhost:8000 即可。
rem ============================================================
chcp 65001 >nul

set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"

if exist "%ROOT%\.venv\Scripts\python.exe" (
    set "PYTHON=%ROOT%\.venv\Scripts\python.exe"
) else (
    set "PYTHON=python"
)

echo ============================================
echo  项目目录: %ROOT%
echo  Python  : %PYTHON%
echo ============================================

echo [1/2] 后端 http://localhost:8000
rem 注意：这层 cmd /k 里已经在双引号内，%PYTHON% 不能再套引号，
rem 否则 cmd 会在第二个引号处截断命令。项目路径含空格时请改用手动启动。
start "RAG-Backend" /D "%ROOT%" cmd /k "set NLTK_DISABLE_IMPORT_SECURITY=1 && %PYTHON% main.py server"

if not exist "%ROOT%\frontend\node_modules" (
    echo [WARN] frontend\node_modules 不存在，先 npm install
    start "RAG-Frontend-install" /D "%ROOT%\frontend" cmd /k "npm install && npm run dev"
) else (
    echo [2/2] 前端 http://localhost:5173
    start "RAG-Frontend" /D "%ROOT%\frontend" cmd /k "npm run dev"
)

echo.
echo  ============================================
echo   前端(开发形态): http://localhost:5173
echo   后端 + API 文档: http://localhost:8000/docs
echo   单端口形态    : 先 cd frontend 后 npm run build，
echo                   再只访问 http://localhost:8000
echo  ============================================
echo.
echo  关掉弹出的窗口即可停止服务。
pause
