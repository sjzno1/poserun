"""Real Chrome: submit synthetic FIT through the existing browser form offline."""
from threading import Thread
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

from running.preview import create_app


def test_fit_subtype_list_detail_reload_and_isolation(tmp_path, synthetic_fit):
    app = create_app(tmp_path)
    password = 'Synthetic-local-only'
    for name in ('subtype_a', 'subtype_b'):
        _, err = app.extensions['poserun_auth'].register_user(name, password, '合成跑者')
        assert not err
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome')

            def login(name, path='/activities.html'):
                ctx = browser.new_context(service_workers='block')
                ctx.route('**/*', lambda r: r.continue_() if urlsplit(r.request.url).netloc == urlsplit(base).netloc else r.abort())
                page = ctx.new_page()
                page.goto(base + path)
                page.locator('#loginUsername').fill(name)
                page.locator('#loginPassword').fill(password)
                page.locator('#loginBtn').click()
                expect(page.locator('#activitiesList')).to_be_visible()
                return page

            def upload(page, raw):
                page.locator('#fitFile').set_input_files({'name': 'synthetic.fit', 'mimeType': 'application/octet-stream', 'buffer': raw})
                with page.expect_response(lambda r: r.url.endswith('/activities/import') and r.request.method == 'POST') as result:
                    page.locator('#fitForm button').click()
                return result.value

            a = login('subtype_a')
            response = upload(a, synthetic_fit(3))
            assert response.status == 201
            aid = response.json()['activity']['id']
            link = a.locator(f'#activitiesList a[href$="#{aid}"]')
            expect(link).to_contain_text('越野跑')
            expect(a.locator('#activityFields')).to_contain_text('越野跑')
            a.reload()
            expect(link).to_contain_text('越野跑')
            expect(a.locator('#activityFields')).to_contain_text('越野跑')

            assert upload(a, synthetic_fit(3)).status == 200
            expect(a.locator('#activitiesList li')).to_have_count(1)
            response = upload(a, synthetic_fit(250, start=1163908000))
            assert response.status == 201
            assert response.json()['activity']['subtype'] is None
            unknown = response.json()['activity']['id']
            no_subtype = a.locator(f'#activitiesList a[href$="#{unknown}"]')
            expect(no_subtype).to_contain_text('running · 5.00 km')
            expect(a.locator('#activityFields dt:text-is("运动") + dd')).to_have_text('running')

            b = login('subtype_b', f'/activities.html#{aid}')
            expect(b.locator('#runningStatus')).to_contain_text('活动不存在')
            expect(b.locator('#activitiesList')).not_to_contain_text('越野跑')
            expect(b.locator('#activityDetail')).to_be_hidden()
            b.goto(base + '/activities.html')
            expect(b.locator('#activitiesList')).to_contain_text('暂无活动')
            assert upload(b, synthetic_fit(3)).status == 201
            expect(b.locator('#activitiesList')).to_contain_text('越野跑')
            expect(b.locator('#activityFields')).to_contain_text('越野跑')
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=10)
        server.server_close()
