"""r22 逐圈（laps）数据通路：FIT Lap 消息解析 → 写入链 → 读 API → 旗标默认关。AGPL-3.0

真实取证口径（round-22/fit-lap-forensics.json，两片真实设备文件）：
- real-fenix5-run-cadence.fit：1 圈（lap_trigger=session_end），distance 157.56 m、
  timer 56.887 s、avg_hr 90；session num_laps=1；
- real-running-sample-nocad.fit：5 圈（距离自动分段 1000×4 + 835.38），Lap timer 之和
  与 session total_timer_time 逐位相等（2625.14）→ 时长取 timer 而非 elapsed 的依据。
测试夹具 `synthetic_fit_laps`（tests/conftest.py）按同一字段号/base type/scale 合成，
仓库不落真实活动数据。
"""
import io

import pytest
from running.preview import create_app
from running import track_import as _ti
from running.fit_import import MAX_FIT_LAPS, _lap_num, parse_fit, parse_fit_with_laps

FLAGS = {'track': False, 'facets': False, 'zones': False}
TCX_KEYS = {'lap_index', 'start_time', 'distance_m', 'duration_s', 'avg_hr'}

# 6 圈：整圈、缺心率、缺距离、缺时长（只有 elapsed）、0 值圈（合法不是缺测）
SIX_LAPS = [
    {'start_time': 1163808000, 'elapsed_s': 300.0, 'timer_s': 290.5, 'distance_m': 1000.0, 'hr': 150},
    {'start_time': 1163808300, 'elapsed_s': 320.0, 'timer_s': 310.0, 'distance_m': 1000.0, 'hr': 155},
    {'start_time': 1163808610, 'timer_s': 300.0, 'distance_m': 1000.0},
    {'start_time': 1163808910, 'timer_s': 300.0, 'hr': 160},
    {'start_time': 1163809210, 'elapsed_s': 400.0, 'distance_m': 1000.0, 'hr': 161},
    {'start_time': 1163809610, 'timer_s': 199.5, 'distance_m': 0.0, 'hr': 0},
]


@pytest.fixture
def laps_app(tmp_path):
    auth_prefix = 'Bear' + 'er '
    app = create_app(tmp_path)
    app.config['LAPS_IMPORT_ENABLED'] = True
    app.config['MANUAL_ENTRY_ENABLED'] = True   # 软删端点旗标
    _ti.LAPS_IMPORT_ENABLED = True
    client = app.test_client()
    auth = app.extensions['poserun_auth']
    store = app.extensions['running_store']
    people = []
    for i in range(2):
        user, err = auth.register_user('laprunner_%s' % chr(97 + i), 'Synthetic-only-test', '圈速跑者')
        assert err is None
        people.append({'id': user['id'], 'header': {'Authorization': auth_prefix + auth.create_token(user)}})
    yield app, client, store, people
    _ti.LAPS_IMPORT_ENABLED = False


def upload(client, person, data, name='run.fit'):
    return client.post('/api/running/activities/import',
                       data={'file': (io.BytesIO(data), name)}, headers=person['header'])


def db_laps(store, uid, aid):
    """直读 laps 表（不经 API），证明写入真的落库而非只在响应里。"""
    with store.conn() as conn:
        rows = conn.execute('SELECT * FROM laps WHERE user_id=? AND activity_id=? ORDER BY lap_index',
                            (uid, aid)).fetchall()
    return [dict(r) for r in rows]


# ---------- 解析层 ----------

def test_fit_laps_keys_align_tcx(synthetic_fit_laps):
    """FIT 圈键集与 TCX `_tcx_lap` 严格对齐（写链/表列共用同一形状）。"""
    _summary, laps = parse_fit_with_laps(synthetic_fit_laps(SIX_LAPS))
    assert laps
    assert all(set(lap) == TCX_KEYS for lap in laps)


def test_fit_laps_order_and_count(synthetic_fit_laps):
    """圈序＝文件出现顺序（不按距离排序），lap_index 连续从 0；数量与 session num_laps 一致。"""
    _summary, laps = parse_fit_with_laps(synthetic_fit_laps(SIX_LAPS))
    assert [lap['lap_index'] for lap in laps] == list(range(6))
    from fitparse import FitFile
    import io as _io
    data = synthetic_fit_laps(SIX_LAPS)
    msgs = list(FitFile(_io.BytesIO(data), check_crc=True).get_messages())
    session = [m.get_values() for m in msgs if m.name == 'session'][0]
    assert session['num_laps'] == len(laps)


