"""r23 历史圈数补采单测（mock 下载，零真实佳明调用；r24 扩围候选白名单）。AGPL-3.0

契约（本文件守护）：
- 旗标关＝零行为变化：POST /api/running/garmin/lap-backfill → 404；/garmin 状态无 lap_backfill 键；
- 旗标开：无连接 409；demo 400；limit 1..50 防御；
- 补缺不覆盖：只动白名单来源（'garmin_api' 新通路＋'api' 旧网页 API 摘要通路，r24）＋带佳明 ID＋
  当前零圈的本人行；已有圈/subtype 一字不动；
  fit/zip/manual/demo 行与无 ID 行零下载；
- 幂等重跑：补过的行不再进候选（scanned=0）；
- 预算：开始即耗尽 429（零下载）；中途耗尽 200＋budget_hit＋remaining；每条计 1（共享账本）；
- 冷却：与手动同步互斥（补采后同步 429／同步后补采 429）；
- 单条失败（解析/下载 404）只计 failed 不中断；401/403 → 标记连接 invalid 并立即停批；
- r22 解析旗标（LAPS_IMPORT_ENABLED）未开 → 下载了但不写圈（skipped＋响应明示）。
"""
import pytest

from running import track_import as _ti
from running.garmin_client import GarminError
from running.key_vault import KeyVault
from test_activities import web


class LapClient:
    """mock live 客户端：download_activity_fit 按预置映射返回 FIT 字节或抛预置错误。
    set_count_call 接真实预算计量（每次 HTTP 尝试计 1）——与 BackfillClient/FitClient 同一约定。"""

    def __init__(self, key, fits=None, errors=None, sync_items=()):
        self.fits = fits or {}
        self.errors = errors or {}
        self.sync_items = list(sync_items)
        self.count = None
        self.downloads = []
        self.sync_calls = 0

    def set_count_call(self, fn):
        self.count = fn

    def _c(self):
        if self.count is not None:
            self.count()

    def test_key(self):
        self._c()

    def list_activities(self, start=0, limit=100):
        self.sync_calls += 1
        self._c()  # 同真实客户端：先计数再发请求
        return self.sync_items

    def download_activity_fit(self, activity_id):
        aid = str(activity_id)
        self._c()  # 1 次 HTTP 尝试：与真实 GarminClient.counted() 同序（先计数再发请求）
        self.downloads.append(aid)
        if aid in self.errors:
            raise self.errors[aid]
        if aid not in self.fits:
            raise GarminError('not found', status=404)
        return self.fits[aid]


def make_factory(app, **kw):
    instances = []

    def factory(key):
        c = LapClient(key, **kw)
        instances.append(c)
        return c

    app.config['GARMIN_CLIENT_FACTORY'] = factory
    return instances


@pytest.fixture()
def env(web, monkeypatch):
    """web fixture＋LAP_BACKFILL_ENABLED 开＋live 旗标＋r22 解析旗标开＋vault 主密钥合成。"""
    c, uid, app = web
    monkeypatch.setattr(KeyVault, '_master', lambda self: b'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=')
    app.config['LAP_BACKFILL_ENABLED'] = True
    app.config['GARMIN_LIVE_ENABLED'] = True
    _ti.LAPS_IMPORT_ENABLED = True
    yield c, uid, app
    _ti.LAPS_IMPORT_ENABLED = False


def live_connect(c):
    r = c.post('/api/running/garmin/connect',
               json={'mode': 'live', 'key': 'SYNTHETIC-KEY', 'expiry': '2027-06-01'})
    assert r.status_code == 200, r.get_data(as_text=True)


def clear_cooldown(store, uid=1):
    with store.conn() as conn:
        conn.execute('UPDATE sync_state SET last_run_at=NULL WHERE user_id=?', (uid,))


def seed(store, uid, start, garmin_id=None, source='garmin_api', subtype=None, laps=(), **kw):
    """种一行活动（可选预置圈/子类型）。"""
    row, _created = store.add(uid, dict(start_time=start, sport='running', distance_m=5000,
                                        duration_s=1800, avg_hr=140, source=source,
                                        garmin_activity_id=garmin_id, subtype=subtype, **kw))
    if laps:
        with store.conn() as conn:
            for lap in laps:
                store._insert_lap(conn, uid, row['id'], lap)
    return row


def lap_rows(store, uid, aid):
    with store.conn() as conn:
        return [dict(r) for r in conn.execute(
            'SELECT * FROM laps WHERE user_id=? AND activity_id=? ORDER BY lap_index', (uid, aid))]


def fit3(synthetic_fit_laps):
    """三圈夹具（含一行缺心率）。"""
    return synthetic_fit_laps([
        {'start_time': 1163808000, 'elapsed_s': 300.0, 'timer_s': 300.0, 'distance_m': 1000.0, 'hr': 150},
        {'start_time': 1163808300, 'elapsed_s': 312.0, 'timer_s': 310.0, 'distance_m': 1000.0, 'hr': 155},
        {'start_time': 1163808612, 'elapsed_s': 297.0, 'timer_s': 295.0, 'distance_m': 990.0},
    ], session_distance_m=4990.0, session_timer_s=1588.0)


