// P3 切片⑩ 专业界面整理·周报信息层级＋无障碍一致性（bounded 首刀）UI 契约（node --test）。AGPL-3.0
// 锁定：weekly-report.html 挂载点/接线/零外链/三主题 token 样式、纯函数（距离/指标/图表条/图注，独立期望值）、
// vm DOM 渲染（h1→h2→h3 不跳级、关键指标先于明细、数值单位邻接、活动列表语义化、图表 role=img＋figcaption、
// 缺测不连线、空周暂无记录、键盘原生可达、时区偏好持久机制不变）。
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.join(__dirname, '..', '..');
const read = (p) => fs.readFileSync(path.join(ROOT, p), 'utf8');

const html = read('running/weekly-report.html');
const running = read('static/running.js');
const themeCss = read('static/themes/theme-system.css');

// ---------- 页面接线与离线 ----------

test('weekly-report.html 接线：PAGE=weekly、挂载点齐全、running.js 加载', () => {
  assert.match(html, /<html lang="zh-CN"/);
  assert.match(html, /name="viewport"/);
  assert.match(html, /window\.PAGE\s*=\s*'weekly'/);
  assert.match(html, /src="\/running\.js"/);
  for (const id of ['weekZone', 'reportWeeks', 'weekChart', 'runningStatus', 'statsNav']) {
    assert.ok(html.includes(`id="${id}"`), `缺少挂载点 #${id}`);
  }
  assert.match(html, /id="runningStatus"[^>]*|role="status"/);
});

