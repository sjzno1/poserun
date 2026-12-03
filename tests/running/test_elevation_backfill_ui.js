'use strict';
// r25 海拔回填：设备 total_ascent 落库后前端标注口径（纯函数，无浏览器）。AGPL-3.0
// 本片前端零改动——回填只是让 activities.elevation_gain_m 从 NULL 变成整米数值；
// 本文件守住"回填值走导入摘要口径、0 与缺测严格区分、缺测不得伪造"这三条契约。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const renderJs = fs.readFileSync(path.resolve(__dirname, '../../static/track-render.js'), 'utf8');
const trackHtml = fs.readFileSync(path.resolve(__dirname, '../../running/activity-track.html'), 'utf8');

function loadPure() {
    const mod = { exports: {} };
    const context = vm.createContext({ module: mod });
    vm.runInContext(renderJs, context, { filename: 'track-render.js' });
    return mod.exports;
}

test('r25 回填整米值走「导入摘要」口径，且不出现推算/未核验字样', () => {
    const m = loadPure();
    // 探针实测真机 session total_ascent：12 m / 33 m
    for (const gain of [12, 33, 1200]) {
        const label = m.tmGainLabel(gain, 152.2);   // 轨迹推算值给得再大也不参与
        assert.equal(label.derived, false, String(gain));
        assert.equal(label.text, '累计爬升 ' + gain + ' m（导入摘要）');
        assert.doesNotMatch(label.text, /推算|未核验/);
    }
});

test('r25 回填 0 是设备真值：显示 0 m 导入摘要，绝不退回轨迹推算或占位', () => {
    const m = loadPure();
    const zero = m.tmGainLabel(0, 158.9);
    assert.equal(zero.derived, false);
    assert.equal(zero.text, '累计爬升 0 m（导入摘要）');
    assert.doesNotMatch(zero.text, /≈|—/);
});

test('r25 缺测（NULL）才允许降级：有轨迹则标推算未核验，无轨迹显示占位，都不显示导入摘要', () => {
    const m = loadPure();
    const derived = m.tmGainLabel(null, 88.6);
    assert.equal(derived.derived, true);
    assert.match(derived.text, /≈89 m/);
    assert.match(derived.text, /未核验/);
    assert.doesNotMatch(derived.text, /导入摘要/);
    const empty = m.tmGainLabel(null, null);
    assert.equal(empty.text, '累计爬升 —');
    assert.equal(empty.derived, false);
    // 非法值（NaN/字符串）等同缺测，不污染成 0
    assert.equal(m.tmGainLabel(NaN, 5).derived, true);
    assert.equal(m.tmGainLabel('12', 5).derived, true);
});

test('r25 轨迹页把 activity.elevation_gain_m 原样送进 summaryGain（前端不做二次加工）', () => {
    assert.match(trackHtml, /id="elevGainLabel"/);
    const script = [...trackHtml.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(x => x[1]).at(-1);
    assert.match(script, /summaryGain:\s*activity\?\.elevation_gain_m|summaryGain:\s*activity\?activity\.elevation_gain_m:null/);
    assert.match(script, /tmGainLabel\(activity\?activity\.elevation_gain_m:null,\s*tmElevGain\(built\.elev\.eles\)\)\.text/);
});

test('r25 收藏路线页同样以存储列为先（回填列只有一个来源）', () => {
    const html = fs.readFileSync(path.resolve(__dirname, '../../running/saved-routes.html'), 'utf8');
    assert.match(html, /elevation_gain_m/);
});
