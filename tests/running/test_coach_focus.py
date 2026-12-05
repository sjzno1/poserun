from datetime import date

import pytest

from running.coach_rules import coach_focus
from running.running_store import RunningStore
from running.training_advice import training_advice


@pytest.fixture
def store(tmp_path):
    return RunningStore(tmp_path / 'running.db')


def seed(store, rows, uid=1):
    with store.conn() as con:
        con.executemany('''INSERT INTO activities(user_id,start_time,sport,distance_m,source,imported_at)
                           VALUES (?,?,'running',?,'manual','2026-01-01')''',
                        [(uid, f'2026-01-{day:02}T12:00:00+00:00', meters) for day, meters in rows])


TODAY = date(2026, 1, 21)


def test_strict_threshold(store):
    seed(store, [(5, 10000), (12, 11000)])
    assert not coach_focus(store, 1, TODAY)


def test_positive_evidence(store):
    seed(store, [(5, 10000), (12, 12000), (19, 500000)])
    seed(store, [(5, 90000)], uid=2)
    point, = coach_focus(store, 1, TODAY)
    assert point['growth_pct'] == 20 and point['limit_pct'] == 10
    assert point['windows'] == [dict(start='2026-01-05', end='2026-01-11', distance_m=10000),
                                dict(start='2026-01-12', end='2026-01-18', distance_m=12000)]
    assert not coach_focus(store, 1, TODAY, threshold=20)


@pytest.mark.parametrize('rows', [[(1, 1000), (12, 12000)], [(5, 1000), (19, 12000)],
                                  [(5, 1000), (12, 12000), (13, None)], [(5, 0), (12, 12000)]])
def test_missing_or_partial_is_not_zero(store, rows):
    seed(store, rows)
    assert not coach_focus(store, 1, TODAY)


def test_advice_default_keys(store):
    expected = {'rule_set_version', 'has_advice', 'advice', 'disclaimer', 'no_data_text',
                'assumptions', 'days', 'timezone', 'generated_at'}
    assert set(training_advice(store, 1)) == expected
    assert set(training_advice(store, 1, include_coach=False)) == expected
    assert set(training_advice(store, 1, include_coach=True)) == expected | {'coach_focus'}