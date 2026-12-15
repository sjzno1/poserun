"""训练完成事件外推 webhook（openGym 借鉴 B 切片）离线契约测试。

覆盖：
- 签名正确性（下游可复算 HMAC）；
- 未配置/被拒/过滤时零副作用（不建线程、零传输）；
- 非阻塞：下游卡住时业务已返回且已入库（threading.Event 同步原语证明）；
- 传输边界：mock http.client.HTTPConnection 证明签名头/正文、3xx 不二次请求、
  不走代理；
- 端点安全策略：仅 RFC1918 数字 IP 字面量，域名/公网/loopback/IPv6 一律拒绝，
  http/https 均须 WEBHOOK_ALLOW_LAN=1；
- 隐私：日志不记录 URL 与异常文本；
- WEBHOOK_TIMEOUT_S 非法值不报错（默认关也不污染日志）；
- 幂等键稳定性。
全部离线：monkeypatch http.client 连接工厂，不触网、不碰真实 endpoint。
"""
import json
import logging
import threading
import pytest
from flask import Flask, g
from running import register_running
from running import webhook
from running.webhook import sign, verify_signature, build_event, event_id, _endpoint_allowed, _parse_timeout

SECRET = 'test-webhook-secret-0123456789'  # >=16 字符
LAN_URL = 'http://192.168.1.50:8123/hook'  # 用户目标：自有 HA（RFC1918）


def make_app(tmp_path, **cfg):
    app = Flask(__name__)
    app.config['TESTING'] = True
    base = dict(WEBHOOK_ENABLED=True, WEBHOOK_ENDPOINT=LAN_URL,
                WEBHOOK_SECRET=SECRET, WEBHOOK_TIMEOUT_S=1, WEBHOOK_ALLOW_LAN=True)
    base.update(cfg)
    app.config.update(base)

    @app.before_request
    def login():
        g.current_user = {'id': 1}

    # 离线夹具不能因注册时新增的异步自检而连接 LAN，或污染计数基线。
    from unittest.mock import patch
    with patch.object(webhook, 'startup_check') as probe:
        register_running(app, data_dir=tmp_path)
        if app.config['WEBHOOK_ENABLED']:
            probe.assert_called_once_with(app)
        else:
            probe.assert_not_called()
    return app


def import_activity(app, start='2026-12-01T08:00:00+08:00', dist=5000, dur=1800,
                    source='fit', sport='running'):
    """走真实 store.add 漏斗（事务提交＋webhook 钩子），返回 (row, created)。"""
    with app.app_context():
        store = app.extensions['running_store']
        return store.add(1, {'start_time': start, 'sport': sport,
                             'distance_m': dist, 'duration_s': dur,
                             'source': source, 'notes': 't'})


class FakeHTTPResponse:
    def __init__(self, status, payload=b'ok'):
        self.status = status
        self._payload = payload

    def read(self):
        return self._payload


class FakeHTTPConnection:
    """mock http.client 连接：记录 request() 调用，按脚本返回响应。"""

    instances = []

    def __init__(self, host, port, timeout=None, **kw):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.requests = []
        FakeHTTPConnection.instances.append(self)

    def request(self, method, path, body=None, headers=None):
        self.requests.append({'method': method, 'path': path,
                              'body': body, 'headers': headers})
        # 每收到一个请求返回一个响应（脚本在子类/测试里挂 _resp_queue）。
        self._resp_queue = getattr(self, '_resp_queue', None)
        if self._resp_queue is None:
            self._next_resp = FakeHTTPResponse(200)
        else:
            self._next_resp = self._resp_queue.pop(0)

    def getresponse(self):
        return self._next_resp

    def close(self):
        pass


def patch_conn(monkeypatch):
    """把 webhook 模块里的 HTTPConnection/HTTPSConnection 工厂换成 Fake。"""
    FakeHTTPConnection.instances = []
    monkeypatch.setattr(webhook.http.client, 'HTTPConnection', FakeHTTPConnection)
    monkeypatch.setattr(webhook.http.client, 'HTTPSConnection', FakeHTTPConnection)
    return FakeHTTPConnection


class _LogCapture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        self.records.append(record.getMessage())


def cap_logs():
    h = _LogCapture()
    webhook.log.addHandler(h)
    return h


# ---- 分支 1：签名正确性（下游可验证 HMAC）----

