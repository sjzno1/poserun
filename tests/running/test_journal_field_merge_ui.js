'use strict';
// C.1 字段级并发合并（journal 前端）：字段级合并规则、自动重试仅一次、删除墓碑、
// 离线/未同步横幅文案、旗标关时前端不启用。纯函数经 vm 从 journal.html 内联脚本载入，
// 与 calibration/tests/test_gear_journal_ui.js 同一手法（无浏览器、无网络、离线可跑）。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const journalHtml = fs.readFileSync(path.resolve(__dirname, '../../running/journal.html'), 'utf8');
// C.2 起合并机制本体在公共引擎里（journal 内联只剩薄壳）；载入 journal 内联前先把引擎
// 跑进同一 vm 上下文——断言一字不改，journal 20 项行为契约原样验证「重构等价」。
const engineSrc = fs.readFileSync(path.resolve(__dirname, '../../static/field-merge.js'), 'utf8');

function inlineScript(html) {
    const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]);
    return scripts.at(-1);
}
function loadPure() {
    const mod = { exports: {} };
    const context = vm.createContext({ module: mod });
    vm.runInContext(engineSrc, context, { filename: 'field-merge.js' });
    vm.runInContext(inlineScript(journalHtml), context, { filename: 'journal-inline.js' });
    return mod.exports;
}
const { mergeJournalFields, submitWithFieldMerge, syncBannerText, mergeReportText,
        MERGE_FIELDS, MERGE_AUTO_RETRIES, loadStamp, maxStamp } = loadPure();
// vm 里创建的数组/对象来自另一个 realm，strict deepEqual 会因原型不同而失败 → 先降级为纯数据
const plain = (value) => JSON.parse(JSON.stringify(value === undefined ? null : value));

const T0 = '2026-11-18T06:00:00+00:00';
const T1 = '2026-11-18T07:00:00+00:00';
const T2 = '2026-11-18T08:00:00+00:00';
const T3 = '2026-11-18T09:00:00+00:00';

function base(over = {}) {
    return Object.assign({ fields: { entry_date: '2026-11-18', body: '载入正文', private_notes: '载入私密' },
                           revision: 0, stamp: T1 }, over);
}
function server(over = {}) {
    return Object.assign({ fields: { entry_date: '2026-11-18', body: '载入正文', private_notes: '载入私密' },
                           field_updated_at: { entry_date: T0, body: T0, private_notes: T0 },
                           revision: 0, deleted_at: null, stamp_source: 'field' }, over);
}

test('合并字段集合＝journal 的三个用户可编辑字段（不多不少）', () => {
    assert.deepEqual(plain(MERGE_FIELDS), ['entry_date', 'body', 'private_notes']);
    assert.equal(MERGE_AUTO_RETRIES, 1, '自动重试必须恰好一次');
});

test('只有本端改过：保留本端值，服务器未改字段不被回滚', () => {
    const merged = mergeJournalFields(base(), { fields: { entry_date: '2026-11-18', body: '本机改的正文', private_notes: '载入私密' }, editedAt: { body: T2 } }, server());
    assert.equal(merged.merged.body, '本机改的正文');
    assert.deepEqual(plain(merged.kept), ['body']);
    assert.deepEqual(plain(merged.took), []);
    assert.deepEqual(plain(merged.both), []);
    assert.equal(merged.serverDeleted, false);
    assert.equal(merged.base_revision, 0);
});

test('只有服务器改过（本端没碰该字段）：采用服务器值，本端改动仍在', () => {
    const s = server({ body: undefined, fields: { entry_date: '2026-11-18', body: '服务器改的正文', private_notes: '载入私密' },
                       field_updated_at: { entry_date: T0, body: T2, private_notes: T0 }, revision: 1 });
    const merged = mergeJournalFields(base(), { fields: { entry_date: '2026-11-18', body: '载入正文', private_notes: '本机改的私密' }, editedAt: { private_notes: T2 } }, s);
    assert.equal(merged.merged.body, '服务器改的正文', '本端未改的字段必须取服务器值');
    assert.equal(merged.merged.private_notes, '本机改的私密', '本端改过的字段不得丢');
    assert.deepEqual(plain(merged.took), ['body']);
    assert.deepEqual(plain(merged.kept), ['private_notes']);
    assert.equal(merged.base_revision, 1);
});

