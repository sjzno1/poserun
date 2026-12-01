// P3 缺口批切片⑨ 一周计划草案面板 UI 契约（node --test）。AGPL-3.0
// 锁定：training.html 挂载点与接线（running.js、planMount、onAuthReady 钩子、零新增外链）、
// 三主题 token（无硬编码颜色）、纯函数（day 文案/状态/跑量行/diff 行/周行，独立期望值）、
// 旗标关 404 → 面板不渲染、200 → 真实 DOM 渲染、保存调整交互（PUT 体忠实）。
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.join(__dirname, '..', '..');
const read = (p) => fs.readFileSync(path.join(ROOT, p), 'utf8');

const html = read('static/training.html');
const running = read('static/running.js');
const themeCss = read('static/themes/theme-system.css');

// ---------- 页面接线与离线 ----------

test('training.html 接线：加载 running.js、planMount 挂载点、PAGE=training、onAuthReady 钩子', () => {
  assert.match(html, /<html lang="zh-CN"/);
  assert.match(html, /name="viewport"/);
  assert.match(html, /window\.PAGE\s*=\s*'training'/);
  assert.match(html, /src="\/common\.js"/);
  assert.match(html, /src="\/running\.js"/, '计划面板经 running.js 对接');
  assert.match(html, /id="planMount"/, '面板挂载点存在');
  // 挂载点初始为空（旗标关＝面板不渲染）
  const mount = html.match(/<div id="planMount"[^>]*>([\s\S]*?)<\/div>/);
  assert.ok(mount, 'planMount 须为自闭合空容器');
  assert.equal(mount[1].trim(), '');
  // 页面内联脚本在 onAuthReady 中触发面板加载（rmReady 按 PAGE='training' 分发到 rmPlanPanel）
  const inline = [...html.matchAll(/<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)<\/script>/g)].map(m => m[1]).join('\n');
  assert.match(inline, /function onAuthReady/);
  assert.match(inline, /rmReady/);
  // running.js 必须在内联脚本之前加载（内联 onAuthReady 覆盖 running.js 的同名声明）
  assert.ok(html.indexOf('src="/running.js"') < html.indexOf('function onAuthReady'),
    'running.js 须先于内联 onAuthReady 定义加载');
});

