#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从 DFTTK 统一抓取全部枪械 / 配件数据（唯一数值真相源）。

为什么改
--------
早期数值来自三个源（官方 catalog / moligod / DFTTK），各有问题：
  · 官方 dfm/object.list 的 accDetail 对「同属性多条 Addend」只取第一条
  · 官方 gunDetail.capacity 是「装默认弹匣后」的值，非裸枪容量
  · 官方与 moligod 在新赛季切换后往往滞后数天

DFTTK 有完整且及时的数据，分三套包（见 https://dfttk.com/llms.txt）：

  packs/build/weapons/<id>.json     槽位 / 解锁 / 配件 DisplayAttrValues / 精校 / 后坐曲线
  packs/combat/weapons/<id>.json    伤害 / 护甲 / 穿透 / 弹道 / 弹药倍率（**战斗只读这个**）
  packs/selection/weapons/<id>.json 槽位结构 assembly / 互斥 / 分类 / 图片
  locales/zh-CN/items.json          物品中文名

本项目只用**烽火地带（sol）**模式，mp/bd 一律忽略。

输出
----
  data/dfttk/raw/<gid>.json      单枪三包合并（精简后）
  data/dfttk/items.json          物品中文名
  data/dfttk/_manifest.json      版本与抓取时间

用法
----
  python tools/fetch_dfttk.py            # 全量
  python tools/fetch_dfttk.py --force    # 强制重抓（源更新后必跑）
  python tools/fetch_dfttk.py --check    # 只看本地状态
