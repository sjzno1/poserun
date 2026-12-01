# -*- coding: utf-8 -*-
"""④脱敏图片分享卡真浏览器隔离测试（AGPL-3.0）。

Flask 线程 + tmp_path DB + playwright(channel=chrome)：登录→活动详情→旗标开入口可见→
生成→预览＋不可撤回提示→真实下载 SVG（白名单/缺测/时区/无坐标文件名账号泄漏）→
键盘 Enter 触发→375px 零溢出→三主题入口可用→同名 A/B 同 FIT 同时间隔离（切换不残留）→
owner 伪造无效→旗标关入口不渲染＋API 404→恢复旗标入口回来。
"""
import io
import json
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from threading import Thread
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server

from running.preview import create_app

PASSWORD = 'Synthetic-local-only'
GPX = ('<?xml version="1.0"?><gpx xmlns="http://www.topografix.com/GPX/1/1" version="1.1" creator="t">'
       '<trk><name>secret-device-name</name><trkseg>'
       '<trkpt lat="31.2304" lon="121.4737"><ele>4</ele><time>2026-11-23T23:30:00Z</time></trkpt>'
       '<trkpt lat="31.2314" lon="121.4747"><ele>6</ele><time>2026-11-23T23:40:00Z</time></trkpt>'
       '</trkseg></trk></gpx>').encode()
START = '2026-11-23T23:30:00Z'  # 北京 2026-11-24 07:30（跨日边界）


def http_json(base, path, token=None, method='GET', body=None):
    req = urllib.request.Request(base + path, method=method)
    if token:
        req.add_header('Authorization', 'Bearer ' + token)
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        req.add_header('Content-Type', 'application/json')
    try:
        r = urllib.request.urlopen(req, data=data, timeout=15)
        return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def http_import(base, token, filename, data):
    boundary = '----poserunshare' + uuid.uuid4().hex
    body = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            f'Content-Type: application/octet-stream\r\n\r\n').encode() + data + f'\r\n--{boundary}--\r\n'.encode()
    req = urllib.request.Request(base + '/api/running/activities/import', data=body, method='POST')
    req.add_header('Authorization', 'Bearer ' + token)
    req.add_header('Content-Type', f'multipart/form-data; boundary={boundary}')
    try:
        r = urllib.request.urlopen(req, timeout=30)
        return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode())