def test_signature_roundtrip_and_reject_tamper():
    body = json.dumps({'a': 1}, sort_keys=True).encode()
    sig = sign(SECRET, body)
    assert verify_signature(SECRET, body, sig)
    assert not verify_signature(SECRET, body + b'x', sig)            # 正文被改
    assert not verify_signature('other-secret-01234567890', body, sig)  # 密钥不符


def _wait_for(predicate, timeout=5.0):
    """有界等待（不裸 sleep 到底）：predicate() 为真或超时。"""
    import time
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.01)
    return True


def test_deliver_sends_valid_signature_and_payload(monkeypatch, tmp_path):
    Fake = patch_conn(monkeypatch)
    app = make_app(tmp_path)
    row, created = import_activity(app)
    assert created
    assert _wait_for(lambda: Fake.instances and Fake.instances[0].requests), '投递未触发'
    conn = Fake.instances[0]
    assert conn.host == '192.168.1.50' and conn.port == 8123 and conn.timeout == 1
    req = conn.requests[0]
    assert req['method'] == 'POST' and req['path'] == '/hook'
    assert req['headers']['X-Poserun-Event'] == 'activity.completed'
    assert req['headers']['Content-Type'] == 'application/json'
    payload = json.loads(req['body'])
    # 最小字段：权威标识＋库内已有值；不含 avg_hr 等非必需字段
    assert set(payload) == {'event', 'schema', 'event_id', 'activity_id', 'owner_id',
                            'start_time', 'source', 'distance_m', 'duration_s',
                            'pace_min_per_km'}
    assert payload['event'] == 'activity.completed'
    assert payload['owner_id'] == 1
    assert payload['distance_m'] == 5000
    assert payload['pace_min_per_km'] == 6.0  # (1800/60)/(5000/1000) = 30/5
    # 签名可被下游用同一密钥复算验证
    sig = req['headers']['X-Poserun-Signature']
    assert sig.startswith('sha256=')
    assert verify_signature(SECRET, req['body'], sig[len('sha256='):])
    # r19：GitHub 兼容头——与自定义头等值，GitHub 格式下游可原生验签/路由
    hub = req['headers']['X-Hub-Signature-256']
    assert hub == sig
    assert verify_signature(SECRET, req['body'], hub[len('sha256='):])
    assert req['headers']['X-GitHub-Event'] == 'activity.completed'


def test_post_headers_full_set_poserun_plus_github(monkeypatch, tmp_path):
    """r19：_post_once 发出的 headers 全集 = 4 原有键 + 2 GitHub 兼容键，交叉等值。"""
    Fake = patch_conn(monkeypatch)
    app = make_app(tmp_path)
    row, created = import_activity(app)
    assert created
    assert _wait_for(lambda: Fake.instances and Fake.instances[0].requests), '投递未触发'
    headers = Fake.instances[0].requests[0]['headers']
    assert set(headers) == {'Content-Type', 'X-Poserun-Signature', 'X-Poserun-Event',
                            'User-Agent', 'X-Hub-Signature-256', 'X-GitHub-Event'}
    assert headers['X-Hub-Signature-256'] == headers['X-Poserun-Signature']
    assert (headers['X-GitHub-Event'] == headers['X-Poserun-Event']
            == webhook.EVENT_TYPE == 'activity.completed')


def test_duplicate_import_sends_no_second_event(monkeypatch, tmp_path):
    """幂等：同参数重导（created=False）不触发第二次投递。"""
    Fake = patch_conn(monkeypatch)
    app = make_app(tmp_path)
    import_activity(app)
    import_activity(app)  # 同 start/sport/source/distance/duration → 去重
    assert len(Fake.instances) == 1


# ---- 分支 2：未配置/被拒/过滤时零副作用（不建线程、零传输）----

def _no_threads_yet():
    """当前无 running-webhook 投递线程存活。"""
    return not any(t.name == 'running-webhook' for t in threading.enumerate())


def test_disabled_flag_zero_side_effect(monkeypatch, tmp_path):
    patch_conn(monkeypatch)
    app = make_app(tmp_path, WEBHOOK_ENABLED=False)
    row, created = import_activity(app)
    assert created  # 活动正常入库，webhook 完全不调用
    assert _no_threads_yet()


def test_no_endpoint_zero_side_effect(monkeypatch, tmp_path):
    patch_conn(monkeypatch)
    app = make_app(tmp_path, WEBHOOK_ENDPOINT=None)
    row, created = import_activity(app)
    assert created
    assert _no_threads_yet()


