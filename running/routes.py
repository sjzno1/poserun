"""Additive routes; no dependency on the video inference stack. AGPL-3.0

C.3 字段级并发合并收尾至活动表：PATCH /activities/<id>（手工更正）与 DELETE /activities/<id>
在 ACTIVITY_FIELD_MERGE_ENABLED 开时接受 base_revision 乐观锁基线，冲突 → 409＋服务器现值
全字段＋逐字段时间戳＋墓碑，非法基线 → 400；旗标关（默认）＝两枚端点与基线逐字节一致。
解析与 409 组装复用 running/merge_protocol.py（journal/gear/activities 单一实现源）；
版本历史仍由既有 /activities/<id>/revisions（activity_revisions）承载。
"""
import os
import re
from datetime import date
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from .weekly_report import weekly_report, DEFAULT_ZONE
from .share_card import ShareSourceDenied, render_share_card_svg, share_card_source_allowed
from .training_stats import training_stats
from .merge_protocol import conflict_response, parse_base_revision
from .running_store import DeviceSourceError, RevisionConflict
from . import running_store as _rs
from .module_settings import FLAGS, module_enabled
from flask import Blueprint, abort, current_app, g, jsonify, request, send_file
from .fit_import import MAX_FIT_BYTES, RUNNING_SUB_SPORTS
from .subtype_backfill import backfill_subtypes, DEFAULT_BACKFILL_LIMIT, MAX_BACKFILL_LIMIT
from .health_shards import (fetch_health_shards, date_range, DEFAULT_FETCH_DAYS,
                            MAX_FETCH_DAYS, HEALTH_METRIC_LABELS, clean_garmin_date)
from .garmin_sync import (SyncConnectionExpired, SyncCoolingDown, SyncNotConnected,
                          SyncBudgetExhausted, SyncFailure)
from .track_import import parse_upload
from . import track_import as _ti
from .track_map import extract_track_points, simplify_track, build_metric_samples
from .export_data import export_activities, build_csv, build_json, dumps_json
from .zone_analysis import activity_zones, zone_trend, ZONE_KINDS
from .lap_hygiene import lap_hygiene_on, lap_hygiene_summary
from measurement_safety import finite

MANUAL_EVIDENCE = '手工记录：跑者自填，未核验'
IMPORT_EVIDENCE = '未核验：导入摘要，不是校准实测'


def _manual_payload(data):
    """API 单位（km/分钟）转存储单位（m/s）；证据门在 store 内兜底。"""
    payload = {}
    for key, factor, field in (('distance_km', 1000.0, 'distance_m'), ('duration_min', 60.0, 'duration_s')):
        if key in data:
            value = data[key]
            payload[field] = value * factor if finite(value) else None
    for key in ('start_time', 'avg_hr', 'notes'):
        if key in data:
            payload[key] = data[key]
    return payload


