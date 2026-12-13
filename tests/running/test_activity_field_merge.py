"""C.3 字段级并发合并·activities 垂直切片（把 r18 journal / r20 gear 同模式收尾到活动表）：
ACTIVITY_FIELD_MERGE_ENABLED 独立旗标、**复用既有 activities.revision 乐观锁**、既有
activity_revisions 版本链零改动、409 冲突体（含删除墓碑）、非法 base_revision 400、
关态逐字节零变化、三旗标互不牵连、机制 helper/前端引擎复用（非平行实现）。AGPL-3.0

守护的硬契约（工单 r21 验收项）：
- 关时旧行为零变化：PATCH/DELETE 的 base_revision 一律忽略（连非法值都不报错）、不写
  activities.field_stamps_json、响应键集与 d188b82 基线一致（revision 列基线本就对外可见）、
  dashboard 不新增 activity_field_merge_enabled 键、activity_revisions.prior_json 键集不变；
- 不带 base_revision 的旧客户端在开态也不报 409（无锁写路径保留）；
- 开态 409 = 服务器现值全字段 + 各字段时间戳 + 当前 revision + deleted_at 墓碑；拒绝写入时
  零部分写（行 revision 不动、activity_revisions 不多一条快照）；
- 字段级合并闭环：两端口改不同字段 → 后提交者 409 → 按载荷合并 → 自动重试 → 两改共存；
- 单位换算浮点噪声不得伪造时间戳（km↔m、分钟↔秒 往返）；
- 破坏性口径：删除冲突不自动合并、不自动重试，转人工；已删行编辑 → 墓碑 → 绝不复活；
- 内部列 field_stamps_json 永不出现在任何响应/导出里；
- owner 隔离（他人活动 404 不回吐内容）、匿名 401、设备来源只读 403 不被乐观锁破坏；
- 老行（旗标开前写入，时间戳 NULL）→ 冲突体按行级 imported_at 推导并诚实标 stamp_source='row'；
- v17→v18 迁移：additive 单列、迁移前自动备份、老数据逐字段不动、幂等。
"""
import json
import sqlite3

from running.preview import create_app
import running.running_store as _rs
from running.running_store import RunningStore

PASSWORD = 'Synthetic-only-merge'
ACTIVITY_ROW_KEYS = {'id', 'user_id', 'start_time', 'sport', 'distance_m', 'duration_s',
                     'avg_hr', 'elevation_gain_m', 'source', 'device', 'file_sha256',
                     'garmin_activity_id', 'imported_at', 'notes', 'deleted_at', 'revision',
                     'subtype'}
START = '2026-11-10T07:30:00+08:00'


def activity_app(tmp_path, monkeypatch, merge, journal_merge=False, gear_merge=False):
    """ACTIVITY 旗标显式置位（monkeypatch 负责还原）；journal/gear 旗标同时钉死，
    防跨旗标牵连误判。"""
    app = create_app(tmp_path)
    app.config['MANUAL_ENTRY_ENABLED'] = True
    app.config['EXPORT_ENABLED'] = True      # 本文件要验证内部列不外泄到导出
    app.config['GEAR_ENABLED'] = True        # journal 与 gear 同蓝图开关（跨旗标用例要打到 journal）
    monkeypatch.setattr(_rs, 'ACTIVITY_FIELD_MERGE_ENABLED', merge)
    monkeypatch.setattr(_rs, 'JOURNAL_FIELD_MERGE_ENABLED', journal_merge)
    monkeypatch.setattr(_rs, 'GEAR_FIELD_MERGE_ENABLED', gear_merge)
    return app, app.test_client()


def register(app, name='activity_merge_runner'):
    auth = app.extensions['poserun_auth']
    user, err = auth.register_user(name, PASSWORD, '合并跑者')
    assert err is None
    return {'Authorization': 'Bearer ' + auth.create_token(user)}, user['id']


def create_activity(client, headers, **over):
    payload = dict(start_time=START, distance_km=8.3, duration_min=41, avg_hr=152, notes='原始备注')
    payload.update(over)
    r = client.post('/api/running/activities', headers=headers, json=payload)
    assert r.status_code == 201, r.json
    return r.json['activity']['id']


