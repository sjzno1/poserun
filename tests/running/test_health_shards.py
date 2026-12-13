"""切片C 健康分片（mock 客户端，零真实佳明调用）。AGPL-3.0

契约（本文件守护）：
- 旗标关＝零行为变化：读/拉取端点 404（无论有无连接）；
- schema v15：health_shards 新表（additive）、UNIQUE(user_id,garmin_date,metric)、
  v14→v15 迁移保留旧数据＋自动备份；
- store：save_health_shard 校验（日期/指标/非空 dict）＋幂等 upsert；
  health_shards owner 作用域＋范围过滤；
- parse_health_payload 显式字段映射（按指标）：官方结构（实连实测形状）→
  卡片字段 dict；缺键/类型不符/空/未知指标丢弃（不推断、不臆造字段）；
- clean_garmin_date：ISO 日期校验；date_range：1..31 天含端点；
- 读 API：owner 作用域、range=Nd / start..end / 默认、非法 400、按日聚合＋中文标签；
- 拉取 API：无连接 409、demo 合成、live+mock 逐指标入库＋预算计数、冷却 429、
  预算耗尽 429、owner 隔离、幂等 upsert；
- 客户端 get_wellness_metric：按指标官方端点路径（逐字节断言）、mock transport
  解析、空响应 None、401 刷新重试、非法日期/指标 ValueError。
"""
import json
import sqlite3
import tempfile
from datetime import date

import pytest

from running import register_running
from running.garmin_client import BASE, GarminClient, GarminError, WELLNESS_METRIC_PATHS
from running.health_shards import (HEALTH_METRICS, clean_garmin_date, date_range,
                                   fetch_health_shards, parse_health_payload,
                                   DEFAULT_FETCH_DAYS, MAX_FETCH_DAYS)
from running.running_store import RunningStore, SCHEMA_VERSION, BASE_SCHEMA
from running.key_vault import KeyVault
from test_activities import web


# ---------- 纯函数 ----------

def test_health_metrics_contract():
    assert HEALTH_METRICS == ('sleep', 'stress', 'body_battery', 'hrv')
    assert DEFAULT_FETCH_DAYS == 7
    assert MAX_FETCH_DAYS == 31


@pytest.mark.parametrize('good', ['2026-11-20', ' 2026-01-01 '])
def test_clean_garmin_date_valid(good):
    assert clean_garmin_date(good) in ('2026-11-20', '2026-01-01')


@pytest.mark.parametrize('bad', ['2026-13-01', '2026-02-30', 'not-a-date', '2026/11/20', 20261120, None, ''])
def test_clean_garmin_date_invalid(bad):
    with pytest.raises(ValueError):
        clean_garmin_date(bad)


# 实连探针（2026-11-27，personal.connectapi.garmin.cn，只读）实测的官方响应形状，
# 映射回归门：字段名/结构变更时此处先红。
LIVE_SLEEP = {'sleepTimeSeconds': 20156, 'deepSleepSeconds': 6300,
              'lightSleepSeconds': 10140, 'remSleepSeconds': 3720,
              'awakeSleepSeconds': 480, 'avgHeartRate': 63.0, 'avgSleepStress': 27.0}
LIVE_STRESS = [{'calendarDate': '2026-11-26',
                'values': {'highStressDuration': 1020, 'lowStressDuration': 30180,
                           'mediumStressDuration': 17400, 'restStressDuration': 20400,
                           'overallStressLevel': 39}}]
LIVE_BODY_BATTERY = [{'bodyBatteryValuesArray': [[1795622400000, 16], [1795701960000, 5]],
                      'charged': 42, 'drained': 53}]
LIVE_HRV = {'hrvReadings': [{'hrvValue': 49, 'readingTimeGMT': 1795622400000},
                            {'hrvValue': 31, 'readingTimeGMT': 1795626000000}],
            'hrvSummary': {'lastNightAvg': 31, 'weeklyAvg': 30}}


def test_parse_health_payload_maps_live_observed_shapes():
    """显式映射：实连实测形状 → 卡片字段（数值按实测断言）。"""
    assert parse_health_payload('sleep', LIVE_SLEEP) == {'total_minutes': 335.9}
    assert parse_health_payload('stress', LIVE_STRESS) == {'avg': 39}
    assert parse_health_payload('body_battery', LIVE_BODY_BATTERY) == {'end': 5}
    # hrv：readings 均值优先（(49+31)/2）
    assert parse_health_payload('hrv', LIVE_HRV) == {'avg_ms': 40.0}


