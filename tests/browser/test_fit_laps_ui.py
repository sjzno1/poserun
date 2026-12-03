"""r22 逐圈（laps）UI 浏览器门：真 Chrome、loopback、禁外网。

抓的是「API 有圈但页面没挂上 DOM」这类纯渲染 bug（P2 切片5 教训），以及本片红线：
关态页面 DOM 与基线同构（不建 #activityLaps 节点、详情响应键集不变）。
夹具＝tests/conftest.synthetic_fit_laps（按两片真实设备 FIT 的字段布局合成，无真实活动数据）。
"""
import json
import re
import urllib.request
from threading import Thread
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

from running.preview import create_app
from running import track_import as _ti

PASSWORD = 'Synthetic-local-only'

# 5 圈（含缺测）：整圈 / 整圈 / 缺心率 / 缺距离 / 只有 elapsed（无 timer）
FIT_LAPS = [
    {'start_time': 1163808000, 'elapsed_s': 300.0, 'timer_s': 300.0, 'distance_m': 1000.0, 'hr': 150},
    {'start_time': 1163808300, 'elapsed_s': 310.0, 'timer_s': 310.0, 'distance_m': 1000.0, 'hr': 155},
    {'start_time': 1163808610, 'timer_s': 295.0, 'distance_m': 1000.0},
    {'start_time': 1163808905, 'timer_s': 305.0, 'hr': 160},
    {'start_time': 1163809210, 'elapsed_s': 380.0, 'distance_m': 1000.0, 'hr': 161},
]
GPX_NOLAPS = ('<?xml version="1.0"?><gpx xmlns="http://www.topografix.com/GPX/1/1" version="1.1">'
              '<trk><trkseg><trkpt lat="31.23" lon="121.47"><time>2026-11-16T00:00:00Z</time></trkpt>'
              '<trkpt lat="31.24" lon="121.48"><time>2026-11-16T00:10:00Z</time></trkpt>'
              '</trkseg></trk></gpx>').encode()


def serve(app):
    server = make_server('127.0.0.1', 0, app, threaded=True)
    Thread(target=server.serve_forever, daemon=True).start()
    return server, 'http://127.0.0.1:%d' % server.server_port


def detail_json(base, token, aid):
    req = urllib.request.Request('%s/api/running/activities/%d' % (base, aid))
    req.add_header('Authorization', 'Bearer ' + token)
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode())


def login_page(browser, base, contexts, name='laps_a'):
    ctx = browser.new_context(service_workers='block')
    ctx.route('**/*', lambda r: r.continue_()
              if urlsplit(r.request.url).netloc == urlsplit(base).netloc else r.abort())
    page = ctx.new_page()
    page.goto(base + '/activities.html')
    page.locator('#loginUsername').fill(name)
    page.locator('#loginPassword').fill(PASSWORD)
    page.locator('#loginBtn').click()
    expect(page.locator('#activitiesList')).to_be_visible()
    contexts.append(ctx)
    return page


def import_file(page, raw, name='laps.fit'):
    page.locator('#fitFile').set_input_files({'name': name, 'mimeType': 'application/octet-stream', 'buffer': raw})
    with page.expect_response(lambda r: r.url.endswith('/activities/import') and r.request.method == 'POST') as result:
        page.locator('#fitForm button').click()
    return result.value


def table_rows(page):
    return page.evaluate("""() => [...document.querySelectorAll('#activityLaps tbody tr')]
        .map(tr => [...tr.children].map(td => td.textContent))""")


