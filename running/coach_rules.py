"""Coach questions, measured on read. No historical metric or plan writes."""
import os
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from .weekly_report import DEFAULT_ZONE, REAL_SOURCE


def coach_rules_on(app):
    if 'COACH_RULES_ENABLED' not in app.config:
        return os.environ.get('COACH_RULES_ENABLED') == '1'
    value = app.config['COACH_RULES_ENABLED']
    return value is True or (type(value) is int and value == 1) or (type(value) is str and value == '1')


WEEKLY = dict(id='complete-week-distance', name='周跑量是否增加过快？',
              parameter='weekly_pct', default=10,
              basis='北京时间最近两个已结束的相邻周，全部本人有效跑步均有距离，按总距离比较。',
              trigger='后周比前周增加 {growth:.2f}%，超过个人阈值 {limit}%。',
              suggestion='复核漏记或重复记录；若记录完整，可缩短下一次长跑，再观察疲劳反应。')


def weekly_focus(store, uid, today, limit):
    monday = today - timedelta(days=today.weekday())
    starts = [monday - timedelta(days=n) for n in (14, 7, 0)]
    zone = ZoneInfo(DEFAULT_ZONE)
    bounds = [datetime.combine(d, time.min, zone).astimezone(timezone.utc).isoformat() for d in starts]
    weeks = [[], []]
    with store.conn() as conn:
        for row in conn.execute(f'''SELECT start_time,distance_m FROM activities
                WHERE user_id=? AND sport='running' AND deleted_at IS NULL AND {REAL_SOURCE}
                AND start_time>=? AND start_time<?''', (uid, bounds[0], bounds[2])):
            if row['distance_m'] is None:
                return None
            weeks[int(row['start_time'] >= bounds[1])].append(Decimal(str(row['distance_m'])))
    if not all(weeks):
        return None
    prev, cur = map(sum, weeks)
    if prev <= 0 or (cur-prev)*100 <= prev*limit:
        return None
    growth = (cur-prev)*100/prev
    return dict(id=WEEKLY['id'], name=WEEKLY['name'], basis=WEEKLY['basis'],
                trigger=WEEKLY['trigger'].format(growth=growth, limit=limit), suggestion=WEEKLY['suggestion'],
                windows=[dict(start=a.isoformat(), end=(b-timedelta(days=1)).isoformat(), distance_m=float(m))
                         for a,b,m in zip(starts, starts[1:], (prev,cur))], growth_pct=float(growth), limit_pct=limit)


REGISTRY = ((WEEKLY, weekly_focus),)


def coach_focus(store, uid, today, threshold=None):
    points = []
    for definition, evaluate in REGISTRY:
        point = evaluate(store, uid, today, definition['default'] if threshold is None else threshold)
        if point is not None:
            points.append(point)
    return points
