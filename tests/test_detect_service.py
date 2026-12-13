"""服务端 tools/detect-service/service.py 单元测试（模型无关，无 GPU/无权重下载）。

覆盖（对应 2026-12-07 纳库切片验收面）：
- Bearer 鉴权：错 token / 缺 token → 401，且不触达模型
- 请求体上限：声明长度 >64MiB → 413，且不读净 body
- codec 分支：raw/zlib/png 经客户端 compress_frames 封帧后服务端解码逐比特无损
- 保真红线：model.predict 必须逐参数 (conf=0.05, verbose=False)，不传 imgsz/device
- 响应契约：与生产客户端 remote_detect._validate_and_store 逐字段一致（真实 validator）
- boxes/keypoints 行数不一致：400 fail-closed，绝不补零出 200
- 非有限值（NaN/Inf）兜底 0.0，响应 JSON 无 NaN/Infinity 字面量
- conf 整体缺失：conf_missing=true、visibility 回退 1.0、客户端 rec['conf'] is None
- 单飞门满载（max_queue=0 被占）→ 503 overloaded；释放后恢复 200
- /health、未知路径 404、空 body、截断 body、非法 codec/分辨率等 400 面

轻量 stub + 回环临时端口；不 import torch/ultralytics。
"""
import http.client
import importlib.util
import json
import sys
import threading
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
SERVICE_PATH = ROOT / 'tools' / 'detect-service' / 'service.py'

import remote_detect as rd  # noqa: E402  顶层仅 stdlib
from pose_analyzer import YOLO_POSE_LANDMARK_NAMES  # noqa: E402

TOKEN = 'unit-test-token-0123456789abcdef-poserun-detect'
BOUNDARY = 'poserun-unit-boundary'
H, W = 32, 24
INDICES = [0, 1]


# ---------------------------------------------------------------- helpers

def _load_service(tmp_path, monkeypatch, **extra_env):
    tok = tmp_path / 'token.txt'
    tok.write_text(TOKEN + '\n')
    weight = tmp_path / 'fake-yolo11n-pose.pt'
    weight.write_bytes(b'FAKE-WEIGHT-BYTES-FOR-HASH-ONLY')
    monkeypatch.setenv('POSERUN_DETECT_WEIGHT', str(weight))
    monkeypatch.setenv('POSERUN_DETECT_TOKEN_FILE', str(tok))
    monkeypatch.setenv('POSERUN_DETECT_BIND', '127.0.0.1')
    monkeypatch.setenv('POSERUN_DETECT_ALLOWED_CIDRS', '127.0.0.0/8')
    monkeypatch.setenv('POSERUN_DETECT_EXPECTED_SHA256', '')
    for key, val in extra_env.items():
        monkeypatch.setenv(key, val)
    spec = importlib.util.spec_from_file_location('poserun_detect_service', SERVICE_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # Cfg() 在此校验 env；不加载模型
    return mod


class _Kp:
    def __init__(self, xy, conf):
        self.xy, self.conf = xy, conf


class _Bx:
    def __init__(self, xyxy):
        self.xyxy = xyxy


class _Res:
    def __init__(self, keypoints=None, boxes=None):
        self.keypoints = keypoints
        self.boxes = boxes


class StubModel:
    """按帧弹出预置结果；记录 predict 的 kwargs 与收到的帧（copy）供无损断言。"""

    def __init__(self, per_frame=()):
        self.per_frame = list(per_frame)
        self.calls = []
        self.frames = []

    def parameters(self):
        return iter([type('_P', (), {'device': 'cpu'})()])

    def predict(self, frame, **kwargs):
        self.calls.append(dict(kwargs))
        self.frames.append(np.array(frame, copy=True))
        res = self.per_frame[len(self.calls) - 1]
        return [res]


def det(nc=1, xy_val=3.0, conf_val=0.9, with_boxes=True):
    xy = np.full((nc, 17, 2), float(xy_val), dtype=np.float32)
    conf = np.full((nc, 17), float(conf_val), dtype=np.float32)
    boxes = _Bx(np.tile([1.0, 2.0, float(W - 1), float(H - 1)], (nc, 1)).astype(np.float32)) \
        if with_boxes else None
    return _Res(keypoints=_Kp(xy, conf), boxes=boxes)


def make_frames(n=2, h=H, w=W):
    rng = np.random.RandomState(7)
    return [rng.randint(0, 256, (h, w, 3), dtype=np.uint8) for _ in range(n)]


def make_meta(codec='raw', indices=INDICES, height=H, width=W):
    return {'height': height, 'width': width, 'frame_indices': list(indices),
            'codec': codec, 'video_sha256': 'deadbeef' * 8, 'batch_id': 'unit-batch-1'}


def multipart_body(meta, blob):
    parts = [
        ('--%s\r\nContent-Disposition: form-data; name="meta"\r\n'
         'Content-Type: application/json\r\n\r\n' % BOUNDARY).encode()
        + json.dumps(meta).encode() + b'\r\n',
        ('--%s\r\nContent-Disposition: form-data; name="frames"\r\n'
         'Content-Type: application/octet-stream\r\n\r\n' % BOUNDARY).encode()
        + blob + b'\r\n',
        ('--%s--\r\n' % BOUNDARY).encode(),
    ]
    return b''.join(parts)


def _raw_request(port, body, *, token=TOKEN, path='/detect_frames', method='POST',
                 content_length=None):
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=15)
    headers = {}
    if token is not None:
        headers['Authorization'] = 'Bearer ' + token
    if method == 'POST':
        headers['Content-Type'] = 'multipart/form-data; boundary=' + BOUNDARY
    if content_length is None:
        conn.request(method, path, body=body, headers=headers)
    else:  # 声明长度与实际体不一致（413/截断探测）
        conn.putrequest(method, path)
        for k, v in headers.items():
            conn.putheader(k, v)
        conn.putheader('Content-Length', str(content_length))
        conn.endheaders(body if body is not None else b'')
    resp = conn.getresponse()
    raw = resp.read()
    conn.close()
    try:
        payload = json.loads(raw)
    except ValueError:
        payload = None
    return resp.status, payload, raw


