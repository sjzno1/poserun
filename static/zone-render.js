'use strict';
/* poseRun P2 缺口批切片⑥：心率/配速 区间停留（time-in-zone）＋阈值版本＋设备分段趋势 共享渲染。AGPL-3.0
   纯函数 + SVG 构建；离线自包含，无 CDN/外链/网络请求。Node 测试经 module.exports 载入纯函数。
   区间由本人定义的阈值切分；算法不生成阈值、不评分、不诊断。缺测/断点记「未知」，不补零、不插值。
   趋势按 (来源,设备) 连续段切分：换设备/换来源即断开，不跨段连线（不同设备口径不可直接比较）。 */
var ZN_NS = 'http' + '://www.w3.org/2000/svg';
var ZN_NO_DATA = '无数据';
var ZN_NO_THRESHOLD_HINT = '尚未定义区间阈值：先在下方保存本人阈值，再查看区间停留。';
var ZN_NO_METRICS_HINT = '无指标数据，重新导入后可显示';

/* 两区间定义：key 对应 activity_zones 返回的 hr/pace；unit 邻接标注；color 用主题令牌。 */
function znZoneDefs() {
    return [
        { key: 'hr', label: '心率', unit: 'bpm', color: 'var(--red, #c0392b)', fmt: 'int' },
        { key: 'pace', label: '配速', unit: 'min/km', color: 'var(--accent)', fmt: 'pace' }
    ];
}

/* 入参＝秒/公里 → m:ss /km；缺测/非正→—（与分面图同口径）。
   注意：本函数**不吃 min/km**。仓库内逐点配速与阈值边界的口径是 min/km
   （track_map._derive_pace、zone_analysis 契约），调用方须自行 ×60 再传入。 */
function znPaceLabel(secPerKm) {
    if (secPerKm == null || !Number.isFinite(secPerKm) || secPerKm <= 0) return '—';
    var m = Math.floor(secPerKm / 60), s = Math.round(secPerKm % 60);
    if (s === 60) { m += 1; s = 0; }
    return m + '′' + String(s).padStart(2, '0') + '″/km';
}

/* 区间边界值格式化（按指标口径）；缺测→—。
   单位口径（r73 定）：hr＝bpm，pace＝**min/km**——与 `track_map._derive_pace`（逐点配速 min/km）、
   `zone_analysis` 头部契约、`znZoneDefs().unit` 三处同源。`znPaceLabel` 入参是秒/公里，
   故此处必须 ×60 换算：此前把 min/km 直接当秒/公里喂进去，6 min/km 会显示成 0′06″/km。 */
function znFmtValue(value, fmt) {
    if (value == null || !Number.isFinite(value)) return '—';
    if (fmt === 'pace') return znPaceLabel(value * 60);
    if (fmt === 'int') return String(Math.round(value));
    return String(Math.round(value * 10) / 10);
}

/* 秒→时长文案（时/分/秒）；缺测/非有限→—。用于区间停留时长。 */
function znDuration(seconds) {
    if (seconds == null || !Number.isFinite(seconds) || seconds < 0) return '—';
    var h = Math.floor(seconds / 3600), m = Math.floor((seconds % 3600) / 60), s = Math.round(seconds % 60);
    if (s === 60) { m += 1; s = 0; }
    if (h > 0) return h + ' 时 ' + m + ' 分';
    if (m > 0) return m + ' 分 ' + s + ' 秒';
    return s + ' 秒';
}

/* 把 time_in_zones 结果展开为有序堆叠段：低于首界 / 各区间 / 高于末界 / 未知(断点)。
   每段 {kind,label,seconds,pct,opacity}；pct 相对 total_s（total_s≤0→0）。不补零、不丢弃未知段。
   区间色用 --accent 不同透明度区分（避免引入额外主题令牌）；低于/未知用 --muted，高于用 --red。 */
