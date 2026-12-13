# tools/detect-service — poseRun 远程帧批姿态检测服务（服务端）

M4 Pro 算力卸载（方案B）的**服务端**：NAS 生产 opencv 本地解码 → 无损传帧 →
本机钉版 opencv + YOLO pose 推理 → 回传全部候选关键点 → NAS 本地跑主体选择/平滑/测量。
客户端在仓库根 `remote_detect.py`；本目录代码**不属于 Flask 生产应用**，独立进程常驻（launchd），
不参与 `app.py` 的 import，避免与生产路径产生 import 歧义。

## 权威规格与契约（改动前必读）

- 响应契约：**以生产客户端 `remote_detect.py::_validate_and_store` 的逐字段断言为准**；
  可执行契约参考 `tests/test_remote_detect.py::mock_service` 与服务端单测 `tests/test_detect_service.py`
- 保真红线：推理调用必须与 `calibrated_analyzer.py::_detect_landmarks` 逐参数一致——
  `model.predict(frame, conf=0.05, verbose=False)`，**不传 imgsz**（默认 640）、**不传 device**（CPU）。
  任何偏离都会破坏与 NAS 本地路径的同像素可比性（`test_predict_kwargs_fidelity` 守门）。

## 运行（钉版环境，独立 venv）

- python 3.11.15 / numpy 1.26.4 / opencv-python-headless 4.10.0.84（与生产镜像同版本，保证
  PNG/raw 解码逐比特一致）/ torch 2.8.0 / ultralytics 8.3.199
- 权重 `yolo11n-pose.pt`（sha256 `869e83fc…` 前缀，启动时 `POSERUN_DETECT_EXPECTED_SHA256` 校验）
- 环境变量：`POSERUN_DETECT_WEIGHT`、`POSERUN_DETECT_TOKEN_FILE`（Bearer token，≥16 字符，
  与客户端一致，**绝不入库**）、`POSERUN_DETECT_BIND`/`_PORT`
  （示例绑定 192.168.1.40，端口默认 8765；请按实际网络设置绑定地址和允许网段）、`POSERUN_DETECT_ALLOWED_IPS`/`_ALLOWED_CIDRS`（默认仅 `192.168.1.0/24`）、
  `POSERUN_DETECT_MAX_QUEUE`（默认 4）、`POSERUN_DETECT_TIMEOUT_S`（默认 120）、`POSERUN_DETECT_CONF`（默认 0.05）
- 安全语义：仅绑内网网卡、源 IP/CIDR 白名单、Bearer 鉴权（hmac 常量时间比较）、请求体 ≤64MiB、
  单飞+有界队列（超载 503）、每请求推理预算（超时 504）、帧数据仅内存流转不落盘、
  token 与帧内容不写日志（访问日志整体禁用）
