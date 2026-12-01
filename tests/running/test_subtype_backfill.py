"""切片B subtype 历史回填＋列表筛选（mock 客户端，零真实佳明调用）。AGPL-3.0

契约（本文件守护）：
- 旗标关＝零行为变化：回填端点 404；列表 API 忽略 subtype 参数（返回全量）；
  subtype_filter_enabled=false；
- 旗标开：无连接 409；demo 400；limit 1..50 防御；
  回填：只填 subtype IS NULL 且带 garmin_activity_id 的本人行（sub_sport 经切片A 下载通道
  重取，映射复用 fit_import 显式规则）；无 garmin id 保持 NULL；已有值不覆盖；owner 隔离；
  幂等（重跑 checked=0）；预算计数；开始即耗尽 429；中途耗尽 200 部分结果；冷却 429；
- 列表 API：?subtype= 精确/unclassified/all（owner 作用域内）；未知值 400。
"""
import pytest

from running.garmin_client import GarminError
from running.garmin_sync import SyncBudgetExhausted
from running.key_vault import KeyVault
from test_activities import web


class BackfillClient:
    """模拟 live 客户端：download_activity_fit 按预置映射返回 FIT 字节（或抛错误）。
    set_count_call 接真实预算计量（每次 HTTP 尝试计 1）。"""

    def __init__(self, key, fits=None):
        self.fits = fits or {}
        self.count = None
        self.downloads = []

    def set_count_call(self, fn):
        self.count = fn

    def _c(self):
        if self.count is not None:
            self.count()

    def test_key(self):
        self._c()

    def list_activities(self, start=0, limit=100):
        return []

    def download_activity_fit(self, activity_id):
        self.downloads.append(str(activity_id))
        self._c()  # 1 次 HTTP 尝试（预算耗尽时在此上抛 SyncBudgetExhausted）
        if str(activity_id) not in self.fits:
            raise GarminError('not found', status=404)
        return self.fits[str(activity_id)]


def make_factory(app, fits):
    instances = []

    def factory(key):
        c = BackfillClient(key, fits=fits)
        instances.append(c)
        return c

    app.config['GARMIN_CLIENT_FACTORY'] = factory
    return instances


@pytest.fixture()
def env(web, monkeypatch):
    """web fixture＋SUBTYPE_BACKFILL_ENABLED 开＋live 旗标＋vault 主密钥合成。"""
    c, uid, app = web
    monkeypatch.setattr(KeyVault, '_master', lambda self: b'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=')
    app.config['SUBTYPE_BACKFILL_ENABLED'] = True
    app.config['GARMIN_LIVE_ENABLED'] = True
    return c, uid, app


def live_connect(c):
    r = c.post('/api/running/garmin/connect', json={'mode': 'live', 'key': 'SYNTHETIC-KEY', 'expiry': '2027-06-01'})
    assert r.status_code == 200, r.get_data(as_text=True)


def seed(store, uid, start, garmin_id=None, subtype=None):
    store.add(uid, dict(start_time=start, sport='running', distance_m=5000, duration_s=1800,
                        avg_hr=140, source='api', garmin_activity_id=garmin_id, subtype=subtype))


def clear_cooldown(store, uid=1):
    with store.conn() as conn:
        conn.execute('UPDATE sync_state SET last_run_at=NULL WHERE user_id=?', (uid,))


# ---------- 旗标门控 ----------

def test_flag_off_backfill_404_and_list_ignores_subtype(web, monkeypatch):
    """旗标关＝零行为变化：端点 404；列表 API 忽略 subtype 参数（返回全量）。"""
    c, uid, app = web
    monkeypatch.setattr(KeyVault, '_master', lambda self: b'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=')
    assert c.post('/api/running/subtype/backfill', json={}).status_code == 404
    store = app.extensions['running_store']
    seed(store, 1, '2026-11-01T06:00:00+00:00', garmin_id='901', subtype='treadmill')
    seed(store, 1, '2026-11-02T06:00:00+00:00', garmin_id='902', subtype=None)
    # 参数被忽略：两种取值都返回全量 2 行
    assert len(c.get('/api/running/activities?subtype=treadmill').json['activities']) == 2
    assert len(c.get('/api/running/activities?subtype=bogus').json['activities']) == 2
    d = c.get('/api/running/activities').json
    assert d['subtype_filter_enabled'] is False


# ---------- 前置错误 ----------

def test_flag_on_not_connected_409(env):
    c, uid, app = env
    assert c.post('/api/running/subtype/backfill', json={}).status_code == 409


