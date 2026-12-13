"""字段级加密测试：journal.private_notes 静态加密。
所有测试以 FIELD_ENCRYPTION_ENABLED 旗标控制；关闭时零行为变化。
"""
import json
import os
import re
import sqlite3
import pytest
from cryptography.fernet import Fernet, InvalidToken

import running.key_vault as kv
import running.running_store as running_store
from running.running_store import RunningStore, FIELD_ENCRYPTION_ENABLED as _flag_module

# ── helpers ──────────────────────────────────────────────────────────

def _key_vault():
    """创建指向临时目录的 KeyVault，使用环境变量注入合成密钥。"""
    os.environ['GARMIN_KEY_SECRET'] = Fernet.generate_key().decode('ascii')
    vault = kv.KeyVault('.')
    return vault


def _clean_module_flag():
    """确保测试开始时旗标为默认值 False。"""
    running_store.FIELD_ENCRYPTION_ENABLED = False
    running_store.FIELD_ENCRYPTION_USE_KEYRING = True


@pytest.fixture(autouse=True)
def reset_flag(tmp_path, monkeypatch):
    # 所有测试统一切到「钥匙环关闭」＋独立工作目录：主密钥回退文件落在各测试自己的
    # tmp 目录（见 RunningStore._vault），不写真实钥匙环、也不污染仓库 CWD。
    monkeypatch.chdir(tmp_path)
    running_store.FIELD_ENCRYPTION_USE_KEYRING = False
    _clean_module_flag()
    running_store.FIELD_ENCRYPTION_ENABLED = False
    yield
    _clean_module_flag()
    os.environ.pop('GARMIN_KEY_SECRET', None)


@pytest.fixture
def store(tmp_path):
    db = tmp_path / 'test.db'
    return RunningStore(db)


@pytest.fixture
def store_enc(tmp_path):
    """FLAG=ON 的 store，用于加密测试。"""
    running_store.FIELD_ENCRYPTION_ENABLED = True
    db = tmp_path / 'test_enc.db'
    return RunningStore(db)


# ── 1. 往返：写→读 ───────────────────────────────────────────────────

def test_roundtrip_encrypt_decrypt(store_enc):
    """开启加密后写入 private_notes，读回时自动解密为明文。"""
    j = store_enc.add_journal(1, dict(entry_date='2026-11-20', body='测试',
                                       private_notes='我的秘密笔记 contains 中文'))
    assert j['private_notes'] == '我的秘密笔记 contains 中文'
    # 再通过 detail 路径读
    detail = store_enc.journal(1, j['id'])
    assert detail['private_notes'] == '我的秘密笔记 contains 中文'


def test_roundtrip_none_private_notes(store_enc):
    """加密开启时 private_notes=None 保持 None。"""
    j = store_enc.add_journal(1, dict(entry_date='2026-11-21', body='测试'))
    assert j['private_notes'] is None
    detail = store_enc.journal(1, j['id'])
    assert detail['private_notes'] is None


def test_update_private_notes_roundtrip(store_enc):
    """更新 private_notes：写入加密，读回解密。"""
    j = store_enc.add_journal(1, dict(entry_date='2026-11-22', body='测试',
                                       private_notes='原始备注'))
    assert j['private_notes'] == '原始备注'

    updated = store_enc.update_journal(1, j['id'], dict(private_notes='更新后的备注'))
    assert updated['private_notes'] == '更新后的备注'

    detail = store_enc.journal(1, j['id'])
    assert detail['private_notes'] == '更新后的备注'


def test_update_set_private_notes_to_none(store_enc):
    """更新 private_notes 为 None。"""
    j = store_enc.add_journal(1, dict(entry_date='2026-11-23', body='测试',
                                       private_notes='将被清除'))
    updated = store_enc.update_journal(1, j['id'], dict(private_notes=None))
    assert updated['private_notes'] is None


# ── 2. 历史明文 dual-read ─────────────────────────────────────────────

