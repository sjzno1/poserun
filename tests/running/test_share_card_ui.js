// ④脱敏图片分享卡（bounded 首刀）UI 契约（node --test，无外部依赖）。AGPL-3.0
// 锁定：旗标关零渲染、入口/预览/下载 DOM 契约、不可撤回提示、文件名白名单（无 id/账号名/原始文件名）、
// 文字替代缺测口径、会话守卫与撤销接线、无 innerHTML、activities.html 无静态分享 markup。
'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const ROOT = path.join(__dirname, '..', '..');
const runningSrc = fs.readFileSync(path.join(ROOT, 'static', 'running.js'), 'utf8');
const activitiesHtml = fs.readFileSync(path.join(ROOT, 'static', 'activities.html'), 'utf8');

// ---------- vm 沙箱（真实 running.js，最小 DOM 边界） ----------
function makeEl(tag) {
  const el = {
    tagName: tag, attrs: {}, children: [], style: {}, dataset: {},
    id: '', className: '', type: '', textContent: '', hidden: false,
    href: '', src: '', alt: '', download: '', disabled: false, value: '',
    handlers: {},
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return this.attrs[k] ?? null; },
    append(...nodes) { this.children.push(...nodes); },
    appendChild(n) { this.children.push(n); return n; },
    replaceChildren(...nodes) { this.children = nodes; },
    addEventListener(type, fn) { this.handlers[type] = fn; },
    remove() {},
  };
  return el;
}
function loadRunning(overrides = {}, enableShare = false) {
  const store = {};
  const mod = { exports: {} };
  const context = vm.createContext({
    module: mod,
    console,
    Intl,
    encodeURIComponent,
    window: { addEventListener() {}, PAGE: 'activities' },
    location: { hash: '' },
    localStorage: {
      getItem: k => (k in store ? store[k] : null),
      setItem: (k, v) => { store[k] = String(v); },
      removeItem: k => { delete store[k]; },
    },
    document: {
      createElement: makeEl,
      createElementNS: (ns, tag) => makeEl(tag),
      getElementById: () => null,
      querySelector: () => null,
    },
    URL: { createObjectURL: () => 'blob:local-test', revokeObjectURL() {} },
    Blob: class Blob { constructor(parts, opts) { this.parts = parts; this.opts = opts; } },
    authToken: 'tok-test',
    authUser: { id: 'u1' },
    apiFetch: async () => { throw new Error('not wired in node'); },
    ...overrides,
  });
  vm.runInContext(runningSrc, context, { filename: 'running.js' });
  if (enableShare) vm.runInContext('rmShareCardEnabled=true', context);
  return mod.exports;
}

const ACT = {
  id: 424242, user_id: 777, start_time: '2026-11-23T23:30:00+00:00',
  distance_m: 10000, duration_s: 3000, source: 'fit',
  notes: 'PRIVATE-NOTE-秘密', file_sha256: 'deadbeefcafe0123456789abcdef',
  device: 'SECRET-DEVICE', avg_hr: 151,
};

test('module.exports 暴露分享卡纯函数与提示常量', () => {
  const m = loadRunning();
  for (const fn of ['shareCardSourceLabel', 'shareCardFilename', 'shareCardAltText',
    'shareCardEntryDom', 'shareCardPreviewDom', 'rmWireShareCard']) {
    assert.equal(typeof m[fn], 'function', fn);
  }
  assert.equal(typeof m.SHARE_CARD_NOTICE, 'string');
});

test('不可撤回提示：仅本人本地下载＋不生成公开链接＋下载后不可撤回', () => {
  const { SHARE_CARD_NOTICE } = loadRunning();
  assert.match(SHARE_CARD_NOTICE, /仅本人本地下载/);
  assert.match(SHARE_CARD_NOTICE, /不生成公开链接/);
  assert.match(SHARE_CARD_NOTICE, /图片下载后不可撤回/);
});

