"""P2 切片③ 分面图：逐点 hr/cadence/pace 提取＋指标序列采样＋additive 持久化＋owner-scoped API＋开关两态。

口径见证据 metric-extraction-spec.md。缺测一律 None，不伪造/不插值/不补零。
FIT 跑步 cadence 须 (cadence+fractional_cadence)×2（真实 Fenix5 样本实证）。
"""
import io
import json
import struct
from datetime import datetime, timedelta, timezone

import pytest
from flask import Flask

from auth import AuthManager
from running import register_running
from running.running_store import RunningStore, SCHEMA_VERSION
from running.track_map import (extract_track_points, simplify_track, build_metric_samples,
                               MAX_METRIC_SAMPLES, MAX_TRACK_POINTS)

EPOCH = datetime(2000, 1, 1, tzinfo=timezone.utc)
SEM = 2 ** 31 / 180.0


def _fit_crc(data):
    table = [0x0000, 0xCC01, 0xD801, 0x1400, 0xF001, 0x3C00, 0x2800, 0xE401,
             0xA001, 0x6C00, 0x7800, 0xB401, 0x5000, 0x9C01, 0x8801, 0x4400]
    crc = 0
    for byte in data:
        t = table[crc & 0xF]; crc = (crc >> 4) & 0x0FFF; crc ^= t ^ table[byte & 0xF]
        t = table[crc & 0xF]; crc = (crc >> 4) & 0x0FFF; crc ^= t ^ table[(byte >> 4) & 0xF]
    return crc


def make_fit_metrics(n=30, with_hr=True, with_cad=True, with_speed=True, with_frac=False):
    """合成跑步 FIT：逐点 hr/cadence(半步频)/speed(m/s×1000)/altitude，可选 fractional_cadence。"""
    fields = [(253, 4, 0x8C), (0, 4, 0x85), (1, 4, 0x85)]
    if with_hr:
        fields.append((3, 1, 0x02))          # heart_rate uint8 bpm
    if with_cad:
        fields.append((4, 1, 0x02))          # cadence uint8 strides/min
    if with_speed:
        fields.append((6, 2, 0x84))          # speed uint16 scale1000 m/s
    fields.append((2, 2, 0x84))              # altitude uint16 scale5 offset500
    if with_frac:
        fields.append((53, 1, 0x02))         # fractional_cadence uint8 scale128
    definition = bytes([0x40, 0, 0, 20, 0, len(fields)])
    for num, size, base in fields:
        definition += bytes([num, size, base])
    records = b''
    for i in range(n):
        ts = int((datetime(2026, 11, 16, tzinfo=timezone.utc) - EPOCH).total_seconds()) + i * 5
        lat = int((31.23 + i * 0.0004) * SEM)
        lon = int((121.47 + i * 0.0005) * SEM)
        vals = [struct.pack('<I', ts), struct.pack('<i', lat), struct.pack('<i', lon)]
        if with_hr:
            vals.append(struct.pack('<B', 120 + i % 40))
        if with_cad:
            vals.append(struct.pack('<B', 85 + i % 5))   # 半步频 85-89 → ×2 = 170-178
        if with_speed:
            vals.append(struct.pack('<H', int((2.5 + (i % 5) * 0.1) * 1000)))  # m/s
        vals.append(struct.pack('<H', int((10 + 500) * 5)))
        if with_frac:
            vals.append(struct.pack('<B', 64 if i % 2 else 0))  # 0.5 / 0.0
        records += b'\x00' + b''.join(vals)
    # 追加单 session 摘要（start_time/sport/total_distance/total_timer_time/avg_hr），使 FIT 可被 fit_import 导入；
    # records 段不变，逐点提取测试不受影响。session 用 local msg type 1（header 0x41），data header 0x01。
    sfields = [(2, 4, 0x86), (5, 1, 0x00), (9, 4, 0x86), (8, 4, 0x86), (16, 1, 0x02)]
    session = bytes([0x41, 0, 0, 18, 0, len(sfields)])
    for num, size, base in sfields:
        session += bytes([num, size, base])
    last_ts = int((datetime(2026, 11, 16, tzinfo=timezone.utc) - EPOCH).total_seconds()) + (n - 1) * 5
    session += b'\x01' + struct.pack('<IBIIB', last_ts, 1, 500000, n * 5 * 1000, 145)
    body = definition + records + session
    header = struct.pack('<BBHI4s', 14, 0x20, 2140, len(body), b'.FIT')
    header += struct.pack('<H', _fit_crc(header))
    return header + body + struct.pack('<H', _fit_crc(header + body))


