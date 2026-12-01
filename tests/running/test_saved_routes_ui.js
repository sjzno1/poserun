'use strict';
// P2 缺口批切片②：收藏路线页＋海拔爬升纯函数。自包含（无 CDN/外链）、三主题令牌、键盘可达。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const html = fs.readFileSync(path.resolve(__dirname, '../../running/saved-routes.html'), 'utf8');
const trackHtml = fs.readFileSync(path.resolve(__dirname, '../../running/activity-track.html'), 'utf8');
const renderJs = fs.readFileSync(path.resolve(__dirname, '../../static/track-render.js'), 'utf8');
const themeCss = fs.readFileSync(path.resolve(__dirname, '../../static/themes/theme-system.css'), 'utf8');

function loadPure() {
    const mod = { exports: {} };
    const context = vm.createContext({ module: mod });
    vm.runInContext(renderJs, context, { filename: 'track-render.js' });
    return mod.exports;
}
function inlineScript(src) {
    const scripts = [...src.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]);
    return scripts.at(-1);
}

test('收藏路线页自包含：无 http(s) 外链、无 @import、复用本地共享渲染', () => {
    assert.doesNotMatch(html, /https?:\/\//);
    assert.doesNotMatch(html, /@import/);
    assert.doesNotMatch(html, /<link[^>]+href="http/);
    assert.doesNotMatch(html, /<script[^>]+src="http/);
    assert.match(html, /href="\/common\.css"/);
    assert.match(html, /src="\/common\.js"/);
    assert.match(html, /src="\/track-render\.js"/);
});

test('收藏路线页风格与证据口径', () => {
    assert.match(html, /rm-main/);
    assert.match(html, /rm-panel/);
    assert.match(html, /未核验/);
    assert.match(html, /window\.PAGE='saved-routes'/);
    assert.match(html, /tabular-nums/);
    assert.match(html, /@media\(max-width:700px\)/);
    assert.match(html, /暂无收藏路线/);
    assert.match(html, /该路线无海拔数据/);
});

test('键盘可达：无 div onclick、焦点可见、状态区 aria-live、删除需确认', () => {
    assert.doesNotMatch(html, /<div[^>]*\sonclick=/);
    assert.match(html, /:focus-visible/);
    assert.match(html, /aria-live="polite"/);
    const script = inlineScript(html);
    assert.match(script, /confirm\(/);
    // 列表/详情用 button 或 a，不用裸 div 点击
    assert.match(script, /createElement\('button'\)/);
});

test('三主题令牌齐备：收藏路线页所用 CSS 变量在三主题均有定义', () => {
    const used = new Set([...html.matchAll(/var\((--[\w-]+)/g)].map(m => m[1]));
    assert.ok(used.size > 0);
    for (const theme of ['clarion', 'nightlab', 'fieldnote']) {
        const rule = themeCss.split('\n').find(line => line.includes(`data-theme=${theme}]`) && line.includes('{'));
        assert.ok(rule, 'theme rule ' + theme);
        for (const token of used) {
            assert.ok(rule.includes(token + ':'), `${theme} 缺少 ${token}`);
        }
    }
});

test('tmElevGain：只累计正增量、null 跳过、不足两点为 null', () => {
    const m = loadPure();
    assert.equal(m.tmElevGain([10, 20, 15, 25]), 20); // +10 +10
    assert.equal(m.tmElevGain([10, 9, 8]), 0);
    assert.equal(m.tmElevGain([10, null, 20, null, 15]), 10);
    assert.equal(m.tmElevGain([null, null]), null);
    assert.equal(m.tmElevGain([10]), null);
    assert.equal(m.tmElevGain([]), null);
    assert.equal(m.tmElevGain([10, NaN, 20]), 10);
});

test('tmGainLabel：摘要优先；缺测用轨迹推算并标注未核验；双缺为 —', () => {
    const m = loadPure();
    const summary = m.tmGainLabel(123.4, 99);
    assert.equal(summary.derived, false);
    assert.match(summary.text, /累计爬升 123 m/);
    assert.doesNotMatch(summary.text, /推算/);
    const derived = m.tmGainLabel(null, 88.6);
    assert.equal(derived.derived, true);
    assert.match(derived.text, /≈89 m/);
    assert.match(derived.text, /未核验/);
    const none = m.tmGainLabel(null, null);
    assert.match(none.text, /累计爬升 —/);
    // 摘要为 0 是实测值，不落入推算
    assert.equal(m.tmGainLabel(0, 50).derived, false);
});

test('tmElevation 携带爬升序列口径：eles 与 xs 对齐供 tmElevGain 使用', () => {
    const m = loadPure();
    const pts = [
        { lat: 31.0, lon: 121.0, ele: 10, time: null },
        { lat: 31.001, lon: 121.0, ele: 20, time: null },
        { lat: 31.002, lon: 121.0, ele: 15, time: null },
    ];
    const e = m.tmElevation(pts);
    assert.equal(m.tmElevGain(e.eles), 10);
});

test('轨迹页海拔剖面标注累计爬升＋无海拔降级文案', () => {
    assert.match(trackHtml, /id="elevGainLabel"/);
    assert.match(trackHtml, /该活动无海拔数据/);
    const script = inlineScript(trackHtml);
    assert.match(script, /tmGainLabel/);
    assert.match(script, /tmElevGain/);
});

test('轨迹页收藏入口：开关关闭隐藏、名称输入、会话守卫', () => {
    assert.match(trackHtml, /id="saveRouteBtn"/);
    assert.match(trackHtml, /id="routeNameInput"/);
    const script = inlineScript(trackHtml);
    assert.match(script, /saved_routes_enabled/);
    assert.match(script, /\/routes/);
    assert.match(script, /token !== authToken/);
});

test('收藏路线页 CRUD 接线：列表/查看/删除/空态/开关 404 文案', () => {
    const script = inlineScript(html);
    assert.match(script, /apiFetch\('\/api\/running\/routes/);
    assert.match(script, /method: 'DELETE'/);
    assert.match(script, /routesList/);
    assert.match(script, /routeDetail/);
    assert.match(script, /token !== authToken/);
    assert.match(html, /id="routesEmpty"/);
    assert.match(html, /id="routeMapHost"/);
    assert.match(html, /id="routeElevHost"/);
});