function znStackSegments(tiz, def) {
    if (!tiz || !tiz.zones || !tiz.zones.length) return [];
    var total = Number.isFinite(tiz.total_s) && tiz.total_s > 0 ? tiz.total_s : 0;
    var pct = function (s) { return total > 0 ? Math.round((s / total) * 1000) / 10 : 0; };
    var zones = tiz.zones, n = zones.length;
    var segs = [];
    segs.push({ kind: 'below', label: '低于 ' + znFmtValue(zones[0].lo, def.fmt),
                seconds: tiz.below_s || 0, pct: pct(tiz.below_s || 0), color: 'var(--muted)', opacity: 0.5 });
    zones.forEach(function (z, i) {
        segs.push({ kind: 'zone', zone: z.zone,
                    label: znFmtValue(z.lo, def.fmt) + '–' + znFmtValue(z.hi, def.fmt) + ' ' + def.unit,
                    seconds: z.seconds || 0, pct: pct(z.seconds || 0),
                    color: 'var(--accent)', opacity: Math.round((0.35 + 0.6 * (i + 1) / n) * 100) / 100 });
    });
    segs.push({ kind: 'above', label: '高于 ' + znFmtValue(zones[n - 1].hi, def.fmt),
                seconds: tiz.above_s || 0, pct: pct(tiz.above_s || 0), color: 'var(--red, #c0392b)', opacity: 0.7 });
    segs.push({ kind: 'unknown', label: '未知/断点', seconds: tiz.unknown_s || 0,
                pct: pct(tiz.unknown_s || 0), color: 'var(--muted)', opacity: 0.25 });
    return segs;
}

/* 堆叠条 aria 文字替代（读屏）：逐段时长＋占比，含未知段。 */
function znStackAria(def, tiz) {
    var segs = znStackSegments(tiz, def);
    if (!segs.length) return def.label + '区间停留：无数据';
    return def.label + '区间停留（' + def.unit + '）：' + segs.map(function (s) {
        return s.label + ' ' + znDuration(s.seconds) + '（' + s.pct + '%）';
    }).join('；');
}

/* 阈值版本行文案：v{version} · {effective_from} 起 · 边界列表（按口径格式化）。 */
function znThresholdLabel(thr, def) {
    if (!thr) return '—';
    var b = (thr.boundaries || []).map(function (v) { return znFmtValue(v, def.fmt); });
    return 'v' + thr.version + ' · ' + (thr.effective_from || '—') + ' 起 · ' + (b.length ? b.join(' / ') : '无边界');
}

/* 表单边界解析：逗号/空格/分号分隔的数字→升序前的原始数组；空/全非数→null（交由后端校验）。 */
function znParseBoundaries(text) {
    if (text == null) return null;
    var parts = String(text).split(/[,，;；\s]+/).filter(function (p) { return p.length > 0; });
    if (!parts.length) return null;
    var nums = parts.map(function (p) { return Number(p); });
    if (nums.some(function (v) { return !Number.isFinite(v); })) return null;
    return nums;
}

/* 趋势段→序列：仅取 has_zones 的点，y=有效区间时长 covered=total_s-unknown_s（趋势点带 total_s/unknown_s）；
   device/source 标记。换设备/来源已由后端 split_by_device 断段；此处不跨段连线。hasData=有效点≥2。 */
function znTrendSeries(segment) {
    var pts = (segment && segment.points) || [];
    var xs = [], ys = [], labels = [];
    pts.forEach(function (p, i) {
        if (p && p.has_zones && Number.isFinite(p.total_s)) {
            var cov = p.total_s - (Number.isFinite(p.unknown_s) ? p.unknown_s : 0);
            xs.push(i); ys.push(cov); labels.push(rmLocalTime(p.start_time,true));
        }
    });
    return {
        device: segment ? segment.device : null, source: segment ? segment.source : null,
        xs: xs, ys: ys, labels: labels, hasData: ys.length >= 2,
        min: ys.length ? Math.min.apply(null, ys) : null,
        max: ys.length ? Math.max.apply(null, ys) : null
    };
}

/* ---- SVG 构建（浏览器端调用；Node 纯函数测试不执行） ---- */
function znEl(name, attrs, parent) {
    var el = document.createElementNS(ZN_NS, name);
    Object.keys(attrs).forEach(function (k) { el.setAttribute(k, attrs[k]); });
    if (parent) parent.appendChild(el);
    return el;
}

