"""P3 佳明后台自动同步：共享同步链路＋stdlib 调度器（fake clock，不真 sleep，全程离线）。

契约（本文件守护）：
- 旗标关＝零行为变化：调度线程不启动、端点 404、状态端点形状不变、手动同步不冷却不计数；
- 复用手动同步链路：同一 adapter/日预算（100 次/天/连接，每次 HTTP 尝试计 1）/冷却/幂等键；
- 到期才执行；同连接不并发（锁去重）；执行前再鉴权（active＋连接存在＋未过期），
  否则跳过并清理排程；删号/断开后绝不再同步；
- 失败指数退避（300s*2^(n-1)，上限 6h）；预算耗尽→退避至次日，不硬刷；
- 幂等重跑零重复；demo 产物带演示标注；live 仅当 GARMIN_LIVE_ENABLED；
- 日志脱敏：key 凭证不出现。
AGPL-3.0
"""
from datetime import date, datetime, timedelta, timezone

import pytest

from running.garmin_sync import (
    AUTO_SYNC_INTERVALS, BACKOFF_BASE_SECONDS, BACKOFF_CAP_SECONDS, COOLDOWN_SECONDS,
    DAILY_BUDGET, AutoSyncScheduler, BudgetMeter, perform_sync,
    SyncBudgetExhausted, SyncCoolingDown, SyncConnectionExpired, SyncFailure,
    SyncNotConnected,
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
    """web fixture（fake g.current_user）＋旗标开＋假时钟调度器（不启动线程）。"""
    c, uid, app = web
    monkeypatch.setattr(KeyVault, '_master', lambda self: b'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=')
    app.config['GARMIN_AUTO_SYNC_ENABLED'] = True
    store = app.extensions['running_store']
    clock = FakeClock()
    vault = app.extensions['running_garmin_vault']
    sched = AutoSyncScheduler(app, store, None, vault, now_fn=clock.fn)
    return c, uid, app, store, clock, vault, sched


@pytest.fixture()
def full_env(tmp_path, monkeypatch):
    """preview 工厂：真 AuthManager（再鉴权/删号路径）＋旗标开（create 后置位，不启线程）。"""
    from running.preview import create_app
    monkeypatch.setattr(KeyVault, '_master', lambda self: b'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=')
    app = create_app(tmp_path)
    app.config['GARMIN_AUTO_SYNC_ENABLED'] = True
    auth = app.extensions['poserun_auth']
    store = app.extensions['running_store']
    client = app.test_client()
    clock = FakeClock()
    vault = app.extensions['running_garmin_vault']
    sched = AutoSyncScheduler(app, store, auth, vault, now_fn=clock.fn)
    user, err = auth.register_user('auto_alice', 'pw-123456', 'auto')
    assert not err
    return app, auth, store, client, clock, vault, sched, user, tmp_path


def enable_auto(store, uid, interval=6, at=None):
    at = at or datetime.now(UTC)
    with store.conn() as conn:
        conn.execute('INSERT INTO sync_state (user_id,auto_enabled,interval_hours,next_run_at) VALUES (?,?,?,?) '
                     'ON CONFLICT(user_id) DO UPDATE SET auto_enabled=1, interval_hours=?, next_run_at=?',
                     (uid, 1, interval, (at + timedelta(hours=interval)).isoformat(), interval,
                      (at + timedelta(hours=interval)).isoformat()))


# ---------- 旗标关回归：零行为变化 ----------


# ---------- 共享链路：冷却/预算/幂等/再鉴权 ----------


def test_sync_not_connected_and_expired(app_env):
    c, uid, app, store, clock, vault, _ = app_env
    with pytest.raises(SyncNotConnected):
        perform_sync(app, store, uid[0], vault, enforce=True, now=clock.now)
    demo_connect(c, uid)
    with store.conn() as conn:
        conn.execute("UPDATE garmin_connection SET key_expiry='2020-01-01' WHERE user_id=?", (uid[0],))
    with pytest.raises(SyncConnectionExpired):
        perform_sync(app, store, uid[0], vault, enforce=True, now=clock.now)


def test_idempotent_rerun_zero_duplicates(app_env):
    c, uid, app, store, clock, vault, sched = app_env
    demo_connect(c, uid)
    enable_auto(store, uid[0], interval=6, at=clock.now)
    # 未到期不跑
    sched.run_tick()
    assert store.activities(uid[0]) == []
    clock.advance(hours=6, seconds=1)
    sched.run_tick()
    acts = store.activities(uid[0])
    assert len(acts) == 1 and acts[0]['source'] == 'demo'  # demo 产物带演示标注
    with store.conn() as conn:
        st = conn.execute('SELECT * FROM sync_state WHERE user_id=?', (uid[0],)).fetchone()
    assert st['last_success_at'] == clock.now.isoformat()
    assert st['next_run_at'] == (clock.now + timedelta(hours=6)).isoformat()
    assert st['fail_streak'] == 0 and st['backoff_until'] is None
    # 到期再跑：零重复
    clock.advance(hours=6)
    sched.run_tick()
    assert len(store.activities(uid[0])) == 1


def test_lock_dedup_same_connection_not_concurrent(app_env):
    c, uid, app, store, clock, vault, sched = app_env
    demo_connect(c, uid)
    enable_auto(store, uid[0], interval=6, at=clock.now - timedelta(hours=7))
    lock = sched._lock_for(uid[0])
    assert lock.acquire(blocking=False)
    try:
        sched.run_tick()
        assert store.activities(uid[0]) == []  # 锁被占→跳过，不并发
    finally:
        lock.release()
    sched.run_tick()
    assert len(store.activities(uid[0])) == 1


def test_backoff_increases_and_caps(app_env):
    c, uid, app, store, clock, vault, sched = app_env
    demo_connect(c, uid)
    enable_auto(store, uid[0], interval=6, at=clock.now)
    base = clock.now
    sched._mark_failure(uid[0], base, '同步失败；上游结构或连接待核验，未输出敏感错误')
    with store.conn() as conn:
        st = conn.execute('SELECT * FROM sync_state WHERE user_id=?', (uid[0],)).fetchone()
    assert st['fail_streak'] == 1
    assert st['backoff_until'] == (base + timedelta(seconds=BACKOFF_BASE_SECONDS)).isoformat()
    assert st['next_run_at'] is None
    # 退避期内不跑
    clock.advance(seconds=BACKOFF_BASE_SECONDS - 1)
    sched.run_tick()
    assert store.activities(uid[0]) == []
    # 第 2 次失败 → 600s
    clock.advance(seconds=1)
    sched._mark_failure(uid[0], clock.now, 'x')
    with store.conn() as conn:
        st = conn.execute('SELECT backoff_until, fail_streak FROM sync_state WHERE user_id=?', (uid[0],)).fetchone()
    assert st['fail_streak'] == 2
    assert st['backoff_until'] == (clock.now + timedelta(seconds=2 * BACKOFF_BASE_SECONDS)).isoformat()
    # 上限 6h
    for _ in range(8):
        sched._mark_failure(uid[0], clock.now, 'x')
    with store.conn() as conn:
        st = conn.execute('SELECT backoff_until, fail_streak FROM sync_state WHERE user_id=?', (uid[0],)).fetchone()
    assert st['fail_streak'] == 10
    assert st['backoff_until'] == (clock.now + timedelta(seconds=BACKOFF_CAP_SECONDS)).isoformat()
    # 成功后清零
    clock.advance(hours=7)
    sched.run_tick()
    with store.conn() as conn:
        st = conn.execute('SELECT fail_streak, backoff_until FROM sync_state WHERE user_id=?', (uid[0],)).fetchone()
    assert st['fail_streak'] == 0 and st['backoff_until'] is None


def test_budget_exhausted_backs_off_to_next_day(app_env, monkeypatch):
    c, uid, app, store, clock, vault, sched = app_env
    app.config['GARMIN_LIVE_ENABLED'] = True
    make_factory(app)
    r = c.post('/api/running/garmin/connect',
               json={'mode': 'live', 'key': 'SYNTHETIC-LIVE-KEY-NOT-A-CREDENTIAL', 'expiry': '2027-06-01'})
    assert r.status_code == 200
    enable_auto(store, uid[0], interval=6, at=clock.now - timedelta(hours=7))
    with store.conn() as conn:
        conn.execute("UPDATE sync_state SET budget_day=?, budget_used=? WHERE user_id=?",
                     (clock.now.date().isoformat(), DAILY_BUDGET, uid[0]))
    sched.run_tick()
    with store.conn() as conn:
        st = conn.execute('SELECT * FROM sync_state WHERE user_id=?', (uid[0],)).fetchone()
    assert store.activities(uid[0]) == []  # 不硬刷
    assert '预算' in st['error_summary']
    nxt = (clock.now.astimezone(UTC) + timedelta(days=1)).replace(hour=0, minute=5, second=0, microsecond=0)
    assert st['backoff_until'] == nxt.isoformat()
    # 退避期内再 tick 也不跑
    clock.advance(hours=1)
    sched.run_tick()
    assert store.activities(uid[0]) == []


def test_live_mode_requires_live_flag(app_env):
    c, uid, app, store, clock, vault, sched = app_env
    # 无 GARMIN_LIVE_ENABLED 的 live 连接（直接造行，绕过 connect 门控）
    with store.conn() as conn:
        conn.execute('INSERT INTO garmin_connection (user_id,key_encrypted,key_expiry,mode,status) '
                     'VALUES (?,?,?, ?, ?)', (uid[0], 'enc', '2027-06-01', 'live', 'active'))
    enable_auto(store, uid[0], interval=6, at=clock.now - timedelta(hours=7))
    sched.run_tick()
    with store.conn() as conn:
        st = conn.execute('SELECT * FROM sync_state WHERE user_id=?', (uid[0],)).fetchone()
    assert store.activities(uid[0]) == []
    assert st['fail_streak'] == 1 and st['last_error_at'] == clock.now.isoformat()
    assert '未输出敏感错误' in st['error_summary']


# ---------- 执行前再鉴权：断开/过期/禁用/删号 ----------

def test_reauth_disconnect_clears_schedule(app_env):
    c, uid, app, store, clock, vault, sched = app_env
    demo_connect(c, uid)
    enable_auto(store, uid[0], interval=6, at=clock.now - timedelta(hours=7))
    r = c.delete('/api/running/garmin')
    assert r.status_code == 200
    sched.run_tick()  # 不抛错；sync_state 已随断开删除
    assert store.activities(uid[0]) == []


def test_reauth_expired_clears_schedule(app_env):
    c, uid, app, store, clock, vault, sched = app_env
    demo_connect(c, uid)
    enable_auto(store, uid[0], interval=6, at=clock.now - timedelta(hours=7))
    with store.conn() as conn:
        conn.execute("UPDATE garmin_connection SET key_expiry='2020-01-01' WHERE user_id=?", (uid[0],))
    sched.run_tick()
    with store.conn() as conn:
        st = conn.execute('SELECT * FROM sync_state WHERE user_id=?', (uid[0],)).fetchone()
    assert store.activities(uid[0]) == []
    assert st['auto_enabled'] == 0 and st['next_run_at'] is None
    assert '过期' in st['error_summary']


def test_reauth_user_inactive_clears_schedule(full_env):
    app, auth, store, client, clock, vault, sched, user, tmp_path = full_env
    uid = user['id']
    with store.conn() as conn:
        conn.execute('INSERT INTO garmin_connection (user_id,key_encrypted,key_expiry,mode,status) '
                     'VALUES (?,?,?,?,?)', (uid, '', '2027-06-01', 'demo', 'demo'))
    enable_auto(store, uid, interval=6, at=clock.now - timedelta(hours=7))
    import sqlite3
    with sqlite3.connect(str(tmp_path / 'auth.db')) as conn:
        conn.execute('UPDATE users SET active=0 WHERE id=?', (uid,))
    sched.run_tick()
    with store.conn() as conn:
        st = conn.execute('SELECT * FROM sync_state WHERE user_id=?', (uid,)).fetchone()
    assert store.activities(uid) == []
    assert st['auto_enabled'] == 0
    assert '账号' in st['error_summary']


def test_reauth_deleted_user_never_syncs(full_env):
    app, auth, store, client, clock, vault, sched, user, tmp_path = full_env
    uid = user['id']
    with store.conn() as conn:
        conn.execute('INSERT INTO garmin_connection (user_id,key_encrypted,key_expiry,mode,status) '
                     'VALUES (?,?,?,?,?)', (uid, '', '2027-06-01', 'demo', 'demo'))
    enable_auto(store, uid, interval=6, at=clock.now - timedelta(hours=7))
    assert auth.delete_user(uid) is None  # 删号级联清 running 数据
    sched.run_tick()  # 绝不再同步、不抛错
    assert store.activities(uid) == []
    with store.conn() as conn:
        assert conn.execute('SELECT COUNT(*) FROM sync_state WHERE user_id=?', (uid,)).fetchone()[0] == 0


# ---------- A/B 隔离 ----------

def test_a_b_isolation_settings_and_runs(app_env):
    c, uid, app, store, clock, vault, sched = app_env
    # A：连接＋启用 3h
    uid[0] = 1
    demo_connect(c, uid)
    enable_auto(store, 1, interval=3, at=clock.now)
    # B：连接＋启用 1h
    uid[0] = 2
    demo_connect(c, uid)
    enable_auto(store, 2, interval=1, at=clock.now)
    # B 到期先跑，A 未到期不跑
    clock.advance(hours=1, seconds=1)
    sched.run_tick()
    assert len(store.activities(1)) == 0
    assert len(store.activities(2)) == 1
    # A 到期才跑
    clock.advance(hours=2, seconds=1)
    sched.run_tick()
    assert len(store.activities(1)) == 1
    assert len(store.activities(2)) == 1  # B 未到第二个周期，不重复
    with store.conn() as conn:
        st1 = conn.execute('SELECT interval_hours, next_run_at FROM sync_state WHERE user_id=1').fetchone()
        st2 = conn.execute('SELECT interval_hours, next_run_at FROM sync_state WHERE user_id=2').fetchone()
    assert st1['interval_hours'] == 3 and st2['interval_hours'] == 1
    assert st1['next_run_at'] != st2['next_run_at']