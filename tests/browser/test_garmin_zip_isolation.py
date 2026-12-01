# P3 缺口批切片⑩ 佳明导出 ZIP 全量导入浏览器隔离契约（pytest＋Playwright 真 Chrome）。AGPL-3.0
# 锁定：真实 DOM 旗标门控（开＝面板渲染＋上传→后台 job→进度文案→活动入库；关＝面板不渲染＋API 404）、
# 进度面板数字与 API job 载荷一致（textContent 渲染）、owner 隔离（B 查 A 的 job 404、不见 A 活动）、
# 窄屏无溢出、零外部请求（仅历史 bootcdn 字体基线，已被拦截）。
# 夹具：合成嵌套佳明 ZIP（复用 tests/running/test_garmin_zip_import.py 的 FIT/ZIP 构造，单一事实源）。
import base64
import importlib.util
import json
import os
from threading import Thread
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from urllib.error import HTTPError

import pytest

pytest.importorskip('playwright')
from playwright.sync_api import sync_playwright, expect  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

from running.preview import create_app  # noqa: E402

PASSWORD = 'Gz-Browser-9x!'
LEGACY_EXTERNAL = 'https://cdn.bootcdn.net/ajax/libs/font-awesome/4.7.0/css/font-awesome.min.css'

# 单一事实源：直接按路径加载 pytest 夹具模块（tests/running 非包，不走包导入）
_FIXTURES = os.path.join(os.path.dirname(__file__), '..', 'running', 'test_garmin_zip_import.py')
_spec = importlib.util.spec_from_file_location('gz_fixtures', _FIXTURES)
_gz = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_gz)
fit_activity_bytes = _gz.fit_activity_bytes
nested_garmin_zip = _gz.nested_garmin_zip


def http_json(base, path, token=None, method='GET', body=None):
    req = Request(base + path, method=method)
    if token:
        req.add_header('Authorization', 'Bearer ' + token)
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        req.add_header('Content-Type', 'application/json')
    try:
        with urlopen(req, data, timeout=15) as r:
            return r.status, json.loads(r.read().decode())
    except HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode())
        except Exception:
            return e.code, {}


