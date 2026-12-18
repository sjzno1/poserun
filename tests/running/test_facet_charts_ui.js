'use strict';
// P2 缺口批切片③ 分面图页：自包含（无 CDN/外链）、纯函数渲染口径、三主题令牌、键盘可达、缺测降级。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const html = fs.readFileSync(path.resolve(__dirname, '../../running/activity-facets.html'), 'utf8');
const renderJs = fs.readFileSync(path.resolve(__dirname, '../../static/facet-render.js'), 'utf8');
const themeCss = fs.readFileSync(path.resolve(__dirname, '../../static/themes/theme-system.css'), 'utf8');

function loadPure() {
    const mod = { exports: {} };
    const context = vm.createContext({ module: mod });
    vm.runInContext(renderJs, context, { filename: 'facet-render.js' });
    return mod.exports;
}
// 合成采样序列：d_m 累计距离（米），各指标可缺测（null）。
function samples(n, opts) {
    opts = opts || {};
    const out = [];
    for (let i = 0; i < n; i++) {
        out.push({
            d_m: i * 100, t_s: i * 30,
            hr: opts.hr === false ? null : 120 + (i % 40),
            cad: opts.cad === false ? null : 170 + (i % 6),
            pace: opts.pace === false ? null : 360 + (i % 20),
            ele: opts.ele === false ? null : 10 + (i % 8)
        });
    }
    return out;
}

