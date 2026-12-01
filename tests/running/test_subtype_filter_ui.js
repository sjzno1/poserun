import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { test } from 'node:test';

const root = path.join(import.meta.dirname, '..', '..');
const activities = fs.readFileSync(path.join(root, 'static', 'activities.html'), 'utf8');
const running = fs.readFileSync(path.join(root, 'static', 'running.js'), 'utf8');

// ---------- activities.html 接线 ----------

test('activities.html：subtypeFilter 默认隐藏＋aria-label＋主题令牌样式（无硬编码色）', () => {
  const el = activities.match(/<select id="subtypeFilter"[^>]*>/)?.[0] ?? '';
  assert.ok(el, '须含 #subtypeFilter 控件');
  assert.match(el, /hidden/, '默认隐藏（旗标关＝零行为变化）');
  assert.match(el, /aria-label="跑步细分类型筛选"/);
  const style = activities.match(/<style>[\s\S]*?<\/style>/)?.[0] ?? '';
  assert.match(style, /#subtypeFilter\{[^}]*var\(--soft\)/, '背景用主题令牌');
  assert.match(style, /#subtypeFilter:focus-visible\{[^}]*var\(--accent\)/, '焦点环用主题令牌');
  assert.doesNotMatch(style, /#subtypeFilter[^}]*#[0-9a-fA-F]{3,8}\b/, '禁止硬编码色值');
});

// ---------- running.js 源码契约 ----------

test('running.js subtype 筛选段：无 innerHTML、encodeURIComponent、URL 带参', () => {
  const start = running.indexOf('let rmSubtypeFilterWired');
  const end = running.indexOf('/* 佳明后台自动同步');
  assert.ok(start > 0 && end > start, '须含 subtype 筛选段');
  const code = running.slice(start, end);
  assert.doesNotMatch(code, /innerHTML/, '一律 textContent，禁止 innerHTML');
  assert.match(code, /encodeURIComponent\(el\.value\)/, 'URL 参数编码');
  assert.match(running, /rmAPI\('\/activities\?limit=50&offset='\+rmOffset\+rmSubtypeParam\(\)\)/, '列表请求带 subtype 参数');
  assert.match(running, /subtype_filter_enabled/, '旗标取自列表 API 响应');
});

// ---------- vm 功能测试 ----------

function loadRunning(flag) {
  const makeEl = (tag) => ({
    tagName: tag, id: '', attrs: {}, children: [], style: {}, dataset: {},
    value: '', disabled: false, hidden: false,
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return this.attrs[k] ?? null; },
    append(...nodes) { this.children.push(...nodes); },
    appendChild(n) { this.children.push(n); return n; },
    replaceChildren(...nodes) { this.children = nodes; },
    addEventListener() {}, remove() {},
    set textContent(v) { this._text = String(v); }, get textContent() { return this._text || ''; },
    classList: { add() {}, remove() {} },
  });
  const filter = makeEl('select'); filter.id = 'subtypeFilter'; filter.hidden = true;
  const list = makeEl('ul'); list.id = 'activitiesList';
  const more = makeEl('button'); more.id = 'moreActivities';
  const zipPanel = makeEl('section'); zipPanel.id = 'garminZipPanel'; zipPanel.hidden = true;
  const els = { subtypeFilter: filter, activitiesList: list, moreActivities: more, garminZipPanel: zipPanel };
  const calls = [];
  const sandbox = {
    module: { exports: {} },
    console,
    authToken: 'synthetic-token',
    authUser: { id: 1 },
    window: { addEventListener() {}, PAGE: 'activities', location: { reload() {} } },
    document: {
      getElementById: (id) => els[id] || null,
      createElement: makeEl,
      createTextNode: (t) => ({ text: t }),
      documentElement: { setAttribute() {}, getAttribute: () => 'clarion' },
      addEventListener() {},
    },
    localStorage: { getItem: () => 'synthetic-token', setItem() {}, removeItem() {} },
    location: { href: '', reload() {} },
    apiFetch: async (p) => {
      calls.push(p);
      return { ok: true, status: 200, json: async () => ({
        activities: [], track_map_enabled: false, facet_charts_enabled: false, zones_enabled: false,
        garmin_zip_import_enabled: false, share_card_enabled: false, subtype_filter_enabled: flag,
      }) };
    },
    setTimeout, clearTimeout, setInterval: () => 0, clearInterval() {},
  };
  sandbox.window.localStorage = sandbox.localStorage;
  vm.createContext(sandbox);
  vm.runInContext(running, sandbox, { filename: 'running.js' });
  return { els, calls, sandbox };
}

test('vm：旗标关＝控件保持隐藏、无选项、URL 无 subtype 参数', async () => {
  const { els, calls, sandbox } = loadRunning(false);
  await sandbox.rmLoadActivities();
  assert.equal(els.subtypeFilter.hidden, true, '旗标关控件隐藏');
  assert.equal(els.subtypeFilter.children.length, 0, '旗标关无选项');
  assert.ok(!calls[0].includes('subtype='), 'URL 不携带 subtype 参数');
});

test('vm：旗标开＝控件显示 7 选项（全部/5 类/未分型）＋选择后 URL 带参', async () => {
  const { els, calls, sandbox } = loadRunning(true);
  await sandbox.rmLoadActivities();
  assert.equal(els.subtypeFilter.hidden, false, '旗标开控件显示');
  const options = els.subtypeFilter.children;
  assert.equal(options.length, 7, '全部＋5 类＋未分型');
  assert.deepEqual(options.map((o) => [o.value, o.textContent]), [
    ['', '全部'],
    ['treadmill', '跑步机跑'],
    ['street', '街道路跑'],
    ['trail', '越野跑'],
    ['track', '田径场跑'],
    ['indoor_running', '室内跑'],
    ['unclassified', '未分型'],
  ]);
  els.subtypeFilter.value = 'treadmill';
  await sandbox.rmLoadActivities();
  assert.match(calls[1], /&subtype=treadmill$/, 'URL 携带编码后的 subtype 参数');
  els.subtypeFilter.value = 'unclassified';
  await sandbox.rmLoadActivities();
  assert.match(calls[2], /&subtype=unclassified$/);
});
