#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""poseRun journal 私记存量加密迁移工具（r54 票 A）。AGPL-3.0。

定位
----
FIELD_ENCRYPTION_ENABLED 只影响「开启之后」的写入；开启之前落库的
journal.private_notes 明文行与 journal_revisions.prior_json 明文快照，
不经过本工具就永远停留在明文（除非该记录恰好在未来某次被用户更正）。
本工具做一次性「存量补加密」，语义与产品代码完全同源：

  * 加密走 RunningStore._encrypt_snapshot（enc:v1: 前缀原样保留 → 天然幂等）；
  * 密钥走同一 KeyVault 构造（主密钥目录 = 数据库所在目录 / FIELD_VAULT_SUBDIR，
    解析优先级 env GARMIN_KEY_SECRET → OS keyring → 0600 文件回退）；
  * 读回验证走 RunningStore._decrypt_if_needed（双读 + fail-closed 同一实现）。

模式
----
  dry-run（默认）  只扫描统计：待迁移/已加密/空值/不可解析各多少。绝不写库。
  --apply          备份 running.db（同目录时间戳，0600）→ 单事务逐行补加密 →
                   全量读回验证（每行解密值与迁移前明文逐字节相等）→
                   fail-closed 反证（换密钥读必须抛错且不外泄密文）。
                   验证不通过 = 退出码 3，并打印备份路径指引回滚。
  --vacuum         apply 验证后 VACUUM 重建库文件，清除 UPDATE 后残留在
                   空闲页里的历史明文，再做一次全文件明文扫描（残留必须为 0）。

安全边界
--------
  * 只操作 --db 指定的本地文件；绝不联网、绝不接触 NAS/生产卷本身。
  * 生产执行窗口（票 B）：先在副本演练通过；对生产库 apply 前确认已有
    独立备份与回滚位；执行期间建议避开同步任务写库的时段。
  * 主密钥轮换 = 存量密文永久不可读（fail-closed 是数据安全的设计代价）。
    激活/迁移前必须先完成密钥冷备，见 round-54 REPORT。
  * 输出只含计数、行 id 与摘要，绝不打印私记明文内容或密钥值。
