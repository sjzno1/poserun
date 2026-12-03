"""r25 海拔回填浏览器门（真 Chrome、loopback、禁外网；下载全 mock，零真实佳明网络）。AGPL-3.0

抓的是「后端补上了 elevation_gain_m，但详情页海拔标注仍走推算口径」这类串联 bug：
开态补采后 → 活动页 #elevGainLabel 必须显示「累计爬升 N m（导入摘要）」且不含「未核验」；
缺测行（FIT 两处都无 total_ascent）→ 保持轨迹推算标注（不伪造导入摘要）；
关态 → 页面无补采面板、端点 404、该列一个字节都不动（DOM 文案仍是推算口径）。
夹具＝tests/conftest.fit_with_laps_bytes（session 22 / lap 21 均 uint16 整米，同真机布局）。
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

PASSWORD = 'Synthetic-elev-only'
SECRET = 'SYNTHETIC-ELEV-KEY'
GID_FILLED = '7101'      # session total_ascent=33 → 补采后应显示导入摘要
GID_MISSING = '7102'     # 两处都无 total_ascent → 保持轨迹推算，不伪造

# 轨迹点只为让海拔剖面存在（推算口径的对照组）；回填值必须优先于它显示。
TRACK_POINTS = [{'lat': 31.0 + i * 0.001, 'lon': 121.0, 'ele': 10.0 + i * 3.0,
                 'time': None} for i in range(6)]


def _fit(with_ascent, session_ascent=33):
    return fit_with_laps_bytes(
        [{'start_time': 1163808000, 'elapsed_s': 300.0, 'timer_s': 300.0, 'distance_m': 1000.0,
          'hr': 150, 'ascent': 12},
         {'start_time': 1163808300, 'elapsed_s': 312.0, 'timer_s': 310.0, 'distance_m': 1000.0,
          'hr': 155, 'ascent': 9}],
        session_distance_m=4990.0, session_timer_s=1588.0,
        with_ascent=with_ascent, session_ascent=session_ascent)


class ElevClient:
    """mock live 客户端：按佳明活动 ID 返回带/不带 total_ascent 的合成 FIT。"""

    def __init__(self, key):
        assert key == SECRET
        self.count = None
        self.downloads = []

    def set_count_call(self, fn):
        self.count = fn

    def _c(self):
        if self.count:
            self.count()

    def test_key(self):
        self._c()

    def list_activities(self, start=0, limit=100):
        self._c()
        return []

    def download_activity_fit(self, activity_id):
        aid = str(activity_id)
        self._c()
        self.downloads.append(aid)
        if aid == GID_FILLED:
            return _fit(True, 33)
        if aid == GID_MISSING:
            return _fit(False)
        raise ValueError('unexpected activity %s' % aid)


def serve(app):
    server = make_server('127.0.0.1', 0, app, threaded=True)
    Thread(target=server.serve_forever, daemon=True).start()
    return server, 'http://127.0.0.1:%d' % server.server_port


def make_app(tmp_path, backfill=True):
    app = create_app(tmp_path)
    app.config.update(LAP_BACKFILL_ENABLED=backfill, GARMIN_LIVE_ENABLED=True,
                      GARMIN_API_FIT_ENABLED=True, TRACK_MAP_ENABLED=True, EXPORT_ENABLED=True)
    app.config['GARMIN_CLIENT_FACTORY'] = ElevClient
    KeyVault._master = lambda self: b'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA='
    _ti.LAPS_IMPORT_ENABLED = True
    auth = app.extensions['poserun_auth']
    user, err = auth.register_user('elev_a', PASSWORD, '海拔跑者')
    assert not err
    store = app.extensions['running_store']
    token = auth.create_token(user)
    client = app.test_client()
    hdr = {'Authorization': 'Bearer ' + token}
    r = client.post('/api/running/garmin/connect',
                    json={'mode': 'live', 'key': SECRET, 'expiry': '2027-06-01'}, headers=hdr)
    assert r.status_code == 200, r.get_data(as_text=True)
    ids = {}
    for gid, day in ((GID_FILLED, 20), (GID_MISSING, 21)):
        row, _c = store.add(user['id'], dict(start_time='2026-11-%02dT06:00:00+00:00' % day,
                                             sport='running', distance_m=5000, duration_s=1800,
                                             source='api', garmin_activity_id=gid))
        store.save_track(user['id'], row['id'], [dict(pt) for pt in TRACK_POINTS])
        ids[gid] = row['id']
    with store.conn() as conn:
        conn.execute('UPDATE sync_state SET last_run_at=NULL WHERE user_id=?', (user['id'],))
    return app, {'uid': user['id'], 'token': token, 'ids': ids, 'store': store}


def login(browser, base, contexts, path='/garmin.html'):
    ctx = browser.new_context(service_workers='block')
    ctx.route('**/*', lambda r: r.continue_()
              if urlsplit(r.request.url).netloc == urlsplit(base).netloc else r.abort())
    page = ctx.new_page()
    page.goto(base + path)
    page.locator('#loginUsername').fill('elev_a')
    page.locator('#loginPassword').fill(PASSWORD)
    page.locator('#loginBtn').click()
    page.wait_for_selector('#garminForm')
    contexts.append(ctx)
    return page


def api_post(base, token, path, body=None):
    req = urllib.request.Request(base + path, data=json.dumps(body or {}).encode(), method='POST')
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


def elev_label(page, base, aid):
    """打开活动轨迹页（会话已登录）并读海拔标注文本。"""
    page.goto(base + '/activity-track?id=%d' % aid)
    if page.locator('#loginUsername').is_visible():     # 会话掉了就地重登（同一 ctx 通常不会）
        page.locator('#loginUsername').fill('elev_a')
        page.locator('#loginPassword').fill(PASSWORD)
        page.locator('#loginBtn').click()
    expect(page.locator('#elevGainLabel')).to_be_visible(timeout=15000)
    return page.locator('#elevGainLabel').text_content()


def test_backfill_switches_detail_label_to_imported_summary(tmp_path):
    """开态闭环：补采 → elevation_gain_m 落库 → 详情页海拔标注改口"导入摘要"（不含未核验）。"""
    app, ctx_data = make_app(tmp_path, backfill=True)
    server, base = serve(app)
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome')
            contexts = []
            page = login(browser, base, contexts)
            expect(page.locator('#garminLapBackfill')).to_be_visible()
            status, body = api_post(base, ctx_data['token'],
                                    '/api/running/garmin/lap-backfill', {})
            assert status == 200, body
            assert body['backfilled'] == 2, body
            with ctx_data['store'].conn() as conn:
                rows = {g: e for g, e in conn.execute(
                    'SELECT garmin_activity_id, elevation_gain_m FROM activities ORDER BY id')}
            assert rows[GID_FILLED] == 33.0, rows
            assert rows[GID_MISSING] is None, rows
            filled_text = elev_label(page, base, ctx_data['ids'][GID_FILLED])
            assert filled_text == '累计爬升 33 m（导入摘要）', filled_text
            assert '未核验' not in filled_text and '≈' not in filled_text
            # 缺测行：剖面仍在，但标注保持推算口径（回填没有伪造出摘要值）
            missing_text = elev_label(page, base, ctx_data['ids'][GID_MISSING])
            assert '未核验' in missing_text and '导入摘要' not in missing_text, missing_text
            for c in contexts:
                c.close()
    finally:
        server.shutdown()


def test_gate_off_no_panel_and_column_untouched(tmp_path):
    """关态：佳明页无补采面板、端点 404，两行海拔都还是 NULL（详情页走推算口径）。"""
    app, ctx_data = make_app(tmp_path, backfill=False)
    server, base = serve(app)
    try:
        assert api_post(base, ctx_data['token'], '/api/running/garmin/lap-backfill', {})[0] == 404
        with ctx_data['store'].conn() as conn:
            assert conn.execute('SELECT COUNT(*) FROM activities WHERE elevation_gain_m IS NOT NULL'
                                ).fetchone()[0] == 0
            assert conn.execute('SELECT COUNT(*) FROM laps').fetchone()[0] == 0
        with sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome')
            contexts = []
            page = login(browser, base, contexts)
            assert not page.locator('#garminLapBackfill').is_visible()
            text = elev_label(page, base, ctx_data['ids'][GID_FILLED])
            assert '导入摘要' not in text, text
            for c in contexts:
                c.close()
    finally:
        server.shutdown()
