"""Loopback-only redirect round trip with real poseRun authentication."""
from threading import Thread
from urllib.parse import urlsplit, parse_qs, urlencode
from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server
from running.preview import create_app
from running import dida_client


def test_dida_browser_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv('DIDA_SYNC_ENABLED', '1')
    monkeypatch.delenv('GARMIN_KEY_SECRET', raising=False)
    app = create_app(tmp_path)
    app.config.update(DIDA_CLIENT_ID='fixture', DIDA_CLIENT_SECRET='fixture', DIDA_REDIRECT_URI='https://example.test/dida-sync')
    user, err = app.extensions['poserun_auth'].register_user('dida_fixture','Synthetic-local-only','跑者')
    assert not err
    app.extensions['running_store'].save_plan(user['id'], {'days':[{'date':'2026-12-01','text':'轻松跑'}]})
    monkeypatch.setattr(dida_client,'exchange',lambda *args:'offline-fixture')
    sent = []
    monkeypatch.setattr(dida_client,'create',lambda token, payload: sent.append(payload))
    monkeypatch.setattr(dida_client,'revoke',lambda token: None)
    server = make_server('127.0.0.1',0,app,threaded=True)
    thread=Thread(target=server.serve_forever); thread.start()
    base=f'http://127.0.0.1:{server.server_port}'
    try:
        with sync_playwright() as p:
            browser=p.chromium.launch(channel='chrome'); ctx=browser.new_context(); page=ctx.new_page()
            def offline(route):
                url=urlsplit(route.request.url)
                if url.netloc==urlsplit(base).netloc:
                    return route.continue_()
                if url.hostname=='dida365.com' and url.path=='/oauth/authorize':
                    state=parse_qs(url.query)['state'][0]
                    return route.fulfill(status=302,headers={'Location':base+'/dida-sync?'+urlencode({'state':state,'code':'fixture'})})
                route.abort()
            ctx.route('**/*',offline)
            page.goto(base)
            page.locator('#loginUsername').fill('dida_fixture'); page.locator('#loginPassword').fill('Synthetic-local-only'); page.locator('#loginBtn').click()
            page.locator('#didaEntry').click(); page.locator('#connect').click()
            expect(page.locator('#push')).to_be_visible(); assert page.url==base+'/dida-sync' and not sent
            page.locator('[name=date]').fill('2026-12-01'); page.locator('[name=projectId]').fill('fixture-project')
            page.locator('#push button').click(); expect(page.locator('#notice')).to_have_text('已推送')
            page.locator('#push button').click(); expect(page.locator('#notice')).to_contain_text('没有重复创建'); assert len(sent)==1
            page.locator('#disconnect').click(); expect(page.locator('#connect')).to_be_visible(); browser.close()
    finally:
        server.shutdown(); thread.join(); server.server_close()
