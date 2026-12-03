// C.2 gear 字段级并发合并（前端）：公共引擎 + gear.html 内联薄壳的纯函数回归 pin。
// 断言与 journal 版（test_journal_field_merge_ui.js）同口径：单实现源、恰好一次自动重试、
// 合并后载荷、墓碑不复活、较新编辑者胜、离线横幅文案。AGPL-3.0
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const gearHtml = fs.readFileSync(path.resolve(here, '../../running/gear.html'), 'utf8');
const engineSrc = fs.readFileSync(path.resolve(here, '../../static/field-merge.js'), 'utf8');

function inlineScript(html) {
    const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]);
    return scripts.at(-1);
}
function loadPure() {
    const mod = { exports: {} };
    const context = vm.createContext({ module: mod });
    vm.runInContext(engineSrc, context, { filename: 'field-merge.js' });
    vm.runInContext(inlineScript(gearHtml), context, { filename: 'gear-inline.js' });
    return mod.exports;
}
const base = {
    fields: { name: '日常鞋', brand_model: '牌A', started_on: '2026-01-01', notes: '原备注', max_distance_km: 600 },
    revision: 0, stamp: '2026-11-01T00:00:00+00:00',
};
function serverOverride(over, stamps, extra = {}) {
    const fields = Object.assign({}, base.fields, over);
    return Object.assign({ revision: 1, fields, stamp_source: 'field', deleted_at: null,
        field_updated_at: { name: fields === base.fields ? '' : '2026-11-05T00:00:00+00:00',
            brand_model: '2026-11-02T00:00:00+00:00', started_on: '2026-11-02T00:00:00+00:00',
            notes: '2026-11-02T00:00:00+00:00', max_distance_km: '2026-11-02T00:00:00+00:00', ...stamps } }, extra);
}

test('gear 合并机制单一实现源：引擎存在且页面只留薄壳', () => {
    assert.match(gearHtml, /<script src="\/field-merge\.js"><\/script>/);
    const engine = vm.runInNewContext(engineSrc + '\n;module.exports;', { module: { exports: {} } });
    for (const fn of ['mergeFields', 'submitWithMerge', 'maxStamp', 'loadStamp', 'syncBannerText', 'mergeReportText']) {
        assert.equal(typeof engine[fn], 'function', fn + ' 必须是引擎导出');
    }
    const pure = loadPure();
    assert.deepEqual([...pure.GEAR_MERGE_FIELDS], ['name', 'brand_model', 'started_on', 'notes', 'max_distance_km']);
    // gear 内联不得复制粘贴合并本体（薄壳只允许调用引擎）
    assert.doesNotMatch(inlineScript(gearHtml), /serverStamps\[field\] > baseStamp/);
});

test('loadStamp/maxStamp 对 gear 行退化口径：无 updated_at 用 created_at', () => {
    const pure = loadPure();
    assert.equal(pure.loadStamp({ created_at: '2026-11-01T00:00:00+00:00' }), '2026-11-01T00:00:00+00:00');
    assert.equal(pure.maxStamp({ name: '2026-11-05T00:00:00+00:00', notes: '2026-11-03T00:00:00+00:00' }),
        '2026-11-05T00:00:00+00:00');
    assert.equal(pure.maxStamp({}), '');
});

test('未在本端改的字段：取服务器较新版本', () => {
    const pure = loadPure();
    const server = serverOverride({ name: '服务器改名' }, { name: '2026-11-05T00:00:00+00:00' });
    const local = { fields: { ...base.fields }, editedAt: {} };   // 本端没动
    const merge = pure.mergeGearFields(base, local, server);
    assert.equal(merge.serverDeleted, false);
    assert.equal(merge.merged.name, '服务器改名');
    assert.deepEqual([...merge.took], ['name']);
    assert.deepEqual([...merge.kept], []);
});