test('来源标签白名单：设备类统一设备导入，手工单列，未知兜底', () => {
  const { shareCardSourceLabel } = loadRunning();
  assert.equal(shareCardSourceLabel('manual'), '手工记录 · 未核验');
  for (const s of ['fit', 'gpx', 'tcx', 'api', 'garmin']) {
    assert.equal(shareCardSourceLabel(s), '设备导入 · 未核验');
  }
  assert.equal(shareCardSourceLabel('whatever'), '其他来源 · 未核验');
});

test('下载文件名：用户时区日期（北京跨日）、非法时区回退、无 id/账号名/原始文件名', () => {
  const { shareCardFilename } = loadRunning();
  assert.equal(shareCardFilename('2026-11-23T23:30:00Z', 'Asia/Shanghai'), 'poserun-share-card-2026-11-24.svg');
  assert.equal(shareCardFilename('2026-11-23T23:30:00Z', 'America/New_York'), 'poserun-share-card-2026-11-23.svg');
  assert.equal(shareCardFilename('2026-11-23T23:30:00Z', 'Not/AZone'), 'poserun-share-card-2026-11-23.svg');
  assert.equal(shareCardFilename('not-a-date', 'Asia/Shanghai'), 'poserun-share-card-unknown.svg');
  const name = shareCardFilename(ACT.start_time, 'Asia/Shanghai');
  assert.match(name, /^poserun-share-card-(\d{4}-\d{2}-\d{2}|unknown)\.svg$/);
  assert.ok(!name.includes('424242') && !name.includes('secret') && !name.includes('.gpx'));
});

test('文字替代：白名单字段＋缺测口径，不泄漏 notes/sha/设备/账号', () => {
  const { shareCardAltText } = loadRunning();
  const alt = shareCardAltText(ACT);
  assert.match(alt, /10\.00 km/);
  assert.match(alt, /50 分/);
  assert.match(alt, /5′00″\/km/);
  assert.match(alt, /设备导入 · 未核验/);
  for (const leak of ['PRIVATE-NOTE', '秘密', 'deadbeef', 'SECRET-DEVICE', '424242', '777', '151']) {
    assert.ok(!alt.includes(leak), '泄漏: ' + leak);
  }
  const noDist = shareCardAltText({ ...ACT, distance_m: null });
  assert.match(noDist, /距离 缺测/);
  assert.match(noDist, /均配 缺测/);
  assert.ok(!noDist.includes('0.00 km'));
  const noDur = shareCardAltText({ ...ACT, duration_s: null });
  assert.match(noDur, /时长 缺测/);
  assert.match(noDur, /均配 缺测/);
});

test('活动详情仅在服务端明确许可时提供分享按钮，否则只提示原因', () => {
  const detail = makeEl('div');
  const dom = {createElement: makeEl, getElementById: id => id === 'activityDetail' ? detail : null};
  const {rmWireShareCard} = loadRunning({document: dom}, true);
  for (const allowed of [false, undefined, 'true']) {
    detail.replaceChildren();
    rmWireShareCard({...ACT, share_card_source_allowed: allowed});
    assert.equal(detail.children.length, 1);
    assert.equal(detail.children[0].tagName, 'p');
    assert.equal(detail.children[0].textContent, '此活动来源不可生成分享卡。');
    assert.equal(detail.children[0].children.length, 0);
  }
  detail.replaceChildren();
  rmWireShareCard({...ACT, share_card_source_allowed: true});
  assert.ok(detail.children[0].children.some(el => el.id === 'shareCardBtn'));
});