# ---------- 旗标门控（关＝零行为变化） ----------

def test_flag_off_endpoint_404_and_status_has_no_key(web, monkeypatch):
    c, uid, app = web
    monkeypatch.setattr(KeyVault, '_master', lambda self: b'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=')
    assert app.config['LAP_BACKFILL_ENABLED'] is False
    assert c.post('/api/running/garmin/lap-backfill', json={}).status_code == 404
    assert 'lap_backfill' not in c.get('/api/running/garmin').json
    assert c.post('/api/running/garmin/connect',
                  json={'mode': 'demo', 'expiry': '2027-06-01'}).status_code == 200
    assert c.post('/api/running/garmin/lap-backfill', json={}).status_code == 404
    body = c.get('/api/running/garmin').json
    assert 'lap_backfill' not in body, sorted(body)
    assert sorted(body) == ['days_remaining', 'expiry', 'mode', 'notice', 'renewal_due',
                            'status', 'sync'], '关态状态键集＝基线'


def test_flag_on_status_advertising(web, monkeypatch):
    """开态：状态端点 additive 多 lap_backfill 键（待补数＋上限），供佳明页渲染按钮。"""
    c, uid, app = web
    monkeypatch.setattr(KeyVault, '_master', lambda self: b'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=')
    app.config['LAP_BACKFILL_ENABLED'] = True
    store = app.extensions['running_store']
    seed(store, 1, '2026-11-01T06:00:00+00:00', garmin_id='1001')
    seed(store, 1, '2026-11-02T06:00:00+00:00', garmin_id='1002', laps=[
        {'lap_index': 0, 'start_time': '2026-11-02T06:00:00+00:00', 'distance_m': 1000.0,
         'duration_s': 300.0, 'avg_hr': 150.0}])
    body = c.get('/api/running/garmin').json
    assert body['lap_backfill'] == {'pending': 1, 'limit_default': 20, 'limit_max': 50}, body['lap_backfill']


# ---------- 前置错误 ----------

def test_flag_on_not_connected_409(env):
    c, uid, app = env
    assert c.post('/api/running/garmin/lap-backfill', json={}).status_code == 409


def test_flag_on_demo_rejected_400(env):
    """演示模式零卷入：demo 连接 → 400（文案复用既有语义），且一个下载都不发。"""
    c, uid, app = env
    instances = make_factory(app, fits={})
    assert c.post('/api/running/garmin/connect',
                  json={'mode': 'demo', 'expiry': '2027-06-01'}).status_code == 200
    r = c.post('/api/running/garmin/lap-backfill', json={})
    assert r.status_code == 400
    assert '演示模式' in r.json['error']
    assert instances == []  # 未建任何客户端 → 零网络面


@pytest.mark.parametrize('bad', [0, -1, 51, 1.5, '3', True, None])
def test_flag_on_invalid_limit_400(env, bad):
    c, uid, app = env
    make_factory(app, fits={})
    live_connect(c)
    assert c.post('/api/running/garmin/lap-backfill', json={'limit': bad}).status_code == 400


def test_flag_on_non_object_body_400(env):
    c, uid, app = env
    make_factory(app, fits={})
    live_connect(c)
    assert c.post('/api/running/garmin/lap-backfill', json=[1, 2]).status_code == 400


# ---------- 补缺不覆盖 ----------

def test_backfill_fills_zero_lap_rows_only(env, synthetic_fit_laps):
    """只补白名单来源（r24 含 legacy 'api'）＋带 ID＋当前零圈的本人行；
    非白名单来源/无 ID/软删行零下载。"""
    c, uid, app = env
    fit = fit3(synthetic_fit_laps)
    instances = make_factory(app, fits={'2001': fit, '2002': fit, '2006': fit})
    live_connect(c)
    store = app.extensions['running_store']
    a = seed(store, 1, '2026-11-01T06:00:00+00:00', garmin_id='2001')
    b = seed(store, 1, '2026-11-02T06:00:00+00:00', garmin_id='2002')
    seed(store, 1, '2026-11-03T06:00:00+00:00', garmin_id='2003', source='zip')       # 非白名单
    seed(store, 1, '2026-11-04T06:00:00+00:00', garmin_id=None)                        # 无佳明 ID
    d = seed(store, 1, '2026-11-05T06:00:00+00:00', garmin_id='2005', source='demo')  # demo 行
    e = seed(store, 1, '2026-11-06T06:00:00+00:00', garmin_id='2006', source='api')   # r24 legacy 行
    r = c.post('/api/running/garmin/lap-backfill', json={})
    assert r.status_code == 200, r.get_data(as_text=True)
    body = r.json
    assert body['scanned'] == 3 and body['backfilled'] == 3 and body['skipped'] == 0
    assert body['failed'] == 0 and body['remaining'] == 0 and body['budget_hit'] is False
    assert body['laps_parse_enabled'] is True
    assert sorted(instances[-1].downloads) == ['2001', '2002', '2006']  # zip/无 ID/demo 行零下载
    assert len(lap_rows(store, 1, a['id'])) == 3 and len(lap_rows(store, 1, b['id'])) == 3
    assert len(lap_rows(store, 1, e['id'])) == 3, "r24：legacy 'api' 行同样被补上圈"
    assert lap_rows(store, 1, d['id']) == []
    with store.conn() as conn:  # 预算：每行 1 次 HTTP 尝试
        st = conn.execute('SELECT budget_used FROM sync_state WHERE user_id=1').fetchone()
    assert st['budget_used'] == 3


