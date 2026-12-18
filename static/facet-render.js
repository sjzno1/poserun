'use strict';
/* poseRun P2 缺口批切片③：配速/心率/步频/海拔 四联分面图（small multiples）共享渲染。AGPL-3.0
   纯函数 + SVG 构建；离线自包含，无 CDN/外链/网络请求。Node 测试经 module.exports 载入纯函数。
   四面共享同一距离横轴（km），纵轴各自单位邻接标注；缺某指标→该面「无数据」占位，不连线、不补零、不插值。 */
var FC_NS = 'http' + '://www.w3.org/2000/svg';
var FC_NO_DATA = '无数据';
var FC_NO_METRICS_HINT = '无指标数据，重新导入后可显示';

/* 四面定义：key 对应采样点字段；unit 邻接纵轴标注；color 用主题令牌。 */
function fcFacetDefs() {
    return [
        { key: 'pace', label: '配速', unit: 'min/km', color: 'var(--accent)', fmt: 'pace' },
        { key: 'hr', label: '心率', unit: 'bpm', color: 'var(--red, #c0392b)', fmt: 'int' },
        { key: 'cad', label: '步频', unit: 'spm', color: 'var(--green)', fmt: 'int' },
        { key: 'ele', label: '海拔', unit: 'm', color: 'var(--muted)', fmt: 'num' }
    ];
}

/* 从采样序列提取某指标 {xs(米),ys}；过滤 null/非有限值（不补零）。hasData=有效点≥2。 */
function fcSeries(samples, key) {
    var xs = [], ys = [];
    (samples || []).forEach(function (s) {
        var v = s ? s[key] : null;
        if (v != null && Number.isFinite(v)) { xs.push(s.d_m); ys.push(v); }
    });
    return {
        xs: xs, ys: ys, hasData: ys.length >= 2,
        min: ys.length ? Math.min.apply(null, ys) : null,
        max: ys.length ? Math.max.apply(null, ys) : null
    };
}

/* 共享横轴域：所有采样点最大累计距离（米）。空序列→0。 */
function fcXMax(samples) {
    var m = 0;
    (samples || []).forEach(function (s) { if (s && Number.isFinite(s.d_m) && s.d_m > m) m = s.d_m; });
    return m;
}

/* 入参＝秒/公里 → m:ss /km；缺测→—。本函数不吃 min/km，调用方须 ×60（见 fcTickLabel）。 */
function fcPaceLabel(secPerKm) {
    if (secPerKm == null || !Number.isFinite(secPerKm) || secPerKm <= 0) return '—';
    var m = Math.floor(secPerKm / 60), s = Math.round(secPerKm % 60);
    if (s === 60) { m += 1; s = 0; }
    return m + '′' + String(s).padStart(2, '0') + '″/km';
}

/* 纵轴刻度值格式化（按指标口径）。
   pace 样本与阈值同为 **min/km**（`track_map._derive_pace`、`fcFacetDefs().unit` 同源），
   而 `fcPaceLabel` 入参是秒/公里，故此处 ×60。此前少乘 60：生产真实 7.5–156 min/km
   被显示成 0′08″–2′37″/km（r73 用活动 95/94 的 samples_json 实测复现）。 */
function fcTickLabel(value, fmt) {
    if (value == null || !Number.isFinite(value)) return '—';
    if (fmt === 'pace') return fcPaceLabel(value * 60);
    if (fmt === 'int') return String(Math.round(value));
    return String(Math.round(value * 10) / 10);
}

/* 共享横轴距离刻度（km），返回 [{m,label}]；xMax 米。 */
function fcAxisTicks(xMax, count) {
    count = count || 5;
    if (!xMax || xMax <= 0) return [{ m: 0, label: '0 km' }];
    var out = [];
    for (var i = 0; i <= count; i++) {
        var m = xMax * i / count;
        out.push({ m: m, label: (Math.round(m / 100) / 10) + ' km' });
    }
    return out;
}

/* 序列→SVG path d：横轴按共享 xMax 映射，纵轴按本面 [yMin,yMax] 映射。
   仅连接有效点（已在 fcSeries 过滤）；不足 2 点返回 ''（不连线）。 */
function fcLinePath(xs, ys, width, height, pad, xMax, yMin, yMax) {
    if (!xs || xs.length < 2) return '';
    var spanX = Math.max(xMax, 1e-9);
    var spanY = Math.max(yMax - yMin, 1e-9);
    var pts = xs.map(function (x, i) {
        return {
            x: pad + (x / spanX) * (width - 2 * pad),
            y: height - pad - ((ys[i] - yMin) / spanY) * (height - 2 * pad)
        };
    });
    return pts.map(function (p, i) { return (i ? 'L' : 'M') + p.x.toFixed(2) + ' ' + p.y.toFixed(2); }).join('');
}

/* 分面图 aria 文字替代。 */
function fcAriaLabel(def, series) {
    if (!series.hasData) return def.label + '分面图：无数据';
    var lo = fcTickLabel(series.min, def.fmt), hi = fcTickLabel(series.max, def.fmt);
    return def.label + '分面图（' + def.unit + '）：最低 ' + lo + '，最高 ' + hi + '，横轴为累计距离';
}