test('weekly-report.html 零外链（离线可渲染）', () => {
  const ext = [...html.matchAll(/https?:\/\/[^\s"']+/g)].map(m => m[0]);
  assert.deepEqual(ext, []);
  assert.doesNotMatch(html, /@import/);
});

test('周报页样式只引用三主题共有 token，无硬编码颜色；窄屏媒体查询；全局焦点可见', () => {
  const style = (html.match(/<style>([\s\S]*?)<\/style>/) || [])[1] || '';
  assert.ok(style.length > 0, 'weekly-report.html 须有呈现层样式块');
  const used = [...new Set([...style.matchAll(/var\((--[a-z0-9-]+)/g)].map(m => m[1]))];
  assert.ok(used.length >= 3, '应使用主题 token 而非硬编码颜色');
  for (const theme of ['clarion', 'nightlab', 'fieldnote']) {
    const block = themeCss.split(`html[data-theme=${theme}]`)[1].split('}')[0];
    for (const token of used) {
      assert.ok(block.includes(token + ':'), `${theme} 缺少 ${token}`);
    }
  }
  assert.doesNotMatch(style, /#[0-9a-fA-F]{3,8}\b/, '页内样式不得硬编码颜色');
  assert.match(style, /@media\s*\(max-width/, '窄屏适配');
  assert.match(style, /white-space:\s*nowrap/, '单位邻接不拆行');
  assert.match(style, /font-variant-numeric:\s*tabular-nums/, '数值等宽对齐');
  assert.match(themeCss, /:focus-visible\{outline/, '全局键盘焦点可见（既有机制不改）');
});

test('running.js 周报段：无 innerHTML、会话守卫保留、node 可测缝导出周报助手', () => {
  const marker = running.indexOf('async function rmWeekly');
  assert.ok(marker > 0);
  const code = running.slice(marker, running.indexOf('/* 训练统计仪表盘'));
  assert.doesNotMatch(code, /innerHTML/, '一律 textContent/ createElement，禁止 innerHTML');
  assert.match(code, /rmAPI\('\/weekly-report\?timezone='/);
  assert.match(code, /localStorage\.setItem\(rmZoneKey\(\),\s*select\.value\)/, '时区偏好持久机制不变');
  for (const fn of ['weeklyDistanceText', 'weeklyMetricsRows', 'weeklyActivityDistance',
    'weeklyChartBars', 'weeklyChartCaption', 'weeklyChartDom', 'weeklyPanelDom', 'rmWeekly']) {
    assert.match(running, new RegExp(`module\\.exports[\\s\\S]*\\b${fn}\\b`), `module.exports 缺少 ${fn}`);
  }
});

// ---------- vm 沙箱（真实 running.js，DOM 边界双） ----------

function makeEl(tag) {
  const el = {
    tagName: tag, attrs: {}, children: [], style: {}, dataset: {},
    value: '', hidden: false, scope: '', href: '',
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return this.attrs[k] ?? null; },
    append(...nodes) { this.children.push(...nodes); },
    appendChild(n) { this.children.push(n); return n; },
    replaceChildren(...nodes) { this.children = nodes; },
    addEventListener() {}, remove() {},
    _walk(pred, out) { (this.children || []).forEach(c => { if (pred(c)) out.push(c); c._walk(pred, out); }); },
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
    querySelectorAll(sel) {
      const byId = sel.startsWith('#'), byClass = sel.startsWith('.');
      const key = sel.replace(/^[.#]/, '');
      const out = [];
      this._walk(c => (byId ? c.id === key
        : byClass ? (c.className || '').split(/\s+/).includes(key)
        : c.tagName === sel), out);
      return out;
    },
    set textContent(v) { this._text = String(v); this.children = []; },
    get textContent() {
      if (this._text != null && !this.children.length) return this._text;
      return (this._text || '') + this.children.map(c => c.textContent || '').join('');
    },
    classList: { add() {}, remove() {} },
  };
  if (tag === 'select') {
    Object.defineProperty(el, 'value', {
      get() { const o = this.children.find(c => c.selected); return o ? o.value : this._value || ''; },
      set(v) { this._value = v; this.children.forEach(c => { c.selected = (c.value === v); }); },
    });
  }
  return el;
}

function loadWeekly(payload, opts) {
  opts = opts || {};
  const ids = {};
  for (const id of ['weekZone', 'reportWeeks', 'weekChart', 'runningStatus', 'statsNav']) {
    ids[id] = makeEl(id === 'weekZone' ? 'select' : (id === 'runningStatus' || id === 'statsNav' ? 'p' : 'div'));
    ids[id].id = id;
  }
  const zoneValues = new Map();
  const sandbox = {
    module: { exports: {} },
    console,
    authToken: 'synthetic-token',
    authUser: { id: 7 },
    window: { addEventListener() {}, PAGE: 'weekly', location: { reload() {} } },
    document: {
      getElementById: (id) => ids[id] || null,
      createElement: makeEl,
      createElementNS: (ns, tag) => makeEl(tag),
      createTextNode: (t) => ({ text: t, children: [], className: '', _walk() {}, textContent: t }),
      querySelector: () => null,
      documentElement: { dataset: {} },
      addEventListener() {},
    },
    localStorage: {
      getItem: (k) => (k === 'poserun_token' ? 'synthetic-token' : zoneValues.get(k)),
      setItem: (k, v) => zoneValues.set(k, v),
      removeItem() {},
    },
    location: { href: '', reload() {} },
    apiFetch: async () => ({ ok: true, status: 200, json: async () => payload }),
    setTimeout, clearTimeout, setInterval: () => 0, clearInterval() {},
  };
  sandbox.window.localStorage = sandbox.localStorage;
  vm.createContext(sandbox);
  vm.runInContext(running, sandbox, { filename: 'running.js' });
  return { exports: sandbox.module.exports, ids, sandbox, zoneValues };
}

function reportPayload(opts) {
  opts = opts || {};
  const act = (id, dist, dur) => ({ id, source: 'fit', start_time: '2026-11-17T01:00:00+00:00', distance_m: dist, duration_s: dur });
  const current = opts.missing
    ? { start: '2026-11-16T00:00:00+08:00', end: '2026-11-23T00:00:00+08:00', count: 1, distance_km: null, duration_s: 1800, pace_s_km: null, activities: [act(1, null, 1800)] }
    : Object.assign({ start: '2026-11-16T00:00:00+08:00', end: '2026-11-23T00:00:00+08:00', count: 2, distance_km: 17.34, duration_s: 5100, pace_s_km: 294.1, activities: [act(1, 12340, 3600), act(2, 5000, 1500)] },
      opts.paired ? { pace_sample_count: 2 } : {});
  const previous = opts.emptyPrevious
    ? { start: '2026-11-09T00:00:00+08:00', end: '2026-11-16T00:00:00+08:00', count: 0, distance_km: null, duration_s: null, pace_s_km: null, activities: [] }
    : { start: '2026-11-09T00:00:00+08:00', end: '2026-11-16T00:00:00+08:00', count: 1, distance_km: 8, duration_s: 2400, pace_s_km: 300, activities: [act(3, 8000, 2400)] };
  return { timezone: 'Asia/Shanghai', current, previous, training_stats_enabled: true };
}

// ---------- 纯函数（独立期望值，不重算实现） ----------

test('纯函数 weeklyDistanceText：两位小数＋单位邻接；缺测不补零', () => {
  const M = loadWeekly(reportPayload()).exports;
  assert.equal(M.weeklyDistanceText({ distance_km: 12.34 }), '12.34 km');
  assert.equal(M.weeklyDistanceText({ distance_km: 8 }), '8.00 km');
  assert.equal(M.weeklyDistanceText({ distance_km: 0 }), '0.00 km');
  assert.equal(M.weeklyDistanceText({ distance_km: null }), '距离缺测，暂不合计');
});

test('纯函数 weeklyMetricsRows：次数/时长/均配，缺测文案独立期望', () => {
  const M = loadWeekly(reportPayload()).exports;
  assert.deepEqual(M.weeklyMetricsRows({ count: 2, duration_s: 5100, pace_s_km: 294.1 }), [
    { label: '次数', text: '2 次' },
    { label: '时长', text: '1 时 25 分' },
    { label: '均配', text: '4′54″/km' },
  ]);
  assert.deepEqual(M.weeklyMetricsRows({ count: 1, duration_s: 3600, pace_s_km: 300 }), [
    { label: '次数', text: '1 次' },
    { label: '时长', text: '1 时 0 分' },
    { label: '均配', text: '5′00″/km' },
  ]);
  assert.deepEqual(M.weeklyMetricsRows({ count: 1, duration_s: null, pace_s_km: null }), [
    { label: '次数', text: '1 次' },
    { label: '时长', text: '时长缺测' },
    { label: '均配', text: '缺测' },
  ]);
});

// 配对均配呈现（WEEKLY_PAIRED_PACE_ENABLED 开时 API 附 pace_sample_count）：
// 纯呈现层——数值口径不变，样本数仅作来源注记；旗标关（字段缺省）逐字节原行为。
test('纯函数 weeklyPaceText：默认关逐字节原行为；开时附样本数注记；缺测不变', () => {
  const M = loadWeekly(reportPayload()).exports;
  // 旗标关：无 pace_sample_count 字段 → 与旧实现完全一致
  assert.equal(M.weeklyPaceText({ pace_s_km: 294.1 }), '4′54″/km');
  assert.equal(M.weeklyPaceText({ pace_s_km: null }), '缺测');
  assert.equal(M.weeklyPaceText({ pace_s_km: null, pace_sample_count: 0 }), '缺测');
  // 旗标开：样本数注记（有效 n/count 次），配速数值不变
  assert.equal(M.weeklyPaceText({ pace_s_km: 294.1, pace_sample_count: 2, count: 3 }),
    '4′54″/km（有效 2/3 次）');
  assert.equal(M.weeklyPaceText({ pace_s_km: 300, pace_sample_count: 1, count: 1 }),
    '5′00″/km（有效 1/1 次）');
  // weeklyMetricsRows 接入：开时均配行带注记，关时不带
  assert.equal(M.weeklyMetricsRows({ count: 3, duration_s: 5100, pace_s_km: 294.1, pace_sample_count: 2 })[2].text,
    '4′54″/km（有效 2/3 次）');
  assert.equal(M.weeklyMetricsRows({ count: 3, duration_s: 5100, pace_s_km: 294.1 })[2].text,
    '4′54″/km');
});

test('纯函数 weeklyActivityDistance / weeklyChartBars / weeklyChartCaption', () => {
  const M = loadWeekly(reportPayload()).exports;
  assert.equal(M.weeklyActivityDistance({ distance_m: 12340 }), '12.34 km');
  assert.equal(M.weeklyActivityDistance({ distance_m: null }), '距离缺测');
  const report = reportPayload();
  assert.deepEqual(M.weeklyChartBars(report), [
    { label: '本周', value: 17.34, note: '缺测' },
    { label: '上周', value: 8, note: '缺测' },
  ]);
  assert.equal(M.weeklyChartCaption(report),
    '两周距离对比：本周 17.34 km，上周 8.00 km。仅按周合计，缺测不补零、不连线。');
  const missing = reportPayload({ missing: true, emptyPrevious: true });
  assert.deepEqual(M.weeklyChartBars(missing), [
    { label: '本周', value: null, note: '缺测' },
    { label: '上周', value: null, note: '暂无记录' },
  ]);
  assert.equal(M.weeklyChartCaption(missing),
    '两周距离对比：本周 距离缺测，上周 暂无记录。仅按周合计，缺测不补零、不连线。');
});

// ---------- DOM 渲染契约 ----------

function headings(root) {
  const out = [];
  root._walk(c => /^h[1-6]$/.test(c.tagName || ''), out);
  return out;
}

test('rmWeekly 渲染：h2 周标题→h3 关键指标→h3 活动明细，关键指标先于明细，无跳级', async () => {
  const h = loadWeekly(reportPayload());
  await h.sandbox.rmWeekly();
  const root = h.ids.reportWeeks;
  assert.equal(root.children.length, 2, '本周/上周两个分区');
  for (const [i, title] of [[0, '本周'], [1, '上周']]) {
    const panel = root.children[i];
    assert.equal(panel.tagName, 'section');
    const hs = headings(panel);
    assert.deepEqual(hs.map(x => x.tagName), ['h2', 'h3', 'h3'], 'h2→h3 不跳级');
    assert.deepEqual(hs.map(x => x.textContent), [title, '关键指标', '活动明细']);
    // 关键指标（距离＋指标表）在活动明细列表之前
    const dist = panel.querySelector('.week-distance');
    const table = panel.querySelector('.week-metrics');
    const list = panel.querySelector('.week-activities');
    assert.ok(dist && table && list);
    const kids = panel.children;
    assert.ok(kids.indexOf(dist) < kids.indexOf(list), '关键指标先于明细');
    assert.ok(kids.indexOf(table) < kids.indexOf(list));
  }
  // 页级 heading 序列（h1 在 HTML）：1,2(图表),2(本周),3,3,2(上周),3,3 不跳级
  const chartHs = headings(h.ids.weekChart).map(x => x.tagName);
  assert.deepEqual(chartHs, ['h2']);
  const levels = ['h1', ...chartHs, ...root.children.flatMap(p => headings(p).map(x => x.tagName))].map(t => Number(t[1]));
  for (let i = 1; i < levels.length; i++) {
    assert.ok(levels[i] <= levels[i - 1] + 1, `heading 跳级：${levels}`);
  }
});

test('rmWeekly 渲染：数值单位邻接（单文本节点）、指标表右对齐列、活动语义化列表', async () => {
  const h = loadWeekly(reportPayload());
  await h.sandbox.rmWeekly();
  const panel = h.ids.reportWeeks.children[0];
  const dist = panel.querySelector('.week-distance');
  assert.equal(dist.textContent, '17.34 km');
  assert.equal(dist.children.length, 0, '数值＋单位须为单文本节点，不拆行');
  assert.match(dist.className, /rm-number/);
  const table = panel.querySelector('.week-metrics');
  assert.equal(table.tagName, 'table');
  const rows = table.querySelectorAll('tr');
  assert.equal(rows.length, 3);
  assert.deepEqual(rows.map(r => r.children[0].textContent), ['次数', '时长', '均配']);
  assert.deepEqual(rows.map(r => r.children[1].textContent), ['2 次', '1 时 25 分', '4′54″/km']);
  rows.forEach(r => {
    assert.equal(r.children[0].tagName, 'th');
    assert.equal(r.children[0].scope, 'row');
    assert.equal(r.children[1].tagName, 'td');
    assert.match(r.children[1].className, /num/);
    assert.equal(r.children[1].children.length, 0, '指标值单文本节点');
  });
  const list = panel.querySelector('.week-activities');
  assert.equal(list.tagName, 'ul');
  const items = list.querySelectorAll('li');
  assert.equal(items.length, 2);
  const links = list.querySelectorAll('a');
  assert.equal(links.length, 2);
  assert.equal(links[0].href, '/activities.html#1');
  assert.equal(links[1].href, '/activities.html#2');
  assert.match(links[0].textContent, /活动 #1 · FIT 导入 · 未核验/);
  assert.match(links[0].textContent, /12\.34 km/);
  // 键盘可达：原生 a[href]，无 tabindex 陷阱、无 div 点击
  list._walk(c => assert.ok(!('tabindex' in (c.attrs || {})), '不得设置 tabindex'), []);
});

test('rmWeekly 渲染：图表 figure＋role=img aria-label＋figcaption；缺测不画柱不连线', async () => {
  const h = loadWeekly(reportPayload());
  await h.sandbox.rmWeekly();
  const chart = h.ids.weekChart;
  const fig = chart.querySelector('figure');
  assert.ok(fig, '图表须包在 figure 内');
  const svg = fig.querySelector('svg');
  assert.ok(svg);
  assert.equal(svg.attrs.role, 'img');
  assert.equal(svg.attrs['aria-label'], '本周：17.34 km；上周：8.00 km');
  const cap = fig.querySelector('figcaption');
  assert.equal(cap.textContent, '两周距离对比：本周 17.34 km，上周 8.00 km。仅按周合计，缺测不补零、不连线。');
  const rects = svg.querySelectorAll('rect');
  assert.equal(rects.length, 2, '两周各一柱');
  // 不连线：无 polyline/path；唯一 line 为水平基线（装饰轴，非数据连线）
  assert.equal(svg.querySelectorAll('polyline').length, 0);
  assert.equal(svg.querySelectorAll('path').length, 0);
  const lines = svg.querySelectorAll('line');
  assert.equal(lines.length, 1);
  assert.equal(lines[0].attrs.y1, lines[0].attrs.y2, '基线水平，非数据连线');
});

test('rmWeekly 渲染：空周暂无记录；缺测周不补零、图表断柱＋文字替代', async () => {
  const h = loadWeekly(reportPayload({ missing: true, emptyPrevious: true }));
  await h.sandbox.rmWeekly();
  const [cur, prev] = h.ids.reportWeeks.children;
  assert.equal(cur.querySelector('.week-distance').textContent, '距离缺测，暂不合计');
  assert.match(cur.querySelector('.week-distance').className, /week-distance-missing/, '缺测文案允许换行');
  const rows = cur.querySelector('.week-metrics').querySelectorAll('tr');
  assert.deepEqual(rows.map(r => r.children[1].textContent), ['1 次', '30 分', '缺测']);
  assert.equal(prev.textContent.includes('暂无记录'), true);
  assert.equal(prev.querySelector('.week-metrics'), null, '空周不渲染指标表');
  assert.equal(prev.querySelectorAll('a').length, 0);
  const svg = h.ids.weekChart.querySelector('svg');
  assert.equal(svg.querySelectorAll('rect').length, 0, '缺测/空周不画柱（不连线插值）');
  assert.equal(svg.attrs['aria-label'], '本周：缺测；上周：暂无记录');
  const notes = svg.querySelectorAll('text').map(t => t.textContent);
  assert.ok(notes.includes('缺测') && notes.includes('暂无记录'), '缺口处有文字说明');
});

// 配对均配端到端（vm 真实 running.js）：WEEKLY_PAIRED_PACE_ENABLED 开时 /weekly-report
// 响应带 pace_sample_count → 本周均配行附样本数注记；上周（0 有效样本）仍「缺测」；
// 旗标关（字段缺省）时逐字节原行为（上一条渲染测试已锁定 '4′54″/km'）。
test('rmWeekly 渲染：配对均配开时均配行附样本数注记，缺测周不变', async () => {
  const h = loadWeekly(reportPayload({ paired: true }));
  await h.sandbox.rmWeekly();
  const [cur, prev] = h.ids.reportWeeks.children;
  const paceRow = cur.querySelector('.week-metrics').querySelectorAll('tr')[2];
  assert.equal(paceRow.children[1].textContent, '4′54″/km（有效 2/2 次）');
  const prevPace = prev.querySelector('.week-metrics').querySelectorAll('tr')[2];
  assert.equal(prevPace.children[1].textContent, '5′00″/km', '上周无 pace_sample_count 字段 → 原行为');
});

test('rmWeekly：时区选择持久化机制不变（localStorage running.week-zone.<uid>）', async () => {
  const h = loadWeekly(reportPayload());
  await h.sandbox.rmWeekly();
  assert.equal(h.ids.weekZone.value, 'Asia/Shanghai');
  h.ids.weekZone.value = 'UTC';
  await h.ids.weekZone.onchange();
  assert.equal(h.zoneValues.get('running.week-zone.7'), 'UTC');
});
