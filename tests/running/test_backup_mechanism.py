# -*- coding: utf-8 -*-
"""r56 票A：backup.py 启动短路 / 滚动轮转 / 整包信封加密 三行为测试。

全部合成小 data 树夹具（tmp_path），不碰真卷。负测试必备：
错钥/篡改/截断解密 fail-closed 不吐明文；明文件旧件在列表标注 unencrypted
且轮转永不自动删（票B 批准单处置面）。
"""
import os
import sqlite3
import tarfile
import time

import pytest
from cryptography.fernet import Fernet

import backup

PREFIX = backup.PREFIX


@pytest.fixture()
def tree(tmp_path, monkeypatch):
    """合成 data/uploads/reports 小树＋独立备份目录＋固定测试密钥。"""
    for d in ('data', 'uploads', 'reports', 'archives'):
        (tmp_path / d).mkdir()
    (tmp_path / 'data' / '.auth_secret').write_bytes(b'dummy-secret-bytes')
    conn = sqlite3.connect(tmp_path / 'data' / 'auth.db')
    conn.execute('CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT)')
    conn.executemany('INSERT INTO users(name) VALUES (?)', [('a',), ('b',), ('c',)])
    conn.commit()
    conn.close()
    (tmp_path / 'uploads' / 'runner.mp4').write_bytes(b'dummy-video-bytes')
    (tmp_path / 'reports' / 'runner.pdf').write_bytes(b'dummy-report-bytes')
    monkeypatch.setenv('GARMIN_KEY_SECRET', Fernet.generate_key().decode())
    monkeypatch.setenv('POSERUN_CONSISTENCY_LOCK', str(tmp_path / 'gate.lock'))
    monkeypatch.setattr(backup, 'DATA_DIR', str(tmp_path / 'data'))
    monkeypatch.setattr(backup, 'UPLOADS_DIR', str(tmp_path / 'uploads'))
    monkeypatch.setattr(backup, 'REPORTS_DIR', str(tmp_path / 'reports'))
    monkeypatch.setattr(backup, 'BACKUP_DIR', str(tmp_path / 'archives'))
    monkeypatch.setattr(backup, 'KEEP', 5)
    monkeypatch.setattr(backup, 'FRESH_HOURS', 6.0)
    monkeypatch.setattr(backup, '_scheduler_started', False)
    monkeypatch.setattr(backup, '_last_result', None)
    monkeypatch.setattr(backup, 'audit_hook', None)
    monkeypatch.setattr(backup, 'rotate_audit_hook', None)
    return tmp_path


def _mkpkg(name, age_seconds, base):
    """伪造一件按名排序的备份占位件（只测清单/轮转逻辑，不跑完整 run_backup）。"""
    p = base / 'archives' / name
    p.write_bytes(b'x')
    t = time.time() - age_seconds
    os.utime(p, (t, t))
    return p


# ---------------------------------------------------------------- 启动短路
def test_init_backup_skips_when_fresh(tree, monkeypatch, capsys):
    ok, out = backup.run_backup()
    assert ok
    calls = []
    monkeypatch.setattr(backup, 'run_backup', lambda: (calls.append('run') or (True, 'x')))
    monkeypatch.setattr(backup, 'start_scheduler', lambda: calls.append('sched'))
    backup.init_backup()
    assert 'run' not in calls, '新鲜件在场时启动备份必须短路'
    assert 'sched' in calls, '短路只跳过启动备份，每日调度照常'
    assert 'SKIPPED' in capsys.readouterr().out


def test_init_backup_runs_when_stale(tree, monkeypatch):
    _mkpkg(PREFIX + '20260101_000000_deadbeef.tar.gz.enc',
           backup.FRESH_HOURS * 3600 + 60, tree)
    calls = []
    monkeypatch.setattr(backup, 'run_backup', lambda: (calls.append('run') or (True, 'x')))
    monkeypatch.setattr(backup, 'start_scheduler', lambda: None)
    backup.init_backup()
    assert calls == ['run']


def test_init_backup_runs_when_empty(tree, monkeypatch):
    calls = []
    monkeypatch.setattr(backup, 'run_backup', lambda: (calls.append('run') or (True, 'x')))
    monkeypatch.setattr(backup, 'start_scheduler', lambda: None)
    backup.init_backup()
    assert calls == ['run']


