@echo off
chcp 65001 >nul
title 视频压缩工具
cd /d "%~dp0"

where python >nul 2>&1
if %errorlevel% neq 0 (
    echo ❌ 未找到 Python！请先安装：https://www.python.org/downloads/
    echo    安装时务必勾选 "Add Python to PATH"
    pause
    exit /b 1
)

where ffmpeg >nul 2>&1
if %errorlevel% neq 0 (
    echo ⚠ 未检测到 ffmpeg。程序仍会启动，但压缩前需要安装：
    echo    winget install ffmpeg
    echo    或将 ffmpeg 所在目录写入环境变量 FFMPEG_PATH
    echo.
)

echo 🎬 正在启动视频压缩工具...
start "视频压缩工具" python "%~dp0compress_gui.py"
