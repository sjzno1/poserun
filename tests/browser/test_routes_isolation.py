"""P2 缺口批切片②：收藏路线浏览器隔离——真实 DOM 渲染、键盘删除确认、开关回退。

不是只测 API/页面 200：断言列表 li、详情地图/剖面 SVG path 点数、爬升标注文本、
空态可见性、confirm 对话框、深链刷新、跨用户 DOM 隔离与离线网络守卫。
真 Chrome、loopback、禁外网（外部请求一律 abort，且不得有任何外部响应）。
"""
import json
import math
import re
import urllib.error
import urllib.request
import uuid
from threading import Thread
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server

from running.preview import create_app

PASSWORD = 'Synthetic-local-only'


def gpx_bytes(n=40, ele=True, lat0=31.23, lon0=121.47):
    pts = []
    for i in range(n):
        lat = lat0 + i * 0.0005
        lon = lon0 + i * 0.0002 + 0.0002 * math.sin(i / 3)  # 防共线抽稀塌缩
        elevation = f'<ele>{10 + 5 * math.sin(i / 4):.1f}</ele>' if ele else ''
        pts.append(f'<trkpt lat="{lat:.7f}" lon="{lon:.7f}">{elevation}'
                   f'<time>2026-11-16T00:{i:02d}:00Z</time></trkpt>')
    return ('<?xml version="1.0"?><gpx version="1.1" creator="isolation-test" '
            'xmlns="http://www.topografix.com/GPX/1/1"><trk><name>isolation</name><trkseg>'
            + ''.join(pts) + '</trkseg></trk></gpx>').encode()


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
        return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode())
        except Exception:
            return e.code, {}


def http_import(base, token, filename, data):
    boundary = '----poserunroutes' + uuid.uuid4().hex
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


def path_point_count(d):
    return len(re.findall(r'[ML]', d or ''))


