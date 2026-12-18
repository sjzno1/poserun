"""Running management extension. AGPL-3.0; no pose/model imports."""
import os
from jinja2 import Environment, FileSystemLoader
from pathlib import Path
from flask import request, abort, send_file
from .running_store import RunningStore
from .module_settings import ModulePreferences, module_enabled
from .page_preferences import bind_page_preferences
from . import running_store as _rs
from . import track_import as _ti
from .routes import make_blueprint
from .coach_rules import WEEKLY, coach_rules_on

# 删号硬删顺序：先引用侧、后被引用侧（PRAGMA foreign_key_list 全表 FK 图审计，
# tests/running/test_delete_account.py::test_deletion_order_is_fk_safe_and_complete 守护）。
# laps→activities 曾遗漏（28e7af1 前删号 500 根因），gear_activity→(activities,gear)、
# gear_default→gear、journal_revisions→journal 为链式引用。
DELETION_ORDER = ('gear_activity', 'gear_default', 'journal_revisions', 'laps',
                  'activity_tracks', 'activity_metrics', 'saved_routes', 'zone_thresholds',
                  'training_plan', 'garmin_import_jobs', 'video_asset', 'nutrition_pref',
                  'health_shards', 'advice_ack',
                  'activities', 'activity_revisions', 'gear', 'journal',
                  'garmin_sync_runs', 'garmin_connection', 'sync_state')


