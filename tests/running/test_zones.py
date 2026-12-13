"""P2 缺口批切片⑥ 区间：本人版本化阈值＋time-in-zone 积分＋ZONES_ENABLED 默认关。AGPL-3.0

口径（契约）：
- zone_thresholds(user_id,kind,version,effective_from,boundaries_json,created_at)，
  schema v7→v8 additive（CREATE TABLE IF NOT EXISTS，无 DROP，回滚安全）；
- 阈值由本人定义：每次保存新增版本，旧版本保留可追溯；算法不生成阈值、不评分、不诊断；
- 选用：effective_from≤活动日期（北京 UTC+8）的版本中取 max(effective_from, version)；
  活动早于全部版本 → 沿用最早版本（本人定义的追溯适用，响应标注所选版本）；
- boundaries 为严格升序有限正数（2..12 个），区间 i = [b[i], b[i+1])，末区间含上界；
  低于首界/高于末界分别记 below/above，不夹逼、不补零。
"""
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from running.running_store import RunningStore, SCHEMA_VERSION

BJT = timezone(timedelta(hours=8))
# 写入管线会脱敏字面认证前缀，用 chr 构造（同切片③浏览器测试口径）
AUTH_SCHEME = ''.join(chr(c) for c in [66, 101, 97, 114, 101, 114, 32])


@pytest.fixture()
def store(tmp_path):
    return RunningStore(tmp_path / 'running.db')


@pytest.fixture()
def env(tmp_path):
    """与 test_facet_charts 同口径：running.preview.create_app 轻量工厂＋Bearer token。"""
    from running.preview import create_app
    app = create_app(tmp_path)
    app.config['TRACK_MAP_ENABLED'] = True
    app.config['FACET_CHARTS_ENABLED'] = True
    app.config['ZONES_ENABLED'] = True
    auth = app.extensions['poserun_auth']
    store = app.extensions['running_store']
    tokens = {}

    def reg(name):
        user, err = auth.register_user(name, 'pw-123456', '区间跑者')
        assert not err
        tokens[name] = auth.create_token(user)
        return user['id']

    alice = reg('zone_alice')
    bob = reg('zone_bob')
    auth._test_tokens = tokens
    return app, auth, store, alice, bob


def login(client, auth, username):
    client.environ_base['HTTP_AUTHORIZATION'] = AUTH_SCHEME + auth._test_tokens[username]


# ---------- schema v8：additive zone_thresholds ----------

def test_schema_v8_additive_zone_thresholds(store):
    assert SCHEMA_VERSION == 19
    with store.conn() as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION
        cols = {r[1] for r in conn.execute('PRAGMA table_info(zone_thresholds)')}
    assert cols == {'user_id', 'kind', 'version', 'effective_from',
                    'boundaries_json', 'created_at'}


def test_v7_to_v8_migration_keeps_existing_data(tmp_path):
    db = str(tmp_path / 'v7.db')
    store = RunningStore(db)
    row, _ = store.add(1, {'start_time': '2026-11-10T07:00:00+08:00', 'sport': 'running',
                           'distance_m': 5000, 'duration_s': 1800, 'source': 'fit',
                           'file_sha256': 'legacy-sha'})
    samples = [{'d_m': i * 100.0, 't_s': float(i * 30), 'hr': 130 + i,
                'cad': None, 'pace': 6.0, 'ele': None} for i in range(10)]
    store.save_metrics(1, row['id'], samples)
    with store.conn() as conn:
        conn.execute('DROP TABLE zone_thresholds')
        conn.execute('PRAGMA user_version = 7')
    again = RunningStore(db)   # v9 代码重开 v7 库：additive 补建，旧数据零丢失
    with again.conn() as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION
        assert conn.execute('SELECT COUNT(*) FROM activities').fetchone()[0] == 1
        assert conn.execute('SELECT COUNT(*) FROM activity_metrics').fetchone()[0] == 1
        assert conn.execute("SELECT name FROM sqlite_master WHERE type='table' "
                            "AND name='zone_thresholds'").fetchone()
    assert again.activity_metrics(1, row['id'])['samples'] == samples


def test_v8_rollback_reopen_is_additive_and_idempotent(tmp_path):
    db = str(tmp_path / 'rollback.db')
    store = RunningStore(db)
    store.save_zone_thresholds(1, 'hr', [120, 140, 160], effective_from='2026-11-01')
    with store.conn() as conn:
        conn.execute('PRAGMA user_version = 7')   # 模拟回滚到 v7 代码
    again = RunningStore(db)
    with again.conn() as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION
        assert conn.execute('SELECT COUNT(*) FROM zone_thresholds').fetchone()[0] == 1


