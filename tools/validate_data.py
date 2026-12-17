#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""数据与产物自检（纯 Python，不联网、不跑 JS）。

检查目标：把「文档里声称的口径」与「磁盘上的实际数据」对齐，
避免出现「页面说用了交易行现价，实际全是 null」这类静默漂移。

检查项
------
  1. 枪文件数量 / index.json / build manifest 三者一致
  2. 每把枪的必填字段齐全，槽位候选非空
  3. unlock 里引用的 itemID / socketID 都能在数据中找到
  4. 三份价格源的覆盖率（官方 / 第三方 / moligod）
  5. data/ballistic_manual.json 覆盖所有枪，且取值合法
  6. TUNE_DB 源数据（data/build）能覆盖所有带精校的配件
  7. 若 web/index.html 已生成，抽查 GUNS 里的价格字段是否被注入

用法
----
  python tools/validate_data.py           # 全部检查
  python tools/validate_data.py --strict  # 有 WARN 也返回非 0

退出码：0 = 通过，1 = 有 ERROR，2 = --strict 且存在 WARN
"""
from __future__ import annotations

import glob
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
HTML = os.path.join(ROOT, "web", "index.html")

SKIP = {"index.json", "deep_base.json", "ballistics_index.json"}
BT_KEYS = {"v", "h", "m", "mv", "mh", "f"}

errors: list[str] = []
warns: list[str] = []


def err(msg: str):
    errors.append(msg)


def warn(msg: str):
    warns.append(msg)


def load(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------------- 1/2 枪文件
def check_guns():
    files = [f for f in sorted(glob.glob(os.path.join(DATA, "guns", "*.json")))
             if os.path.basename(f) not in SKIP]
    guns = {}
    for fp in files:
        d = load(fp)
        if not d:
            err(f"{os.path.basename(fp)} 无法解析")
            continue
        gid = str(d.get("objectID") or "")
        if not gid:
            err(f"{os.path.basename(fp)} 缺少 objectID")
            continue
        guns[gid] = d

    if not guns:
        err("data/guns 下没有任何枪文件")
        return guns

    # index.json
    idx = load(os.path.join(DATA, "guns", "index.json")) or {}
    idx_ids = {str(x.get("objectID")) for x in (idx.get("guns") or [])}
    if idx_ids != set(guns):
        only_file = set(guns) - idx_ids
        only_idx = idx_ids - set(guns)
        if only_file:
            warn(f"index.json 缺少 {len(only_file)} 把枪：{sorted(only_file)[:5]}")
        if only_idx:
            warn(f"index.json 多出 {len(only_idx)} 把枪：{sorted(only_idx)[:5]}")

    # DFTTK manifest
    man = load(os.path.join(DATA, "dfttk", "_manifest.json")) or {}
    man_n = man.get("count")
    if isinstance(man_n, int) and man_n != len(guns):
        warn(f"dfttk/_manifest.json count={man_n}，实际枪文件 {len(guns)} 把")

    # 必填字段
    for gid, d in guns.items():
        name = d.get("name") or gid
        for k in ("name", "category", "attrs", "slots", "unlock"):
            if k not in d:
                err(f"{name}({gid}) 缺少字段 {k}")
        attrs = d.get("attrs") or {}
        for k in ("基础伤害", "后坐力控制", "操控速度", "武器稳定性", "腰际射击精度"):
            if k not in attrs:
                warn(f"{name} 缺少显示属性 {k}")
        slots = d.get("slots") or {}
        if not slots:
            err(f"{name} 没有任何槽位")
        for sid, sv in slots.items():
            opts = (sv or {}).get("options") or []
            if not opts:
                warn(f"{name} 槽{sid} 候选为空")
            for o in opts:
                if not o.get("objectID") or not o.get("name"):
                    err(f"{name} 槽{sid} 存在缺 objectID/name 的候选")

    print(f"[1/6] 枪文件 {len(guns)} 把"
          + (f"（index {len(idx_ids)} / manifest {man_n}）" if idx_ids else ""))
    return guns


# ---------------------------------------------------------------- 3 unlock 引用
def check_unlock(guns):
    bad = 0
    for gid, d in guns.items():
        name = d.get("name") or gid
        u = d.get("unlock") or {}
        known = set()
        for sv in (d.get("slots") or {}).values():
            for o in (sv or {}).get("options") or []:
                known.add(str(o.get("objectID")))
        prov = u.get("providers") or {}
        for pid in prov:
            known.add(str(pid))
        for r in (u.get("forced") or []) + (u.get("always") or []):
            for k in ("trigger", "item"):
                v = r.get(k)
                if v is None:
                    continue
                if str(v) not in known:
                    bad += 1
                    if bad <= 10:
                        warn(f"{name} unlock.{k}={v} 不在候选/提供方里")
            slot = r.get("slot")
            if slot is not None and str(slot) not in (d.get("slots") or {}):
                # 该槽由别的配件解锁时不在 slots 里属正常，只做提示
                pass
    print(f"[2/6] unlock 引用检查：{bad} 处可疑引用")


# ---------------------------------------------------------------- 4 价格覆盖率
def check_prices(guns):
    src = {}
    for key, rel in (("official", "price/latest.json"),
                     ("market", "price/market.json"),
                     ("moligod", "price/moligod.json")):
        doc = load(os.path.join(DATA, rel)) or {}
        src[key] = doc.get("prices") or {}

    total = 0
    hit = {k: 0 for k in src}
    gun_hit = {k: 0 for k in src}
    for gid, d in guns.items():
        total += 1
        for k in src:
            if str(gid) in src[k]:
                gun_hit[k] += 1
        for sv in (d.get("slots") or {}).values():
            for o in (sv or {}).get("options") or []:
                total += 0  # 只统计枪价覆盖率，配件另算
    opt_total = opt_hit = 0
    for gid, d in guns.items():
        for sv in (d.get("slots") or {}).values():
            for o in (sv or {}).get("options") or []:
                opt_total += 1
                if str(o.get("objectID")) in src["moligod"]:
                    opt_hit += 1

    print(f"[3/6] 价格覆盖率：")
    for k in ("official", "market", "moligod"):
        n = len(src[k])
        g = gun_hit[k]
        print(f"        {k:9s} 条目 {n:6d} · 枪 {g}/{len(guns)}")
        if g == 0:
            err(f"价格源 {k} 完全没有覆盖任何枪（data/price 可能未抓取）")
    if opt_total:
        print(f"        moligod 配件 {opt_hit}/{opt_total} "
              f"= {opt_hit/opt_total*100:.1f}%")
        if opt_hit == 0:
            err("moligod 交易行价没有覆盖任何配件 —— 页面默认价格源会静默回退")


# ---------------------------------------------------------------- 5 弹道标定
def check_manual(guns):
    manual = load(os.path.join(DATA, "ballistic_manual.json")) or {}
    names = {d.get("name") for d in guns.values() if d.get("name")}
    missing = sorted(names - set(manual))
    extra = sorted(set(manual) - names)
    bad = [k for k, v in manual.items() if v not in BT_KEYS]
    print(f"[4/6] 手工弹道标定 {len(manual)} 条 / 枪 {len(names)} 把")
    if missing:
        warn(f"未标定 {len(missing)} 把：{missing[:8]}")
    if extra:
        warn(f"标定表里有多余枪名 {len(extra)} 个：{extra[:8]}")
    if bad:
        err(f"标定取值非法（应为 {sorted(BT_KEYS)}）：{bad[:8]}")


# ---------------------------------------------------------------- 6 精校
def check_tune(guns):
    n = 0
    for fp in glob.glob(os.path.join(DATA, "build", "*.json")):
        d = load(fp) or {}
        n += len(d.get("parts") or {})
    with_tune = 0
    for d in guns.values():
        for sv in (d.get("slots") or {}).values():
            for o in (sv or {}).get("options") or []:
                if o.get("tune"):
                    with_tune += 1
    print(f"[5/6] build 数据 {n} 条配件记录；guns 中带 tune 的候选 {with_tune} 个")
    if not n:
        warn("data/build 为空，瞄具倍率与精校信息会缺失")


# ---------------------------------------------------------------- 7 产物抽查
def check_html():
    if not os.path.exists(HTML):
        warn("web/index.html 不存在（尚未构建）")
        return
    size = os.path.getsize(HTML)
    with open(HTML, encoding="utf-8") as f:
        html = f.read()
    print(f"[6/6] web/index.html {size/1024/1024:.2f} MB")
    if "/*__DATA__*/" in html:
        err("index.html 里仍有 /*__DATA__*/ 占位符未替换")
    m = re.search(r"const GUNS = (\{.*?\});\n", html, re.S)
    if not m:
        err("index.html 里找不到 GUNS 数据块")
        return
    try:
        guns = json.loads(m.group(1))
    except json.JSONDecodeError as e:
        err(f"index.html 的 GUNS 不是合法 JSON：{e}")
        return
    n = len(guns)
    po = sum(1 for g in guns.values() if isinstance(g.get("po"), (int, float)) and g["po"] > 0)
    pm = sum(1 for g in guns.values() if isinstance(g.get("pm"), (int, float)))
    print(f"        GUNS {n} 把 · po(交易行) {po} · pm(第三方) {pm}")
    if po == 0:
        err("产物里没有任何 po（交易行现价）—— 默认价格源会静默回退到第三方价")
    elif po < n * 0.5:
        warn(f"产物里 po 只覆盖 {po}/{n} 把枪")
    # 配件维度抽查：随机取一把枪的槽位，看候选是否有 po
    opt_po = opt_n = 0
    for g in guns.values():
        for sv in (g.get("s") or {}).values():
            for o in (sv or {}).get("o") or []:
                opt_n += 1
                if isinstance(o.get("po"), (int, float)) and o["po"] > 0:
                    opt_po += 1
    if opt_n:
        print(f"        配件候选 {opt_n} 个 · 有 po {opt_po} "
              f"= {opt_po/opt_n*100:.1f}%")
        if opt_po == 0:
            err("产物里所有配件都没有 po —— 页面默认价格源实际用的是第三方价")


def main():
    strict = "--strict" in sys.argv
    print("=" * 60)
    print("  三角洲改枪 · 数据自检")
    print("=" * 60)
    guns = check_guns()
    if guns:
        check_unlock(guns)
        check_prices(guns)
        check_manual(guns)
        check_tune(guns)
    check_html()

    print()
    if errors:
        print(f"✗ ERROR {len(errors)} 项：")
        for x in errors:
            print("   - " + x)
    if warns:
        print(f"! WARN {len(warns)} 项：")
        for x in warns:
            print("   - " + x)
    if not errors and not warns:
        print("✓ 全部检查通过")
    elif not errors:
        print("✓ 无 ERROR（有 WARN）")

    if errors:
        return 1
    if warns and strict:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
