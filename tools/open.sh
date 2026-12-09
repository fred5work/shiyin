#!/bin/bash
# 用户点击才会执行：服务在跑就直接开浏览器，没跑就起一个（只起一次，不弹自带窗口）
cd "$(dirname "$0")/.." || exit 1
code=$(curl -s --noproxy '*' -o /dev/null -w '%{http_code}' http://127.0.0.1:53388/ 2>/dev/null)
if [ "$code" = "200" ]; then
  open http://127.0.0.1:53388/
else
  export SHIYIN_OPEN_UI=1
  nohup bash tools/run.sh >/dev/null 2>&1 &
fi
