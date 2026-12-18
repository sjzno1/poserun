"""佳明同步共享链路＋后台自动同步调度器（stdlib，无新依赖）。

契约（upgrade-plan-2026 §4 sync_job）：
- (owner,connection,endpoint) 区分：预算/冷却/退避均按 user_id（每人自己的连接/key）计数；
- 排队任务执行前再鉴权：调度器每次执行前复查「用户仍 active＋连接仍存在＋未过期」，
  否则跳过并清理排程；删号/断开后绝不再同步；
- 幂等键含 owner：store.add 按 (user_id, garmin_activity_id) 去重，重跑零重复活动；
- 日预算 DAILY_BUDGET 次/天/连接，每次 HTTP 尝试计 1（含 token 交换与回退重试）；
- 冷却 COOLDOWN_SECONDS/连接，手动与自动共用（仅旗标开时生效）；
- 失败指数退避 BACKOFF_BASE_SECONDS*2^(n-1)，上限 BACKOFF_CAP_SECONDS；
  预算耗尽→退避至次日，不硬刷；
- 旗标 GARMIN_AUTO_SYNC_ENABLED 关＝零行为变化：不启动调度线程、不计数、不冷却。
日志脱敏：只记 uid/计数/固定摘要，绝不出现 key/token/坐标正文。
"""
import logging
import threading
from datetime import date, datetime, timedelta, timezone

from .garmin_client import DemoGarminClient, GarminClient, GarminError

log = logging.getLogger('running.garmin_autosync')

AUTO_SYNC_INTERVALS = (1, 3, 6, 12, 24)
DEFAULT_INTERVAL_HOURS = 6
DAILY_BUDGET = 100
COOLDOWN_SECONDS = 300
BACKOFF_BASE_SECONDS = 300
BACKOFF_CAP_SECONDS = 6 * 3600
TICK_SECONDS = 60

SYNC_ERROR_SUMMARY = '同步失败；上游结构或连接待核验，未输出敏感错误'
BUDGET_SUMMARY = '今日佳明调用预算已用尽（100 次/天），已退避至次日'


class SyncNotConnected(Exception):
    """尚无连接。"""


class SyncConnectionExpired(Exception):
    """连接已过期。"""


class SyncCoolingDown(Exception):
    """冷却未过（仅旗标开时生效）。"""


class SyncBudgetExhausted(Exception):
    """日预算耗尽（仅旗标开时生效）。"""


class SyncFailure(Exception):
    """同步执行失败；summary 为脱敏固定文案。"""

    def __init__(self, summary=SYNC_ERROR_SUMMARY):
        super().__init__(summary)
        self.summary = summary


def _parse(iso):
    dt = datetime.fromisoformat(iso)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def utcnow():
    return datetime.now(timezone.utc)


class BudgetMeter:
    """佳明 API 日预算（DAILY_BUDGET 次/天/连接）；每次 HTTP 尝试 consume() 计 1，
    跨 UTC 日自动归零。仅旗标开时由 perform_sync 接线。"""

    def __init__(self, store, uid, now=None):
        self.store = store
        self.uid = uid
        self._now = now or (lambda: datetime.now(timezone.utc))

    def consume(self):
        now = self._now()
        day = now.astimezone(timezone.utc).date().isoformat()
        with self.store.conn() as conn:
            row = conn.execute('SELECT budget_day, budget_used FROM sync_state WHERE user_id=?',
                               (self.uid,)).fetchone()
            used = row['budget_used'] if row and row['budget_day'] == day else 0
            if used >= DAILY_BUDGET:
                raise SyncBudgetExhausted()
            if row:
                conn.execute('UPDATE sync_state SET budget_day=?, budget_used=? WHERE user_id=?',
                             (day, used + 1, self.uid))
            else:
                conn.execute('INSERT INTO sync_state (user_id, budget_day, budget_used) VALUES (?,?,?)',
                             (self.uid, day, 1))


