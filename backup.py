"""
PoseRun 一致业务备份：SQLite backup API + 递归资源 + manifest。
保存在私有 data/.backups；整包 Fernet 信封加密（与 GARMIN_KEY_SECRET 同钥解析链），
输出 .tar.gz.enc；按 KEEP 滚动删除最旧超额密文件（存量明文旧件不自动删，属人工批准清理面）。
源码、镜像与创建配置由独立发布备份负责。
"""
import os
import tarfile
import threading
import time
from datetime import datetime

# 路径可用环境变量覆盖（测试隔离用）
_APP_DIR = os.environ.get('POSERUN_APP_DIR', os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.environ.get('POSERUN_DATA_DIR', os.path.join(_APP_DIR, 'data'))
UPLOADS_DIR = os.environ.get('POSERUN_UPLOADS_DIR', os.path.join(_APP_DIR, 'uploads'))
REPORTS_DIR = os.environ.get('POSERUN_REPORTS_DIR', os.path.join(_APP_DIR, 'reports'))
BACKUP_DIR = os.environ.get('POSERUN_BACKUP_DIR', os.path.join(DATA_DIR, '.backups'))
PREFIX = '_backup_data_'
SUFFIX = '.tar.gz'          # 历史明文格式：只读兼容，不再新写
ENC_SUFFIX = '.tar.gz.enc'  # 现格式：tar.gz + Fernet 信封（见 _ENVELOPE_MAGIC）
# 保留数/新鲜短路窗口：env 可调（r56 票A：无轮转→无限累积 13 件 1.55GB 的根修）
KEEP = int(os.environ.get('POSERUN_BACKUP_KEEP', '5'))
FRESH_HOURS = float(os.environ.get('POSERUN_BACKUP_FRESH_HOURS', '6'))
INTERVAL_SECONDS = 24 * 3600

_lock = threading.Lock()
_scheduler_started = False
_last_result = None  # {'ok': bool, 'file': str, 'size': int, 'at': str, 'error': str}
# 审计钩子：由 app.py 注入（fn(ok, info)，在备份线程中调用，无请求上下文）
audit_hook = None
# 轮转删除审计钩子：由 app.py 注入（fn(deleted_names)，与 audit_hook 同通道族）
rotate_audit_hook = None


def _list_backups():
    """双格式清单（加密件＋历史明文件），按名排序（名内含创建时间戳）。"""
    if not os.path.isdir(BACKUP_DIR):
        return []
    files = [f for f in os.listdir(BACKUP_DIR)
             if f.startswith(PREFIX) and (f.endswith(SUFFIX) or f.endswith(ENC_SUFFIX))]
    return sorted(files)


# ---------------------------------------------------------------- 信封加密区
# Fernet 无跨版本流式 API（encrypt_file 在 cryptography 51 已移除），自建分块信封：
#   [magic 8B] + 重复记录 [u32be 密文长][Fernet token]，末记录 = encrypt(b'')（认证 EOF）。
# 每条记录独立 IV＋HMAC；截断（缺 EOF 记录）与篡改均 fail-closed 抛错，绝不吐部分明文。
_ENVELOPE_MAGIC = b'PRBENC1\n'
_ENVELOPE_CHUNK = 4 * 1024 * 1024


def _backup_fernet():
    """与佳明钥匙库同一主密钥解析链：env GARMIN_KEY_SECRET → OS keyring → DATA_DIR 0600 文件。"""
    from cryptography.fernet import Fernet
    from running.key_vault import KeyVault
    return Fernet(KeyVault(DATA_DIR)._master())


def _open_priv_excl(path):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    return os.fdopen(fd, 'wb')


def encrypt_tar_gz(src, dst):
    """明文 tar.gz → 信封 .enc。dst 必须不存在（O_EXCL，防覆盖既有件）。"""
    f = _backup_fernet()
    total = 0
    with open(src, 'rb') as fin, _open_priv_excl(dst) as fout:
        fout.write(_ENVELOPE_MAGIC)
        while True:
            block = fin.read(_ENVELOPE_CHUNK)
            token = f.encrypt(block)  # 空块 = 认证 EOF 记录
            fout.write(len(token).to_bytes(4, 'big'))
            fout.write(token)
            total += len(block)
            if not block:
                break
        fout.flush()
        os.fsync(fout.fileno())
    return total


def decrypt_tar_gz(src, dst):
    """信封 .enc → 明文 tar.gz（落 0600 新文件）。错钥/篡改/截断→异常且目标文件不留半档。"""
    from cryptography.fernet import InvalidToken
    f = _backup_fernet()
    tmp = dst + '.dec-tmp'
    total = 0
    try:
        with open(src, 'rb') as fin, _open_priv_excl(tmp) as fout:
            if fin.read(len(_ENVELOPE_MAGIC)) != _ENVELOPE_MAGIC:
                raise ValueError('不是本机制的加密信封（魔数不符）；拒绝按明文处理')
            while True:
                head = fin.read(4)
                if len(head) != 4:
                    raise ValueError('信封截断：缺认证 EOF 记录')
                token = fin.read(int.from_bytes(head, 'big'))
                if len(token) != int.from_bytes(head, 'big'):
                    raise ValueError('信封截断：记录不完整')
                try:
                    plain = f.decrypt(token)
                except InvalidToken:
                    # fail-closed：绝不解密失败后回退当明文返回（票面红线）。
                    raise ValueError('信封解密失败（密钥不符或内容被篡改）') from None
                if plain == b'':
                    break
                fout.write(plain)
                total += len(plain)
            fout.flush()
            os.fsync(fout.fileno())
        os.replace(tmp, dst)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return total


def _is_encrypted(name):
    return name.endswith(ENC_SUFFIX)


def _rotate_backups():
    """滚动保留：加密件按 mtime 保最新 KEEP 件，超额最旧删除。
    历史明文旧件永不自动删（票B 批准单处置面，逐件 sha 留证后人工清理）。
    先记后删：删除清单先落 rotation.log＋fsync，再逐件 unlink——崩溃窗口内
    日志可能记了未删的件（下轮重评估即可），绝不会删了而日志无记。"""
    enc = [f for f in _list_backups() if _is_encrypted(f)]
    enc.sort(key=lambda f: (os.path.getmtime(os.path.join(BACKUP_DIR, f)), f))
    if len(enc) <= KEEP:
        return []
    doomed = enc[:len(enc) - KEEP]
    stamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    log_path = os.path.join(BACKUP_DIR, 'rotation.log')
    with open(log_path, 'a', encoding='utf-8') as lg:
        lg.write(f'{stamp} ROTATE plan keep={KEEP} delete={len(doomed)}: '
                 + ';'.join(doomed) + '\n')
        lg.flush()
        os.fsync(lg.fileno())
    deleted = []
    for name in doomed:
        path = os.path.join(BACKUP_DIR, name)
        try:
            os.unlink(path)
            deleted.append(name)
        except FileNotFoundError:
            pass  # 上轮 plan 后崩溃已删/并发删除：幂等跳过
    if deleted:
        with open(log_path, 'a', encoding='utf-8') as lg:
            lg.write(f'{datetime.now().strftime("%Y-%m-%d %H:%M:%S")} ROTATE done deleted='
                     + ';'.join(deleted) + '\n')
        if rotate_audit_hook:
            try:
                rotate_audit_hook(deleted)
            except Exception:
                pass
    return deleted


def run_backup():
    """Coordinated application snapshot. External writers must be stopped.

    SQLite backup API creates each DB snapshot while the application gate is
    exclusive. This is cross-resource consistent only for cooperating app
    writers; not a NAS-wide snapshot or protection from external DB editors.
    Source, image and creation config have a separate release backup contract.
    """
    global _last_result
    import hashlib
    import json
    import sqlite3
    import tempfile
    import uuid
    from pathlib import Path
    from consistency import gate
    from contextlib import nullcontext
    from flask import has_request_context, g
    out = None
    try:
        if not os.path.isdir(DATA_DIR):
            raise ValueError('data 目录不存在')
        os.makedirs(BACKUP_DIR, mode=0o700, exist_ok=True)
        os.chmod(BACKUP_DIR, 0o700)
        stamp = datetime.now().strftime('%Y%m%d_%H%M%S') + '_' + uuid.uuid4().hex
        out = os.path.join(BACKUP_DIR, f'{PREFIX}{stamp}{ENC_SUFFIX}')
        coordination = (nullcontext() if has_request_context() and getattr(g, '_snapshot_exclusive', False)
                        else gate(exclusive=True))
        with coordination, _lock:
            with tempfile.TemporaryDirectory(prefix='.snapshot-', dir=BACKUP_DIR) as staging:
                entries = []
                roots = {'data': DATA_DIR, 'uploads': UPLOADS_DIR, 'reports': REPORTS_DIR}
                for label, root in roots.items():
                    base = Path(root)
                    if not base.is_dir() or base.is_symlink():
                        raise ValueError(f'备份源不存在或不是实际目录: {label}')
                    for directory, dirs, files in os.walk(base, followlinks=False):
                        dirs.sort()
                        files.sort()
                        # Never recurse into our own archive/staging directory.
                        # Never archive our own archives/staging nor orphan analysis
                        # job dirs (they contain symlinks and throwaway DB copies).
                        jobs_dir = os.path.realpath(os.path.join(DATA_DIR, '.analysis-jobs'))
                        dirs[:] = [d for d in dirs
                                   if os.path.realpath(os.path.join(directory, d)) not in (os.path.realpath(BACKUP_DIR), jobs_dir)]
                        if any(Path(directory, d).is_symlink() for d in dirs):
                            raise ValueError('备份拒绝符号链接目录')
                        for name in files:
                            src = Path(directory, name)
                            if src.is_symlink() or not src.is_file():
                                raise ValueError('备份拒绝非普通文件')
                            if src.name in ('.consistency.lock', '.analysis.lock'):
                                continue
                            if src.name.endswith(('-wal', '-shm', '-journal')):
                                main = src.with_name(src.name.rsplit('-', 1)[0])
                                if main.is_file():
                                    with main.open('rb') as f:
                                        if f.read(16) == b'SQLite format 3\x00':
                                            continue
                            rel = Path(label) / src.relative_to(base)
                            dst = Path(staging) / rel
                            dst.parent.mkdir(parents=True, exist_ok=True)
                            with src.open('rb') as f:
                                sqlite = f.read(16) == b'SQLite format 3\x00'
                            if sqlite:
                                from contextlib import closing
                                with closing(sqlite3.connect(src.resolve().as_uri()+'?mode=ro', uri=True)) as source:
                                    with closing(sqlite3.connect(dst)) as target:
                                        source.backup(target)
                                        if target.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
                                            raise ValueError('SQLite 快照完整性失败')
                            else:
                                import shutil
                                shutil.copyfile(src, dst)
                            os.chmod(dst, 0o600)
                            h = hashlib.sha256()
                            with dst.open('rb') as f:
                                for block in iter(lambda: f.read(1024 * 1024), b''):
                                    h.update(block)
                            entries.append({'path': rel.as_posix(), 'size': dst.stat().st_size,
                                            'sha256': h.hexdigest(), 'sqlite_backup_api': sqlite})
                manifest = {
                    'schema': 'poserun-business-backup-v1', 'files': entries,
                    'consistency': 'exclusive_cooperating_app_requests_sqlite_backup_api',
                    'external_writers': 'must_be_stopped; not coordinated by this archive',
                    'included': ['all_recursive_data_including_auth_secret_models_keyframes', 'uploads', 'reports'],
                    'excluded': ['configured_backup_directory_only', 'analysis_job_staging', 'runtime_locks', 'SQLite_sidecars_replaced_by_backup_API',
                                 'application_source', 'container_image', 'container_creation_config', 'host_secrets'],
                    'source_image_recovery': 'separate release source tar + docker image save + private creation config required',
                }
                mp = Path(staging, 'manifest.json')
                mp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
                partial = out + '.partial'
                enc_building = out + '.building'
                verified_plain = None
                try:
                    with tarfile.open(partial, 'w:gz') as t:
                        for entry in entries:
                            t.add(Path(staging, entry['path']), arcname=entry['path'], recursive=False)
                        t.add(mp, arcname='manifest.json', recursive=False)
                    os.chmod(partial, 0o600)
                    with tarfile.open(partial, 'r:gz') as t:
                        assert len(t.getmembers()) == len(entries) + 1
                        for entry in entries:
                            h = hashlib.sha256()
                            with t.extractfile(entry['path']) as f:
                                for block in iter(lambda: f.read(1024*1024), b''):
                                    h.update(block)
                            if h.hexdigest() != entry['sha256']:
                                raise ValueError('归档哈希验证失败')
                    # 整包加密：明文 tar 只在本函数内短暂存在，最终落盘件为信封。
                    encrypt_tar_gz(partial, enc_building)
                    # 回验：信封解密逐字节 = 明文 tar（先验后替换，坏件不入库）。
                    verified_plain = partial + '.reverify'
                    decrypt_tar_gz(enc_building, verified_plain)
                    ha = hashlib.sha256(Path(partial).read_bytes()).hexdigest()
                    hb = hashlib.sha256(Path(verified_plain).read_bytes()).hexdigest()
                    if ha != hb:
                        raise ValueError('信封回验与明文 tar 哈希不一致')
                    os.replace(enc_building, out)
                finally:
                    for tmp in (partial, enc_building, verified_plain):
                        if tmp and os.path.exists(tmp):
                            os.remove(tmp)
        _rotate_backups()  # 成功后滚动保留（超额最旧密件删除＋审计）
        _last_result = {'ok': True, 'file': os.path.basename(out), 'size': os.path.getsize(out),
                        'at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'), 'error': None}
        return True, out
    except Exception as e:
        _last_result = {'ok': False, 'file': None, 'size': 0,
                        'at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'), 'error': str(e)}
        return False, str(e)