class Harness:
    def __init__(self, mod, port):
        self.mod = mod
        self.port = port

    def post(self, meta, blob, **kw):
        return _raw_request(self.port, multipart_body(meta, blob), **kw)

    def post_raw(self, body=None, **kw):
        return _raw_request(self.port, body, **kw)

    def get(self, path, **kw):
        return _raw_request(self.port, None, method='GET', path=path, **kw)


@pytest.fixture
def serve(tmp_path, monkeypatch):
    opened = []

    def _serve(stub, **extra_env):
        mod = _load_service(tmp_path, monkeypatch, **extra_env)
        mod.load_model = lambda: stub
        from http.server import ThreadingHTTPServer
        srv = ThreadingHTTPServer(('127.0.0.1', 0), mod.Handler)
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        opened.append(srv)
        return Harness(mod, srv.server_address[1])

    yield _serve
    for srv in opened:
        srv.shutdown()
        srv.server_close()


# ---------------------------------------------------------------- 鉴权

def test_auth_missing_and_wrong_token_never_hits_model(serve):
    stub = StubModel([])
    h = serve(stub)
    blob, _ = rd.compress_frames(make_frames(2), 'raw')
    for tok in (None, 'wrong-token-1234567890'):
        st, body, _ = h.post(make_meta(), blob, token=tok)
        assert st == 401
        assert body == {'error': 'unauthorized'}
    assert h.mod.STATS['rejected_auth'] == 2
    assert stub.calls == []  # 未鉴权绝不触达模型


def test_health_requires_no_token_but_unknown_path_404(serve):
    stub = StubModel([])
    h = serve(stub)
    st, body, _ = h.get('/health', token=None)
    assert st == 200 and body['status'] == 'ok'
    assert body['service'] == 'poserun-detect'
    assert body['conf_threshold'] == 0.05
    assert body['weight_sha256'] == h.mod.CFG.weight_sha
    st, body, _ = h.get('/detect_frames', token=TOKEN)  # GET 到 POST 路径
    assert st == 404 and body['error'] == 'not_found'
    st, body, _ = h.post_raw(path='/bogus')
    assert st == 404


# ---------------------------------------------------------------- 请求体上限

def test_declared_body_over_64mib_rejected_413(serve):
    stub = StubModel([])
    h = serve(stub)
    st, body, _ = h.post_raw(content_length=h.mod.MAX_BODY_BYTES + 1)
    assert st == 413
    assert body['error'] == 'body_too_large'
    assert body['max_bytes'] == 64 * 1024 * 1024
    assert h.mod.STATS['rejected_size'] == 1
    assert stub.calls == []  # 不读净超限 body


