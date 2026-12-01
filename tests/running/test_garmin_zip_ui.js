// P3 缺口批切片⑩ 佳明导出 ZIP 全量导入 UI 契约（node --test）。AGPL-3.0
// 锁定：activities.html 挂载点与接线（running.js、garminZipPanel 默认 hidden、进度面板 id、零新增外链）、
// 三主题 token（无硬编码颜色）、纯函数（job 进度行/完成文案/失败明细，独立期望值）、
// 旗标关＝面板保持 hidden（零行为变化）、旗标开＝面板显示、轮询进度渲染（真实 DOM double）、
// running.js ZIP 代码无 innerHTML、会话守卫、no-store。
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.join(__dirname, '..', '..');
const read = (p) => fs.readFileSync(path.join(ROOT, p), 'utf8');

const html = read('static/activities.html');
const running = read('static/running.js');
const themeCss = read('static/themes/theme-system.css');

// ---------- 页面接线与离线 ----------

test('activities.html 接线：ZIP 控件默认 hidden、进度面板 id 齐全、加载 running.js', () => {
  assert.match(html, /window\.PAGE\s*=\s*'activities'/);
  assert.match(html, /src="\/common\.js"/);
  assert.match(html, /src="\/running\.js"/, 'ZIP 面板经 running.js 对接');
  // 旗标关＝零行为变化：面板默认 hidden（JS 仅在 API 返回旗标开时解除）
  const panel = html.match(/<section id="garminZipPanel"[^>]*>/);
  assert.ok(panel, 'garminZipPanel 存在');
  assert.match(panel[0], /hidden/, '面板默认 hidden');
  assert.match(html, /id="garminZipForm"/);
  assert.match(html, /id="garminZipFile"[^>]*accept="\.zip"/);
  assert.match(html, /id="garminZipProgress"[^>]*hidden/);
  assert.match(html, /id="garminZipStatus"[^>]*role="status"/);
  assert.match(html, /id="garminZipFailures"/);
  // 既有单文件导入表单不受影响
  assert.match(html, /id="fitForm"/);
  assert.match(html, /id="fitFile"[^>]*accept="\.fit,\.gpx,\.tcx"/);
});

