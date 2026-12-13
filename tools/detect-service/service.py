#!/usr/bin/env python3.11
"""poseRun 远程帧批姿态检测服务（方案B Phase3 重建版）。

规格权威：DESIGN-FRAMES.md —— NAS 生产 opencv 4.10.0.84 本地解码 → 无损传帧 →
本机钉版 opencv 预处理 + YOLO → 回传全部候选关键点 → NAS 本地跑主体选择/平滑/测量。

契约以生产客户端 remote_detect.py 的 `_validate_and_store` 断言为准（逐字段）；
检测调用与生产本地路径 calibrated_analyzer._detect_landmarks 逐参数一致：

    model.predict(frame, conf=0.05, verbose=False)

  * 不传 imgsz —— 用 ultralytics 默认 640，与生产本地路径相同
  * 不传 device —— M4 上 ultralytics 默认落 CPU（Phase1 基准已证 CPU 最优）
  * 归一化 x=px/w、y=py/h 用 Python float 除法，与本地 float(sel_xy[i][0])/w 同值
  * visibility=float(conf[i])；conf 整体缺失时置 conf_missing，由 NAS 侧回退 1.0

安全：仅绑内网网卡、仅接受白名单源、Bearer token 鉴权、请求体上限 64MiB、
单飞+有界队列、每请求预算超时、帧数据只在内存中流转不落盘、token 与帧内容不写日志。
"""
import email.parser
import email.policy
import hashlib
import hmac
import ipaddress
import json
import math
import os
import sys
import threading
import time
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MAX_BODY_BYTES = 64 * 1024 * 1024          # 与客户端 MAX_BODY_BYTES 一致
LANDMARK_COUNT = 17
CODECS = ('raw', 'zlib', 'png', 'zstd')
YOLO_POSE_LANDMARK_NAMES = [                # 与 pose_analyzer.YOLO_POSE_LANDMARK_NAMES 同序
    'NOSE', 'LEFT_EYE', 'RIGHT_EYE', 'LEFT_EAR', 'RIGHT_EAR',
    'LEFT_SHOULDER', 'RIGHT_SHOULDER', 'LEFT_ELBOW', 'RIGHT_ELBOW',
    'LEFT_WRIST', 'RIGHT_WRIST', 'LEFT_HIP', 'RIGHT_HIP',
    'LEFT_KNEE', 'RIGHT_KNEE', 'LEFT_ANKLE', 'RIGHT_ANKLE',
]
START = time.time()

CONF = float(os.environ.get('POSERUN_DETECT_CONF', '0.05'))   # 生产阈值，含背景/竞争者


class Cfg:
    def __init__(self):
        self.bind = os.environ.get('POSERUN_DETECT_BIND', '192.168.1.40')
        self.port = int(os.environ.get('POSERUN_DETECT_PORT', '8765'))
        self.weight = os.environ.get('POSERUN_DETECT_WEIGHT', '')
        self.token_file = os.environ.get('POSERUN_DETECT_TOKEN_FILE', '')
        self.max_queue = int(os.environ.get('POSERUN_DETECT_MAX_QUEUE', '4'))
        self.budget_s = float(os.environ.get('POSERUN_DETECT_TIMEOUT_S', '120'))
        self.expected_sha = os.environ.get('POSERUN_DETECT_EXPECTED_SHA256', '').strip()
        self.allowed_ips = {s.strip() for s in
                            os.environ.get('POSERUN_DETECT_ALLOWED_IPS', '').split(',')
                            if s.strip()}
        nets = os.environ.get('POSERUN_DETECT_ALLOWED_CIDRS', '192.168.1.0/24')
        self.allowed_nets = [ipaddress.ip_network(s.strip(), strict=False)
                             for s in nets.split(',') if s.strip()]
        if not self.weight or not os.path.isfile(self.weight):
            raise SystemExit('FATAL POSERUN_DETECT_WEIGHT missing or not a file')
        if not self.token_file or not os.path.isfile(self.token_file):
            raise SystemExit('FATAL POSERUN_DETECT_TOKEN_FILE missing or not a file')
        with open(self.token_file, 'r', encoding='utf-8') as f:
            self.token = f.read().strip()
        if len(self.token) < 16:
            raise SystemExit('FATAL token too short')
        self.weight_sha = hashlib.sha256(open(self.weight, 'rb').read()).hexdigest()
        if self.expected_sha and self.weight_sha != self.expected_sha:
            raise SystemExit('FATAL WEIGHT_MISMATCH %s != %s' % (self.weight_sha, self.expected_sha))