def stamps(store, aid):
    with store.conn() as conn:
        row = conn.execute('SELECT field_stamps_json FROM activities WHERE id=?', (aid,)).fetchone()
    return json.loads(row['field_stamps_json']) if row['field_stamps_json'] else None


# ---- 旗标默认关与接线 ----

def test_flag_default_off_module_and_config(tmp_path, monkeypatch):
    monkeypatch.delenv('ACTIVITY_FIELD_MERGE_ENABLED', raising=False)
    monkeypatch.delenv('JOURNAL_FIELD_MERGE_ENABLED', raising=False)
    monkeypatch.delenv('GEAR_FIELD_MERGE_ENABLED', raising=False)
    app = create_app(tmp_path)
    assert _rs.ACTIVITY_FIELD_MERGE_ENABLED is False
    assert app.config['ACTIVITY_FIELD_MERGE_ENABLED'] is False


def test_flag_env_and_config_wiring(tmp_path, monkeypatch):
    monkeypatch.setenv('ACTIVITY_FIELD_MERGE_ENABLED', '1')
    app = create_app(tmp_path)
    assert _rs.ACTIVITY_FIELD_MERGE_ENABLED is True and app.config['ACTIVITY_FIELD_MERGE_ENABLED'] is True
    monkeypatch.setenv('ACTIVITY_FIELD_MERGE_ENABLED', '0')
    assert create_app(tmp_path).config['ACTIVITY_FIELD_MERGE_ENABLED'] is False
    # 显式 config 优先（setdefault 语义，与 journal/gear 同款接线手法）
    monkeypatch.setenv('ACTIVITY_FIELD_MERGE_ENABLED', '1')
    third = create_app(tmp_path)
    third.config['ACTIVITY_FIELD_MERGE_ENABLED'] = False
    assert third.config['ACTIVITY_FIELD_MERGE_ENABLED'] is False


def test_three_flags_independent(tmp_path, monkeypatch):
    """三表各自灰度：activity 开 ≠ journal/gear 开，反之亦然（journal/gear 关时其机制零触发）。"""
    app, client = activity_app(tmp_path, monkeypatch, merge=True)
    headers, _ = register(app)
    aid = create_activity(client, headers)
    # journal/gear 旗标关：即便活动旗标开，journal 的 base_revision 也仍被忽略
    client.post('/api/running/journal', headers=headers, json={'entry_date': '2026-11-10', 'body': '日志'})
    jid = client.get('/api/running/journal', headers=headers).json['journal'][0]['id']
    r = client.patch('/api/running/journal/%d' % jid, headers=headers,
                     json={'body': '改一笔', 'base_revision': '非法但被忽略'})
    assert r.status_code == 200, r.json
    # 活动端点则因自己旗标开而报 400（同一条请求里两套语义并存，互不牵连）
    assert client.patch('/api/running/activities/%d' % aid, headers=headers,
                        json={'notes': 'x', 'base_revision': '非法'}).status_code == 400
    # 反向：活动旗标关、journal 旗标开
    monkeypatch.setattr(_rs, 'ACTIVITY_FIELD_MERGE_ENABLED', False)
    monkeypatch.setattr(_rs, 'JOURNAL_FIELD_MERGE_ENABLED', True)
    assert client.patch('/api/running/activities/%d' % aid, headers=headers,
                        json={'notes': '关态', 'base_revision': '非法'}).status_code == 200
    assert client.patch('/api/running/journal/%d' % jid, headers=headers,
                        json={'body': '开', 'base_revision': '非法'}).status_code == 400


# ---- 关态：逐字节零变化 ----