def test_backfill_never_overwrites_existing_values(env, synthetic_fit_laps):
    """补缺不覆盖：行已有 subtype/已有圈 → 已有值一字不动（enrich_activity 仅补缺语义）。"""
    c, uid, app = env
    fit = fit3(synthetic_fit_laps)  # FIT session 无 sub_sport → 若有值必须保持不被改写
    make_factory(app, fits={'3001': fit, '3002': fit})
    live_connect(c)
    store = app.extensions['running_store']
    # 3001：subtype 已有值＋零圈 → 只补圈，subtype 不动
    a = seed(store, 1, '2026-11-01T06:00:00+00:00', garmin_id='3001', subtype='trail')
    # 3002：已有圈（不同值）→ 根本不进候选，原圈逐字保留
    b = seed(store, 1, '2026-11-02T06:00:00+00:00', garmin_id='3002', laps=[
        {'lap_index': 0, 'start_time': '2026-11-02T06:00:00+00:00', 'distance_m': 4211.0,
         'duration_s': 1234.0, 'avg_hr': 177.0}])
    before = lap_rows(store, 1, b['id'])
    r = c.post('/api/running/garmin/lap-backfill', json={})
    assert r.status_code == 200
    assert r.json['scanned'] == 1 and r.json['backfilled'] == 1
    with store.conn() as conn:
        assert conn.execute('SELECT subtype FROM activities WHERE id=?', (a['id'],)).fetchone()[0] == 'trail'
    rows = lap_rows(store, 1, a['id'])
    assert [x['lap_index'] for x in rows] == [0, 1, 2]
    assert rows[0]['distance_m'] == 1000.0 and rows[0]['avg_hr'] == 150.0
    assert rows[2]['avg_hr'] is None, '缺测圈保持 None（不造数）'
    assert lap_rows(store, 1, b['id']) == before, '已有圈行绝不覆盖'


def test_backfill_owner_isolation(env, synthetic_fit_laps):
    c, uid, app = env
    fit = fit3(synthetic_fit_laps)
    instances = make_factory(app, fits={'4001': fit, '4002': fit})
    live_connect(c)
    store = app.extensions['running_store']
    mine = seed(store, 1, '2026-11-01T06:00:00+00:00', garmin_id='4001')
    theirs = seed(store, 2, '2026-11-02T06:00:00+00:00', garmin_id='4002')
    r = c.post('/api/running/garmin/lap-backfill', json={})
    assert r.status_code == 200 and r.json['backfilled'] == 1
    assert instances[-1].downloads == ['4001']
    assert len(lap_rows(store, 1, mine['id'])) == 3
    assert lap_rows(store, 2, theirs['id']) == [], '他人行零牵连'


def test_backfill_idempotent_rerun(env, synthetic_fit_laps):
    """幂等：补过的行不再进候选；无圈源文件的行仍留在 remaining（诚实口径）。"""
    c, uid, app = env
    fit = fit3(synthetic_fit_laps)
    plain = synthetic_fit_laps([], session_distance_m=3000.0, session_timer_s=1200.0)
    instances = make_factory(app, fits={'5001': fit, '5002': plain})
    live_connect(c)
    store = app.extensions['running_store']
    seed(store, 1, '2026-11-01T06:00:00+00:00', garmin_id='5001')
    seed(store, 1, '2026-11-02T06:00:00+00:00', garmin_id='5002')
    r = c.post('/api/running/garmin/lap-backfill', json={})
    assert r.status_code == 200, r.get_data(as_text=True)
    assert r.json['scanned'] == 2 and r.json['backfilled'] == 1 and r.json['skipped'] == 1
    assert r.json['remaining'] == 1, '源文件本就无 Lap 记录 → 仍缺圈（不造数）'
    clear_cooldown(store)
    r2 = c.post('/api/running/garmin/lap-backfill', json={})
    assert r2.status_code == 200
    assert r2.json['scanned'] == 1 and r2.json['backfilled'] == 0 and r2.json['remaining'] == 1
    assert instances[-1].downloads == ['5002'], '已补上圈的 5001 重跑不再下载'


# ---------- 账本共享（预算/冷却） ----------

