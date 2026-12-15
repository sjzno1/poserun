"""P3 缺口批切片⑦ 规则模板训练建议 契约测试（TDD red）。AGPL-3.0

覆盖：确定性规则引擎（数字忠实/引用存在/不诊断/无输入不推断）、
负荷阈值沿用 load_analysis.interpret、区间高占比聚合（top-2 区间）、
周跑量环比（最近两个完整自然周）、owner 隔离、设备记录只读 403 门不变、
TRAINING_ADVICE_ENABLED 默认关、schema v8 中性（无新表）。
"""
import json
import math
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction
from pathlib import Path

import pytest
from flask import Flask, g

from running import register_running
from running.load_analysis import build_load, interpret
from running.running_store import RunningStore
from running.running_store import SCHEMA_VERSION
from running.training_advice import (
    RULE_SET_VERSION, DISCLAIMER, NO_DATA,
    ACWR_LIMIT, HIGH_INTENSITY_PCT_LIMIT, WEEKLY_INCREASE_LIMIT_PCT,
    aggregate_hr_zones, evaluate_rules, training_advice,
)

BJT = timezone(timedelta(hours=8))
NOW = datetime(2026, 11, 18, 12, 0, tzinfo=BJT)   # 周三；本周一=2026-11-16
TODAY = date(2026, 11, 18)


def _load_payload(tsb=None, ratio=None, ctl=20.0, atl=30.0, days=90,
                  start='2026-08-21', end='2026-11-18', has_data=True):
    """合成 build_load 形状载荷（纯规则测试输入；数值为已知参考）。"""
    n = days
    series = [{'date': (date.fromisoformat(start) + timedelta(days=i)).isoformat(),
               'activities': 0, 'daily_load': 0.0, 'ctl': 0.0, 'atl': 0.0, 'tsb': 0.0}
              for i in range(n)]
    if has_data:
        series[-1]['activities'] = 1
    return {'days': days, 'series': series,
            'summary': {'current_ctl': ctl, 'current_atl': atl, 'current_tsb': tsb,
                        'acute_chronic_ratio': ratio, 'interpretation': '参考'},
            'assumptions': {}, 'generated_at': '2026-11-18T04:00:00+00:00'}


def _zones_agg(has_zones=True, high_pct=40.0, high_seconds=720.0, total_seconds=1800.0,
               ids=('a1',), first='2026-11-10T04:00:00+00:00', last='2026-11-10T04:00:00+00:00'):
    return {'kind': 'hr', 'has_zones': has_zones, 'activity_ids': list(ids),
            'first_start': first, 'last_start': last,
            'high_seconds': high_seconds, 'total_seconds': total_seconds,
            'high_pct': high_pct}


def _weekly(prev_km, cur_km, prev_count=2, cur_count=2):
    """12 周趋势形状：仅最后两个完整周（[-3]/[-2]）有数据；本周 [-1] 空。"""
    weeks = [{'week_start': (date(2026, 8, 31) + timedelta(weeks=i)).isoformat(),
              'distance_km': None, 'count': 0, 'duration_s': 0} for i in range(12)]
    weeks[-3].update(distance_km=prev_km, count=prev_count, duration_s=3600)
    weeks[-2].update(distance_km=cur_km, count=cur_count, duration_s=3600)
    return weeks


def _rules(payload):
    return {a['rule_id']: a for a in payload['advice']}


# ---------- 无输入则不给推断 ----------

def test_no_input_no_advice():
    p = evaluate_rules(None, None, None)
    assert p['has_advice'] is False
    assert p['advice'] == []
    assert p['no_data_text'] == NO_DATA
    assert DISCLAIMER in p['disclaimer'] and '非医疗建议' in p['disclaimer']
    assert p['rule_set_version'] == RULE_SET_VERSION


def test_empty_load_and_empty_weekly_no_inference():
    p = evaluate_rules(_load_payload(has_data=False), _zones_agg(has_zones=False),
                       [{'week_start': '2026-11-16', 'distance_km': None, 'count': 0}])
    assert p['has_advice'] is False and p['advice'] == []
    assert p['no_data_text'] == NO_DATA


