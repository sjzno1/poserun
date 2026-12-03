"""r23 历史圈数补采浏览器门（真 Chrome、loopback、禁外网；下载全 mock，零真实佳明网络）。

抓的是「后端有端点但页面挂不上/点了不回报」这类纯渲染与串联 bug（P2 切片5 教训），并守本片红线：
关态佳明页零补采节点（DOM 与基线同构、端点 404）；开态按钮 → 服务端统计回报 → 补上的圈在
r22 圈表里真渲染出来（端到端闭环）；预算/冷却态按钮点击显示服务端文案（不静默）。
夹具＝tests/conftest.synthetic_fit_laps（按真实设备 FIT 字段布局合成，无真实活动数据）。AGPL-3.0
"""
import json
import urllib.error
import urllib.request
from threading import Thread
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

from running.preview import create_app
from running import track_import as _ti
from running.key_vault import KeyVault
from conftest import fit_with_laps_bytes

PASSWORD = 'Synthetic-local-only'
SECRET = 'SYNTHETIC-LAP-BACKFILL-KEY'
FIT_LAPS = [
    {'start_time': 1163808000, 'elapsed_s': 300.0, 'timer_s': 300.0, 'distance_m': 1000.0, 'hr': 150},
    {'start_time': 1163808300, 'elapsed_s': 312.0, 'timer_s': 310.0, 'distance_m': 1000.0, 'hr': 155},
    {'start_time': 1163808612, 'elapsed_s': 297.0, 'timer_s': 295.0, 'distance_m': 990.0},
]


class MockFitClient:
    """mock live 客户端：按佳明活动 ID 返回合成 FIT（真实客户端同一调用面）。"""
    calls = []

    def __init__(self, key):
        assert key == SECRET

    def set_count_call(self, fn):
        self.count = fn

    def _count(self):
        if getattr(self, 'count', None):
            self.count()

    def test_key(self):
        self._count()

    def list_activities(self, start=0, limit=100):
        self._count()
        return []

    def download_activity_fit(self, activity_id):
        self._count()
        MockFitClient.calls.append(str(activity_id))
        return fit_with_laps_bytes(FIT_LAPS, session_distance_m=4990.0, session_timer_s=1588.0)


def serve(app):
    server = make_server('127.0.0.1', 0, app, threaded=True)
    Thread(target=server.serve_forever, daemon=True).start()
    return server, 'http://127.0.0.1:%d' % server.server_port


def make_app(tmp_path, backfill=True, live=True, budget_used=0, rows=None):
    MockFitClient.calls = []
    app = create_app(tmp_path)
    app.config.update(LAP_BACKFILL_ENABLED=backfill, GARMIN_LIVE_ENABLED=live,
                      GARMIN_API_FIT_ENABLED=True, GEAR_ENABLED=True, EXPORT_ENABLED=True)
    app.config['GARMIN_CLIENT_FACTORY'] = MockFitClient
    KeyVault._master = lambda self: b'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA='
    _ti.LAPS_IMPORT_ENABLED = True
    auth = app.extensions['poserun_auth']
    user, err = auth.register_user('backfill_a', PASSWORD, '补采跑者')
    assert not err
    store = app.extensions['running_store']
    token = auth.create_token(user)
    client = app.test_client()
    hdr = {'Authorization': 'Bearer ' + token}
    if live:
        r = client.post('/api/running/garmin/connect', json={'mode': 'live', 'key': SECRET,
                          'expiry': '2027-06-01'}, headers=hdr)
        assert r.status_code == 200, r.get_data(as_text=True)
    ids = {}
    if rows is None:
        rows = [('7001', 20, 'garmin_api'), ('7002', 21, 'garmin_api'), ('7003', 22, 'garmin_api')]
    for gid, day, source in rows:
        row, _c = store.add(user['id'], dict(start_time='2026-11-%02dT06:00:00+00:00' % day,
                                             sport='running', distance_m=5000, duration_s=1800,
                                             source=source, garmin_activity_id=gid))
        ids[gid] = row['id']
    if budget_used:
        # 当日预算打满（budget_day 必须写今天，否则 BudgetMeter 视作新的一天自动归零）
        with store.conn() as conn:
            conn.execute("INSERT INTO sync_state (user_id, budget_day, budget_used) "
                         "VALUES (?, date('now'), ?) ON CONFLICT(user_id) DO UPDATE SET "
                         "budget_day=excluded.budget_day, budget_used=excluded.budget_used",
                         (user['id'], budget_used))
    return app, {'uid': user['id'], 'token': token, 'ids': ids, 'base_ids': dict(ids)}


