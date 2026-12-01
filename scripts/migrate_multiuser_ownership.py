#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""poseRun 多用户归属迁移工具（⑤ 多用户归属迁移）。AGPL-3.0。

定位
----
running.db 的 18 张表早已全部含 user_id NOT NULL，存储层每个方法按 uid 过滤，
路由 uid 一律取自会话 g.current_user['id']（客户端 owner/user_id 被忽略），子表 FK 为
owner 复合键 (user_id, activity_id) -> activities(user_id, id)。因此「补 user_id 列」不是
本迁移的工作。真正的缺口是：

  1. 跨库归属完整性未校验：running.db.user_id 软引用 auth.db.users.id（两个独立 SQLite
     文件，无跨库 FK）。账号若经级联之外的路径消失，会留下孤儿行（user_id 指向不存在/
     停用账号），没有任何机制发现或处置。
  2. 无持久归属审计轨迹：无法回答「哪些行归属哪个账号、何时核验过」。

本工具做三件事，全部 additive、绝不 DROP 任何业务表/列/数据：
  audit    只读审计：逐表统计行数、distinct user_id、孤儿行（user_id 不在活跃账号集）。
  migrate  备份 -> 归属 reconcile -> 台账 -> 复核。幂等、可回滚。
  verify   只读复核：归属断言（每行 user_id 属于活跃账号）＋ schema/完整性断言。
  rollback 逻辑回滚（把隔离行按原样恢复回源表）或物理回滚（用备份覆盖）。

归属规则（逐表统一，隔离边界 A 不可见 B）
----------------------------------------
  * 行 user_id ∈ 活跃账号集（auth.db.users.active=1）  -> 归属正确，原样保留，绝不改动。
  * 行 user_id ∉ 活跃账号集（账号不存在或已停用）      -> 孤儿。保守处置＝隔离（quarantine）：
      - 绝不把孤儿行改挂到另一个账号（那会跨用户合并数据、破坏隔离）；
      - 绝不静默删除（保留全量行 JSON 供管理员复核）；
      - 整行移入 _ownership_quarantine 台账并从源表移除，使任何账号都看不到它。
    孤儿按 user_id 分组，沿 DELETION_ORDER（先引用侧后被引用侧，与删号级联同序，FK 安全）
    逐表隔离。owner 复合 FK 保证同一孤儿子树的 user_id 一致，整组移除不违约。

约定对齐
--------
  * 备份用 sqlite 在线 backup API（一致性快照），文件名 running.db.bak-multiuser-<run_id>，
    权限 0600，与 store._backup_before_migration 的 running.db.bak-v<ver> 命名互不冲突。
  * 台账表 _ownership_migration_run / _ownership_quarantine 为 additive CREATE TABLE IF NOT
    EXISTS；应用只查询自己的 18 张表，忽略未知表，空表留存无害。
  * 不改 PRAGMA user_version：应用 __init__ 每次开库都会把 user_version 重置为 SCHEMA_VERSION
    (=13)，若本工具擅自 bump 到 14 会被应用回写 13。台账与 v13 共存，零行为变化。

安全边界
--------
  * 本工具只操作 --db 指定的本地文件，绝不联网、绝不接触 NAS/生产。
  * audit/verify 只读（mode=ro）。migrate/rollback 必须显式 --allow-mutate 才写。
  * 生产执行须另行授权：停应用 -> 新鲜备份 -> 在副本演练通过 -> 方可对生产库运行。
