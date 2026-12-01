"""Owner-scoped summaries. Records are normalized to UTC at ingestion."""
import os
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from measurement_safety import rounded

DEFAULT_ZONE = 'Asia/Shanghai'
# Non-demo ingestion paths that provide evidence, including runner self-reported manual
# entries and slice-A Garmin API FIT imports (source='garmin_api', garmin_api_fit.py).
REAL_SOURCE = "source IN ('fit','api','manual','gpx','tcx','garmin_api')"


def weekly_report(store, uid, zone=DEFAULT_ZONE, now=None):
    local = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo(zone))
    monday = local.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=local.weekday())
    previous, end = monday-timedelta(days=7), monday+timedelta(days=7)
    def utc(dt):
        return dt.astimezone(timezone.utc).isoformat()
    with store.conn() as conn:
        rows = [dict(r) for r in conn.execute(f"""SELECT id,source,start_time,distance_m,duration_s
            FROM activities WHERE user_id=? AND sport='running' AND {REAL_SOURCE} AND deleted_at IS NULL
            AND start_time>=? AND start_time<? ORDER BY start_time DESC,id DESC""",
            (uid, utc(previous), utc(end)))]
    boundary = utc(monday)
    paired = os.environ.get('WEEKLY_PAIRED_PACE_ENABLED') == '1'
    def summarize(start, stop, activities):
        def total(field):
            if activities and all(a[field] is not None for a in activities):
                return sum(a[field] for a in activities)
        meters, seconds = total('distance_m'), total('duration_s')
        pace_m, pace_s = meters, seconds
        coverage = {}
        if paired:
            pairs = [a for a in activities if (a['distance_m'] or 0) > 0 and (a['duration_s'] or 0) > 0]
            pace_m = sum(a['distance_m'] for a in pairs)
            pace_s = sum(a['duration_s'] for a in pairs)
            coverage['pace_sample_count'] = len(pairs)
        return dict(start=start.isoformat(), end=stop.isoformat(), activities=activities,
                    count=len(activities), distance_km=rounded(meters/1000, 2) if meters is not None else None,
                    duration_s=seconds, pace_s_km=rounded(pace_s*1000/pace_m, 1) if pace_m and pace_s is not None else None,
                    **coverage)
    return dict(timezone=zone, current=summarize(monday, end, [a for a in rows if a['start_time'] >= boundary]),
                previous=summarize(previous, monday, [a for a in rows if a['start_time'] < boundary]))
