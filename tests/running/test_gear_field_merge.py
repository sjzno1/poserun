"""C.2 字段级并发合并·gear 垂直切片（把 r18 journal 同模式扩展到装备表）：
GEAR_FIELD_MERGE_ENABLED 独立旗标、乐观锁、409 冲突体（含退役墓碑）、非法 base_revision 400、
关态逐字节零变化、journal/gear 两旗标互不牵连、机制 helper 复用（非平行实现）。AGPL-3.0

守护的硬契约（工单 r20 验收项）：
- 关时旧行为零变化：PATCH/retire 的 base_revision 一律忽略（连非法值都不报错）、不写
  gear.field_stamps_json、响应键集与 f777f40 基线一致（gear 对象不出现 revision 键）、
  dashboard 不新增 gear_field_merge_enabled 键；
- 不带 base_revision 的旧客户端在开态也不报 409（无锁写路径保留）；
- 409 = 服务器现值全字段（含 retired_on 呈现）+ 各字段时间戳 + 当前 revision + deleted_at 墓碑；
  拒绝写入时零部分写（行 revision 不动）；
- 破坏性口径：退役冲突不自动合并、不自动重试，转人工；已退役行编辑 → 墓碑 → 绝不复活；
- 内部列 field_stamps_json 永不出现在任何响应里；
- owner 隔离（他人条目 404 不回吐内容）与匿名 401 不被乐观锁破坏；
- 老行（旗标开前写入，时间戳 NULL）→ 冲突体按行级 created_at 推导并诚实标 stamp_source='row'。
"""
from running.preview import create_app
import running.running_store as _rs

PASSWORD = 'Synthetic-only-merge'
GEAR_EDIT_KEYS = ('name', 'brand_model', 'started_on', 'notes', 'max_distance_km')
# f777f40 基线关态 gear 对象键集（列 10 + 派生 5；绝不含 revision/field_stamps_json）
GEAR_ROW_KEYS_OFF = {'id', 'user_id', 'name', 'brand_model', 'started_on', 'retired_on',
                     'notes', 'max_distance_km', 'created_at', 'deleted_at',
                     'activity_count', 'missing_distance_count', 'total_distance_km',
                     'threshold_reached', 'evidence'}


def gear_app(tmp_path, monkeypatch, merge, journal_merge=False):
    """GEAR 旗标显式置位（monkeypatch 负责还原）；journal 旗标同时钉死，防跨旗标牵连误判。"""
    app = create_app(tmp_path)
    app.config['GEAR_ENABLED'] = True
    app.config['MANUAL_ENTRY_ENABLED'] = True
    monkeypatch.setattr(_rs, 'GEAR_FIELD_MERGE_ENABLED', merge)
    monkeypatch.setattr(_rs, 'JOURNAL_FIELD_MERGE_ENABLED', journal_merge)
    return app, app.test_client()


def register(app, name='gear_merge_runner'):
    auth = app.extensions['poserun_auth']
    user, err = auth.register_user(name, PASSWORD, '合并跑者')
    assert err is None
    return {'Authorization': 'Bearer ' + auth.create_token(user)}, user['id']


def create_gear(client, headers, **over):
    payload = dict(name='日常训练鞋', brand_model='牌A', started_on='2026-01-01',
                   notes='原始备注', max_distance_km=600)
    payload.update(over)
    r = client.post('/api/running/gear', headers=headers, json=payload)
    assert r.status_code == 201, r.json
    return r.json['gear']['id']


# ---- 旗标默认关与接线 ----

def test_flag_default_off_module_and_config(tmp_path, monkeypatch):
    monkeypatch.delenv('GEAR_FIELD_MERGE_ENABLED', raising=False)
    monkeypatch.delenv('JOURNAL_FIELD_MERGE_ENABLED', raising=False)
    app = create_app(tmp_path)
    assert _rs.GEAR_FIELD_MERGE_ENABLED is False
    assert app.config['GEAR_FIELD_MERGE_ENABLED'] is False


