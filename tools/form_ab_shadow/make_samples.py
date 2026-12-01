#!/usr/bin/env python3
"""离线 A/B 影子比较 —— 样本生成器（只读公开素材 / 本地合成，零私密视频）。

产出 4 个样本（全部公开或合成，可复现）：
  synth_full   合成全身跑者 640x480 / 150 帧，附逐帧真值关节（oracle 层）
  synth_small  同一跑者缩小到 0.45（远景），附真值（尺度鲁棒性）
  real_jog     公开真人全身侧视慢跑（Wikimedia CC BY 4.0, Nesnad），截取连续片段
  real_distant 公开真人远景小剪影（Wikimedia CC BY-SA 4.0, Sparrow），小目标鲁棒性

红线：不读取任何用户私密视频；真实素材仅来自 Wikimedia Commons 公开许可文件。
合成跑者运动学改编自仓库 tests/test_backend_e2e.py 的 draw_runner（确定性）。
"""
from __future__ import annotations
import argparse, json, math, os, hashlib
from pathlib import Path
import numpy as np
import cv2

FPS = 30
N_FRAMES = 150
W, H = 640, 480
PERIOD = 60.0 / 170.0 * 2  # 170 步/分

# 与生产 pose_analyzer.YOLO_POSE_LANDMARK_NAMES 对齐的可用真值关节
GT_NAMES = ['NOSE', 'LEFT_SHOULDER', 'RIGHT_SHOULDER', 'LEFT_ELBOW', 'RIGHT_ELBOW',
            'LEFT_WRIST', 'RIGHT_WRIST', 'LEFT_HIP', 'RIGHT_HIP',
            'LEFT_KNEE', 'RIGHT_KNEE', 'LEFT_ANKLE', 'RIGHT_ANKLE']


def _leg(t, phase, support_shin=60.0, swing_shin=30.0):
    ph = (t / PERIOD + phase) % 1.0
    if ph < 0.6:
        return support_shin, support_shin
    return swing_shin, -swing_shin


def draw_runner(img, i, scale=1.0, ox=0.0, oy=0.0):
    """画一个填充躯干/头/四肢的跑者，返回归一化真值关节 + 意图小腿角。
    scale<1 模拟远景；ox/oy 为画面内平移偏移（像素）。"""
    t = i / FPS
    cx = 320 * scale + ox
    hip_y = (200 + int(10 * math.sin(2 * math.pi * t / PERIOD))) * scale + oy
    sh_y = 120 * scale + oy
    sh_x = cx - 12 * scale
    head = (sh_x - 4 * scale, sh_y - 34 * scale)
    L = 100.0 * scale

    def leg(hip_pt, phase):
        shin, signed = _leg(t, phase)
        rad = math.radians(abs(shin))
        dx = L * math.cos(rad) * (-1 if signed > 0 else 1)
        dy = L * math.sin(rad)
        knee = (hip_pt[0] + dx * 0.5, hip_pt[1] + dy * 0.5)
        ankle = (hip_pt[0] + dx, hip_pt[1] + dy)
        return knee, ankle, abs(shin)

    lh, rh = (cx - 20 * scale, hip_y), (cx + 20 * scale, hip_y)
    lk, la, l_shin = leg(lh, 0.0)
    rk, ra, r_shin = leg(rh, 0.5)
    arm_ph = (t / PERIOD) % 1.0
    sw = math.sin(2 * math.pi * arm_ph)
    l_elb = (sh_x - 18 * scale, sh_y + 34 * scale)
    l_wri = (sh_x - 18 * scale + (-24 * sw) * scale, sh_y + 34 * scale + (20 * sw) * scale)
    r_elb = (sh_x + 30 * scale, sh_y + 34 * scale)
    r_wri = (sh_x + 30 * scale + (24 * sw) * scale, sh_y + 34 * scale + (-20 * sw) * scale)

    torso = np.array([[sh_x - 22 * scale, sh_y], [sh_x + 30 * scale, sh_y],
                      [rh[0] + 16 * scale, hip_y + 8 * scale], [lh[0] - 16 * scale, hip_y + 8 * scale]], np.int32)
    cv2.fillPoly(img, [torso], (70, 110, 160))
    cv2.circle(img, (int(head[0]), int(head[1])), max(2, int(20 * scale)), (90, 140, 190), -1)
    thick = max(2, int(16 * scale))
    cv2.line(img, (int(sh_x), int(sh_y + 6 * scale)), (int(lh[0]), int(lh[1])), (70, 110, 160), thick, cv2.LINE_AA)
    cv2.line(img, (int(lh[0]), int(lh[1])), (int(lk[0]), int(lk[1])), (60, 95, 140), thick, cv2.LINE_AA)
    cv2.line(img, (int(lk[0]), int(lk[1])), (int(la[0]), int(la[1])), (60, 95, 140), max(2, int(14 * scale)), cv2.LINE_AA)
    cv2.line(img, (int(rh[0]), int(rh[1])), (int(rk[0]), int(rk[1])), (60, 95, 140), thick, cv2.LINE_AA)
    cv2.line(img, (int(rk[0]), int(rk[1])), (int(ra[0]), int(ra[1])), (60, 95, 140), max(2, int(14 * scale)), cv2.LINE_AA)
    cv2.line(img, (int(sh_x), int(sh_y)), (int(l_elb[0]), int(l_elb[1])), (80, 120, 170), max(2, int(14 * scale)), cv2.LINE_AA)
    cv2.line(img, (int(l_elb[0]), int(l_elb[1])), (int(l_wri[0]), int(l_wri[1])), (80, 120, 170), max(2, int(12 * scale)), cv2.LINE_AA)
    cv2.line(img, (int(sh_x + 30 * scale), int(sh_y)), (int(r_elb[0]), int(r_elb[1])), (80, 120, 170), max(2, int(14 * scale)), cv2.LINE_AA)
    cv2.line(img, (int(r_elb[0]), int(r_elb[1])), (int(r_wri[0]), int(r_wri[1])), (80, 120, 170), max(2, int(12 * scale)), cv2.LINE_AA)

    px = {'NOSE': head, 'LEFT_SHOULDER': (sh_x - 10 * scale, sh_y), 'RIGHT_SHOULDER': (sh_x + 18 * scale, sh_y),
          'LEFT_ELBOW': l_elb, 'RIGHT_ELBOW': r_elb, 'LEFT_WRIST': l_wri, 'RIGHT_WRIST': r_wri,
          'LEFT_HIP': lh, 'RIGHT_HIP': rh, 'LEFT_KNEE': lk, 'RIGHT_KNEE': rk,
          'LEFT_ANKLE': la, 'RIGHT_ANKLE': ra}
    gt = {k: [float(v[0]) / W, float(v[1]) / H] for k, v in px.items()}
    return gt, {'left_shin_intent': l_shin, 'right_shin_intent': r_shin}


