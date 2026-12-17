#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""版本属性改动记录（按赛季归组 + 赛季内合并）。

机制：每次更新后给 data/guns/*.json 拍一份「属性快照」，存到
  data/changelog/snapshots/<赛季>__<时间戳>__<版本>.json
再对比相邻快照，按赛季归组生成：
  data/changelog/changelog.json

赛季档案在 data/changelog/seasons.json：
  current      当前赛季代号（如 "S12"）
  seasons.{id} {name, start, end, note}

展示规则（前端 renderChangelog）：
  · 同一赛季内多次更新 → 合并为 1 个赛季条目，展开后列出每次更新
  · 跨赛季 → 各自独立，新赛季对比上一赛季最后一个快照
  · 赛季名可随时改（改 seasons.json 的 name），历史一起变

排序口径（重要）：
  快照文件名含 ISO 时间戳（YYYY-MM-DDTHHMMSS），按**时间**排序。
  早期只靠 <日期>__<dataVersion哈希> 排序，而哈希是随机的 ——
  同一天多个版本时 diff 方向可能反（把「新→旧」记成「旧→新」）。

记录范围：
  枪械  —— attrs 的 12 个显示属性
  配件  —— 效果值（后坐力/操控/稳定/腰射/射程%/弹匣）+ moligod 修正明细

用法：
  python tools/build_changelog.py            # 拍快照 + 重建差异
  python tools/build_changelog.py --dry      # 只报告，不写文件
  python tools/build_changelog.py --seed-official
                                             # 用官方原始数据补一份基线快照
                                             # （仅在首次启用时用一次）
"""
from __future__ import annotations

import glob
import json
import os
import sys
import time
import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
CDIR = os.path.join(DATA, "changelog")
SDIR = os.path.join(CDIR, "snapshots")

KEEP_DAYS = 120          # 快照保留天数
SEASONS_FILE = "changelog/seasons.json"
GUN_ATTRS = ["基础伤害", "优势射程", "后坐力控制", "操控速度", "武器稳定性",
             "腰际射击精度", "护甲伤害", "射速", "弹匣容量", "枪口初速"]
PART_EFF = {"recoil": "后坐力控制", "control": "操控速度", "stable": "武器稳定性",
            "hip": "腰际射击精度", "rangePct": "有效射程%", "mag": "弹匣容量"}


def load(p, default=None):
    if not os.path.exists(p):
        return default
    with open(p, encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------------- 赛季
def load_notes() -> dict:
    """赛季公告记录（data/changelog/season_notes.json）。

    这些是「官方公告已明确、但数据源可能滞后」的内容，由人工维护。
    build_changelog 会把它们并入对应赛季的改动列表，并标注来源为公告。
    """
    return load(os.path.join(DATA, "changelog", "season_notes.json")) or {}


def load_seasons() -> dict:
    """读取赛季档案；缺失时返回一个「未分赛季」的兜底结构。"""
    d = load(os.path.join(DATA, SEASONS_FILE))
    if not d or not isinstance(d.get("seasons"), dict):
        return {"current": "unknown",
                "seasons": {"unknown": {"name": "未分赛季", "start": None, "end": None}}}
    if not d.get("current") or d["current"] not in d["seasons"]:
        # current 指向不存在的赛季 → 取 start 最晚的那个
        latest = max(d["seasons"].items(),
                     key=lambda kv: (kv[1].get("start") or ""))
        d["current"] = latest[0]
    return d


def season_of_date(date_str: str, seasons: dict) -> str:
    """按日期归入赛季：start <= date <= end（end 为 None 表示开区间）。"""
    if not date_str:
        return seasons.get("current") or "unknown"
    best = None
    for sid, meta in (seasons.get("seasons") or {}).items():
        st, en = meta.get("start"), meta.get("end")
        if st and date_str < st:
            continue
        if en and date_str > en:
            continue
        # 命中区间：取 start 最晚的（避免区间重叠时归错）
        if best is None or (st or "") > (best[1].get("start") or ""):
            best = (sid, meta)
    if best:
        return best[0]
    # 落在所有区间之外 → 归到 current（并提示）
    return seasons.get("current") or "unknown"


def check_season_boundary(src_date: str, seasons: dict) -> None:
    """构建时提醒：源数据日期是否已越过当前赛季 end（不自动切换）。"""
    cur = seasons.get("current")
    meta = (seasons.get("seasons") or {}).get(cur) or {}
    en = meta.get("end")
    if en and src_date > en:
        print(f"    ! 注意：源数据日期 {src_date} 已超过当前赛季 "
              f"{cur}（{meta.get('name')}）的结束日 {en}。")
        print(f"      如需开新赛季，请编辑 data/changelog/seasons.json："
              f"新增赛季条目并把 current 改过去。")


def save(p, obj):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))


# ---------------------------------------------------------------- 快照
def snapshot_from_guns():
    """从 data/guns/*.json 生成当前快照。"""
    guns, parts = {}, {}
    for fp in sorted(glob.glob(os.path.join(DATA, "guns", "*.json"))):
        base = os.path.basename(fp)
        if base in ("index.json", "deep_base.json", "ballistics_index.json"):
            continue
        with open(fp, encoding="utf-8") as f:
            d = json.load(f)
        gid = str(d["objectID"])
        a = d.get("attrs") or {}
        guns[gid] = {
            "n": d.get("name"),
            "a": {k: a[k] for k in GUN_ATTRS if k in a},
        }
        for sl in (d.get("slots") or {}).values():
            for o in sl.get("options") or []:
                oid = str(o["objectID"])
                eff = {PART_EFF[k]: o[k] for k in PART_EFF if o.get(k) is not None}
                mods = {}
                for m in (o.get("modsMo") or []):
                    key = m.get("attr") or m.get("name")
                    if key:
                        # 用 delta 与 type 组成可比较字符串；delta 为 None 时用 value
                        v = m.get("delta")
                        mods[str(key)] = (f"{m.get('type')} {v}"
                                          if v is not None else str(m.get("value")))
                if not eff and not mods:
                    continue
                # 同一配件会出现在多把枪里（正常情况属性完全一致）。
                # 这里按字段「首次出现优先」，避免后面的枪覆盖前面；
                # 若出现不一致，记到 _conflict 里供排查（不静默择一）。
                cur = parts.setdefault(oid, {"n": o.get("name"), "e": {}, "m": {}})
                cur["n"] = cur.get("n") or o.get("name")
                for k, v in eff.items():
                    if k not in cur["e"]:
                        cur["e"][k] = v
                    elif cur["e"][k] != v:
                        cur.setdefault("_conflict", {})[k] = [cur["e"][k], v]
                for k, v in mods.items():
                    if k not in cur["m"]:
                        cur["m"][k] = v
    return {"guns": guns, "parts": parts}


def snapshot_from_official():
    """从官方原始数据（catalog）生成基线快照，用于首次启用时对比。"""
    cat = load(os.path.join(DATA, "catalog", "guns.json")) or []
    acc = load(os.path.join(DATA, "catalog", "accessories.json")) or []
    guns = {}
    for g in cat:
        a = g.get("attrs") or {}
        guns[str(g["objectID"])] = {
            "n": g.get("name"),
            "a": {k: a[k] for k in GUN_ATTRS if k in a},
        }
    parts = {}
    for o in acc:
        eff = o.get("effects") or {}
        parts[str(o["objectID"])] = {
            "n": o.get("name"),
            "e": {PART_EFF[k]: eff[k] for k in PART_EFF if eff.get(k)},
            "m": {},
        }
    return {"guns": guns, "parts": parts}


# ---------------------------------------------------------------- 差异
def diff_snapshots(old, new):
    """对比两份快照，返回改动列表。"""
    og, ng = old.get("guns") or {}, new.get("guns") or {}
    op, np_ = old.get("parts") or {}, new.get("parts") or {}

    gun_changes = []
    for gid, ngv in ng.items():
        ov = og.get(gid)
        if not ov:
            continue
        oa, na = ov.get("a") or {}, ngv.get("a") or {}
        for k, nv in na.items():
            ovv = oa.get(k)
            if ovv is None or ovv == nv:
                continue
            gun_changes.append({
                "id": gid, "name": ngv.get("n"), "field": k,
                "old": ovv, "new": nv,
                "delta": (nv - ovv) if isinstance(nv, (int, float))
                         and isinstance(ovv, (int, float)) else None,
            })

    part_changes = []
    for oid, npv in np_.items():
        ov = op.get(oid)
        if not ov:
            continue
        # 效果值
        oe, ne = ov.get("e") or {}, npv.get("e") or {}
        for k, nv in ne.items():
            ovv = oe.get(k)
            if ovv is None or ovv == nv:
                continue
            part_changes.append({
                "id": oid, "name": npv.get("n"), "field": k,
                "old": ovv, "new": nv,
                "delta": (nv - ovv) if isinstance(nv, (int, float))
                         and isinstance(ovv, (int, float)) else None,
            })
        # moligod 修正明细
        om, nm = ov.get("m") or {}, npv.get("m") or {}
        for k, nv in nm.items():
            ovv = om.get(k)
            if ovv is None or ovv == nv:
                continue
            part_changes.append({
                "id": oid, "name": npv.get("n"), "field": k,
                "old": ovv, "new": nv, "delta": None,
            })

    # ★ 新增 / 删除（赛季内容，如新枪、新配件）
    added_guns = [{"id": g, "name": v.get("n")} for g, v in ng.items() if g not in og]
    added_parts = [{"id": o, "name": v.get("n")} for o, v in np_.items() if o not in op]
    removed_guns = [{"id": g, "name": v.get("n")} for g, v in og.items() if g not in ng]
    removed_parts = [{"id": o, "name": v.get("n")} for o, v in op.items() if o not in np_]

    return {
        "guns": gun_changes,
        "parts": part_changes,
        "addedGuns": added_guns,
        "addedParts": added_parts,
        "removedGuns": removed_guns,
        "removedParts": removed_parts,
    }


# ---------------------------------------------------------------- 源数据时间
def source_date():
    """取「源数据生成时间」，而不是本地跑脚本的时间。

    优先级：
      1. data/moligod/guns.json 的 generatedAt（属性数据生成于 moligod 服务端）
      2. data/price/moligod.json 的 generatedAt（价格快照）
      3. data/price/latest.json 的 date（官方接口抓取日）
      4. 本地当前时间（兼底）

    ★ 时区：moligod 返回的是 UTC（如 2026-11-04T22:42:59+00:00），
      换算成北京时间（UTC+8）已是 11-05。游戏数据按北京时间，
      所以统一转成 UTC+8 后再取日期，避免差一天。

    这样「今天改的数据、过几天才更新」时，面板上显示的是
    源数据真实生成的那一天，而不是你动手更新的那天。
    """
    CN = datetime.timezone(datetime.timedelta(hours=8))

    def norm(s):
        if not s:
            return None
        s = str(s).strip()
        # 完整 ISO 时间戳 -> 转北京时间取日期
        try:
            dt = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=CN)
            return dt.astimezone(CN).strftime("%Y-%m-%d")
        except (ValueError, TypeError):
            pass
        # 纯日期 YYYY-MM-DD 直接返回
        if len(s) >= 10 and s[4] == "-" and s[7] == "-":
            return s[:10]
        return None

    for rel, keys in (("moligod/guns.json", ("generatedAt",)),
                      ("price/moligod.json", ("generatedAt",)),
                      ("price/latest.json", ("date", "_updated"))):
        d = load(os.path.join(DATA, rel))
        if not d:
            continue
        for k in keys:
            v = norm(d.get(k))
            if v:
                return v, rel
    return time.strftime("%Y-%m-%d"), "local"


# ---------------------------------------------------------------- main

def first_prev_stem(first_change, snaps):
    """取赛季内第一次更新的「前一份快照」stem，用于算赛季累计起点。"""
    for i, s2 in enumerate(snaps):
        if s2["stamp"] == first_change["prevStamp"]:
            return s2["stem"]
    return snaps[0]["stem"]


def main():
    dry = "--dry" in sys.argv
    seed = "--seed-official" in sys.argv
    # ★ 用源数据日期，不用本地日期
    src_date, src_from = source_date()
    local_date = time.strftime("%Y-%m-%d")
    today = src_date

    os.makedirs(SDIR, exist_ok=True)

    if seed:
        # 官方基线：用官方数据日期命名，避免与今天的快照混淆
        price_doc = load(os.path.join(DATA, "price", "latest.json")) or {}
        seed_date = (price_doc.get("date") or "2026-01-01").strip()
        snap = snapshot_from_official()
        snap["_note"] = "官方原始数据基线（catalog），用于对比 moligod 数据源"
        snap["_date"] = seed_date
        if not dry:
            save(os.path.join(SDIR, f"{seed_date}.json"), snap)
        print(f"已写入官方基线快照 {seed_date}.json "
              f"（枪 {len(snap['guns'])} / 配件 {len(snap['parts'])}）")

    # 1. 当前快照
    seasons = load_seasons()
    notes = load_notes()
    check_season_boundary(src_date, seasons)
    cur = snapshot_from_guns()
    mo = load(os.path.join(DATA, "moligod", "guns.json")) or {}
    dv = mo.get("dataVersion") or ""
    season_id = season_of_date(src_date, seasons)
    sname = (seasons.get("seasons", {}).get(season_id) or {}).get("name") or season_id
    cur["_date"] = today
    cur["_localDate"] = local_date
    cur["_dataVersion"] = dv
    cur["_season"] = season_id
    cur["_seasonName"] = sname
    # ★ 快照文件名：<赛季>__<ISO时间戳>__<版本>.json
    #   时间戳保证「按文件名排序 == 按时间排序」，不再依赖 dataVersion 哈希的字典序。
    #   同一份源数据重复跑时，若内容与最新快照相同则不新增文件。
    stamp = datetime.datetime.now().strftime("%Y-%m-%dT%H%M%S")
    tag = (dv[:8] if dv else "local")
    snap_name = f"{season_id}__{stamp}__{tag}.json"

    # 内容去重：与「最新一份」快照完全一致则不落新文件
    prev_files = sorted(glob.glob(os.path.join(SDIR, "*.json")))
    newest_same = False
    if prev_files:
        last = load(prev_files[-1]) or {}
        if (last.get("guns") == cur.get("guns")) and (last.get("parts") == cur.get("parts")):
            newest_same = True
    if not dry and not newest_same:
        save(os.path.join(SDIR, snap_name), cur)
    print(f"当前快照 {snap_name}：枪 {len(cur['guns'])} 把 / 配件 {len(cur['parts'])} 个"
          + ("（内容与上一份相同，未新增文件）" if newest_same else ""))
    print(f"    赛季 {season_id}（{sname}）　源数据日期 {src_date}（来自 {src_from}）"
          + (f"，本地执行于 {local_date}" if local_date != src_date else ""))

    # 2. 读取所有快照，按「时间戳」排序（文件名即时间序）
    snaps = []
    for fp in glob.glob(os.path.join(SDIR, "*.json")):
        stem = os.path.basename(fp)[:-5]
        parts = stem.split("__")
        d = load(fp)
        if not d:
            continue
        # 新命名：<赛季>__<ISO时间戳>__<版本>
        # 旧命名：<日期> 或 <日期>__<版本>  → 兼容，按 _date 归赛季
        if len(parts) >= 2 and "T" in parts[1]:
            sid, stamp = parts[0], parts[1]
        else:
            sid = season_of_date(d.get("_date") or parts[0], seasons)
            stamp = (d.get("_date") or parts[0]) + "T000000"
        snaps.append({"season": sid, "stamp": stamp, "stem": stem, "d": d})
    snaps.sort(key=lambda x: (x["stamp"], x["stem"]))

    # 3. 逐次 diff（相邻快照），得到「单次更新」列表
    changes = []
    for i in range(1, len(snaps)):
        prev, curv = snaps[i - 1], snaps[i]
        d = diff_snapshots(prev["d"], curv["d"])
        gc, pc = d["guns"], d["parts"]
        na = len(d["addedGuns"]) + len(d["addedParts"])
        if not gc and not pc and not na:
            continue
        changes.append({
            "season": curv["season"],
            "stamp": curv["stamp"],
            "date": curv["d"].get("_date") or curv["stamp"][:10],
            "prevStamp": prev["stamp"],
            "prevDate": prev["d"].get("_date") or prev["stamp"][:10],
            "dataVersion": curv["d"].get("_dataVersion"),
            "localDate": curv["d"].get("_localDate"),
            "guns": gc,
            "parts": pc,
            "addedGuns": d["addedGuns"],
            "addedParts": d["addedParts"],
            "removedGuns": d["removedGuns"],
            "removedParts": d["removedParts"],
            "count": len(gc) + len(pc) + na,
        })

    # 4. 按赛季归组：赛季内合并为 1 条，并计算「赛季累计变化」
    by_season = {}
    for ch in changes:
        by_season.setdefault(ch["season"], []).append(ch)

    season_entries = []
    for sid, items in by_season.items():
        meta = (seasons.get("seasons") or {}).get(sid) or {}
        items.sort(key=lambda x: x["stamp"])
        first, last = items[0], items[-1]
        # 赛季累计：**限定在本赛季内**，从「本赛季第一个快照」→「本赛季最后一个快照」
        #   ★ 早期实现用了「第一次更新的前一份快照」当起点，若前一份属于上一赛季，
        #     累计就会跨赛季（S12 显示 2026-10-18→11-05，把 S11 的变化也算进来）。
        season_snaps = [s2 for s2 in snaps if s2["season"] == sid]
        cum_g, cum_p = [], []
        if len(season_snaps) >= 2:
            cd = diff_snapshots(season_snaps[0]["d"], season_snaps[-1]["d"])
            cum_g, cum_p = cd["guns"], cd["parts"]
        elif season_snaps:
            # 本赛季只有 1 份快照：累计 = 相对上一份（跨赛季基线）的变化，
            # 但只用于展示「本季首次更新相对上季末的变化」
            idx = next(i for i, s2 in enumerate(snaps) if s2["stem"] == season_snaps[0]["stem"])
            if idx > 0:
                cd = diff_snapshots(snaps[idx - 1]["d"], season_snaps[0]["d"])
                cum_g, cum_p = cd["guns"], cd["parts"]
        # ---- 合并人工维护的赛季公告记录 ----
        note = notes.get(sid) or {}
        note_changes = note.get("changes") or []
        note_guns = [{"id": "", "name": c["name"], "field": c["field"],
                      "old": c["old"], "new": c["new"], "delta": None,
                      "fromNote": True, "note": c.get("note")}
                     for c in note_changes if c.get("kind") == "gun"]
        note_parts = [{"id": "", "name": c["name"], "field": c["field"],
                       "old": c["old"], "new": c["new"], "delta": None,
                       "fromNote": True, "note": c.get("note")}
                      for c in note_changes if c.get("kind") == "part"]
        # 公告里的新增（去重：快照 diff 可能已包含）
        have_add_g = {x["name"] for x in cd["addedGuns"]} if season_snaps else set()
        have_add_p = {x["name"] for x in cd["addedParts"]} if season_snaps else set()
        for n2 in (note.get("newGuns") or []):
            if n2 not in have_add_g:
                cd.setdefault("addedGuns", []).append({"id": "", "name": n2})
        for n2 in (note.get("newParts") or []):
            if n2 not in have_add_p:
                cd.setdefault("addedParts", []).append({"id": "", "name": n2})

        season_entries.append({
            "season": sid,
            "name": (note.get("name") or meta.get("name") or sid),
            "noteSource": note.get("source") or "",
            "mode": note.get("mode") or "",
            "excluded": note.get("excluded") or [],
            "note": meta.get("note") or "",
            "start": meta.get("start"),
            "end": meta.get("end"),
            "firstDate": (season_snaps[0]["d"].get("_date") or season_snaps[0]["stamp"][:10]) if season_snaps else first["prevDate"],
            "lastDate": (season_snaps[-1]["d"].get("_date") or season_snaps[-1]["stamp"][:10]) if season_snaps else last["date"],
            "updates": len(items),
            "count": (len(cum_g) + len(cum_p) + len(note_guns) + len(note_parts)
                      + len(cd["addedGuns"]) + len(cd["addedParts"])),
            "guns": cum_g + note_guns,
            "parts": cum_p + note_parts,
            "addedGuns": cd["addedGuns"] if season_snaps else [],
            "addedParts": cd["addedParts"] if season_snaps else [],
            "removedGuns": cd["removedGuns"] if season_snaps else [],
            "removedParts": cd["removedParts"] if season_snaps else [],
            "items": items,
        })

    # ★ 公告有内容但快照 diff 为空时，也要为这些赛季生成条目
    have = {e["season"] for e in season_entries}
    for sid, note in notes.items():
        if sid.startswith("_") or sid in have:
            continue
        if not (note.get("changes") or note.get("newGuns") or note.get("newParts")):
            continue
        meta = (seasons.get("seasons") or {}).get(sid) or {}
        ng = [{"id": "", "name": c["name"], "field": c["field"],
               "old": c["old"], "new": c["new"], "delta": None,
               "fromNote": True, "note": c.get("note")}
              for c in (note.get("changes") or []) if c.get("kind") == "gun"]
        np_ = [{"id": "", "name": c["name"], "field": c["field"],
                "old": c["old"], "new": c["new"], "delta": None,
                "fromNote": True, "note": c.get("note")}
               for c in (note.get("changes") or []) if c.get("kind") == "part"]
        ag = [{"id": "", "name": x} for x in (note.get("newGuns") or [])]
        ap = [{"id": "", "name": x} for x in (note.get("newParts") or [])]
        season_entries.append({
            "season": sid,
            "name": note.get("name") or meta.get("name") or sid,
            "noteSource": note.get("source") or "",
            "mode": note.get("mode") or "",
            "excluded": note.get("excluded") or [],
            "note": meta.get("note") or "",
            "start": meta.get("start"),
            "end": meta.get("end"),
            "firstDate": note.get("date"),
            "lastDate": note.get("date"),
            "updates": 0,
            "count": len(ng) + len(np_) + len(ag) + len(ap),
            "guns": ng, "parts": np_,
            "addedGuns": ag, "addedParts": ap,
            "removedGuns": [], "removedParts": [],
            "items": [],
        })

    # 按赛季开始日倒序（最新赛季在最上）
    season_entries.sort(key=lambda e: (e.get("start") or "", e["season"]), reverse=True)

    total = sum(e["count"] for e in season_entries)
    out = {
        "_note": "属性改动记录，按赛季归组；赛季内多次更新合并展示，展开可见每次更新。",
        "updated": time.strftime("%Y-%m-%d %H:%M:%S"),
        "currentSeason": seasons.get("current"),
        "sourceDate": src_date,
        "sourceFrom": src_from,
        "localDate": local_date,
        "totalCount": total,
        "seasons": season_entries,
    }
    if not dry:
        save(os.path.join(CDIR, "changelog.json"), out)

    print(f"改动记录 {len(season_entries)} 个赛季：")
    for e in season_entries:
        print(f"  [{e['season']}] {e['name']}：{e['updates']} 次更新 / 累计 {e['count']} 项"
              f"（{e['firstDate']} → {e['lastDate']}）")

    # 5. 清理过期快照（保留最近 KEEP_DAYS 份，按时间序）
    if not dry and len(snaps) > KEEP_DAYS:
        for s2 in snaps[:-KEEP_DAYS]:
            try:
                os.remove(os.path.join(SDIR, f"{s2['stem']}.json"))
            except OSError:
                pass
        print(f"  已清理超过 {KEEP_DAYS} 份的旧快照")

    if dry:
        print("\n--dry：未写入")
    return 0


if __name__ == "__main__":
    sys.exit(main())
