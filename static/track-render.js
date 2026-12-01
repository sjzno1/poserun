'use strict';
/* poseRun P2 切片②：轨迹/海拔共享渲染（轨迹页与收藏路线页复用）。AGPL-3.0
   纯函数 + SVG 构建；离线自包含，无 CDN/外链。Node 测试经 module.exports 载入纯函数。 */
var TM_NO_TRACK = '无轨迹数据';
var TM_NO_TRACK_HINT = '该活动为手工录入或导入文件不含轨迹点；仅 Garmin FIT/GPX 导入带轨迹。';
var TM_NS = 'http' + '://www.w3.org/2000/svg';
var TM_R = 6371000;

function tmHaversine(a, b) {
    var toRad = Math.PI / 180;
    var dLat = (b.lat - a.lat) * toRad, dLon = (b.lon - a.lon) * toRad;
    var s = Math.sin(dLat / 2) * Math.sin(dLat / 2) +
        Math.cos(a.lat * toRad) * Math.cos(b.lat * toRad) * Math.sin(dLon / 2) * Math.sin(dLon / 2);
    return 2 * TM_R * Math.asin(Math.min(1, Math.sqrt(s)));
}

function tmProject(points, width, height, pad) {
    var lat0 = points.reduce(function (s, p) { return s + p.lat; }, 0) / points.length;
    var kx = Math.cos(lat0 * Math.PI / 180);
    var xs = points.map(function (p) { return p.lon * kx; });
    var ys = points.map(function (p) { return p.lat; });
    var minX = Math.min.apply(null, xs), maxX = Math.max.apply(null, xs);
    var minY = Math.min.apply(null, ys), maxY = Math.max.apply(null, ys);
    var dx = maxX - minX, dy = maxY - minY;
    var scale = Math.min((width - 2 * pad) / Math.max(dx, 1e-9), (height - 2 * pad) / Math.max(dy, 1e-9));
    var offX = (width - dx * scale) / 2, offY = (height - dy * scale) / 2;
    var pts = points.map(function (p, i) {
        return { x: offX + (xs[i] - minX) * scale, y: height - (offY + (ys[i] - minY) * scale), ele: p.ele, time: p.time };
    });
    var spanMeters = 0;
    for (var i = 1; i < points.length; i++) spanMeters += tmHaversine(points[i - 1], points[i]);
    return { pts: pts, spanMeters: spanMeters, dx: dx, dy: dy, scale: scale };
}

function tmPathD(pts) {
    if (!pts.length) return '';
    return pts.map(function (p, i) { return (i ? 'L' : 'M') + p.x.toFixed(2) + ' ' + p.y.toFixed(2); }).join('');
}

function tmScaleBar(spanMeters) {
    var target = Math.max(spanMeters / 5, 50);
    var pow = Math.pow(10, Math.floor(Math.log10(target)));
    var nice = [1, 2, 5, 10].map(function (m) { return m * pow; }).find(function (v) { return v >= target; }) || 10 * pow;
    return { meters: nice, label: nice >= 1000 ? (nice / 1000) + ' km' : nice + ' m' };
}

function tmElevation(points) {
    var xs = [0], eles = [points.length ? points[0].ele : null];
    for (var i = 1; i < points.length; i++) {
        xs.push(xs[i - 1] + tmHaversine(points[i - 1], points[i]));
        eles.push(points[i].ele);
    }
    var valid = eles.filter(function (v) { return v != null && Number.isFinite(v); });
    return {
        xs: xs, eles: eles, hasEle: valid.length > 0,
        min: valid.length ? Math.min.apply(null, valid) : null,
        max: valid.length ? Math.max.apply(null, valid) : null,
        total: xs.length ? xs[xs.length - 1] : 0
    };
}

function tmElevPathD(xs, eles, width, height, pad) {
    var pairs = [];
    for (var i = 0; i < xs.length; i++) if (eles[i] != null && Number.isFinite(eles[i])) pairs.push([xs[i], eles[i]]);
    if (!pairs.length) return { line: '', area: '' };
    var maxX = Math.max.apply(null, pairs.map(function (p) { return p[0]; })) || 1;
    var minY = Math.min.apply(null, pairs.map(function (p) { return p[1]; }));
    var maxY = Math.max.apply(null, pairs.map(function (p) { return p[1]; }));
    var spanY = Math.max(maxY - minY, 1);
    var pts = pairs.map(function (p) {
        return { x: pad + (p[0] / maxX) * (width - 2 * pad), y: height - pad - ((p[1] - minY) / spanY) * (height - 2 * pad) };
    });
    var line = tmPathD(pts);
    var area = line + 'L' + pts[pts.length - 1].x.toFixed(2) + ' ' + (height - pad) + 'L' + pts[0].x.toFixed(2) + ' ' + (height - pad) + 'Z';
    return { line: line, area: area };
}