CFG = Cfg()
STATS = {'requests': 0, 'frames': 0, 'rejected_auth': 0, 'rejected_source': 0,
         'rejected_size': 0, 'overload': 0, 'errors': 0, 'last_error': None,
         'last_predict_s': None, 'last_batch': None}
_gate_cv = threading.Condition()
_active = 0
_waiting = 0
_model = None
_model_lock = threading.Lock()      # 单飞推理（YOLO predictor 非线程安全）
VERSIONS = {}


def allow_source(ip_str):
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    if ip_str in CFG.allowed_ips:
        return True
    return any(addr in net for net in CFG.allowed_nets)


def gate_acquire():
    """1 in-flight + at most max_queue waiting; else False -> 503."""
    global _active, _waiting
    with _gate_cv:
        if _active + _waiting >= 1 + CFG.max_queue:
            return False
        _waiting += 1
        while _active:
            _gate_cv.wait()
        _waiting -= 1
        _active = 1
        return True


def gate_release():
    global _active
    with _gate_cv:
        _active = 0
        _gate_cv.notify_all()


def load_model():
    global _model
    with _model_lock:
        if _model is not None:
            return _model
        import numpy as np
        import torch
        import cv2
        import ultralytics
        from ultralytics import YOLO
        t0 = time.perf_counter()
        m = YOLO(CFG.weight, task='pose')
        # warm-up: 让 ultralytics 完成一次性初始化，首请求不承担 build 成本
        m.predict(np.zeros((480, 640, 3), dtype=np.uint8), conf=CONF, verbose=False)
        VERSIONS.update({'opencv': cv2.__version__, 'numpy': np.__version__,
                         'torch': torch.__version__, 'ultralytics': ultralytics.__version__,
                         'python': sys.version.split()[0],
                         'threads': torch.get_num_threads()})
        _model = m
        log('MODEL_OK load_s=%.2f weight_sha256=%s versions=%s'
            % (time.perf_counter() - t0, CFG.weight_sha[:16], VERSIONS))
        return m


def log(msg):
    print('[%s] %s' % (time.strftime('%Y-%m-%dT%H:%M:%S%z'), msg), flush=True)


def _finite(v, default=0.0):
    v = float(v)
    return v if math.isfinite(v) else default


def _build_multipart_parser(content_type, body):
    msg = email.parser.BytesParser(policy=email.policy.default).parsebytes(
        b'Content-Type: ' + content_type.encode() + b'\r\nMIME-Version: 1.0\r\n\r\n' + body)
    parts = {}
    for part in msg.iter_parts():
        name = part.get_param('name', header='content-disposition')
        if name:
            parts[name] = part.get_payload(decode=True)
    if 'meta' not in parts or 'frames' not in parts:
        raise ValueError('multipart 缺少 meta/frames part')
    return json.loads(parts['meta'].decode()), parts['frames']


def _decode_frames(blob, codec, count, height, width):
    """与生产 remote_detect.decompress_frames 等价（同一无损语义）。"""
    import numpy as np
    expected = count * height * width * 3
    if codec == 'raw':
        raw = blob
    elif codec == 'zlib':
        d = zlib.decompressobj()
        raw = d.decompress(blob, expected + 1)
        if not d.eof or len(raw) != expected:
            raise ValueError('zlib 解压字节数 %d != 期望 %d' % (len(raw), expected))
    elif codec == 'png':
        import cv2
        frames, i = [], 0
        for _ in range(count):
            if i + 4 > len(blob):
                raise ValueError('PNG 流截断')
            n = int.from_bytes(blob[i:i + 4], 'big')
            i += 4
            if i + n > len(blob):
                raise ValueError('PNG 帧截断')
            img = cv2.imdecode(np.frombuffer(blob[i:i + n], dtype=np.uint8), cv2.IMREAD_COLOR)
            if img is None or img.shape != (height, width, 3):
                raise ValueError('PNG 解码形状不符')
            frames.append(img)
            i += n
        if i != len(blob):
            raise ValueError('PNG 流有多余字节')
        return np.stack(frames)
    elif codec == 'zstd':
        import zstandard
        raw = zstandard.ZstdDecompressor().decompress(blob, max_output_size=expected)
    else:
        raise ValueError('未知 codec: %s' % codec)
    if len(raw) != expected:
        raise ValueError('解压字节数 %d != 期望 %d' % (len(raw), expected))
    return np.frombuffer(raw, dtype=np.uint8).reshape(count, height, width, 3).copy()


