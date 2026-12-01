"""P3 佳明后台自动同步 API 层：旗标门控（关＝零行为变化）＋owner-scoped 设置读写＋
手动同步共用冷却/预算的 429 路径＋调度线程仅在注册时旗标开才启动。AGPL-3.0
"""
from datetime import datetime, timedelta, timezone

import pytest

from running.garmin_sync import (
    COOLDOWN_SECONDS, DAILY_BUDGET, perform_sync, SyncBudgetExhausted,
)
from running.key_vault import KeyVault
from test_activities import web

UTC = timezone.utc


class FakeClock:
    def __init__(self, start='2026-11-22T12:00:00+00:00'):
        self.now = datetime.fromisoformat(start)

    def fn(self):
        return self.now

    def advance(self, **kw):
        self.now = self.now + timedelta(**kw)


class CountingClient:
    """模拟 live 客户端：每次 list_activities 计 2 次 HTTP 尝试（token 交换＋活动 GET）。"""

    def __init__(self, key):
        self.key = key
        self.count = None
        self.calls = 0

    def set_count_call(self, fn):
        self.count = fn

    def _c(self):
        if self.count is not None:
            self.count()

    def test_key(self):
        self._c()

    def list_activities(self, **kwargs):
        self.calls += 1
        self._c()
        self._c()
        return [dict(activityId=55, startTimeGMT='2026-11-16 06:00:00',
                     activityType={'typeKey': 'running'}, distance=5000, duration=1800)]


def make_factory(app):
    instances = []

    def factory(key):
        c = CountingClient(key)
        instances.append(c)
        return c

    app.config['GARMIN_CLIENT_FACTORY'] = factory
    return instances


def demo_connect(c, uid, expiry='2027-06-01'):
    r = c.post('/api/running/garmin/connect', json={'mode': 'demo', 'expiry': expiry})
    assert r.status_code == 200, r.get_data(as_text=True)


@pytest.fixture()
def app_env(web, tmp_path, monkeypatch):
    c, uid, app = web
    monkeypatch.setattr(KeyVault, '_master', lambda self: b'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=')
    app.config['GARMIN_AUTO_SYNC_ENABLED'] = True
    store = app.extensions['running_store']
    clock = FakeClock()
    vault = app.extensions['running_garmin_vault']
    return c, uid, app, store, clock, vault





def test_flag_off_zero_behavior(web):
    c, uid, app = web
    assert app.config['GARMIN_AUTO_SYNC_ENABLED'] is False
    assert 'running_autosync' not in app.extensions
    assert c.get('/api/running/garmin/auto-sync').status_code == 404
    assert c.put('/api/running/garmin/auto-sync', json={'auto_enabled': True}).status_code == 404
    demo_connect(c, uid)
    status = c.get('/api/running/garmin').json
    assert 'auto_sync' not in status
    # 手动同步连发不受冷却/预算限制（与 28e7af1 完全一致）
    assert c.post('/api/running/garmin/sync').json['added'] == 1
    assert c.post('/api/running/garmin/sync').json['added'] == 0


def test_scheduler_starts_only_when_flag_on_at_registration(tmp_path):
    from flask import Flask
    from running import register_running
    app = Flask(__name__, static_folder='../../static', static_url_path='')
    register_running(app, data_dir=tmp_path / 'a')
    assert 'running_autosync' not in app.extensions
    app2 = Flask(__name__, static_folder='../../static', static_url_path='')
    app2.config['GARMIN_AUTO_SYNC_ENABLED'] = True
    register_running(app2, data_dir=tmp_path / 'b')
    sched = app2.extensions['running_autosync']
    assert sched._thread is not None and sched._thread.daemon
    sched.stop()
    assert sched._thread is None


def test_manual_sync_flag_on_respects_cooldown(app_env, monkeypatch):
    import running.garmin_sync as gs
    c, uid, app, store, clock, vault = app_env
    monkeypatch.setattr(gs, 'utcnow', clock.fn)
    demo_connect(c, uid)
    r = c.post('/api/running/garmin/sync')
    assert r.status_code == 200 and r.json['added'] == 1
    r = c.post('/api/running/garmin/sync')
    assert r.status_code == 429 and r.json['error'] == '同步冷却中，请稍后再试'
    clock.advance(seconds=COOLDOWN_SECONDS + 1)
    r = c.post('/api/running/garmin/sync')
    assert r.status_code == 200 and r.json['added'] == 0  # 幂等：无重复


def test_budget_per_http_attempt_and_day_reset(app_env, caplog, monkeypatch):
    import running.garmin_sync as gs
    c, uid, app, store, clock, vault = app_env
    monkeypatch.setattr(gs, 'utcnow', clock.fn)
    secret = 'SYNTHETIC-LIVE-KEY-NOT-A-CREDENTIAL'
    app.config['GARMIN_LIVE_ENABLED'] = True
    instances = make_factory(app)
    r = c.post('/api/running/garmin/connect',
               json={'mode': 'live', 'key': secret, 'expiry': '2027-06-01'})
    assert r.status_code == 200
    # 预置预算 98（connect 会清空 sync_state，故用 upsert 补行）：本次同步 2 次 HTTP 尝试 → 100
    with store.conn() as conn:
        conn.execute("INSERT INTO sync_state (user_id,budget_day,budget_used) VALUES (?,?,98) "
                     "ON CONFLICT(user_id) DO UPDATE SET budget_day=excluded.budget_day, "
                     "budget_used=excluded.budget_used",
                     (uid[0], clock.now.date().isoformat()))
    result = perform_sync(app, store, uid[0], vault, enforce=True, now=clock.now)
    assert result == {'added': 1, 'received': 1}
    with store.conn() as conn:
        st = conn.execute('SELECT budget_used FROM sync_state WHERE user_id=?', (uid[0],)).fetchone()
    assert st['budget_used'] == DAILY_BUDGET
    # 过冷却后再试：预算耗尽，不再发起任何 HTTP（instances[-1]＝本次同步的客户端；[0] 是 connect 的）
    clock.advance(seconds=COOLDOWN_SECONDS + 1)
    sync_client = instances[-1]
    assert sync_client.calls == 1
    with pytest.raises(SyncBudgetExhausted):
        perform_sync(app, store, uid[0], vault, enforce=True, now=clock.now)
    assert sync_client.calls == 1
    # 手动 API 同样被预算挡住
    r = c.post('/api/running/garmin/sync')
    assert r.status_code == 429 and '预算' in r.json['error']
    # 跨 UTC 日归零
    clock.advance(days=1)
    result = perform_sync(app, store, uid[0], vault, enforce=True, now=clock.now)
    assert result['added'] == 0  # 幂等零重复
    with store.conn() as conn:
        st = conn.execute('SELECT budget_day, budget_used FROM sync_state WHERE user_id=?', (uid[0],)).fetchone()
    assert st['budget_day'] == clock.now.date().isoformat() and st['budget_used'] == 2
    assert secret not in caplog.text
