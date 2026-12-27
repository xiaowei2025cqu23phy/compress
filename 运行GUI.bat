@echo off
setlocal
chcp 65001 >nul
title 视频压缩
pushd "%~dp0" || exit /b 1
set "VC_TEST="
if /i "%~1"=="--smoke-test" set "VC_TEST=--smoke-test"
if defined VC_TEST goto console
for %%P in (pythonw.exe) do set "VC_PYW=%%~$PATH:P"
if not defined VC_PYW goto console
for %%P in ("%VC_PYW%") do set "VC_PY=%%~dpPpython.exe"
"%VC_PY%" -c "import sys, tkinter, vcompress.gui; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if errorlevel 1 goto console
start "" "%VC_PYW%" -m vcompress.gui
if not errorlevel 1 goto done

:console
where python.exe >nul 2>&1
if not errorlevel 1 (
    python.exe -m vcompress.gui %VC_TEST%
    if errorlevel 1 goto failed
    goto done
)
where py.exe >nul 2>&1
if not errorlevel 1 (
    py.exe -3 -m vcompress.gui %VC_TEST%
    if errorlevel 1 goto failed
    goto done
)
echo 未找到 Python。请安装包含 tkinter 的 Python 3.10 或更新版本，并添加到 PATH。
:failed
echo 启动失败。可在终端执行 python -m vcompress.gui 查看详情。
popd
if not defined VC_TEST pause
exit /b 1
:done
popd
endlocal
