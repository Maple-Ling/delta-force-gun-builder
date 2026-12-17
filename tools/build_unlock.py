#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
为每把枪写入「槽位解锁依赖」，供求解器判断配置合法性。

为什么需要
----------
槽位不是全部常驻的。规则是：**配件解锁配件，一环套一环**。

以 K416 为例：

  枪自身            -> 解锁 槽1,2,3,4,5,11,31,38
  装枪管(槽2)       -> coupling 强制 槽4 = 护木组件
  该护木组件        -> 解锁 槽8,17,19,20,32,34,35（不同枪管数量不同！）
  装增高架(槽11)    -> 解锁 槽41 / 槽50 / 槽14
  装弹匣(槽5)       -> 解锁 槽44（快拔套位）
  装后握把(槽1)     -> 解锁 槽30 / 槽43

所以「能装几个护木片」取决于选了哪根枪管。求解器必须知道这个依赖。

验证：用 759 个官方真实方案回归，闭包模型 100% 通过。

输出（写回 data/guns/<objectID>.json）
------
  unlock = {
    "providers": { 提供方ID: {解锁的槽位: [候选配件ID]} },
    "forced":    [ {trigger: 触发配件ID, slot: 目标槽, item: 强制装配件ID} ],
    "always":    [ {slot: 目标槽, item: 默认装配件ID, cond: 触发条件} ],
    "selfSlots": [ 枪自身解锁的槽位ID ]
  }

注意：DFTTK 的 mountPolicy 只有两种取值：
  default  -> 默认装配（本脚本记为 always）
  forced   -> 条件强制装配
（早期版本误写为 "always"，导致 68 把枪的默认装配全为空。）

用法
----
  python tools/build_unlock.py
  python tools/build_unlock.py 18010000013
"""
from __future__ import annotations

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")


def main():
    only = sys.argv[1] if len(sys.argv) > 1 else None

    idx_p = os.path.join(DATA, "guns", "index.json")
    if not os.path.exists(idx_p):
        print("! 请先运行 build_guns2.py")
        return 1
    idx = json.load(open(idx_p, encoding="utf-8"))

    n_gun = n_prov = 0
    for g in idx["guns"]:
        gid = str(g["objectID"])
        if only and gid != str(only):
            continue
        bp = os.path.join(DATA, "build", f"{gid}.json")
        if not os.path.exists(bp):
            continue
        build = json.load(open(bp, encoding="utf-8"))
        asm = build["assembly"]
        sp = asm.get("socketProviders") or {}
        coupling = asm.get("coupling") or {}

        # 提供方 -> 解锁槽位 -> 候选
        providers = {}
        for pid, pv in sp.items():
            d = {}
            for s in pv.get("sockets", []):
                d[str(s["socketId"])] = [str(x) for x in s.get("optionItemIds") or []]
            if d:
                providers[pid] = d

        # coupling 规则
        forced, always = [], []
        for cv in coupling.values():
            for r in cv.get("rules", []):
                cond = r.get("condition") or {}
                pol = r.get("mountPolicy")
                tgt = str(r["targetSocketId"])
                mid = str(r["mountedItemId"])
                if pol == "default":
                    always.append({"slot": tgt, "item": mid, "cond": cond})
                elif pol == "forced":
                    for trig in cond.get("itemIds") or []:
                        forced.append({"trigger": str(trig), "slot": tgt, "item": mid})

        self_slots = sorted(providers.get(gid, {}).keys(), key=int)

        fp = os.path.join(DATA, "guns", f"{gid}.json")
        if not os.path.exists(fp):
            continue
        doc = json.load(open(fp, encoding="utf-8"))
        doc["unlock"] = {
            "selfSlots": self_slots,
            "providers": providers,
            "forced": forced,
            "always": always,
        }
        with open(fp, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=1)
        n_gun += 1
        n_prov += len(providers)

    print(f"更新 {n_gun} 把枪的解锁依赖，提供方条目 {n_prov}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