/* 在 host 内渲染单指标区间停留堆叠条（svg.zn-stack > rect.zn-seg）＋图例（时长/占比）。
   无 zones（无阈值/无指标）→不建 SVG，返回 hasData=false，由页面显示占位（不补零）。 */
function znRenderStack(host, tiz, def, opts) {
    opts = opts || {};
    var width = opts.width || 760, height = opts.height || 56, pad = opts.pad || 6;
    var segs = znStackSegments(tiz, def);
    if (!segs.length) return { hasData: false, segments: [] };
    var svg = znEl('svg', {
        class: 'zn-stack', 'data-zone': def.key, viewBox: '0 0 ' + width + ' ' + height,
        style: 'width:100%;height:auto;background:var(--panel);border:1px solid var(--line);border-radius:8px'
    }, host);
    svg.setAttribute('role', 'img');
    svg.setAttribute('aria-label', znStackAria(def, tiz));
    svg.setAttribute('tabindex', '0');
    var innerW = width - 2 * pad, x = pad;
    segs.forEach(function (s) {
        var w = (s.pct / 100) * innerW;
        if (w <= 0) return;                       // 0 占比段不画矩形（图例仍列出）
        var rect = znEl('rect', {
            class: 'zn-seg', 'data-kind': s.kind, x: x.toFixed(2), y: pad,
            width: w.toFixed(2), height: height - 2 * pad, fill: s.color, opacity: s.opacity
        }, svg);
        var title = znEl('title', {}, rect);
        title.textContent = s.label + '：' + znDuration(s.seconds) + '（' + s.pct + '%）';
        x += w;
    });
    // 图例（HTML，textContent 插入；含未知段，不丢弃）
    var legend = document.createElement('ul');
    legend.className = 'zn-legend';
    segs.forEach(function (s) {
        var li = document.createElement('li');
        var sw = document.createElement('span');
        sw.className = 'zn-swatch';
        sw.style.background = s.color;
        sw.style.opacity = s.opacity;
        var txt = document.createElement('span');
        txt.textContent = s.label + ' · ' + znDuration(s.seconds) + ' · ' + s.pct + '%';
        li.append(sw, txt);
        legend.appendChild(li);
    });
    host.appendChild(legend);
    return { hasData: true, segments: segs, svg: svg };
}

/* 趋势折线 path：横轴按点序号映射，纵轴按本段 [min,max]；仅连有效点（≥2）。 */
function znLinePath(xs, ys, width, height, pad, yMin, yMax) {
    if (!xs || xs.length < 2) return '';
    var spanX = Math.max(xs.length - 1, 1), spanY = Math.max(yMax - yMin, 1e-9);
    var pts = xs.map(function (x, i) {
        return { x: pad + (i / spanX) * (width - 2 * pad),
                 y: height - pad - ((ys[i] - yMin) / spanY) * (height - 2 * pad) };
    });
    return pts.map(function (p, i) { return (i ? 'L' : 'M') + p.x.toFixed(2) + ' ' + p.y.toFixed(2); }).join('');
}

/* 在 host 内渲染设备分段趋势：每段一个 panel（设备/来源标题＋折线 SVG），段间不连线。
   返回 {segments:[{device,source,hasData}], anyData}。无段→anyData=false。 */
