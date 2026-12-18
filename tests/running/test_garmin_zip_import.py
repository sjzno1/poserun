"""P3 缺口批切片⑩ 佳明数据导出 ZIP 全量导入（含 GPS）：旗标门控＋后台 job 契约（TDD 红）。AGPL-3.0

锁定：
- schema v11 additive：garmin_import_jobs 表（owner 隔离、计数、error 脱敏），只增不删；
- 嵌套 ZIP 内存遍历：外层→DI_CONNECT/DI-Connect-Uploaded-Files/UploadedFiles_*_Part*.zip→内层 .fit，
  多 Part 合并、文件夹变体兼容、按扩展名取 .fit（不硬编码单一路径）；
- 全量持久化：摘要＋laps（FIT 契约为空）＋GPS 轨迹（save_track）＋指标序列（save_metrics）；
- 去重：重复 ZIP 二次导入全 duplicate，轨迹不重写；
- 诚实归类：非活动小 FIT（无 session）→ skipped；多 session → failed（parse_fit 规则）；
  坏文件 → failed＋脱敏原因（不回显原始字节），好文件仍入库；
- ZIP 安全：zip-slip（../、绝对路径）拒绝；zip 炸弹（超条目/超未压缩总量/超单 FIT/超嵌套深度）拒绝；
  加密 ZIP 报错；超 GARMIN_ZIP_MAX_BYTES 拒绝；内存零拷贝（导入后无解压落盘文件）；
- 后台 job：POST 202+job_id→running→done 计数正确；owner 隔离（他人 job 404）；
  异常写 error 不崩溃；同 uid 进行中任务重复提交 409；旗标关 POST/GET 404；匿名 401。

全部合成夹具（无真实用户数据、零真实佳明调用、零网络）。
"""
import io
import struct
import time
import zipfile

import pytest
from fitparse.records import Crc

from running.preview import create_app
from running.garmin_zip_import import (
    DEFAULT_GARMIN_ZIP_MAX_BYTES, GarminZipError, scan_garmin_zip,
)
from running.running_store import SCHEMA_VERSION

# 写入管线会脱敏字面认证前缀，用拼接构造（同既有测试口径）
AUTH_PREFIX = 'Bear' + 'er '


# ---------- 合成 FIT 夹具（与 test_track_map 同口径：record GPS＋session 摘要） ----------

def fit_activity_bytes(n=30, ts0=1163808000):
    """单 session 活动 FIT：n 个 GPS record（semicircles）＋session 摘要（5km/1800s/hr145）。"""
    rfields = [(253, 4, 0x86), (0, 4, 0x85), (1, 4, 0x85), (2, 2, 0x84)]
    rdef = bytes([0x40, 0, 0]) + struct.pack('<H', 20) + bytes([len(rfields)]) + b''.join(bytes(f) for f in rfields)
    rdata = b''
    for i in range(n):
        lat_semi = int((31.23 + i * 0.0004) * (2 ** 31 / 180))
        lon_semi = int((121.47 + i * 0.0005) * (2 ** 31 / 180))
        alt_raw = int((10 + i + 500) * 5)
        rdata += bytes([0]) + struct.pack('<IiiH', ts0 + i * 60, lat_semi, lon_semi, alt_raw)
    sfields = [(2, 4, 0x86), (5, 1, 0), (9, 4, 0x86), (8, 4, 0x86), (16, 1, 2)]
    sdef = bytes([0x41, 0, 0]) + struct.pack('<H', 18) + bytes([len(sfields)]) + b''.join(bytes(f) for f in sfields)
    sdata = bytes([1]) + struct.pack('<IBIIB', ts0 + n * 60, 1, 500000, 1800000, 145)
    body_data = rdef + rdata + sdef + sdata
    header = struct.pack('<BBHI4s', 12, 0x10, 100, len(body_data), b'.FIT')
    body = header + body_data
    return body + struct.pack('<H', Crc.calculate(body))


