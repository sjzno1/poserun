from threading import Thread
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server
from running.preview import create_app


def test_p2_navigation(tmp_path):
    import os
    # r30：page cookie 收进 PAGE_PREF_OWNER_HINT_ENABLED 门（默认关），
    # 本测试验证 P2 开关的 owner opt-out 页面 404 行为，需显式开启 cookie。
    os.environ['PAGE_PREF_OWNER_HINT_ENABLED'] = '1'
    try:
        app=create_app(tmp_path)
    finally:
        os.environ.pop('PAGE_PREF_OWNER_HINT_ENABLED', None)
    app.config.update(TRACK_MAP_ENABLED=True,ZONES_ENABLED=True,TRAINING_PLAN_ENABLED=True)
    auth=app.extensions['poserun_auth']; user,err=auth.register_user('browser_p2','Test-Run-89!','测试'); assert not err
    server=make_server('127.0.0.1',0,app,threaded=True); thread=Thread(target=server.serve_forever); thread.start()
    base=f'http://127.0.0.1:{server.server_port}'
    try:
        with sync_playwright() as p:
            browser=p.chromium.launch(channel='chrome'); ctx=browser.new_context()
            ctx.route('**/*',lambda r:r.continue_() if urlsplit(r.request.url).netloc==urlsplit(base).netloc else r.abort())
            page=ctx.new_page(); page.goto(base+'/settings.html'); page.locator('#loginUsername').fill('browser_p2'); page.locator('#loginPassword').fill('Test-Run-89!'); page.locator('#loginBtn').click()
            for label in ('心率与配速区间','活动轨迹','训练计划草案'):
                box=page.get_by_role('checkbox',name=label); expect(box).to_be_checked()
                with page.expect_response(lambda r:'/modules/' in r.url and r.request.method=='PUT') as saved:
                    box.uncheck()
                assert saved.value.status==200
            for path in ('/activity-track','/activity-zones'):
                assert page.goto(base+path).status==404
            with page.expect_response(lambda r:'/api/running/dashboard' in r.url): page.goto(base+'/')
            for ident in ('trackEntry','zonesEntry'): expect(page.locator('#'+ident)).to_be_hidden()
            page.goto(base+'/settings.html')
            for label in ('心率与配速区间','活动轨迹','训练计划草案'): expect(page.get_by_role('checkbox',name=label)).not_to_be_checked()
            browser.close()
    finally:
        server.shutdown(); thread.join(); server.server_close()