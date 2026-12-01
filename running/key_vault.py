"""Fernet envelope encryption. OS keyring holds master; fallback file is 0600.
Fallback protects against accidental DB disclosure, NOT full host compromise.
GARMIN_KEY_SECRET accepts a Fernet key and is preferred for portable deployment.
"""
import os
import stat
from pathlib import Path
from typing import Optional
from cryptography.fernet import Fernet, InvalidToken


# 密文自识别前缀：读路径据此区分「本信封密文」与「历史明文」（双读兼容）。
# running_store 的 dual-read / 快照幂等判断共用此常量，避免两处字面量漂移。
ENC_PREFIX = 'enc:v1:'


class KeyVault:
    ENC_PREFIX = ENC_PREFIX

    def __init__(self, directory, use_keyring=True):
        self.directory = Path(directory)
        self.use_keyring = use_keyring
        self.backend = 'uninitialized'

    def _master(self):
        configured = os.environ.get('GARMIN_KEY_SECRET')
        if configured:
            self.backend = 'environment'
            return configured.encode('ascii')
        if self.use_keyring:
            try:
                import keyring
                backend = keyring.get_keyring()
                # Reject plaintext/third-party backends; do not silently trust priority.
                if type(backend).__module__ in ('keyring.backends.macOS','keyring.backends.SecretService','keyring.backends.Windows'):
                    service = 'poserun.garmin.' + str(self.directory.resolve())
                    key = backend.get_password(service,'master')
                    if key is None:
                        key = Fernet.generate_key().decode('ascii')
                        backend.set_password(service,'master',key)
                    self.backend = 'os-keyring'
                    return key.encode('ascii')
            except Exception:
                # No raw keyring exceptions: backend may include credential context.
                self.backend = 'file-fallback'
        self.directory.mkdir(parents=True,exist_ok=True,mode=0o700)
        path = self.directory/'garmin-vault.key'
        try:
            fd = os.open(str(path),os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        except FileExistsError:
            fd = None
        if fd is not None:
            with os.fdopen(fd,'wb') as stream:
                stream.write(Fernet.generate_key())
        # O_NOFOLLOW prevents reading a symlink supplied in place of the master.
        fd = os.open(str(path),os.O_RDONLY|getattr(os,'O_NOFOLLOW',0))
        with os.fdopen(fd,'rb') as stream:
            mode = os.fstat(stream.fileno()).st_mode
            if not stat.S_ISREG(mode) or mode & 0o077:
                raise ValueError('钥匙库主密钥文件必须为普通文件且权限为 600')
            key = stream.read(256)
        self.backend = 'file-fallback'
        return key

    def encrypt(self, secret):
        return Fernet(self._master()).encrypt(secret.encode('ascii')).decode('ascii')

    def decrypt(self, encrypted):
        try:
            return Fernet(self._master()).decrypt(encrypted.encode('ascii')).decode('ascii')
        except (InvalidToken, ValueError):
            raise ValueError('钥匙库不可解密；请恢复主密钥或断开后重新连接') from None

    def encrypt_text(self, plaintext: str) -> str:
        """字段级加密：UTF-8 明文 → enc:v1:<Fernet token>。
        密钥轮换说明：enc:v1 前缀是版本标记，未来轮换到 v2 时新旧版本共存，
        decrypt_text 同时兼容 v1 解密和新版解密；错误或密钥丢失时 fail-closed。
        主密钥目录由调用方决定——必须是持久卷（见 RunningStore._vault）。"""
        token = Fernet(self._master()).encrypt(plaintext.encode('utf-8'))
        return ENC_PREFIX + token.decode('ascii')

    def decrypt_text(self, ciphertext):
        """双读：enc:v1: 密文解密；无前缀或 None 原样返回（历史明文兼容）。
        解密失败（密钥缺失/InvalidToken/篡改）→ 明确 ValueError，绝不返回密文或伪造明文。"""
        if ciphertext is None:
            return None
        if not ciphertext.startswith(ENC_PREFIX):
            return ciphertext  # 历史明文，直接返回
        token = ciphertext[len(ENC_PREFIX):]
        try:
            return Fernet(self._master()).decrypt(token.encode('ascii')).decode('utf-8')
        except (InvalidToken, ValueError):
            raise ValueError('无法解密，请恢复主密钥') from None
