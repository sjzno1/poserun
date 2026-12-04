"""历史活动圈数补采（r23；r24 扩围；旗标 LAP_BACKFILL_ENABLED，默认关＝零行为变化）。AGPL-3.0

问题：生产 93 条活动 laps=0（r22 前的 FIT 全部空圈入库），原始 FIT 未存盘
（fit_import 只留摘要），唯一补法＝按 garmin_activity_id 重新下载 FIT。
r24 实证扩围：r23 候选只认 source='garmin_api'，但生产 86/93 行是旧版佳明网页 API
同步通路的 'api' 摘要行——同样带真实 garmin_activity_id。2026-12-03 生产容器内
只读探针（官方 download-service 通路，3 条最早/中间/最新 legacy 行）3/3 取到
zip 包裹 FIT，分别含 37/39/45 条 Lap 记录与 5477/6136/6345 个 record 点，
证明 legacy 'api' 行的 ID 在官方 API 命名空间同样可下载 → 候选白名单纳入 'api'。

契约：
- 只补缺、绝不覆盖：逐条复用 perform_fit_download 的抽出体 fetch_and_import_fit
  （→ import_api_fit(enrich=True) → store.enrich_activity：laps 仅当该行无圈记录才写、
  subtype 仅当 NULL、track/metrics 仅当未存过；**r25：elevation_gain_m 同样仅当 NULL 才补**；
  绝不覆盖已有字段）——下载逻辑零复制；
- 范围：source ∈ BACKFILL_SOURCES 白名单（'garmin_api'＝新同步/FIT 下载通路；
  'api'＝旧网页 API 同步通路，已探针实证可下载）且 garmin_activity_id 非空且
  **当前 laps=0** 的本人未软删活动；其余来源（fit/zip/manual/demo）一律不补、
  不下载（demo 行零卷入）；补全发生行由 enrich_activity 既有语义把 source 标为
  'garmin_api'（行现为 FIT 支撑，r23 同一语义，非本片新增）；
- 账本：与 perform_sync/perform_fit_download 同一 per-user 日预算（DAILY_BUDGET 次/天，
  每次 HTTP 尝试计 1）＋同一 300s 冷却（读同一 sync_state.last_run_at）；
  开始即冷却 → SyncCoolingDown（路由 429）；中途预算耗尽 → 干净停止（不当错误）
  ＋budget_hit=True＋剩余统计（稍后/明天重跑，幂等）；
- 幂等：已补上圈的行不再进候选集（候选＝当前零圈），重跑安全；
- 单条失败只计 failed 不中断整批；401/403 连接失效沿用既有标记语义
  （garmin_connection.status='invalid'）并立即停批；
- 单次上限 limit（1..50，默认 20，防预算击穿）；owner 隔离（仅本人行）；
- 旗标关＝端点 404＋页面零节点＋全部既有行为逐字节零变化。
"""
from datetime import date

from .garmin_api_fit import (FitFetchError, elevation_backfill_on, fetch_and_import_fit)
from .garmin_sync import (
    BudgetMeter, COOLDOWN_SECONDS, _parse, _upsert_sync_state, make_client, utcnow,
    SyncBudgetExhausted, SyncConnectionExpired, SyncCoolingDown, SyncNotConnected,
)

DEFAULT_BACKFILL_LIMIT = 20
MAX_BACKFILL_LIMIT = 50

# 候选来源白名单（r24 扩围，单一事实源）：
#   'garmin_api' ＝ 切片A FIT 下载/新同步通路；
#   'api'        ＝ 旧版佳明网页 API 摘要同步通路（garmin_sync._normalize），
#                    带真实 garmin_activity_id，已 2026-12-03 生产只读探针实证可下载。
# 白名单外的行（'fit'/'zip'/manual/'demo'）绝不入候选——demo 行零卷入红线保持。
BACKFILL_SOURCES = ('garmin_api', 'api')
_SOURCE_IN = 'a.source IN (%s)' % ', '.join("'%s'" % s for s in BACKFILL_SOURCES)

# 候选集：本人 · 未软删 · 白名单来源 · 带佳明 ID · 当前零圈（NOT EXISTS 读库说话）。
_WHERE = ("a.user_id=? AND a.deleted_at IS NULL AND " + _SOURCE_IN + " "
          "AND a.garmin_activity_id IS NOT NULL AND a.garmin_activity_id<>'' "
          'AND NOT EXISTS (SELECT 1 FROM laps l WHERE l.user_id=a.user_id AND l.activity_id=a.id)')
_CANDIDATES = ('SELECT a.id, a.garmin_activity_id FROM activities a WHERE ' + _WHERE
               + ' ORDER BY a.start_time DESC, a.id DESC LIMIT ?')
_COUNT = 'SELECT COUNT(*) FROM activities a WHERE ' + _WHERE


def pending_lap_activities(store, uid, limit=DEFAULT_BACKFILL_LIMIT):
    """本人待补圈活动（白名单来源＋带佳明 ID＋当前零圈），最近优先，最多 limit 条。"""
    with store.conn() as conn:
        rows = conn.execute(_CANDIDATES, (uid, int(limit))).fetchall()
    return [dict(r) for r in rows]