def test_share_card_isolation_browser(tmp_path):
    app = create_app(tmp_path)
    app.config['SHARE_CARD_ENABLED'] = True
    app.config['MANUAL_ENTRY_ENABLED'] = True
    auth = app.extensions['poserun_auth']
    users = {}
    for name in ('share_a', 'share_b'):
        user, err = auth.register_user(name, PASSWORD, '分享卡同名')
        assert not err
        users[name] = user['id']
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    try:
        tokens = {}
        for name in ('share_a', 'share_b'):
            s, raw = http_json(base, '/api/auth/login', method='POST',
                               body={'username': name, 'password': PASSWORD})
            assert s == 200, raw
            tokens[name] = json.loads(raw)['token']

        def create(name, km, minutes, notes):
            s, raw = http_json(base, '/api/running/activities', tokens[name], method='POST',
                               body={'start_time': START, 'distance_km': km,
                                     'duration_min': minutes, 'notes': notes})
            assert s == 201, raw
            return json.loads(raw)['activity']

        # 同名两人、同活动时间、不同距离；再各导入同一份 GPX（同 sha/同时间）
        ma = create('share_a', 10, 50, 'A-ONLY-SECRET')
        mb = create('share_b', 21.0975, 105, 'B-ONLY-SECRET')
        s, jga = http_import(base, tokens['share_a'], 'secret-device-name.gpx', GPX)
        assert s == 201, jga
        s, jgb = http_import(base, tokens['share_b'], 'secret-device-name.gpx', GPX)
        assert s == 201, jgb
        ga, gb = jga['activity'], jgb['activity']
        assert ga['file_sha256'] == gb['file_sha256'] and ga['start_time'] == gb['start_time']

        # HTTP 边界：匿名 401；B 拿 A 的 aid 404；owner 伪造无效
        s, _ = http_json(base, '/api/running/activities/%d/share-card' % ma['id'])
        assert s == 401
        s, _ = http_json(base, '/api/running/activities/%d/share-card' % ma['id'], tokens['share_b'])
        assert s == 404
        s, _ = http_json(base, '/api/running/activities/%d/share-card?owner=%d&user_id=%d'
                         % (ma['id'], users['share_a'], users['share_a']), tokens['share_b'])
        assert s == 404

        with sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome', ignore_default_args=['--disable-back-forward-cache'])
            ctx = browser.new_context(viewport={'width': 375, 'height': 812}, accept_downloads=True)
            ctx.route('**/*', lambda r: r.continue_() if urlsplit(r.request.url).netloc == urlsplit(base).netloc else r.abort())
            page = ctx.new_page()

            def login(name):
                page.locator('#loginUsername').fill(name)
                page.locator('#loginPassword').fill(PASSWORD)
                with page.expect_navigation(wait_until='load'):
                    page.locator('#loginBtn').click()
                page.locator('#authOverlay').wait_for(state='hidden', timeout=15000)

            def generate():
                page.locator('#shareCardBtn').click()
                expect(page.locator('#shareCardPreview')).to_be_visible(timeout=15000)
                expect(page.locator('#shareCardImg')).to_be_visible(timeout=15000)

            def download_card(dest):
                with page.expect_download(timeout=15000) as dl:
                    page.locator('#shareCardDownload').click()
                dl.value.save_as(str(dest))
                return dl.value.suggested_filename, Path(dest).read_text(encoding='utf-8')

            # ---- A：旗标开入口可见＋不可撤回提示 ----
            page.goto(base + '/activities.html#%d' % ma['id'])
            login('share_a')
            expect(page.locator('#activityDetail')).to_be_visible(timeout=15000)
            expect(page.locator('#shareCardBtn')).to_be_visible(timeout=15000)
            for enabled in (False, True):
                page.goto(base + '/settings.html')
                toggle = page.get_by_role('checkbox', name='活动分享卡')
                expect(toggle).to_be_visible()
                assert toggle.is_checked() != enabled
                for theme in ('clarion', 'nightlab', 'fieldnote'):
                    page.evaluate('(t) => document.documentElement.dataset.theme = t', theme)
                    expect(toggle).to_be_visible()
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                toggle.focus()
                page.keyboard.press('Space')
                expect(page.locator('#moduleStatus')).to_have_text('活动分享卡已' + ('开启' if enabled else '关闭'))
                page.goto(base + '/activities.html#%d' % ma['id'])
                expect(page.locator('#activityDetail')).to_be_visible()
                if enabled:
                    expect(page.locator('#shareCardBtn')).to_be_visible()
                else:
                    expect(page.locator('#shareCardBtn')).to_have_count(0)
            notice = page.locator('#shareCardNotice').text_content()
            assert '图片下载后不可撤回' in notice and '仅本人本地下载' in notice and '不生成公开链接' in notice
            assert page.locator('#shareCardPreview').is_hidden()

            # 生成→预览→真实下载：白名单＋时区＋脱敏
            generate()
            assert page.locator('#shareCardImg').get_attribute('alt')
            fname, svg = download_card(tmp_path / 'a-manual.svg')
            assert fname == 'poserun-share-card-2026-11-24.svg'  # 北京跨日
            for want in ('2026-11-24（Asia/Shanghai）', '10.00 km', '50 分', '5′00″/km', '手工记录 · 未核验'):
                assert want in svg, want
            for leak in ('21.10', 'B-ONLY', 'A-ONLY', 'share_a', 'share_b', '分享卡同名',
                         '31.2304', '121.4737', 'secret-device-name', ga['file_sha256'],
                         '<script', '<image'):
                assert leak not in svg, '泄漏: ' + leak

            # 设备来源卡片：设备导入标签＋无 GPS/文件名/sha
            page.goto(base + '/activities.html#%d' % ga['id'])
            expect(page.locator('#shareCardBtn')).to_be_visible(timeout=15000)
            generate()
            _, svg_dev = download_card(tmp_path / 'a-device.svg')
            assert '设备导入 · 未核验' in svg_dev
            for leak in ('31.2304', '121.4737', 'secret-device-name', ga['file_sha256'], 'share_a'):
                assert leak not in svg_dev

            # 键盘：button 聚焦 Enter 生成；下载锚 Enter 触发下载
            page.locator('#shareCardBtn').focus()
            page.keyboard.press('Enter')
            expect(page.locator('#shareCardStatus')).to_contain_text('已生成', timeout=15000)
            page.locator('#shareCardDownload').focus()
            with page.expect_download(timeout=15000) as dl:
                page.keyboard.press('Enter')
            dl.value.save_as(str(tmp_path / 'a-keyboard.svg'))
            assert '10.00 km' in Path(tmp_path / 'a-keyboard.svg').read_text(encoding='utf-8') or \
                   '设备导入' in Path(tmp_path / 'a-keyboard.svg').read_text(encoding='utf-8')

            # 375px 零溢出
            overflow = page.evaluate('() => document.documentElement.scrollWidth - window.innerWidth')
            assert overflow <= 0, '窄屏溢出 %dpx' % overflow

            # 三主题入口均可用（卡片自包含，预览不依赖主题）
            for theme in ('clarion', 'nightlab', 'fieldnote'):
                page.evaluate('(t) => { document.documentElement.dataset.theme = t; }', theme)
                assert page.locator('#shareCardBtn').is_visible()
                assert page.locator('#shareCardImg').is_visible()

            # ---- 切换同名 B：不残留 A 的卡片；B 只见本人数据 ----
            with page.expect_navigation(wait_until='load'):
                page.locator('#navLogoutBtn').evaluate('(e)=>e.click()')
            page.goto(base + '/activities.html#%d' % mb['id'])
            login('share_b')
            expect(page.locator('#activityDetail')).to_be_visible(timeout=15000)
            assert page.locator('#shareCardImg').count() == 0, '切换账号不得残留上一人卡片'
            assert page.locator('#shareCardPreview').is_hidden()
            generate()
            fname_b, svg_b = download_card(tmp_path / 'b-manual.svg')
            assert fname_b == 'poserun-share-card-2026-11-24.svg'
            assert '21.10 km' in svg_b and '1 时 45 分' in svg_b
            assert '10.00 km' not in svg_b and 'A-ONLY' not in svg_b and 'share_a' not in svg_b
            # B 的活动列表不含 A 的活动链接
            hrefs = page.locator('#activitiesList a').evaluate_all('(els)=>els.map(e=>e.getAttribute("href"))')
            assert all(('#%d' % ma['id']) not in h and ('#%d' % ga['id']) not in h for h in hrefs)

            # ---- 旗标关：入口不渲染（非隐藏）＋API 404；恢复后入口回来 ----
            with page.expect_navigation(wait_until='load'):
                page.locator('#navLogoutBtn').evaluate('(e)=>e.click()')
            app.config['SHARE_CARD_ENABLED'] = False
            s, raw = http_json(base, '/api/auth/login', method='POST',
                               body={'username': 'share_a', 'password': PASSWORD})
            assert s == 200
            fresh = json.loads(raw)['token']
            s, _ = http_json(base, '/api/running/activities/%d/share-card' % ma['id'], fresh)
            assert s == 404
            page.goto(base + '/activities.html#%d' % ma['id'])
            login('share_a')
            expect(page.locator('#activityDetail')).to_be_visible(timeout=15000)
            assert page.locator('#shareCardMount').count() == 0, '旗标关入口不得渲染'
            assert page.locator('#shareCardBtn').count() == 0
            app.config['SHARE_CARD_ENABLED'] = True
            page.reload()
            expect(page.locator('#shareCardBtn')).to_be_visible(timeout=15000)
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=10)