def test_dual_read_plaintext_history(store_enc):
    """加密开启后，仍能正确读取历史上以明文存储的 private_notes。"""
    # 先以 FLAG=OFF 写入明文
    running_store.FIELD_ENCRYPTION_ENABLED = False
    j = store_enc.add_journal(1, dict(entry_date='2026-11-24', body='测试',
                                       private_notes='历史明文数据'))
    assert j['private_notes'] == '历史明文数据'

    # 验证磁盘上确实是明文（无 enc:v1: 前缀）
    _assert_raw_value(store_enc.path, j['id'], '历史明文数据')

    # 开启加密后重读：应仍然返回明文（dual-read）
    running_store.FIELD_ENCRYPTION_ENABLED = True
    detail = store_enc.journal(1, j['id'])
    assert detail['private_notes'] == '历史明文数据'


def test_mixed_plaintext_and_encrypted(store_enc):
    """同一库中同时存在明文和密文记录的 dual-read。"""
    # 明文记录
    running_store.FIELD_ENCRYPTION_ENABLED = False
    j1 = store_enc.add_journal(1, dict(entry_date='2026-11-25', body='测试1',
                                        private_notes='明文1'))

    # 密文记录
    running_store.FIELD_ENCRYPTION_ENABLED = True
    j2 = store_enc.add_journal(1, dict(entry_date='2026-11-26', body='测试2',
                                        private_notes='密文2'))

    # 都能正确读取
    assert store_enc.journal(1, j1['id'])['private_notes'] == '明文1'
    assert store_enc.journal(1, j2['id'])['private_notes'] == '密文2'


# ── 3. 旗标关闭零变化 ────────────────────────────────────────────────

def test_flag_off_no_encryption(store):
    """旗标关闭时 private_notes 原样存储，不加前缀。"""
    secret = '不应该被加密的明文'
    j = store.add_journal(1, dict(entry_date='2026-11-27', body='测试',
                                   private_notes=secret))
    assert j['private_notes'] == secret

    # 磁盘上直接是明文
    _assert_raw_value(store.path, j['id'], secret)


def test_flag_off_roundtrip_unchanged(store):
    """旗标关闭：写入→读取完全一致（逐字节验证）。"""
    secret = '含中文的私密备注数据'
    j = store.add_journal(1, dict(entry_date='2026-11-28', body='测试',
                                   private_notes=secret))
    assert j['private_notes'] == secret
    detail = store.journal(1, j['id'])
    assert detail['private_notes'] == secret
    # 磁盘字节精确匹配原始明文
    _assert_raw_value(store.path, j['id'], secret)


def test_flag_off_list_projection_unchanged(store):
    """旗标关闭时列表投影行为不变：private_notes 不在返回结果中。"""
    j = store.add_journal(1, dict(entry_date='2026-11-29', body='测试',
                                   private_notes='私密内容'))
    rows = store.journal_list(1)
    assert len(rows) == 1
    assert 'private_notes' not in rows[0]
    assert rows[0]['has_private_notes'] == 1


def test_flag_off_public_journal_unchanged(store):
    """旗标关闭时 public_journal 仍剥离 private_notes。"""
    from running.running_store import public_journal
    j = store.add_journal(1, dict(entry_date='2026-11-30', body='测试',
                                   private_notes='不应暴露'))
    pub = public_journal(j)
    assert 'private_notes' not in pub
    assert pub['body'] == '测试'


# ── 4. InvalidToken / 解密失败 fail-closed ─────────────────────────────

def test_invalid_token_fail_closed(store_enc):
    """密文被篡改后解密应抛出明确错误，绝不返回密文或伪造明文。"""
    j = store_enc.add_journal(1, dict(entry_date='2026-12-01', body='测试',
                                       private_notes='正常内容'))

    # 直接篡改数据库中的密文
    conn = sqlite3.connect(str(store_enc.path))
    cur = conn.execute('SELECT private_notes FROM journal WHERE id=?', (j['id'],))
    raw = cur.fetchone()[0]
    assert raw.startswith('enc:v1:')

    # 修改密文的最后几个字符（破坏 base64/Fernet 结构）
    tampered = raw[:-4] + 'XXXX'
    conn.execute('UPDATE journal SET private_notes=? WHERE id=?', (tampered, j['id']))
    conn.commit()
    conn.close()

    # 尝试读取应抛出明确错误
    with pytest.raises(ValueError, match='无法解密'):
        store_enc.journal(1, j['id'])


