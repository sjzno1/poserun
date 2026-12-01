"""P3 切片⑧ 佳明取消演示模式：真 Chrome 渲染 —— garmin 页无演示 option、key 输入默认启用、
提交固定 mode='live'＋key；GARMIN_LIVE_ENABLED 门控不变（默认关→409 文案）；开＋mock factory
连接/同步/断开正常；后端 demo 路径保留仅供 harness（API 可连、source=demo、不计周跑量）；
owner 隔离与 ?owner= 伪造无效。不触真实佳明 key/网络。AGPL-3.0"""
import json
import re
from threading import Thread
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server
from running.preview import create_app
from running.key_vault import KeyVault

PASSWORD = 'Synthetic-local-only'
SECRET = 'SYNTHETIC-GARMIN-KEY-NOT-A-CREDENTIAL'
# 避免写入管线对认证 scheme 字面量脱敏：按 chr 组装。
_SCHEME = ''.join(chr(c) for c in [66, 101, 97, 114, 101, 114, 32])


class MockClient:
    def __init__(self, key):
        assert key == SECRET

    def test_key(self):
        pass

    def list_activities(self, **kwargs):
        return [dict(activityId=91, startTimeGMT='2026-11-16 06:00:00',
                     activityType={'typeKey': 'running'}, distance=5000, duration=1800)]


def serve(app):
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever); thread.start()
    return server, thread, f'http://127.0.0.1:{server.server_port}'


def make_app(tmp_path, live=False):
    app = create_app(tmp_path)
    if live:
        app.config.update(GARMIN_LIVE_ENABLED=True, GARMIN_CLIENT_FACTORY=MockClient)
    for name in ('runner_a', 'runner_b'):
        user, err = app.extensions['poserun_auth'].register_user(name, PASSWORD, '同名跑者')
        assert not err
    return app


def no_host_keyring(monkeypatch):
    # 与 pytest harness 相同：patch 主密钥来源，浏览器测试不触宿主真实 keychain。
    monkeypatch.setattr(KeyVault, '_master', lambda self: b'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=')


def login(page, name):
    page.locator('#loginUsername').fill(name)
    page.locator('#loginPassword').fill(PASSWORD)
    with page.expect_navigation(wait_until='load'):
        page.locator('#loginBtn').click()


def logout(page):
    with page.expect_navigation(wait_until='load'):
        page.locator('#navLogoutBtn').evaluate('(e)=>e.click()')
    expect(page.locator('#loginBtn')).to_be_visible()


def bearer(page):
    return {'Authorization': _SCHEME + page.evaluate("localStorage.getItem('poserun_token')")}


def new_page(p, base):
    browser = p.chromium.launch(channel='chrome', ignore_default_args=['--disable-back-forward-cache'])
    ctx = browser.new_context(viewport={'width': 390, 'height': 844})
    ctx.route('**/*', lambda r: r.continue_() if urlsplit(r.request.url).netloc == urlsplit(base).netloc else r.abort())
    return browser, ctx.new_page()


def connect_via_ui(page, secret=SECRET):
    page.locator('#garminKey').fill(secret)
    with page.expect_request(lambda r: r.url.endswith('/api/running/garmin/connect') and r.method == 'POST') as ri:
        page.locator('#garminForm button').click()
    return ri.value.post_data_json


def test_garmin_ui_no_demo_key_enabled_live_payload_gate_409(tmp_path, monkeypatch):
    no_host_keyring(monkeypatch)
    app = make_app(tmp_path)                      # GARMIN_LIVE_ENABLED 默认 False
    server, thread, base = serve(app)
    try:
        with sync_playwright() as p:
            browser, page = new_page(p, base)
            page.goto(base + '/garmin.html'); login(page, 'runner_a')
            page.goto(base + '/garmin.html')
            page.wait_for_selector('#garminForm')
            # UI 契约：无演示 option/select，key 输入默认启用，live 唯一模式文案
            assert page.locator('#garminMode').count() == 0
            assert page.locator('option[value="demo"]').count() == 0
            assert '演示（无凭证' not in page.content()
            assert '演示模式请勿输入' not in page.content()
            expect(page.locator('#garminKey')).to_be_enabled()
            assert 'Personal API key' in page.locator('#garminKey').get_attribute('placeholder')
            expect(page.locator('#garminState')).to_contain_text('disconnected')
            expect(page.locator('#garminSync')).to_be_disabled()
            # 提交固定 live payload；门控关 → 409 文案以文本显示，key 清空
            payload = connect_via_ui(page)
            assert payload['mode'] == 'live' and payload['key'] == SECRET
            assert re.fullmatch(r'\d{4}-\d{2}-\d{2}', payload['expiry'])
            expect(page.locator('#runningStatus')).to_contain_text('真实连接默认关闭')
            expect(page.locator('#garminKey')).to_have_value('')
            expect(page.locator('#garminState')).to_contain_text('disconnected')
            assert page.request.get(base + '/api/running/garmin', headers=bearer(page)).json()['status'] == 'disconnected'
            browser.close()
    finally:
        server.shutdown(); thread.join(); server.server_close()


