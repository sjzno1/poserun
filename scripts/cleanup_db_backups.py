#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""poseRun 明文历史备份盘点与清理工具（r55 票 A）。AGPL-3.0。

定位
----
  字段加密（FIELD_ENCRYPTION）只保护活库的后续写入；data 卷里历史迁移/
  操作自动生成的 running.db.bak-* 全部是整库明文快照，是备份面上最大的
  残留暴露。本工具对 data-dir 内匹配 --glob 的备份文件逐件盘点、分级、
  判定与活库的内容包含关系，然后按策略给出 保留/删除 动作清单。

模式
----
  plan（默认）     只盘点输出动作清单，零写入、零删除。
  --inventory      plan 的超集：附带逐表行数明细（报告取数用）。
  --apply          先把清单＋每件 sha256 落 --evidence manifest，再逐件
                   unlink（删除前二次核 sha）。删除属不可逆，须人工批准。
  --manifest FILE  上一轮 manifest：本轮对其中「已删除」的件报 SKIP（幂等）。

策略（与 r55 REPORT 策略表同源）
  1) 活库严格内容子集（每表每行的内容哈希都存在于活库）→ 可再生 → DELETE；
  2) 含「用户数据表」活库已没有的行（旧值/已删行）→ KEEP（不可再生，另议）；
  3) 仅同步/机器生成表有差异（health_shards/laps/jobs 等可重同步再生）
     → 仍按可再生处理 → DELETE；
  4) 按 mtime 滚动保留最近 --keep-recent 件（默认 3）作应急回滚点；
  5) --keep-list 每行一个文件名，强制 KEEP（人工覆盖）；
  6) --force-delete-list 每行一个文件名：人工批准后越过 2)/3) 强删
     （仍落 sha256 manifest；活库本体/非常规文件在任何名单下都拒删）；
  7) 打不开/完整性失败/非常规文件 → 保守 KEEP，标 ERROR 交人工。

安全边界
  * 只操作 data-dir 内匹配 --glob 的普通文件；活库本体、目录、符号链接拒删；
    -wal/-shm/-journal 伴生文件随主件同动作。
  * 输出只含计数/列名/分级/sha256——绝不打印私记原文、token 值、媒体路径。
  * 行内容哈希仅用于内存中的包含关系判定，不落盘、不外传。