def test_key_missing_fail_closed(tmp_path):
    """密钥缺失时解密应抛出明确错误。"""
    running_store.FIELD_ENCRYPTION_ENABLED = True
    os.environ['GARMIN_KEY_SECRET'] = Fernet.generate_key().decode('ascii')

    db = tmp_path / 'keyless.db'
    store_a = RunningStore(db)
    j = store_a.add_journal(1, dict(entry_date='2026-12-02', body='测试',
                                     private_notes='加密内容'))

    # 删除密钥，用新的 store 实例读取
    del os.environ['GARMIN_KEY_SECRET']
    # 清除 file-fallback 缓存：确保不会从磁盘读到旧的 key
    # KeyVault 每次用新实例时重新解析密钥源
    running_store.FIELD_ENCRYPTION_ENABLED = True
    store_b = RunningStore(db)
    with pytest.raises(ValueError, match='无法解密'):
        store_b.journal(1, j['id'])


# ── 5. owner 隔离 ─────────────────────────────────────────────────────

def test_owner_isolation_with_encryption(store_enc):
    """加密开启后 owner 隔离不变：甲不能读乙的 private_notes。"""
    ja = store_enc.add_journal(11, dict(entry_date='2026-12-03', body='甲',
                                         private_notes='甲的加密备注'))
    jb = store_enc.add_journal(22, dict(entry_date='2026-12-03', body='乙',
                                         private_notes='乙的加密备注'))

    # 甲读自己的：解密成功
    assert store_enc.journal(11, ja['id'])['private_notes'] == '甲的加密备注'

    # 甲尝试读乙的细节：返回 None（owner 不匹配）
    assert store_enc.journal(11, jb['id']) is None

    # 乙读甲的同理
    assert store_enc.journal(22, ja['id']) is None
    assert store_enc.journal(22, jb['id'])['private_notes'] == '乙的加密备注'


# ── 6. 导出/分享投影不含私密字段 ──────────────────────────────────────

def test_list_projection_excludes_private_notes(store_enc):
    """列表/聚合投影：加密开启后仍然不返回 private_notes（SQL 层隔离不变）。"""
    store_enc.add_journal(1, dict(entry_date='2026-12-04', body='测试',
                                   private_notes='加密私密内容'))
    rows = store_enc.journal_list(1)
    assert len(rows) == 1
    assert 'private_notes' not in rows[0]
    assert rows[0]['has_private_notes'] == 1


def test_public_journal_excludes_private_notes(store_enc):
    """public_journal 投影：加密开启后仍然剥离 private_notes。"""
    from running.running_store import public_journal
    j = store_enc.add_journal(1, dict(entry_date='2026-12-05', body='测试',
                                       private_notes='加密内容'))
    pub = public_journal(j)
    assert 'private_notes' not in pub
    assert pub['body'] == '测试'


# ── 7. 磁盘密文验证 ───────────────────────────────────────────────────

def test_disk_bytes_no_plaintext(store_enc):
    """加密开启后，SQLite 磁盘文件中的 private_notes 字节不再包含明文。"""
    secret = '我的中文私密备注123ABC'
    j = store_enc.add_journal(1, dict(entry_date='2026-12-06', body='测试',
                                       private_notes=secret))

    raw = _read_raw_private_notes(store_enc.path, j['id'])

    # 密文以 enc:v1: 开头
    assert raw.startswith('enc:v1:'), f'磁盘值不以 enc:v1: 开头: {raw[:50]}'

    # 明文不出现在磁盘字节中
    assert secret not in raw, f'明文 {secret!r} 出现在磁盘值 {raw[:80]!r} 中'
    # 也不能以任意子串形式意外泄露（至少前 20 字符不在其中）
    assert secret[:20] not in raw