def gpx_metrics(n=30, hr=True, cad=True, speed=True, ele=True, time=True):
    ext = ''
    if hr or cad or speed:
        inner = ''
        if hr:
            inner += '<gpxtpx:hr>150</gpxtpx:hr>'
        if cad:
            inner += '<gpxtpx:cad>172</gpxtpx:cad>'
        if speed:
            inner += '<gpxtpx:speed>3.0</gpxtpx:speed>'
        ext = ('<extensions><gpxtpx:TrackPointExtension '
               'xmlns:gpxtpx="http://www.garmin.com/xmlschemas/TrackPointExtension/v1">'
               + inner + '</gpxtpx:TrackPointExtension></extensions>')
    pts = []
    for i in range(n):
        lat, lon = 31.23 + i * 0.0004, 121.47 + i * 0.0005
        body = f'<ele>{10 + i}.0</ele>' if ele else ''
        if time:
            body += f'<time>2026-11-16T00:{i:02d}:00Z</time>'
        pts.append(f'<trkpt lat="{lat:.7f}" lon="{lon:.7f}">{body}{ext}</trkpt>')
    return ('<?xml version="1.0"?><gpx xmlns="http://www.topografix.com/GPX/1/1" version="1.1" creator="t">'
            '<trk><name>m</name><trkseg>' + ''.join(pts) + '</trkseg></trk></gpx>').encode()


def tcx_metrics(n=30, hr=True, cad=True, speed=True):
    pts = []
    for i in range(n):
        lat, lon = 31.23 + i * 0.0004, 121.47 + i * 0.0005
        extra = ''
        if hr:
            extra += '<HeartRateBpm><Value>150</Value></HeartRateBpm>'
        if cad:
            extra += '<Cadence>172</Cadence>'
        if speed:
            extra += ('<Extensions><TPX xmlns="http://www.garmin.com/xmlschemas/ActivityExtension/v2">'
                      '<Speed>3.0</Speed></TPX></Extensions>')
        pts.append(f'<Trackpoint><Time>2026-11-16T00:{i:02d}:00Z</Time>'
                   f'<Position><LatitudeDegrees>{lat:.7f}</LatitudeDegrees>'
                   f'<LongitudeDegrees>{lon:.7f}</LongitudeDegrees></Position>'
                   f'<AltitudeMeters>{10 + i}.0</AltitudeMeters>{extra}</Trackpoint>')
    return ('<?xml version="1.0"?><TrainingCenterDatabase '
            'xmlns="http://www.garmin.com/xmlschemas/TrainingCenterDatabase/v2">'
            '<Activities><Activity Sport="Running"><Id>2026-11-16T00:00:00Z</Id>'
            '<Lap><Track>' + ''.join(pts) + '</Track></Lap></Activity></Activities></TrainingCenterDatabase>').encode()


# ---------------- 逐点提取：hr / cad / speed ----------------

def test_gpx_extracts_hr_cad_speed():
    pts = extract_track_points('a.gpx', gpx_metrics())
    assert len(pts) == 30
    assert all(p['hr'] == 150 for p in pts)
    assert all(p['cad'] == 172 for p in pts)        # GPX cad 已是全步频，不×2
    assert all(abs(p['speed'] - 3.0) < 1e-9 for p in pts)
    assert all(p['ele'] is not None and p['time'] for p in pts)


def test_gpx_missing_metrics_are_none():
    pts = extract_track_points('a.gpx', gpx_metrics(hr=False, cad=False, speed=False))
    assert all(p['hr'] is None and p['cad'] is None and p['speed'] is None for p in pts)
    # 无 speed → pace 由相邻点距离/时间推导（首点 None）
    assert pts[0]['pace'] is None
    assert all(p['pace'] is not None and p['pace'] > 0 for p in pts[1:])


