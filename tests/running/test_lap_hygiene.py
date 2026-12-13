"""Lap hygiene: strict distance bounds and the existing detail wire contract."""
from copy import deepcopy

import pytest
from flask import Flask, g

from running import register_running, track_import
from running.lap_hygiene import lap_hygiene_summary


@pytest.mark.parametrize('lap,expected', [({}, 'stationary'), ({'distance_m': None}, 'stationary'),
    ({'distance_m': -3}, 'stationary'), ({'distance_m': 19.999}, 'stationary'),
    ({'distance_m': 20}, 'short'), ({'distance_m': 199.999}, 'short'),
    ({'distance_m': 200}, 'normal')])
def test_actual_default_bounds(lap, expected):
    before = deepcopy(lap)
    summary = lap_hygiene_summary(Flask(__name__), [lap])
    assert summary['counts'] == {**{k: 0 for k in ('stationary', 'short', 'normal')}, expected: 1, 'total': 1}
    assert summary['thresholds'] == {'stationary_max_m': 20, 'short_max_m': 200}
    assert summary['stationary_distance_m'] == (round(lap.get('distance_m') or 0, 1) if expected == 'stationary' else 0)
    assert summary['stationary_duration_s'] == 0 and lap == before


def test_empty_and_config_override():
    app = Flask(__name__)
    app.config.update(LAP_HYGIENE_STATIONARY_MAX_M=30, LAP_HYGIENE_SHORT_MAX_M=300)
    empty = lap_hygiene_summary(app, [])
    assert empty == dict(counts=dict(total=0, stationary=0, short=0, normal=0),
                         stationary_distance_m=0, stationary_duration_s=0,
                         thresholds=dict(stationary_max_m=30, short_max_m=300))
    for distance, kind in [(20, 'stationary'), (30, 'short'), (200, 'short'), (300, 'normal')]:
        result = lap_hygiene_summary(app, [dict(distance_m=distance, duration_s=17)])
        assert result['counts'][kind] == 1
        assert result['stationary_duration_s'] == (17 if kind == 'stationary' else 0)


@pytest.mark.parametrize('advertise', [False, True])
def test_detail_wire_contract(tmp_path, monkeypatch, advertise):
    app = Flask(__name__)
    app.config.update(SHARE_CARD_ENABLED=False, LAP_HYGIENE_ENABLED=False)
    @app.before_request
    def identity():
        g.current_user = {'id': 1}
    register_running(app, tmp_path)
    monkeypatch.setattr(track_import, 'LAPS_IMPORT_ENABLED', advertise)
    store = app.extensions['running_store']
    row, _ = store.add(1, dict(start_time='2026-01-01T00:00:00Z', sport='running', source='fit'),
                       laps=[dict(lap_index=i, distance_m=d, duration_s=10) for i, d in enumerate((0, 20, 200))])
    aid = row['id']; path = f'/api/running/activities/{aid}'; client = app.test_client()
    baseline = dict(activity=store.activity(1, aid), laps=store.activity_laps(1, aid),
                    score=None, evidence_status='未核验：导入摘要，不是校准实测')
    if advertise:
        baseline['laps_enabled'] = True
    off = client.get(path)
    assert off.status_code == 200 and 'lap_hygiene' not in off.json
    assert off.data == app.json.response(baseline).data
    app.config['LAP_HYGIENE_ENABLED'] = True
    on = client.get(path)
    assert on.status_code == 200 and on.json.keys() == baseline.keys() | {'lap_hygiene'}
    assert on.json['laps'] == baseline['laps']
    body = on.json
    assert body.pop('lap_hygiene')['counts'] == dict(total=3, stationary=1, short=1, normal=1)
    assert app.json.response(body).data == off.data