def test_backfill_cooldown_blocks_manual_sync(env, synthetic_fit_laps):
    """账本共享不旁路：补采与手动同步互斥冷却（同一 sync_state.last_run_at＋COOLDOWN_SECONDS）。"""
    c, uid, app = env
    # 手动同步只在 GARMIN_AUTO_SYNC_ENABLED 开时才检查账本（基线语义）；补采自身恒 enforce。
    app.config['GARMIN_AUTO_SYNC_ENABLED'] = True
    fit = fit3(synthetic_fit_laps)
    make_factory(app, fits={'6001': fit},
                 sync_items=[dict(activityId=6001, startTimeGMT='2026-11-16 06:00:00',
                                  activityType={'typeKey': 'running'}, distance=5000, duration=1800)])
    live_connect(c)
    store = app.extensions['running_store']
    seed(store, 1, '2026-11-01T06:00:00+00:00', garmin_id='6001')
    assert c.post('/api/running/garmin/lap-backfill', json={}).status_code == 200
    assert c.post('/api/running/garmin/sync', json={}).status_code == 429  # 补采 → 同步被冷却
    # 反向：清冷却后先同步，再补采 → 429
    clear_cooldown(store)
    assert c.post('/api/running/garmin/sync', json={}).status_code == 200
    r = c.post('/api/running/garmin/lap-backfill', json={})
    assert r.status_code == 429
    assert '冷却' in r.json['error']


def test_backfill_budget_exhausted_at_start_429(env, synthetic_fit_laps):
    c, uid, app = env
    instances = make_factory(app, fits={'7001': fit3(synthetic_fit_laps)})
    live_connect(c)
    store = app.extensions['running_store']
    seed(store, 1, '2026-11-01T06:00:00+00:00', garmin_id='7001')
    with store.conn() as conn:
        conn.execute("INSERT INTO sync_state (user_id, budget_day, budget_used) VALUES (1, date('now'), 100)")
    assert c.post('/api/running/garmin/lap-backfill', json={}).status_code == 429
    assert instances[-1].downloads == [], '开始即耗尽 → 零下载'


def test_backfill_budget_exhausted_midway_clean_stop(env, synthetic_fit_laps):
    """中途预算耗尽 → 200 干净停止＋统计（不当错误）。"""
    c, uid, app = env
    fit = fit3(synthetic_fit_laps)
    instances = make_factory(app, fits={'8001': fit, '8002': fit, '8003': fit})
    live_connect(c)
    store = app.extensions['running_store']
    for i, gid in enumerate(('8001', '8002', '8003')):
        seed(store, 1, '2026-11-0%dT06:00:00+00:00' % (i + 1), garmin_id=gid)
    with store.conn() as conn:
        conn.execute("INSERT INTO sync_state (user_id, budget_day, budget_used) VALUES (1, date('now'), 99)")
    r = c.post('/api/running/garmin/lap-backfill', json={})
    assert r.status_code == 200, r.get_data(as_text=True)
    body = r.json
    assert body['scanned'] == 1 and body['backfilled'] == 1
    assert body['budget_hit'] is True and body['remaining'] == 2
    assert instances[-1].downloads == ['8003'], '第 2 条在预算线上被拦（未发出请求）'
    # 次日重跑：清预算＋清冷却 → 补齐剩余
    with store.conn() as conn:
        conn.execute("UPDATE sync_state SET budget_used=0, last_run_at=NULL WHERE user_id=1")
    r2 = c.post('/api/running/garmin/lap-backfill', json={'limit': 2})
    assert r2.status_code == 200 and r2.json['backfilled'] == 2 and r2.json['remaining'] == 0


def test_backfill_limit_caps_batch(env, synthetic_fit_laps):
    c, uid, app = env
    fit = fit3(synthetic_fit_laps)
    make_factory(app, fits={'900%d' % i: fit for i in range(3)})
    live_connect(c)
    store = app.extensions['running_store']
    for i in range(3):
        seed(store, 1, '2026-11-0%dT06:00:00+00:00' % (i + 1), garmin_id='900%d' % i)
    r = c.post('/api/running/garmin/lap-backfill', json={'limit': 2})
    assert r.status_code == 200
    assert r.json['scanned'] == 2 and r.json['backfilled'] == 2 and r.json['remaining'] == 1


# ---------- 失败与停批 ----------

def test_backfill_single_failure_does_not_stop_batch(env, synthetic_fit_laps):
    """单条下载失败（404 非连接失效）只计 failed，整批继续。"""
    c, uid, app = env
    fit = fit3(synthetic_fit_laps)
    make_factory(app, fits={'1011': fit, '1012': fit},
                 errors={'1011': GarminError('not found', status=404)})
    live_connect(c)
    store = app.extensions['running_store']
    seed(store, 1, '2026-11-01T06:00:00+00:00', garmin_id='1011')
    seed(store, 1, '2026-11-02T06:00:00+00:00', garmin_id='1012')
    r = c.post('/api/running/garmin/lap-backfill', json={})
    assert r.status_code == 200, r.get_data(as_text=True)
    body = r.json
    assert body['scanned'] == 2 and body['backfilled'] == 1 and body['failed'] == 1
    assert body['skipped'] == 0 and body['budget_hit'] is False
    with store.conn() as conn:  # 失败行仍缺圈 → 留在 remaining
        assert body['remaining'] == 1