# ---------- 阈值版本化：新增/选用/旧版保留 ----------

def test_threshold_versioning_append_only(store):
    v1 = store.save_zone_thresholds(1, 'hr', [120, 140, 160], effective_from='2026-11-01')
    v2 = store.save_zone_thresholds(1, 'hr', [125, 145, 165], effective_from='2026-11-10')
    assert v1['version'] == 1 and v2['version'] == 2
    assert v1['kind'] == 'hr' and v1['effective_from'] == '2026-11-01'
    assert v1['boundaries'] == [120.0, 140.0, 160.0]
    versions = store.zone_thresholds(1, 'hr')
    assert [v['version'] for v in versions] == [2, 1]   # 新版在前
    assert versions[1]['boundaries'] == [120.0, 140.0, 160.0]   # 旧版原样保留
    # kind 独立计版本
    p1 = store.save_zone_thresholds(1, 'pace', [4.5, 5.5, 6.5], effective_from='2026-11-01')
    assert p1['version'] == 1
    both = store.zone_thresholds(1)
    assert {v['kind'] for v in both} == {'hr', 'pace'}
    assert len(both) == 3


def test_threshold_effective_from_defaults_to_beijing_today(store):
    v = store.save_zone_thresholds(1, 'hr', [120, 140, 160])
    assert v['effective_from'] == datetime.now(BJT).date().isoformat()


def test_threshold_selection_by_effective_from_and_version(store):
    store.save_zone_thresholds(1, 'hr', [120, 140, 160], effective_from='2026-11-01')   # v1
    store.save_zone_thresholds(1, 'hr', [125, 145, 165], effective_from='2026-11-10')   # v2
    store.save_zone_thresholds(1, 'hr', [130, 150, 170], effective_from='2026-11-10')   # v3 同日
    sel = store.select_zone_threshold(1, 'hr', '2026-11-15')
    assert sel['version'] == 3                       # 同日取最大版本
    assert store.select_zone_threshold(1, 'hr', '2026-11-10')['version'] == 3
    assert store.select_zone_threshold(1, 'hr', '2026-11-05')['version'] == 1
    # 活动早于全部版本 → 沿用最早版本（本人定义追溯适用，非编造）
    early = store.select_zone_threshold(1, 'hr', '2026-10-01')
    assert early['version'] == 1 and early['effective_from'] == '2026-11-01'
    assert store.select_zone_threshold(1, 'pace', '2026-11-15') is None   # 缺阈值→None
    assert store.select_zone_threshold(2, 'hr', '2026-11-15') is None     # owner 隔离


def test_threshold_validation_rejects_bad_input(store):
    bad = [
        ('cardio', [120, 140]),          # 非法 kind
        ('hr', '120,140'),               # 非列表
        ('hr', [140]),                   # 少于 2 界
        ('hr', list(range(2, 16))),      # 超过 12 界
        ('hr', [140, 120]),              # 非升序
        ('hr', [120, 120]),              # 相等非严格升序
        ('hr', [120, float('nan')]),     # 非有限
        ('hr', [120, float('inf')]),
        ('hr', [0, 140]),                # 非正
        ('hr', [-10, 140]),
        ('hr', [120, True]),             # bool 不是数值
        ('hr', [120, '140']),            # 字符串不是数值
    ]
    for kind, boundaries in bad:
        with pytest.raises(ValueError):
            store.save_zone_thresholds(1, kind, boundaries)
    with pytest.raises(ValueError):
        store.save_zone_thresholds(1, 'hr', [120, 140], effective_from='2026/11/01')
    with pytest.raises(ValueError):
        store.save_zone_thresholds(1, 'hr', [120, 140], effective_from='not-a-date')
    assert store.zone_thresholds(1) == []   # 拒绝后不留痕


def test_threshold_owner_isolation_at_store_level(store):
    store.save_zone_thresholds(1, 'hr', [120, 140, 160], effective_from='2026-11-01')
    assert store.zone_thresholds(2) == []
    v = store.save_zone_thresholds(2, 'hr', [100, 120], effective_from='2026-11-01')
    assert v['version'] == 1   # 各用户版本独立
    assert len(store.zone_thresholds(1)) == 1


def test_delete_user_cascades_zone_thresholds(env):
    app, auth, store, alice, bob = env
    store.save_zone_thresholds(alice, 'hr', [120, 140, 160])
    store.save_zone_thresholds(alice, 'pace', [4.5, 5.5, 6.5])
    store.save_zone_thresholds(bob, 'hr', [110, 130, 150])
    assert auth.delete_user(alice) is None
    assert store.zone_thresholds(alice) == []
    assert len(store.zone_thresholds(bob)) == 1


