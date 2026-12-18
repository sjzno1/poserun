"""P2 缺口批切片⑥ 区间浏览器隔离＋真实 DOM 渲染：堆叠条/趋势内联 SVG 必须真 append 进 DOM、
缺测/缺阈值占位不补零、owner 隔离、?owner= 伪造无效、阈值 owner 隔离、ZONES_ENABLED 关/开两态。AGPL-3.0"""
import json
import re
from threading import Thread
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server
from running.preview import create_app

PASSWORD = 'Synthetic-local-only'


def gpx_metrics(n=30, hr=True, speed=True, time=True, hour=0):
    inner = ''
    if hr:
        inner += '<gpxtpx:hr>150</gpxtpx:hr>'
    if speed:
        inner += '<gpxtpx:speed>3.0</gpxtpx:speed>'
    ext = ('<extensions><gpxtpx:TrackPointExtension '
           'xmlns:gpxtpx="http://www.garmin.com/xmlschemas/TrackPointExtension/v1">'
           + inner + '</gpxtpx:TrackPointExtension></extensions>') if inner else ''
    pts = []
    for i in range(n):
        lat, lon = 31.23 + i * 0.0004, 121.47 + i * 0.0005
        body = f'<time>2026-11-16T{hour:02d}:{i:02d}:00Z</time>' if time else ''
        pts.append(f'<trkpt lat="{lat:.7f}" lon="{lon:.7f}">{body}{ext}</trkpt>')
    return ('<?xml version="1.0"?><gpx xmlns="http://www.topografix.com/GPX/1/1" version="1.1" creator="t">'
            '<trk><name>m</name><trkseg>' + ''.join(pts) + '</trkseg></trk></gpx>').encode()


def serve(app):
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever); thread.start()
    return server, thread, f'http://127.0.0.1:{server.server_port}'


def make_app(tmp_path, zones=True):
    app = create_app(tmp_path)
    app.config['ZONES_ENABLED'] = zones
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
    return {'Authorization': 'Bearer ' + page.evaluate("localStorage.getItem('poserun_token')")}


def import_gpx(page, base, data, name='run.gpx'):
    resp = page.request.post(base + '/api/running/activities/import',
                             headers=bearer(page),
                             multipart={'file': {'name': name, 'mimeType': 'application/gpx+xml',
                                                 'buffer': data}})
    assert resp.status == 201, resp.text()
    return resp.json()['activity']['id']


def save_threshold(page, base, kind, boundaries, effective='2026-11-01'):
    resp = page.request.post(base + '/api/running/zones/thresholds',
                             headers={**bearer(page), 'Content-Type': 'application/json'},
                             data=json.dumps({'kind': kind, 'boundaries': boundaries,
                                              'effective_from': effective}))
    assert resp.status == 201, resp.text()
    return resp.json()['threshold']


def new_page(p, base):
    browser = p.chromium.launch(channel='chrome', ignore_default_args=['--disable-back-forward-cache'])
    ctx = browser.new_context(viewport={'width': 390, 'height': 844})
    ctx.route('**/*', lambda r: r.continue_() if urlsplit(r.request.url).netloc == urlsplit(base).netloc else r.abort())
    return browser, ctx.new_page()


def test_zones_flag_off_hides_entry_page_and_api(tmp_path):
    app = make_app(tmp_path, zones=False)
    server, thread, base = serve(app)
    try:
        with sync_playwright() as p:
            browser, page = new_page(p, base)
            page.goto(base + '/activities.html'); login(page, 'runner_a')
            aid = import_gpx(page, base, gpx_metrics())
            page.goto(base + '/activities.html')
            page.wait_for_selector('#activitiesList li a')
            assert page.locator('a.rm-zones-link').count() == 0       # 默认关：无区间入口
            assert page.request.get(base + f'/activity-zones?id={aid}').status == 404
            assert page.request.get(base + f'/api/running/activities/{aid}/zones',
                                    headers=bearer(page)).status == 404
            assert page.request.get(base + '/api/running/zones/thresholds',
                                    headers=bearer(page)).status == 404
            assert page.request.get(base + '/api/running/zones/trend?kind=hr',
                                    headers=bearer(page)).status == 404
            browser.close()
    finally:
        server.shutdown(); thread.join(); server.server_close()


