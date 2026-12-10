@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 拾音 · 本地语音指令

set "PY="
py -3 --version >nul 2>&1 && set "PY=py -3"
if not defined PY python --version >nul 2>&1 && set "PY=python"
if not defined PY (
  echo 没有找到 Python。
  echo 请先安装 Python 3.10 以上版本，安装时勾选 "Add python.exe to PATH"，再双击本文件。
  pause
  exit /b 1
)

if not exist "%~dp0.venv\Scripts\pythonw.exe" (
  echo 首次运行：正在创建环境并安装依赖，需要联网，大约 1~3 分钟…
  %%PY%% -m venv "%~dp0.venv"
  if errorlevel 1 (
    echo 创建环境失败，请确认 Python 版本是 3.10 以上。
    pause
    exit /b 1
  )
  "%~dp0.venv\Scripts\python.exe" -m pip install --upgrade pip -q
  "%~dp0.venv\Scripts\pip.exe" install -q -i https://mirrors.huaweicloud.com/repository/pypi/simple sherpa-onnx sounddevice numpy pywebview pyaudiowpatch
  if errorlevel 1 (
    echo 依赖安装失败，请检查网络后重新双击本文件。
    pause
    exit /b 1
  )
  echo 安装完成。
)

start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0src\app.py"
