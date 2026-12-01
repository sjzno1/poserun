"""subtype 历史回填（切片B；旗标 SUBTYPE_BACKFILL_ENABLED，默认关＝零行为变化）。AGPL-3.0

契约：
- 只填 subtype IS NULL 的历史行，绝不覆盖已有值、绝不推断（取不到 → 保持 NULL）；
- 数据源：带 garmin_activity_id 的行经切片A 下载通道重取 FIT（GET /download-service/
  files/activity/{id}，端点待真实 key 实测），sub_sport 映射复用 fit_import.parse_fit
  既有显式规则（仅 running 且 treadmill/street/trail/track/indoor_running）；
- 无 garmin_activity_id 的行不处理（本地无 FIT 留存，诚实保持 NULL）；
- 预算/冷却：与 perform_sync/perform_fit_download 同一 per-user 账本（每次 HTTP 尝试计 1）；
  开始即耗尽 → 429；中途耗尽 → 200 部分结果＋budget_exhausted=True（可稍后重跑，幂等）；
- owner 隔离（仅本人行）；幂等（重跑 checked=0）；单次上限 limit（1..50，默认 20，防预算击穿）。
"""
from datetime import date

from .fit_import import parse_fit
from .garmin_api_fit import unwrap_garmin_fit
from .garmin_client import GarminError
from .garmin_sync import (
    BudgetMeter, COOLDOWN_SECONDS, _parse, _upsert_sync_state, make_client, utcnow,
    SyncBudgetExhausted, SyncConnectionExpired, SyncCoolingDown, SyncNotConnected,
)

DEFAULT_BACKFILL_LIMIT = 20
MAX_BACKFILL_LIMIT = 50


def backfill_subtypes(app, store, uid, vault, limit=DEFAULT_BACKFILL_LIMIT, now=None):
    """回填本人 subtype IS NULL 且带 garmin_activity_id 的历史行。
    返回 {'checked','filled','remaining','budget_exhausted'}。
    抛 SyncNotConnected/SyncConnectionExpired/SyncCoolingDown；demo 模式 → ValueError（路由 400）。
    预算中途耗尽不抛：返回部分结果（budget_exhausted=True）。"""
    now = now or utcnow()
    limit = int(limit)
    with store.conn() as conn:
        row = conn.execute('SELECT * FROM garmin_connection WHERE user_id=?', (uid,)).fetchone()
    row = dict(row) if row else None
    if not row:
        raise SyncNotConnected()
    if row['mode'] == 'demo':
        raise ValueError('演示模式不支持 subtype 回填')
    if date.fromisoformat(row['key_expiry']) <= date.today():
        raise SyncConnectionExpired()
    with store.conn() as conn:
        st = conn.execute('SELECT last_run_at FROM sync_state WHERE user_id=?', (uid,)).fetchone()
    if st and st['last_run_at']:
        if (now - _parse(st['last_run_at'])).total_seconds() < COOLDOWN_SECONDS:
            raise SyncCoolingDown()
    meter = BudgetMeter(store, uid, now=lambda: now)
    with store.conn() as conn:
        pending = [dict(r) for r in conn.execute(
            'SELECT id, garmin_activity_id FROM activities '
            'WHERE user_id=? AND deleted_at IS NULL AND subtype IS NULL '
            'AND garmin_activity_id IS NOT NULL ORDER BY start_time DESC, id DESC LIMIT ?',
            (uid, limit))]
    if not pending:
        _upsert_sync_state(store, uid, now.isoformat(), 'ok', None)
        return {'checked': 0, 'filled': 0, 'remaining': 0, 'budget_exhausted': False}
    api = make_client(app, row, vault, count_call=meter.consume)
    checked = 0
    filled = 0
    budget_exhausted = False
    for item in pending:
        try:
            raw = api.download_activity_fit(item['garmin_activity_id'])
            fit_bytes = unwrap_garmin_fit(raw)
            subtype = parse_fit(fit_bytes).get('subtype')
        except SyncBudgetExhausted:
            budget_exhausted = True
            break
        except (GarminError, ValueError, KeyError, TypeError, AttributeError) as exc:
            # 单行失败保持 NULL（不推断）；401/403 标记连接 invalid 并停止。
            if isinstance(exc, GarminError) and exc.status in (401, 403):
                with store.conn() as conn:
                    conn.execute("UPDATE garmin_connection SET status='invalid' WHERE user_id=?", (uid,))
                break
            continue
        checked += 1
        if subtype is not None:
            with store.conn() as conn:
                cur = conn.execute(
                    'UPDATE activities SET subtype=? WHERE user_id=? AND id=? AND subtype IS NULL',
                    (subtype, uid, item['id']))
            filled += int(cur.rowcount > 0)
    with store.conn() as conn:
        remaining = conn.execute(
            'SELECT COUNT(*) FROM activities WHERE user_id=? AND deleted_at IS NULL '
            'AND subtype IS NULL AND garmin_activity_id IS NOT NULL', (uid,)).fetchone()[0]
    _upsert_sync_state(store, uid, now.isoformat(), 'ok', None)
    return {'checked': checked, 'filled': filled, 'remaining': remaining,
            'budget_exhausted': budget_exhausted}