def test_load_payload_none_but_weekly_present_has_advice():
    p = evaluate_rules(None, None, _weekly(20.0, 25.0))
    assert p['has_advice'] is True
    assert 'weekly-volume-jump' in _rules(p)


# ---------- 负荷规则：阈值沿用 load interpret，不另立 ----------

def test_tsb_deep_fatigue_rule():
    p = evaluate_rules(_load_payload(tsb=-35.24, ratio=1.2), None, None)
    r = _rules(p)['tsb-deep-fatigue']
    assert r['severity'] == 'caution'
    assert '-35.2' in r['text']                       # 数字忠实：%.1f 格式化
    assert r['evidence']['values']['current_tsb'] == -35.24   # evidence 存原始输入
    assert r['evidence']['source'] == 'load_analysis.build_load'
    assert r['evidence']['window']['start'] == '2026-08-21'
    assert r['evidence']['window']['end'] == '2026-11-18'
    assert r['rule_set_version'] == RULE_SET_VERSION
    assert 'tsb-high-fatigue' not in _rules(p)        # 互斥


def test_tsb_high_fatigue_rule():
    p = evaluate_rules(_load_payload(tsb=-15.0), None, None)
    r = _rules(p)['tsb-high-fatigue']
    assert r['severity'] == 'caution' and '-15.0' in r['text']
    assert 'tsb-deep-fatigue' not in _rules(p)


def test_tsb_boundaries_follow_load_interpret():
    # -30 属「疲劳偏高」档（interpret: tsb<-30 才是较深）；-10 与 5 属平衡档
    assert '较深' in interpret(-30.1, None) and '较深' not in interpret(-30.0, None)
    assert '偏高' in interpret(-30.0, None) and '偏高' not in interpret(-10.0, None)
    assert '平衡' in interpret(-10.0, None) and '平衡' in interpret(5.0, None)
    assert '平衡' not in interpret(5.1, None)
    p30 = _rules(evaluate_rules(_load_payload(tsb=-30.0), None, None))
    assert 'tsb-high-fatigue' in p30 and 'tsb-deep-fatigue' not in p30
    p10 = _rules(evaluate_rules(_load_payload(tsb=-10.0), None, None))
    assert 'load-balanced' in p10 and p10['load-balanced']['severity'] == 'info'
    p5 = _rules(evaluate_rules(_load_payload(tsb=5.0), None, None))
    assert 'load-balanced' in p5
    p6 = _rules(evaluate_rules(_load_payload(tsb=5.1), None, None))
    assert not {'tsb-deep-fatigue', 'tsb-high-fatigue', 'load-balanced'} & set(p6)


def test_acwr_spike_rule_threshold_follows_interpret():
    assert '偏高' in interpret(0.0, 1.51) and '偏高' not in interpret(0.0, 1.5)
    p = evaluate_rules(_load_payload(tsb=0.0, ratio=1.62), None, None)
    r = _rules(p)['acwr-spike']
    assert r['severity'] == 'caution' and '1.62' in r['text']
    assert r['evidence']['values']['acute_chronic_ratio'] == 1.62
    assert 'acwr-spike' not in _rules(evaluate_rules(_load_payload(tsb=0.0, ratio=1.5), None, None))
    assert 'acwr-spike' not in _rules(evaluate_rules(_load_payload(tsb=0.0, ratio=None), None, None))


def test_balanced_info_rule():
    p = evaluate_rules(_load_payload(tsb=0.0, ratio=1.0), None, None)
    r = _rules(p)['load-balanced']
    assert r['severity'] == 'info' and '0.0' in r['text']
    assert r['evidence']['values']['current_tsb'] == 0.0


# ---------- 强度分布规则 ----------

