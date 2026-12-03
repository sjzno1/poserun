"""逐圈「无位移圈」治理（r27；旗标 LAP_HYGIENE_ENABLED，默认关＝零行为变化）。AGPL-3.0

纯函数判据层：把设备 Lap 记录按距离阈值分成 stationary / short / normal 三类，
供活动详情 API 的 additive 键 lap_hygiene 使用。绝不改动 lap 行原值，
绝不插算/反推距离或时长（roadmap 纪律：缺测显示缺测）。

阈值默认值写死在模块常量，允许 app config 覆盖（键名与既有旗标命名风格一致）。
取门处全仓唯一 helper（lap_hygiene_on），别在多处读 env。
"""

# 阈值默认值（米）。config 键名：LAP_HYGIENE_STATIONARY_MAX_M / LAP_HYGIENE_SHORT_MAX_M
LAP_STATIONARY_MAX_M = 20.0
LAP_SHORT_MAX_M = 200.0


def lap_hygiene_on(app):
    """全仓唯一门：LAP_HYGIENE_ENABLED 旗标（默认关）。"""
    return bool(app.config.get('LAP_HYGIENE_ENABLED', False))


def _thresholds(app):
    """从 app config 取实际生效阈值（缺省用模块常量）。"""
    return {
        'stationary_max_m': float(app.config.get(
            'LAP_HYGIENE_STATIONARY_MAX_M', LAP_STATIONARY_MAX_M)),
        'short_max_m': float(app.config.get(
            'LAP_HYGIENE_SHORT_MAX_M', LAP_SHORT_MAX_M)),
    }


def classify_lap(lap, thresholds):
    """单圈分类：'stationary' | 'short' | 'normal'。

    - stationary：distance_m is None 或 < thresholds['stationary_max_m']
    - short：非 stationary 且 distance_m < thresholds['short_max_m']
    - 其余 normal
    """
    dist = lap.get('distance_m')
    if dist is None or dist < thresholds['stationary_max_m']:
        return 'stationary'
    if dist < thresholds['short_max_m']:
        return 'short'
    return 'normal'


def summarize_laps(laps, thresholds):
    """汇总一活动全部圈：counts / stationary 时长与距离 / 实际生效阈值。

    返回 dict：
      counts: {total, stationary, short, normal}
      stationary_duration_s: float（stationary 圈 duration_s 之和，缺测按 0）
      stationary_distance_m: float（stationary 圈 distance_m 之和，缺测按 0）
      thresholds: 实际生效阈值（回显）
    """
    counts = {'total': len(laps), 'stationary': 0, 'short': 0, 'normal': 0}
    stationary_duration = 0.0
    stationary_distance = 0.0
    for lap in laps:
        cls = classify_lap(lap, thresholds)
        counts[cls] += 1
        if cls == 'stationary':
            d = lap.get('duration_s')
            if d is not None:
                stationary_duration += d
            dm = lap.get('distance_m')
            if dm is not None:
                stationary_distance += dm
    return {
        'counts': counts,
        'stationary_duration_s': round(stationary_duration, 1),
        'stationary_distance_m': round(stationary_distance, 1),
        'thresholds': thresholds,
    }


def lap_hygiene_summary(app, laps):
    """门内唯一入口：取 config 阈值 + summarize。关态不应调用本函数。"""
    return summarize_laps(laps, _thresholds(app))
