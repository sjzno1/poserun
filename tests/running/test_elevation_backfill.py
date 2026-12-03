"""r25 海拔回填单测（mock 下载，零真实佳明调用）。AGPL-3.0

契约（本文件守护）：
- 取数口径＝设备 total_ascent，绝不逐点累加：Session 优先 → Lap 加总 → 都缺则 None(NULL)；
  Lap 加总只在「至少一个 Lap 带该字段」时成立，部分缺测的圈跳过不计（不伪造 0）；
- 0 是设备真值，与缺测严格区分（落库 0.0 而非 NULL）；
- 共享路径默认关：`want_elevation` 缺省 False 时 `parse_fit` / `parse_fit_with_laps` /
  `parse_upload` 的摘要键集与基线逐键相同（普通上传、ZIP 导入零变化）；
- 旗标关（LAP_BACKFILL_ENABLED=0）：补采端点 404 且 elevation_gain_m 一律不写；
- 旗标开：补采只把 NULL 补上（已有值——含 GPX 逐点累加出来的 152.0——绝不改写）；
  幂等重跑不再改写；
- 该列不在手工更正路径里（`ACTIVITY_EDITABLE_FIELDS` 不含它）→ 编辑/详情合并不会回退它。

夹具＝conftest.fit_with_laps_bytes（session 字段 22 / lap 字段 21 均 uint16 无 scale，
与 2026-12-03 真机 FIT 取证一致，见 round-25/PROBE-RESULT.md）。
"""
import io

import pytest

from running import track_import as _ti
from running.fit_import import _elevation_gain_m, parse_fit, parse_fit_with_laps
from running.garmin_api_fit import import_api_fit
from running.key_vault import KeyVault
from test_activities import web
from test_lap_backfill import LapClient, clear_cooldown, live_connect, seed


def laps3():
    """三圈（第 3 圈缺 ascent，用于验证「部分缺测」不伪造 0）。"""
    return [{'start_time': 1163808000, 'elapsed_s': 300.0, 'timer_s': 300.0, 'distance_m': 1000.0,
             'hr': 150, 'ascent': 12},
            {'start_time': 1163808300, 'elapsed_s': 312.0, 'timer_s': 310.0, 'distance_m': 1000.0,
             'hr': 155, 'ascent': 9},
            {'start_time': 1163808612, 'elapsed_s': 297.0, 'timer_s': 295.0, 'distance_m': 990.0}]


def fit(synthetic_fit_laps, **kw):
    laps = kw.pop('laps', None)
    return synthetic_fit_laps(laps3() if laps is None else laps,
                              session_distance_m=4990.0, session_timer_s=1588.0, **kw)


# ---------- 1. 纯解析层：取数口径 ----------

def test_session_total_ascent_wins_over_lap_sum(synthetic_fit_laps):
    """Session 有 total_ascent → 直接用（33），不去加 Lap（12+9=21）——单一权威值优先。"""
    raw = fit(synthetic_fit_laps, with_ascent=True, session_ascent=33)
    summary, laps = parse_fit_with_laps(raw, want_elevation=True)
    assert summary['elevation_gain_m'] == 33.0
    assert len(laps) == 3, '圈列表与海拔同一次解析产出，互不干扰'


def test_session_zero_is_a_real_value_not_missing(synthetic_fit_laps):
    """Session total_ascent=0（平路）→ 0.0，不得当成缺测回落到 Lap 加总或 NULL。"""
    raw = fit(synthetic_fit_laps, with_ascent=True, session_ascent=0)
    assert parse_fit_with_laps(raw, want_elevation=True)[0]['elevation_gain_m'] == 0.0


def test_lap_sum_when_session_field_missing(synthetic_fit_laps):
    """Session 字段缺测（0xFFFF）→ Lap 加总：12+9＝21（第 3 圈缺测跳过，不伪造 0）。"""
    raw = fit(synthetic_fit_laps, with_ascent=True, session_ascent=None)
    assert parse_fit_with_laps(raw, want_elevation=True)[0]['elevation_gain_m'] == 21.0


