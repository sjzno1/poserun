// P3 缺口批切片⑦ 训练建议页 UI 契约（node --test）。AGPL-3.0
// 锁定：离线零外链、三主题 token、窄屏/a11y、空态/无规则态、纯函数（描述符/口径行）、
// 导航入口旗标探针（common.js）、dashboard adviceEntry（index.html＋running.js）。
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.join(__dirname, '..', '..');
const read = (p) => fs.readFileSync(path.join(ROOT, p), 'utf8');

const html = read('running/training-advice.html');
const common = read('static/common.js');
const running = read('static/running.js');
const index = read('static/index.html');
const themeCss = read('static/themes/theme-system.css');

// 提取页面内联脚本（最后一个 <script> 无 src 块），在 vm 沙箱中加载纯函数
function loadPageModule() {
  const scripts = [...html.matchAll(/<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)<\/script>/g)].map(m => m[1]);
  const code = scripts[scripts.length - 1] || '';
  const els = [];
  const makeEl = (tag) => {
    const el = {
      tagName: tag, attrs: {}, children: [], style: {}, dataset: {},
      setAttribute(k, v) { this.attrs[k] = String(v); },
      getAttribute(k) { return this.attrs[k] ?? null; },
      append(...nodes) { this.children.push(...nodes); },
      appendChild(n) { this.children.push(n); return n; },
      replaceChildren(...nodes) { this.children = nodes; },
      addEventListener() {}, remove() {},
      set textContent(v) { this._text = String(v); }, get textContent() { return this._text || ''; },
      classList: { add() {}, remove() {} },
    };
    els.push(el);
    return el;
  };
  const sandbox = {
    module: { exports: {} },
    console,
    window: { addEventListener() {}, PAGE: 'training-advice', location: { reload() {} } },
    document: {
      getElementById: () => null,
      createElement: makeEl,
      createTextNode: (t) => ({ text: t }),
      documentElement: { setAttribute() {}, getAttribute: () => 'clarion' },
      addEventListener() {},
    },
    localStorage: { getItem: () => 'synthetic-token', setItem() {}, removeItem() {} },
    location: { href: '', reload() {} },
    apiFetch: async () => { throw new Error('不应在加载期发请求'); },
    setTimeout, clearTimeout,
  };
  sandbox.window.localStorage = sandbox.localStorage;
  vm.createContext(sandbox);
  sandbox.authUser=null;
  vm.runInContext(fs.readFileSync(path.resolve(__dirname,'../../static/common.js'),'utf8').match(/function rmLocalTime[^]*?\n}/)[0], sandbox);
  vm.runInContext(code, sandbox, { filename: 'training-advice.html:inline' });
  return { exports: sandbox.module.exports, els, onAuthReady: sandbox.window.onAuthReady };
}

// 与后端 training_advice 输出同形的合成载荷
function payload(opts) {
  opts = opts || {};
  return {
    has_advice: opts.has !== false,
    advice: opts.empty ? [] : [
      {
        rule_id: 'load.acute_chronic_spike', severity: 'caution',
        text: '近 7 天负荷相对慢性基线偏高（ACWR 1.62 > 1.5），建议安排恢复日。',
        evidence: { source: 'training_load', window: { days: 90, end: '2026-11-20' }, values: { acute_chronic_ratio: 1.62, tsb: -12.3 } },
        rule_set_version: 'advice-rules-1',
      },
      {
        rule_id: 'zones.high_intensity_share', severity: 'info',
        text: '最高 2 个心率区间停留占比 55%，强度分布偏集中。',
        evidence: { source: 'zone_trend', window: { activity_ids: [7, 8] }, values: { top2_pct: 55 } },
        rule_set_version: 'advice-rules-1',
      },
    ],
    disclaimer: '规则模板建议，基于本人已记录数据，非医疗建议；不诊断、不评分。',
    no_data_text: '暂无足够数据，无法生成训练建议。',
    rule_set_version: 'advice-rules-1',
    days: 90, timezone: 'Asia/Shanghai', generated_at: '2026-11-20T00:00:00+00:00',
    assumptions: {
      thresholds: { tsb_deep: -30, tsb_high: -10, tsb_balanced_hi: 5, acwr_limit: 1.5, high_zone_count: 2, high_intensity_pct_limit: 50, weekly_increase_limit_pct: 40 },
      rules: ['负荷档位沿用 load_analysis.interpret', '周环比取最近两个完整自然周'],
    },
  };
}

