"""2.18.0 训练建议『为什么这么练』解释层 契约测试（TDD）。AGPL-3.0

覆盖：
- 逐规则 why：trigger 原样引用 evidence（不换算）、reading 模板句（禁诊断词）、refs 引用 source；
- recovery_context：有/无/部分数据、近 7 天窗口、body_battery 取最近一天 end（非均值）、
  无数据字段 null 不推断（不补零/不插值）、全空 has_recovery=False；
- 确定性双跑一致；输入不被修改；
- API additive 扩展：flag 开＋零数据场景＝原样＋空 recovery_context（不出现编造数值）＋
  explanation_version；flag 关 404 不变；owner 隔离（B 不见 A 的健康分片）。
"""
import copy
import json
from datetime import date, datetime, timedelta, timezone

import pytest
from flask import Flask, g

from running import register_running
from running.advice_explain import (
    EXPLANATION_VERSION, RECOVERY_WINDOW_DAYS,
    READINGS, explain_advice, recovery_context_from_shards,
)
from running.running_store import RunningStore
from running.training_advice import (
    NO_DATA, evaluate_rules, training_advice,
)

BJT = timezone(timedelta(hours=8))
NOW = datetime(2026, 11, 18, 12, 0, tzinfo=BJT)
TODAY = date(2026, 11, 18)
BANNED = ('诊断', '伤病', '损伤', '治疗', '疗效', '处方', '疾病', '痊愈', '医嘱')


def _load_payload(tsb=None, ratio=None, ctl=20.0, atl=30.0, days=90):
    n = days
    series = [{'date': (date(2026, 8, 21) + timedelta(days=i)).isoformat(),
               'activities': 0, 'daily_load': 0.0, 'ctl': 0.0, 'atl': 0.0, 'tsb': 0.0}
              for i in range(n)]
    if tsb is not None or ratio is not None:
        series[-1]['activities'] = 1
    return {'days': days, 'series': series,
            'summary': {'current_ctl': ctl, 'current_atl': atl, 'current_tsb': tsb,
                        'acute_chronic_ratio': ratio, 'interpretation': '参考'},
            'assumptions': {}, 'generated_at': '2026-11-18T04:00:00+00:00'}


def _shard(d, metric, value):
    return {'garmin_date': d, 'metric': metric, 'value': value,
            'imported_at': '2026-11-18T00:00:00+00:00'}


# ---------- 逐规则 why：trigger 原样引用＋reading 模板句＋refs ----------

def test_every_rule_gets_why_trigger_verbatim():
    # 全规则触发输入
    p = evaluate_rules(
        _load_payload(tsb=-35.24, ratio=1.62, ctl=21.37, atl=56.61),
        {'kind': 'hr', 'has_zones': True, 'activity_ids': ['a1', 'a2'],
         'first_start': '2026-11-10T04:00:00+00:00', 'last_start': '2026-11-12T04:00:00+00:00',
         'high_seconds': 720.0, 'total_seconds': 1800.0, 'high_pct': 40.0},
        [{'week_start': (date(2026, 8, 31) + timedelta(weeks=i)).isoformat(),
          'distance_km': None, 'count': 0, 'duration_s': 0} for i in range(10)]
        + [{'week_start': '2026-11-02', 'distance_km': 20.0, 'count': 2, 'duration_s': 3600},
           {'week_start': '2026-11-09', 'distance_km': 25.0, 'count': 2, 'duration_s': 3600},
           {'week_start': '2026-11-16', 'distance_km': None, 'count': 0, 'duration_s': 0}])
    out = explain_advice(p)
    assert len(p['advice']) >= 3, '前置：应触发多条规则'
    for a in out['advice']:
        why = a['why']
        # trigger 原样引用 evidence（深相等，不换算不改写）
        assert why['trigger'] == {
            'source': a['evidence']['source'],
            'window': a['evidence']['window'],
            'values': a['evidence']['values'],
        }, a['rule_id']
        assert why['refs'] == [a['evidence']['source']], a['rule_id']
        assert why['reading'], a['rule_id']
        for w in BANNED:
            assert w not in why['reading'], f"{a['rule_id']} reading 含诊断类词 {w}"
    # 逐规则 reading 与模板一致（版本化于 READINGS）
    for a in out['advice']:
        assert a['why']['reading'] == READINGS[a['rule_id']], a['rule_id']
    ids = {a['rule_id'] for a in out['advice']}
    assert {'tsb-deep-fatigue', 'acwr-spike', 'high-intensity-share', 'weekly-volume-jump'} <= ids


def test_reading_templates_no_banned_words_all_rules():
    for rule_id, text in READINGS.items():
        for w in BANNED:
            assert w not in text, f'{rule_id} 含诊断类词 {w}'
        assert text.strip()


