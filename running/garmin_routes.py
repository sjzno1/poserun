"""Explicit live opt-in, isolated demo data, encrypted connection and manual sync.
P3 自动同步：旗标 GARMIN_AUTO_SYNC_ENABLED（默认关＝零行为变化）门控
GET/PUT /auto-sync 与调度线程；手动/自动共用 perform_sync 链路（预算/冷却/幂等）。"""
import os
from datetime import date, datetime, timedelta, timezone
from flask import Blueprint, g, jsonify, request
from .garmin_client import GarminClient, DemoGarminClient, GarminError, clean_activity_id, validate_key
from .garmin_sync import (
    AUTO_SYNC_INTERVALS, DEFAULT_INTERVAL_HOURS, auto_sync_view, perform_sync,
    SyncBudgetExhausted, SyncCoolingDown, SyncConnectionExpired, SyncFailure, SyncNotConnected,
)
from .garmin_api_fit import perform_fit_download
from .key_vault import KeyVault

ENDPOINT_NOTICE = '端点待真实 key 实测；Personal API 仅个人非商业只读使用。'


def make_garmin_blueprint(app, store, data_dir):
    bp=Blueprint('running_garmin',__name__,url_prefix='/api/running/garmin')
    vault=KeyVault(data_dir, use_keyring=app.config.get('GARMIN_USE_KEYRING',True))
    app.extensions['running_garmin_vault']=vault

    def connection(uid):
        with store.conn() as conn:
            row=conn.execute('SELECT * FROM garmin_connection WHERE user_id=?',(uid,)).fetchone()
        return dict(row) if row else None

    def auto_sync_flag():
        return bool(app.config.get('GARMIN_AUTO_SYNC_ENABLED', False))

    def api_fit_flag():
        return bool(app.config.get('GARMIN_API_FIT_ENABLED', False))

    def client(row, key=None):
        if row['mode']=='demo': return DemoGarminClient()
        if not app.config.get('GARMIN_LIVE_ENABLED',False):
            raise ValueError('真实连接未启用；端点待真实 key 实测')
        factory=app.config.get('GARMIN_CLIENT_FACTORY',GarminClient)
        return factory(key if key is not None else vault.decrypt(row['key_encrypted']))

    @bp.before_request
    def require_login():
        if not getattr(g,'current_user',None):
            return jsonify(error='请先登录'),401

    @bp.after_request
    def private(response):
        response.headers['Cache-Control']='no-store'
        return response

    @bp.get('')
    def status():
        uid=g.current_user['id']
        row=connection(uid)
        if not row:
            payload=dict(status='disconnected',notice=ENDPOINT_NOTICE)
            if auto_sync_flag():
                payload['auto_sync']=None
            return jsonify(payload)
        days=(date.fromisoformat(row['key_expiry'])-date.today()).days
        with store.conn() as conn:
            sync=conn.execute('SELECT last_run_at,status,error FROM sync_state WHERE user_id=?',(uid,)).fetchone()
        payload=dict(status='expired' if days<=0 else row['status'],mode=row['mode'],
                     expiry=row['key_expiry'],days_remaining=max(days,0),renewal_due=days<=30,
                     sync=dict(sync) if sync else None,notice=ENDPOINT_NOTICE)
        if auto_sync_flag():
            payload['auto_sync']=auto_sync_view(store,uid)
        return jsonify(payload)

    @bp.post('/connect')
    def connect():
        data=request.get_json(silent=True)
        if not isinstance(data,dict): return jsonify(error='需要 JSON 对象'),400
        try:
            expiry=date.fromisoformat(data.get('expiry',''))
            if not date.today()<expiry<=date.today()+timedelta(days=365):
                raise ValueError()
        except (TypeError,ValueError):
            return jsonify(error='有效期须为未来日期且不超过 365 天（由用户声明，未核验）'),400
        mode=data.get('mode','live')
        if mode not in ('demo','live'): return jsonify(error='未知模式'),400
        if mode=='demo' and data.get('key'):
            return jsonify(error='演示模式不接受真实 key'),400
        if mode=='live':
            try: key=validate_key(data.get('key'))
            except ValueError as exc: return jsonify(error=str(exc)),400
            if not app.config.get('GARMIN_LIVE_ENABLED',False):
                return jsonify(error='真实连接默认关闭；端点待真实 key 实测'),409
        else: key=None
        row=dict(mode=mode,key_expiry=expiry.isoformat())
        try:
            client(row,key).test_key()
            encrypted=vault.encrypt(key) if mode=='live' else ''
        except GarminError:
            return jsonify(error='佳明测试失败；连接未保存，凭证和响应已隐藏'),502
        except (ValueError,OSError):
            return jsonify(error='钥匙库不可用；连接未保存'),503
        with store.conn() as conn:
            conn.execute('INSERT INTO garmin_connection VALUES (?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET key_encrypted=excluded.key_encrypted,key_expiry=excluded.key_expiry,mode=excluded.mode,status=excluded.status',
                         (g.current_user['id'],encrypted,expiry.isoformat(),mode,'demo' if mode=='demo' else 'active'))
            conn.execute('DELETE FROM sync_state WHERE user_id=?',(g.current_user['id'],))
        return jsonify(success=True,mode=mode,vault_backend=vault.backend,notice=ENDPOINT_NOTICE)

    @bp.delete('')
    def disconnect():
        with store.conn() as conn:
            conn.execute('DELETE FROM garmin_connection WHERE user_id=?',(g.current_user['id'],))
            conn.execute('DELETE FROM sync_state WHERE user_id=?',(g.current_user['id'],))
        return jsonify(success=True,notice='连接与同步状态已删除；已导入活动保留。')

    @bp.post('/sync')
    def sync():
        uid=g.current_user['id']
        # 手动与自动同一链路：旗标开时共用冷却与日预算（每次 HTTP 尝试计 1），旗标关＝行为不变。
        try:
            result=perform_sync(app,store,uid,vault,enforce=auto_sync_flag())
        except SyncNotConnected:
            return jsonify(error='尚未连接'),409
        except SyncConnectionExpired:
            return jsonify(error='连接已过期，请续期'),409
        except SyncCoolingDown:
            return jsonify(error='同步冷却中，请稍后再试'),429
        except SyncBudgetExhausted:
            return jsonify(error='今日佳明调用预算已用尽（100 次/天），请明天再试'),429
        except SyncFailure:
            return jsonify(error='同步失败；上游结构或连接待核验，未输出敏感错误'),502
        return jsonify(added=result['added'],received=result['received'],limit=100,
                       notice='仅刷新最近 100 条；历史请导入 FIT。'+ENDPOINT_NOTICE)

    @bp.post('/fit-download')
    def fit_download():
        """切片A：经 API 下载单个活动原始 FIT＋导入（旗标门控，关＝404＝零行为变化）。
        与同步共用冷却与日预算账本（每次 HTTP 尝试计 1，enforce 恒 True）；
        成功行 source 标 'garmin_api'；去重键不变（garmin_activity_id/file_sha256）。"""
        if not api_fit_flag():
            return jsonify(error='FIT 下载未开启'), 404
        uid = g.current_user['id']
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or not data:
            return jsonify(error='需要 JSON 对象'), 400
        try:
            aid = clean_activity_id(data.get('activity_id'))
        except ValueError:
            return jsonify(error='activity_id 须为正整数'), 400
        flags = {'track': bool(app.config.get('TRACK_MAP_ENABLED', False)),
                 'facets': bool(app.config.get('FACET_CHARTS_ENABLED', False)),
                 'zones': bool(app.config.get('ZONES_ENABLED', False))}
        try:
            result = perform_fit_download(app, store, uid, vault, aid, enforce=True, flags=flags)
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        except SyncNotConnected:
            return jsonify(error='尚未连接'), 409
        except SyncConnectionExpired:
            return jsonify(error='连接已过期，请续期'), 409
        except SyncCoolingDown:
            return jsonify(error='同步冷却中，请稍后再试'), 429
        except SyncBudgetExhausted:
            return jsonify(error='今日佳明调用预算已用尽（100 次/天），请明天再试'), 429
        except SyncFailure:
            return jsonify(error='FIT 下载失败；上游结构或连接待核验，未输出敏感错误'), 502
        code = 201 if result['status'] == 'imported' else 200
        return jsonify(status=result['status'], reason=result['reason'], notice=ENDPOINT_NOTICE), code

    @bp.get('/auto-sync')
    def auto_sync_get():
        if not auto_sync_flag():
            return jsonify(error='自动同步未开启'),404
        uid=g.current_user['id']
        if not connection(uid):
            return jsonify(error='尚未连接'),409
        return jsonify(auto_sync=auto_sync_view(store,uid))

    @bp.put('/auto-sync')
    def auto_sync_put():
        if not auto_sync_flag():
            return jsonify(error='自动同步未开启'),404
        uid=g.current_user['id']
        if not connection(uid):
            return jsonify(error='尚未连接'),409
        data=request.get_json(silent=True)
        if not isinstance(data,dict) or not data:
            return jsonify(error='需要 JSON 对象'),400
        enabled=None
        interval=None
        if 'auto_enabled' in data:
            if not isinstance(data['auto_enabled'],bool):
                return jsonify(error='auto_enabled 须为布尔值'),400
            enabled=data['auto_enabled']
        if 'interval_hours' in data:
            v=data['interval_hours']
            if isinstance(v,bool) or not isinstance(v,int) or v not in AUTO_SYNC_INTERVALS:
                return jsonify(error='同步间隔须为 1/3/6/12/24 小时'),400
            interval=v
        with store.conn() as conn:
            st=conn.execute('SELECT auto_enabled,interval_hours FROM sync_state WHERE user_id=?',(uid,)).fetchone()
            has_row=st is not None
            cur_enabled=bool(st['auto_enabled']) if st else False
            cur_interval=st['interval_hours'] if st else DEFAULT_INTERVAL_HOURS
        new_enabled=enabled if enabled is not None else cur_enabled
        new_interval=interval if interval is not None else cur_interval
        now=datetime.now(timezone.utc)
        with store.conn() as conn:
            if new_enabled:
                # 启用：首次同步在下一个间隔之后（不立即发起网络调用）
                next_at=(now+timedelta(hours=new_interval)).isoformat()
                conn.execute('INSERT INTO sync_state (user_id,auto_enabled,interval_hours,next_run_at,backoff_until) '
                             'VALUES (?,?,?, ?,NULL) ON CONFLICT(user_id) DO UPDATE SET auto_enabled=excluded.auto_enabled, '
                             'interval_hours=excluded.interval_hours, next_run_at=excluded.next_run_at, backoff_until=NULL',
                             (uid,1,new_interval,next_at))
            elif has_row:
                # 关闭：清排程；默认关且无同步记录时不建空行（状态端点形状不变）
                conn.execute('UPDATE sync_state SET auto_enabled=0, interval_hours=?, next_run_at=NULL, backoff_until=NULL '
                             'WHERE user_id=?',(new_interval,uid))
        return jsonify(success=True,auto_sync=auto_sync_view(store,uid))

    if auto_sync_flag():
        # 旗标开才启动调度线程（daemon，~60s tick，不阻塞 app 启动）；关＝零行为变化。
        from .garmin_sync import AutoSyncScheduler
        auth=app.extensions.get('poserun_auth')
        scheduler=AutoSyncScheduler(app,store,auth,vault)
        scheduler.start()
        app.extensions['running_autosync']=scheduler

    return bp
