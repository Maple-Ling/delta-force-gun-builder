#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回归 759 个官方方案，验证数据层正确性。

修正点：槽位合法性用 data/guns/<id>.json 的 slots 候选表判断，
        并用闭包（配件解锁配件）展开可用槽位。
"""
import json
import os
import sys
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
D = os.path.join(ROOT, "data")


def closure(chosen, gid, unlock):
    """反复施加 forced / always 规则，直到稳定。返回 active 配件集合。"""
    active = {str(x) for x in chosen} | {gid}
    for _ in range(30):
        changed = False
        for r in unlock.get("always", []):
            if r["item"] not in active:
                active.add(r["item"]); changed = True
        for r in unlock.get("forced", []):
            if r["trigger"] in active and r["item"] not in active:
                active.add(r["item"]); changed = True
        if not changed:
            break
    return active


def main():
    idx = json.load(open(os.path.join(D, "guns", "index.json"), encoding="utf-8"))
    accs = {x["objectID"]: x for x in json.load(open(os.path.join(D, "catalog", "accessories.json"), encoding="utf-8"))}
    sols = json.load(open(os.path.join(D, "_official", "solutions_raw.json"), encoding="utf-8"))

    cache = {}
    ok_slot = bad_slot = 0
    ok_attr = bad_attr = 0
    attr_detail = defaultdict(lambda: [0, 0])
    slot_fails = []
    attr_fails = []

    for s in sols:
        gid = str(s["armsID"])
        if gid not in cache:
            fp = os.path.join(D, "guns", f"{gid}.json")
            cache[gid] = json.load(open(fp, encoding="utf-8")) if os.path.exists(fp) else None
        doc = cache[gid]
        if not doc:
            continue

        raw = json.loads(s.get("accessory") or "[]")

        # ---- 槽位合法性：闭包后，该配件是否在「当前开放槽位」的候选里 ----
        # 开放槽位 = 枪自身槽位 ∪ 已装配件提供的槽位
        unlock = doc.get("unlock") or {}
        chosen = [pc["objectID"] for pc in raw]
        active = closure(chosen, gid, unlock)

        # 槽位候选：来自 slots（含 fix_slots 补强）+ providers
        slot_opts = defaultdict(set)
        for sid, sv in doc.get("slots", {}).items():
            slot_opts[sid] |= {o["objectID"] for o in sv["options"]}
        for pid in active:
            for sid, opts in (unlock.get("providers", {}).get(pid) or {}).items():
                slot_opts[sid] |= {int(x) for x in opts}
        for r in unlock.get("forced", []):
            if r["trigger"] in active:
                slot_opts[r["slot"]].add(int(r["item"]))
        for r in unlock.get("always", []):
            slot_opts[r["slot"]].add(int(r["item"]))

        bad = []
        for pc in raw:
            sid = str(pc["slotID"])
            if pc["objectID"] not in slot_opts.get(sid, set()):
                bad.append((sid, pc["objectID"]))
        if bad:
            bad_slot += 1
            if len(slot_fails) < 10:
                slot_fails.append((s["name"], gid, bad))
        else:
            ok_slot += 1

        # ---- 属性准确性：官方 effects 求和 vs 官方 change ----
        tot = defaultdict(int)
        for pc in raw:
            a = accs.get(pc["objectID"])
            if not a:
                continue
            for k, v in a["effects"].items():
                tot[k] += v
        ch = (s.get("propertiesDetail") or {}).get("change") or {}
        m = {"recoil": "recoil", "control": "controlSpeed",
             "stable": "controlStable", "hipShot": "hipShot"}
        good = True
        for ck, ek in m.items():
            if ch.get(ck, 0) == tot.get(ek, 0):
                attr_detail[ck][0] += 1
            else:
                attr_detail[ck][1] += 1
                good = False
        if good:
            ok_attr += 1
        else:
            bad_attr += 1
            if len(attr_fails) < 10:
                diff = {ck: (ch.get(ck, 0), tot.get(ek, 0)) for ck, ek in m.items()
                        if ch.get(ck, 0) != tot.get(ek, 0)}
                attr_fails.append((s["name"], gid, diff))

    print("=" * 72)
    print(f"方案总数 {len(sols)}")
    print(f"槽位合法性 {ok_slot}/{ok_slot+bad_slot} = {ok_slot/(ok_slot+bad_slot)*100:.2f}%")
    print(f"属性准确性 {ok_attr}/{ok_attr+bad_attr} = {ok_attr/(ok_attr+bad_attr)*100:.2f}%")
    print()
    print("分属性 (官方值, 我算值 不一致数):")
    for k, (a, b) in attr_detail.items():
        print(f"  {k:10s} {a}/{a+b} = {a/(a+b)*100:.2f}%")
    if slot_fails:
        print("\n槽位失败样例:")
        for nm, gid, bad in slot_fails:
            print(f"  {nm[:22]:<24} {gid} {bad}")
    if attr_fails:
        print("\n属性失败样例 (官方, 我算):")
        for nm, gid, d in attr_fails:
            print(f"  {nm[:22]:<24} {gid} {d}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
