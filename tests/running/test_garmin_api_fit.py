"""切片A 佳明 API FIT 下载＋导入（mock 客户端，零真实佳明调用）。AGPL-3.0

契约（本文件守护）：
- 旗标关＝零行为变化：端点 404（无论有无连接）；
- 旗标开：activity_id 须为正整数（路径注入防御）；无连接 409；demo 400；
  live＋mock：裸 FIT / zip 包裹 FIT → 201 imported（source='garmin_api'、subtype 显式映射、
  garmin_activity_id、file_sha256）；sub_sport 未知/缺失 → subtype NULL（不推断）；
  重复下载 → 200 duplicate（去重键不变）；下载失败 → 502；冷却 429；预算 429（每次 HTTP 尝试计 1）；
- 客户端：下载路径 /download-service/files/activity/{id}、Bearer 头、401 刷新重试、10 MiB 上限、ID 防御；
- unwrap：裸透传 / 单 .fit zip / 多 fit 拒绝 / 路径穿越拒绝 / 无 fit 拒绝 / 损坏 zip 拒绝；
- 自动同步 tick：双旗开 → 新活动补下载＋导入（enriched：subtype 仅当 NULL、source 标 garmin_api）；
  API-FIT 旗关 → 零下载调用（行为不变）。
"""
import hashlib
import io
import zipfile
from datetime import datetime, timezone

import pytest

from running.garmin_client import BASE, GarminClient, GarminError
from running.garmin_api_fit import unwrap_garmin_fit
from running.garmin_sync import AutoSyncScheduler
from running.key_vault import KeyVault
from test_activities import web

BEARER = ''.join(chr(c) for c in [66, 101, 97, 114, 101, 114, 32])


class FitClient:
    """模拟 live 客户端：list_activities 返回单活动（id=77）；
    download_activity_fit 返回预置 FIT 字节（或抛预置错误）；
    set_count_call 接预算计量（每次 HTTP 尝试计 1）。"""

    def __init__(self, key, activity_id=77, fit_bytes=None, download_error=None):
        self.key = key
        self.activity_id = activity_id
        self.fit_bytes = fit_bytes
        self.download_error = download_error
        self.count = None
        self.downloads = []
        self.list_calls = 0

    def set_count_call(self, fn):
        self.count = fn

    def _c(self):
        if self.count is not None:
            self.count()

    def test_key(self):
        self._c()

    def list_activities(self, start=0, limit=100):
        self.list_calls += 1
        self._c()  # token 交换
        self._c()  # 活动 GET
        return [dict(activityId=self.activity_id, startTimeGMT='2026-11-16 06:00:00',
                     activityType={'typeKey': 'running'}, distance=5000, duration=1800)]

    def download_activity_fit(self, activity_id):
        self.downloads.append(activity_id)
        self._c()  # 1 次 HTTP 尝试
        if self.download_error is not None:
            raise self.download_error
        if self.fit_bytes is None or str(activity_id) != str(self.activity_id):
            raise GarminError('not found', status=404)
        return self.fit_bytes


def make_factory(app, **kw):
    instances = []

    def factory(key):
        c = FitClient(key, **kw)
        instances.append(c)
        return c

    app.config['GARMIN_CLIENT_FACTORY'] = factory
    return instances


def zip_wrap(fit_bytes):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('activity.fit', fit_bytes)
    return buf.getvalue()


@pytest.fixture()
def env(web, monkeypatch):
    """web fixture（fake g.current_user）＋三旗开＋vault 主密钥合成（不触真实钥匙串）。"""
    c, uid, app = web
    monkeypatch.setattr(KeyVault, '_master', lambda self: b'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=')
    app.config['GARMIN_API_FIT_ENABLED'] = True
    app.config['GARMIN_LIVE_ENABLED'] = True
    return c, uid, app


def live_connect(c):
    r = c.post('/api/running/garmin/connect', json={'mode': 'live', 'key': 'SYNTHETIC-KEY', 'expiry': '2027-06-01'})
    assert r.status_code == 200, r.get_data(as_text=True)


# ---------- 旗标门控与参数防御 ----------

def test_flag_off_endpoint_404_zero_behavior(web, monkeypatch):
    """旗标关＝零行为变化：端点 404（无论有无连接）。"""
    c, uid, app = web
    monkeypatch.setattr(KeyVault, '_master', lambda self: b'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=')
    assert c.post('/api/running/garmin/fit-download', json={'activity_id': 1}).status_code == 404
    assert c.post('/api/running/garmin/connect', json={'mode': 'demo', 'expiry': '2027-06-01'}).status_code == 200
    assert c.post('/api/running/garmin/fit-download', json={'activity_id': 1}).status_code == 404


