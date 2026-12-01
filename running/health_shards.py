"""切片C：佳明每日健康数据分片（睡眠/压力/Body Battery/HRV）。AGPL-3.0

契约（本模块守护）：
- 经既有 adapter（client.get_wellness_metric）按指标分服务端点拉取单日单指标
  数据（端点常量在 garmin_client.WELLNESS_METRIC_PATHS，契约以官方
  garmin/connect-personal-api-python 源码为准，2026-11-27 web 逐指标核验），
  经显式字段映射归一为卡片字段 dict（映射依据 2026-11-27 中国区实连探针
  实测的官方响应结构；未知指标/缺字段/类型不符 → 丢弃，不推断、不臆造字段）。
- 存 additive 表 health_shards（schema v15，UNIQUE(user_id, garmin_date, metric)）。
- 预算/冷却复用 garmin_sync 既有 per-user 账本（每次 HTTP 尝试计 1；
  按指标拉取＝每天最多 len(HEALTH_METRICS) 次尝试，日预算 100 次为天然上限）。
"""
import json
from datetime import date, timedelta

# 已知健康指标（顺序即 UI 展示顺序）。四指标端点均已从官方
# garmin/connect-personal-api-python 源码核验（2026-11-27）；实连探针
# 404/结构不符的指标从本集剔除并在提案标注「未验证」。
HEALTH_METRICS = ('sleep', 'stress', 'body_battery', 'hrv')
HEALTH_METRIC_LABELS = {
    'sleep': '睡眠',
    'stress': '压力',
    'body_battery': 'Body Battery',
    'hrv': 'HRV',
}
# 单次拉取日期范围上限（防预算击穿）；默认拉取天数。
MAX_FETCH_DAYS = 31
DEFAULT_FETCH_DAYS = 7


def clean_garmin_date(value):
    """ISO 日期（YYYY-MM-DD）校验；非法抛 ValueError。"""
    if not isinstance(value, str):
        raise ValueError('日期须为 ISO 格式 YYYY-MM-DD')
    try:
        d = date.fromisoformat(value.strip())
    except Exception:
        raise ValueError('日期须为 ISO 格式 YYYY-MM-DD')
    return d.isoformat()


