#!/usr/bin/env node
/**
 * 抓取 moligod.com 的三角洲数据（价格 + 枪械属性 + 配件属性）
 *
 * 为什么用 Node：moligod 的接口是 AES-GCM + gzip 加密的，密钥在响应头
 *   x-gunsmith-key / x-trade-house-key 里，算法 = SHA-256(key) 当 AES 密钥。
 *   Node 内置 webcrypto + zlib 就能解，零第三方依赖。
 *
 * 只用「烽火地带」(operations) 模式数据，不取全面战场/黑鹰爆破。
 *
 * 输出：
 *   data/price/moligod.json      价格（含昨日/七日高低、格子尺寸）
 *   data/moligod/guns.json       枪械基础属性
 *   data/moligod/parts.json      配件属性修正明细
 *
 * 用法：
 *   node tools/fetch_moligod.mjs            # 全量
 *   node tools/fetch_moligod.mjs --price    # 只抓价格
 *   node tools/fetch_moligod.mjs --guns     # 只抓属性
 */
import { writeFileSync, readFileSync, mkdirSync } from 'node:fs';
import { webcrypto } from 'node:crypto';
import { gunzipSync } from 'node:zlib';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = dirname(dirname(fileURLToPath(import.meta.url)));
const DATA = join(ROOT, 'data');
const BASE = 'https://moligod.com';
const UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
         + '(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36';
const { subtle } = webcrypto;

/** 解密 moligod 的二进制包：[1B 版本=1][12B IV][AES-GCM 密文] */
async function decodePayload(buf, headerKey, aad) {
  const u8 = new Uint8Array(buf);
  if (u8[0] !== 1) throw new Error('不支持的包格式版本: ' + u8[0]);
  const iv = u8.slice(1, 13);
  const ct = u8.slice(13);
  const digest = await subtle.digest('SHA-256', new TextEncoder().encode(headerKey));
  const key = await subtle.importKey('raw', digest, 'AES-GCM', false, ['decrypt']);
  const plain = await subtle.decrypt(
    { name: 'AES-GCM', iv, additionalData: new TextEncoder().encode(aad) }, key, ct);
  return JSON.parse(gunzipSync(Buffer.from(plain)).toString('utf8'));
}

async function fetchBinary(path, retries = 3) {
  let last;
  for (let i = 0; i < retries; i++) {
    try {
      const res = await fetch(BASE + path, {
        headers: { 'User-Agent': UA, Accept: 'application/octet-stream',
                   // ★ 双保险：moligod 的响应头是 cache-control: public, max-age=300，
                   //   且 nginx 层会返回 x-nginx-cache: HIT。不显式禁用缓存时，
                   //   客户端/中间层可能拿到更旧的快照（实测 M995 因此差 65 币）。
                   'Cache-Control': 'no-cache', 'Pragma': 'no-cache' },
        cache: 'no-store',
      });
      if (!res.ok) throw new Error(`HTTP ${res.status} ${path}`);
      return { buf: Buffer.from(await res.arrayBuffer()), headers: res.headers };
    } catch (e) {
      last = e;
      await new Promise(r => setTimeout(r, 1500 * (i + 1)));
    }
  }
  throw last;
}

/** 抓价格：交易行快照（明文 gzip，无 AES） */
async function fetchTradeHouse() {
  console.log('[价格] trade-house-snapshot ...');
  const { buf, headers } = await fetchBinary('/api/market/trade-house-snapshot');
  const wire = headers.get('x-trade-house-wire') || '';
  let json;
  if (wire === 'aes-gcm+gzip') {
    json = await decodePayload(buf, headers.get('x-trade-house-key'),
                               'trade-house-snapshot-v1');
  } else {
    json = JSON.parse(gunzipSync(buf).toString('utf8'));
  }
  const items = json.items || [];
  console.log(`    共 ${items.length} 件，生成于 ${new Date(json.generated_at).toISOString()}`);
  return { json, items };
}

// ---------------------------------------------------------------- 特勤处制造
/*
 * 特勤处制造（Special Ops Crafting）
 *
 * 接口：/api/market/special-ops-snapshot
 * 加密：与交易行相同（aes-gcm+gzip），只是密钥头/AAD 不同：
 *   x-special-ops-key → SHA-256 当 AES 密钥
 *   AAD = 'special-ops-snapshot-v1'
 *   TTL 仅 60 秒（比交易行 300 秒更快），但它是**价格派生数据**：
 *   材料价/产物价都内嵌在里面，所以只要跟着「刷价格」一起抓就行。
 *
 * ★ 关键业务语义（已验证）：estimated_profit **不随台等级变化**，
 *   等级只改变**耗时**（Lv3 通常比 Lv1 快 1.5 倍）。
 *   所以「选等级看哪个收益最高」的正确指标是 **每小时利润**，不是净利润。
 *   这里把三个等级各自的耗时与每小时利润都预先算好，前端切等级时直接用。
 */