def test_flag_env_and_config_wiring(tmp_path, monkeypatch):
    monkeypatch.setenv('GEAR_FIELD_MERGE_ENABLED', '1')
    app = create_app(tmp_path)
    assert _rs.GEAR_FIELD_MERGE_ENABLED is True and app.config['GEAR_FIELD_MERGE_ENABLED'] is True
    monkeypatch.setenv('GEAR_FIELD_MERGE_ENABLED', '0')
    assert create_app(tmp_path).config['GEAR_FIELD_MERGE_ENABLED'] is False
    # 显式 config 优先（setdefault 语义，与 journal 同款接线手法）
    monkeypatch.setenv('GEAR_FIELD_MERGE_ENABLED', '1')
    third = create_app(tmp_path)
    third.config['GEAR_FIELD_MERGE_ENABLED'] = False
    assert third.config['GEAR_FIELD_MERGE_ENABLED'] is False


def test_flags_independent_gear_and_journal(tmp_path, monkeypatch):
    """gear 开 ≠ journal 开；journal 开 ≠ gear 开——两表各自灰度，互不牵连。"""
    app, client = gear_app(tmp_path, monkeypatch, merge=True, journal_merge=False)
    headers, _ = register(app)
    jid = client.post('/api/running/journal', headers=headers,
                      json=dict(entry_date='2026-11-18', body='日志正文')).json['journal']['id']
    # journal 关：陈旧 base_revision 被忽略（200，旧行为），尽管 gear 旗标开
    r = client.patch('/api/running/journal/%d' % jid, headers=headers,
                     json=dict(body='改一版', base_revision=999))
    assert r.status_code == 200, r.json
    dash = client.get('/api/running/dashboard?timezone=UTC', headers=headers).get_json()
    assert dash.get('gear_field_merge_enabled') is True
    assert 'journal_field_merge_enabled' not in dash


def test_journal_flag_on_does_not_advertise_or_lock_gear(tmp_path, monkeypatch):
    """反向：journal 开、gear 关 → gear 端点旧行为原样（连非法 base_revision 都不报错）。"""
    app, client = gear_app(tmp_path, monkeypatch, merge=False, journal_merge=True)
    headers, _ = register(app)
    gid = create_gear(client, headers)
    r = client.patch('/api/running/gear/%d' % gid, headers=headers,
                     json=dict(name='还是旧行为', base_revision='bogus'))
    assert r.status_code == 200, r.json
    assert sorted(r.json['gear']) == sorted(GEAR_ROW_KEYS_OFF)
    dash = client.get('/api/running/dashboard?timezone=UTC', headers=headers).get_json()
    assert dash.get('journal_field_merge_enabled') is True
    assert 'gear_field_merge_enabled' not in dash


# ---- 关态零变化（proof 测试）----

def test_off_base_revision_ignored_zero_change(tmp_path, monkeypatch):
    app, client = gear_app(tmp_path, monkeypatch, merge=False)
    headers, uid = register(app)
    gid = create_gear(client, headers)
    url = '/api/running/gear/%d' % gid
    # 荒谬/非法 base_revision：关态一律按旧行为忽略（不 409、不 400）
    for value in (999, 'bogus', None, -3, True):
        r = client.patch(url, headers=headers, json=dict(name='关态改名-%s' % value, base_revision=value))
        assert r.status_code == 200, (value, r.json)
        assert sorted(r.json) == ['gear'], r.json
        assert sorted(r.json['gear']) == sorted(GEAR_ROW_KEYS_OFF), r.json['gear'].keys()
        assert 'revision' not in r.json['gear'] and 'field_stamps_json' not in r.json['gear']
    # 退役同样忽略 base_revision（body 与不带两种携带方式结果一致）
    assert client.post(url + '/retire', headers=headers, json={'base_revision': 999}).status_code == 200
    # 基线语义：详情含已退役（供审计）仍 200；活跃列表不再出现
    assert client.get(url, headers=headers).status_code == 200
    assert client.get(url, headers=headers).json['gear']['retired_on'] is not None
    assert [g['id'] for g in client.get('/api/running/gear', headers=headers).json['gear']] == []
    dash = client.get('/api/running/dashboard?timezone=UTC', headers=headers).get_json()
    assert 'gear_field_merge_enabled' not in dash
    # 关态绝不写新列（additive 列保持 NULL/默认值）
    with app.extensions['running_store'].conn() as conn:
        row = conn.execute('SELECT revision, field_stamps_json FROM gear WHERE id=?', (gid,)).fetchone()
    assert row['field_stamps_json'] is None and row['revision'] == 0
    assert uid > 0


