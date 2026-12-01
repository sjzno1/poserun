"""⑤ 多用户归属迁移回归（scripts/migrate_multiuser_ownership.py）。

背景：running.db 18 表早已含 user_id NOT NULL，存储层按 uid 过滤、路由 uid 取自会话、
子表 owner 复合 FK。真正缺口＝跨库归属完整性（running.db.user_id 软引用 auth.db.users.id，
无跨库 FK）＋无持久归属审计。本迁移 additive：备份 -> 孤儿隔离（quarantine，绝不改挂他人、
绝不静默删除）-> 台账 -> 复核；幂等零写 no-op；逻辑/物理回滚。

本测试用真实 RunningStore API 造数（含 owner 复合 FK 子树），活跃账号 1/2＋孤儿 uid=999，
覆盖：干净 no-op、孤儿审计/隔离、跨用户隔离、幂等、逻辑回滚逐行还原、物理回滚业务等价、
写许可守卫。轻量依赖（flask/pytest），不触 torch/mediapipe，不触生产。AGPL-3.0。
"""
import hashlib
import importlib.util
import json
import sqlite3
from pathlib import Path

import pytest

from running import DELETION_ORDER
from running.running_store import RunningStore

REPO = Path(__file__).resolve().parents[2]
TOOL_PATH = REPO / 'scripts' / 'migrate_multiuser_ownership.py'