def test_backfill_import_failure_counts_failed(env, synthetic_fit_laps):
    """下载成功但 FIT 不可解析 → 计 failed（不中断、不写脏数据）。"""
    c, uid, app = env
    fit = fit3(synthetic_fit_laps)
    make_factory(app, fits={'1101': b'PK\x03\x04garbage', '1102': fit})
    live_connect(c)
    store = app.extensions['running_store']
    seed(store, 1, '2026-11-01T06:00:00+00:00', garmin_id='1101')
    seed(store, 1, '2026-11-02T06:00:00+00:00', garmin_id='1102')
    r = c.post('/api/running/garmin/lap-backfill', json={})
    assert r.status_code == 200
    body = r.json
    assert body['scanned'] == 2 and body['backfilled'] == 1
    assert body['failed'] == 1 and body['skipped'] == 0
    assert body['budget_hit'] is False and body['connection_expired'] is False
    assert body['remaining'] == 1
    assert 'garbage' not in r.get_data(as_text=True), '失败原因不得回显原始字节'


def test_real_fit_errors_are_paired_with_their_activity(env, synthetic_fit_laps):
    c, uid, app = env
    fit = fit3(synthetic_fit_laps)
    corrupt = fit[:-1] + bytes([fit[-1] ^ 1])
    make_factory(app, fits={'2101': b'x', '2102': corrupt})
    live_connect(c)
    store = app.extensions['running_store']
    for day, aid in [(1, '2101'), (2, '2102')]:
        seed(store, 1, f'2026-11-0{day}T06:00:00+00:00', garmin_id=aid)
    r = c.post('/api/running/garmin/lap-backfill', json={})
    assert r.status_code == 200
    assert r.json['failed'] == r.json['scanned'] == r.json['remaining'] == 2
    details = {f['garmin_activity_id']: f['reason'] for f in r.json['failures']}
    assert details['2101'] == '无法解析 FIT：FitEOFError: Tried to read 12 bytes from .FIT file but got 1'
    assert details['2102'].startswith('无法解析 FIT：FitCRCError: CRC Mismatch [computed:')


def test_fit_exception_first_line_fails_closed():
    from running.garmin_zip_import import _fit_error_reason
    secret = 'https://example.invalid/u?token=xyz /Users/person/a a@b.test ' + '139' + '0' * 8 + ' Bearer XYZ'
    assert _fit_error_reason(AssertionError(secret)) == '无法解析 FIT：AssertionError'
    assert _fit_error_reason(ValueError('Invalid .FIT File Header\n' + secret)) == (
        '无法解析 FIT：ValueError: Invalid .FIT File Header')


def test_backfill_connection_expired_marks_invalid_and_stops(env, synthetic_fit_laps):
    """401/403：沿用 perform_fit_download 既有标记语义（status='invalid'）并立即停批。
    候选按 start_time DESC → 1203 先补，1202 撞 401 停批，1201 绝不续烧预算。"""
    c, uid, app = env
    fit = fit3(synthetic_fit_laps)
    instances = make_factory(app, fits={'1201': fit, '1202': fit, '1203': fit},
                             errors={'1202': GarminError('expired', status=401)})
    live_connect(c)
    store = app.extensions['running_store']
    for i, gid in enumerate(('1201', '1202', '1203')):
        seed(store, 1, '2026-11-0%dT06:00:00+00:00' % (i + 1), garmin_id=gid)
    r = c.post('/api/running/garmin/lap-backfill', json={})
    assert r.status_code == 200, r.get_data(as_text=True)
    body = r.json
    assert body['connection_expired'] is True
    assert body['scanned'] == 2 and body['backfilled'] == 1 and body['failed'] == 1
    assert body['remaining'] == 2
    assert instances[-1].downloads == ['1203', '1202'], '1201 不得再下载（停批）'
    with store.conn() as conn:
        assert conn.execute('SELECT status FROM garmin_connection WHERE user_id=1').fetchone()[0] == 'invalid'
    clear_cooldown(store)
    r2 = c.post('/api/running/garmin/lap-backfill', json={})
    assert r2.status_code == 200 and r2.json['connection_expired'] is True
    assert instances[-1].downloads == ['1202'], '失效连接上重跑＝首条即停（既有标记语义不变）'


# ---------- r22 解析旗标交互 ----------

def test_backfill_with_laps_parse_off_writes_nothing(web, monkeypatch, synthetic_fit_laps):
    """LAP_BACKFILL 开＋LAPS_IMPORT 关（各自独立）：下载照常，但圈不写＝不旁路 r22 旗标。"""
    c, uid, app = web
    monkeypatch.setattr(KeyVault, '_master', lambda self: b'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=')
    app.config['LAP_BACKFILL_ENABLED'] = True
    app.config['GARMIN_LIVE_ENABLED'] = True
    _ti.LAPS_IMPORT_ENABLED = False
    instances = make_factory(app, fits={'1301': fit3(synthetic_fit_laps)})
    live_connect(c)
    store = app.extensions['running_store']
    a = seed(store, 1, '2026-11-01T06:00:00+00:00', garmin_id='1301')
    r = c.post('/api/running/garmin/lap-backfill', json={})
    assert r.status_code == 200, r.get_data(as_text=True)
    assert r.json['laps_parse_enabled'] is False
    assert r.json['scanned'] == 1 and r.json['backfilled'] == 0 and r.json['skipped'] == 1
    assert r.json['remaining'] == 1
    assert 'LAPS_IMPORT_ENABLED' in r.json['notice'], '响应须明示旗标未开'
    assert lap_rows(store, 1, a['id']) == []
    assert instances[-1].downloads == ['1301']


