"""P3 缺口批切片⑨ 可调整训练计划草案 契约测试（TDD red）。AGPL-3.0

覆盖：确定性规则引擎（plan-rules-1：数字忠实/引用存在/不诊断/无输入不推断）、
跑量目标≤10% 循序渐进上限、疲劳档降量（TSB 深/高沿用 load_analysis 阈值、ACWR 1.5）、
完整自然周基线（北京周一边界、本周进行中不参与）、owner 隔离、软删、
版本/diff/撤销、schema v10 迁移与回滚、TRAINING_PLAN_ENABLED 默认关。
"""
import json
import math
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction

import pytest
from flask import Flask, g

from running import register_running
from running.running_store import RunningStore, SCHEMA_VERSION
from running.training_plan import (
    RULE_SET_VERSION, DISCLAIMER, NO_DATA, DAY_TYPES,
    TSB_DEEP, TSB_HIGH, ACWR_LIMIT, WEEKLY_INCREASE_LIMIT_PCT,
    DEEP_FACTOR, HIGH_FACTOR, SPIKE_FACTOR, BALANCED_FACTOR, UNKNOWN_FACTOR,
    fatigue_level, base_week, volume_factor, next_monday,
    build_plan, training_plan, validate_plan_content, plan_diff,
)

BJT = timezone(timedelta(hours=8))
NOW = datetime(2026, 11, 18, 12, 0, tzinfo=BJT)   # 周三；本周一=2026-11-16，下周一=2026-11-23
TODAY = date(2026, 11, 18)
# 独立参考因子表（规格常量，不复算实现）
FACTORS = {'deep': 0.8, 'high': 0.9, 'spike': 1.0, 'balanced': 1.1, 'unknown': 1.0}
# 独立参考周结构（规格常量）
PATTERN_A = ['easy', 'quality', 'rest', 'easy', 'quality', 'rest', 'long']
PATTERN_B = ['easy', 'recovery', 'rest', 'easy', 'recovery', 'rest', 'long']
PATTERN_C = ['recovery', 'rest', 'easy', 'rest', 'recovery', 'rest', 'easy']
RATIOS_A = [0.18, 0.14, 0.0, 0.18, 0.14, 0.0, 0.36]
RATIOS_B = [0.20, 0.10, 0.0, 0.20, 0.10, 0.0, 0.40]
RATIOS_C = [0.20, 0.0, 0.30, 0.0, 0.20, 0.0, 0.30]


def _load_payload(tsb=None, ratio=None, ctl=20.0, atl=30.0, days=90,
                  start='2026-08-21', end='2026-11-18', has_data=True):
    """合成 build_load 形状载荷（纯规则测试输入；数值为已知参考）。"""
    series = [{'date': (date.fromisoformat(start) + timedelta(days=i)).isoformat(),
               'activities': 0, 'daily_load': 0.0, 'ctl': 0.0, 'atl': 0.0, 'tsb': 0.0}
              for i in range(days)]
    if has_data:
        series[-1]['activities'] = 1
    return {'days': days, 'series': series,
            'summary': {'current_ctl': ctl, 'current_atl': atl, 'current_tsb': tsb,
                        'acute_chronic_ratio': ratio, 'interpretation': '参考'},
            'assumptions': {}, 'generated_at': '2026-11-18T04:00:00+00:00'}


def _weekly(last_km=38.4, prev_km=16.0, last_count=4, prev_count=4):
    """12 周趋势形状：本周 [-1]（2026-11-16 起）进行中；[-2]=上周、[-3]=上上周完整。"""
    weeks = [{'week_start': (date(2026, 8, 31) + timedelta(weeks=i)).isoformat(),
              'distance_km': None, 'count': 0, 'duration_s': 0} for i in range(12)]
    weeks[-3].update(distance_km=prev_km, count=prev_count, duration_s=3600)
    weeks[-2].update(distance_km=last_km, count=last_count, duration_s=3600)
    return weeks


# ---------- 无输入则不给推断 ----------

def test_no_input_no_plan():
    p = build_plan(None, None, NOW)
    assert p['has_plan'] is False
    assert p['days'] == []
    assert p['volume_target_km'] is None
    assert p['base'] is None
    assert p['no_data_text'] == NO_DATA
    assert p['rule_set_version'] == RULE_SET_VERSION
    assert '非医疗建议' in p['disclaimer'] and '需你确认后执行' in p['disclaimer']


def test_empty_load_and_empty_weekly_no_inference():
    p = build_plan(_load_payload(has_data=False), [], NOW)
    assert p['has_plan'] is False and p['days'] == []
    assert p['no_data_text'] == NO_DATA


def test_current_week_only_no_plan():
    # 仅本周（[-1]）进行中活动：无完整自然周基线 → 不推断
    weeks = _weekly(last_km=None, last_count=0, prev_km=None, prev_count=0)
    weeks[-1].update(distance_km=50.0, count=6)
    p = build_plan(_load_payload(tsb=0.0, ratio=1.0), weeks, NOW)
    assert p['has_plan'] is False and p['days'] == []


