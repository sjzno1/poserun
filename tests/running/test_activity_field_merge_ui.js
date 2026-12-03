// C.3 activities 字段级并发合并（前端）：公共引擎 + manual-entry.html 内联薄壳/单位适配层的纯函数回归 pin。
// 断言与 journal（r18）、gear（r20）版同口径：单实现源、恰好一次自动重试、合并后载荷、
// 墓碑不复活、较新编辑者胜、离线横幅文案；另加活动表专属的 km/分钟 ↔ m/秒 适配层与
// imported_at 载入时点退化口径。AGPL-3.0
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const manualHtml = fs.readFileSync(path.resolve(here, '../../running/manual-entry.html'), 'utf8');
const engineSrc = fs.readFileSync(path.resolve(here, '../../static/field-merge.js'), 'utf8');

function inlineScript(html) {
    const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]);
    return scripts.at(-1);
}
function loadPure() {
    const mod = { exports: {} };
    const context = vm.createContext({ module: mod });
    vm.runInContext(engineSrc, context, { filename: 'field-merge.js' });
    vm.runInContext(inlineScript(manualHtml), context, { filename: 'manual-entry-inline.js' });
    return mod.exports;
}
const base = {
    fields: { start_time: '2026-11-09T23:30:00+00:00', distance_m: 8300, duration_s: 2460,
              avg_hr: 152, notes: '原备注' },
    revision: 0, stamp: '2026-11-01T00:00:00+00:00',   // 载入基线时点早于所有服务器字段时间戳
};
function serverOverride(over, stamps, extra = {}) {
    const fields = Object.assign({}, base.fields, over);
    return Object.assign({ revision: 1, fields, stamp_source: 'field', deleted_at: null,
        field_updated_at: { start_time: '2026-11-02T00:00:00+00:00', distance_m: '2026-11-02T00:00:00+00:00',
            duration_s: '2026-11-02T00:00:00+00:00', avg_hr: '2026-11-02T00:00:00+00:00',
            notes: '2026-11-02T00:00:00+00:00', ...stamps } }, extra);
}

test('activities 合并机制单一实现源：引擎存在且页面只留薄壳＋单位适配层', () => {
    assert.match(manualHtml, /<script src="\/field-merge\.js"><\/script>/);
    const engine = vm.runInNewContext(engineSrc + '\n;module.exports;', { module: { exports: {} } });
    for (const fn of ['mergeFields', 'submitWithMerge', 'maxStamp', 'loadStamp', 'syncBannerText', 'mergeReportText']) {
        assert.equal(typeof engine[fn], 'function', fn + ' 必须是引擎导出');
    }
    const pure = loadPure();
    assert.deepEqual([...pure.ACTIVITY_MERGE_FIELDS],
        ['start_time', 'distance_m', 'duration_s', 'avg_hr', 'notes']);
    // 活动页内联不得复制粘贴合并本体（薄壳只允许调用引擎）
    assert.doesNotMatch(inlineScript(manualHtml), /serverStamps\[field\] > baseStamp/);
    // 合并字段用服务器字段名与存储单位，绝不用 API 单位键
    assert.doesNotMatch(inlineScript(manualHtml), /mergeFields\([^)]*distance_km/);
});

test('loadStamp 对 activities 行退化口径：updated_at→created_at→imported_at，journal/gear 取值不变', () => {
    const pure = loadPure();
    assert.equal(pure.loadStamp({ imported_at: '2026-11-10T00:00:00+00:00' }), '2026-11-10T00:00:00+00:00');
    assert.equal(pure.loadStamp({ created_at: '2026-11-01T00:00:00+00:00', imported_at: '2026-11-10T00:00:00+00:00' }),
        '2026-11-01T00:00:00+00:00');
    assert.equal(pure.loadStamp({ updated_at: '2026-11-03T00:00:00+00:00', created_at: '2026-11-01T00:00:00+00:00' }),
        '2026-11-03T00:00:00+00:00');
    assert.equal(pure.loadStamp({}), '');
    assert.equal(pure.maxStamp({ distance_m: '2026-11-05T00:00:00+00:00', notes: '2026-11-03T00:00:00+00:00' }),
        '2026-11-05T00:00:00+00:00');
    assert.equal(pure.maxStamp({}), '');
});

