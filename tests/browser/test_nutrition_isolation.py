# P3 缺口批切片⑨ 长跑补给与饮水卡浏览器隔离契约（pytest＋Playwright 真 Chrome）。AGPL-3.0
# 锁定：真实 DOM 渲染（非 stub）、旗标关＝页面 404＋API 404＋导航隐藏＋其他功能不受影响、
# 四类时机卡（跑前/跑中/跑后/饮水）、过敏原标签、替换选项、引用（DOI/PMID）/适用条件/停止提示/复核版本、
# 本人偏好面板（复选回显＋保存 PUT＋刷新）、owner 隔离（A/B 偏好不交叉）、
# 三主题令牌、窄屏无溢出、零外部请求、内容合规（无精确升数/无减重处方/不诊断不开处方）。
# 全程确定性内容＋临时 SQLite，零真实网络、零生产接触、无模型/LLM。
import json
from threading import Thread
from urllib.parse import urlsplit
from urllib.request import Request, ProxyHandler, build_opener
from urllib.error import HTTPError

import pytest

pytest.importorskip('playwright')
from playwright.sync_api import sync_playwright  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

from running.preview import create_app  # noqa: E402

PASSWORD = 'Nutrition-Browser-9x!'

# 强制直连（不走系统代理）：契约与系统代理状态解耦（ProxyHandler({})＝无代理）。
DIRECT = build_opener(ProxyHandler({}))


def http_json(base, path, token=None, method='GET', body=None, headers=None):
    req = Request(base + path, method=method)
    if token:
        req.add_header('Authorization', 'Bearer ' + token)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        req.add_header('Content-Type', 'application/json')
    try:
        with DIRECT.open(req, data, timeout=15) as r:
            return r.status, json.loads(r.read().decode()), dict(r.headers)
    except HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw.decode()), dict(e.headers)
        except (UnicodeDecodeError, ValueError):
            return e.code, raw, dict(e.headers)