def test_flag_on_not_connected_409(env):
    c, uid, app = env
    assert c.post('/api/running/garmin/fit-download', json={'activity_id': 1}).status_code == 409


def test_flag_on_demo_rejected_400(env):
    c, uid, app = env
    assert c.post('/api/running/garmin/connect', json={'mode': 'demo', 'expiry': '2027-06-01'}).status_code == 200
    r = c.post('/api/running/garmin/fit-download', json={'activity_id': 1})
    assert r.status_code == 400
    assert '演示模式' in r.json['error']


@pytest.mark.parametrize('bad', ['1/../2', '-1', '0', 'abc', '', None, True, 1.5, [1]])
def test_flag_on_invalid_activity_id_400(env, bad):
    c, uid, app = env
    make_factory(app, fit_bytes=b'x')
    live_connect(c)
    assert c.post('/api/running/garmin/fit-download', json={'activity_id': bad}).status_code == 400


# ---------- 导入路径（mock live） ----------

def test_flag_on_import_raw_fit_201(env, synthetic_fit):
    """裸 FIT → 201 imported：source='garmin_api'、subtype 映射、garmin_activity_id、sha256。"""
    c, uid, app = env
    fit = synthetic_fit(sub_sport=1)  # treadmill
    make_factory(app, fit_bytes=fit)
    live_connect(c)
    r = c.post('/api/running/garmin/fit-download', json={'activity_id': 77})
    assert r.status_code == 201, r.get_data(as_text=True)
    assert r.json['status'] == 'imported'
    acts = c.get('/api/running/activities').json['activities']
    assert len(acts) == 1
    a = acts[0]
    assert a['source'] == 'garmin_api'
    assert a['subtype'] == 'treadmill'
    assert a['garmin_activity_id'] == '77'
    assert a['file_sha256'] == hashlib.sha256(fit).hexdigest()
    assert a['sport'] == 'running'


def test_flag_on_import_zip_wrapped_201(env, synthetic_fit):
    """参照实现返回 zip 包裹 FIT → 解包导入成功。"""
    c, uid, app = env
    fit = synthetic_fit(sub_sport=4)  # track（FIT 枚举 3=trail、4=track）
    make_factory(app, fit_bytes=zip_wrap(fit))
    live_connect(c)
    r = c.post('/api/running/garmin/fit-download', json={'activity_id': 77})
    assert r.status_code == 201, r.get_data(as_text=True)
    a = c.get('/api/running/activities').json['activities'][0]
    assert a['subtype'] == 'track'
    assert a['source'] == 'garmin_api'


def test_flag_on_unknown_sub_sport_subtype_null(env, synthetic_fit):
    """sub_sport 未知/缺失 → subtype 保持 NULL（不推断）。"""
    c, uid, app = env
    fit = synthetic_fit(sub_sport=None)
    make_factory(app, fit_bytes=fit)
    live_connect(c)
    r = c.post('/api/running/garmin/fit-download', json={'activity_id': 77})
    assert r.status_code == 201, r.get_data(as_text=True)
    a = c.get('/api/running/activities').json['activities'][0]
    assert a['subtype'] is None


def test_flag_on_duplicate_download_200(env, synthetic_fit):
    """重复下载 → 200 duplicate（去重键不变），不产生重复行。"""
    c, uid, app = env
    fit = synthetic_fit(sub_sport=1)
    make_factory(app, fit_bytes=fit)
    live_connect(c)
    assert c.post('/api/running/garmin/fit-download', json={'activity_id': 77}).status_code == 201
    store = app.extensions['running_store']
    with store.conn() as conn:
        conn.execute('UPDATE sync_state SET last_run_at=NULL WHERE user_id=1')  # 绕过冷却
    r = c.post('/api/running/garmin/fit-download', json={'activity_id': 77})
    assert r.status_code == 200
    assert r.json['status'] == 'duplicate'
    assert len(c.get('/api/running/activities').json['activities']) == 1


def test_flag_on_download_failure_502(env):
    c, uid, app = env
    make_factory(app, download_error=GarminError('upstream', status=404))
    live_connect(c)
    r = c.post('/api/running/garmin/fit-download', json={'activity_id': 77})
    assert r.status_code == 502
    assert c.get('/api/running/activities').json['activities'] == []


