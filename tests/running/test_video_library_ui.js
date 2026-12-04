// P3 缺口批切片⑧ 入门动作视频库面板 UI 契约（node --test）。AGPL-3.0
// 锁定：videos.html 挂载点与接线（running.js、videoMount、onAuthReady 钩子、零外链）、
// 三主题 token（无硬编码颜色）、纯函数（角度标签/状态/类别路径/条目文案/授权行/慢放速率/
// 树扁平化，独立期望值）、旗标关 404 → 面板不渲染、200 → 真实 DOM 渲染（类别浏览）、
// 慢放速率切换（0.25/0.5/0.75/1 → playbackRate）、文字替代面板、到期条目不显示（UI 兜底）。
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.join(__dirname, '..', '..');
const read = (p) => fs.readFileSync(path.join(ROOT, p), 'utf8');

const html = read('static/videos.html');
const running = read('static/running.js');
const common = read('static/common.js');
const themeCss = read('static/themes/theme-system.css');

// ---------- 页面接线与离线 ----------

test('videos.html 接线：加载 running.js、videoMount 挂载点、PAGE=videos、onAuthReady 钩子', () => {
  assert.match(html, /<html lang="zh-CN"/);
  assert.match(html, /name="viewport"/);
  assert.match(html, /window\.PAGE\s*=\s*'videos'/);
  assert.match(html, /src="\/common\.js"/);
  assert.match(html, /src="\/running\.js"/, '视频库面板经 running.js 对接');
  assert.match(html, /id="videoMount"/, '面板挂载点存在');
  const mount = html.match(/<div id="videoMount"[^>]*>([\s\S]*?)<\/div>/);
  assert.ok(mount, 'videoMount 须为自闭合空容器');
  assert.equal(mount[1].trim(), '');
  const inline = [...html.matchAll(/<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)<\/script>/g)].map(m => m[1]).join('\n');
  assert.match(inline, /function onAuthReady/);
  assert.match(inline, /rmReady/);
  assert.ok(html.indexOf('src="/running.js"') < html.indexOf('function onAuthReady'),
    'running.js 须先于内联 onAuthReady 定义加载');
});