def test_load_only_no_complete_week_no_plan():
    # 有负荷但无任何完整周跑量 → 无基线不推断
    p = build_plan(_load_payload(tsb=0.0, ratio=1.0),
                   _weekly(last_km=None, last_count=0, prev_km=None, prev_count=0), NOW)
    assert p['has_plan'] is False


# ---------- 疲劳档：阈值沿用 load_analysis.interpret，不另立 ----------

def test_fatigue_level_boundaries():
    assert fatigue_level(-30.1, None) == 'deep'
    assert fatigue_level(-30.0, None) == 'high'      # -30 属「偏高」档（interpret: <-30 才较深）
    assert fatigue_level(-10.1, None) == 'high'
    assert fatigue_level(-10.0, None) == 'balanced'
    assert fatigue_level(5.0, 1.0) == 'balanced'
    assert fatigue_level(0.0, 1.51) == 'spike'       # ACWR > 1.5 → 放缓（同 interpret）
    assert fatigue_level(0.0, 1.5) == 'balanced'
    assert fatigue_level(None, None) == 'unknown'
    assert fatigue_level(None, 2.0) == 'unknown'     # 无 TSB 不推断（ratio 单独不成立）


def test_volume_factor_table():
    assert volume_factor('deep') == DEEP_FACTOR == 0.8
    assert volume_factor('high') == HIGH_FACTOR == 0.9
    assert volume_factor('spike') == SPIKE_FACTOR == 1.0
    assert volume_factor('balanced') == BALANCED_FACTOR == pytest.approx(
        1.0 + WEEKLY_INCREASE_LIMIT_PCT / 100.0)
    assert volume_factor('unknown') == UNKNOWN_FACTOR == 1.0


# ---------- 完整自然周基线 ----------

def test_base_week_prefers_most_recent_complete():
    weeks = _weekly(last_km=38.4, prev_km=16.0)
    w, km = base_week(weeks)
    assert w['week_start'] == '2026-11-09' and km == 38.4


def test_base_week_falls_back_when_recent_invalid():
    # 上周无活动/缺距离 → 回退上上周（不插算）
    w, km = base_week(_weekly(last_km=None, last_count=0, prev_km=16.0))
    assert w['week_start'] == '2026-11-02' and km == 16.0
    w2, km2 = base_week(_weekly(last_km=16.0, last_count=0, prev_km=10.0))
    assert w2['week_start'] == '2026-11-02' and km2 == 10.0
    assert base_week(_weekly(last_km=None, last_count=0, prev_km=None, prev_count=0)) == (None, None)
    assert base_week([]) == (None, None)
    assert base_week(None) == (None, None)


def test_base_week_excludes_partial_current_week():
    weeks = _weekly(last_km=None, last_count=0, prev_km=None, prev_count=0)
    weeks[-1].update(distance_km=99.0, count=9)
    assert base_week(weeks) == (None, None)


# ---------- 跑量目标：≤10% 上限、疲劳降量、数字忠实 ----------

def test_volume_target_balanced_progressive_at_cap():
    # 平衡档：+10%（恰在循序渐进上限，不超过）
    p = build_plan(_load_payload(tsb=0.0, ratio=1.0), _weekly(), NOW)
    assert p['level'] == 'balanced'
    assert p['volume_target_km'] == round(38.4 * 1.1, 1) == 42.2
    assert p['volume_target_km'] <= 38.4 * (1 + WEEKLY_INCREASE_LIMIT_PCT / 100) + 1e-9


def test_volume_target_fatigue_reductions():
    deep = build_plan(_load_payload(tsb=-35.24, ratio=1.2), _weekly(), NOW)
    assert deep['level'] == 'deep'
    assert deep['volume_target_km'] == round(38.4 * 0.8, 1) == 30.7
    high = build_plan(_load_payload(tsb=-15.0, ratio=1.0), _weekly(), NOW)
    assert high['level'] == 'high'
    assert high['volume_target_km'] == round(38.4 * 0.9, 1) == 34.6
    spike = build_plan(_load_payload(tsb=0.0, ratio=1.62), _weekly(), NOW)
    assert spike['level'] == 'spike'
    assert spike['volume_target_km'] == round(38.4 * 1.0, 1) == 38.4
    unknown = build_plan(None, _weekly(), NOW)
    assert unknown['level'] == 'unknown'
    assert unknown['volume_target_km'] == 38.4


def test_volume_target_never_exceeds_10pct_for_any_level():
    for tsb, ratio, level in ((-40.0, 2.0, 'deep'), (-15.0, 1.0, 'high'),
                              (0.0, 1.62, 'spike'), (0.0, 1.0, 'balanced'), (None, None, 'unknown')):
        load = _load_payload(tsb=tsb, ratio=ratio) if tsb is not None else None
        p = build_plan(load, _weekly(), NOW)
        assert p['level'] == level
        assert p['volume_target_km'] <= 38.4 * 1.1 + 1e-9, level


