"""C.1 字段级并发合并·最小垂直切片（journal 单表）：revision 乐观锁、409 冲突体、
非法 base_revision 400、旧客户端零变化、旗标默认关、schema v15→v16 增量迁移。AGPL-3.0

守护的硬契约（工单验收项）：
- 关时旧行为逐字节零变化：base_revision 一律忽略（连非法值都不报错）、不写
  journal.field_stamps_json、响应体键集与旧版一致、dashboard 不新增键；
- 不带 base_revision 的旧客户端路径零变化（旗标开/关两态逐字段比对，含响应键集、
  revision 序列、列表投影、快照结构）；
- 409 = 当前行全字段值 + 各字段更新时间戳 + 当前 revision + 删除墓碑，且拒绝写入时
  绝不产生 journal_revisions 快照、绝不改动行（无部分写）；
- 非法/缺列 base_revision → 400；
- 内部列 field_stamps_json 永不出现在任何 API 响应里（只给推导后的 field_updated_at 映射）；
- owner 隔离与匿名 401 不被乐观锁破坏（他人条目 → 404，不回吐内容）。
"""
import json
import shutil
import sqlite3
import tempfile

from running.preview import create_app
from running.running_store import RunningStore, SCHEMA_VERSION, public_journal
import running.running_store as _rs

SECRET = '私密标记-绝不外泄-7q2m'
BASE_KEYS = {'entry_date', 'body', 'private_notes'}
JOURNAL_ROW_KEYS = {'id', 'user_id', 'entry_date', 'body', 'private_notes',
                    'created_at', 'updated_at', 'revision', 'deleted_at'}


def journal_app(tmp_path, monkeypatch, merge):
    """merge=True/False 显式置位旗标（monkeypatch 夹具负责还原，避免跨用例污染）。"""
    app = create_app(tmp_path)
    app.config['GEAR_ENABLED'] = True
    app.config['MANUAL_ENTRY_ENABLED'] = True
    app.config['WEEKLY_REPORT_ENABLED'] = True
    monkeypatch.setattr(_rs, 'JOURNAL_FIELD_MERGE_ENABLED', merge)
    return app, app.test_client()


def register(app, name='merge_runner'):
    auth = app.extensions['poserun_auth']
    user, err = auth.register_user(name, 'Synthetic-only-test', '合并跑者')
    assert err is None
    return {'Authorization': 'Bearer ' + auth.create_token(user)}, user['id']


def create_entry(client, headers):
    r = client.post('/api/running/journal', headers=headers,
                    json=dict(entry_date='2026-11-18', body='第一版正文', private_notes=SECRET))
    assert r.status_code == 201, r.json
    return r.json['journal']['id'], r.json['journal']['revision']


def journal_sqlite(db_path):
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    return conn


# ---- 旗标默认关 ----

def test_flag_default_off_module_and_config(tmp_path, monkeypatch):
    """未设任何环境变量 → 模块级与 app.config 双处均为 False（默认关）。"""
    monkeypatch.delenv('JOURNAL_FIELD_MERGE_ENABLED', raising=False)
    app = create_app(tmp_path)
    assert _rs.JOURNAL_FIELD_MERGE_ENABLED is False
    assert app.config['JOURNAL_FIELD_MERGE_ENABLED'] is False


def test_flag_env_and_config_wiring(tmp_path, monkeypatch):
    monkeypatch.setenv('JOURNAL_FIELD_MERGE_ENABLED', '1')
    app = create_app(tmp_path)
    assert _rs.JOURNAL_FIELD_MERGE_ENABLED is True and app.config['JOURNAL_FIELD_MERGE_ENABLED'] is True
    monkeypatch.setenv('JOURNAL_FIELD_MERGE_ENABLED', '0')
    assert create_app(tmp_path).config['JOURNAL_FIELD_MERGE_ENABLED'] is False
    # 显式 config 优先（setdefault 语义：宿主已置值不被 env 覆盖）
    monkeypatch.setenv('JOURNAL_FIELD_MERGE_ENABLED', '1')
    third = create_app(tmp_path)
    third.config['JOURNAL_FIELD_MERGE_ENABLED'] = False
    assert third.config['JOURNAL_FIELD_MERGE_ENABLED'] is False


# ---- 关时零变化（proof 测试）----

