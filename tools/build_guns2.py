#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
构建最终适配表（全 68 把枪）。

数据来源与优先级
----------------
1. DFTTK build 的 assembly.socketProviders
   给出「配件 -> 解锁哪些槽位」，用闭包展开得到条件槽位。
   已用 759 个官方方案验证：闭包模型 100% 正确。

2. 官方 dfm/solution.arms.list 的 accessoryDetail
   给出每把枪的「权威槽位全集」（对同一把枪的所有方案固定不变）。
   官方方案里实际装配过的配件 = 确凿合法的配置。

3. 官方 dfm/object.list 的配件属性与价格。

C 方案（本脚本）
----------------
  - 主体：DFTTK 闭包展开，得到每把枪的槽位与候选配件
  - 补强：官方 759 方案里实际出现过的 (枪, 槽位, 配件) 三元组，
          若 DFTTK 缺失则补入（这些是真实合法的）
  - 槽位全集：以官方 accessoryDetail 为准，标记哪些槽位 DFTTK 未覆盖
  - 槽位名：DFTTK sockets.json

输出
----
  data/guns/<objectID>.json    每把枪自包含（枪价 + 属性 + 各槽位候选配件）
  data/guns/index.json         索引
  data/fitment/coverage.json   数据覆盖报告（哪些槽位是补强来的）

用法
----
  python tools/build_guns2.py           # 全部
  python tools/build_guns2.py 18010000013
