'use strict';
// P3 切片⑧ 佳明取消演示模式：garmin 页无演示 option、key 输入默认启用、live 为唯一/默认模式；
// rmGarmin 固定 mode='live'＋key，无 demo 分支；安全文案保留；数据仍 textContent 插入。
// 后端 demo 路径保留仅供测试 harness（见 tests/running/test_garmin.py），不在 UI 提供。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const html = fs.readFileSync(path.resolve(__dirname, '../../static/garmin.html'), 'utf8');
const js = fs.readFileSync(path.resolve(__dirname, '../../static/running.js'), 'utf8');
const rmGarminSrc = js.slice(js.indexOf('async function rmGarmin()'), js.indexOf('async function rmReady()'));

test('garmin 页无演示模式：无 demo option、无模式 select、无演示引导文案', () => {
    assert.doesNotMatch(html, /value="demo"/);
    assert.doesNotMatch(html, /id="garminMode"/);
    assert.doesNotMatch(html, /演示（无凭证/);
    assert.doesNotMatch(html, /演示模式请勿输入/);
    assert.doesNotMatch(html, /演示活动会显式标为/);
});

test('key 输入框默认启用：无 disabled，placeholder 为真实 key 提示而非演示警告', () => {
    const m = html.match(/<input[^>]*id="garminKey"[^>]*>/);
    assert.ok(m, 'garminKey 输入框存在');
    assert.doesNotMatch(m[0], /\bdisabled\b/);
    assert.match(m[0], /type="password"/);
    assert.match(m[0], /placeholder="[^"]*Personal API key[^"]*"/);
    assert.doesNotMatch(m[0], /演示/);
});

test('真实 key 为唯一连接模式（静态文案），有效期与表单保留', () => {
    assert.match(html, /真实 key（需服务端显式启用）/);
    assert.match(html, /id="garminExpiry"/);
    assert.match(html, /id="garminForm"/);
    assert.match(html, /测试并连接/);
    assert.match(html, /由你声明，未核验/);
});

test('安全与证据文案保留：待实测/个人非商业只读/Fernet/keyring 降级/600/整机失陷', () => {
    assert.match(html, /端点待真实 key 实测/);
    assert.match(html, /Personal API 限个人非商业使用/);
    assert.match(html, /不存佳明账号或密码/);
    assert.match(html, /仅发送至佳明 token 端点/);
    assert.match(html, /Fernet 加密保存/);
    assert.match(html, /OS keyring/);
    assert.match(html, /600 权限本机主密钥文件/);
    assert.match(html, /此降级不能抵御整机失陷/);
    assert.match(html, /真实历史回填请使用 FIT 导入/);
});

test('同源共享资源与页面标记保留（离线壳契约兼容）', () => {
    assert.match(html, /href="\/vendor\/bootstrap-5\.3\.0\/bootstrap.min.css"/);
    assert.match(html, /src="\/vendor\/bootstrap-5\.3\.0\/bootstrap.bundle.min.js"/);
    assert.match(html, /font-awesome\/4\.7\.0/);
    assert.match(html, /src="\/icons.js"/);
    assert.match(html, /src="\/common.js"/);
    assert.match(html, /src="\/running.js"/);
    assert.match(html, /window\.PAGE='garmin'/);
});

test('rmGarmin 固定 live payload：无 garminMode 引用、无 mode.onchange demo 禁用分支', () => {
    assert.doesNotMatch(rmGarminSrc, /garminMode/);
    assert.doesNotMatch(rmGarminSrc, /mode\.onchange/);
    assert.doesNotMatch(rmGarminSrc, /mode\.value/);
    assert.doesNotMatch(rmGarminSrc, /'demo'|"demo"/);
    assert.match(rmGarminSrc, /mode:'live'/);
    assert.match(rmGarminSrc, /key:key\.value/);
});