# ---------- 分析层：time-in-zone 确定性积分（纯函数） ----------

from running.zone_analysis import time_in_zones, split_by_device, ZONE_ALGORITHM_VERSION


def _samples(pairs):
    """pairs: (t_s, value) 列表 → 采样 dict（key 由调用方指定）。"""
    return [{'t_s': t, 'hr': v, 'pace': v} for t, v in pairs]


def test_time_in_zones_left_endpoint_hold():
    # 边界 [120,140,160] → 2 区间：Z1=[120,140) Z2=[140,160]；左端点保持
    s = _samples([(0, 110), (30, 130), (60, 150), (90, 170), (120, 150)])
    r = time_in_zones(s, [120, 140, 160], 'hr')
    assert r['algorithm_version'] == ZONE_ALGORITHM_VERSION
    assert [z['seconds'] for z in r['zones']] == [30.0, 30.0]   # Z1=130段, Z2=150段
    assert r['below_s'] == 30.0    # 110 < 120
    assert r['above_s'] == 30.0    # 170 > 160
    assert r['unknown_s'] == 0.0
    assert r['gap_segments'] == 0
    assert r['total_s'] == 120.0 and r['covered_s'] == 120.0
    assert r['zones'][0]['pct'] == 25.0   # 30/120
    assert r['sample_count'] == 5


def test_time_in_zones_last_boundary_inclusive():
    # 末区间含上界：v==160 归 Z2，不算 above
    r = time_in_zones(_samples([(0, 160), (30, 160)]), [120, 140, 160], 'hr')
    assert r['zones'][1]['seconds'] == 30.0
    assert r['above_s'] == 0.0


def test_time_in_zones_missing_metric_is_unknown_not_zero():
    # 中间点缺测：该段时长记 unknown，不拿零补漏、不插值到相邻区间
    s = _samples([(0, 130), (30, None), (60, 150), (90, 150)])
    r = time_in_zones(s, [120, 140, 160], 'hr')
    assert r['zones'][0]['seconds'] == 30.0   # 130 段
    assert r['zones'][1]['seconds'] == 30.0   # 150 段（60→90）
    assert r['unknown_s'] == 30.0             # 30→60 段值缺测
    assert r['total_s'] == 90.0 and r['covered_s'] == 60.0


def test_time_in_zones_gap_no_time_fabrication():
    # t_s 缺测 → dt 不可算 → gap_segments，时长不虚构（不进 total）
    s = [{'t_s': 0, 'hr': 130}, {'t_s': None, 'hr': 130},
         {'t_s': 60, 'hr': 150}, {'t_s': 90, 'hr': 150}]
    r = time_in_zones(s, [120, 140, 160], 'hr')
    assert r['gap_segments'] == 2          # 0→None 与 None→60 两段
    assert r['total_s'] == 30.0            # 仅 60→90 可算
    assert r['zones'][1]['seconds'] == 30.0


def test_time_in_zones_non_increasing_time_is_gap():
    s = _samples([(0, 130), (30, 130), (30, 150), (60, 150)])
    r = time_in_zones(s, [120, 140, 160], 'hr')
    assert r['gap_segments'] == 1          # 30→30 dt=0
    assert r['total_s'] == 60.0            # 0→30 与 30→60


def test_time_in_zones_all_missing_returns_none():
    assert time_in_zones(_samples([(0, None), (30, None)]), [120, 140, 160], 'hr') is None


def test_time_in_zones_too_few_samples_returns_none():
    assert time_in_zones([], [120, 140, 160], 'hr') is None
    assert time_in_zones(_samples([(0, 130)]), [120, 140, 160], 'hr') is None


def test_time_in_zones_nonfinite_value_is_unknown():
    r = time_in_zones(_samples([(0, float('nan')), (30, 130)]), [120, 140, 160], 'hr')
    assert r['unknown_s'] == 30.0 and r['covered_s'] == 0.0


def test_time_in_zones_all_gaps_returns_none():
    s = [{'t_s': None, 'hr': 130}, {'t_s': None, 'hr': 150}]
    assert time_in_zones(s, [120, 140, 160], 'hr') is None


def test_time_in_zones_pace_orientation():
    # pace min/km 越小越快：Z1 为最快区间；4.0<4.5 → below（更快），7.0>6.5 → above（更慢）
    s = _samples([(0, 4.0), (30, 5.0), (60, 6.0), (90, 7.0), (120, 5.0)])
    r = time_in_zones(s, [4.5, 5.5, 6.5], 'pace')
    assert [z['seconds'] for z in r['zones']] == [30.0, 30.0]   # 5.0→Z1, 6.0→Z2
    assert r['below_s'] == 30.0 and r['above_s'] == 30.0