"""
from __future__ import annotations

import json
import os
import sys
from collections import Counter, defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")

EFF = {
    "recoil": "recoil",
    "controlSpeed": "control",
    "controlStable": "stable",
    "hipShot": "hip",
    "shotDistancePercent": "rangePct",
    "bombCapacity": "mag",
}


def load(p, default=None):
    fp = os.path.join(DATA, p)
    if not os.path.exists(fp):
        return default
    with open(fp, encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------------- 闭包
def expand_closure(chosen, gun_id, sp, coupling):
    """给定已选配件，反复施加 forced/default 规则直到稳定。

    返回 active 提供方集合（含枪自身）。
    """
    active = {str(x) for x in chosen} | {str(gun_id)}
    for _ in range(30):
        changed = False
        for cv in coupling.values():
            for r in cv.get("rules", []):
                cond = r.get("condition") or {}
                pol = r.get("mountPolicy")
                if pol not in ("default", "forced"):
                    continue
                t = cond.get("type")
                if t == "always":
                    met = True
                elif t == "anyMounted":
                    met = any(str(x) in active for x in (cond.get("itemIds") or []))
                else:
                    met = False
                if met:
                    mid = str(r["mountedItemId"])
                    if mid not in active:
                        active.add(mid)
                        changed = True
        if not changed:
            break
    return active


def slots_from_active(active, sp):
    """active 中的提供方 -> {槽位: 候选配件集合}"""
    out = defaultdict(set)
    for pid in active:
        pv = sp.get(pid)
        if not pv:
            continue
        for s in pv.get("sockets", []):
            out[str(s["socketId"])] |= {str(x) for x in s.get("optionItemIds") or []}
    return out


# ---------------------------------------------------------------- 主流程
def main():
    only = sys.argv[1] if len(sys.argv) > 1 else None

    guns = load("catalog/guns.json")
    accs = {x["objectID"]: x for x in load("catalog/accessories.json")}
    slots_cn = load("catalog/slots.json")
    price_doc = load("price/latest.json")
    prices = price_doc["prices"]
    # 第二价格源：第三方市场价（接近实际买入价，但为快照）
    mkt_doc = load("price/market.json") or {}
    market = mkt_doc.get("prices") or {}
    market_ver = mkt_doc.get("priceVersion")
    fit1 = load("fitment/fitment.json")["weapons"]

    # 官方方案：槽位全集 + 实际装配记录
    allsol = load("_official/solutions_raw.json") or []
    if not allsol:
        print("! 缺少 data/_official/solutions_raw.json（官方方案原始数据）")
        return 1

    official_slots = defaultdict(set)
    official_used = defaultdict(set)      # (gun, slot) -> {objectID}
    for s in allsol:
        gid = s["armsID"]
        for a in s.get("accessoryDetail") or []:
            official_slots[gid].add(str(a["slotID"]))
        for pc in json.loads(s.get("accessory") or "[]"):
            official_used[(gid, str(pc["slotID"]))].add(pc["objectID"])

    # 槽位 -> 常见配件类别（用于补强时校验）
    slot_cat = defaultdict(Counter)
    for (gid, sid), oids in official_used.items():
        for o in oids:
            a = accs.get(o)
            if a:
                slot_cat[sid][a["category"]] += 1

    outdir = os.path.join(DATA, "guns")
    os.makedirs(outdir, exist_ok=True)

    index = []
    coverage = {}
    n_strengthen = 0

    for gun in guns:
        gid = gun["objectID"]
        if only and str(gid) != str(only):
            continue
        bp = os.path.join(DATA, "build", f"{gid}.json")
        if not os.path.exists(bp):
            continue
        with open(bp, encoding="utf-8") as f:
            build = json.load(f)
        sp = build["assembly"]["socketProviders"]
        coupling = build["assembly"]["coupling"]
        extra_occ = build["assembly"].get("extraOccupancy") or {}

        # ---- 1. 闭包：以「官方方案里每个方案」为样本，收集所有可达槽位 ----
        # 用该枪所有官方方案 + 一个"全默认"基线
        samples = []
        for s in allsol:
            if s["armsID"] == gid:
                samples.append([pc["objectID"] for pc in json.loads(s.get("accessory") or "[]")])
        if not samples:
            samples = [[]]

        slot_opts = defaultdict(set)
        for chosen in samples:
            act = expand_closure(chosen, gid, sp, coupling)
            for sid, opts in slots_from_active(act, sp).items():
                slot_opts[sid] |= opts

        # ---- 2. 官方权威槽位全集 ----
        off_slots = official_slots.get(gid) or set()

        # ---- 3. C 方案补强：官方实际用过的 (槽, 配件) ----
        strengthened = {}
        for sid in off_slots:
            used = official_used.get((gid, sid)) or set()
            cur = slot_opts.get(sid) or set()
            add = {str(o) for o in used} - cur
            # 只补玩家可选（有价格）的配件
            add = {o for o in add if int(o) in accs and prices.get(o) is not None}
            if add:
                slot_opts.setdefault(sid, set())
                slot_opts[sid] |= add
                strengthened[sid] = sorted(add)
                n_strengthen += len(add)

        # ---- 4. 组装输出 ----
        slot_out = {}
        internal = set()
        for sid, opts in slot_opts.items():
            items = []
            for o in sorted(opts, key=lambda x: int(x)):
                oid = int(o)
                ac = accs.get(oid)
                pr = prices.get(o)
                if not ac or pr is None:
                    internal.add(o)
                    continue
                e = ac["effects"]
                it = {"objectID": oid, "name": ac["name"], "price": pr}
                mv = market.get(str(oid))
                if mv is not None:
                    it["priceM"] = mv
                for src, dst in EFF.items():
                    v = e.get(src, 0)
                    if v:
                        it[dst] = v
                if ac.get("advantages"):
                    it["pro"] = ac["advantages"]
                if ac.get("disadvantages"):
                    it["con"] = ac["disadvantages"]
                items.append(it)
            if items:
                slot_out[sid] = {
                    "name": slots_cn.get(sid, f"槽{sid}"),
                    "options": items,
                }

        missing = sorted(off_slots - set(slot_out), key=int)
        extra = sorted(set(slot_out) - off_slots, key=int)

        doc = {
            "objectID": gid,
            "name": gun["name"],
            "category": gun["category"],
            "price": prices.get(str(gid)),
            "priceM": market.get(str(gid)),
            "attrs": gun["attrs"],
            "priceDate": price_doc["date"],
            "priceMarketVersion": market_ver,
            "slots": slot_out,
            "extraOccupancy": {
                k: v for k, v in extra_occ.items()
                if k in {str(o["objectID"]) for s in slot_out.values() for o in s["options"]}
            },
            "_meta": {
                "source": "dfttk build + 官方方案补强",
                "officialSlotCount": len(off_slots),
                "dfttkSlotCount": len(slot_out),
                "strengthened": strengthened,
                "officialSlotsMissingData": missing,
                "extraSlotsBeyondOfficial": extra,
            },
        }
        with open(os.path.join(outdir, f"{gid}.json"), "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=1)

        n_opt = sum(len(v["options"]) for v in slot_out.values())
        index.append({
            "objectID": gid, "name": gun["name"], "category": gun["category"],
            "price": prices.get(str(gid)),
            "priceM": market.get(str(gid)),
            "slotCount": len(slot_out), "optionCount": n_opt,
        })
        coverage[gid] = {
            "name": gun["name"],
            "officialSlots": len(off_slots),
            "dfttkSlots": len(slot_out),
            "strengthened": len(strengthened),
            "missing": missing,
        }

    with open(os.path.join(outdir, "index.json"), "w", encoding="utf-8") as f:
        json.dump({"_updated": price_doc["_updated"], "guns": index},
                  f, ensure_ascii=False, indent=1)

    os.makedirs(os.path.join(DATA, "fitment"), exist_ok=True)
    with open(os.path.join(DATA, "fitment", "coverage.json"), "w", encoding="utf-8") as f:
        json.dump({
            "_note": "officialSlots=官方权威槽位数; dfttkSlots=本文件槽位数; "
                     "strengthened=用官方方案补强的槽位数; missing=仍无配件数据的槽位",
            "weapons": coverage,
        }, f, ensure_ascii=False, indent=1)

    print(f"生成 {len(index)} 把枪，补强配件条目 {n_strengthen} 条")
    n_missing = sum(len(v["missing"]) for v in coverage.values())
    print(f"仍缺数据的槽位: {n_missing} 个")
    return 0


if __name__ == "__main__":
    sys.exit(main())
