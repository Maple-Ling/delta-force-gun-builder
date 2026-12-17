#!/bin/sh
# ============================================================
#  三角洲改枪 · 本地服务启动脚本（Linux / NAS 用）
#
#   用法：
#     ./启动服务.sh              # 启动（默认端口 33333）
#     ./启动服务.sh 9000         # 指定端口
#     ./启动服务.sh stop         # 停止
#     ./启动服务.sh status       # 查看状态
#
#   日志：serve.log（项目根目录）
#   PID ：serve.pid
# ============================================================
DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR" || exit 1

PORT=33333
ACTION="start"
case "$1" in
  stop|status) ACTION="$1" ;;
  "")          ;;
  *)           PORT="$1" ;;
esac
[ -n "$2" ] && ACTION="$2"

LOG="$DIR/serve.log"
PIDFILE="$DIR/serve.pid"

# 找 python3
PY="$(command -v python3 || command -v python)"
if [ -z "$PY" ]; then
  echo "✗ 找不到 python3，请先安装 Python 3.8+" >&2
  exit 1
fi

running() {
  [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null
}

case "$ACTION" in
  stop)
    if running; then
      kill "$(cat "$PIDFILE")" 2>/dev/null
      sleep 1
      running && kill -9 "$(cat "$PIDFILE")" 2>/dev/null
      rm -f "$PIDFILE"
      echo "✓ 已停止"
    else
      rm -f "$PIDFILE"
      echo "（未在运行）"
    fi
    ;;
  status)
    if running; then
      echo "✓ 运行中  PID=$(cat "$PIDFILE")  端口=$PORT  日志=$LOG"
      echo "   网页版 http://$(hostname -I 2>/dev/null | awk '{print $1}'):$PORT/"
      echo "   管理页 http://$(hostname -I 2>/dev/null | awk '{print $1}'):$PORT/admin"
    else
      echo "✗ 未运行"
    fi
    ;;
  start)
    if running; then
      echo "（已在运行 PID=$(cat "$PIDFILE")）"
      exit 0
    fi
    nohup "$PY" tools/serve.py --port "$PORT" --no-open >> "$LOG" 2>&1 &
    echo $! > "$PIDFILE"
    sleep 1
    if running; then
      IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
      echo "✓ 已启动  PID=$(cat "$PIDFILE")"
      echo "   网页版 http://${IP:-<NAS_IP>}:$PORT/"
      echo "   管理页 http://${IP:-<NAS_IP>}:$PORT/admin"
      echo "   日志   $LOG"
    else
      echo "✗ 启动失败，请看 $LOG" >&2
      tail -20 "$LOG" 2>/dev/null
      exit 1
    fi
    ;;
  *)
    echo "用法: $0 [端口] | stop | status" >&2
    exit 2
    ;;
esac