test('training.html 零新增外链（仅既有 bootcdn 字体基线）', () => {
  const ext = [...html.matchAll(/https?:\/\/[^\s"']+/g)].map(m => m[0]);
  assert.deepEqual(ext, ['https://cdn.bootcdn.net/ajax/libs/font-awesome/4.7.0/css/font-awesome.min.css']);
  assert.doesNotMatch(html, /@import/);
});

test('三主题 token：面板样式只引用三主题都定义的变量，无硬编码颜色', () => {
  const style = (html.match(/<style>([\s\S]*?)<\/style>/) || [])[1] || '';
  assert.ok(style.length > 0, 'training.html 须有面板样式块');
  const used = [...new Set([...style.matchAll(/var\((--[a-z0-9-]+)/g)].map(m => m[1]))];
  assert.ok(used.length >= 4, '应使用主题 token 而非硬编码颜色');
  for (const theme of ['clarion', 'nightlab', 'fieldnote']) {
    const block = themeCss.split(`html[data-theme=${theme}]`)[1].split('}')[0];
    for (const token of used) {
      assert.ok(block.includes(token + ':'), `${theme} 缺少 ${token}`);
    }
  }
  assert.doesNotMatch(style, /#[0-9a-fA-F]{3,8}\b/, '面板样式不得硬编码颜色');
  assert.match(style, /:focus-visible/);
  assert.match(style, /@media\s*\(max-width/);
  assert.match(style, /tabular-nums/);
});

test('running.js 计划代码：无 innerHTML、apiFetch 计划 API、no-store、会话守卫', () => {
  const marker = running.indexOf('// ---- 一周计划草案面板');
  const planCode = running.slice(marker);
  assert.ok(marker > 0 && planCode.length > 0, 'running.js 须含计划面板段');
  assert.doesNotMatch(planCode, /innerHTML/, '一律 textContent，禁止 innerHTML');
  assert.match(running, /apiFetch\(['"`]\/api\/running\/plan['"`]/);
  assert.match(running, /cache:\s*['"]no-store['"]/);
  assert.match(running, /poserun_token/, '会话切换守卫');
  assert.match(running, /rmRetired/, 'pagehide 退役守卫');
  assert.match(running, /module\.exports/, 'node 可测缝');
});

// ---------- 纯函数（vm 沙箱加载 running.js） ----------

function loadRunning() {
  const els = [];
  const makeEl = (tag) => {
    const el = {
      tagName: tag, attrs: {}, children: [], style: {}, dataset: {},
      value: '', disabled: false, selected: false,
      setAttribute(k, v) { this.attrs[k] = String(v); },
      getAttribute(k) { return this.attrs[k] ?? null; },
      append(...nodes) { this.children.push(...nodes); },
      appendChild(n) { this.children.push(n); return n; },
      replaceChildren(...nodes) { this.children = nodes; },
      addEventListener() {}, remove() {},
      querySelector(sel) {
        const byId = sel.startsWith('#');
        const key = sel.replace(/^[.#]/, '');
        const walk = (n) => {
          for (const c of (n.children || [])) {
            if (byId ? c.id === key : (c.className || '').split(/\s+/).includes(key)) return c;
            const r = walk(c);
            if (r) return r;
          }
          return null;
        };
        return walk(this);
      },
      set textContent(v) { this._text = String(v); }, get textContent() { return this._text || ''; },
      classList: { add() {}, remove() {} },
    };
    els.push(el);
    if (tag === 'select') {
      Object.defineProperty(el, 'value', {
        get() { const o = this.children.find(c => c.selected); return o ? o.value : ''; },
        set(v) { this.children.forEach(c => { c.selected = (c.value === v); }); },
      });
    }
    return el;
  };
  const mount = makeEl('div');
  mount.id = 'planMount';
  const sandbox = {
    module: { exports: {} },
    console,
    authToken: 'synthetic-token',
    authUser: { id: 1 },
    window: { addEventListener() {}, PAGE: 'training', location: { reload() {} } },
    document: {
      getElementById: (id) => (id === 'planMount' ? mount : null),
      createElement: makeEl,
      createTextNode: (t) => ({ text: t }),
      documentElement: { setAttribute() {}, getAttribute: () => 'clarion' },
      addEventListener() {},
    },
    localStorage: { getItem: () => 'synthetic-token', setItem() {}, removeItem() {} },
    location: { href: '', reload() {} },
    apiFetch: async () => { throw new Error('不应在加载期发请求'); },
    setTimeout, clearTimeout, setInterval: () => 0, clearInterval() {},
  };
  sandbox.window.localStorage = sandbox.localStorage;
  vm.createContext(sandbox);
  vm.runInContext(running, sandbox, { filename: 'running.js' });
  return { exports: sandbox.module.exports, els, mount, sandbox };
}

function statePayload(opts) {
  opts = opts || {};
  return {
    enabled: true,
    saved: opts.saved !== false,
    version: opts.version == null ? null : opts.version,
    status: opts.status || null,
    plan: {
      rule_set_version: 'plan-rules-1',
      disclaimer: '训练参考草案，非医疗建议，需你确认后执行。',
      has_plan: opts.has !== false,
      level: 'balanced',
      week_start: '2026-11-23',
      volume_target_km: opts.target == null ? 42.2 : opts.target,
      base: opts.has === false ? null : { week_start: '2026-11-09', distance_km: 38.4 },
      days: opts.has === false ? [] : [
        { day: 0, date: '2026-11-23', type: 'easy', km: 7.6, text: '轻松跑 7.6 公里' },
        { day: 1, date: '2026-11-24', type: 'quality', km: 5.9, text: '质量课 5.9 公里' },
        { day: 2, date: '2026-11-25', type: 'rest', km: null, text: '休息' },
        { day: 3, date: '2026-11-26', type: 'easy', km: 7.6, text: '轻松跑 7.6 公里' },
        { day: 4, date: '2026-11-27', type: 'quality', km: 5.9, text: '质量课 5.9 公里' },
        { day: 5, date: '2026-11-28', type: 'rest', km: null, text: '休息' },
        { day: 6, date: '2026-11-29', type: 'long', km: 15.2, text: '长距离 15.2 公里' },
      ],
      no_data_text: opts.has === false ? '暂无足够数据，无法生成训练计划草案。' : null,
    },
    diff: opts.diff || [],
    versions: opts.versions || [],
  };
}

test('纯函数 planDayText：固定模板、rest 无数字、未知类型不推断', () => {
  const M = loadRunning().exports;
  assert.equal(M.planDayText('easy', 7.6), '轻松跑 7.6 公里');
  assert.equal(M.planDayText('quality', 5.9), '质量课 5.9 公里');
  assert.equal(M.planDayText('recovery', 3.5), '恢复跑 3.5 公里');
  assert.equal(M.planDayText('long', 15.2), '长距离 15.2 公里');
  assert.equal(M.planDayText('rest', null), '休息');
  assert.equal(M.planDayText('rest', 99), '休息', 'rest 天不带数字');
  assert.equal(M.planDayText('easy', null), '轻松跑', '缺 km 不编数字');
  assert.equal(M.planDayText('bogus', 5), '', '未知类型不推断');
});

test('纯函数 planStatusText：未保存/草稿/已确认三态', () => {
  const M = loadRunning().exports;
  assert.equal(M.planStatusText(null), '草案 · 未保存');
  assert.equal(M.planStatusText({ version: null }), '草案 · 未保存');
  assert.equal(M.planStatusText({ version: 2, status: 'draft' }), '草稿 · 版本 v2');
  assert.equal(M.planStatusText({ version: 3, status: 'confirmed' }), '已确认 · 版本 v3');
});

test('纯函数 planVolumeLine：数字忠实（固定 1/2 位小数）、无数据占位', () => {
  const M = loadRunning().exports;
  assert.equal(M.planVolumeLine(statePayload()),
    '周跑量目标 42.2 公里 · 参考周 2026-11-09 起 38.40 公里');
  assert.equal(M.planVolumeLine(statePayload({ has: false })),
    '暂无足够数据，无法生成训练计划草案。');
  assert.equal(M.planVolumeLine({ plan: { has_plan: false } }),
    '暂无足够数据，无法生成训练计划草案。');
});

test('纯函数 planDiffLines：固定字段名/星期名、类型显示中文标签、确定性', () => {
  const M = loadRunning().exports;
  const diff = [
    { field: 'week_start', from: '2026-11-23', to: '2026-12-07' },
    { field: 'volume_target_km', from: 42.2, to: 40.0 },
    { day: 1, field: 'type', from: 'quality', to: 'easy' },
    { day: 1, field: 'km', from: 5.9, to: 7.0 },
    { day: 3, field: 'text', from: '休息', to: '轻松跑 5.0 公里' },
  ];
  const lines = M.planDiffLines(diff);
  assert.deepEqual(lines, [
    '周起点 2026-11-23 → 2026-12-07',
    '周跑量目标 42.2 公里 → 40.0 公里',
    '周二 类型 质量课 → 轻松跑',
    '周二 距离 5.9 公里 → 7.0 公里',
    '周四 文案 休息 → 轻松跑 5.0 公里',
  ]);
  assert.deepEqual(M.planDiffLines([]), []);
  assert.deepEqual(M.planDiffLines(null), []);
  assert.deepEqual(M.planDiffLines(diff), lines, '确定性');
});

test('纯函数 planWeekRows：7 行描述符、文案忠实、空计划空行', () => {
  const M = loadRunning().exports;
  const rows = M.planWeekRows(statePayload());
  assert.equal(rows.length, 7);
  assert.deepEqual(rows[0], { date: '2026-11-23', type: 'easy', km: 7.6, text: '轻松跑 7.6 公里' });
  assert.deepEqual(rows[2], { date: '2026-11-25', type: 'rest', km: null, text: '休息' });
  assert.equal(M.planWeekRows(statePayload({ has: false })).length, 0);
});

// ---------- 渲染行为（沙箱 DOM double） ----------

test('旗标关（404）：面板不渲染，挂载点保持空', async () => {
  const { mount, sandbox } = loadRunning();
  sandbox.apiFetch = async (url) => {
    assert.equal(url, '/api/running/plan');
    return { status: 404, ok: false, json: async () => ({ error: '训练计划未启用' }) };
  };
  await sandbox.rmPlanPanel();
  assert.equal(mount.children.length, 0, '404 时不得创建任何面板节点');
  assert.equal(mount.querySelector('#planPanel'), null);
});

test('200 有数据：真实 DOM 渲染（面板/7 天行/按钮/免责/跑量行）', async () => {
  const { mount, sandbox } = loadRunning();
  sandbox.apiFetch = async () => ({ status: 200, ok: true, json: async () => statePayload() });
  await sandbox.rmPlanPanel();
  assert.equal(mount.children.length, 1);
  const panel = mount.children[0];
  assert.equal(panel.id, 'planPanel');
  const list = panel.querySelector('.plan-days');
  assert.ok(list, '计划天列表');
  assert.equal(list.children.length, 7);
  assert.ok(panel.querySelector('#planSave'), '保存调整按钮');
  assert.ok(panel.querySelector('#planConfirm'), '确认按钮');
  assert.ok(panel.querySelector('#planUndo'), '撤销按钮');
  const text = JSON.stringify(mount);
  assert.ok(text.includes('训练参考草案，非医疗建议，需你确认后执行。'), '免责文案渲染');
  assert.ok(text.includes('周跑量目标 42.2 公里 · 参考周 2026-11-09 起 38.40 公里'), '跑量行渲染');
  assert.ok(text.includes('轻松跑 7.6 公里'), 'day 文案忠实');
});

test('200 无数据：空态占位、无天行无动作按钮', async () => {
  const { mount, sandbox } = loadRunning();
  sandbox.apiFetch = async () => ({ status: 200, ok: true, json: async () => statePayload({ has: false, saved: false }) });
  await sandbox.rmPlanPanel();
  const panel = mount.children[0];
  assert.equal(panel.id, 'planPanel');
  assert.equal(panel.querySelector('.plan-days'), null);
  assert.equal(panel.querySelector('#planSave'), null);
  assert.ok(JSON.stringify(mount).includes('暂无足够数据，无法生成训练计划草案。'));
});

test('保存调整交互：PUT 体忠实（type/km/模板文案）、重新渲染版本徽标', async () => {
  const { mount, sandbox } = loadRunning();
  const calls = [];
  const putResp = {
    saved: true, version: 1, status: 'draft',
    plan: statePayload({ version: 1 }).plan,
    diff: [], versions: [{ version: 1, status: 'draft', created_at: 'x', confirmed_at: null, deleted: false }],
  };
  sandbox.apiFetch = async (url, opts) => {
    calls.push({ url, method: (opts && opts.method) || 'GET' });
    if (url === '/api/running/plan' && (!opts || !opts.method)) return { status: 200, ok: true, json: async () => statePayload() };
    if (url === '/api/running/plan' && opts && opts.method === 'PUT') {
      calls[calls.length - 1].body = JSON.parse(opts.body);
      return { status: 200, ok: true, json: async () => putResp };
    }
    throw new Error('unexpected ' + url);
  };
  await sandbox.rmPlanPanel();
  const list = mount.children[0].querySelector('.plan-days');
  // 调整 day1：quality→easy，km 6.0
  const day1 = list.children[1];
  day1.querySelector('.plan-type').value = 'easy';
  day1.querySelector('.plan-km').value = '6.0';
  const saveBtn = mount.children[0].querySelector('#planSave');
  await saveBtn.onclick();
  const put = calls.find(c => c.method === 'PUT');
  assert.ok(put, '须发出 PUT');
  assert.equal(put.url, '/api/running/plan');
  assert.equal(put.body.week_start, '2026-11-23');
  assert.equal(put.body.volume_target_km, 42.2);
  assert.equal(put.body.days.length, 7);
  assert.equal(put.body.days[1].type, 'easy');
  assert.equal(put.body.days[1].km, 6.0);
  assert.equal(put.body.days[1].text, '轻松跑 6.0 公里', '文案由固定模板重算');
  assert.equal(put.body.days[2].type, 'rest');
  assert.equal(put.body.days[2].km, null);
  // 重新渲染：徽标为 v1 草稿
  const text = JSON.stringify(mount);
  assert.ok(text.includes('草稿 · 版本 v1'));
});

test('diff 渲染：有 diff 时展示差异列表', async () => {
  const { mount, sandbox } = loadRunning();
  const payload = statePayload({ version: 2, status: 'draft' });
  payload.diff = [{ day: 1, field: 'type', from: 'quality', to: 'easy' }];
  payload.versions = [
    { version: 2, status: 'draft', created_at: 'x', confirmed_at: null, deleted: false },
    { version: 1, status: 'draft', created_at: 'y', confirmed_at: null, deleted: true },
  ];
  sandbox.apiFetch = async () => ({ status: 200, ok: true, json: async () => payload });
  await sandbox.rmPlanPanel();
  const panel = mount.children[0];
  const diffList = panel.querySelector('.plan-diff');
  assert.ok(diffList, '差异列表');
  assert.equal(diffList.children.length, 1);
  assert.equal(diffList.children[0].textContent, '周二 类型 质量课 → 轻松跑');
});
