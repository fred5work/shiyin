#!/bin/bash
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
  echo "首次运行：正在创建环境并安装依赖…"
  python3 -m venv .venv
  ./.venv/bin/pip install -q sherpa-onnx sounddevice numpy pywebview
fi
exec ./.venv/bin/python src/app.py