def test_off_base_revision_ignored_zero_change(tmp_path, monkeypatch):
    app, client = activity_app(tmp_path, monkeypatch, merge=False)
    headers, _ = register(app)
    aid = create_activity(client, headers)
    store = app.extensions['running_store']
    url = '/api/running/activities/%d' % aid
    for value in (True, -1, 'x', 2.5, None):     # 非法值在关态也一律静默忽略
        r = client.patch(url, headers=headers, json={'notes': '关态备注', 'base_revision': value})
        assert r.status_code == 200, (value, r.json)
    # 陈旧基线同样不触发 409
    assert client.patch(url, headers=headers, json={'notes': '陈旧', 'base_revision': 999}).status_code == 200
    assert client.delete(url + '?base_revision=999', headers=headers).status_code == 200
    assert stamps(store, aid) is None             # 关态不写时间戳列
    assert not any('activity_field_merge' in k for k in
                   client.get('/api/running/dashboard?timezone=Asia%2FShanghai',
                              headers=headers).json)


def test_off_response_keyset_equals_baseline(tmp_path, monkeypatch):
    """关态读路径（列表/详情/新建回执/看板）键集＝基线键集，绝不出现 field_stamps_json。"""
    app, client = activity_app(tmp_path, monkeypatch, merge=False)
    headers, _ = register(app)
    aid = create_activity(client, headers)
    created = client.get('/api/running/activities/%d' % aid, headers=headers).json['activity']
    listed = client.get('/api/running/activities', headers=headers).json['activities'][0]
    assert set(created) == ACTIVITY_ROW_KEYS, set(created) ^ ACTIVITY_ROW_KEYS
    assert set(listed) == ACTIVITY_ROW_KEYS, set(listed) ^ ACTIVITY_ROW_KEYS
    assert 'field_stamps_json' not in created and 'revision' in created  # revision 基线本就可见


def test_off_prior_json_shape_unchanged(tmp_path, monkeypatch):
    """既有版本链零改动：开/关两态 activity_revisions 的列与 prior_json 键集完全一致。"""
    for merge in (False, True):
        app, client = activity_app(tmp_path, monkeypatch, merge=merge)
        headers, _ = register(app, 'chain_shape_%s' % merge)
        aid = create_activity(client, headers)
        body = {'notes': '改一版'}
        if merge:
            body['base_revision'] = 0
        client.patch('/api/running/activities/%d' % aid, headers=headers, json=body)
        revs = client.get('/api/running/activities/%d/revisions' % aid, headers=headers).json['revisions']
        assert len(revs) == 1
        assert sorted(revs[0]) == ['activity_id', 'changed_at', 'id', 'prior_json']
        assert sorted(json.loads(revs[0]['prior_json'])) == ['avg_hr', 'distance_m', 'duration_s',
                                                             'notes', 'revision', 'start_time']


# ---- 开态：新建写时间戳、读路径剥离 ----

def test_on_create_stamps_written_and_stripped_everywhere(tmp_path, monkeypatch):
    app, client = activity_app(tmp_path, monkeypatch, merge=True)
    headers, _ = register(app)
    aid = create_activity(client, headers)
    store = app.extensions['running_store']
    written = stamps(store, aid)
    assert sorted(written) == sorted(_rs.ACTIVITY_EDITABLE_FIELDS)
    assert len(set(written.values())) == 1        # 新建＝同一时刻（imported_at 同值）
    detail = client.get('/api/running/activities/%d' % aid, headers=headers).json['activity']
    listed = client.get('/api/running/activities', headers=headers).json['activities'][0]
    assert set(detail) == ACTIVITY_ROW_KEYS and 'field_stamps_json' not in listed
    # 导出（JSON/CSV 白名单）也不得外泄内部列
    exp = client.get('/api/running/export?year=2026&format=json', headers=headers)
    assert exp.status_code == 200
    text = exp.get_data(as_text=True)
    assert 'field_stamps_json' not in text
    csv = client.get('/api/running/export?year=2026&format=csv', headers=headers).get_data(as_text=True)
    assert 'field_stamps_json' not in csv


# ---- 开态：乐观锁与 409 ----