def test_tcx_extracts_hr_cad_speed():
    pts = extract_track_points('a.tcx', tcx_metrics())
    assert all(p['hr'] == 150 for p in pts)
    assert all(p['cad'] == 172 for p in pts)        # TCX 跑步全步频，不×2
    assert all(abs(p['speed'] - 3.0) < 1e-9 for p in pts)


def test_tcx_missing_metrics_are_none():
    pts = extract_track_points('a.tcx', tcx_metrics(hr=False, cad=False, speed=False))
    assert all(p['hr'] is None and p['cad'] is None and p['speed'] is None for p in pts)


def test_fit_extracts_hr_cad_speed_with_x2():
    pts = extract_track_points('a.fit', make_fit_metrics(with_frac=True))
    assert len(pts) == 30
    assert all(p['hr'] == 120 + (i % 40) for i, p in enumerate(pts))
    # cadence 半步频 85-89 + frac(0/0.5) → ×2 全步频
    for i, p in enumerate(pts):
        raw = 85 + i % 5
        frac = 0.5 if i % 2 else 0.0
        assert p['cad'] == round((raw + frac) * 2), (i, p['cad'])
    assert all(p['cad'] >= 170 for p in pts)        # 全步频范围
    assert all(p['speed'] is not None and p['speed'] > 0 for p in pts)


def test_fit_cadence_x2_real_sample():
    """真实 Garmin Fenix5 跑步 FIT（公开 fitparse 测试库）：cadence 原始为半步频，×2 落真实区间。"""
    import os
    import pathlib
    # 真实设备 FIT 夹具不随仓库分发；本地想跑就显式指路。
    sample = pathlib.Path(os.environ.get(
        'POSERUN_REAL_FIT_SAMPLE', 'fixtures/real-fenix5-run-cadence.fit'))
    if not sample.exists():
        pytest.skip('real sample not staged')
    pts = extract_track_points('real.fit', sample.read_bytes())
    cads = [p['cad'] for p in pts if p['cad'] is not None]
    assert cads, 'real sample should yield cadence'
    assert max(cads) <= 220 and max(cads) >= 120    # 全步频合理区间（原始 max95×2=190）
    assert all(p['hr'] is None or 30 <= p['hr'] <= 230 for p in pts)


def test_fit_missing_metrics_are_none():
    pts = extract_track_points('a.fit', make_fit_metrics(with_hr=False, with_cad=False, with_speed=False))
    assert all(p['hr'] is None and p['cad'] is None and p['speed'] is None for p in pts)
    assert pts[0]['pace'] is None
    assert all(p['pace'] is not None for p in pts[1:])   # 由距离/时间推导


# ---------------- pace 推导口径 ----------------

def test_pace_from_speed_priority():
    pts = extract_track_points('a.gpx', gpx_metrics(speed=True))
    # speed=3.0 m/s → 1000/(3*60)=5.5556 min/km，首点也有效
    assert abs(pts[0]['pace'] - 1000 / 180) < 1e-6
    assert all(abs(p['pace'] - 1000 / 180) < 1e-6 for p in pts)


def test_pace_from_distance_time_when_no_speed():
    pts = extract_track_points('a.gpx', gpx_metrics(speed=False))
    assert pts[0]['pace'] is None                 # 首点无 speed → None
    # 相邻点：lat/lon 增量固定，时间差 60s → pace>0 且一致
    p1, p2 = pts[1]['pace'], pts[2]['pace']
    assert p1 > 0 and abs(p1 - p2) < 0.05


def test_pace_none_without_time():
    pts = extract_track_points('a.gpx', gpx_metrics(speed=False, time=False))
    assert all(p['pace'] is None for p in pts)    # 无 speed 无 time → 全 None


def test_pace_none_zero_displacement():
    # 所有点同坐标（零位移），无 speed → pace None
    gpx = ('<?xml version="1.0"?><gpx xmlns="http://www.topografix.com/GPX/1/1"><trk><trkseg>'
           + ''.join(f'<trkpt lat="31.0" lon="121.0"><time>2026-11-16T00:{i:02d}:00Z</time></trkpt>' for i in range(5))
           + '</trkseg></trk></gpx>').encode()
    pts = extract_track_points('a.gpx', gpx)
    assert all(p['pace'] is None for p in pts)