def test_parse_health_payload_hrv_fallback_summary():
    # 无 readings（或 readings 无有效值）→ 回退 hrvSummary.lastNightAvg
    assert parse_health_payload('hrv', {'hrvSummary': {'lastNightAvg': 31}}) == {'avg_ms': 31}
    assert parse_health_payload('hrv', {'hrvReadings': [], 'hrvSummary': {'lastNightAvg': 31}}) == {'avg_ms': 31}
    assert parse_health_payload('hrv', {'hrvReadings': [{'x': 1}], 'hrvSummary': {}}) is None
    assert parse_health_payload('hrv', {}) is None


def test_parse_health_payload_metric_shapes():
    # stress 亦接受裸 dict（单日单条归属，list 单元素解包语义保留）
    assert parse_health_payload('stress', [{'values': {'overallStressLevel': 30}}]) == {'avg': 30}
    assert parse_health_payload('stress', {'values': {'overallStressLevel': 30}}) == {'avg': 30}
    # body_battery：end＝最大时间戳对的值（乱序亦取最大 ts）
    assert parse_health_payload('body_battery',
                                [{'bodyBatteryValuesArray': [[200, 7], [100, 3]]}]) == {'end': 7}
    # sleep：秒 → 分钟（一位小数）
    assert parse_health_payload('sleep', {'sleepTimeSeconds': 60}) == {'total_minutes': 1.0}


def test_parse_health_payload_discard_unknown_or_ambiguous():
    assert parse_health_payload('sleep', None) is None
    assert parse_health_payload('sleep', {}) is None
    assert parse_health_payload('sleep', {'deepSleepSeconds': 10}) is None  # 缺映射键
    assert parse_health_payload('sleep', {'sleepTimeSeconds': 'x'}) is None  # 类型不符
    assert parse_health_payload('sleep', {'sleepTimeSeconds': True}) is None  # bool 非数值
    assert parse_health_payload('sleep', [1, 2]) is None
    assert parse_health_payload('sleep', [42]) is None
    assert parse_health_payload('sleep', [{'a': 1}, {'b': 2}]) is None
    assert parse_health_payload('sleep', [{}]) is None
    assert parse_health_payload('sleep', 'x') is None
    assert parse_health_payload('sleep', 42) is None
    assert parse_health_payload('stress', [{'values': {}}]) is None
    assert parse_health_payload('stress', [{'no_values': 1}]) is None
    assert parse_health_payload('body_battery', [{'bodyBatteryValuesArray': []}]) is None
    assert parse_health_payload('body_battery', [{'bodyBatteryValuesArray': [[1, 'x'], [2]]}]) is None
    assert parse_health_payload('bogus_metric', {'x': 1}) is None
    assert parse_health_payload('bogus_metric', LIVE_SLEEP) is None


def test_date_range_inclusive_and_bounded():
    dates = date_range('2026-11-20', 3)
    assert dates == ['2026-11-18', '2026-11-19', '2026-11-20']
    with pytest.raises(ValueError):
        date_range('2026-11-20', 0)
    with pytest.raises(ValueError):
        date_range('2026-11-20', MAX_FETCH_DAYS + 1)


# ---------- schema（health_shards 于 v15 引入；现 SCHEMA_VERSION=16）----------

def test_schema_v15_health_shards_table():
    assert SCHEMA_VERSION == 19
    d = tempfile.mkdtemp()
    s = RunningStore(d + '/r.db')
    with s.conn() as c:
        assert c.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION
        cols = {r[1] for r in c.execute('PRAGMA table_info(health_shards)')}
        assert cols == {'user_id', 'garmin_date', 'metric', 'value_json', 'imported_at'}
        # UNIQUE(user_id, garmin_date, metric)
        idx = c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='health_shards'").fetchone()[0]
        assert 'UNIQUE(user_id, garmin_date, metric)' in idx