def test_all_laps_zero_gives_zero(synthetic_fit_laps):
    """两处都为 0（全平圈，探针实证真机大量如此）→ 0.0 而非 None。"""
    flat = [{'start_time': 1163808000 + i * 300, 'elapsed_s': 300.0, 'timer_s': 300.0,
             'distance_m': 1000.0, 'hr': 150, 'ascent': 0} for i in range(3)]
    raw = fit(synthetic_fit_laps, laps=flat, with_ascent=True, session_ascent=None)
    assert parse_fit_with_laps(raw, want_elevation=True)[0]['elevation_gain_m'] == 0.0


def test_missing_everywhere_is_none_not_zero(synthetic_fit_laps):
    """两处都无字段（老固件/精简文件）→ None（＝库里 NULL），绝不给 0 或推算值。"""
    raw = fit(synthetic_fit_laps)                       # 默认 with_ascent=False
    assert 'elevation_gain_m' not in parse_fit_with_laps(raw)[0]
    assert parse_fit_with_laps(raw, want_elevation=True)[0]['elevation_gain_m'] is None
    _assert_off_state_key_set_unchanged(synthetic_fit_laps)


def _assert_off_state_key_set_unchanged(synthetic_fit_laps):
    """want_elevation=False 的摘要键集＝基线键集（共享路径逐键不变，含 parse_fit）。"""
    baseline = ['avg_hr', 'device', 'distance_m', 'duration_s', 'file_sha256', 'source',
                'sport', 'start_time', 'subtype']
    raw = fit(synthetic_fit_laps, with_ascent=True, session_ascent=33)
    assert sorted(parse_fit(raw)) == baseline
    assert sorted(parse_fit_with_laps(raw)[0]) == baseline
    assert sorted(parse_fit_with_laps(raw, want_elevation=False)[0]) == baseline
    summary, laps = parse_fit_with_laps(raw, want_elevation=True)
    assert sorted(summary) == sorted(baseline + ['elevation_gain_m']), '开态只多这一个键'
    assert [sorted(lap) for lap in laps] == [['avg_hr', 'distance_m', 'duration_s', 'lap_index',
                                              'start_time']] * 3, '圈键集不含海拔（laps 表不动）'


def test_record_altitude_is_never_accumulated(synthetic_fit_laps):
    """夹具里没有 record 消息也不许凭空造值：取数只读 session/lap 两层（纯函数级直证）。"""
    assert _elevation_gain_m({}, []) is None
    assert _elevation_gain_m({'total_ascent': 12}, []) == 12.0
    assert _elevation_gain_m({'total_ascent': 0}, []) == 0.0
    assert _elevation_gain_m({'total_ascent': -5}, []) is None, '负值＝非法，不落 0'
    assert _elevation_gain_m({'total_ascent': float('nan')}, []) is None


class _Msg:
    """最小消息替身：只喂 name + values，验证 Lap 加总不看 record、不靠文件解析。"""

    def __init__(self, name, values):
        self.name = name
        self._values = values

    def get_values(self):
        return dict(self._values)


def test_lap_sum_skips_non_lap_and_missing_values():
    msgs = [_Msg('record', {'enhanced_altitude': 50.0}),
            _Msg('lap', {'total_ascent': 5}),
            _Msg('record', {'enhanced_altitude': 500.0}),      # 记录层高程一律不参与
            _Msg('lap', {}),                                    # 该圈缺测 → 跳过
            _Msg('lap', {'total_ascent': 4.5}),
            _Msg('session', {'total_ascent': 99}),              # 加总阶段只认 lap
            _Msg('lap', {'total_ascent': -1})]                  # 非法值丢弃
    assert _elevation_gain_m({}, msgs) == 9.5
    assert _elevation_gain_m({}, [_Msg('lap', {})]) is None, '全缺 → None，不是 0'


