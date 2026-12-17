#!/usr/bin/env bash
# 一键刷新数据：moligod 价格 + DFTTK 数值，然后重建页面。
#
# 用法：
#   bash tools/update_moligod.sh          # 价格 + 数值 + 重建
#   bash tools/update_moligod.sh --price  # 只刷价格（快，约 20 秒）
set -e
cd "$(dirname "$0")/.."

if [ "$1" = "--price" ]; then
  echo "== 1/3 抓取 moligod 交易行价格 =="
  node tools/fetch_moligod.mjs --price
  echo "== 2/3 填充 latest.json =="
  python3 tools/build_data.py price
  echo "== 3/3 重建页面 =="
  python3 tools/build_html.py
else
  echo "== 1/6 抓取 moligod 价格 =="
  node tools/fetch_moligod.mjs --price
  echo "== 2/6 填充 latest.json =="
  python3 tools/build_data.py price
  echo "== 3/6 抓取 DFTTK 全量（强制）=="
  python3 tools/fetch_dfttk.py --force
  echo "== 4/6 构建 data/guns =="
  python3 tools/build_guns3.py
  echo "== 5/6 记录版本改动 =="
  python3 tools/build_changelog.py
  echo "== 6/6 重建页面 =="
  python3 tools/build_html.py
fi
echo
echo "完成。页面：web/index.html"
