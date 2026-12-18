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

test('znFmtValue：pace 入参单位＝min/km（r73 定口径）；int/num 口径；缺测—', () => {
    const m = loadPure();
    // 后端逐点配速与阈值边界同为 min/km（track_map._derive_pace / zone_analysis 契约），
    // 故 6 应显示 6′00″/km；此前当秒/公里渲染会得 0′06″/km（r73 修掉的缺陷）。
    assert.equal(m.znFmtValue(6, 'pace'), '6′00″/km');
    assert.equal(m.znFmtValue(5.5, 'pace'), '5′30″/km');
    assert.equal(m.znFmtValue(4.25, 'pace'), '4′15″/km');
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
    const pl = m.znThresholdLabel({ version: 1, effective_from: '2026-10-01', boundaries: [5.5, 6.0] }, pace);
    assert.match(pl, /5′30″\/km/);
    assert.match(pl, /6′00″\/km/);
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

// ---------- r73 · 本人近期分布（录入引导）----------

test('znPercentiles：线性插值分位——已知输入对已知输出（手工核算）', () => {
    const m = loadPure();
    const p = m.znPercentiles([1, 2, 3, 4, 5, 6, 7, 8, 9, 10]);
    assert.equal(p.n, 10);
    assert.equal(p.min, 1);
    assert.equal(p.max, 10);
    assert.equal(p.p10, 1.9);    // idx=(10-1)*0.10=0.9 → 1+0.9
    assert.equal(p.p25, 3.25);   // idx=2.25 → 3+0.25
    assert.equal(p.p50, 5.5);    // idx=4.5 → 5+0.5
    assert.equal(p.p75, 7.75);
    assert.equal(p.p90, 9.1);
    // 乱序输入与升序输入同果（内部排序，不依赖调用方）
    assert.equal(m.znPercentiles([10, 1, 7, 3, 5, 2, 9, 4, 8, 6]).p50, 5.5);
    // 单元素：所有分位＝该值，不外插
    const one = m.znPercentiles([150]);
    assert.equal(one.n, 1);
    assert.equal([one.p10, one.p50, one.p90].join(','), '150,150,150');
});

test('znPercentiles：缺测/非法值剔除，不补零不插值；空输入只给 n=0', () => {
    const m = loadPure();
    const dirty = m.znPercentiles([null, undefined, NaN, Infinity, -3, 0, true, false, '', 'x', 150, '160']);
    assert.equal(dirty.n, 2, '仅 150 与字符串 "160" 有效');
    assert.equal(dirty.min, 150);
    assert.equal(dirty.max, 160);
    assert.equal(m.znPercentiles([]).n, 0);
    assert.equal(m.znPercentiles(null).n, 0);
    assert.equal(m.znPercentiles([]).p50, undefined, '空样本不得编造分位');
});

const act = (daysAgo, hr, distM, durS) => ({
    start_time: new Date(BASE_MS - daysAgo * 86400000).toISOString(),
    avg_hr: hr, distance_m: distM, duration_s: durS
});
const BASE_MS = Date.parse('2026-12-17T12:00:00+08:00');

test('znGuideSummary：窗口过滤＋单位口径（pace 必须是 min/km）＋剔除分别计数', () => {
    const m = loadPure();
    const acts = [
        act(1, 150, 10000, 3000),   // pace 5.000 min/km（3000*1000/(10000*60)）
        act(2, 155, 10000, 3300),   // 5.500
        act(3, 160, 10000, 3600),   // 6.000
        act(4, 145, 10000, 2700),   // 4.500
        act(5, 165, 10000, 3900),   // 6.500
        act(200, 170, 10000, 3000), // 窗口外（>90 天）
        { start_time: '不是时间', avg_hr: 150, distance_m: 5000, duration_s: 1500 },
        act(6, null, 0, 0)          // 心率缺测＋距离时长非法
    ];
    const g = m.znGuideSummary(acts, { now: BASE_MS });
    assert.equal(g.window_days, 90);
    assert.equal(g.hr.n, 5, '窗口内 5 条有效心率，第 6 条应为 5.5（min/km 换算后）');
    assert.equal(g.hr.p50, 155);
    // pace 单位钉死：若误用秒/公里，中位会是 5.5 之外的量级
    assert.equal(g.pace.n, 5);
    assert.equal(g.pace.min, 4.5);
    assert.equal(g.pace.p50, 5.5);
    assert.equal(g.pace.max, 6.5);
    assert.equal(g.skipped.out_of_window, 1);
    assert.equal(g.skipped.bad_time, 1);
    assert.equal(g.skipped.no_hr, 1);
    assert.equal(g.skipped.no_pace, 1);
    assert.equal(g.hr.enough, true);
});

test('znGuideSummary：样本不足门槛（4 条不算分位文案，5 条才算）', () => {
    const m = loadPure();
    const four = [1, 2, 3, 4].map(d => act(d, 150, 10000, 3000));
    const g4 = m.znGuideSummary(four, { now: BASE_MS });
    assert.equal(g4.hr.n, 4);
    assert.equal(g4.hr.enough, false);
    assert.equal(m.znGuideLines(g4)[0].includes('少于 5 条'), true, '小样本必须明说不足');
    const five = [1, 2, 3, 4, 5].map(d => act(d, 150 + d, 10000, 3000));
    assert.equal(m.znGuideSummary(five, { now: BASE_MS }).hr.enough, true);
});

test('znGuideLines：文案含样本数与分位；配速走 m:ss；不出现"建议/应设为"字样', () => {
    const m = loadPure();
    const acts = [1, 2, 3, 4, 5, 6].map(d => act(d, 140 + d * 5, 10000, 3000 + d * 100));
    const lines = m.znGuideLines(m.znGuideSummary(acts, { now: BASE_MS }));
    assert.equal(lines.length, 3);
    // 手工核算（hr=145,150,155,160,165,170，n=6，线性插值 idx=(n-1)*p/100）：
    //   p50 idx=2.5 → 155+0.5*5=157.5 → 158
    //   p75 idx=3.75 → 160+0.75*5=163.75 → 164
    //   p90 idx=4.5 → 165+0.5*5=167.5 → 168
    assert.match(lines[0], /^心率（近 90 天，6 条有效）：中位 158 · p75 164 · p90 168 bpm$/);
    assert.match(lines[1], /^配速（近 90 天，6 条有效）：中位 /);
    // pace=dur/600 → 5.1667..6.0，p50 idx=2.5 → 5.5+0.5*(1/6)=5.5833 min/km → ×60=335s → 5′35″/km
    assert.match(lines[1], /中位 5′35″\/km/);
    assert.match(lines[1], /′[0-9]{2}″\/km/);
    assert.match(lines[2], /^剔除不计：/);
    const joined = lines.join(' ');
    ['建议', '应设', '推荐', '最佳'].forEach(w => assert.ok(!joined.includes(w), `文案越界：出现「${w}」`));
    assert.equal(m.znGuideLines(null).length, 0);
});

test('r73 契约钉：分布只做描述，页面不得用分位数代填输入框', () => {
    const m = loadPure();
    const g = m.znGuideSummary([1, 2, 3, 4, 5].map(d => act(d, 150, 10000, 3000)), { now: BASE_MS });
    // 后端/前端产物里不得存在任何边界候选字段
    ['suggest', 'suggested', 'recommend', 'boundary', 'boundaries', 'default'].forEach(k => {
        assert.equal(g[k], undefined, `summary 不得含 ${k}`);
        assert.equal(g.hr[k], undefined, `hr 不得含 ${k}`);
        assert.equal(g.pace[k], undefined, `pace 不得含 ${k}`);
    });
    // 页面对 #thrBoundaries 的赋值只允许清空（保存成功后），不得写入计算值
    const assigns = [...html.matchAll(/\$\('thrBoundaries'\)\.value\s*=\s*([^;]+);/g)].map(x => x[1].trim());
    assert.ok(assigns.length > 0, '页面应存在对输入框的赋值（清空逻辑）');
    assigns.forEach(a => assert.equal(a, "''", `输入框被写入了非空值：${a}`));
});

test('r73 单位口径钉：页面文案与 defs 同为 min/km，不再出现"秒/公里"', () => {
    assert.match(html, /分\/公里/);
    assert.match(html, /配速 \(分\/km\)/);
    assert.ok(!/秒\/公里|秒\/km/.test(html), '页面仍残留 秒/公里 口径提示');
    const defs = loadPure().znZoneDefs();
    assert.equal(defs[1].unit, 'min/km');
});