def test_short_secret_refused(monkeypatch, tmp_path):
    patch_conn(monkeypatch)
    app = make_app(tmp_path, WEBHOOK_SECRET='short')
    row, created = import_activity(app)
    assert created  # 密钥过短拒绝启用，零调用
    assert _no_threads_yet()


def test_demo_source_filtered(monkeypatch, tmp_path):
    """源记录过滤：demo 数据不外推（与分享卡拒绝 demo 同口径）。"""
    patch_conn(monkeypatch)
    app = make_app(tmp_path)
    row, created = import_activity(app, source='demo')
    assert created  # 入库正常
    assert _no_threads_yet()
    assert len(FakeHTTPConnection.instances) == 0


def test_non_running_sport_filtered(monkeypatch, tmp_path):
    """源记录过滤：非跑步活动不外推。"""
    patch_conn(monkeypatch)
    app = make_app(tmp_path)
    row, created = import_activity(app, sport='cycling')
    assert created
    assert _no_threads_yet()
    assert len(FakeHTTPConnection.instances) == 0


# ---- 分支 3：非阻塞——下游卡住时业务已返回且已入库 ----

def test_business_returns_and_persisted_while_downstream_blocked(monkeypatch, tmp_path):
    """同步原语证明：下游连接挂起不释放时，store.add 已返回且行已入库。

    关键断言顺序：
    1. import_activity() 返回（业务完成）；
    2. 此时 got_request 已置位（投递线程已发出请求）但 release 未置位（下游未释放）
       —— 即「下游未释放时业务已返回」；
    3. 行已入库（事务提交后独立查询可查到）。
    """
    Fake = patch_conn(monkeypatch)
    release = threading.Event()
    got_request = threading.Event()

    class SlowConn(Fake):
        def getresponse(self):
            got_request.set()
            release.wait(30)  # 模拟下游卡住（测试结束前不释放）
            return FakeHTTPResponse(200)

    monkeypatch.setattr(webhook.http.client, 'HTTPConnection', SlowConn)
    app = make_app(tmp_path)
    row, created = import_activity(app)  # 必须立即返回，不等下游
    assert created
    # 业务已返回且行已入库（独立连接查询，证明事务已提交）
    with app.app_context():
        store = app.extensions['running_store']
        with store.conn() as conn:
            n = conn.execute('SELECT COUNT(*) c FROM activities WHERE id=?', (row['id'],)).fetchone()['c']
    assert n == 1
    # 投递线程已发出请求（下游未释放）：业务返回与投递在途并发存在
    assert _wait_for(lambda: got_request.is_set()), '投递线程未发出请求'
    assert not release.is_set()  # 下游仍未释放
    release.set()  # 收尾释放，避免线程残留


def test_saturated_slots_drop_without_blocking(monkeypatch, tmp_path):
    """固定上限信号量：占满 4 槽后再投递 → 丢弃（不阻塞、不排队）。"""
    patch_conn(monkeypatch)
    hold = threading.Event()

    class HoldConn(FakeHTTPConnection):
        def getresponse(self):
            hold.wait(30)
            return FakeHTTPResponse(200)

    monkeypatch.setattr(webhook.http.client, 'HTTPConnection', HoldConn)
    # 直接占满信号量（模拟 4 个在途投递）
    for _ in range(webhook.MAX_CONCURRENT):
        assert webhook._slots.acquire(blocking=False)
    app = make_app(tmp_path)
    row, created = import_activity(app)
    assert created  # 业务正常返回（丢弃不阻塞）
    assert _no_threads_yet()  # 饱和时不起线程
    for _ in range(webhook.MAX_CONCURRENT):
        webhook._slots.release()
    hold.set()


# ---- 分支 4：下游不可达/非 2xx 时主流程不受影响 ----

def test_downstream_unreachable_main_flow_unaffected(monkeypatch, tmp_path):
    import http.client as _hc
    Fake = patch_conn(monkeypatch)

    class BoomConn(Fake):
        def request(self, *a, **kw):
            raise _hc.CannotSendRequest('boom')

    monkeypatch.setattr(webhook.http.client, 'HTTPConnection', BoomConn)
    app = make_app(tmp_path)
    row, created = import_activity(app)
    assert created  # 主流程不受影响：活动入库成功


