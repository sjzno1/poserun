"""r73 · 区间阈值录入引导（本人近期分布块）＋ 首次真正走 UI 表单保存路径。

覆盖三个此前的空白：
1. 引导块在真实浏览器里渲染出分位数文本，且**不代填**输入框（契约：算法不生成阈值）。
2. 阈值保存此前只测过 API（test_zones_isolation 走 POST），从没走 `#thresholdForm` →
   这里用真实 UI 填、点、断言回执，并断言版本列表按 min/km×60 渲染（`5′30″/km`），
   把 r73 修掉的单位口径钉在浏览器层。
3. 小样本（<5 条）必须明说不足，不得硬算分位。

数据用手工补录端点造：GPX 核心 schema 无心率，活动级 avg_hr 只在「每个 lap 都带心率」
时才汇总（track_import.py:217），生产 95/95 条活动 avg_hr 有值（garmin_api/api/fit）✓。
"""
import re
from datetime import datetime, timedelta, timezone
from threading import Thread
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server

from running.preview import create_app

PASSWORD = 'Synthetic-local-only'
# 心率 145..170（步长 5）；距离恒 10 km；时长 50/51.667/53.333/55/56.667/58.333 分钟
# → 配速(min/km) = 5.0, 5.16667, 5.33333, 5.5, 5.66667, 5.83333
RUNS = [(145, 50.0), (150, 51.66667), (155, 53.33333), (160, 55.0), (165, 56.66667), (170, 58.33333)]


def make_app(tmp_path):
    app = create_app(tmp_path)
    app.config['ZONES_ENABLED'] = True
    app.config['MANUAL_ENTRY_ENABLED'] = True
    user, err = app.extensions['poserun_auth'].register_user('guide_runner', PASSWORD, '引导测试')
    assert not err
    return app


def serve(app):
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever)
    thread.start()
    return server, thread, f'http://127.0.0.1:{server.server_port}'


def login(page, name):
    page.locator('#loginUsername').fill(name)
    page.locator('#loginPassword').fill(PASSWORD)
    with page.expect_navigation(wait_until='load'):
        page.locator('#loginBtn').click()


def bearer(page):
    return {'Authorization': 'Bearer ' + page.evaluate("localStorage.getItem('poserun_token')")}


def add_runs(page, base, specs):
    """按 (avg_hr, duration_min) 造活动，start_time 逐日往前（全部落在 90 天窗口内）。"""
    now = datetime.now(timezone.utc)
    for i, (hr, dmin) in enumerate(specs, start=1):
        resp = page.request.post(base + '/api/running/activities', headers=bearer(page), data={
            'start_time': (now - timedelta(days=i, minutes=30)).isoformat(timespec='seconds'),
            'distance_km': 10.0, 'duration_min': dmin, 'avg_hr': hr})
        assert resp.status in (200, 201), resp.text()


def new_page(p, base):
    browser = p.chromium.launch(channel='chrome', ignore_default_args=['--disable-back-forward-cache'])
    ctx = browser.new_context(viewport={'width': 390, 'height': 844})
    ctx.route('**/*', lambda r: r.continue_() if urlsplit(r.request.url).netloc == urlsplit(base).netloc else r.abort())
    return browser, ctx.new_page()


