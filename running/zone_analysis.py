"""心率/配速区间分析（P2 缺口批切片⑥）：本人版本化阈值＋time-in-zone 确定性积分。AGPL-3.0

口径（契约，见证据 zone-algorithm-spec.md）：
- 阈值由本人定义并版本化（zone_thresholds），算法不生成阈值、不评分、不诊断；
- boundaries 严格升序有限正数（2..12 个）；区间 i = [b[i], b[i+1])，末区间含上界；
  hr 单位 bpm，pace 单位 min/km（数值越小越快，Z1 为最快区间）；
- 积分：左端点保持——采样点值代表其后至下一采样点的时段；段时长 dt=t_s[i+1]-t_s[i]；
- 缺测不补零、不插值：dt 可算但指标缺测 → unknown_s += dt；
  dt 不可算（t_s 缺测/非有限/负增量）→ gap_segments += 1，时长不虚构；
- 低于首界/高于末界 → below_s/above_s，不夹逼进区间；
- 全缺测或 <2 采样点 → None（该维度不分区，优雅降级）；
- algorithm_version 标注算法口径，同一指标同一算法同一输入覆盖。
"""
import math

ZONE_KINDS = ('hr', 'pace')
MAX_ZONE_BOUNDARIES = 12
ZONE_ALGORITHM_VERSION = 'tizon-1'


def validate_boundaries(kind, boundaries):
    """校验本人定义的区间边界，返回 float 列表；非法 → ValueError。"""
    if kind not in ZONE_KINDS:
        raise ValueError('阈值类型须为 hr 或 pace')
    if not isinstance(boundaries, (list, tuple)):
        raise ValueError('边界须为列表')
    if not 2 <= len(boundaries) <= MAX_ZONE_BOUNDARIES:
        raise ValueError('边界数量须为 2..%d 个' % MAX_ZONE_BOUNDARIES)
    out = []
    for b in boundaries:
        if isinstance(b, bool) or not isinstance(b, (int, float)):
            raise ValueError('边界须为数值')
        if not math.isfinite(b) or b <= 0:
            raise ValueError('边界须为有限正数')
        out.append(float(b))
    if any(out[i] >= out[i + 1] for i in range(len(out) - 1)):
        raise ValueError('边界须严格升序')
    return out


# ---------- time-in-zone 确定性积分（纯函数，无第三方依赖） ----------

import json
from datetime import datetime, timezone, timedelta

_BJT = timezone(timedelta(hours=8))


def _valid(v):
    """指标值有效：非 None、非 bool、有限数值。缺测/NaN → 无效（记未知，不补零）。"""
    return (v is not None and not isinstance(v, bool)
            and isinstance(v, (int, float)) and math.isfinite(v))


def _bjt_date(start_time):
    """活动开始时间 → 北京日期 YYYY-MM-DD（阈值按北京日选用）；不可解析 → None。"""
    if not start_time:
        return None
    try:
        return datetime.fromisoformat(str(start_time)).astimezone(_BJT).date().isoformat()
    except (ValueError, TypeError, OverflowError):
        return None


def time_in_zones(samples, boundaries, key):
    """对等距采样序列按本人边界做 time-in-zone 积分（左端点保持）。

    samples: [{'t_s':秒, key:值, ...}]（t_s 为活动内累计秒）；boundaries: 严格升序边界；
    key: 'hr'|'pace'。返回各区间停留时长 dict；全缺测/全断点/<2 点 → None（优雅降级）。
    缺测不补零不插值：dt 可算但值缺测 → unknown_s；dt 不可算 → gap_segments（时长不虚构）。
    """
    if not samples or len(samples) < 2:
        return None
    if not any(_valid(s.get(key)) for s in samples):
        return None                            # 全缺测 → 该维度不分区（优雅降级）
    b = [float(x) for x in boundaries]
    n = len(b) - 1
    zone_s = [0.0] * n
    below = above = unknown = covered = 0.0
    gaps = 0
    prev = None
    for s in samples:
        t = s.get('t_s')
        v = s.get(key)
        if prev is not None:
            pt, pv = prev
            dt = None
            if t is not None and pt is not None:
                try:
                    d = float(t) - float(pt)
                    if math.isfinite(d) and d > 0:
                        dt = d
                except (TypeError, ValueError):
                    dt = None
            if dt is None:
                gaps += 1                      # 采样断点：时长不虚构
            elif _valid(pv):
                covered += dt
                pvf = float(pv)
                if pvf < b[0]:
                    below += dt                # 低于首界，不夹逼进区间
                elif pvf > b[-1]:
                    above += dt                # 高于末界
                else:
                    idx = n - 1                # 末区间含上界 b[-1]
                    for i in range(n - 1):
                        if b[i] <= pvf < b[i + 1]:
                            idx = i
                            break
                    zone_s[idx] += dt
            else:
                unknown += dt                  # 值缺测：记未知时长，不补零
        prev = (t, v)
    total = covered + unknown
    if total <= 0:
        return None                            # 无任何可算时长 → 不分区
    zones = [{'zone': i + 1, 'lo': b[i], 'hi': b[i + 1],
              'seconds': round(zone_s[i], 3),
              'pct': round(zone_s[i] / total * 100, 1)} for i in range(n)]
    return {'zones': zones, 'below_s': round(below, 3), 'above_s': round(above, 3),
            'unknown_s': round(unknown, 3), 'gap_segments': gaps,
            'covered_s': round(covered, 3), 'total_s': round(total, 3),
            'sample_count': len(samples), 'algorithm_version': ZONE_ALGORITHM_VERSION}