def test_garmin_zip_isolation_browser(tmp_path):
    app = create_app(tmp_path)
    app.config['GARMIN_ZIP_IMPORT_ENABLED'] = True
    auth = app.extensions['poserun_auth']
    users = {}
    for name in ('gz_a', 'gz_b'):
        user, err = auth.register_user(name, PASSWORD, '佳明ZIP浏览器同名')
        assert not err
        users[name] = user['id']
    # 合成嵌套佳明 ZIP：2 个不同活动 FIT（不同起始时间→不同 sha256）
    zip_raw = nested_garmin_zip({
        'a.fit': fit_activity_bytes(n=30, ts0=1163808000),
        'b.fit': fit_activity_bytes(n=30, ts0=1164672000),
    })
    zip_b64 = base64.b64encode(zip_raw).decode()
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    try:
        tokens = {}
        for name in ('gz_a', 'gz_b'):
            s, j = http_json(base, '/api/auth/login', method='POST',
                             body={'username': name, 'password': PASSWORD})
            assert s == 200, j
            tokens[name] = j['token']

        with sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome',
                                        ignore_default_args=['--disable-back-forward-cache'])
            ctx = browser.new_context(viewport={'width': 390, 'height': 844})
            externals = []

            def route(r):
                if urlsplit(r.request.url).netloc == urlsplit(base).netloc:
                    r.continue_()
                else:
                    externals.append(r.request.url)
                    r.abort()

            ctx.route('**/*', route)
            page = ctx.new_page()

            def login(name):
                page.locator('#loginUsername').fill(name)
                page.locator('#loginPassword').fill(PASSWORD)
                with page.expect_navigation(wait_until='load'):
                    page.locator('#loginBtn').click()
                page.locator('#authOverlay').wait_for(state='hidden', timeout=15000)

            def api_get(path):
                return page.evaluate("""async (path) => {
                    const r = await fetch(path, {cache: 'no-store',
                        headers: {Authorization: 'Bearer ' + localStorage.getItem('poserun_token')}});
                    return {status: r.status, body: await r.json().catch(() => ({}))};
                }""", path)

            def api_post(path):
                return page.evaluate("""async (path) => {
                    const r = await fetch(path, {method: 'POST', cache: 'no-store',
                        headers: {Authorization: 'Bearer ' + localStorage.getItem('poserun_token')}});
                    return {status: r.status, body: await r.json().catch(() => ({}))};
                }""", path)

            # ---- A：旗标开＝真实 DOM 面板渲染，上传 ZIP → 后台 job → 进度文案 → 活动入库 ----
            page.goto(base + '/activities.html')
            login('gz_a')
            expect(page.locator('#garminZipPanel')).to_be_visible(timeout=15000)
            externals_at_render = len(externals)
            # 真实 DOM 上传（buffer 注入，不落盘）＋提交
            page.set_input_files('#garminZipFile', [{
                'name': 'garmin-export.zip', 'mimeType': 'application/zip', 'buffer': zip_raw}])
            page.locator('#garminZipForm button[type=submit]').click()
            page.wait_for_function(
                "() => {const el = document.getElementById('garminZipStatus');"
                "return el && el.textContent.includes('导入完成');}",
                timeout=30000)
            # 进度终态文案（数字与 API job 计数交叉验证）
            # 独立获取 job_id（页面内提交响应不可直接取；经 store 直读，owner 隔离由 API 404 锁定）
            store = app.extensions['running_store']
            with store.conn() as conn:
                job_id = conn.execute(
                    'SELECT id FROM garmin_import_jobs WHERE user_id=?',
                    (users['gz_a'],)).fetchone()[0]
            job_api = api_get('/api/running/activities/import-garmin-zip/' + job_id)
            assert job_api['status'] == 200, job_api
            jb = job_api['body']['job']
            assert jb['status'] == 'done' and jb['total'] == 2 and jb['imported'] == 2, jb
            assert jb['duplicate'] == 0 and jb['skipped'] == 0 and jb['failed'] == 0, jb
            # 活动列表 API 与 DOM 一致
            acts = api_get('/api/running/activities?limit=50&offset=0')
            assert acts['status'] == 200
            assert len(acts['body']['activities']) == 2, acts['body']
            status_text = page.locator('#garminZipStatus').inner_text()
            assert '导入 2' in status_text and '重复 0' in status_text, status_text
            assert '跳过 0' in status_text and '失败 0' in status_text, status_text
            # 活动列表真实渲染 2 条
            expect(page.locator('#activitiesList li')).to_have_count(2, timeout=15000)
            # 交互全程零新增外部请求
            assert externals[externals_at_render:] == [], externals[externals_at_render:]

            # 窄屏无横向溢出
            assert page.evaluate('document.documentElement.scrollWidth') <= 391
            page.set_viewport_size({'width': 1280, 'height': 900})
            assert page.evaluate('document.documentElement.scrollWidth') <= 1281
            page.set_viewport_size({'width': 390, 'height': 844})

            # ---- B：owner 隔离——B 不见 A 的活动，B 查 A 的 job 404 ----
            with page.expect_navigation(wait_until='load'):
                page.locator('#navLogoutBtn').evaluate('(e)=>e.click()')
            page.goto(base + '/activities.html')
            login('gz_b')
            expect(page.locator('#garminZipPanel')).to_be_visible(timeout=15000)
            acts_b = api_get('/api/running/activities?limit=50&offset=0')
            assert acts_b['status'] == 200 and len(acts_b['body']['activities']) == 0
            # B 的 DOM 会话直接查 A 的 job_id → 404（owner 隔离）
            b_job = api_get('/api/running/activities/import-garmin-zip/' + job_id)
            assert b_job['status'] == 404, b_job
            # B 的活动列表 DOM 为空
            expect(page.locator('#activitiesList li')).to_have_count(0, timeout=15000)

            # ---- 旗标关：面板不渲染、API 404、既有功能不受影响 ----
            with page.expect_navigation(wait_until='load'):
                page.locator('#navLogoutBtn').evaluate('(e)=>e.click()')
            app.config['GARMIN_ZIP_IMPORT_ENABLED'] = False
            page.goto(base + '/activities.html')
            login('gz_a')
            page.wait_for_timeout(800)
            assert page.locator('#garminZipPanel').count() == 0 or \
                page.locator('#garminZipPanel').is_hidden(), '旗标关＝面板不渲染'
            s = api_post('/api/running/activities/import-garmin-zip')['status']
            assert s == 404
            s = api_get('/api/running/activities/import-garmin-zip/' + job_id)['status']
            assert s == 404
            # 既有单文件导入表单仍在
            assert page.locator('#fitForm').count() == 1

            # ---- 恢复旗标：面板回来，A 的 2 条活动仍在 ----
            app.config['GARMIN_ZIP_IMPORT_ENABLED'] = True
            page.goto(base + '/activities.html')
            page.locator('#authOverlay').wait_for(state='hidden', timeout=15000)
            expect(page.locator('#garminZipPanel')).to_be_visible(timeout=15000)
            expect(page.locator('#activitiesList li')).to_have_count(2, timeout=15000)
            browser.close()

            # 外部请求白名单：仅历史 bootcdn 字体基线（已被拦截）
            assert set(externals) <= {LEGACY_EXTERNAL}, externals
    finally:
        server.shutdown()
        thread.join(timeout=10)