# ---------- 分析层：来源/设备切换断趋势（纯函数） ----------

def test_split_by_device_breaks_on_source_and_device():
    rows = [
        {'source': 'fit', 'device': 'garmin/fr945', 'id': 1},
        {'source': 'fit', 'device': 'garmin/fr945', 'id': 2},
        {'source': 'garmin', 'device': 'garmin/fr945', 'id': 3},   # source 切换
        {'source': 'garmin', 'device': 'garmin/fr255', 'id': 4},   # device 切换
        {'source': 'garmin', 'device': 'garmin/fr255', 'id': 5},
        {'source': 'fit', 'device': 'garmin/fr945', 'id': 6},      # 回到 fit/fr945 仍断开
    ]
    segs = split_by_device(rows)
    assert [len(s['rows']) for s in segs] == [2, 1, 2, 1]
    assert [(s['source'], s['device']) for s in segs] == [
        ('fit', 'garmin/fr945'), ('garmin', 'garmin/fr945'),
        ('garmin', 'garmin/fr255'), ('fit', 'garmin/fr945')]
    assert split_by_device([]) == []


def test_split_by_device_none_device_groups_by_source():
    rows = [{'source': 'fit', 'device': None, 'id': 1},
            {'source': 'fit', 'device': None, 'id': 2},
            {'source': 'manual', 'device': None, 'id': 3}]
    segs = split_by_device(rows)
    assert [len(s['rows']) for s in segs] == [2, 1]


# ---------- 分析层：活动区间 builder（复用 activity_metrics＋版本化阈值） ----------

def _add_activity(store, uid, start='2026-11-10T07:00:00+08:00', source='fit',
                  device=None, sha=None, samples=None):
    row, _ = store.add(uid, {'start_time': start, 'sport': 'running', 'distance_m': 5000,
                             'duration_s': 1800, 'source': source, 'device': device,
                             'file_sha256': sha or ('sha-' + start + source)})
    if samples is not None:
        store.save_metrics(uid, row['id'], samples)
    return row


def test_activity_zones_builder_hr_and_pace(env):
    from running.zone_analysis import activity_zones
    app, auth, store, alice, bob = env
    store.save_zone_thresholds(alice, 'hr', [120, 140, 160], effective_from='2026-11-01')
    store.save_zone_thresholds(alice, 'pace', [4.5, 5.5, 6.5], effective_from='2026-11-01')
    samples = [{'d_m': i * 100.0, 't_s': float(i * 30), 'hr': 130 + (i % 3) * 10,
                'cad': 170, 'pace': 5.0 + (i % 3) * 0.5, 'ele': 10} for i in range(5)]
    row = _add_activity(store, alice, device='garmin/fr945', samples=samples)
    r = activity_zones(store, alice, row)
    assert r['has_zones'] is True
    assert r['source'] == 'fit' and r['device'] == 'garmin/fr945'
    assert r['algorithm_version'] == ZONE_ALGORITHM_VERSION
    assert r['hr']['has_zones'] is True and r['hr']['threshold_version'] == 1
    assert r['hr']['effective_from'] == '2026-11-01'
    assert r['hr']['boundaries'] == [120.0, 140.0, 160.0]
    assert r['pace']['has_zones'] is True and r['pace']['threshold_version'] == 1
    assert sum(z['seconds'] for z in r['hr']['zones']) + r['hr']['below_s'] + r['hr']['above_s'] == r['hr']['covered_s']


def test_activity_zones_no_threshold_degrades(env):
    from running.zone_analysis import activity_zones
    app, auth, store, alice, bob = env
    samples = [{'d_m': 0, 't_s': 0, 'hr': 130, 'cad': 170, 'pace': 5.0, 'ele': 10},
               {'d_m': 100, 't_s': 30, 'hr': 150, 'cad': 172, 'pace': 5.5, 'ele': 11}]
    row = _add_activity(store, alice, samples=samples)
    r = activity_zones(store, alice, row)   # 无任何阈值
    assert r['has_zones'] is False
    assert r['hr']['has_zones'] is False and r['hr']['reason'] == 'no_threshold'
    assert r['pace']['reason'] == 'no_threshold'


def test_activity_zones_no_metrics_degrades(env):
    from running.zone_analysis import activity_zones
    app, auth, store, alice, bob = env
    store.save_zone_thresholds(alice, 'hr', [120, 140, 160])
    row = _add_activity(store, alice)   # 无 metrics
    r = activity_zones(store, alice, row)
    assert r['has_zones'] is False
    assert r['hr']['reason'] == 'no_metrics' and r['pace']['reason'] == 'no_metrics'