def test_on_matching_revision_ok_and_history_grows(tmp_path, monkeypatch):
    app, client = activity_app(tmp_path, monkeypatch, merge=True)
    headers, uid = register(app)
    aid = create_activity(client, headers)
    store = app.extensions['running_store']
    r = client.patch('/api/running/activities/%d' % aid, headers=headers,
                     json={'distance_km': 9.5, 'base_revision': 0})
    assert r.status_code == 200 and r.json['revision'] == 1
    assert r.json['activity']['distance_m'] == 9500
    assert len(store.revisions(uid, aid)) == 1     # 复用既有链，一版一快照
    r = client.patch('/api/running/activities/%d' % aid, headers=headers,
                     json={'notes': '再改', 'base_revision': 1})
    assert r.status_code == 200 and r.json['revision'] == 2
    assert len(store.revisions(uid, aid)) == 2


def test_on_stale_revision_409_payload_and_zero_write(tmp_path, monkeypatch):
    app, client = activity_app(tmp_path, monkeypatch, merge=True)
    headers, uid = register(app)
    aid = create_activity(client, headers)
    store = app.extensions['running_store']
    client.patch('/api/running/activities/%d' % aid, headers=headers,
                 json={'notes': '别处先改', 'base_revision': 0})       # rev→1
    before = stamps(store, aid)
    r = client.patch('/api/running/activities/%d' % aid, headers=headers,
                     json={'duration_min': 50, 'base_revision': 0})    # 陈旧基线
    assert r.status_code == 409, r.json
    assert sorted(r.json) == ['code', 'conflict', 'error']
    assert r.json['code'] == 'revision_conflict'
    conflict = r.json['conflict']
    assert sorted(conflict) == ['deleted_at', 'field_updated_at', 'fields', 'revision', 'stamp_source']
    assert conflict['revision'] == 1 and conflict['deleted_at'] is None
    assert conflict['stamp_source'] == 'field'
    assert sorted(conflict['fields']) == sorted(_rs.ACTIVITY_EDITABLE_FIELDS)
    assert conflict['fields']['notes'] == '别处先改'
    # 零部分写：行版本、值、时间戳、历史快照全部不动
    after = client.get('/api/running/activities/%d' % aid, headers=headers).json['activity']
    assert after['revision'] == 1 and after['duration_s'] == 2460
    assert stamps(store, aid) == before
    assert len(store.revisions(uid, aid)) == 1


def test_on_no_base_revision_still_writes(tmp_path, monkeypatch):
    """开态但旧客户端不带基线 → 无锁写路径保留（绝不误伤）。"""
    app, client = activity_app(tmp_path, monkeypatch, merge=True)
    headers, _ = register(app)
    aid = create_activity(client, headers)
    r = client.patch('/api/running/activities/%d' % aid, headers=headers, json={'notes': '无锁'})
    assert r.status_code == 200 and r.json['revision'] == 1
    # 无锁写仍维护时间戳列（下次带基线的冲突判定才有依据）
    assert stamps(app.extensions['running_store'], aid) is not None


def test_on_invalid_base_revision_400(tmp_path, monkeypatch):
    app, client = activity_app(tmp_path, monkeypatch, merge=True)
    headers, _ = register(app)
    aid = create_activity(client, headers)
    url = '/api/running/activities/%d' % aid
    for value in (True, -1, 'x', 2.5):
        r = client.patch(url, headers=headers, json={'notes': '非法基线', 'base_revision': value})
        assert r.status_code == 400, (value, r.json)
    r = client.delete(url + '?base_revision=x', headers=headers)
    assert r.status_code == 400, r.json
    r = client.delete(url, headers=headers, json={'base_revision': -3})
    assert r.status_code == 400, r.json
    # 400 之后行未被碰过
    assert client.get(url, headers=headers).json['activity']['revision'] == 0


# ---- 逐字段时间戳 ----

def test_on_only_changed_field_stamp_refreshes(tmp_path, monkeypatch):
    app, client = activity_app(tmp_path, monkeypatch, merge=True)
    headers, _ = register(app)
    aid = create_activity(client, headers)
    store = app.extensions['running_store']
    before = stamps(store, aid)
    r = client.patch('/api/running/activities/%d' % aid, headers=headers,
                     json={'notes': '只改备注', 'base_revision': 0})
    assert r.status_code == 200
    after = stamps(store, aid)
    assert after['notes'] > before['notes']
    for field in ('start_time', 'distance_m', 'duration_s', 'avg_hr'):
        assert after[field] == before[field], field