# ---------- 抽出体复用（下载逻辑零复制） ----------

def test_backfill_reuses_extracted_download_body():
    """红线：批量补采不得复制下载逻辑——单条端点与批量必须共用同一抽出体。"""
    import inspect

    import running.garmin_api_fit as gaf
    import running.lap_backfill as lb
    batch = inspect.getsource(lb.backfill_laps)
    assert 'fetch_and_import_fit(' in batch, '补采须调 perform_fit_download 的抽出体'
    for copied in ('download_activity_fit', 'unwrap_garmin_fit', 'import_api_fit', 'parse_upload',
                   'extract_track_points', 'simplify_track'):
        assert copied not in batch, '补采内出现下载/导入细节＝复制下载逻辑：%s' % copied
    single = inspect.getsource(gaf.perform_fit_download)
    assert 'fetch_and_import_fit(' in single, '单条端点须调同一抽出体（无第二份实现）'
    assert lb.fetch_and_import_fit is gaf.fetch_and_import_fit  # 同一函数对象


# ---------- 抽取带来的既有端点语义收窄（诚实记录） ----------

def test_refactor_import_side_exception_now_maps_502(env, monkeypatch, synthetic_fit_laps):
    """诚实记录的行为收窄：单条 fit-download 上 import_api_fit 抛未预期异常时，
    基线是裸上抛（Flask 500），r23 走同一收尾并映射 502 固定文案（且连接/账本留下错误摘要）。
    旗标关（生产缺省）时该路径不可达（端点 404）→ 既有行为零变化。"""
    import running.garmin_api_fit as gaf
    c, uid, app = env
    app.config['GARMIN_API_FIT_ENABLED'] = True
    fit = fit3(synthetic_fit_laps)
    make_factory(app, fits={'1401': fit})
    live_connect(c)
    store = app.extensions['running_store']
    seed(store, 1, '2026-11-01T06:00:00+00:00', garmin_id='1401')

    def boom(*a, **k):
        raise KeyError('synthetic-import-boom')

    monkeypatch.setattr(gaf, 'import_api_fit', boom)
    r = c.post('/api/running/garmin/fit-download', json={'activity_id': '1401'})
    assert r.status_code == 502, (r.status_code, r.get_data(as_text=True))
    assert '未输出敏感错误' in r.json['error'] and 'boom' not in r.get_data(as_text=True)
    with store.conn() as conn:
        st = conn.execute('SELECT status, error FROM sync_state WHERE user_id=1').fetchone()
    assert st['status'] == 'error' and st['error'], dict(st)


def test_backfill_counts_import_side_exception_as_failed_and_continues(env, monkeypatch,
                                                                      synthetic_fit_laps):
    """同一异常在批量侧＝计 failed 不中断（抽出体只需一份失败信号，两侧映射各自沿用既有口径）。"""
    import running.garmin_api_fit as gaf
    c, uid, app = env
    fit = fit3(synthetic_fit_laps)
    instances = make_factory(app, fits={'1501': fit, '1502': fit})
    live_connect(c)
    store = app.extensions['running_store']
    seed(store, 1, '2026-11-01T06:00:00+00:00', garmin_id='1501')
    seed(store, 1, '2026-11-02T06:00:00+00:00', garmin_id='1502')

    calls = []
    original = gaf.import_api_fit  # 先取原函数（monkeypatch 后再取会自我递归）

    def flaky(uid_, raw, store_, flags, garmin_activity_id=None, enrich=False):
        calls.append(str(garmin_activity_id))
        if str(garmin_activity_id) == '1502':
            raise TypeError('synthetic-import-boom')
        return original(uid_, raw, store_, flags,
                        garmin_activity_id=garmin_activity_id, enrich=enrich)

    monkeypatch.setattr(gaf, 'import_api_fit', flaky)
    r = c.post('/api/running/garmin/lap-backfill', json={})
    assert r.status_code == 200, r.get_data(as_text=True)
    body = r.json
    assert body['scanned'] == 2 and body['backfilled'] == 1 and body['failed'] == 1
    assert body['connection_expired'] is False and body['budget_hit'] is False
    assert sorted(calls) == ['1501', '1502'] and sorted(instances[-1].downloads) == ['1501', '1502']
    with store.conn() as conn:
        assert conn.execute("SELECT status FROM garmin_connection WHERE user_id=1").fetchone()[0] \
            == 'active', '非 401/403 异常不得误标连接失效'

# ---------- r24 扩围：legacy 'api' 摘要行进候选（生产只读探针实证后的范围放宽） ----------