def fit_monitor_bytes():
    """非活动小 FIT（监测/设置类）：仅 file_id 消息、无 session → 应归类 skipped。"""
    ffields = [(0, 4, 0x86), (1, 1, 0), (2, 2, 0), (4, 4, 0x86), (6, 4, 0x86)]
    fdef = bytes([0x40, 0, 0]) + struct.pack('<H', 0) + bytes([len(ffields)]) + b''.join(bytes(f) for f in ffields)
    fdata = bytes([0]) + struct.pack('<IBHII', 4, 1, 12345, 1163808000, 1163808000)
    body_data = fdef + fdata
    header = struct.pack('<BBHI4s', 12, 0x10, 100, len(body_data), b'.FIT')
    body = header + body_data
    return body + struct.pack('<H', Crc.calculate(body))


def fit_multisession_bytes(ts0=1163808000):
    """多 session（多运动）FIT：parse_fit 规则拒绝 → 应归类 failed（诚实，不臆造）。"""
    sfields = [(2, 4, 0x86), (5, 1, 0), (9, 4, 0x86), (8, 4, 0x86), (16, 1, 2)]
    sdef = bytes([0x41, 0, 0]) + struct.pack('<H', 18) + bytes([len(sfields)]) + b''.join(bytes(f) for f in sfields)
    sdata = bytes([1]) + struct.pack('<IBIIB', ts0, 1, 500000, 1800000, 145)
    sdata2 = bytes([1]) + struct.pack('<IBIIB', ts0 + 7200, 2, 200000, 600000, 130)
    body_data = sdef + sdata + sdef + sdata2
    header = struct.pack('<BBHI4s', 12, 0x10, 100, len(body_data), b'.FIT')
    body = header + body_data
    return body + struct.pack('<H', Crc.calculate(body))


def fit_corrupt_bytes():
    """结构损坏的 FIT（非 FIT 字节）→ 应归类 failed＋脱敏原因。"""
    return b'GARBAGE-NOT-A-FIT-XYZWVUTSRQ' * 20