def test_off_list_and_detail_keys_equal_baseline_shape(tmp_path, monkeypatch):
    app, client = gear_app(tmp_path, monkeypatch, merge=False)
    headers, _ = register(app)
    create_gear(client, headers, name='甲鞋')
    create_gear(client, headers, name='乙鞋')
    listed = client.get('/api/running/gear', headers=headers).json['gear']
    assert len(listed) == 2
    for g in listed:
        assert sorted(g) == sorted(GEAR_ROW_KEYS_OFF), g.keys()
    detail = client.get('/api/running/gear/%d' % listed[0]['id'], headers=headers).json['gear']
    assert sorted(detail) == sorted(GEAR_ROW_KEYS_OFF | {'activities'})
    assert 'revision' not in detail and 'field_stamps_json' not in detail


# ---- 开态：写入侧与响应侧 ----

def test_on_add_writes_stamps_revision_exposed_no_internal_key(tmp_path, monkeypatch):
    app, client = gear_app(tmp_path, monkeypatch, merge=True)
    headers, _ = register(app)
    gid = create_gear(client, headers)
    url = '/api/running/gear/%d' % gid
    got = client.get(url, headers=headers).json['gear']
    assert got['revision'] == 0 and 'field_stamps_json' not in got
    with app.extensions['running_store'].conn() as conn:
        raw = conn.execute('SELECT field_stamps_json FROM gear WHERE id=?', (gid,)).fetchone()[0]
    import json as _json
    stamps = _json.loads(raw)
    assert sorted(stamps) == sorted(GEAR_EDIT_KEYS)
    assert len({stamps[k] for k in GEAR_EDIT_KEYS}) == 1  # 新建：各字段同一 created_at


def test_on_update_fresh_bumps_and_field_stamps_selective(tmp_path, monkeypatch):
    import json as _json
    app, client = gear_app(tmp_path, monkeypatch, merge=True)
    headers, _ = register(app)
    gid = create_gear(client, headers)
    url = '/api/running/gear/%d' % gid
    r = client.patch(url, headers=headers, json=dict(name='新名字', base_revision=0))
    assert r.status_code == 200, r.json
    assert r.json['gear']['revision'] == 1
    with app.extensions['running_store'].conn() as conn:
        created, stamps_raw = conn.execute('SELECT created_at, field_stamps_json FROM gear WHERE id=?',
                                           (gid,)).fetchone()
    stamps = _json.loads(stamps_raw)
    assert stamps['name'] > created            # 改过的字段：时间戳刷新
    assert stamps['notes'] == created          # 未改字段：保留原时间戳（合并判定依据）


def test_on_update_stale_revision_409_no_partial_write(tmp_path, monkeypatch):
    app, client = gear_app(tmp_path, monkeypatch, merge=True)
    headers, _ = register(app)
    gid = create_gear(client, headers)
    url = '/api/running/gear/%d' % gid
    assert client.patch(url, headers=headers, json=dict(name='甲端改名', base_revision=0)).status_code == 200
    stale = client.patch(url, headers=headers, json=dict(notes='乙端备注', base_revision=0))
    assert stale.status_code == 409, stale.json
    body = stale.json
    assert sorted(body) == ['code', 'conflict', 'error']
    assert body['code'] == 'revision_conflict'
    conflict = body['conflict']
    assert sorted(conflict) == ['deleted_at', 'field_updated_at', 'fields', 'revision', 'stamp_source']
    assert conflict['revision'] == 1 and conflict['deleted_at'] is None
    assert sorted(conflict['fields']) == sorted(list(GEAR_EDIT_KEYS) + ['retired_on'])
    assert sorted(conflict['field_updated_at']) == sorted(GEAR_EDIT_KEYS)
    assert conflict['stamp_source'] == 'field'
    # 拒绝写入零副作用：行仍是甲端的值与 revision
    row = client.get(url, headers=headers).json['gear']
    assert row['name'] == '甲端改名' and row['notes'] == '原始备注' and row['revision'] == 1