def make_client(app, row, vault, count_call=None):
    """与手动同步同一 adapter 选择：demo→DemoGarminClient；live 需 GARMIN_LIVE_ENABLED。
    count_call（预算计数）仅接到支持 set_count_call 的客户端（真实 GarminClient）。"""
    if row['mode'] == 'demo':
        return DemoGarminClient()
    if not app.config.get('GARMIN_LIVE_ENABLED', False):
        raise ValueError('真实连接未启用；端点待真实 key 实测')
    factory = app.config.get('GARMIN_CLIENT_FACTORY', GarminClient)
    client = factory(vault.decrypt(row['key_encrypted']))
    if count_call is not None and hasattr(client, 'set_count_call'):
        client.set_count_call(count_call)
    return client


def _normalize(mode, item):
    start = datetime.fromisoformat(item['startTimeGMT'].replace('Z', '+00:00'))
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    aid = item['activityId']
    if not isinstance(aid, (str, int)) or isinstance(aid, bool):
        raise ValueError()
    return dict(start_time=start.isoformat(), sport=item.get('activityType', {}).get('typeKey', 'unknown'),
                distance_m=item.get('distance'), duration_s=item.get('duration'), avg_hr=item.get('averageHR'),
                source='demo' if mode == 'demo' else 'api', garmin_activity_id=str(aid))


def _upsert_sync_state(store, uid, last_run_at, status, error):
    with store.conn() as conn:
        conn.execute('INSERT INTO sync_state (user_id, last_run_at, status, error) VALUES (?,?,?,?) '
                     'ON CONFLICT(user_id) DO UPDATE SET last_run_at=excluded.last_run_at, '
                     'status=excluded.status, error=excluded.error',
                     (uid, last_run_at, status, error))


def auto_sync_view(store, uid, now=None):
    """自动同步状态视图（GET /auto-sync 与 garmin 状态端点共用）；
    无 sync_state 行＝默认关（enabled=False、interval 6h）。"""
    now = now or utcnow()
    with store.conn() as conn:
        st = conn.execute('SELECT * FROM sync_state WHERE user_id=?', (uid,)).fetchone()
    st = dict(st) if st else {}
    enabled = bool(st.get('auto_enabled', 0))
    interval = st.get('interval_hours') or DEFAULT_INTERVAL_HOURS
    if not enabled:
        state = 'off'
    elif st.get('backoff_until') and _parse(st['backoff_until']) > now:
        state = 'backoff'
    elif st.get('next_run_at'):
        state = 'scheduled'
    else:
        state = 'idle'
    return dict(enabled=enabled, interval_hours=interval, state=state,
                next_run_at=st.get('next_run_at'), backoff_until=st.get('backoff_until'),
                last_success_at=st.get('last_success_at'), last_error_at=st.get('last_error_at'),
                error_summary=st.get('error_summary'),
                budget_day=st.get('budget_day'), budget_used=st.get('budget_used') or 0,
                budget_limit=DAILY_BUDGET)


def perform_sync(app, store, uid, vault, enforce=True, now=None, fit_download=False, automatic=False):
    if not app.config.get('POSE_GARMIN_LEDGER_ENABLED', False):
        return _sync(app, store, uid, vault, enforce, now, fit_download, None)
    from .garmin_ledger import SyncRun
    run = SyncRun(store, uid, automatic)
    try:
        result = _sync(app, store, uid, vault, enforce, now, fit_download, run)
    except (SyncNotConnected, SyncConnectionExpired, SyncCoolingDown):
        # 未通过连接/冷却检查，不是一次执行；不覆盖最近运行。
        raise
    except SyncBudgetExhausted:
        run.finish('budget')
        raise
    except SyncFailure:
        run.finish(run.reason or 'upstream')
        raise
    except Exception:
        run.finish('internal')
        raise
    run.finish(None)
    return result