test('videos.html 零外链（含 bootcdn 也不允许：新页面零外部请求）', () => {
  const ext = [...html.matchAll(/https?:\/\/[^\s"']+/g)].map(m => m[0]);
  assert.deepEqual(ext, []);
  assert.doesNotMatch(html, /@import/);
});

test('common.js 导航：视频库入口默认隐藏、经 /api/running/videos 探针显隐', () => {
  assert.match(common, /navVideosItem/);
  assert.match(common, /['"]\/videos['"]/);
  assert.match(common, /apiFetch\(['"`]\/api\/running\/videos['"`]/);
  // 默认隐藏（与 training-load/training-advice 同范式）
  const hiddenLine = common.split('\n').find(l => l.includes("'videos'") && l.includes('display: none'));
  assert.ok(hiddenLine !== undefined || /'videos'[^;]*display: none/.test(common),
    '视频库导航项须默认隐藏（旗标关＝零行为变化）');
});

test('三主题 token：面板样式只引用三主题都定义的变量，无硬编码颜色', () => {
  const style = (html.match(/<style>([\s\S]*?)<\/style>/) || [])[1] || '';
  assert.ok(style.length > 0, 'videos.html 须有面板样式块');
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

test('running.js 视频库代码：无 innerHTML、apiFetch 视频库 API、no-store、会话守卫、node 可测缝', () => {
  const marker = running.indexOf('// ---- 入门动作视频库面板');
  const videoCode = running.slice(marker);
  assert.ok(marker > 0 && videoCode.length > 0, 'running.js 须含视频库面板段');
  assert.doesNotMatch(videoCode, /innerHTML/, '一律 textContent，禁止 innerHTML');
  assert.match(running, /apiFetch\(['"`]\/api\/running\/videos['"`]/);
  assert.match(running, /cache:\s*['"]no-store['"]/);
  assert.match(running, /poserun_token/, '会话切换守卫');
  assert.match(running, /module\.exports/, 'node 可测缝');
  assert.match(running, /if\(window\.PAGE==='videos'\)\s*await rmVideoLibrary\(\)/, 'rmReady 按 PAGE=videos 分发');
});

// ---------- 纯函数与 DOM 构建（vm 沙箱加载 running.js） ----------

function loadRunning(apiFetchImpl) {
  const makeEl = (tag) => {
    const el = {
      tagName: tag, attrs: {}, children: [], style: {}, dataset: {},
      value: '', disabled: false, selected: false, playbackRate: 1,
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
    if (tag === 'select') {
      Object.defineProperty(el, 'value', {
        get() { const o = this.children.find(c => c.selected); return o ? o.value : ''; },
        set(v) { this.children.forEach(c => { c.selected = (c.value === v); }); },
      });
    }
    return el;
  };
  const mount = makeEl('div');
  mount.id = 'videoMount';
  const sandbox = {
    module: { exports: {} },
    console,
    authToken: 'synthetic-token',
    authUser: { id: 1 },
    window: { addEventListener() {}, PAGE: 'videos', location: { reload() {} } },
    document: {
      getElementById: (id) => (id === 'videoMount' ? mount : null),
      createElement: makeEl,
      createTextNode: (t) => ({ text: t }),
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

function catalogPayload(opts) {
  opts = opts || {};
  const items = [
    { id: 'a1'.padEnd(32, '0'), title: '马克操', category: '第一周期动作库/技术训练',
      rel_path: '第一周期动作库/技术训练/马克操.mp4', format: 'mp4', angle: 'side',
      text_alt: '原地小步快速交替，脚跟轻点。', source: '自制（书面）', author: '教练组',
      consent_ref: '肖像同意', license_expiry: null, hidden: false, status: 'active' },
    { id: 'b2'.padEnd(32, '0'), title: '小马垫步', category: '第一周期动作库/技术训练',
      rel_path: '第一周期动作库/技术训练/小马垫步.mp4', format: 'mp4', angle: 'front',
      text_alt: null, source: null, author: null, consent_ref: null,
      license_expiry: null, hidden: false, status: 'active' },
  ];
  if (opts.withExpired) {
    items.push({ id: 'c3'.padEnd(32, '0'), title: '已到期', category: '第一周期动作库/技术训练',
      rel_path: 'x.mp4', format: 'mp4', angle: null, text_alt: null, source: null,
      author: null, consent_ref: null, license_expiry: '2026-01-01T00:00:00+00:00',
      hidden: false, status: 'expired' });
  }
  if (opts.withHidden) {
    items.push({ id: 'd4'.padEnd(32, '0'), title: '已下架', category: '第一周期动作库/技术训练',
      rel_path: 'y.mp4', format: 'mp4', angle: null, text_alt: null, source: null,
      author: null, consent_ref: null, license_expiry: null,
      hidden: true, status: 'active' });
  }
  return {
    enabled: true,
    count: items.length - (opts.withExpired ? 1 : 0) - (opts.withHidden ? 1 : 0),
    tree: [{
      category: '第一周期动作库',
      items: [],
      children: [{ category: '第一周期动作库/技术训练', items, children: [] }],
    }],
  };
}

test('纯函数 videoAngleLabel / videoStatusText / videoRateLabel', () => {
  const M = loadRunning().exports;
  assert.equal(M.videoAngleLabel('side'), '侧面');
  assert.equal(M.videoAngleLabel('front'), '正面');
  assert.equal(M.videoAngleLabel('back'), '背面');
  assert.equal(M.videoAngleLabel('top'), '俯视');
  assert.equal(M.videoAngleLabel('bogus'), '', '未知角度不推断');
  assert.equal(M.videoAngleLabel(null), '');
  assert.equal(M.videoStatusText('active'), '可播放');
  assert.equal(M.videoStatusText('expired'), '已到期下架');
  assert.equal(M.videoStatusText('bogus'), '');
  assert.equal(M.videoRateLabel(0.25), '0.25×');
  assert.equal(M.videoRateLabel(0.5), '0.5×');
  assert.equal(M.videoRateLabel(0.75), '0.75×');
  assert.equal(M.videoRateLabel(1), '1×');
  assert.equal(M.videoRateLabel('bogus'), '');
});

test('纯函数 videoCategoryPath / videoItemText / videoLicenseLine', () => {
  const M = loadRunning().exports;
  assert.equal(M.videoCategoryPath('第一周期动作库/技术训练'), '第一周期动作库 / 技术训练');
  assert.equal(M.videoCategoryPath('(root)'), '(root)');
  assert.equal(M.videoCategoryPath(''), '');
  assert.equal(M.videoItemText({ title: '马克操', angle: 'side' }), '马克操 · 侧面');
  assert.equal(M.videoItemText({ title: '小马垫步', angle: null }), '小马垫步');
  assert.equal(M.videoItemText({}), '');
  const full = { source: '自制（书面）', author: '教练组', consent_ref: '肖像同意',
    license_expiry: '2027-06-30T00:00:00+00:00' };
  assert.equal(M.videoLicenseLine(full),
    '授权依据：自制（书面） · 作者：教练组 · 肖像同意：肖像同意 · 授权至 2027-06-30');
  assert.equal(M.videoLicenseLine({}), '授权信息待登记');
  assert.equal(M.videoLicenseLine(null), '授权信息待登记');
  assert.equal(M.videoLicenseLine({ author: '教练组' }), '作者：教练组');
});

test('纯函数 videoCatalogItems：树扁平化、到期/下架条目不渲染（UI 兜底）', () => {
  const M = loadRunning().exports;
  const p = catalogPayload({ withExpired: true, withHidden: true });
  const items = M.videoCatalogItems(p.tree);
  assert.deepEqual(items.map(i => i.title), ['马克操', '小马垫步']);
  assert.deepEqual(M.videoCatalogItems([]), []);
  assert.deepEqual(M.videoCatalogItems(null), []);
});

test('rmVideoLibrary：旗标关（404）→ 明确不可用提示（非空壳）', async () => {
  const { exports: M, mount, sandbox } = loadRunning(async () => ({
    status: 404, json: async () => ({ error: '视频库未启用' }),
  }));
  sandbox.rmSetModules({ video_library_enabled: true });   // r31：模块启用＝请求照发（门控放行）
  await M.rmVideoLibrary();
  assert.equal(mount.children.length, 1, '404＝渲染明确不可用提示');
  const msg = mount.children[0];
  assert.equal(msg.id, 'moduleUnavailable');
  // 操作区已移除（无视频列表）
  const items = (msg.children || []).filter(c => (c.className || '').includes('video-item'));
  assert.equal(items.length, 0, '操作区已移除');
});

function findAll(root, pred) {
  const out = [];
  (function walk(n) { (n.children || []).forEach(c => { if (pred(c)) out.push(c); walk(c); }); })(root);
  return out;
}

test('rmVideoLibrary：200 → 类别浏览真实 DOM 渲染、到期条目不显示', async () => {
  const { exports: M, mount, sandbox } = loadRunning(async () => ({
    status: 200, ok: true, json: async () => catalogPayload({ withExpired: true }),
  }));
  sandbox.rmSetModules({ video_library_enabled: true });   // r31：模块启用＝请求照发（门控放行）
  await M.rmVideoLibrary();
  assert.equal(mount.children.length, 1);
  const section = mount.children[0];
  assert.equal(section.id, 'videoPanel');
  // 类别标题（路径 → ' / '；中间层级也渲染，构成 周期/分类 树）
  const cats = findAll(section, c => c.className === 'video-cat');
  assert.deepEqual(cats.map(c => c.textContent), ['第一周期动作库', '第一周期动作库 / 技术训练']);
  // 条目按钮：仅 2 条（到期条目不显示）
  const allBtns = findAll(section, c => c.tagName === 'button');
  assert.deepEqual(allBtns.map(b => b.textContent), ['马克操 · 侧面', '小马垫步 · 正面']);
  assert.ok(!allBtns.some(b => b.textContent.includes('已到期')), '到期条目不显示');
  // 徽标计数
  const badge = section.querySelector('.video-badge');
  assert.equal(badge.textContent, '共 2 条');
});

test('rmVideoLibrary：空目录 → 占位文案', async () => {
  const { exports: M, mount, sandbox } = loadRunning(async () => ({
    status: 200, ok: true, json: async () => ({ enabled: true, count: 0, tree: [] }),
  }));
  sandbox.rmSetModules({ video_library_enabled: true });   // r31：模块启用＝请求照发（门控放行）
  await M.rmVideoLibrary();
  assert.equal(mount.children.length, 1);
  const status = mount.children[0].querySelector('.video-status');
  assert.match(status.textContent, /暂无可播放的已授权视频/);
});

test('videoPlayerDom：慢放速率切换 0.25/0.5/0.75/1 → playbackRate、文字替代、流式 src', async () => {
  const { exports: M, mount, sandbox } = loadRunning(async (url) => {
    if (url === '/api/running/videos') {
      return { status: 200, ok: true, json: async () => catalogPayload() };
    }
    const m = url.match(/^\/api\/running\/video\/([0-9a-f]{32})$/);
    if (m) {
      const item = catalogPayload().tree[0].children[0].items.find(i => i.id === m[1]);
      return { status: 200, ok: true, json: async () => ({ video: item }) };
    }
    throw new Error('意外请求 ' + url);
  });
  sandbox.rmSetModules({ video_library_enabled: true });   // r31：模块启用＝请求照发（门控放行）
  await M.rmVideoLibrary();
  const section = mount.children[0];
  const allBtns = [];
  (function walk(n) { (n.children || []).forEach(c => { if (c.tagName === 'button') allBtns.push(c); walk(c); }); })(section);
  // 点击第一条 → 详情 200 → 播放器渲染
  allBtns[0].onclick();
  await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  await new Promise(r => setTimeout(r, 10));
  const player = section.querySelector('#videoPlayerHost');
  assert.ok(player, '播放器容器存在');
  assert.equal(player.children.length, 1, '播放器已渲染');
  const wrap = player.children[0];
  const video = wrap.children[0];
  assert.equal(video.tagName, 'video');
  assert.equal(video.src, '/api/running/video/' + 'a1'.padEnd(32, '0') + '/stream');
  assert.equal(video.playbackRate, 1, '默认 1×');
  const sel = wrap.querySelector('.video-rate');
  assert.deepEqual(sel.children.map(o => o.value), ['0.25', '0.5', '0.75', '1']);
  assert.deepEqual(sel.children.map(o => o.textContent), ['0.25×', '0.5×', '0.75×', '1×']);
  sel.value = '0.25';
  sel.onchange();
  assert.equal(video.playbackRate, 0.25);
  sel.value = '0.5';
  sel.onchange();
  assert.equal(video.playbackRate, 0.5);
  sel.value = '0.75';
  sel.onchange();
  assert.equal(video.playbackRate, 0.75);
  sel.value = '1';
  sel.onchange();
  assert.equal(video.playbackRate, 1);
  // 文字替代面板
  const alt = wrap.querySelector('#videoAlt');
  assert.equal(alt.textContent, '文字替代：原地小步快速交替，脚跟轻点。');
  // 授权行
  const lic = wrap.querySelector('.video-license');
  assert.equal(lic.textContent, '授权依据：自制（书面） · 作者：教练组 · 肖像同意：肖像同意');
  // 第二条无文字替代 → 占位
  allBtns[1].onclick();
  await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  await new Promise(r => setTimeout(r, 10));
  const wrap2 = player.children[0];
  assert.equal(wrap2.querySelector('#videoAlt').textContent, '暂无文字替代。');
  assert.equal(wrap2.querySelector('.video-license').textContent, '授权信息待登记');
});

test('videoPlayerDom：点击到期条目（详情 404）→ 不渲染播放器、提示已下架', async () => {
  const { exports: M, mount, sandbox } = loadRunning(async (url) => {
    if (url === '/api/running/videos') {
      return { status: 200, ok: true, json: async () => catalogPayload() };
    }
    return { status: 404, ok: false, json: async () => ({ error: '视频不存在或已下架' }) };
  });
  sandbox.rmSetModules({ video_library_enabled: true });   // r31：模块启用＝请求照发（门控放行）
  await M.rmVideoLibrary();
  const section = mount.children[0];
  const allBtns = [];
  (function walk(n) { (n.children || []).forEach(c => { if (c.tagName === 'button') allBtns.push(c); walk(c); }); })(section);
  allBtns[0].onclick();
  await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  await new Promise(r => setTimeout(r, 10));
  const player = section.querySelector('#videoPlayerHost');
  assert.equal(player.children.length, 0, '详情 404 → 不渲染播放器');
  const status = section.querySelector('.video-status');
  assert.match(status.textContent, /已到期或下架/);
});
