#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
回归测试（从 web/index.html 抽取 JS 逻辑，在 Node 里跑全枪）：

  A 基础配件齐备性 —— 按「该方案实际选用的枪管所开放的槽位」判定
  B 无越权装配     —— 方案里每个配件都必须真的被解锁
  C AUG 枪管枪口   —— 一体消音枪管不得再装枪口
  D 枪托组唯一     —— 枪托/枪托垫/托腮板 同组最多 1 件

用法：
  python tools/build_html.py && python tools/test_core.py
"""
from __future__ import annotations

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
const out = {missing:[], illegal:[], aug:[], stool:[], sig:null};
/* ★ 签名自检：solve() 参数一旦再加/减，这里会直接报错而不是静默算错 */
if(solve.length !== 10) throw new Error("solve() 参数个数变化：" + solve.length + "，请同步更新 test_core.py / dump_sols.py");
for(const gid of Object.keys(GUNS)){
  const g = GUNS[gid];
  /* ★ 参数必须与 solve() 的 10 参签名严格对应：
       solve(gid, budget, minS, cMin, hMin, goal, wantLaser, topn, scopeCfg, needSil)
     早期这里漏了 hMin，导致 "r" 被当成腰射目标、true 被当成 goal，
     四项检查全部失去意义（腰射启用 + 目标非法）。 */
  const r = solve(gid, 200000, 8, -15, 0, "auto", true, 1, {}, false);
  if(!r.sols.length) continue;
  const s = r.sols[0], picks = s.picks;
  const barrel = picks["2"];
  const bId = (barrel && barrel.i !== null && barrel.i !== undefined) ? barrel.i : null;
  const so = expand(gid, bId ? {2:bId} : {});
  // A. 基础配件齐备（只要求「该枪管开放了的槽位」）
  //    ★ 软约束解（s.soft，预算买不起基础件时的降级方案）允许缺件，
  //      不纳入本项检查 —— 否则会把「预算不够」误报成「数据缺陷」。
  if(!s.soft){
    const reqs = coreReqs(so);
    const mis = [];
    for(const rq of reqs){
      if(!rq.slots.some(x => picks[x] !== undefined))
        mis.push(rq.name+"("+rq.slots.join("/")+")");
    }
    if(mis.length) out.missing.push(g.n+" 缺 "+mis.join(","));
  }
  // B. 无越权装配（用 picks 重算闭包，逐槽校验）
  //    ★ 原厂枪管（i=null）不能写进 seed：String(null)="null" 会污染占用表
  const seed = {};
  for(const k in picks){
    const i = picks[k].i;
    if(i !== null && i !== undefined) seed[k] = i;
  }
  const so2 = expand(gid, seed);
  for(const sid in picks){
    if(sid === "2") continue;
    if(!so2[sid])
      out.illegal.push(g.n+" 槽"+sid+"("+(g.s[sid]?g.s[sid].n:"?")+") "+picks[sid].n);
  }
  // D. 枪托组最多 1 件
  const ts = ["3","67","28","29"].filter(x => picks[x]);
  if(ts.length > 1)
    out.stool.push(g.n+" 装了 "+ts.map(x=>x+"("+picks[x].n+")").join(" + "));
}
// C. AUG 各枪管的枪口槽
{
  const gid = Object.keys(GUNS).find(k=>GUNS[k].n.indexOf("AUG")===0);
  const g = GUNS[gid];
  for(const b of g.s["2"].o){
    const so = expand(gid, {2:b.i});
    out.aug.push(b.n+"  枪口="+(so["6"]?"有":"无"));
  }
}
console.log(JSON.stringify(out));
'''


def main():
    with open(HTML, encoding="utf-8") as f:
        html = f.read()
    js = re.search(r"<script>\n(.*?)\n</script>", html, re.S).group(1)
    js = js[: js.rindex("initGuns();")]
    tmp = os.path.join(ROOT, "tools", "_t.js")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(DOM + js + "\n" + PROBE)
    try:
        r = subprocess.run(["node", "_t.js"], capture_output=True, text=True,
                           encoding="utf-8", cwd=os.path.join(ROOT, "tools"),
                           timeout=900)
    finally:
        os.remove(tmp)
    if r.returncode:
        print(r.stdout[-2000:])
        print(r.stderr[-4000:])
        return 1

    out = json.loads(r.stdout.strip().splitlines()[-1])
    print("C. AUG 各枪管枪口槽：")
    for x in out["aug"]:
        print("     " + x)
    print()
    print(f"A. 基础配件缺失：{len(out['missing'])} 把")
    for x in out["missing"]:
        print("     " + x)
    print()
    print(f"B. 越权装配：{len(out['illegal'])} 处")
    for x in out["illegal"]:
        print("     " + x)
    print()
    print(f"D. 枪托组重复装配：{len(out['stool'])} 把")
    for x in out["stool"]:
        print("     " + x)
    return 0


if __name__ == "__main__":
    sys.exit(main())
