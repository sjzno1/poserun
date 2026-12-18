"""r40：CRC 不符 FIT 的显式容错重导（FIT_CRC_TOLERANT_IMPORT_ENABLED，默认关）。AGPL-3.0

锁定（A 节判据 → B 节通道，证据 round-40/evidence/fit-a-experiment.json）：
- A 判据回归：仅 CRC 不符件在 check_crc=False 下结构与正常件逐字段一致；
  截断件（尾切/头切/去 trailer）在 check_crc=False 下依旧抛 EOF/header 异常——
  即「截断伪装成完整 session」的通道不存在，降级空间仅限 CRC 不符且结构完好件。
- 默认（关态）：CRC 不符件的拒绝口径与基线逐字节相同（同一结构化原因、同一 job 计数、
  活动行键集与基线键集逐键相等）——旗标不影响任何既有路径。
- 开态：仅「结构完好＋唯一 session＋start_time 非空＋距离/时长自洽」的 CRC 件入库，
  行带系统常量可见标记（notes＝CRC_TOLERANT_NOTE），数值＝完好件解析原值（无填零/插值）；
  截断/多 session/非活动/不自洽件开旗后仍拒绝或跳过，原因结构化。
- 去重：容错入库后同字节重导 → duplicate（sha 去重不变）。
全部合成夹具（tests/conftest 与 test_garmin_zip_import 同一事实源），零真实数据、零网络。
"""
import importlib.util
import json
import os
import tempfile

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))

# 单一事实源：按路径加载既有合成夹具模块（tests/running 非包，不走包导入；同 browser 手法）
_spec = importlib.util.spec_from_file_location(
    'gz_fixtures', os.path.join(_HERE, 'test_garmin_zip_import.py'))
_gz = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_gz)
fit_activity_bytes = _gz.fit_activity_bytes
fit_monitor_bytes = _gz.fit_monitor_bytes
fit_multisession_bytes = _gz.fit_multisession_bytes
nested_garmin_zip = _gz.nested_garmin_zip
post_zip = _gz.post_zip
wait_job = _gz.wait_job

_spec_cf = importlib.util.spec_from_file_location(
    'cf_r40', os.path.join(_HERE, '..', 'conftest.py'))
_cf = importlib.util.module_from_spec(_spec_cf)
_spec_cf.loader.exec_module(_cf)
fit_with_laps_bytes = _cf.fit_with_laps_bytes

from running.preview import create_app  # noqa: E402
from running.fit_import import parse_fit  # noqa: E402
from running.garmin_zip_import import (  # noqa: E402
    CRC_TOLERANT_NOTE, _fit_precheck, _fit_tolerant_accept, _is_crc_only_failure, import_one)
from running.running_store import RunningStore  # noqa: E402

# c65ed7f BASE_SCHEMA 的 activities 对外键集（public_activity 投影）——本片零迁移零加列；
# 该键集漂移＝本片越界，故钉死为字面量（关态单测硬条件，mission B 节）。
BASELINE_ROW_KEYS = {'id', 'user_id', 'start_time', 'sport', 'distance_m', 'duration_s',
                     'avg_hr', 'elevation_gain_m', 'source', 'device', 'file_sha256',
                     'garmin_activity_id', 'imported_at', 'notes', 'deleted_at', 'revision',
                     'subtype'}


def flip_crc(raw):
    """仅翻转尾部 CRC 的一个字节——消息体逐字节完好，模拟「传输/落盘校验位坏」。"""
    return raw[:-1] + bytes([raw[-1] ^ 0x01])


def make_person(app):
    auth = app.extensions['poserun_auth']
    user, err = auth.register_user('r40_u%d' % (id(app) % 1000), 'Synthetic-only-test', 'r40 跑者')
    assert err is None
    return {'header': {'Authorization': 'Bear' + 'er ' + auth.create_token(user)}}


@pytest.fixture
def r40_store(tmp_path):
    return RunningStore(tmp_path / 'r40.db')


# ---------- A 节判据回归（实验脚本结论进测试，防未来回归） ----------

def test_a_criteria_crc_only_file_structurally_intact():
    good = fit_activity_bytes()
    bad = flip_crc(good)
    assert _fit_precheck(good) is None
    status, reason = _fit_precheck(bad)
    assert status == 'failed'
    assert reason.startswith('无法解析 FIT：FitCRCError: CRC Mismatch [computed:')
    assert _is_crc_only_failure(reason)
    # 容错读：结构完好（accept=None＝四关全过）
    assert _fit_tolerant_accept(bad) is None
    # 摘要除 file_sha256（坏件自有 sha，本就该不同）外逐字段与完好件相同：不填零、不插值
    tolerant_summary = parse_fit(bad, crc_tolerant=True)
    clean_summary = parse_fit(good)
    assert tolerant_summary.pop('file_sha256') != clean_summary.pop('file_sha256')
    assert tolerant_summary == clean_summary