def test_activity_zones_no_series_degrades(env):
    from running.zone_analysis import activity_zones
    app, auth, store, alice, bob = env
    store.save_zone_thresholds(alice, 'hr', [120, 140, 160])
    store.save_zone_thresholds(alice, 'pace', [4.5, 5.5, 6.5])
    # metrics 存在但 hr 全缺测 → 该维度 no_series
    samples = [{'d_m': 0, 't_s': 0, 'hr': None, 'cad': 170, 'pace': 5.0, 'ele': 10},
               {'d_m': 100, 't_s': 30, 'hr': None, 'cad': 172, 'pace': 5.5, 'ele': 11}]
    row = _add_activity(store, alice, samples=samples)
    r = activity_zones(store, alice, row)
    assert r['hr']['has_zones'] is False and r['hr']['reason'] == 'no_series'
    assert r['pace']['has_zones'] is True   # pace 有序列有阈值


def test_activity_zones_selects_version_by_activity_date(env):
    from running.zone_analysis import activity_zones
    app, auth, store, alice, bob = env
    store.save_zone_thresholds(alice, 'hr', [120, 140, 160], effective_from='2026-11-01')   # v1
    store.save_zone_thresholds(alice, 'hr', [130, 150, 170], effective_from='2026-11-08')   # v2
    samples = [{'d_m': 0, 't_s': 0, 'hr': 135, 'cad': 170, 'pace': 5.0, 'ele': 10},
               {'d_m': 100, 't_s': 30, 'hr': 155, 'cad': 172, 'pace': 5.5, 'ele': 11}]
    early = _add_activity(store, alice, start='2026-11-05T07:00:00+08:00', sha='s-early', samples=samples)
    late = _add_activity(store, alice, start='2026-11-10T07:00:00+08:00', sha='s-late', samples=samples)
    assert activity_zones(store, alice, early)['hr']['threshold_version'] == 1
    assert activity_zones(store, alice, late)['hr']['threshold_version'] == 2


# ---------- 分析层：区间趋势 builder（跨来源/设备断线＋按活动日期选版本） ----------

def test_zone_trend_segments_and_version_selection(env):
    from running.zone_analysis import zone_trend
    app, auth, store, alice, bob = env
    store.save_zone_thresholds(alice, 'hr', [120, 140, 160], effective_from='2026-11-01')   # v1
    store.save_zone_thresholds(alice, 'hr', [130, 150, 170], effective_from='2026-11-08')   # v2
    samples = [{'d_m': 0, 't_s': 0, 'hr': 135, 'cad': 170, 'pace': 5.0, 'ele': 10},
               {'d_m': 100, 't_s': 30, 'hr': 155, 'cad': 172, 'pace': 5.5, 'ele': 11}]
    _add_activity(store, alice, start='2026-11-05T07:00:00+08:00', source='fit', device='garmin/fr945', sha='t1', samples=samples)
    _add_activity(store, alice, start='2026-11-06T07:00:00+08:00', source='fit', device='garmin/fr945', sha='t2', samples=samples)
    _add_activity(store, alice, start='2026-11-09T07:00:00+08:00', source='garmin', device='garmin/fr255', sha='t3', samples=samples)
    r = zone_trend(store, alice, 'hr')
    assert r['kind'] == 'hr' and r['algorithm_version'] == ZONE_ALGORITHM_VERSION
    segs = r['segments']
    assert [len(s['points']) for s in segs] == [2, 1]   # fit/fr945 两点，garmin/fr255 一点（断开）
    assert segs[0]['source'] == 'fit' and segs[0]['device'] == 'garmin/fr945'
    assert segs[1]['source'] == 'garmin' and segs[1]['device'] == 'garmin/fr255'
    # 按活动日期选版本：11-05/06 → v1，11-09 → v2
    assert [p['threshold_version'] for p in segs[0]['points']] == [1, 1]
    assert segs[1]['points'][0]['threshold_version'] == 2
    # 时间升序
    assert segs[0]['points'][0]['start_time'] < segs[0]['points'][1]['start_time']


def test_zone_trend_owner_isolation(env):
    from running.zone_analysis import zone_trend
    app, auth, store, alice, bob = env
    store.save_zone_thresholds(alice, 'hr', [120, 140, 160])
    samples = [{'d_m': 0, 't_s': 0, 'hr': 135, 'cad': 170, 'pace': 5.0, 'ele': 10},
               {'d_m': 100, 't_s': 30, 'hr': 155, 'cad': 172, 'pace': 5.5, 'ele': 11}]
    _add_activity(store, alice, samples=samples)
    assert zone_trend(store, bob, 'hr')['segments'] == []   # bob 无数据