def test_on_unit_conversion_float_noise_is_not_a_change(tmp_path, monkeypatch):
    # （uid 显式取回：app 启动即建默认 admin，注册用户 id 从 2 起）
    """km↔m、分钟↔秒 往返换算的浮点噪声不算「改过」：值实质不变时时间戳必须原样保留，
    否则字段级合并会把本端没碰的字段误判为本端最新编辑。"""
    app, client = activity_app(tmp_path, monkeypatch, merge=True)
    headers, uid = register(app)
    aid = create_activity(client, headers, distance_km=0.007, duration_min=0.07)
    store = app.extensions['running_store']
    row = client.get('/api/running/activities/%d' % aid, headers=headers).json['activity']
    noisy = row['distance_m'] + 1e-9
    assert _rs._field_changed(noisy, row['distance_m']) is False
    assert _rs._field_changed(row['distance_m'] + 1, row['distance_m']) is True
    assert _rs._field_changed(None, row['distance_m']) is True
    # bool 不走数值容差（True/False 恒按 Python 等值判定），None 与跨类型同理
    assert _rs._field_changed(True, False) is True and _rs._field_changed('8300', 8300) is True
    before = stamps(store, aid)
    # 原值重发（同一换算路径）→ 时间戳不动
    r = client.patch('/api/running/activities/%d' % aid, headers=headers,
                     json={'distance_km': row['distance_m'] / 1000.0,
                           'duration_min': row['duration_s'] / 60.0, 'base_revision': 0})
    assert r.status_code == 200
    assert stamps(store, aid) == before
    assert len(store.revisions(uid, aid)) == 1      # 版本链照常记一笔（值确实走过一次更正）


# ---- 字段级合并闭环（两端口不同字段共存） ----

def test_on_two_editors_different_fields_merge_after_409(tmp_path, monkeypatch):
    """A 改备注 → B 改距离（基线陈旧）→ 409 → 按载荷字段级合并 → 重试 → 两改共存。
    这条是「409 载荷足以在客户端完成合并」的机器化证明（前端引擎用同一批字段名/时间戳）。"""
    app, client = activity_app(tmp_path, monkeypatch, merge=True)
    headers, _ = register(app)
    aid = create_activity(client, headers)
    url = '/api/running/activities/%d' % aid
    base = client.get(url, headers=headers).json['activity']
    client.patch(url, headers=headers, json={'notes': 'A的备注', 'base_revision': 0})   # A 先落库
    stale = client.patch(url, headers=headers, json={'distance_km': 12.0, 'base_revision': 0})
    assert stale.status_code == 409
    conflict = stale.json['conflict']
    local_edited = {'distance_m'}                       # B 只改了距离
    merged = {}
    for field, value in conflict['fields'].items():
        merged[field] = (12.0 * 1000 if field == 'distance_m' else value)
    body = {'distance_km': merged['distance_m'] / 1000.0, 'notes': merged['notes'],
            'start_time': conflict['fields']['start_time'],
            'duration_min': conflict['fields']['duration_s'] / 60.0,
            'avg_hr': conflict['fields']['avg_hr'], 'base_revision': conflict['revision']}
    retry = client.patch(url, headers=headers, json=body)
    assert retry.status_code == 200, retry.json
    row = retry.json['activity']
    assert row['notes'] == 'A的备注' and row['distance_m'] == 12000
    assert row['revision'] == 2 and row['start_time'] == base['start_time']
    assert client.get(url, headers=headers).json['activity']['duration_s'] == 2460


# ---- 删除与墓碑 ----