def test_week_structure_by_level():
    cases = [(_load_payload(tsb=0.0, ratio=1.0), 'balanced', PATTERN_A, RATIOS_A),
             (None, 'unknown', PATTERN_A, RATIOS_A),
             (_load_payload(tsb=-15.0, ratio=1.0), 'high', PATTERN_B, RATIOS_B),
             (_load_payload(tsb=0.0, ratio=1.62), 'spike', PATTERN_B, RATIOS_B),
             (_load_payload(tsb=-35.24, ratio=1.2), 'deep', PATTERN_C, RATIOS_C)]
    for load, level, pattern, ratios in cases:
        p = build_plan(load, _weekly(), NOW)
        assert p['level'] == level
        assert [d['type'] for d in p['days']] == pattern, level


def test_day_km_fidelity_independent_reference():
    # 独立手算：target_unrounded = 38.4 × 1.1 = 42.24；单日 km = round(42.24 × ratio, 1)
    p = build_plan(_load_payload(tsb=0.0, ratio=1.0), _weekly(), NOW)
    expect_km = [round(42.24 * r, 1) if r else None for r in RATIOS_A]
    assert [d['km'] for d in p['days']] == expect_km
    # text 数值＝km 经固定 1 位小数（数字忠实，不改写）
    assert p['days'][0]['text'] == '轻松跑 7.6 公里'
    assert p['days'][1]['text'] == '质量课 5.9 公里'
    assert p['days'][6]['text'] == '长距离 15.2 公里'
    assert p['days'][2]['text'] == '休息' and p['days'][2]['km'] is None
    # deep：target_unrounded = 38.4 × 0.8 = 30.72
    pd = build_plan(_load_payload(tsb=-35.24, ratio=1.2), _weekly(), NOW)
    assert [d['km'] for d in pd['days']] == [round(30.72 * r, 1) if r else None for r in RATIOS_C]
    assert pd['days'][0]['text'] == '恢复跑 6.1 公里'
    assert pd['days'][2]['text'] == '轻松跑 9.2 公里'


def test_week_start_is_next_monday_bjt():
    p = build_plan(_load_payload(tsb=0.0, ratio=1.0), _weekly(), NOW)
    assert p['week_start'] == '2026-11-23'          # 下周一（北京）
    assert [d['date'] for d in p['days']] == [
        (date(2026, 11, 23) + timedelta(days=i)).isoformat() for i in range(7)]
    assert next_monday(NOW) == date(2026, 11, 23)
    # 周一当天 → 仍取「下一」周（本周进行中不参与）
    monday = datetime(2026, 11, 16, 9, 0, tzinfo=BJT)
    assert next_monday(monday) == date(2026, 11, 23)
    # UTC 输入按北京日期折算（11-23 00:30 UTC = 11-23 08:30 BJT 周三）
    assert next_monday(datetime(2026, 11, 22, 17, 0, tzinfo=timezone.utc)) == date(2026, 11, 30)


def test_evidence_window_and_values_full_precision():
    p = build_plan(_load_payload(tsb=-35.24, ratio=1.62, ctl=21.37, atl=56.61), _weekly(), NOW)
    ev = p['evidence']
    assert ev['window']['base_week'] == '2026-11-09'
    assert ev['window']['load_start'] == '2026-08-21'
    assert ev['window']['load_end'] == '2026-11-18'
    assert ev['window']['load_days'] == 90
    # evidence.values 存原始全精度（可审计），非 text 的舍入值
    assert ev['values']['current_tsb'] == -35.24
    assert ev['values']['acute_chronic_ratio'] == 1.62
    assert ev['values']['base_distance_km'] == 38.4
    assert ev['values']['level'] == 'deep'
    assert p['base'] == {'week_start': '2026-11-09', 'distance_km': 38.4}


def test_no_diagnosis_words_and_disclaimer():
    p = build_plan(_load_payload(tsb=-40.0, ratio=2.0), _weekly(), NOW)
    banned = ('诊断', '伤病', '损伤', '治疗', '疗效', '处方', '疾病', '痊愈', '医嘱')
    for d in p['days']:
        for w in banned:
            assert w not in d['text']
    assert '非医疗建议' in p['disclaimer']
    assert '训练参考草案' in p['disclaimer']


def test_determinism_same_input_same_output():
    args = (_load_payload(tsb=-35.24, ratio=1.62), _weekly(), NOW)
    outs = [json.dumps(build_plan(*args), ensure_ascii=False, sort_keys=True) for _ in range(3)]
    assert outs[0] == outs[1] == outs[2]


def test_assumptions_disclose_rule_set():
    p = build_plan(_load_payload(tsb=0.0, ratio=1.0), _weekly(), NOW)
    a = p['assumptions']
    assert a['rule_set_version'] == RULE_SET_VERSION == 'plan-rules-1'
    assert a['thresholds']['tsb_deep'] == TSB_DEEP == -30.0
    assert a['thresholds']['tsb_high'] == TSB_HIGH == -10.0
    assert a['thresholds']['acwr_limit'] == ACWR_LIMIT == 1.5
    assert a['thresholds']['weekly_increase_limit_pct'] == WEEKLY_INCREASE_LIMIT_PCT == 10.0
    assert a['factors'] == {'deep': 0.8, 'high': 0.9, 'spike': 1.0, 'balanced': 1.1, 'unknown': 1.0}
    assert 'no_input' in a and 'disclaimer' in a and 'patterns' in a