test('仅本端改 notes：服务器其他字段各取新值，本端 notes 保留（各改各的都不丢）', () => {
    const pure = loadPure();
    const server = serverOverride({ name: '服务器改名' }, { name: '2026-11-05T00:00:00+00:00' });
    const local = { fields: { ...base.fields, notes: '本机新备注' },
                    editedAt: { notes: '2026-11-06T00:00:00+00:00' } };
    const merge = pure.mergeGearFields(base, local, server);
    assert.equal(merge.merged.notes, '本机新备注');
    assert.equal(merge.merged.name, '服务器改名');
    assert.deepEqual([...merge.kept], ['notes']);
    assert.deepEqual([...merge.took], ['name']);
});

test('两端都改同一字段（阈值）：本端较新 → 本端胜且计入 both', () => {
    const pure = loadPure();
    const server = serverOverride({ max_distance_km: 700 }, { max_distance_km: '2026-11-05T00:00:00+00:00' });
    const local = { fields: { ...base.fields, max_distance_km: 800 },
                    editedAt: { max_distance_km: '2026-11-06T00:00:00+00:00' } };
    const merge = pure.mergeGearFields(base, local, server);
    assert.equal(merge.merged.max_distance_km, 800);
    assert.deepEqual([...merge.both], ['max_distance_km']);
    assert.match(pure.mergeReportText(merge), /两端都改过、采用较新编辑者：里程阈值/);
});

test('两端都改同一字段（名称）：服务器较新 → 服务器胜且计入 both', () => {
    const pure = loadPure();
    const server = serverOverride({ name: '服务器名' }, { name: '2026-11-07T00:00:00+00:00' });
    const local = { fields: { ...base.fields, name: '本端名' },
                    editedAt: { name: '2026-11-06T00:00:00+00:00' } };
    const merge = pure.mergeGearFields(base, local, server);
    assert.equal(merge.merged.name, '服务器名');
    assert.deepEqual([...merge.both], ['name']);
});

test('时间戳平手：取服务器（不静默覆盖已落库值）', () => {
    const pure = loadPure();
    const server = serverOverride({ name: '服务器名' }, { name: '2026-11-06T00:00:00+00:00' });
    const local = { fields: { ...base.fields, name: '本端名' },
                    editedAt: { name: '2026-11-06T00:00:00+00:00' } };
    const merge = pure.mergeGearFields(base, local, server);
    assert.equal(merge.merged.name, '服务器名');
    assert.deepEqual([...merge.both], ['name']);
});

test('服务器墓碑（已退役）：绝不自动合并/复活，serverDeleted 交人工', () => {
    const pure = loadPure();
    const server = { revision: 2, fields: base.fields, field_updated_at: {},
                     deleted_at: '2026-11-05T00:00:00+00:00' };
    const merge = pure.mergeGearFields(base, { fields: { ...base.fields, name: '想复活' }, editedAt: {} }, server);
    assert.equal(merge.serverDeleted, true);
    assert.equal(merge.merged, null);
});

test('自动重试恰好 1 次；重试载荷＝合并后值＋服务器 revision（r18 缺陷回归 pin）', async () => {
    const pure = loadPure();
    const server = serverOverride({ name: '服务器改名' }, { name: '2026-11-05T00:00:00+00:00' });
    const conflict = { status: 409, conflict: server };
    const ok = { ok: true, status: 200 };
    const payloads = [];
    const send2 = (body) => { payloads.push(body); return Promise.resolve(payloads.length === 1 ? conflict : ok); };
    const local = { fields: { ...base.fields, notes: '本机新备注' },
                    editedAt: { notes: '2026-11-06T00:00:00+00:00' } };
    const result = await pure.submitWithGearMerge(send2, base, local, pure.GEAR_AUTO_RETRIES);
    assert.equal(result.ok, true);
    assert.equal(result.retried, 1);
    assert.equal(payloads.length, 2);
    assert.equal(payloads[0].base_revision, 0);
    // 第二次请求：合并后载荷（notes 保留本端 + name 采用服务器），基线换成服务器 revision
    assert.equal(payloads[1].notes, '本机新备注');
    assert.equal(payloads[1].name, '服务器改名');
    assert.equal(payloads[1].base_revision, 1);
    assert.equal(result.merge.kept.includes('notes'), true);
});

