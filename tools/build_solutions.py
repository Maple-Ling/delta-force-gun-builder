#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
抓取官方玩家改枪方案（含改枪码）。

重要说明
--------
改枪码 **不是** 由配件组合编码生成的，而是服务器为每个方案分配的流水 ID：

  - 实测：配件完全相同、最终属性完全相同、价格完全相同的两个方案，
    拥有两个毫无关系的改枪码（如 6K0GJNS00O7QKM36C04OA / 6JC1HRS04Q2UT8VFCPCE1）
  - 码的前 7 位随创建时间大致递增，后 14 位是批次后缀
  - 759 个方案中，不存在「同码不同配置」或「同配置同码」的规律

因此本库的用途是：
  1. 检索**已有**方案，直接拿它的改枪码用
  2. 为新方案提供参考（属性增量、价位）
  3. **无法**为新组合生成改枪码

用法：
  python tools/build_solutions.py

输出：
  data/solutions/solutions.json
"""
from __future__ import annotations

import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from build_data import call, save, DATA  # noqa: E402

PAGE_LIMIT = 20  # 接口硬上限


def main():
    print("[solutions] 抓取官方改枪方案 ...")
    out = []
    page = 1
    total = None
    while True:
        d = call("dfm/solution.arms.list",
                 {"page": page, "limit": PAGE_LIMIT, "solutionType": "gun"})["data"]["data"]
        batch = d.get("list") or []
        total = d.get("totalCount") or total
        if not batch:
            break
        for s in batch:
            try:
                acc_pairs = json.loads(s.get("accessory") or "[]")
            except Exception:  # noqa: BLE001
                acc_pairs = []
            out.append({
                "id": s.get("id"),
                "name": s.get("name"),
                "code": s.get("solutionCode"),
                "armsID": s.get("armsID"),
                "armsName": (s.get("armsDetail") or {}).get("objectName"),
                "accessories": acc_pairs,
                "price": s.get("price"),
                "costPrice": s.get("costPrice"),
                "properties": s.get("propertiesDetail"),
                "author": s.get("authorNickname"),
                "likes": s.get("likeNum"),
                "applies": s.get("applyNum"),
                "createdAt": s.get("created_at"),
            })
        print(f"    page {page}: {len(batch)} 条 (累计 {len(out)}/{total})")
        if len(out) >= (total or 0):
            break
        page += 1
        time.sleep(0.35)

    # 去重（按 id）
    seen = {}
    for x in out:
        seen[x["id"]] = x
    out = list(seen.values())

    save("solutions/solutions.json", {
        "_source": "df.qq.com 官方工具助手 dfm/solution.arms.list",
        "_updated": time.strftime("%Y-%m-%d %H:%M:%S"),
        "_warning": "改枪码由服务器分配，无法由配件组合生成；本库仅供检索已有方案",
        "count": len(out),
        "list": out,
    })
    print(f"    solutions 完成：{len(out)} 条")


if __name__ == "__main__":
    sys.exit(main())