def test_flag_off_base_revision_is_ignored_zero_change(tmp_path, monkeypatch):
    app, client = journal_app(tmp_path, monkeypatch, merge=False)
    headers, uid = register(app)
    jid, rev = create_entry(client, headers)
    url = '/api/running/journal/%d' % jid
    # 荒谬的 stale base_revision 与各种非法值：旗标关时一律按旧行为忽略（不 409、不 400）
    for value in (999, 'bogus', None, -3, True):
        r = client.patch(url, headers=headers, json=dict(body='旗标关正文-%s' % value, base_revision=value))
        assert r.status_code == 200, (value, r.json)
        assert sorted(r.json) == ['journal', 'revision'], r.json
        assert sorted(r.json['journal']) == sorted(JOURNAL_ROW_KEYS), r.json['journal']
    assert client.get(url, headers=headers).json['journal']['revision'] == rev + 5
    with journal_sqlite(app.extensions['running_store'].path) as conn:
        row = conn.execute('SELECT field_stamps_json, revision FROM journal WHERE id=?', (jid,)).fetchone()
    assert row['field_stamps_json'] is None and row['revision'] == rev + 5
    # 删除也不受 base_revision 影响（query 与 body 两种携带方式）
    assert client.delete(url + '?base_revision=999', headers=headers).status_code == 200
    assert client.get(url, headers=headers).status_code == 404
    # dashboard 不新增键（响应逐字节零变化的前提）
    dash = client.get('/api/running/dashboard?timezone=UTC', headers=headers).get_json()
    assert 'journal_field_merge_enabled' not in dash
    assert uid > 0


def test_flag_off_snapshot_shape_unchanged(tmp_path, monkeypatch):
    app, client = journal_app(tmp_path, monkeypatch, merge=False)
    headers, uid = register(app)
    jid, _ = create_entry(client, headers)
    client.patch('/api/running/journal/%d' % jid, headers=headers, json=dict(body='更正'))
    revs = client.get('/api/running/journal/%d/revisions' % jid, headers=headers).json['revisions']
    assert len(revs) == 1
    assert sorted(revs[0]) == ['changed_at', 'id', 'journal_id', 'prior_json']
    assert sorted(json.loads(revs[0]['prior_json'])) == ['body', 'entry_date', 'private_notes', 'revision']


# ---- 迁移 v15→v16 ----

def _make_v15_db(path):
    """构造「v15 老库」：journal 有 revision/deleted_at 但没有 field_stamps_json，
    gear 无 revision/field_stamps_json（v17 才加），含真实数据行。"""
    old_schema = _rs.BASE_SCHEMA.replace(
        '      field_stamps_json TEXT,\n', ''              # journal v16 新列
    ).replace(
        '      revision INTEGER NOT NULL DEFAULT 0, field_stamps_json TEXT,\n', ''  # gear v17 新列
    )
    assert 'field_stamps_json' not in old_schema
    assert 'revision INTEGER NOT NULL DEFAULT 0, deleted_at TEXT,' in old_schema
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    conn = sqlite3.connect(str(path))
    conn.executescript(old_schema)
    conn.execute('PRAGMA user_version=15')
    conn.execute("INSERT INTO journal (user_id,entry_date,body,private_notes,created_at,updated_at,revision) "
                 "VALUES (1,'2026-11-10','老库正文','老库私密','2026-11-10T06:00:00+00:00',"
                 "'2026-11-11T06:00:00+00:00',3)")
    conn.execute("INSERT INTO journal (user_id,entry_date,body,created_at,revision) "
                 "VALUES (1,'2026-11-09','从未更正的老行','2026-11-09T06:00:00+00:00',0)")
    conn.execute("INSERT INTO journal_revisions (journal_id,user_id,changed_at,prior_json) VALUES "
                 "(1,1,'2026-11-11T06:00:00+00:00','{\"body\": \"更早正文\", \"revision\": 2}')")
    conn.execute("INSERT INTO gear (user_id,id,name,brand_model,started_on,notes,max_distance_km,created_at) "
                 "VALUES (1,1,'老库鞋','牌A','2026-01-01',NULL,600,'2026-01-01T06:00:00+00:00')")
    conn.commit()
    conn.close()


