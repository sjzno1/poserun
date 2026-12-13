"""P3 缺口批切片⑦：规则模板训练建议（确定性纯规则，无模型/无 LLM）。

契约（upgrade-plan-2026 路线图证据契约）：
- 数字忠实：建议 text 中的数值全部来自输入分析数据，经固定舍入格式化；
  evidence.values 保存原始输入值（全精度），可逐条审计。
- 引用存在：evidence.window 引用真实数据窗口（负荷窗口日期/区间活动 id/周起始日）。
- 不诊断、无新增断言：只陈述数据所示＋一般训练常识模板；禁医疗诊断/伤病判断/疗效断言；
  整体附 disclaimer「训练参考，非医疗建议」。规则不生成阈值/分数/诊断。
- 无输入则不给推断：无活动/无负荷/无区间/无周数据 → has_advice=False＋空列表＋占位文案。
- 确定性：同输入同输出；规则顺序固定；rule_set_version 版本化于代码内。

复用（不重造算法）：
- load_analysis.build_load 的 summary（current_tsb/acute_chronic_ratio 等）；
  TSB/ACWR 档位沿用 load_analysis.interpret 的阈值（-30/-10/5 与 1.5），不另立。
- zone_analysis.zone_trend 的逐活动区间（has_zones/seconds/total_s）；
  高强度＝本人区间划分中编号最高的至多 2 个区间（top-2；单区间时即全部）。
- training_stats.training_stats 的 weekly_trend；环比仅用最近两个完整自然周
  （[-2] vs [-3]，周一边界、北京时区），本周进行中不参与；缺距离/缺活动/上周为 0 → 跳过。

schema 中性：建议由现有数据即时计算，不新增表、不持久化（schema 保持 v8）。
r42c 起本模块文件末尾追加建议采纳切片的两个纯辅助（advice_ack_on/advice_id），
上方规则算法与文案一字未动；采纳状态存 advice_ack 表（schema v19），读写经旗标门控。
"""
import hashlib
import json
import os
from datetime import datetime, timedelta, timezone

from .load_analysis import build_load
from .training_stats import training_stats
from .zone_analysis import zone_trend

RULE_SET_VERSION = 'advice-rules-1'
DISCLAIMER = '训练参考，非医疗建议。建议由确定性规则模板基于你已有的分析数据生成，不构成诊断或训练处方。'
NO_DATA = '暂无足够数据，无法生成训练建议。'

# 负荷档位：与 load_analysis.interpret 完全一致（不另立阈值）
TSB_DEEP = -30.0        # tsb < -30 → 疲劳积累较深
TSB_HIGH = -10.0        # -30 ≤ tsb < -10 → 疲劳偏高
TSB_BALANCED_HI = 5.0   # -10 ≤ tsb ≤ 5 → 负荷与恢复基本平衡
ACWR_LIMIT = 1.5        # ratio > 1.5 → 近期负荷激增（同 interpret）
# 本片新增规则常量（固定、版本化、在 assumptions 中披露）
HIGH_INTENSITY_PCT_LIMIT = 30.0   # 高强度区间停留占比 > 30% → 强度分布提醒
WEEKLY_INCREASE_LIMIT_PCT = 10.0  # 完整周跑量环比增幅 > 10% → 循序渐进提醒
HIGH_ZONE_COUNT = 2               # 高强度＝编号最高的至多 2 个区间

_BJT = timezone(timedelta(hours=8))

# 固定规则顺序（可审计、确定性）
RULE_ORDER = ('tsb-deep-fatigue', 'tsb-high-fatigue', 'acwr-spike',
              'high-intensity-share', 'weekly-volume-jump', 'load-balanced')