def test_fit_laps_values_and_missing_not_invented(synthetic_fit_laps):
    """值映射（scale 100/1000、date_time→ISO UTC）；缺测字段落 None，不落 0、不插算。"""
    _summary, laps = parse_fit_with_laps(synthetic_fit_laps(SIX_LAPS))
    assert laps[0]['distance_m'] == 1000.0
    assert laps[0]['duration_s'] == 290.5
    assert laps[0]['avg_hr'] == 150.0
    assert laps[0]['start_time'] == '2026-11-17T00:00:00+00:00'
    assert laps[2]['avg_hr'] is None        # 该圈无 avg_heart_rate
    assert laps[3]['distance_m'] is None    # 该圈无 total_distance
    assert laps[5]['distance_m'] == 0.0 and laps[5]['avg_hr'] == 0.0  # 真 0 不是缺测


def test_fit_lap_duration_prefers_timer_then_elapsed(synthetic_fit_laps):
    """时长优先 total_timer_time（不含暂停）；缺 timer 才退 total_elapsed_time。"""
    _summary, laps = parse_fit_with_laps(synthetic_fit_laps([
        {'start_time': 1163808000, 'elapsed_s': 999.0, 'timer_s': 300.0, 'distance_m': 1000.0},
        {'start_time': 1163808999, 'elapsed_s': 400.0, 'distance_m': 1000.0},
    ]))
    assert laps[0]['duration_s'] == 300.0   # timer 胜出，不被 elapsed 灌水
    assert laps[1]['duration_s'] == 400.0   # 无 timer → elapsed 兜底（设备记录值，非反推）


def test_fit_without_lap_messages_returns_empty(synthetic_fit_laps, synthetic_fit):
    """无 Lap 记录 → []（诚实空，绝不从轨迹点反造假圈）。"""
    assert parse_fit_with_laps(synthetic_fit_laps([]))[1] == []
    assert parse_fit_with_laps(synthetic_fit())[1] == []


def test_lap_num_rejects_bad_values():
    """非法/非有限值 → None（拒收，不写库成 0）。"""
    assert _lap_num(None) is None
    assert _lap_num('abc') is None
    assert _lap_num(float('nan')) is None
    assert _lap_num(float('inf')) is None


def test_fit_lap_overflow_rejected(synthetic_fit_laps):
    """圈数超上限 → 抛错拒绝（不静默截断丢数据）。"""
    many = [{'start_time': 1163808000 + i * 10, 'timer_s': 10.0, 'distance_m': 10.0}
            for i in range(MAX_FIT_LAPS + 2)]
    with pytest.raises(ValueError) as exc:
        parse_fit_with_laps(synthetic_fit_laps(many))
    # 超限＝整圈拒绝（fail-closed），且走既有安全文案（不回显上传字节）
    assert str(exc.value) == '无法解析 FIT：请检查格式、CRC 和单 session 活动摘要'
    # 同一文件在关态仍正常解析摘要（旗标关时连上限都不触碰）
    from running import track_import as ti
    assert ti.parse_upload('big.fit', synthetic_fit_laps(many))[1] == []
    assert ti.parse_upload('big.fit', synthetic_fit_laps(many))[0]['distance_m'] is not None


def test_parse_fit_summary_contract_unchanged(synthetic_fit_laps):
    """parse_fit 摘要契约一字未改（键集/值同基线），且不带圈。"""
    data = synthetic_fit_laps(SIX_LAPS)
    summary, laps = parse_fit_with_laps(data)
    assert parse_fit(data) == summary
    assert sorted(summary) == ['avg_hr', 'device', 'distance_m', 'duration_s', 'file_sha256',
                               'source', 'sport', 'start_time', 'subtype']


# ---------- 旗标 ----------

