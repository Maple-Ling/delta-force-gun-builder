#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""由 DFTTK 数据构建 data/guns/<id>.json（唯一数值真相源，仅烽火地带）。

数据流
------
  data/dfttk/raw/<gid>.json   （tools/fetch_dfttk.py 产出）
    ├── combat    → 伤害/护甲/初速/弹匣容量/射速/换弹
    ├── build     → 配件显示属性(DisplayAttrValues) / 精校 / 后坐曲线
    └── selection → 槽位结构 / 解锁规则 / 互斥 / 分类 / 图片
  data/dfttk/items.json       → 物品中文名
  data/price/moligod.json     → 交易行价格（唯一价格源）
  data/price/market.json      → 第三方市场价（备选）

输出字段（与旧版兼容）
------
  attrs       12 项显示属性（伤害/射程/后坐/操控/稳定/腰射/护甲/射速/弹容/初速/开火/口径）
  slots.<sid>.options[]   配件：价格 + recoil/control/stable/hip/rangePct/mag + deep + pro/con
  unlock      selfSlots / providers / forced / always
  extraOccupancy
  ballistics  弹道特征（由 build.handling 提取）

★ 为什么不再用官方 catalog
  · accDetail 对「同属性多条 Addend」只取第一条 → 后坐力系统性偏低
  · gunDetail.capacity 是「装默认弹匣后」的值，非裸枪容量
  · 新赛季切换后常滞后数天

用法
----
  python tools/build_guns3.py            # 全部
  python tools/build_guns3.py 18010000013