test('页面存在且离线：零外链、中文 lang、viewport、textContent 渲染', () => {
  assert.match(html, /<html lang="zh-CN"/);
  assert.match(html, /name="viewport"/);
  assert.match(html, /<title>[^<]*训练建议/);
  assert.doesNotMatch(html, /https?:\/\//, '页面不得含任何外链（含 CDN/字体/图床）');
  assert.doesNotMatch(html, /@import/);
  assert.match(html, /href="\/common\.css"/);
  assert.match(html, /src="\/common\.js"/);
  assert.doesNotMatch(html, /innerHTML/, '一律 textContent，禁止 innerHTML');
  assert.match(html, /textContent/);
});

test('控件与区域：days 选择器、状态区、列表/免责/空态/口径面板', () => {
  assert.match(html, /<select[^>]*id="adviceDays"/);
  for (const v of ['30', '90', '180', '365']) {
    assert.match(html, new RegExp(`<option value="${v}"`), '窗口选项 ' + v);
  }
  assert.match(html, /<option value="90" selected/, '缺省 90 天');
  assert.match(html, /id="adviceStatus"[^>]*role="status"|role="status"[^>]*id="adviceStatus"/);
  assert.match(html, /aria-live="polite"/);
  for (const id of ['adviceList', 'adviceDisclaimer', 'adviceEmpty', 'adviceMeta', 'adviceForm']) {
    assert.match(html, new RegExp(`id="${id}"`), id);
  }
  assert.match(html, /id="adviceEmpty"[^>]*hidden|hidden[^>]*id="adviceEmpty"/, '空态初始隐藏');
  assert.match(html, /aria-label=/, '面板须有可访问名称');
  assert.match(html, /window\.PAGE='training-advice'/);
});

test('三主题 token：页面样式只引用三主题都定义的变量，无硬编码颜色', () => {
  const style = (html.match(/<style>([\s\S]*?)<\/style>/) || [])[1] || '';
  const used = [...new Set([...style.matchAll(/var\((--[a-z0-9-]+)/g)].map(m => m[1]))];
  assert.ok(used.length >= 4, '应使用主题 token 而非硬编码颜色');
  for (const theme of ['clarion', 'nightlab', 'fieldnote']) {
    const block = themeCss.split(`html[data-theme=${theme}]`)[1].split('}')[0];
    for (const token of used) {
      assert.ok(block.includes(token + ':'), `${theme} 缺少 ${token}`);
    }
  }
  assert.doesNotMatch(style, /#[0-9a-fA-F]{3,8}\b/, '页面样式不得硬编码颜色');
});

test('a11y 与窄屏：无 div onclick、无正 tabindex、focus-visible、窄屏媒体查询、tabular-nums', () => {
  assert.doesNotMatch(html, /<(div|span|p|section)[^>]*onclick=/i);
  assert.doesNotMatch(html, /tabindex="[1-9]/);
  const style = (html.match(/<style>([\s\S]*?)<\/style>/) || [])[1] || '';
  assert.match(style, /:focus-visible/);
  assert.match(style, /@media\s*\(max-width/);
  assert.match(style, /tabular-nums/);
});

test('证据口径：未核验/不诊断/无模型/数字忠实声明', () => {
  assert.match(html, /rm-main/);
  assert.match(html, /rm-panel/);
  assert.match(html, /未核验/);
  assert.match(html, /不评分、不诊断/);
  assert.match(html, /不调用任何模型/);
  assert.match(html, /无足够数据时不给推断/);
});

test('纯函数 taEmptyText：无数据/有数据无规则/有建议三态', () => {
  const M = loadPageModule().exports;
  assert.equal(M.taEmptyText(payload({ has: false })), '暂无足够数据，无法生成训练建议。');
  assert.equal(M.taEmptyText({ has_advice: false }), M.TA_EMPTY);
  assert.equal(M.taEmptyText(payload({ empty: true })), M.TA_NO_RULE);
  assert.equal(M.taEmptyText(payload()), null);
});

test('纯函数 taAdviceItems：severity 映射、文案忠实、证据引用完整、确定性', () => {
  const M = loadPageModule().exports;
  const items = M.taAdviceItems(payload());
  assert.equal(items.length, 2);
  assert.equal(items[0].severity, 'caution');
  assert.equal(items[0].badge, '注意');
  assert.equal(items[1].severity, 'info');
  assert.equal(items[1].badge, '提示');
  // 文案忠实：不改写后端 text
  assert.equal(items[0].text, payload().advice[0].text);
  // 证据引用：source/窗口/数值/规则 id/版本全部可审计
  for (const want of ['training_load', '1.62', '-12.3', 'load.acute_chronic_spike', 'advice-rules-1', '90']) {
    assert.ok(items[0].evidence.includes(want), '证据须含 ' + want);
  }
  assert.ok(items[1].evidence.includes('[7,8]'), '活动引用须存在');
  // 确定性：同输入同输出
  assert.deepEqual(M.taAdviceItems(payload()), items);
  // 未知 severity 归一为 info（不推断）
  const odd = M.taAdviceItems({ advice: [{ rule_id: 'x', severity: 'weird', text: 't', evidence: {}, rule_set_version: 'v' }] });
  assert.equal(odd[0].severity, 'info');
});

test('纯函数 taMetaRows：阈值/规则集/窗口/时区完整披露', () => {
  const M = loadPageModule().exports;
  const rows = M.taMetaRows(payload());
  const text = rows.map(r => r.join('：')).join('\n');
  for (const want of ['advice-rules-1', '90', 'Asia/Shanghai', '-30', '-10', '1.5', '50', '40', 'interpret', '完整自然周']) {
    assert.ok(text.includes(want), '口径须披露 ' + want);
  }
  // 无 assumptions 时不崩、不编造阈值
  const bare = M.taMetaRows({ rule_set_version: 'advice-rules-1', days: 30 });
  assert.ok(bare.length >= 2);
  assert.ok(!bare.map(r => r.join('')).join('').includes('undefined'));
});

test('页面接线：apiFetch 建议 API、days 联动、no-store、会话守卫、退役旗标、node 可测缝', () => {
  const scripts = [...html.matchAll(/<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)<\/script>/g)].map(m => m[1]);
  const code = scripts[scripts.length - 1] || '';
  assert.match(code, /apiFetch\(['"`]\/api\/running\/training-advice/);
  assert.match(code, /cache:\s*['"]no-store['"]/);
  assert.match(code, /adviceDays/);
  assert.match(code, /window\.onAuthReady\s*=/);
  assert.match(code, /poserun_token/, '会话切换守卫');
  assert.match(code, /taRetired/, 'pagehide 退役守卫');
  assert.match(code, /module\.exports/, 'node 可测缝');
  const { onAuthReady } = loadPageModule();
  assert.equal(typeof onAuthReady, 'function');
});

test('导航入口：common.js 旗标探针＋默认隐藏＋页面标题', () => {
  assert.match(common, /\['training-advice',\s*'\/training-advice',\s*'训练建议'/);
  assert.match(common, /navAdviceItem/);
  assert.match(common, /apiFetch\('\/api\/running\/training-advice\?days=7'/, '用建议 API 自身探针判旗标');
  assert.match(common, /['"]?training-advice['"]?:\s*'训练建议'/);
  // 探针在认证成功后触发（applyAuthedUI 内）
  const apply = common.split('function applyAuthedUI')[1].split('\nfunction ')[0];
  assert.match(apply, /navAdviceItem/);
  // 默认隐藏（未探针前不显示）
  assert.match(common, /'training-load' \|\| it\[0\] === 'training-advice'/);
});

test('dashboard 入口：index.html adviceEntry 默认隐藏＋running.js 旗标接线', () => {
  assert.match(index, /id="adviceEntry"[^>]*hidden|hidden[^>]*id="adviceEntry"/);
  assert.match(index, /href="\/training-advice"/);
  assert.match(running, /adviceEntry[^;]*hidden\s*=\s*!d\.training_advice_enabled/);
});

// ---------- 2.18.0 解释层：为什么这么练（details/summary）＋恢复上下文卡 ----------

test('解释层 HTML：details/summary 可展开＋恢复上下文面板＋离线/a11y 不变', () => {
  assert.match(html, /id="recoveryList"/, '恢复上下文列表');
  assert.match(html, /id="recoveryNote"/, '恢复上下文注记');
  assert.match(html, /aria-label="恢复上下文（近7天）"/, '恢复面板可访问名称');
  assert.match(html, /为什么这么练/, '可展开入口文案');
  // 原生 details/summary（移动端可用），无 div onclick、无 innerHTML
  assert.match(html, /createElement\('details'\)/);
  assert.match(html, /createElement\('summary'\)/);
  assert.doesNotMatch(html, /innerHTML/);
  assert.doesNotMatch(html, /https?:\/\//, '解释层不得引入外链');
});

test('解释层样式：只用三主题 token，无硬编码颜色', () => {
  const style = (html.match(/<style>([\s\S]*?)<\/style>/) || [])[1] || '';
  const used = [...new Set([...style.matchAll(/var\((--[a-z0-9-]+)/g)].map(m => m[1]))];
  for (const theme of ['clarion', 'nightlab', 'fieldnote']) {
    const block = themeCss.split(`html[data-theme=${theme}]`)[1].split('}')[0];
    for (const token of used) {
      assert.ok(block.includes(token + ':'), `${theme} 缺少 ${token}`);
    }
  }
  assert.doesNotMatch(style, /#[0-9a-fA-F]{3,8}\b/, '页面样式不得硬编码颜色');
});

test('纯函数 taWhyDescriptor：trigger 原样引用＋解读＋引用；无 why → null；确定性', () => {
  const M = loadPageModule().exports;
  const a = {
    rule_id: 'acwr-spike', severity: 'caution', text: 't',
    evidence: { source: 'load_analysis.build_load', window: { days: 90, end: '2026-11-18' },
                values: { acute_chronic_ratio: 1.62 } },
    rule_set_version: 'advice-rules-1',
    why: {
      trigger: { source: 'load_analysis.build_load', window: { days: 90, end: '2026-11-18' },
                 values: { acute_chronic_ratio: 1.62 } },
      reading: '急慢性负荷比（ACWR）衡量近期负荷相对长期基线的增长：比值越高，负荷上升越快。一般训练常识是放缓负荷增速，给身体适应时间。',
      refs: ['load_analysis.build_load'],
    },
  };
  const d = M.taWhyDescriptor(a);
  assert.equal(d.summary, '为什么这么练');
  assert.equal(d.lines.length, 3);
  // 触发数据行：source/窗口/数值原样（JSON.stringify 不改写）
  assert.ok(d.lines[0].includes('load_analysis.build_load'));
  assert.ok(d.lines[0].includes('"acute_chronic_ratio":1.62') || d.lines[0].includes('1.62'));
  assert.ok(d.lines[1].startsWith('解读：'));
  assert.ok(d.lines[2].startsWith('引用：'));
  // 无 why → null（不推断）
  assert.equal(M.taWhyDescriptor({ rule_id: 'x', evidence: {} }), null);
  assert.equal(M.taWhyDescriptor(null), null);
  // 确定性
  assert.deepEqual(M.taWhyDescriptor(a), d);
});

test('纯函数 taRecoveryRows/taRecoveryNote：有数据显示数值、无数据『暂无』、全空注记', () => {
  const M = loadPageModule().exports;
  // 全数据
  const fullRc = { has_recovery: true, window: { start: '2026-11-12', end: '2026-11-18', days: 7 },
                   sleep_avg_minutes: 330.0, stress_avg: 40, hrv_avg_ms: 31.3, body_battery_last_end: 55 };
  const full = M.taRecoveryRows(fullRc);
  assert.equal(full.length, 4);
  assert.ok(full[0][1].includes('330') && full[0][1].includes('分钟'), '睡眠数值＋单位');
  assert.ok(full[1][1].includes('40'), '压力数值');
  assert.ok(full[2][1].includes('31.3') && full[2][1].includes('ms'), 'HRV 数值＋单位');
  assert.ok(full[3][1].includes('55'), 'Body Battery 最近 end');
  assert.ok(!full.some(r => r[1] === null), '全数据无 null');
  assert.match(M.taRecoveryNote(fullRc), /2026-11-12.*2026-11-18/);
  // 部分数据：缺失指标 → null（UI 渲染为『暂无』）
  const partRc = { has_recovery: true, sleep_avg_minutes: 400.0, stress_avg: null, hrv_avg_ms: null, body_battery_last_end: null };
  const part = M.taRecoveryRows(partRc);
  assert.equal(part[0][1], '400 分钟/天');
  assert.equal(part[1][1], null);
  assert.equal(part[2][1], null);
  assert.equal(part[3][1], null);
  // 全空/缺省：四指标全 null＋无数据注记
  const empty = M.taRecoveryRows(null);
  assert.ok(empty.every(r => r[1] === null), '全空四指标 null');
  assert.match(M.taRecoveryNote(null), /暂无/);
  assert.match(M.taRecoveryNote({ has_recovery: false }), /暂无/);
  // 确定性
  assert.deepEqual(M.taRecoveryRows(partRc), part);
});

test('taRender 装配：why details 与恢复卡经 createElement/textContent（沙箱 DOM 可验）', () => {
  const M = loadPageModule().exports;
  // taAdviceItems 仍忠实（含 why 不影响既有描述符字段）
  const withWhy = {
    has_advice: true,
    advice: [{ rule_id: 'acwr-spike', severity: 'caution', text: 't',
               evidence: { source: 's', window: { d: 90 }, values: { r: 1.62 } },
               rule_set_version: 'advice-rules-1',
               why: { trigger: { source: 's', window: { d: 90 }, values: { r: 1.62 } },
                      reading: '解读句', refs: ['s'] } }],
    recovery_context: { has_recovery: false, sleep_avg_minutes: null, stress_avg: null,
                        hrv_avg_ms: null, body_battery_last_end: null },
    disclaimer: 'd', no_data_text: null, rule_set_version: 'advice-rules-1',
    days: 90, timezone: 'Asia/Shanghai', generated_at: 'g', explanation_version: 'advice-explain-1',
  };
  const items = M.taAdviceItems(withWhy);
  assert.equal(items[0].text, 't');
  // 口径行含解释层版本
  const rows = M.taMetaRows(withWhy);
  assert.ok(rows.some(r => r[0] === '解释层版本' && r[1] === 'advice-explain-1'));
});