test('rmGarmin 区域无 innerHTML（textContent 插入）；rmSource 保留 demo 溯源标签（历史数据诚实标注）', () => {
    assert.doesNotMatch(rmGarminSrc, /innerHTML/);
    assert.match(rmGarminSrc, /rmText\(/);
    assert.match(js, /demo:'演示数据 · 非实测'/);
});

// ---- vm 功能 harness：真实 running.js 源码 + DOM/网络双替，验证提交行为 ----
function harness(connectResponse, autoSync, extra) {
    const els = new Map();
    const el = (id, extra) => { const e = Object.assign({ textContent: '', value: '', disabled: false, hidden: false, checked: false }, extra); els.set(id, e); return e; };
    el('garminKey'); el('garminExpiry'); el('garminState'); el('garminSyncState'); el('runningStatus');
    el('garminAutoSync'); el('garminAutoLegacy'); el('garminAutoEnabled'); el('garminAutoInterval'); el('garminAutoState');
    const autoSave = el('garminAutoSave');
    const form = el('garminForm'), sync = el('garminSync'), disconnect = el('garminDisconnect');
    const button = { disabled: false };
    const calls = [];
    let connection = Object.assign({ status: 'disconnected', notice: '端点待真实 key 实测' }, extra);
    const apiFetch = async (url, opts) => {
        calls.push({ url, opts });
        if (url === '/api/running/garmin/connect') {
            if (connectResponse.ok) connection = Object.assign({ status: 'active', mode: 'live', expiry: JSON.parse(opts.body).expiry, notice: '端点待真实 key 实测' }, extra);
            return { ok: connectResponse.ok, json: async () => connectResponse.body };
        }
        if (url === '/api/running/garmin') {
            if (autoSync && connection.status === 'active') connection = Object.assign({}, connection, { auto_sync: autoSync });
            return { ok: true, json: async () => connection };
        }
        if (url === '/api/running/garmin/auto-sync') {
            if (!autoSync) return { ok: false, json: async () => ({ error: '自动同步未开启' }) };
            const body = JSON.parse(opts.body);
            autoSync = Object.assign({}, autoSync, body);
            return { ok: true, json: async () => ({ success: true, auto_sync: autoSync }) };
        }
        throw Error('unexpected ' + url);
    };
    const context = vm.createContext({
        window: { addEventListener() {} },
        document: { getElementById: id => els.get(id) || null, querySelector: () => null },
        localStorage: { getItem: k => (k === 'poserun_token' ? 'SYNTHETIC-TOKEN' : null), setItem() {} },
        location: { hash: '' },
        apiFetch, authToken: 'SYNTHETIC-TOKEN', authUser: { id: 1 }, console,
    });
    vm.runInContext(fs.readFileSync(path.resolve(__dirname,'../../static/common.js'),'utf8').match(/function rmLocalTime[^]*?\n}/)[0], context);
    vm.runInContext(js, context, { filename: 'static/running.js' });
    return { context, els, form, sync, disconnect, button, autoSave, calls };
}
const submit = h => h.form.onsubmit({ preventDefault() {}, target: { querySelector: () => h.button } });

test('vm：提交固定发送 mode=live＋key＋expiry（默认+30天），成功后清空 key、按钮恢复、状态文本渲染', async () => {
    const h = harness({ ok: true, body: { success: true, mode: 'live', notice: '端点待真实 key 实测' } });
    await h.context.rmGarmin();
    assert.equal(h.els.get('garminSync').disabled, true);            // disconnected → 同步禁用
    assert.match(h.els.get('garminState').textContent, /disconnected/);
    h.els.get('garminKey').value = 'SYNTHETIC-KEY-NOT-A-CREDENTIAL';
    await submit(h);
    const connect = h.calls.find(c => c.url === '/api/running/garmin/connect');
    assert.ok(connect, '发出 connect 请求');
    const payload = JSON.parse(connect.opts.body);
    assert.equal(payload.mode, 'live');
    assert.equal(payload.key, 'SYNTHETIC-KEY-NOT-A-CREDENTIAL');
    assert.match(payload.expiry, /^\d{4}-\d{2}-\d{2}$/);
    const expected = new Date(); expected.setDate(expected.getDate() + 30);
    assert.equal(payload.expiry, expected.toISOString().slice(0, 10));
    assert.equal(h.calls.filter(c => c.url === '/api/running/garmin/connect').length, 1); // 无 demo 回退请求
    assert.equal(h.els.get('garminKey').value, '');                  // 提交后清空输入
    assert.equal(h.button.disabled, false);
    assert.match(h.els.get('runningStatus').textContent, /已连接 · live/);
    assert.match(h.els.get('garminState').textContent, /active · live/);
});

test('vm：门控 409 错误以文本显示、key 仍清空、按钮恢复，不降级到 demo', async () => {
    const h = harness({ ok: false, body: { error: '真实连接默认关闭；端点待真实 key 实测' } });
    await h.context.rmGarmin();
    h.els.get('garminKey').value = 'SYNTHETIC-KEY-NOT-A-CREDENTIAL';
    await submit(h);
    assert.equal(h.els.get('runningStatus').textContent, '真实连接默认关闭；端点待真实 key 实测');
    assert.equal(h.els.get('garminKey').value, '');
    assert.equal(h.button.disabled, false);
    assert.equal(h.calls.filter(c => c.url === '/api/running/garmin/connect').length, 1);
    assert.ok(!h.calls.some(c => /demo/.test(c.url)));
});