def _num(value):
    """有限数值（int/float，排除 bool）；否则 None。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value != value or value in (float('inf'), float('-inf')):
        return None
    return value


def parse_health_payload(metric, raw):
    """显式字段映射：单指标官方原始响应 → 卡片字段 dict（可入库）；无法归属/无数据 → None。

    映射依据 2026-11-27 中国区（personal.connectapi.garmin.cn）实连探针实测的
    官方响应结构（只读探针，键名与数值已核验，非猜测）：
    - sleep: dict → {'total_minutes': sleepTimeSeconds/60}
      （实测 sleepTimeSeconds=20156 秒）
    - stress: [{{values: {{...}}}}] → {'avg': values.overallStressLevel}
      （实测 overallStressLevel=39，官方「当日整体压力等级」）
    - body_battery: [{{bodyBatteryValuesArray: [[ts_ms, v], ...]}}]
      → {{'end': 最大时间戳对的 v}}（实测 6 对，末对值 5）
    - hrv: dict → {{'avg_ms': mean(hrvReadings[].hrvValue)}}，
      无 readings 时回退 hrvSummary.lastNightAvg（实测 69 条 readings、
      lastNightAvg=31）
    缺键/类型不符/未知指标 → None（丢弃，不推断、不臆造字段）。"""
    if metric not in HEALTH_METRICS:
        return None
    try:
        if metric == 'sleep':
            if not isinstance(raw, dict):
                return None
            secs = _num(raw.get('sleepTimeSeconds'))
            if secs is None:
                return None
            return {'total_minutes': round(secs / 60.0, 1)}
        if metric == 'stress':
            elem = raw[0] if isinstance(raw, list) and len(raw) == 1 else raw
            if not isinstance(elem, dict):
                return None
            values = elem.get('values')
            if not isinstance(values, dict):
                return None
            level = _num(values.get('overallStressLevel'))
            if level is None:
                return None
            return {'avg': level}
        if metric == 'body_battery':
            elem = raw[0] if isinstance(raw, list) and len(raw) == 1 else raw
            if not isinstance(elem, dict):
                return None
            arr = elem.get('bodyBatteryValuesArray')
            if not isinstance(arr, list) or not arr:
                return None
            best_ts, best_val = None, None
            for pair in arr:
                if not isinstance(pair, list) or len(pair) != 2:
                    continue
                ts, val = _num(pair[0]), _num(pair[1])
                if ts is None or val is None:
                    continue
                if best_ts is None or ts > best_ts:
                    best_ts, best_val = ts, val
            if best_val is None:
                return None
            return {'end': best_val}
        if metric == 'hrv':
            if not isinstance(raw, dict):
                return None
            readings = raw.get('hrvReadings')
            if isinstance(readings, list):
                vals = []
                for r in readings:
                    if isinstance(r, dict):
                        v = _num(r.get('hrvValue'))
                        if v is not None:
                            vals.append(v)
                if vals:
                    return {'avg_ms': round(sum(vals) / len(vals), 1)}
            summary = raw.get('hrvSummary')
            if isinstance(summary, dict):
                v = _num(summary.get('lastNightAvg'))
                if v is not None:
                    return {'avg_ms': v}
            return None
    except Exception:
        return None
    return None


def date_range(end_date, days):
    """返回 [end_date-days+1, ..., end_date] 的 ISO 日期列表（含端点）。
    end_date 为 ISO 日期或 None（None＝今天）；days 为 1..MAX_FETCH_DAYS。"""
    days = int(days)
    if not 1 <= days <= MAX_FETCH_DAYS:
        raise ValueError('拉取天数须为 1..%d' % MAX_FETCH_DAYS)
    end = date.fromisoformat(clean_garmin_date(end_date)) if end_date else date.today()
    return [(end - timedelta(days=i)).isoformat() for i in range(days - 1, -1, -1)]


def fetch_health_shards(app, store, uid, vault, dates, now=None):
    """拉取并入库给定日期的健康分片（经既有 adapter，按指标分服务端点逐指标调用）。
    dates 为 ISO 日期列表（1..MAX_FETCH_DAYS）；复用 per-user 日预算账本（每次 HTTP 尝试计 1）。
    返回 {'fetched': int, 'stored': int, 'dates': [..], 'skipped': int, 'no_data': int}：
    fetched/stored＝成功解析入库的指标分片数；skipped＝指标调用失败（非 404）数；
    no_data＝调用成功但当日无数据（空响应/404/空结构）数。
    抛 SyncNotConnected/SyncConnectionExpired/SyncCoolingDown/SyncBudgetExhausted/SyncFailure。"""
    from .garmin_sync import (BudgetMeter, make_client,
                              utcnow, SyncNotConnected, SyncConnectionExpired,
                              SyncCoolingDown, SyncBudgetExhausted, SyncFailure,
                              _upsert_sync_state)
    from .garmin_client import GarminError
    now = now or utcnow()
    dates = list(dates)
    if not dates:
        raise ValueError('日期列表不能为空')
    if len(dates) > MAX_FETCH_DAYS:
        raise ValueError('单次拉取日期不能超过 %d 天' % MAX_FETCH_DAYS)
    cleaned = [clean_garmin_date(d) for d in dates]

    with store.conn() as conn:
        row = conn.execute('SELECT * FROM garmin_connection WHERE user_id=?', (uid,)).fetchone()
    row = dict(row) if row else None
    if not row:
        raise SyncNotConnected()
    if date.fromisoformat(row['key_expiry']) <= date.today():
        raise SyncConnectionExpired()
    # 冷却检查（与同步共用账本）。
    with store.conn() as conn:
        st = conn.execute('SELECT last_run_at FROM sync_state WHERE user_id=?', (uid,)).fetchone()
    if st and st['last_run_at']:
        from .garmin_sync import COOLDOWN_SECONDS, _parse
        if (now - _parse(st['last_run_at'])).total_seconds() < COOLDOWN_SECONDS:
            raise SyncCoolingDown()
    meter = BudgetMeter(store, uid, now=lambda: now)
    try:
        api = make_client(app, row, vault, count_call=meter.consume)
        fetched = 0
        stored = 0
        skipped = 0
        no_data = 0
        for d in cleaned:
            for metric in HEALTH_METRICS:
                try:
                    raw = api.get_wellness_metric(metric, d)
                except GarminError as exc:
                    # SyncBudgetExhausted 不在此捕获集内，直接上抛（调用方→429）。
                    if exc.status in (401, 403):
                        with store.conn() as conn:
                            conn.execute("UPDATE garmin_connection SET status='invalid' WHERE user_id=?", (uid,))
                        _upsert_sync_state(store, uid, now.isoformat(), 'error', '连接失效')
                        raise SyncFailure('连接失效') from None
                    if exc.status == 404:
                        # 已验证端点对具体日期 404＝当日无数据（非错误）。
                        no_data += 1
                        continue
                    skipped += 1
                    continue
                except (ValueError, KeyError, TypeError, AttributeError):
                    skipped += 1
                    continue
                value = parse_health_payload(metric, raw)
                if value is None:
                    no_data += 1
                    continue
                store.save_health_shard(uid, d, metric, value, imported_at=now.isoformat())
                fetched += 1
                stored += 1
        _upsert_sync_state(store, uid, now.isoformat(), 'ok', None)
        return {'fetched': fetched, 'stored': stored, 'dates': cleaned,
                'skipped': skipped, 'no_data': no_data}
    except (GarminError, ValueError, KeyError, TypeError, AttributeError) as exc:
        # SyncBudgetExhausted 不在此捕获集内，直接上抛。
        with store.conn() as conn:
            if isinstance(exc, GarminError) and exc.status in (401, 403):
                conn.execute("UPDATE garmin_connection SET status='invalid' WHERE user_id=?", (uid,))
        _upsert_sync_state(store, uid, now.isoformat(), 'error', '健康数据拉取失败')
        raise SyncFailure('健康数据拉取失败') from None