def _load_tool():
    spec = importlib.util.spec_from_file_location('migrate_multiuser_ownership', TOOL_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


M = _load_tool()
NOW = '2026-11-24T12:00:00+00:00'


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def seed_user(store, uid):
    """用真实 store API 造带全部 running 表数据的用户（含 FK 子树）。"""
    row, created = store.add(uid, {'start_time': '2026-11-10T07:00:00+08:00', 'sport': 'running',
                                   'distance_m': 5000, 'duration_s': 1800, 'avg_hr': 145,
                                   'source': 'fit', 'file_sha256': 'sha-u%d' % uid})
    assert created
    aid = row['id']
    with store.conn() as conn:
        for i in range(2):
            conn.execute('INSERT INTO laps (user_id,activity_id,lap_index,start_time,distance_m,duration_s,avg_hr) '
                         'VALUES (?,?,?,?,?,?,?)', (uid, aid, i, None, 2500.0, 900.0, 140.0))
    store.save_track(uid, aid, [[0.0, 0.0], [100.0, 50.0], [200.0, 80.0]])
    store.save_metrics(uid, aid, [{'d_m': 0.0, 't_s': 0.0, 'hr': 130.0, 'cad': 170.0, 'pace': 6.0, 'ele': None},
                                  {'d_m': 5000.0, 't_s': 1800.0, 'hr': 150.0, 'cad': 172.0, 'pace': 6.0, 'ele': None}])
    gear = store.add_gear(uid, dict(name='鞋u%d' % uid, started_on='2026-01-01'))
    store.link_gear(uid, aid, gear['id'])
    store.set_default_gear(uid, gear['id'])
    store.save_route(uid, '路线u%d' % uid, aid, [[0.0, 0.0], [100.0, 50.0]])
    store.save_zone_thresholds(uid, 'hr', [120, 140, 160])
    j = store.add_journal(uid, dict(entry_date='2026-11-10', body='公开u%d' % uid, private_notes='私密u%d' % uid))
    store.update_journal(uid, j['id'], dict(body='公开u%d v2' % uid))
    # garmin_connection / sync_state 无公开 store API，直接按 uid 写入（合成 dummy key）。
    with store.conn() as conn:
        conn.execute('INSERT INTO garmin_connection (user_id,key_encrypted,key_expiry,mode,status) '
                     'VALUES (?,?,?,?,?)', (uid, 'SYNTHETIC_DUMMY', '2027-01-01T00:00:00+00:00', 'cn', 'connected'))
        conn.execute('INSERT INTO sync_state (user_id,last_run_at,status) VALUES (?,?,?)', (uid, NOW, 'ok'))
    return aid


def business_dump(path):
    c = sqlite3.connect('file:%s?mode=ro' % path, uri=True)
    c.row_factory = sqlite3.Row
    out = {}
    for t in DELETION_ORDER:
        rows = [dict(r) for r in c.execute('SELECT * FROM "%s"' % t)]
        rows.sort(key=lambda d: json.dumps(d, sort_keys=True, ensure_ascii=False))
        out[t] = rows
    c.close()
    return out


def uid_counts(path):
    c = sqlite3.connect('file:%s?mode=ro' % path, uri=True)
    out = {t: {r[0]: r[1] for r in c.execute('SELECT user_id,COUNT(*) FROM "%s" GROUP BY user_id' % t)}
           for t in DELETION_ORDER}
    c.close()
    return out


@pytest.fixture()
def env(tmp_path):
    db = str(tmp_path / 'running.db')
    store = RunningStore(db)
    aids = {uid: seed_user(store, uid) for uid in (1, 2, 999)}
    reg = str(tmp_path / 'registry.json')
    Path(reg).write_text(json.dumps({'users': [{'id': 1, 'active': 1}, {'id': 2, 'active': 1}]}), encoding='utf-8')
    return dict(db=db, store=store, reg=reg, aids=aids, tmp=tmp_path)


def call(env, mode, *extra):
    rep = str(env['tmp'] / ('rep_%s.json' % mode))
    code = M.main([mode, '--db', env['db'], '--registry-json', env['reg'], '--report', rep, *extra])
    return code, json.loads(Path(rep).read_text(encoding='utf-8'))


def test_clean_noop_zero_write(env):
    # 仅活跃账号 1/2 的数据视为干净：临时移除孤儿 999 行后应 no-op。
    with env['store'].conn() as conn:
        for t in DELETION_ORDER:
            conn.execute('DELETE FROM "%s" WHERE user_id=999' % t)
    before = sha(env['db'])
    code, rep = call(env, 'audit')
    assert code == 0 and rep['ownership_ok'] and rep['orphan_rows_total'] == 0
    code, rep = call(env, 'migrate', '--allow-mutate')
    assert code == 0 and rep['status'] == 'noop' and rep['quarantined'] == 0
    assert sha(env['db']) == before  # 真零写
    code, rep = call(env, 'verify')
    assert code == 0 and rep['ownership_ok']


def test_orphan_audit_and_quarantine(env):
    code, rep = call(env, 'audit')
    assert code == 2  # 有孤儿 -> 非 0（设计行为）
    assert rep['orphan_rows_total'] == sum(v.get(999, 0) for v in uid_counts(env['db']).values())
    orig = business_dump(env['db'])
    code, rep = call(env, 'migrate', '--allow-mutate')
    assert code == 0 and rep['ownership_ok'] and rep['orphan_after'] == 0
    assert rep['quarantined'] == rep['orphan_before'] > 0
    assert rep['backup'] and Path(rep['backup']).exists()
    # 源表孤儿清零，活跃账号数据逐行不变。
    post = business_dump(env['db'])
    assert all(post[t] == [r for r in orig[t] if r.get('user_id') in (1, 2)] for t in DELETION_ORDER)
    assert all(999 not in v for v in uid_counts(env['db']).values())
    # 台账保留全量孤儿行，original_user_id 恒为 999（绝不改挂他人）。
    c = sqlite3.connect('file:%s?mode=ro' % env['db'], uri=True)
    q = c.execute('SELECT original_user_id,table_name,row_json FROM _ownership_quarantine').fetchall()
    c.close()
    assert len(q) == rep['quarantined']
    assert all(r[0] == 999 for r in q)
    code, rep = call(env, 'verify')
    assert code == 0 and rep['ownership_ok']


def test_cross_user_isolation(env):
    call(env, 'migrate', '--allow-mutate')
    s = env['store']
    a1, a2, a999 = env['aids'][1], env['aids'][2], env['aids'][999]
    assert all(r['user_id'] == 1 for r in s.activities(1))
    assert all(r['user_id'] == 2 for r in s.activities(2))
    assert s.activity(1, a2) is None and s.activity(2, a1) is None
    assert s.activity(1, a999) is None  # 孤儿即便存在也不可见
    j1 = s.journal_list(1)
    assert all('公开2' not in (r.get('body') or '') for r in j1)


def test_idempotent_rerun(env):
    call(env, 'migrate', '--allow-mutate')
    before = sha(env['db'])
    code, rep = call(env, 'migrate', '--allow-mutate')
    assert code == 0 and rep['status'] == 'noop' and rep['quarantined'] == 0
    assert sha(env['db']) == before


def test_logical_rollback_restores_rows(env):
    orig = business_dump(env['db'])
    _, rep = call(env, 'migrate', '--allow-mutate')
    code, rl = call(env, 'rollback', '--allow-mutate', '--run', rep['run_id'])
    assert code == 0 and rl['restored'] == rep['quarantined']
    assert business_dump(env['db']) == orig
    # 孤儿回到源表
    assert any(999 in v for v in uid_counts(env['db']).values())


def test_physical_rollback_business_equivalent(env):
    orig = business_dump(env['db'])
    _, rep = call(env, 'migrate', '--allow-mutate')
    code, rp = call(env, 'rollback', '--allow-mutate', '--physical', '--backup', rep['backup'])
    assert code == 0 and rp['matches_backup'] is True
    # backup API 逐页重建 -> 字节未必等于原文件，但业务数据逐行等价。
    assert business_dump(env['db']) == orig


def test_mutate_guard(env):
    with pytest.raises(SystemExit):
        M.main(['migrate', '--db', env['db'], '--registry-json', env['reg']])
    with pytest.raises(SystemExit):
        M.main(['rollback', '--db', env['db'], '--registry-json', env['reg'], '--run', 'x'])
