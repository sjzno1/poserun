"""仅使用隔离的 demo 客户端；不需要任何佳明凭证。"""
from datetime import date, timedelta

import pytest

from running import garmin_sync as gs
from running.garmin_ledger import ledger_view
from test_activities import web

URL = '/api/running/garmin'


@pytest.fixture()
def ledger(web):
    client, owner, app = web
    app.config['POSE_GARMIN_LEDGER_ENABLED'] = True
    expiry = (date.today() + timedelta(days=30)).isoformat()
    assert client.post(URL + '/connect', json=dict(mode='demo', expiry=expiry)).status_code == 200
    return client, owner, app, app.extensions['running_store']


def test_manual_then_auto_and_disconnect(ledger):
    c, owner, app, store = ledger
    assert c.post(URL + '/sync').json['added'] == 1
    assert c.get(URL).json['sync_ledger']['latest']['trigger_kind'] == 'manual'
    app.config['GARMIN_AUTO_SYNC_ENABLED'] = True
    with store.conn() as db:
        db.execute('UPDATE sync_state SET auto_enabled=1,last_run_at=NULL')
    gs.AutoSyncScheduler(app, store, None, app.extensions['running_garmin_vault']).run_tick()
    data = c.get(URL).json['sync_ledger']
    run = data['latest']
    assert run['trigger_kind'] == 'auto' and run['status'] == 'ok'
    assert run['received'] == run['duplicate'] == 1 and run['imported'] == 0
    assert run['started_at'] <= run['finished_at'] == data['last_success_at']
    assert c.post(URL + '/sync').status_code == 429
    with store.conn() as db:
        assert db.execute('SELECT COUNT(*) FROM garmin_sync_runs').fetchone()[0] == 2
    owner[0] = None
    assert c.get(URL).status_code == 401
    owner[0] = 2
    assert 'sync_ledger' not in c.get(URL).json
    assert ledger_view(store, 2, None)['latest'] is None
    owner[0] = 1
    assert c.delete(URL).status_code == 200
    assert ledger_view(store, 1, None)['latest'] is None


def test_partial_and_safe_categories(ledger, monkeypatch):
    c, _, _, store = ledger
    row = gs.DemoGarminClient().list_activities()[0]
    secret = 'https://secret.invalid/path?token=private'
    monkeypatch.setattr(gs.DemoGarminClient, 'list_activities',
                        lambda self, **kw: [row, row, {'startTimeGMT': secret}, row])
    assert c.post(URL + '/sync').status_code == 502
    run = c.get(URL).json['sync_ledger']['latest']
    assert [run[k] for k in ('received','imported','duplicate','failed','skipped')] == [4,1,1,1,1]
    assert run['error_category'] == 'format' and run['status'] == 'error'
    with store.conn() as db:
        assert 'secret' not in repr(tuple(db.execute('SELECT * FROM garmin_sync_runs').fetchone()))
    monkeypatch.setattr(gs.DemoGarminClient, 'list_activities', lambda self, **kw: [])
    assert c.post(URL + '/sync').status_code == 200
    view = c.get(URL).json['sync_ledger']
    assert view['latest']['received'] == 0 and view['error_category'] == 'format'


def test_mid_page_budget_and_lazy_utc_reset(ledger, monkeypatch):
    c, _, app, store = ledger
    app.config['GARMIN_AUTO_SYNC_ENABLED'] = True
    def pages(self, start, limit):
        if start:
            raise gs.SyncBudgetExhausted()
        return [{}] * limit
    monkeypatch.setattr(gs.DemoGarminClient, 'list_activities', pages)
    assert c.post(URL + '/sync').status_code == 429
    run = c.get(URL).json['sync_ledger']['latest']
    assert run['received'] == run['skipped'] == 5 and run['error_category'] == 'budget'
    today = gs.utcnow().date()
    for day, expected in [(today, 20), (today - timedelta(days=1), 100)]:
        with store.conn() as db:
            db.execute('INSERT OR REPLACE INTO sync_state(user_id,budget_day,budget_used) VALUES(1,?,80)',
                       (day.isoformat(),))
        assert c.get(URL).json['sync_ledger']['budget_remaining'] == expected
        with store.conn() as db:
            assert db.execute('SELECT budget_day FROM sync_state').fetchone()[0] == day.isoformat()