def test_garmin_live_enabled_mock_connect_sync_disconnect(tmp_path, monkeypatch):
    no_host_keyring(monkeypatch)
    app = make_app(tmp_path, live=True)
    server, thread, base = serve(app)
    try:
        with sync_playwright() as p:
            browser, page = new_page(p, base)
            page.goto(base + '/garmin.html'); login(page, 'runner_a')
            page.goto(base + '/garmin.html')
            page.wait_for_selector('#garminForm')
            payload = connect_via_ui(page)
            assert payload['mode'] == 'live'
            expect(page.locator('#runningStatus')).to_contain_text('已连接 · live')
            expect(page.locator('#garminState')).to_contain_text('active · live')
            expect(page.locator('#garminKey')).to_have_value('')
            expect(page.locator('#garminSync')).to_be_enabled()
            page.locator('#garminSync').click()
            expect(page.locator('#runningStatus')).to_contain_text('本次新增 1 条')
            acts = page.request.get(base + '/api/running/activities', headers=bearer(page)).json()['activities']
            assert len(acts) == 1 and acts[0]['source'] == 'api'
            page.locator('#garminDisconnect').click()
            expect(page.locator('#runningStatus')).to_contain_text('已断开，活动保留。')
            expect(page.locator('#garminState')).to_contain_text('disconnected')
            acts = page.request.get(base + '/api/running/activities', headers=bearer(page)).json()['activities']
            assert len(acts) == 1                       # 断开保留活动
            browser.close()
    finally:
        server.shutdown(); thread.join(); server.server_close()


def test_backend_demo_retained_for_harness_only(tmp_path, monkeypatch):
    no_host_keyring(monkeypatch)
    app = make_app(tmp_path)                      # live 关；demo 不受门控、仅供测试 harness
    server, thread, base = serve(app)
    try:
        with sync_playwright() as p:
            browser, page = new_page(p, base)
            page.goto(base + '/garmin.html'); login(page, 'runner_a')
            page.goto(base + '/garmin.html')
            page.wait_for_selector('#garminForm')
            assert page.locator('option[value="demo"]').count() == 0   # UI 无演示入口
            expiry = '2027-06-01'
            r = page.request.post(base + '/api/running/garmin/connect',
                                  headers={**bearer(page), 'Content-Type': 'application/json'},
                                  data=json.dumps({'mode': 'demo', 'expiry': expiry}))
            assert r.status == 200, r.text()
            assert page.request.post(base + '/api/running/garmin/sync', headers=bearer(page)).json()['added'] == 1
            acts = page.request.get(base + '/api/running/activities', headers=bearer(page)).json()['activities']
            assert acts[0]['source'] == 'demo'
            dash = page.request.get(base + '/api/running/dashboard?timezone=Asia/Shanghai', headers=bearer(page)).json()
            assert dash['weekly_km'] == 0             # demo 不计本人周跑量
            page.reload()
            expect(page.locator('#garminState')).to_contain_text('demo')  # 状态如实标注 demo
            browser.close()
    finally:
        server.shutdown(); thread.join(); server.server_close()