def test_v14_to_v15_additive_migration_preserves_data():
    old_schema = BASE_SCHEMA.replace('''    CREATE TABLE IF NOT EXISTS health_shards (
      user_id INTEGER NOT NULL, garmin_date TEXT NOT NULL, metric TEXT NOT NULL,
      value_json TEXT NOT NULL, imported_at TEXT NOT NULL,
      UNIQUE(user_id, garmin_date, metric));
    CREATE INDEX IF NOT EXISTS health_shards_user_date ON health_shards(user_id, garmin_date);''', '')
    assert 'health_shards' not in old_schema
    d = tempfile.mkdtemp()
    p = d + '/old.db'
    conn = sqlite3.connect(p)
    conn.executescript(old_schema)
    conn.execute('PRAGMA user_version=14')
    conn.execute("INSERT INTO activities (user_id,start_time,sport,source,imported_at) "
                 "VALUES (1,'2026-11-01T06:00:00+00:00','running','api','2026-11-01T06:00:00+00:00')")
    conn.commit()
    conn.close()
    s = RunningStore(p)
    with s.conn() as c:
        assert c.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION
        assert c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='health_shards'").fetchone()
        assert c.execute('SELECT COUNT(*) FROM activities').fetchone()[0] == 1
    assert (d + '/old.db.bak-v14').replace(d, d) and __import__('os').path.exists(p + '.bak-v14')


# ---------- store ----------

def test_store_save_and_read_owner_isolation():
    d = tempfile.mkdtemp()
    s = RunningStore(d + '/r.db')
    s.save_health_shard(1, '2026-11-20', 'sleep', {'total_minutes': 400})
    s.save_health_shard(1, '2026-11-20', 'hrv', {'avg_ms': 55})
    s.save_health_shard(2, '2026-11-20', 'sleep', {'total_minutes': 300})
    r1 = {r['metric']: r['value'] for r in s.health_shards(1)}
    assert r1 == {'sleep': {'total_minutes': 400}, 'hrv': {'avg_ms': 55}}
    r2 = {r['metric']: r['value'] for r in s.health_shards(2)}
    assert r2 == {'sleep': {'total_minutes': 300}}


def test_store_range_filter():
    d = tempfile.mkdtemp()
    s = RunningStore(d + '/r.db')
    for day in ('2026-11-18', '2026-11-19', '2026-11-20'):
        s.save_health_shard(1, day, 'sleep', {'total_minutes': 400})
    assert len(s.health_shards(1)) == 3
    assert len(s.health_shards(1, start_date='2026-11-19')) == 2
    assert len(s.health_shards(1, end_date='2026-11-19')) == 2
    assert len(s.health_shards(1, start_date='2026-11-19', end_date='2026-11-19')) == 1


def test_store_idempotent_upsert():
    d = tempfile.mkdtemp()
    s = RunningStore(d + '/r.db')
    s.save_health_shard(1, '2026-11-20', 'sleep', {'total_minutes': 400})
    s.save_health_shard(1, '2026-11-20', 'sleep', {'total_minutes': 420})
    rows = s.health_shards(1, '2026-11-20', '2026-11-20')
    assert len(rows) == 1
    assert rows[0]['value'] == {'total_minutes': 420}


@pytest.mark.parametrize('metric', ['bogus', '', None])
def test_store_reject_unknown_metric(metric):
    d = tempfile.mkdtemp()
    s = RunningStore(d + '/r.db')
    with pytest.raises(ValueError):
        s.save_health_shard(1, '2026-11-20', metric, {'x': 1})


def test_store_reject_empty_or_non_dict_value():
    d = tempfile.mkdtemp()
    s = RunningStore(d + '/r.db')
    with pytest.raises(ValueError):
        s.save_health_shard(1, '2026-11-20', 'sleep', {})
    with pytest.raises(ValueError):
        s.save_health_shard(1, '2026-11-20', 'sleep', 42)


# ---------- 读 API ----------

def test_flag_off_read_and_fetch_404(web, monkeypatch):
    """旗标关＝零行为变化：读/拉取端点 404（无论有无连接）。"""
    c, uid, app = web
    monkeypatch.setattr(KeyVault, '_master', lambda self: b'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=')
    assert c.get('/api/running/health-shards').status_code == 404
    assert c.post('/api/running/health-shards/fetch', json={}).status_code == 404
    # 有连接也 404
    assert c.post('/api/running/garmin/connect', json={'mode': 'demo', 'expiry': '2027-06-01'}).status_code == 200
    assert c.get('/api/running/health-shards').status_code == 404
    assert c.post('/api/running/health-shards/fetch', json={}).status_code == 404