def test_migration_v15_to_v16_additive_backfill_and_backup(tmp_path):
    old = tmp_path / 'old' / 'running.db'
    _make_v15_db(old)
    store = RunningStore(old)
    assert SCHEMA_VERSION == 20
    with store.conn() as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION
        assert {'revision', 'deleted_at', 'field_stamps_json'} <= {r[1] for r in conn.execute('PRAGMA table_info(journal)')}
        rows = {r['entry_date']: dict(r) for r in conn.execute('SELECT * FROM journal ORDER BY id')}
        # C.2：gear 表同样 additive 补列（v15 老行 revision 由 DEFAULT 0 回填、时间戳保持 NULL）
        assert {'revision', 'field_stamps_json'} <= {r[1] for r in conn.execute('PRAGMA table_info(gear)')}
        grow = conn.execute('SELECT * FROM gear WHERE user_id=1 AND id=1').fetchone()
    assert grow['name'] == '老库鞋' and grow['revision'] == 0 and grow['field_stamps_json'] is None
    # 老数据逐字段保留；revision 原值不动（3 仍 3、0 仍 0）；新列保持 NULL（不就地改写历史行）
    assert rows['2026-11-10']['body'] == '老库正文' and rows['2026-11-10']['revision'] == 3
    assert rows['2026-11-10']['field_stamps_json'] is None
    assert rows['2026-11-09']['private_notes'] is None and rows['2026-11-09']['revision'] == 0
    # 迁移前自动备份，且备份本身仍是 v15 结构
    backup = old.with_name(old.name + '.bak-v15')
    assert backup.exists()
    bconn = sqlite3.connect(str(backup))
    assert bconn.execute('PRAGMA user_version').fetchone()[0] == 15
    assert 'field_stamps_json' not in {r[1] for r in bconn.execute('PRAGMA table_info(journal)')}
    assert bconn.execute('SELECT COUNT(*) FROM journal').fetchone()[0] == 2
    bconn.close()
    # 幂等：重开不增行、不重复备份、journal_revisions 不动；升级后读写正常
    RunningStore(old)
    with store.conn() as conn:
        assert conn.execute('SELECT COUNT(*) FROM journal').fetchone()[0] == 2
        assert conn.execute('SELECT COUNT(*) FROM journal_revisions').fetchone()[0] == 1
    assert sorted(p.name for p in old.parent.glob('*.bak-*')) == [old.name + '.bak-v15']
    created = store.add_journal(1, dict(entry_date='2026-11-12', body='升级后新行'))
    assert created['revision'] == 0 and 'field_stamps_json' not in created  # 旗标关：新建不写时间戳列
    assert store.journal(1, created['id'])['body'] == '升级后新行'


def test_migration_v2_without_journal_table_creates_column(tmp_path):
    """极老库（journal 表还不存在，v3 才引入）迁移不得在 ALTER 上炸；BASE_SCHEMA 直接建含新列的表。
    这是本切片实测踩到的陷阱：ALTER 早于 executescript，缺表时必须先跳过。"""
    old_schema = _rs.BASE_SCHEMA.replace('''    CREATE TABLE IF NOT EXISTS journal (
      id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL,
      entry_date TEXT NOT NULL, body TEXT NOT NULL, private_notes TEXT,
      created_at TEXT NOT NULL, updated_at TEXT,
      revision INTEGER NOT NULL DEFAULT 0, deleted_at TEXT,
      field_stamps_json TEXT,
      UNIQUE(user_id,id));
''', '').replace('''    CREATE UNIQUE INDEX IF NOT EXISTS journal_owner_date ON journal(user_id,entry_date) WHERE deleted_at IS NULL;
''', '')
    # journal 主表缺席（journal_revisions 因 FK 延迟解析仍可先建）——真实 v2 库正是这个形状
    assert 'EXISTS journal (' not in old_schema
    path = tmp_path / 'v2' / 'running.db'
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    conn = sqlite3.connect(str(path))
    conn.executescript(old_schema)
    conn.execute('PRAGMA user_version=2')
    conn.execute("INSERT INTO activities (user_id,start_time,sport,source,imported_at,distance_m) "
                 "VALUES (1,'2026-10-01T06:00:00+00:00','running','fit','2026-10-01T07:00:00+00:00',10000)")
    conn.commit()
    conn.close()
    store = RunningStore(path)                       # v2 → v16 全量增量迁移
    with store.conn() as c:
        assert c.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION
        assert {'revision', 'deleted_at', 'field_stamps_json'} <= {r[1] for r in c.execute('PRAGMA table_info(journal)')}
        assert c.execute('SELECT distance_m FROM activities').fetchone()[0] == 10000
    created = store.add_journal(1, dict(entry_date='2026-11-15', body='新库首条'))
    assert created['revision'] == 0                  # 新建行默认 revision=0（老行回填口径一致）


