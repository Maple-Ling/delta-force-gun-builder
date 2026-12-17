#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""仅更新价格数据（官方均价 + 第三方市场价），不重建属性。

用法：
  python tools/update_price.py           # 抓取并写入 data/price/
  python tools/update_price.py --dry     # 只报告，不写文件
"""
from __future__ import annotations

import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import build_data as bd  # noqa: E402


def fetch_official(dry: bool) -> dict:
    guns = bd.load("catalog/guns.json")
    accs = bd.load("catalog/accessories.json")
    ammo = bd.load("catalog/ammo.json")
    if not guns:
        raise SystemExit("缺少 data/catalog/guns.json，请先运行 build_data.py catalog")
    ids = [x["objectID"] for x in (guns + accs + ammo)]
    print(f"[官方价] 待查 {len(ids)} 件")
    data_map = {}
    for i in range(0, len(ids), bd.PRICE_BATCH):
        chunk = ids[i:i + bd.PRICE_BATCH]
        try:
            inner = bd.call("dfm/object.price.latest", {"objectID": chunk})["data"]
        except Exception as e:  # noqa: BLE001
            print(f"    ! 批次 {i//bd.PRICE_BATCH} 失败: {e}")
            continue
        if inner.get("code") != 0:
            print(f"    ! 批次 {i//bd.PRICE_BATCH}: {inner.get('msg')}")
            continue
        payload = inner.get("data")
        if isinstance(payload, dict):
            data_map.update(payload.get("dataMap") or {})
        print(f"    ... {min(i+bd.PRICE_BATCH, len(ids))}/{len(ids)}")
        time.sleep(0.25)
    if not data_map:
        raise SystemExit("官方价一条都没抓到，放弃写入")
    today = time.strftime("%Y-%m-%d")
    return {
        "_updated": time.strftime("%Y-%m-%d %H:%M:%S"),
        "date": today,
        "prices": {str(k): v.get("avgPrice") for k, v in data_map.items()},
    }


def fetch_market(dry: bool) -> dict:
    url = "https://dfttk.com/data/v3/economy/market-prices.json"
    print(f"[市场价] {url}")
    req = bd.urllib.request.Request(url, headers=bd.DFTTK_UA)
    with bd.urllib.request.urlopen(req, timeout=120) as r:
        d = json.loads(r.read().decode("utf-8"))
    n = len(d.get("prices") or {})
    print(f"    版本 {d.get('priceVersion','?')[:19]} / {n} 条")
    if n < 100:
        raise SystemExit("市场价条数异常，放弃写入")
    return d


def main():
    dry = "--dry" in sys.argv
    old_m = bd.load("price/market.json") or {}
    old_l = bd.load("price/latest.json") or {}
    print(f"现状：官方价 {old_l.get('date','—')} / 市场价 {(old_m.get('priceVersion') or '—')[:10]}")
    print()

    latest = fetch_official(dry)
    market = fetch_market(dry)

    print()
    print(f"新数据：官方价 {latest['date']} ({len(latest['prices'])} 条) / "
          f"市场价 {market['priceVersion'][:10]} ({len(market['prices'])} 条)")
    if dry:
        print("\n--dry：未写入")
        return 0

    bd.save("price/latest.json", latest)
    bd.save("price/market.json", market)

    hist = bd.load("price/history.json") or {"snapshots": {}}
    hist.setdefault("snapshots", {})[latest["date"]] = latest["prices"]
    hist["_updated"] = latest["_updated"]
    bd.save("price/history.json", hist)

    print(f"\n✓ 已写入 data/price/（历史 {len(hist['snapshots'])} 天）")
    print("  下一步：python tools/build_html.py  重新生成网页")
    return 0


if __name__ == "__main__":
    sys.exit(main())
