// P3 缺口批切片⑨ 长跑补给与饮水卡面板 UI 契约（node --test）。AGPL-3.0
// 锁定：nutrition.html 挂载点与接线（running.js、nutritionMount、onAuthReady 钩子、零外链）、
// 三主题 token（无硬编码颜色）、纯函数（时机/饮食/气候标签、过敏原文案、引用行，独立期望值）、
// 旗标关 404 → 面板不渲染、200 → 真实 DOM 渲染（四类时机卡＋选项＋过敏原标签＋替换＋引用/适用/停止/复核）、
// 本人偏好面板（复选回显/饮食/气候/保存）、空选项卡占位、保存偏好 PUT 契约。
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.join(__dirname, '..', '..');
const read = (p) => fs.readFileSync(path.join(ROOT, p), 'utf8');

const html = read('static/nutrition.html');
const running = read('static/running.js');
const common = read('static/common.js');
const themeCss = read('static/themes/theme-system.css');

// ---------- 页面接线与离线 ----------

test('nutrition.html 接线：加载 running.js、nutritionMount 挂载点、PAGE=nutrition、onAuthReady 钩子', () => {
  assert.match(html, /<html lang="zh-CN"/);
  assert.match(html, /name="viewport"/);
  assert.match(html, /window\.PAGE\s*=\s*'nutrition'/);
  assert.match(html, /src="\/common\.js"/);
  assert.match(html, /src="\/running\.js"/, '补给卡面板经 running.js 对接');
  assert.match(html, /id="nutritionMount"/, '面板挂载点存在');
  const mount = html.match(/<div id="nutritionMount"[^>]*>([\s\S]*?)<\/div>/);
  assert.ok(mount, 'nutritionMount 须为自闭合空容器');
  assert.equal(mount[1].trim(), '');
  const inline = [...html.matchAll(/<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)<\/script>/g)].map(m => m[1]).join('\n');
  assert.match(inline, /function onAuthReady/);
  assert.match(inline, /rmReady/);
  assert.ok(html.indexOf('src="/running.js"') < html.indexOf('function onAuthReady'),
    'running.js 须先于内联 onAuthReady 定义加载');
});