def test_a_criteria_truncation_fails_closed_even_crc_tolerant():
    good = fit_activity_bytes()
    variants = {'cut_tail': good[:-12], 'cut_head': good[8:], 'no_trailer': good[:-2]}
    for name, raw in variants.items():
        status, reason = _fit_precheck(raw)
        assert status == 'failed', name
        # 结构损坏件的严格分类不是 CRC 不符 → 不进容错通道；即便强行调用容错预检，
        # check_crc=False 也读不出 session（EOF/header），依旧 failed——判据核心。
        assert not _is_crc_only_failure(reason), (name, reason)
        t_status, t_reason = _fit_tolerant_accept(raw)
        assert t_status == 'failed', name
        assert t_reason.startswith('无法解析 FIT：Fit'), (name, t_reason)


def test_a_criteria_non_activity_classified_not_rescued():
    status, _reason = _fit_precheck(fit_monitor_bytes())
    assert status == 'skipped'  # 非活动文件与坏件分道，容错通道无从谈起


# ---------- B 节：关态（默认）与基线逐字节同 ----------

def test_off_state_crc_file_rejected_baseline_reason(r40_store):
    bad = flip_crc(fit_activity_bytes())
    status, reason = import_one(1, 'run.fit', bad, r40_store, {})
    assert status == 'failed'
    assert reason.startswith('无法解析 FIT：FitCRCError: CRC Mismatch [computed:')
    with r40_store.conn() as conn:
        assert conn.execute('SELECT COUNT(*) FROM activities').fetchone()[0] == 0


def test_off_state_normal_import_row_keys_equal_baseline(r40_store):
    """关态返回键集与基线逐键相等（mission 硬条件单测）：不新增任何响应键。"""
    assert import_one(1, 'run.fit', fit_activity_bytes(), r40_store, {})[0] == 'imported'
    status, _reason = import_one(1, 'again.fit', fit_activity_bytes(), r40_store, {})
    assert status == 'duplicate'  # 同字节重导 sha 去重（上一行已入库）
    rows = r40_store.activities(1)
    assert len(rows) == 1
    assert set(rows[0].keys()) == BASELINE_ROW_KEYS
    assert rows[0]['notes'] is None  # 正常件绝不会被标记


def test_off_state_route_job_counts_identical_to_baseline():
    app = create_app(tempfile.mkdtemp())
    app.config['GARMIN_ZIP_IMPORT_ENABLED'] = True
    client = app.test_client()
    person = make_person(app)
    raw = nested_garmin_zip({'a.fit': flip_crc(fit_activity_bytes())})
    r = post_zip(client, person, raw)
    assert r.status_code == 202
    job = wait_job(client, person, r.get_json()['job_id'])
    assert job['failed'] == 1 and job['imported'] == 0
    assert job['failures'][0]['reason'].startswith('无法解析 FIT：FitCRCError: CRC Mismatch')
    rows = json.loads(client.get('/api/running/activities',
                                 headers=person['header']).get_data())['activities']
    assert rows == []  # 关态零入库——与基线行为一致


# ---------- B 节：开态容错通道（四关 + 可见标记） ----------

def test_tolerant_accept_marks_row_and_keeps_true_values(r40_store):
    good = fit_activity_bytes()
    bad = flip_crc(good)
    status, reason = import_one(1, 'run.fit', bad, r40_store, {'fit_crc_tolerant': True})
    assert status == 'imported' and reason is None
    rows = r40_store.activities(1)
    assert len(rows) == 1
    row = rows[0]
    assert row['notes'] == CRC_TOLERANT_NOTE
    # 数值＝完好件解析原值：无填零、无插值、无伪造
    expect = parse_fit(good)
    assert row['start_time'] == expect['start_time']
    assert row['distance_m'] == expect['distance_m']
    assert row['duration_s'] == expect['duration_s']
    assert row['avg_hr'] == expect['avg_hr']
    assert set(row.keys()) == BASELINE_ROW_KEYS  # 开态也不加列（notes 用既有列）


