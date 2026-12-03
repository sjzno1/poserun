#!/usr/bin/env python3
"""poseRun 跑姿模型离线 A/B 影子比较 harness（nano n → small s）。

两种并列模式（影子比较，绝不换默认/碰生产）：
  production —— 生产全链路 CalibratedPoseAnalyzer：解码→主跑者连续锁定门→平滑→几何测量。
                报告失败率与锁定门通过行为（n/s 可能在不同样本被门拒绝）。
  detector   —— 检测器级影子 DetectorShadowAnalyzer：最大框单人选择（无连续锁定门）
                ＋与生产逐字节一致的确定性平滑/几何测量。隔离纯检测器差异，
                提供逐帧对齐的关键点/角度一致性证据。

唯一变量＝检测器权重：实例化分析器后仅替换 analyzer._yolo_model = TimedModel(YOLO(n或s))。
计时包装 predict 记录逐帧延迟与原始关键点；行输出记录平滑后关键点与角度。
预算仅在 harness 进程内放宽（一次性测量沙箱），绝不改仓库 config/生产预算。

红线：零生产接触（不连 192.168.1.24）；本地 ultralytics CPU 推理；不读用户私密视频；
      凭证不出本机。YOLO 走本机 CPU，与 6.4 oMLX 无关（oMLX 不能驱动 YOLO）；n/s=YOLO11-pose 档位，非 VLM。

用法：
  python tools/form_ab_shadow/run_ab.py --manifest <fx>/samples_manifest.json \
      --weights-n <repo>/data/models/yolo11n-pose.pt --weights-s <fx>/yolo11s-pose.pt --out <ops>/evidence
"""
from __future__ import annotations
import os
os.environ.setdefault('OMP_NUM_THREADS', '4')
os.environ.setdefault('MKL_NUM_THREADS', '4')
os.environ.setdefault('OPENBLAS_NUM_THREADS', '1')
import argparse, json, math, platform, resource, sys, time, hashlib
from pathlib import Path
from statistics import mean, median

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
import numpy as np
import torch
torch.set_num_threads(int(os.environ['OMP_NUM_THREADS']))
import cv2
from ultralytics import YOLO
import compute_budget
from compute_budget import Budget, Limits
from calibrated_analyzer import CalibratedPoseAnalyzer
from video_pipeline import process_video
from pose_analyzer import YOLO_POSE_LANDMARK_NAMES, PoseAnalyzer, Landmark
from gait_analyzer import MIN_VISIBILITY

ANG_KEYS = ['left_knee_angle', 'right_knee_angle', 'left_shin_angle', 'right_shin_angle',
            'left_shin_signed', 'right_shin_signed', 'knee_flexion', 'shin_angle', 'body_leang']


def sha256(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


class TimedModel:
    """包装 YOLO，计时 predict 并捕获原始关键点；返回真实 Results 供生产链路使用。"""
    def __init__(self, weight):
        self.model = YOLO(str(weight))
        self.predict_ms = []
        self.raw = []
        self.params = sum(p.numel() for p in self.model.parameters())

    def reset_capture(self):
        self.predict_ms = []
        self.raw = []

    def predict(self, frame, *a, **kw):
        t = time.perf_counter()
        results = self.model.predict(frame, *a, **kw)
        self.predict_ms.append((time.perf_counter() - t) * 1000.0)
        h, w = frame.shape[:2]
        rec = {'xy': None, 'conf': None, 'n_boxes': 0}
        try:
            r0 = results[0]
            rec['n_boxes'] = len(r0.boxes) if r0.boxes is not None else 0
            if r0.keypoints is not None and len(r0.keypoints) > 0:
                kp = r0.keypoints[0]
                xy = kp.xy[0].cpu().numpy()
                cf = kp.conf[0].cpu().numpy() if kp.conf is not None else np.ones(17)
                rec['xy'] = [[float(x) / w, float(y) / h] for x, y in xy]
                rec['conf'] = [float(c) for c in cf]
        except Exception:
            pass
        self.raw.append(rec)
        return results


class DetectorShadowAnalyzer(CalibratedPoseAnalyzer):
    """检测器级影子：最大框单人选择（无连续锁定门）＋生产平滑/测量。
    仅用于离线模型对比；不用于生产，不改变生产选择策略。"""
    def _begin_video(self):
        super()._reset_temporal()
        self._primary_subject = None  # process_video 据此跳过锁定门 finish 检查
        self._detection_status = 'no_pose'
        self._target_selection = None

    def _end_video(self):
        pass

    def _detect_landmarks(self, frame):
        if self._yolo_model is None:
            raise RuntimeError('姿态检测模型不可用')
        results = self._yolo_model.predict(frame, conf=0.05, verbose=False)
        h, w = frame.shape[:2]
        if not results or results[0].keypoints is None or len(results[0].keypoints) == 0:
            self._detection_status = 'no_pose'
            return None, 0
        r0 = results[0]
        kps = r0.keypoints
        # 选最大框单人（面积优先；无框时按平均置信度）
        idx = 0
        if r0.boxes is not None and len(r0.boxes) > 0:
            boxes = r0.boxes.xyxy.cpu().numpy()
            areas = (boxes[:, 2] - boxes[:, 0]) * (boxes[:, 3] - boxes[:, 1])
            idx = int(np.argmax(areas))
        else:
            confs = kps.conf.cpu().numpy() if kps.conf is not None else np.ones((len(kps), 17))
            idx = int(np.argmax(confs.mean(axis=1)))
        kp = kps[idx]
        xy = kp.xy[0].cpu().numpy()
        cf = kp.conf[0].cpu().numpy() if kp.conf is not None else np.ones(17)
        lms = [Landmark(name=nm, x=float(xy[i, 0]) / w, y=float(xy[i, 1]) / h,
                        z=0.0, visibility=float(cf[i]))
               for i, nm in enumerate(YOLO_POSE_LANDMARK_NAMES)]
        self._detection_status = 'detected'
        return lms, 0


def pct(vals, q):
    if not vals:
        return None
    s = sorted(vals); k = (len(s) - 1) * q
    f = math.floor(k); c = math.ceil(k)
    return s[int(k)] if f == c else s[f] + (s[c] - s[f]) * (k - f)


def rss_mb():
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024 * 1024)


