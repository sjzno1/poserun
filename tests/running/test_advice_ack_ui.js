// r42c 建议采纳/忽略/撤销 UI 契约（node --test）。AGPL-3.0
// 锁定：ack 脚本纯函数（徽标/动作描述符三态）、DOM 装配走 createElement（零 innerHTML）、
// 离线零外链、旗标门控注入形态（主脚本零 ack 痕迹；页面只在 {% if ack %} 守卫内引入门控
// 脚本与 CSS），以及 jinja 门控缺席时主脚本可裸加载（关态＝基线装配不动）。
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.join(__dirname, '..', '..');
const read = (p) => fs.readFileSync(path.join(ROOT, p), 'utf8');

const html = read('running/training-advice.html');
const jinja = read('running/advice-ack-script.jinja');

function loadAckModule() {
  const m = jinja.match(/<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)<\/script>/);
  assert(m, 'advice-ack-script.jinja 必须包含内联脚本');
  const els = [];
  const makeEl = (tag) => {
    const el = {
      tagName: tag, attrs: {}, children: [], style: {}, dataset: {},
      setAttribute(k, v) { this.attrs[k] = String(v); },
      getAttribute(k) { return this.attrs[k] ?? null; },
      append(...nodes) { this.children.push(...nodes); },
      addEventListener() {},
      set textContent(v) { this._text = String(v); }, get textContent() { return this._text || ''; },
    };
    els.push(el);
    return el;
  };
  const sandbox = {
    document: {
      createElement: makeEl,
      getElementById: (id) => (id === '__probe__' ? null : (sandbox.__byId[id] || null)),
    },
    window: {},
    authToken: 'tok',
    apiFetch: async () => { throw new Error('not-in-test'); },
    taLoad: () => {},
    JSON, console,
    module: { exports: {} },
    __byId: {},
  };
  // 裸加载（无 taRender 全局）不得抛：包装段必须 typeof 守卫。
  vm.runInNewContext(m[1], sandbox, { filename: 'advice-ack-script.jinja' });
  return { mod: sandbox.module.exports, els, sandbox, makeEl };
}

test('关态前提：主脚本模板零 ack 符号；ack 注入只在两处 {% if ack %} 守卫内', () => {
  const scripts = [...html.matchAll(/<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)<\/script>/g)].map(x => x[1]);
  assert(scripts.length >= 1);
  const main = scripts[scripts.length - 1];   // 最后一个内联脚本＝基线主脚本（ack 脚本走独立门控 include）
  for (const tok of ['taAck', 'TA_ACK', 'advice_id', 'ack_state', 'ta-ack']) {
    assert(!main.includes(tok), `主脚本泄漏 ack 符号: ${tok}`);
  }
  assert((html.match(/\{% if ack %\}/g) || []).length === 2, 'CSS 守卫＋include 守卫共两处');
  assert(html.includes("{% if ack %}{% include 'advice-ack-script.jinja' %}{% endif %}"),
         '页面必须经旗标守卫引入门控脚本（关态整体不渲染＝基线逐字节）');
  // CSS 追加段必须在守卫内部（关态零泄漏）
  const g1 = html.slice(html.indexOf('{% if ack %}'), html.indexOf('{% endif %}'));
  assert(g1.includes('.ta-ack') && !html.slice(0, html.indexOf('{% if ack %}')).includes('.ta-ack'));
});

test('taAckUi：未处理态无徽标，动作＝采纳/忽略（C.2 人工批准入口）', () => {
  const { mod } = loadAckModule();
  const ui = mod.taAckUi(null);
  assert.strictEqual(ui.badge, null);
  assert.strictEqual(ui.actions.map(a => a.next).join(','), 'adopted,dismissed');
  assert.strictEqual(ui.actions.map(a => a.label).join(','), '采纳,忽略');
});

test('taAckUi：adopted→已采纳徽标＋忽略/撤销；dismissed→已忽略＋采纳/撤销', () => {
  const { mod } = loadAckModule();
  const a = mod.taAckUi('adopted');
  assert.strictEqual(a.badge, '已采纳');
  assert.strictEqual(a.tone, 'ta-ack-adopted');
  assert.strictEqual(a.actions.map(x => x.next).join(','), 'dismissed,cleared');
  assert.strictEqual(a.actions.map(x => x.label).join(','), '忽略,撤销');
  const d = mod.taAckUi('dismissed');
  assert.strictEqual(d.badge, '已忽略');
  assert.strictEqual(d.tone, 'ta-ack-dismissed');
  assert.strictEqual(d.actions.map(x => x.next).join(','), 'adopted,cleared');
  assert.strictEqual(d.actions.map(x => x.label).join(','), '采纳,撤销');
});

test('taAckUi：未知态一律按未处理渲染（不谎称状态）', () => {
  const { mod } = loadAckModule();
  assert.deepStrictEqual(mod.taAckUi('weird'), mod.taAckUi(null));
});

test('taAckDecorate：与 payload.advice 同序装配徽标/按钮，data 属性携带 id 与目标态', () => {
  const { mod, sandbox, makeEl } = loadAckModule();
  const li0 = makeEl('li');
  const li1 = makeEl('li');
  sandbox.__byId.adviceList = { children: [li0, li1] };
  const payload = { advice: [
    { advice_id: 'a'.repeat(16), ack_state: 'adopted', text: 'T1' },
    { advice_id: 'b'.repeat(16), ack_state: null, text: 'T2' },
  ] };
  mod.taAckDecorate(payload);
  const wrap0 = li0.children[0], wrap1 = li1.children[0];
  assert.strictEqual(wrap0.className, 'ta-ack');
  assert.strictEqual(wrap0.children[0].textContent, '已采纳');       // 徽标在前
  assert.strictEqual(wrap0.children[0].getAttribute('data-ack-state'), 'adopted');
  assert.strictEqual(wrap0.children.slice(1).map(b => b.getAttribute('data-ack-next')).join(','),
                     'dismissed,cleared');
  assert.strictEqual(wrap0.children[1].getAttribute('data-advice-id'), 'a'.repeat(16));
  assert.strictEqual(wrap1.children.length, 2);                      // 未处理＝无徽标＋两按钮
  assert.strictEqual(wrap1.children.map(b => b.getAttribute('data-ack-next')).join(','),
                     'adopted,dismissed');
});

test('taAckDecorate：空载荷/缺 id 不装配（不造假入口）', () => {
  const { mod, sandbox, makeEl } = loadAckModule();
  const li0 = makeEl('li');
  sandbox.__byId.adviceList = { children: [li0] };
  mod.taAckDecorate(null);
  mod.taAckDecorate({ advice: [] });
  mod.taAckDecorate({ advice: [{ text: '无 id' }] });
  assert.strictEqual(li0.children.length, 0);
  sandbox.__byId.adviceList = null;
  mod.taAckDecorate({ advice: [{ advice_id: 'c'.repeat(16) }] });    // 列表缺失也绝不抛
});

test('ack 脚本红线：无 innerHTML 赋值、无外链、无 http(s)://；导出面齐（node 可测缝）', () => {
  const code = jinja.match(/<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)<\/script>/)[1];
  assert(!/\.innerHTML\s*=/.test(code), '禁止给 innerHTML 赋值（jinja 注释文字除外）');
  assert(!jinja.includes('http://') && !jinja.includes('https://'));
  const { mod } = loadAckModule();
  assert.strictEqual(typeof mod.taAckUi, 'function');
  assert.strictEqual(typeof mod.taAckDecorate, 'function');
});
