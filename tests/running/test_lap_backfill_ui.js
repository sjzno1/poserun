import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { test } from 'node:test';

// r23 佳明页补采面板契约（纯 node，零网络）：
// 关态（状态无 lap_backfill 键）＝一个节点都不建、既有节点一字不动，且运行中出现的旧节点被移除；
// 开态＝建出面板（标题/待补文案/按钮/状态行/证据行），按钮点击回报服务端统计，重跑幂等不叠加；
// 全程 createElement/textContent，新增代码零 innerHTML。AGPL-3.0
const root = path.join(import.meta.dirname, '..', '..');
const running = fs.readFileSync(path.join(root, 'static', 'running.js'), 'utf8');
const garminHtml = fs.readFileSync(path.join(root, 'static', 'garmin.html'), 'utf8');

function el(tag, registry) {
  const node = {
    tagName: String(tag).toUpperCase(), attrs: {}, children: [], style: {}, dataset: {},
    hidden: false, _text: '', parent: null, _id: '', get parentNode(){ return this.parent; },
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
    addEventListener() {}, removeEventListener() {},
    remove() { if (this.parent) this.parent.children.splice(this.parent.children.indexOf(this), 1); },
    querySelector() { return null; },
    classList: { add() {}, remove() {}, contains: () => false },
  };
  Object.defineProperty(node, 'id', {
    get() { return this._id; },
    set(v) { this._id = String(v); if (v && registry) registry[String(v)] = this; },
  });
  Object.defineProperty(node, 'textContent', {
    get() { return this._text || ''; },
    set(v) { this._text = String(v); },
  });
  return node;
}

function harness(statusPayload, postPayload) {
  const registry = {};
  const main = el('main', registry);
  const anchor = el('p', registry); anchor.id = 'runningStatus';
  const stateP = el('p', registry); stateP.id = 'garminState';
  main.append(el('h1', registry), stateP, anchor);
  registry.garminKey = el('input', registry);
  registry.garminExpiry = el('input', registry);
  registry.garminSync = el('button', registry);
  let posts = 0;
  const sandbox = {
    module: { exports: {} }, console,
    authToken: 'synthetic-token', authUser: { id: 1, role: 'runner' },
    location: { hash: '', href: '', reload() {} },
    document: {
      getElementById: (id) => registry[id] || null,
      createElement: (tag) => el(tag, registry),
      createTextNode: (t) => ({ text: t }),
      documentElement: { setAttribute() {}, getAttribute: () => 'clarion' },
      addEventListener() {},
    },
    window: { addEventListener() {}, PAGE: 'garmin', location: { reload() {} } },
    localStorage: { getItem: () => 'synthetic-token', setItem() {}, removeItem() {} },
    apiFetch: async (url, opts) => {
      if (opts && opts.method === 'POST') { posts += 1; return postPayload; }
      return { ok: true, status: 200, json: async () => statusPayload };
    },
    setTimeout, clearTimeout, setInterval: () => 0, clearInterval() {},
  };
  vm.createContext(sandbox);
  vm.runInContext(running, sandbox, { filename: 'running.js' });
  return { sandbox, main, anchor, registry, postCount: () => posts };
}

const BASE_STATUS = {
  status: 'connected', mode: 'live', expiry: '2027-06-01', renewal_due: false,
  days_remaining: 200, sync: { status: 'ok', last_run_at: null, error: null },
};
const STATS = { scanned: 20, backfilled: 18, skipped: 1, failed: 1,
  remaining: 73, budget_hit: false, connection_expired: false, notice: '服务端口径。' };

// ---------- 关态：零节点 ----------

test('关态（状态无 lap_backfill 键）：不建任何节点，既有节点一字不动', () => {
  const { sandbox, main, anchor } = harness(BASE_STATUS, STATS);
  const before = main.children.slice();
  const out = sandbox.rmLapBackfillMount({ ...BASE_STATUS }, null, async () => STATS);
  assert.equal(out, null);
  assert.equal(main.children.length, before.length, '关态零 DOM 变化');
  assert.ok(!main.children.some((c) => c && c.id === 'garminLapBackfill'), '不得出现补采面板');
  assert.equal(anchor.parent, main, '锚点位置未变');
});

test('关态：页面里若残留补采节点则被移除（旗标运行中关掉）', () => {
  const on = { ...BASE_STATUS, lap_backfill: { pending: 3, limit_default: 20, limit_max: 50 } };
  const { sandbox, main } = harness(on, STATS);
  sandbox.rmLapBackfillMount(on, null, async () => STATS);
  assert.ok(main.children.some((c) => c && c.id === 'garminLapBackfill'), '开态应建出面板');
  sandbox.rmLapBackfillMount({ ...BASE_STATUS }, null, async () => STATS);
  assert.ok(!main.children.some((c) => c && c.id === 'garminLapBackfill'), '关态须移除面板');
});