/* 累计爬升：仅统计相邻有效海拔的正增量；有效点不足 2 个返回 null（不编造 0）。 */
function tmElevGain(eles) {
    var valid = eles.filter(function (v) { return typeof v === 'number' && Number.isFinite(v); });
    if (valid.length < 2) return null;
    var gain = 0;
    for (var i = 1; i < valid.length; i++) {
        var d = valid[i] - valid[i - 1];
        if (d > 0) gain += d;
    }
    return gain;
}

/* 爬升标注口径：导入摘要优先（含 0）；摘要缺失才用轨迹推算并标「未核验」；两者皆缺显示 —。 */
function tmGainLabel(summaryGain, derivedGain) {
    if (typeof summaryGain === 'number' && Number.isFinite(summaryGain)) {
        return { derived: false, text: '累计爬升 ' + Math.round(summaryGain) + ' m（导入摘要）' };
    }
    if (typeof derivedGain === 'number' && Number.isFinite(derivedGain)) {
        return { derived: true, text: '累计爬升 ≈' + Math.round(derivedGain) + ' m（轨迹推算 · 未核验）' };
    }
    return { derived: false, text: '累计爬升 —' };
}

function tmPace(distanceM, durationS) {
    if (!distanceM || !durationS) return '—';
    var secPerKm = durationS / (distanceM / 1000);
    var m = Math.floor(secPerKm / 60), s = Math.round(secPerKm % 60);
    if (s === 60) { m += 1; s = 0; }
    return m + ':' + String(s).padStart(2, '0') + ' /km';
}

function tmDuration(seconds) {
    if (!seconds) return '—';
    var h = Math.floor(seconds / 3600), m = Math.floor((seconds % 3600) / 60), s = Math.round(seconds % 60);
    return h ? h + ':' + String(m).padStart(2, '0') + ':' + String(s).padStart(2, '0') : m + ':' + String(s).padStart(2, '0');
}

function tmSummary(activity) {
    var sourceMap = { gpx: 'GPX 导入', fit: 'FIT 导入', garmin: 'Garmin 同步', manual: '手工录入' };
    return {
        date: String(activity.start_time || '').slice(0, 16).replace('T', ' '),
        distance: activity.distance_m != null ? (activity.distance_m / 1000).toFixed(2) + ' km' : '—',
        duration: tmDuration(activity.duration_s),
        pace: tmPace(activity.distance_m, activity.duration_s),
        source: sourceMap[activity.source] || activity.source || '—'
    };
}

function tmAriaLabel(pointCount, totalKm) {
    return '轨迹地图：' + pointCount + ' 个点，全程约 ' + totalKm.toFixed(2) + ' 公里';
}

/* ---- SVG 构建（浏览器端调用；Node 纯函数测试不执行） ---- */

function tmEl(name, attrs, parent) {
    var el = document.createElementNS(TM_NS, name);
    Object.keys(attrs).forEach(function (k) { el.setAttribute(k, attrs[k]); });
    if (parent) parent.appendChild(el);
    return el;
}