def status():
    """最近一次备份结果 + 现有备份列表（双格式兼容，明文件标注 unencrypted）"""
    backups = _list_backups()
    return {
        'last': _last_result,
        'backups': [
            {'file': f, 'size': os.path.getsize(os.path.join(BACKUP_DIR, f)),
             'mtime': datetime.fromtimestamp(
                 os.path.getmtime(os.path.join(BACKUP_DIR, f))
             ).strftime('%Y-%m-%d %H:%M:%S'),
             'encrypted': _is_encrypted(f)}
            for f in backups
        ],
        'keep': KEEP,
        'retention': 'keep_last_%d_encrypted_plaintext_legacy_exempt' % KEEP,
        'scope': 'business_data_uploads_reports_not_source_or_image',
    }


def _newest_fresh_file():
    """BACKUP_DIR 内 mtime 距今 < FRESH_HOURS 的最新备份件；无则 None。"""
    files = _list_backups()
    if not files:
        return None
    newest = max(files, key=lambda f: os.path.getmtime(os.path.join(BACKUP_DIR, f)))
    if time.time() - os.path.getmtime(os.path.join(BACKUP_DIR, newest)) < FRESH_HOURS * 3600:
        return newest
    return None


def start_scheduler():
    """启动后台每日备份线程（幂等）"""
    global _scheduler_started
    if _scheduler_started:
        return

    def _loop():
        while True:
            time.sleep(INTERVAL_SECONDS)
            ok, info = run_backup()
            print(f'[backup] 每日自动备份: {"OK " + info if ok else "FAIL " + info}')
            if audit_hook:
                try:
                    audit_hook(ok, info)
                except Exception:
                    pass

    t = threading.Thread(target=_loop, daemon=True, name='poserun-backup')
    t.start()
    _scheduler_started = True
    print(f'[backup] 每日自动备份已启动（加密件滚动保留最近 {KEEP} 份；明文旧件不自动删，需人工批准清理）')