# ---------------- 几何抽稀契约不变 ----------------

def test_simplify_track_keeps_four_key_contract():
    pts = extract_track_points('a.gpx', gpx_metrics())
    out = simplify_track(pts)
    assert all(set(p) == {'lat', 'lon', 'ele', 'time'} for p in out)   # 地图契约不变


# ---------------- 指标序列采样 ----------------

def test_build_metric_samples_uniform_cap_and_endpoints():
    pts = extract_track_points('a.gpx', gpx_metrics(n=3000))
    samples = build_metric_samples(pts)
    assert 2 <= len(samples) <= MAX_METRIC_SAMPLES
    assert samples[0]['d_m'] == 0.0
    assert samples[-1]['d_m'] > samples[0]['d_m']
    # 距离单调不减
    ds = [s['d_m'] for s in samples]
    assert all(b >= a for a, b in zip(ds, ds[1:]))
    assert all(set(s) == {'d_m', 't_s', 'hr', 'cad', 'pace', 'ele'} for s in samples)
    assert all(s['hr'] == 150 and s['cad'] == 172 for s in samples)


def test_build_metric_samples_small_keeps_all():
    pts = extract_track_points('a.gpx', gpx_metrics(n=20))
    samples = build_metric_samples(pts)
    assert len(samples) == 20
    assert samples[0]['d_m'] == 0.0


def test_build_metric_samples_missing_not_zero():
    pts = extract_track_points('a.gpx', gpx_metrics(hr=False, cad=False, ele=False))
    samples = build_metric_samples(pts)
    assert all(s['hr'] is None and s['cad'] is None and s['ele'] is None for s in samples)
    assert all(s['pace'] is not None for s in samples[1:])   # 距离/时间推导仍在


def test_build_metric_samples_too_few_points():
    assert build_metric_samples([]) == []
    assert build_metric_samples([{'lat': 31, 'lon': 121, 'ele': None, 'time': None,
                                  'hr': None, 'cad': None, 'speed': None, 'pace': None}]) == []


def test_build_metric_samples_time_axis_elapsed():
    pts = extract_track_points('a.gpx', gpx_metrics(n=10))
    samples = build_metric_samples(pts)
    assert samples[0]['t_s'] == 0.0
    assert samples[-1]['t_s'] == pytest.approx(9 * 60, abs=1)   # 每分钟一点


# ---------------- 应用 fixture ----------------

@pytest.fixture()
def env(tmp_path):
    """与 test_saved_routes 同口径：running.preview.create_app（轻量 P1 工厂，接好 auth＋running＋删除级联），
    Bearer token 认证（非 session，避免 session 后端）。不触真实凭证、不碰生产。"""
    from running.preview import create_app
    app = create_app(tmp_path)
    app.config['TRACK_MAP_ENABLED'] = True
    auth = app.extensions['poserun_auth']
    store = app.extensions['running_store']
    tokens = {}

    def reg(name):
        user, err = auth.register_user(name, 'pw-123456', '同名跑者')
        assert not err
        tokens[name] = auth.create_token(user)
        return user['id']

    alice = reg('facet_alice')
    bob = reg('facet_bob')
    auth._test_tokens = tokens
    return app, auth, store, alice, bob


def login(client, auth, username):
    # environ_base 自动为该 client 后续所有请求注入 Bearer 头；切换 username 即切换 owner。
    client.environ_base['HTTP_AUTHORIZATION'] = 'Bearer ' + auth._test_tokens[username]


def _import(client, filename, data):
    return client.post('/api/running/activities/import',
                       data={'file': (io.BytesIO(data), filename)}, content_type='multipart/form-data')


def test_schema_v8_and_metrics_table(tmp_path):
    store = RunningStore(tmp_path / 'r.db')
    assert SCHEMA_VERSION == 15
    with store.conn() as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == 15
        cols = {r[1] for r in conn.execute('PRAGMA table_info(activity_metrics)')}
        assert {'user_id', 'activity_id', 'samples_json', 'sample_count', 'axis', 'created_at'} <= cols


