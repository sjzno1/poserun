"""P3 缺口批切片⑨：可调整训练计划草案（确定性纯规则，无模型/无 LLM）。

契约（upgrade-plan-2026 路线图证据契约，同 training_advice 口径）：
- 数字忠实：草案 text 中的数值全部来自输入分析数据，经固定舍入（1 位小数）格式化；
  evidence.values 保存原始输入值（全精度），可逐条审计。
- 引用存在：evidence.window 引用真实数据窗口（负荷窗口日期/基线完整周起始日）。
- 不诊断、无医疗处方、无新增断言：计划是「训练参考草案」，数字全部来自输入分析数据，
  整体附 disclaimer「训练参考草案，非医疗建议，需你确认后执行」，用户确认后才生效。
- 无输入则不给推断：无活动/无负荷/无完整周数据 → has_plan=False＋空草案＋占位文案。
- 确定性：同输入同输出；规则顺序固定；rule_set_version 版本化于代码内。
- 跑量目标由近期完整周跑量推导，增幅不超过既有 10% 循序渐进上限
  （WEEKLY_INCREASE_LIMIT_PCT，沿用 training_advice）；疲劳档（TSB 深/高）→ 降量/多恢复。

复用（不重造算法）：
- load_analysis.build_load 的 summary（current_tsb/acute_chronic_ratio）；
  TSB/ACWR 档位沿用 training_advice 的阈值（-30/-10/1.5，即 load_analysis.interpret），不另立。
- training_stats.training_stats 的 weekly_trend（最近 12 周，周一边界、北京时区）；
  基线周＝最近一个有活动且距离非缺的完整自然周（自上周起向前找；本周进行中不参与）。
"""
from datetime import date, datetime, timedelta, timezone

from measurement_safety import finite
from .load_analysis import build_load, BJT
from .training_advice import (
    TSB_DEEP, TSB_HIGH, ACWR_LIMIT, WEEKLY_INCREASE_LIMIT_PCT,
)
from .training_stats import training_stats
from .weekly_report import DEFAULT_ZONE

RULE_SET_VERSION = 'plan-rules-1'
DISCLAIMER = '训练参考草案，非医疗建议，需你确认后执行。草案数字来自你已有的分析数据，由确定性规则生成，不构成诊断或训练处方。'
NO_DATA = '暂无足够数据，无法生成训练计划草案。'

# 负荷档位阈值：与 load_analysis.interpret / training_advice 完全一致（不另立）
# TSB_DEEP=-30 / TSB_HIGH=-10 / ACWR_LIMIT=1.5（模块级导入，见上）

# 跑量因子（固定、版本化、在 assumptions 披露）：
# balanced＝循序渐进 +10%（恰在既有上限，不超过）；疲劳档降量；spike/unknown 维持。
DEEP_FACTOR = 0.8
HIGH_FACTOR = 0.9
SPIKE_FACTOR = 1.0
BALANCED_FACTOR = 1.0 + WEEKLY_INCREASE_LIMIT_PCT / 100.0   # = 1.10
UNKNOWN_FACTOR = 1.0

DAY_TYPES = ('easy', 'quality', 'recovery', 'rest', 'long')
DAY_LABELS = {'easy': '轻松跑', 'quality': '质量课', 'recovery': '恢复跑',
              'rest': '休息', 'long': '长距离'}

# 固定周结构（类型序列＋占目标跑量比例；比例和恒为 1.0）
BALANCED_PATTERN = (('easy', 0.18), ('quality', 0.14), ('rest', 0.0),
                    ('easy', 0.18), ('quality', 0.14), ('rest', 0.0), ('long', 0.36))
HIGH_PATTERN = (('easy', 0.20), ('recovery', 0.10), ('rest', 0.0),
                ('easy', 0.20), ('recovery', 0.10), ('rest', 0.0), ('long', 0.40))
DEEP_PATTERN = (('recovery', 0.20), ('rest', 0.0), ('easy', 0.30),
                ('rest', 0.0), ('recovery', 0.20), ('rest', 0.0), ('easy', 0.30))

MAX_PLAN_TEXT = 200
MAX_DAY_KM = 500.0
MAX_WEEK_KM = 3500.0


def fatigue_level(tsb, ratio):
    """确定性疲劳档：阈值沿用 load_analysis.interpret（-30/-10/1.5），不另立。

    deep：TSB < -30；high：-30 ≤ TSB < -10；spike：TSB ≥ -10 且 ACWR > 1.5；
    balanced：TSB ≥ -10 且 ACWR ≤ 1.5；unknown：无 TSB（不推断，ratio 单独不成立）。
    """
    if tsb is None:
        return 'unknown'
    if tsb < TSB_DEEP:
        return 'deep'
    if tsb < TSB_HIGH:
        return 'high'
    if ratio is not None and ratio > ACWR_LIMIT:
        return 'spike'
    return 'balanced'


def volume_factor(level):
    return {'deep': DEEP_FACTOR, 'high': HIGH_FACTOR, 'spike': SPIKE_FACTOR,
            'balanced': BALANCED_FACTOR, 'unknown': UNKNOWN_FACTOR}[level]