# ---------- 2. parse_upload 分发（含 LAPS_IMPORT 两态） ----------

def test_parse_upload_default_off_keys_identical(synthetic_fit_laps):
    raw = fit(synthetic_fit_laps, with_ascent=True, session_ascent=33)
    _ti.LAPS_IMPORT_ENABLED = True
    try:
        summary, laps = _ti.parse_upload('run.fit', raw)
        assert 'elevation_gain_m' not in summary and len(laps) == 3
        summary = _ti.parse_upload('run.gpx', GPX_FLAT)[0]
        assert summary['elevation_gain_m'] == 10.0, 'GPX 自有算法（本片不动）'
    finally:
        _ti.LAPS_IMPORT_ENABLED = False
    summary, laps = _ti.parse_upload('run.fit', raw)             # 解析旗标关＝基线原样
    assert 'elevation_gain_m' not in summary and laps == []


GPX_FLAT = (b'<?xml version="1.0"?><gpx version="1.1" creator="t" '
            b'xmlns="http://www.topografix.com/GPX/1/1"><trk><trkseg>'
            b'<trkpt lat="31.0" lon="121.0"><ele>10</ele><time>2026-11-01T00:00:00Z</time></trkpt>'
            b'<trkpt lat="31.001" lon="121.0"><ele>20</ele><time>2026-11-01T00:01:00Z</time></trkpt>'
            b'</trkseg></trk></gpx>')


def test_parse_upload_elevation_on_with_laps_flag_off(synthetic_fit_laps):
    """补采门开、LAPS_IMPORT 关：仍拿到海拔（走 parse_fit_elevation），圈依然为空（旗标语义不变）。"""
    raw = fit(synthetic_fit_laps, with_ascent=True, session_ascent=33)
    assert _ti.LAPS_IMPORT_ENABLED is False
    summary, laps = _ti.parse_upload('run.fit', raw, want_elevation=True)
    assert summary['elevation_gain_m'] == 33.0 and laps == []


def test_parse_upload_tcx_gpx_unaffected():
    """TCX 恒 None、GPX 走既有算法：两者传 want_elevation=True 也不改变取数（不碰别的格式）。"""
    tcx = (b'<?xml version="1.0"?><TrainingCenterDatabase '
           b'xmlns="http://www.garmin.com/xmlschemas/TrainingCenterDatabase/v2">'
           b'<Activity Sport="Running"><Id>2026-11-01T00:00:00Z</Id>'
           b'<Lap StartTime="2026-11-01T00:00:00Z"><TotalTimeSeconds>600</TotalTimeSeconds>'
           b'<DistanceMeters>2000</DistanceMeters><AverageHeartRateBpm><Value>150</Value></AverageHeartRateBpm>'
           b'<Track><TrackPoint><DistanceMeters>1</DistanceMeters>'
           b'<AltitudeMeters>10</AltitudeMeters>'
           b'<Time>2026-11-01T00:00:00Z</Time></TrackPoint></Track></Lap>'
           b'</Activity></TrainingCenterDatabase>')
    assert _ti.parse_upload('a.tcx', tcx)[0]['elevation_gain_m'] is None      # 契约：TCX 恒 None
    assert _ti.parse_upload('a.gpx', GPX_FLAT)[0]['elevation_gain_m'] == 10.0


# ---------- 3. 入库层：新建行 / enrich 只补 NULL ----------

def test_created_row_persists_elevation(web, synthetic_fit_laps):
    c, uid, app = web
    store = app.extensions['running_store']
    raw = fit(synthetic_fit_laps, with_ascent=True, session_ascent=33)
    status, reason = import_api_fit(1, raw, store, {'elevation': True}, garmin_activity_id='9001')
    assert status == 'imported', reason
    with store.conn() as conn:
        row = conn.execute('SELECT elevation_gain_m, source FROM activities WHERE id=1').fetchone()
    assert row['elevation_gain_m'] == 33.0