def detect_batch(meta, blob, deadline):
    """返回响应 dict；契约违规抛 ValueError（->400）。"""
    import numpy as np
    height = int(meta['height'])
    width = int(meta['width'])
    indices = list(meta['frame_indices'])
    codec = str(meta.get('codec', 'raw')).lower()
    if codec not in CODECS:
        raise ValueError('未知 codec')
    if not (1 <= height <= 8192 and 1 <= width <= 8192):
        raise ValueError('分辨率非法')
    if not (1 <= len(indices) <= 512):
        raise ValueError('批内帧数非法')
    t_dec = time.perf_counter()
    frames = _decode_frames(blob, codec, len(indices), height, width)
    decompress_s = time.perf_counter() - t_dec
    model = load_model()
    device = str(next(model.parameters()).device)

    landmarks_all, xy_all, boxes_all = [], [], []
    pose_detected, conf_missing, boxes_missing = [], [], []
    predict_s = 0.0
    for k, frame in enumerate(frames):
        if time.perf_counter() > deadline:
            raise TimeoutError('批推理超预算')
        t0 = time.perf_counter()
        results = model.predict(frame, conf=CONF, verbose=False)
        predict_s += time.perf_counter() - t0
        res = results[0] if results else None
        pts = getattr(res, 'keypoints', None) if res is not None else None
        xy = getattr(pts, 'xy', None) if pts is not None else None
        conf = getattr(pts, 'conf', None) if pts is not None else None
        bx = getattr(getattr(res, 'boxes', None), 'xyxy', None) if res is not None else None

        if xy is None:
            landmarks_all.append([]); xy_all.append([]); boxes_all.append([])
            pose_detected.append(False); conf_missing.append(conf is None)
            boxes_missing.append(bx is None)
            continue
        xy_np = xy.cpu().numpy() if hasattr(xy, 'cpu') else np.asarray(xy, dtype=np.float32)
        nc = int(xy_np.shape[0])
        if conf is None:
            conf_np = None
            conf_missing.append(True)
        else:
            conf_np = conf.cpu().numpy() if hasattr(conf, 'cpu') else np.asarray(conf, dtype=np.float32)
            conf_missing.append(False)
        if bx is None:
            box_np = None
            boxes_missing.append(True)
        else:
            box_np = bx.cpu().numpy() if hasattr(bx, 'cpu') else np.asarray(bx, dtype=np.float32)
            boxes_missing.append(False)
            # 生产本地把同一 results 的 boxes 与 keypoints 一起交给 selector；行数不一致
            # 说明候选对齐假设被破坏，绝不静默补零 —— fail-closed 整单失败。
            if box_np.shape[0] != nc:
                raise ValueError('boxes/keypoints 行数不一致 %d!=%d' % (box_np.shape[0], nc))

        cands, xys, bxs = [], [], []
        for c in range(nc):
            pts_out, px_out = [], []
            for j in range(LANDMARK_COUNT):
                px = _finite(xy_np[c][j][0])
                py = _finite(xy_np[c][j][1])
                vis = 1.0 if conf_np is None else _finite(conf_np[c][j])
                pts_out.append({'name': YOLO_POSE_LANDMARK_NAMES[j],
                                'x': _finite(px / width), 'y': _finite(py / height),
                                'z': 0.0, 'visibility': _finite(vis)})
                px_out.append([px, py])
            cands.append(pts_out)
            xys.append(px_out)
            bxs.append([_finite(v) for v in box_np[c]] if box_np is not None else [0.0] * 4)
        landmarks_all.append(cands)
        xy_all.append(xys)
        boxes_all.append(bxs)
        pose_detected.append(nc > 0)

    del frames
    return {
        'frame_indices': indices,
        'pose_detected': pose_detected,
        'landmarks': landmarks_all,
        'xy_pixel': xy_all,
        'boxes': boxes_all,
        'conf_missing': conf_missing,
        'boxes_missing': boxes_missing,
        'meta': {
            'predict_s': round(predict_s, 6),
            'decompress_s': round(decompress_s, 6),
            'device': device,
            'model_sha256': CFG.weight_sha,
            'video_sha256': meta.get('video_sha256', ''),
            'batch_id': meta.get('batch_id', ''),
            'codec': codec,
            'conf_threshold': CONF,
            'versions': VERSIONS,
            'frames': len(indices),
            'candidates': sum(len(x) for x in landmarks_all),
        },
    }


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server_version = 'poserun-detect/1.0'

    def log_message(self, fmt, *args):
        pass  # 默认访问日志会带上请求头，禁用

    def _send(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _authed(self):
        got = self.headers.get('Authorization', '')
        return hmac.compare_digest(got, 'Bearer ' + CFG.token)

    def do_GET(self):
        if self.path.split('?')[0] != '/health':
            self._send(404, {'error': 'not_found'})
            return
        if not allow_source(self.client_address[0]):
            STATS['rejected_source'] += 1
            self._send(403, {'error': 'source_not_allowed'})
            return
        with _gate_cv:
            waiting = _waiting
            active = _active
        self._send(200, {
            'status': 'ok', 'service': 'poserun-detect', 'pid': os.getpid(),
            'uptime_s': round(time.time() - START, 1),
            'weight_sha256': CFG.weight_sha, 'conf_threshold': CONF,
            'bind': '%s:%d' % (CFG.bind, CFG.port),
            'model_loaded': _model is not None, 'versions': VERSIONS,
            'requests': STATS['requests'], 'frames': STATS['frames'],
            'active': active, 'waiting': waiting,
            'max_queue': CFG.max_queue, 'budget_s': CFG.budget_s,
            'rejected': {k: v for k, v in STATS.items()
                         if k.startswith('rejected') or k == 'overload'},
            'last_error': STATS['last_error'], 'last_predict_s': STATS['last_predict_s'],
        })

    def do_POST(self):
        peer = self.client_address[0]
        if self.path.split('?')[0] != '/detect_frames':
            self._send(404, {'error': 'not_found'})
            return
        if not allow_source(peer):
            STATS['rejected_source'] += 1
            self.close_connection = True
            self._send(403, {'error': 'source_not_allowed'})
            return
        if not self._authed():
            STATS['rejected_auth'] += 1
            self._send(401, {'error': 'unauthorized'})
            return
        try:
            length = int(self.headers.get('Content-Length', '0'))
        except ValueError:
            self._send(400, {'error': 'bad_content_length'})
            return
        if length <= 0:
            self._send(400, {'error': 'empty_body'})
            return
        if length > MAX_BODY_BYTES:
            STATS['rejected_size'] += 1
            self.close_connection = True      # body 过大不可读净，关闭连接保语义
            self._send(413, {'error': 'body_too_large', 'max_bytes': MAX_BODY_BYTES})
            return
        chunks, got = [], 0
        while got < length:
            want = min(1 << 20, length - got)
            buf = self.rfile.read(want)
            if not buf:
                break
            chunks.append(buf)
            got += len(buf)
        if got != length:
            self.close_connection = True
            self._send(400, {'error': 'truncated_body'})
            return
        body = b''.join(chunks)
        del chunks

        if not gate_acquire():
            STATS['overload'] += 1
            self._send(503, {'error': 'overloaded', 'max_queue': CFG.max_queue})
            return
        deadline = time.perf_counter() + CFG.budget_s
        try:
            try:
                meta, blob = _build_multipart_parser(
                    self.headers.get('Content-Type', ''), body)
            except Exception as exc:
                self._send(400, {'error': 'bad_payload', 'detail': str(exc)[:400]})
                return
            del body  # 帧数据只在内存中流转，不落盘
            try:
                payload = detect_batch(meta, blob, deadline)
            except TimeoutError:
                self._send(504, {'error': 'inference_timeout', 'budget_s': CFG.budget_s})
                return
            except ValueError as exc:
                self._send(400, {'error': 'bad_payload', 'detail': str(exc)[:400]})
                return
            except Exception as exc:
                STATS['errors'] += 1
                STATS['last_error'] = '%s: %s' % (type(exc).__name__, str(exc)[:200])
                log('ERROR batch_id=%s %s' % (meta.get('batch_id', '?'), STATS['last_error']))
                self._send(500, {'error': 'internal', 'kind': type(exc).__name__})
                return
            STATS['requests'] += 1
            nf = len(payload['frame_indices'])
            del blob
            STATS['frames'] += nf
            STATS['last_predict_s'] = payload['meta']['predict_s']
            STATS['last_batch'] = {'batch_id': payload['meta']['batch_id'],
                                   'frames': nf, 'candidates': payload['meta']['candidates']}
            log('OK batch_id=%s frames=%d cand=%d predict_s=%.3f decompress_s=%.3f peer=%s'
                % (payload['meta']['batch_id'], nf, payload['meta']['candidates'],
                   payload['meta']['predict_s'], payload['meta']['decompress_s'], peer))
            self._send(200, payload)
        finally:
            gate_release()


def main():
    log('STARTING bind=%s:%d lan=%s allowed_ips=%s weight=%s sha=%s'
        % (CFG.bind, CFG.port, ','.join(str(n) for n in CFG.allowed_nets),
           ','.join(sorted(CFG.allowed_ips)) or '-', os.path.basename(CFG.weight),
           CFG.weight_sha[:16]))
    print('WEIGHT_OK', CFG.weight_sha, flush=True)
    load_model()
    srv = ThreadingHTTPServer((CFG.bind, CFG.port), Handler)
    srv.daemon_threads = True
    log('LISTENING %s:%d' % (CFG.bind, CFG.port))
    srv.serve_forever()


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        pass