@pytest.fixture()
def env(web, monkeypatch):
    c, uid, app = web
    monkeypatch.setattr(KeyVault, '_master', lambda self: b'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=')
    app.config['GARMIN_HEALTH_SHARDS_ENABLED'] = True
    app.config['GARMIN_LIVE_ENABLED'] = True
    return c, uid, app


def test_read_no_data(env):
    c, uid, app = env
    r = c.get('/api/running/health-shards')
    assert r.status_code == 200
    assert r.json['days'] == []
    assert r.json['shards'] == {}
    assert 'sleep' in r.json['metric_labels']


def test_read_owner_isolation_and_aggregation(env):
    c, uid, app = env
    store = app.extensions['running_store']
    store.save_health_shard(1, '2026-11-20', 'sleep', {'total_minutes': 400, 'deep_minutes': 70})
    store.save_health_shard(1, '2026-11-20', 'hrv', {'avg_ms': 55})
    store.save_health_shard(1, '2026-11-19', 'sleep', {'total_minutes': 380})
    store.save_health_shard(2, '2026-11-20', 'sleep', {'total_minutes': 300})
    r = c.get('/api/running/health-shards?range=2026-11-19..2026-11-20')
    assert r.status_code == 200
    body = r.json
    assert body['start'] == '2026-11-19' and body['end'] == '2026-11-20'
    assert body['days'] == ['2026-11-19', '2026-11-20']
    assert body['shards']['2026-11-20'] == {'sleep': {'total_minutes': 400, 'deep_minutes': 70}, 'hrv': {'avg_ms': 55}}
    assert body['shards']['2026-11-19'] == {'sleep': {'total_minutes': 380}}
    # owner 隔离：user 2 看不到 user 1
    uid[0] = 2
    r2 = c.get('/api/running/health-shards?range=2026-11-19..2026-11-20')
    assert r2.json['days'] == ['2026-11-20']
    assert r2.json['shards']['2026-11-20'] == {'sleep': {'total_minutes': 300}}


@pytest.mark.parametrize('range_,expected_days', [
    ('2026-11-19..2026-11-20', 2),
    ('2026-11-20..2026-11-20', 1),
])
def test_read_range_explicit(env, range_, expected_days):
    c, uid, app = env
    store = app.extensions['running_store']
    store.save_health_shard(1, '2026-11-19', 'sleep', {'total_minutes': 1})
    store.save_health_shard(1, '2026-11-20', 'sleep', {'total_minutes': 1})
    store.save_health_shard(1, '2026-11-21', 'sleep', {'total_minutes': 1})
    r = c.get('/api/running/health-shards?range=' + range_)
    assert r.status_code == 200
    assert len(r.json['days']) == expected_days


@pytest.mark.parametrize('bad', ['2026-11-20..2026-11-19', 'bogus', '2026-99-99..2026-11-20', '400d'])
def test_read_range_invalid_400(env, bad):
    c, uid, app = env
    assert c.get('/api/running/health-shards?range=' + bad).status_code == 400


# ---------- 拉取 API ----------

class HealthClient:
    """模拟 live 客户端：get_wellness_metric 按预置映射返回逐指标原始响应（或抛错误）。
    payloads: {metric: {date: raw}}；缺失的 metric-date → None（当日无数据）。
    set_count_call 接预算计量（每次 HTTP 尝试计 1）。"""

    def __init__(self, key, payloads=None, error=None):
        self.key = key
        self.payloads = payloads or {}
        self.error = error
        self.count = None
        self.calls = []

    def set_count_call(self, fn):
        self.count = fn

    def _c(self):
        if self.count is not None:
            self.count()

    def test_key(self):
        self._c()

    def list_activities(self, start=0, limit=100):
        return []

    def get_wellness_metric(self, metric, garmin_date):
        self.calls.append((metric, garmin_date))
        self._c()  # 1 次 HTTP 尝试
        if self.error is not None:
            raise self.error
        by_date = self.payloads.get(metric) or {}
        return by_date.get(garmin_date)  # 缺失 → None（当日无数据）