def test_high_intensity_share_rule():
    p = evaluate_rules(None, _zones_agg(high_pct=40.0), None)
    r = _rules(p)['high-intensity-share']
    assert r['severity'] == 'caution'
    assert '40.0%' in r['text']
    ev = r['evidence']
    assert ev['source'] == 'zone_analysis.zone_trend'
    assert ev['values']['high_pct'] == 40.0
    assert ev['values']['high_seconds'] == 720.0
    assert ev['values']['total_seconds'] == 1800.0
    assert ev['values']['limit_pct'] == HIGH_INTENSITY_PCT_LIMIT
    assert ev['window']['activity_ids'] == ['a1']      # 引用存在：真实活动 id


def test_high_intensity_boundary_and_no_zones_skip():
    assert 'high-intensity-share' not in _rules(
        evaluate_rules(None, _zones_agg(high_pct=HIGH_INTENSITY_PCT_LIMIT), None))
    assert 'high-intensity-share' not in _rules(
        evaluate_rules(None, _zones_agg(has_zones=False, high_pct=99.0), None))
    assert 'high-intensity-share' not in _rules(evaluate_rules(None, None, None))


# ---------- 周跑量循序渐进规则 ----------

def test_weekly_volume_jump_rule():
    p = evaluate_rules(None, None, _weekly(20.0, 25.0))
    r = _rules(p)['weekly-volume-jump']
    assert r['severity'] == 'caution'
    assert '25.0%' in r['text'] and '20.00' in r['text'] and '25.00' in r['text']
    ev = r['evidence']
    assert ev['source'] == 'training_stats.training_stats'
    assert ev['values']['prev_distance_km'] == 20.0
    assert ev['values']['cur_distance_km'] == 25.0
    assert ev['values']['increase_pct'] == 25.0
    assert ev['values']['limit_pct'] == WEEKLY_INCREASE_LIMIT_PCT
    weeks = _weekly(20.0, 25.0)
    assert ev['window']['weeks'] == [weeks[-3]['week_start'], weeks[-2]['week_start']]


def test_weekly_boundary_and_degradation():
    # 恰好 +10% 不触发（>10 才触发）；+5% 不触发
    assert 'weekly-volume-jump' not in _rules(evaluate_rules(None, None, _weekly(20.0, 22.0)))
    assert 'weekly-volume-jump' not in _rules(evaluate_rules(None, None, _weekly(20.0, 21.0)))
    # 缺距离（None）/缺活动（count=0）/上周为 0 → 跳过，不插算不除零
    assert 'weekly-volume-jump' not in _rules(evaluate_rules(None, None, _weekly(None, 25.0)))
    assert 'weekly-volume-jump' not in _rules(evaluate_rules(None, None, _weekly(20.0, None)))
    assert 'weekly-volume-jump' not in _rules(evaluate_rules(None, None, _weekly(20.0, 25.0, prev_count=0)))
    assert 'weekly-volume-jump' not in _rules(evaluate_rules(None, None, _weekly(0.0, 25.0)))
    assert 'weekly-volume-jump' not in _rules(evaluate_rules(None, None, None))
    assert 'weekly-volume-jump' not in _rules(evaluate_rules(None, None, []))


def test_weekly_uses_completed_weeks_not_partial_current():
    # 本周（[-1]）进行中：即使本周距离暴涨也不参与环比（用 [-2] vs [-3]）
    weeks = _weekly(20.0, 20.0)
    weeks[-1].update(distance_km=200.0, count=5)
    assert 'weekly-volume-jump' not in _rules(evaluate_rules(None, None, weeks))


# ---------- 数字忠实 / 引用存在 / 不诊断 / 确定性 ----------