def test_on_delete_stale_409_then_fresh(tmp_path, monkeypatch):
    app, client = activity_app(tmp_path, monkeypatch, merge=True)
    headers, _ = register(app)
    aid = create_activity(client, headers)
    url = '/api/running/activities/%d' % aid
    client.patch(url, headers=headers, json={'notes': '先改一版', 'base_revision': 0})   # rev→1
    stale = client.delete(url + '?base_revision=0', headers=headers)
    assert stale.status_code == 409, stale.json
    conflict = stale.json['conflict']
    assert conflict['revision'] == 1 and conflict['deleted_at'] is None
    assert client.get(url, headers=headers).status_code == 200          # 未删除
    fresh = client.delete(url + '?base_revision=1', headers=headers)
    assert fresh.status_code == 200 and fresh.json == {'deleted': True}
    assert client.get(url, headers=headers).status_code == 404


def test_on_delete_bumps_revision_and_stale_edit_hits_tombstone(tmp_path, monkeypatch):
    """删后再来的陈旧更正 → 409 墓碑分支，绝不复活（删除保持删除）。"""
    app, client = activity_app(tmp_path, monkeypatch, merge=True)
    headers, _ = register(app)
    aid = create_activity(client, headers)
    url = '/api/running/activities/%d' % aid
    client.delete(url + '?base_revision=0', headers=headers)
    r = client.patch(url, headers=headers, json={'notes': '想改但已删', 'base_revision': 0})
    assert r.status_code == 409, r.json
    assert r.json['conflict']['deleted_at'] is not None
    with app.extensions['running_store'].conn() as conn:
        row = conn.execute('SELECT deleted_at, revision FROM activities WHERE id=?', (aid,)).fetchone()
    assert row['deleted_at'] is not None and row['revision'] == 1       # 未复活、版本已推进
    assert client.delete(url, headers=headers, json={'base_revision': 1}).status_code == 400  # 重复删


# ---- 老行 fallback ----

def test_on_migrated_null_stamp_rows_report_row_source(tmp_path, monkeypatch):
    """旗标开前写入的老行（时间戳 NULL）：冲突体按行级 imported_at 推导并诚实标 'row'
    ——activities 行没有 updated_at/created_at，退到第三级 imported_at（与 journal/gear 同口径）。"""
    app, client = activity_app(tmp_path, monkeypatch, merge=False)
    headers, uid = register(app)
    aid = create_activity(client, headers)
    assert client.patch('/api/running/activities/%d' % aid, headers=headers,
                        json={'notes': '关态改一笔'}).status_code == 200
    store = app.extensions['running_store']
    with store.conn() as conn:
        row = conn.execute('SELECT * FROM activities WHERE id=?', (aid,)).fetchone()
    assert row['field_stamps_json'] is None
    monkeypatch.setattr(_rs, 'ACTIVITY_FIELD_MERGE_ENABLED', True)
    payload = store._conflict_payload(row, _rs.ACTIVITY_EDITABLE_FIELDS)
    assert payload['stamp_source'] == 'row'
    assert set(payload['field_updated_at'].values()) == {row['imported_at']}
    assert payload['revision'] == row['revision']


# ---- 隔离与只读不被破坏 ----

def test_on_owner_isolation_device_readonly_and_anon(tmp_path, monkeypatch):
    app, client = activity_app(tmp_path, monkeypatch, merge=True)
    headers_a, uid_a = register(app, 'activity_owner')
    headers_b, _ = register(app, 'activity_intruder')
    aid = create_activity(client, headers_a)
    url = '/api/running/activities/%d' % aid
    # 他人活动：陈旧基线也不泄露存在性/内容 → 404（无 conflict 载荷）
    r = client.patch(url, headers=headers_b, json={'notes': '越权', 'base_revision': 0})
    assert r.status_code == 404 and 'conflict' not in r.json
    assert client.delete(url + '?base_revision=0', headers=headers_b).status_code == 404
    # 匿名 → 401（鉴权在乐观锁之前）
    assert client.patch(url, json={'notes': '匿名', 'base_revision': 0}).status_code == 401
    assert client.delete(url + '?base_revision=0').status_code == 401
    # 设备来源只读：403 仍在 409 之前（来源不可更正，与版本无关）
    store = app.extensions['running_store']
    device_row, created = store.add(uid_a, {'start_time': '2026-11-09T06:00:00+08:00', 'sport': 'running',
                                        'distance_m': 10000, 'duration_s': 3600, 'source': 'fit',
                                        'file_sha256': 'merge-device'})
    assert created and device_row['source'] == 'fit'
    r = client.patch('/api/running/activities/%d' % device_row['id'], headers=headers_a,
                     json={'notes': '想改设备记录', 'base_revision': 0})
    assert r.status_code == 403, r.json
    # 但设备记录仍可被本人软删（开态带基线）
    assert client.delete('/api/running/activities/%d?base_revision=0' % device_row['id'],
                         headers=headers_a).status_code == 200


