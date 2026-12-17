#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
提取配件与枪械的「底层参数」修正，写入 deep 字段。

背景
----
显示属性（后坐力/操控/稳定/腰射）用官方接口 effects 求和即可，已验证 100% 准确。
但以下参数官方接口**不给数值**，只有文字（如"连射速度"），必须从 DFTTK 提取：

  射速      GRateOfFire / FireInterval / FireCD
  枪口初速  GBullet_Velocity / GRange_OnlySpeed
  垂直后坐  GRecoil_V / GGunkickV
  水平后坐  GRecoil_H / GGunkickH
  开火稳定  GGunkickSpring / GGunkickRandom
  后坐恢复  GRecoil_VShake / GRecoil_HShake
  换弹      GReload_Time / ChangeClipTime / ChangeClipTimewhenEmpty
  射程      ShotDistance
  移速      GMovement_ADSSpeed
  弹匣      GMagCapacity

数据源
------
  data/combat/library_sol.json
    parts[<配件ID>].effects[].data.operations      底层修正
    parts[<配件ID>].effects[].weaponIds            该 effect 适用哪些枪
    weapons[<枪ID>]                                30 个底层参数基准值

输出（写回 data/guns/<objectID>.json）
------
  slots.<槽位>.options[].deep  = {参数: {modifier, value}}
  并新增 data/guns/deep_base.json 记录每把枪的底层基准值

用法
----
  python tools/build_deep.py
  python tools/build_deep.py --check
"""
from __future__ import annotations

import json
import os
import sys
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")

# 关注的底层参数 -> 中文名
DEEP_KEYS = {
    "GRateOfFire": "射速",
    "FireInterval": "射击间隔",
    "FireCD": "射击冷却",
    "GBullet_Velocity": "枪口初速",
    "GRange_OnlySpeed": "初速(独立)",
    "GRecoil_V": "垂直后坐",
    "GRecoil_H": "水平后坐",
    "GRecoil_V_singleorburst": "垂直后坐(单/点射)",
    "GRecoil_H_singleorburst": "水平后坐(单/点射)",
    "GGunkickV": "枪口上跳V",
    "GGunkickH": "枪口上跳H",
    "GGunkickSpring": "开火回弹稳定",
    "GGunkickRandom": "开火随机抖动",
    "GRecoil_VShake": "垂直视野抖动",
    "GRecoil_HShake": "水平视野抖动",
    "GReload_Time": "换弹时间",
    "ChangeClipTime": "换弹时间(弹匣)",
    "ChangeClipTimewhenEmpty": "空仓换弹时间",
    "ShotDistance": "有效射程",
    "GMovement_ADSSpeed": "开镜移速",
    "GMagCapacity": "弹匣容量",
    "GSpread_ADS": "开镜散布",
}

# 武器基准值字段 -> 中文名
BASE_KEYS = {
    "capacity": "弹匣容量", "carried": "备弹", "shotDistance": "有效射程",
    "ads": "开镜时间", "adsOff": "收镜时间",
    "reload": "换弹", "emptyReload": "空仓换弹",
    "equip": "切枪", "holster": "收枪", "sprintToFire": "冲刺转开火",
    "walk": "行走速度", "sprint": "冲刺速度", "adsMove": "开镜移速",
    "silent": "静步速度",
    "hipSpread": "腰射散布", "hipMaxSpread": "腰射最大散布",
    "adsSpread": "开镜散布", "adsMaxSpread": "开镜最大散布",
    "breath": "呼吸幅度", "holdBreath": "屏息时长", "breathRecovery": "呼吸恢复",
    "hitSway": "受击摇摆", "hitCamera": "受击镜头", "moveSway": "移动摇摆",
    "autoVertical": "垂直后坐", "autoHorizontal": "水平后坐",
    "singleVertical": "单发垂直后坐", "singleHorizontal": "单发水平后坐",
    "randomKick": "随机上跳", "springKick": "回弹上跳",
}


def load(p, default=None):
    fp = os.path.join(DATA, p)
    if not os.path.exists(fp):
        return default
    with open(fp, encoding="utf-8") as f:
        return json.load(f)


def main():
    check = "--check" in sys.argv
    lib = load("combat/library_sol.json")
    if not lib:
        print("! 缺少 data/combat/library_sol.json")
        return 1

    parts = lib["parts"]
    weapons = lib["weapons"]

    if check:
        print(f"library_sol: {len(parts)} 配件, {len(weapons)} 枪")
        n = sum(1 for p in parts.values() for e in p["effects"]
                for o in e["data"]["operations"] if o["target"] in DEEP_KEYS and o.get("value"))
        print(f"底层修正条目: {n}")
        return 0

    # ---- 1. 枪械底层基准值 ----
    base = {}
    for gid, w in weapons.items():
        base[gid] = {BASE_KEYS.get(k, k): v for k, v in w.items()}
    os.makedirs(os.path.join(DATA, "guns"), exist_ok=True)
    with open(os.path.join(DATA, "guns", "deep_base.json"), "w", encoding="utf-8") as f:
        json.dump({
            "_note": "每把枪的底层参数基准值（未装任何配件）",
            "_keys": BASE_KEYS,
            "weapons": base,
        }, f, ensure_ascii=False, indent=1)
    print(f"写入 deep_base.json（{len(base)} 把枪）")

    # ---- 2. 配件底层修正（按枪索引）----
    # part_deep[配件ID][枪ID] = {参数: {modifier: value}}
    part_deep = defaultdict(lambda: defaultdict(lambda: defaultdict(dict)))
    for pid, p in parts.items():
        for ef in p["effects"]:
            ops = [o for o in ef["data"]["operations"]
                   if o["target"] in DEEP_KEYS and o.get("value")]
            if not ops:
                continue
            for gid in ef["weaponIds"]:
                for o in ops:
                    part_deep[pid][gid][DEEP_KEYS[o["target"]]][o["modifier"]] = o["value"]

    # ---- 3. 写回 data/guns/*.json 的 deep 字段 ----
    idx_p = os.path.join(DATA, "guns", "index.json")
    if not os.path.exists(idx_p):
        print("! 请先运行 build_guns2.py")
        return 1
    idx = json.load(open(idx_p, encoding="utf-8"))

    n_guns = n_parts = 0
    for g in idx["guns"]:
        gid = str(g["objectID"])
        fp = os.path.join(DATA, "guns", f"{gid}.json")
        if not os.path.exists(fp):
            continue
        doc = json.load(open(fp, encoding="utf-8"))
        cnt = 0
        for sid, s in doc.get("slots", {}).items():
            for o in s["options"]:
                d = part_deep.get(str(o["objectID"]), {}).get(gid)
                if d:
                    o["deep"] = {k: dict(v) for k, v in d.items()}
                    cnt += 1
        doc["_deepBase"] = base.get(gid)
        with open(fp, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=1)
        n_guns += 1
        n_parts += cnt

    print(f"更新 {n_guns} 把枪，带底层修正的配件条目 {n_parts} 条")
    return 0


if __name__ == "__main__":
    sys.exit(main())
