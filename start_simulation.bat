@echo off
cd /d "%~dp0"
title SCADA 模拟版 (Simulator Edition)

set "PY="
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
if not defined PY set "PY=python"

echo ============================================================
echo    工业数据采集与监控系统 —— 模拟版 (Simulator Edition)
echo ============================================================
echo.
echo   地址: http://localhost:5000
echo   账号: admin / admin123
echo   限制: 模拟版不允许添加或连接真实设备
echo   配置: 配置\devices_simulated.yaml
echo   停止: 在本窗口按 Ctrl+C
echo.
"%PY%" run.py --edition simulator
pause