def test_on_to_off_keyset_reverts_and_column_survives(tmp_path, monkeypatch):
    """开→关切换：响应键集回基线形态（本来就没变过），时间戳列留存无害、不 DROP，
    关态写路径不再维护它。"""
    app, client = activity_app(tmp_path, monkeypatch, merge=True)
    headers, _ = register(app)
    aid = create_activity(client, headers)
    store = app.extensions['running_store']
    on_stamps = stamps(store, aid)
    assert on_stamps is not None
    monkeypatch.setattr(_rs, 'ACTIVITY_FIELD_MERGE_ENABLED', False)
    r = client.patch('/api/running/activities/%d' % aid, headers=headers,
                     json={'notes': '关态改', 'base_revision': '非法也忽略'})
    assert r.status_code == 200
    assert stamps(store, aid) == on_stamps          # 关态不再更新时间戳列
    assert set(client.get('/api/running/activities/%d' % aid, headers=headers).json['activity']) == ACTIVITY_ROW_KEYS


# ---- helper 复用（非平行实现） ----

def test_helper_reuse_not_parallel_implementation(tmp_path, monkeypatch):
    """红线自查的机器化断言：activities 走的是 journal/gear 同一批 helper，
    且 store 里不存在第二份合并实现/第二张版本表/第二套 revision 列。"""
    app, client = activity_app(tmp_path, monkeypatch, merge=True)
    headers, _ = register(app)
    aid = create_activity(client, headers)
    client.patch('/api/running/activities/%d' % aid, headers=headers,
                 json={'notes': '一版', 'base_revision': 0})
    store = app.extensions['running_store']
    with store.conn() as conn:
        row = conn.execute('SELECT * FROM activities WHERE id=?', (aid,)).fetchone()
        conflict = store._conflict_payload(row, _rs.ACTIVITY_EDITABLE_FIELDS)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert sorted(conflict['fields']) == sorted(_rs.ACTIVITY_EDITABLE_FIELDS)
    assert conflict['stamp_source'] == 'field'
    import inspect
    src = inspect.getsource(store.__class__)
    assert src.count('def _row_stamps') == 1 and src.count('def _conflict_payload') == 1
    assert src.count('def _activity_stamps') == 0            # 没有为活动另写一套
    # 乐观锁列/版本表都只有既有那一份
    assert {r[1] for r in [row]} and row['revision'] == 1
    assert 'activity_revisions' in tables
    # 没有为活动另建第二套版本链/锁表：含 'revision' 的活动侧表只有既有那一张
    assert [t for t in tables if 'revision' in t and 'activit' in t] == ['activity_revisions']
    assert 'activities' in tables
    # 路由侧协议同样单一实现源：两个蓝图模块引用的都是 merge_protocol 里的那一个函数对象
    import running.gear_routes as gr
    import running.routes as rt
    import running.merge_protocol as mp
    assert rt.parse_base_revision is mp.parse_base_revision
    assert rt.conflict_response is mp.conflict_response
    assert gr.parse_base_revision is mp.parse_base_revision and gr.conflict_response is mp.conflict_response
    assert inspect.getsource(rt).count('revision_conflict') == 0   # routes.py 里没有第二份 409 组装


# ---- 迁移 v17→v18 ----

