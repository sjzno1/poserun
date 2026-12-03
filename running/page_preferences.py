"""Display-only cookie for page navigations, which lack the API bearer.

r30 加固（PAGE_PREF_OWNER_HINT_ENABLED 门控，默认关＝本模块不注册，零行为变化）：
- cookie 值改为不透明 HMAC 句柄（hmac-sha256 前 16 字节 base64url），不可解出 user id；
- secure=True 恒定（生产经 Caddy HTTPS 反代，app.py 未挂 ProxyFix → is_secure 恒 False，
  故不依赖 request.is_secure，直接恒定 True；本地 HTTP 开发环境不启用此旗标）；
- 显式 max_age=30 天（cookie 仅为页面导航的 owner 提示，非认证凭证；30 天覆盖典型
  使用周期，过期后页面退化为匿名视图，无数据损失）；
- 保留 httponly=True、samesite='Strict'。
"""
import base64
import hashlib
import hmac

from flask import g, request

COOKIE_NAME = 'running_page_owner'
COOKIE_MAX_AGE = 30 * 24 * 3600  # 30 天：页面提示非认证凭证，过期退化为匿名视图


def _opaque_handle(secret: bytes, uid: int) -> str:
    """不透明句柄：HMAC-SHA256(secret, 'page-owner-v1|<uid>') 前 16 字节 base64url。

    不可逆——无法从句柄解出 uid（对比 itsdangerous URLSafeSerializer 的签名载荷
    可直接 base64 解出整数 user id）。
    """
    digest = hmac.new(secret, ('page-owner-v1|%d' % uid).encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest[:16]).decode('ascii').rstrip('=')


def _verify_handle(secret: bytes, handle: str, uid: int) -> bool:
    """常量时间比对句柄与期望值。"""
    expected = _opaque_handle(secret, uid)
    return hmac.compare_digest(handle, expected)


def bind_page_preferences(app, auth):
    secret = auth._secret
    name = COOKIE_NAME

    @app.before_request
    def page_owner():
        if request.path not in ('/activity-track', '/activity-zones', '/saved-routes', '/dida-sync',
                                '/activity-facets', '/training-advice'):
            return
        header = request.headers.get('Authorization')
        if header:
            g.page_owner = auth.verify_token(header.removeprefix('Bearer '))
        elif request.cookies.get(name):
            # 不透明句柄无法直接解出 uid——需查表：遍历活跃用户做常量时间比对。
            # 单人实例用户数极少（≤个位数），O(n) 可接受。
            # 语义不变：仅用于页面导航的 owner 提示，绝不参与认证。
            handle = request.cookies[name]
            for user in auth.list_users():
                if user.get('active') and _verify_handle(secret, handle, user['id']):
                    g.page_owner = {'id': user['id']}
                    break

    @app.after_request
    def remember_page_owner(response):
        if request.path == '/api/auth/logout':
            response.delete_cookie(name)
        elif request.path.startswith('/api/') and response.status_code < 400:
            user = getattr(g, 'current_user', None)
            if request.path == '/api/auth/login':
                user = auth.verify_token((response.get_json(silent=True) or {}).get('token'))
            if user:
                value = _opaque_handle(secret, user['id'])
                if value != request.cookies.get(name):
                    response.set_cookie(name, value, httponly=True, samesite='Strict',
                                        secure=True, max_age=COOKIE_MAX_AGE)
        return response
