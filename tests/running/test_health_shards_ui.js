import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { test } from 'node:test';

const root = path.join(import.meta.dirname, '..', '..');
const activities = fs.readFileSync(path.join(root, 'static', 'activities.html'), 'utf8');
const running = fs.readFileSync(path.join(root, 'static', 'running.js'), 'utf8');

// ---------- activities.html 接线 ----------

test('activities.html：healthCard 默认隐藏＋主题令牌样式（无硬编码色）', () => {
  const el = activities.match(/<section[^>]*id="healthCard"[^>]*>/)?.[0] ?? '';
  assert.ok(el, '须含 #healthCard 卡片');
  assert.match(el, /hidden/, '默认隐藏（旗标关＝零行为变化）');
  assert.match(activities, /id="healthDate"/, '须含日期行');
  assert.match(activities, /id="healthGrid"/, '须含指标网格');
  const style = activities.match(/<style>[\s\S]*?<\/style>/)?.[0] ?? '';
  assert.match(style, /#healthCard \.health-item\{[^}]*var\(--soft\)/, '卡片背景用主题令牌');
  assert.match(style, /#healthCard \.health-item\{[^}]*var\(--line\)/, '卡片边框用主题令牌');
  assert.doesNotMatch(style, /#healthCard[^}]*#[0-9a-fA-F]{3,8}\b/, '禁止硬编码色值');
});

// ---------- running.js 源码契约 ----------

test('running.js 健康卡片段：无 innerHTML、404 隐藏、缺失指标不渲染', () => {
  const start = running.indexOf('/* 切片C：健康分片轻量卡片');
  const end = running.indexOf('/* 佳明后台自动同步');
  assert.ok(start > 0 && end > start, '须含健康卡片段');
  const code = running.slice(start, end);
  assert.doesNotMatch(code, /innerHTML/, '一律 textContent，禁止 innerHTML');
  assert.match(code, /rmAPI\('\/health-shards\?range=7d'\)/, '读 API 近 7 天');
  assert.match(code, /catch\(e\)\{card\.hidden=true;return;\}/, '404/网络错误保持隐藏');
  assert.match(code, /if\(!days\.length\)\{card\.hidden=true;return;\}/, '无数据保持隐藏');
  assert.match(running, /rmHealthCard\(\)\.catch\(\(\)=>\{\}\)/, 'activities 页初始化调用');
});

// ---------- vm 功能测试 ----------

function loadRunning(healthResponse) {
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
  const card = makeEl('section'); card.id = 'healthCard'; card.hidden = true;
  const dateEl = makeEl('p'); dateEl.id = 'healthDate';
  const grid = makeEl('ul'); grid.id = 'healthGrid';
  const list = makeEl('ul'); list.id = 'activitiesList';
  const more = makeEl('button'); more.id = 'moreActivities';
  const zipPanel = makeEl('section'); zipPanel.id = 'garminZipPanel'; zipPanel.hidden = true;
  const filter = makeEl('select'); filter.id = 'subtypeFilter'; filter.hidden = true;
  const els = { healthCard: card, healthDate: dateEl, healthGrid: grid,
                activitiesList: list, moreActivities: more, garminZipPanel: zipPanel, subtypeFilter: filter };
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
      if (p.includes('/health-shards')) {
        if (healthResponse.error) return { ok: false, status: 404, json: async () => ({ error: healthResponse.error }) };
        return { ok: true, status: 200, json: async () => healthResponse };
      }
      // /activities
      return { ok: true, status: 200, json: async () => ({
        activities: [], track_map_enabled: false, facet_charts_enabled: false, zones_enabled: false,
        garmin_zip_import_enabled: false, share_card_enabled: false, subtype_filter_enabled: false,
      }) };
    },
    setTimeout, clearTimeout, setInterval: () => 0, clearInterval() {},
  };
  sandbox.window.localStorage = sandbox.localStorage;
  vm.createContext(sandbox);
  vm.runInContext(running, sandbox, { filename: 'running.js' });
  return { els, sandbox };
}

test('vm：旗标关（读 API 404）＝卡片保持隐藏', async () => {
  const { els, sandbox } = loadRunning({ error: '健康分片未开启' });
  sandbox.rmSetModules({ health_shards_enabled: true });   // r31：旗标开＝请求照发（门控放行）
  await sandbox.rmHealthCard();
  assert.equal(els.healthCard.hidden, true, '404 时卡片隐藏');
  assert.equal(els.healthGrid.children.length, 0, '无指标渲染');
});

test('vm：无数据＝卡片保持隐藏', async () => {
  const { els, sandbox } = loadRunning({ days: [], shards: {}, metric_labels: {} });
  sandbox.rmSetModules({ health_shards_enabled: true });   // r31：旗标开＝请求照发（门控放行）
  await sandbox.rmHealthCard();
  assert.equal(els.healthCard.hidden, true, '无数据时卡片隐藏');
});

test('vm：有数据＝卡片显示＋渲染存在的指标（缺失不渲染）', async () => {
  const resp = {
    days: ['2026-11-19', '2026-11-20'],
    shards: {
      '2026-11-19': { sleep: { total_minutes: 380 } },
      '2026-11-20': { sleep: { total_minutes: 400, deep_minutes: 70 }, hrv: { avg_ms: 55 } },
    },
    metric_labels: { sleep: '睡眠', stress: '压力', body_battery: 'Body Battery', hrv: 'HRV' },
  };
  const { els, sandbox } = loadRunning(resp);
  sandbox.rmSetModules({ health_shards_enabled: true });   // r31：旗标开＝请求照发（门控放行）
  await sandbox.rmHealthCard();
  assert.equal(els.healthCard.hidden, false, '有数据时卡片显示');
  assert.equal(els.healthDate.textContent, '2026-11-20', '显示最近日期');
  const items = els.healthGrid.children;
  // 最近一天只有 sleep + hrv（stress/body_battery 缺失不渲染）
  assert.equal(items.length, 2, '只渲染存在的指标');
  const labels = items.map((li) => li.children[0].textContent);
  const values = items.map((li) => li.children[1].textContent);
  assert.deepEqual(labels, ['睡眠', 'HRV']);
  assert.match(values[0], /总睡眠 6 小时 40 分钟/);
  assert.match(values[1], /平均 55 ms/);
});

test('vm：rmHealthValueText 缺失值保持「—」', () => {
  const { sandbox } = loadRunning({ days: [], shards: {}, metric_labels: {} });
  assert.equal(sandbox.rmHealthValueText('sleep', {}), '总睡眠 —');
  assert.equal(sandbox.rmHealthValueText('stress', { max: 90 }), '平均 —');
  assert.equal(sandbox.rmHealthValueText('hrv', null), '—');
  assert.equal(sandbox.rmHealthValueText('body_battery', { end: 55 }), '结束 55%');
});
