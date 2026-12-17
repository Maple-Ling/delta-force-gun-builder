#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
求解结果基线 dump —— 用于「结果逐字节一致」回归。

从 web/index.html 抽出 JS 求解逻辑，在 Node 里跑 68 把枪 × 多组参数，
把全部方案的 picks/属性/花费 序列化后写入 JSON，供改动前后 diff。

用法
----
  python tools/dump_sols.py                 # 生成 .tmp/base/sols.json
  python tools/dump_sols.py out.json        # 指定输出
  python tools/dump_sols.py --check base.json   # 与基线对比，不一致则退出码 1
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HTML = os.path.join(ROOT, "web", "index.html")

DOM = """
const document={addEventListener(){},querySelectorAll(){return[]},querySelector(){return null},
  createElement(){return{classList:{add(){},remove(){},contains(){return false}},appendChild(){},style:{}}},
  getElementById(){return null}};
"""

PROBE = r'''
/* ★ 参数与 solve() 的 10 参签名严格对应：
     solve(gid, budget, minS, cMin, hMin, goal, wantLaser, topn, scopeCfg, needSil)
   早期这里漏了 hMin，导致 "auto" 被当成腰射目标、true 被当成 goal，
   整个 dump 失去意义（结果是"参数错位"而不是"求解结果"）。 */
const PARAMS = [
  {k:"default",  budget: 200000, minS:  8, cMin: -15, hMin:0, goal:"auto", wantLaser:true },
  {k:"mid",      budget: 100000, minS:  8, cMin: -15, hMin:0, goal:"auto", wantLaser:true },
  {k:"cheap",    budget:  50000, minS:  0, cMin:   0, hMin:0, goal:"r",    wantLaser:false},
  {k:"rich",     budget:2000000, minS:  8, cMin: -15, hMin:0, goal:"auto", wantLaser:true },
  {k:"hip",      budget: 200000, minS:  0, cMin:   0, hMin:100, goal:"auto", wantLaser:true },
  {k:"nosil",    budget: 200000, minS:  0, cMin:   0, hMin:0, goal:"auto", wantLaser:true, cfg:{noSil:true}},
  {k:"nolaser",  budget: 200000, minS:  0, cMin:   0, hMin:0, goal:"auto", wantLaser:false, cfg:{noLaser:true}},
  {k:"noscope",  budget: 200000, minS:  0, cMin:   0, hMin:0, goal:"auto", wantLaser:true, cfg:{noRiser:true}},
];
if(solve.length !== 10) throw new Error("solve() 参数个数变化：" + solve.length + "，请同步更新 dump_sols.py / test_core.py");
const out = {};
for(const gid of Object.keys(GUNS)){
  for(const p of PARAMS){
    const key = p.k;
    let rec;
    try{
      const r = solve(gid, p.budget, p.minS, p.cMin, p.hMin,
                      p.goal, p.wantLaser, 40, p.cfg || {}, false);
      rec = {
        n: r.sols.length,
        sols: r.sols.map(s => ({
          g: +(+s.g).toFixed(6),
          cost: s.cost, s: s.s, c: s.c, r: s.r, h: s.h,
          tune: s.tune, soft: !!s.soft, mk: s.mk,
          fullN: s.fullN, wSum: s.wSum,
          laserOK: !!s.laserOK, laserIdOK: !!s.laserIdOK,
          // picks 按槽号排序，只记 objectID（不记名称，避免改名噪声）
          pk: Object.keys(s.picks).sort((a,b)=>+a-+b)
                .map(k => k + ":" + s.picks[k].i).join(",")
        })),
        diag: r.diag ? (r.diag.items||[]).map(x => x.kind + ":" + x.text).sort() : null
      };
    }catch(e){
      rec = {err: String(e)};
    }
    out[gid + "|" + key] = rec;
  }
}
// 每把枪的弹道目标（确保 resolveGoal 未被破坏）
const goals = {};
for(const gid of Object.keys(GUNS)) goals[gid] = resolveGoal(gid, "auto");
console.log(JSON.stringify({sols: out, goals: goals}));
'''


def build_js() -> str:
    with open(HTML, encoding="utf-8") as f:
        html = f.read()
    js = re.search(r"<script>\n(.*?)\n</script>", html, re.S).group(1)
    return js[: js.rindex("initGuns();")]


def run_dump() -> dict:
    tmp = os.path.join(ROOT, "tools", "_dump.js")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(DOM + build_js() + "\n" + PROBE)
    try:
        r = subprocess.run(["node", "_dump.js"], capture_output=True, text=True,
                           encoding="utf-8", cwd=os.path.join(ROOT, "tools"),
                           timeout=3600)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    if r.returncode:
        print(r.stdout[-3000:])
        print(r.stderr[-5000:])
        raise SystemExit(1)
    return json.loads(r.stdout.strip().splitlines()[-1])


def canon(obj) -> str:
    """规范化序列化：递归按 key 排序，用于稳定哈希"""
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def main():
    args = [a for a in sys.argv[1:]]
    check_mode = "--check" in args
    if check_mode:
        args.remove("--check")

    if check_mode:
        if not args:
            print("用法: python tools/dump_sols.py --check <baseline.json>")
            return 2
        base_path = args[0] if os.path.isabs(args[0]) else os.path.join(ROOT, args[0])
        with open(base_path, encoding="utf-8") as f:
            base = json.load(f)
        cur = run_dump()
        diffs = []
        for k in sorted(set(base["sols"]) | set(cur["sols"])):
            a, b = base["sols"].get(k), cur["sols"].get(k)
            if canon(a) != canon(b):
                diffs.append((k, a, b))
        gdiffs = [k for k in sorted(set(base["goals"]) | set(cur["goals"]))
                  if base["goals"].get(k) != cur["goals"].get(k)]
        total = len(base["sols"])
        print(f"对比基线: {base_path}")
        print(f"  方案记录 {total} 条，不一致 {len(diffs)} 条")
        print(f"  弹道目标 68 把，不一致 {len(gdiffs)} 把")
        for k, a, b in diffs[:12]:
            gid, key = k.split("|", 1)
            na = a["n"] if a and "n" in a else "?"
            nb = b["n"] if b and "n" in b else "?"
            print(f"    ✗ {k}  解数 {na} → {nb}")
            if a and b and a.get("sols") and b.get("sols"):
                for i in range(min(len(a["sols"]), len(b["sols"]))):
                    if canon(a["sols"][i]) != canon(b["sols"][i]):
                        print(f"        首个差异 @{i}")
                        print(f"          基线 {canon(a['sols'][i])[:170]}")
                        print(f"          当前 {canon(b['sols'][i])[:170]}")
                        break
        for k in gdiffs[:8]:
            print(f"    ✗ 目标 {k}: {base['goals'].get(k)} → {cur['goals'].get(k)}")
        if diffs or gdiffs:
            print("\n结果：不一致 ✗")
            return 1
        print("\n结果：完全一致 ✓")
        return 0

    out_path = args[0] if args else ".tmp/base/sols.json"
    if not os.path.isabs(out_path):
        out_path = os.path.join(ROOT, out_path)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    data = run_dump()
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    h = hashlib.sha256(canon(data).encode("utf-8")).hexdigest()
    n_sols = sum(v.get("n", 0) for v in data["sols"].values())
    print(f"已写入 {out_path}")
    print(f"  记录 {len(data['sols'])} 条 / 方案 {n_sols} 个 / sha256 {h[:16]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
