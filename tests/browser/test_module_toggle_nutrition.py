# C.3 模块开关第二批（营养＋视频库）浏览器验收：真实 Chrome 下 owner 关闭模块 →
# 页面 200（env 开）+ API 404 → 明确不可用提示（非空壳）、导航隐藏、设置页开关取消勾选；
# 重开 → 面板恢复＋导航恢复＋数据保留。全程临时 SQLite，零真实网络、零生产接触。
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

PASSWORD = 'ModToggle-9x!'
DIRECT = build_opener(ProxyHandler({}))  # 强制直连，与系统代理状态解耦。

MODULES = [
    ('nutrition', '补给与饮水卡', '/api/running/nutrition', '/nutrition', 'navNutritionItem'),
    ('video_library', '视频库', '/api/running/videos', '/videos', 'navVideosItem'),
]


def http_json(base, path, token=None, method='GET', body=None):
    req = Request(base + path, method=method)
    if token:
        req.add_header('Authorization', 'Bearer ' + token)
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        req.add_header('Content-Type', 'application/json')
    try:
        with DIRECT.open(req, data, timeout=15) as r:
            return r.status, json.loads(r.read().decode())
    except HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw.decode())
        except (UnicodeDecodeError, ValueError):
            return e.code, raw


def _wait_modules(page):
    """等待设置页模块开关渲染完成。"""
    page.wait_for_function(
        "() => { const c = document.getElementById('moduleControls'); "
        "return c && c.children.length >= 2; }", timeout=30000)


def _toggle_module(page, label):
    """聚焦指定模块的 checkbox 并用真实键盘 Space 切换。"""
    page.wait_for_function(
        f"() => {{ const box = [...document.querySelectorAll('#moduleControls input[type=checkbox]')]"
        f".find(b => b.parentElement.textContent.includes('{label}')); "
        f"return box !== undefined; }}", timeout=15000)
    page.evaluate(
        f"() => {{ const box = [...document.querySelectorAll('#moduleControls input[type=checkbox]')]"
        f".find(b => b.parentElement.textContent.includes('{label}')); "
        f"box.focus(); }}")
    page.keyboard.press('Space')
    page.wait_for_function(
        "() => { const s = document.getElementById('moduleStatus'); "
        "return s && s.textContent.includes('已关闭'); }", timeout=15000)