test('activities.html 零新增外链（仅既有 bootcdn 字体基线）', () => {
  const ext = [...html.matchAll(/https?:\/\/[^\s"']+/g)].map(m => m[0]);
  assert.deepEqual(ext, ['https://cdn.bootcdn.net/ajax/libs/font-awesome/4.7.0/css/font-awesome.min.css']);
  assert.doesNotMatch(html, /@import/);
});

test('三主题 token：ZIP 面板样式只引用三主题都定义的变量，无硬编码颜色', () => {
  const style = (html.match(/<style>([\s\S]*?)<\/style>/) || [])[1] || '';
  assert.ok(style.length > 0, 'activities.html 须有 ZIP 面板样式块');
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

test('running.js ZIP 代码：无 innerHTML、job API 端点、no-store、会话守卫、node 可测缝', () => {
  const marker = running.indexOf('// ---- 佳明导出 ZIP 全量导入');
  const zipCode = running.slice(marker);
  assert.ok(marker > 0 && zipCode.length > 0, 'running.js 须含 ZIP 导入段');
  assert.doesNotMatch(zipCode, /innerHTML/, '一律 textContent，禁止 innerHTML');
  assert.match(running, /rmAPI\(['"]\/activities\/import-garmin-zip['"]/);
  assert.match(running, /rmAPI\(['"]\/activities\/import-garmin-zip\/['"]\s*\+\s*jobId/);
  assert.match(running, /cache:\s*['"]no-store['"]/);
  assert.match(running, /poserun_token/, '会话切换守卫');
  assert.match(running, /rmRetired/, 'pagehide 退役守卫');
  assert.match(running, /module\.exports/);
  assert.match(running, /garminJobLine,garminJobDoneText,garminFailureLines/);
});

// ---------- 纯函数（vm 沙箱加载 running.js） ----------

function loadRunning() {
  const makeEl = (tag) => ({
    tagName: tag, id: '', attrs: {}, children: [], style: {}, dataset: {},
    value: '', disabled: false, hidden: false, files: [],
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return this.attrs[k] ?? null; },
    append(...nodes) { this.children.push(...nodes); },
    appendChild(n) { this.children.push(n); return n; },
    replaceChildren(...nodes) { this.children = nodes; },
    addEventListener() {}, remove() {},
    querySelector(sel) {
      const key = sel.replace(/^button$/, 'button');
      const walk = (n) => {
        for (const c of (n.children || [])) {
          if (c.tagName === key || c.id === key) return c;
          const r = walk(c);
          if (r) return r;
        }
        return null;
      };
      return walk(this);
    },
    set textContent(v) { this._text = String(v); }, get textContent() { return this._text || ''; },
    classList: { add() {}, remove() {} },
  });
  const panel = makeEl('section'); panel.id = 'garminZipPanel'; panel.hidden = true;
  const form = makeEl('form'); form.id = 'garminZipForm';
  const fileInput = makeEl('input'); fileInput.id = 'garminZipFile';
  const progress = makeEl('div'); progress.id = 'garminZipProgress'; progress.hidden = true;
  const statusEl = makeEl('p'); statusEl.id = 'garminZipStatus';
  const failList = makeEl('ul'); failList.id = 'garminZipFailures';
  const els = { garminZipPanel: panel, garminZipForm: form, garminZipFile: fileInput,
                garminZipProgress: progress, garminZipStatus: statusEl, garminZipFailures: failList };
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
    apiFetch: async () => { throw new Error('不应在加载期发请求'); },
    setTimeout, clearTimeout, setInterval: () => 0, clearInterval() {},
  };
  sandbox.window.localStorage = sandbox.localStorage;
  vm.createContext(sandbox);
  vm.runInContext(running, sandbox, { filename: 'running.js' });
  return { exports: sandbox.module.exports, els, sandbox };
}

test('纯函数 garminJobLine：状态中文映射＋计数忠实、未知状态原样、空 job 空串', () => {
  const M = loadRunning().exports;
  const job = { status: 'running', total: 10894, processed: 123,
                imported: 100, duplicate: 10, skipped: 10, failed: 3 };
  assert.equal(M.garminJobLine(job),
    '导入中 · 已处理 123/10894 · 导入 100 · 重复 10 · 跳过 10 · 失败 3');
  assert.equal(M.garminJobLine({ status: 'pending', total: 5, processed: 0,
                                 imported: 0, duplicate: 0, skipped: 0, failed: 0 }),
    '排队中 · 已处理 0/5 · 导入 0 · 重复 0 · 跳过 0 · 失败 0');
  assert.equal(M.garminJobLine({ status: 'weird', total: 1, processed: 1,
                                 imported: 1, duplicate: 0, skipped: 0, failed: 0 }),
    'weird · 已处理 1/1 · 导入 1 · 重复 0 · 跳过 0 · 失败 0', '未知状态不臆造文案');
  assert.equal(M.garminJobLine(null), '');
});

test('纯函数 garminJobDoneText：done 汇总 / failed 带脱敏 error / 缺 error 占位', () => {
  const M = loadRunning().exports;
  assert.equal(M.garminJobDoneText({ status: 'done', imported: 2, duplicate: 1, skipped: 3, failed: 0 }),
    '导入完成：导入 2 · 重复 1 · 跳过 3 · 失败 0');
  assert.equal(M.garminJobDoneText({ status: 'failed', error: 'ZIP 超过大小上限，已拒绝' }),
    '导入失败：ZIP 超过大小上限，已拒绝');
  assert.equal(M.garminJobDoneText({ status: 'failed' }), '导入失败：未知原因');
  assert.equal(M.garminJobDoneText(null), '');
});

test('纯函数 garminFailureLines：名字＋脱敏原因、缺字段占位、确定性', () => {
  const M = loadRunning().exports;
  const job = { failures: [
    { name: 'DI_CONNECT/x/10001_a.fit', reason: '无法解析 FIT：文件格式或 CRC 损坏' },
    { name: 'b.fit' },
  ] };
  assert.deepEqual(M.garminFailureLines(job), [
    'DI_CONNECT/x/10001_a.fit：无法解析 FIT：文件格式或 CRC 损坏',
    'b.fit：未知原因',
  ]);
  assert.deepEqual(M.garminFailureLines({ failures: [] }), []);
  assert.deepEqual(M.garminFailureLines(null), []);
  assert.deepEqual(M.garminFailureLines(job), M.garminFailureLines(job), '确定性');
});

test('旗标关：rmGarminZipFlag(false) 保持面板 hidden（零行为变化）', () => {
  const { exports: M, els } = loadRunning();
  els.garminZipPanel.hidden = true;
  M.rmGarminZipFlag(false);
  assert.equal(els.garminZipPanel.hidden, true, '旗标关面板须保持 hidden');
  M.rmGarminZipFlag(true);
  assert.equal(els.garminZipPanel.hidden, false, '旗标开面板显示');
  M.rmGarminZipFlag(false);
  assert.equal(els.garminZipPanel.hidden, true, '再次关闭');
});

test('进度轮询渲染：running 行→done 终态文案＋失败明细列表（textContent 插入）', async () => {
  const { exports: M, els, sandbox } = loadRunning();
  const calls = [];
  let jobCalls = 0;
  sandbox.apiFetch = async (url) => {
    calls.push(url);
    if (url.startsWith('/api/running/activities/import-garmin-zip/job-1')) {
      jobCalls += 1;
      if (jobCalls === 1) {
        return { status: 200, ok: true, json: async () => ({ job: {
          status: 'running', total: 4, processed: 2, imported: 1, duplicate: 0, skipped: 1, failed: 0,
          failures: [] } }) };
      }
      return { status: 200, ok: true, json: async () => ({ job: {
        status: 'done', total: 4, processed: 4, imported: 2, duplicate: 1, skipped: 1, failed: 0,
        failures: [{ name: 'x/10001_bad.fit', reason: '无法解析 FIT：文件格式或 CRC 损坏' }] } }) };
    }
    if (url.startsWith('/api/running/activities?')) {
      return { status: 200, ok: true, json: async () => ({
        activities: [], garmin_zip_import_enabled: true,
        track_map_enabled: false, facet_charts_enabled: false, zones_enabled: false }) };
    }
    throw new Error('unexpected ' + url);
  };
  // 真实定时器（2s 轮询）；终态渲染会自行 clearInterval
  sandbox.setInterval = (fn, ms) => setInterval(fn, ms);
  sandbox.clearInterval = (t) => clearInterval(t);
  M.rmStartGarminZipPoll('job-1');
  // 第一次 tick（running）→ 等待 2s 间隔的第二次 tick（done）
  const deadline = Date.now() + 8000;
  while (Date.now() < deadline && !els.garminZipStatus.textContent.includes('导入完成')) {
    await new Promise(r => setTimeout(r, 50));
  }
  assert.ok(els.garminZipStatus.textContent.includes('导入完成'), els.garminZipStatus.textContent);
  assert.ok(els.garminZipStatus.textContent.includes('导入 2'), els.garminZipStatus.textContent);
  assert.equal(els.garminZipFailures.children.length, 1);
  assert.equal(els.garminZipFailures.children[0].textContent,
    'x/10001_bad.fit：无法解析 FIT：文件格式或 CRC 损坏');
  // 轮询发出过 job 查询；running 行先于终态出现（进度可见）
  assert.ok(calls.some(u => u.includes('import-garmin-zip/job-1')));
  assert.ok(jobCalls >= 2, '须轮询到终态');
});