ASSUMPTIONS = {
    'rule_set_version': RULE_SET_VERSION,
    'sources': ('load_analysis.build_load（CTL/ATL/TSB/ACWR）',
                'zone_analysis.zone_trend（本人心率区间 time-in-zone）',
                'training_stats.training_stats（weekly_trend 周距离）'),
    'thresholds': {
        'tsb_deep': TSB_DEEP, 'tsb_high': TSB_HIGH, 'tsb_balanced_hi': TSB_BALANCED_HI,
        'acwr_limit': ACWR_LIMIT,
        'high_intensity_pct_limit': HIGH_INTENSITY_PCT_LIMIT,
        'weekly_increase_limit_pct': WEEKLY_INCREASE_LIMIT_PCT,
        'high_zone_count': HIGH_ZONE_COUNT,
    },
    'rules': (
        'tsb-deep-fatigue：TSB < -30 → 优先恢复（沿用负荷 interpret 档位）',
        'tsb-high-fatigue：-30 ≤ TSB < -10 → 关注恢复、谨慎加量',
        'acwr-spike：ACWR > 1.5 → 放缓负荷增速（沿用 interpret 阈值）',
        'high-intensity-share：有本人心率区间数据且最高 2 区间停留占比 > 30% → 降低高强度占比；无区间数据跳过',
        'weekly-volume-jump：最近两个完整自然周跑量环比 > 10% → 控制增量；缺周/缺距离不插算',
        'load-balanced：-10 ≤ TSB ≤ 5 → 负荷与恢复基本平衡（info）',
    ),
    'rounding': 'text 数值固定舍入：TSB 1 位小数、ACWR 2 位、百分比 1 位、公里 2 位；evidence.values 为原始输入值',
    'no_input': '无活动/无负荷/无区间/无周数据 → has_advice=False，不编造建议',
    'disclaimer': DISCLAIMER,
}


def _item(rule_id, severity, text, source, window, values):
    return {'rule_id': rule_id, 'severity': severity, 'text': text,
            'evidence': {'source': source, 'window': window, 'values': values},
            'rule_set_version': RULE_SET_VERSION}


def aggregate_hr_zones(trend):
    """纯函数：把 zone_trend(kind='hr') 输出聚合为高强度占比。

    仅统计 has_zones=True 的活动点；高强度＝每个点区间列表中编号最高的
    至多 HIGH_ZONE_COUNT 个区间（单区间时即全部）。占比分母＝total_s
    （与 zone_analysis 的 pct 口径一致，含未知时段）。无可用点 → has_zones=False。
    """
    ids, starts = [], []
    high_seconds = total_seconds = 0.0
    for seg in (trend or {}).get('segments', []):
        for pt in seg.get('points', []):
            if not pt.get('has_zones'):
                continue
            zones = pt.get('zones') or []
            if not zones:
                continue
            n = len(zones)
            hi_floor = max(1, n - HIGH_ZONE_COUNT + 1)   # top-2 区间编号下界
            high_seconds += sum(z['seconds'] for z in zones if z['zone'] >= hi_floor)
            total_seconds += float(pt.get('total_s') or 0.0)
            ids.append(pt['activity_id'])
            starts.append(pt['start_time'])
    has_zones = bool(ids) and total_seconds > 0
    return {'kind': 'hr', 'has_zones': has_zones, 'activity_ids': ids,
            'first_start': min(starts) if starts else None,
            'last_start': max(starts) if starts else None,
            'high_seconds': high_seconds, 'total_seconds': total_seconds,
            'high_pct': (high_seconds / total_seconds * 100.0) if has_zones else None}