"""
from __future__ import annotations

import gzip
import json
import os
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
OUT = os.path.join(DATA, "dfttk")
BASE = "https://dfttk.com/data/v3"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"}


def get(path: str, timeout: int = 90):
    req = urllib.request.Request(f"{BASE}/{path}", headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
        if r.headers.get("Content-Encoding") == "gzip":
            raw = gzip.decompress(raw)
    return json.loads(raw.decode("utf-8"))


def slim_combat(d: dict) -> dict:
    """combat 包：只留 sol 模式的战斗数据。"""
    c = d.get("combat") or {}
    w = d.get("weapon") or {}

    def sol_pick(obj, key_suffix=":sol"):
        if not isinstance(obj, dict):
            return {}
        out = {}
        for k, v in obj.items():
            if key_suffix in k:
                out[k.split(":")[-2] if k.count(":") >= 4 else k] = v
        return out

    # damageProfiles: authoring:weapon:<gid>:sol:damage
    dmg = {}
    for k, v in (c.get("damageProfiles") or {}).items():
        if ":sol:" in k:
            dmg = v
            break
    bul = {}
    for k, v in (c.get("bulletProfiles") or {}).items():
        if ":sol:" in k:
            bul = v
            break
    return {
        "damage": dmg,                       # baseDamage / baseArmorDamage / hitboxMultipliers
        "bullet": bul,                       # initialSpeedCmPerSecond / attenuation*
        "ammoProfiles": c.get("ammoProfiles") or {},
        "ammunition": w.get("ammunition") or {},
        "fireControl": w.get("fireControl") or {},
        "timings": w.get("timings") or {},
        "acoustics": w.get("acoustics") or {},
        "sway": w.get("sway") or {},
        "attributes": w.get("attributes") or {},
    }


def slim_build(d: dict) -> dict:
    """build 包：配件显示属性 / 精校 / 后坐曲线。"""
    eff = {}
    for oid, mode in (d.get("effectsByItemId") or {}).items():
        sol = (mode or {}).get("sol") or []
        if not sol:
            continue
        eff[str(oid)] = sol
    asm = d.get("assembly") or {}
    return {
        "effectsByItemId": eff,
        "parts": {str(k): v for k, v in (d.get("parts") or {}).items()},
        "tunes": d.get("tunes") or {},
        "curves": d.get("curves") or {},
        "attributeRules": d.get("attributeRules") or {},
        "handling": d.get("handling") or {},
        # ★ assembly 才是**完整**适配表（含所有配件 provider，覆盖全部槽位）。
        #   selection 包只是该枪直连的裁剪版（仅 6 个 provider），不能单独用。
        "assembly": {
            "socketProviders": asm.get("socketProviders") or {},
            "coupling": asm.get("coupling") or {},
            "extraOccupancy": asm.get("extraOccupancy") or {},
        },
    }


def slim_selection(d: dict) -> dict:
    """selection 包：槽位结构 / 解锁 / 互斥 / 分类 / 图片。"""
    asm = d.get("assembly") or {}
    disp = (d.get("display") or {}).get("objects") or {}
    # 只保留玩家可选配件的显示信息
    objs = {}
    for oid, v in disp.items():
        objs[str(oid)] = {
            "cat": v.get("categoryId"),
            "rarity": v.get("rarityId"),
            "img": v.get("imagePath"),
            "sel": v.get("playerSelectable", True),
            "name": v.get("name") or v.get("displayName"),
        }
    return {
        "socketProviders": asm.get("socketProviders") or {},
        "coupling": asm.get("coupling") or {},
        "extraOccupancy": asm.get("extraOccupancy") or {},
        "display": objs,
        "ammoItemIds": d.get("ammoItemIds") or [],
    }


def main():
    args = sys.argv[1:]
    check = "--check" in args
    force = "--force" in args

    os.makedirs(OUT, exist_ok=True)
    rawdir = os.path.join(OUT, "raw")
    os.makedirs(rawdir, exist_ok=True)

    if check:
        man = os.path.join(OUT, "_manifest.json")
        if os.path.exists(man):
            with open(man, encoding="utf-8") as f:
                m = json.load(f)
            print(f"本地已有 {m.get('count')} 把，数据版本 {m.get('dataVersion')}")
            print(f"抓取时间 {m.get('updated')}")
        else:
            print("本地还没有 DFTTK 数据")
        return 0

    print("[1/4] manifest ...")
    man = get("manifest.json")
    packs = man.get("weaponPacks") or {}
    dv = man.get("dataVersion")
    print(f"      枪械 {len(packs)} 把，dataVersion={dv}")

    print("[2/4] locales ...")
    items = (get("locales/zh-CN/items.json") or {}).get("items") or {}
    with open(os.path.join(OUT, "items.json"), "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, separators=(",", ":"))
    print(f"      物品名 {len(items)} 条")

    print("[3/4] 单枪三包 ...")
    ok = fail = skip = 0
    done = []
    for i, gid in enumerate(sorted(packs), 1):
        dst = os.path.join(rawdir, f"{gid}.json")
        if not force and os.path.exists(dst) and os.path.getsize(dst) > 20000:
            skip += 1
            done.append(gid)
            continue
        try:
            build = slim_build(get(f"packs/build/weapons/{gid}.json"))
            combat = slim_combat(get(f"packs/combat/weapons/{gid}.json"))
            sel = slim_selection(get(f"packs/selection/weapons/{gid}.json"))
            rec = {"weaponId": gid, "build": build, "combat": combat, "selection": sel}
            with open(dst, "w", encoding="utf-8") as f:
                json.dump(rec, f, ensure_ascii=False, separators=(",", ":"))
            ok += 1
            done.append(gid)
            print(f"      [{i:>2}/{len(packs)}] {gid}  "
                  f"{os.path.getsize(dst)/1024:7.1f} KB")
        except Exception as e:  # noqa: BLE001
            fail += 1
            print(f"      ! {gid} 失败: {e}")
        time.sleep(0.12)

    print("[4/4] manifest ...")
    with open(os.path.join(OUT, "_manifest.json"), "w", encoding="utf-8") as f:
        json.dump({
            "source": BASE,
            "dataVersion": dv,
            "updated": time.strftime("%Y-%m-%d %H:%M:%S"),
            "count": len(done),
            "failed": fail,
            "weapons": sorted(done),
            "mode": "sol",
        }, f, ensure_ascii=False, indent=1)

    print(f"\n完成：成功 {ok} / 跳过 {skip}（已存在）/ 失败 {fail}")
    if skip and not force:
        print("  提示：本地已有文件被跳过。源更新后请用 --force 强制重抓。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