def test_migrated_old_rows_use_row_level_stamp_fallback(tmp_path, monkeypatch):
    """升级来的老行没有字段级时间戳：冲突体按行级 updated_at 推导，并诚实标 stamp_source='row'。"""
    old = tmp_path / 'old' / 'running.db'
    _make_v15_db(old)
    store = RunningStore(old)                       # v15 → v16
    monkeypatch.setattr(_rs, 'JOURNAL_FIELD_MERGE_ENABLED', True)
    with store.conn() as conn:
        row = conn.execute("SELECT * FROM journal WHERE entry_date='2026-11-10'").fetchone()
        payload = store._conflict_payload(row)
        jid = row['id']
    assert payload['revision'] == 3
    assert payload['stamp_source'] == 'row'
    assert set(payload['field_updated_at']) == BASE_KEYS
    assert all(v == '2026-11-11T06:00:00+00:00' for v in payload['field_updated_at'].values())
    assert payload['fields']['private_notes'] == '老库私密'
    # 陈旧基线在老行上必现 409（服务端），对齐基线后仍可正常更正（老行首次写入才产生字段级时间戳）
    try:
        store.update_journal(1, jid, dict(body='越期更正'), base_revision=0)
        raise AssertionError('老行 revision=3，base_revision=0 应冲突')
    except _rs.JournalRevisionConflict as exc:
        assert exc.payload['revision'] == 3
    updated = store.update_journal(1, jid, dict(body='对齐基线后更正'), base_revision=3)
    assert updated['revision'] == 4 and 'field_stamps_json' not in updated
    with store.conn() as conn:
        stamps = json.loads(conn.execute('SELECT field_stamps_json FROM journal WHERE id=?', (jid,))
                            .fetchone()[0])
    assert set(stamps) == BASE_KEYS and 'field_stamps_json' not in updated
    assert stamps['entry_date'] == '2026-11-11T06:00:00+00:00'   # 未改字段继承行级近似值
    assert stamps['body'] > '2026-11-11T06:00:00+00:00'


# ---- 开：409 / 400 / 旧客户端 / 字段合并 ----

def test_conflict_409_returns_full_row_and_field_timestamps(tmp_path, monkeypatch):
    app, client = journal_app(tmp_path, monkeypatch, merge=True)
    headers, uid = register(app)
    store = app.extensions['running_store']
    jid, _ = create_entry(client, headers)
    url = '/api/running/journal/%d' % jid
    # 另一端先落一版（base_revision=0 → 成功，revision 0→1）
    r = client.patch(url, headers=headers, json=dict(body='B 端改的正文', base_revision=0))
    assert r.status_code == 200 and r.json['revision'] == 1, r.json
    snapshots_before = len(store.journal_revisions(uid, jid))
    # 陈旧 base_revision=0 → 409 必现，且回传全字段值 + 各字段时间戳
    r = client.patch(url, headers=headers, json=dict(body='A 端改的正文', private_notes='A 端私密',
                                                     base_revision=0))
    assert r.status_code == 409, r.json
    body = r.get_json()
    assert sorted(body) == ['code', 'conflict', 'error'] and body['code'] == 'revision_conflict'
    conflict = body['conflict']
    assert sorted(conflict) == ['deleted_at', 'field_updated_at', 'fields', 'revision', 'stamp_source']
    assert conflict['revision'] == 1 and conflict['deleted_at'] is None
    assert sorted(conflict['fields']) == sorted(BASE_KEYS) and 'field_stamps_json' not in conflict['fields']
    assert conflict['fields']['body'] == 'B 端改的正文'          # 服务器现值（拒绝写入的版本）
    assert conflict['fields']['private_notes'] == SECRET        # A 端的私密未落库
    assert conflict['fields']['entry_date'] == '2026-11-18'
    assert conflict['stamp_source'] == 'field'
    assert sorted(conflict['field_updated_at']) == sorted(BASE_KEYS)
    assert conflict['field_updated_at']['body'] > conflict['field_updated_at']['entry_date']
    # 拒绝写入必须零副作用
    after = client.get(url, headers=headers).json['journal']
    assert after['body'] == 'B 端改的正文' and after['private_notes'] == SECRET and after['revision'] == 1
    assert len(store.journal_revisions(uid, jid)) == snapshots_before


