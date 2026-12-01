# poseRun 跑姿模型离线 A/B 影子比较工具（n → s）

离线影子比较 YOLO11n-pose（nano，生产默认）与 YOLO11s-pose（small）的检测器质量与算力代价，
产出是否值得换默认模型的证据。**绝不换默认、绝不碰生产。**

## 安全边界（硬约束）

- 零生产接触：不连接生产实例地址，不写库、不重启、不改生产配置。
- 不换默认模型：生产 `PoseAnalyzer.MODEL_PATH` 仍硬编码 `data/models/yolo11n-pose.pt`，本工具不改它。
- 不读用户私密视频：样本仅本地合成 + Wikimedia Commons 公开许可文件（CC BY / CC BY-SA）。
- 本地推理：ultralytics CPU（本机 M4 Pro）。YOLO 走本机 CPU，**与 6.4 的 oMLX 无关**（oMLX 不能驱动 YOLO 权重）；
  任务背景里「跑姿走 VLM/oMLX」的描述与代码不符——实际跑姿推理是 YOLO11-pose，n/s 是 YOLO 档位而非 VLM。
- 凭证/密钥不出本机。
- 预算放宽仅在 harness 进程内（`compute_budget._context.set` 一次性测量沙箱），绝不改仓库 `config.py`/生产预算。

## 设计

唯一变量＝检测器权重。实例化生产分析器后，仅把 `analyzer._yolo_model` 替换为 `TimedModel(YOLO(n或s))`，
其余解码/选择/平滑/几何测量代码与生产逐字节一致。两臂对同一样本像素跑同一管线，差异即纯检测器差异。

两种并列模式：

- `production` —— 生产全链路 `CalibratedPoseAnalyzer`：解码 → 主跑者连续锁定门 → 确定性平滑 → 几何测量。
  报告失败率与锁定门通过行为（n/s 可能在不同样本被门拒绝）。
- `detector` —— 检测器级影子 `DetectorShadowAnalyzer`：最大框单人选择（**无连续锁定门**）＋与生产一致的平滑/测量。
  隔离纯检测器差异，提供逐帧对齐的关键点/角度一致性。一致性额外给出 `single_subject` 子集
  （两臂都检出且都恰好 1 个检测框），排除多人帧「最大框选错人」伪影。

记录维度：关键点归一化 L2 一致性、关节角度绝对差（knee_flexion/shin_angle/body_leang 及逐侧）、
原始置信度、逐帧 predict 延迟（mean/median/p95/max）、失败率、进程峰值 RSS、模型参数/权重字节/sha256。
合成样本附逐帧真值关节 → math oracle（验证几何数学）＋检测器恢复误差。

## 文件

- `make_samples.py` —— 生成 4 样本（synth_full / synth_small 合成＋真值；real_jog / real_distant 公开真人）＋ manifest。
- `run_ab.py` —— 双模式 A/B harness，输出 `ab_results.json` ＋逐帧 `frames_<mode>_<sample>_<n|s>.json`。

## 运行

```bash
cd /path/to/poserun
FX=/tmp/poserun-form-ab-shadow/fixtures
EV=/tmp/poserun-form-ab-shadow/evidence

# 1) 生成样本（需先下载公开素材到 FX，见 manifest 的 source_url）
python3 tools/form_ab_shadow/make_samples.py --fixtures-dir "$FX" \
    --jog-src "$FX/jogging_arakawa.webm" --distant-src "$FX/public_runner.webm" \
    --jog-start 60 --jog-end 210

# 2) 跑双模式 A/B（s 权重需先从 ultralytics release 下载到 FX/yolo11s-pose.pt）
python3 tools/form_ab_shadow/run_ab.py --manifest "$FX/samples_manifest.json" \
    --weights-n data/models/yolo11n-pose.pt --weights-s "$FX/yolo11s-pose.pt" \
    --out "$EV" --modes production,detector
```

线程环境在 import torch 前固定（OMP/MKL=4, OPENBLAS=1），两臂一致保证相对延迟可比。
绝对延迟绑定本机硬件；n/s 相对比值（实测 ~1.65x）可近似迁移到 NAS x86，但需另行核验。

## 样本许可

- real_jog: Wikimedia Commons `Jogging - near arakawa river - tokyo japan - 2022 may 3.webm`，CC BY 4.0，Nesnad。
- real_distant: Wikimedia Commons `Shikeishu running towards the ocean.webm`，CC BY-SA 4.0，Sparrow（麻雀）。
- synth_*: 本地确定性合成（运动学改编自 `tests/test_backend_e2e.py` 的 draw_runner），无外部许可。