def test_zero_elevation_stores_zero_not_null(web, synthetic_fit_laps):
    c, uid, app = web
    store = app.extensions['running_store']
    raw = fit(synthetic_fit_laps, with_ascent=True, session_ascent=0)
    assert import_api_fit(1, raw, store, {'elevation': True},
                          garmin_activity_id='9002')[0] == 'imported'
    with store.conn() as conn:
        got = conn.execute('SELECT elevation_gain_m FROM activities WHERE id=1').fetchone()[0]
    assert got == 0.0, '0.0 是设备真值，不得被清洗成 NULL'


def test_missing_elevation_stores_null(web, synthetic_fit_laps):
    c, uid, app = web
    store = app.extensions['running_store']
    raw = fit(synthetic_fit_laps)                        # 文件里根本没有 total_ascent
    assert import_api_fit(1, raw, store, {'elevation': True},
                          garmin_activity_id='9003')[0] == 'imported'
    with store.conn() as conn:
        assert conn.execute('SELECT elevation_gain_m FROM activities').fetchone()[0] is None


def test_flag_off_import_leaves_column_null(web, synthetic_fit_laps):
    """关态（调用侧不传 want_elevation）：同一个带 ascent 的文件也绝不写该列。"""
    c, uid, app = web
    store = app.extensions['running_store']
    raw = fit(synthetic_fit_laps, with_ascent=True, session_ascent=33)
    assert import_api_fit(1, raw, store, {}, garmin_activity_id='9004')[0] == 'imported'
    with store.conn() as conn:
        assert conn.execute('SELECT elevation_gain_m FROM activities').fetchone()[0] is None


def test_enrich_fills_only_null_rows(env, synthetic_fit_laps):
    """既有行：NULL → 补上；已有值（哪怕 152.0 这种 GPX 推算量级）→ 一字不动。"""
    c, uid, app = env
    store = app.extensions['running_store']
    seed(store, 1, '2026-11-01T06:00:00+00:00', garmin_id='9101')                 # elevation NULL
    seed(store, 1, '2026-11-02T06:00:00+00:00', garmin_id='9102',
         elevation_gain_m=152.0)                                                  # 已有值
    raws = {'9101': fit(synthetic_fit_laps, with_ascent=True, session_ascent=33),
            '9102': fit(synthetic_fit_laps, with_ascent=True, session_ascent=44)}
    for gid in ('9101', '9102'):
        status, reason = import_api_fit(1, raws[gid], store, {'elevation': True},
                                        garmin_activity_id=gid, enrich=True)
        assert status == 'enriched', (gid, status, reason)
    with store.conn() as conn:
        rows = {r[0]: r[1] for r in conn.execute(
            'SELECT garmin_activity_id, elevation_gain_m FROM activities ORDER BY id')}
    assert rows['9101'] == 33.0 and rows['9102'] == 152.0, '只补 NULL，绝不覆盖'
    # 幂等：再跑一次，两行都不再被改（9101 已非 NULL → 海拔一项不再计入补全）
    assert import_api_fit(1, raws['9101'], store, {'elevation': True},
                          garmin_activity_id='9101', enrich=True)[0] in ('enriched', 'duplicate')
    with store.conn() as conn:
        again = {r[0]: r[1] for r in conn.execute(
            'SELECT garmin_activity_id, elevation_gain_m FROM activities ORDER BY id')}
    assert again == rows, '重跑不改值（幂等）'


def test_enrich_none_argument_writes_nothing(web):
    """入参 None（关态/缺测）→ 该列一个字节都不写。"""
    c, uid, app = web
    store = app.extensions['running_store']
    seed(store, 1, '2026-11-01T06:00:00+00:00', garmin_id='9103')
    assert store.enrich_activity(1, 1, garmin_activity_id='9103', elevation_gain_m=None) == 0
    with store.conn() as conn:
        assert conn.execute('SELECT elevation_gain_m FROM activities').fetchone()[0] is None