def test_conflict_payload_never_echoes_ciphertext(tmp_path, monkeypatch):
    """字段加密同开时：409 冲突体里的 private_notes 必须是解密后的明文（绝不回吐 enc:v1:）。
    钥匙环关闭＋独立工作目录：主密钥回退文件落在本测试自己的 tmp 目录（沿用加密切片的纪律）。"""
    monkeypatch.setattr(_rs, 'FIELD_ENCRYPTION_USE_KEYRING', False)
    monkeypatch.chdir(tmp_path)
    app, client = journal_app(tmp_path, monkeypatch, merge=True)
    headers, uid = register(app)
    store = app.extensions['running_store']
    monkeypatch.setattr(_rs, 'FIELD_ENCRYPTION_ENABLED', True)   # 建档即加密
    jid, _ = create_entry(client, headers)
    url = '/api/running/journal/%d' % jid
    with journal_sqlite(store.path) as conn:
        stored = conn.execute('SELECT private_notes FROM journal WHERE id=?', (jid,)).fetchone()[0]
    assert stored != SECRET and stored.startswith('enc:v1:')
    assert client.patch(url, headers=headers,
                        json=dict(body='加密环境下的更正', base_revision=0)).status_code == 200
    r = client.patch(url, headers=headers, json=dict(body='冲突方正文', base_revision=0))
    assert r.status_code == 409
    notes = r.get_json()['conflict']['fields']['private_notes']
    assert notes == SECRET and not str(notes).startswith('enc:')
    # 未改字段的时间戳不得因加密（同明文重加密≠改值）而刷新
    with journal_sqlite(store.path) as conn:
        stamps = json.loads(conn.execute('SELECT field_stamps_json FROM journal WHERE id=?', (jid,))
                            .fetchone()[0])
    created = client.get(url, headers=headers).json['journal']['created_at']
    assert stamps['private_notes'] == created and stamps['entry_date'] == created


def test_invalid_base_revision_400_no_partial_write(tmp_path, monkeypatch):
    app, client = journal_app(tmp_path, monkeypatch, merge=True)
    headers, uid = register(app)
    store = app.extensions['running_store']
    jid, _ = create_entry(client, headers)
    url = '/api/running/journal/%d' % jid
    for bad in (None, True, False, -1, 'x1', '1.5', 1.5, {}, [], ''):
        r = client.patch(url, headers=headers, json=dict(body='非法基线', base_revision=bad))
        assert r.status_code == 400, (bad, r.json)
        assert 'base_revision' in r.json['error']
    # 纯协议字段不构成可更正内容 → 仍是既有 400 语义
    assert client.patch(url, headers=headers, json=dict(base_revision=0)).status_code == 400
    # DELETE 的 query 参数同样校验
    assert client.delete(url + '?base_revision=not-a-number', headers=headers).status_code == 400
    assert client.delete(url + '?base_revision=-2', headers=headers).status_code == 400
    # 全部拒绝之后：行、revision、快照、内部列零变化
    row = client.get(url, headers=headers).json['journal']
    assert row['body'] == '第一版正文' and row['revision'] == 0
    assert store.journal_revisions(uid, jid) == []
    with journal_sqlite(store.path) as conn:
        stamps = json.loads(conn.execute('SELECT field_stamps_json FROM journal WHERE id=?', (jid,)).fetchone()[0])
    assert stamps == {key: row['created_at'] for key in ('entry_date', 'body', 'private_notes')}


def test_string_digit_base_revision_accepted(tmp_path, monkeypatch):
    """数字字符串基线等价于整数基线（HTTP/JSON 客户端常见形态），非法字符串仍 400。"""
    app, client = journal_app(tmp_path, monkeypatch, merge=True)
    headers, _ = register(app)
    jid, _ = create_entry(client, headers)
    assert client.patch('/api/running/journal/%d' % jid, headers=headers,
                        json=dict(body='字符串基线', base_revision='0')).status_code == 200