def make_factory(app, **kw):
    instances = []

    def factory(key):
        c = HealthClient(key, **kw)
        instances.append(c)
        return c

    app.config['GARMIN_CLIENT_FACTORY'] = factory
    return instances


def live_connect(c):
    r = c.post('/api/running/garmin/connect', json={'mode': 'live', 'key': 'SYNTHETIC-KEY', 'expiry': '2027-06-01'})
    assert r.status_code == 200, r.get_data(as_text=True)


def test_fetch_not_connected_409(env):
    c, uid, app = env
    assert c.post('/api/running/health-shards/fetch', json={'days': 3}).status_code == 409


def test_fetch_live_mock_stores_and_counts_budget(env):
    c, uid, app = env
    # mock 返回官方响应形状（实连实测结构），经显式映射归一入库
    payloads = {
        'sleep': {'2026-11-18': {'sleepTimeSeconds': 24000}, '2026-11-19': {'sleepTimeSeconds': 22800},
                  '2026-11-20': {'sleepTimeSeconds': 25200}},
        'stress': {'2026-11-19': [{'values': {'overallStressLevel': 30}}]},
        'body_battery': {'2026-11-20': [{'bodyBatteryValuesArray': [[1795622400000, 55]]}]},
        'hrv': {'2026-11-20': {'hrvReadings': [{'hrvValue': 50}]}},
    }
    inst = make_factory(app, payloads=payloads)
    live_connect(c)
    r = c.post('/api/running/health-shards/fetch', json={'dates': ['2026-11-18', '2026-11-19', '2026-11-20']})
    assert r.status_code == 200, r.get_data(as_text=True)
    body = r.json
    # 3 天 × 4 指标＝12 次指标调用；有数据 6 条入库，无数据 6 条（no_data）
    assert body['fetched'] == 6
    assert body['stored'] == 6
    assert body['skipped'] == 0
    assert body['no_data'] == 6
    store = app.extensions['running_store']
    rows = { (r_['garmin_date'], r_['metric']): r_['value'] for r_ in store.health_shards(1) }
    # 映射结果：sleepTimeSeconds/60、overallStressLevel、最大 ts 对值、readings 均值
    assert rows[('2026-11-18', 'sleep')] == {'total_minutes': 400.0}
    assert rows[('2026-11-19', 'sleep')] == {'total_minutes': 380.0}
    assert rows[('2026-11-20', 'sleep')] == {'total_minutes': 420.0}
    assert rows[('2026-11-19', 'stress')] == {'avg': 30}
    assert rows[('2026-11-20', 'hrv')] == {'avg_ms': 50.0}
    assert rows[('2026-11-20', 'body_battery')] == {'end': 55}
    assert len(rows) == 6
    # 预算计数：12 次指标调用 × 1 次 HTTP 尝试
    with store.conn() as conn:
        st = conn.execute('SELECT budget_used FROM sync_state WHERE user_id=1').fetchone()
    assert st['budget_used'] == 12


def test_fetch_demo_synthetic(env):
    c, uid, app = env
    assert c.post('/api/running/garmin/connect', json={'mode': 'demo', 'expiry': '2027-06-01'}).status_code == 200
    r = c.post('/api/running/health-shards/fetch', json={'days': 2})
    assert r.status_code == 200, r.get_data(as_text=True)
    # 2 天 × 4 指标＝8 条合成分片（演示模式每指标必有值）
    assert r.json['fetched'] == 8
    assert r.json['stored'] == 8
    store = app.extensions['running_store']
    assert len(store.health_shards(1)) == 8


def test_fetch_cooldown_429(env):
    c, uid, app = env
    make_factory(app, payloads={'sleep': {'2026-11-20': {'sleepTimeSeconds': 60}}})
    live_connect(c)
    assert c.post('/api/running/health-shards/fetch', json={'dates': ['2026-11-20']}).status_code == 200
    # 冷却中（300s）
    assert c.post('/api/running/health-shards/fetch', json={'dates': ['2026-11-20']}).status_code == 429