def test_numeric_fidelity_independent_reference():
    # 独立参考：text 中数值 == 输入经固定舍入；evidence == 原始输入
    tsb, ratio = -35.24, 1.62
    p = evaluate_rules(_load_payload(tsb=tsb, ratio=ratio, ctl=21.37, atl=56.61),
                       _zones_agg(high_pct=100.0 * 720 / 1800, high_seconds=720.0,
                                  total_seconds=1800.0, ids=('a1', 'a2')),
                       _weekly(20.0, 25.0))
    rs = _rules(p)
    assert f'{tsb:.1f}' in rs['tsb-deep-fatigue']['text']
    assert f'{ratio:.2f}' in rs['acwr-spike']['text']
    assert f'{100.0 * 720 / 1800:.1f}%' in rs['high-intensity-share']['text']
    assert f'{(25.0 - 20.0) / 20.0 * 100:.1f}%' in rs['weekly-volume-jump']['text']
    assert rs['tsb-deep-fatigue']['evidence']['values']['current_ctl'] == 21.37
    assert rs['tsb-deep-fatigue']['evidence']['values']['current_atl'] == 56.61
    assert rs['high-intensity-share']['evidence']['window']['activity_ids'] == ['a1', 'a2']


def test_no_diagnosis_words_and_disclaimer():
    p = evaluate_rules(_load_payload(tsb=-40.0, ratio=2.0), _zones_agg(high_pct=80.0),
                       _weekly(10.0, 30.0))
    assert p['advice'], '应触发多条规则'
    banned = ('诊断', '伤病', '损伤', '治疗', '疗效', '处方', '疾病', '痊愈', '医嘱')
    for a in p['advice']:
        for w in banned:
            assert w not in a['text'], f"{a['rule_id']} 含诊断类词 {w}"
        assert a['severity'] in ('info', 'caution')
        assert set(a) == {'rule_id', 'severity', 'text', 'evidence', 'rule_set_version'}
        assert set(a['evidence']) == {'source', 'window', 'values'}
    assert '非医疗建议' in p['disclaimer']


def test_determinism_same_input_same_output():
    args = (_load_payload(tsb=-35.24, ratio=1.62), _zones_agg(high_pct=40.0), _weekly(20.0, 25.0))
    outs = [json.dumps(evaluate_rules(*args), ensure_ascii=False, sort_keys=True) for _ in range(3)]
    assert outs[0] == outs[1] == outs[2]
    # 规则顺序固定（可审计）
    p = evaluate_rules(*args)
    ids = [a['rule_id'] for a in p['advice']]
    assert ids == sorted(ids, key=['tsb-deep-fatigue', 'tsb-high-fatigue', 'acwr-spike',
                                   'high-intensity-share', 'weekly-volume-jump',
                                   'load-balanced'].index)


# ---------- aggregate_hr_zones：top-2 区间聚合（纯函数） ----------

def _point(aid, start, zones, total_s, has_zones=True):
    return {'activity_id': aid, 'start_time': start, 'has_zones': has_zones,
            'zones': zones, 'unknown_s': 0.0, 'total_s': total_s}


def test_aggregate_hr_zones_hand_reference():
    # 活动1：4 边界→3 区间，top-2=Z2/Z3；Z2 600s + Z3 600s 高，Z1 600s 低
    z3 = [{'zone': 1, 'seconds': 600.0, 'pct': 33.3},
          {'zone': 2, 'seconds': 600.0, 'pct': 33.3},
          {'zone': 3, 'seconds': 600.0, 'pct': 33.3}]
    # 活动2：2 边界→1 区间，top-2 退化为全部=Z1；1200s 全高
    z1 = [{'zone': 1, 'seconds': 1200.0, 'pct': 100.0}]
    trend = {'kind': 'hr', 'segments': [
        {'threshold_version': 1, 'points': [
            _point('a1', '2026-11-10T04:00:00+00:00', z3, 1800.0),
            _point('a2', '2026-11-12T04:00:00+00:00', z1, 1200.0)]},
        {'threshold_version': 2, 'points': [
            _point('a3', '2026-11-14T04:00:00+00:00', z3, 1800.0)]}]}
    agg = aggregate_hr_zones(trend)
    assert agg['has_zones'] is True
    assert agg['high_seconds'] == 1200.0 + 1200.0 + 1200.0     # 独立手算
    assert agg['total_seconds'] == 1800.0 + 1200.0 + 1800.0
    assert agg['high_pct'] == pytest.approx(3600.0 / 4800.0 * 100)
    assert agg['activity_ids'] == ['a1', 'a2', 'a3']
    assert agg['first_start'] == '2026-11-10T04:00:00+00:00'
    assert agg['last_start'] == '2026-11-14T04:00:00+00:00'