test('佳明页 HTML 无补采静态节点（面板只在旗标开时由 JS 建）', () => {
  assert.ok(!/LapBackfill|补齐历史圈数/.test(garminHtml), 'garmin.html 不得写死补采节点');
});

// ---------- 开态：渲染与文案 ----------

test('开态：建出面板（标题/待补文案/按钮/状态行/证据行），按钮可用', () => {
  const info = { pending: 93, limit_default: 20, limit_max: 50 };
  const { sandbox, main } = harness({ ...BASE_STATUS, lap_backfill: info }, STATS);
  const panel = sandbox.rmLapBackfillMount({ ...BASE_STATUS, lap_backfill: info }, null, async () => STATS);
  assert.ok(panel && panel.id === 'garminLapBackfill');
  assert.equal(panel.tagName, 'SECTION');
  assert.equal(main.children.indexOf(panel), main.children.length - 2, '插在 #runningStatus 之前');
  const [h2, pending, button, statusP, evidence] = panel.children;
  assert.equal(h2.textContent, '补齐历史圈数');
  assert.match(pending.textContent, /93 条/);
  assert.match(pending.textContent, /每批默认 20 条（可调上限 50），可多次点击续跑/);
  assert.equal(button.tagName, 'BUTTON');
  assert.equal(button.textContent, '补齐历史圈数');
  assert.equal(statusP.getAttribute('role'), 'status');
  assert.equal(statusP.textContent, '尚未运行补采。');
  assert.match(evidence.textContent, /只补缺失圈、不覆盖已有/);
  assert.match(evidence.textContent, /每日 100 次调用预算/);
  assert.match(evidence.textContent, /不插算/);
  assert.match(evidence.textContent, /不评分/);
});

test('待补文案边界：零待补/未知不造假数', () => {
  const { sandbox } = harness(BASE_STATUS, STATS);
  assert.match(sandbox.rmLapBackfillPendingText({ pending: 0 }), /当前没有缺圈/);
  assert.match(sandbox.rmLapBackfillPendingText({}), /待补活动数未知/);
  assert.match(sandbox.rmLapBackfillPendingText({ pending: null }), /待补活动数未知/);
});

test('进度回报＝服务端统计原文（不换算、不推断、不评分）', () => {
  const { sandbox } = harness(BASE_STATUS, STATS);
  const line = sandbox.rmLapBackfillText(STATS);
  assert.match(line, /本批扫描 20 条/);
  assert.match(line, /补上圈数 18 条/);
  assert.match(line, /跳过 1 条/);
  assert.match(line, /失败 1 条/);
  assert.match(line, /仍缺 73 条/);
  assert.match(line, /可再次点击补下一批/);
  assert.match(line, /服务端口径。/);
  assert.ok(!/预测|评分|建议/.test(line), '前端不得加工结论');
});

test('预算耗尽/连接失效两类干净停止各有独立文案', () => {
  const { sandbox } = harness(BASE_STATUS, STATS);
  assert.match(sandbox.rmLapBackfillText({ ...STATS, budget_hit: true, scanned: 1, backfilled: 1,
    skipped: 0, failed: 0 }), /今日佳明调用预算已用尽/);
  assert.match(sandbox.rmLapBackfillText({ ...STATS, connection_expired: true, failed: 1 }),
    /佳明连接已失效/);
  assert.match(sandbox.rmLapBackfillText({ ...STATS, remaining: 0, failed: 0, scanned: 1,
    backfilled: 1, skipped: 0 }), /历史圈数已补齐/);
  assert.equal(sandbox.rmLapBackfillText({ scanned: 0, backfilled: 0, skipped: 0, failed: 0,
    remaining: 3 }), '本批扫描 0 条 · 补上圈数 0 条 · 跳过 0 条 · 仍缺 3 条',
    '零扫描批不编造续跑提示');
});

test('按钮点击：只发一次补采请求并把服务端统计写进状态行', async () => {
  const info = { pending: 20, limit_default: 20, limit_max: 50 };
  const { sandbox } = harness({ ...BASE_STATUS, lap_backfill: info }, STATS);
  let calls = 0, refreshes = 0;
  const run = async () => { calls += 1; return STATS; };
  const panel = sandbox.rmLapBackfillMount({ ...BASE_STATUS, lap_backfill: info },
    async () => { refreshes += 1; }, run);
  const button = panel.children[2];
  await button.onclick({ target: button });
  assert.equal(calls, 1, '一次点击＝一次补采请求');
  assert.equal(refreshes, 1, '跑完刷新状态（待补数同步）');
  assert.equal(button.disabled, false, '结束后按钮重新可用');
  assert.equal(sandbox.document.getElementById('garminLapBackfillStatus').textContent,
    sandbox.rmLapBackfillText(STATS), '状态行＝服务端统计文案');
});