const CRAFT_PLACES = {
  tech: '技术中心',
  workbench: '工作台',
  armory: '防具台',
  pharmacy: '制药台',
};

async function fetchSpecialOps() {
  console.log('[特勤] special-ops-snapshot ...');
  const { buf, headers } = await fetchBinary('/api/market/special-ops-snapshot');
  const wire = headers.get('x-special-ops-wire') || '';
  let json;
  if (wire === 'aes-gcm+gzip') {
    json = await decodePayload(buf, headers.get('x-special-ops-key'),
                               'special-ops-snapshot-v1');
  } else {
    json = JSON.parse(gunzipSync(buf).toString('utf8'));
  }
  const recipes = json.recipes || [];
  console.log(`    共 ${recipes.length} 条配方，生成于 ${new Date(json.generated_at).toISOString()}`);
  return { json, recipes };
}

/** 把一条配方归约成前端够用的精简结构 */
function normalizeCraft(r) {
  /* durations_by_level 的键是 "1"/"2"/"3"，但并非每个配方都有全部三级；
     缺失时回退到顶层 period_hours。 */
  const hoursByLevel = {};
  for (const lv of ['1', '2', '3']) {
    const d = (r.durations_by_level || {})[lv];
    const h = d ? d.duration_seconds / 3600 : (r.period_hours || 0);
    if (h > 0) hoursByLevel[lv] = Math.round(h * 100) / 100;
  }
  /* 每小时利润：用净利润 / 该级耗时；利润为负时也保留（能看出亏本配方） */
  const pph = {};
  for (const [lv, h] of Object.entries(hoursByLevel)) {
    pph[lv] = h > 0 ? Math.round((r.estimated_profit || 0) / h) : 0;
  }
  return {
    i: r.id,                                     // 配方 id
    n: r.output_display_name || r.output_name,   // 产物名
    g: String(r.output_grade ?? ''),             // 品级
    cat: r.output_category || '',                // acc/ammo/protect/gun/props
    sub: (r.output_subcategory || '').trim(),    // 细分（瞄具/子弹口径/…）
    icon: r.output_icon_url || '',
    place: r.place,
    lv: r.required_level || 1,                   // 需要台等级
    out: r.output_current_price || 0,            // 产物现价
    cost: r.estimated_material_cost || 0,        // 材料成本
    fee: r.estimated_fee || 0,                   // 手续费
    profit: r.estimated_profit || 0,             // 净利润
    w7: r.seven_day_max_profit || 0,             // 7日最高利润
    hrs: hoursByLevel,                           // {1:18,2:12,3:12}
    pph,                                         // {1:475,2:712,3:712} 每小时利润
    mat: (r.materials || []).map(m => ({
      n: m.display_name || m.name,
      c: m.required_count || 1,
      p: m.current_price || 0,
    })),
  };
}

/** 抓枪械清单 */
async function fetchManifest() {
  console.log('[清单] gunsmith/manifest ...');
  const { buf, headers } = await fetchBinary('/api/gunsmith/manifest');
  const m = await decodePayload(buf, headers.get('x-gunsmith-key'), 'gunsmith-manifest-v1');
  console.log(`    共 ${m.weapons.length} 把枪，数据版本 ${m.dataVersion}`);
  return m;
}

/** 抓单枪完整数据（含配件修正明细） */
async function fetchWeapon(dataVersion, gunId) {
  const { buf, headers } = await fetchBinary(
    `/api/gunsmith/versions/${encodeURIComponent(dataVersion)}/weapons/${encodeURIComponent(gunId)}`);
  return decodePayload(buf, headers.get('x-gunsmith-key'), 'gunsmith-weapon-v1');
}

// ---------------------------------------------------------------- 归一化
// moligod 的属性 ID -> 我方字段名（已用官方 gunDetail 交叉验证）
const ATTR = {
  '10001': 'range',   // 有效射程 / 优势射程
  '10005': 'recoil',  // 后坐力控制
  '10006': 'control', // 操控速度
  '10007': 'stable',  // 武器稳定性
  '10008': 'hip',     // 腰际射击精度
};