def landmarks_to_dict(lms):
    return [{'name': lm.name, 'x': lm.x, 'y': lm.y, 'visibility': lm.visibility} for lm in (lms or [])]


def make_analyzer(mode, weight):
    analyzer = CalibratedPoseAnalyzer() if mode == 'production' else DetectorShadowAnalyzer()
    tm = TimedModel(weight)
    analyzer._yolo_model = tm
    return analyzer, tm


def run_arm(mode, weight, samples, budget_limits):
    out = {}
    rss0 = rss_mb()
    model_info = None
    for s in samples:
        name = s['name']
        analyzer, tm = make_analyzer(mode, weight)  # 每样本新建，避免跨样本时间状态污染
        model_info = {'path': str(weight), 'sha256': sha256(weight),
                      'bytes': Path(weight).stat().st_size, 'params': tm.params}
        token = compute_budget._context.set(Budget(budget_limits))
        rss_before = rss_mb()
        t0 = time.perf_counter()
        err = None; rows = []; meta = {}
        try:
            rows = process_video(analyzer, s['video'])
            meta = dict(getattr(analyzer, 'last_video_metadata', {}) or {})
        except Exception as e:
            err = {'type': type(e).__name__, 'msg': str(e)[:300]}
        wall = time.perf_counter() - t0
        compute_budget._context.reset(token)
        decoded = len(rows)
        detected = sum(bool(r.get('pose_detected')) for r in rows)
        frames = []
        for i, r in enumerate(rows):
            raw = tm.raw[i] if i < len(tm.raw) else {'xy': None, 'conf': None, 'n_boxes': 0}
            frames.append({'frame_index': r.get('frame_index', i),
                           'pose_detected': bool(r.get('pose_detected')),
                           'detection_status': r.get('detection_status'),
                           'landmarks': landmarks_to_dict(r.get('landmarks')),
                           'angles': {k: r.get(k) for k in ANG_KEYS},
                           'raw_xy': raw['xy'], 'raw_conf': raw['conf'],
                           'n_boxes': raw.get('n_boxes', 0),
                           'predict_ms': tm.predict_ms[i] if i < len(tm.predict_ms) else None})
        pms = [x for x in tm.predict_ms if x is not None]
        confs = [c for f in frames for c in (f['raw_conf'] or []) if c is not None]
        out[name] = {'decoded_frames': decoded, 'pose_detected_frames': detected,
                     'failure_rate': (1 - detected / decoded) if decoded else None,
                     'detection_status_counts': meta.get('detection_status_counts', {}),
                     'predict_ms': {'mean': mean(pms) if pms else None, 'median': median(pms) if pms else None,
                                    'p95': pct(pms, 0.95), 'max': max(pms) if pms else None,
                                    'sum': sum(pms) if pms else None, 'n': len(pms)},
                     'wall_s': wall, 'mean_raw_kpt_conf': mean(confs) if confs else None,
                     'peak_rss_mb': rss_mb(), 'rss_delta_mb': rss_mb() - rss_before,
                     'error': err, 'frames': frames}
    return {'model': model_info, 'rss_start_mb': rss0, 'samples': out}


