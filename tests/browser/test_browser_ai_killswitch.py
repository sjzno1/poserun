# C.2 AI 能力契约实例级急停（POSE_AI_DISABLED）浏览器验收：真实 Chrome 下急停开＋建议旗标开
# → 建议 API/页面 404、侧栏导航入口隐藏、总览 adviceEntry 隐藏（入口不渲染＋路由拒绝，
# 复用 r15 语义）；解除急停 → 入口恢复、页面可用。全程临时 SQLite，零真实网络、零生产接触。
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

PASSWORD = 'AIKill-3w!q'
DIRECT = build_opener(ProxyHandler({}))  # 强制直连，与系统代理状态解耦。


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


def test_ai_killswitch_browser(tmp_path):
    app = create_app(tmp_path / 'data')
    app.config['TRAINING_ADVICE_ENABLED'] = True   # 建议旗标开：证明急停优先于旗标
    auth = app.extensions['poserun_auth']
    user, err = auth.register_user('kill_a', PASSWORD, '急停浏览器测试')
    assert not err
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    try:
        s, j = http_json(base, '/api/auth/login', method='POST',
                         body={'username': 'kill_a', 'password': PASSWORD})
        assert s == 200, j
        token = j['token']

        with sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome',
                                        ignore_default_args=['--disable-back-forward-cache'])
            ctx = browser.new_context(viewport={'width': 390, 'height': 844})

            page = ctx.new_page()

            local_api_calls = []   # r31：本地 /api/running 请求序列（断言免发必然 404）

            def login():
                page.locator('#loginUsername').fill('kill_a')
                page.locator('#loginPassword').fill(PASSWORD)
                with page.expect_navigation(wait_until='load'):
                    page.locator('#loginBtn').click()
                page.locator('#authOverlay').wait_for(state='hidden', timeout=15000)

            def route(r):
                if urlsplit(r.request.url).netloc == urlsplit(base).netloc:
                    if r.request.url.startswith(base + '/api/running'):
                        local_api_calls.append(r.request.url)
                    r.continue_()
                else:
                    r.abort()

            ctx.route('**/*', route)

            # ---- 1. 急停开＋旗标开：API/页面 404，导航与总览入口隐藏 ----
            app.config['POSE_AI_DISABLED'] = True
            s, _ = http_json(base, '/api/running/training-advice?days=90', token)
            assert s == 404, '急停开时建议 API 必须 404（即使旗标开）'

            page.goto(base + '/')
            login()
            # 侧栏入口：建议 API 探针 404 → navAdviceItem 保持隐藏
            assert page.evaluate(
                "() => getComputedStyle(document.getElementById('navAdviceItem')).display") == 'none', \
                '急停开时侧栏训练建议入口必须隐藏'
            # 总览入口：dashboard training_advice_enabled=False → adviceEntry 隐藏
            page.locator('#adviceEntry').wait_for(state='hidden', timeout=15000)
            assert page.evaluate(
                "() => document.getElementById('adviceEntry').hidden") is True
            # r31 关态（急停）：总览页不产生 /api/running/training-advice 请求（必然 404 不再发生）
            assert not any('/training-advice' in u for u in local_api_calls), local_api_calls
            # 路由拒绝：直接访问页面 404
            resp = page.goto(base + '/training-advice')
            assert resp.status == 404

            # ---- 2. 解除急停：入口恢复，页面可用 ----
            app.config['POSE_AI_DISABLED'] = False
            s, _ = http_json(base, '/api/running/training-advice?days=90', token)
            assert s == 200, '解除急停后建议 API 恢复 200（旗标开）'
            # 刷新页面重建会话：applyAuthedUI 重跑建议 API 探针（200 → 侧栏入口显示），
            # rmDashboard 重拉 dashboard（training_advice_enabled=True → adviceEntry 恢复）
            page.goto(base + '/')  # 上一页是 404；返回总览才能重新验证入口。
            page.locator('#authOverlay').wait_for(state='hidden', timeout=15000)
            # 侧栏入口：建议 API 探针 200 → navAdviceItem 显示
            page.wait_for_function(
                "() => { const li = document.getElementById('navAdviceItem'); "
                "return li && getComputedStyle(li).display !== 'none'; }",
                timeout=15000)
            # r31 开态（急停解除）：模块启用＝/api/running/training-advice 请求照发（功能面不回归）
            assert any('/training-advice' in u for u in local_api_calls), local_api_calls
            # 总览入口：dashboard training_advice_enabled=True → adviceEntry 恢复
            # （rmDashboard 异步：dashboard 拉取＋adviceEntry 更新，等其完成）
            page.wait_for_function(
                "() => { const e = document.getElementById('adviceEntry'); "
                "return e && e.hidden === false; }",
                timeout=30000)
            assert page.evaluate(
                "() => document.getElementById('adviceEntry').hidden") is False, \
                '解除急停后总览建议入口必须恢复'
            page.goto(base + '/training-advice')
            page.locator('#authOverlay').wait_for(state='hidden', timeout=15000)
            # 空库：无输入不推断（既有语义）——adviceEmpty 占位显示
            page.locator('#adviceEmpty').wait_for(state='visible', timeout=15000)
            browser.close()
    finally:
        server.shutdown()