def test_on_lock_free_write_without_base_revision(tmp_path, monkeypatch):
    """不带 base_revision（旧客户端/旧脚本）开态也不报错——无锁写路径保留，仅照常 bump。"""
    app, client = gear_app(tmp_path, monkeypatch, merge=True)
    headers, _ = register(app)
    gid = create_gear(client, headers)
    r = client.patch('/api/running/gear/%d' % gid, headers=headers, json={'name': '无锁改名'})
    assert r.status_code == 200 and r.json['gear']['revision'] == 1


def test_on_invalid_base_revision_400(tmp_path, monkeypatch):
    app, client = gear_app(tmp_path, monkeypatch, merge=True)
    headers, _ = register(app)
    gid = create_gear(client, headers)
    url = '/api/running/gear/%d' % gid
    for value in (True, -1, 'x', 2.5):
        r = client.patch(url, headers=headers, json=dict(name='非法基线', base_revision=value))
        assert r.status_code == 400, (value, r.json)
    r = client.post(url + '/retire', headers=headers, json={'base_revision': 'x'})
    assert r.status_code == 400, r.json


def test_on_retire_stale_409_keeps_active_conflict_not_auto_retried(tmp_path, monkeypatch):
    """破坏性口径：退役冲突 → 409、不自动合并、不自动重试，行仍活动、墓碑字段如实呈现。"""
    app, client = gear_app(tmp_path, monkeypatch, merge=True)
    headers, _ = register(app)
    gid = create_gear(client, headers)
    url = '/api/running/gear/%d' % gid
    client.patch(url, headers=headers, json=dict(name='先改一版', base_revision=0))  # rev→1
    stale = client.post(url + '/retire', headers=headers, json={'base_revision': 0})
    assert stale.status_code == 409, stale.json
    conflict = stale.json['conflict']
    assert conflict['revision'] == 1 and conflict['deleted_at'] is None
    assert conflict['fields']['retired_on'] is None and conflict['fields']['name'] == '先改一版'
    assert client.get(url, headers=headers).status_code == 200  # 未退役


def test_on_retire_fresh_then_duplicate(tmp_path, monkeypatch):
    app, client = gear_app(tmp_path, monkeypatch, merge=True)
    headers, _ = register(app)
    gid = create_gear(client, headers)
    url = '/api/running/gear/%d' % gid
    r = client.post(url + '/retire', headers=headers, json={'base_revision': 0, 'retired_on': '2026-11-01'})
    assert r.status_code == 200 and r.json == {'retired': True}
    # 详情仍可见（审计），但 revision 已 bump 且墓碑字段暴露
    detail = client.get(url, headers=headers).json['gear']
    assert detail['retired_on'] == '2026-11-01' and detail['revision'] == 1
    assert [g['id'] for g in client.get('/api/running/gear', headers=headers).json['gear']] == []
    # 重复退役：已墓碑 → 400 已退役（开态语义与关态一致）
    assert client.post(url + '/retire', headers=headers, json={'base_revision': 1}).status_code == 400


def test_on_edit_after_retire_tombstone_never_resurrected(tmp_path, monkeypatch):
    """别处已退役 → 本端陈旧基线编辑保存命中 409，载荷 deleted_at 有值（前端据此「退役保持退役」）。"""
    app, client = gear_app(tmp_path, monkeypatch, merge=True)
    headers, uid = register(app)
    gid = create_gear(client, headers)
    store = app.extensions['running_store']
    assert store.retire_gear(uid, gid) is True   # 模拟别处设备退役（revision bump 到 1）
    r = client.patch('/api/running/gear/%d' % gid, headers=headers,
                     json=dict(name='想改但已退役', base_revision=0))
    assert r.status_code == 409, r.json
    conflict = r.json['conflict']
    assert conflict['deleted_at'] is not None and conflict['fields']['retired_on'] is not None
    with store.conn() as conn:
        live = conn.execute('SELECT deleted_at FROM gear WHERE id=?', (gid,)).fetchone()
    assert live['deleted_at'] is not None        # 绝不复活