def _make_v17_db(path):
    """构造「v17 老库」：activities 有 revision/deleted_at/subtype 但没有 field_stamps_json，
    journal/gear 的 v16/v17 列都在，含真实数据行与一条版本历史。"""
    old_schema = _rs.BASE_SCHEMA.replace(
        '      subtype TEXT,\n      field_stamps_json TEXT,\n', '      subtype TEXT,\n')
    assert 'field_stamps_json' in old_schema          # journal/gear 列仍在（不是整表剥离）
    assert old_schema.count('field_stamps_json') == 2
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    conn = sqlite3.connect(str(path))
    conn.executescript(old_schema)
    conn.execute('PRAGMA user_version=17')
    conn.execute("INSERT INTO activities (user_id,start_time,sport,distance_m,duration_s,avg_hr,"
                 "source,imported_at,notes,revision) VALUES (1,?, 'running',8300,2460,152,'manual',"
                 "'2026-11-10T00:00:00+00:00','老库备注',2)", (START,))
    conn.execute("INSERT INTO activity_revisions (activity_id,user_id,changed_at,prior_json) VALUES "
                 "(1,1,'2026-11-11T06:00:00+00:00','{\"notes\": \"更早备注\", \"revision\": 1}')")
    conn.commit()
    conn.close()


def test_migration_v17_to_v18_additive_backup_and_idempotent(tmp_path):
    old = tmp_path / 'v17' / 'running.db'
    _make_v17_db(old)
    assert _rs.SCHEMA_VERSION == 19
    store = RunningStore(old)
    with store.conn() as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == _rs.SCHEMA_VERSION
        cols = {r[1] for r in conn.execute('PRAGMA table_info(activities)')}
        assert {'revision', 'deleted_at', 'subtype', 'field_stamps_json'} <= cols
        row = conn.execute('SELECT * FROM activities').fetchone()
        # 老数据逐字段不动；revision 原值保留（2 仍 2）；新列不就地回填（NULL → 读侧退 imported_at）
        assert row['notes'] == '老库备注' and row['revision'] == 2 and row['distance_m'] == 8300
        assert row['field_stamps_json'] is None
        assert conn.execute('SELECT COUNT(*) FROM activity_revisions').fetchone()[0] == 1
        assert [r[0] for r in conn.execute('PRAGMA integrity_check')] == ['ok']
        assert list(conn.execute('PRAGMA foreign_key_check')) == []
    # 迁移前自动备份，且备份本身仍是 v17 结构
    backup = old.with_name(old.name + '.bak-v17')
    assert backup.exists()
    bconn = sqlite3.connect(str(backup))
    assert bconn.execute('PRAGMA user_version').fetchone()[0] == 17
    assert 'field_stamps_json' not in {r[1] for r in bconn.execute('PRAGMA table_info(activities)')}
    assert bconn.execute('SELECT COUNT(*) FROM activities').fetchone()[0] == 1
    bconn.close()
    # 幂等：重开不增行、不重复备份
    RunningStore(old)
    with store.conn() as conn:
        assert conn.execute('SELECT COUNT(*) FROM activities').fetchone()[0] == 1
        assert conn.execute('SELECT COUNT(*) FROM activity_revisions').fetchone()[0] == 1
    assert sorted(p.name for p in old.parent.glob('*.bak-*')) == [old.name + '.bak-v17']
    # 升级后老行读写正常（关态）
    assert [a['id'] for a in store.activities(1)] == [row['id']]


def test_migration_v17_row_then_on_flag_uses_imported_at(tmp_path, monkeypatch):
    """迁移后的老行在开态下：新建行写时间戳，老行仍 NULL；老行首次带基线冲突时
    冲突体标 'row'（imported_at 兜底）——灰度期间历史数据不断链。"""
    old = tmp_path / 'v17b' / 'running.db'
    _make_v17_db(old)
    store = RunningStore(old)
    monkeypatch.setattr(_rs, 'ACTIVITY_FIELD_MERGE_ENABLED', True)
    with store.conn() as conn:
        row = conn.execute('SELECT * FROM activities WHERE id=1').fetchone()
    payload = store._conflict_payload(row, _rs.ACTIVITY_EDITABLE_FIELDS)
    assert payload['stamp_source'] == 'row' and payload['revision'] == 2
    assert set(payload['field_updated_at'].values()) == {'2026-11-10T00:00:00+00:00'}
