#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
提取配件的「精校（tune）」信息，写入 data/guns/*.json 的配件 tune 字段。

精校是什么
----------
部分配件（枪管/后握把/前握把/枪托/瞄具）支持在游戏里微调参数，
如枪管的「长度」「配重」、后握把的「厚度」「配重」。

重要：精校只影响**底层参数**（垂直/水平后坐、开火稳定、开镜时间等），
      **不影响显示属性**（后坐力控制/操控/稳定/腰射）。
      实测：影响 DisplayAttrValues 的精校条目 = 0。

输出格式（每个配件的 tune 字段）
------------------------------
  "tune": {
    "配重": {"min": -50, "max": 50, "step": 5, "default": 0,
             "affects": ["垂直后坐", "水平后坐", "呼吸稳定"]},
    "厚度": {...}
  }

用法
----
  python tools/build_tune.py
  python tools/build_tune.py --check
"""
from __future__ import annotations

import json
import os
import re
import sys
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")

# 底层参数 -> 中文名
TARGET_CN = {
    "GRecoil_V": "垂直后坐", "GRecoil_H": "水平后坐",
    "GRecoil_VShake": "垂直抖动", "GRecoil_HShake": "水平抖动",
    "GGunkickSpring": "开火回弹", "GGunkickRandom": "开火抖动",
    "GAiming_ADSTime": "开镜时间", "GMovement_ADSSpeed": "开镜移速",
    "GBullet_Velocity": "枪口初速", "GBreathScale": "呼吸稳定",
    "AimMoveGunSway": "移动摇摆", "ScopeCameraTuneDistance": "镜内视野距离",
    "ScopeZoomTuneRate": "缩放倍率",
}
# 精校维度 -> 中文名（从 labels.mainLocId 提取，这里是兜底）
DIM_CN = {
    "length": "长度", "weight": "配重", "thickness": "厚度",
    "position": "安装位置", "cheekRestPosition": "托腮板位置",
    "stockPadPosition": "托垫位置", "eyeRelief": "瞳距", "zoom": "缩放倍率",
}


def load(p, default=None):
    fp = os.path.join(DATA, p)
    if not os.path.exists(fp):
        return default
    with open(fp, encoding="utf-8") as f:
        return json.load(f)


def main():
    check = "--check" in sys.argv
    idx = load("guns/index.json")
    if not idx:
        print("! 请先运行 build_guns2.py")
        return 1

    total = 0
    for g in idx["guns"]:
        gid = str(g["objectID"])
        bp = os.path.join(DATA, "build", f"{gid}.json")
        fp = os.path.join(DATA, "guns", f"{gid}.json")
        if not os.path.exists(bp) or not os.path.exists(fp):
            continue
        with open(bp, encoding="utf-8") as f:
            build = json.load(f)
        tunes = build.get("tunes") or {}

        # 配件ID -> {维度: {...}}
        part_tune = defaultdict(dict)
        for key, v in tunes.items():
            m = re.match(r"authoring:part:(\d+):tune:(\w+):(\d+)", key)
            if not m:
                continue
            pid, dim = m.group(1), m.group(2)
            rng = v.get("range") or {}
            label = (v.get("labels") or {}).get("mainLocId", "").replace("authoring:", "")
            affects = []
            for fn in v.get("functions") or []:
                cn = TARGET_CN.get(fn.get("target"))
                if cn and cn not in affects:
                    affects.append(cn)
            part_tune[pid][dim] = {
                "name": label or DIM_CN.get(dim, dim),
                "min": rng.get("minValue"),
                "max": rng.get("maxValue"),
                "step": rng.get("step"),
                "default": rng.get("defaultValue"),
                "affects": affects,
            }

        doc = load(f"guns/{gid}.json")
        n = 0
        for sid, sv in doc.get("slots", {}).items():
            for o in sv["options"]:
                t = part_tune.get(str(o["objectID"]))
                if t:
                    o["tune"] = t
                    n += 1
        doc["_tuneInfo"] = {
            "note": "精校只影响底层参数（垂直/水平后坐、开火稳定、开镜时间等），不影响显示属性",
        }
        if not check:
            with open(fp, "w", encoding="utf-8") as f:
                json.dump(doc, f, ensure_ascii=False, indent=1)
        total += n

    print(f"{'检查' if check else '完成'}：可精校配件条目 {total} 条")
    return 0


if __name__ == "__main__":
    sys.exit(main())