// ---- P3 后台自动同步 UI：旗标关＝面板隐藏零变化；旗标开＋已连接＝面板显示＋PUT 设置 ----
test('自动同步面板静态契约：默认 hidden、aria 完整、间隔枚举 1/3/6/12/24、旧文案带 id 可隐藏', () => {
    const m = html.match(/<section[^>]*id="garminAutoSync"[^>]*>/);
    assert.ok(m, 'garminAutoSync 面板存在');
    assert.match(m[0], /\bhidden\b/);
    assert.match(m[0], /aria-labelledby="garminAutoSyncTitle"/);
    assert.match(html, /<input type="checkbox" id="garminAutoEnabled">/);
    assert.match(html, /<select id="garminAutoInterval">/);
    const opts = [...html.match(/<select id="garminAutoInterval">[\s\S]*?<\/select>/)[0].matchAll(/<option value="(\d+)">/g)].map(x => x[1]);
    assert.deepEqual(opts, ['1', '3', '6', '12', '24']);
    assert.match(html, /id="garminAutoState" role="status"/);
    assert.match(html, /id="garminAutoLegacy"/);
    assert.match(html, /共用每日 100 次佳明调用预算与冷却/);
});

test('rmGarmin 自动同步逻辑：PUT /garmin/auto-sync 带 auto_enabled＋interval_hours，状态经 rmText 渲染，无 innerHTML', () => {
    assert.match(rmGarminSrc, /\/garmin\/auto-sync/);
    assert.match(rmGarminSrc, /auto_enabled:document\.getElementById\('garminAutoEnabled'\)\.checked/);
    assert.match(rmGarminSrc, /interval_hours:parseInt\(document\.getElementById\('garminAutoInterval'\)\.value,10\)/);
    assert.match(rmGarminSrc, /rmText\('garminAutoState'/);
    assert.doesNotMatch(rmGarminSrc, /innerHTML/);
    assert.match(js, /退避中，/);
    assert.match(js, /今日预算 /);
});

test('vm：旗标关（状态无 auto_sync）→ 面板隐藏、旧文案显示、不发 auto-sync 请求', async () => {
    const h = harness({ ok: true, body: { success: true, mode: 'live', notice: '端点待真实 key 实测' } });
    await h.context.rmGarmin();
    assert.equal(h.els.get('garminAutoSync').hidden, true);
    assert.equal(h.els.get('garminAutoLegacy').hidden, false);
    assert.ok(!h.calls.some(c => /auto-sync/.test(c.url)));
});

test('vm：旗标开＋已连接 → 面板显示、状态文本渲染（下次同步/预算）；保存发 PUT 且回读刷新', async () => {
    const auto = { enabled: false, interval_hours: 6, state: 'off', next_run_at: null,
                   backoff_until: null, last_success_at: '2026-11-22T06:00:00+00:00',
                   last_error_at: null, error_summary: null, budget_day: '2026-11-22',
                   budget_used: 3, budget_limit: 100 };
    const h = harness({ ok: true, body: { success: true, mode: 'live', notice: '端点待真实 key 实测' } }, auto);
    await h.context.rmGarmin();
    assert.equal(h.els.get('garminAutoSync').hidden, true);   // 尚未连接
    h.els.get('garminKey').value = 'SYNTHETIC-KEY-NOT-A-CREDENTIAL';
    await submit(h);
    assert.equal(h.els.get('garminAutoSync').hidden, false);  // 已连接 → 显示
    assert.equal(h.els.get('garminAutoLegacy').hidden, true);
    assert.match(h.els.get('garminAutoState').textContent, /未启用/);
    assert.match(h.els.get('garminAutoState').textContent, /今日预算 3\/100/);
    h.els.get('garminAutoEnabled').checked = true;
    h.els.get('garminAutoInterval').value = '12';
    await h.autoSave.onclick({ target: h.autoSave });
    const put = h.calls.find(c => c.url === '/api/running/garmin/auto-sync' && c.opts.method === 'PUT');
    assert.ok(put, '发出 PUT auto-sync');
    const payload = JSON.parse(put.opts.body);
    assert.deepEqual(payload, { auto_enabled: true, interval_hours: 12 });
    assert.equal(h.autoSave.disabled, false);
    assert.match(h.els.get('runningStatus').textContent, /自动同步设置已保存/);
});

test('vm：sync_state 有行但从未手动同步（last_run_at=null）→ 显示「尚无同步记录」而非 null', async () => {
    const auto = { enabled: true, interval_hours: 12, state: 'scheduled', next_run_at: '2026-11-23T03:00:00+00:00',
                   backoff_until: null, last_success_at: null, last_error_at: null, error_summary: null,
                   budget_day: '2026-11-22', budget_used: 0, budget_limit: 100 };
    const h = harness({ ok: true, body: { success: true, mode: 'live', notice: '端点待真实 key 实测' } },
                      auto, { sync: { last_run_at: null, status: null, error: null } });
    await h.context.rmGarmin();
    h.els.get('garminKey').value = 'SYNTHETIC-KEY-NOT-A-CREDENTIAL';
    await submit(h);
    assert.equal(h.els.get('garminSyncState').textContent, '尚无同步记录');
    assert.match(h.els.get('garminAutoState').textContent, /下次同步 11-23 周一 11:00/);
});