test('两端都改同一字段：较新编辑者胜；平手取服务器并计入 both', () => {
    const s = server({ fields: { entry_date: '2026-11-18', body: '服务器正文', private_notes: '载入私密' },
                       field_updated_at: { entry_date: T0, body: T2, private_notes: T0 }, revision: 1 });
    const localWins = mergeJournalFields(base(), { fields: { entry_date: '2026-11-18', body: '本机正文', private_notes: '载入私密' }, editedAt: { body: T3 } }, s);
    assert.equal(localWins.merged.body, '本机正文');
    assert.deepEqual(plain(localWins.both), ['body'], '两端都改必须明示，不静默判定');
    const tie = mergeJournalFields(base(), { fields: { entry_date: '2026-11-18', body: '本机正文', private_notes: '载入私密' }, editedAt: { body: T2 } }, s);
    assert.equal(tie.merged.body, '服务器正文', '同一时间戳不得静默覆盖已落库值');
    assert.deepEqual(plain(tie.both), ['body']);
});

test('服务器时间戳晚于基线但值未变（历史行近似时间戳）→ 不误判为别处已改', () => {
    const s = server({ field_updated_at: { entry_date: T3, body: T3, private_notes: T3 } });  // 三字段同一 row 级时间戳
    const merged = mergeJournalFields(base(), { fields: { entry_date: '2026-11-18', body: '本机正文', private_notes: '载入私密' }, editedAt: { body: T2 } }, s);
    assert.equal(merged.merged.body, '本机正文', '值没变就不算冲突字段，本机编辑不得被丢');
    assert.deepEqual(plain(merged.took), []);
});

test('删除保持删除：服务器有墓碑 → 不合并、不复活、交人工', () => {
    const s = server({ deleted_at: T2 });
    const merged = mergeJournalFields(base(), { fields: { entry_date: '2026-11-18', body: '本机正文', private_notes: null }, editedAt: { body: T3 } }, s);
    assert.equal(merged.serverDeleted, true);
    assert.equal(merged.merged, null);
});

test('自动重试恰好一次：首次 409 → 合并 → 重试成功（两次请求，第二次带新基线）', async () => {
    const calls = [];
    const responses = [
        { ok: false, status: 409, conflict: server({ fields: { entry_date: '2026-11-18', body: '服务器正文', private_notes: '载入私密' }, field_updated_at: { entry_date: T0, body: T2, private_notes: T0 }, revision: 1 }) },
        { ok: true, status: 200 },
    ];
    const send = (payload) => { calls.push(payload); return Promise.resolve(responses.shift()); };
    const result = await submitWithFieldMerge(send, base(), { fields: { entry_date: '2026-11-18', body: '本机正文', private_notes: '载入私密' }, editedAt: { body: T3 } });
    assert.equal(calls.length, 2, '必须只重试一次');
    assert.equal(result.ok, true);
    assert.equal(result.retried, 1);
    assert.deepEqual(Object.keys(calls[0]).sort(), ['base_revision', 'body', 'entry_date', 'private_notes']);
    assert.equal(calls[0].base_revision, 0, '首次携带载入时的 revision');
    assert.equal(calls[0].body, '本机正文');
    assert.equal(calls[1].base_revision, 1, '重试必须用 409 回传的服务器 revision');
    assert.equal(calls[1].body, '本机正文', '合并后仍保留本端较新编辑');
    assert.ok(result.merge, '成功响应必须带回合并结果，界面才能明示');
    assert.deepEqual(plain(result.merge.both), ['body']);
    assert.match(mergeReportText(result.merge), /两端都改过、采用较新编辑者：训练记录/);
});