def login(browser, base, contexts, name='backfill_a'):
    ctx = browser.new_context(service_workers='block')
    ctx.route('**/*', lambda r: r.continue_()
              if urlsplit(r.request.url).netloc == urlsplit(base).netloc else r.abort())
    page = ctx.new_page()
    page.goto(base + '/garmin.html')
    page.locator('#loginUsername').fill(name)
    page.locator('#loginPassword').fill(PASSWORD)
    page.locator('#loginBtn').click()
    page.wait_for_selector('#garminForm')
    contexts.append(ctx)
    return page


def api_get(base, token, path):
    req = urllib.request.Request(base + path)
    req.add_header('Authorization', 'Bearer ' + token)
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode())


def api_post(base, token, path, body=None):
    req = urllib.request.Request(base + path, data=json.dumps(body or {}).encode(),
                                 method='POST')
    req.add_header('Authorization', 'Bearer ' + token)
    req.add_header('Content-Type', 'application/json')
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        raw = e.read().decode()
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, raw[:200]


def test_backfill_button_runs_and_laps_render_end_to_end(tmp_path):
    """开态闭环：佳明页补采面板 → 点击 → 服务端统计回报 → 补上的圈在详情圈表真渲染（跨片闭环）。"""
    app, ctx_data = make_app(tmp_path)
    server, base = serve(app)
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome')
            contexts = []
            page = login(browser, base, contexts)
            # 面板只在旗标开（状态带 lap_backfill）时出现
            panel = page.locator('#garminLapBackfill')
            expect(panel).to_be_visible()
            expect(page.locator('#garminLapBackfillPending')).to_contain_text('检测到 3 条')
            expect(page.locator('#garminLapBackfillPending')).to_contain_text('每批默认 20 条')
            expect(page.locator('#garminLapBackfillRun')).to_be_enabled()
            expect(page.locator('#garminLapBackfillStatus')).to_have_text('尚未运行补采。')
            with page.expect_response(lambda r: r.url.endswith('/garmin/lap-backfill')
                                      and r.request.method == 'POST') as result:
                page.locator('#garminLapBackfillRun').click()
            body = result.value.json()
            assert body['scanned'] == 3 and body['backfilled'] == 3 and body['remaining'] == 0, body
            expect(page.locator('#garminLapBackfillStatus')).to_contain_text('本批扫描 3 条')
            expect(page.locator('#garminLapBackfillStatus')).to_contain_text('补上圈数 3 条')
            expect(page.locator('#garminLapBackfillStatus')).to_contain_text('仍缺 0 条')
            expect(page.locator('#garminLapBackfillStatus')).to_contain_text('历史圈数已补齐')
            assert sorted(MockFitClient.calls) == ['7001', '7002', '7003']
            # 面板不叠加：状态刷新后仍只有一个补采面板
            assert page.locator('#garminLapBackfill').count() == 1
            # 服务端账本真被使用（补采没绕预算/冷却）
            with app.extensions['running_store'].conn() as conn:
                row = conn.execute('SELECT budget_used,last_run_at,status FROM sync_state WHERE user_id=?',
                                   (ctx_data['uid'],)).fetchone()
            assert row['budget_used'] == 3 and row['last_run_at'] and row['status'] == 'ok', dict(row)
            # 端到端：补上的圈走 r22 圈表渲染（逐格＝源 Lap 记录，缺测「—」）
            aid = ctx_data['ids']['7001']
            detail = api_get(base, ctx_data['token'], '/api/running/activities/%d' % aid)
            assert len(detail['laps']) == 3, detail['activity']
            page.goto(base + '/activities.html#' + str(aid))
            page.wait_for_selector('#activityDetail:not([hidden])')
            rows = page.evaluate("""() => [...document.querySelectorAll('#activityLaps tbody tr')]
                .map(tr => [...tr.children].map(td => td.textContent.trim()))""")
            assert len(rows) == 3, rows
            assert rows[0][0] == '0' and rows[0][2] == '1000' and rows[0][3] == '300', rows
            assert '5′00″/km' in rows[0][4] and rows[0][5] == '150', rows
            assert rows[2][5] == '—', ('缺心率必须显示缺测，不得插算', rows)
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_backfill_off_state_page_identical_and_endpoint_404(tmp_path):
    """关态（缺省旗标）：佳明页零补采节点（DOM 结构与基线同构）、端点 404、库不被改动。"""
    app, ctx_data = make_app(tmp_path, backfill=False)
    server, base = serve(app)
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome')
            contexts = []
            page = login(browser, base, contexts)
            expect(page.locator('#garminState')).to_contain_text('live')
            assert page.locator('#garminLapBackfill').count() == 0
            assert page.locator('#garminLapBackfillRun').count() == 0
            assert '补齐历史圈数' not in page.content()
            # 主区子元素序列＝基线（h1/p/a/form/section/section/p/p，无新增节点）
            kids = page.evaluate("() => [...document.querySelector('main').children].map(e => e.tagName + (e.id?'#'+e.id:''))")
            assert not any('garminLapBackfill' in k for k in kids), kids
            status, body = api_post(base, ctx_data['token'], '/api/running/garmin/lap-backfill')
            assert status == 404, (status, body)
            assert 'lap_backfill' not in api_get(base, ctx_data['token'], '/api/running/garmin')
            # 关态一个下载都不发（候选查询也不跑）
            assert MockFitClient.calls == []
            assert api_get(base, ctx_data['token'],
                           '/api/running/activities/%d' % ctx_data['ids']['7001'])['laps'] == []
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_backfill_cooldown_reports_server_text(tmp_path):
    """账本互斥在前端的可见性：冷却窗口内再点 → 状态行显示服务端 429 文案（不静默、不吞错）。"""
    app, ctx_data = make_app(tmp_path)
    server, base = serve(app)
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome')
            contexts = []
            page = login(browser, base, contexts)
            expect(page.locator('#garminLapBackfillRun')).to_be_enabled()
            with page.expect_response(lambda r: r.url.endswith('/garmin/lap-backfill')
                                      and r.request.method == 'POST'):
                page.locator('#garminLapBackfillRun').click()
            expect(page.locator('#garminLapBackfillStatus')).to_contain_text('补上圈数 3 条')
            calls_after_first = len(MockFitClient.calls)
            # 同一冷却窗口内再点（面板按钮仍在）→ 429 文案上屏
            with page.expect_response(lambda r: r.url.endswith('/garmin/lap-backfill')
                                      and r.request.method == 'POST' and r.status == 429) as second:
                page.locator('#garminLapBackfillRun').click()
            expect(page.locator('#garminLapBackfillStatus')).to_contain_text('冷却')
            assert '冷却' in second.value.json()['error']
            assert len(MockFitClient.calls) == calls_after_first, '冷却期内不得发起下载'
            expect(page.locator('#garminLapBackfillRun')).to_be_enabled()
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_backfill_budget_exhausted_reports_server_text(tmp_path):
    """预算耗尽：按钮点击 → 状态行显示服务端「预算已用尽」文案，零下载发生。"""
    app, ctx_data = make_app(tmp_path, budget_used=100)
    server, base = serve(app)
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome')
            contexts = []
            page = login(browser, base, contexts)
            expect(page.locator('#garminLapBackfillPending')).to_contain_text('检测到 3 条')
            with page.expect_response(lambda r: r.url.endswith('/garmin/lap-backfill')
                                      and r.request.method == 'POST' and r.status == 429):
                page.locator('#garminLapBackfillRun').click()
            expect(page.locator('#garminLapBackfillStatus')).to_contain_text('预算已用尽')
            assert MockFitClient.calls == []
            assert api_get(base, ctx_data['token'],
                           '/api/running/activities/%d' % ctx_data['ids']['7001'])['laps'] == []
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


