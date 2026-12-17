#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
修正槽位候选：把「作为提供方」的配件补进它该在的槽位。

问题
----
DFTTK 的 socketProviders 记录了「配件 -> 解锁哪些槽位」，但没有记录
「这个配件自己该装在哪个槽」。

以汤姆逊的槽4（护木位）为例，有 3 个候选：
  13050000409 基础护木      <- coupling forced 提到
  13050000410 先进枪身系统   <- 只在 providers 里，没进槽4 候选（漏了）
  13050000423 拓展型护木     <- 枪自身提供

漏掉 13050000410 会导致它解锁的槽17/19/20/32/34/35 永远打不开。

修正规则
--------
对每个槽位 S，候选集合并入：
  - coupling 中 forced 到 S 的配件
  - providers 中「提供了 S」的配件（即该配件是 S 的提供方之一）
  - 官方 759 方案中实际装在 S 的配件（C 方案补强）

排除枪自身 ID（它不是配件）。

用法
----
  python tools/fix_slots.py
  python tools/fix_slots.py --check
"""
from __future__ import annotations

import json
import os
import sys
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")


def main():
    check = "--check" in sys.argv
    accs = {x["objectID"]: x for x in json.load(open(os.path.join(DATA, "catalog", "accessories.json"), encoding="utf-8"))}
    prices = json.load(open(os.path.join(DATA, "price", "latest.json"), encoding="utf-8"))["prices"]
    market = (json.load(open(os.path.join(DATA, "price", "market.json"), encoding="utf-8")).get("prices") or {})
    sols = json.load(open(os.path.join(DATA, "_official", "solutions_raw.json"), encoding="utf-8"))

    used = defaultdict(set)
    for s in sols:
        for pc in json.loads(s.get("accessory") or "[]"):
            used[(s["armsID"], str(pc["slotID"]))].add(pc["objectID"])

    idx = json.load(open(os.path.join(DATA, "guns", "index.json"), encoding="utf-8"))

    tot_added = 0
    guns_changed = 0
    for g in idx["guns"]:
        gid = str(g["objectID"])
        fp = os.path.join(DATA, "guns", f"{gid}.json")
        if not os.path.exists(fp):
            continue
        doc = json.load(open(fp, encoding="utf-8"))
        u = doc.get("unlock")
        if not u:
            continue

        providers = u["providers"]
        # 槽位 -> 该槽位的“合法候选”（来自 optionItemIds，而非提供方自身）
        slot_opts = defaultdict(set)
        for pid, sl in providers.items():
            for sid, opts in sl.items():
                slot_opts[sid] |= {int(x) for x in opts}

        added = 0
        for sid, opts in doc["slots"].items():
            have = {o["objectID"] for o in opts["options"]}
            cand = set()
            # forced 到该槽的配件（这些确实应装在目标槽）
            for r in u["forced"]:
                if r["slot"] == sid:
                    cand.add(r["item"])
            # 该槽的合法候选（optionItemIds）
            cand |= {str(x) for x in slot_opts.get(sid, set())}
            # 官方方案实际用过的（实证补强）
            cand |= {str(x) for x in used.get((int(gid), sid), set())}
            cand = {c for c in cand if c != gid}

            for c in cand:
                oid = int(c)
                if oid in have:
                    continue
                ac = accs.get(oid)
                pr = prices.get(c)
                if not ac or pr is None:
                    continue
                e = ac["effects"]
                it = {"objectID": oid, "name": ac["name"], "price": pr}
                mv = market.get(str(oid))
                if mv is not None:
                    it["priceM"] = mv
                for src, dst in (("recoil", "recoil"), ("controlSpeed", "control"),
                                 ("controlStable", "stable"), ("hipShot", "hip"),
                                 ("shotDistancePercent", "rangePct"), ("bombCapacity", "mag")):
                    v = e.get(src, 0)
                    if v:
                        it[dst] = v
                if ac.get("advantages"):
                    it["pro"] = ac["advantages"]
                if ac.get("disadvantages"):
                    it["con"] = ac["disadvantages"]
                opts["options"].append(it)
                have.add(oid)
                added += 1
            opts["options"].sort(key=lambda x: x["objectID"])

        if added:
            guns_changed += 1
            tot_added += added
            if not check:
                with open(fp, "w", encoding="utf-8") as f:
                    json.dump(doc, f, ensure_ascii=False, indent=1)

    print(f"{'检查' if check else '修正'}完成：{guns_changed} 把枪，补充 {tot_added} 个配件条目")
    return 0


if __name__ == "__main__":
    sys.exit(main())