def test_fetch_budget_exhausted_429(env):
    c, uid, app = env
    make_factory(app, payloads={'sleep': {'2026-11-20': {'sleepTimeSeconds': 60}}})
    live_connect(c)
    store = app.extensions['running_store']
    with store.conn() as conn:
        conn.execute("INSERT INTO sync_state (user_id, budget_day, budget_used) VALUES (1, date('now'), 100)")
    assert c.post('/api/running/health-shards/fetch', json={'dates': ['2026-11-20']}).status_code == 429


def test_fetch_owner_isolation(env):
    c, uid, app = env
    make_factory(app, payloads={'sleep': {'2026-11-20': {'sleepTimeSeconds': 6000}}})
    live_connect(c)
    assert c.post('/api/running/health-shards/fetch', json={'dates': ['2026-11-20']}).status_code == 200
    uid[0] = 2
    # user 2 未拉取，读不到 user 1 的数据
    assert c.get('/api/running/health-shards?range=2026-11-20..2026-11-20').json['days'] == []


def test_fetch_idempotent_upsert(env):
    c, uid, app = env
    make_factory(app, payloads={'sleep': {'2026-11-20': {'sleepTimeSeconds': 24000}}})
    live_connect(c)
    store = app.extensions['running_store']
    assert c.post('/api/running/health-shards/fetch', json={'dates': ['2026-11-20']}).status_code == 200
    # 清冷却后重拉（幂等 upsert，不新增行）
    with store.conn() as conn:
        conn.execute('UPDATE sync_state SET last_run_at=NULL WHERE user_id=1')
    # 改 payload 值验证 upsert 覆盖
    app.config['GARMIN_CLIENT_FACTORY'] = lambda key: HealthClient(key, payloads={'sleep': {'2026-11-20': {'sleepTimeSeconds': 25200}}})
    r = c.post('/api/running/health-shards/fetch', json={'dates': ['2026-11-20']})
    assert r.status_code == 200
    rows = store.health_shards(1, '2026-11-20', '2026-11-20')
    assert len(rows) == 1
    assert rows[0]['value'] == {'total_minutes': 420.0}


@pytest.mark.parametrize('body,code', [
    ({'days': 0}, 400), ({'days': 32}, 400), ({'days': '3'}, 400), ({'days': True}, 400),
    ({'dates': []}, 400), ({'dates': [1, 2]}, 400),
    ({'from': '2026-11-20', 'to': '2026-11-19'}, 400),
])
def test_fetch_invalid_body_400(env, body, code):
    c, uid, app = env
    make_factory(app, payloads={})
    live_connect(c)
    assert c.post('/api/running/health-shards/fetch', json=body).status_code == code


# ---------- 客户端 get_wellness_metric（mock transport） ----------

TOKEN = b'SYNTHETIC-TOKEN'  # 可打印 ASCII 无空白 → 通过 validate_key；非 JWT → ttl 86400


def _transport(payload_bytes):
    """POST（token 交换）返回有效 token；GET（健康数据）返回 payload。"""
    def t(method, url, headers):
        if method == 'POST':
            return 200, TOKEN
        return 200, payload_bytes
    return t


def test_client_wellness_paths_match_official_contract():
    """四指标 GET 路径须与官方 garmin/connect-personal-api-python 源码常量逐字节一致（禁猜回归门）。"""
    from running.garmin_client import (WELLNESS_SLEEP_PATH, WELLNESS_STRESS_PATH,
                                       WELLNESS_BODY_BATTERY_PATH, WELLNESS_HRV_PATH)
    assert WELLNESS_SLEEP_PATH == '/sleep-service/sleep/dailySleep?date={date}'
    assert WELLNESS_STRESS_PATH == '/usersummary-service/stats/stress/daily/{date}/{date}'
    assert WELLNESS_BODY_BATTERY_PATH == ('/wellness-service/wellness/bodyBattery/reports/daily'
                                          '?startDate={date}&endDate={date}')
    assert WELLNESS_HRV_PATH == '/hrv-service/hrv/{date}'
    seen = []

    def t(method, url, headers):
        seen.append((method, url))
        if method == 'POST':
            return 200, TOKEN
        return 200, b'{"x": 1}'
    client = GarminClient('SYNTHETIC-KEY', transport=t, fit_transport=t)
    d = '2026-11-20'
    for metric in ('sleep', 'stress', 'body_battery', 'hrv'):
        assert client.get_wellness_metric(metric, d) == {'x': 1}
    gets = [u for (m, u) in seen if m == 'GET']
    assert gets == [BASE + p.format(date=d) for p in WELLNESS_METRIC_PATHS.values()]


