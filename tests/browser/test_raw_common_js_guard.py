"""r31c 回归护栏：原始 static/common.js（不经 /common.js 服务端替换钩子）必须可加载并跑完初始化。

背景：r31b 曾在 common.js 注入裸标识符占位符 __RM_CAP_*__，仅 app.py 的 /common.js 路由
会替换；而 running/preview.py（真实在用的 preview 部署入口）以 static_url_path='' 直发
静态文件，拿到的 common.js 含未替换裸标识符 → 运行期 ReferenceError → buildShell 从注入
点中断 → 认证卡片留在 DOM 但可见性/焦点接线没跑完 → 浏览器套件 60/60 全灭。
本用例直接以 preview 装配路径（原始静态文件）加载页面，断言：
  1) 页面无未捕获异常（window.__rmUncaught 为空）；
  2) 登录表单可见（buildShell 完整跑完，遮罩已显示）。
node --check 抓不到裸标识符（合法语法，仅运行期 ReferenceError），本用例是真正的可执行性判据。
AGPL-3.0"""
from playwright.sync_api import sync_playwright, expect
from threading import Thread
from urllib.parse import urlsplit
from werkzeug.serving import make_server
from running.preview import create_app

PASSWORD = 'Synthetic-local-only'


def serve(app):
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever); thread.start()
    return server, thread, f'http://127.0.0.1:{server.server_port}'


def test_raw_common_js_runs_to_completion_without_server_hook(tmp_path):
    """原始 common.js（preview 直发，无替换钩子）：无未捕获异常＋登录表单可见。"""
    app = create_app(tmp_path)
    user, err = app.extensions['poserun_auth'].register_user('guard_a', PASSWORD, '护栏跑者')
    assert not err
    server, thread, base = serve(app)
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome',
                                        ignore_default_args=['--disable-back-forward-cache'])
            ctx = browser.new_context(viewport={'width': 390, 'height': 844})
            ctx.route('**/*', lambda r: r.continue_() if urlsplit(r.request.url).netloc == urlsplit(base).netloc else r.abort())
            page = ctx.new_page()
            # 捕获未捕获异常（含脚本顶层 ReferenceError）
            page.add_init_script(
                'window.__rmUncaught=[];'
                'window.addEventListener("error",e=>window.__rmUncaught.push(String(e.message||e.error)));')
            resp = page.goto(base + '/activities.html')
            assert resp.status == 200
            page.wait_for_timeout(500)  # 给脚本顶层执行留时间（initApp 同步跑完）
            uncaught = page.evaluate('window.__rmUncaught')
            assert uncaught == [], f'原始 common.js 有未捕获异常: {uncaught}'
            # buildShell 完整跑完：认证遮罩已显示、登录表单可见
            expect(page.locator('#loginUsername')).to_be_visible()
            expect(page.locator('#loginPassword')).to_be_visible()
            expect(page.locator('#appSidebar')).to_have_count(1)
            # 功能面：登录可用（遮罩接线完整）
            page.locator('#loginUsername').fill('guard_a')
            page.locator('#loginPassword').fill(PASSWORD)
            with page.expect_navigation(wait_until='load'):
                page.locator('#loginBtn').click()
            page.locator('#authOverlay').wait_for(state='hidden', timeout=15000)
            browser.close()
    finally:
        server.shutdown(); thread.join(); server.server_close()