test('单位适配层：字段快照取存储单位，发送体换回 API 单位（km/分钟）', () => {
    const pure = loadPure();
    const snap = pure.activityFieldSnapshot({ ...base.fields, revision: 3, imported_at: 'x',
                                              field_stamps_json: '内部列' });
    assert.deepEqual(Object.keys(snap).sort(), [...pure.ACTIVITY_MERGE_FIELDS].sort());
    assert.equal(snap.distance_m, 8300);
    assert.equal(snap.notes, '原备注');
    assert.equal('field_stamps_json' in snap, false);      // 内部列绝不进合并快照
    const body = pure.activityApiBody({ ...base.fields, base_revision: 2 });
    assert.equal(body.distance_km, 8.3);
    assert.equal(body.duration_min, 41);
    assert.equal(body.base_revision, 2);
    assert.equal('distance_m' in body, false);             // 服务器字段名不外泄到请求体
    assert.equal('duration_s' in body, false);
    const cleared = pure.activityApiBody({ start_time: base.fields.start_time, distance_m: null,
                                           duration_s: null, avg_hr: null, notes: null });
    assert.deepEqual([cleared.distance_km, cleared.duration_min, cleared.avg_hr, cleared.notes],
        [null, null, null, null]);
    assert.equal('base_revision' in cleared, false);       // 无基线就不带该键（旧客户端形态）
});

test('浮点噪声归一：km×1000 与服务器存值差 1e-12 不算本端改过', () => {
    const pure = loadPure();
    assert.equal(pure.normNum(8300.000000000002), 8300);
    assert.equal(pure.normNum(2460.0000000000005), 2460);
    assert.equal(pure.normNum(null), null);
    assert.equal(pure.normNum('晨跑'), '晨跑');
    // 真实链路上表单读出的值同样过 normNum（readFullActivityFields），两侧同口径才叫「没改过」
    const noisy = { ...base.fields, distance_m: pure.normNum(8300.000000000002) };
    assert.equal(noisy.distance_m, 8300);
    const merge = pure.mergeActivityFields(base, { fields: noisy, editedAt: {} },
        serverOverride({ notes: '服务器备注' }, { notes: '2026-11-05T00:00:00+00:00' }));
    assert.deepEqual([...merge.kept], [], '噪声不该被认定为本端编辑');
    assert.equal(merge.merged.notes, '服务器备注');
    assert.equal(merge.merged.distance_m, 8300);
});

test('未在本端改的字段：取服务器较新版本', () => {
    const pure = loadPure();
    const server = serverOverride({ notes: '服务器备注' }, { notes: '2026-11-05T00:00:00+00:00' });
    const merge = pure.mergeActivityFields(base, { fields: { ...base.fields }, editedAt: {} }, server);
    assert.equal(merge.serverDeleted, false);
    assert.equal(merge.merged.notes, '服务器备注');
    assert.deepEqual([...merge.took], ['notes']);
    assert.deepEqual([...merge.kept], []);
});

test('仅本端改 distance_m：服务器其他字段各取新值，本端距离保留（各改各的都不丢）', () => {
    const pure = loadPure();
    const server = serverOverride({ notes: '服务器备注' }, { notes: '2026-11-05T00:00:00+00:00' });
    const local = { fields: { ...base.fields, distance_m: 12000 },
                    editedAt: { distance_m: '2026-11-06T00:00:00+00:00' } };
    const merge = pure.mergeActivityFields(base, local, server);
    assert.equal(merge.merged.distance_m, 12000);
    assert.equal(merge.merged.notes, '服务器备注');
    assert.deepEqual([...merge.kept], ['distance_m']);
    assert.deepEqual([...merge.took], ['notes']);
    assert.match(pure.mergeReportText(merge), /距离/);
});