def test_unknown_rule_fallback_reading_deterministic():
    a = {'rule_id': 'mystery-rule', 'severity': 'info', 'text': 't',
         'evidence': {'source': 's', 'window': {'x': 1}, 'values': {'y': 2}},
         'rule_set_version': 'v9'}
    out = explain_advice({'advice': [a], 'has_advice': True})
    why = out['advice'][0]['why']
    assert 'mystery-rule' in why['reading'] and 'v9' in why['reading']
    assert why['trigger'] == a['evidence']
    assert why['refs'] == ['s']
    # 确定性
    assert explain_advice({'advice': [a], 'has_advice': True}) == out


def test_explain_advice_no_advice_keeps_placeholder():
    p = evaluate_rules(None, None, None)
    out = explain_advice(p)
    assert out['has_advice'] is False and out['advice'] == []
    assert out['no_data_text'] == NO_DATA          # 占位不变
    assert out['explanation_version'] == EXPLANATION_VERSION
    assert out['recovery_context'] is None         # 未传 recovery → None（路由总是传）


def test_explain_advice_does_not_mutate_input():
    p = evaluate_rules(_load_payload(tsb=-35.0), None, None)
    snap = copy.deepcopy(p)
    explain_advice(p, recovery={'has_recovery': False})
    assert p == snap, '输入不得被修改'


# ---------- recovery_context：有/无/部分数据、窗口、不推断 ----------

def test_recovery_full_data_independent_reference():
    # 独立手算：sleep 300/330/360 → 均值 330.0；stress 30/40/50 → 40.0；
    # hrv 30.4/31.0/32.6 → 31.333→31.3；body_battery 最近一天（11-18）end=55
    shards = (
        [_shard('2026-11-16', 'sleep', {'total_minutes': 300.0}),
         _shard('2026-11-17', 'sleep', {'total_minutes': 330.0}),
         _shard('2026-11-18', 'sleep', {'total_minutes': 360.0}),
         _shard('2026-11-16', 'stress', {'avg': 30}),
         _shard('2026-11-17', 'stress', {'avg': 40}),
         _shard('2026-11-18', 'stress', {'avg': 50}),
         _shard('2026-11-16', 'hrv', {'avg_ms': 30.4}),
         _shard('2026-11-17', 'hrv', {'avg_ms': 31.0}),
         _shard('2026-11-18', 'hrv', {'avg_ms': 32.6}),
         _shard('2026-11-17', 'body_battery', {'end': 42}),
         _shard('2026-11-18', 'body_battery', {'end': 55})])
    rc = recovery_context_from_shards(shards, end_date='2026-11-18')
    assert rc['has_recovery'] is True
    assert rc['sleep_avg_minutes'] == 330.0
    assert rc['stress_avg'] == 40.0
    assert rc['hrv_avg_ms'] == 31.3
    assert rc['body_battery_last_end'] == 55      # 最近一天 end，非均值
    assert rc['window'] == {'start': '2026-11-12', 'end': '2026-11-18', 'days': 7}


def test_recovery_window_excludes_outside_7_days():
    shards = [
        _shard('2026-11-11', 'sleep', {'total_minutes': 1.0}),   # 窗口外（11-12 起）
        _shard('2026-11-12', 'sleep', {'total_minutes': 300.0}),  # 窗口边界（含）
        _shard('2026-11-19', 'sleep', {'total_minutes': 999.0}),  # 未来（不含）
    ]
    rc = recovery_context_from_shards(shards, end_date='2026-11-18')
    assert rc['sleep_avg_minutes'] == 300.0
    assert rc['has_recovery'] is True


def test_recovery_partial_data_missing_metrics_null_not_inferred():
    shards = [_shard('2026-11-18', 'sleep', {'total_minutes': 400.0}),
              _shard('2026-11-18', 'hrv', {'avg_ms': 45.2})]
    rc = recovery_context_from_shards(shards, end_date='2026-11-18')
    assert rc['has_recovery'] is True
    assert rc['sleep_avg_minutes'] == 400.0
    assert rc['hrv_avg_ms'] == 45.2
    assert rc['stress_avg'] is None               # 无数据 → null，不补零不插值
    assert rc['body_battery_last_end'] is None


def test_recovery_no_data_all_null_has_recovery_false():
    rc = recovery_context_from_shards([], end_date='2026-11-18')
    assert rc['has_recovery'] is False
    assert rc['sleep_avg_minutes'] is None
    assert rc['stress_avg'] is None
    assert rc['hrv_avg_ms'] is None
    assert rc['body_battery_last_end'] is None
    assert rc['window']['days'] == RECOVERY_WINDOW_DAYS