def register_running(app, data_dir='data', limiter=None):
    store = RunningStore(Path(data_dir) / 'running.db')
    app.extensions['running_store'] = store
    preferences = ModulePreferences(app.extensions.get('profile_preferences_path', Path(data_dir) / 'profiles.db'))
    app.extensions['module_preferences'] = preferences
    # 字段级加密旗标：从环境变量同步到模块级变量，供 RunningStore 实例方法在调用时读取。
    _rs.FIELD_ENCRYPTION_ENABLED = app.config.setdefault(
        'FIELD_ENCRYPTION_ENABLED', os.environ.get('FIELD_ENCRYPTION_ENABLED') == '1')
    _rs.FIELD_ENCRYPTION_USE_KEYRING = app.config.setdefault(
        'FIELD_ENCRYPTION_USE_KEYRING', os.environ.get('FIELD_ENCRYPTION_USE_KEYRING', '1') == '1')
    app.config.setdefault('WEEKLY_REPORT_ENABLED', os.environ.get('WEEKLY_REPORT_ENABLED') == '1')
    app.config.setdefault('MANUAL_ENTRY_ENABLED', os.environ.get('MANUAL_ENTRY_ENABLED') == '1')
    app.config.setdefault('GEAR_ENABLED', os.environ.get('GEAR_ENABLED') == '1')
    app.config.setdefault('TRAINING_STATS_ENABLED', os.environ.get('TRAINING_STATS_ENABLED') == '1')
    app.config.setdefault('STATS_PAIRED_PACE_ENABLED', os.environ.get('STATS_PAIRED_PACE_ENABLED') == '1')
    app.config.setdefault('TRACK_MAP_ENABLED', os.environ.get('TRACK_MAP_ENABLED') == '1')
    app.config.setdefault('SAVED_ROUTES_ENABLED', os.environ.get('SAVED_ROUTES_ENABLED') == '1')
    app.config.setdefault('EXPORT_ENABLED', os.environ.get('EXPORT_ENABLED') == '1')
    app.config.setdefault('SHARE_CARD_ENABLED', os.environ.get('SHARE_CARD_ENABLED') == '1')
    app.config.setdefault('LOAD_ENABLED', os.environ.get('LOAD_ENABLED') == '1')
    app.config.setdefault('FACET_CHARTS_ENABLED', os.environ.get('FACET_CHARTS_ENABLED') == '1')
    app.config.setdefault('ZONES_ENABLED', os.environ.get('ZONES_ENABLED') == '1')
    # P3 自动同步切片：佳明后台自动同步（stdlib 调度线程），默认关＝零行为变化。
    app.config.setdefault('GARMIN_AUTO_SYNC_ENABLED', os.environ.get('GARMIN_AUTO_SYNC_ENABLED') == '1')
    # 切片A：佳明 API FIT 下载（端点旗标门控，默认关＝404＋零行为变化；预算/冷却走既有 per-user 账本）。
    app.config.setdefault('GARMIN_API_FIT_ENABLED', os.environ.get('GARMIN_API_FIT_ENABLED') == '1')
    # 切片B：subtype 历史回填＋列表筛选（旗标门控，默认关＝端点404＋UI隐藏＋列表API忽略参数，零行为变化）。
    app.config.setdefault('SUBTYPE_BACKFILL_ENABLED', os.environ.get('SUBTYPE_BACKFILL_ENABLED') == '1')
    # 切片C：健康分片（旗标门控，默认关＝读/拉取端点404＋UI卡片隐藏，零行为变化）。
    app.config.setdefault('GARMIN_HEALTH_SHARDS_ENABLED', os.environ.get('GARMIN_HEALTH_SHARDS_ENABLED') == '1')
    # P3 缺口批切片⑦：规则模板训练建议（确定性纯规则，无模型/无 LLM），默认关。
    app.config.setdefault('TRAINING_ADVICE_ENABLED', os.environ.get('TRAINING_ADVICE_ENABLED') == '1')
    # r42c：训练建议逐条「采纳/忽略/撤销」状态（唯一取值点 training_advice.advice_ack_on，
    # 仿 coach_rules_on；启动旗标，同 app.py C.4 口径）。默认关＝零行为变化：/advice/ack 路由
    # 不注册（该路径响应与基线逐字节一致，含方法失配默认面）、建议响应不新增任何键、
    # 页面不渲染入口。
    # advice_ack 表的 schema v19 迁移不受本旗标控制（升级无条件、功能行为有条件）。
    app.config.setdefault('TRAINING_ADVICE_ACK_ENABLED',
                          os.environ.get('TRAINING_ADVICE_ACK_ENABLED') == '1')
    # P3 缺口批切片⑨：可调整训练计划草案（确定性纯规则，复用负荷/周统计），默认关＝零行为变化。
    app.config.setdefault('TRAINING_PLAN_ENABLED', os.environ.get('TRAINING_PLAN_ENABLED') == '1')
    # P3 缺口批切片⑩：佳明数据导出 ZIP 全量导入（含 GPS），默认关＝零行为变化。
    app.config.setdefault('GARMIN_ZIP_IMPORT_ENABLED', os.environ.get('GARMIN_ZIP_IMPORT_ENABLED') == '1')
    # r40：CRC 不符 FIT 的显式容错重导（ZIP 后台导入任务内，判据见 garmin_zip_import.py 注释块）。
    # 默认关＝CRC 拒绝口径与基线逐字节相同；env 值严格 '1' 才开，开时仍四关全过才入库＋可见标记。
    app.config.setdefault('FIT_CRC_TOLERANT_IMPORT_ENABLED',
                          os.environ.get('FIT_CRC_TOLERANT_IMPORT_ENABLED') == '1')
    # 实例急停由启动环境决定，不能从 owner 设置解除。
    app.config['POSE_AI_DISABLED'] = os.environ.get('POSE_AI_DISABLED') == '1'
    # P3 缺口批切片⑧：入门动作视频库（只读零拷贝、授权元数据、到期自动下架），默认关＝零行为变化。
    app.config.setdefault('VIDEO_LIBRARY_ENABLED', os.environ.get('VIDEO_LIBRARY_ENABLED') == '1')
    # P3 缺口批切片⑨（营养）：长跑补给与饮水卡（确定性规则内容＋本人偏好过滤），默认关＝零行为变化。
    app.config.setdefault('NUTRITION_ENABLED', os.environ.get('NUTRITION_ENABLED') == '1')
    app.config.setdefault('NUTRITION_COMPATIBLE_SWAPS_ENABLED', os.environ.get('NUTRITION_COMPATIBLE_SWAPS_ENABLED') == '1')
    # 字段级加密：journal.private_notes 静态加密（复用 key_vault.py Fernet 信封），默认关＝零行为变化。
    app.config.setdefault('FIELD_ENCRYPTION_ENABLED', os.environ.get('FIELD_ENCRYPTION_ENABLED') == '1')
    # C.1 字段级并发合并（journal 单表垂直切片）：默认关＝旧行为逐字节零变化
    # （base_revision 忽略、409 分支不触发、不写 field_stamps_json、前端不合并）。
    # 与字段加密同一手法：环境变量同步到 running_store 模块级变量，供实例方法调用时读取。
    _rs.JOURNAL_FIELD_MERGE_ENABLED = app.config.setdefault(
        'JOURNAL_FIELD_MERGE_ENABLED', os.environ.get('JOURNAL_FIELD_MERGE_ENABLED') == '1')
    # C.2 字段级并发合并扩展至装备（gear 表）：默认关＝gear 端点逐字节零变化
    # （base_revision 忽略、409 分支不触发、不写 gear 新列、前端不合并）。接线手法照 JOURNAL。
    _rs.GEAR_FIELD_MERGE_ENABLED = app.config.setdefault(
        'GEAR_FIELD_MERGE_ENABLED', os.environ.get('GEAR_FIELD_MERGE_ENABLED') == '1')
    # C.3 字段级并发合并收尾至活动表（activities）：默认关＝活动端点逐字节零变化
    # （base_revision 忽略、409 分支不触发、不写 activities.field_stamps_json、前端不合并）。
    # 接线手法照 JOURNAL/GEAR：独立旗标、三表互不牵连；乐观锁基线复用既有 activities.revision。
    _rs.ACTIVITY_FIELD_MERGE_ENABLED = app.config.setdefault(
        'ACTIVITY_FIELD_MERGE_ENABLED', os.environ.get('ACTIVITY_FIELD_MERGE_ENABLED') == '1')
    # r22 逐圈（laps）数据通路：FIT Lap 消息提取开关，独立旗标、默认关＝零行为变化
    # （关态连 Lap 消息都不扫，parse_upload 调用序列与基线逐字相同）。
    # 接线手法照 C 系列：env → config.setdefault → 模块级变量（单一事实来源）。
    _ti.LAPS_IMPORT_ENABLED = app.config.setdefault(
        'LAPS_IMPORT_ENABLED', os.environ.get('LAPS_IMPORT_ENABLED') == '1')
    # r23 历史圈数补采：批量重下 FIT 补缺圈（独立旗标、默认关＝端点 404＋佳明页零节点，零行为变化）。
    # 接线手法照 r20-r22：env → app.config.setdefault（关态既有路径一字不动）。
    app.config.setdefault('LAP_BACKFILL_ENABLED', os.environ.get('LAP_BACKFILL_ENABLED') == '1')
    # r27 逐圈「无位移圈」治理：LAP_HYGIENE_ENABLED 门控，默认关＝详情响应无 lap_hygiene 键、
    # UI 零新增节点（关态逐字节零变化）。阈值默认 20m/200m，config 可覆盖。
    app.config.setdefault('LAP_HYGIENE_ENABLED', os.environ.get('LAP_HYGIENE_ENABLED') == '1')
    app.config.setdefault('LAP_HYGIENE_STATIONARY_MAX_M',
                          float(os.environ.get('LAP_HYGIENE_STATIONARY_MAX_M', '20.0')))
    app.config.setdefault('LAP_HYGIENE_SHORT_MAX_M',
                          float(os.environ.get('LAP_HYGIENE_SHORT_MAX_M', '200.0')))
    # r30 页面 owner 提示 cookie：PAGE_PREF_OWNER_HINT_ENABLED 门控，默认关＝不注册
    # before/after_request 钩子，/api/* 全链路零 Set-Cookie（关态响应头与基线逐字节一致）。
    # 开态 cookie 值改为不透明 HMAC 句柄（不可解出 user id），secure=True 恒定。
    app.config.setdefault('PAGE_PREF_OWNER_HINT_ENABLED', os.environ.get('PAGE_PREF_OWNER_HINT_ENABLED') == '1')
    # 媒体根目录：默认指向应用内合成夹具目录（开发）；生产部署另行配置只读挂载真实素材。
    app.config.setdefault('VIDEO_LIBRARY_ROOT', os.environ.get('VIDEO_LIBRARY_ROOT') or
                          str(Path(__file__).resolve().parent / 'video_fixtures'))
    app.config.setdefault('GARMIN_ZIP_MAX_BYTES', int(os.environ.get('GARMIN_ZIP_MAX_BYTES', str(200 * 1024 * 1024))))
    # 训练完成事件外推 webhook（openGym 借鉴 B 切片）：默认关＝完全不调用（零行为变化）。
    # 仅管理员环境配置；端点策略见 running/webhook.py（仅 RFC1918 数字 IP 字面量，
    # http/https 均须 WEBHOOK_ALLOW_LAN=1，http.client 直连不走代理不跟随重定向）。
    app.config.setdefault('WEBHOOK_ENABLED', os.environ.get('WEBHOOK_ENABLED') == '1')
    app.config.setdefault('WEBHOOK_ENDPOINT', os.environ.get('WEBHOOK_ENDPOINT'))
    app.config.setdefault('WEBHOOK_SECRET', os.environ.get('WEBHOOK_SECRET'))
    # 超时解析容错：非法/非正数 → 默认 5s（默认关时不得报错污染日志）。
    _wh_timeout = '5'
    try:
        _wh_timeout = float(os.environ.get('WEBHOOK_TIMEOUT_S', '5'))
        if _wh_timeout <= 0:
            _wh_timeout = 5.0
    except ValueError:
        _wh_timeout = 5.0
    app.config.setdefault('WEBHOOK_TIMEOUT_S', _wh_timeout)
    app.config.setdefault('WEBHOOK_ALLOW_LAN', os.environ.get('WEBHOOK_ALLOW_LAN') == '1')
    # 启动自检（2026-12-07 断链两月静默事故）：配置生效时后台一次性 TCP 建连，
    # 端点宕/配置错在启动日志与 stats 里留痕；旗标关＝零调用零行为（与投递同纪律）。
    from running import webhook as _wh_mod
    # 无条件落一次真值（含关态）：skip_missing_app 靠它区分「配置关闭」与「上下文丢失」，
    # 若只在开态赋值，关态会沿用上一个 app 的残留值。
    _wh_mod.note_app(app)
    if app.config.get('WEBHOOK_ENABLED'):
        _wh_mod.startup_check(app)
    if app.config['GARMIN_ZIP_IMPORT_ENABLED']:
        # 旗标开：请求体上限须容纳导出 ZIP（默认 200MB；生产与 Caddy request_body 协调）。
        # 旗标关：不触碰 MAX_CONTENT_LENGTH（零行为变化）。
        app.config['MAX_CONTENT_LENGTH'] = max(app.config.get('MAX_CONTENT_LENGTH') or 0,
                                               app.config['GARMIN_ZIP_MAX_BYTES'] + 1024 * 1024)

    @app.get('/weekly-report')
    def weekly_page():
        if not app.config['WEEKLY_REPORT_ENABLED']:
            abort(404)
        return send_file(Path(__file__).with_name('weekly-report.html'))

    @app.get('/manual-entry')
    def manual_entry_page():
        if not app.config['MANUAL_ENTRY_ENABLED']:
            abort(404)
        return send_file(Path(__file__).with_name('manual-entry.html'))

    @app.get('/gear')
    def gear_page():
        if not app.config['GEAR_ENABLED']:
            abort(404)
        return send_file(Path(__file__).with_name('gear.html'))

    @app.get('/journal')
    def journal_page():
        if not app.config['GEAR_ENABLED']:
            abort(404)
        return send_file(Path(__file__).with_name('journal.html'))

    @app.get('/training-stats')
    def training_stats_page():
        if not app.config['TRAINING_STATS_ENABLED']:
            abort(404)
        return send_file(Path(__file__).with_name('training-stats.html'))

    @app.get('/activity-track')
    def activity_track_page():
        if not module_enabled('track'):
            abort(404)
        return send_file(Path(__file__).with_name('activity-track.html'))

    @app.get('/saved-routes')
    def saved_routes_page():
        if not module_enabled('track', 'SAVED_ROUTES_ENABLED'):
            abort(404)
        return send_file(Path(__file__).with_name('saved-routes.html'))

    @app.get('/training-load')
    def training_load_page():
        if not app.config['LOAD_ENABLED']:
            abort(404)
        return send_file(Path(__file__).with_name('load.html'))

    pages = Environment(loader=FileSystemLoader(Path(__file__).parent), autoescape=True, keep_trailing_newline=True)

    @app.get('/activity-facets')
    def activity_facets_page():
        if not app.config['FACET_CHARTS_ENABLED']:
            abort(404)
        return pages.get_template('activity-facets.html').render(show_link=module_enabled('track'))

    @app.get('/activity-zones')
    def activity_zones_page():
        if not module_enabled('zones'):
            abort(404)
        return send_file(Path(__file__).with_name('activity-zones.html'))

    @app.get('/training-advice')
    def training_advice_page():
        # P3 缺口批切片⑦ UI 层：规则模板训练建议页（默认关 → 404 回退）。
        # C.2 急停：POSE_AI_DISABLED 优先于一切旗标（急停时入口不渲染＋路由拒绝）。
        if app.config['POSE_AI_DISABLED'] or not app.config['TRAINING_ADVICE_ENABLED']:
            abort(404)
        from .training_advice import advice_ack_on
        return pages.get_template('training-advice.html').render(show_link=module_enabled('zones'),
            coach=coach_rules_on(app), default_pct=WEEKLY['default'],
            ack=(not app.config['POSE_AI_DISABLED']) and advice_ack_on(app))

    @app.get('/videos')
    def videos_page():
        # P3 缺口批切片⑧ UI 层：入门动作视频库页（默认关 → 404 回退）。
        # C.3 模块开关：页面路由仅检查 env 旗标（g.current_user 未注入，
        # 无法检查 owner 偏好）；owner 关闭时 API 404 → 浏览器端 JS
        # 在 API 404 后渲染明确不可用提示（非空壳）。
        if not app.config['VIDEO_LIBRARY_ENABLED']:
            abort(404)
        return send_file(Path(__file__).resolve().parent.parent / 'static' / 'videos.html')

    @app.get('/nutrition')
    def nutrition_page():
        # P3 缺口批切片⑨（营养）UI 层：长跑补给与饮水卡页（默认关 → 404 回退）。
        # C.3 模块开关：页面路由仅检查 env 旗标（g.current_user 未注入，
        # 无法检查 owner 偏好）；owner 关闭时 API 404 → 浏览器端 JS
        # 在 API 404 后渲染明确不可用提示（非空壳）。
        if not app.config['NUTRITION_ENABLED']:
            abort(404)
        return send_file(Path(__file__).resolve().parent.parent / 'static' / 'nutrition.html')

    @app.after_request
    def private_response(response):
        if request.path.startswith('/api/') or request.path in ('/weekly-report', '/manual-entry', '/gear', '/journal', '/training-stats', '/activity-track', '/saved-routes', '/training-load', '/activity-facets', '/activity-zones', '/training-advice', '/videos', '/nutrition'):
            response.headers['Cache-Control'] = 'private, no-store'
        return response

    from .training_advice import advice_ack_on as _ack_on
    bp = make_blueprint(store, ack_enabled=_ack_on(app))
    if limiter is not None:
        limiter.limit('60 per minute')(bp)
    app.register_blueprint(bp)
    from .gear_routes import make_gear_blueprint
    gear_bp = make_gear_blueprint(store)
    if limiter is not None:
        limiter.limit('60 per minute')(gear_bp)
    app.register_blueprint(gear_bp)
    from .saved_routes import make_saved_routes_blueprint
    routes_bp = make_saved_routes_blueprint(store)
    if limiter is not None:
        limiter.limit('60 per minute')(routes_bp)
    app.register_blueprint(routes_bp)
    from .garmin_routes import make_garmin_blueprint
    garmin_bp = make_garmin_blueprint(app, store, data_dir)
    if limiter is not None:
        limiter.limit('10 per minute')(garmin_bp)
    app.register_blueprint(garmin_bp)
    from . import dida_sync
    dida_sync.setup(app, store, data_dir, limiter)
    auth = app.extensions.get('poserun_auth')
    if auth is not None:
        if app.config.get('PAGE_PREF_OWNER_HINT_ENABLED'):
            bind_page_preferences(app, auth)
        original_delete = auth.delete_user

        def delete_with_running(uid):
            error = original_delete(uid)
            if error is None:
                preferences.purge(uid)
                with store.conn() as conn:
                    dida_sync.purge(conn, uid)
                    # DELETION_ORDER 先删引用侧再删被引用侧，foreign_keys=ON 下不违约。
                    for table in DELETION_ORDER:
                        conn.execute('DELETE FROM '+table+' WHERE user_id=?', (uid,))
            return error
        auth.delete_user = delete_with_running
    return store