# ---------- 数据层补充：device 列 additive＋FIT 设备提取 ----------

def test_device_column_additive_and_migration(tmp_path):
    db = str(tmp_path / 'dev.db')
    store = RunningStore(db)
    with store.conn() as conn:
        assert 'device' in {r[1] for r in conn.execute('PRAGMA table_info(activities)')}
    row, _ = store.add(1, {'start_time': '2026-11-10T07:00:00+08:00', 'sport': 'running',
                           'distance_m': 5000, 'duration_s': 1800, 'source': 'fit',
                           'device': 'garmin/fr945', 'file_sha256': 'dev-sha'})
    assert row['device'] == 'garmin/fr945'
    # 回滚到 v7 再重开：device 列留存、数据不丢
    with store.conn() as conn:
        conn.execute('PRAGMA user_version = 7')
    again = RunningStore(db)
    with again.conn() as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION
        assert conn.execute('SELECT device FROM activities WHERE id=?', (row['id'],)).fetchone()[0] == 'garmin/fr945'


def _fit_with_device(with_device=True, manufacturer=1, product=255):
    import struct
    from fitparse.records import Crc
    fields = [(2, 4, 0x86), (5, 1, 0), (9, 4, 0x86), (8, 4, 0x86), (16, 1, 2)]
    definition = bytes([0x40, 0, 0]) + struct.pack('<H', 18) + bytes([len(fields)]) + b''.join(bytes(f) for f in fields)
    session_data = definition + bytes([0]) + struct.pack('<IBIIB', 1163808000, 1, 500000, 1800000, 145)
    msgs = b''
    if with_device:
        dfields = [(0, 1, 0x02), (1, 2, 0x84), (2, 2, 0x84)]
        ddef = bytes([0x41, 0, 0]) + struct.pack('<H', 23) + bytes([len(dfields)]) + b''.join(bytes(f) for f in dfields)
        msgs += ddef + bytes([1]) + struct.pack('<BHH', 0, manufacturer, product)
    msgs += session_data
    header = struct.pack('<BBHI4s', 12, 0x10, 100, len(msgs), b'.FIT')
    body = header + msgs
    return body + struct.pack('<H', Crc.calculate(body))


def test_parse_fit_extracts_device_when_present():
    from running.fit_import import parse_fit
    with_dev = parse_fit(_fit_with_device(True))
    assert with_dev['device']                      # 非空设备标记
    assert isinstance(with_dev['device'], str)
    without = parse_fit(_fit_with_device(False))
    assert without['device'] is None               # 无 device_info → 诚实 unknown，不编造


# ---------- API 层：阈值 CRUD＋活动区间＋趋势＋ZONES_ENABLED 两态＋owner 隔离 ----------

import io
from test_facet_charts import make_fit_metrics, gpx_metrics


def _import(client, filename, data):
    return client.post('/api/running/activities/import',
                       data={'file': (io.BytesIO(data), filename)}, content_type='multipart/form-data')


def test_zones_thresholds_crud_versioned_api(env):
    app, auth, store, alice, bob = env
    client = app.test_client()
    login(client, auth, 'zone_alice')
    r1 = client.post('/api/running/zones/thresholds', json={'kind': 'hr', 'boundaries': [120, 140, 160], 'effective_from': '2026-11-01'})
    assert r1.status_code == 201
    assert r1.get_json()['threshold']['version'] == 1
    assert r1.headers['Cache-Control'] == 'private, no-store'
    r2 = client.post('/api/running/zones/thresholds', json={'kind': 'hr', 'boundaries': [125, 145, 165], 'effective_from': '2026-11-15'})
    assert r2.status_code == 201 and r2.get_json()['threshold']['version'] == 2
    lst = client.get('/api/running/zones/thresholds?kind=hr')
    assert lst.status_code == 200
    versions = lst.get_json()['thresholds']
    assert [v['version'] for v in versions] == [2, 1]      # 新版在前，旧版保留可追溯
    assert versions[1]['boundaries'] == [120.0, 140.0, 160.0]
    assert client.get('/api/running/zones/thresholds?kind=pace').get_json()['thresholds'] == []


def test_zones_thresholds_save_validation_400(env):
    app, auth, store, alice, bob = env
    client = app.test_client()
    login(client, auth, 'zone_alice')
    assert client.post('/api/running/zones/thresholds', json={'kind': 'hr', 'boundaries': [160, 140, 120]}).status_code == 400
    assert client.post('/api/running/zones/thresholds', json={'kind': 'hr', 'boundaries': [120]}).status_code == 400
    assert client.post('/api/running/zones/thresholds', json={'kind': 'bogus', 'boundaries': [1, 2, 3]}).status_code == 400
    assert client.post('/api/running/zones/thresholds', json={'kind': 'hr'}).status_code == 400
    assert client.post('/api/running/zones/thresholds', data='notjson', content_type='text/plain').status_code == 400


