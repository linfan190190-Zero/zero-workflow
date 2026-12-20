@echo off
setlocal
title Zero Dex
chcp 65001 >nul
set "PYTHONUTF8=1"
if not exist "%~dp0cli\open_panel.py" (
    echo 请先把整个 Zero Workflow 压缩包解压到文件夹，再运行 start-panel.cmd。
    pause
    exit /b 1
)
py -3 -c "import sys;sys.exit(sys.version_info < (3,10))" >nul 2>&1
if not errorlevel 1 (
    py -3 -B "%~dp0cli\open_panel.py" %*
) else (
    python -c "import sys;sys.exit(sys.version_info < (3,10))" >nul 2>&1
    if errorlevel 1 (
        echo 未找到 Python 3.10 或更高版本，请检查 Python 安装。
        pause
        exit /b 1
    )
    python -B "%~dp0cli\open_panel.py" %*
)
if errorlevel 1 (
    echo 启动失败，请保留这个窗口查看上方提示。
    pause
    exit /b 1
)
endlocal
