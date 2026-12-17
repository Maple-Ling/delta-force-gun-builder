#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""【一次性】按新规则改造 build_html.py：

  1. 评分只看后坐力：删掉显示属性加权（操控/稳定退化为约束）
  2. 等级分只留 伤害/射速/初速，且不再乘动态系数
  3. 弹道倾向支持 5 种：v / h / mv(优先垂直) / mh(优先水平) / f(固定)
     混合时优先方向 ×1.0、次方向 ×0.5（预算不够时先装优先方向）
  4. 同分排序：后坐力分 → 显示后坐力 → 可精校 → 价格
  5. 支持手工标定表 data/ballistic_manual.json（优先于数据推算）

用法： python tools/_apply_rules.py   （执行完可删）
"""
from __future__ import annotations

import io
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
P = os.path.join(ROOT, "tools", "build_html.py")
MANUAL = os.path.join(ROOT, "data", "ballistic_manual.json")


def main():
    s = io.open(P, encoding="utf-8").read()      # 统一换行为 \n
    NL = chr(10)
    done = []

    def rep(old, new, cnt=1, tag=""):
        nonlocal s
        assert s.count(old) == cnt, "匹配 %d(期望%d): %s" % (s.count(old), cnt, old[:70])
        s = s.replace(old, new, cnt)
        if tag:
            done.append(tag)

    # ---------- 1) 等级分：只留 伤害/射速/初速 ----------
    rep("const GRADE_W = { 1: 8.0, 2: 6.0, 3: 1.5, 4: 0.6, 5: 0.3, 6: 0.3 };",
        "const GRADE_W = { 1: 8.0, 2: 6.0, 3: 1.5 };" + NL
        + "/* 只保留 1 伤害 / 2 射速 / 3 初速（用户定）；弹夹、机动、抖动不再参与评分。*/",
        1, "等级分只留 1/2/3")

    # ---------- 2) specScore 不再乘动态系数 ----------
    rep("  return sc * GRADE_SCALE;",
        "  return sc;   // 固定量级：等级分排在后坐力分之后",
        1, "specScore 去掉动态系数")

    # ---------- 3) 删掉显示属性加权（netAttrs） ----------
    rep('''/* 显示属性「综合抵消」系数（用户要求）：
   配件价值 = 四项显示属性的净值，而不是只看目标项。
   GOAL_W 目标项加权，OTHER_W 其余三项。
   例：枪口 后坐+8 操控-5 稳定-2
       旧：base = 8                 （只看后坐，白送 -5 操控 / -2 稳定）
       新：base = 8*1.5 - 5 - 2 = 5 （低于「后坐+4 无代价」的 6）*/
const GOAL_W = 1.5, OTHER_W = 1.0;
const ATTR_KEYS = ["r","s","c"];   // 腰射精度不计入净值（一般枪用不上，不算增益）

/* 显示属性「综合抵消」净值：目标项加权 GOAL_W，其余三项 OTHER_W，正负都算。
   ★ 所有目标都必须计入，包括 auto 解析出来的 rv / rh / rvrh（底层方向），
     否则 auto 方案里仍会出现「后坐+8 操控-5 稳定-2」被当成 8 分的情况。
     目标不是显示属性时（rv/rh/rvrh），四项一律按 OTHER_W 计，即纯净值。 */
function netAttrs(o, goal){
  let v = (ATTR_KEYS.indexOf(goal) >= 0) ? gv(o, goal) * GOAL_W : 0;
  for(const a of ATTR_KEYS){
    if(a === goal) continue;
    v += gv(o, a) * OTHER_W;
  }
  return v;
}
''',
'''/* 【新规则】配件评分只看「后坐力」：
     操控 / 稳定 不再参与评分，只作为网页设定的硬约束（稳定≥minS、操控≥cMin）
     腰射同样不计分。
   混合弹道（mv/mh）的优先方向由全局 CUR_HPRI 决定（见 resolveGoal）。*/
let CUR_HPRI = null;      // "h" = 混合优先水平；"v" = 混合优先垂直；null = 无优先
''',
        1, "删除显示属性加权")

    # ---------- 4) goalMain：只看后坐力 + 优先方向 ----------
    rep('''  if(goal === "rvrh"){
    // 混合目标：垂直 + 水平 1:1（此处必须用 goalMain，不可用 goalVal，
    // 否则信号分会随递归被重复累加）
    return (goalMain(o, "rv") + goalMain(o, "rh")) / 2;
  }''',
'''  if(goal === "rvrh"){
    // 混合目标：优先方向 ×1.0、次方向 ×0.5
    // 预算只够装一件时，优先方向的配件得分更高 → 先装它；预算够则两个都装
    const a = goalMain(o, "rv"), b = goalMain(o, "rh");
    if(CUR_HPRI === "h") return (a * 0.5 + b * 1.0) / 1.5;
    if(CUR_HPRI === "v") return (a * 1.0 + b * 0.5) / 1.5;
    return (a + b) / 2;
  }''',
        1, "rvrh 加优先方向")

    rep('''    /* ★ 综合抵消：四项显示属性的净值一起算（正负都算），目标项略加权。
       避免「后坐+8 操控-5 稳定-2」被当成 8 分（实际净值只有 1）。*/
    let base = netAttrs(o, goal);''',
'''    /* 【新规则】只看目标对应的显示属性（如固定弹道看「后坐力控制」r）。
       操控/稳定不参与评分，因此这里不再做「综合抵消」。*/
    let base = gv(o, goal);''',
        1, "显示属性目标只看单项")

    rep("  if(!grp) return netAttrs(o, goal);",
        "  if(!grp) return gv(o, goal);", 1, "无组时只看显示属性")

    rep('''  const v = semVal(o, grp.names);
  // ★ auto（rv/rh/rvrh）也计入显示属性净值，否则「后坐+8 操控-5 稳定-2」在自动方案里仍是 8 分
  return (v === null ? 0 : v) + netAttrs(o, goal);''',
'''  const v = semVal(o, grp.names);
  // 【新规则】只取该方向的底层改善，不再叠加显示属性净值
  return (v === null ? 0 : v);''',
        1, "底层目标不再叠加显示属性")

    # ---------- 5) solCmp 排序 ----------
    rep('''  // 1. 目标值降序
  if(b.g !== a.g) return b.g - a.g;
  // 2. 可精校项降序（可精校配件越多，后期可调余地越大）
  if(b.tune !== a.tune) return b.tune - a.tune;
  // 3. 其余属性：稳定 → 操控 → 腰射
  if(b.s !== a.s) return b.s - a.s;
  if(b.c !== a.c) return b.c - a.c;
  if((b.h||0) !== (a.h||0)) return (b.h||0) - (a.h||0);
  // 4. 花费升序
  return a.cost - b.cost;''',
'''  // 1. 后坐力分降序（后坐力改善 + 伤害/射速/初速等级分）
  if(b.g !== a.g) return b.g - a.g;
  // 2. 显示属性「后坐力」降序（后坐力相同时，看配件本身的后坐力面板值）
  if((b.r||0) !== (a.r||0)) return (b.r||0) - (a.r||0);
  // 3. 可精校项降序
  if(b.tune !== a.tune) return b.tune - a.tune;
  // 4. 花费升序（同分时选便宜的 —— 固定弹道因此不会去挑贵的专项配件）
  return a.cost - b.cost;''',
        1, "solCmp 排序改")

    # ---------- 6) 弹道倾向：5 种 + 手工表 ----------
    rep("function ballisticType(bal, cat){",
        '''const BT_TAGS = {
  v:  { k:"v",  label:"垂直",              desc:"垂直上抬显著，优先压垂直" },
  h:  { k:"h",  label:"水平",              desc:"水平偏移显著，优先压水平" },
  mv: { k:"mv", label:"混合 · 优先垂直",    desc:"垂直与水平都要；预算有限时先装垂直配件" },
  mh: { k:"mh", label:"混合 · 优先水平",    desc:"垂直与水平都要；预算有限时先装水平配件" },
  f:  { k:"f",  label:"固定 / 纯后坐力",     desc:"弹道平缓，不专压，按总后坐力选配件" },
};

function ballisticType(bal, cat, gname){
  // ★ 手工标定优先（data/ballistic_manual.json）
  if(gname && typeof BALLISTIC_MANUAL !== "undefined"){
    const mk = BALLISTIC_MANUAL[gname];
    if(mk && BT_TAGS[mk]) return BT_TAGS[mk];
  }''',
        1, "弹道倾向加手工表")

    # ---------- 7) autoGoal 支持 mv/mh ----------
    rep('''function autoGoal(g){
  if(!g || !g.bal) return "s";
  const bt = ballisticType(g.bal, g.c);
  if(!bt) return "s";                          // C 组：稳定性优先
  if(bt.k === "v") return "rv";
  if(bt.k === "h") return "rh";
  if(bt.k === "m") return "rvrh";
  return "r";                                   // 固定
}''',
'''function autoGoal(g){
  if(!g) return "s";
  const bt = ballisticType(g.bal, g.c, g.n);
  if(!bt) return "s";                          // C 组 / 未标定且无数据：稳定性优先
  if(bt.k === "v")  return "rv";
  if(bt.k === "h")  return "rh";
  if(bt.k === "mv" || bt.k === "mh" || bt.k === "m") return "rvrh";
  return "r";                                   // 固定 / 纯后坐力
}''',
        1, "autoGoal 支持 mv/mh")

    # ---------- 8) resolveGoal 设置优先方向 ----------
    rep('''  if(g._ag === undefined) g._ag = autoGoal(g);
  return g._ag;
}''',
'''  if(g._ag === undefined) g._ag = autoGoal(g);
  // 混合弹道的优先方向（供 goalMain 加权）
  const bt = ballisticType(g.bal, g.c, g.n);
  CUR_HPRI = (bt && bt.k === "mh") ? "h" : (bt && bt.k === "mv") ? "v" : null;
  return g._ag;
}''',
        1, "resolveGoal 设置 CUR_HPRI")

    # ---------- 9) 去掉动态系数赋值 ----------
    rep("  GRADE_SCALE = gradeScaleFor(budget, g.p);   // 预算充裕度 → 等级权重（预算紧保主目标，预算足追高等级）" + NL,
        "", 1, "去掉 GRADE_SCALE 赋值")

    # ---------- 10) 注入手工标定表 ----------
    rep("const TUNE_DB = /*__TUNE__*/;",
        "const TUNE_DB = /*__TUNE__*/;" + NL + "const BALLISTIC_MANUAL = /*__MANUAL__*/;",
        1, "模板加 BALLISTIC_MANUAL")
    rep('''    html = (TEMPLATE.replace("/*__DATA__*/", payload)
                    .replace("/*__TUNE__*/", tune_payload))''',
'''    try:
        manual = json.load(io.open(MANUAL, encoding="utf-8")) if os.path.exists(MANUAL) else {}
    except Exception:
        manual = {}
    manual_payload = json.dumps(manual, ensure_ascii=False, separators=(",", ":"))
    html = (TEMPLATE.replace("/*__DATA__*/", payload)
                    .replace("/*__TUNE__*/", tune_payload)
                    .replace("/*__MANUAL__*/", manual_payload))''',
        1, "注入 manual")
    rep('''    print(f"    精校数据 {len(tune_db)} 个配件 / {sum(len(v) for v in tune_db.values())} 条")''',
'''    print(f"    精校数据 {len(tune_db)} 个配件 / {sum(len(v) for v in tune_db.values())} 条")
    print(f"    手工弹道标定 {len(manual)} 把" + ("" if manual else "（未标定，先用数据推算）"))''',
        1, "打印标定数")
    rep("import glob" + NL, "import glob" + NL + "import io" + NL, 1, "import io")

    io.open(P, "w", encoding="utf-8", newline=NL).write(s)

    # 建空的标定文件
    if not os.path.exists(MANUAL):
        io.open(MANUAL, "w", encoding="utf-8", newline=NL).write(
            json.dumps({}, ensure_ascii=False, indent=1) + NL)
        done.append("创建 data/ballistic_manual.json")

    print("已应用 %d 处改动：" % len(done))
    for x in done:
        print("   ·", x)


if __name__ == "__main__":
    main()