def test_manual_run_backup_not_short_circuited(tree):
    """短路只在 init_backup：手动 /api/backup 通道（run_backup）新鲜件也在照样新做。"""
    ok1, out1 = backup.run_backup()
    ok2, out2 = backup.run_backup()
    assert ok1 and ok2 and out1 != out2
    assert len(backup._list_backups()) == 2


# ---------------------------------------------------------------- 滚动轮转
def test_rotation_deletes_oldest_encrypted_only(tree, monkeypatch):
    names = [f'{PREFIX}202601{d:02d}_000000_{d}.tar.gz.enc' for d in range(1, 9)]
    for i, n in enumerate(names):
        _mkpkg(n, (9 - i) * 3600, tree)
    audit = []
    monkeypatch.setattr(backup, 'rotate_audit_hook', lambda deleted: audit.append(list(deleted)))
    deleted = backup._rotate_backups()
    assert deleted == names[:3], f'应删最旧 3 件（保 5）: {deleted}'
    remain = set(backup._list_backups())
    assert names[3:] == sorted(remain)
    assert audit and set(audit[0]) == set(names[:3])
    log = (tree / 'archives' / 'rotation.log').read_text(encoding='utf-8')
    assert 'ROTATE plan keep=5 delete=3' in log and 'ROTATE done' in log


def test_rotation_never_touches_legacy_plaintext(tree, monkeypatch):
    """存量明文旧件＝票B 批准单处置面；轮转只滚自己写的密件，一件都不许碰。"""
    legacy = [f'{PREFIX}2025120{d}_000000_{d}.tar.gz' for d in range(1, 4)]
    for i, n in enumerate(legacy):
        _mkpkg(n, (i + 1) * 7200, tree)
    enc = [f'{PREFIX}2026010{i}_00000{i}_x.tar.gz.enc' for i in range(1, 4)]
    for i, n in enumerate(enc):
        _mkpkg(n, (i + 1) * 3600, tree)  # i 越大越旧（age 递增）
    assert backup._rotate_backups() == []
    monkeypatch.setattr(backup, 'KEEP', 1)
    deleted = backup._rotate_backups()
    assert sorted(deleted) == sorted(enc[1:]), f'应只删最旧 2 件加密件: {deleted}'
    assert all((tree / 'archives' / n).exists() for n in legacy)


def test_rotation_log_written_before_delete(tree):
    """先记后删：unlink 发生时刻 rotation.log 必须已在盘上。"""
    names = [f'{PREFIX}2026010{i}_000000_i.tar.gz.enc' for i in range(1, 8)]
    for i, n in enumerate(names):
        _mkpkg(n, (8 - i) * 3600, tree)
    seen = []
    orig = os.unlink

    def spy_unlink(path):
        seen.append(os.path.exists(tree / 'archives' / 'rotation.log'))
        orig(path)

    os.__dict__['unlink'] = spy_unlink
    try:
        backup._rotate_backups()
    finally:
        os.__dict__['unlink'] = orig
    assert seen and all(seen), '删除前日志未落盘 = 崩溃窗口不安全'


def test_rotation_idempotent_after_partial_crash(tree):
    names = [f'{PREFIX}2026010{i}_000000_i.tar.gz.enc' for i in range(1, 8)]
    for i, n in enumerate(names):
        _mkpkg(n, (8 - i) * 3600, tree)
    first = backup._rotate_backups()
    assert len(first) == 2
    second = backup._rotate_backups()  # 重跑零动作（plan 后崩溃再入的等价场景）
    assert second == []


# ---------------------------------------------------------------- 信封加密
def test_run_backup_produces_encrypted_package_no_plaintext_residue(tree):
    ok, out = backup.run_backup()
    assert ok
    assert out.endswith('.tar.gz.enc')
    with open(out, 'rb') as f:
        head = f.read(8)
    assert head == b'PRBENC1\n', '磁盘首字节必须是信封魔数（非 gzip 1f8b 明文）'
    leftovers = [n for n in os.listdir(tree / 'archives')
                 if not (n.endswith('.tar.gz.enc') or n == 'rotation.log')]
    assert leftovers == [], f'明文中间产物未清零: {leftovers}'
    st = os.stat(out)
    assert oct(st.st_mode)[-3:] == '600'