def test_empty_and_truncated_body_400(serve):
    stub = StubModel([])
    h = serve(stub)
    st, body, _ = h.post_raw(body=b'', content_length=0)
    assert st == 400 and body['error'] == 'empty_body'
    # 截断体：裸 socket 半关写方向，服务端读到 EOF 后 got != length → 400
    import socket
    s = socket.create_connection(('127.0.0.1', h.port), timeout=10)
    s.sendall(b'POST /detect_frames HTTP/1.1\r\nHost: x\r\n'
              b'Authorization: Bearer ' + TOKEN.encode() + b'\r\n'
              b'Content-Type: multipart/form-data; boundary=x\r\n'
              b'Content-Length: 100000\r\n\r\nshort')
    s.shutdown(socket.SHUT_WR)
    data = b''
    while b'\r\n\r\n' not in data or b'{' not in data.split(b'\r\n\r\n', 1)[-1]:
        chunk = s.recv(65536)
        if not chunk:
            break
        data += chunk
    s.close()
    assert b' 400 ' in data.split(b'\r\n', 1)[0] and b'truncated_body' in data
    st, body, _ = h.post(make_meta(), b'')  # meta/frames part 缺失
    assert st == 400 and body['error'] == 'bad_payload'


# ---------------------------------------------------------------- codec 无损

@pytest.mark.parametrize('codec', ['raw', 'zlib', 'png'])
def test_codec_branches_lossless(serve, codec):
    frames = make_frames(2)
    stub = StubModel([det(nc=1), det(nc=2)])
    h = serve(stub)
    blob, raw_len = rd.compress_frames(frames, codec)
    st, body, _ = h.post(make_meta(codec=codec), blob)
    assert st == 200, body
    # 服务端解出的帧必须与 NAS 侧原帧逐比特一致（无损红线）
    assert len(stub.frames) == 2
    for seen, orig in zip(stub.frames, frames):
        assert seen.dtype == np.uint8 and seen.shape == (H, W, 3)
        assert (seen == orig).all()
    assert body['meta']['codec'] == codec
    assert body['meta']['candidates'] == 3  # 1 + 2
    assert h.mod.STATS['frames'] == 2


@pytest.mark.parametrize('codec', ['jpeg', 'gz', ''])
def test_unknown_codec_rejected_400(serve, codec):
    stub = StubModel([det()])
    h = serve(stub)
    blob, _ = rd.compress_frames(make_frames(2), 'raw')
    st, body, _ = h.post(make_meta(codec=codec), blob)
    assert st == 400 and body['error'] == 'bad_payload'
    assert 'codec' in body['detail']
    assert stub.calls == []


def test_bad_resolution_and_batch_size_400(serve):
    h = serve(StubModel([det()]))
    blob, _ = rd.compress_frames(make_frames(2), 'raw')
    st, body, _ = h.post({**make_meta(), 'height': 0}, blob)
    assert st == 400 and '分辨率非法' in body['detail']
    st, body, _ = h.post({**make_meta(), 'frame_indices': []}, blob)
    assert st == 400 and '批内帧数非法' in body['detail']


# ---------------------------------------------------------------- 保真红线

def test_predict_kwargs_fidelity(serve):
    stub = StubModel([det(), det()])
    h = serve(stub)
    blob, _ = rd.compress_frames(make_frames(2), 'zlib')
    st, _, _ = h.post(make_meta('zlib'), blob)
    assert st == 200
    # 与 calibrated_analyzer._detect_landmarks 逐参数一致：conf=0.05, verbose=False，
    # 不传 imgsz（默认 640）、不传 device（CPU）。任何新增 kwarg 都会破坏跨端像素可比性。
    assert stub.calls == [{'conf': 0.05, 'verbose': False}, {'conf': 0.05, 'verbose': False}]


# ---------------------------------------------------------------- 响应契约

def _client_validator_view(payload, indices):
    """用生产客户端真实 validator 消费响应；返回逐帧存储记录。

    _validate_and_store 挂在 RemoteBatchLandmarks 上（只依赖 self._frames），
    object.__new__ 绕过 __init__（仓库既有 oracle 测试同款手法）。
    """
    acc = object.__new__(rd.RemoteBatchLandmarks)
    acc._frames = {}
    acc._validate_and_store(payload, indices)
    return acc._frames