def test_flag_on_cooldown_429(env, synthetic_fit):
    """与同步共用冷却账本：300s 内第二次 → 429。"""
    c, uid, app = env
    make_factory(app, fit_bytes=synthetic_fit(sub_sport=1))
    live_connect(c)
    assert c.post('/api/running/garmin/fit-download', json={'activity_id': 77}).status_code == 201
    r = c.post('/api/running/garmin/fit-download', json={'activity_id': 77})
    assert r.status_code == 429


def test_flag_on_budget_exhausted_429(env, synthetic_fit):
    """预算耗尽 → 429（每次 HTTP 尝试计 1，与同步同一账本）。"""
    c, uid, app = env
    make_factory(app, fit_bytes=synthetic_fit(sub_sport=1))
    live_connect(c)
    store = app.extensions['running_store']
    with store.conn() as conn:
        conn.execute("INSERT INTO sync_state (user_id, budget_day, budget_used) VALUES (1, date('now'), 100)")
    r = c.post('/api/running/garmin/fit-download', json={'activity_id': 77})
    assert r.status_code == 429


def test_flag_on_budget_counted_per_attempt(env, synthetic_fit):
    """预算计数：mock 下载 1 次 HTTP 尝试 → budget_used=1。"""
    c, uid, app = env
    make_factory(app, fit_bytes=synthetic_fit(sub_sport=1))
    live_connect(c)
    assert c.post('/api/running/garmin/fit-download', json={'activity_id': 77}).status_code == 201
    store = app.extensions['running_store']
    with store.conn() as conn:
        st = conn.execute('SELECT budget_day, budget_used FROM sync_state WHERE user_id=1').fetchone()
    assert st['budget_used'] == 1


# ---------- 客户端下载面（mock transport，零真实调用） ----------

def test_client_download_path_bearer_and_401_refresh():
    calls = []
    tokens = []

    def transport(method, url, headers):
        tokens.append(headers.get('Authorization'))
        return 200, b'{"access_token": "***", "expires_in": 3600}'

    def fit_transport(method, url, headers):
        calls.append((method, url, headers))
        if len(calls) == 1:
            return 401, b''
        return 200, b'FITDATA'

    client = GarminClient('SYNTHETIC-KEY', transport=transport, fit_transport=fit_transport,
                          sleep=lambda _: None)
    assert client.download_activity_fit(42) == b'FITDATA'
    assert calls[0][0] == 'GET'
    assert calls[0][1] == BASE + '/download-service/files/activity/42'
    assert calls[0][2]['Accept'] == '*/*'
    assert calls[0][2]['Authorization'].startswith(BEARER)
    assert len(calls) == 2  # 401 → 刷新 token 重试一次
    assert len(tokens) == 2  # token 交换两次


def test_client_download_rejects_bad_ids():
    client = GarminClient('SYNTHETIC-KEY', transport=lambda *a: (200, b'{}'),
                          fit_transport=lambda *a: (200, b'x'), sleep=lambda _: None)
    for bad in ('../etc/passwd', '-1', '0', 'abc', '', None, True, 1.5):
        with pytest.raises(ValueError):
            client.download_activity_fit(bad)


def test_client_download_size_cap():
    client = GarminClient('SYNTHETIC-KEY',
                          transport=lambda *a: (200, b'{"access_token": "***", "expires_in": 3600}'),
                          fit_transport=lambda *a: (200, b'x' * (10 * 1024 * 1024 + 1)),
                          sleep=lambda _: None)
    with pytest.raises(GarminError):
        client.download_activity_fit(1)


# ---------- unwrap 安全 ----------

def test_unwrap_raw_passthrough():
    assert unwrap_garmin_fit(b'FITDATA') == b'FITDATA'


def test_unwrap_single_fit_zip(synthetic_fit):
    fit = synthetic_fit()
    assert unwrap_garmin_fit(zip_wrap(fit)) == fit


def test_unwrap_rejects_multiple_fit():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        zf.writestr('a.fit', b'x')
        zf.writestr('b.fit', b'y')
    with pytest.raises(ValueError):
        unwrap_garmin_fit(buf.getvalue())


def test_unwrap_rejects_path_traversal():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        zf.writestr('../evil.fit', b'x')
    with pytest.raises(ValueError):
        unwrap_garmin_fit(buf.getvalue())


def test_unwrap_rejects_no_fit():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        zf.writestr('readme.txt', b'x')
    with pytest.raises(ValueError):
        unwrap_garmin_fit(buf.getvalue())


def test_unwrap_rejects_corrupt_zip():
    with pytest.raises(ValueError):
        unwrap_garmin_fit(b'PK\x03\x04garbage')


# ---------- 自动同步 tick 集成 ----------