def test_laps_table_renders_from_imported_fit(tmp_path, synthetic_fit_laps):
    """开态：浏览器真导入含圈 FIT → 详情圈表渲染，逐格＝源 Lap 记录（配速现算、缺测「—」）、
    三主题令牌配色随主题变化、重导入幂等、无圈文件走空态说明。"""
    app = create_app(tmp_path)
    app.config['LAPS_IMPORT_ENABLED'] = True
    _ti.LAPS_IMPORT_ENABLED = True
    try:
        _, err = app.extensions['poserun_auth'].register_user('laps_a', PASSWORD, '圈速跑者')
        assert not err
        server, base = serve(app)
        raw = synthetic_fit_laps(FIT_LAPS, session_distance_m=5000.0, session_timer_s=1590.0)
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(channel='chrome')
                contexts = []
                page = login_page(browser, base, contexts)
                response = import_file(page, raw)
                assert response.status == 201, response.text()[:200]
                aid = response.json()['activity']['id']
                assert len(response.json()['laps']) == 5, '导入响应即带 5 圈（写链贯通）'

                page.goto(base + '/activities.html#' + str(aid))
                panel = page.locator('#activityLaps')
                expect(panel).to_be_visible()
                expect(page.locator('#activityLaps h3')).to_have_text('逐圈（Lap）')
                expect(page.locator('#activityLaps caption')).to_have_text(re.compile(r'5 圈.*未核验'))
                expect(page.locator('#activityLaps .rm-note')).to_contain_text('不插算')
                rows = table_rows(page)
                assert [r[0] for r in rows] == ['0', '1', '2', '3', '4'], '圈序＝文件出现顺序'
                assert [r[2] for r in rows] == ['1000', '1000', '1000', '—', '1000'], '缺距离落「—」'
                assert [r[3] for r in rows] == ['300', '310', '295', '305', '380'], '末圈无 timer → elapsed 兜底'
                assert [r[4] for r in rows] == ['5′00″/km', '5′10″/km', '4′55″/km', '—', '6′20″/km'], '配速现算'
                assert [r[5] for r in rows] == ['150', '155', '—', '160', '161'], '缺心率落「—」'

                # 页面与 API 同源：详情响应圈数 == 页面行数，且开态广告 laps_enabled
                token = page.evaluate("() => localStorage.getItem('poserun_token')")
                api = detail_json(base, token, aid)
                assert api['laps_enabled'] is True and len(api['laps']) == len(rows)

                # 三主题：同一 DOM 均可见，配色由令牌驱动（主题间确有差异＝不是硬编码色）
                colors = {}
                for theme in ('clarion', 'nightlab', 'fieldnote'):
                    page.evaluate('(t) => { document.documentElement.dataset.theme = t; }', theme)
                    page.wait_for_timeout(120)
                    expect(panel).to_be_visible()
                    colors[theme] = page.evaluate("""() => {
                        const td = document.querySelector('#activityLaps tbody td');
                        const cs = getComputedStyle(td);
                        return [cs.color, cs.borderBottomColor].join('|');
                    }""")
                assert colors['clarion'] != colors['nightlab'], '主题令牌须真正改变配色'
                assert colors['nightlab'] != colors['fieldnote']

                # 重导入幂等：同文件再导 → duplicate，圈表仍 5 行（不翻倍）
                again = import_file(page, raw)
                assert again.status == 200 and again.json()['duplicate'] is True
                page.goto(base + '/activities.html#' + str(aid))
                expect(page.locator('#activityLaps tbody tr')).to_have_count(5)

                # 无圈文件（GPX）开态 → 空态说明，不出现空表
                g = import_file(page, GPX_NOLAPS, 'nolaps.gpx')
                assert g.status == 201, g.text()[:200]
                page.goto(base + '/activities.html#' + str(g.json()['activity']['id']))
                expect(page.locator('#activityLapsEmpty')).to_be_visible()
                expect(page.locator('#activityLapsEmpty')).to_contain_text('重新导入')
                expect(page.locator('#activityLaps tbody tr')).to_have_count(0)
        finally:
            server.shutdown()
    finally:
        _ti.LAPS_IMPORT_ENABLED = False


def test_laps_ui_absent_when_flag_off(tmp_path, synthetic_fit_laps):
    """关态（默认）：同一含圈 FIT 导入 → 页面无 #activityLaps 节点、详情面板子元素同构基线、
    导入/详情响应键集不变（零新增键）。"""
    app = create_app(tmp_path)      # 不置旗标＝register_running 默认关
    assert _ti.LAPS_IMPORT_ENABLED is False, 'preview 注册后默认必须为关'
    _, err = app.extensions['poserun_auth'].register_user('laps_a', PASSWORD, '圈速跑者')
    assert not err
    server, base = serve(app)
    raw = synthetic_fit_laps(FIT_LAPS, session_distance_m=5000.0, session_timer_s=1590.0)
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome')
            contexts = []
            page = login_page(browser, base, contexts)
            response = import_file(page, raw)
            assert response.status == 201
            body = response.json()
            assert body['laps'] == []
            assert 'laps_enabled' not in body, '导入响应关态不得多键'
            aid = body['activity']['id']
            token = page.evaluate("() => localStorage.getItem('poserun_token')")
            api = detail_json(base, token, aid)
            assert api['laps'] == [] and 'laps_enabled' not in api
            assert sorted(api) == ['activity', 'evidence_status', 'laps', 'score'], '详情响应键集＝基线'

            page.goto(base + '/activities.html#' + str(aid))
            expect(page.locator('#activityDetail')).to_be_visible()
            expect(page.locator('#activityLaps')).to_have_count(0)
            assert page.evaluate(
                "() => [...document.getElementById('activityDetail').children].map(e => e.tagName)") \
                == ['H2', 'DL', 'P'], '详情面板结构＝基线三件套'
            assert '逐圈' not in page.locator('main').inner_text(), '关态页面不出现圈表文案'
    finally:
        server.shutdown()