def make_blueprint(store, ack_enabled=False):
    bp = Blueprint('running', __name__, url_prefix='/api/running')

    @bp.before_request
    def login_required():
        if not getattr(g, 'current_user', None):
            return jsonify(error='请先登录'), 401

    def activity_merge_on():
        """C.3 activities 独立旗标（journal/gear 开不代表活动开，三张表各自灰度）。
        单一事实来源＝running_store 模块级变量（register_running 从 env/config 同步）。"""
        return bool(_rs.ACTIVITY_FIELD_MERGE_ENABLED)

    @bp.get('/modules')
    def modules():
        return jsonify(modules={key: module_enabled(key) for key, flag in FLAGS.items() if current_app.config[flag]})

    @bp.put('/modules/<key>')
    def set_module(key):
        if key not in FLAGS or not current_app.config[FLAGS[key]]:
            return jsonify(error='模块不可用'), 404
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or set(data) != {'enabled'} or type(data['enabled']) is not bool:
            return jsonify(error='需要布尔值 enabled'), 400
        current_app.extensions['module_preferences'].set_enabled(g.current_user['id'], key, data['enabled'])
        return jsonify(enabled=data['enabled'])

    @bp.get('/activities')
    def activities():
        try:
            limit = min(max(int(request.args.get('limit',100)),1),500)
            offset = max(int(request.args.get('offset',0)),0)
        except ValueError:
            return jsonify(error='分页参数无效'), 400
        # 切片B：subtype 筛选（旗标门控；关＝参数完全忽略，零行为变化）。
        subtype = None
        if current_app.config['SUBTYPE_BACKFILL_ENABLED']:
            raw_subtype = request.args.get('subtype')
            if raw_subtype not in (None, '', 'all'):
                if raw_subtype != 'unclassified' and raw_subtype not in RUNNING_SUB_SPORTS:
                    return jsonify(error='未知的 subtype 筛选值'), 400
                subtype = raw_subtype
        # ②地图维度：has_track 旗标仅当 TRACK_MAP_ENABLED 开才计算（关＝列表形状与既有逐字节一致，零行为变化）。
        track_enabled = module_enabled('track')
        rows = store.activities(g.current_user['id'], limit, offset, subtype=subtype,
                                with_track_flags=track_enabled)
        return jsonify(activities=rows,limit=limit,offset=offset,
                       track_map_enabled=track_enabled,
                       facet_charts_enabled=current_app.config['FACET_CHARTS_ENABLED'],
                       zones_enabled=module_enabled('zones'),
                       garmin_zip_import_enabled=current_app.config['GARMIN_ZIP_IMPORT_ENABLED'],
                       share_card_enabled=module_enabled('share_card'),
                       subtype_filter_enabled=bool(current_app.config['SUBTYPE_BACKFILL_ENABLED']))

    @bp.get('/activities/<int:aid>')
    def detail(aid):
        activity = store.activity(g.current_user['id'], aid)
        if activity is None:
            return jsonify(error='活动不存在'), 404
        evidence = MANUAL_EVIDENCE if activity['source'] == 'manual' else IMPORT_EVIDENCE
        if module_enabled('share_card'):
            activity['share_card_source_allowed'] = share_card_source_allowed(activity['source'])
        laps = store.activity_laps(g.current_user['id'], aid) or []
        if _ti.laps_import_on():
            # r22 additive：仅开态多一个能力广告键（关态响应键集与基线逐字节相同）。
            # 圈数据本身基线就在（laps 键），真断点是 FIT 不产圈＋前端零消费。
            if lap_hygiene_on(current_app):
                # r27 additive：LAP_HYGIENE_ENABLED 门内只多一个 lap_hygiene 键；
                # laps 数组每行的键集与数值不变。
                return jsonify(activity=activity, laps=laps, evidence_status=evidence, score=None,
                               laps_enabled=True,
                               lap_hygiene=lap_hygiene_summary(current_app, laps))
            return jsonify(activity=activity, laps=laps, evidence_status=evidence, score=None,
                           laps_enabled=True)
        if lap_hygiene_on(current_app):
            # r27：LAPS_IMPORT 关但 LAP_HYGIENE 开——仍加 lap_hygiene（圈数据基线就在）。
            return jsonify(activity=activity, laps=laps, evidence_status=evidence, score=None,
                           lap_hygiene=lap_hygiene_summary(current_app, laps))
        return jsonify(activity=activity, laps=laps, evidence_status=evidence, score=None)

    @bp.post('/subtype/backfill')
    def subtype_backfill():
        """切片B：subtype 历史回填（旗标门控，关＝404＝零行为变化）。
        只填 subtype IS NULL 且带 garmin_activity_id 的本人行（经切片A 下载通道重取
        sub_sport，计日预算）；绝不覆盖已有值、绝不推断；幂等（重跑 checked=0）。"""
        if not current_app.config['SUBTYPE_BACKFILL_ENABLED']:
            return jsonify(error='subtype 回填未开启'), 404
        data = request.get_json(silent=True)
        if data is None:
            data = {}
        if not isinstance(data, dict):
            return jsonify(error='需要 JSON 对象'), 400
        limit = DEFAULT_BACKFILL_LIMIT
        if 'limit' in data:
            v = data['limit']
            if isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= MAX_BACKFILL_LIMIT:
                return jsonify(error='limit 须为 1..%d 的整数' % MAX_BACKFILL_LIMIT), 400
            limit = v
        vault = current_app.extensions.get('running_garmin_vault')
        if vault is None:
            return jsonify(error='钥匙库不可用'), 503
        try:
            result = backfill_subtypes(current_app, store, g.current_user['id'], vault, limit=limit)
        except SyncNotConnected:
            return jsonify(error='尚未连接'), 409
        except SyncConnectionExpired:
            return jsonify(error='连接已过期，请续期'), 409
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        except SyncCoolingDown:
            return jsonify(error='同步冷却中，请稍后再试'), 429
        if result['checked'] == 0 and result['budget_exhausted']:
            return jsonify(error='今日佳明调用预算已用尽（100 次/天），请明天再试'), 429
        return jsonify(**result, notice='仅填 subtype 为空的带佳明 ID 历史行；不覆盖已有值、不推断。')

    # ---- 切片C：健康分片（旗标门控，关＝404＋零行为变化） ----

    def _health_flag_off():
        return jsonify(error='健康分片未开启'), 404

    @bp.get('/health-shards')
    def health_shards_read():
        """读本人健康分片（owner 作用域）。?range=YYYY-MM-DD..YYYY-MM-DD 或 ?range=Nd（近 N 天，
        默认近 7 天）。旗标关＝404。返回按日聚合的分片＋指标中文标签。"""
        if not current_app.config['GARMIN_HEALTH_SHARDS_ENABLED']:
            return _health_flag_off()
        raw = request.args.get('range')
        try:
            if raw is None or raw == '':
                dates = date_range(None, DEFAULT_FETCH_DAYS)
                start, end = dates[0], dates[-1]
            elif raw.endswith('d') and raw[:-1].isdigit():
                days = int(raw[:-1])
                if not 1 <= days <= MAX_FETCH_DAYS:
                    return jsonify(error='range 天数须为 1..%d' % MAX_FETCH_DAYS), 400
                dates = date_range(None, days)
                start, end = dates[0], dates[-1]
            elif '..' in raw:
                start_s, end_s = raw.split('..', 1)
                start = clean_garmin_date(start_s)
                end = clean_garmin_date(end_s)
                if start > end:
                    return jsonify(error='range 起始日期不能晚于结束日期'), 400
            else:
                return jsonify(error='range 须为 YYYY-MM-DD..YYYY-MM-DD 或 Nd'), 400
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        shards = store.health_shards(g.current_user['id'], start_date=start, end_date=end)
        # 按日聚合：{date: {metric: value}}
        by_date = {}
        for s in shards:
            by_date.setdefault(s['garmin_date'], {})[s['metric']] = s['value']
        return jsonify(
            start=start, end=end,
            days=sorted(by_date.keys()),
            shards=by_date,
            metric_labels=HEALTH_METRIC_LABELS,
            evidence='佳明健康数据 · 未核验 · 非诊断',
        )

    @bp.post('/health-shards/fetch')
    def health_shards_fetch():
        """拉取并入库健康分片（经既有 adapter，按指标分服务端点逐指标拉取）。
        旗标关＝404。body：{days:N} 或 {from,to} 或 {dates:[..]}（1..31 天）。
        端点契约以官方 garmin/connect-personal-api-python 源码为准（2026-11-27 核验）。"""
        if not current_app.config['GARMIN_HEALTH_SHARDS_ENABLED']:
            return _health_flag_off()
        data = request.get_json(silent=True)
        if data is None:
            data = {}
        if not isinstance(data, dict):
            return jsonify(error='需要 JSON 对象'), 400
        try:
            if 'dates' in data:
                dates = list(data['dates'])
                if not dates or not all(isinstance(d, str) for d in dates):
                    return jsonify(error='dates 须为非空 ISO 日期字符串数组'), 400
            elif 'from' in data and 'to' in data:
                s = clean_garmin_date(data['from'])
                e = clean_garmin_date(data['to'])
                if s > e:
                    return jsonify(error='from 不能晚于 to'), 400
                dates = date_range(e, (date.fromisoformat(e) - date.fromisoformat(s)).days + 1)
            elif 'days' in data:
                days = data['days']
                if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= MAX_FETCH_DAYS:
                    return jsonify(error='days 须为 1..%d 的整数' % MAX_FETCH_DAYS), 400
                dates = date_range(None, days)
            else:
                dates = date_range(None, DEFAULT_FETCH_DAYS)
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        vault = current_app.extensions.get('running_garmin_vault')
        if vault is None:
            return jsonify(error='钥匙库不可用'), 503
        try:
            result = fetch_health_shards(current_app, store, g.current_user['id'], vault, dates)
        except SyncNotConnected:
            return jsonify(error='尚未连接'), 409
        except SyncConnectionExpired:
            return jsonify(error='连接已过期，请续期'), 409
        except SyncCoolingDown:
            return jsonify(error='同步冷却中，请稍后再试'), 429
        except SyncBudgetExhausted:
            return jsonify(error='今日佳明调用预算已用尽（100 次/天），请明天再试'), 429
        except (SyncFailure, ValueError) as exc:
            return jsonify(error=str(exc)), 400
        return jsonify(**result, notice='健康数据未核验、非诊断；按指标分服务端点（官方 SDK 契约）。')

    @bp.get('/activities/<int:aid>/share-card')
    def activity_share_card(aid):
        """④脱敏分享卡：白名单字段 SVG，仅本人本地下载；旗标默认关 404。

        无状态生成（零写库）；不建分享令牌/公开 URL/短链；demo 来源拒绝。
        """
        if not module_enabled('share_card'):
            return jsonify(error='分享卡未开启'), 404
        activity = store.activity(g.current_user['id'], aid)
        if activity is None:
            return jsonify(error='活动不存在'), 404
        zone = request.args.get('timezone', DEFAULT_ZONE)
        try:
            ZoneInfo(zone)
        except (ZoneInfoNotFoundError, ValueError):
            return jsonify(error='未知时区'), 400
        if activity.get('source') == 'demo':
            return jsonify(error='演示数据不生成分享卡'), 400
        try:
            svg = render_share_card_svg(activity, zone=zone)
        except ShareSourceDenied as exc:
            return jsonify(error=str(exc)), 403, {'Cache-Control': 'no-store'}
        resp = current_app.response_class(svg, content_type='image/svg+xml; charset=utf-8')
        resp.headers['Content-Disposition'] = 'attachment; filename="poserun-share-card.svg"'
        resp.headers['Cache-Control'] = 'no-store'
        return resp

    @bp.post('/activities/import')
    def import_activity():
        """同一导入端点接受 .fit / .gpx / .tcx（扩展名优先、内容兜底分发）。
        无时间戳的文件（如无 time 的 GPX）须在表单补 start_time（含时区），不臆造。"""
        upload = request.files.get('file')
        if not upload or not upload.filename:
            return jsonify(error='请选择 .fit / .gpx / .tcx 文件'), 400
        raw = upload.read(MAX_FIT_BYTES + 1)
        try:
            activity, laps = parse_upload(upload.filename, raw)
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        if activity.get('start_time') is None:
            if not request.form.get('start_time'):
                return jsonify(error='文件无时间戳：请在表单提供 start_time（含时区）'), 400
            activity['start_time'] = request.form['start_time']
        try:
            # 契约：store.add 新建行即外推事件（见 webhook 首版提交说明）。
            # 漏传 app 会让本入口静默不通知——r70 只修了 Garmin 侧，上传入口是残留漏口。
            row, created = store.add(g.current_user['id'], activity, laps, app=current_app)
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        if created and (current_app.config['TRACK_MAP_ENABLED'] or current_app.config['FACET_CHARTS_ENABLED']
                        or current_app.config['ZONES_ENABLED']):
            # additive best-effort：仅新导入存抽稀轨迹/指标序列；原始文件不落盘；失败不影响摘要。
            try:
                raw_points = extract_track_points(upload.filename, raw)
                if current_app.config['TRACK_MAP_ENABLED']:
                    points = simplify_track(raw_points)
                    if len(points) >= 2:
                        store.save_track(g.current_user['id'], row['id'], points)
                if current_app.config['FACET_CHARTS_ENABLED'] or current_app.config['ZONES_ENABLED']:
                    samples = build_metric_samples(raw_points)
                    if len(samples) >= 2:
                        store.save_metrics(g.current_user['id'], row['id'], samples)
            except ValueError:
                pass
        laps_out = store.activity_laps(g.current_user['id'], row['id']) or []
        return jsonify(activity=row, laps=laps_out, duplicate=not created), 201 if created else 200

    # ---- 佳明数据导出 ZIP 全量导入（P3 缺口批切片⑩）：旗标门控、内存零拷贝、后台 job ----
    # 真实导出 ZIP 的活动 FIT 在嵌套 zip（DI_CONNECT/DI-Connect-Uploaded-Files/UploadedFiles_*_Part*.zip）；
    # 万级文件同步会超时 → POST 建 job 返回 202+job_id，后台线程逐 FIT 全量入库（摘要＋laps＋GPS＋指标）；
    # GET 查进度（owner 隔离，仅会话 uid，?owner= 伪造无效）；旗标关 → 404（零行为变化）。

    @bp.post('/activities/import-garmin-zip')
    def import_garmin_zip():
        """安全预检（内存，不落盘）→ 建 job → 后台线程处理 → 202+job_id。
        同 uid 进行中任务重复提交 → 409（明确策略：拒绝，不排队）。"""
        if not current_app.config['GARMIN_ZIP_IMPORT_ENABLED']:
            return jsonify(error='佳明 ZIP 导入未开启'), 404
        upload = request.files.get('file')
        if not upload or not upload.filename:
            return jsonify(error='请选择佳明导出 ZIP 文件'), 400
        if not upload.filename.lower().endswith('.zip'):
            return jsonify(error='仅支持 .zip 文件'), 400
        max_bytes = current_app.config['GARMIN_ZIP_MAX_BYTES']
        raw = upload.read(max_bytes + 1)
        if not raw:
            return jsonify(error='ZIP 文件为空'), 400
        if len(raw) > max_bytes:
            return jsonify(error='ZIP 超过大小上限，已拒绝'), 400
        from .garmin_zip_import import GarminZipError, scan_garmin_zip, start_import_job
        try:
            fits, _skipped = scan_garmin_zip(raw, max_bytes=max_bytes, read_fit=False)
        except GarminZipError as exc:
            return jsonify(error=str(exc)), 400
        if not fits:
            return jsonify(error='ZIP 中未找到可导入的 .fit 文件'), 400
        uid = g.current_user['id']                     # 仅会话 uid；客户端 owner/user_id 一律不接受
        if store.active_garmin_job(uid) is not None:
            return jsonify(error='已有导入任务进行中，请完成后再试'), 409
        flags = {'track': current_app.config['TRACK_MAP_ENABLED'],
                 'facets': current_app.config['FACET_CHARTS_ENABLED'],
                 'zones': current_app.config['ZONES_ENABLED'],
                 # r40：CRC 容错重导旗标（默认关＝关态 import_one 执行路径与基线逐字节相同）。
                 'fit_crc_tolerant': bool(current_app.config.get(
                     'FIT_CRC_TOLERANT_IMPORT_ENABLED',
                     os.environ.get('FIT_CRC_TOLERANT_IMPORT_ENABLED') == '1'))}
        job_id = start_import_job(store, uid, raw, flags, max_bytes=max_bytes)
        return jsonify(job_id=job_id), 202

    @bp.get('/activities/import-garmin-zip/<job_id>')
    def garmin_zip_job(job_id):
        """查导入任务进度/结果（仅本人 uid 可读；旗标关 → 404）。"""
        if not current_app.config['GARMIN_ZIP_IMPORT_ENABLED']:
            return jsonify(error='佳明 ZIP 导入未开启'), 404
        job = store.get_garmin_job(g.current_user['id'], job_id)
        if job is None:
            return jsonify(error='导入任务不存在'), 404
        return jsonify(job=job)

    @bp.get('/activities/<int:aid>/track')
    def activity_track(aid):
        """离线轨迹地图数据：仅本人未软删活动；开关关 → 404；无轨迹 → has_track=False。"""
        if not module_enabled('track'):
            return jsonify(error='轨迹地图未开启'), 404
        activity = store.activity(g.current_user['id'], aid)
        if activity is None:
            return jsonify(error='活动不存在'), 404
        track = store.activity_track(g.current_user['id'], aid)
        return jsonify(activity=activity, track=track, has_track=track is not None,
                       saved_routes_enabled=current_app.config['SAVED_ROUTES_ENABLED'])

    @bp.get('/activities/<int:aid>/facets')
    def activity_facets(aid):
        """P2 切片③：配速/心率/步频/海拔四联分面图数据。仅本人未软删活动；开关关→404。

        无指标（旧活动/手工）→ has_metrics=False 优雅降级；海拔可沿用轨迹点（track）。
        只读 GET：device-source 活动本人可读（与 track 同口径）；?owner= 伪造无效（仅会话 uid）。
        """
        if not current_app.config['FACET_CHARTS_ENABLED']:
            return jsonify(error='分面图未开启'), 404
        activity = store.activity(g.current_user['id'], aid)
        if activity is None:
            return jsonify(error='活动不存在'), 404
        metrics = store.activity_metrics(g.current_user['id'], aid)
        track = (store.activity_track(g.current_user['id'], aid)
                 if module_enabled('track', 'FACET_CHARTS_ENABLED') else None)
        return jsonify(activity=activity, metrics=metrics, has_metrics=metrics is not None,
                       axis='distance', track=track,
                       evidence_status='本人导入逐点指标 · 未核验', score=None)

    # ---- 区间阈值与统计（P2 缺口批切片⑥）：ZONES_ENABLED 默认关；owner-scoped；no-store（全局）----
    # 阈值由本人定义并版本化（append-only）；算法不生成阈值、不评分。'device 403' 同切片③口径：
    # device-source(fit/garmin) 活动读取允许、变更仍 403（既有 DeviceSourceError 门，非新增 auth）。

    @bp.get('/zones/thresholds')
    def zones_thresholds_list():
        if not module_enabled('zones'):
            return jsonify(error='区间功能未启用'), 404
        uid = g.current_user['id']                 # 仅会话 uid；?owner= 伪造无效（不读取）
        kind = request.args.get('kind')
        if kind is not None and kind not in ZONE_KINDS:
            return jsonify(error='阈值类型须为 hr 或 pace'), 400
        return jsonify(thresholds=store.zone_thresholds(uid, kind))

    @bp.post('/zones/thresholds')
    def zones_thresholds_save():
        if not module_enabled('zones'):
            return jsonify(error='区间功能未启用'), 404
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify(error='请求体无效'), 400
        try:
            thr = store.save_zone_thresholds(g.current_user['id'], body.get('kind'),
                                             body.get('boundaries'), effective_from=body.get('effective_from'))
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        return jsonify(threshold=thr), 201

    @bp.get('/activities/<int:aid>/zones')
    def activity_zones_view(aid):
        if not module_enabled('zones'):
            return jsonify(error='区间功能未启用'), 404
        uid = g.current_user['id']
        activity = store.activity(uid, aid)        # owner-scoped：非本人/软删 → None → 404
        if activity is None:
            return jsonify(error='活动不存在'), 404
        result = activity_zones(store, uid, activity)
        result['activity'] = {k: activity.get(k) for k in
                              ('id', 'start_time', 'sport', 'distance_m', 'duration_s', 'source', 'device')}
        return jsonify(result)

    @bp.get('/zones/trend')
    def zones_trend_view():
        if not module_enabled('zones'):
            return jsonify(error='区间功能未启用'), 404
        kind = request.args.get('kind', 'hr')
        if kind not in ZONE_KINDS:
            return jsonify(error='阈值类型须为 hr 或 pace'), 400
        raw = request.args.get('limit', '90')
        if not re.fullmatch(r'[0-9]+', raw):
            return jsonify(error='limit 须为 1..365 的整数'), 400
        limit = int(raw)
        if not 1 <= limit <= 365:
            return jsonify(error='limit 须为 1..365 的整数'), 400
        return jsonify(zone_trend(store, g.current_user['id'], kind, limit=limit))

    @bp.get('/training-advice')
    def training_advice_view():
        """P3 缺口批切片⑦：规则模板训练建议（确定性纯规则，无模型/无 LLM）。

        复用 build_load/zone_trend/training_stats 的本人输出做规则组合；
        数字忠实/引用存在/不诊断/无输入不推断（见 training_advice 模块契约）。
        2.18.0 additive 解释层（advice_explain）：每条 advice 加 why（trigger 原样引用
        evidence＋reading 模板句＋refs）；顶层加 recovery_context（本人 health_shards
        近 7 天，无数据字段 null 不推断）＋explanation_version。复用本端点既有旗标。
        C.2 急停：POSE_AI_DISABLED=1 时本端点无条件 404（优先于建议旗标与 owner 偏好）。
        """
        if current_app.config['POSE_AI_DISABLED'] or \
                not current_app.config['TRAINING_ADVICE_ENABLED']:
            return jsonify(error='训练建议未启用'), 404
        raw = request.args.get('days', '90')
        if not re.fullmatch(r'[0-9]+', raw):
            return jsonify(error='days 须为 7..365 的整数'), 400
        days = int(raw)
        if not 7 <= days <= 365:
            return jsonify(error='days 须为 7..365 的整数'), 400
        from datetime import datetime, timedelta, timezone as _tz
        from .training_advice import training_advice, advice_ack_on, advice_id
        from .advice_explain import explain_advice, recovery_context_from_shards, RECOVERY_WINDOW_DAYS
        uid = g.current_user['id']
        # 仅会话 uid；?owner= 伪造参数一律忽略（owner-scoped）。
        from .coach_rules import coach_rules_on
        if coach_rules_on(current_app):
            pct = request.args.get('weekly_pct')
            if pct is not None and not re.fullmatch(r'(?:100|[1-9]?[0-9])', pct):
                return jsonify(error='周增幅阈值须为 0..100 的整数'), 400
            result = training_advice(store, uid, days=days, include_coach=True,
                                     threshold=int(pct) if pct is not None else None)
        else:
            result = training_advice(store, uid, days=days)
        # 恢复上下文：本人 health_shards 近 7 天（既有 store 读接口；空表→全 null 不推断）。
        end_date = datetime.now(_tz(timedelta(hours=8))).date()
        shards = store.health_shards(
            uid, start_date=(end_date - timedelta(days=RECOVERY_WINDOW_DAYS - 1)).isoformat(),
            end_date=end_date.isoformat())
        payload = explain_advice(result, recovery=recovery_context_from_shards(
            shards, end_date=end_date.isoformat()))
        # r42c：仅 TRAINING_ADVICE_ACK_ENABLED 开时逐条合入 advice_id＋ack_state
        # （未处理＝null）。关态本段整体不执行＝建议响应键集与基线逐键相同（零行为变化）。
        if advice_ack_on(current_app):
            acks = store.advice_ack_states(uid)
            for item in payload.get('advice', []):
                key = advice_id(item)
                item['advice_id'] = key
                item['ack_state'] = acks.get(key)
        return jsonify(payload)

    # r42c C.2 人工批准/撤销：逐条训练建议 采纳(adopted)/忽略(dismissed)/撤销(cleared) 状态写回。
    # 旗标形态＝「开才注册路由」（app.py C.4 OPENAPI_SPEC_ENABLED 同款先例）。关态该路径无任何
    # 端点：preview 的静态兜底规则（/<path:filename>）使 PUT 命中方法失配＝werkzeug 默认 405
    # （Allow: GET, OPTIONS, HEAD，text/html）——与基线树（从未注册过该路由）逐字节一致，
    # 跨基线差分实测钉死。注册后 abort(404) 反而会与基线不一致，故关态＝不注册。
    # 因此本端点的开/关是启动旗标，不支持运行中 config 翻转（同 C.4）。
    # 开态语义：仅会话 uid（owner 隔离，伪造无效）；advice_id＝建议响应里的确定性 16 位 hex
    # （见 training_advice.advice_id）；state 三态 adopted/dismissed 覆盖式 upsert、cleared 删行。
    # 建议本身不落表：这里只持久人工状态，绝不改动建议生成算法与文案。
    if ack_enabled:
        @bp.put('/advice/ack')
        def advice_ack_put():
            """PUT /api/running/advice/ack：三态写回（仅 TRAINING_ADVICE_ACK_ENABLED='1' 启动注册）。"""
            if current_app.config['POSE_AI_DISABLED']:
                return jsonify(error='训练建议未启用'), 404
            body = request.get_json(silent=True) or {}
            if not isinstance(body, dict):
                return jsonify(error='请求体须为 JSON 对象'), 400
            key = body.get('advice_id')
            state = body.get('state')
            if not isinstance(key, str) or not re.fullmatch(r'[0-9a-f]{16}', key):
                return jsonify(error='advice_id 须为建议响应中的 16 位十六进制标识'), 400
            if state not in ('adopted', 'dismissed', 'cleared'):
                return jsonify(error='state 须为 adopted、dismissed 或 cleared'), 400
            uid = g.current_user['id']              # 仅会话 uid；状态行 user_id 取自会话
            if state == 'cleared':
                removed = store.clear_advice_ack(uid, key)
                return jsonify(ok=True, advice_id=key, ack_state=None, removed=removed)
            record = store.set_advice_ack(uid, key, state)
            return jsonify(ok=True, advice_id=key, ack_state=record['state'],
                           updated_at=record['updated_at'])

    # ---- 可调整训练计划草案（P3 缺口批切片⑨）：旗标门控、仅会话 uid、确定性纯规则 ----
    # 生成不落库（GET 即时计算）；保存是显式 PUT（新版本，旧版保留可追溯）；
    # 确认置 confirmed；撤销软删当前版本回退上一版（行保留可审计）。

    @bp.get('/plan')
    def plan_view():
        """生成/读取当前草案：有已保存版本 → 读取；无 → 按当前数据即时生成（不落库）。"""
        if not module_enabled('training_plan'):
            return jsonify(error='训练计划未启用'), 404
        from .training_plan import training_plan
        uid = g.current_user['id']                   # 仅会话 uid；?owner= 伪造无效（不读取）
        saved = store.current_plan(uid)
        if saved is not None:
            return jsonify(enabled=True, saved=True, version=saved['version'],
                           status=saved['status'], plan=saved['plan'], diff=saved['diff'],
                           versions=store.plan_versions(uid))
        generated = training_plan(store, uid)
        return jsonify(enabled=True, saved=False, version=None, status=None,
                       plan=generated, diff=[], versions=store.plan_versions(uid))

    @bp.put('/plan')
    def plan_save():
        """保存用户调整为新版本（版本单调递增；diff 相对上一版本）。首版 201。"""
        if not module_enabled('training_plan'):
            return jsonify(error='训练计划未启用'), 404
        from datetime import datetime, timezone as _tz
        from .training_plan import training_plan, validate_plan_content, plan_diff
        uid = g.current_user['id']
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify(error='请求体无效'), 400
        try:
            content = validate_plan_content(data.get('week_start'),
                                            data.get('volume_target_km'), data.get('days'))
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        current = store.current_plan(uid)
        if current is not None:
            base_plan = current['plan']
            diff = plan_diff(current['plan'], content)
        else:
            base_plan = training_plan(store, uid)   # 元数据（evidence/assumptions）取当前数据
            diff = []
        plan = dict(base_plan)
        plan.update({'week_start': content['week_start'],
                     'volume_target_km': content['volume_target_km'],
                     'days': content['days'], 'has_plan': True, 'no_data_text': None,
                     'user_adjusted': True,
                     'saved_at': datetime.now(_tz.utc).isoformat()})
        row = store.save_plan(uid, plan, diff=diff)
        return jsonify(saved=True, version=row['version'], status=row['status'],
                       plan=row['plan'], diff=row['diff'],
                       versions=store.plan_versions(uid)), 201 if row['version'] == 1 else 200

    @bp.post('/plan/confirm')
    def plan_confirm():
        """确认当前版本 → confirmed＋confirmed_at；无已保存版本 404；已确认 400。"""
        if not module_enabled('training_plan'):
            return jsonify(error='训练计划未启用'), 404
        result = store.confirm_plan(g.current_user['id'])
        if result is None:
            return jsonify(error='暂无已保存的计划版本'), 404
        if result is False:
            return jsonify(error='当前版本已确认'), 400
        return jsonify(saved=True, version=result['version'], status=result['status'],
                       plan=result['plan'], confirmed_at=result['confirmed_at'],
                       versions=store.plan_versions(g.current_user['id']))

    @bp.post('/plan/undo')
    def plan_undo():
        """撤销：软删当前版本、回退到上一版本（行保留可审计）；无上一版本 400。"""
        if not module_enabled('training_plan'):
            return jsonify(error='训练计划未启用'), 404
        result = store.undo_plan(g.current_user['id'])
        if result is None:
            return jsonify(error='没有可回退的上一版本'), 400
        return jsonify(saved=True, version=result['version'], status=result['status'],
                       plan=result['plan'], diff=result['diff'],
                       undone_version=result['undone_version'],
                       versions=store.plan_versions(g.current_user['id']))

    # ---- 入门动作视频库（P3 缺口批切片⑧）：旗标门控、只读零拷贝、媒体防穿越 ----
    # 目录只存授权元数据（不存视频字节）；stream 按 id 从库解析 rel_path，
    # safe containment 限定媒体根目录内（拒绝 .. / 绝对路径 / 符号链接逃逸），
    # 就地条件流式读取（ETag/Last-Modified/Range），绝不复制字节。

    @bp.get('/videos')
    def video_catalog():
        if not module_enabled('video_library'):
            return jsonify(error='视频库未启用'), 404
        from datetime import datetime, timezone
        from .video_library import build_tree
        now = datetime.now(timezone.utc)
        entries = store.video_assets(g.current_user['id'], now=now)
        return jsonify(enabled=True, count=len(entries), tree=build_tree(entries))

    @bp.get('/video/<vid>')
    def video_detail(vid):
        if not module_enabled('video_library'):
            return jsonify(error='视频库未启用'), 404
        from datetime import datetime, timezone
        row = store.video_asset(g.current_user['id'], vid, now=datetime.now(timezone.utc))
        if row is None:
            return jsonify(error='视频不存在或已下架'), 404
        return jsonify(video=row)

    @bp.get('/video/<vid>/stream')
    def video_stream(vid):
        if not module_enabled('video_library'):
            return jsonify(error='视频库未启用'), 404
        from datetime import datetime, timezone
        from .video_library import safe_media_path
        row = store.video_asset(g.current_user['id'], vid, now=datetime.now(timezone.utc))
        if row is None:
            return jsonify(error='视频不存在或已下架'), 404
        # 路径只由服务端按 id 解析（rel_path 存库，客户端不传路径）；
        # 越界/符号链接/不存在 → 404，不泄露路径。
        real = safe_media_path(current_app.config['VIDEO_LIBRARY_ROOT'], row['rel_path'])
        if real is None:
            return jsonify(error='视频不存在或已下架'), 404
        # 就地流式读取（只读、零拷贝）；conditional 支持 Range（seek/慢放缓冲）与条件请求。
        return send_file(str(real), conditional=True)

    # ---- P3 缺口批切片⑨（营养）：长跑补给与饮水卡（确定性规则内容，旗标门控＋本人偏好过滤）----

    @bp.get('/nutrition')
    def nutrition_cards():
        if not module_enabled('nutrition'):
            return jsonify(error='补给与饮水卡未启用'), 404
        from .nutrition import (ALLERGEN_LABELS, CLIMATE_HINTS, DIET_PATTERNS, DISCLAIMER,
                                REFERENCES, REVIEW_VERSION, filter_cards)
        pref = store.nutrition_pref(g.current_user['id'])
        cards, excluded = filter_cards(pref, compatible_swaps=current_app.config['NUTRITION_COMPATIBLE_SWAPS_ENABLED'])
        return jsonify(enabled=True, cards=cards, pref=pref, excluded_options=excluded,
                       allergen_labels=ALLERGEN_LABELS, diet_patterns=list(DIET_PATTERNS),
                       climate_hints=list(CLIMATE_HINTS), references=REFERENCES,
                       review_version=REVIEW_VERSION, disclaimer=DISCLAIMER)

    @bp.route('/nutrition/pref', methods=['GET', 'PUT'])
    def nutrition_pref():
        if not module_enabled('nutrition'):
            return jsonify(error='补给与饮水卡未启用'), 404
        uid = g.current_user['id']
        if request.method == 'GET':
            return jsonify(pref=store.nutrition_pref(uid))
        from .nutrition import validate_pref
        current = store.nutrition_pref(uid)
        pref, error = validate_pref(request.get_json(silent=True), current=current)
        if error:
            return jsonify(error=error), 400
        saved = store.set_nutrition_pref(uid, pref['allergens_exclude'],
                                         pref['diet_pattern'], pref['climate_hint'])
        return jsonify(pref=saved)

    @bp.post('/activities')
    def create_manual():
        if not current_app.config['MANUAL_ENTRY_ENABLED']:
            return jsonify(error='手工补录未开启'), 404
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify(error='请求体无效'), 400
        try:
            row, created = store.add_manual(g.current_user['id'], _manual_payload(data), app=current_app)
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        return jsonify(activity=row, evidence_status=MANUAL_EVIDENCE, score=None, duplicate=not created), 201 if created else 200

    @bp.patch('/activities/<int:aid>')
    def correct_manual(aid):
        if not current_app.config['MANUAL_ENTRY_ENABLED']:
            return jsonify(error='手工补录未开启'), 404
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify(error='请求体无效'), 400
        # C.3 activities 字段级并发合并：base_revision 只在旗标开时参与乐观锁，关态（旧客户端）
        # 连非法值也静默忽略 → 逐字节零变化。_manual_payload 是白名单映射（只取 start_time/
        # distance_km/duration_min/avg_hr/notes 并换算单位），协议字段 base_revision 天然不会
        # 进入可更正字段集合，无需额外剔除。
        revision, bad = parse_base_revision(data.get('base_revision'), 'base_revision' in data,
                                            activity_merge_on())
        if bad is not None:
            return bad
        try:
            row = store.update_manual(g.current_user['id'], aid, _manual_payload(data),
                                      base_revision=revision)
        except DeviceSourceError as exc:
            return jsonify(error=str(exc)), 403
        except RevisionConflict as exc:
            # 409 + 服务器现值全字段 + 各字段更新时间戳 + 墓碑（同事务内读出，与拒绝写入一致；
            # 既未写入活动行，也未产生 activity_revisions 快照）。
            return conflict_response(exc)
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        if row is None:
            return jsonify(error='活动不存在或不可更正'), 404
        return jsonify(activity=row, revision=row['revision'])

    @bp.delete('/activities/<int:aid>')
    def delete_manual(aid):
        if not current_app.config['MANUAL_ENTRY_ENABLED']:
            return jsonify(error='手工补录未开启'), 404
        # 删除是破坏性操作：开态同样带基线（优先 query 参数，其次 JSON 体——旧客户端两者都不带
        # → 零变化），冲突一律 409 转人工，不自动合并、不自动重试。
        if 'base_revision' in request.args:
            raw, present = request.args.get('base_revision'), True
        else:
            body = request.get_json(silent=True)
            raw = body.get('base_revision') if isinstance(body, dict) else None
            present = isinstance(body, dict) and 'base_revision' in body
        revision, bad = parse_base_revision(raw, present, activity_merge_on())
        if bad is not None:
            return bad
        try:
            result = store.soft_delete(g.current_user['id'], aid, base_revision=revision)
        except RevisionConflict as exc:
            return conflict_response(exc)
        if result is None:
            return jsonify(error='活动不存在'), 404
        if result is False:
            return jsonify(error='该记录已删除'), 400
        return jsonify(deleted=True)

    @bp.get('/activities/<int:aid>/revisions')
    def revisions(aid):
        if not current_app.config['MANUAL_ENTRY_ENABLED']:
            return jsonify(error='手工补录未开启'), 404
        rows = store.revisions(g.current_user['id'], aid)
        if rows is None:
            return jsonify(error='活动不存在'), 404
        return jsonify(revisions=rows)

    @bp.get('/dashboard')
    def overview():
        from .running_analysis import dashboard
        return summary(dashboard)

    def summary(build):
        zone = request.args.get('timezone', DEFAULT_ZONE)
        try:
            data = build(store, g.current_user['id'], zone=zone)
        except (ZoneInfoNotFoundError, ValueError):
            return jsonify(error='未知时区'), 400
        data['weekly_report_enabled'] = current_app.config['WEEKLY_REPORT_ENABLED']
        data['gear_enabled'] = current_app.config['GEAR_ENABLED']
        data['training_stats_enabled'] = current_app.config['TRAINING_STATS_ENABLED']
        data['track_map_enabled'] = module_enabled('track')
        data['saved_routes_enabled'] = module_enabled('track', 'SAVED_ROUTES_ENABLED')
        data['export_enabled'] = module_enabled('export')
        data['load_enabled'] = current_app.config['LOAD_ENABLED']
        data['facet_charts_enabled'] = current_app.config['FACET_CHARTS_ENABLED']
        data['zones_enabled'] = module_enabled('zones')
        data['training_advice_enabled'] = (
            not current_app.config['POSE_AI_DISABLED']
            and current_app.config['TRAINING_ADVICE_ENABLED'])
        data['training_plan_enabled'] = module_enabled('training_plan')
        if module_enabled('training_plan', 'DIDA_SYNC_ENABLED'):
            data['dida_sync_enabled'] = True
        data['garmin_zip_import_enabled'] = current_app.config['GARMIN_ZIP_IMPORT_ENABLED']
        data['video_library_enabled'] = module_enabled('video_library')
        data['nutrition_enabled'] = module_enabled('nutrition')
        # r31：健康分片能力键（additive，仅旗标开才追加＝关态 dashboard 响应逐字节不变）。
        # 前端据此免发必然 404 的 /health-shards 读请求（关态卡片本就 hidden，零 DOM 变化）。
        if current_app.config['GARMIN_HEALTH_SHARDS_ENABLED']:
            data['health_shards_enabled'] = True
        # C.1 字段级并发合并：旗标开才追加键（关＝dashboard 响应与旧版逐字节一致，零行为变化）；
        # 前端据此决定是否带 base_revision、是否做 409 字段级合并与离线横幅。
        if _rs.JOURNAL_FIELD_MERGE_ENABLED:
            data['journal_field_merge_enabled'] = True
        # C.2 gear 字段级并发合并：同样仅旗标开才追加键（关＝dashboard 响应逐字节一致）。
        if _rs.GEAR_FIELD_MERGE_ENABLED:
            data['gear_field_merge_enabled'] = True
        # C.3 activities 字段级并发合并：同手法，第三个独立旗标（关＝逐字节一致）。
        if _rs.ACTIVITY_FIELD_MERGE_ENABLED:
            data['activity_field_merge_enabled'] = True
        return jsonify(data)

    @bp.get('/weekly-report')
    def report():
        if not current_app.config['WEEKLY_REPORT_ENABLED']:
            return jsonify(error='周报入口未开启'), 404
        zone = request.args.get('timezone', DEFAULT_ZONE)
        try:
            data = weekly_report(store, g.current_user['id'], zone=zone)
        except (ZoneInfoNotFoundError, ValueError):
            return jsonify(error='未知时区'), 400
        data['training_stats_enabled'] = current_app.config['TRAINING_STATS_ENABLED']
        return jsonify(data)

    @bp.get('/stats/overview')
    def stats_overview():
        if not current_app.config['TRAINING_STATS_ENABLED']:
            return jsonify(error='训练统计入口未开启'), 404
        from datetime import datetime, timezone as _tz
        try:
            if 'year' in request.args:
                year = int(request.args['year'])
            else:
                year = datetime.now(_tz.utc).astimezone(ZoneInfo(DEFAULT_ZONE)).year  # 缺省＝当前北京时间年
            if not 2000 <= year <= 2100:
                raise ValueError
        except (ValueError, TypeError):
            return jsonify(error='年份参数无效'), 400
        return jsonify(training_stats(store, g.current_user['id'], year=year,
                                      paired_pace=current_app.config['STATS_PAIRED_PACE_ENABLED']))

    @bp.get('/export')
    def export_data():
        """P2 切片6：本人活动数据导出（CSV/JSON）。开关关→404；仅会话 uid，owner 参数无效。"""
        if not module_enabled('export'):
            return jsonify(error='数据导出未开启'), 404
        fmt = request.args.get('format', '')
        if fmt not in ('csv', 'json'):
            return jsonify(error='format 须为 csv 或 json'), 400
        year = None
        if 'year' in request.args:
            try:
                year = int(request.args['year'])
                if not 2000 <= year <= 2100:
                    raise ValueError
            except (ValueError, TypeError):
                return jsonify(error='年份参数无效'), 400
        rows = export_activities(store, g.current_user['id'], year=year)
        suffix = str(year) if year is not None else 'all'
        filename = 'poserun-activities-%s.%s' % (suffix, fmt)
        if fmt == 'csv':
            resp = current_app.response_class(build_csv(rows),
                                              content_type='text/csv; charset=utf-8')
        else:
            resp = current_app.response_class(dumps_json(build_json(rows, year)),
                                              content_type='application/json; charset=utf-8')
        resp.headers['Content-Disposition'] = 'attachment; filename=' + filename
        resp.headers['Cache-Control'] = 'no-store'
        return resp

    @bp.get('/load')
    def training_load():
        """P2 切片7：本人训练负荷（TRIMP 日负荷＋EWMA CTL/ATL/TSB）。开关关→404；仅会话 uid。"""
        if not current_app.config['LOAD_ENABLED']:
            return jsonify(error='训练负荷未开启'), 404
        raw = request.args.get('days', '90')
        if not re.fullmatch(r'[0-9]+', raw):
            return jsonify(error='days 须为 7..365 的整数'), 400
        days = int(raw)
        if not 7 <= days <= 365:
            return jsonify(error='days 须为 7..365 的整数'), 400
        from .load_analysis import build_load
        return jsonify(build_load(store, g.current_user['id'], days=days))

    return bp