def test_day_types_constant():
    assert DAY_TYPES == ('easy', 'quality', 'recovery', 'rest', 'long')


# ---------- 用户调整内容校验 + diff（纯函数） ----------

def _content(week_start='2026-11-23', target=42.2, changes=None):
    days = []
    for i, t in enumerate(PATTERN_A):
        km = None if t == 'rest' else round(42.24 * RATIOS_A[i], 1)
        days.append({'day': i, 'type': t, 'km': km,
                     'text': '休息' if t == 'rest' else '%s %.1f 公里' % ({
                         'easy': '轻松跑', 'quality': '质量课', 'recovery': '恢复跑',
                         'long': '长距离'}[t], km)})
    if changes:
        for i, patch in changes.items():
            days[i].update(patch)
    return {'week_start': week_start, 'volume_target_km': target, 'days': days}


def test_validate_plan_content_ok_and_dates_derived():
    c = validate_plan_content('2026-11-23', 42.2, _content()['days'])
    assert c['week_start'] == '2026-11-23'
    assert c['volume_target_km'] == 42.2
    assert [d['date'] for d in c['days']] == [
        (date(2026, 11, 23) + timedelta(days=i)).isoformat() for i in range(7)]
    # rest 天 km 归一为 None（客户端传 0 也不带数字）
    c2 = validate_plan_content('2026-11-23', None,
                               [dict(d, km=0) for d in _content()['days']])
    assert c2['days'][2]['km'] is None and c2['volume_target_km'] is None


@pytest.mark.parametrize('bad', [
    ('2026-11-24', 42.2, None),        # 非周一
    ('2026-11-23', 42.2, 'len6'),      # 天数不足
    ('2026-11-23', 42.2, 'badtype'),   # 类型非法
    ('2026-11-23', 42.2, 'negkm'),     # 负跑量
    ('2026-11-23', 42.2, 'emptytext'), # 文案为空
    ('2026-13-01', 42.2, None),        # 日期非法
    ('2026-11-23', -1.0, None),        # 负目标
    ('2026-11-23', float('nan'), None),
])
def test_validate_plan_content_rejects(bad):
    ws, target, kind = bad
    days = _content()['days']
    if kind == 'len6':
        days = days[:6]
    elif kind == 'badtype':
        days = [dict(d) for d in days]
        days[0] = dict(days[0], type='sprint')
    elif kind == 'negkm':
        days = [dict(d) for d in days]
        days[0] = dict(days[0], km=-5.0)
    elif kind == 'emptytext':
        days = [dict(d) for d in days]
        days[0] = dict(days[0], text='  ')
    with pytest.raises(ValueError):
        validate_plan_content(ws, target, days)


def test_plan_diff_detects_all_field_kinds():
    old = _content()
    new = _content(week_start='2026-12-07', target=40.0,
                   changes={1: {'type': 'easy', 'km': 7.0, 'text': '轻松跑 7.0 公里'}})
    diff = plan_diff(old, new)
    assert {'field': 'week_start', 'from': '2026-11-23', 'to': '2026-12-07'} in diff
    assert {'field': 'volume_target_km', 'from': 42.2, 'to': 40.0} in diff
    assert {'day': 1, 'field': 'type', 'from': 'quality', 'to': 'easy'} in diff
    assert {'day': 1, 'field': 'km', 'from': 5.9, 'to': 7.0} in diff
    assert any(e.get('day') == 1 and e['field'] == 'text' for e in diff)
    assert plan_diff(old, old) == []
    # 顺序固定：week_start → volume_target_km → days 0..6 × (type,km,text)
    keys = [(e.get('day'), e['field']) for e in diff]
    assert keys == [(None, 'week_start'), (None, 'volume_target_km'),
                    (1, 'type'), (1, 'km'), (1, 'text')]


# ---------- 收集器：复用真实分析函数（owner-scoped） ----------

@pytest.fixture()
def store(tmp_path):
    return RunningStore(tmp_path / 'running.db')


def _act(start, distance=10000, duration=1800, hr=None, source='fit'):
    row = {'source': source, 'sport': 'running', 'start_time': start,
           'distance_m': distance, 'duration_s': duration}
    if hr is not None:
        row['avg_hr'] = hr
    return row


def test_collector_empty_store_no_plan(store):
    p = training_plan(store, 'u1', today=TODAY, now=NOW)
    assert p['has_plan'] is False and p['days'] == []
    assert p['no_data_text'] == NO_DATA
    assert p['timezone'] == 'Asia/Shanghai'


