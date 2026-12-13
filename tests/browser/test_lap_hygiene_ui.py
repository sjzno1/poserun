"""活动详情页：真实 Chromium、登录态、真实 detail API，不访问外网。"""
import json
import secrets
from threading import Thread
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

from running.preview import create_app


@pytest.mark.parametrize('on', [False, True], ids=['off', 'on'])
def test_lap_hygiene_detail_dom(tmp_path, monkeypatch, on):
    monkeypatch.setenv('LAPS_IMPORT_ENABLED', '1')
    monkeypatch.setenv('LAP_HYGIENE_ENABLED', str(int(on)))
    app = create_app(tmp_path)
    auth = app.extensions['poserun_auth']
    user, err = auth.register_user('lap_browser', secrets.token_urlsafe(24), 'Lap fixture')
    assert not err
    token = auth.create_token(user)
    row, _ = app.extensions['running_store'].add(user['id'], dict(
        start_time='2026-01-01T00:00:00Z', sport='running', source='fit'), laps=[
        dict(lap_index=i, distance_m=d, duration_s=30) for i, d in enumerate((0, 19, 20, 200))])
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True); thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel='chrome')
            ctx = browser.new_context(service_workers='block')
            ctx.route('**/*', lambda r: r.continue_() if urlsplit(r.request.url).netloc == urlsplit(base).netloc else r.abort())
            ctx.add_init_script('localStorage.setItem("poserun_token", '+json.dumps(token)+')')
            page = ctx.new_page(); page.goto(f"{base}/activities.html#{row['id']}")
            panel = page.locator('#activityLaps'); caption = panel.locator('caption')
            expect(caption).to_contain_text('4 圈')
            expect(panel.locator('td:nth-child(5)').filter(has_text='可疑')).to_have_count(int(on))
            expect(panel.locator('.rm-lap-short')).to_have_count(int(on))
            expect(panel.locator('details')).to_have_count(int(on))
            if on:
                expect(caption).to_contain_text('折叠 2 段无位移')
                panel.locator('summary').click()
                expect(panel.locator('details[open] tbody tr')).to_have_count(2)
            else:
                expect(caption).not_to_contain_text('折叠')
                expect(panel.locator('tbody tr')).to_have_count(4)
            browser.close()
    finally:
        server.shutdown(); thread.join(); server.server_close()