def test_response_passes_client_validate_and_store(serve):
    stub = StubModel([det(nc=1), det(nc=2)])
    h = serve(stub)
    blob, _ = rd.compress_frames(make_frames(2), 'zlib')
    st, body, _ = h.post(make_meta('zlib'), blob)
    assert st == 200
    # 顶层字段面 = validator 消费面
    for key in ('frame_indices', 'pose_detected', 'landmarks', 'xy_pixel',
                'boxes', 'conf_missing', 'boxes_missing', 'meta'):
        assert key in body, key
    assert body['frame_indices'] == INDICES
    frames = _client_validator_view(body, INDICES)  # 抛错即契约违例
    rec0, rec1 = frames[0], frames[1]
    assert rec0['xy'].shape == (1, 17, 2) and rec1['xy'].shape == (2, 17, 2)
    assert rec1['boxes'].shape == (2, 4)
    assert np.allclose(rec0['conf'], 0.9)
    assert rec0['pose_detected'] is True
    # 逐点结构：17 点、名称与顺序、归一化值与像素值同宽高等
    cand = body['landmarks'][0][0]
    assert [p['name'] for p in cand] == YOLO_POSE_LANDMARK_NAMES
    for p in cand:
        assert p['x'] == pytest.approx(3.0 / W) and p['y'] == pytest.approx(3.0 / H)
        assert p['z'] == 0.0 and p['visibility'] == pytest.approx(0.9)
        assert all(isinstance(p[f], float) for f in ('x', 'y', 'z', 'visibility'))
    assert body['xy_pixel'][0][0] == [[3.0, 3.0]] * 17  # 帧→候选→17 行 [px,py]
    assert body['boxes'][0] == [[1.0, 2.0, float(W - 1), float(H - 1)]]
    # meta 面（客户端 stats 消费 predict_s/decompress_s，排障消费 model_sha256 等）
    meta = body['meta']
    for key in ('predict_s', 'decompress_s', 'device', 'model_sha256', 'video_sha256',
                'batch_id', 'codec', 'conf_threshold', 'versions', 'frames', 'candidates'):
        assert key in meta, key
    assert meta['device'] == 'cpu' and meta['batch_id'] == 'unit-batch-1'


def test_no_pose_frame_contract(serve):
    stub = StubModel([_Res(keypoints=None, boxes=None), det(nc=1)])
    h = serve(stub)
    blob, _ = rd.compress_frames(make_frames(2), 'raw')
    st, body, _ = h.post(make_meta(), blob)
    assert st == 200
    assert body['pose_detected'] == [False, True]
    assert body['landmarks'][0] == [] and body['xy_pixel'][0] == [] and body['boxes'][0] == []
    assert body['conf_missing'][0] is True and body['boxes_missing'][0] is True
    frames = _client_validator_view(body, INDICES)
    assert frames[0]['pose_detected'] is False


def test_boxes_missing_channel_keeps_zero_boxes_and_validator_ok(serve):
    stub = StubModel([det(nc=2, with_boxes=False)])
    h = serve(stub)
    blob, _ = rd.compress_frames(make_frames(1) + make_frames(1), 'raw')
    st, body, _ = h.post({**make_meta(), 'frame_indices': [0]}, blob[:H * W * 3])
    assert st == 200
    assert body['boxes_missing'] == [True]
    assert body['boxes'][0] == [[0.0, 0.0, 0.0, 0.0], [0.0, 0.0, 0.0, 0.0]]
    frames = _client_validator_view(body, [0])
    assert frames[0]['boxes'] is None  # 缺 boxes 走显式通道，NAS 侧按无框处理


# ---------------------------------------------------------------- fail-closed 与兜底

def test_boxes_keypoints_row_mismatch_400_never_zero_padded(serve):
    # keypoints 2 个候选，boxes 只 1 行 —— 对齐假设被破坏，必须整单失败而非补零
    res = _Res(keypoints=_Kp(np.full((2, 17, 2), 3.0, np.float32),
                             np.full((2, 17), 0.9, np.float32)),
               boxes=_Bx(np.tile([1.0, 2.0, 20.0, 30.0], (1, 1)).astype(np.float32)))
    stub = StubModel([res, res])
    h = serve(stub)
    blob, _ = rd.compress_frames(make_frames(2), 'raw')
    st, body, _ = h.post(make_meta(), blob)
    assert st == 400
    assert body['error'] == 'bad_payload'
    assert '行数不一致' in body['detail']
    assert 'landmarks' not in body  # 绝不返回补零后的 200 载荷


