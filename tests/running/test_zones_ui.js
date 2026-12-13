'use strict';
// P2 缺口批切片⑥ 区间页：自包含（无 CDN/外链）、纯函数渲染口径、三主题令牌、键盘可达、缺测降级、设备断段。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const html = fs.readFileSync(path.resolve(__dirname, '../../running/activity-zones.html'), 'utf8');
const renderJs = fs.readFileSync(path.resolve(__dirname, '../../static/zone-render.js'), 'utf8');
const themeCss = fs.readFileSync(path.resolve(__dirname, '../../static/themes/theme-system.css'), 'utf8');

function loadPure() {
    const mod = { exports: {} };
    const context = vm.createContext({ module: mod });
    context.authUser=null;
    vm.runInContext(fs.readFileSync(path.resolve(__dirname,'../../static/common.js'),'utf8').match(/function rmLocalTime[^]*?\n}/)[0], context);
    vm.runInContext(renderJs, context, { filename: 'zone-render.js' });
    return mod.exports;
}
// 合成 time_in_zones 结果（与后端 activity_zones 输出同形）：total=below+zones+above+unknown。
function tiz(opts) {
    opts = opts || {};
    return {
        has_metrics: opts.metrics !== false,
        total_s: 1000, covered_s: 900, unknown_s: 100, below_s: 50, above_s: 50,
        zones: opts.empty ? [] : [
            { zone: 1, lo: 120, hi: 140, seconds: 300, pct: 30 },
            { zone: 2, lo: 140, hi: 160, seconds: 300, pct: 30 },
            { zone: 3, lo: 160, hi: 180, seconds: 200, pct: 20 }
        ]
    };
}
function trendSeg(device, source, points) {
    return { device, source, points };
}

