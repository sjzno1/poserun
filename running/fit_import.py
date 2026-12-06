"""FIT summary import. Original GPS bytes never published or persisted in P1.

r22 additive：`parse_fit` 摘要契约一字未改（调用方仍拿 dict）；新增
`parse_fit_with_laps` 在同一次解析里顺带产出逐圈（Lap 消息 → laps 列表），
避免一个文件解析两遍。圈键集与 `track_import._tcx_lap` 严格对齐
（lap_index/start_time/distance_m/duration_s/avg_hr），laps 表列不动（无迁移）。

r25 additive：海拔回填。`_parse_fit` 新增第三参 `want_elevation=False`（默认关），
为 True 时摘要多一个 `elevation_gain_m` 键（米，float）。口径＝设备累计爬升
`total_ascent`（Session 优先，缺则 Lap 加总），**绝不**从 record 逐点高程累加：
2026-12-03 生产只读探针实测真机 session 12/33 m，而逐点正增量累加给 152.2/159.0 m
（GPS 高程抖动，12–13 倍），见 round-25/PROBE-RESULT.md Q2。
本模块是普通上传与 ZIP/API 导入的**共享路径**，故关态（默认）连键都不出现——
`import_api_fit` / 批量补采只在 LAP_BACKFILL_ENABLED 门内传 True。
"""
import hashlib
import io
import math
from datetime import timezone
from fitparse import FitFile

MAX_FIT_BYTES = 10 * 1024 * 1024
# 单文件圈数上限：FIT 体积上限 10 MiB，理论上可塞进十万级 lap 消息，
# 无上限会让一次上传写爆 laps 表。真实设备远不到此量（100 m 自动分段跑 100 km 才 1000 圈），
# 超限抛 ValueError 走整圈提取的 fail-closed：绝不静默截断成"看起来正常"的前 2000 圈。
# 该异常在 _parse_fit 的 try 内，最终收敛为既有安全文案（不回显上传字节），
# 由调用方变成 400 / '无法解析 FIT…'——与坏 CRC 同一口径。
MAX_FIT_LAPS = 2000

# Garmin FIT Profile sub_sport enums, as decoded by fitparse. An explicit
# running sport is required: e.g. treadmill is also used for fitness_equipment.
RUNNING_SUB_SPORTS = frozenset({'treadmill', 'street', 'trail', 'track', 'indoor_running'})


