"""训练建议『为什么这么练』解释层（2.18.0）：纯确定性，无 LLM/无模型。

契约（本模块守护）：
- trigger：原样引用触发该条 advice 的 evidence（source/window/values，不换算、不改写）；
- reading：一句话『数据意味着什么』的模板句——一般训练常识，
  禁医疗诊断/伤病判断/疗效断言（沿用 training_advice 模块的 disclaimer 纪律）；
- refs：引用 source（可审计）。
- recovery_context：从该 owner 的 health_shards 近 7 天数据生成恢复上下文：
  sleep_avg_minutes（total_minutes 均值）/ stress_avg（avg 均值）/
  hrv_avg_ms（avg_ms 均值）/ body_battery_last_end（最近一天的 end 值）。
  任一指标无数据 → 该字段 null（UI 显示『暂无』），不推断、不插值、不补零；
  全空 → has_recovery=False。
- 版本化：explanation_version；同输入同输出（规则顺序固定、舍入固定）。
- 零新增：不新增表、不新增外部调用、不新增旗标——由 TRAINING_ADVICE_ENABLED
  门控（关＝端点 404，既有语义不变）；health_shards 只经既有 store 读接口。
"""
from datetime import date, timedelta

EXPLANATION_VERSION = 'advice-explain-1'
RECOVERY_WINDOW_DAYS = 7

# 逐规则解读模板（一般训练常识；禁诊断/伤病/疗效断言）。
# 键与 training_advice.RULE_ORDER 的 rule_id 一一对应；未知 rule_id 走 _fallback_reading。
READINGS = {
    'tsb-deep-fatigue': (
        'TSB（训练状态）反映近期负荷与恢复的差值：数值越低，说明近期负荷相对恢复越多。'
        '此档位下的一般训练常识是优先安排恢复、避免连续高强度课次。'),
    'tsb-high-fatigue': (
        'TSB 处于疲劳偏高区间：近期负荷略多于恢复。'
        '一般训练常识是关注恢复与睡眠，谨慎增加负荷。'),
    'acwr-spike': (
        '急慢性负荷比（ACWR）衡量近期负荷相对长期基线的增长：比值越高，负荷上升越快。'
        '一般训练常识是放缓负荷增速，给身体适应时间。'),
    'high-intensity-share': (
        '高强度区间停留占比偏高，说明近期课次强度较集中。'
        '一般训练常识是降低高强度占比、增加低强度有氧训练比例。'),
    'weekly-volume-jump': (
        '周跑量短期增幅较大。一般训练常识是循序渐进（常见参考为周增幅不超过 10%），'
        '给身体适应时间。'),
    'load-balanced': (
        'TSB 处于平衡区间：近期负荷与恢复大体匹配。'
        '一般训练常识是可按计划推进训练。'),
}


def _num(value):
    """有限数值（int/float，排除 bool）；否则 None。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value != value or value in (float('inf'), float('-inf')):
        return None
    return value


def _fallback_reading(rule_id, rule_set_version):
    return '该条建议由规则 %s（%s）基于上方引用证据生成，属一般训练参考。' % (
        rule_id or '未知规则', rule_set_version or '未知版本')


def explain_advice(advice_result, recovery=None):
    """为每条 advice 生成 why（trigger 原样引用＋reading 模板句＋refs）。

    advice_result: training_advice 的输出 dict（含 advice 列表）；
    recovery: recovery_context_from_shards 的输出 dict（或 None＝无恢复上下文）。
    返回新 dict（不修改输入）：advice 每条加 why；顶层加 recovery_context＋
    explanation_version；其余字段（has_advice/no_data_text/disclaimer 等）原样保留。
    无 advice 时 advice 保持空列表、no_data 占位不变。
    """
    out = dict(advice_result or {})
    items = []
    for a in out.get('advice') or []:
        item = dict(a)
        ev = a.get('evidence') or {}
        reading = READINGS.get(a.get('rule_id'))
        item['why'] = {
            'trigger': {
                'source': ev.get('source'),
                'window': ev.get('window'),
                'values': ev.get('values'),
            },
            'reading': reading if reading is not None else _fallback_reading(
                a.get('rule_id'), a.get('rule_set_version')),
            'refs': [ev['source']] if ev.get('source') else [],
        }
        items.append(item)
    out['advice'] = items
    out['recovery_context'] = recovery
    out['explanation_version'] = EXPLANATION_VERSION
    return out


def recovery_context_from_shards(shards, end_date=None):
    """从 health_shards 行（store.health_shards 输出形状）生成近 7 天恢复上下文。

    shards: [{'garmin_date': ISO, 'metric': str, 'value': dict, 'imported_at': str}, ...]
    end_date: ISO 日期（窗口含端点）；None＝今天。窗口＝[end_date-6, end_date]。
    纯确定性：同输入同输出。任一指标无数据 → 该字段 None（不推断）；全空 → has_recovery=False。
    """
    end = date.fromisoformat(end_date) if end_date else date.today()
    start = end - timedelta(days=RECOVERY_WINDOW_DAYS - 1)
    sleep_vals, stress_vals, hrv_vals = [], [], []
    bb_last_date, bb_last_val = None, None
    for item in shards or []:
        try:
            d = date.fromisoformat(item['garmin_date'])
        except Exception:
            continue
        if d < start or d > end:
            continue
        value = item.get('value') or {}
        metric = item.get('metric')
        if metric == 'sleep':
            x = _num(value.get('total_minutes'))
            if x is not None:
                sleep_vals.append(x)
        elif metric == 'stress':
            x = _num(value.get('avg'))
            if x is not None:
                stress_vals.append(x)
        elif metric == 'hrv':
            x = _num(value.get('avg_ms'))
            if x is not None:
                hrv_vals.append(x)
        elif metric == 'body_battery':
            x = _num(value.get('end'))
            if x is not None and (bb_last_date is None or d > bb_last_date):
                bb_last_date, bb_last_val = d, x
    return {
        'window': {'start': start.isoformat(), 'end': end.isoformat(),
                   'days': RECOVERY_WINDOW_DAYS},
        'has_recovery': bool(sleep_vals or stress_vals or hrv_vals
                             or bb_last_val is not None),
        'sleep_avg_minutes': round(sum(sleep_vals) / len(sleep_vals), 1) if sleep_vals else None,
        'stress_avg': round(sum(stress_vals) / len(stress_vals), 1) if stress_vals else None,
        'hrv_avg_ms': round(sum(hrv_vals) / len(hrv_vals), 1) if hrv_vals else None,
        'body_battery_last_end': bb_last_val,
    }