test('重试后再冲突：needsHuman=conflict，自动重试不超 1 次', async () => {
    const pure = loadPure();
    const server = serverOverride({ name: '服务器改名' }, { name: '2026-11-05T00:00:00+00:00' });
    let n = 0;
    const payloads = [];
    const send = (body) => { payloads.push(body); n++; return Promise.resolve({ status: 409, conflict: server }); };
    const local = { fields: { ...base.fields, notes: '本机新备注' },
                    editedAt: { notes: '2026-11-06T00:00:00+00:00' } };
    const result = await pure.submitWithGearMerge(send, base, local, pure.GEAR_AUTO_RETRIES);
    assert.equal(result.needsHuman, 'conflict');
    assert.equal(n, 2);                     // 首发 + 恰好一次重试
    assert.equal(result.merge.serverDeleted, false);
});

test('墓碑冲突：一次请求即停，needsHuman=deleted，不重试', async () => {
    const pure = loadPure();
    let n = 0;
    const send = () => { n++; return Promise.resolve({ status: 409, conflict: {
        revision: 2, fields: base.fields, field_updated_at: {}, deleted_at: '2026-11-05T00:00:00+00:00' } }); };
    const result = await pure.submitWithGearMerge(send, base, { fields: { ...base.fields }, editedAt: {} });
    assert.equal(result.needsHuman, 'deleted');
    assert.equal(n, 1);
});

test('非 409 失败不进入合并流程（如 404/400/500）', async () => {
    const pure = loadPure();
    for (const status of [400, 404, 500]) {
        let n = 0;
        const send = () => { n++; return Promise.resolve({ status }); };
        const result = await pure.submitWithGearMerge(send, base, { fields: { ...base.fields }, editedAt: {} });
        assert.equal(n, 1);
        assert.equal(result.merge, null);
        assert.equal(result.needsHuman, undefined);
    }
});

test('离线/未同步横幅文案（引擎共用，gear 页复用同一字符串）', () => {
    const pure = loadPure();
    assert.equal(pure.syncBannerText(true, false), '');
    assert.match(pure.syncBannerText(false, false), /离线：本地编辑保留在表单中，不会静默丢弃/);
    assert.match(pure.syncBannerText(true, true), /未同步：上一次保存未落库/);
    assert.match(pure.syncBannerText(false, true), /离线：/);   // 离线优先
});

test('gear 页接线 pin：raw fetch 409、退役带基线、banner 元素与旗标广告键', () => {
    assert.match(gearHtml, /id="gearSyncBanner"/);
    assert.match(gearHtml, /function gearRaw\(path, options\)/);
    assert.match(gearHtml, /status: resp\.status,[\s\S]*?conflict: resp\.status === 409 \? data\.conflict : null/);
    assert.match(gearHtml, /gearMergeEnabled \? \{ base_revision: revision \}|base_revision: revision/);
    assert.match(gearHtml, /d\.gear_field_merge_enabled === true/);
    assert.match(gearHtml, /saveGearWithFieldMerge\(readFullFormFields\(\)\)/);
    // journal 页同引擎（同一片重构的两侧都在）
    const journalHtml = fs.readFileSync(path.resolve(here, '../../running/journal.html'), 'utf8');
    assert.match(journalHtml, /<script src="\/field-merge\.js"><\/script>/);
});

test('自包含：引擎与 gear 页零外部 URL（既有 gear.html 零 http 外链契约延伸到引擎）', () => {
    assert.doesNotMatch(engineSrc, /https?:\/\//);
    assert.doesNotMatch(gearHtml, /https?:\/\//);
    assert.doesNotMatch(engineSrc, /localStorage|sessionStorage|indexedDB|document\./);
});

test('引擎 AUTO_RETRIES=1 且 gear 壳同口径', () => {
    const pure = loadPure();
    assert.equal(pure.GEAR_AUTO_RETRIES, 1);
    const engine = vm.runInNewContext(engineSrc + '; module.exports', { module: { exports: {} } });
    assert.equal(engine.AUTO_RETRIES, 1);
});