def test_enrich_negative_value_rejected(web):
    c, uid, app = web
    store = app.extensions['running_store']
    seed(store, 1, '2026-11-01T06:00:00+00:00', garmin_id='9104')
    assert store.enrich_activity(1, 1, garmin_activity_id='9104', elevation_gain_m=-3) == 0
    with store.conn() as conn:
        assert conn.execute('SELECT elevation_gain_m FROM activities').fetchone()[0] is None


def test_manual_edit_cannot_touch_elevation(web):
    """该列不在手工更正路径（与 r24 source 同一防线）：更正只动白名单列，海拔原样保留。"""
    from running.running_store import ACTIVITY_EDITABLE_FIELDS
    assert 'elevation_gain_m' not in ACTIVITY_EDITABLE_FIELDS
    c, uid, app = web
    store = app.extensions['running_store']
    row, _created = store.add(1, dict(start_time='2026-11-01T06:00:00+00:00', sport='running',
                                      distance_m=5000, duration_s=1800, avg_hr=140,
                                      source='manual', elevation_gain_m=33.0))
    out = store.update_manual(1, row['id'], {'notes': '改了备注', 'distance_m': 6000})
    assert out['elevation_gain_m'] == 33.0, '手工更正不回退海拔'
    assert out['notes'] == '改了备注' and out['distance_m'] == 6000.0


# ---------- 4. 端点 + 旗标全链路 ----------

@pytest.fixture()
def env(web, monkeypatch):
    c, uid, app = web
    monkeypatch.setattr(KeyVault, '_master', lambda self: b'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=')
    app.config['LAP_BACKFILL_ENABLED'] = True
    app.config['GARMIN_LIVE_ENABLED'] = True
    _ti.LAPS_IMPORT_ENABLED = True
    yield c, uid, app
    _ti.LAPS_IMPORT_ENABLED = False


def factory(app, fits):
    instances = []

    def make(key):
        c = LapClient(key, fits=fits)
        instances.append(c)
        return c
    app.config['GARMIN_CLIENT_FACTORY'] = make
    return instances


def test_backfill_flag_on_fills_null_elevation(env, synthetic_fit_laps):
    c, uid, app = env
    store = app.extensions['running_store']
    seed(store, 1, '2026-11-01T06:00:00+00:00', garmin_id='9201', source='api')
    seed(store, 1, '2026-11-02T06:00:00+00:00', garmin_id='9202', source='api',
         elevation_gain_m=152.0)
    instances = factory(app, {'9201': fit(synthetic_fit_laps, with_ascent=True, session_ascent=33),
                              '9202': fit(synthetic_fit_laps, with_ascent=True, session_ascent=44)})
    live_connect(c)
    clear_cooldown(store)
    r = c.post('/api/running/garmin/lap-backfill', json={'limit': 50})
    assert r.status_code == 200, r.get_data(as_text=True)
    assert r.json['backfilled'] == 2, r.json
    assert instances[-1].downloads == ['9202', '9201'], '候选最近优先（r24 排序），且只下载这两条'
    with store.conn() as conn:
        rows = {g: e for g, e in conn.execute(
            'SELECT garmin_activity_id, elevation_gain_m FROM activities ORDER BY id')}
    assert rows['9201'] == 33.0 and rows['9202'] == 152.0, 'NULL 补上、已有值不动'


def test_backfill_lap_sum_fallback_through_endpoint(env, synthetic_fit_laps):
    """session 字段缺测的真机形态（探针里 lap 全带、session 偶缺）→ Lap 加总走完整链路。"""
    c, uid, app = env
    store = app.extensions['running_store']
    seed(store, 1, '2026-11-01T06:00:00+00:00', garmin_id='9203', source='api')
    factory(app, {'9203': fit(synthetic_fit_laps, with_ascent=True, session_ascent=None)})
    live_connect(c)
    clear_cooldown(store)
    assert c.post('/api/running/garmin/lap-backfill', json={}).status_code == 200
    with store.conn() as conn:
        assert conn.execute('SELECT elevation_gain_m FROM activities').fetchone()[0] == 21.0