test('两端都改同一字段（距离）：本端较新 → 本端胜且计入 both', () => {
    const pure = loadPure();
    const server = serverOverride({ distance_m: 7000 }, { distance_m: '2026-11-05T00:00:00+00:00' });
    const local = { fields: { ...base.fields, distance_m: 8800 },
                    editedAt: { distance_m: '2026-11-06T00:00:00+00:00' } };
    const merge = pure.mergeActivityFields(base, local, server);
    assert.equal(merge.merged.distance_m, 8800);
    assert.deepEqual([...merge.both], ['distance_m']);
    assert.match(pure.mergeReportText(merge), /两端都改过、采用较新编辑者：距离/);
});

test('两端都改同一字段（备注）：服务器较新 → 服务器胜且计入 both', () => {
    const pure = loadPure();
    const server = serverOverride({ notes: '服务器备注' }, { notes: '2026-11-07T00:00:00+00:00' });
    const local = { fields: { ...base.fields, notes: '本端备注' },
                    editedAt: { notes: '2026-11-06T00:00:00+00:00' } };
    const merge = pure.mergeActivityFields(base, local, server);
    assert.equal(merge.merged.notes, '服务器备注');
    assert.deepEqual([...merge.both], ['notes']);
});

test('时间戳平手：取服务器（不静默覆盖已落库值）', () => {
    const pure = loadPure();
    const server = serverOverride({ notes: '服务器备注' }, { notes: '2026-11-06T00:00:00+00:00' });
    const local = { fields: { ...base.fields, notes: '本端备注' },
                    editedAt: { notes: '2026-11-06T00:00:00+00:00' } };
    const merge = pure.mergeActivityFields(base, local, server);
    assert.equal(merge.merged.notes, '服务器备注');
    assert.deepEqual([...merge.both], ['notes']);
});

test('服务器墓碑（已删除）：绝不自动合并/复活，serverDeleted 交人工', () => {
    const pure = loadPure();
    const server = { revision: 2, fields: base.fields, field_updated_at: {},
                     deleted_at: '2026-11-05T00:00:00+00:00' };
    const merge = pure.mergeActivityFields(base, { fields: { ...base.fields, notes: '想复活' }, editedAt: {} }, server);
    assert.equal(merge.serverDeleted, true);
    assert.equal(merge.merged, null);
});

test('自动重试恰好 1 次；重试载荷＝合并后值＋服务器 revision（r18 缺陷回归 pin）', async () => {
    const pure = loadPure();
    const server = serverOverride({ notes: '服务器备注' }, { notes: '2026-11-05T00:00:00+00:00' });
    const conflict = { status: 409, conflict: server };
    const ok = { ok: true, status: 200, data: { revision: 2 } };
    const payloads = [];
    const send = (body) => { payloads.push(body); return Promise.resolve(payloads.length === 1 ? conflict : ok); };
    const local = { fields: { ...base.fields, distance_m: 12000 },
                    editedAt: { distance_m: '2026-11-06T00:00:00+00:00' } };
    const result = await pure.submitWithActivityMerge(send, base, local, pure.ACTIVITY_AUTO_RETRIES);
    assert.equal(result.ok, true);
    assert.equal(result.retried, 1);
    assert.equal(payloads.length, 2);
    assert.equal(payloads[0].base_revision, 0);
    assert.equal(payloads[1].distance_m, 12000);       // 本端距离保留
    assert.equal(payloads[1].notes, '服务器备注');      // 别处备注采纳
    assert.equal(payloads[1].base_revision, 1);        // 基线换成服务器版本
    assert.equal(result.merge.kept.includes('distance_m'), true);
});

test('重试后再冲突：needsHuman=conflict，自动重试不超 1 次', async () => {
    const pure = loadPure();
    const server = serverOverride({ notes: '服务器备注' }, { notes: '2026-11-05T00:00:00+00:00' });
    let n = 0;
    const send = () => { n++; return Promise.resolve({ status: 409, conflict: server }); };
    const local = { fields: { ...base.fields, distance_m: 12000 },
                    editedAt: { distance_m: '2026-11-06T00:00:00+00:00' } };
    const result = await pure.submitWithActivityMerge(send, base, local, pure.ACTIVITY_AUTO_RETRIES);
    assert.equal(result.needsHuman, 'conflict');
    assert.equal(n, 2);
    assert.equal(result.merge.serverDeleted, false);
});