const ACC_CAT = {
  accBarrel: '枪管', accStock: '枪托', accMagazine: '弹匣', accFunctional: '功能性配件',
  accScope: '瞄具', accHandGuard: '护木', accBackGrip: '后握把', accMuzzle: '枪口',
  accForeGrip: '前握把',
};

function normalizePrice(items) {
  const prices = {};
  const meta = {};
  for (const it of items) {
    const oid = String(it.object_id);
    // 「全新」头盔/护甲带 -1 后缀，与我方 objectID 对不上，单独存
    prices[oid] = it.current_price;
    meta[oid] = {
      name: it.display_name || it.name,
      grade: it.grade,
      category: it.category,
      subcategory: it.subcategory,
      width: it.width,
      length: it.length,
      yAvg: it.yesterday_avg_price,
      yLow: it.yesterday_low,
      yHigh: it.yesterday_high,
      w7Low: it.seven_day_low,
      w7High: it.seven_day_high,
      base: it.base_price ? Number(it.base_price) : null,
      upd: it.last_update,
    };
  }
  return { prices, meta };
}

/** 从单枪 payload 提取：枪属性 + 配件修正（仅 operations） */
function normalizeWeapon(w, gunId) {
  const mode = 'operations';
  const stats = (w.weaponStatsById || {})[gunId] || {};
  const byMode = stats.byMode || {};
  const m = byMode[mode] || {};
  const display = m.display || stats;
  const base = m.base || stats;

  const gunAttrs = {};
  for (const [aid, field] of Object.entries(ATTR)) {
    if (display[aid] !== undefined) gunAttrs[field] = display[aid];
  }
  if (display.base_damage !== undefined) gunAttrs.damage = display.base_damage;

  const parts = {};
  for (const [pid, p] of Object.entries(w.parts || {})) {
    const mods = ((p.modifiersByMode || {})[mode]) || [];
    if (!mods.length && p.isVirtual) continue;
    const rec = { name: p.name || null, grade: p.grade || null,
                  icon: p.iconUrl || null, virtual: !!p.isVirtual, mods: [] };
    for (const x of mods) {
      rec.mods.push({
        attr: ATTR[x.attributeId] || x.attributeId,
        name: x.name,
        type: x.modifierType,          // Addend | Mult_A
        delta: x.delta,
        value: x.value,
        rule: x.functionRuleKey,
        pol: x.polarity,               // pro | con
      });
    }
    // 精校
    const tune = (p.tuningOptions || {});
    if (tune && Object.keys(tune).length) rec.tune = tune;
    parts[pid] = rec;
  }

  // 槽位 -> 候选配件（仅烽火地带可见的）
  const slots = {};
  for (const [sid, s] of Object.entries(w.slotsByHost || {})) {
    if (s.hideForPlayer) continue;
    const cands = (s.candidateIds || []).slice();
    const virt = (s.virtualCandidateIds || []).slice();
    if (!cands.length && !virt.length) continue;
    slots[sid] = { label: s.label, name: s.name, type: s.type,
                   cands, virt };
  }

  return { gunAttrs, gunAttrsBase: base, parts, slots };
}