def test_backfill_missing_ascent_leaves_null(env, synthetic_fit_laps):
    """文件里两处都缺 → 补采照常补圈，但海拔保持 NULL（不伪造）。"""
    c, uid, app = env
    store = app.extensions['running_store']
    seed(store, 1, '2026-11-01T06:00:00+00:00', garmin_id='9204', source='api')
    factory(app, {'9204': fit(synthetic_fit_laps)})
    live_connect(c)
    clear_cooldown(store)
    r = c.post('/api/running/garmin/lap-backfill', json={})
    assert r.json['backfilled'] == 1
    with store.conn() as conn:
        row = conn.execute('SELECT elevation_gain_m FROM activities').fetchone()
        n_laps = conn.execute('SELECT COUNT(*) FROM laps').fetchone()[0]
    assert row[0] is None and n_laps == 3, '圈补上了，海拔仍 NULL'


def test_backfill_flag_off_never_touches_elevation(web, monkeypatch, synthetic_fit_laps):
    """关态：端点 404 → 该列一行都不动（含已有 NULL 行）。"""
    c, uid, app = web
    monkeypatch.setattr(KeyVault, '_master', lambda self: b'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=')
    app.config['GARMIN_LIVE_ENABLED'] = True
    _ti.LAPS_IMPORT_ENABLED = True
    store = app.extensions['running_store']
    seed(store, 1, '2026-11-01T06:00:00+00:00', garmin_id='9205', source='api')
    factory(app, {})
    live_connect(c)
    assert c.post('/api/running/garmin/lap-backfill', json={}).status_code == 404
    with store.conn() as conn:
        assert conn.execute('SELECT elevation_gain_m FROM activities').fetchone()[0] is None
        assert conn.execute('SELECT COUNT(*) FROM laps').fetchone()[0] == 0


def test_backfill_gate_value_reaches_import_layer(web, monkeypatch):
    """门值一路传到导入层：关态连函数都进不来（404），开态 flags 带 elevation=True。"""
    from running import lap_backfill as lb
    c, uid, app = web
    monkeypatch.setattr(KeyVault, '_master', lambda self: b'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=')
    app.config['LAP_BACKFILL_ENABLED'] = True
    app.config['GARMIN_LIVE_ENABLED'] = True
    store = app.extensions['running_store']
    seed(store, 1, '2026-11-01T06:00:00+00:00', garmin_id='9301', source='api')
    factory(app, {'9301': b''})
    live_connect(c)
    clear_cooldown(store)
    seen = []

    def fake_fetch(api, store, uid, activity_id, flags=None, now=None):
        seen.append(bool((flags or {}).get('elevation')))
        return {'status': 'enriched', 'reason': None}

    monkeypatch.setattr(lb, 'fetch_and_import_fit', fake_fetch)
    r = c.post('/api/running/garmin/lap-backfill', json={'limit': 10})
    assert r.status_code == 200, r.get_data(as_text=True)
    assert seen == [True], '开态：补采确实把 want_elevation 带进导入层'
    seen.clear()
    app.config['LAP_BACKFILL_ENABLED'] = False
    assert c.post('/api/running/garmin/lap-backfill', json={'limit': 10}).status_code == 404
    assert seen == [], '关态：批量补采整条链路不可达（零调用）'


def test_gate_reader_defaults_to_off():
    """`elevation_backfill_on`＝唯一取门处：配置缺失/假值一律 False。"""
    from running.garmin_api_fit import elevation_backfill_on

    class _App:
        def __init__(self, cfg):
            self.config = cfg

    assert elevation_backfill_on(_App({})) is False
    assert elevation_backfill_on(_App({'LAP_BACKFILL_ENABLED': 0})) is False
    assert elevation_backfill_on(_App({'LAP_BACKFILL_ENABLED': True})) is True