def count_pending_laps(store, uid):
    """本人仍缺圈的白名单来源活动数（与候选集同一口径，读库说话）。"""
    with store.conn() as conn:
        return int(conn.execute(_COUNT, (uid,)).fetchone()[0])


def backfill_laps(app, store, uid, vault, limit=DEFAULT_BACKFILL_LIMIT, now=None, flags=None):
    """批量补采历史圈数。返回
    {'scanned','backfilled','skipped','failed','remaining','budget_hit','connection_expired'}：
      scanned   ＝ 本次真的尝试过的行数（含单条下载失败的；被预算线拦下与停批后未轮到的不计）；
      backfilled＝ 补上圈数的行数（laps 由 0 变 >0，读库复核，不靠返回值猜）；
      skipped   ＝ 下载成功但没补到圈（源文件本就无 Lap 记录/去重命中且无缺项）；
      failed    ＝ 单条下载或导入失败（不中断整批）；
      remaining ＝ 跑完后仍缺圈的白名单来源活动数（含本次没轮到的历史大批量）；
      budget_hit＝ 日预算耗尽导致干净停止；
      connection_expired＝ 401/403 已按既有语义标记连接失效并立即停批。
    抛 SyncNotConnected/SyncConnectionExpired/SyncCoolingDown；demo 模式 → ValueError（路由 400）。"""
    now = now or utcnow()
    limit = int(limit)
    with store.conn() as conn:
        row = conn.execute('SELECT * FROM garmin_connection WHERE user_id=?', (uid,)).fetchone()
    row = dict(row) if row else None
    if not row:
        raise SyncNotConnected()
    if row['mode'] == 'demo':
        raise ValueError('演示模式不支持圈数补采')
    if date.fromisoformat(row['key_expiry']) <= date.today():
        raise SyncConnectionExpired()
    # 共享冷却：与 perform_sync/perform_fit_download 读同一 sync_state.last_run_at、同一常量。
    with store.conn() as conn:
        st = conn.execute('SELECT last_run_at FROM sync_state WHERE user_id=?', (uid,)).fetchone()
    if st and st['last_run_at']:
        if (now - _parse(st['last_run_at'])).total_seconds() < COOLDOWN_SECONDS:
            raise SyncCoolingDown()
    if flags is None:
        flags = {'track': bool(app.config.get('TRACK_MAP_ENABLED', False)),
                 'facets': bool(app.config.get('FACET_CHARTS_ENABLED', False)),
                 'zones': bool(app.config.get('ZONES_ENABLED', False))}
    else:
        flags = dict(flags)
    # r25：海拔取数随 flags 进导入层（唯一门＝LAP_BACKFILL_ENABLED，本函数只在门内可达，
    # 这里仍按配置取值＝直调兜底，关配置绝不传 True）。
    flags['elevation'] = elevation_backfill_on(app)
    meter = BudgetMeter(store, uid, now=lambda: now)
    # 客户端只建一次（同一连接），逐条复用抽出体——接线手法照 subtype_backfill。
    api = make_client(app, row, vault, count_call=meter.consume)
    scanned = 0
    backfilled = 0
    skipped = 0
    failed = 0
    failures = []
    budget_hit = False
    connection_expired = False
    for item in pending_lap_activities(store, uid, limit):
        try:
            result = fetch_and_import_fit(api, store, uid, item['garmin_activity_id'],
                                          flags=flags, now=now)
            scanned += 1
        except SyncBudgetExhausted:
            # 预算线拦下：这一条根本没发出请求 → 不计 scanned（"零处理"由此可判，路由据此 429）。
            budget_hit = True
            break
        except FitFetchError as exc:
            failures.append({'garmin_activity_id': item['garmin_activity_id'], 'reason': '下载或导入失败'})
            scanned += 1  # 请求发出去了、只是失败（非连接失效）：计入扫描，整批继续
            failed += 1
            if exc.connection_expired:
                connection_expired = True
                break
            continue
        if result.get('status') == 'failed':
            failures.append({'garmin_activity_id': item['garmin_activity_id'], 'reason': result['reason']})
            # 导入侧失败（解包/解析/入库拒绝）：计 failed，整批继续。
            failed += 1
            continue
        with store.conn() as conn:
            n = conn.execute('SELECT COUNT(*) FROM laps WHERE user_id=? AND activity_id=?',
                             (uid, item['id'])).fetchone()[0]
        if n:
            backfilled += 1
        else:
            skipped += 1
    with store.conn() as conn:
        remaining = conn.execute(_COUNT, (uid,)).fetchone()[0]
    if not connection_expired:
        # 批次跑完（含空批）记一次 ok；连接失效时保留抽出体写的 error 摘要，不抹平。
        _upsert_sync_state(store, uid, now.isoformat(), 'ok', None)
    return {'scanned': scanned, 'backfilled': backfilled, 'skipped': skipped,
            'failed': failed, 'remaining': int(remaining), 'budget_hit': budget_hit,
            'connection_expired': connection_expired, **({'failures': failures} if failures else {})}