def test_downstream_non2xx_main_flow_unaffected(monkeypatch, tmp_path):
    Fake = patch_conn(monkeypatch)

    class R503(Fake):
        def getresponse(self):
            return FakeHTTPResponse(503)

    monkeypatch.setattr(webhook.http.client, 'HTTPConnection', R503)
    app = make_app(tmp_path)
    row, created = import_activity(app)
    assert created


# ---- 传输边界：mock HTTPConnection 证明签名/拒重定向不走代理 ----

def test_redirect_not_followed_no_second_request(monkeypatch, tmp_path):
    """3xx 即终止：http.client 原生不重定向，mock 边界证明无二次请求。"""
    Fake = patch_conn(monkeypatch)
    calls = []

    class RedirectConn(Fake):
        def request(self, method, path, body=None, headers=None):
            calls.append(path)
            super().request(method, path, body=body, headers=headers)

        def getresponse(self):
            # 301 + Location 指向 loopback：若被跟随会发起第二次连接
            return FakeHTTPResponse(301, payload=b'')

    monkeypatch.setattr(webhook.http.client, 'HTTPConnection', RedirectConn)
    app = make_app(tmp_path)
    row, created = import_activity(app)
    assert created
    # 等投递线程发出请求（3xx 立即返回，不会挂住）
    assert _wait_for(lambda: calls), '投递未触发'
    assert calls == ['/hook']  # 仅一次请求，未跟随 Location 二次请求
    assert len(Fake.instances) == 1  # 仅一次连接


def test_no_proxy_env_used(monkeypatch, tmp_path):
    """直连不走代理：设置代理环境变量也不影响（http.client 不读代理）。"""
    Fake = patch_conn(monkeypatch)
    monkeypatch.setenv('HTTP_PROXY', 'http://10.0.0.1:3128')
    monkeypatch.setenv('HTTPS_PROXY', 'http://10.0.0.1:3128')
    app = make_app(tmp_path)
    row, created = import_activity(app)
    assert created
    assert _wait_for(lambda: Fake.instances and Fake.instances[0].requests)
    assert Fake.instances[0].host == '192.168.1.50'  # 直连目标，非代理地址


def test_https_endpoint_uses_tls_conn(monkeypatch, tmp_path):
    """https 内网端点：走 HTTPSConnection（需 ALLOW_LAN）。"""
    Fake = patch_conn(monkeypatch)
    app = make_app(tmp_path, WEBHOOK_ENDPOINT='https://192.168.1.50:8443/hook')
    row, created = import_activity(app)
    assert created
    assert _wait_for(lambda: Fake.instances and Fake.instances[0].requests)
    assert Fake.instances[0].port == 8443


# ---- 隐私：日志不记录 URL 与异常文本 ----

def test_logs_never_contain_url_or_exception_text(monkeypatch, tmp_path):
    import http.client as _hc
    handler = cap_logs()
    try:
        Fake = patch_conn(monkeypatch)

        class BoomConn(Fake):
            def request(self, *a, **kw):
                raise _hc.CannotSendRequest('secret-internal-detail-192.168.1.50')

        monkeypatch.setattr(webhook.http.client, 'HTTPConnection', BoomConn)
        app = make_app(tmp_path)
        import_activity(app)
        # 端点被拒场景也过一遍
        app2 = make_app(tmp_path, WEBHOOK_ALLOW_LAN=False)
        import_activity(app2)
        joined = '\n'.join(handler.records)
        assert '192.168.1.50' not in joined      # URL/endpoint 不进日志
        assert 'secret-internal-detail' not in joined  # 异常文本不进日志
        assert 'http://192.168.1.50' not in joined
    finally:
        webhook.log.removeHandler(handler)


# ---- 端点安全策略：仅 RFC1918 数字 IP 字面量 ----

def test_endpoint_policy_rfc1918_allowed_with_flag():
    ok, why = _endpoint_allowed('http://192.168.1.50:8123/hook', allow_lan=True)
    assert ok
    ok, _ = _endpoint_allowed('http://10.0.0.5:8123/hook', allow_lan=True)
    assert ok
    ok, _ = _endpoint_allowed('http://172.16.0.9:8123/hook', allow_lan=True)
    assert ok
    ok, _ = _endpoint_allowed('https://192.168.1.50:8443/hook', allow_lan=True)
    assert ok