def test_nonfinite_values_fallback_zero(serve):
    xy = np.full((1, 17, 2), 3.0, np.float32)
    xy[0][5] = (np.nan, np.inf)
    conf = np.full((1, 17), 0.9, np.float32)
    conf[0][3] = np.nan
    boxes = np.tile([1.0, -np.inf, 20.0, 30.0], (1, 1)).astype(np.float32)
    res = _Res(keypoints=_Kp(xy, conf), boxes=_Bx(boxes))
    stub = StubModel([res, res])
    h = serve(stub)
    blob, _ = rd.compress_frames(make_frames(2), 'raw')
    st, body, raw = h.post(make_meta(), blob)
    assert st == 200
    cand = body['landmarks'][0][0]
    assert cand[5]['x'] == 0.0 and cand[5]['y'] == 0.0
    assert cand[5]['visibility'] == pytest.approx(0.9)
    assert cand[3]['visibility'] == 0.0
    assert body['xy_pixel'][0][0][5] == [0.0, 0.0]  # 帧→候选→点 5 兜底
    assert body['boxes'][0][0] == [1.0, 0.0, 20.0, 30.0]
    # 响应必须严格 JSON（无 NaN/Infinity 字面量），否则客户端 json.loads 语义未定义
    assert b'NaN' not in raw and b'Infinity' not in raw
    _client_validator_view(body, INDICES)  # 非有限值若漏进响应，validator 会拒


def test_conf_missing_sets_flag_and_fallback_visibility(serve):
    stub = StubModel([_Res(keypoints=_Kp(np.full((1, 17, 2), 3.0, np.float32), None),
                           boxes=_Bx(np.tile([1.0, 2.0, 20.0, 30.0], (1, 1)).astype(np.float32))),
                     det(nc=1)])
    h = serve(stub)
    blob, _ = rd.compress_frames(make_frames(2), 'raw')
    st, body, _ = h.post(make_meta(), blob)
    assert st == 200
    assert body['conf_missing'] == [True, False]
    assert all(p['visibility'] == 1.0 for p in body['landmarks'][0][0])
    frames = _client_validator_view(body, INDICES)
    assert frames[0]['conf'] is None   # NAS 侧据此回退 1.0（不伪装成检测置信度）
    assert frames[1]['conf'] is not None


# ---------------------------------------------------------------- 单飞门

def test_overload_503_when_gate_busy_and_recovers_after_release(serve):
    stub = StubModel([det(), det()])
    h = serve(stub, POSERUN_DETECT_MAX_QUEUE='0')  # 1 在飞 + 0 排队
    blob, _ = rd.compress_frames(make_frames(2), 'raw')
    assert h.mod.gate_acquire() is True  # 测试线程占住在飞槽，模拟另一请求
    st, body, _ = h.post(make_meta(), blob)
    assert st == 503 and body['error'] == 'overloaded'
    assert body['max_queue'] == 0
    assert h.mod.STATS['overload'] == 1
    h.mod.gate_release()
    st, body, _ = h.post(make_meta(), blob)
    assert st == 200
    assert h.mod.STATS['requests'] == 1


def test_inference_over_budget_504(serve):
    # budget=0 → 首帧前 deadline 已过，TimeoutError 必须分类为 504 而非 500
    stub = StubModel([det(), det()])
    h = serve(stub, POSERUN_DETECT_TIMEOUT_S='0')
    blob, _ = rd.compress_frames(make_frames(2), 'raw')
    st, body, _ = h.post(make_meta(), blob)
    assert st == 504
    assert body['error'] == 'inference_timeout' and body['budget_s'] == 0.0


def test_source_not_allowed_403(serve):
    # 白名单不含回环：/health→403，/detect_frames→403（源检查先于鉴权），且不触模型
    stub = StubModel([])
    h = serve(stub, POSERUN_DETECT_ALLOWED_CIDRS='10.255.255.1/32')
    st, body, _ = h.get('/health', token=None)
    assert st == 403 and body['error'] == 'source_not_allowed'
    blob, _ = rd.compress_frames(make_frames(2), 'raw')
    st, body, _ = h.post(make_meta(), blob)
    assert st == 403 and body['error'] == 'source_not_allowed'
    assert stub.calls == []