def plan_pattern(level):
    """固定周结构：deep→恢复为主；high/spike→去质量课；balanced/unknown→标准结构。"""
    if level == 'deep':
        return DEEP_PATTERN
    if level in ('high', 'spike'):
        return HIGH_PATTERN
    return BALANCED_PATTERN


def base_week(weekly):
    """基线周：最近一个有活动且距离非缺的完整自然周（自上周 [-2] 起向前找）。

    本周（[-1]）进行中不参与；缺距离/缺活动/距离为 0 的周跳过（不插算）。
    返回 (week, distance_km)；无 → (None, None)。
    """
    weeks = weekly or []
    for w in reversed(weeks[:-1]):
        if w.get('count', 0) > 0 and w.get('distance_km') is not None and w['distance_km'] > 0:
            return w, float(w['distance_km'])
    return None, None


def next_monday(now):
    """计划周起点＝下一自然周周一（北京日期）：本周一 + 7 天。"""
    d = now.astimezone(BJT).date()
    return d - timedelta(days=d.weekday()) + timedelta(days=7)


ASSUMPTIONS = {
    'rule_set_version': RULE_SET_VERSION,
    'sources': ('load_analysis.build_load（TSB/ACWR）',
                'training_stats.training_stats（weekly_trend 完整自然周距离，北京周一边界）'),
    'thresholds': {'tsb_deep': TSB_DEEP, 'tsb_high': TSB_HIGH, 'acwr_limit': ACWR_LIMIT,
                   'weekly_increase_limit_pct': WEEKLY_INCREASE_LIMIT_PCT},
    'factors': {'deep': DEEP_FACTOR, 'high': HIGH_FACTOR, 'spike': SPIKE_FACTOR,
                'balanced': BALANCED_FACTOR, 'unknown': UNKNOWN_FACTOR},
    'patterns': {
        'balanced': {'types': [t for t, _ in BALANCED_PATTERN],
                     'ratios': [r for _, r in BALANCED_PATTERN]},
        'high_spike': {'types': [t for t, _ in HIGH_PATTERN],
                       'ratios': [r for _, r in HIGH_PATTERN]},
        'deep': {'types': [t for t, _ in DEEP_PATTERN],
                 'ratios': [r for _, r in DEEP_PATTERN]},
    },
    'level_rules': (
        'deep：TSB < -30（沿用负荷 interpret 档位）→ 降量 20%、恢复为主',
        'high：-30 ≤ TSB < -10 → 降量 10%、去质量课',
        'spike：TSB ≥ -10 且 ACWR > 1.5 → 维持跑量、去质量课（放缓强度）',
        'balanced：TSB ≥ -10 且 ACWR ≤ 1.5 → 循序渐进 +10%（不超过既有 10% 上限）',
        'unknown：无负荷数据 → 维持跑量、标准结构（不推断疲劳）',
    ),
    'base_week': '最近一个有活动且距离非缺的完整自然周（自上周起向前找；本周进行中不参与）；无 → 无计划',
    'week': '计划周＝下一自然周（北京周一 00:00 起，7 天）',
    'rounding': 'volume_target_km 与单日 km 固定 1 位小数；单日 km＝round(基线×因子×比例, 1)；evidence.values 存原始全精度值',
    'no_input': '无活动/无负荷/无完整周数据 → has_plan=False＋空草案＋占位文案，不推断',
    'disclaimer': DISCLAIMER,
}


def build_plan(load, weekly, now):
    """确定性纯函数：由已有分析输出生成下周计划草案。同输入同输出。

    load: build_load 载荷（或 None）；weekly: training_stats 的 weekly_trend 列表（或 None）；
    now: tz-aware datetime（计划周/当前周判定基准，北京时区）。
    """
    series = (load or {}).get('series') or []
    has_load = any(p.get('activities', 0) > 0 for p in series)
    summary = (load or {}).get('summary') or {}
    tsb = summary.get('current_tsb') if has_load else None
    ratio = summary.get('acute_chronic_ratio') if has_load else None
    weeks = weekly or []
    has_weekly = any(w.get('count', 0) > 0 for w in weeks)
    has_activity = has_load or has_weekly
    base, base_km = base_week(weeks)
    level = fatigue_level(tsb, ratio)
    week_start = next_monday(now)
    now_bjt = now.astimezone(BJT).date()
    window = {'load_days': (load or {}).get('days'),
              'load_start': series[0]['date'] if series else None,
              'load_end': series[-1]['date'] if series else None,
              'base_week': base['week_start'] if base else None,
              'current_week_start': (now_bjt - timedelta(days=now_bjt.weekday())).isoformat()}
    values = {'current_tsb': tsb, 'acute_chronic_ratio': ratio,
              'base_distance_km': base_km, 'level': level}
    if not (has_activity and base_km is not None):
        return {'rule_set_version': RULE_SET_VERSION, 'disclaimer': DISCLAIMER,
                'has_plan': False, 'level': level, 'week_start': week_start.isoformat(),
                'volume_target_km': None, 'base': None, 'days': [],
                'evidence': {'source': 'load_analysis.build_load + training_stats.training_stats',
                             'window': window, 'values': values},
                'assumptions': ASSUMPTIONS, 'no_data_text': NO_DATA}
    factor = volume_factor(level)
    target = base_km * factor
    days = []
    for i, (t, r) in enumerate(plan_pattern(level)):
        d = week_start + timedelta(days=i)
        if t == 'rest':
            days.append({'day': i, 'date': d.isoformat(), 'type': t, 'km': None,
                         'text': DAY_LABELS[t]})
        else:
            km = round(target * r, 1)
            days.append({'day': i, 'date': d.isoformat(), 'type': t, 'km': km,
                         'text': '%s %.1f 公里' % (DAY_LABELS[t], km)})
    return {'rule_set_version': RULE_SET_VERSION, 'disclaimer': DISCLAIMER,
            'has_plan': True, 'level': level, 'week_start': week_start.isoformat(),
            'volume_target_km': round(target, 1),
            'base': {'week_start': base['week_start'], 'distance_km': base_km},
            'days': days,
            'evidence': {'source': 'load_analysis.build_load + training_stats.training_stats',
                         'window': window, 'values': values},
            'assumptions': ASSUMPTIONS, 'no_data_text': None}


