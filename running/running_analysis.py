"""Descriptive overview; no synthetic load series in a personal dashboard."""
from .running_store import public_activity
from .weekly_report import DEFAULT_ZONE, REAL_SOURCE, weekly_report

NOTICE = '活动摘要未核验；供跑者与教练讨论，不自动调整计划，不作医疗判断，不评分。'


def dashboard(store, uid, now=None, zone=DEFAULT_ZONE):
    week = weekly_report(store, uid, zone, now)['current']
    with store.conn() as conn:
        # public_activity：C.3 内部列 field_stamps_json 一律不外泄（看板响应键集与旧版逐字节一致）。
        recent = [public_activity(r) for r in conn.execute(f"""SELECT * FROM activities WHERE user_id=? AND {REAL_SOURCE} AND deleted_at IS NULL
                  ORDER BY start_time DESC,id DESC LIMIT 5""", (uid,))]
    return dict(weekly_km=week['distance_km'] if week['count'] else 0, weekly_start=week['start'], week_timezone=zone,
                weekly_evidence=[a['id'] for a in week['activities']],
                weekly_missing_distance=sum(a['distance_m'] is None for a in week['activities']),
                recent_activities=recent, score=None, notice=NOTICE,
                load_trend=dict(source=None, values=[], evidence=[]))