def test_aggregate_hr_zones_excludes_no_zone_points():
    trend = {'kind': 'hr', 'segments': [{'threshold_version': None, 'points': [
        _point('a1', '2026-11-10T04:00:00+00:00', [], 0.0, has_zones=False)]}]}
    agg = aggregate_hr_zones(trend)
    assert agg['has_zones'] is False and agg['high_pct'] is None
    assert agg['activity_ids'] == []
    assert aggregate_hr_zones({'kind': 'hr', 'segments': []})['has_zones'] is False


# ---------- 收集器：复用真实分析函数（owner-scoped） ----------

@pytest.fixture()
def store(tmp_path):
    return RunningStore(tmp_path / 'running.db')


def _act(uid_source='fit', start='2026-11-10T04:00:00+00:00', distance=10000,
         duration=1800, hr=None):
    row = {'source': uid_source, 'sport': 'running', 'start_time': start,
           'distance_m': distance, 'duration_s': duration}
    if hr is not None:
        row['avg_hr'] = hr
    return row


def test_collector_empty_store_no_advice(store):
    p = training_advice(store, 'u1', today=TODAY, now=NOW)
    assert p['has_advice'] is False and p['advice'] == []
    assert p['no_data_text'] == NO_DATA


def test_collector_deep_fatigue_independent_ewma_reference(store):
    # 5 次 90min hr160（11-09/12/15/17/18）→ 独立 Fraction 参考 TSB < -30
    days = ['2026-11-09', '2026-11-12', '2026-11-15', '2026-11-17', '2026-11-18']
    for d in days:
        store.add('u1', _act(start=f'{d}T04:00:00+00:00', duration=5400, hr=160))
    p = training_advice(store, 'u1', days=90, today=TODAY, now=NOW)
    # 独立参考：与 test_load 同口径的 Fraction EWMA（rest=200/max=200 固定）
    trimp = 90 * Fraction(100, 130) * 0.64 * math.exp(1.92 * 100 / 130)
    daily = {}
    for d in days:
        daily[d] = daily.get(d, 0.0) + trimp
    ctl = atl = Fraction(0)
    prev = None
    start = TODAY - timedelta(days=89)
    for i in range(90):
        d = (start + timedelta(days=i)).isoformat()
        load = Fraction(daily.get(d, 0.0))
        ctl += (load - ctl) * Fraction(1, 42)
        atl += (load - atl) * Fraction(1, 7)
        if d == TODAY.isoformat():
            break
        prev = (ctl, atl)
    ref_tsb = float(prev[0] - prev[1])
    assert ref_tsb < -30, '前置：参考 TSB 应落入深度疲劳档'
    r = _rules(p)['tsb-deep-fatigue']
    assert r['evidence']['values']['current_tsb'] == pytest.approx(ref_tsb, abs=1e-6)
    assert f'{ref_tsb:.1f}' in r['text']
    assert p['has_advice'] is True


def test_collector_zone_rule_real_metrics(store):
    # hr 阈值 [120,140,160,180]→3 区间；31 点×60s 全 hr170 → Z3（top-2）100%
    store.save_zone_thresholds('u1', 'hr', [120, 140, 160, 180], effective_from='2026-01-01')
    row, _ = store.add('u1', _act(start='2026-11-10T04:00:00+00:00', duration=1800, hr=170))
    aid = row['id']
    samples = [{'t_s': float(i * 60), 'hr': 170.0} for i in range(31)]
    store.save_metrics('u1', aid, samples)
    p = training_advice(store, 'u1', today=TODAY, now=NOW)
    r = _rules(p)['high-intensity-share']
    assert r['evidence']['values']['high_seconds'] == 1800.0
    assert r['evidence']['values']['total_seconds'] == 1800.0
    assert r['evidence']['values']['high_pct'] == 100.0
    assert r['evidence']['window']['activity_ids'] == [aid]
    assert '100.0%' in r['text']