# 启动时备份：BACKUP_DIR 内已有 <FRESH_HOURS 新鲜件则短路跳过（r56 票A：
# 切流/重启风暴每次启动繁殖 121MB 全量包的根修）；手动 /api/backup 不受此限。
def init_backup():
    fresh = _newest_fresh_file()
    if fresh:
        print(f'[backup] 启动备份: SKIPPED（{FRESH_HOURS:g}h 内已有新鲜备份: {fresh}）')
    else:
        ok, info = run_backup()
        print(f'[backup] 启动备份: {"OK " + info if ok else "FAIL " + info}')
    start_scheduler()


# ---------------------------------------------------------------- 维护 CLI
def verify_package(path):
    """点验单件备份的可恢复性：信封解密（如需）→ tar 打开 → manifest 逐成员 sha256 复核。
    任何不一致抛 ValueError；绝不把解不开的密文当明文继续（fail-closed）。"""
    import hashlib
    import json
    import tempfile
    plain = None
    tmpdir = tempfile.mkdtemp(prefix='.verify-', dir=os.path.dirname(path) or '.')
    try:
        if _is_encrypted(os.path.basename(path)):
            plain = os.path.join(tmpdir, 'plain.tar.gz')
            decrypt_tar_gz(path, plain)
        else:
            plain = path
        with tarfile.open(plain, 'r:gz') as t:
            names = t.getnames()
            if 'manifest.json' not in names:
                raise ValueError('归档缺 manifest.json')
            manifest = json.load(t.extractfile('manifest.json'))
            total = 0
            for entry in manifest['files']:
                h = hashlib.sha256()
                with t.extractfile(entry['path']) as f:
                    for block in iter(lambda: f.read(1024 * 1024), b''):
                        h.update(block)
                if h.hexdigest() != entry['sha256']:
                    raise ValueError(f"成员哈希不符: {entry['path']}")
                total += entry['size']
        return {'file': os.path.basename(path), 'encrypted': _is_encrypted(os.path.basename(path)),
                'members': len(manifest['files']), 'plain_bytes': total}
    finally:
        if tmpdir and os.path.isdir(tmpdir):
            import shutil
            shutil.rmtree(tmpdir, ignore_errors=True)


