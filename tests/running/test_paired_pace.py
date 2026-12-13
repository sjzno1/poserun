"""Synthetic API contract: independent switches and same-row eligibility."""
from datetime import datetime, timedelta, timezone
import importlib

import pytest
from test_activities import web


@pytest.fixture(params=[('0', '0'), ('1', '0'), ('0', '1'), ('1', '1')])
def modes(request, monkeypatch):
    stats, weekly = request.param
    monkeypatch.setenv('STATS_PAIRED_PACE_ENABLED', stats)
    monkeypatch.setenv('WEEKLY_PAIRED_PACE_ENABLED', weekly)
    return stats == '1', weekly == '1'


def test_same_row_and_independent_switches(modes, web, monkeypatch):
    stats_on, weekly_on = modes
    client, uid, app = web
    app.config.update(TRAINING_STATS_ENABLED=True, WEEKLY_REPORT_ENABLED=True)
    store = app.extensions['running_store']
    monday = datetime(2026, 3, 2, tzinfo=timezone.utc)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return monday.astimezone(tz)

    monkeypatch.setattr(importlib.import_module('running.weekly_report'), 'datetime', Clock)
    # Previous: no positive pair, no missing field. Legacy weekly still sums both columns.
    # Current: unequal-weight pairs plus complementary one-sided, negative and missing values.
    prior = [(0, 100), (500, 0)]
    current = [(1000, 200), (3000, 1200), (0, 30), (250, 0), (-50, 60),
               (100, -10), (0, 0), (None, 320), (200, None), (None, None)]
    for offset, rows in [(-7, prior), (0, current)]:
        for i, (m, s) in enumerate(rows):
            row = dict(source='fit', sport='running', start_time=(monday + timedelta(days=offset, minutes=i)).isoformat())
            if m is not None:
                row['distance_m'] = m
            if s is not None:
                row['duration_s'] = s
            aid, _ = store.add(uid[0], row)
            # Ingestion sanitizes negatives; model dirty historical database rows explicitly.
            if (m is not None and m < 0) or (s is not None and s < 0):
                with store.conn() as conn:
                    conn.execute('UPDATE activities SET distance_m=?,duration_s=? WHERE id=?', (m, s, aid['id']))

    stats = client.get('/api/running/stats/overview?year=2026')
    weekly = client.get('/api/running/weekly-report')
    assert (stats.status_code, weekly.status_code) == (200, 200)
    def check(row, key, enabled, n, legacy):
        assert row[key] == ((350.0 if n else None) if enabled else legacy)
        if enabled:
            assert row['pace_sample_count'] == n
        else:
            assert 'pace_sample_count' not in row

    month = stats.json['months']
    for row, n, legacy in [(month[1], 0, 200.0), (month[2], 2, 400.0),
                            (stats.json['year_totals'], 2, 380.0)]:
        check(row, 'avg_pace_s_per_km', stats_on, n, legacy)
    check(weekly.json['previous'], 'pace_s_km', weekly_on, 0, 200.0)
    check(weekly.json['current'], 'pace_s_km', weekly_on, 2, None)