def test_collector_weekly_rule_real_activities(store):
    # 上上周（11-02 周）2×10km=20；上周（11-09 周）2×12.5km=25 → +25%
    for d in ('2026-11-03', '2026-11-05'):
        store.add('u1', _act(start=f'{d}T04:00:00+00:00', distance=10000))
    for d in ('2026-11-10', '2026-11-12'):
        store.add('u1', _act(start=f'{d}T04:00:00+00:00', distance=12500))
    p = training_advice(store, 'u1', today=TODAY, now=NOW)
    r = _rules(p)['weekly-volume-jump']
    assert r['evidence']['values']['prev_distance_km'] == 20.0
    assert r['evidence']['values']['cur_distance_km'] == 25.0
    assert r['evidence']['values']['increase_pct'] == 25.0
    assert r['evidence']['window']['weeks'] == ['2026-11-02', '2026-11-09']
    assert '25.0%' in r['text']


def test_collector_owner_isolation(store):
    row, _ = store.add('A', _act(start='2026-11-10T04:00:00+00:00', distance=21097, hr=165))
    aid = row['id']
    pa = training_advice(store, 'A', today=TODAY, now=NOW)
    pb = training_advice(store, 'B', today=TODAY, now=NOW)
    assert pa['has_advice'] is True
    assert pb['has_advice'] is False and pb['advice'] == []
    blob = json.dumps(pb, ensure_ascii=False)
    assert '21097' not in blob

    def _ints(o):
        if isinstance(o, dict):
            for v in o.values():
                yield from _ints(v)
        elif isinstance(o, list):
            for v in o:
                yield from _ints(v)
        elif isinstance(o, int) and not isinstance(o, bool):
            yield o

    assert aid not in list(_ints(pb))  # B 的载荷不得引用 A 的活动 id


def test_collector_determinism(store):
    store.add('u1', _act(start='2026-11-10T04:00:00+00:00', distance=12500, hr=150))
    p1 = training_advice(store, 'u1', today=TODAY, now=NOW)
    p2 = training_advice(store, 'u1', today=TODAY, now=NOW)
    assert p1['advice'] == p2['advice']
    assert p1['has_advice'] == p2['has_advice']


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
    # 其他功能开关打开，验证建议开关不影响它们
    app.config['LOAD_ENABLED'] = True
    app.config['TRAINING_STATS_ENABLED'] = True
    return app, RunningStore(tmp_path / 'running.db')


def _login(app, uid):
    app._test_uid[0] = uid
    return app.test_client()


def test_flag_default_off_api_page_404(env):
    app, _ = env
    assert app.config['TRAINING_ADVICE_ENABLED'] is False
    c = _login(app, 'u1')
    assert c.get('/api/running/training-advice').status_code == 404
    assert c.get('/training-advice').status_code == 404
    dash = c.get('/api/running/dashboard').get_json()
    assert dash['training_advice_enabled'] is False
    # 其他功能不受影响
    assert c.get('/api/running/load').status_code == 200
    assert c.get('/api/running/stats/overview').status_code == 200


def test_flag_on_api_page_and_toggle(env):
    app, _ = env
    app.config['TRAINING_ADVICE_ENABLED'] = True
    c = _login(app, 'u1')
    r = c.get('/api/running/training-advice')
    assert r.status_code == 200
    assert r.get_json()['has_advice'] is False      # 空库：无输入不推断
    assert c.get('/training-advice').status_code == 200
    assert c.get('/api/running/dashboard').get_json()['training_advice_enabled'] is True
    app.config['TRAINING_ADVICE_ENABLED'] = False
    assert c.get('/api/running/training-advice').status_code == 404
    assert c.get('/training-advice').status_code == 404


def test_anonymous_401(env):
    app, _ = env
    app.config['TRAINING_ADVICE_ENABLED'] = True
    assert app.test_client().get('/api/running/training-advice').status_code == 401