def test_zones_thresholds_owner_isolation_and_forgery(env):
    app, auth, store, alice, bob = env
    client = app.test_client()
    login(client, auth, 'zone_alice')
    client.post('/api/running/zones/thresholds', json={'kind': 'hr', 'boundaries': [120, 140, 160]})
    assert len(client.get('/api/running/zones/thresholds').get_json()['thresholds']) == 1
    login(client, auth, 'zone_bob')
    assert client.get('/api/running/zones/thresholds').get_json()['thresholds'] == []
    # ?owner= 伪造无效：仍仅会话 uid（bob），读不到 alice 阈值
    assert client.get(f'/api/running/zones/thresholds?owner={alice}').get_json()['thresholds'] == []
    # bob 保存不影响 alice
    client.post('/api/running/zones/thresholds', json={'kind': 'hr', 'boundaries': [110, 130, 150]})
    login(client, auth, 'zone_alice')
    assert client.get('/api/running/zones/thresholds').get_json()['thresholds'][0]['boundaries'] == [120.0, 140.0, 160.0]


def test_zones_thresholds_flag_gate(env):
    app, auth, store, alice, bob = env
    app.config['ZONES_ENABLED'] = False
    client = app.test_client()
    login(client, auth, 'zone_alice')
    assert client.get('/api/running/zones/thresholds').status_code == 404
    assert client.post('/api/running/zones/thresholds', json={'kind': 'hr', 'boundaries': [1, 2, 3]}).status_code == 404
    assert client.get('/activity-zones').status_code == 404


def test_activity_zones_api(env):
    app, auth, store, alice, bob = env
    client = app.test_client()
    login(client, auth, 'zone_alice')
    store.save_zone_thresholds(alice, 'hr', [120, 140, 160], effective_from='2026-11-01')
    store.save_zone_thresholds(alice, 'pace', [4.5, 5.5, 6.5], effective_from='2026-11-01')
    aid = _import(client, 'm.gpx', gpx_metrics()).get_json()['activity']['id']
    r = client.get(f'/api/running/activities/{aid}/zones')
    assert r.status_code == 200
    assert r.headers['Cache-Control'] == 'private, no-store'
    j = r.get_json()
    assert j['has_zones'] is True
    assert j['algorithm_version'] == ZONE_ALGORITHM_VERSION
    assert j['hr']['has_zones'] is True and j['hr']['threshold_version'] == 1
    assert j['pace']['has_zones'] is True
    assert j['hr']['zones'] and j['hr']['unknown_s'] is not None
    assert j['activity']['id'] == aid and 'source' in j


def test_activity_zones_api_no_threshold_degrades(env):
    app, auth, store, alice, bob = env
    client = app.test_client()
    login(client, auth, 'zone_alice')
    aid = _import(client, 'm.gpx', gpx_metrics()).get_json()['activity']['id']
    r = client.get(f'/api/running/activities/{aid}/zones')
    assert r.status_code == 200
    j = r.get_json()
    assert j['has_zones'] is False
    assert j['hr']['reason'] == 'no_threshold' and j['pace']['reason'] == 'no_threshold'


def test_activity_zones_api_owner_isolation_and_forgery(env):
    app, auth, store, alice, bob = env
    client = app.test_client()
    login(client, auth, 'zone_alice')
    store.save_zone_thresholds(alice, 'hr', [120, 140, 160])
    aid = _import(client, 'm.gpx', gpx_metrics()).get_json()['activity']['id']
    assert client.get(f'/api/running/activities/{aid}/zones?owner={bob}').status_code == 200  # 伪造无效，仍本人
    login(client, auth, 'zone_bob')
    assert client.get(f'/api/running/activities/{aid}/zones').status_code == 404
    assert client.get(f'/api/running/activities/{aid}/zones?owner={alice}').status_code == 404


def test_activity_zones_device_source_readonly_mutation_403(env):
    """'device 403' 约定（同切片③）：device-source(fit) 记录读取允许、变更 403；无独立 device 账号主体。"""
    app, auth, store, alice, bob = env
    app.config['MANUAL_ENTRY_ENABLED'] = True
    client = app.test_client()
    login(client, auth, 'zone_alice')
    store.save_zone_thresholds(alice, 'hr', [120, 140, 160])
    aid = _import(client, 'device.fit', make_fit_metrics()).get_json()['activity']['id']
    assert store.activity(alice, aid)['source'] == 'fit'
    r = client.get(f'/api/running/activities/{aid}/zones')
    assert r.status_code == 200 and r.get_json()['has_zones'] is True   # 本人 device-source 可读
    assert client.patch(f'/api/running/activities/{aid}', json={'distance_km': 9}).status_code == 403  # 变更仍 403
    login(client, auth, 'zone_bob')
    assert client.get(f'/api/running/activities/{aid}/zones').status_code == 404


