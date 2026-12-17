#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
提取「弹道特征」，写入 data/guns/<objectID>.json。

从 build 的 handling.recoilProfiles 的**枪本体键**（:weapon:）提取逐发上跳序列：

  verticalSum   垂直总上跳（含 verticalScale）
  horizontalSum 水平总上跳（绝对值之和，含 horizontalScale）
  ratio         垂直/水平 比值（仅存档，不再用于判定）
  shots         序列弹数
  verticalValues / horizontalValues  逐发原始序列（每发「增量」）
  verticalScale / horizontalScale    缩放系数

判定用（均取前 30 发，不足则用全部；前端 ballisticType 使用）：
  meanY   每发垂直上抬平均值
  meanH   每发水平偏移绝对值平均值
  spikeY  垂直跳跃度 = 最大单发增量 ÷ meanY（1.0=完全均匀）
  used    实际统计发数

说明：取 :weapon: 而非 :part:。:part: 是「装了某配件后的弹道」，
      不是枪的基准弹道，且部分配件数据形状异常（垂直/水平发数不等）。

用法
----
  python tools/build_ballistics.py
  python tools/build_ballistics.py --check
"""
from __future__ import annotations

import json
import os
import sys
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")


def load(p, default=None):
    fp = os.path.join(DATA, p)
    if not os.path.exists(fp):
        return default
    with open(fp, encoding="utf-8") as f:
        return json.load(f)


def recoil_series(build, mode="sol"):
    """取该枪的后坐序列。

    数据来源（重要）
    ---------------
    build 的 handling.recoilProfiles 里有**两类** adsRecoil 键：

      authoring:weapon:<枪ID>:adsRecoil          枪本体   ← 用这个
      authoring:part:<配件ID>:sol:adsRecoil      某配件   ← 不用

    配件键只在「该枪的某个配件自带后坐覆盖」时出现（68 把里仅 9 把有）。
    它描述的是「装了那个配件之后的弹道」，属于改装增量，不是枪的基准弹道；
    且部分配件的数据形状异常（垂直/水平发数不等，如 32 发 vs 71 发）。
    因此一律取枪本体（:weapon:）。

    段选择（重要）
    -------------
      continuousFire  连发弹道，从第一发开始打完整一梭   ← 连发枪用这个
      singleShot      单发序列（半自动枪有完整序列，栓动枪只有 1 发）
      loop            稳定后的循环段（发数少，单独看意义有限）

    规则：
      1. continuousFire 有效（发数 >= 2）时直接用 —— 连发枪的完整弹道
      2. 否则在 singleShot / loop 中取「有效发数更多」的那个
         （例：M700 的 singleShot 仅 1 发，而 loop 有 4 发真实数据）
      3. 发数相同时按 singleShot > loop
    """
    rp = (build.get("handling") or {}).get("recoilProfiles") or {}

    # ---- 1. 选键：优先枪本体（:weapon:），回退到指定 mode ----
    key = None
    for k in rp:
        if ":weapon:" in k and "adsRecoil" in k:
            key = k
            break
    if not key:
        for k in rp:
            if f":{mode}:" in k and "adsRecoil" in k:
                key = k
                break
    if not key:
        return None
    prof = rp[key]

    # ---- 2. 段选择 ----
    def seg_len(name):
        seg = prof.get(name) or {}
        vv = seg.get("verticalValues") or []
        hv = seg.get("horizontalValues") or []
        return max(len(vv), len(hv))

    cf = seg_len("continuousFire")
    continuous = cf >= 2   # 是否有连发数据（判定前提）
    if continuous:
        name = "continuousFire"
    else:
        # 无连发数据：仅挑一个段用于展示，不参与弹道判定（按「纯后坐力」处理）
        name = max(("singleShot", "loop"), key=lambda n: (seg_len(n), n == "singleShot"))

    seg = prof.get(name)
    if not seg:
        return None
    vv = seg.get("verticalValues") or []
    hv = seg.get("horizontalValues") or []
    if not vv and not hv:
        return None
    vs = seg.get("verticalScale", 1) or 1
    hs = seg.get("horizontalScale", 1) or 1
    vt = sum(vv) * vs
    ht = sum(abs(x) for x in hv) * hs

    # ---- 前 CAP 发（不足则取全部）的逐发特征，供前端判定「垂直/水平/混合/固定」----
    CAP = 30
    nv = min(len(vv), CAP)
    nh = min(len(hv), CAP)
    # 垂直：每发上抬的平均值（增量 × 缩放）
    v_inc = [vv[i] * vs for i in range(nv)]
    meanY = round(sum(v_inc) / nv, 3) if nv else None
    # 水平：每发 |偏移| 的平均值
    h_inc = [abs(hv[i]) * hs for i in range(nh)]
    meanH = round(sum(h_inc) / nh, 3) if nh else None
    # 垂直跳跃度 = 最大单发增量 ÷ 均值（完全均匀 = 1.0；越大越跳）
    spike = round(max(v_inc) / (sum(v_inc) / nv), 3) if (nv and sum(v_inc) > 0) else None
    # 垂直实际用了几发（判定时用来判断数据是否充足）
    used = nv
    # ★ 去掉 scale 的「原始值」——跨枪可比（判定改用这个）
    meanY_raw = round(sum(vv[:nv]) / nv, 4) if nv else None
    meanH_raw = round(sum(abs(x) for x in hv[:nh]) / nh, 4) if nh else None

    return {
        "kind": name,
        "shots": max(len(vv), len(hv)),
        "verticalSum": round(vt, 2),
        "horizontalSum": round(ht, 2),
        "ratio": round(vt / ht, 3) if ht > 0 else None,
        "verticalValues": [round(x, 3) for x in vv],
        "horizontalValues": [round(x, 3) for x in hv],
        "verticalScale": vs,
        "horizontalScale": hs,
        # 判定用（前 30 发均值口径）
        # 是否连发数据（判定前提）：False = 按「纯后坐力」处理
        "continuous": continuous,
        "meanY": meanY if continuous else None,
        "meanH": meanH if continuous else None,
        # 去 scale 的原始值（跨枪可比）★
        "meanYRaw": meanY_raw if continuous else None,
        "meanHRaw": meanH_raw if continuous else None,
        "spikeY": spike if continuous else None,
        "used": used if continuous else 0,
    }


def main():
    check = "--check" in sys.argv
    idx = load("guns/index.json")
    if not idx:
        print("! 请先运行 build_guns2.py")
        return 1

    n_bal = 0
    ratios = []
    for g in idx["guns"]:
        gid = str(g["objectID"])
        fp = os.path.join(DATA, "guns", f"{gid}.json")
        if not os.path.exists(fp):
            continue
        doc = load(f"guns/{gid}.json")

        # ---- 弹道特征 ----
        bp = os.path.join(DATA, "build", f"{gid}.json")
        if os.path.exists(bp):
            build = load(f"build/{gid}.json")
            bal = recoil_series(build)
            if bal:
                doc["ballistics"] = bal
                n_bal += 1
                if bal.get("ratio"):
                    ratios.append(bal["ratio"])

        if not check:
            with open(fp, "w", encoding="utf-8") as f:
                json.dump(doc, f, ensure_ascii=False, indent=1)

    # ---- 比值统计（仅供参考记录；判定已改用 meanY/meanH 固定阈值）----
    # 说明：早期版本用 ratio 的三分位当阈值（4.56 / 2.62），
    #       但 ratio 受序列长短与 scale 影响，语义也含糊（垂直是水平 2 倍却判「水平」），
    #       现已改为「前 30 发每发均值 + 按枪械类别分档的固定阈值」，见前端 btRule()。
    ratios.sort()
    if ratios:
        lo = ratios[len(ratios) // 3]
        hi = ratios[len(ratios) * 2 // 3]
    else:
        lo, hi = 2.5, 4.0

    if not check:
        with open(os.path.join(DATA, "guns", "ballistics_index.json"), "w", encoding="utf-8") as f:
            json.dump({
                "_note": "ratio = 垂直总上跳 / 水平总上跳。仅存档参考，不用于判定；"
                         "判定见前端 btRule()（前 30 发 meanY/meanH 固定阈值）",
                "_ratioQuantiles": {"p33": round(lo, 2), "p67": round(hi, 2)},
                "guns": {g["objectID"]: None for g in idx["guns"]},
            }, f, ensure_ascii=False, indent=1)

    print(f"{'检查' if check else '完成'}：弹道特征 {n_bal} 把")
    if ratios:
        print(f"  垂/水比值(仅参考)：min={min(ratios):.2f} 中位={ratios[len(ratios)//2]:.2f} max={max(ratios):.2f}")
        print(f"  ratio 分位(仅参考)：p33={lo:.2f} p67={hi:.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