def make_synth(path, gt_path, scale):
    fourcc = cv2.VideoWriter_fourcc(*'mp4v')
    vw = cv2.VideoWriter(str(path), fourcc, FPS, (W, H))
    gts = []
    for i in range(N_FRAMES):
        img = np.zeros((H, W, 3), np.uint8)
        img[:] = (40, 40, 40)
        cv2.line(img, (0, 430), (W, 430), (120, 120, 120), 2)
        # 远景跑者居中偏下，保持地面参考
        ox = (W * (1 - scale)) / 2 if scale < 1 else 0.0
        oy = (H * (1 - scale)) * 0.55 if scale < 1 else 0.0
        gt, intent = draw_runner(img, i, scale=scale, ox=ox, oy=oy)
        vw.write(img)
        gts.append({'frame_index': i, 'gt': gt, 'intent': intent})
    vw.release()
    gt_path.write_text(json.dumps({'fps': FPS, 'width': W, 'height': H, 'scale': scale,
                                   'frames': gts}, ensure_ascii=False))


def cut_clip(src, dst, start, end):
    c = cv2.VideoCapture(str(src))
    if not c.isOpened():
        raise RuntimeError(f'无法打开公开样本 {src}')
    fps = c.get(cv2.CAP_PROP_FPS) or FPS
    w = int(c.get(cv2.CAP_PROP_FRAME_WIDTH)); h = int(c.get(cv2.CAP_PROP_FRAME_HEIGHT))
    vw = cv2.VideoWriter(str(dst), cv2.VideoWriter_fourcc(*'mp4v'), fps, (w, h))
    c.set(cv2.CAP_PROP_POS_FRAMES, start)
    n = 0
    for k in range(start, end):
        ok, f = c.read()
        if not ok:
            break
        vw.write(f); n += 1
    vw.release(); c.release()
    return {'frames_written': n, 'fps': fps, 'width': w, 'height': h,
            'source_range': [start, end]}


def sha256(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--fixtures-dir', required=True)
    ap.add_argument('--jog-src', required=True, help='公开 jogging webm 路径')
    ap.add_argument('--distant-src', required=True, help='公开 distant webm 路径')
    ap.add_argument('--jog-start', type=int, default=60)
    ap.add_argument('--jog-end', type=int, default=210)
    args = ap.parse_args()
    fx = Path(args.fixtures_dir); fx.mkdir(parents=True, exist_ok=True)

    samples = []
    # 合成两臂
    for name, scale in [('synth_full', 1.0), ('synth_small', 0.45)]:
        vp = fx / f'{name}.mp4'; gp = fx / f'{name}_gt.json'
        make_synth(vp, gp, scale)
        samples.append({'name': name, 'kind': 'synthetic', 'video': str(vp),
                        'ground_truth': str(gp), 'scale': scale,
                        'sha256': sha256(vp), 'license': 'synthetic-local',
                        'note': '确定性合成跑者，附逐帧真值关节（oracle 层）'})
    # 真人全身侧视（截取连续片段）
    jog_dst = fx / 'real_jog.mp4'
    meta = cut_clip(args.jog_src, jog_dst, args.jog_start, args.jog_end)
    samples.append({'name': 'real_jog', 'kind': 'real-public', 'video': str(jog_dst),
                    'ground_truth': None, 'sha256': sha256(jog_dst),
                    'source_file': str(args.jog_src), 'source_sha256': sha256(args.jog_src),
                    'license': 'CC BY 4.0', 'artist': 'Nesnad',
                    'source_url': 'https://commons.wikimedia.org/wiki/File:Jogging_-_near_arakawa_river_-_tokyo_japan_-_2022_may_3.webm',
                    'clip': meta, 'note': '真人全身侧视慢跑，约20-26%画面高，含背景第二人（主跑者选择鲁棒性）'})
    # 真人远景小剪影（直接用源 webm，cv2 可读）
    samples.append({'name': 'real_distant', 'kind': 'real-public', 'video': str(args.distant_src),
                    'ground_truth': None, 'sha256': sha256(args.distant_src),
                    'license': 'CC BY-SA 4.0', 'artist': 'Sparrow (麻雀)',
                    'source_url': 'https://commons.wikimedia.org/wiki/File:Shikeishu_running_towards_the_ocean.webm',
                    'note': '真人远景小剪影（约3-5%画面高），小目标检测失败率鲁棒性'})

    manifest = {'fps_synthetic': FPS, 'samples': samples,
                'privacy': '零用户私密视频；真实素材仅 Wikimedia Commons 公开许可文件'}
    (fx / 'samples_manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
