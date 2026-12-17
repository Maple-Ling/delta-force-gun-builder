#!/bin/sh
# 三角洲改枪服务守护脚本：未运行时自动拉起
DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR" || exit 1
if [ -f serve.pid ] && kill -0 "$(cat serve.pid)" 2>/dev/null; then
  exit 0
fi
./nas.sh >> serve.log 2>&1