"""
from __future__ import annotations

import glob
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")

# DFTTK DisplayAttrValues.N -> 我方字段
DISPLAY_MAP = {"2": "rangePct", "3": "recoil", "4": "hip", "5": "control", "6": "stable"}
# 配件分类中文名
CAT_CN = {
    "barrel": "枪管", "muzzle": "枪口", "foregrip": "前握把", "rearGrip": "后握把",
    "stock": "枪托", "magazine": "弹匣", "scope": "瞄准镜", "handguard": "护木",
    "functional": "功能性配件", "mount": "基座", "laser": "镭射",
}
# ★ 槽号 → 槽位中文名（与旧版 catalog/slots.json 口径一致）。
#   不能用「候选配件的 categoryId」推断：槽11 的候选可能全是红点（categoryId=scope）
#   但也可能是增高架（categoryId=mount），推断会不稳定。
SLOT_CN = {
    "1": "后握把", "2": "枪管", "3": "枪托", "4": "贴片", "5": "弹匣", "6": "枪口",
    "8": "前握把", "10": "脚架", "11": "瞄准镜", "12": "弹匣", "14": "战术设备",
    "17": "上导轨", "18": "下导轨", "19": "左导轨", "20": "右导轨",
    "22": "枪口", "28": "枪托垫", "29": "托腮板", "30": "贴片", "31": "侧瞄具",
    "32": "贴片", "34": "贴片", "35": "贴片", "36": "脚架", "37": "护木套件",
    "38": "枪托套件", "40": "上副瞄具", "41": "增高座瞄具",
    "43": "握把座",          # 稳固/平衡握把底座（不是弹匣座）
    "44": "弹匣套",          # 蜜獾快拔套（弹匣套）
    "45": "遮光罩", "46": "上护木", "50": "增高座瞄具",
    "51": "握把底座", "53": "后握把", "54": "拉机柄", "56": "弹匣套", "57": "握把座",
    "58": "上副瞄具", "60": "枪托垫", "67": "枪托", "68": "托腮板",
    "73": "战术设备", "77": "枪口",
}
# 枪械类别（由 DFTTK display 的 weapon category 或名称推断）
GUN_CAT_BY_ID_PREFIX = {
    "1801": "步枪", "1802": "冲锋枪", "1803": "霰弹枪", "1804": "轻机枪",
    "1805": "精确射手步枪", "1806": "狙击步枪", "1807": "手枪", "1815": "特殊武器",
}


def load(p, default=None):
    fp = os.path.join(DATA, p)
    if not os.path.exists(fp):
        return default
    with open(fp, encoding="utf-8") as f:
        return json.load(f)


def display_attrs(sol_list):
    """把 effectsByItemId 的 sol 规则累加成 {recoil, control, stable, hip, rangePct, rangeAbs, mag}。

    ★ 同一 target 可能有多条 Addend，必须累加（官方接口就是漏了这一步）。

    ★ rangePct（优势射程百分比）必须正确累加 Mult_A：
      早期对 Mult_A 只写 `acc.setdefault(k, 0)` —— 数值被直接丢弃，只留下 0。
      而射程用的恰恰是 Mult_A：全库 314 条非零射程值全部丢失，
      `rangePct` 只剩 4 条（来自另一条 Addend 规则），
      于是所有枪管的「有效射程+18%/30%」在网页端完全看不到，
      求解器的「3 级初速」评分也恒为 0。
      现在：Mult_A 按 `val * 100` 记百分比（0.18 → +18）。

    ★ rangeAbs（优势射程绝对值）来自 `modifier == Initial`：
      语义是「把优势射程直接替换成这个值」（实测 SR25 新星超长枪管
      Initial=117，裸枪 60；AS Val 刺客 40，裸枪 21）。
      用 `rangeAbs` 单独存绝对值，不用 rangePct 冒充百分比 ——
      否则 117 会被当成 +117%，与其它枪管不可比。

    ★ Mult_A 与 Addend 从不同时出现（全库校验 0 例），
      所以 rangePct / rangeAbs 不会与累加值双重计分。
    """
    acc = {}
    for e in sol_list or []:
        if not isinstance(e, dict):
            continue
        # ★ 只取「常驻」效果。scope=TacticalEffective 表示「开激光/开手电才生效」，
        #   游戏面板不显示该值，改枪时不应计入（镭射的 +16 操控、+12 腰射属于此类）。
        if e.get("scope") == "TacticalEffective":
            continue
        t = str(e.get("target") or "")
        mod = e.get("modifier")
        val = e.get("value")
        if val is None:
            continue
        if t.startswith("DisplayAttrValues."):
            k = DISPLAY_MAP.get(t.split(".")[1])
            if not k:
                continue
            if mod == "Addend":
                acc[k] = acc.get(k, 0) + val
            elif mod == "Mult_A" and val:
                # ★ 关键修复：累加数值（百分比），而不是写个 0 把 val 丢掉
                acc[k] = acc.get(k, 0) + val * 100
            elif mod == "Initial" and k == "rangePct":
                # 射程的 Initial 是「绝对值替换」，单独存，不能与百分比混用
                acc["rangeAbs"] = val
        elif t == "GMagCapacity" and mod == "Initial":
            acc["mag"] = val
    return {k: v for k, v in acc.items() if v}


def deep_attrs(sol_list):
    """底层参数（供界面展示「射速/垂直后坐/开火回弹」等）。"""
    DEEP_KEYS = {
        "GRateOfFire": "射速", "FireInterval": "射击间隔", "FireCD": "射击冷却",
        "GBullet_Velocity": "枪口初速", "GRange_OnlySpeed": "初速(独立)",
        # ★ ShotDistance 实为「枪声传播距离」：原始数据对应 combat.acoustics.shotDistanceMeters
        #   （基准 500~600m；消音器 ×0.5 / ×0.7 = 把枪声可听距离砍短，是消音优点，
        #    与面板「优势射程(+18%)」无关，切勿当成射程衰减）。
        "ShotDistance": "枪声传播距离",
        "GRecoil_V": "垂直后坐", "GRecoil_H": "水平后坐",
        "GRecoil_V_singleorburst": "垂直后坐(单/点射)",
        "GRecoil_H_singleorburst": "水平后坐(单/点射)",
        "GGunkickV": "枪口上跳V", "GGunkickH": "枪口上跳H",
        "GGunkickSpring": "开火回弹稳定", "GGunkickRandom": "开火随机抖动",
        "GRecoil_VShake": "垂直视野抖动", "GRecoil_HShake": "水平视野抖动",
        "GReload_Time": "换弹时间", "ChangeClipTime": "换弹时间(弹匣)",
        "ChangeClipTimewhenEmpty": "空仓换弹时间",
        "GMovement_ADSSpeed": "开镜移速", "GSpread_ADS": "开镜散布",
        "GMagCapacity": "弹匣容量",
    }
    out = {}
    for e in sol_list or []:
        if not isinstance(e, dict):
            continue
        if e.get("scope") == "TacticalEffective":
            continue                       # 开激光才生效，不计入
        t = str(e.get("target") or "")
        name = DEEP_KEYS.get(t)
        if not name:
            continue
        mod, val = e.get("modifier"), e.get("value")
        if val is None:
            continue
        out.setdefault(name, {})[mod] = val
    return out


FIRE_MODE_CN = {
    "Single": "单发", "Auto": "全自动", "Burst": "爆发",
    "Double": "双发", "Bolt": "栓动", "Semi": "半自动",
}


def fire_mode_cn(modes) -> str:
    """['Single','Auto'] → '单发 / 全自动'"""
    out = []
    for m in modes or []:
        cn = FIRE_MODE_CN.get(str(m))
        if cn and cn not in out:
            out.append(cn)
    return " / ".join(out)


def caliber_of(ammo_ids, items: dict) -> str:
    """从弹药名提取口径：'5.56x45mm RRLP' → '5.56×45mm'

    取第一条弹药的名称，去掉弹种后缀（空格后内容），
    并把 x / X 统一为 ×。
    """
    for aid in (ammo_ids or []):
        nm = items.get(str(aid)) or ""
        if not nm:
            continue
        head = nm.split(" ")[0].strip()
        if not head:
            continue
        head = head.replace("×", "x").replace("X", "x")
        if "x" in head:
            a, b = head.split("x", 1)
            b = "".join(ch for ch in b if ch.isdigit() or ch == ".")
            if a and b:
                return f"{a}×{b}mm"
        return head
    return None


def gun_category(gid: str, name: str) -> str:
    """按 objectID 前缀判类别（DFTTK 未直接给中文类别）。"""
    return GUN_CAT_BY_ID_PREFIX.get(gid[:4], "步枪")


def ballistics_of(build: dict):
    """从 handling.recoilProfiles 的 adsRecoil（枪本体）提取弹道特征。

    返回 {meanY, meanH, spikeY, used, shots, kind}，口径与旧版一致：
      前 30 发，不足取全部；meanY/meanH 为每发均值。
    """
    h = build.get("handling") or {}
    rp = h.get("recoilProfiles") or {}
    key = None
    for k in rp:
        if ":weapon:" in k and "adsRecoil" in k:
            key = k
            break
    if not key:
        return None
    prof = rp[key]

    def seg_len(name):
        seg = prof.get(name) or {}
        return max(len(seg.get("verticalValues") or []),
                   len(seg.get("horizontalValues") or []))

    cf = seg_len("continuousFire")
    continuous = cf >= 2
    name = "continuousFire" if continuous else max(("singleShot", "loop"),
                                                   key=lambda n: (seg_len(n), n == "singleShot"))
    seg = prof.get(name)
    if not seg:
        return None
    vv = seg.get("verticalValues") or []
    hv = seg.get("horizontalValues") or []
    if not vv and not hv:
        return None
    vs = seg.get("verticalScale", 1) or 1
    hs = seg.get("horizontalScale", 1) or 1
    CAP = 30
    nv, nh = min(len(vv), CAP), min(len(hv), CAP)
    v_inc = [vv[i] * vs for i in range(nv)]
    h_inc = [abs(hv[i]) * hs for i in range(nh)]
    meanY = round(sum(v_inc) / nv, 3) if nv else None
    meanH = round(sum(h_inc) / nh, 3) if nh else None
    spike = round(max(v_inc) / (sum(v_inc) / nv), 3) if (nv and sum(v_inc) > 0) else None
    return {
        "kind": name,
        "shots": max(len(vv), len(hv)),
        "continuous": continuous,
        "meanY": meanY if continuous else None,
        "meanH": meanH if continuous else None,
        "spikeY": spike if continuous else None,
        "used": nv if continuous else 0,
        "verticalValues": [round(x, 3) for x in vv],
        "horizontalValues": [round(x, 3) for x in hv],
        "verticalScale": vs,
        "horizontalScale": hs,
    }


def load_procon():
    """官方 catalog 的 advantages/disadvantages 文案。

    ★ DFTTK 完全没有 pro/con 文案（只有数值），而页面需要它做特性筛选
      （消音/消焰/枪口初速/伤害等）。官方文案本身是准确的（只有数值错），
      所以这里只取文案，数值一律用 DFTTK。
    """
    acc = load("catalog/accessories.json") or []
    out = {}
    for a in acc:
        oid = str(a.get("objectID"))
        pro = a.get("advantages") or []
        con = a.get("disadvantages") or []
        if pro or con:
            out[oid] = (pro, con)
    return out


def build_one(gid: str, items: dict, prices: dict, market: dict, boxes: dict,
              procon: dict | None = None):
    raw = load(f"dfttk/raw/{gid}.json")
    if not raw:
        return None
    combat = raw.get("combat") or {}
    build = raw.get("build") or {}
    sel = raw.get("selection") or {}
    disp = sel.get("display") or {}
    dmg = combat.get("damage") or {}
    bul = combat.get("bullet") or {}
    ammo = combat.get("ammunition") or {}
    fc = combat.get("fireControl") or {}
    tm = combat.get("timings") or {}
    attrs0 = combat.get("attributes") or {}
    dav = attrs0.get("displayAttrValues") or {}

    name = items.get(gid) or gid

    # ---- 裸枪弹匣容量 ----
    # ★ combat.ammunition.clipCapacity 是「装默认弹匣后」的值（AKS-74U=30），
    #   裸枪真实容量在默认弹匣的 GMagCapacity.Initial（=20）。
    asm0 = build.get("assembly") or {}
    coup0 = (asm0.get("coupling") or {}).get(gid) or {}
    base_mag = None
    for r in (coup0.get("rules") or []):
        if str(r.get("targetSocketId")) not in ("5", "12"):
            continue
        if r.get("mountPolicy") != "default":
            continue
        for e in (build.get("effectsByItemId") or {}).get(str(r.get("mountedItemId")), []):
            if str(e.get("target")) == "GMagCapacity" and e.get("modifier") == "Initial":
                base_mag = e.get("value")
        if base_mag is not None:
            break

    # ---- 枪械 12 项显示属性 ----
    def dv(n):
        v = dav.get(n)
        return v if v is not None else None
    attrs = {
        "基础伤害": dmg.get("baseDamage"),
        "护甲伤害": dmg.get("baseArmorDamage"),
        "优势射程": dv("2"),
        "后坐力控制": dv("3"),
        "腰际射击精度": dv("4"),
        "操控速度": dv("5"),
        "武器稳定性": dv("6"),
        "枪口初速": int(round((bul.get("initialSpeedCmPerSecond") or 0) / 100)) or None,
        "射速": int(round(60 / fc["fireIntervalSeconds"])) if fc.get("fireIntervalSeconds") else None,
        "弹匣容量": base_mag if base_mag is not None else ammo.get("clipCapacity"),
        "换弹时间": tm.get("reloadSeconds"),
        "开火模式": fire_mode_cn(fc.get("supportedModes")) or None,
        "口径": caliber_of(sel.get("ammoItemIds"), items),
    }
    attrs = {k: v for k, v in attrs.items() if v is not None}

    # ---- 槽位 ----
    # ★ 完整适配表在 build.assembly（29+ provider / 全槽位）；
    #   selection 只是该枪直连的裁剪版（约 6 个 provider），会丢护木解锁的槽。
    asm = build.get("assembly") or {}
    sp = asm.get("socketProviders") or sel.get("socketProviders") or {}
    coup_all = asm.get("coupling") or sel.get("coupling") or {}
    coup = coup_all.get(gid) or {}
    rules = coup.get("rules") or []
    self_slots, providers, forced, always = [], {}, [], []
    for pid, v in sp.items():
        sockets = {}
        for s in (v.get("sockets") or []):
            sid = str(s.get("socketId"))
            sockets[sid] = [str(x) for x in (s.get("optionItemIds") or [])]
        if sockets:
            providers[str(pid)] = sockets
    for r in rules:
        sid = str(r.get("targetSocketId"))
        iid = str(r.get("mountedItemId"))
        pol = r.get("mountPolicy")
        cond = r.get("condition") or {}
        if pol == "default":
            always.append({"slot": sid, "item": iid, "cond": {"type": "always"}})
        elif pol == "forced":
            forced.append({"trigger": str(cond.get("itemIds", [None])[0]), "slot": sid, "item": iid})
    # selfSlots：枪本体直接提供的槽
    for pid, sockets in providers.items():
        if pid == gid:
            self_slots = sorted(sockets.keys(), key=int)

    # ---- 配件候选 ----
    # ★ 必须把「枪本体槽位」+「所有配件 provider」+「forced 强制件」三者并集，
    #   否则槽位只有枪管/枪口这类直连槽，护木解锁的槽（8/17/19/20/32…）全丢。
    slot_opts = {}
    for pid, sockets in providers.items():
        for sid, ids in sockets.items():
            slot_opts.setdefault(str(sid), set()).update(str(x) for x in ids)
    # forced 规则的件也是合法候选
    for r in rules:
        slot_opts.setdefault(str(r.get("targetSocketId")), set()).add(str(r.get("mountedItemId")))

    eff_by_item = build.get("effectsByItemId") or {}
    slots = {}
    for sid, ids in sorted(slot_opts.items(), key=lambda x: int(x[0])):
        opts = []
        for oid in sorted(ids, key=int):
            meta = disp.get(oid) or {}
            if meta.get("sel") is False:
                continue                      # 内部件
            oname = items.get(oid)
            if not oname or oname.startswith("内部配件"):
                continue
            price = prices.get(oid)
            if price is None:
                continue                      # 无价格 = 玩家买不到
            e = {"objectID": int(oid), "name": oname, "price": price}
            if market.get(oid) is not None:
                e["priceM"] = market[oid]
            da = display_attrs(eff_by_item.get(oid) or [])
            for k in ("recoil", "control", "stable", "hip", "rangePct", "rangeAbs", "mag"):
                if da.get(k):
                    e[k] = da[k]
            dp = deep_attrs(eff_by_item.get(oid) or [])
            if dp:
                e["deep"] = dp
            if procon:
                pc = procon.get(oid)
                if pc:
                    if pc[0]:
                        e["pro"] = pc[0]
                    if pc[1]:
                        e["con"] = pc[1]
            if meta.get("cat"):
                e["cat"] = meta["cat"]
            if meta.get("rarity"):
                e["rarity"] = meta["rarity"]
            if meta.get("img"):
                e["img"] = meta["img"]
            opts.append(e)
        if opts:
            slots[sid] = {"name": SLOT_CN.get(sid) or CAT_CN.get(_slot_cat(disp, opts)) or ("槽" + sid),
                          "options": opts}

    doc = {
        "objectID": int(gid),
        "name": name,
        "category": gun_category(gid, name),
        "price": prices.get(gid),
        "priceM": market.get(gid),
        "attrs": attrs,
        "slots": slots,
        "unlock": {"selfSlots": self_slots, "providers": providers,
                   "forced": forced, "always": always},
        "extraOccupancy": asm.get("extraOccupancy") or sel.get("extraOccupancy") or {},
        "ballistics": ballistics_of(build),
        "_meta": {"source": "dfttk v3 (combat/build/selection, mode=sol)",
                  "dataVersion": None},
    }
    return doc


def _slot_cat(disp, opts):
    """从槽内候选推断槽位名（取第一个有 cat 的配件）。"""
    for o in opts:
        c = o.get("cat")
        if c:
            return c
    return None


def main():
    only = sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("--") else None
    items = load("dfttk/items.json") or {}
    if not items:
        print("! 缺少 data/dfttk/items.json，请先运行 tools/fetch_dfttk.py")
        return 1
    mo = load("price/moligod.json") or {}
    prices = mo.get("prices") or {}
    mkt = (load("price/market.json") or {}).get("prices") or {}
    boxes = {}
    for oid, m in (mo.get("meta") or {}).items():
        if m.get("width") and m.get("length"):
            boxes[str(oid)] = [m["width"], m["length"]]

    procon = load_procon()
    print(f"官方文案 {len(procon)} 条（仅 pro/con，数值不用）")
    files = sorted(glob.glob(os.path.join(DATA, "dfttk", "raw", "*.json")))
    if only:
        files = [f for f in files if os.path.basename(f).startswith(only)]
    n = 0
    for f in files:
        gid = os.path.basename(f)[:-5]
        doc = build_one(gid, items, prices, mkt, boxes, procon)
        if not doc:
            continue
        out = os.path.join(DATA, "guns", f"{gid}.json")
        with open(out, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, ensure_ascii=False, indent=1)
        n += 1
        print(f"  {doc['name'][:22]:24s} 槽 {len(doc['slots']):2d}  "
              f"候选 {sum(len(s['options']) for s in doc['slots'].values()):4d}")

    print(f"\n生成 {n} 把枪 → data/guns/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