def split_by_device(rows):
    """按相邻 (source, device) 把有序活动切成段；来源或设备切换 → 断开（不混算趋势）。

    rows 须按时间升序；每段 {'source','device','rows':[...]}。device=None 时仅按 source 分段。
    """
    segs = []
    cur = None
    for r in rows:
        key = (r.get('source'), r.get('device'))
        if cur is None or (cur['source'], cur['device']) != key:
            cur = {'source': r.get('source'), 'device': r.get('device'), 'rows': []}
            segs.append(cur)
        cur['rows'].append(r)
    return segs


# ---------- 活动区间 builder（复用 activity_metrics 逐点序列＋版本化阈值，owner-scoped） ----------

def _kind_result(store, uid, kind, at_date, samples):
    """单维度（hr/pace）区间结果：选版本→积分；缺阈值/缺序列优雅降级，不编造。"""
    if at_date is None:
        return {'has_zones': False, 'reason': 'no_threshold'}
    thr = store.select_zone_threshold(uid, kind, at_date)
    if thr is None:
        return {'has_zones': False, 'reason': 'no_threshold'}
    meta = {'threshold_version': thr['version'], 'effective_from': thr['effective_from'],
            'boundaries': thr['boundaries']}
    if samples is None or not any(_valid(s.get(kind)) for s in samples):
        return dict(meta, has_zones=False, reason='no_series')
    tiz = time_in_zones(samples, thr['boundaries'], kind)
    if tiz is None:
        return dict(meta, has_zones=False, reason='no_series')
    return dict(meta, has_zones=True, **tiz)


def activity_zones(store, uid, activity):
    """本人单活动的心率/配速区间分布。activity 为 owner-scoped 活动行（含 source/device）。

    复用切片③ activity_metrics 等距采样序列；按活动北京日选用本人阈值版本；
    结果带 source/device 溯源与 algorithm_version/threshold_version 标注。
    无 metrics → 两维 no_metrics；缺阈值 → no_threshold；缺序列 → no_series（均不编造）。
    """
    aid = activity['id']
    at_date = _bjt_date(activity.get('start_time'))
    metrics = store.activity_metrics(uid, aid)
    samples = metrics['samples'] if metrics else None
    result = {'activity_id': aid, 'start_time': activity.get('start_time'),
              'source': activity.get('source'), 'device': activity.get('device'),
              'algorithm_version': ZONE_ALGORITHM_VERSION, 'has_zones': False}
    if samples is None:
        result['hr'] = {'has_zones': False, 'reason': 'no_metrics'}
        result['pace'] = {'has_zones': False, 'reason': 'no_metrics'}
        return result
    for kind in ZONE_KINDS:
        result[kind] = _kind_result(store, uid, kind, at_date, samples)
    result['has_zones'] = any(result[k]['has_zones'] for k in ZONE_KINDS)
    return result


def zone_trend(store, uid, kind, limit=90):
    """本人某维度（hr/pace）区间趋势：按活动北京日选版本，跨来源/设备切换断开趋势线。

    返回 {'kind','algorithm_version','segments':[{'source','device','points':[...]}]}；
    每点带 threshold_version 与区间时长（缺测降级占位，不伪造）。时间升序。
    """
    if kind not in ZONE_KINDS:
        raise ValueError('阈值类型须为 hr 或 pace')
    acts = sorted(store.activities(uid, limit=limit),
                  key=lambda a: a.get('start_time') or '')
    points = []
    for a in acts:
        at_date = _bjt_date(a.get('start_time'))
        thr = store.select_zone_threshold(uid, kind, at_date) if at_date else None
        pt = {'activity_id': a['id'], 'start_time': a.get('start_time'),
              'source': a.get('source'), 'device': a.get('device'),
              'threshold_version': thr['version'] if thr else None, 'has_zones': False}
        if thr is None:
            pt['reason'] = 'no_threshold'
        else:
            metrics = store.activity_metrics(uid, a['id'])
            if metrics is None:
                pt['reason'] = 'no_metrics'
            else:
                tiz = time_in_zones(metrics['samples'], thr['boundaries'], kind)
                if tiz is None:
                    pt['reason'] = 'no_series'
                else:
                    pt.update({'has_zones': True, 'zones': tiz['zones'],
                               'below_s': tiz['below_s'], 'above_s': tiz['above_s'],
                               'unknown_s': tiz['unknown_s'], 'total_s': tiz['total_s']})
        points.append(pt)
    segs = split_by_device(points)
    for s in segs:
        s['points'] = s.pop('rows')
    return {'kind': kind, 'algorithm_version': ZONE_ALGORITHM_VERSION, 'segments': segs}