def _sync(app, store, uid, vault, enforce, now, fit_download, run):
    """手动/自动共用同步链路：同一 adapter、同一日预算计数、同一冷却规则、同一幂等入库。
    返回 {'added': int, 'received': int}（fit_download=True 且产生新活动时另含
    'fit_downloads': [{'activity_id','status'}, ...]）。
    抛 SyncNotConnected/SyncConnectionExpired/SyncCoolingDown/SyncBudgetExhausted/SyncFailure。
    enforce=False（旗标关）＝与既有手动刷新行为完全一致：不冷却、不计数、不预算。
    fit_download（切片A，仅自动同步 tick 传 True）：摘要入库后对新活动补 FIT 下载+导入，
    仍受同一日预算/冷却约束（每次 HTTP 尝试计 1）；单活动失败不使同步失败，只记入
    fit_downloads（status='failed'）；401/403 标记连接 invalid 并停止补下载。"""
    now = now or utcnow()
    with store.conn() as conn:
        row = conn.execute('SELECT * FROM garmin_connection WHERE user_id=?', (uid,)).fetchone()
    row = dict(row) if row else None
    if not row:
        raise SyncNotConnected()
    if date.fromisoformat(row['key_expiry']) <= date.today():
        raise SyncConnectionExpired()
    meter = None
    if enforce:
        with store.conn() as conn:
            st = conn.execute('SELECT last_run_at FROM sync_state WHERE user_id=?', (uid,)).fetchone()
        if st and st['last_run_at']:
            if (now - _parse(st['last_run_at'])).total_seconds() < COOLDOWN_SECONDS:
                raise SyncCoolingDown()
        meter = BudgetMeter(store, uid, now=lambda: now)
    try:
        api = make_client(app, row, vault, count_call=meter.consume if meter else None)
        # round5 实证：limit=5 → 200 OK；limit=100 → 500（2026-11-27T19:52Z，单次各一）。
        # 分页拉取（页大小 5，上限 100）：每页独立请求，页满才续页；不隐式翻页。
        rows = []
        _start = 0
        _PAGE = 5
        while True:
            _page = api.list_activities(start=_start, limit=_PAGE)
            rows.extend(_page)
            if run:
                run.received = len(rows)
            if len(_page) < _PAGE or len(rows) >= 100:
                break
            _start += _PAGE
        added = 0
        new_ids = []
        for item in rows:
            if run:
                run.processing = True
            norm = _normalize(row['mode'], item)
            _, created = store.add(uid, norm, app=app)
            added += int(created)
            if run:
                run.processing = False
                run.imported = added
                run.duplicate += int(not created)
            if created:
                new_ids.append(norm['garmin_activity_id'])
    except (GarminError, ValueError, KeyError, TypeError, AttributeError) as exc:
        if run:
            if isinstance(exc, GarminError):
                run.reason = 'authorization' if exc.status in (401, 403) else 'upstream'
            else:
                run.reason = 'format' if run.processing else 'connection'
        # SyncBudgetExhausted 不在此捕获集内，直接上抛给调用方（手动→429，调度→退避至次日）。
        with store.conn() as conn:
            if isinstance(exc, GarminError) and exc.status in (401, 403):
                conn.execute("UPDATE garmin_connection SET status='invalid' WHERE user_id=?", (uid,))
        _upsert_sync_state(store, uid, now.isoformat(), 'error', SYNC_ERROR_SUMMARY)
        raise SyncFailure(SYNC_ERROR_SUMMARY) from None
    fit_results = None
    if fit_download and new_ids and row['mode'] != 'demo' and hasattr(api, 'download_activity_fit'):
        # 延迟导入：garmin_api_fit 依赖本模块（BudgetMeter 等），避免循环导入。
        from .garmin_api_fit import elevation_backfill_on, import_api_fit
        flags = {'track': bool(app.config.get('TRACK_MAP_ENABLED', False)),
                 'facets': bool(app.config.get('FACET_CHARTS_ENABLED', False)),
                 'zones': bool(app.config.get('ZONES_ENABLED', False)),
                 # r25：佳明 API 导入通路共用 LAP_BACKFILL_ENABLED 门取累计爬升（关态 False＝零变化）。
                 'elevation': elevation_backfill_on(app)}
        fit_results = []
        for aid in new_ids:
            try:
                raw = api.download_activity_fit(aid)
            except (GarminError, ValueError, KeyError, TypeError, AttributeError) as exc:
                # SyncBudgetExhausted 不在此捕获集内，直接上抛（调度→退避至次日）。
                if isinstance(exc, GarminError) and exc.status in (401, 403):
                    with store.conn() as conn:
                        conn.execute("UPDATE garmin_connection SET status='invalid' WHERE user_id=?", (uid,))
                    fit_results.append({'activity_id': aid, 'status': 'failed'})
                    break
                fit_results.append({'activity_id': aid, 'status': 'failed'})
                continue
            try:
                status, _reason = import_api_fit(uid, raw, store, flags, garmin_activity_id=aid,
                                                 enrich=True, app=app)
            except Exception:
                status = 'failed'
            fit_results.append({'activity_id': aid, 'status': status})
    _upsert_sync_state(store, uid, now.isoformat(), 'ok', None)
    result: dict = {'added': added, 'received': len(rows)}
    if fit_results is not None:
        result['fit_downloads'] = fit_results
    return result