def zip_bytes(entries):
    """entries: {name: bytes} → 内存 ZIP（不落盘）。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def nested_garmin_zip(fits, folder='DI-Connect-Uploaded-Files', parts=1, prefix='UploadedFiles_0-_'):
    """真实佳明导出结构：外层 → folder/UploadedFiles_*_PartN.zip → 内层 .fit。
    fits: {name: bytes} 均放入 Part1（parts>1 时均分到多 Part）；外层附真实样本同款干扰项。"""
    names = list(fits)
    part_files = {}
    for i in range(parts):
        chunk = names[i::parts]
        part_files['%sPart%d.zip' % (prefix, i + 1)] = zip_bytes(
            {'%s_%s' % ('10001', n): fits[n] for n in chunk})
    outer = {
        'DI_CONNECT/%s/' % folder: b'',                      # 目录条目（应跳过）
        'DI-Connect-Fitness/10001_summarizedActivities.json': b'{"activities":[]}',
        '__MACOSX/DI_CONNECT/._UploadedFiles': b'\x00\x01\x02',
        'DI_CONNECT/.@__thumb/10001_1.fit': b'thumb',
        'DI_CONNECT/readme.txt': b'not a fit',
    }
    outer.update({'DI_CONNECT/%s/%s' % (folder, k): v for k, v in part_files.items()})
    return zip_bytes(outer)


# ---------- 应用夹具 ----------

@pytest.fixture
def gz_app(tmp_path):
    app = create_app(tmp_path)
    app.config['GARMIN_ZIP_IMPORT_ENABLED'] = True
    app.config['TRACK_MAP_ENABLED'] = True
    app.config['FACET_CHARTS_ENABLED'] = True
    app.config['ZONES_ENABLED'] = True
    client = app.test_client()
    auth = app.extensions['poserun_auth']
    store = app.extensions['running_store']
    people = []
    for i in range(2):
        user, err = auth.register_user('gz_%s' % chr(97 + i), 'Synthetic-only-test', '佳明ZIP跑者')
        assert err is None
        people.append({'id': user['id'], 'header': {'Authorization': AUTH_PREFIX + auth.create_token(user)}})
    return app, client, store, people


def post_zip(client, person, raw, name='garmin-export.zip'):
    return client.post('/api/running/activities/import-garmin-zip',
                       data={'file': (io.BytesIO(raw), name)},
                       content_type='multipart/form-data', headers=person['header'])


def get_job(client, person, job_id):
    return client.get('/api/running/activities/import-garmin-zip/' + job_id, headers=person['header'])


def wait_job(client, person, job_id, timeout=60):
    deadline = time.time() + timeout
    job = None
    while time.time() < deadline:
        r = get_job(client, person, job_id)
        assert r.status_code == 200, r.get_data(as_text=True)
        job = r.get_json()['job']
        if job['status'] in ('done', 'failed'):
            return job
        time.sleep(0.05)
    raise AssertionError('job 未在 %ds 内结束: %r' % (timeout, job))


# ---------- schema v11 ----------

def test_schema_v11_jobs_table(tmp_path):
    from running.running_store import RunningStore
    assert SCHEMA_VERSION == 20
    store = RunningStore(tmp_path / 'r.db')
    with store.conn() as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION
        cols = {r[1] for r in conn.execute('PRAGMA table_info(garmin_import_jobs)')}
        assert {'id', 'user_id', 'status', 'total', 'processed', 'imported',
                'duplicate', 'skipped', 'failed', 'created_at', 'finished_at',
                'error', 'failures_json'} <= cols
        # 旧表全部留存（只增不删）
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {'activities', 'laps', 'activity_tracks', 'activity_metrics', 'training_plan'} <= tables


def test_schema_v11_rollback_safe(tmp_path):
    """回滚到旧代码：仅重置 user_version，garmin_import_jobs 表留存无害。"""
    from running.running_store import RunningStore
    store = RunningStore(tmp_path / 'r.db')
    job_id = store.create_garmin_job(1)
    with store.conn() as conn:
        conn.execute('PRAGMA user_version=10')
    store2 = RunningStore(tmp_path / 'r.db')
    assert store2.get_garmin_job(1, job_id) is not None
    with store2.conn() as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION


# ---------- 嵌套 ZIP 遍历（纯 scan，无 app） ----------

def test_scan_nested_traversal_and_decoys():
    fits = {'a.fit': fit_activity_bytes(ts0=1163808000),
            'b.fit': fit_activity_bytes(ts0=1163880000),
            'c.fit': fit_activity_bytes(ts0=1163952000)}
    raw = nested_garmin_zip(fits)
    fits_out, skipped = scan_garmin_zip(raw)
    assert sorted(n for n, _ in fits_out) == [
        'DI_CONNECT/DI-Connect-Uploaded-Files/UploadedFiles_0-_Part1.zip/10001_a.fit',
        'DI_CONNECT/DI-Connect-Uploaded-Files/UploadedFiles_0-_Part1.zip/10001_b.fit',
        'DI_CONNECT/DI-Connect-Uploaded-Files/UploadedFiles_0-_Part1.zip/10001_c.fit']
    assert skipped == []
    # 字节忠实（内存读出，与原文件一致）
    by_name = dict(fits_out)
    assert by_name['DI_CONNECT/DI-Connect-Uploaded-Files/UploadedFiles_0-_Part1.zip/10001_a.fit'] == fits['a.fit']


def test_scan_multi_part_merge():
    fits = {'p%d.fit' % i: fit_activity_bytes(ts0=1163808000 + i * 3600) for i in range(5)}
    raw = nested_garmin_zip(fits, parts=2)
    fits_out, _ = scan_garmin_zip(raw)
    assert len(fits_out) == 5
    parts = {n.split('Part')[1][:1] for n, _ in fits_out}
    assert parts == {'1', '2'}, '多 Part 须全部合并'


def test_scan_folder_variant_and_arbitrary_path():
    """按扩展名取 .fit＋递归任意嵌套 zip：文件夹变体（DI-Connect-Fitness-Uploaded-Files）与非标准路径均可。"""
    fits = {'v.fit': fit_activity_bytes(ts0=1163808000)}
    raw = nested_garmin_zip(fits, folder='DI-Connect-Fitness-Uploaded-Files')
    fits_out, _ = scan_garmin_zip(raw)
    assert len(fits_out) == 1
    # 非标准位置（不在 Uploaded-Files 文件夹）的嵌套 zip 同样遍历
    raw2 = zip_bytes({'weird/deep/inner.zip': zip_bytes({'x/y/w.fit': fit_activity_bytes(ts0=1163808000)})})
    fits2, _ = scan_garmin_zip(raw2)
    assert [n for n, _ in fits2] == ['weird/deep/inner.zip/x/y/w.fit']


def test_scan_read_fit_false_structural_only():
    """预检模式：只验结构不读 FIT 字节（返回 None 占位）。"""
    raw = nested_garmin_zip({'a.fit': fit_activity_bytes()})
    fits_out, _ = scan_garmin_zip(raw, read_fit=False)
    assert len(fits_out) == 1 and fits_out[0][1] is None


# ---------- ZIP 安全 ----------

def test_scan_rejects_zip_slip():
    raw = zip_bytes({'../evil.fit': fit_activity_bytes()})
    with pytest.raises(GarminZipError):
        scan_garmin_zip(raw)
    raw2 = zip_bytes({'/etc/passwd.fit': fit_activity_bytes()})
    with pytest.raises(GarminZipError):
        scan_garmin_zip(raw2)
    raw3 = zip_bytes({'DI_CONNECT/../../x.fit': fit_activity_bytes()})
    with pytest.raises(GarminZipError):
        scan_garmin_zip(raw)
    with pytest.raises(GarminZipError):
        scan_garmin_zip(raw3)


def test_scan_rejects_encrypted_zip():
    # stdlib zipfile 写入端不实现加密（setpassword 仅读者侧生效），
    # 故手工置位加密标志位（0x0001）：local header offset 6、central directory offset 8
    # ——与 7-Zip/WinZip 真实加密 ZIP 的通用目的位标志位一致，检测口径即该标志位。
    raw = bytearray(zip_bytes({'a.fit': b'x' * 100}))
    assert raw[0:4] == b'PK\x03\x04'
    raw[6] |= 0x01
    idx = raw.rfind(b'PK\x01\x02')
    assert idx != -1
    raw[idx + 8] |= 0x01
    with pytest.raises(GarminZipError):
        scan_garmin_zip(bytes(raw))


def test_scan_rejects_too_many_entries():
    raw = zip_bytes({'e%d.txt' % i: b'0' * 10 for i in range(30)})
    with pytest.raises(GarminZipError):
        scan_garmin_zip(raw, max_entries=20)


def test_scan_rejects_uncompressed_bomb():
    raw = zip_bytes({'e%d.txt' % i: b'0' * 1000 for i in range(30)})
    with pytest.raises(GarminZipError):
        scan_garmin_zip(raw, max_uncompressed=20000)


def test_scan_rejects_single_fit_too_big():
    big = b'\x00' * (10 * 1024 * 1024 + 1)   # 零字节可压缩，zip 目录记录未压缩 10MB+1
    raw = zip_bytes({'big.fit': big})
    with pytest.raises(GarminZipError):
        scan_garmin_zip(raw)


def test_scan_rejects_nesting_too_deep():
    inner = zip_bytes({'deep/deep/deep.fit': fit_activity_bytes()})
    mid = zip_bytes({'inner.zip': inner})
    outer = zip_bytes({'mid.zip': mid})
    top = zip_bytes({'outer.zip': outer})     # 外层(1)→outer(2)→mid(3)→inner(4) 超 3 层
    with pytest.raises(GarminZipError):
        scan_garmin_zip(top)
    # 恰好 3 层 → 通过
    ok = zip_bytes({'outer.zip': zip_bytes({'mid.zip': zip_bytes({'deep.fit': fit_activity_bytes()})})})
    fits_out, _ = scan_garmin_zip(ok)
    assert len(fits_out) == 1


def test_scan_rejects_over_max_bytes():
    raw = nested_garmin_zip({'a.fit': fit_activity_bytes()})
    with pytest.raises(GarminZipError):
        scan_garmin_zip(raw, max_bytes=len(raw) - 1)
    assert DEFAULT_GARMIN_ZIP_MAX_BYTES >= 200 * 1024 * 1024  # 默认须容纳真实样本（外层 35MB/内层 87MB）


def test_scan_rejects_not_a_zip():
    with pytest.raises(GarminZipError):
        scan_garmin_zip(b'this is not a zip at all')


# ---------- 全量持久化＋去重＋归类（API 级） ----------

def test_import_full_persistence(gz_app):
    app, client, store, people = gz_app
    fits = {'run1.fit': fit_activity_bytes(ts0=1163808000),
            'run2.fit': fit_activity_bytes(ts0=1164672000)}
    r = post_zip(client, people[0], nested_garmin_zip(fits))
    assert r.status_code == 202, r.get_json()
    job = wait_job(client, people[0], r.get_json()['job_id'])
    assert job['status'] == 'done', job
    assert job['total'] == 2 and job['processed'] == 2
    assert job['imported'] == 2 and job['duplicate'] == 0 and job['skipped'] == 0 and job['failed'] == 0
    assert job['error'] is None and job['failures'] == []
    acts = store.activities(people[0]['id'])
    assert len(acts) == 2
    for a in acts:
        assert a['source'] == 'fit' and a['file_sha256']
        assert a['distance_m'] == 5000.0 and a['duration_s'] == 1800.0
        # 全量入库：GPS 轨迹＋指标序列均落库（旗标开）
        track = store.activity_track(people[0]['id'], a['id'])
        assert track is not None and track['point_count'] >= 2, 'GPS 轨迹须落库'
        metrics = store.activity_metrics(people[0]['id'], a['id'])
        assert metrics is not None and metrics['sample_count'] >= 2, '指标序列须落库'
        # laps：FIT 摘要管线契约为空（与单文件导入同口径，诚实不臆造）
        assert store.activity_laps(people[0]['id'], a['id']) == []


def test_import_duplicate_second_zip_all_duplicate(gz_app):
    app, client, store, people = gz_app
    fits = {'run1.fit': fit_activity_bytes(ts0=1163808000),
            'run2.fit': fit_activity_bytes(ts0=1164672000)}
    raw = nested_garmin_zip(fits)
    r1 = post_zip(client, people[0], raw)
    job1 = wait_job(client, people[0], r1.get_json()['job_id'])
    assert job1['imported'] == 2
    acts = store.activities(people[0]['id'])
    track_created = {a['id']: store.activity_track(people[0]['id'], a['id'])['created_at'] for a in acts}
    r2 = post_zip(client, people[0], raw)
    job2 = wait_job(client, people[0], r2.get_json()['job_id'])
    assert job2['status'] == 'done'
    assert job2['imported'] == 0 and job2['duplicate'] == 2
    assert len(store.activities(people[0]['id'])) == 2
    for a in store.activities(people[0]['id']):
        assert store.activity_track(people[0]['id'], a['id'])['created_at'] == track_created[a['id']], '重复导入不得重写轨迹'


def test_import_mixed_files_classification(gz_app):
    app, client, store, people = gz_app
    fits = {'good.fit': fit_activity_bytes(ts0=1163808000),
            'monitor.fit': fit_monitor_bytes(),
            'broken.fit': fit_corrupt_bytes()}
    r = post_zip(client, people[0], nested_garmin_zip(fits))
    job = wait_job(client, people[0], r.get_json()['job_id'])
    assert job['status'] == 'done', job
    assert job['imported'] == 1 and job['skipped'] == 1 and job['failed'] == 1, job
    # 失败明细：只报名字＋脱敏原因，不回显原始字节
    assert len(job['failures']) == 1
    f = job['failures'][0]
    assert f['name'].endswith('broken.fit')
    assert 'GARBAGE' not in f['reason'] and 'GARBAGE' not in (job['error'] or '')
    # 好文件仍入库
    acts = store.activities(people[0]['id'])
    assert len(acts) == 1


def test_import_multisession_fit_failed_honest(gz_app):
    app, client, store, people = gz_app
    r = post_zip(client, people[0], nested_garmin_zip({'multi.fit': fit_multisession_bytes()}))
    job = wait_job(client, people[0], r.get_json()['job_id'])
    assert job['failed'] == 1 and job['imported'] == 0, job
    assert job['failures'][0]['name'].endswith('multi.fit')
    assert store.activities(people[0]['id']) == []


# ---------- 后台 job：进度/owner 隔离/异常/并发/旗标 ----------

def test_api_flag_off_404_and_zero_change(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    auth = app.extensions['poserun_auth']
    user, err = auth.register_user('gz_off', 'Synthetic-only-test', '旗标关')
    assert err is None
    header = {'Authorization': AUTH_PREFIX + auth.create_token(user)}
    fits = {'a.fit': fit_activity_bytes()}
    raw = nested_garmin_zip(fits)
    assert post_zip(client, {'header': header}, raw).status_code == 404
    assert get_job(client, {'header': header}, 'whatever').status_code == 404
    # 旗标关：既有导入管线行为不变（单文件 FIT 仍可导入）
    r = client.post('/api/running/activities/import',
                    data={'file': (io.BytesIO(fit_activity_bytes()), 's.fit')},
                    content_type='multipart/form-data', headers=header)
    assert r.status_code == 201
    d = client.get('/api/running/activities', headers=header).get_json()
    assert d['garmin_zip_import_enabled'] is False


def test_api_job_owner_isolation(gz_app):
    app, client, store, people = gz_app
    raw = nested_garmin_zip({'a.fit': fit_activity_bytes()})
    from unittest.mock import patch
    from running import webhook
    with patch.object(webhook, 'deliver', wraps=webhook.deliver) as deliver:
        r = post_zip(client, people[0], raw)
        job_id = r.get_json()['job_id']
        wait_job(client, people[0], job_id)
    deliver.assert_called_once()
    assert deliver.call_args.args[0] is app
    # 他人读 A 的 job → 404（owner 隔离，不泄露存在性）
    assert get_job(client, people[1], job_id).status_code == 404
    # ?owner= 伪造无效：路由不读客户端 owner
    r2 = client.get('/api/running/activities/import-garmin-zip/%s?owner=%d&user_id=%d'
                    % (job_id, people[0]['id'], people[0]['id']), headers=people[1]['header'])
    assert r2.status_code == 404
    assert get_job(client, people[0], job_id).status_code == 200


def test_api_concurrent_job_rejected(gz_app, monkeypatch):
    app, client, store, people = gz_app
    import running.garmin_zip_import as gzi
    real_import_one = gzi.import_one
    calls = {'n': 0}

    def slow_import_one(*a, **kw):
        calls['n'] += 1
        if calls['n'] == 1:
            time.sleep(0.6)
        return real_import_one(*a, **kw)

    monkeypatch.setattr(gzi, 'import_one', slow_import_one)
    raw = nested_garmin_zip({'a.fit': fit_activity_bytes()})
    r1 = post_zip(client, people[0], raw)
    assert r1.status_code == 202
    # 同 uid 进行中任务重复提交 → 409（明确策略：拒绝，不排队）
    r2 = post_zip(client, people[0], raw)
    assert r2.status_code == 409
    # 其他 uid 不受影响
    r3 = post_zip(client, people[1], raw)
    assert r3.status_code == 202
    wait_job(client, people[0], r1.get_json()['job_id'])
    wait_job(client, people[1], r3.get_json()['job_id'])


def test_api_background_error_writes_error_no_crash(gz_app, monkeypatch):
    app, client, store, people = gz_app
    import running.garmin_zip_import as gzi

    def boom(*a, **kw):
        raise RuntimeError('boom-secret-internal')

    # 预检（真 scan）通过 → 202；后台线程处理时 import_one 抛异常 → job failed＋脱敏 error
    monkeypatch.setattr(gzi, 'import_one', boom)
    raw = nested_garmin_zip({'a.fit': fit_activity_bytes()})
    r = post_zip(client, people[0], raw)
    assert r.status_code == 202
    job = wait_job(client, people[0], r.get_json()['job_id'])
    assert job['status'] == 'failed'
    assert job['error']
    assert 'boom' not in job['error'] and 'secret' not in job['error'], '错误须脱敏'
    # 进程未崩溃：后续请求正常
    assert client.get('/api/running/activities', headers=people[0]['header']).status_code == 200


def test_api_anonymous_401(gz_app):
    app, client, store, people = gz_app
    raw = nested_garmin_zip({'a.fit': fit_activity_bytes()})
    r = client.post('/api/running/activities/import-garmin-zip',
                    data={'file': (io.BytesIO(raw), 'g.zip')}, content_type='multipart/form-data')
    assert r.status_code == 401
    assert client.get('/api/running/activities/import-garmin-zip/x').status_code == 401


def test_api_rejects_non_zip_and_empty_fit_zip(gz_app):
    app, client, store, people = gz_app
    r = client.post('/api/running/activities/import-garmin-zip',
                    data={'file': (io.BytesIO(b'hello'), 'not-a-zip.txt')},
                    content_type='multipart/form-data', headers=people[0]['header'])
    assert r.status_code == 400
    # 合法 ZIP 但无 .fit → 400（诚实提示）
    raw = zip_bytes({'DI_CONNECT/notes.txt': b'no fits here'})
    r2 = post_zip(client, people[0], raw)
    assert r2.status_code == 400
    # 超 GARMIN_ZIP_MAX_BYTES → 400
    app.config['GARMIN_ZIP_MAX_BYTES'] = 1024
    r3 = post_zip(client, people[0], raw)
    assert r3.status_code == 400
    assert 'zip' in r3.get_json()['error'].lower() or 'ZIP' in r3.get_json()['error']


# ---------- 内存零拷贝：导入后无解压落盘文件 ----------

def test_import_writes_no_files_to_disk(gz_app):
    app, client, store, people = gz_app
    fits = {'r1.fit': fit_activity_bytes(ts0=1163808000),
            'r2.fit': fit_activity_bytes(ts0=1164672000)}
    db_dir = store.path.parent
    before = {p.name for p in db_dir.iterdir()}
    r = post_zip(client, people[0], nested_garmin_zip(fits))
    job = wait_job(client, people[0], r.get_json()['job_id'])
    assert job['imported'] == 2
    # 导入前后对比：只允许既有 db 的 sqlite WAL/SHM 伴随文件，绝不出现解压落盘物
    after = {p.name for p in db_dir.iterdir()}
    new = after - before
    assert all(n.endswith(('-wal', '-shm')) for n in new), \
        '导入后数据目录出现非预期文件（疑似解压落盘）: %s' % new
    # 全数据树无 .fit/.zip 散落
    stray = [p.name for p in db_dir.rglob('*') if p.suffix.lower() in ('.fit', '.zip')]
    assert stray == [], stray


def test_real_zip_fit_subtype_roundtrip(gz_app, synthetic_fit):
    app, client, store, people = gz_app
    archive = nested_garmin_zip({'run1.fit': synthetic_fit(3)})
    r = post_zip(client, people[0], archive)
    assert r.status_code == 202
    job = wait_job(client, people[0], r.get_json()['job_id'])
    assert job['status'] == 'done', job
    assert [row['subtype'] for row in store.activities(people[0]['id'])] == ['trail']
    assert store.activities(people[1]['id']) == []