"""
import argparse
import glob
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

ENC_PREFIX = 'enc:v1:'  # 与 running/key_vault.py 单一事实源一致
TOOL_VERSION = 'r55-a'

# 可从外部（佳明同步/重算）再生的表——其独有行不阻止删除。
SYNC_DATA_TABLES = frozenset({
    'health_shards', 'laps', 'activity_metrics', 'activity_tracks',
    'garmin_import_jobs', 'garmin_connection', 'sync_state', 'advice_ack',
    'zone_thresholds',
})
# 已知用户数据表；一切未知表保守按用户数据归类（frozenset 差集见 table_class）。
USER_DATA_TABLES = frozenset({
    'activities', 'activity_revisions', 'gear', 'gear_activity', 'gear_default',
    'journal', 'journal_revisions', 'nutrition_pref', 'saved_routes',
    'training_plan', 'video_asset',
})

# SQLite WAL 模式伴生文件（只在同目录存在同名主件时才视为伴生）。
_SIDECAR_RE = re.compile(r'^(?P<base>.+)-(wal|shm|journal)$')

_REPO_DOC = __doc__ or ''


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def _connect_ro(path):
    return sqlite3.connect('file:%s?mode=ro' % path, uri=True, timeout=10)


def _table_columns(conn, table):
    return [r[1] for r in conn.execute('PRAGMA table_info("%s")' % table)]


def _row_hash(values):
    canon = json.dumps([None if v is None else (v.hex() if isinstance(v, bytes)
                        else repr(v)) for v in values], ensure_ascii=False)
    return hashlib.sha256(canon.encode('utf-8')).hexdigest()


def table_class(table):
    return 'sync' if table in SYNC_DATA_TABLES else 'user'


def count_unique_rows(backup_path, live_path):
    """返回 (user_unique, sync_unique, per_table_rows, unique_by_table, detail)。

    独有行 = 备份行内容哈希不在活库同表行集合中。判定列取备份/活库共有列；
    活库缺表/缺列 → 备份行全部计独有。活库不可读 → 同样全计独有（保守）。
    unique_by_table 只收录计数>0 的表（表名→独有行数）。

    detail[table] = {'missing': 活库已无该主键的行数, 'drifted': 主键仍在但
    活库值已改的旧值行数, 'keyed': 是否有可辨识主键}。有 id 主键的表才拆
    missing/drifted；无 id 的表保守全计 missing（无法证明活库仍含该行）。
    """
    per_table = {}
    uniq = {'user': 0, 'sync': 0}
    uniq_by_table = {}
    detail = {}
    b = _connect_ro(backup_path)
    try:
        tables = [r[0] for r in b.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        live = None
        live_cols = {}
        try:
            live = _connect_ro(live_path)
            live_cols = {r[0]: _table_columns(live, r[0]) for r in live.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
        except sqlite3.Error:
            live = None
            live_cols = {}
        try:
            for t in tables:
                cols = _table_columns(b, t)
                rows = list(b.execute('SELECT %s FROM "%s"' % (
                    ','.join('"%s"' % c for c in cols), t)))
                per_table[t] = len(rows)
                cls = table_class(t)
                keyed = 'id' in cols
                dt = {'keyed': keyed, 'missing': 0, 'drifted': 0}
                table_uniq = 0
                if live is None or t not in live_cols:
                    table_uniq = len(rows)
                    dt['missing'] = len(rows)
                else:
                    common = [c for c in cols if c in live_cols[t]]
                    if len(common) != len(cols):
                        # 活库丢了备份拥有的列：内容无法对账，全行计独有（缺失）。
                        table_uniq = len(rows)
                        dt['missing'] = len(rows)
                    else:
                        sel = ','.join('"%s"' % c for c in common)
                        hs = set(_row_hash(r) for r in live.execute(
                            'SELECT %s FROM "%s"' % (sel, t)))
                        idx = [cols.index(c) for c in common]
                        lkeys = set()
                        if keyed:
                            lkeys = set(r[0] for r in live.execute(
                                'SELECT id FROM "%s"' % t))
                        for r in rows:
                            hh = _row_hash([r[i] for i in idx])
                            if hh in hs:
                                continue
                            table_uniq += 1
                            if keyed and r[cols.index('id')] in lkeys:
                                dt['drifted'] += 1  # 主键仍在，活库值已改
                            else:
                                dt['missing'] += 1  # 活库已无该主键/无主键保守计缺失
                uniq[cls] += table_uniq
                if table_uniq:
                    uniq_by_table[t] = table_uniq
                if dt['missing'] or dt['drifted']:
                    detail[t] = dt
        finally:
            if live is not None:
                live.close()
        return uniq['user'], uniq['sync'], per_table, uniq_by_table, detail
    finally:
        b.close()


def _scalar_ro(path, sql):
    c = _connect_ro(path)
    try:
        return c.execute(sql).fetchone()[0]
    finally:
        c.close()


def sensitivity_scan(path):
    """逐敏感列计数。只返回计数与列名——绝不返回任何值内容。"""
    out = {}
    c = _connect_ro(path)
    try:
        tables = {r[0] for r in c.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        cols_of = {t: _table_columns(c, t) for t in tables}

        def col_stat(table, out_key, sql):
            if table not in tables or out_key.split('.')[1] not in cols_of[table]:
                return
            try:
                out['%s.%s' % (table, out_key.split('.')[1])] = c.execute(sql).fetchone()[0]
            except sqlite3.Error:
                pass

        # journal 私记：非空总数 / enc:v1: 前缀数（差即明文数）。
        if 'journal' in tables and 'private_notes' in cols_of['journal']:
            out['journal.private_notes_nonempty'] = c.execute(
                "SELECT count(*) FROM journal "
                "WHERE private_notes IS NOT NULL AND private_notes<>''").fetchone()[0]
            out['journal.private_notes_enc'] = c.execute(
                "SELECT count(*) FROM journal WHERE private_notes LIKE '%s%%'"
                % ENC_PREFIX).fetchone()[0]
        if 'journal' in tables and 'body' in cols_of['journal']:
            out['journal.body_nonempty'] = c.execute(
                "SELECT count(*) FROM journal WHERE body IS NOT NULL AND body<>''"
            ).fetchone()[0]
        if 'activities' in tables and 'notes' in cols_of['activities']:
            out['activities.notes_nonempty'] = c.execute(
                "SELECT count(*) FROM activities WHERE notes IS NOT NULL AND notes<>''"
            ).fetchone()[0]
        # token/密钥类字段：非空数与前缀数（garmin 连接密钥信封）。
        if 'garmin_connection' in tables and 'key_encrypted' in cols_of['garmin_connection']:
            out['garmin_connection.key_encrypted_nonempty'] = c.execute(
                "SELECT count(*) FROM garmin_connection "
                "WHERE key_encrypted IS NOT NULL AND key_encrypted<>''").fetchone()[0]
            out['garmin_connection.key_encrypted_enc'] = c.execute(
                "SELECT count(*) FROM garmin_connection "
                "WHERE key_encrypted LIKE '%s%%'" % ENC_PREFIX).fetchone()[0]
            # 佳明连接密钥标准存 Fernet token（gAAAA…），本身即密文，非明文泄露。
            out['garmin_connection.key_encrypted_fernet'] = c.execute(
                "SELECT count(*) FROM garmin_connection "
                "WHERE key_encrypted LIKE 'gAAAA%'").fetchone()[0]
        # 媒体引用列（私照/视频路径只数个数，绝不落值）。
        for t, col in (('video_asset', 'rel_path'), ('video_asset', 'author'),
                       ('saved_routes', 'name')):
            if t in tables and col in cols_of[t]:
                out['%s.%s_nonempty' % (t, col)] = c.execute(
                    "SELECT count(*) FROM %s WHERE %s IS NOT NULL AND %s<>''"
                    % (t, col, col)).fetchone()[0]
        for t in ('training_plan', 'nutrition_pref', 'health_shards'):
            if t in tables:
                out['%s.count' % t] = c.execute('SELECT count(*) FROM %s' % t).fetchone()[0]

        # revision 快照 JSON 内嵌私记/备注：解析计数（行量小）。
        for table, key in (('journal_revisions', 'private_notes'),
                           ('activity_revisions', 'notes')):
            if table not in tables or 'prior_json' not in cols_of[table]:
                continue
            rows = [r[0] for r in c.execute(
                "SELECT prior_json FROM %s WHERE prior_json IS NOT NULL" % table)]
            present = enc = plain = unparsable = 0
            for raw in rows:
                try:
                    d = json.loads(raw)
                except (ValueError, TypeError):
                    unparsable += 1
                    continue
                v = d.get(key) if isinstance(d, dict) else None
                if isinstance(v, str) and v != '':
                    present += 1
                    if v.startswith(ENC_PREFIX):
                        enc += 1
                    else:
                        plain += 1
            out['%s.%s_present' % (table, key)] = present
            out['%s.%s_enc' % (table, key)] = enc
            out['%s.%s_plain' % (table, key)] = plain
            out['%s.unparsable' % table] = unparsable
        return out
    finally:
        c.close()


def grade_file(sens):
    """S3＝明文私记或明文密钥材料；S2＝其他用户内容（或已密文私记）；S1＝无用户内容行。"""
    plain_notes = (sens.get('journal.private_notes_nonempty', 0)
                   - sens.get('journal.private_notes_enc', 0))
    rev_plain = (sens.get('journal_revisions.private_notes_plain', 0)
                 + sens.get('activity_revisions.notes_plain', 0))
    key_plain = (sens.get('garmin_connection.key_encrypted_nonempty', 0)
                 - sens.get('garmin_connection.key_encrypted_enc', 0)
                 - sens.get('garmin_connection.key_encrypted_fernet', 0))
    flags = {
        'plain_private_notes': plain_notes + rev_plain,
        'enc_private_notes': (sens.get('journal.private_notes_enc', 0)
                              + sens.get('journal_revisions.private_notes_enc', 0)),
        'plain_key_material': max(0, key_plain),
        'media_refs': sens.get('video_asset.rel_path_nonempty', 0),
        'user_text_rows': (sens.get('journal.body_nonempty', 0)
                           + sens.get('activities.notes_nonempty', 0)),
        'health_rows': sens.get('health_shards.count', 0),
    }
    other_user_rows = (flags['user_text_rows'] + flags['media_refs']
                       + sens.get('saved_routes.name_nonempty', 0)
                       + sens.get('training_plan.count', 0)
                       + sens.get('nutrition_pref.count', 0)
                       + flags['health_rows'])
    if flags['plain_private_notes'] or flags['plain_key_material']:
        grade = 'S3'   # 明文私记/明文密钥材料
    elif other_user_rows or flags['enc_private_notes']:
        grade = 'S2'   # 有用户内容（明文正文/媒体/健康，或已密文化私记）
    else:
        grade = 'S1'   # 无用户内容行
    return grade, flags


def classify_backup(path, live_path, include_tables=True):
    rec = {'name': os.path.basename(path),
           'size': os.path.getsize(path),
           'mtime_epoch': os.stat(path).st_mtime,
           'sha256': sha256_file(path)}
    try:
        rec['user_version'] = _scalar_ro(path, 'PRAGMA user_version')
        rec['integrity_ok'] = _scalar_ro(path, 'PRAGMA integrity_check') == 'ok'
        if not rec['integrity_ok']:
            raise sqlite3.DatabaseError('integrity_check 非 ok')
        rec['sensitivity'] = sensitivity_scan(path)
        u, s, tables, ubt, det = count_unique_rows(path, live_path)
        rec['unique_user_rows'] = u
        rec['unique_sync_rows'] = s
        rec['unique_by_table'] = ubt
        rec['unique_detail'] = det
        # 用户表按主键缺失（真不可再生）与值漂移（旧值仅存备份）拆分。
        rec['user_missing'] = sum(d['missing'] for t, d in det.items()
                                  if table_class(t) == 'user')
        rec['user_drifted'] = sum(d['drifted'] for t, d in det.items()
                                  if table_class(t) == 'user')
        if include_tables:
            rec['table_rows'] = tables
        rec['grade'], rec['flags'] = grade_file(rec['sensitivity'])
        rec['error'] = None
    except sqlite3.Error as e:
        rec.update({'user_version': None, 'integrity_ok': False, 'grade': 'ERR',
                    'error': str(e)[:160], 'unique_user_rows': None,
                    'unique_sync_rows': None, 'unique_by_table': {},
                    'unique_detail': {}, 'user_missing': None, 'user_drifted': None,
                    'sensitivity': {}, 'flags': {}})
    return rec


def decide_actions(records, live_missing, keep_recent, keep_list_set, force_set=frozenset()):
    by_name = {r['name']: r for r in records}
    cands = sorted((r for r in records if r['kind'] == 'backup'
                    and r.get('error') is None),
                   key=lambda r: (r['mtime_epoch'], r['name']), reverse=True)
    recent = set(r['name'] for r in cands[:max(0, keep_recent)])
    for r in records:
        if r['kind'] == 'sidecar':
            base = by_name.get(r['base'])
            r['action'] = base['action'] if base and 'action' in base else 'KEEP'
            r['reason'] = '伴生文件随主件动作' if base else '伴生文件主件不在本批'
            continue
        if r['kind'] in ('rejected', 'gone'):
            continue
        if r['name'] in force_set:
            # 人工批准的强制删除：可越过独有行/解析失败（批准单仍含 sha256）。
            r['action'], r['reason'] = 'DELETE', 'force-delete-list 人工批准删除'
        elif r.get('error') or not r.get('integrity_ok'):
            r['action'], r['reason'] = 'KEEP', '无法解析/完整性失败——保守保留交人工'
        elif r['name'] in keep_list_set:
            r['action'], r['reason'] = 'KEEP', '人工 keep-list 强制保留'
        elif live_missing:
            r['action'], r['reason'] = 'KEEP', '活库不可读——无法判定包含关系，保守保留'
        elif r.get('unique_user_rows', 0) > 0:
            r['action'] = 'KEEP'
            miss, drift = r.get('user_missing'), r.get('user_drifted')
            if miss:
                extra = '含活库已无主键的行 %d 条（真不可再生）' % miss
                if drift:
                    extra += '；另 %d 条主键仍在、活库已改值（旧值仅存本备份）' % drift
            else:
                extra = ('含 %d 条主键仍在、活库已改值的旧值行（活库无此旧值，'
                         '删除则旧版不可追）' % drift)
            r['reason'] = extra + '——删除需另议'
        elif r['name'] in recent:
            r['action'] = 'KEEP'
            r['reason'] = '滚动保留最近 %d 份应急回滚点之一' % keep_recent
        else:
            r['action'] = 'DELETE'
            r['reason'] = ('活库严格内容子集（用户独有行 0）；同步面差异 %d 条可再生'
                           % r.get('unique_sync_rows', 0))
    # 第二遍：sidecar 在主件之后统一继承。
    for r in records:
        if r['kind'] == 'sidecar':
            base = by_name.get(r['base'])
            if base and 'action' in base:
                r['action'], r['reason'] = base['action'], '伴生文件随主件动作'
    return records


def build_plan(data_dir, live, pattern, keep_recent, keep_list_set,
               include_tables=True, skip_names=None, force_set=frozenset()):
    live_path = os.path.join(data_dir, live)
    live_missing = not os.path.isfile(live_path)
    matched = sorted(glob.glob(os.path.join(data_dir, pattern)))
    plain, sidecars = [], {}
    for p in matched:
        name = os.path.basename(p)
        m = _SIDECAR_RE.match(name)
        if m:
            sidecars[name] = m.group(1)
        else:
            plain.append(name)
    bases = set(plain)
    records = []
    for p in matched:
        name = os.path.basename(p)
        if name == live:
            records.append({'name': name, 'kind': 'rejected', 'action': 'KEEP',
                            'reason': '活库本体，拒删', 'path': p})
            continue
        if os.path.islink(p) or not os.path.isfile(p):
            records.append({'name': name, 'kind': 'rejected', 'action': 'KEEP',
                            'reason': '符号链接/非常规文件，拒删', 'path': p})
            continue
        if name in sidecars:
            records.append({'name': name, 'kind': 'sidecar',
                            'base': sidecars[name], 'path': p,
                            'size': os.path.getsize(p),
                            'mtime_epoch': os.stat(p).st_mtime,
                            'sha256': sha256_file(p)})
            continue
        r = classify_backup(p, live_path, include_tables=include_tables)
        r['kind'] = 'backup'
        r['path'] = p
        records.append(r)
    if skip_names:
        for n in sorted(skip_names):
            if n not in {r['name'] for r in records}:
                records.append({'name': n, 'kind': 'gone', 'action': 'SKIP',
                                'reason': '上轮 manifest 列过，本轮已不存在（幂等）'})
    meta = {'live': live_path, 'live_missing': live_missing,
            'live_sha256': (sha256_file(live_path)
                            if not live_missing else None),
            'data_dir': data_dir, 'pattern': pattern,
            'keep_recent': keep_recent, 'keep_list': sorted(keep_list_set),
            'force_delete_list': sorted(force_set)}
    return decide_actions(records, live_missing, keep_recent, keep_list_set,
                          force_set), meta


MANIFEST_KEYS = ('name', 'kind', 'action', 'reason', 'size', 'mtime_epoch',
                 'sha256', 'grade', 'unique_user_rows', 'unique_sync_rows',
                 'unique_by_table', 'user_missing', 'user_drifted',
                 'user_version')


def main(argv=None):
    ap = argparse.ArgumentParser(
        description=(_REPO_DOC or 'poseRun 备份盘点/清理工具').splitlines()[0])
    ap.add_argument('--data-dir', default='/app/data',
                    help='备份所在目录（默认生产容器内 /app/data）')
    ap.add_argument('--live', default='running.db',
                    help='活库文件名（内容包含关系基准），默认 running.db')
    ap.add_argument('--glob', default='running.db.bak-*',
                    help='备份文件匹配式，默认 running.db.bak-*')
    ap.add_argument('--keep-recent', type=int, default=3,
                    help='按 mtime 滚动保留最近 N 份（默认 3）')
    ap.add_argument('--keep-list', default=None,
                    help='每行一个文件名的强制保留清单')
    ap.add_argument('--force-delete-list', default=None,
                    help='每行一个文件名：人工确认后无视独有行强制删除（仍落 sha256 清单）')
    ap.add_argument('--manifest', default=None,
                    help='上轮 evidence manifest JSON，对已删件报 SKIP（幂等）')
    ap.add_argument('--inventory', action='store_true',
                    help='盘点模式：输出附逐表行数明细')
    ap.add_argument('--apply', action='store_true',
                    help='真正删除（先落 manifest 再逐件 unlink）')
    ap.add_argument('--evidence', default=None,
                    help='manifest 落盘目录；--apply 必填')
    ap.add_argument('--json-out', default=None,
                    help='本轮完整 JSON 结果写到该路径（仅计数，无内容）')
    args = ap.parse_args(argv)

    if not os.path.isdir(args.data_dir):
        print('ERROR: data-dir 不存在: %s' % args.data_dir, file=sys.stderr)
        return 2
    keep_list_set = set()
    if args.keep_list:
        for line in Path(args.keep_list).read_text(encoding='utf-8').splitlines():
            line = line.strip()
            if line and not line.startswith('#'):
                keep_list_set.add(line)
    force_set = set()
    if args.force_delete_list:
        for line in Path(args.force_delete_list).read_text(encoding='utf-8').splitlines():
            line = line.strip()
            if line and not line.startswith('#'):
                force_set.add(line)
    if keep_list_set & force_set:
        print('ERROR: keep-list 与 force-delete-list 冲突: %s'
              % sorted(keep_list_set & force_set), file=sys.stderr)
        return 2
    skip_names = set()
    if args.manifest:
        prev = json.loads(Path(args.manifest).read_text(encoding='utf-8'))
        for f in prev.get('files') or []:
            if isinstance(f, dict) and isinstance(f.get('name'), str) and (
                    f.get('action') == 'DELETE' or f.get('deleted')):
                skip_names.add(f['name'])
        for n in prev.get('deleted') or []:
            if isinstance(n, str):
                skip_names.add(n)

    records, meta = build_plan(
        args.data_dir, args.live, args.glob, args.keep_recent, keep_list_set,
        include_tables=args.inventory, skip_names=skip_names,
        force_set=frozenset(force_set))

    applied, errors = [], []
    if args.apply:
        if not args.evidence:
            print('ERROR: --apply 必须配 --evidence（删除前落 manifest）',
                  file=sys.stderr)
            return 2
        os.makedirs(args.evidence, exist_ok=True)
        manifest = {'tool_version': TOOL_VERSION,
                    'ts': time.strftime('%Y-%m-%d %H:%M:%S'),
                    'mode': 'apply', 'meta': meta,
                    'files': [{k: r.get(k) for k in MANIFEST_KEYS}
                              for r in records],
                    'deleted': [], 'errors': []}
        mf = os.path.join(args.evidence, 'cleanup-manifest-%s.json'
                          % time.strftime('%Y%m%d-%H%M%S'))
        with open(mf, 'w', encoding='utf-8') as f:
            json.dump(manifest, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())  # 批准单（清单＋每件 sha256）落盘后才允许删除
        print('manifest 已落盘: %s' % mf)
        for r in records:
            if r.get('action') != 'DELETE' or r.get('error'):
                continue
            p = r['path']
            if sha256_file(p) != r['sha256']:
                errors.append('%s: 删除前 sha256 与清单不符，跳过该件' % r['name'])
                continue
            try:
                os.unlink(p)
                applied.append(r['name'])
                print('DELETED %s' % r['name'])
            except OSError as e:
                errors.append('%s: %s' % (r['name'], e))
        # 删除结果另落 result 文件（批准单 manifest 保持删除前状态，不改写）。
        result = {'tool_version': TOOL_VERSION,
                  'ts': time.strftime('%Y-%m-%d %H:%M:%S'),
                  'manifest': os.path.basename(mf),
                  'deleted': applied, 'errors': errors}
        rf = os.path.join(args.evidence, 'cleanup-result-%s.json'
                          % time.strftime('%Y%m%d-%H%M%S'))
        with open(rf, 'w', encoding='utf-8') as f:
            json.dump(result, f, ensure_ascii=False, indent=1)
        if errors:
            for e in errors:
                print('ERROR %s' % e, file=sys.stderr)
            return 3

    summary = {'keep': sum(1 for r in records if r.get('action') == 'KEEP'),
               'delete': sum(1 for r in records if r.get('action') == 'DELETE'),
               'skip': sum(1 for r in records if r.get('action') == 'SKIP'),
               'rejected': sum(1 for r in records if r.get('kind') == 'rejected')}
    for r in records:
        print('%-6s %-44s %s' % (r.get('action', '?'), r['name'], r.get('reason', '')))
    print('SUMMARY %s mode=%s' % (json.dumps(summary, ensure_ascii=False),
                                  'apply' if args.apply else 'plan'))
    if args.json_out:
        payload = {'tool_version': TOOL_VERSION,
                   'ts': time.strftime('%Y-%m-%d %H:%M:%S'),
                   'mode': 'apply' if args.apply else 'plan',
                   'meta': meta, 'summary': summary,
                   'files': [{k: v for k, v in r.items() if k != 'path'}
                             for r in records],
                   'deleted': applied, 'errors': errors}
        Path(args.json_out).write_text(
            json.dumps(payload, ensure_ascii=False, indent=1), encoding='utf-8')
    return 0


if __name__ == '__main__':
    sys.exit(main())
