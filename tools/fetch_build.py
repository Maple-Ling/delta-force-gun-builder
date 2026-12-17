#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
从 DFTTK 抓取每把枪的完整 build 数据（含深度属性）。

为什么要这个
------------
之前只提取了 assembly（槽位适配表），丢掉了关键信息：

  1. socketProviders 是「配件 -> 解锁哪些槽位」的映射，不是全局并集。
     不同枪管解锁的槽位不同（例：K416 的 13050000210 不解锁槽32），
     这直接决定能装几个护木片。取并集会算出非法方案。

  2. effectsByItemId 是游戏内部真实修改规则，含 Addend / Mult_A / Mult_C，
     能还原「配件 -> 最终属性」的精确计算（含垂直/水平后坐等底层参数）。

  3. handling / combat 含弹道、后坐曲线、散布等深层数据。

输出
----
  data/build/<objectID>.json     每把枪的完整 build（原始结构，压缩存储）
  data/build/_manifest.json      抓取清单与版本

用法
----
  python tools/fetch_build.py             # 全量 68 把
  python tools/fetch_build.py 18010000013 # 指定枪
  python tools/fetch_build.py --check     # 只检查本地已有情况
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
BASE = "https://dfttk.com/data/v3"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"}


def get(url, timeout=120):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def slim(d):
    """只保留改枪计算需要的部分，丢弃渲染/显示用的大块数据。"""
    keep = {}
    for k in ("schemaVersion", "weaponId", "weapon", "parts",
              "effectsByItemId", "attributeRules", "curves",
              "combat", "handling", "assembly", "tunes"):
        if k in d:
            keep[k] = d[k]
    return keep


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    check = "--check" in sys.argv

    outdir = os.path.join(DATA, "build")
    os.makedirs(outdir, exist_ok=True)

    if check:
        man = os.path.join(outdir, "_manifest.json")
        if os.path.exists(man):
            m = json.load(open(man, encoding="utf-8"))
            print(f"本地已有 {m.get('count')} 把，版本 {m.get('version')}")
            print(f"抓取时间 {m.get('updated')}")
        else:
            print("本地还没有 build 数据")
        return 0

    print("[1/3] 读取 manifest ...")
    man = get(f"{BASE}/manifest.json")
    packs = man["weaponPacks"]
    ver = man.get("version")
    print(f"      枪械 {len(packs)} 把，version={ver}")

    print("[2/3] 抓取 build ...")
    targets = args if args else list(packs.keys())
    done, fail = [], []
    total_bytes = 0
    for i, wid in enumerate(targets, 1):
        if wid not in packs:
            print(f"      ! {wid} 不在 manifest 中")
            fail.append(wid)
            continue
        p = os.path.join(outdir, f"{wid}.json")
        if os.path.exists(p) and os.path.getsize(p) > 10000:
            done.append(wid)
            continue
        try:
            d = get(f"{BASE}/{packs[wid]['build']}")
            s = slim(d)
            raw = json.dumps(s, ensure_ascii=False, separators=(",", ":"))
            with open(p, "w", encoding="utf-8") as f:
                f.write(raw)
            total_bytes += len(raw)
            done.append(wid)
            print(f"      [{i:>2}/{len(targets)}] {wid}  {len(raw)/1024:8.1f} KB")
        except Exception as e:  # noqa: BLE001
            print(f"      ! {wid} 失败: {e}")
            fail.append(wid)
        time.sleep(0.15)

    print("[3/3] 写入 manifest ...")
    with open(os.path.join(outdir, "_manifest.json"), "w", encoding="utf-8") as f:
        json.dump({
            "source": f"{BASE}/packs/build/weapons",
            "version": ver,
            "updated": time.strftime("%Y-%m-%d %H:%M:%S"),
            "count": len(done),
            "failed": fail,
            "weapons": done,
        }, f, ensure_ascii=False, indent=1)

    print(f"完成：成功 {len(done)}，失败 {len(fail)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