def test_zones_page_renders_stacked_bars_and_device_trend(tmp_path):
    app = make_app(tmp_path)
    server, thread, base = serve(app)
    try:
        with sync_playwright() as p:
            browser, page = new_page(p, base)
            page.goto(base + '/activities.html'); login(page, 'runner_a')
            aid1 = import_gpx(page, base, gpx_metrics(), 'run1.gpx')
            aid2 = import_gpx(page, base, gpx_metrics(hour=1), 'run2.gpx')   # 不同内容同来源/设备 → 趋势可连线
            save_threshold(page, base, 'hr', [120, 140, 160])
            # 配速边界单位＝min/km（与 track_map._derive_pace 同源）。旧 fixture 用 [300,360,420]
            # 是秒/公里，而 gpx speed=3.0m/s 推导出 5.5556 min/km → 全部样本落「低于首界」，
            # 堆叠条只有一格有值，分类逻辑其实从未被跑到（r73 发现的测试数据缺陷）。
            save_threshold(page, base, 'pace', [5.0, 6.0, 7.0])
            page.goto(base + '/activities.html')
            page.wait_for_selector('#activitiesList li a')
            expect(page.locator(f'a.rm-zones-link[href="/activity-zones?id={aid2}"]')).to_have_count(1)
            page.locator(f'a.rm-zones-link[href="/activity-zones?id={aid2}"]').click()
            page.wait_for_url('**/activity-zones?id=*')
            page.wait_for_selector('#hrStack svg.zn-stack')           # 真渲染：堆叠条 SVG 已 append
            expect(page.locator('svg.zn-stack')).to_have_count(2)     # 心率＋配速两维
            expect(page.locator('svg.zn-stack[role="img"][aria-label]')).to_have_count(2)
            expect(page.locator('svg.zn-stack[tabindex="0"]')).to_have_count(2)   # 键盘可达
            expect(page.locator('#hrStack rect.zn-seg').first).to_be_visible()
            hr_text = page.locator('#hrStack').inner_text()
            assert 'bpm' in hr_text and '未知' in hr_text             # 单位邻接＋未知段不丢弃
            pace_aria = page.locator('#paceStack svg.zn-stack').get_attribute('aria-label')
            assert 'min/km' in page.locator('#paceStack').inner_text()
            # ×60 换算在真实浏览器里生效：边界 5/6/7（min/km）应显示 5′00″/6′00″，而非 0′05″/0′06″
            assert '5′00″/km' in pace_aria and '6′00″/km' in pace_aria, pace_aria
            assert '0′05″/km' not in pace_aria, pace_aria
            # 5.5556 min/km 的样本须真落进 ZN2（该段时长非 0），证明分类被跑到而非全落首界之下
            zn2 = [s for s in pace_aria.split('；') if s.startswith('5′00″/km–6′00″/km')]
            assert zn2, pace_aria
            pct = re.search(r'（(\d+)%）', zn2[0])
            assert pct and int(pct.group(1)) > 0, zn2[0]   # 占比非 0：配速分类真的被跑到（旧 fixture 下恒为 0%）
            expect(page.locator('#zoneSummary')).to_be_visible()
            expect(page.locator('#zoneStatus')).to_have_text('')
            expect(page.locator('body')).to_contain_text('未核验')
            # 趋势：同设备≥2 有效点 → 折线 SVG 真渲染（不跨段连线）
            page.wait_for_selector('#trendWrap svg.zn-trend')
            expect(page.locator('#trendWrap section.zn-trend-seg')).to_have_count(1)
            path = page.locator('#trendWrap svg.zn-trend path.zn-line')
            expect(path).to_have_count(1)
            assert path.get_attribute('d').startswith('M')
            assert (path.get_attribute('d').count('L') + 1) == 2      # 两点折线
            expect(page.locator('#trendNote')).to_contain_text('不跨段连线')
            browser.close()
    finally:
        server.shutdown(); thread.join(); server.server_close()