def test_decrypt_roundtrip_sqlite_counts_match_source(tree):
    import json
    ok, out = backup.run_backup()
    plain = str(tree / 'plain.tar.gz')
    n = backup.decrypt_tar_gz(out, plain)
    with tarfile.open(plain, 'r:gz') as t:
        manifest = json.load(t.extractfile('manifest.json'))
        assert any(e['path'] == 'data/auth.db' for e in manifest['files'])
        root = tree / 'restored'
        root.mkdir()
        for entry in manifest['files']:
            dest = root / entry['path']
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(t.extractfile(entry['path']).read())
    with sqlite3.connect(tree / 'data' / 'auth.db') as src, \
            sqlite3.connect(tree / 'restored' / 'data' / 'auth.db') as dst:
        assert dst.execute('PRAGMA integrity_check').fetchall() == [('ok',)]
        assert dst.execute('SELECT COUNT(*) FROM users').fetchone() == \
            src.execute('SELECT COUNT(*) FROM users').fetchone() == (3,)
    assert (tree / 'restored' / 'data' / '.auth_secret').read_bytes() == b'dummy-secret-bytes'
    assert n > 0


def test_wrong_key_fails_closed_no_plaintext(tree, monkeypatch):
    ok, out = backup.run_backup()
    monkeypatch.setenv('GARMIN_KEY_SECRET', Fernet.generate_key().decode())
    dst = str(tree / 'never.tar.gz')
    with pytest.raises(ValueError):
        backup.decrypt_tar_gz(out, dst)
    assert not os.path.exists(dst)
    assert not os.path.exists(dst + '.dec-tmp')


def test_tamper_and_truncation_detected(tree):
    ok, out = backup.run_backup()
    data = bytearray(open(out, 'rb').read())
    mid = len(data) // 2
    data[mid] ^= 0xFF
    tampered = str(tree / 'tampered.tar.gz.enc')
    open(tampered, 'wb').write(bytes(data))
    with pytest.raises(ValueError):
        backup.decrypt_tar_gz(tampered, str(tree / 'no1.tar.gz'))
    truncated = str(tree / 'truncated.tar.gz.enc')
    open(truncated, 'wb').write(bytes(data[:-30]))
    with pytest.raises(ValueError):
        backup.decrypt_tar_gz(truncated, str(tree / 'no2.tar.gz'))
    assert not os.path.exists(tree / 'no1.tar.gz')
    assert not os.path.exists(tree / 'no2.tar.gz')


def test_decrypt_rejects_plain_as_envelope(tree):
    """明文件旧件喂给 decrypt 必须拒（魔数不符），绝不静默透传＝无 fail-open 分支。"""
    legacy = tree / 'archives' / (PREFIX + '20250101_000000_x.tar.gz')
    legacy.write_bytes(b'\x1f\x8b not really gzipped')
    with pytest.raises(ValueError):
        backup.decrypt_tar_gz(str(legacy), str(tree / 'out.tar.gz'))


# ---------------------------------------------------------------- 状态/CLI
def test_status_dual_format_labels(tree):
    ok, out = backup.run_backup()
    _mkpkg(PREFIX + '20251231_235959_legacy.tar.gz', 8 * 24 * 3600, tree)
    st = backup.status()
    by_file = {b['file']: b for b in st['backups']}
    assert os.path.basename(out) in by_file
    assert by_file[os.path.basename(out)]['encrypted'] is True
    legacy_row = [b for b in st['backups'] if b['file'].endswith('.tar.gz')
                  and not b['file'].endswith('.enc')]
    assert len(legacy_row) == 1 and legacy_row[0]['encrypted'] is False
    assert st['keep'] == 5
    assert st['retention'].startswith('keep_last_5')


def test_verify_package_encrypted_and_dir_scan(tree):
    ok, out = backup.run_backup()
    r = backup.verify_package(out)
    assert r['encrypted'] is True and r['members'] >= 3 and r['plain_bytes'] > 0
    # verify 零残留：目录内只剩 .enc 与（若有）rotation.log
    assert not [n for n in os.listdir(tree / 'archives') if n.startswith('.verify')]


def test_encrypt_cli_restores_legacy(tree):
    """票B 存量重存路径：明文旧件 CLI encrypt → .enc，verify 双侧可点验。"""
    legacy = tree / 'archives' / (PREFIX + '20250101_000000_old.tar.gz')
    with tarfile.open(legacy, 'w:gz') as t:
        pass  # 合法空 tar.gz
    dst = str(legacy) + '.enc'
    backup.encrypt_tar_gz(str(legacy), dst)
    assert open(dst, 'rb').read(8) == b'PRBENC1\n'
    plain = str(tree / 'back.tar.gz')
    backup.decrypt_tar_gz(dst, plain)
    assert open(plain, 'rb').read(2) == b'\x1f\x8b'