def test_guide_block_shows_distribution_and_does_not_autofill(tmp_path):
    app = make_app(tmp_path)
    server, thread, base = serve(app)
    try:
        with sync_playwright() as p:
            browser, page = new_page(p, base)
            page.goto(base + '/activities.html')
            login(page, 'guide_runner')
            add_runs(page, base, RUNS)
            page.goto(base + '/activity-zones')
            page.wait_for_selector('#guideList li')
            lines = page.locator('#guideList li').all_inner_texts()
            assert len(lines) == 3, lines
            # 手工核算（n=6 升序，线性插值 idx=(n-1)*p/100）：
            #   hr 145..170 → p50 idx2.5=157.5→158 · p75 idx3.75=163.75→164 · p90 idx4.5=167.5→168
            assert lines[0] == '心率（近 90 天，6 条有效）：中位 158 · p75 164 · p90 168 bpm', lines[0]
            # pace 升序 5.0..5.83333（min/km）：p50 idx2.5=5.416667 →×60=325.0s → 5′25″
            #   p75 idx3.75=5.625 →337.5s→5′38″ · p90 idx4.5=5.75 →345s→5′45″（值由真实函数产出，非心算）
            assert lines[1] == "配速（近 90 天，6 条有效）：中位 5′25″/km · p75 5′38″/km · p90 5′45″/km", lines[1]
            assert lines[2] == '剔除不计：缺心率 0 · 缺距离或时长 0 · 窗口外 0 · 时间无法解析 0', lines[2]
            # 契约：只描述，不建议——文案里不得出现指导性措辞
            assert not re.search(r'建议|推荐|应设|最佳|应该', ' '.join(lines)), lines
            assert '不代你决定' in page.locator('#guideBlock h3').inner_text(), page.locator('#guideBlock h3').inner_text()
            assert '系统不代填' in page.locator('#guideEvidence').inner_text()
            # 且分位数绝不会被写进录入框（本切片最容易被"贴心优化"掉的一条线）
            assert page.input_value('#thrBoundaries') == ''
            assert page.input_value('#thrEffective') != ''          # 仅默认今天，与分布无关
            browser.close()
    finally:
        server.shutdown(); thread.join(); server.server_close()


def test_threshold_save_through_real_form_and_min_per_km_labels(tmp_path):
    """阈值保存的 UI 路径（此前只测过 API）＋ ×60 单位口径在真实浏览器里的落点。"""
    app = make_app(tmp_path)
    server, thread, base = serve(app)
    try:
        with sync_playwright() as p:
            browser, page = new_page(p, base)
            page.goto(base + '/activities.html')
            login(page, 'guide_runner')
            add_runs(page, base, RUNS[:1])
            page.goto(base + '/activity-zones')
            page.wait_for_selector('#guideList li')
            assert '5′30″/km' not in page.locator('#paceVersions li').first.inner_text()
            page.select_option('#thrKind', 'pace')
            page.fill('#thrBoundaries', '5.5, 6.5, 7.5')
            page.fill('#thrEffective', datetime.now(timezone.utc).strftime('%Y-%m-%d'))
            page.locator('#thresholdForm button[type=submit]').click()
            expect(page.locator('#thresholdNotice')).to_contain_text('已保存 v1', timeout=8000)
            # 单位口径：5.5 min/km 必须渲染为 5′30″/km（少乘 60 会是 0′06″/km）。
            # 版本列表由保存后的 loadThresholds() 异步刷新，故用自动重试的 expect，不裸读 inner_text。
            ver = page.locator('#paceVersions li').first
            expect(ver).to_contain_text('5′30″/km', timeout=8000)
            expect(ver).to_contain_text('6′30″/km')
            expect(ver).to_contain_text('7′30″/km')
            assert '0′06″/km' not in ver.inner_text(), ver.inner_text()
            assert page.input_value('#thrBoundaries') == ''          # 保存后清空，不是回填
            page.reload(wait_until='load')
            page.wait_for_selector('#guideList li')
            expect(page.locator('#paceVersions li').first).to_contain_text('5′30″/km', timeout=8000)  # 落库持久
            browser.close()
    finally:
        server.shutdown(); thread.join(); server.server_close()


def test_guide_small_sample_says_insufficient(tmp_path):
    """窗口内仅 2 条活动 → 必须明说样本不足，不得硬算分位（小样本误导防线）。"""
    app = make_app(tmp_path)
    server, thread, base = serve(app)
    try:
        with sync_playwright() as p:
            browser, page = new_page(p, base)
            page.goto(base + '/activities.html')
            login(page, 'guide_runner')
            add_runs(page, base, RUNS[:2])
            page.goto(base + '/activity-zones')
            page.wait_for_selector('#guideList li')
            lines = page.locator('#guideList li').all_inner_texts()
            assert lines[0] == '心率：窗口内有效样本 2 条，少于 5 条，不显示分位（小样本会误导）。', lines[0]
            assert lines[1] == '配速：窗口内有效样本 2 条，少于 5 条，不显示分位。', lines[1]
            assert not any('中位' in ln for ln in lines), lines
            assert page.input_value('#thrBoundaries') == ''
            browser.close()
    finally:
        server.shutdown(); thread.join(); server.server_close()