def test_on_migrated_null_stamp_rows_report_row_source(tmp_path, monkeypatch):
    """旗标开前写入的老行（时间戳 NULL）：冲突体按行级 created_at 推导并诚实标 'row'
    （r18 同款直探 store._conflict_payload，route 层开态 revision 恒随 stamps 同步故难造 stale+NULL）。"""
    app, client = gear_app(tmp_path, monkeypatch, merge=False)
    headers, uid = register(app)
    gid = create_gear(client, headers)
    assert client.patch('/api/running/gear/%d' % gid, headers=headers,
                        json={'name': '关态改名'}).status_code == 200
    store = app.extensions['running_store']
    with store.conn() as conn:
        row = conn.execute('SELECT * FROM gear WHERE id=?', (gid,)).fetchone()
    assert row['field_stamps_json'] is None
    monkeypatch.setattr(_rs, 'GEAR_FIELD_MERGE_ENABLED', True)
    payload = store._conflict_payload(row, _rs.GEAR_EDITABLE_FIELDS, ('retired_on',))
    assert payload['stamp_source'] == 'row'
    assert set(payload['field_updated_at'].values()) == {row['created_at']}


def test_on_owner_isolation_no_conflict_leak_and_anon_401(tmp_path, monkeypatch):
    app, client = gear_app(tmp_path, monkeypatch, merge=True)
    headers_a, _ = register(app, 'gear_owner')
    headers_b, _ = register(app, 'gear_intruder')
    gid = create_gear(client, headers_a)
    url = '/api/running/gear/%d' % gid
    # 他人条目：陈旧 base_revision 也不泄露存在性/内容 → 404（无 conflict 载荷）
    r = client.patch(url, headers=headers_b, json=dict(name='越权改名', base_revision=0))
    assert r.status_code == 404, r.json
    assert 'conflict' not in r.json
    assert client.post(url + '/retire', headers=headers_b, json={'base_revision': 0}).status_code == 404
    # 匿名 → 401（鉴权在乐观锁之前）
    assert client.patch(url, json=dict(name='匿名', base_revision=0)).status_code == 401
    assert client.post(url + '/retire', json={'base_revision': 0}).status_code == 401


def test_on_to_off_keys_revert_to_baseline_shape(tmp_path, monkeypatch):
    """开→关切换：响应键集立即回到基线形态（revision 键消失），数据列留存无害不 DROP。"""
    app, client = gear_app(tmp_path, monkeypatch, merge=True)
    headers, _ = register(app)
    gid = create_gear(client, headers)
    url = '/api/running/gear/%d' % gid
    on_row = client.get(url, headers=headers).json['gear']
    assert on_row['revision'] == 0 and set(('revision', 'activities')) <= set(on_row)
    monkeypatch.setattr(_rs, 'GEAR_FIELD_MERGE_ENABLED', False)
    row = client.get(url, headers=headers).json['gear']
    assert sorted(row) == sorted(GEAR_ROW_KEYS_OFF | {'activities'})
    listed = client.get('/api/running/gear', headers=headers).json['gear']
    assert sorted(listed[0]) == sorted(GEAR_ROW_KEYS_OFF)


def test_helper_reuse_not_parallel_implementation(tmp_path, monkeypatch):
    """红线自查的机器化断言：gear 路径走的是 journal 同一批 helper（_row_stamps/_conflict_payload），
    且模块里不存在第二份合并实现（journal 专名函数只剩薄壳委托）。"""
    app, client = gear_app(tmp_path, monkeypatch, merge=True)
    headers, _ = register(app)
    gid = create_gear(client, headers)
    client.patch('/api/running/gear/%d' % gid, headers=headers, json={'name': '一版', 'base_revision': 0})
    store = app.extensions['running_store']
    with store.conn() as conn:
        row = conn.execute('SELECT * FROM gear WHERE id=?', (gid,)).fetchone()
        conflict = store._conflict_payload(row, _rs.GEAR_EDITABLE_FIELDS, ('retired_on',))
    assert sorted(conflict['fields']) == sorted(GEAR_EDIT_KEYS + ('retired_on',))
    assert conflict['stamp_source'] == 'field'
    import inspect
    src = inspect.getsource(store.__class__)
    # 通用机制只有 _row_stamps 一处实现；journal/gear 专名入口都是薄壳
    assert src.count('def _row_stamps') == 1
    assert src.count('def _journal_stamps') == 1 and src.count('def _conflict_payload') == 1