def test_collector_independent_ewma_reference(store):
    # 上周（11-09 周）2×5km@140/30min=10.0；上上周（11-02 周）2×8km@140/40min=16.0
    for d in ('2026-11-10', '2026-11-12'):
        store.add('u1', _act(f'{d}T04:00:00+00:00', distance=5000, duration=1800, hr=140))
    for d in ('2026-11-03', '2026-11-05'):
        store.add('u1', _act(f'{d}T04:00:00+00:00', distance=8000, duration=2400, hr=140))
    p = training_plan(store, 'u1', days=90, today=TODAY, now=NOW)
    # 独立参考：Fraction EWMA（CTL42/ATL7，男 hrmax190/hrrest60，窗口 today-89..today）
    def ref_trimp(dur_min, hr):
        d = Fraction(hr - 60, 190 - 60)
        return Fraction(dur_min) * d * Fraction(64, 100) * Fraction(math.exp(1.92 * float(d)))
    daily = {'2026-11-10': ref_trimp(30, 140), '2026-11-12': ref_trimp(30, 140),
             '2026-11-03': ref_trimp(40, 140), '2026-11-05': ref_trimp(40, 140)}
    ctl = atl = Fraction(0)
    ref_tsb = None
    for i in range(90):
        d = (TODAY - timedelta(days=89) + timedelta(days=i)).isoformat()
        load = daily.get(d, Fraction(0))
        ctl += (load - ctl) * Fraction(1, 42)
        atl += (load - atl) * Fraction(1, 7)
        if d == TODAY.isoformat():
            break
        ref_tsb = ctl - atl
    ref_tsb = float(ref_tsb)
    ref_ratio = float(atl / ctl)   # build_load 口径：当日更新后的 ATL/CTL
    # 独立推导期望档位（规格阈值：TSB -30/-10、ACWR 1.5）
    if ref_tsb < -30:
        level = 'deep'
    elif ref_tsb < -10:
        level = 'high'
    elif ref_ratio > 1.5:
        level = 'spike'
    else:
        level = 'balanced'
    assert p['has_plan'] is True
    assert p['level'] == level
    assert p['base'] == {'week_start': '2026-11-09', 'distance_km': 10.0}
    assert p['volume_target_km'] == round(10.0 * FACTORS[level], 1)
    assert p['week_start'] == '2026-11-23'
    assert p['evidence']['values']['current_tsb'] == pytest.approx(ref_tsb, abs=1e-6)
    assert p['evidence']['window']['base_week'] == '2026-11-09'


def test_collector_owner_isolation(store):
    store.add('A', _act('2026-11-10T04:00:00+00:00', distance=21097, hr=165))
    store.add('A', _act('2026-11-12T04:00:00+00:00', distance=12500, hr=160))
    pa = training_plan(store, 'A', today=TODAY, now=NOW)
    pb = training_plan(store, 'B', today=TODAY, now=NOW)
    assert pa['has_plan'] is True
    assert pb['has_plan'] is False and pb['days'] == []
    blob = json.dumps(pb, ensure_ascii=False)
    assert '21097' not in blob


def test_collector_determinism(store):
    store.add('u1', _act('2026-11-10T04:00:00+00:00', distance=12500, hr=150))
    store.add('u1', _act('2026-11-12T04:00:00+00:00', distance=12500, hr=150))
    p1 = training_plan(store, 'u1', today=TODAY, now=NOW)
    p2 = training_plan(store, 'u1', today=TODAY, now=NOW)
    assert p1['days'] == p2['days']
    assert p1['volume_target_km'] == p2['volume_target_km']
    assert p1['has_plan'] == p2['has_plan']


# ---------- schema v10：training_plan 表（additive、owner 隔离、软删、版本化） ----------

def test_schema_v10_training_plan_table(store):
    assert SCHEMA_VERSION == 20
    with store.conn() as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION
        cols = {r[1] for r in conn.execute('PRAGMA table_info(training_plan)')}
        idx = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='training_plan'")}
    assert cols == {'id', 'user_id', 'version', 'plan_json', 'status', 'diff_json',
                    'created_at', 'confirmed_at', 'deleted_at'}
    assert any('training_plan_user' in n for n in idx)


def test_v9_to_v10_migration_additive(tmp_path):
    """v9 库重开 → 补建 training_plan（CREATE IF NOT EXISTS），旧数据零丢失、幂等。"""
    db = str(tmp_path / 'v9.db')
    store = RunningStore(db)
    store.add(1, {'start_time': '2026-11-10T07:00:00+08:00', 'sport': 'running',
                  'distance_m': 5000, 'duration_s': 1800, 'source': 'fit',
                  'file_sha256': 'plan-legacy-sha'})
    with store.conn() as conn:
        conn.execute("INSERT INTO sync_state (user_id,last_run_at,status,error) "
                     "VALUES (1,'2026-11-22T00:00:00+00:00','ok',NULL)")
        # 模拟 v9 库：撤掉 v10 新表并回退版本号
        conn.execute('DROP TABLE training_plan')
        conn.execute('PRAGMA user_version = 9')
    again = RunningStore(db)   # v10 代码重开 v9 库：additive 补表，旧数据零丢失
    with again.conn() as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION
        assert conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='training_plan'"
        ).fetchone()[0] == 1
        st = conn.execute('SELECT * FROM sync_state WHERE user_id=1').fetchone()
    assert st['last_run_at'] == '2026-11-22T00:00:00+00:00' and st['status'] == 'ok'
    assert len(again.activities(1)) == 1
    again2 = RunningStore(db)   # 幂等重跑
    with again2.conn() as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION


def test_rollback_to_v9_code_keeps_plan_data(tmp_path):
    """回滚演练：v10 库（含计划数据）重置 user_version=9（模拟 v9 代码），
    再被 v10 代码重开 → 版本回 10，计划数据无损（绝不 DROP）。"""
    db = str(tmp_path / 'rollback.db')
    store = RunningStore(db)
    plan = {'week_start': '2026-11-23', 'volume_target_km': 10.0,
            'days': [{'day': i, 'date': (date(2026, 11, 23) + timedelta(days=i)).isoformat(),
                      'type': 'rest', 'km': None, 'text': '休息'} for i in range(7)]}
    store.save_plan(1, plan)
    with store.conn() as conn:
        conn.execute('PRAGMA user_version = 9')   # 模拟回滚到 v9 代码（不迁移、不 DROP）
    again = RunningStore(db)
    cur = again.current_plan(1)
    assert cur is not None and cur['version'] == 1
    assert cur['plan']['week_start'] == '2026-11-23'
    assert cur['plan']['volume_target_km'] == 10.0
    with again.conn() as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION


# ---------- store CRUD：版本/软删/确认/撤销/owner 隔离 ----------

def _plan_payload(target=10.0):
    return {'week_start': '2026-11-23', 'volume_target_km': target,
            'days': [{'day': i, 'date': (date(2026, 11, 23) + timedelta(days=i)).isoformat(),
                      'type': 'easy' if i % 2 == 0 else 'rest',
                      'km': 5.0 if i % 2 == 0 else None,
                      'text': '轻松跑 5.0 公里' if i % 2 == 0 else '休息'} for i in range(7)]}


def test_save_plan_versions_monotonic(store):
    r1 = store.save_plan('u1', _plan_payload(10.0))
    r2 = store.save_plan('u1', _plan_payload(11.0))
    r3 = store.save_plan('u1', _plan_payload(12.0))
    assert (r1['version'], r2['version'], r3['version']) == (1, 2, 3)
    assert r3['status'] == 'draft' and r3['confirmed_at'] is None
    assert r3['diff'] == []
    assert r3['plan']['volume_target_km'] == 12.0
    vs = store.plan_versions('u1')
    assert [v['version'] for v in vs] == [3, 2, 1]
    assert all(v['deleted'] is False for v in vs)


def test_save_plan_diff_recorded(store):
    store.save_plan('u1', _plan_payload(10.0))
    p2 = _plan_payload(11.0)
    p2['days'][1]['type'] = 'quality'
    p2['days'][1]['km'] = 4.0
    p2['days'][1]['text'] = '质量课 4.0 公里'
    r2 = store.save_plan('u1', p2, diff=plan_diff(_plan_payload(10.0), p2))
    assert r2['version'] == 2
    assert {'field': 'volume_target_km', 'from': 10.0, 'to': 11.0} in r2['diff']
    assert {'day': 1, 'field': 'type', 'from': 'rest', 'to': 'quality'} in r2['diff']


def test_plan_owner_isolation(store):
    store.save_plan('A', _plan_payload())
    assert store.current_plan('B') is None
    assert store.plan_versions('B') == []
    blob = json.dumps(store.current_plan('B'), ensure_ascii=False) if store.current_plan('B') else ''
    assert '2026-11-23' not in blob or store.current_plan('B') is None


def test_confirm_flow(store):
    assert store.confirm_plan('u1') is None          # 无版本
    store.save_plan('u1', _plan_payload())
    c = store.confirm_plan('u1')
    assert c['status'] == 'confirmed' and c['confirmed_at'] is not None
    assert store.confirm_plan('u1') is False         # 已确认
    assert store.current_plan('u1')['status'] == 'confirmed'


def test_confirm_new_version_after_confirmed(store):
    store.save_plan('u1', _plan_payload(10.0))
    store.confirm_plan('u1')
    r2 = store.save_plan('u1', _plan_payload(11.0))
    assert r2['version'] == 2 and r2['status'] == 'draft'   # 新版本回到 draft


def test_undo_rolls_back_and_soft_deletes(store):
    store.save_plan('u1', _plan_payload(10.0))
    store.save_plan('u1', _plan_payload(11.0))
    result = store.undo_plan('u1')
    assert result is not None
    assert result['version'] == 1 and result['undone_version'] == 2
    assert result['plan']['volume_target_km'] == 10.0
    # 软删：行保留可审计
    vs = store.plan_versions('u1')
    assert [v['version'] for v in vs] == [2, 1]
    assert vs[0]['deleted'] is True and vs[1]['deleted'] is False
    with store.conn() as conn:
        n = conn.execute('SELECT COUNT(*) FROM training_plan WHERE user_id=?', ('u1',)).fetchone()[0]
        deleted = conn.execute('SELECT COUNT(*) FROM training_plan '
                               'WHERE user_id=? AND deleted_at IS NOT NULL', ('u1',)).fetchone()[0]
    assert n == 2 and deleted == 1