test('重试仍冲突 → 停止自动重试并转人工（第三次请求绝不发出）', async () => {
    const calls = [];
    const conflict = server({ fields: { entry_date: '2026-11-18', body: '服务器正文', private_notes: '载入私密' }, field_updated_at: { entry_date: T0, body: T2, private_notes: T0 }, revision: 2 });
    const send = (payload) => { calls.push(payload); return Promise.resolve({ ok: false, status: 409, conflict }); };
    const result = await submitWithFieldMerge(send, base(), { fields: { entry_date: '2026-11-18', body: '本机正文', private_notes: '载入私密' }, editedAt: { body: T3 } });
    assert.equal(calls.length, 2, '恰好两次请求（原始 + 一次重试）');
    assert.equal(result.ok, false);
    assert.equal(result.needsHuman, 'conflict');
});

test('重试遇服务器已删除 → 立即停手，不再发第二次请求', async () => {
    const calls = [];
    const send = (payload) => { calls.push(payload); return Promise.resolve({ ok: false, status: 409, conflict: server({ deleted_at: T2 }) }); };
    const result = await submitWithFieldMerge(send, base(), { fields: { entry_date: '2026-11-18', body: '本机正文', private_notes: '载入私密' }, editedAt: { body: T3 } });
    assert.equal(calls.length, 1, '删除墓碑不得自动重试');
    assert.equal(result.needsHuman, 'deleted');
});

test('重试发的是合并后的值，不是原 local（否则会把服务器较新的字段覆盖回旧值）', async () => {
    // 回归 pin：曾有缺陷把原 local 直接重发，本端未改的字段会把别处刚写入的值顶回去
    const calls = [];
    const conflict = server({fields: {entry_date: '2026-11-18', body: '服务器正文', private_notes: '服务器私密'},
                             field_updated_at: {entry_date: T0, body: T2, private_notes: T2}, revision: 1});
    const send = (payload) => {
        calls.push(payload);
        return Promise.resolve(calls.length === 1 ? { ok: false, status: 409, conflict } : { ok: true, status: 200 });
    };
    const result = await submitWithFieldMerge(send, base(), {
        fields: { entry_date: '2026-11-18', body: '本机正文', private_notes: '载入私密' },
        editedAt: { body: T3 }});
    assert.equal(calls.length, 2);
    assert.equal(result.ok, true);
    assert.equal(calls[1].body, '本机正文', '本端较新的编辑要保住');
    assert.equal(calls[1].private_notes, '服务器私密', '本端没改过的字段必须用服务器较新值');
    assert.equal(calls[1].private_notes !== base().fields.private_notes, true);
    assert.equal(calls[1].base_revision, 1);
});

test('非 409 失败不触发合并（保留表单由调用方负责）', async () => {
    const calls = [];
    const send = (payload) => { calls.push(payload); return Promise.resolve({ ok: false, status: 400, data: { error: '日期须为 YYYY-MM-DD' } }); };
    const result = await submitWithFieldMerge(send, base(), { fields: { entry_date: '坏日期', body: 'x', private_notes: null }, editedAt: {} });
    assert.equal(calls.length, 1);
    assert.equal(result.merge, null);
    assert.equal(result.needsHuman, undefined);
});

test('无载入 revision 时不发 base_revision（等价旧客户端请求体）', async () => {
    const calls = [];
    const send = (payload) => { calls.push(payload); return Promise.resolve({ ok: true, status: 200 }); };
    await submitWithFieldMerge(send, { fields: {}, revision: null, stamp: '' }, { fields: { entry_date: '2026-11-18', body: 'x', private_notes: null }, editedAt: {} });
    assert.equal('base_revision' in calls[0], false);
});