def test_module_toggle_browser(tmp_path):
    app = create_app(tmp_path / 'data')
    app.config['NUTRITION_ENABLED'] = True
    app.config['VIDEO_LIBRARY_ENABLED'] = True
    auth = app.extensions['poserun_auth']
    user, err = auth.register_user('mod_a', PASSWORD, '模块开关测试')
    assert not err
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    try:
        s, j = http_json(base, '/api/auth/login', method='POST',
                         body={'username': 'mod_a', 'password': PASSWORD})
        assert s == 200, j
        token = j['token']
        # 设置营养偏好（数据保留验证用）
        s, j = http_json(base, '/api/running/nutrition/pref', token, method='PUT',
                         body={'allergens_exclude': ['gluten'], 'diet_pattern': 'omnivore',
                               'climate_hint': 'temperate'})
        assert s == 200, j

        with sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome',
                                        ignore_default_args=['--disable-back-forward-cache'])
            ctx = browser.new_context(viewport={'width': 390, 'height': 844})
            # 阻断外部请求（font-awesome CDN 等），避免阻塞页面加载
            def _route(r):
                if urlsplit(r.request.url).netloc == urlsplit(base).netloc:
                    r.continue_()
                else:
                    r.abort()
            ctx.route('**/*', _route)
            page = ctx.new_page()

            def login():
                page.locator('#loginUsername').fill('mod_a')
                page.locator('#loginPassword').fill(PASSWORD)
                with page.expect_navigation(wait_until='load'):
                    page.locator('#loginBtn').click()
                page.locator('#authOverlay').wait_for(state='hidden', timeout=15000)

            # ---- 1. 登录设置页，确认模块开关可见 ----
            page.goto(base + '/settings.html')
            login()
            _wait_modules(page)
            labels = page.evaluate(
                "() => [...document.querySelectorAll('#moduleControls label')].map(l => l.textContent)")
            for _, label, *_ in MODULES:
                assert any(label in l for l in labels), f'设置页应有{label}模块开关'

            # ---- 2. 导航入口可见（模块开）+ API 200 + 页面 200 ----
            # 导航项默认 display:none，applyAuthedUI 中 API 探针 200 后才显示
            for key, label, api, page_path, nav_id in MODULES:
                page.wait_for_function(
                    f"() => getComputedStyle(document.getElementById('{nav_id}')).display !== 'none'",
                    timeout=15000)
                s, _ = http_json(base, api, token)
                assert s == 200, f'{api} 模块开时应 200'
                resp = page.goto(base + page_path)
                assert resp.status == 200, f'{page_path} env 开时应 200'

            # ---- 3. 用真实键盘 Space 关闭两模块，验证 API 404 + 页面明确拒绝 + 导航隐藏 ----
            for key, label, api, page_path, nav_id in MODULES:
                page.goto(base + '/settings.html')
                page.locator('#authOverlay').wait_for(state='hidden', timeout=15000)
                _wait_modules(page)
                _toggle_module(page, label)
                # API 404（owner 关闭）
                s, _ = http_json(base, api, token)
                assert s == 404, f'owner 关闭后 {api} 应 404'
                # 页面 200（env 开）+ 明确不可用提示（非空壳）
                resp = page.goto(base + page_path)
                assert resp.status == 200, f'{page_path} env 开时应 200（即使 owner 关闭）'
                page.wait_for_function(
                    "() => document.getElementById('moduleUnavailable') !== null", timeout=15000)
                msg = page.evaluate("() => document.getElementById('moduleUnavailable').textContent")
                assert label in msg and '不可用' in msg, f'不可用提示应含"{label}"和"不可用"，实际: {msg}'
                # 导航隐藏
                page.goto(base + '/settings.html')
                page.locator('#authOverlay').wait_for(state='hidden', timeout=15000)
                page.wait_for_function(
                    f"() => getComputedStyle(document.getElementById('{nav_id}')).display === 'none'",
                    timeout=15000)
                _wait_modules(page)

            # ---- 4. 设置页 checkbox 未勾选（两模块）----
            boxes = page.evaluate(
                "() => [...document.querySelectorAll('#moduleControls input[type=checkbox]')]"
                ".map(b => ({text: b.parentElement.textContent, checked: b.checked}))")
            for _, label, *_ in MODULES:
                box = next(b for b in boxes if label in b['text'])
                assert box['checked'] is False, f'{label} 关闭后应未勾选'

            # ---- 5. 重开两模块，验证数据保留 + API 恢复 + 面板恢复 + 导航恢复 ----
            for key, label, api, page_path, nav_id in MODULES:
                s, j = http_json(base, f'/api/running/modules/{key}', token,
                                 method='PUT', body={'enabled': True})
                assert s == 200, j
            # 偏好数据保留
            s, j = http_json(base, '/api/running/nutrition/pref', token)
            assert s == 200 and j['pref']['allergens_exclude'] == ['gluten'], '偏好数据应保留'
            # API 恢复 + 面板恢复（不可用提示消失）
            for key, label, api, page_path, nav_id in MODULES:
                s, _ = http_json(base, api, token)
                assert s == 200, f'{api} 重开后应 200'
                resp = page.goto(base + page_path)
                assert resp.status == 200
                page.wait_for_function(
                    "() => document.getElementById('moduleUnavailable') === null", timeout=15000)
            # 导航恢复
            page.goto(base + '/settings.html')
            page.locator('#authOverlay').wait_for(state='hidden', timeout=15000)
            for key, label, api, page_path, nav_id in MODULES:
                page.wait_for_function(
                    f"() => getComputedStyle(document.getElementById('{nav_id}')).display !== 'none'",
                    timeout=15000)

            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=10)