# ---------- r24 扩围：legacy 'api' 历史大批量（生产 86 行规模的页面语义） ----------

HISTORY_ROWS = ([('81%02d' % i, i + 1, 'api') for i in range(22)]          # 22 条旧网页 API 行
                + [('8201', 23, 'garmin_api'), ('8202', 24, 'garmin_api')]  # 2 条新通路行
                + [('8501', 25, 'fit'), ('8502', 26, 'demo')])              # 白名单外对照行


def test_backfill_open_state_legacy_history_batch_remaining(tmp_path):
    """开态大批量闭环：pending 把 22 条 legacy 'api' 行算进（24 条待补）→ 点击默认批 20 条
    （含 legacy 行）→ 服务端统计渲染 remaining=4 → 刷新后待补文案改为 4 条且不再有多批提示；
    补上的 legacy 行在详情 API 里真有三圈；fit/demo 行零下载。"""
    app, ctx_data = make_app(tmp_path, rows=HISTORY_ROWS)
    server, base = serve(app)
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome')
            contexts = []
            page = login(browser, base, contexts)
            expect(page.locator('#garminLapBackfillPending')).to_contain_text('检测到 24 条')
            expect(page.locator('#garminLapBackfillPending')).to_contain_text('两批之间约 5 分钟冷却')
            with page.expect_response(lambda r: r.url.endswith('/garmin/lap-backfill')
                                      and r.request.method == 'POST') as result:
                page.locator('#garminLapBackfillRun').click()
            body = result.value.json()
            assert body['scanned'] == 20 and body['backfilled'] == 20, body
            assert body['remaining'] == 4 and body['budget_hit'] is False, body
            expect(page.locator('#garminLapBackfillStatus')).to_contain_text('本批扫描 20 条')
            expect(page.locator('#garminLapBackfillStatus')).to_contain_text('补上圈数 20 条')
            expect(page.locator('#garminLapBackfillStatus')).to_contain_text('仍缺 4 条')
            expect(page.locator('#garminLapBackfillStatus')).to_contain_text('可再次点击补下一批')
            # 刷新后的待补文案＝剩余 4 条（小批量不再出现多批冷却提示）
            expect(page.locator('#garminLapBackfillPending')).to_contain_text('检测到 4 条')
            assert '冷却' not in page.locator('#garminLapBackfillPending').inner_text()
            calls = set(MockFitClient.calls)
            assert len(calls) == 20, sorted(calls)
            assert '8501' not in calls and '8502' not in calls, 'fit/demo 行零下载'
            assert ('8201' in calls and '8202' in calls and '8121' in calls), '新通路＋legacy 同批补'
            # legacy 行端到端：详情 API 有 3 圈（服务端读库复核，不是前端推断）
            detail = api_get(base, ctx_data['token'],
                             '/api/running/activities/%d' % ctx_data['ids']['8104'])
            assert len(detail['laps']) == 3, detail['activity']
            # 白名单外行仍零圈
            fit_detail = api_get(base, ctx_data['token'],
                                 '/api/running/activities/%d' % ctx_data['ids']['8501'])
            assert fit_detail['laps'] == []
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_backfill_off_state_legacy_rows_zero_nodes(tmp_path):
    """关态（含 legacy 'api' 数据形状）：佳明页零补采节点、端点 404、一个下载都不发、
    legacy 行 laps 保持空（生产 86 行不会被关态版本触碰）。"""
    app, ctx_data = make_app(tmp_path, backfill=False, rows=HISTORY_ROWS)
    server, base = serve(app)
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome')
            contexts = []
            page = login(browser, base, contexts)
            expect(page.locator('#garminState')).to_contain_text('live')
            assert page.locator('#garminLapBackfill').count() == 0
            assert '补齐历史圈数' not in page.content()
            status, _ = api_post(base, ctx_data['token'], '/api/running/garmin/lap-backfill')
            assert status == 404, status
            assert 'lap_backfill' not in api_get(base, ctx_data['token'], '/api/running/garmin')
            assert MockFitClient.calls == []
            detail = api_get(base, ctx_data['token'],
                             '/api/running/activities/%d' % ctx_data['ids']['8100'])
            assert detail['laps'] == []
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