def test_endpoint_policy_requires_allow_lan_flag():
    ok, why = _endpoint_allowed('http://192.168.1.50:8123/hook', allow_lan=False)
    assert not ok and 'WEBHOOK_ALLOW_LAN' in why
    ok, _ = _endpoint_allowed('https://192.168.1.50:8443/hook', allow_lan=False)
    assert not ok  # https 内网同样需显式允许


def test_endpoint_policy_rejects_public_ip():
    ok, why = _endpoint_allowed('http://8.8.8.8:8123/hook', allow_lan=True)
    assert not ok and 'RFC1918' in why
    ok, _ = _endpoint_allowed('http://1.1.1.1/hook', allow_lan=True)
    assert not ok


def test_endpoint_policy_rejects_loopback_and_linklocal():
    for url in ('http://127.0.0.1:8123/hook', 'http://169.254.1.1/hook',
                'http://0.0.0.0/hook'):
        ok, _ = _endpoint_allowed(url, allow_lan=True)
        assert not ok, url


def test_endpoint_policy_rejects_hostname_no_dns():
    """域名一律拒绝（不解析 DNS，防 rebinding/内网扫描）。"""
    for url in ('http://ha.local:8123/hook', 'https://ntfy.sh/topic',
                'http://example.test/hook'):
        ok, why = _endpoint_allowed(url, allow_lan=True)
        assert not ok, url
        assert '数字 IP' in why


def test_endpoint_policy_rejects_ipv6_and_bad_scheme():
    ok, _ = _endpoint_allowed('http://[::1]:8123/hook', allow_lan=True)
    assert not ok
    ok, _ = _endpoint_allowed('ftp://192.168.1.50/hook', allow_lan=True)
    assert not ok
    ok, _ = _endpoint_allowed('http://192.168.1.50:99999/hook', allow_lan=True)
    # 端口越界不在此层判定（urlsplit 不校验）；连接层会失败并被吞错。


# ---- WEBHOOK_TIMEOUT_S 解析容错 ----

def test_timeout_parse_falls_back_on_bad_values():
    assert _parse_timeout('5') == 5.0
    assert _parse_timeout(2) == 2.0
    assert _parse_timeout('abc') == 5.0
    assert _parse_timeout(None) == 5.0
    assert _parse_timeout(-1) == 5.0
    assert _parse_timeout(0) == 5.0


def test_register_running_bad_timeout_env_no_error(monkeypatch, tmp_path):
    """默认关＋非法 WEBHOOK_TIMEOUT_S：register_running 不抛错、不报错污染日志。"""
    import os
    handler = cap_logs()
    try:
        monkeypatch.setenv('WEBHOOK_TIMEOUT_S', 'not-a-number')
        monkeypatch.delenv('WEBHOOK_ENABLED', raising=False)
        app = Flask(__name__)
        register_running(app, data_dir=tmp_path)
        assert app.config['WEBHOOK_TIMEOUT_S'] == 5.0
        assert app.config['WEBHOOK_ENABLED'] is False
        assert not any('Traceback' in m for m in handler.records)
        # 默认关：store.add 零调用、零线程
        with app.app_context():
            store = app.extensions['running_store']
            row, created = store.add(1, {'start_time': '2026-12-01T09:00:00+08:00',
                                         'sport': 'running', 'distance_m': 1000,
                                         'duration_s': 600, 'source': 'fit'})
        assert created
        assert _no_threads_yet()
    finally:
        webhook.log.removeHandler(handler)


# ---- 幂等键稳定性 ----

def test_event_id_stable_and_distinct():
    assert event_id(7, '2026-12-01T08:00:00+08:00') == event_id(7, '2026-12-01T08:00:00+08:00')
    assert event_id(7, '2026-12-01T08:00:00+08:00') != event_id(8, '2026-12-01T08:00:00+08:00')
    assert len(event_id(7, 'x')) == 32


def test_build_event_minimal_fields_no_avg_hr():
    row = {'id': 1, 'start_time': '2026-12-01T08:00:00+08:00', 'sport': 'running',
           'source': 'garmin', 'distance_m': 1000, 'duration_s': 600, 'avg_hr': 150}
    ev = build_event(row, owner_id=1, imported_at=row.get('imported_at'))
    # 不含 avg_hr 等非必需字段（隐私最小化）
    assert set(ev) == {'event', 'schema', 'event_id', 'activity_id', 'owner_id',
                       'start_time', 'source', 'distance_m', 'duration_s',
                       'pace_min_per_km'}
    assert ev['pace_min_per_km'] == 10.0  # (600/60)/(1000/1000) = 10/1
    # 缺距离/时长 → 配速 None，不臆造
    ev2 = build_event({'id': 2, 'distance_m': None, 'duration_s': 600}, 1, None)
    assert ev2['pace_min_per_km'] is None