test('补采报错：状态行显示服务端文案，按钮恢复可用', async () => {
  const info = { pending: 5 };
  const { sandbox } = harness({ ...BASE_STATUS, lap_backfill: info }, null);
  const panel = sandbox.rmLapBackfillMount({ ...BASE_STATUS, lap_backfill: info }, null,
    async () => { throw new Error('今日佳明调用预算已用尽（100 次/天），请明天再试'); });
  const button = panel.children[2];
  await button.onclick({ target: button });
  assert.match(sandbox.document.getElementById('garminLapBackfillStatus').textContent, /预算已用尽/);
  assert.equal(button.disabled, false);
});

test('缺字段/非数字统计：不造假数，回显状态未知', () => {
  const { sandbox } = harness(BASE_STATUS, null);
  assert.equal(sandbox.rmLapBackfillText({}), '补采未完成；状态未知。');
  assert.equal(sandbox.rmLapBackfillText(null), '补采未完成；状态未知。');
  assert.equal(sandbox.rmLapBackfillText({ scanned: 'x', backfilled: 1, remaining: 1 }),
    '补采未完成；状态未知。');
});

test('重跑幂等：已存在面板时只更新待补文案，节点不叠加', () => {
  const info = { pending: 20, limit_default: 20, limit_max: 50 };
  const { sandbox, main } = harness({ ...BASE_STATUS, lap_backfill: info }, STATS);
  const first = sandbox.rmLapBackfillMount({ ...BASE_STATUS, lap_backfill: info }, null, async () => STATS);
  const countBefore = main.children.length;
  const second = sandbox.rmLapBackfillMount({ ...BASE_STATUS, lap_backfill: { pending: 3 } },
    null, async () => STATS);
  assert.equal(second, first, '复用同一节点');
  assert.equal(main.children.length, countBefore, '节点不叠加');
  assert.match(sandbox.document.getElementById('garminLapBackfillPending').textContent, /3 条/);
});

// ---------- 源码红线审计 ----------

test('r23 新增前端代码零 innerHTML（XSS 面不扩大）', () => {
  const start = running.indexOf('const RM_LAP_BACKFILL_PANEL');
  const end = running.indexOf('async function rmGarmin(');
  assert.ok(start > 0 && end > start, '定位 r23 代码段');
  const region = running.slice(start, end);
  assert.ok(!/innerHTML|insertAdjacentHTML|document\.write/.test(region), '新增段不得用 innerHTML');
  assert.ok(!/fetch\(|XMLHttpRequest/.test(region), '面板自身不发请求（走 rmAPI/apiFetch）');
});

// ---------- r24 扩围：历史大批量文案（86+ legacy 'api' 行入待补后仍然说得通） ----------

test('r24 大批量待补文案：超过每批默认量时给出多批＋冷却节奏提示', () => {
  const { sandbox } = harness(BASE_STATUS, STATS);
  const line = sandbox.rmLapBackfillPendingText({ pending: 88, limit_default: 20, limit_max: 50 });
  assert.match(line, /检测到 88 条历史活动没有逐圈数据/);
  assert.match(line, /每批默认 20 条（可调上限 50），可多次点击续跑/);
  assert.match(line, /两批之间约 5 分钟冷却，稍后重跑安全/);
  // 小批量（≤每批默认量）不加冷却提示（不制造不必要焦虑）；零/未知口径不变
  assert.ok(!/冷却/.test(sandbox.rmLapBackfillPendingText({ pending: 5, limit_default: 20, limit_max: 50 })));
  assert.match(sandbox.rmLapBackfillPendingText({ pending: 0 }), /当前没有缺圈/);
  assert.match(sandbox.rmLapBackfillPendingText({}), /待补活动数未知/);
});

test('r24 进度回报：大批量本批 20 条补完、remaining 73 仍诚实（服务端原文，不推断）', () => {
  const { sandbox } = harness(BASE_STATUS, null);
  const line = sandbox.rmLapBackfillText({ scanned: 20, backfilled: 20, skipped: 0, failed: 0,
    remaining: 73, budget_hit: false, connection_expired: false });
  assert.match(line, /本批扫描 20 条/);
  assert.match(line, /补上圈数 20 条/);
  assert.match(line, /仍缺 73 条/);
  assert.match(line, /可再次点击补下一批/);
  assert.ok(!/历史圈数已补齐/.test(line), '仍有剩余时不得报已补齐');
});