def test_recovery_ignores_malformed_and_unknown_metrics():
    shards = [
        _shard('2026-11-18', 'bogus', {'x': 1}),
        {'garmin_date': 'not-a-date', 'metric': 'sleep', 'value': {'total_minutes': 9.0}},
        _shard('2026-11-18', 'sleep', {}),                      # 空 value
        _shard('2026-11-18', 'sleep', {'total_minutes': 'bad'}),  # 类型不符
        _shard('2026-11-18', 'stress', {'avg': True}),           # bool 排除
    ]
    rc = recovery_context_from_shards(shards, end_date='2026-11-18')
    assert rc['has_recovery'] is False
    assert rc['sleep_avg_minutes'] is None and rc['stress_avg'] is None


def test_recovery_body_battery_takes_latest_date_not_first():
    shards = [_shard('2026-11-12', 'body_battery', {'end': 10}),
              _shard('2026-11-15', 'body_battery', {'end': 20}),
              _shard('2026-11-13', 'body_battery', {'end': 30})]
    rc = recovery_context_from_shards(shards, end_date='2026-11-18')
    assert rc['body_battery_last_end'] == 20


def test_recovery_determinism_double_run():
    shards = [_shard('2026-11-16', 'sleep', {'total_minutes': 300.0}),
              _shard('2026-11-17', 'body_battery', {'end': 42})]
    outs = [json.dumps(recovery_context_from_shards(shards, end_date='2026-11-18'),
                       ensure_ascii=False, sort_keys=True) for _ in range(3)]
    assert outs[0] == outs[1] == outs[2]


# ---------- 收集器＋API：additive 扩展、零数据不编造、旗标/隔离 ----------

def _act(start='2026-11-10T04:00:00+00:00', distance=10000, duration=1800, hr=None):
    row = {'source': 'fit', 'sport': 'running', 'start_time': start,
           'distance_m': distance, 'duration_s': duration}
    if hr is not None:
        row['avg_hr'] = hr
    return row


@pytest.fixture()
def store(tmp_path):
    return RunningStore(tmp_path / 'running.db')


def test_collector_advice_carries_why(store):
    for d in ('2026-11-09', '2026-11-12', '2026-11-15', '2026-11-17', '2026-11-18'):
        store.add('u1', _act(start=f'{d}T04:00:00+00:00', duration=5400, hr=160))
    p = training_advice(store, 'u1', today=TODAY, now=NOW)
    out = explain_advice(p, recovery=recovery_context_from_shards([], end_date=TODAY.isoformat()))
    assert out['has_advice'] is True
    for a in out['advice']:
        assert a['why']['trigger'] == a['evidence']
        assert a['why']['reading'] and a['why']['refs'] == [a['evidence']['source']]
    assert out['explanation_version'] == EXPLANATION_VERSION
    # 确定性双跑（generated_at 为墙钟时间戳，属既有收集器行为，不参与确定性契约）
    p2 = training_advice(store, 'u1', today=TODAY, now=NOW)
    o1, o2 = explain_advice(p, recovery=None), explain_advice(p2, recovery=None)
    o1.pop('generated_at'); o2.pop('generated_at')
    assert o1 == o2


def test_collector_recovery_from_store_shards(store):
    for d in ('2026-11-16', '2026-11-17', '2026-11-18'):
        store.save_health_shard('u1', d, 'sleep', {'total_minutes': 300.0 + 30 * (int(d[-2:]) - 16)})
    store.save_health_shard('u1', '2026-11-18', 'body_battery', {'end': 55})
    shards = store.health_shards('u1', start_date='2026-11-12', end_date='2026-11-18')
    rc = recovery_context_from_shards(shards, end_date='2026-11-18')
    assert rc['has_recovery'] is True
    assert rc['sleep_avg_minutes'] == 330.0       # 300/330/360 独立手算
    assert rc['body_battery_last_end'] == 55
    assert rc['stress_avg'] is None and rc['hrv_avg_ms'] is None
    # owner 隔离：B 无分片
    rc_b = recovery_context_from_shards(store.health_shards('B', start_date='2026-11-12',
                                                            end_date='2026-11-18'),
                                        end_date='2026-11-18')
    assert rc_b['has_recovery'] is False
    assert rc_b['sleep_avg_minutes'] is None and rc_b['body_battery_last_end'] is None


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
    return app, RunningStore(tmp_path / 'running.db')


def _login(app, uid):
    app._test_uid[0] = uid
    return app.test_client()