"""
import argparse
import contextlib
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

# 允许从任意 cwd 运行：仓库根加入 sys.path，与 scripts/ 现有工具的直跑习惯一致。
_REPO_ROOT = str(Path(__file__).resolve().parent.parent)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)


def _vault_for(db_path, use_keyring):
    """复刻 RunningStore._vault 的构造（dry-run 用：不实例化 store，绝不碰库文件）。"""
    from running.key_vault import KeyVault
    from running.running_store import FIELD_VAULT_SUBDIR
    return KeyVault(Path(db_path).parent / FIELD_VAULT_SUBDIR, use_keyring=use_keyring)


def _connect_ro(db_path):
    conn = sqlite3.connect('file:%s?mode=ro' % db_path, uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def scan(conn, enc_prefix):
    """只读扫描：返回统计与待迁移行集合（含迁移前明文，供 apply 后逐字节对账）。

    journal.private_notes 判定与产品写入口径一致：NULL 与空串都视为「无私记」，
    不加密（保持 has_private_notes 投影语义不变）。
    journal_revisions.prior_json 逐行 json 解析；非 JSON / 非 dict / 值非字符串
    的历史异常行计数并跳过（与产品读路径 journal_revisions() 的宽容读取一致）。
    """
    report = {'journal_total': 0, 'journal_empty': 0, 'journal_encrypted': 0,
              'journal_plain': 0, 'rev_total': 0, 'rev_encrypted': 0,
              'rev_plain': 0, 'rev_unparsable': 0}
    journal_pending, rev_pending = [], []
    for r in conn.execute('SELECT id,user_id,private_notes FROM journal '
                          'ORDER BY user_id,id'):
        report['journal_total'] += 1
        v = r['private_notes']
        if v is None or v == '':
            report['journal_empty'] += 1
            continue
        if isinstance(v, str) and v.startswith(enc_prefix):
            report['journal_encrypted'] += 1
            continue
        report['journal_plain'] += 1
        journal_pending.append({'id': r['id'], 'user_id': r['user_id'],
                                'plain': v, 'bytes': len(v.encode('utf-8')),
                                'disk_form': v.encode('utf-8')})
    for r in conn.execute('SELECT id,journal_id,user_id,prior_json FROM journal_revisions '
                          'ORDER BY user_id,id'):
        report['rev_total'] += 1
        raw = r['prior_json']
        try:
            prior = json.loads(raw)
        except (TypeError, ValueError):
            report['rev_unparsable'] += 1
            continue
        if not isinstance(prior, dict):
            report['rev_unparsable'] += 1
            continue
        v = prior.get('private_notes')
        if v is None or v == '':
            continue
        if isinstance(v, str) and v.startswith(enc_prefix):
            report['rev_encrypted'] += 1
            continue
        report['rev_plain'] += 1
        # 文件残留扫描要用 JSON 落库形态（含引号转义），journal 列则是裸文本。
        rev_pending.append({'id': r['id'], 'journal_id': r['journal_id'],
                            'user_id': r['user_id'], 'plain': v,
                            'bytes': len(v.encode('utf-8')),
                            'disk_form': json.dumps(v, ensure_ascii=False).encode('utf-8')})
    return report, journal_pending, rev_pending


def _verify_readback(store, conn, enc_prefix, journal_pending, rev_pending, out):
    """apply 后全量读回验证：磁盘密文经 _decrypt_if_needed 必须逐字节等于迁移前明文。"""
    bad = []
    for p in journal_pending:
        row = conn.execute('SELECT private_notes FROM journal WHERE user_id=? AND id=?',
                           (p['user_id'], p['id'])).fetchone()
        got = store._decrypt_if_needed(row['private_notes'] if row else None)
        if got != p['plain']:
            bad.append('journal#%s' % p['id'])
    for p in rev_pending:
        row = conn.execute('SELECT prior_json FROM journal_revisions WHERE user_id=? AND id=?',
                           (p['user_id'], p['id'])).fetchone()
        try:
            prior = json.loads(row['prior_json']) if row else None
        except (TypeError, ValueError):
            prior = None
        got = store._decrypt_if_needed((prior or {}).get('private_notes'))
        if got != p['plain']:
            bad.append('journal_revisions#%s' % p['id'])
    out('verify.readback: rows=%d byte-equal=%s%s' % (
        len(journal_pending) + len(rev_pending), 'OK' if not bad else 'FAIL',
        '' if not bad else ' mismatch=' + ','.join(bad)))
    return bad


def _verify_fail_closed(db_path, enc_prefix, sample_cipher, out):
    """反证：换一把密钥读迁移后的密文，必须抛 ValueError 且错误信息不含密文本体。"""
    from cryptography.fernet import Fernet
    saved = os.environ.get('GARMIN_KEY_SECRET')
    os.environ['GARMIN_KEY_SECRET'] = Fernet.generate_key().decode('ascii')
    try:
        vault = _vault_for(db_path, use_keyring=False)
        try:
            out('verify.fail_closed: wrong-key read = FAIL-OPEN (returned %r)!' %
                (vault.decrypt_text(sample_cipher)[:24],))
            return False
        except ValueError as err:
            leaks = enc_prefix in str(err)
            out('verify.fail_closed: wrong-key read raises ValueError, '
                'ciphertext_leaked_in_message=%s' % leaks)
            return not leaks
    finally:
        if saved is None:
            os.environ.pop('GARMIN_KEY_SECRET', None)
        else:
            os.environ['GARMIN_KEY_SECRET'] = saved


def _file_plain_residue(db_path, pendings):
    """全文件字节扫描：迁移前明文是否仍残留（UPDATE 后空闲页可能带旧副本）。
    <8 字节的短值随机撞出率高，不计入残留判定（避免假红），单独报告为 skipped_short。"""
    blob = Path(db_path).read_bytes()
    checked = [p for p in pendings if p['bytes'] >= 8]
    residue = [p for p in checked if p['disk_form'] in blob]
    return len(residue), len(pendings) - len(checked)


def migrate(db_path, apply=False, vacuum=False, out=print):
    """主流程。返回 summary dict；验证失败抛 RuntimeError（含备份路径）。"""
    import running.running_store as _rs
    from running.key_vault import ENC_PREFIX

    db_path = str(db_path)
    if not os.path.isfile(db_path):
        raise SystemExit('数据库不存在: %s' % db_path)

    # 本工具本身就是「加密语义显式开启」的动作；不依赖 Flask config 接线。
    saved_flag = _rs.FIELD_ENCRYPTION_ENABLED
    _rs.FIELD_ENCRYPTION_ENABLED = True
    summary = {'db': db_path, 'mode': 'apply' if apply else 'dry-run',
               'enc_prefix': ENC_PREFIX}
    try:
        # 0) 钥匙解析探针（真实路径；environment 后端零副作用）。
        vault = _vault_for(db_path, use_keyring=_rs.FIELD_ENCRYPTION_USE_KEYRING)
        master = vault._master()
        summary['key_backend'] = vault.backend
        summary['key_present'] = bool(master)
        sentinel = vault.encrypt_text('r54-probe')
        summary['key_roundtrip'] = vault.decrypt_text(sentinel) == 'r54-probe'
        out('key: backend=%s roundtrip=%s' % (vault.backend, summary['key_roundtrip']))

        # 1) 只读扫描。
        with contextlib.closing(_connect_ro(db_path)) as conn:
            report, journal_pending, rev_pending = scan(conn, ENC_PREFIX)
        summary.update(report)
        summary['pending_total'] = len(journal_pending) + len(rev_pending)
        out('scan: journal total=%d plain=%d encrypted=%d empty=%d | '
            'revisions total=%d plain=%d encrypted=%d unparsable=%d' % (
                report['journal_total'], report['journal_plain'],
                report['journal_encrypted'], report['journal_empty'],
                report['rev_total'], report['rev_plain'],
                report['rev_encrypted'], report['rev_unparsable']))
        if not apply:
            out('dry-run：未写入。待迁移 %d 行（journal %d + revisions %d）。' % (
                summary['pending_total'], len(journal_pending), len(rev_pending)))
            return summary

        # 2) 备份（迁移前强制；命名与 store 的 running.db.bak-v<ver> 互不冲突）。
        p = Path(db_path)
        backup = p.with_name(p.name + '.bak-enc-%d' % int(time.time()))
        src = sqlite3.connect('file:%s?mode=ro' % db_path, uri=True)
        dst = sqlite3.connect(str(backup))
        with dst:
            src.backup(dst)
        src.close()
        dst.close()
        os.chmod(str(backup), 0o600)
        summary['backup'] = str(backup)
        out('backup: %s (0600, %d bytes)' % (backup, backup.stat().st_size))

        # 3) 单事务补加密（幂等：_encrypt_snapshot 对 enc:v1: 值原样保留；
        #    store.conn() 的 with-conn 即单事务，中途异常整体回滚，备份已在手）。
        store = _rs.RunningStore(p)
        with store.conn() as conn:
            for it in journal_pending:
                conn.execute('UPDATE journal SET private_notes=? WHERE user_id=? AND id=?',
                             (store._encrypt_snapshot(it['plain']), it['user_id'], it['id']))
            for it in rev_pending:
                row = conn.execute('SELECT prior_json FROM journal_revisions '
                                   'WHERE user_id=? AND id=?',
                                   (it['user_id'], it['id'])).fetchone()
                prior = json.loads(row['prior_json'])
                prior['private_notes'] = store._encrypt_snapshot(prior['private_notes'])
                conn.execute('UPDATE journal_revisions SET prior_json=? '
                             'WHERE user_id=? AND id=?',
                             (json.dumps(prior, ensure_ascii=False),
                              it['user_id'], it['id']))

        # 4) 验证：重扫 pending 必须为 0（幂等 + 全加密确证）。
        with contextlib.closing(_connect_ro(db_path)) as conn:
            report2, jp2, rp2 = scan(conn, ENC_PREFIX)
            summary['rescan_pending'] = len(jp2) + len(rp2)
            out('rescan: pending_after_apply=%d' % summary['rescan_pending'])
            # 5) 验证：全量读回逐字节对账（走产品真实解密读路径）。
            bad = _verify_readback(store, conn, ENC_PREFIX,
                                   journal_pending, rev_pending, out)
        summary['readback_mismatch'] = bad
        # 6) 验证：fail-closed 反证（取一条真实迁移后的密文样本，换密钥读）。
        with contextlib.closing(_connect_ro(db_path)) as conn:
            sample = conn.execute(
                "SELECT private_notes FROM journal WHERE private_notes LIKE ? LIMIT 1",
                (ENC_PREFIX + '%',)).fetchone()
        if sample is not None:
            summary['fail_closed'] = _verify_fail_closed(
                db_path, ENC_PREFIX, sample['private_notes'], out)
        else:
            summary['fail_closed'] = None
            out('verify.fail_closed: 无密文样本（待迁移为 0），跳过反证')
        # 7) 全文件明文残留扫描（空闲页历史副本）；--vacuum 清理后必须归零。
        residue, short = _file_plain_residue(db_path, journal_pending + rev_pending)
        summary['residue_before_vacuum'] = residue
        summary['residue_skipped_short'] = short
        out('residue: plaintext_in_file_bytes=%d skipped_short=%d%s' % (
            residue, short, '' if residue == 0 else '（UPDATE 空闲页残留）'))
        if vacuum:
            with store.conn() as conn:
                conn.isolation_level = None
                conn.execute('VACUUM')
            residue, short = _file_plain_residue(db_path, journal_pending + rev_pending)
            summary['residue_after_vacuum'] = residue
            out('vacuum: residue=%d skipped_short=%d' % (residue, short))
        elif residue:
            out('hint: 如需彻底清除空闲页明文残留，追加 --vacuum 重跑本工具（幂等）。')

        if summary['rescan_pending'] != 0 or bad or summary['fail_closed'] is False \
                or summary.get('residue_after_vacuum'):
            raise RuntimeError('迁移验证未通过；备份在 %s（可用 sqlite 直接覆盖回滚）' % backup)
        out('apply 完成并验证通过：迁移 %d 行（journal %d + revisions %d）。' % (
            summary['pending_total'], len(journal_pending), len(rev_pending)))
        return summary
    finally:
        _rs.FIELD_ENCRYPTION_ENABLED = saved_flag


def main(argv=None):
    ap = argparse.ArgumentParser(description='journal 私记存量加密迁移（默认 dry-run）')
    ap.add_argument('--db', required=True, help='running.db 路径（本地文件）')
    ap.add_argument('--apply', action='store_true', help='真正写入（默认只报告）')
    ap.add_argument('--vacuum', action='store_true',
                    help='apply 验证后 VACUUM 清除空闲页明文残留')
    args = ap.parse_args(argv)
    try:
        migrate(args.db, apply=args.apply, vacuum=args.vacuum)
    except RuntimeError as err:
        print('FAILED: %s' % err, file=sys.stderr)
        return 3
    return 0


if __name__ == '__main__':
    sys.exit(main())
