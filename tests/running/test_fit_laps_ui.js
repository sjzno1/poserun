import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { test } from 'node:test';

// r22 逐圈 UI 契约：关态零 DOM 变化（详情响应无 laps_enabled 键 → 一个节点都不建）、
// 开态渲染圈表、缺测显示「—」不插算、配速现算、三主题令牌无硬编码色。
const root = path.join(import.meta.dirname, '..', '..');
const activities = fs.readFileSync(path.join(root, 'static', 'activities.html'), 'utf8');
const running = fs.readFileSync(path.join(root, 'static', 'running.js'), 'utf8');
const themes = fs.readFileSync(path.join(root, 'static', 'themes', 'theme-system.css'), 'utf8');

function makeEl(tag) {
  return {
    tagName: tag, id: '', className: '', attrs: {}, children: [], style: {}, dataset: {},
    hidden: false, _text: '', parent: null,
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return this.attrs[k] ?? null; },
    append(...nodes) { this.children.push(...nodes); nodes.forEach((n) => { if (n && typeof n === 'object') n.parent = this; }); },
    appendChild(n) { this.append(n); return n; },
    insertBefore(n, ref) {
      const i = ref ? this.children.indexOf(ref) : -1;
      if (i < 0) this.children.push(n); else this.children.splice(i, 0, n);
      if (n && typeof n === 'object') n.parent = this;
    },
    replaceChildren(...nodes) { this.children = nodes; },
    addEventListener() {}, remove() { if (this.parent) this.parent.children.splice(this.parent.children.indexOf(this), 1); },
    querySelector(sel) { return this.children.find((c) => c && c.className && sel === ':scope > .rm-evidence' && c.className.includes('rm-evidence')) || null; },
    set textContent(v) { this._text = String(v); }, get textContent() { return this._text || ''; },
    classList: { add() {}, remove() {} },
  };
}

function harness(detail) {
  const fields = makeEl('dl'); fields.id = 'activityFields';
  const evidence = makeEl('p'); evidence.className = 'rm-evidence';
  const host = makeEl('section'); host.id = 'activityDetail'; host.hidden = true;
  host.append(makeEl('h2'), fields, evidence);
  const els = { activityFields: fields, activityDetail: host };
  const sandbox = {
    module: { exports: {} }, console,
    authToken: 'synthetic-token', authUser: { id: 1, role: 'runner' },
    location: { hash: '#1', href: '', reload() {} },
    document: {
      getElementById: (id) => (id === 'activityLaps' ? (host.children.find((c) => c && c.id === 'activityLaps') || null) : (els[id] || null)),
      createElement: makeEl,
      createTextNode: (t) => ({ text: t }),
      documentElement: { setAttribute() {}, getAttribute: () => 'clarion' },
      addEventListener() {},
    },
    window: { addEventListener() {}, PAGE: 'activities', location: { reload() {} } },
    localStorage: { getItem: () => 'synthetic-token', setItem() {}, removeItem() {} },
    apiFetch: async () => ({ ok: true, status: 200, json: async () => detail }),
    setTimeout, clearTimeout, setInterval: () => 0, clearInterval() {},
  };
  sandbox.window.localStorage = sandbox.localStorage;
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(new URL('../../static/common.js',import.meta.url),'utf8').match(/function rmLocalTime[^]*?\n}/)[0], sandbox);
  vm.runInContext(running, sandbox, { filename: 'running.js' });
  return { sandbox, host, fields, els };
}

const ACTIVITY = { id: 1, start_time: '2026-11-17T00:00:00+00:00', sport: 'running', distance_m: 5000,
  duration_s: 1800, avg_hr: 145, source: 'fit', file_sha256: 'abc' };
const LAPS = [
  { lap_index: 0, start_time: '2026-11-17T00:00:00+00:00', distance_m: 1000, duration_s: 300, avg_hr: 150 },
  { lap_index: 1, start_time: '2026-11-17T00:05:00+00:00', distance_m: 1000, duration_s: null, avg_hr: null },
  { lap_index: 2, start_time: null, distance_m: null, duration_s: 280, avg_hr: 160 },
];

// ---------- 关态零变化 ----------

test('关态（详情无 laps_enabled 键）：rmRenderLaps 不建任何节点，活动详情子元素一字未动', () => {
  const { sandbox, host } = harness({ activity: ACTIVITY, laps: [] });   // 基线响应形状
  const before = host.children.slice();
  const out = sandbox.rmRenderLaps({ activity: ACTIVITY, laps: [] });
  assert.equal(out, null, '关态不返回面板');
  assert.equal(host.children.length, before.length, '关态零 DOM 变化');
  assert.ok(!host.children.some((c) => c && c.id === 'activityLaps'), '不得出现 #activityLaps');
});

test('关态但有圈数据（TCX 基线行为）：仍不渲染——门控只看旗标，不看数据', () => {
  const { sandbox, host } = harness({});
  sandbox.rmRenderLaps({ activity: ACTIVITY, laps: LAPS });   // 无 laps_enabled
  assert.ok(!host.children.some((c) => c && c.id === 'activityLaps'));
});

// ---------- 开态渲染 ----------

