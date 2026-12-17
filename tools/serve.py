#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本地更新服务（零依赖，Python 标准库）

用法：
    python tools/serve.py                 # 默认 0.0.0.0:33333（不会自动开浏览器）
    python tools/serve.py --local         # 只绑 127.0.0.1
    python tools/serve.py --lan           # 显式绑定 0.0.0.0（默认值）
    python tools/serve.py --port 9000     # 换端口
    python tools/serve.py --open          # 启动后自动打开浏览器（默认不开）
    python tools/serve.py --no-open       # 显式不开浏览器（供启动脚本使用）
    python tools/serve.py --keep 1        # 备份只保留最近 1 份

浏览器打开：
    http://<本机IP>:33333/         网页版（功能与双击 index.html 相同）
    http://<本机IP>:33333/admin    管理页（在网址后加 /admin，输密码后更新数据）

密码：存在 tools/admin.pw（首行），首次运行自动创建为默认密码，可随时修改。
（密码不会打印到控制台/日志）
"""
from __future__ import annotations

import gzip
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser
import urllib.parse
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB_HTML = os.path.join(ROOT, "web", "index.html")
ADMIN_HTML = os.path.join(ROOT, "tools", "admin.html")
PW_FILE = os.path.join(ROOT, "tools", "admin.pw")
SCHED_FILE = os.path.join(ROOT, "tools", "schedule.json")
KEEP_BACKUPS = 1          # 备份只保留最近 N 份（--keep N 可调）

# 定时更新：只对这两个任务开放（价格 / 数值），其他任务按需手动点。
SCHED_KEYS = ("price", "dfttk")
SCHED_WINDOW = 15 * 60    # 触发窗口（秒）：错过不超过 15 分钟仍补跑，避免重启后漏跑
SCHED_TICK = 20           # 调度线程轮询间隔（秒）

# ★ 备份排除清单：这些都是「可重新抓取」的中间产物，体积占备份的 90%+。
#   data/build 57 MB（DFTTK build）、data/combat 2.4 MB、data/_official 5.8 MB
#   合计约 65 MB —— 每次更新全量备份纯属浪费。
#   真正需要回滚的是：guns（产物）/ price / moligod / catalog / changelog / web。
BACKUP_EXCLUDE = {
    "data/build", "data/combat", "data/_official", "data/solutions", "data/fitment",
}
BACKUP_DIR = os.path.join(ROOT, "backup")
TOKEN_FILE = os.path.join(ROOT, "tools", ".admin_tokens.json")
DEFAULT_PW = "dfgun2026"
PY = sys.executable
TOKEN_TTL = 30 * 24 * 3600      # token 有效期 30 天

# ---------------------------------------------------------------- 任务

TASKS: dict[str, dict] = {}
TOKENS: set[str] = set()
_TOKEN_EXP: dict[str, float] = {}     # token -> 过期时间戳（毫秒）
TOKENS_LOCK = threading.Lock()
LOCK = threading.Lock()


# ---------------------------------------------------------------- token 持久化
#
# ★ 为什么必须落盘：早期 TOKENS 只是内存里的 set，服务一重启就全清空。
#   而前端把 token 存在 sessionStorage，页面刷新后仍然「以为自己是登录的」
#   （直接显示主面板），直到下一次保存定时/赛季时才报「未登录或登录已过期」
#   —— 用户完全不知道是因为重启，只觉得「定时配置保存不了」。
#   现在把 token 写到 tools/.admin_tokens.json（带过期时间），重启后仍有效。

def _load_tokens() -> None:
    """启动时从磁盘恢复未过期的 token。"""
    try:
        with open(TOKEN_FILE, encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, json.JSONDecodeError):
        return
    if not isinstance(raw, dict):
        return
    now = time.time()
    alive = {t: exp for t, exp in raw.items()
             if isinstance(exp, (int, float)) and exp > now}
    with TOKENS_LOCK:
        TOKENS.update(alive)
    if len(alive) != len(raw):
        _save_tokens()               # 顺手清掉过期的


def _save_tokens() -> None:
    try:
        with TOKENS_LOCK:
            data = {t: exp for t, exp in _TOKEN_EXP.items()}
        tmp = TOKEN_FILE + ".tmp"
        os.makedirs(os.path.dirname(TOKEN_FILE), exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
        os.replace(tmp, TOKEN_FILE)
    except OSError:
        pass


def issue_token() -> str:
    """签发一个带过期时间的新 token。"""
    tok = secrets.token_hex(16)
    exp = time.time() + TOKEN_TTL
    with TOKENS_LOCK:
        TOKENS.add(tok)
        _TOKEN_EXP[tok] = exp
    _save_tokens()
    return tok


def check_token(tok: str) -> bool:
    """校验 token；已过期的顺手踢掉。"""
    if not tok:
        return False
    with TOKENS_LOCK:
        exp = _TOKEN_EXP.get(tok)
        if exp is None:
            return tok in TOKENS          # 兼容早期无过期的 token
        if exp < time.time():
            TOKENS.discard(tok)
            _TOKEN_EXP.pop(tok, None)
            _save_tokens()
            return False
        return True


def py(*args: str) -> list[str]:
    return [PY, *args]


# 更新步骤：名称 / 命令列表 / 备份范围
#
# ★ 划分原则：按「数据层」拆，而不是按「数据源」拆。
#   每一层只能由一个（或一组）源提供，且变更频率不同：
#     价格层  ← moligod 交易行 + 官方均价 + 第三方价   每天/每小时变
#     属性层  ← 官方 catalog + moligod 覆盖            版本更新时变
#     适配层  ← DFTTK fitment（槽位→候选/解锁/互斥）   很少变，官方无此数据
#     底层层  ← DFTTK build（底层参数/精校/倍率/弹道）  很少变，官方无此数据
#
# ★ 必须保留 DFTTK：官方 catalog 只有槽位 ID 列表，**没有「槽位→候选配件」映射**，
#   也没有底层参数与精校。只靠官方 + moligod 无法求解。
JOBS = {
    # ---------- ① 价格层（moligod 交易行现价，最快）----------
    "price": {
        "title": "① 只刷价格（moligod 交易行现价）",
        "desc": "价格天天变，建议每次用前点一次。不碰任何数值。",
        "backup": ["data/price", "web/index.html"],
        "cmds": [
            ["node", "tools/fetch_moligod.mjs", "--price"],
            py("tools/build_data.py", "price"),      # 用 moligod 价填充 latest.json
            py("tools/build_html.py"),
        ],
    },
    # ---------- ② 数值层（DFTTK 全量）----------
    "dfttk": {
        "title": "② 刷新枪械/配件数值（DFTTK 全量）",
        "desc": "唯一数值真相源。伤害/护甲/初速/弹匣/射速 + 配件属性 + 槽位解锁 + 精校 + 弹道。",
        "backup": ["data/dfttk", "data/guns", "web/index.html"],
        "cmds": [
            py("tools/fetch_dfttk.py", "--force"),
            py("tools/build_guns3.py"),
            py("tools/build_changelog.py"),
            py("tools/build_html.py"),
        ],
    },
    # ---------- ③ 全量 ----------
    "all": {
        "title": "③ 全量重建（价格 + DFTTK 数值）",
        "desc": "版本更新后或首次部署用。约 2-3 分钟。",
        "backup": ["data", "web/index.html"],
        "cmds": [
            ["node", "tools/fetch_moligod.mjs", "--price"],
            py("tools/build_data.py", "price"),
            py("tools/fetch_dfttk.py", "--force"),
            py("tools/build_guns3.py"),
            py("tools/build_changelog.py"),
            py("tools/build_html.py"),
        ],
    },
    # ---------- 仅重建网页 ----------
    "rebuild": {
        "title": "重新生成网页（用本地已有数据，不联网）",
        "desc": "改完代码或数据后重建 web/index.html。",
        "backup": ["web/index.html"],
        "cmds": [py("tools/build_html.py")],
    },
}


# ---------------------------------------------------------------- 定时调度
#
# 配置存 tools/schedule.json，每个任务持有一组「时间规则」（默认 1 条，可多条）：
#   { "price": {
#         "enabled": bool,
#         "rules": [
#            {"mode": "daily",   "time": "HH:MM"},
#            {"mode": "weekly",  "weekday": 0-6 (0=周一), "time": "HH:MM"},
#            {"mode": "monthly", "day": 1-31, "time": "HH:MM"}
#         ],
#         "lastSlot": "YYYY-MM-DD HH:MM",   # 最后一次已触发的槽位
#         "lastRunAt": ISO, "lastCode": int, "lastErr": str },
#     "dfttk": {...} }
#
# 为什么不写进 data/：data/ 是构建产物目录，会被 backup/还原与重新抓取覆盖；
# tools/ 下才是「配置」，与 admin.pw 同级。

SCHED_LOCK = threading.RLock()
MAX_RULES = 12            # 单个任务最多允许的时间点数（防误操作刷爆文件）


def _default_rule() -> dict:
    return {"mode": "daily", "weekday": 1, "day": 1, "time": "08:00"}


def _sched_default() -> dict:
    out = {}
    for k in SCHED_KEYS:
        out[k] = {"enabled": False, "rules": [_default_rule()],
                  "lastSlot": None, "lastRunAt": None,
                  "lastCode": None, "lastErr": None}
    return out


def _norm_rule(r: dict) -> dict:
    """把单条规则夹到合法范围，非法值退化为默认。"""
    r = r if isinstance(r, dict) else {}
    mode = r.get("mode") if r.get("mode") in ("daily", "weekly", "monthly") else "daily"
    try:
        wd = max(0, min(6, int(r.get("weekday", 1))))
    except (TypeError, ValueError):
        wd = 1
    try:
        day = max(1, min(31, int(r.get("day", 1))))
    except (TypeError, ValueError):
        day = 1
    return {"mode": mode, "weekday": wd, "day": day,
            "time": "%02d:%02d" % _parse_hhmm(r.get("time"))}


def load_schedule() -> dict:
    base = _sched_default()
    try:
        with open(SCHED_FILE, encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, json.JSONDecodeError):
        return base
    if not isinstance(raw, dict):
        return base
    for k in SCHED_KEYS:
        src = raw.get(k)
        if not isinstance(src, dict):
            continue
        cur = base[k]
        for f in ("enabled", "lastSlot", "lastRunAt", "lastCode", "lastErr"):
            if f in src:
                cur[f] = src[f]
        # ★ 兼容旧格式：旧版是单个 "time" 字段，没有 "rules" 数组。
        rules = src.get("rules")
        if isinstance(rules, list) and rules:
            cur["rules"] = [_norm_rule(x) for x in rules[:MAX_RULES]]
        elif "time" in src or "mode" in src:
            cur["rules"] = [_norm_rule(src)]
    return base


def save_schedule(cfg: dict) -> None:
    tmp = SCHED_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=1)
    os.replace(tmp, SCHED_FILE)


def _parse_hhmm(s: str) -> tuple[int, int]:
    """解析 "HH:MM"，非法值退化为 08:00。"""
    try:
        hh, mm = str(s).strip().split(":")[:2]
        hh, mm = int(hh), int(mm)
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            return hh, mm
    except (ValueError, AttributeError):
        pass
    return 8, 0


def _month_last_day(y: int, m: int) -> int:
    if m == 12:
        nxt = datetime(y + 1, 1, 1)
    else:
        nxt = datetime(y, m + 1, 1)
    return (nxt - datetime(y, m, 1)).days


def _slot_of_month(y: int, m: int, day: int, hh: int, mm: int) -> datetime:
    """本月第 day 号；若该月没有这一天（如 31 号遇到 2 月），取当月最后一天。"""
    d = min(max(1, day), _month_last_day(y, m))
    return datetime(y, m, d, hh, mm)


def prev_slot(rule: dict, now: datetime) -> datetime:
    """单条规则：返回不晚于 now 的最近一次应触发时刻。"""
    hh, mm = _parse_hhmm(rule.get("time"))
    mode = rule.get("mode") or "daily"
    if mode == "weekly":
        wd = int(rule.get("weekday") or 0) % 7
        cand = now.replace(hour=hh, minute=mm, second=0, microsecond=0) - timedelta(
            days=(now.weekday() - wd) % 7)
        if cand > now:
            cand -= timedelta(days=7)
        return cand
    if mode == "monthly":
        day = int(rule.get("day") or 1)
        cand = _slot_of_month(now.year, now.month, day, hh, mm)
        if cand > now:
            y, m = (now.year - 1, 12) if now.month == 1 else (now.year, now.month - 1)
            cand = _slot_of_month(y, m, day, hh, mm)
        return cand
    cand = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if cand > now:
        cand -= timedelta(days=1)
    return cand


def next_slot(rule: dict, now: datetime) -> datetime:
    """单条规则：返回严格晚于 now 的下一次触发时刻。"""
    hh, mm = _parse_hhmm(rule.get("time"))
    mode = rule.get("mode") or "daily"
    if mode == "weekly":
        wd = int(rule.get("weekday") or 0) % 7
        cand = now.replace(hour=hh, minute=mm, second=0, microsecond=0) + timedelta(
            days=(wd - now.weekday()) % 7)
        if cand <= now:
            cand += timedelta(days=7)
        return cand
    if mode == "monthly":
        day = int(rule.get("day") or 1)
        cand = _slot_of_month(now.year, now.month, day, hh, mm)
        if cand > now:
            return cand
        y, m = (now.year + 1, 1) if now.month == 12 else (now.year, now.month + 1)
        return _slot_of_month(y, m, day, hh, mm)
    cand = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if cand <= now:
        cand += timedelta(days=1)
    return cand


def job_next_slot(cfg: dict, now: datetime) -> datetime | None:
    """一个任务（多规则）：所有规则里最早的下一次触发时刻。"""
    rules = cfg.get("rules") or []
    if not rules:
        return None
    return min(next_slot(r, now) for r in rules)


def job_due_slot(cfg: dict, now: datetime) -> datetime | None:
    """一个任务：找出「已到点、在窗口内、且未跑过」的最早槽位；无则 None。"""
    last = cfg.get("lastSlot")
    try:
        last_dt = datetime.strptime(last, "%Y-%m-%d %H:%M") if last else None
    except ValueError:
        last_dt = None
    best = None
    for rule in (cfg.get("rules") or []):
        slot = prev_slot(rule, now)
        if (now - slot).total_seconds() > SCHED_WINDOW:
            continue                     # 错过太久，不补跑
        if last_dt and slot <= last_dt:
            continue                     # 这个槽位已经跑过
        if best is None or slot < best:
            best = slot
    return best


def _start_task(key: str) -> tuple[bool, str]:
    """创建并启动一个更新任务；已有任务在跑时返回 (False, 原因)。"""
    with LOCK:
        if any(not t["done"] for t in TASKS.values()):
            return False, "已有任务在运行中"
        tid = secrets.token_hex(8)
        TASKS[tid] = {"lines": [], "done": False, "code": None, "pct": 0,
                      "title": JOBS[key]["title"], "started": time.time(),
                      "trigger": "schedule", "jobKey": key}
    threading.Thread(target=run_job, args=(tid, key), daemon=True).start()
    return True, tid


def _record_sched_result(key: str, code: int, err: str | None = None) -> None:
    """把定时任务的执行结果回写到 schedule.json。

    ★ 为什么需要：早期只写 lastRunAt，不写 lastCode，
      于是 admin 里永远显示「上次运行：07:00」看不出成败。
      实际曾有任务在 build_html.py 崩掉（退出码 1），但界面毫无提示，
      用户只能靠「数据好像没变」猜 —— 现在把退出码与错误落盘。
    """
    try:
        with SCHED_LOCK:
            cur = load_schedule()
            if key not in cur:
                return
            cur[key]["lastCode"] = code
            cur[key]["lastErr"] = err
            save_schedule(cur)
    except Exception:            # noqa: BLE001 —— 回写失败不能影响主流程
        pass


def scheduler_tick() -> None:
    """检查一次：每个任务只要有一个槽位到点且未跑过，就触发一次。"""
    cfg = load_schedule()
    now = datetime.now()
    changed = False
    for key in SCHED_KEYS:
        c = cfg.get(key) or {}
        if not c.get("enabled"):
            continue
        slot = job_due_slot(c, now)
        if slot is None:
            continue
        slot_s = slot.strftime("%Y-%m-%d %H:%M")
        ok, info = _start_task(key)
        with SCHED_LOCK:
            cur = load_schedule()
            cur[key]["lastSlot"] = slot_s
            cur[key]["lastRunAt"] = now.isoformat(timespec="seconds")
            if ok:
                cur[key]["lastCode"] = None
                cur[key]["lastErr"] = None
            else:
                cur[key]["lastCode"] = -2
                cur[key]["lastErr"] = info
            save_schedule(cur)
        cfg = load_schedule()
        changed = True
    return changed


def scheduler_loop() -> None:
    while True:
        try:
            scheduler_tick()
        except Exception:                # noqa: BLE001 —— 调度线程绝不能死
            pass
        time.sleep(SCHED_TICK)


def _data_freshness() -> dict:
    """数据新鲜度：抓取时刻（本地文件 mtime）与源快照时刻。

    ★ 用户困惑场景：定时 08:58 执行了（lastCode=0），但页面上看到的
      仍是 08:54 —— 因为 moligod 快照有 300 秒 TTL，08:58 抓到的是
      08:55 那份。光看一个时间无法区分「任务没跑」与「源没换数据」。
      这里同时给出两个时刻，admin 页可直观对比。
    """
    out = {"fetchedAt": None, "snapshotAt": None, "ttl": 0,
           "specialOpsAt": None}
    p = os.path.join(ROOT, "data", "price", "moligod.json")
    try:
        out["fetchedAt"] = datetime.fromtimestamp(
            os.path.getmtime(p)).strftime("%Y-%m-%d %H:%M:%S")
        with open(p, encoding="utf-8") as f:
            doc = json.load(f)
        g = (doc.get("generatedAt") or "").strip()
        if g:
            dt = datetime.fromisoformat(g.replace("Z", "+00:00"))
            out["snapshotAt"] = dt.astimezone().strftime("%Y-%m-%d %H:%M:%S")
        out["ttl"] = int(doc.get("ttl") or 0)
    except (OSError, ValueError, json.JSONDecodeError):
        pass
    sp = os.path.join(ROOT, "data", "moligod", "special_ops.json")
    try:
        out["specialOpsAt"] = datetime.fromtimestamp(
            os.path.getmtime(sp)).strftime("%Y-%m-%d %H:%M:%S")
    except OSError:
        pass
    return out


def schedule_view() -> dict:
    """给前端的视图：配置 + 服务器时间 + 每条规则的下次运行时间。"""
    cfg = load_schedule()
    now = datetime.now()
    items = {}
    for key in SCHED_KEYS:
        c = dict(cfg.get(key) or {})
        c["title"] = JOBS[key]["title"]
        rules = [dict(r) for r in (c.get("rules") or [])]
        for r in rules:
            r["nextRun"] = next_slot(r, now).strftime("%Y-%m-%d %H:%M")
        c["rules"] = rules
        nxt = job_next_slot(c, now)
        c["nextRun"] = nxt.strftime("%Y-%m-%d %H:%M") if (nxt and c.get("enabled")) else None
        items[key] = c
    return {"ok": True, "serverMs": int(now.timestamp() * 1000),
            "serverTime": now.strftime("%Y-%m-%d %H:%M:%S"),
            "tz": time.strftime("%Z"), "jobs": items,
            "data": _data_freshness()}


def prune_backups(keep: int = KEEP_BACKUPS):
    """只保留最近 keep 份备份（目录名 YYYYmmdd-HHMMSS，字典序即时间序）"""
    if keep <= 0 or not os.path.isdir(BACKUP_DIR):
        return []
    dirs = sorted(d for d in os.listdir(BACKUP_DIR)
                  if os.path.isdir(os.path.join(BACKUP_DIR, d)))
    removed = []
    for d in dirs[:-keep]:
        shutil.rmtree(os.path.join(BACKUP_DIR, d), ignore_errors=True)
        removed.append(d)
    return removed


def _excluded(rel: str) -> bool:
    """rel 是否落在 BACKUP_EXCLUDE 的某个前缀下。"""
    rel = rel.replace(os.sep, "/").rstrip("/")
    for ex in BACKUP_EXCLUDE:
        if rel == ex or rel.startswith(ex + "/"):
            return True
    return False


def do_backup(items: list[str]) -> str:
    """把指定路径复制到 backup/<时间戳>/ 下（完成后自动清理超出的旧备份）

    ★ 跳过 BACKUP_EXCLUDE 里的「可重新抓取」中间产物，避免备份膨胀。
    """
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    dst_root = os.path.join(BACKUP_DIR, ts)
    os.makedirs(dst_root, exist_ok=True)
    for rel in items:
        src = os.path.join(ROOT, rel)
        if not os.path.exists(src):
            continue
        if _excluded(rel):
            continue
        if os.path.isdir(src):
            # 逐层拷贝，遇到排除项直接跳过
            for root, dirs, files in os.walk(src):
                sub = os.path.relpath(root, ROOT).replace(os.sep, "/")
                dirs[:] = [d for d in dirs if not _excluded(sub + "/" + d)]
                dst_dir = os.path.join(dst_root, sub)
                os.makedirs(dst_dir, exist_ok=True)
                for fn in files:
                    shutil.copy2(os.path.join(root, fn), os.path.join(dst_dir, fn))
        else:
            dst = os.path.join(dst_root, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
    prune_backups()
    return dst_root


def run_job(tid: str, key: str):
    job = JOBS[key]
    t = TASKS[tid]
    try:
        t["lines"].append({"text": f"▶ {job['title']}", "info": True})
        t["lines"].append({"text": "备份中…"})
        bdir = do_backup(job["backup"])
        t["lines"].append({"text": f"✓ 已备份到 backup/{os.path.basename(bdir)}"
                                   f"（只保留最近 {KEEP_BACKUPS} 份，旧备份自动清理）"})
        total = len(job["cmds"])
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
        for i, cmd in enumerate(job["cmds"], 1):
            t["pct"] = int((i - 1) / total * 100)
            t["lines"].append({"text": f"[{i}/{total}] $ {' '.join(cmd[1:])}", "cmd": True})
            p = subprocess.Popen(cmd, cwd=ROOT, env=env,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 text=True, encoding="utf-8", errors="replace", bufsize=1)
            assert p.stdout is not None
            for line in p.stdout:
                s = line.rstrip()
                if s:
                    t["lines"].append({"text": "    " + s})
            p.wait()
            if p.returncode != 0:
                msg = f"失败（退出码 {p.returncode}）：{' '.join(cmd[1:])}"
                t["lines"].append({"text": f"✗ {msg}", "err": True})
                t["lines"].append({"text": f"可从 backup/{os.path.basename(bdir)} 回滚", "warn": True})
                t["done"] = True
                t["code"] = p.returncode
                if t.get("trigger") == "schedule":
                    _record_sched_result(key, p.returncode, msg)
                return
        t["pct"] = 100
        t["lines"].append({"text": "✓ 全部完成，刷新网页即可看到新数据", "ok": True})
        t["done"] = True
        t["code"] = 0
        if t.get("trigger") == "schedule":
            _record_sched_result(key, 0, None)
    except Exception as e:  # noqa: BLE001
        t["lines"].append({"text": f"✗ 异常：{e}", "err": True})
        t["done"] = True
        t["code"] = -1
        if t.get("trigger") == "schedule":
            _record_sched_result(key, -1, f"异常：{e}")


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "DFGun/1.0"

    def log_message(self, *args):        # 静音默认日志
        pass

    # ---------- helpers ----------
    def _cors(self):
        """允许 file:// 直接打开的 index.html 调用本服务（Origin: null）。
           注意：密码仍由服务端校验，未登录的请求一律 401。"""
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type,X-Token")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.end_headers()

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self._cors()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _file(self, path, ctype):
        if not os.path.exists(path):
            self._json({"err": f"缺少文件 {path}"}, 404)
            return
        with open(path, "rb") as f:
            body = f.read()
        enc = ""
        accept = self.headers.get("Accept-Encoding") or ""
        if "gzip" in accept.lower() and len(body) > 1024:
            body = gzip.compress(body, 6)
            enc = "gzip"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        if enc:
            self.send_header("Content-Encoding", enc)
        self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _auth(self) -> bool:
        tok = self.headers.get("X-Token") or ""
        return check_token(tok)

    # ---------- GET ----------
    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path in ("/", "/index.html"):
            self._file(WEB_HTML, "text/html; charset=utf-8")
        elif path in ("/admin", "/admin/"):
            self._file(ADMIN_HTML, "text/html; charset=utf-8")
        elif path == "/api/stream":
            self._stream()
        elif path == "/api/seasons":
            fp = os.path.join(ROOT, "data", "changelog", "seasons.json")
            try:
                with open(fp, encoding="utf-8") as f:
                    self._json({"ok": True, "seasons": json.load(f)})
            except (OSError, json.JSONDecodeError) as e:
                self._json({"ok": False, "err": f"读取失败: {e}"}, 500)
        elif path == "/api/status":
            self._json({"ok": True, "jobs": {k: v["title"] for k, v in JOBS.items()},
                        "web": os.path.exists(WEB_HTML)})
        elif path == "/api/schedule":
            self._json(schedule_view())
        else:
            self._json({"err": "not found"}, 404)

    # ---------- POST ----------
    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            data = json.loads(raw.decode("utf-8") or "{}")
        except Exception:  # noqa: BLE001
            data = {}

        if path == "/api/login":
            if data.get("pw") == read_pw():
                tok = issue_token()
                self._json({"ok": True, "token": tok, "ttl": TOKEN_TTL})
            else:
                self._json({"ok": False, "err": "密码错误"}, 401)
            return

        if not self._auth():
            self._json({"ok": False, "err": "未登录或登录已过期"}, 401)
            return

        if path == "/api/seasons":
            # 读取 / 保存赛季档案（data/changelog/seasons.json）
            fp = os.path.join(ROOT, "data", "changelog", "seasons.json")
            if self.command == "GET" or not data:
                try:
                    with open(fp, encoding="utf-8") as f:
                        self._json({"ok": True, "seasons": json.load(f)})
                except (OSError, json.JSONDecodeError) as e:
                    self._json({"ok": False, "err": f"读取失败: {e}"}, 500)
                return
            # 保存
            payload = data.get("seasons")
            if not isinstance(payload, dict) or not isinstance(payload.get("seasons"), dict):
                self._json({"ok": False, "err": "seasons 结构不合法"}, 400)
                return
            cur = payload.get("current")
            if not cur or cur not in payload["seasons"]:
                self._json({"ok": False, "err": "current 必须指向 seasons 里已存在的赛季"}, 400)
                return
            try:
                os.makedirs(os.path.dirname(fp), exist_ok=True)
                with open(fp, "w", encoding="utf-8") as f:
                    json.dump(payload, f, ensure_ascii=False, indent=1)
                self._json({"ok": True})
            except OSError as e:
                self._json({"ok": False, "err": str(e)}, 500)
            return

        if path == "/api/schedule":
            # 保存定时配置（只接受 price / dfttk 两个键，字段白名单校验）
            jobs = data.get("jobs")
            if not isinstance(jobs, dict):
                self._json({"ok": False, "err": "jobs 结构不合法"}, 400)
                return
            cfg = load_schedule()
            for key, v in jobs.items():
                if key not in SCHED_KEYS or not isinstance(v, dict):
                    continue
                cur = cfg[key]
                if "enabled" in v:
                    cur["enabled"] = bool(v["enabled"])
                # ★ rules 是时间点数组（默认 1 条，可多条）；
                #   旧客户端如果传单个 mode/time，也当成只有一条规则。
                raw_rules = v.get("rules")
                if isinstance(raw_rules, list):
                    cur["rules"] = [_norm_rule(x) for x in raw_rules[:MAX_RULES]] or [_default_rule()]
                elif "time" in v or "mode" in v:
                    cur["rules"] = [_norm_rule(v)]
                # 改了时间/频率后清空 lastSlot，否则新槽位可能被旧记录卡住
                cur["lastSlot"] = None
            try:
                save_schedule(cfg)
                self._json(schedule_view())
            except OSError as e:
                self._json({"ok": False, "err": str(e)}, 500)
            return

        if path == "/api/update":
            key = data.get("job")
            if key not in JOBS:
                self._json({"ok": False, "err": "未知任务"}, 400)
                return
            with LOCK:
                busy = any(not t["done"] for t in TASKS.values())
                if busy:
                    self._json({"ok": False, "err": "已有任务在运行中"}, 409)
                    return
                tid = secrets.token_hex(8)
                TASKS[tid] = {"lines": [], "done": False, "code": None, "pct": 0,
                              "title": JOBS[key]["title"], "started": time.time()}
            threading.Thread(target=run_job, args=(tid, key), daemon=True).start()
            self._json({"ok": True, "id": tid})
            return

        self._json({"err": "not found"}, 404)

    # ---------- SSE ----------
    def _stream(self):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        tok = (q.get("token") or [""])[0]
        if not check_token(tok):                   # EventSource 不能带 header，token 走 query
            self._json({"err": "unauthorized"}, 401)
            return
        tid = (q.get("id") or [""])[0]
        t = TASKS.get(tid)
        self.send_response(200)
        self._cors()
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        if not t:
            self.wfile.write(b'data: {"err":"task not found"}\n\n')
            return
        idx = 0
        while True:
            with LOCK:
                lines = list(t["lines"])
                done = t["done"]
                pct = t["pct"]
                code = t["code"]
            while idx < len(lines):
                self.wfile.write(("data: " + json.dumps(
                    {"line": lines[idx], "pct": pct}, ensure_ascii=False) + "\n\n").encode("utf-8"))
                self.wfile.flush()
                idx += 1
            if done:
                self.wfile.write(("data: " + json.dumps(
                    {"done": True, "code": code, "pct": 100 if code == 0 else pct},
                    ensure_ascii=False) + "\n\n").encode("utf-8"))
                self.wfile.flush()
                return
            time.sleep(0.25)


def read_pw() -> str:
    if not os.path.exists(PW_FILE):
        with open(PW_FILE, "w", encoding="utf-8") as f:
            f.write(DEFAULT_PW + "\n")
        return DEFAULT_PW
    with open(PW_FILE, encoding="utf-8") as f:
        lines = [x.strip() for x in f if x.strip()]
    return lines[0] if lines else DEFAULT_PW


def lan_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:  # noqa: BLE001
        return "127.0.0.1"


def main():
    args = sys.argv[1:]
    host = "0.0.0.0"
    port = 33333
    if "--local" in args:
        host = "127.0.0.1"
    if "--lan" in args:            # 显式开局域网（与 --local 互斥，后者优先）
        if "--local" not in args:
            host = "0.0.0.0"
    if "--port" in args:
        port = int(args[args.index("--port") + 1])
    global KEEP_BACKUPS
    if "--keep" in args:
        KEEP_BACKUPS = max(1, int(args[args.index("--keep") + 1]))

    # ★ 参数校验：启动脚本（nas.sh / guard.sh）曾传入 --no-open，
    #   而 serve.py 并不识别，旧实现是静默忽略 —— 用户会以为参数生效了。
    #   现在显式接受（等价于默认不开浏览器），未知参数直接报错退出。
    KNOWN = {"--local", "--lan", "--open", "--no-open", "--port", "--keep"}
    with_value = {"--port", "--keep"}
    i = 0
    unknown = []
    while i < len(args):
        a = args[i]
        if a in with_value:
            i += 2
            continue
        if a not in KNOWN:
            unknown.append(a)
        i += 1
    if unknown:
        print(f"✗ 未知参数：{' '.join(unknown)}")
        print("  可用：--local | --lan | --open | --no-open | --port N | --keep N")
        return 2

    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:  # noqa: BLE001
        pass
    pw = read_pw()
    ip = lan_ip()
    print("=" * 58)
    print("  三角洲改枪 · 本地更新服务")
    print("=" * 58)
    print(f"  网页版   http://{ip}:{port}/          （与双击 index.html 功能相同）")
    print(f"  管理页   http://{ip}:{port}/admin     （网址后加 /admin）")
    if host == "127.0.0.1":
        print("  绑定     仅本机 127.0.0.1")
    # ★ 密码不打印明文：日志/控制台可能被截屏或长期留存。
    #   需要时直接看密码文件。
    print(f"  密码     已从 {os.path.relpath(PW_FILE, ROOT)} 读取（不在此输出）")
    print(f"           （改密码：编辑 {os.path.relpath(PW_FILE, ROOT)}）")
    print(f"  备份     更新前自动备份到 backup/，只保留最近 {KEEP_BACKUPS} 份（--keep N 可调）")
    print("  提示     浏览器打开上面「网页版」地址即可（加 --open 可自动打开）")
    print("  停止     Ctrl+C")
    print("=" * 58)
    old = prune_backups()
    if old:
        print(f"  已清理 {len(old)} 份过期备份：{', '.join(old)}")
    if "--open" in args and "--no-open" not in args:
        try:
            webbrowser.open(f"http://127.0.0.1:{port}/")
            print("  已打开浏览器（--open）")
        except Exception:  # noqa: BLE001
            pass
    if not os.path.exists(WEB_HTML):
        print("  警告：web/index.html 不存在，请先执行「重新生成网页」")
    # ★ 定时更新调度线程：随服务一起常驻。
    #   NAS 上没有 crontab 命令（只有 /etc/cron.d 目录且需 root），
    #   所以调度必须做在进程内部；服务重启后配置从 tools/schedule.json 恢复。
    # ★ 从磁盘恢复登录 token（否则重启后前端 sessionStorage 里的旧 token 失效，
    #   用户会看到「已登录」却保存不了定时配置）。
    _load_tokens()
    threading.Thread(target=scheduler_loop, name="scheduler", daemon=True).start()
    _cfg = load_schedule()
    _on = [k for k in SCHED_KEYS if _cfg.get(k, {}).get("enabled")]
    if _on:
        _desc = []
        for _k in _on:
            _desc.append(f"{_k}×{len(_cfg[_k].get('rules') or [])}")
        print(f"  定时     已启用：{'、'.join(_desc)}")
    else:
        print("  定时     未启用（可在 /admin 配置）")
    try:
        ThreadingHTTPServer((host, port), Handler).serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    return 0


if __name__ == "__main__":
    sys.exit(main())