def training_plan(store, uid, days=90, today=None, profile=None, now=None):
    """收集器：复用 owner-scoped 分析函数 → 纯规则组合。不新增存储（存储见 running_store v10）。

    days 为负荷窗口（7..365，调用方校验）；周统计取 now 所在年的 weekly_trend。
    """
    load = build_load(store, uid, days=days, today=today, profile=profile)
    now_dt = now if now is not None else datetime.now(timezone.utc)
    stats = training_stats(store, uid, now_dt.astimezone(BJT).year,
                           zone=DEFAULT_ZONE, now=now_dt)
    result = build_plan(load, stats['weekly_trend'], now_dt)
    result['load_days'] = days
    result['timezone'] = 'Asia/Shanghai'
    result['generated_at'] = datetime.now(timezone.utc).isoformat()
    return result


def validate_plan_content(week_start, volume_target_km, days):
    """校验用户调整内容（PUT /plan）：week_start 须为合法周一；days 恰 7 天、类型合法、
    km 有限非负（rest 归一 None）、文案非空 ≤200 字。返回规范化 dict；非法 → ValueError。

    日期由 week_start 推导（固定规则），客户端传入的 date 一律不采信。
    """
    try:
        ws = date.fromisoformat(str(week_start or ''))
    except ValueError:
        raise ValueError('周起点须为 YYYY-MM-DD 格式')
    if ws.weekday() != 0:
        raise ValueError('周起点须为周一（固定规则）')
    if not (2000 <= ws.year <= 2100):
        raise ValueError('周起点年份无效')
    if volume_target_km is not None:
        if not finite(volume_target_km) or volume_target_km < 0 or volume_target_km > MAX_WEEK_KM:
            raise ValueError('周跑量目标无效')
    if not isinstance(days, list) or len(days) != 7:
        raise ValueError('计划须为 7 天')
    out_days = []
    for i, d in enumerate(days):
        if not isinstance(d, dict):
            raise ValueError('计划天无效')
        if d.get('day') != i:
            raise ValueError('计划天序号须为 0..6 且按序')
        t = d.get('type')
        if t not in DAY_TYPES:
            raise ValueError('训练类型须为 easy/quality/recovery/rest/long')
        km = d.get('km')
        if t == 'rest':
            km = None
        elif not finite(km) or km < 0 or km > MAX_DAY_KM:
            raise ValueError('单日跑量无效')
        text = d.get('text')
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_PLAN_TEXT:
            raise ValueError('单日文案须为非空字符串（≤200 字）')
        out_days.append({'day': i, 'date': (ws + timedelta(days=i)).isoformat(),
                         'type': t, 'km': float(km) if km is not None else None,
                         'text': text})
    return {'week_start': ws.isoformat(),
            'volume_target_km': float(volume_target_km) if volume_target_km is not None else None,
            'days': out_days}


def plan_diff(old, new):
    """两个计划内容（week_start/volume_target_km/days）的 day 级 diff。

    返回变更列表（空＝无变化）；顺序固定：week_start → volume_target_km →
    days 0..6 × (type, km, text)。确定性纯函数。
    """
    diff = []
    if old.get('week_start') != new.get('week_start'):
        diff.append({'field': 'week_start', 'from': old.get('week_start'),
                     'to': new.get('week_start')})
    if old.get('volume_target_km') != new.get('volume_target_km'):
        diff.append({'field': 'volume_target_km', 'from': old.get('volume_target_km'),
                     'to': new.get('volume_target_km')})
    old_days = {d.get('day'): d for d in (old.get('days') or [])}
    new_days = {d.get('day'): d for d in (new.get('days') or [])}
    for i in range(7):
        o, n = old_days.get(i) or {}, new_days.get(i) or {}
        for f in ('type', 'km', 'text'):
            if o.get(f) != n.get(f):
                diff.append({'day': i, 'field': f, 'from': o.get(f), 'to': n.get(f)})
    return diff
