// r40 呈现层契约（node --test）：FIT 失败处置建议映射＋CRC 容错可见标记。AGPL-3.0
// 锁定：
// - C 节映射：结构化诊断尾串（CRC Mismatch／Tried to read／Invalid .FIT File Header／
//   local message type／dev_data_index／多运动文件／非活动文件／缺少 start_time／通用兜底）
//   各附一句用户处置建议；旧通用文案（含「文件格式或 CRC 损坏」「未知原因」）不命中 →
//   输出与基线逐字节相同（既有断言零改动即基线证据，本文件不复制削弱）。
// - B 节标记：rmCrcTolerantSuffix 仅对 notes 恰为系统常量的行加「· ⚠ CRC 容错导入」；
//   正常行/其他 notes → 空串（关态与基线零 DOM 变化）。
// - 跨语言漂移钉死：JS 常量须与 running/garmin_zip_import.py 的 CRC_TOLERANT_NOTE 逐字一致。
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.join(__dirname, '..', '..');
const read = (p) => fs.readFileSync(path.join(ROOT, p), 'utf8');
const running = read('static/running.js');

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
    querySelector() { return null; },
    set textContent(v) { this._text = String(v); }, get textContent() { return this._text || ''; },
    classList: { add() {}, remove() {} },
  });
  const xlist = makeEl('ul'); xlist.id = 'r40List';
  const els = { r40List: xlist };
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
  vm.runInContext(read('static/common.js').match(/function rmLocalTime[^]*?\n}/)[0], sandbox);
  vm.runInContext(running, sandbox, { filename: 'running.js' });
  return { exports: sandbox.module.exports, els, sandbox };
}

// ---------- C 节：处置建议映射 ----------

test('基线文案不命中映射（关态呈现与基线逐字节相同）', () => {
  const M = loadRunning().exports;
  // 与既有 test_garmin_zip_ui.js 相同的输入 → 期望输出与基线断言逐字相同（无建议后缀）
  const job = { failures: [
    { name: 'DI_CONNECT/x/10001_a.fit', reason: '无法解析 FIT：文件格式或 CRC 损坏' },
    { name: 'b.fit' },
  ] };
  assert.deepEqual(M.garminFailureLines(job), [
    'DI_CONNECT/x/10001_a.fit：无法解析 FIT：文件格式或 CRC 损坏',
    'b.fit：未知原因',
  ]);
  assert.equal(M.fitFailureAdvice('无法解析 FIT：文件格式或 CRC 损坏'), '');
  assert.equal(M.fitFailureAdvice('未知原因'), '');
  assert.equal(M.fitFailureAdvice(''), '');
});

test('结构化原因逐类附一句处置建议（生产 16 条命中形态）', () => {
  const M = loadRunning().exports;
  const cases = [
    ['无法解析 FIT：FitCRCError: CRC Mismatch [computed: 0x0808, read: 0x0908]', '文件可能截断或传输损坏，可从佳明重新导出该活动后重新导入'],
    ['无法解析 FIT：FitEOFError: Tried to read 4 bytes from .FIT file but got 3', '文件疑似截断，可从佳明重新导出该活动'],
    ['无法解析 FIT：FitHeaderError: Invalid .FIT File Header', '文件头无效，请确认导出的是标准 FIT 文件'],
    ['无法解析 FIT：ValueError: Got data message with invalid local message type 97', '文件内部消息编码不受支持，建议从佳明重新导出'],
    ['无法解析 FIT：ValueError: No such dev_data_index=3 found', '文件内原始数据索引异常，建议从佳明重新导出'],
    ['多运动文件：P1 仅接受单 session 活动 FIT', '请把多运动活动拆成单次活动后分别导出'],
    ['非活动文件（无 session 记录）', '该文件不是活动记录，属正常跳过，无需处理'],
    ['活动缺少 start_time，未导入', '设备未记录开始时间，系统不猜日期，无需处理'],
    ['无法解析 FIT：请检查格式、CRC 和单 session 活动摘要', '可从佳明重新导出该活动后重新导入'],
    ['CRC 容错被拒：距离/时长缺失或不自洽', ''],
  ];
  for (const [reason, advice] of cases) {
    const line = M.garminFailureLines({ failures: [{ name: 'x.fit', reason }] })[0];
    if (advice) {
      assert.equal(line, 'x.fit：' + reason + '（' + advice + '）', reason);
    } else {
      assert.equal(line, 'x.fit：' + reason, '未映射文案不追加建议：' + reason);
    }
  }
});

