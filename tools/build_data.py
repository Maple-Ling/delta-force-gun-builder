#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
三角洲行动 · 本地数据构建工具

三个独立数据源，互不耦合：

  catalog  —— 静态物品库（枪械 / 配件 / 弹药 / 槽位名）
               来源：官方工具助手 dfm/object.list
  fitment  —— 枪械适配表（每把枪每个槽位可装哪些配件）
               来源：DFTTK dfttk.com/data/v3/packs/build/weapons/<id>.json
  price    —— 价格库（当前均价 + 每日历史）
               来源：官方工具助手 dfm/object.price.latest / .recent

用法（全部手动触发，不做任何自动更新）：

  python tools/build_data.py catalog          # 更新物品库
  python tools/build_data.py fitment          # 更新适配表
  python tools/build_data.py price            # 更新价格快照（追加当日）
  python tools/build_data.py all              # 全部更新

数据落盘位置：
  data/catalog/guns.json
  data/catalog/accessories.json
  data/catalog/ammo.json
  data/catalog/slots.json
  data/fitment/fitment.json
  data/price/latest.json
  data/price/history.json
  data/solutions/solutions.json
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.parse
import urllib.request
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")

# ---------------------------------------------------------------- 官方接口
API = "https://comm.ams.game.qq.com/ide/"
HEADERS = {
    "Content-Type": "application/x-www-form-urlencoded",
    "Referer": "https://df.qq.com/cp/a20241230webmp/index.html",
    "Origin": "https://df.qq.com",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
    ),
}
# flow 352143 = 社区主入口【无需登录】
COMMON = (
    "iChartId=352143&iSubChartId=352143&sIdeToken=YWRywA"
    "&e_code=0&g_code=0"
    "&eas_url=http%253A%252F%252Fdf.qq.com%252Fcp%252Fa20241230webmp%252F"
    "&eas_refer=http%253A%252F%252Fnoreferrer%252F"
    "&sMiloTag=AMS-dfm-build-21_3LXYAj-0&source=5"
)
ACC_CLASSES = [
    "accBarrel", "accStock", "accMagazine", "accFunctional",
    "accScope", "accHandGuard", "accBackGrip", "accMuzzle", "accForeGrip",
]

# ---------------------------------------------------------------- DFTTK
DFTTK = "https://dfttk.com/data/v3"
DFTTK_UA = {"User-Agent": HEADERS["User-Agent"]}


def call(method, param_obj, retries=4):
    body = (
        COMMON
        + "&method=" + urllib.parse.quote(method, safe="")
        + "&param=" + urllib.parse.quote(
            json.dumps(param_obj, ensure_ascii=False, separators=(",", ":")), safe="")
    )
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(API, data=body.encode("utf-8"),
                                         headers=HEADERS, method="POST")
            with urllib.request.urlopen(req, timeout=30) as r:
                d = json.loads(r.read().decode("utf-8"))
            if d.get("iRet") == 0:
                return d["jData"]
            last = d.get("sMsg")
            if "访问人数太多" not in str(last):
                raise RuntimeError(f"{method} 返回错误: {last}")
        except Exception as e:  # noqa: BLE001
            last = str(e)
        time.sleep(1.5 * (i + 1))
    raise RuntimeError(f"{method} 调用失败: {last}")


def obj_list(primary, second="", object_id=""):
    p = {"primary": primary, "objectID": object_id}
    if second:
        p["second"] = second
    d = call("dfm/object.list", p)["data"]["data"]
    return d.get("list") or [], d.get("relateMap") or {}


# 官方 dfm/object.price.latest 单次最多 20 个 objectID（超过返回 11001）
PRICE_BATCH = 20