"""
import argparse
import hashlib
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone

# 与 running/__init__.py DELETION_ORDER 完全一致（先引用侧、后被引用侧，FK 安全）。
DELETION_ORDER = (
    'gear_activity', 'gear_default', 'journal_revisions', 'laps',
    'activity_tracks', 'activity_metrics', 'saved_routes', 'zone_thresholds',
    'training_plan', 'garmin_import_jobs', 'video_asset', 'nutrition_pref',
    'activities', 'activity_revisions', 'gear', 'journal',
    'garmin_connection', 'sync_state',
)
BUSINESS_TABLES = set(DELETION_ORDER)
EXPECTED_TABLE_COUNT = 18

LEDGER_DDL = """
CREATE TABLE IF NOT EXISTS _ownership_migration_run (
    run_id TEXT PRIMARY KEY,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    mode TEXT NOT NULL,
    schema_version INTEGER,
    active_accounts_json TEXT NOT NULL,
    orphan_before INTEGER NOT NULL DEFAULT 0,
    orphan_after INTEGER NOT NULL DEFAULT 0,
    quarantined INTEGER NOT NULL DEFAULT 0,
    restored INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'running',
    summary_json TEXT
);
CREATE TABLE IF NOT EXISTS _ownership_quarantine (
    qid INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    table_name TEXT NOT NULL,
    row_pk_json TEXT NOT NULL,
    row_json TEXT NOT NULL,
    original_user_id INTEGER NOT NULL,
    reason TEXT NOT NULL,
    quarantined_at TEXT NOT NULL,
    restored_at TEXT
);
CREATE INDEX IF NOT EXISTS _ownership_quarantine_run ON _ownership_quarantine(run_id);
CREATE INDEX IF NOT EXISTS _ownership_quarantine_uid ON _ownership_quarantine(original_user_id);
"""


def _now():
    return datetime.now(timezone.utc).isoformat()


def _ro(path):
    con = sqlite3.connect('file:%s?mode=ro' % path, uri=True)
    con.row_factory = sqlite3.Row
    return con


def _rw(path):
    con = sqlite3.connect(str(path), timeout=30)
    con.row_factory = sqlite3.Row
    con.execute('PRAGMA foreign_keys=ON')
    return con


def load_registry(args):
    """返回 (active_ids:set, all_accounts:list[dict])。只读，不取密码/TOTP。"""
    if args.registry_json:
        data = json.load(open(args.registry_json, encoding='utf-8'))
        accounts = data['users'] if isinstance(data, dict) and 'users' in data else data
    elif args.auth_db:
        con = _ro(args.auth_db)
        try:
            accounts = [dict(id=r[0], username=r[1], role=r[2], active=r[3])
                        for r in con.execute('SELECT id,username,role,active FROM users ORDER BY id')]
        finally:
            con.close()
    else:
        raise SystemExit('需要 --registry-json 或 --auth-db 之一提供账号注册表')
    active = {int(a['id']) for a in accounts if int(a.get('active', 1)) == 1}
    return active, accounts


def business_tables(con):
    names = {r[0] for r in con.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
    return names & BUSINESS_TABLES, names


def pk_columns(con, table):
    return [r[1] for r in con.execute('PRAGMA table_info("%s")' % table) if r[5] > 0]


def audit(con, active):
    """逐表归属审计。返回 report dict（只读）。"""
    biz, allnames = business_tables(con)
    uv = con.execute('PRAGMA user_version').fetchone()[0]
    integrity = con.execute('PRAGMA integrity_check').fetchone()[0]
    tables = {}
    orphan_total = 0
    missing_uid = []
    for t in sorted(biz):
        cols = [r[1] for r in con.execute('PRAGMA table_info("%s")' % t)]
        has_uid = 'user_id' in cols
        if not has_uid:
            missing_uid.append(t)
        n = con.execute('SELECT COUNT(*) FROM "%s"' % t).fetchone()[0]
        entry = {'count': n, 'has_user_id': has_uid}
        if has_uid:
            uids = [r[0] for r in con.execute('SELECT DISTINCT user_id FROM "%s"' % t)]
            entry['distinct_user_id'] = uids
            orphans = [r[0] for r in con.execute(
                'SELECT DISTINCT user_id FROM "%s" WHERE user_id NOT IN (%s)'
                % (t, ','.join('?' * len(active)) or 'NULL'), tuple(active))] if active else uids
            entry['orphan_user_id'] = orphans
            oc = con.execute('SELECT COUNT(*) FROM "%s" WHERE user_id NOT IN (%s)'
                             % (t, ','.join('?' * len(active)) or 'NULL'), tuple(active)).fetchone()[0] if active else n
            entry['orphan_rows'] = oc
            orphan_total += oc
        tables[t] = entry
    return {
        'user_version': uv,
        'integrity_check': integrity,
        'table_count': len(biz),
        'expected_table_count': EXPECTED_TABLE_COUNT,
        'tables_missing_user_id': missing_uid,
        'active_accounts': sorted(active),
        'orphan_rows_total': orphan_total,
        'tables': tables,
    }


def ownership_assertions(report):
    """复核断言：返回 (ok, failures[])。"""
    failures = []
    if report['table_count'] != EXPECTED_TABLE_COUNT:
        failures.append('table_count=%s != %s' % (report['table_count'], EXPECTED_TABLE_COUNT))
    if report['tables_missing_user_id']:
        failures.append('tables missing user_id: %s' % report['tables_missing_user_id'])
    if report['integrity_check'] != 'ok':
        failures.append('integrity_check=%s' % report['integrity_check'])
    if report['orphan_rows_total'] != 0:
        failures.append('orphan_rows_total=%s != 0' % report['orphan_rows_total'])
    return (not failures), failures


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(65536), b''):
            h.update(chunk)
    return h.hexdigest()


def backup_db(src_path, run_id):
    """sqlite 在线 backup 一致性快照，0600。返回备份路径。
    源以只读 URI 打开，确保备份过程零源库写入。注意：backup API 逐页重建目标文件，
    备份与源主文件可能字节不同（头部 change-counter/空闲页布局），但逻辑数据完全一致；
    回滚正确性以「业务数据逐行等价」判定，而非 sha256 字节相等。"""
    backup = str(src_path) + '.bak-multiuser-' + run_id
    src = sqlite3.connect('file:%s?mode=ro' % src_path, uri=True)
    dest = sqlite3.connect(backup)
    try:
        src.backup(dest)
    finally:
        dest.close()
        src.close()
    os.chmod(backup, 0o600)
    return backup


def make_run_id():
    return datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + hashlib.sha256(
        os.urandom(8)).hexdigest()[:8]


def cmd_audit(args):
    active, accounts = load_registry(args)
    con = _ro(args.db)
    try:
        rep = audit(con, active)
    finally:
        con.close()
    ok, failures = ownership_assertions(rep)
    rep['ownership_ok'] = ok
    rep['ownership_failures'] = failures
    rep['mode'] = 'audit'
    rep['db'] = str(args.db)
    rep['db_sha256'] = sha256_file(args.db)
    _emit(args, rep)
    return 0 if ok else 2


def cmd_verify(args):
    active, accounts = load_registry(args)
    con = _ro(args.db)
    try:
        rep = audit(con, active)
    finally:
        con.close()
    ok, failures = ownership_assertions(rep)
    rep['ownership_ok'] = ok
    rep['ownership_failures'] = failures
    rep['mode'] = 'verify'
    rep['db'] = str(args.db)
    rep['db_sha256'] = sha256_file(args.db)
    _emit(args, rep)
    return 0 if ok else 2


def cmd_migrate(args):
    if not args.allow_mutate:
        raise SystemExit('migrate 会写库；必须显式 --allow-mutate（且只对副本/已授权生产运行）')
    active, accounts = load_registry(args)
    run_id = make_run_id()
    started = _now()

    pre_con = _ro(args.db)
    try:
        pre = audit(pre_con, active)
    finally:
        pre_con.close()
    orphan_before = pre['orphan_rows_total']

    rep = {'mode': 'migrate', 'run_id': run_id, 'db': str(args.db),
           'started_at': started, 'active_accounts': sorted(active),
           'orphan_before': orphan_before, 'pre_audit': pre}

    if orphan_before == 0:
        # 幂等 no-op：归属已全部正确，不备份、不写库、不隔离。仅记录一次审计 run。
        rep.update(orphan_after=0, quarantined=0, backup=None, status='noop',
                   finished_at=_now(), db_sha256_after=sha256_file(args.db))
        ok, failures = ownership_assertions(pre)
        rep['ownership_ok'] = ok
        rep['ownership_failures'] = failures
        # 真正的零写 no-op：归属已全部正确时不建台账、不写库（审计轨迹存外部证据报告）。
        # 这保证幂等：对已正确的库重复 migrate 永不修改文件。
        _record_run(args.db, run_id, started, rep, accounts, write_ledger=False)
        _emit(args, rep)
        return 0 if ok else 2

    # 有孤儿：先一致性备份，再沿 DELETION_ORDER 隔离。
    backup = backup_db(args.db, run_id)
    rep['backup'] = backup
    rep['backup_sha256'] = sha256_file(backup)
    rep['db_sha256_before'] = sha256_file(args.db)

    con = _rw(args.db)
    quarantined = 0
    try:
        with con:
            con.executescript(LEDGER_DDL)
            # 孤儿 user_id 集合（跨所有业务表）。
            orphan_uids = set()
            for t in DELETION_ORDER:
                if t not in pre['tables']:
                    continue
                for u in pre['tables'][t].get('orphan_user_id', []):
                    orphan_uids.add(u)
            rep['orphan_user_ids'] = sorted(orphan_uids)
            # 沿删号级联同序逐表隔离（先引用侧后被引用侧，FK 安全）。
            for t in DELETION_ORDER:
                if t not in pre['tables'] or not pre['tables'][t]['has_user_id']:
                    continue
                pkcols = pk_columns(con, t)
                rows = con.execute('SELECT * FROM "%s" WHERE user_id NOT IN (%s)'
                                   % (t, ','.join('?' * len(active)) or 'NULL'),
                                   tuple(active)).fetchall() if active else \
                    con.execute('SELECT * FROM "%s"' % t).fetchall()
                for row in rows:
                    d = dict(row)
                    pk = {c: d[c] for c in pkcols} if pkcols else d
                    con.execute(
                        'INSERT INTO _ownership_quarantine '
                        '(run_id,table_name,row_pk_json,row_json,original_user_id,reason,quarantined_at) '
                        'VALUES (?,?,?,?,?,?,?)',
                        (run_id, t, json.dumps(pk, ensure_ascii=False, sort_keys=True),
                         json.dumps(d, ensure_ascii=False, sort_keys=True),
                         int(d['user_id']), 'user_id_not_in_active_accounts', _now()))
                    quarantined += 1
                if rows:
                    if active:
                        con.execute('DELETE FROM "%s" WHERE user_id NOT IN (%s)'
                                    % (t, ','.join('?' * len(active))), tuple(active))
                    else:
                        con.execute('DELETE FROM "%s"' % t)
    finally:
        con.close()

    post_con = _ro(args.db)
    try:
        post = audit(post_con, active)
    finally:
        post_con.close()
    ok, failures = ownership_assertions(post)
    rep.update(orphan_after=post['orphan_rows_total'], quarantined=quarantined,
               post_audit=post, ownership_ok=ok, ownership_failures=failures,
               status='migrated' if ok else 'failed', finished_at=_now(),
               db_sha256_after=sha256_file(args.db))
    _record_run(args.db, run_id, started, rep, accounts, write_ledger=True)
    _emit(args, rep)
    return 0 if ok else 2


def _record_run(db, run_id, started, rep, accounts, write_ledger):
    if not write_ledger:
        return
    con = _rw(db)
    try:
        with con:
            con.executescript(LEDGER_DDL)
            con.execute(
                'INSERT OR REPLACE INTO _ownership_migration_run '
                '(run_id,started_at,finished_at,mode,schema_version,active_accounts_json,'
                'orphan_before,orphan_after,quarantined,restored,status,summary_json) '
                'VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                (run_id, started, rep.get('finished_at'), rep['mode'],
                 rep.get('pre_audit', rep).get('user_version'),
                 json.dumps(accounts, ensure_ascii=False),
                 rep.get('orphan_before', 0), rep.get('orphan_after', 0),
                 rep.get('quarantined', 0), rep.get('restored', 0),
                 rep.get('status', 'unknown'), json.dumps(rep, ensure_ascii=False)))
    finally:
        con.close()


def cmd_rollback(args):
    if not args.allow_mutate:
        raise SystemExit('rollback 会写库；必须显式 --allow-mutate')
    if args.physical:
        if not args.backup:
            raise SystemExit('物理回滚需要 --backup <备份路径>')
        before = sha256_file(args.db)
        # 用备份覆盖目标库（完全 undo，含台账）。调用方须确保应用已停。
        import shutil
        shutil.copyfile(args.backup, args.db)
        os.chmod(args.db, 0o600)
        rep = {'mode': 'rollback-physical', 'db': str(args.db), 'backup': args.backup,
               'db_sha256_before': before, 'db_sha256_after': sha256_file(args.db),
               'backup_sha256': sha256_file(args.backup), 'finished_at': _now(),
               'status': 'restored'}
        rep['matches_backup'] = rep['db_sha256_after'] == rep['backup_sha256']
        _emit(args, rep)
        return 0 if rep['matches_backup'] else 2

    # 逻辑回滚：把指定 run（或全部未恢复）的隔离行按原样恢复回源表。
    if not args.run:
        raise SystemExit('逻辑回滚需要 --run <run_id>')
    active, accounts = load_registry(args)
    con = _rw(args.db)
    restored = 0
    try:
        with con:
            rows = con.execute(
                'SELECT qid,table_name,row_json FROM _ownership_quarantine '
                'WHERE run_id=? AND restored_at IS NULL ORDER BY qid', (args.run,)).fetchall()
            # 恢复顺序＝DELETION_ORDER  reverse（先被引用侧/父，后引用侧/子），满足 FK。
            order = {t: i for i, t in enumerate(reversed(DELETION_ORDER))}
            rows = sorted(rows, key=lambda r: order.get(r['table_name'], 999))
            for r in rows:
                d = json.loads(r['row_json'])
                cols = list(d.keys())
                placeholders = ','.join('?' * len(cols))
                con.execute('INSERT INTO "%s" (%s) VALUES (%s)'
                            % (r['table_name'], ','.join('"%s"' % c for c in cols), placeholders),
                            tuple(d[c] for c in cols))
                con.execute('UPDATE _ownership_quarantine SET restored_at=? WHERE qid=?',
                            (_now(), r['qid']))
                restored += 1
    finally:
        con.close()
    rep = {'mode': 'rollback-logical', 'db': str(args.db), 'run_id': args.run,
           'restored': restored, 'finished_at': _now(), 'status': 'restored',
           'db_sha256_after': sha256_file(args.db)}
    _emit(args, rep)
    return 0


def _emit(args, rep):
    text = json.dumps(rep, ensure_ascii=False, indent=2)
    if args.report:
        with open(args.report, 'w', encoding='utf-8') as f:
            f.write(text + '\n')
    print(text)


def main(argv=None):
    p = argparse.ArgumentParser(description='poseRun 多用户归属迁移（副本演练；生产须另行授权）')
    p.add_argument('mode', choices=['audit', 'migrate', 'verify', 'rollback'])
    p.add_argument('--db', required=True, help='目标 running.db 本地路径（只应对副本运行）')
    p.add_argument('--auth-db', help='auth.db 路径（只读读取账号注册表）')
    p.add_argument('--registry-json', help='账号注册表 JSON（{users:[{id,active,...}]} 或列表）')
    p.add_argument('--allow-mutate', action='store_true', help='migrate/rollback 写库许可')
    p.add_argument('--run', help='逻辑回滚的 run_id')
    p.add_argument('--physical', action='store_true', help='物理回滚（用备份覆盖）')
    p.add_argument('--backup', help='物理回滚的备份路径')
    p.add_argument('--report', help='JSON 证据输出路径')
    args = p.parse_args(argv)
    if not os.path.exists(args.db):
        raise SystemExit('db 不存在: %s' % args.db)
    return {'audit': cmd_audit, 'verify': cmd_verify,
            'migrate': cmd_migrate, 'rollback': cmd_rollback}[args.mode](args)


if __name__ == '__main__':
    sys.exit(main())
