#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
补齐槽位：用 build 的 socketProviders 补全所有应存在的槽位。

问题
----
fix_slots.py 只补「官方方案里用过」的槽位，导致部分枪缺失槽41/50
（例如 M700 缺槽41，因为官方方案恰好没用过）。
结果是：选基座后主瞄具列表为空。

修正
----
扫描 build 的 socketProviders，凡是有配件能提供的槽位，都补进枪文件。
候选配件从「所有枪的配件库」中按 objectID 取属性与价格。

用法
----
  python tools/fix_slots2.py
  python tools/fix_slots2.py --check
"""
from __future__ import annotations

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")

EFF = (("recoil", "recoil"), ("controlSpeed", "control"),
       ("controlStable", "stable"), ("hipShot", "hip"),
       ("shotDistancePercent", "rangePct"), ("bombCapacity", "mag"))


def load(p, default=None):
    fp = os.path.join(DATA, p)
    if not os.path.exists(fp):
        return default
    with open(fp, encoding="utf-8") as f:
        return json.load(f)


def main():
    check = "--check" in sys.argv
    idx = load("guns/index.json")
    accs = {x["objectID"]: x for x in load("catalog/accessories.json")}
    prices = load("price/latest.json")["prices"]
    market = (load("price/market.json") or {}).get("prices") or {}
    slots_cn = load("catalog/slots.json")

    total_added = 0
    guns_changed = 0
    for g in idx["guns"]:
        gid = str(g["objectID"])
        fp = os.path.join(DATA, "guns", f"{gid}.json")
        bp = os.path.join(DATA, "build", f"{gid}.json")
        if not os.path.exists(fp) or not os.path.exists(bp):
            continue
        doc = load(f"guns/{gid}.json")
        build = load(f"build/{gid}.json")
        sp = build["assembly"]["socketProviders"]

        # 所有能提供的槽位 -> 候选配件集合
        want = {}
        for pid, pv in sp.items():
            if pid == gid:
                continue
            for s in pv.get("sockets", []):
                sid = str(s["socketId"])
                want.setdefault(sid, set())
                want[sid] |= {int(x) for x in s.get("optionItemIds") or []}

        added = 0
        for sid, cand in want.items():
            if sid not in doc["slots"]:
                doc["slots"][sid] = {
                    "name": slots_cn.get(sid, f"槽{sid}"),
                    "options": [],
                }
            have = {o["objectID"] for o in doc["slots"][sid]["options"]}
            for oid in sorted(cand):
                if oid in have:
                    continue
                ac = accs.get(oid)
                pr = prices.get(str(oid))
                if not ac or pr is None:
                    continue
                e = ac["effects"]
                it = {"objectID": oid, "name": ac["name"], "price": pr}
                mv = market.get(str(oid))
                if mv is not None:
                    it["priceM"] = mv
                for src, dst in EFF:
                    v = e.get(src, 0)
                    if v:
                        it[dst] = v
                if ac.get("advantages"):
                    it["pro"] = ac["advantages"]
                if ac.get("disadvantages"):
                    it["con"] = ac["disadvantages"]
                doc["slots"][sid]["options"].append(it)
                have.add(oid)
                added += 1
            doc["slots"][sid]["options"].sort(key=lambda x: x["objectID"])

        if added:
            guns_changed += 1
            total_added += added
            if not check:
                with open(fp, "w", encoding="utf-8") as f:
                    json.dump(doc, f, ensure_ascii=False, indent=1)

    print(f"{'检查' if check else '补齐'}：{guns_changed} 把枪，新增 {total_added} 个配件条目")
    return 0


if __name__ == "__main__":
    sys.exit(main())