def test_flag_on_demo_rejected_400(env):
    c, uid, app = env
    assert c.post('/api/running/garmin/connect', json={'mode': 'demo', 'expiry': '2027-06-01'}).status_code == 200
    r = c.post('/api/running/subtype/backfill', json={})
    assert r.status_code == 400
    assert '演示模式' in r.json['error']


@pytest.mark.parametrize('bad', [0, -1, 51, 1.5, '3', True])
def test_flag_on_invalid_limit_400(env, bad):
    c, uid, app = env
    make_factory(app, {})
    live_connect(c)
    assert c.post('/api/running/subtype/backfill', json={'limit': bad}).status_code == 400


# ---------- 回填核心 ----------

def test_backfill_fills_null_rows_with_garmin_id_only(env, synthetic_fit):
    """只填 subtype IS NULL 且带 garmin id 的行；无 garmin id 保持 NULL；已有值不覆盖。"""
    c, uid, app = env
    fits = {'101': synthetic_fit(sub_sport=1),  # treadmill
            '102': synthetic_fit(sub_sport=2),  # street
            '103': synthetic_fit(sub_sport=None)}  # 无 sub_sport → 保持 NULL（不推断）
    make_factory(app, fits)
    live_connect(c)
    store = app.extensions['running_store']
    seed(store, 1, '2026-11-01T06:00:00+00:00', garmin_id='101')
    seed(store, 1, '2026-11-02T06:00:00+00:00', garmin_id='102')
    seed(store, 1, '2026-11-03T06:00:00+00:00', garmin_id='103')
    seed(store, 1, '2026-11-04T06:00:00+00:00', garmin_id=None)  # 无 garmin id
    seed(store, 1, '2026-11-05T06:00:00+00:00', garmin_id='104', subtype='trail')  # 已有值
    r = c.post('/api/running/subtype/backfill', json={})
    assert r.status_code == 200, r.get_data(as_text=True)
    body = r.json
    assert body['checked'] == 3  # 101/102/103（104 已有值不查）
    assert body['filled'] == 2   # 101/102（103 无 sub_sport 不推断）
    assert body['remaining'] == 1  # 103（无 garmin id 行不在回填范围，不计 remaining）
    assert body['budget_exhausted'] is False
    rows = {a['garmin_activity_id']: a for a in c.get('/api/running/activities').json['activities']}
    assert rows['101']['subtype'] == 'treadmill'
    assert rows['102']['subtype'] == 'street'
    assert rows['103']['subtype'] is None
    assert rows[None]['subtype'] is None
    assert rows['104']['subtype'] == 'trail'  # 已有值未被覆盖


def test_backfill_owner_isolation(env, synthetic_fit):
    """owner 隔离：只填本人行。"""
    c, uid, app = env
    fits = {'201': synthetic_fit(sub_sport=1), '202': synthetic_fit(sub_sport=2)}
    make_factory(app, fits)
    live_connect(c)
    store = app.extensions['running_store']
    seed(store, 1, '2026-11-01T06:00:00+00:00', garmin_id='201')
    seed(store, 2, '2026-11-02T06:00:00+00:00', garmin_id='202')
    r = c.post('/api/running/subtype/backfill', json={})
    assert r.status_code == 200
    assert r.json['checked'] == 1 and r.json['filled'] == 1
    uid[0] = 2
    rows = c.get('/api/running/activities').json['activities']
    assert len(rows) == 1
    assert rows[0]['subtype'] is None  # 他人行未动


def test_backfill_idempotent(env, synthetic_fit):
    """幂等：重跑 checked=0、filled=0。"""
    c, uid, app = env
    fits = {'301': synthetic_fit(sub_sport=1)}
    make_factory(app, fits)
    live_connect(c)
    store = app.extensions['running_store']
    seed(store, 1, '2026-11-01T06:00:00+00:00', garmin_id='301')
    assert c.post('/api/running/subtype/backfill', json={}).status_code == 200
    clear_cooldown(store)
    r = c.post('/api/running/subtype/backfill', json={})
    assert r.status_code == 200
    assert r.json['checked'] == 0 and r.json['filled'] == 0 and r.json['remaining'] == 0


def test_backfill_limit_respected(env, synthetic_fit):
    """limit 生效（默认 20，单次上限 50）。"""
    c, uid, app = env
    fits = {'40%d' % i: synthetic_fit(sub_sport=1) for i in range(3)}
    make_factory(app, fits)
    live_connect(c)
    store = app.extensions['running_store']
    for i in range(3):
        seed(store, 1, '2026-11-0%dT06:00:00+00:00' % (i + 1), garmin_id='40%d' % i)
    r = c.post('/api/running/subtype/backfill', json={'limit': 2})
    assert r.status_code == 200
    assert r.json['checked'] == 2 and r.json['remaining'] == 1
    clear_cooldown(store)
    r = c.post('/api/running/subtype/backfill', json={})
    assert r.json['checked'] == 1 and r.json['filled'] == 1