def test_flag_defaults_off(tmp_path, monkeypatch):
    """默认关：不注册/不置位时 parse_upload 对 FIT 恒返回 []（基线行为）。"""
    monkeypatch.delenv('LAPS_IMPORT_ENABLED', raising=False)
    _ti.LAPS_IMPORT_ENABLED = False
    from running import register_running
    from flask import Flask
    app = Flask(__name__)
    register_running(app, str(tmp_path))
    assert app.config['LAPS_IMPORT_ENABLED'] is False
    assert _ti.LAPS_IMPORT_ENABLED is False


def test_flag_env_syncs_to_module_var(tmp_path, monkeypatch):
    """env=1 → config 与模块级变量同步为真（register_running 接线）。"""
    monkeypatch.setenv('LAPS_IMPORT_ENABLED', '1')
    from running import register_running
    from flask import Flask
    app = Flask(__name__)
    try:
        register_running(app, str(tmp_path))
        assert app.config['LAPS_IMPORT_ENABLED'] is True
        assert _ti.LAPS_IMPORT_ENABLED is True
    finally:
        _ti.LAPS_IMPORT_ENABLED = False


def test_flag_off_parse_upload_returns_no_laps(synthetic_fit_laps):
    """关态：FIT 带圈文件也返回 []，且摘要与开态逐键相同（唯一差异是圈列表）。"""
    data = synthetic_fit_laps(SIX_LAPS)
    _ti.LAPS_IMPORT_ENABLED = False
    try:
        summary_off, laps_off = _ti.parse_upload('run.fit', data)
    finally:
        _ti.LAPS_IMPORT_ENABLED = True
    summary_on, laps_on = _ti.parse_upload('run.fit', data)
    assert laps_off == []
    assert len(laps_on) == 6
    assert summary_off == summary_on


# ---------- 写入链（HTTP 导入端点） ----------

def test_import_writes_laps_when_enabled(laps_app, synthetic_fit_laps):
    _app, client, store, people = laps_app
    r = upload(client, people[0], synthetic_fit_laps(SIX_LAPS))
    assert r.status_code == 201, r.json
    aid = r.json['activity']['id']
    assert [lap['lap_index'] for lap in r.json['laps']] == list(range(6))
    rows = db_laps(store, people[0]['id'], aid)
    assert len(rows) == 6
    assert rows[0]['distance_m'] == 1000.0 and rows[0]['duration_s'] == 290.5
    assert rows[2]['avg_hr'] is None


def test_import_off_writes_nothing(laps_app, synthetic_fit_laps):
    """关态导入同一文件 → laps 表零行（基线等价）。"""
    _app, client, store, people = laps_app
    _ti.LAPS_IMPORT_ENABLED = False
    r = upload(client, people[0], synthetic_fit_laps(SIX_LAPS))
    _ti.LAPS_IMPORT_ENABLED = True
    assert r.status_code == 201
    assert r.json['laps'] == []
    assert db_laps(store, people[0]['id'], r.json['activity']['id']) == []


def test_reimport_same_fit_is_idempotent(laps_app, synthetic_fit_laps):
    """重导同一文件：不新增活动、不重复圈（行数不变）。"""
    _app, client, store, people = laps_app
    p = people[0]
    r1 = upload(client, p, synthetic_fit_laps(SIX_LAPS))
    aid = r1.json['activity']['id']
    assert len(db_laps(store, p['id'], aid)) == 6
    r2 = upload(client, p, synthetic_fit_laps(SIX_LAPS))
    assert r2.status_code == 200 and r2.json['duplicate'] is True
    assert r2.json['activity']['id'] == aid
    assert len(db_laps(store, p['id'], aid)) == 6


# ---------- 两路导入贯通 ----------

def test_zip_import_path_writes_laps(laps_app, synthetic_fit_laps):
    from running.garmin_zip_import import import_one
    _app, _client, store, people = laps_app
    uid = people[0]['id']
    status, reason = import_one(uid, 'zip-run.fit', synthetic_fit_laps(SIX_LAPS), store, FLAGS)
    assert (status, reason) == ('imported', None)
    aid = store.activities(uid)[0]['id']
    assert len(db_laps(store, uid, aid)) == 6


