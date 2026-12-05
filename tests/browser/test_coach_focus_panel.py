from datetime import datetime, timedelta
from threading import Thread
from zoneinfo import ZoneInfo

import pytest
from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server
from running.preview import create_app


@pytest.mark.parametrize('enabled', [False, True])
def test_weekly_focus_panel(tmp_path, enabled):
    app = create_app(tmp_path)
    app.config.update(TRAINING_ADVICE_ENABLED=True, COACH_RULES_ENABLED=enabled)
    auth = app.extensions['poserun_auth']
    user, error = auth.register_user('coach_fixture', 'Coach-fixture-8!', 'fixture')
    assert not error
    token = app.test_client().post('/api/auth/login', json={'username': 'coach_fixture',
        'password': 'Coach-fixture-8!'}).get_json()['token']
    today = datetime.now(ZoneInfo('Asia/Shanghai')).date()
    monday = today - timedelta(days=today.weekday())
    with app.extensions['running_store'].conn() as db:
        for days, meters in [(14, 10000), (7, 12000)]:
            db.execute('''INSERT INTO activities(user_id,start_time,sport,distance_m,source,imported_at)
                          VALUES (?,?,'running',?,'manual','2026-01-01')''',
                       (user['id'], str(monday-timedelta(days=days))+'T12:00:00+00:00', meters))
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever); thread.start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel='chrome')
            page = browser.new_page()
            page.add_init_script(f"localStorage.setItem('poserun_token', '{token}')")
            seen = []
            page.on('request', lambda req: seen.append(req.url))
            page.goto(f'http://127.0.0.1:{server.server_port}/training-advice')
            expect(page.locator('#adviceMeta')).to_contain_text('advice-rules-1')
            if enabled:
                expect(page.locator('#coachPanel')).to_be_visible()
                page.locator('#coachPoints summary').click()
                expect(page.locator('#coachPoints')).to_contain_text('12000 米')
                expect(page.locator('#coachPoints')).to_contain_text('缩短下一次长跑')
                page.locator('#coachLimit').fill('20'); page.locator('#coachLimit').press('Tab')
                expect(page.locator('#coachPoints')).to_contain_text('未触发')
                page.reload(); expect(page.locator('#coachLimit')).to_have_value('20')
            else:
                expect(page.locator('#coachPanel')).to_have_count(0)
            assert any('weekly_pct=' in url for url in seen) == enabled
    finally:
        server.shutdown(); thread.join(); server.server_close()