function znRenderTrend(host, trend, def, opts) {
    opts = opts || {};
    var width = opts.width || 760, height = opts.height || 160, pad = opts.pad || 34;
    var segments = (trend && trend.segments) || [];
    var out = [];
    segments.forEach(function (seg) {
        var series = znTrendSeries(seg);
        var sec = document.createElement('section');
        sec.className = 'rm-panel zn-trend-seg';
        sec.setAttribute('data-device', series.device == null ? '' : series.device);
        var h = document.createElement('h3');
        h.textContent = (series.device || '设备未知') + ' · 来源 ' + (series.source || '未知');
        sec.appendChild(h);
        var chartHost = document.createElement('div');
        chartHost.className = 'zn-charthost';
        sec.appendChild(chartHost);
        if (series.hasData) {
            var svg = znEl('svg', {
                class: 'zn-trend', 'data-zone': def.key, viewBox: '0 0 ' + width + ' ' + height,
                style: 'width:100%;height:auto;background:var(--panel);border:1px solid var(--line);border-radius:8px'
            }, chartHost);
            svg.setAttribute('role', 'img');
            svg.setAttribute('aria-label', def.label + '区间有效时长趋势（' + (series.device || '设备未知') + '）：最低 '
                + znDuration(series.min) + '，最高 ' + znDuration(series.max) + '，横轴为活动次序');
            svg.setAttribute('tabindex', '0');
            var d = znLinePath(series.xs, series.ys, width, height, pad, series.min, series.max);
            znEl('path', { class: 'zn-line', d: d, fill: 'none', stroke: def.color, 'stroke-width': '2',
                           'stroke-linejoin': 'round', 'stroke-linecap': 'round' }, svg);
            var unit = znEl('text', { x: pad, y: 16, 'font-size': '12', fill: 'var(--muted)' }, svg);
            unit.textContent = def.label + '有效区间时长';
        } else {
            var empty = document.createElement('p');
            empty.className = 'zn-empty';
            empty.textContent = ZN_NO_DATA + '：该设备段有效区间点不足，不连线。';
            chartHost.appendChild(empty);
        }
        host.appendChild(sec);
        out.push({ device: series.device, source: series.source, hasData: series.hasData });
    });
    return { segments: out, anyData: out.some(function (s) { return s.hasData; }) };
}

/* ── 本人近期分布（r73 录入引导）────────────────────────────────────────────
   命题：阈值必须由本人定义，但没有依据就填不出这串数字——生产 zone_thresholds 实测
   0 行，区间分析与教练建议整体空转。这里只做**描述性统计**帮用户判断该填哪些数，
   绝不产出边界候选、不预填、不评分、不诊断（契约见 zone_analysis.py 头部）。        */
var ZN_GUIDE_WINDOW_DAYS = 90;
var ZN_GUIDE_MIN_SAMPLES = 5;

/* 分位数（线性插值口径）：只收有限正数，剔除 null/undefined/''/NaN/Infinity/布尔/≤0——
   与后端 `_valid`「缺测不补零、不插值」同伦理。升序后按 idx=(n-1)*p/100 取插值；
   n=0 只返回 {n:0}，不编造分位。points 默认 [10,25,50,75,90]。 */
function znPercentiles(values, points) {
    var pts = points || [10, 25, 50, 75, 90];
    var v = [];
    (values || []).forEach(function (x) {
        if (x == null || x === '' || typeof x === 'boolean') return;
        var n = Number(x);
        if (Number.isFinite(n) && n > 0) v.push(n);
    });
    v.sort(function (a, b) { return a - b; });
    var out = { n: v.length };
    if (!v.length) return out;
    out.min = v[0];
    out.max = v[v.length - 1];
    pts.forEach(function (p) {
        var idx = (v.length - 1) * p / 100, lo = Math.floor(idx), hi = Math.ceil(idx);
        out['p' + p] = lo === hi ? v[lo] : v[lo] + (v[hi] - v[lo]) * (idx - lo);
    });
    return out;
}

/* 汇总本人窗口内分布。输入＝/api/running/activities 的 rows。
   心率取 avg_hr（bpm）；配速由 duration_s*1000/(distance_m*60) 推 **min/km**
   （与 _derive_pace 同单位，故与阈值边界可直接对照）。start_time 不可解析、落在窗口外、
   指标缺测分别计数。opts：{days, min_samples, now}（now 仅供测试注入，默认当前时间）。 */