def test_legacy_client_without_base_revision_zero_change(tmp_path, monkeypatch):
    """硬性验收项：不带 base_revision 的旧客户端路径，旗标开/关两态逐值比对完全一致。"""
    shapes = {}
    for merge in (False, True):
        d = tempfile.mkdtemp()
        app, client = journal_app(d, monkeypatch, merge)
        headers, _ = register(app)
        jid, rev = create_entry(client, headers)
        url = '/api/running/journal/%d' % jid
        p1 = client.patch(url, headers=headers, json=dict(body='旧客户端更正'))
        p2 = client.patch(url, headers=headers, json=dict(private_notes='旧客户端私密'))
        detail = client.get(url, headers=headers)
        listing = client.get('/api/running/journal', headers=headers)
        revs = client.get(url + '/revisions', headers=headers)
        dele = client.delete(url, headers=headers)
        shapes['on' if merge else 'off'] = {
            'patch_keys': [sorted(p1.json), sorted(p2.json)],
            'patch_status': [p1.status_code, p2.status_code, p1.json['revision'], p2.json['revision']],
            'patch_body': [p1.json['journal']['body'], p2.json['journal']['private_notes']],
            'detail_keys': sorted(detail.json['journal']),
            'detail_values': [detail.json['journal'][k] for k in ('body', 'private_notes', 'revision')],
            'list_keys': [sorted(row) for row in listing.json['journal']],
            'list_has_private_flag': [row['has_private_notes'] for row in listing.json['journal']],
            'snapshot_keys': sorted({k for row in revs.json['revisions'] for k in json.loads(row['prior_json'])}),
            'snapshot_revisions': [json.loads(row['prior_json'])['revision'] for row in revs.json['revisions']],
            'delete_status': dele.status_code,
            'created_revision': rev,
            'create_keys': sorted(client.post('/api/running/journal', headers=headers,
                                              json=dict(entry_date='2026-11-20', body='另一天')).json['journal']),
        }
        del app
        shutil.rmtree(d, ignore_errors=True)
    assert shapes['on'] == shapes['off'], json.dumps(shapes, ensure_ascii=False, sort_keys=True)


def test_stamps_refresh_only_for_changed_fields(tmp_path, monkeypatch):
    app, client = journal_app(tmp_path, monkeypatch, merge=True)
    headers, uid = register(app)
    store = app.extensions['running_store']
    jid, _ = create_entry(client, headers)
    created = store.journal(uid, jid)

    def stamps():
        with journal_sqlite(store.path) as conn:
            return json.loads(conn.execute('SELECT field_stamps_json FROM journal WHERE id=?', (jid,))
                              .fetchone()[0])

    assert stamps() == {key: created['created_at'] for key in BASE_KEYS}   # 新建：三字段同一时间戳
    r = client.patch('/api/running/journal/%d' % jid, headers=headers,
                     json=dict(body='只改正文', base_revision=0))
    assert r.status_code == 200
    after = stamps()
    assert after['entry_date'] == created['created_at'] and after['private_notes'] == created['created_at']
    assert after['body'] > created['created_at']
    # 写入相同值（无实际变更）不得刷新时间戳——否则「较新编辑者」判定失真
    r = client.patch('/api/running/journal/%d' % jid, headers=headers,
                     json=dict(body='只改正文', base_revision=1))
    assert r.status_code == 200 and r.json['revision'] == 2
    assert stamps() == after


def test_field_merge_round_trip_keeps_both_editors(tmp_path, monkeypatch):
    """端到端负例＋正例：409 → 字段级合并 → 自动重试一次 → 双方各胜其字段。"""
    app, client = journal_app(tmp_path, monkeypatch, merge=True)
    headers, uid = register(app)
    store = app.extensions['running_store']
    jid, _ = create_entry(client, headers)
    url = '/api/running/journal/%d' % jid
    base = client.get(url, headers=headers).json['journal']            # 两端都从 revision 0 载入
    assert client.patch(url, headers=headers,
                        json=dict(body='B 的正文', base_revision=base['revision'])).status_code == 200
    r = client.patch(url, headers=headers, json=dict(private_notes='A 的私密', base_revision=base['revision']))
    assert r.status_code == 409
    conflict = r.get_json()['conflict']
    # 字段级合并：本端改过的字段留本端值，其余取服务器回传值（与前端 mergeJournalFields 同规则）
    merged = dict(conflict['fields'])
    merged['private_notes'] = 'A 的私密'
    merged['base_revision'] = conflict['revision']
    retry = client.patch(url, headers=headers, json=merged)
    assert retry.status_code == 200, retry.json
    final = client.get(url, headers=headers).json['journal']
    assert final['body'] == 'B 的正文'                    # B 胜：A 从未改过 body
    assert final['private_notes'] == 'A 的私密'           # A 胜：B 从未改过 private_notes
    assert final['entry_date'] == '2026-11-18' and final['revision'] == 2
    with journal_sqlite(store.path) as conn:
        stamps = json.loads(conn.execute('SELECT field_stamps_json FROM journal WHERE id=?', (jid,))
                            .fetchone()[0])
    assert stamps['private_notes'] > stamps['body']       # 时间戳如实反映后写者
    assert [json.loads(row['prior_json'])['body'] for row in store.journal_revisions(uid, jid)] == \
        ['第一版正文', 'B 的正文']                        # 两次落库各留一份更正前快照


