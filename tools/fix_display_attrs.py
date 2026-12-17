#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""补齐「官方接口缺失」的配件显示属性（从 DFTTK build 的 DisplayAttrValues 提取）

背景
----
官方接口 `dfm/object.list` 对部分配件没有给全显示属性，例如：
    共振人体工程握把    官方 effects 只有 controlSpeed=-1，缺 recoil（实际 +9）
    密令斜角握把        缺 recoil（实际 +9）
    PEQ-2 等镭射        缺 hipShot / controlSpeed（实际 腰射+12 / 操控+12）

而 DFTTK build 的 `effectsByItemId[<配件ID>].sol` 里有完整的
`DisplayAttrValues.N`（**同一 target 的多条 Addend 需要累加**）：

    DisplayAttrValues.3 -> 后坐力控制 (recoil)
    DisplayAttrValues.4 -> 腰际射击精度 (hip)
    DisplayAttrValues.5 -> 操控速度 (control)
    DisplayAttrValues.6 -> 据枪稳定性 (stable)

策略
----
**官方有值的保持不动，官方缺失（None）的才用 DFTTK 补** ——
因为个别配件两边数值口径不同（如 CT增强型后托 官方 r=10 / DFTTK r=2），
官方值更接近游戏面板。

用法
----
  python tools/fix_display_attrs.py          # 应用
  python tools/fix_display_attrs.py --check  # 只看有多少处需要补
"""
from __future__ import annotations

import collections
import glob
import io
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")

# DisplayAttrValues.N -> data/guns 里的字段名
ATTR_MAP = {"3": "recoil", "4": "hip", "5": "control", "6": "stable"}


def build_dfttk_table() -> dict:
    """配件ID -> Counter({字段: 累加值})
       ★ 同一配件会出现在多把枪的 build 里，只取第一份（否则会重复累加）。"""
    table, seen = {}, set()
    for f in glob.glob(os.path.join(DATA, "build", "*.json")):
        try:
            d = json.load(io.open(f, encoding="utf-8"))
        except Exception:
            continue
        for oid_s, mode in (d.get("effectsByItemId") or {}).items():
            try:
                oid = int(oid_s)
            except (TypeError, ValueError):
                continue
            if oid in seen:
                continue
            seen.add(oid)
            acc = collections.Counter()
            for e in ((mode or {}).get("sol") or []):
                if not isinstance(e, dict):
                    continue
                t = e.get("target") or ""
                if not t.startswith("DisplayAttrValues."):
                    continue
                key = ATTR_MAP.get(t.split(".")[1])
                if key and e.get("modifier") == "Addend":
                    acc[key] += (e.get("value") or 0)
            if acc:
                table[oid] = acc
    return table


def main():
    check = "--check" in sys.argv
    table = build_dfttk_table()
    fixed = collections.Counter()
    touches = 0
    for f in glob.glob(os.path.join(DATA, "guns", "*.json")):
        try:
            doc = json.load(io.open(f, encoding="utf-8"))
        except Exception:
            continue
        changed = False
        for sid, sv in (doc.get("slots") or {}).items():
            for o in sv.get("options", []):
                dv = table.get(o.get("objectID"))
                if not dv:
                    continue
                for k in ("recoil", "hip", "control", "stable"):
                    if o.get(k) is None and dv.get(k):
                        if not check:
                            o[k] = dv[k]
                        fixed[k] += 1
                        changed = True
        if changed:
            touches += 1
            if not check:
                with io.open(f, "w", encoding="utf-8", newline="\n") as fh:
                    json.dump(doc, fh, ensure_ascii=False, indent=1)
    total = sum(fixed.values())
    print("%s：%d 处（涉及 %d 个枪文件）" % ("需要补" if check else "已补", total, touches))
    for k, v in fixed.most_common():
        print("    %-8s %d 处" % (k, v))
    return 0


if __name__ == "__main__":
    sys.exit(main())