def _lap_num(value):
    """FIT 圈字段 → float 或 None（缺测/非法不落 0，同 track_import._num 口径）。"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _lap_start(value):
    """Lap start_time（date_time，fitparse 给 UTC naive）→ ISO 串；与 session start_time 同口径。"""
    if not hasattr(value, 'isoformat'):
        return None
    return value.replace(tzinfo=timezone.utc).isoformat()


def _ascent_num(value):
    """FIT total_ascent（uint16，整米量化）→ 非负 float 或 None（缺测/非法不落 0）。

    与 `_lap_num` 的差别只有一处：海拔增益没有「负值」语义，负数按非法丢弃（NULL），
    免得把脏数据写进 `activities.elevation_gain_m`（`_clean_activity` 也会兜这层）。
    0 是设备真值（平圈大量为 0，探针实证），必须原样保留 → 与 None 严格区分。
    """
    number = _lap_num(value)
    return number if number is not None and number >= 0 else None


def _elevation_gain_m(session_values, messages):
    """FIT 累计爬升（米，float）或 None＝缺测。取数顺序（round-25 探针口径，绝不猜）：

    1. Session `total_ascent` —— 存在即用，含 0（真机 12 / 33 m）；
    2. 否则各 Lap `total_ascent` 之和（按消息出现顺序累加，顺序固定＝同输入同输出；
       **仅当至少一个 Lap 带该字段**，探针实测 39/39、45/45 圈齐全）；
    3. 两处都缺 → None（落库 NULL）。绝不从 record `enhanced_altitude` 逐点累加：
       探针实测该算法给 152.2 / 159.0 m，是设备口径的 12–13 倍（GPS 高程抖动）。
    """
    ascent = _ascent_num(session_values.get('total_ascent'))
    if ascent is not None:
        return ascent
    total = None
    for msg in messages:
        if msg.name != 'lap':
            continue
        value = _ascent_num(msg.get_values().get('total_ascent'))
        if value is None:
            continue
        total = value if total is None else round(total + value, 3)
    return total


def _fit_laps(messages):
    """FIT Lap 消息（global 19）→ 圈列表，按文件出现顺序编 lap_index。

    键集与 `track_import._tcx_lap` 严格对齐：lap_index / start_time / distance_m /
    时长取 `total_timer_time`：与基线 session 摘要同源（`parse_fit` 的 duration_s
    就是 session total_timer_time），故圈时长加总＝活动总时长，圈表不会出现
    "圈加起来对不上总额"。两片真实样本（无暂停段）timer 与 elapsed 加总都等于
    session（2625.14 / 56.887），因此这选择在本证据集上是等价口径、非实测优劣；
    FIT 语义上 elapsed 含暂停，有暂停的文件才会分道。缺 timer 才退 elapsed。
    字段缺测落 None：不反推、不插算、不造圈。
    圈数超 MAX_FIT_LAPS 直接拒绝（异常口径由调用方收敛）。
    """
    laps = []
    for msg in messages:
        if msg.name != 'lap':
            continue
        values = msg.get_values()
        duration = _lap_num(values.get('total_timer_time'))
        if duration is None:
            duration = _lap_num(values.get('total_elapsed_time'))
        laps.append({
            'lap_index': len(laps),
            'start_time': _lap_start(values.get('start_time')),
            'distance_m': _lap_num(values.get('total_distance')),
            'duration_s': duration,
            'avg_hr': _lap_num(values.get('avg_heart_rate')),
        })
        if len(laps) > MAX_FIT_LAPS:
            raise ValueError('FIT 圈数超过 %d' % MAX_FIT_LAPS)
    return laps


def parse_fit(data, crc_tolerant=False):
    """既有摘要契约不变（返回 summary dict），且与基线做完全相同的工作——不扫 Lap 消息。

    r40：`crc_tolerant=True` 仅跳过尾部 CRC 校验（check_crc=False），其余管道逐字不变；
    默认 False＝调用序列与基线完全一致。只有 ZIP 导入的显式容错通道
    （FIT_CRC_TOLERANT_IMPORT_ENABLED 门内，且已通过结构＋自洽预检）才传 True。
    """
    return _parse_fit(data, False, crc_tolerant=crc_tolerant)[0]


def parse_fit_elevation(data):
    """r25：摘要带 `elevation_gain_m`（缺测为 None），不产圈列表 → (summary, [])。

    只为「补采门开、但 LAPS_IMPORT_ENABLED 关」这一组合存在：海拔取数在 `_parse_fit`
    内部完成，不依赖圈列表是否交出去。关态（默认）根本不会走到这里。
    """
    return _parse_fit(data, False, True)


def parse_fit_with_laps(data, want_elevation=False, crc_tolerant=False):
    """返回 (摘要 dict, 圈列表)：一次解析同时拿到两者，不把同一文件读两遍。

    无 Lap 消息 → []（诚实空，不造数）。摘要键与异常文案口径与 parse_fit 完全一致。
    r25：`want_elevation=True` 时摘要多一个 `elevation_gain_m` 键（默认 False＝键不存在）。
    r40：`crc_tolerant` 同 `parse_fit`——默认 False＝基线行为，仅旗标门内容错通道传 True。
    """
    return _parse_fit(data, True, want_elevation, crc_tolerant=crc_tolerant)


def _parse_fit(data, want_laps, want_elevation=False, *, crc_tolerant=False):
    # r40：crc_tolerant 为仅关键字参数——位置默认元组保持 (False,)，r25 proof
    # （proof_flags_off_zero_behavior.py:432）钉的「want_elevation 是唯一默认 False 出参」
    # 语义不变；容错开关只能显式关键字传入（调用点全部关键字，误用不可能静默发生）。
    if not data or len(data) > MAX_FIT_BYTES:
        raise ValueError('FIT 文件为空或超过 10 MB')
    try:
        # r40：默认 check_crc=True＝基线逐字节不变；crc_tolerant 只可能来自
        # garmin_zip_import 的 FIT_CRC_TOLERANT_IMPORT_ENABLED 门（预检已保证
        # 单 session＋start_time＋距离/时长自洽），结构损坏在此仍会抛异常 fail-closed。
        fit = FitFile(io.BytesIO(data), check_crc=not crc_tolerant)
        # Parse entire stream, including trailing CRC, before accepting any session.
        messages = list(fit.get_messages())
        sessions = [m.get_values() for m in messages if m.name == 'session']
        if len(sessions) != 1:
            raise ValueError('P1 仅接受单 session 活动 FIT；多运动请分别导出')
        s = sessions[0]
        start = s.get('start_time')
        if start is None:
            raise ValueError('缺少 session start_time')
        # 设备溯源（切片⑥）：device_info 的 manufacturer/product；无则 None（诚实 unknown，不编造）。
        device = None
        for m in messages:
            if m.name == 'device_info':
                v = m.get_values()
                man = v.get('manufacturer')
                if man is not None:
                    prod = v.get('garmin_product', v.get('product'))
                    device = '%s/%s' % (man, prod if prod is not None else 'unknown')
                    break
        sub_sport = s.get('sub_sport')
        subtype = None
        if s.get('sport') == 'running' and isinstance(sub_sport, str) and sub_sport in RUNNING_SUB_SPORTS:
            subtype = sub_sport
        summary = dict(start_time=start.replace(tzinfo=timezone.utc).isoformat(),
                       sport=str(s.get('sport') or 'unknown'), subtype=subtype, distance_m=s.get('total_distance'),
                       duration_s=s.get('total_timer_time'), avg_hr=s.get('avg_heart_rate'),
                       source='fit', device=device, file_sha256=hashlib.sha256(data).hexdigest(),
                       # r25：关态连键都不加（普通上传/ZIP 导入是共享路径，键集须与基线逐键相同）；
                       # 开态缺测落 None（＝库裡 NULL），绝不从 record 高程猜。
                       **({'elevation_gain_m': _elevation_gain_m(s, messages)} if want_elevation else {}))
        return summary, (_fit_laps(messages) if want_laps else [])
    except Exception:
        # Parser errors may contain uploaded bytes; do not echo/log raw exceptions.
        raise ValueError('无法解析 FIT：请检查格式、CRC 和单 session 活动摘要') from None