def test_disk_bytes_is_valid_fernet(store_enc):
    """磁盘上的密文是合法 Fernet token，可用 Fernet 直接解密。"""
    secret = 'Fernet 兼容性测试'
    j = store_enc.add_journal(1, dict(entry_date='2026-12-07', body='测试',
                                       private_notes=secret))

    raw = _read_raw_private_notes(store_enc.path, j['id'])
    token = raw[len('enc:v1:'):]

    # 用 Fernet 直接解密确认格式正确（必须用本 store 自己的密钥库：主密钥目录已
    # 绑定到数据库所在目录，不再依赖进程 CWD）
    f = store_enc._vault()
    decrypted = Fernet(f._master()).decrypt(token.encode('ascii')).decode('utf-8')
    assert decrypted == secret


def test_disk_bytes_plaintext_when_flag_off(store):
    """旗标关闭时，磁盘上确实是明文（无前缀，逐字节等于原始明文）。"""
    secret = '明文存储验证'
    j = store.add_journal(1, dict(entry_date='2026-12-08', body='测试',
                                   private_notes=secret))
    raw = _read_raw_private_notes(store.path, j['id'])
    assert raw == secret, f'期望明文 "{secret}"，实际磁盘值 "{raw}"'


# ── helpers ──────────────────────────────────────────────────────────

def _read_raw_prior_json(db_path, rev_id):
    """直接读 journal_revisions 表中的 prior_json 原始值（绕过 store 的解密）。"""
    conn = sqlite3.connect(str(db_path))
    row = conn.execute('SELECT prior_json FROM journal_revisions WHERE id=?', (rev_id,)).fetchone()
    conn.close()
    return row[0] if row else None


def _read_raw_private_notes(db_path, jid):
    """直接读 SQLite 文件中的 private_notes 原始字节。"""
    conn = sqlite3.connect(str(db_path))
    cur = conn.execute('SELECT private_notes FROM journal WHERE id=?', (jid,))
    row = cur.fetchone()
    conn.close()
    return row[0] if row else None


def _assert_raw_value(db_path, jid, expected):
    """断言磁盘上 private_notes 的原始值等于期望值。"""
    actual = _read_raw_private_notes(db_path, jid)
    assert actual == expected, f'磁盘值 "{actual}" ≠ 期望 "{expected}"'

# ── 8. 主密钥持久化位置（主控复核补测：CWD 密钥文件会随镜像重建丢失）──────────

def test_vault_keyfile_in_db_dir_not_cwd(tmp_path, monkeypatch):
    """无 env 密钥时，主密钥回退文件必须落在数据库所在目录下的 field-vault/，
    而不是进程 CWD——生产容器 CWD 随镜像重建，密钥丢失等于私密备注永久不可读。"""
    monkeypatch.delenv('GARMIN_KEY_SECRET', raising=False)
    running_store.FIELD_ENCRYPTION_ENABLED = True
    data_dir = tmp_path / 'persistent-volume'      # 模拟 bind 挂载的持久卷
    cwd = tmp_path / 'app-cwd'                     # 模拟容器工作目录
    cwd.mkdir()
    monkeypatch.chdir(cwd)

    store = RunningStore(data_dir / 'running.db')
    secret = '密钥落点验证-SENTINEL-K1'
    j = store.add_journal(1, dict(entry_date='2026-12-10', body='测试', private_notes=secret))
    assert store.journal(1, j['id'])['private_notes'] == secret

    keyfile = data_dir / running_store.FIELD_VAULT_SUBDIR / 'garmin-vault.key'
    assert keyfile.exists(), '主密钥未落在数据库目录：' + str(keyfile)
    assert list(cwd.iterdir()) == [], '进程 CWD 被写入了文件：' + str([p.name for p in cwd.iterdir()])


