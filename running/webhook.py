"""训练完成事件外推 webhook（openGym 借鉴 B 切片，最小版·内网固定端点）。

默认关闭：未配置 endpoint 或旗标关时完全不调用（零行为变化）。
开启后，一次跑步活动完成（store.add 新建行、事务提交后）时，向可配置 endpoint
POST 一条带 HMAC-SHA256 签名的 JSON 事件。

本切片端点策略（刻意收窄，域名/公网端点留后续切片，不加依赖）：
- 端点必须是**数字 IP 字面量**：仅 RFC1918 内网（10/8、172.16/12、192.168/16）。
  域名、公网 IP、loopback、链路本地、IPv6 一律拒绝——不解析 DNS（防 DNS rebinding /
  内网扫描），不跟随任何重定向（http.client 原生连接，收到 3xx 即终止，不二次请求）。
- scheme：http 与 https 都要求显式 WEBHOOK_ALLOW_LAN=1（仅管理员环境，指向自有
  HA/n8n/ntfy）；未显式允许则一律拒绝。
- 传输：http.client 直连，不经过任何代理（不读 *_proxy 环境变量）、不处理重定向。
- 非阻塞：固定上限信号量（默认 4）＋daemon 线程投递，饱和时丢弃（记日志）不阻塞
  业务；业务路径上只做 O(1) 的 acquire_nowait，不做任何网络 I/O。
- 失败不阻塞主流程：超时（默认 5s）＋吞错＋记日志；日志只记异常类型，
  **不记录 URL 与异常文本**（endpoint 含内网拓扑，属隐私）。
- 最小字段：活动 id、owner、开始时间、来源、距离/时长/配速（库内权威值），
  不发 avg_hr 等非必需字段；不新造数据模型。
- 幂等：event_id 由 (activity_id, imported_at) 派生，重复投递可被下游识别。
- 投递头契约：同时携带 poseRun 自定义头（X-Poserun-Signature / X-Poserun-Event）
  与 GitHub 标准头（X-Hub-Signature-256 / X-GitHub-Event），两组签名同值同算法
  （hex HMAC-SHA256 of raw body）；GitHub 格式校验的下游（含 Hermes webhook 平台
  github pin 路由）可原生验签与事件路由，自定义头保留，向后兼容零破坏。

不引入新依赖：仅标准库 hmac/hashlib/ipaddress/http.client/threading。
"""
import hashlib
import hmac
import http.client
import ipaddress
import json
import logging
import threading
from urllib.parse import urlsplit

log = logging.getLogger('running.webhook')

# 事件 schema 版本：字段集变更时递增，下游据此识别。
EVENT_SCHEMA = 1
EVENT_TYPE = 'activity.completed'

# 默认超时（秒）：有界，主流程不被拖住（投递本身在 daemon 线程）。
DEFAULT_TIMEOUT_S = 5
# 签名密钥最小长度（字符）：太短的密钥拒绝启用。
MIN_SECRET_LEN = 16
# 并发投递上限：固定信号量，饱和丢弃（不阻塞业务、不排队等待）。
MAX_CONCURRENT = 4

# 显式允许的内网网段（RFC1918）：仅数字 IP 字面量判定，不解析域名。
_RFC1918_NETS = [ipaddress.ip_network(n) for n in
                 ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')]

_slots = threading.BoundedSemaphore(MAX_CONCURRENT)


def sign(secret, body):
    """HMAC-SHA256 签名（hex）。secret 为 str，body 为 bytes。"""
    return hmac.new(secret.encode('utf-8'), body, hashlib.sha256).hexdigest()


def verify_signature(secret, body, signature):
    """恒定时间比较签名；用于下游/测试自检。"""
    expected = sign(secret, body)
    return hmac.compare_digest(expected, signature)


def build_event(row, owner_id, imported_at):
    """从活动行构造最小事件字段。只用已在库里的权威值，不新造数据。

    不发 avg_hr 等非必需字段（隐私最小化）；配速由库内距离/时长推导。
    """
    distance_m = row.get('distance_m')
    duration_s = row.get('duration_s')
    pace_min_per_km = None
    if distance_m and duration_s and distance_m > 0:
        pace_min_per_km = round((duration_s / 60.0) / (distance_m / 1000.0), 2)
    return {
        'event': EVENT_TYPE,
        'schema': EVENT_SCHEMA,
        'event_id': event_id(row.get('id'), imported_at),
        'activity_id': row.get('id'),
        'owner_id': owner_id,
        'start_time': row.get('start_time'),
        'source': row.get('source'),
        'distance_m': distance_m,
        'duration_s': duration_s,
        'pace_min_per_km': pace_min_per_km,
    }


def event_id(activity_id, imported_at):
    """幂等键：同一活动同一导入时刻派生同一 id，下游可去重。"""
    raw = 'opengym-webhook:%s:%s' % (activity_id, imported_at or '')
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:32]