def test_undo_without_previous_returns_none(store):
    assert store.undo_plan('u1') is None             # 无版本
    store.save_plan('u1', _plan_payload())
    assert store.undo_plan('u1') is None             # 仅 v1，无上一版本


def test_version_not_reused_after_undo(store):
    store.save_plan('u1', _plan_payload(10.0))
    store.save_plan('u1', _plan_payload(11.0))
    store.undo_plan('u1')
    r3 = store.save_plan('u1', _plan_payload(12.0))
    assert r3['version'] == 3                        # 版本单调递增不复用
    assert store.current_plan('u1')['version'] == 3


def test_undo_owner_isolation(store):
    store.save_plan('A', _plan_payload(10.0))
    store.save_plan('A', _plan_payload(11.0))
    assert store.undo_plan('B') is None              # B 无版本，不受 A 影响
    assert store.current_plan('A')['version'] == 2   # A 未被 B 的撤销触碰


# ---------- API / 开关 / 页面 ----------

@pytest.fixture()
def env(tmp_path):
    app = Flask(__name__, static_folder='../../static', static_url_path='')
    app.config['TESTING'] = True
    uid = [None]

    @app.before_request
    def user():
        if uid[0] is not None:
            g.current_user = {'id': uid[0]}

    register_running(app, data_dir=tmp_path)
    app._test_uid = uid
    app.config['LOAD_ENABLED'] = True
    app.config['TRAINING_STATS_ENABLED'] = True
    app.config['MANUAL_ENTRY_ENABLED'] = True
    return app, RunningStore(tmp_path / 'running.db')


def _login(app, uid):
    app._test_uid[0] = uid
    return app.test_client()


def _put_body(**overrides):
    body = {'week_start': '2026-11-23', 'volume_target_km': 10.0,
            'days': _plan_payload(10.0)['days']}
    body.update(overrides)
    return body


def test_flag_default_off_plan_api_404(env):
    app, _ = env
    assert app.config['TRAINING_PLAN_ENABLED'] is False
    c = _login(app, 'u1')
    assert c.get('/api/running/plan').status_code == 404
    assert c.put('/api/running/plan', json=_put_body()).status_code == 404
    assert c.post('/api/running/plan/confirm').status_code == 404
    assert c.post('/api/running/plan/undo').status_code == 404
    assert c.get('/api/running/dashboard').get_json()['training_plan_enabled'] is False
    # 其他功能不受影响
    assert c.get('/api/running/load').status_code == 200
    assert c.get('/api/running/stats/overview').status_code == 200


def test_flag_on_toggle(env):
    app, _ = env
    app.config['TRAINING_PLAN_ENABLED'] = True
    c = _login(app, 'u1')
    assert c.get('/api/running/plan').status_code == 200
    assert c.get('/api/running/dashboard').get_json()['training_plan_enabled'] is True
    app.config['TRAINING_PLAN_ENABLED'] = False
    assert c.get('/api/running/plan').status_code == 404


def test_anonymous_plan_401(env):
    app, _ = env
    app.config['TRAINING_PLAN_ENABLED'] = True
    assert app.test_client().get('/api/running/plan').status_code == 401
    assert app.test_client().put('/api/running/plan', json=_put_body()).status_code == 401


def test_get_empty_store_no_inference(env):
    app, store = env
    app.config['TRAINING_PLAN_ENABLED'] = True
    c = _login(app, 'u1')
    r = c.get('/api/running/plan')
    assert r.status_code == 200
    body = r.get_json()
    assert body['enabled'] is True and body['saved'] is False
    assert body['version'] is None and body['versions'] == []
    assert body['plan']['has_plan'] is False and body['plan']['days'] == []
    assert body['plan']['no_data_text'] == NO_DATA
    # GET 不落库（生成不持久化；保存是显式 PUT）
    with store.conn() as conn:
        n = conn.execute('SELECT COUNT(*) FROM training_plan').fetchone()[0]
    assert n == 0


def test_get_with_data_generates_not_persisted(env):
    app, store = env
    app.config['TRAINING_PLAN_ENABLED'] = True
    store.add('u1', _act('2026-11-10T04:00:00+00:00', distance=5000, duration=1800, hr=140))
    store.add('u1', _act('2026-11-12T04:00:00+00:00', distance=5000, duration=1800, hr=140))
    c = _login(app, 'u1')
    r = c.get('/api/running/plan')
    assert r.status_code == 200
    body = r.get_json()
    assert body['saved'] is False and body['version'] is None
    assert body['plan']['has_plan'] is True
    assert body['plan']['base'] == {'week_start': '2026-11-09', 'distance_km': 10.0}
    assert len(body['plan']['days']) == 7
    with store.conn() as conn:
        n = conn.execute('SELECT COUNT(*) FROM training_plan').fetchone()[0]
    assert n == 0
    # 重复 GET 同输入同输出（确定性；generated_at 为墙钟时间戳，同 training_advice 口径）
    body2 = c.get('/api/running/plan').get_json()
    p1, p2 = dict(body['plan']), dict(body2['plan'])
    p1.pop('generated_at'); p2.pop('generated_at')
    assert p2 == p1