test('墓碑冲突：一次请求即停，needsHuman=deleted，不重试', async () => {
    const pure = loadPure();
    let n = 0;
    const send = () => { n++; return Promise.resolve({ status: 409, conflict: {
        revision: 2, fields: base.fields, field_updated_at: {}, deleted_at: '2026-11-05T00:00:00+00:00' } }); };
    const result = await pure.submitWithActivityMerge(send, base, { fields: { ...base.fields }, editedAt: {} });
    assert.equal(result.needsHuman, 'deleted');
    assert.equal(n, 1);
});

test('非 409 失败不进入合并流程（如 400/403/404/500）', async () => {
    const pure = loadPure();
    for (const status of [400, 403, 404, 500]) {
        let n = 0;
        const send = () => { n++; return Promise.resolve({ status }); };
        const result = await pure.submitWithActivityMerge(send, base, { fields: { ...base.fields }, editedAt: {} });
        assert.equal(n, 1);
        assert.equal(result.merge, null);
        assert.equal(result.needsHuman, undefined);
    }
});

test('离线/未同步横幅文案（引擎共用，活动页复用同一字符串）', () => {
    const pure = loadPure();
    assert.equal(pure.syncBannerText(true, false), '');
    assert.match(pure.syncBannerText(false, false), /离线：本地编辑保留在表单中，不会静默丢弃/);
    assert.match(pure.syncBannerText(true, true), /未同步：上一次保存未落库/);
    assert.match(pure.syncBannerText(false, true), /离线：/);   // 离线优先
});

test('活动页接线 pin：raw fetch 409、删除带基线、banner 元素与旗标广告键', () => {
    assert.match(manualHtml, /id="manualSyncBanner"/);
    assert.match(manualHtml, /function activityRaw\(aid, options\)/);
    assert.match(manualHtml, /status: resp\.status,[\s\S]*?conflict: resp\.status === 409 \? data\.conflict : null/);
    assert.match(manualHtml, /'\?base_revision=' \+ encodeURIComponent\(revision\)/);
    assert.match(manualHtml, /d\.activity_field_merge_enabled === true/);
    assert.match(manualHtml, /var fields = readFullActivityFields\(\);/);
    assert.match(manualHtml, /saveActivityWithFieldMerge\(fields\)/);
    assert.match(manualHtml, /if \(editingId && manualMergeEnabled\)/);   // 新建仍走无锁旧路径
    // 未触碰的开始时间沿用载入字面值（避免同一时刻的不同偏移写法被误判为本端编辑）
    assert.match(manualHtml, /if \(start && !localEditedAt\.start_time && editingBase && editingBase\.fields\.start_time\)/);
    assert.match(manualHtml, /editingBase = \{fields: activityFieldSnapshot\(a\), revision: a\.revision, stamp: loadStamp\(a\)\}/);
    // journal/gear 页同引擎（三片两侧的单一实现源都在）
    for (const page of ['journal.html', 'gear.html']) {
        assert.match(fs.readFileSync(path.resolve(here, '../../running', page), 'utf8'),
            /<script src="\/field-merge\.js"><\/script>/, page);
    }
});

test('自包含：引擎与活动页零外部 URL（既有零 http 外链契约延伸到引擎）', () => {
    assert.doesNotMatch(engineSrc, /https?:\/\//);
    assert.doesNotMatch(manualHtml, /https?:\/\//);
    assert.doesNotMatch(engineSrc, /localStorage|sessionStorage|indexedDB|document\./);
});

test('引擎 AUTO_RETRIES=1 且活动壳同口径', () => {
    const pure = loadPure();
    assert.equal(pure.ACTIVITY_AUTO_RETRIES, 1);
    const engine = vm.runInNewContext(engineSrc + '; module.exports', { module: { exports: {} } });
    assert.equal(engine.AUTO_RETRIES, 1);
});