test('nutrition.html 零外链（新页面零外部请求）', () => {
  const ext = [...html.matchAll(/https?:\/\/[^\s"']+/g)].map(m => m[0]);
  assert.deepEqual(ext, []);
  assert.doesNotMatch(html, /@import/);
});

test('common.js 导航：补给卡入口默认隐藏、经 /api/running/nutrition 探针显隐', () => {
  assert.match(common, /navNutritionItem/);
  assert.match(common, /['"]\/nutrition['"]/);
  assert.match(common, /apiFetch\(['"]\/api\/running\/nutrition['"]/);
  // 默认隐藏（与 videos/training-advice 同范式）：nutrition 在 hidden 判定链中
  assert.match(common, /it\[0\] === 'nutrition'/, 'nutrition 导航项须默认隐藏（旗标关＝零行为变化）');
});

test('三主题 token：面板样式只引用三主题都定义的变量，无硬编码颜色', () => {
  const style = (html.match(/<style>([\s\S]*?)<\/style>/) || [])[1] || '';
  assert.ok(style.length > 0, 'nutrition.html 须有面板样式块');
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
});

test('running.js 补给卡代码：无 innerHTML、apiFetch 补给 API、no-store、会话守卫、node 可测缝', () => {
  const marker = running.indexOf('// ---- 长跑补给与饮水卡面板');
  const code = running.slice(marker);
  assert.ok(marker > 0 && code.length > 0, 'running.js 须含补给卡面板段');
  assert.doesNotMatch(code, /innerHTML/, '一律 textContent，禁止 innerHTML');
  assert.match(running, /apiFetch\(['"]\/api\/running\/nutrition['"]/);
  assert.match(running, /cache:\s*['"]no-store['"]/);
  assert.match(running, /poserun_token/, '会话切换守卫');
  assert.match(running, /module\.exports/, 'node 可测缝');
  assert.match(running, /if\(window\.PAGE==='nutrition'\)\s*await rmNutrition\(\)/, 'rmReady 按 PAGE=nutrition 分发');
});

// ---------- 纯函数与 DOM 构建（vm 沙箱加载 running.js） ----------

function loadRunning(apiFetchImpl) {
  const makeEl = (tag) => {
    const el = {
      tagName: tag, attrs: {}, children: [], style: {}, dataset: {},
      value: '', disabled: false, selected: false, checked: false, type: '',
      setAttribute(k, v) { this.attrs[k] = String(v); },
      getAttribute(k) { return this.attrs[k] ?? null; },
      append(...nodes) { this.children.push(...nodes); },
      appendChild(n) { this.children.push(n); return n; },
      replaceChildren(...nodes) { this.children = nodes; },
      addEventListener() {}, remove() {},
      _walk(pred, out) { (this.children || []).forEach(c => { if (pred(c)) out.push(c); c._walk(pred, out); }); },
      querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
      querySelectorAll(sel) {
        const byId = sel.startsWith('#');
        const key = sel.replace(/^[.#]/, '');
        const out = [];
        this._walk(c => (byId ? c.id === key : (c.className || '').split(/\s+/).includes(key)), out);
        return out;
      },
      set textContent(v) { this._text = String(v); }, get textContent() { return this._text || ''; },
      classList: { add() {}, remove() {} },
    };
    if (tag === 'select') {
      Object.defineProperty(el, 'value', {
        get() { const o = this.children.find(c => c.selected); return o ? o.value : ''; },
        set(v) { this.children.forEach(c => { c.selected = (c.value === v); }); },
      });
    }
    return el;
  };
  const mount = makeEl('div');
  mount.id = 'nutritionMount';
  const sandbox = {
    module: { exports: {} },
    console,
    authToken: 'synthetic-token',
    authUser: { id: 1 },
    window: { addEventListener() {}, PAGE: 'nutrition', location: { reload() {} } },
    document: {
      getElementById: (id) => (id === 'nutritionMount' ? mount : null),
      createElement: makeEl,
      createTextNode: (t) => ({ text: t, children: [], className: '', _walk() {} }),
      documentElement: { setAttribute() {}, getAttribute: () => 'clarion' },
      addEventListener() {},
    },
    localStorage: { getItem: () => 'synthetic-token', setItem() {}, removeItem() {} },
    location: { href: '', reload() {} },
    apiFetch: apiFetchImpl || (async () => { throw new Error('不应发请求'); }),
    setTimeout, clearTimeout, setInterval: () => 0, clearInterval() {},
  };
  sandbox.window.localStorage = sandbox.localStorage;
  vm.createContext(sandbox);
  vm.runInContext(running, sandbox, { filename: 'running.js' });
  return { exports: sandbox.module.exports, mount, sandbox };
}

const REFERENCES = {
  acsm_nutrition: { citation: 'ACSM 运动营养立场文件（2016）', doi: '10.1249/MSS.0000000000000852', pmid: null },
  acsm_fluid: { citation: 'ACSM 补液立场文件（2007）', doi: null, pmid: '17277604' },
};
const ALLERGEN_LABELS = { gluten: '麸质', dairy: '乳制品', egg: '蛋类', soy: '大豆', nut: '坚果', fish: '鱼类' };

function nutritionPayload(opts) {
  opts = opts || {};
  // 已按偏好（排除麸质）过滤后的结果：跑前只剩米饭；excluded_count=1（面包被排除）。
  const cards = [
    { timing: 'pre', title: '跑前补给', summary: '以熟悉的主食为主。',
      applies_to: '建议 ≥60min 长跑前 1–4 小时。', references: ['acsm_nutrition'],
      stop_notice: '如出现疼痛/不适，请停止并咨询专业人士。', review_version: '2026-11-24',
      options: [
        { name: '米饭', allergens: [], guidance: '熟悉的主食，易消化。', swaps: [] },
      ] },
    { timing: 'during', title: '跑中补给', summary: '按强度/时长给碳水选项。',
      applies_to: '持续 ≥60min。', references: ['acsm_nutrition'],
      stop_notice: '如出现疼痛/不适，请停止并咨询专业人士。', review_version: '2026-11-24',
      options: [
        { name: '运动饮料', allergens: [], guidance: '含碳水与电解质。', swaps: [] },
      ] },
    { timing: 'post', title: '跑后恢复餐', summary: '碳水＋蛋白。',
      applies_to: '跑后尽快。', references: ['acsm_nutrition'],
      stop_notice: '如出现疼痛/不适，请停止并咨询专业人士。', review_version: '2026-11-24',
      options: [
        { name: '米饭配豆腐', allergens: ['soy'], guidance: '碳水＋植物蛋白。',
          swaps: [{ name: '米饭配鸡蛋', allergens: ['egg'] }] },
      ] },
    { timing: 'hydration', title: '饮水', summary: '按气候/时长给范围与原则。',
      applies_to: '全程。', references: ['acsm_fluid'],
      stop_notice: '如出现疼痛/不适，请停止并咨询专业人士。', review_version: '2026-11-24',
      options: [
        { name: '按渴感饮水', allergens: [], guidance: '按渴感与尿色自我监测，不推精确升数。', swaps: [] },
      ] },
  ];
  if (opts.emptyPre) cards[0].options = [];
  return {
    enabled: true,
    references: REFERENCES,
    allergen_labels: ALLERGEN_LABELS,
    allergen_codes: ['gluten', 'dairy', 'egg', 'soy', 'nut', 'fish'],
    diet_patterns: ['omnivore', 'vegetarian', 'vegan'],
    climate_hints: ['temperate', 'hot_humid', 'cold'],
    cards,
    pref: { allergens_exclude: ['gluten'], diet_pattern: 'omnivore', climate_hint: 'temperate', updated_at: null },
    excluded_options: 1,
    disclaimer: '一般性信息，不诊断、不开处方；无个体汗率不推精确升数，不做减重处方。',
  };
}

test('纯函数 nutritionTimingLabel / nutritionDietLabel / nutritionClimateLabel', () => {
  const M = loadRunning().exports;
  assert.equal(M.nutritionTimingLabel('pre'), '跑前');
  assert.equal(M.nutritionTimingLabel('during'), '跑中');
  assert.equal(M.nutritionTimingLabel('post'), '跑后');
  assert.equal(M.nutritionTimingLabel('hydration'), '饮水');
  assert.equal(M.nutritionTimingLabel('bogus'), '', '未知时机不推断');
  assert.equal(M.nutritionDietLabel('omnivore'), '杂食');
  assert.equal(M.nutritionDietLabel('vegetarian'), '素食（含蛋奶）');
  assert.equal(M.nutritionDietLabel('vegan'), '纯素');
  assert.equal(M.nutritionDietLabel('bogus'), '');
  assert.equal(M.nutritionClimateLabel('temperate'), '温和');
  assert.equal(M.nutritionClimateLabel('hot_humid'), '湿热');
  assert.equal(M.nutritionClimateLabel('cold'), '寒冷');
  assert.equal(M.nutritionClimateLabel('all'), '全气候');
  assert.equal(M.nutritionClimateLabel('bogus'), '');
});

test('纯函数 nutritionAllergenText / nutritionRefLine（独立期望值）', () => {
  const M = loadRunning().exports;
  assert.equal(M.nutritionAllergenText([], ALLERGEN_LABELS), '无常见过敏原');
  assert.equal(M.nutritionAllergenText(['soy'], ALLERGEN_LABELS), '大豆');
  assert.equal(M.nutritionAllergenText(['gluten', 'egg'], ALLERGEN_LABELS), '麸质、蛋类');
  assert.equal(M.nutritionAllergenText(['unknown'], ALLERGEN_LABELS), 'unknown', '未知码原样回显');
  assert.equal(M.nutritionAllergenText(null, ALLERGEN_LABELS), '无常见过敏原');
  assert.equal(M.nutritionRefLine(['acsm_nutrition'], REFERENCES),
    'ACSM 运动营养立场文件（2016）（DOI 10.1249/MSS.0000000000000852）');
  assert.equal(M.nutritionRefLine(['acsm_fluid'], REFERENCES),
    'ACSM 补液立场文件（2007）（PMID 17277604）');
  assert.equal(M.nutritionRefLine(['acsm_nutrition', 'acsm_fluid'], REFERENCES),
    'ACSM 运动营养立场文件（2016）（DOI 10.1249/MSS.0000000000000852）；ACSM 补液立场文件（2007）（PMID 17277604）');
  assert.equal(M.nutritionRefLine(['missing'], REFERENCES), 'missing', '未知引用原样回显');
  assert.equal(M.nutritionRefLine([], REFERENCES), '');
});

test('rmNutrition：旗标关（404）→ 明确不可用提示（非空壳）', async () => {
  const { exports: M, mount, sandbox } = loadRunning(async () => ({
    status: 404, ok: false, json: async () => ({ error: '营养卡未启用' }),
  }));
  sandbox.rmSetModules({ nutrition_enabled: true });   // r31：env 旗标开＋owner 关闭＝API 404（明确拒绝 UI）
  await M.rmNutrition();
  assert.equal(mount.children.length, 1, '404＝渲染明确不可用提示');
  const msg = mount.children[0];
  assert.equal(msg.id, 'moduleUnavailable');
  // 操作区已移除（无卡片、无偏好表单）
  assert.equal(mount.querySelectorAll('.nutrition-card').length, 0, '操作区已移除');
  assert.equal(mount.querySelectorAll('#nutritionPref').length, 0, '偏好表单已移除');
});

function findAll(root, pred) {
  const out = [];
  (function walk(n) { (n.children || []).forEach(c => { if (pred(c)) out.push(c); walk(c); }); })(root);
  return out;
}

test('rmNutrition：200 → 四类时机卡真实 DOM 渲染、过敏原标签、替换、引用/适用/停止/复核', async () => {
  const { exports: M, mount, sandbox } = loadRunning(async () => ({
    status: 200, ok: true, json: async () => nutritionPayload(),
  }));
  sandbox.rmSetModules({ nutrition_enabled: true });   // r31：模块启用＝请求照发（门控放行）
  await M.rmNutrition();
  assert.equal(mount.children.length, 1);
  const panel = mount.children[0];
  assert.equal(panel.id, 'nutritionPanel');
  // 四类时机卡齐全
  const cards = findAll(panel, c => c.className === 'nutrition-card');
  assert.deepEqual(cards.map(c => c.attrs['data-timing']), ['pre', 'during', 'post', 'hydration']);
  // 跑前只剩米饭（麸质已排除）
  const pre = panel.querySelector('#nutritionCard-pre');
  const preOpts = findAll(pre, c => c.className === 'nutrition-option');
  assert.equal(preOpts.length, 1);
  assert.equal(preOpts[0].querySelector('.nutrition-option-name').textContent, '米饭');
  assert.equal(preOpts[0].querySelector('.nutrition-allergen').textContent, '过敏原：无常见过敏原');
  // 跑后替换项＋过敏原标签
  const post = panel.querySelector('#nutritionCard-post');
  const postOpt = findAll(post, c => c.className === 'nutrition-option')[0];
  assert.equal(postOpt.querySelector('.nutrition-allergen').textContent, '过敏原：大豆');
  const swaps = findAll(postOpt, c => c.className === 'nutrition-swap');
  assert.deepEqual(swaps.map(s => s.textContent), ['可换：米饭配鸡蛋（蛋类）']);
  // 引用行（含 DOI/PMID）
  const preRefs = pre.querySelector('.nutrition-refs').textContent;
  assert.ok(preRefs.includes('ACSM 运动营养立场文件'), preRefs);
  assert.ok(preRefs.includes('DOI 10.1249/MSS.0000000000000852'), preRefs);
  const hydRefs = panel.querySelector('#nutritionCard-hydration').querySelector('.nutrition-refs').textContent;
  assert.ok(hydRefs.includes('PMID 17277604'), hydRefs);
  // 适用条件/停止提示/复核版本
  assert.match(pre.querySelector('.nutrition-applies').textContent, /适用条件：/);
  assert.match(pre.querySelector('.nutrition-stop').textContent, /停止并咨询专业人士/);
  assert.equal(pre.querySelector('.nutrition-review').textContent, '复核版本：2026-11-24');
  // 排除徽标＋免责声明
  assert.equal(panel.querySelector('.nutrition-badge').textContent, '已按偏好排除 1 项');
  assert.match(panel.querySelector('.nutrition-disclaimer').textContent, /不诊断、不开处方/);
});

test('rmNutrition：空选项卡 → 占位文案（偏好过滤后无选项）', async () => {
  const { exports: M, mount, sandbox } = loadRunning(async () => ({
    status: 200, ok: true, json: async () => nutritionPayload({ emptyPre: true }),
  }));
  sandbox.rmSetModules({ nutrition_enabled: true });   // r31：模块启用＝请求照发（门控放行）
  await M.rmNutrition();
  const pre = mount.children[0].querySelector('#nutritionCard-pre');
  assert.equal(findAll(pre, c => c.className === 'nutrition-option').length, 0);
  assert.match(pre.querySelector('.nutrition-empty').textContent, /暂无可选选项/);
});

test('主餐全被过滤时仍列兼容替换及其自身过敏原，不显示空态', async () => {
  const data = nutritionPayload({emptyPre:true});
  data.cards.find(c=>c.timing==='pre').compatible_swaps = [
    {name:'米饭配豆腐',allergens:['soy']}, {name:'饭团',allergens:[]}
  ];
  const {exports:M,mount,sandbox} = loadRunning(async()=>({status:200,ok:true,json:async()=>data}));
  sandbox.rmSetModules({ nutrition_enabled: true });   // r31：模块启用＝请求照发（门控放行）
  await M.rmNutrition();
  const pre = mount.children[0].querySelector('#nutritionCard-pre');
  assert.ok(!pre.querySelector('.nutrition-empty'));
  for(const label of ['米饭配豆腐（过敏原：大豆）','饭团（过敏原：未标注常见过敏原，请核对包装）'])
    assert.ok(findAll(pre, c=>c.textContent===label).length);
});

test('本人偏好面板：复选回显排除项、饮食/气候选择、保存按钮', async () => {
  const { exports: M, mount, sandbox } = loadRunning(async () => ({
    status: 200, ok: true, json: async () => nutritionPayload(),
  }));
  sandbox.rmSetModules({ nutrition_enabled: true });   // r31：模块启用＝请求照发（门控放行）
  await M.rmNutrition();
  const pref = mount.children[0].querySelector('#nutritionPref');
  assert.ok(pref, '偏好面板存在');
  const checks = pref.querySelectorAll('.nutrition-allergen-check');
  assert.equal(checks.length, 6, '六类过敏原复选');
  const gluten = checks.find(c => c.value === 'gluten');
  assert.equal(gluten.checked, true, '已排除麸质回显勾选');
  assert.equal(checks.find(c => c.value === 'soy').checked, false);
  assert.equal(pref.querySelector('#nutritionDiet').value, 'omnivore');
  assert.equal(pref.querySelector('#nutritionClimate').value, 'temperate');
  assert.ok(pref.querySelector('#nutritionPrefSave'), '保存按钮存在');
});

test('保存偏好：勾选过敏原 → PUT /api/running/nutrition/pref 契约＋刷新', async () => {
  const calls = [];
  const { exports: M, mount, sandbox } = loadRunning(async (url, opts) => {
    calls.push({ url, method: (opts && opts.method) || 'GET', body: opts && opts.body });
    if (url === '/api/running/nutrition/pref' && opts && opts.method === 'PUT') {
      return { status: 200, ok: true, json: async () => ({ pref: JSON.parse(opts.body) }) };
    }
    return { status: 200, ok: true, json: async () => nutritionPayload() };
  });
  sandbox.rmSetModules({ nutrition_enabled: true });   // r31：模块启用＝请求照发（门控放行）
  await M.rmNutrition();
  const pref = mount.children[0].querySelector('#nutritionPref');
  // 勾选大豆（原本未排除）
  pref.querySelectorAll('.nutrition-allergen-check').find(c => c.value === 'soy').checked = true;
  pref.querySelector('#nutritionPrefSave').onclick();
  await new Promise(r => setTimeout(r, 20));
  const put = calls.find(c => c.method === 'PUT');
  assert.ok(put, '须发 PUT 保存偏好');
  assert.equal(put.url, '/api/running/nutrition/pref');
  const body = JSON.parse(put.body);
  assert.deepEqual(body.allergens_exclude.sort(), ['gluten', 'soy']);
  assert.equal(body.diet_pattern, 'omnivore');
  assert.equal(body.climate_hint, 'temperate');
  // 保存后刷新（再次 GET 卡片）
  assert.ok(calls.filter(c => c.url === '/api/running/nutrition' && c.method === 'GET').length >= 2,
    '保存后须重新拉取卡片');
});