def test_schema_v8_rollback_safe(tmp_path):
    """回滚到旧代码：仅重置 user_version，activity_metrics 表留存无害，旧功能不受影响。"""
    store = RunningStore(tmp_path / 'r.db')
    uid = 1
    with store.conn() as conn:
        conn.execute("INSERT INTO activities(user_id,id,start_time,sport,distance_m,duration_s,avg_hr,source,file_sha256,imported_at) "
                     "VALUES(?,?,?,?,?,?,?,?,?,?)",
                     (uid, 1, '2026-11-16T00:00:00+00:00', 'running', 5000, 1800, 150, 'fit', 'a' * 64, '2026-11-16T00:00:00+00:00'))
    store.save_metrics(uid, 1, [{'d_m': 0, 't_s': 0, 'hr': 150, 'cad': 170, 'pace': 5.5, 'ele': 10},
                                {'d_m': 100, 't_s': 30, 'hr': 152, 'cad': 172, 'pace': 5.4, 'ele': 11}])
    # 模拟旧代码回滚：重置 user_version 到 7（旧 SCHEMA_VERSION），表不 DROP
    with store.conn() as conn:
        conn.execute('PRAGMA user_version=7')
    # 重新以当前代码打开：migrate 检测 version<SCHEMA_VERSION → 幂等重建（IF NOT EXISTS），数据留存
    store2 = RunningStore(tmp_path / 'r.db')
    got = store2.activity_metrics(uid, 1)
    assert got is not None and got['sample_count'] == 2
    with store2.conn() as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == 15


def test_import_persists_metrics_when_flag_on(env):
    app, auth, store, alice, bob = env
    app.config['FACET_CHARTS_ENABLED'] = True
    client = app.test_client()
    login(client, auth, 'facet_alice')
    r = _import(client, 'm.gpx', gpx_metrics())
    assert r.status_code == 201
    aid = r.get_json()['activity']['id']
    got = store.activity_metrics(alice, aid)
    assert got is not None
    assert got['axis'] == 'distance'
    assert 2 <= got['sample_count'] <= MAX_METRIC_SAMPLES
    assert got['samples'][0]['hr'] == 150
    # 其他用户读不到
    assert store.activity_metrics(bob, aid) is None


def test_import_no_metrics_when_flag_off(env):
    app, auth, store, alice, bob = env
    client = app.test_client()
    login(client, auth, 'facet_alice')
    r = _import(client, 'm.gpx', gpx_metrics())
    assert r.status_code == 201
    aid = r.get_json()['activity']['id']
    assert store.activity_metrics(alice, aid) is None


def test_facets_api_owner_isolation_and_no_store(env):
    app, auth, store, alice, bob = env
    app.config['FACET_CHARTS_ENABLED'] = True
    client = app.test_client()
    login(client, auth, 'facet_alice')
    aid = _import(client, 'm.gpx', gpx_metrics()).get_json()['activity']['id']
    r = client.get(f'/api/running/activities/{aid}/facets')
    assert r.status_code == 200
    assert r.headers['Cache-Control'] == 'private, no-store'
    j = r.get_json()
    assert j['has_metrics'] is True and j['axis'] == 'distance'
    assert j['metrics']['samples'][0]['hr'] == 150
    assert j['activity']['id'] == aid
    # ?owner= 伪造无效
    r2 = client.get(f'/api/running/activities/{aid}/facets?owner={bob}')
    assert r2.status_code == 200 and r2.get_json()['activity']['id'] == aid
    # B 同名隔离
    login(client, auth, 'facet_bob')
    assert client.get(f'/api/running/activities/{aid}/facets').status_code == 404
    assert client.get(f'/api/running/activities/{aid}/facets?owner={alice}').status_code == 404