def test_put_saves_versions_and_diff(env):
    app, store = env
    app.config['TRAINING_PLAN_ENABLED'] = True
    c = _login(app, 'u1')
    r1 = c.put('/api/running/plan', json=_put_body())
    assert r1.status_code == 201
    b1 = r1.get_json()
    assert b1['saved'] is True and b1['version'] == 1 and b1['status'] == 'draft'
    assert b1['diff'] == []
    # 调整：改目标＋day1 类型/距离 → 新版本＋diff
    p2 = _put_body(volume_target_km=11.0)
    p2['days'][1]['type'] = 'quality'
    p2['days'][1]['km'] = 4.0
    p2['days'][1]['text'] = '质量课 4.0 公里'
    r2 = c.put('/api/running/plan', json=p2)
    assert r2.status_code == 200
    b2 = r2.get_json()
    assert b2['version'] == 2 and b2['status'] == 'draft'
    assert {'field': 'volume_target_km', 'from': 10.0, 'to': 11.0} in b2['diff']
    assert {'day': 1, 'field': 'type', 'from': 'rest', 'to': 'quality'} in b2['diff']
    assert [v['version'] for v in b2['versions']] == [2, 1]
    # GET 读取当前版本
    g2 = c.get('/api/running/plan').get_json()
    assert g2['saved'] is True and g2['version'] == 2
    assert g2['plan']['volume_target_km'] == 11.0
    assert [v['version'] for v in g2['versions']] == [2, 1]


def test_put_validation_400(env):
    app, _ = env
    app.config['TRAINING_PLAN_ENABLED'] = True
    c = _login(app, 'u1')
    assert c.put('/api/running/plan', json=None).status_code == 400
    assert c.put('/api/running/plan', json={'week_start': '2026-11-24', 'days': []}).status_code == 400
    body = _put_body()
    body['days'] = body['days'][:6]
    assert c.put('/api/running/plan', json=body).status_code == 400
    body = _put_body()
    body['days'][0]['type'] = 'sprint'
    assert c.put('/api/running/plan', json=body).status_code == 400
    body = _put_body()
    body['days'][0]['km'] = -1
    assert c.put('/api/running/plan', json=body).status_code == 400


def test_confirm_flow_api(env):
    app, _ = env
    app.config['TRAINING_PLAN_ENABLED'] = True
    c = _login(app, 'u1')
    assert c.post('/api/running/plan/confirm').status_code == 404   # 无已保存版本
    c.put('/api/running/plan', json=_put_body())
    r = c.post('/api/running/plan/confirm')
    assert r.status_code == 200
    b = r.get_json()
    assert b['status'] == 'confirmed' and b['version'] == 1
    assert b['confirmed_at'] is not None
    assert c.post('/api/running/plan/confirm').status_code == 400   # 已确认


def test_undo_flow_api(env):
    app, store = env
    app.config['TRAINING_PLAN_ENABLED'] = True
    c = _login(app, 'u1')
    assert c.post('/api/running/plan/undo').status_code == 400      # 无版本
    c.put('/api/running/plan', json=_put_body(volume_target_km=10.0))
    assert c.post('/api/running/plan/undo').status_code == 400      # 仅 v1
    c.put('/api/running/plan', json=_put_body(volume_target_km=11.0))
    r = c.post('/api/running/plan/undo')
    assert r.status_code == 200
    b = r.get_json()
    assert b['version'] == 1 and b['undone_version'] == 2
    assert b['plan']['volume_target_km'] == 10.0
    # 软删行保留
    with store.conn() as conn:
        n = conn.execute('SELECT COUNT(*) FROM training_plan WHERE user_id=?', ('u1',)).fetchone()[0]
    assert n == 2


def test_owner_forgery_ignored(env):
    app, store = env
    app.config['TRAINING_PLAN_ENABLED'] = True
    store.add('A', _act('2026-11-10T04:00:00+00:00', distance=21097, hr=165))
    store.add('A', _act('2026-11-12T04:00:00+00:00', distance=12500, hr=160))
    cb = _login(app, 'B')
    r = cb.get('/api/running/plan?owner=A&user_id=A')
    assert r.status_code == 200
    body = r.get_json()
    assert body['plan']['has_plan'] is False and body['plan']['days'] == []
    assert '21097' not in json.dumps(body, ensure_ascii=False)
    # B 的 PUT 不触碰 A 的版本链
    r2 = cb.put('/api/running/plan', json=_put_body())
    assert r2.status_code == 201 and r2.get_json()['version'] == 1
    ca = _login(app, 'A')
    assert ca.get('/api/running/plan').get_json()['saved'] is False


def test_no_store_headers(env):
    app, _ = env
    app.config['TRAINING_PLAN_ENABLED'] = True
    c = _login(app, 'u1')
    for path in ('/api/running/plan',):
        assert 'no-store' in c.get(path).headers['Cache-Control']