test('入口 DOM：真实 button＋不可撤回提示＋隐藏预览＋live status', () => {
  const { shareCardEntryDom, SHARE_CARD_NOTICE } = loadRunning();
  let clicked = 0;
  const mount = shareCardEntryDom(() => { clicked += 1; });
  assert.equal(mount.id, 'shareCardMount');
  const [h, btn, notice, preview, status] = mount.children;
  assert.equal(h.tagName, 'h3');
  assert.equal(h.textContent, '分享卡');
  assert.equal(btn.tagName, 'button');
  assert.equal(btn.type, 'button');
  assert.equal(btn.id, 'shareCardBtn');
  assert.equal(btn.textContent, '生成分享卡');
  assert.equal(typeof btn.handlers.click, 'function');
  btn.handlers.click();
  assert.equal(clicked, 1);
  assert.equal(notice.id, 'shareCardNotice');
  assert.equal(notice.textContent, SHARE_CARD_NOTICE);
  assert.equal(preview.id, 'shareCardPreview');
  assert.equal(preview.hidden, true);
  assert.equal(status.id, 'shareCardStatus');
  assert.equal(status.attrs.role, 'status');
  assert.equal(status.attrs['aria-live'], 'polite');
});

test('预览 DOM：img 文字替代＋本地 blob 下载锚（download 属性、时区文件名）', () => {
  const { shareCardPreviewDom, shareCardAltText, shareCardFilename } = loadRunning();
  const wrap = shareCardPreviewDom(ACT, 'blob:local-test');
  const [img, dl] = wrap.children;
  assert.equal(img.tagName, 'img');
  assert.equal(img.id, 'shareCardImg');
  assert.equal(img.src, 'blob:local-test');
  assert.equal(img.alt, shareCardAltText(ACT));
  assert.equal(img.style.maxWidth, '100%');
  assert.equal(dl.tagName, 'a');
  assert.equal(dl.id, 'shareCardDownload');
  assert.equal(dl.href, 'blob:local-test');
  assert.equal(dl.download, shareCardFilename(ACT.start_time, 'Asia/Shanghai'));
  assert.equal(dl.textContent, '下载 SVG 图片');
});

test('接线：旗标来自 /activities、rmDetail 挂入口、rmForget 撤销对象 URL、旗标关零渲染', () => {
  assert.match(runningSrc, /rmShareCardEnabled=!!d\.share_card_enabled/);
  assert.match(runningSrc, /document\.getElementById\('activityDetail'\)\.hidden=false;\s*\n\s*rmWireShareCard\(a\);/);
  assert.match(runningSrc, /function rmForget\(\)\{\s*\n\s*rmRetired=true;\s*\n\s*rmShareCardRevoke\(\);/);
  assert.match(runningSrc, /if\(!detail\|\|!rmShareCardEnabled\)return;/);
  // 会话守卫：token 快照＋localStorage 复核＋rmRetired
  const section = runningSrc.slice(runningSrc.indexOf('/* ---- ④脱敏图片分享卡'), runningSrc.indexOf('function onAuthReady'));
  assert.match(section, /localStorage\.getItem\('poserun_token'\)!==token/);
  assert.match(section, /rmRetired/);
  assert.match(section, /URL\.revokeObjectURL/);
  assert.doesNotMatch(section, /innerHTML/, '一律 textContent/createElement');
  assert.doesNotMatch(section, /DOMParser|insertAdjacentHTML/, 'SVG 经 <img> 渲染，不做 HTML 注入');
  assert.doesNotMatch(section, /https?:\/\//, '零外链');
});

test('activities.html 无静态分享 markup（旗标关 DOM 与基线字节级一致的前提）', () => {
  assert.ok(!activitiesHtml.includes('shareCard'), '入口只能由 JS 在旗标开时渲染');
  assert.ok(!activitiesHtml.includes('分享卡'));
});

test('预览边框走主题 token（三主题共有 --line）', () => {
  const themeCss = fs.readFileSync(path.join(ROOT, 'static', 'themes', 'theme-system.css'), 'utf8');
  for (const theme of ['clarion', 'nightlab', 'fieldnote']) {
    const block = themeCss.split(`html[data-theme=${theme}]`)[1].split('}')[0];
    assert.ok(block.includes('--line:'), `${theme} 缺少 --line`);
  }
  assert.match(runningSrc, /img\.style\.border='1px solid var\(--line\)'/);
});