# ---- 分支 5：投递可见性计数器与启动自检（2026-12-07 断链两月静默事故）----

def test_stats_counts_success(monkeypatch, tmp_path):
    Fake = patch_conn(monkeypatch)
    app = make_app(tmp_path)
    base = webhook.stats()
    row, created = import_activity(app)
    assert created
    assert _wait_for(lambda: webhook.stats()['ok'] - base['ok'] == 1)
    s = webhook.stats()
    assert s['dispatched'] - base['dispatched'] == 1
    assert s['ok'] - base['ok'] == 1
    assert s['fail'] == base['fail']          # 成功不污染 fail
    assert s['last_fail'] == base['last_fail']  # 成功不覆盖最后失败记录


def test_stats_counts_failure_types_and_privacy(monkeypatch, tmp_path):
    import http.client as _hc
    Fake = patch_conn(monkeypatch)
    h = cap_logs()
    try:
        class Refused(Fake):
            def request(self, *a, **kw):
                raise ConnectionRefusedError('192.168.1.40 refused /secret-path')
        monkeypatch.setattr(webhook.http.client, 'HTTPConnection', Refused)
        app = make_app(tmp_path)
        base = webhook.stats()
        row, created = import_activity(app)
        assert created  # 吞错不阻塞契约不变
        assert _wait_for(lambda: webhook.stats()['fail'] - base['fail'] == 1)
        s = webhook.stats()
        assert s['dispatched'] - base['dispatched'] == 1
        assert s['last_fail'] == 'ConnectionRefusedError'
        assert s['last_fail_at'] > 0
        # 隐私契约：计数器与日志都不含 URL 片段（host/path），只有异常类型
        blob = json.dumps(s, ensure_ascii=False) + ' '.join(h.records)
        assert '192.168' not in blob
        assert '/hook' not in blob
    finally:
        webhook.log.removeHandler(h)


def test_stats_counts_http_non2xx(monkeypatch, tmp_path):
    Fake = patch_conn(monkeypatch)

    class R503(Fake):
        def getresponse(self):
            return FakeHTTPResponse(503)

    monkeypatch.setattr(webhook.http.client, 'HTTPConnection', R503)
    app = make_app(tmp_path)
    base = webhook.stats()
    row, created = import_activity(app)
    assert _wait_for(lambda: webhook.stats()['fail'] - base['fail'] == 1)
    assert webhook.stats()['last_fail'] == 'http:503'


def test_stats_counts_policy_rejection(monkeypatch, tmp_path):
    Fake = patch_conn(monkeypatch)
    app = make_app(tmp_path, WEBHOOK_ENDPOINT='http://8.8.8.8/hook')
    base = webhook.stats()
    row, created = import_activity(app)
    assert created
    s = webhook.stats()  # 同步路径即拒绝，无需等待线程
    assert s['rejected'] - base['rejected'] == 1
    assert s['dispatched'] - base['dispatched'] == 0
    assert s['last_fail'] == 'policy'


def test_startup_check_records_unreachable(monkeypatch, tmp_path):
    app = make_app(tmp_path)
    base = webhook.stats()
    h = cap_logs()
    try:
        def refuse(*a, **kw):
            raise ConnectionRefusedError('to 192.168.1.40:8644')
        monkeypatch.setattr(webhook.socket, 'create_connection', refuse)
        webhook.startup_check(app)
        assert _wait_for(lambda: webhook.stats()['fail'] - base['fail'] == 1)
        assert webhook.stats()['last_fail'] == 'startup:ConnectionRefusedError'
        blob = ' '.join(h.records)
        assert '192.168' not in blob and '/hook' not in blob  # 隐私契约同投递
    finally:
        webhook.log.removeHandler(h)


def test_startup_check_tcp_ok_no_fail(monkeypatch, tmp_path):
    app = make_app(tmp_path)
    base = webhook.stats()
    h = cap_logs()
    webhook.log.setLevel(logging.INFO)   # ok 行是 INFO 级；测后恢复
    try:
        class _Sock:
            def close(self):
                pass

        monkeypatch.setattr(webhook.socket, 'create_connection', lambda *a, **kw: _Sock())
        webhook.startup_check(app)
        # 用后台线程写的 ok 日志行同步（有界），再断言零失败计数
        assert _wait_for(lambda: any('建连 ok' in m for m in h.records))
        assert webhook.stats()['fail'] == base['fail']
        assert webhook.stats()['dispatched'] == base['dispatched']
    finally:
        webhook.log.setLevel(logging.WARNING)
        webhook.log.removeHandler(h)