def test_r24_source_whitelist_constant():
    """红线钉：白名单常量是候选口径唯一事实源；'api' 与 'garmin_api' 在内，
    fit/zip/manual/demo 绝不出现在 SQL 里。"""
    import running.lap_backfill as lb
    assert lb.BACKFILL_SOURCES == ('garmin_api', 'api')
    assert "'garmin_api'" in lb._WHERE and "'api'" in lb._WHERE
    assert "source='garmin_api'" not in lb._WHERE, '不得再写死单一来源'
    for excluded in ('fit', 'zip', 'manual', 'demo'):
        assert "'%s'" % excluded not in lb._SOURCE_IN, '非白名单来源混进候选 SQL：%s' % excluded


def test_r24_api_rows_enter_candidates_exclusions_hold(env, synthetic_fit_laps):
    """'api' 行进候选并被补；'fit'/'zip'/manual/'demo'/空串 ID 一律不进、零下载；
    补全行 subtype 已有值不被改写（只补缺语义在 legacy 行上同样成立）。"""
    c, uid, app = env
    fit = fit3(synthetic_fit_laps)
    instances = make_factory(app, fits={'2101': fit, '2102': fit, '2103': fit})
    live_connect(c)
    store = app.extensions['running_store']
    legacy = seed(store, 1, '2026-11-01T06:00:00+00:00', garmin_id='2101', source='api',
                  subtype='trail')  # 旧通路行＋已有 subtype
    modern = seed(store, 1, '2026-11-02T06:00:00+00:00', garmin_id='2102')  # garmin_api
    seed(store, 1, '2026-11-03T06:00:00+00:00', garmin_id='2103', source='fit')     # 手动 FIT
    seed(store, 1, '2026-11-04T06:00:00+00:00', garmin_id='2104', source='zip')     # ZIP 全量包
    seed(store, 1, '2026-11-05T06:00:00+00:00', garmin_id='2105', source='manual')  # 手动录入
    seed(store, 1, '2026-11-06T06:00:00+00:00', garmin_id='2106', source='demo')    # demo 行
    seed(store, 1, '2026-11-07T06:00:00+00:00', garmin_id='', source='api')         # 空串 ID
    body = c.post('/api/running/garmin/lap-backfill', json={}).json
    assert body['scanned'] == 2 and body['backfilled'] == 2 and body['remaining'] == 0
    assert sorted(instances[-1].downloads) == ['2101', '2102'], '非白名单/无 ID 行零下载'
    rows = lap_rows(store, 1, legacy['id'])
    assert [x['lap_index'] for x in rows] == [0, 1, 2] and len(lap_rows(store, 1, modern['id'])) == 3
    with store.conn() as conn:
        got = conn.execute('SELECT source, subtype FROM activities WHERE id=?',
                           (legacy['id'],)).fetchone()
    assert got['subtype'] == 'trail', 'legacy 行补缺同样绝不覆盖已有 subtype'
    assert got['source'] == 'garmin_api', '补全后按 enrich_activity 既有语义标为 FIT 支撑'


def test_r24_pending_advertises_legacy_rows(env, synthetic_fit_laps):
    """状态广告口径与候选同步：pending 必须把 legacy 'api' 缺圈行算进来（r23 漏掉的 86 行规模）。"""
    c, uid, app = env
    make_factory(app, fits={})
    live_connect(c)
    store = app.extensions['running_store']
    for i in range(3):
        seed(store, 1, '2026-11-0%dT06:00:00+00:00' % (i + 1), garmin_id='220%d' % i, source='api')
    seed(store, 1, '2026-11-04T06:00:00+00:00', garmin_id='2210', source='fit')  # 不计
    body = c.get('/api/running/garmin').json
    assert body['lap_backfill']['pending'] == 3, body['lap_backfill']