/* ---- SVG 构建（浏览器端调用；Node 纯函数测试不执行） ---- */
function fcEl(name, attrs, parent) {
    var el = document.createElementNS(FC_NS, name);
    Object.keys(attrs).forEach(function (k) { el.setAttribute(k, attrs[k]); });
    if (parent) parent.appendChild(el);
    return el;
}

/* 在 host 内渲染单面 SVG（svg.fc-chart > path.fc-line + 纵轴单位/极值标注 + 共享横轴刻度）。
   无数据→不建 SVG，返回 hasData=false，由页面显示「无数据」占位（不连线、不补零）。 */
function fcRenderFacet(host, samples, def, xMax, opts) {
    opts = opts || {};
    var width = opts.width || 800, height = opts.height || 180, pad = opts.pad || 34;
    var series = fcSeries(samples, def.key);
    if (!series.hasData) return { series: series, hasData: false };
    var svg = fcEl('svg', {
        class: 'fc-chart', 'data-facet': def.key, viewBox: '0 0 ' + width + ' ' + height,
        style: 'width:100%;height:auto;background:var(--panel);border:1px solid var(--line);border-radius:8px'
    }, host);
    svg.setAttribute('role', 'img');
    svg.setAttribute('aria-label', fcAriaLabel(def, series));
    svg.setAttribute('tabindex', '0');
    var d = fcLinePath(series.xs, series.ys, width, height, pad, xMax, series.min, series.max);
    fcEl('path', { class: 'fc-line', 'data-facet': def.key, d: d, fill: 'none', stroke: def.color, 'stroke-width': '2', 'stroke-linejoin': 'round', 'stroke-linecap': 'round' }, svg);
    // 纵轴单位＋极值邻接标注
    var unit = fcEl('text', { class: 'fc-unit', x: pad, y: 16, 'font-size': '12', fill: 'var(--muted)' }, svg);
    unit.textContent = def.label + '（' + def.unit + '）';
    var hi = fcEl('text', { class: 'fc-max', x: width - pad, y: 16, 'font-size': '12', fill: 'var(--muted)', 'text-anchor': 'end' }, svg);
    hi.textContent = '高 ' + fcTickLabel(series.max, def.fmt);
    var lo = fcEl('text', { class: 'fc-min', x: width - pad, y: height - pad + 16, 'font-size': '12', fill: 'var(--muted)', 'text-anchor': 'end' }, svg);
    lo.textContent = '低 ' + fcTickLabel(series.min, def.fmt);
    // 共享横轴刻度（距离 km）
    fcAxisTicks(xMax, 4).forEach(function (t) {
        var x = pad + (t.m / Math.max(xMax, 1e-9)) * (width - 2 * pad);
        fcEl('line', { class: 'fc-tick', x1: x, y1: height - pad, x2: x, y2: height - pad + 4, stroke: 'var(--line)', 'stroke-width': '1' }, svg);
        var tl = fcEl('text', { class: 'fc-ticklabel', x: x, y: height - 6, 'font-size': '11', fill: 'var(--muted)', 'text-anchor': 'middle' }, svg);
        tl.textContent = t.label;
    });
    return { series: series, hasData: true, svg: svg };
}

/* 在 host 内渲染四联分面（纵向对齐、共享 xMax）。返回 {facets:[{key,hasData}], xMax, anyData}。
   每面：h3 标题 + 图 host + 无数据占位 p（缺测时显示）。 */
function fcRenderAll(host, samples, opts) {
    opts = opts || {};
    var xMax = fcXMax(samples);
    var defs = fcFacetDefs();
    var facets = [];
    defs.forEach(function (def) {
        var sec = document.createElement('section');
        sec.className = 'rm-panel fc-facet';
        sec.setAttribute('data-facet', def.key);
        var h = document.createElement('h2');
        h.textContent = def.label;
        sec.appendChild(h);
        var chartHost = document.createElement('div');
        chartHost.className = 'fc-charthost';
        sec.appendChild(chartHost);
        var empty = document.createElement('p');
        empty.className = 'fc-empty';
        empty.textContent = FC_NO_DATA + '：导入文件未包含该指标。';
        empty.hidden = true;
        sec.appendChild(empty);
        host.appendChild(sec);
        var built = fcRenderFacet(chartHost, samples, def, xMax, opts);
        empty.hidden = built.hasData;
        facets.push({ key: def.key, hasData: built.hasData });
    });
    return { facets: facets, xMax: xMax, anyData: facets.some(function (f) { return f.hasData; }) };
}

if (typeof module !== 'undefined' && module.exports) {
    module.exports = {
        FC_NO_DATA: FC_NO_DATA, FC_NO_METRICS_HINT: FC_NO_METRICS_HINT,
        fcFacetDefs: fcFacetDefs, fcSeries: fcSeries, fcXMax: fcXMax, fcPaceLabel: fcPaceLabel,
        fcTickLabel: fcTickLabel, fcAxisTicks: fcAxisTicks, fcLinePath: fcLinePath, fcAriaLabel: fcAriaLabel,
        fcEl: fcEl, fcRenderFacet: fcRenderFacet, fcRenderAll: fcRenderAll
    };
}