test('映射表确定性＋服务端错误模型未被改动（无第二套口径）', () => {
  const M = loadRunning().exports;
  assert.ok(Array.isArray(M.RM_FIT_ADVICE) && M.RM_FIT_ADVICE.length >= 9);
  const job = { failures: [{ name: 'a.fit', reason: '无法解析 FIT：FitCRCError: CRC Mismatch [computed: 0x0000, read: 0xFFFF]' }] };
  assert.deepEqual(M.garminFailureLines(job), M.garminFailureLines(job), '确定性');
  // _fit_error_reason 的结构化白名单 token 全部有对应建议（不新造分类，只补文案）
  const zipSrc = read('running/garmin_zip_import.py');
  for (const token of ['CRC Mismatch', 'Tried to read', 'local message type',
                       'dev_data_index', 'Irregular File Header Size']) {
    assert.ok(zipSrc.includes(token), '服务端结构化串在位: ' + token);
    assert.ok(M.RM_FIT_ADVICE.some(([t]) => t === token), '呈现层有映射: ' + token);
  }
});

// ---------- B 节：可见标记 ----------

test('rmCrcTolerantSuffix：仅系统常量 notes 触发，其他一律空串', () => {
  const M = loadRunning().exports;
  assert.equal(M.rmCrcTolerantSuffix({ notes: 'CRC 校验失败导入（数据可能不完整）' }),
    ' · ⚠ CRC 容错导入');
  assert.equal(M.rmCrcTolerantSuffix({ notes: null }), '');
  assert.equal(M.rmCrcTolerantSuffix({ notes: '用户的其他备注' }), '');
  assert.equal(M.rmCrcTolerantSuffix({}), '');
  assert.equal(M.rmCrcTolerantSuffix(null), '');
});

test('JS 标记常量与 Python CRC_TOLERANT_NOTE 逐字一致（跨语言钉死）', () => {
  const M = loadRunning().exports;
  const pySrc = read('running/garmin_zip_import.py');
  const m = pySrc.match(/^CRC_TOLERANT_NOTE = '([^']+)'$/m);
  assert.ok(m, 'Python 常量声明在位且单行可解析');
  assert.equal(M.RM_CRC_TOLERANT_NOTE, m[1], '两侧文案漂移即红');
});

test('按账号时区跨日、空值、秒进位', () => {
  const {sandbox:s} = loadRunning();
  s.localStorage.getItem = k => k === 'running.week-zone.1' ? 'America/New_York' : null;
  assert.equal(s.rmLocalTime('2026-11-17T00:00:00Z'), '11-16 周一 19:00');
  assert.equal(s.rmLocalTime(null), '未知');
  assert.equal(s.rmActivityMetrics({distance_m:10000,duration_s:3599.9}).duration, '1:00:00');
  assert.equal(s.rmActivityMetrics({distance_m:10000,duration_s:3599.9}).pace, '6′00″/km');
  assert.equal(s.rmActivityMetrics({distance_m:0,duration_s:10}).pace, '未知');
});

test('rmActivityList：只有容错行带后缀，时长与均配缺失标未知', () => {
  const { exports: M, els } = loadRunning();
  const rows = [
    { id: 2, start_time: '2026-11-17T00:00:00+00:00', sport: 'running', distance_m: 5000,
      source: 'fit', notes: 'CRC 校验失败导入（数据可能不完整）' },
    { id: 1, start_time: '2026-11-16T00:00:00+00:00', sport: 'running', distance_m: 5000,
      source: 'fit', notes: null },
  ];
  M.rmActivityList('r40List', rows, false, false, false);
  const texts = els.r40List.children.map(li => li.children[0].textContent);
  assert.equal(texts[0],
    '11-17 周二 08:00 · running · 5.00 km · 时长 未知 · 均配 未知 · 来源 FIT 导入 · 未核验 · ⚠ CRC 容错导入');
  assert.equal(texts[1],
    '11-16 周一 08:00 · running · 5.00 km · 时长 未知 · 均配 未知 · 来源 FIT 导入 · 未核验',
    '正常行输出须与基线逐字相同');
});