def test_autosync_both_flags_supplementary_enrich(env, synthetic_fit):
    """双旗开：tick 摘要入库后对新活动补下载＋导入（enriched：subtype 补全、source 标 garmin_api）。"""
    c, uid, app = env
    app.config['GARMIN_AUTO_SYNC_ENABLED'] = True
    fit = synthetic_fit(sub_sport=2)  # street
    instances = make_factory(app, fit_bytes=fit)
    live_connect(c)
    store = app.extensions['running_store']
    vault = app.extensions['running_garmin_vault']
    now = datetime.now(timezone.utc)
    with store.conn() as conn:
        conn.execute('INSERT INTO sync_state (user_id, auto_enabled, interval_hours, next_run_at) '
                     'VALUES (1, 1, 6, ?)', (now.isoformat(),))
    from unittest.mock import patch
    from running import webhook
    with patch.object(webhook, 'deliver', wraps=webhook.deliver) as deliver:
        AutoSyncScheduler(app, store, None, vault).run_tick()
    deliver.assert_called_once()
    assert deliver.call_args.args[0] is app
    assert instances[-1].downloads == ['77']  # _normalize 转 str
    acts = c.get('/api/running/activities').json['activities']
    assert len(acts) == 1
    a = acts[0]
    assert a['source'] == 'garmin_api'  # 摘要行被补全为 FIT 支撑
    assert a['subtype'] == 'street'
    assert a['garmin_activity_id'] == '77'
    with store.conn() as conn:
        st = conn.execute('SELECT status FROM sync_state WHERE user_id=1').fetchone()
    assert st['status'] == 'ok'


def test_api_fit_mouth_forwards_app(env, synthetic_fit, monkeypatch):
    """r69b：同步线程补导 FIT 这一口必须把真 app 递到 store.add。

    摘要行与 FIT 行的去重键若不一致，这里会造出新行；不传 app 就会落进
    webhook.skip_missing_app（可见但投不出去）。故按接线钉死：传的是那个 app 对象。
    """
    c, uid, app = env
    store = app.extensions['running_store']
    seen = []
    real_add = store.add

    def spy(user, activity, laps=None, **kw):
        seen.append(kw.get('app'))
        return real_add(user, activity, laps, **kw)

    monkeypatch.setattr(store, 'add', spy)
    from running.garmin_api_fit import import_api_fit
    from running import webhook
    # skipped 只在「开态」有意义：2.32.2 起关态（旗标关/端点缺/密钥不足）不再计数——
    # 否则 /api/health 的 skipped 会把「管理员配置成关闭」与「入库没把 app 传下来」混成
    # 一桶，而后者才是本测试要盯的缺陷形态。显式造开态真值，monkeypatch 自动复原不外泄。
    monkeypatch.setattr(webhook, '_CONFIGURED', True)
    base = webhook.stats()['skipped']
    status, _reason = import_api_fit(uid[0], synthetic_fit(sub_sport=2), store, {}, 901, app=app)
    assert status == 'imported' and seen == [app]
    assert webhook.stats()['skipped'] == base  # 带 app 不走跳过分支
    # 开态下不传 app 必须让 skipped+1（可见、不静默）；换起始时间避开去重键
    status, _reason = import_api_fit(uid[0], synthetic_fit(sub_sport=2, start=1163980800),
                                     store, {}, 902)
    assert status == 'imported' and seen == [app, None]
    assert webhook.stats()['skipped'] == base + 1


def test_autosync_api_fit_flag_off_zero_behavior(env, synthetic_fit):
    """任一旗标关＝零行为：tick 不发起任何 FIT 下载（摘要行为不变）。"""
    c, uid, app = env
    app.config['GARMIN_AUTO_SYNC_ENABLED'] = True
    app.config['GARMIN_API_FIT_ENABLED'] = False  # API-FIT 旗关
    instances = make_factory(app, fit_bytes=synthetic_fit(sub_sport=2))
    live_connect(c)
    store = app.extensions['running_store']
    vault = app.extensions['running_garmin_vault']
    now = datetime.now(timezone.utc)
    with store.conn() as conn:
        conn.execute('INSERT INTO sync_state (user_id, auto_enabled, interval_hours, next_run_at) '
                     'VALUES (1, 1, 6, ?)', (now.isoformat(),))
    AutoSyncScheduler(app, store, None, vault).run_tick()
    assert instances[-1].downloads == []  # 零下载调用
    acts = c.get('/api/running/activities').json['activities']
    assert len(acts) == 1
    assert acts[0]['source'] == 'api'  # 仅摘要行，行为不变
    assert acts[0]['subtype'] is None