def test_backfill_cooldown_429(env, synthetic_fit):
    """与同步共用冷却账本：300s 内重跑 → 429。"""
    c, uid, app = env
    fits = {'501': synthetic_fit(sub_sport=1)}
    make_factory(app, fits)
    live_connect(c)
    store = app.extensions['running_store']
    seed(store, 1, '2026-11-01T06:00:00+00:00', garmin_id='501')
    assert c.post('/api/running/subtype/backfill', json={}).status_code == 200
    assert c.post('/api/running/subtype/backfill', json={}).status_code == 429


def test_backfill_budget_exhausted_at_start_429(env, synthetic_fit):
    """开始即预算耗尽 → 429（零处理）。"""
    c, uid, app = env
    fits = {'601': synthetic_fit(sub_sport=1)}
    make_factory(app, fits)
    live_connect(c)
    store = app.extensions['running_store']
    seed(store, 1, '2026-11-01T06:00:00+00:00', garmin_id='601')
    with store.conn() as conn:
        conn.execute("INSERT INTO sync_state (user_id, budget_day, budget_used) VALUES (1, date('now'), 100)")
    assert c.post('/api/running/subtype/backfill', json={}).status_code == 429


def test_backfill_budget_exhausted_midway_partial(env, synthetic_fit):
    """中途预算耗尽 → 200 部分结果＋budget_exhausted=True（可稍后重跑）。"""
    c, uid, app = env
    fits = {'701': synthetic_fit(sub_sport=1), '702': synthetic_fit(sub_sport=2)}
    make_factory(app, fits)
    live_connect(c)
    store = app.extensions['running_store']
    seed(store, 1, '2026-11-01T06:00:00+00:00', garmin_id='701')
    seed(store, 1, '2026-11-02T06:00:00+00:00', garmin_id='702')
    with store.conn() as conn:
        conn.execute("INSERT INTO sync_state (user_id, budget_day, budget_used) VALUES (1, date('now'), 99)")
    r = c.post('/api/running/subtype/backfill', json={})
    assert r.status_code == 200, r.get_data(as_text=True)
    body = r.json
    assert body['checked'] == 1 and body['filled'] == 1
    assert body['budget_exhausted'] is True
    assert body['remaining'] == 1


def test_backfill_budget_counted(env, synthetic_fit):
    """预算计数：每行 1 次 HTTP 尝试。"""
    c, uid, app = env
    fits = {'801': synthetic_fit(sub_sport=1), '802': synthetic_fit(sub_sport=2)}
    make_factory(app, fits)
    live_connect(c)
    store = app.extensions['running_store']
    seed(store, 1, '2026-11-01T06:00:00+00:00', garmin_id='801')
    seed(store, 1, '2026-11-02T06:00:00+00:00', garmin_id='802')
    assert c.post('/api/running/subtype/backfill', json={}).status_code == 200
    with store.conn() as conn:
        st = conn.execute('SELECT budget_used FROM sync_state WHERE user_id=1').fetchone()
    assert st['budget_used'] == 2


# ---------- 列表 API 筛选 ----------

def test_list_filter_flag_on(env):
    """?subtype= 精确/unclassified/all（owner 作用域内）；未知值 400。"""
    c, uid, app = env
    store = app.extensions['running_store']
    seed(store, 1, '2026-11-01T06:00:00+00:00', garmin_id=None, subtype='treadmill')
    seed(store, 1, '2026-11-02T06:00:00+00:00', garmin_id=None, subtype='street')
    seed(store, 1, '2026-11-03T06:00:00+00:00', garmin_id=None, subtype=None)
    seed(store, 2, '2026-11-04T06:00:00+00:00', garmin_id=None, subtype='treadmill')  # 他人
    assert c.get('/api/running/activities?subtype=treadmill').json['activities'][0]['subtype'] == 'treadmill'
    assert len(c.get('/api/running/activities?subtype=treadmill').json['activities']) == 1  # owner 作用域
    un = c.get('/api/running/activities?subtype=unclassified').json['activities']
    assert len(un) == 1 and un[0]['subtype'] is None
    assert len(c.get('/api/running/activities?subtype=all').json['activities']) == 3
    assert len(c.get('/api/running/activities?subtype=').json['activities']) == 3
    assert len(c.get('/api/running/activities').json['activities']) == 3
    assert c.get('/api/running/activities?subtype=bogus').status_code == 400
    assert c.get('/api/running/activities').json['subtype_filter_enabled'] is True