def test_r24_history_large_batch_two_passes_remaining(env, synthetic_fit_laps):
    """86 条一批跑不完的现实：默认 limit=20 先补 20（remaining 诚实），
    清冷却后 limit=50 续跑补齐；预算逐条计 1，全程不越账本。"""
    c, uid, app = env
    fit = fit3(synthetic_fit_laps)
    gids = ['23%02d' % i for i in range(45)]
    instances = make_factory(app, fits={g: fit for g in gids})
    live_connect(c)
    store = app.extensions['running_store']
    for i, g in enumerate(gids):
        seed(store, 1, '2026-%02d-%02dT06:00:00+00:00' % (1 + i // 28, i % 28 + 1),
             garmin_id=g, source='api')
    r1 = c.post('/api/running/garmin/lap-backfill', json={})
    assert r1.status_code == 200, r1.get_data(as_text=True)
    assert r1.json['scanned'] == 20 and r1.json['backfilled'] == 20 and r1.json['remaining'] == 25
    assert r1.json['budget_hit'] is False
    with store.conn() as conn:
        assert conn.execute('SELECT budget_used FROM sync_state WHERE user_id=1').fetchone()[0] == 20
    clear_cooldown(store)
    r2 = c.post('/api/running/garmin/lap-backfill', json={'limit': 50})
    assert r2.json['scanned'] == 25 and r2.json['backfilled'] == 25 and r2.json['remaining'] == 0
    assert sorted(instances[-1].downloads) == ['23%02d' % i for i in range(25)], '第二批只扫仍缺圈的 25 条'
    assert sorted(sum((i.downloads for i in instances), [])) == sorted(gids), '两批合起来恰 45 条各一次'
    with store.conn() as conn:
        assert conn.execute('SELECT budget_used FROM sync_state WHERE user_id=1').fetchone()[0] == 45


def test_r24_budget_hit_mid_legacy_batch_counts_and_resumes(env, synthetic_fit_laps):
    """预算中断统计在 legacy 行上同样成立：中途耗尽 200＋budget_hit＋remaining
    （含没轮到的 legacy 行），次日口径清预算后补齐。"""
    c, uid, app = env
    fit = fit3(synthetic_fit_laps)
    gids = ('2401', '2402', '2403')
    instances = make_factory(app, fits={g: fit for g in gids})
    live_connect(c)
    store = app.extensions['running_store']
    for i, g in enumerate(gids):
        seed(store, 1, '2026-11-0%dT06:00:00+00:00' % (i + 1), garmin_id=g, source='api')
    with store.conn() as conn:
        conn.execute("INSERT INTO sync_state (user_id, budget_day, budget_used) VALUES (1, date('now'), 99)")
    body = c.post('/api/running/garmin/lap-backfill', json={}).json
    assert body['scanned'] == 1 and body['backfilled'] == 1 and body['budget_hit'] is True
    assert body['remaining'] == 2, 'remaining 必须把被拦的 legacy 行算进来'
    assert instances[-1].downloads == ['2403'], '最新一条先补，其余在预算线上未发出请求'
    with store.conn() as conn:
        conn.execute('UPDATE sync_state SET budget_used=0, last_run_at=NULL WHERE user_id=1')
    body2 = c.post('/api/running/garmin/lap-backfill', json={'limit': 2}).json
    assert body2['backfilled'] == 2 and body2['remaining'] == 0


def test_r24_legacy_rows_idempotent_rerun(env, synthetic_fit_laps):
    """幂等重跑在 legacy 行上成立：已补圈不再下载；源文件无 Lap 的仍留在 remaining。"""
    c, uid, app = env
    fit = fit3(synthetic_fit_laps)
    plain = synthetic_fit_laps([], session_distance_m=3000.0, session_timer_s=1200.0)
    instances = make_factory(app, fits={'2501': fit, '2502': plain})
    live_connect(c)
    store = app.extensions['running_store']
    seed(store, 1, '2026-11-01T06:00:00+00:00', garmin_id='2501', source='api')
    seed(store, 1, '2026-11-02T06:00:00+00:00', garmin_id='2502', source='api')
    body = c.post('/api/running/garmin/lap-backfill', json={}).json
    assert body['scanned'] == 2 and body['backfilled'] == 1 and body['skipped'] == 1
    assert body['remaining'] == 1
    clear_cooldown(store)
    body2 = c.post('/api/running/garmin/lap-backfill', json={}).json
    assert body2['scanned'] == 1 and instances[-1].downloads == ['2502'], '补上的 2501 不再下载'


def test_r24_connection_expired_stops_legacy_batch(env, synthetic_fit_laps):
    """连接失效停批在 legacy 行上成立：首条 'api' 行撞 403 → 标记 invalid＋立即停批，
    后续行绝不续烧预算。"""
    c, uid, app = env
    fit = fit3(synthetic_fit_laps)
    instances = make_factory(app, fits={'2601': fit, '2602': fit},
                             errors={'2602': GarminError('forbidden', status=403)})
    live_connect(c)
    store = app.extensions['running_store']
    seed(store, 1, '2026-11-01T06:00:00+00:00', garmin_id='2601', source='api')
    seed(store, 1, '2026-11-02T06:00:00+00:00', garmin_id='2602', source='api')
    body = c.post('/api/running/garmin/lap-backfill', json={}).json
    assert body['connection_expired'] is True
    assert body['scanned'] == 1 and body['failed'] == 1 and body['remaining'] == 2
    assert instances[-1].downloads == ['2602'], '403 停批后 2601 不得再下载'
    with store.conn() as conn:
        assert conn.execute('SELECT status FROM garmin_connection WHERE user_id=1').fetchone()[0] \
            == 'invalid'


def test_r24_owner_isolation_legacy_rows(env, synthetic_fit_laps):
    """owner 隔离在 legacy 行上成立：他人 'api' 行零牵连。"""
    c, uid, app = env
    fit = fit3(synthetic_fit_laps)
    instances = make_factory(app, fits={'2701': fit, '2702': fit})
    live_connect(c)
    store = app.extensions['running_store']
    mine = seed(store, 1, '2026-11-01T06:00:00+00:00', garmin_id='2701', source='api')
    theirs = seed(store, 2, '2026-11-02T06:00:00+00:00', garmin_id='2702', source='api')
    body = c.post('/api/running/garmin/lap-backfill', json={}).json
    assert body['scanned'] == 1 and body['backfilled'] == 1
    assert instances[-1].downloads == ['2701']
    assert len(lap_rows(store, 1, mine['id'])) == 3
    assert lap_rows(store, 2, theirs['id']) == []
