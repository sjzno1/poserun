"""Offline China OpenAPI contract and owner/session/idempotency tests."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from urllib.parse import urlsplit, parse_qs

import pytest
from flask import Flask, g, request
from running import register_running, dida_client as remote
from running.dida_sync import purge

PREFIX = '/api/running/dida/'
DAY = '2026-12-01'
PUSH = {'date': DAY, 'projectId': 'my-list'}


def make(path, enabled):
    app = Flask(__name__)
    app.config.update(TESTING=True, DIDA_SYNC_ENABLED=enabled, DIDA_CLIENT_ID='test-id',
                      DIDA_CLIENT_SECRET='test-secret', DIDA_REDIRECT_URI='https://example.test/dida-sync')
    @app.before_request
    def login():
        owner = {'Bearer A': 1, 'Bearer B': 2, 'Bearer A2': 1}.get(request.headers.get('Authorization'))
        if owner:
            g.current_user = {'id': owner}
    register_running(app, path)
    return app


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.delenv('GARMIN_KEY_SECRET', raising=False)
    def unexpected(*a, **kw):
        pytest.fail('unexpected network transport')
    monkeypatch.setattr(remote, 'HTTPSConnection', unexpected)
    return make(tmp_path, True)


def post(app, path, body=None, login='A'):
    return app.test_client().post(PREFIX + path, json=body or {}, headers={'Authorization': 'Bearer ' + login})


def start(app):
    target = urlsplit(post(app, 'connect').json['url'])
    assert target.netloc == 'dida365.com' and target.path == '/oauth/authorize'
    query = parse_qs(target.query)
    assert query['scope'] == ['tasks:write'] and 'test-secret' not in target.query
    return {'state': query['state'][0], 'code': 'fake-code'}


def linked(app, monkeypatch):
    monkeypatch.setattr(remote, 'exchange', lambda *a: 'offline-token')
    assert post(app, 'callback', start(app)).json == {'connected': True}
    app.extensions['running_store'].save_plan(1, {'days': [{'date': DAY, 'text': '轻松跑 4 公里'}]})


def test_off(tmp_path):
    app = make(tmp_path, False)
    c = app.test_client()
    assert c.get('/dida-sync').status_code == c.get(PREFIX+'status').status_code == 404
    assert 'dida_sync_enabled' not in c.get('/api/running/dashboard', headers={'Authorization': 'Bearer A'}).json
    with app.extensions['running_store'].conn() as db:
        assert not db.execute("SELECT name FROM sqlite_master WHERE name LIKE 'dida_%'").fetchall()


def test_state(app, monkeypatch):
    assert post(app, 'connect', login='invalid').status_code == 401
    token = start(app)
    for account in ('B', 'A2'):
        assert post(app, 'callback', token, account).status_code == 400
    with app.extensions['running_store'].conn() as c:
        c.execute('UPDATE dida_state SET expires=0')
    assert post(app, 'callback', token).status_code == 400
    token = start(app)
    assert post(app, 'callback', dict(token, code=None)).status_code == 400
    assert post(app, 'callback', token).status_code == 400
    token = start(app)
    monkeypatch.setattr(remote, 'exchange', lambda *a: 'offline-token')
    assert post(app, 'callback', token).status_code == 200
    assert post(app, 'callback', token).status_code == 400
    assert b'offline-token' not in app.extensions['running_store'].path.read_bytes()


def test_concurrent_date(app, monkeypatch):
    linked(app, monkeypatch)
    calls, entered, release = [], Event(), Event()
    def create(token, task):
        calls.append((token, task)); entered.set(); assert release.wait(5)
    monkeypatch.setattr(remote, 'create', create)
    assert post(app, 'push', dict(PUSH, user_id=1), 'B').status_code == 404
    with ThreadPoolExecutor(1) as pool:
        work = pool.submit(post, app, 'push', PUSH)
        try:
            assert entered.wait(5)
            assert post(app, 'push', PUSH).status_code == 409
        finally:
            release.set()
        assert work.result().json['status'] == 'sent'
    assert post(app, 'push', PUSH).json['status'] == 'already_sent'
    assert calls == [('offline-token', dict(title='训练计划 · 轻松跑 4 公里', projectId='my-list',
                    isAllDay=True, timeZone='Asia/Shanghai', startDate=DAY+'T00:00:00+0800', dueDate=DAY+'T00:00:00+0800'))]


def test_uncertain_survives_restart_disconnect_and_purge(app, tmp_path, monkeypatch):
    linked(app, monkeypatch)
    calls = []
    def uncertain(*args):
        calls.append(1); raise remote.DidaError('sensitive detail')
    monkeypatch.setattr(remote, 'create', uncertain)
    res = post(app, 'push', PUSH)
    assert res.status_code == 502 and b'sensitive' not in res.data
    app = make(tmp_path, True)
    assert post(app, 'push', PUSH).status_code == 409 and calls == [1]
    monkeypatch.setattr(remote, 'revoke', uncertain)
    assert post(app, 'disconnect').status_code == 502
    seen = []
    monkeypatch.setattr(remote, 'revoke', seen.append)
    assert post(app, 'disconnect').json == {'connected': False} and seen == ['offline-token']
    store = make(tmp_path, False).extensions['running_store']
    with store.conn() as c:
        assert c.execute('SELECT COUNT(*) FROM dida_push').fetchone()[0] == 1
        purge(c, 1)
        assert not c.execute('SELECT * FROM dida_push').fetchall()


def test_wire(monkeypatch):
    calls = []
    def record(*args, **kw):
        calls.append(args); return {'access_token': 'fixture'}
    monkeypatch.setattr(remote, 'post', record)
    assert remote.exchange('test-id','test-secret','https://example.test/dida-sync','fake-code') == 'fixture'
    remote.create('fixture', {'title':'local'}); remote.revoke('fixture')
    assert [(a[0],a[1]) for a in calls] == [('dida365.com','/oauth/token'),('api.dida365.com','/open/v1/task'),('api.dida365.com','/oauth/revoke')]
    assert calls[0][3]['Authorization'].startswith('Basic ') and 'client_secret' not in calls[0][2]
    assert calls[1][3]['Authorization'] == 'Bearer fixture'
    assert calls[2][3]['Content-Type'].startswith('multipart/form-data;') and 'name="token"' in calls[2][2]
