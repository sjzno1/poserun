"""r30：PAGE_PREF_OWNER_HINT_ENABLED 旗标门控测试。

关态（默认）：/api/* 全链路响应无 running_page_owner Set-Cookie。
开态：有 Set-Cookie，且 cookie 值不可解出真实 user id（尝试 itsdangerous 解签断言失败）。

使用 running.preview.create_app 完整引导（含 AuthManager.attach），
与生产/预览启动路径一致。
"""
import base64
import json
import os
import sys

import pytest

# 确保无旗标环境变量（关态测试的干净前提）
for f in ('PAGE_PREF_OWNER_HINT_ENABLED', 'ZONES_ENABLED', 'TRACK_MAP_ENABLED',
          'TRAINING_PLAN_ENABLED', 'SAVED_ROUTES_ENABLED', 'LAP_HYGIENE_ENABLED'):
    os.environ.pop(f, None)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from running.preview import create_app  # noqa: E402


def _cookie_names(response):
    """提取响应中所有 Set-Cookie 的 cookie 名。"""
    names = []
    for sc in response.headers.getlist('Set-Cookie'):
        names.append(sc.split('=', 1)[0])
    return names


def _make_app(tmp_path, flag_on=False):
    """完整 preview 引导。flag_on=True 时先设环境变量再 create_app。"""
    if flag_on:
        os.environ['PAGE_PREF_OWNER_HINT_ENABLED'] = '1'
    try:
        app = create_app(str(tmp_path))
    finally:
        os.environ.pop('PAGE_PREF_OWNER_HINT_ENABLED', None)
    return app


def _register_and_token(app, username='hint-test'):
    auth = app.extensions['poserun_auth']
    user, err = auth.register_user(username, 'Test-Pw-89!', '提示测试')
    assert err is None, 'register failed: %s' % err
    return auth.create_token(user), user['id']


class TestFlagOff:
    """PAGE_PREF_OWNER_HINT_ENABLED 默认关（不设置环境变量）。"""

    def test_flag_default_off(self, tmp_path):
        app = _make_app(tmp_path)
        assert app.config['PAGE_PREF_OWNER_HINT_ENABLED'] is False

    def test_no_set_cookie_on_api_get(self, tmp_path):
        app = _make_app(tmp_path)
        tok, uid = _register_and_token(app)
        c = app.test_client()
        r = c.get('/api/running/activities', headers={'Authorization': 'Bearer ' + tok})
        assert r.status_code == 200
        assert 'running_page_owner' not in _cookie_names(r), \
            'unexpected Set-Cookie: %s' % r.headers.getlist('Set-Cookie')

    def test_no_set_cookie_on_logout(self, tmp_path):
        app = _make_app(tmp_path)
        c = app.test_client()
        r = c.post('/api/auth/logout')
        assert 'running_page_owner' not in _cookie_names(r), \
            'unexpected Set-Cookie: %s' % r.headers.getlist('Set-Cookie')

    def test_no_set_cookie_on_any_api(self, tmp_path):
        app = _make_app(tmp_path)
        tok, uid = _register_and_token(app)
        c = app.test_client()
        h = {'Authorization': 'Bearer ' + tok}
        for path in ('/api/health', '/api/running/activities', '/api/running/dashboard'):
            r = c.get(path, headers=h)
            assert 'running_page_owner' not in _cookie_names(r), \
                '%s: %s' % (path, r.headers.getlist('Set-Cookie'))