// ---------------------------------------------------------------- main
async function main() {
  const args = process.argv.slice(2);
  const onlyPrice = args.includes('--price');
  const onlyGuns = args.includes('--guns');
  const doPrice = !onlyGuns;
  const doGuns = !onlyPrice;

  mkdirSync(join(DATA, 'moligod'), { recursive: true });
  mkdirSync(join(DATA, 'price'), { recursive: true });

  let priceOut = null;
  if (doPrice) {
    const { json, items } = await fetchTradeHouse();
    const { prices, meta } = normalizePrice(items);
    priceOut = {
      _note: '数据源 moligod.com 交易行快照（当前最低挂单价，含昨日/七日高低）',
      source: { kind: 'moligod', url: BASE + '/api/market/trade-house-snapshot' },
      generatedAt: new Date(json.generated_at).toISOString(),
      ttl: json.ttl_seconds,
      count: items.length,
      prices, meta,
    };
    /* ★ 服务端快照有 5 分钟 TTL（x-trade-house-ttl: 300）。
       在 5 分钟内重复「刷新价格」会拿到同一份快照，价格自然「不变」。
       这里显式对比上次写入的 generatedAt，避免用户误以为抓取失败/位置错。

       ★ 用户的真实困惑（已接修）：定时 08:58 执行了，lastCode=0、
         文件 mtime 也更新了，但快照内容还是 08:55 那份（TTL 未到），
         页面上只看到一个旧时间 → 以为没生效。
         所以这里要把「本任务已执行」与「源数据未更新」分清楚，
         并直接算出「下次能拿到新数据」的时间点。 */
    try {
      const old = JSON.parse(readFileSync(join(DATA, 'price', 'moligod.json'), 'utf8'));
      const ttlSec = Number(json.ttl_seconds) || 300;
      const ttl = Math.round(ttlSec / 60);
      if (old.generatedAt === priceOut.generatedAt) {
        const snapMs = Date.parse(priceOut.generatedAt);
        const nextMs = isFinite(snapMs) ? snapMs + ttlSec * 1000 : 0;
        const nextStr = nextMs
          ? new Date(nextMs).toLocaleString('zh-CN', { hour12: false }).slice(5, 16)
          : `约 ${ttl} 分钟后`;
        console.log(`    ⚠ 本次抓取已执行，但源快照未换（仍是 ${priceOut.generatedAt}）`);
        console.log(`      moligod 快照每 ${ttl} 分钟刷新一次；` +
                    `下次能拿到新数据：${nextStr}`);
      } else {
        console.log(`    ✓ 快照已更新：${old.generatedAt} → ${priceOut.generatedAt}`);
      }
    } catch (e) {
      /* 首次运行无旧文件，忽略 */
    }
    writeFileSync(join(DATA, 'price', 'moligod.json'),
                  JSON.stringify(priceOut, null, 1));
    console.log(`    写入 data/price/moligod.json（${items.length} 条）`);

    /* ★ 特勤处制造：它是「价格派生数据」（材料价/产物价都内嵌），
       所以跟着刷价格一起抓，不需要单独的任务。
       抓失败不影响价格（用 try 包住，只警告）。 */
    try {
      const { json: soJson, recipes } = await fetchSpecialOps();
      const list = recipes.map(normalizeCraft);
      const craftOut = {
        _note: '数据源 moligod.com 特勤处制造（材料价/产物价/利润均为快照时刻）',
        source: { kind: 'moligod', url: BASE + '/api/market/special-ops-snapshot' },
        generatedAt: new Date(soJson.generated_at).toISOString(),
        ttl: soJson.ttl_seconds,
        places: CRAFT_PLACES,
        count: list.length,
        recipes: list,
      };
      writeFileSync(join(DATA, 'moligod', 'special_ops.json'),
                    JSON.stringify(craftOut, null, 1));
      console.log(`    写入 data/moligod/special_ops.json（${list.length} 条配方）`);
    } catch (e) {
      console.error(`    ! 特勤处制造抓取失败（不影响价格）：${e.message}`);
    }
  }

  if (!doGuns) return;

  const mani = await fetchManifest();
  const guns = {};
  const parts = {};
  let ok = 0, fail = 0;
  const list = mani.weapons.map(w => String(w.id));
  for (let i = 0; i < list.length; i++) {
    const gid = list[i];
    process.stdout.write(`\r[属性] ${i + 1}/${list.length}  ${gid}          `);
    try {
      const w = await fetchWeapon(mani.dataVersion, gid);
      const n = normalizeWeapon(w, gid);
      const wm = mani.weapons.find(x => String(x.id) === gid) || {};
      guns[gid] = {
        name: wm.name, categoryCn: wm.categoryCn, subcategory: wm.subcategory,
        grade: wm.grade, icon: wm.iconUrl,
        blackhawkPrice: wm.blackhawkPrice ?? null,
        attrs: n.gunAttrs, attrsBase: n.gunAttrsBase,
        slots: n.slots,
      };
      for (const [pid, rec] of Object.entries(n.parts)) {
        if (!parts[pid] || (!parts[pid].mods.length && rec.mods.length)) parts[pid] = rec;
      }
      ok++;
    } catch (e) {
      fail++;
      console.error(`\n    ! ${gid} 失败: ${e.message}`);
    }
    await new Promise(r => setTimeout(r, 120));
  }
  console.log(`\n    完成 ${ok} 把 / 失败 ${fail} 把，配件 ${Object.keys(parts).length} 个`);

  const out = {
    _note: '数据源 moligod.com gunsmith（仅烽火地带 operations 模式）',
    source: { kind: 'moligod', url: BASE + '/api/gunsmith' },
    dataVersion: mani.dataVersion,
    generatedAt: mani.generatedAt,
    playerMode: 'operations',
    guns, parts,
  };
  writeFileSync(join(DATA, 'moligod', 'guns.json'), JSON.stringify(out, null, 1));
  console.log('    写入 data/moligod/guns.json');
}

main().catch(e => { console.error('失败:', e); process.exit(1); });