def _cli():
    import argparse
    ap = argparse.ArgumentParser(prog='backup.py',
                                 description='PoseRun 备份维护 CLI（信封加解密与点验）')
    sub = ap.add_subparsers(dest='cmd', required=True)
    e = sub.add_parser('encrypt', help='明文 tar.gz → 信封 .enc（存量重存用）')
    e.add_argument('src')
    e.add_argument('-o', '--out', default=None)
    d = sub.add_parser('decrypt', help='信封 .enc → 明文 tar.gz（0600，仅落指定路径）')
    d.add_argument('src')
    d.add_argument('-o', '--out', required=True)
    v = sub.add_parser('verify', help='点验单件/目录内全部备份的可恢复性')
    v.add_argument('target', help='.enc 或 .tar.gz 文件，或含备份件的目录')
    args = ap.parse_args()
    if args.cmd == 'encrypt':
        dst = args.out or (args.src if args.src.endswith(SUFFIX) else args.src) + '.enc'
        n = encrypt_tar_gz(args.src, dst)
        print(f'ENCRYPTED {dst} plain_bytes={n}')
    elif args.cmd == 'decrypt':
        n = decrypt_tar_gz(args.src, args.out)
        print(f'DECRYPTED {args.out} bytes={n}')
    else:
        import glob
        if os.path.isdir(args.target):
            targets = sorted(glob.glob(os.path.join(args.target, PREFIX + '*')))
            targets = [p for p in targets
                       if p.endswith(SUFFIX) or p.endswith(ENC_SUFFIX)]
        else:
            targets = [args.target]
        bad = 0
        for p in targets:
            try:
                r = verify_package(p)
                print(f"VERIFY OK {r['file']} encrypted={r['encrypted']} "
                      f"members={r['members']} plain_bytes={r['plain_bytes']}")
            except Exception as exc:
                bad += 1
                print(f'VERIFY FAIL {os.path.basename(p)}: {exc}')
        print(f'VERIFY SUMMARY files={len(targets)} bad={bad}')
        raise SystemExit(1 if bad else 0)


if __name__ == '__main__':
    _cli()