class TestFlagOn:
    """PAGE_PREF_OWNER_HINT_ENABLED=1：有 Set-Cookie，且值不可解出 uid。"""

    def test_set_cookie_present_on_api_get(self, tmp_path):
        app = _make_app(tmp_path, flag_on=True)
        assert app.config['PAGE_PREF_OWNER_HINT_ENABLED'] is True
        tok, uid = _register_and_token(app)
        c = app.test_client()
        r = c.get('/api/running/activities', headers={'Authorization': 'Bearer ' + tok})
        assert r.status_code == 200
        cookies = _cookie_names(r)
        assert 'running_page_owner' in cookies, \
            'Set-Cookie headers: %s' % r.headers.getlist('Set-Cookie')

    def test_cookie_value_not_decodable_to_uid(self, tmp_path):
        """cookie 值不可通过 itsdangerous 或 base64 解出真实 user id。"""
        app = _make_app(tmp_path, flag_on=True)
        tok, uid = _register_and_token(app)
        c = app.test_client()
        r = c.get('/api/running/activities', headers={'Authorization': 'Bearer ' + tok})
        sc = [h for h in r.headers.getlist('Set-Cookie') if h.startswith('running_page_owner=')]
        assert sc, 'no running_page_owner cookie found'
        value = sc[0].split('=', 1)[1].split(';', 1)[0]

        # 尝试 1：itsdangerous URLSafeSerializer 解签（旧格式）
        from itsdangerous import URLSafeSerializer, BadSignature
        auth = app.extensions['poserun_auth']
        hint = URLSafeSerializer(auth._secret, salt='running-page-preference-v1')
        decoded = None
        try:
            decoded = hint.loads(value)
        except BadSignature:
            pass  # 解签失败＝不可解，符合预期
        assert decoded != uid, 'cookie value decodes to real uid=%r' % decoded

        # 尝试 2：直接 base64 解码看是否含整数 uid
        try:
            pad = '=' * (-len(value) % 4)
            raw = base64.urlsafe_b64decode(value + pad)
            text = raw.decode('ascii')
            decoded2 = json.loads(text)
            assert decoded2 != uid, 'cookie value base64-decodes to real uid=%r' % decoded2
        except (ValueError, json.JSONDecodeError, UnicodeDecodeError):
            pass  # 解码失败＝不可解，符合预期

    def test_cookie_has_secure_flag(self, tmp_path):
        app = _make_app(tmp_path, flag_on=True)
        tok, uid = _register_and_token(app)
        c = app.test_client()
        r = c.get('/api/running/activities', headers={'Authorization': 'Bearer ' + tok})
        sc = [h for h in r.headers.getlist('Set-Cookie') if h.startswith('running_page_owner=')]
        assert sc, 'no running_page_owner cookie'
        assert 'Secure' in sc[0], 'missing Secure flag: %s' % sc[0]

    def test_cookie_has_httponly_strict(self, tmp_path):
        app = _make_app(tmp_path, flag_on=True)
        tok, uid = _register_and_token(app)
        c = app.test_client()
        r = c.get('/api/running/activities', headers={'Authorization': 'Bearer ' + tok})
        sc = [h for h in r.headers.getlist('Set-Cookie') if h.startswith('running_page_owner=')]
        assert sc
        assert 'HttpOnly' in sc[0], 'missing HttpOnly: %s' % sc[0]
        assert 'SameSite=Strict' in sc[0], 'missing SameSite=Strict: %s' % sc[0]

    def test_cookie_has_max_age(self, tmp_path):
        app = _make_app(tmp_path, flag_on=True)
        tok, uid = _register_and_token(app)
        c = app.test_client()
        r = c.get('/api/running/activities', headers={'Authorization': 'Bearer ' + tok})
        sc = [h for h in r.headers.getlist('Set-Cookie') if h.startswith('running_page_owner=')]
        assert sc
        assert 'Max-Age=' in sc[0], 'missing Max-Age: %s' % sc[0]

    def test_logout_deletes_cookie(self, tmp_path):
        app = _make_app(tmp_path, flag_on=True)
        tok, uid = _register_and_token(app)
        c = app.test_client()
        h = {'Authorization': 'Bearer ' + tok}
        # 先获取 cookie
        r = c.get('/api/running/activities', headers=h)
        assert 'running_page_owner' in _cookie_names(r)
        # logout 应删除
        r2 = c.post('/api/auth/logout', headers=h)
        sc = [hh for hh in r2.headers.getlist('Set-Cookie') if hh.startswith('running_page_owner=')]
        assert sc, 'logout should send delete cookie'
        assert 'Max-Age=0' in sc[0] or 'Expires=Thu, 01 Jan 1970' in sc[0]
