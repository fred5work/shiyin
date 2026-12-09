#!/bin/bash
# 调试启动入口：应用退出后结束，不自动重启。
cd "$(dirname "$0")/.." || exit 1
export SHIYIN_HEADLESS=1
exec ./.venv/bin/python src/app.py >> launch.log 2>&1