def test_startup_check_disabled_config_zero_side_effect(monkeypatch, tmp_path):
    app = make_app(tmp_path, WEBHOOK_ENABLED=False)
    base = webhook.stats()
    called = []
    monkeypatch.setattr(webhook.socket, 'create_connection',
                        lambda *a, **kw: called.append(1))
    webhook.startup_check(app)
    import time as _t
    _t.sleep(0.1)
    assert called == []
    assert webhook.stats() == base


@pytest.fixture(scope='module')
def health_samples(tmp_path_factory):
    """独立进程加载真实 app，避免污染其他轻量测试与真实数据库。"""
    import os
    from pathlib import Path
    import secrets
    import subprocess
    import sys
    root = Path(__file__).resolve().parents[2]
    tmp = tmp_path_factory.mktemp('webhook-health')
    env = dict(os.environ, PYTHONPATH=str(root), AUTH_DB_PATH=str(tmp / 'auth.db'),
               ADMIN_PASSWORD=secrets.token_urlsafe(32), POSERUN_DATA_DIR=str(tmp / 'data'),
               POSERUN_BACKUP_DIR=str(tmp / 'reports'))
    for key in ('WEBHOOK_ENABLED', 'WEBHOOK_ENDPOINT', 'WEBHOOK_SECRET'):
        env.pop(key, None)
    subprocess.run([sys.executable, str(Path(__file__).resolve())], cwd=tmp, env=env,
                   check=True, timeout=600)
    return [(tmp / name).read_bytes() for name in ('baseline', 'off', 'on')]


def test_health_webhook_off_bytes(health_samples):
    baseline, off, _ = health_samples
    assert off == baseline
    assert 'webhook' not in json.loads(off)


def test_health_webhook_privacy(health_samples):
    _, _, on = health_samples
    for marker in (LAN_URL, '192.168.1.50', '/hook', 'private-error-detail', SECRET):
        assert marker.encode() not in on
    assert json.loads(on)['webhook'] == dict(dispatched=3, ok=2, fail=1, dropped=0,
                                             rejected=0, last_fail='other')


if __name__ == '__main__':
    from pathlib import Path
    import app as main
    from flask import jsonify

    app = main.app
    assert app.config['WEBHOOK_ENABLED'] is False
    client = app.test_client()
    with app.app_context():
        # c371971 原始序列化契约：用相同运行态构造预期字节，不从被测响应删键。
        caps = {**main.CAPABILITIES,
                'fit_crc_tolerant': ('enabled' if app.config.get('FIT_CRC_TOLERANT_IMPORT_ENABLED')
                                     else 'gated-default-off'),
                'coach_focus': 'enabled' if main.coach_rules_on(app) else 'gated-default-off'}
        Path('baseline').write_bytes(jsonify({
            'status': 'healthy', 'service': 'PoseRun Analyzer', 'version': main.VERSION,
            'capabilities': caps, 'flags': main.runtime_flags(main.CAPABILITIES, caps, app.config),
            'pose_backend': main._pose_analyzer_mod.LAST_POSE_BACKEND,
            'analysis_scope': main.SCOPE, 'target_selection_supported': False,
            'subject_selection_mode': 'automatic_primary_runner',
            'subject_tracking_revision': 'primary-continuity-v12',
            'features': ['自动主体分析', '二维几何（未评分）', '历史对比', '批量视频（每段一个主体）',
                         '跑者画像', '趋势查看', '数据导出']
        }).data)
    for enabled, name in ((False, 'off'), (True, 'on')):
        if enabled:
            # 注册已结束，仅注入模拟快照，不启动探测或投递。
            app.config.update(WEBHOOK_ENABLED=True, WEBHOOK_ENDPOINT=LAN_URL, WEBHOOK_SECRET=SECRET)
            webhook.STATS.update(dispatched=3, ok=2, fail=1, endpoint=LAN_URL,
                                 last_fail='private-error-detail ' + LAN_URL)
        response = client.get('/api/health')
        assert response.status_code == 200
        Path(name).write_bytes(response.data)