def test_new_store_instance_same_dir_reuses_key(tmp_path, monkeypatch):
    """同一数据目录重建 RunningStore 实例必须复用同一主密钥（重启后可解密历史数据）。"""
    monkeypatch.delenv('GARMIN_KEY_SECRET', raising=False)
    running_store.FIELD_ENCRYPTION_ENABLED = True
    db = tmp_path / 'restart.db'
    secret = '跨实例密钥一致性-SENTINEL-K2'
    j = RunningStore(db).add_journal(1, dict(entry_date='2026-12-11', body='测试', private_notes=secret))
    assert RunningStore(db).journal(1, j['id'])['private_notes'] == secret


def test_different_data_dirs_have_independent_keys(tmp_path, monkeypatch):
    """不同数据目录 = 不同主密钥：一份库的密钥解不开另一份库的密文（fail-closed）。"""
    monkeypatch.delenv('GARMIN_KEY_SECRET', raising=False)
    running_store.FIELD_ENCRYPTION_ENABLED = True
    a_dir, b_dir = tmp_path / 'a', tmp_path / 'b'
    secret = '跨库密钥隔离-SENTINEL-K3'
    ja = RunningStore(a_dir / 'running.db').add_journal(
        1, dict(entry_date='2026-12-12', body='测试', private_notes=secret))
    raw = _read_raw_private_notes(a_dir / 'running.db', ja['id'])
    with pytest.raises(ValueError, match='无法解密'):
        RunningStore(b_dir / 'running.db')._decrypt_if_needed(raw)


# ── 9. 修订快照（journal_revisions.prior_json）不留明文 ────────────────────────

def test_snapshot_ciphertext_and_read_decrypt(store_enc):
    """旗标开启后更新：快照内 private_notes 为密文，本人读修订历史得到明文。"""
    j = store_enc.add_journal(1, dict(entry_date='2026-12-13', body='v1', private_notes='快照秘密-S1'))
    store_enc.update_journal(1, j['id'], dict(private_notes='快照秘密-S2'))

    rows = store_enc.journal_revisions(1, j['id'])
    assert len(rows) == 1
    prior = json.loads(rows[0]['prior_json'])
    assert prior['private_notes'] == '快照秘密-S1'      # 本人读路径解密回明文
    # 磁盘真实字节里快照必须是密文
    raw = _read_raw_prior_json(store_enc.path, rows[0]['id'])
    assert 'enc:v1:' in raw, '磁盘快照未加密'
    assert '快照秘密-S1' not in raw, '明文出现在磁盘快照中'


def test_snapshot_legacy_plaintext_upgraded_on_flag_on(tmp_path, monkeypatch):
    """历史明文行 → 旗标开启后首次更正：活行与快照都必须加密，磁盘不再含该明文。"""
    monkeypatch.delenv('GARMIN_KEY_SECRET', raising=False)
    db = tmp_path / 'legacy.db'
    running_store.FIELD_ENCRYPTION_ENABLED = False
    store = RunningStore(db)
    secret = '开关前写入的明文-S3'
    j = store.add_journal(1, dict(entry_date='2026-12-14', body='v1', private_notes=secret))

    running_store.FIELD_ENCRYPTION_ENABLED = True
    store.update_journal(1, j['id'], dict(private_notes='开关后新值-S3b'))

    rows = store.journal_revisions(1, j['id'])
    assert secret not in json.loads(rows[0]['prior_json'])
    blob = db.read_bytes()
    assert secret.encode('utf-8') not in blob, '明文仍残留在库文件字节中（快照未加密）'


def test_snapshot_encrypt_idempotent(store_enc):
    """已是密文的值再进快照不得二次加密（否则本人读回是密文，属数据损坏）。"""
    j = store_enc.add_journal(1, dict(entry_date='2026-12-15', body='v1', private_notes='二次加密检查-S4'))
    for i in range(3):
        store_enc.update_journal(1, j['id'], dict(private_notes='二次加密检查-S4-%d' % i))
    for r in store_enc.journal_revisions(1, j['id']):
        pn = json.loads(r['prior_json'])['private_notes']
        assert not pn.startswith('enc:v1:'), '快照出现二次加密：' + pn[:24]
    assert store_enc.journal(1, j['id'])['private_notes'] == '二次加密检查-S4-2'