def test_tolerant_second_import_duplicate_not_double_row(r40_store):
    bad = flip_crc(fit_activity_bytes())
    flags = {'fit_crc_tolerant': True}
    assert import_one(1, 'run.fit', bad, r40_store, flags)[0] == 'imported'
    assert import_one(1, 'run2.fit', bad, r40_store, flags)[0] == 'duplicate'
    assert len(r40_store.activities(1)) == 1


def test_tolerant_still_rejects_truncated(r40_store):
    good = fit_activity_bytes()
    flags = {'fit_crc_tolerant': True}
    for name, raw in (('tail', good[:-12]), ('head', good[8:]), ('body', good[:-2])):
        status, reason = import_one(2, 'x.fit', raw, r40_store, flags)
        assert status == 'failed', name
        assert reason.startswith('无法解析 FIT：Fit'), (name, reason)
    assert r40_store.activities(2) == []


def test_tolerant_rejects_inconsistent_distance_duration(r40_store):
    """session 完好但距离=0/时长=1800s：自洽门拦下（实验 S5 的通道内复现）。"""
    inconsistent = fit_with_laps_bytes(
        [{'start_time': 1163808000, 'elapsed_s': 900, 'timer_s': 900,
          'distance_m': 2500.0, 'hr': 143}],
        session_distance_m=0.0, session_timer_s=1800.0)
    bad = flip_crc(inconsistent)
    status, reason = import_one(3, 'z.fit', bad, r40_store, {'fit_crc_tolerant': True})
    assert status == 'failed'
    assert reason == 'CRC 容错被拒：距离/时长缺失或不自洽'
    assert r40_store.activities(3) == []


def test_tolerant_rejects_multisession_skips_nonactivity(r40_store):
    multi = flip_crc(fit_multisession_bytes())
    status, reason = import_one(4, 'm.fit', multi, r40_store, {'fit_crc_tolerant': True})
    assert status == 'failed'
    assert reason == '多运动文件：P1 仅接受单 session 活动 FIT'
    monitor = flip_crc(fit_monitor_bytes())
    status, reason = import_one(4, 'mon.fit', monitor, r40_store, {'fit_crc_tolerant': True})
    assert status == 'skipped'
    assert reason == '非活动文件（无 session 记录）'
    assert r40_store.activities(4) == []


def test_tolerant_route_end_to_end_flag_on():
    app = create_app(tempfile.mkdtemp())
    app.config['GARMIN_ZIP_IMPORT_ENABLED'] = True
    app.config['FIT_CRC_TOLERANT_IMPORT_ENABLED'] = True
    client = app.test_client()
    person = make_person(app)
    raw = nested_garmin_zip({'bad.fit': flip_crc(fit_activity_bytes()),
                             'cut.fit': fit_activity_bytes()[:-12]})
    r = post_zip(client, person, raw)
    assert r.status_code == 202
    job = wait_job(client, person, r.get_json()['job_id'])
    assert job['imported'] == 1 and job['failed'] == 1
    assert job['failures'][0]['reason'].startswith('无法解析 FIT：Fit')
    rows = client.get('/api/running/activities', headers=person['header']).get_json()['activities']
    assert len(rows) == 1
    assert rows[0]['notes'] == CRC_TOLERANT_NOTE


def test_tolerant_laps_on_path_marks_too():
    """LAPS_IMPORT_ENABLED 开＋容错开：圈数据同样只取完好结构，不新增键也不伪造。"""
    app = create_app(tempfile.mkdtemp())
    app.config['LAPS_IMPORT_ENABLED'] = True
    store = app.extensions['running_store']
    bad = flip_crc(fit_activity_bytes())
    status, _reason = import_one(5, 'run.fit', bad, store, {'fit_crc_tolerant': True})
    assert status == 'imported'
    row = store.activities(5)[0]
    assert row['notes'] == CRC_TOLERANT_NOTE
    with store.conn() as conn:
        laps = conn.execute('SELECT COUNT(*) FROM laps WHERE activity_id=?',
                            (row['id'],)).fetchone()[0]
    assert laps == 0  # 夹具 session 无 lap 消息 → 诚实空，不造圈


def test_flag_reads_default_false_without_env(monkeypatch):
    monkeypatch.delenv('FIT_CRC_TOLERANT_IMPORT_ENABLED', raising=False)
    app = create_app(tempfile.mkdtemp())
    assert app.config['FIT_CRC_TOLERANT_IMPORT_ENABLED'] is False
    monkeypatch.setenv('FIT_CRC_TOLERANT_IMPORT_ENABLED', '0')
    app2 = create_app(tempfile.mkdtemp())
    assert app2.config['FIT_CRC_TOLERANT_IMPORT_ENABLED'] is False  # 仅严格 '1' 开