def evaluate_rules(load=None, zones=None, weekly=None):
    """确定性纯函数：由已有分析输出生成规则建议。同输入同输出。

    load: build_load 载荷（或 None）；zones: aggregate_hr_zones 输出（或 None）；
    weekly: training_stats 的 weekly_trend 列表（或 None）。
    """
    series = (load or {}).get('series') or []
    has_load = any(p.get('activities', 0) > 0 for p in series)
    summary = (load or {}).get('summary') or {}
    has_zones = bool(zones and zones.get('has_zones'))
    weeks = weekly or []
    has_weekly = any(w.get('count', 0) > 0 for w in weeks)

    advice = []
    if has_load:
        tsb = summary.get('current_tsb')
        ratio = summary.get('acute_chronic_ratio')
        ctl = summary.get('current_ctl')
        atl = summary.get('current_atl')
        window = {'days': load.get('days'),
                  'start': series[0]['date'] if series else None,
                  'end': series[-1]['date'] if series else None}
        base_values = {'current_tsb': tsb, 'current_ctl': ctl, 'current_atl': atl}
        if tsb is not None and tsb < TSB_DEEP:
            advice.append(_item(
                'tsb-deep-fatigue', 'caution',
                f'当前 TSB 为 {tsb:.1f}（低于 {TSB_DEEP:.0f}），疲劳积累较深：'
                '优先安排恢复日，避免连续高强度课次。',
                'load_analysis.build_load', window, dict(base_values)))
        elif tsb is not None and tsb < TSB_HIGH:
            advice.append(_item(
                'tsb-high-fatigue', 'caution',
                f'当前 TSB 为 {tsb:.1f}（介于 {TSB_DEEP:.0f} 与 {TSB_HIGH:.0f} 之间），'
                '疲劳偏高：关注恢复与睡眠，谨慎增加负荷。',
                'load_analysis.build_load', window, dict(base_values)))
        if ratio is not None and ratio > ACWR_LIMIT:
            advice.append(_item(
                'acwr-spike', 'caution',
                f'急慢性负荷比为 {ratio:.2f}（高于 {ACWR_LIMIT:.1f}），近期负荷增长较快：'
                '建议放缓负荷增速，合理安排恢复。',
                'load_analysis.build_load', window,
                {'acute_chronic_ratio': ratio, 'current_atl': atl, 'current_ctl': ctl}))
        if tsb is not None and TSB_HIGH <= tsb <= TSB_BALANCED_HI:
            advice.append(_item(
                'load-balanced', 'info',
                f'当前 TSB 为 {tsb:.1f}（介于 {TSB_HIGH:.0f} 与 {TSB_BALANCED_HI:.0f} 之间），'
                '负荷与恢复基本平衡：可按计划推进训练。',
                'load_analysis.build_load', window, dict(base_values)))

    if has_zones and zones.get('high_pct') is not None \
            and zones['high_pct'] > HIGH_INTENSITY_PCT_LIMIT:
        advice.append(_item(
            'high-intensity-share', 'caution',
            f'最近 {len(zones["activity_ids"])} 次有心率区间数据的活动中，'
            f'高强度区间（最高 {HIGH_ZONE_COUNT} 个区间）停留占总时长 '
            f'{zones["high_pct"]:.1f}%（高于 {HIGH_INTENSITY_PCT_LIMIT:.0f}%）：'
            '建议降低高强度课次占比，增加低强度有氧训练比例。',
            'zone_analysis.zone_trend',
            {'kind': 'hr', 'activity_ids': list(zones['activity_ids']),
             'first_start': zones.get('first_start'), 'last_start': zones.get('last_start')},
            {'high_seconds': zones['high_seconds'], 'total_seconds': zones['total_seconds'],
             'high_pct': zones['high_pct'], 'limit_pct': HIGH_INTENSITY_PCT_LIMIT}))

    # 周跑量环比：仅最近两个完整自然周（[-2] vs [-3]）；本周进行中不参与。
    if len(weeks) >= 3:
        prev, cur = weeks[-3], weeks[-2]
        pk, ck = prev.get('distance_km'), cur.get('distance_km')
        if prev.get('count', 0) > 0 and cur.get('count', 0) > 0 \
                and pk is not None and ck is not None and pk > 0:
            increase = (ck - pk) / pk * 100.0
            if increase > WEEKLY_INCREASE_LIMIT_PCT:
                advice.append(_item(
                    'weekly-volume-jump', 'caution',
                    f'上周（{cur["week_start"]} 起）跑量 {ck:.2f} 公里，较前一周'
                    f'（{prev["week_start"]} 起）{pk:.2f} 公里增长 {increase:.1f}%，'
                    f'超过 {WEEKLY_INCREASE_LIMIT_PCT:.0f}% 循序渐进参考：'
                    '建议控制跑量增幅，留意身体反应。',
                    'training_stats.training_stats',
                    {'weeks': [prev['week_start'], cur['week_start']]},
                    {'prev_distance_km': pk, 'cur_distance_km': ck,
                     'increase_pct': increase, 'limit_pct': WEEKLY_INCREASE_LIMIT_PCT}))

    advice.sort(key=lambda a: RULE_ORDER.index(a['rule_id']))
    has_advice = has_load or has_zones or has_weekly
    return {'rule_set_version': RULE_SET_VERSION, 'has_advice': has_advice,
            'advice': advice, 'disclaimer': DISCLAIMER,
            'no_data_text': None if has_advice else NO_DATA,
            'assumptions': ASSUMPTIONS}