def _diffs(nframes, sframes, idxs):
    kp_diffs = []; conf_diffs = []
    ang_diffs = {k: [] for k in ANG_KEYS}
    for idx in idxs:
        a, b = nframes[idx], sframes[idx]
        am = {l['name']: l for l in a['landmarks']}
        bm = {l['name']: l for l in b['landmarks']}
        for nm in YOLO_POSE_LANDMARK_NAMES:
            la, lb = am.get(nm), bm.get(nm)
            if la and lb and la['visibility'] >= MIN_VISIBILITY and lb['visibility'] >= MIN_VISIBILITY:
                kp_diffs.append(math.hypot(la['x'] - lb['x'], la['y'] - lb['y']))
                conf_diffs.append(abs(la['visibility'] - lb['visibility']))
        for k in ANG_KEYS:
            va, vb = a['angles'].get(k), b['angles'].get(k)
            if isinstance(va, (int, float)) and isinstance(vb, (int, float)):
                ang_diffs[k].append(abs(va - vb))
    ang_summary = {}
    for k, vals in ang_diffs.items():
        ang_summary[k] = ({'mean_abs_deg': mean(vals), 'max_abs_deg': max(vals),
                           'frac_gt_5deg': sum(v > 5 for v in vals) / len(vals), 'n': len(vals)}
                          if vals else None)
    return {'keypoint_norm_l2': {'mean': mean(kp_diffs) if kp_diffs else None,
                                 'max': max(kp_diffs) if kp_diffs else None,
                                 'p95': pct(kp_diffs, 0.95), 'n': len(kp_diffs)},
            'keypoint_conf_abs_diff_mean': mean(conf_diffs) if conf_diffs else None,
            'angle_abs_diff': ang_summary}


def consistency(nf, sf):
    nframes = {f['frame_index']: f for f in nf['frames']}
    sframes = {f['frame_index']: f for f in sf['frames']}
    common = sorted(set(nframes) & set(sframes))
    both = n_only = s_only = neither = 0
    both_idxs = []
    for idx in common:
        ad, bd = nframes[idx]['pose_detected'], sframes[idx]['pose_detected']
        if ad and bd:
            both += 1; both_idxs.append(idx)
        elif ad:
            n_only += 1
        elif bd:
            s_only += 1
        else:
            neither += 1
    union = both + n_only + s_only
    overall = _diffs(nframes, sframes, both_idxs)
    # 单人无歧义子集：两臂都检出且都恰好 1 个检测框（排除多人最大框选择伪影）
    single_idxs = [i for i in both_idxs
                   if nframes[i].get('n_boxes') == 1 and sframes[i].get('n_boxes') == 1]
    single = _diffs(nframes, sframes, single_idxs)
    single['frames'] = len(single_idxs)
    return {'aligned_frames': len(common), 'both_detected': both, 'n_only': n_only,
            's_only': s_only, 'neither': neither,
            'detection_agreement_rate': both / union if union else None,
            'multi_person_both_frames': both - len(single_idxs),
            'overall': overall, 'single_subject': single}


def oracle(sample, arm):
    gt_path = sample.get('ground_truth')
    if not gt_path:
        return None
    gt = json.loads(Path(gt_path).read_text())
    W, H = gt['width'], gt['height']
    angle_fn = PoseAnalyzer._calculate_angle_with_ground
    probe = object.__new__(PoseAnalyzer)
    math_err = []; det_err = {'left': [], 'right': []}
    frames = {f['frame_index']: f for f in arm['frames']}
    for gf in gt['frames']:
        i = gf['frame_index']; g = gf['gt']
        for side, ik in [('LEFT', 'left_shin_intent'), ('RIGHT', 'right_shin_intent')]:
            kn, an = g.get(side + '_KNEE'), g.get(side + '_ANKLE')
            if kn and an:
                ang = angle_fn(probe, Landmark('K', kn[0], kn[1], 0, 1), Landmark('A', an[0], an[1], 0, 1), W, H)
                if ang is not None:
                    math_err.append(abs(ang - gf['intent'][ik]))
        f = frames.get(i)
        if f and f['pose_detected']:
            for short, ik in [('left', 'left_shin_intent'), ('right', 'right_shin_intent')]:
                va = f['angles'].get(short + '_shin_angle')
                if isinstance(va, (int, float)):
                    det_err[short].append(abs(va - gf['intent'][ik]))
    return {'math_oracle_max_err_deg': max(math_err) if math_err else None,
            'math_oracle_mean_err_deg': mean(math_err) if math_err else None, 'math_oracle_n': len(math_err),
            'detector_shin_err_deg': {s: {'mean': mean(v) if v else None, 'max': max(v) if v else None, 'n': len(v)}
                                      for s, v in det_err.items()}}