class AutoSyncScheduler:
    """stdlib 守护线程＋~60s tick；同一连接不并发（每 uid 锁，非阻塞获取）；
    tick 发现到期才执行；执行前再鉴权；失败指数退避；预算耗尽退避至次日。
    仅在旗标开时由 make_garmin_blueprint 启动；测试中用 now_fn 假时钟＋直接 run_tick()。"""

    def __init__(self, app, store, auth, vault, tick_seconds=TICK_SECONDS, now_fn=None):
        self.app = app
        self.store = store
        self.auth = auth
        self.vault = vault
        self.tick_seconds = tick_seconds
        self._now_fn = now_fn or (lambda: datetime.now(timezone.utc))
        self._locks = {}
        self._locks_guard = threading.Lock()
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name='garmin-autosync', daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def _loop(self):
        while not self._stop.wait(self.tick_seconds):
            try:
                self.run_tick()
            except Exception:
                # 不吞细节到日志正文：只记异常类型，绝不出现凭证/坐标
                log.exception('auto-sync tick 失败（异常类型已记录，正文省略）')

    def run_tick(self):
        now = self._now_fn()
        with self.store.conn() as conn:
            uids = [r[0] for r in conn.execute('SELECT user_id FROM garmin_connection')]
        for uid in uids:
            self._process(uid, now)

    def _lock_for(self, uid):
        with self._locks_guard:
            lock = self._locks.get(uid)
            if lock is None:
                lock = self._locks[uid] = threading.Lock()
            return lock

    def _process(self, uid, now):
        with self.store.conn() as conn:
            st = conn.execute('SELECT * FROM sync_state WHERE user_id=?', (uid,)).fetchone()
        st = dict(st) if st else None
        if not st or not st['auto_enabled']:
            return
        if st['backoff_until'] and _parse(st['backoff_until']) > now:
            return
        if st['next_run_at'] and _parse(st['next_run_at']) > now:
            return
        lock = self._lock_for(uid)
        if not lock.acquire(blocking=False):
            return  # 同一连接不并发
        try:
            ok, reason = self._reauth(uid)
            if not ok:
                self._clear_schedule(uid, now, reason)
                return
            try:
                # 切片A：旗开（GARMIN_AUTO_SYNC_ENABLED 且 GARMIN_API_FIT_ENABLED）时对
                # 新活动补 FIT 下载+导入；调度器仅在自动同步旗标开时启动，任一旗标关＝零行为。
                ledger = self.app.config.get('POSE_GARMIN_LEDGER_ENABLED', False)
                result = perform_sync(self.app, self.store, uid, self.vault, enforce=True, now=now,
                                      fit_download=bool(self.app.config.get('GARMIN_API_FIT_ENABLED', False)),
                                      **({'automatic': True} if ledger else {}))
            except SyncBudgetExhausted:
                self._mark_budget_exhausted(uid, now)
                return
            except (SyncNotConnected, SyncConnectionExpired):
                self._clear_schedule(uid, now, '连接不存在或已过期，自动同步已停止')
                return
            except SyncCoolingDown:
                return
            except SyncFailure as exc:
                self._mark_failure(uid, now, exc.summary)
                return
            self._mark_success(uid, now, result)
        finally:
            lock.release()

    def _reauth(self, uid):
        """执行前再鉴权（架构契约）：用户仍 active、连接仍存在且未过期。
        返回 (ok, reason)：reason 为脱敏停止原因（绝不出现凭证/坐标）。"""
        if self.auth is not None:
            user = self.auth.get_user_by_id(uid)
            if user is None or not user.get('active'):
                return False, '账号已删除或已禁用，自动同步已停止'
        with self.store.conn() as conn:
            row = conn.execute('SELECT key_expiry FROM garmin_connection WHERE user_id=?', (uid,)).fetchone()
        if row is None:
            return False, '连接已断开，自动同步已停止'
        if date.fromisoformat(row['key_expiry']) <= date.today():
            return False, '连接已过期，自动同步已停止'
        return True, None

    def _mark_success(self, uid, now, result):
        with self.store.conn() as conn:
            st = conn.execute('SELECT interval_hours FROM sync_state WHERE user_id=?', (uid,)).fetchone()
            interval = st['interval_hours'] if st else DEFAULT_INTERVAL_HOURS
            next_at = (now + timedelta(hours=interval)).isoformat()
            conn.execute('UPDATE sync_state SET last_success_at=?, fail_streak=0, backoff_until=NULL, '
                         'next_run_at=? WHERE user_id=?', (now.isoformat(), next_at, uid))
        log.info('auto-sync ok uid=%s added=%s received=%s next=%s',
                 uid, result['added'], result['received'], next_at)

    def _mark_failure(self, uid, now, summary):
        with self.store.conn() as conn:
            st = conn.execute('SELECT fail_streak FROM sync_state WHERE user_id=?', (uid,)).fetchone()
            streak = (st['fail_streak'] if st else 0) + 1
            delay = min(BACKOFF_BASE_SECONDS * (2 ** (streak - 1)), BACKOFF_CAP_SECONDS)
            conn.execute('UPDATE sync_state SET last_error_at=?, error_summary=?, fail_streak=?, '
                         'backoff_until=?, next_run_at=NULL WHERE user_id=?',
                         (now.isoformat(), summary[:500], streak,
                          (now + timedelta(seconds=delay)).isoformat(), uid))
        log.warning('auto-sync failed uid=%s streak=%s backoff=%ss（摘要已脱敏）', uid, streak, delay)

    def _mark_budget_exhausted(self, uid, now):
        # 预算耗尽→退避至次日（UTC 00:05），不硬刷
        nxt = (now.astimezone(timezone.utc) + timedelta(days=1)).replace(
            hour=0, minute=5, second=0, microsecond=0)
        with self.store.conn() as conn:
            conn.execute('UPDATE sync_state SET last_error_at=?, error_summary=?, backoff_until=?, '
                         'next_run_at=NULL WHERE user_id=?',
                         (now.isoformat(), BUDGET_SUMMARY, nxt.isoformat(), uid))
        log.info('auto-sync budget exhausted uid=%s backoff_to=%s', uid, nxt.isoformat())

    def _clear_schedule(self, uid, now, reason):
        with self.store.conn() as conn:
            conn.execute('UPDATE sync_state SET auto_enabled=0, next_run_at=NULL, backoff_until=NULL, '
                         'last_error_at=?, error_summary=? WHERE user_id=?',
                         (now.isoformat(), reason, uid))
        log.info('auto-sync cleared uid=%s reason=%s', uid, reason)