/* 在 host 内渲染轨迹 SVG（svg#trackMap > path#trackPath + 起终点 + 比例尺）。 */
function tmRenderTrack(host, points) {
    var proj = tmProject(points, 800, 500, 30);
    var svg = tmEl('svg', { id: 'trackMap', viewBox: '0 0 800 500', style: 'width:100%;height:auto;background:var(--soft);border:1px solid var(--line);border-radius:8px' }, host);
    svg.setAttribute('role', 'img');
    var totalKm = proj.spanMeters / 1000;
    svg.setAttribute('aria-label', tmAriaLabel(points.length, totalKm));
    tmEl('path', { id: 'trackPath', d: tmPathD(proj.pts), fill: 'none', stroke: 'var(--accent)', 'stroke-width': '3', 'stroke-linejoin': 'round', 'stroke-linecap': 'round' }, svg);
    if (proj.pts.length) {
        tmEl('circle', { id: 'trackStart', cx: proj.pts[0].x, cy: proj.pts[0].y, r: '6', fill: 'var(--green)', stroke: 'var(--panel)', 'stroke-width': '2' }, svg);
        tmEl('circle', { id: 'trackEnd', cx: proj.pts[proj.pts.length - 1].x, cy: proj.pts[proj.pts.length - 1].y, r: '6', fill: 'var(--accent)', stroke: 'var(--panel)', 'stroke-width': '2' }, svg);
    }
    var scale = tmScaleBar(proj.spanMeters);
    var pxPerMeter = (800 - 60) / Math.max(proj.dx, proj.dy);
    var barW = Math.max(20, scale.meters * pxPerMeter);
    var g = tmEl('g', { id: 'scaleBar' }, svg);
    tmEl('line', { id: 'trackScale', x1: 30, y1: 478, x2: 30 + barW, y2: 478, stroke: 'var(--ink)', 'stroke-width': '2' }, g);
    var label = tmEl('text', { id: 'trackScaleLabel', x: 30, y: 470, 'font-size': '13', fill: 'var(--ink)' }, g);
    label.textContent = '比例尺 ' + scale.label;
    return { svg: svg, proj: proj, totalKm: totalKm };
}

/* 在 host 内渲染海拔剖面（svg#elevChart > #elevArea/#elevLine）＋爬升标注。
   opts.gainLabelEl 传入既有标注元素则复用，否则在 host 内新建 p#elevGainLabel。
   无海拔时不建 SVG，返回 hasEle=false 由页面显示空态文案。 */
function tmRenderElev(host, points, opts) {
    opts = opts || {};
    var elev = tmElevation(points);
    if (!elev.hasEle) return { elev: elev, hasEle: false };
    var svg = tmEl('svg', { id: 'elevChart', viewBox: '0 0 800 220', style: 'width:100%;height:auto;background:var(--panel);border:1px solid var(--line);border-radius:8px' }, host);
    svg.setAttribute('role', 'img');
    svg.setAttribute('aria-label', '海拔剖面图：最低 ' + Math.round(elev.min) + ' 米，最高 ' + Math.round(elev.max) + ' 米');
    var d = tmElevPathD(elev.xs, elev.eles, 800, 220, 30);
    tmEl('path', { id: 'elevArea', d: d.area, fill: 'var(--soft)', stroke: 'none' }, svg);
    tmEl('path', { id: 'elevLine', d: d.line, fill: 'none', stroke: 'var(--accent)', 'stroke-width': '2' }, svg);
    var lo = tmEl('text', { x: 30, y: 212, 'font-size': '12', fill: 'var(--muted)' }, svg);
    lo.textContent = '最低 ' + Math.round(elev.min) + ' m';
    var hi = tmEl('text', { x: 30, y: 24, 'font-size': '12', fill: 'var(--muted)' }, svg);
    hi.textContent = '最高 ' + Math.round(elev.max) + ' m';
    var gainEl = opts.gainLabelEl;
    if (!gainEl) {
        gainEl = document.createElement('p');
        gainEl.id = 'elevGainLabel';
        gainEl.className = 'rm-evidence';
        host.appendChild(gainEl);
    }
    gainEl.textContent = tmGainLabel(opts.summaryGain, tmElevGain(elev.eles)).text;
    return { elev: elev, hasEle: true };
}

if (typeof module !== 'undefined' && module.exports) {
    module.exports = {
        TM_NO_TRACK: TM_NO_TRACK, TM_NO_TRACK_HINT: TM_NO_TRACK_HINT,
        tmHaversine: tmHaversine, tmProject: tmProject, tmPathD: tmPathD, tmScaleBar: tmScaleBar,
        tmElevation: tmElevation, tmElevPathD: tmElevPathD, tmElevGain: tmElevGain, tmGainLabel: tmGainLabel,
        tmPace: tmPace, tmDuration: tmDuration, tmSummary: tmSummary, tmAriaLabel: tmAriaLabel,
        tmEl: tmEl, tmRenderTrack: tmRenderTrack, tmRenderElev: tmRenderElev
    };
}
