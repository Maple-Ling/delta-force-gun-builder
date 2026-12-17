#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
抓取 DFTTK 的第三方市场价（第二价格源）。

两个价格源的区别
----------------
  A. 官方接口 avgPrice    —— 实时，但是「成交均价」（偏低）
  B. DFTTK market-prices  —— 第三方（orzice），接近实际买入价，但为快照

网页版可切换查看两者。

数据来源
--------
  https://dfttk.com/data/v3/economy/market-prices.json

输出
----
  data/price/market.json
    {
      "source": {...},        # 原始来源信息
      "prices": { objectID: price }
    }

用法
----
  python tools/fetch_market_price.py
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
URL = "https://dfttk.com/data/v3/economy/market-prices.json"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"}


def main():
    print("抓取 DFTTK 市场价 ...")
    req = urllib.request.Request(URL, headers=UA)
    with urllib.request.urlopen(req, timeout=120) as r:
        d = json.loads(r.read().decode("utf-8"))

    out = {
        "_note": "第三方市场价（orzice），接近实际买入价，但为快照而非实时",
        "source": d.get("source"),
        "priceVersion": d.get("priceVersion"),
        "currency": d.get("currency"),
        "prices": d.get("prices") or {},
        "availability": d.get("availability") or {},
    }
    p = os.path.join(DATA, "price", "market.json")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)

    n = len(out["prices"])
    print(f"写入 market.json  {os.path.getsize(p)/1024:.1f} KB，{n} 条")
    print(f"数据版本 {out['priceVersion']}")
    print(f"来源 {out['source'].get('kind')}  抓取于 {out['source'].get('fetchedAt')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
