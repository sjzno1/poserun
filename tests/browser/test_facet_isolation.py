"""P2 缺口批切片③ 分面图浏览器隔离＋真实 DOM 渲染：四面内联 SVG 必须真 append 进 DOM、
缺测占位不连线、owner 隔离、?owner= 伪造无效、FACET_CHARTS_ENABLED 关/开两态。AGPL-3.0"""
import json
from threading import Thread
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server
from running.preview import create_app

PASSWORD = 'Synthetic-local-only'


def gpx_metrics(n=30, hr=True, cad=True, speed=True, ele=True, time=True):
    inner = ''
    if hr:
        inner += '<gpxtpx:hr>150</gpxtpx:hr>'
    if cad:
        inner += '<gpxtpx:cad>172</gpxtpx:cad>'
    if speed:
        inner += '<gpxtpx:speed>3.0</gpxtpx:speed>'
    ext = ('<extensions><gpxtpx:TrackPointExtension '
           'xmlns:gpxtpx="http://www.garmin.com/xmlschemas/TrackPointExtension/v1">'
           + inner + '</gpxtpx:TrackPointExtension></extensions>') if inner else ''
    pts = []
    for i in range(n):
        lat, lon = 31.23 + i * 0.0004, 121.47 + i * 0.0005
        body = f'<ele>{10 + i}.0</ele>' if ele else ''
        if time:
            body += f'<time>2026-11-16T00:{i:02d}:00Z</time>'
        pts.append(f'<trkpt lat="{lat:.7f}" lon="{lon:.7f}">{body}{ext}</trkpt>')
    return ('<?xml version="1.0"?><gpx xmlns="http://www.topografix.com/GPX/1/1" version="1.1" creator="t">'
            '<trk><name>m</name><trkseg>' + ''.join(pts) + '</trkseg></trk></gpx>').encode()


def serve(app):
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever); thread.start()
    return server, thread, f'http://127.0.0.1:{server.server_port}'


def make_app(tmp_path, facet=True):
    app = create_app(tmp_path)
    app.config['FACET_CHARTS_ENABLED'] = facet
    app.config['MANUAL_ENTRY_ENABLED'] = True
    for name in ('runner_a', 'runner_b'):
        user, err = app.extensions['poserun_auth'].register_user(name, PASSWORD, '同名跑者')
        assert not err
    return app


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
    # 应用为 Bearer token 鉴权（localStorage poserun_token）；page.request 不自动携带 UI fetch 的鉴权头
    return {'Authorization': 'Bearer ' + page.evaluate("localStorage.getItem('poserun_token')")}


def import_gpx(page, base, data, name='run.gpx'):
    resp = page.request.post(base + '/api/running/activities/import',
                             headers=bearer(page),
                             multipart={'file': {'name': name, 'mimeType': 'application/gpx+xml',
                                                 'buffer': data}})
    assert resp.status == 201, resp.text()
    return resp.json()['activity']['id']


def new_page(p, base):
    browser = p.chromium.launch(channel='chrome', ignore_default_args=['--disable-back-forward-cache'])
    ctx = browser.new_context(viewport={'width': 390, 'height': 844})
    ctx.route('**/*', lambda r: r.continue_() if urlsplit(r.request.url).netloc == urlsplit(base).netloc else r.abort())
    return browser, ctx.new_page()


def test_facet_flag_off_hides_entry_page_and_api(tmp_path):
    app = make_app(tmp_path, facet=False)
    server, thread, base = serve(app)
    try:
        with sync_playwright() as p:
            browser, page = new_page(p, base)
            page.goto(base + '/activities.html'); login(page, 'runner_a')
            aid = import_gpx(page, base, gpx_metrics())
            page.goto(base + '/activities.html')
            page.wait_for_selector('#activitiesList li a')
            assert page.locator('a.rm-facet-link').count() == 0       # 默认关：无分面入口
            assert page.request.get(base + f'/activity-facets?id={aid}').status == 404
            assert page.request.get(base + f'/api/running/activities/{aid}/facets',
                                    headers=bearer(page)).status == 404
            browser.close()
    finally:
        server.shutdown(); thread.join(); server.server_close()