test('开态：rmDetail 全链路渲染圈表，行数与列序＝源数据顺序', async () => {
  const { sandbox, host } = harness({ activity: ACTIVITY, laps: LAPS, laps_enabled: true });
  await sandbox.rmDetail();
  const panel = host.children.find((c) => c && c.id === 'activityLaps');
  assert.ok(panel, '开态须有 #activityLaps');
  assert.equal(panel.children[0].textContent, '逐圈（Lap）');
  const table = panel.children.find((c) => c && c.className === 'rm-laps-table');
  assert.ok(table, '须有圈表');
  const head = table.children.find((c) => c.tagName === 'thead');
  assert.deepEqual(head.children[0].children.map((th) => th.textContent),
    ['圈序号', '开始时间', '距离（m）', '时长（s）', '配速', '平均心率（bpm）']);
  const body = table.children.find((c) => c.tagName === 'tbody');
  assert.equal(body.children.length, 3, '三圈三行（保序，不按距离/时间排序）');
  assert.deepEqual(body.children.map((tr) => tr.children[0].textContent), ['0', '1', '2']);
  assert.equal(table.children[0].textContent, '3 圈 · 设备 Lap 记录原样 · 未核验 · 不评分');
});

test('开态：圈值逐格等于源数据（不经服务端改写），配速现算', () => {
  const { sandbox } = harness({});
  const panel = sandbox.rmLapsPanelDom(LAPS);
  const body = panel.children.find((c) => c.className === 'rm-laps-table')
    .children.find((c) => c.tagName === 'tbody');
  assert.deepEqual(body.children[0].children.map((td) => td.textContent),
    ['0', '11-17 周二 08:00', '1000', '300', '5′00″/km', '150']);
});

test('缺测诚实：无距离/无时长/无心率显示「—」，绝不用 0 或邻近圈插算', () => {
  const { sandbox } = harness({});
  const panel = sandbox.rmLapsPanelDom(LAPS);
  const rows = panel.children.find((c) => c.className === 'rm-laps-table')
    .children.find((c) => c.tagName === 'tbody').children;
  assert.deepEqual(rows[1].children.map((td) => td.textContent),
    ['1', '11-17 周二 08:05', '1000', '—', '—', '—'], '缺时长 → 时长/配速皆「—」');
  assert.deepEqual(rows[2].children.map((td) => td.textContent),
    ['2', '—', '—', '280', '—', '160'], '缺距离 → 配速「—」（不做推算）');
  assert.equal(sandbox.rmLapPaceText({ distance_m: null, duration_s: 300 }), '—');
  assert.equal(sandbox.rmLapPaceText({ distance_m: 0, duration_s: 300 }), '—', '0 距离不做除零');
  assert.equal(sandbox.rmLapPaceText(null), '—');
});

test('空态：开态但无圈 → 明示「重新导入后可见」，不留空白表', () => {
  const { sandbox } = harness({});
  const panel = sandbox.rmLapsPanelDom([]);
  assert.equal(panel.children.length, 2, '标题＋空态说明');
  const note = panel.children.find((c) => c.id === 'activityLapsEmpty');
  assert.equal(note.className, 'rm-note');
  assert.match(note.textContent, /暂无逐圈记录/);
  assert.match(note.textContent, /重新导入/);
});

test('重渲染幂等：连续两次 rmRenderLaps 只保留一张表（不叠加）', () => {
  const { sandbox, host } = harness({});
  const detail = { activity: ACTIVITY, laps: LAPS, laps_enabled: true };
  sandbox.rmRenderLaps(detail);
  sandbox.rmRenderLaps(detail);
  const panels = host.children.filter((c) => c && c.id === 'activityLaps');
  assert.equal(panels.length, 1);
});

// ---------- 安全与主题 ----------

test('圈表段：一律 textContent，无 innerHTML / 无字符串拼 HTML', () => {
  const start = running.indexOf('const RM_LAP_COLUMNS');
  const end = running.indexOf('async function rmDashboard');
  assert.ok(start > 0 && end > start, '须含逐圈段');
  const code = running.slice(start, end);
  assert.doesNotMatch(code, /innerHTML|outerHTML|insertAdjacentHTML|document\.write/, '禁 innerHTML');
});

test('activities.html 圈表样式只用主题令牌，无硬编码色值', () => {
  const style = activities.match(/<style>[\s\S]*?<\/style>/)?.[0] ?? '';
  const block = style.split('\n').filter((line) => line.includes('#activityLaps')).join('\n');
  assert.ok(block, '须含 #activityLaps 样式');
  assert.doesNotMatch(block, /#[0-9a-fA-F]{3,8}\b/, '禁止硬编码色值');
  assert.doesNotMatch(block, /\brgba?\(/, '禁止字面 rgb/rgba');
  for (const token of ['--ink', '--muted', '--line']) {
    assert.match(block, new RegExp('var\\(' + token + '\\)'), '须用令牌 ' + token);
  }
  assert.match(block, /tabular-nums/, '数字用等宽数字');
});

test('三主题（clarion/nightlab/fieldnote）均定义所用令牌', () => {
  const raw = (activities.match(/#activityLaps[^}]*\}/g) || []).join(' ')
    .match(/var\(\s*(--[a-z-]+)/g) || [];
  const used = [...new Set(raw.map((m) => m.replace(/var\(\s*/, '')))];
  assert.ok(used.length >= 3, '至少用到三个令牌');
  for (const theme of ['clarion', 'nightlab', 'fieldnote']) {
    const decl = themes.split('\n').find((l) => l.includes('data-theme=' + theme) || (theme === 'clarion' && l.startsWith(':root')));
    assert.ok(decl, '缺主题 ' + theme);
    for (const token of used) assert.ok(decl.includes(token + ':'), theme + ' 缺令牌 ' + token);
  }
});
