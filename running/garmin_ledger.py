"""每次增量执行按摘要候选记账；可选 FIT 丰富步骤不重复计活动。"""
from dataclasses import dataclass, field
from pathlib import Path

from flask import Response

from .garmin_sync import BUDGET_SUMMARY, DAILY_BUDGET, _parse, utcnow
from .running_store import RunningStore


@dataclass
class SyncRun:
    store: RunningStore
    uid: int
    automatic: bool
    started_at: str = field(default_factory=lambda: utcnow().isoformat())
    received: int = 0
    imported: int = 0
    duplicate: int = 0
    processing: bool = False
    reason: str = ''

    def finish(self, category):
        # 分页中断：已取未处理均 skipped；单行中断：当前行 failed，其余 skipped。
        failed = int(self.processing)
        skipped = self.received - self.imported - self.duplicate - failed
        with self.store.conn() as conn:
            # 运行中断开连接/删号时不能复活记录。
            conn.execute('''INSERT INTO garmin_sync_runs
                (user_id,trigger_kind,started_at,finished_at,received,imported,
                 duplicate,skipped,failed,status,error_category)
                SELECT user_id,?,?,?,?,?,?,?,?,?,? FROM garmin_connection WHERE user_id=?''',
                         ('auto' if self.automatic else 'manual', self.started_at, utcnow().isoformat(),
                          self.received, self.imported, self.duplicate, skipped, failed,
                          'error' if category else 'ok', category, self.uid))


def ledger_view(store, uid, auto):
    with store.conn() as conn:
        latest = conn.execute('''SELECT trigger_kind,started_at,finished_at,received,imported,
            duplicate,skipped,failed,status,error_category FROM garmin_sync_runs
            WHERE user_id=? ORDER BY id DESC LIMIT 1''', (uid,)).fetchone()
        def last(status):
            return conn.execute('''SELECT finished_at,error_category FROM garmin_sync_runs
                WHERE user_id=? AND status=? ORDER BY id DESC LIMIT 1''', (uid, status)).fetchone()
        ok, error = last('ok'), last('error')
    state = auto or {}
    today = utcnow().date().isoformat()
    used = state.get('budget_used', 0) if state.get('budget_day') == today else 0
    success_at = state.get('last_success_at')
    error_at = state.get('last_error_at')
    reason = 'budget' if state.get('error_summary') == BUDGET_SUMMARY else 'sync'
    if ok and (not success_at or _parse(ok[0]) >= _parse(success_at)):
        success_at = ok[0]
    if error and (not error_at or _parse(error[0]) >= _parse(error_at)):
        error_at, reason = error
    return dict(latest=dict(latest) if latest else None, last_success_at=success_at,
                last_error_at=error_at, error_category=reason if error_at else None,
                budget_day=today, budget_remaining=max(0, DAILY_BUDGET - used) if auto else None)


def register_page(app):
    # 只在开态组合静态面板；页面无用户数据，私有数据只来自已鉴权的状态接口。
    @app.get('/garmin.html')
    def garmin_ledger_page():
        page = (Path(app.static_folder) / 'garmin.html').read_text(encoding='utf-8')
        panel = Path(__file__).with_name('garmin_ledger.html').read_text(encoding='utf-8')
        return Response(page.replace('</body>', panel + '</body>'), headers={'Cache-Control': 'no-store'})