def aggregate_mode(n_arm, s_arm, samples):
    res = {'models': {'n': n_arm['model'], 's': s_arm['model']}, 'samples': {}}
    for s in samples:
        nm = s['name']; na, sa = n_arm['samples'][nm], s_arm['samples'][nm]
        res['samples'][nm] = {
            'manifest': {k: s.get(k) for k in ('name', 'kind', 'license', 'artist', 'source_url', 'sha256', 'note', 'scale')},
            'n': {k: na[k] for k in na if k != 'frames'},
            's': {k: sa[k] for k in sa if k != 'frames'},
            'consistency': consistency(na, sa),
            'oracle_n': oracle(s, na), 'oracle_s': oracle(s, sa)}
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--manifest', required=True)
    ap.add_argument('--weights-n', required=True)
    ap.add_argument('--weights-s', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--modes', default='production,detector')
    args = ap.parse_args()
    manifest = json.loads(Path(args.manifest).read_text())
    samples = manifest['samples']
    out = Path(args.out); out.mkdir(parents=True, exist_ok=True)
    budget_limits = Limits(wall_seconds=600, max_frames=5000, max_total_frames=20000,
                           max_seconds=300, max_total_seconds=600)
    import ultralytics
    head = os.popen(f'git -C {REPO} rev-parse HEAD').read().strip()
    branch = os.popen(f'git -C {REPO} branch --show-current').read().strip()
    meta = {'timestamp': time.strftime('%Y-%m-%dT%H:%M:%S%z'), 'host': platform.node(),
            'platform': platform.platform(), 'cpu': platform.processor(), 'device': 'cpu',
            'torch_threads': torch.get_num_threads(), 'ultralytics_version': ultralytics.__version__,
            'torch_version': torch.__version__, 'opencv_version': cv2.__version__,
            'repo_head': head, 'branch': branch, 'budget_limits': vars(budget_limits),
            'min_visibility': MIN_VISIBILITY,
            'safety': {'production_contact': False, 'default_model_changed': False, 'private_video_used': False,
                       'inference': 'local ultralytics CPU',
                       'note': 'YOLO 走本机 CPU，与 6.4 oMLX 无关；n/s=YOLO11-pose 档位，非 VLM'}}
    results = {'meta': meta, 'modes': {}}
    for mode in args.modes.split(','):
        mode = mode.strip()
        print(f'[ab] mode={mode} nano(n) ...', flush=True)
        n_arm = run_arm(mode, args.weights_n, samples, budget_limits)
        print(f'[ab] mode={mode} small(s) ...', flush=True)
        s_arm = run_arm(mode, args.weights_s, samples, budget_limits)
        mres = aggregate_mode(n_arm, s_arm, samples)
        results['modes'][mode] = mres
        for nm, e in mres['samples'].items():
            (out / f'frames_{mode}_{nm}_n.json').write_text(json.dumps(n_arm['samples'][nm]['frames'], ensure_ascii=False))
            (out / f'frames_{mode}_{nm}_s.json').write_text(json.dumps(s_arm['samples'][nm]['frames'], ensure_ascii=False))
        # 控制台摘要
        print(f'\n==== mode={mode} ====')
        for nm, e in mres['samples'].items():
            n, s, c = e['n'], e['s'], e['consistency']
            npm, spm = n['predict_ms']['mean'], s['predict_ms']['mean']
            ratio = (spm / npm) if npm and spm else None
            fr_n = f"{n['failure_rate']:.3f}" if n['failure_rate'] is not None else 'NA'
            fr_s = f"{s['failure_rate']:.3f}" if s['failure_rate'] is not None else 'NA'
            print(f"[{nm}] decoded n={n['decoded_frames']} s={s['decoded_frames']} fail n={fr_n} s={fr_s} "
                  f"predict_ms n={npm:.1f} s={spm:.1f} ratio={ratio:.2f}x" if ratio else
                  f"[{nm}] decoded n={n['decoded_frames']} s={s['decoded_frames']} fail n={fr_n} s={fr_s}")
            print(f"   agree={c['detection_agreement_rate']} both={c['both_detected']} n_only={c['n_only']} s_only={c['s_only']} "
                  f"single_subject_frames={c['single_subject']['frames']} multi_both={c['multi_person_both_frames']}")
            for label, sub in [('overall', c['overall']), ('single', c['single_subject'])]:
                kp = sub['keypoint_norm_l2']
                print(f"   [{label}] kpt_l2_mean={kp['mean']}")
                for k in ('knee_flexion', 'shin_angle', 'body_leang'):
                    a = sub['angle_abs_diff'].get(k)
                    if a:
                        print(f"     {k} mean={a['mean_abs_deg']:.2f} max={a['max_abs_deg']:.2f} frac>5={a['frac_gt_5deg']:.2f} n={a['n']}")
            if n['error']: print(f"   n ERROR {n['error']['type']}")
            if s['error']: print(f"   s ERROR {s['error']['type']}")
    (out / 'ab_results.json').write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(f"\n[ab] evidence -> {out}/ab_results.json")


if __name__ == '__main__':
    main()