def get_json(url, timeout=90):
    req = urllib.request.Request(url, headers=DFTTK_UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def save(rel, obj):
    p = os.path.join(DATA, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    print(f"    -> {rel:34s} {os.path.getsize(p)/1024:9.1f} KB")


def load(rel, default=None):
    p = os.path.join(DATA, rel)
    if not os.path.exists(p):
        return default
    with open(p, encoding="utf-8") as f:
        return json.load(f)


# ================================================================ catalog
def build_catalog():
    print("[catalog] 抓取官方物品库 ...")
    guns_raw, _ = obj_list("gun")
    print(f"    枪械 {len(guns_raw)}")

    accs_raw = []
    for cls in ACC_CLASSES:
        lst, _ = obj_list("acc", cls)
        accs_raw.extend(lst)
    print(f"    配件 {len(accs_raw)}")

    ammo_raw, _ = obj_list("ammo")
    print(f"    弹药 {len(ammo_raw)}")

    guns = []
    for g in guns_raw:
        gd = g.get("gunDetail") or {}
        guns.append({
            "objectID": g["objectID"],
            "name": g["objectName"],
            "category": g.get("secondClassCN"),
            "cls": g.get("secondClass"),
            "grade": g.get("grade"),
            "weight": float(g.get("weight") or 0),
            "size": [g.get("length"), g.get("width")],
            "pic": g.get("pic"),
            "attrs": {
                "基础伤害": gd.get("meatHarm"),
                "优势射程": gd.get("shootDistance"),
                "后坐力控制": gd.get("recoil"),
                "操控速度": gd.get("control"),
                "武器稳定性": gd.get("stable"),
                "腰际射击精度": gd.get("hipShot"),
                "护甲伤害": gd.get("armorHarm"),
                "射速": gd.get("fireSpeed"),
                "弹匣容量": gd.get("capacity"),
                "枪口初速": gd.get("muzzleVelocity"),
                "开火模式": gd.get("fireMode"),
                "口径": gd.get("caliber"),
            },
            "slots": [a["slotID"] for a in (gd.get("accessory") or [])],
            "allSlots": [a["slotID"] for a in (gd.get("allAccessory") or [])],
            "ammo": [a["objectID"] for a in (gd.get("ammo") or [])],
        })

    accs = []
    for a in accs_raw:
        ad = a.get("accDetail") or {}
        accs.append({
            "objectID": a["objectID"],
            "name": a["objectName"],
            "category": a.get("secondClassCN"),
            "cls": a.get("secondClass"),
            "grade": a.get("grade"),
            "weight": float(a.get("weight") or 0),
            "size": [a.get("length"), a.get("width")],
            "pic": a.get("pic"),
            "effects": {k: v for k, v in ad.items()
                        if isinstance(v, (int, float)) and k != "quickSeparate"},
            "advantages": [e.get("value") for e in
                           ((ad.get("advantage") or {}).get("effectList") or [])],
            "disadvantages": [e.get("value") for e in
                              ((ad.get("disadvantage") or {}).get("effectList") or [])],
        })

    ammo = []
    for m in ammo_raw:
        md = m.get("ammoDetail") or {}
        ammo.append({
            "objectID": m["objectID"],
            "name": m["objectName"],
            "caliber": m.get("secondClassCN"),
            "grade": m.get("grade"),
            "penetrationLevel": md.get("penetrationLevel"),
            "harmRatio": md.get("harmRatio"),
            "armorHarmLevel": md.get("armorHarmLevel"),
        })

    save("catalog/guns.json", guns)
    save("catalog/accessories.json", accs)
    save("catalog/ammo.json", ammo)
    print(f"    catalog 完成：枪 {len(guns)} / 配件 {len(accs)} / 弹药 {len(ammo)}")


# ================================================================ slots
def build_slots():
    """槽位名映射，来源 DFTTK sockets.json（官方接口不含槽位名）。"""
    print("[slots] 抓取槽位名 ...")
    d = get_json(f"{DFTTK}/locales/zh-CN/sockets.json")
    save("catalog/slots.json", {k: v for k, v in d["sockets"].items()})
    print(f"    槽位 {len(d['sockets'])}")


# ================================================================ fitment
def build_fitment():
    """每把枪 -> 每个槽位 -> 可选配件；外加耦合规则与占用规则。"""
    print("[fitment] 读取 DFTTK manifest ...")
    man = get_json(f"{DFTTK}/manifest.json")
    packs = man["weaponPacks"]
    ver = man.get("version")
    print(f"    枪械包 {len(packs)}  version={ver}")

    # 名称（用于补齐官方库缺失的"内部配件"）
    items = get_json(f"{DFTTK}/locales/zh-CN/items.json")["items"]

    fitment = {}
    total_bytes = 0
    for i, (wid, v) in enumerate(packs.items(), 1):
        url = f"{DFTTK}/{v['build']}"
        try:
            d = get_json(url)
        except Exception as e:  # noqa: BLE001
            print(f"    ! {wid} 下载失败: {e}")
            continue
        total_bytes += len(json.dumps(d))
        asm = d.get("assembly") or {}

        # 槽位 -> 可选配件
        sock = defaultdict(set)
        for _pid, pv in (asm.get("socketProviders") or {}).items():
            for s in pv.get("sockets", []):
                sock[s["socketId"]] |= set(s.get("optionItemIds") or [])

        # 默认装配（mountPolicy=default）
        defaults = {}
        for _w, cv in (asm.get("coupling") or {}).items():
            for r in cv.get("rules", []):
                if r.get("mountPolicy") == "default":
                    defaults[str(r["targetSocketId"])] = r["mountedItemId"]

        fitment[wid] = {
            "slots": {str(k): sorted(v) for k, v in sorted(sock.items())},
            "defaults": defaults,
            "coupling": asm.get("coupling") or {},
            "extraOccupancy": {
                k: v.get("occupiedSocketIds")
                for k, v in (asm.get("extraOccupancy") or {}).items()
            },
            "internalNames": {},
        }
        # 记录官方库没有的配件名
        for p in set().union(*sock.values()) if sock else set():
            if p not in items:
                continue
            fitment[wid]["internalNames"][p] = items[p]
        if i % 10 == 0:
            print(f"    ... {i}/{len(packs)}")

    save("fitment/fitment.json", {
        "_source": "dfttk.com/data/v3/packs/build/weapons",
        "_version": ver,
        "_note": "slots=槽位可选配件; defaults=默认装配; coupling=条件依赖; extraOccupancy=额外占用",
        "weapons": fitment,
    })
    print(f"    fitment 完成：{len(fitment)} 把枪")


def strengthen_fitment():
    """用官方真实方案的装配记录补强适配表（DFTTK 可能滞后于游戏更新）。

    仅做并集补充，不删除已有项。补强条目会记入 '_strengthened'。
    """
    print("[strengthen] 用官方方案补强适配表 ...")
    fp = os.path.join(DATA, "fitment", "fitment.json")
    if not os.path.exists(fp):
        print("    ! 请先运行 fitment")
        return
    fit = load("fitment/fitment.json")
    sols = load("solutions/solutions.json", {}).get("list") or []
    if not sols:
        print("    ! 请先运行 build_solutions.py")
        return

    weapons = fit["weapons"]
    added = defaultdict(list)
    for s in sols:
        w = weapons.get(str(s.get("armsID")))
        if not w:
            continue
        for a in s.get("accessories") or []:
            sid, oid = str(a["slotID"]), str(a["objectID"])
            cur = w["slots"].setdefault(sid, [])
            if oid not in cur:
                cur.append(oid)
                added[f"{s['armsID']}:{sid}"].append(oid)

    for w in weapons.values():
        for sid in w["slots"]:
            w["slots"][sid] = sorted(set(w["slots"][sid]))

    fit["_strengthened"] = {k: sorted(set(v)) for k, v in added.items()}
    fit["_strengthenedCount"] = sum(len(v) for v in added.values())
    save("fitment/fitment.json", fit)
    print(f"    补强 {fit['_strengthenedCount']} 条，涉及 {len(added)} 个 (枪,槽位)")


# ================================================================ price
def build_price():
    """价格库：latest 覆盖当前快照，history 按日期累积。

    ★ 2026-11 起**不再抓官方 avgPrice**。
      原因：官方 `dfm/object.price.latest` 返回的是「成交均价」，
      系统性偏低（成交价 ≠ 实际买入价），页面已不再使用它。
      现在 latest.json 的价格由 **moligod 交易行现价** 填充 ——
      这样仍兼容所有读 latest.json 的旧脚本（build_guns2 / fix_slots /
      fix_slots2 / validate_data），但数值是真实可买到的价格。

      若确实需要官方均价（对比用），可显式运行：
          python tools/build_data.py price --official
    """
    use_official = "--official" in sys.argv
    today = time.strftime("%Y-%m-%d")
    now = time.strftime("%Y-%m-%d %H:%M:%S")

    if use_official:
        print("[price] 抓取官方均价（--official）...")
        guns = load("catalog/guns.json")
        accs = load("catalog/accessories.json")
        ammo = load("catalog/ammo.json")
        if not guns:
            print("    ! 请先运行 catalog")
            return
        ids = [x["objectID"] for x in (guns + accs + ammo)]
        print(f"    待查物品 {len(ids)}")
        data_map = {}
        for i in range(0, len(ids), PRICE_BATCH):
            chunk = ids[i:i + PRICE_BATCH]
            inner = call("dfm/object.price.latest", {"objectID": chunk})["data"]
            if inner.get("code") != 0:
                print(f"    ! 批次 {i//PRICE_BATCH} 失败: {inner.get('msg')}")
                continue
            payload = inner.get("data")
            if isinstance(payload, dict):
                data_map.update(payload.get("dataMap") or {})
            print(f"    ... {min(i+PRICE_BATCH, len(ids))}/{len(ids)}")
            time.sleep(0.25)
        prices = {str(k): v.get("avgPrice") for k, v in data_map.items()}
        src = "官方 avgPrice（成交均价，偏低）"
    else:
        print("[price] 用 moligod 交易行现价填充 latest.json ...")
        mo = load("price/moligod.json") or {}
        prices = mo.get("prices") or {}
        if not prices:
            print("    ! 缺少 data/price/moligod.json，请先运行：")
            print("        node tools/fetch_moligod.mjs --price")
            return
        src = "moligod 交易行现价"

    latest = {
        "_updated": now,
        "date": today,
        "source": src,
        "prices": prices,
    }
    save("price/latest.json", latest)

    hist = load("price/history.json") or {"snapshots": {}}
    hist["snapshots"][today] = latest["prices"]
    hist["_updated"] = latest["_updated"]
    save("price/history.json", hist)

    n = len(latest["prices"])
    print(f"    price 完成：{n} 条（来源 {src}），历史 {len(hist['snapshots'])} 天")


# ================================================================ main
def mark_playable():
    """标记适配表中哪些配件是玩家真正可选的。

    DFTTK 适配表包含游戏内部件（组合包/枪身的内部零件），这些件：
      - 不在官方配件库（dfm/object.list）中
      - 在 759 条官方真实方案里被使用 0 次
    组装时应默认过滤，否则会出现玩家搜不到的“内部配件 xxx”。

    输出：每把枪新增 slotsPlayable（仅玩家可选）与 internalParts（内部件）。
    """
    print("[mark] 标记玩家可选配件 ...")
    fit = load("fitment/fitment.json")
    if not fit:
        print("    ! 请先运行 fitment")
        return
    official = {str(a["objectID"]) for a in (load("catalog/accessories.json") or [])}

    tot = playable = 0
    for w in fit["weapons"].values():
        sp, ip = {}, set()
        for sid, opts in w["slots"].items():
            keep = [o for o in opts if o in official]
            ip |= {o for o in opts if o not in official}
            tot += len(opts)
            playable += len(keep)
            if keep:
                sp[sid] = keep
        w["slotsPlayable"] = sp
        w["internalParts"] = sorted(ip)

    fit["_playableStats"] = {
        "totalEntries": tot,
        "playableEntries": playable,
        "internalEntries": tot - playable,
    }
    save("fitment/fitment.json", fit)
    print(f"    可选条目 {playable} / 总 {tot}（内部件 {tot-playable}）")


def main():
    cmd = (sys.argv[1] if len(sys.argv) > 1 else "help").lower()
    t0 = time.time()
    if cmd == "catalog":
        build_catalog()
        build_slots()
    elif cmd == "fitment":
        build_fitment()
        strengthen_fitment()
        mark_playable()
    elif cmd == "strengthen":
        strengthen_fitment()
    elif cmd == "mark":
        mark_playable()
    elif cmd == "price":
        build_price()
    elif cmd == "all":
        build_catalog()
        build_slots()
        build_fitment()
        strengthen_fitment()
        mark_playable()
        build_price()
    else:
        print(__doc__)
        return 0
    print(f"完成，耗时 {time.time()-t0:.1f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