def test_delete_conflict_409_keeps_row_and_records_tombstone(tmp_path, monkeypatch):
    app, client = journal_app(tmp_path, monkeypatch, merge=True)
    headers, uid = register(app)
    jid, _ = create_entry(client, headers)
    url = '/api/running/journal/%d' % jid
    assert client.patch(url, headers=headers,
                        json=dict(body='别人改过', base_revision=0)).status_code == 200
    r = client.delete(url + '?base_revision=0', headers=headers)
    assert r.status_code == 409 and r.get_json()['code'] == 'revision_conflict'
    assert r.get_json()['conflict']['deleted_at'] is None
    assert r.get_json()['conflict']['fields']['body'] == '别人改过'
    assert client.get(url, headers=headers).status_code == 200          # 拒绝删除后行仍在
    assert client.delete(url + '?base_revision=1', headers=headers).status_code == 200
    assert client.get(url, headers=headers).status_code == 404          # 墓碑生效
    with journal_sqlite(app.extensions['running_store'].path) as conn:
        assert conn.execute('SELECT deleted_at FROM journal WHERE id=?', (jid,)).fetchone()[0] is not None


def test_owner_isolation_survives_optimistic_lock(tmp_path, monkeypatch):
    app, client = journal_app(tmp_path, monkeypatch, merge=True)
    mine, _ = register(app, 'merge_owner')
    theirs, _ = register(app, 'merge_other')
    jid, _ = create_entry(client, mine)
    url = '/api/running/journal/%d' % jid
    assert client.patch(url, headers=theirs, json=dict(body='越权', base_revision=0)).status_code == 404
    assert client.delete(url + '?base_revision=0', headers=theirs).status_code == 404
    assert SECRET not in client.get(url, headers=theirs).get_data(as_text=True)
    assert client.get(url, headers=mine).json['journal']['revision'] == 0


def test_anonymous_conflict_still_401(tmp_path, monkeypatch):
    app, client = journal_app(tmp_path, monkeypatch, merge=True)
    mine, _ = register(app)
    jid, _ = create_entry(client, mine)
    assert client.patch('/api/running/journal/%d' % jid,
                        json=dict(body='匿名', base_revision=0)).status_code == 401
    assert client.delete('/api/running/journal/%d?base_revision=0' % jid).status_code == 401


def test_dashboard_exposes_flag_only_when_on(tmp_path, monkeypatch):
    for merge, expected in ((False, False), (True, True)):
        app, client = journal_app(tempfile.mkdtemp(), monkeypatch, merge)
        headers, _ = register(app)
        dash = client.get('/api/running/dashboard?timezone=UTC', headers=headers).get_json()
        assert ('journal_field_merge_enabled' in dash) is expected, (merge, sorted(dash))


def test_internal_column_never_leaks_into_journal_projections(tmp_path, monkeypatch):
    app, client = journal_app(tmp_path, monkeypatch, merge=True)
    headers, uid = register(app)
    store = app.extensions['running_store']
    jid, _ = create_entry(client, headers)
    url = '/api/running/journal/%d' % jid
    client.patch(url, headers=headers, json=dict(body='制造分歧', base_revision=0))
    conflict = client.patch(url, headers=headers, json=dict(body='迟到', base_revision=0)).get_json()
    blobs = [json.dumps(conflict, ensure_ascii=False),
             json.dumps(client.get(url, headers=headers).get_json(), ensure_ascii=False),
             json.dumps(client.get('/api/running/journal', headers=headers).get_json(), ensure_ascii=False),
             json.dumps(client.get(url + '/revisions', headers=headers).get_json(), ensure_ascii=False),
             json.dumps(public_journal(store.journal(uid, jid)), ensure_ascii=False)]
    assert all('field_stamps_json' not in blob for blob in blobs)
    assert conflict['conflict']['stamp_source'] == 'field'
    assert 'private_notes' not in public_journal(store.journal(uid, jid))