def test_nutrition_isolation_browser(tmp_path):
    app = create_app(tmp_path / 'data')
    app.config['NUTRITION_ENABLED'] = True
    auth = app.extensions['poserun_auth']
    users = {}
    for name in ('nutrition_a', 'nutrition_b'):
        user, err = auth.register_user(name, PASSWORD, '补给卡同名')
        assert not err
        users[name] = user['id']
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    try:
        tokens = {}
        for name in ('nutrition_a', 'nutrition_b'):
            s, j, _ = http_json(base, '/api/auth/login', method='POST',
                                body={'username': name, 'password': PASSWORD})
            assert s == 200, j
            tokens[name] = j['token']

        # ---- HTTP 边界 ----
        s, _, _ = http_json(base, '/api/running/nutrition')
        assert s == 401, '匿名 401'
        s, ja, _ = http_json(base, '/api/running/nutrition', tokens['nutrition_a'])
        assert s == 200 and ja['enabled'] is True
        assert [c['timing'] for c in ja['cards']] == ['pre', 'during', 'post', 'hydration']
        # A 设偏好：排除麸质 → 跑前面包被过滤
        s, jp, _ = http_json(base, '/api/running/nutrition/pref', tokens['nutrition_a'],
                             method='PUT', body={'allergens_exclude': ['gluten'],
                                                 'diet_pattern': 'omnivore', 'climate_hint': 'temperate'})
        assert s == 200 and jp['pref']['allergens_exclude'] == ['gluten']
        s, ja, _ = http_json(base, '/api/running/nutrition', tokens['nutrition_a'])
        pre_names = [o['name'] for o in ja['cards'][0]['options']]
        assert '面包' not in pre_names, '麸质排除生效'
        assert ja['excluded_options'] >= 1
        # owner 隔离：B 默认偏好（无排除）→ 见全部选项，不受 A 影响
        s, jb, _ = http_json(base, '/api/running/nutrition', tokens['nutrition_b'])
        assert s == 200 and jb['pref']['allergens_exclude'] == []
        pre_b = [o['name'] for o in jb['cards'][0]['options']]
        assert '面包配蜂蜜' in pre_b, 'B 不受 A 偏好影响'
        s, jpb, _ = http_json(base, '/api/running/nutrition/pref', tokens['nutrition_b'])
        assert jpb['pref']['allergens_exclude'] == [], 'B 偏好独立'

        with sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome',
                                        ignore_default_args=['--disable-back-forward-cache'])
            ctx = browser.new_context(viewport={'width': 390, 'height': 844})
            externals = []

            local_api_calls = []   # r31：本地 /api/running 请求序列（断言免发必然 404）

            def route(r):
                if urlsplit(r.request.url).netloc == urlsplit(base).netloc:
                    if r.request.url.startswith(base + '/api/running'):
                        local_api_calls.append(r.request.url)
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

            def wait_panel():
                page.wait_for_function(
                    '() => document.querySelectorAll("#nutritionPanel .nutrition-card").length === 4',
                    timeout=15000)

            # ---- A：真实 DOM 四类时机卡 ----
            resp = page.goto(base + '/nutrition')
            assert resp.status == 200
            login('nutrition_a')
            wait_panel()
            # r31 开态：模块启用＝/api/running/nutrition 请求照发（功能面不回归）
            assert any(u.startswith(base + '/api/running/nutrition') for u in local_api_calls), local_api_calls
            # 导航入口可见（旗标开）
            assert page.evaluate(
                "() => getComputedStyle(document.getElementById('navNutritionItem')).display"
            ) != 'none'
            timings = page.evaluate(
                "() => [...document.querySelectorAll('#nutritionPanel .nutrition-card')]"
                ".map(c => c.getAttribute('data-timing'))")
            assert timings == ['pre', 'during', 'post', 'hydration']
            # 跑前：麸质已排除 → 无面包；过敏原标签展示
            pre_text = page.locator('#nutritionCard-pre').inner_text()
            assert '面包' not in pre_text, '麸质排除在 UI 生效'
            assert '过敏原：' in pre_text
            # 跑后：替换选项＋过敏原标签
            post_text = page.locator('#nutritionCard-post').inner_text()
            assert '可换：' in post_text, '替换选项展示'
            # 引用行含 DOI/PMID；适用条件/停止提示/复核版本
            assert 'DOI 10.1249/MSS.0000000000000852' in page.locator('#nutritionCard-pre').inner_text()
            assert 'PMID 17277604' in page.locator('#nutritionCard-hydration').inner_text()
            assert '适用条件：' in pre_text
            assert '咨询医生或注册营养师' in pre_text
            assert '复核版本：' in pre_text
            # 内容合规：免责声明（不诊断/不开处方）＋页头/饮水卡（无精确升数/无减重处方）
            disc = page.locator('#nutritionPanel .nutrition-disclaimer').inner_text()
            assert '不诊断、不开处方' in disc
            header = page.locator('.card-body p').inner_text()
            assert '不推精确升数' in header and '不做减重处方' in header
            assert '不给精确升数' in page.locator('#nutritionCard-hydration').inner_text()
            # 排除徽标
            assert '已按偏好排除' in page.locator('#nutritionPanel .nutrition-badge').inner_text()

            # ---- 本人偏好面板：复选回显 A 的排除项 ----
            assert page.locator('#nutritionPref').count() == 1
            gluten_checked = page.evaluate(
                "() => [...document.querySelectorAll('#nutritionPref .nutrition-allergen-check')]"
                ".find(c => c.value === 'gluten').checked")
            assert gluten_checked is True, '已排除麸质回显勾选'
            assert page.locator('#nutritionDiet').input_value() == 'omnivore'
            assert page.locator('#nutritionClimate').input_value() == 'temperate'

            # ---- 保存偏好：勾选大豆 → PUT＋刷新（真实 DOM 闭环）----
            page.evaluate(
                "() => { const c = [...document.querySelectorAll('#nutritionPref .nutrition-allergen-check')]"
                ".find(x => x.value === 'soy'); c.checked = true; }")
            page.locator('#nutritionPrefSave').click()
            page.wait_for_function(
                "() => { const s = document.querySelector('#nutritionPrefStatus'); "
                "return s && s.textContent === '偏好已保存'; }", timeout=15000)
            # 偏好已持久化（API 读回）
            s, jpa, _ = http_json(base, '/api/running/nutrition/pref', tokens['nutrition_a'])
            assert set(jpa['pref']['allergens_exclude']) == {'gluten', 'soy'}
            wait_panel()

            # 窄屏无横向溢出；宽屏正常
            assert page.evaluate('document.documentElement.scrollWidth') <= 391
            page.set_viewport_size({'width': 1280, 'height': 900})
            assert page.evaluate('document.documentElement.scrollWidth') <= 1281
            page.set_viewport_size({'width': 390, 'height': 844})

            # 三主题：徽标色来自 token，随主题变化且非空
            badges = []
            for theme in ('clarion', 'nightlab', 'fieldnote'):
                page.evaluate('(t) => document.documentElement.setAttribute("data-theme", t)', theme)
                page.wait_for_timeout(120)
                color = page.evaluate("""() => getComputedStyle(
                    document.querySelector('#nutritionPanel .nutrition-badge')).color""")
                assert color and color != 'none', theme
                badges.append(color)
            assert len(set(badges)) == 3, badges
            page.evaluate('() => document.documentElement.setAttribute("data-theme", "clarion")')

            # 零外部请求（新页面零外链）
            assert externals == [], externals

            # ---- 登出 → 同名 B：默认偏好，见全部选项（owner 隔离）----
            with page.expect_navigation(wait_until='load'):
                page.locator('#navLogoutBtn').evaluate('(e)=>e.click()')
            page.goto(base + '/nutrition')
            login('nutrition_b')
            wait_panel()
            assert '面包' in page.locator('#nutritionCard-pre').inner_text(), 'B 不受 A 偏好影响'
            gluten_b = page.evaluate(
                "() => [...document.querySelectorAll('#nutritionPref .nutrition-allergen-check')]"
                ".find(c => c.value === 'gluten').checked")
            assert gluten_b is False, 'B 偏好独立（无排除）'

            # ---- 旗标关：页面 404、API 404、导航隐藏、其他功能不受影响 ----
            with page.expect_navigation(wait_until='load'):
                page.locator('#navLogoutBtn').evaluate('(e)=>e.click()')
            snapshot = len(local_api_calls)
            app.config['NUTRITION_ENABLED'] = False
            page.goto(base + '/training.html')
            login('nutrition_a')
            resp = page.goto(base + '/nutrition')
            assert resp.status == 404, '旗标关＝页面 404'
            # r31 关态：页面访问不产生 /api/running/nutrition 请求（必然 404 不再发生）
            assert not any(u.startswith(base + '/api/running/nutrition') for u in local_api_calls[snapshot:]), local_api_calls[snapshot:]
            s, j, _ = http_json(base, '/api/auth/login', method='POST',
                                body={'username': 'nutrition_a', 'password': PASSWORD})
            assert s == 200, j
            fresh = j['token']
            s, _, _ = http_json(base, '/api/running/nutrition', fresh)
            assert s == 404
            s, _, _ = http_json(base, '/api/running/nutrition/pref', fresh)
            assert s == 404
            # 导航隐藏（在既有页面上检查）
            page.goto(base + '/training.html')
            page.locator('#authOverlay').wait_for(state='hidden', timeout=15000)
            assert page.evaluate(
                "() => getComputedStyle(document.getElementById('navNutritionItem')).display"
            ) == 'none', '旗标关＝导航隐藏'
            # 其他功能不受影响
            s, _, _ = http_json(base, '/api/running/activities', fresh)
            assert s == 200

            # ---- 恢复旗标：页面回来，读到 A 的过滤卡 ----
            app.config['NUTRITION_ENABLED'] = True
            page.goto(base + '/nutrition')
            page.locator('#authOverlay').wait_for(state='hidden', timeout=15000)
            wait_panel()
            assert '面包' not in page.locator('#nutritionCard-pre').inner_text()
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=10)