test('区间页自包含：无 http(s) 外链、无 @import、本地共享资源', () => {
    assert.doesNotMatch(html, /https?:\/\//);
    assert.doesNotMatch(html, /@import/);
    assert.doesNotMatch(html, /<link[^>]+href="http/);
    assert.doesNotMatch(html, /<script[^>]+src="http/);
    assert.match(html, /<style>/);
    assert.match(html, /href="\/common\.css"/);
    assert.match(html, /src="\/common\.js"/);
    assert.match(html, /src="\/zone-render\.js"/);
    assert.doesNotMatch(renderJs, /https?:\/\//);
});

test('区间页风格与证据口径', () => {
    assert.match(html, /rm-main/);
    assert.match(html, /rm-panel/);
    assert.match(html, /未核验/);
    assert.match(html, /不评分、不诊断/);
    assert.match(html, /window\.PAGE='activity-zones'/);
    assert.match(html, /tabular-nums/);
    assert.match(html, /@media\(max-width:700px\)/);
    assert.match(html, /无指标数据，重新导入后可显示/);
    assert.match(html, /不跨段连线/);
    assert.match(html, /append-only/);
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
    // 渲染器无回退令牌（--red 带 #c0392b 回退，不强制）
    ['--accent', '--muted', '--panel', '--line', '--ink'].forEach(t => used.add(t));
    assert.ok(used.size > 0);
    for (const theme of ['clarion', 'nightlab', 'fieldnote']) {
        const rule = themeCss.split('\n').find(line => line.includes(`data-theme=${theme}]`) && line.includes('{'));
        assert.ok(rule, 'theme rule ' + theme);
        for (const token of used) {
            assert.ok(rule.includes(token + ':'), `${theme} 缺少 ${token}`);
        }
    }
});

test('纯函数可导出：无数据/无指标/无阈值文案常量', () => {
    const m = loadPure();
    assert.equal(m.ZN_NO_DATA, '无数据');
    assert.match(m.ZN_NO_METRICS_HINT, /重新导入/);
    assert.match(m.ZN_NO_THRESHOLD_HINT, /阈值/);
});

test('znZoneDefs：两区间 hr/pace，单位邻接标注', () => {
    const m = loadPure();
    const defs = m.znZoneDefs();
    assert.equal(defs.map(d => d.key).join(','), 'hr,pace');
    assert.equal(defs.map(d => d.unit).join(','), 'bpm,min/km');
    defs.forEach(d => assert.ok(d.label && d.color && d.fmt));
});

test('znPaceLabel：秒/公里→m:ss /km；缺测/非正→—；60 秒进位', () => {
    const m = loadPure();
    assert.equal(m.znPaceLabel(360), '6′00″/km');
    assert.equal(m.znPaceLabel(330), '5′30″/km');
    assert.equal(m.znPaceLabel(359.6), '6′00″/km');
    assert.equal(m.znPaceLabel(null), '—');
    assert.equal(m.znPaceLabel(0), '—');
    assert.equal(m.znPaceLabel(-5), '—');
    assert.equal(m.znPaceLabel(NaN), '—');
});

test('znFmtValue：pace/int/num 口径；缺测—', () => {
    const m = loadPure();
    assert.equal(m.znFmtValue(330, 'pace'), '5′30″/km');
    assert.equal(m.znFmtValue(145.4, 'int'), '145');
    assert.equal(m.znFmtValue(12.34, 'num'), '12.3');
    assert.equal(m.znFmtValue(null, 'int'), '—');
    assert.equal(m.znFmtValue(NaN, 'pace'), '—');
});

test('znDuration：秒→时/分/秒；缺测—；60 秒进位', () => {
    const m = loadPure();
    assert.equal(m.znDuration(3661), '1 时 1 分');
    assert.equal(m.znDuration(125), '2 分 5 秒');
    assert.equal(m.znDuration(45), '45 秒');
    assert.equal(m.znDuration(119.6), '2 分 0 秒');   // 59.6→60 进位
    assert.equal(m.znDuration(null), '—');
    assert.equal(m.znDuration(-1), '—');
    assert.equal(m.znDuration(NaN), '—');
});

test('znStackSegments：低于/各区间/高于/未知有序展开；占比合计≈100；未知段不丢弃', () => {
    const m = loadPure();
    const def = m.znZoneDefs()[0];   // hr
    const segs = m.znStackSegments(tiz(), def);
    assert.equal(segs.length, 6);    // below + 3 zones + above + unknown
    assert.equal(segs[0].kind, 'below');
    assert.equal(segs[segs.length - 1].kind, 'unknown');
    assert.equal(segs[segs.length - 1].seconds, 100);   // 未知/断点保留
    const sumPct = segs.reduce((a, s) => a + s.pct, 0);
    assert.ok(Math.abs(sumPct - 100) < 0.5, 'pct sum ' + sumPct);
    // 区间色用 --accent，低于/未知用 --muted，高于用 --red 回退
    assert.equal(segs[1].color, 'var(--accent)');
    assert.equal(segs[0].color, 'var(--muted)');
    // 无 zones（无阈值）→空，不补零（vm 跨 realm 数组用 length 判定）
    assert.equal(m.znStackSegments(tiz({ empty: true }), def).length, 0);
    assert.equal(m.znStackSegments(null, def).length, 0);
});

test('znStackAria：无数据文案；有数据含单位与未知段（读屏替代）', () => {
    const m = loadPure();
    const def = m.znZoneDefs()[0];
    const empty = m.znStackAria(def, tiz({ empty: true }));
    assert.match(empty, /无数据/);
    const full = m.znStackAria(def, tiz());
    assert.match(full, /bpm/);
    assert.match(full, /未知/);
    assert.match(full, /%/);
});

test('znThresholdLabel：版本/生效日期/边界列表（按口径格式化）', () => {
    const m = loadPure();
    const hr = m.znZoneDefs()[0], pace = m.znZoneDefs()[1];
    const label = m.znThresholdLabel({ version: 2, effective_from: '2026-11-01', boundaries: [120, 140, 160] }, hr);
    assert.match(label, /v2/);
    assert.match(label, /2026-11-01/);
    assert.match(label, /120 \/ 140 \/ 160/);
    const pl = m.znThresholdLabel({ version: 1, effective_from: '2026-10-01', boundaries: [330, 360] }, pace);
    assert.match(pl, /5′30″\/km/);
    assert.equal(m.znThresholdLabel(null, hr), '—');
});

test('znParseBoundaries：逗号/空格/中文逗号分隔→数组；空/非数→null', () => {
    const m = loadPure();
    assert.equal(m.znParseBoundaries('120,140,160').join(','), '120,140,160');
    assert.equal(m.znParseBoundaries('120 140 160').join(','), '120,140,160');
    assert.equal(m.znParseBoundaries('120，140；160').join(','), '120,140,160');
    assert.equal(m.znParseBoundaries(''), null);
    assert.equal(m.znParseBoundaries('  '), null);
    assert.equal(m.znParseBoundaries('120,abc'), null);
    assert.equal(m.znParseBoundaries(null), null);
});

test('znTrendSeries：仅取 has_zones 点；hasData≥2；device/source 标记；min/max', () => {
    const m = loadPure();
    const seg = trendSeg('Forerunner 265', 'fit', [
        { has_zones: true, total_s: 900, unknown_s: 100, start_time: '2026-11-01T06:00:00Z' },
        { has_zones: true, total_s: 1000, unknown_s: 100, start_time: '2026-11-03T06:00:00Z' },
        { has_zones: false, reason: 'no_threshold', start_time: '2026-11-05T06:00:00Z' }
    ]);
    const s = m.znTrendSeries(seg);
    assert.equal(s.device, 'Forerunner 265');
    assert.equal(s.source, 'fit');
    assert.equal(s.ys.length, 2);
    assert.equal(s.hasData, true);
    assert.equal(s.min, 800);
    assert.equal(s.max, 900);
    // 单有效点不足 2 → hasData=false（不连线）
    const one = m.znTrendSeries(trendSeg('X', 'fit', [{ has_zones: true, total_s: 800, unknown_s: 0 }]));
    assert.equal(one.hasData, false);
    assert.equal(m.znTrendSeries(trendSeg('X', 'fit', [])).hasData, false);
    assert.equal(m.znTrendSeries(null).hasData, false);
});

test('znLinePath：≥2 点 M 开头命令数==点数；<2 点为空（不连线）', () => {
    const m = loadPure();
    const d = m.znLinePath([0, 1, 2], [800, 900, 850], 760, 160, 34, 800, 900);
    assert.ok(d.startsWith('M'));
    assert.equal((d.match(/[ML]/g) || []).length, 3);
    assert.equal(m.znLinePath([0], [800], 760, 160, 34, 800, 900), '');
    assert.equal(m.znLinePath([], [], 760, 160, 34, 800, 900), '');
});

test('设备断段：换设备/来源各自成段，序列独立不跨段（不同设备口径不可直接比较）', () => {
    const m = loadPure();
    const segA = trendSeg('Forerunner 265', 'fit', [
        { has_zones: true, total_s: 800, unknown_s: 0 }, { has_zones: true, total_s: 820, unknown_s: 0 }]);
    const segB = trendSeg('COROS PACE 3', 'api', [
        { has_zones: true, total_s: 600, unknown_s: 0 }, { has_zones: true, total_s: 650, unknown_s: 0 }]);
    const a = m.znTrendSeries(segA), b = m.znTrendSeries(segB);
    assert.equal(a.device, 'Forerunner 265');
    assert.equal(b.device, 'COROS PACE 3');
    assert.notEqual(a.source, b.source);
    // 两段各自 hasData，极值独立（不合并、不跨段连线）
    assert.equal(a.hasData, true);
    assert.equal(b.hasData, true);
    assert.equal(a.min, 800);
    assert.equal(b.min, 600);
});