def test_facet_page_renders_four_inline_svg(tmp_path):
    app = make_app(tmp_path)
    server, thread, base = serve(app)
    try:
        with sync_playwright() as p:
            browser, page = new_page(p, base)
            page.goto(base + '/activities.html'); login(page, 'runner_a')
            aid = import_gpx(page, base, gpx_metrics())
            page.goto(base + '/activities.html')
            page.wait_for_selector('#activitiesList li a')
            expect(page.locator(f'a.rm-facet-link[href="/activity-facets?id={aid}"]')).to_have_count(1)
            page.locator(f'a.rm-facet-link[href="/activity-facets?id={aid}"]').click()
            page.wait_for_url('**/activity-facets?id=*')
            page.wait_for_selector('#facetsWrap svg.fc-chart')        # 真渲染：SVG 已 append 进 DOM
            expect(page.locator('#facetsWrap svg.fc-chart')).to_have_count(4)   # 配速/心率/步频/海拔四面
            expect(page.locator('#facetsWrap svg[role="img"][aria-label]')).to_have_count(4)
            expect(page.locator('#facetsWrap svg[tabindex="0"]')).to_have_count(4)   # 键盘可达
            paths = page.locator('#facetsWrap svg path.fc-line')
            expect(paths).to_have_count(4)
            for i in range(4):
                assert paths.nth(i).get_attribute('d').startswith('M')   # 每面非空折线
            grid_text = page.locator('#facetsWrap').inner_text()
            assert 'km' in grid_text
            for unit in ('min/km', 'bpm', 'spm', 'm'):
                assert unit in grid_text
            expect(page.locator('#axisNote')).to_be_visible()
            expect(page.locator('#axisNote')).to_contain_text('km')
            expect(page.locator('#summaryPanel')).to_be_visible()
            expect(page.locator('#facetStatus')).to_have_text('')
            expect(page.locator('body')).to_contain_text('未核验')
            browser.close()
    finally:
        server.shutdown(); thread.join(); server.server_close()


def test_facet_missing_metrics_placeholder_no_zero_fill(tmp_path):
    app = make_app(tmp_path)
    server, thread, base = serve(app)
    try:
        with sync_playwright() as p:
            browser, page = new_page(p, base)
            page.goto(base + '/activities.html'); login(page, 'runner_a')
            # 手工活动：无逐点指标 → 四面占位「无数据」，不连线、不补零
            resp = page.request.post(base + '/api/running/activities',
                                     headers={**bearer(page), 'Content-Type': 'application/json'},
                                     data=json.dumps({'distance_km': 5, 'duration_min': 30,
                                                      'start_time': '2026-11-18T07:00:00+08:00'}))
            assert resp.status == 201
            mid = resp.json()['activity']['id']
            page.goto(base + f'/activity-facets?id={mid}')
            page.wait_for_selector('#noMetrics:not([hidden])')
            expect(page.locator('#facetsWrap svg')).to_have_count(0)  # 无指标 → 不渲染折线
            expect(page.locator('#noMetrics')).to_contain_text('无指标数据，重新导入后可显示')
            expect(page.locator('#facetsWrap .fc-empty')).to_have_count(0)   # 整体降级不建四面
            expect(page.locator('#facetStatus')).to_have_text('')
            # 部分缺测 GPX（仅 hr，无 cad/ele/speed）→ hr/pace 渲染，cad/ele 占位
            aid = import_gpx(page, base, gpx_metrics(hr=True, cad=False, ele=False, speed=False), 'partial.gpx')
            page.goto(base + f'/activity-facets?id={aid}')
            page.wait_for_selector('#facetsWrap svg.fc-chart')
            expect(page.locator('#facetsWrap svg.fc-chart')).to_have_count(2)   # pace(距离/时间推导)＋hr
            expect(page.locator('#facetsWrap .fc-empty:visible')).to_have_count(2)   # cad＋ele 占位
            expect(page.locator('#facetsWrap section[data-facet="cad"] .fc-empty')).to_contain_text('无数据')
            expect(page.locator('#facetsWrap section[data-facet="ele"] .fc-empty')).to_contain_text('无数据')
            browser.close()
    finally:
        server.shutdown(); thread.join(); server.server_close()


def test_facet_owner_isolation_and_owner_spoof(tmp_path):
    app = make_app(tmp_path)
    auth = app.extensions['poserun_auth']
    users = {u['username']: u for u in auth.list_users()}
    server, thread, base = serve(app)
    try:
        with sync_playwright() as p:
            browser, page = new_page(p, base)
            page.goto(base + '/activities.html'); login(page, 'runner_a')
            aid = import_gpx(page, base, gpx_metrics())
            # 换账号：runner_b 列表无 runner_a 活动、无分面入口
            logout(page)
            page.goto(base + '/activities.html'); login(page, 'runner_b')
            page.wait_for_selector('#activitiesList')
            assert page.locator('a.rm-facet-link').count() == 0
            # runner_b 直接访问 runner_a 分面 URL → 无权访问，DOM 不泄漏指标
            page.goto(base + f'/activity-facets?id={aid}')
            page.wait_for_function("document.getElementById('facetStatus').textContent.includes('活动不存在')")
            expect(page.locator('#facetsWrap svg')).to_have_count(0)
            assert '150' not in page.locator('#facetsWrap').inner_text()
            # ?owner= 伪造无效：runner_b 带 owner=runner_a 仍 404
            assert page.request.get(base + f'/api/running/activities/{aid}/facets?owner={users["runner_a"]["id"]}',
                                    headers=bearer(page)).status == 404
            # runner_a 带 ?owner=runner_b 被忽略，仍读自己的数据
            logout(page)
            page.goto(base + '/activities.html'); login(page, 'runner_a')
            assert page.request.get(base + f'/api/running/activities/{aid}/facets?owner={users["runner_b"]["id"]}',
                                    headers=bearer(page)).status == 200
            browser.close()
    finally:
        server.shutdown(); thread.join(); server.server_close()
