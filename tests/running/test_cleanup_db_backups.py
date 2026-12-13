# -*- coding: utf-8 -*-
"""备份盘点/清理工具（scripts/cleanup_db_backups.py，r55 票 A）核心逻辑测试。

全部使用合成小 SQLite 夹具：分级判定（S1/S2/S3）、与活库的内容包含关系
（子集/用户独有/同步独有）、策略动作（keep-recent/keep-list/活库缺失保守）、
干跑零写入、apply 先落 manifest 再删、重跑 SKIP 幂等、伴生文件随主件、
活库本体与损坏文件拒删。
"""
import json
import os
import sqlite3
import time
from pathlib import Path

import pytest


def _load_tool():
    """按文件路径加载仓库内清理脚本（scripts/ 不在包路径上，与生产调用方式一致）。"""
    import importlib.util
    root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location(
        'cleanup_db_backups', root / 'scripts' / 'cleanup_db_backups.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


TOOL = _load_tool()


def _mk_db(path, user_version=19, activities=(), journal=(), jrevisions=(),
           health=(), conns=()):
    """activities: [(id, notes)]  journal: [(id, body, private_notes)]
    jrevisions: [(id, prior_json)]  health: [(metric, date, value_json)]
    conns: [(user_id, key_encrypted)]"""
    c = sqlite3.connect(path)
    c.execute('PRAGMA user_version=%d' % user_version)
    c.execute("CREATE TABLE activities (id INTEGER PRIMARY KEY, user_id INT,"
              " start_time TEXT, notes TEXT)")
    c.execute("CREATE TABLE journal (id INTEGER PRIMARY KEY, user_id INT,"
              " entry_date TEXT, body TEXT, private_notes TEXT)")
    c.execute("CREATE TABLE journal_revisions (id INTEGER PRIMARY KEY,"
              " journal_id INT, user_id INT, changed_at TEXT, prior_json TEXT)")
    c.execute("CREATE TABLE health_shards (user_id INT, metric TEXT,"
              " garmin_date TEXT, value_json TEXT)")
    c.execute("CREATE TABLE garmin_connection (user_id INT PRIMARY KEY,"
              " key_encrypted TEXT, mode TEXT, status TEXT)")
    for aid, notes in activities:
        c.execute("INSERT INTO activities VALUES (?,?,?,?)",
                  (aid, 7, '2026-12-01T0%d:00:00' % (aid % 10), notes))
    for jid, body, priv in journal:
        c.execute("INSERT INTO journal VALUES (?,?,?,?,?)",
                  (jid, 7, '2026-12-0%d' % (jid % 10), body, priv))
    for rid, prior in jrevisions:
        c.execute("INSERT INTO journal_revisions VALUES (?,?,?,?,?)",
                  (rid, 1, 7, '2026-12-02', prior))
    for metric, date, vj in health:
        c.execute("INSERT INTO health_shards VALUES (?,?,?,?)", (7, metric, date, vj))
    for uid, key in conns:
        c.execute("INSERT INTO garmin_connection VALUES (?,?,?,?)",
                  (uid, key, 'personal', 'ok'))
    c.commit()
    c.close()
    return path


@pytest.fixture
def ddir(tmp_path):
    d = tmp_path / 'data'
    d.mkdir()
    return d


def _act(records, name):
    return next(r for r in records if r['name'] == name)


# ── 包含关系判定 ─────────────────────────────────────────────────────────

def test_strict_subset_backup_is_deletable(ddir):
    live = _mk_db(ddir / 'running.db', activities=[(1, None), (2, None)],
                  journal=[(1, 'ok', None)], health=[('sleep', '2026-12-01', '{}')])
    bak = _mk_db(ddir / 'running.db.bak-old', activities=[(1, None)],
                 journal=[(1, 'ok', None)])
    os.utime(bak, (time.time() - 86400,) * 2)
    records, meta = TOOL.build_plan(str(ddir), 'running.db', 'running.db.bak-*', 0, set())
    r = _act(records, 'running.db.bak-old')
    assert r['unique_user_rows'] == 0 and r['unique_sync_rows'] == 0
    assert r['action'] == 'DELETE'
    assert meta['live_sha256'] == TOOL.sha256_file(live)


def test_user_unique_row_keeps_backup(ddir):
    _mk_db(ddir / 'running.db', activities=[(1, None)])
    # 备份含活库已删除的日志行 → 用户数据独有 → KEEP
    bak = _mk_db(ddir / 'running.db.bak-v3', activities=[(1, None)],
                 journal=[(9, '被删的日志', None)])
    records, _ = TOOL.build_plan(str(ddir), 'running.db', 'running.db.bak-*', 0, set())
    r = _act(records, 'running.db.bak-v3')
    assert r['unique_user_rows'] == 1 and r['action'] == 'KEEP'


def test_updated_row_old_value_counts_unique(ddir):
    _mk_db(ddir / 'running.db', journal=[(1, '改后正文', None)])
    bak = _mk_db(ddir / 'running.db.bak-old', journal=[(1, '改前正文', None)])
    records, _ = TOOL.build_plan(str(ddir), 'running.db', 'running.db.bak-*', 0, set())
    r = _act(records, 'running.db.bak-old')
    assert r['unique_user_rows'] == 1 and r['action'] == 'KEEP'


def test_sync_only_diff_still_deletable(ddir):
    _mk_db(ddir / 'running.db', activities=[(1, None)])
    # 独有行只在 health_shards（可重同步再生）→ 不阻止删除
    bak = _mk_db(ddir / 'running.db.bak-old', activities=[(1, None)],
                 health=[('stress', '2026-11-01', '{}')])
    records, _ = TOOL.build_plan(str(ddir), 'running.db', 'running.db.bak-*', 0, set())
    r = _act(records, 'running.db.bak-old')
    assert r['unique_user_rows'] == 0 and r['unique_sync_rows'] == 1
    assert r['action'] == 'DELETE'


def test_live_missing_all_kept(ddir):
    _mk_db(ddir / 'running.db.bak-old', activities=[(1, None)])
    records, meta = TOOL.build_plan(str(ddir), 'running.db', 'running.db.bak-*', 0, set())
    assert meta['live_missing'] is True
    assert _act(records, 'running.db.bak-old')['action'] == 'KEEP'


# ── 敏感分级 ─────────────────────────────────────────────────────────────

def test_grade_s3_plain_private_notes(ddir):
    _mk_db(ddir / 'running.db')
    bak = _mk_db(ddir / 'running.db.bak-v3',
                 journal=[(1, '正文', '私记明文-SENTINEL')])
    records, _ = TOOL.build_plan(str(ddir), 'running.db', 'running.db.bak-*', 0, set())
    r = _act(records, 'running.db.bak-v3')
    assert r['grade'] == 'S3'
    assert r['flags']['plain_private_notes'] == 1
    # 报告面不得出现内容：分级输出只有计数
    assert 'SENTINEL' not in json.dumps(r, ensure_ascii=False)


def test_grade_s3_plain_revision_snapshot(ddir):
    _mk_db(ddir / 'running.db')
    prior = json.dumps({'entry_date': '2026-12-01', 'body': 'b',
                        'private_notes': '快照明文-SENTINEL'}, ensure_ascii=False)
    bak = _mk_db(ddir / 'running.db.bak-v3', jrevisions=[(1, prior)])
    records, _ = TOOL.build_plan(str(ddir), 'running.db', 'running.db.bak-*', 0, set())
    r = _act(records, 'running.db.bak-v3')
    assert r['grade'] == 'S3'
    assert r['sensitivity']['journal_revisions.private_notes_plain'] == 1


def test_grade_s2_encrypted_notes_not_plain(ddir):
    _mk_db(ddir / 'running.db')
    bak = _mk_db(ddir / 'running.db.bak-v3',
                 journal=[(1, '正文', 'enc:v1:gAAAA-not-real-cipher')])
    records, _ = TOOL.build_plan(str(ddir), 'running.db', 'running.db.bak-*', 0, set())
    r = _act(records, 'running.db.bak-v3')
    assert r['grade'] == 'S2'
    assert r['flags']['plain_private_notes'] == 0
    assert r['flags']['enc_private_notes'] == 1


def test_grade_s3_plain_key_material(ddir):
    _mk_db(ddir / 'running.db')
    bak = _mk_db(ddir / 'running.db.bak-v3', conns=[(7, 'plaintext-token')])
    records, _ = TOOL.build_plan(str(ddir), 'running.db', 'running.db.bak-*', 0, set())
    r = _act(records, 'running.db.bak-v3')
    assert r['grade'] == 'S3' and r['flags']['plain_key_material'] == 1


def test_grade_fernet_key_not_plain(ddir):
    # 佳明连接密钥标准存 Fernet token（gAAAA…），本即密文，不得误判明文 S3。
    _mk_db(ddir / 'running.db')
    bak = _mk_db(ddir / 'running.db.bak-v9', conns=[(7, 'gAAAAAB' + 'x' * 80)])
    records, _ = TOOL.build_plan(str(ddir), 'running.db', 'running.db.bak-*', 0, set())
    r = _act(records, 'running.db.bak-v9')
    assert r['flags']['plain_key_material'] == 0
    assert r['sensitivity']['garmin_connection.key_encrypted_fernet'] == 1


def test_grade_s1_empty_db(ddir):
    _mk_db(ddir / 'running.db')
    bak = _mk_db(ddir / 'running.db.bak-v2')
    records, _ = TOOL.build_plan(str(ddir), 'running.db', 'running.db.bak-*', 0, set())
    r = _act(records, 'running.db.bak-v2')
    assert r['grade'] == 'S1'
    assert r['unique_user_rows'] == 0 and r['action'] == 'DELETE'


# ── 策略动作 ─────────────────────────────────────────────────────────────

def test_keep_recent_boundary(ddir):
    _mk_db(ddir / 'running.db', activities=[(1, None)])
    old = _mk_db(ddir / 'running.db.bak-old', activities=[(1, None)])
    new = _mk_db(ddir / 'running.db.bak-new', activities=[(1, None)])
    os.utime(old, (time.time() - 86400 * 3,) * 2)
    os.utime(new, (time.time() - 86400,) * 2)
    records, _ = TOOL.build_plan(str(ddir), 'running.db', 'running.db.bak-*', 1, set())
    assert _act(records, 'running.db.bak-new')['action'] == 'KEEP'
    assert _act(records, 'running.db.bak-old')['action'] == 'DELETE'


def test_keep_list_overrides_unique(ddir):
    _mk_db(ddir / 'running.db')
    bak = _mk_db(ddir / 'running.db.bak-v3', journal=[(9, '独有', None)])
    records, _ = TOOL.build_plan(str(ddir), 'running.db', 'running.db.bak-*',
                                 0, {'running.db.bak-v3'})
    r = _act(records, 'running.db.bak-v3')
    assert r['action'] == 'KEEP' and 'keep-list' in r['reason']


def test_corrupt_backup_conservative_keep(ddir):
    _mk_db(ddir / 'running.db')
    (ddir / 'running.db.bak-junk').write_bytes(b'this is not a sqlite db')
    records, _ = TOOL.build_plan(str(ddir), 'running.db', 'running.db.bak-*', 0, set())
    r = _act(records, 'running.db.bak-junk')
    assert r['action'] == 'KEEP' and r['grade'] == 'ERR'


def test_sidecars_follow_base_action(ddir):
    _mk_db(ddir / 'running.db')
    base = _mk_db(ddir / 'running.db.bak-v4')
    (ddir / 'running.db.bak-v4-shm').write_bytes(b'x')
    (ddir / 'running.db.bak-v4-wal').write_bytes(b'y')
    records, _ = TOOL.build_plan(str(ddir), 'running.db', 'running.db.bak-*', 0, set())
    assert _act(records, 'running.db.bak-v4')['action'] == 'DELETE'
    assert _act(records, 'running.db.bak-v4-shm')['action'] == 'DELETE'
    assert _act(records, 'running.db.bak-v4-wal')['action'] == 'DELETE'


# ── 干跑 / apply / 幂等 ──────────────────────────────────────────────────

def test_plan_dry_run_zero_write(ddir, capsys):
    _mk_db(ddir / 'running.db')
    bak = _mk_db(ddir / 'running.db.bak-old')
    before = TOOL.sha256_file(bak)
    ev = ddir / 'ev'
    assert TOOL.main(['--data-dir', str(ddir), '--keep-recent', '0',
                      '--evidence', str(ev)]) == 0
    assert TOOL.sha256_file(bak) == before      # 零写入
    assert bak.exists() and not ev.exists()     # 零删除、零 manifest
    assert 'DELETE' in capsys.readouterr().out


def test_apply_writes_manifest_then_deletes(ddir, capsys):
    live = _mk_db(ddir / 'running.db', activities=[(1, None)])
    bak = _mk_db(ddir / 'running.db.bak-old', activities=[(1, None)])
    bak_sha = TOOL.sha256_file(bak)
    ev = ddir / 'ev'
    assert TOOL.main(['--data-dir', str(ddir), '--keep-recent', '0',
                      '--apply', '--evidence', str(ev)]) == 0
    assert not bak.exists()
    assert Path(live).exists() and TOOL.sha256_file(live) != ''
    mfs = list(ev.glob('cleanup-manifest-*.json'))
    assert len(mfs) == 1
    mf = json.loads(mfs[0].read_text(encoding='utf-8'))
    entry = _act(mf['files'], 'running.db.bak-old')
    assert entry['sha256'] == bak_sha and entry['action'] == 'DELETE'
    assert mf['deleted'] == []  # 批准单保持删除前状态
    res = next(ev.glob('cleanup-result-*.json'))
    assert json.loads(res.read_text(encoding='utf-8'))['deleted'] == \
        ['running.db.bak-old']
    assert 'DELETED running.db.bak-old' in capsys.readouterr().out


def test_apply_rerun_reports_skip(ddir, capsys):
    _mk_db(ddir / 'running.db', activities=[(1, None)])
    _mk_db(ddir / 'running.db.bak-old', activities=[(1, None)])
    ev = ddir / 'ev'
    TOOL.main(['--data-dir', str(ddir), '--keep-recent', '0',
               '--apply', '--evidence', str(ev)])
    capsys.readouterr()
    mf = next(ev.glob('cleanup-manifest-*.json'))
    assert TOOL.main(['--data-dir', str(ddir), '--keep-recent', '0',
                      '--manifest', str(mf), '--apply', '--evidence', str(ev)]) == 0
    out = capsys.readouterr().out
    assert 'SKIP' in out and 'running.db.bak-old' in out
    assert '"delete": 0' in out


def test_live_body_never_deleted_even_star_glob(ddir):
    live = _mk_db(ddir / 'running.db')
    _mk_db(ddir / 'running.db.bak-old')
    live_sha = TOOL.sha256_file(live)
    ev = ddir / 'ev'
    assert TOOL.main(['--data-dir', str(ddir), '--glob', '*', '--live', 'running.db',
                      '--keep-recent', '0', '--apply', '--evidence', str(ev)]) == 0
    assert Path(live).exists() and TOOL.sha256_file(live) == live_sha
    assert not (ddir / 'running.db.bak-old').exists()


def test_inventory_includes_table_rows(ddir):
    _mk_db(ddir / 'running.db', activities=[(1, None), (2, None)])
    _mk_db(ddir / 'running.db.bak-old', activities=[(1, None)], user_version=4)
    records, _ = TOOL.build_plan(str(ddir), 'running.db', 'running.db.bak-*',
                                 0, set(), include_tables=True)
    r = _act(records, 'running.db.bak-old')
    assert r['user_version'] == 4
    assert r['table_rows']['activities'] == 1
    assert r['table_rows']['journal'] == 0


def test_unique_by_table_granularity(ddir):
    _mk_db(ddir / 'running.db')
    bak = _mk_db(ddir / 'running.db.bak-old', journal=[(1, '活', None)],
                 health=[('sleep', '2026-11-01', '{}')])
    records, _ = TOOL.build_plan(str(ddir), 'running.db', 'running.db.bak-*', 0, set())
    r = _act(records, 'running.db.bak-old')
    assert r['unique_by_table'] == {'journal': 1, 'health_shards': 1}
    assert r['unique_user_rows'] == 1 and r['unique_sync_rows'] == 1


def test_missing_vs_drifted_separated(ddir):
    # journal id=1 活库改值（drifted），id=9 活库已删（missing）。
    _mk_db(ddir / 'running.db', journal=[(1, '改后', None)])
    bak = _mk_db(ddir / 'running.db.bak-old',
                 journal=[(1, '改前', None), (9, '已删', None)])
    records, _ = TOOL.build_plan(str(ddir), 'running.db', 'running.db.bak-*', 0, set())
    r = _act(records, 'running.db.bak-old')
    assert r['user_drifted'] == 1 and r['user_missing'] == 1
    assert r['action'] == 'KEEP' and '真不可再生' in r['reason']


def test_force_delete_overrides_unique(ddir):
    # 人工批准 force-delete 可越过"含独有行"的 KEEP。
    _mk_db(ddir / 'running.db', journal=[(1, '改后', None)])
    bak = _mk_db(ddir / 'running.db.bak-old',
                 journal=[(1, '改前', None), (9, '已删', None)])
    records, _ = TOOL.build_plan(str(ddir), 'running.db', 'running.db.bak-*', 0,
                                 set(), force_set={'running.db.bak-old'})
    r = _act(records, 'running.db.bak-old')
    assert r['action'] == 'DELETE' and 'force-delete-list' in r['reason']


def test_force_delete_still_never_touches_live(ddir):
    live = _mk_db(ddir / 'running.db', activities=[(1, None)])
    _mk_db(ddir / 'running.db.bak-old', activities=[(1, None), (2, None)])
    live_sha = TOOL.sha256_file(live)
    ev = ddir / 'ev'
    # 即便 force 里写了活库名，rejected 分支优先级更高，绝不删活库。
    TOOL.main(['--data-dir', str(ddir), '--glob', '*', '--keep-recent', '0',
               '--force-delete-list', _wlist(ddir, 'force', ['running.db',
                                                             'running.db.bak-old']),
               '--apply', '--evidence', str(ev)])
    assert Path(live).exists() and TOOL.sha256_file(live) == live_sha
    assert not (ddir / 'running.db.bak-old').exists()


def test_force_delete_conflict_exits_2(ddir, capsys):
    _mk_db(ddir / 'running.db')
    _mk_db(ddir / 'running.db.bak-old')
    rc = TOOL.main(['--data-dir', str(ddir),
                    '--keep-list', _wlist(ddir, 'keep', ['running.db.bak-old']),
                    '--force-delete-list', _wlist(ddir, 'forcedel',
                                                  ['running.db.bak-old'])])
    assert rc == 2


def _wlist(ddir, name, names):
    """写名单文件到 ddir 下（避开 .bak-* glob），返回路径。"""
    p = Path(ddir) / ('list-%s.txt' % name)
    p.write_text('\n'.join(names), encoding='utf-8')
    return str(p)