def training_advice(store, uid, days=90, today=None, profile=None, now=None, *, include_coach=False, threshold=None):
    """收集器：复用 owner-scoped 分析函数 → 纯规则组合。不新增存储。

    days 为负荷窗口（7..365，调用方校验）；区间取最近 90 次活动的心率区间；
    周统计取 now 所在年的 weekly_trend（相对 now 的最近 12 周）。
    """
    load = build_load(store, uid, days=days, today=today, profile=profile)
    zones = aggregate_hr_zones(zone_trend(store, uid, 'hr', limit=90))
    now_dt = now if now is not None else datetime.now(timezone.utc)
    stats = training_stats(store, uid, now_dt.astimezone(_BJT).year, now=now_dt)
    result = evaluate_rules(load, zones, stats['weekly_trend'])
    result['days'] = days
    result['timezone'] = 'Asia/Shanghai'
    if include_coach:
        from .coach_rules import coach_focus
        result['coach_focus'] = coach_focus(store, uid, now_dt.astimezone(_BJT).date(), threshold)
    result['generated_at'] = datetime.now(timezone.utc).isoformat()
    return result


# ---- r42c 建议采纳/忽略（最小垂直切片；不触碰上方规则算法与文案） ----

def advice_ack_on(app):
    """全仓唯一旗标取值点 TRAINING_ADVICE_ACK_ENABLED：env 仅 '1' 开、默认关。

    与 coach_rules.coach_rules_on 同款判定：config 未注入时回退读 env（严格 '1'）；
    config 值接受 True/int 1/字符串 '1'，其余一律 False。schema v19 迁移不受本旗标
    控制（升级无条件、功能行为有条件），只有建议响应合入 ack_state 与 /advice/ack
    读写路径检查本函数。"""
    if 'TRAINING_ADVICE_ACK_ENABLED' not in app.config:
        return os.environ.get('TRAINING_ADVICE_ACK_ENABLED') == '1'
    value = app.config['TRAINING_ADVICE_ACK_ENABLED']
    return value is True or (type(value) is int and value == 1) or (type(value) is str and value == '1')


ADVICE_ID_FIELDS = ('rule_id', 'rule_set_version', 'text', 'evidence')
ADVICE_ID_LENGTH = 16


def advice_id(item):
    """单条建议的稳定标识（纯函数，同输入同 today 参数下跨进程/重启不变）。

    载荷＝_item() 实际输出中的确定性字段（rule_id/rule_set_version/text/evidence，
    见上方 _item），按固定字段序 json.dumps（sort_keys、紧凑分隔符、ensure_ascii）后
    取 sha256 十六进制前 16 位。刻意不含 generated_at/why/ack_state 等非确定或后加键：
    建议是即时计算不落表的，采纳状态只锚定「规则＋证据载荷」本身；数据窗口或文案变
    → id 变 → 旧状态不误挂到新建议上（宁可显示未处理，不谎称已批准）。"""
    payload = json.dumps([[name, item.get(name)] for name in ADVICE_ID_FIELDS],
                         sort_keys=True, separators=(',', ':'), ensure_ascii=True,
                         default=repr)
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()[:ADVICE_ID_LENGTH]