def test_days_validation_and_method(env):
    app, _ = env
    app.config['TRAINING_ADVICE_ENABLED'] = True
    c = _login(app, 'u1')
    for bad in ('6', '366', 'abc', ''):
        assert c.get(f'/api/running/training-advice?days={bad}').status_code == 400
    assert c.get('/api/running/training-advice?days=30').status_code == 200
    assert c.post('/api/running/training-advice').status_code == 405


def test_owner_query_forgery_ignored(env):
    app, store = env
    app.config['TRAINING_ADVICE_ENABLED'] = True
    store.add('A', _act(start='2026-11-10T04:00:00+00:00', distance=21097, hr=165))
    cb = _login(app, 'B')
    r = cb.get('/api/running/training-advice?owner=A&user_id=A')
    assert r.status_code == 200
    body = r.get_json()
    assert body['has_advice'] is False and body['advice'] == []
    assert '21097' not in json.dumps(body, ensure_ascii=False)
    ca = _login(app, 'A')
    ra = ca.get('/api/running/training-advice?owner=B&user_id=B')
    assert ra.status_code == 200 and ra.get_json()['has_advice'] is True


def test_no_store_headers(env):
    app, _ = env
    app.config['TRAINING_ADVICE_ENABLED'] = True
    c = _login(app, 'u1')
    assert 'no-store' in c.get('/api/running/training-advice').headers['Cache-Control']
    assert 'no-store' in c.get('/training-advice').headers['Cache-Control']


def test_device_source_counted_readonly_and_patch_403(env):
    app, store = env
    app.config['TRAINING_ADVICE_ENABLED'] = True
    app.config['MANUAL_ENTRY_ENABLED'] = True
    row, _ = store.add('u1', _act(uid_source='fit', start='2026-11-10T04:00:00+00:00',
                                  distance=15000, hr=160))
    aid = row['id']
    c = _login(app, 'u1')
    body = c.get('/api/running/training-advice').get_json()
    assert body['has_advice'] is True               # 设备记录计入（只读分析）
    # 设备源写保护门不变：PATCH 403
    r = c.patch(f'/api/running/activities/{aid}', json={'distance_km': 1.0, 'revision': 1})
    assert r.status_code == 403


def test_schema_neutral_v8_no_new_tables(env):
    app, store = env
    app.config['TRAINING_ADVICE_ENABLED'] = True
    c = _login(app, 'u1')
    assert c.get('/api/running/training-advice').status_code == 200
    with store.conn() as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
    assert 'training_advice' not in tables and 'advice' not in tables
    # training_plan 属切片⑨（计划草案）新增表，非建议切片引入；health_shards 属三连切片C 新增表
    # advice_ack 属 r42c 建议采纳切片新增表（schema v19 additive，同 video_asset/nutrition_pref/
    # health_shards 先例：additive 表片同步本硬编码集合，其余断言语义不动）
    expected = {'activities', 'garmin_connection', 'sync_state', 'activity_revisions',
                'gear', 'gear_activity', 'gear_default', 'journal', 'journal_revisions',
                'laps', 'activity_tracks', 'saved_routes', 'activity_metrics',
                'zone_thresholds', 'training_plan', 'garmin_import_jobs', 'video_asset',
                'nutrition_pref', 'health_shards', 'advice_ack',
                'garmin_sync_runs'}   # garmin_sync_runs：r64 台账片 schema v20 additive
    assert tables == expected, f'表集合变化: {tables ^ expected}'


def test_page_content_offline_and_panel_markers(env):
    app, _ = env
    app.config['TRAINING_ADVICE_ENABLED'] = True
    html = _login(app, 'u1').get('/training-advice').get_data(as_text=True)
    assert 'adviceList' in html and 'adviceDisclaimer' in html
    assert 'adviceEmpty' in html and 'adviceStatus' in html
    assert 'http://' not in html and 'https://' not in html   # 离线：无外部资源
    assert 'innerHTML' not in html                            # 不插服务器 HTML
    assert 'aria-live' in html and 'aria-label' in html
    assert 'training-advice' in html