def test_client_get_wellness_metric_parses_json():
    payload = json.dumps({'total_minutes': 400}).encode()
    client = GarminClient('SYNTHETIC-KEY', transport=_transport(payload), fit_transport=_transport(payload))
    out = client.get_wellness_metric('sleep', '2026-11-20')
    assert out == {'total_minutes': 400}


def test_client_get_wellness_metric_empty_body_none():
    """空响应＝当日无数据（官方 client 对空响应返回 None 的语义）。"""
    client = GarminClient('SYNTHETIC-KEY', transport=_transport(b''), fit_transport=_transport(b''))
    assert client.get_wellness_metric('sleep', '2026-11-20') is None


def test_client_get_wellness_metric_list_payload_passthrough():
    """list 响应原样返回（单日归属由 health_shards.parse_health_payload 负责）。"""
    payload = json.dumps([{'avg': 30}]).encode()
    client = GarminClient('SYNTHETIC-KEY', transport=_transport(payload), fit_transport=_transport(payload))
    assert client.get_wellness_metric('stress', '2026-11-20') == [{'avg': 30}]


def test_client_get_wellness_metric_401_refresh_retry():
    """健康 GET 401 → 刷新 token 重试一次成功。序列：POST token→GET 401→POST token→GET 200。"""
    payload = json.dumps({'avg_ms': 50}).encode()
    seq = iter([('POST', 200, TOKEN), ('GET', 401, b''), ('POST', 200, TOKEN), ('GET', 200, payload)])
    def t(method, url, headers):
        m, status, body = next(seq)
        assert m == method, '调用序列不符'
        return status, body
    client = GarminClient('SYNTHETIC-KEY', transport=t, fit_transport=t)
    out = client.get_wellness_metric('hrv', '2026-11-20')
    assert out == {'avg_ms': 50}


def test_client_get_wellness_metric_invalid_date_or_metric():
    client = GarminClient('SYNTHETIC-KEY', transport=_transport(b'{}'), fit_transport=_transport(b'{}'))
    with pytest.raises(ValueError):
        client.get_wellness_metric('sleep', '2026-13-99')  # 非法日期（长度 10 但月/日越界）
    with pytest.raises(ValueError):
        client.get_wellness_metric('sleep', 20261120)  # 非字符串
    with pytest.raises(ValueError):
        client.get_wellness_metric('sleep', '2026-11-20..x')  # 非 ISO
    with pytest.raises(ValueError):
        client.get_wellness_metric('bogus_metric', '2026-11-20')  # 未知指标


def test_client_get_wellness_metric_bad_payload():
    client = GarminClient('SYNTHETIC-KEY', transport=_transport(b'[1,2,3]'), fit_transport=_transport(b'[1,2,3]'))
    assert client.get_wellness_metric('sleep', '2026-11-20') == [1, 2, 3]
    client2 = GarminClient('SYNTHETIC-KEY', transport=_transport(b'42'), fit_transport=_transport(b'42'))
    with pytest.raises(GarminError):
        client2.get_wellness_metric('sleep', '2026-11-20')  # JSON 标量＝结构不符


# ---------- 演示客户端 get_wellness_metric ----------

def test_demo_get_wellness_metric_per_metric():
    from running.garmin_client import DemoGarminClient
    c = DemoGarminClient()
    for metric in HEALTH_METRICS:
        v = c.get_wellness_metric(metric, '2026-11-20')
        # 官方形状：sleep/hrv 为 dict，stress/body_battery 为单元素 list
        assert isinstance(v, (dict, list)) and v
    # 确定性：同日期＋同指标 → 同值
    assert c.get_wellness_metric('sleep', '2026-11-20') == c.get_wellness_metric('sleep', '2026-11-20')
    # 不同指标派生值不同（seed 含指标名）
    assert c.get_wellness_metric('sleep', '2026-11-20') != c.get_wellness_metric('hrv', '2026-11-20')
    with pytest.raises(ValueError):
        c.get_wellness_metric('bogus_metric', '2026-11-20')
    with pytest.raises(ValueError):
        c.get_wellness_metric('sleep', 'bad-date')