def test_zones_missing_metrics_and_no_threshold_placeholder(tmp_path):
    app = make_app(tmp_path)
    server, thread, base = serve(app)
    try:
        with sync_playwright() as p:
            browser, page = new_page(p, base)
            page.goto(base + '/activities.html'); login(page, 'runner_a')
            # 手工活动：无逐点指标 → 占位「重新导入」，不渲染、不补零
            resp = page.request.post(base + '/api/running/activities',
                                     headers={**bearer(page), 'Content-Type': 'application/json'},
                                     data=json.dumps({'distance_km': 5, 'duration_min': 30,
                                                      'start_time': '2026-11-18T07:00:00+08:00'}))
            assert resp.status == 201
            mid = resp.json()['activity']['id']
            page.goto(base + f'/activity-zones?id={mid}')
            page.wait_for_selector('#hrStack .zn-empty')
            expect(page.locator('svg.zn-stack')).to_have_count(0)
            expect(page.locator('#hrStack .zn-empty')).to_contain_text('重新导入')
            expect(page.locator('#zoneStatus')).to_have_text('')
            # 有指标但未设阈值 → 占位「阈值」，不渲染（不编造区间）
            aid = import_gpx(page, base, gpx_metrics(), 'nothr.gpx')
            page.goto(base + f'/activity-zones?id={aid}')
            page.wait_for_selector('#hrStack .zn-empty')
            expect(page.locator('svg.zn-stack')).to_have_count(0)
            expect(page.locator('#hrStack .zn-empty')).to_contain_text('阈值')
            expect(page.locator('#paceStack .zn-empty')).to_contain_text('阈值')
            browser.close()
    finally:
        server.shutdown(); thread.join(); server.server_close()


def test_zones_owner_isolation_and_owner_spoof(tmp_path):
    app = make_app(tmp_path)
    auth = app.extensions['poserun_auth']
    users = {u['username']: u for u in auth.list_users()}
    server, thread, base = serve(app)
    try:
        with sync_playwright() as p:
            browser, page = new_page(p, base)
            page.goto(base + '/activities.html'); login(page, 'runner_a')
            aid = import_gpx(page, base, gpx_metrics())
            save_threshold(page, base, 'hr', [120, 140, 160])
            # 换账号：runner_b 列表无 runner_a 活动、无区间入口
            logout(page)
            page.goto(base + '/activities.html'); login(page, 'runner_b')
            page.wait_for_selector('#activitiesList')
            assert page.locator('a.rm-zones-link').count() == 0
            # runner_b 阈值列表为空（阈值 owner 隔离，不泄漏 runner_a 版本）
            tb = page.request.get(base + '/api/running/zones/thresholds', headers=bearer(page))
            assert tb.status == 200 and tb.json()['thresholds'] == []
            # runner_b 直接访问 runner_a 区间 URL → 无权访问，DOM 不泄漏指标
            page.goto(base + f'/activity-zones?id={aid}')
            page.wait_for_function("document.getElementById('zoneStatus').textContent.includes('活动不存在')")
            expect(page.locator('svg.zn-stack')).to_have_count(0)
            assert '150' not in page.locator('#hrStack').inner_text()
            # ?owner= 伪造无效：runner_b 带 owner=runner_a 仍 404
            assert page.request.get(base + f'/api/running/activities/{aid}/zones?owner={users["runner_a"]["id"]}',
                                    headers=bearer(page)).status == 404
            # runner_a 带 ?owner=runner_b 被忽略，仍读自己的数据
            logout(page)
            page.goto(base + '/activities.html'); login(page, 'runner_a')
            assert page.request.get(base + f'/api/running/activities/{aid}/zones?owner={users["runner_b"]["id"]}',
                                    headers=bearer(page)).status == 200
            browser.close()
    finally:
        server.shutdown(); thread.join(); server.server_close()