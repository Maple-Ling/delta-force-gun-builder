#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
生成网页版改枪工具（单文件 HTML，双击即用）。

把 data/guns/*.json 精简后内嵌进 HTML，包含：
  - 68 把枪的价格与属性
  - 每把枪各槽位的可选配件（价格 + 属性增量）
  - 解锁依赖（配件解锁配件）

求解在浏览器端用 JS 完成（单文件、零依赖、双击即用）。

用法
----
  python tools/build_html.py
  → 生成 web/index.html
"""
from __future__ import annotations

import json
import os
import glob
import io
import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
OUT = os.path.join(ROOT, "web", "index.html")

# 镭射类配件关键词（与 JS 侧 LASER_KW 保持一致）。
# 镭射的「腰际射击精度」是隐性加成：游戏面板不显示、需开激光才生效、多件不叠加，
# 因此生成数据时直接不写入 hip 字段，下游（求解 / 约束 / 展示）就不会再看到它。
LASER_KW = ("激光镭指", "战术手电", "战术灯")


def _dfttk_raw_files():
    """data/dfttk/raw/*.json —— 唯一数值源（tools/fetch_dfttk.py 产出）。"""
    return sorted(glob.glob(os.path.join(DATA, "dfttk", "raw", "18*.json")))


def load_optics() -> dict:
    """从 DFTTK build 提取所有配件的固有倍率（opticProfile.magnifications）。

    返回 {objectID(str): [倍率...]}，仅含有该字段的配件。
    用于瞄具下拉按倍率升序排列（变倍镜取最小倍率）。

    ★ 数据源：data/dfttk/raw/<gid>.json 的 build.parts（已取代旧 data/build/）。
    """
    mag: dict[str, set] = {}
    for f in _dfttk_raw_files():
        try:
            with open(f, encoding="utf-8") as fh:
                d = (json.load(fh).get("build") or {})
        except (OSError, json.JSONDecodeError):
            continue
        for pid, p in (d.get("parts") or {}).items():
            op = p.get("opticProfile")
            if not op:
                continue
            vals = op.get("magnifications") or []
            if op.get("defaultMagnification") is not None:
                vals = list(vals) + [op["defaultMagnification"]]
            if vals:
                mag.setdefault(str(pid), set()).update(x for x in vals if x)
    return {k: sorted(v) for k, v in mag.items()}


# ---------------------------------------------------------------- 精校（tune）
# 内部属性ID -> (游戏内显示名, 是否取反)
#   取反：曲线 y>0 = 「原始量 +y」。原始量若「越小越好」(抖动/时间/后坐倍率) 则显示 -y。
TUNE_TARGET_MAP = {
    "GRecoil_V":                ("额外后坐力控制",     True),
    "GRecoil_H":                ("额外后坐力控制",     True),
    "GBreathScale":             ("瞄准时呼吸稳定性",   True),
    "GGunkickRandom":           ("开火时武器稳定性",   True),
    "GGunkickSpring":           ("开火时武器稳定性",   True),
    "GAiming_ADSTime":          ("举镜瞄准速度",       True),
    "AimMoveGunSway":           ("瞄准时移动稳定",     True),
    "GMovement_ADSSpeed":       ("瞄准时移动速度",     False),
    "GBullet_Velocity":         ("枪口初速",           False),
    "ScopeCameraTuneDistance":  ("镜内视野距离",       None),
    "ScopeZoomTuneRate":        ("缩放倍率",           None),
    "ParallelBulletAimOffsetCm": ("弹道偏移",          None),
}
# 曲线设计值 -> 游戏面板值的修正系数（按实测标定）
#   开火时武器稳定性 0.04 -> 3.84%   举镜瞄准速度 0.05 -> 4.80%
TUNE_GAME_FACTOR = {
    "开火时武器稳定性": 0.96,
    "举镜瞄准速度": 0.96,
}


def _fmt_num(v) -> str:
    return "%g" % round(float(v), 2)


def _tune_unit(unit, mn, mx, step) -> str:
    """维度名后面的那一小段：±50g / ±4格 / ±10毫米"""
    if unit in ("g", "毫米") and mn is not None and mx is not None:
        return "±%s%s" % (_fmt_num(max(abs(mn), abs(mx))), unit)
    if unit == "格":
        if mn is not None and mx is not None and step:
            return "±%s格" % _fmt_num((mx - mn) / step / 2)   # 单侧格数
        return "格"
    return unit or ""


def build_tune_db() -> dict:
    """配件 objectID -> [{dim,u,range,items:[{attr,v}]}]，供前端显示「能怎么精校」

    ★ 数据源：data/dfttk/raw/<gid>.json 的 build（已取代旧 data/build/）。
    """
    db = {}
    for f in _dfttk_raw_files():
        try:
            with open(f, encoding="utf-8") as fh:
                d = (json.load(fh).get("build") or {})
        except (OSError, json.JSONDecodeError):
            continue
        parts, tunes, curves = d.get("parts") or {}, d.get("tunes") or {}, d.get("curves") or {}
        for pid, p in parts.items():
            key = str(pid)
            if key in db:
                continue
            rows = []
            for tid in (p.get("tuneIds") or []):
                t = tunes.get(tid)
                if not t:
                    continue
                lab, rng = t.get("labels") or {}, t.get("range") or {}
                dim = (lab.get("mainLocId") or "").replace("authoring:", "")
                unit = (lab.get("unitLocId") or "").replace("authoring:", "")
                if not dim:
                    continue
                av = (t.get("availability") or {}).get("default") or {}
                mn = av.get("min", rng.get("minValue"))
                mx = av.get("max", rng.get("maxValue"))
                st = av.get("step", rng.get("step"))
                seen = {}
                for fn in (t.get("functions") or []):
                    info = TUNE_TARGET_MAP.get(fn.get("target"))
                    if not info:
                        continue
                    attr, invert = info
                    pts = ((curves.get(fn.get("curveId")) or {}).get("points")) or []
                    if not pts:
                        continue
                    if invert is None:
                        seen[attr] = {"attr": attr, "v": None}
                        continue
                    # ★ 必须同时取「左拉端」和「右拉端」，不能只取右端。
                    #   ── 问题：早期用 `max(pts, key=inputValue)` 只取滑块右端（input=+50），
                    #      于是「左拉」的数值完全丢失 —— 左拉也是 + 而不是 -。
                    #      实测 416实用后握把「配重」：
                    #         input=-50 → output=+0.06（左拉：垂直/水平后坐变差 6%）
                    #         input=+50 → output=-0.06（右拉：后坐改善 6%）
                    #      旧代码只取 +50 → 显示「额外后坐力控制 +6」，
                    #      用户以为左右拉都是 +6，实际上左拉是 -6（变差）。
                    #   ── 修法：取两端极值，按绝对值大者决定展示幅度，
                    #      同时保留两端符号，由前端渲染成「左 -6% / 右 +6%」。
                    lo = min(pts, key=lambda q: q.get("inputValue", 0))
                    hi = max(pts, key=lambda q: q.get("inputValue", 0))
                    ylo = lo.get("outputValue") or 0
                    yhi = hi.get("outputValue") or 0
                    vlo = round((-ylo if invert else ylo) * 100 * TUNE_GAME_FACTOR.get(attr, 1.0), 2)
                    vhi = round((-yhi if invert else yhi) * 100 * TUNE_GAME_FACTOR.get(attr, 1.0), 2)
                    cand = {"attr": attr, "v": vhi, "vlo": vlo, "vhi": vhi}
                    if attr in seen and seen[attr].get("v") is not None:
                        if abs(vhi) > abs(seen[attr]["v"]):
                            seen[attr] = cand
                    else:
                        seen[attr] = cand
                if not seen:
                    continue
                gn = None
                if unit == "格" and mn is not None and mx is not None and st:
                    gn = (mx - mn) / st / 2
                items = sorted(seen.values(),
                               key=lambda x: (x["v"] is None, x["v"] if x["v"] is not None else 0))
                rows.append({
                    "_n": gn,
                    "dim": dim,
                    "u": _tune_unit(unit, mn, mx, st),
                    "range": ("%s~%s" % (_fmt_num(rng.get("minValue")), _fmt_num(rng.get("maxValue"))))
                             if rng.get("minValue") is not None else "",
                    "items": items,
                })
            if rows:
                # ★ 保留游戏内的原始维度顺序（tuneIds 的声明顺序），不再按格数重排。
                #   ── 问题：早期按「格数升序」重排，与游戏内上下顺序不一致。
                #      实测 24 个配件受影响，例如「枢机稳固枪托」：
                #        原始（=游戏内）: 托腮板安装位置(3格) → 托垫安装位置(2格)
                #        旧代码重排后:   托垫安装位置(2格) → 托腮板安装位置(3格)  ← 上下颠倒
                #      用户在网页上看到的顺序与游戏里对不上，照着重调就调错。
                #   ── 现在：严格按 tuneIds 的声明顺序输出（即游戏内顺序）。
                for r in rows:
                    r.pop("_n", None)
                db[key] = rows
    return db


def load_dates() -> dict:
    """读取价格数据的抓取日期，注入页面。

    ★ 早期页面把「数据日期」硬编码成 "2026-10-10"，而实际：
        官方均价 data/price/latest.json 的 date
        第三方市场价 data/price/market.json 的 priceVersion
       两者分别抓于不同日期（官方常更旧），硬编码会让用户
       以为数据比实际新。现在构建时从文件读，页面显示两个日期。
    """
    out = {"official": "", "market": "", "moligod": "",
           "moligodSnapshot": "", "moligodFetchedAt": "", "moligodTtl": 0}
    try:
        with open(os.path.join(DATA, "price", "latest.json"), encoding="utf-8") as f:
            out["official"] = (json.load(f).get("date") or "").strip()
    except (OSError, json.JSONDecodeError):
        pass
    try:
        with open(os.path.join(DATA, "price", "market.json"), encoding="utf-8") as f:
            v = (json.load(f).get("priceVersion") or "").strip()
            out["market"] = v[:10] if v else ""
    except (OSError, json.JSONDecodeError):
        pass
    try:
        with open(os.path.join(DATA, "price", "moligod.json"), encoding="utf-8") as f:
            doc = json.load(f)
        # ★ 快照时刻要精确到分钟：moligod 的快照每 5 分钟（ttl=300）才刷新一次，
        #   只显示到「天」会让人以为数据是当天最新的（实际可能滞后几分钟到几小时）。
        #   优先取 meta 里 last_update 的最大值（本身就是本地时间字符串，如 "2026-11-18 18:14"）。
        ups = [m.get("upd") for m in (doc.get("meta") or {}).values()
               if m.get("upd") and m.get("upd") != "N/A"]
        if ups:
            out["moligod"] = max(ups)
        else:
            g = (doc.get("generatedAt") or "").strip()
            if g:
                try:
                    dt = datetime.datetime.fromisoformat(g.replace("Z", "+00:00"))
                    out["moligod"] = dt.astimezone().strftime("%Y-%m-%d %H:%M")
                except ValueError:
                    out["moligod"] = g[:10]

        # ★ 新增：把「快照生成时刻」与「本地抓取时刻」分开暴露。
        #
        #   背景（用户反馈）：08:58 的定时任务确实执行了（lastCode=0），
        #   但页面上只看到「08:54」——因为 moligod 服务端快照有 300 秒 TTL，
        #   08:55 生成的那份快照要到 09:00 才换，08:58 抓到的还是同一份。
        #   用户无法区分「任务没跑」与「任务跑了但源没换数据」。
        #   现在同时给出三个时间，语义一目了然：
        #     moligodSnapshot  = 服务端快照生成时刻（数据本身有多新）
        #     moligodFetchedAt = 本地文件写入时刻（我们什么时候去抓的）
        #     moligodTtl       = 快照有效期（秒）
        g = (doc.get("generatedAt") or "").strip()
        if g:
            try:
                dt = datetime.datetime.fromisoformat(g.replace("Z", "+00:00"))
                out["moligodSnapshot"] = dt.astimezone().strftime("%Y-%m-%d %H:%M:%S")
            except ValueError:
                out["moligodSnapshot"] = g[:19]
        try:
            out["moligodTtl"] = int(doc.get("ttl") or 0)
        except (TypeError, ValueError):
            out["moligodTtl"] = 0
        # 本地文件 mtime = 我们最后一次成功写入（即最后一次抓取）的时刻
        try:
            mt = os.path.getmtime(os.path.join(DATA, "price", "moligod.json"))
            out["moligodFetchedAt"] = datetime.datetime.fromtimestamp(mt).strftime(
                "%Y-%m-%d %H:%M:%S")
        except OSError:
            out["moligodFetchedAt"] = ""
        # 特勤处制造的抓取时刻（与价格同批抓，但单独一个文件）
        try:
            _sp = os.path.join(DATA, "moligod", "special_ops.json")
            out["specialOpsAt"] = datetime.datetime.fromtimestamp(
                os.path.getmtime(_sp)).strftime("%Y-%m-%d %H:%M:%S")
        except OSError:
            out["specialOpsAt"] = ""
    except (OSError, json.JSONDecodeError):
        pass
    return out


def load_prices() -> dict:
    """构建时加载三份价格源，统一按 objectID 注入页面。

    ★ 为何不再依赖 data/guns/*.json 里的 priceMo / priceM：
      那两个字段是 merge_moligod.py / build_guns2.py 写的**易失副本**。
      admin 的「更新属性」会跑 build_guns2.py，它只写 price / priceM，
      不写 priceMo —— 于是完整重建后 moligod 现价全丢，页面默认价格源
      「交易行现价」静默回退到第三方市场价。
      同时「仅更新价格」只改 data/price/，不改 data/guns/，
      页面里嵌的价格根本不会变。

    现在价格只以 data/price/ 为单一真相源：
      official = price/latest.json   （官方成交均价 avgPrice）
      market   = price/market.json   （第三方快照）
      moligod  = price/moligod.json  （交易行当前最低挂单价）
    返回 {prices:{official,market,moligod}, boxes:{oid:[w,l]}}
    """
    out = {"official": {}, "market": {}, "moligod": {}, "boxes": {}, "noquote": set()}
    try:
        with open(os.path.join(DATA, "price", "latest.json"), encoding="utf-8") as f:
            out["official"] = json.load(f).get("prices") or {}
    except (OSError, json.JSONDecodeError):
        pass
    try:
        with open(os.path.join(DATA, "price", "market.json"), encoding="utf-8") as f:
            out["market"] = json.load(f).get("prices") or {}
    except (OSError, json.JSONDecodeError):
        pass
    try:
        with open(os.path.join(DATA, "price", "moligod.json"), encoding="utf-8") as f:
            doc = json.load(f)
        out["moligod"] = doc.get("prices") or {}
        for oid, m in (doc.get("meta") or {}).items():
            w, l = m.get("width"), m.get("length")
            if w and l:
                out["boxes"][str(oid)] = [w, l]
            # 交易行无真实挂单（upd=N/A）→ 记为不可购买，见 build_ammo
            if m.get("upd") in (None, "N/A"):
                out["noquote"].add(str(oid))
    except (OSError, json.JSONDecodeError):
        pass
    return out


def _num(v):
    """价格字段转数值；无效 / 空 / "0" 一律返回 None（= 无价）。"""
    try:
        n = int(float(v))
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def build_ammo(prices: dict) -> dict:
    """子弹数据（只保留 3 / 4 / 5 级），供页面「子弹价格排序」区块使用。

    返回 {objectID: {n:名称, c:口径, g:等级, po:交易行现价, pm:第三方市场价,
                     u:[可用枪械类型], gs:[可用枪械 id]}}

    ★ u（可用类型）取自 data/catalog/guns.json 的 ammo 引用关系：
      一种子弹被多个类型共用时（如 9x19mm 手枪+冲锋枪、5.56x45 步枪+精确射手+轻机枪）
      会同时出现在多个类型的列表里 —— 这是用户要求的展示方式。
    ★ 已知数据缺口：M1911 的 ammo 列表为空，故 .45 ACP 只被冲锋枪引用；
      这里如实反映数据，不臆造关联。
    """
    ammo_path = os.path.join(DATA, "catalog", "ammo.json")
    guns_path = os.path.join(DATA, "catalog", "guns.json")
    if not (os.path.exists(ammo_path) and os.path.exists(guns_path)):
        return {}
    try:
        with open(ammo_path, encoding="utf-8") as fh:
            ammo = json.load(fh)
        with open(guns_path, encoding="utf-8") as fh:
            guns = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return {}

    use = {}
    gunlist = {}
    for g in guns:
        cat = g.get("category")
        gid = str(g.get("objectID") or "")
        for oid in (g.get("ammo") or []):
            k = str(oid)
            lst = use.setdefault(k, [])
            if cat and cat not in lst:
                lst.append(cat)
            gl = gunlist.setdefault(k, [])
            if gid and gid not in gl:
                gl.append(gid)

    out = {}
    for a in ammo:
        if a.get("grade") not in (3, 4, 5):
            continue
        k = str(a["objectID"])
        e = {"n": a.get("name") or k,
             "c": a.get("caliber") or "",
             "g": a["grade"],
             "u": use.get(k, []),
             "gs": gunlist.get(k, [])}      # gs = 可用枪械 id 列表（点击子弹弹框用）
        po = _num(prices["moligod"].get(k))
        pm = _num(prices["market"].get(k))
        # ★ 交易行无真实挂单（moligod meta.upd == "N/A"）→ 不可购买。
        #   这类条目的 current_price 其实是官方基准价 base_price 的占位值，
        #   实测 22 种子弹从 2026-11-05 起价格一字未变（正常子弹每天都变），
        #   显示成具体价格会误导（用户看到「更新了价格却没变化」）。
        #   故不写 po/pm，只打 na 标志，页面渲染为「不可购买」。
        if k in prices.get("noquote", ()):
            e["na"] = 1
        else:
            if po is not None:
                e["po"] = po
            if pm is not None:
                e["pm"] = pm
        out[k] = e
    return out


def main():
    optics = load_optics()
    prices = load_prices()
    price_stat = {"opt_hit": 0, "opt_miss": 0, "opt_mol": 0}

    def pick(oid):
        """返回 (官方价, 第三方价, moligod价, 格子尺寸)，缺失为 None"""
        k = str(oid)
        return (prices["official"].get(k),
                prices["market"].get(k),
                prices["moligod"].get(k),
                prices["boxes"].get(k))

    guns = {}
    for f in sorted(glob.glob(os.path.join(DATA, "guns", "*.json"))):
        b = os.path.basename(f)
        if b in ("index.json", "deep_base.json", "ballistics_index.json"):
            continue
        with open(f, encoding="utf-8") as fh:
            d = json.load(fh)
        gid = str(d["objectID"])

        slots = {}
        for sid, sv in d["slots"].items():
            opts = []
            for o in sv["options"]:
                _off, _mkt, _mol, _box = pick(o["objectID"])
                # ★ 价格一律以 data/price/ 为准（单一真相源），
                #   不再读 o["price"]/priceM/priceMo 这些易失副本。
                e = {"i": o["objectID"], "n": o["name"],
                     "p": _off if _off is not None else o.get("price")}
                if _mkt is not None:
                    e["pm"] = _mkt
                elif o.get("priceM") is not None:
                    e["pm"] = o["priceM"]
                # moligod 交易行现价（当前最低挂单），缺价时不写
                if _mol is not None:
                    e["po"] = _mol
                # moligod 格子尺寸（交易行占格），用于格子价计算
                if _box:
                    e["bx"] = _box
                if _off is None and _mkt is None and _mol is None:
                    price_stat["opt_miss"] += 1
                else:
                    price_stat["opt_hit"] += 1
                if _mol is not None:
                    price_stat["opt_mol"] += 1
                # ★ 镭射件的「腰际射击精度(hip)」不写入数据。
                #   原因（用户明确要求）：镭射的腰射加成是**隐性**的 ——
                #   游戏里面板根本不显示这个数，只有开激光时才有实际效果，
                #   且多件不叠加。既然游戏里没有对应数值，工具就不该把它当属性算：
                #   既不计入腰射总量、不参与腰射约束，也不在配件行里显示。
                #   （早期只在下游过滤，导致配件行仍显示「腰射+12」，
                #     用户会以为它已计入面板，实际并没有 —— 属误导。）
                _is_laser = any(k in (o["name"] or "") for k in LASER_KW)
                for src, dst in (("recoil", "r"), ("control", "c"),
                                 ("stable", "s"), ("hip", "h"),
                                 ("rangePct", "g"), ("rangeAbs", "ga"), ("mag", "m")):
                    if _is_laser and dst == "h":
                        continue
                    v = o.get(src)
                    if v:
                        e[dst] = v
                if o.get("deep"):
                    e["d"] = o["deep"]
                # ★ 不再内嵌 tune（e["t"]）：它与 TUNE_DB 100% 重复（6322 条一一对应），
                #   却占 1.27 MB（约占 GUNS 数据块的 43%）。
                #   渲染与「可精校项计数」一律改查 TUNE_DB[String(o.i)]。
                #   实测：删除后 68 把枪 × 4 组参数的求解结果完全一致，体积 3.07→1.93 MB。
                if o.get("pro"):
                    e["pro"] = o["pro"]
                if o.get("con"):
                    e["con"] = o["con"]
                # 瞄具固有倍率（用于下拉排序）
                og = optics.get(str(o["objectID"]))
                if og:
                    e["og"] = og
                opts.append(e)
            slots[sid] = {"n": sv["name"], "o": opts}

        u = d["unlock"]
        # extraOccupancy 缩写：{itemId: [占用槽ID...]}，只写非空
        eo = {k: v["occupiedSocketIds"]
              for k, v in (d.get("extraOccupancy") or {}).items()
              if v.get("occupiedSocketIds")}
        _gp, _gm, _gmol, _ = pick(gid)
        guns[gid] = {
            "n": d["name"], "c": d["category"],
            "p": _gp if _gp is not None else d.get("price"),
            "pm": _gm if _gm is not None else d.get("priceM"),
            "po": _gmol,
            "a": d["attrs"],
            **({"amo": d["attrsMo"]} if d.get("attrsMo") else {}),
            "s": slots,
            "u": {"s": u["selfSlots"], "pv": u["providers"], "f": u["forced"],
                  "a": u.get("always") or []},
            **({"eo": eo} if eo else {}),
            "bal": d.get("ballistics"),
        }

    payload = json.dumps(guns, ensure_ascii=False, separators=(",", ":"))
    ammo_payload = json.dumps(build_ammo(prices), ensure_ascii=False, separators=(",", ":"))
    # 特勤处制造：直接透传抓取器的精简结构（已是前端就绪格式）
    try:
        _so_path = os.path.join(DATA, "moligod", "special_ops.json")
        if os.path.exists(_so_path):
            _so = json.load(io.open(_so_path, encoding="utf-8"))
        else:
            _so = {"count": 0, "recipes": [], "places": {}, "generatedAt": None}
    except Exception as _e:
        print(f"    ! 特勤处制造数据读取失败：{_e}")
        _so = {"count": 0, "recipes": [], "places": {}, "generatedAt": None}
    craft_payload = json.dumps(_so, ensure_ascii=False, separators=(",", ":"))
    # 军需兑换：配方来自 moligod ammo-exchange，利润在构建时用交易行现价实时计算
    try:
        _ax_path = os.path.join(DATA, "moligod", "ammo_exchange.json")
        _ax_raw = json.load(io.open(_ax_path, encoding="utf-8")) if os.path.exists(_ax_path) else {"items": []}
    except Exception as _e:
        print(f"    ! 军需兑换配方读取失败：{_e}")
        _ax_raw = {"items": []}
    _mol = prices["moligod"]
    _ax_items = []
    for _e in (_ax_raw.get("items") or []):
        _up = _num(_mol.get(str(_e.get("oid"))))
        if _up is None:
            continue
        _cost = 0; _mats = []; _ok = True
        for _m in (_e.get("mat") or []):
            _mp = _num(_mol.get(str(_m.get("oid"))))
            if _mp is None:
                _ok = False; break
            _cost += _mp * (_m.get("c") or 1)
            _mats.append({"n": _m.get("n"), "c": _m.get("c"), "p": _mp})
        if not _ok:
            continue
        _rev = _up * (_e.get("oc") or 0)
        _fee = round(_rev * 0.13)
        _ax_items.append({
            "i": _e.get("i"), "ex": _e.get("ex"), "n": _e.get("n"),
            "mt": _e.get("mt"), "dep": _e.get("dep"), "cat": _e.get("cat"),
            "oc": _e.get("oc"), "oid": _e.get("oid"),
            "out": _up, "rev": _rev, "cost": _cost, "fee": _fee,
            "profit": _rev - _fee - _cost, "mat": _mats,
        })
    _ax = {"count": len(_ax_items), "items": _ax_items, "generatedAt": None}
    ammo_ex_payload = json.dumps(_ax, ensure_ascii=False, separators=(",", ":"))
    tune_db = build_tune_db()
    tune_payload = json.dumps(tune_db, ensure_ascii=False, separators=(",", ":"))

    _manual_path = os.path.join(DATA, "ballistic_manual.json")
    try:
        manual = json.load(io.open(_manual_path, encoding="utf-8")) if os.path.exists(_manual_path) else {}
    except Exception:
        manual = {}
    manual_payload = json.dumps(manual, ensure_ascii=False, separators=(",", ":"))
    dates = load_dates()
    dates_payload = json.dumps(dates, ensure_ascii=False, separators=(",", ":"))
    # 版本改动记录（按日期折叠）
    clog_path = os.path.join(DATA, "changelog", "changelog.json")
    try:
        clog = json.load(io.open(clog_path, encoding="utf-8")) if os.path.exists(clog_path) else {"entries": []}
    except Exception:
        clog = {"entries": []}
    clog_payload = json.dumps(clog, ensure_ascii=False, separators=(",", ":"))
    html = (TEMPLATE.replace("/*__DATA__*/", payload)
                    .replace("/*__AMMO__*/", ammo_payload)
                    .replace("/*__CRAFT__*/", craft_payload)
                    .replace("/*__AMMO_EX__*/", ammo_ex_payload)
                    .replace("/*__TUNE__*/", tune_payload)
                    .replace("/*__MANUAL__*/", manual_payload)
                    .replace("/*__CLOG__*/", clog_payload)
                    .replace("/*__DATES__*/", dates_payload))
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"生成 {OUT}  ({os.path.getsize(OUT)/1024/1024:.2f} MB, {len(guns)} 把枪)")
    print(f"    子弹价格数据 {len(json.loads(ammo_payload))} 种（3/4/5 级）")
    # ★ 不要把嵌套引号的 f-string 写在 print 里：Python 3.11 及以下不允许
    #   f-string 内部复用同类引号（PEP 701 是 3.12 才放宽），会直接 SyntaxError。
    #   本机 3.13 能过、NAS 3.11 报错，曾导致「只刷价格」任务在最后一步崩溃。
    _so_parts = []
    for _k, _v in (_so.get("places") or {}).items():
        _n = sum(1 for _r in _so.get("recipes", []) if _r["place"] == _k)
        _so_parts.append("%s%d" % (_v, _n))
    _so_desc = "、".join(_so_parts)
    print("    特勤处制造 %d 条配方（%s）" % (_so.get("count", 0), _so_desc))
    print(f"    瞄具倍率数据 {len(optics)} 条")
    print(f"    价格覆盖率 配件 {price_stat['opt_hit']}/"
          f"{price_stat['opt_hit']+price_stat['opt_miss']}"
          f"（其中 moligod 交易行 {price_stat['opt_mol']} 件）")
    print(f"    精校数据 {len(tune_db)} 个配件 / {sum(len(v) for v in tune_db.values())} 条")
    print(f"    手工弹道标定 {len(manual)} 把" + ("" if manual else "（未标定，先用数据推算）"))
    print(f"    数据日期 交易行 {dates.get('moligod') or '—'} / "

          f"市场价 {dates.get('market') or '—'}")



TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>无界·三角洲行动</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:-apple-system,"Microsoft YaHei",sans-serif;background:var(--u-bg);color:var(--u-text);
     font-size:14px;line-height:1.6}
.wrap{max-width:1080px;margin:0 auto;padding:18px 14px 56px}
h1{font-size:20px;font-weight:600;margin-bottom:4px}
.sub{color:var(--u-dim);font-size:12px;margin-bottom:18px}
.card{background:var(--u-card-a);border:1px solid var(--u-cbd);border-radius:10px;padding:16px;margin-bottom:14px}
.card h2{font-size:14px;font-weight:600;margin-bottom:12px;color:var(--u-text)}
.row{display:grid;gap:10px 12px;align-items:start;
  grid-template-columns:repeat(auto-fill,minmax(154px,1fr))}
.f{display:flex;flex-direction:column;gap:5px;min-width:0;
  height:100%;justify-content:flex-start}
.f > label{line-height:16px;margin-bottom:0}
.f > *:not(label){flex:0 0 auto}
/* 提示文字不撑高行：绝对定位到输入框下方不影响对齐 */
.f .budget-hint{position:static;margin-top:2px;min-height:15px;line-height:15px}
.f > label{font-size:11.5px;color:var(--u-dim);white-space:nowrap;
  overflow:hidden;text-overflow:ellipsis}
label{font-size:12px;color:var(--u-dim)}
select,input{background:var(--u-input);border:1px solid var(--u-ibd);color:var(--u-text);
  padding:7px 10px;border-radius:6px;font-size:13px;outline:none;font-family:inherit}
select:focus,input:focus{border-color:var(--u-accent)}
input[type=number]{width:100%}
.numbox{display:flex;gap:5px;align-items:center;min-width:0}
.numbox input{flex:1 1 auto;min-width:0}
.reset-zero{flex:0 0 auto;width:32px;height:34px;padding:0;font-size:14px;
  background:var(--u-tag-bg);color:var(--u-tag-fg);border:1px solid var(--u-tag-bd);
  box-shadow:none;font-weight:400}
button{background:var(--u-accent);border:none;color:var(--u-accent-fg);padding:9px 20px;border-radius:6px;
  font-size:14px;cursor:pointer;font-weight:500;font-family:inherit}
button:hover{background:var(--u-accent-d)}
button.sec{background:var(--u-ibd)}
button.sec:hover{background:var(--u-tag-bd)}
.stats{display:grid;gap:7px;
  grid-template-columns:repeat(auto-fill,minmax(112px,1fr))}
.stat{background:var(--u-input);border:1px solid var(--u-line);border-radius:8px;padding:10px 12px}
.stat .k{font-size:11px;color:var(--u-dim)}
.stat .v{font-size:19px;font-weight:600;margin-top:2px}
.stat .v.dmg{color:var(--u-dmg)}
.stat .v.txt{font-size:13.5px;font-weight:500;line-height:1.5}
.pos{color:var(--u-pos)}.neg{color:var(--u-neg)}.neu{color:var(--u-text)}
/* 优化目标值：高亮突出 */
.goalv{background:var(--u-goal-bg);color:var(--u-goal-fg);padding:2px 8px;border-radius:4px;
  font-weight:600;font-size:13px}
/* 衰减表 */
.atten{margin-top:12px;background:var(--u-input);border:1px solid var(--u-line);
  border-radius:8px;padding:10px 14px}
.atten-t{font-size:13px;color:var(--u-text);margin-bottom:8px}
.attentab{width:100%;border-collapse:collapse;font-size:12px}
.attentab th,.attentab td{padding:5px 8px;text-align:left;border-bottom:1px solid var(--u-line)}
.attentab th{color:var(--u-dim);font-weight:500}
.attentab b{color:var(--u-warn-fg)}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{padding:7px 9px;text-align:left;border-bottom:1px solid var(--u-line)}
th{color:var(--u-dim);font-weight:500;font-size:12px}
tr:hover td{background:var(--u-tag-bg)}
.slot{color:var(--u-dim);font-size:12px}
.tag{display:inline-block;padding:1px 6px;border-radius:4px;font-size:11px;
  background:var(--u-line);color:var(--u-dim);margin-left:4px}
.sol{border:1px solid var(--u-cbd);border-radius:10px;margin-bottom:12px;overflow:hidden}
.sol-h{background:var(--u-card-a);padding:12px 16px;display:flex;justify-content:space-between;
  align-items:center;flex-wrap:wrap;gap:10px}
.sol-b{padding:4px 16px 14px}
.sol-t{font-weight:600}
.badge{background:var(--u-accent);color:var(--u-accent-fg);padding:2px 8px;border-radius:4px;font-size:11px}
.warn{background:var(--u-warn-bg);border:1px solid var(--u-warn-bd);color:var(--u-warn-fg);padding:10px 12px;
  border-radius:6px;font-size:12px;margin-bottom:12px}
.hint{color:var(--u-dim);font-size:12px;margin-top:6px}
.empty{color:var(--u-dim);text-align:center;padding:30px}
/* 无解时的「最省可行方案价格」卡片 */
.cheapest{background:var(--u-warn-bg);border:1px solid var(--u-warn-bd);
  border-left:3px solid var(--u-warn-fg);border-radius:10px;padding:12px 14px;margin:10px 0}
.cheapest.warn2{background:var(--u-tag-bg);border-color:var(--u-tag-bd);
  border-left-color:var(--u-dim);color:var(--u-tag-fg)}
.cheap-t{font-size:14px;color:var(--u-text);line-height:1.7}
.cheap-t b{font-size:19px;color:var(--u-warn-fg);font-variant-numeric:tabular-nums}
.cheapest.warn2 .cheap-t b{color:var(--u-tag-fg)}
.cheap-sub{font-size:12px;color:var(--u-dim);margin-left:4px}
.cheap-d{font-size:12.5px;color:var(--u-dim);margin-top:6px;line-height:1.6}
.cheap-d b{color:var(--u-text)}
.cheap-d b.lack{color:var(--u-neg);font-variant-numeric:tabular-nums}
.dt{display:inline-block;padding:1px 5px;border-radius:3px;font-size:11px;
  background:var(--u-tag-bg);border:1px solid var(--u-line);margin:1px 2px 1px 0;white-space:nowrap}
.dt.pos{color:var(--u-pos);border-color:var(--u-bal-bd)}
.dt.neg{color:var(--u-neg);border-color:var(--u-neg)}
.dt.neu{color:var(--u-dim)}
.deep{line-height:1.9}
.tag.sil{background:var(--u-goal-bg);color:var(--u-goal-fg)}
.legend{display:flex;gap:14px;flex-wrap:wrap;font-size:12px;color:var(--u-dim);margin-top:8px}
.legend b{color:var(--u-text)}
.sorts{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin:10px 0 12px}
.sorts span.slabel{font-size:13px;color:var(--u-dim)}
.sorts button{cursor:pointer;padding:5px 14px;border-radius:6px;border:1px solid var(--u-ibd);
  background:var(--u-tag-bg);color:var(--u-text);font-size:13px}
.sorts button:hover{border-color:var(--u-accent);color:var(--u-accent)}
.sorts button.active{background:var(--u-accent);border-color:var(--u-accent);color:var(--u-accent-fg)}
.footer{margin:26px 0 10px;text-align:center;font-size:12.5px;color:var(--u-dim)}

/* ---------- 版本改动面板（按日期折叠）---------- */
#clog{margin-bottom:14px}
#clog .cl-day{border:1px solid var(--u-line);border-radius:8px;margin-bottom:8px;
  background:var(--u-input);overflow:hidden}
#clog .cl-day>summary{cursor:pointer;list-style:none;padding:10px 13px;
  display:flex;align-items:center;gap:9px;font-size:13px;user-select:none}
#clog .cl-day>summary::-webkit-details-marker{display:none}
#clog .cl-day>summary::before{content:"▶";font-size:10px;color:var(--u-accent);flex:none}
#clog .cl-day[open]>summary::before{content:"▼"}
#clog .cl-day>summary:hover{background:var(--u-tag-bg)}
#clog .cl-date{font-weight:600;color:var(--u-title);font-variant-numeric:tabular-nums}
#clog .cl-vs{font-size:11.5px;color:var(--u-dim)}
#clog .cl-sync{font-size:11px;color:var(--u-dim);background:var(--u-tag-bg);padding:1px 7px;
  border-radius:4px;border:1px solid var(--u-line);flex:none}
#clog .cl-badge{margin-left:auto;font-size:11px;padding:1px 8px;border-radius:20px;
  background:var(--u-goal-bg);color:var(--u-goal-fg);font-weight:600;flex:none}
#clog .cl-body{padding:2px 13px 11px;border-top:1px solid var(--u-line)}
#clog .cl-grp{font-size:11.5px;color:var(--u-dim);margin:9px 0 5px;font-weight:600}
#clog .cl-row{display:flex;align-items:baseline;gap:7px;font-size:12.5px;
  padding:3px 0;flex-wrap:wrap}
#clog .cl-name{color:var(--u-text);min-width:0;flex:0 1 auto;overflow:hidden;
  text-overflow:ellipsis;white-space:nowrap;max-width:180px}
#clog .cl-field{color:var(--u-goal-fg);font-size:11.5px;flex:none}
#clog .cl-old{color:var(--u-dim);font-variant-numeric:tabular-nums}
#clog .cl-arrow{color:var(--u-dim);font-size:11px}
#clog .cl-new{font-variant-numeric:tabular-nums;font-weight:600}
#clog .cl-new.up{color:var(--u-pos)}
#clog .cl-new.dn{color:var(--u-neg)}
#clog .cl-delta{font-size:11px;font-variant-numeric:tabular-nums}
#clog .cl-delta.up{color:var(--u-pos)}
#clog .cl-delta.dn{color:var(--u-neg)}
#clog .cl-empty{color:var(--u-dim);font-size:12.5px;padding:6px 0}
#clog .cl-more{font-size:11.5px;color:var(--u-accent);cursor:pointer;padding:5px 0;
  background:none;border:none;font-family:inherit}
/* 赛季标题 */
#clog .cl-season{font-weight:700;color:var(--u-title);font-size:13.5px;letter-spacing:.02em}
#clog .cl-cur{font-size:10.5px;padding:1px 7px;border-radius:20px;flex:none;
  background:var(--u-accent);color:var(--u-accent-fg);font-weight:700}
/* 赛季内的单次更新（可折叠子条目） */
#clog .cl-upd{border:1px solid var(--u-line);border-radius:6px;margin:6px 0;
  background:rgba(127,127,127,.04);overflow:hidden}
#clog .cl-upd>summary{cursor:pointer;list-style:none;padding:7px 10px;
  display:flex;align-items:center;gap:8px;font-size:12px;user-select:none}
#clog .cl-upd>summary::-webkit-details-marker{display:none}
#clog .cl-upd>summary::before{content:"▸";font-size:9px;color:var(--u-accent);flex:none}
#clog .cl-upd[open]>summary::before{content:"▾"}
#clog .cl-upd>summary:hover{background:var(--u-hover)}
#clog .cl-upd-t{color:var(--u-text);font-variant-numeric:tabular-nums}
#clog .cl-upd-n{margin-left:auto;font-size:11px;color:var(--u-dim);flex:none}
/* 赛季新增 / 移除 */
#clog .cl-addbox{display:flex;flex-wrap:wrap;gap:6px;padding:4px 0 8px}
#clog .cl-add{font-size:11.5px;padding:2px 8px;border-radius:6px;
  background:rgba(63,185,80,.12);color:var(--u-pos);border:1px solid var(--u-pos)}
#clog .cl-del{font-size:11.5px;padding:2px 8px;border-radius:6px;
  background:rgba(248,81,73,.12);color:var(--u-neg);border:1px solid var(--u-neg)}
#clog .cl-more:hover{text-decoration:underline}
@media (max-width:700px){
  #clog .cl-name{max-width:120px}
  #clog .cl-day>summary{font-size:12.5px;padding:9px 11px}
}

/* ---------- 手机端适配（≤700px）----------
   要点：表单/配件下拉改为整行占满；方案表格改为横向滚动，避免撑破屏幕。 */
@media (max-width:700px){
  .wrap{padding:12px 10px 44px}
  .card{padding:12px}
  .card h2{font-size:13.5px}
  .row{gap:9px}
  .f{flex:1 1 100%;min-width:0}
  .f input,.f select,.f button{width:100%;max-width:100%;min-width:0}
  #gun,#cat{min-width:0;width:100%}
  /* 配件区：从「左标签 + 右下拉」改为上下两行，下拉占满整行 */
  .parts-grouped{gap:8px}
  .part-f{flex-direction:column;align-items:stretch;gap:4px}
  .part-f label{min-width:0;font-size:12px}
  .part-f select{width:100%;font-size:12.5px;padding:7px 8px}
  /* 枪械属性小卡 */
  .stats{grid-template-columns:repeat(auto-fit,minmax(92px,1fr));gap:8px}
  .stat{padding:8px 10px}
  .stat .v{font-size:16px}
  /* 方案头部改纵向 */
  .sol-h{padding:10px 12px;flex-direction:column;gap:6px;align-items:flex-start}
  /* 方案明细表：容器可横向滚动，表格保持可读宽度 */
  .sol-b{padding:4px 8px 12px;overflow-x:auto;-webkit-overflow-scrolling:touch}
  .sol-b table{min-width:640px;font-size:12px}
  .sorts button{padding:6px 10px;font-size:12.5px}
  .bal-s{gap:10px}
  .opt-f{min-width:0;flex:1 1 100%}
  .footer{font-size:11.5px;padding:0 4px}
}
@media (max-width:420px){
  .wrap{padding:10px 8px 40px}
  .sol-b table{min-width:560px;font-size:11.5px}
  .part-f select{font-size:12px}
}
.footer a:hover{text-decoration:underline}
/* ===== 配件区：label 左侧固定窄列 + select 自适应 ===== */
.part-f{display:flex;align-items:center;gap:6px;min-width:0}
.part-f label{font-size:11.5px;color:var(--u-dim);flex:0 0 auto;
  width:62px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.part-f select{flex:1 1 auto;min-width:0;font-size:12px;height:30px;padding:0 22px 0 8px}

/* 瞄具组：独立区块，与配件网格同宽，不溢出 */
/* 瞄具组：现在包在 .pgroup 里，所以自己不再画边框/底色（避免双重框） */
.scope-group{display:grid;gap:6px 10px;margin:0;
  grid-template-columns:repeat(auto-fill,minmax(196px,1fr));
  width:100%;min-width:0}
.scope-group .part-f{min-width:0}
.scope-group .part-f label{width:74px}
.scope-group .part-f select{min-width:0;width:100%}

/* 手机：两列（太窄则一列），label 上置 */
@media (max-width:700px){
  .scope-group{grid-template-columns:1fr;gap:6px}
  .part-f{flex-direction:column;align-items:stretch;gap:3px}
  .part-f label{width:auto;max-width:none;font-size:10.5px;line-height:13px}
  .part-f select{height:32px;font-size:12px;width:100%}
  .scope-group .part-f label{width:auto}
}
@media (max-width:400px){
  .parts-grouped .pgroup-body{grid-template-columns:1fr}
}
details.card>summary{cursor:pointer;list-style:none;outline:none}
details.card>summary::-webkit-details-marker{display:none}
details.card>summary h2{display:inline-block;margin:0}
details.card>summary::after{content:"▶ 展开";float:right;font-size:13px;color:var(--u-accent)}
details.card[open]>summary::after{content:"▼ 收起"}
.filters{display:flex;flex-direction:column;gap:8px}
.frow{display:flex;flex-wrap:wrap;gap:6px;align-items:center}
.flabel{color:var(--u-dim);font-size:12px;min-width:60px;flex-shrink:0}
.fbtn{background:var(--u-tag-bg);border:1px solid var(--u-ibd);color:var(--u-text);padding:4px 9px;
  border-radius:14px;font-size:12px;cursor:pointer;display:inline-flex;align-items:center;gap:5px;
  font-family:inherit;transition:all .12s}
.fbtn:hover{background:var(--u-hover);border-color:var(--u-ibd)}
.fbtn.on{background:var(--u-accent);border-color:var(--u-accent);color:var(--u-accent-fg)}
.fbtn i{font-style:normal;font-size:10px;opacity:.7;background:rgba(255,255,255,.12);
  padding:0 4px;border-radius:8px}
.fbtn.on i{opacity:.95}
.fbtn.sil{border-color:var(--u-goal-bg);color:var(--u-goal-fg)}
.fbtn.sil.on{background:var(--u-accent);color:var(--u-accent-fg);border-color:var(--u-accent)}
.fstat{color:var(--u-dim);font-size:12px;margin-top:8px}
/* 筛选独立卡片：details.card 自带折叠样式（默认收起），标题与其它卡片一致 */
/* 生成结果卡片：说明/图例折叠，卡片本身不整体折叠 */
.sol-panel .notes{margin:8px 0 2px}
.sol-panel .sorts{margin:12px 0 10px}
.sol-panel #solList .sol:last-child{margin-bottom:0}
.diaglist{list-style:none;padding:0;margin:10px 0 0}
.diaglist li{padding:9px 12px;border-radius:6px;margin-bottom:8px;font-size:13px;
  border-left:3px solid;line-height:1.6}
.diag-err{background:var(--u-warn-bg);border-color:var(--u-neg);color:var(--u-neg)}
.diag-warn{background:var(--u-warn-bg);border-color:var(--u-warn-fg);color:var(--u-warn-fg)}
.diag-info{background:var(--u-tag-bg);border-color:var(--u-ibd);color:var(--u-dim)}
/* 命中筛选的配件行：高亮黄色 */
tr.hit td{background:var(--u-warn-bg) !important;box-shadow:inset 0 0 0 1px var(--u-warn-bd)}
tr.hit td:first-child{box-shadow:inset 3px 0 0 var(--u-warn-fg), inset 0 0 0 1px var(--u-warn-bd)}
.fbtn.bal{border-color:var(--u-warn-bg);color:var(--u-warn-fg)}
.fbtn.bal.on{background:var(--u-warn-bd);border-color:var(--u-warn-fg);color:var(--u-accent-fg)}
/* 弹道提示 */
.bal{background:var(--u-bal-bg);border:1px solid var(--u-bal-bd);border-radius:10px;
  padding:12px 16px;margin-bottom:14px}
.bal-t{font-size:14px;color:var(--u-text)}
.bal-t b{color:var(--u-pos);font-size:16px}
.bal-d{font-size:12px;color:var(--u-dim);margin-top:4px}
.bal-s{display:flex;gap:18px;flex-wrap:wrap;margin-top:8px;font-size:12px;color:var(--u-dim)}
.bal-s b{color:var(--u-text)}
/* ---------- 自定义多行下拉（矄具用）---------- */
.opt-wrap{display:flex;flex-wrap:wrap;gap:12px;align-items:flex-start}
.opt-f{display:flex;flex-direction:column;gap:5px;min-width:280px;flex:1 1 300px}
.opt-f>label{font-size:12px;color:var(--u-dim)}
.opt-sel{position:relative}
.opt-btn{width:100%;background:var(--u-input);border:1px solid var(--u-ibd);color:var(--u-text);
  padding:7px 28px 7px 10px;border-radius:6px;font-size:13px;cursor:pointer;
  text-align:left;font-family:inherit;position:relative;white-space:nowrap;
  overflow:hidden;text-overflow:ellipsis}
.opt-btn:hover{border-color:var(--u-ibd)}
.opt-btn.open{border-color:var(--u-accent)}
.opt-btn::after{content:"\25be";position:absolute;right:10px;top:50%;
  transform:translateY(-50%);color:var(--u-dim);font-size:10px}
.opt-btn.open::after{content:"\25b4"}
.opt-btn.empty{color:var(--u-dim)}
.opt-list{position:absolute;z-index:50;left:0;right:0;top:calc(100% + 4px);
  background:var(--u-input);border:1px solid var(--u-ibd);border-radius:6px;
  max-height:340px;overflow-y:auto;display:none;
  box-shadow:0 8px 24px rgba(0,0,0,.5)}
.opt-list.open{display:block}
.opt-it{padding:6px 10px;font-size:13px;cursor:pointer;display:flex;
  justify-content:space-between;gap:12px;white-space:nowrap;
  border-bottom:1px solid var(--u-tag-bg)}
.opt-it:last-child{border-bottom:none}
.opt-it:hover{background:var(--u-hover)}
.opt-it.on{background:var(--u-goal-bg);color:var(--u-goal-fg)}
.opt-it .oi-p{color:var(--u-dim);font-size:12px;flex-shrink:0}
.opt-it.on .oi-p{color:var(--u-goal-fg)}
.opt-it .oi-m{color:var(--u-warn-fg);font-size:11px;background:var(--u-warn-bg);
  padding:0 5px;border-radius:3px;margin-left:6px;flex-shrink:0}
.opt-it.none{color:var(--u-dim);cursor:default}
.opt-it.none:hover{background:transparent}
/* 预算建议提示（基础四件套最低成本） */
.budget-hint{font-size:11px;color:var(--u-dim);margin-top:3px;line-height:1.4;
  white-space:nowrap}
.budget-hint.warn{color:var(--u-neg);font-weight:600}

/* ================= 主题：战术军事（深/浅色自适应）=================
   颜色全部走 CSS 变量：
     · 默认 = 深色（黑绿 + 沙金）
     · html[data-theme="light"] = 浅色（米白 + 深沙金）
   切换按钮在页面右上角；首次访问跟随系统 prefers-color-scheme，
   用户手动切换后记录到 localStorage。 */
:root{
  /* ===== 深色：中性石墨 + 青蓝点缀（低饱和，久看不累）===== */
  --u-bg:#101317;
  --u-body-img:none;
  --u-card-a:#171b20; --u-card-b:#171b20; --u-cbd:#242a32;
  --u-line:#1d232a;
  --u-text:#d8dde4; --u-dim:#868f9c; --u-title:#eef1f5;
  --u-accent:#4c9aff; --u-accent-d:var(--u-accent); --u-accent-fg:var(--u-accent-fg)fff;
  --u-input:#0d1014; --u-ibd:#2a313a; --u-input-fg:#e2e7ee;
  --u-stat:#0f1318; --u-sbd:#232a32; --u-stat-fg:#eef1f5; --u-stat-strip:#33414f;
  --u-pos:#3ddc84; --u-neg:#ff6b6b; --u-neu:#d8dde4;
  --u-warn-bg:#2a2113; --u-warn-bd:#7a5a1c; --u-warn-fg:#e8c46a;
  --u-tag-bg:#1a2028; --u-tag-fg:#9aa5b3; --u-tag-bd:#2a313a;
  --u-goal-bg:#17253c; --u-goal-fg:#6fb0ff; --u-goal-bd:#2f4f7a;
  --u-bal-bg:#12201a; --u-bal-bd:#24463a; --u-bal-fg:#3ddc84;
  --u-hover:rgba(76,154,255,.06);
  --u-sol-bd:#242a32; --u-solh-a:#1a1f26; --u-solh-b:#1a1f26;
  /* 方案编号高亮（黄）+ 展开内容区底色（比标题栏更深，便于区分） */
  --u-sol-hi-bg:#f5c842; --u-sol-hi-fg:#201a00; --u-sol-hi-bd:#f5c842;
  /* 竖条单列一个变量：浅色主题下纯黄在白底几乎看不见，必须换深金 */
  --u-sol-bar:#f5c842; --u-solb-bg:#06080a;
  --u-shadow:0 1px 3px rgba(0,0,0,.35);
  --u-dmg:#ffa94d;
  --u-radius:9px;
}
html[data-theme="light"]{
  /* ===== 浅色：纯净白 + 靛蓝点缀 ===== */
  --u-bg:#f4f6f9;
  --u-body-img:none;
  --u-card-a:var(--u-accent-fg)fff; --u-card-b:var(--u-accent-fg)fff; --u-cbd:#e2e6ec;
  --u-line:#eef1f5;
  --u-text:#28303a; --u-dim:#6d7785; --u-title:#141a21;
  --u-accent:#2563eb; --u-accent-d:#1d4ed8; --u-accent-fg:var(--u-accent-fg)fff;
  --u-input:var(--u-accent-fg)fff; --u-ibd:#d7dde5; --u-input-fg:#28303a;
  --u-stat:#f8fafc; --u-sbd:#e6eaf0; --u-stat-fg:#141a21; --u-stat-strip:#c3cdd9;
  --u-pos:#15a34a; --u-neg:#dc2626; --u-neu:#48525f;
  --u-warn-bg:var(--u-accent-fg)aea; --u-warn-bd:#e8d192; --u-warn-fg:#7a5a10;
  --u-tag-bg:#f1f4f8; --u-tag-fg:#5a6675; --u-tag-bd:#dde3ea;
  --u-goal-bg:#eaf2ff; --u-goal-fg:#1d4ed8; --u-goal-bd:#b9cff5;
  --u-bal-bg:#eefaf2; --u-bal-bd:#b3e0c4; --u-bal-fg:#127a38;
  --u-hover:rgba(37,99,235,.05);
  --u-sol-bd:#e2e6ec; --u-solh-a:#f8fafc; --u-solh-b:#f8fafc;
  /* 方案编号高亮（黄）+ 展开内容区底色 */
  --u-sol-hi-bg:#f5c842; --u-sol-hi-fg:#201a00; --u-sol-hi-bd:#d9a800;
  --u-sol-bar:#8a6000; --u-solb-bg:#e3e8ef;
  --u-shadow:0 1px 3px rgba(16,24,40,.06);
  --u-dmg:#c2410c;
  --u-radius:9px;
}
body{background:var(--u-bg);color:var(--u-text);background-image:var(--u-body-img);
  background-attachment:fixed;font-family:"Segoe UI","Microsoft YaHei",sans-serif}
h1{font-size:19px;font-weight:700;letter-spacing:.02em;color:var(--u-title);
  display:flex;align-items:center;gap:9px}
h1::before{content:"";width:4px;height:20px;border-radius:2px;flex:none;
  background:linear-gradient(180deg,var(--u-accent),var(--u-accent-d))}
.sub{color:var(--u-dim);letter-spacing:.05em}
.card{background:var(--u-card-a);
  border:1px solid var(--u-cbd);border-radius:var(--u-radius);
  padding:14px 16px;box-shadow:var(--u-shadow);margin-bottom:12px}
.card h2{color:var(--u-title);font-size:13px;font-weight:600;letter-spacing:0;
  display:flex;align-items:center;gap:7px;margin-bottom:10px}
.card h2::before{content:"";width:3px;height:13px;border-radius:1.5px;flex:none;
  background:var(--u-accent);opacity:.85}
/* 卡片标题里的「数据时间」固定列：标题文字占固定宽度，时间不随文字长短左右漂移 */
.card h2 .h2t{display:inline-block;min-width:6.8em}
.card h2 .dtime-wrap{font-weight:400;font-size:12px;color:var(--u-dim)}
label,.part-f label{color:var(--u-dim)}
select,input{background:var(--u-input);border:1px solid var(--u-ibd);
  color:var(--u-input-fg);border-radius:7px;height:34px;padding:0 10px;font-size:13px;
  transition:border-color .12s,box-shadow .12s}
select{appearance:none;background-image:linear-gradient(45deg,transparent 50%,var(--u-dim) 50%),
  linear-gradient(135deg,var(--u-dim) 50%,transparent 50%);
  background-position:calc(100% - 14px) 14px,calc(100% - 9px) 14px;
  background-size:5px 5px,5px 5px;background-repeat:no-repeat;padding-right:26px}
select:focus,input:focus{border-color:var(--u-accent);outline:none;
  box-shadow:0 0 0 2px color-mix(in srgb,var(--u-accent) 22%,transparent)}
button{background:var(--u-accent);color:var(--u-accent-fg);font-weight:600;
  border:none;border-radius:7px;font-size:13px;height:34px;padding:0 16px;
  box-shadow:var(--u-shadow);transition:filter .15s,transform .05s;cursor:pointer}
button:hover{filter:brightness(1.10)}
button:active{transform:translateY(1px)}
button.sec{background:var(--u-tag-bg);color:var(--u-tag-fg);box-shadow:var(--u-shadow);
  border:1px solid var(--u-tag-bd);text-transform:none;letter-spacing:.02em;font-weight:600}
.stats{gap:9px}
.stat{background:var(--u-stat);border:1px solid var(--u-sbd);border-radius:8px;
  position:relative;overflow:hidden;padding:7px 9px 7px 12px}
.stat::before{content:"";position:absolute;left:0;top:0;bottom:0;width:3px;background:var(--u-stat-strip)}
.stat .k{color:var(--u-dim);letter-spacing:.05em;text-transform:uppercase;font-size:10.5px}
.stat .v{color:var(--u-stat-fg);font-variant-numeric:tabular-nums;
  font-size:16px;font-weight:600;margin-top:1px}
.stat .v.dmg{color:var(--u-dmg)}
.pos{color:var(--u-pos)} .neg{color:var(--u-neg)} .neu{color:var(--u-neu)}
th,td{border-bottom:1px solid var(--u-line)}
th{color:var(--u-dim);text-transform:uppercase;letter-spacing:.06em;font-size:11px}
tr:hover td{background:var(--u-hover)}
.slot{color:var(--u-dim)}
.tag{background:var(--u-tag-bg);color:var(--u-tag-fg);border:1px solid var(--u-tag-bd);border-radius:6px}
.tag.sil{background:var(--u-goal-bg);color:var(--u-goal-fg);border-color:var(--u-goal-bd)}
.badge{background:var(--u-sol-hi-bg);color:var(--u-sol-hi-fg);
  border:1px solid var(--u-sol-hi-bd);border-radius:6px;font-weight:800;
  letter-spacing:.02em}
.goalv{background:var(--u-goal-bg);color:var(--u-goal-fg);border:1px solid var(--u-goal-bd);border-radius:6px}
.sol{border:1px solid var(--u-sol-bd);border-radius:12px}
/* ===== 方案折叠（details/summary） ===== */
/* ★ 用户痛点：多个方案展开后连续滚动，分不清「哪里是新方案的开头」。
   三重区分手段：
     ① 方案编号用黄色高亮（--u-sol-hi-*），一眼定位
     ② 展开的方案左侧加一条黄色竖条，滚动时始终看得见
     ③ 展开的内容区用更深的底色（--u-solb-bg），与标题栏形成层次
   另：方案之间的间距也加大了，避免两个卡片粘在一起。 */
details.sol{margin-bottom:16px;transition:border-color .12s,box-shadow .12s}
/* 展开态：左侧黄色竖条 + 轻微外发光，配合目录式滚动 */
details.sol[open]{
  border-left:3px solid var(--u-sol-bar);
  box-shadow:0 0 0 1px var(--u-sol-bd),0 2px 10px rgba(0,0,0,.18)}
html[data-theme="light"] details.sol[open]{
  box-shadow:0 0 0 1px var(--u-sol-bd),0 2px 10px rgba(16,24,40,.08)}
/* 收起的方案：更紧凑，突出"未展开" */
details.sol:not([open]){margin-bottom:12px}
details.sol:not([open]) > summary.sol-h:hover{
  background:var(--u-hover);border-radius:12px}
/* 展开的内容区：更深底色，与标题栏分离 */
details.sol > .sol-b{background:var(--u-solb-bg);
  border-top:1px solid var(--u-sol-bd);border-radius:0 0 12px 12px}
/* 方案编号黄色徽章再强化一点 */
details.sol .badge{font-size:12px;padding:2px 10px;
  box-shadow:0 1px 0 rgba(0,0,0,.12)}

/* ===== 方案折叠（details/summary） ===== */
details.sol > summary.sol-h{
  cursor:pointer;list-style:none;outline:none;position:relative;
  padding-right:56px;flex-wrap:wrap}
details.sol > summary.sol-h::-webkit-details-marker{display:none}
details.sol > summary.sol-h::marker{content:""}
/* 展开/收起提示（绝对定位，不挤占 flex 布局） */
details.sol > summary.sol-h::after{
  content:"展开 ▾";position:absolute;right:14px;top:12px;
  font-size:11px;color:var(--u-dim);font-weight:500;letter-spacing:.02em;
  pointer-events:none}
details.sol[open] > summary.sol-h::after{content:"收起 ▴"}
details.sol > summary.sol-h:hover::after{color:var(--u-accent)}
/* 收起时不要底部边框（避免悬空一条线） */
details.sol:not([open]) > summary.sol-h{border-bottom:none}
details.sol > summary.sol-h{border-bottom:1px solid var(--u-sol-bd)}
/* 底层净变化汇总行 */
.sol-deep{flex:1 1 100%;display:flex;flex-wrap:wrap;gap:5px;align-items:center;
  margin-top:9px;padding-top:8px;border-top:1px dashed var(--u-sbd)}
.sol-deep-k{font-size:11px;color:var(--u-dim);letter-spacing:.03em;margin-right:2px;
  flex:none}
.sol-deep .dt{font-size:11.5px;padding:1px 7px;border-radius:5px;
  border:1px solid transparent;font-variant-numeric:tabular-nums}
.sol-deep .dt.pos{color:var(--u-pos);border-color:var(--u-bal-bd);background:transparent}
.sol-deep .dt.neg{color:var(--u-neg);border-color:var(--u-neg);background:transparent}
.sol-deep .dt.neu{color:var(--u-dim);border-color:var(--u-sbd)}
@media (max-width:700px){
  details.sol > summary.sol-h{padding-right:14px}
  details.sol > summary.sol-h::after{position:static;order:9;margin-left:auto}
  .sol-deep{margin-top:7px;padding-top:6px;gap:4px}
  .sol-deep .dt{font-size:11px;padding:1px 6px}
}
.sol-h{background:linear-gradient(180deg,var(--u-solh-a),var(--u-solh-b));
  border-bottom:1px solid var(--u-sol-bd)}
.sol-t{color:var(--u-title);letter-spacing:.03em}
.warn{background:var(--u-warn-bg);border:1px solid var(--u-warn-bd);border-left:3px solid var(--u-accent);
  color:var(--u-warn-fg);border-radius:10px}
.hint,.empty{color:var(--u-dim)}
.dt{border-radius:6px}
.dt.pos{color:var(--u-pos);border-color:var(--u-bal-bd)}
.dt.neg{color:var(--u-neg);border-color:var(--u-neg)}
.dt.neu{color:var(--u-dim)}
.legend{color:var(--u-dim)} .legend b{color:var(--u-text)}
.atten{background:var(--u-stat);border:1px solid var(--u-sbd);border-radius:10px}
.atten-t{color:var(--u-text)}
.attentab th,.attentab td{border-bottom:1px solid var(--u-line)}
.attentab th{color:var(--u-dim)}
.bal{background:var(--u-bal-bg);border:1px solid var(--u-bal-bd);border-left:3px solid var(--u-bal-fg)}
.bal-t{color:var(--u-text)} .bal-t b{color:var(--u-bal-fg)}
.bal-d,.bal-s{color:var(--u-dim)} .bal-s b{color:var(--u-text)}
.sorts button{background:var(--u-tag-bg);border:1px solid var(--u-tag-bd);border-radius:8px;
  color:var(--u-tag-fg);text-transform:none;letter-spacing:.02em;font-weight:600;box-shadow:none}
.sorts button:hover{border-color:var(--u-accent);color:var(--u-accent)}
.sorts button.active{background:linear-gradient(180deg,var(--u-accent),var(--u-accent-d));
  border-color:var(--u-accent);color:var(--u-accent-fg);font-weight:700}
.sorts span.slabel{color:var(--u-dim)}
.flabel{color:var(--u-dim)}
.footer{color:var(--u-dim)}
details.card>summary::after{color:var(--u-accent)}

/* ===== 配件分组：按物理部位分块，每块一个小标题 ===== */
/* 外层容器：单列堆叠（内部每组自己管栅格，不能再套多列 grid） */
.parts-grouped{display:flex;flex-direction:column;gap:9px;margin-top:8px}
.pgroup{margin-bottom:0;padding:9px 11px 10px;border:1px solid var(--u-sbd);
  border-radius:9px;background:var(--u-stat)}
.pgroup-h{display:flex;align-items:center;gap:7px;margin-bottom:7px;
  font-size:11.5px;font-weight:700;letter-spacing:.06em;color:var(--u-dim);
  text-transform:uppercase}
.pgroup-h::before{content:"";width:3px;height:11px;border-radius:1.5px;flex:none;
  background:var(--u-accent);opacity:.7}
.pgroup-h .cnt{margin-left:auto;font-weight:400;letter-spacing:0;text-transform:none;
  font-size:11px;color:var(--u-dim);opacity:.85}
.pgroup-body{display:grid;gap:6px 10px;
  grid-template-columns:repeat(auto-fill,minmax(196px,1fr))}
.pgroup-body .part-f{min-width:0}
/* 已自定义 / 已禁用的槽位高亮，方便一眼看出改过哪里 */
.part-f.pinned select{border-color:var(--u-accent);
  box-shadow:0 0 0 1px color-mix(in srgb,var(--u-accent) 35%,transparent)}
.part-f.pinned label{color:var(--u-accent);font-weight:600}
.part-f.sealed select{border-style:dashed;opacity:.65}
.part-f.sealed label{opacity:.65;text-decoration:line-through}
@media (max-width:700px){
  .pgroup{padding:8px 9px 9px}
  .pgroup-body{grid-template-columns:repeat(2,minmax(0,1fr));gap:6px 8px}
}
@media (max-width:400px){ .pgroup-body{grid-template-columns:1fr} }

/* ===== 说明折叠（ⓘ 说明 ▸ / ▾） ===== */
.notes{margin-top:10px;border-top:1px dashed var(--u-sbd);padding-top:0}
.notes>summary{cursor:pointer;list-style:none;padding:8px 0 2px;font-size:12px;
  color:var(--u-dim);display:flex;align-items:center;gap:6px;user-select:none}
.notes>summary::-webkit-details-marker{display:none}
.notes>summary::before{content:"ⓘ";font-size:13px;color:var(--u-accent);opacity:.9}
.notes>summary::after{content:"展开";margin-left:auto;font-size:11.5px;
  color:var(--u-accent);opacity:.9}
.notes[open]>summary::after{content:"收起"}
.notes>summary:hover{color:var(--u-text)}
.notes-body{padding-top:7px;font-size:12px;line-height:1.75;color:var(--u-dim)}
.notes-body b{color:var(--u-text);font-weight:600}
.notes-body code{font-family:ui-monospace,Consolas,monospace;font-size:11.5px;
  background:var(--u-tag-bg);padding:1px 5px;border-radius:4px}
.notes-body ul{margin:0;padding-left:16px}
.notes-body li{margin:3px 0}

/* ===== 条件区：分组布局，关键项突出 ===== */
.fgrid{display:grid;gap:10px 12px;align-items:start;
  grid-template-columns:repeat(auto-fill,minmax(154px,1fr))}
.fgrid .f.wide{grid-column:span 2}
@media (max-width:700px){
  .fgrid{grid-template-columns:repeat(2,minmax(0,1fr));gap:9px 10px}
  .fgrid .f.wide{grid-column:span 2}
}
@media (max-width:380px){ .fgrid{grid-template-columns:1fr} }
.goRow{display:flex;gap:10px;align-items:center;flex-wrap:wrap;
  margin-top:12px;padding-top:12px;border-top:1px dashed var(--u-sbd)}
.goRow .goHint{font-size:11.5px;color:var(--u-dim);flex:1 1 auto;min-width:0}
.goRow button#go{flex:0 0 auto;min-width:132px;height:38px;font-size:14px}
@media (max-width:700px){
  .goRow{flex-direction:column;align-items:stretch;gap:8px}
  .goRow button#go{width:100%;height:42px;font-size:15px}
  .goRow .goHint{order:2;text-align:center}
}

/* ===== 桌面端微调：宽屏时条件区更宽松，卡片间距更均匀 ===== */
@media (min-width:1100px){
  .fgrid{grid-template-columns:repeat(auto-fill,minmax(168px,1fr))}
  .pgroup-body{grid-template-columns:repeat(auto-fill,minmax(212px,1fr))}
  .card{padding:16px 18px}
}
@media (min-width:820px) and (max-width:1099px){
  .fgrid{grid-template-columns:repeat(auto-fill,minmax(160px,1fr))}
}

/* 触屏（平板/手机）下拉框加大点击区 */
@media (pointer:coarse){
  .part-f select{height:36px;font-size:12.5px}
  .pgroup-h{font-size:12px}
  .notes>summary{padding:11px 0 3px;font-size:12.5px}
}


/* ===== 子弹价格排序 ===== */
.ammo-g{margin:14px 0 6px;font-size:13px;font-weight:600;color:var(--u-title);
  display:flex;align-items:baseline;gap:8px}
.ammo-g em{font-style:normal;font-size:11.5px;font-weight:400;color:var(--u-dim)}
.ammo-tab{overflow-x:auto;-webkit-overflow-scrolling:touch}

/* ===== 配置保存按钮 ===== */
.cfgBtns{display:inline-flex;gap:6px;flex-wrap:wrap;align-items:center}
.cfgbtn{background:var(--u-tag-bg);color:var(--u-tag-fg);
  border:1px solid var(--u-tag-bd);font-weight:500;box-shadow:none;
  height:32px;padding:0 13px;font-size:12.5px}
.cfgbtn:hover:not(:disabled){background:var(--u-tag-bg);border-color:var(--u-accent);
  color:var(--u-accent);filter:none}
.cfgbtn.ok{border-color:var(--u-pos);color:var(--u-pos)}
.cfgbtn.err{border-color:var(--u-neg);color:var(--u-neg)}
.cfgmsg{font-size:12px;color:var(--u-dim);margin-left:2px}
@media (max-width:700px){
  .goRow .cfgBtns{width:100%;justify-content:flex-start}
  .cfgbtn{height:34px;flex:1 1 auto;min-width:80px}
}

/* ===== 标题内数据时间 ===== */
.dtime{color:var(--u-accent);font-weight:600;
  font-variant-numeric:tabular-nums;letter-spacing:.02em}

/* ===== 特勤处制造 ===== */
.craft-bar{display:flex;gap:10px 12px;flex-wrap:wrap;margin:2px 0 12px}
.craft-f{display:flex;flex-direction:column;gap:5px;min-width:0}
.craft-f label{font-size:11.5px;color:var(--u-dim)}
.craft-f select{min-width:132px}
.craft-sort{margin-left:auto}
@media (max-width:700px){
  .craft-bar{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:9px 10px}
  .craft-f select{width:100%;min-width:0}
  .craft-sort{margin-left:0;grid-column:span 2}
}
.craft-g{margin:14px 0 6px;font-size:13px;font-weight:600;color:var(--u-title);
  display:flex;align-items:baseline;gap:8px;flex-wrap:wrap}
.craft-g em{font-style:normal;font-size:11.5px;font-weight:400;color:var(--u-dim)}
.craft-g .badge2{font-size:11px;font-weight:600;padding:1px 7px;border-radius:20px;
  background:var(--u-tag-bg);color:var(--u-tag-fg);border:1px solid var(--u-tag-bd)}
.craft-tab{overflow-x:auto;-webkit-overflow-scrolling:touch}
.craft-tab table{width:100%;min-width:560px;border-collapse:collapse;font-size:12.5px}
.craft-tab th,.craft-tab td{padding:7px 9px;text-align:left;
  border-bottom:1px solid var(--u-line);white-space:nowrap}
.craft-tab th{color:var(--u-dim);font-size:11px;text-transform:uppercase;letter-spacing:.05em}
.craft-tab td.num,.craft-tab th.num{text-align:right;font-variant-numeric:tabular-nums}
.craft-tab tr[data-cid]{cursor:pointer;-webkit-tap-highlight-color:transparent}
.craft-tab tr[data-cid]:hover td{background:var(--u-hover)}
.craft-tab td.gain{color:var(--u-pos);font-weight:600}
.craft-tab td.loss{color:var(--u-neg)}
.craft-tab td.muted{color:var(--u-dim)}
.craft-empty{font-size:12.5px;color:var(--u-dim);padding:6px 0 2px}
.craft-lv{display:inline-block;font-size:11px;padding:1px 6px;border-radius:5px;
  background:var(--u-tag-bg);color:var(--u-tag-fg);border:1px solid var(--u-tag-bd)}
/* 材料清单（弹框内） */
.craft-mat{width:100%;border-collapse:collapse;font-size:12.5px;margin-top:6px}
.craft-mat th,.craft-mat td{padding:5px 8px;text-align:left;
  border-bottom:1px solid var(--u-line)}
.craft-mat th{color:var(--u-dim);font-size:11px;font-weight:500}
.craft-mat td.num{text-align:right;font-variant-numeric:tabular-nums}
.ammo-tab table{min-width:420px}
.ammo-tab th.num,.ammo-tab td.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.ammo-tab td.no{color:var(--u-dim)}
.ammo-tab tr.zero td{color:var(--u-dim)}
.ammo-u{font-size:11px;color:var(--u-dim);margin-left:6px}
.ammo-empty{font-size:12.5px;color:var(--u-dim);padding:6px 0 2px}
/* 「价格源」固定文案（第三方市场价选项已隐藏） */
.pricesrc-fixed{padding:7px 0;font-size:13px;color:var(--u-text)}
.ammo-tab tr[data-aid]{cursor:pointer;-webkit-tap-highlight-color:transparent}
/* ★ 点击反馈不能盖到弹框上层：
   ① 触屏浏览器的 tap highlight（半透明高亮层）会绘制在元素**之上**，
      连 z-index:999 的弹框也压不住它 —— 必须显式关掉；
   ② 触屏没有真正的 hover，点击后 :hover 会“粘”在行上，
      行底色从透明遮罩后透出来，与弹框叠在一起对比。 */
@media (hover:none){ .ammo-tab tr:hover td{background:transparent} }
/* 弹框打开期间锁死行高亮（鼠标停在原地也不留底色），并禁止行交互 */
.ammo-tab.lock{pointer-events:none}
.ammo-tab.lock tr:hover td,.ammo-tab.lock tr:active td{background:transparent}
/* 子弹详情弹框
   ★ 用户要求：打开时页面其余区域**不变色**（不要半透明黑遮罩），
     弹框自身为**纯色**，并随深/浅色主题切换，保证框内文字看得清。
   ★ 不能用 var(--u-card-a)：该变量在浅色主题下写作 var(--u-accent-fg)fff，
     是自引用无效值 → background 会退化成 transparent（既非纯色，也会透出正文）。
     所以这里直接写死两套不透明底色。 */
.am-modal{position:fixed;inset:0;z-index:999;background:transparent;
  display:flex;align-items:center;justify-content:center;padding:16px;
  -webkit-tap-highlight-color:transparent}
.am-modal[hidden]{display:none}
.am-box{position:relative;background:#171b20;border:1px solid var(--u-cbd);
  border-radius:10px;padding:16px 18px;max-width:520px;width:100%;
  max-height:82vh;overflow:auto;
  box-shadow:0 18px 50px rgba(0,0,0,.55),0 0 0 1px rgba(0,0,0,.25)}
html[data-theme="light"] .am-box{background:#fff;
  box-shadow:0 18px 50px rgba(16,24,40,.22),0 0 0 1px rgba(16,24,40,.06)}
.am-x{position:absolute;top:6px;right:6px;background:none;border:none;
  color:var(--u-text);font-size:15px;line-height:1;cursor:pointer;
  padding:6px 8px;border-radius:6px}
.am-x:hover{background:var(--u-hover);color:var(--u-title)}
.am-h{font-size:15px;font-weight:600;color:var(--u-title);padding-right:30px;margin-bottom:4px}
.am-sub{font-size:12px;color:var(--u-text);margin-bottom:4px}
.am-g{font-size:11.5px;color:var(--u-text);opacity:.8;margin:10px 0 5px}
.am-guns{display:flex;flex-wrap:wrap;gap:6px}
/* 枪名标签：弹框底色是纯色，故不用 --u-tag-bg（深色下几乎同色看不清），单独写 */
.am-gun{font-size:12px;padding:3px 8px;border-radius:6px;
  background:#202832;color:#c6cfdb;border:1px solid #2f3946}
html[data-theme="light"] .am-gun{background:#f1f4f8;color:#3f4854;border:1px solid #dde3ea}
@media (max-width:700px){
  .ammo-tab table{min-width:0;font-size:12px}
  .ammo-tab th,.ammo-tab td{padding:6px 7px}
}
.themebtn{flex:none;font-size:12px;padding:6px 12px}
/* 精校显示：每项两行 —— 维度名一行、属性一行 */
.tune2{display:block;padding:4px 7px;margin:3px 0;border-radius:6px;
  background:rgba(127,127,127,.10);border-left:2px solid var(--u-accent,var(--u-accent));
  line-height:1.45;white-space:normal;font-size:11.5px}
.tune2 .d{display:block;color:var(--u-accent,var(--u-accent));font-weight:700;letter-spacing:.02em}
.tune2 .v{display:block;color:var(--u-text,var(--u-text));font-variant-numeric:tabular-nums}

/* ===== 优化：B1 Loading 态 ===== */
.spin{width:26px;height:26px;margin:0 auto 12px;border:3px solid var(--u-ibd);
  border-top-color:var(--u-accent);border-radius:50%;animation:sp .8s linear infinite}
@keyframes sp{to{transform:rotate(360deg)}}
button:disabled{opacity:.6;cursor:progress}

/* ===== 优化：B2 移动端置 0 按钮 ===== */
.numbox{display:flex;gap:4px;align-items:center}
.numbox input{flex:1;min-width:0}
.numbox button{width:auto;max-width:none}
.reset-zero{flex:none;padding:6px 9px;font-size:13px;line-height:1;
  background:var(--u-tag-bg);color:var(--u-tag-fg);border:1px solid var(--u-tag-bd);
  border-radius:6px;box-shadow:none;text-transform:none;letter-spacing:0}
.reset-zero:hover{filter:brightness(1.15)}
@media (pointer:coarse){ .reset-zero{padding:10px 13px;font-size:15px} }

/* ===== 优化：B3 方案卡片层级 ===== */
.sol-main{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap}
.sol-price{font-size:19px;font-weight:800;color:var(--u-title);font-variant-numeric:tabular-nums}
.sol-total{font-size:12px;color:var(--u-dim)}
.sol-stats{display:grid;grid-template-columns:repeat(4,minmax(58px,auto));gap:8px}
.sol-stats .k{display:block;font-size:10.5px;color:var(--u-dim);text-transform:uppercase;letter-spacing:.04em}
.sol-stats .v{display:block;font-size:15px;font-weight:700;font-variant-numeric:tabular-nums}

/* ===== 优化：B5 移动端表格堆叠（≤700px 改 block 卡片，取消横向滚动） ===== */
@media (max-width:700px){
  .sol-stats{grid-template-columns:repeat(4,1fr);width:100%}
  .sol-price{font-size:17px}
  .sol-b{overflow-x:visible}
  .sol-b table,.sol-b tbody,.sol-b tr,.sol-b td{display:block;width:100%;min-width:0}
  .sol-b tr:first-child{display:none}          /* 隐藏表头 */
  .sol-b tr{border:1px solid var(--u-sbd);border-radius:8px;margin-bottom:8px;padding:8px 10px}
  .sol-b td{border:none;padding:3px 0}
  .sol-b td:nth-child(1){display:none}         /* 序号 */
  .sol-b td:nth-child(2){font-size:11px;color:var(--u-dim)}
  .sol-b td:nth-child(3){font-size:14px;font-weight:600}
  .sol-b td:nth-child(4){color:var(--u-accent)}
  .sol-b td:nth-child(2)::before{content:"位置 ";opacity:.55}
  .sol-b td:nth-child(4)::before{content:"价格 ";opacity:.55}
  .sol-b td:nth-child(5)::before{content:"显示 ";opacity:.55}
  .sol-b td:nth-child(6)::before{content:"底层 ";opacity:.55}
  .sol-b td:nth-child(7)::before{content:"精校 ";opacity:.55}
}

</style>
</head>
<body>
<div class="wrap">
  <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:12px">
    <h1>无界·三角洲行动</h1>
    <button type="button" id="themeBtn" class="sec themebtn" style="margin-top:4px">☀️ 浅色</button>
  </div>
  <!-- 子弹价格排序（置顶）：独立功能，等级各自成块，块内价格升序 -->
  <details class="card" id="ammoCard">
    <summary><h2><span class="h2t">子弹价格排序</span><span class="dtime-wrap">（数据 <span id="ammoDate" class="dtime">—</span>）</span></h2></summary>
    <div class="row" style="margin:10px 0 4px">
      <div class="f">
        <label>枪械类型</label>
        <select id="ammoCat"><option value="" selected>全部</option></select>
      </div>
      <div class="f">
        <label>&nbsp;</label>
        <span class="hint" style="margin:0">交易行现价（moligod）· 交易行无挂单的子弹标为「不可购买」</span>
      </div>
    </div>
    <div id="ammoBox"></div>
  </details>

  <!-- 特勤处制造：数据来自 moligod special-ops-snapshot（随价格刷新而更新） -->
  <details class="card" id="craftCard">
    <summary><h2><span class="h2t">特勤处制造</span><span class="dtime-wrap">（数据 <span id="craftDate" class="dtime">—</span>）</span></h2></summary>
    <div class="craft-bar">
      <div class="craft-f">
        <label>制药台</label>
        <select id="craftPlace"></select>
      </div>
      <div class="craft-f">
        <label>台等级</label>
        <select id="craftLevel">
          <option value="3" selected>Lv3（最快）</option>
          <option value="2">Lv2</option>
          <option value="1">Lv1（最慢）</option>
        </select>
      </div>
      <div class="craft-f craft-sort">
        <label>排序</label>
        <select id="craftSort">
          <option value="pph" selected>每小时利润</option>
          <option value="profit">单次净利润</option>
          <option value="cost">材料成本</option>
          <option value="hrs">耗时</option>
        </select>
      </div>
    </div>
    <div id="craftBox"></div>
    <details class="notes">
      <summary>说明</summary>
      <div class="notes-body">
        <ul>
          <li><b>数据来源</b>：moligod 特勤处制造快照，与交易行价格同步刷新（点 admin 的「① 只刷价格」即可更新）。</li>
          <li><b>台等级只影响耗时，不影响利润</b>：同一配方在 Lv1/Lv2/Lv3 的净利润相同，但耗时不同（Lv3 通常最快）。</li>
          <li>所以「选等级看哪个收益最高」应该看 <b>每小时利润</b>，而不是单次净利润 —— 默认就按它排序。</li>
          <li><b>净利润</b> = 产物现价 − 材料成本 − 手续费（已扣除）。</li>
          <li><b>每小时利润</b> = 净利润 ÷ 该等级耗时。</li>
          <li>点击任意行可查看<b>材料清单与各项单价</b>。</li>
          <li>只显示 <b>所需台等级 ≤ 所选等级</b> 的配方（Lv3 会包含 Lv1/Lv2 能做的全部配方）。</li>
          <li>每个分类只列 <b>前 5 条</b>（按当前排序），标题会标注该分类的总条数。</li>
        </ul>
      </div>
    </details>
  </details>

  <!-- 军需兑换：moligod 军需处兑换（配方静态 + 交易行价格实时计算） -->
  <details class="card" id="ammoExCard">
    <summary><h2><span class="h2t">军需兑换</span><span class="dtime-wrap">（数据 <span id="ammoExDate" class="dtime">—</span>）</span></h2></summary>
    <div class="craft-bar">
      <div class="craft-f craft-sort">
        <label>排序</label>
        <select id="ammoExSort">
          <option value="profit" selected>净利润</option>
          <option value="pct">利润率</option>
          <option value="cost">兑换成本</option>
        </select>
      </div>
    </div>
    <div id="ammoExBox"></div>
    <details class="notes">
      <summary>说明</summary>
      <div class="notes-body">
        <ul>
          <li><b>数据来源</b>：moligod 军需处兑换，与交易行价格同步刷新（点 admin 的「① 只刷价格」即可更新）。</li>
          <li><b>净利润</b> = 产物现价 × 产出数量 − 材料成本 − 手续费（13%）。</li>
          <li>只显示 <b>净利润 &gt; 1 万</b> 的兑换，按物品类型分组。</li>
          <li>点击任意行可查看<b>兑换材料、各项单价与收益构成</b>。</li>
        </ul>
      </div>
    </details>
  </details>

  <div class="card">
    <h2>① 选择枪械</h2>
    <div class="fgrid">
      <div class="f">
        <label>类别</label>
        <select id="cat"><option value="">全部</option></select>
      </div>
      <div class="f wide">
        <label>枪械</label>
        <select id="gun"></select>
      </div>
    </div>
    <div class="stats" id="guninfo" style="margin-top:14px"></div>
  </div>

  <details class="card" id="partsCard" open>
    <summary><h2>② 配件（默认全部「自动」，可禁用或指定）</h2></summary>
    <div class="row" style="align-items:center;gap:12px;margin-bottom:4px">
      <button type="button" id="resetParts" style="padding:5px 14px;cursor:pointer">全部重置为默认</button>
      <span class="cfgBtns" id="partsCfg">
        <button type="button" class="cfgbtn" id="saveParts" title="保存这把枪的配件配置">保存配置</button>
        <button type="button" class="cfgbtn" id="loadParts" title="恢复这把枪上次保存的配件配置">载入</button>
        <button type="button" class="cfgbtn" id="clearParts" title="删除这把枪保存的配件配置">清除</button>
      </span>
      <span class="hint" style="margin:0">
        <b>自动</b> = 求解器自己挑（默认）　<b>禁用</b> = 该部位一个都不装　<b>具体配件</b> = 固定它
      </span>
    </div>
    <details class="notes" style="margin-top:6px;border-top:none;padding-top:0">
      <summary>说明</summary>
      <div class="notes-body">
        <ul>
          <li><b>自动</b>：求解器自己挑（默认）</li>
          <li><b>禁用</b>：该部位一个都不装（并豁免「基础配件至少 1 件」）</li>
          <li><b>具体配件</b>：固定装这一件</li>
          <li><b>基座 / 瞄准镜</b>：<b>默认不装</b>，只有手动选择才计入方案（两者联动）</li>
          <li><b>镭射</b>：默认不装（需要时手动选「自动」或具体某件）</li>
          <li>装了能解锁新槽位的配件后，对应槽位会自动出现</li>
        </ul>
      </div>
    </details>
    <div id="partsBox" class="parts-grouped"></div>
  </details>

  <div class="card">
    <h2>③ 设置条件</h2>
    <div class="fgrid">
      <div class="f">
        <label>预算（万哈夫币）</label>
        <div class="numbox">
          <input type="number" id="budget" value="10" step="1" min="0">
          <button type="button" class="reset-zero" data-for="budget" title="置 0">⓪</button>
        </div>
        <div class="budget-hint" id="budgetHint"></div>
      </div>
      <div class="f">
        <label>价格源</label>
        <!-- ★ 已隐藏「第三方市场价」：market.json 长期停在旧日期（admin 只刷交易行），
             留着会让用户切过去看到旧价/无价。select 保留（隐藏）是为了不破坏
             JS 里 $("priceSrc").onchange / .value 的引用。 -->
        <div class="pricesrc-fixed">交易行现价（moligod）</div>
        <select id="priceSrc" style="display:none">
          <option value="moligod" selected>交易行现价（moligod）</option>
        </select>
      </div>
      <div class="f">
        <label>预算口径</label>
        <select id="mode">
          <option value="parts">仅配件</option>
          <option value="total">含枪价</option>
        </select>
      </div>
      <div class="f">
        <label>消音</label>
        <select id="sil">
          <option value="auto" selected>自动（按方案比价）</option>
          <option value="off">禁用（不要消音器）</option>
          <option value="must">强制（必须带消音）</option>
        </select>
      </div>
      <div class="f">
        <label>输出方案数</label>
        <select id="topn">
          <option value="3" selected>3（默认）</option>
          <option value="5">5</option>
          <option value="8">8</option><option value="12">12</option>
          <option value="20">20</option>
          <option value="0">全部（属性不同的全列出，最多 200，较慢）</option>
        </select>
      </div>
      <div class="f">
        <label>据枪增量 ≥</label>
        <div class="numbox">
          <input type="number" id="minS" value="8" step="1">
          <button type="button" class="reset-zero" data-for="minS" title="置 0">⓪</button>
        </div>
      </div>
      <div class="f">
        <label>操控增量 ≥</label>
        <div class="numbox">
          <input type="number" id="cMin" value="-8" step="1">
          <button type="button" class="reset-zero" data-for="cMin" title="置 0">⓪</button>
        </div>
      </div>
      <div class="f">
        <label>腰射总值 ≥</label>
        <div class="numbox">
          <input type="number" id="hMin" value="0" step="1" placeholder="0 = 不限">
          <button type="button" class="reset-zero" data-for="hMin" title="置 0">⓪</button>
        </div>
        <div class="budget-hint" id="hipHint"></div>
      </div>
    </div>

    <div class="goRow">
      <button id="go">生成方案</button>
      <span class="cfgBtns" id="condCfg">
        <button type="button" class="cfgbtn" id="saveConds" title="把当前条件存到本浏览器">保存配置</button>
        <button type="button" class="cfgbtn" id="loadConds" title="恢复上次保存的条件">载入</button>
        <button type="button" class="cfgbtn" id="clearConds" title="删除已保存的条件">清除</button>
      </span>
      <span class="goHint">修改条件后点此重新求解（复杂枪约 3-10 秒）</span>
    </div>

    <details class="notes">
      <summary>说明</summary>
      <div class="notes-body">
        <ul>
          <li><b>据枪增量 ≥ N</b>　<b>操控增量 ≥ M</b>：硬约束，可填正负数（默认 据枪 <b>8</b> · 操控 <b>-15</b>，即操控最多降到 -15）。<b>填 0 = 不限制该项</b>（不是「必须 ≥ 0」）。</li>
          <li><b>腰射总值 ≥ K</b>：填的是<b>面板总值</b>（不是增量），越大越好。例：枪基础腰射 55，填 <b>100</b> → 求面板腰射 ≥ 100 的方案。<b>可超过 100</b>（游戏里面板高于 100 仍有加成），<b>填 0 = 不限</b>。</li>
          <li><b>⚠ 镭射不带腰射数值</b>：游戏里镭射的腰射加成是<b>隐性</b>的（面板不显示、需开激光才生效、多件不叠加），因此工具里<b>不计算、也不显示</b>它的腰射。</li>
          <li><b>⓪ 按钮</b>：点预算 / 据枪 / 操控 / 腰射数字框旁的 ⓪ 可快速置 0（电脑上也可<b>右键</b>点数字框）。</li>
          <li><b>消音</b>：自动 = 消音器当普通配件参与比价；禁用 = 完全排除消音器；强制 = 所有方案必须带消音器。</li>
          <li><b>预算口径</b>：仅配件 = 预算只算配件钱；含枪价 = 预算含枪本体价格。</li>
        </ul>
      </div>
    </details>
  </div>

  <div id="out"></div>

  <details class="card" id="clogCard">
    <summary><h2>④ 版本改动记录<span id="clogCnt" class="dim" style="font-weight:400"></span></h2></summary>
    <div id="clog"></div>
  </details>

  <div class="footer">
    <span class="dim">数据更新请在本地服务下访问 /admin（启动服务.bat → http://本机IP:33333/admin）</span>
  </div>
</div>

<!-- 子弹详情弹框（点击子弹表任意行弹出） -->
<div id="ammoModal" class="am-modal" hidden>
  <div class="am-box" role="dialog" aria-modal="true" aria-labelledby="ammoModalTitle">
    <button type="button" class="am-x" id="ammoModalX" title="关闭（Esc）">✕</button>
    <div id="ammoModalBody"></div>
  </div>
</div>

<script>
const GUNS = /*__DATA__*/;
const AMMO = /*__AMMO__*/;
const CRAFT = /*__CRAFT__*/;
const AMMO_EX = /*__AMMO_EX__*/;
const TUNE_DB = /*__TUNE__*/;
const BALLISTIC_MANUAL = /*__MANUAL__*/;
const CLOG = /*__CLOG__*/;
const DATES = /*__DATES__*/;
const ACN = {r:"后坐力",c:"操控",s:"稳定",h:"腰射",g:"射程%",m:"弹匣"};
const BASE = {recoil:"后坐力控制",control:"操控速度",stable:"武器稳定性",hip:"腰际射击精度"};
// 底层属性显示顺序与格式化
const DEEP_ORDER = ["射速","枪声传播距离","垂直后坐","水平后坐","垂直后坐(单/点射)","水平后坐(单/点射)",
  "枪口上跳V","枪口上跳H","开火回弹稳定","开火随机抖动","垂直视野抖动","水平视野抖动",
  "换弹时间","换弹时间(弹匣)","空仓换弹时间","开镜移速","开镜散布","弹匣容量","射击间隔","射击冷却",
  "初速(独立)"];   // ★ 补上「初速(独立)」（GRange_OnlySpeed），否则它会掉到表尾
// 哪些是“越小越好”（负数代表改善）
/* 「越小越好」的底层属性（deepDelta 据此把 Mult/Addend 换算成「改善量」）
   ★ 「射速」必须在内：deep.射速 取自 DFTTK 的 GRateOfFire，
     实测语义是「射击间隔倍率」—— 值越小 = 间隔越短 = 射速越快 = 越好。
     已用官方文案交叉验证（78 件零例外）：
       文案「优点: 连射速度」13 件 → deep.射速 全为负
       文案「缺点: 连射速度」65 件 → deep.射速 全为正
     早期版本漏登记，导致 deepDelta / deepTag / improvesDeep 三处方向全反。 */
/* ★ 「枪声传播距离」必登记：它是声学参数（越小 = 枪声传得越近 = 消音越好），
     否则 deepDelta 会把消音器的 ×0.5 误判成恶化（红），与「消音」标签自相矛盾。 */
const DEEP_LOWER_BETTER = new Set(["垂直后坐","水平后坐","垂直后坐(单/点射)","水平后坐(单/点射)",
  "枪口上跳V","枪口上跳H","开火回弹稳定","开火随机抖动","垂直视野抖动","水平视野抖动",
  "换弹时间","换弹时间(弹匣)","空仓换弹时间","开镜散布","射击间隔","射击冷却","射速","枪声传播距离"]);
const LASER_KW = ["激光镭指","战术手电","战术灯"];
/* 黑名单：名称含以下关键词的配件不参与自动推荐（脚架类：实用/PKM/SV98/AWM/QJB 两脚架、
   AUG/AK12 脚架、AUG/AK12 精英脚架长枪管、M249 脚架护木、伸缩脚架握把）*/
const EXCLUDED_KW = ["脚架"];
/* ---------- 镭射槽注册表（单一真相源）----------
   ★ 早期下拉扫 6 个槽（含 18/45），求解器只认 4 个（不含 18/45）：
     用户在下拉里能选到只装在槽18/45 的镭射，但求解器永远装不上，
     静默降级成「不装」，用户完全看不到原因。
     现在下拉、求解、诊断、指定件校验全部读同一份集合。 */
const LASER_SLOTS = ["17","19","20","14","18","45"];
/* 专用镭射槽（只装战术设备/镭射的槽，不占通用导轨位）*/
const LASER_DEDICATED_SLOTS = ["14","18","45"];
// 瞄准镜相关槽位
const MAIN_SLOT  = "11";              // 主瞄具位
const RISER_SLOTS = ["41","50"];     // 增高座瞄具位（装增高架后解锁）
const SIDE_SLOT  = "31";              // 侧瞄具位（枪自带）
// 所有瞄具类槽位：用户未手选时，不参与求解（避免自动装瞄具）
const SCOPE_SLOTS = new Set(["11","31","40","41","50","58","64"]);

/* 专用镭射槽：只装战术设备/镭射的槽（如 14「战术设备」、45「遮光罩」）。
   ★ 不能用「候选全是镭射」判定：槽17（上导轨）的候选恰好全是镭射（6/6），
     会被误判为专用槽，与槽14 同层。
   ★ 也不建议硬编码槽号：槽14 只在装了「多用途战术增高架」后才存在，
     而不同枪的专用槽集合不同，故按「槽位名」判定。 */
const LASER_ONLY_SLOT_NAMES = new Set(["战术设备","遮光罩"]);
function isDedicatedLaserSlot(sid, g){
  const nm = (g.s[sid] && g.s[sid].n) || "";
  /* 名字判定为主；若数据里槽名缺失，回退到白名单槽号（与 LASER_DEDICATED_SLOTS 一致） */
  if(!nm) return LASER_DEDICATED_SLOTS.indexOf(String(sid)) >= 0;
  return LASER_ONLY_SLOT_NAMES.has(nm);
}

/* ---------- 基础配件组（强制齐备）----------
   枪管（槽2）在 solve() 层已按枪管枚举，天然必装，不在此列。
   规则：组内「至少装 1 件」。
   primary 与 extra 的区别：枪托组的主槽是 3/67（枪托本体），28/29 是
   托腮板 / 枪托垫，属于从属槽——只有在枪没有枪托本体槽（RM277、MDR、
   QBZ95-1）时才顶替为必装槽。
   目的：预算先保证基础配件齐备，剩余预算再做专项优化，避免为了堆目标
   值把枪口 / 前握把 / 后握把 / 枪托整组丢掉。 */
const CORE_GROUPS = [
  { name:"枪口",   primary:["6","77"], extra:[] },
  { name:"前握把", primary:["8"],      extra:[] },
  { name:"后握把", primary:["1","53"], extra:[] },
  { name:"枪托",   primary:["3","67"], extra:["28","29"] },
];
/* 基础组「齐备」在软约束模式下的权重。
   目的：预算不足时「先补齐配件，再谈升级」——而不是把钱全花在一件高属性配件上。
   ★ 必须用大基数（CORE_BASE=1000）：goalVal 的量级只有几十（如 rvrh 白送 32 分），
     若基数不够大，「补一组」就会输给「买一件高目标分配件」，回到旧的升级优先行为。
   ★ 组间优先级（用户指定）：前握把 > 枪托 > 枪口 > 后握把。
     枪管（原厂=缺）排在后握把之上：它同样属「基础件」，但最贵且原厂可用。 */
const CORE_BASE = 1000;
const CORE_GROUP_W = { "前握把":5, "枪托":4, "枪口":3, "枪管":2, "后握把":1 };
/* 已齐备的基础组统计：n = 组数（含枪管），w = 优先级权重和
   ★ 必须用「基准组名」（原厂闭包，通常是槽位最全的）作为尺子：
     不同枪管开放的组数不同 —— 例如一体消音枪管没有枪口槽，
     若用各自枪管的 reqs 计数，它的 fullN 就比原厂方案少 1（不可比）。
     正确做法：当前枪管不存在的组视为「已满足」（没法装，不该惩罚）。 */
function coreStats(reqs, mk, hasBarrel, baseNames){
  const cur = new Set(reqs.map(r => r.name));
  const got = new Set();
  reqs.forEach((rq, i) => { if(mk & (1 << i)) got.add(rq.name); });
  let n = 0, w = 0;
  for(const nm of baseNames){
    if(!cur.has(nm) || got.has(nm)){ n++; w += CORE_GROUP_W[nm] || 1; }
  }
  if(hasBarrel){ n++; w += CORE_GROUP_W["枪管"] || 1; }
  return { n, w };
}
/* 齐备奖励分（并入 DP 的标量 g，保证 DP 不会把齐备方案剪掉） */
function coreBonusOf(mk, reqs, hasBarrel){
  const st = coreStats(mk, reqs, hasBarrel);
  return st.n * CORE_BASE + st.w;
}
/* 该枪实际需要满足的基础组：槽位不存在 / 无候选的组直接跳过。
   枪托组把「本体槽(3/67)」与「从属槽(28/29 枪托垫/托腮板)」合并为同一部位，
   整组只需装 1 件——避免 AUG/P90 这类枪被迫同时买下高价枪托垫与托腮板。 */
function coreReqs(slotOpts){
  const out = [];
  for(const grp of CORE_GROUPS){
    const cand = [...grp.primary, ...grp.extra].filter(s => slotOpts[s]);
    if(cand.length) out.push({ name: grp.name, slots: cand });
  }
  return out;
}

/* ---------- 筛选维度（按用户指定）---------- */
/* 底层修正的方向判定：返回 >0 改善，<0 变差，0 无影响 */
function deepDelta(name, v){
  const lower = DEEP_LOWER_BETTER.has(name);   // true = 越小越好
  let pct = 0;
  if(v.Mult_A !== undefined)      pct = v.Mult_A * 100;
  else if(v.Mult_C !== undefined) pct = (v.Mult_C - 1) * 100;
  else if(v.Addend !== undefined) pct = v.Addend;
  else return 0;
  return lower ? -pct : pct;
}
/* 配件是否“改善”某底层属性
   ★ 精确匹配：不再用 startsWith。否则查「垂直后坐」会把「垂直后坐(单/点射)」算进来，
     使筛选器的命中判定与 semVal 的计分口径不一致（筛选出的配件在评分里其实不得分）。 */
function improvesDeep(o, name){
  const d = o.d || {};
  const v = d[name];
  return v !== undefined && deepDelta(name, v) > 0;
}
/* 配件是否包含某底层属性（不看方向） */
function hasDeep(o, name){
  return (o.d || {})[name] !== undefined;
}

/* 配件是否恶化某方向后坐（Mult_A>0 / Mult_C>1 / Addend>0）
   ★ 同样改为精确匹配，与 improvesDeep 保持同一口径。 */
function worsensDeep(o, name){
  const v = (o.d || {})[name];
  if(v === undefined) return false;
  let pct = 0;
  if(v.Mult_A !== undefined)      pct = v.Mult_A * 100;
  else if(v.Mult_C !== undefined) pct = (v.Mult_C - 1) * 100;
  else if(v.Addend !== undefined) pct = v.Addend;
  return pct > 0;    // 后坐类属性：数值增大 = 变差
}

const FILTER_DEFS = [
  { id:"sil",   label:"消音",       match:(o)=> (o.pro||[]).some(t=>/消音|枪声抑制/.test(t)) },
  { id:"flash", label:"消焰",       match:(o)=> (o.pro||[]).some(t=>/火光抑制|枪焰/.test(t)) },
  { id:"mag",   label:"弹夹",       match:(o)=> (o.m!==undefined) || /弹匣|弹鼓|容弹量/.test(o.n) },
  { id:"vel",   label:"枪口初速",   match:(o)=> (o.g||0)>0 },   // ★ 不再并入 ShotDistance（那是「枪声传播距离」，与射程/初速无关）
  { id:"rof",   label:"射速",       match:(o)=> improvesDeep(o,"射速") },
  { id:"muz",   label:"枪口稳定性", match:(o)=> improvesDeep(o,"枪口上跳V") || improvesDeep(o,"枪口上跳H") },
  { id:"body",  label:"枪身稳定性", match:(o)=> improvesDeep(o,"开火回弹稳定") || improvesDeep(o,"开火随机抖动") },
  { id:"recoilV", label:"垂直后坐", match:(o)=> improvesDeep(o,"垂直后坐") },
  { id:"recoilH", label:"水平后坐", match:(o)=> improvesDeep(o,"水平后坐") },
];

/* 数值取整工具 */
const round2 = v => Math.round(v*100)/100;
const round1 = v => Math.round(v*10)/10;

/* ---------- 弹道判定 ----------
   数据口径（由 build_ballistics.py 预计算，均取「前 30 发」，不足则用全部）：
     meanY  每发垂直上抬的平均值（正=向上）
     meanH  每发水平偏移绝对值的平均值（水平左右摆动，取绝对值）
     spikeY 垂直跳跃度 = 最大单发增量 ÷ meanY（1.0=完全均匀，越大越跳）
     used   实际参与统计的发数

   枪械分三档，阈值不同（见 BT_RULES）：
     A 组 步枪 / 精确射手步枪 / 轻机枪 ：垂直 ≥6   水平 ≥2
     B 组 冲锋枪 / 手枪                 ：垂直 ≥3.3 水平 ≥1.6
     C 组 霰弹枪 / 狙击步枪 / 特殊武器   ：不判定，固定用「据枪稳定性」

   判定（只看均值）：
     meanY 达标 且 meanH 达标  -> 混合（垂直+水平）
     meanY 达标               -> 垂直
     meanH 达标               -> 水平
     都不达标                  -> 固定（不专压也能压住）

   注：spikeY（垂直跳跃度）目前只作展示，不参与判定。
       完全均匀的枪（spikeY≈1.0）即便 meanY 达标也会判为垂直，
       因为「压住一发就等于压住所有」这个特性尚需游戏内验证。 */
const BT_RULES = [
  { cats:["步枪","精确射手步枪","轻机枪"],      vY:6.0, vH:2.0, group:"A" },
  { cats:["冲锋枪","手枪"],                     vY:3.3, vH:1.6, group:"B" },
];
/* 取该枪类别对应的阈值；C 组返回 null（不判定） */
function btRule(cat){
  for(const r of BT_RULES) if(r.cats.indexOf(cat) >= 0) return r;
  return null;
}
/* 弹道倾向。返回 {k,label,desc,group} 或 null（C 组） */
const BT_TAGS = {
  v:  { k:"v",  label:"垂直",              desc:"垂直上抬显著，优先压垂直",           goal:"rv",   pri:null },
  h:  { k:"h",  label:"水平",              desc:"水平偏移显著，优先压水平",           goal:"rh",   pri:null },
  m:  { k:"m",  label:"混合",              desc:"垂直与水平均突出，两者都要兼顾",     goal:"rvrh", pri:null },
  mv: { k:"mv", label:"混合 · 优先垂直",    desc:"垂直与水平都要；预算有限时先装垂直配件", goal:"rvrh", pri:"v" },
  mh: { k:"mh", label:"混合 · 优先水平",    desc:"垂直与水平都要；预算有限时先装水平配件", goal:"rvrh", pri:"h" },
  f:  { k:"f",  label:"固定 / 纯后坐力",     desc:"弹道平缓，不专压，按总后坐力选配件",   goal:"r",    pri:null },
};
/* 弹道类型 → 建议优化方向的文案（mv/mh 必须分开写，
   否则会落到默认分支显示「无需专压」，与 CUR_HPRI 的实际行为相反）。 */
function btAdvice(bt){
  if(!bt) return "优先堆<b>据枪稳定性</b>与操控（C 组不判定弹道）";
  switch(bt.k){
    case "v":  return "优先压<b>垂直后坐</b>（垂直补偿器、骨架枪托类）";
    case "h":  return "优先压<b>水平后坐</b>（水平补偿器、斜角握把类）";
    case "mv": return "<b>垂直与水平兼顾</b>，预算有限时<b>先压垂直</b>";
    case "mh": return "<b>垂直与水平兼顾</b>，预算有限时<b>先压水平</b>";
    case "m":  return "<b>垂直与水平兼顾</b>（混合型配件）";
    default:    return "垂直与水平都平缓，<b>无需专压</b>，可把预算留给稳定性 / 操控";
  }
}
/* 弹道类型 → 筛选按钮对应的底层后坐方向（mv/mh 两个方向都要给） */
function btFilterKeys(bt){
  if(!bt) return [];
  if(bt.k === "v")  return ["垂直后坐"];
  if(bt.k === "h")  return ["水平后坐"];
  if(bt.k === "mv" || bt.k === "mh" || bt.k === "m") return ["垂直后坐","水平后坐"];
  return [];
}

function ballisticType(bal, cat, gname){
  // ★ 手工标定优先（data/ballistic_manual.json）
  if(gname && typeof BALLISTIC_MANUAL !== "undefined"){
    const mk = BALLISTIC_MANUAL[gname];
    if(mk && BT_TAGS[mk]) return BT_TAGS[mk];
  }
  if(!bal) return null;
  const rule = btRule(cat || "");
  if(!rule) return null;                       // C 组：不判定
  const mY = bal.meanY, mH = bal.meanH;
  if(mY === null || mY === undefined) return null;
  const vY = mY >= rule.vY;
  const vH = (mH !== null && mH !== undefined) && (mH >= rule.vH);
  if(vY && vH) return { k:"m", label:"混合", desc:"垂直与水平均突出，两者都要兼顾",
                        goal:"rvrh", pri:null, group:rule.group };
  if(vY)       return { k:"v", label:"垂直", desc:"垂直上抬显著（每发均值 " + mY.toFixed(2) + "）",
                        goal:"rv", pri:null, group:rule.group };
  if(vH)       return { k:"h", label:"水平", desc:"水平偏移显著（每发均值 " + mH.toFixed(2) + "）",
                        goal:"rh", pri:null, group:rule.group };
  return { k:"f", label:"固定", desc:"垂直与水平都较平缓，不专压也能压住",
           goal:"r", pri:null, group:rule.group };
}

/* 自动目标：按弹道倾向映射到优化目标。
   垂直 -> rv（降垂直后坐）   水平 -> rh（降水平后坐）
   混合 -> rvrh（垂直+水平）  固定 -> r（后坐力控制）
   C 组（霰弹枪/狙击枪/特殊武器）-> s（据枪稳定性） */
function autoGoal(g){
  if(!g) return "s";
  const bt = ballisticType(g.bal, g.c, g.n);
  if(!bt) return "s";                          // C 组 / 未标定且无数据：稳定性优先
  return bt.goal || "r";
}
/* 把 "auto" 解析为实际目标；结果缓存在 g._ag 上（每把枪只算一次）
   ★ 注意：CUR_HPRI 只在 goal==="auto" 时更新，且必须是**当前枪**的。
     调用方若先外部 resolveGoal("auto") 再把结果传给 solve()，
     中间的其它枪的 resolveGoal 会污染 CUR_HPRI。
     因此 runInner() 现在直接传 "auto"，不在外部预先解析。 */
function resolveGoal(gid, goal){
  if(goal !== "auto") return goal;
  const g = GUNS[gid];
  if(!g) return "r";
  if(g._ag === undefined) g._ag = autoGoal(g);
  // 混合弹道的优先方向（供 goalMain 加权）
  const bt = ballisticType(g.bal, g.c, g.n);
  CUR_HPRI = bt ? (bt.pri || null) : null;
  return g._ag;
}

/* 是否消音器（按游戏内文本判定）*/
function isSilencer(o){
  return (o.pro||[]).some(t => /消音|枪声抑制/.test(t));
}
/* 是否消焰器 */
function isFlashHider(o){
  return (o.pro||[]).some(t => /火光抑制|枪焰/.test(t));
}
/* 是否增高架（基座）：装在主瞄具位，解锁「增高座瞄具」附加位 */
function isRiser(n){
  return /增高架|镜座/.test(n);
}

/* ---------- 瞄具排序：按倍率升序，同倍率按价格低→高，无倍率排最后 ----------
   ★ 倍率来自 DFTTK build 的 opticProfile.magnifications（构建时注入 o.og）。
     变倍镜（如「3/7可调倍率狙击镜」）取**最小倍率**参与排序 ——
     从名称正则解析不可靠，故只认这个权威字段。
   ★ 早期实现直接按价格降序，与文档描述不符。 */
function opticMag(o){
  const v = (o && o.og) ? o.og : null;
  if(!v || !v.length) return null;
  let mn = Infinity;
  for(const x of v){
    const n = +x;
    if(isFinite(n) && n > 0 && n < mn) mn = n;
  }
  return isFinite(mn) ? mn : null;
}
function opticCmp(a, b){
  const ma = opticMag(a), mb = opticMag(b);
  if(ma === null && mb === null) return pv(b) - pv(a);   // 都无倍率：仍按价格降序
  if(ma === null) return 1;                              // 无倍率 → 排最后
  if(mb === null) return -1;
  if(ma !== mb) return ma - mb;                          // 倍率升序
  return pv(a) - pv(b);                                  // 同倍率：价格低→高
}
/* 倍率标签，例如 "1x" / "1-4x" / "3-7x" */
function opticTag(o){
  const v = (o && o.og) ? o.og.map(Number).filter(x => isFinite(x) && x > 0) : [];
  if(!v.length) return "";
  v.sort((x, y) => x - y);
  const lo = v[0], hi = v[v.length - 1];
  return (lo === hi ? lo + "x" : lo + "-" + hi + "x");
}

/* 配件显示顺序（按用户指定）：枪管→枪口→前握把→后握把→枪托→套件→镭射→基座→瞄具→侧瞄具→弹夹→弹夹套→贴片；未列出的排最后 */
const SLOT_ORDER = [
  ["2"],                    // 枪管
  ["6"],                    // 枪口
  ["8"],                    // 前握把
  ["1","53","43","51","57"], // 后握把 / 握把座
  ["3","28","29","67","60","68"], // 枪托（含枪托垫、托腮板）
  ["38","37","46"],         // 套件（枪托套件、护木套件、上护木）
  ["11","41","50","40"],    // ★ 瞄具（瞄准镜 / 增高座 / 上副瞄具）
  ["31"],                   // ★ 侧瞄具
  ["14","17","18","19","20","45","73"], // 镭射（战术设备 / 导轨 / 遮光罩）
  ["5","12"],               // 弹匣
  ["44","56"],              // 弹匣套
  ["30","32","34","35","4"], // 贴片
  ["10","36"],              // 脚架
];
const SLOT_RANK = (() => {
  const m = {};
  SLOT_ORDER.forEach((arr, i) => arr.forEach(s => { m[s] = i; }));
  return m;
})();
function slotCmp(a, b){
  const ra = SLOT_RANK[a], rb = SLOT_RANK[b];
  if(ra === undefined && rb === undefined) return (+a) - (+b);
  if(ra === undefined) return 1;
  if(rb === undefined) return -1;
  if(ra !== rb) return ra - rb;
  return (+a) - (+b);
}

/* ---------- 闭包：配件解锁配件 ---------- */
function expand(gid, picks){
  const g = GUNS[gid], u = g.u;
  /* 槽位占用：sid -> 配件ID；isDef: sid -> 该槽装的是否为「出厂默认件」
     picks 里的（枪管/镭射/用户手选）视为玩家主动装配，优先级最高。
     ★ 修复：default(出厂默认) 只在槽位空着时生效，且可被 forced(条件强制) 顶掉。
     旧实现把 default 无条件并进 active，导致换枪管后原厂的槽位依然存在——
     例：AUG 换「晨零一体消音管」本应禁用枪口槽，却仍能装枪口。 */
  const occ = {}, isDef = {}, active = new Set();
  const refresh = () => {
    active.clear(); active.add(gid);
    for(const sid in occ) active.add(occ[sid]);
  };
  for(const sid in picks){ occ[String(sid)] = String(picks[sid]); isDef[String(sid)] = false; }
  refresh();
  /* def=true 表示这是出厂默认件：可被 forced 覆盖，但不能覆盖别人 */
  const mount = (sid, iid, def) => {
    sid = String(sid); iid = String(iid);
    const cur = occ[sid];
    if(cur === iid) return false;
    if(cur !== undefined){
      // 槽已被占：仅当「现有是默认件、新来的是强制件」时才允许替换
      if(!(isDef[sid] && !def)) return false;
    }
    occ[sid] = iid; isDef[sid] = def;
    refresh();
    return true;
  };
  for(let k=0;k<30;k++){
    let ch=false;
    // ① 条件强制装配：优先级高于出厂默认
    for(const r of u.f){
      if(!active.has(String(r.trigger))) continue;
      if(mount(r.slot, r.item, false)) ch=true;
    }
    // ② 出厂默认装配：只填空槽，兜底用
    for(const r of (u.a || [])){
      const cond = r.cond || {};
      if(cond.type === "anyMounted" && !(cond.itemIds||[]).some(x=>active.has(String(x)))) continue;
      if(mount(r.slot, r.item, true)) ch=true;
    }
    if(!ch) break;
  }
  const ids = {};
  for(const pid of active){
    const pv = u.pv[pid];
    if(!pv) continue;
    for(const sid in pv){
      (ids[sid] = ids[sid] || new Set());
      for(const o of pv[sid]) ids[sid].add(+o);
    }
  }
  for(const r of u.f){
    if(active.has(String(r.trigger))){ (ids[r.slot] = ids[r.slot] || new Set()).add(+r.item); }
  }
  const out = {};
  for(const sid in g.s){
    const sv = g.s[sid];
    const opts = sv.o.filter(o => (ids[sid]||new Set()).has(o.i) && !EXCLUDED_KW.some(kw => (o.n||"").includes(kw)));
    if(opts.length) out[sid] = {n:sv.n, o:opts};
  }
  return out;
}

/* ---------- 弹匣候选 ----------
   ★ 不再做容量筛选（不限 / 不缩容 / 仅 30-45 已全部移除）。
     弹匣槽（5/12）直接使用 expand() 后的「该枪实际可装」候选，
     用户在配件区能看到完整列表并任选。
   ★ 历史：早期硬编码「仅 30/45 发」，导致 AUG(60发) / AKM(40发) / PKM(75发) 等
     24 个弹匣槽被清空（全库 52 把枪里 46 把首方案不装弹匣），且轻机枪出现
     「基础 100 发 → 装 30 发」的降级。 */
const MAG_SLOTS = new Set(["5","12"]);
/* 弹匣操控惩罚加重的枪（官方 change 里忽略扩容弹匣 control 惩罚的几把）。
   ★ 只有名单内的枪会乘 MAG_PEN_FACTOR，其余枪按显示值计算 ——
     与 README「已知偏差」章节的口径一致。 */
const MAG_PENALTY_GUNS = new Set(["MK4冲锋枪","MDR战斗步枪","SR-3M紧凑突击步枪","93R","SVD狙击步枪"]);
const MAG_PEN_FACTOR = 2;

const isLaser = n => LASER_KW.some(k => n.includes(k));
const gv = (o,k) => o[k] || 0;

/* ---------- 腰射（腰际射击精度）口径 ----------
   ★ 镭射的腰射加成是**隐性**的，游戏面板不显示对应数值：
       ① 必须游戏内开启激光才实际生效，关掉就没有；
       ② 装了多个镭射也只算一个（不叠加）。
     「游戏里没有对应数值」= 工具就不该把它当属性算，也不该显示。
   ★ 已在数据生成层（tools/build_html.py main()）直接不给镭射件写 h 字段，
     因此下面这层「运行时再挡一次」只是防御性兜底：
     若将来有人从别的路径注入了 h，也不会被计入腰射总量。
     全部下游（腰射总量、硬约束、排序、评分、配件行标签、方案签名）
     都统一走 hipVal，保证口径只有一处。 */
function hipVal(o){
  if(!o) return 0;
  if(isLaser(o.n)) return 0;
  return o.h || 0;
}
/* 弹匣容量（绝对值）：优先显示属性 m，其次底层 Initial。
   用于「自动方案只考虑 30 / 45 发弹匣」的筛选。 */
function magCap(o){
  if(o.m !== undefined && o.m !== null) return o.m;
  const d = o.d || {};
  return (d["弹匣容量"] && d["弹匣容量"]["Initial"] !== undefined) ? d["弹匣容量"]["Initial"] : null;
}

/* 「全部方案」模式的硬上限（topn=0）。
   ★ 早期 runInner 把 0 隐式转成 40，但下拉写的是「全部（属性不同的全列出）」，
     属于界面承诺与实际行为不一致。现在用显式常量，并在结果标题里
     告诉用户「可行解 N 个 / 已输出 M 个」。 */
const ALL_CAP = 200;
/* 当前价格源：moligod = 交易行现价(po)，market = 第三方市场价(pm)
   ★ 已移除「官方均价」选项：官方 avgPrice 是成交均价，系统性偏低，页面不再提供。
     official 分支保留仅为兼容旧数据/脚本调用。 */
let PRICE_SRC = "moligod";
/* 取价格：obj 可为枪或配件；数据缺失时逐级回退 */
function pv(obj){
  if(!obj) return 0;
  if(PRICE_SRC === "moligod"){
    const o = obj.po;
    if(o !== undefined && o !== null && o > 0) return o;
    const m = obj.pm;
    if(m !== undefined && m !== null) return m;
    return obj.p || 0;
  }
  if(PRICE_SRC === "market"){
    const m = obj.pm;
    if(m !== undefined && m !== null) return m;
  }
  return obj.p || 0;
}
/* 格子价：交易行价格 ÷（宽×长），仅 moligod 有尺寸数据时可用 */
function boxPrice(obj){
  if(!obj || !obj.bx || !obj.bx[0] || !obj.bx[1]) return null;
  const v = pv(obj);
  if(!v) return null;
  return v / (obj.bx[0] * obj.bx[1]);
}

/* 方案排序：目标值降序 → 其余项 → 可精校 → 花费升序 */
function solCmp(a, b, goal){
  /* ★ 硬约束解必须无条件排在降级（软约束）解之前。
     早期只比 fullN/wSum，而 fullN 的基准是「原厂闭包的组名」，
     不同枪管、不同闭包下算出的 fullN 不一定可比 ——
     实测会出现「缺件的降级解因为 wSum 算得大而排到齐备解前面」。
     先按 soft 分层，再在同层内比齐备度，才能保证
     「有齐备解就不展示缺件解优先」的语义。 */
  if(!!a.soft !== !!b.soft) return a.soft ? 1 : -1;
  /* ★ 分层排序：「齐备组数」优先于「目标值」。
     用户要求：预算不足时先补齐基础件（前握把 > 枪托 > 枪口 > 后握把 > 枪管），
     剩余的钱才用于升级最有性价比的配件。
     「枪管」也算一组：不换枪管（原厂）= 缺该组。
     硬约束轮的方案齐备度一致（均含枪管 + 4 组），故自然退化为按目标值排；
     软约束轮（预算买不起基础件）才会真正按齐备度分层。 */
  if(a.fullN !== undefined && b.fullN !== undefined){
    if(a.fullN !== b.fullN) return b.fullN - a.fullN;   // 先比齐备组数
    if(a.wSum  !== b.wSum ) return b.wSum  - a.wSum;    // 再比优先级权重
  }
  // 1. 后坐力分降序（底层后坐改善 + 伤害/射速/初速等级分）
  if(b.g !== a.g) return b.g - a.g;
  /* 2. 显示属性降序
     ★ 排序键根据「用户是否设限」动态决定：
       用户把某项置 0 = 明确声明「不关心这项」，那它就不应该主导排序。
       否则会出现「花 9.2 万买操控+9/稳定-4」的荒谬结果，
       而明明有个 2.5 万、稳定+3、goalVal 完全相同的件。
     ★ 后坐力 r 始终参与排序：它是面板主属性，且与目标强相关。 */
  if((b.r||0) !== (a.r||0)) return (b.r||0) - (a.r||0);
  const cmpC = (USER_C_MIN !== 0);   // 操控设限时才比操控
  const cmpS = (USER_S_MIN !== 0);   // 据枪设限时才比稳定
  const cmpH = (USER_H_MIN !== 0);   // 腰射设限时才比腰射
  if(cmpC && (b.c||0) !== (a.c||0)) return (b.c||0) - (a.c||0);
  if(cmpS && (b.s||0) !== (a.s||0)) return (b.s||0) - (a.s||0);
  /* ★ 腰射设了目标时，腰射优先于其他次级属性（用户要求「越大越好」）。
     a.h / b.h 已是「无条件腰射增量」（不含镭射），与显示口径一致。 */
  if(cmpH && (b.h||0) !== (a.h||0)) return (b.h||0) - (a.h||0);
  /* ★ 两项都未设限时，仍按「不恶化」的方向做次级排序：
     先比稳定（因为它影响压枪手感），再比操控。
     这样在 goal 完全相同时，不会选「稳定更差」的件。 */
  if(!cmpC && !cmpS){
    if((b.s||0) !== (a.s||0)) return (b.s||0) - (a.s||0);
    if((b.c||0) !== (a.c||0)) return (b.c||0) - (a.c||0);
  }
  // 3. 可精校项降序
  if(b.tune !== a.tune) return b.tune - a.tune;
  // 4. 最后才比花费
  return a.cost - b.cost;
}

/* 目标取值：
   r/s/c/h  -> 显示属性增量
   rv       -> 垂直后坐改善量（越大越好）
   rh       -> 水平后坐改善量（越大越好）
*/
const DEEP_GOAL = { rv:"垂直后坐", rh:"水平后坐" };
/* ---------- 特殊属性分级（等级顺序 = 用户定的优先级）----------
   1 伤害      永远优先
   2 射速      缩短 TTK，其次
   （3 后坐力   由主目标分 goalMain 承担，不占等级编号；
                「垂直 / 水平」按枪械弹道倾向自动决定 auto → rv / rh / rvrh，
                主要落在枪口、前握把）
   3 初速      再次（原「射程」从第 2 级降下来）
   4 弹夹      有属性加成、性价比高才考虑
   5 机动      开镜移速 / 射击间隔 / 射击冷却
   6 抖动类    开火枪身稳定性 / 枪口上跳 / 视野抖动 / 开镜散布 —— 最低
               （用户：这些实际不重要，只有特殊武器才需要，从 4 级移到最后一档）

   每级基础权重（折算成「等效目标值」）：
     ★ 量级参照 R_W（面板 1 点后坐 = 0.2 分）：
         伤害 1.0 分  →  等效面板后坐 5 点（一条「爆头伤害」文案，合理）
         射速 2.0 分  →  按中位 15% 归一，即 +1% 射速 ≈ 0.13 分
         初速 1.0 分  →  按中位 30% 归一，即 +1% 初速 ≈ 0.03 分
     早期 1 级权重为 8.0，等价于「一条无任何数值的伤害文案 = 40 点面板后坐力」，
     实测会让 r+4/s-6 的枪管压过 r+9/s+4 的枪管（M4A1 实测），故下调。
     ★ 4/5/6 级（弹夹 / 机动 / 抖动）未列在 GRADE_W 里 → specScore 恒不为其计分；
       它们仍会出现在 specGrades 与筛选器里，仅不参与评分。
*/
/* ★ 等级权重（GRADE_W）—— 单位：等效目标分
   量级参照：面板后坐力 1 点 = 0.2 分（R_W），深度后坐改善 1% = 1 分

   【为何 1 级伤害从 1.0 上调到 6.0】
   实测 M7 两个枪管：
     M7实用长枪管      r+9 / 初速+18%          → goalVal 2.40（1.8 后坐 + 0.6 初速）
     M7堤风超长枪管    击发伤害 / 初速+30%      → goalVal 2.00（0 + 1.0 伤害 + 1.0 初速）
   结果是「带质变级击发伤害 + 初速更高」的堤风管 goalVal 反而更低，
   即使预算 100 万也永远选不到它 —— 因为 1 点伤害只值 1.0 分，
   压不过 9 点面板后坐（1.8 分）。

   伤害是「阶梯式质变」（弹匣数减少 / TTK 降低一档），不是线性收益，
   与后坐力的「每点递减」不可同量纲。上调到 6.0 分后：
     堤风 = 6.0(伤害) + 1.0(初速) = 7.0  >  实用管 2.4
   即「有击发伤害的枪管」在无硬约束冲突时会被正确优先。
   ★ 注意：该权重只影响排序，不影响任何硬约束（据枪/操控下限）判定。 */
const GRADE_W = { 1: 6.0, 2: 2.0, 3: 1.0 };
/* 只保留 1 伤害 / 2 射速 / 3 初速（用户定）；弹夹、机动、抖动不再参与评分。*/

/* 判断配件属于哪些特殊等级，返回 [{lv, amount}]（amount = 该级的改善量） */
function specGrades(o, baseMag){
  const out = [];
  const d = o.d || {};
  const pro = (o.pro || []).join(" ") + " " + (o.con || []).join(" ");

  // ---- 1 级：伤害（官方文案标记，无数值 -> amount 固定为 1）----
  if(/击发伤害|爆头伤害|腹部伤害|四肢伤害|特殊伤害/.test(pro)){
    out.push({ lv:1, amount:1, label:"伤害" });
  }
  // ---- 3 级：初速（射程% / 初速）----
  let vel = 0;
  if(o.g) vel += o.g;                                   // 显示属性 rangePct（真·优势射程）
  /* ★ 不再累加 d["有效射程"]：ShotDistance 实为「枪声传播距离」，
       旧代码误当射程，(0.5-1)*100 = -50 会把消音器初速分直接打成负分。 */
  for(const k in d){                                    // 初速(独立)
    if(k.indexOf("初速") === 0) vel += deepDelta(k, d[k]);
  }
  if(vel > 0) out.push({ lv:3, amount:vel, label:"初速" });
  // ---- 2 级：射速 ----
  if(d["射速"]) {
    const v = deepDelta("射速", d["射速"]);
    if(v) out.push({ lv:2, amount:v, label:"射速" });
  }
  // ---- 6 级（最低）：抖动类（枪身抖动 / 枪口上跳 / 视野抖动 / 开镜散布）----
  let stab = 0;
  for(const g of DEEP_SEM_GROUPS){
    if(g.key === "枪身稳定" || g.key === "视野稳定" || g.key === "枪口上跳"){
      const v = semVal(o, g.names);
      if(v !== null && v > 0) stab += v;
    }
  }
  if(d["开镜散布"]){
    const v = deepDelta("开镜散布", d["开镜散布"]);
    if(v) stab += v;
  }
  if(stab > 0) out.push({ lv:6, amount:stab, label:"抖动" });
  // ---- 4 级：弹夹 ----
  // 弹匣容量：两种写法（显示属性 m / 底层 Initial），只取其一，避免重复计分。
  // 换算成「相对基础容量的百分比」，与其它级别量纲一致（参考值 75）。
  // ★ 弹夹的负值必须如实计入（换弹惩罚、操控惩罚由主目标分另行扣减）。
  let mag = 0;
  let isMag = false;      // 只有「确实是弹匣」的配件才走 5 级，否则任意负操控配件都会凭空多一个扣分
  const cap = (o.m !== undefined && o.m !== null) ? o.m
            : (d["弹匣容量"] && d["弹匣容量"]["Initial"] !== undefined ? d["弹匣容量"]["Initial"] : null);
  // 容量收益封顶 +100%：否则低容量枪（M14 20发->50发）会算出 +150%~375%，把高操控弹鼓推成必选。
  if(cap !== null){
    isMag = true;
    if(baseMag) mag += Math.min(100, (cap - baseMag) / Math.max(1, baseMag) * 100);
    else if(d["弹匣容量"] && d["弹匣容量"]["Addend"] !== undefined)
      mag += d["弹匣容量"]["Addend"] * 3;
  }
  for(const k of ["换弹时间","换弹时间(弹匣)","空仓换弹时间"]){
    if(d[k]){ isMag = true; mag += deepDelta(k, d[k]); }
  }
  // 弹匣的显示属性惩罚（操控/后坐/稳定）必须计入评分，且只对弹匣生效
  if(isMag){
    const MAG_PEN = 4;    // 1 点显示属性惩罚 ~= 4%
    for(const ak of ["c","r","s"]){
      const av = gv(o, ak);
      if(av < 0) mag += av * MAG_PEN;
    }
  }
  if(isMag && mag) out.push({ lv:4, amount:mag, label:"弹夹" });
  // ---- 5 级：机动（开镜移速 / 射击间隔 / 射击冷却）----
  let mob = 0;
  if(d["开镜移速"]) mob += deepDelta("开镜移速", d["开镜移速"]) * 100;
  for(const k of ["射击间隔","射击冷却"]){
    if(d[k]) mob += deepDelta(k, d[k]);
  }
  if(mob) out.push({ lv:5, amount:mob, label:"机动" });
  return out;
}

/* 各级「参考值」：把不同量纲的 amount 归一化到同一尺度（取该级正向配件的中位数）。
   LV1 伤害   无数值，固定按 1 计
   LV2 射速   中位 15（射速%）
   LV3 初速   中位 30（射程% / 初速%）
   LV4 弹夹   中位 75（容量变化% + 换弹%）
   LV5 机动   中位 8（开镜移速% + 射击间隔%）
   LV6 抖动   中位 36（枪身抖动 + 视野抖动 + 枪口上跳，合计%）
*/
const GRADE_REF = { 1: 1, 2: 15, 3: 30, 4: 75, 5: 8, 6: 36 };
/* 当前求解枪械的基础弹匣容量（由 solve / solveOne / diagnose 设置），
   用于把弹匣容量换算成「相对基础值的百分比」。 */
let CUR_BASE_MAG = null;
/* ★ 用户当前设定的据枪/操控下限（0 = 不设限）。
   供 solCmp 决定「哪些显示属性参与排序」：
   用户把某项置 0 = 明确不关心该项，那它就不应该主导排序，
   否则会出现「花 9.2 万买操控+9/稳定-4」而放弃「2.5 万/稳定+3」的荒谬结果。 */
let USER_S_MIN = 0;
let USER_C_MIN = 0;
let USER_H_MIN = 0;   // 腰射（腰际射击精度）增量下限，0 = 不设限
/* 保留字段：曾用于「预算充裕度 → 等级权重」的动态分级，
   但该分级函数从未被接入 specScore（历史遗留）。
   实测「去掉全部等级分」对配件利用率几乎无影响（18.3% → 18.3%），
   说明等级分不是多样性的瓶颈，因此不再引入动态分级，避免增加不可解释的参数。 */

/* 特殊属性等级分：各级 amount 先按参考值归一化，再乘权重与总系数。
   返回 (正=改善，负=恶化)，量级约 ±20。 */
function specScore(o, baseMag){
  if(baseMag === undefined || baseMag === null) baseMag = CUR_BASE_MAG;
  let sc = 0;
  for(const g of specGrades(o, baseMag)){
    const ref = GRADE_REF[g.lv] || 1;
    sc += (g.amount / ref) * (GRADE_W[g.lv] || 0);
  }
  return sc;   // 固定量级：等级分排在后坐力分之后
}

/* 目标值 = 主目标分 + 特殊等级分
   ┌ 主目标分 goalMain   当前目标(后坐/操控/稳定/腰射/垂直/水平)的增量
   └ 特殊等级分 specScore  1~6 级特殊属性（伤害→射程→射速→抖动→弹夹→机动）
                           已归一化，量级约 ±20，与主目标分同级

   为何不再叠加旧的 signalVal：
   射速/初速/伤害原本由 signalVal 单独加分，现在已并入 specScore 的 2/3 级，
   叠加会重复计分，故移除。 */
/* 显示属性「后坐力」的权重：0.2 分 / 面板 1 点
   ★ 为什么必须计入评分（而不是只做同分排序）：
     DP 的剪枝键是 (稳定, 操控, 基础组掩码)，**不含显示后坐力**；
     同一状态内按「同分取最便宜」剪枝 → 面板后坐力更高但更贵的配件会被剪掉。
     例如 M7 后握把：侵袭(r32,+3) 被 飓风D-1(r29,+0) 剪掉。
     计入后：侵袭 65.5+6.4 > 飓风 65.5+5.8，能在 DP 里存活并被选中。*/
const R_W = 0.2;

/* ---------- 腰射权重（仅在用户设了腰射目标时启用）----------
   ★ 为什么必须进 goalVal 而不是只做后置过滤：
     DP 的剪枝键是 (据枪, 操控, 基础组掩码)，不含腰射；
     同一状态内按「同分取最便宜」剪枝 → 腰射更高但更贵的件会被剪掉。
     实测：hMin=24 时 DP 只活下来 1 个方案，因为腰射件全在前沿里被淘汰了。
     用户要求「填 100 就生成满腰射」，也就是腰射要能被主动优化，
     所以设了目标时给腰射 1 分/点，让它在 DP 里参与竞争。
   ★ 未设目标（CUR_HIP_W = 0）时该项恒为 0，行为与旧版逐字节一致。 */
let CUR_HIP_W = 0;

function goalVal(o, goal){
  let v = goalMain(o, goal) + specScore(o) + gv(o, "r") * R_W;
  if(CUR_HIP_W) v += hipVal(o) * CUR_HIP_W;   // 镭射腰射不计入（见 hipVal）
  return v;
}
/* 同一「语义组」的底层属性去重表。
   这些项描述的是同一件事，若同时出现不应叠加计分（避免双重惩罚/双重奖励）：
     垂直后坐                          -> 「垂直后坐」（全自动）
     水平后坐                          -> 「水平后坐」（全自动）
     垂直后坐(单/点射) / 水平后坐(单/点射) -> 「单点后坐」（单发 / 点射模式，独立）
     开火随机抖动 / 开火回弹稳定        -> 同为「枪身开火稳定性」
     垂直视野抖动 / 水平视野抖动        -> 同为「开火视野稳定性」
     换弹时间 / 换弹时间(弹匣) / 空仓换弹时间 -> 同为「换弹」
   组内取「最差值」（恶化优先），组间相加。 */
const DEEP_SEM_GROUPS = [
  { key:"垂直后坐",  names:["垂直后坐"] },
  { key:"水平后坐",  names:["水平后坐"] },
  /* ★ 「单/点射」是单发 / 点射模式下的独立后坐参数，不是全自动后坐。
     早期把它并进垂直 / 水平组，于是死寂消音器的 -32% 被当成「全自动后坐改善」，
     目标分凭空虚高 32 分（实测 49 把枪里 36 把因此选中死寂）。
     现在独立成组：只参与「恶化扣分」，不再冒充全自动后坐的改善来源。 */
  { key:"单点后坐",  names:["垂直后坐(单/点射)","水平后坐(单/点射)"] },
  { key:"枪身稳定",  names:["开火随机抖动","开火回弹稳定"] },
  { key:"视野稳定",  names:["垂直视野抖动","水平视野抖动"] },
  { key:"换弹",      names:["换弹时间","换弹时间(弹匣)","空仓换弹时间"] },
  { key:"枪口上跳",  names:["枪口上跳V","枪口上跳H"] },
];
/* 取某「语义组」在本配件上的净改善量：组内取最小值（恶化优先）
   ★ 必须「精确匹配」names 里列出的键。
     早期用 k.startsWith(n) 做前缀匹配，会把「垂直后坐(单/点射)」吞进「垂直后坐」组。
     这与上面的分组缺陷互为掩护：只改分组不改匹配、或只改匹配不改分组，都完全无效
     （实测两种单改方案对「死寂消音器胜率」均为 0 影响，必须同时改）。 */
function semVal(o, names){
  const d = o.d || {};
  let worst = null;
  for(const n of names){
    const v = d[n];
    if(v === undefined) continue;
    const dv = deepDelta(n, v);
    if(worst === null || dv < worst) worst = dv;   // 恶化优先
  }
  return worst;
}

/* 主目标分（不含实用信号）：
     goal="s"/"c"/"h" -> 直接取显示属性增量，再叠加「本方向底层恶化」的惩罚
     goal="rv"/"rh"   -> 取对应底层语义组的净改善量
     goal="rvrh"      -> 垂直与水平各半
   底层聚合规则：同语义组取最差值（恶化优先），组间相加。
   ★ 修复要点：旧实现 `let best = 0; if(dv>best) best=dv;` 只保留「最大改善」，
     恶化一律被当成 0 丢弃。于是「折叠握把」(垂直后坐+12%) 在目标为据枪稳定性时
     只算到 s+5，白拿 12% 后坐恶化 —— 这正是「只看增益、无视减益」的根源。 */
/* 【新规则】配件评分只看「后坐力」：
     操控 / 稳定 不再参与评分，只作为网页设定的硬约束（稳定≥minS、操控≥cMin）
     腰射同样不计分。
   混合弹道（mv/mh）的优先方向由全局 CUR_HPRI 决定（见 resolveGoal）。*/
let CUR_HPRI = null;      // "h" = 混合优先水平；"v" = 混合优先垂直；null = 无优先

function goalMain(o, goal){
  if(goal === "rvrh"){
    // 混合目标：优先方向 ×1.0、次方向 ×0.5
    // 预算只够装一件时，优先方向的配件得分更高 → 先装它；预算够则两个都装
    const a = goalMain(o, "rv"), b = goalMain(o, "rh");
    if(CUR_HPRI === "h") return (a * 0.5 + b * 1.0) / 1.5;
    if(CUR_HPRI === "v") return (a * 1.0 + b * 0.5) / 1.5;
    return (a + b) / 2;
  }
  const dk = DEEP_GOAL[goal];
  if(!dk){
    /* 显示属性目标（r/s/c/h）
       = 显示属性增量 + 「所有底层语义组的净恶化」惩罚。
       ★ 恶化一律扣分，不因当前目标不同而豁免。
         例：折叠握把 显示 s+5，但底层「垂直后坐 +12%」是硬伤，
             即便目标选「据枪稳定性」也必须扣 —— 否则它会白送 12% 后坐恶化。
       ★ 改善项不额外加分：显示属性与底层项语义重叠，
         重复奖励会把「靠显示属性已得高分」的配件再抬高一次。
         （底层方向目标 rv/rh 不受此限，它们的目标本身就是底层项，见下方分支。） */
    /* 【新规则】只看目标对应的显示属性（如固定弹道看「后坐力控制」r）。
       操控/稳定不参与评分，因此这里不再做「综合抵消」。*/
    let base = gv(o, goal);
    for(const g of DEEP_SEM_GROUPS){
      const v = semVal(o, g.names);
      if(v !== null && v < 0) base += v;
    }
    return base;
  }
  // 底层方向目标（rv / rh）：目标方向的改善 - 另一方向的恶化
  const grp = DEEP_SEM_GROUPS.find(g => g.key === dk);
  if(!grp) return gv(o, goal);
  const v = semVal(o, grp.names);
  let base = (v === null ? 0 : v);
  /* ★ 另一方向（垂直/水平）的恶化必须扣分，否则会出现：
       共振三代握把  垂直 -32%（好）+ 水平 +16%（恶化）
       → 标定「垂直」时白拿 32 分，实际净收益只有 16 分
     现在：基层改善都要算——改善与恶化相抵。 */
  for(const g of DEEP_SEM_GROUPS){
    if(g.key === grp.key) continue;          // 目标方向已在上面计入
    const v2 = semVal(o, g.names);
    if(v2 !== null && v2 < 0) base += v2;    // ★ 任何方向的恶化都要扣（互冲不能漏）
  }
  return base;
}

/* 互斥校验（E1 修正版）：新装配件 newObj 是否与 np 里已有配件互相占用槽位。
   occ = { eoStr, itemSlots, eoKeys } 由 buildOcc() 在 solveOne 入口预计算：
     eoStr     : { itemId(string): [槽ID(string)...] }
     itemSlots : { itemId(string): [可装槽ID(string)...] }   反向索引（1:N，同一配件可能多个槽）
     eoKeys    : eoStr 的键数组（≤4 个）
   只遍历 eoKeys（≤4）而非常 np（~17），且无 String() 运行时转换。
   ★ E1 修正点：② 循环必须验证「槽里装的确实是 iid」（cand.i === iid）；
     否则当某槽装了另一个配件时，会误以为 iid 已装。
   注意：只检查「新装 vs 已有」；fixed 内部两件互相冲突不在本函数职责内。 */
function buildOcc(g){
  const eo = g.eo || {};
  const eoStr = {}, itemSlots = {};
  for(const iid in eo) eoStr[iid] = eo[iid].map(String);
  for(const sid in g.s) for(const o of g.s[sid].o){
    (itemSlots[String(o.i)] ||= []).push(sid);
  }
  return { eoStr, itemSlots, eoKeys: Object.keys(eoStr) };
}
function occOK(occ, np, newSid, newObj){
  const eoStr = occ.eoStr, itemSlots = occ.itemSlots, eoKeys = occ.eoKeys;
  // ① 新配件声明的占用槽，是否已被 np 中其他配件占据
  const own = eoStr[newObj.i];
  if(own !== undefined){
    for(let i=0;i<own.length;i++){
      const k = own[i];
      if(k !== newSid && np[k] !== undefined) return false;
    }
  }
  // ② 已有配件（只遍历 eo 的键，≤4）的占用声明，是否覆盖了新配件的槽位
  for(let i=0;i<eoKeys.length;i++){
    const iid = eoKeys[i];
    const slots = itemSlots[iid];
    if(slots === undefined) continue;
    // 该配件是否真的装在 np 里？逐个检查它的可装槽位（必须验证槽里的配件就是 iid）
    let mounted = false;
    for(let s=0;s<slots.length;s++){
      const sk = slots[s];
      if(sk === newSid) continue;
      const cand = np[sk];
      if(cand !== undefined && String(cand.i) === iid){ mounted = true; break; }
    }
    if(!mounted) continue;
    const occ2 = eoStr[iid];
    for(let j=0;j<occ2.length;j++){ if(occ2[j] === newSid) return false; }
  }
  return true;
}

/* ---------- 自动补前置配件 ----------
   槽位不是全部常驻：「配件解锁配件」。
   例：QBZ95-1 不装护木套件(槽37)就没有瞄准镜槽(11)；
       SVD 不装护木(槽4)就没有前握把槽(8)。

   用户手选瞄具/镭射等时，其槽位可能需要先装某个配件才解锁。
   本函数反查 providers，找出需要补装的前置件，返回 {槽:配件ID}。

   groups: [[槽,...], ...]  每组「有一个可用」即可（导轨 4 选 1 之类）。
   opts.maxCost: 允许的补件总成本上限（默认不限）。超过则返回 null ——
     调用方应将其视为「不补件」并继续求解，而不是判定整枪无解。
   ★ 修复：早期实现取「第一个能提供目标槽的配件」，不看价格。
     实测 M14 为了装一个 ¥27,781 的镭射，会补上 ¥196,274 的「M14先进枪身系统」，
     直接把 20 万预算挤爆 → 整枪无解（SKS ¥75,311 / AWM ¥48,712 同理）。
     现在改为「每轮选最便宜的可挂载件」，并受 maxCost 限制。
   返回 null 表示无法满足（找不到前置件，或补件超预算）。 */
function unlockCost(gid, extra){
  const g = GUNS[gid];
  let c = 0;
  for(const sid in extra){
    const o = (g.s[sid] || {o:[]}).o.find(x => String(x.i) === String(extra[sid]));
    if(o) c += pv(o);
  }
  return c;
}
function unlockFor(gid, base, groups, opts){
  opts = opts || {};
  const maxCost = (opts.maxCost === undefined) ? Infinity : opts.maxCost;
  const g = GUNS[gid];
  const extra = {};                                    // 需补装 {槽:件ID}
  const pending = groups.map(gp => gp.slice());
  const triedHost = new Set();
  for(let k = 0; k < 24; k++){
    const so = expand(gid, Object.assign({}, base, extra));
    const remain = pending.filter(gp => !gp.some(s => so[s]));
    if(!remain.length) return (unlockCost(gid, extra) > maxCost) ? null : extra;
    /* ① 优先：在「已解锁的槽」里找可挂载的前置件，取最便宜的一个 */
    let best = null;
    for(const gp of remain){
      for(const tgt of gp){
        for(const pid in g.u.pv){
          if(!g.u.pv[pid][tgt]) continue;              // 该件不提供目标槽
          let host = null;
          for(const sid in g.s){
            if(g.s[sid].o.some(o => String(o.i) === pid)){ host = sid; break; }
          }
          if(host === null) continue;                  // 不在候选表，无法主动装
          if(extra[host] !== undefined) continue;      // 该槽已补过
          if(!so[host]) continue;                      // 该槽自己还没解锁
          const o = g.s[host].o.find(x => String(x.i) === pid);
          const pr = o ? pv(o) : 0;
          if(!best || pr < best.price) best = { host: host, pid: pid, price: pr };
        }
      }
    }
    if(best){
      extra[best.host] = +best.pid;
      if(unlockCost(gid, extra) > maxCost) return null;   // 早停：已超预算
      continue;
    }
    /* ② 退而求其次：前置件所在槽自己也没解锁 → 该槽加入待解锁队列 */
    let added = false;
    for(const gp of remain){
      for(const tgt of gp){
        for(const pid in g.u.pv){
          if(!g.u.pv[pid][tgt]) continue;
          let host = null;
          for(const sid in g.s){
            if(g.s[sid].o.some(o => String(o.i) === pid)){ host = sid; break; }
          }
          if(host === null || extra[host] !== undefined) continue;
          if(!so[host] && !triedHost.has(host)){
            triedHost.add(host);
            pending.push([host]);
            added = true;
            break;
          }
        }
        if(added) break;
      }
      if(added) break;
    }
    if(!added) return null;
  }
  return null;
}

/* ---------- 求解：按枪管枚举 + 槽位 DP ---------- */
function solve(gid, budget, minS, cMin, hMin, goal, wantLaser, topn, scopeCfg, needSil){
  const g = GUNS[gid];
  if(!g) throw new Error("solve: 未知枪械 " + gid);
  /* ★ 参数防错位断言。
     历史事故：调用方漏传 hMin 时，字符串（"auto"/"r"）会落到 hMin，
     布尔值落到 goal，于是腰射被当成 100+ 启用、目标变成非法值，
     结果仍能返回一堆方案，但完全不是调用方想要的 —— 静默错误。
     现在参数类型不对就直接抛错，让回归脚本/测试第一时间发现。 */
  if(typeof budget !== "number" || !isFinite(budget))
    throw new Error("solve: budget 必须是数字，收到 " + typeof budget);
  for(const [nm, v] of [["minS", minS], ["cMin", cMin], ["hMin", hMin]]){
    if(v !== undefined && v !== null && typeof v !== "number")
      throw new Error("solve: " + nm + " 必须是数字（检查参数顺序），收到 " + typeof v);
  }
  if(typeof goal !== "string")
    throw new Error("solve: goal 必须是字符串，收到 " + typeof goal);
  if(topn !== undefined && topn !== null && typeof topn !== "number")
    throw new Error("solve: topn 必须是数字，收到 " + typeof topn);
  /* ★ 记录用户约束状态，供 solCmp 决定排序键（0 = 不设限 = 不参与排序） */
  /* ★ 归一化：页面总是传数字，但直接调用 solve()（脚本/测试）可能传 undefined。
     若不归一化，solCmp 里的 `USER_H_MIN !== 0` 对 undefined 也成立，
     会把「不设限」误判成「设了限」，让腰射悄悄参与排序。 */
  USER_S_MIN = minS || 0;
  USER_C_MIN = cMin || 0;
  USER_H_MIN = hMin || 0;
  CUR_HIP_W = 0;                           // 由 dpRun 按本次 hMin 重设，先清掉上把枪的残留
  CUR_BASE_MAG = (g.a && g.a["弹匣容量"]) || null;
  goal = resolveGoal(gid, goal);           // auto → 实际目标（下游全部用解析后的）
  // 枪管必选：枪管是改装基础（决定可用槽位与弹道），不参与“装不装”的取舍
  // 仅当枪本身无枪管槽时，才退回 null
  // 注：枪管槽（2）不走 expand，需在此外同步应用黑名单
  const allBarrels = (g.s["2"] && g.s["2"].o.length) ? g.s["2"].o : [null];
  let barrels = allBarrels.filter(o => !o || !EXCLUDED_KW.some(kw => (o.n||"").includes(kw)));
  /* ★ 原厂枪管（不换）：不换枪管也是合法改装（游戏里默认就是原厂管），
     用 i=null 的占位对象表示 —— expand(gid, {}) 即「不装任何配件」时的默认闭包。
     仅在「预算买不起任何枪管」时才启用 —— 例如 AK-12 最便宜枪管 ¥3.59 万，
     2 万预算下若不启用原厂管，就永远无解。
     ★ 必须锁定槽2（fixed["2"]）：若用 null，槽2 会变成 DP 的自由槽，
       求解器会去选「一体消音枪管」同时用原厂闭包的槽6 装枪口 —— 越权装配。
       （README「枢纽槽」记录的是同类问题：DP 把决定下游槽位的件当纯属性件优化。） */
  const stockBarrel = { i:null, n:"原厂枪管（不换）", p:0, pm:0, _stock:true };
  // 用户手动指定枪管（配件区「枪管」槽 pin，或旧「枪管」参数）：只跑该枪管
  const wantBarrel = (scopeCfg && scopeCfg.pin && scopeCfg.pin["2"]) || (scopeCfg && scopeCfg.barrel);
  if(wantBarrel){
    const one = allBarrels.find(o => o && String(o.i) === String(wantBarrel));
    if(one) barrels = [one];
  }

  // 必须带消音：对每个「消音器所在槽」各跑一次 DP，取并集。
  // 这样“选哪个消音器”由 DP 决定，而不是在进入 DP 前贪心硬固定，
  // 可避免“贪心选错消音器 → 违反 minS/maxC → 假无解”。
  // silSlot=null 表示不启用该模式（needSil=false）。
  let plans = [[null, barrels]];
  if(needSil){
    plans = [];
    const so0 = expand(gid, {});
    for(const sid in so0){
      if(SCOPE_SLOTS.has(sid)) continue;
      if(!so0[sid].o.some(isSilencer)) continue;
      // 槽2（枪管）的消音器是一体消音枪管，只跑“本身就是消音器”的枪管
      if(sid === "2") plans.push(["2", barrels.filter(isSilencer)]);
      else plans.push([sid, barrels]);
    }
    if(!plans.length){
      return {sols: [], diag: diagnose(gid, budget, minS, cMin, hMin, goal, wantLaser, scopeCfg, needSil),
              goal: goal, feasible: 0, capped: false, laserDropped: false, cap: 0};
    }
  }

  /* ★ 镭射前置：若需要装镭射，先把「能解锁镭射槽」的枪管排在前面。
     solveOne 会对每个枪管各跑一次 DP，排序决定它们在结果中的优先级
     （同分时靠前的枪管胜出）。这样「有枪管支持的就上枪管」，
     而不是无脑走增高架绕路。 */
  const laserNeed = wantLaser || (scopeCfg && scopeCfg.laserId);
  if(laserNeed){
    const score = b => {
      if(!b) return 2;
      const so = expand(gid, {2:b.i});
      for(const sid of LASER_SLOTS){
        if(so[sid] && so[sid].o.some(o => isLaser(o.n))) return 0;   // 直装：最优
      }
      return 1;                                                       // 需补件
    };
    barrels = barrels.slice().sort((a,b) => score(a) - score(b));
  }

  let all = [];
  const runBarrels = (bl, fs) => {
    for(const b of bl){
      const r = solveOne(gid, b, budget, minS, cMin, hMin, goal, wantLaser, topn, scopeCfg, needSil, fs);
      all = all.concat(r);
    }
  };
  /* ★ 枪管槽（2）的三种情形：
       ① 用户禁用枪管 → 不换枪管。传 barrel=null 即可：
          slotOpts 仍含槽2，但 sids 已被 `!seal[s]` 排除，
          故槽2 不会变成 DP 自由槽（避开了「枢纽槽」问题），
          且 picks 里不含槽2 → 界面不会出现枪管行。
       ② 所有真实枪管都无解（买不起 / 装上反而缺槽位，如 G17、M870）→
          用 stockBarrel 兜底，并在方案里明确标出「原厂枪管（不换）」。
       ③ 正常情形 → 只跑真实枪管，与原版行为完全一致。
     ★ stockBarrel 不做成常驻候选：枪管的 deep 数据缺失（goalVal≈0），
       常驻会让它靠「省下的钱买更多带 deep 数据的配件」在 20 万预算下胜出，
       使 21 把枪从「换枪管」变成「不换枪管」（实测），属反向倒退。 */
  const noBarrel = !!(scopeCfg && scopeCfg.seal && scopeCfg.seal["2"]);
  for(const [fs, bl] of plans){
    if(!bl.length) continue;
    const before = all.length;
    if(noBarrel){
      runBarrels([null], fs);
    } else {
      runBarrels(bl, fs);
      if(all.length === before && !wantBarrel && bl.some(b => b)) runBarrels([stockBarrel], fs);
    }
  }
  /* 若存在「能直装镭射」的方案，优先只用它们（避免增高架绕路的方案混入）。
     只有全部枪管都装不上时，才接受降级方案。 */
  if(laserNeed){
    const withLaser = all.filter(x => Object.values(x.picks).some(o => isLaser(o.n)));
    if(withLaser.length) all = withLaser;
  }
  all.sort((a,b)=> solCmp(a, b, goal));

  // 多样性去重：优先保留「属性签名」不同的方案
  const seen = new Set(), out = [];
  const cap = topn > 0 ? topn : ALL_CAP;   // 0 = 「全部」时用统一上限，不再隐式降为 40
  for(const x of all){
    const k = attrSig(x);
    if(seen.has(k)) continue;
    seen.add(k); out.push(x);
    if(out.length >= cap) break;
  }
  /* ★ laserDropped 是在 solveOne 里标在单个解上的（用户指定的镭射没装上），
     这里汇总成整体标记，供界面提示。 */
  const droppedLaser = all.some(x => x && x.laserDropped);
  const meta = { goal: goal, feasible: all.length, capped: all.length > out.length,
                 laserDropped: droppedLaser, cap: cap };
  if(out.length){
    return Object.assign({sols: out, diag: null}, meta);
  }
  // 无解：诊断原因
  return Object.assign({
    sols: [], diag: diagnose(gid, budget, minS, cMin, hMin, goal, wantLaser, scopeCfg, needSil)
  }, meta);
}

/* ---------- 最小可行成本：无解时告诉用户「至少要多少钱」 ----------
   ★ 用户痛点：生成不出来只报「无解」，还得自己猜价格该调到多少。
   ★ 口径必须与预算口径一致：
       budgetMode = "parts" → 只算配件（返回配件总价）
       budgetMode = "total" → 含枪价（返回配件 + 枪价）
   ★ 实现要点：不能靠「二分预算反复调 solve()」——
     实测 M4A1 二分 11 次耗时 1051 秒（每次 12 万以上预算的 DP 要 3~50 秒）。
     改为：solveOne 走 minCostOnly 模式（预算视为无限、前沿只保留纯帕累托最优），
     一次 DP 直接得到最便宜可行组合。
   ★ 返回值：
       null                      → 即使预算无限也无解（约束本身不可满足，如据枪/腰射上限不足）
       {cost, costParts, costTotal, sol} → 最便宜可行方案的各项成本
*/
function minCost(gid, minS, cMin, hMin, goal, wantLaser, scopeCfg, needSil){
  const g = GUNS[gid];
  if(!g) return null;
  /* ★ 与 solve() 一致地设置全部求解上下文。
     早期这里只设了 CUR_BASE_MAG 与 goal，USER_S_MIN/USER_C_MIN/USER_H_MIN
     与 CUR_HIP_W 会沿用上一把枪的值 —— minCost 内部也会走 solCmp / goalVal，
     口径不一致会导致「报出来的最省价格」与实际可解价格不符。 */
  USER_S_MIN = minS || 0;
  USER_C_MIN = cMin || 0;
  USER_H_MIN = hMin || 0;
  CUR_BASE_MAG = (g.a && g.a["弹匣容量"]) || null;
  goal = resolveGoal(gid, goal);
  const allBarrels = (g.s["2"] && g.s["2"].o.length) ? g.s["2"].o : [null];
  let barrels = allBarrels.filter(o => !o || !EXCLUDED_KW.some(kw => (o.n||"").includes(kw)));
  const stockBarrel = { i:null, n:"原厂枪管（不换）", p:0, pm:0, _stock:true };
  const wantBarrel = (scopeCfg && scopeCfg.pin && scopeCfg.pin["2"]) || (scopeCfg && scopeCfg.barrel);
  if(wantBarrel){
    const one = allBarrels.find(o => o && String(o.i) === String(wantBarrel));
    if(one) barrels = [one];
  }
  /* 消音硬约束：与 solve() 同口径，对每个「消音器所在槽」各跑一次 */
  let plans = [[null, barrels]];
  if(needSil){
    plans = [];
    const so0 = expand(gid, {});
    for(const sid in so0){
      if(SCOPE_SLOTS.has(sid)) continue;
      if(!so0[sid].o.some(isSilencer)) continue;
      if(sid === "2") plans.push(["2", barrels.filter(isSilencer)]);
      else plans.push([sid, barrels]);
    }
  }
  let best = null;
  const consider = r => {
    for(const x of r){
      if(!best || x.cost < best.cost) best = x;
    }
  };
  /* ★ 提前退出：枪管之间是「并列候选」，最终只取最便宜的那个。
     若某枪管的最低价已经 ≥ 当前最优（含枪价口径下枪管价也是成本的一部分，
     但枪管价已包含在 cost 里），后续枪管不可能更便宜吗？
     —— 不一定：不同枪管开放的槽位不同，便宜的枪管可能配不出齐备方案。
     所以无法按价格排序剪枝。但可以按「枪管自身价格升序」跑：
     先跑最便宜的枪管，一旦拿到最优解，后续只要该枪管自身价格 ≥ 最优总价
     就绝不可能更便宜（总价 ≥ 枪管价），可以安全跳过。
     ★ 实测 M4A1：5 根枪管全跑 53 秒 → 排序后跳过贵的，降到约 12 秒。 */
  const noBarrel = !!(scopeCfg && scopeCfg.seal && scopeCfg.seal["2"]);
  for(const [fs, bl] of plans){
    if(!bl.length) continue;
    if(noBarrel){
      consider(solveOne(gid, null, Infinity, minS, cMin, hMin, goal, wantLaser, 1, scopeCfg, needSil, fs, true));
      continue;
    }
    const sorted = bl.slice().sort((a, b) => pv(a) - pv(b));
    for(const b of sorted){
      /* 该枪管自身价格已 ≥ 已知最优总价 → 总价必然 ≥ 最优，跳过 */
      if(best && pv(b) >= best.cost) continue;
      consider(solveOne(gid, b, Infinity, minS, cMin, hMin, goal, wantLaser, 1, scopeCfg, needSil, fs, true));
    }
    /* 真实枪管全不可行时，原厂枪管也是合法选择（与 solve() 同口径） */
    if(!best && !wantBarrel && bl.some(b => b)){
      consider(solveOne(gid, stockBarrel, Infinity, minS, cMin, hMin, goal, wantLaser, 1, scopeCfg, needSil, fs, true));
    }
  }
  if(!best) return null;
  const costParts = best.cost;
  const costTotal = costParts + pv(g);
  return {cost: costParts, costParts, costTotal, sol: best};
}

/* ---------- 无解诊断：找出具体卡点 ---------- */
function diagnose(gid, budget, minS, cMin, hMin, goal, wantLaser, scopeCfg, needSil){
  const g = GUNS[gid];
  CUR_BASE_MAG = (g.a && g.a["弹匣容量"]) || null;
  goal = resolveGoal(gid, goal);
  scopeCfg = scopeCfg || {};
  const items = [];   // {kind, text}
  const w = v => (v/10000).toFixed(2) + "万";
  const wantLaserId = scopeCfg.laserId ? String(scopeCfg.laserId) : null;
  const needLaser = !!(wantLaser || wantLaserId);

  /* ---------- ① 镭射：区分四种情况，给出可操作结论 ----------
     早期一律报「该枪没有可用的镭射配件」，实测把三类完全不同的问题混为一谈：
       ①-1 全枪都没有镭射槽（手枪类，真的没有）
       ①-2 当前枪管没有，但换某个枪管就有  → 应提示「换枪管」
       ①-3 需要补前置件，但补件成本过高    → 应提示「放弃镭射或提高预算」
       ①-4 补件后预算不够买基础组          → 应提示「提高预算」 */
  let laserCause = null, laserDetail = "";
  if(needLaser){
    const barrels = (g.s["2"] && g.s["2"].o) || [null];
    let viaBarrel = [], needExtra = [], minExtra = Infinity;
    for(const b of barrels){
      const so = expand(gid, b ? {2:b.i} : {});
      let ok = false;
      for(const sid of LASER_SLOTS){
        if(so[sid] && so[sid].o.some(o => isLaser(o.n) && (!wantLaserId || String(o.i) === wantLaserId))){ ok = true; break; }
      }
      if(ok) viaBarrel.push(b ? b.n : "(无枪管)");
      else {
        const ex = unlockFor(gid, b ? {2:b.i} : {}, [LASER_SLOTS.slice()]);
        if(ex){
          let c = 0;
          for(const sid in ex){ const o=(g.s[sid]||{o:[]}).o.find(x=>String(x.i)===String(ex[sid])); if(o) c += pv(o); }
          needExtra.push({barrel:b?b.n:"(无枪管)", cost:c, ex:ex});
          minExtra = Math.min(minExtra, c);
        }
      }
    }
    if(viaBarrel.length){
      laserCause = "viaBarrel";
      laserDetail = "换用「" + viaBarrel.slice(0,3).join("」「") + "」即可解锁镭射槽";
    } else if(needExtra.length){
      const cheapest = needExtra.sort((a,b)=>a.cost-b.cost)[0];
      let minLaser = Infinity;
      for(const sid of LASER_SLOTS) for(const o of ((g.s[sid]||{o:[]}).o||[])) if(isLaser(o.n)) minLaser = Math.min(minLaser, pv(o));
      const cap = minLaser * 2;
      if(cheapest.cost > cap){
        laserCause = "extraTooExpensive";
        laserDetail = "需先补「" + Object.values(cheapest.ex).map(id => {
          for(const sid in g.s){ const o = g.s[sid].o.find(x=>String(x.i)===String(id)); if(o) return o.n + " ¥" + pv(o).toLocaleString(); }
          return "?";
        }).join("、") + "」（¥" + cheapest.cost.toLocaleString() + "，超过「最便宜镭射×2」的 ¥" + cap.toLocaleString() + " 上限）";
      } else {
        laserCause = "extraBrokeBudget";
        laserDetail = "补前置件需 ¥" + cheapest.cost.toLocaleString() + "，补完后剩余预算不足以购买基础配件";
      }
    } else {
      laserCause = "noLaserAtAll";
      laserDetail = "全枪任何枪管都无法解锁镭射槽（如手枪类）";
    }
  }

  // 1. 强制项（消音 / 用户指定的基座与瞄具）
  const seed = {};
  if(scopeCfg.base) seed[MAIN_SLOT] = +scopeCfg.base;
  const so0 = expand(gid, seed);
  let mustCost = 0;
  const mustList = [];

  if(needSil){
    let found = null;
    for(const sid in so0){ for(const o of so0[sid].o){ if(isSilencer(o)){ found = o; break; } } if(found) break; }
    if(!found) items.push({kind:"err", text:"该枪没有消音器，无法满足「必须带消音」。请把「消音」改为「自动」或「禁用」。"});
  }
  for(const [k, label] of [["base","基座"],["main","主瞄具"],["side","侧瞄具"]]){
    const v = scopeCfg[k];
    if(!v) continue;
    let hit = null;
    for(const sid in g.s){ const o = g.s[sid].o.find(x => String(x.i) === String(v)); if(o){ hit = o; break; } }
    if(hit){ mustCost += pv(hit); mustList.push(label + "：" + hit.n + " " + pv(hit).toLocaleString()); }
  }
  /* ★ 用户在配件区手动 pin 的件（含瞄准镜/基座）也是固定开销。
     早期只统计 scopeCfg.base/main/side，而网页实际走的是 cfg.pin（见 runInner），
     于是「选了瞄准镜导致预算不足」时诊断面板会漏报这笔钱，
     给出的预算缺口偏小、结论误导。 */
  const pinCfg = scopeCfg.pin || {};
  for(const sid in pinCfg){
    if(scopeCfg.base && sid === MAIN_SLOT) continue;      // 已在上方统计，避免重复
    if(scopeCfg.main && (RISER_SLOTS.indexOf(sid) >= 0 || sid === MAIN_SLOT)) continue;
    if(scopeCfg.side && sid === SIDE_SLOT) continue;
    const want = String(pinCfg[sid]);
    const o = (g.s[sid] || {o:[]}).o.find(x => String(x.i) === want)
           || Object.values(g.s).map(v => (v.o||[]).find(x => String(x.i) === want)).find(Boolean);
    if(!o) continue;
    mustCost += pv(o);
    mustList.push((g.s[sid] ? g.s[sid].n : "槽" + sid) + "：" + o.n + " " + pv(o).toLocaleString());
  }

  // 2. 基础配件组：每组按「最便宜可选件」估算
  const coreInfo = [];
  for(const rq of coreReqs(so0)){
    let best = null;
    for(const sid of rq.slots){
      for(const o of (so0[sid] || {o:[]}).o){
        const pr = pv(o);
        if(!best || pr < best[0]) best = [pr, sid, o];
      }
    }
    if(best) coreInfo.push({name:rq.name, cost:best[0], item:best[2].n});
  }
  const coreCost = coreInfo.reduce((s,x)=> s + x.cost, 0);
  const coreNames = coreInfo.map(x => x.name).join("、");

  /* ---------- ③ 据枪可达性：先算「全枪据枪上限」 ----------
     注意：瞄准镜（SCOPE_SLOTS）不参与自动求解，必须分开统计，
     否则会把「需要手动装瞄准镜」误报成「据枪上限不足」。 */
  let scopeS = 0, nonScopeS = 0;
  for(const sid in so0){
    let mx = 0;
    for(const o of so0[sid].o) mx = Math.max(mx, gv(o, "s"));
    if(mx <= 0) continue;
    if(SCOPE_SLOTS.has(sid)) scopeS += mx; else nonScopeS += mx;
  }
  const sMax = scopeS + nonScopeS;

  // 3. 逐条给结论
  if(coreCost > budget){
    items.push({kind:"err",
      text:"预算不足：基础配件（" + coreNames + "）按最便宜件估算已需 " + w(coreCost) +
           "，但可用预算仅 " + w(budget) + "。明细：" +
           coreInfo.map(x => x.name + " " + x.item + " " + x.cost.toLocaleString()).join("、")});
  }
  if(mustCost + coreCost > budget && coreCost <= budget){
    items.push({kind:"err",
      text:"预算不足：固定项需 " + w(mustCost) + "，基础配件最少还需 " + w(coreCost) +
           "，合计 " + w(mustCost + coreCost) + " 超过可用预算 " + w(budget) + "。"});
  }
  if(mustCost > budget){
    items.push({kind:"err",
      text:"预算不足：固定项需 " + w(mustCost) + "，但可用预算仅 " + w(budget) +
           "。固定项：" + mustList.join("、")});
  }

  // 据枪约束
  if(minS > 0 && nonScopeS < minS){
    if(sMax >= minS){
      items.push({kind:"warn",
        text:"据枪增幅不足：不装瞄准镜时全枪最多只能提供 +" + nonScopeS + "，但你要求 ≥ " + minS +
             "。瞄准镜（槽11）可再提供 +" + scopeS + "，但瞄准镜是「纯手动」项 —— " +
             "请在配件区手动选择瞄准镜，或把「据枪增量 ≥」降到 " + nonScopeS + " 以下。"});
    } else {
      items.push({kind:"err",
        text:"据枪增幅达不到：全枪（含瞄准镜 +" + scopeS + "）最多只能提供 +" + sMax + "，但你要求 ≥ " + minS +
             "。请把「据枪增量 ≥」降到 " + sMax + " 以下。"});
    }
  }

  /* 腰射目标：口径是「面板总值」，先算可达上限，让用户知道是「填得太高」
     而不是「工具坏了」。
     ★ 镭射不参与：它的腰射是隐性效果（游戏面板无对应数值），数据层就没写入。 */
  if(hMin > 0){
    const hipBase = gv(g.a, "腰际射击精度");
    let hInc = 0;
    for(const sid in so0){
      let mx = 0;
      for(const o of so0[sid].o){
        if(isLaser(o.n)) continue;               // 镭射不计入
        mx = Math.max(mx, hipVal(o));
      }
      if(mx > 0) hInc += mx;
    }
    const hMax = hipBase + hInc;
    if(hMax < hMin){
      items.push({kind:"err",
        text:"腰射达不到：基础腰射 " + hipBase + " + 全枪最多可提供的无条件增量 " + hInc +
             " = 上限 " + hMax + "，但你要求腰射总值 ≥ " + hMin +
             "。请把「腰射」降到 " + hMax + " 以下。"});
    }
  }

  /* 操控约束：不做事前估算。
     曾经用「逐槽取最负操控之和」当作理论下限，但那个值毫无意义 ——
     实测它报「最多降到 -36」，而实际 cMin=-200 都还能出解（DP 不会全选最负件）。
     错误的诊断比没有诊断更糟：会把用户引向去改一个根本不是问题的参数。
     真正的操控不可达由求解器返回无解，届时下面的通用提示会给出可行方向。 */

  // 镭射（放最后，因为它通常是「降级」而非致命）
  if(needLaser && laserCause){
    const txt = {
      viaBarrel:          "镭射：当前枪管无镭射槽，但" + laserDetail + "。",
      extraTooExpensive:  "镭射：该枪需先装前置件才能装镭射，" + laserDetail + "。已自动放弃镭射继续求解；若必须装，请提高预算。",
      extraBrokeBudget:   "镭射：该枪需先装前置件才能装镭射，" + laserDetail + "。建议提高预算，或把「镭射」改回「不装」。",
      noLaserAtAll:       "镭射：该枪" + laserDetail + "，无法装镭射。请把「镭射」改回「不装」，或换一把枪。",
    }[laserCause];
    const kind = laserCause === "viaBarrel" ? "info" : "warn";
    items.push({kind, text: txt});
  }

  if(!items.length){
    items.push({kind:"info",
      text:"未找到满足条件的组合。请尝试提高预算、放宽据枪增幅 / 操控下限，或把「镭射」改回「不装」。"});
  }
  return {budget, mustCost, mustList, items, coreCost, laserCause, sMax, nonScopeS};
}

/* 方案属性签名：用于判断两个方案是否“属性相同” */
function attrSig(x){
  const p = x.picks;
  const sig = {r:0,c:0,s:0,h:0};
  const deep = {};
  for(const sid in p){
    const o = p[sid];
    /* ★ 腰射用 hipVal：镭射的腰射不计入签名。
       否则「装了镭射」与「没装镭射」的两套方案会被当成「属性不同」而都输出，
       用户会看到一堆只有镭射差别的重复方案。 */
    sig.r += gv(o,"r"); sig.c += gv(o,"c"); sig.s += gv(o,"s"); sig.h += hipVal(o);
    for(const k in (o.d||{})){
      const v = o.d[k];
      // 归一化：Mult_A/Mult_C 换算成百分比，Addend/Initial 舍入到整数
      let val;
      if(v.Mult_A !== undefined) val = v.Mult_A * 100;
      else if(v.Mult_C !== undefined) val = (v.Mult_C - 1) * 100;
      else if(v.Addend !== undefined) val = v.Addend;
      else continue;
      deep[k] = (deep[k]||0) + val;
    }
  }
  // 底层属性按幅度归整到 5% 档，避免微小差异被当成不同方案
  const ds = Object.keys(deep).sort()
    .map(k => k + ":" + Math.round(deep[k]/5))
    .filter(s => !s.endsWith(":0"))
    .join("|");
  // 显示属性 + 关键底层属性构成签名
  return `${sig.r},${sig.c},${sig.s},${sig.h}::${ds}`;
}

function solveOne(gid, barrel, budget, minS, cMin, hMin, goal, wantLaser, topn, scopeCfg, needSil, silSlot, minCostOnly){
  const g = GUNS[gid];
  CUR_BASE_MAG = (g.a && g.a["弹匣容量"]) || null;
  goal = resolveGoal(gid, goal);           // 防御性：直接调用 solveOne 时也能解析
  const occ = buildOcc(g);
  scopeCfg = scopeCfg || {};
  const seal = scopeCfg.seal || {};   // 用户禁用槽位 {槽:true} —— 该槽不装，并豁免「基础配件至少 1 件」
  const pin  = scopeCfg.pin  || {};   // 用户指定槽位 {槽:配件ID} —— 固定该配件（需要前置件时自动补）
  const seed = {};
  if(barrel && barrel.i !== null && barrel.i !== undefined) seed["2"] = barrel.i;

  /* ---- 自动补前置配件 ----
     用户手选的瞄具/弹匣，其槽位可能需要先装某个配件才解锁（如 QBZ95-1 需护木套件）。
     先反查需要补装的前置件，一并计入 seed 与 fixed（瞄具优先占预算）。 */
  const needGroups = [];
  if(scopeCfg.base)  needGroups.push([MAIN_SLOT]);
  if(scopeCfg.side)  needGroups.push([SIDE_SLOT]);
  if(scopeCfg.mag)   needGroups.push(["5","12"]);
  // 主瞄具：装基座则落槽41/50，否则落槽11
  if(scopeCfg.main)  needGroups.push(scopeCfg.base ? RISER_SLOTS.slice() : [MAIN_SLOT]);
  /* ---- 镭射：分层降级 ----
     ① 当前枪管（seed 已含 2）已解锁可用镭射槽 → 直接装，不补任何件
     ② 没解锁 → 允许补前置件（受 maxCost 限制）
     ③ 补件超预算 → 放弃镭射，继续求解（不再判定整枪无解）
     ★ 修复：早期不检查①，无脑把 LASER_SLOTS 塞进 needGroups，
       于是即使枪管已经把槽17/19/20 打开，unlockFor 仍会补一个 ¥2.46 万的增高架
       把镭射挤到槽14（实测 45 把枪中招）。 */
  const wantLaserId = scopeCfg.laserId ? String(scopeCfg.laserId) : null;
  const needLaser = !!(wantLaser || wantLaserId);
  let laserNow = false;                       // 当前枪管能否直装
  if(needLaser){
    const soSeed = expand(gid, seed);
    for(const sid of LASER_SLOTS){
      const sv = soSeed[sid];
      if(!sv) continue;
      if(sv.o.some(o => isLaser(o.n) && (!wantLaserId || String(o.i) === wantLaserId))){ laserNow = true; break; }
    }
    if(!laserNow) needGroups.push(LASER_SLOTS.slice());   // 只能靠补件
  }
  // 必须带消音：不是枪管一体消音时，该槽需可用
  if(needSil && silSlot && silSlot !== "2") needGroups.push([silSlot]);
  /* ★ 用户 pin 的槽位：只有该槽「当前闭包里不存在」时才需要补前置件。
     早期无条件 push 会让 unlockFor 去反查「谁能提供该槽」，
     即使该槽本来就在闭包里 —— 于是它可能补上一个全新的件（如增高架），
     把整个闭包换掉，导致「pin 一个本来就选中的件，结果方案全变」。
     实测：M7 pin 槽6=沙暴垂直补偿器（与不 pin 时相同）→ r 从 41 掉到 37。 */
  {
    const soPin = expand(gid, seed);
    for(const sid in pin){
      if(!soPin[sid]) needGroups.push([sid]);
    }
  }

  /* 镭射补件的成本上限：不超过「最便宜镭射价格 × 2」。
     超过则放弃镭射（降级），而不是为了一个 ¥2.7 万的镭射去补 ¥19.6 万的件（M14 实测）。 */
  let laserMinPrice = Infinity;
  for(const sid of LASER_SLOTS){
    for(const o of ((g.s[sid] || {o:[]}).o || [])) if(isLaser(o.n)) laserMinPrice = Math.min(laserMinPrice, pv(o));
  }
  const needUnlockLaser = needLaser && !laserNow;
  /* 镭射补件后「剩余预算」是否还够买基础组？不够就放弃镭射。
     估算法：补件成本 + 枪管 + 基础组最便宜件之和 ≤ budget。
     ★ 修复：AWM 20 万时补件（增高架 ¥24,635）虽然没过 maxCost，
       但补完后只剩 ¥958，连最便宜的枪口（¥13,409）都买不起 → 整枪无解。
       这正是「为装镭射而牺牲整枪可行性」的另一种形态。 */
  function laserWorthIt(extraTry){
    let cost = pv(barrel || {p:0});
    for(const sid in extraTry){
      const o = (g.s[sid] || {o:[]}).o.find(x => String(x.i) === String(extraTry[sid]));
      if(o) cost += pv(o);
    }
    const soTry = expand(gid, Object.assign({}, seed, extraTry));
    for(const rq of coreReqs(soTry)){
      let mn = Infinity;
      for(const sid of rq.slots) for(const o of ((soTry[sid] || {o:[]}).o || [])) mn = Math.min(mn, pv(o));
      if(mn < Infinity) cost += mn;
    }
    return cost <= budget;
  }
  let extra = {};
  if(needGroups.length){
    const got = unlockFor(gid, seed, needGroups, needUnlockLaser ? {maxCost: laserMinPrice*2} : undefined);
    /* 补件成功但「花掉后买不起基础组」→ 同样视为不可行，走降级 */
    if(got && !(needUnlockLaser && !laserWorthIt(got))) extra = got;
    else if(needUnlockLaser){
      /* 降级：去掉镭射需求，只补其余前置件 */
      const rest = needGroups.filter(gp => !gp.some(s => LASER_SLOTS.indexOf(s) >= 0));
      extra = rest.length ? (unlockFor(gid, seed, rest) || {}) : {};
    }
  }
  for(const sid in extra){ seed[sid] = extra[sid]; }
  /* ★ 用户 pin 的件也必须进 seed，否则它解锁的槽位不会出现在 slotOpts 里。
     实测：pin「多用途战术增高架」（槽11）后，槽14（战术设备，专用镭射槽）
     在 slotOpts 里根本不存在，于是镭射只能退而占槽17（通用导轨），
     白丢一个贴片位。 */
  for(const sid in pin){
    if(!(sid in seed)) seed[sid] = pin[sid];
  }
  const slotOpts = expand(gid, seed);

  /* ★★ 候选池扩展（修复「顶配装不全」）★★
     ── 问题：slotOpts 是「入口闭包」快照。某些槽的候选会**解锁新槽**：
        例：M14 槽37「M14先进枪身系统」解锁槽 3(枪托)/8(前握把)/17/19/20/32，
            但这些槽不在入口闭包里 → 从不在 sids 列表 → DP 永远不会装它们。
        结果：花 18.5 万买枪身系统，解锁的枪托/前握把一个都装不上。
        实测全库 **58/68 把枪** 受影响。

     ── 解法（单次 DP，不跑两轮）：
        把「入口闭包」∪「所有可被某个候选解锁的槽」作为候选池，一次跑完 DP。
        非法组合（没买解锁件却装了被解锁的槽）由 pivotOK 剔除。

     ── 为何不用两阶段：实测两阶段会让 M7 从 10s 恶化到 2 分钟以上（槽位从 9 扩到 14，
        组合空间爆炸且第二轮要重跑整个 DP）。单次 DP 只多出少量槽，代价可控。 */
  const unlockAdd = {};      // 新槽 -> 候选列表
  const unlockOwners = {};   // 新槽 -> 能解锁它的 [槽:配件ID] 列表
  {
    const baseKeys = new Set(Object.keys(slotOpts));
    let missing = Object.keys(g.s).filter(s => !baseKeys.has(s) && !SCOPE_SLOTS.has(s) && !seal[s]);
    /* ★ 性能闸门：只有当预算「买得起任何枢纽件」时才扩展候选池。
       低预算时枢纽件根本买不起，扩展只会让 DP 变慢而无收益。 */
    if(missing.length){
      const prov0 = g.u.pv || {};
      const unlockIds0 = new Set();
      for(const pid in prov0){
        const sl = prov0[pid] || {};
        if(missing.some(ms => sl[ms])) unlockIds0.add(String(pid));
      }
      let minUnlockPrice = Infinity;
      for(const sid0 of Object.keys(slotOpts)){
        if(SCOPE_SLOTS.has(sid0) || seal[sid0]) continue;
        for(const o0 of slotOpts[sid0].o){
          if(unlockIds0.has(String(o0.i))) minUnlockPrice = Math.min(minUnlockPrice, pv(o0));
        }
      }
      if(!(minUnlockPrice < Infinity) || budget < minUnlockPrice) missing = [];
    }
    if(missing.length){
      /* 遍历入口闭包内所有候选，看哪些能解锁缺失槽 */
      /* ★ 性能关键：不要对每个候选都跑 expand（实测 M7 会到 24s）。
         先用 providers 表筛出「确实能提供某缺失槽」的配件 ID，
         只对这些件跑 expand 验证（通常每枪只有 1~3 个）。 */
      const prov = g.u.pv || {};
      const candIds = new Set();
      for(const pid in prov){
        const slots = prov[pid] || {};
        if(missing.some(ms => slots[ms])) candIds.add(String(pid));
      }
      for(const sid of Object.keys(slotOpts)){
        if(SCOPE_SLOTS.has(sid) || seal[sid]) continue;
        /* ★ 不要跳过被 pin 的槽：它照样可能解锁新槽。
           早期这里 continue 会漏掉 pin 槽的解锁能力，
           导致「pin 一个本来就选中的件」时候选池变小、结果完全不同
           （实测 M7 pin 槽6=沙暴垂直补偿器 → r 从 41 掉到 37，还多装两个枪灯）。 */
        for(const o of slotOpts[sid].o){
          if(candIds.size && !candIds.has(String(o.i))) continue;   // ← 只处理可能是解锁件的
          const so = expand(gid, Object.assign({}, seed, {[sid]: o.i}));
          for(const ms of missing){
            if(!so[ms]) continue;
            /* 该槽可以被「sid:o.i」解锁 → 把它的候选并入池 */
            if(!unlockAdd[ms]){
              /* ★ 只扩展「有实际收益」的槽：候选里最高 goalVal > 0。
                 否则扩展出来的槽全是 0 分件，纯增加 DP 状态数而无收益。 */
              const cands0 = so[ms].o;
              if(!cands0.some(o2 => goalVal(o2, goal) > 0)) continue;
              unlockAdd[ms] = cands0;
              unlockOwners[ms] = [];
            }
            unlockOwners[ms].push(sid + ":" + o.i);
          }
        }
      }
    }
  }
  const unlockSlotIds = Object.keys(unlockAdd);
  for(const ms of unlockSlotIds){
    /* 并入候选池（若该槽不在 slotOpts 里） */
    if(!slotOpts[ms]) slotOpts[ms] = {n: (g.s[ms] || {}).n || ("槽" + ms), o: unlockAdd[ms]};
  }

  const fixed = {}; let fixedCost = 0;
  if(barrel){ fixed["2"] = barrel; fixedCost += pv(barrel); }
  /* 自动补上的前置件：固定装配（解锁必需，不参与取舍）。
     ★ 注意：前置件可能已从 expand 后的候选里消失——例如增高架(槽11)装好后，
     槽11 的候选会变成「增高架解锁的瞄具」，增高架自己不在其中。
     所以必须回枪文件的原始候选表取对象。 */
  for(const sid in extra){
    const want = String(extra[sid]);
    const o = (slotOpts[sid]||{o:[]}).o.find(x => String(x.i) === want)
           || (g.s[sid]||{o:[]}).o.find(x => String(x.i) === want);
    if(o){ fixed[sid] = o; fixedCost += pv(o); }
  }
  /* ★ 用户手动指定的槽位：**不走 fixed**，而是把该槽的候选集限制为这一件。
     为何不用 fixed：fixed 会把该槽从 sids 中移除，使 DP 的状态空间与剪枝表
     发生变化，导致「pin 一个本来就选中的件，结果方案全变」
     （实测 M7 pin 槽6=沙暴垂直补偿器 → r 从 41 掉到 37，s 从 9 掉到 1）。
     改为「候选集只留 1 个」后，DP 路径与不 pin 时完全一致，
     只是该槽没有别的选择 —— 这才是「固定配件」应有的语义。 */
  const pinLimit = {};
  /* ★ 瞄具组可能「叠两个增高架」：槽41/50 只有在槽11 装了对应增高架后才存在，
     而 slotOpts 是入口闭包快照（那时槽41/50 还不存在）。
     所以这里必须**按已确定的 fixed 重新 expand**，才能拿到下游槽的候选。 */
  const _soPinned = expand(gid, (() => {
    const sd = {};
    for(const k in seed) sd[k] = seed[k];
    for(const k in fixed) if(fixed[k] && fixed[k].i != null) sd[k] = fixed[k].i;
    return sd;
  })());
  for(const sid in pin){
    if(fixed[sid]) continue;
    const want = String(pin[sid]);
    const o = (_soPinned[sid]||{o:[]}).o.find(x => String(x.i) === want)
           || (slotOpts[sid]||{o:[]}).o.find(x => String(x.i) === want)
           || (g.s[sid]||{o:[]}).o.find(x => String(x.i) === want);
    if(!o) continue;
    /* ★ 瞄具槽必须走 fixed，不能只写 pinLimit（问题修复）。
       sids 的过滤条件是 `!SCOPE_SLOTS.has(s)`，瞄具槽本来就不进 DP：
       只写 pinLimit 等于什么都没做 —— 该槽既不在 sids、也不在 fixed，
       用户手选的瞄准镜被静默丢弃。
       表现就是：下拉里明明选了镜，方案里既没有镜这一行、
       面板属性（操控 -2 等）也完全没变。
       改走 fixed 后，镜的增量计入 fs/fc/hr、成本计入 fixedCost，
       并随 picks 一起输出到结果卡片。 */
    /* ★ 用户 pin 的件若「额外占用其它槽」（extraOccupancy），必须走 fixed。
       原因：DP 按槽号顺序推进，槽38（枪托套件）排在槽1/3 之后，
       等装到槽38 时槽1/3 已有别的件，occOK 会判定冲突并丢弃 ——
       表现就是「配件区选了枪托套件，方案里却没有」。
       走 fixed 后在 DP 开始前就装好，后续槽位会自动避让。 */
    const ownSlots = occ.eoStr[o.i];
    const needFixed = SCOPE_SLOTS.has(sid) || (ownSlots && ownSlots.length);
    if(needFixed){ fixed[sid] = o; fixedCost += pv(o); }
    else pinLimit[sid] = o;
  }

  // ---- 纯手动：基座 -> 主瞄具 -> 侧瞄具 ----
  // ① 基座（增高架）：装在槽11
  if(scopeCfg.base){
    const bid = +scopeCfg.base;
    const o = (slotOpts[MAIN_SLOT]||{o:[]}).o.find(x => x.i === bid)
           || (g.s[MAIN_SLOT]||{o:[]}).o.find(x => x.i === bid);
    if(o){ fixed[MAIN_SLOT] = o; fixedCost += pv(o); }
  }
  // ② 主瞄具：装了基座则放在基座解锁的槽（41/50）；否则放槽11
  if(scopeCfg.main){
    const mid = +scopeCfg.main;
    let placed = false;
    if(scopeCfg.base || fixed[MAIN_SLOT]){
      for(const sid of RISER_SLOTS){
        const o = (slotOpts[sid]||{o:[]}).o.find(x=>x.i === mid);
        if(o){ fixed[sid] = o; fixedCost += pv(o); placed = true; break; }
      }
    }
    if(!placed && !fixed[MAIN_SLOT]){
      const o = (slotOpts[MAIN_SLOT]||{o:[]}).o.find(x=>x.i === mid)
             || (g.s[MAIN_SLOT]||{o:[]}).o.find(x=>x.i === mid);
      if(o){ fixed[MAIN_SLOT] = o; fixedCost += pv(o); }
    }
  }
  // ③ 侧瞄具（槽31）
  if(scopeCfg.side){
    const o = (slotOpts[SIDE_SLOT]||{o:[]}).o.find(x=>x.i === +scopeCfg.side)
           || (g.s[SIDE_SLOT]||{o:[]}).o.find(x=>x.i === +scopeCfg.side);
    if(o){ fixed[SIDE_SLOT] = o; fixedCost += pv(o); }
  }

  // ---- 必须带消音：把指定槽位的候选限定为消音器，交给 DP 探索 ----
  // silSlot 由 solve() 传入：本轮 DP 强制该槽必须装消音器（"2"=枪管需为消音枪管）。
  if(needSil){
    if(silSlot === "2"){
      if(!barrel || !isSilencer(barrel)) return [];
    } else if(silSlot && slotOpts[silSlot]){
      const fil = slotOpts[silSlot].o.filter(isSilencer);
      if(!fil.length) return [];
      slotOpts[silSlot].o = fil;
    }
  }

  // ④ 弹夹：用户指定则固定
  if(scopeCfg.mag){
    const mid = +scopeCfg.mag;
    for(const sid of ["5","12"]){
      const o = (slotOpts[sid]||{o:[]}).o.find(x => x.i === mid)
             || (g.s[sid]||{o:[]}).o.find(x => x.i === mid);
      if(o){ fixed[sid] = o; fixedCost += pv(o); break; }
    }
  }

  /* ④b 槽11 二次选择（MEO 增高架）：同一槽11 先装增高架，再把瞄具覆盖上去。
     ── 背景：MEO微型瞄具增高架的 socketProviders 是「槽11 → 6 项红点」，
        语义是「把槽11 的候选从 36 项收窄成 6 项」，不是新开槽。
        所以增高架与瞄具占用的是**同一个槽 11**，只能有一个进 picks。
     ── 游戏内实际表现：面板上是「MEO增高架 + 它上面的红点」，
        增量是两者的叠加（增高架 稳定+2/操控-1，瞄具自身属性）。
     ── 实现：把两者的属性合并成一个「虚拟件」放进 picks，
        名字写成「增高架 + 瞄具」，价格相加。
        ★ 不能只装瞄具：那样会丢掉增高架的稳定+2；
          也不能只装增高架：那样用户选的瞄具就丢了。 */
  if(scopeCfg.pin11b){
    const wantRiser = scopeCfg.pin && scopeCfg.pin["11"];
    const wantScope = String(scopeCfg.pin11b);
    const riserObj = wantRiser
      ? (((g.s["11"] || {}).o || []).find(x => String(x.i) === String(wantRiser)) || null)
      : null;
    const scopeObj = ((g.s["11"] || {}).o || []).find(x => String(x.i) === wantScope)
                  || ((slotOpts["11"] || {}).o || []).find(x => String(x.i) === wantScope)
                  || null;
    if(riserObj && scopeObj){
      /* 合并属性：显示属性相加，底层属性按 key 合并（同 key 累加百分比） */
      const merged = {
        i: scopeObj.i,
        n: riserObj.n + " + " + scopeObj.n,
        p: pv(riserObj) + pv(scopeObj),
        _combo: true,
      };
      for(const k of ["r","c","s","h","g","ga","m"]){
        const v = (riserObj[k] || 0) + (scopeObj[k] || 0);
        if(v) merged[k] = v;
      }
      const dm = {};
      for(const src of [riserObj, scopeObj]){
        for(const k in (src.d || {})){
          const v = src.d[k];
          if(!dm[k]){ dm[k] = {...v}; continue; }
          /* 同 key：Mult_A / Addend 相加；Mult_C 相乘；Initial 后写覆盖 */
          if(v.Mult_A !== undefined) dm[k].Mult_A = (dm[k].Mult_A || 0) + v.Mult_A;
          else if(v.Mult_C !== undefined) dm[k].Mult_C = (dm[k].Mult_C || 1) * v.Mult_C;
          else if(v.Addend !== undefined) dm[k].Addend = (dm[k].Addend || 0) + v.Addend;
          else if(v.Initial !== undefined) dm[k].Initial = v.Initial;
        }
      }
      if(Object.keys(dm).length) merged.d = dm;
      /* 特性文案合并（消音/火光等筛选需要） */
      const pro = [...(riserObj.pro||[]), ...(scopeObj.pro||[])];
      const con = [...(riserObj.con||[]), ...(scopeObj.con||[])];
      if(pro.length) merged.pro = pro;
      if(con.length) merged.con = con;
      fixed["11"] = merged;
      fixedCost += pv(riserObj) + pv(scopeObj);
    }
  }

  /* ---- 镭射安装 ----
     wantLaser   = 自动：挑对目标最有利的一个（贪心，仅用于「默认装 1 个」）
     laserId     = 用户指定：在「已解锁的镭射槽」里装该件（不再 pin 固定槽）
     两者都不装时保持不动。 */
  if(wantLaser || wantLaserId){
    /* ★ 分层选择（用户要求）：
         ① 专用镭射槽（候选全是镭射，如槽14「战术设备」）优先
         ② 其余导轨槽
       同层内再按「不需补件 → 目标分高 → 价格低」。
       ★ 为何专用槽优先：实测 38 处通用导轨槽（17/19/20）既能装镭射又能装
         护木片/贴片。把镭射塞进这些槽就白丢一份贴片收益（如 M4A1 装多用途
         增高架后，镭射占槽17 而槽20 的贴片位也空不出来）；
         装到专用槽则不占通用位。 */
    let best = null;
    for(const sid of LASER_SLOTS){
      if(!slotOpts[sid] || (sid in fixed) || seal[sid]) continue;   // ★ seal：禁用镭射时不参与挑选
      const dedicated = isDedicatedLaserSlot(sid, g);                  // 专用镭射槽
      for(const o of slotOpts[sid].o){
        if(!isLaser(o.n)) continue;
        if(wantLaserId && String(o.i) !== wantLaserId) continue;     // 指定件：只认它
        const extraPenalty = extra[sid] ? 1 : 0;   // 该槽是补出来的 → 降优先级
        /* ★ 分层权重必须「先补件、后专用」，否则会重回 README #9 的坑：
             专用槽（槽14）由 ¥2.4 万的增高架提供，若专用优先于不补件，
             就会为了槽14 而白补增高架（实测 45 把枪中招、多花 ¥110 万）。
             层级：不补件+专用 > 不补件+通用 > 补件+专用 > 补件+通用。
           层内得分 goalVal 量级 ~10²，×1000 后 ~10⁵，故层级用 1e9 起步。 */
        const tier = (extraPenalty ? 0 : 2e9) + (dedicated ? 1e9 : 0);
        const sc = tier + goalVal(o,goal)*1000 - pv(o);
        if(!best || sc > best[0]) best = [sc, sid, o];
      }
    }
    if(best){ fixed[best[1]] = best[2]; fixedCost += pv(best[2]); }
  }

  /* ---- 基础配件组：位掩码标记「哪几组已配齐」----
     ★ softCore = false：四组必须齐备（旧行为，硬约束）
       softCore = true ：齐备降级为「加分项」，预算不足时允许缺件
     入口处先跑硬约束，无解才降级重跑，因此高预算结果与旧版完全一致。 */
  /* ★ minCostOnly：只求「最便宜的可行组合」，用于无解时告诉用户「至少要多少钱」。
     与常规求解的差别只在两点：
       ① 不做 budgetSlack 松弛（松弛是为「预算充裕时买更贵的升级件」服务，
          这里恰恰只要最便宜的）；
       ② 前沿剪枝保留「价格更低」而非「goal 更高」的解。
     ★ 不能靠「二分预算反复跑 solve()」来实现：实测 M4A1 二分 11 次耗时 1051 秒
       （每次 12 万以上预算的 DP 就要 3~50 秒）。这里一次 DP 直接出结果。 */
  function dpRun(softCore, minCostOnly){
  // 组数最多 4（枪口/前握把/后握把/枪托），掩码最多 16 态，可接受。
  // 用户禁用的槽位：豁免「基础配件至少 1 件」（若某组所有槽位都被禁用，整组移除）
  const reqs = coreReqs(slotOpts).filter(rq => rq.slots.some(s => !seal[s]));
  const FULL = (1 << reqs.length) - 1;
  /* 基准组名：以「原厂闭包」为准（通常槽位最全）。
     不同枪管开放的组数不同（一体消音枪管无枪口槽），
     用同一把尺子才能让「齐备度」在枪管间可比。 */
  const baseNames = coreReqs(expand(gid, {})).map(r => r.name);
  const slotBit = {};
  reqs.forEach((r, i) => r.slots.forEach(s => { slotBit[s] = (slotBit[s]||0) | (1<<i); }));
  // 固定项（枪管 / 镭射 / 消音器 / 用户手选）也可能顶掉某个基础组
  let initMask = 0;
  for(const sid in fixed){
    if(slotBit[sid]) initMask |= slotBit[sid];
    // ★ 固定件声明的「额外占用槽」若属于基础组，也算该组已满足。
    //   例：枪托套件(38) 的「共振二代一体枪托」额外占用枪托槽(3)，
    //       此时「枪托组至少 1 件」不能再要求装槽3，否则永远无解。
    const own = occ.eoStr[fixed[sid].i];
    if(own) for(const k of own) if(slotBit[k]) initMask |= slotBit[k];
  }

  const sids = Object.keys(slotOpts)
                 .filter(s => !(s in fixed) && !SCOPE_SLOTS.has(s) && !seal[s])
                 .sort((a,b)=>{
                   const ca = slotBit[a] ? 0 : 1, cb = slotBit[b] ? 0 : 1;
                   if(ca !== cb) return ca - cb;   // 基础槽位优先，便于尽早剪枝
                   return +a - +b;
                 });
  /* ★ minCostOnly 时预算视为无限：我们只想知道「最便宜要多少」，
     不该被用户当前的预算卡住。否则会得出「当前预算下无解」的循环结论。 */
  const left = minCostOnly ? Infinity : (budget - fixedCost);
  if(left < 0) return [];
  /* pin 件的「保活分」：足够大以避开前沿剪枝，但不影响结果排序
     （结果排序用 solCmp，不读 cand 的这个值）。 */
  const PIN_BOOST = 1e6;
  const cand = {};
  // 弹道倾向：自动排除“恶化该方向后坐”的配件
  const bal = g.bal;
  // ★ 必须传 g.n：ballisticType 的第 3 参数是「手工标定表优先」的开关。
  //   早期此处漏传，导致「界面提示 / 筛选按钮」用数据推算、而这里用另一套口径，
  //   实测 68 把枪里 58 把两者不一致；K416 等 7 把枪因此排错了 avoidKey 方向。
  const bt = bal ? ballisticType(bal, g.c, g.n) : null;
  const avoidKey = bt && bt.k === "v" ? "垂直后坐" : bt && bt.k === "h" ? "水平后坐" : null;
  for(const sid of sids){
    let list = slotOpts[sid].o;
    // 弹匣（槽5/12）：不再做容量筛选，直接用该枪实际可装的候选
    if(avoidKey){
      const filtered = list.filter(o => !worsensDeep(o, avoidKey));
      // 仅当过滤后还有候选时才应用（避免某槽全被排除）
      if(filtered.length) list = filtered;
    }
    // 禁用消音（UI 消音=禁用）：该槽排除所有消音器
    if(scopeCfg.noSil) list = list.filter(o => !isSilencer(o));
    // 不装增高架（UI 基座=不装）：排除所有增高架/镜座
    if(scopeCfg.noRiser) list = list.filter(o => !isRiser(o.n));
    /* ★ 禁用镭射（UI 镭射=禁用）：必须真的从候选里剔除镭射件。
       早期只把 wantLaser 置 false，那只跳过「贪心挑一个镭射」的路径，
       镭射件作为**普通候选**仍留在导轨槽（17/19/20）和专用槽（14）里，
       DP 照样会挑它们 —— 于是「禁用镭射」的方案里反而出现 2~3 个镭射。
       表现为：腰射设限时，求解器靠堆镭射凑够腰射（每个 +12），
       而用户根本没要镭射。
       ★ 只在该槽「过滤后仍有非镭射候选」时才剔除，
         避免把纯镭射槽（如某些枪只有战术设备的槽）整个清空导致该槽消失。 */
    if(scopeCfg.noLaser){
      const keep = list.filter(o => !isLaser(o.n));
      if(keep.length) list = keep;
    }
    /* ★ 用户 pin 的槽：候选集只留指定的那一件。
       这样 DP 的槽位集合、状态空间、剪枝表都与「不 pin」时完全一致，
       只是该槽没有别的选择 —— 保证「pin 一个本来就选中的件」结果不变。 */
    /* ★ 用户 pin 的槽：候选只剩 1 件，且**必须存活到最终结果**。
       问题：pin 的件往往 goalVal 低（如扩容弹匣 control -9）、价格高，
       在 DP 的「同分取最便宜」前沿剪枝里会被丢掉 ——
       表现为「配件区选了弹匣，方案里却没有弹匣」。
       解法：给该件加一个「保活分」，使其在当前状态前沿里始终不被支配。
       该分值只影响 DP 存活，不影响最终评分（goalVal 在结果里重算）。 */
    if(pinLimit[sid]){
      const only = list.filter(o => String(o.i) === String(pinLimit[sid].i));
      if(only.length) list = only;
      else list = [pinLimit[sid]];
    }
    /* 弹匣（槽5/12）的操控惩罚系数：数据驱动，不再全库一刀切 ×2。
       ★ README 明确只有 MK4 / MDR / SR-3M / 93R / SVD 五把枪存在官方偏差
         （扩容弹匣的 control 惩罚被官方 change 忽略），
         而早期代码对所有枪的弹匣槽都 ×2，与文档口径不一致，
         也让其它枪的弹匣选择偏保守。
       现在：默认系数 1（按显示值），只有名单内的枪用 MAG_PEN_FACTOR 加重。 */
    const magSlot = (sid === "5" || sid === "12");
    const magPen = (magSlot && MAG_PENALTY_GUNS.has(g.n)) ? MAG_PEN_FACTOR : 1;
    const isPinned = !!pinLimit[sid];
    cand[sid] = list.map(o => {
      const dc0 = gv(o, "c");
      const g0 = goalVal(o,goal);
      return [pv(o), isPinned ? g0 + PIN_BOOST : g0,
              gv(o,"s"), (magSlot && dc0 < 0) ? dc0 * magPen : dc0, o];
    });
  }
  const n = sids.length;
  /* ★ 枢纽槽越权装配修复（实测 UZI 2 处）
     ── 问题：slotOpts 是「入口快照」，而某些槽的候选会「收缩」下游槽 ——
        例：UZI 槽4 的「UZI性能护木」不提供槽8/19/20，
            但快照里这些槽来自同槽另一个候选「UZI导轨护木」。
        DP 在槽4 选了「性能护木」后，快照里的槽8/19 依然存在，
        于是装出了游戏里根本装不上的组合。
     ── 解法：预计算一张「收缩表」，用位掩码做 O(1) 判定。
        ★ 关键性能教训：最初实现是「每个存活方案都重跑一次 expand(gid, picks)」，
          实测 CAR-15 从 10.4s 恶化到 **131.5s（13 倍）**。
          现在改成：每把枪只在入口算一次「候选 → 会关闭哪些槽」的位掩码，
          收尾时一次位与判定，零 expand 调用。 */
  /* ★ 枢纽槽越权装配修复（实测 UZI 2 处）
     ── 问题：slotOpts 是「入口快照」，而某些组合会「收缩」下游槽 ——
        例：UZI 装「UZI导轨护木」+「UZI竞赛性能长枪管」后，
            expand 闭包只剩 2,3,4,5,11,44 —— 槽6/8/19 全消失，
            但快照里它们仍在，DP 于是装出了游戏里装不上的组合。
        ★ 关键：这不是单件效应，而是「枪管 × 护木」的耦合效应，
          所以必须按「当前枪管」重算，不能只算单件。
     ── 解法：按当前枪管预计算「候选 → 会关闭哪些槽」位掩码，收尾时 O(1) 判定。
        ★ 性能教训：最初实现是「每个存活方案都重跑 expand(gid, picks)」，
          实测 CAR-15 从 10.4s 恶化到 131.5s（13 倍）。现在零 expand 调用。 */
  const _pivotKey = String(barrel ? barrel.i : "stock");
  if(!g._pivotCache) g._pivotCache = {};
  let pivotGuns = false, pivotSlotPos = {}, pivotKills = {};
  if(g._pivotCache[_pivotKey] === undefined){
    const slotList = Object.keys(g.s);
    const slotPos = {};
    slotList.forEach((s, i) => { slotPos[s] = i; });
    const seedBase = (barrel && barrel.i != null) ? {"2": barrel.i} : {};
    const so0 = expand(gid, seedBase);
    const baseKeys = Object.keys(so0);
    const kills = {};
    let pivot = false;
    for(const sid of baseKeys){
      if(SCOPE_SLOTS.has(sid)) continue;
      const os = (so0[sid] || {o:[]}).o;
      if(os.length < 2) continue;
      for(const o of os){
        const so = expand(gid, Object.assign({}, seedBase, {[sid]: o.i}));
        let mask = 0, any = false;
        for(const k of baseKeys){
          if(k === sid || so[k]) continue;
          if(slotPos[k] !== undefined){ mask |= (1 << slotPos[k]); any = true; }
        }
        if(any){ (kills[sid] || (kills[sid] = {}))[o.i] = mask; pivot = true; }
      }
    }
    g._pivotCache[_pivotKey] = {pivot, slotPos, kills};
  }
  {
    const c = g._pivotCache[_pivotKey];
    pivotGuns = c.pivot; pivotSlotPos = c.slotPos; pivotKills = c.kills;
  }
  /* O(1) 判定：picks 里任何一件若「关闭了另一件所占的槽」，则非法。 */
  function pivotOK(picks){
    let used = 0;
    for(const sid in picks){
      const q = pivotSlotPos[sid];
      if(q !== undefined) used |= (1 << q);
    }
    for(const sid in picks){
      const ks = pivotKills[sid];
      if(!ks) continue;
      const mask = ks[picks[sid].i];
      if(mask === undefined) continue;
      if(mask & used) return false;
    }
    return true;
  }
  /* ★ 解锁校验：若 picks 里装了「被解锁的槽」，必须确实有解锁件在场。
     否则就是「没买枪身系统却装了枪托」这类越权组合。
     unlockOwners[ms] = ["sid:iid", ...]，任一项命中即合法。 */
  const unlockSlotList = Object.keys(unlockOwners || {});
  function unlockOK(picks){
    if(!unlockSlotList.length) return true;
    /* 预先把 picks 拼成 "sid:iid" 集合 */
    let has = null;
    for(const ms of unlockSlotList){
      if(!picks[ms]) continue;                     // 没装该槽，无需校验
      if(has === null){
        has = new Set();
        for(const sid in picks) has.add(sid + ":" + picks[sid].i);
      }
      let ok = false;
      for(const key of unlockOwners[ms]){
        if(has.has(key)){ ok = true; break; }
      }
      if(!ok) return false;
    }
    return true;
  }
  const sufS = new Array(n+1).fill(0), sufC = new Array(n+1).fill(0);
  const sufM = new Array(n+1).fill(0);            // 后缀还能补齐的基础组掩码
  for(let i=n-1;i>=0;i--){
    const os = cand[sids[i]];
    sufS[i] = sufS[i+1] + Math.max(0, ...os.map(o=>o[2]));
    sufC[i] = sufC[i+1] + Math.max(0, ...os.map(o=>o[3]));
    sufM[i] = sufM[i+1] | (slotBit[sids[i]] || 0);
  }
  /* ★ 0 = 不限制：据枪/操控/腰射增量填 0 表示「该项不设约束」，
     而不是「必须 ≥ 0」。实测填 0 会强制排除所有负增量方案，
     使大量本可行的搭配消失、结果异常。
     要表达「≥ 0」可填 1（显示属性为整数，≥1 即 >0）。 */
  const SC = (minS === 0) ? -Infinity : minS;
  const CC = (cMin === 0) ? -Infinity : cMin;   // cMin = 操控增量下限（净变化值口径，默认 -15）
  /* ---------- 腰射目标（用户口径：填的是「腰射总值」，越大越好）----------
     ★ 与据枪/操控不同，腰射框填的是**面板总值**而不是增量：
         腰射面板 = 枪基础腰射 + 配件腰射增量
       例：M4A1 基础 55，填 100 → 求「面板腰射 ≥ 100」的方案
           （即需要配件提供 ≥ 45 的腰射增量）。
       数值可以超过 100：游戏里面板高于 100 仍有加成，不做上限钳制。
     ★ 0 = 不设目标（用户要求「默认不影响方案」）。
     ★ 镭射不参与：它的腰射是隐性效果（游戏面板不显示、需开激光、多件不叠加），
       已在数据生成层不写入 h 字段。
     ★ 为什么不把腰射塞进 DP 的打包 key：
       实测把 sh 加进 key 后，状态数按「腰射可能取值数」倍增（约 60 倍），
       M4A1 单把枪即从 ~10s 恶化到 Node 堆 OOM（>2GB）。
       腰射件的增量取值很碎（-36~+32 的 12 档），不像据枪/操控那样集中在少数档位，
       做成维度必然爆表。
     ★ 因此分两步：
       ① CUR_HIP_W > 0 → goalVal 里给腰射件加分，让 DP 主动偏好腰射件
          （否则它们会在前沿剪枝里被「更便宜、腰射更低」的件淘汰）；
       ② 收尾用 picks 精确累加腰射，只保留 面板腰射 ≥ 目标 的方案。 */
  const HIP_BASE = gv(g.a, "腰际射击精度");
  const HIP_TARGET = (hMin === 0 || hMin === undefined || hMin === null) ? null : hMin;
  const H_ON = (HIP_TARGET !== null);
  const HIP_NEED = H_ON ? (HIP_TARGET - HIP_BASE) : 0;   // 配件需要补的增量
  CUR_HIP_W = H_ON ? 1 : 0;

  let fg=0, fs=0, fc=0;
  for(const k in fixed){ fg += goalVal(fixed[k],goal); fs += gv(fixed[k],"s"); fc += gv(fixed[k],"c"); }

  /* ★ 整数打包 key（替代字符串 "sc,cc,mk"）：
     实测 sc∈[-34,39]、cc∈[-95,57]、mk≤15，故 OFF_S=64 / OFF_C=128 足够且无碰撞。
     字符串 key 每层要做一次 key.split(",").map(Number)（74 万次 Map.get），
     改整数后省掉全部字符串解析。实测 340/340 参数组合结果完全一致，加速 1.20×。
     ★ 腰射（sh）刻意不进 key，见上方 HC 的说明（会 OOM）。 */
  const OFF_S = 64, OFF_C = 128;
  const mkKey = (s,c,m) => {
    if(!Number.isInteger(s) || !Number.isInteger(c) || !Number.isInteger(m))
      throw new Error("mkKey 需要整数: " + s + "," + c + "," + m);
    return ((s+OFF_S)<<12) | ((c+OFF_C)<<4) | m;
  };
  const unKey = k => {
    const m = k & 15, c = ((k>>4) & 255) - OFF_C, s = (k>>12) - OFF_S;
    return [s,c,m];
  };
  let dp = new Map();
  dp.set(mkKey(fs,fc,initMask), [[fixedCost, fg, {...fixed}]]);

  for(let i=0;i<n;i++){
    const sid = sids[i], os = cand[sid];
    const rs = sufS[i+1], rc = sufC[i+1], rm = sufM[i+1];
    const bit = slotBit[sid] || 0;
    const nd = new Map();
    const push = (k, v) => { if(!nd.has(k)) nd.set(k, []); nd.get(k).push(v); };
    for(const [key, front] of dp){
      const [sc, cc, mk] = unKey(key);
      for(const [cost, gg, picks] of front){
        // 不装该槽：仅在「后面还补得齐基础组」时保留
        if(sc+rs >= SC && cc+rc >= CC && (softCore || ((mk|rm) === FULL))) push(mkKey(sc,cc,mk), [cost, gg, picks]);
        for(const [p, dg, ds, dc, o] of os){
          const nc = cost + p;
          if(!minCostOnly && nc > left + fixedCost) continue;
          // 组内互斥：同一基础组已经装了别的件，就不再装第二件
          if(bit && (mk & bit)) continue;
          const ns = sc+ds, ncc = cc+dc, nmk = mk|bit;
          if(ns+rs < SC || ncc+rc < CC || (!softCore && ((nmk|rm) !== FULL))) continue;
          const np = {...picks}; np[sid] = o;
          if(!occOK(occ, np, sid, o)) continue;
          push(mkKey(ns,ncc,nmk), [nc, gg+dg, np]);
        }
      }
    }
    dp = new Map();
    for(const [key, arr] of nd){
      /* ★ 前沿剪枝：按「价格升序 + goal 降序」扫，保留 goal 严格更高的解。
         —— 这是标准帕累托剪枝，但有个致命副作用：
            「贵但 goal 略低」的解会被永久丢弃，导致预算充裕时也无法升级。
         实测：M7 在预算 50万 / 100万 / 300万 下产出完全相同的方案（都只花 30.9万），
         因为「带击发伤害的 25.8 万枪管」goal 低于「5.8 万实用枪管」，在前沿里被剪掉了。

         ★ 修正：引入 budgetSlack 松弛系数。
           当预算充裕时（left 远大于当前已花费），允许保留「价格更高但 goal 略低」的解，
           只要它的 goal 不低于当前最优的 (1 - slack) 倍。
           这样预算真正参与决策：钱多时愿意为「伤害/初速」这类非线性收益付溢价。 */
      /* ★ minCostOnly：目标是「最终总价最低」，前沿必须按价格剪枝。
         不能复用下面的 goal 帕累托逻辑（它按 goal 降序保留，会丢掉便宜解），
         也不能只保留「最便宜的一条」：
           同一个 key 内，贵的解可能带着更高的 goal，而更高 goal 在后续层
           能换来「更少/更便宜的剩余件」—— 只留最便宜的那条会剪断这条路径。
         实测 G18：只留 1 条 → 报 44708（真值 28783）；按价格帕累托留多条 → 正确。
         剪枝规则：按价格升序扫，只保留「价格更低或 goal 更高」的支配解。 */
      if(minCostOnly){
        arr.sort((a,b)=> a[0]-b[0] || b[1]-a[1]);
        const keepM = []; let bgM = -Infinity;
        for(const x of arr){
          if(x[1] > bgM){ keepM.push(x); bgM = x[1]; }
          if(keepM.length > 24) break;   // 硬上限，防前沿爆炸
        }
        dp.set(key, keepM);
        continue;
      }
      arr.sort((a,b)=> a[0]-b[0] || b[1]-a[1]);
      const keep = []; let bg = -Infinity;
      /* slack 随「预算富余度」变化：预算远超当前花费时更宽容
         ★ 但必须限幅：保留过多解会导致前沿爆炸（实测无上限时 Node 堆内存 OOM）
         ★ minCostOnly 模式恒为 1.0（不松弛）：只保留「同价 goal 最高」的支配解，
           也就是纯帕累托前沿，最便宜的那条路径必然在内。 */
      const rich = left > 0 ? (budget / Math.max(1, left)) : 1;
      const slack = minCostOnly ? 1.0 : (rich >= 3 ? 0.75 : rich >= 1.5 ? 0.90 : 1.0);
      /* 每层额外保留的「贵但接近」解数量上限，防止前沿爆炸 */
      const EXTRA_MAX = 4;
      let extra = 0;
      for(const x of arr){
        if(x[1] > bg){ keep.push(x); bg = x[1]; }
        else if(slack < 1 && extra < EXTRA_MAX && x[1] > 0 && x[1] >= bg * slack){
          keep.push(x); extra++;
        }
        /* ★ 前沿硬上限：超出则丢弃最贵的（保持 goal 优先）。
           实测该上限对 DP 耗时影响极大（40→16 可省 30%+ 时间），
           而 topn=3 时最终只需 3 个解，保留 16 个候选已足够覆盖多样性。 */
        if(keep.length > 16){ keep.sort((a,b)=> b[1]-a[1] || a[0]-b[0]); keep.length = 16; }
      }
      dp.set(key, keep);
    }
  }

  const resAll = [];
  for(const [key, front] of dp){
    const [sc, cc, mk] = unKey(key);
    if(sc < SC || cc < CC) continue;
    if(!softCore && mk !== FULL) continue;   // 硬约束模式下基础配件必须齐备
    for(const [cost, gg, picks] of front){
      // 消音硬约束校验
      if(needSil && !Object.values(picks).some(isSilencer)) continue;
      /* ★ 修复「枢纽槽」越权装配（实测 UZI 2 处）：
         slotOpts 是「入口快照」，而某些槽的候选会「收缩」下游槽 ——
         例：UZI 槽4 的「UZI性能护木」不提供槽8/19/20，
             但快照里这些槽来自同槽另一个候选「UZI导轨护木」。
         DP 在槽4 选了「性能护木」后，快照里的槽8/19 依然存在，
         于是装出了游戏里根本装不上的组合（槽8 前握把 + 槽19 左导轨）。
         解法：用 picks 重算一次闭包，逐槽校验 —— 成本是每个存活方案多一次
         expand（数十次，相比 DP 主体可忽略），只对「确实会收缩」的枪生效。
         ★ 枪管（槽2）本身不参与校验：它是 seed，不是下游槽。 */
      if(pivotGuns && !pivotOK(picks)) continue;
      /* ★ 解锁校验：装了「被解锁的槽」必须有解锁件在场 */
      if(!unlockOK(picks)) continue;
      /* 镭射：软约束 —— 装了更好，装不上不丢方案（不再判定整枪无解）。
         若用户明确指定了 laserId，则必须装到该件才算命中偏好，否则只作降级。 */
      const hasLaserNow = Object.values(picks).some(o => isLaser(o.n));
      const hitLaserId = !wantLaserId || Object.values(picks).some(o => String(o.i) === wantLaserId);
      if(needLaser && !hasLaserNow) { /* 降级计数，不影响结果 */ }
      let tn = 0, hr = 0, rr = 0, rc = 0, hasV = false, hasH = false;
      for(const sid in picks){
        const o = picks[sid];
        /* ★ 精校维度数改查 TUNE_DB（o.t 已从数据里移除，见 main() 的说明） */
        const _tdn = TUNE_DB[String(o.i)];
        if(_tdn) tn += _tdn.length;
        /* ★ 腰射只有一笔：无条件增量。镭射的腰射是隐性效果，
           数据层已不写入，这里再经 hipVal 兜底，绝不计入。 */
        hr += hipVal(o);
        rr += gv(o, "r");
        rc += gv(o, "c");            // ★ 真实操控（状态里的 cc 对弹匣做了加倍，不能直接展示）
        // 混合弹道要用：该方案是否含「垂直件」/「水平件」
        if(!hasV && goalMain(o, "rv") > 0) hasV = true;
        if(!hasH && goalMain(o, "rh") > 0) hasH = true;
      }
      /* 软约束模式：记录「齐备组数 fullN」与「优先级权重 wSum」，
         供最终分层排序使用。
         ★ 不把奖励并入 g：同一 mk 状态内奖励恒定，对 DP 前沿剪枝无影响；
           而并入 g 会让界面的「综合评分」显示成 4000+，误导用户。
         ★ 枪管也算基础件：原厂（不换）= 缺该组，不计入。 */
      /* ★ 腰射目标（总值口径）：面板腰射 = 基础 + 无条件增量，必须 ≥ 目标。
         用 picks 精确累加的 hr 判定（镭射的腰射是隐性效果，数据层已不写入）。
         未设目标时此分支直接跳过（零开销）。 */
      if(H_ON && HIP_BASE + hr < HIP_TARGET) continue;
      /* ★ 用户手动指定的配件（pin）必须真的出现在方案里 —— 硬校验。
         ── 问题：pinLimit 只把「该槽候选收窄成 1 个」，但 DP 循环里
            「不装该槽」的分支依然存在（见上面 push(mkKey(sc,cc,mk), ...)），
            于是求解器可以合法地跳过这个槽。
         ── 表现：配件区选了弹匣，方案里却没有弹匣。
            实测 M4A1 默认 10 万预算：
              M4弹鼓60发      goalVal=-25  p=37,050 → 方案里没有弹匣
              AR 60发扩容弹匣  goalVal=-25  p=51,449 → 方案里没有弹匣
            原因：弹匣的 goalVal 是负分（容量收益低、换弹/操控惩罚实扣），
            价格又贵，在帕累托前沿里必然输给「不装」。
            PIN_BOOST 只保证它「存活」，不保证它「被选中」。
         ── 修法：收尾时校验，picks 里缺任何一个 pin 件就丢弃该解。
            装不下时 solve() 会返回空 → 界面走「无解/超预算」提示，
            而不是静默给出一份不含用户指定件的方案。 */
      {
        let pinMiss = false;
        for(const psid in pinLimit){
          if(!picks[psid]){ pinMiss = true; break; }
        }
        if(pinMiss) continue;
      }
      const hasBarrel = !!(barrel && barrel.i !== null && barrel.i !== undefined);
      const cs = coreStats(reqs, mk, hasBarrel, baseNames);
      resAll.push({g: gg, cost, s:sc, c:rc, h:hr, r:rr, picks, tune:tn, hasV, hasH,
                mk, soft: softCore, fullN:cs.n, wSum:cs.w,
                laserOK: hasLaserNow, laserIdOK: hitLaserId});
    }
  }
  /* ★ 镭射偏好降级：有装上的方案时，丢掉没装的；
     全部都没装上时，保留降级方案（而不是返回空 → 无解）。
     ★ 若用户**明确指定了具体镭射**却一个方案都装不上，
       必须让上层知道（否则界面会静默地给出不含该件的方案）。
       通过返回值上的 laserDropped 标记上报。 */
  let res = resAll;
  let laserDropped = false;
  if(needLaser){
    const withLaser = resAll.filter(x => x.laserOK && x.laserIdOK);
    if(withLaser.length) res = withLaser;
    else if(wantLaserId && resAll.length) laserDropped = true;
  }
  /* ★ 软约束模式：分层排序由 solCmp 内部处理（见 solCmp 开头），
     此处保持单一入口，避免 solve() 汇总各枪管时用另一套口径重排。
     ★ minCostOnly 模式例外：必须按「价格升序」排。
       否则最便宜的方案会被 solCmp（优先比齐备度 / 目标分）排到后面，
       再被下面的 slice(0,60) 截断丢弃 —— 实测 M4A1 因此报出 11.9 万，
       而实际 2.5 万就能出解。 */
  if(minCostOnly) res.sort((a,b)=> a.cost - b.cost);
  else res.sort((a,b)=> solCmp(a, b, goal));
  /* ★ 混合弹道（mv / mh）：方案必须同时含「垂直件」和「水平件」——
     用户要求「混合时两个方向的配件都要」，优先方向只在预算不够装一件时起作用。
     若某方向确实没有可用配件（过滤后为空），则退回不强制。 */
  let out = res;
  if(CUR_HPRI){
    const both = res.filter(x => x.hasV && x.hasH);
    if(both.length) out = both;
  }
  /* ★ 输出上限：topn 小时不必保留过多候选解。
     实测 topn=3 时保留 200 个解会让最终 sort + attrSig 去重变慢；
     保留 max(60, topn*12) 足够覆盖「属性不同」的多样性。 */
  return out.slice(0, Math.max(60, topn*12)).map(x =>
    (x.laserDropped === undefined && laserDropped) ? Object.assign({laserDropped:true}, x) : x);
  }   /* ← dpRun 结束 */

  /* 两段式：先按硬约束（基础四组齐备）求解，无解才降级为软偏好。
     这样高预算的行为与旧版逐字节一致，只有「预算买不起基础组」的枪会走软模式。 */
  if(minCostOnly){
    /* 最小成本模式：预算视为无限（只受「能不能装」约束），
       返回所有可行解里最便宜的那个（含固定件成本）。
       ★ 必须先跑硬约束轮：软模式会放宽「基础四组齐备」，
         得到的价格比真正能用的方案更低，对用户是误导。 */
    const h2 = dpRun(false, true);
    if(h2.length) return h2;
    return dpRun(true, true);
  }
  const hard = dpRun(false);
  if(hard.length) return hard;
  return dpRun(true);
}

/* ---------- 界面 ---------- */
const $ = id => document.getElementById(id);
let cur = null;

/* 枪械类别的固定展示顺序（用户指定）。
   ★ 不能用 .sort() —— 默认按 Unicode 码点排序，
     结果会变成「步枪 / 冲锋枪 / 手枪 / 狙击步枪 …」这种无意义顺序。
     未列出的类别按名称排在最后，保证新增类别不会消失。 */
const CAT_ORDER = ["步枪","冲锋枪","霰弹枪","轻机枪","精确射手步枪","狙击步枪","手枪","特殊武器"];

/* ---------- 子弹价格排序 ----------
   数据来源：构建时注入的 AMMO（data/catalog/ammo.json + data/price/）。
   规则（用户指定）：
     · 只显示 3 / 4 / 5 级；三个等级各自成块常驻，等级之间不混排；
     · 每块内部按价格升序；价格 0（无货 / 不可交易）排在本级最后并标「无价」；
     · 一种子弹被多个枪械类型共用时，在每种类型下都出现；
     · 价格源跟随「③ 设置条件」里的 PRICE_SRC（moligod 交易行现价 / market 第三方）。
   注：AMMO 条目 po = moligod 交易行现价，pm = 第三方市场价。 */
function ammoPrice(a){
  const raw = (PRICE_SRC === "market") ? a.pm : a.po;
  const v = Number(raw);
  return isFinite(v) && v > 0 ? v : 0;
}

function renderAmmo(){
  const box = $("ammoBox"); if(!box) return;
  const cat = $("ammoCat") ? $("ammoCat").value : "";
  /* ★ 保留 objectID：行上加 data-aid，点击时才能查到「可用于哪些枪」（gs） */
  const list = Object.entries(AMMO || {})
    .filter(([, a]) => !cat || (a.u || []).indexOf(cat) !== -1)
    .map(([id, a]) => ({id: id, a: a}));
  let h = "";
  for(const g of [3, 4, 5]){
    const rows = list.filter(r => r.a.g === g)
      .map(r => ({id: r.id, a: r.a, p: ammoPrice(r.a)}))
      .sort((x, y) => {
        if(x.p && y.p) return x.p - y.p;        // 都有价：升序
        if(x.p) return -1;                       // 有价的在前
        if(y.p) return 1;
        return String(x.a.n).localeCompare(String(y.a.n), "zh-Hans-CN");  // 都无价：按名称
      });
    h += `<div class="ammo-g">${g} 级弹<em>${rows.length} 种</em></div>`;
    if(!rows.length){
      h += `<div class="ammo-empty">当前类型下没有 ${g} 级子弹</div>`;
      continue;
    }
    h += `<div class="ammo-tab"><table>`
       + `<tr><th>子弹</th><th>口径</th><th class="num">价格</th></tr>`;
    for(const r of rows){
      const a = r.a;
      const price = r.p ? r.p.toLocaleString() : (a.na ? "不可购买" : "无价");
      const tag = (!cat && a.u && a.u.length)
        ? `<span class="ammo-u">${a.u.join(" / ")}</span>` : "";
      h += `<tr data-aid="${r.id}"${r.p ? "" : " class=\"zero\""}>`
         + `<td>${a.n}${tag}</td><td>${a.c || ""}</td>`
         + `<td class="num${r.p ? "" : " no"}">${price}</td></tr>`;
    }
    h += `</table></div>`;
  }
  box.innerHTML = h;
  /* 事件委派：点任意子弹行 → 弹框显示「可用于哪些枪」 */
  box.querySelectorAll("tr[data-aid]").forEach(tr => {
    tr.onclick = () => {
      const a = AMMO[tr.dataset.aid];
      if(a) openAmmoModal(a);
    };
  });
}

/* ---------- 子弹详情弹框：可用于哪些枪 ----------
   枪名取自 GUNS（页面已内嵌），按 CAT_ORDER 分类展示。
   ★ 数据缺口（M1911 的 ammo 为空）会表现为某类弹「只能用于冲锋枪」，如实展示。 */
function openAmmoModal(a){
  const modal = $("ammoModal"), body = $("ammoModalBody");
  if(!modal || !body) return;
  const price = ammoPrice(a);
  const byCat = {};
  for(const gid of (a.gs || [])){
    const g = GUNS[gid];
    if(!g) continue;
    (byCat[g.c] = byCat[g.c] || []).push(g.n);
  }
  const cats = CAT_ORDER.filter(c => byCat[c])
    .concat(Object.keys(byCat).filter(c => CAT_ORDER.indexOf(c) === -1));
  let h = `<div class="am-h">${a.n}</div>`
        + `<div class="am-sub">${a.g} 级弹 · 口径 ${a.c || "—"} · 价格 ${price ? price.toLocaleString() : (a.na ? "不可购买（交易行无挂单）" : "无价")}</div>`;
  if(!cats.length){
    h += `<div class="am-sub">暂无枪械关联数据（枪-弹关联缺失）</div>`;
  }else{
    const total = cats.reduce((n, c) => n + byCat[c].length, 0);
    h += `<div class="am-g">可用于 ${total} 把枪</div>`;
    for(const c of cats){
      h += `<div class="am-g">${c}（${byCat[c].length}）</div><div class="am-guns">`
         + byCat[c].map(n => `<span class="am-gun">${n}</span>`).join("")
         + `</div>`;
    }
  }
  body.innerHTML = h;
  modal.hidden = false;
  lockAmmoRows(true);
}

/* 弹框打开时锁死子弹行高亮。
   原因（用户反馈：点击反馈会盖到弹框上层）：
     · 点击行的 :hover / :active 底色在弹框出现后仍可能残留（鼠标停在原地 / 触屏粘滞），
       底色会从透明遮罩后透出来，视觉上与弹框叠在一起；
     · 触屏的 tap highlight 更是绘制在元素之上，连弹框也压不住，
       所以在 CSS 里另关掉了 -webkit-tap-highlight-color。
   这里再加一层保障：弹框期间直接禁掉行的高亮背景。 */
function lockAmmoRows(on){
  document.querySelectorAll("#ammoBox .ammo-tab").forEach(el => {
    el.classList.toggle("lock", !!on);
  });
}

function closeAmmoModal(){
  const modal = $("ammoModal");
  if(!modal) return;
  modal.hidden = true;
  lockAmmoRows(false);
  /* 特勤处制造的行锁（与子弹表共用弹框） */
  const cb = $("craftBox");
  if(cb) cb.classList.remove("lock");
}


/* 填充「枪械类型」下拉：固定顺序，只列数据里实际存在的类型，默认「全部」 */
function initAmmo(){
  const sel = $("ammoCat"); if(!sel) return;
  const present = new Set();
  for(const a of Object.values(AMMO || {})){
    for(const c of (a.u || [])) present.add(c);
  }
  const cats = CAT_ORDER.filter(c => present.has(c))
    .concat([...present].filter(c => CAT_ORDER.indexOf(c) === -1).sort());
  for(const c of cats){
    const o = document.createElement("option");
    o.value = c; o.textContent = c; sel.appendChild(o);
  }
  sel.value = "";                 // 默认「全部」
  sel.onchange = renderAmmo;
  renderAmmo();
  /* 弹框关闭：点遮罩 / 点 ✕ / 按 Esc */
  const modal = $("ammoModal");
  if(modal){
    modal.onclick = ev => { if(ev.target === modal) closeAmmoModal(); };
    const x = $("ammoModalX");
    if(x) x.onclick = closeAmmoModal;
    document.addEventListener("keydown", ev => {
      if(ev.key === "Escape" && !modal.hidden) closeAmmoModal();
    });
  }
}

/* ---------- 特勤处制造 ----------
   ★ 核心语义：台等级只影响「耗时」，不影响净利润。
     所以选等级后要按「每小时利润」排序，才能看出该等级下哪个配方最划算。
   数据 CRAFT = { count, generatedAt, places:{tech:"技术中心",...}, recipes:[...] }
   recipe = { i,n,g,cat,sub,icon,place,lv,out,cost,fee,profit,w7,hrs:{1,2,3},pph:{1,2,3},mat:[{n,c,p}] }
*/
const CRAFT_PLACE_ORDER = ["tech", "workbench", "pharmacy", "armory"];  // 制药台排在防具台之上（用户要求）
const CRAFT_TOP_N = 5;          // 每个分类只展示前 N 条（按当前排序）

function craftHours(r, lv){
  return (r.hrs && r.hrs[String(lv)]) || 0;
}
function craftPPH(r, lv){
  const h = craftHours(r, lv);
  if(!h) return 0;
  return (r.pph && r.pph[String(lv)]) || Math.round(r.profit / h);
}
/* 耗时格式化：4.5 → "4.5h"，18 → "18h" */
function fmtHrs(h){
  if(!h) return "—";
  const v = Math.round(h * 10) / 10;
  return (Number.isInteger(v) ? v : v.toFixed(1)) + "h";
}
function fmtMoney(v){
  if(v === null || v === undefined) return "—";
  return Math.round(v).toLocaleString();
}

function renderCraft(){
  const box = $("craftBox"); if(!box) return;
  const list = (CRAFT && CRAFT.recipes) || [];
  if(!list.length){
    box.innerHTML = '<div class="craft-empty">暂无特勤处制造数据。请在 admin 里点「① 只刷价格」抓取。</div>';
    return;
  }
  const place = $("craftPlace") ? $("craftPlace").value : "";
  const lv = +($("craftLevel") ? $("craftLevel").value : 3);
  const sortBy = $("craftSort") ? $("craftSort").value : "pph";

  /* 只看「所需台等级 ≤ 所选等级」的配方（Lv3 含 Lv1/Lv2 能做的） */
  const avail = list.filter(r => (r.lv || 1) <= lv);

  /* 要展示的台：选了具体台就只显示它，否则按固定顺序全部 */
  const places = place ? [place] : CRAFT_PLACE_ORDER;
  const names = (CRAFT.places || {});
  let h = "";

  for(const p of places){
    const all = avail.filter(r => r.place === p);
    if(!all.length) continue;

    /* 排序 */
    const sorted = all.slice().sort((a, b) => {
      if(sortBy === "profit") return b.profit - a.profit;
      if(sortBy === "cost")   return a.cost - b.cost;
      if(sortBy === "hrs")    return craftHours(a, lv) - craftHours(b, lv);
      return craftPPH(b, lv) - craftPPH(a, lv);      // pph 默认
    });
    /* ★ 每个分类只展示前 5 条（用户要求：全部列出太长且无用），
       但计数仍显示该分类的完整条数，避免误以为只有这几条。 */
    const rows = sorted.slice(0, CRAFT_TOP_N);

    const label = names[p] || p;
    h += `<div class="craft-g">${label}`
       + `<em>共 ${all.length} 项，显示前 ${rows.length}</em>`
       + `<span class="badge2">Lv${lv} 耗时</span></div>`;
    h += `<div class="craft-tab"><table>`
       + `<tr><th>产物</th><th class="num">材料成本</th>`
       + `<th class="num">净利润</th><th class="num">耗时</th>`
       + `<th class="num">每小时</th></tr>`;
    for(const r of rows){
      const hrs = craftHours(r, lv);
      const pph = craftPPH(r, lv);
      const lvTag = (r.lv || 1) > 1
        ? ` <span class="craft-lv">Lv${r.lv}</span>` : "";
      const cls = pph > 0 ? "gain" : (pph < 0 ? "loss" : "muted");
      h += `<tr data-cid="${r.i}">`
         + `<td>${r.n}${lvTag}</td>`
         + `<td class="num">${fmtMoney(r.cost)}</td>`
         + `<td class="num ${r.profit >= 0 ? "" : "loss"}">${fmtMoney(r.profit)}</td>`
         + `<td class="num">${fmtHrs(hrs)}</td>`
         + `<td class="num ${cls}">${fmtMoney(pph)}</td></tr>`;
    }
    h += `</table></div>`;
  }
  if(!h) h = '<div class="craft-empty">当前制药台下没有符合条件的配方</div>';
  box.innerHTML = h;

  /* 点击行 → 弹框（复用子弹弹框容器） */
  box.querySelectorAll("tr[data-cid]").forEach(tr => {
    tr.onclick = () => openCraftModal(+tr.dataset.cid, lv);
  });
}

/* 材料清单弹框：复用 #ammoModal 容器 */
function openCraftModal(cid, lv){
  const r = ((CRAFT && CRAFT.recipes) || []).find(x => x.i === cid);
  if(!r) return;
  const modal = $("ammoModal"), body = $("ammoModalBody");
  if(!modal || !body) return;
  const hrs = craftHours(r, lv);
  const pph = craftPPH(r, lv);
  const mats = r.mat || [];
  const matSum = mats.reduce((a, m) => a + (m.p || 0) * (m.c || 1), 0);

  let h = `<div class="am-h">${r.n}</div>`;
  h += `<div class="am-sub">${(CRAFT.places || {})[r.place] || r.place}`
     + `　·　需要台 Lv${r.lv || 1}　·　当前按 Lv${lv} 计算</div>`;

  h += `<div class="am-g">材料清单</div>`;
  h += `<table class="craft-mat"><tr><th>材料</th><th class="num">数量</th>`
     + `<th class="num">单价</th><th class="num">小计</th></tr>`;
  for(const m of mats){
    const sub = (m.p || 0) * (m.c || 1);
    h += `<tr><td>${m.n}</td><td class="num">×${m.c}</td>`
       + `<td class="num">${fmtMoney(m.p)}</td>`
       + `<td class="num">${fmtMoney(sub)}</td></tr>`;
  }
  h += `<tr><td><b>合计</b></td><td class="num"></td><td class="num"></td>`
     + `<td class="num"><b>${fmtMoney(matSum)}</b></td></tr></table>`;

  h += `<div class="am-g">收益（按 Lv${lv} 耗时）</div>`;
  h += `<table class="craft-mat">`
     + `<tr><td>产物现价</td><td class="num">${fmtMoney(r.out)}</td></tr>`
     + `<tr><td>材料成本</td><td class="num">-${fmtMoney(r.cost)}</td></tr>`
     + `<tr><td>手续费</td><td class="num">-${fmtMoney(r.fee)}</td></tr>`
     + `<tr><td><b>净利润</b></td><td class="num"><b>${fmtMoney(r.profit)}</b></td></tr>`
     + `<tr><td>耗时</td><td class="num">${fmtHrs(hrs)}</td></tr>`
     + `<tr><td><b>每小时利润</b></td><td class="num"><b>${fmtMoney(pph)}</b></td></tr>`;
  if(r.w7) h += `<tr><td>7 日最高利润</td><td class="num">${fmtMoney(r.w7)}</td></tr>`;
  h += `</table>`;

  body.innerHTML = h;
  modal.hidden = false;
  const tab = $("craftBox");
  if(tab) tab.classList.add("lock");
}

const AMMO_EX_MIN_PROFIT = 10000;
const AMMO_EX_TYPE_ORDER = ["子弹","赛季限定子弹","枪械","枪械配件","头盔","防弹衣","胸挂","背包","药品"];
function renderAmmoEx(){
  const box = $("ammoExBox"); if(!box) return;
  const items = ((AMMO_EX && AMMO_EX.items) || []).filter(x => (x.profit || 0) > AMMO_EX_MIN_PROFIT);
  if(!items.length){ box.innerHTML = '<div class="craft-empty">暂无净利润 &gt; 1 万的兑换</div>'; return; }
  const sortBy = $("ammoExSort") ? $("ammoExSort").value : "profit";
  const groups = {};
  for(const it of items) (groups[it.mt] = groups[it.mt] || []).push(it);
  const keys = Object.keys(groups).sort((a,b)=>{
    const ia = AMMO_EX_TYPE_ORDER.indexOf(a), ib = AMMO_EX_TYPE_ORDER.indexOf(b);
    return (ia<0?99:ia) - (ib<0?99:ib);
  });
  const cmp = (x,y)=>{
    if(sortBy === "cost") return x.cost - y.cost;
    if(sortBy === "pct") return (y.profit/(y.cost||1)) - (x.profit/(x.cost||1));
    return y.profit - x.profit;
  };
  let h = "";
  for(const k of keys){
    const arr = groups[k].slice().sort(cmp);
    h += `<div class="craft-g">${k}<em>共 ${arr.length} 项</em></div>`;
    h += `<div class="craft-tab"><table>`
       + `<tr><th>产物</th><th class="num">产出</th><th class="num">兑换成本</th>`
       + `<th class="num">产物价值</th><th class="num">净利润</th><th class="num">利润率</th></tr>`;
    for(const r of arr){
      const pct = r.cost > 0 ? (r.profit / r.cost * 100) : 0;
      h += `<tr data-ex="${r.i}">`
         + `<td>${r.n} <span class="craft-lv">${r.dep || ""}</span></td>`
         + `<td class="num">×${r.oc}</td>`
         + `<td class="num">${fmtMoney(r.cost)}</td>`
         + `<td class="num">${fmtMoney(r.rev)}</td>`
         + `<td class="num gain">${fmtMoney(r.profit)}</td>`
         + `<td class="num gain">${pct.toFixed(0)}%</td></tr>`;
    }
    h += `</table></div>`;
  }
  box.innerHTML = h;
  box.querySelectorAll("tr[data-ex]").forEach(tr => {
    tr.onclick = () => openAmmoExModal(+tr.dataset.ex);
  });
}
function openAmmoExModal(id){
  const r = ((AMMO_EX && AMMO_EX.items) || []).find(x => x.i === id);
  if(!r) return;
  const modal = $("ammoModal"), body = $("ammoModalBody"); if(!modal || !body) return;
  let h = `<div class="am-h">${r.n}</div>`;
  h += `<div class="am-sub">${r.dep || ""}　·　${r.mt || ""}　·　产出 ×${r.oc}</div>`;
  h += `<div class="am-g">兑换材料</div>`;
  h += `<table class="craft-mat"><tr><th>材料</th><th class="num">数量</th><th class="num">单价</th><th class="num">小计</th></tr>`;
  for(const m of (r.mat || [])){
    h += `<tr><td>${m.n}</td><td class="num">×${m.c}</td><td class="num">${fmtMoney(m.p)}</td><td class="num">${fmtMoney((m.p||0)*(m.c||1))}</td></tr>`;
  }
  h += `<tr><td><b>合计</b></td><td></td><td></td><td class="num"><b>${fmtMoney(r.cost)}</b></td></tr></table>`;
  h += `<div class="am-g">收益</div>`;
  h += `<table class="craft-mat">`
     + `<tr><td>产物现价</td><td class="num">${fmtMoney(r.out)}</td></tr>`
     + `<tr><td>产物价值（×${r.oc}）</td><td class="num">${fmtMoney(r.rev)}</td></tr>`
     + `<tr><td>材料成本</td><td class="num">-${fmtMoney(r.cost)}</td></tr>`
     + `<tr><td>手续费（13%）</td><td class="num">-${fmtMoney(r.fee)}</td></tr>`
     + `<tr><td><b>净利润</b></td><td class="num"><b>${fmtMoney(r.profit)}</b></td></tr></table>`;
  body.innerHTML = h; modal.hidden = false;
}
function initAmmoEx(){
  const sel = $("ammoExSort"); if(sel) sel.onchange = renderAmmoEx;
  renderAmmoEx();
}

function initCraft(){
  const sel = $("craftPlace"); if(!sel) return;
  const list = (CRAFT && CRAFT.recipes) || [];
  const names = (CRAFT.places || {});
  /* 默认「全部制药台」+ 各台选项，按固定顺序 */
  const o0 = document.createElement("option");
  o0.value = ""; o0.textContent = "全部制药台"; sel.appendChild(o0);
  for(const p of CRAFT_PLACE_ORDER){
    if(!list.some(r => r.place === p)) continue;
    const o = document.createElement("option");
    o.value = p; o.textContent = names[p] || p;
    sel.appendChild(o);
  }
  sel.value = "";
  sel.onchange = renderCraft;
  if($("craftLevel")) $("craftLevel").onchange = renderCraft;
  if($("craftSort"))  $("craftSort").onchange  = renderCraft;

  renderCraft();
}

/* ---------- 配置保存 / 恢复（localStorage） ----------
   ★ 为什么需要：条件（预算/据枪/操控/腰射/消音/方案数）刷新页面就回到默认，
     配件选择切枪就被清空。调好一套参数后无法复用。
     现在两张卡片各有「保存配置 / 载入 / 清除」三个按钮：
       · 设置条件 → 全局一份（所有枪共用）
       · 配件     → 按枪一份（槽位 ID 每把枪不同，不能混用）
     保存后页面加载 / 切到该枪时会自动恢复。
   ★ 存储失败（file:// 或隐私模式禁用 localStorage）不报错，只提示一次。 */
const COND_KEYS = ["budget", "mode", "minS", "cMin", "hMin", "sil", "topn"];
const LS_CONDS = "dfgun_conds_v1";
const LS_PARTS = "dfgun_parts_v1";

const LS = {
  get(k){
    try{ return localStorage.getItem(k); }catch(_){ return null; }
  },
  set(k, v){
    try{ localStorage.setItem(k, v); return true; }catch(_){ return false; }
  },
  del(k){
    try{ localStorage.removeItem(k); return true; }catch(_){ return false; }
  }
};

/* ---- 条件 ---- */
function readConds(){
  const o = {};
  for(const k of COND_KEYS){ const el = $(k); if(el) o[k] = el.value; }
  return o;
}
function applyConds(o){
  if(!o || typeof o !== "object") return false;
  let any = false;
  for(const k of COND_KEYS){
    const el = $(k);
    if(el && o[k] !== undefined && o[k] !== null && o[k] !== ""){
      el.value = o[k];
      any = true;
    }
  }
  return any;
}
function autoLoadConds(){
  const raw = LS.get(LS_CONDS);
  if(!raw) return false;
  try{ return applyConds(JSON.parse(raw)); }catch(_){ return false; }
}

/* ---- 配件（按枪） ---- */
function readPartsMap(){
  const raw = LS.get(LS_PARTS);
  if(!raw) return {};
  try{
    const o = JSON.parse(raw);
    return (o && typeof o === "object") ? o : {};
  }catch(_){ return {}; }
}
function savedPartsFor(gid){
  if(!gid) return null;
  const v = readPartsMap()[gid];
  return (v && typeof v === "object") ? Object.assign({}, v) : null;
}

/* ---- 按钮反馈（临时变色 + 文案） ---- */
function cfgFlash(btn, text, kind){
  if(!btn) return;
  const old = btn.dataset.oldText || btn.textContent;
  btn.dataset.oldText = old;
  btn.textContent = text;
  btn.classList.remove("ok", "err");
  if(kind) btn.classList.add(kind);
  clearTimeout(btn._t);
  btn._t = setTimeout(() => {
    btn.textContent = old;
    btn.classList.remove("ok", "err");
  }, 1600);
}

/* ---------- 保存配置的密码校验 ----------
   ★ 为什么需要：配置存在浏览器 localStorage，但保存/清除属于「写入操作」，
     共用同一台设备/浏览器的人可以随手改掉或删掉别人的配置。
     现在写入前要求输入管理密码（与 admin 页同一个密码，走 /api/login 校验）。
   ★ 只对「写入」要求密码：保存 / 清除；「载入」是只读，不拦。
   ★ 验证通过后用 sessionStorage 记一个标记，本次标签页内不再重复询问；
     关掉标签页即失效（不会永久留权）。
   ★ file:// 模式连不上服务端，无法校验密码 → 明确提示改用 http 访问。 */
const CFG_AUTH_KEY = "dfgun_cfg_auth";

function cfgAuthed(){
  try{ return sessionStorage.getItem(CFG_AUTH_KEY) === "1"; }catch(_){ return false; }
}
function setCfgAuthed(){
  try{ sessionStorage.setItem(CFG_AUTH_KEY, "1"); }catch(_){}
}

/* 返回 true = 允许本次写入。已在本会话验证过则直接放行。 */
async function requireAdmin(){
  if(cfgAuthed()) return true;

  if(location.protocol === "file:"){
    alert("本地文件模式无法校验管理密码。\n\n请改用 http://<服务器地址>:33333/ 打开本页后再保存配置。");
    return false;
  }

  const pw = prompt("保存/清除配置需要管理密码（与 admin 页相同）");
  if(pw === null) return false;              // 用户取消
  if(!pw){ alert("密码不能为空"); return false; }

  try{
    const r = await fetch("/api/login", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({pw})
    });
    if(r.status === 401){ alert("密码错误"); return false; }
    const j = await r.json();
    if(j && j.ok){
      setCfgAuthed();
      return true;
    }
    alert("密码错误");
    return false;
  }catch(e){
    alert("无法连接服务器校验密码：" + e.message + "\n\n请确认通过 http://<服务器地址>:33333/ 访问。");
    return false;
  }
}

function bindCfgButtons(){
  /* ---- 设置条件 ---- */
  const sc = $("saveConds"), lc = $("loadConds"), cc = $("clearConds");
  if(sc) sc.onclick = async () => {
    if(!(await requireAdmin())) return;
    const ok = LS.set(LS_CONDS, JSON.stringify(readConds()));
    cfgFlash(sc, ok ? "已保存 ✓" : "保存失败", ok ? "ok" : "err");
  };
  if(lc) lc.onclick = () => {
    const ok = autoLoadConds();
    if(ok){
      cfgFlash(lc, "已载入 ✓", "ok");
      /* 条件变了，预算/腰射提示要跟着刷新 */
      const gid = $("gun").value;
      if(typeof updateBudgetHint === "function") updateBudgetHint(gid);
      if(typeof updateHipHint === "function") updateHipHint(gid);
    }else{
      cfgFlash(lc, "没有已保存的配置", "err");
    }
  };
  if(cc) cc.onclick = async () => {
    if(!(await requireAdmin())) return;
    const ok = LS.del(LS_CONDS);
    cfgFlash(cc, ok ? "已清除" : "清除失败", ok ? "ok" : "err");
  };

  /* ---- 配件（按当前枪） ---- */
  const sp = $("saveParts"), lp = $("loadParts"), cp = $("clearParts");
  if(sp) sp.onclick = async () => {
    const gid = $("gun").value;
    if(!gid){ cfgFlash(sp, "未选枪", "err"); return; }
    if(!(await requireAdmin())) return;
    const m = readPartsMap();
    m[gid] = Object.assign({}, PARTS_SEL);
    const ok = LS.set(LS_PARTS, JSON.stringify(m));
    cfgFlash(sp, ok ? "已保存 ✓" : "保存失败", ok ? "ok" : "err");
  };
  if(lp) lp.onclick = () => {
    const gid = $("gun").value;
    const saved = savedPartsFor(gid);
    if(!saved){ cfgFlash(lp, "这把枪没有保存过", "err"); return; }
    PARTS_SEL = saved;
    initParts();                       // 重绘下拉框
    cfgFlash(lp, "已载入 ✓", "ok");
  };
  if(cp) cp.onclick = async () => {
    const gid = $("gun").value;
    if(!gid){ cfgFlash(cp, "未选枪", "err"); return; }
    if(!(await requireAdmin())) return;
    const m = readPartsMap();
    if(m[gid]){ delete m[gid]; LS.set(LS_PARTS, JSON.stringify(m)); }
    cfgFlash(cp, "已清除", "ok");
  };
}

function initGuns(){
  initAmmo();                       // 子弹价格排序区块（独立功能）
  initCraft();                      // 特勤处制造区块（随价格更新）
  initAmmoEx();                     // 军需兑换区块（随价格更新）
  /* ★ 先恢复上次保存的「设置条件」（覆盖 HTML 里的默认值），
     再初始化枪械列表 —— 否则预算/腰射提示会按默认值算错。 */
  autoLoadConds();
  bindCfgButtons();
  const present = [...new Set(Object.values(GUNS).map(g => g.c))];
  const cats = present.slice().sort((a, b) => {
    const ia = CAT_ORDER.indexOf(a), ib = CAT_ORDER.indexOf(b);
    if(ia !== -1 && ib !== -1) return ia - ib;
    if(ia !== -1) return -1;
    if(ib !== -1) return 1;
    return a < b ? -1 : a > b ? 1 : 0;
  });
  for(const c of cats){ const o=document.createElement("option"); o.value=c; o.textContent=c; $("cat").appendChild(o); }
  fillGuns("");
  $("cat").onchange = () => fillGuns($("cat").value);
  $("gun").onchange = () => renderGun();
  if($("hMin")) $("hMin").addEventListener("input", () => updateHipHint($("gun").value));
  $("go").onclick = () => run();
  $("priceSrc").onchange = () => {
    PRICE_SRC = $("priceSrc").value;
    renderAmmo();                      // 子弹表跟随价格源刷新
    const keep = $("gun").value;
    fillGuns($("cat").value);
    if(keep){ $("gun").value = keep; renderGun(); }
  };
  // 弹匣容量模式改变 → 重建配件下拉（弹匣槽候选会变）
  /* 预算 / 据枪增量 / 操控增量：右键点数字框（含原生上下调节按钮）置 0。
     ★ 原生 number 的 spinner 无法单独监听右键，但 spinner 属于 input 的
       子区域，contextmenu 事件会在 input 上触发，故直接监听 input 即可。 */
  for(const id of ["budget","minS","cMin","hMin"]){
    const el = $(id);
    if(!el) continue;
    el.addEventListener("contextmenu", ev => {
      ev.preventDefault();
      el.value = "0";
      el.dispatchEvent(new Event("input",  {bubbles:true}));
      el.dispatchEvent(new Event("change", {bubbles:true}));
    });
    el.title = (el.title ? el.title + "　" : "") + "右键点击置 0";
  }
  /* ★ B2 移动端置 0：手机无右键，数字框旁加 ⓪ 按钮（.reset-zero） */
  document.querySelectorAll(".reset-zero").forEach(b => {
    b.onclick = () => {
      const el = $(b.dataset.for);
      el.value = "0";
      el.dispatchEvent(new Event("input",  {bubbles:true}));
      el.dispatchEvent(new Event("change", {bubbles:true}));
    };
  });
  /* ★ 预算变动 / 预算口径切换 → 刷新「基础四件套最少 X 万」提示 */
  const _bh = () => { if($("gun").value) updateBudgetHint($("gun").value); };
  if($("budget")) $("budget").addEventListener("input", _bh);
  if($("mode"))   $("mode").addEventListener("change", _bh);
  /* ★ 数据日期：构建时从 data/price/*.json 读取，不再硬编码。
     交易行快照时刻精确到分钟（moligod 快照每 5 分钟才刷新一次，
     只显示到「天」会让人误判数据新旧）；超过 7 天则标红提醒。 */
  (function paintDates(){
    /* 只做一件事：把「数据抓取时间」填进对应卡片的标题里。
       不再显示快照时间、TTL、解释文字 —— 用户要求简洁。
       DATE 语义 = 我们最后一次成功抓取该数据的时刻（本地时间）。 */
    const m = (DATES && (DATES.moligodFetchedAt || DATES.moligod)) || "";
    const ad = $("ammoDate");
    if(ad) ad.textContent = m ? String(m).slice(5, 16) : "—";
    const sp = (DATES && DATES.specialOpsAt) || m;
    const cd = $("craftDate");
    if(cd) cd.textContent = sp ? String(sp).slice(5, 16) : "—";
    const ae = $("ammoExDate");
    if(ae) ae.textContent = m ? String(m).slice(5, 16) : "—";
  })();
}
/* 枪械名按拼音（中文）+ 字母数字混合排序。
   中文用 Intl.Collator('zh-Hans-CN') 得到拼音顺序；
   中英文混排时，中文排在英文之后（与字典「先英后中」习惯相反，
   这里统一按「字母 → 中文」分组，组内各自排序）。 */
const ZH_COLL = (()=>{ try{ return new Intl.Collator("zh-Hans-CN"); }catch(e){ return null; } })();
function isCJK(ch){ return ch >= "一" && ch <= "鿿"; }
function nameKey(n){
  const first = n.trim().charAt(0);
  return { grp: isCJK(first) ? 1 : 0, s: n };
}
function cmpName(a, b){
  const ka = nameKey(a.n), kb = nameKey(b.n);
  if(ka.grp !== kb.grp) return ka.grp - kb.grp;   // 字母/数字在前，中文在后
  if(ZH_COLL) return ZH_COLL.compare(ka.s, kb.s);
  return ka.s < kb.s ? -1 : ka.s > kb.s ? 1 : 0;
}
function fillGuns(cat){
  const sel = $("gun"); sel.innerHTML = "";
  const list = Object.entries(GUNS).filter(([,g]) => !cat || g.c === cat);
  list.sort((x, y) => cmpName(x[1], y[1]));       // 按枪名拼音 A→Z
  for(const [id,g] of list){
    const o = document.createElement("option");
    o.value = id;
    o.textContent = g.n + "  (" + (pv(g)/10000).toFixed(1) + "万)";
    sel.appendChild(o);
  }
  renderGun();
}
function renderGun(){
  const gid = $("gun").value;
  const g = GUNS[gid]; if(!g) return;
  /* ★ 切枪时清空配件选择：
     PARTS_SEL 是全局对象，若不清空，在 A 枪设置的「禁用 / 指定」会带到 B 枪。
     危害不止是 UI 显示错误：pin 一个 B 枪不存在的配件 ID 时，
     run() 仍会把它塞进 cfg.pin，solveOne 的 needGroups 会把该槽加入待解锁队列，
     触发 unlockFor 自动补前置件 —— 实测 AKM 会凭空多出「[11] 微型瞄具增高架」。
     同时清空「__base / __main / __laser」三个瞄具组与镭射组的值。 */
  if(cur !== g){
    /* ★ 切枪时：若这把枪保存过配件配置就用它，否则清空。
       仍要清空是因为 PARTS_SEL 是全局对象，A 枪的禁用/指定带到 B 枪会误 pin
       不存在的配件 ID，触发 unlockFor 自动补前置件。 */
    const saved = savedPartsFor(gid);
    PARTS_SEL = saved || {};
  }
  cur = g;
  const a = g.a;
  const av = k => (a[k] === undefined || a[k] === null || a[k] === "") ? "—" : a[k];
  const cal = String(av("口径")).replace(/^ammo/, "");     // ammo5.56x45 -> 5.56x45
  $("guninfo").innerHTML = `
    <div class="stat"><div class="k">枪价</div><div class="v">${(pv(g)/10000).toFixed(1)}万</div></div>
    <div class="stat"><div class="k">基础伤害</div><div class="v dmg">${av("基础伤害")}</div></div>
    <div class="stat"><div class="k">护甲伤害</div><div class="v dmg">${av("护甲伤害")}</div></div>
    <div class="stat"><div class="k">优势射程</div><div class="v neu">${av("优势射程")}</div></div>
    <div class="stat"><div class="k">射速（发/分）</div><div class="v neu">${av("射速")}</div></div>
    <div class="stat"><div class="k">枪口初速</div><div class="v neu">${av("枪口初速")}</div></div>
    <div class="stat"><div class="k">后坐力控制</div><div class="v neu">${av("后坐力控制")}</div></div>
    <div class="stat"><div class="k">操控速度</div><div class="v neu">${av("操控速度")}</div></div>
    <div class="stat"><div class="k">武器稳定性</div><div class="v neu">${av("武器稳定性")}</div></div>
    <div class="stat"><div class="k">腰际射击精度</div><div class="v neu">${av("腰际射击精度")}</div></div>
    <div class="stat"><div class="k">基础弹容量</div><div class="v neu">${av("弹匣容量")}</div></div>
    <div class="stat"><div class="k">开火模式</div><div class="v txt">${av("开火模式")}</div></div>
    <div class="stat"><div class="k">口径</div><div class="v txt">${cal}</div></div>`;
  $("out").innerHTML = "";
  initParts();
  const rp = $("resetParts");
  if(rp) rp.onclick = () => { PARTS_SEL = {}; initParts(); };   // 回到默认（脚架仍禁用）
  updateBudgetHint(gid);
  updateHipHint(gid);
}

/* ---------- 预算建议 ----------
   ★ 页面默认预算 10 万，实测 68 把枪里有 12 把「无解」
     （VSS / M14 / SKS / 杠杆式 / SV-98 / AWM / QSZ92G / 沙漠之鹰 / G18 / 93R / G17 / M1911）。
     根因不是求解器缺陷，而是「基础四件套（枪口/前握把/后握把/枪托）」本身就很贵，
     10 万买不起。诊断面板只在无解后才告知，用户容易以为工具不支持这把枪。
     因此切枪时就提前算出「基础四件套最少要多少」，并直接显示在预算框下方。 */
function coreMinCost(gid){
  const so = expand(gid, {});
  let sum = 0;
  for(const rq of coreReqs(so)){
    let mn = Infinity;
    for(const sid of rq.slots)
      for(const o of ((so[sid] || {o:[]}).o || [])) mn = Math.min(mn, pv(o));
    if(mn < Infinity) sum += mn;
  }
  return sum;
}
/* 腰射提示：说明「填的是总值」，并换算出需要配件补多少增量。
   ★ 用户口径：腰射框填总值、越大越好、可超 100。
     不换算的话，用户容易把它当成「增量」来填（填 100 会以为要 +100）。 */
function updateHipHint(gid){
  const el = $("hipHint"); if(!el) return;
  const g = GUNS[gid]; if(!g){ el.textContent = ""; return; }
  const base = gv(g.a, "腰际射击精度");
  const want = +($("hMin") ? $("hMin").value : 0) || 0;
  if(!want){ el.textContent = "基础腰射 " + base + "（填 0 = 不限）"; el.className = "budget-hint"; return; }
  const need = want - base;
  el.textContent = "基础腰射 " + base + " → 需配件补 " + (need > 0 ? "+" + need : need);
  el.className = "budget-hint" + (need > 60 ? " warn" : "");
}
function updateBudgetHint(gid){
  const el = $("budgetHint"); if(!el) return;
  let core = 0;
  try { core = coreMinCost(gid); } catch(e) { core = 0; }
  if(!core){ el.textContent = ""; el.className = "budget-hint"; return; }
  const budget = (+$("budget").value || 0) * 10000;
  const mode = $("mode") ? $("mode").value : "parts";
  const gunPrice = (mode === "total") ? pv(GUNS[gid]) : 0;
  const need = core + gunPrice;
  el.textContent = "基础四件套最少 " + (core/10000).toFixed(2) + " 万"
                 + (gunPrice ? "（含枪价共 " + (need/10000).toFixed(2) + " 万）" : "");
  el.className = "budget-hint" + (budget < need ? " warn" : "");
}

/* ---------- 配件选择（按槽位，默认全部「自动」） ----------
   每个槽位一个下拉：自动 / 禁用 / 具体配件。
   · 自动   交给求解器挑
   · 禁用   该槽一个都不装，并豁免「基础配件至少 1 件」
   · 指定   固定该配件（若该槽需前置件解锁，求解器自动补装） */
let PARTS_SEL = {};          // {槽ID: "auto" | "-1" | 配件ID字符串}
const PARTS_OFF = "-1";      // select 的「禁用」值
/* 不在配件区显示（仍按「自动」参与求解，只是不给手动入口）：
   贴片(4/30/32/34/35)、拉机柄(54)、遮光罩(45)、弹匣座(44)、上副瞄具(40)、侧瞄具(31)、导轨类(14/17/18/19/20) */
/* ★ 已废弃 HIDE_SLOTS 硬编码隐藏。
   旧版在这里隐藏了 17 个槽（弹匣座44 / 贴片30,32,34,35 / 导轨14,17,19,20 /
   上副瞄具40 / 侧瞄具31 / 遮光罩45 / 拉机柄54 …），导致用户无法手动指定这些配件。
   现在改为「按 expand() 闭包动态显示」：裸枪能装的先显示，装了可解锁件后
   自动追加对应槽位。仅在下面保留极少数「永远不需要手动选」的槽。 */
const HIDE_SLOTS = new Set(["54"]);   // 拉机柄：纯外观件，无属性，不显示
/* 默认「禁用」的槽位：脚架类（用户不需要；即使隐藏也在求解时强制不装）*/
/* 默认禁用的槽位：脚架（用户不需要）+ 侧瞄具（31，默认不进方案，需手动开）。
   ★ 侧瞄具默认禁用是用户明确要求：「侧瞄具默认禁用 不要自动进入方案里」。 */
const DEFAULT_OFF_SLOTS = new Set(["10","36","31"]);
/* 瞄具组（由「基座 + 瞄准镜」联动两个下拉管理，不放进普通槽位列表）*/
const SCOPE_GROUP = new Set(["11","41","50"]);

/* ---------- 瞄具组：基座（增高架）→ 瞄准镜（联动）----------
   · 基座：自动 / 不装增高架 / 具体增高架（装在主瞄具位 11）
   · 瞄准镜：候选随基座变化 —— 不装基座时是槽11 的普通瞄具；
             选了基座后变成该基座解锁的「增高座瞄具」(41/50)。
   值存在 PARTS_SEL["__base"] / PARTS_SEL["__main"]。 */
function initScopeGroup(box, gid, g){
  /* 瞄具组：**定向叠加链**，不是任意组合。

     实测事实（DFTTK assembly，K416）
     --------------------------------
       枪本体     → 槽11（36 项，含 3 个增高架 + 各种瞄具）
       微型增高架 → 槽41（6 项红点）
       多用途增高架 → 槽50（16 项瞄具）**且槽50 的候选里还含 微型/MEO 增高架**
       MEO增高架  → 槽11（6 项红点）

     所以叠加是**单向链**：

       槽11 ─┬─ 直接选瞄具            → 结束
             ├─ 微型增高架            → 槽41（红点）
             ├─ MEO增高架             → 槽11 内再选红点（不新增框）
             └─ 多用途增高架          → 槽50 ─┬─ 选瞄具        → 结束
                                              ├─ 微型增高架    → 槽41（红点）
                                              └─ MEO增高架     → 槽41（红点）

     ★ 关键：槽41 **只能由「微型增高架」提供**。
       多用途 → 槽50 → 微型/MEO → 槽41，是三段链，不是随便叠。
       「MEO@11 + 微型@41」也能出槽41，因为槽41 就是微型的产物。

     实现：逐框渲染。每帧用 expand() 重算闭包，
     把「当前已选内容新解锁的槽」按链式顺序追加到**紧邻位置**。 */

  const P_OFF = PARTS_OFF;
  const CSS = "part-f";

  /* 按槽号取候选（排除增高架本身，用于「选瞄具」那一层） */
  function optsOf(sid, picks){
    const so = expand(gid, picks);
    const sv = so[sid];
    return sv ? sv.o : [];
  }

  const rows = [];        // [{sid, label, list}]
  const picks = {};       // {槽: 配件ID}

  /* ---- 第 1 框：槽11 ---- */
  const v11 = PARTS_SEL["__s11"];
  if(v11 && v11 !== P_OFF) picks["11"] = v11;

  rows.push({
    sid: "11",
    label: "瞄准镜 / 增高架",
    list: ((g.s["11"] || {}).o || []),
  });

  /* ---- 第 2 框：槽50（仅当槽11 选了「多用途」类增高架后才存在）---- */
  if(picks["11"]){
    const so = expand(gid, picks);
    if(so["50"]){
      const v50 = PARTS_SEL["__s50"];
      if(v50 && v50 !== P_OFF) picks["50"] = v50;
      rows.push({sid: "50", label: "增高座 / 瞄准镜（第二层）", list: so["50"].o});
    }
  }

  /* ---- 第 3 框：槽41（由「微型增高架」提供，可能在槽11 或槽50 层）---- */
  {
    const so = expand(gid, picks);
    if(so["41"]){
      const v41 = PARTS_SEL["__s41"];
      if(v41 && v41 !== P_OFF) picks["41"] = v41;
      rows.push({sid: "41", label: "微型瞄具位（第三层）", list: so["41"].o});
    }
  }

  /* ---- 第 4 框：槽11 二次选择（MEO 增高架的情况）----
     ★ 问题：选了「MEO微型瞄具增高架」后，没有出现瞄准镜选框。
     ── 根因：MEO 的 socketProviders 是「槽11 → 6 项红点」，
        它的语义是「把槽11 的候选从 32 项收窄成 6 项红点」，
        而不是新开一个槽。
        expand() 后闭包槽位与裸枪完全相同 → 下面三个 if（so["50"]/so["41"]）全不成立
        → 不新增任何框，而第1框已经选成了 MEO 本身，用户无处再选瞄具。
     ── 关键：不能用 `expand()[槽11]` 的并集来推候选 ——
        expand 是「枪本体 + 已装件」的并集，枪本体的 32 项依旧在里面，
        永远看不出「收窄」的效果（实测 32 → 32，无法判定）。
        必须直接读 `g.u.pv[增高架ID]["11"]`，即该增高架自己声明的槽11 候选。
     ── 适用范围：所有「提供槽11」的增高架（全库 64 把枪的 MEO 均如此）。
        若增高架提供的是 41/50 等新槽，则走上面的分支，不会重复。 */
  {
    const v11 = PARTS_SEL["__s11"];
    if(v11 && v11 !== P_OFF){
      const riser11 = ((g.s["11"] || {}).o || []).find(x => String(x.i) === String(v11));
      /* 该增高架自己声明的槽11 候选（不是并集） */
      const own11 = riser11 ? (((g.u && g.u.pv && g.u.pv[String(v11)]) || {})["11"] || null) : null;
      if(riser11 && isRiser(riser11.n) && own11 && own11.length){
        const ownSet = new Set(own11.map(String));
        const list11 = (((g.s["11"] || {}).o) || []).filter(o => ownSet.has(String(o.i)));
        /* 只在「确实收窄了」（比裸枪少）时追加，避免与第1框重复 */
        if(list11.length && list11.length < (((g.s["11"] || {}).o) || []).length){
          const v11b = PARTS_SEL["__s11b"];
          if(v11b && v11b !== P_OFF) picks["11b"] = v11b;
          rows.push({
            sid: "11b",
            label: riser11.n.replace(/增高架|增高座/g, "") + "上的瞄准镜",
            list: list11,
          });
        }
      }
    }
  }

  /* ---- 渲染 ---- */
  const wrapAll = document.createElement("div");
  wrapAll.className = "pgroup";
  const _sh = document.createElement("div");
  _sh.className = "pgroup-h";
  _sh.innerHTML = `<span>瞄具组</span><span class="cnt">基座与瞄准镜联动</span>`;
  const _sbody = document.createElement("div");
  _sbody.className = "scope-group";
  wrapAll.appendChild(_sh);
  wrapAll.appendChild(_sbody);
  for(const row of rows){
    const w = document.createElement("div");
    w.className = CSS;
    const lab = document.createElement("label");
    lab.textContent = row.label;
    const sel = document.createElement("select");
    const mk = (v,t) => { const op = document.createElement("option");
      op.value = v; op.textContent = t; sel.appendChild(op); };
    mk(P_OFF, "不装（默认）");

    /* ★ 增高架排最前（用户要求），其余按倍率升序 */
    const risers = row.list.filter(o => isRiser(o.n));
    const scopes = row.list.filter(o => !isRiser(o.n)).sort(opticCmp);
    for(const o of risers){
      addScopeOpt(mk, o, "【增高架】");
    }
    for(const o of scopes){
      addScopeOpt(mk, o, "");
    }

    const cur = PARTS_SEL["__s" + row.sid];
    sel.value = (cur === undefined) ? P_OFF : cur;
    if(![...sel.children].some(x => x.value === sel.value)) sel.value = P_OFF;

    sel.onchange = () => {
      /* 改上层时，清掉因之失效的下层选择 */
      if(row.sid === "11"){ PARTS_SEL["__s50"] = undefined; PARTS_SEL["__s41"] = undefined; }
      if(row.sid === "50"){ PARTS_SEL["__s41"] = undefined; }
      PARTS_SEL["__s" + row.sid] = sel.value;
      initParts();          // 重绘（可能新增/移除后续框）
    };
    w.appendChild(lab); w.appendChild(sel);
    _sbody.appendChild(w);
  }
  return wrapAll;
}

/* 瞄具下拉项文本：倍率 + 名称 + 价格 + 属性 */
function addScopeOpt(mk, o, prefix){
  const mt = opticTag(o);
  const tag = partTag(o);
  mk(String(o.i),
     (prefix || "") + (mt ? "[" + mt + "] " : "") + o.n
     + "  (" + (pv(o)/10000).toFixed(2) + "万)"
     + (tag ? "  · " + tag : ""));
}

/* ---------- 镭射组：一个下拉选择战术设备/镭射 ----------
   默认「不装」= 不装任何镭射；「自动」= 求解器挑 1 个装上；具体件 = 优先装该件。
   值存在 PARTS_SEL["__laser"]。
   ★ 不再记录「下拉里标称的槽」（sid）：镭射是「哪条导轨都能装」的件，
     早期把它 pin 到候选表里第一个出现的槽（往往是槽14），而槽14 由增高架提供，
     于是 unlockFor 会为了装一个 ¥2.7 万的镭射，额外补一个 ¥2.46 万的增高架。
     实测 45 把枪中招，每次白花 ¥24,635（总多花 ¥110 万）。
     现在只记录配件 ID，交给 solveOne 的 wantLaser 路径选「对目标最有利的槽」。 */
function initLaserGroup(box, gid, g){
  const list = [];
  for(const sid of LASER_SLOTS){          // ★ 与求解器共用同一注册表
    for(const o of ((g.s[sid] || {}).o || [])){
      if(!isLaser(o.n)) continue;
      if(list.some(x => x.i === o.i)) continue;   // ★ 去重：list 里存的是配件对象本身，不是 {o,sid}
      list.push(o);
    }
  }
  list.sort((a,b) => pv(b) - pv(a));
  const wrap = document.createElement("div"); wrap.className = "part-f";
  const lab = document.createElement("label"); lab.textContent = "镭射";
  const sel = document.createElement("select");
  const addOpt = (v,t) => { const op = document.createElement("option"); op.value = v; op.textContent = t; sel.appendChild(op); };
  addOpt("auto", "自动（装 1 个）");
  addOpt(PARTS_OFF, "禁用（不装）");
  for(const o of list){
    const tag = partTag(o);
    addOpt(String(o.i), o.n + "  (" + (pv(o)/10000).toFixed(2) + "万)" + (tag ? "  · " + tag : ""));
  }
  /* ★ 默认「不装」：镭射的腰射加成是隐性的（游戏面板不显示、需开激光才生效、
     多件不叠加），默认装上容易让用户以为工具在乱花钱。
     需要时由用户手动选「自动」或具体某件。 */
  sel.value = PARTS_SEL["__laser"] || PARTS_OFF;
  if(sel.value !== (PARTS_SEL["__laser"] || PARTS_OFF)) sel.value = PARTS_OFF;
  sel.onchange = () => { PARTS_SEL["__laser"] = sel.value; };
  wrap.appendChild(lab); wrap.appendChild(sel);
  /* 包进分组块，与其它部位视觉统一；由 initParts 统一排序插入 */
  const grp = document.createElement("div");
  grp.className = "pgroup";
  const head = document.createElement("div");
  head.className = "pgroup-h";
  head.innerHTML = `<span>镭射</span><span class="cnt">默认不装</span>`;
  const body = document.createElement("div");
  body.className = "pgroup-body";
  body.appendChild(wrap);
  grp.appendChild(head); grp.appendChild(body);
  return grp;
}

/* 槽位排序索引（按 SLOT_ORDER；未列出的排最后） */
function slotOrderIdx(sid){
  for(let i=0;i<SLOT_ORDER.length;i++) if(SLOT_ORDER[i].indexOf(sid) >= 0) return i;
  return SLOT_ORDER.length;
}

/* ---------- 配件分组：按「物理部位」分块，避免一长串平铺的选框 ----------
   分组顺序与 SLOT_ORDER 一致（枪管 → 枪口 → 握把 → 枪托 → 套件 → 瞄具 → 镭射 → 弹匣 → 贴片 → 脚架），
   每个分组内部仍然按 slotOrderIdx 排。
   ★ 用「槽位分组索引」而非白名单，新槽位落入未定义分组时自动归入「其它」，不会丢。 */
const PART_GROUPS = [
  { name: "枪管",        slots: ["2"] },
  { name: "枪口与握把",  slots: ["6","22","8","1","53","43","51","57"] },
  { name: "枪托与套件",  slots: ["3","28","29","67","60","68","38","37","46"] },
  { name: "瞄具与镭射",  slots: ["11","41","50","40","31","58","14","17","18","19","20","45","73"] },
  { name: "弹匣",        slots: ["5","12","44","56"] },
  { name: "贴片",        slots: ["30","32","34","35","4"] },
  { name: "拉机柄",      slots: ["54"] },
  { name: "功能性配件",  slots: ["47","48","49","52","55","59","62","76"] },
  { name: "脚架",        slots: ["10","36"] },
];
const PART_GROUP_OF = (() => {
  const m = {};
  PART_GROUPS.forEach((gr, i) => gr.slots.forEach(s => { m[s] = i; }));
  return m;
})();
function partGroupIdx(sid){
  const gi = PART_GROUP_OF[sid];
  return gi === undefined ? PART_GROUPS.length : gi;   // 未定义 → 「其它」
}

/* ---------- 射程 / 枪口初速：数值缺失时的兑底解析 ----------
   ★ 背景（数据层缺陷，已在分析报告里确认）：
     `DisplayAttrValues.2`（优势射程）在 DFTTK 里全部用 `Mult_A`，
     但 `tools/build_guns3.py` 的 `display_attrs()` 对 `Mult_A` 只写 0、
     不累加数值 → 全库 314 条非零射程值全部丢失，`o.g`（rangePct）几乎恒为空。
     注：`deep_attrs()` 的 `ShotDistance` 实为「枪声传播距离」（声学参数，
     原始 combat.acoustics.shotDistanceMeters），与射程无关，本函数不采用。
     而 `GBullet_Velocity`（枪口初速）在整个 effectsByItemId 里根本不存在。
   ★ 因此这里做「展示层兑底」：
     ① 优先用 `o.g`（数据层修好后自动生效，无需再改这里）
     ② 没有就回退到官方 pro/con 文案里的百分比
        （文案只用于展示，**不参与评分** —— 避免把文本解析值当作可信数据）
   ★ 返回值约定：{ pct: 数字|null, txt: "射程+18%" | "" } */
function rangeInfo(o){
  if(!o) return { pct:null, txt:"" };
  /* ① 面板优势射程百分比：o.g（rangePct，由 Mult_A 累加，已修好数据层） */
  if(typeof o.g === "number" && o.g) return { pct:o.g, txt:"射程"+(o.g>0?"+":"")+o.g+"%" };
  /* ② 面板优势射程绝对值：o.ga（rangeAbs，来自 Initial，语义是「替换成该值」）
        实测：SR25 新星超长枪管 117（裸枪 60）、AS Val 刺客 40（裸枪 21）。
        这是绝对值而不是百分比，必须单独标注，不能当成 +117%。 */
  if(typeof o.ga === "number" && o.ga) return { pct:null, abs:o.ga, txt:"射程="+o.ga };
  /* ③ 兑底：官方文案（数据层缺失时才走这里，仅展示、不参与评分） */
  const txt = [].concat(o.pro||[], o.con||[]).join(" ");
  const m = txt.match(/有效射程(?:与枪口初速)?([+-]\d+)%/);
  if(m){
    const v = +m[1];
    return { pct:v, txt:"射程"+(v>0?"+":"")+v+"%" };
  }
  return { pct:null, txt:"" };
}
/* 枪口初速：DFTTK 无对应数值字段，只能从官方文案解析。
   文案「有效射程与枪口初速+18%」中两者共用同一个百分比。 */
function muzzleVelText(o){
  if(!o) return "";
  const txt = [].concat(o.pro||[], o.con||[]).join(" ");
  let m = txt.match(/有效射程与枪口初速([+-]\d+)%/);
  if(m){ const v = +m[1]; return "枪口初速"+(v>0?"+":"")+v+"%"; }
  m = txt.match(/枪口初速([+-]\d+)%/);
  if(m){ const v = +m[1]; return "枪口初速"+(v>0?"+":"")+v+"%"; }
  return "";
}
/* 配件标签：显示它的关键属性，便于在下拉里挑 */
function partTag(o){
  const t = [];
  const sf = v => (v>0?"+":"") + v;
  if(gv(o,"r")) t.push("后坐"+sf(gv(o,"r")));
  if(gv(o,"s")) t.push("稳定"+sf(gv(o,"s")));
  if(gv(o,"c")) t.push("操控"+sf(gv(o,"c")));
  /* ★ 腰射走 hipVal：镭射的腰射是隐性效果（游戏面板无此数值），不显示。
     早期这里漏了腰射，导致配件下拉里挑腰射件时完全看不到腰射数值，
     只能靠「腰射总值」输入框反推。 */
  if(hipVal(o)) t.push("腰射"+sf(hipVal(o)));
  const d = o.d || {};
  /* ★ 垂直 / 水平后坐必须分开显示（用户痛点）。
     ── 问题：显示属性只有笼统的「后坐+9」，看不出它是压垂直还是压水平。
        实测「堡垒水平补偿器」后坐+9、「沙暴垂直补偿器」后坐+9 ——
        两者在面板上一模一样，但底层一个只降水平、一个只降垂直，
        选错方向等于白花钱。
     ── 数据：底层 GRecoil_V / GRecoil_H（deepDelta 已处理方向：正=改善）。
     ── 命名：压垂直叫「垂直后坐」（与结果表 DEEP_ORDER 一致），
        并标注 ± 方向（改善为 +，恶化为 -）。 */
  if(d["垂直后坐"]){
    const v = deepDelta("垂直后坐", d["垂直后坐"]);
    if(v) t.push("垂直后坐"+(v>0?"+":"")+v.toFixed(0)+"%");
  }
  if(d["水平后坐"]){
    const v = deepDelta("水平后坐", d["水平后坐"]);
    if(v) t.push("水平后坐"+(v>0?"+":"")+v.toFixed(0)+"%");
  }
  if(d["射速"]){ const v = deepDelta("射速", d["射速"]); if(v) t.push("射速"+(v>0?"+":"")+v.toFixed(0)+"%"); }
  /* ★ 射程 / 枪口初速：统一走 rangeInfo / muzzleVelText（含文案兑底）。
     注意 `deep["枪声传播距离"]` 是声学参数，不是射程，别拿来当射程显示。 */
  const rg = rangeInfo(o);
  if(rg.txt) t.push(rg.txt);
  const mv = muzzleVelText(o);
  if(mv) t.push(mv);
  if(o.m !== undefined && o.m !== null) t.push("弹容"+o.m);
  const txt = [].concat(o.pro||[], o.con||[]).join(" ");
  for(const kw of ["特殊伤害","伤害","消音","火光抑制"]) if(txt.indexOf(kw) >= 0) t.push(kw);
  return t.join(" · ");
}
function initParts(){
  /* 配件区：**动态槽位列表**。

     规则（用户要求）
     ----------------
     1. 默认只显示「裸枪（不装任何配件）就能装」的槽位 —— expand(gid, {}) 的结果。
     2. 用户装了某个能解锁新槽的配件后，对应槽位自动出现新选框。
     3. 「自动」模式下由求解器自己决定装什么，用户不干预；
        但已解锁的槽仍列出来，方便用户改成「禁用」或「指定」。
     4. 所有槽位都用中文名（后握把 / 枪口 / 弹匣座 / 弹匣套 …），
        不再出现「槽1」「槽14」这种。

     ★ 与旧版的区别：旧版用 HIDE_SLOTS 硬编码隐藏 17 个槽（含弹匣座 44、
       贴片 30/32/34/35、导轨 14/17/19/20 等），导致用户无法手动指定。
       现在改为「按闭包动态出现」，不再硬编码隐藏。
     */
  const gid = $("gun").value;
  const g = GUNS[gid];
  const box = $("partsBox");
  if(!box || !g) return;
  box.innerHTML = "";

  /* 当前已选（含 pin/seal）→ 用于重算闭包 */
  const picks = {};
  for(const sid in PARTS_SEL){
    if(sid.startsWith("__")) continue;
    const v = PARTS_SEL[sid];
    if(v && v !== "auto" && v !== PARTS_OFF) picks[sid] = v;
  }
  const so = expand(gid, picks);          // 当前闭包

  /* ★ 瞄具组 / 镭射组也按「部位顺序」插入，不再无条件置顶。
     瞄具属于「瞄具与镭射」组（索引 3），镭射也是同一组。
     先拿到它们的节点，最后按分组索引统一 append，保证：
     枪管 → 枪口与握把 → 枪托与套件 → 瞄具与镭射 → 弹匣 → 贴片 → 脚架 */
  const SCOPE_GI = PART_GROUPS.findIndex(g => g.name === "瞄具与镭射");
  const specialNodes = [];               // {gi, node}
  const _scope = initScopeGroup(box, gid, g);
  if(_scope) specialNodes.push({gi: SCOPE_GI, node: _scope});
  const _laser = initLaserGroup(box, gid, g);
  if(_laser) specialNodes.push({gi: SCOPE_GI, node: _laser});

  /* 需要显示的槽位 = 当前闭包里的槽 ∪ 用户已选/已禁用的槽 */
  const sids = new Set(Object.keys(so));
  for(const sid in PARTS_SEL){
    if(sid.startsWith("__")) continue;
    if(g.s[sid]) sids.add(sid);
  }
  const list = [...sids]
    .filter(sid => g.s[sid] && (g.s[sid].o || []).length)
    .filter(sid => !SCOPE_GROUP.has(sid))     // 瞄具组单独管理
    .sort((x,y) => (slotOrderIdx(x) - slotOrderIdx(y)) || (+x - +y));

  /* ★ 按部位分组渲染：先把每个槽位生成成 DOM 节点，再按组塞进各自的容器。
     这样瞄具组 / 镭射组（单独函数追加）仍排在最前，普通槽位按组归位。 */
  const frag = new Map();                 // 组索引 → DocumentFragment
  const nodes = new Map();                // 组索引 → 节点数组

  for(const sid of list){
    if(PARTS_SEL[sid] === undefined)
      PARTS_SEL[sid] = DEFAULT_OFF_SLOTS.has(sid) ? PARTS_OFF : "auto";
    const sv = g.s[sid] || {};
    /* 候选：当前闭包优先；若该槽还没解锁（用户想提前指定），
       回退到该枪数据里的全量候选（求解器会自动补前置件）。 */
    let opts = ((so[sid] && so[sid].o) || []).slice();
    if(!opts.length){
      for(const o of (sv.o || [])) opts.push(o);
    } else if(!MAG_SLOTS.has(sid)){
      for(const o of (sv.o || [])) if(!opts.some(x => x.i === o.i)) opts.push(o);
    }
    opts.sort((a,b) => pv(b) - pv(a));

    const wrap = document.createElement("div");
    wrap.className = "part-f";
    const lab = document.createElement("label");
    lab.textContent = sv.n || ("槽" + sid);
    const sel = document.createElement("select");
    const mk = (v, t) => { const op = document.createElement("option");
      op.value = v; op.textContent = t; sel.appendChild(op); };
    mk("auto", "自动");
    mk(PARTS_OFF, "禁用（不装）");
    for(const o of opts){
      const tag = partTag(o);
      mk(String(o.i), o.n + "  (" + (pv(o)/10000).toFixed(2) + "万)"
         + (tag ? "  · " + tag : ""));
    }
    const want = PARTS_SEL[sid] || "auto";
    sel.value = want;
    if(sel.value !== want) sel.value = "auto";
    /* 已自定义的槽位加高亮，方便一眼看出改过哪里 */
    if(want !== "auto" && want !== PARTS_OFF) wrap.classList.add("pinned");
    else if(want === PARTS_OFF) wrap.classList.add("sealed");
    sel.onchange = () => {
      PARTS_SEL[sid] = sel.value;
      // 选完后重绘：可能解锁/收起了下游槽位
      initParts();
    };
    wrap.appendChild(lab); wrap.appendChild(sel);

    const gi = partGroupIdx(sid);
    if(!nodes.has(gi)) nodes.set(gi, []);
    nodes.get(gi).push(wrap);
  }

  /* 按组索引升序输出；只在有槽位的组才建块。
     ★ specialNodes（瞄具组/镭射组）与普通槽位归并到同一分组索引下，
       保证整体按部位顺序排列，而不是瞄具永远置顶。 */
  const allBlocks = [];                  // {gi, seq, node}
  const order = [...nodes.keys()].sort((a,b) => a - b);
  for(const gi of order){
    const items = nodes.get(gi);
    const name = gi < PART_GROUPS.length ? PART_GROUPS[gi].name : "其它";
    const grp = document.createElement("div");
    grp.className = "pgroup";
    const head = document.createElement("div");
    head.className = "pgroup-h";
    head.innerHTML = `<span>${name}</span><span class="cnt">${items.length} 项</span>`;
    const body = document.createElement("div");
    body.className = "pgroup-body";
    for(const w of items) body.appendChild(w);
    grp.appendChild(head); grp.appendChild(body);
    allBlocks.push({gi, seq: 0, node: grp});
  }
  /* 特殊节点插入到它所属分组的合适位置：
     瞄具组(3) 放在该组普通槽位之前；镭射组(3) 放在之后。 */
  specialNodes.forEach((sp, i) => {
    allBlocks.push({gi: sp.gi, seq: (i === 0 ? -1 : 1), node: sp.node});
  });
  allBlocks.sort((a,b) => (a.gi - b.gi) || (a.seq - b.seq));
  for(const blk of allBlocks) box.appendChild(blk.node);

  /* 折叠摘要 */
  const nCustom = Object.values(PARTS_SEL).filter(v => v && v !== "auto").length;
  const sum = document.querySelector("#partsCard > summary h2");
  if(sum) sum.innerHTML = "② 配件" + (nCustom
    ? ` <span class="tag">已自定义 ${nCustom} 项</span>`
    : ' <span class="slot">（默认全部自动）</span>');
}

function run(){
  /* ★ B1 Loading 态：先禁用按钮 + 显示转圈，再双 rAF 让浏览器先绘制一帧，
     然后才跑同步求解（复杂枪约需 3-10 秒），消除「点击后冻结」的错觉 */
  const btn = $("go");
  if(btn.disabled) return;
  btn.disabled = true;
  btn.dataset.old = btn.textContent;
  btn.textContent = "计算中…";
  $("out").innerHTML = '<div class="empty"><div class="spin"></div>正在求解，请稍候…（复杂枪械约需 3-10 秒）</div>';
  requestAnimationFrame(() => requestAnimationFrame(() => {
    try { runInner(); }
    catch(e){ $("out").innerHTML = '<div class="warn">求解出错：'+e+'</div>'; }
    finally { btn.disabled = false; btn.textContent = btn.dataset.old || "生成方案"; }
  }));
}
function runInner(){
  const gid = $("gun").value, g = GUNS[gid];
  let budget = +$("budget").value * 10000;   // 界面以「万」为单位
  if($("mode").value === "total") budget -= pv(g);
  if(budget <= 0){
    $("out").innerHTML = `<div class="empty">预算不足以购买该枪：枪价 ${(pv(g)/10000).toFixed(2)} 万，`+
      `而总预算为 ${(+$("budget").value).toFixed(1)} 万</div>`;
    return;
  }
  // 配件区 → seal（禁用槽位）/ pin（指定槽位）
  const cfg = { seal:{}, pin:{} };
  for(const sid in PARTS_SEL){
    const v = PARTS_SEL[sid];
    if(v === PARTS_OFF) cfg.seal[sid] = true;
    else if(v && v !== "auto") cfg.pin[sid] = v;
  }
  // 脚架类：无论是否隐藏，一律不装
  for(const sid of DEFAULT_OFF_SLOTS) cfg.seal[sid] = true;
  // 瞄具组：基座 → 瞄准镜（联动）
  /* ★ 瞄具与基座：**默认禁用**。
     旧版默认值为 "auto"（求解器自己挑），现已移除该选项。
     当 PARTS_SEL 里没有记录（首次进入/切枪）时，一律视为「不装」：
       基座不装 → cfg.noRiser = true（排除所有增高架/镜座）
       主瞄具不装 → seal 槽 11/41/50
     ★ 注意：不能用「bId 为 undefined 就跳过」——那会让槽 11 回到 DP 自由槽，
       被自动装上瞄具，与「默认为禁用」的意图相反。 */
  /* ★ 瞄具组：单框联动（__s11 / __s41 / __s50）。
     语义：「选什么装什么」，不选就什么都不装（含增高架）。
     早期用「基座 + 主瞄具」两个框，不选基座时槽11 仍会被自动塞增高架；
     现在改为按槽独立选择，且支持增高架叠加（微型+多用途 / MEO+微型）。 */
  let anyScope = false;
  for(const sid of ["11","41","50"]){
    const v = PARTS_SEL["__s" + sid];
    if(v === undefined || v === PARTS_OFF) continue;
    cfg.pin[sid] = v;
    anyScope = true;
  }
  /* ★ MEO 增高架的特殊情况：「增高架装槽11，它解锁的瞄具也装槽11」。
     ── 数据事实：MEO 的 socketProviders 是「槽11 → 6 项红点」，
        语义是「把槽11 的候选收窄成 6 项」，而不是新开槽。
     ── 校验必须用 `g.u.pv[增高架]["11"]`（该增高架自己声明的候选），
        不能用 expand() 的并集 —— 并集里永远包含枪本体的 32 项，
        会让任何瞄具都「看起来合法」。 */
  if(PARTS_SEL["__s11b"] && PARTS_SEL["__s11b"] !== PARTS_OFF){
    const _base11 = PARTS_SEL["__s11"];
    if(_base11 && _base11 !== PARTS_OFF){
      const _own = ((g.u && g.u.pv && g.u.pv[String(_base11)]) || {})["11"] || [];
      const _ok11 = _own.map(String).includes(String(PARTS_SEL["__s11b"]));
      if(_ok11){
        cfg.pin["11"] = _base11;
        cfg.pin11b = String(PARTS_SEL["__s11b"]);
        anyScope = true;
      }
    }
  }
  if(!anyScope){
    // 完全没选：三个瞄具槽全部禁用，且排除所有增高架
    cfg.seal["11"] = true; cfg.seal["41"] = true; cfg.seal["50"] = true;
    cfg.noRiser = true;
  }
  const silMode = $("sil").value;            // auto / off / must
  if(silMode === "off") cfg.noSil = true;    // 完全排除消音器
  // 弹匣容量：不再限制，弹匣槽直接使用该枪实际可装的候选
  const pinList = [];
  let pinCost = 0;
  for(const sid in cfg.pin){
    const want = String(cfg.pin[sid]);
    let found = null, host = sid;
    for(const s2 in g.s){
      const o = ((g.s[s2] || {}).o || []).find(x => String(x.i) === want);
      if(o){ found = o; host = s2; break; }
    }
    if(found){ pinCost += pv(found); pinList.push((g.s[host] ? g.s[host].n : "槽"+host) + "：" + found.n + "（" + (pv(found)/10000).toFixed(2) + "万）"); }
  }
  if(pinCost > budget){
    $("out").innerHTML = `<div class="empty">你手动指定的配件合计 <b>${(pinCost/10000).toFixed(2)} 万</b>，`+
      `超过当前可用预算 <b>${(budget/10000).toFixed(2)} 万</b>。<br>`+
      `请提高预算、切换预算口径（含枪价 / 仅配件），或减少指定件。<br><br>`+
      pinList.map(t => "· " + t).join("<br>") + `</div>`;
    return;
  }
  const t0 = performance.now();
  const tn = +$("topn").value;   // 0 = 自动
  const needSil = silMode === "must";
  // 镭射：默认「不装」；选「自动」由求解器挑 1 个；选具体件则「优先装该件」
  /* ★ 默认必须不装：PARTS_SEL["__laser"] 是 undefined 时（用户从没碰过该下拉），
     早期这里初始 wantLaser = true，于是求解器会自动装一个镭射。
     现在默认 false，且 undefined 与显式 PARTS_OFF 一样走「完全排除」分支。 */
  let wantLaser = false;
  const lId = PARTS_SEL["__laser"];
  if(lId === undefined || lId === PARTS_OFF){
    /* ★ 关键：禁用镭射必须让求解器真的排除镭射件。
       早期只把 wantLaser 置 false —— 那只跳过「贪心挑一个镭射」的路径，
       镭射件作为普通候选仍留在导轨槽（17/19/20）与专用槽（14）里，
       DP 照样会挑，于是「禁用镭射」的方案里出现 2~3 个镭射。
       腰射设目标时尤其明显：求解器靠堆镭射凑腰射（每个 +12）。 */
    cfg.noLaser = true;
  } else if(lId === "auto"){
    wantLaser = true;                        // 自动：贪心挑 1 个
  } else {
    /* ★ 软偏好：不 pin 到固定槽，而是告知求解器「优先装这个镭射」。
       早期实现把它 pin 到候选表里第一个出现的槽（多为槽14），
       而槽14 由增高架提供 → unlockFor 会额外补一个 ¥2.46 万的增高架；
       即使枪管（如 AKM 长枪管）已经把槽17/19/20 打开了，也照样白花这笔钱。
       现在只传配件 ID，由 solveOne 在「当前枪管已解锁的镭射槽」里选最合适的，
       枪管解决不了时才退到增高架路线。 */
    cfg.laserId = String(lId);               // 软偏好：尽量装它，装不上则放弃
  }
  const goalRaw = "auto";   // 「优化目标」已移除：一律按弹道自动（结果区可点排序按钮重排）
  /* ★ 直接把 "auto" 传给 solve()，**不要**在外部先 resolveGoal 一次：
     resolveGoal 会写全局 CUR_HPRI，外部提前解析后 solve() 内部的
     resolveGoal(gid, goalEff) 不再重新设置，一旦中间插入了别的枪的计算，
     混合弹道的优先方向就会用错枪。 */
  const minS = +$("minS").value, cMin = +$("cMin").value, hMin = +$("hMin").value;
  const r = solve(gid, budget, minS, cMin, hMin,
                  "auto", wantLaser, tn, cfg, needSil);
  const goalEff = r.goal || resolveGoal(gid, "auto");
  const ms = (performance.now()-t0).toFixed(0);
  /* ★ 无解时算出「至少要多少钱」，而不是让用户自己猜。
     ★ 只在确实无解时才跑（minCost 要再跑一次 DP，高预算枪可能几十秒）；
       有解时传 null，零额外开销。
     ★ 口径跟随「预算口径」下拉：
         parts（仅配件）→ 只报配件价
         total（含枪价）→ 报配件 + 枪价 */
  let mc = null;
  if(!r.sols.length){
    mc = minCost(gid, minS, cMin, hMin, "auto", wantLaser, cfg, needSil);
    if(mc) mc.mode = $("mode").value;   // "parts" | "total"
  }
  /* ★ 手动指定的配件装不下时，必须明确告知（否则用户只会看到「无解」，
     完全不知道是自己选的那个件导致的）。
     ── 背景：pin 件现在是硬约束（见 solveOne 里「用户手动指定的配件必须真的出现」）。
        当它超预算 / 与其他约束冲突时，solve() 返回空，
        而 minCost() 也会因为同一个 pin 而失败 → mc = null，
        界面只会说「即使预算无限也无解」，与真正原因无关。
     ── 因此这里重新算一次「不 pin 时的最省成本」，与「含 pin 件的最省成本」对比，
        把差异直接说清楚。 */
  let pinBlocked = null;
  if(!r.sols.length && Object.keys(cfg.pin).length){
    const cfgNoPin = Object.assign({}, cfg, {pin:{}});
    let mcNoPin = null;
    try { mcNoPin = minCost(gid, minS, cMin, hMin, "auto", wantLaser, cfgNoPin, needSil); } catch(e){ mcNoPin = null; }
    const pinNames = [];
    let pinCost = 0;
    for(const sid in cfg.pin){
      const want = String(cfg.pin[sid]);
      let found = null;
      for(const s2 in g.s){
        const o = ((g.s[s2]||{}).o||[]).find(x => String(x.i) === want);
        if(o){ found = o; break; }
      }
      if(found){
        pinNames.push((g.s[sid] ? g.s[sid].n : "槽"+sid) + "：「" + found.n + "」（" + (pv(found)/10000).toFixed(2) + "万）");
        pinCost += pv(found);
      }
    }
    pinBlocked = {
      names: pinNames,
      pinCost: pinCost,
      needWithPin: mc ? (mc.mode === "total" ? mc.costTotal : mc.costParts) : null,
      needNoPin: mcNoPin ? (mcNoPin.mode === "total" ? mcNoPin.costTotal : mcNoPin.costParts) : null,
      solvableWithoutPin: !!(mcNoPin && mcNoPin.sol),
    };
  }
  render(g, r.sols, budget, ms, tn === 0, needSil, r.diag, goalEff, goalRaw, mc, r, pinBlocked);
}
function sign(v){ return v>0? "pos" : v<0? "neg" : "neu"; }

/* 底层属性 → 带颜色与符号的标签
   颜色一律由 deepDelta 判定（>0 改善=绿，<0 恶化=红），
   避免各分支各写一套方向判断导致前后矛盾。
   「射速」特殊处理：deep.射速 是「射击间隔倍率」，
   文本要显示「射速本身」的变化方向（+7% = 变快），故取反。 */
function deepTag(name, v){
  const dv = deepDelta(name, v);            // >0 改善 / <0 恶化
  const cls = dv > 0 ? "pos" : dv < 0 ? "neg" : "neu";
  let txt = "";
  if(v.Mult_A !== undefined){
    let pct = v.Mult_A * 100;
    if(name === "射速") pct = -pct;         // 间隔倍率 → 射速变化
    txt = (pct>0?"+":"") + pct.toFixed(0) + "%";
  } else if(v.Mult_C !== undefined){
    txt = "×" + v.Mult_C.toFixed(2);
  } else if(v.Addend !== undefined){
    txt = (v.Addend>0?"+":"") + v.Addend;
  } else if(v.Initial !== undefined){
    txt = "=" + v.Initial;
  }
  return `<span class="dt ${cls}">${name} ${txt}</span>`;
}
/* 结果区排序：点击按钮按 后坐力/据枪/操控 从高到低重排方案（再点切换升序）。
   只影响展示顺序，不影响求解结果。 */
let CUR_SOL = null;
function sortSols(key, btn){
  const st = CUR_SOL;
  if(!st) return;
  /* ★ 只改「展示顺序」，不重建卡片 HTML。
     早期这里是重新拼 h + innerHTML，导致：
       ① 所有卡片重建，筛选高亮全部丢失；
       ② 无法保证 DOM 顺序与 res 索引对应。
     现在用 CSS order 重排，卡片仍带 data-idx，筛选永远能找到正确方案。 */
  if(key === null){                       // 复位：回到求解器原始顺序
    st.sortKey = null; st.asc = false;
    st.order = st.res.map((_, i) => i);
  } else {
    st.asc = (st.sortKey === key) ? !st.asc : false;   // 同键再点 → 升降切换
    st.sortKey = key;
    const dir = st.asc ? -1 : 1;                       // 首次点击 = 降序（高→低）
    st.order = st.res.map((_, i) => i).sort((ia, ib) => {
      const x = st.res[ia], y = st.res[ib];
      const d = (y[key]||0) - (x[key]||0);
      return dir * d || ((x.cost||0) - (y.cost||0)) || (ia - ib);
    });
  }
  const box = document.getElementById("solList");
  if(box){
    st.order.forEach((idx, pos) => {
      const el = box.querySelector('.sol[data-idx="' + idx + '"]');
      if(el) el.style.order = String(pos);
    });
  }
  const best = st.res[st.order[0]] ? st.res[st.order[0]].g : 0;
  document.querySelectorAll("#sortBar button").forEach(b => {
    b.classList.remove("active");
    b.textContent = b.dataset.base + " ↓";
    if(b.dataset.key) b.setAttribute("aria-pressed", "false");
  });
  if(btn){
    btn.classList.add("active");
    btn.setAttribute("aria-pressed", "true");
    btn.textContent = btn.dataset.base + (key === null ? " ↺" : (st.asc ? " ↑" : " ↓"));
  }
  /* 序号/同分标签跟着新顺序更新 */
  st.order.forEach((idx, pos) => {
    const el = box && box.querySelector('.sol[data-idx="' + idx + '"]');
    if(!el) return;
    const no = el.querySelector(".badge");
    if(no) no.textContent = "方案 " + (pos + 1);
    const same = el.querySelector(".sameTop");
    if(same) same.style.display = (pos > 0 && st.res[idx].g === best) ? "" : "none";
  });
}

function render(g, res, budget, ms, auto, needSil, diag, goalEff, goalRaw, mc, meta, pinBlocked){
  meta = meta || {};
  if(!res.length){
    let h = '';
    const w1 = v => (v/10000).toFixed(2) + "万";
    /* ---------- 手动指定的配件装不下：优先说明这个原因 ----------
       用户选了弹匣/枪管等，结果方案为空时，最大概率是「那个件太贵 / 与约束冲突」。
       不把这件事说清楚，用户会以为工具坏了。 */
    if(pinBlocked && pinBlocked.names && pinBlocked.names.length){
      h += `<div class="card"><h2>无法生成方案</h2>`;
      h += `<div class="cheap warn2">`;
      h += `<b>你在配件区手动指定的配件装不下。</b><br>`;
      h += pinBlocked.names.join("<br>");
      h += `<br><br>`;
      if(pinBlocked.solvableWithoutPin && pinBlocked.needNoPin !== null){
        h += `去掉指定件后最省方案只需 <b>${w1(pinBlocked.needNoPin)}</b>`;
        if(pinBlocked.pinCost > 0) h += `，而指定的件本身就要 <b>${w1(pinBlocked.pinCost)}</b>`;
        h += `。建议：提高预算、把「指定」改回「自动」，或换一个更便宜的配件。`;
      } else {
        h += `即使不指定该配件也无解 —— 说明卡住的是其他约束（预算 / 据枪 / 操控 / 腰射 / 必须带消音），请一并检查。`;
      }
      h += `</div></div>`;
      $("out").innerHTML = h;
      return;
    }
    /* ---------- 最省方案价格：直接告诉用户「至少要多少钱」----------
       ★ 用户痛点：只报「无解」等于让用户自己猜价格。
       ★ 口径跟随「预算口径」下拉：
           parts（仅配件）→ 只报配件价，并按该口径给出建议预算
           total（含枪价）→ 报配件 + 枪价
       ★ mc === null 表示「即使预算无限也无解」，那是约束本身不可满足
         （据枪/腰射上限不够、必须带消音但没有消音器等），
         下面的 diag 会给出具体原因，此时不该报一个价格误导用户。 */
    if(mc){
      const isTotal = mc.mode === "total";
      const need = isTotal ? mc.costTotal : mc.costParts;
      const lack = need - budget;
      h += `<div class="card"><h2>无法生成方案</h2>`;
      h += `<div class="cheapest">
        <div class="cheap-t">最省可行方案需要
          <b>${w1(need)}</b>
          <span class="cheap-sub">（${isTotal ? "含枪价：" + w1(mc.costTotal) + " = 配件 " + w1(mc.costParts) + " + 枪价 " + w1(pv(g)) : "仅配件：" + w1(mc.costParts) + "（不含枪价）"}）</span>
        </div>
        <div class="cheap-d">${
          lack > 0
            ? `当前预算 ${w1(budget)}，还差 <b class="lack">${w1(lack)}</b>。把预算提到 <b>${(Math.ceil(need/100)/100).toFixed(2)}万</b> 以上即可生成。`
            : `当前预算 ${w1(budget)} 已经高于最省方案价格，说明卡住的不是预算 —— 请检查下面的其他限制条件。`
        }</div>
        <div class="cheap-d">该价格对应的是<b>基础配件齐备</b>（枪口 / 前握把 / 后握把 / 枪托各至少 1 件）的最省组合：
          ${Object.keys(mc.sol.picks).filter(sid => !mc.sol.picks[sid]._stock).length} 件配件。</div>
      </div>`;
    } else if(diag && diag.items && diag.items.length){
      h += `<div class="card"><h2>无法生成方案</h2>`;
      h += `<div class="cheap warn2"><b>即使预算无限也无解</b> —— 说明不是钱的问题，而是约束本身满足不了。请按下面的提示调整条件。</div>`;
    }
    if(diag && diag.items && diag.items.length){
      const cls = {err:"diag-err", warn:"diag-warn", info:"diag-info"};
      if(!h) h += `<div class="card"><h2>无法生成方案</h2>`;
      if(diag.mustCost || diag.coreCost) h += `<div class="hint">可用预算 ${(diag.budget/10000).toFixed(2)}万${diag.mustCost?`　固定项花费 ${(diag.mustCost/10000).toFixed(2)}万`:''}${diag.coreCost?`　基础配件最少 ${(diag.coreCost/10000).toFixed(2)}万`:''}</div>`;
      h += `<ul class="diaglist">`;
      for(const it of diag.items){
        h += `<li class="${cls[it.kind]||'diag-info'}">${it.text}</li>`;
      }
      h += `</ul></div>`;
    } else if(!h){
      h = '<div class="empty">无可行解 —— 请放宽约束或提高预算</div>';
    }
    $("out").innerHTML = h;
    return;
  }
  const a = g.a;
  // 弹道倾向
  const bt = ballisticType(g.bal, g.c, g.n);
  let h = `<div class="warn">属性计算基于官方接口数据，个别枪械（MK4/MDR/SR-3M/93R/SVD）的弹匣惩罚处理存在偏差，实际以游戏内为准。</div>`;
  /* ★ 价格源状态条：避免「页面写着交易行现价、实际全是 null 回退到第三方价」的静默漂移。
     这里直接统计本次方案用到的配件里有多少真带有 po/pm。 */
  {
    const seenObj = [];
    for(const r of res) for(const sid in r.picks) seenObj.push(r.picks[sid]);
    const nPo = seenObj.filter(o => typeof o.po === "number" && o.po > 0).length;
    const nPm = seenObj.filter(o => typeof o.pm === "number").length;
    const srcName = { moligod: "交易行现价（moligod）", market: "第三方市场价" }[PRICE_SRC] || PRICE_SRC;
    let fallback = "";
    if(PRICE_SRC === "moligod" && nPo === 0 && seenObj.length){
      fallback = `<b style="color:#e3b341">（本次方案涉及的配件都没有交易行价，已回退到第三方市场价）</b>`;
    }
    h += `<div class="hint" style="margin-bottom:10px">当前价格源：<b>${srcName}</b>`
       + `　覆盖：配件 ${nPo}/${seenObj.length} 件有交易行价、${nPm} 件有第三方价 ${fallback}</div>`;
  }

  // ---- 弹道倾向提示 ----
  if(g.bal){
    const b = g.bal;
    const rule = btRule(g.c);
    const mY = b.meanY, mH = b.meanH;
    const sp = b.spikeY;
    // 数据不足（没算出均值）时的提示
    const infoRows = [
      `<span>每发垂直 <b>${mY == null ? "—" : mY.toFixed(2)}</b></span>`,
      `<span>每发水平 <b>${mH == null ? "—" : mH.toFixed(2)}</b></span>`,
      `<span>垂直跳跃度 <b>${sp == null ? "—" : sp.toFixed(2)}</b></span>`,
      `<span>统计发数 <b>${b.used || 0}</b>${b.used < b.shots ? "（原序列 " + b.shots + " 发）" : ""}</span>`,
    ].join("");
    let head, sub, adv;
    if(!bt){
      head = "稳定性优先";
      sub = "霰弹枪 / 狙击步枪 / 特殊武器不做弹道判定";
    } else {
      head = bt.label;
      sub = bt.desc;
    }
    adv = btAdvice(bt);
    /* 手工标定表里存在、但数据推算无法得出的枪 → 明确标注口径来源，
       避免用户以为是工具算出来的。 */
    const manualHit = !!(g.n && typeof BALLISTIC_MANUAL !== "undefined" && BALLISTIC_MANUAL[g.n]);
    const srcTag = manualHit ? "（人工标定）" : (bt ? "（数据推算）" : "");
    h += `<div class="bal">
      <div class="bal-t">当前枪械弹道倾向：<b>${head}</b>${srcTag}</div>
      <div class="bal-d">${sub}</div>
      <div class="bal-s">${infoRows}</div>
      ${rule ? `<div class="bal-d">判定阈值（${rule.group} 组）：每发垂直 ≥ <b>${rule.vY}</b> · 每发水平 ≥ <b>${rule.vH}</b>（前 30 发均值口径）</div>` : ""}
      <div class="bal-d">建议优化方向：${adv}</div>
    </div>`;
  }

  const goalName = {r:"后坐力控制", s:"据枪稳定性", c:"操控速度", h:"腰际射击精度",
                    rv:"垂直后坐", rh:"水平后坐",
                    rvrh:"垂直+水平后坐（混合）"}[goalEff] || "";
  const goalShown = (goalRaw === "auto") ? `自动（按弹道）→ ${goalName}` : goalName;
  // 筛选卡片（默认折叠）放最前；生成结果卡片在后
  h += renderFilters(res, g);

  h += `<div class="card sol-panel"><h2>生成结果（${res.length} 个方案 · 耗时 ${ms}ms${auto?' · 自动模式':''}）</h2>
        <details class="notes"><summary>说明 / 图例</summary><div class="notes-body">
        <div class="hint">优化目标：<b>${goalShown}</b>　｜　排序：齐备度 → 目标值 → 稳定性 → 操控（降幅越小越好）→ 可精校项 → 花费。
        ${auto?'自动模式下只列出<b>属性组合不同</b>的方案。':''}
        ${(meta.feasible !== undefined && meta.feasible > res.length)
            ? `<br>共找到 <b>${meta.feasible}</b> 个可行解，已按属性去重并取前 <b>${res.length}</b> 个（上限 ${meta.cap || ALL_CAP}）。`
            : (meta.feasible !== undefined ? `<br>共找到 <b>${meta.feasible}</b> 个可行解（均已去重）。` : '')}
        ${meta.laserDropped ? '<br><b style="color:#e3b341">你指定的镭射在当前条件下无法装入，以下方案已自动放弃该偏好。</b>' : ''}
        ${needSil?'<br><b style="color:#79c0ff">已按“必须带消音”生成，所有方案均含消音器。</b>':''}</div>
        <div class="legend">
          <span><b>显示属性</b> 游戏内面板可见</span>
          <span><b>底层属性</b> 射速/初速/垂直水平后坐/开火稳定等</span>
          <span><b style="color:#3fb950">绿色</b> 改善</span>
          <span><b style="color:#f85149">红色</b> 变差</span>
          <span><b>可精校</b> 可在游戏内微调的范围</span>
        </div>
        </div></details>`;
  CUR_SOL = { g:g, res:res, a:a, goalEff:goalEff, sortKey:null, asc:false,
              order: res.map((_, i) => i) };
  h += `<div class="sorts" id="sortBar"><span class="slabel">排序（点击从高到低）：</span>
    <button type="button" data-key="r" data-base="后坐力" aria-pressed="false" onclick="sortSols('r',this)">后坐力 ↓</button>
    <button type="button" data-key="s" data-base="据枪" aria-pressed="false" onclick="sortSols('s',this)">据枪 ↓</button>
    <button type="button" data-key="c" data-base="操控" aria-pressed="false" onclick="sortSols('c',this)">操控 ↓</button>
    <button type="button" data-key="h" data-base="腰射" aria-pressed="false" onclick="sortSols('h',this)">腰射 ↓</button>
    <button type="button" data-key="" data-base="默认顺序" aria-pressed="false" onclick="sortSols(null,this)">复位 ↺</button>
    <span class="slabel" style="margin-left:6px">再点一次切换升序</span></div>`;
  h += `<div id="solList" style="display:flex;flex-direction:column">`;
  const best = res[0] ? res[0].g : 0;
  res.forEach((r,i)=>{
    h += renderSol(g, r, i, best, a, goalEff);
  });
  h += `</div>`;   // 关闭 #solList
  h += `</div>`;   // 关闭 .sol-panel（普通卡片）
  $("out").innerHTML = h;

  bindFilters(res);
}

/* ---------- 筛选栏：按指定维度 ---------- */
function renderFilters(res, g){
  g = g || cur;   // 兼容旧调用；优先用本次求解的枪，避免全局 cur 被切枪污染
  // 统计每个筛选维度的命中方案数
  const counts = {};
  for(const d of FILTER_DEFS){
    counts[d.id] = res.filter(r => Object.values(r.picks).some(o => d.match(o))).length;
  }

  let h = `<details class="card sol-filters-card"><summary><h2>④ 筛选（可多选，取交集）</h2></summary>
    <div class="hint">仅列出<b>当前方案中实际存在</b>的选项。选中后对应配件行会<b style="color:#e3b341">高亮为黄色</b>。</div><div class="filters">`;
  const rows = [];
  const fbtns = [];
  for(const d of FILTER_DEFS){
    const n = counts[d.id];
    if(!n) continue;
    fbtns.push(`<button class="fbtn" data-kind="f" data-val="${d.id}">${d.label}<i>${n}</i></button>`);
  }
  if(fbtns.length) rows.push(`<div class="frow"><span class="flabel">配件特性</span>${fbtns.join("")}</div>`);

  // 弹道方向：仅当方案里确实存在（且是改善方向）时才显示
  const cntPure = res.filter(r => Object.values(r.picks).some(o => (o.r||0) > 0)).length;
  const bt = g ? ballisticType(g.bal, g.c, g.n) : null;
  const balBtns = [];
  if(cntPure > 0) balBtns.push(`<button class="fbtn bal" data-kind="b" data-val="pure">纯后坐<i>${cntPure}</i></button>`);
  if(bt){
    /* ★ 混合弹道（m/mv/mh）必须同时给出垂直/水平两个按钮，
       否则界面上一旦显示「混合」，却没有任何方向可筛，与 CUR_HPRI 脱节。
       data-val 直接用底层属性名，bindFilters 不再需要把 k 映射成 key。 */
    for(const key of btFilterKeys(bt)){
      const cntBal = res.filter(r => Object.values(r.picks).some(o =>
        improvesDeep(o, key))).length;
      if(cntBal > 0){
        const dk = key === "垂直后坐" ? "v" : "h";
        const short = key === "垂直后坐" ? "垂直" : "水平";
        const prio = (bt.pri === dk) ? "（优先）" : "";
        balBtns.push(`<button class="fbtn bal" data-kind="b" data-val="${dk}">枪械弹道优化：${bt.label} · ${short}${prio}<i>${cntBal}</i></button>`);
      }
    }
  }
  if(balBtns.length) rows.push(`<div class="frow"><span class="flabel">弹道方向</span>${balBtns.join("")}</div>`);

  h += rows.join("");
  h += `</div><div class="fstat" id="fstat"></div></details>`;
  return h;
}

function bindFilters(res){
  const activeF = new Set(), activeB = new Set();
  const btns = [...document.querySelectorAll(".fbtn")];
  const matchF = (r,id) => {
    const d = FILTER_DEFS.find(x=>x.id===id);
    return d && Object.values(r.picks).some(o => d.match(o));
  };
  // 弹道方向匹配
  const matchB = (r, val) => {
    if(val === "pure") return Object.values(r.picks).some(o => (o.r||0) > 0);
    const key = val==="v" ? "垂直后坐" : val==="h" ? "水平后坐" : null;
    if(!key) return true;
    return Object.values(r.picks).some(o => improvesDeep(o, key));
  };
  const upd = () => {
    const flags = res.map(r => {
      for(const id of activeF) if(!matchF(r,id)) return false;
      for(const v of activeB) if(!matchB(r,v)) return false;
      return true;
    });
    let shown = 0;
    /* ★ 关键：用卡片上的 data-idx 反查方案，不能靠 DOM 顺序 == res 顺序。
       sortSols() 会重排 #solList，一旦重排，`forEach((el,i)=>res[i])`
       就把筛选/高亮应用到错误的方案上（隐藏错方案、高亮错配件）。 */
    document.querySelectorAll("#solList .sol").forEach(el => {
      const i = +el.dataset.idx;
      const ok = (activeF.size===0 && activeB.size===0) || !!flags[i];
      el.style.display = ok ? "" : "none";
      if(ok) shown++;
    });
    // 高亮命中的配件行（黄色）
    document.querySelectorAll("#solList .sol").forEach(el => {
      const r = res[+el.dataset.idx];
      if(!r) return;
      el.querySelectorAll("tr[data-sid]").forEach(tr => {
        const o = r.picks[tr.dataset.sid];
        if(!o) return;
        let hit = false;
        for(const id of activeF){
          const d = FILTER_DEFS.find(x=>x.id===id);
          if(d && d.match(o)) hit = true;
        }
        for(const v of activeB) if(matchB({picks:{x:o}}, v)) hit = true;
        tr.classList.toggle("hit", hit);
      });
    });
    const fs = document.getElementById("fstat");
    const nsel = activeF.size + activeB.size;
    if(fs) fs.textContent = nsel
      ? `已选 ${nsel} 项，命中 ${shown} / ${res.length} 个方案`
      : `共 ${res.length} 个方案`;
    btns.forEach(b => {
      const k = b.dataset.kind==="f" ? activeF : activeB;
      b.classList.toggle("on", k.has(b.dataset.val));
    });
  };
  btns.forEach(b => {
    b.onclick = () => {
      const k = b.dataset.kind==="f" ? activeF : activeB;
      k.has(b.dataset.val) ? k.delete(b.dataset.val) : k.add(b.dataset.val);
      upd();
    };
  });
  upd();
}

function renderSol(g, r, i, best, a, goal){
    let h = "";
    const gv2 = r.g, sc = r.s, cc = r.c, hr = r.h || 0;
    const total = r.cost + pv(g);
    const sameTop = gv2 === best;

    // 四项显示属性（含目标）
    const BASE_CN = {r:["后坐力控制","后坐力"], s:["武器稳定性","稳定"],
                     c:["操控速度","操控"], h:["腰际射击精度","腰射"]};
    const goalKey = (goal === "rv" || goal === "rh" || goal === "rvrh") ? "r" : goal;
    const goalName = {r:"后坐力", s:"稳定", c:"操控", h:"腰射"}[goalKey];

    // 目标值（放第一位并高亮）
    let goalPart = "";
    if(goal === "rv" || goal === "rh" || goal === "rvrh"){
      // 底层目标：展示该方向的改善幅度
      const dks = goal === "rvrh" ? ["垂直后坐","水平后坐"]
                : [goal === "rv" ? "垂直后坐" : "水平后坐"];
      const parts = [];
      for(const dk of dks){
        let tot = 0;
        for(const sid in r.picks){
          const o = r.picks[sid], d = o.d || {};
          for(const k in d){
            // ★ 精确匹配：不再用 startsWith，否则「垂直后坐(单/点射)」会被算进全自动后坐的展示值
            if(k !== dk) continue;
            tot += deepDelta(k, d[k]);
          }
        }
        // 显示「后坐力本身的变化」：tot 是「改善量」(正=变好)，
        // 这里取反 —— 显示 -12% 表示后坐力降低 12%（好），+12% 表示变大（差）
        const disp = -tot;
        parts.push(`${dk === "垂直后坐" ? "垂直" : "水平"} ${disp>0?"+":""}${disp.toFixed(0)}%`);
      }
      goalPart = `<span class="goalv">${parts.join(" ｜ ")}</span>`;
    } else {
      const base = a[BASE_CN[goalKey][0]];
      /* ★ 必须显示「真实面板增量」（r.r / sc / cc / r.h），不能用 gv2。
         gv2 = r.g 是求解器的综合评分（含等级分 + 面板后坐×0.2），
         早期用它冒充面板值，导致同一张卡片上「后坐力」出现两个数字：
         顶部 +52（评分） vs 右侧 +23（真实），差值可达 20~30 点。 */
      const val = goalKey === "r" ? (r.r||0) : goalKey === "s" ? sc : goalKey === "c" ? cc : (r.h || 0);
      goalPart = `<span class="goalv" title="求解器综合评分 ${gv2.toFixed(1)}（含等级分与面板后坐加权，仅供排序参考）">${goalName} ${val>0?"+":""}${val}</span>`;
    }

    /* ---------- 方案级「底层净变化」汇总 ----------
       ★ 用户痛点：底层属性（垂直后坐 / 射速 / 换弹时间…）只在展开后的
         每行配件里各自显示，看不出「整个方案合起来到底把底层改成了什么样」。
         这里把方案里所有配件的 deep 累加，生成一行汇总放在折叠标题栏里，
         收起状态下也能一眼看到底层有没有硬伤。
       ★ 累加口径与求解器一致：Mult_A 相加、Mult_C 相乘、Addend 相加
         （求解器 semVal / goal 分支用的都是 deepDelta 累加）。 */
    const _deepAcc = {};
    for(const sid in r.picks){
      const _o = r.picks[sid];
      if(!_o || _o._stock) continue;
      const _d = _o.d || {};
      for(const k in _d){
        const v = _d[k];
        const acc = _deepAcc[k] || (_deepAcc[k] = {Mult_A:0, Mult_C:1, Addend:0, Initial:null, d:0});
        if(v.Mult_A !== undefined) acc.Mult_A += v.Mult_A;
        if(v.Mult_C !== undefined) acc.Mult_C *= v.Mult_C;
        if(v.Addend !== undefined) acc.Addend += v.Addend;
        if(v.Initial !== undefined) acc.Initial = v.Initial;
        acc.d += deepDelta(k, v);
      }
    }
    const _deepKeys = DEEP_ORDER.filter(k => _deepAcc[k] && Math.abs(_deepAcc[k].d) > 0.05)
      .concat(Object.keys(_deepAcc).filter(k => !DEEP_ORDER.includes(k) && Math.abs(_deepAcc[k].d) > 0.05));
    let deepSumPart = "";
    if(_deepKeys.length){
      const _tags = _deepKeys.map(k => {
        const A = _deepAcc[k];
        let txt = "";
        if(Math.abs(A.Mult_A) > 0.0001){
          let pct = A.Mult_A * 100;
          if(k === "射速") pct = -pct;          // 间隔倍率 → 射速变化（与 deepTag 同口径）
          txt = (pct > 0 ? "+" : "") + pct.toFixed(0) + "%";
        }else if(Math.abs(A.Mult_C - 1) > 0.0001){
          txt = "×" + A.Mult_C.toFixed(2);
        }else if(Math.abs(A.Addend) > 0.0001){
          txt = (A.Addend > 0 ? "+" : "") + A.Addend;
        }else if(A.Initial !== null){
          txt = "=" + A.Initial;
        }else{
          return "";
        }
        const cls = A.d > 0 ? "pos" : A.d < 0 ? "neg" : "neu";
        return `<span class="dt ${cls}" title="${{"pos":"改善","neg":"恶化","neu":"无变化"}[cls]}">${k} ${txt}</span>`;
      }).filter(Boolean);
      if(_tags.length){
        deepSumPart = `<div class="sol-deep"><span class="sol-deep-k">底层净变化</span>${_tags.join("")}</div>`;
      }
    }

    /* ★ 方案默认折叠：用 <details>，点标题栏展开看配件明细。
       头部本身已经浓缩了关键信息（价格 / 四项面板值 / 底层净变化），
       默认展开会让 3~12 个方案的表格把页面撑得很长。 */
    h += `<details class="sol" data-idx="${i}">
      <summary class="sol-h">
        <div class="sol-main">
          <span class="badge">方案 ${i+1}</span>
          <span class="tag sameTop" style="${sameTop && i>0 ? "" : "display:none"}">同分</span>
          ${r.tune ? '<span class="tag">可精校 '+r.tune+' 项</span>' : ''}
          <span class="sol-price" title="配件总价">${r.cost.toLocaleString()}</span>
          <span class="sol-total">含枪总价 ${total.toLocaleString()}</span>
          ${goalPart}
        </div>
        <div class="sol-stats">
          <div title="后坐力面板 ${a["后坐力控制"]+(r.r||0)} = 原始 ${a["后坐力控制"]} + 增量 ${(r.r||0)>0?"+":""}${r.r||0}"><span class="k">后坐力</span><span class="v ${sign(r.r)}">${(r.r||0)>0?"+":""}${r.r||0}</span></div>
          <div title="操控面板 ${a["操控速度"]+cc} = 原始 ${a["操控速度"]} + 增量 ${cc>0?"+":""}${cc}"><span class="k">操控</span><span class="v ${sign(cc)}">${cc>0?"+":""}${cc}</span></div>
          <div title="稳定面板 ${a["武器稳定性"]+sc} = 原始 ${a["武器稳定性"]} + 增量 ${sc>0?"+":""}${sc}"><span class="k">稳定</span><span class="v ${sign(sc)}">${sc>0?"+":""}${sc}</span></div>
          <div title="腰际射击精度面板 ${a["腰际射击精度"]+hr} = 原始 ${a["腰际射击精度"]} + 增量 ${hr>0?"+":""}${hr}"><span class="k">腰射</span><span class="v ${sign(hr)}">${a["腰际射击精度"]+hr}</span><small style="font-size:10px;opacity:.6;margin-left:2px">${hr>0?"+":""}${hr}</small></div>
        </div>
        ${deepSumPart}
      </summary>
      <div class="sol-b"><table>
        <tr><th style="width:52px">序号</th><th style="width:74px">位置</th><th>配件</th>
            <th style="width:82px">价格</th><th>显示属性</th>
            <th style="width:250px">底层属性</th><th style="width:340px">可精校 / 特性</th></tr>`;
    /* ★ 过滤掉「原厂枪管（不换）」这类虚拟件：它成本为 0、无属性，
       只是求解器用来表达「不换枪管」的内部标记，不应占用表格行。 */
    Object.keys(r.picks).filter(sid => !(r.picks[sid] && r.picks[sid]._stock))
      .sort(slotCmp).forEach((sid, _idx)=>{
      const o = r.picks[sid];
      /* ★ 腰射标签走 hipVal：镭射的腰射是隐性效果（游戏面板无此数值），
         不显示。其余属性照常。 */
      /* ★ 射程 / 枪口初速必须出现在「显示属性」列：
         早期这里写死了只有 ["r","c","s","h"] 四项，
         即使 ACN 里已经定义了 g:"射程%"，也从来没被用到。
         于是枪管、消音器这类「射程 ±30%」的关键差异在结果表里完全看不见。
         现在：ACN 四项 + 射程（rangeInfo）+ 枪口初速（muzzleVelText）。 */
      const tagList = ["r","c","s","h"]
        .map(k => [k, k === "h" ? hipVal(o) : o[k]])
        .filter(([,v]) => v)
        .map(([k,v]) => `<span class="${v>0?'pos':'neg'}">${ACN[k]}${v>0?"+":""}${v}</span>`);
      const _rg = rangeInfo(o);
      if(_rg.txt){
        /* 绝对值（rangeAbs）没有「好坏」方向，用中性色；百分比才用 pos/neg */
        const _rcls = (_rg.abs !== undefined) ? "neu" : (_rg.pct > 0 ? "pos" : "neg");
        tagList.push(`<span class="${_rcls}">${_rg.txt}</span>`);
      }
      const _mv = muzzleVelText(o);
      if(_mv){
        const _mvm = _mv.match(/([+-]\d+)%/);
        const _mvv = _mvm ? +_mvm[1] : 0;
        tagList.push(`<span class="${_mvv>0?'pos':'neg'}">${_mv}</span>`);
      }
      const tags = tagList.join(" ");

      // 底层属性
      let deepHtml = "";
      if(o.d){
        const parts = [];
        for(const k of DEEP_ORDER){
          if(!(k in o.d)) continue;
          parts.push(deepTag(k, o.d[k]));
        }
        for(const k in o.d){ if(!DEEP_ORDER.includes(k)) parts.push(deepTag(k, o.d[k])); }
        deepHtml = parts.join(" ");
      }

      // 精校 + 特性（消音等）—— 精校：分组两行（维度名 + 属性值）
      let extra = "";
      const _td = (typeof TUNE_DB !== "undefined") ? TUNE_DB[String(o.i)] : null;
      if(_td && _td.length){
        /* ★ 精校展示：必须把「左拉 / 右拉」两端都显示出来。
           ── 问题：早期只取了滑块右端（input=+50）的数值，左拉端完全丢失。
              用户看到「额外后坐力控制 +6%」，以为左右拉都是 +6（都是好事），
              实际上左拉是 -6%（变差）。
           ── 现在：后端同时输出 vlo（左拉）/ vhi（右拉），
              若两端符号不同，渲染成「左 -6% → 右 +6%」，一眼看出方向。
              若两端相同（或只有一端），退回单值显示。 */
        const fmtV = v => (v > 0 ? "+" : "") + v + "%";
        extra = _td.map(d=>{
          const body = d.items.map(x => {
            if(x.v === null || x.v === undefined) return x.attr;
            const hasLo = (x.vlo !== undefined && x.vlo !== null);
            const hasHi = (x.vhi !== undefined && x.vhi !== null);
            /* 两端符号不同 → 明示方向；相同 → 只显示一个值 */
            if(hasLo && hasHi && (x.vlo > 0) !== (x.vhi > 0) && x.vlo !== x.vhi){
              return `${x.attr} 左${fmtV(x.vlo)} → 右${fmtV(x.vhi)}`;
            }
            return `${x.attr}${fmtV(x.v)}`;
          }).join("~");
          return `<span class="tune2" title="范围 ${d.range}">`
               + `<span class="d">${d.dim}${d.u ? " " + d.u : ""}</span>`
               + `<span class="v">${body}</span></span>`;
        }).join("");
      }
      /* ★ 已移除 `else if(o.t)` 兜底分支：o.t 已从数据中删除，
         且实测「有 t 但 TUNE_DB 无」的配件为 0 个、「有 TUNE_DB 但无 t」也为 0 个，
         两个集合完全相等，该分支是不可达的死代码。 */
      if(o.pro) extra += o.pro.filter(t=>/消音|枪声|火光|抑制/.test(t))
        .map(t=>`<span class="tag sil">${t}</span>`).join("");

      h += `<tr data-sid="${sid}"><td class="slot">${_idx+1}</td><td class="slot">${g.s[sid]?g.s[sid].n:""}</td>
            <td>${o.n}</td><td>${pv(o).toLocaleString()}</td>
            <td>${tags||'<span class="slot">—</span>'}</td>
            <td class="deep">${deepHtml||'<span class="slot">—</span>'}</td>
            <td>${extra}</td></tr>`;
    });
    h += `</table></div></details>`;
    return h;
}
initGuns();

/* ---------- 版本改动记录（按日期折叠）----------
   数据来自 data/changelog/changelog.json（由 tools/build_changelog.py 生成）。
   每次更新（CLI 或 admin 端）都会拍快照并与上一份对比，因此手动在 admin
   更新也会自动出现在这里，无需手工维护。
   默认只展开最近一次；每组最多先显示 12 条，点「展开全部」看完整。 */
(function renderChangelog(){
  const box = $("clog");
  if(!box) return;
  const seasons = (CLOG && CLOG.seasons) || [];
  const cnt = $("clogCnt");
  if(!seasons.length){
    box.innerHTML = '<div class="cl-empty">暂无属性改动记录。' +
      '下次更新（含 admin 端手动更新）会自动记录。</div>';
    if(cnt) cnt.textContent = "";
    return;
  }
  const totalUpdates = seasons.reduce((s,e) => s + (e.updates||0), 0);
  const totalCount = CLOG.totalCount !== undefined ? CLOG.totalCount
                    : seasons.reduce((s,e) => s + (e.count||0), 0);
  if(cnt) cnt.textContent = `　${seasons.length} 个赛季 · ${totalUpdates} 次更新 · ${totalCount} 项改动`;

  const LIMIT = 12;
  const esc = s => String(s === null || s === undefined ? "—" : s)
    .replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;");

  function rowHtml(c){
    const hasNum = (typeof c.old === "number" && typeof c.new === "number");
    const dir = hasNum ? (c.new > c.old ? "up" : c.new < c.old ? "dn" : "") : "";
    const dlt = (hasNum && c.delta !== null && c.delta !== undefined && c.delta !== 0)
      ? `<span class="cl-delta ${dir}">(${c.delta > 0 ? "+" : ""}${c.delta})</span>` : "";
    return `<div class="cl-row">
      <span class="cl-name" title="${esc(c.name)}">${esc(c.name)}</span>
      <span class="cl-field">${esc(c.field)}</span>
      <span class="cl-old">${esc(c.old)}</span>
      <span class="cl-arrow">→</span>
      <span class="cl-new ${dir}">${esc(c.new)}</span>${dlt}
    </div>`;
  }

  function groupHtml(title, arr, idx, openAll){
    if(!arr || !arr.length) return "";
    const shown = arr.slice(0, LIMIT).map(rowHtml).join("");
    const rest = arr.length - LIMIT;
    const more = (rest > 0 && !openAll)
      ? `<button class="cl-more" data-more="${idx}">展开全部 ${arr.length} 项（还有 ${rest} 项）</button>`
      : "";
    return `<div class="cl-grp">${title}（${arr.length}）</div>`
         + `<div data-body="${idx}">${shown}</div>${more}`;
  }

  box.innerHTML = seasons.map((e, i) => {
    const isCur = (CLOG.currentSeason === e.season);
    const range = (e.firstDate && e.lastDate)
      ? (e.firstDate === e.lastDate ? e.firstDate : `${e.firstDate} ~ ${e.lastDate}`)
      : "";
    /* 赛季内每次更新的子条目（折叠在赛季下） */
    const items = (e.items || []).map((it, j) => {
      const g2 = groupHtml("枪械属性", it.guns, `${i}u${j}g`);
      const p2 = groupHtml("配件属性", it.parts, `${i}u${j}p`);
      return `<details class="cl-upd">
        <summary>
          <span class="cl-upd-t">${esc(it.date)}</span>
          <span class="cl-vs">对比 ${esc(it.prevDate)}</span>
          <span class="cl-upd-n">${it.count} 项</span>
        </summary>
        <div class="cl-body">${g2}${p2}</div>
      </details>`;
    }).join("");

    const g = groupHtml("枪械属性（赛季累计）", e.guns, `${i}g`);
    const p = groupHtml("配件属性（赛季累计）", e.parts, `${i}p`);

    /* 赛季新增内容（新枪 / 新配件） */
    const ag = (e.addedGuns || []).map(x => `<span class="cl-add">+ ${esc(x.name)}</span>`).join("");
    const ap = (e.addedParts || []).map(x => `<span class="cl-add">+ ${esc(x.name)}</span>`).join("");
    const rg = (e.removedGuns || []).map(x => `<span class="cl-del">− ${esc(x.name)}</span>`).join("");
    const rp = (e.removedParts || []).map(x => `<span class="cl-del">− ${esc(x.name)}</span>`).join("");
    let addedHtml = "";
    if(ag || ap || rg || rp){
      addedHtml = `<div class="cl-grp">赛季新增 / 移除</div>`
        + `<div class="cl-addbox">${ag}${ap}${rg}${rp}</div>`;
    }

    return `<details class="cl-day"${i === 0 ? " open" : ""}>
      <summary>
        <span class="cl-season">${esc(e.name || e.season)}</span>
        ${isCur ? '<span class="cl-cur">当前</span>' : ""}
        <span class="cl-date">${esc(range)}</span>
        <span class="cl-vs">${e.updates} 次更新</span>
        <span class="cl-badge">${e.count} 项</span>
      </summary>
      <div class="cl-body">
        <div class="cl-grp">本季更新明细</div>
        ${items || '<div class="cl-empty">本季无单次记录</div>'}
        <div class="cl-grp">赛季累计变化（${esc(e.firstDate || "")} → ${esc(e.lastDate || "")}）</div>
        ${addedHtml}
        ${(e.guns && e.guns.length) || (e.parts && e.parts.length)
            ? g + p
            : (addedHtml ? '' : '<div class="cl-empty">本季累计无变化</div>')}
      </div>
    </details>`;
  }).join("");

  /* 「展开全部」：把该组剩余项追加到容器 */
  box.addEventListener("click", ev => {
    const btn = ev.target.closest(".cl-more");
    if(!btn) return;
    ev.preventDefault();
    const key = btn.dataset.more;
    const body = box.querySelector(`[data-body="${key}"]`);
    if(!body) return;
    /* key 形如 "0g" / "0p"（赛季累计）或 "0u1g" / "0u1p"（单次更新） */
    const m = key.match(/^(\d+)(?:u(\d+))?([gp])$/);
    if(!m) return;
    const se = seasons[parseInt(m[1], 10)];
    const arr = m[2] !== undefined
      ? ((se.items || [])[parseInt(m[2], 10)] || {})[m[3] === "g" ? "guns" : "parts"]
      : se[m[3] === "g" ? "guns" : "parts"];
    if(!arr) return;
    body.innerHTML = arr.map(rowHtml).join("");
    btn.remove();
  });
})();

/* ---------- 深/浅色切换 ----------
   首次访问跟随系统 prefers-color-scheme；用户手动切换后记入 localStorage。 */
(function(){
  const KEY = "dfgun_theme";
  const root = document.documentElement;
  const mq = window.matchMedia ? window.matchMedia("(prefers-color-scheme: light)") : null;
  const sysTheme = () => (mq && mq.matches) ? "light" : "dark";
  const btn = document.getElementById("themeBtn");
  function paint(){
    const cur = root.getAttribute("data-theme") || sysTheme();
    if(btn) btn.textContent = (cur === "light") ? "🌙 深色" : "☀️ 浅色";
  }
  const saved = localStorage.getItem(KEY);
  root.setAttribute("data-theme", saved || sysTheme());
  paint();
  if(btn) btn.onclick = () => {
    const cur = root.getAttribute("data-theme") || sysTheme();
    const next = (cur === "light") ? "dark" : "light";
    root.setAttribute("data-theme", next);
    localStorage.setItem(KEY, next);
    paint();
  };
  if(mq && mq.addEventListener) mq.addEventListener("change", e => {
    if(!localStorage.getItem(KEY)){ root.setAttribute("data-theme", e.matches ? "light" : "dark"); paint(); }
  });
})();

/* 数据更新入口：统一走本地服务的 /admin 页面（不在工具页里放按钮，避免误点）。 */
</script>
</body>
</html>
"""


if __name__ == "__main__":
    main()