def test_api_fit_path_writes_laps(laps_app, synthetic_fit_laps):
    from running.garmin_api_fit import import_api_fit
    _app, _client, store, people = laps_app
    uid = people[0]['id']
    status, reason = import_api_fit(uid, synthetic_fit_laps(SIX_LAPS), store, FLAGS, 77)
    assert (status, reason) == ('imported', None)
    aid = store.activities(uid)[0]['id']
    assert len(db_laps(store, uid, aid)) == 6


def test_enrich_fills_laps_only_when_absent(laps_app, synthetic_fit_laps):
    """补全语义（旧活动重新导入后可见）：关态先导入＝行无圈 → 开态重下 enrich 补圈；
    行内已有圈 → 再 enrich 既不重复也不覆盖。"""
    from running.garmin_api_fit import import_api_fit
    _app, _client, store, people = laps_app
    uid = people[0]['id']
    data = synthetic_fit_laps(SIX_LAPS)
    _ti.LAPS_IMPORT_ENABLED = False
    try:
        assert import_api_fit(uid, data, store, FLAGS, 77)[0] == 'imported'
    finally:
        _ti.LAPS_IMPORT_ENABLED = True
    aid = store.activities(uid)[0]['id']
    assert db_laps(store, uid, aid) == []          # 关态：一条圈都没有（基线等价）
    assert import_api_fit(uid, data, store, FLAGS, 77, enrich=True)[0] == 'enriched'
    assert len(db_laps(store, uid, aid)) == 6
    # 已有圈后再 enrich → 不重复插入、不覆盖
    with store.conn() as conn:
        conn.execute('UPDATE laps SET distance_m=1.0 WHERE user_id=? AND activity_id=? AND lap_index=0',
                     (uid, aid))
    assert import_api_fit(uid, data, store, FLAGS, 77, enrich=True)[0] == 'duplicate'
    rows = db_laps(store, uid, aid)
    assert len(rows) == 6 and rows[0]['distance_m'] == 1.0


# ---------- 读 API ----------

def test_detail_advertises_laps_only_when_enabled(laps_app, synthetic_fit_laps):
    """关态响应键集＝基线（无 laps_enabled）；开态 additive 多该键＋圈行。"""
    _app, client, _store, people = laps_app
    p = people[0]
    on = upload(client, p, synthetic_fit_laps(SIX_LAPS)).json['activity']['id']
    detail_on = client.get('/api/running/activities/%d' % on, headers=p['header']).json
    _ti.LAPS_IMPORT_ENABLED = False
    off = upload(client, p, synthetic_fit_laps(SIX_LAPS[:2], session_distance_m=2000.0,
                                              session_timer_s=600.0, start=1163900000,
                                              session_hr=130)).json['activity']['id']
    detail_off = client.get('/api/running/activities/%d' % off, headers=p['header']).json
    _ti.LAPS_IMPORT_ENABLED = True
    assert 'laps_enabled' not in detail_off
    assert sorted(detail_off) == ['activity', 'evidence_status', 'laps', 'score']
    assert detail_off['laps'] == []
    assert detail_on['laps_enabled'] is True
    assert len(detail_on['laps']) == 6


def test_laps_are_owner_scoped(laps_app, synthetic_fit_laps):
    """跨用户：B 拿不到 A 的圈（详情 404，store.activity_laps → None）。"""
    _app, client, store, people = laps_app
    aid = upload(client, people[0], synthetic_fit_laps(SIX_LAPS)).json['activity']['id']
    assert client.get('/api/running/activities/%d' % aid,
                      headers=people[1]['header']).status_code == 404
    assert store.activity_laps(people[1]['id'], aid) is None
    assert len(store.activity_laps(people[0]['id'], aid)) == 6


def test_soft_delete_hides_laps(laps_app, synthetic_fit_laps):
    """软删活动 → 详情 404 且 activity_laps None（表行不孤立暴露）。"""
    _app, client, store, people = laps_app
    p = people[0]
    aid = upload(client, p, synthetic_fit_laps(SIX_LAPS)).json['activity']['id']
    assert client.delete('/api/running/activities/%d' % aid, headers=p['header']).status_code == 200
    assert client.get('/api/running/activities/%d' % aid, headers=p['header']).status_code == 404
    assert store.activity_laps(p['id'], aid) is None