function znGuideSummary(activities, opts) {
    opts = opts || {};
    var days = opts.days || ZN_GUIDE_WINDOW_DAYS;
    var minSamples = opts.min_samples || ZN_GUIDE_MIN_SAMPLES;
    var nowMs = (opts.now == null ? Date.now() : opts.now);
    var cutoff = nowMs - days * 86400000;
    var hrs = [], paces = [];
    var skipped = { bad_time: 0, out_of_window: 0, no_hr: 0, no_pace: 0 };
    (activities || []).forEach(function (a) {
        if (!a) return;
        var t = Date.parse(a.start_time);
        if (!Number.isFinite(t)) { skipped.bad_time += 1; return; }
        if (t < cutoff) { skipped.out_of_window += 1; return; }
        if (typeof a.avg_hr === 'boolean' || a.avg_hr == null || a.avg_hr === '') skipped.no_hr += 1;
        else { var h = Number(a.avg_hr); if (Number.isFinite(h) && h > 0) hrs.push(h); else skipped.no_hr += 1; }
        var d = Number(a.distance_m), s = Number(a.duration_s);
        if (Number.isFinite(d) && Number.isFinite(s) && d > 0 && s > 0) paces.push(s * 1000 / (d * 60));
        else skipped.no_pace += 1;
    });
    var hr = znPercentiles(hrs), pace = znPercentiles(paces);
    hr.enough = hr.n >= minSamples;
    pace.enough = pace.n >= minSamples;
    return { window_days: days, min_samples: minSamples, hr: hr, pace: pace, skipped: skipped };
}

/* 分布文案行（纯文本，读屏友好）。样本不足必须明说不足，不许硬算分位。 */
function znGuideLines(summary) {
    if (!summary) return [];
    var w = summary.window_days, min = summary.min_samples, out = [];
    var hr = summary.hr || {}, pace = summary.pace || {};
    if (hr.enough) {
        out.push('心率（近 ' + w + ' 天，' + hr.n + ' 条有效）：中位 ' + Math.round(hr.p50) +
            ' · p75 ' + Math.round(hr.p75) + ' · p90 ' + Math.round(hr.p90) + ' bpm');
    } else {
        out.push('心率：窗口内有效样本 ' + (hr.n || 0) + ' 条，少于 ' + min + ' 条，不显示分位（小样本会误导）。');
    }
    if (pace.enough) {
        out.push('配速（近 ' + w + ' 天，' + pace.n + ' 条有效）：中位 ' + znPaceLabel(pace.p50 * 60) +
            ' · p75 ' + znPaceLabel(pace.p75 * 60) + ' · p90 ' + znPaceLabel(pace.p90 * 60));
    } else {
        out.push('配速：窗口内有效样本 ' + (pace.n || 0) + ' 条，少于 ' + min + ' 条，不显示分位。');
    }
    var sk = summary.skipped || {};
    out.push('剔除不计：缺心率 ' + (sk.no_hr || 0) + ' · 缺距离或时长 ' + (sk.no_pace || 0) +
        ' · 窗口外 ' + (sk.out_of_window || 0) + ' · 时间无法解析 ' + (sk.bad_time || 0));
    return out;
}

if (typeof module !== 'undefined' && module.exports) {
    module.exports = {
        ZN_NO_DATA: ZN_NO_DATA, ZN_NO_THRESHOLD_HINT: ZN_NO_THRESHOLD_HINT, ZN_NO_METRICS_HINT: ZN_NO_METRICS_HINT,
        ZN_GUIDE_WINDOW_DAYS: ZN_GUIDE_WINDOW_DAYS, ZN_GUIDE_MIN_SAMPLES: ZN_GUIDE_MIN_SAMPLES,
        znZoneDefs: znZoneDefs, znPaceLabel: znPaceLabel, znFmtValue: znFmtValue, znDuration: znDuration,
        znStackSegments: znStackSegments, znStackAria: znStackAria, znThresholdLabel: znThresholdLabel,
        znParseBoundaries: znParseBoundaries, znTrendSeries: znTrendSeries,
        znPercentiles: znPercentiles, znGuideSummary: znGuideSummary, znGuideLines: znGuideLines,
        znEl: znEl, znRenderStack: znRenderStack, znLinePath: znLinePath, znRenderTrend: znRenderTrend
    };
}