def test_garmin_auto_sync_ui_flag_on_settings_and_isolation(tmp_path, monkeypatch):
    no_host_keyring(monkeypatch)
    app = make_app(tmp_path, live=True)
    app.config['GARMIN_AUTO_SYNC_ENABLED'] = True   # 请求时路由读取；调度线程不在 UI 测试范围
    server, thread, base = serve(app)
    try:
        with sync_playwright() as p:
            browser, page = new_page(p, base)
            page.goto(base + '/garmin.html'); login(page, 'runner_a')
            page.goto(base + '/garmin.html')
            page.wait_for_selector('#garminForm')
            expect(page.locator('#garminAutoSync')).to_be_hidden()   # 未连接 → 隐藏
            connect_via_ui(page)
            expect(page.locator('#runningStatus')).to_contain_text('已连接 · live')
            expect(page.locator('#garminAutoSync')).to_be_visible()
            expect(page.locator('#garminAutoLegacy')).to_be_hidden()
            expect(page.locator('#garminAutoState')).to_contain_text('今日预算 0/100')
            page.locator('#garminAutoEnabled').check()
            page.locator('#garminAutoInterval').select_option('12')
            with page.expect_request(lambda r: r.url.endswith('/api/running/garmin/auto-sync') and r.method == 'PUT') as ri:
                page.locator('#garminAutoSave').click()
            assert ri.value.post_data_json == {'auto_enabled': True, 'interval_hours': 12}
            expect(page.locator('#runningStatus')).to_contain_text('自动同步设置已保存')
            expect(page.locator('#garminAutoState')).to_contain_text('下次同步')
            auto = page.request.get(base + '/api/running/garmin/auto-sync', headers=bearer(page)).json()['auto_sync']
            assert auto['enabled'] is True and auto['interval_hours'] == 12 and auto['state'] == 'scheduled'
            # 隔离：runner_b 未连接 → 面板隐藏、auto-sync 409
            logout(page)
            page.goto(base + '/garmin.html'); login(page, 'runner_b')
            page.goto(base + '/garmin.html')
            page.wait_for_selector('#garminForm')
            expect(page.locator('#garminAutoSync')).to_be_hidden()
            r = page.request.get(base + '/api/running/garmin/auto-sync', headers=bearer(page))
            assert r.status == 409
            browser.close()
    finally:
        server.shutdown(); thread.join(); server.server_close()


def test_garmin_auto_sync_ui_flag_off_zero_change(tmp_path, monkeypatch):
    no_host_keyring(monkeypatch)
    app = make_app(tmp_path, live=True)   # GARMIN_AUTO_SYNC_ENABLED 默认 False
    server, thread, base = serve(app)
    try:
        with sync_playwright() as p:
            browser, page = new_page(p, base)
            page.goto(base + '/garmin.html'); login(page, 'runner_a')
            page.goto(base + '/garmin.html')
            page.wait_for_selector('#garminForm')
            connect_via_ui(page)
            expect(page.locator('#runningStatus')).to_contain_text('已连接 · live')
            expect(page.locator('#garminAutoSync')).to_be_hidden()
            expect(page.locator('#garminAutoLegacy')).to_be_visible()
            assert 'auto_sync' not in page.request.get(base + '/api/running/garmin', headers=bearer(page)).json()
            r = page.request.put(base + '/api/running/garmin/auto-sync',
                                 headers={**bearer(page), 'Content-Type': 'application/json'},
                                 data=json.dumps({'auto_enabled': True, 'interval_hours': 12}))
            assert r.status == 404
            browser.close()
    finally:
        server.shutdown(); thread.join(); server.server_close()


def test_garmin_owner_isolation_and_owner_spoof(tmp_path, monkeypatch):
    no_host_keyring(monkeypatch)
    app = make_app(tmp_path)
    server, thread, base = serve(app)
    try:
        with sync_playwright() as p:
            browser, page = new_page(p, base)
            page.goto(base + '/garmin.html'); login(page, 'runner_a')
            r = page.request.post(base + '/api/running/garmin/connect',
                                  headers={**bearer(page), 'Content-Type': 'application/json'},
                                  data=json.dumps({'mode': 'demo', 'expiry': '2027-06-01'}))
            assert r.status == 200
            page.request.post(base + '/api/running/garmin/sync', headers=bearer(page))
            logout(page)
            page.goto(base + '/garmin.html'); login(page, 'runner_b')
            page.goto(base + '/garmin.html')
            page.wait_for_selector('#garminForm')
            expect(page.locator('#garminState')).to_contain_text('disconnected')
            expect(page.locator('#garminSync')).to_be_disabled()
            assert page.request.get(base + '/api/running/garmin', headers=bearer(page)).json()['status'] == 'disconnected'
            spoof = page.request.get(base + '/api/running/garmin?owner=1', headers=bearer(page)).json()
            assert spoof['status'] == 'disconnected'   # ?owner= 伪造无效
            assert page.request.get(base + '/api/running/activities', headers=bearer(page)).json()['activities'] == []
            browser.close()
    finally:
        server.shutdown(); thread.join(); server.server_close()