def test_facets_device_source_readonly_mutation_403(env):
    """本分支无 device 账号主体（auth role 仅 admin/user；零改动门禁改 auth，不伪造账号类型）。

    'device 403' 的真实约定＝device-source(fit/garmin)记录变更 403、读取允许
    （与 track 同口径，slice② test_device_source_activity_readonly_but_track_readable 已确立）。
    分面图为只读 GET：本人 device-source 活动可读；变更仍 403；跨 owner 404。
    """
    app, auth, store, alice, bob = env
    app.config['FACET_CHARTS_ENABLED'] = True
    app.config['TRACK_MAP_ENABLED'] = True
    app.config['MANUAL_ENTRY_ENABLED'] = True
    client = app.test_client()
    login(client, auth, 'facet_alice')
    aid = _import(client, 'device.fit', make_fit_metrics()).get_json()['activity']['id']
    assert store.activity(alice, aid)['source'] == 'fit'   # device-source
    r = client.get(f'/api/running/activities/{aid}/facets')
    assert r.status_code == 200 and r.get_json()['has_metrics'] is True
    # device-source 记录变更仍 403（store DeviceSourceError，既有门，非新增 auth）
    assert client.patch(f'/api/running/activities/{aid}', json={'distance_km': 9}).status_code == 403
    login(client, auth, 'facet_bob')
    assert client.get(f'/api/running/activities/{aid}/facets').status_code == 404


def test_facets_flag_gate(env):
    app, auth, store, alice, bob = env
    client = app.test_client()
    login(client, auth, 'facet_alice')
    aid = _import(client, 'm.gpx', gpx_metrics()).get_json()['activity']['id']
    # 默认关 → API 与页面 404
    assert app.config['FACET_CHARTS_ENABLED'] is False
    assert client.get(f'/api/running/activities/{aid}/facets').status_code == 404
    assert client.get(f'/activity-facets?id={aid}').status_code == 404
    app.config['FACET_CHARTS_ENABLED'] = True
    assert client.get(f'/api/running/activities/{aid}/facets').status_code == 200
    assert client.get(f'/activity-facets?id={aid}').status_code == 200


def test_facets_old_activity_graceful_degradation(env):
    app, auth, store, alice, bob = env
    app.config['FACET_CHARTS_ENABLED'] = True
    app.config['MANUAL_ENTRY_ENABLED'] = True
    client = app.test_client()
    login(client, auth, 'facet_alice')
    # 手工活动（无指标、无轨迹）
    r = client.post('/api/running/activities', json={'distance_km': 5, 'duration_min': 30,
                                                     'start_time': '2026-11-15T08:00:00+08:00'})
    aid = r.get_json()['activity']['id']
    j = client.get(f'/api/running/activities/{aid}/facets').get_json()
    assert j['has_metrics'] is False and j['metrics'] is None
    assert j['track'] is None


def test_facets_elevation_track_fallback(env):
    app, auth, store, alice, bob = env
    app.config['FACET_CHARTS_ENABLED'] = True
    app.config['TRACK_MAP_ENABLED'] = True
    client = app.test_client()
    login(client, auth, 'facet_alice')
    # 导入时 FACET 关、TRACK 开 → 有轨迹无指标（模拟旧活动）
    app.config['FACET_CHARTS_ENABLED'] = False
    aid = _import(client, 'm.gpx', gpx_metrics()).get_json()['activity']['id']
    app.config['FACET_CHARTS_ENABLED'] = True
    j = client.get(f'/api/running/activities/{aid}/facets').get_json()
    assert j['has_metrics'] is False
    assert j['track'] is not None and 'points' in j['track']   # 海拔可沿用轨迹（原始 track 对象）


def test_delete_user_cascades_metrics(env):
    app, auth, store, alice, bob = env
    app.config['FACET_CHARTS_ENABLED'] = True
    client = app.test_client()
    login(client, auth, 'facet_alice')
    aid = _import(client, 'm.gpx', gpx_metrics()).get_json()['activity']['id']
    assert store.activity_metrics(alice, aid) is not None
    auth.delete_user(alice)
    with store.conn() as conn:
        n = conn.execute('SELECT COUNT(*) FROM activity_metrics WHERE user_id=?', (alice,)).fetchone()[0]
    assert n == 0


def test_dashboard_exposes_facet_flag(env):
    app, auth, store, alice, bob = env
    client = app.test_client()
    login(client, auth, 'facet_alice')
    assert client.get('/api/running/dashboard').get_json()['facet_charts_enabled'] is False
    app.config['FACET_CHARTS_ENABLED'] = True
    assert client.get('/api/running/dashboard').get_json()['facet_charts_enabled'] is True
    assert client.get('/api/running/activities').get_json()['facet_charts_enabled'] is True