def test_flag_off_snapshot_unchanged(store, tmp_path):
    """旗标关闭时快照行为逐字节不变：prior_json 存原始明文，读回一致。"""
    secret = '旗标关快照原样-S5'
    j = store.add_journal(1, dict(entry_date='2026-12-16', body='v1', private_notes=secret))
    store.update_journal(1, j['id'], dict(private_notes='v2'))
    rows = store.journal_revisions(1, j['id'])
    assert json.loads(rows[0]['prior_json'])['private_notes'] == secret


# ── 10. 全库字节扫描：开启后明文彻底不落盘 ─────────────────────────────────────

def test_whole_db_file_has_no_plaintext(store_enc):
    """整库文件字节扫描：开启旗标后写入的私密备注明文不出现在任何位置。"""
    secret = '全库扫描-S6-绝密中文备注'
    j = store_enc.add_journal(1, dict(entry_date='2026-12-17', body='正文不含秘密', private_notes=secret))
    store_enc.update_journal(1, j['id'], dict(private_notes=secret + '-改'))
    store_enc.journal_revisions(1, j['id'])
    blob = store_enc.path.read_bytes()
    assert secret.encode('utf-8') not in blob
    assert (secret + '-改').encode('utf-8') not in blob
    # 而本人读路径仍可正常解密（证明不是「写丢了」）
    assert store_enc.journal(1, j['id'])['private_notes'] == secret + '-改'

# ── 11. 存量迁移工具（scripts/migrate_encrypt_journal.py，r54 票 A）───────────────
# 三态里「on＋存量迁移」一条：干跑零写入、apply 幂等＋读一致、vacuum 清残留、
# 换密钥 fail-closed。off（第 3 节）与 on 新写（第 1/9 节）由既有 26 例覆盖。

