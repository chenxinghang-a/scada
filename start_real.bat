@echo off
cd /d "%~dp0"
title SCADA 真实版 (Real Edition)

set "PY="
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
if not defined PY set "PY=python"

echo ============================================================
echo    工业数据采集与监控系统 —— 真实版 (Real Edition)
echo ============================================================
echo.
echo   地址: http://localhost:5001
echo   安全: 首次登录必须修改初始密码
echo   配置: 配置\devices_real.yaml
echo   停止: 在本窗口按 Ctrl+C
echo.
"%PY%" run.py --edition real
pause
