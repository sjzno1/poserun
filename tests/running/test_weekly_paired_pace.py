from datetime import datetime, timezone
from running.preview import create_app
from running.weekly_report import weekly_report


def test_weekly_pairing_uses_only_complete_positive_rows(tmp_path, monkeypatch):
    store = create_app(tmp_path).extensions['running_store']
    now = datetime(2026, 3, 7, tzinfo=timezone.utc)
    for day, distance, seconds in [(2, 1000, 300), (3, 3000, 1200), (4, None, 600),
                                   (5, 5000, None), (6, 0, 600), (1, 5000, None)]:
        store.add(1, dict(source='fit', sport='running', start_time=now.replace(day=day).isoformat(),
                          distance_m=distance, duration_s=seconds))
    monkeypatch.delenv('WEEKLY_PAIRED_PACE_ENABLED', raising=False)
    original = weekly_report(store, 1, now=now)
    assert original['current']['pace_s_km'] is None
    assert 'pace_sample_count' not in original['current']
    monkeypatch.setenv('WEEKLY_PAIRED_PACE_ENABLED', '1')
    report = weekly_report(store, 1, now=now)
    for key, n, pace in [('current', 2, 375.0), ('previous', 0, None)]:
        assert report[key].pop('pace_sample_count') == n
        assert report[key].pop('pace_s_km') == pace
        original[key].pop('pace_s_km')
        assert report[key] == original[key]