test('离线/未同步文案：明示不丢弃本地编辑', () => {
    const offline = syncBannerText(false, false);
    assert.match(offline, /离线/);
    assert.match(offline, /不会静默丢弃/);
    assert.match(offline, /保留在表单/);
    const pending = syncBannerText(true, true);
    assert.match(pending, /未同步/);
    assert.match(pending, /保留在表单/);
    assert.equal(syncBannerText(true, false), '', '在线且已同步时不得出现横幅');
});

test('合并结果向用户明示：保留本机 / 采用服务器 / 两端都改', () => {
    assert.match(mergeReportText({ kept: ['body'], took: [], both: [], serverDeleted: false }), /保留本机编辑：训练记录/);
    assert.match(mergeReportText({ kept: [], took: ['private_notes'], both: [], serverDeleted: false }), /采用服务器较新版本：私密备注/);
    assert.match(mergeReportText({ kept: ['body'], took: [], both: ['body'], serverDeleted: false }), /两端都改过、采用较新编辑者：训练记录/);
    assert.equal(mergeReportText({ serverDeleted: true }), '');
    assert.equal(mergeReportText(null), '');
});

test('载入基线时间戳口径：updated_at 优先，其次 created_at，缺值空串（不臆造）', () => {
    assert.equal(loadStamp({ updated_at: T2, created_at: T1 }), T2);
    assert.equal(loadStamp({ created_at: T1 }), T1);
    assert.equal(loadStamp(null), '');
    assert.equal(maxStamp({ entry_date: T1, body: T3, private_notes: T2 }), T3);
    assert.equal(maxStamp(null), '');
});

// ---- 页面静态契约（旗标关时旧行为零变化的前端前提）----

test('页面仍自包含：无外链、无 @import（合并逻辑全部内联）', () => {
    assert.doesNotMatch(journalHtml, /https?:\/\//);
    assert.doesNotMatch(journalHtml, /@import/);
    assert.match(journalHtml, /<style>/);
});

test('同步横幅：默认 hidden、role=status、aria-live=polite（关态不占位、不改渲染）', () => {
    const banner = /<p[^>]*id="journalSyncBanner"[^>]*>/.exec(journalHtml)[0];
    assert.match(banner, /hidden/);
    assert.match(banner, /role="status"/);
    assert.match(banner, /aria-live="polite"/);
});

test('前端一律由 dashboard 旗标开关注入；关时不进合并分支、旧 submit/delete 路径原样保留', () => {
    assert.match(journalHtml, /if \(d\.journal_field_merge_enabled === true\) enableFieldMerge\(\);/);
    assert.match(journalHtml, /if \(editingId && mergeEnabled\) \{/);
    assert.match(journalHtml, /if \(!mergeEnabled\) \{\n\s*return api\('\/journal\/' \+ jid, \{ method: 'DELETE' \}\)/);
    // 关态旧路径：不带 base_revision 的 PATCH / 不带参数的 DELETE 仍然存在
    assert.match(journalHtml, /api\('\/journal\/' \+ editingId, \{ method: 'PATCH', body: JSON\.stringify\(payload\) \}\)/);
});

test('记住已加载 revision 并显示；编辑字段记录本端编辑时间（仅内存，不落 localStorage）', () => {
    assert.match(journalHtml, /editingRevision = j\.revision;/);
    assert.match(journalHtml, /已载入 ' \+ revisionLabel\(j\.revision\)/);
    assert.match(journalHtml, /localEditedAt\[pair\[1\]\] = new Date\(\)\.toISOString\(\)/);
    assert.equal(/localStorage\.setItem/.test(journalHtml), false,
        '草稿绝不落 localStorage：同一浏览器换账号会把上一账号的私密备注带进表单');
});

test('删除的 409 明示「删除保持删除」并刷新列表，不自动重试', () => {
    assert.match(journalHtml, /deleteEntry\(j\.id, j\.revision\)/);
    assert.match(journalHtml, /\?base_revision=' \+ encodeURIComponent\(revision\)/);
    assert.match(journalHtml, /删除保持删除/);
    assert.match(journalHtml, /需人工确认/);
});