def test_single_fit_download_fills_when_gate_on(env, synthetic_fit_laps):
    """手动单条下载（同一条佳明 FIT 通路）：门开 → 该行的 NULL 海拔一并补上。"""
    c, uid, app = env
    app.config['GARMIN_API_FIT_ENABLED'] = True
    store = app.extensions['running_store']
    seed(store, 1, '2026-11-01T06:00:00+00:00', garmin_id='9401', source='api')
    factory(app, {'9401': fit(synthetic_fit_laps, with_ascent=True, session_ascent=27)})
    live_connect(c)
    clear_cooldown(store)
    r = c.post('/api/running/garmin/fit-download', json={'activity_id': 9401})
    assert r.status_code in (200, 201), r.get_data(as_text=True)
    with store.conn() as conn:
        assert conn.execute('SELECT elevation_gain_m FROM activities').fetchone()[0] == 27.0


def test_single_fit_download_gate_off_leaves_null(web, monkeypatch, synthetic_fit_laps):
    """同一文件、同一条端点，旗标关 → 海拔仍 NULL（门是唯一开关，不是「有字段就写」）。"""
    c, uid, app = web
    monkeypatch.setattr(KeyVault, '_master', lambda self: b'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=')
    app.config['GARMIN_API_FIT_ENABLED'] = True
    app.config['GARMIN_LIVE_ENABLED'] = True
    monkeypatch.setattr(_ti, 'LAPS_IMPORT_ENABLED', True)
    store = app.extensions['running_store']
    seed(store, 1, '2026-11-01T06:00:00+00:00', garmin_id='9402', source='api')
    factory(app, {'9402': fit(synthetic_fit_laps, with_ascent=True, session_ascent=27)})
    live_connect(c)
    clear_cooldown(store)
    assert app.config['LAP_BACKFILL_ENABLED'] is False
    r = c.post('/api/running/garmin/fit-download', json={'activity_id': 9402})
    assert r.status_code in (200, 201), r.get_data(as_text=True)
    with store.conn() as conn:
        assert conn.execute('SELECT elevation_gain_m FROM activities').fetchone()[0] is None


def test_plain_upload_gate_on_stays_null(env, synthetic_fit_laps):
    """普通文件上传不在门内：即便旗标开，也不取海拔（共享路径的键集/写值都不变）。"""
    c, uid, app = env
    store = app.extensions['running_store']
    r = c.post('/api/running/activities/import',
               data={'file': (io.BytesIO(fit(synthetic_fit_laps, with_ascent=True,
                                             session_ascent=33)), 'run.fit')})
    assert r.status_code == 201, r.get_data(as_text=True)
    assert r.json['activity']['elevation_gain_m'] is None
    with store.conn() as conn:
        assert conn.execute('SELECT elevation_gain_m FROM activities').fetchone()[0] is None


def test_response_key_set_unchanged_by_backfill(env, synthetic_fit_laps):
    """补采响应键集一字不变（海拔只进 DB，不新开 API 面）。"""
    c, uid, app = env
    store = app.extensions['running_store']
    seed(store, 1, '2026-11-01T06:00:00+00:00', garmin_id='9501', source='api')
    factory(app, {'9501': fit(synthetic_fit_laps, with_ascent=True, session_ascent=12)})
    live_connect(c)
    clear_cooldown(store)
    r = c.post('/api/running/garmin/lap-backfill', json={})
    assert r.status_code == 200, r.get_data(as_text=True)
    assert sorted(r.json) == ['backfilled', 'budget_hit', 'connection_expired', 'failed',
                              'laps_parse_enabled', 'notice', 'remaining', 'scanned',
                              'skipped'], sorted(r.json)
    detail = c.get('/api/running/activities/1')
    assert 'elevation_gain_m' in detail.json['activity'], '详情早已暴露该列（前端零改动）'