def _endpoint_allowed(url, allow_lan):
    """端点安全判定：必须是 RFC1918 数字 IP 字面量；http/https 都需显式 ALLOW_LAN。

    拒绝：域名（不解析 DNS）、公网 IP、loopback、链路本地、IPv6、非 http(s) scheme。
    """
    parts = urlsplit(url)
    if parts.scheme not in ('http', 'https'):
        return False, 'scheme 必须是 http/https'
    host = parts.hostname
    if not host:
        return False, '缺少 host'
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        # 非数字 IP 字面量（域名/IPv6 映射形式等）：本切片一律拒绝。
        return False, '端点必须是 RFC1918 数字 IP 字面量（本切片不支持域名/公网）'
    if ip.version != 4:
        return False, '端点必须是 IPv4 数字 IP 字面量'
    if not any(ip in net for net in _RFC1918_NETS):
        return False, '端点必须是 RFC1918 内网 IP（loopback/公网/链路本地一律拒绝）'
    if not allow_lan:
        return False, 'http/https 内网端点需显式 WEBHOOK_ALLOW_LAN=1（仅管理员环境）'
    return True, 'lan-rfc1918(已显式允许)'


def _parse_timeout(value):
    """解析 WEBHOOK_TIMEOUT_S：非法/非正数 → 默认值（不抛错、不报错污染日志）。"""
    try:
        t = float(value)
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT_S
    return t if t > 0 else DEFAULT_TIMEOUT_S


def _resolve_config(app):
    """读取并校验 webhook 配置；未配置/旗标关/密钥过短 → None（完全不调用）。"""
    if not app.config.get('WEBHOOK_ENABLED', False):
        return None
    endpoint = app.config.get('WEBHOOK_ENDPOINT')
    secret = app.config.get('WEBHOOK_SECRET')
    if not endpoint or not secret:
        return None
    if len(secret) < MIN_SECRET_LEN:
        log.warning('webhook 密钥过短（<%d 字符），拒绝启用', MIN_SECRET_LEN)
        return None
    return {
        'endpoint': endpoint,
        'secret': secret,
        'timeout': _parse_timeout(app.config.get('WEBHOOK_TIMEOUT_S', DEFAULT_TIMEOUT_S)),
        'allow_lan': app.config.get('WEBHOOK_ALLOW_LAN', False),
    }


def _post_once(cfg, body, signature):
    """一次 http.client 直连 POST：不走代理、不处理重定向（3xx 即终止）。

    返回 (delivered: bool, reason: str)。
    """
    parts = urlsplit(cfg['endpoint'])
    conn = None
    try:
        conn = http.client.HTTPSConnection(parts.hostname, parts.port, timeout=cfg['timeout']) \
            if parts.scheme == 'https' else \
            http.client.HTTPConnection(parts.hostname, parts.port, timeout=cfg['timeout'])
        path = parts.path or '/'
        if parts.query:
            path = '?' + parts.query
        conn.request('POST', path, body=body, headers={
            'Content-Type': 'application/json',
            'X-Poserun-Signature': 'sha256=' + signature,
            'X-Poserun-Event': EVENT_TYPE,
            'User-Agent': 'poserun-webhook/%d' % EVENT_SCHEMA,
            # GitHub 标准头：与自定义头同值同算法，供 GitHub 格式校验的下游
            # （含 Hermes webhook 平台 github pin 路由）原生验签与事件路由。
            'X-Hub-Signature-256': 'sha256=' + signature,
            'X-GitHub-Event': EVENT_TYPE,
        })
        resp = conn.getresponse()
        status = resp.status
        # 排空响应体（不读取内容），避免连接半开。
        try:
            resp.read()
        except OSError:
            pass
        if 200 <= status < 300:
            return True, 'delivered'
        # 3xx 不跟随（http.client 原生不重定向）；其余非 2xx 同样终止。
        return False, 'http-status:%d' % status
    except Exception as exc:  # noqa: BLE001 — 吞错不阻塞是契约要求
        # 只记异常类型：不记录 URL 与异常文本（endpoint 属内网拓扑隐私）。
        log.warning('webhook 投递失败（不阻塞主流程）：%s', type(exc).__name__)
        return False, 'error:' + type(exc).__name__
    finally:
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass


def deliver(app, row, owner_id):
    """活动完成事件外推（事务提交后调用）。业务路径零网络 I/O。

    行为：
    - 未配置/未启用/端点被策略拒绝/demo 来源 → 立即返回，不建线程。
    - 通过校验 → 固定信号量 acquire_nowait：饱和丢弃（记日志），否则起 daemon
      线程投递（释放槽位在线程内完成）。
    返回 (dispatched: bool, reason: str)；绝不抛回主流程。
    """
    try:
        cfg = _resolve_config(app)
        if cfg is None:
            return False, 'disabled'
        # 源记录过滤：demo/演示数据不外推（与分享卡拒绝 demo 同口径）。
        if row.get('source') == 'demo':
            return False, 'filtered:demo'
        allowed, why = _endpoint_allowed(cfg['endpoint'], cfg['allow_lan'])
        if not allowed:
            # 端点被拒：不记录 URL（隐私），只记拒绝原因类型。
            log.warning('webhook 端点被安全策略拒绝：%s', why)
            return False, 'endpoint-rejected'
        event = build_event(row, owner_id, row.get('imported_at'))
        body = json.dumps(event, ensure_ascii=False, sort_keys=True,
                          separators=(',', ':')).encode('utf-8')
        signature = sign(cfg['secret'], body)
        if not _slots.acquire(blocking=False):
            log.warning('webhook 投递槽位饱和，丢弃事件（不阻塞业务）')
            return False, 'dropped:saturated'

        def _worker():
            try:
                _post_once(cfg, body, signature)
            finally:
                _slots.release()

        threading.Thread(target=_worker, name='running-webhook', daemon=True).start()
        return True, 'dispatched'
    except Exception:  # noqa: BLE001 — 外推失败不得影响活动入库
        return False, 'error'