def _load_migrator():
    """按文件路径加载仓库内迁移脚本（scripts/ 不在包路径上，与生产调用方式一致）。"""
    import importlib.util
    from pathlib import Path as _P
    root = _P(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location(
        'migrate_encrypt_journal', root / 'scripts' / 'migrate_encrypt_journal.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _seed_legacy(tmp_path):
    """旗标关闭态经真实代码路径写入存量：2 行有私记（含 JSON 转义字符）、1 行无私记、
    1 条修订快照（明文）。返回 (db, 活行id, 转义行id, 快照迁移前明文, 活行迁移前明文)。"""
    os.environ['GARMIN_KEY_SECRET'] = Fernet.generate_key().decode('ascii')
    running_store.FIELD_ENCRYPTION_ENABLED = False
    db = tmp_path / 'legacy.db'
    store = RunningStore(db)
    j1 = store.add_journal(1, dict(entry_date='2026-12-18', body='v1',
                                   private_notes='存量明文-A-中文'))
    j2 = store.add_journal(1, dict(entry_date='2026-12-19', body='v2',
                                   private_notes='存量"引号\\反斜杠"B'))
    store.add_journal(1, dict(entry_date='2026-12-20', body='无私记行'))
    snapshot_plain = j1['private_notes']
    store.update_journal(1, j1['id'], dict(private_notes='迁移前活值-A'))
    return db, j1['id'], j2['id'], snapshot_plain, '迁移前活值-A'


def test_migrate_dry_run_zero_write(tmp_path):
    """干跑＝默认模式：报告计数精确，库文件逐字节不变，且不得创建 field-vault 目录。"""
    import hashlib
    db, jid1, jid2, _, _ = _seed_legacy(tmp_path)
    sha_before = hashlib.sha256(db.read_bytes()).hexdigest()
    log = []
    summary = _load_migrator().migrate(db, apply=False, out=log.append)
    assert hashlib.sha256(db.read_bytes()).hexdigest() == sha_before
    assert not (tmp_path / running_store.FIELD_VAULT_SUBDIR).exists()
    assert summary['journal_total'] == 3 and summary['journal_plain'] == 2
    assert summary['journal_empty'] == 1 and summary['journal_encrypted'] == 0
    assert summary['rev_total'] == 1 and summary['rev_plain'] == 1
    assert summary['pending_total'] == 3 and summary['mode'] == 'dry-run'
    assert summary['key_backend'] == 'environment' and summary['key_roundtrip'] is True


def test_migrate_apply_idempotent_and_read_identical(tmp_path):
    """apply：磁盘全密文、本人读路径逐字节还原、幂等重跑零变化、备份 0600 存在。"""
    db, jid1, jid2, snapshot_plain, live_plain = _seed_legacy(tmp_path)
    mig = _load_migrator()
    summary = mig.migrate(db, apply=True, out=[].append)
    assert summary['rescan_pending'] == 0 and summary['readback_mismatch'] == []
    assert summary['fail_closed'] is True
    assert os.access(summary['backup'], os.R_OK)
    assert re.fullmatch(r'legacy\.db\.bak-enc-\d{10}',
                        os.path.basename(summary['backup']))
    import stat
    assert stat.S_IMODE(os.stat(summary['backup']).st_mode) == 0o600
    # 磁盘原始值：两行活值都是密文，且不再等于迁移前明文（转义行专门覆盖）。
    assert _read_raw_private_notes(db, jid1).startswith('enc:v1:')
    raw2 = _read_raw_private_notes(db, jid2)
    assert raw2.startswith('enc:v1:') and '存量"引号\\反斜杠"B' not in raw2
    # 产品真实读路径（flag ON 双读）：活行与快照逐字节还原。
    running_store.FIELD_ENCRYPTION_ENABLED = True
    store = RunningStore(db)
    assert store.journal(1, jid1)['private_notes'] == live_plain
    assert store.journal(1, jid2)['private_notes'] == '存量"引号\\反斜杠"B'
    revs = store.journal_revisions(1, jid1)
    assert json.loads(revs[0]['prior_json'])['private_notes'] == snapshot_plain
    # 幂等：重跑 apply 后扫描 pending=0，且各行密文字节保持第一次的形态（不二次加密）。
    first = _read_raw_private_notes(db, jid1)
    summary2 = mig.migrate(db, apply=True, out=[].append)
    assert summary2['journal_plain'] == 0 and summary2['rev_plain'] == 0
    assert summary2['journal_encrypted'] == 2 and summary2['rev_encrypted'] == 1
    assert _read_raw_private_notes(db, jid1) == first
    assert store.journal(1, jid1)['private_notes'] == live_plain


def test_migrate_vacuum_clears_free_page_plaintext(tmp_path):
    """--vacuum：库文件级扫描的迁移前明文残留必须归零，且读回仍逐字节一致。"""
    db, jid1, jid2, snapshot_plain, live_plain = _seed_legacy(tmp_path)
    summary = _load_migrator().migrate(db, apply=True, vacuum=True, out=[].append)
    assert summary['residue_after_vacuum'] == 0
    blob = db.read_bytes()
    for plain in ('存量明文-A-中文', '迁移前活值-A', '存量"引号\\反斜杠"B'):
        assert json.dumps(plain, ensure_ascii=False).encode('utf-8') not in blob
        assert plain.encode('utf-8') not in blob
    running_store.FIELD_ENCRYPTION_ENABLED = True
    store = RunningStore(db)
    assert store.journal(1, jid1)['private_notes'] == live_plain
    assert json.loads(store.journal_revisions(1, jid1)[0]['prior_json']
                      )['private_notes'] == snapshot_plain


def test_migrate_wrong_key_fail_closed(tmp_path):
    """迁移后换密钥：产品读路径必须抛错（fail-closed），绝不吐密文当明文。"""
    db, jid1, _, _, _ = _seed_legacy(tmp_path)
    _load_migrator().migrate(db, apply=True, out=[].append)
    os.environ['GARMIN_KEY_SECRET'] = Fernet.generate_key().decode('ascii')
    running_store.FIELD_ENCRYPTION_ENABLED = True
    store = RunningStore(db)
    with pytest.raises(ValueError, match='无法解密'):
        store.journal(1, jid1)
    with pytest.raises(ValueError, match='无法解密'):
        store.journal_revisions(1, jid1)