def test_saved_routes_render_isolation_and_flag_gate(tmp_path):
    app = create_app(tmp_path)
    app.config['TRACK_MAP_ENABLED'] = True
    app.config['SAVED_ROUTES_ENABLED'] = True
    app.config['MANUAL_ENTRY_ENABLED'] = True
    auth = app.extensions['poserun_auth']
    for name in ('routes_a', 'routes_b'):
        user, err = auth.register_user(name, PASSWORD, '收藏跑者')
        assert not err
    server = make_server('127.0.0.1', 0, app, threaded=True)
    Thread(target=server.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{server.server_port}'
    try:
        tokens = {}
        for name in ('routes_a', 'routes_b'):
            s, j = http_json(base, '/api/auth/login', method='POST',
                             body={'username': name, 'password': PASSWORD})
            assert s == 200, j
            tokens[name] = j['token']
        ta, tb = tokens['routes_a'], tokens['routes_b']

        # ---- A 导入带海拔 GPX；B 同名文件导入另一条 ----
        s, ja = http_import(base, ta, 'same-name.gpx', gpx_bytes(40))
        assert s == 201, ja
        aid_a = ja['activity']['id']
        s, jb = http_import(base, tb, 'same-name.gpx', gpx_bytes(15, lat0=39.90, lon0=116.40))
        assert s == 201, jb
        aid_b = jb['activity']['id']

        with sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome', ignore_default_args=['--disable-back-forward-cache'])
            ctx = browser.new_context(viewport={'width': 390, 'height': 844})
            ctx.route('**/*', lambda r: r.continue_() if urlsplit(r.request.url).netloc == urlsplit(base).netloc else r.abort())
            page = ctx.new_page()
            errors = []
            external_responses = []
            page.on('pageerror', lambda exc: errors.append(str(exc)))
            page.on('response', lambda resp: external_responses.append(resp.url)
                    if urlsplit(resp.url).netloc != urlsplit(base).netloc else None)

            def login(name):
                page.locator('#loginUsername').fill(name)
                page.locator('#loginPassword').fill(PASSWORD)
                page.locator('#loginBtn').click()

            def logout():
                with page.expect_navigation(wait_until='load'):
                    page.locator('#navLogoutBtn').evaluate('(e)=>e.click()')

            # ---- A 轨迹页：海拔剖面＋累计爬升标注＋收藏入口 ----
            page.goto(base + f'/activity-track?id={aid_a}')
            login('routes_a')
            expect(page.locator('#trackMap')).to_be_visible(timeout=15000)
            expect(page.locator('#elevChart')).to_have_count(1)
            assert path_point_count(page.locator('#elevLine').get_attribute('d')) > 10
            gain_text = page.locator('#elevGainLabel').text_content()
            assert '累计爬升' in gain_text and ' m' in gain_text, gain_text
            assert '未核验' not in gain_text  # GPX 导入有实测摘要爬升，不走推算口径
            expect(page.locator('#saveRouteBtn')).to_be_visible()
            expect(page.locator('#saveRouteForm')).to_be_hidden()
            page.click('#saveRouteBtn')
            expect(page.locator('#saveRouteForm')).to_be_visible()
            page.fill('#routeNameInput', '世纪公园环线')
            page.click('#routeSaveConfirm')
            expect(page.locator('#saveRouteStatus')).to_contain_text('已收藏路线', timeout=15000)
            link = page.locator('#savedRouteLink')
            expect(link).to_be_visible()
            href = link.get_attribute('href')
            assert href.startswith('/saved-routes?id='), href
            rid_a = int(href.split('id=')[1])

            # ---- 收藏路线页：列表 DOM＋详情真渲染（地图＋剖面） ----
            page.goto(base + '/saved-routes')
            expect(page.locator('#routesList li')).to_have_count(1, timeout=15000)
            expect(page.locator('#routesList li').first).to_contain_text('世纪公园环线')
            expect(page.locator('#routesEmpty')).to_be_hidden()
            page.locator('.rm-route-view').first.click()
            expect(page.locator('#routeDetail')).to_be_visible(timeout=15000)
            expect(page.locator('#routeTitle')).to_have_text('世纪公园环线')
            expect(page.locator('#routeMap')).to_be_visible()
            assert path_point_count(page.locator('#routeMap #trackPath').get_attribute('d')) > 10
            expect(page.locator('#routeElevHost #elevChart')).to_have_count(1)
            assert path_point_count(page.locator('#routeElevHost #elevLine').get_attribute('d')) > 10
            assert '累计爬升' in page.locator('#routeElevHost #elevGainLabel').text_content()
            expect(page.locator('#routeMeta')).to_contain_text('km')
            # 深链刷新仍渲染
            page.goto(base + f'/saved-routes?id={rid_a}')
            expect(page.locator('#routeDetail')).to_be_visible(timeout=15000)
            assert path_point_count(page.locator('#routeMap #trackPath').get_attribute('d')) > 10

            # ---- 键盘删除：focus + Enter 触发 confirm，接受后列表空态 ----
            # 预注册 dialog 处理器：confirm() 阻塞渲染进程，若在 expect_event 块内
            # 等 press 返回后再 accept 会死锁；处理器在 dispatcher 线程 accept，press 自然返回。
            page.goto(base + '/saved-routes')
            expect(page.locator('#routesList li')).to_have_count(1, timeout=15000)
            del_btn = page.locator('.rm-route-delete').first
            del_btn.focus()
            dialogs = []
            page.on('dialog', lambda d: (dialogs.append(d.message), d.accept()))
            page.keyboard.press('Enter')
            expect(page.locator('#routesEmpty')).to_be_visible(timeout=15000)
            expect(page.locator('#routesList li')).to_have_count(0)
            assert dialogs, 'Enter 未触发 confirm 对话框'
            assert '世纪公园环线' in dialogs[0] and '取消收藏' in dialogs[0], dialogs

            # ---- 无海拔 GPX：剖面降级文案，地图仍渲染；可收藏 ----
            s, jno = http_import(base, ta, 'no-ele.gpx', gpx_bytes(20, ele=False, lat0=30.0, lon0=120.0))
            assert s == 201, jno
            aid_no = jno['activity']['id']
            page.goto(base + f'/activity-track?id={aid_no}')
            expect(page.locator('#trackMap')).to_be_visible(timeout=15000)
            expect(page.locator('#elevEmpty')).to_be_visible()
            expect(page.locator('#elevEmpty')).to_contain_text('该活动无海拔数据')
            expect(page.locator('#elevChart')).to_have_count(0)
            page.click('#saveRouteBtn')
            page.fill('#routeNameInput', '无海拔路线')
            page.click('#routeSaveConfirm')
            expect(page.locator('#saveRouteStatus')).to_contain_text('已收藏路线', timeout=15000)
            rid_no = int(page.locator('#savedRouteLink').get_attribute('href').split('id=')[1])
            page.goto(base + f'/saved-routes?id={rid_no}')
            expect(page.locator('#routeDetail')).to_be_visible(timeout=15000)
            assert path_point_count(page.locator('#routeMap #trackPath').get_attribute('d')) > 5
            expect(page.locator('#routeElevEmpty')).to_be_visible()
            expect(page.locator('#routeElevEmpty')).to_contain_text('该路线无海拔数据')
            expect(page.locator('#routeElevHost #elevChart')).to_have_count(0)

            # ---- 无轨迹手动活动：收藏按钮隐藏 ----
            s, jm = http_json(base, '/api/running/activities', ta, method='POST',
                              body={'distance_km': 5, 'duration_min': 30,
                                    'start_time': '2026-11-16T08:00:00+08:00'})
            assert s == 201, jm
            page.goto(base + f"/activity-track?id={jm['activity']['id']}")
            expect(page.locator('#trackEmpty')).to_be_visible(timeout=15000)
            expect(page.locator('#saveRouteBtn')).to_be_hidden()

            # ---- B 隔离：列表空、A 的现存路线深链不可见、只能收藏自己的 ----
            logout()
            page.goto(base + '/saved-routes')
            login('routes_b')
            expect(page.locator('#routesEmpty')).to_be_visible(timeout=15000)
            expect(page.locator('#routesList li')).to_have_count(0)
            page.goto(base + f'/saved-routes?id={rid_no}')
            expect(page.locator('#routesStatus')).to_contain_text('不存在', timeout=15000)
            expect(page.locator('#routeDetail')).to_be_hidden()
            page.goto(base + f'/activity-track?id={aid_b}')
            expect(page.locator('#trackMap')).to_be_visible(timeout=15000)
            page.click('#saveRouteBtn')
            page.fill('#routeNameInput', 'B 的路线')
            page.click('#routeSaveConfirm')
            expect(page.locator('#saveRouteStatus')).to_contain_text('已收藏路线', timeout=15000)
            page.goto(base + '/saved-routes')
            expect(page.locator('#routesList li')).to_have_count(1, timeout=15000)
            expect(page.locator('#routesList li').first).to_contain_text('B 的路线')
            expect(page.locator('#routesList')).not_to_contain_text('无海拔路线')

            # ---- A 回来：只见自己的路线 ----
            logout()
            page.goto(base + '/saved-routes')
            login('routes_a')
            expect(page.locator('#routesList li')).to_have_count(1, timeout=15000)
            expect(page.locator('#routesList li').first).to_contain_text('无海拔路线')
            expect(page.locator('#routesList')).not_to_contain_text('B 的路线')

            # ---- 开关关闭：页面/API 404，轨迹页收藏入口隐藏，dashboard 入口隐藏 ----
            app.config['SAVED_ROUTES_ENABLED'] = False
            resp = page.goto(base + '/saved-routes')
            assert resp.status == 404
            # 登出是全设备吊销：ta 已失效；重新登录取新 token 验 API 404（login 不吊销其他会话）
            s, j = http_json(base, '/api/auth/login', method='POST',
                             body={'username': 'routes_a', 'password': PASSWORD})
            assert s == 200, j
            s, _ = http_json(base, '/api/running/routes', j['token'])
            assert s == 404
            page.goto(base + f'/activity-track?id={aid_a}')
            expect(page.locator('#trackMap')).to_be_visible(timeout=15000)
            expect(page.locator('#saveRouteBtn')).to_be_hidden()
            expect(page.locator('#elevGainLabel')).to_be_visible()  # 海拔剖面沿用 TRACK_MAP_ENABLED，不受影响
            page.goto(base + '/')
            expect(page.locator('#routesEntry')).to_be_hidden()
            app.config['SAVED_ROUTES_ENABLED'] = True
            page.goto(base + '/')
            expect(page.locator('#routesEntry')).to_be_visible(timeout=15000)

            assert not external_responses, external_responses
            assert not errors, errors
            browser.close()
    finally:
        server.shutdown()