def test_activity_zones_flag_gate(env):
    app, auth, store, alice, bob = env
    app.config['ZONES_ENABLED'] = False
    client = app.test_client()
    login(client, auth, 'zone_alice')
    aid = _import(client, 'm.gpx', gpx_metrics()).get_json()['activity']['id']
    assert client.get(f'/api/running/activities/{aid}/zones').status_code == 404


def test_zones_trend_api_device_break(env):
    app, auth, store, alice, bob = env
    client = app.test_client()
    login(client, auth, 'zone_alice')
    store.save_zone_thresholds(alice, 'hr', [120, 140, 160], effective_from='2026-11-01')
    hr_samples = [{'d_m': i * 100.0, 't_s': float(i * 30), 'hr': 130 + (i % 3) * 10,
                   'cad': 170, 'pace': 5.0, 'ele': 10} for i in range(5)]
    _add_activity(store, alice, start='2026-11-10T07:00:00+08:00', device='garmin/fr945', samples=hr_samples)
    _add_activity(store, alice, start='2026-11-12T07:00:00+08:00', device='garmin/fr945', samples=hr_samples)
    _add_activity(store, alice, start='2026-11-14T07:00:00+08:00', device='garmin/fr255', samples=hr_samples)
    r = client.get('/api/running/zones/trend?kind=hr')
    assert r.status_code == 200
    assert r.headers['Cache-Control'] == 'private, no-store'
    j = r.get_json()
    assert j['kind'] == 'hr' and j['algorithm_version'] == ZONE_ALGORITHM_VERSION
    segs = j['segments']
    assert len(segs) == 2                                   # 设备切换断开趋势线
    assert segs[0]['device'] == 'garmin/fr945' and len(segs[0]['points']) == 2
    assert segs[1]['device'] == 'garmin/fr255' and len(segs[1]['points']) == 1
    assert all(p['has_zones'] for s in segs for p in s['points'])
    assert client.get('/api/running/zones/trend?kind=bogus').status_code == 400


def test_zones_trend_flag_gate_and_owner(env):
    app, auth, store, alice, bob = env
    client = app.test_client()
    login(client, auth, 'zone_alice')
    store.save_zone_thresholds(alice, 'hr', [120, 140, 160])
    _add_activity(store, alice, device='garmin/fr945',
                  samples=[{'d_m': 0, 't_s': 0, 'hr': 130, 'cad': 170, 'pace': 5.0, 'ele': 10},
                           {'d_m': 100, 't_s': 30, 'hr': 150, 'cad': 172, 'pace': 5.5, 'ele': 11}])
    assert client.get('/api/running/zones/trend?kind=hr').get_json()['segments'][0]['points']
    login(client, auth, 'zone_bob')
    assert client.get('/api/running/zones/trend?kind=hr').get_json()['segments'] == []  # bob 无活动
    app.config['ZONES_ENABLED'] = False
    assert client.get('/api/running/zones/trend?kind=hr').status_code == 404


def test_import_persists_metrics_when_zones_only_on(env):
    """ZONES_ENABLED 单独开启（分面/轨迹关）→ 导入仍存指标序列（zones 复用 activity_metrics）。"""
    app, auth, store, alice, bob = env
    app.config['FACET_CHARTS_ENABLED'] = False
    app.config['TRACK_MAP_ENABLED'] = False
    client = app.test_client()
    login(client, auth, 'zone_alice')
    aid = _import(client, 'm.gpx', gpx_metrics()).get_json()['activity']['id']
    got = store.activity_metrics(alice, aid)
    assert got is not None and got['sample_count'] >= 2


def test_dashboard_exposes_zones_enabled(env):
    app, auth, store, alice, bob = env
    client = app.test_client()
    login(client, auth, 'zone_alice')
    assert client.get('/api/running/dashboard').get_json()['zones_enabled'] is True
    app.config['ZONES_ENABLED'] = False
    assert client.get('/api/running/dashboard').get_json()['zones_enabled'] is False


def test_zones_api_anonymous_401(env):
    app, auth, store, alice, bob = env
    client = app.test_client()   # 未登录
    assert client.get('/api/running/zones/thresholds').status_code == 401
    assert client.get('/api/running/activities/1/zones').status_code == 401
    assert client.get('/api/running/zones/trend?kind=hr').status_code == 401