def test_api_zero_data_no_fabricated_numbers(env):
    """生产零数据场景（无活动、无 health_shards）：原样＋空 recovery_context，不出现编造数值。"""
    app, _ = env
    app.config['TRAINING_ADVICE_ENABLED'] = True
    c = _login(app, 'u1')
    r = c.get('/api/running/training-advice')
    assert r.status_code == 200
    body = r.get_json()
    # 原样字段保持
    assert body['has_advice'] is False and body['advice'] == []
    assert body['no_data_text'] == NO_DATA
    assert body['disclaimer']
    # additive 字段
    assert body['explanation_version'] == EXPLANATION_VERSION
    rc = body['recovery_context']
    assert rc['has_recovery'] is False
    for k in ('sleep_avg_minutes', 'stress_avg', 'hrv_avg_ms', 'body_battery_last_end'):
        assert rc[k] is None, k
    # 不出现编造数值：recovery 载荷中除 null 外无任何数值
    def _nums(o):
        if isinstance(o, dict):
            for v in o.values():
                yield from _nums(v)
        elif isinstance(o, list):
            for v in o:
                yield from _nums(v)
        elif isinstance(o, (int, float)) and not isinstance(o, bool):
            yield o
    rc_nums = list(_nums(rc))
    assert all(n == rc['window']['days'] for n in rc_nums), rc_nums  # 仅 window.days=7
    assert '21097' not in json.dumps(body, ensure_ascii=False)


def test_api_with_data_why_and_recovery(env):
    app, store = env
    app.config['TRAINING_ADVICE_ENABLED'] = True
    # 路由的恢复窗口＝真实今天（BJT）近 7 天；种子日期相对真实今天锚定。
    end = datetime.now(BJT).date()
    iso = lambda k: (end - timedelta(days=k)).isoformat()
    for k in (18, 17, 15, 12, 9):
        store.add('u1', _act(start=f'{iso(k)}T04:00:00+00:00', duration=5400, hr=160))
    store.save_health_shard('u1', iso(1), 'sleep', {'total_minutes': 380.0})
    store.save_health_shard('u1', iso(2), 'stress', {'avg': 35})
    c = _login(app, 'u1')
    body = c.get('/api/running/training-advice').get_json()
    assert body['has_advice'] is True
    for a in body['advice']:
        assert a['why']['trigger'] == a['evidence']
        assert a['why']['reading'] == READINGS[a['rule_id']]
        assert a['why']['refs'] == [a['evidence']['source']]
    rc = body['recovery_context']
    assert rc['has_recovery'] is True
    assert rc['sleep_avg_minutes'] == 380.0
    assert rc['stress_avg'] == 35
    assert rc['hrv_avg_ms'] is None and rc['body_battery_last_end'] is None
    assert rc['window']['end'] == end.isoformat()
    assert rc['window']['start'] == (end - timedelta(days=6)).isoformat()


def test_api_owner_isolation_recovery(env):
    app, store = env
    app.config['TRAINING_ADVICE_ENABLED'] = True
    end = datetime.now(BJT).date()
    iso = lambda k: (end - timedelta(days=k)).isoformat()
    store.add('A', _act(start=f'{iso(7)}T04:00:00+00:00', distance=21097, hr=165))
    store.save_health_shard('A', iso(0), 'sleep', {'total_minutes': 380.0})
    cb = _login(app, 'B')
    body = cb.get('/api/running/training-advice?owner=A&user_id=A').get_json()
    assert body['has_advice'] is False and body['advice'] == []
    assert body['recovery_context']['has_recovery'] is False
    assert body['recovery_context']['sleep_avg_minutes'] is None
    assert '21097' not in json.dumps(body, ensure_ascii=False)
    assert '380' not in json.dumps(body['recovery_context'], ensure_ascii=False)


def test_api_flag_off_404_unchanged(env):
    app, _ = env
    assert app.config['TRAINING_ADVICE_ENABLED'] is False
    c = _login(app, 'u1')
    assert c.get('/api/running/training-advice').status_code == 404
    assert c.get('/training-advice').status_code == 404


def test_api_flag_on_response_shape_and_page(env):
    app, _ = env
    app.config['TRAINING_ADVICE_ENABLED'] = True
    c = _login(app, 'u1')
    body = c.get('/api/running/training-advice').get_json()
    # additive：既有顶层键全部保留
    for k in ('rule_set_version', 'has_advice', 'advice', 'disclaimer', 'no_data_text',
              'assumptions', 'days', 'timezone', 'generated_at'):
        assert k in body, k
    assert body['explanation_version'] == EXPLANATION_VERSION
    html = c.get('/training-advice').get_data(as_text=True)
    assert 'recoveryList' in html and 'recoveryNote' in html
    assert 'ta-why' in html and '为什么这么练' in html
    assert 'innerHTML' not in html
    assert 'http://' not in html and 'https://' not in html