test('分面页自包含：无 http(s) 外链、无 @import、本地共享资源', () => {
    assert.doesNotMatch(html, /https?:\/\//);
    assert.doesNotMatch(html, /@import/);
    assert.doesNotMatch(html, /<link[^>]+href="http/);
    assert.doesNotMatch(html, /<script[^>]+src="http/);
    assert.match(html, /<style>/);
    assert.match(html, /href="\/common\.css"/);
    assert.match(html, /src="\/common\.js"/);
    assert.match(html, /src="\/facet-render\.js"/);
    assert.doesNotMatch(renderJs, /https?:\/\//);
});

test('分面页风格与证据口径', () => {
    assert.match(html, /rm-main/);
    assert.match(html, /rm-panel/);
    assert.match(html, /未核验/);
    assert.match(html, /不评分、不诊断/);
    assert.match(html, /window\.PAGE='activity-facets'/);
    assert.match(html, /tabular-nums/);
    assert.match(html, /@media\(max-width:700px\)/);
    assert.match(html, /无指标数据，重新导入后可显示/);
    assert.match(html, /累计距离（km）/);
});

test('键盘可达：无 div onclick、焦点可见、状态区 aria-live、SVG role/aria-label/tabindex', () => {
    assert.doesNotMatch(html, /<div[^>]*\sonclick=/);
    assert.match(html, /:focus-visible/);
    assert.match(html, /aria-live="polite"/);
    assert.match(renderJs, /setAttribute\('role',\s*'img'\)/);
    assert.match(renderJs, /setAttribute\('aria-label'/);
    assert.match(renderJs, /setAttribute\('tabindex',\s*'0'\)/);
});

test('三主题令牌齐备：页面与渲染所用无回退 CSS 变量在 clarion/nightlab/fieldnote 均有定义', () => {
    const used = new Set([...html.matchAll(/var\((--[\w-]+)/g)].map(m => m[1]));
    // 渲染器无回退令牌（hr 的 --red 带 #c0392b 回退，不强制）
    ['--accent', '--green', '--muted', '--panel', '--line'].forEach(t => used.add(t));
    assert.ok(used.size > 0);
    for (const theme of ['clarion', 'nightlab', 'fieldnote']) {
        const rule = themeCss.split('\n').find(line => line.includes(`data-theme=${theme}]`) && line.includes('{'));
        assert.ok(rule, 'theme rule ' + theme);
        for (const token of used) {
            assert.ok(rule.includes(token + ':'), `${theme} 缺少 ${token}`);
        }
    }
});

test('纯函数可导出：无数据/无指标文案常量', () => {
    const m = loadPure();
    assert.equal(m.FC_NO_DATA, '无数据');
    assert.match(m.FC_NO_METRICS_HINT, /重新导入/);
});

test('fcFacetDefs：四面 pace/hr/cad/ele，单位邻接标注', () => {
    const m = loadPure();
    const defs = m.fcFacetDefs();
    assert.equal(defs.map(d => d.key).join(','), 'pace,hr,cad,ele');
    assert.equal(defs.map(d => d.unit).join(','), 'min/km,bpm,spm,m');
    defs.forEach(d => assert.ok(d.label && d.color && d.fmt));
});

test('fcSeries：过滤 null/非有限、不补零、hasData≥2、min/max', () => {
    const m = loadPure();
    const s = m.fcSeries(samples(10), 'hr');
    assert.equal(s.xs.length, 10);
    assert.equal(s.hasData, true);
    assert.equal(s.min, 120);
    assert.equal(s.max, 129);
    // 全缺测 → 无数据，不补零
    const none = m.fcSeries(samples(10, { hr: false }), 'hr');
    assert.equal(none.hasData, false);
    assert.equal(none.ys.length, 0);
    assert.equal(none.min, null);
    // 单点不足 2 → hasData=false（不连线）
    const one = m.fcSeries([{ d_m: 0, hr: 130 }], 'hr');
    assert.equal(one.hasData, false);
    // 非有限值被过滤
    const bad = m.fcSeries([{ d_m: 0, hr: NaN }, { d_m: 100, hr: Infinity }, { d_m: 200, hr: 140 }, { d_m: 300, hr: 150 }], 'hr');
    assert.equal(bad.ys.length, 2);
    assert.equal(bad.hasData, true);
    assert.equal(m.fcSeries([], 'hr').hasData, false);
    assert.equal(m.fcSeries(null, 'hr').hasData, false);
});

test('fcXMax：共享横轴取最大累计距离；空→0', () => {
    const m = loadPure();
    assert.equal(m.fcXMax(samples(10)), 900);
    assert.equal(m.fcXMax([]), 0);
    assert.equal(m.fcXMax(null), 0);
});

test('fcPaceLabel：秒/公里→m:ss /km；缺测/非正→—；60 秒进位', () => {
    const m = loadPure();
    assert.equal(m.fcPaceLabel(360), '6′00″/km');
    assert.equal(m.fcPaceLabel(330), '5′30″/km');
    assert.equal(m.fcPaceLabel(359.6), '6′00″/km');   // 59.6→60 进位
    assert.equal(m.fcPaceLabel(null), '—');
    assert.equal(m.fcPaceLabel(0), '—');
    assert.equal(m.fcPaceLabel(-5), '—');
    assert.equal(m.fcPaceLabel(NaN), '—');
});

test('fcTickLabel：pace 入参单位＝min/km（r73 定口径）；int/num 口径；缺测—', () => {
    const m = loadPure();
    // 样本与阈值同为 min/km（_derive_pace），fcPaceLabel 要秒/公里 → 刻度必须 ×60。
    // 少乘 60 时生产真实值 7.5–156 min/km 会显示成 0′08″–2′37″/km（活动 95 实测复现）。
    assert.equal(m.fcTickLabel(6, 'pace'), '6′00″/km');
    assert.equal(m.fcTickLabel(5.5, 'pace'), '5′30″/km');
    assert.equal(m.fcTickLabel(156.582, 'pace'), '156′35″/km');
    assert.equal(m.fcTickLabel(145.4, 'int'), '145');
    assert.equal(m.fcTickLabel(12.34, 'num'), '12.3');
    assert.equal(m.fcTickLabel(null, 'int'), '—');
});

test('fcAxisTicks：共享距离刻度 km；xMax≤0 仅 0 km', () => {
    const m = loadPure();
    const ticks = m.fcAxisTicks(5000, 4);
    assert.equal(ticks.length, 5);
    assert.equal(ticks[0].label, '0 km');
    assert.equal(ticks[4].label, '5 km');
    assert.equal(ticks[2].m, 2500);
    const z = m.fcAxisTicks(0);
    assert.equal(z.length, 1);
    assert.equal(z[0].m, 0);
    assert.equal(z[0].label, '0 km');
});

test('fcLinePath：≥2 点 M 开头命令数==点数；<2 点为空（不连线）', () => {
    const m = loadPure();
    const d = m.fcLinePath([0, 100, 200], [120, 140, 130], 800, 180, 34, 200, 120, 140);
    assert.ok(d.startsWith('M'));
    assert.equal((d.match(/[ML]/g) || []).length, 3);
    assert.equal(m.fcLinePath([0], [120], 800, 180, 34, 200, 120, 140), '');
    assert.equal(m.fcLinePath([], [], 800, 180, 34, 200, 120, 140), '');
});

test('fcAriaLabel：无数据文案；有数据含单位与极值（读屏替代）', () => {
    const m = loadPure();
    const def = m.fcFacetDefs()[1];   // hr
    const empty = m.fcAriaLabel(def, m.fcSeries(samples(5, { hr: false }), 'hr'));
    assert.match(empty, /无数据/);
    const full = m.fcAriaLabel(def, m.fcSeries(samples(10), 'hr'));
    assert.match(full, /bpm/);
    assert.match(full, /最低/);
    assert.match(full, /最高/);
    assert.match(full, /累计距离/);
});

test('缺某指标降级：该面 hasData=false，其余面仍渲染（不补零、不连线）', () => {
    const m = loadPure();
    const s = samples(10, { cad: false });   // 仅步频缺测
    assert.equal(m.fcSeries(s, 'pace').hasData, true);
    assert.equal(m.fcSeries(s, 'hr').hasData, true);
    assert.equal(m.fcSeries(s, 'cad').hasData, false);
    assert.equal(m.fcSeries(s, 'ele').hasData, true);
});
